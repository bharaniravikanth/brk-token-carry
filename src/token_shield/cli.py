"""CLI entrypoint for token-shield."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import adapters, compactor, local_worker, mcp_server, repo_map, slice_cache, telemetry


def cmd_init(args: argparse.Namespace) -> int:
    hosts = [h.strip().lower() for h in args.hosts.split(",") if h.strip()]
    res = adapters.init_workspace(args.dir, hosts=hosts, overwrite=args.overwrite)
    print(f"token-shield initialized in {res['target']} for hosts: {', '.join(res['hosts'])}")
    print(f"Created ({len(res['created'])}):")
    for p in res["created"]:
        print(f"  + {p}")
    if res["skipped"]:
        print(f"Skipped existing ({len(res['skipped'])}) — pass --overwrite to replace:")
        for p in res["skipped"]:
            print(f"  = {p}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        print("Usage: token-shield run -- <command>", file=sys.stderr)
        return 2
    cmd_arg: str | list[str] = command if len(command) > 1 else command[0]
    res = compactor.run_compact(cmd_arg, cwd=args.cwd, max_errors=args.max_errors, tail_lines=args.tail_lines, host=args.host)
    print(res["output"])
    return int(res["exit_code"])


def cmd_map(args: argparse.Namespace) -> int:
    print(repo_map.build_repo_map(args.root, max_files=args.max_files, host=args.host))
    return 0


def cmd_slice(args: argparse.Namespace) -> int:
    print(slice_cache.read_slice(args.path, args.start, args.end, force=args.force, host=args.host))
    return 0


def cmd_local(args: argparse.Namespace) -> int:
    text = sys.stdin.read() if args.stdin else args.text
    res = local_worker.run_local_worker(
        task=args.task,
        text=text,
        file_path=args.file,
        backend=args.backend,
        host=args.host,
    )
    print(f"[route={res['route']}]\n{res['result']}")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    stats = telemetry.summarize()
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print(telemetry.format_stats_table(stats))
    return 0


def cmd_handoff(args: argparse.Namespace) -> int:
    out_path = Path(args.out).expanduser().resolve()
    template = (
        "# Session Handoff Checkpoint\n"
        "> Start a fresh conversation and load ONLY this file to drop stale history tokens.\n\n"
        "## Goal\n- (1 sentence)\n\n"
        "## Verified Facts & Paths\n- (exact paths, versions, test counts)\n\n"
        "## Completed\n- (done items)\n\n"
        "## Next Step\n1. (next concrete action)\n"
    )
    out_path.write_text(template, encoding="utf-8")
    print(f"Wrote compact handoff template: {out_path}")
    return 0


def main() -> None:
    p = argparse.ArgumentParser(prog="token-shield", description="Cut wasted LLM tokens across Claude Code, Gemini/Antigravity, GitHub Copilot, and AWS Kiro.")
    sub = p.add_subparsers(dest="subcommand", required=True)

    pi = sub.add_parser("init", help="Generate configs for claude, gemini, copilot, kiro")
    pi.add_argument("dir", nargs="?", default=".", help="Target repository directory")
    pi.add_argument("--hosts", default="all", help="Comma-separated: all | claude,gemini,copilot,kiro")
    pi.add_argument("--overwrite", action="store_true")
    pi.set_defaults(func=cmd_init)

    pr = sub.add_parser("run", help="Run command and return compact output (raw log archived)")
    pr.add_argument("--cwd", default=None)
    pr.add_argument("--max-errors", type=int, default=20)
    pr.add_argument("--tail-lines", type=int, default=20)
    pr.add_argument("--host", default="cli")
    pr.add_argument("command", nargs=argparse.REMAINDER)
    pr.set_defaults(func=cmd_run)

    pm = sub.add_parser("map", help="Print compact symbol map of a directory")
    pm.add_argument("root", nargs="?", default=".")
    pm.add_argument("--max-files", type=int, default=80)
    pm.add_argument("--host", default="cli")
    pm.set_defaults(func=cmd_map)

    ps = sub.add_parser("slice", help="Read cached 1-indexed line slice")
    ps.add_argument("path")
    ps.add_argument("start", type=int, nargs="?", default=1)
    ps.add_argument("end", type=int, nargs="?", default=120)
    ps.add_argument("--force", action="store_true")
    ps.add_argument("--host", default="cli")
    ps.set_defaults(func=cmd_slice)

    pl = sub.add_parser("local", help="Offload task to Ollama (qwen2.5:7b) or Gemini")
    pl.add_argument("task")
    pl.add_argument("--text", default=None)
    pl.add_argument("--file", default=None)
    pl.add_argument("--stdin", action="store_true")
    pl.add_argument("--backend", choices=["auto", "ollama", "openai_compat", "gemini"], default="auto")
    pl.add_argument("--host", default="cli")
    pl.set_defaults(func=cmd_local)

    pst = sub.add_parser("stats", help="Show estimated tokens saved")
    pst.add_argument("--json", action="store_true")
    pst.set_defaults(func=cmd_stats)

    ph = sub.add_parser("handoff", help="Create a <= 40-line HANDOFF.md checkpoint")
    ph.add_argument("--out", default="HANDOFF.md")
    ph.set_defaults(func=cmd_handoff)

    pmcp = sub.add_parser("mcp", help="Run stdio MCP server")
    pmcp.set_defaults(func=lambda _a: (mcp_server.main() or 0))

    args = p.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
