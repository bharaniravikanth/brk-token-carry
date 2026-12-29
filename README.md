# token-shield

**Zero-dependency local MCP server & CLI that cuts up to 95%+ of wasted cloud tokens on context-heavy workflows — across Claude Code, Gemini / Antigravity, GitHub Copilot, AWS Kiro, and *any* local or cloud model.**

<p align="center">
  <img src="assets/token-shield-architecture.svg" alt="token-shield Architecture Diagram" width="100%" />
</p>

---

## Measured Savings (Real Local Test Outputs)

<p align="center">
  <img src="assets/token-reduction-comparison.svg" alt="Measured Token Reduction Comparison" width="100%" />
</p>

> **Honest note on the 95% target:** No middleware can shrink a short novel question or final generated code patch by 95%. You *can* hit **90–97% cloud-token reduction** on real coding, debugging, log-triage, and multi-turn repo workflows by stacking all 6 levers below (symbol indexing + SHA-256 slice caching + log compaction + ignore gates + **0-cloud-token local offload** + `HANDOFF.md` resets).

---

## The 7-Lever "95% Target" Playbook (Works With Any Model)

| # | Lever | What It Cuts | Works With |
| ---: | --- | --- | --- |
| **1** | **Ignore Gate** (`.claudeignore`, `.geminiignore`, `.copilotignore`, `.kiroignore`) | **100%** of binaries, renders, `node_modules/`, media & `.env` | All 4 hosts |
| **2** | **`repo_map()`** (symbol + line index, no bodies) | **Up to ~97.3%** on codebase discovery (`12,015 → 330` est. tokens on this repo) | All models |
| **3** | **`read_slice()`** (SHA-256 cached ranges) | **~94.3%** on repeat reads (`423 → 24` est. tokens, `UNCHANGED`) | All models |
| **4** | **`run_compact()`** (ANSI/progress/dupe filter + archived log) | **~94.3%** on repetitive logs (`706 → 40` est. tokens in our 203-line test) | All models |
| **5** | **`local_worker()`** (Ollama / OpenAI-compat / Gemini) | **100% of frontier cloud tokens** on summaries, JSON extraction, diffs & commit msgs | **Any model** (Ollama, LM Studio, llama.cpp, vLLM, Inkling, Qwen, Llama, Groq, OpenRouter, Gemini, OpenAI, DeepSeek) |
| **6** | **Persistent Knowledge Base (`.token-shield/kb.json`)** | **Learn once, reuse forever** across sessions & all 4 hosts (`[FRESH]` = trust it, `[STALE]` = re-read only changed file!) | All 4 hosts & models |
| **7** | **Tiny Rules + Idle-MCP Off + `HANDOFF.md` Reset** | Stops re-sending 100K+ stale history & unused MCP schemas on every turn | All 4 hosts |

---

## 4-Host Adapter Matrix

| Host | Always-On Rule (≤40 lines) | Scoped / On-Demand Rules | Ignore File | Hooks | MCP Config |
| --- | --- | --- | --- | --- | --- |
| **Claude Code** | `CLAUDE.md` | — | `.claudeignore` | `.claude/settings.hooks.example.json` | `.mcp.json` |
| **Gemini / Antigravity** | `GEMINI.md` + `.agents/rules/token-saver.md` | `.agents/skills/token-shield/SKILL.md` | `.geminiignore` | — | `.agents/mcp.gemini.example.json` |
| **GitHub Copilot** | `.github/copilot-instructions.md` | `.github/instructions/*.instructions.md` (`applyTo`) | `.copilotignore` | — | `.vscode/mcp.json` |
| **AWS Kiro** | `.kiro/steering/core.md` (`inclusion: always`) | `.kiro/steering/{java,ts}.md` (`fileMatch`) + `handoff.md` (`manual`) | `.kiroignore` | `.kiro/hooks/token-shield.json` | `.kiro/settings/mcp.json` |

---

## Quick Start

```bash
git clone https://github.com/bharaniravikanth/token-shield.git
cd token-shield

# Zero external dependencies (Python 3.10+ stdlib only)
pip install -e .

# Run test suite
python3 -m unittest discover -s tests -v

# Scaffold rules, ignores, hooks & MCP configs for all 4 hosts
token-shield init /path/to/your-project --hosts all
```

### Route `local_worker` to *Any* Model
- **Ollama (default — 0 cloud tokens):** `ollama pull qwen2.5:7b` (runs automatically)
- **LM Studio / llama.cpp / vLLM / OpenRouter / Groq / DeepSeek / OpenAI / Inkling:**
  ```bash
  export TOKEN_SHIELD_OPENAI_URL="http://127.0.0.1:1234/v1"
  export TOKEN_SHIELD_OPENAI_MODEL="your-model-name"
  # export TOKEN_SHIELD_OPENAI_API_KEY="..."   # only if remote
  token-shield local "Summarize root cause in 3 bullets" --file app.log --backend openai_compat
  ```
- **Gemini fallback (`gemini-helium`):** export `GEMINI_API_KEY` and use `--backend auto` or `--backend gemini`.

---

## Commands & MCP Tools

| CLI Command | MCP Tool | Purpose |
| --- | --- | --- |
| `token-shield kb bootstrap` | — | Seed `.token-shield/kb.json` once from `repo_map` + local worker |
| `token-shield kb brief` | `kb_brief` | Load compact session-start card (`[FRESH]`/`[STALE]` hash tags) |
| `token-shield kb save <k> "<sum>"` | `kb_save` | Persist verified fact, gotcha, arch note or command + origin token cost |
| `token-shield kb recall [query]` | `kb_recall` | Retrieve matching entries & record carry-forward tokens saved |
| `token-shield kb delete <k>` | `kb_delete` | Remove obsolete knowledge entries |
| `token-shield init [dir] --hosts all` | — | Scaffold rules, ignores, hooks & MCP configs |
| `token-shield run -- <cmd>` | `run_compact` | Archive raw stdout/stderr; return exit code + errors + tail |
| `token-shield map [dir]` | `repo_map` | Index Python/JS/TS/Java/Kotlin/Go/Rust/C symbols only |
| `token-shield slice <file> [s] [e]` | `read_slice` | Bounded line read with SHA-256 unchanged cache |
| `token-shield local "<task>" --file <p>` | `local_worker` | Offload grunt work to Ollama / OpenAI-compat / Gemini |
| `token-shield stats [--json]` | `get_stats` | Track estimated tokens saved by tool & host |
| `token-shield handoff` | — | Generate ≤40-line `HANDOFF.md` checkpoint |
| `token-shield mcp` | — | Start stdio JSON-RPC 2.0 MCP server |

Full step-by-step guide: **[HOW_TO_USE.md](HOW_TO_USE.md)**.

---

## Security & Privacy

- **Zero external telemetry:** `~/.token-shield/telemetry.jsonl` and raw logs remain strictly local.
- **No secrets committed:** `.env*` is ignored; cloud APIs are only called when you explicitly configure a key and use fallback routing.
- **Heuristic token counts:** Estimates `~4 chars/token` across any tokenizer — verify exact billing from your provider's `usage` metadata.

## License

MIT — see [LICENSE](LICENSE).
