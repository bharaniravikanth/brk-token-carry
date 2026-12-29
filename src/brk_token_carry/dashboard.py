"""Local Token Board UI for brk-token-carry (Available, Used, Saved, and SQLite Data Explorer).

Zero external dependencies: pure stdlib `http.server` serving a single self-contained HTML page
that works completely offline and polls local telemetry + SQLite files every 3 seconds.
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
HOST_DISPLAY = {
    "antigravity": "Antigravity",
    "gemini": "Gemini CLI",
    "claude": "Claude Code",
    "copilot": "GitHub Copilot",
    "kiro": "AWS Kiro",
    "default": "Local CLI",
}
HOST_ALIASES = {
    # Antigravity writes BRK_TOKEN_CARRY_HOST=gemini into its MCP config.
    "antigravity": {"antigravity", "gemini"},
    "gemini": {"gemini", "antigravity"},
    "claude": {"claude"},
    "copilot": {"copilot"},
    "kiro": {"kiro"},
}
# Tools that already emit telemetry.jsonl records (avoid double-counting with query_log).
TELEMETRY_TOOLS = {"kb_brief", "kb_recall", "kb_export", "repo_map", "read_slice", "run_compact", "local_worker"}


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


def _allowed_hosts(active_host: str, include_all_hosts: bool) -> set[str] | None:
    if include_all_hosts or active_host == "default":
        return None
    return HOST_ALIASES.get(active_host, {active_host})


def _filter_explorer(exp: dict, allowed: set[str] | None) -> dict:
    """Filter SQLite explorer rows to the active host when requested."""
    if not allowed:
        return exp
    entries = [
        e for e in exp["entries"]
        if (str(e.get("updated_by_host") or "").lower() in allowed)
        or (str(e.get("created_by_host") or "").lower() in allowed)
        or (not e.get("updated_by_host") and not e.get("created_by_host"))
    ]
    logs = [r for r in exp["query_log"] if str(r.get("host") or "").lower() in allowed]
    # Keep confirmations matching active host's session prefix or all if empty.
    confs = [
        c for c in exp["confirmations"]
        if any(str(c.get("session_id") or "").lower().startswith(h) for h in allowed)
    ]
    by_kind: dict[str, int] = {}
    by_topic: dict[str, int] = {}
    by_log_tool: dict[str, int] = {}
    for e in entries:
        by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
        by_topic[e["topic"]] = by_topic.get(e["topic"], 0) + 1
    for r in logs:
        tn = str(r.get("tool") or "unknown")
        by_log_tool[tn] = by_log_tool.get(tn, 0) + 1

    dbs = []
    for db in exp["databases"]:
        sc = db["scope"]
        sc_e = [e for e in entries if e["scope"] == sc]
        sc_l = [r for r in logs if r["scope"] == sc]
        sc_c = [c for c in confs if c["db_scope"] == sc]
        dbs.append({
            **db,
            "total_origin_tokens": sum(int(e.get("tokens_burnt_origin", 0)) for e in sc_e),
            "counts": {
                **db["counts"],
                "entries": len(sc_e),
                "query_log": len(sc_l),
                "confirmations": len(sc_c),
                "fresh": sum(1 for e in sc_e if e.get("status") == "FRESH"),
                "stale": sum(1 for e in sc_e if e.get("status") == "STALE"),
            },
        })

    return {
        **exp,
        "databases": dbs,
        "entries": entries,
        "query_log": logs,
        "confirmations": confs,
        "by_kind": by_kind,
        "by_topic": by_topic,
        "by_log_tool": by_log_tool,
        "totals": {
            **exp["totals"],
            "entries": len(entries),
            "fresh": sum(1 for e in entries if e.get("status") == "FRESH"),
            "stale": sum(1 for e in entries if e.get("status") == "STALE"),
            "query_log": len(logs),
            "confirmations": len(confs),
            "origin_tokens": sum(int(e.get("tokens_burnt_origin", 0)) for e in entries),
            "stored_tokens": sum(int(e.get("stored_tokens", 0)) for e in entries),
            "save_per_reuse": sum(int(e.get("save_per_reuse", 0)) for e in entries),
            "saved_tokens": sum(int(d.get("total_saved_tokens", 0)) for d in dbs),
        },
    }


def build_snapshot(
    root: str | Path = ".",
    session_id: str | None = None,
    budget_override: int | None = None,
    include_all_hosts: bool = False,
) -> dict:
    """Build snapshot scoped to the active host (unless include_all_hosts=True)."""
    session_host_hint: str | None = None
    if not budget_override and session_id and session_id != "all":
        prelim = telemetry.group_sessions(budget=telemetry.DEFAULT_BUDGET)["sessions"]
        hit = next((s for s in prelim if s["session_id"] == session_id), None)
        if hit and hit.get("hosts"):
            h0 = str(hit["hosts"][0]).lower()
            if h0 in HOST_BUDGET_PRESETS:
                session_host_hint = h0

    budget_cfg = load_budget(host=session_host_hint)
    active_host = str(budget_cfg.get("host", "default"))
    host_label = HOST_DISPLAY.get(active_host, active_host.title())
    allowed = _allowed_hosts(active_host, include_all_hosts)

    if budget_override:
        budget, budget_source = max(1, int(budget_override)), "override"
    else:
        budget, budget_source = int(budget_cfg["default"]), str(budget_cfg.get("source", "default"))

    grouped = telemetry.group_sessions(budget=budget)
    all_events = grouped["events"]
    host_events = [e for e in all_events if not allowed or str(e.get("host") or "").lower() in allowed]

    # Collect session list only from allowed host(s).
    valid_sids = {e["session_id"] for e in host_events}
    sessions = [s for s in grouped["sessions"] if not allowed or s["session_id"] in valid_sids]

    selected_id = session_id or "all"
    if selected_id != "all" and selected_id not in valid_sids:
        selected_id = "all"
    filtered_events = host_events if selected_id == "all" else [e for e in host_events if e["session_id"] == selected_id]

    base = Path(root).expanduser().resolve()
    kb_st = knowledge_store.kb_status(base, scope="both", session_id=None if selected_id == "all" else selected_id)
    exp_raw = knowledge_store.get_db_explorer(base, scope="both", log_limit=200)
    exp = _filter_explorer(exp_raw, allowed)

    tel_raw = sum(e["raw"] for e in filtered_events)
    tel_burnt = sum(e["burnt"] for e in filtered_events)
    tel_saved = sum(e["saved"] for e in filtered_events)
    tel_saved_non_kb = sum(e["saved"] for e in filtered_events if e["tool"] not in ("kb_brief", "kb_recall"))
    tel_tools_seen = {e["tool"] for e in filtered_events}

    by_tool: dict[str, dict[str, int]] = {}
    hosts: list[str] = []
    for e in filtered_events:
        if e["host"] not in hosts:
            hosts.append(e["host"])
        b = by_tool.setdefault(e["tool"], {"calls": 0, "raw": 0, "burnt": 0, "saved": 0})
        b["calls"] += 1
        b["raw"] += e["raw"]
        b["burnt"] += e["burnt"]
        b["saved"] += e["saved"]

    # Include real MCP calls stored in query_log that don't write telemetry.jsonl (e.g. get_stats, kb_save).
    extra_log_rows = [
        r for r in exp["query_log"]
        if (selected_id == "all" or r.get("session_id") == selected_id)
        and (r.get("tool") not in TELEMETRY_TOOLS or r.get("tool") not in tel_tools_seen)
    ]
    log_burnt = sum(int(r.get("raw_est_tokens", 0)) + int(r.get("sent_est_tokens", 0)) for r in extra_log_rows)
    for r in extra_log_rows:
        rh = str(r.get("host") or active_host)
        if rh not in hosts:
            hosts.append(rh)
        tn = str(r.get("tool") or "unknown")
        b = by_tool.setdefault(tn, {"calls": 0, "raw": 0, "burnt": 0, "saved": 0})
        b["calls"] += 1
        q_tok = int(r.get("raw_est_tokens", 0))
        res_tok = int(r.get("sent_est_tokens", 0))
        b["raw"] += q_tok
        b["burnt"] += q_tok + res_tok

    burnt_tok = tel_burnt + log_burnt
    kb_saved_tok = int(exp["totals"].get("saved_tokens", 0))
    saved_tok = max(tel_saved, kb_saved_tok + tel_saved_non_kb)
    raw_tok = tel_raw + int(exp["totals"].get("origin_tokens", 0))
    calls = len(filtered_events) + len(extra_log_rows)
    available_tok = max(0, budget - burnt_tok)
    pct_used = round(min(100.0, (burnt_tok / budget) * 100.0), 2)
    pct_saved = round((saved_tok / raw_tok) * 100.0, 1) if raw_tok else 0.0

    # Combined recent activity (telemetry + non-telemetry query_log rows), newest first.
    recent_items: list[dict] = []
    for e in filtered_events:
        recent_items.append({
            "ts": e["ts"], "session_id": e["session_id"], "host": e["host"], "tool": e["tool"],
            "raw": e["raw"], "burnt": e["burnt"], "saved": e["saved"], "note": e.get("note", ""), "src": "telemetry",
        })
    for r in extra_log_rows:
        qt = int(r.get("raw_est_tokens", 0))
        rt = int(r.get("sent_est_tokens", 0))
        recent_items.append({
            "ts": str(r.get("ts") or ""), "session_id": str(r.get("session_id") or ""), "host": str(r.get("host") or ""),
            "tool": str(r.get("tool") or ""), "raw": qt, "burnt": qt + rt, "saved": 0,
            "note": str(r.get("query_text") or "").replace("\n", " ")[:70], "src": "query_log",
        })
    recent_items.sort(key=lambda x: str(x.get("ts") or ""), reverse=True)

    return {
        "project": base.name,
        "active_host": active_host,
        "host_label": host_label,
        "include_all_hosts": include_all_hosts,
        "selected_session": selected_id,
        "budget": budget,
        "budget_source": budget_source,
        "summary": {
            "available": available_tok,
            "burnt": burnt_tok,
            "saved": saved_tok,
            "raw": raw_tok,
            "calls": calls,
            "telemetry_calls": len(filtered_events),
            "query_log_calls": len(extra_log_rows),
            "kb_saved": kb_saved_tok,
            "tool_saved": tel_saved_non_kb,
            "pct_saved": pct_saved,
            "pct_used": pct_used,
            "hosts": hosts,
        },
        "kb": {
            "repo_entries": sum(1 for e in exp["entries"] if e["scope"] == "repo"),
            "global_entries": sum(1 for e in exp["entries"] if e["scope"] == "global"),
            "query_log_count": exp["totals"]["query_log"],
            "fresh": exp["totals"]["fresh"],
            "stale": exp["totals"]["stale"],
            "origin_tokens": exp["totals"]["origin_tokens"],
            "stored_tokens": exp["totals"]["stored_tokens"],
            "save_per_reuse": exp["totals"]["save_per_reuse"],
            "total_saved_all_sessions": kb_saved_tok,
            "needs_confirm": kb_st["needs_confirm"],
            "active_session_id": kb_st["session_id"],
            "engine": kb_st["engine"],
            "databases": exp["databases"],
        },
        "by_tool": by_tool,
        "sessions": sessions,
        "recent": recent_items[:20],
        "kb_explorer": exp,
        "estimate_note": f"Scoped to {host_label} local records (~4 chars/token estimate). Cloud plan quota is not exposed to local MCP tools.",
    }


def format_session_metrics_text(snap: dict) -> str:
    """Compact text readout for MCP `session_metrics` tool calls."""
    s = snap["summary"]
    lines = [
        f"[brk-token-carry Session Metrics | host={snap['host_label']} | session={snap['selected_session']} | project={snap['project']}]",
        f"Tokens Available : {s['available']:,} / {snap['budget']:,} ({round(100.0 - s['pct_used'], 2)}% left)",
        f"Tokens Used      : {s['burnt']:,} ({s['pct_used']}% of window across {s['calls']} call(s))",
        f"Tokens Saved     : {s['saved']:,} (kb reuse={s['kb_saved']:,} | tools={s['tool_saved']:,})",
        f"SQLite Saved     : repo={snap['kb']['repo_entries']} global={snap['kb']['global_entries']} ({snap['kb']['stored_tokens']:,} stored tok · {snap['kb']['origin_tokens']:,} origin tok)",
    ]
    return "\n".join(lines)


HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>brk-token-carry · Token Board</title>
<style>
  :root {
    --bg: #11131a;
    --grid: #1e2330;
    --card: #191d27;
    --card-2: #212634;
    --border: #2f3649;
    --text: #eef2f8;
    --muted: #9aa5bc;
    --avail: #5eead4;
    --burnt: #fbbf24;
    --saved: #6ee7b7;
    --kb: #c4b5fd;
    --danger: #fca5a5;
    --radius: 14px;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    color: var(--text);
    background-color: var(--bg);
    background-image: radial-gradient(var(--grid) 1.2px, transparent 1.2px);
    background-size: 24px 24px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
    min-height: 100vh;
    padding: 18px 22px 36px;
  }
  .topbar {
    display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between;
    background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
    padding: 12px 16px; margin-bottom: 16px;
  }
  .brand { display: flex; align-items: center; gap: 10px; }
  .brand-dot { width: 10px; height: 10px; border-radius: 50%; background: var(--saved); box-shadow: 0 0 8px var(--saved); }
  .brand h1 { margin: 0; font-size: 16px; font-weight: 700; }
  .brand .sub { font-size: 12px; color: var(--muted); margin-top: 1px; }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .host-pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 6px 11px;
    border-radius: 999px; font-size: 12px; font-weight: 600;
    color: var(--avail); border: 1px solid rgba(94, 234, 212, 0.45); background: rgba(94, 234, 212, 0.1);
  }
  select, input[type="number"], button {
    background: var(--card-2); color: var(--text);
    border: 1px solid var(--border); border-radius: 9px;
    padding: 6px 10px; font-size: 12.5px; outline: none;
  }
  input[type="number"]:focus, select:focus { border-color: var(--avail); }
  button { cursor: pointer; transition: background 0.14s, border-color 0.14s; }
  button:hover { background: #2a3144; border-color: #46506b; }
  button.active { background: rgba(94, 234, 212, 0.14); border-color: var(--avail); color: var(--avail); }
  .chk { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--muted); cursor: pointer; }

  .node-row { display: grid; grid-template-columns: repeat(4, minmax(210px, 1fr)); gap: 16px; margin-bottom: 16px; }
  @media (max-width: 1020px) { .node-row { grid-template-columns: repeat(2, 1fr); } }
  @media (max-width: 600px) { .node-row { grid-template-columns: 1fr; } }
  .panel {
    background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
    overflow: hidden;
  }
  .panel.clickable { cursor: pointer; transition: border-color 0.15s; }
  .panel.clickable:hover { border-color: var(--kb); }
  .panel-hdr {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 9px 14px; font-size: 11px; font-weight: 700; letter-spacing: 0.04em;
    text-transform: uppercase; color: var(--muted);
    border-bottom: 1px solid var(--border); background: rgba(255, 255, 255, 0.02);
  }
  .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; margin-right: 6px; }
  .panel-body { padding: 14px 16px; }
  .kpi { font-size: 30px; font-weight: 750; letter-spacing: -0.02em; line-height: 1.1; margin: 2px 0 6px; }
  .kpi.avail { color: var(--avail); }
  .kpi.burnt { color: var(--burnt); }
  .kpi.saved { color: var(--saved); }
  .kpi.kb { color: var(--kb); }
  .kpi-sub { font-size: 12px; color: var(--muted); line-height: 1.4; }
  .bar-track { margin-top: 10px; height: 7px; border-radius: 999px; background: #101218; overflow: hidden; border: 1px solid #262c3b; }
  .bar-fill { height: 100%; border-radius: 999px; transition: width 0.3s ease; }

  .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 16px; }
  @media (max-width: 960px) { .grid-2 { grid-template-columns: 1fr; } }
  .tool-row { margin-bottom: 10px; }
  .tool-meta { display: flex; justify-content: space-between; font-size: 12.5px; margin-bottom: 4px; gap: 10px; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .stat-kv { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; }
  .stat-box { background: var(--card-2); border: 1px solid var(--border); border-radius: 10px; padding: 9px 12px; }
  .stat-k { font-size: 10.5px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; font-weight: 700; }
  .stat-v { font-size: 16px; font-weight: 700; margin-top: 2px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }

  /* Confirmation banner */
  #confirmBanner {
    display: none; margin-bottom: 16px; background: var(--card-2);
    border: 1px solid var(--kb); border-radius: var(--radius);
    padding: 13px 16px; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px;
  }

  /* SQLite Explorer */
  .tok-strip {
    display: grid; grid-template-columns: repeat(4, minmax(150px, 1fr)); gap: 10px;
    padding: 12px 16px; border-bottom: 1px solid var(--border); background: rgba(255, 255, 255, 0.015);
  }
  @media (max-width: 820px) { .tok-strip { grid-template-columns: repeat(2, 1fr); } }
  .tok-stat { background: var(--card-2); border: 1px solid var(--border); border-radius: 10px; padding: 9px 12px; }
  .tok-stat-k { font-size: 10.5px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em; font-weight: 700; }
  .tok-stat-v { font-size: 20px; font-weight: 750; margin-top: 2px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .tok-stat-s { font-size: 11px; color: var(--muted); margin-top: 2px; }

  .exp-graph {
    display: grid; grid-template-columns: 240px 230px 1fr; gap: 26px;
    position: relative; padding: 14px 16px; border-bottom: 1px solid var(--border);
  }
  @media (max-width: 980px) { .exp-graph { grid-template-columns: 1fr; gap: 12px; } .exp-wires { display: none; } }
  .exp-col { display: flex; flex-direction: column; gap: 8px; position: relative; z-index: 2; }
  .exp-wires { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; z-index: 1; }
  .exp-col-lbl { font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); font-weight: 700; }
  .gnode {
    text-align: left; width: 100%; background: var(--card-2); border: 1px solid var(--border);
    border-radius: 11px; padding: 9px 12px; color: var(--text); cursor: pointer;
  }
  .gnode:hover { border-color: var(--kb); background: #293044; }
  .gnode.active { border-color: var(--kb); background: rgba(196, 181, 253, 0.14); }
  .gnode-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; font-size: 12.5px; font-weight: 700; }
  .gnode-sub { font-size: 11.2px; color: var(--muted); margin-top: 3px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }

  .hbar-btn {
    width: 100%; text-align: left; padding: 6px 10px; border-radius: 9px;
    background: rgba(255, 255, 255, 0.02); border: 1px solid var(--border); margin-bottom: 6px;
  }
  .hbar-btn:hover, .hbar-btn.active { border-color: var(--avail); background: rgba(94, 234, 212, 0.1); }
  .hbar-top { display: flex; justify-content: space-between; gap: 10px; font-size: 12px; margin-bottom: 4px; }
  .pill-row { display: flex; flex-wrap: wrap; gap: 6px; }
  .chip {
    padding: 4px 10px; border-radius: 999px; font-size: 11.5px; cursor: pointer;
    background: var(--card-2); border: 1px solid var(--border); color: var(--muted);
  }
  .chip.selected { color: var(--text); border-color: var(--avail); background: rgba(94, 234, 212, 0.12); }

  .exp-toolbar {
    display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between;
    padding: 11px 16px; border-bottom: 1px solid var(--border);
  }
  .exp-search {
    min-width: 240px; flex: 1; max-width: 460px; background: #0e1016; color: var(--text);
    border: 1px solid var(--border); border-radius: 9px; padding: 7px 11px; font-size: 12.5px;
  }
  .exp-search:focus { outline: none; border-color: var(--kb); }

  /* Full readable note cards — no hidden truncated text */
  .entry-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(420px, 1fr)); gap: 12px; padding: 14px 16px 18px; }
  @media (max-width: 520px) { .entry-grid { grid-template-columns: 1fr; } }
  .ecard {
    text-align: left; background: var(--card-2); border: 1px solid var(--border);
    border-radius: 12px; padding: 13px 15px; cursor: pointer;
    display: flex; flex-direction: column; gap: 7px;
  }
  .ecard:hover { border-color: var(--kb); background: #293044; }
  .ecard-badges { display: flex; flex-wrap: wrap; gap: 5px; }
  .tag {
    font-size: 10.2px; font-weight: 700; padding: 2px 7px; border-radius: 999px;
    border: 1px solid var(--border); color: var(--muted); text-transform: uppercase; letter-spacing: 0.03em;
  }
  .tag.repo { color: #93c5fd; border-color: rgba(147, 197, 253, 0.45); background: rgba(147, 197, 253, 0.1); }
  .tag.global { color: #c4b5fd; border-color: rgba(196, 181, 253, 0.45); background: rgba(196, 181, 253, 0.1); }
  .tag.fresh { color: #6ee7b7; border-color: rgba(110, 231, 183, 0.45); background: rgba(110, 231, 183, 0.1); }
  .tag.stale { color: #fca5a5; border-color: rgba(252, 165, 165, 0.45); background: rgba(252, 165, 165, 0.12); }
  .tag.kind { color: #fde68a; border-color: rgba(253, 230, 138, 0.35); background: rgba(253, 230, 138, 0.08); }
  .ecard-key { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13.5px; font-weight: 700; color: var(--text); }
  .ecard-sum { font-size: 12.8px; color: #cbd5e1; line-height: 1.5; white-space: pre-wrap; word-break: break-word; }
  .ecard-tokbar { padding-top: 8px; border-top: 1px solid rgba(47, 54, 73, 0.8); }
  .ecard-toknums { display: flex; justify-content: space-between; font-size: 11.2px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; margin-bottom: 4px; }
  .ecard-foot { display: flex; justify-content: space-between; font-size: 11.2px; color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }

  table { width: 100%; border-collapse: collapse; font-size: 12.2px; }
  th { text-align: left; color: var(--muted); font-weight: 600; padding: 8px 10px; border-bottom: 1px solid var(--border); white-space: nowrap; }
  td { padding: 9px 10px; border-bottom: 1px solid rgba(47, 54, 73, 0.55); vertical-align: top; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  td.plain { font-family: inherit; color: #cbd5e1; white-space: pre-wrap; word-break: break-word; line-height: 1.42; }
  tr.click-row { cursor: pointer; }
  tr.click-row:hover td { background: rgba(196, 181, 253, 0.08); }

  /* Semantic & Schema Data Map Graph */
  .sem-wrap { margin-bottom: 16px; }
  .sem-canvas {
    position: relative; padding: 14px 16px; border-bottom: 1px solid var(--border);
    overflow-x: auto;
  }
  .sem-grid {
    display: grid; grid-template-columns: repeat(4, minmax(195px, 1fr)); gap: 36px;
    position: relative; z-index: 2; min-width: 820px;
  }
  .sem-svg { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; z-index: 1; }
  .sem-col { display: flex; flex-direction: column; gap: 7px; }
  .snode {
    text-align: left; width: 100%; background: var(--card-2); border: 1px solid var(--border);
    border-radius: 10px; padding: 7px 10px; color: var(--text); cursor: pointer;
    transition: opacity 0.15s, border-color 0.15s, background 0.15s;
  }
  .snode:hover, .snode.selected { border-color: var(--avail); background: rgba(94, 234, 212, 0.14); }
  .snode.neighbor { border-color: var(--kb); background: rgba(196, 181, 253, 0.11); }
  .snode.dim { opacity: 0.25; }
  .snode-t { display: flex; justify-content: space-between; gap: 6px; align-items: center; font-size: 11.8px; font-weight: 650; word-break: break-word; }
  .snode-m { font-size: 10.5px; color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; margin-top: 2px; }
  .sem-bars { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 8px; padding: 12px 16px 14px; }
  .rel-chip {
    display: inline-flex; align-items: center; gap: 5px; padding: 4px 9px; margin: 2px 4px 2px 0;
    border-radius: 999px; font-size: 11px; background: var(--card-2); border: 1px solid var(--border); color: var(--text); cursor: pointer;
  }
  .rel-chip:hover { border-color: var(--avail); }

  /* Slide-over Detail Inspector Drawer */
  .drawer-backdrop { display: none; position: fixed; inset: 0; background: rgba(6, 8, 13, 0.65); z-index: 90; }
  .drawer-backdrop.open { display: block; }
  .drawer {
    position: fixed; top: 0; right: -580px; width: min(560px, 95vw); height: 100vh;
    background: #171b24; border-left: 1px solid var(--border);
    box-shadow: -14px 0 38px rgba(0, 0, 0, 0.55); z-index: 100;
    display: flex; flex-direction: column; transition: right 0.2s ease;
  }
  .drawer.open { right: 0; }
  .drawer-hdr { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 15px 18px; border-bottom: 1px solid var(--border); }
  .drawer-title { font-size: 15px; font-weight: 700; word-break: break-word; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; margin-top: 4px; }
  .drawer-body { padding: 16px 18px 28px; overflow-y: auto; flex: 1; display: flex; flex-direction: column; gap: 14px; }
  .dsec-lbl { display: flex; justify-content: space-between; align-items: center; font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); font-weight: 700; margin-bottom: 6px; }
  .code-box {
    margin: 0; padding: 11px 13px; border-radius: 10px; background: #0d1016; border: 1px solid var(--border);
    color: #e2e8f0; font-size: 12.2px; line-height: 1.5; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    white-space: pre-wrap; word-break: break-word; max-height: 320px; overflow-y: auto;
  }
  .file-row {
    display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;
    padding: 7px 10px; border-radius: 9px; background: var(--card-2); border: 1px solid var(--border);
    font-size: 11.5px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; margin-bottom: 6px;
  }
  button.danger-btn {
    background: rgba(252, 165, 165, 0.12); border-color: rgba(252, 165, 165, 0.5); color: var(--danger); font-weight: 600;
  }
  button.danger-btn:hover { background: rgba(252, 165, 165, 0.22); border-color: var(--danger); }
  .modal-backdrop {
    display: none; position: fixed; inset: 0; background: rgba(6, 8, 13, 0.72);
    z-index: 120; align-items: center; justify-content: center; padding: 20px;
  }
  .modal-backdrop.open { display: flex; }
  .modal-card {
    width: min(460px, 100%); background: #191d27; border: 1px solid rgba(252, 165, 165, 0.55);
    border-radius: 16px; padding: 20px 22px; box-shadow: 0 20px 50px rgba(0, 0, 0, 0.6);
  }
  .modal-title { font-size: 16px; font-weight: 700; color: var(--danger); margin-bottom: 8px; }
  .modal-text { font-size: 13px; color: #cbd5e1; line-height: 1.5; margin-bottom: 12px; }
  .modal-list { margin: 0 0 14px 18px; padding: 0; font-size: 12.2px; color: var(--muted); line-height: 1.6; }
  .modal-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 14px; }
  .toast {
    display: none; position: fixed; bottom: 20px; right: 20px; z-index: 130;
    background: #1d2633; border: 1px solid var(--saved); color: var(--saved);
    border-radius: 11px; padding: 10px 14px; font-size: 12.5px; font-weight: 600;
    box-shadow: 0 10px 28px rgba(0, 0, 0, 0.45);
  }
  .toast.open { display: block; }
  .footer { font-size: 11.5px; color: var(--muted); text-align: center; margin-top: 14px; }
</style>
</head>
<body>
  <div class="topbar">
    <div class="brand">
      <span class="brand-dot" id="liveDot"></span>
      <div>
        <h1>brk-token-carry · Token Board</h1>
        <div class="sub" id="projectLabel">Loading local data...</div>
      </div>
    </div>
    <div class="controls">
      <span class="host-pill" id="hostBadge">Host: —</span>
      <select id="sessionSelect" title="Select session"></select>
      <input id="budgetInput" type="number" min="1000" step="1" style="width:112px;" title="Session token window" />
      <button id="saveBudgetBtn">Set Window</button>
      <label class="chk" title="Include records logged from other hosts such as raw CLI runs">
        <input type="checkbox" id="allHostsChk" /> Show all hosts
      </label>
      <button id="liveBtn" class="active">Live 3s</button>
      <button id="refreshBtn">Refresh</button>
      <button id="clearAllBtn" class="danger-btn">Clear All Data</button>
    </div>
  </div>

  <div id="confirmBanner">
    <div>
      <div style="font-size:13.5px; font-weight:700; color:#e9d5ff; margin-bottom:3px;">Continue with saved knowledge?</div>
      <div id="confirmText" style="font-size:12.5px; color:#cbd5e1;"></div>
    </div>
    <div style="display:flex; flex-wrap:wrap; align-items:center; gap:10px;">
      <label class="chk"><input type="checkbox" id="alsoCleanGlobal" /> Also clear global notes if cleaning</label>
      <button id="confirmKeepBtn" style="background:rgba(110,231,183,0.16); border-color:#6ee7b7; color:#6ee7b7; font-weight:600;">Yes, Keep &amp; Use</button>
      <button id="confirmCleanBtn" style="background:rgba(252,165,165,0.14); border-color:#fca5a5; color:#fca5a5; font-weight:600;">No, Clean DB</button>
    </div>
  </div>

  <div class="node-row">
    <section class="panel">
      <div class="panel-hdr"><span id="lblAvail"><i class="dot" style="background:var(--avail)"></i>01 · Window Remaining</span><span id="pctLeft">100%</span></div>
      <div class="panel-body">
        <div class="kpi avail" id="valAvail">—</div>
        <div class="kpi-sub" id="subAvail"></div>
        <div class="bar-track"><div class="bar-fill" id="barAvail" style="background:var(--avail);width:100%"></div></div>
      </div>
    </section>

    <section class="panel">
      <div class="panel-hdr"><span id="lblBurnt"><i class="dot" style="background:var(--burnt)"></i>02 · Host Used</span><span id="pctUsed">0%</span></div>
      <div class="panel-body">
        <div class="kpi burnt" id="valBurnt">—</div>
        <div class="kpi-sub" id="subBurnt"></div>
        <div class="bar-track"><div class="bar-fill" id="barBurnt" style="background:var(--burnt);width:0%"></div></div>
      </div>
    </section>

    <section class="panel">
      <div class="panel-hdr"><span><i class="dot" style="background:var(--saved)"></i>03 · Tokens Saved</span><span id="pctSaved">0%</span></div>
      <div class="panel-body">
        <div class="kpi saved" id="valSaved">—</div>
        <div class="kpi-sub" id="subSaved"></div>
        <div class="bar-track"><div class="bar-fill" id="barSaved" style="background:var(--saved);width:0%"></div></div>
      </div>
    </section>

    <section class="panel clickable" id="nodeKb" title="Scroll to SQLite Data Explorer">
      <div class="panel-hdr"><span><i class="dot" style="background:var(--kb)"></i>04 · Saved SQLite Data</span><span id="kbHealth">0 fresh</span></div>
      <div class="panel-body">
        <div class="kpi kb" id="valKb">—</div>
        <div class="kpi-sub" id="subKb"></div>
        <div class="bar-track"><div class="bar-fill" id="barKb" style="background:var(--kb);width:0%"></div></div>
      </div>
    </section>
  </div>

  <div class="grid-2">
    <section class="panel">
      <div class="panel-hdr"><span id="toolPanelTitle">Activity by Tool</span><span id="toolCallsTotal">0 calls</span></div>
      <div class="panel-body" id="toolsPanel"></div>
    </section>

    <section class="panel">
      <div class="panel-hdr"><span id="hostPanelTitle">Active Host Breakdown</span><span id="hostWindowTag"></span></div>
      <div class="panel-body" id="hostSummaryPanel"></div>
    </section>
  </div>

  <section class="panel sem-wrap" id="semSection">
    <div class="panel-hdr">
      <span><i class="dot" style="background:var(--avail)"></i>Semantic &amp; Schema Data Map · How data is saved &amp; where schema tokens burn</span>
      <span style="display:flex;align-items:center;gap:8px;">
        <span id="semSummary">Loading graph...</span>
        <button id="semSyncBtn" style="padding:4px 10px;font-size:11.5px;">Sync Graph</button>
      </span>
    </div>
    <div class="tok-strip" id="semStrip"></div>
    <div class="exp-toolbar" style="padding:9px 16px;">
      <div class="pill-row" id="semTabs">
        <button class="chip selected" data-layer="all">All Layers</button>
        <button class="chip" data-layer="schemas">MCP Tool Schemas</button>
        <button class="chip" data-layer="storage">How Data Is Saved</button>
        <button class="chip" data-layer="notes">Saved Notes &amp; Topics</button>
        <button class="chip" data-layer="code">Code Semantics</button>
      </div>
      <span id="semHint" style="font-size:11.5px;color:var(--muted);">Click any node to highlight its connections &amp; inspect details</span>
    </div>
    <div class="sem-canvas" id="semCanvas">
      <svg class="sem-svg" id="semSvg"></svg>
      <div class="sem-grid" id="semGrid"></div>
    </div>
    <div class="panel-hdr" style="border-top:1px solid var(--border);font-size:10.5px;">
      <span>MCP Tool Schema Token Cost (sent per turn — click to inspect schema)</span>
      <span id="semSchemaTotal"></span>
    </div>
    <div class="sem-bars" id="semSchemaBars"></div>
  </section>

  <section class="panel" id="explorerSection">
    <div class="panel-hdr">
      <span><i class="dot" style="background:var(--kb)"></i>SQLite Data &amp; Tokens Saved Explorer · Click any DB, table, bar, or row</span>
      <span id="expTotals">Loading SQLite...</span>
    </div>

    <div class="tok-strip" id="expTokStrip"></div>

    <div class="exp-graph" id="expGraph">
      <svg class="exp-wires" id="expWires"></svg>
      <div class="exp-col">
        <div class="exp-col-lbl">1 · Databases</div>
        <div id="expDbNodes" class="exp-col"></div>
      </div>
      <div class="exp-col">
        <div class="exp-col-lbl">2 · SQLite Tables</div>
        <div id="expTableNodes" class="exp-col"></div>
      </div>
      <div class="exp-col">
        <div class="exp-col-lbl" id="expBreakdownLbl">3 · Tokens by Kind &amp; Topic (click to filter)</div>
        <div id="expHealthBar" style="margin-bottom:6px;"></div>
        <div id="expBreakdown"></div>
        <div id="expTopics" class="pill-row" style="margin-top:6px;"></div>
      </div>
    </div>

    <div class="exp-toolbar">
      <input id="expSearch" class="exp-search" type="search" placeholder="Search saved keys, summaries, queries, results..." />
      <div style="display:flex; flex-wrap:wrap; gap:6px; align-items:center;">
        <span id="expFilterBadge" class="tag" style="display:none;"></span>
        <button id="expClearBtn" style="display:none; padding:4px 9px; font-size:11.5px;">Clear filters</button>
        <span id="expShowing" style="font-size:12px; color:var(--muted);"></span>
      </div>
    </div>

    <div id="expContent"></div>
  </section>

  <section class="panel" style="margin-top:16px;">
    <div class="panel-hdr"><span id="recentTitle">Recent Host Calls</span><span id="recentCount"></span></div>
    <div class="panel-body" style="padding:4px 8px 10px; overflow-x:auto;">
      <table>
        <thead>
          <tr><th>Time</th><th>Session</th><th>Tool</th><th>Source</th><th>Raw / Q</th><th>Used</th><th>Saved</th><th>Note / Query</th></tr>
        </thead>
        <tbody id="recentBody"></tbody>
      </table>
    </div>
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

  <div class="footer" id="footerNote"></div>

  <div class="modal-backdrop" id="clearModal" role="alertdialog" aria-modal="true" aria-labelledby="clearModalTitle">
    <div class="modal-card">
      <div class="modal-title" id="clearModalTitle">Clear all saved data and cache?</div>
      <div class="modal-text">This permanently wipes your local saved state for this project. Your saved window budget preference (<code>ui_budget.json</code>) is kept.</div>
      <ul class="modal-list">
        <li>Project Notes database: Saved Notes, Call History, Map Items &amp; Connections</li>
        <li>Local slice cache, session usage log, and archived command logs</li>
        <li>Global Notes database if checked below</li>
      </ul>
      <label class="chk" style="color:#e2e8f0;">
        <input type="checkbox" id="clearGlobalChk" checked /> Also clear Global Notes database
      </label>
      <div class="modal-actions">
        <button id="clearCancelBtn">Cancel</button>
        <button id="clearConfirmBtn" class="danger-btn">Yes, Clear All</button>
      </div>
    </div>
  </div>
  <div class="toast" id="toastMsg"></div>

<script>
const EMBEDDED_SNAPSHOT = __EMBEDDED_SNAPSHOT__;
let state = { session: "all", budget: null, allHosts: false, live: true, timer: null };
let expState = { data: null, scope: "both", table: "entries", kind: "", topic: "", status: "", tool: "", search: "" };
let semState = { data: null, layer: "all", selectedId: "" };

const fmt = n => Number(n || 0).toLocaleString();
const fmtBytes = b => b >= 1048576 ? `${(b/1048576).toFixed(1)} MB` : b >= 1024 ? `${(b/1024).toFixed(1)} KB` : `${b || 0} B`;
const el = id => document.getElementById(id);
const esc = s => String(s || "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

const TOOL_LABELS = {
  kb_brief: "Session Summary",
  kb_confirm: "Keep / Reset Check",
  kb_save: "Save Note",
  kb_recall: "Search Notes",
  kb_export: "Export Card",
  kb_delete: "Delete Note",
  repo_map: "Code Map",
  read_slice: "Read Lines",
  run_compact: "Compact Output",
  local_worker: "Local Model Helper",
  session_metrics: "Session Usage",
  get_stats: "Usage Stats",
};
const TABLE_LABELS = {
  entries: "Saved Notes",
  query_log: "Call History",
  session_confirmations: "Session Decisions",
  meta: "Database Info",
  semantic_nodes: "Map Items",
  semantic_edges: "Map Connections",
};
const DB_LABELS = {
  "kb.db": "Project Notes DB",
  "global_kb.db": "Global Notes DB",
  repo: "Project",
  global: "Global",
};
const TYPE_LABELS = {
  host: "AI App",
  db: "Database",
  table: "Data Table",
  schema: "Tool Spec",
  tool: "Tool",
  topic: "Topic",
  kind: "Category",
  entry: "Saved Note",
  file: "Source File",
  symbol: "Code Symbol",
};
const REL_LABELS = {
  loads_schema: "Loads Spec",
  has_schema: "Uses Spec",
  indexes_schema: "Indexed Spec",
  contains: "Contains",
  stores: "Stores",
  belongs_to: "Topic",
  typed_as: "Category",
  tracks_file: "Watches File",
  defines_symbol: "Defines",
  maps_file: "Indexed File",
  invoked_tool: "Ran Tool",
  logs_tool: "Recorded",
  saved_note: "Saved Note",
};
const KIND_LABELS = { arch: "Architecture", command: "Command", gotcha: "Gotcha", fact: "Fact" };
const HOST_LABELS = { gemini: "Antigravity", antigravity: "Antigravity", claude: "Claude Code", copilot: "GitHub Copilot", kiro: "AWS Kiro", cli: "Terminal CLI" };
const ACRONYMS = new Set(["api", "db", "ui", "mcp", "sql", "sqlite", "cli", "id", "json", "ai", "llm", "http", "https", "sha", "fts5"]);
const humanTool = t => TOOL_LABELS[t] || String(t || "").replace(/^g?kb_/, "").replace(/[_-]+/g, " ").replace(/\b\w/g, c => c.toUpperCase());
const humanTable = t => TABLE_LABELS[t] || String(t || "").replace(/[_-]+/g, " ").replace(/\b\w/g, c => c.toUpperCase());
const humanDb = d => DB_LABELS[d] || d;
const humanType = t => TYPE_LABELS[t] || t;
const humanRel = r => REL_LABELS[r] || String(r || "").replace(/[_-]+/g, " ").replace(/\b\w/g, c => c.toUpperCase());
const humanKind = k => KIND_LABELS[k] || String(k || "").replace(/[_-]+/g, " ").replace(/\b\w/g, c => c.toUpperCase());
const humanHost = h => HOST_LABELS[String(h || "").toLowerCase()] || String(h || "Local").replace(/\b\w/g, c => c.toUpperCase());
const humanNoteId = id => {
  const m = /^(g?)kb_(\d+)$/.exec(String(id || ""));
  return m ? `${m[1] ? "Global" : "Project"} Note #${parseInt(m[2], 10)}` : String(id || "");
};
const humanSlug = s => String(s || "").replace(/[_-]+/g, " ").split(/\s+/).filter(Boolean).map(w => {
  const low = w.toLowerCase();
  if (ACRONYMS.has(low)) return low === "sqlite" ? "SQLite" : low.toUpperCase();
  if (/^v\d+$/i.test(w)) return w.toLowerCase();
  return w.charAt(0).toUpperCase() + w.slice(1);
}).join(" ");
const humanNodeLabel = n => {
  if (!n) return "";
  if (n.node_type === "schema") return `${humanTool(String(n.label || "").replace(/ schema$/i, ""))} Spec`;
  if (n.node_type === "tool") return humanTool(n.label);
  if (n.node_type === "table") return humanTable(n.label);
  if (n.node_type === "db") return humanDb(n.label);
  if (n.node_type === "host") return humanHost(n.label);
  if (n.node_type === "kind") return humanKind(n.label);
  if (n.node_type === "entry" || n.node_type === "topic") return humanSlug(n.label);
  return n.label;
};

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
      const op = (expState.scope === "both" || expState.scope === dn.dataset.scope) ? (tn.classList.contains("active") ? "0.8" : "0.32") : "0.1";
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
    `<span class="tag ${e.scope === 'global' ? 'global' : 'repo'}">${esc(humanDb(e.scope))}</span>`,
    `<span class="tag ${e.status === 'STALE' ? 'stale' : 'fresh'}">${esc(e.status === 'STALE' ? 'Needs Refresh' : 'Up to Date')}</span>`,
    `<span class="tag kind">${esc(humanKind(e.kind))} / ${esc(humanSlug(e.topic))}</span>`,
  ].join("");
  const fRows = (e.file_status || []).length ? (e.file_status || []).map(f =>
    `<div class="file-row"><span>${esc(f.path)}</span><span><span style="color:var(--muted)">${esc(f.saved_hash)} → ${esc(f.current_hash)}</span> <span class="tag ${f.status === 'STALE' ? 'stale' : 'fresh'}">${esc(f.status === 'STALE' ? 'Changed' : 'Unchanged')}</span></span></div>`
  ).join("") : `<div class="kpi-sub">No source files attached (always up to date).</div>`;
  const rawJson = JSON.stringify(e, null, 2);
  const body = `
    <div>
      <div class="dsec-lbl"><span>Saved Summary</span><button data-copy-key="sum" style="padding:3px 8px;font-size:11px;">Copy</button></div>
      <pre class="code-box">${esc(e.summary)}</pre>
    </div>
    <div class="stat-kv">
      <div class="stat-box"><div class="stat-k">Origin Invested</div><div class="stat-v" style="color:var(--burnt)">${fmt(e.tokens_burnt_origin)} tok</div></div>
      <div class="stat-box"><div class="stat-k">Stored Size</div><div class="stat-v" style="color:var(--avail)">${fmt(e.stored_tokens || 0)} tok</div></div>
      <div class="stat-box"><div class="stat-k">Saved Already</div><div class="stat-v" style="color:var(--saved)">${fmt(e.tokens_saved_total)} tok</div></div>
      <div class="stat-box"><div class="stat-k">Est. Save / Reuse</div><div class="stat-v" style="color:var(--kb)">${fmt(e.save_per_reuse || 0)} tok</div></div>
      <div class="stat-box"><div class="stat-k">Storage / Note</div><div class="stat-v" style="font-size:13px;">${esc(e.scope === 'global' ? 'Global Notes DB' : 'Project Notes DB')} · ${esc(humanNoteId(e.id))}</div></div>
      <div class="stat-box"><div class="stat-k">Saved By / Reused</div><div class="stat-v" style="font-size:13px;">${esc(humanHost(e.updated_by_host))} · ${fmt(e.hits)}×</div></div>
    </div>
    <div>
      <div class="dsec-lbl"><span>Tracked Source Files (SHA-256)</span></div>
      ${fRows}
    </div>
    <div>
      <div class="dsec-lbl"><span>Raw Row JSON (internal IDs)</span><button data-copy-key="json" style="padding:3px 8px;font-size:11px;">Copy JSON</button></div>
      <pre class="code-box" style="max-height:200px;color:#9aa5bc;">${esc(rawJson)}</pre>
    </div>`;
  openDrawer(humanSlug(e.key), badges, body, { sum: e.summary || "", json: rawJson });
}

function inspectLog(r) {
  const qFmt = prettyMaybeJson(r.query_text);
  const resFmt = prettyMaybeJson(r.result_text);
  const badges = [
    `<span class="tag ${r.scope === 'global' ? 'global' : 'repo'}">${esc(humanDb(r.scope))}</span>`,
    `<span class="tag kind">${esc(humanTool(r.tool))}</span>`,
    `<span class="tag">${esc(humanHost(r.host))}</span>`,
  ].join("");
  const body = `
    <div class="stat-kv">
      <div class="stat-box"><div class="stat-k">Call # / Time</div><div class="stat-v" style="font-size:13px;">#${esc(r.id)} · ${esc((r.ts || '').replace('T', ' ').slice(0, 19))}</div></div>
      <div class="stat-box"><div class="stat-k">Tokens (Query → Result)</div><div class="stat-v" style="font-size:13px;">${fmt(r.raw_est_tokens)} → ${fmt(r.sent_est_tokens)}</div></div>
    </div>
    <div>
      <div class="dsec-lbl"><span>Saved Query (secrets redacted)</span><button data-copy-key="q" style="padding:3px 8px;font-size:11px;">Copy</button></div>
      <pre class="code-box">${esc(qFmt)}</pre>
    </div>
    <div>
      <div class="dsec-lbl"><span>Saved Result (secrets redacted)</span><button data-copy-key="res" style="padding:3px 8px;font-size:11px;">Copy</button></div>
      <pre class="code-box">${esc(resFmt)}</pre>
    </div>`;
  openDrawer(`${humanTool(r.tool)} · Call #${r.id}`, badges, body, { q: qFmt, res: resFmt });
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

  const activeDbs = (d.databases || []).filter(db => expState.scope === "both" || db.scope === expState.scope);
  const stripOrig = activeDbs.reduce((a, x) => a + Number(x.total_origin_tokens || 0), 0);
  const stripSaved = activeDbs.reduce((a, x) => a + Number(x.total_saved_tokens || 0), 0);
  const scopedAllEntries = (d.entries || []).filter(e => expState.scope === "both" || e.scope === expState.scope);
  const stripStored = scopedAllEntries.reduce((a, x) => a + Number(x.stored_tokens || 0), 0);
  const stripReuse = scopedAllEntries.reduce((a, x) => a + Number(x.save_per_reuse || 0), 0);
  const ratioPct = stripOrig > 0 ? Math.round(((stripOrig - stripStored) / stripOrig) * 1000) / 10 : 0;
  el("expTokStrip").innerHTML = `
    <div class="tok-stat"><div class="tok-stat-k">Origin Invested</div><div class="tok-stat-v" style="color:var(--burnt)">${fmt(stripOrig)}</div><div class="tok-stat-s">tok spent learning ${scopedAllEntries.length} note(s)</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Stored in SQLite</div><div class="tok-stat-v" style="color:var(--avail)">${fmt(stripStored)}</div><div class="tok-stat-s">compact tok (${ratioPct}% smaller)</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Saved Already</div><div class="tok-stat-v" style="color:var(--saved)">${fmt(stripSaved)}</div><div class="tok-stat-s">carry-forward tok saved</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Est. Save / Reuse</div><div class="tok-stat-v" style="color:var(--kb)">${fmt(stripReuse)}</div><div class="tok-stat-s">avoided each new session</div></div>`;

  el("expDbNodes").innerHTML = (d.databases || []).map(db => {
    const active = expState.scope === db.scope;
    const c = db.counts;
    const col = db.scope === "global" ? "var(--kb)" : "#93c5fd";
    return `<button class="gnode ${active ? 'active' : ''}" data-scope="${esc(db.scope)}">
      <div class="gnode-top"><span><i class="dot" style="background:${col}"></i>${esc(humanDb(db.label))}</span><span style="color:var(--muted);font-size:11px;">${db.exists ? fmtBytes(db.size_bytes) : 'empty'}</span></div>
      <div class="gnode-sub">${c.entries} notes · ${c.query_log} calls · v${esc(db.schema_version)}</div>
      <div class="gnode-sub" style="color:var(--saved);">origin ${fmt(db.total_origin_tokens)} · saved ${fmt(db.total_saved_tokens)}</div>
    </button>`;
  }).join("");
  el("expDbNodes").querySelectorAll(".gnode").forEach(b => b.addEventListener("click", () => {
    expState.scope = (expState.scope === b.dataset.scope) ? "both" : b.dataset.scope;
    renderExplorer();
  }));

  const scopedEntries = scopedAllEntries;
  const scopedLogs = (d.query_log || []).filter(r => expState.scope === "both" || r.scope === expState.scope);
  const scopedConf = (d.confirmations || []).filter(r => expState.scope === "both" || r.db_scope === expState.scope);
  const scopedMeta = (d.meta || []).filter(r => expState.scope === "both" || r.scope === expState.scope);
  const tDefs = [
    ["entries", "Saved Notes", `${scopedEntries.length} items`, "var(--saved)"],
    ["query_log", "Call History", `${scopedLogs.length} calls`, "var(--avail)"],
    ["confirmations", "Session Decisions", `${scopedConf.length} saved`, "var(--burnt)"],
    ["meta", "Database Info", `${scopedMeta.length} settings`, "var(--kb)"],
  ];
  el("expTableNodes").innerHTML = tDefs.map(([id, label, sub, col]) =>
    `<button class="gnode ${expState.table === id ? 'active' : ''}" data-tbl="${id}">
      <div class="gnode-top"><span><i class="dot" style="background:${col}"></i>${label}</span><span style="font-size:11px;color:var(--muted);">${sub}</span></div>
    </button>`
  ).join("");
  el("expTableNodes").querySelectorAll(".gnode").forEach(b => b.addEventListener("click", () => {
    expState.table = b.dataset.tbl; expState.kind = ""; expState.topic = ""; expState.status = ""; expState.tool = "";
    renderExplorer();
  }));

  const hb = el("expHealthBar"), br = el("expBreakdown"), tp = el("expTopics");
  if (expState.table === "entries") {
    el("expBreakdownLbl").textContent = "3 · Tokens by Kind & Topic (click to filter)";
    const fCnt = scopedEntries.filter(e => e.status === "FRESH").length;
    const sCnt = scopedEntries.length - fCnt;
    const tot = Math.max(1, scopedEntries.length);
    hb.innerHTML = `<div style="display:flex;gap:8px;margin-bottom:4px;">
      <button class="tag fresh" data-st="FRESH" style="cursor:pointer;">Fresh: ${fCnt}</button>
      <button class="tag stale" data-st="STALE" style="cursor:pointer;">Stale: ${sCnt}</button>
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
    br.innerHTML = Object.entries(kMap).sort((a,b)=>(b[1].reuse - a[1].reuse) || (b[1].cnt - a[1].cnt)).map(([k, info]) =>
      `<button class="hbar-btn ${expState.kind===k?'active':''}" data-kind="${esc(k)}">
        <div class="hbar-top"><span>${esc(humanKind(k))} <span style="color:var(--muted)">(${info.cnt})</span></span><span class="mono" style="color:var(--saved);">origin ${fmt(info.orig)} · save ${fmt(info.reuse)}/reuse</span></div>
        <div class="bar-track" style="margin-top:0;height:6px;"><div style="width:${Math.max(3, ((info.reuse||info.orig||info.cnt)/kMax)*100)}%;background:var(--saved);height:100%;border-radius:999px;"></div></div>
      </button>`
    ).join("") || `<div class="kpi-sub">No saved notes for this app yet.</div>`;
    br.querySelectorAll("[data-kind]").forEach(btn => btn.addEventListener("click", () => {
      expState.kind = expState.kind === btn.dataset.kind ? "" : btn.dataset.kind; renderExplorer();
    }));

    tp.innerHTML = Object.entries(tMap).sort((a,b)=>b[1].orig-a[1].orig).map(([t, info]) =>
      `<button class="chip ${expState.topic===t?'selected':''}" data-topic="${esc(t)}">${esc(humanSlug(t))} · ${fmt(info.orig)} tok</button>`
    ).join("");
    tp.querySelectorAll("[data-topic]").forEach(btn => btn.addEventListener("click", () => {
      expState.topic = expState.topic === btn.dataset.topic ? "" : btn.dataset.topic; renderExplorer();
    }));
  } else if (expState.table === "query_log") {
    el("expBreakdownLbl").textContent = "3 · Logged Calls & Tokens by Tool";
    hb.innerHTML = ""; tp.innerHTML = "";
    const toolMap = {};
    scopedLogs.forEach(r => {
      toolMap[r.tool] ||= { cnt: 0, q: 0, res: 0 };
      toolMap[r.tool].cnt += 1; toolMap[r.tool].q += Number(r.raw_est_tokens || 0); toolMap[r.tool].res += Number(r.sent_est_tokens || 0);
    });
    const maxV = Math.max(1, ...Object.values(toolMap).map(x => x.q + x.res));
    br.innerHTML = Object.entries(toolMap).sort((a,b)=>(b[1].q+b[1].res)-(a[1].q+a[1].res)).map(([t, info]) =>
      `<button class="hbar-btn ${expState.tool===t?'active':''}" data-tool="${esc(t)}">
        <div class="hbar-top"><span>${esc(humanTool(t))} (${info.cnt}×)</span><span class="mono" style="color:var(--burnt);">${fmt(info.q + info.res)} tok</span></div>
        <div class="bar-track" style="margin-top:0;height:6px;"><div style="width:${Math.max(4, ((info.q+info.res)/maxV)*100)}%;background:var(--avail);height:100%;border-radius:999px;"></div></div>
      </button>`
    ).join("") || `<div class="kpi-sub">No call history recorded for this app yet.</div>`;
    br.querySelectorAll("[data-tool]").forEach(btn => btn.addEventListener("click", () => {
      expState.tool = expState.tool === btn.dataset.tool ? "" : btn.dataset.tool; renderExplorer();
    }));
  } else {
    el("expBreakdownLbl").textContent = "3 · Table Summary";
    hb.innerHTML = ""; tp.innerHTML = "";
    br.innerHTML = `<div class="kpi-sub">${expState.table === 'confirmations' ? 'Per-session answers to "Continue with saved knowledge?" (keep or clean).' : 'SQLite schema version, timestamps, and cumulative carry-forward token totals.'}</div>`;
  }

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
          <span class="tag ${e.scope==='global'?'global':'repo'}">${esc(humanDb(e.scope))}</span>
          <span class="tag ${e.status==='STALE'?'stale':'fresh'}">${esc(e.status === 'STALE' ? 'Needs Refresh' : 'Up to Date')}</span>
          <span class="tag kind">${esc(humanKind(e.kind))} / ${esc(humanSlug(e.topic))}</span>
        </div>
        <div class="ecard-key">${esc(humanSlug(e.key))}</div>
        <div class="ecard-sum">${esc(e.summary)}</div>
        <div class="ecard-tokbar">
          <div class="ecard-toknums">
            <span style="color:var(--burnt)">origin ${fmt(orig)} → ${fmt(stored)} tok</span>
            <span style="color:var(--saved)">${orig > 0 ? `save ${fmt(saveReuse)}/reuse` : `${fmt(stored)} stored`}</span>
          </div>
          <div class="bar-track" style="margin-top:0;height:6px;">
            <div style="width:${orig > 0 ? savedPct : 100}%;background:${orig > 0 ? 'var(--saved)' : 'var(--avail)'};height:100%;border-radius:999px;"></div>
          </div>
        </div>
        <div class="ecard-foot"><span>${(e.source_files||[]).length} file(s) · ${fmt(e.hits)} hits</span><span>${savedDone > 0 ? `${fmt(savedDone)} saved` : 'click for details'}</span></div>
      </button>`;
    }).join("")}</div>` : `<div class="kpi-sub" style="padding:20px;">No saved notes match this filter.</div>`;
    cont.querySelectorAll(".ecard").forEach(btn => btn.addEventListener("click", () => inspectEntry(rows[Number(btn.dataset.eidx)])));
  } else if (expState.table === "query_log") {
    const rows = scopedLogs.filter(r =>
      (!expState.tool || r.tool === expState.tool) &&
      (!q || `${r.tool} ${humanTool(r.tool)} ${r.host} ${r.session_id} ${r.query_text} ${r.result_text}`.toLowerCase().includes(q))
    );
    el("expShowing").textContent = `${rows.length} of ${scopedLogs.length} call(s)`;
    cont.innerHTML = rows.length ? `<div style="padding:6px 12px 14px;overflow-x:auto;"><table><thead><tr><th>#</th><th>Time</th><th>Tool</th><th>Tokens (Q → R)</th><th style="min-width:180px;">Saved Query</th><th style="min-width:320px;">Saved Result</th></tr></thead><tbody>${rows.map((r,i) => `
      <tr class="click-row" data-lidx="${i}">
        <td>#${esc(r.id)}</td>
        <td class="plain" style="white-space:nowrap;">${esc((r.ts||'').replace('T',' ').slice(0,19))}</td>
        <td class="plain" style="color:var(--avail);font-weight:600;">${esc(humanTool(r.tool))}</td>
        <td style="white-space:nowrap;">${fmt(r.raw_est_tokens)} → ${fmt(r.sent_est_tokens)}</td>
        <td class="plain">${esc((r.query_text||'').slice(0, 180))}</td>
        <td class="plain">${esc((r.result_text||'').slice(0, 280))}</td>
      </tr>`).join("")}</tbody></table></div>` : `<div class="kpi-sub" style="padding:20px;">No matching call history yet.</div>`;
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
      </tr>`).join("")}</tbody></table></div>` : `<div class="kpi-sub" style="padding:20px;">No confirmations recorded for this host yet.</div>`;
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

function render(data) {
  const s = data.summary;
  const kb = data.kb;
  const hLabel = data.include_all_hosts ? "All Hosts" : data.host_label;
  el("hostBadge").textContent = `Host: ${hLabel}`;
  el("projectLabel").textContent = `project: ${data.project} · window: ${fmt(data.budget)} tok (${data.budget_source})`;
  el("budgetInput").value = data.budget;

  el("lblAvail").innerHTML = `<i class="dot" style="background:var(--avail)"></i>01 · ${esc(hLabel)} Available`;
  el("lblBurnt").innerHTML = `<i class="dot" style="background:var(--burnt)"></i>02 · ${esc(hLabel)} Used`;
  el("toolPanelTitle").textContent = `${hLabel} Activity by Tool`;
  el("hostPanelTitle").textContent = `${hLabel} Summary`;
  el("hostWindowTag").textContent = `${fmt(data.budget)} tok window`;
  el("recentTitle").textContent = `Recent ${hLabel} Calls`;

  const sel = el("sessionSelect");
  const cur = data.selected_session || "all";
  const opts = [`<option value="all">All ${esc(hLabel)} sessions (${data.sessions.length})</option>`]
    .concat(data.sessions.map(x => `<option value="${esc(x.session_id)}">${esc(x.session_id)} · ${fmt(x.burnt)} used</option>`));
  sel.innerHTML = opts.join("");
  sel.value = cur;

  const leftPct = Math.max(0, Math.round((100 - s.pct_used) * 100) / 100);
  el("valAvail").textContent = fmt(s.available);
  el("pctLeft").textContent = `${leftPct}% left`;
  el("subAvail").textContent = `of ${fmt(data.budget)} token window`;
  el("barAvail").style.width = `${leftPct}%`;

  el("valBurnt").textContent = fmt(s.burnt);
  el("pctUsed").textContent = `${s.pct_used}% used`;
  el("subBurnt").textContent = `across ${fmt(s.calls)} tracked call(s) (${fmt(s.query_log_calls)} from Call History)`;
  el("barBurnt").style.width = `${Math.min(100, s.pct_used)}%`;

  el("valSaved").textContent = fmt(s.saved);
  el("pctSaved").textContent = `${s.pct_saved}% vs raw`;
  el("subSaved").textContent = `Notes reused: ${fmt(s.kb_saved)} · Tools: ${fmt(s.tool_saved)} tok`;
  el("barSaved").style.width = `${Math.min(100, s.pct_saved)}%`;

  const totalKb = kb.repo_entries + kb.global_entries;
  const freshPct = totalKb ? Math.round((kb.fresh / totalKb) * 100) : 0;
  el("valKb").textContent = `${totalKb} notes`;
  el("kbHealth").textContent = kb.stale > 0 ? `${kb.stale} stale` : `${kb.fresh} fresh`;
  el("subKb").textContent = `Project ${kb.repo_entries} · Global ${kb.global_entries} · ${fmt(kb.query_log_count)} logged`;
  el("barKb").style.width = `${freshPct}%`;

  // Tool bars
  el("toolCallsTotal").textContent = `${fmt(s.calls)} calls`;
  const tools = Object.entries(data.by_tool || {}).sort((a, b) => (b[1].burnt + b[1].saved) - (a[1].burnt + a[1].saved));
  const maxT = Math.max(1, ...tools.map(t => t[1].burnt + t[1].saved));
  el("toolsPanel").innerHTML = tools.length ? tools.map(([name, b]) => {
    const w = Math.max(4, Math.round(((b.burnt + b.saved) / maxT) * 100));
    const col = b.saved > 0 ? "var(--saved)" : "var(--burnt)";
    return `<div class="tool-row">
      <div class="tool-meta"><span>${esc(humanTool(name))}</span><span style="color:var(--muted);font-size:12px;">${b.calls}× · used ${fmt(b.burnt)} · saved ${fmt(b.saved)}</span></div>
      <div class="bar-track" style="margin-top:0"><div class="bar-fill" style="width:${w}%;background:${col}"></div></div>
    </div>`;
  }).join("") : `<div class="kpi-sub">No calls tracked for ${esc(hLabel)} yet.</div>`;

  // Active host summary (replaces cluttered multi-host panel)
  const dbPills = (kb.databases || []).map(db =>
    `${esc(humanDb(db.label))} (${db.exists ? fmtBytes(db.size_bytes) : 'empty'})`
  ).join(" · ");
  el("hostSummaryPanel").innerHTML = `
    <div class="stat-kv">
      <div class="stat-box"><div class="stat-k">Origin Invested</div><div class="stat-v" style="color:var(--burnt)">${fmt(kb.origin_tokens)} tok</div></div>
      <div class="stat-box"><div class="stat-k">Stored in SQLite</div><div class="stat-v" style="color:var(--avail)">${fmt(kb.stored_tokens)} tok</div></div>
      <div class="stat-box"><div class="stat-k">Saved Already</div><div class="stat-v" style="color:var(--saved)">${fmt(kb.total_saved_all_sessions)} tok</div></div>
      <div class="stat-box"><div class="stat-k">Est. Save / Reuse</div><div class="stat-v" style="color:var(--kb)">${fmt(kb.save_per_reuse)} tok</div></div>
    </div>
    <div class="kpi-sub" style="margin-top:10px;">Storage: ${dbPills} · Engine: <span class="mono">${esc(kb.engine)}</span></div>`;

  // Confirmation banner
  const cBanner = el("confirmBanner");
  if (kb.needs_confirm && totalKb > 0) {
    cBanner.style.display = "flex";
    el("confirmText").textContent = `Session ${kb.active_session_id || ""} found ${kb.repo_entries} repo + ${kb.global_entries} global notes (${kb.fresh} fresh, ${kb.stale} stale) in SQLite. Keep them, or wipe the database to start fresh?`;
  } else {
    cBanner.style.display = "none";
  }

  // Recent table
  el("recentCount").textContent = `${data.recent.length} event(s)`;
  el("recentBody").innerHTML = data.recent.length ? data.recent.map(r => `
    <tr>
      <td class="plain" style="white-space:nowrap;">${esc((r.ts || "").replace("T", " ").slice(0, 19))}</td>
      <td>${esc(r.session_id)}</td>
      <td class="plain" style="color:var(--avail);font-weight:600;">${esc(humanTool(r.tool))}</td>
      <td class="plain">${esc(r.src === 'query_log' ? 'Call History' : 'Token Log')}</td>
      <td>${fmt(r.raw)}</td>
      <td style="color:var(--burnt)">${fmt(r.burnt)}</td>
      <td style="color:var(--saved)">${fmt(r.saved)}</td>
      <td class="plain">${esc(r.note || "")}</td>
    </tr>`).join("") : `<tr><td colspan="8" class="plain" style="text-align:center;padding:16px">No calls logged for ${esc(hLabel)} yet.</td></tr>`;

  el("footerNote").textContent = data.estimate_note || "";
  if (data.kb_explorer) { expState.data = data.kb_explorer; renderExplorer(); }
}

function drawSemEdges() {
  const wrap = el("semCanvas");
  const svg = el("semSvg");
  const d = semState.data;
  if (!wrap || !svg || !d) return;
  const wr = wrap.getBoundingClientRect();
  svg.setAttribute("viewBox", `0 0 ${wrap.scrollWidth} ${wr.height}`);
  svg.style.width = `${wrap.scrollWidth}px`;
  const domMap = {};
  wrap.querySelectorAll(".snode").forEach(n => { domMap[n.dataset.nid] = n; });
  const sel = semState.selectedId;
  const relCol = {
    loads_schema: "#fbbf24", has_schema: "#fbbf24", indexes_schema: "#fbbf24",
    contains: "#93c5fd", stores: "#6ee7b7", belongs_to: "#c4b5fd", typed_as: "#c4b5fd",
    tracks_file: "#fca5a5", defines_symbol: "#5eead4", maps_file: "#5eead4",
    invoked_tool: "#5eead4", logs_tool: "#93c5fd", saved_note: "#6ee7b7"
  };
  const paths = [];
  (d.edges || []).forEach(ed => {
    const a = domMap[ed.src_id], b = domMap[ed.dst_id];
    if (!a || !b) return;
    const active = !sel || ed.src_id === sel || ed.dst_id === sel;
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    const sL = wrap.scrollLeft;
    const leftToRight = ra.left <= rb.left;
    const x1 = (leftToRight ? ra.right : ra.left) - wr.left + sL;
    const y1 = ra.top - wr.top + ra.height / 2;
    const x2 = (leftToRight ? rb.left : rb.right) - wr.left + sL;
    const y2 = rb.top - wr.top + rb.height / 2;
    const dx = Math.max(20, Math.abs(x2 - x1) * 0.48);
    const c1x = leftToRight ? x1 + dx : x1 - dx;
    const c2x = leftToRight ? x2 - dx : x2 + dx;
    const op = sel ? (active ? "0.9" : "0.06") : "0.34";
    const sw = (sel && active) ? "2.4" : "1.5";
    const col = relCol[ed.relation] || "#64748b";
    paths.push(`<path d="M ${x1} ${y1} C ${c1x} ${y1}, ${c2x} ${y2}, ${x2} ${y2}" fill="none" stroke="${col}" stroke-opacity="${op}" stroke-width="${sw}"/>`);
  });
  svg.innerHTML = paths.join("");
}

function inspectSemanticNode(nid) {
  const d = semState.data;
  if (!d) return;
  const node = (d.nodes || []).find(n => n.id === nid);
  if (!node) return;
  semState.selectedId = nid;
  applySemHighlight();
  const inc = (d.edges || []).filter(e => e.dst_id === nid);
  const out = (d.edges || []).filter(e => e.src_id === nid);
  const byId = Object.fromEntries((d.nodes || []).map(n => [n.id, n]));
  const chipList = (list, dir) => list.length ? list.map(e => {
    const otherId = dir === "in" ? e.src_id : e.dst_id;
    const on = byId[otherId];
    return `<button class="rel-chip" data-hop="${esc(otherId)}">${esc(humanRel(e.relation))} ${dir === 'in' ? '←' : '→'} <b>${esc(on ? humanNodeLabel(on) : otherId)}</b></button>`;
  }).join("") : `<span class="kpi-sub">None</span>`;
  const badges = [
    `<span class="tag ${node.scope === 'global' ? 'global' : 'repo'}">${esc(humanDb(node.scope))}</span>`,
    `<span class="tag kind">${esc(humanType(node.node_type))}</span>`,
    node.est_tokens > 0 ? `<span class="tag ${node.node_type==='schema'?'stale':'fresh'}">~${fmt(node.est_tokens)} tok</span>` : "",
  ].filter(Boolean).join("");
  const body = `
    <div>
      <div class="dsec-lbl"><span>Details</span><button data-copy-key="det" style="padding:3px 8px;font-size:11px;">Copy</button></div>
      <pre class="code-box">${esc(node.detail || node.label)}</pre>
    </div>
    <div class="stat-kv">
      <div class="stat-box"><div class="stat-k">Category</div><div class="stat-v" style="font-size:13px;">${esc(humanType(node.node_type))} · ${esc(humanDb(node.scope))}</div></div>
      <div class="stat-box"><div class="stat-k">Est. Token Weight</div><div class="stat-v" style="font-size:13px;color:var(--burnt)">${fmt(node.est_tokens)} tok</div></div>
    </div>
    <div><div class="dsec-lbl"><span>Incoming Links (${inc.length})</span></div><div>${chipList(inc, "in")}</div></div>
    <div><div class="dsec-lbl"><span>Outgoing Links (${out.length})</span></div><div>${chipList(out, "out")}</div></div>`;
  openDrawer(humanNodeLabel(node), badges, body, { det: node.detail || node.label });
  el("drawerBody").querySelectorAll("[data-hop]").forEach(btn =>
    btn.addEventListener("click", () => inspectSemanticNode(btn.dataset.hop))
  );
}

function applySemHighlight() {
  const wrap = el("semCanvas");
  const d = semState.data;
  if (!wrap || !d) return;
  const sel = semState.selectedId;
  const nbrs = new Set();
  if (sel) {
    (d.edges || []).forEach(e => {
      if (e.src_id === sel) nbrs.add(e.dst_id);
      if (e.dst_id === sel) nbrs.add(e.src_id);
    });
  }
  wrap.querySelectorAll(".snode").forEach(btn => {
    const id = btn.dataset.nid;
    btn.classList.toggle("selected", id === sel);
    btn.classList.toggle("neighbor", Boolean(sel && id !== sel && nbrs.has(id)));
    btn.classList.toggle("dim", Boolean(sel && id !== sel && !nbrs.has(id)));
  });
  requestAnimationFrame(drawSemEdges);
}

function renderSemantics() {
  const d = semState.data;
  if (!d) return;
  const nc = d.node_counts || {};
  const fileCount = nc.file || 0;
  const symCount = nc.symbol || 0;
  el("semSummary").textContent = `${(d.nodes||[]).length} nodes · ${(d.edges||[]).length} edges`;
  el("semStrip").innerHTML = `
    <div class="tok-stat"><div class="tok-stat-k">Tool Spec Cost</div><div class="tok-stat-v" style="color:var(--burnt)">${fmt(d.schema_tokens_total)}</div><div class="tok-stat-s">est. tok/turn across ${nc.schema || 0} tool specs</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Repo Files Mapped</div><div class="tok-stat-v" style="color:var(--avail)">${fmt(fileCount)}</div><div class="tok-stat-s">~${fmt(d.file_tokens_total)} full-file tok if read raw</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Code Symbols</div><div class="tok-stat-v" style="color:var(--saved)">${fmt(symCount)}</div><div class="tok-stat-s">saved inside Map Items</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Data Links</div><div class="tok-stat-v" style="color:var(--kb)">${fmt((d.edges||[]).length)}</div><div class="tok-stat-s">saved inside Map Connections</div></div>`;

  const byT = t => (d.nodes || []).filter(n => n.node_type === t);
  let cols;
  if (semState.layer === "schemas") {
    cols = [
      ["Hosts", byT("host")],
      ["MCP Tool Schemas (token cost)", byT("schema").sort((a,b)=>b.est_tokens-a.est_tokens)],
      ["Tools", byT("tool")],
      ["Indexed Table", byT("table").filter(n => n.label === "semantic_nodes" || n.label === "query_log")],
    ];
  } else if (semState.layer === "storage") {
    cols = [
      ["Hosts", byT("host")],
      ["SQLite Databases", byT("db")],
      ["SQLite Tables", byT("table")],
      ["Stored Entities", [...byT("topic").slice(0,5), ...byT("kind")]],
    ];
  } else if (semState.layer === "notes") {
    cols = [
      ["Hosts & Tables", [...byT("host"), ...byT("table").filter(n=>n.label==="entries")]],
      ["Saved Notes", byT("entry")],
      ["Topics & Kinds", [...byT("topic"), ...byT("kind")]],
      ["Tracked Files", byT("file").slice(0, 10)],
    ];
  } else if (semState.layer === "code") {
    cols = [
      ["Semantic Table", byT("table").filter(n => n.label === "semantic_nodes")],
      ["Repo Files (by raw tok)", byT("file").filter(n => n.est_tokens > 0).sort((a,b)=>b.est_tokens-a.est_tokens).slice(0, 10)],
      ["Symbols (sample)", byT("symbol").slice(0, 12)],
      ["Tracked by Notes", byT("entry").slice(0, 8)],
    ];
  } else {
    cols = [
      ["1 · Hosts & DBs", [...byT("host"), ...byT("db")]],
      ["2 · Schemas & Tables", [...byT("schema").slice(0, 6), ...byT("table").slice(0, 5)]],
      ["3 · Tools & Topics", [...byT("tool").slice(0, 6), ...byT("topic").slice(0, 5)]],
      ["4 · Saved Data & Files", [...byT("entry").slice(0, 6), ...byT("file").filter(n=>n.est_tokens>0).sort((a,b)=>b.est_tokens-a.est_tokens).slice(0, 5)]],
    ];
  }

  const colColor = { host: "var(--avail)", db: "#93c5fd", table: "var(--kb)", schema: "var(--burnt)", tool: "var(--avail)", topic: "var(--kb)", kind: "#fde68a", entry: "var(--saved)", file: "#fca5a5", symbol: "var(--avail)" };
  el("semGrid").innerHTML = cols.map(([title, list]) => `
    <div class="sem-col">
      <div class="exp-col-lbl">${esc(title)} (${list.length})</div>
      ${list.map(n => `<button class="snode" data-nid="${esc(n.id)}">
        <div class="snode-t"><span><i class="dot" style="background:${colColor[n.node_type]||'var(--muted)'}"></i>${esc(humanNodeLabel(n))}</span>${n.est_tokens > 0 ? `<span class="mono" style="font-size:10.5px;color:${n.node_type==='schema'?'var(--burnt)':'var(--saved)'}">~${fmt(n.est_tokens)}</span>` : ''}</div>
        <div class="snode-m">${esc(humanType(n.node_type))} · ${esc(humanDb(n.scope))}</div>
      </button>`).join("") || `<div class="kpi-sub">None</div>`}
    </div>`).join("");
  el("semGrid").querySelectorAll(".snode").forEach(btn =>
    btn.addEventListener("click", () => inspectSemanticNode(btn.dataset.nid))
  );

  // Schema token burn bar chart
  const schemas = d.top_schemas || [];
  el("semSchemaTotal").textContent = `Total ≈ ${fmt(d.schema_tokens_total)} tok/turn`;
  const sMax = Math.max(1, ...schemas.map(s => Number(s.est_tokens || 0)));
  el("semSchemaBars").innerHTML = schemas.map(sc => `
    <button class="hbar-btn" data-snid="${esc(sc.id)}">
      <div class="hbar-top"><span>${esc(humanTool(sc.label.replace(/ schema$/i,'')))}</span><span class="mono" style="color:var(--burnt);">~${fmt(sc.est_tokens)} tok</span></div>
      <div class="bar-track" style="margin-top:0;height:6px;"><div style="width:${Math.max(4, (sc.est_tokens/sMax)*100)}%;background:var(--burnt);height:100%;border-radius:999px;"></div></div>
    </button>`).join("") || `<div class="kpi-sub">Click Sync Graph to measure tool specs.</div>`;
  el("semSchemaBars").querySelectorAll("[data-snid]").forEach(btn =>
    btn.addEventListener("click", () => inspectSemanticNode(btn.dataset.snid))
  );
  applySemHighlight();
}

async function loadSemantics(syncFirst = false) {
  if (EMBEDDED_SNAPSHOT && EMBEDDED_SNAPSHOT.semantic_graph) {
    semState.data = EMBEDDED_SNAPSHOT.semantic_graph;
    renderSemantics();
    return;
  }
  const url = syncFirst ? "/api/kb/graph/sync" : "/api/kb/graph";
  const opts = syncFirst ? { method: "POST" } : {};
  try {
    const resp = await fetch(url, opts);
    semState.data = await resp.json();
    renderSemantics();
  } catch {}
}

async function loadData() {
  if (EMBEDDED_SNAPSHOT) { render(EMBEDDED_SNAPSHOT); loadSemantics(); return; }
  const q = new URLSearchParams({ session: state.session });
  if (state.budget) q.set("budget", state.budget);
  if (state.allHosts) q.set("all_hosts", "1");
  const resp = await fetch(`/api/dashboard?${q}`);
  const data = await resp.json();
  render(data);
  loadSemantics();
}

el("sessionSelect").addEventListener("change", e => { state.session = e.target.value; loadData(); });
el("allHostsChk").addEventListener("change", e => { state.allHosts = e.target.checked; state.session = "all"; loadData(); });
el("saveBudgetBtn").addEventListener("click", async () => {
  const val = parseInt(el("budgetInput").value, 10);
  if (!val || val < 1000) return;
  state.budget = val;
  if (!EMBEDDED_SNAPSHOT) {
    await fetch("/api/budget", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ budget: val }) });
  }
  loadData();
});
el("refreshBtn").addEventListener("click", loadData);
async function sendKbConfirm(keep) {
  if (EMBEDDED_SNAPSHOT) return;
  const scope = (!keep && el("alsoCleanGlobal").checked) ? "both" : "repo";
  await fetch("/api/kb/confirm", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ keep, scope, session: state.session === "all" ? "" : state.session })
  });
  loadData();
}
el("confirmKeepBtn").addEventListener("click", () => sendKbConfirm(true));
el("confirmCleanBtn").addEventListener("click", () => sendKbConfirm(false));
el("liveBtn").addEventListener("click", () => {
  state.live = !state.live;
  el("liveBtn").classList.toggle("active", state.live);
  el("liveDot").style.background = state.live ? "var(--saved)" : "var(--muted)";
});
el("nodeKb").addEventListener("click", () => el("explorerSection").scrollIntoView({ behavior: "smooth", block: "start" }));
el("expSearch").addEventListener("input", e => { expState.search = e.target.value; renderExplorer(); });
el("expClearBtn").addEventListener("click", () => {
  expState.scope = "both"; expState.kind = ""; expState.topic = ""; expState.status = ""; expState.tool = ""; expState.search = "";
  el("expSearch").value = "";
  renderExplorer();
});
el("drawerCloseBtn").addEventListener("click", () => { semState.selectedId = ""; applySemHighlight(); closeDrawer(); });
el("drawerBackdrop").addEventListener("click", () => { semState.selectedId = ""; applySemHighlight(); closeDrawer(); });
el("semSyncBtn").addEventListener("click", () => loadSemantics(true));
el("semTabs").querySelectorAll(".chip").forEach(btn => btn.addEventListener("click", () => {
  semState.layer = btn.dataset.layer;
  semState.selectedId = "";
  el("semTabs").querySelectorAll(".chip").forEach(c => c.classList.toggle("selected", c === btn));
  renderSemantics();
}));
function showToast(msg) {
  const t = el("toastMsg");
  t.textContent = msg;
  t.classList.add("open");
  setTimeout(() => t.classList.remove("open"), 3600);
}
function openClearModal() { if (!EMBEDDED_SNAPSHOT) el("clearModal").classList.add("open"); }
function closeClearModal() { el("clearModal").classList.remove("open"); }
el("clearAllBtn").addEventListener("click", openClearModal);
el("clearCancelBtn").addEventListener("click", closeClearModal);
el("clearModal").addEventListener("click", e => { if (e.target === el("clearModal")) closeClearModal(); });
el("clearConfirmBtn").addEventListener("click", async () => {
  const includeGlobal = el("clearGlobalChk").checked;
  const resp = await fetch("/api/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ confirm: true, include_global: includeGlobal })
  });
  const res = await resp.json();
  closeClearModal();
  closeDrawer();
  semState.selectedId = "";
  expState.scope = "both"; expState.kind = ""; expState.topic = ""; expState.status = ""; expState.tool = ""; expState.search = "";
  el("expSearch").value = "";
  state.session = "all";
  showToast(`Cleared ${fmt(res.deleted_db_rows)} DB row(s) and ${fmt(res.cleared_file_count)} cache file(s).`);
  loadData();
});
window.addEventListener("keydown", e => { if (e.key === "Escape") { closeClearModal(); semState.selectedId = ""; applySemHighlight(); closeDrawer(); } });
window.addEventListener("resize", () => { drawExpWires(); drawSemEdges(); });

if (EMBEDDED_SNAPSHOT) {
  el("liveBtn").style.display = "none";
  el("saveBudgetBtn").style.display = "none";
  el("clearAllBtn").style.display = "none";
  el("allHostsChk").disabled = true;
  render(EMBEDDED_SNAPSHOT);
} else {
  loadData();
  state.timer = setInterval(() => { if (state.live) loadData(); }, 3000);
}
</script>
</body>
</html>
"""


