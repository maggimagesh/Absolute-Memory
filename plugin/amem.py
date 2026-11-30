#!/usr/bin/env python3
"""Absolute-Memory: local, unlimited memory shared by every coding agent on this machine.

One file, Python stdlib only. Storage: SQLite + FTS5 in ~/.absolute-memory/memory.db.
Agents: Claude Code, Codex, Gemini CLI, Cursor (hooks + MCP), anything else via the CLI.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

VERSION = "1.0.0"
APP_DIR = Path(__file__).resolve().parent
REPO_DIR = APP_DIR.parent
HOME = Path(os.environ.get("AMEM_HOME") or (Path.home() / ".absolute-memory"))
DB_PATH = HOME / "memory.db"
AGENTS = ("claude-code", "codex", "gemini", "cursor", "antigravity")

DEFAULT_SETTINGS = {
    "context_observations": 30,   # observations injected at session start
    "context_summaries": 2,       # session summaries injected at session start
    "context_max_chars": 9000,    # hard cap on injected context (~2.2k tokens)
    "dashboard_port": 37800,
    "llm_command": "",            # optional local compressor, e.g. "ollama run qwen2.5:7b"
    "exclude_projects": [],
    "show_headsup": True,         # visible memory summary in the terminal at session start
    "embedding": "auto",          # semantic search: auto | local (MiniLM, bring your own Python + model) | ollama | off
    "embedding_model": "nomic-embed-text",  # model name when embedding = ollama
    "embedding_python": "",       # local: a python that already has onnxruntime, tokenizers, numpy (nothing is installed)
    "embedding_model_dir": "",    # local: folder with model.onnx + tokenizer.json ("" = ~/.cache/chroma/.../onnx)
    "mode": "code",               # memory-writer style: code | general
    "compress_every_tools": 0,    # also write LLM notes mid-turn every N tool calls (0 = only at turn end; costs tokens)
    "ollama_url": "http://127.0.0.1:11434",
    "max_field_chars": 4000,
}

TYPE_ICON = {
    "session": "🎯", "bugfix": "●", "feature": "◆", "refactor": "↻", "change": "✓",
    "discovery": "○", "decision": "⚖", "security_alert": "⚠", "security_note": "⚷",
    "sensitive": "⊘", "note": "✎", "config": "⚙",
}


# ---------------------------------------------------------------- utilities

def now_ms():
    return int(time.time() * 1000)


def fmt_day(ms):
    return datetime.fromtimestamp(ms / 1000).strftime("%b %-d, %Y")


def fmt_time(ms):
    return datetime.fromtimestamp(ms / 1000).strftime("%-I:%M%p").lower()


def fmt_dt(ms):
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M")


def settings():
    s = dict(DEFAULT_SETTINGS)
    try:
        s.update(json.loads((HOME / "settings.json").read_text()))
    except (OSError, ValueError):
        pass
    return s


def log(msg):
    try:
        (HOME / "logs").mkdir(parents=True, exist_ok=True)
        with open(HOME / "logs" / "amem.log", "a") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")
    except OSError:
        pass


PRIVATE_RE = re.compile(r"<private>.*?</private>", re.S | re.I)
SECRET_RES = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,}"
               r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9\-]{10,}|AIza[0-9A-Za-z_\-]{30,})"),
]
KV_SECRET_RE = re.compile(r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)(\s*[:=]\s*)(['\"]?)[^\s'\",;`]{4,}")


def clean(s, limit=None):
    """Strip <private> blocks and obvious secrets, then truncate."""
    if s is None:
        return ""
    if not isinstance(s, str):
        s = json.dumps(s, ensure_ascii=False)
    s = PRIVATE_RE.sub("[private]", s)
    for r in SECRET_RES:
        s = r.sub("[REDACTED]", s)
    s = KV_SECRET_RE.sub(lambda m: m.group(1) + m.group(2) + m.group(3) + "[REDACTED]", s)
    limit = limit or settings()["max_field_chars"]
    if len(s) > limit:
        s = s[:limit] + " …[truncated]"
    return s


def short(s, n=100):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def jl(v):
    """Parse a JSON list column defensively."""
    if not v:
        return []
    if isinstance(v, list):
        return v
    try:
        r = json.loads(v)
        return r if isinstance(r, list) else [r]
    except ValueError:
        return [v]


def project_of(cwd):
    """(project name, project root). Root = nearest git root below $HOME, else cwd."""
    try:
        p = Path(cwd or os.getcwd()).expanduser().resolve()
    except OSError:
        p = Path(cwd or ".")
    home = Path.home().resolve()
    for d in [p, *p.parents]:
        if d == home or d == Path("/"):
            break
        if (d / ".git").exists():
            return (d.name or str(d)), str(d)
    return (p.name or str(p)), str(p)


# ---------------------------------------------------------------- database

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY, agent TEXT NOT NULL, session_id TEXT NOT NULL, project TEXT NOT NULL,
  cwd TEXT, started_at INTEGER NOT NULL, ended_at INTEGER, status TEXT DEFAULT 'active',
  prompt_count INTEGER DEFAULT 0, source TEXT DEFAULT 'live', UNIQUE(agent, session_id));
CREATE TABLE IF NOT EXISTS prompts(
  id INTEGER PRIMARY KEY, agent TEXT, session_id TEXT, project TEXT, cwd TEXT, prompt_number INTEGER,
  prompt TEXT, created_at INTEGER NOT NULL, source TEXT DEFAULT 'live', source_id TEXT, UNIQUE(source, source_id));
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, agent TEXT, session_id TEXT, project TEXT, cwd TEXT, prompt_number INTEGER,
  kind TEXT, tool TEXT, target TEXT, detail TEXT, ok INTEGER DEFAULT 1, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS observations(
  id INTEGER PRIMARY KEY, agent TEXT, session_id TEXT, project TEXT NOT NULL, cwd TEXT, prompt_number INTEGER,
  type TEXT NOT NULL, title TEXT, subtitle TEXT, facts TEXT, narrative TEXT, concepts TEXT,
  files_read TEXT, files_modified TEXT, created_at INTEGER NOT NULL, updated_at INTEGER,
  source TEXT DEFAULT 'live', source_id TEXT, UNIQUE(source, source_id));
CREATE TABLE IF NOT EXISTS summaries(
  id INTEGER PRIMARY KEY, agent TEXT, session_id TEXT, project TEXT NOT NULL, cwd TEXT, prompt_number INTEGER,
  request TEXT, investigated TEXT, learned TEXT, completed TEXT, next_steps TEXT, notes TEXT,
  files_read TEXT, files_edited TEXT, created_at INTEGER NOT NULL,
  source TEXT DEFAULT 'live', source_id TEXT, UNIQUE(source, source_id));
CREATE TABLE IF NOT EXISTS work_state(
  id INTEGER PRIMARY KEY, project TEXT NOT NULL, list_name TEXT NOT NULL, fields TEXT NOT NULL, agent TEXT,
  created_at INTEGER NOT NULL, source TEXT DEFAULT 'live', source_id TEXT, UNIQUE(source, source_id));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);

CREATE INDEX IF NOT EXISTS ix_obs_project ON observations(project COLLATE NOCASE, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_obs_session ON observations(agent, session_id);
CREATE INDEX IF NOT EXISTS ix_sum_project ON summaries(project COLLATE NOCASE, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_prompts_session ON prompts(agent, session_id, prompt_number);
CREATE INDEX IF NOT EXISTS ix_events_session ON events(agent, session_id, prompt_number);
CREATE INDEX IF NOT EXISTS ix_sessions_project ON sessions(project COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_ws_project ON work_state(project COLLATE NOCASE, list_name, id);

CREATE VIRTUAL TABLE IF NOT EXISTS obs_fts USING fts5(title, subtitle, narrative, facts, concepts,
  content='observations', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS obs_ai AFTER INSERT ON observations BEGIN
  INSERT INTO obs_fts(rowid, title, subtitle, narrative, facts, concepts)
  VALUES (new.id, new.title, new.subtitle, new.narrative, new.facts, new.concepts); END;
CREATE TRIGGER IF NOT EXISTS obs_ad AFTER DELETE ON observations BEGIN
  INSERT INTO obs_fts(obs_fts, rowid, title, subtitle, narrative, facts, concepts)
  VALUES ('delete', old.id, old.title, old.subtitle, old.narrative, old.facts, old.concepts); END;
CREATE TRIGGER IF NOT EXISTS obs_au AFTER UPDATE ON observations BEGIN
  INSERT INTO obs_fts(obs_fts, rowid, title, subtitle, narrative, facts, concepts)
  VALUES ('delete', old.id, old.title, old.subtitle, old.narrative, old.facts, old.concepts);
  INSERT INTO obs_fts(rowid, title, subtitle, narrative, facts, concepts)
  VALUES (new.id, new.title, new.subtitle, new.narrative, new.facts, new.concepts); END;

CREATE VIRTUAL TABLE IF NOT EXISTS sum_fts USING fts5(request, investigated, learned, completed, next_steps, notes,
  content='summaries', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS sum_ai AFTER INSERT ON summaries BEGIN
  INSERT INTO sum_fts(rowid, request, investigated, learned, completed, next_steps, notes)
  VALUES (new.id, new.request, new.investigated, new.learned, new.completed, new.next_steps, new.notes); END;
CREATE TRIGGER IF NOT EXISTS sum_ad AFTER DELETE ON summaries BEGIN
  INSERT INTO sum_fts(sum_fts, rowid, request, investigated, learned, completed, next_steps, notes)
  VALUES ('delete', old.id, old.request, old.investigated, old.learned, old.completed, old.next_steps, old.notes); END;
CREATE TRIGGER IF NOT EXISTS sum_au AFTER UPDATE ON summaries BEGIN
  INSERT INTO sum_fts(sum_fts, rowid, request, investigated, learned, completed, next_steps, notes)
  VALUES ('delete', old.id, old.request, old.investigated, old.learned, old.completed, old.next_steps, old.notes);
  INSERT INTO sum_fts(rowid, request, investigated, learned, completed, next_steps, notes)
  VALUES (new.id, new.request, new.investigated, new.learned, new.completed, new.next_steps, new.notes); END;

CREATE VIRTUAL TABLE IF NOT EXISTS prompt_fts USING fts5(prompt, content='prompts', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS prompt_ai AFTER INSERT ON prompts BEGIN
  INSERT INTO prompt_fts(rowid, prompt) VALUES (new.id, new.prompt); END;
CREATE TRIGGER IF NOT EXISTS prompt_ad AFTER DELETE ON prompts BEGIN
  INSERT INTO prompt_fts(prompt_fts, rowid, prompt) VALUES ('delete', old.id, old.prompt); END;
CREATE TRIGGER IF NOT EXISTS prompt_au AFTER UPDATE ON prompts BEGIN
  INSERT INTO prompt_fts(prompt_fts, rowid, prompt) VALUES ('delete', old.id, old.prompt);
  INSERT INTO prompt_fts(rowid, prompt) VALUES (new.id, new.prompt); END;
"""


_LOCAL = threading.local()


def connect():
    """One connection per thread (hooks that call each other share it, so they never lock themselves out)."""
    db = getattr(_LOCAL, "db", None)
    if db is not None and getattr(_LOCAL, "path", None) == str(DB_PATH):
        return db
    HOME.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(DB_PATH), timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=15000")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    if db.execute("PRAGMA user_version").fetchone()[0] < 1:
        db.executescript(SCHEMA)
        db.execute("PRAGMA user_version=1")
        db.commit()
    if db.execute("PRAGMA user_version").fetchone()[0] < 2:
        try:
            db.execute("ALTER TABLE events ADD COLUMN input TEXT")
            db.execute("ALTER TABLE events ADD COLUMN tool_use_id TEXT")
        except sqlite3.OperationalError:
            pass  # columns already exist
        db.execute("PRAGMA user_version=2")
        db.commit()
    if db.execute("PRAGMA user_version").fetchone()[0] < 3:
        for ddl in ("ALTER TABLE observations ADD COLUMN title_norm TEXT",
                    "ALTER TABLE observations ADD COLUMN occurrence_count INTEGER DEFAULT 1",
                    "ALTER TABLE observations ADD COLUMN last_reinforced INTEGER"):
            try:
                db.execute(ddl)
            except sqlite3.OperationalError:
                pass
        db.execute("CREATE INDEX IF NOT EXISTS ix_obs_title_norm ON observations(project COLLATE NOCASE, title_norm)")
        db.executemany("UPDATE observations SET title_norm=? WHERE id=?",
                       [(" ".join(re.findall(r"[a-z0-9]+", (t or "").lower())), i)
                        for i, t in db.execute("SELECT id, title FROM observations").fetchall()])
        db.execute("PRAGMA user_version=3")
        db.commit()
    _LOCAL.db, _LOCAL.path = db, str(DB_PATH)
    return db


def meta_get(db, key, default=None):
    r = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def meta_set(db, key, value):
    db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, str(value)))


# ---------------------------------------------------------------- hook input parsing

EDIT_TOOLS = {"edit", "multiedit", "write", "notebookedit", "write_file", "edit_file", "replace", "create_file",
              "str_replace", "str_replace_editor", "search_replace", "apply_patch", "applypatch", "write_to_file",
              "replace_in_file", "insert_edit_into_file"}
READ_TOOLS = {"read", "read_file", "read_many_files", "view", "view_file", "glob", "grep", "ls", "list_directory",
              "search_file_content", "find_files", "codebase_search", "file_search", "list_dir", "grep_search",
              "glob_search", "notebookread"}
SHELL_TOOLS = {"bash", "shell", "exec_command", "run_shell_command", "local_shell", "run_terminal_cmd",
               "shell_command", "unified_exec", "container.exec", "terminal", "run_command"}
WEB_TOOLS = {"webfetch", "websearch", "web_fetch", "google_web_search", "web_search", "fetch"}
PATH_KEYS = ("file_path", "path", "notebook_path", "absolute_path", "filePath", "target_file", "file", "filename")
PATCH_RE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)
READ_ONLY_RE = re.compile(
    r"^\s*(?:cd\s+[^;&|]+(?:&&|;)\s*)*(?:ls|ll|la|cat|bat|head|tail|less|more|grep|egrep|rg|ag|find|fd|tree|pwd|"
    r"echo|printf|which|whereis|type|file|stat|wc|du|df|ps|pgrep|top|htop|free|uptime|env|printenv|date|whoami|id|"
    r"uname|hostname|history|man|help|sed\s+-n|awk|jq|yq|diff|cmp|sleep|true|nl|sort|uniq|cut|tr|column|xxd|od|"
    r"hexdump|readlink|realpath|basename|dirname|test|lsof|ss|netstat|journalctl|systemctl\s+(?:status|is-active|"
    r"list-units|cat)|git\s+(?:status|log|diff|show|branch|remote|rev-parse|ls-files|blame|describe|reflog|"
    r"config\s+--get|tag\s+-l|stash\s+list))\b")
WRITE_REDIRECT_RE = re.compile(r"(?<![0-9&>])>{1,2}(?!&|\s*/dev/null)")
MUTATE_RE = re.compile(
    r"\b(?:git\s+(?:commit|push|pull|merge|rebase|checkout|switch|reset|revert|cherry-pick|stash|tag|clone|init|add|rm|mv)|"
    r"mv|cp|rm|rmdir|mkdir|touch|chmod|chown|ln|tee|sed\s+-i|perl\s+-pi|patch|npm\s+(?:i|install|uninstall|publish|run\s+build)|"
    r"pnpm\s+(?:add|install)|yarn\s+(?:add|install)|pip3?\s+install|uv\s+(?:add|pip)|cargo\s+(?:add|install|build)|"
    r"apt(?:-get)?\s+(?:install|remove)|brew\s+install|docker\s+(?:build|run|rm|compose)|make|mvn|gradle|kubectl\s+apply|"
    r"systemctl\s+(?:start|stop|restart|enable|disable)|crontab|dd|mkfs|curl\s+[^|]*-X\s*(?:POST|PUT|DELETE|PATCH)|"
    r"sqlite3\s+\S+\s+[\"']?(?:insert|update|delete|create|drop|alter))\b", re.I)


