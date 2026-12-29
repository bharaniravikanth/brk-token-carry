"""Generate minimal token-saving configs for Claude Code, Gemini/Antigravity, GitHub Copilot, and AWS Kiro."""

from __future__ import annotations

import json
import sys
from pathlib import Path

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
1. START EVERY SESSION by calling `kb_brief` — reuse verified repo understanding instead of re-learning it.
2. When you discover a non-obvious fact, command, arch note, or gotcha, call `kb_save` with `source_files` + `tokens_burnt`.
3. Only re-read files flagged `[STALE]` by `kb_brief`/`kb_recall`; call `repo_map` before reading unfamiliar dirs.
4. Call `read_slice(path, start, end)` instead of dumping full files; skip `UNCHANGED` cached slices.
5. Wrap noisy builds/tests (`mvn`, `pytest`, `npm`, `ffmpeg`, `blender`) with `run_compact`.
6. Offload summaries, JSON extract, commit msgs & diff triage to `local_worker`; disable idle MCP servers.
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
  Reduce LLM input/output tokens across Claude Code, Gemini/Antigravity, GitHub Copilot, and AWS Kiro.
  Use when summarizing noisy build/test logs, indexing a repo before reading files, reading cached line
  slices, offloading boilerplate/JSON tasks to local Ollama (qwen2.5:7b) or Gemini, or creating a compact
  HANDOFF.md checkpoint.
---

# token-shield Workflow (Carry Forward Understanding + Up to 95%+ Cloud-Token Reduction)
1. Start lean: call `kb_brief()` FIRST so verified architecture, commands, and gotchas carry forward from earlier sessions (`[FRESH]` = trust it, `[STALE]` = re-read only that modified file!).
2. Persist once: whenever you burn tokens discovering a non-obvious fact or trap, call `kb_save(key, summary, source_files=[...], tokens_burnt=...)` so future sessions across ALL 4 hosts never re-burn those tokens.
3. Block noise: keep `.claudeignore`/`.geminiignore`/`.copilotignore`/`.kiroignore` excluding binaries, renders, media & secrets.
4. Index & slice: call `repo_map(root)` (up to ~97.3% smaller) and `read_slice(path, start_line, end_line)` (SHA-256 cached).
5. Compact logs & offload grunt work: use `run_compact(command)` and `local_worker(task, file_path)` (Ollama / OpenAI-compat / Gemini).
6. Measure carry-forward ROI: call `get_stats()` or run `token-shield stats`.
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


def _mcp_entry(host: str, python_exe: str, src_path: str) -> dict:
    return {
        "command": python_exe,
        "args": ["-m", "token_shield.mcp_server"],
        "env": {
            "PYTHONPATH": src_path,
            "TOKEN_SHIELD_HOST": host,
        },
    }


def _write(path: Path, content: str, overwrite: bool, created: list[str], skipped: list[str]) -> None:
    if path.exists() and not overwrite:
        skipped.append(str(path))
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    created.append(str(path))


def init_workspace(target_dir: str | Path, hosts: list[str] | None = None, overwrite: bool = False) -> dict:
    """Scaffold token-shield rules, ignore files, hooks, and MCP configs for chosen hosts."""
    root = Path(target_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    chosen = hosts or ["claude", "gemini", "copilot", "kiro"]
    if "all" in chosen:
        chosen = ["claude", "gemini", "copilot", "kiro"]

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
                    "autoApprove": ["kb_brief", "kb_recall", "repo_map", "read_slice", "get_stats"],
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
