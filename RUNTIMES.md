# Multi-Runtime Installation & Configuration Guide (Python · Java 21 · Go · Rust)

`token-shield` ships **4 zero-external-dependency runtimes** implementing the **exact same 10 stdio JSON-RPC 2.0 MCP tools** and sharing the **exact same state files** (`.token-shield/kb.json`, `~/.token-shield/global_kb.json`, `slice_cache.json`, `telemetry.jsonl`, `logs/`).

You can run **all 4 hosts** (Claude Code, Gemini CLI / Antigravity, GitHub Copilot, AWS Kiro) on **Python, Java, Go, or Rust** — or mix & match freely across tools without losing a single Knowledge Base entry.

---

## 1. Runtime Comparison

| Runtime | Source Dir | Build Artifact | Warm Startup *(M3 Pro)* | External Deps | HTTPS Worker Transport | Best For |
| --- | --- | --- | --- | --- | --- | --- |
| **Python 3.10+** | `src/token_shield/` | Editable install (`pip install -e .`) | ~61 ms | None (stdlib) | Built-in `urllib` + TLS | Fastest setup & includes `init` / `install-global` |
| **Java 21+** | `runtimes/java/` | `runtimes/java/build/token-shield.jar` (42 KB) | ~28 ms | None (`javac` + `jar`, no Maven needed) | Built-in `java.net.http.HttpClient` | Java/Spring Boot teams & JDK-only machines |
| **Go 1.22+** | `runtimes/go/` | `runtimes/go/bin/token-shield` (9.6 MB static) | ~4.8 ms | None (zero `require` in `go.mod`) | Built-in `net/http` + `crypto/tls` | Single portable static binary, cross-compile anywhere |
| **Rust 1.78+** | `runtimes/rust/` | `runtimes/rust/bin/token-shield` (868 KB native) | ~2.5 ms | None (zero `[dependencies]` in `Cargo.toml`) | Pure `TcpStream` for local HTTP + system `curl` for HTTPS | Smallest binary & fastest cold startup |

*(Note on Rust HTTPS: Rust `std` does not bundle TLS. Local Ollama / local LM Studio / vLLM use pure Rust `std::net::TcpStream` with zero external tools; remote HTTPS APIs (`anthropic`, `gemini`, remote `openai_compat`) invoke the OS `curl` binary preinstalled on macOS, Linux, and Windows 10/11.)*

---

## 2. Installing Each Toolchain

### macOS (Homebrew)
```bash
# Pick any or all:
brew install python@3.12     # Python (often already installed)
brew install openjdk@21      # Java 21 (keg-only; add PATH below)
brew install go              # Go
brew install rust            # Rust (rustc + cargo)

# For Java 21 on Apple Silicon (adds java & javac to PATH):
echo 'export PATH="/opt/homebrew/opt/openjdk@21/bin:$PATH"' >> ~/.zshrc
source ~/.zshrc
```

