"""End-to-end checks for Absolute-Memory. Run: python3 -m unittest discover -s tests -v"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AMEM = ROOT / "plugin" / "amem.py"
TMP = tempfile.mkdtemp(prefix="amem-test-")
os.environ["AMEM_HOME"] = os.path.join(TMP, "home")
os.environ["AMEM_NO_NETWORK"] = "1"
sys.path.insert(0, str(AMEM.parent))
os.makedirs(os.environ["AMEM_HOME"], exist_ok=True)
with open(os.path.join(os.environ["AMEM_HOME"], "settings.json"), "w") as _f:
    json.dump({"ollama_url": "http://127.0.0.1:9", "embedding": "off"}, _f)  # nothing listens: semantic search must degrade silently
sys.dont_write_bytecode = True
import amem  # noqa: E402

PROJ = Path(TMP) / "myproj"
(PROJ / ".git").mkdir(parents=True)
(PROJ / "src").mkdir()
(PROJ / "src" / "app.py").write_text("print('hi')\n")


def hook(agent, event, payload):
    r = subprocess.run([sys.executable, str(AMEM), "hook", agent, event], input=json.dumps(payload),
                       capture_output=True, text=True, env=os.environ, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout


def cli(*args, cwd=None):
    r = subprocess.run([sys.executable, str(AMEM), *args], capture_output=True, text=True, env=os.environ,
                       cwd=cwd, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout



def seed_legacy():
    """One bugfix observation in project 'legacy' for the corpus tests."""
    db = amem.connect()
    if not db.execute("SELECT 1 FROM observations WHERE project='legacy'").fetchone():
        db.execute("INSERT INTO observations(agent, session_id, project, cwd, prompt_number, type, title, narrative,"
                   " created_at, updated_at, source) VALUES('codex','cs1','legacy','/x/legacy',1,'bugfix',"
                   "'Fixed the flaky login test','narr',1790000000000,1790000000000,'manual')")
        db.commit()
    return db

class T01_ClaudeThenCodex(unittest.TestCase):
    def test_cross_agent_flow(self):
        base = {"session_id": "c-1", "cwd": str(PROJ / "src")}
        out = hook("claude-code", "session-start", {**base, "source": "startup"})
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("No memory recorded", ctx)
        hook("claude-code", "prompt", {**base, "prompt": "fix the greeting <private>my secret plan</private>"})
        hook("claude-code", "post-tool", {**base, "tool_name": "Edit",
                                          "tool_input": {"file_path": str(PROJ / "src/app.py"),
                                                         "old_string": "hi", "new_string": "hello world"},
                                          "tool_response": {"success": True}})
        hook("claude-code", "post-tool", {**base, "tool_name": "Edit",
                                          "tool_input": {"file_path": str(PROJ / "src/app.py"), "new_string": "again"}})
        hook("claude-code", "post-tool", {**base, "tool_name": "Bash", "tool_input": {"command": "ls -la"},
                                          "tool_response": {"stdout": "x"}})
        hook("claude-code", "post-tool", {**base, "tool_name": "Bash",
                                          "tool_input": {"command": "git commit -m 'greet' && echo token=abcd1234secret"},
                                          "tool_response": {"stdout": "[main 1a2b] greet"}})
        hook("claude-code", "post-tool", {**base, "tool_name": "Read", "tool_input": {"file_path": str(PROJ / "src/app.py")}})
        hook("claude-code", "post-tool", {**base, "tool_name": "mcp__plugin_absolute-memory_absolute-memory__search",
                                          "tool_input": {"query": "x"}})
        tr = Path(TMP) / "transcript.jsonl"
        tr.write_text(json.dumps({"type": "user", "message": {"content": "fix"}}) + "\n" +
                      json.dumps({"type": "assistant", "message": {"content": [
                          {"type": "text", "text": "Changed the greeting to hello world.\n\nNext steps:\n- add tests"}]}}) + "\n")
        hook("claude-code", "stop", {**base, "transcript_path": str(tr)})
        hook("claude-code", "stop", {**base, "transcript_path": str(tr), "stop_hook_active": True})  # idempotent

        db = amem.connect()
        obs = db.execute("SELECT * FROM observations WHERE project='myproj' ORDER BY id").fetchall()
        titles = [o["title"] for o in obs]
        self.assertEqual(len(obs), 2, titles)  # merged edit + git commit; ls/Read/own-MCP are not observations
        self.assertEqual(titles[0], "Edited src/app.py")
        self.assertIn("×2", obs[0]["subtitle"])
        self.assertEqual(obs[1]["type"], "change")
        self.assertNotIn("abcd1234secret", json.dumps([dict(o) for o in obs]))
        p = db.execute("SELECT prompt FROM prompts WHERE session_id='c-1'").fetchone()["prompt"]
        self.assertNotIn("secret plan", p)
        sums = db.execute("SELECT * FROM summaries WHERE project='myproj'").fetchall()
        self.assertEqual(len(sums), 1)
        self.assertIn("hello world", sums[0]["completed"])
        self.assertIn("add tests", sums[0]["next_steps"])
        self.assertIn(str(PROJ / "src/app.py"), sums[0]["files_edited"])

        # Codex opens the same folder: it must receive Claude's work.
        out = hook("codex", "session-start", {"session_id": "x-1", "cwd": str(PROJ), "hook_event_name": "SessionStart"})
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("[claude-code] Edited src/app.py", ctx)
        self.assertIn("Changed the greeting", ctx)
        self.assertIn("Next steps", ctx)

        # Codex shell + apply_patch + Stop with last_assistant_message
        cb = {"session_id": "x-1", "cwd": str(PROJ)}
        hook("codex", "prompt", {**cb, "prompt": "rename module"})
        hook("codex", "post-tool", {**cb, "tool_name": "apply_patch", "tool_input": {
            "input": "*** Begin Patch\n*** Update File: src/app.py\n@@\n-print('hi')\n+print('hey')\n*** End Patch"}})
        hook("codex", "post-tool", {**cb, "tool_name": "Bash", "tool_input": {"command": ["bash", "-lc", "pytest -q"]},
                                    "tool_response": "2 passed"})
        hook("codex", "post-tool", {**cb, "tool_name": "Bash", "tool_input": {"command": "printf hi > hello.txt"}})
        hook("codex", "stop", {**cb, "last_assistant_message": "Renamed and tests pass."})
        rows = db.execute("SELECT agent, title FROM observations WHERE agent='codex'").fetchall()
        self.assertEqual({r["title"] for r in rows}, {"Edited src/app.py", "Ran `pytest -q`", "Ran `printf hi > hello.txt`"})
        self.assertEqual(db.execute("SELECT type FROM observations WHERE title='Ran `printf hi > hello.txt`'").fetchone()[0], "change")

        # Claude Code reading the file again gets the file-context hint (sent from PostToolUse)
        out = hook("claude-code", "post-tool", {"session_id": "c-2", "cwd": str(PROJ), "tool_name": "Read",
                                                "tool_input": {"file_path": str(PROJ / "src/app.py")}})
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PostToolUse")
        self.assertIn("earlier work on src/app.py", hso["additionalContext"])
        self.assertEqual(hook("claude-code", "pre-tool", {"session_id": "c-2", "cwd": str(PROJ), "tool_name": "Read",
                                                          "tool_input": {"file_path": str(PROJ / "src/app.py")}}), "")


class T02_GeminiCursor(unittest.TestCase):
    def test_gemini(self):
        g = {"session_id": "g-1", "cwd": str(PROJ), "transcript_path": "/nonexistent"}
        self.assertIn("additionalContext", hook("gemini", "session-start", {**g, "hook_event_name": "SessionStart"}))
        hook("gemini", "post-tool", {**g, "tool_name": "write_file",
                                     "tool_input": {"file_path": "README.md", "content": "# Docs"}, "tool_response": {}})
        hook("gemini", "stop", {**g, "prompt": "write docs", "prompt_response": "Wrote README."})
        db = amem.connect()
        s = db.execute("SELECT * FROM summaries WHERE agent='gemini'").fetchone()
        self.assertEqual(s["request"], "write docs")
        self.assertEqual(s["completed"], "Wrote README.")
        self.assertTrue(db.execute("SELECT 1 FROM observations WHERE agent='gemini' AND title='Wrote README.md'").fetchone())

    def test_cursor(self):
        c = {"conversation_id": "cu-1", "workspace_roots": [str(PROJ)]}
        out = hook("cursor", "prompt", {**c, "hook_event_name": "beforeSubmitPrompt", "prompt": "hello"})
        self.assertEqual(json.loads(out), {"continue": True})
        rules = PROJ / ".cursor" / "rules" / "absolute-memory-context.mdc"
        self.assertIn("alwaysApply: true", rules.read_text())
        self.assertIn("[claude-code]", rules.read_text())
        hook("cursor", "post-tool", {**c, "hook_event_name": "afterFileEdit", "file_path": str(PROJ / "src/app.py"),
                                     "edits": [{"old_string": "a", "new_string": "b"}]})
        hook("cursor", "post-tool", {**c, "hook_event_name": "afterShellExecution", "command": "npm install left-pad",
                                     "output": "added 1"})
        hook("cursor", "stop", {**c, "hook_event_name": "stop", "status": "completed"})
        db = amem.connect()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM observations WHERE agent='cursor'").fetchone()[0], 2)

    def test_garbage_input_never_fails(self):
        r = subprocess.run([sys.executable, str(AMEM), "hook", "claude-code", "post-tool"], input="not json{",
                           capture_output=True, text=True, env=os.environ)
        self.assertEqual(r.returncode, 0)
        r = subprocess.run([sys.executable, str(AMEM), "hook", "claude-code", "nope"], input="{}",
                           capture_output=True, text=True, env=os.environ)
        self.assertEqual(r.returncode, 0)


class T03_SearchCliMcp(unittest.TestCase):
    def test_search_get_timeline(self):
        db = amem.connect()
        hits = amem.search(db, "app.py", "myproj")
        self.assertTrue(any(h["kind"] == "obs" for h in hits))
        self.assertTrue(amem.search(db, "greeting", None, kind="sum"))
        self.assertTrue(amem.search(db, "rename", None, kind="prompt"))
        self.assertEqual(amem.search(db, 'weird "quote (paren', None), [])  # no FTS syntax errors
        oid = hits[0]["id"]
        self.assertIn(f"#{oid}", amem.get_items(db, [oid])[0])
        self.assertTrue(amem.timeline(db, oid))
        out = cli("search", "greeting", cwd=str(PROJ))
        self.assertIn("S", out)
        self.assertIn("Saved #", cli("save", "Always run pytest -q before committing", "--title", "test rule",
                                     "--project", "myproj"))
        self.assertIn("test rule", cli("context", "--project", "myproj"))
        cli("work", "release", "--set", '{"task":"tag v1","status":"doing"}', "--project", "myproj")
        self.assertIn("[doing] tag v1", cli("context", "--project", "myproj"))
        cli("work", "release", "--set", '{"status":"done"}', "--project", "myproj")
        self.assertNotIn("tag v1", cli("context", "--project", "myproj"))
        self.assertIn("myproj", cli("projects"))

    def test_mcp(self):
        p = subprocess.Popen([sys.executable, str(AMEM), "mcp", "--agent", "codex"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True, env=os.environ, cwd=str(PROJ))

        def rpc(i, method, params=None):
            p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}) + "\n")
            p.stdin.flush()
            return json.loads(p.stdout.readline())
        try:
            r = rpc(1, "initialize", {"protocolVersion": "2025-06-18"})
            self.assertEqual(r["result"]["serverInfo"]["name"], "absolute-memory")
            p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            names = {t["name"] for t in rpc(2, "tools/list")["result"]["tools"]}
            self.assertTrue({"search", "timeline", "get_observations", "save_memory", "work_state_write"} <= names)
            r = rpc(3, "tools/call", {"name": "search", "arguments": {"query": "app.py"}})
            self.assertIn("Edited src/app.py", r["result"]["content"][0]["text"])
            r = rpc(4, "tools/call", {"name": "save_memory", "arguments": {"text": "codex learned X"}})
            self.assertIn("myproj", r["result"]["content"][0]["text"])
            r = rpc(5, "tools/call", {"name": "nope", "arguments": {}})
            self.assertTrue(r["result"]["isError"])
            self.assertIn("error", rpc(6, "bogus/method"))
        finally:
            p.stdin.close()
            p.wait(10)
            p.stdout.close()


class T05_Dashboard(unittest.TestCase):
    def test_dashboard(self):
        port = 38900 + os.getpid() % 500
        threading.Thread(target=amem.dashboard, args=(port,), daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "/api/stats", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        self.assertIn(b"Absolute-Memory", urllib.request.urlopen(base + "/").read())
        projects = json.loads(urllib.request.urlopen(base + "/api/projects").read())
        mp = next(p for p in projects if p["project"] == "myproj")
        self.assertIn("claude-code", mp["agents"])
        self.assertIn("codex", mp["agents"])
        self.assertIn(str(PROJ), mp["folders"])
        rows = json.loads(urllib.request.urlopen(base + "/api/search?project=myproj&kind=obs").read())
        self.assertTrue(rows)
        req = urllib.request.Request(base + "/api/delete", data=json.dumps({"kind": "obs", "id": rows[0]["id"]}).encode(),
                                     method="POST")
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 403)  # no CSRF header
        req.add_header("X-AMEM", "1")
        self.assertTrue(json.loads(urllib.request.urlopen(req).read())["ok"])
        req = urllib.request.Request(base + "/api/stats", headers={"Host": "evil.example"})
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(req)


class T06_Units(unittest.TestCase):
    def test_redaction(self):
        s = amem.clean("key sk-abcdefghijklmnopqrstuv and password=hunter22 <private>x</private> ghp_" + "a" * 30)
        for bad in ("sk-abc", "hunter22", ">x<", "ghp_aaaa"):
            self.assertNotIn(bad, s)

    def test_shell_classification(self):
        ro = ["ls -la", "cat a | grep b", "git status", "cd x && git log -3", "sed -n 1,5p f"]
        for c in ro:
            self.assertTrue(amem.READ_ONLY_RE.match(c) and not amem.WRITE_REDIRECT_RE.search(c), c)
        for c in ["echo hi > f.txt", "python3 x.py", "npm install"]:
            self.assertFalse(amem.READ_ONLY_RE.match(c) and not amem.WRITE_REDIRECT_RE.search(c), c)
        self.assertFalse(amem.WRITE_REDIRECT_RE.search("ls 2>&1"))
        self.assertFalse(amem.WRITE_REDIRECT_RE.search("ls >/dev/null"))

    def test_project_of(self):
        self.assertEqual(amem.project_of(str(PROJ / "src")), ("myproj", str(PROJ)))


class T07_Semantic(unittest.TestCase):
    """Fake Ollama /api/embed: synonyms share a dimension so meaning matches without shared keywords."""
    def test_hybrid_semantic_search(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        groups = [("login", "signin", "auth", "authentication"), ("crash", "freeze", "hang"), ("database", "sqlite")]

        def vec(text):
            words = text.lower().replace("-", " ").split()
            return [float(sum(w.strip(".,") in g for w in words)) + 0.01 for g in groups] + [0.01] * 5

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                out = json.dumps({"embeddings": [vec(x) for x in body["input"]]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        sp = Path(os.environ["AMEM_HOME"]) / "settings.json"
        old = sp.read_text()
        sp.write_text(json.dumps({"ollama_url": f"http://127.0.0.1:{srv.server_port}", "embedding": "ollama"}))
        try:
            db = amem.connect()
            i, _ = amem.save_memory(db, "Users could not signin after the auth token refresh change", "signin broke",
                                    "semproj")
            amem.save_memory(db, "The sqlite database grew to 2GB", "big database", "semproj")
            self.assertGreaterEqual(amem.embed_backfill(db), 2)
            hits = amem.search(db, "login problem", "semproj", kind="obs")
            self.assertTrue(hits and hits[0]["id"] == i, hits)  # no keyword overlap, found by meaning
            self.assertEqual(amem.embed_backfill(db), 0)  # idempotent
        finally:
            sp.write_text(old)
            srv.shutdown()
        self.assertEqual(amem.semantic_ids(amem.connect(), "login", "semproj"), [])  # Ollama down -> FTS only


class T08_Features(unittest.TestCase):
    def test_extra_tools(self):
        db = amem.connect()
        call = lambda n, a: amem.mcp_call(n, a, "claude-code")
        self.assertIn("search(query)", call("important_workflow", {}))
        out = call("dumb_search", {"query": "app.py", "project": "myproj"})
        self.assertIn("Index:", out)
        self.assertIn("Narrative:", out)
        oid = amem.search(db, "pytest", "myproj", kind="obs")[0]["id"]
        raw = call("get_tool_uses", {"ids": [f"O{oid}"]})
        self.assertIn("pytest -q", raw)
        self.assertIn("2 passed", raw)
        eid = raw.split()[0]
        self.assertIn(eid, call("get_tool_uses", {"ids": [eid]}))
        ctx = call("session_start_context", {"project": "myproj", "platformSource": "codex"})
        self.assertIn("[codex]", ctx)
        self.assertNotIn("[claude-code] Edited", ctx)
        self.assertIn("Stats:", ctx)
        # subagent stop
        hook("claude-code", "subagent-stop", {"session_id": "c-1", "cwd": str(PROJ), "agent_type": "Explore",
                                              "last_assistant_message": "Found the router in src/app.py"})
        self.assertTrue(db.execute("SELECT 1 FROM observations WHERE title LIKE 'Subagent Explore reported:%'").fetchone())

    def test_code_tools(self):
        src = PROJ / "src"
        (src / "svc.py").write_text("import os\n\n@dec\nclass Store:\n    def get(self, k):\n        return k\n\n"
                                    "    async def put(self, k, v):\n        pass\n\ndef helper():\n    return 1\n")
        (src / "api.ts").write_text("export class Api {\n  constructor(private x: number) {}\n  fetchUser(id: string): "
                                    "Promise<User> {\n    if (id) { return get(id); }\n    return null;\n  }\n}\n"
                                    "export const handler = async (req) => {\n  return 1;\n};\nfunction plain() {\n  return '}';\n}\n")
        (src / "Svc.java").write_text("public class Svc {\n    public int add(int a, int b) {\n        return a + b;\n    }\n}\n")
        call = lambda n, a: amem.mcp_call(n, a, "claude-code")
        o = amem.code_outline(str(src / "svc.py"))
        self.assertIn("3-9 class class Store", o)
        self.assertIn("method", o)
        self.assertIn("async def put", amem.code_unfold(str(src / "svc.py"), "Store.put"))
        t = amem.code_outline(str(src / "api.ts"))
        for name in ("Api", "fetchUser", "handler", "plain"):
            self.assertIn(name, t)
        u = amem.code_unfold(str(src / "api.ts"), "fetchUser")
        self.assertIn("return null;", u)
        self.assertNotIn("handler", u)
        self.assertIn("return '}';", amem.code_unfold(str(src / "api.ts"), "plain"))
        self.assertIn("return a + b;", amem.code_unfold(str(src / "Svc.java"), "add"))
        r = call("smart_search", {"query": "fetchUser", "path": str(PROJ)})
        self.assertTrue(r.startswith("src/api.ts:3-"), r)
        self.assertIn("not found", amem.code_unfold(str(src / "svc.py"), "nope"))

    def test_corpus(self):
        seed_legacy()
        call = lambda n, a: amem.mcp_call(n, a, "claude-code")
        self.assertIn("built with", call("build_corpus", {"name": "legacy bugs", "project": "legacy", "types": "bugfix",
                                                          "description": "login bugs"}))
        self.assertIn("legacy bugs", call("list_corpora", {}))
        self.assertIn("Fixed the flaky login test", call("prime_corpus", {"name": "legacy bugs"}))
        self.assertIn("Fixed the flaky login test", call("query_corpus", {"name": "legacy bugs", "question": "flaky login"}))
        self.assertIn("built with", call("rebuild_corpus", {"name": "legacy bugs"}))
        with self.assertRaises(ValueError):
            call("prime_corpus", {"name": "missing"})
        with self.assertRaises(ValueError):
            call("build_corpus", {"name": "../.."})


class T09_LLMWriter(unittest.TestCase):
    def test_llm_compress_replaces_plain_notes(self):
        fake = Path(TMP) / "fake_llm.py"
        seen = Path(TMP) / "fake_llm_prompt.txt"
        fake.write_text("import sys, json, os\n"
                        f"open({str(seen)!r}, 'w').write(sys.stdin.read() + '\\nDISABLE=' + os.environ.get('AMEM_DISABLE', ''))\n"
                        "print('Sure! ```json')\n"
                        "print(json.dumps({'learned': 'Retry needs jitter', 'next_steps': 'add metrics',"
                        " 'observations': [{'type': 'bugfix', 'title': 'Fixed retry storm in fetcher by adding jitter',"
                        " 'subtitle': 's', 'facts': ['backoff=2s token=abcd1234secret'], 'narrative': 'n',"
                        " 'concepts': ['problem-solution'], 'files_modified': ['src/fetch.py']}]}))\n"
                        "print('```')\n")
        sp = Path(os.environ["AMEM_HOME"]) / "settings.json"
        old = sp.read_text()
        sp.write_text(json.dumps({"ollama_url": "http://127.0.0.1:9", "embedding": "off", "llm_command": f"{sys.executable} {fake}"}))
        try:
            b = {"session_id": "llm-1", "cwd": str(PROJ)}
            hook("claude-code", "prompt", {**b, "prompt": "fix the retry storm"})
            hook("claude-code", "post-tool", {**b, "tool_name": "Edit", "tool_input": {
                "file_path": str(PROJ / "src/fetch.py"), "new_string": "sleep(backoff + random())"}})
            db = amem.connect()
            sid = db.execute("SELECT id FROM summaries WHERE session_id='llm-1'").fetchone()
            self.assertIsNone(sid)
            # run stop synchronously through the API (the hook spawns it detached)
            hook("claude-code", "stop", {**b, "last_assistant_message": "Added jitter to the retry backoff."})
            sid = db.execute("SELECT id FROM summaries WHERE session_id='llm-1'").fetchone()["id"]
            for _ in range(100):  # detached compress finishes
                if db.execute("SELECT 1 FROM observations WHERE source='llm' AND session_id='llm-1'").fetchone():
                    break
                time.sleep(0.1)
            self.assertEqual(amem.compress_summary(sid), "ok: 1 observations")  # idempotent rerun
            rows = db.execute("SELECT * FROM observations WHERE session_id='llm-1'").fetchall()
            self.assertEqual([(r["source"], r["type"]) for r in rows], [("llm", "bugfix")])  # plain note replaced
            self.assertNotIn("abcd1234secret", rows[0]["facts"])
            self.assertIn("Retry needs jitter", db.execute("SELECT learned FROM summaries WHERE id=?", (sid,)).fetchone()[0])
            prompt = seen.read_text()
            self.assertIn("fix the retry storm", prompt)
            self.assertIn("sleep(backoff + random())", prompt)
            self.assertIn("DISABLE=1", prompt)  # recursion guard passed to the writer
            # writer failure keeps plain notes
            sp.write_text(json.dumps({"ollama_url": "http://127.0.0.1:9", "embedding": "off", "llm_command": "false"}))
            hook("claude-code", "prompt", {**b, "prompt": "second"})
            hook("claude-code", "post-tool", {**b, "tool_name": "Write", "tool_input": {"file_path": str(PROJ / "x.txt"), "content": "x"}})
            hook("claude-code", "stop", {**b, "last_assistant_message": "wrote x"})
            s2 = db.execute("SELECT id FROM summaries WHERE session_id='llm-1' AND prompt_number=2").fetchone()["id"]
            self.assertEqual(amem.compress_summary(s2), "no JSON")
            self.assertTrue(db.execute("SELECT 1 FROM observations WHERE source='live' AND session_id='llm-1' AND prompt_number=2").fetchone())
        finally:
            sp.write_text(old)
        r = subprocess.run([sys.executable, str(AMEM), "hook", "claude-code", "prompt"], input='{"session_id":"z","prompt":"x"}',
                           capture_output=True, text=True, env={**os.environ, "AMEM_DISABLE": "1"})
        self.assertEqual(r.returncode, 0)
        self.assertIsNone(amem.connect().execute("SELECT 1 FROM sessions WHERE session_id='z'").fetchone())


class T10_Headsup(unittest.TestCase):
    def test_headsup_and_summary(self):
        out = json.loads(hook("claude-code", "session-start", {"session_id": "hu-1", "cwd": str(PROJ)}))
        msg = out["systemMessage"]
        self.assertIn("🧠 Absolute-Memory · myproj ·", msg)
        self.assertIn("by agent:", msg)
        self.assertIn("by date:", msg)
        self.assertIn("loaded into this session:", msg)
        self.assertNotIn("observations + 0 summaries (~0 tokens)", msg)
        self.assertIn("additionalContext", json.dumps(out))
        empty = json.loads(hook("codex", "session-start", {"session_id": "hu-2", "cwd": str(Path(TMP) / "fresh")}))
        self.assertIn("no memory yet", empty["systemMessage"])
        table = cli("summary", "--project", "myproj")
        self.assertIn("Date", table)
        self.assertRegex(table, r"\d{4}-\d{2}-\d{2}\s+\d+\s+\d+")


FAKE_LLM = """import sys, json, os
p = sys.stdin.read()
open(os.environ.get('FAKE_LOG', '/dev/null'), 'a').write(p + '\\n=====\\n')
if 'knowledge agent' in p:
    print('The login test was flaky because of a race (#1).')
