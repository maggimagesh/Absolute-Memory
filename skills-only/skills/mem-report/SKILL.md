---
name: mem-report
description: Standup, weekly digest or project timeline from the local Absolute-Memory database. Use when the user asks "what did I do yesterday", for a standup, "what happened this week", a progress report, or the history of a project.
---

# Reports from Absolute-Memory (read-only)

The database is `~/.absolute-memory/memory.db`. If it does not exist, say there is no memory yet.
This skill only reads. Pick the window from the request: standup = since the previous working day, weekly = the
last 7 days, project history = everything for one project (`<project>` = folder name of the git root, or `all`).

```sh
python3 - "<days back, e.g. 1, 7 or 3650>" "<project or all>" <<'PY'
import os, sqlite3, sys, time
days, proj = float(sys.argv[1]), sys.argv[2]
db = sqlite3.connect("file:" + os.path.expanduser("~/.absolute-memory/memory.db") + "?mode=ro", uri=True)
since = int((time.time() - days * 86400) * 1000)
scope, args = ("", [since]) if proj == "all" else (" AND project = ? COLLATE NOCASE", [since, proj])
print("== session summaries")
for r in db.execute("SELECT id, date(created_at/1000,'unixepoch','localtime'), project, agent, request, completed,"
                    " next_steps FROM summaries WHERE created_at >= ?" + scope + " ORDER BY created_at", args):
    print("S%s %s %s [%s] asked: %s | done: %s | next: %s" % tuple((str(x or ""))[:200] for x in r))
print("== notes, decisions and fixes")
for r in db.execute("SELECT id, date(created_at/1000,'unixepoch','localtime'), project, agent, type, title"
                    " FROM observations WHERE created_at >= ? AND type IN ('decision','bugfix','feature','note')"
                    + scope + " ORDER BY created_at", args):
    print("#%s %s %s [%s] %s: %s" % r)
PY
```

Write the report from this output only. Group by project, then agent. Standup: **Yesterday**, **Today**,
**Blockers**. Weekly: shipped, fixed, decided, open. History: phases with dates and the key decisions. Cite ids
(#123, S45) for every claim, and say plainly when a period has no records. Never invent work.