def strings_in(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from strings_in(x)
    elif isinstance(v, list):
        for x in v:
            yield from strings_in(x)


def response_text(resp):
    if resp is None:
        return ""
    if isinstance(resp, str):
        try:
            j = json.loads(resp)
            if isinstance(j, (dict, list)):
                return response_text(j)
        except ValueError:
            pass
        return resp
    if isinstance(resp, dict):
        parts = [resp.get(k) for k in ("stdout", "output", "result", "content", "text", "llmContent", "returnDisplay")]
        parts = [p if isinstance(p, str) else response_text(p) for p in parts if p]
        if resp.get("stderr"):
            parts.append("stderr: " + str(resp["stderr"]))
        return "\n".join(parts) if parts else json.dumps(resp, ensure_ascii=False)[:2000]
    if isinstance(resp, list):
        return "\n".join(response_text(x) for x in resp)
    return str(resp)


def shell_command(ti):
    cmd = ti.get("command") or ti.get("cmd") or ti.get("script") or ""
    if isinstance(cmd, list):
        cmd = cmd[2] if len(cmd) >= 3 and cmd[1] in ("-lc", "-c") else " ".join(map(str, cmd))
    return str(cmd)


def tool_paths(ti):
    out = []
    for k in PATH_KEYS:
        v = ti.get(k)
        if isinstance(v, str) and v.strip():
            out.append(v.strip())
    for k in ("paths", "file_paths", "files"):
        v = ti.get(k)
        if isinstance(v, list):
            out += [x for x in v if isinstance(x, str)]
    for s in strings_in(ti):
        if "*** " in s:
            out += [m.strip() for m in PATCH_RE.findall(s)]
    seen, res = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            res.append(p)
    return res


def classify(tool, ti):
    t = (tool or "").lower()
    base = t.split("__")[-1]
    if "absolute-memory" in t or "absolute_memory" in t:
        return "skip", []
    has_patch = any("*** Begin Patch" in s for s in strings_in(ti))
    if base in EDIT_TOOLS or has_patch:
        return "edit", tool_paths(ti)
    if base in SHELL_TOOLS:
        return "shell", [shell_command(ti)]
    if base in READ_TOOLS:
        p = tool_paths(ti) or [str(ti.get("pattern") or ti.get("query") or "")]
        return "read", [x for x in p if x]
    if base in WEB_TOOLS:
        return "web", [str(ti.get("url") or ti.get("query") or ti.get("prompt") or "")]
    return "tool", []


def rel(path, root):
    try:
        p = Path(path)
        if not p.is_absolute():
            return str(path)
        return str(p.resolve().relative_to(Path(root).resolve()))
    except (ValueError, OSError):
        return str(path)


def abspath(path, root):
    p = Path(path).expanduser()
    return str(p if p.is_absolute() else Path(root) / p)


def transcript_last_assistant(path):
    """Best-effort: last assistant text from Claude/Codex/Gemini transcripts."""
    if not path:
        return ""
    try:
        p = Path(path).expanduser()
        size = p.stat().st_size
        with open(p, "rb") as f:
            f.seek(max(0, size - 1_500_000))
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return ""

    def texts(content):
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(c.get("text", "") for c in content
                             if isinstance(c, dict) and c.get("type") in ("text", "output_text") and c.get("text"))
        return ""

    def from_obj(o):
        if not isinstance(o, dict):
            return ""
        if o.get("type") == "assistant" and isinstance(o.get("message"), dict):
            return texts(o["message"].get("content"))
        pl = o.get("payload")
        if isinstance(pl, dict):
            if pl.get("type") == "message" and pl.get("role") == "assistant":
                return texts(pl.get("content"))
            if pl.get("type") in ("agent_message", "task_complete"):
                return pl.get("message") or pl.get("last_agent_message") or ""
        if o.get("type") in ("gemini", "model") or o.get("role") in ("model", "assistant"):
            c = o.get("content") or o.get("parts") or o.get("text")
            if isinstance(c, list):
                return "\n".join(x.get("text", "") if isinstance(x, dict) else str(x) for x in c)
            return c if isinstance(c, str) else ""
        return ""

    for line in reversed(data.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            t = from_obj(json.loads(line))
        except ValueError:
            continue
        if t and t.strip():
            return t.strip()
    try:  # whole-file JSON (Gemini chat files)
        j = json.loads(data)
        msgs = j.get("messages", []) if isinstance(j, dict) else j
        for m in reversed(msgs if isinstance(msgs, list) else []):
            t = from_obj(m)
            if t and t.strip():
                return t.strip()
    except ValueError:
        pass
    return ""


# ---------------------------------------------------------------- hooks

class Ctx:
    def __init__(self, agent, d):
        self.agent = agent
        self.data = d
        self.session_id = str(d.get("session_id") or d.get("conversation_id") or d.get("sessionId")
                              or d.get("thread_id") or os.environ.get("CODEX_THREAD_ID") or "")
        roots = d.get("workspace_roots") or []
        cwd = d.get("cwd") or (roots[0] if roots else None) or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
        self.cwd = str(cwd)
        self.project, self.root = project_of(self.cwd)
        if not self.session_id:
            # no session id from host: one session per agent+folder per day
            self.session_id = f"{agent}-{hashlib.sha1(self.root.encode()).hexdigest()[:8]}-{time.strftime('%Y%m%d')}"


def ensure_session(db, c):
    db.execute("INSERT OR IGNORE INTO sessions(agent, session_id, project, cwd, started_at) VALUES(?,?,?,?,?)",
               (c.agent, c.session_id, c.project, c.root, now_ms()))
    return db.execute("SELECT * FROM sessions WHERE agent=? AND session_id=?", (c.agent, c.session_id)).fetchone()


def excluded(project):
    return project in (settings().get("exclude_projects") or [])


def hook_session_start(c):
    db = connect()
    ensure_session(db, c)
    db.commit()
    if embed_provider()[0]:  # backfill vectors in the background; no-op if the provider is unavailable
        spawn_detached([sys.executable, str(Path(__file__).resolve()), "embed", "--limit", "2000"])
    text = render_context(db, c.project)
    if settings().get("llm_command") and meta_get(db, "compress_pending", "[]") not in ("[]", ""):
        spawn_detached([sys.executable, str(Path(__file__).resolve()), "compress-pending"])
    if c.agent == "cursor":
        write_cursor_rules(c.root, text)
        return None
    out = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}
    if settings().get("show_headsup"):
        out["systemMessage"] = render_headsup(db, c.project, text)
    return json.dumps(out, ensure_ascii=False)


def hook_prompt(c):
    prompt = c.data.get("prompt") or c.data.get("user_prompt") or c.data.get("text") or ""
    db = connect()
    s = ensure_session(db, c)
    n = (s["prompt_count"] or 0) + 1
    db.execute("UPDATE sessions SET prompt_count=?, status='active' WHERE id=?", (n, s["id"]))
    db.execute("INSERT OR IGNORE INTO prompts(agent, session_id, project, cwd, prompt_number, prompt, created_at, source_id)"
               " VALUES(?,?,?,?,?,?,?,?)",
               (c.agent, c.session_id, c.project, c.root, n, clean(prompt, 8000), now_ms(), f"{c.agent}:{c.session_id}:{n}"))
    db.commit()
    if c.agent == "cursor":
        write_cursor_rules(c.root, render_context(db, c.project))
        return json.dumps({"continue": True})
    return None


def hook_pre_tool(c, event="PreToolUse"):
    """Inject what memory already knows about a file an agent reads (Claude Code)."""
    if c.agent != "claude-code":
        return None
    kind, targets = classify(c.data.get("tool_name"), c.data.get("tool_input") or {})
    if kind != "read" or not targets or not Path(abspath(targets[0], c.root)).is_file():
        return None
    path = abspath(targets[0], c.root)
    db = connect()
    seen = db.execute("SELECT 1 FROM events WHERE agent=? AND session_id=? AND kind='filectx' AND target=?",
                      (c.agent, c.session_id, path)).fetchone()
    if seen:
        return None
    like = "%" + Path(path).name + "%"
    rows = db.execute(
        "SELECT id, created_at, agent, type, title, files_modified, files_read FROM observations "
        "WHERE project=? COLLATE NOCASE AND (files_modified LIKE ? OR files_read LIKE ?) AND session_id != ? "
        "ORDER BY created_at DESC LIMIT 40", (c.project, like, like, c.session_id)).fetchall()
    rows = [r for r in rows if any(f == path or f.endswith("/" + rel(path, c.root)) or rel(f, c.root) == rel(path, c.root)
                                   for f in jl(r["files_modified"]) + jl(r["files_read"]))][:6]
    db.execute("INSERT INTO events(agent, session_id, project, cwd, kind, target, created_at) VALUES(?,?,?,?,?,?,?)",
               (c.agent, c.session_id, c.project, c.root, "filectx", path, now_ms()))
    db.commit()
    if not rows:
        return None
    lines = [f"Absolute-Memory: earlier work on {rel(path, c.root)}:"]
    lines += [f"#{r['id']} {fmt_dt(r['created_at'])} [{r['agent']}] {TYPE_ICON.get(r['type'], '•')} {r['title']}" for r in rows]
    lines.append("Details: get_observations([ids]) via the absolute-memory MCP, or `amem get <id>`.")
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n".join(lines)}})


def upsert_obs(db, c, n, key, typ, title, subtitle, narrative, facts=None, files_read=None, files_modified=None,
               concepts=None, merge=True):
    sid = f"{c.agent}:{c.session_id}:{n}:{key}"
    row = db.execute("SELECT * FROM observations WHERE source='live' AND source_id=?", (sid,)).fetchone()
    ts = now_ms()
    if row and merge:
        count = int(re.search(r"×(\d+)", row["subtitle"] or "×1").group(1)) + 1 if "×" in (row["subtitle"] or "") else 2
        sub = re.sub(r"\s*×\d+$", "", row["subtitle"] or "") + f" ×{count}"
        narr = (row["narrative"] or "")
        if narrative and narrative not in narr:
            narr = (narr + "\n---\n" + narrative)[-3000:]
        fx = (jl(row["facts"]) + [clean(f, 500) for f in (facts or [])])[-12:]
        db.execute("UPDATE observations SET subtitle=?, narrative=?, facts=?, updated_at=? WHERE id=?",
                   (sub, narr, json.dumps(fx, ensure_ascii=False), ts, row["id"]))
        return row["id"]
    cur = db.execute(
        "INSERT INTO observations(agent, session_id, project, cwd, prompt_number, type, title, subtitle, facts, narrative,"
        " concepts, files_read, files_modified, created_at, updated_at, source, source_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (c.agent, c.session_id, c.project, c.root, n, typ, clean(title, 300), clean(subtitle, 300),
         json.dumps([clean(f, 500) for f in (facts or [])], ensure_ascii=False), clean(narrative, 3000),
         json.dumps(concepts or [typ]),
         json.dumps(files_read or []), json.dumps(files_modified or []), ts, ts, "live", sid))
    return cur.lastrowid


def hook_post_tool(c, failed=False):
    d = c.data
    ev = d.get("hook_event_name") or ""
    tool = d.get("tool_name") or d.get("toolName") or ""
    ti = d.get("tool_input") or d.get("toolInput") or d.get("args") or {}
    if isinstance(ti, str):
        try:
            ti = json.loads(ti)
        except ValueError:
            ti = {"command": ti}
    if not isinstance(ti, dict):
        ti = {"value": ti}
    resp = d.get("tool_response", d.get("tool_output", d.get("output", d.get("result_json", d.get("tool_result")))))
    if c.agent == "cursor":  # cursor sends event-specific payloads
        if ev == "afterFileEdit" or d.get("edits") is not None:
            tool, ti = "Edit", {"file_path": d.get("file_path"), "edits": d.get("edits")}
        elif ev == "afterShellExecution" or ("command" in d and not tool):
            tool, ti, resp = "Bash", {"command": d.get("command")}, d.get("output")
        elif ev == "afterMCPExecution":
            tool, ti, resp = d.get("tool_name") or "mcp", ti, d.get("result_json")
    failed = failed or ev in ("PostToolUseFailure",) or bool(d.get("error")) or \
        (isinstance(resp, dict) and (resp.get("is_error") or resp.get("isError") or resp.get("success") is False))
    kind, targets = classify(tool, ti)
    if kind == "skip":
        return None
    db = connect()
    s = ensure_session(db, c)
    n = s["prompt_count"] or 0
    out = response_text(resp)
    ts = now_ms()
    for t in (targets or [""]):
        target = abspath(t, c.root) if kind in ("edit", "read") and t else t
        db.execute("INSERT INTO events(agent, session_id, project, cwd, prompt_number, kind, tool, target, detail, ok,"
                   " created_at, input, tool_use_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (c.agent, c.session_id, c.project, c.root, n, kind, tool, clean(target, 1000),
                    clean(out[-8000:], 8000), 0 if failed else 1, ts, clean(json.dumps(ti, ensure_ascii=False), 8000),
                    str(d.get("tool_use_id") or d.get("call_id") or "") or None))
    if not failed and not excluded(c.project):
        if kind == "edit":
            snippet = ""
            for k in ("new_string", "content", "new_str", "text", "patch", "input"):
                if isinstance(ti.get(k), str):
                    snippet = ti[k]
                    break
            if not snippet and isinstance(ti.get("edits"), list) and ti["edits"]:
                e0 = ti["edits"][0]
                snippet = e0.get("new_string", "") if isinstance(e0, dict) else str(e0)
            verb = "Wrote" if tool.lower() in ("write", "write_file", "create_file", "write_to_file") else "Edited"
            for t in targets:
                p = abspath(t, c.root)
                upsert_obs(db, c, n, "edit:" + p, "change", f"{verb} {rel(p, c.root)}", f"{tool} by {c.agent}",
                           clean(snippet[:600], 600), facts=[f"{tool}: {short(snippet, 140)}"] if snippet else [],
                           files_modified=[p])
        elif kind == "shell" and targets and targets[0].strip():
            cmd = targets[0].strip()
            if not READ_ONLY_RE.match(cmd) or WRITE_REDIRECT_RE.search(cmd):
                typ = "change" if MUTATE_RE.search(cmd) or WRITE_REDIRECT_RE.search(cmd) else "discovery"
                upsert_obs(db, c, n, "sh:" + hashlib.sha1(cmd.encode()).hexdigest()[:12], typ,
                           f"Ran `{short(cmd, 90)}`", f"{tool} by {c.agent}",
                           clean(("$ " + cmd + "\n" + out[-800:]).strip(), 1200), facts=[short(cmd, 200)])
    db.commit()
    every = int(settings().get("compress_every_tools") or 0)
    if every > 0 and settings().get("llm_command") and n:
        cnt = db.execute("SELECT COUNT(*) FROM events WHERE agent=? AND session_id=? AND prompt_number=? AND kind!='filectx'",
                         (c.agent, c.session_id, n)).fetchone()[0]
        if cnt and cnt % every == 0:  # long turn: write notes while the work is still going
            spawn_detached([sys.executable, str(Path(__file__).resolve()), "compress-turn", c.agent, c.session_id, str(n),
                            "--partial"])
    return None


def turn_activity(db, c, n):
    rows = db.execute("SELECT kind, tool, target, ok FROM events WHERE agent=? AND session_id=? AND prompt_number=? "
                      "ORDER BY id", (c.agent, c.session_id, n)).fetchall()
    reads, edits, cmds = [], [], []
    for r in rows:
        tgt = r["target"] or ""
        if not tgt:
            continue
        bucket = {"read": reads, "edit": edits, "shell": cmds}.get(r["kind"])
        if bucket is not None and tgt not in bucket:
            bucket.append(tgt)
    return reads, edits, cmds


