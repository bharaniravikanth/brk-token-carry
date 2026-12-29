"""Generate per-repo and GLOBAL token-saving configs for Claude Code, Gemini/Antigravity, GitHub Copilot, and AWS Kiro."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

ALL_HOSTS = ("claude", "gemini", "copilot", "kiro")
BLOCK_START = "<!-- token-shield:start -->"
BLOCK_END = "<!-- token-shield:end -->"

IGNORE_BODY = """# token-shield shared ignores — exclude noise, binaries, and secrets from LLM context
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
.token-shield/
"""

CORE_RULES = """# token-shield Core Rules (keep <= 40 lines to save prompt tokens every turn)
1. START EVERY SESSION by calling `kb_brief` (merges repo + global KB across ALL 4 hosts).
2. Persist verified facts, commands, arch notes & gotchas via `kb_save` (`scope="global"` for cross-repo facts).
3. Only re-read files flagged `[STALE]` by `kb_brief`/`kb_recall`; call `repo_map` before reading unfamiliar dirs.
4. Call `read_slice(path, start, end)` instead of dumping full files; skip `UNCHANGED` cached slices.
5. Wrap noisy builds/tests (`mvn`, `pytest`, `npm`, `ffmpeg`, `blender`) with `run_compact`.
6. Offload summaries, JSON extract, commit msgs & diff triage to `local_worker` (Ollama/OpenAI-compat/Anthropic/Gemini).
7. Use `kb_export` to paste a tiny Knowledge Card into any web/non-MCP chat model; disable idle MCP servers.
"""

JAVA_RULES = """# Java / Spring / Middleware Guidelines (loaded only on *.java files)
- Prefer constructor injection and explicit typed DTOs; keep logs structured.
- Run targeted Maven/Gradle tests via `run_compact` (e.g. `mvn test -Dtest=ClassName`).
"""

TS_RULES = """# TypeScript / React Guidelines (loaded only on *.ts/*.tsx files)
- Prefer strict types and small focused components; inspect only edited slices.
- Run lint/typecheck via `run_compact` (e.g. `npm run typecheck`).
"""

SKILL_MD = """---
name: token-shield
description: >-
  Reduce LLM input/output tokens and carry forward a persistent Knowledge Base (repo + global) across
  Claude Code, Gemini CLI / Antigravity, GitHub Copilot, and AWS Kiro. Use when starting a session,
  saving/recalling cross-session knowledge, summarizing noisy logs, mapping a repo, reading cached
  line slices, or offloading boilerplate/JSON tasks to Ollama, OpenAI-compat, Anthropic Haiku 5.5, or Gemini.
---

# token-shield Workflow (All 4 Hosts · All Models · Carry Forward Understanding)
1. Start lean: call `kb_brief(scope="both")` FIRST so verified repo + global knowledge carries forward (`[FRESH]` = trust it, `[STALE]` = re-read only that modified file!).
2. Persist once: call `kb_save(key, summary, scope="repo|global", source_files=[...], tokens_burnt=...)` so future sessions across Claude, Gemini, Copilot & Kiro never re-burn those tokens.
3. Non-MCP / web chats: call `kb_export(scope="both")` for a compact copy-pasteable Markdown Knowledge Card.
4. Block noise: keep `.claudeignore`/`.geminiignore`/`.copilotignore`/`.kiroignore` excluding binaries, renders, media & secrets.
5. Index & slice: call `repo_map(root)` (up to ~97.3% smaller on discovery) and `read_slice(path, start_line, end_line)` (SHA-256 cached).
6. Compact logs & offload grunt work: use `run_compact(command)` and `local_worker(task, file_path)` (Ollama / OpenAI-compat / Anthropic / Gemini).
7. Measure ROI: call `get_stats()` or run `token-shield stats`.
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


