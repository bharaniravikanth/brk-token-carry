# brk-token-carry

**Cut wasted LLM tokens across Claude Code, Gemini CLI, Antigravity, GitHub Copilot, and AWS Kiro — with zero dependencies and shared cross-session SQLite memory.**

<p align="center">
  <a href="https://github.com/bharaniravikanth/brk-token-carry/actions/workflows/ci.yml"><img src="https://github.com/bharaniravikanth/brk-token-carry/actions/workflows/ci.yml/badge.svg" alt="CI status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/MCP-2024--11--05-2f81f7" alt="MCP protocol 2024-11-05" />
  <img src="https://img.shields.io/badge/dependencies-zero-2ea043" alt="Zero external dependencies" />
  <img src="https://img.shields.io/badge/runtimes-Python%20%7C%20Java%2021%20%7C%20Go%20%7C%20Rust%20%7C%20Node%20%7C%20Ruby-6e7681" alt="6 runtimes" />
  <img src="https://img.shields.io/badge/SQLite-WAL%20%2B%20FTS5-0f766e" alt="SQLite WAL and FTS5" />
</p>

Every AI coding tool runs into the same annoying problem. You start a fresh chat, and before you even ask your real question, it burns through thousands of tokens re-reading files it saw yesterday, swallowing 500-line Maven or `cargo test` logs, and forgetting every single note you spent an hour explaining to it.

I built `brk-token-carry` to sit quietly between your editor and your repo. It works across **Claude Code**, **Gemini CLI / Antigravity**, **GitHub Copilot**, and **AWS Kiro** — and you can even export a short card for web chats that don't support MCP at all. There are no pip installs, no Maven dependencies, no npm packages, no crates, no Go modules, and no Ruby gems. Pick **Python, Java 21, Go, Rust, Node.js, or Ruby** — all six talk to the exact same files and SQLite databases on disk.

<p align="center">
  <a href="https://github.com/bharaniravikanth/brk-token-carry/releases/download/explainer-v1/brk-token-carry-explainer.mp4">
    <img src="assets/explainer-poster.png" alt="Watch the 4:28 brk-token-carry walkthrough video (1080p, voiced)" width="100%" />
  </a>
</p>

<p align="center">
  <b><a href="https://github.com/bharaniravikanth/brk-token-carry/releases/download/explainer-v1/brk-token-carry-explainer.mp4">Watch the full 4:28 voiced walkthrough (1080p MP4)</a></b> · <a href="https://github.com/bharaniravikanth/brk-token-carry/releases/tag/explainer-v1">Release notes</a><br/>
  <sub>0:00 Morning tax · 0:22 Stdio MCP · 0:37 <code>repo_map</code> · 1:01 <code>read_slice</code> · 1:29 <code>run_compact</code> · 1:48 SQLite memory · 2:19 Six runtimes · 2:45 Host configs · 3:22 Token Board &amp; Neural Filament Atlas · 3:48 <code>local_worker</code> &amp; honest math · 4:11 Wrap-up</sub>
</p>

<p align="center">
  <img src="assets/brk-token-carry-architecture.svg" alt="brk-token-carry Architecture Diagram" width="100%" />
</p>

---

## Table of contents

