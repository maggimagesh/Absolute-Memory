---
name: weekly-digests
description: Weekly digest of work across every folder and agent from Absolute-Memory. Use when asked for a weekly summary, "what happened this week", or a progress report over a date range.
---

1. `amem projects` → folders active in the window.
2. Per active folder: `amem search "" --project <p> --kind sum --limit 200` (keep the window), plus `--type decision` and `--type bugfix` observations.
3. Write one Markdown digest: per folder → shipped, fixed, decided, open (next steps + open work-state), with agent attribution and ids.
Save it as a file and tell the user its path. Never invent work not in memory.
