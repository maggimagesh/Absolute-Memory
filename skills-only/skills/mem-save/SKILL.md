---
name: mem-save
description: Save a durable note (decision, lesson, preference, handoff) to the local Absolute-Memory database so later sessions and other agents can find it. Use when the user says "remember this", "save a note", "handoff", "save where we are", or before ending a long session.
---

# Save a note to Absolute-Memory

Nothing is recorded automatically in this skills-only version. A note exists only if you save it here.

Before saving:
- Never include secrets: API keys, tokens, passwords, private keys. This version has no automatic redaction.
- The note must stand alone. For a handoff: goal and status, exact files, commands and ids, what was ruled out and
  why, and the very next step.
- Show the user the title and text and save only after they agree.

Type is one of `note`, `decision`, `bugfix`, `feature`, `discovery`, `change`.
If `~/.absolute-memory/memory.db` does not exist, the command creates it from `schema.md` in this skill's folder
(pass that file's full path as the last argument).

```sh
python3 - "<type>" "<title>" "<text>" "<path to this skill's schema.md>" <<'PY'
import json, os, re, sqlite3, subprocess, sys, time
typ, title, text, schema = sys.argv[1:5]
path = os.path.expanduser("~/.absolute-memory/memory.db")
new = not os.path.exists(path)
os.makedirs(os.path.dirname(path), exist_ok=True)
db = sqlite3.connect(path, timeout=15)
if new:
    db.executescript(re.search(r"```sql\n(.*?)```", open(schema).read(), re.S).group(1))
top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip()
root = top or os.getcwd()
now = int(time.time() * 1000)
cur = db.execute(
    "INSERT INTO observations(agent, session_id, project, cwd, type, title, subtitle, facts, narrative, concepts,"
    " files_read, files_modified, created_at, updated_at, source, title_norm)"
    " VALUES('claude-code', 'manual', ?, ?, ?, ?, 'saved memory', '[]', ?, ?, '[]', '[]', ?, ?, 'manual', ?)",
    (os.path.basename(root), root, typ, title[:300], text[:8000], json.dumps(["note"]), now, now,
     " ".join(re.findall(r"[a-z0-9]+", title.lower()))))
db.commit()
print(f"Saved #{cur.lastrowid} to project {os.path.basename(root)}")
PY
```
