# token-shield

**Zero-dependency multi-runtime MCP server & CLI (**Python · Java 21 · Go · Rust**) that cuts up to 95%+ of wasted cloud tokens AND shares a persistent Repo + Global Knowledge Base across Claude Code, Gemini CLI / Antigravity, GitHub Copilot, AWS Kiro, and *any* local or cloud model.**

<p align="center">
  <img src="assets/token-shield-architecture.svg" alt="token-shield v1.2 Architecture Diagram" width="100%" />
</p>

---

## Measured Savings (Real Local Test Outputs)

<p align="center">
  <img src="assets/token-reduction-comparison.svg" alt="Measured Token Reduction Comparison" width="100%" />
</p>

> **Honest note on the 95% target:** No middleware can shrink a short novel question or final code patch by 95%. You *can* hit **90–97% cloud-token reduction** on real coding, debugging, log-triage, and multi-session repo workflows by stacking all 7 levers below (ignore gates + symbol indexing + SHA-256 slice caching + log compaction + **0-cloud-token local offload** + **Repo & Global KB carry-forward** + `HANDOFF.md` resets).

---

## 4 Interchangeable Runtimes (Zero External Dependencies)

Switch between **Python, Java 21, Go, and Rust** anytime — all 4 expose the **exact same 10 stdio JSON-RPC 2.0 MCP tools** and read/write the **exact same KB, cache, and telemetry files**!

| Runtime | Source Dir | Build Artifact | External Deps | Build Command |
| --- | --- | --- | --- | --- |
| **Python 3.10+** | `src/token_shield/` | Editable pkg | None (stdlib) | `pip install -e .` |
| **Java 21+** | `runtimes/java/` | `token-shield.jar` (~42 KB) | None (no Maven needed) | `./runtimes/java/build.sh` |
| **Go 1.22+** | `runtimes/go/` | `bin/token-shield` (~9.6 MB static) | None (zero `require`) | `./runtimes/go/build.sh` |
| **Rust 1.78+** | `runtimes/rust/` | `bin/token-shield` (~868 KB native) | None (zero crates) | `./runtimes/rust/build.sh` |

> Full toolchain install guides (macOS / Linux / Windows), manual MCP JSON snippets, and Rust HTTPS transport note: **[RUNTIMES.md](RUNTIMES.md)** · Reusable agent skill: **[skills/token-shield/SKILL.md](skills/token-shield/SKILL.md)**.

---

## Quick Start

```bash
git clone https://github.com/bharaniravikanth/token-shield.git
cd token-shield

# 1. Install Python CLI (includes `init` & `install-global`) + run unit tests
pip install -e .
python3 -m unittest discover -s tests -v

# 2. Optional: build Java 21, Go, and/or Rust runtimes (0 external downloads!)
./runtimes/java/build.sh
./runtimes/go/build.sh
./runtimes/rust/build.sh

# 3. Wire ALL 4 hosts globally to ANY runtime (preview first; backs up existing files!)
token-shield install-global --hosts all --runtime java --dry-run
token-shield install-global --hosts all --runtime java     # or: python | go | rust

# Or scaffold per-repo configs
token-shield init /path/to/your-project --hosts all --runtime go
```

---

## The 7-Lever Playbook (Works Across ALL 4 Hosts & ALL Models)

| # | Lever | What It Cuts | Works With |
| ---: | --- | --- | --- |
| **1** | **Ignore Gate** (`.claudeignore`, `.geminiignore`, `.copilotignore`, `.kiroignore`) | **100%** of binaries, renders, `target/`, `node_modules/`, media & `.env` | All 4 hosts |
| **2** | **`repo_map()`** (Java/Spring annotations, Go, Rust, Python AST, JS/TS) | **Up to ~97.3%** on codebase discovery (`12,015 → 330` est. tokens on this repo) | All runtimes & models |
| **3** | **`read_slice()`** (SHA-256 cached ranges) | **~94.3%** on repeat reads (`423 → 24` est. tokens, `UNCHANGED`) | All runtimes & models |
| **4** | **`run_compact()`** (ANSI/progress/Spring noise/dupe filter + archived log) | **~94.3%** on repetitive logs (`706 → 40` est. tokens in our 203-line test) | All runtimes & models |
| **5** | **`local_worker()`** (Ollama / OpenAI-compat / Anthropic / Gemini) | **100% of frontier cloud tokens** via Ollama (or Haiku 5.5 / Gemini Helium fallback) | **Any model** |
| **6** | **Repo + Global Persistent KB (`kb.json` + `global_kb.json`)** | **Learn once, carry forward everywhere** across runtimes, repos & hosts (`[FRESH]`/`[STALE]` + `kb_export`) | All 4 runtimes & hosts |
| **7** | **Tiny Rules + Idle-MCP Off + `HANDOFF.md` Reset** | Stops re-sending 100K+ stale history & unused MCP schemas every turn | All 4 hosts |

---

## 4-Host Matrix (`init` + `install-global`)

