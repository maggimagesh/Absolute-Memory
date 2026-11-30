---
name: smart-explore
description: Token-cheap code exploration with structural tools instead of reading whole files. Use when exploring an unfamiliar codebase, finding where a function/class lives, or reading one symbol of a big file.
---

1. `smart_search({query, path?, file_pattern?})` — symbols matching a name/content, with line ranges and token cost.
2. `smart_outline({file_path})` — every symbol in a file, bodies folded.
3. `smart_unfold({file_path, symbol_name})` — the full source of just that symbol (`Class.method` works).
Shell equivalents: `amem code <query> --path .`, `amem outline <file>`, `amem unfold <file> <symbol>`.
Check memory first (`search`) — another agent may already have explained this code.