### Linux (Debian / Ubuntu)
```bash
sudo apt update
sudo apt install -y python3 python3-pip openjdk-21-jdk golang-go cargo rustc curl
```
*(Or use [rustup](https://rustup.rs) and the official [go.dev](https://go.dev/dl/) tarball for the latest Go/Rust releases.)*

### Windows 10/11 (`winget`)
```powershell
winget install Python.Python.3.12
winget install EclipseAdoptium.Temurin.21.JDK
winget install GoLang.Go
winget install Rustlang.Rustup
```

### Verify Installed Versions
```bash
python3 --version
java -version && javac -version
go version
rustc --version && cargo --version
```

---

## 3. Building Each Runtime (Zero Internet Downloads)

Clone the repository once:
```bash
git clone https://github.com/bharaniravikanth/token-shield.git
cd token-shield
```

### Python
```bash
pip install -e .
python3 -m unittest discover -s tests -v
```

### Java 21 (No Maven / Gradle Required)
```bash
chmod +x runtimes/java/build.sh
./runtimes/java/build.sh
# Smoke test:
java -jar runtimes/java/build/token-shield.jar version
```
*(On Windows PowerShell:)*
```powershell
mkdir runtimes\java\build\classes -Force
javac --release 21 -d runtimes\java\build\classes runtimes\java\src\tokenshield\*.java
jar --create --file runtimes\java\build\token-shield.jar --main-class tokenshield.TokenShield -C runtimes\java\build\classes .
```

### Go
```bash
chmod +x runtimes/go/build.sh
./runtimes/go/build.sh
# Smoke test:
./runtimes/go/bin/token-shield version
```
*(On Windows PowerShell: `cd runtimes\go; go build -o bin\token-shield.exe ./cmd/token-shield`)*

### Rust
```bash
chmod +x runtimes/rust/build.sh
./runtimes/rust/build.sh
# Smoke test:
./runtimes/rust/bin/token-shield version
```
*(Uses `cargo build --release` when `cargo` is present, or raw `rustc --edition=2021 -O` if only `rustc` is installed.)*

---

## 4. One-Command Configuration (`init` & `install-global`)

Use the `--runtime` flag to wire **Claude Code, Gemini CLI / Antigravity, GitHub Copilot, and AWS Kiro** to whichever runtime you built:

```bash
# Preview global install with Java 21 (no files written)
token-shield install-global --hosts all --runtime java --dry-run

# Apply globally (non-destructive merge + *.token-shield.bak backups!)
token-shield install-global --hosts all --runtime java
# Or switch anytime:
token-shield install-global --hosts all --runtime go
token-shield install-global --hosts all --runtime rust
token-shield install-global --hosts all --runtime python

# Per-repo scaffolding with chosen runtime:
token-shield init /path/to/my-service --hosts all --runtime rust
```

*(Prefer per-host runtimes? Run e.g. `token-shield install-global --hosts kiro --runtime java` and `token-shield install-global --hosts claude --runtime rust`!)*

---

## 5. Manual MCP JSON Snippets (Copy-Paste)

Replace `/ABS/PATH/TO/token-shield` with your clone path (and on macOS Homebrew Java use `/opt/homebrew/opt/openjdk@21/bin/java`).

### Server Entry by Runtime

**Python**
```json
{
  "command": "python3",
  "args": ["-m", "token_shield.mcp_server"],
  "env": {
    "PYTHONPATH": "/ABS/PATH/TO/token-shield/src",
    "TOKEN_SHIELD_HOST": "kiro"
  }
}
```

**Java 21**
```json
{
  "command": "/opt/homebrew/opt/openjdk@21/bin/java",
  "args": ["-jar", "/ABS/PATH/TO/token-shield/runtimes/java/build/token-shield.jar", "mcp"],
  "env": { "TOKEN_SHIELD_HOST": "kiro" }
}
```

**Go**
```json
{
  "command": "/ABS/PATH/TO/token-shield/runtimes/go/bin/token-shield",
  "args": ["mcp"],
  "env": { "TOKEN_SHIELD_HOST": "claude" }
}
```

**Rust**
```json
{
  "command": "/ABS/PATH/TO/token-shield/runtimes/rust/bin/token-shield",
  "args": ["mcp"],
  "env": { "TOKEN_SHIELD_HOST": "copilot" }
}
```

### Where to Put It Per Host

| Host | Global File | Per-Repo File | Top JSON Key | Extra Fields |
| --- | --- | --- | --- | --- |
| **Claude Code** | `~/.claude.json` | `.mcp.json` | `mcpServers` | — |
| **Gemini CLI** | `~/.gemini/settings.json` | `.gemini/settings.json` | `mcpServers` | — |
| **Antigravity** | `~/.gemini/config/mcp_config.json` | `.agents/mcp.gemini.example.json` | `mcpServers` | — |
| **GitHub Copilot (VS Code)** | `~/Library/Application Support/Code/User/mcp.json` *(macOS)* / `~/.config/Code/User/mcp.json` *(Linux)* / `%APPDATA%\Code\User\mcp.json` *(Win)* | `.vscode/mcp.json` | `servers` | `"type": "stdio"` |
| **AWS Kiro** | `~/.kiro/settings/mcp.json` | `.kiro/settings/mcp.json` | `mcpServers` | `"disabled": false, "autoApprove": ["kb_brief","kb_recall","kb_export","repo_map","read_slice","get_stats"]` |

---

## 6. Installing the Reusable `SKILL.md`

The canonical skill definition lives at **[skills/token-shield/SKILL.md](skills/token-shield/SKILL.md)**:
- **Antigravity global skill:** copy to `~/.gemini/config/skills/token-shield/SKILL.md` (done automatically by `install-global --hosts gemini`)
- **Workspace skill:** copy to `.agents/skills/token-shield/SKILL.md` (done automatically by `init --hosts gemini`)
- **Claude Code global rules:** managed block inside `~/.claude/CLAUDE.md`
- **AWS Kiro global steering:** `~/.kiro/steering/token-shield.md` (`inclusion: always`)
- **GitHub Copilot:** `.github/copilot-instructions.md` + `.github/instructions/{java,ts}.instructions.md`

---

## 7. Quick CLI Examples Across Runtimes

```bash
# Java 21 runtime indexing a Spring Boot repo
java -jar runtimes/java/build/token-shield.jar map /path/to/spring-app

# Go runtime compacting noisy Maven / Go tests
./runtimes/go/bin/token-shield run -- go test ./...

# Rust runtime saving a GLOBAL fact read later by Python/Java/Go
./runtimes/rust/bin/token-shield kb save api-style "Use RFC 7807 ProblemDetail for REST errors." --scope global --tokens-burnt 4000

# Python runtime exporting a Markdown Knowledge Card for any web chat
token-shield kb export --scope both

# Shared telemetry across ALL 4 runtimes & ALL 4 hosts
token-shield stats
```