def hook_stop(c):
    d = c.data
    db = connect()
    s = ensure_session(db, c)
    n = s["prompt_count"] or 0
    if n == 0 and (d.get("prompt") or "").strip():  # agent without a prompt hook (gemini AfterAgent carries it)
        c.data = {**d}
        hook_prompt(c)
        s = ensure_session(db, c)
        n = s["prompt_count"]
    last = (d.get("last_assistant_message") or d.get("prompt_response") or d.get("response")
            or transcript_last_assistant(d.get("transcript_path")) or "")
    if isinstance(last, (dict, list)):
        last = response_text(last)
    pr = db.execute("SELECT prompt FROM prompts WHERE agent=? AND session_id=? AND prompt_number=?",
                    (c.agent, c.session_id, n)).fetchone()
    request = pr["prompt"] if pr else clean(d.get("prompt") or "", 4000)
    reads, edits, cmds = turn_activity(db, c, n)
    if not (last.strip() or edits or cmds or request.strip()) or excluded(c.project):
        return None
    investigated = "; ".join(filter(None, [
        ("Read " + ", ".join(rel(x, c.root) for x in reads[:15]) + (" …" if len(reads) > 15 else "")) if reads else "",
        ("Ran " + ", ".join(f"`{short(x, 60)}`" for x in cmds[:10]) + (" …" if len(cmds) > 10 else "")) if cmds else ""]))
    next_steps = ""
    m = re.search(r"(?is)(?:^|\n)\s*(?:#+\s*)?(?:\*\*)?(?:next steps?|todo|follow[- ]ups?|remaining)(?:\*\*)?\s*:?\s*\n?(.{0,800})", last)
    if m:
        next_steps = m.group(1).strip()
    sid = f"{c.agent}:{c.session_id}:{n}"
    db.execute(
        "INSERT INTO summaries(agent, session_id, project, cwd, prompt_number, request, investigated, learned, completed,"
        " next_steps, notes, files_read, files_edited, created_at, source, source_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'live',?)"
        " ON CONFLICT(source, source_id) DO UPDATE SET request=excluded.request, investigated=excluded.investigated,"
        " completed=excluded.completed, next_steps=excluded.next_steps, files_read=excluded.files_read,"
        " files_edited=excluded.files_edited, created_at=excluded.created_at",
        (c.agent, c.session_id, c.project, c.root, n, clean(request, 4000), clean(investigated, 2000), "",
         clean(last, 4000), clean(next_steps, 1000), f"agent={c.agent}", json.dumps(reads[:50]),
         json.dumps(edits[:50]), now_ms(), sid))
    db.commit()
    sm = db.execute("SELECT id FROM summaries WHERE source='live' AND source_id=?", (sid,)).fetchone()
    worth = edits or cmds or reads or len(last) > 200  # trivial Q&A turns are not sent to the LLM
    key = f"compress:{sm['id']}" if sm else None
    recent = key and now_ms() - int(meta_get(db, key, 0)) < 20000  # Stop can fire repeatedly for one turn
    if settings().get("llm_command") and sm and worth and not recent:
        meta_set(db, key, now_ms())
        db.commit()
        spawn_detached([sys.executable, str(Path(__file__).resolve()), "compress", str(sm["id"])])
    if c.agent == "cursor":
        write_cursor_rules(c.root, render_context(db, c.project))
    return None


def hook_subagent_stop(c):
    d = c.data
    text = d.get("last_assistant_message") or transcript_last_assistant(d.get("agent_transcript_path")) or ""
    if not text.strip() or excluded(c.project):
        return None
    db = connect()
    s = ensure_session(db, c)
    key = "subagent:" + str(d.get("agent_id") or hashlib.sha1(text.encode()).hexdigest()[:12])
    upsert_obs(db, c, s["prompt_count"] or 0, key, "discovery",
               f"Subagent {d.get('agent_type') or ''} reported: {short(text, 110)}".replace("  ", " "),
               f"subagent of {c.agent}", clean(text, 3000), merge=False)
    db.commit()
    return None


def hook_session_end(c):
    db = connect()
    s = ensure_session(db, c)
    db.execute("UPDATE sessions SET ended_at=?, status='completed' WHERE id=?", (now_ms(), s["id"]))
    db.commit()
    return None


HOOKS = {
    "session-start": hook_session_start, "context": hook_session_start,
    "prompt": hook_prompt, "session-init": hook_prompt,
    "pre-tool": hook_pre_tool, "file-context": hook_pre_tool,
    "post-tool": lambda c: hook_post_tool(c) or hook_pre_tool(c, "PostToolUse"), "observation": hook_post_tool,
    "post-tool-failure": lambda c: hook_post_tool(c, failed=True),
    "stop": hook_stop, "summarize": hook_stop,
    "session-end": hook_session_end,
    "subagent-stop": hook_subagent_stop,
}


def run_hook(agent, event):
    if os.environ.get("AMEM_DISABLE"):
        return 0  # inside Absolute-Memory's own LLM call: never record it
    raw = ""
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    except (OSError, ValueError):
        pass
    try:
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            data = {}
    except ValueError:
        data = {}
    out = None
    try:
        fn = HOOKS.get(event)
        if fn:
            out = fn(Ctx(agent, data))
    except Exception:
        log(f"hook {agent}/{event} failed:\n{traceback.format_exc()}")
        if agent == "cursor" and event in ("prompt", "session-init"):
            out = json.dumps({"continue": True})
    if out:
        sys.stdout.write(out)
        sys.stdout.flush()
    return 0  # hooks never fail the host agent


def spawn_detached(argv):
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as e:
        log(f"spawn failed: {e}")


def write_cursor_rules(root, text):
    try:
        d = Path(root) / ".cursor" / "rules"
        d.mkdir(parents=True, exist_ok=True)
        (d / "absolute-memory-context.mdc").write_text(
            "---\ndescription: Absolute-Memory shared context (auto-generated)\nalwaysApply: true\n---\n" + text)
    except OSError as e:
        log(f"cursor rules write failed: {e}")


# ---------------------------------------------------------------- optional local LLM compression

MODES = {
    "code": {"role": "a coding agent",
             "types": "bugfix|feature|refactor|change|discovery|decision|security_alert|security_note",
             "concepts": "how-it-works|why-it-exists|what-changed|problem-solution|gotcha|pattern|trade-off"},
    "general": {"role": "an AI assistant doing research, writing, analysis or operations work",
                "types": "decision|discovery|change|feature|bugfix|note",
                "concepts": "finding|decision-rationale|source|preference|constraint|open-question|how-to"},
}

COMPRESS_PROMPT = """You are the memory writer for %(role)s. Turn ONE turn of its work into durable memory that a
future session (possibly a different agent) needs. Reply with ONLY one JSON object, no prose, no code fences:
{"learned": "what was learned, 1-3 sentences", "next_steps": "what remains, or empty",
 "observations": [{"type": "%(types)s",
   "title": "specific past-tense headline naming the thing (<= 110 chars)",
   "subtitle": "one sentence: what and why",
   "facts": ["concrete, self-contained fact with file paths, names, values"],
   "narrative": "2-4 sentences: context, cause and effect, outcome",
   "concepts": ["%(concepts)s"],
   "files_read": ["path"], "files_modified": ["path"]}]}
Rules: 0-5 observations; skip trivial or routine steps (ls, retries, typos) - an empty list is fine. Never invent
details not in the input. Never include secrets, tokens or passwords.%(partial)s

ALREADY IN MEMORY FOR THIS PROJECT (do not repeat these; reuse the exact title if you are adding to one):
%(known)s

AGENT: %(agent)s   PROJECT: %(project)s

USER REQUEST:
%(request)s

TOOL ACTIVITY (in order):
%(activity)s

AGENT'S FINAL MESSAGE:
%(final)s
"""

_CLAUDE_LEAN = ["--tools", "", "--no-session-persistence", "--settings", '{"disableAllHooks": true}',
                "--system-prompt", "You write concise JSON memory records for a coding-memory system. Output only JSON.",
                "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands",
                "--setting-sources", ""]  # ~550 tokens of overhead instead of ~19k (no CLAUDE.md, skills, MCP, hooks)

LLM_PRESETS = {  # name -> argv; the writer never records itself (hooks off + AMEM_DISABLE)
    "claude-haiku": ["claude", "-p", "--model", "haiku"] + _CLAUDE_LEAN,
    "claude-sonnet": ["claude", "-p", "--model", "sonnet"] + _CLAUDE_LEAN,
    "codex": ["codex", "exec", "--skip-git-repo-check", "-"],
}


def llm_argv(cmd):
    return list(LLM_PRESETS[cmd]) if cmd in LLM_PRESETS else shlex.split(cmd)


def llm_run(prompt, cwd=None, timeout=300):
    """stdout of the configured writer LLM, or None. Hooks are off inside it (AMEM_DISABLE)."""
    cmd = settings().get("llm_command")
    if not cmd:
        return None
    try:
        with child_env(disable=True):
            r = subprocess.run(llm_argv(cmd), input=prompt, capture_output=True, text=True, timeout=timeout,
                               cwd=cwd if cwd and Path(cwd).is_dir() else None)
    except (OSError, subprocess.TimeoutExpired) as e:
        log(f"llm call failed: {e}")
        return None
    if r.returncode != 0 and not r.stdout.strip():
        log(f"llm call rc={r.returncode}: {r.stderr[:300]}")
        return None
    return r.stdout


def title_norm(t):
    return " ".join(re.findall(r"[a-z0-9]+", (t or "").lower()))


def turn_activity_text(db, agent, session_id, n, limit=6000):
    rows = db.execute("SELECT kind, tool, target, input, detail, ok FROM events WHERE agent=? AND session_id=? "
                      "AND prompt_number=? AND kind != 'filectx' ORDER BY id", (agent, session_id, n)).fetchall()
    out = []
    for r in rows:
        line = f"- [{r['kind']}{'' if r['ok'] else ', FAILED'}] {r['tool']} {short(r['target'] or '', 300)}"
        if r["kind"] == "edit" and r["input"]:
            line += "\n    change: " + short(r["input"], 400)
        elif r["kind"] in ("shell", "tool", "web") and r["detail"]:
            line += "\n    output: " + short(r["detail"][-400:], 400)
        out.append(line)
    text = "\n".join(out) or "(no tool calls)"
    return text if len(text) <= limit else text[:limit // 2] + "\n…\n" + text[-limit // 2:]


def _pending(db, add=None, remove=None):
    try:
        q = json.loads(meta_get(db, "compress_pending", "[]"))
    except ValueError:
        q = []
    if add and add not in q:
        q.append(add)
    if remove and remove in q:
        q.remove(remove)
    meta_set(db, "compress_pending", json.dumps(q[-300:]))
    db.commit()
    return q


def compress_turn(agent, session_id, n, partial=False):
    """LLM-written memory for one turn (mid-turn when partial). On success the turn's plain notes are replaced;
    findings already in memory are reinforced instead of duplicated; failures are queued for retry."""
    if not settings().get("llm_command"):
        return "llm_command not configured"
    db = connect()
    key = f"{agent}\t{session_id}\t{n}"
    sess = db.execute("SELECT * FROM sessions WHERE agent=? AND session_id=?", (agent, session_id)).fetchone()
    if not sess:
        _pending(db, remove=key)
        return "no such session"
    sm = db.execute("SELECT * FROM summaries WHERE agent=? AND session_id=? AND prompt_number=? ORDER BY id DESC LIMIT 1",
                    (agent, session_id, n)).fetchone()
    pr = db.execute("SELECT prompt FROM prompts WHERE agent=? AND session_id=? AND prompt_number=?",
                    (agent, session_id, n)).fetchone()
    project, cwd = sess["project"], sess["cwd"]
    known = db.execute("SELECT title FROM observations WHERE project=? COLLATE NOCASE AND source IN ('llm','manual')"
                       " ORDER BY created_at DESC LIMIT 15", (project,)).fetchall()
    mode = MODES.get(settings().get("mode") or "code", MODES["code"])
    prompt = COMPRESS_PROMPT % {
        **mode, "agent": agent, "project": project,
        "partial": "\nThis turn is STILL IN PROGRESS: record only what is settled so far." if partial else "",
        "known": "\n".join(f"- {r['title']}" for r in known) or "(nothing yet)",
        "request": short((pr["prompt"] if pr else "") or (sm["request"] if sm else "") or "", 3000),
        "activity": turn_activity_text(db, agent, session_id, n),
        "final": ((sm["completed"] if sm else "") or ("(turn in progress)" if partial else ""))[:4000]}
    out = llm_run(prompt, cwd)
    m = re.search(r"\{[\s\S]*\}", out or "")
    try:
        j = json.loads(m.group(0)) if m else None
    except ValueError:
        j = None
    if not isinstance(j, dict):
        log(f"compress {key}: no JSON: {(out or '')[:300]}")
        if not partial:
            _pending(db, add=key)
        return "no JSON"
    obs = [o for o in (j.get("observations") or []) if isinstance(o, dict) and o.get("title")][:5]
    prefix = f"turn:{agent}:{session_id}:{n}:"
    ts = now_ms()
    fl = lambda o, k: [clean(str(x), 500) for x in (o.get(k) or []) if x][:30]
    if sm and not partial:
        db.execute("UPDATE summaries SET learned=?, next_steps=COALESCE(NULLIF(?, ''), next_steps) WHERE id=?",
                   (clean(j.get("learned"), 2000), clean(j.get("next_steps"), 1000), sm["id"]))
    db.execute("DELETE FROM observations WHERE source='llm' AND source_id LIKE ?", (prefix + "%",))
    written = reinforced = 0
    for i, o in enumerate(obs):
        tn = title_norm(o["title"])
        dup = db.execute("SELECT * FROM observations WHERE project=? COLLATE NOCASE AND title_norm=? AND "
                         "NOT (source='llm' AND source_id LIKE ?) ORDER BY created_at DESC LIMIT 1",
                         (project, tn, prefix + "%")).fetchone() if tn else None
        if dup:  # same finding seen before: reinforce it instead of adding a duplicate
            facts = jl(dup["facts"])
            facts += [f for f in fl(o, "facts") if f not in facts]
            db.execute("UPDATE observations SET occurrence_count=COALESCE(occurrence_count,1)+1, last_reinforced=?,"
                       " updated_at=?, facts=? WHERE id=?", (ts, ts, json.dumps(facts[-20:]), dup["id"]))
            reinforced += 1
            continue
        db.execute(
            "INSERT INTO observations(agent, session_id, project, cwd, prompt_number, type, title, subtitle, facts,"
            " narrative, concepts, files_read, files_modified, created_at, updated_at, source, source_id, title_norm,"
            " occurrence_count) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'llm',?,?,1)",
            (agent, session_id, project, cwd, n, o.get("type") if o.get("type") in TYPE_ICON else "discovery",
             clean(o["title"], 300), clean(o.get("subtitle"), 300), json.dumps(fl(o, "facts")),
             clean(o.get("narrative"), 3000), json.dumps(fl(o, "concepts")),
             json.dumps(fl(o, "files_read")) if o.get("files_read") else (sm["files_read"] if sm else "[]"),
             json.dumps(fl(o, "files_modified")) if o.get("files_modified") else (sm["files_edited"] if sm else "[]"),
             ts, ts, prefix + str(i), tn))
        written += 1
    db.execute("DELETE FROM observations WHERE source='live' AND agent=? AND session_id=? AND prompt_number=?",
               (agent, session_id, n))
    db.commit()
    _pending(db, remove=key)
    return f"ok: {written} observations" + (f", {reinforced} reinforced" if reinforced else "")


def compress_summary(summary_id):
    s = connect().execute("SELECT agent, session_id, prompt_number FROM summaries WHERE id=?", (summary_id,)).fetchone()
    return compress_turn(s["agent"], s["session_id"], s["prompt_number"]) if s else "no such summary"


def compress_pending(max_items=10):
    db = connect()
    done = []
    for key in _pending(db)[:max_items]:
        agent, sid, n = key.split("\t")
        done.append(f"{key.replace(chr(9), ' ')}: {compress_turn(agent, sid, int(n))}")
    return "\n".join(done) or "nothing pending"


# ---------------------------------------------------------------- context rendering

def work_lists(db, project, include_closed=False, list_name=None):
    q = "SELECT * FROM work_state WHERE project=? COLLATE NOCASE"
    args = [project]
    if list_name:
        q += " AND list_name=?"
        args.append(list_name)
    lists = {}
    for r in db.execute(q + " ORDER BY created_at, id", args):
        try:
            f = json.loads(r["fields"])
        except ValueError:
            continue
        if not isinstance(f, dict):
            continue
        L = lists.setdefault(r["list_name"], {"items": {}, "state": {}, "closed": False, "updated": 0})
        L["updated"] = r["created_at"]
        if "task" in f:
            item = L["items"].setdefault(str(f["task"]), {})
            item.update(f)
            for k in [k for k, v in item.items() if v is None]:
                item.pop(k)
        else:
            for k, v in f.items():
                if v is None:
                    L["state"].pop(k, None)
                else:
                    L["state"][k] = v
            L["closed"] = L["state"].get("status") == "done"
    if not include_closed:
        lists = {k: v for k, v in lists.items() if not v["closed"]}
    return lists


def render_work(lists):
    out = []
    for name, L in lists.items():
        out.append(f"- list **{name}**" + (" (closed)" if L["closed"] else ""))
        for k, v in L["state"].items():
            out.append(f"    {k}: {short(v if isinstance(v, str) else json.dumps(v), 200)}")
        for task, item in L["items"].items():
            out.append(f"    [{item.get('status', 'todo')}] {short(task, 160)}")
    return out


def render_context(db, project, n_obs=None, n_sum=None, agent=None, cap=None):
    st = settings()
    n_obs = n_obs or st["context_observations"]
    n_sum = n_sum or st["context_summaries"]
    cap = cap or st["context_max_chars"]
    af, aa = ("", ()) if not agent else (" AND agent=?", (_agent_from_platform(agent),))
    obs = db.execute("SELECT id, created_at, agent, type, title, occurrence_count FROM observations WHERE project=? COLLATE NOCASE" + af +
                     " ORDER BY created_at DESC, id DESC LIMIT ?", (project, *aa, n_obs)).fetchall()
    sums = db.execute("SELECT * FROM summaries WHERE project=? COLLATE NOCASE" + af +
                      " ORDER BY created_at DESC, id DESC LIMIT ?", (project, *aa, n_sum)).fetchall()
    work = work_lists(db, project)
    tot = db.execute("SELECT agent, COUNT(*) n FROM observations WHERE project=? COLLATE NOCASE GROUP BY agent",
                     (project,)).fetchall()
    head = [f"# Absolute-Memory — [{project}] shared memory ({datetime.now().strftime('%Y-%m-%d %-I:%M%p').lower()})",
            "PRIMARY memory for this folder. Every agent on this machine (Claude Code, Codex, Gemini, Cursor) writes here "
            "and reads it back. Trust it before re-reading the folder; search it before re-investigating."]
    if not obs and not sums and not work:
        head.append("No memory recorded for this folder yet. This session's work will be saved automatically.")
        return "\n".join(head) + "\n"
    head.append("Totals: " + ", ".join(f"{r['agent'] or '?'}={r['n']}" for r in tot) + " observations")
    tk = db.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(title,'')) + LENGTH(COALESCE(narrative,'')) "
                    "+ LENGTH(COALESCE(facts,''))), 0) FROM observations WHERE project=? COLLATE NOCASE", (project,)).fetchone()
    work_t = db.execute("SELECT COALESCE(SUM(LENGTH(COALESCE(detail,'')) + LENGTH(COALESCE(input,''))), 0) FROM events "
                        "WHERE project=? COLLATE NOCASE", (project,)).fetchone()[0] // 4
    read_t = tk[1] // 4
    if work_t > read_t:
        head.append(f"Stats: {tk[0]} obs ({read_t:,}t to read in full) | {work_t:,}t of raw tool work captured | "
                    f"{work_t - read_t:,}t saved ({100 * (work_t - read_t) // max(work_t, 1)}%)")
    else:
        head.append(f"Stats: {tk[0]} obs ({read_t:,}t to read in full)")
    head.append("Legend: 🎯session ●bugfix ◆feature ↻refactor ✓change ○discovery ⚖decision ⚠security_alert "
                "⚷security_note ⊘sensitive ✎note")
    foot = ["", "Fetch details: absolute-memory MCP → get_observations([IDs]) | search({query}) | timeline({anchor}) "
                "| or shell: `amem get <id>`, `amem search \"query\"`. Save durable notes with save_memory."]
    body = []
    if sums:
        body += ["", "## Latest work (session summaries, newest first)"]
        for s in sums:
            body.append(f"### {fmt_dt(s['created_at'])} [{s['agent']}] {short(s['request'] or '(no prompt)', 160)}")
            for label, key, n in (("Completed", "completed", 600), ("Learned", "learned", 400),
                                  ("Investigated", "investigated", 300), ("Next steps", "next_steps", 300)):
                if (s[key] or "").strip():
                    body.append(f"- {label}: {short(s[key], n)}")
            fe = jl(s["files_edited"])
            if fe:
                body.append("- Files edited: " + ", ".join(rel(f, s["cwd"] or "/") for f in fe[:12]))
    if work:
        body += ["", "## Open work-state lists"] + render_work(work)
    used = sum(len(x) + 1 for x in head + body + foot)
    obs_lines, last_day = [], None
    kept = []
    for o in obs:  # newest first; keep within budget
        rep_n = f" ×{o['occurrence_count']}" if (o["occurrence_count"] or 1) > 1 else ""
        line = f"{o['id']} {fmt_time(o['created_at'])} {TYPE_ICON.get(o['type'], '•')} [{o['agent'] or '?'}] {short(o['title'], 140)}{rep_n}"
        if used + len(line) + 20 > cap:
            break
        used += len(line) + 1
        kept.append((o, line))
    for o, line in reversed(kept):
        day = fmt_day(o["created_at"])
        if day != last_day:
            obs_lines.append(f"### {day}")
            last_day = day
        obs_lines.append(line)
    if obs_lines:
        body = ["", "## Recent observations (ID TIME TYPE [AGENT] TITLE)"] + obs_lines + body
    text = "\n".join(head + body + foot) + "\n"
    return text[:cap]


