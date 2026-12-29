"""Compact noisy CLI output (mvn, pytest, npm, ffmpeg, blender) to save context tokens."""

from __future__ import annotations

import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import telemetry

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
CR_PROGRESS_RE = re.compile(r"^.*\r(?=[^\n])")
ERROR_HINT_RE = re.compile(
    r"(error|exception|traceback|failed|failure|fatal|warn(ing)?|syntaxerror|typeerror|"
    r"assertionerror|cannot find|not found|command exited|build failure|npm err!)",
    re.IGNORECASE,
)
NOISE_RE = re.compile(
    r"^(\s*$|\[[=\-\s>#]+\]\s*\d+%|\d+/\d+\s+\[|downloading|progress:|frame=\s*\d+|elapsed=|"
    r"info:\s+downloading|copying|extracting)",
    re.IGNORECASE,
)


def compact_text(raw: str, max_errors: int = 20, tail_lines: int = 20, max_chars: int = 3200) -> str:
    """Strip ANSI/progress noise, deduplicate repeats, keep error lines + compact tail."""
    cleaned: list[str] = []
    seen_last = None
    repeat_count = 0

    for line in raw.replace("\r\n", "\n").split("\n"):
        if "\r" in line:
            line = line.split("\r")[-1]
        line = ANSI_RE.sub("", line).rstrip()
        if not line.strip():
            continue
        if NOISE_RE.match(line) and not ERROR_HINT_RE.search(line):
            continue
        if line == seen_last:
            repeat_count += 1
            continue
        if repeat_count > 0:
            cleaned.append(f"  ... (repeated {repeat_count} more time(s))")
            repeat_count = 0
        seen_last = line
        cleaned.append(line)
    if repeat_count > 0:
        cleaned.append(f"  ... (repeated {repeat_count} more time(s))")

    # Keep short outputs intact
    joined_clean = "\n".join(cleaned)
    if len(joined_clean) <= max_chars and len(cleaned) <= max_errors + tail_lines:
        return joined_clean

    err_lines: list[str] = []
    seen_err: set[str] = set()
    for ln in cleaned:
        if ERROR_HINT_RE.search(ln):
            key = ln[:160]
            if key not in seen_err:
                seen_err.add(key)
                err_lines.append(ln[:240])
            if len(err_lines) >= max_errors:
                break

    tail = [ln[:240] for ln in cleaned[-tail_lines:]]
    parts: list[str] = []
    if err_lines:
        parts.append(f"[key signals: {len(err_lines)}]")
        parts.extend(err_lines)
    if tail:
        parts.append(f"[tail: last {len(tail)} lines]")
        parts.extend(tail)

    out = "\n".join(parts)
    if len(out) > max_chars:
        out = out[:max_chars] + "\n... [truncated]"
    return out


def run_compact(
    command: str | list[str],
    cwd: str | None = None,
    timeout: int = 300,
    max_errors: int = 20,
    tail_lines: int = 20,
    host: str | None = None,
) -> dict:
    """Execute command, archive full raw log to ~/.brk-token-carry/logs/, return compact summary."""
    log_dir = telemetry.STATE_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    log_path = log_dir / f"cmd_{stamp}.log"

    use_shell = isinstance(command, str)
    proc = subprocess.run(
        command,
        cwd=cwd,
        shell=use_shell,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        timeout=timeout,
    )
    raw = proc.stdout or ""
    log_path.write_text(raw, encoding="utf-8")

    compact = compact_text(raw, max_errors=max_errors, tail_lines=tail_lines)
    header = f"exit={proc.returncode} raw_lines={raw.count(chr(10)) + (1 if raw else 0)} raw_chars={len(raw)} log={log_path}"
    output = f"{header}\n{compact}" if compact else header

    ev = telemetry.record(
        tool="run_compact",
        raw_chars=len(raw),
        sent_chars=len(output),
        host=host,
        route="local",
        note=command if isinstance(command, str) else " ".join(command),
    )
    return {
        "exit_code": proc.returncode,
        "log_path": str(log_path),
        "output": output,
        "saved_est_tokens": ev["saved_est_tokens"],
    }
