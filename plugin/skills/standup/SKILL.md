---
name: standup
description: Daily standup from Absolute-Memory across all folders and agents. Use when the user asks "what did I do yesterday/today", for a standup, a daily or weekly summary, or "what did codex work on".
---

1. `amem search "" --all --kind sum --limit 200` and keep the window asked for (default: since the previous working day).
2. Group by folder (project), then agent. For each group: done (completed), learned, next steps.
3. Add open work-state lists (`amem work` in each active folder, or MCP `work_state_read`).
4. Output three short sections, **Yesterday**, **Today**, **Blockers**, citing ids (S45, #123).
Do not invent work that is not in memory; say when a day has no records.
