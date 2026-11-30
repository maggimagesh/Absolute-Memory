---
name: how-it-works
description: Explain how Absolute-Memory captures, stores and injects memory, and troubleshoot it. Use when the user asks how the memory works, why something was or was not remembered, or why another agent did not see it.
---

- Capture (hooks): prompt → `prompts`; edits and state-changing shell commands → `observations` (read-only commands → `events` only); end of turn → `summaries`; subagent results → observations. Everything is redacted (`<private>`, keys, tokens) before storage.
- Storage: `~/.absolute-memory/memory.db` (SQLite + FTS5), one file shared by Claude Code, Codex, Gemini, Antigravity, Cursor.
- Injection: at session start each agent gets `amem context` for its folder (nearest git root): recent observations of all agents, latest summaries, open work-state. Claude Code also gets per-file history when it reads a file.
- Troubleshoot: `amem doctor`, `~/.absolute-memory/logs/amem.log`, `amem context` in the folder, dashboard `amem dashboard --open`. Codex needs its hooks trusted once in `/hooks`.
