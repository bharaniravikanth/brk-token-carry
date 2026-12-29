"""Persistent cross-session, cross-host, cross-repo Knowledge Base.

Supports TWO scopes so verified understanding carries forward everywhere:
- `repo`   : `<project>/.brk-token-carry/kb.json` (project architecture, commands, gotchas)
- `global` : `~/.brk-token-carry/global_kb.json` (shared across ALL repos, chats & hosts)
- `both`   : merges repo + global entries seamlessly on read (`kb_brief`, `kb_recall`, `kb_export`)

Works across Claude Code, Gemini CLI / Antigravity, GitHub Copilot, AWS Kiro, and
non-MCP / web chat models (via `kb_export` Markdown card).
Each entry tracks SHA-256 hashes of its source files so modified files flag only stale facts.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from . import local_worker, repo_map, telemetry

KB_REL_PATH = Path(".brk-token-carry") / "kb.json"
VALID_KINDS = ("fact", "arch", "gotcha", "command")
VALID_SCOPES = ("repo", "global", "both")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _global_kb_path() -> Path:
    return telemetry.STATE_DIR / "global_kb.json"


def _kb_path(root: str | Path = ".", scope: str = "repo") -> Path:
    if scope == "global":
        return _global_kb_path()
    base = Path(root).expanduser().resolve()
    return base / KB_REL_PATH


def _empty_kb(label: str, scope: str = "repo") -> dict:
    return {
        "schema_version": 2,
        "scope": scope,
        "project": label,
        "updated_at": _now_iso(),
        "total_origin_tokens_invested": 0,
        "total_carry_forward_tokens_saved": 0,
        "entries": [],
    }


def _file_hash(base: Path, rel_or_abs: str) -> str | None:
    p = Path(rel_or_abs).expanduser()
    if not p.is_absolute():
        p = base / p
    try:
        if not p.is_file():
            return None
        return hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    except OSError:
        return None


def _relativize(base: Path, path_str: str, scope: str = "repo") -> str:
    p = Path(path_str).expanduser()
    if scope == "global":
        return str(p.resolve()) if p.exists() else str(p)
    try:
        return str(p.resolve().relative_to(base))
    except ValueError:
        return str(p)


def load_kb(root: str | Path = ".", scope: str = "repo") -> dict:
    if scope not in ("repo", "global"):
        scope = "repo"
    label = "GLOBAL" if scope == "global" else Path(root).expanduser().resolve().name
    kp = _kb_path(root, scope=scope)
    if not kp.exists():
        return _empty_kb(label, scope=scope)
    try:
        data = json.loads(kp.read_text(encoding="utf-8"))
        if "entries" not in data:
            return _empty_kb(label, scope=scope)
        data.setdefault("scope", scope)
        data.setdefault("project", label)
        return data
    except (OSError, json.JSONDecodeError):
        return _empty_kb(label, scope=scope)


def save_kb(data: dict, root: str | Path = ".", scope: str = "repo") -> Path:
    if scope not in ("repo", "global"):
        scope = "repo"
    kp = _kb_path(root, scope=scope)
    kp.parent.mkdir(parents=True, exist_ok=True)
    data["scope"] = scope
    data["updated_at"] = _now_iso()
    kp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return kp


def _entry_status(base: Path, entry: dict) -> tuple[str, list[str]]:
    fhashes = entry.get("file_hashes") or {}
    if not fhashes:
        return "FRESH", []
    stale_files: list[str] = []
    for fpath, old_h in fhashes.items():
        cur_h = _file_hash(base, fpath)
        if cur_h != old_h:
            stale_files.append(Path(fpath).name if Path(fpath).is_absolute() else fpath)
    return ("STALE", stale_files) if stale_files else ("FRESH", [])


def kb_save(
    key: str,
    summary: str,
    topic: str = "general",
    kind: str = "fact",
    source_files: list[str] | None = None,
    tokens_burnt: int = 0,
    root: str | Path = ".",
    scope: str = "repo",
    host: str | None = None,
) -> dict:
    """Create or update a compact verified knowledge entry in `repo` or `global` KB."""
    target_scope = "global" if scope == "global" else "repo"
    base = Path(root).expanduser().resolve()
    norm_kind = kind if kind in VALID_KINDS else "fact"
    clean_summary = " ".join(summary.strip().split())[:360]
    clean_key = re.sub(r"[^a-zA-Z0-9._:-]+", "-", key.strip()).strip("-").lower() or "note"

    fhashes: dict[str, str] = {}
    rels: list[str] = []
    for sf in source_files or []:
        rel = _relativize(base, sf, scope=target_scope)
        rels.append(rel)
        h = _file_hash(base, rel)
        if h is not None:
            fhashes[rel] = h

    data = load_kb(base, scope=target_scope)
    existing = next((e for e in data["entries"] if e.get("key") == clean_key), None)
    origin_tok = max(0, int(tokens_burnt))
    used_host = host or os.environ.get("BRK_TOKEN_CARRY_HOST", "cli")

    if existing:
        existing["topic"] = topic.strip() or existing.get("topic", "general")
        existing["kind"] = norm_kind
        existing["summary"] = clean_summary
        existing["source_files"] = rels
        existing["file_hashes"] = fhashes
        existing["updated_at"] = _now_iso()
        existing["updated_by_host"] = used_host
        existing["scope"] = target_scope
        if origin_tok > 0:
            delta = max(0, origin_tok - int(existing.get("tokens_burnt_origin", 0)))
            existing["tokens_burnt_origin"] = max(int(existing.get("tokens_burnt_origin", 0)), origin_tok)
            data["total_origin_tokens_invested"] = int(data.get("total_origin_tokens_invested", 0)) + delta
        entry = existing
        action = "updated"
    else:
        entry = {
            "id": f"{'gkb' if target_scope == 'global' else 'kb'}_{len(data['entries']) + 1:03d}",
            "key": clean_key,
            "scope": target_scope,
            "topic": topic.strip() or "general",
            "kind": norm_kind,
            "summary": clean_summary,
            "source_files": rels,
            "file_hashes": fhashes,
            "created_by_host": used_host,
            "updated_at": _now_iso(),
            "hits": 0,
            "tokens_burnt_origin": origin_tok,
            "tokens_saved_total": 0,
        }
        data["entries"].append(entry)
        data["total_origin_tokens_invested"] = int(data.get("total_origin_tokens_invested", 0)) + origin_tok
        action = "saved"

    kp = save_kb(data, base, scope=target_scope)
    return {"action": action, "scope": target_scope, "entry": entry, "kb_path": str(kp)}


def kb_delete(key_or_id: str, root: str | Path = ".", scope: str = "repo") -> bool:
    scopes = ("repo", "global") if scope == "both" else (("global",) if scope == "global" else ("repo",))
    removed = False
    base = Path(root).expanduser().resolve()
    for sc in scopes:
        data = load_kb(base, scope=sc)
        before = len(data["entries"])
        data["entries"] = [e for e in data["entries"] if e.get("key") != key_or_id and e.get("id") != key_or_id]
        if len(data["entries"]) < before:
            save_kb(data, base, scope=sc)
            removed = True
    return removed


def _load_scoped(base: Path, scope: str) -> tuple[list[tuple[str, dict]], dict[str, dict]]:
    norm = scope if scope in VALID_SCOPES else "both"
    stores: dict[str, dict] = {}
    items: list[tuple[str, dict]] = []
    order_scopes = ("repo", "global") if norm == "both" else (norm,)
    for sc in order_scopes:
        data = load_kb(base, scope=sc)
        stores[sc] = data
        for e in data.get("entries", []):
            items.append((sc, e))
    return items, stores


def _format_entries(base: Path, scoped_entries: list[tuple[str, dict]], include_stale_note: bool = True) -> tuple[str, int, int]:
    lines: list[str] = []
    origin_sum = 0
    for sc, e in scoped_entries:
        status, stale_files = _entry_status(base, e)
        scope_tag = "[GLOBAL]" if sc == "global" else "[REPO]"
        tag = f"[{status}]"
        if status == "STALE" and include_stale_note:
            tag = f"[STALE: {', '.join(stale_files[:2])}]"
        lines.append(f"- {scope_tag} {tag} ({e.get('kind', 'fact')}/{e.get('topic', 'general')}) {e['key']}: {e['summary']}")
        origin_sum += int(e.get("tokens_burnt_origin", 0))
    text = "\n".join(lines)
    return text, origin_sum, len(text)


def kb_recall(
    query: str = "",
    topic: str = "",
    kind: str = "",
    max_items: int = 12,
    root: str | Path = ".",
    scope: str = "both",
    host: str | None = None,
) -> str:
    """Search and carry forward matching verified knowledge entries across repo and/or global KB."""
    base = Path(root).expanduser().resolve()
    items, stores = _load_scoped(base, scope)
    if not items:
        return (
            f"Knowledge base empty (repo={_kb_path(base, 'repo')}, global={_global_kb_path()}). "
            "Save facts with kb_save or run kb_bootstrap."
        )

    q_terms = [t for t in re.split(r"\W+", query.lower()) if t]
    scored: list[tuple[int, str, dict]] = []
    for sc, e in items:
        if topic and e.get("topic", "").lower() != topic.lower():
            continue
        if kind and e.get("kind", "").lower() != kind.lower():
            continue
        hay = f"{e.get('key', '')} {e.get('topic', '')} {e.get('summary', '')} {' '.join(e.get('source_files', []))}".lower()
        if q_terms:
            score = sum(2 if t in e.get("key", "").lower() else (1 if t in hay else 0) for t in q_terms)
            if score == 0:
                continue
        else:
            score = 1
        scored.append((score, sc, e))

    scored.sort(key=lambda triple: (triple[0], int(triple[2].get("hits", 0))), reverse=True)
    picked = [(sc, e) for _, sc, e in scored[:max_items]]
    if not picked:
        return f"No KB entries matched query='{query}' topic='{topic}' kind='{kind}' (scope={scope})."

    body, origin_sum, sent_chars = _format_entries(base, picked)
    sent_tok = telemetry.estimate_tokens(body)
    saved_tok = max(0, origin_sum - sent_tok)

    dirty_scopes: set[str] = set()
    for sc, e in picked:
        e["hits"] = int(e.get("hits", 0)) + 1
        if origin_sum > 0:
            share = max(0, int(e.get("tokens_burnt_origin", 0)) - (sent_tok // max(1, len(picked))))
            e["tokens_saved_total"] = int(e.get("tokens_saved_total", 0)) + share
        dirty_scopes.add(sc)
    for sc in dirty_scopes:
        sc_origin = sum(int(e.get("tokens_burnt_origin", 0)) for s, e in picked if s == sc)
        if origin_sum > 0:
            stores[sc]["total_carry_forward_tokens_saved"] = int(
                stores[sc].get("total_carry_forward_tokens_saved", 0)
            ) + round(saved_tok * (sc_origin / origin_sum))
        save_kb(stores[sc], base, scope=sc)

    raw_chars = max(sent_chars, origin_sum * 4)
    header = (
        f"[KB RECALL ({scope}): {len(picked)}/{len(items)} entries | "
        f"origin_invested≈{origin_sum:,} tok | carry_saved≈{saved_tok:,} tok]"
    )
    out = f"{header}\n{body}"
    telemetry.record(tool="kb_recall", raw_chars=raw_chars, sent_chars=len(out), host=host, route=f"kb-{scope}", note=query[:60])
    return out


def kb_brief(
    root: str | Path = ".",
    max_chars: int = 1800,
    scope: str = "both",
    host: str | None = None,
) -> str:
    """Return a compact session-start card carrying forward repo + global architecture, commands & gotchas."""
    base = Path(root).expanduser().resolve()
    items, stores = _load_scoped(base, scope)
    if not items:
        return (
            f"No KB yet for {base.name} (scope={scope}). "
            "Run `brk-token-carry kb bootstrap` or call `kb_save` once to persist understanding across ALL hosts."
        )

    order = {"arch": 0, "command": 1, "gotcha": 2, "fact": 3}
    ranked = sorted(items, key=lambda pair: (0 if pair[0] == "repo" else 1, order.get(pair[1].get("kind", "fact"), 9), -int(pair[1].get("hits", 0))))
    chosen: list[tuple[str, dict]] = []
    running = 0
    origin_sum = 0
    fresh_cnt = stale_cnt = 0

    for sc, e in ranked:
        line_len = len(e["key"]) + len(e["summary"]) + 46
        if chosen and running + line_len > max_chars:
            break
        status, _ = _entry_status(base, e)
        if status == "STALE":
            stale_cnt += 1
        else:
            fresh_cnt += 1
        chosen.append((sc, e))
        running += line_len
        origin_sum += int(e.get("tokens_burnt_origin", 0))

    body, _, _ = _format_entries(base, chosen)
    sent_tok = telemetry.estimate_tokens(body)
    saved_tok = max(0, origin_sum - sent_tok)

    dirty_scopes: set[str] = set()
    for sc, e in chosen:
        e["hits"] = int(e.get("hits", 0)) + 1
        dirty_scopes.add(sc)
    for sc in dirty_scopes:
        sc_origin = sum(int(e.get("tokens_burnt_origin", 0)) for s, e in chosen if s == sc)
        if origin_sum > 0:
            stores[sc]["total_carry_forward_tokens_saved"] = int(
                stores[sc].get("total_carry_forward_tokens_saved", 0)
            ) + round(saved_tok * (sc_origin / origin_sum))
        save_kb(stores[sc], base, scope=sc)

    total_saved_all = sum(int(d.get("total_carry_forward_tokens_saved", 0)) for d in stores.values())
    header = (
        f"[KB BRIEF ({scope}): {base.name} | {len(chosen)}/{len(items)} entries | "
        f"fresh={fresh_cnt} stale={stale_cnt} | total_saved_all_sessions≈{total_saved_all:,} tok]"
    )
    out = f"{header}\n{body}"
    telemetry.record(
        tool="kb_brief",
        raw_chars=max(len(out), origin_sum * 4),
        sent_chars=len(out),
        host=host,
        route=f"kb-{scope}",
        note=base.name,
    )
    return out


def kb_export(
    root: str | Path = ".",
    scope: str = "both",
    max_chars: int = 2400,
    host: str | None = None,
) -> str:
    """Export a compact copy-pasteable Markdown Knowledge Card for ANY chat or non-MCP model."""
    base = Path(root).expanduser().resolve()
    items, _ = _load_scoped(base, scope)
    if not items:
        return f"No KB entries found for {base.name} (scope={scope})."
    order = {"arch": 0, "command": 1, "gotcha": 2, "fact": 3}
    ranked = sorted(items, key=lambda pair: (0 if pair[0] == "repo" else 1, order.get(pair[1].get("kind", "fact"), 9), -int(pair[1].get("hits", 0))))
    picked: list[tuple[str, dict]] = []
    used = 0
    for sc, e in ranked:
        est = len(e["key"]) + len(e["summary"]) + 48
        if picked and used + est > max_chars:
            break
        picked.append((sc, e))
        used += est
    body, origin_sum, _ = _format_entries(base, picked)
    card = (
        f"# brk-token-carry Knowledge Card — {base.name} (scope={scope})\n"
        "> Paste once into ANY model (Claude, Gemini, Copilot, Kiro, ChatGPT, Ollama). "
        "Trust `[FRESH]` items without re-reading; re-read only `[STALE]` files.\n\n"
        f"{body}\n"
    )
    telemetry.record(
        tool="kb_export",
        raw_chars=max(len(card), origin_sum * 4),
        sent_chars=len(card),
        host=host,
        route=f"kb-export-{scope}",
        note=base.name,
    )
    return card


def kb_bootstrap(
    root: str | Path = ".",
    use_worker: bool = True,
    backend: str = "auto",
    scope: str = "repo",
    host: str | None = None,
) -> dict:
    """Seed repo or global KB ONCE from repo_map (+ optional 0-cloud-token local_worker summary)."""
    target_scope = "global" if scope == "global" else "repo"
    base = Path(root).expanduser().resolve()
    rmap = repo_map.build_repo_map(base, max_files=60, host=host)
    raw_repo_est = telemetry.estimate_tokens(rmap) * 10

    kb_save(
        key="repo-layout",
        topic="architecture",
        kind="arch",
        summary=f"Project {base.name} layout indexed via repo_map ({rmap.count(chr(10)) + 1} files). Call repo_map for full symbol list.",
        source_files=[],
        tokens_burnt=raw_repo_est,
        root=base,
        scope=target_scope,
        host=host,
    )

    worker_route = "skipped"
    if use_worker and "No matching source files" not in rmap:
        try:
            res = local_worker.run_local_worker(
                task=(
                    "From this repo symbol map, output 3 concise bullet facts (<= 20 words each) "
                    "describing the main modules, entrypoints, and architecture. No intro."
                ),
                text=rmap,
                backend=backend,
                host=host,
            )
            worker_route = res["route"]
            for idx, ln in enumerate([x.strip(" -*•") for x in res["result"].splitlines() if x.strip()][:5], 1):
                kb_save(
                    key=f"module-summary-{idx}",
                    topic="architecture",
                    kind="arch",
                    summary=ln,
                    tokens_burnt=max(200, raw_repo_est // 5),
                    root=base,
                    scope=target_scope,
                    host=host,
                )
        except Exception as e:
            worker_route = f"unavailable ({e})"

    return {
        "kb_path": str(_kb_path(base, scope=target_scope)),
        "scope": target_scope,
        "worker_route": worker_route,
        "entries": len(load_kb(base, scope=target_scope)["entries"]),
    }
