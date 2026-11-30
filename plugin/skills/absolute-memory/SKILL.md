---
name: absolute-memory
description: Manage Absolute-Memory — open the dashboard, check health, save notes, show what is injected for a folder, configure an optional local LLM compressor. Use when the user mentions Absolute-Memory, "amem", the memory dashboard, or memory not showing up in another agent.
---

# Absolute-Memory operations

All data is local: `~/.absolute-memory/memory.db` (SQLite + FTS5). No cloud, no account, no size limit.

| Task | Command |
|---|---|
| Dashboard (which folder has what memory) | `amem dashboard --open` (or `--background`), http://127.0.0.1:37800 |
| Health check | `amem doctor` |
| What gets injected for this folder | `amem context` |
| All folders with counts per agent | `amem projects` |
| Search / details | `amem search "q" [--all]`, `amem get <id>`, `amem timeline <id>` |
| Save a note | `amem save "text" --title "t"` |
| To-do lists | `amem work <list> --set '{"task":"x","status":"doing"}'` |
| Re-install / add an agent | `~/Absolute-Memory/install.sh --agents claude-code,codex,gemini,cursor` |
| Export | `amem export [--project p] > memory.json` |

Settings: `~/.absolute-memory/settings.json`
- `context_observations`, `context_summaries`, `context_max_chars` — size of the session-start digest
- `llm_command` — optional local compressor that turns each turn into rich observations, e.g. `"ollama run qwen2.5:7b"` (empty = deterministic capture, no LLM)
- `exclude_projects` — folder names never recorded

Wrap anything in `<private>…</private>` in a prompt to keep it out of memory. Obvious secrets (API keys, tokens, private keys, `password=`) are redacted automatically.
