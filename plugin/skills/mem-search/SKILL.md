---
name: mem-search
description: Recall past work from Absolute-Memory, the local memory shared by Claude Code, Codex, Gemini and Cursor. Use when the user asks "did we already…", "how did we fix…", "what did codex/claude do in this folder", or before re-investigating something that may have been solved in an earlier session by any agent.
---

# Absolute-Memory search

Absolute-Memory is the **primary** memory for this machine. Check it before re-investigating anything.

## Three steps (cheap → detailed)

1. **search** – compact index, ~1 line per hit.
   MCP: `search({query, project?, agent?, type?, kind?})` — `project` defaults to the current folder; `project: "all"` searches every folder.
   Shell: `amem search "query"` (add `--all` for every folder).
   IDs: `123` = observation, `S45` = session summary, `P67` = user prompt.
2. **timeline** – what happened around a hit: `timeline({anchor: 123})` / `amem timeline 123`.
3. **get_observations** – full detail for only the ids you picked: `get_observations({ids: [123, "S45"]})` / `amem get 123 S45`.

Do not fetch details for every hit; read the index, pick, then fetch.

## Filters
- `agent`: `claude-code`, `codex`, `gemini`, `cursor`, `user`
- `type`: `bugfix`, `feature`, `refactor`, `change`, `discovery`, `decision`, `note`, `security_alert`, `security_note`

## Writing memory
- `save_memory({text, title?, type?})` — decisions, preferences, corrections, lessons. Every agent sees them next session.
- `work_state_write({list, fields})` — to-do lists: `{task, status: todo|doing|done|dropped}`; state: `{key: value}`; `{status: "done"}` closes the list.
