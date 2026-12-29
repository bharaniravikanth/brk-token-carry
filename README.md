# token-shield

**One zero-dependency local MCP server & CLI that cuts wasted LLM tokens across Claude Code, Gemini / Antigravity, GitHub Copilot, and AWS Kiro.**

`token-shield` sits between your AI coding assistant and noisy repo/terminal output. It uses only the Python standard library (`>= 3.10`), stores telemetry locally, and optionally routes cheap grunt work (log summaries, JSON cleanup, commit messages, diff triage) to **local Ollama** (e.g. `qwen2.5:7b`, 0 cloud tokens) with an optional **Gemini API** (`gemini-helium`) fallback.

> **Why this works:** You cannot rewrite a host IDE's proprietary cloud tokenizer, so the reliable way to cut token usage is reducing **what enters context on every turn** — compacting command logs, reading cached line slices, indexing symbols instead of bodies, keeping always-on rules tiny, and offloading cheap chores off frontier models.

---

## Architecture

```text
Claude Code          (CLAUDE.md + .claudeignore + .mcp.json)
Gemini / Antigravity (GEMINI.md + .geminiignore + .agents/skills/token-shield)
GitHub Copilot       (.github/copilot-instructions.md + .copilotignore + .vscode/mcp.json)
AWS Kiro             (.kiro/steering/*.md + .kiroignore + .kiro/hooks + .kiro/settings/mcp.json)
        │
        ▼
  token-shield  (zero-dependency Python stdio MCP + CLI)
   ├── run_compact()   → strips ANSI/progress/duplicates, archives raw log, returns errors + tail
   ├── repo_map()      → file → classes/functions/line numbers only (no bodies)
   ├── read_slice()    → 1-indexed line slice + SHA-256 cache (returns UNCHANGED on repeat)
   ├── local_worker()  → Ollama (qwen2.5:7b) first → optional Gemini API fallback
   └── get_stats()     → local JSONL telemetry (`~/.token-shield/telemetry.jsonl`)
```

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

# Optional editable install (zero external dependencies!)
pip install -e .

# Run tests
python3 -m unittest discover -s tests -v

# Generate configs for all 4 hosts inside any project
token-shield init /path/to/your-project --hosts all
```

Or run straight from source without installing:

```bash
PYTHONPATH=src python3 -m token_shield.cli init /path/to/your-project --hosts all
```

---

## Full Usage Guide

See **[HOW_TO_USE.md](HOW_TO_USE.md)** for step-by-step setup in **Claude Code**, **Gemini / Antigravity**, **GitHub Copilot**, and **AWS Kiro**, plus **Ollama / Gemini** routing, `HANDOFF.md` checkpoints, telemetry reporting, and troubleshooting.

---

## Commands & MCP Tools

| CLI Command | MCP Tool | Purpose |
| --- | --- | --- |
| `token-shield init [dir] --hosts all` | — | Scaffold rules, ignore lists, hooks, and MCP configs |
| `token-shield run -- <cmd>` | `run_compact` | Archive raw stdout/stderr, return exit code + errors + tail |
| `token-shield map [dir]` | `repo_map` | Index Python/JS/TS/Java/Kotlin/Go/Rust/C symbols only |
| `token-shield slice <file> [s] [e]` | `read_slice` | Read bounded lines with SHA-256 unchanged-cache detection |
| `token-shield local "<task>" --file <p>` | `local_worker` | Route grunt work to local Ollama (`0` cloud tokens) or Gemini |
| `token-shield stats [--json]` | `get_stats` | Inspect estimated tokens saved by tool & host |
| `token-shield handoff` | — | Create a compact ≤40-line `HANDOFF.md` session checkpoint |
| `token-shield mcp` | — | Start the stdio JSON-RPC 2.0 MCP server |

---

## Security & Privacy

- **Zero external telemetry.** All logs (`~/.token-shield/logs/`) and stats (`~/.token-shield/telemetry.jsonl`) stay strictly on your machine.
- **No secrets committed.** `.env` is ignored; Gemini fallback activates only if `GEMINI_API_KEY` is present in your environment.
- **Heuristic token counts.** Telemetry estimates `~4 chars/token` (fast, tokenizer-independent) — check provider API `usage` headers when auditing exact billing.

## License

MIT — see [LICENSE](LICENSE).