else:
    print(json.dumps({'learned': 'L', 'next_steps': '', 'observations': [
        {'type': 'discovery', 'title': os.environ.get('FAKE_TITLE', 'Cache layer evicts on write'), 'subtitle': 's',
         'facts': [os.environ.get('FAKE_FACT', 'fact one')], 'narrative': 'n', 'concepts': ['gotcha']}]}))
"""


class T11_FeaturesRound2(unittest.TestCase):
    def setUp(self):
        self.fake = Path(TMP) / "fake_llm2.py"
        self.fake.write_text(FAKE_LLM)
        self.sp = Path(os.environ["AMEM_HOME"]) / "settings.json"
        self.old = self.sp.read_text()
        self.sp.write_text(json.dumps({"ollama_url": "http://127.0.0.1:9", "embedding": "off",
                                       "llm_command": f"{sys.executable} {self.fake}", "compress_every_tools": 0}))

    def tearDown(self):
        self.sp.write_text(self.old)
        for k in ("FAKE_TITLE", "FAKE_FACT", "FAKE_LOG"):
            os.environ.pop(k, None)

    def turn(self, sid, n_prompt, text):
        b = {"session_id": sid, "cwd": str(PROJ)}
        hook("claude-code", "prompt", {**b, "prompt": text})
        hook("claude-code", "post-tool", {**b, "tool_name": "Edit", "tool_input": {"file_path": str(PROJ / "src/cache.py"),
                                                                                  "new_string": "evict()"}})
        return b

    def test_dedup_reinforces(self):
        db = amem.connect()
        self.turn("dd-1", 1, "look at the cache")
        self.assertTrue(amem.compress_turn("claude-code", "dd-1", 1).startswith("ok: 1"))
        os.environ["FAKE_FACT"] = "fact two"
        self.turn("dd-2", 1, "cache again")
        self.assertEqual(amem.compress_turn("claude-code", "dd-2", 1), "ok: 0 observations, 1 reinforced")
        rows = db.execute("SELECT * FROM observations WHERE title='Cache layer evicts on write'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["occurrence_count"], 2)
        self.assertIn("fact two", rows[0]["facts"])
        self.assertIn("Cache layer evicts on write ×2", amem.render_context(db, "myproj"))
        self.assertFalse(db.execute("SELECT 1 FROM observations WHERE session_id='dd-2' AND source='live'").fetchone())

    def test_partial_and_modes(self):
        log_ = Path(TMP) / "fake_prompts.log"
        os.environ["FAKE_LOG"] = str(log_)
        os.environ["FAKE_TITLE"] = "Partial finding about the indexer"
        self.turn("pt-1", 1, "index things")
        self.assertTrue(amem.compress_turn("claude-code", "pt-1", 1, partial=True).startswith("ok: 1"))
        self.assertIn("STILL IN PROGRESS", log_.read_text())
        self.assertIn("ALREADY IN MEMORY", log_.read_text())
        self.sp.write_text(json.dumps({**json.loads(self.sp.read_text()), "mode": "general"}))
        os.environ["FAKE_TITLE"] = "General mode finding"
        self.turn("pt-2", 1, "research vendors")
        amem.compress_turn("claude-code", "pt-2", 1)
        self.assertIn("research, writing, analysis", log_.read_text())

    def test_retry_queue(self):
        db = amem.connect()
        self.sp.write_text(json.dumps({**json.loads(self.sp.read_text()), "llm_command": "false"}))
        self.turn("rq-1", 1, "queue me")
        self.assertEqual(amem.compress_turn("claude-code", "rq-1", 1), "no JSON")
        self.assertIn("claude-code\trq-1\t1", amem._pending(db))
        os.environ["FAKE_TITLE"] = "Recovered after retry"
        self.sp.write_text(json.dumps({**json.loads(self.sp.read_text()), "llm_command": f"{sys.executable} {self.fake}"}))
        self.assertIn("ok: 1", amem.compress_pending())
        self.assertNotIn("claude-code\trq-1\t1", amem._pending(db))

    def test_corpus_llm_answer(self):
        seed_legacy()
        call = lambda n, a: amem.mcp_call(n, a, "claude-code")
        call("build_corpus", {"name": "legacy2", "project": "legacy"})
        out = call("query_corpus", {"name": "legacy2", "question": "why was login flaky"})
        self.assertIn("race (#1)", out)
        self.assertIn("sources:", out)


class T11b_ChildEnv(unittest.TestCase):
    def test_child_env_sets_then_restores(self):
        os.environ.pop("AMEM_DISABLE", None)
        os.environ["CLAUDE_CONFIG_DIR"] = "/keep"
        code = "import os;print(os.environ['CLAUDE_CONFIG_DIR'], os.environ.get('AMEM_DISABLE'))"
        self.assertEqual(amem.run([sys.executable, "-c", code], config_dir="/tmp/x")[1], "/tmp/x None")
        with amem.child_env(disable=True):
            self.assertEqual(os.environ["AMEM_DISABLE"], "1")
        self.assertNotIn("AMEM_DISABLE", os.environ)
        self.assertEqual(os.environ.pop("CLAUDE_CONFIG_DIR"), "/keep")


class T13_SkillsOnly(unittest.TestCase):
    """The skills-only plugin's snippets work, and its schema.md matches what amem.py creates."""
    LITE = Path(__file__).resolve().parent.parent / "skills-only" / "skills"

    def snippets(self, skill):
        return re.findall(r"<<'PY'\n(.*?)\nPY\n", (self.LITE / skill / "SKILL.md").read_text(), re.S)

    def run_py(self, code, home, *args):
        r = subprocess.run([sys.executable, "-", *args], input=code, capture_output=True, text=True,
                           cwd=home, env={**os.environ, "HOME": str(home)})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_skills_only(self):
        home = Path(tempfile.mkdtemp())
        save, = self.snippets("mem-save")
        out = self.run_py(save, home, "decision", "Use WAL mode", "We chose WAL for concurrent agents.",
                          str(self.LITE / "mem-save" / "schema.md"))
        self.assertIn("Saved #1", out)
        lite_db = sqlite3.connect(home / ".absolute-memory" / "memory.db")
        full_home = Path(tempfile.mkdtemp())
        old = amem.DB_PATH, amem.HOME
        amem.HOME, amem.DB_PATH = full_home, full_home / "memory.db"
        try:
            amem.connect()
            full = sqlite3.connect(full_home / "memory.db")
            shape = lambda d: sorted(d.execute("SELECT type, name FROM sqlite_master").fetchall())
            cols = lambda d, t: [r[1] for r in d.execute(f"PRAGMA table_info({t})")]
            self.assertEqual(shape(lite_db), shape(full))
            for table in ("observations", "events", "summaries"):
                self.assertEqual(sorted(cols(lite_db, table)), sorted(cols(full, table)))
        finally:
            amem.DB_PATH, amem.HOME = old
            amem._LOCAL.db = None
        search, details = self.snippets("mem-search")
        self.assertIn("#1 ", self.run_py(search, home, "WAL concurrent", "all"))
        self.assertIn("narrative: We chose WAL", self.run_py(details, home, "1"))
        report, = self.snippets("mem-report")
        self.assertIn("decision: Use WAL mode", self.run_py(report, home, "1", "all"))


