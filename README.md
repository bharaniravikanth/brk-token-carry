# token-shield

I got tired of watching Claude Code, Gemini, Copilot, and Kiro re-read the same files, dump 500-line Maven/test logs into chat, and forget everything I just spent tokens teaching them the moment I opened a new session.

So I wrote a small local MCP server and CLI to sit in between. No pip packages, no Maven dependencies, no npm installs, no Go modules, no Rust crates, no Ruby gems. You can run it on **Python, Java 21, Go, Rust, Node.js, or Ruby**, and all six read and write the exact same local files.

<p align="center">
  <img src="assets/token-shield-architecture.svg" alt="token-shield Architecture Diagram" width="100%" />
</p>

## What already exists (and why I still built this)

Plenty of tools tackle one slice of token waste:

- **RTK** filters noisy terminal output in Rust.
- **context-mode** sandboxes big tool outputs into SQLite.
- **token-savior / ripwire** navigate code with AST/Tree-sitter instead of full-file reads.
- **mcp-compressor** shrinks verbose MCP tool schemas.
- **khalilmaaouni/token-shield** *(same name, unrelated repo)* audits Claude Code transcripts to show where spend went.

I wanted one small thing that combined the parts I actually use every day — and did it without forcing a Python runtime onto a Java shop, or forcing a JVM onto someone who just wants a tiny binary.

What makes this repo different:
1. **Four zero-dependency runtimes, one shared state format.** Save a note from the Rust binary in Copilot; read it as `[FRESH]` from the Java 21 JAR in Kiro; get `[STALE: OrderController.java]` from Python in Antigravity after editing that file. Same 10 tools, same JSON files.
2. **File-hash invalidation on saved knowledge.** Instead of trusting stale notes or re-reading an entire repo every morning, each saved entry stores 12-char SHA-256 hashes of its source files. When a file changes, only that note gets flagged.
3. **Both repo and global memory.** Project architecture stays in `.token-shield/kb.json`. Personal/team rules (like logging format or commit style) live in `~/.token-shield/global_kb.json` and follow you across every repo and editor.
4. **Works with web chats too.** `kb_export` prints a short Markdown card you can paste into any chat window that does not support MCP.

## Numbers from my own machine

<p align="center">
  <img src="assets/token-reduction-comparison.svg" alt="Measured Token Reduction Comparison" width="100%" />
</p>

A quick reality check on "95% savings": no middleware can shrink a short question or a final code patch by 95%. Where you actually hit 90–97% is on repo exploration, repeated file reads, build/test logs, and delegating grunt work (summarizing logs, writing commit messages, pulling JSON out of text) to a local Ollama model so zero cloud tokens are spent on it.

Token counts in `telemetry.jsonl` use a rough `~4 chars/token` estimate. Always trust your provider's billing usage if you need exact numbers.

## Pick your runtime

| Runtime | Where the code lives | Artifact | Warm startup (M3 Pro) | Dependencies |
| --- | --- | --- | --- | --- |
| **Python 3.10+** | `src/token_shield/` | `pip install -e .` | ~61 ms | stdlib only |
| **Java 21+** | `runtimes/java/` | `token-shield.jar` (42 KB) | ~28 ms | `javac` + `jar` (no Maven needed) |
| **Go 1.22+** | `runtimes/go/` | `bin/token-shield` (9.6 MB) | ~4.8 ms | zero `require` lines |
| **Rust 1.78+** | `runtimes/rust/` | `bin/token-shield` (868 KB) | ~2.5 ms | zero crates |
| **Node.js 18+** | `runtimes/node/` | `token-shield.mjs` | single file | zero npm packages |
| **Ruby 2.6+** | `runtimes/ruby/` | `token_shield.rb` | single file | zero gems |

> Small caveat for Rust: Rust's `std` doesn't include TLS. Local Ollama and local OpenAI-compatible servers talk straight over `TcpStream`. If you point Rust's `local_worker` at an `https://` API (Anthropic, Gemini, OpenRouter), it shells out to the OS `curl` binary. Python, Java, and Go handle HTTPS in-process.

Full install and build steps for macOS, Linux, and Windows are in **[RUNTIMES.md](RUNTIMES.md)**.

## Quick start

```bash
git clone https://github.com/bharaniravikanth/token-shield.git
cd token-shield

# Install the Python CLI (also provides `init` and `install-global`) and run tests
pip install -e .
python3 -m unittest discover -s tests -v

# Build whichever extra runtime you prefer (no internet downloads needed)
./runtimes/java/build.sh
./runtimes/go/build.sh
./runtimes/rust/build.sh

# Preview wiring all 4 hosts globally (writes nothing yet)
token-shield install-global --hosts all --runtime rust --dry-run

# Apply it (existing JSON/Markdown files get *.token-shield.bak backups first)
token-shield install-global --hosts all --runtime rust   # or python | java | go
```

