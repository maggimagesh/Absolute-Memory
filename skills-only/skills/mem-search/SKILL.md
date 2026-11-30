---
name: mem-search
description: Recall past work from the local Absolute-Memory database (~/.absolute-memory/memory.db), shared with Codex, Gemini and Cursor when they run the full Absolute-Memory. Use when the user asks "did we already…", "how did we fix…", "what did we decide about…", or before re-investigating something that may have been solved earlier.
---

# Search Absolute-Memory (read-only)

The database is `~/.absolute-memory/memory.db`. If it does not exist, tell the user there is no memory yet and
that notes can be saved with the mem-save skill. This skill only reads; it never changes the database.

Project name = the folder name of the git root (`basename "$(git rev-parse --show-toplevel 2>/dev/null || pwd)"`).
Use `all` to search every folder.

## 1. Search (compact index)

```sh
python3 - "<search words>" "<project or all>" <<'PY'
import os, re, sqlite3, sys
q, proj = sys.argv[1], sys.argv[2]
db = sqlite3.connect("file:" + os.path.expanduser("~/.absolute-memory/memory.db") + "?mode=ro", uri=True)
terms = " ".join('"%s"' % t.replace('"', "") for t in re.findall(r"[\w][\w.\-/]*", q))
scope = "" if proj == "all" else " AND t.project = ? COLLATE NOCASE"
args = [terms] + ([] if proj == "all" else [proj])
for label, table, fts, col in (("#", "observations", "obs_fts", "t.title"), ("S", "summaries", "sum_fts", "t.request")):
    sql = (f"SELECT t.id, datetime(t.created_at/1000,'unixepoch','localtime'), t.agent, {col}, t.project FROM {fts} "
           f"JOIN {table} t ON t.id = {fts}.rowid WHERE {fts} MATCH ?{scope} ORDER BY bm25({fts}) LIMIT 15")
    for i, when, agent, title, project in db.execute(sql, args):
        print(f"{label}{i} {when} [{agent}] {(title or '')[:120]} ({project})")
PY
```

If nothing matches, retry with fewer or different words, then with `all`.

## 2. Details for the ids you picked

```sh
python3 - <id> <id> ... <<'PY'
import os, sqlite3, sys
db = sqlite3.connect("file:" + os.path.expanduser("~/.absolute-memory/memory.db") + "?mode=ro", uri=True)
db.row_factory = sqlite3.Row
for raw in sys.argv[1:]:
    s = raw.lstrip("#")
    table = "summaries" if s[:1] in "Ss" else "observations"
    r = db.execute(f"SELECT * FROM {table} WHERE id = ?", (int(s.lstrip("Ss")),)).fetchone()
    if r:
        print(f"--- {raw}")
        for k in r.keys():
            if r[k] not in (None, "", "[]") and k not in ("source_id", "title_norm"):
                print(f"{k}: {r[k]}")
PY
```

Ids: `123` is an observation, `S45` a session summary. Read the index first and fetch only what you need.
