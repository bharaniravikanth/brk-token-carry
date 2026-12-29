---
name: brk-token-carry
description: >-
  Cuts wasted LLM tokens and carries forward saved repo/global notes across Claude Code, Gemini CLI /
  Antigravity, GitHub Copilot, and AWS Kiro. Runs on Python, Java 21, Go, Rust, Node.js, or Ruby with
  zero external dependencies. Use when starting a session, saving/searching project notes, compacting
  build/test logs, mapping a repo before reading files, reading cached line slices, or handing small
  tasks to Ollama, OpenAI-compatible servers, Anthropic Haiku 5.5, or Gemini Helium.
---

# brk-token-carry

Keep context small and don't re-learn the same codebase twice.

## How to use it in a session
1. Call `kb_brief(scope="both")` first. If it returns `CONFIRM_REQUIRED`, ask the user whether to continue with saved SQLite knowledge (`kb.db` + `global_kb.db`). Call `kb_confirm(keep=true)` to load it, or `kb_confirm(keep=false, scope="repo")` to wipe the repo DB (`scope="both"` wipes global notes too). Once loaded, trust `[FRESH]` lines; only open files listed under `[STALE]`.
2. **Auto-persist without asking:** When you work out a non-obvious command, endpoint, or gotcha, save a short note immediately via `kb_save(key, summary, scope="repo|global", source_files=[...], tokens_burnt=...)` — never ask permission before saving to SQLite. Use `global` for conventions that apply across repos. Every tool query and result is also automatically logged to the SQLite `query_log` table (secrets redacted, truncated to 2,000/4,000 chars) whenever `BRK_TOKEN_CARRY_AUTO_PERSIST` is enabled (default `1`; set `0` to disable). Run `brk-token-carry kb log` to inspect recent rows. Answering `kb_confirm(keep=false)` wipes both `entries` and `query_log` and runs `VACUUM`.
3. For web chats with no MCP support, run `kb_export(scope="both")` and paste the short Markdown card.
4. Keep `.claudeignore`, `.geminiignore`, `.copilotignore`, and `.kiroignore` blocking binaries, media, `target/`, `build/`, `node_modules/`, and `.env*`.
5. Run `repo_map(root)` before opening unfamiliar folders. It extracts symbols and line numbers for Python, Java/Spring annotations, Kotlin, Go, Rust, JS/TS, and C/C++.
6. Read targeted ranges with `read_slice(path, start_line, end_line)`. Repeated unchanged slices come back as `UNCHANGED (cached sha256=...)`.
7. Wrap noisy commands (`mvn`, `gradle`, `cargo`, `go test`, `pytest`, `npm`, `ffmpeg`) with `run_compact`. Raw logs are archived locally under `~/.brk-token-carry/logs/`.
8. Hand off summaries, JSON extraction, and commit messages to `local_worker(task, file_path)` — tries local `ollama` first, then `openai_compat`, `anthropic`, and `gemini`.
9. Run `session_metrics(budget=200000, session_id="all")` in chat — or run `brk-token-carry ui` (or `brk-token-carry ui --export board.html`) — to open the Comfy-style node board showing **Tokens Available**, **Tokens Burnt**, and **Tokens Saved** per session.
10. Run `get_stats()` anytime for cumulative tool and host totals.

## Runtimes (all share the same 11 core tools & SQLite schema v4 DBs)
- **Python 3.10+:** `python3 -m brk_token_carry.mcp_server` *(12 tools + `brk-token-carry ui`)*
- **Java 21+:** `java -jar runtimes/java/build/brk-token-carry.jar mcp` *(11 tools)*
- **Go 1.22+:** `runtimes/go/bin/brk-token-carry mcp` *(11 tools)*
- **Rust 1.78+:** `runtimes/rust/bin/brk-token-carry mcp` *(11 tools)*
- **Node.js 18+:** `node runtimes/node/brk-token-carry.mjs mcp` *(12 tools incl. `session_metrics`)*
- **Ruby 2.6+:** `ruby runtimes/ruby/brk_token_carry.rb mcp` *(12 tools incl. `session_metrics`)*

`repo_map` indexes 24+ extensions across Python, JS/TS/Vue/Svelte, Java/Spring, Kotlin, Scala, Go, Rust, C#, Ruby, PHP, Swift, Dart, Elixir, Lua, Shell, SQL, Terraform, and C/C++.

Switch runtimes anytime: `brk-token-carry install-global --hosts all --runtime <python|java|go|rust|node|ruby>`.
