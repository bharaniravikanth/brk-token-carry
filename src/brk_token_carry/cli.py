"""CLI entrypoint for brk-token-carry."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import adapters, compactor, dashboard, knowledge_store, local_worker, mcp_server, repo_map, slice_cache, telemetry


def cmd_init(args: argparse.Namespace) -> int:
    hosts = [h.strip().lower() for h in args.hosts.split(",") if h.strip()]
    res = adapters.init_workspace(args.dir, hosts=hosts, runtime=args.runtime, overwrite=args.overwrite)
    print(f"brk-token-carry initialized in {res['target']} (runtime={res['runtime']}) for hosts: {', '.join(res['hosts'])}")
    print(f"Created ({len(res['created'])}):")
    for p in res["created"]:
        print(f"  + {p}")
    if res["skipped"]:
        print(f"Skipped existing ({len(res['skipped'])}) — pass --overwrite to replace:")
        for p in res["skipped"]:
            print(f"  = {p}")
    return 0


def cmd_install_global(args: argparse.Namespace) -> int:
    hosts = [h.strip().lower() for h in args.hosts.split(",") if h.strip()]
    res = adapters.install_global(
        hosts=hosts,
        runtime=args.runtime,
        home_dir=args.home,
        overwrite=args.overwrite,
        dry_run=args.dry_run,
    )
    prefix = "[DRY RUN] " if res["dry_run"] else ""
    print(f"{prefix}brk-token-carry global install ({res['home']}, runtime={res['runtime']}) for hosts: {', '.join(res['hosts'])}")
    if res["updated"]:
        print(f"Merged / Updated ({len(res['updated'])}):")
        for p in res["updated"]:
            print(f"  ~ {p}")
    if res["created"]:
        print(f"Created ({len(res['created'])}):")
        for p in res["created"]:
            print(f"  + {p}")
    if res["backups"]:
        print(f"Backups ({len(res['backups'])}):")
        for p in res["backups"]:
            print(f"  * {p}")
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
        print("Usage: brk-token-carry run -- <command>", file=sys.stderr)
        return 2
    cmd_arg: str | list[str] = command if len(command) > 1 else command[0]
    res = compactor.run_compact(cmd_arg, cwd=args.cwd, max_errors=args.max_errors, tail_lines=args.tail_lines, host=args.host)
    knowledge_store.log_exchange("run_compact", " ".join(command), res["output"], root=args.cwd or ".", host=args.host)
    print(res["output"])
    return int(res["exit_code"])


def cmd_map(args: argparse.Namespace) -> int:
    out = repo_map.build_repo_map(args.root, max_files=args.max_files, host=args.host)
    knowledge_store.log_exchange("repo_map", str(args.root), out, root=args.root, host=args.host)
    print(out)
    return 0


def cmd_slice(args: argparse.Namespace) -> int:
    out = slice_cache.read_slice(args.path, args.start, args.end, force=args.force, host=args.host)
    knowledge_store.log_exchange("read_slice", f"{args.path}:{args.start}-{args.end}", out, root=".", host=args.host)
    print(out)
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
    out = f"[route={res['route']}]\n{res['result']}"
    knowledge_store.log_exchange(
        "local_worker",
        json.dumps({"task": args.task, "file": args.file, "backend": args.backend}, ensure_ascii=False),
        out,
        root=".",
        host=args.host,
    )
    print(out)
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    stats = telemetry.summarize()
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print(telemetry.format_stats_table(stats))
    return 0


def cmd_ui(args: argparse.Namespace) -> int:
    if args.export:
        out = dashboard.export_html(args.export, root=args.root, session_id=args.session, budget=args.budget)
        print(f"Exported Token Board snapshot -> {out}")
        return 0
    dashboard.serve(root=args.root, host=args.bind, port=args.port, budget=args.budget, open_browser=not args.no_open)
    return 0


def cmd_kb(args: argparse.Namespace) -> int:
    act = args.kb_action
    if act == "brief":
        out = knowledge_store.kb_brief(args.root, max_chars=args.max_chars, scope=args.scope, host=args.host, require_confirm=not args.skip_confirm)
        knowledge_store.log_exchange("kb_brief", json.dumps({"scope": args.scope, "max_chars": args.max_chars}), out, root=args.root, scope="global" if args.scope == "global" else "repo", host=args.host)
        print(out)
        return 0
    if act == "check":
        st = knowledge_store.kb_status(args.root, scope=args.scope, session_id=args.session, host=args.host)
        if st["repo_entries"] + st["global_entries"] == 0:
            print("No saved knowledge in SQLite yet.")
            return 0
        print(f"Found saved SQLite knowledge (session={st['session_id']}): repo={st['repo_entries']} global={st['global_entries']} (fresh={st['fresh']} stale={st['stale']})")
        ans = input("Continue with saved knowledge? [y = keep & use / n = clean repo DB]: ").strip().lower()
        if ans in ("y", "yes"):
            res = knowledge_store.kb_confirm(True, scope="both", root=args.root, session_id=args.session, host=args.host)
            print(res["brief"])
        else:
            wipe_scope = args.clean_scope
            res = knowledge_store.kb_confirm(False, scope=wipe_scope, root=args.root, session_id=args.session, host=args.host)
            print(f"Cleaned {res['deleted']} entry(ies) from scope={res['scope']}.")
        return 0
    if act == "confirm":
        if args.keep == args.clean:
            print("Pass exactly one of --keep or --clean.", file=sys.stderr)
            return 2
        res = knowledge_store.kb_confirm(bool(args.keep), scope=args.scope, root=args.root, session_id=args.session, host=args.host)
        if res["action"] == "kept":
            print(res["brief"])
        else:
            print(f"Cleaned {res['deleted']} entry(ies) from scope={res['scope']} (session={res['session_id']}).")
        return 0
    if act == "clean":
        res = knowledge_store.kb_clean(scope=args.scope, root=args.root, host=args.host)
        print(f"Cleaned {res['deleted']} entry(ies) from scopes: {', '.join(res['scopes'])}.")
        return 0
    if act == "save":
        files = [f.strip() for f in (args.files or "").split(",") if f.strip()]
        res = knowledge_store.kb_save(
            key=args.key,
            summary=args.summary,
            topic=args.topic,
            kind=args.kind,
            source_files=files,
            tokens_burnt=args.tokens_burnt,
            root=args.root,
            scope=args.scope,
            host=args.host,
        )
        out = f"{res['action'].upper()} [{res['scope']}] {res['entry']['id']} ({res['entry']['key']}) -> {res['kb_path']}"
        knowledge_store.log_exchange(
            "kb_save",
            json.dumps({"key": args.key, "summary": args.summary, "scope": args.scope, "kind": args.kind}, ensure_ascii=False),
            out,
            root=args.root,
            scope=args.scope,
            host=args.host,
        )
        print(out)
        return 0
    if act == "recall":
        out = knowledge_store.kb_recall(
            query=args.query,
            topic=args.topic,
            kind=args.kind,
            max_items=args.max_items,
            root=args.root,
            scope=args.scope,
            host=args.host,
        )
        knowledge_store.log_exchange("kb_recall", json.dumps({"query": args.query, "topic": args.topic, "kind": args.kind, "scope": args.scope}, ensure_ascii=False), out, root=args.root, scope="global" if args.scope == "global" else "repo", host=args.host)
        print(out)
        return 0
    if act == "export":
        out = knowledge_store.kb_export(root=args.root, scope=args.scope, max_chars=args.max_chars, host=args.host)
        knowledge_store.log_exchange("kb_export", json.dumps({"scope": args.scope, "max_chars": args.max_chars}), out, root=args.root, scope="global" if args.scope == "global" else "repo", host=args.host)
        print(out)
        return 0
    if act == "log":
        rows = knowledge_store.get_query_log(root=args.root, scope=args.scope, limit=args.limit)
        if not rows:
            print(f"No auto-persisted query_log rows yet (scope={args.scope}).")
            return 0
        for r in rows:
            q_one = (r["query_text"] or "").replace("\n", " ")[:120]
            print(f"[{r['id']}] {r['ts']} {r['host']}/{r['tool']} ({r['raw_est_tokens']}->{r['sent_est_tokens']} tok) q={q_one}")
        return 0
    if act == "graph":
        if args.sync:
            s = knowledge_store.sync_semantics(root=args.root, scope=args.scope, host=args.host)
            print(f"Synced semantic graph: {s['nodes']} nodes, {s['edges']} edges, {s['files_mapped']} files, ~{s['schema_tokens_total']} schema tok.")
        g = knowledge_store.get_semantic_graph(root=args.root, scope=args.scope)
        print(f"Semantic Graph ({g['project']}): {len(g['nodes'])} nodes, {len(g['edges'])} edges, MCP schemas ≈ {g['schema_tokens_total']} tok/turn")
        for nt, cnt in sorted(g["node_counts"].items()):
            print(f"  - {nt:10s}: {cnt}")
        if g["top_schemas"]:
            print("Top MCP tool schemas by token cost:")
            for sc_n in g["top_schemas"][:6]:
                print(f"  - {sc_n['label']:24s} ~{sc_n['est_tokens']} tok")
        return 0
    if act == "bootstrap":
        res = knowledge_store.kb_bootstrap(
            args.root,
            use_worker=not args.no_worker,
            backend=args.backend,
            scope=args.scope,
            host=args.host,
        )
        print(f"Bootstrapped [{res['scope']}] {res['entries']} KB entry(ies) -> {res['kb_path']} (worker={res['worker_route']})")
        return 0
    if act == "delete":
        ok = knowledge_store.kb_delete(args.key_or_id, root=args.root, scope=args.scope)
        print("Deleted." if ok else "Entry not found.")
        return 0 if ok else 1
    return 2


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
    p = argparse.ArgumentParser(prog="brk-token-carry", description="Cut wasted LLM tokens & carry forward a persistent KB across Claude Code, Gemini/Antigravity, GitHub Copilot, and AWS Kiro.")
    sub = p.add_subparsers(dest="subcommand", required=True)

    pi = sub.add_parser("init", help="Generate per-repo configs for claude, gemini, copilot, kiro")
    pi.add_argument("dir", nargs="?", default=".", help="Target repository directory")
    pi.add_argument("--hosts", default="all", help="Comma-separated: all | claude,gemini,copilot,kiro")
    pi.add_argument("--runtime", choices=list(adapters.ALL_RUNTIMES), default="python", help="MCP server runtime: python | java | go | rust | node | ruby")
    pi.add_argument("--overwrite", action="store_true")
    pi.set_defaults(func=cmd_init)

    pg = sub.add_parser("install-global", help="Non-destructively wire brk-token-carry globally across all 4 hosts")
    pg.add_argument("--hosts", default="all", help="Comma-separated: all | claude,gemini,copilot,kiro")
    pg.add_argument("--runtime", choices=list(adapters.ALL_RUNTIMES), default="python", help="MCP server runtime: python | java | go | rust | node | ruby")
    pg.add_argument("--home", default=None, help="Override home directory (useful for testing)")
    pg.add_argument("--overwrite", action="store_true")
    pg.add_argument("--dry-run", action="store_true", help="Preview changes without writing files")
    pg.set_defaults(func=cmd_install_global)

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

    pl = sub.add_parser("local", help="Offload task to Ollama, OpenAI-compat, Anthropic Haiku 5.5, or Gemini")
    pl.add_argument("task")
    pl.add_argument("--text", default=None)
    pl.add_argument("--file", default=None)
    pl.add_argument("--stdin", action="store_true")
    pl.add_argument("--backend", choices=list(local_worker.VALID_BACKENDS), default="auto")
    pl.add_argument("--host", default="cli")
    pl.set_defaults(func=cmd_local)

    pst = sub.add_parser("stats", help="Show estimated tokens saved")
    pst.add_argument("--json", action="store_true")
    pst.set_defaults(func=cmd_stats)

    pui = sub.add_parser("ui", help="Launch or export the local session Token Board")
    pui.add_argument("--root", default=".", help="Project root for KB status")
    pui.add_argument("--bind", default="127.0.0.1")
    pui.add_argument("--port", type=int, default=8765)
    pui.add_argument("--budget", type=int, default=None, help="Session token budget (default 200000)")
    pui.add_argument("--session", default="all", help="Session ID when exporting")
    pui.add_argument("--export", default=None, help="Write standalone offline HTML snapshot instead of serving")
    pui.add_argument("--no-open", action="store_true", help="Do not auto-open browser")
    pui.set_defaults(func=cmd_ui)

    pkb = sub.add_parser("kb", help="Persistent cross-session Knowledge Base (repo + global)")
    ksub = pkb.add_subparsers(dest="kb_action", required=True)

    kb_b = ksub.add_parser("brief", help="Print compact session-start knowledge card")
    kb_b.add_argument("--root", default=".")
    kb_b.add_argument("--scope", choices=["repo", "global", "both"], default="both")
    kb_b.add_argument("--max-chars", type=int, default=1800)
    kb_b.add_argument("--skip-confirm", action="store_true")
    kb_b.add_argument("--host", default="cli")
    kb_b.set_defaults(func=cmd_kb)

    kb_chk = ksub.add_parser("check", help="Interactive per-session confirm prompt (keep or clean SQLite DB)")
    kb_chk.add_argument("--root", default=".")
    kb_chk.add_argument("--scope", choices=["repo", "global", "both"], default="both")
    kb_chk.add_argument("--clean-scope", choices=["repo", "global", "both"], default="repo")
    kb_chk.add_argument("--session", default=None)
    kb_chk.add_argument("--host", default="cli")
    kb_chk.set_defaults(func=cmd_kb)

    kb_cf = ksub.add_parser("confirm", help="Non-interactive per-session keep/clean confirmation")
    kb_cf.add_argument("--keep", action="store_true")
    kb_cf.add_argument("--clean", action="store_true")
    kb_cf.add_argument("--scope", choices=["repo", "global", "both"], default="repo")
    kb_cf.add_argument("--root", default=".")
    kb_cf.add_argument("--session", default=None)
    kb_cf.add_argument("--host", default="cli")
    kb_cf.set_defaults(func=cmd_kb)

    kb_cl = ksub.add_parser("clean", help="Wipe saved SQLite knowledge and VACUUM")
    kb_cl.add_argument("--scope", choices=["repo", "global", "both"], default="repo")
    kb_cl.add_argument("--root", default=".")
    kb_cl.add_argument("--host", default="cli")
    kb_cl.set_defaults(func=cmd_kb)

    kb_s = ksub.add_parser("save", help="Save/update a verified reusable fact")
    kb_s.add_argument("key")
    kb_s.add_argument("summary")
    kb_s.add_argument("--topic", default="general")
    kb_s.add_argument("--kind", choices=["fact", "arch", "gotcha", "command"], default="fact")
    kb_s.add_argument("--scope", choices=["repo", "global"], default="repo")
    kb_s.add_argument("--files", default="", help="Comma-separated source file paths for SHA-256 staleness tracking")
    kb_s.add_argument("--tokens-burnt", type=int, default=0)
    kb_s.add_argument("--root", default=".")
    kb_s.add_argument("--host", default="cli")
    kb_s.set_defaults(func=cmd_kb)

    kb_r = ksub.add_parser("recall", help="Search persisted knowledge entries")
    kb_r.add_argument("query", nargs="?", default="")
    kb_r.add_argument("--topic", default="")
    kb_r.add_argument("--kind", default="")
    kb_r.add_argument("--scope", choices=["repo", "global", "both"], default="both")
    kb_r.add_argument("--max-items", type=int, default=12)
    kb_r.add_argument("--root", default=".")
    kb_r.add_argument("--host", default="cli")
    kb_r.set_defaults(func=cmd_kb)

    kb_e = ksub.add_parser("export", help="Export Markdown Knowledge Card for ANY chat / non-MCP model")
    kb_e.add_argument("--root", default=".")
    kb_e.add_argument("--scope", choices=["repo", "global", "both"], default="both")
    kb_e.add_argument("--max-chars", type=int, default=2400)
    kb_e.add_argument("--host", default="cli")
    kb_e.set_defaults(func=cmd_kb)

    kb_boot = ksub.add_parser("bootstrap", help="Seed KB once from repo_map + optional local_worker")
    kb_boot.add_argument("--root", default=".")
    kb_boot.add_argument("--scope", choices=["repo", "global"], default="repo")
    kb_boot.add_argument("--no-worker", action="store_true")
    kb_boot.add_argument("--backend", choices=list(local_worker.VALID_BACKENDS), default="auto")
    kb_boot.add_argument("--host", default="cli")
    kb_boot.set_defaults(func=cmd_kb)

    kb_d = ksub.add_parser("delete", help="Delete an obsolete KB entry by key or id")
    kb_d.add_argument("key_or_id")
    kb_d.add_argument("--scope", choices=["repo", "global", "both"], default="repo")
    kb_d.add_argument("--root", default=".")
    kb_d.add_argument("--host", default="cli")
    kb_d.set_defaults(func=cmd_kb)

    kb_l = ksub.add_parser("log", help="Inspect auto-persisted query_log rows in SQLite")
    kb_l.add_argument("--scope", choices=["repo", "global"], default="repo")
    kb_l.add_argument("--limit", type=int, default=25)
    kb_l.add_argument("--root", default=".")
    kb_l.add_argument("--host", default="cli")
    kb_l.set_defaults(func=cmd_kb)

    kb_g = ksub.add_parser("graph", help="Sync or inspect the SQLite semantic & schema data-mapping graph")
    kb_g.add_argument("--scope", choices=["repo", "global", "both"], default="both")
    kb_g.add_argument("--sync", action="store_true", help="Re-index MCP tool schemas, KB links, and repo symbols")
    kb_g.add_argument("--root", default=".")
    kb_g.add_argument("--host", default="cli")
    kb_g.set_defaults(func=cmd_kb)

    ph = sub.add_parser("handoff", help="Create a <= 40-line HANDOFF.md checkpoint")
    ph.add_argument("--out", default="HANDOFF.md")
    ph.set_defaults(func=cmd_handoff)

    pmcp = sub.add_parser("mcp", help="Run stdio MCP server")
    pmcp.set_defaults(func=lambda _a: (mcp_server.main() or 0))

    args = p.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
