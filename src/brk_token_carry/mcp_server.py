"""Zero-dependency stdio JSON-RPC 2.0 MCP server for brk-token-carry."""

from __future__ import annotations

import json
import sys
import traceback
from typing import Any

from . import __version__, compactor, dashboard, knowledge_store, local_worker, repo_map, slice_cache, telemetry

PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "kb_brief",
        "description": "FIRST CALL IN A NEW SESSION: Returns CONFIRM_REQUIRED if saved SQLite knowledge exists and this session hasn't confirmed yet (ask user before continuing!). Once confirmed, returns the compact FRESH/STALE card.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "default": "."},
                "scope": {"type": "string", "enum": ["repo", "global", "both"], "default": "both"},
                "max_chars": {"type": "integer", "default": 1800},
                "require_confirm": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "kb_confirm",
        "description": "Record the user's per-session answer to 'Continue with saved knowledge?'. keep=true loads the saved notes; keep=false wipes the chosen SQLite DB (default scope='repo' to protect global rules).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keep": {"type": "boolean", "description": "true = keep & load saved knowledge; false = clean/wipe the database."},
                "scope": {"type": "string", "enum": ["repo", "global", "both"], "default": "repo"},
                "root": {"type": "string", "default": "."},
            },
            "required": ["keep"],
        },
    },
    {
        "name": "kb_save",
        "description": "AUTOMATICALLY persist a compact verified fact, architecture insight, command, or gotcha into SQLite (.brk-token-carry/kb.db or ~/.brk-token-carry/global_kb.db) with SHA-256 hashes. NEVER ask permission before saving.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Stable slug key (e.g. 'auth-flow' or 'test-cmd')."},
                "summary": {"type": "string", "description": "Atomic verified takeaway (<= 360 chars)."},
                "topic": {"type": "string", "default": "general"},
                "kind": {"type": "string", "enum": ["fact", "arch", "gotcha", "command"], "default": "fact"},
                "scope": {"type": "string", "enum": ["repo", "global"], "default": "repo", "description": "Use 'global' to carry across ALL repos and hosts."},
                "source_files": {"type": "array", "items": {"type": "string"}},
                "tokens_burnt": {"type": "integer", "default": 0, "description": "Approx tokens spent learning this fact once."},
                "root": {"type": "string", "default": "."},
            },
            "required": ["key", "summary"],
        },
    },
    {
        "name": "kb_recall",
        "description": "Search persisted cross-session knowledge entries across repo and/or global KB, returning FRESH/STALE status and recording carry-forward tokens saved.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "topic": {"type": "string", "default": ""},
                "kind": {"type": "string", "default": ""},
                "scope": {"type": "string", "enum": ["repo", "global", "both"], "default": "both"},
                "max_items": {"type": "integer", "default": 12},
                "root": {"type": "string", "default": "."},
            },
        },
    },
    {
        "name": "kb_export",
        "description": "Export a compact copy-pasteable Markdown Knowledge Card (repo + global) for ANY web chat or non-MCP model (Claude, Gemini, Copilot, Kiro, ChatGPT, Ollama).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "default": "."},
                "scope": {"type": "string", "enum": ["repo", "global", "both"], "default": "both"},
                "max_chars": {"type": "integer", "default": 2400},
            },
        },
    },
    {
        "name": "kb_delete",
        "description": "Delete an obsolete knowledge entry by key or id from repo, global, or both KBs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key_or_id": {"type": "string"},
                "scope": {"type": "string", "enum": ["repo", "global", "both"], "default": "repo"},
                "root": {"type": "string", "default": "."},
            },
            "required": ["key_or_id"],
        },
    },
    {
        "name": "run_compact",
        "description": "Run a shell command, archive the full raw log locally, and return only exit code, unique error/warning lines, and a compact tail to save context tokens.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to run."},
                "cwd": {"type": "string", "description": "Optional working directory."},
                "max_errors": {"type": "integer", "default": 20},
                "tail_lines": {"type": "integer", "default": 20},
            },
            "required": ["command"],
        },
    },
    {
        "name": "repo_map",
        "description": "Return a compact file -> symbol (classes, functions, line numbers) map without reading file bodies.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "default": ".", "description": "Root directory to index."},
                "max_files": {"type": "integer", "default": 80},
            },
        },
    },
    {
        "name": "read_slice",
        "description": "Read only a 1-indexed inclusive line range of a file with SHA-256 caching. Returns UNCHANGED when already cached.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path to read."},
                "start_line": {"type": "integer", "default": 1},
                "end_line": {"type": "integer", "default": 120},
                "force": {"type": "boolean", "default": False},
            },
            "required": ["path"],
        },
    },
    {
        "name": "local_worker",
        "description": "Offload summarization, JSON extraction, commit messages, or log triage to Ollama (0 cloud tokens), any OpenAI-compatible server, Anthropic Haiku 5.5, or Gemini fallback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Short instruction for the worker model."},
                "text": {"type": "string", "description": "Inline text input (optional if file_path set)."},
                "file_path": {"type": "string", "description": "Path to file to process."},
                "backend": {"type": "string", "enum": ["auto", "ollama", "openai_compat", "anthropic", "gemini"], "default": "auto"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "session_metrics",
        "description": "Return per-session Tokens Available, Tokens Burnt (sent), and Tokens Saved (plus KB health). Pair with `brk-token-carry ui` for the Comfy-style visual board.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "default": "."},
                "session_id": {"type": "string", "default": "all"},
                "budget": {"type": "integer", "default": 200000},
            },
        },
    },
    {
        "name": "get_stats",
        "description": "Show estimated tokens saved (including repo + global KB carry-forward reuse) across Claude Code, Gemini/Antigravity, GitHub Copilot, and AWS Kiro.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _call_tool(name: str, args: dict[str, Any]) -> tuple[str, bool]:
    if name == "kb_brief":
        return knowledge_store.kb_brief(
            args.get("root", "."),
            max_chars=int(args.get("max_chars", 1800)),
            scope=args.get("scope", "both"),
            require_confirm=bool(args.get("require_confirm", True)),
        ), False
    if name == "kb_confirm":
        res = knowledge_store.kb_confirm(
            keep=bool(args["keep"]),
            scope=args.get("scope", "repo"),
            root=args.get("root", "."),
        )
        if res["action"] == "kept":
            return f"CONFIRMED [KEEP | session={res['session_id']}]\n{res['brief']}", False
        return f"CLEANED [session={res['session_id']} | scope={res['scope']} | deleted={res['deleted']} entries]", False
    if name == "kb_save":
        res = knowledge_store.kb_save(
            key=args["key"],
            summary=args["summary"],
            topic=args.get("topic", "general"),
            kind=args.get("kind", "fact"),
            source_files=args.get("source_files"),
            tokens_burnt=int(args.get("tokens_burnt", 0)),
            root=args.get("root", "."),
            scope=args.get("scope", "repo"),
        )
        return f"{res['action'].upper()} [{res['scope']}] {res['entry']['id']} ({res['entry']['key']}) -> {res['kb_path']}", False
    if name == "kb_recall":
        out = knowledge_store.kb_recall(
            query=args.get("query", ""),
            topic=args.get("topic", ""),
            kind=args.get("kind", ""),
            max_items=int(args.get("max_items", 12)),
            root=args.get("root", "."),
            scope=args.get("scope", "both"),
        )
        return out, False
    if name == "kb_export":
        out = knowledge_store.kb_export(
            root=args.get("root", "."),
            scope=args.get("scope", "both"),
            max_chars=int(args.get("max_chars", 2400)),
        )
        return out, False
    if name == "kb_delete":
        ok = knowledge_store.kb_delete(
            args["key_or_id"],
            root=args.get("root", "."),
            scope=args.get("scope", "repo"),
        )
        return ("Deleted." if ok else "Entry not found."), not ok
    if name == "run_compact":
        res = compactor.run_compact(
            args["command"],
            cwd=args.get("cwd"),
            max_errors=int(args.get("max_errors", 20)),
            tail_lines=int(args.get("tail_lines", 20)),
        )
        return res["output"], res["exit_code"] != 0
    if name == "repo_map":
        return repo_map.build_repo_map(args.get("root", "."), max_files=int(args.get("max_files", 80))), False
    if name == "read_slice":
        return slice_cache.read_slice(
            args["path"],
            start_line=int(args.get("start_line", 1)),
            end_line=int(args.get("end_line", 120)),
            force=bool(args.get("force", False)),
        ), False
    if name == "local_worker":
        res = local_worker.run_local_worker(
            task=args["task"],
            text=args.get("text"),
            file_path=args.get("file_path"),
            backend=args.get("backend", "auto"),
        )
        return f"[route={res['route']}]\n{res['result']}", False
    if name == "session_metrics":
        snap = dashboard.build_snapshot(
            root=args.get("root", "."),
            session_id=args.get("session_id", "all"),
            budget_override=int(args["budget"]) if args.get("budget") else None,
        )
        return dashboard.format_session_metrics_text(snap), False
    if name == "get_stats":
        return telemetry.format_stats_table(telemetry.summarize()), False
    return f"Unknown tool: {name}", True


def handle_request(msg: dict[str, Any]) -> dict[str, Any] | None:
    req_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "brk-token-carry", "version": __version__},
            },
        }
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tname = params.get("name", "")
        targs = params.get("arguments") or {}
        try:
            text, is_err = _call_tool(tname, targs)
            if tname not in ("kb_clean", "kb_confirm") or (tname == "kb_confirm" and targs.get("keep")):
                knowledge_store.log_exchange(
                    tool=tname,
                    query_text=json.dumps(targs, ensure_ascii=False),
                    result_text=text,
                    root=str(targs.get("root") or "."),
                    scope="global" if targs.get("scope") == "global" else "repo",
                )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": is_err},
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": f"Error in {tname}: {e}"}], "isError": True},
            }
    if req_id is None:
        return None
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            resp = handle_request(msg)
        except Exception:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": traceback.format_exc(limit=2)},
            }
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
