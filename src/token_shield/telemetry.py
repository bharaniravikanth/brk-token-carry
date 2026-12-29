"""Local JSONL telemetry tracking raw vs returned tokens across all 4 AI coding hosts."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

STATE_DIR = Path(os.environ.get("TOKEN_SHIELD_HOME", Path.home() / ".token-shield"))
TELEMETRY_FILE = STATE_DIR / "telemetry.jsonl"


def estimate_tokens(text: str) -> int:
    """Fast heuristic (~4 chars/token for mixed English + code)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def record(
    tool: str,
    raw_chars: int,
    sent_chars: int,
    host: str | None = None,
    route: str = "local",
    note: str = "",
) -> dict:
    """Append one compact telemetry event to telemetry.jsonl."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    raw_tok = max(0, (raw_chars + 3) // 4)
    sent_tok = max(0, (sent_chars + 3) // 4)
    saved_tok = max(0, raw_tok - sent_tok)
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "host": host or os.environ.get("TOKEN_SHIELD_HOST", "cli"),
        "tool": tool,
        "route": route,
        "raw_chars": raw_chars,
        "sent_chars": sent_chars,
        "raw_est_tokens": raw_tok,
        "sent_est_tokens": sent_tok,
        "saved_est_tokens": saved_tok,
    }
    if note:
        entry["note"] = note[:120]
    with TELEMETRY_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def summarize() -> dict:
    """Aggregate telemetry across hosts and tools."""
    if not TELEMETRY_FILE.exists():
        return {"calls": 0, "raw_est_tokens": 0, "sent_est_tokens": 0, "saved_est_tokens": 0, "pct_saved": 0.0, "by_host": {}, "by_tool": {}}

    by_host: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "raw": 0, "sent": 0, "saved": 0})
    by_tool: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "raw": 0, "sent": 0, "saved": 0})
    total_calls = total_raw = total_sent = total_saved = 0

    for line in TELEMETRY_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        raw = int(ev.get("raw_est_tokens", 0))
        sent = int(ev.get("sent_est_tokens", 0))
        saved = int(ev.get("saved_est_tokens", 0))
        h = str(ev.get("host", "unknown"))
        t = str(ev.get("tool", "unknown"))
        total_calls += 1
        total_raw += raw
        total_sent += sent
        total_saved += saved
        for bucket in (by_host[h], by_tool[t]):
            bucket["calls"] += 1
            bucket["raw"] += raw
            bucket["sent"] += sent
            bucket["saved"] += saved

    pct = round((total_saved / total_raw) * 100.0, 1) if total_raw else 0.0
    return {
        "calls": total_calls,
        "raw_est_tokens": total_raw,
        "sent_est_tokens": total_sent,
        "saved_est_tokens": total_saved,
        "pct_saved": pct,
        "by_host": dict(by_host),
        "by_tool": dict(by_tool),
    }


def format_stats_table(stats: dict) -> str:
    if stats["calls"] == 0:
        return "No telemetry recorded yet. Run `token-shield run -- <cmd>` or call an MCP tool."
    lines = [
        "token-shield Telemetry Summary (est. ~4 chars/token)",
        "=" * 54,
        f"Total Calls : {stats['calls']}",
        f"Raw Tokens  : {stats['raw_est_tokens']:,}",
        f"Sent Tokens : {stats['sent_est_tokens']:,}",
        f"Saved Tokens: {stats['saved_est_tokens']:,} ({stats['pct_saved']}%)",
        "",
        "By Tool:",
    ]
    for tool, b in sorted(stats["by_tool"].items(), key=lambda kv: kv[1]["saved"], reverse=True):
        pct = round((b["saved"] / b["raw"]) * 100.0, 1) if b["raw"] else 0.0
        lines.append(f"  - {tool:18s} calls={b['calls']:<4d} raw={b['raw']:>7,} sent={b['sent']:>7,} saved={b['saved']:>7,} ({pct}%)")
    lines.append("\nBy Host:")
    for host, b in sorted(stats["by_host"].items(), key=lambda kv: kv[1]["saved"], reverse=True):
        pct = round((b["saved"] / b["raw"]) * 100.0, 1) if b["raw"] else 0.0
        lines.append(f"  - {host:18s} calls={b['calls']:<4d} saved={b['saved']:>7,} ({pct}%)")
    return "\n".join(lines)