def render_html(embedded_snapshot: dict | None = None) -> str:
    payload = json.dumps(embedded_snapshot) if embedded_snapshot is not None else "null"
    return HTML_TEMPLATE.replace("__EMBEDDED_SNAPSHOT__", payload)


def clear_all_data(root: str | Path = ".", include_global: bool = True) -> dict:
    """Wipe SQLite databases (entries, query_log, semantic_nodes, semantic_edges) plus local cache/logs/telemetry."""
    scope = "both" if include_global else "repo"
    cleaned = knowledge_store.kb_clean(scope=scope, root=root)
    cleared_files: list[str] = []

    for fname in ("slice_cache.json", telemetry.TELEMETRY_FILE.name):
        fp = telemetry.STATE_DIR / fname
        if fp.exists():
            try:
                fp.unlink()
                cleared_files.append(fname)
            except OSError:
                pass

    logs_dir = telemetry.STATE_DIR / "logs"
    if logs_dir.is_dir():
        for lf in logs_dir.glob("*.log"):
            try:
                lf.unlink()
                cleared_files.append(f"logs/{lf.name}")
            except OSError:
                pass

    return {
        "scope": scope,
        "deleted_db_rows": int(cleaned.get("deleted", 0)),
        "db_paths": cleaned.get("db_paths", []),
        "cleared_files": cleared_files,
        "cleared_file_count": len(cleared_files),
    }