| Host | Global Config | Per-Repo Config | Global MCP Key |
| --- | --- | --- | --- |
| **Claude Code** | `~/.claude/CLAUDE.md` + `~/.claude.json` | `CLAUDE.md`, `.claudeignore`, `.mcp.json` | `mcpServers.token-shield` |
| **Gemini CLI / Antigravity** | `~/.gemini/GEMINI.md`, `~/.gemini/settings.json`, `~/.gemini/config/mcp_config.json`, `skills/token-shield/SKILL.md` | `GEMINI.md`, `.geminiignore`, `.agents/skills/token-shield/SKILL.md` | `mcpServers.token-shield` |
| **GitHub Copilot (VS Code)** | `Code/User/mcp.json` (macOS/Linux/Win) | `.github/copilot-instructions.md`, `.github/instructions/*.instructions.md`, `.vscode/mcp.json` | `servers.token-shield` |
| **AWS Kiro** | `~/.kiro/steering/token-shield.md`, `~/.kiro/settings/{mcp.json,kiroignore}`, `~/.kiro/hooks/token-shield.json` | `.kiro/steering/{core,java,ts,handoff}.md`, `.kiroignore`, `.kiro/settings/mcp.json` | `mcpServers.token-shield` |

---

## Universal Model Routing (`local_worker`)

Auto-fallback order: **`ollama` → `openai_compat` → `anthropic` → `gemini`**.

| Backend | Default Model / Endpoint | Env Vars |
| --- | --- | --- |
| **`ollama`** *(0 cloud tokens)* | `qwen2.5:7b` @ `http://127.0.0.1:11434` | `OLLAMA_HOST`, `TOKEN_SHIELD_OLLAMA_MODEL` |
| **`openai_compat`** | LM Studio, llama.cpp, vLLM, OpenRouter, Groq, DeepSeek, OpenAI, Azure AI Foundry | `TOKEN_SHIELD_OPENAI_URL`, `TOKEN_SHIELD_OPENAI_MODEL`, `TOKEN_SHIELD_OPENAI_API_KEY` |
| **`anthropic`** | `claude-haiku-5-5` @ `api.anthropic.com/v1/messages` | `ANTHROPIC_API_KEY`, `TOKEN_SHIELD_ANTHROPIC_MODEL` |
| **`gemini`** | `gemini-helium` @ `generativelanguage.googleapis.com/v1/interactions` | `GEMINI_API_KEY`, `TOKEN_SHIELD_GEMINI_MODEL` |

> **Note:** GitHub Models (`models.github.ai`) was retired July 30, 2026 — Copilot connects directly via MCP and routes `local_worker` to `ollama`, Azure AI Foundry (`openai_compat`), `anthropic`, or `gemini`.

---

## Commands & MCP Tools (10 Tools — Identical Across All 4 Runtimes)

| CLI Command | MCP Tool | Purpose |
| --- | --- | --- |
| `token-shield install-global --hosts all --runtime <rt>` | — | Non-destructively wire all 4 hosts globally (with `.bak` backups) |
| `token-shield init [dir] --hosts all --runtime <rt>` | — | Scaffold per-repo rules, ignores, hooks & MCP configs |
| `token-shield kb bootstrap [--scope repo\|global]` | — | Seed KB once from `repo_map` + optional local worker *(Python)* |
| `token-shield kb brief [--scope both]` | `kb_brief` | Load compact session-start card (repo + global, `[FRESH]`/`[STALE]`) |
| `token-shield kb save <k> "<sum>" [--scope repo\|global]` | `kb_save` | Persist verified fact, gotcha, arch note or command |
| `token-shield kb recall [query] [--scope both]` | `kb_recall` | Retrieve matching entries & track carry-forward tokens saved |
| `token-shield kb export [--scope both]` | `kb_export` | Export Markdown Knowledge Card for any web / non-MCP model |
| `token-shield kb delete <k> [--scope repo\|global\|both]` | `kb_delete` | Remove obsolete knowledge entries |
| `token-shield run -- <cmd>` | `run_compact` | Archive raw log; return exit code + errors + tail |
| `token-shield map [dir]` | `repo_map` | Index Python/Java/Spring/Kotlin/Go/Rust/JS/TS/C symbols only |
| `token-shield slice <file> [s] [e]` | `read_slice` | Bounded line read with SHA-256 unchanged cache |
| `token-shield local "<task>" --file <p>` | `local_worker` | Offload grunt work to Ollama / OpenAI-compat / Anthropic / Gemini |
| `token-shield stats [--json]` | `get_stats` | Track estimated tokens saved across all hosts & runtimes |
| `token-shield handoff` | — | Generate ≤40-line `HANDOFF.md` checkpoint *(Python)* |
| `token-shield mcp` | — | Start stdio JSON-RPC 2.0 MCP server |

Docs: **[HOW_TO_USE.md](HOW_TO_USE.md)** · **[RUNTIMES.md](RUNTIMES.md)** · **[skills/token-shield/SKILL.md](skills/token-shield/SKILL.md)**

---

## Security & Privacy

- **Zero external telemetry:** `~/.token-shield/telemetry.jsonl`, `global_kb.json`, and raw logs stay strictly local.
- **No secrets committed:** `.env*` is ignored; cloud APIs are only called when you explicitly configure a key and use fallback routing.
- **Heuristic token counts:** Estimates `~4 chars/token` across any tokenizer — verify exact billing from your provider's `usage` metadata.

## License

MIT — see [LICENSE](LICENSE).