If you'd rather keep configs inside a single repo:

```bash
token-shield init /path/to/your-project --hosts all --runtime java
```

## Supported hosts

| Host | Global files | Per-repo files |
| --- | --- | --- |
| **Claude Code** | `~/.claude.json`, `~/.claude/CLAUDE.md` | `.mcp.json`, `CLAUDE.md`, `.claudeignore`, `.claude/settings.hooks.example.json` |
| **Gemini CLI / Antigravity** | `~/.gemini/settings.json`, `~/.gemini/GEMINI.md`, `~/.gemini/config/mcp_config.json`, `~/.gemini/config/skills/token-shield/SKILL.md` | `GEMINI.md`, `.geminiignore`, `.agents/rules/token-saver.md`, `.agents/skills/token-shield/SKILL.md` |
| **GitHub Copilot (VS Code)** | `Code/User/mcp.json` *(OS path)* | `.github/copilot-instructions.md`, `.github/instructions/*.instructions.md`, `.copilotignore`, `.vscode/mcp.json` |
| **AWS Kiro** | `~/.kiro/settings/mcp.json`, `~/.kiro/steering/token-shield.md`, `~/.kiro/settings/kiroignore`, `~/.kiro/hooks/token-shield.json` | `.kiro/steering/{core,java,ts,handoff}.md`, `.kiroignore`, `.kiro/settings/mcp.json`, `.kiro/hooks/token-shield.json` |

## Model routing (`local_worker`)

When you pass `--backend auto`, it tries backends in this order:

1. **`ollama`** (`http://127.0.0.1:11434`, default `qwen2.5:7b`) — runs locally, zero cloud tokens.
2. **`openai_compat`** (`TOKEN_SHIELD_OPENAI_URL` + `TOKEN_SHIELD_OPENAI_MODEL`) — works with LM Studio, llama.cpp, vLLM, OpenRouter, Groq, DeepSeek, OpenAI, or Azure AI Foundry.
3. **`anthropic`** (`ANTHROPIC_API_KEY`, default `claude-haiku-5-5`).
4. **`gemini`** (`GEMINI_API_KEY`, default `gemini-helium`).

*Note for GitHub Copilot users:* GitHub retired the `models.github.ai` inference endpoint on July 30, 2026. Copilot uses this repo as an MCP server, and `local_worker` points at Ollama, Azure AI Foundry (`openai_compat`), Anthropic, or Gemini.

## The 10 tools

| CLI | MCP tool | What it does |
| --- | --- | --- |
| `token-shield kb brief [--scope both]` | `kb_brief` | Loads a short card of repo + global notes with `[FRESH]` / `[STALE]` tags |
| `token-shield kb save <key> "<note>"` | `kb_save` | Saves a note with optional `--files` SHA-256 hashes and `--scope repo\|global` |
| `token-shield kb recall [query]` | `kb_recall` | Searches saved notes by text, topic, or kind |
| `token-shield kb export [--scope both]` | `kb_export` | Prints a Markdown card you can paste into any non-MCP chat |
| `token-shield kb delete <key>` | `kb_delete` | Removes an old note |
| `token-shield run -- <cmd>` | `run_compact` | Saves full stdout/stderr to disk; returns exit code, errors, and tail |
| `token-shield map [dir]` | `repo_map` | Lists files, line counts, and top symbols across 24+ extensions (Python, JS/TS/Vue/Svelte, Java/Spring, Kotlin, Scala, Go, Rust, C#, Ruby, PHP, Swift, Dart, Elixir, Lua, Shell, SQL, Terraform, C/C++) |
| `token-shield slice <file> [start] [end]` | `read_slice` | Reads a line range; returns `UNCHANGED` if that exact slice is already cached |
| `token-shield local "<task>" --file <p>` | `local_worker` | Hands log summaries, commit drafts, or JSON extraction to a cheaper/local model |
| `token-shield ui [--port 8765] [--export board.html]` | `session_metrics` | Comfy-style local node board (or chat readout) for **Tokens Available**, **Burnt**, and **Saved** per session |
| `token-shield stats [--json]` | `get_stats` | Prints rough token savings grouped by tool and host |

Extra Python-only helpers: `token-shield init`, `token-shield install-global`, `token-shield kb bootstrap`, and `token-shield handoff`.

## Privacy & license

- Telemetry, cached hashes, raw logs, and `global_kb.json` stay on your machine inside `~/.token-shield/`.
- `.env*` files are gitignored. No cloud API is contacted unless you explicitly set a key and hit a fallback route.
- MIT licensed — see [LICENSE](LICENSE).

More detail: **[HOW_TO_USE.md](HOW_TO_USE.md)** · **[RUNTIMES.md](RUNTIMES.md)** · **[skills/token-shield/SKILL.md](skills/token-shield/SKILL.md)**