def export_html(
    out_path: str | Path,
    root: str | Path = ".",
    session_id: str | None = None,
    budget: int | None = None,
    include_all_hosts: bool = False,
) -> Path:
    snap = build_snapshot(root=root, session_id=session_id, budget_override=budget, include_all_hosts=include_all_hosts)
    knowledge_store.sync_semantics(root=root, scope="both")
    snap["semantic_graph"] = knowledge_store.get_semantic_graph(root=root, scope="both")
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
    knowledge_store.sync_semantics(root=repo_root, scope="both")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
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
                all_h = (qs.get("all_hosts") or ["0"])[0] in ("1", "true", "yes")
                snap = build_snapshot(root=repo_root, session_id=sid, budget_override=b_val, include_all_hosts=all_h)
                self._send(200, json.dumps(snap).encode("utf-8"), "application/json; charset=utf-8")
                return
            if parsed.path == "/api/kb/explorer":
                qs = parse_qs(parsed.query)
                sc = (qs.get("scope") or ["both"])[0]
                lim_raw = (qs.get("limit") or ["200"])[0]
                lim = int(lim_raw) if lim_raw.isdigit() else 200
                all_h = (qs.get("all_hosts") or ["0"])[0] in ("1", "true", "yes")
                active_h = detect_host()
                exp = knowledge_store.get_db_explorer(root=repo_root, scope=sc, log_limit=lim)
                exp = _filter_explorer(exp, _allowed_hosts(active_h, all_h))
                self._send(200, json.dumps(exp).encode("utf-8"), "application/json; charset=utf-8")
                return
            if parsed.path == "/api/kb/graph":
                g = knowledge_store.get_semantic_graph(root=repo_root, scope="both")
                self._send(200, json.dumps(g).encode("utf-8"), "application/json; charset=utf-8")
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
            if parsed.path == "/api/clear":
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8"))
                    if not body.get("confirm"):
                        self._send(400, json.dumps({"error": "confirm=true required"}).encode("utf-8"), "application/json")
                        return
                    include_global = bool(body.get("include_global", True))
                    res = clear_all_data(root=repo_root, include_global=include_global)
                    self._send(200, json.dumps(res).encode("utf-8"), "application/json")
                except (ValueError, json.JSONDecodeError) as e:
                    self._send(400, json.dumps({"error": str(e)}).encode("utf-8"), "application/json")
                return
            if parsed.path == "/api/kb/graph/sync":
                knowledge_store.sync_semantics(root=repo_root, scope="both")
                g = knowledge_store.get_semantic_graph(root=repo_root, scope="both")
                self._send(200, json.dumps(g).encode("utf-8"), "application/json; charset=utf-8")
                return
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
    print(f"brk-token-carry Token Board running at {url} (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
