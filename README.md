# token-shield

**Zero-dependency local MCP server & CLI that cuts up to 95%+ of wasted cloud tokens AND carries forward a persistent Repo + Global Knowledge Base across Claude Code, Gemini / Antigravity, GitHub Copilot, AWS Kiro, and *any* local or cloud model.**

<p align="center">
  <img src="assets/token-shield-architecture.svg" alt="token-shield Architecture Diagram" width="100%" />
</p>

---

## Measured Savings (Real Local Test Outputs)

<p align="center">
  <img src="assets/token-reduction-comparison.svg" alt="Measured Token Reduction Comparison" width="100%" />
</p>

> **Honest note on the 95% target:** No middleware can shrink a short novel question or final code patch by 95%. You *can* hit **90–97% cloud-token reduction** on real coding, debugging, log-triage, and multi-session repo workflows by stacking all 7 levers below (ignore gates + symbol indexing + SHA-256 slice caching + log compaction + **0-cloud-token local offload** + **Repo & Global KB carry-forward** + `HANDOFF.md` resets).

---

## The 7-Lever Playbook (Works Across ALL 4 Hosts & ALL Models)

| # | Lever | What It Cuts | Works With |
| ---: | --- | --- | --- |
| **1** | **Ignore Gate** (`.claudeignore`, `.geminiignore`, `.copilotignore`, `.kiroignore`) | **100%** of binaries, renders, `node_modules/`, media & `.env` | All 4 hosts |
| **2** | **`repo_map()`** (symbol + line index, no bodies) | **Up to ~97.3%** on codebase discovery (`12,015 → 330` est. tokens on this repo) | All models |
| **3** | **`read_slice()`** (SHA-256 cached ranges) | **~94.3%** on repeat reads (`423 → 24` est. tokens, `UNCHANGED`) | All models |
| **4** | **`run_compact()`** (ANSI/progress/dupe filter + archived log) | **~94.3%** on repetitive logs (`706 → 40` est. tokens in our 203-line test) | All models |
| **5** | **`local_worker()`** (Ollama / OpenAI-compat / Anthropic / Gemini) | **100% of frontier cloud tokens** via Ollama (or tiny cost via Haiku 5.5 / Gemini Helium) | **Any model** (Qwen, Llama, Inkling, LM Studio, vLLM, OpenRouter, Groq, DeepSeek, Azure AI Foundry, OpenAI, Claude, Gemini) |
| **6** | **Repo + Global Persistent KB (`kb.json` + `global_kb.json`)** | **Learn once, carry forward everywhere** across repos, sessions & all 4 hosts (`[FRESH]` = trust it, `[STALE]` = re-read only changed file; `kb_export` for web chats!) | All 4 hosts & any chat model |
| **7** | **Tiny Rules + Idle-MCP Off + `HANDOFF.md` Reset** | Stops re-sending 100K+ stale history & unused MCP schemas on every turn | All 4 hosts |

---

## 4-Host Matrix (Per-Repo `init` + Machine-Wide `install-global`)

| Host | Per-Repo Config (`token-shield init`) | Global Config (`token-shield install-global`) | Global MCP Key |
| --- | --- | --- | --- |
| **Claude Code** | `CLAUDE.md`, `.claudeignore`, `.mcp.json`, `.claude/settings.hooks.example.json` | `~/.claude/CLAUDE.md` (managed block) + `~/.claude.json` | `mcpServers.token-shield` |
| **Gemini CLI / Antigravity** | `GEMINI.md`, `.geminiignore`, `.agents/rules/token-saver.md`, `.agents/skills/token-shield/SKILL.md` | `~/.gemini/GEMINI.md`, `~/.gemini/settings.json`, `~/.gemini/config/mcp_config.json`, `~/.gemini/config/skills/token-shield/SKILL.md` | `mcpServers.token-shield` |
| **GitHub Copilot (VS Code)** | `.github/copilot-instructions.md`, `.github/instructions/*.instructions.md`, `.copilotignore`, `.vscode/mcp.json` | `~/Library/Application Support/Code/User/mcp.json` *(macOS)* / `~/.config/Code/User/mcp.json` *(Linux)* / `%APPDATA%\Code\User\mcp.json` *(Windows)* | `servers.token-shield` |
| **AWS Kiro** | `.kiro/steering/{core,java,ts,handoff}.md`, `.kiroignore`, `.kiro/hooks/token-shield.json`, `.kiro/settings/mcp.json` | `~/.kiro/steering/token-shield.md`, `~/.kiro/settings/kiroignore`, `~/.kiro/hooks/token-shield.json`, `~/.kiro/settings/mcp.json` | `mcpServers.token-shield` |

> **Safe global installs:** `install-global` **never** clobbers existing MCP servers or custom rules — it creates `*.token-shield.bak` backups before modifying any pre-existing file and supports `--dry-run`.

---

