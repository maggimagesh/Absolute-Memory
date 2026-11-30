---
name: knowledge-agent
description: Build and query a focused knowledge corpus from Absolute-Memory (e.g. "everything about auth bugs in project X"). Use when the user wants a topic expert, "build a corpus", or to answer many questions about one area from memory.
---

1. `build_corpus({name, project?, types?, concepts?, files?, query?, dateStart?, dateEnd?, limit?, description?})`
2. `prime_corpus({name})` — loads a compact digest of every observation in the corpus into this session.
3. `query_corpus({name, question})` — returns the corpus records most relevant to the question; answer from them and cite ids.
`rebuild_corpus` picks up new observations with the saved filters; `reprime_corpus` = rebuild + prime; `list_corpora` lists them.
Shell: `amem corpus build|list|rebuild|prime|query <name> [--project p --types bugfix --question "..."]`.
No external LLM is involved: you are the reasoning step.
