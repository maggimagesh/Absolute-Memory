---
name: timeline-report
description: Write a narrative report of how a project evolved, from Absolute-Memory (all agents). Use when the user asks for a project history, "what happened in this repo", a journey/retrospective report, or a timeline of work.
---

1. `amem projects` (or MCP `list_projects`) to confirm the folder name.
2. Pull the record oldest → newest: `amem search "" --project <p> --kind sum --limit 500` for session summaries, and
   `amem search "" --project <p> --kind obs --limit 500` for observations. Narrow by `--type decision|bugfix|feature` when large.
3. `amem get` only the ids that mark turning points (decisions, big bugfixes, features).
4. Write the report as a Markdown file in the project: phases with dates, what changed and why, key decisions and
   bugs, which agent did what, open threads (latest summaries' next steps, open work-state lists).
Cite ids (#123, S45) so every claim is traceable.
