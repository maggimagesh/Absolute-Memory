---
name: handoff
description: Hand the current work to the next session or another agent (Claude Code, Codex, Gemini, Cursor) through Absolute-Memory. Use when the user says "handoff", "save where we are", "continue this in codex", or before ending a long session.
---

Write one durable note the next agent will see at session start in this folder:

`save_memory({title: "Handoff: <topic>", type: "decision", text: ...})` (shell: `amem save "<text>" --title "Handoff: <topic>" --type decision`)

The text must stand alone:
- Goal and current status (done / in progress / blocked)
- Exact files, commands, branches, and ids (#123) that matter
- What was tried and ruled out, and why
- The very next step, concretely

Also mirror open tasks with `work_state_write({list: "<topic>", fields: {task, status}})`, so they show in every agent's digest.
