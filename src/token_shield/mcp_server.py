"""Zero-dependency stdio JSON-RPC 2.0 MCP server for token-shield."""

from __future__ import annotations

import json
import sys
import traceback
from typing import Any

from . import __version__, compactor, local_worker, repo_map, slice_cache, telemetry

PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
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
        "description": "Offload summarization, JSON extraction, commit messages, or log triage to local Ollama (qwen2.5:7b) first, with optional Gemini API fallback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Short instruction for the worker model."},
                "text": {"type": "string", "description": "Inline text input (optional if file_path set)."},
                "file_path": {"type": "string", "description": "Path to file to process."},
                "backend": {"type": "string", "enum": ["auto", "ollama", "openai_compat", "gemini"], "default": "auto"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "get_stats",
        "description": "Show estimated tokens saved across Claude Code, Gemini/Antigravity, GitHub Copilot, and AWS Kiro.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _call_tool(name: str, args: dict[str, Any]) -> tuple[str, bool]:
    if name == "run_compact":
        res = compactor.run_compact(
            args["command"],
            cwd=args.get("cwd"),
            max_errors=int(args.get("max_errors", 20)),
            tail_lines=int(args.get("tail_lines", 20)),
        )
        return res["output"], res["exit_code"] != 0
    if name == "repo_map":
        out = repo_map.build_repo_map(args.get("root", "."), max_files=int(args.get("max_files", 80)))
        return out, False
    if name == "read_slice":
        out = slice_cache.read_slice(
            args["path"],
            start_line=int(args.get("start_line", 1)),
            end_line=int(args.get("end_line", 120)),
            force=bool(args.get("force", False)),
        )
        return out, False
    if name == "local_worker":
        res = local_worker.run_local_worker(
            task=args["task"],
            text=args.get("text"),
            file_path=args.get("file_path"),
            backend=args.get("backend", "auto"),
        )
        return f"[route={res['route']}]\n{res['result']}", False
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
                "serverInfo": {"name": "token-shield", "version": __version__},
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
