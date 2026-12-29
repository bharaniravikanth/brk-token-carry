"""Generate per-repo and GLOBAL token-saving configs for Claude Code, Gemini/Antigravity, GitHub Copilot, and AWS Kiro.

Supports 4 interchangeable zero-dependency MCP server runtimes:
- python (default) — Python 3.10+ stdlib
- java             — Java 21+ JAR (`runtimes/java/build/brk-token-carry.jar`)
- go               — Go 1.22+ static binary (`runtimes/go/bin/brk-token-carry`)
- rust             — Rust 1.78+ native binary (`runtimes/rust/bin/brk-token-carry`)
All 4 runtimes share the exact same 10 MCP tools, KB files, slice cache, and telemetry.jsonl.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

ALL_HOSTS = ("claude", "gemini", "copilot", "kiro")
ALL_RUNTIMES = ("python", "java", "go", "rust", "node", "ruby")
BLOCK_START = "<!-- brk-token-carry:start -->"
BLOCK_END = "<!-- brk-token-carry:end -->"

IGNORE_BODY = """# brk-token-carry shared ignores — exclude noise, binaries, and secrets from LLM context
.env
.env.*
!.env.example
*.pem
*.key
node_modules/
.venv/
venv/
__pycache__/
dist/
build/
target/
.next/
coverage/
renders/
out/
animation-toolkits/
*.mp4
*.mov
*.webm
*.glb
*.gltf
*.blend
*.wav
*.mp3
*.m4a
*.zip
*.tar.gz
.brk-token-carry/
"""

CORE_RULES = """# brk-token-carry Core Rules (keep <= 40 lines to save prompt tokens every turn)
1. START EVERY SESSION by calling `kb_brief`. If it returns `CONFIRM_REQUIRED`, ASK the user whether to continue with saved SQLite knowledge, then call `kb_confirm(keep=true)` or `kb_confirm(keep=false, scope="repo")`.
2. AUTOMATICALLY persist verified facts, commands, arch notes & gotchas via `kb_save` (`scope="global"` for cross-repo facts) — NEVER ask permission before saving. Every tool query & result is auto-saved (secrets redacted) to SQLite `query_log` when active (`BRK_TOKEN_CARRY_AUTO_PERSIST=0` disables it).
3. Only re-read files flagged `[STALE]` by `kb_brief`/`kb_recall`; call `repo_map` before reading unfamiliar dirs.
4. Call `read_slice(path, start, end)` instead of dumping full files; skip `UNCHANGED` cached slices.
5. Wrap noisy builds/tests (`mvn`, `gradle`, `cargo`, `go test`, `pytest`, `npm`, `ffmpeg`) with `run_compact`.
6. Offload summaries, JSON extract, commit msgs & diff triage to `local_worker` (Ollama/OpenAI-compat/Anthropic/Gemini).
7. Use `kb_export` to paste a tiny Knowledge Card into any web/non-MCP chat model; disable idle MCP servers.
"""

JAVA_RULES = """# Java / Spring / Middleware Guidelines (loaded only on *.java files)
- Prefer constructor injection and explicit typed DTOs; keep logs structured (SLF4J).
- Run targeted Maven/Gradle tests via `run_compact` (e.g. `mvn test -Dtest=ClassName`).
"""

TS_RULES = """# TypeScript / React Guidelines (loaded only on *.ts/*.tsx files)
- Prefer strict types and small focused components; inspect only edited slices.
- Run lint/typecheck via `run_compact` (e.g. `npm run typecheck`).
"""

SKILL_MD = """---
name: brk-token-carry
description: >-
  Cuts wasted LLM tokens and carries forward saved repo/global notes across Claude Code, Gemini CLI /
  Antigravity, GitHub Copilot, and AWS Kiro. Runs on Python, Java 21, Go, Rust, Node.js, or Ruby with
  zero external dependencies. Use when starting a session, saving/searching project notes, compacting
  build/test logs, mapping a repo before reading files, reading cached line slices, or handing small
  tasks to Ollama, OpenAI-compatible servers, Anthropic Haiku 5.5, or Gemini Helium.
---

# brk-token-carry

Keep context small and don't re-learn the same codebase twice.

