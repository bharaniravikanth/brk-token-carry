"""Comfy-style local node-graph & card dashboard for session tokens (Available, Burnt, Saved).

Zero external dependencies: pure stdlib `http.server` serving a single self-contained HTML page
that works completely offline and polls local telemetry + KB JSON files every 3 seconds.
"""

from __future__ import annotations

import json
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import knowledge_store, telemetry

BUDGET_FILE_NAME = "ui_budget.json"
HOST_BUDGET_PRESETS = {
    "default": 200_000,
    "claude": 200_000,
    "antigravity": 1_048_576,
    "gemini": 1_048_576,
    "copilot": 128_000,
    "kiro": 200_000,
}


def _parse_int_budget(raw: str | None) -> int | None:
    s = (raw or "").strip().lower().replace(",", "").replace("_", "")
    if not s:
        return None
    if s.endswith("m") and s[:-1].isdigit():
        val = int(s[:-1]) * 1_048_576
        return val if val > 0 else None
    if s.endswith("k") and s[:-1].isdigit():
        val = int(s[:-1]) * 1_000
        return val if val > 0 else None
    return int(s) if s.isdigit() and int(s) > 0 else None


def detect_host(explicit_host: str | None = None) -> str:
    """Detect active AI host from explicit arg, BRK_TOKEN_CARRY_HOST, or documented host env vars."""
    if explicit_host and explicit_host.strip() and explicit_host.strip().lower() != "cli":
        return explicit_host.strip().lower()
    env_host = os.environ.get("BRK_TOKEN_CARRY_HOST", "").strip().lower()
    if env_host and env_host != "cli":
        return env_host
    # Check Antigravity before VS Code because Antigravity is VS Code-based.
    if os.environ.get("ANTIGRAVITY_AGENT") or os.environ.get("ANTIGRAVITY_GEMINI_DIR") or os.environ.get("ANTIGRAVITY_VSCODE_HOST"):
        return "antigravity"
    if os.environ.get("GEMINI_CLI") or os.environ.get("GEMINI_CLI_VERSION") or os.environ.get("GEMINI_CLI_HOME"):
        return "gemini"
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT") or os.environ.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS"):
        return "claude"
    term_prog = os.environ.get("TERM_PROGRAM", "").strip().lower()
    if os.environ.get("KIRO_SESSION") or os.environ.get("KIRO_TERM") or term_prog == "kiro":
        return "kiro"
    if term_prog == "vscode" or os.environ.get("VSCODE_PID"):
        return "copilot"
    return "default"