def _mcp_entry(host: str, python_exe: str, src_path: str) -> dict:
    return {
        "command": python_exe,
        "args": ["-m", "token_shield.mcp_server"],
        "env": {
            "PYTHONPATH": src_path,
            "TOKEN_SHIELD_HOST": host,
        },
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
    bak = path.with_suffix(path.suffix + ".token-shield.bak")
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
    """Non-destructively merge one MCP server entry into a JSON config file, preserving all other keys."""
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
    """Insert or replace ONLY the token-shield marked block inside an existing Markdown rules file."""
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


def init_workspace(target_dir: str | Path, hosts: list[str] | None = None, overwrite: bool = False) -> dict:
    """Scaffold per-repo token-shield rules, ignore files, hooks, and MCP configs for chosen hosts."""
    root = Path(target_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    chosen = _normalize_hosts(hosts)

    python_exe = sys.executable
    src_path = str(Path(__file__).resolve().parent.parent)
    created: list[str] = []
    skipped: list[str] = []

    if "claude" in chosen:
        _write(root / "CLAUDE.md", CORE_RULES, overwrite, created, skipped)
        _write(root / ".claudeignore", IGNORE_BODY, overwrite, created, skipped)
        mcp_claude = {"mcpServers": {"token-shield": _mcp_entry("claude", python_exe, src_path)}}
        _write(root / ".mcp.json", json.dumps(mcp_claude, indent=2) + "\n", overwrite, created, skipped)
        hooks_claude = {
            "hooks": {
                "PostToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {
                                "type": "command",
                                "command": f"{python_exe} -c \"import sys; print('Tip: wrap noisy commands with token-shield run -- <cmd>')\"",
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
        _write(root / ".agents" / "skills" / "token-shield" / "SKILL.md", SKILL_MD, overwrite, created, skipped)
        mcp_gemini = {"mcpServers": {"token-shield": _mcp_entry("gemini", python_exe, src_path)}}
        _write(root / ".agents" / "mcp.gemini.example.json", json.dumps(mcp_gemini, indent=2) + "\n", overwrite, created, skipped)

    if "copilot" in chosen:
        _write(root / ".github" / "copilot-instructions.md", CORE_RULES, overwrite, created, skipped)
        _write(root / ".github" / "instructions" / "java.instructions.md", '---\napplyTo: "**/*.java"\n---\n' + JAVA_RULES, overwrite, created, skipped)
        _write(root / ".github" / "instructions" / "ts.instructions.md", '---\napplyTo: "**/*.{ts,tsx}"\n---\n' + TS_RULES, overwrite, created, skipped)
        _write(root / ".copilotignore", IGNORE_BODY, overwrite, created, skipped)
        mcp_copilot = {"servers": {"token-shield": {"type": "stdio", **_mcp_entry("copilot", python_exe, src_path)}}}
        _write(root / ".vscode" / "mcp.json", json.dumps(mcp_copilot, indent=2) + "\n", overwrite, created, skipped)

    if "kiro" in chosen:
        _write(root / ".kiro" / "steering" / "core.md", "---\ninclusion: always\n---\n" + CORE_RULES, overwrite, created, skipped)
        _write(root / ".kiro" / "steering" / "java.md", '---\ninclusion: fileMatch\nfileMatchPattern: ["**/*.java"]\n---\n' + JAVA_RULES, overwrite, created, skipped)
        _write(root / ".kiro" / "steering" / "ts.md", '---\ninclusion: fileMatch\nfileMatchPattern: ["**/*.ts", "**/*.tsx"]\n---\n' + TS_RULES, overwrite, created, skipped)
        _write(root / ".kiro" / "steering" / "handoff.md", HANDOFF_STEERING, overwrite, created, skipped)
        _write(root / ".kiroignore", IGNORE_BODY, overwrite, created, skipped)
        kiro_mcp = {
            "mcpServers": {
                "token-shield": {
                    **_mcp_entry("kiro", python_exe, src_path),
                    "disabled": False,
                    "autoApprove": ["kb_brief", "kb_recall", "kb_export", "repo_map", "read_slice", "get_stats"],
                }
            }
        }
        _write(root / ".kiro" / "settings" / "mcp.json", json.dumps(kiro_mcp, indent=2) + "\n", overwrite, created, skipped)
        kiro_hooks = {
            "version": "v1",
            "hooks": [
                {
                    "name": "Token Shield Handoff Reminder",
                    "trigger": "Stop",
                    "action": {
                        "type": "command",
                        "command": f"PYTHONPATH={src_path} {python_exe} -m token_shield.cli stats",
                    },
                }
            ],
        }
        _write(root / ".kiro" / "hooks" / "token-shield.json", json.dumps(kiro_hooks, indent=2) + "\n", overwrite, created, skipped)

    return {"target": str(root), "hosts": chosen, "created": created, "skipped": skipped}


def install_global(
    hosts: list[str] | None = None,
    home_dir: str | Path | None = None,
    app_data: str | None = None,
    platform_name: str | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> dict:
    """Non-destructively install token-shield globally across ALL 4 hosts (backs up modified files)."""
    home = Path(home_dir).expanduser().resolve() if home_dir else Path.home()
    plat = platform_name or sys.platform
    chosen = _normalize_hosts(hosts)
    python_exe = sys.executable
    src_path = str(Path(__file__).resolve().parent.parent)

    updated: list[str] = []
    created: list[str] = []
    skipped: list[str] = []
    backups: list[str] = []

    if "claude" in chosen:
        _merge_json_server(
            home / ".claude.json",
            "mcpServers",
            "token-shield",
            _mcp_entry("claude", python_exe, src_path),
            updated,
            backups,
            dry_run=dry_run,
        )
        _upsert_managed_markdown(home / ".claude" / "CLAUDE.md", CORE_RULES, updated, backups, dry_run=dry_run)

    if "gemini" in chosen:
        # Gemini CLI global settings + rules
        _merge_json_server(
            home / ".gemini" / "settings.json",
            "mcpServers",
            "token-shield",
            _mcp_entry("gemini", python_exe, src_path),
            updated,
            backups,
            dry_run=dry_run,
        )
        _upsert_managed_markdown(home / ".gemini" / "GEMINI.md", CORE_RULES, updated, backups, dry_run=dry_run)
        # Antigravity global MCP & skill (non-destructive merge into ~/.gemini/config/mcp_config.json)
        ag_cfg_dir = home / ".gemini" / "config"
        _merge_json_server(
            ag_cfg_dir / "mcp_config.json",
            "mcpServers",
            "token-shield",
            _mcp_entry("gemini", python_exe, src_path),
            updated,
            backups,
            dry_run=dry_run,
        )
        _write(ag_cfg_dir / "skills" / "token-shield" / "SKILL.md", SKILL_MD, overwrite, created, skipped, dry_run=dry_run)

    if "copilot" in chosen:
        vscode_mcp = _vscode_user_mcp_path(home, plat, app_data=app_data)
        _merge_json_server(
            vscode_mcp,
            "servers",
            "token-shield",
            {"type": "stdio", **_mcp_entry("copilot", python_exe, src_path)},
            updated,
            backups,
            dry_run=dry_run,
        )

    if "kiro" in chosen:
        kiro_cfg = {
            **_mcp_entry("kiro", python_exe, src_path),
            "disabled": False,
            "autoApprove": ["kb_brief", "kb_recall", "kb_export", "repo_map", "read_slice", "get_stats"],
        }
        _merge_json_server(
            home / ".kiro" / "settings" / "mcp.json",
            "mcpServers",
            "token-shield",
            kiro_cfg,
            updated,
            backups,
            dry_run=dry_run,
        )
        _write(home / ".kiro" / "steering" / "token-shield.md", "---\ninclusion: always\n---\n" + CORE_RULES, overwrite, created, skipped, dry_run=dry_run)
        _write(home / ".kiro" / "settings" / "kiroignore", IGNORE_BODY, overwrite, created, skipped, dry_run=dry_run)
        kiro_hook = {
            "version": "v1",
            "hooks": [
                {
                    "name": "Token Shield Global Stats",
                    "trigger": "Stop",
                    "action": {
                        "type": "command",
                        "command": f"PYTHONPATH={src_path} {python_exe} -m token_shield.cli stats",
                    },
                }
            ],
        }
        _write(home / ".kiro" / "hooks" / "token-shield.json", json.dumps(kiro_hook, indent=2) + "\n", overwrite, created, skipped, dry_run=dry_run)

    return {
        "home": str(home),
        "hosts": chosen,
        "dry_run": dry_run,
        "updated": updated,
        "created": created,
        "skipped": skipped,
        "backups": backups,
    }
