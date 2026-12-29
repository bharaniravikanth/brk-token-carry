# How to use brk-token-carry

A practical walkthrough for setting up `brk-token-carry` globally or inside a single repo, keeping notes across sessions, and running it with Claude Code, Gemini CLI / Antigravity, GitHub Copilot, or AWS Kiro.

If you want to run it on **Java 21, Go, Rust, Node.js, or Ruby** instead of Python, jump to **[RUNTIMES.md](RUNTIMES.md)**. For visual flow and sequence diagrams for each editor, see **[README.md §3](README.md#3-flow-and-sequence-diagrams-core--every-host)**. The agent skill file is at **[skills/brk-token-carry/SKILL.md](skills/brk-token-carry/SKILL.md)**.

## 1. What you need

- **Python 3.10+** (only stdlib is used — no `pip` dependencies to chase).
- **Optional:** [Ollama](https://ollama.com) with a small local model (`ollama pull qwen2.5:7b`) so log summaries and commit messages don't burn cloud tokens.
- **Optional cloud fallbacks:** an OpenAI-compatible URL/model, `ANTHROPIC_API_KEY` (`claude-haiku-5-5`), or `GEMINI_API_KEY` (`gemini-helium`).

## 2. Install and check the Python CLI

```bash
cd brk-token-carry
pip install -e .
python3 -m unittest discover -s tests -v
```

If you don't want an editable install in site-packages, prefix commands with `PYTHONPATH=/abs/path/to/brk-token-carry/src python3 -m brk_token_carry.cli ...`.

## 3. Global setup (one command for all 4 editors)

Always run `--dry-run` first so you see exactly which files will be touched:

```bash
brk-token-carry install-global --hosts all --runtime python --dry-run
brk-token-carry install-global --hosts all --runtime python
```

Swap `--runtime python` for `java`, `go`, `rust`, `node`, or `ruby`.

Existing files are never wiped. Before editing an existing JSON or Markdown file, `install-global` saves a copy ending in `.brk-token-carry.bak`, keeps all your other MCP servers untouched, and writes rules inside `<!-- brk-token-carry:start -->` / `<!-- brk-token-carry:end -->` markers so re-running doesn't duplicate text.

What gets updated:
- **Claude Code:** `~/.claude.json` and `~/.claude/CLAUDE.md`.
- **Gemini CLI / Antigravity:** `~/.gemini/settings.json`, `~/.gemini/GEMINI.md`, `~/.gemini/config/mcp_config.json`, and `~/.gemini/config/skills/brk-token-carry/SKILL.md`.
- **GitHub Copilot (VS Code):** `~/Library/Application Support/Code/User/mcp.json` on macOS, `~/.config/Code/User/mcp.json` on Linux, or `%APPDATA%\Code\User\mcp.json` on Windows.
- **AWS Kiro:** `~/.kiro/settings/mcp.json` (with read-only tools pre-approved), `~/.kiro/steering/brk-token-carry.md`, `~/.kiro/settings/kiroignore`, and `~/.kiro/hooks/brk-token-carry.json`.

Want only one or two? Pass `--hosts claude,kiro`.

## 4. Per-repo setup

If you prefer keeping config checked into a repository instead of your home folder:

```bash
brk-token-carry init /path/to/your-repo --hosts all --runtime python
```

Existing files are skipped unless you pass `--overwrite`.

- **Claude Code** reads `CLAUDE.md`, `.claudeignore`, and `.mcp.json` automatically. Tip: turn off MCP servers you aren't using in `~/.claude.json` because every active server sends its tool schema on every turn.
- **Gemini CLI / Antigravity** reads `GEMINI.md`, `.geminiignore`, `.agents/rules/token-saver.md`, and loads `.agents/skills/brk-token-carry/SKILL.md` only when relevant.
- **GitHub Copilot** reads `.github/copilot-instructions.md` always, language files in `.github/instructions/` only on matching globs (`*.java`, `*.ts`/`*.tsx`), and `.vscode/mcp.json`.
- **AWS Kiro** reads `.kiro/steering/core.md` always, `java.md`/`ts.md` on `fileMatch`, `handoff.md` when you type `#handoff`, `.kiroignore`, `.kiro/settings/mcp.json`, and runs `stats` on session stop via `.kiro/hooks/brk-token-carry.json`.

## 5. Carry knowledge across sessions

Your notes live in two **SQLite (`WAL + FTS5`)** files so every editor and runtime shares them without stepping on each other, and keyword search works the same with any model:
- **`repo`** (`.brk-token-carry/kb.db`) — facts about the current codebase.
- **`global`** (`~/.brk-token-carry/global_kb.db`) — habits and standards carried into every repo and editor.

Legacy `kb.json` / `global_kb.json` files migrate into SQLite automatically once. Once installed, **saving never asks for permission**: `kb_save` writes straight to SQLite, and every tool query/result is automatically recorded in the `query_log` table with secrets redacted (`BRK_TOKEN_CARRY_AUTO_PERSIST=0` turns logging off).

On every **new session**, `kb_brief` still asks before *loading* saved data (`CONFIRM_REQUIRED`), and the Comfy Token Board shows an in-page **Yes, Keep & Use / No, Clean DB** bar. Answering **No** wipes `entries` and `query_log` and runs `VACUUM` on the repo DB by default (add `--scope both` or check *Also clear global notes* to clear global rules too).

```bash
# Inspect auto-persisted query/result history
brk-token-carry kb log --root /path/to/repo --limit 25

# Interactive terminal confirmation prompt for the current session
brk-token-carry kb check --root /path/to/repo

# Non-interactive confirmation (or direct wipe)
brk-token-carry kb confirm --keep --root /path/to/repo
brk-token-carry kb confirm --clean --scope repo --root /path/to/repo
```

Reads default to `both`, merging them together.

```bash
# Optional: seed a repo once from repo_map (and local Ollama if running)
brk-token-carry kb bootstrap --root /path/to/repo

# Save a project fact tied to a source file hash
brk-token-carry kb save auth-flow "verify() checks HS256 bearer tokens in AuthMiddleware" \
  --topic auth --kind arch --scope repo --files src/auth.py --tokens-burnt 12000 --host claude

# Save a global rule you want in every future project
brk-token-carry kb save logging-rule "Use structured SLF4J key-value logs, never System.out." \
  --topic standards --kind fact --scope global --tokens-burnt 4000 --host kiro

# Start your next session (any editor, any runtime) with the short merged card
brk-token-carry kb brief --root /path/to/repo --scope both

# Using a browser chat with no MCP? Export a Markdown card and paste it once
brk-token-carry kb export --root /path/to/repo --scope both

# Search or remove notes
brk-token-carry kb recall "auth" --scope both
brk-token-carry kb delete auth-flow --scope repo
```

If `src/auth.py` gets edited later, `kb brief` and `kb recall` mark that one line `[STALE: auth.py]` and leave everything else `[FRESH]`.

## 6. Day-to-day commands

### Trim noisy builds, tests, or ffmpeg logs
```bash
brk-token-carry run --host claude -- mvn test -Dtest=PaymentServiceTest
brk-token-carry run --host gemini -- ffmpeg -i input.mp4 -c:v libx264 output.mp4
```
The full output is saved in `~/.brk-token-carry/logs/cmd_*.log` in case you need to inspect it later. Only the exit code, unique error/warning lines, and the last 20 lines come back.

### Map a repo before opening files
```bash
brk-token-carry map /path/to/repo --max-files 60
```

### Read only the lines you need
```bash
brk-token-carry slice src/brk_token_carry/compactor.py 1 80
# Run it again with no edits -> returns UNCHANGED (cached sha256=...)
# Add --force if you really want the text resent
```

### Send grunt work to a cheaper or local model
```bash
# Auto tries: ollama -> openai_compat -> anthropic -> gemini
brk-token-carry local "Summarize the root cause in 3 bullets" --file ~/.brk-token-carry/logs/cmd_latest.log

# Local only (zero cloud tokens)
brk-token-carry local "Write a short conventional commit message" --stdin --backend ollama < diff.txt

# OpenAI-compatible server (LM Studio, llama.cpp, vLLM, OpenRouter, Groq, DeepSeek, Azure AI Foundry)
export BRK_TOKEN_CARRY_OPENAI_URL="http://127.0.0.1:1234/v1"
export BRK_TOKEN_CARRY_OPENAI_MODEL="your-model-id"
brk-token-carry local "Summarize this diff" --stdin --backend openai_compat < diff.txt

# Anthropic Haiku 5.5
export ANTHROPIC_API_KEY="sk-ant-..."
brk-token-carry local "Extract unique error codes as JSON" --file app.log --backend anthropic

# Gemini Helium
export GEMINI_API_KEY="..."
brk-token-carry local "Extract unique error codes as JSON" --file app.log --backend gemini
```

### Open the Comfy-style Token Board
```bash
# Live local dashboard (auto-refreshes every 3s, zero internet needed)
brk-token-carry ui --port 8765 --budget 200000

# Or export a standalone offline HTML snapshot
brk-token-carry ui --export token-board.html
```
Shows **Tokens Available**, **Tokens Burnt**, and **Tokens Saved** per session with connected flow nodes, model budget presets (`Claude/Kiro 200K`, `Copilot 128K`, `Gemini 1M`, or custom), per-tool bars, host pills, KB health (`[FRESH]` / `[STALE]`), and a `Preview` button if you haven't logged any calls yet.

### Checkpoint a long chat & check stats
```bash
brk-token-carry handoff --out HANDOFF.md
brk-token-carry stats
brk-token-carry stats --json
```

When a thread gets bloated, fill out the short `HANDOFF.md` and start a fresh chat with only that file attached.

## 7. Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `BRK_TOKEN_CARRY_HOME` | `~/.brk-token-carry` | Folder for `global_kb.db`, `telemetry.jsonl`, `slice_cache.json`, and `logs/` |
| `BRK_TOKEN_CARRY_AUTO_PERSIST` | `1` | Auto-persist every query & result into SQLite `query_log` with secret redaction (`0` disables) |
| `BRK_TOKEN_CARRY_HOST` | `cli` | Host label logged in telemetry |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Local Ollama URL |
| `BRK_TOKEN_CARRY_OLLAMA_MODEL` | `qwen2.5:7b` | Ollama model name |
| `BRK_TOKEN_CARRY_OPENAI_URL` | *(unset)* | Base URL (ending in `/v1` or Azure AI Foundry URL) |
| `BRK_TOKEN_CARRY_OPENAI_MODEL` | *(unset)* | Model ID for `openai_compat` |
| `BRK_TOKEN_CARRY_OPENAI_API_KEY` | *(unset)* | Optional bearer key for remote endpoints |
| `ANTHROPIC_API_KEY` | *(unset)* | Key for `anthropic` backend |
| `BRK_TOKEN_CARRY_ANTHROPIC_MODEL` | `claude-haiku-5-5` | Anthropic model ID |
| `GEMINI_API_KEY` | *(unset)* | Key for `gemini` backend |
| `BRK_TOKEN_CARRY_GEMINI_MODEL` | `gemini-helium` | Gemini Interactions API model ID |

## 8. When something goes wrong

- **`local_worker` can't reach Ollama:** Start it (`ollama serve`), check `ollama list`, or pass `--backend anthropic` / `gemini` / `openai_compat`.
- **`install-global` refuses to touch a JSON file:** The existing `mcp.json` probably has comments or trailing commas. Clean it up into strict JSON and re-run.
- **Want to undo a global edit:** Rename `<file>.brk-token-carry.bak` back over `<file>`.
- **Slice cache says `UNCHANGED` when you want the lines:** Pass `--force` (CLI) or `force=true` (MCP).
- **Start telemetry fresh:** Delete `~/.brk-token-carry/telemetry.jsonl` or `~/.brk-token-carry/slice_cache.json`.