def _host_reported_budget() -> tuple[int, str] | None:
    """Read documented per-host context-window env vars when available."""
    claude_max = _parse_int_budget(os.environ.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS"))
    if claude_max:
        return claude_max, "claude-env"
    if "[1m]" in os.environ.get("ANTHROPIC_MODEL", "").lower():
        return 1_048_576, "claude-1m"
    return None


def _budget_file() -> Path:
    return telemetry.STATE_DIR / BUDGET_FILE_NAME


def load_budget(default_budget: int | None = None, host: str | None = None) -> dict:
    detected = detect_host(host)
    env_budget = _parse_int_budget(os.environ.get("BRK_TOKEN_CARRY_BUDGET"))
    reported = _host_reported_budget()
    if default_budget is not None:
        base_budget, source = max(1, int(default_budget)), "override"
    elif env_budget is not None:
        base_budget, source = env_budget, "env"
    elif reported is not None:
        base_budget, source = reported
    else:
        base_budget = HOST_BUDGET_PRESETS.get(detected, telemetry.DEFAULT_BUDGET)
        source = detected if detected in HOST_BUDGET_PRESETS else "default"

    bf = _budget_file()
    data = {
        "default": base_budget,
        "source": source,
        "host": detected,
        "presets": dict(HOST_BUDGET_PRESETS),
    }
    if bf.exists():
        try:
            saved = json.loads(bf.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                if default_budget is None and env_budget is None and reported is None:
                    if int(saved.get("default", 0)) > 0:
                        data["default"] = int(saved["default"])
                        data["source"] = "saved"
                if isinstance(saved.get("presets"), dict):
                    data["presets"].update(saved["presets"])
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return data


def save_budget(budget: int, label: str = "default") -> dict:
    data = load_budget()
    clean = max(1000, int(budget))
    data["default"] = clean
    if label and label != "default":
        data["presets"][label] = clean
    bf = _budget_file()
    bf.parent.mkdir(parents=True, exist_ok=True)
    bf.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def build_snapshot(
    root: str | Path = ".",
    session_id: str | None = None,
    budget_override: int | None = None,
) -> dict:
    """Build complete dashboard payload for a chosen session (or all sessions combined)."""
    # Peek at the selected session's host when no explicit/env/saved budget exists.
    session_host_hint: str | None = None
    if not budget_override and session_id and session_id != "all":
        prelim = telemetry.group_sessions(budget=telemetry.DEFAULT_BUDGET)["sessions"]
        hit = next((s for s in prelim if s["session_id"] == session_id), None)
        if hit and hit.get("hosts"):
            h0 = str(hit["hosts"][0]).lower()
            if h0 in HOST_BUDGET_PRESETS:
                session_host_hint = h0

    budget_cfg = load_budget(host=session_host_hint)
    if budget_override:
        budget, budget_source = max(1, int(budget_override)), "override"
    else:
        budget, budget_source = int(budget_cfg["default"]), str(budget_cfg.get("source", "default"))
    grouped = telemetry.group_sessions(budget=budget)
    sessions = grouped["sessions"]
    events = grouped["events"]

    selected_id = session_id or ""
    if selected_id and selected_id != "all":
        filtered_events = [e for e in events if e["session_id"] == selected_id]
        active_sess = next((s for s in sessions if s["session_id"] == selected_id), None)
    else:
        selected_id = "all"
        filtered_events = events
        active_sess = None

    if active_sess is not None:
        raw_tok = active_sess["raw"]
        burnt_tok = active_sess["burnt"]
        saved_tok = active_sess["saved"]
        calls = active_sess["calls"]
        by_tool = active_sess["by_tool"]
        hosts = active_sess["hosts"]
    else:
        raw_tok = sum(e["raw"] for e in filtered_events)
        burnt_tok = sum(e["burnt"] for e in filtered_events)
        saved_tok = sum(e["saved"] for e in filtered_events)
        calls = len(filtered_events)
        by_tool: dict[str, dict[str, int]] = {}
        hosts = []
        for e in filtered_events:
            if e["host"] not in hosts:
                hosts.append(e["host"])
            b = by_tool.setdefault(e["tool"], {"calls": 0, "raw": 0, "burnt": 0, "saved": 0})
            b["calls"] += 1
            b["raw"] += e["raw"]
            b["burnt"] += e["burnt"]
            b["saved"] += e["saved"]

    available_tok = max(0, budget - burnt_tok)
    pct_saved = round((saved_tok / raw_tok) * 100.0, 1) if raw_tok else 0.0
    pct_used = round(min(100.0, (burnt_tok / budget) * 100.0), 1)
    by_host: dict[str, dict[str, int]] = {}
    for e in filtered_events:
        hb = by_host.setdefault(e["host"], {"calls": 0, "burnt": 0, "saved": 0})
        hb["calls"] += 1
        hb["burnt"] += e["burnt"]
        hb["saved"] += e["saved"]

    # Persistent SQLite KB summary (repo + global) + per-session confirmation status
    base = Path(root).expanduser().resolve()
    kb_st = knowledge_store.kb_status(base, scope="both", session_id=None if selected_id == "all" else selected_id)
    recent = list(reversed(filtered_events[-18:]))
    return {
        "project": base.name,
        "selected_session": selected_id,
        "budget": budget,
        "budget_source": budget_source,
        "presets": budget_cfg["presets"],
        "summary": {
            "available": available_tok,
            "burnt": burnt_tok,
            "saved": saved_tok,
            "raw": raw_tok,
            "calls": calls,
            "pct_saved": pct_saved,
            "pct_used": pct_used,
            "hosts": hosts,
        },
        "kb": {
            "repo_entries": kb_st["repo_entries"],
            "global_entries": kb_st["global_entries"],
            "query_log_count": kb_st.get("query_log_count", 0),
            "fresh": kb_st["fresh"],
            "stale": kb_st["stale"],
            "needs_confirm": kb_st["needs_confirm"],
            "active_session_id": kb_st["session_id"],
            "engine": kb_st["engine"],
            "total_saved_all_sessions": kb_st["total_saved_all_sessions"],
        },
        "by_tool": by_tool,
        "by_host": by_host,
        "sessions": sessions,
        "recent": recent,
        "estimate_note": "Heuristic ~4 chars/token. Check your provider's usage billing for exact totals.",
    }


def format_session_metrics_text(snap: dict) -> str:
    """Compact text readout for MCP `session_metrics` tool calls."""
    s = snap["summary"]
    lines = [
        f"[brk-token-carry Session Metrics | session={snap['selected_session']} | project={snap['project']}]",
        f"Tokens Available : {s['available']:,} / {snap['budget']:,} ({round(100.0 - s['pct_used'], 1)}% left)",
        f"Tokens Burnt     : {s['burnt']:,} ({s['pct_used']}% of budget)",
        f"Tokens Saved     : {s['saved']:,} ({s['pct_saved']}% vs {s['raw']:,} raw est.)",
        f"Calls / Hosts    : {s['calls']} calls | hosts={', '.join(s['hosts']) or 'none'}",
        f"KB Status        : repo={snap['kb']['repo_entries']} global={snap['kb']['global_entries']} (fresh={snap['kb']['fresh']} stale={snap['kb']['stale']})",
        "",
        "Recent Sessions:",
    ]
    for sess in snap["sessions"][:5]:
        lines.append(
            f"  - {sess['session_id']:22s} avail={sess['available']:>9,} burnt={sess['burnt']:>7,} saved={sess['saved']:>8,} ({sess['pct_saved']}%)"
        )
    if not snap["sessions"]:
        lines.append("  (No telemetry yet — run any brk-token-carry tool to populate.)")
    return "\n".join(lines)


HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>brk-token-carry · Comfy Token Board</title>
<style>
  :root {
    --bg: #15171e;
    --grid: #232734;
    --card: #1e212b;
    --card-2: #252936;
    --border: #313647;
    --text: #eef1f7;
    --muted: #98a2b8;
    --avail: #5eead4;
    --avail-soft: rgba(94, 234, 212, 0.14);
    --burnt: #fbbf24;
    --burnt-soft: rgba(251, 191, 36, 0.14);
    --saved: #6ee7b7;
    --saved-soft: rgba(110, 231, 183, 0.14);
    --kb: #c4b5fd;
    --wire: #4a5570;
    --danger: #fca5a5;
    --radius: 16px;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    color: var(--text);
    background-color: var(--bg);
    background-image: radial-gradient(var(--grid) 1.25px, transparent 1.25px);
    background-size: 24px 24px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
    min-height: 100vh;
    padding: 20px 22px 32px;
  }
  .topbar {
    display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between;
    background: rgba(30, 33, 43, 0.92);
    border: 1px solid var(--border); border-radius: var(--radius);
    padding: 12px 16px; margin-bottom: 18px;
    box-shadow: 0 10px 26px rgba(0, 0, 0, 0.28);
  }
  .brand { display: flex; align-items: center; gap: 10px; }
  .brand-dot {
    width: 11px; height: 11px; border-radius: 50%;
    background: var(--saved); box-shadow: 0 0 10px var(--saved);
  }
  .brand h1 { margin: 0; font-size: 16px; font-weight: 700; letter-spacing: -0.01em; }
  .brand .sub { font-size: 12px; color: var(--muted); }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  select, input[type="number"], button {
    background: var(--card-2); color: var(--text);
    border: 1px solid var(--border); border-radius: 10px;
    padding: 7px 11px; font-size: 12.5px; outline: none;
  }
  select:focus, input:focus { border-color: var(--avail); }
  button { cursor: pointer; transition: background 0.15s, border-color 0.15s; }
  button:hover { background: #2f3445; border-color: #464e68; }
  button.active { background: var(--avail-soft); border-color: var(--avail); color: var(--avail); }
  .badge {
    display: inline-flex; align-items: center; gap: 5px;
    font-size: 11px; padding: 3px 8px; border-radius: 999px;
    border: 1px solid var(--border); color: var(--muted); background: var(--card-2);
  }
  .badge.preview { border-color: var(--burnt); color: var(--burnt); background: var(--burnt-soft); }

  /* Comfy Node Canvas Row */
  .canvas-wrap {
    position: relative;
    margin-bottom: 18px;
  }
  .node-row {
    display: grid;
    grid-template-columns: repeat(4, minmax(210px, 1fr));
    gap: 26px;
    position: relative;
    z-index: 2;
  }
  @media (max-width: 1020px) { .node-row { grid-template-columns: repeat(2, 1fr); } .wires { display: none; } }
  @media (max-width: 600px) { .node-row { grid-template-columns: 1fr; } }
  .wires {
    position: absolute; inset: 0; width: 100%; height: 100%;
    pointer-events: none; z-index: 1;
  }
  .node {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    box-shadow: 0 12px 28px rgba(0, 0, 0, 0.25);
    overflow: hidden;
    position: relative;
  }
  .node-hdr {
    display: flex; align-items: center; justify-content: space-between;
    padding: 9px 14px; font-size: 11.5px; font-weight: 700; letter-spacing: 0.04em;
    text-transform: uppercase; color: var(--muted);
    border-bottom: 1px solid var(--border); background: rgba(255, 255, 255, 0.02);
  }
  .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; margin-right: 6px; }
  .node-body { padding: 14px 16px 16px; }
  .kpi { font-size: 32px; font-weight: 750; letter-spacing: -0.02em; line-height: 1.08; margin: 2px 0 6px; }
  .kpi.avail { color: var(--avail); }
  .kpi.burnt { color: var(--burnt); }
  .kpi.saved { color: var(--saved); }
  .kpi.kb { color: var(--kb); }
  .kpi-sub { font-size: 12px; color: var(--muted); }
  .bar-track {
    margin-top: 12px; height: 8px; border-radius: 999px;
    background: #14161d; overflow: hidden; border: 1px solid #2a2f3e;
  }
  .bar-fill { height: 100%; border-radius: 999px; transition: width 0.35s ease; }

  /* Lower Panels */
  .grid-2 {
    display: grid; grid-template-columns: 1.05fr 0.95fr; gap: 18px; margin-bottom: 18px;
  }
  @media (max-width: 960px) { .grid-2 { grid-template-columns: 1fr; } }
  .tool-row { margin-bottom: 11px; }
  .tool-meta { display: flex; justify-content: space-between; font-size: 12.5px; margin-bottom: 5px; }
  .tool-name { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; color: var(--text); }
  .tool-nums { color: var(--muted); font-size: 12px; }
  .pill-row { display: flex; flex-wrap: wrap; gap: 8px; }
  .pill {
    padding: 7px 11px; border-radius: 12px; background: var(--card-2);
    border: 1px solid var(--border); font-size: 12px; display: flex; gap: 7px; align-items: center;
  }
  .pill b { color: var(--saved); }
  table { width: 100%; border-collapse: collapse; font-size: 12.2px; }
  th { text-align: left; color: var(--muted); font-weight: 600; padding: 8px 10px; border-bottom: 1px solid var(--border); }
  td { padding: 8px 10px; border-bottom: 1px solid rgba(49, 54, 71, 0.55); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  td.plain { font-family: inherit; color: var(--muted); }
  tr:last-child td { border-bottom: none; }
  .footer { font-size: 11.5px; color: var(--muted); text-align: center; margin-top: 8px; }
  .session-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 16px; }
  .chip {
    padding: 5px 11px; border-radius: 999px; font-size: 12px; cursor: pointer;
    background: var(--card); border: 1px solid var(--border); color: var(--muted);
  }
  .chip.selected { color: var(--text); border-color: var(--avail); background: var(--avail-soft); }

  /* Clickable SQLite Explorer Graph & Drawer */
  #nodeKb { cursor: pointer; transition: border-color 0.15s, transform 0.15s; }
  #nodeKb:hover { border-color: var(--kb); transform: translateY(-2px); }
  .explorer-wrap { margin-top: 18px; }
  .exp-graph {
    display: grid;
    grid-template-columns: 230px 230px 1fr;
    gap: 28px;
    position: relative;
    padding: 16px 18px;
    border-bottom: 1px solid var(--border);
  }
  @media (max-width: 980px) { .exp-graph { grid-template-columns: 1fr; gap: 14px; } .exp-wires { display: none; } }
  .exp-col { display: flex; flex-direction: column; gap: 10px; position: relative; z-index: 2; }
  .exp-wires { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; z-index: 1; }
  .gnode {
    text-align: left; width: 100%;
    background: var(--card-2); border: 1px solid var(--border); border-radius: 12px;
    padding: 10px 13px; color: var(--text); cursor: pointer;
    transition: border-color 0.15s, background 0.15s, transform 0.12s;
  }
  .gnode:hover { border-color: var(--kb); background: #2c3142; transform: translateY(-1px); }
  .gnode.active { border-color: var(--kb); background: rgba(196, 181, 253, 0.13); box-shadow: 0 0 0 1px rgba(196, 181, 253, 0.35); }
  .gnode.active-avail { border-color: var(--avail); background: var(--avail-soft); }
  .gnode-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; font-size: 12.5px; font-weight: 700; }
  .gnode-sub { font-size: 11.2px; color: var(--muted); margin-top: 3px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .exp-col-lbl { font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); font-weight: 700; margin-bottom: 2px; }
  .exp-bars { display: flex; flex-direction: column; gap: 8px; }
  .hbar-btn {
    width: 100%; text-align: left; padding: 6px 10px; border-radius: 10px;
    background: rgba(255, 255, 255, 0.02); border: 1px solid var(--border);
  }
  .hbar-btn:hover, .hbar-btn.active { border-color: var(--avail); background: var(--avail-soft); }
  .hbar-top { display: flex; justify-content: space-between; font-size: 11.8px; margin-bottom: 4px; }
  .exp-toolbar {
    display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between;
    padding: 12px 18px; border-bottom: 1px solid var(--border);
  }
  .exp-search {
    min-width: 240px; flex: 1; max-width: 420px;
    background: #14161d; color: var(--text); border: 1px solid var(--border);
    border-radius: 10px; padding: 7px 11px; font-size: 12.5px;
  }
  .exp-search:focus { outline: none; border-color: var(--kb); }
  .entry-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
    gap: 12px; padding: 14px 18px 18px;
  }
  .ecard {
    text-align: left; background: var(--card-2); border: 1px solid var(--border);
    border-radius: 12px; padding: 12px 14px; cursor: pointer;
    transition: border-color 0.14s, transform 0.12s;
  }
  .ecard:hover { border-color: var(--kb); transform: translateY(-1px); background: #2c3142; }
  .ecard-badges { display: flex; flex-wrap: wrap; gap: 5px; margin-bottom: 7px; }
  .tag {
    font-size: 10.2px; font-weight: 700; padding: 2px 7px; border-radius: 999px;
    border: 1px solid var(--border); color: var(--muted); text-transform: uppercase; letter-spacing: 0.03em;
  }
  .tag.repo { color: #93c5fd; border-color: rgba(147, 197, 253, 0.4); background: rgba(147, 197, 253, 0.1); }
  .tag.global { color: #c4b5fd; border-color: rgba(196, 181, 253, 0.4); background: rgba(196, 181, 253, 0.1); }
  .tag.fresh { color: #6ee7b7; border-color: rgba(110, 231, 183, 0.4); background: rgba(110, 231, 183, 0.1); }
  .tag.stale { color: #fca5a5; border-color: rgba(252, 165, 165, 0.45); background: rgba(252, 165, 165, 0.12); }
  .tag.kind { color: #fde68a; border-color: rgba(253, 230, 138, 0.35); background: rgba(253, 230, 138, 0.08); }
  .ecard-key { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; font-weight: 700; color: var(--text); margin-bottom: 5px; word-break: break-word; }
  .ecard-sum { font-size: 12px; color: var(--muted); line-height: 1.42; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
  .ecard-foot { margin-top: 9px; display: flex; justify-content: space-between; font-size: 11px; color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .click-row { cursor: pointer; }
  .click-row:hover td { background: rgba(196, 181, 253, 0.07); }

  /* Detail Inspector Drawer */
  .drawer-backdrop {
    display: none; position: fixed; inset: 0; background: rgba(8, 10, 15, 0.62);
    z-index: 90; backdrop-filter: blur(2px);
  }
  .drawer-backdrop.open { display: block; }
  .drawer {
    position: fixed; top: 0; right: -560px; width: min(540px, 95vw); height: 100vh;
    background: #1a1d26; border-left: 1px solid var(--border);
    box-shadow: -16px 0 42px rgba(0, 0, 0, 0.5); z-index: 100;
    display: flex; flex-direction: column; transition: right 0.2s ease;
  }
  .drawer.open { right: 0; }
  .drawer-hdr {
    display: flex; align-items: flex-start; justify-content: space-between; gap: 12px;
    padding: 16px 18px; border-bottom: 1px solid var(--border); background: rgba(255, 255, 255, 0.02);
  }
  .drawer-title { font-size: 15px; font-weight: 700; word-break: break-word; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .drawer-body { padding: 16px 18px 28px; overflow-y: auto; flex: 1; display: flex; flex-direction: column; gap: 14px; }
  .kv-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; }
  .kv-box { background: var(--card-2); border: 1px solid var(--border); border-radius: 10px; padding: 8px 11px; }
  .kv-k { font-size: 10.5px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
  .kv-v { font-size: 12.2px; color: var(--text); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; margin-top: 2px; word-break: break-all; }
  .dsec-lbl { display: flex; justify-content: space-between; align-items: center; font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); font-weight: 700; margin-bottom: 6px; }
  .code-box {
    margin: 0; padding: 11px 13px; border-radius: 10px; background: #11131a;
    border: 1px solid var(--border); color: #e2e8f0; font-size: 12px; line-height: 1.48;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    white-space: pre-wrap; word-break: break-word; max-height: 300px; overflow-y: auto;
  }
  .tok-strip {
    display: grid; grid-template-columns: repeat(4, minmax(150px, 1fr)); gap: 10px;
    padding: 12px 18px; border-bottom: 1px solid var(--border); background: rgba(255, 255, 255, 0.015);
  }
  @media (max-width: 820px) { .tok-strip { grid-template-columns: repeat(2, 1fr); } }
  .tok-stat {
    background: var(--card-2); border: 1px solid var(--border); border-radius: 10px; padding: 9px 12px;
  }
  .tok-stat-k { font-size: 10.5px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em; font-weight: 700; }
  .tok-stat-v { font-size: 20px; font-weight: 750; margin-top: 2px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .tok-stat-s { font-size: 11px; color: var(--muted); margin-top: 2px; }
  .ecard-tokbar {
    margin-top: 9px; padding-top: 8px; border-top: 1px solid rgba(49, 54, 71, 0.7);
  }
  .ecard-toknums {
    display: flex; justify-content: space-between; font-size: 11px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; margin-bottom: 4px;
  }
  .file-row {
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
    padding: 7px 10px; border-radius: 9px; background: var(--card-2); border: 1px solid var(--border);
    font-size: 11.5px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; margin-bottom: 6px;
  }
</style>
</head>
<body>
  <div class="topbar">
    <div class="brand">
      <span class="brand-dot" id="liveDot"></span>
      <div>
        <h1>brk-token-carry · Comfy Token Board</h1>
        <div class="sub" id="projectLabel">Loading local telemetry...</div>
      </div>
      <span class="badge preview" id="previewBadge" style="display:none;">PREVIEW DATA</span>
    </div>
    <div class="controls">
      <select id="sessionSelect" title="Select session"></select>
      <select id="presetSelect" title="Model context budget preset">
        <option value="1048576">Antigravity / Gemini (1,048,576)</option>
        <option value="200000">Claude / Kiro (200K)</option>
        <option value="128000">Copilot (128K)</option>
        <option value="custom">Custom budget</option>
      </select>
      <input id="budgetInput" type="number" min="1000" step="1" style="width:108px;" title="Session token budget" />
      <button id="saveBudgetBtn">Set Budget</button>
      <button id="liveBtn" class="active">Live 3s</button>
      <button id="refreshBtn">Refresh</button>
      <button id="demoBtn">Preview</button>
    </div>
  </div>

  <div class="session-chips" id="sessionChips"></div>

  <!-- Per-session SQLite KB confirmation banner (language, model & OS neutral) -->
  <div id="confirmBanner" style="display:none; margin-bottom:18px; background:rgba(37,41,54,0.96); border:1px solid #c4b5fd; border-radius:16px; padding:14px 18px; box-shadow:0 12px 28px rgba(0,0,0,0.32); align-items:center; justify-content:space-between; flex-wrap:wrap; gap:12px;">
    <div>
      <div style="font-size:13.5px; font-weight:700; color:#e9d5ff; margin-bottom:3px;">Continue with saved knowledge?</div>
      <div id="confirmText" style="font-size:12.5px; color:#b8c0d4;"></div>
    </div>
    <div style="display:flex; flex-wrap:wrap; align-items:center; gap:10px;">
      <label style="font-size:12px; color:#b8c0d4; display:flex; align-items:center; gap:5px; cursor:pointer;">
        <input type="checkbox" id="alsoCleanGlobal" /> Also clear global notes if cleaning
      </label>
      <button id="confirmKeepBtn" style="background:rgba(110,231,183,0.16); border-color:#6ee7b7; color:#6ee7b7; font-weight:600;">Yes, Keep &amp; Use</button>
      <button id="confirmCleanBtn" style="background:rgba(252,165,165,0.14); border-color:#fca5a5; color:#fca5a5; font-weight:600;">No, Clean DB</button>
    </div>
  </div>

  <!-- Comfy-style connected node graph -->
  <div class="canvas-wrap" id="canvasWrap">
    <svg class="wires" id="wires"></svg>
    <div class="node-row">
      <section class="node" id="nodeAvail">
        <div class="node-hdr"><span><i class="dot" style="background:var(--avail)"></i>01 · Tokens Available</span><span id="pctLeft">100%</span></div>
        <div class="node-body">
          <div class="kpi avail" id="valAvail">—</div>
          <div class="kpi-sub" id="subAvail">Remaining in session budget</div>
          <div class="bar-track"><div class="bar-fill" id="barAvail" style="background:var(--avail);width:100%"></div></div>
        </div>
      </section>

      <section class="node" id="nodeBurnt">
        <div class="node-hdr"><span><i class="dot" style="background:var(--burnt)"></i>02 · Tokens Burnt</span><span id="pctUsed">0%</span></div>
        <div class="node-body">
          <div class="kpi burnt" id="valBurnt">—</div>
          <div class="kpi-sub" id="subBurnt">Sent into model context</div>
          <div class="bar-track"><div class="bar-fill" id="barBurnt" style="background:var(--burnt);width:0%"></div></div>
        </div>
      </section>

      <section class="node" id="nodeSaved">
        <div class="node-hdr"><span><i class="dot" style="background:var(--saved)"></i>03 · Tokens Saved</span><span id="pctSaved">0%</span></div>
        <div class="node-body">
          <div class="kpi saved" id="valSaved">—</div>
          <div class="kpi-sub" id="subSaved">Kept out of cloud context</div>
          <div class="bar-track"><div class="bar-fill" id="barSaved" style="background:var(--saved);width:0%"></div></div>
        </div>
      </section>

      <section class="node" id="nodeKb">
        <div class="node-hdr"><span><i class="dot" style="background:var(--kb)"></i>04 · Persistent KB</span><span id="kbHealth">0 fresh</span></div>
        <div class="node-body">
          <div class="kpi kb" id="valKb">—</div>
          <div class="kpi-sub" id="subKb">Repo + global reusable notes</div>
          <div class="bar-track"><div class="bar-fill" id="barKb" style="background:var(--kb);width:0%"></div></div>
        </div>
      </section>
    </div>
  </div>

  <div class="grid-2">
    <section class="node">
      <div class="node-hdr"><span>Savings by Tool</span><span id="toolCallsTotal">0 calls</span></div>
      <div class="node-body" id="toolsPanel"></div>
    </section>

    <section class="node">
      <div class="node-hdr"><span>Hosts &amp; Runtimes</span><span id="hostCount">0 active</span></div>
      <div class="node-body">
        <div class="pill-row" id="hostsPanel"></div>
        <div style="margin-top:16px; padding-top:12px; border-top:1px solid var(--border); font-size:12.5px; color:var(--muted);" id="kbDetail"></div>
      </div>
    </section>
  </div>

  <section class="node">
    <div class="node-hdr"><span>Session Activity</span><span id="recentCount">Latest calls</span></div>
    <div class="node-body" style="padding:4px 8px 10px; overflow-x:auto;">
      <table>
        <thead>
          <tr><th>Time</th><th>Session</th><th>Host</th><th>Tool</th><th>Raw</th><th>Burnt</th><th>Saved</th><th>Note</th></tr>
        </thead>
        <tbody id="recentBody"></tbody>
      </table>
    </div>
  </section>

  <!-- Interactive Graphical SQLite Data Explorer -->
  <section class="node explorer-wrap" id="explorerSection">
    <div class="node-hdr">
      <span><i class="dot" style="background:var(--kb)"></i>SQLite Data &amp; Tokens Saved Explorer · Click any DB, table, bar, or row</span>
      <span id="expTotals">Loading SQLite...</span>
    </div>

    <div class="tok-strip" id="expTokStrip"></div>

    <div class="exp-graph" id="expGraph">
      <svg class="exp-wires" id="expWires"></svg>
      <div class="exp-col">
        <div class="exp-col-lbl">1 · Databases</div>
        <div id="expDbNodes" class="exp-col" style="gap:8px;"></div>
      </div>
      <div class="exp-col">
        <div class="exp-col-lbl">2 · SQLite Tables</div>
        <div id="expTableNodes" class="exp-col" style="gap:8px;"></div>
      </div>
      <div class="exp-col">
        <div class="exp-col-lbl" id="expBreakdownLbl">3 · Visual Breakdown (click to filter)</div>
        <div id="expHealthBar" style="margin-bottom:8px;"></div>
        <div id="expBreakdown" class="exp-bars"></div>
        <div id="expTopics" class="pill-row" style="margin-top:8px;"></div>
      </div>
    </div>

    <div class="exp-toolbar">
      <input id="expSearch" class="exp-search" type="search" placeholder="Search saved keys, summaries, queries, results..." />
      <div style="display:flex; flex-wrap:wrap; gap:6px; align-items:center;">
        <span id="expFilterBadge" class="badge" style="display:none;"></span>
        <button id="expClearBtn" style="display:none; padding:5px 9px; font-size:11.5px;">Clear filters</button>
        <span id="expShowing" style="font-size:12px; color:var(--muted);"></span>
      </div>
    </div>

    <div id="expContent"></div>
  </section>

  <div class="drawer-backdrop" id="drawerBackdrop"></div>
  <aside class="drawer" id="detailDrawer" aria-hidden="true">
    <div class="drawer-hdr">
      <div>
        <div id="drawerBadges" class="ecard-badges"></div>
        <div class="drawer-title" id="drawerTitle">Inspector</div>
      </div>
      <button id="drawerCloseBtn" title="Close (Esc)" style="padding:5px 10px;">×</button>
    </div>
    <div class="drawer-body" id="drawerBody"></div>
  </aside>

  <div class="footer" id="footerNote">Heuristic ~4 chars/token. Check your provider's usage billing for exact totals.</div>

<script>
const EMBEDDED_SNAPSHOT = __EMBEDDED_SNAPSHOT__;
const SAMPLE_PREVIEW = {
  project: "demo-workspace",
  selected_session: "claude-s1",
  budget: 200000,
  summary: { available: 186420, burnt: 13580, saved: 94210, raw: 107790, calls: 14, pct_saved: 87.4, pct_used: 6.8, hosts: ["claude", "kiro", "gemini", "copilot"] },
  kb: { repo_entries: 9, global_entries: 5, fresh: 13, stale: 1, total_saved_all_sessions: 41200 },
  by_tool: {
    kb_brief: { calls: 3, raw: 36000, burnt: 1450, saved: 34550 },
    repo_map: { calls: 2, raw: 24030, burnt: 660, saved: 23370 },
    local_worker: { calls: 3, raw: 28000, burnt: 810, saved: 27190 },
    run_compact: { calls: 4, raw: 14200, burnt: 980, saved: 13220 },
    read_slice: { calls: 2, raw: 5560, burnt: 680, saved: 4880 }
  },
  by_host: {
    claude: { calls: 5, burnt: 5200, saved: 39100 },
    kiro: { calls: 4, burnt: 3680, saved: 28400 },
    gemini: { calls: 3, burnt: 2900, saved: 16210 },
    copilot: { calls: 2, burnt: 1800, saved: 10500 }
  },
  sessions: [
    { session_id: "claude-s1", hosts: ["claude"], available: 186420, burnt: 13580, saved: 94210, pct_saved: 87.4, calls: 14 },
    { session_id: "kiro-java-s2", hosts: ["kiro"], available: 194120, burnt: 5880, saved: 42300, pct_saved: 87.8, calls: 7 },
    { session_id: "copilot-rust-s1", hosts: ["copilot"], available: 197400, burnt: 2600, saved: 18900, pct_saved: 87.9, calls: 4 }
  ],
  recent: [
    { ts: "12:58:10Z", session_id: "claude-s1", host: "claude", tool: "kb_brief", raw: 12000, burnt: 480, saved: 11520, note: "orders-api [FRESH]" },
    { ts: "12:57:42Z", session_id: "kiro-java-s2", host: "kiro", tool: "repo_map", raw: 12015, burnt: 330, saved: 11685, note: "spring-orders" },
    { ts: "12:56:15Z", session_id: "copilot-rust-s1", host: "copilot", tool: "run_compact", raw: 4120, burnt: 210, saved: 3910, note: "cargo test" },
    { ts: "12:55:03Z", session_id: "gemini-s1", host: "gemini", tool: "local_worker", raw: 9800, burnt: 240, saved: 9560, note: "ollama:qwen2.5:7b" }
  ],
  estimate_note: "Preview data only — nothing written to telemetry.jsonl."
};

const SAMPLE_EXPLORER = {
  project: "demo-workspace", scope: "both",
  databases: [
    { scope: "repo", label: "kb.db", db_path: ".brk-token-carry/kb.db", exists: true, size_bytes: 45056, schema_version: "4", total_origin_tokens: 42000, total_saved_tokens: 38000, counts: { entries: 2, query_log: 2, confirmations: 1, meta: 3, fresh: 1, stale: 1 } },
    { scope: "global", label: "global_kb.db", db_path: "~/.brk-token-carry/global_kb.db", exists: true, size_bytes: 40960, schema_version: "4", total_origin_tokens: 8000, total_saved_tokens: 7200, counts: { entries: 1, query_log: 0, confirmations: 1, meta: 3, fresh: 1, stale: 0 } }
  ],
  totals: { entries: 3, fresh: 2, stale: 1, query_log: 2, confirmations: 2, meta: 6, origin_tokens: 23000, saved_tokens: 45200, stored_tokens: 68, save_per_reuse: 22932 },
  by_kind: { arch: 1, command: 1, fact: 1 },
  by_topic: { auth: 1, build: 1, standards: 1 },
  by_log_tool: { repo_map: 1, kb_brief: 1 },
  entries: [
    { id: "kb_001", key: "auth-flow", scope: "repo", topic: "auth", kind: "arch", summary: "verify() checks HS256 bearer tokens before hitting route handlers.", source_files: ["src/auth.py"], file_hashes: { "src/auth.py": "a1b2c3d4e5f6" }, file_status: [{ path: "src/auth.py", saved_hash: "a1b2c3d4e5f6", current_hash: "ff0011223344", status: "STALE" }], status: "STALE", stale_files: ["src/auth.py"], created_by_host: "claude", updated_by_host: "kiro", updated_at: "2026-12-29T08:00:00Z", hits: 4, tokens_burnt_origin: 12000, tokens_saved_total: 10800, stored_tokens: 20, save_per_reuse: 11980 },
    { id: "kb_002", key: "test-cmd", scope: "repo", topic: "build", kind: "command", summary: "Run pytest -q via run_compact to trim noisy output.", source_files: [], file_hashes: {}, file_status: [], status: "FRESH", stale_files: [], created_by_host: "antigravity", updated_by_host: "antigravity", updated_at: "2026-12-29T08:15:00Z", hits: 2, tokens_burnt_origin: 3000, tokens_saved_total: 2700, stored_tokens: 16, save_per_reuse: 2984 },
    { id: "gkb_001", key: "structured-logs", scope: "global", topic: "standards", kind: "fact", summary: "Use structured key-value logs across all services.", source_files: [], file_hashes: {}, file_status: [], status: "FRESH", stale_files: [], created_by_host: "kiro", updated_by_host: "kiro", updated_at: "2026-12-29T07:30:00Z", hits: 7, tokens_burnt_origin: 8000, tokens_saved_total: 7200, stored_tokens: 18, save_per_reuse: 7982 }
  ],
  query_log: [
    { id: 2, scope: "repo", ts: "2026-12-29T08:30:00Z", session_id: "claude-s1", host: "claude", tool: "repo_map", query_text: '{"root":"src"}', result_text: "src/auth.py (42L): def verify", raw_est_tokens: 4, sent_est_tokens: 9 },
    { id: 1, scope: "repo", ts: "2026-12-29T08:25:00Z", session_id: "claude-s1", host: "claude", tool: "kb_brief", query_text: '{"scope":"both","api_key":"[REDACTED]"}', result_text: "[KB BRIEF] 3/3 entries", raw_est_tokens: 11, sent_est_tokens: 6 }
  ],
  confirmations: [
    { db_scope: "repo", session_id: "claude-s1", scope: "repo", decision: "keep", decided_at: "2026-12-29T08:25:01Z" },
    { db_scope: "global", session_id: "claude-s1", scope: "global", decision: "keep", decided_at: "2026-12-29T08:25:01Z" }
  ],
  meta: [
    { scope: "repo", key: "schema_version", value: "4" },
    { scope: "global", key: "schema_version", value: "4" }
  ]
};

let state = { session: "all", budget: null, live: true, demo: false, timer: null };
let expState = { data: null, scope: "both", table: "entries", kind: "", topic: "", status: "", tool: "", search: "" };
const fmt = n => Number(n || 0).toLocaleString();
const fmtBytes = b => b >= 1048576 ? `${(b/1048576).toFixed(1)} MB` : b >= 1024 ? `${(b/1024).toFixed(1)} KB` : `${b || 0} B`;
const el = id => document.getElementById(id);
const esc = s => String(s || "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function prettyMaybeJson(s) {
  const txt = String(s || "");
  try {
    const t = txt.trim();
    if ((t.startsWith("{") && t.endsWith("}")) || (t.startsWith("[") && t.endsWith("]"))) {
      return JSON.stringify(JSON.parse(t), null, 2);
    }
  } catch {}
  return txt;
}

function drawWires() {
  const wrap = el("canvasWrap");
  const svg = el("wires");
  if (!wrap || !svg) return;
  const wr = wrap.getBoundingClientRect();
  svg.setAttribute("viewBox", `0 0 ${wr.width} ${wr.height}`);
  const pairs = [
    ["nodeAvail", "nodeBurnt", "#5eead4"],
    ["nodeBurnt", "nodeSaved", "#fbbf24"],
    ["nodeSaved", "nodeKb", "#6ee7b7"]
  ];
  svg.innerHTML = pairs.map(([a, b, color]) => {
    const na = el(a).getBoundingClientRect();
    const nb = el(b).getBoundingClientRect();
    if (Math.abs(na.top - nb.top) > 40) return "";
    const x1 = na.right - wr.left, y1 = na.top - wr.top + na.height / 2;
    const x2 = nb.left - wr.left, y2 = nb.top - wr.top + nb.height / 2;
    const dx = Math.max(18, (x2 - x1) * 0.55);
    return `<path d="M ${x1} ${y1} C ${x1+dx} ${y1}, ${x2-dx} ${y2}, ${x2} ${y2}" fill="none" stroke="${color}" stroke-opacity="0.55" stroke-width="2.6"/>` +
           `<circle cx="${x1}" cy="${y1}" r="4" fill="${color}"/><circle cx="${x2}" cy="${y2}" r="4" fill="${color}"/>`;
  }).join("");
}

function render(data) {
  const s = data.summary;
  const kb = data.kb;
  const srcTag = data.budget_source ? ` (${data.budget_source})` : "";
  el("projectLabel").textContent = `project: ${data.project} · budget: ${fmt(data.budget)} tok${srcTag}`;
  el("previewBadge").style.display = state.demo ? "inline-flex" : "none";
  el("budgetInput").value = data.budget;
  const pSel = el("presetSelect");
  pSel.value = ["200000", "128000", "1048576"].includes(String(data.budget)) ? String(data.budget) : "custom";

  // Session dropdown + clickable chips
  const sel = el("sessionSelect");
  const cur = data.selected_session || "all";
  const opts = [`<option value="all">All sessions (${data.sessions.length})</option>`]
    .concat(data.sessions.map(x => `<option value="${esc(x.session_id)}">${esc(x.session_id)} · ${fmt(x.saved)} saved</option>`));
  sel.innerHTML = opts.join("");
  sel.value = cur;

  const chips = [`<button class="chip ${cur==='all'?'selected':''}" data-sid="all">All (${data.sessions.length})</button>`]
    .concat(data.sessions.slice(0, 8).map(x =>
      `<button class="chip ${cur===x.session_id?'selected':''}" data-sid="${esc(x.session_id)}">${esc(x.session_id)}</button>`
    ));
  el("sessionChips").innerHTML = chips.join("");
  el("sessionChips").querySelectorAll(".chip").forEach(btn => {
    btn.addEventListener("click", () => selectSession(btn.dataset.sid));
  });

  // Hero KPIs
  const leftPct = Math.max(0, Math.round((100 - s.pct_used) * 10) / 10);
  el("valAvail").textContent = fmt(s.available);
  el("pctLeft").textContent = `${leftPct}% left`;
  el("subAvail").textContent = `of ${fmt(data.budget)} session budget`;
  el("barAvail").style.width = `${leftPct}%`;

  el("valBurnt").textContent = fmt(s.burnt);
  el("pctUsed").textContent = `${s.pct_used}% used`;
  el("subBurnt").textContent = `sent across ${fmt(s.calls)} tool call(s)`;
  el("barBurnt").style.width = `${s.pct_used}%`;

  el("valSaved").textContent = fmt(s.saved);
  el("pctSaved").textContent = `${s.pct_saved}% cut`;
  el("subSaved").textContent = `vs ${fmt(s.raw)} raw est. tokens`;
  el("barSaved").style.width = `${Math.min(100, s.pct_saved)}%`;

  const totalKb = kb.repo_entries + kb.global_entries;
  const freshPct = totalKb ? Math.round((kb.fresh / totalKb) * 100) : 0;
  el("valKb").textContent = `${totalKb} notes`;
  el("kbHealth").textContent = kb.stale > 0 ? `${kb.stale} stale` : `${kb.fresh} fresh`;
  el("subKb").textContent = `repo ${kb.repo_entries} · global ${kb.global_entries} · ${fmt(kb.query_log_count || 0)} logged`;
  el("barKb").style.width = `${freshPct}%`;

  // Tools panel
  el("toolCallsTotal").textContent = `${fmt(s.calls)} calls`;
  const tools = Object.entries(data.by_tool || {}).sort((a, b) => b[1].saved - a[1].saved);
  const maxSaved = Math.max(1, ...tools.map(t => t[1].saved));
  el("toolsPanel").innerHTML = tools.length ? tools.map(([name, b]) => {
    const pct = b.raw ? Math.round((b.saved / b.raw) * 1000) / 10 : 0;
    const w = Math.max(4, Math.round((b.saved / maxSaved) * 100));
    return `<div class="tool-row">
      <div class="tool-meta"><span class="tool-name">${esc(name)}</span><span class="tool-nums">${b.calls}× · burnt ${fmt(b.burnt)} · saved ${fmt(b.saved)} (${pct}%)</span></div>
      <div class="bar-track" style="margin-top:0"><div class="bar-fill" style="width:${w}%;background:var(--saved)"></div></div>
    </div>`;
  }).join("") : `<div class="kpi-sub">No tool calls recorded yet. Try clicking <b>Preview</b> to see how the board looks, or run any brk-token-carry command.</div>`;

  // Hosts panel
  const hosts = Object.entries(data.by_host || {}).sort((a, b) => b[1].saved - a[1].saved);
  el("hostCount").textContent = `${hosts.length} active`;
  el("hostsPanel").innerHTML = hosts.length ? hosts.map(([h, b]) =>
    `<div class="pill"><span>${esc(h)}</span><span>· burnt ${fmt(b.burnt)}</span><b>saved ${fmt(b.saved)}</b></div>`
  ).join("") : `<span class="kpi-sub">No hosts logged yet.</span>`;

  el("kbDetail").innerHTML = `Engine: <b style="color:var(--kb)">${esc(kb.engine || "sqlite (WAL + FTS5)")}</b> · Carry-forward savings: <b style="color:var(--kb)">${fmt(kb.total_saved_all_sessions)} est. tok</b> · Fresh: <b style="color:var(--saved)">${kb.fresh}</b> · Stale: <b style="color:${kb.stale?'var(--danger)':'var(--muted)'}">${kb.stale}</b>`;

  const cBanner = el("confirmBanner");
  if (!state.demo && kb.needs_confirm && (kb.repo_entries + kb.global_entries > 0)) {
    cBanner.style.display = "flex";
    el("confirmText").textContent = `Session ${kb.active_session_id || ""} found ${kb.repo_entries} repo + ${kb.global_entries} global notes (${kb.fresh} fresh, ${kb.stale} stale) in SQLite. Keep them, or wipe the database to start fresh?`;
  } else {
    cBanner.style.display = "none";
  }

  // Recent table
  el("recentCount").textContent = `Showing ${data.recent.length} event(s)`;
  el("recentBody").innerHTML = data.recent.length ? data.recent.map(r => `
    <tr>
      <td class="plain">${esc((r.ts || "").replace("T", " ").slice(0, 19))}</td>
      <td>${esc(r.session_id)}</td>
      <td>${esc(r.host)}</td>
      <td style="color:var(--avail)">${esc(r.tool)}</td>
      <td>${fmt(r.raw)}</td>
      <td style="color:var(--burnt)">${fmt(r.burnt)}</td>
      <td style="color:var(--saved)">${fmt(r.saved)}</td>
      <td class="plain">${esc(r.note || "")}</td>
    </tr>`).join("") : `<tr><td colspan="8" class="plain" style="text-align:center;padding:18px">No session events yet.</td></tr>`;

  el("footerNote").textContent = data.estimate_note || "Heuristic ~4 chars/token.";
  requestAnimationFrame(drawWires);
}

function drawExpWires() {
  const wrap = el("expGraph");
  const svg = el("expWires");
  if (!wrap || !svg) return;
  const wr = wrap.getBoundingClientRect();
  if (wr.width < 20) return;
  svg.setAttribute("viewBox", `0 0 ${wr.width} ${wr.height}`);
  const dbEls = Array.from(el("expDbNodes").querySelectorAll(".gnode"));
  const tbEls = Array.from(el("expTableNodes").querySelectorAll(".gnode"));
  const paths = [];
  dbEls.forEach(dn => {
    const dr = dn.getBoundingClientRect();
    const x1 = dr.right - wr.left, y1 = dr.top - wr.top + dr.height / 2;
    const col = dn.dataset.scope === "global" ? "#c4b5fd" : "#93c5fd";
    tbEls.forEach(tn => {
      const tr = tn.getBoundingClientRect();
      if (Math.abs(tr.left - dr.right) < 4) return;
      const x2 = tr.left - wr.left, y2 = tr.top - wr.top + tr.height / 2;
      const dx = Math.max(16, (x2 - x1) * 0.5);
      const op = (expState.scope === "both" || expState.scope === dn.dataset.scope) ? (tn.classList.contains("active") ? "0.8" : "0.35") : "0.1";
      paths.push(`<path d="M ${x1} ${y1} C ${x1+dx} ${y1}, ${x2-dx} ${y2}, ${x2} ${y2}" fill="none" stroke="${col}" stroke-opacity="${op}" stroke-width="2"/>`);
    });
  });
  svg.innerHTML = paths.join("");
}

function copyText(btn, text) {
  navigator.clipboard?.writeText(text).then(() => {
    const old = btn.textContent;
    btn.textContent = "Copied";
    setTimeout(() => { btn.textContent = old; }, 1100);
  }).catch(() => {});
}

function openDrawer(title, badgesHtml, bodyHtml, copyMap = {}) {
  el("drawerTitle").textContent = title;
  el("drawerBadges").innerHTML = badgesHtml;
  el("drawerBody").innerHTML = bodyHtml;
  el("drawerBody").querySelectorAll("[data-copy-key]").forEach(btn => {
    btn.addEventListener("click", () => copyText(btn, copyMap[btn.dataset.copyKey] || ""));
  });
  el("drawerBackdrop").classList.add("open");
  el("detailDrawer").classList.add("open");
  el("detailDrawer").setAttribute("aria-hidden", "false");
}

function closeDrawer() {
  el("drawerBackdrop").classList.remove("open");
  el("detailDrawer").classList.remove("open");
  el("detailDrawer").setAttribute("aria-hidden", "true");
}

function inspectEntry(e) {
  const badges = [
    `<span class="tag ${e.scope === 'global' ? 'global' : 'repo'}">${esc(e.scope)}</span>`,
    `<span class="tag ${e.status === 'STALE' ? 'stale' : 'fresh'}">${esc(e.status)}</span>`,
    `<span class="tag kind">${esc(e.kind)} / ${esc(e.topic)}</span>`,
  ].join("");
  const fRows = (e.file_status || []).length ? (e.file_status || []).map(f =>
    `<div class="file-row"><span>${esc(f.path)}</span><span style="display:flex;gap:6px;align-items:center;"><span style="color:var(--muted)">${esc(f.saved_hash)} → ${esc(f.current_hash)}</span><span class="tag ${f.status === 'STALE' ? 'stale' : 'fresh'}">${esc(f.status)}</span></span></div>`
  ).join("") : `<div class="kpi-sub">No source files attached (always fresh).</div>`;
  const rawJson = JSON.stringify(e, null, 2);
  const body = `
    <div>
      <div class="dsec-lbl"><span>Saved Summary</span><button data-copy-key="sum" style="padding:3px 8px;font-size:11px;">Copy</button></div>
      <pre class="code-box">${esc(e.summary)}</pre>
    </div>
    <div class="kv-grid">
      <div class="kv-box"><div class="kv-k">Entry ID</div><div class="kv-v">${esc(e.id)}</div></div>
      <div class="kv-box"><div class="kv-k">Database</div><div class="kv-v">${esc(e.scope === 'global' ? 'global_kb.db' : 'kb.db')}</div></div>
      <div class="kv-box"><div class="kv-k">Hits (Reused)</div><div class="kv-v">${fmt(e.hits)}</div></div>
      <div class="kv-box"><div class="kv-k">Origin Invested / Saved Total</div><div class="kv-v">${fmt(e.tokens_burnt_origin)} / ${fmt(e.tokens_saved_total)} tok</div></div>
      <div class="kv-box"><div class="kv-k">Stored Size / Next Reuse Cut</div><div class="kv-v">${fmt(e.stored_tokens || 0)} tok · save ${fmt(e.save_per_reuse || 0)}</div></div>
      <div class="kv-box"><div class="kv-k">Created / Updated Host</div><div class="kv-v">${esc(e.created_by_host || '-')} / ${esc(e.updated_by_host || '-')}</div></div>
      <div class="kv-box"><div class="kv-k">Updated At</div><div class="kv-v">${esc((e.updated_at || '').replace('T', ' ').slice(0, 19))}</div></div>
    </div>
    <div>
      <div class="dsec-lbl"><span>Tracked Source Files (SHA-256)</span></div>
      ${fRows}
    </div>
    <div>
      <div class="dsec-lbl"><span>Raw Row JSON</span><button data-copy-key="json" style="padding:3px 8px;font-size:11px;">Copy JSON</button></div>
      <pre class="code-box" style="max-height:200px;color:#98a2b8;">${esc(rawJson)}</pre>
    </div>`;
  openDrawer(e.key, badges, body, { sum: e.summary || "", json: rawJson });
}

function inspectLog(r) {
  const qFmt = prettyMaybeJson(r.query_text);
  const resFmt = prettyMaybeJson(r.result_text);
  const badges = [
    `<span class="tag ${r.scope === 'global' ? 'global' : 'repo'}">${esc(r.scope)}</span>`,
    `<span class="tag kind">${esc(r.tool)}</span>`,
    `<span class="tag">${esc(r.host)}</span>`,
  ].join("");
  const body = `
    <div class="kv-grid">
      <div class="kv-box"><div class="kv-k">Log ID</div><div class="kv-v">#${esc(r.id)}</div></div>
      <div class="kv-box"><div class="kv-k">Timestamp</div><div class="kv-v">${esc((r.ts || '').replace('T', ' ').slice(0, 19))}</div></div>
      <div class="kv-box"><div class="kv-k">Session ID</div><div class="kv-v">${esc(r.session_id)}</div></div>
      <div class="kv-box"><div class="kv-k">Est. Tokens (Query → Result)</div><div class="kv-v">${fmt(r.raw_est_tokens)} → ${fmt(r.sent_est_tokens)}</div></div>
    </div>
    <div>
      <div class="dsec-lbl"><span>Saved Query (secrets redacted)</span><button data-copy-key="q" style="padding:3px 8px;font-size:11px;">Copy</button></div>
      <pre class="code-box">${esc(qFmt)}</pre>
    </div>
    <div>
      <div class="dsec-lbl"><span>Saved Result (secrets redacted)</span><button data-copy-key="res" style="padding:3px 8px;font-size:11px;">Copy</button></div>
      <pre class="code-box">${esc(resFmt)}</pre>
    </div>`;
  openDrawer(`${r.tool} · log #${r.id}`, badges, body, { q: qFmt, res: resFmt });
}

function inspectGeneric(title, scope, obj) {
  const raw = JSON.stringify(obj, null, 2);
  openDrawer(title, `<span class="tag ${scope === 'global' ? 'global' : 'repo'}">${esc(scope)}</span>`,
    `<div><div class="dsec-lbl"><span>SQLite Row</span><button data-copy-key="json" style="padding:3px 8px;font-size:11px;">Copy JSON</button></div><pre class="code-box">${esc(raw)}</pre></div>`,
    { json: raw });
}

function renderExplorer() {
  const d = expState.data;
  if (!d) return;
  const q = expState.search.trim().toLowerCase();
  el("expTotals").textContent = `${d.totals.entries} notes · ${d.totals.query_log} logged · ${fmt(d.totals.saved_tokens || 0)} tok saved`;

  // Top token strip (updates when filtering by DB scope!)
  const activeDbs = (d.databases || []).filter(db => expState.scope === "both" || db.scope === expState.scope);
  const stripOrig = activeDbs.reduce((a, x) => a + Number(x.total_origin_tokens || 0), 0);
  const stripSaved = activeDbs.reduce((a, x) => a + Number(x.total_saved_tokens || 0), 0);
  const scopedAllEntries = (d.entries || []).filter(e => expState.scope === "both" || e.scope === expState.scope);
  const stripStored = scopedAllEntries.reduce((a, x) => a + Number(x.stored_tokens || 0), 0);
  const stripReuse = scopedAllEntries.reduce((a, x) => a + Number(x.save_per_reuse || 0), 0);
  const ratioPct = stripOrig > 0 ? Math.round(((stripOrig - stripStored) / stripOrig) * 1000) / 10 : 0;
  el("expTokStrip").innerHTML = `
    <div class="tok-stat"><div class="tok-stat-k">Origin Invested</div><div class="tok-stat-v" style="color:var(--burnt)">${fmt(stripOrig)}</div><div class="tok-stat-s">tok spent learning ${scopedAllEntries.length} note(s)</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Stored in SQLite</div><div class="tok-stat-v" style="color:var(--avail)">${fmt(stripStored)}</div><div class="tok-stat-s">compact tok sent on brief (${ratioPct}% smaller)</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Saved Already</div><div class="tok-stat-v" style="color:var(--saved)">${fmt(stripSaved)}</div><div class="tok-stat-s">cumulative carry-forward tok saved</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Est. Save / Reuse</div><div class="tok-stat-v" style="color:var(--kb)">${fmt(stripReuse)}</div><div class="tok-stat-s">est. tok avoided each new session</div></div>`;

  // 1. Database nodes
  el("expDbNodes").innerHTML = (d.databases || []).map(db => {
    const active = expState.scope === db.scope;
    const c = db.counts;
    const col = db.scope === "global" ? "var(--kb)" : "#93c5fd";
    return `<button class="gnode ${active ? 'active' : ''}" data-scope="${esc(db.scope)}">
      <div class="gnode-top"><span><i class="dot" style="background:${col}"></i>${esc(db.label)}</span><span style="color:var(--muted);font-size:11px;">${db.exists ? fmtBytes(db.size_bytes) : 'empty'}</span></div>
      <div class="gnode-sub">${c.entries} notes · ${c.query_log} log · v${esc(db.schema_version)}</div>
      <div class="gnode-sub" style="color:var(--saved);">orig ${fmt(db.total_origin_tokens)} · saved ${fmt(db.total_saved_tokens)}</div>
    </button>`;
  }).join("");
  el("expDbNodes").querySelectorAll(".gnode").forEach(b => {
    b.addEventListener("click", () => {
      expState.scope = (expState.scope === b.dataset.scope) ? "both" : b.dataset.scope;
      renderExplorer();
    });
  });

  // 2. Table nodes
  const scopedEntries = (d.entries || []).filter(e => expState.scope === "both" || e.scope === expState.scope);
  const scopedLogs = (d.query_log || []).filter(r => expState.scope === "both" || r.scope === expState.scope);
  const scopedConf = (d.confirmations || []).filter(r => expState.scope === "both" || r.db_scope === expState.scope);
  const scopedMeta = (d.meta || []).filter(r => expState.scope === "both" || r.scope === expState.scope);
  const tDefs = [
    ["entries", "entries", `${scopedEntries.length} rows`, "var(--saved)"],
    ["query_log", "query_log", `${scopedLogs.length} rows`, "var(--avail)"],
    ["confirmations", "session_confirmations", `${scopedConf.length} rows`, "var(--burnt)"],
    ["meta", "meta", `${scopedMeta.length} rows`, "var(--kb)"],
  ];
  el("expTableNodes").innerHTML = tDefs.map(([id, label, sub, col]) =>
    `<button class="gnode ${expState.table === id ? 'active' : ''}" data-tbl="${id}">
      <div class="gnode-top"><span><i class="dot" style="background:${col}"></i>${label}</span><span style="font-size:11px;color:var(--muted);">${sub}</span></div>
    </button>`
  ).join("");
  el("expTableNodes").querySelectorAll(".gnode").forEach(b => {
    b.addEventListener("click", () => {
      expState.table = b.dataset.tbl;
      expState.kind = ""; expState.topic = ""; expState.status = ""; expState.tool = "";
      renderExplorer();
    });
  });

  // 3. Visual Breakdown bars (changes with active table!)
  const hb = el("expHealthBar"), br = el("expBreakdown"), tp = el("expTopics");
  if (expState.table === "entries") {
    el("expBreakdownLbl").textContent = "3 · Health, Kind & Topics (click to filter)";
    const fCnt = scopedEntries.filter(e => e.status === "FRESH").length;
    const sCnt = scopedEntries.length - fCnt;
    const tot = Math.max(1, scopedEntries.length);
    hb.innerHTML = `<div style="display:flex;gap:8px;margin-bottom:4px;">
      <button class="tag fresh" data-st="FRESH" style="cursor:pointer;${expState.status==='FRESH'?'box-shadow:0 0 0 1px #6ee7b7;':''}">Fresh: ${fCnt}</button>
      <button class="tag stale" data-st="STALE" style="cursor:pointer;${expState.status==='STALE'?'box-shadow:0 0 0 1px #fca5a5;':''}">Stale: ${sCnt}</button>
    </div>
    <div class="bar-track" style="margin-top:4px;display:flex;">
      <div style="width:${(fCnt/tot)*100}%;background:var(--saved);height:100%;"></div>
      <div style="width:${(sCnt/tot)*100}%;background:var(--danger);height:100%;"></div>
    </div>`;
    hb.querySelectorAll("[data-st]").forEach(btn => btn.addEventListener("click", () => {
      expState.status = expState.status === btn.dataset.st ? "" : btn.dataset.st; renderExplorer();
    }));

    const kMap = {}, tMap = {};
    scopedEntries.forEach(e => {
      kMap[e.kind] ||= { cnt: 0, orig: 0, reuse: 0 };
      kMap[e.kind].cnt += 1; kMap[e.kind].orig += Number(e.tokens_burnt_origin || 0); kMap[e.kind].reuse += Number(e.save_per_reuse || 0);
      tMap[e.topic] ||= { cnt: 0, orig: 0 };
      tMap[e.topic].cnt += 1; tMap[e.topic].orig += Number(e.tokens_burnt_origin || 0);
    });
    const kMax = Math.max(1, ...Object.values(kMap).map(x => x.reuse || x.orig || x.cnt));
    br.innerHTML = Object.entries(kMap).sort((a,b)=>(b[1].reuse - a[1].reuse) || (b[1].cnt - a[1].cnt)).map(([k, info]) => {
      const val = info.reuse || info.orig || info.cnt;
      return `<button class="hbar-btn ${expState.kind===k?'active':''}" data-kind="${esc(k)}">
        <div class="hbar-top"><span>${esc(k)} <span style="color:var(--muted)">(${info.cnt})</span></span><span style="color:var(--saved);font-family:ui-monospace,Menlo,monospace;">orig ${fmt(info.orig)} · save ${fmt(info.reuse)}/reuse</span></div>
        <div class="bar-track" style="margin-top:0;height:6px;"><div style="width:${Math.max(3, (val/kMax)*100)}%;background:var(--saved);height:100%;border-radius:999px;"></div></div>
      </button>`;
    }).join("") || `<div class="kpi-sub">No entries yet.</div>`;
    br.querySelectorAll("[data-kind]").forEach(btn => btn.addEventListener("click", () => {
      expState.kind = expState.kind === btn.dataset.kind ? "" : btn.dataset.kind; renderExplorer();
    }));

    tp.innerHTML = Object.entries(tMap).sort((a,b)=>(b[1].orig - a[1].orig) || (b[1].cnt - a[1].cnt)).map(([t, info]) =>
      `<button class="chip ${expState.topic===t?'selected':''}" data-topic="${esc(t)}">${esc(t)} · ${fmt(info.orig)} tok</button>`
    ).join("");
    tp.querySelectorAll("[data-topic]").forEach(btn => btn.addEventListener("click", () => {
      expState.topic = expState.topic === btn.dataset.topic ? "" : btn.dataset.topic; renderExplorer();
    }));
  } else if (expState.table === "query_log") {
    el("expBreakdownLbl").textContent = "3 · Logged Calls by Tool (click to filter)";
    hb.innerHTML = ""; tp.innerHTML = "";
    const toolMap = {};
    scopedLogs.forEach(r => { toolMap[r.tool] = (toolMap[r.tool]||0)+1; });
    const maxV = Math.max(1, ...Object.values(toolMap));
    br.innerHTML = Object.entries(toolMap).sort((a,b)=>b[1]-a[1]).map(([t,v]) =>
      `<button class="hbar-btn ${expState.tool===t?'active':''}" data-tool="${esc(t)}">
        <div class="hbar-top"><span style="font-family:ui-monospace,Menlo,monospace;">${esc(t)}</span><span style="color:var(--muted)">${v}</span></div>
        <div class="bar-track" style="margin-top:0;height:6px;"><div style="width:${(v/maxV)*100}%;background:var(--avail);height:100%;border-radius:999px;"></div></div>
      </button>`
    ).join("") || `<div class="kpi-sub">No auto-persisted query logs yet.</div>`;
    br.querySelectorAll("[data-tool]").forEach(btn => btn.addEventListener("click", () => {
      expState.tool = expState.tool === btn.dataset.tool ? "" : btn.dataset.tool; renderExplorer();
    }));
  } else {
    el("expBreakdownLbl").textContent = "3 · Table Summary";
    hb.innerHTML = ""; tp.innerHTML = "";
    br.innerHTML = `<div class="kpi-sub">${expState.table === 'confirmations' ? 'Per-session answers to "Continue with saved knowledge?" (keep or clean).' : 'SQLite schema version, timestamps, and cumulative carry-forward token totals.'}</div>`;
  }

  // Filter badge
  const activeFilters = [
    expState.scope !== "both" ? `db=${expState.scope}` : "",
    expState.status ? `status=${expState.status}` : "",
    expState.kind ? `kind=${expState.kind}` : "",
    expState.topic ? `topic=${expState.topic}` : "",
    expState.tool ? `tool=${expState.tool}` : "",
    q ? `q="${q}"` : "",
  ].filter(Boolean);
  el("expFilterBadge").style.display = activeFilters.length ? "inline-flex" : "none";
  el("expFilterBadge").textContent = activeFilters.join(" · ");
  el("expClearBtn").style.display = activeFilters.length ? "inline-block" : "none";

  // 4. Content Grid / Table
  const cont = el("expContent");
  if (expState.table === "entries") {
    const rows = scopedEntries.filter(e =>
      (!expState.status || e.status === expState.status) &&
      (!expState.kind || e.kind === expState.kind) &&
      (!expState.topic || e.topic === expState.topic) &&
      (!q || `${e.key} ${e.summary} ${e.topic} ${e.kind} ${(e.source_files||[]).join(' ')}`.toLowerCase().includes(q))
    );
    el("expShowing").textContent = `${rows.length} of ${scopedEntries.length} note(s)`;
    cont.innerHTML = rows.length ? `<div class="entry-grid">${rows.map((e, i) => {
      const orig = Number(e.tokens_burnt_origin || 0);
      const stored = Number(e.stored_tokens || 0);
      const saveReuse = Number(e.save_per_reuse || 0);
      const savedPct = orig > 0 ? Math.max(0, Math.min(100, Math.round(((orig - stored) / orig) * 100))) : 0;
      const savedDone = Number(e.tokens_saved_total || 0);
      return `<button class="ecard" data-eidx="${i}">
        <div class="ecard-badges">
          <span class="tag ${e.scope==='global'?'global':'repo'}">${esc(e.scope)}</span>
          <span class="tag ${e.status==='STALE'?'stale':'fresh'}">${esc(e.status)}</span>
          <span class="tag kind">${esc(e.kind)} / ${esc(e.topic)}</span>
        </div>
        <div class="ecard-key">${esc(e.key)}</div>
        <div class="ecard-sum">${esc(e.summary)}</div>
        <div class="ecard-tokbar">
          <div class="ecard-toknums">
            <span style="color:var(--burnt)">orig ${fmt(orig)} → ${fmt(stored)} tok</span>
            <span style="color:var(--saved)">${orig > 0 ? `save ${fmt(saveReuse)}/reuse` : `${fmt(stored)} stored`}</span>
          </div>
          <div class="bar-track" style="margin-top:0;height:6px;">
            <div style="width:${orig > 0 ? savedPct : 100}%;background:${orig > 0 ? 'var(--saved)' : 'var(--avail)'};height:100%;border-radius:999px;"></div>
          </div>
        </div>
        <div class="ecard-foot"><span>${(e.source_files||[]).length} file(s) · ${fmt(e.hits)} hits</span><span>${savedDone > 0 ? `${fmt(savedDone)} saved` : 'click to inspect'}</span></div>
      </button>`;
    }).join("")}</div>` : `<div class="kpi-sub" style="padding:20px;">No matching entries found in SQLite.</div>`;
    cont.querySelectorAll(".ecard").forEach(btn => btn.addEventListener("click", () => inspectEntry(rows[Number(btn.dataset.eidx)])));
  } else if (expState.table === "query_log") {
    const rows = scopedLogs.filter(r =>
      (!expState.tool || r.tool === expState.tool) &&
      (!q || `${r.tool} ${r.host} ${r.session_id} ${r.query_text} ${r.result_text}`.toLowerCase().includes(q))
    );
    el("expShowing").textContent = `${rows.length} of ${scopedLogs.length} log row(s)`;
    cont.innerHTML = rows.length ? `<div style="padding:6px 12px 14px;overflow-x:auto;"><table><thead><tr><th>ID</th><th>Time</th><th>DB</th><th>Tool</th><th>Tokens (Q → R)</th><th>Saved Query</th><th>Saved Result</th></tr></thead><tbody>${rows.map((r,i) => `
      <tr class="click-row" data-lidx="${i}">
        <td>#${esc(r.id)}</td>
        <td class="plain">${esc((r.ts||'').replace('T',' ').slice(0,19))}</td>
        <td><span class="tag ${r.scope==='global'?'global':'repo'}">${esc(r.scope)}</span></td>
        <td style="color:var(--avail)">${esc(r.tool)}</td>
        <td>${fmt(r.raw_est_tokens)} → ${fmt(r.sent_est_tokens)}</td>
        <td class="plain">${esc((r.query_text||'').replace(/\s+/g,' ').slice(0,48))}</td>
        <td class="plain">${esc((r.result_text||'').replace(/\s+/g,' ').slice(0,68))}</td>
      </tr>`).join("")}</tbody></table></div>` : `<div class="kpi-sub" style="padding:20px;">No matching query_log rows.</div>`;
    cont.querySelectorAll(".click-row").forEach(tr => tr.addEventListener("click", () => inspectLog(rows[Number(tr.dataset.lidx)])));
  } else if (expState.table === "confirmations") {
    const rows = scopedConf.filter(r => !q || `${r.session_id} ${r.decision} ${r.scope}`.toLowerCase().includes(q));
    el("expShowing").textContent = `${rows.length} confirmation(s)`;
    cont.innerHTML = rows.length ? `<div style="padding:6px 12px 14px;overflow-x:auto;"><table><thead><tr><th>Session ID</th><th>DB</th><th>Scope</th><th>Decision</th><th>Decided At</th></tr></thead><tbody>${rows.map((r,i) => `
      <tr class="click-row" data-cidx="${i}">
        <td>${esc(r.session_id)}</td>
        <td><span class="tag ${r.db_scope==='global'?'global':'repo'}">${esc(r.db_scope)}</span></td>
        <td>${esc(r.scope)}</td>
        <td><span class="tag ${r.decision==='keep'?'fresh':'stale'}">${esc(r.decision)}</span></td>
        <td class="plain">${esc((r.decided_at||'').replace('T',' ').slice(0,19))}</td>
      </tr>`).join("")}</tbody></table></div>` : `<div class="kpi-sub" style="padding:20px;">No confirmations recorded yet.</div>`;
    cont.querySelectorAll(".click-row").forEach(tr => tr.addEventListener("click", () => {
      const r = rows[Number(tr.dataset.cidx)];
      inspectGeneric(`confirmation · ${r.session_id}`, r.db_scope, r);
    }));
  } else {
    const rows = scopedMeta.filter(r => !q || `${r.key} ${r.value} ${r.scope}`.toLowerCase().includes(q));
    el("expShowing").textContent = `${rows.length} meta row(s)`;
    cont.innerHTML = rows.length ? `<div style="padding:6px 12px 14px;overflow-x:auto;"><table><thead><tr><th>DB</th><th>Key</th><th>Value</th></tr></thead><tbody>${rows.map((r,i) => `
      <tr class="click-row" data-midx="${i}">
        <td><span class="tag ${r.scope==='global'?'global':'repo'}">${esc(r.scope)}</span></td>
        <td style="color:var(--kb)">${esc(r.key)}</td>
        <td class="plain">${esc(r.value)}</td>
      </tr>`).join("")}</tbody></table></div>` : `<div class="kpi-sub" style="padding:20px;">No meta rows.</div>`;
    cont.querySelectorAll(".click-row").forEach(tr => tr.addEventListener("click", () => {
      const r = rows[Number(tr.dataset.midx)];
      inspectGeneric(`meta · ${r.key}`, r.scope, r);
    }));
  }
  requestAnimationFrame(drawExpWires);
}

async function loadExplorer() {
  if (state.demo) { expState.data = SAMPLE_EXPLORER; renderExplorer(); return; }
  if (EMBEDDED_SNAPSHOT && EMBEDDED_SNAPSHOT.kb_explorer) { expState.data = EMBEDDED_SNAPSHOT.kb_explorer; renderExplorer(); return; }
  try {
    const resp = await fetch("/api/kb/explorer?scope=both&limit=100");
    expState.data = await resp.json();
    renderExplorer();
  } catch {}
}

async function loadData() {
  if (state.demo) { render(SAMPLE_PREVIEW); loadExplorer(); return; }
  if (EMBEDDED_SNAPSHOT) { render(EMBEDDED_SNAPSHOT); loadExplorer(); return; }
  const q = new URLSearchParams({ session: state.session });
  if (state.budget) q.set("budget", state.budget);
  const resp = await fetch(`/api/dashboard?${q}`);
  const data = await resp.json();
  render(data);
  loadExplorer();
}

window.selectSession = sid => { state.session = sid; state.demo = false; loadData(); };
el("sessionSelect").addEventListener("change", e => { state.session = e.target.value; loadData(); });
el("presetSelect").addEventListener("change", e => {
  if (e.target.value !== "custom") el("budgetInput").value = e.target.value;
});
el("saveBudgetBtn").addEventListener("click", async () => {
  const val = parseInt(el("budgetInput").value, 10);
  if (!val || val < 1000) return;
  state.budget = val;
  if (!EMBEDDED_SNAPSHOT && !state.demo) {
    await fetch("/api/budget", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ budget: val }) });
  }
  loadData();
});
el("refreshBtn").addEventListener("click", loadData);
async function sendKbConfirm(keep) {
  if (EMBEDDED_SNAPSHOT || state.demo) return;
  const scope = (!keep && el("alsoCleanGlobal").checked) ? "both" : "repo";
  await fetch("/api/kb/confirm", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ keep, scope, session: state.session === "all" ? "" : state.session })
  });
  loadData();
}
el("confirmKeepBtn").addEventListener("click", () => sendKbConfirm(true));
el("confirmCleanBtn").addEventListener("click", () => sendKbConfirm(false));
el("demoBtn").addEventListener("click", () => {
  state.demo = !state.demo;
  el("demoBtn").classList.toggle("active", state.demo);
  loadData();
});
el("liveBtn").addEventListener("click", () => {
  state.live = !state.live;
  el("liveBtn").classList.toggle("active", state.live);
  el("liveDot").style.background = state.live ? "var(--saved)" : "var(--muted)";
});
window.addEventListener("resize", () => { drawWires(); drawExpWires(); });
el("nodeKb").addEventListener("click", () => el("explorerSection").scrollIntoView({ behavior: "smooth", block: "start" }));
el("expSearch").addEventListener("input", e => { expState.search = e.target.value; renderExplorer(); });
el("expClearBtn").addEventListener("click", () => {
  expState.scope = "both"; expState.kind = ""; expState.topic = ""; expState.status = ""; expState.tool = ""; expState.search = "";
  el("expSearch").value = "";
  renderExplorer();
});
el("drawerCloseBtn").addEventListener("click", closeDrawer);
el("drawerBackdrop").addEventListener("click", closeDrawer);
window.addEventListener("keydown", e => { if (e.key === "Escape") closeDrawer(); });

if (EMBEDDED_SNAPSHOT) {
  el("liveBtn").style.display = "none";
  el("saveBudgetBtn").style.display = "none";
  el("liveDot").style.background = "var(--avail)";
  render(EMBEDDED_SNAPSHOT);
} else {
  loadData();
  state.timer = setInterval(() => { if (state.live && !state.demo) loadData(); }, 3000);
}
</script>
</body>
</html>
"""


def render_html(embedded_snapshot: dict | None = None) -> str:
    payload = json.dumps(embedded_snapshot) if embedded_snapshot is not None else "null"
    return HTML_TEMPLATE.replace("__EMBEDDED_SNAPSHOT__", payload)


def export_html(out_path: str | Path, root: str | Path = ".", session_id: str | None = None, budget: int | None = None) -> Path:
    snap = build_snapshot(root=root, session_id=session_id, budget_override=budget)
    snap["kb_explorer"] = knowledge_store.get_db_explorer(root=root, scope="both", log_limit=100)
    dest = Path(out_path).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(render_html(embedded_snapshot=snap), encoding="utf-8")
    return dest


def serve(
    root: str | Path = ".",
    host: str = "127.0.0.1",
    port: int = 8765,
    budget: int | None = None,
    open_browser: bool = True,
) -> None:
    if budget:
        save_budget(budget)
    repo_root = Path(root).expanduser().resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:  # quiet stdout
            return

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if parsed.path in ("/", "/index.html"):
                self._send(200, render_html().encode("utf-8"), "text/html; charset=utf-8")
                return
            if parsed.path == "/api/dashboard":
                qs = parse_qs(parsed.query)
                sid = (qs.get("session") or ["all"])[0]
                b_raw = (qs.get("budget") or [""])[0]
                b_val = int(b_raw) if b_raw.isdigit() else None
                snap = build_snapshot(root=repo_root, session_id=sid, budget_override=b_val)
                self._send(200, json.dumps(snap).encode("utf-8"), "application/json; charset=utf-8")
                return
            if parsed.path == "/api/kb/explorer":
                qs = parse_qs(parsed.query)
                sc = (qs.get("scope") or ["both"])[0]
                lim_raw = (qs.get("limit") or ["100"])[0]
                lim = int(lim_raw) if lim_raw.isdigit() else 100
                data = knowledge_store.get_db_explorer(root=repo_root, scope=sc, log_limit=lim)
                self._send(200, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")
                return
            if parsed.path == "/api/kb/status":
                qs = parse_qs(parsed.query)
                sid = (qs.get("session") or [""])[0] or None
                st = knowledge_store.kb_status(root=repo_root, scope="both", session_id=sid)
                self._send(200, json.dumps(st).encode("utf-8"), "application/json; charset=utf-8")
                return
            self._send(404, b"Not found", "text/plain")

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/kb/confirm":
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8"))
                    keep = bool(body.get("keep", True))
                    scope = str(body.get("scope", "repo"))
                    sid = str(body.get("session") or "") or None
                    res = knowledge_store.kb_confirm(keep=keep, scope=scope, root=repo_root, session_id=sid)
                    self._send(200, json.dumps(res).encode("utf-8"), "application/json")
                except (ValueError, json.JSONDecodeError) as e:
                    self._send(400, json.dumps({"error": str(e)}).encode("utf-8"), "application/json")
                return
            if parsed.path == "/api/budget":
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8"))
                    saved = save_budget(int(body.get("budget", telemetry.DEFAULT_BUDGET)))
                    self._send(200, json.dumps(saved).encode("utf-8"), "application/json")
                except (ValueError, json.JSONDecodeError) as e:
                    self._send(400, json.dumps({"error": str(e)}).encode("utf-8"), "application/json")
                return
            self._send(404, b"Not found", "text/plain")

    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}"
    print(f"brk-token-carry Comfy Token Board running at {url} (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
