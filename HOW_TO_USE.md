# How to Use `token-shield`

This guide walks through installing, wiring globally *or* per-repo (using your choice of **Python, Java 21, Go, or Rust** runtime), sharing a persistent **Repo + Global Knowledge Base**, and routing across **all models** for **Claude Code**, **Gemini CLI / Antigravity**, **GitHub Copilot**, and **AWS Kiro**.

> **Want Java 21, Go, or Rust instead of Python?** See **[RUNTIMES.md](RUNTIMES.md)** for OS-specific install commands, build scripts, and exact MCP JSON snippets (all 4 runtimes share the exact same 10 tools & data files!). Reusable skill file: **[skills/token-shield/SKILL.md](skills/token-shield/SKILL.md)**.

---

## 1. Prerequisites

- **Python 3.10+** (no third-party packages required — pure stdlib)
- **Optional (0-cloud-token worker):** [Ollama](https://ollama.com) with a compact local model such as `qwen2.5:7b` (`ollama pull qwen2.5:7b`)
- **Optional (cloud fallback workers):**
  - `TOKEN_SHIELD_OPENAI_URL` + `TOKEN_SHIELD_OPENAI_MODEL` (LM Studio, llama.cpp, vLLM, OpenRouter, Groq, DeepSeek, OpenAI, Azure AI Foundry)
  - `ANTHROPIC_API_KEY` (`claude-haiku-5-5` via Anthropic Messages API)
  - `GEMINI_API_KEY` (`gemini-helium` via Gemini Interactions API `v1`)

---

## 2. Install & Verify

```bash
cd token-shield
pip install -e .
python3 -m unittest discover -s tests -v
```

*(Prefer not to install into site-packages? Prefix commands with `PYTHONPATH=/abs/path/to/token-shield/src python3 -m token_shield.cli ...`.)*

---

## 3. Global One-Command Setup (All 4 Hosts at Once)

Wire `token-shield` machine-wide so **every** project and chat across **Claude Code**, **Gemini CLI / Antigravity**, **GitHub Copilot (VS Code)**, and **AWS Kiro** shares the exact same MCP tools and `~/.token-shield/global_kb.json`:

```bash
# Always preview first — zero writes (choose --runtime python | java | go | rust)
token-shield install-global --hosts all --runtime python --dry-run

# Apply non-destructively (creates *.token-shield.bak backups before touching existing files)
token-shield install-global --hosts all --runtime python
# Or switch all 4 hosts to Java 21, Go, or Rust anytime:
token-shield install-global --hosts all --runtime java
```

What `install-global` configures:
- **Claude Code:** Merges `mcpServers.token-shield` into `~/.claude.json` and inserts a managed `<!-- token-shield:start -->` block into `~/.claude/CLAUDE.md`.
- **Gemini CLI / Antigravity:** Merges into `~/.gemini/settings.json` and `~/.gemini/config/mcp_config.json`, adds a managed block to `~/.gemini/GEMINI.md`, and installs `~/.gemini/config/skills/token-shield/SKILL.md`.
- **GitHub Copilot (VS Code):** Merges `servers.token-shield` into `~/Library/Application Support/Code/User/mcp.json` *(macOS)*, `~/.config/Code/User/mcp.json` *(Linux)*, or `%APPDATA%\Code\User\mcp.json` *(Windows)*.
- **AWS Kiro:** Merges `mcpServers.token-shield` (with read-only `autoApprove`) into `~/.kiro/settings/mcp.json`, writes `~/.kiro/steering/token-shield.md` (`inclusion: always`), `~/.kiro/settings/kiroignore`, and `~/.kiro/hooks/token-shield.json`.

*(Want to limit to specific hosts? Pass `--hosts claude,kiro` or `--hosts gemini`.)*

---

## 4. Per-Repository Setup (`init`)

Generate repo-local configs (existing files are skipped unless `--overwrite` is passed):

```bash
token-shield init /path/to/your-repo --hosts all
```

### A. Claude Code
`CLAUDE.md`, `.claudeignore`, `.mcp.json`, `.claude/settings.hooks.example.json`. Open the repo in Claude Code — tools load automatically. Disable unused MCP servers in `~/.claude.json` to keep schema overhead tiny.

### B. Gemini CLI / Antigravity
`GEMINI.md`, `.geminiignore`, `.agents/rules/token-saver.md`, `.agents/skills/token-shield/SKILL.md`, `.agents/mcp.gemini.example.json`. Merge the MCP snippet if not using `install-global`.

### C. GitHub Copilot (VS Code)
`.github/copilot-instructions.md`, `.github/instructions/{java,ts}.instructions.md` (`applyTo`), `.copilotignore`, `.vscode/mcp.json`. Reload VS Code and enable `token-shield` in Copilot Agent mode.

### D. AWS Kiro
`.kiro/steering/core.md` (`always`), `.kiro/steering/{java,ts}.md` (`fileMatch`), `.kiro/steering/handoff.md` (`manual`), `.kiroignore`, `.kiro/hooks/token-shield.json`, `.kiro/settings/mcp.json`. Type `#handoff` anytime a chat gets long to emit a ≤40-line `HANDOFF.md`.

---

## 5. Carry Forward Knowledge Across ALL Repos, Sessions & Models

`token-shield` stores understanding in two scopes:
- **`repo`** (`.token-shield/kb.json`) — project architecture, entrypoints, gotchas & commands
- **`global`** (`~/.token-shield/global_kb.json`) — reusable standards, conventions & org facts shared across **all** projects and **all 4 hosts**
- **`both`** (default on `kb_brief`, `kb_recall`, `kb_export`) — merges repo + global entries seamlessly

```bash
# 1. Seed a project KB once (repo_map + optional 0-cloud-token local worker)
token-shield kb bootstrap --root /path/to/repo

# 2. Save a project-specific fact with SHA-256 staleness tracking
token-shield kb save auth-flow "verify() validates HS256 bearer tokens in AuthMiddleware" \
  --topic auth --kind arch --scope repo --files src/auth.py --tokens-burnt 12000 --host claude

# 3. Save a GLOBAL convention carried into EVERY future repo & host
token-shield kb save java-logging "Always use structured SLF4J key-value logs, never System.out." \
  --topic standards --kind fact --scope global --tokens-burnt 4000 --host kiro

# 4. Start ANY future session (Claude / Gemini / Copilot / Kiro) with the tiny merged card:
token-shield kb brief --root /path/to/repo --scope both --host copilot
# -> [REPO] [FRESH] auth-flow ...  |  [GLOBAL] [FRESH] java-logging ...

# 5. Export a copy-pasteable Markdown Knowledge Card for ANY web or non-MCP model!
token-shield kb export --root /path/to/repo --scope both

# 6. Recall or delete entries
token-shield kb recall "auth" --scope both --host gemini
token-shield kb delete auth-flow --scope repo
```

---

## 6. Daily Workflow & Universal Model Routing

### Compact a noisy build, test, or render command
```bash
token-shield run --host claude -- mvn test -Dtest=PaymentServiceTest
token-shield run --host gemini -- ffmpeg -i input.mp4 -c:v libx264 output.mp4
```

### Map a repository & read cached slices
```bash
token-shield map /path/to/repo --max-files 60
token-shield slice src/token_shield/compactor.py 1 80
```

### Offload grunt work to *any* model (`local_worker`)
```bash
# Auto order: ollama -> openai_compat -> anthropic -> gemini
token-shield local "Summarize root cause in 3 bullets" --file ~/.token-shield/logs/cmd_latest.log

# 1. Local Ollama only (0 cloud tokens)
token-shield local "Write a conventional commit message" --stdin --backend ollama < diff.txt

# 2. Any OpenAI-compatible server (LM Studio, llama.cpp, vLLM, OpenRouter, Groq, DeepSeek, OpenAI, Azure AI Foundry)
export TOKEN_SHIELD_OPENAI_URL="http://127.0.0.1:1234/v1"
export TOKEN_SHIELD_OPENAI_MODEL="your-model-id"
# export TOKEN_SHIELD_OPENAI_API_KEY="sk-..."   # only for remote APIs
token-shield local "Summarize diff" --stdin --backend openai_compat < diff.txt

# 3. Anthropic Messages API (default: claude-haiku-5-5)
export ANTHROPIC_API_KEY="sk-ant-..."
token-shield local "Extract unique errors as JSON" --file app.log --backend anthropic

# 4. Gemini Interactions API (default: gemini-helium)
export GEMINI_API_KEY="..."
token-shield local "Extract unique errors as JSON" --file app.log --backend gemini
```

> **Note for GitHub Copilot users:** GitHub Models (`models.github.ai`) was retired on July 30, 2026. Copilot uses `token-shield` via MCP (`.vscode/mcp.json` / VS Code User `mcp.json`), and `local_worker` works with Ollama, Azure AI Foundry (`openai_compat`), Anthropic, or Gemini.

### Checkpoint & Stats
```bash
token-shield handoff --out HANDOFF.md
token-shield stats
token-shield stats --json
```

---

## 7. Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `TOKEN_SHIELD_HOME` | `~/.token-shield` | Location for `global_kb.json`, `telemetry.jsonl`, `slice_cache.json`, and raw logs |
| `TOKEN_SHIELD_HOST` | `cli` | Tag recorded in telemetry (`claude`, `gemini`, `copilot`, `kiro`) |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Local Ollama server URL |
| `TOKEN_SHIELD_OLLAMA_MODEL` | `qwen2.5:7b` | Local Ollama model |
| `TOKEN_SHIELD_OPENAI_URL` | *(unset)* | Base URL ending in `/v1` or Azure AI Foundry endpoint |
| `TOKEN_SHIELD_OPENAI_MODEL` | *(unset)* | Model ID for `openai_compat` |
| `TOKEN_SHIELD_OPENAI_API_KEY` | *(unset)* | Optional bearer key for remote OpenAI-compatible endpoints |
| `ANTHROPIC_API_KEY` | *(unset)* | Optional Anthropic API key for `anthropic` backend |
| `TOKEN_SHIELD_ANTHROPIC_MODEL` | `claude-haiku-5-5` | Anthropic model for `local_worker` |
| `GEMINI_API_KEY` | *(unset)* | Optional Gemini API key for `gemini` backend |
| `TOKEN_SHIELD_GEMINI_MODEL` | `gemini-helium` | Gemini model on Interactions API `v1` |

---

## 8. Troubleshooting

- **`local_worker` cannot reach Ollama:** Start Ollama (`ollama serve`) and verify with `ollama list`, or pass `--backend anthropic` / `--backend gemini` / `--backend openai_compat`.
- **Refusing to overwrite invalid JSON in `install-global`:** Fix any trailing commas or comments in your existing `mcp.json` before re-running (strict JSON required).
- **Restore a backup:** Rename `<file>.token-shield.bak` back to `<file>`.
- **Stale `UNCHANGED` cache message:** Pass `force=true` (MCP) or `--force` (CLI).
- **Reset telemetry or slice cache:** Delete `~/.token-shield/telemetry.jsonl` or `~/.token-shield/slice_cache.json`.
