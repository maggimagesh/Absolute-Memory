# Absolute-Memory

A local memory for AI coding agents that run in the terminal: Claude Code, Codex, Gemini CLI, Antigravity and Cursor.
Every agent writes what it did into one SQLite file on your machine. Every new session in a folder then starts with a short
summary of that earlier work.

## Why I built it

AI agents in the CLI forget everything when a session ends, so every new chat starts from zero. I kept explaining the same
things again: what I fixed yesterday, which approach I already tried and dropped, what a test host needs, why a check was
written a certain way. And when I switched from Claude Code to Codex in the same folder, the second agent knew nothing about
what the first one did.

I wanted the agent to have a "brain" that lasts between sessions and is shared between tools. Absolute-Memory is that brain.
It records the work while I use the agent normally and gives it back at the start of the next session. I don't have to write
notes by hand.

## How it works

```
 Claude Code ─┐   SessionStart      → inject a digest of earlier work in this folder
 Codex ───────┤   UserPromptSubmit  → record the prompt
 Gemini CLI ──┼─► PostToolUse       → file edits and state-changing shell commands become observations ─► ~/.absolute-memory/memory.db
 Antigravity ─┤   Stop              → one summary per turn (request, investigated, completed, next steps)     (SQLite + FTS5)
 Cursor ──────┘   PostToolUse(Read) → "earlier work on this file: #12 #40"
```

1. **Capture.** The installer adds hooks to each agent. While you work, the hooks save your prompts, the files the agent
   edits, the shell commands that change something, and a summary at the end of each turn. Read-only commands such as
   `ls`, `cat` and `git status` are logged as activity but do not become memories.
2. **Store.** Everything goes into one SQLite file, `~/.absolute-memory/memory.db`, with a full-text index. A "folder" is
   the nearest git root (or the working directory), so all agents opened in the same repo share the same memory.
3. **Recall.** When a new session starts, the agent gets a digest for that folder: recent observations, the latest session
   summaries and any open to-do lists. The digest is capped at 9,000 characters (about 2,000 tokens). If the agent needs
   more, it searches memory through MCP tools or the `amem` CLI and fetches only the entries it needs.

