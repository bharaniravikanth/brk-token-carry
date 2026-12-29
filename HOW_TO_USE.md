# How to Use `token-shield`

This guide walks through installing, wiring, and using `token-shield` daily across **Claude Code**, **Gemini / Antigravity**, **GitHub Copilot**, and **AWS Kiro**.

---

## 1. Prerequisites

- **Python 3.10+** (no third-party packages required — pure stdlib)
- **Optional (0-cloud-token worker):** [Ollama](https://ollama.com) with a compact local model such as `qwen2.5:7b` (`ollama pull qwen2.5:7b`)
- **Optional (cloud fallback worker):** `GEMINI_API_KEY` exported in your shell (uses `gemini-helium` via Gemini Interactions API `v1`)

---

## 2. Install & Verify

```bash
cd token-shield
pip install -e .
python3 -m unittest discover -s tests -v
```

*(Prefer not to install into site-packages? Prefix commands with `PYTHONPATH=/abs/path/to/token-shield/src python3 -m token_shield.cli ...`.)*

---

## 3. Initialize Any Repository

Generate configs for all 4 hosts at once (existing files are skipped unless `--overwrite` is passed):

```bash
token-shield init /path/to/your-repo --hosts all
```

Or target specific hosts:

```bash
token-shield init /path/to/your-repo --hosts claude,kiro
```

---

## 4. Per-Host Setup

### A. Claude Code
Files generated: `CLAUDE.md`, `.claudeignore`, `.mcp.json`, `.claude/settings.hooks.example.json`.

1. Open the repo in Claude Code — it automatically reads `CLAUDE.md`, `.claudeignore`, and `.mcp.json`.
2. Verify tools appear: `run_compact`, `repo_map`, `read_slice`, `local_worker`, `get_stats`.
3. Optional: merge `.claude/settings.hooks.example.json` into `.claude/settings.json` to remind sessions to compact noisy Bash output.
4. **Habit:** Disable unused MCP servers in `~/.claude.json` — every active MCP server adds schema tokens to every turn.

### B. Gemini / Antigravity
Files generated: `GEMINI.md`, `.geminiignore`, `.agents/rules/token-saver.md`, `.agents/skills/token-shield/SKILL.md`, `.agents/mcp.gemini.example.json`.

1. Copy the `token-shield` entry from `.agents/mcp.gemini.example.json` into your Gemini / Antigravity MCP config file.
2. Keep `.agents/rules/token-saver.md` short (≤40 lines) and let `.agents/skills/token-shield/SKILL.md` load on demand.
3. Keep bulky directories (`renders/`, `out/`, `node_modules/`, `*.mp4`, `*.glb`, `*.wav`) inside `.geminiignore`.
4. **Model routing:** Use local `local_worker` (`qwen2.5:7b`) for log summaries/JSON extraction, `flash_lite` / `gemini-helium` for routine edits, and `pro` / `gemini-4-carbon` strictly for hard architecture or debugging.

### C. GitHub Copilot (VS Code)
Files generated: `.github/copilot-instructions.md`, `.github/instructions/java.instructions.md`, `.github/instructions/ts.instructions.md`, `.copilotignore`, `.vscode/mcp.json`.

1. Reload VS Code so Copilot picks up `.vscode/mcp.json` (`servers.token-shield`).
2. Keep repo-wide rules inside `.github/copilot-instructions.md` minimal; put language-specific guidelines inside `.github/instructions/*.instructions.md` with `applyTo` globs so they load only for matching files.
3. Enable `token-shield` tools in Copilot Agent mode and disable unrelated MCP servers while coding.

### D. AWS Kiro
Files generated: `.kiro/steering/core.md` (`inclusion: always`), `.kiro/steering/java.md` & `ts.md` (`inclusion: fileMatch`), `.kiro/steering/handoff.md` (`inclusion: manual`), `.kiroignore`, `.kiro/hooks/token-shield.json`, `.kiro/settings/mcp.json`.

1. Open the repo in Kiro — `.kiro/settings/mcp.json` registers `token-shield` with `autoApprove` set for the read-only helpers (`repo_map`, `read_slice`, `get_stats`).
2. Because `java.md` and `ts.md` use `inclusion: fileMatch`, Kiro only injects them when editing matching files.
3. Type `#handoff` in Kiro chat whenever a conversation gets long to trigger `.kiro/steering/handoff.md` and write a ≤40-line `HANDOFF.md`.
4. Set `"disabled": true` on any idle MCP server inside `.kiro/settings/mcp.json` to drop its schema overhead.
5. On session `Stop`, `.kiro/hooks/token-shield.json` prints your cumulative `token-shield stats`.

---

## 5. Daily Workflow Examples

### Compact a noisy build, test, or render command
```bash
token-shield run --host claude -- mvn test -Dtest=PaymentServiceTest
token-shield run --host gemini -- ffmpeg -i input.mp4 -c:v libx264 output.mp4
```
The full unfiltered log is saved under `~/.token-shield/logs/cmd_*.log`; only exit code, unique error/warning lines, and the last 20 lines enter context.

### Map a repository before reading files
```bash
token-shield map /path/to/repo --max-files 60
```

### Read only the lines you need (SHA-256 cached)
```bash
token-shield slice src/token_shield/compactor.py 1 80
# Repeat call without edits -> returns "UNCHANGED (cached sha256=...)"
# Force full resend -> add --force
```

### Offload grunt work to local Ollama (0 cloud tokens) or Gemini
```bash
# Auto: tries local Ollama (qwen2.5:7b) first, falls back to Gemini API if GEMINI_API_KEY is set
token-shield local "Summarize the root cause in 3 bullets" --file ~/.token-shield/logs/cmd_latest.log

# Force local-only (strictly offline, 0 cloud tokens)
token-shield local "Generate a concise conventional commit message" --stdin --backend ollama < diff.txt

# Force Gemini API fallback (gemini-helium)
token-shield local "Extract unique error codes as JSON" --file app.log --backend gemini

# Use ANY OpenAI-compatible model (LM Studio, llama.cpp, vLLM, OpenRouter, Groq, OpenAI, DeepSeek, Inkling)
export TOKEN_SHIELD_OPENAI_URL="http://127.0.0.1:1234/v1"
export TOKEN_SHIELD_OPENAI_MODEL="your-model-id"
# export TOKEN_SHIELD_OPENAI_API_KEY="sk-..."   # only for remote APIs
token-shield local "Summarize this diff in 3 bullets" --stdin --backend openai_compat < diff.txt
```

### Carry Forward Repo Knowledge Across ALL Sessions & Hosts (Learn Once!)
Instead of burning 50K–100K tokens re-explaining your repo in every new Claude, Gemini, Copilot, or Kiro session, persist verified understanding into `.token-shield/kb.json`:

```bash
# 1. Seed the Knowledge Base once (uses repo_map + optional 0-cloud-token local worker)
token-shield kb bootstrap --root /path/to/repo

# 2. Save any non-obvious fact, gotcha, or command with SHA-256 source-file tracking
token-shield kb save auth-flow "verify() validates HS256 bearer tokens in AuthMiddleware" \
  --topic auth --kind arch --files src/auth.py --tokens-burnt 12000 --host claude

# 3. Start ANY future session (Claude / Gemini / Copilot / Kiro) with the tiny card:
token-shield kb brief --root /path/to/repo --host kiro
# -> Outputs [FRESH] (trust immediately — 0 re-reads!) or [STALE: auth.py] (re-read ONLY that file!)

# 4. Recall topic-specific understanding anytime
token-shield kb recall "auth" --host gemini

# 5. Remove outdated knowledge
token-shield kb delete auth-flow
```

*(Tip: `.token-shield/kb.json` contains concise summaries, relative paths, and 12-char file hashes — no secrets — so you can keep it per-machine or commit it so your whole team shares the same AI knowledge base!)*

### Refresh a compact session checkpoint
```bash
token-shield handoff --out HANDOFF.md
```
Fill the ≤40 lines (Goal, Verified Facts & Paths, Completed, Next Step), then start a **fresh conversation** loading only `HANDOFF.md`.

### Check tokens saved
```bash
token-shield stats
token-shield stats --json
```

---

## 6. Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `TOKEN_SHIELD_HOME` | `~/.token-shield` | Location for `telemetry.jsonl`, `slice_cache.json`, and archived logs |
| `TOKEN_SHIELD_HOST` | `cli` | Tag recorded in telemetry (`claude`, `gemini`, `copilot`, `kiro`) |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Local Ollama server URL |
| `TOKEN_SHIELD_OLLAMA_MODEL` | `qwen2.5:7b` | Local Ollama model used by `local_worker` |
| `GEMINI_API_KEY` | *(unset)* | Optional Gemini API key for fallback routing |
| `TOKEN_SHIELD_GEMINI_MODEL` | `gemini-helium` | Gemini model used on Interactions API `v1` |

---

## 7. Troubleshooting

- **`local_worker` cannot reach Ollama:** Make sure Ollama is running (`ollama serve`) and the model exists (`ollama list`). Pass `--backend gemini` with `GEMINI_API_KEY` set if Ollama is stopped.
- **Stale `UNCHANGED` cache message:** Pass `force=true` (MCP) or `--force` (CLI) to re-emit the slice.
- **Too many tokens in MCP tools list:** Keep only `token-shield` and the 1–2 MCP servers needed for the current task enabled.
- **Custom Python path on macOS/Linux:** Use the absolute interpreter path printed by `which python3` inside `.mcp.json` / `.vscode/mcp.json` / `.kiro/settings/mcp.json` (`token-shield init` fills `sys.executable` automatically).
- **Reset telemetry or cache:** Delete `~/.token-shield/telemetry.jsonl` or `~/.token-shield/slice_cache.json`.