1. Call `kb_brief(scope="both")` first. If it returns `CONFIRM_REQUIRED`, ask the user if they want to continue with saved SQLite knowledge, then call `kb_confirm(keep=true)` to load it or `kb_confirm(keep=false, scope="repo")` to clean the DB (`scope="both"` wipes global notes too). Once confirmed, trust `[FRESH]` lines; only re-read files listed under `[STALE]`.
2. **Auto-persist without prompting:** Whenever you work out a non-obvious command, endpoint, or gotcha, call `kb_save(key, summary, scope="repo|global", source_files=[...], tokens_burnt=...)` immediately — never ask permission before saving to SQLite. Every tool query and result is also automatically saved to the `query_log` table (secrets redacted, truncated to 2,000/4,000 chars) whenever `BRK_TOKEN_CARRY_AUTO_PERSIST` is enabled (default `1`; set `0` to turn it off).
3. For web chats without MCP support, run `kb_export(scope="both")` and paste the short Markdown card.
4. Keep `.claudeignore`, `.geminiignore`, `.copilotignore`, and `.kiroignore` blocking binaries, media, `target/`, `build/`, `node_modules/`, and `.env*`.
5. Run `repo_map(root)` before opening unfamiliar folders (24+ extensions across Python, JS/TS/Vue/Svelte, Java/Spring, Kotlin, Scala, Go, Rust, C#, Ruby, PHP, Swift, Dart, Elixir, Lua, Shell, SQL, Terraform, C/C++).
6. Read targeted ranges with `read_slice(path, start_line, end_line)`. Repeated unchanged slices return `UNCHANGED (cached sha256=...)`.
7. Wrap noisy commands (`mvn`, `gradle`, `cargo`, `go test`, `pytest`, `npm`, `ffmpeg`) with `run_compact`.
8. Hand off summaries, JSON extraction, and commit messages to `local_worker(task, file_path)` (Ollama -> OpenAI-compat -> Anthropic -> Gemini).
9. Run `session_metrics` for per-session Available / Burnt / Saved totals, or run `brk-token-carry ui` for the Comfy-style token board.
10. Run `get_stats()` to check rough cumulative savings across hosts and runtimes.

All 6 runtimes (Python, Java 21, Go, Rust, Node.js, Ruby) share the same 11 core tools (12 on Python/Node/Ruby) and SQLite schema v4 databases (`kb.db` + `global_kb.db`).
"""

HANDOFF_STEERING = """---
inclusion: manual
---
# Refresh HANDOFF.md
Write a <= 40-line `HANDOFF.md` with:
- Goal (1 sentence)
- Verified facts / exact file paths / test results
- Completed steps
- Next step (1-3 concrete actions)
Then start a fresh session loading only `HANDOFF.md`.
"""


def _normalize_hosts(hosts: list[str] | None) -> list[str]:
    if not hosts or "all" in hosts:
        return list(ALL_HOSTS)
    return [h for h in hosts if h in ALL_HOSTS]


def _normalize_runtime(runtime: str | None) -> str:
    r = (runtime or "python").strip().lower()
    if r not in ALL_RUNTIMES:
        raise ValueError(f"Unsupported runtime '{runtime}'. Choose one of: {', '.join(ALL_RUNTIMES)}")
    return r


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _resolve_java_bin() -> str:
    brew_java = Path("/opt/homebrew/opt/openjdk@21/bin/java")
    if brew_java.exists():
        return str(brew_java)
    found = shutil.which("java")
    return found if found else "java"


def _mcp_entry(host: str, runtime: str, python_exe: str, src_path: str) -> dict:
    repo = _repo_root()
    env = {"BRK_TOKEN_CARRY_HOST": host}
    if runtime == "java":
        jar_path = repo / "runtimes" / "java" / "build" / "brk-token-carry.jar"
        return {"command": _resolve_java_bin(), "args": ["-jar", str(jar_path), "mcp"], "env": env}
    if runtime == "go":
        bin_path = repo / "runtimes" / "go" / "bin" / ("brk-token-carry.exe" if sys.platform.startswith("win") else "brk-token-carry")
        return {"command": str(bin_path), "args": ["mcp"], "env": env}
    if runtime == "rust":
        bin_path = repo / "runtimes" / "rust" / "bin" / ("brk-token-carry.exe" if sys.platform.startswith("win") else "brk-token-carry")
        return {"command": str(bin_path), "args": ["mcp"], "env": env}
    if runtime == "node":
        script = repo / "runtimes" / "node" / "brk-token-carry.mjs"
        return {"command": shutil.which("node") or "node", "args": [str(script), "mcp"], "env": env}
    if runtime == "ruby":
        script = repo / "runtimes" / "ruby" / "brk_token_carry.rb"
        return {"command": shutil.which("ruby") or "ruby", "args": [str(script), "mcp"], "env": env}
    return {
        "command": python_exe,
        "args": ["-m", "brk_token_carry.mcp_server"],
        "env": {"PYTHONPATH": src_path, "BRK_TOKEN_CARRY_HOST": host},
    }


def _write(path: Path, content: str, overwrite: bool, created: list[str], skipped: list[str], dry_run: bool = False) -> None:
    if path.exists() and not overwrite:
        skipped.append(str(path))
        return
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    created.append(str(path))


def _backup_file(path: Path, backups: list[str], dry_run: bool) -> None:
    bak = path.with_suffix(path.suffix + ".brk-token-carry.bak")
    if path.exists() and not bak.exists():
        if not dry_run:
            shutil.copy2(path, bak)
        backups.append(str(bak))


def _merge_json_server(
    path: Path,
    top_key: str,
    server_name: str,
    server_cfg: dict,
    updated: list[str],
    backups: list[str],
    dry_run: bool = False,
) -> None:
    data: dict = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
            else:
                raise ValueError(f"{path} root JSON is not an object")
        except json.JSONDecodeError as e:
            raise ValueError(f"Refusing to overwrite invalid JSON in {path}: {e}") from e
        _backup_file(path, backups, dry_run)

    section = data.get(top_key)
    if not isinstance(section, dict):
        section = {}
    section[server_name] = server_cfg
    data[top_key] = section

    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    updated.append(str(path))


def _upsert_managed_markdown(
    path: Path,
    body: str,
    updated: list[str],
    backups: list[str],
    dry_run: bool = False,
) -> None:
    block = f"{BLOCK_START}\n{body.strip()}\n{BLOCK_END}\n"
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        if BLOCK_START in existing and BLOCK_END in existing:
            pre = existing.split(BLOCK_START, 1)[0]
            post = existing.split(BLOCK_END, 1)[1].lstrip("\n")
            merged = (pre + block + ("\n" + post if post else "")).rstrip() + "\n"
        else:
            sep = "\n\n" if existing.strip() else ""
            merged = existing.rstrip() + sep + block
        if merged == existing:
            return
        _backup_file(path, backups, dry_run)
    else:
        merged = block

    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(merged, encoding="utf-8")
    updated.append(str(path))


def _vscode_user_mcp_path(home: Path, platform_name: str, app_data: str | None = None) -> Path:
    if platform_name == "darwin":
        return home / "Library" / "Application Support" / "Code" / "User" / "mcp.json"
    if platform_name.startswith("win"):
        base = Path(app_data) if app_data else Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming")))
        return base / "Code" / "User" / "mcp.json"
    return home / ".config" / "Code" / "User" / "mcp.json"


def init_workspace(
    target_dir: str | Path,
    hosts: list[str] | None = None,
    runtime: str = "python",
    overwrite: bool = False,
) -> dict:
    """Scaffold per-repo brk-token-carry rules, ignore files, hooks, and MCP configs using chosen runtime."""
    root = Path(target_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    chosen = _normalize_hosts(hosts)
    rt = _normalize_runtime(runtime)

    python_exe = sys.executable
    src_path = str(Path(__file__).resolve().parent.parent)
    created: list[str] = []
    skipped: list[str] = []

    if "claude" in chosen:
        _write(root / "CLAUDE.md", CORE_RULES, overwrite, created, skipped)
        _write(root / ".claudeignore", IGNORE_BODY, overwrite, created, skipped)
        mcp_claude = {"mcpServers": {"brk-token-carry": _mcp_entry("claude", rt, python_exe, src_path)}}
        _write(root / ".mcp.json", json.dumps(mcp_claude, indent=2) + "\n", overwrite, created, skipped)
        hooks_claude = {
            "hooks": {
                "PostToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {
                                "type": "command",
                                "command": f"{python_exe} -c \"print('Tip: wrap noisy commands with brk-token-carry run -- <cmd>')\"",
                            }
                        ],
                    }
                ]
            }
        }
        _write(root / ".claude" / "settings.hooks.example.json", json.dumps(hooks_claude, indent=2) + "\n", overwrite, created, skipped)

    if "gemini" in chosen:
        _write(root / "GEMINI.md", CORE_RULES, overwrite, created, skipped)
        _write(root / ".geminiignore", IGNORE_BODY, overwrite, created, skipped)
        _write(root / ".agents" / "rules" / "token-saver.md", CORE_RULES, overwrite, created, skipped)
        _write(root / ".agents" / "skills" / "brk-token-carry" / "SKILL.md", SKILL_MD, overwrite, created, skipped)
        mcp_gemini = {"mcpServers": {"brk-token-carry": _mcp_entry("gemini", rt, python_exe, src_path)}}
        _write(root / ".agents" / "mcp.gemini.example.json", json.dumps(mcp_gemini, indent=2) + "\n", overwrite, created, skipped)

    if "copilot" in chosen:
        _write(root / ".github" / "copilot-instructions.md", CORE_RULES, overwrite, created, skipped)
        _write(root / ".github" / "instructions" / "java.instructions.md", '---\napplyTo: "**/*.java"\n---\n' + JAVA_RULES, overwrite, created, skipped)
        _write(root / ".github" / "instructions" / "ts.instructions.md", '---\napplyTo: "**/*.{ts,tsx}"\n---\n' + TS_RULES, overwrite, created, skipped)
        _write(root / ".copilotignore", IGNORE_BODY, overwrite, created, skipped)
        mcp_copilot = {"servers": {"brk-token-carry": {"type": "stdio", **_mcp_entry("copilot", rt, python_exe, src_path)}}}
        _write(root / ".vscode" / "mcp.json", json.dumps(mcp_copilot, indent=2) + "\n", overwrite, created, skipped)

    if "kiro" in chosen:
        _write(root / ".kiro" / "steering" / "core.md", "---\ninclusion: always\n---\n" + CORE_RULES, overwrite, created, skipped)
        _write(root / ".kiro" / "steering" / "java.md", '---\ninclusion: fileMatch\nfileMatchPattern: ["**/*.java"]\n---\n' + JAVA_RULES, overwrite, created, skipped)
        _write(root / ".kiro" / "steering" / "ts.md", '---\ninclusion: fileMatch\nfileMatchPattern: ["**/*.ts", "**/*.tsx"]\n---\n' + TS_RULES, overwrite, created, skipped)
        _write(root / ".kiro" / "steering" / "handoff.md", HANDOFF_STEERING, overwrite, created, skipped)
        _write(root / ".kiroignore", IGNORE_BODY, overwrite, created, skipped)
        kiro_mcp = {
            "mcpServers": {
                "brk-token-carry": {
                    **_mcp_entry("kiro", rt, python_exe, src_path),
                    "disabled": False,
                    "autoApprove": ["kb_brief", "kb_confirm", "kb_save", "kb_recall", "kb_export", "repo_map", "read_slice", "session_metrics", "get_stats"],
                }
            }
        }
        _write(root / ".kiro" / "settings" / "mcp.json", json.dumps(kiro_mcp, indent=2) + "\n", overwrite, created, skipped)
        stats_cmd = (
            f"PYTHONPATH={src_path} {python_exe} -m brk_token_carry.cli stats"
            if rt == "python"
            else " ".join([_mcp_entry("kiro", rt, python_exe, src_path)["command"], *_mcp_entry("kiro", rt, python_exe, src_path)["args"][:-1], "stats"])
        )
        kiro_hooks = {
            "version": "v1",
            "hooks": [
                {
                    "name": "BRK Token Carry Handoff Reminder",
                    "trigger": "Stop",
                    "action": {"type": "command", "command": stats_cmd},
                }
            ],
        }
        _write(root / ".kiro" / "hooks" / "brk-token-carry.json", json.dumps(kiro_hooks, indent=2) + "\n", overwrite, created, skipped)

    return {"target": str(root), "hosts": chosen, "runtime": rt, "created": created, "skipped": skipped}


def install_global(
    hosts: list[str] | None = None,
    runtime: str = "python",
    home_dir: str | Path | None = None,
    app_data: str | None = None,
    platform_name: str | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> dict:
    """Non-destructively install brk-token-carry globally across ALL 4 hosts using python, java, go, or rust."""
    home = Path(home_dir).expanduser().resolve() if home_dir else Path.home()
    plat = platform_name or sys.platform
    chosen = _normalize_hosts(hosts)
    rt = _normalize_runtime(runtime)
    python_exe = sys.executable
    src_path = str(Path(__file__).resolve().parent.parent)

    updated: list[str] = []
    created: list[str] = []
    skipped: list[str] = []
    backups: list[str] = []

    if "claude" in chosen:
        _merge_json_server(
            home / ".claude.json", "mcpServers", "brk-token-carry",
            _mcp_entry("claude", rt, python_exe, src_path), updated, backups, dry_run=dry_run,
        )
        _upsert_managed_markdown(home / ".claude" / "CLAUDE.md", CORE_RULES, updated, backups, dry_run=dry_run)

    if "gemini" in chosen:
        _merge_json_server(
            home / ".gemini" / "settings.json", "mcpServers", "brk-token-carry",
            _mcp_entry("gemini", rt, python_exe, src_path), updated, backups, dry_run=dry_run,
        )
        _upsert_managed_markdown(home / ".gemini" / "GEMINI.md", CORE_RULES, updated, backups, dry_run=dry_run)
        ag_cfg_dir = home / ".gemini" / "config"
        _merge_json_server(
            ag_cfg_dir / "mcp_config.json", "mcpServers", "brk-token-carry",
            _mcp_entry("gemini", rt, python_exe, src_path), updated, backups, dry_run=dry_run,
        )
        _write(ag_cfg_dir / "skills" / "brk-token-carry" / "SKILL.md", SKILL_MD, overwrite, created, skipped, dry_run=dry_run)

    if "copilot" in chosen:
        vscode_mcp = _vscode_user_mcp_path(home, plat, app_data=app_data)
        _merge_json_server(
            vscode_mcp, "servers", "brk-token-carry",
            {"type": "stdio", **_mcp_entry("copilot", rt, python_exe, src_path)}, updated, backups, dry_run=dry_run,
        )

    if "kiro" in chosen:
        entry = _mcp_entry("kiro", rt, python_exe, src_path)
        kiro_cfg = {
            **entry,
            "disabled": False,
            "autoApprove": ["kb_brief", "kb_confirm", "kb_save", "kb_recall", "kb_export", "repo_map", "read_slice", "session_metrics", "get_stats"],
        }
        _merge_json_server(
            home / ".kiro" / "settings" / "mcp.json", "mcpServers", "brk-token-carry",
            kiro_cfg, updated, backups, dry_run=dry_run,
        )
        _write(home / ".kiro" / "steering" / "brk-token-carry.md", "---\ninclusion: always\n---\n" + CORE_RULES, overwrite, created, skipped, dry_run=dry_run)
        _write(home / ".kiro" / "settings" / "kiroignore", IGNORE_BODY, overwrite, created, skipped, dry_run=dry_run)
        stats_cmd = (
            f"PYTHONPATH={src_path} {python_exe} -m brk_token_carry.cli stats"
            if rt == "python"
            else " ".join([entry["command"], *entry["args"][:-1], "stats"])
        )
        kiro_hook = {
            "version": "v1",
            "hooks": [
                {
                    "name": "BRK Token Carry Global Stats",
                    "trigger": "Stop",
                    "action": {"type": "command", "command": stats_cmd},
                }
            ],
        }
        _write(home / ".kiro" / "hooks" / "brk-token-carry.json", json.dumps(kiro_hook, indent=2) + "\n", overwrite, created, skipped, dry_run=dry_run)

    return {
        "home": str(home), "hosts": chosen, "runtime": rt, "dry_run": dry_run,
        "updated": updated, "created": created, "skipped": skipped, "backups": backups,
    }
