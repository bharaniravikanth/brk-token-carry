# brk-token-carry

Every AI coding assistant has the same annoying habit: you open a fresh session and it immediately burns thousands of tokens re-reading files it already saw yesterday, dumping 500-line Maven or `cargo test` logs into the prompt, and forgetting every note you spent an hour teaching it.

I built `brk-token-carry` as a tiny local tool that sits between your AI editor and your repo. It works across **Claude Code**, **Gemini CLI / Antigravity**, **GitHub Copilot**, and **AWS Kiro**. There are no pip packages to install, no Maven downloads, no npm modules, no Rust crates, no Go dependencies, and no Ruby gems. You can run it in **Python, Java 21, Go, Rust, Node.js, or Ruby** — and all six share the exact same files on disk.

<p align="center">
  <img src="assets/brk-token-carry-architecture.svg" alt="brk-token-carry Architecture Diagram" width="100%" />
</p>

---

## Table of contents

1. [What already exists (and why I built this anyway)](#1-what-already-exists-and-why-i-built-this-anyway)
2. [How it works under the hood](#2-how-it-works-under-the-hood)
3. [Files it reads and writes on disk](#3-files-it-reads-and-writes-on-disk)
4. [Measured numbers from my machine](#4-measured-numbers-from-my-machine)
5. [Low-level guide for each runtime](#5-low-level-guide-for-each-runtime)
   - [Python 3.10+](#python-310)
   - [Java 21+](#java-21)
   - [Go 1.22+](#go-122)
   - [Rust 1.78+](#rust-178)
   - [Node.js 18+](#nodejs-18)
   - [Ruby 2.6+](#ruby-26)
6. [How `repo_map` parses 24+ file types (and its limits)](#6-how-repo_map-parses-24-file-types-and-its-limits)
7. [Setting up Claude Code, Gemini, Copilot, and Kiro](#7-setting-up-claude-code-gemini-copilot-and-kiro)
8. [Using the skill in a real coding session](#8-using-the-skill-in-a-real-coding-session)
9. [Using the Comfy-style Token Board UI](#9-using-the-comfy-style-token-board-ui)
10. [How `local_worker` talks to each model API](#10-how-local_worker-talks-to-each-model-api)
11. [Full tool & CLI reference](#11-full-tool--cli-reference)
12. [Environment variables](#12-environment-variables)
13. [Common gotchas & privacy](#13-common-gotchas--privacy)

---

## 1. What already exists (and why I built this anyway)

If you search GitHub, you'll find solid tools that each solve one piece of token waste:

- **RTK** filters noisy shell output in Rust.
- **context-mode** stores big tool output in SQLite so the model queries slices.
- **token-savior / ripwire** index code with AST/Tree-sitter instead of reading whole files.
- **mcp-compressor** shrinks bloated MCP tool schemas.
- **khalilmaaouni/token-shield** *(same name, different tool)* reads Claude Code logs to report API-equivalent spend.

I didn't want five separate tools or a Python dependency in a Java-only project. I wanted one small local contract where:

- a note saved from the **Rust** binary in Copilot shows up as `[FRESH]` in **Java** inside Kiro,
- editing `OrderController.java` flags just that one note as `[STALE: OrderController.java]` in **Python** inside Antigravity,
- any web chat without MCP can still reuse those notes via `kb_export`,
- and noisy grunt work (log summaries, commit drafts, JSON extraction) can go to local Ollama before touching a paid API.

---

## 2. How it works under the hood

AI models don't know or care what language an MCP server is written in. Your editor spawns a child process (`python3`, `java`, `go` binary, `rust` binary, `node`, or `ruby`) and sends newline-delimited **JSON-RPC 2.0** messages over `stdin` / `stdout`.

Here is the actual wire sequence when an editor connects:

```json
// 1. Editor -> Server (stdin)
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05"}}
// Server -> Editor (stdout)
{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05","capabilities":{"tools":{}},"serverInfo":{"name":"brk-token-carry","version":"1.3.0","runtime":"rust"}}}

// 2. Editor -> Server (notification — no response expected)
{"jsonrpc":"2.0","method":"notifications/initialized"}

// 3. Editor -> Server
{"jsonrpc":"2.0","id":2,"method":"tools/list"}

// 4. Editor -> Server
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"read_slice","arguments":{"path":"src/app.py","start_line":1,"end_line":40}}}
```

Because nothing is sent over a network port between your editor and the server (only pipes), cold start stays in the single- to double-digit milliseconds, and the process stays alive for the rest of your chat.

### What each core mechanism actually does

- **Ignore gate** (`.claudeignore`, `.geminiignore`, `.copilotignore`, `.kiroignore`): Stops editors from reading `.env*`, `node_modules/`, `target/`, `build/`, `renders/`, `.mp4`, `.glb`, `.blend`, `.wav`, and `.brk-token-carry/`.
- **Slice cache (`read_slice`)**: Reads only lines `start_line..end_line` (1-indexed, inclusive), prefixes each line with its line number (`42: return ok`), computes the first **12 hex chars of SHA-256** of that formatted slice, and checks `~/.brk-token-carry/slice_cache.json` under key `<abs_path>:<start>-<end>`. If the hash matches (and `force` is false), it returns one short line:
  `UNCHANGED (cached sha256=a1b2c3d4e5f6) app.py:1-40 — reuse earlier context or pass force=true.`
- **Knowledge staleness (`kb_save` / `kb_brief` / `kb_recall`)**: When you save a note with `source_files`, the tool records each file's current 12-char SHA-256 hash in `file_hashes`. Next time any runtime runs `kb_brief` or `kb_recall`, it re-hashes only those referenced files. Unchanged → `[FRESH]`. Changed or deleted → `[STALE: path/to/file]`. You only re-read what actually moved.
- **Log compactor (`run_compact`)**:
  1. Runs the command (without a shell when passed as multiple CLI arguments so quotes aren't stripped; uses `/bin/sh -c` or `cmd.exe /c` when passed a single string from MCP).
  2. Writes the complete raw stdout + stderr to `~/.brk-token-carry/logs/cmd_<timestamp>.log` so nothing is ever lost.
  3. Strips ANSI color escape codes (`\x1b[...m`), drops progress lines (`frame=`, `Downloading`, `Progress`, `Extracting`, `12%`) and noisy JVM/Spring reflection frames (`at java.base/`, `at jdk.internal.`, `at org.springframework.aop.`, `at org.apache.catalina.`).
  4. Collapses identical consecutive lines into `... (repeated N more time(s))`.
  5. Collects up to `max_errors` unique lines matching error/warning patterns (`error`, `exception`, `failed`, `fatal`, `panic`, `caused by:`, `traceback`, `warning`, `[ERROR]`, `not found`, etc.).
  6. Returns only `[exit=<code> | raw_log=<path>]`, the unique error lines, and the last `tail_lines` lines (hard-capped at 3,200 chars).
- **Session bucketing (`telemetry.py`)**: Every tool call appends one JSON line to `telemetry.jsonl`. When `BRK_TOKEN_CARRY_SESSION` is set, calls group under that exact ID. Otherwise Python/Node/Ruby default to `<host>-<YYYYMMDD>`. For older events (or Java/Go/Rust events without `session_id`), the UI groups consecutive events from the same host within a **30-minute inactivity gap** into one session.
- **Token budget math**:
  - `Tokens Burnt` = sum of `sent_est_tokens` (what actually entered the model context).
  - `Tokens Saved` = sum of `max(0, raw_est_tokens - sent_est_tokens)`.
  - `Tokens Available` = `max(0, budget - Tokens Burnt)`.
  - All estimates use a simple **`ceil(chars / 4)`** heuristic (`(len + 3) // 4`) so counts stay comparable across Claude, Gemini, GPT, and local tokenizers. Always trust your provider's API `usage` block for billing.

---

## 3. Files it reads and writes on disk

Everything lives locally in two folders: `<your-repo>/.brk-token-carry/` (project-scoped) and `~/.brk-token-carry/` (overridable with `BRK_TOKEN_CARRY_HOME`).

### `<repo>/.brk-token-carry/kb.db` (and `~/.brk-token-carry/global_kb.db`)

Knowledge sits inside **SQLite (`kb.db` + `global_kb.db`, WAL mode + FTS5 search)**. I picked SQLite because Python (`sqlite3`), Node.js (`node:sqlite`), and the system `sqlite3` CLI all read the exact same `.db` file without extra drivers, and keyword BM25 search doesn't tie your notes to one model's embedding format. Any older `kb.json` / `global_kb.json` imports automatically once.

Tables inside each `.db` file:
- `meta` — `schema_version` (`4`), `total_origin_tokens_invested`, `total_carry_forward_tokens_saved`, `migrated_from_json`.
- `entries` — `id`, `key`, `scope`, `topic`, `kind`, `summary`, `source_files_json`, `file_hashes_json`, `created_by_host`, `updated_by_host`, `updated_at`, `hits`, `tokens_burnt_origin`, `tokens_saved_total`.
- `entries_fts` — FTS5 virtual table kept in sync via insert/update/delete triggers for BM25 ranking in `kb_recall`.
- `session_confirmations` — stores each `session_id`'s answer (`keep` or `clean`) to **"Continue with saved knowledge?"**.
- `query_log` — automatically records every tool query and result (secrets redacted, truncated to 2,000 / 4,000 chars) whenever `brk-token-carry` is active — no save permission prompt needed. Set `BRK_TOKEN_CARRY_AUTO_PERSIST=0` to turn it off.

Saving never asks for permission. Reading saved notes in a **new** session still triggers **`CONFIRM_REQUIRED`** so you stay in control: choose **Yes** (`kb_confirm(keep=true)`) to load them, or **No** (`kb_confirm(keep=false, scope="repo")`) to wipe both `entries` and `query_log` and run `VACUUM` (pass `scope="both"` to wipe global notes too). In the Comfy Token Board UI, the same confirmation appears as an in-page banner/modal.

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
Unfiltered combined stdout/stderr of every `run_compact` call, kept so you can inspect the full trace when a 20-line summary isn't enough.

---

## 4. Measured numbers from my machine

Tested on an Apple M3 Pro (18 GB RAM, macOS):

<p align="center">
  <img src="assets/brk-token-carry-comparison.svg" alt="Measured Token Reduction Comparison" width="100%" />
</p>

| Operation | Raw est. tokens | Returned est. tokens | Cut |
| --- | ---: | ---: | ---: |
| `repo_map` (on this repo) | 12,015 | 330 | **97.3%** |
| `read_slice` repeat (200-line file) | 423 | 24 | **94.3%** |
| `run_compact` (203-line noisy log) | 706 | 40 | **94.3%** |

A plain warning on "95% reduction": no middleware shrinks a one-line question or a final generated patch by 95%. You only see 90–97% savings on discovery, repeat reads, build logs, and grunt-work tasks delegated to a local model.

---

## 5. Low-level guide for each runtime

All six runtimes implement the **same 11 core MCP tools** (including `kb_confirm`) and share the **same SQLite `.db` and JSONL files**. Three of them (Python, Node.js, Ruby) also expose `session_metrics`, and Python serves the live Comfy-style `brk-token-carry ui` dashboard (which reads sessions logged by *all six* runtimes).

| Runtime | Warm startup | Full MCP session* | Tools | Artifact | HTTPS worker | External deps |
| --- | ---: | ---: | ---: | --- | --- | --- |
| **Rust 1.78+** | 2.5 ms | 4.9 ms | 11 core | `bin/brk-token-carry` (868 KB) | `TcpStream` (HTTP) / `curl` (HTTPS) | zero crates |
| **Go 1.22+** | 4.8 ms | 16.1 ms | 11 core | `bin/brk-token-carry` (9.6 MB) | stdlib `net/http` + TLS | zero modules |
| **Java 21+** | 28.1 ms | 126.4 ms | 11 core | `brk-token-carry.jar` (42 KB) | stdlib `HttpClient` + TLS | zero jars |
| **Python 3.10+** | 61.1 ms | 68.7 ms | 12 (+ UI) | editable install | stdlib `urllib` + TLS | zero pip pkgs |
| **Node.js 18+** | 62.0 ms | 93.2 ms | 12 (+ metrics) | single `.mjs` file | stdlib `node:https` | zero npm pkgs |
| **Ruby 2.6+** | 66.8 ms | 105.3 ms | 12 (+ metrics) | single `.rb` file | stdlib `net/http` + TLS | zero gems |

*\*Full MCP session = spawn process → `initialize` → `tools/list` → `repo_map` on 14-file polyglot fixture → 2× `read_slice` (verifying `UNCHANGED` cache hit) → exit.*

Full OS-by-OS compiler install commands (macOS, Linux, Windows) live in **[RUNTIMES.md](RUNTIMES.md)**.

---

### Python 3.10+

- **Files:** `src/brk_token_carry/` — `cli.py`, `mcp_server.py`, `repo_map.py`, `slice_cache.py`, `compactor.py`, `knowledge_store.py`, `local_worker.py`, `telemetry.py`, `dashboard.py`, `adapters.py`.
- **How it's built internally:** Uses Python's real `ast.parse()` for `.py` files (so nested methods inside classes come out grouped like `class Greeter (hello)`), regex tables for 23+ other extensions, `hashlib.sha256`, `subprocess.run`, `urllib.request`, and `http.server.ThreadingHTTPServer` for the Comfy UI.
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
  brk-token-carry kb export --scope both
  brk-token-carry local "Summarize the error in 2 bullets" --file app.log --backend ollama
  brk-token-carry ui --port 8765 --budget 200000
  brk-token-carry stats
  ```
- **Python-only helpers:** `init`, `install-global`, `kb bootstrap`, `handoff`, and `ui`.
- **MCP entry:**
  ```json
  { "command": "python3", "args": ["-m", "brk_token_carry.mcp_server"], "env": { "PYTHONPATH": "/ABS/PATH/TO/brk-token-carry/src", "BRK_TOKEN_CARRY_HOST": "claude" } }
  ```

---

### Java 21+

- **Files:** `runtimes/java/src/brktokencarry/`
  - `Json.java` — tiny zero-dependency RFC 8259 parser/pretty-printer (Java's stdlib doesn't ship JSON).
  - `Core.java` — `repo_map` (with dedicated Spring annotation regexes like `@RestController`, `@GetMapping`, `@Service`), `read_slice` (`MessageDigest`), `run_compact` (`ProcessBuilder` + JDK/Spring reflection frame filter), `telemetry.jsonl`.
  - `KnowledgeStore.java` — SQLite schema v4 (`kb.db` / `global_kb.db`, WAL + FTS5 + `kb_confirm` + `query_log`) via system `sqlite3` CLI with hex-escaped SQL literals.
  - `LocalWorker.java` — built-in `java.net.http.HttpClient` with TLS.
  - `McpServer.java` — stdio JSON-RPC 2.0 loop.
  - `BrkTokenCarry.java` — CLI dispatcher.
- **Build (no Maven or Gradle needed):**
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
- **Note on Homebrew OpenJDK on macOS:** `openjdk@21` is keg-only, so add `export PATH="/opt/homebrew/opt/openjdk@21/bin:$PATH"` to `~/.zshrc` (or pass `/opt/homebrew/opt/openjdk@21/bin/java` directly in MCP JSON).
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
  Cross-compile for another OS if you want:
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
- **Why pick Go:** Copy one self-contained binary onto a clean server or container — nothing else needs to be installed on that machine.
- **MCP entry:**
  ```json
  { "command": "/ABS/PATH/TO/brk-token-carry/runtimes/go/bin/brk-token-carry", "args": ["mcp"], "env": { "BRK_TOKEN_CARRY_HOST": "claude" } }
  ```

---

### Rust 1.78+

- **Files:** `runtimes/rust/` (`Cargo.toml` has an empty `[dependencies]` section)
  - `src/json.rs` — zero-crate RFC 8259 parser/serializer.
  - `src/sha256.rs` — 60-line pure FIPS 180-4 SHA-256.
  - `src/core.rs` — `repo_map`, `read_slice`, `run_compact`, `telemetry.jsonl`.
  - `src/kb.rs` — SQLite schema v4 (`kb.db` / `global_kb.db`, WAL + FTS5 + `kb_confirm` + `query_log`) via system `sqlite3` CLI with hex-escaped SQL literals.
  - `src/worker.rs` — pure `std::net::TcpStream` HTTP client for local Ollama / local servers, plus OS `curl` subprocess for `https://` APIs (because Rust's `std` doesn't bundle TLS).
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
- **Why pick Rust:** Smallest binary (868 KB) and fastest measured startup (~2.5 ms warm, ~4.9 ms full MCP session).
- **MCP entry:**
  ```json
  { "command": "/ABS/PATH/TO/brk-token-carry/runtimes/rust/bin/brk-token-carry", "args": ["mcp"], "env": { "BRK_TOKEN_CARRY_HOST": "copilot" } }
  ```

---

### Node.js 18+

- **File:** `runtimes/node/brk-token-carry.mjs` — single ES module, zero `npm install`, zero build step. Uses `node:fs`, `node:crypto`, `node:sqlite` (`DatabaseSync`), `node:child_process`, `node:http`, `node:https`, and `node:readline`.
- **Includes:** All 11 core tools **plus `session_metrics`** and full 24+ extension `repo_map`.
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

- **File:** `runtimes/ruby/brk_token_carry.rb` — single file, zero gems, written specifically to stay compatible with stock macOS Ruby 2.6 (`require "json"`, `"digest"`, `"net/http"`, `"open3"`, `"pathname"`, `"time"`).
- **Includes:** All 11 core tools **plus `session_metrics`**, SQLite (`sqlite3` CLI), and full 24+ extension `repo_map`.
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

## 6. How `repo_map` parses 24+ file types (and its limits)

To avoid shipping Tree-sitter native bindings, `repo_map` uses Python's real `ast.parse` for `.py` files and targeted single-line regexes for everything else:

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

Skipped directories: `.git`, `node_modules`, `.venv`, `venv`, `__pycache__`, `dist`, `build`, `target`, `.next`, `.cache`, `renders`, `out`, `coverage`, `vendor`, `Pods`, `.dart_tool`, `.terraform`, `.brk-token-carry`, and dot-directories. Default caps: `max_files=80`, `max_symbols_per_file=20`.

**Honest limitation:** Regex extraction is line-based. Multi-line signatures split awkwardly across lines or heavily nested macros can be missed. If you need 100% grammar fidelity on a tricky file, use `read_slice` on just that line range after `repo_map` points you there.

*(Note: Python, Node.js, and Ruby already cover all 24+ extensions above. Java, Go, and Rust cover `.py`, `.js/.ts`, `.java`, `.kt`, `.go`, `.rs`, and `.c/.cpp/.h`.)*

---

## 7. Setting up Claude Code, Gemini, Copilot, and Kiro

### Automated setup (recommended)
Always preview first with `--dry-run`. Existing JSON/Markdown files get backed up to `<file>.brk-token-carry.bak` and existing MCP servers are preserved.

```bash
# Global (applies to every repo on your machine)
brk-token-carry install-global --hosts all --runtime rust --dry-run
brk-token-carry install-global --hosts all --runtime rust    # python | java | go | rust | node | ruby

# Mix runtimes per editor if you want
brk-token-carry install-global --hosts kiro --runtime java
brk-token-carry install-global --hosts claude --runtime go
brk-token-carry install-global --hosts copilot --runtime node

# Or keep configs strictly inside one repository
brk-token-carry init /path/to/repo --hosts all --runtime python
```

### Exact config paths & top-level JSON keys

| Host | Global MCP file | Repo MCP file | JSON key | Rules / ignore / skill |
| --- | --- | --- | --- | --- |
| **Claude Code** | `~/.claude.json` | `.mcp.json` | `mcpServers` | `~/.claude/CLAUDE.md` (managed block), `.claudeignore` |
| **Gemini CLI** | `~/.gemini/settings.json` | `.gemini/settings.json` | `mcpServers` | `~/.gemini/GEMINI.md`, `.geminiignore` |
| **Antigravity** | `~/.gemini/config/mcp_config.json` | `.agents/mcp.gemini.example.json` | `mcpServers` | `~/.gemini/config/skills/brk-token-carry/SKILL.md` |
| **GitHub Copilot (VS Code)** | `~/Library/Application Support/Code/User/mcp.json` *(macOS)* · `~/.config/Code/User/mcp.json` *(Linux)* · `%APPDATA%\Code\User\mcp.json` *(Win)* | `.vscode/mcp.json` | `servers` *(+ `"type":"stdio"`)* | `.github/copilot-instructions.md`, `.github/instructions/*.instructions.md` (`applyTo`), `.copilotignore` |
| **AWS Kiro** | `~/.kiro/settings/mcp.json` | `.kiro/settings/mcp.json` | `mcpServers` *(+ `disabled`, `autoApprove`)* | `~/.kiro/steering/brk-token-carry.md`, `~/.kiro/settings/kiroignore`, `~/.kiro/hooks/brk-token-carry.json` |

---

## 8. Using the skill in a real coding session

The agent-readable workflow file is at **[skills/brk-token-carry/SKILL.md](skills/brk-token-carry/SKILL.md)**. Here is what a normal session looks like in practice:

1. **First turn:** Ask the agent to call `kb_brief(scope="both")`. It pulls back 10–20 short lines covering repo architecture, test commands, traps, and your global rules. If an entry says `[FRESH]`, don't open the file. If it says `[STALE: src/auth.py]`, only inspect `src/auth.py`.
2. **Exploring a new folder:** Call `repo_map("src")` instead of opening 15 files. Pick the one file and line range that actually matters.
3. **Reading code:** Call `read_slice("src/auth.py", 40, 120)`. If you ask again before editing it, you get `UNCHANGED` (~24 tokens instead of hundreds).
4. **Running builds/tests:** Run `run_compact("mvn test -Dtest=OrderServiceTest")` or `run_compact("cargo test")`. Full output is saved under `~/.brk-token-carry/logs/`; only exit code, errors, and the tail come back.
5. **Small tedious chores:** Call `local_worker(task="Write a short commit message", file_path="diff.txt")` — hits local Ollama first (zero cloud tokens).
6. **End of a tricky discovery:** Call `kb_save(key="jwt-refresh", summary="refresh() rotates cookies on 401; must run before CSRF check", source_files=["src/auth.py"], tokens_burnt=9000, scope="repo")`. Tomorrow's session in *any* editor skips those 9,000 tokens.
7. **Browser chat with no MCP:** Run `brk-token-carry kb export --scope both` and paste the Markdown card once.
8. **Long thread getting expensive:** Run `brk-token-carry handoff`, fill in the ≤40-line `HANDOFF.md`, and start a fresh chat with only that file.

---

## 9. Using the Comfy-style Token Board UI

`src/brk_token_carry/dashboard.py` runs a zero-dependency local web server (`http.server.ThreadingHTTPServer`) with a single self-contained HTML page — no CDN fonts, no JS bundles, works offline.

```bash
# Live board (polls /api/dashboard every 3s)
brk-token-carry ui --port 8765 --budget 200000

# Standalone offline HTML snapshot (zero server required)
brk-token-carry ui --export token-board.html
```

It displays four connected nodes on a soft charcoal dotted canvas:
- **01 · Tokens Available** — `budget − burnt` with `% left` and presets (`Claude / Kiro 200K`, `Copilot 128K`, `Gemini 1M`, or any custom number persisted in `~/.brk-token-carry/ui_budget.json`).
- **02 · Tokens Burnt** — total tokens sent into context for the selected session.
- **03 · Tokens Saved** — estimated tokens avoided vs raw input size.
- **04 · Persistent KB** — repo + global note counts and `[FRESH]` / `[STALE]` health.

Below the flow row you get **Savings by Tool** bars, **Hosts & Runtimes** pills, and the **Session Activity** table. Click any session chip (or use the dropdown) to zoom into one session. If your log is empty, click **Preview** to look at sample layout data (clearly tagged `PREVIEW DATA`; nothing is written to disk).

Local HTTP endpoints served by `brk-token-carry ui`:
- `GET /` — the dashboard HTML.
- `GET /api/dashboard?session=<id|all>&budget=<int>` — live JSON snapshot.
- `POST /api/budget` with `{"budget": 200000}` — saves the default budget to `~/.brk-token-carry/ui_budget.json`.

Inside chat (Python, Node.js, or Ruby MCP), call `session_metrics(budget=200000, session_id="all")` to get the same Available / Burnt / Saved readout without leaving your editor.

---

## 10. How `local_worker` talks to each model API

When `backend="auto"`, every runtime tries these in order and falls through on connection errors or missing env vars:

1. **`ollama`** → `POST $OLLAMA_HOST/api/generate` (default `http://127.0.0.1:11434`, model `qwen2.5:7b`). Zero cloud tokens.
2. **`openai_compat`** → `POST $BRK_TOKEN_CARRY_OPENAI_URL/chat/completions` with optional `Authorization: Bearer $BRK_TOKEN_CARRY_OPENAI_API_KEY`. Works with LM Studio, llama.cpp, vLLM, OpenRouter, Groq, DeepSeek, OpenAI, and Azure AI Foundry.
3. **`anthropic`** → `POST https://api.anthropic.com/v1/messages` (`x-api-key`, `anthropic-version: 2023-06-01`, default `claude-haiku-5-5`).
4. **`gemini`** → `POST https://generativelanguage.googleapis.com/v1/interactions` (`x-goog-api-key`, default `gemini-helium`).

*Note for GitHub Copilot users:* GitHub retired `models.github.ai` on July 30, 2026. Connect Copilot to `brk-token-carry` via MCP and point `local_worker` at Ollama, Azure AI Foundry (`openai_compat`), Anthropic, or Gemini.

Inputs over 40,000 characters are trimmed before sending to the worker model.

---

## 11. Full tool & CLI reference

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

*\*required parameter.* Extra Python-only CLI commands: `init`, `install-global`, `kb bootstrap`, `handoff`, `ui`.

---

## 12. Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `BRK_TOKEN_CARRY_HOME` | `~/.brk-token-carry` | Folder for `global_kb.db`, `slice_cache.json`, `telemetry.jsonl`, `ui_budget.json`, and `logs/` |
| `BRK_TOKEN_CARRY_AUTO_PERSIST` | `1` | Auto-save every query & result into SQLite `query_log` with secret redaction (`0`/`false`/`no`/`off` disables) |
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

## 13. Common gotchas & privacy

- **Undo a global install:** Every modified file gets a `<file>.brk-token-carry.bak` sibling. Move it back to revert.
- **Invalid JSON error during `install-global`:** Strict JSON is required — strip comments or trailing commas in existing `mcp.json` files first.
- **Homebrew `node` crashes with `libllhttp` mismatch after installing `rust`:** Run `brew upgrade node` so Node relinks against the new `llhttp`.
- **Rust HTTPS fails:** Make sure `curl` is on `PATH` (only needed for `https://` fallback APIs; local Ollama doesn't need it).
- **`UNCHANGED` when you actually want the code again:** Pass `force=true` (MCP) or `--force` (CLI).
- **Reset local state:** Delete `~/.brk-token-carry/telemetry.jsonl`, `slice_cache.json`, or `global_kb.db` (or run `brk-token-carry kb clean --scope both`).
- **Privacy:** Everything stays on your machine. No phone-home analytics, no background uploads. Cloud APIs are only called if you explicitly configure keys and hit a `local_worker` fallback route.

## License

MIT — see [LICENSE](LICENSE). Further reading: **[HOW_TO_USE.md](HOW_TO_USE.md)** · **[RUNTIMES.md](RUNTIMES.md)** · **[skills/brk-token-carry/SKILL.md](skills/brk-token-carry/SKILL.md)**.
