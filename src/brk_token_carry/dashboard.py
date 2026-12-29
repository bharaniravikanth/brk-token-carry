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

  /* Semantic & Schema Data Map — Neural Filament Atlas */
  .sem-wrap { margin-bottom: 16px; overflow: hidden; }
  .sem-stage {
    position: relative; width: 100%; height: 640px; min-height: 460px;
    background: radial-gradient(circle at 64% 48%, #0a1017 0%, #030609 55%, #010203 100%);
    border-bottom: 1px solid rgba(255,255,255,0.08);
    overflow: hidden; cursor: grab; user-select: none; touch-action: none;
  }
  .sem-stage.dragging { cursor: grabbing; }
  .sem-stage:fullscreen { width: 100vw; height: 100vh; border: none; }
  .sem-neural-canvas { display: block; width: 100%; height: 100%; }
  .sem-hud {
    position: absolute; top: 12px; right: 12px; z-index: 6;
    display: flex; align-items: center; gap: 5px;
    background: rgba(4, 8, 12, 0.72); border: 1px solid rgba(160, 210, 225, 0.22);
    border-radius: 999px; padding: 4px 6px; backdrop-filter: blur(8px);
  }
  .sem-hud button {
    background: transparent; border: 1px solid rgba(255,255,255,0.14); color: #d8eef4;
    border-radius: 999px; padding: 3px 9px; font-size: 11px; line-height: 1.2; cursor: pointer;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  }
  .sem-hud button:hover { border-color: #62e6ee; color: #62e6ee; background: rgba(98,230,238,0.1); }
  .sem-hud button.active { background: #62e6ee; color: #031418; border-color: #62e6ee; font-weight: 700; }
  .sem-empty-cta {
    display: none; position: absolute; inset: 0; z-index: 5;
    align-items: center; justify-content: center; flex-direction: column; gap: 10px;
    pointer-events: none; text-align: center;
  }
  .sem-empty-cta.open { display: flex; }
  .sem-empty-cta button {
    pointer-events: auto; background: #62e6ee; color: #031418; border: none;
    border-radius: 3px; padding: 7px 16px; font-weight: 700; font-size: 11.5px;
    letter-spacing: 0.08em; text-transform: uppercase; cursor: pointer;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  }
  .sem-empty-cta button:hover { background: #9bf3f8; }
  .sem-tooltip {
    position: fixed; z-index: 110; pointer-events: none; display: none;
    max-width: 280px; padding: 9px 12px; border-radius: 6px;
    background: rgba(4, 8, 13, 0.94); border: 1px solid rgba(98, 230, 238, 0.55);
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.72); color: #e8f4f8;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; line-height: 1.45;
  }
  .sem-tooltip.open { display: block; }
  .sem-tt-title { font-weight: 700; color: #62e6ee; font-size: 12px; margin-bottom: 3px; word-break: break-word; }
  .sem-tt-meta { color: #9fb7c4; font-size: 10.5px; }
  .sem-tt-tok { color: #f8fbfe; margin-top: 4px; font-weight: 600; }
  .sem-bars { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 8px; padding: 12px 16px 14px; background: #070b10; }
  .sem-bars .hbar-btn { background: rgba(14, 21, 29, 0.85); border-color: rgba(160, 210, 225, 0.14); }
  .sem-bars .hbar-btn:hover { border-color: #62e6ee; background: rgba(98, 230, 238, 0.08); }
  .rel-chip {
    display: inline-flex; align-items: center; gap: 5px; padding: 4px 9px; margin: 2px 4px 2px 0;
    border-radius: 999px; font-size: 11px; background: var(--card-2); border: 1px solid var(--border); color: var(--text); cursor: pointer;
  }
  .rel-chip:hover { border-color: #62e6ee; }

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
      <span id="semHint" style="font-size:11.5px;color:var(--muted);">Hover to trace fibers · Click any bubble or pill to inspect · Drag to pan · Scroll to zoom</span>
    </div>
    <div class="sem-stage" id="semCanvas">
      <canvas class="sem-neural-canvas" id="semNeuralCanvas"></canvas>
      <div class="sem-hud">
        <button id="semZoomOutBtn" title="Zoom out">−</button>
        <button id="semZoomInBtn" title="Zoom in">+</button>
        <button id="semResetBtn" title="Reset camera">Reset</button>
        <button id="semPulseBtn" class="active" title="Toggle filament shimmer">Pulse</button>
        <button id="semFullBtn" title="Toggle fullscreen">Expand</button>
      </div>
      <div class="sem-empty-cta" id="semEmptyCta">
        <div style="color:#b8d4e0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;letter-spacing:0.12em;text-transform:uppercase;">No Mapped Nodes Yet</div>
        <div style="color:#6c8696;font-size:12px;max-width:340px;">Run a quick scan to map tool specs, source files, code symbols, and saved notes into this neural atlas.</div>
        <button id="semEmptySyncBtn">Sync Graph</button>
      </div>
      <div class="sem-tooltip" id="semTooltip"></div>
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
let semState = {
  data: null, layer: "all", selectedId: "", hoverId: "",
  view: { x: 0, y: 0, k: 1 }, dragging: false, dragMoved: false,
  lastPt: { x: 0, y: 0 }, layout: null, animId: 0, pulse: true,
  stats: { host: "Antigravity", budget: 0, used: 0, saved: 0, pctUsed: 0, pctSaved: 0 },
};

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
  semState.stats = {
    host: hLabel,
    budget: Number(data.budget || 0),
    used: Number(s.burnt || 0),
    saved: Number(s.saved || 0),
    pctUsed: Number(s.pct_used || 0),
    pctSaved: (s.burnt + s.saved) > 0 ? Math.round((s.saved / (s.burnt + s.saved)) * 100) : 0,
  };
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

// --- Organic Neural Filament Void Atlas (zero-dep HTML5 Canvas 2D) ---
const SEM_W = 1280, SEM_H = 720;
function semHash(str) {
  let h = 2166136261 >>> 0;
  const s = String(str || "");
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619) >>> 0; }
  return h >>> 0;
}
function semRng(seed) {
  let s = (seed >>> 0) || 1;
  return () => { s = (s + 0x6D2B79F5) >>> 0; let t = Math.imul(s ^ (s >>> 15), 1 | s); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
function semShort(label, max = 20) {
  const s = String(label || "").replace(/\s+/g, " ").trim();
  return s.length <= max ? s : s.slice(0, max - 1) + "…";
}
function semBaseName(label) {
  const s = String(label || "").trim();
  const parts = s.split(/[\\/]/);
  return parts[parts.length - 1] || s;
}
function semPillLabel(n) {
  const raw = humanNodeLabel(n).replace(/\s+Spec$/i, "");
  const shortMap = {
    "Database Info": "DB INFO",
    "Map Connections": "MAP LINKS",
    "Map Items": "MAP ITEMS",
    "Call History": "CALL LOG",
    "Session Decisions": "DECISIONS",
    "Saved Notes": "SAVED NOTES",
    "Local Model Helper": "LOCAL HELPER",
    "Keep / Reset Check": "KEEP / RESET",
    "Session Summary": "BRIEFING",
    "Compact Output": "COMPACT LOG",
    "Search Notes": "SEARCH NOTES",
    "Session Usage": "USAGE METRICS",
    "Read Lines": "READ SLICE",
    "Code Map": "CODE MAP",
    "Export Card": "EXPORT CARD",
    "Delete Note": "DELETE NOTE",
    "Usage Stats": "USAGE STATS",
    "Project Notes DB": "PROJECT DB",
    "Global Notes DB": "GLOBAL DB",
  };
  if (shortMap[raw]) return shortMap[raw];
  if (n && n.node_type === "file") return semShort(semBaseName(raw), 18).toUpperCase();
  if (n && n.node_type === "symbol") return semShort(raw.replace(/^L\d+\s+/, ""), 16).toUpperCase();
  return semShort(raw, 18).toUpperCase();
}
function semBubbleLabel(n, max = 20) {
  const raw = humanNodeLabel(n);
  if (n && n.node_type === "file") return semShort(semBaseName(raw), max);
  return semShort(raw, max);
}
function semFmtCompact(n) {
  const v = Number(n || 0);
  if (v >= 1000000) return `${(v / 1000000).toFixed(1)}M`;
  if (v >= 10000) return `${(v / 1000).toFixed(1)}K`;
  return fmt(v);
}

const SEM_DUST = (() => {
  const rng = semRng(948271);
  return Array.from({ length: 210 }, () => ({
    x: rng() * SEM_W, y: rng() * SEM_H,
    r: 0.45 + rng() * 1.15, a: 0.04 + rng() * 0.16,
  }));
})();

function buildNeuralLayout(d, layer) {
  const allNodes = d.nodes || [];
  const allEdges = d.edges || [];
  if (!allNodes.length) return { bubbles: [], anchors: [], edges: [], nodeById: {}, degree: {}, heroId: "", dust: SEM_DUST, pulseEdges: [] };

  const degree = {};
  allEdges.forEach(e => {
    degree[e.src_id] = (degree[e.src_id] || 0) + 1;
    degree[e.dst_id] = (degree[e.dst_id] || 0) + 1;
  });
  const byT = t => allNodes.filter(n => n.node_type === t);
  const weight = n => Math.max(1, Number(n.est_tokens || 0) * 0.65 + (degree[n.id] || 0) * 140);

  // Select nodes relevant to the active layer while keeping rich neural density
  let anchorCandidates = [], heroCandidate = null, primary = [], secondary = [], micros = [];
  if (layer === "schemas") {
    const schemas = byT("schema").sort((a, b) => (b.est_tokens || 0) - (a.est_tokens || 0));
    heroCandidate = schemas[0] || byT("host")[0] || allNodes[0];
    anchorCandidates = [...byT("host"), ...schemas.slice(1, 7)];
    primary = [...schemas.slice(1, 5), ...byT("tool").slice(0, 7)];
    secondary = [...byT("table").filter(n => n.label === "semantic_nodes" || n.label === "query_log"), ...byT("tool").slice(7, 14), ...schemas.slice(7, 13)];
  } else if (layer === "storage") {
    const dbs = byT("db");
    heroCandidate = dbs[0] || byT("table")[0] || allNodes[0];
    anchorCandidates = [...byT("host"), ...byT("table").slice(0, 6)];
    primary = [...dbs.slice(1), ...byT("table")];
    secondary = [...byT("topic").slice(0, 8), ...byT("kind").slice(0, 6)];
    micros = byT("entry").slice(0, 18);
  } else if (layer === "notes") {
    const entries = byT("entry").sort((a, b) => (degree[b.id] || 0) - (degree[a.id] || 0));
    heroCandidate = byT("table").find(n => n.label === "entries") || entries[0] || allNodes[0];
    anchorCandidates = [...byT("host"), ...byT("topic").slice(0, 6)];
    primary = [...entries.slice(0, 8), ...byT("kind").slice(0, 4)];
    secondary = [...byT("topic"), ...byT("file").slice(0, 12)];
    micros = entries.slice(8, 28);
  } else if (layer === "code") {
    const files = byT("file").sort((a, b) => (b.est_tokens || 0) - (a.est_tokens || 0));
    heroCandidate = files[0] || byT("table").find(n => n.label === "semantic_nodes") || allNodes[0];
    anchorCandidates = [...byT("table").filter(n => n.label === "semantic_nodes"), ...files.slice(1, 7)];
    primary = files.slice(1, 10);
    secondary = byT("symbol").slice(0, 20);
    micros = [...byT("symbol").slice(20, 56), ...byT("entry").slice(0, 8)];
  } else {
    const topFiles = byT("file").sort((a, b) => (b.est_tokens || 0) - (a.est_tokens || 0));
    const topSchemas = byT("schema").sort((a, b) => (b.est_tokens || 0) - (a.est_tokens || 0));
    heroCandidate = byT("db")[0] || topFiles[0] || allNodes[0];
    anchorCandidates = [...byT("host"), ...topSchemas.slice(0, 6)];
    primary = [
      ...byT("table").slice(0, 5),
      ...topFiles.slice(0, 4),
      ...byT("db").slice(1, 2),
      ...byT("entry").slice(0, 3),
    ];
    secondary = [
      ...byT("tool").slice(0, 8),
      ...byT("topic").slice(0, 6),
      ...byT("kind").slice(0, 4),
      ...topSchemas.slice(6, 10),
    ];
    micros = [
      ...topFiles.slice(4, 14),
      ...byT("symbol").slice(0, 24),
      ...byT("entry").slice(3, 12),
    ];
  }

  // Deduplicate keeping hero -> anchor -> primary -> secondary -> micro precedence
  // Also skip duplicate human-readable anchor labels (e.g. repo+global copies of same host)
  const used = new Set();
  const usedAnchorLbl = new Set();
  const take = list => list.filter(n => { if (!n || used.has(n.id)) return false; used.add(n.id); return true; });
  const heroArr = take([heroCandidate]);
  const hero = heroArr[0] || allNodes[0];
  used.add(hero.id);
  const anchorsRaw = anchorCandidates.filter(n => {
    if (!n || used.has(n.id)) return false;
    const al = semPillLabel(n);
    if (usedAnchorLbl.has(al)) return false;
    usedAnchorLbl.add(al); used.add(n.id);
    return true;
  }).slice(0, 7);
  const primRaw = take(primary).slice(0, 10);
  const secRaw = take(secondary).slice(0, 16);
  const micRaw = take(micros).slice(0, 38);

  const bubbles = [];
  const heroR = 138;
  const heroObj = {
    node: hero, id: hero.id, tier: "hero", x: 788, y: 292, r: heroR,
    seed: semHash(hero.id), label: humanNodeLabel(hero), shortLabel: semBubbleLabel(hero, 22),
    pillLabel: semPillLabel(hero), deg: degree[hero.id] || 0,
  };
  bubbles.push(heroObj);

  const maxPW = Math.max(1, ...primRaw.map(weight));
  const maxSW = Math.max(1, ...secRaw.map(weight));
  // Distribute primary voids in an organic ring around the hero
  primRaw.forEach((n, idx) => {
    const rng = semRng(semHash(n.id));
    const normW = Math.sqrt(weight(n) / maxPW);
    const r = Math.round(48 + normW * 48);
    const ang = -2.45 + (idx / Math.max(1, primRaw.length)) * (Math.PI * 2) + (rng() - 0.5) * 0.25;
    const dist = heroR + r + 4 + rng() * 28;
    bubbles.push({
      node: n, id: n.id, tier: "primary",
      x: heroObj.x + Math.cos(ang) * dist,
      y: heroObj.y + Math.sin(ang) * dist * 0.92,
      r, seed: semHash(n.id), label: humanNodeLabel(n), shortLabel: semBubbleLabel(n, 18),
      pillLabel: semPillLabel(n), deg: degree[n.id] || 0,
    });
  });

  // Pack secondary bubbles into outer crevices
  secRaw.forEach((n, idx) => {
    const rng = semRng(semHash(n.id));
    const normW = Math.sqrt(weight(n) / maxSW);
    const r = Math.round(21 + normW * 24);
    const ang = (idx / Math.max(1, secRaw.length)) * Math.PI * 2 + 0.4 + (rng() - 0.5) * 0.35;
    const dist = heroR + 108 + r + rng() * 58;
    bubbles.push({
      node: n, id: n.id, tier: "secondary",
      x: heroObj.x + Math.cos(ang) * dist * 1.12,
      y: heroObj.y + Math.sin(ang) * dist * 0.88,
      r, seed: semHash(n.id), label: humanNodeLabel(n), shortLabel: semBubbleLabel(n, 15),
      pillLabel: semPillLabel(n), deg: degree[n.id] || 0,
    });
  });

  // Deterministic tangent circle-packing relaxation (kissing bright membranes!)
  for (let iter = 0; iter < 72; iter++) {
    for (let i = 1; i < bubbles.length; i++) {
      const a = bubbles[i];
      // Gentle gravity toward hero center
      const gx = heroObj.x - a.x, gy = heroObj.y - a.y;
      const gd = Math.hypot(gx, gy) || 1;
      a.x += (gx / gd) * (a.tier === "primary" ? 1.4 : 0.95);
      a.y += (gy / gd) * (a.tier === "primary" ? 1.15 : 0.78);
    }
    for (let i = 0; i < bubbles.length; i++) {
      for (let j = i + 1; j < bubbles.length; j++) {
        const a = bubbles[i], b = bubbles[j];
        let dx = b.x - a.x, dy = b.y - a.y;
        let dist = Math.hypot(dx, dy);
        if (dist < 0.01) { dx = 1; dy = 0; dist = 1; }
        const minD = a.r + b.r - 1.5; // slight overlap fuses membranes into luminous ridges
        if (dist < minD) {
          const push = (minD - dist) * 0.55;
          const nx = dx / dist, ny = dy / dist;
          if (i === 0) {
            b.x += nx * push * 1.65; b.y += ny * push * 1.65;
          } else {
            a.x -= nx * push * 0.82; a.y -= ny * push * 0.82;
            b.x += nx * push * 0.82; b.y += ny * push * 0.82;
          }
        }
      }
    }
    // Keep packed cluster inside the visual stage frame (right of left anchor column)
    for (let i = 1; i < bubbles.length; i++) {
      const b = bubbles[i];
      const padX = 36, padY = 42;
      if (b.x - b.r < 465) b.x += (465 - (b.x - b.r)) * 0.55;
      if (b.x + b.r > SEM_W - padX) b.x -= (b.x + b.r - (SEM_W - padX)) * 0.55;
      if (b.y - b.r < padY) b.y += (padY - (b.y - b.r)) * 0.65;
      if (b.y + b.r > SEM_H - padY) b.y -= (b.y + b.r - (SEM_H - padY)) * 0.65;
    }
  }

  // Place tiny orbiting micro nodes strictly OUTSIDE every major void interior (never covering labels)
  const parentPool = bubbles.slice(0, Math.min(9, bubbles.length));
  const majorCount = bubbles.length;
  micRaw.forEach((n, idx) => {
    const rng = semRng(semHash(n.id));
    const p = parentPool[idx % parentPool.length];
    const r = 6 + rng() * 8;
    let mx = p.x, my = p.y, placed = false;
    for (let tries = 0; tries < 20; tries++) {
      const ang = rng() * Math.PI * 2;
      const dist = p.r + r + 8 + rng() * 24;
      const cx = Math.max(474, Math.min(SEM_W - 22, p.x + Math.cos(ang) * dist));
      const cy = Math.max(22, Math.min(SEM_H - 22, p.y + Math.sin(ang) * dist));
      let clear = true;
      for (let k = 0; k < majorCount; k++) {
        const mb = bubbles[k];
        if (Math.hypot(cx - mb.x, cy - mb.y) < mb.r + r - 1) { clear = false; break; }
      }
      if (clear) { mx = cx; my = cy; placed = true; break; }
    }
    if (!placed) return;
    bubbles.push({
      node: n, id: n.id, tier: "micro",
      x: mx, y: my, r, seed: semHash(n.id),
      label: humanNodeLabel(n), shortLabel: semBubbleLabel(n, 14),
      pillLabel: semPillLabel(n), deg: degree[n.id] || 0,
    });
  });

  // Left & lower-left cyan pill anchors (echoing reference radial anchor arc)
  const anchorSlots = [
    { x: 256, y: 196 }, { x: 382, y: 168 }, { x: 286, y: 312 },
    { x: 306, y: 432 }, { x: 320, y: 546 }, { x: 422, y: 636 },
    { x: 562, y: 644 },
  ];
  const anchors = anchorsRaw.map((n, idx) => {
    const sl = anchorSlots[idx] || { x: 300 + idx * 50, y: 632 };
    const lbl = semPillLabel(n);
    return {
      node: n, id: n.id, tier: "anchor", x: sl.x, y: sl.y,
      w: Math.max(76, Math.min(132, lbl.length * 6.5 + 18)), h: 18,
      seed: semHash(n.id), label: lbl, fullLabel: humanNodeLabel(n), deg: degree[n.id] || 0,
    };
  });

  const nodeById = {};
  bubbles.forEach(b => { nodeById[b.id] = b; });
  anchors.forEach(a => { nodeById[a.id] = a; });

  // Collect real visible edges (+ faint virtual parent rays for anchors connecting via hero)
  const edges = [];
  const seenEdge = new Set();
  allEdges.forEach(e => {
    const a = nodeById[e.src_id], b = nodeById[e.dst_id];
    if (!a || !b || a === b) return;
    const key = `${a.id}|${b.id}|${e.relation}`;
    if (seenEdge.has(key)) return;
    seenEdge.add(key);
    edges.push({ a, b, relation: e.relation, weight: Number(e.weight || 1), seed: semHash(key) });
  });
  // Ensure every anchor pill emits visible axonal fibers into the cluster even on sparse filtered subsets
  anchors.forEach(a => {
    const hasOut = edges.some(e => e.a.id === a.id || e.b.id === a.id);
    if (!hasOut) {
      edges.push({ a, b: heroObj, relation: "contains", weight: 1, seed: semHash(a.id + "_h"), synthetic: true });
    }
  });

  // Sort pulses onto highest-weight / anchor edges
  const pulseEdges = edges.filter(e => e.a.tier === "anchor" || e.b.tier === "anchor" || e.a.tier === "hero" || e.b.tier === "hero").slice(0, 22);
  return { bubbles, anchors, edges, nodeById, degree, heroId: hero.id, dust: SEM_DUST, pulseEdges };
}

function semRoundedRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function semCross(ctx, x, y, sz, col) {
  ctx.save();
  ctx.strokeStyle = col; ctx.lineWidth = 1.25;
  ctx.beginPath();
  ctx.moveTo(x - sz, y - sz); ctx.lineTo(x + sz, y + sz);
  ctx.moveTo(x + sz, y - sz); ctx.lineTo(x - sz, y + sz);
  ctx.stroke();
  ctx.restore();
}

function semEvalCubic(p0, p1, p2, p3, t) {
  const mt = 1 - t;
  return {
    x: mt*mt*mt*p0.x + 3*mt*mt*t*p1.x + 3*mt*t*t*p2.x + t*t*t*p3.x,
    y: mt*mt*mt*p0.y + 3*mt*mt*t*p1.y + 3*mt*t*t*p2.y + t*t*t*p3.y,
  };
}

function semEdgeCurve(e, heroObj, strandOffset) {
  const x1 = e.a.x, y1 = e.a.y, x2 = e.b.x, y2 = e.b.y;
  const dx = x2 - x1, dy = y2 - y1;
  const dist = Math.hypot(dx, dy) || 1;
  const nx = -dy / dist, ny = dx / dist;
  // Bend around hero center so strands sweep organically around cellular rims instead of stabbing straight across
  let bend = ((e.seed % 100) / 100 - 0.5) * Math.min(130, dist * 0.48);
  if (heroObj && e.a.id !== heroObj.id && e.b.id !== heroObj.id) {
    const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
    const hdx = mx - heroObj.x, hdy = my - heroObj.y;
    const hd = Math.hypot(hdx, hdy);
    if (hd < heroObj.r + 36) {
      const sign = (hdx * nx + hdy * ny) >= 0 ? 1 : -1;
      bend = sign * (heroObj.r + 48 - hd + 34);
    }
  }
  const off = bend + strandOffset;
  const p0 = { x: x1, y: y1 };
  const p3 = { x: x2, y: y2 };
  const p1 = { x: x1 + dx * 0.31 + nx * off, y: y1 + dy * 0.31 + ny * off };
  const p2 = { x: x1 + dx * 0.69 + nx * (off * 0.92), y: y1 + dy * 0.69 + ny * (off * 0.92) };
  return [p0, p1, p2, p3];
}

function semDrawLeftHud(ctx, d) {
  const nc = d.node_counts || {};
  const st = semState.stats || {};
  const nodesLen = (d.nodes || []).length;
  const edgesLen = (d.edges || []).length;
  const rawFileTok = Number(d.file_tokens_total || 0);
  const schemaTok = Number(d.schema_tokens_total || 0);
  const hostLbl = String(st.host || "Antigravity").toUpperCase();

  ctx.save();
  // Header title (mirrors NEURAL NETWORK minimal editorial header)
  ctx.font = '300 13px "Helvetica Neue", ui-sans-serif, system-ui, sans-serif';
  ctx.fillStyle = "rgba(232, 242, 248, 0.88)";
  ctx.fillText("DATA NETWORK", 34, 62);
  ctx.font = '400 8.5px ui-monospace, SFMono-Regular, Menlo, monospace';
  ctx.fillStyle = "rgba(155, 186, 204, 0.68)";
  ctx.fillText(`HOST · ${hostLbl}`, 34, 78);

  // Subtle top-band live numeric tags (mirrors ET - 3940 - 8192 / DS - 2893 - 0004)
  ctx.font = '400 9.5px ui-monospace, SFMono-Regular, Menlo, monospace';
  ctx.fillStyle = "rgba(216, 232, 242, 0.65)";
  ctx.fillText(`ND - ${String(nodesLen).padStart(4, "0")}`, 34, 128);
  ctx.fillText(`ED - ${String(edgesLen).padStart(4, "0")}`, 182, 128);
  ctx.fillText(`SC - ${schemaTok} TOK`, 318, 128);

  // Hairline binary telemetry box (computed deterministically from live node weights)
  ctx.strokeStyle = "rgba(210, 228, 240, 0.38)";
  ctx.lineWidth = 0.85;
  ctx.strokeRect(34, 152, 84, 152);
  const sig = semHash(`${nodesLen}:${edgesLen}:${schemaTok}:${rawFileTok}:${st.saved || 0}`);
  ctx.font = '400 10px ui-monospace, SFMono-Regular, Menlo, monospace';
  ctx.fillStyle = "rgba(230, 242, 248, 0.82)";
  for (let row = 0; row < 6; row++) {
    let bits = "";
    for (let col = 0; col < 5; col++) bits += (((sig + row * 7 + col * 13) >> ((row + col) % 7)) & 1) ? "1" : "0";
    ctx.fillText(bits, 58, 208 + row * 12.5);
  }
  // Tiny cyan tick badge on left wall of binary box
  ctx.fillStyle = "#5ce1e6";
  ctx.fillRect(30, 272, 6, 12);

  // Split live percentage stack (mirrors 29% / — / 76%)
  const topPct = st.saved > 0 ? st.pctSaved : (rawFileTok > 0 ? Math.min(99, Math.max(1, Math.round((schemaTok / rawFileTok) * 100))) : 0);
  const botPct = st.used > 0 ? Math.round(Math.min(100, st.pctUsed)) : (nodesLen > 0 ? Math.round(((nc.symbol || 0) / Math.max(1, nodesLen)) * 100) : 0);
  const topCap = st.saved > 0 ? "SAVED" : "SPEC %";
  const botCap = st.used > 0 ? "USED" : "SYMS %";

  ctx.textAlign = "center";
  ctx.font = '300 20px "Helvetica Neue", ui-monospace, SFMono-Regular, monospace';
  ctx.fillStyle = "rgba(242, 248, 252, 0.92)";
  ctx.fillText(`${topPct}%`, 166, 224);
  ctx.fillText(`${botPct}%`, 166, 266);
  ctx.font = '400 7.5px ui-monospace, SFMono-Regular, Menlo, monospace';
  ctx.fillStyle = "rgba(130, 175, 195, 0.65)";
  ctx.fillText(topCap, 166, 201);
  ctx.fillText(botCap, 166, 282);
  ctx.strokeStyle = "rgba(232, 244, 250, 0.55)";
  ctx.lineWidth = 0.85;
  ctx.beginPath(); ctx.moveTo(134, 238); ctx.lineTo(198, 238); ctx.stroke();
  ctx.textAlign = "left";

  // Delicate cyan X crosshairs (signature micro-accents)
  semCross(ctx, 84, 344, 4.5, "rgba(92, 225, 230, 0.88)");
  semCross(ctx, 194, 488, 4.5, "rgba(92, 225, 230, 0.78)");
  semCross(ctx, 434, 326, 4.2, "rgba(92, 225, 230, 0.68)");

  // Giant hollow outlined watermark lettering (subtle depth behind lower HUD & filaments)
  ctx.font = '200 102px "Helvetica Neue", ui-sans-serif, system-ui, sans-serif';
  ctx.strokeStyle = "rgba(220, 236, 248, 0.095)";
  ctx.lineWidth = 0.95;
  ctx.strokeText("DATA", 36, 482);
  ctx.strokeText("NETWORK", 36, 590);

  // Subtle dark scrim under bottom-left telemetry block for razor-sharp contrast
  ctx.fillStyle = "rgba(2, 5, 8, 0.56)";
  ctx.fillRect(36, 498, 178, 100);

  // Bottom-left real telemetry block
  ctx.font = '400 9px ui-monospace, SFMono-Regular, Menlo, monospace';
  ctx.fillStyle = "rgba(226, 240, 248, 0.86)";
  const lines = [
    `SPECS  - ${String(nc.schema || 0).padStart(3, "0")}  (${fmt(schemaTok)} TOK)`,
    `FILES  - ${String(nc.file || 0).padStart(3, "0")}  (${semFmtCompact(rawFileTok)} RAW)`,
    `SYMS   - ${String(nc.symbol || 0).padStart(3, "0")}  INDEXED`,
    `NOTES  - ${String(nc.entry || 0).padStart(3, "0")}  SAVED`,
    `LINKS  - ${String(edgesLen).padStart(3, "0")}  ACTIVE`,
    `TABLES - ${String(nc.table || 0).padStart(3, "0")}  MAPPED`,
  ];
  lines.forEach((ln, i) => ctx.fillText(ln, 44, 514 + i * 14.2));
  ctx.restore();
}

function semGetTransform(cw, ch) {
  const fit = Math.min(cw / SEM_W, ch / SEM_H);
  const ox = (cw - SEM_W * fit) / 2;
  const oy = (ch - SEM_H * fit) / 2;
  const v = semState.view;
  return { scale: fit * v.k, tx: ox + v.x, ty: oy + v.y, fit };
}

function semScreenToWorld(sx, sy) {
  const cvs = el("semNeuralCanvas");
  if (!cvs) return { x: 0, y: 0 };
  const r = cvs.getBoundingClientRect();
  const tr = semGetTransform(r.width, r.height);
  return { x: (sx - tr.tx) / tr.scale, y: (sy - tr.ty) / tr.scale };
}

function semHitTest(wx, wy) {
  const lay = semState.layout;
  if (!lay) return null;
  // Priority 1: crisp cyan anchor pills
  for (let i = lay.anchors.length - 1; i >= 0; i--) {
    const a = lay.anchors[i];
    if (wx >= a.x - a.w / 2 - 5 && wx <= a.x + a.w / 2 + 5 && wy >= a.y - a.h / 2 - 5 && wy <= a.y + a.h / 2 + 5) return a;
  }
  // Priority 2: smallest bubble first so micro/secondary bubbles remain effortless to click
  const sorted = [...lay.bubbles].sort((a, b) => a.r - b.r);
  for (const b of sorted) {
    if (Math.hypot(wx - b.x, wy - b.y) <= Math.max(10, b.r + 2)) return b;
  }
  return null;
}

function drawNeuralMap(ts = 0) {
  const cvs = el("semNeuralCanvas");
  const d = semState.data;
  if (!cvs || !d) return;
  const rect = cvs.parentElement.getBoundingClientRect();
  const cw = Math.max(320, rect.width);
  const ch = Math.max(320, rect.height);
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  if (cvs.width !== Math.round(cw * dpr) || cvs.height !== Math.round(ch * dpr)) {
    cvs.width = Math.round(cw * dpr);
    cvs.height = Math.round(ch * dpr);
  }
  const ctx = cvs.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cw, ch);

  // Pitch-black obsidian stage fill with subtle cool radial void glow
  const bg = ctx.createRadialGradient(cw * 0.63, ch * 0.46, 30, cw * 0.56, ch * 0.5, Math.max(cw, ch) * 0.72);
  bg.addColorStop(0, "#0b1219");
  bg.addColorStop(0.45, "#04070a");
  bg.addColorStop(1, "#010203");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, cw, ch);

  const lay = semState.layout;
  const emptyCta = el("semEmptyCta");
  if (!lay || (!lay.bubbles.length && !lay.anchors.length)) {
    if (emptyCta) emptyCta.classList.add("open");
    const tr = semGetTransform(cw, ch);
    ctx.save();
    ctx.translate(tr.tx, tr.ty);
    ctx.scale(tr.scale, tr.scale);
    semDrawLeftHud(ctx, d);
    // Faint empty blueprint rings (zero fake data)
    [82, 138, 198].forEach((rr, idx) => {
      ctx.beginPath(); ctx.arc(785, 315, rr, 0, Math.PI * 2);
      ctx.strokeStyle = `rgba(215, 232, 244, ${0.14 - idx * 0.03})`;
      ctx.lineWidth = 0.85; ctx.setLineDash(idx === 2 ? [4, 7] : []); ctx.stroke();
    });
    ctx.setLineDash([]);
    ctx.restore();
    return;
  }
  if (emptyCta) emptyCta.classList.remove("open");

  const tr = semGetTransform(cw, ch);
  ctx.save();
  ctx.translate(tr.tx, tr.ty);
  ctx.scale(tr.scale, tr.scale);

  // 1. Subtle monochrome star-dust grain
  for (const p of lay.dust) {
    ctx.fillStyle = `rgba(225, 238, 248, ${p.a})`;
    ctx.fillRect(p.x, p.y, p.r, p.r);
  }

  // 2. Editorial left column & outlined watermark behind outer filaments
  semDrawLeftHud(ctx, d);

  const focusId = semState.hoverId || semState.selectedId || "";
  const activeNbrs = new Set();
  if (focusId) {
    activeNbrs.add(focusId);
    (d.edges || []).forEach(e => {
      if (e.src_id === focusId) activeNbrs.add(e.dst_id);
      if (e.dst_id === focusId) activeNbrs.add(e.src_id);
    });
    lay.edges.forEach(e => {
      if (e.a.id === focusId) activeNbrs.add(e.b.id);
      if (e.b.id === focusId) activeNbrs.add(e.a.id);
    });
  }
  const heroObj = lay.bubbles[0];

  // 3. Soft obsidian void interiors (gives depth so back filaments fade naturally)
  for (const b of lay.bubbles) {
    if (b.r < 14) continue;
    const dim = focusId && !activeNbrs.has(b.id);
    const rg = ctx.createRadialGradient(b.x, b.y, b.r * 0.1, b.x, b.y, b.r * 1.02);
    rg.addColorStop(0, "rgba(1, 3, 5, 0.92)");
    rg.addColorStop(0.76, "rgba(4, 8, 12, 0.72)");
    rg.addColorStop(1, dim ? "rgba(14, 22, 28, 0.08)" : "rgba(185, 215, 232, 0.11)");
    ctx.fillStyle = rg;
    ctx.beginPath(); ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2); ctx.fill();
  }

  // 4. Delicate internal chord lattices inside major voids (like geometric sphere-webs in reference)
  for (const b of lay.bubbles) {
    if (b.r < 28) continue;
    const isHot = focusId && (b.id === focusId);
    const isDim = focusId && !activeNbrs.has(b.id);
    const rng = semRng(b.seed + 77);
    const chordCount = b.tier === "hero" ? 36 : (b.tier === "primary" ? 18 : 9);
    ctx.save();
    ctx.strokeStyle = isHot
      ? "rgba(110, 231, 240, 0.24)"
      : `rgba(226, 239, 248, ${isDim ? 0.025 : (b.tier === "hero" ? 0.15 : 0.11)})`;
    ctx.lineWidth = isHot ? 0.75 : 0.5;
    for (let i = 0; i < chordCount; i++) {
      const a1 = rng() * Math.PI * 2;
      const a2 = a1 + 1.15 + rng() * 3.1;
      const x1 = b.x + Math.cos(a1) * b.r, y1 = b.y + Math.sin(a1) * b.r;
      const x2 = b.x + Math.cos(a2) * b.r, y2 = b.y + Math.sin(a2) * b.r;
      const pull = 0.22 + rng() * 0.42;
      const cx = b.x + ((x1 + x2) / 2 - b.x) * pull;
      const cy = b.y + ((y1 + y2) / 2 - b.y) * pull;
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.quadraticCurveTo(cx, cy, x2, y2); ctx.stroke();
    }
    ctx.restore();
  }

  // 5. Real axonal edge fiber bundles curving organically around void rims
  let tickIdx = 0;
  const drawEdgePass = (onlyActive) => {
    for (const e of lay.edges) {
      const isAct = Boolean(focusId && (e.a.id === focusId || e.b.id === focusId));
      if (onlyActive !== isAct) continue;
      const isAnchor = e.a.tier === "anchor" || e.b.tier === "anchor";
      const strands = isAct ? 7 : (isAnchor ? 6 : (e.a.tier === "hero" || e.b.tier === "hero" ? 4 : 2));
      const baseAlpha = isAct
        ? 0.68
        : (focusId ? 0.032 : (isAnchor ? 0.36 : 0.16));

      if (isAct) {
        // Soft cyan outer glow along active axonal bundle
        const [p0, p1, p2, p3] = semEdgeCurve(e, heroObj, 0);
        ctx.save();
        ctx.beginPath(); ctx.moveTo(p0.x, p0.y); ctx.bezierCurveTo(p1.x, p1.y, p2.x, p2.y, p3.x, p3.y);
        ctx.strokeStyle = "rgba(92, 225, 230, 0.24)";
        ctx.lineWidth = 4.5;
        ctx.stroke();
        ctx.restore();
      }
      for (let s = 0; s < strands; s++) {
        const spread = strands === 1 ? 0 : ((s / (strands - 1)) - 0.5) * (isAnchor ? 34 : 18);
        const [p0, p1, p2, p3] = semEdgeCurve(e, heroObj, spread);
        ctx.beginPath();
        ctx.moveTo(p0.x, p0.y);
        ctx.bezierCurveTo(p1.x, p1.y, p2.x, p2.y, p3.x, p3.y);
        const jitterA = baseAlpha * (0.55 + ((s * 37 + e.seed) % 45) / 100);
        ctx.strokeStyle = isAct
          ? (s % 2 === 0 ? `rgba(110, 238, 246, ${Math.min(0.94, jitterA * 1.25)})` : `rgba(244, 250, 255, ${Math.min(0.9, jitterA)})`)
          : `rgba(236, 245, 252, ${jitterA})`;
        ctx.lineWidth = isAct ? 0.95 : (isAnchor ? 0.68 : 0.5);
        ctx.stroke();
      }
      // Subtle numbered hop ticks (1, 2, 3...) along select radial anchor strands
      if (!focusId && isAnchor && (e.seed % 3 === 0) && tickIdx < 6) {
        tickIdx++;
        const [p0, p1, p2, p3] = semEdgeCurve(e, heroObj, 0);
        const pt = semEvalCubic(p0, p1, p2, p3, 0.34 + ((e.seed % 22) / 100));
        ctx.fillStyle = "rgba(18, 26, 34, 0.94)";
        ctx.strokeStyle = "rgba(218, 234, 245, 0.5)";
        ctx.lineWidth = 0.7;
        ctx.fillRect(pt.x - 4.5, pt.y - 5, 9, 10);
        ctx.strokeRect(pt.x - 4.5, pt.y - 5, 9, 10);
        ctx.fillStyle = "rgba(232, 244, 252, 0.9)";
        ctx.font = '600 7.2px ui-monospace, SFMono-Regular, Menlo, monospace';
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText(String(tickIdx), pt.x, pt.y + 0.5);
        ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
      }
    }
  };
  drawEdgePass(false);
  if (focusId) drawEdgePass(true);

  // 6. Luminous multi-strand organic cellular ring wraps around every bubble void
  for (const b of lay.bubbles) {
    const isSel = b.id === semState.selectedId;
    const isHov = b.id === semState.hoverId;
    const isNbr = focusId && activeNbrs.has(b.id) && b.id !== focusId;
    const isDim = focusId && !activeNbrs.has(b.id);
    const rng = semRng(b.seed + 19);
    const loops = b.tier === "hero" ? 26 : (b.tier === "primary" ? 15 : (b.tier === "secondary" ? 8 : 3));

    if (b.tier === "micro") {
      ctx.beginPath(); ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2);
      ctx.fillStyle = isSel || isHov ? "rgba(98,230,238,0.85)" : `rgba(18, 26, 34, ${isDim ? 0.3 : 0.85})`;
      ctx.fill();
      ctx.strokeStyle = isSel || isHov ? "#6ee7f0" : `rgba(232, 244, 252, ${isDim ? 0.1 : 0.62})`;
      ctx.lineWidth = isSel || isHov ? 1.4 : 0.7;
      ctx.stroke();
      continue;
    }

    // Soft bright outer halo on active/hero voids
    if (isSel || isHov || b.tier === "hero") {
      ctx.save();
      ctx.beginPath(); ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2);
      ctx.strokeStyle = (isSel || isHov) ? "rgba(98, 230, 238, 0.34)" : "rgba(235, 245, 255, 0.11)";
      ctx.lineWidth = (isSel || isHov) ? 6.5 : 4.2;
      ctx.stroke();
      ctx.restore();
    }

    const segs = b.tier === "hero" ? 56 : 36;
    for (let l = 0; l < loops; l++) {
      const dr = (rng() - 0.5) * (b.tier === "hero" ? 16 : (b.tier === "primary" ? 10 : 5));
      const ox = (rng() - 0.5) * 4.5, oy = (rng() - 0.5) * 4.5;
      const p1 = rng() * Math.PI * 2, p2 = rng() * Math.PI * 2;
      const j1 = (rng() * 0.032 + 0.008) * b.r;
      const j2 = (rng() * 0.02 + 0.005) * b.r;
      ctx.beginPath();
      for (let i = 0; i <= segs; i++) {
        const ang = (i / segs) * Math.PI * 2;
        const rr = b.r + dr + Math.sin(ang * 3 + p1) * j1 + Math.cos(ang * 5 + p2) * j2;
        const px = b.x + ox + Math.cos(ang) * rr;
        const py = b.y + oy + Math.sin(ang) * rr;
        if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }
      ctx.closePath();
      const baseA = isDim ? 0.055 : (l < 3 ? 0.52 : 0.14 + rng() * 0.22);
      if (isSel || isHov) {
        ctx.strokeStyle = l % 2 === 0 ? `rgba(110, 238, 246, ${Math.min(0.95, baseA * 1.4)})` : `rgba(255,255,255,${Math.min(0.9, baseA * 1.25)})`;
        ctx.lineWidth = l < 3 ? 1.15 : 0.65;
      } else if (isNbr) {
        ctx.strokeStyle = `rgba(220, 248, 255, ${Math.min(0.85, baseA * 1.3)})`;
        ctx.lineWidth = l < 3 ? 0.95 : 0.58;
      } else {
        ctx.strokeStyle = `rgba(238, 246, 252, ${baseA})`;
        ctx.lineWidth = l < 2 ? 0.95 : 0.55;
      }
      ctx.stroke();
    }
  }

  // 7. Gentle gliding pulse specks along active/primary axonal filaments
  if (semState.pulse && lay.pulseEdges.length && !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
    const tSec = ts * 0.00028;
    lay.pulseEdges.forEach((e, idx) => {
      if (focusId && e.a.id !== focusId && e.b.id !== focusId) return;
      const u = (tSec + idx * 0.19) % 1;
      const [p0, p1, p2, p3] = semEdgeCurve(e, heroObj, 0);
      const pt = semEvalCubic(p0, p1, p2, p3, u);
      const hot = Boolean(focusId && (e.a.id === focusId || e.b.id === focusId));
      ctx.beginPath(); ctx.arc(pt.x, pt.y, hot ? 2.4 : 1.5, 0, Math.PI * 2);
      ctx.fillStyle = hot ? "rgba(110, 238, 246, 0.95)" : "rgba(240, 248, 255, 0.72)";
      ctx.fill();
    });
  }

  // 8. Interior void numbers, white token-weight chips & cyan pill badges
  for (const b of lay.bubbles) {
    if (b.tier === "micro") continue;
    const isSel = b.id === semState.selectedId;
    const isHov = b.id === semState.hoverId;
    const isDim = focusId && !activeNbrs.has(b.id);
    if (b.r >= 38) {
      ctx.save();
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      const valTxt = b.node.est_tokens > 0
        ? semFmtCompact(b.node.est_tokens)
        : (b.tier === "hero" ? `${(d.nodes || []).length}` : `${b.deg}`);
      ctx.font = b.tier === "hero"
        ? '300 22px ui-monospace, SFMono-Regular, Menlo, monospace'
        : '300 13px ui-monospace, SFMono-Regular, Menlo, monospace';
      ctx.fillStyle = isDim ? "rgba(210, 226, 238, 0.12)" : (isSel || isHov ? "#6ee7f0" : "rgba(238, 246, 252, 0.55)");
      ctx.fillText(valTxt, b.x, b.y - (b.r >= 58 ? 8 : 0));
      if (b.r >= 58) {
        ctx.font = '400 10px ui-monospace, SFMono-Regular, Menlo, monospace';
        ctx.fillStyle = isDim ? "rgba(195, 214, 226, 0.12)" : (isSel || isHov ? "#f8fcff" : "rgba(216, 232, 242, 0.7)");
        ctx.fillText(b.shortLabel || semShort(b.label, b.tier === "hero" ? 22 : 17), b.x, b.y + 11);
        if (b.tier === "hero" && b.node.est_tokens === 0) {
          ctx.font = '400 8px ui-monospace, SFMono-Regular, Menlo, monospace';
          ctx.fillStyle = isDim ? "rgba(160, 195, 215, 0.1)" : "rgba(145, 200, 220, 0.62)";
          ctx.fillText(`${(d.edges || []).length} LINKS · ${semFmtCompact(d.file_tokens_total || 0)} RAW TOK`, b.x, b.y + 26);
        }
      }
      ctx.restore();
    }

    // Crisp cyan rim badge or ivory white numeric callout pill on hero & primary rings
    if ((b.tier === "hero" || b.tier === "primary") && !isDim) {
      const ang = ((b.seed % 628) / 100);
      const px = b.x + Math.cos(ang) * (b.r + 1);
      const py = b.y + Math.sin(ang) * (b.r + 1);
      const isCyan = (b.seed % 2 === 0) || isSel || isHov;
      const chipTxt = isCyan
        ? (b.pillLabel || semShort(b.label, 16).toUpperCase())
        : (b.node.est_tokens > 0 ? `${fmt(b.node.est_tokens)}` : `${b.deg} LNK`);
      ctx.font = '700 8px ui-monospace, SFMono-Regular, Menlo, monospace';
      const tw = ctx.measureText(chipTxt).width + 12;
      const th = 14.5;
      semRoundedRect(ctx, px - tw / 2, py - th / 2, tw, th, 2);
      ctx.fillStyle = isCyan ? (isSel || isHov ? "#93f4fa" : "#5ce1e6") : "#eef5fa";
      ctx.fill();
      ctx.fillStyle = "#041318";
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.fillText(chipTxt, px, py + 0.5);
      ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
    }
  }

  // Left & lower-left cyan pill anchor badges (signature editorial callouts)
  for (const a of lay.anchors) {
    const isSel = a.id === semState.selectedId;
    const isHov = a.id === semState.hoverId;
    const isDim = focusId && !activeNbrs.has(a.id);
    ctx.save();
    ctx.globalAlpha = isDim ? 0.25 : 1;
    // Tiny horizontal leader stem
    ctx.strokeStyle = isSel || isHov ? "#96f5fb" : "rgba(180, 224, 236, 0.45)";
    ctx.lineWidth = 0.85;
    ctx.beginPath(); ctx.moveTo(a.x + a.w / 2, a.y); ctx.lineTo(a.x + a.w / 2 + 12, a.y); ctx.stroke();

    semRoundedRect(ctx, a.x - a.w / 2, a.y - a.h / 2, a.w, a.h, 2.5);
    ctx.fillStyle = isSel || isHov ? "#a1f6fc" : "#5ce1e6";
    ctx.fill();
    if (isSel || isHov) {
      ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1; ctx.stroke();
    }
    ctx.fillStyle = "#031418";
    ctx.font = '700 8.5px ui-monospace, SFMono-Regular, Menlo, monospace';
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(a.label, a.x, a.y + 0.5);
    ctx.restore();
  }

  ctx.restore();
}

function drawSemEdges() { drawNeuralMap(performance.now()); }

function startSemAnim() {
  if (semState.animId) return;
  const tick = (ts) => {
    semState.animId = 0;
    if (!semState.pulse || document.hidden) return;
    if (el("semNeuralCanvas") && semState.data) drawNeuralMap(ts);
    semState.animId = requestAnimationFrame(tick);
  };
  if (semState.pulse && !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
    semState.animId = requestAnimationFrame(tick);
  }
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
  drawNeuralMap(performance.now());
}

function renderSemantics() {
  const d = semState.data;
  if (!d) return;
  const nc = d.node_counts || {};
  const fileCount = nc.file || 0;
  const symCount = nc.symbol || 0;
  el("semSummary").textContent = `${(d.nodes||[]).length} items · ${(d.edges||[]).length} links`;
  el("semStrip").innerHTML = `
    <div class="tok-stat"><div class="tok-stat-k">Tool Spec Cost</div><div class="tok-stat-v" style="color:var(--burnt)">${fmt(d.schema_tokens_total)}</div><div class="tok-stat-s">est. tok/turn across ${nc.schema || 0} tool specs</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Repo Files Mapped</div><div class="tok-stat-v" style="color:var(--avail)">${fmt(fileCount)}</div><div class="tok-stat-s">~${fmt(d.file_tokens_total)} full-file tok if read raw</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Code Symbols</div><div class="tok-stat-v" style="color:var(--saved)">${fmt(symCount)}</div><div class="tok-stat-s">saved inside Map Items</div></div>
    <div class="tok-stat"><div class="tok-stat-k">Data Links</div><div class="tok-stat-v" style="color:var(--kb)">${fmt((d.edges||[]).length)}</div><div class="tok-stat-s">saved inside Map Connections</div></div>`;

  semState.layout = buildNeuralLayout(d, semState.layer);
  drawNeuralMap(performance.now());
  startSemAnim();

  // Schema token burn bar chart
  const schemas = d.top_schemas || [];
  el("semSchemaTotal").textContent = `Total ≈ ${fmt(d.schema_tokens_total)} tok/turn`;
  const sMax = Math.max(1, ...schemas.map(s => Number(s.est_tokens || 0)));
  el("semSchemaBars").innerHTML = schemas.map(sc => `
    <button class="hbar-btn" data-snid="${esc(sc.id)}">
      <div class="hbar-top"><span>${esc(humanTool(sc.label.replace(/ schema$/i,'')))}</span><span class="mono" style="color:#62e6ee;">~${fmt(sc.est_tokens)} tok</span></div>
      <div class="bar-track" style="margin-top:0;height:5px;background:rgba(255,255,255,0.08);"><div style="width:${Math.max(4, (sc.est_tokens/sMax)*100)}%;background:linear-gradient(90deg,#5ce1e6,#e2f4fa);height:100%;border-radius:999px;"></div></div>
    </button>`).join("") || `<div class="kpi-sub">Click Sync Graph to measure tool specs.</div>`;
  el("semSchemaBars").querySelectorAll("[data-snid]").forEach(btn =>
    btn.addEventListener("click", () => inspectSemanticNode(btn.dataset.snid))
  );
}

// Canvas interactions: hover tooltip, click inspect, drag pan, wheel zoom
(function bindSemCanvas() {
  const stage = el("semCanvas");
  const cvs = el("semNeuralCanvas");
  const tt = el("semTooltip");
  if (!stage || !cvs) return;

  cvs.addEventListener("pointerdown", e => {
    semState.dragging = true; semState.dragMoved = false;
    semState.lastPt = { x: e.clientX, y: e.clientY };
    stage.classList.add("dragging");
  });
  window.addEventListener("pointerup", () => {
    semState.dragging = false;
    stage.classList.remove("dragging");
  });
  cvs.addEventListener("pointermove", e => {
    const r = cvs.getBoundingClientRect();
    if (semState.dragging) {
      const dx = e.clientX - semState.lastPt.x, dy = e.clientY - semState.lastPt.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) semState.dragMoved = true;
      semState.view.x += dx; semState.view.y += dy;
      semState.lastPt = { x: e.clientX, y: e.clientY };
      if (tt) tt.classList.remove("open");
      drawNeuralMap(performance.now());
      return;
    }
    const wp = semScreenToWorld(e.clientX - r.left, e.clientY - r.top);
    const hit = semHitTest(wp.x, wp.y);
    const hid = hit ? hit.id : "";
    if (hid !== semState.hoverId) {
      semState.hoverId = hid;
      cvs.style.cursor = hid ? "pointer" : "grab";
      drawNeuralMap(performance.now());
    }
    if (hit && tt) {
      tt.innerHTML = `<div class="sem-tt-title">${esc(hit.fullLabel || hit.label)}</div><div class="sem-tt-meta">${esc(humanType(hit.node.node_type))} · ${esc(humanDb(hit.node.scope))} · ${fmt(hit.deg || 0)} links</div>${hit.node.est_tokens > 0 ? `<div class="sem-tt-tok">~${fmt(hit.node.est_tokens)} est. tokens</div>` : ""}`;
      tt.style.left = `${Math.min(window.innerWidth - 296, e.clientX + 16)}px`;
      tt.style.top = `${Math.min(window.innerHeight - 104, e.clientY + 14)}px`;
      tt.classList.add("open");
    } else if (tt) {
      tt.classList.remove("open");
    }
  });
  cvs.addEventListener("pointerleave", () => {
    semState.hoverId = "";
    if (tt) tt.classList.remove("open");
    drawNeuralMap(performance.now());
  });
  cvs.addEventListener("click", e => {
    if (semState.dragMoved) return;
    const r = cvs.getBoundingClientRect();
    const wp = semScreenToWorld(e.clientX - r.left, e.clientY - r.top);
    const hit = semHitTest(wp.x, wp.y);
    if (hit) inspectSemanticNode(hit.id);
    else { semState.selectedId = ""; drawNeuralMap(performance.now()); }
  });
  cvs.addEventListener("wheel", e => {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.12 : 0.89;
    const oldK = semState.view.k;
    const newK = Math.max(0.55, Math.min(4.2, oldK * factor));
    const r = cvs.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    const fit = Math.min(r.width / SEM_W, r.height / SEM_H);
    const ox = (r.width - SEM_W * fit) / 2, oy = (r.height - SEM_H * fit) / 2;
    const wx = (mx - ox - semState.view.x) / (fit * oldK);
    const wy = (my - oy - semState.view.y) / (fit * oldK);
    semState.view.k = newK;
    semState.view.x = mx - ox - wx * (fit * newK);
    semState.view.y = my - oy - wy * (fit * newK);
    drawNeuralMap(performance.now());
  }, { passive: false });

  el("semZoomInBtn")?.addEventListener("click", () => { semState.view.k = Math.min(4.2, semState.view.k * 1.2); drawNeuralMap(performance.now()); });
  el("semZoomOutBtn")?.addEventListener("click", () => { semState.view.k = Math.max(0.55, semState.view.k / 1.2); drawNeuralMap(performance.now()); });
  el("semResetBtn")?.addEventListener("click", () => { semState.view = { x: 0, y: 0, k: 1 }; semState.selectedId = ""; drawNeuralMap(performance.now()); });
  el("semPulseBtn")?.addEventListener("click", e => {
    semState.pulse = !semState.pulse;
    e.currentTarget.classList.toggle("active", semState.pulse);
    if (semState.pulse) startSemAnim();
    else { if (semState.animId) cancelAnimationFrame(semState.animId); semState.animId = 0; drawNeuralMap(performance.now()); }
  });
  el("semFullBtn")?.addEventListener("click", () => {
    if (!document.fullscreenElement) stage.requestFullscreen?.().catch(() => {});
    else document.exitFullscreen?.().catch(() => {});
  });
  el("semEmptySyncBtn")?.addEventListener("click", () => loadSemantics(true));
  document.addEventListener("fullscreenchange", () => setTimeout(() => drawNeuralMap(performance.now()), 80));
})();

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
  loadSemantics();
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
