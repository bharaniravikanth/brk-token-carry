# Installing and configuring Python, Java 21, Go, Rust, Node.js, and Ruby

All six runtimes expose the same **11 core MCP tools** (including `kb_confirm`) over stdio JSON-RPC 2.0 and share the same local files: `.brk-token-carry/kb.db`, `~/.brk-token-carry/global_kb.db`, `slice_cache.json`, `telemetry.jsonl`, and `logs/`. Python, Node.js, and Ruby also expose `session_metrics`, and Python serves the live Comfy-style `brk-token-carry ui` dashboard (which reads sessions from all six runtimes).

You can pick one runtime for everything, or mix them across editors — they read and write the exact same SQLite databases and logs.

*(How SQLite stays zero-dependency: Python uses built-in `sqlite3`, Node.js uses built-in `node:sqlite`, and Java/Go/Rust/Ruby shell out to the system `sqlite3` binary with hex-encoded SQL strings so quotes and Unicode never break. Schema v4 adds `query_log`, which auto-persists every query & result with secret redaction — set `BRK_TOKEN_CARRY_AUTO_PERSIST=0` to turn it off.)*

## 1. Which one should you pick?

| Runtime | Artifact | Warm startup (M3 Pro) | External deps | HTTPS worker call | Good fit |
| --- | --- | --- | --- | --- | --- |
| **Python 3.10+** | editable pkg | ~61 ms | none | built-in `urllib` | Easiest to tweak; includes `init`, `install-global`, and `ui` |
| **Java 21+** | `brk-token-carry.jar` (42 KB) | ~28 ms | none (`javac` + `jar`) | built-in `HttpClient` | Java/Spring shops where Python isn't allowed |
| **Go 1.22+** | `bin/brk-token-carry` (9.6 MB) | ~4.8 ms | none | built-in `net/http` | One static binary you can copy onto any box |
| **Rust 1.78+** | `bin/brk-token-carry` (868 KB) | ~2.5 ms | none | `TcpStream` (HTTP) / `curl` (HTTPS) | Tiny native binary and fastest startup |
| **Node.js 18+** | `runtimes/node/brk-token-carry.mjs` | ~62 ms | none | built-in `node:https` | Zero-build single file for JS/TS teams (includes `session_metrics`) |
| **Ruby 2.6+** | `runtimes/ruby/brk_token_carry.rb` | ~67 ms | none | built-in `net/http` | Zero-gem single file; works on stock macOS Ruby (includes `session_metrics`) |

`repo_map` covers 24+ extensions across Python, JS/TS/Vue/Svelte, Java/Spring, Kotlin, Scala, Go, Rust, C#, Ruby, PHP, Swift, Dart, Elixir, Lua, Shell, SQL, Terraform, and C/C++. (If you want a **C#, PHP, or Swift** MCP runtime later, implement the same 11-tool stdio JSON-RPC contract against `~/.brk-token-carry/` — everything stays compatible.)

Why Rust calls `curl` for HTTPS: Rust's standard library does not ship TLS, and I wanted zero crates.io downloads so `./runtimes/rust/build.sh` works offline. Local Ollama and local OpenAI-compatible servers use plain `TcpStream` with no external tools. Only remote `https://` API calls invoke `curl` (already installed on macOS, Linux, and Windows 10/11).

## 2. Install the compilers

### macOS (Homebrew)
```bash
brew install python@3.12     # if not already present
brew install openjdk@21      # keg-only on Homebrew — add PATH below
brew install go
brew install rust
brew install node
# Ruby is preinstalled on macOS (/usr/bin/ruby)

# Put Homebrew Java 21 on your PATH
echo 'export PATH="/opt/homebrew/opt/openjdk@21/bin:$PATH"' >> ~/.zshrc
source ~/.zshrc
```