1. [What already exists (and why I built this anyway)](#1-what-already-exists-and-why-i-built-this-anyway)
2. [How it works under the hood](#2-how-it-works-under-the-hood)
3. [Flow and sequence diagrams (core + every host)](#3-flow-and-sequence-diagrams-core--every-host)
   - [Core end-to-end flow](#core-end-to-end-flow)
   - [Core session and auto-persist sequence](#core-session-and-auto-persist-sequence)
   - [Claude Code](#claude-code)
   - [Gemini CLI and Antigravity](#gemini-cli-and-antigravity)
   - [GitHub Copilot in VS Code](#github-copilot-in-vs-code)
   - [AWS Kiro](#aws-kiro)
   - [Web and non-MCP chats](#web-and-non-mcp-chats)
4. [Files it reads and writes on disk](#4-files-it-reads-and-writes-on-disk)
5. [Measured numbers from my laptop](#5-measured-numbers-from-my-laptop)
6. [Low-level guide for each runtime](#6-low-level-guide-for-each-runtime)
   - [Python 3.10+](#python-310)
   - [Java 21+](#java-21)
   - [Go 1.22+](#go-122)
   - [Rust 1.78+](#rust-178)
   - [Node.js 18+](#nodejs-18)
   - [Ruby 2.6+](#ruby-26)
7. [How `repo_map` parses 24+ file types (and where it falls short)](#7-how-repo_map-parses-24-file-types-and-where-it-falls-short)
8. [Setting up Claude Code, Gemini, Copilot, and Kiro](#8-setting-up-claude-code-gemini-copilot-and-kiro)
9. [Using the skill during a normal coding session](#9-using-the-skill-during-a-normal-coding-session)
10. [The Comfy-style Token Board UI](#10-the-comfy-style-token-board-ui)
11. [How `local_worker` talks to each model API](#11-how-local_worker-talks-to-each-model-api)
12. [Full tool and CLI reference](#12-full-tool-and-cli-reference)
13. [Environment variables](#13-environment-variables)
14. [Common gotchas and privacy](#14-common-gotchas-and-privacy)
15. [FAQ](#15-faq)

---

## 1. What already exists (and why I built this anyway)

If you poke around GitHub, there are already good tools that handle individual slices of token waste:

- **RTK** trims noisy shell output in Rust.
- **context-mode** parks large tool output in SQLite so the model queries small pieces.
- **token-savior / ripwire** index code with AST/Tree-sitter instead of reading whole files.
- **mcp-compressor** shrinks bulky MCP tool schemas.
- **khalilmaaouni/token-shield** *(a separate project with a similar old name)* parses Claude Code logs to estimate API-equivalent spend.

I didn't want to glue five different tools together or force a Python install inside a Java-only service. I wanted one small local setup where:

- a note saved from the **Rust** binary in Copilot shows up right away as `[FRESH]` in **Java** inside Kiro,
- editing `OrderController.java` marks just that one note as `[STALE: OrderController.java]` in **Python** inside Antigravity,
- saving happens quietly in the background without nagging you for permission every time,
- browser chats with no MCP support can still paste the exact same notes via `kb_export`,
- and boring grunt work (log summaries, commit drafts, JSON extraction) goes to local Ollama first before touching a paid API.

---

## 2. How it works under the hood

AI models don't care what language an MCP server is written in. Your editor starts a child process (`python3`, `java`, the `go` or `rust` binary, `node`, or `ruby`) and chats with it using line-delimited **JSON-RPC 2.0** over `stdin` and `stdout`.

Here is the real wire traffic when an editor connects:

```json
// 1. Editor -> Server (stdin)
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05"}}
// Server -> Editor (stdout)
{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05","capabilities":{"tools":{}},"serverInfo":{"name":"brk-token-carry","version":"1.3.0","runtime":"rust"}}}

// 2. Editor -> Server (notification — no reply expected)
{"jsonrpc":"2.0","method":"notifications/initialized"}

// 3. Editor -> Server
{"jsonrpc":"2.0","id":2,"method":"tools/list"}

// 4. Editor -> Server
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"read_slice","arguments":{"path":"src/app.py","start_line":1,"end_line":40}}}
```

Nothing goes over a network port between your editor and the MCP server — it's just local stdio pipes. Startup stays in the single- to double-digit milliseconds, and the process hangs around for the rest of your chat.

### What each moving part actually does

- **Ignore files** (`.claudeignore`, `.geminiignore`, `.copilotignore`, `.kiroignore`): Keep editors from reading `.env*`, `node_modules/`, `target/`, `build/`, `renders/`, `.mp4`, `.glb`, `.blend`, `.wav`, and `.brk-token-carry/`.
- **Slice cache (`read_slice`)**: Reads only lines `start_line..end_line` (1-indexed, inclusive), prefixes each line with its number (`42: return ok`), takes the first **12 hex chars of SHA-256** of that formatted block, and looks up `<abs_path>:<start>-<end>` in `~/.brk-token-carry/slice_cache.json`. If nothing changed (and `force` is false), you get one tiny line back:
  `UNCHANGED (cached sha256=a1b2c3d4e5f6) app.py:1-40 — reuse earlier context or pass force=true.`
- **File staleness (`kb_save` / `kb_brief` / `kb_recall`)**: When you save a note with `source_files`, it stores each file's 12-char SHA-256 hash. Next time any runtime runs `kb_brief` or `kb_recall`, it re-hashes just those files. Unchanged shows `[FRESH]`. Edited or deleted shows `[STALE: path/to/file]`. You only re-read the files that actually moved.
- **Auto-persist (`query_log`, schema v4)**: Once the skill is installed, saving never asks for permission. `kb_save` writes directly to SQLite, and every tool query and result is quietly saved to the `query_log` table with API keys and bearer tokens scrubbed to `[REDACTED]` (and long strings trimmed to 2,000 / 4,000 chars). Set `BRK_TOKEN_CARRY_AUTO_PERSIST=0` if you want logging off.
- **Per-session read check (`CONFIRM_REQUIRED`)**: Writing is automatic, but loading old saved knowledge in a **brand-new session** still checks with you once. Answer **Yes** (`kb_confirm(keep=true)`) to load it, or **No** (`kb_confirm(keep=false, scope="repo")`) to wipe both `entries` and `query_log` and run `VACUUM`.
- **Log compactor (`run_compact`)**:
  1. Runs the command (no shell when passed as separate CLI args so quotes stay intact; `/bin/sh -c` or `cmd.exe /c` when passed as a single string from MCP).
  2. Saves the full raw stdout + stderr to `~/.brk-token-carry/logs/cmd_<timestamp>.log` so nothing is thrown away.
  3. Strips ANSI color codes, progress bars (`frame=`, `Downloading`, `Progress`, `Extracting`, `12%`), and noisy JVM/Spring reflection frames (`at java.base/`, `at jdk.internal.`, `at org.springframework.aop.`, `at org.apache.catalina.`).
  4. Collapses repeated identical lines into `... (repeated N more time(s))`.
  5. Collects up to `max_errors` unique lines matching error/warning keywords (`error`, `exception`, `failed`, `fatal`, `panic`, `caused by:`, `traceback`, `warning`, `[ERROR]`, `not found`, and similar).
  6. Returns only `[exit=<code> | raw_log=<path>]`, the unique errors, and the last `tail_lines` lines (capped at 3,200 chars).
- **Session grouping (`telemetry.py`)**: Every tool call appends one line to `telemetry.jsonl`. If `BRK_TOKEN_CARRY_SESSION` is set, calls group under that exact ID. Otherwise Python, Node.js, and Ruby default to `<host>-<YYYYMMDD>`. For older events or Java/Go/Rust events without `session_id`, the UI groups consecutive events from the same host within a **30-minute gap**.
- **Token budget math**:
  - `Tokens Burnt` = sum of `sent_est_tokens` (what actually entered the chat context).
  - `Tokens Saved` = sum of `max(0, raw_est_tokens - sent_est_tokens)`.
  - `Tokens Available` = `max(0, budget - Tokens Burnt)`.
  - Estimates use a plain **`ceil(chars / 4)`** rule (`(len + 3) // 4`) so numbers stay comparable across Claude, Gemini, GPT, and local models. Always check your provider's API `usage` field for actual billing.

---

## 3. Flow and sequence diagrams (core + every host)

GitHub renders all of the Mermaid diagrams below natively. Start with the two core diagrams, then jump to whichever editor or CLI you actually use.

### Core end-to-end flow

```mermaid
flowchart LR
    U["You (prompt in editor or CLI)"] --> H["AI Host (Claude Code, Gemini/Antigravity, Copilot, Kiro)"]
    H --> IG["Ignore Files (.claudeignore / .geminiignore / .copilotignore / .kiroignore)"]
    IG -->|"blocks binaries, .env*, build/, target/, node_modules/"| MCP["MCP Server (stdio JSON-RPC 2.0)"]
    MCP --> RT["Runtime (Python, Java 21, Go, Rust, Node.js, or Ruby)"]

    RT --> RM["repo_map (symbols + line nums)"]
    RT --> RS["read_slice (SHA-256 slice cache)"]
    RT --> RC["run_compact (errors + tail)"]
    RT --> KB["SQLite KB (kb.db + global_kb.db, schema v4)"]
    RT --> LW["local_worker (Ollama -> OpenAI-compat -> Anthropic -> Gemini)"]

    KB --> EN["entries + entries_fts (BM25)"]
    KB --> SC["session_confirmations (keep or clean)"]
    KB --> QL["query_log (auto-persisted, secrets redacted)"]

    RT --> ST["Shared Local State (~/.brk-token-carry/)"]
    ST --> SL["slice_cache.json"]
    ST --> LG["logs/cmd_*.log"]
    ST --> TL["telemetry.jsonl"]
    TL --> UI["Comfy Token Board UI (brk-token-carry ui)"]
```

### Core session and auto-persist sequence

```mermaid
sequenceDiagram
    participant User
    participant Host as "AI Host"
    participant MCP as "brk-token-carry MCP"
    participant DB as "SQLite (kb.db + global_kb.db)"
    participant Worker as "local_worker"

    Host->>MCP: initialize (JSON-RPC 2.0 over stdio)
    MCP-->>Host: tools/list (11 core tools, or 12 with session_metrics)

    Host->>MCP: kb_brief(scope="both")
    MCP->>DB: check entries and session_confirmations
    alt Saved notes exist and session is new
        DB-->>MCP: unconfirmed rows found
        MCP-->>Host: CONFIRM_REQUIRED (repo + global counts, fresh/stale)
        Host->>User: "Continue with saved SQLite knowledge?"
        alt User says Yes
            User-->>Host: Yes
            Host->>MCP: kb_confirm(keep=true)
            MCP->>DB: save decision="keep" and re-hash source_files
            MCP-->>Host: FRESH and STALE brief card
        else User says No
            User-->>Host: No (clean repo DB)
            Host->>MCP: kb_confirm(keep=false, scope="repo")
            MCP->>DB: DELETE entries + query_log, run VACUUM (global kept)
            MCP-->>Host: CLEANED (db wiped)
        end
    end

    Host->>MCP: repo_map / read_slice / run_compact
    MCP-->>Host: compact output (or UNCHANGED cache hit)
    Note over MCP,DB: Automatic — no save permission prompt. Secrets scrubbed to [REDACTED].
    MCP->>DB: INSERT query_log row (skipped if AUTO_PERSIST=0)

    opt Grunt work offloaded
        Host->>MCP: local_worker(task, file_path)
        MCP->>Worker: try Ollama -> OpenAI-compat -> Anthropic -> Gemini
        Worker-->>MCP: short factual answer
        MCP-->>Host: [route=...] + answer
        MCP->>DB: INSERT query_log row
    end

    Host->>MCP: kb_save(key, summary, source_files)
    Note over MCP,DB: Writes immediately — never asks permission before saving.
    MCP->>DB: upsert entries + file_hashes + query_log
    MCP-->>Host: SAVED [repo or global]
```

---

### Claude Code

Claude Code reads `CLAUDE.md` (repo) and `~/.claude/CLAUDE.md` (managed block), respects `.claudeignore`, and spawns `brk-token-carry` from `.mcp.json` or `~/.claude.json` under `"mcpServers"`.

**Flow**

```mermaid
flowchart TD
    A["Claude Code starts"] --> B["Loads ~/.claude/CLAUDE.md managed block + repo CLAUDE.md"]
    A --> C["Applies .claudeignore (skips .env*, build/, node_modules/)"]
    A --> D["Reads ~/.claude.json or .mcp.json (key: mcpServers)"]
    D --> E["Spawns stdio runtime (e.g. Go, Rust, Python, Java, Node, Ruby)"]
    E --> F["Tool calls (kb_brief, repo_map, read_slice, run_compact, kb_save)"]
    F --> G["SQLite schema v4 (kb.db + global_kb.db + query_log)"]
    F --> H["Optional PostToolUse Bash hook prints run_compact tip"]
    F --> I["telemetry.jsonl tagged host=claude"]
```

**Sequence**

```mermaid
sequenceDiagram
    participant U as "User"
    participant C as "Claude Code"
    participant M as "brk-token-carry (host=claude)"
    participant S as "SQLite (kb.db / global_kb.db)"

    U->>C: Open repo and ask a task
    C->>C: Load CLAUDE.md rules and .claudeignore
    C->>M: initialize (from ~/.claude.json or .mcp.json)
    M-->>C: ready (11 or 12 tools)
    C->>M: kb_brief(scope="both")
    M->>S: read entries + session_confirmations
    alt Unconfirmed session
        M-->>C: CONFIRM_REQUIRED
        C->>U: Ask whether to reuse saved SQLite notes
        U-->>C: Yes
        C->>M: kb_confirm(keep=true)
        M-->>C: FRESH / STALE summary card
    end
    C->>M: repo_map(".")
    M-->>C: symbol list with line numbers
    M->>S: auto-log query_log (redacted)
    C->>M: read_slice("src/service.py", 1, 90)
    M-->>C: bounded slice with sha256
    M->>S: auto-log query_log (redacted)
    C->>M: run_compact("pytest -q")
    M-->>C: exit code + errors + tail (raw log archived)
    M->>S: auto-log query_log (redacted)
    Note over C: PostToolUse hook reminds about run_compact on raw Bash runs
    C->>M: kb_save(key, summary, source_files)
    M->>S: upsert entry + auto-log query_log (no prompt)
    M-->>C: SAVED [repo]
```

---

### Gemini CLI and Antigravity

Both Gemini CLI (`~/.gemini/settings.json`) and Antigravity (`~/.gemini/config/mcp_config.json`) share the global rules in `~/.gemini/GEMINI.md` (loaded on every turn, kept short at ~10 lines so it doesn't waste prompt tokens). Antigravity also loads the detailed workflow skill at `~/.gemini/config/skills/brk-token-carry/SKILL.md` only when a task needs it.

**Flow**

```mermaid
flowchart TD
    A["Gemini CLI or Antigravity starts"] --> B["Loads ~/.gemini/GEMINI.md (always-on rule block)"]
    A --> C["Applies .geminiignore"]
    A --> D{"Which client?"}
    D -->|"Gemini CLI"| E["Reads ~/.gemini/settings.json (mcpServers)"]
    D -->|"Antigravity"| F["Reads ~/.gemini/config/mcp_config.json (mcpServers)"]
    F --> G["Loads skills/brk-token-carry/SKILL.md on demand"]
    E --> H["Spawns stdio runtime (host=gemini)"]
    F --> H
    H --> I["Shared SQLite v4 (kb.db + global_kb.db + query_log)"]
    H --> J["telemetry.jsonl tagged host=gemini"]
    H --> K["local_worker optional fallback (gemini-helium)"]
```

**Sequence**

```mermaid
sequenceDiagram
    participant U as "User"
    participant G as "Gemini CLI / Antigravity"
    participant SK as "SKILL.md (on demand)"
    participant M as "brk-token-carry (host=gemini)"
    participant S as "SQLite (kb.db / global_kb.db)"

    U->>G: Start conversation
    G->>G: Read ~/.gemini/GEMINI.md rule block
    opt Task matches brk-token-carry skill
        G->>SK: Load ~/.gemini/config/skills/brk-token-carry/SKILL.md
    end
    G->>M: initialize (stdio JSON-RPC)
    M-->>G: ready (11 or 12 tools)
    G->>M: kb_brief(scope="both")
    M->>S: check entries and session_confirmations
    alt New session with saved notes
        M-->>G: CONFIRM_REQUIRED
        G->>U: Ask "Continue with saved knowledge?"
        U-->>G: Yes (keep) or No (clean repo)
        G->>M: kb_confirm(keep=true or false)
        M->>S: mark keep OR delete entries + query_log + VACUUM
        M-->>G: FRESH/STALE card or CLEANED
    end
    G->>M: repo_map / read_slice / run_compact
    M-->>G: compact result
    M->>S: auto-persist query_log (secrets redacted, no prompt)
    G->>M: kb_save(key, summary, scope="repo or global")
    M->>S: write directly to SQLite (no save prompt)
    M-->>G: SAVED
```

---

### GitHub Copilot in VS Code

VS Code uses a slightly different MCP JSON format than the other editors: the top-level key is **`"servers"`** (not `"mcpServers"`) and each entry includes **`"type": "stdio"`**. For rules, `.github/copilot-instructions.md` always loads, while `.github/instructions/java.instructions.md` and `ts.instructions.md` only load when you open matching files (`applyTo` globs).

**Flow**

```mermaid
flowchart TD
    A["VS Code + GitHub Copilot"] --> B["Loads .github/copilot-instructions.md (always)"]
    A --> C["Glob match on active file (applyTo)"]
    C -->|"*.java"| D["java.instructions.md (Spring / SLF4J rules)"]
    C -->|"*.ts / *.tsx"| E["ts.instructions.md (strict TS rules)"]
    A --> F["Applies .copilotignore"]
    A --> G["Reads User mcp.json or .vscode/mcp.json (key: servers, type: stdio)"]
    G --> H["Spawns stdio runtime (host=copilot)"]
    H --> I["Shared SQLite v4 (kb.db + global_kb.db + query_log)"]
    H --> J["local_worker skips retired models.github.ai -> uses Ollama / Foundry / Anthropic / Gemini"]
    H --> K["telemetry.jsonl tagged host=copilot"]
```

**Sequence**

```mermaid
sequenceDiagram
    participant U as "User"
    participant V as "VS Code Copilot Agent"
    participant M as "brk-token-carry (host=copilot)"
    participant S as "SQLite (kb.db / global_kb.db)"

    U->>V: Open OrderController.java and ask for a fix
    V->>V: Load copilot-instructions.md + java.instructions.md only
    V->>M: initialize (from servers entry, type=stdio)
    M-->>V: ready
    V->>M: kb_brief(scope="both")
    M->>S: read repo + global notes (written earlier by any host)
    alt New session
        M-->>V: CONFIRM_REQUIRED
        V->>U: Ask whether to continue with saved knowledge
        U-->>V: Yes
        V->>M: kb_confirm(keep=true)
        M-->>V: [FRESH] / [STALE: OrderController.java]
    end
    V->>M: repo_map("src/main/java")
    M-->>V: Spring annotations (@RestController, @GetMapping) + methods
    M->>S: auto-log query_log (redacted)
    V->>M: read_slice("src/main/java/OrderController.java", 1, 80)
    M-->>V: line slice + sha256 (or UNCHANGED on repeat)
    M->>S: auto-log query_log (redacted)
    V->>M: run_compact("mvn test -Dtest=OrderServiceTest")
    M-->>V: exit code + errors + tail (Spring noise stripped)
    M->>S: auto-log query_log (redacted)
    V->>M: kb_save("orders-api", "GET /orders returns JSON list", scope="repo")
    M->>S: save entry + file hash + query_log (no prompt)
    M-->>V: SAVED [repo]
```

---

### AWS Kiro

Kiro shines for low-friction workflows because its MCP config supports **`autoApprove`** and lifecycle **hooks**. Steering files also split cleanly into always-on (`core.md`), file-matched (`java.md`, `ts.md`), and manual (`#handoff`). And when a session stops, `.kiro/hooks/brk-token-carry.json` runs `stats` automatically.

**Flow**

```mermaid
flowchart TD
    A["AWS Kiro starts"] --> B["Steering: core.md / brk-token-carry.md (always)"]
    A --> C["Steering: java.md / ts.md (fileMatch)"]
    A --> D["Steering: handoff.md (manual #handoff)"]
    A --> E["Applies .kiroignore / ~/.kiro/settings/kiroignore"]
    A --> F["Reads ~/.kiro/settings/mcp.json (disabled: false, autoApprove list)"]
    F --> G["Spawns stdio runtime (host=kiro)"]
    G --> H["Auto-approved tools (kb_brief, kb_confirm, kb_save, kb_recall, kb_export, repo_map, read_slice, session_metrics, get_stats)"]
    H --> I["Shared SQLite v4 (kb.db + global_kb.db + query_log)"]
    A --> J["Session Stop hook (.kiro/hooks/brk-token-carry.json)"]
    J --> K["Runs brk-token-carry stats"]
```

**Sequence**

```mermaid
sequenceDiagram
    participant U as "User"
    participant K as "AWS Kiro"
    participant M as "brk-token-carry (host=kiro)"
    participant S as "SQLite (kb.db / global_kb.db)"
    participant HK as "Kiro Stop Hook"

    U->>K: Start coding session
    K->>K: Load always-on steering + matching fileMatch rules
    K->>M: initialize (from ~/.kiro/settings/mcp.json)
    M-->>K: ready
    K->>M: kb_brief(scope="both") [autoApprove — no popup]
    M->>S: check entries and session_confirmations
    alt New session with saved notes
        M-->>K: CONFIRM_REQUIRED
        K->>U: Ask "Continue with saved knowledge?"
        U-->>K: Yes
        K->>M: kb_confirm(keep=true) [autoApprove]
        M-->>K: FRESH / STALE summary card
    end
    K->>M: repo_map / read_slice [autoApprove]
    M-->>K: compact map or cached slice
    M->>S: auto-log query_log (redacted)
    K->>M: kb_save(key, summary) [autoApprove — no popup]
    M->>S: upsert entry + query_log immediately
    M-->>K: SAVED
    opt Long chat needs reset
        U->>K: Invoke #handoff steering
        K-->>U: <= 40-line HANDOFF.md
    end
    K->>HK: Session Stop trigger
    HK->>M: run brk-token-carry stats
    M-->>HK: cumulative tokens saved summary
```

---

### Web and non-MCP chats

If you open ChatGPT, Claude.ai, or Gemini in a browser (where local MCP stdio pipes aren't available), you don't have to re-explain your repo from scratch. Export a short Markdown card once and paste it in.

**Flow**

```mermaid
flowchart LR
    DB["SQLite (kb.db + global_kb.db)"] --> EX["brk-token-carry kb export --scope both"]
    EX --> MD["Short Markdown Knowledge Card"]
    MD --> W["Browser Chat (ChatGPT, Claude.ai, Gemini Web)"]
    W --> N["New fact discovered during chat"]
    N --> SV["brk-token-carry kb save (writes SQLite + query_log)"]
    SV --> DB
```

**Sequence**

```mermaid
sequenceDiagram
    participant U as "User"
    participant CLI as "brk-token-carry CLI"
    participant S as "SQLite (kb.db / global_kb.db)"
    participant W as "Web Chat (no MCP)"

    U->>CLI: brk-token-carry kb export --scope both
    CLI->>S: read repo + global entries and re-hash files
    CLI->>S: auto-log kb_export in query_log
    CLI-->>U: Markdown Knowledge Card (<= 2,400 chars)
    U->>W: Paste Knowledge Card once + ask question
    W-->>U: Answer with repo context already loaded
    opt Chat uncovered a new gotcha
        U->>CLI: brk-token-carry kb save new-gotcha "..." --scope repo
        CLI->>S: save entry + query_log (no permission prompt)
        CLI-->>U: SAVED [repo]
    end
```

---

## 4. Files it reads and writes on disk

Everything stays local in two folders: `<your-repo>/.brk-token-carry/` (repo-scoped) and `~/.brk-token-carry/` (overridable via `BRK_TOKEN_CARRY_HOME`).

### `<repo>/.brk-token-carry/kb.db` (and `~/.brk-token-carry/global_kb.db`)

Notes live in **SQLite (`kb.db` + `global_kb.db`, WAL mode + FTS5 search)**. Python (`sqlite3`), Node.js (`node:sqlite`), and the system `sqlite3` CLI all read the exact same `.db` file without extra drivers, and BM25 keyword search works with any model — no embeddings tied to one vendor. Any older `kb.json` or `global_kb.json` migrates once automatically.

Tables inside each `.db` file:
- `meta` — `schema_version` (`4`), `total_origin_tokens_invested`, `total_carry_forward_tokens_saved`, `migrated_from_json`.
- `entries` — `id`, `key`, `scope`, `topic`, `kind`, `summary`, `source_files_json`, `file_hashes_json`, `created_by_host`, `updated_by_host`, `updated_at`, `hits`, `tokens_burnt_origin`, `tokens_saved_total`.
- `entries_fts` — FTS5 virtual table kept in sync via insert/update/delete triggers for BM25 ranking in `kb_recall`.
- `session_confirmations` — stores each `session_id`'s answer (`keep` or `clean`) to **"Continue with saved knowledge?"**.
- `query_log` — automatically records every tool query and result (secrets redacted, truncated to 2,000 / 4,000 chars) while `brk-token-carry` is active. Set `BRK_TOKEN_CARRY_AUTO_PERSIST=0` to turn it off.

Saving never prompts you. Reading old notes in a **new** session still triggers **`CONFIRM_REQUIRED`** so you stay in charge: pick **Yes** (`kb_confirm(keep=true)`) to load them, or **No** (`kb_confirm(keep=false, scope="repo")`) to wipe both `entries` and `query_log` and run `VACUUM` (pass `scope="both"` to wipe global notes too). The Comfy Token Board UI shows the same prompt as an in-page bar.

### `~/.brk-token-carry/slice_cache.json`
```json
{
  "/abs/path/to/OrderController.java:1-60": "a1b2c3d4e5f6"
}
```

### `~/.brk-token-carry/telemetry.jsonl` (append-only, one event per line)
```json
{"ts":"2026-12-29T07:35:45Z","session_id":"claude-orders-s1","host":"claude","tool":"repo_map","route":"local","raw_chars":48060,"sent_chars":1320,"raw_est_tokens":12015,"sent_est_tokens":330,"saved_est_tokens":11685,"note":"orders-service"}
```

### `~/.brk-token-carry/ui_budget.json`
```json
{
  "default": 200000,
  "presets": { "default": 200000, "claude": 200000, "gemini": 1000000, "copilot": 128000, "kiro": 200000 }
}
```

### `~/.brk-token-carry/logs/cmd_*.log`
The full unfiltered stdout/stderr of every `run_compact` call, saved locally in case a 20-line summary isn't enough.

---

## 5. Measured numbers from my laptop

Tested on an Apple M3 Pro (18 GB RAM, macOS):

<p align="center">
  <img src="assets/brk-token-carry-comparison.svg" alt="Measured Token Reduction Comparison" width="100%" />
</p>

| Operation | Raw est. tokens | Returned est. tokens | Per-call cut |
| --- | ---: | ---: | ---: |
| `repo_map` (vs reading every indexed file) | 120,354 | 1,821 | **98.5%** |
| `read_slice` (**repeat** of unchanged 200-line file) | 2,546 | 24 | **99.1%** |
| `read_slice` (**first** read of full 200-line file) | 2,546 | 2,782 | **0%** *(line numbers add ~9%)* |
| `run_compact` (203-line repeated/progress log) | 1,309 | 24 | **98.2%** |
| `run_compact` (202-line unique test output) | 3,461 | 357 | **89.7%** |

These are single-call estimates (`ceil(chars / 4)`), not a blanket discount on your total bill. Your system prompt, chat history, MCP tool schemas, and generated code aren't shrunk by these tools. What they actually do is simple: skip re-reading files, ignore noise in long logs, and keep what you learn between sessions.

---

## 6. Low-level guide for each runtime

All six runtimes expose the **same 11 core MCP tools** (including `kb_confirm` and `query_log` auto-persist) and read/write the **same SQLite `.db` and JSONL files**. Python, Node.js, and Ruby also expose `session_metrics`, and Python serves the live `brk-token-carry ui` board (which shows sessions logged by *all six* runtimes).

| Runtime | Warm startup | Full MCP session* | Tools | Artifact | HTTPS worker | External deps |
| --- | ---: | ---: | ---: | --- | --- | --- |
| **Rust 1.78+** | 2.5 ms | 4.9 ms | 11 core | `bin/brk-token-carry` (868 KB) | `TcpStream` (HTTP) / `curl` (HTTPS) | zero crates |
| **Go 1.22+** | 4.8 ms | 16.1 ms | 11 core | `bin/brk-token-carry` (9.6 MB) | stdlib `net/http` + TLS | zero modules |
| **Java 21+** | 28.1 ms | 126.4 ms | 11 core | `brk-token-carry.jar` (42 KB) | stdlib `HttpClient` + TLS | zero jars |
| **Python 3.10+** | 61.1 ms | 68.7 ms | 12 (+ UI) | editable install | stdlib `urllib` + TLS | zero pip pkgs |
| **Node.js 18+** | 62.0 ms | 93.2 ms | 12 (+ metrics) | single `.mjs` file | stdlib `node:https` | zero npm pkgs |
| **Ruby 2.6+** | 66.8 ms | 105.3 ms | 12 (+ metrics) | single `.rb` file | stdlib `net/http` + TLS | zero gems |

*\*Full MCP session = spawn process → `initialize` → `tools/list` → `repo_map` on 14-file polyglot fixture → 2× `read_slice` (confirming `UNCHANGED` hit) → exit.*

OS-by-OS install commands for macOS, Linux, and Windows live in **[RUNTIMES.md](RUNTIMES.md)**.

---

### Python 3.10+

- **Files:** `src/brk_token_carry/` — `cli.py`, `mcp_server.py`, `repo_map.py`, `slice_cache.py`, `compactor.py`, `knowledge_store.py`, `local_worker.py`, `telemetry.py`, `dashboard.py`, `adapters.py`.
- **Under the hood:** Uses Python's real `ast.parse()` for `.py` files (methods inside classes come out grouped like `class Greeter (hello)`), regexes for 23+ other extensions, `sqlite3` (WAL + FTS5 + `query_log`), `hashlib.sha256`, `subprocess.run`, `urllib.request`, and `http.server.ThreadingHTTPServer` for the Token Board UI.
- **Install & test:**
  ```bash
  pip install -e .
  python3 -m unittest discover -s tests -v
  ```
- **Direct usage:**
  ```bash
  brk-token-carry map . --max-files 60
  brk-token-carry slice src/brk_token_carry/compactor.py 1 80
  brk-token-carry run --host claude -- pytest -q
  brk-token-carry kb save test-cmd "Run python3 -m unittest discover -s tests -v" --kind command --scope repo
  brk-token-carry kb brief --scope both
  brk-token-carry kb log --scope repo --limit 25
  brk-token-carry kb export --scope both
  brk-token-carry local "Summarize the error in 2 bullets" --file app.log --backend ollama
  brk-token-carry ui --port 8765 --budget 200000
  brk-token-carry stats
  ```
- **Python-only commands:** `init`, `install-global`, `kb bootstrap`, `kb log`, `handoff`, and `ui`.
- **MCP entry:**
  ```json
  { "command": "python3", "args": ["-m", "brk_token_carry.mcp_server"], "env": { "PYTHONPATH": "/ABS/PATH/TO/brk-token-carry/src", "BRK_TOKEN_CARRY_HOST": "claude" } }
  ```

---

### Java 21+

- **Files:** `runtimes/java/src/brktokencarry/`
  - `Json.java` — small zero-dep RFC 8259 parser/writer (since Java's stdlib doesn't include JSON).
  - `Core.java` — `repo_map` (with dedicated Spring annotation regexes like `@RestController`, `@GetMapping`, `@Service`), `read_slice` (`MessageDigest`), `run_compact` (`ProcessBuilder` + JDK/Spring reflection frame filter), `telemetry.jsonl`.
  - `KnowledgeStore.java` — SQLite schema v4 (`kb.db` / `global_kb.db`, WAL + FTS5 + `kb_confirm` + `query_log`) via system `sqlite3` CLI with hex-escaped SQL literals.
  - `LocalWorker.java` — built-in `java.net.http.HttpClient` with TLS.
  - `McpServer.java` — stdio JSON-RPC 2.0 loop.
  - `BrkTokenCarry.java` — CLI dispatcher.
- **Build (no Maven or Gradle):**
  ```bash
  ./runtimes/java/build.sh
  # Outputs runtimes/java/build/brk-token-carry.jar (42 KB)
  ```
  On Windows PowerShell:
  ```powershell
  mkdir runtimes\java\build\classes -Force
  javac --release 21 -d runtimes\java\build\classes runtimes\java\src\brktokencarry\*.java
  jar --create --file runtimes\java\build\brk-token-carry.jar --main-class brktokencarry.BrkTokenCarry -C runtimes\java\build\classes .
  ```
- **Direct usage:**
  ```bash
  JAVA_JAR=runtimes/java/build/brk-token-carry.jar
  java -jar "$JAVA_JAR" version
  java -jar "$JAVA_JAR" map /path/to/spring-app
  java -jar "$JAVA_JAR" slice src/main/java/OrderController.java 1 60
  java -jar "$JAVA_JAR" run -- mvn test -Dtest=OrderServiceTest
  java -jar "$JAVA_JAR" kb save orders-api "GET /orders returns JSON list" --scope repo --files src/main/java/OrderController.java
  java -jar "$JAVA_JAR" kb brief --scope both
  java -jar "$JAVA_JAR" stats
  ```
- **macOS Homebrew tip:** `openjdk@21` is keg-only. Add `export PATH="/opt/homebrew/opt/openjdk@21/bin:$PATH"` to `~/.zshrc`, or point your MCP config directly at `/opt/homebrew/opt/openjdk@21/bin/java`.
- **MCP entry:**
  ```json
  { "command": "/opt/homebrew/opt/openjdk@21/bin/java", "args": ["-jar", "/ABS/PATH/TO/brk-token-carry/runtimes/java/build/brk-token-carry.jar", "mcp"], "env": { "BRK_TOKEN_CARRY_HOST": "kiro" } }
  ```

---

### Go 1.22+

- **Files:** `runtimes/go/` (`go.mod` has zero `require` lines)
  - `cmd/brk-token-carry/main.go` — stdio MCP server + CLI flag parser.
  - `internal/core/core.go` — `repo_map`, `read_slice` (`crypto/sha256`), `run_compact` (`os/exec`), `telemetry.jsonl`.
  - `internal/core/kb.go` — SQLite schema v4 (`kb.db` / `global_kb.db`, WAL + FTS5 + `kb_confirm` + `query_log`) via system `sqlite3` CLI with hex-escaped SQL literals.
  - `internal/core/worker.go` — `net/http` + `crypto/tls` worker router.
- **Build:**
  ```bash
  ./runtimes/go/build.sh
  # Outputs runtimes/go/bin/brk-token-carry (~9.6 MB static binary)
  ```
  Cross-compile if you need another OS:
  ```bash
  cd runtimes/go
  GOOS=linux GOARCH=amd64 go build -o bin/brk-token-carry-linux ./cmd/brk-token-carry
  ```
- **Direct usage:**
  ```bash
  GO_BIN=runtimes/go/bin/brk-token-carry
  "$GO_BIN" map /path/to/go-service
  "$GO_BIN" run -- go test ./...
  "$GO_BIN" slice internal/server.go 1 80
  "$GO_BIN" kb save http-port "Server listens on :8080 by default" --kind arch --scope repo
  "$GO_BIN" kb recall "port"
  "$GO_BIN" stats
  ```
- **When Go fits best:** You want one static binary you can copy onto a clean box or container with zero setup.
- **MCP entry:**
  ```json
  { "command": "/ABS/PATH/TO/brk-token-carry/runtimes/go/bin/brk-token-carry", "args": ["mcp"], "env": { "BRK_TOKEN_CARRY_HOST": "claude" } }
  ```

---

### Rust 1.78+

- **Files:** `runtimes/rust/` (`Cargo.toml` has an empty `[dependencies]` section)
  - `src/json.rs` — zero-crate RFC 8259 parser/writer.
  - `src/sha256.rs` — 60-line pure FIPS 180-4 SHA-256.
  - `src/core.rs` — `repo_map`, `read_slice`, `run_compact`, `telemetry.jsonl`.
  - `src/kb.rs` — SQLite schema v4 (`kb.db` / `global_kb.db`, WAL + FTS5 + `kb_confirm` + `query_log`) via system `sqlite3` CLI with hex-escaped SQL literals.
  - `src/worker.rs` — pure `std::net::TcpStream` HTTP client for Ollama / local servers, plus OS `curl` for `https://` APIs (because Rust's `std` doesn't bundle TLS).
  - `src/main.rs` — stdio MCP loop + CLI.
- **Build (offline, ~5 seconds):**
  ```bash
  ./runtimes/rust/build.sh
  # Uses `cargo build --release` (or falls back to `rustc --edition=2021 -O`)
  # Outputs runtimes/rust/bin/brk-token-carry (~868 KB native binary)
  ```
- **Direct usage:**
  ```bash
  RS_BIN=runtimes/rust/bin/brk-token-carry
  "$RS_BIN" map /path/to/rust-crate
  "$RS_BIN" run -- cargo test
  "$RS_BIN" slice src/lib.rs 1 100
  "$RS_BIN" kb save err-style "Use RFC 7807 ProblemDetail for HTTP errors" --scope global --tokens-burnt 4000
  "$RS_BIN" kb brief --scope both
  "$RS_BIN" stats
  ```
- **When Rust fits best:** Smallest binary (868 KB) and fastest measured startup (~2.5 ms warm, ~4.9 ms full MCP session).
- **MCP entry:**
  ```json
  { "command": "/ABS/PATH/TO/brk-token-carry/runtimes/rust/bin/brk-token-carry", "args": ["mcp"], "env": { "BRK_TOKEN_CARRY_HOST": "copilot" } }
  ```

---

### Node.js 18+

- **File:** `runtimes/node/brk-token-carry.mjs` — one ES module, zero `npm install`, no build step. Uses `node:fs`, `node:crypto`, `node:sqlite` (`DatabaseSync`), `node:child_process`, `node:http`, `node:https`, and `node:readline`.
- **Includes:** All 11 core tools **plus `session_metrics`** and the full 24+ extension `repo_map`.
- **Direct usage:**
  ```bash
  node runtimes/node/brk-token-carry.mjs version
  node runtimes/node/brk-token-carry.mjs map .
  node runtimes/node/brk-token-carry.mjs run -- npm test
  node runtimes/node/brk-token-carry.mjs slice src/index.ts 1 80
  node runtimes/node/brk-token-carry.mjs kb save auth-note "JWT middleware runs before routes" --files src/auth.ts
  node runtimes/node/brk-token-carry.mjs metrics --budget 128000
  node runtimes/node/brk-token-carry.mjs stats
  ```
- **MCP entry:**
  ```json
  { "command": "node", "args": ["/ABS/PATH/TO/brk-token-carry/runtimes/node/brk-token-carry.mjs", "mcp"], "env": { "BRK_TOKEN_CARRY_HOST": "copilot" } }
  ```

---

### Ruby 2.6+

- **File:** `runtimes/ruby/brk_token_carry.rb` — one file, zero gems, written to run cleanly even on stock macOS Ruby 2.6 (`json`, `digest`, `net/http`, `open3`, `pathname`, `time`).
- **Includes:** All 11 core tools **plus `session_metrics`**, SQLite (`sqlite3` CLI), and the full 24+ extension `repo_map`.
- **Direct usage:**
  ```bash
  ruby runtimes/ruby/brk_token_carry.rb version
  ruby runtimes/ruby/brk_token_carry.rb map .
  ruby runtimes/ruby/brk_token_carry.rb run -- bundle exec rspec
  ruby runtimes/ruby/brk_token_carry.rb slice app/models/order.rb 1 80
  ruby runtimes/ruby/brk_token_carry.rb kb brief --scope both
  ruby runtimes/ruby/brk_token_carry.rb metrics --budget 200000
  ruby runtimes/ruby/brk_token_carry.rb stats
  ```
- **MCP entry:**
  ```json
  { "command": "ruby", "args": ["/ABS/PATH/TO/brk-token-carry/runtimes/ruby/brk_token_carry.rb", "mcp"], "env": { "BRK_TOKEN_CARRY_HOST": "claude" } }
  ```

---

## 7. How `repo_map` parses 24+ file types (and where it falls short)

To stay free of native Tree-sitter bindings, `repo_map` uses Python's real `ast.parse` for `.py` files and targeted single-line regexes for everything else:

| Language family | Extensions | What gets extracted |
| --- | --- | --- |
| **Python** | `.py` | Top-level `class` (+ up to 8 method names) and `def` / `async def` via AST |
| **JS / TS / SFC** | `.js`, `.jsx`, `.mjs`, `.cjs`, `.ts`, `.tsx`, `.mts`, `.cts`, `.vue`, `.svelte` | `class`, `function`, `interface`, `type`, arrow `const foo = (...) =>` |
| **Java** | `.java` | `@RestController`, `@Service`, `@GetMapping`/`@PostMapping`/etc., `class`/`interface`/`enum`/`record`, methods |
| **Kotlin / Scala** | `.kt`, `.scala` | `class`, `interface`, `object`, `trait`, `fun` / `def` |
| **Go** | `.go` | `func`, receiver methods `func (s *S) Name()`, `type Name struct/interface` |
| **Rust** | `.rs` | `fn`, `async fn`, `struct`, `enum`, `trait`, `impl` (incl. `pub` / `pub(crate)`) |
| **C#** | `.cs` | `namespace`, `class`, `interface`, `struct`, `enum`, `record` |
| **Ruby** | `.rb` | `module`, `class`, `def` |
| **PHP** | `.php` | `class`, `interface`, `trait`, `enum`, `function` |
| **Swift / Dart** | `.swift`, `.dart` | `class`, `struct`, `enum`, `protocol`/`mixin`, `actor`, `extension`, `func` |
| **Elixir / Lua / Shell** | `.ex`, `.exs`, `.lua`, `.sh`, `.bash`, `.zsh` | `defmodule`, `def`/`defp`, `function`, `foo() {` |
| **SQL** | `.sql` | `CREATE [OR REPLACE] TABLE / VIEW / FUNCTION / PROCEDURE / INDEX / TRIGGER` |
| **Terraform** | `.tf` | `resource "type" "name"`, `data`, `module`, `variable`, `output` |
| **C / C++** | `.c`, `.cc`, `.cpp`, `.cxx`, `.h`, `.hpp` | `class`, `struct`, `enum`, top-level function definitions |

Skipped directories: `.git`, `node_modules`, `.venv`, `venv`, `__pycache__`, `dist`, `build`, `target`, `.next`, `.cache`, `renders`, `out`, `coverage`, `vendor`, `Pods`, `.dart_tool`, `.terraform`, `.brk-token-carry`, and dot-directories. Default limits: `max_files=80`, `max_symbols_per_file=20`.

**Where it falls short:** Regex scanning is line-based. Multi-line signatures or heavy macros can slip past it. When a file looks tricky, follow `repo_map`'s line numbers with `read_slice`.

*(Python, Node.js, and Ruby cover all 24+ extensions above. Java, Go, and Rust cover `.py`, `.js/.ts`, `.java`, `.kt`, `.go`, `.rs`, and `.c/.cpp/.h`.)*

---

## 8. Setting up Claude Code, Gemini, Copilot, and Kiro

### Automated setup (recommended)
Run `--dry-run` first so you can see every file it plans to touch. Existing JSON and Markdown files are backed up to `<file>.brk-token-carry.bak`, and your other MCP servers stay untouched.

```bash
# Global (applies to every repo on your machine)
brk-token-carry install-global --hosts all --runtime rust --dry-run
brk-token-carry install-global --hosts all --runtime rust    # python | java | go | rust | node | ruby

# Mix runtimes per editor if you prefer
brk-token-carry install-global --hosts kiro --runtime java
brk-token-carry install-global --hosts claude --runtime go
brk-token-carry install-global --hosts copilot --runtime node

# Or keep configs strictly inside one repo
brk-token-carry init /path/to/repo --hosts all --runtime python
```

### Exact config paths and top-level JSON keys

| Host | Global MCP file | Repo MCP file | JSON key | Rules / ignore / skill |
| --- | --- | --- | --- | --- |
| **Claude Code** | `~/.claude.json` | `.mcp.json` | `mcpServers` | `~/.claude/CLAUDE.md` (managed block), `.claudeignore` |
| **Gemini CLI** | `~/.gemini/settings.json` | `.gemini/settings.json` | `mcpServers` | `~/.gemini/GEMINI.md`, `.geminiignore` |
| **Antigravity** | `~/.gemini/config/mcp_config.json` | `.agents/mcp.gemini.example.json` | `mcpServers` | `~/.gemini/config/skills/brk-token-carry/SKILL.md` |
| **GitHub Copilot (VS Code)** | `~/Library/Application Support/Code/User/mcp.json` *(macOS)* · `~/.config/Code/User/mcp.json` *(Linux)* · `%APPDATA%\Code\User\mcp.json` *(Win)* | `.vscode/mcp.json` | `servers` *(+ `"type":"stdio"`)* | `.github/copilot-instructions.md`, `.github/instructions/*.instructions.md` (`applyTo`), `.copilotignore` |
| **AWS Kiro** | `~/.kiro/settings/mcp.json` | `.kiro/settings/mcp.json` | `mcpServers` *(+ `disabled`, `autoApprove`)* | `~/.kiro/steering/brk-token-carry.md`, `~/.kiro/settings/kiroignore`, `~/.kiro/hooks/brk-token-carry.json` |

*(Java, Go, and Rust expose 11 tools instead of 12, so Kiro simply ignores `session_metrics` in `autoApprove` if you pick one of those runtimes.)*

---

## 9. Using the skill during a normal coding session

The agent-readable workflow lives at **[skills/brk-token-carry/SKILL.md](skills/brk-token-carry/SKILL.md)**. Here is how a typical session plays out:

1. **First turn:** The assistant calls `kb_brief(scope="both")`. If it sees saved notes in a new session, it asks once whether to continue with them (`kb_confirm(keep=true)`) or wipe the repo DB (`kb_confirm(keep=false, scope="repo")`). Once confirmed, `[FRESH]` lines stay unread; only `[STALE: ...]` files get re-opened.
2. **Exploring an unfamiliar folder:** Call `repo_map("src")` instead of opening 15 files. Jump straight to the one file and line range that matters.
3. **Reading code:** Call `read_slice("src/auth.py", 40, 120)`. Ask again before editing and it replies `UNCHANGED` (~24 tokens instead of hundreds).
4. **Running builds or tests:** Run `run_compact("mvn test -Dtest=OrderServiceTest")` or `run_compact("cargo test")`. Full logs stay under `~/.brk-token-carry/logs/`; only exit code, unique errors, and the tail return.
5. **Tedious small tasks:** Call `local_worker(task="Write a short commit message", file_path="diff.txt")` — hits local Ollama first (zero cloud tokens).
6. **Saving what you learned:** `kb_save(...)` writes immediately without asking permission, and every tool call + output auto-logs to `query_log` with secrets scrubbed. Tomorrow's chat in *any* editor skips re-discovering that fact.
7. **Browser chat with no MCP:** Run `brk-token-carry kb export --scope both` and paste the short card once.
8. **Long thread getting bloated:** Run `brk-token-carry handoff`, fill in the ≤40-line `HANDOFF.md`, and start a fresh chat with only that file attached.

---

## 10. The Comfy-style Token Board UI

`src/brk_token_carry/dashboard.py` serves a zero-dependency local web page (`http.server.ThreadingHTTPServer`) with no CDN fonts, no JS bundles, and full offline support.

```bash
# Live board (polls /api/dashboard every 3s)
brk-token-carry ui --port 8765 --budget 200000

# Standalone offline HTML snapshot (no server needed)
brk-token-carry ui --export token-board.html
```

Four connected nodes sit on a charcoal dotted canvas:
- **01 · Tokens Available** — `budget − burnt` with `% left` and presets (`Claude / Kiro 200K`, `Copilot 128K`, `Gemini 1M`, or a custom value saved in `~/.brk-token-carry/ui_budget.json`).
- **02 · Tokens Burnt** — total tokens sent into context for the selected session.
- **03 · Tokens Saved** — estimated tokens avoided versus raw input size.
- **04 · Persistent KB** — repo + global note counts, total `query_log` rows logged, and `[FRESH]` / `[STALE]` health.

Below the nodes you get **Savings by Tool** bars, **Hosts & Runtimes** pills, the **Session Activity** table, and an interactive **SQLite Data Explorer** (also reachable by clicking the **04 · Persistent KB** card). Click any database (`kb.db` / `global_kb.db`), SQLite table (`entries`, `query_log`, `session_confirmations`, `meta`), health/kind/tool bar, topic chip, or row to filter and open the slide-over **Detail Inspector Drawer** with full text, copy buttons, tracked SHA-256 file status, and raw JSON.

Local HTTP endpoints served by `brk-token-carry ui`:
- `GET /` — the dashboard HTML.
- `GET /api/dashboard?session=<id|all>&budget=<int>` — live JSON snapshot.
- `GET /api/kb/explorer?scope=<repo|global|both>&limit=<int>` — read-only SQLite explorer snapshot for all tables.
- `POST /api/budget` with `{"budget": 200000}` — saves the default budget to `~/.brk-token-carry/ui_budget.json`.

Inside chat (Python, Node.js, or Ruby MCP), call `session_metrics(budget=200000, session_id="all")` to get the same Available / Burnt / Saved summary without leaving your editor.

---

## 11. How `local_worker` talks to each model API

When `backend="auto"`, every runtime tries these in order and falls through on connection errors or missing env vars:

1. **`ollama`** → `POST $OLLAMA_HOST/api/generate` (default `http://127.0.0.1:11434`, model `qwen2.5:7b`). Zero cloud tokens.
2. **`openai_compat`** → `POST $BRK_TOKEN_CARRY_OPENAI_URL/chat/completions` with optional `Authorization: Bearer $BRK_TOKEN_CARRY_OPENAI_API_KEY`. Works with LM Studio, llama.cpp, vLLM, OpenRouter, Groq, DeepSeek, OpenAI, and Azure AI Foundry.
3. **`anthropic`** → `POST https://api.anthropic.com/v1/messages` (`x-api-key`, `anthropic-version: 2023-06-01`, default `claude-haiku-5-5`).
4. **`gemini`** → `POST https://generativelanguage.googleapis.com/v1/interactions` (`x-goog-api-key`, default `gemini-helium`).

*Note for GitHub Copilot users:* GitHub retired `models.github.ai` on July 30, 2026. Connect Copilot to `brk-token-carry` via MCP and point `local_worker` at Ollama, Azure AI Foundry (`openai_compat`), Anthropic, or Gemini.

Inputs longer than 40,000 characters are trimmed before sending to the worker model.

---

## 12. Full tool and CLI reference

| MCP tool | Arguments (defaults) | CLI equivalent |
| --- | --- | --- |
| `kb_brief` | `root="."`, `scope="both"`, `max_chars=1800`, `require_confirm=true` | `brk-token-carry kb brief [--root .] [--scope both] [--skip-confirm]` |
| `kb_confirm` | `keep`*, `scope="repo"`, `root="."` | `brk-token-carry kb confirm --keep \| --clean [--scope repo\|global\|both]` |
| `kb_save` | `key`*, `summary`*, `topic="general"`, `kind="fact"`, `scope="repo"`, `source_files=[]`, `tokens_burnt=0`, `root="."` | `brk-token-carry kb save <key> "<sum>" [--scope repo\|global] [--files a,b]` |
| `kb_recall` | `query=""`, `topic=""`, `kind=""`, `scope="both"`, `max_items=12`, `root="."` | `brk-token-carry kb recall [query] [--topic T] [--kind K]` |
| `kb_export` | `root="."`, `scope="both"`, `max_chars=2400` | `brk-token-carry kb export [--scope both]` |
| `kb_delete` | `key_or_id`*, `scope="repo"`, `root="."` | `brk-token-carry kb delete <key_or_id> [--scope repo\|global\|both]` |
| `run_compact` | `command`*, `cwd`, `max_errors=20`, `tail_lines=20` | `brk-token-carry run [--cwd D] -- <cmd...>` |
| `repo_map` | `root="."`, `max_files=80` | `brk-token-carry map [dir] [--max-files 80]` |
| `read_slice` | `path`*, `start_line=1`, `end_line=120`, `force=false` | `brk-token-carry slice <file> [start] [end] [--force]` |
| `local_worker` | `task`*, `text`, `file_path`, `backend="auto"` | `brk-token-carry local "<task>" [--text T \| --file P \| --stdin] [--backend B]` |
| `session_metrics` *(Py/Node/Ruby)* | `root="."`, `session_id="all"`, `budget=200000` | `metrics` *(Node/Ruby)* or `brk-token-carry ui` *(Python)* |
| `get_stats` | *(none)* | `brk-token-carry stats [--json]` |

*\*required parameter.* Extra Python-only CLI commands: `init`, `install-global`, `kb bootstrap`, `kb log`, `handoff`, `ui`.

---

## 13. Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `BRK_TOKEN_CARRY_HOME` | `~/.brk-token-carry` | Folder for `global_kb.db`, `slice_cache.json`, `telemetry.jsonl`, `ui_budget.json`, and `logs/` |
| `BRK_TOKEN_CARRY_AUTO_PERSIST` | `1` | Auto-save every query & result into SQLite `query_log` with secret redaction (`0`/`false`/`no`/`off` disables) |
| `BRK_TOKEN_CARRY_BUDGET` | *(auto)* | Optional token budget override (`1048576`, `200k`, `1m`). Otherwise reads `CLAUDE_CODE_MAX_CONTEXT_TOKENS` / `ANTHROPIC_MODEL` `[1m]`, saved `ui_budget.json`, or detects Antigravity/Gemini (`1,048,576`), Claude Code/Kiro (`200,000`), and VS Code Copilot (`128,000`) |
| `BRK_TOKEN_CARRY_HOST` | `cli` *(or `<rt>-cli`)* | Host tag written into telemetry |
| `BRK_TOKEN_CARRY_SESSION` | `<host>-<YYYYMMDD>` | Optional explicit session ID to group calls in the Token Board UI |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Local Ollama URL |
| `BRK_TOKEN_CARRY_OLLAMA_MODEL` | `qwen2.5:7b` | Ollama model name |
| `BRK_TOKEN_CARRY_OPENAI_URL` | *(unset)* | Base URL for any OpenAI-compatible `/chat/completions` endpoint |
| `BRK_TOKEN_CARRY_OPENAI_MODEL` | *(unset)* | Model ID for `openai_compat` |
| `BRK_TOKEN_CARRY_OPENAI_API_KEY` | *(unset)* | Optional bearer key for remote OpenAI-compatible APIs |
| `ANTHROPIC_API_KEY` | *(unset)* | Key for `anthropic` backend |
| `BRK_TOKEN_CARRY_ANTHROPIC_MODEL` | `claude-haiku-5-5` | Anthropic model ID |
| `GEMINI_API_KEY` | *(unset)* | Key for `gemini` backend |
| `BRK_TOKEN_CARRY_GEMINI_MODEL` | `gemini-helium` | Gemini model on Interactions API `v1` |

---

## 14. Common gotchas and privacy

- **Undo a global install:** Every modified file has a `<file>.brk-token-carry.bak` sibling. Move it back to revert.
- **Invalid JSON error during `install-global`:** Strict JSON is required — remove comments or trailing commas in existing `mcp.json` files first.
- **Homebrew `node` crashes with `libllhttp` mismatch after installing `rust`:** Run `brew upgrade node` so Node relinks against the newer `llhttp`.
- **Rust HTTPS fails:** Check that `curl` is on `PATH` (only needed for `https://` fallback APIs; local Ollama doesn't need it).
- **`UNCHANGED` when you actually want the code again:** Pass `force=true` (MCP) or `--force` (CLI).
- **Reset local state:** Run `brk-token-carry kb clean --scope both`, or delete `~/.brk-token-carry/telemetry.jsonl` / `slice_cache.json`.
- **Privacy:** Everything lives on your machine. No phone-home analytics, no background uploads. Cloud APIs are only called if you configure keys and hit a `local_worker` fallback route, and keys matched by the redactor never land in `query_log`.

## 15. FAQ

### How do I reduce Claude Code, Copilot, Gemini CLI, or AWS Kiro token usage without changing models?
Block noisy folders with ignore files (`.claudeignore`, `.copilotignore`, `.geminiignore`, `.kiroignore`), map directories with `repo_map` instead of opening full files, read only bounded ranges with `read_slice`, wrap long builds/tests in `run_compact`, and carry forward verified project notes across sessions in SQLite (`kb.db` + `global_kb.db`).

### Can I share project memory between different editors and runtimes?
Yes. All six runtimes (Python, Java 21, Go, Rust, Node.js, and Ruby) read and write the exact same SQLite schema v4 files (`.brk-token-carry/kb.db` and `~/.brk-token-carry/global_kb.db`), `slice_cache.json`, and `telemetry.jsonl`. A note saved from Rust inside Copilot appears right away as `[FRESH]` in Java inside Kiro or Python inside Antigravity.

### Does `brk-token-carry` require Python if I only use Java, Go, Rust, Node.js, or Ruby?
Only the setup helpers (`init`, `install-global`), `kb bootstrap`, `kb log`, `handoff`, and the live `brk-token-carry ui` web board use Python. The MCP server and CLI tools run standalone in Java 21+, Go 1.22+, Rust 1.78+, Node.js 18+, or Ruby 2.6+ with zero external packages.

### Does it send my code or notes to the cloud?
No. Everything lives on your machine under `<repo>/.brk-token-carry/` and `~/.brk-token-carry/`. Cloud APIs are only contacted when you explicitly call `local_worker` and have no local Ollama server running (with `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, or `BRK_TOKEN_CARRY_OPENAI_URL` configured).

### How do I turn off automatic SQLite query logging?
Set `BRK_TOKEN_CARRY_AUTO_PERSIST=0` in your editor's MCP `env` block or shell environment. When enabled (the default), known API key formats and bearer tokens are scrubbed to `[REDACTED]` before writing to `query_log`.

## License

MIT — see [LICENSE](LICENSE). Further reading: **[HOW_TO_USE.md](HOW_TO_USE.md)** · **[RUNTIMES.md](RUNTIMES.md)** · **[CONTRIBUTING.md](CONTRIBUTING.md)** · **[SECURITY.md](SECURITY.md)** · **[skills/brk-token-carry/SKILL.md](skills/brk-token-carry/SKILL.md)** · **[llms.txt](llms.txt)**.