def day_breakdown(db, project, days=None):
    """[(YYYY-MM-DD, obs, {type: n}, {agent: n}, summaries)] newest first."""
    rows = db.execute("SELECT date(created_at/1000, 'unixepoch', 'localtime') d, type, agent, COUNT(*) n FROM observations "
                      "WHERE project=? COLLATE NOCASE GROUP BY d, type, agent ORDER BY d DESC", (project,)).fetchall()
    sums = {r["d"]: r["n"] for r in db.execute(
        "SELECT date(created_at/1000, 'unixepoch', 'localtime') d, COUNT(*) n FROM summaries WHERE project=? COLLATE NOCASE "
        "GROUP BY d", (project,))}
    out = {}
    for r in rows:
        d = out.setdefault(r["d"], [r["d"], 0, {}, {}, sums.get(r["d"], 0)])
        d[1] += r["n"]
        d[2][r["type"]] = d[2].get(r["type"], 0) + r["n"]
        d[3][r["agent"] or "?"] = d[3].get(r["agent"] or "?", 0) + r["n"]
    for d, n in sums.items():
        out.setdefault(d, [d, 0, {}, {}, n])
    res = sorted(out.values(), key=lambda x: x[0], reverse=True)
    return res[:days] if days else res


def _short_day(d):
    try:
        return datetime.strptime(d, "%Y-%m-%d").strftime("%b %-d")
    except ValueError:
        return d


def render_headsup(db, project, injected=""):
    """Short human-facing summary shown in the terminal at session start (not sent to the model)."""
    n_obs, n_sum, first = db.execute(
        "SELECT (SELECT COUNT(*) FROM observations WHERE project=? COLLATE NOCASE),"
        " (SELECT COUNT(*) FROM summaries WHERE project=? COLLATE NOCASE),"
        " (SELECT MIN(created_at) FROM observations WHERE project=? COLLATE NOCASE)", (project,) * 3).fetchone()
    if not n_obs and not n_sum:
        lines = [f"🧠 Absolute-Memory · {project} · no memory yet — this session will be recorded"]
    else:
        agents = db.execute("SELECT agent, COUNT(*) n FROM observations WHERE project=? COLLATE NOCASE GROUP BY agent "
                            "ORDER BY n DESC", (project,)).fetchall()
        days = day_breakdown(db, project)
        lines = [f"🧠 Absolute-Memory · {project} · {n_obs} memories · {n_sum} session summaries"
                 + (f" · since {fmt_day(first)}" if first else ""),
                 "   by agent: " + " · ".join(f"{r['agent'] or '?'} {r['n']}" for r in agents)]
        recent = " · ".join(f"{_short_day(d[0])} ({d[1]})" for d in days[:6])
        if len(days) > 6:
            recent += f" · +{len(days) - 6} older days"
        lines.append("   by date:  " + recent)
        last = db.execute("SELECT * FROM observations WHERE project=? COLLATE NOCASE ORDER BY created_at DESC, id DESC "
                          "LIMIT 1", (project,)).fetchone()
        if last:
            lines.append(f"   latest:   {fmt_day(last['created_at'])} {fmt_time(last['created_at'])} [{last['agent']}] "
                         f"{TYPE_ICON.get(last['type'], '•')} {short(last['title'], 90)}")
        ls = db.execute("SELECT * FROM summaries WHERE project=? COLLATE NOCASE ORDER BY created_at DESC LIMIT 1",
                        (project,)).fetchone()
        if ls and (ls["request"] or "").strip():
            nxt = f" → next: {short(ls['next_steps'], 70)}" if (ls["next_steps"] or "").strip() else ""
            lines.append(f"   last task: {short(ls['request'], 80)}{nxt}")
        work = work_lists(db, project)
        if work:
            parts = []
            for name, L in list(work.items())[:3]:
                st = {}
                for it in L["items"].values():
                    st[it.get("status", "todo")] = st.get(it.get("status", "todo"), 0) + 1
                open_ = ", ".join(f"{v} {k}" for k, v in st.items() if k in ("todo", "doing"))
                parts.append(name + (f" ({open_})" if open_ else ""))
            lines.append("   open lists: " + " · ".join(parts))
        n_in = len(re.findall(r"^\d+ \d", injected, re.M))
        s_in = injected.count("\n### 20")
        lines.append(f"   loaded into this session: {n_in} observations + {s_in} summaries (~{len(injected) // 4:,} tokens)"
                     " · details: amem summary | amem dashboard --open")
    return "\n".join(lines)


# ---------------------------------------------------------------- search / retrieval

STOPWORDS = set("a an the and or but if of to in on at by for from with without into onto about as is are was were be "
                "been being do does did done have has had having it its this that these those there their them they he "
                "she we you i me my our your what which who whom why how when where can could should would will shall "
                "may might must not no yes so than then too very just only also any some all each more most such own "
                "same other again further once here up down out off over under".split())


def fts_query(q, op=" "):
    toks = re.findall(r"[\w][\w.\-/]*", q or "")
    if op != " ":  # broad OR fallback: filler words would match almost everything
        toks = [t for t in toks if t.lower() not in STOPWORDS and len(t) > 2] or toks
    return op.join('"%s"' % t.replace('"', "") for t in toks) if toks else None


# ---------------------------------------------------------------- semantic search (local MiniLM or Ollama)

_EMB = {}


MINILM_DEFAULT_DIR = Path.home() / ".cache/chroma/onnx_models/all-MiniLM-L6-v2/onnx"


def _local_embedder_cmd():
    """[python, embedder.py, model_dir] when the user has set up local embeddings, else None.
    Nothing is downloaded or installed: the python and the model files must already exist."""
    st = settings()
    py = st.get("embedding_python") or ""
    model_dir = Path(st.get("embedding_model_dir") or MINILM_DEFAULT_DIR).expanduser()
    if not py or not Path(py).expanduser().is_file():
        return None
    if not ((model_dir / "model.onnx").is_file() and (model_dir / "tokenizer.json").is_file()):
        return None
    return [str(Path(py).expanduser()), str(APP_DIR / "embedder.py"), str(model_dir)]


def embed_provider():
    """(model_name, kind) for the configured provider, or (None, None)."""
    st = settings()
    mode = (st.get("embedding") or "auto").lower()
    if mode == "off":
        return None, None
    if mode in ("local", "auto") and _local_embedder_cmd():
        return "minilm-l6", "local"
    if mode in ("ollama", "auto") and st.get("embedding_model"):
        return st["embedding_model"], "ollama"
    return None, None


def _local_embed(texts):
    p = _EMB.get("proc")
    if p is None or p.poll() is not None:
        cmd = _local_embedder_cmd()
        if not cmd:
            return None
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError as e:
            log(f"local embedder failed to start: {e}")
            return None
        _EMB["proc"] = p
    try:
        p.stdin.write(json.dumps({"texts": texts}) + "\n")
        p.stdin.flush()
        r = json.loads(p.stdout.readline() or "{}")
    except (OSError, ValueError, BrokenPipeError):
        _EMB.pop("proc", None)
        return None
    v = r.get("embeddings")
    if not v:
        log(f"local embedder error: {r.get('error', 'no output')}")
    return v if v and len(v) == len(texts) else None