MINILM = Path.home() / ".cache/chroma/onnx_models/all-MiniLM-L6-v2/onnx"


class T12_LocalEmbedder(unittest.TestCase):
    def test_local_embedder_never_downloads(self):
        sp = Path(os.environ["AMEM_HOME"]) / "settings.json"
        old = sp.read_text()
        try:  # not set up -> no local provider, and nothing is started or fetched
            sp.write_text(json.dumps({"embedding": "local"}))
            self.assertIsNone(amem._local_embedder_cmd())
            self.assertEqual(amem.embed_provider(), (None, None))
            sp.write_text(json.dumps({"embedding": "local", "embedding_python": sys.executable,
                                      "embedding_model_dir": str(Path(os.environ["AMEM_HOME"]) / "no-model")}))
            self.assertIsNone(amem._local_embedder_cmd())  # python set but model files missing
        finally:
            sp.write_text(old)
        src = (Path(amem.APP_DIR) / "embedder.py").read_text() + Path(amem.__file__).read_text()
        for banned in ("urlretrieve", '"--with"', "chroma-onnx-models"):
            self.assertNotIn(banned, src)

    @unittest.skipUnless(os.environ.get("AMEM_TEST_EMBED_PYTHON") and MINILM.joinpath("model.onnx").exists(),
                         "set AMEM_TEST_EMBED_PYTHON to a python with onnxruntime+tokenizers+numpy and have the model")
    def test_local_minilm(self):
        sp = Path(os.environ["AMEM_HOME"]) / "settings.json"
        old = sp.read_text()
        sp.write_text(json.dumps({"embedding": "local", "embedding_python": os.environ["AMEM_TEST_EMBED_PYTHON"]}))
        try:
            self.assertEqual(amem.embed_provider(), ("minilm-l6", "local"))
            v = amem.embed_texts(["login problem", "users could not sign in after the auth change", "sqlite file size"])
            self.assertEqual(len(v[0]), 384)
            dot = lambda a, b: sum(x * y for x, y in zip(a, b))
            self.assertGreater(dot(v[0], v[1]), dot(v[0], v[2]))
            db = amem.connect()
            i, _ = amem.save_memory(db, "Users could not sign in after the OAuth token refresh change", "sign-in broke",
                                    "embproj")
            amem.save_memory(db, "The sqlite file grew to 2GB", "db size", "embproj")
            self.assertGreaterEqual(amem.embed_backfill(db), 2)
            self.assertEqual(amem.search(db, "login failure", "embproj", kind="obs")[0]["id"], i)
        finally:
            sp.write_text(old)
            p = amem._EMB.pop("proc", None)
            if p:
                p.kill()
                p.wait()


if __name__ == "__main__":
    unittest.main(verbosity=2)