By default, capture is plain Python and does not call an LLM. If you want better-written notes, you can turn on an
optional LLM writer (see [Settings](#settings)).

## Features

- **Local only.** One SQLite file. No server, no account, no cloud. The dashboard listens only on `127.0.0.1`.
- **No dependencies.** One Python file that uses only the standard library (Python 3.8+ with SQLite FTS5).
- **Shared across agents.** Claude Code, Codex, Gemini CLI, Antigravity and Cursor all read and write the same memory.
  Every entry records which agent made it.
- **Session-start digest.** Each new session in a folder starts with what was already done there.
- **Heads-up line.** At session start the terminal shows a short status: how many memories the folder has, which agents
  made them, and the last task.
- **Low-token search in 3 steps.** `search` returns a short index, `timeline` shows what happened around one entry, and
  `get_observations` loads full detail only for the IDs you pick.
- **Search by keyword and by meaning.** Keyword search uses SQLite FTS5. Search by meaning is optional: a small MiniLM
  model on your CPU that you set up yourself, or Ollama. The plugin never downloads or installs anything for it
  (see [Search by meaning](#search-by-meaning-optional)).
- **Notes and to-do lists.** `save_memory` keeps a lesson or decision. `work_state_write` keeps a to-do list that the next
  session picks up, in any agent.
- **Per-file history.** When Claude Code reads a file, it is told which earlier memories touched that file.
- **Dashboard.** `amem dashboard --open` shows every folder, its memories by agent, and the exact text injected at session
  start. You can search, add notes and delete entries there.
- **Secret redaction.** API keys, GitHub/Slack/AWS/Google tokens, private keys and `password=` / `token=` values are removed
  before anything is stored. Text inside `<private>…</private>` in a prompt is never stored.
- **Extra skills.** `mem-search`, `handoff` (pass work to another agent or session), `standup`, `weekly-digests`,
  `timeline-report`, `knowledge-agent` (build a topic corpus from memory) and `smart-explore` (read code by symbol
  instead of whole files).

## Requirements

- `python3` 3.8 or newer, with SQLite FTS5 (most Python builds have it; the installer checks).
- Nothing else. No packages are installed. Search by meaning is optional and needs extra setup that you do yourself.

## Install as a plugin (Claude Code)

This repo is a Claude Code plugin marketplace called `magesh-plugins`. You don't have to clone it. Inside Claude Code:

```
/plugin marketplace add maggimagesh/Absolute-Memory
/plugin install absolute-memory@magesh-plugins
```

Or from a shell: `claude plugin marketplace add maggimagesh/Absolute-Memory`, then
`claude plugin install absolute-memory@magesh-plugins`. To update later: `claude plugin marketplace update magesh-plugins`.

The plugin gives you the hooks, the MCP server and the skills. If you also want the `amem` CLI and the dashboard, or the
other agents, use the installer below.

### Upgrading from 1.x

Version 2.0.0 renames the marketplace, so updating in place does not work:

1. Run `/plugin marketplace remove absolute-memory`, then add and install again as above. If you use `./install.sh`,
   it does this for you. Codex keeps the old name and needs no change.
2. Search by meaning no longer installs or downloads anything. If you used the local model, set `embedding_python`
   (and `embedding_model_dir` if you moved the model) as in [Search by meaning](#search-by-meaning-optional). Your
   saved vectors and the downloaded model are kept. Until you set it, search uses keywords (or Ollama, if running).
3. The `AMEM_MINILM_DIR` environment variable is gone. Use the `embedding_model_dir` setting.

Your memory database is not changed.

There is also a smaller plugin in the same marketplace, `absolute-memory-lite`. See [Skills-only version](#skills-only-version).

## Install with the installer (all agents)

```sh
git clone https://github.com/maggimagesh/Absolute-Memory.git ~/Absolute-Memory
cd ~/Absolute-Memory
./install.sh                                    # every agent it finds on this machine
./install.sh --agents claude-code,codex         # or only some: claude-code,codex,gemini,antigravity,cursor
amem doctor                                     # check that everything is connected
```

The `amem` command is installed in `~/.local/bin`, so make sure that folder is on your `PATH`.

What the installer changes:

| Agent | What gets installed |
| --- | --- |
| Claude Code | Plugin `absolute-memory@magesh-plugins` (hooks, MCP server, skills) and a short memory block in `~/.claude/CLAUDE.md` |
| Codex | Hooks in `~/.codex/hooks.json`, the `absolute-memory` MCP server, and a memory block in `~/.codex/AGENTS.md` |
| Gemini CLI | Hooks and `mcpServers` in `~/.gemini/settings.json`, and a memory block in `~/.gemini/GEMINI.md` |
| Antigravity (`agy`) | Plugin via `agy plugin install`, plus MCP config in `~/.gemini/antigravity/` and `~/.gemini/config/` |
| Cursor | `~/.cursor/hooks.json` and `~/.cursor/mcp.json`. The digest is written to `<folder>/.cursor/rules/absolute-memory-context.mdc` |
| All | The `amem` CLI in `~/.local/bin` and the data folder `~/.absolute-memory/` |

Every config file is backed up to `~/.absolute-memory/backups/` before it is changed.

### Install as a plugin (Codex)

```sh
codex plugin marketplace add maggimagesh/Absolute-Memory
codex plugin add absolute-memory@absolute-memory
```

> The first time, Codex asks you to trust the new hooks. Approve the `absolute-memory` hooks once. Until you do, Codex
> can still use memory through the MCP tools. To update: `codex plugin marketplace upgrade`.

### Uninstall

```sh
./uninstall.sh            # removes hooks, MCP entries and the CLI, keeps your memory
./uninstall.sh --purge    # also deletes ~/.absolute-memory
```

## How to use it

Mostly you don't have to do anything. Work with your agent as usual, and the next session starts with the digest. A few
things I do:

- Ask directly: *"what did we do in this folder last time?"*, *"did we already fix the login timeout?"*,
  *"continue where we left off"*. The agent checks memory before re-reading the code.
- Ask it to remember a rule: *"save to memory: never run the load test with more than 5 requests"*. It calls `save_memory`.
- Before switching tools, say *"handoff"*. The next agent, for example Codex, starts with the current state and next steps.

### CLI

```sh
amem summary                 # what memory this folder holds, by date, type and agent
amem context                 # the exact digest a new session gets for this folder
amem search "token refresh"  # this folder; --all for every folder; --agent codex; --type bugfix
amem get 812 S45 P67         # details: observation 812, session summary 45, prompt 67
amem timeline 812            # what happened before and after 812
amem save "Never run migrations on prod from a laptop" --title "prod rule"
amem work release --set '{"task":"tag v2","status":"doing"}'
amem projects                # every folder with memory, with counts per agent
amem dashboard --open        # http://127.0.0.1:37800
amem export --project my-app > my-app.json
amem doctor
```

### MCP tools (in every installed agent)

`search`, `timeline`, `get_observations`, `save_memory`, `work_state_write`, `work_state_read`, `recent_context` and
`list_projects`. There are also code tools (`smart_search`, `smart_outline`, `smart_unfold`) and corpus tools
(`build_corpus`, `query_corpus` and others).

### What a session sees at start

```
# Absolute-Memory — [my-app] shared memory (2026-11-02 1:40pm)
## Recent observations (ID TIME TYPE [AGENT] TITLE)
### Nov 2, 2026
812 10:02am ✓ [claude-code] Edited src/auth/session.ts
815 10:05am ✓ [claude-code] Ran `npm test -- auth`
901 2:14pm ◆ [codex] Edited src/auth/refresh.ts
## Latest work (session summaries, newest first)
### 2026-11-02 14:20 [codex] add token refresh
- Completed: Added refresh flow; tests pass.
```

## Test: with and without memory

I ran the same tasks in Claude Code (`claude -p`, model Sonnet) on a small Python repo.

**Setup.**

- One earlier session fixed two bugs: a money-rounding bug in `shop/pricing.py`, and a `>` vs `>=` free-shipping bug in
  `shop/shipping.py`. Absolute-Memory recorded that session.
- Each task then ran 3 times **with** memory and 3 times **without** it (hooks off, empty memory).
- Every run started from the same copy of the repo.
- Token numbers come from Claude Code's JSON output. "Input" includes cached input.

**Task 1: "What did we fix in the previous session in this repo, and why?"**

| | Turns | Input tokens | Output tokens | Cost (USD) | Time |
| --- | --- | --- | --- | --- | --- |
| With memory (avg of 3) | 2 | 27,825 | 363 | 0.0094 | 5.3 s |
| Without memory (avg of 3) | 3.3 | 41,768 | 559 | 0.0129 | 7.7 s |
| Difference | −1.3 | **−33%** | −35% | **−27%** | −31% |

- **With memory:** all 3 runs gave the real reasons from the earlier session without opening any file. The reasons were that
  2.675 became 2.67 because of float rounding, and that an order of exactly 50.0 was charged shipping.
- **Without memory:** all 3 runs had to read `git log` and `git diff`, and said the "why" was their own guess from the diff.

**Task 2: "Apply the same rounding approach from last session to `tax()` in `shop/shipping.py`."**

| | Turns | Input tokens | Output tokens | Cost (USD) | Time |
| --- | --- | --- | --- | --- | --- |
| With memory (avg of 3) | 9 | 103,070 | 1,239 | 0.0388 | 18.5 s |
| Without memory (avg of 3) | 11 | 116,528 | 1,331 | 0.0276 | 15.7 s |

- All 6 runs made the correct change, and all tests passed.
- With memory, input tokens were 12% lower and there were fewer turns.
- The average cost was higher with memory only because one run (0.0634) missed the prompt cache. The other two memory runs
  (0.0276 and 0.0255) cost about the same as the runs without memory (0.0241 to 0.0325).

**What I take from this:**

- The digest adds a small fixed amount at session start (under 500 tokens in this test, never more than about 2,000).
- When the answer is *history* (what was done, why, what was decided), memory saves tokens and time, and the agent gives
  the real reason instead of a guess.
- When everything the agent needs is already in the code, memory saves little and the cost is about the same.
- So in normal use it does not cost more tokens than working without memory. The savings come from not re-explaining and
  not re-investigating.
- If you turn on the optional LLM writer (`llm_command`), each turn costs one extra small model call. It was **off** in
  these tests.

This is a small test (3 runs per case, one model, one repo), not a full benchmark. Your numbers will vary with project
size and how much history the folder has.

## Settings

File: `~/.absolute-memory/settings.json`. Set `AMEM_HOME` to use a different data folder.

| Key | Default | Meaning |
| --- | --- | --- |
| `context_observations` | 30 | observations in the session-start digest |
| `context_summaries` | 2 | session summaries in the digest |
| `context_max_chars` | 9000 | hard cap on the digest size |
| `show_headsup` | true | short status line in the terminal at session start |
| `llm_command` | `""` | optional memory writer: `claude-haiku`, `claude-sonnet`, `codex`, or any command that reads the prompt on stdin (for example `ollama run qwen2.5:7b`). Empty means plain capture with no LLM |
| `mode` | `code` | note style for the LLM writer: `code` or `general` |
| `compress_every_tools` | 0 | also write LLM notes mid-turn every N tool calls (0 = only at turn end) |
| `embedding` | `auto` | search by meaning: `auto`, `local` (MiniLM on CPU), `ollama`, or `off`. `auto` uses `local` when it is set up, otherwise Ollama if it answers |
| `embedding_python` | `""` | for `local`: path to a Python that already has `onnxruntime`, `tokenizers` and `numpy` |
| `embedding_model_dir` | `""` | for `local`: folder with `model.onnx` and `tokenizer.json` (empty = `~/.cache/chroma/onnx_models/all-MiniLM-L6-v2/onnx`) |
| `embedding_model`, `ollama_url` | `nomic-embed-text`, `http://127.0.0.1:11434` | for `ollama` |
| `dashboard_port` | 37800 | dashboard port |
| `exclude_projects` | [] | folder names that are never recorded |

## Search by meaning (optional)

Off unless you set it up. The plugin does not download or install anything for it.

**Local MiniLM (CPU, nothing leaves your machine):**

1. Make a Python environment and install `onnxruntime`, `tokenizers` and `numpy` yourself, following their official
   instructions: [ONNX Runtime](https://onnxruntime.ai/docs/install/), [tokenizers](https://pypi.org/project/tokenizers/),
   [NumPy](https://numpy.org/install/).
2. Download `onnx/model.onnx` and `tokenizer.json` from
   [sentence-transformers/all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) into one folder.
3. In `~/.absolute-memory/settings.json` set `"embedding_python"` to that environment's `python` and
   `"embedding_model_dir"` to the folder.

**Ollama:** run [Ollama](https://ollama.com/download), pull an embedding model (default `nomic-embed-text`), and set
`"embedding": "ollama"`.

Then `amem embed` indexes existing memories; new ones are indexed at each session start.

## What it runs, reads, writes and sends

**Runs**
- Claude Code hooks (`SessionStart`, `UserPromptSubmit`, `PostToolUse`, `PostToolUseFailure`, `Stop`, `SubagentStop`,
  `SessionEnd`): each runs `python3 ${CLAUDE_PLUGIN_ROOT}/amem.py hook claude-code <event>`.
- MCP server: `python3 ${CLAUDE_PLUGIN_ROOT}/amem.py mcp`, over stdio. It opens no network port.
- In the background, only if you turned the feature on: `amem.py embed` (search by meaning) and `amem.py compress`
  (LLM writer).
- Only if you set `llm_command`: that command (`claude -p`, `codex exec`, or your own, such as `ollama run …`).
- Only if you set `embedding_python`: that Python running `embedder.py`.
- `amem dashboard`, only when you start it: a web page on `127.0.0.1` only.
- `./install.sh` / `amem install`, only when you run it: `claude plugin …`, `codex mcp …` and `agy plugin …` commands.

**Reads**
- What the agent sends to the hooks: your prompt, tool names, inputs and outputs, and at the end of a turn the agent's
  last message (from the hook data or the session transcript file).
- Files the agent reads, only to check that they exist and to match them with earlier memory. Their content is not stored.
- `~/.absolute-memory/settings.json`.
- With the code tools (`smart_search`, `smart_outline`, `smart_unfold`): source files in the folder you ask about.
- These environment variables: `AMEM_HOME`, `AMEM_DISABLE`, `AMEM_AGENT`, `AMEM_CWD`, `CLAUDE_PROJECT_DIR`,
  `CLAUDE_CONFIG_DIR`, `CODEX_THREAD_ID`. It reads no API keys or tokens.

**Writes**
- `~/.absolute-memory/memory.db` (your prompts, tool activity, summaries and notes, with secrets redacted by pattern),
  plus `logs/`, `corpora/` and `settings.json` in the same folder.
- Cursor only: `<folder>/.cursor/rules/absolute-memory-context.mdc`.
- Installer only: the agent config files listed above (backed up to `~/.absolute-memory/backups/` first), `~/.local/bin/amem`
  and the link `~/.absolute-memory/app`.

**Sends over the network**
- Nothing by default.
- `llm_command` set to `claude-haiku`, `claude-sonnet` or `codex`: the turn's prompt, tool activity and final message go
  to that model provider, through that CLI and your login with it. A local command such as `ollama run …` stays local.
- `embedding` with Ollama: memory text goes to `ollama_url` (default `http://127.0.0.1:11434`, your own machine). If you
  point it at another host, the text goes there.

## Privacy

- Wrap text in `<private>…</private>` to keep it out of memory.
- Common secret formats are redacted before storage. This works by pattern, so it will not catch every possible secret.
- Add folders to `exclude_projects` to never record them.
- `memory.db` holds your prompts and work history. Treat it like any other private file, and don't commit it.

## Skills-only version

`absolute-memory-lite` (folder `skills-only/`) has three skills and nothing else: no hooks, no MCP server, no scripts.

```
/plugin install absolute-memory-lite@magesh-plugins
```

- `mem-search`: search memory and read entries (read-only).
- `mem-save`: save a note or handoff, after showing it to you. Creates `~/.absolute-memory/memory.db` if it is missing.
- `mem-report`: standup, weekly digest or project history (read-only).

Claude does the work by running short `python3` commands (standard library `sqlite3`) that are written in the skills, so
Claude Code asks your permission the same way as for any other command. It uses the same database as the full plugin.

What it does **not** do, compared with the full plugin: it records nothing on its own (no prompts, edits, commands or
turn summaries), injects nothing at session start, gives no per-file history, has no MCP tools (so no code tools,
corpora, to-do lists or search by meaning), no secret redaction, no LLM writer, no dashboard or CLI, and no other agents.
Use it if you only want notes you save on purpose, or to read memory that the full version records in another agent.
Don't install both in Claude Code: the full plugin already covers everything the lite one does.

## Troubleshooting

- `amem doctor` checks the database, the CLI and every agent's hooks.
- `amem context` in a folder shows exactly what a new session there will get.
- Logs are in `~/.absolute-memory/logs/amem.log`.

## Development

```sh
python3 -m unittest discover -s tests -v
```

## License

MIT