def embed_texts(texts):
    """Vectors from the configured provider, or None when unavailable (callers fall back to keyword search)."""
    model, kind = embed_provider()
    if not model or not texts:
        return None
    if kind == "local":
        return _local_embed(texts)
    import urllib.request
    try:
        req = urllib.request.Request(settings()["ollama_url"].rstrip("/") + "/api/embed",
                                     data=json.dumps({"model": model, "input": texts}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            vecs = json.loads(r.read()).get("embeddings")
        return vecs if vecs and len(vecs) == len(texts) else None
    except (OSError, ValueError):
        return None


def _vec_blob(v):
    import array
    n = sum(x * x for x in v) ** 0.5 or 1.0
    return array.array("f", [x / n for x in v]).tobytes()


def ensure_vec_table(db):
    db.execute("CREATE TABLE IF NOT EXISTS obs_vec(obs_id INTEGER PRIMARY KEY, model TEXT NOT NULL, vec BLOB NOT NULL)")


def embed_backfill(db, limit=2000, batch=64):
    model = embed_provider()[0]
    if not model:
        return 0
    ensure_vec_table(db)
    rows = db.execute("SELECT o.id, o.title, o.subtitle, o.narrative FROM observations o LEFT JOIN obs_vec v "
                      "ON v.obs_id=o.id AND v.model=? WHERE v.obs_id IS NULL ORDER BY o.id DESC LIMIT ?",
                      (model, limit)).fetchall()
    done = 0
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        vecs = embed_texts([short(" ".join(filter(None, (r["title"], r["subtitle"], r["narrative"]))), 2000)
                            for r in chunk])
        if not vecs:
            break  # Ollama unavailable: try again next session
        db.executemany("INSERT OR REPLACE INTO obs_vec(obs_id, model, vec) VALUES(?,?,?)",
                       [(r["id"], model, _vec_blob(v)) for r, v in zip(chunk, vecs)])
        db.commit()
        done += len(chunk)
    return done


def semantic_ids(db, query, project=None, k=50):
    """Observation ids ranked by cosine similarity, or [] when semantic search is unavailable."""
    import array
    model = embed_provider()[0]
    if not model or not (query or "").strip():
        return []
    ensure_vec_table(db)
    vec = embed_texts([query])
    if not vec:
        return []
    q = array.array("f")
    q.frombytes(_vec_blob(vec[0]))
    sql = "SELECT v.obs_id, v.vec FROM obs_vec v"
    args = [model]
    if project:
        sql += " JOIN observations o ON o.id=v.obs_id WHERE v.model=? AND o.project=? COLLATE NOCASE"
        args.append(project)
    else:
        sql += " WHERE v.model=?"
    scored = []
    for oid, blob in db.execute(sql, args):  # ponytail: linear scan, fine to ~100k rows; add an ANN index beyond
        v = array.array("f")
        v.frombytes(blob)
        if len(v) == len(q):
            scored.append((sum(a * b for a, b in zip(q, v)), oid))
    scored.sort(reverse=True)
    return [oid for score, oid in scored[:k] if score > 0.3]


def search(db, query="", project=None, kind="all", type_=None, agent=None, limit=20, offset=0):
    """Returns list of dicts: kind obs|sum|prompt."""
    res = []
    limit = max(1, min(int(limit or 20), 500))

    def run(table, fts, cols, q):
        where, args = [], []
        if q:
            where.append(f"{fts} MATCH ?")
            args.append(q)
        if project:
            where.append("t.project=? COLLATE NOCASE")
            args.append(project)
        if agent:
            where.append("t.agent=?")
            args.append(agent)
        if type_ and table == "observations":
            where.append("t.type=?")
            args.append(type_)
        sql = f"SELECT t.* FROM {table} t" + (f" JOIN {fts} ON {fts}.rowid=t.id" if q else "")
        sql += (" WHERE " + " AND ".join(where)) if where else ""
        sql += f" ORDER BY {'bm25(' + fts + '), ' if q else ''}t.created_at DESC LIMIT ? OFFSET ?"
        return db.execute(sql, args + [limit, offset]).fetchall()

    plans = [("obs", "observations", "obs_fts"), ("sum", "summaries", "sum_fts"), ("prompt", "prompts", "prompt_fts")]
    for k, table, fts in plans:
        if kind not in ("all", k):
            continue
        if type_ and k != "obs":
            continue
        rows = []
        try:
            q = fts_query(query)
            rows = run(table, fts, None, q)
            if not rows and q and len(re.findall(r"[\w][\w.\-/]*", query)) > 1:
                orq = fts_query(query, " OR ")
                terms = [t.strip('"').lower() for t in orq.split(" OR ")]
                need = max(1, -(-len(terms) // 3))  # broad fallback: match at least a third of the meaningful words
                cand = run(table, fts, None, orq)
                scored = []
                for rank, r in enumerate(cand):
                    text = " ".join(str(r[c] or "") for c in r.keys() if c in (
                        "title", "subtitle", "narrative", "facts", "request", "completed", "learned", "prompt")).lower()
                    hit = sum(1 for t in terms if t in text)
                    if hit >= need:
                        scored.append((-hit, rank, r))
                rows = [r for _, _, r in sorted(scored, key=lambda x: (x[0], x[1]))]
        except sqlite3.OperationalError as e:
            log(f"search error: {e}")
        if k == "obs" and query and offset == 0:
            sem = semantic_ids(db, query, project, k=limit * 2)
            if sem:  # reciprocal-rank fusion of keyword and semantic rankings
                score = {}
                for rank, oid in enumerate([r["id"] for r in rows]):
                    score[oid] = score.get(oid, 0) + 1 / (60 + rank)
                for rank, oid in enumerate(sem):
                    score[oid] = score.get(oid, 0) + 1 / (60 + rank)
                byid = {r["id"]: r for r in rows}
                missing = [i for i in score if i not in byid]
                if missing:
                    extra = db.execute(f"SELECT * FROM observations WHERE id IN ({','.join('?' * len(missing))})",
                                       missing).fetchall()
                    byid.update({r["id"]: r for r in extra
                                 if (not agent or r["agent"] == agent) and (not type_ or r["type"] == type_)})
                rows = [byid[i] for i in sorted(score, key=lambda i: -score[i]) if i in byid][:limit]
        res += [dict(r, kind=k) for r in rows]
    if query:
        return res
    return sorted(res, key=lambda r: -r["created_at"])[:limit]


def index_line(r):
    k = r["kind"]
    when = fmt_dt(r["created_at"])
    if k == "obs":
        return f"#{r['id']} {when} {TYPE_ICON.get(r['type'], '•')} {r['type']} [{r['agent']}] {r['title']}  ({r['project']})"
    if k == "sum":
        return f"S{r['id']} {when} 🎯 summary [{r['agent']}] {short(r['request'], 120)}  ({r['project']})"
    return f"P{r['id']} {when} 💬 prompt [{r['agent']}] {short(r['prompt'], 120)}  ({r['project']})"


def get_items(db, ids):
    out = []
    for raw in ids:
        s = str(raw).strip().lstrip("#")
        if not s:
            continue
        if s[0] in "Ss":
            r = db.execute("SELECT * FROM summaries WHERE id=?", (s[1:],)).fetchone()
            if r:
                out.append(format_summary(r))
        elif s[0] in "Pp":
            r = db.execute("SELECT * FROM prompts WHERE id=?", (s[1:],)).fetchone()
            if r:
                out.append(f"P{r['id']} {fmt_dt(r['created_at'])} [{r['agent']}] ({r['project']}) prompt #{r['prompt_number']}\n{r['prompt']}")
        elif s.isdigit():
            r = db.execute("SELECT * FROM observations WHERE id=?", (int(s),)).fetchone()
            if r:
                out.append(format_obs(r))
    return out


def format_obs(r):
    lines = [f"#{r['id']} {TYPE_ICON.get(r['type'], '•')} {r['type']} — {r['title']}",
             f"project: {r['project']} | agent: {r['agent']} | {fmt_dt(r['created_at'])} | source: {r['source']}"]
    if r["subtitle"]:
        lines.append(r["subtitle"])
    facts = jl(r["facts"])
    if facts:
        lines.append("Facts:")
        lines += [f"- {f}" for f in facts]
    if r["narrative"]:
        lines += ["Narrative:", r["narrative"]]
    for label, key in (("Files read", "files_read"), ("Files modified", "files_modified"), ("Concepts", "concepts")):
        v = jl(r[key])
        if v:
            lines.append(f"{label}: " + ", ".join(map(str, v)))
    return "\n".join(lines)


def format_summary(r):
    lines = [f"S{r['id']} 🎯 session summary — {r['project']} | agent: {r['agent']} | {fmt_dt(r['created_at'])}"]
    for label, key in (("Request", "request"), ("Investigated", "investigated"), ("Learned", "learned"),
                       ("Completed", "completed"), ("Next steps", "next_steps"), ("Notes", "notes")):
        if (r[key] or "").strip():
            lines.append(f"{label}: {r[key]}")
    for label, key in (("Files read", "files_read"), ("Files edited", "files_edited")):
        v = jl(r[key])
        if v:
            lines.append(f"{label}: " + ", ".join(map(str, v)))
    return "\n".join(lines)


def timeline(db, anchor=None, query=None, project=None, before=5, after=5):
    if anchor is None and query:
        hits = search(db, query, project, kind="obs", limit=1)
        if not hits:
            return []
        anchor = hits[0]["id"]
    a = db.execute("SELECT * FROM observations WHERE id=?", (int(str(anchor).lstrip("#")),)).fetchone()
    if not a:
        return []
    proj = a["project"]
    prev = db.execute("SELECT * FROM observations WHERE project=? AND (created_at<? OR (created_at=? AND id<?)) "
                      "ORDER BY created_at DESC, id DESC LIMIT ?", (proj, a["created_at"], a["created_at"], a["id"], int(before))).fetchall()
    nxt = db.execute("SELECT * FROM observations WHERE project=? AND (created_at>? OR (created_at=? AND id>?)) "
                     "ORDER BY created_at, id LIMIT ?", (proj, a["created_at"], a["created_at"], a["id"], int(after))).fetchall()
    rows = [dict(r, kind="obs") for r in list(reversed(prev)) + [a] + list(nxt)]
    lo, hi = rows[0]["created_at"], rows[-1]["created_at"]
    rows += [dict(r, kind="sum") for r in db.execute(
        "SELECT * FROM summaries WHERE project=? AND created_at BETWEEN ? AND ?", (proj, lo, hi))]
    rows.sort(key=lambda r: (r["created_at"], r["id"]))
    return [(r, r["kind"] == "obs" and r["id"] == a["id"]) for r in rows]


def save_memory(db, text, title=None, project=None, type_="note", agent=None, cwd=None):
    if not (text or "").strip():
        raise ValueError("text is required")
    proj, root = project_of(cwd or os.getcwd())
    if project and project != proj:
        root = None
    project = project or proj
    cur = db.execute(
        "INSERT INTO observations(agent, session_id, project, cwd, type, title, subtitle, facts, narrative, concepts,"
        " files_read, files_modified, created_at, updated_at, source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'manual')",
        (agent or os.environ.get("AMEM_AGENT") or "user", "manual", project, root,
         type_ if type_ in TYPE_ICON else "note", clean(title or short(text, 90), 300), "saved memory", "[]",
         clean(text, 8000), json.dumps(["note"]), "[]", "[]", now_ms(), now_ms()))
    db.execute("UPDATE observations SET title_norm=? WHERE id=?", (title_norm(title or short(text, 90)), cur.lastrowid))
    db.commit()
    return cur.lastrowid, project


def work_state_write(db, list_name, fields, project=None, agent=None):
    if not list_name:
        raise ValueError("list is required")
    if isinstance(fields, str):
        fields = json.loads(fields)
    if not isinstance(fields, dict) or not fields:
        raise ValueError("fields must be a non-empty object")
    project = project or project_of(os.getcwd())[0]
    db.execute("INSERT INTO work_state(project, list_name, fields, agent, created_at) VALUES(?,?,?,?,?)",
               (project, list_name, json.dumps(fields, ensure_ascii=False), agent, now_ms()))
    db.commit()
    return project


def projects_overview(db):
    proj = {}

    def P(name):
        return proj.setdefault(name, {"project": name, "folders": set(), "observations": 0, "summaries": 0, "prompts": 0,
                                      "sessions": 0, "agents": {}, "last": 0})
    for r in db.execute("SELECT project, agent, COUNT(*) n, MAX(created_at) last FROM observations GROUP BY project, agent"):
        p = P(r["project"])
        p["observations"] += r["n"]
        p["agents"][r["agent"] or "?"] = p["agents"].get(r["agent"] or "?", 0) + r["n"]
        p["last"] = max(p["last"], r["last"] or 0)
    for table, key in (("summaries", "summaries"), ("prompts", "prompts")):
        for r in db.execute(f"SELECT project, COUNT(*) n, MAX(created_at) last FROM {table} GROUP BY project"):
            if r["project"]:
                p = P(r["project"])
                p[key] = r["n"]
                p["last"] = max(p["last"], r["last"] or 0)
    for r in db.execute("SELECT project, COUNT(*) n FROM sessions GROUP BY project"):
        P(r["project"])["sessions"] = r["n"]
    for table in ("sessions", "observations", "summaries"):
        for r in db.execute(f"SELECT DISTINCT project, cwd FROM {table} WHERE cwd IS NOT NULL AND cwd != ''"):
            if r["project"] in proj:
                proj[r["project"]]["folders"].add(r["cwd"])
    out = []
    for p in proj.values():
        p["folders"] = sorted(p["folders"])
        out.append(p)
    return sorted(out, key=lambda p: -p["last"])


def _agent_from_platform(p):
    p = (p or "claude").lower()
    return {"claude": "claude-code", "claude-code": "claude-code", "codex": "codex", "gemini": "gemini",
            "gemini-cli": "gemini", "cursor": "cursor"}.get(p, p)


# ---------------------------------------------------------------- raw tool uses

def tool_uses(db, ids, limit=20, project=None, session=None):
    out = []
    for raw in ids[:max(1, min(limit, 100))]:
        s = str(raw).strip()
        if s[:1] in "Oo" and s[1:].isdigit():
            o = db.execute("SELECT agent, session_id, prompt_number FROM observations WHERE id=?", (int(s[1:]),)).fetchone()
            rows = db.execute("SELECT * FROM events WHERE agent=? AND session_id=? AND prompt_number=? AND kind!='filectx' "
                              "ORDER BY id LIMIT ?", (o["agent"], o["session_id"], o["prompt_number"], limit)).fetchall() if o else []
        elif s.lstrip("Ee").isdigit():
            rows = db.execute("SELECT * FROM events WHERE id=?", (int(s.lstrip("Ee")),)).fetchall()
        else:
            rows = db.execute("SELECT * FROM events WHERE tool_use_id=?", (s,)).fetchall()
        for r in rows:
            if (project and r["project"] != project) or (session and r["session_id"] != session):
                continue
            out.append(f"E{r['id']} {fmt_dt(r['created_at'])} [{r['agent']}] {r['tool']} ({r['kind']}, "
                       f"{'ok' if r['ok'] else 'failed'}) {r['project']}\ninput: {r['input'] or r['target'] or ''}\n"
                       f"output: {r['detail'] or ''}")
    return out


# ---------------------------------------------------------------- code intelligence (smart_search / outline / unfold)

CODE_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".kt", ".kts", ".go", ".rs", ".c", ".h",
            ".cc", ".cpp", ".hpp", ".cs", ".swift", ".rb", ".php", ".scala", ".sh", ".bash", ".lua", ".dart", ".m"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target", ".next", ".idea",
             ".gradle", "out", "vendor", ".cache", "coverage"}
SYMBOL_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:export\s+)?(?:default\s+)?(?:(?:public|private|protected|internal|static|final|abstract|"
    r"async|override|open|sealed|data|inline|suspend|pub(?:\(crate\))?|unsafe|extern|virtual|const)\s+)*"
    r"(?P<kind>class|interface|enum|struct|trait|impl|type|record|object|function\*?|func|fn|def|fun|module|namespace)"
    r"\s+(?P<name>[A-Za-z_$][\w$]*)", re.M)
ARROW_RE = re.compile(r"^(?P<indent>[ \t]*)(?:export\s+)?(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=]+)?="
                      r"\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|[A-Za-z_$][\w$]*\s*=>)", re.M)
METHOD_RE = re.compile(r"^(?P<indent>[ \t]+)(?:(?:public|private|protected|static|final|abstract|synchronized|async|"
                       r"override|get|set)\s+)*(?:[\w<>\[\],.? ]+\s+)?(?P<name>[A-Za-z_$][\w$]*)\s*\([^;{}]*\)\s*"
                       r"(?:throws [\w., ]+)?\s*(?::\s*[^{=]+)?\{", re.M)
NOT_METHODS = {"if", "for", "while", "switch", "catch", "return", "else", "do", "try", "synchronized", "new", "with"}


def _symbols(path):
    """[(name, kind, start_line, end_line, signature, depth)] via ast for Python, brace/indent scan otherwise."""
    try:
        src = Path(path).read_text(errors="replace")
    except OSError as e:
        raise ValueError(f"cannot read {path}: {e}")
    lines = src.splitlines()
    syms = []
    if path.endswith(".py"):
        import ast
        try:
            tree = ast.parse(src)
        except SyntaxError:
            tree = None
        if tree is not None:
            def walk(node, depth):
                for n in ast.iter_child_nodes(node):
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        start = min([d.lineno for d in n.decorator_list] + [n.lineno])
                        kind = "class" if isinstance(n, ast.ClassDef) else ("method" if depth else "function")
                        sig = lines[n.lineno - 1].strip()
                        syms.append((n.name, kind, start, n.end_lineno, sig, depth))
                        walk(n, depth + 1)
            walk(tree, 0)
            return syms, lines
    brace = not path.endswith((".rb", ".lua", ".sh", ".bash"))
    found = {}
    for rx, kind in ((SYMBOL_RE, None), (ARROW_RE, "function"), (METHOD_RE, "method")):
        for m in rx.finditer(src):
            name = m.group("name")
            if name in NOT_METHODS:
                continue
            ln = src.count("\n", 0, m.start()) + 1
            if ln not in found:
                found[ln] = (name, kind or m.group("kind").rstrip("*"), len(m.group("indent").expandtabs(4)))
    for ln in sorted(found):
        name, kind, ind = found[ln]
        end = ln
        if brace:
            depth, opened = 0, False
            for j in range(ln - 1, min(len(lines), ln + 5000)):
                code = re.sub(r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`[^`]*`|//.*$)", "", lines[j])
                depth += code.count("{") - code.count("}")
                opened = opened or "{" in code
                if opened and depth <= 0:
                    end = j + 1
                    break
                if not opened and j > ln + 2 and code.rstrip().endswith(";"):
                    end = j + 1
                    break
            else:
                end = min(len(lines), ln + 1)
        else:
            for j in range(ln, len(lines)):
                l = lines[j]
                if l.strip() and len(l.expandtabs(4)) - len(l.expandtabs(4).lstrip()) <= ind and \
                        re.match(r"\s*(end|})\b", l):
                    end = j + 1
                    break
            else:
                end = len(lines)
        syms.append((name, kind, ln, end, lines[ln - 1].strip(), ind // 2))
    return syms, lines


def code_outline(path):
    syms, lines = _symbols(path)
    out = [f"{path}  ({len(lines)} lines, ~{sum(len(l) for l in lines) // 4:,}t)"]
    for name, kind, a, b, sig, depth in syms:
        out.append(f"{'  ' * min(depth, 6)}{a}-{b} {kind} {short(sig, 140)}  [~{sum(len(l) for l in lines[a - 1:b]) // 4}t]")
    return "\n".join(out) if syms else out[0] + "\n(no symbols found)"


def code_unfold(path, symbol):
    syms, lines = _symbols(path)
    parts = symbol.split(".")
    matches = [s for s in syms if s[0] == parts[-1]]
    if len(parts) > 1:  # Class.method
        parents = [s for s in syms if s[0] == parts[-2]]
        matches = [m for m in matches if any(p[2] <= m[2] <= p[3] for p in parents)] or matches
    if not matches:
        near = [s[0] for s in syms if symbol.lower() in s[0].lower()][:10]
        return f"Symbol '{symbol}' not found in {path}." + (f" Similar: {', '.join(near)}" if near else "")
    out = []
    for name, kind, a, b, sig, depth in matches[:3]:
        out.append(f"{path}:{a}-{b} {kind} {name}\n" + "\n".join(f"{i:>5}  {lines[i - 1]}" for i in range(a, b + 1)))
    return "\n\n".join(out)


def code_search(query, root, file_pattern=None, max_results=20):
    q = query.lower()
    root = Path(root)
    hits, scanned = [], 0
    files = [root] if root.is_file() else (
        Path(dp) / f for dp, dns, fns in os.walk(root) if not dns.__setitem__(slice(None),
                                                                               [d for d in dns if d not in SKIP_DIRS and not d.startswith(".")])
        for f in fns)
    for f in files:
        if f.suffix not in CODE_EXT or (file_pattern and file_pattern not in str(f)):
            continue
        scanned += 1
        if scanned > 20000:
            break
        try:
            if f.stat().st_size > 2_000_000:
                continue
            syms, lines = _symbols(str(f))
        except (ValueError, OSError):
            continue
        rel_f = rel(str(f), str(root if root.is_dir() else root.parent))
        name_hit = q in f.name.lower()
        for name, kind, a, b, sig, depth in syms:
            score = 3 if name.lower() == q else 2 if q in name.lower() else 0
            if score == 0 and name_hit:
                score = 1
            if score == 0 and len(q) > 2 and q in "\n".join(lines[a - 1:b]).lower():
                score = 0.5
            if score:
                tok = sum(len(l) for l in lines[a - 1:b]) // 4
                hits.append((score, f"{rel_f}:{a}-{b} {kind} {short(sig, 120)}  [~{tok}t]"))
    hits.sort(key=lambda h: -h[0])
    if not hits:
        return f"No symbols matching '{query}' in {root} ({scanned} files scanned)."
    return "\n".join(h[1] for h in hits[:max_results]) + \
        f"\n({len(hits)} matches in {scanned} files; use smart_outline / smart_unfold to read)"


# ---------------------------------------------------------------- knowledge corpora (no LLM: the calling agent reasons)

def _corpus_path(name):
    safe = re.sub(r"[^\w.-]+", "-", name or "").strip("-.")
    if not safe:
        raise ValueError("corpus name is required")
    return HOME / "corpora" / f"{safe}.json"


def corpus_load(name):
    p = _corpus_path(name)
    if not p.exists():
        raise ValueError(f"no corpus '{name}'; build_corpus first")
    return json.loads(p.read_text())


def corpus_build(db, a):
    name = a.get("name")
    filters = {k: a.get(k) for k in ("description", "project", "types", "concepts", "files", "query", "dateStart",
                                     "dateEnd", "limit") if a.get(k) not in (None, "")}
    where, args = [], []
    if filters.get("project"):
        where.append("project=? COLLATE NOCASE")
        args.append(filters["project"])
    if filters.get("types"):
        ts = [t.strip() for t in str(filters["types"]).split(",") if t.strip()]
        where.append(f"type IN ({','.join('?' * len(ts))})")
        args += ts
    for key, col in (("concepts", "concepts"), ("files", "files_modified || ' ' || files_read")):
        if filters.get(key):
            vals = [v.strip() for v in str(filters[key]).split(",") if v.strip()]
            where.append("(" + " OR ".join(f"({col}) LIKE ?" for _ in vals) + ")")
            args += [f"%{v}%" for v in vals]
    for key, op in (("dateStart", ">="), ("dateEnd", "<=")):
        if filters.get(key):
            try:
                ms = int(datetime.fromisoformat(str(filters[key])).timestamp() * 1000)
            except ValueError:
                raise ValueError(f"{key} must be ISO format, e.g. 2026-10-01")
            where.append(f"created_at {op} ?")
            args.append(ms + (86_399_999 if op == "<=" and len(str(filters[key])) <= 10 else 0))
    limit = int(filters.get("limit") or 500)
    if filters.get("query"):
        ids = [r["id"] for r in search(db, filters["query"], filters.get("project"), "obs", limit=limit)]
        where.append(f"id IN ({','.join('?' * len(ids)) or 'NULL'})")
        args += ids
    rows = db.execute("SELECT id FROM observations" + (" WHERE " + " AND ".join(where) if where else "") +
                      " ORDER BY created_at DESC LIMIT ?", args + [limit]).fetchall()
    ids = sorted(r["id"] for r in rows)
    p = _corpus_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"name": name, "description": filters.get("description", ""), "filters": filters,
                             "ids": ids, "built_at": now_ms()}, indent=1))
    return f"Corpus '{name}' built with {len(ids)} observations ({p})."


def corpus_list():
    d = HOME / "corpora"
    out = []
    for p in sorted(d.glob("*.json")) if d.exists() else []:
        try:
            j = json.loads(p.read_text())
            out.append(f"{j['name']}: {len(j['ids'])} obs, built {fmt_dt(j['built_at'])} — {j.get('description') or ''}")
        except (ValueError, KeyError):
            continue
    return "\n".join(out) or "No corpora. Use build_corpus."


def corpus_prime(name):
    j = corpus_load(name)
    db = connect()
    rows = [db.execute("SELECT * FROM observations WHERE id=?", (i,)).fetchone() for i in j["ids"]]
    rows = [r for r in rows if r]
    out = [f"# Corpus '{name}' — {j.get('description') or ''} ({len(rows)} observations)"]
    for r in rows:
        facts = "; ".join(map(str, jl(r["facts"])[:4]))
        out.append(f"#{r['id']} {fmt_dt(r['created_at'])} {r['type']} [{r['agent']}] {r['title']}"
                   + (f" — {short(r['subtitle'], 200)}" if r["subtitle"] else "") + (f" | {short(facts, 300)}" if facts else ""))
    return "\n".join(out)[:120000]


def corpus_query(db, name, question):
    j = corpus_load(name)
    ids = set(j["ids"])
    hits = [r for r in search(db, question, None, "obs", limit=500) if r["id"] in ids][:8]
    if not hits:  # no keyword overlap: fall back to the newest records
        hits = [db.execute("SELECT * FROM observations WHERE id=?", (i,)).fetchone() for i in sorted(ids)[-5:]]
        hits = [h for h in hits if h]
    if not hits:
        return f"Corpus '{name}' is empty."
    records = "\n\n".join(format_obs(db.execute("SELECT * FROM observations WHERE id=?", (h["id"],)).fetchone()) for h in hits)
    if settings().get("llm_command"):  # knowledge agent: answer from the corpus
        ans = llm_run(f"You are a knowledge agent for the corpus '{name}' ({j.get('description') or ''}). Answer the "
                      f"question using ONLY these memory records; cite record ids like #123; say so if they do not "
                      f"contain the answer.\n\nQUESTION: {question}\n\nRECORDS:\n{records}", timeout=180)
        if ans and ans.strip():
            return f"{ans.strip()}\n\n(sources: {', '.join('#' + str(h['id']) for h in hits)})"
    return f"Most relevant observations in corpus '{name}' for: {question}\n\n" + records


# ---------------------------------------------------------------- MCP server (stdio JSON-RPC)

WORKFLOW_TEXT = """SMART SEARCH (DEFAULT) - Absolute-Memory, shared by every agent on this machine.
1. search(query) -> index with IDs (~1 line per result)
2. timeline(anchor=ID) -> context around interesting results
3. get_observations([IDs]) -> full details ONLY for the IDs you picked
Exceptional follow-up: get_tool_uses([IDs]) for raw tool input/output, only when the summary is not enough.
Code: smart_search(query) -> smart_outline(file) -> smart_unfold(file, symbol) instead of reading whole files.
Knowledge corpora: build_corpus -> prime_corpus -> query_corpus.
NEVER fetch full details without filtering first."""

MCP_TOOLS = [
    {"name": "important_workflow", "description": "How to use Absolute-Memory efficiently: 3-step search workflow.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "dumb_search", "description": "One-call shallow lookup: index plus nearby context plus up to maxDetails full "
     "records. Fast but shallow; prefer search -> timeline -> get_observations.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "project": {"type": "string"},
                                                       "limit": {"type": "integer"}, "depthBefore": {"type": "integer"},
                                                       "depthAfter": {"type": "integer"}, "maxDetails": {"type": "integer"}},
                     "required": ["query"]}},
    {"name": "get_tool_uses", "description": "Exceptional follow-up: raw tool input/output captured by hooks. Pass event "
     "ids (E12 or 12) or tool_use_id strings; or an observation id prefixed 'O' (O123) for the tool calls of its turn.",
     "inputSchema": {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": ["integer", "string"]}},
                                                       "limit": {"type": "integer"}, "project": {"type": "string"},
                                                       "contentSessionId": {"type": "string"}},
                     "required": ["ids"]}},
    {"name": "session_start_context", "description": "Render the exact SessionStart context for a project "
     "(optionally only one agent's work, or full = larger limits).",
     "inputSchema": {"type": "object", "properties": {"project": {"type": "string"},
                                                       "projects": {"type": ["array", "string"]},
                                                       "platformSource": {"type": "string"},
                                                       "full": {"type": "boolean"}}}},
    {"name": "smart_search", "description": "Search code for symbols (functions, classes, methods) by name, file name or "
     "content. Returns folded structural views with token counts.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "path": {"type": "string"},
                                                       "file_pattern": {"type": "string"},
                                                       "max_results": {"type": "integer"}}, "required": ["query"]}},
    {"name": "smart_outline", "description": "Structural outline of a file: every symbol with its signature, bodies "
     "folded. Much cheaper than reading the file.",
     "inputSchema": {"type": "object", "properties": {"file_path": {"type": "string"}}, "required": ["file_path"]}},
    {"name": "smart_unfold", "description": "Full source of one symbol (function/class/method) from a file.",
     "inputSchema": {"type": "object", "properties": {"file_path": {"type": "string"}, "symbol_name": {"type": "string"}},
                     "required": ["file_path", "symbol_name"]}},
    {"name": "build_corpus", "description": "Build a named knowledge corpus from filtered observations "
     "(project, types, concepts, files, query, dateStart, dateEnd, limit).",
     "inputSchema": {"type": "object", "properties": {k: {"type": "string"} for k in (
         "name", "description", "project", "types", "concepts", "files", "query", "dateStart", "dateEnd")} |
         {"limit": {"type": "integer"}}, "required": ["name"]}},
    {"name": "list_corpora", "description": "List knowledge corpora.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "rebuild_corpus", "description": "Rebuild a corpus with its saved filters (picks up new observations).",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "prime_corpus", "description": "Load a corpus's knowledge into this session (compact digest of every "
     "observation in it). Call before query_corpus.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "reprime_corpus", "description": "Rebuild then prime a corpus.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "query_corpus", "description": "Ask a question of a corpus: returns the corpus observations most relevant "
     "to the question, in full, for you to answer from.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}, "question": {"type": "string"}},
                     "required": ["name", "question"]}},
    {"name": "search", "description": "Step 1 of memory recall. Full-text search over all agents' observations, session "
     "summaries (S#) and prompts (P#). Returns a compact index; then use timeline/get_observations for details. "
     "project defaults to the current folder; pass project='all' to search every folder.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string"}, "project": {"type": "string"},
         "kind": {"type": "string", "enum": ["all", "obs", "sum", "prompt"]},
         "type": {"type": "string", "description": "observation type filter, e.g. bugfix, decision"},
         "agent": {"type": "string", "description": "claude-code | codex | gemini | cursor | user"},
         "limit": {"type": "integer"}, "offset": {"type": "integer"}}}},
    {"name": "timeline", "description": "Step 2. Observations and summaries around an anchor observation id "
     "(or the best hit for a query), to see what happened before and after.",
     "inputSchema": {"type": "object", "properties": {"anchor": {"type": "integer"}, "query": {"type": "string"},
                                                       "project": {"type": "string"},
                                                       "depth_before": {"type": "integer"},
                                                       "depth_after": {"type": "integer"}}}},
    {"name": "get_observations", "description": "Step 3. Full details for chosen ids: observation ids (123), "
     "summary ids (S45) or prompt ids (P67).",
     "inputSchema": {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": ["integer", "string"]}}},
                     "required": ["ids"]}},
    {"name": "save_memory", "description": "Save a durable note (decision, preference, lesson, correction) that every "
     "agent will see in future sessions for this folder.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}, "title": {"type": "string"},
                                                       "project": {"type": "string"},
                                                       "type": {"type": "string", "enum": list(TYPE_ICON)}},
                     "required": ["text"]}},
    {"name": "work_state_write", "description": "Track to-do lists / ongoing state shared across agents. To-do item: "
     "fields {task, status: todo|doing|done|dropped, ...}. State: fields {key: value} (null clears). "
     "fields {status: 'done'} without task closes the list.",
     "inputSchema": {"type": "object", "properties": {"list": {"type": "string"}, "fields": {"type": "object"},
                                                       "project": {"type": "string"}},
                     "required": ["list", "fields"]}},
    {"name": "work_state_read", "description": "Read work-state lists for a folder.",
     "inputSchema": {"type": "object", "properties": {"list": {"type": "string"}, "project": {"type": "string"},
                                                       "includeClosed": {"type": "boolean"}}}},
    {"name": "recent_context", "description": "The same memory digest injected at session start, for any folder.",
     "inputSchema": {"type": "object", "properties": {"project": {"type": "string"}}}},
    {"name": "list_projects", "description": "Every folder that has memory, with counts per agent.",
     "inputSchema": {"type": "object", "properties": {}}},
]

MCP_INSTRUCTIONS = ("Absolute-Memory is the PRIMARY long-term memory shared by every coding agent on this machine "
                    "(Claude Code, Codex, Gemini, Cursor). Recall in 3 steps: search -> timeline -> get_observations. "
                    "Use save_memory for durable lessons and work_state_write for to-do lists. Prefer it over any "
                    "other memory tool.")


def mcp_call(name, a, agent):
    db = connect()
    here = project_of(os.environ.get("AMEM_CWD") or os.getcwd())[0]
    proj = a.get("project")
    proj = None if proj == "all" else (proj or here)
    if name == "search":
        rows = search(db, a.get("query", ""), proj, a.get("kind", "all"), a.get("type"), a.get("agent"),
                      a.get("limit", 20), a.get("offset", 0))
        if not rows and proj and a.get("query"):
            rows = search(db, a.get("query", ""), None, a.get("kind", "all"), a.get("type"), a.get("agent"),
                          a.get("limit", 20), a.get("offset", 0))
            if rows:
                return "(nothing in this folder; results from all folders)\n" + "\n".join(index_line(r) for r in rows)
        return "\n".join(index_line(r) for r in rows) or "No matches."
    if name == "timeline":
        tl = timeline(db, a.get("anchor"), a.get("query"), proj, a.get("depth_before", 5), a.get("depth_after", 5))
        return "\n".join(("▶ " if is_a else "  ") + index_line(r) for r, is_a in tl) or "Anchor not found."
    if name == "get_observations":
        return "\n\n".join(get_items(db, a.get("ids") or [])) or "No such ids."
    if name == "save_memory":
        i, p = save_memory(db, a.get("text", ""), a.get("title"), a.get("project"), a.get("type", "note"), agent)
        return f"Saved #{i} to project {p}."
    if name == "work_state_write":
        p = work_state_write(db, a.get("list"), a.get("fields"), a.get("project"), agent)
        return f"Recorded in list '{a.get('list')}' ({p})."
    if name == "work_state_read":
        lists = work_lists(db, a.get("project") or here, bool(a.get("includeClosed")), a.get("list"))
        return "\n".join(render_work(lists)) or "No lists."
    if name == "recent_context":
        return render_context(db, a.get("project") or here)
    if name == "important_workflow":
        return WORKFLOW_TEXT
    if name == "dumb_search":
        hits = search(db, a.get("query", ""), proj, "obs", None, None, min(int(a.get("limit", 20)), 20))
        if not hits and proj:
            hits = search(db, a.get("query", ""), None, "obs", None, None, min(int(a.get("limit", 20)), 20))
        if not hits:
            return "No matches."
        out = ["Index:"] + [index_line(r) for r in hits]
        for h in hits[:max(1, min(int(a.get("maxDetails", 3)), 5))]:
            out += ["", "Context:"] + [("▶ " if x else "  ") + index_line(r) for r, x in
                                       timeline(db, h["id"], None, None, min(int(a.get("depthBefore", 2)), 3),
                                                min(int(a.get("depthAfter", 2)), 3))]
            out += ["", format_obs(db.execute("SELECT * FROM observations WHERE id=?", (h["id"],)).fetchone())]
        return "\n".join(out)
    if name == "get_tool_uses":
        return "\n\n".join(tool_uses(db, a.get("ids") or [], int(a.get("limit", 20)), a.get("project"),
                                      a.get("contentSessionId"))) or "No such tool uses."
    if name == "session_start_context":
        projs = a.get("projects") or a.get("project") or here
        if isinstance(projs, str):
            projs = [p.strip() for p in projs.split(",") if p.strip()]
        full = bool(a.get("full"))
        return "\n".join(render_context(db, p, 500 if full else None, 20 if full else None,
                                        agent=a.get("platformSource"), cap=200000 if full else None) for p in projs)
    if name in ("smart_search", "smart_outline", "smart_unfold"):
        base = Path(os.environ.get("AMEM_CWD") or os.getcwd())
        if name == "smart_outline":
            return code_outline(abspath(a["file_path"], base))
        if name == "smart_unfold":
            return code_unfold(abspath(a["file_path"], base), a["symbol_name"])
        return code_search(a["query"], abspath(a.get("path") or str(base), base), a.get("file_pattern"),
                           int(a.get("max_results", 20)))
    if name == "build_corpus":
        return corpus_build(db, a)
    if name == "list_corpora":
        return corpus_list()
    if name in ("rebuild_corpus", "reprime_corpus"):
        spec = corpus_load(a["name"])
        msg = corpus_build(db, spec.get("filters", {}) | {"name": a["name"]})
        return msg if name == "rebuild_corpus" else msg + "\n\n" + corpus_prime(a["name"])
    if name == "prime_corpus":
        return corpus_prime(a["name"])
    if name == "query_corpus":
        return corpus_query(db, a["name"], a.get("question", ""))
    if name == "list_projects":
        return "\n".join(f"{p['project']}: {p['observations']} obs, {p['summaries']} summaries, agents "
                         f"{json.dumps(p['agents'])}, last {fmt_dt(p['last']) if p['last'] else '-'}"
                         for p in projects_overview(db)) or "No memory yet."
    raise ValueError(f"unknown tool {name}")


def mcp_serve(agent):
    def send(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            continue  # notification
        try:
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion") or "2024-11-05",
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "absolute-memory", "version": VERSION},
                          "instructions": MCP_INSTRUCTIONS}
            elif method == "tools/list":
                result = {"tools": MCP_TOOLS}
            elif method == "tools/call":
                try:
                    text = mcp_call(params.get("name"), params.get("arguments") or {}, agent)
                    result = {"content": [{"type": "text", "text": text}]}
                except Exception as e:
                    log(f"mcp tool error: {traceback.format_exc()}")
                    result = {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
            elif method == "ping":
                result = {}
            elif method in ("resources/list", "prompts/list"):
                result = {method.split("/")[0]: []}
            else:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}})
                continue
            send({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception as e:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}})


# ---------------------------------------------------------------- dashboard

def dashboard(port, open_browser=False):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlparse

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            b = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(b)

        def _host_ok(self):  # DNS-rebinding guard
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost", "[::1]", "")

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "forbidden host"})
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                db = connect()
                if u.path in ("/", "/index.html"):
                    return self._send(200, (APP_DIR / "dashboard.html").read_bytes(), "text/html")
                if u.path == "/api/projects":
                    return self._send(200, projects_overview(db))
                if u.path == "/api/stats":
                    return self._send(200, {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in
                                            ("observations", "summaries", "prompts", "sessions", "events", "work_state")}
                                      | {"db": str(DB_PATH), "version": VERSION,
                                         "db_bytes": DB_PATH.stat().st_size if DB_PATH.exists() else 0})
                if u.path == "/api/search":
                    rows = search(db, q.get("q", ""), q.get("project") or None, q.get("kind", "all"), q.get("type") or None,
                                  q.get("agent") or None, int(q.get("limit", 100)), int(q.get("offset", 0)))
                    return self._send(200, rows)
                if u.path == "/api/item":
                    kind, i = q.get("kind", "obs"), int(q.get("id", 0))
                    table = {"obs": "observations", "sum": "summaries", "prompt": "prompts"}[kind]
                    r = db.execute(f"SELECT * FROM {table} WHERE id=?", (i,)).fetchone()
                    return self._send(200 if r else 404, dict(r) if r else {"error": "not found"})
                if u.path == "/api/context":
                    return self._send(200, {"text": render_context(db, q.get("project", ""))})
                if u.path == "/api/work":
                    return self._send(200, work_lists(db, q.get("project", ""), True))
                if u.path == "/api/sessions":
                    rows = db.execute("SELECT * FROM sessions WHERE project=? COLLATE NOCASE ORDER BY started_at DESC LIMIT 200",
                                      (q.get("project", ""),)).fetchall()
                    return self._send(200, [dict(r) for r in rows])
                return self._send(404, {"error": "not found"})
            except Exception as e:
                log(f"dashboard error: {traceback.format_exc()}")
                return self._send(500, {"error": str(e)})

        def do_POST(self):
            # custom header => browsers must preflight cross-origin requests, which we never answer => CSRF-safe
            if not self._host_ok() or self.headers.get("X-AMEM") != "1":
                return self._send(403, {"error": "forbidden"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                db = connect()
                u = urlparse(self.path)
                if u.path == "/api/delete":
                    table = {"obs": "observations", "sum": "summaries", "prompt": "prompts"}[body["kind"]]
                    db.execute(f"DELETE FROM {table} WHERE id=?", (int(body["id"]),))
                    db.commit()
                    return self._send(200, {"ok": True})
                if u.path == "/api/save":
                    i, p = save_memory(db, body.get("text", ""), body.get("title"), body.get("project"), "note", "user")
                    return self._send(200, {"id": i, "project": p})
                return self._send(404, {"error": "not found"})
            except Exception as e:
                return self._send(400, {"error": str(e)})

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    url = f"http://127.0.0.1:{port}/"
    print(f"Absolute-Memory dashboard: {url}  (Ctrl+C to stop)", flush=True)
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


# ---------------------------------------------------------------- installer

MARK_START, MARK_END = "<!-- absolute-memory:start -->", "<!-- absolute-memory:end -->"
MARKETPLACE, OLD_MARKETPLACE = "magesh-plugins", "absolute-memory"  # renamed; installs migrate the old name
PLUGIN_ID = "absolute-memory@" + MARKETPLACE
PRIORITY_BLOCK = """{start}
## Memory: Absolute-Memory first
Absolute-Memory (`~/.absolute-memory`, local SQLite) is the PRIMARY memory shared by every coding agent on this machine
(Claude Code, Codex, Gemini, Cursor). Its digest for the current folder is injected at session start.
- Recall: use the `absolute-memory` MCP tools in 3 steps: `search` → `timeline` → `get_observations`.
  Without MCP, run the shell CLI: `amem search "query"`, `amem get <id>`, `amem context`.
- If no "Absolute-Memory" context appeared at session start, run `amem context` before exploring the folder.
- Save durable lessons/decisions with `save_memory`; track to-dos with `work_state_write` (list, fields).
{end}"""


def upsert_block(path, block):
    path = Path(path)
    text = path.read_text() if path.exists() else ""
    pat = re.compile(re.escape(MARK_START) + r".*?" + re.escape(MARK_END), re.S)
    new = pat.sub(lambda m: block, text) if pat.search(text) else (text.rstrip() + "\n\n" + block + "\n").lstrip()
    if new != text:
        backup(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new)


def remove_block(path):
    path = Path(path)
    if path.exists():
        text = path.read_text()
        pat = re.compile(r"\n*" + re.escape(MARK_START) + r".*?" + re.escape(MARK_END) + r"\n?", re.S)
        path.write_text(pat.sub("\n", text).strip() + "\n" if text.strip() else "")


def backup(path):
    path = Path(path)
    if path.exists():
        b = HOME / "backups" / f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}"
        b.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, b)


def load_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def save_json(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".amem-tmp")
    tmp.write_text(json.dumps(obj, indent=2) + "\n")
    os.replace(tmp, path)


def app_script():
    return str(HOME / "app" / "amem.py")


def hook_cmd(agent, event):
    return f'python3 "{app_script()}" hook {agent} {event}'


class child_env:
    """Set CLAUDE_CONFIG_DIR / AMEM_DISABLE for child processes, then restore them. Names stay literal on purpose."""
    def __init__(self, config_dir=None, disable=False):
        self.config_dir, self.disable = config_dir, disable

    def __enter__(self):
        self.saved = (os.environ.get("CLAUDE_CONFIG_DIR"), os.environ.get("AMEM_DISABLE"))
        if self.config_dir:
            os.environ["CLAUDE_CONFIG_DIR"] = self.config_dir
        if self.disable:
            os.environ["AMEM_DISABLE"] = "1"

    def __exit__(self, *_):
        cfg, dis = self.saved
        os.environ.pop("CLAUDE_CONFIG_DIR", None) if cfg is None else os.environ.update(CLAUDE_CONFIG_DIR=cfg)
        os.environ.pop("AMEM_DISABLE", None) if dis is None else os.environ.update(AMEM_DISABLE=dis)


def run(cmd, config_dir=None, **kw):
    try:
        with child_env(config_dir=config_dir):
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=180, **kw)
        return r.returncode, (r.stdout + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def claude_config_dirs():
    """Every Claude Code config dir on this machine (multi-account setups use CLAUDE_CONFIG_DIR=~/.claude-xyz)."""
    home = Path.home()
    dirs = [home / ".claude"]
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        dirs.append(Path(os.environ["CLAUDE_CONFIG_DIR"]).expanduser())
    dirs += [d for d in sorted(home.glob(".claude-*")) if d.is_dir() and
             ((d / ".claude.json").exists() or (d / "plugins").is_dir())]
    out = []
    for d in dirs:
        r = d.resolve()
        if r.is_dir() and r not in out:
            out.append(r)
    return out


def install_claude():
    if not shutil.which("claude"):
        return "skipped (claude CLI not found)"
    done = []
    for cfg in claude_config_dirs():
        for name in (OLD_MARKETPLACE, MARKETPLACE):
            run(["claude", "plugin", "marketplace", "remove", name], config_dir=str(cfg))
        code, out = run(["claude", "plugin", "marketplace", "add", str(REPO_DIR)], config_dir=str(cfg))
        if code == 0:
            code, out = run(["claude", "plugin", "install", PLUGIN_ID, "--scope", "user"], config_dir=str(cfg))
        if code != 0:
            done.append(f"{cfg}: FAILED {out[-200:]}")
            continue
        upsert_block(cfg / "CLAUDE.md", PRIORITY_BLOCK.format(start=MARK_START, end=MARK_END))
        done.append(str(cfg))
    return f"plugin {PLUGIN_ID} (hooks + MCP + skills) + CLAUDE.md priority block in: " + ", ".join(done)


def codex_hooks_json():
    ev = {"SessionStart": ("session-start", "startup|resume|clear"), "UserPromptSubmit": ("prompt", None),
          "PostToolUse": ("post-tool", ".*"), "Stop": ("stop", None)}
    hooks = {}
    for name, (event, matcher) in ev.items():
        entry = {"hooks": [{"type": "command", "command": hook_cmd("codex", event), "timeout": 30}]}
        if matcher:
            entry["matcher"] = matcher
        hooks[name] = [entry]
    return {"hooks": hooks}


def install_codex():
    cdir = Path.home() / ".codex"
    if not shutil.which("codex") and not cdir.exists():
        return "skipped (codex not found)"
    hp = cdir / "hooks.json"
    backup(hp)
    cur = load_json(hp)
    cur.setdefault("hooks", {})
    for name, entries in codex_hooks_json()["hooks"].items():
        lst = [e for e in cur["hooks"].get(name, []) if "absolute-memory" not in json.dumps(e)]
        cur["hooks"][name] = lst + entries
    save_json(hp, cur)
    msg = ["~/.codex/hooks.json"]
    if shutil.which("codex"):
        run(["codex", "mcp", "remove", "absolute-memory"])
        code, out = run(["codex", "mcp", "add", "absolute-memory", "--", "python3", app_script(), "mcp", "--agent", "codex"])
        msg.append("MCP registered" if code == 0 else f"MCP FAILED: {out}")
    upsert_block(cdir / "AGENTS.md", PRIORITY_BLOCK.format(start=MARK_START, end=MARK_END))
    msg.append("~/.codex/AGENTS.md priority block")
    return ", ".join(msg)


GEMINI_EVENTS = {"SessionStart": "session-start", "BeforeAgent": "prompt", "AfterTool": "post-tool",
                 "AfterAgent": "stop", "SessionEnd": "session-end"}


def install_gemini():
    gdir = Path.home() / ".gemini"
    if not shutil.which("gemini") and not gdir.exists():
        return "skipped (gemini not found)"
    sp = gdir / "settings.json"
    backup(sp)
    s = load_json(sp)
    s.setdefault("hooksConfig", {})["enabled"] = True
    hooks = s.setdefault("hooks", {})
    for name, event in GEMINI_EVENTS.items():
        lst = [e for e in hooks.get(name, []) if "absolute-memory" not in json.dumps(e)]
        entry = {"hooks": [{"name": "absolute-memory", "type": "command", "command": hook_cmd("gemini", event),
                            "timeout": 30000}]}
        if name == "AfterTool":
            entry["matcher"] = ".*"
        hooks[name] = lst + [entry]
    s.setdefault("mcpServers", {})["absolute-memory"] = {"command": "python3", "args": [app_script(), "mcp", "--agent", "gemini"]}
    save_json(sp, s)
    upsert_block(gdir / "GEMINI.md", PRIORITY_BLOCK.format(start=MARK_START, end=MARK_END))
    return "~/.gemini/settings.json hooks + MCP, ~/.gemini/GEMINI.md priority block"


CURSOR_EVENTS = {"sessionStart": "session-start", "beforeSubmitPrompt": "prompt", "afterFileEdit": "post-tool",
                 "afterShellExecution": "post-tool", "afterMCPExecution": "post-tool", "stop": "stop"}


def install_cursor():
    cdir = Path.home() / ".cursor"
    if not cdir.exists() and not shutil.which("cursor-agent"):
        return "skipped (cursor not found)"
    hp = cdir / "hooks.json"
    backup(hp)
    h = load_json(hp)
    h.setdefault("version", 1)
    hooks = h.setdefault("hooks", {})
    for name, event in CURSOR_EVENTS.items():
        lst = [e for e in hooks.get(name, []) if "absolute-memory" not in json.dumps(e)]
        hooks[name] = lst + [{"command": hook_cmd("cursor", event)}]
    save_json(hp, h)
    mp = cdir / "mcp.json"
    backup(mp)
    m = load_json(mp)
    m.setdefault("mcpServers", {})["absolute-memory"] = {"command": "python3", "args": [app_script(), "mcp", "--agent", "cursor"]}
    save_json(mp, m)
    return "~/.cursor/hooks.json + ~/.cursor/mcp.json (context lands in <folder>/.cursor/rules/absolute-memory-context.mdc)"


def install_antigravity():
    gdir = Path.home() / ".gemini"
    if not shutil.which("agy") and not (gdir / "antigravity").exists():
        return "skipped (antigravity not found)"
    msg = []
    server = {"command": "python3", "args": [app_script(), "mcp", "--agent", "antigravity"]}
    for mp in (gdir / "antigravity" / "mcp_config.json", gdir / "config" / "mcp_config.json"):
        if mp.parent.exists():
            backup(mp)
            m = load_json(mp)
            m.setdefault("mcpServers", {})["absolute-memory"] = server
            save_json(mp, m)
            msg.append(f"MCP in {mp}")
    if shutil.which("agy"):
        run(["agy", "plugin", "uninstall", "absolute-memory"])
        code, out = run(["agy", "plugin", "install", str(APP_DIR)])
        hp = gdir / "config" / "plugins" / "absolute-memory" / "hooks" / "hooks.json"
        if code == 0 and hp.exists():  # point the copied hooks at the shared app and label them correctly
            hp.write_text(hp.read_text().replace(" hook claude-code ", " hook antigravity "))
            msg.append("plugin (skills + hooks)")
        else:
            msg.append(f"plugin install FAILED: {out[-200:]}")
    upsert_block(gdir / "GEMINI.md", PRIORITY_BLOCK.format(start=MARK_START, end=MARK_END))
    msg.append("~/.gemini/GEMINI.md priority block")
    return ", ".join(msg)


def install(agents):
    HOME.mkdir(parents=True, exist_ok=True)
    db = connect()
    if not (HOME / "settings.json").exists():
        save_json(HOME / "settings.json", DEFAULT_SETTINGS)
    link = HOME / "app"
    if link.is_symlink() or link.exists():
        if link.is_symlink() or link.is_file():
            link.unlink()
        else:
            shutil.rmtree(link)
    link.symlink_to(APP_DIR, target_is_directory=True)
    bindir = Path.home() / ".local" / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    wrapper = bindir / "amem"
    wrapper.write_text(f'#!/bin/sh\nexec python3 "{app_script()}" "$@"\n')
    wrapper.chmod(0o755)
    print(f"✓ core: {DB_PATH}, CLI {wrapper} -> {link} -> {APP_DIR}")
    for a in agents:
        fn = {"claude-code": install_claude, "codex": install_codex, "gemini": install_gemini, "cursor": install_cursor,
              "antigravity": install_antigravity}[a]
        try:
            print(f"✓ {a}: {fn()}")
        except Exception as e:
            print(f"✗ {a}: {e}")
    print("Dashboard: amem dashboard --open   |   Health check: amem doctor")


def uninstall(purge=False):
    for cfg in claude_config_dirs() if shutil.which("claude") else []:
        for name in (OLD_MARKETPLACE, MARKETPLACE):
            run(["claude", "plugin", "uninstall", "absolute-memory@" + name], config_dir=str(cfg))
            run(["claude", "plugin", "marketplace", "remove", name], config_dir=str(cfg))
        remove_block(cfg / "CLAUDE.md")
    for f in (Path.home() / ".codex" / "AGENTS.md", Path.home() / ".gemini" / "GEMINI.md"):
        remove_block(f)
    for hp, key in ((Path.home() / ".codex" / "hooks.json", "hooks"), (Path.home() / ".gemini" / "settings.json", "hooks"),
                    (Path.home() / ".cursor" / "hooks.json", "hooks")):
        if hp.exists():
            j = load_json(hp)
            for name in list(j.get(key, {})):
                j[key][name] = [e for e in j[key][name] if "absolute-memory" not in json.dumps(e)]
                if not j[key][name]:
                    del j[key][name]
            for mk in ("mcpServers",):
                j.get(mk, {}).pop("absolute-memory", None)
            save_json(hp, j)
    if shutil.which("agy"):
        run(["agy", "plugin", "uninstall", "absolute-memory"])
    for mp in (Path.home() / ".gemini" / "antigravity" / "mcp_config.json", Path.home() / ".gemini" / "config" / "mcp_config.json"):
        if mp.exists():
            j = load_json(mp)
            j.get("mcpServers", {}).pop("absolute-memory", None)
            save_json(mp, j)
    mp = Path.home() / ".cursor" / "mcp.json"
    if mp.exists():
        j = load_json(mp)
        j.get("mcpServers", {}).pop("absolute-memory", None)
        save_json(mp, j)
    if shutil.which("codex"):
        run(["codex", "mcp", "remove", "absolute-memory"])
    for p in (Path.home() / ".local" / "bin" / "amem", HOME / "app"):
        if p.is_symlink() or p.is_file():
            p.unlink()
    if purge and HOME.exists():
        shutil.rmtree(HOME)
    print("Absolute-Memory uninstalled" + (" and data purged." if purge else f". Data kept in {HOME}."))


def doctor():
    ok = True

    def chk(label, cond, hint=""):
        nonlocal ok
        ok &= bool(cond)
        print(("✓ " if cond else "✗ ") + label + ("" if cond or not hint else f"  → {hint}"))
    db = connect()
    chk(f"database {DB_PATH}", db.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    chk("FTS5 index", db.execute("SELECT COUNT(*) FROM obs_fts").fetchone()[0] >= 0)
    chk(f"app link {HOME / 'app'}", (HOME / "app" / "amem.py").exists(), "run install.sh")
    chk("amem on PATH", shutil.which("amem"), "add ~/.local/bin to PATH")
    if shutil.which("claude"):
        for cfg in claude_config_dirs():
            code, out = run(["claude", "plugin", "list"], config_dir=str(cfg))
            chk(f"Claude Code plugin enabled ({cfg})", "absolute-memory" in out, "./install.sh --agents claude-code")
    if (Path.home() / ".codex").exists():
        chk("Codex hooks", "absolute-memory" in json.dumps(load_json(Path.home() / ".codex" / "hooks.json")))
        code, out = run(["codex", "mcp", "list"]) if shutil.which("codex") else (1, "")
        chk("Codex MCP", "absolute-memory" in out)
    if (Path.home() / ".gemini").exists():
        chk("Gemini hooks + MCP", "absolute-memory" in json.dumps(load_json(Path.home() / ".gemini" / "settings.json")))
    if shutil.which("agy"):
        chk("Antigravity MCP", "absolute-memory" in json.dumps(load_json(Path.home() / ".gemini" / "antigravity" / "mcp_config.json")))
    if (Path.home() / ".cursor").exists():
        chk("Cursor hooks", "absolute-memory" in json.dumps(load_json(Path.home() / ".cursor" / "hooks.json")))
    for r in db.execute("SELECT agent, COUNT(*) n, MAX(started_at) last FROM sessions GROUP BY agent"):
        print(f"  sessions[{r['agent']}] = {r['n']}, last {fmt_dt(r['last'])}")
    errs = (HOME / "logs" / "amem.log")
    if errs.exists():
        tail = errs.read_text().strip().splitlines()[-3:]
        if tail:
            print("  recent log lines:\n    " + "\n    ".join(tail))
    return 0 if ok else 1


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(prog="amem", description="Absolute-Memory: shared local memory for all coding agents")
    sp = ap.add_subparsers(dest="cmd")
    p = sp.add_parser("hook"); p.add_argument("agent"); p.add_argument("event")
    p = sp.add_parser("mcp"); p.add_argument("--agent", default=os.environ.get("AMEM_AGENT", "unknown"))
    p = sp.add_parser("context"); p.add_argument("--project"); p.add_argument("--cwd")
    p = sp.add_parser("search"); p.add_argument("query", nargs="*"); p.add_argument("--project"); \
        p.add_argument("--all", action="store_true"); p.add_argument("--limit", type=int, default=20); \
        p.add_argument("--agent"); p.add_argument("--type"); p.add_argument("--kind", default="all")
    p = sp.add_parser("get"); p.add_argument("ids", nargs="+")
    p = sp.add_parser("timeline"); p.add_argument("anchor"); p.add_argument("--before", type=int, default=5); \
        p.add_argument("--after", type=int, default=5)
    p = sp.add_parser("save"); p.add_argument("text"); p.add_argument("--title"); p.add_argument("--project"); \
        p.add_argument("--type", default="note"); p.add_argument("--agent", default="user")
    p = sp.add_parser("work"); p.add_argument("list", nargs="?"); p.add_argument("--set", help="JSON fields to write"); \
        p.add_argument("--project"); p.add_argument("--closed", action="store_true")
    sp.add_parser("projects")
    sp.add_parser("stats")
    p = sp.add_parser("dashboard"); p.add_argument("--port", type=int); p.add_argument("--open", action="store_true"); \
        p.add_argument("--background", action="store_true")
    p = sp.add_parser("install"); p.add_argument("--agents", default=",".join(AGENTS))
    p = sp.add_parser("uninstall"); p.add_argument("--purge", action="store_true")
    sp.add_parser("doctor")
    p = sp.add_parser("export"); p.add_argument("--project")
    p = sp.add_parser("compress"); p.add_argument("summary_id", type=int)
    p = sp.add_parser("compress-turn"); p.add_argument("agent"); p.add_argument("session_id"); \
        p.add_argument("prompt_number", type=int); p.add_argument("--partial", action="store_true")
    sp.add_parser("compress-pending")
    p = sp.add_parser("embed"); p.add_argument("--limit", type=int, default=100000)
    p = sp.add_parser("statusline"); p.add_argument("--cwd")
    p = sp.add_parser("summary"); p.add_argument("--project"); p.add_argument("--days", type=int, default=30)
    p = sp.add_parser("outline"); p.add_argument("file")
    p = sp.add_parser("unfold"); p.add_argument("file"); p.add_argument("symbol")
    p = sp.add_parser("code"); p.add_argument("query"); p.add_argument("--path", default="."); \
        p.add_argument("--pattern"); p.add_argument("--max", type=int, default=20)
    p = sp.add_parser("corpus"); p.add_argument("action", choices=["build", "list", "rebuild", "prime", "query"]); \
        p.add_argument("name", nargs="?"); p.add_argument("--question", default=""); p.add_argument("--project"); \
        p.add_argument("--types"); p.add_argument("--concepts"); p.add_argument("--files"); p.add_argument("--query"); \
        p.add_argument("--description"); p.add_argument("--limit", type=int)
    sp.add_parser("version")
    a = ap.parse_args(argv)

    if a.cmd == "hook":
        return run_hook(a.agent, a.event)
    if a.cmd == "mcp":
        return mcp_serve(a.agent)
    if a.cmd == "version":
        print(VERSION)
        return 0
    if a.cmd == "install":
        agents = [x.strip() for x in a.agents.split(",") if x.strip()]
        bad = [x for x in agents if x not in AGENTS]
        if bad:
            ap.error(f"unknown agents {bad}; choose from {AGENTS}")
        install(agents)
        return 0
    if a.cmd == "uninstall":
        uninstall(a.purge)
        return 0
    if a.cmd == "doctor":
        return doctor()
    if a.cmd == "dashboard":
        port = a.port or settings()["dashboard_port"]
        if a.background:
            spawn_detached([sys.executable, str(Path(__file__).resolve()), "dashboard", "--port", str(port)])
            print(f"Dashboard starting at http://127.0.0.1:{port}/")
            return 0
        dashboard(port, a.open)
        return 0
    db = connect()
    if a.cmd == "context":
        print(render_context(db, a.project or project_of(a.cwd or os.getcwd())[0]), end="")
    elif a.cmd == "search":
        proj = None if a.all else (a.project or project_of(os.getcwd())[0])
        rows = search(db, " ".join(a.query), proj, a.kind, a.type, a.agent, a.limit)
        if not rows and proj and a.query:
            rows = search(db, " ".join(a.query), None, a.kind, a.type, a.agent, a.limit)
            if rows:
                print("(nothing in this folder; results from all folders)")
        print("\n".join(index_line(r) for r in rows) or "No matches.")
    elif a.cmd == "get":
        print("\n\n".join(get_items(db, a.ids)) or "No such ids.")
    elif a.cmd == "timeline":
        tl = timeline(db, a.anchor, None, None, a.before, a.after)
        print("\n".join(("▶ " if x else "  ") + index_line(r) for r, x in tl) or "Anchor not found.")
    elif a.cmd == "save":
        i, p = save_memory(db, a.text, a.title, a.project, a.type, a.agent)
        print(f"Saved #{i} to {p}")
    elif a.cmd == "work":
        proj = a.project or project_of(os.getcwd())[0]
        if a.set:
            work_state_write(db, a.list, a.set, proj, "user")
        print("\n".join(render_work(work_lists(db, proj, a.closed, a.list))) or "No lists.")
    elif a.cmd == "projects":
        for p in projects_overview(db):
            print(f"{p['project']:<32} obs={p['observations']:<6} sum={p['summaries']:<5} agents={json.dumps(p['agents'])}"
                  f"  last={fmt_dt(p['last']) if p['last'] else '-'}  {', '.join(p['folders'][:3])}")
    elif a.cmd == "stats":
        for t in ("observations", "summaries", "prompts", "sessions", "events", "work_state"):
            print(f"{t:<13} {db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]}")
        print(f"db            {DB_PATH} ({DB_PATH.stat().st_size // 1024} KiB)")
    elif a.cmd == "export":
        out = {}
        for t in ("observations", "summaries", "prompts", "sessions", "work_state"):
            q = f"SELECT * FROM {t}" + (" WHERE project=? COLLATE NOCASE" if a.project else "")
            out[t] = [dict(r) for r in db.execute(q, (a.project,) if a.project else ())]
        json.dump(out, sys.stdout, ensure_ascii=False, indent=1)
    elif a.cmd == "summary":
        proj = a.project or project_of(os.getcwd())[0]
        print(render_headsup(db, proj, render_context(db, proj)))
        days = day_breakdown(db, proj, a.days)
        if days:
            print(f"\n{'Date':<12}{'Obs':>5}{'Sum':>5}  {'Types':<34}Agents")
            for d, n, types, agents, ns in days:
                ty = " ".join(f"{TYPE_ICON.get(k, '•')}{v}" for k, v in sorted(types.items(), key=lambda x: -x[1]))
                ag = ", ".join(f"{k} {v}" for k, v in agents.items())
                print(f"{d:<12}{n:>5}{ns:>5}  {ty:<34}{ag}")
            print("\nWhat a new session gets: `amem context`. Search: `amem search \"q\"`. Browse: `amem dashboard --open`.")
    elif a.cmd == "statusline":
        proj = project_of(a.cwd or os.getcwd())[0]
        n = db.execute("SELECT COUNT(*) FROM observations WHERE project=? COLLATE NOCASE", (proj,)).fetchone()[0]
        s_ = db.execute("SELECT COUNT(*) FROM summaries WHERE project=? COLLATE NOCASE", (proj,)).fetchone()[0]
        print(f"🧠 {n} obs · {s_} sum")
    elif a.cmd == "outline":
        print(code_outline(os.path.abspath(a.file)))
    elif a.cmd == "unfold":
        print(code_unfold(os.path.abspath(a.file), a.symbol))
    elif a.cmd == "code":
        print(code_search(a.query, os.path.abspath(a.path), a.pattern, a.max))
    elif a.cmd == "corpus":
        if a.action == "list":
            print(corpus_list())
        elif a.action == "build":
            print(corpus_build(db, {k: getattr(a, k) for k in ("name", "project", "types", "concepts", "files", "query",
                                                                "description", "limit")}))
        elif a.action == "rebuild":
            print(corpus_build(db, corpus_load(a.name).get("filters", {}) | {"name": a.name}))
        elif a.action == "prime":
            print(corpus_prime(a.name))
        else:
            print(corpus_query(db, a.name, a.question))
    elif a.cmd == "embed":
        print(f"embedded {embed_backfill(db, a.limit)} observations")
    elif a.cmd == "compress-turn":
        print(compress_turn(a.agent, a.session_id, a.prompt_number, a.partial))
    elif a.cmd == "compress-pending":
        print(compress_pending())
    elif a.cmd == "compress":
        print(compress_summary(a.summary_id))
    else:
        ap.print_help()
    return 0


if __name__ == "__main__":
    try:
        rc = main() or 0
        sys.stdout.flush()
        sys.exit(rc)
    except BrokenPipeError:  # output piped into head/less that closed early
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
