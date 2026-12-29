---
name: token-shield
description: >-
  Reduce LLM input/output tokens and carry forward a persistent Repo + Global Knowledge Base across
  Claude Code, Gemini CLI / Antigravity, GitHub Copilot, and AWS Kiro — powered by your choice of
  Python, Java 21, Go, or Rust zero-dependency MCP runtime. Use when starting a session, saving or
  recalling cross-session knowledge, compacting Maven/Gradle/Cargo/Go/pytest logs, mapping a repo,
  reading cached line slices, or offloading boilerplate/JSON tasks to Ollama, OpenAI-compat,
  Anthropic Haiku 5.5, or Gemini Helium.
---

# token-shield Skill (Python · Java 21 · Go · Rust × 4 AI Hosts)

## Core Workflow
1. **Start lean:** Call `kb_brief(scope="both")` FIRST so verified repo (`.token-shield/kb.json`) and global (`~/.token-shield/global_kb.json`) knowledge carries forward. Trust `[FRESH]`; re-read only `[STALE]` files.
2. **Persist once:** Call `kb_save(key, summary, scope="repo|global", source_files=[...], tokens_burnt=...)` whenever you uncover a non-obvious architecture note, command, or trap.
3. **Web / non-MCP models:** Call `kb_export(scope="both")` for a compact copy-pasteable Markdown Knowledge Card.
4. **Ignore noise:** Keep `.claudeignore`, `.geminiignore`, `.copilotignore`, and `.kiroignore` blocking binaries, renders, media, `target/`, `build/`, `node_modules/`, and `.env*`.
5. **Index before reading:** Call `repo_map(root)` (extracts Python AST, Java/Spring annotations & endpoints, Kotlin `fun`, Go funcs/types, Rust fn/struct/enum/trait/impl, JS/TS symbols).
6. **Slice & cache:** Call `read_slice(path, start_line, end_line)` — identical re-reads return `UNCHANGED (cached sha256=...)`.
7. **Compact logs:** Wrap noisy builds/tests (`mvn`, `gradle`, `cargo`, `go test`, `pytest`, `npm`, `ffmpeg`) with `run_compact`.
8. **Offload grunt work:** Call `local_worker(task, file_path)` — auto routes `ollama` (0 cloud tokens) → `openai_compat` → `anthropic` (`claude-haiku-5-5`) → `gemini` (`gemini-helium`).
9. **Check savings:** Call `get_stats()` anytime across all hosts & runtimes.

## Interchangeable Runtimes (Same 10 Tools & Shared Data)
- **Python 3.10+:** `python3 -m token_shield.mcp_server`
- **Java 21+:** `java -jar runtimes/java/build/token-shield.jar mcp`
- **Go 1.22+:** `runtimes/go/bin/token-shield mcp`
- **Rust 1.78+:** `runtimes/rust/bin/token-shield mcp`

Switch anytime via `token-shield init [dir] --hosts all --runtime <python|java|go|rust>` or `token-shield install-global --hosts all --runtime <python|java|go|rust>`.