### Linux (Debian / Ubuntu)
```bash
sudo apt update
sudo apt install -y python3 python3-pip openjdk-21-jdk golang-go cargo rustc nodejs ruby curl
```
If your distro packages an older Go or Rust, grab the current tarball from [go.dev/dl](https://go.dev/dl/) or install via [rustup.rs](https://rustup.rs).

### Windows 10 / 11 (`winget`)
```powershell
winget install Python.Python.3.12
winget install EclipseAdoptium.Temurin.21.JDK
winget install GoLang.Go
winget install Rustlang.Rustup
winget install OpenJS.NodeJS.LTS
winget install RubyInstallerTeam.Ruby.3.3
```

### Sanity check
```bash
python3 --version
java -version && javac -version
go version
rustc --version && cargo --version
```

## 3. Build what you need

```bash
git clone https://github.com/bharaniravikanth/brk-token-carry.git
cd brk-token-carry
```

### Python
```bash
pip install -e .
python3 -m unittest discover -s tests -v
```

### Java 21 (no Maven or Gradle needed)
```bash
chmod +x runtimes/java/build.sh
./runtimes/java/build.sh
java -jar runtimes/java/build/brk-token-carry.jar version
```

Windows PowerShell:
```powershell
mkdir runtimes\java\build\classes -Force
javac --release 21 -d runtimes\java\build\classes runtimes\java\src\brktokencarry\*.java
jar --create --file runtimes\java\build\brk-token-carry.jar --main-class brktokencarry.BrkTokenCarry -C runtimes\java\build\classes .
```

### Go
```bash
chmod +x runtimes/go/build.sh
./runtimes/go/build.sh
./runtimes/go/bin/brk-token-carry version
```

Windows PowerShell:
```powershell
cd runtimes\go
go build -o bin\brk-token-carry.exe ./cmd/brk-token-carry
```

### Node.js & Ruby (no build step)
```bash
node runtimes/node/brk-token-carry.mjs version
ruby runtimes/ruby/brk_token_carry.rb version
```

### Rust
```bash
chmod +x runtimes/rust/build.sh
./runtimes/rust/build.sh
./runtimes/rust/bin/brk-token-carry version
```
The script runs `cargo build --release` when `cargo` is available, or falls back to `rustc --edition=2021 -O`.

## 4. Wire up your AI tools automatically

The Python CLI handles generating configs for all six runtimes:

```bash
# Preview first
brk-token-carry install-global --hosts all --runtime java --dry-run

# Write configs globally (existing files get .brk-token-carry.bak backups)
brk-token-carry install-global --hosts all --runtime java
# Switch anytime:
brk-token-carry install-global --hosts all --runtime go
brk-token-carry install-global --hosts all --runtime rust
brk-token-carry install-global --hosts all --runtime node
brk-token-carry install-global --hosts all --runtime ruby
brk-token-carry install-global --hosts all --runtime python

# Or per-repo only:
brk-token-carry init /path/to/my-service --hosts all --runtime rust

# Or mix runtimes per editor:
brk-token-carry install-global --hosts kiro --runtime java
brk-token-carry install-global --hosts claude --runtime go
```

## 5. Manual MCP JSON snippets

If you prefer editing your config by hand, replace `/ABS/PATH/TO/brk-token-carry` with your clone location. (On macOS with Homebrew OpenJDK 21, use `/opt/homebrew/opt/openjdk@21/bin/java`.)

**Python**
```json
{
  "command": "python3",
  "args": ["-m", "brk_token_carry.mcp_server"],
  "env": {
    "PYTHONPATH": "/ABS/PATH/TO/brk-token-carry/src",
    "BRK_TOKEN_CARRY_HOST": "kiro"
  }
}
```

**Java 21**
```json
{
  "command": "/opt/homebrew/opt/openjdk@21/bin/java",
  "args": ["-jar", "/ABS/PATH/TO/brk-token-carry/runtimes/java/build/brk-token-carry.jar", "mcp"],
  "env": { "BRK_TOKEN_CARRY_HOST": "kiro" }
}
```

**Go**
```json
{
  "command": "/ABS/PATH/TO/brk-token-carry/runtimes/go/bin/brk-token-carry",
  "args": ["mcp"],
  "env": { "BRK_TOKEN_CARRY_HOST": "claude" }
}
```

**Rust**
```json
{
  "command": "/ABS/PATH/TO/brk-token-carry/runtimes/rust/bin/brk-token-carry",
  "args": ["mcp"],
  "env": { "BRK_TOKEN_CARRY_HOST": "copilot" }
}
```

**Node.js**
```json
{
  "command": "node",
  "args": ["/ABS/PATH/TO/brk-token-carry/runtimes/node/brk-token-carry.mjs", "mcp"],
  "env": { "BRK_TOKEN_CARRY_HOST": "copilot" }
}
```

**Ruby**
```json
{
  "command": "ruby",
  "args": ["/ABS/PATH/TO/brk-token-carry/runtimes/ruby/brk_token_carry.rb", "mcp"],
  "env": { "BRK_TOKEN_CARRY_HOST": "claude" }
}
```

### Where each editor reads it

| Editor | Global path | Repo path | Top key | Extra fields |
| --- | --- | --- | --- | --- |
| **Claude Code** | `~/.claude.json` | `.mcp.json` | `mcpServers` | — |
| **Gemini CLI** | `~/.gemini/settings.json` | `.gemini/settings.json` | `mcpServers` | — |
| **Antigravity** | `~/.gemini/config/mcp_config.json` | `.agents/mcp.gemini.example.json` | `mcpServers` | — |
| **GitHub Copilot (VS Code)** | `~/Library/Application Support/Code/User/mcp.json` *(macOS)* / `~/.config/Code/User/mcp.json` *(Linux)* / `%APPDATA%\Code\User\mcp.json` *(Win)* | `.vscode/mcp.json` | `servers` | `"type": "stdio"` |
| **AWS Kiro** | `~/.kiro/settings/mcp.json` | `.kiro/settings/mcp.json` | `mcpServers` | `"disabled": false`, `"autoApprove": ["kb_brief","kb_confirm","kb_save","kb_recall","kb_export","repo_map","read_slice","session_metrics","get_stats"]` |

Want to see how each editor connects step by step? Check the flow and sequence diagrams in **[README.md §3](README.md#3-flow-and-sequence-diagrams-core--every-host)**.

## 6. Installing the skill file

The standalone skill lives at [skills/brk-token-carry/SKILL.md](skills/brk-token-carry/SKILL.md).
- Copy it to `~/.gemini/config/skills/brk-token-carry/SKILL.md` for global Antigravity use (done automatically by `install-global --hosts gemini`).
- Copy it to `.agents/skills/brk-token-carry/SKILL.md` for a single workspace (done by `init --hosts gemini`).
- Claude Code, Kiro, and Copilot pick up their short rules via `CLAUDE.md`, `.kiro/steering/`, and `.github/copilot-instructions.md`.

## 7. Quick cross-runtime smoke test

```bash
# Map a Spring Boot repo with Java
java -jar runtimes/java/build/brk-token-carry.jar map /path/to/spring-app

# Compact Go tests with Go
./runtimes/go/bin/brk-token-carry run -- go test ./...

# Save a global rule from Rust, then read it from Python/Java/Go
./runtimes/rust/bin/brk-token-carry kb save api-errors "Use RFC 7807 ProblemDetail for REST errors." --scope global --tokens-burnt 4000
brk-token-carry kb export --scope both

# Combined savings across every runtime and host
brk-token-carry stats
```
