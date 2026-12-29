"""Local JSONL telemetry tracking raw, burnt (sent), saved, and session-level tokens across all hosts."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

STATE_DIR = Path(os.environ.get("BRK_TOKEN_CARRY_HOME", Path.home() / ".brk-token-carry"))
TELEMETRY_FILE = STATE_DIR / "telemetry.jsonl"
DEFAULT_BUDGET = 200_000
SESSION_GAP_SECONDS = 30 * 60  # group legacy events lacking session_id into 30-min sessions


def estimate_tokens(text: str) -> int:
    """Fast heuristic (~4 chars/token for mixed English + code)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def current_session_id(explicit: str | None = None, host: str | None = None) -> str:
    """Return active session ID from arg, BRK_TOKEN_CARRY_SESSION, or host+date fallback."""
    if explicit and explicit.strip():
        return explicit.strip()
    env_sid = os.environ.get("BRK_TOKEN_CARRY_SESSION", "").strip()
    if env_sid:
        return env_sid
    h = (host or os.environ.get("BRK_TOKEN_CARRY_HOST", "cli")).strip() or "cli"
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"{h}-{day}"


def record(
    tool: str,
    raw_chars: int,
    sent_chars: int,
    host: str | None = None,
    route: str = "local",
    note: str = "",
    session_id: str | None = None,
) -> dict:
    """Append one compact telemetry event to telemetry.jsonl."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    raw_tok = max(0, (raw_chars + 3) // 4)
    sent_tok = max(0, (sent_chars + 3) // 4)
    saved_tok = max(0, raw_tok - sent_tok)
    used_host = host or os.environ.get("BRK_TOKEN_CARRY_HOST", "cli")
    sid = current_session_id(session_id, used_host)
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "session_id": sid,
        "host": used_host,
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


def _parse_ts(ts_str: str) -> float | None:
    if not ts_str:
        return None
    s = ts_str.strip()
    try:
        if s.endswith("Z") and s[:-1].isdigit():
            return float(s[:-1])
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def load_events() -> list[dict]:
    """Read all valid telemetry events from TELEMETRY_FILE."""
    if not TELEMETRY_FILE.exists():
        return []
    events: list[dict] = []
    for line in TELEMETRY_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
            if isinstance(ev, dict):
                events.append(ev)
        except json.JSONDecodeError:
            continue
    return events


def group_sessions(events: list[dict] | None = None, budget: int = DEFAULT_BUDGET) -> dict:
    """Group events into sessions with Available, Burnt (sent), and Saved token totals."""
    rows = load_events() if events is None else events
    budget_val = max(1, int(budget))
    last_ts_by_host: dict[str, float] = {}
    auto_idx_by_host: dict[str, int] = defaultdict(int)
    sessions_map: dict[str, dict] = {}
    normalized: list[dict] = []

    for ev in rows:
        host = str(ev.get("host", "unknown"))
        ts_val = _parse_ts(str(ev.get("ts", "")))
        sid = str(ev.get("session_id") or "").strip()
        if not sid:
            prev = last_ts_by_host.get(host)
            if prev is None or ts_val is None or (ts_val - prev) > SESSION_GAP_SECONDS:
                auto_idx_by_host[host] += 1
            if ts_val is not None:
                last_ts_by_host[host] = ts_val
            sid = f"{host}-s{auto_idx_by_host[host]}"
        raw = int(ev.get("raw_est_tokens", 0))
        burnt = int(ev.get("sent_est_tokens", 0))
        saved = int(ev.get("saved_est_tokens", 0))
        tool = str(ev.get("tool", "unknown"))
        route = str(ev.get("route", "local"))
        ts_str = str(ev.get("ts", ""))

        norm_ev = {
            "ts": ts_str,
            "session_id": sid,
            "host": host,
            "tool": tool,
            "route": route,
            "raw": raw,
            "burnt": burnt,
            "saved": saved,
            "note": str(ev.get("note", "")),
        }
        normalized.append(norm_ev)

        sess = sessions_map.get(sid)
        if sess is None:
            sess = {
                "session_id": sid,
                "hosts": [],
                "started_at": ts_str,
                "last_at": ts_str,
                "calls": 0,
                "raw": 0,
                "burnt": 0,
                "saved": 0,
                "by_tool": defaultdict(lambda: {"calls": 0, "raw": 0, "burnt": 0, "saved": 0}),
            }
            sessions_map[sid] = sess
        if host not in sess["hosts"]:
            sess["hosts"].append(host)
        if ts_str and (not sess["started_at"] or ts_str < sess["started_at"]):
            sess["started_at"] = ts_str
        if ts_str and ts_str > sess["last_at"]:
            sess["last_at"] = ts_str
        sess["calls"] += 1
        sess["raw"] += raw
        sess["burnt"] += burnt
        sess["saved"] += saved
        tb = sess["by_tool"][tool]
        tb["calls"] += 1
        tb["raw"] += raw
        tb["burnt"] += burnt
        tb["saved"] += saved

    sessions_list: list[dict] = []
    for sess in sessions_map.values():
        burnt = sess["burnt"]
        raw = sess["raw"]
        saved = sess["saved"]
        available = max(0, budget_val - burnt)
        pct_saved = round((saved / raw) * 100.0, 1) if raw else 0.0
        pct_used = round(min(100.0, (burnt / budget_val) * 100.0), 1)
        sessions_list.append({
            "session_id": sess["session_id"],
            "hosts": sess["hosts"],
            "started_at": sess["started_at"],
            "last_at": sess["last_at"],
            "calls": sess["calls"],
            "budget": budget_val,
            "available": available,
            "raw": raw,
            "burnt": burnt,
            "saved": saved,
            "pct_saved": pct_saved,
            "pct_used": pct_used,
            "by_tool": dict(sess["by_tool"]),
        })

    sessions_list.sort(key=lambda s: s["last_at"], reverse=True)
    return {"budget": budget_val, "sessions": sessions_list, "events": normalized}


def summarize() -> dict:
    """Aggregate telemetry across hosts and tools."""
    events = load_events()
    if not events:
        return {"calls": 0, "raw_est_tokens": 0, "sent_est_tokens": 0, "saved_est_tokens": 0, "pct_saved": 0.0, "by_host": {}, "by_tool": {}}

    by_host: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "raw": 0, "sent": 0, "saved": 0})
    by_tool: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "raw": 0, "sent": 0, "saved": 0})
    total_calls = total_raw = total_sent = total_saved = 0

    for ev in events:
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
        return "No telemetry recorded yet. Run `brk-token-carry run -- <cmd>` or call an MCP tool."
    lines = [
        "brk-token-carry Telemetry Summary (est. ~4 chars/token)",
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