## Quick Start

```bash
git clone https://github.com/bharaniravikanth/token-shield.git
cd token-shield

# Zero external dependencies (Python 3.10+ stdlib only)
pip install -e .

# Run full test suite
python3 -m unittest discover -s tests -v

# Wire token-shield GLOBALLY into Claude Code, Gemini/Antigravity, Copilot & Kiro (preview first!)
token-shield install-global --hosts all --dry-run
token-shield install-global --hosts all

# Or scaffold per-repo rules, ignores, hooks & MCP configs
token-shield init /path/to/your-project --hosts all
```

### Universal Model Routing (`local_worker`)

Auto-fallback order: **`ollama` → `openai_compat` → `anthropic` → `gemini`**.

| Backend | Default Model / Endpoint | Env Vars |
| --- | --- | --- |
| **`ollama`** *(0 cloud tokens)* | `qwen2.5:7b` @ `http://127.0.0.1:11434` | `OLLAMA_HOST`, `TOKEN_SHIELD_OLLAMA_MODEL` |
| **`openai_compat`** *(any server)* | LM Studio, llama.cpp, vLLM, OpenRouter, Groq, DeepSeek, OpenAI, Azure AI Foundry | `TOKEN_SHIELD_OPENAI_URL`, `TOKEN_SHIELD_OPENAI_MODEL`, `TOKEN_SHIELD_OPENAI_API_KEY` |
| **`anthropic`** *(Claude cheap tier)* | `claude-haiku-5-5` @ `api.anthropic.com/v1/messages` | `ANTHROPIC_API_KEY`, `TOKEN_SHIELD_ANTHROPIC_MODEL` |
| **`gemini`** *(Gemini cheap tier)* | `gemini-helium` @ `generativelanguage.googleapis.com/v1/interactions` | `GEMINI_API_KEY`, `TOKEN_SHIELD_GEMINI_MODEL` |

> **Note on GitHub Copilot & AWS Kiro:** GitHub Models (`models.github.ai`) was retired on July 30, 2026. Copilot and Kiro connect directly to `token-shield` via MCP (`.vscode/mcp.json` / `.kiro/settings/mcp.json` or global equivalents) and route `local_worker` to `ollama`, Azure AI Foundry (`openai_compat`), `anthropic`, or `gemini`.

---

## Commands & MCP Tools (10 Tools)

| CLI Command | MCP Tool | Purpose |
| --- | --- | --- |
| `token-shield install-global --hosts all` | — | Non-destructively wire all 4 hosts globally (with `.bak` backups) |
| `token-shield init [dir] --hosts all` | — | Scaffold per-repo rules, ignores, hooks & MCP configs |
| `token-shield kb bootstrap [--scope repo\|global]` | — | Seed KB once from `repo_map` + optional local worker |
| `token-shield kb brief [--scope both]` | `kb_brief` | Load compact session-start card (repo + global, `[FRESH]`/`[STALE]`) |
| `token-shield kb save <k> "<sum>" [--scope repo\|global]` | `kb_save` | Persist verified fact, gotcha, arch note or command + origin token cost |
| `token-shield kb recall [query] [--scope both]` | `kb_recall` | Retrieve matching entries & record carry-forward tokens saved |
| `token-shield kb export [--scope both]` | `kb_export` | Export copy-pasteable Markdown Knowledge Card for **any** web/non-MCP model |
| `token-shield kb delete <k> [--scope repo\|global\|both]` | `kb_delete` | Remove obsolete knowledge entries |
| `token-shield run -- <cmd>` | `run_compact` | Archive raw stdout/stderr; return exit code + errors + tail |
| `token-shield map [dir]` | `repo_map` | Index Python/JS/TS/Java/Kotlin/Go/Rust/C symbols only |
| `token-shield slice <file> [s] [e]` | `read_slice` | Bounded line read with SHA-256 unchanged cache |
| `token-shield local "<task>" --file <p>` | `local_worker` | Offload grunt work to Ollama / OpenAI-compat / Anthropic / Gemini |
| `token-shield stats [--json]` | `get_stats` | Track estimated tokens saved by tool & host |
| `token-shield handoff` | — | Generate ≤40-line `HANDOFF.md` checkpoint |
| `token-shield mcp` | — | Start stdio JSON-RPC 2.0 MCP server |

Full step-by-step guide: **[HOW_TO_USE.md](HOW_TO_USE.md)**.

---

## Security & Privacy

- **Zero external telemetry:** `~/.token-shield/telemetry.jsonl`, `global_kb.json`, and raw logs stay strictly local.
- **No secrets committed:** `.env*` is ignored; cloud APIs are only called when you explicitly configure a key and use fallback routing.
- **Heuristic token counts:** Estimates `~4 chars/token` across any tokenizer — verify exact billing from your provider's `usage` metadata.

## License

MIT — see [LICENSE](LICENSE).
