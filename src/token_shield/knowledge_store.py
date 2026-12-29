"""Persistent cross-session, cross-host Project Knowledge Base (.token-shield/kb.json).

Learn the repo ONCE; carry verified facts, architecture notes, commands, and gotchas
into every future session across Claude Code, Gemini/Antigravity, GitHub Copilot, and AWS Kiro.
Each fact tracks SHA-256 hashes of its source files so modified files flag only stale facts.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from . import local_worker, repo_map, telemetry

KB_REL_PATH = Path(".token-shield") / "kb.json"
VALID_KINDS = ("fact", "arch", "gotcha", "command")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _kb_path(root: str | Path = ".") -> Path:
    base = Path(root).expanduser().resolve()
    return base / KB_REL_PATH


def _empty_kb(root: Path) -> dict:
    return {
        "schema_version": 1,
        "project": root.name,
        "updated_at": _now_iso(),
        "total_origin_tokens_invested": 0,
        "total_carry_forward_tokens_saved": 0,
        "entries": [],
    }


def _file_hash(base: Path, rel_or_abs: str) -> str | None:
    p = Path(rel_or_abs)
    if not p.is_absolute():
        p = base / p
    try:
        if not p.is_file():
            return None
        return hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    except OSError:
        return None


def _relativize(base: Path, path_str: str) -> str:
    p = Path(path_str).expanduser()
    try:
        return str(p.resolve().relative_to(base))
    except ValueError:
        return str(p)


def load_kb(root: str | Path = ".") -> dict:
    base = Path(root).expanduser().resolve()
    kp = _kb_path(base)
    if not kp.exists():
        return _empty_kb(base)
    try:
        data = json.loads(kp.read_text(encoding="utf-8"))
        if "entries" not in data:
            return _empty_kb(base)
        return data
    except (OSError, json.JSONDecodeError):
        return _empty_kb(base)


def save_kb(data: dict, root: str | Path = ".") -> Path:
    base = Path(root).expanduser().resolve()
    kp = _kb_path(base)
    kp.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = _now_iso()
    kp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return kp


def _entry_status(base: Path, entry: dict) -> tuple[str, list[str]]:
    fhashes = entry.get("file_hashes") or {}
    if not fhashes:
        return "FRESH", []
    stale_files: list[str] = []
    for rel, old_h in fhashes.items():
        cur_h = _file_hash(base, rel)
        if cur_h != old_h:
            stale_files.append(rel)
    return ("STALE", stale_files) if stale_files else ("FRESH", [])


def kb_save(
    key: str,
    summary: str,
    topic: str = "general",
    kind: str = "fact",
    source_files: list[str] | None = None,
    tokens_burnt: int = 0,
    root: str | Path = ".",
    host: str | None = None,
) -> dict:
    """Create or update a compact verified knowledge entry keyed by `key`."""
    base = Path(root).expanduser().resolve()
    norm_kind = kind if kind in VALID_KINDS else "fact"
    clean_summary = " ".join(summary.strip().split())[:360]
    clean_key = re.sub(r"[^a-zA-Z0-9._:-]+", "-", key.strip()).strip("-").lower() or "note"

    fhashes: dict[str, str] = {}
    rels: list[str] = []
    for sf in source_files or []:
        rel = _relativize(base, sf)
        rels.append(rel)
        h = _file_hash(base, rel)
        if h is not None:
            fhashes[rel] = h

    data = load_kb(base)
    existing = next((e for e in data["entries"] if e.get("key") == clean_key), None)
    origin_tok = max(0, int(tokens_burnt))
    used_host = host or os.environ.get("TOKEN_SHIELD_HOST", "cli")

    if existing:
        existing["topic"] = topic.strip() or existing.get("topic", "general")
        existing["kind"] = norm_kind
        existing["summary"] = clean_summary
        existing["source_files"] = rels
        existing["file_hashes"] = fhashes
        existing["updated_at"] = _now_iso()
        existing["updated_by_host"] = used_host
        if origin_tok > 0:
            delta = max(0, origin_tok - int(existing.get("tokens_burnt_origin", 0)))
            existing["tokens_burnt_origin"] = max(int(existing.get("tokens_burnt_origin", 0)), origin_tok)
            data["total_origin_tokens_invested"] = int(data.get("total_origin_tokens_invested", 0)) + delta
        entry = existing
        action = "updated"
    else:
        entry = {
            "id": f"kb_{len(data['entries']) + 1:03d}",
            "key": clean_key,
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

    kp = save_kb(data, base)
    return {"action": action, "entry": entry, "kb_path": str(kp)}


def kb_delete(key_or_id: str, root: str | Path = ".") -> bool:
    base = Path(root).expanduser().resolve()
    data = load_kb(base)
    before = len(data["entries"])
    data["entries"] = [e for e in data["entries"] if e.get("key") != key_or_id and e.get("id") != key_or_id]
    if len(data["entries"]) == before:
        return False
    save_kb(data, base)
    return True


def _format_entries(base: Path, entries: list[dict], include_stale_note: bool = True) -> tuple[str, int, int]:
    lines: list[str] = []
    origin_sum = 0
    for e in entries:
        status, stale_files = _entry_status(base, e)
        tag = f"[{status}]"
        if status == "STALE" and include_stale_note:
            tag = f"[STALE: {', '.join(stale_files[:2])}]"
        lines.append(f"- {tag} ({e.get('kind', 'fact')}/{e.get('topic', 'general')}) {e['key']}: {e['summary']}")
        origin_sum += int(e.get("tokens_burnt_origin", 0))
    text = "\n".join(lines)
    return text, origin_sum, len(text)


def kb_recall(
    query: str = "",
    topic: str = "",
    kind: str = "",
    max_items: int = 12,
    root: str | Path = ".",
    host: str | None = None,
) -> str:
    """Search and carry forward matching verified knowledge entries with staleness checks."""
    base = Path(root).expanduser().resolve()
    data = load_kb(base)
    entries = data.get("entries", [])
    if not entries:
        return f"Knowledge base empty ({_kb_path(base)}). Save facts with kb_save or run kb_bootstrap."

    q_terms = [t for t in re.split(r"\W+", query.lower()) if t]
    scored: list[tuple[int, dict]] = []
    for e in entries:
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
        scored.append((score, e))

    scored.sort(key=lambda pair: (pair[0], int(pair[1].get("hits", 0))), reverse=True)
    picked = [e for _, e in scored[:max_items]]
    if not picked:
        return f"No KB entries matched query='{query}' topic='{topic}' kind='{kind}'."

    body, origin_sum, sent_chars = _format_entries(base, picked)
    sent_tok = telemetry.estimate_tokens(body)
    saved_tok = max(0, origin_sum - sent_tok)

    for e in picked:
        e["hits"] = int(e.get("hits", 0)) + 1
        if origin_sum > 0:
            share = max(0, int(e.get("tokens_burnt_origin", 0)) - (sent_tok // max(1, len(picked))))
            e["tokens_saved_total"] = int(e.get("tokens_saved_total", 0)) + share
    data["total_carry_forward_tokens_saved"] = int(data.get("total_carry_forward_tokens_saved", 0)) + saved_tok
    save_kb(data, base)

    # Record baseline as max(origin chars, sent chars) so telemetry reflects real carry-forward savings
    raw_chars = max(sent_chars, origin_sum * 4)
    header = (
        f"[KB RECALL: {len(picked)}/{len(entries)} entries | "
        f"origin_invested≈{origin_sum:,} tok | carry_saved≈{saved_tok:,} tok]"
    )
    out = f"{header}\n{body}"
    telemetry.record(tool="kb_recall", raw_chars=raw_chars, sent_chars=len(out), host=host, route="kb-cache", note=query[:60])
    return out


def kb_brief(root: str | Path = ".", max_chars: int = 1800, host: str | None = None) -> str:
    """Return a compact session-start card carrying forward architecture, commands, gotchas & facts."""
    base = Path(root).expanduser().resolve()
    data = load_kb(base)
    entries = data.get("entries", [])
    if not entries:
        return f"No KB yet for {base.name}. Run `token-shield kb bootstrap` or call `kb_save` once to persist understanding."

    # Priority order: arch -> command -> gotcha -> top reused facts
    order = {"arch": 0, "command": 1, "gotcha": 2, "fact": 3}
    ranked = sorted(entries, key=lambda e: (order.get(e.get("kind", "fact"), 9), -int(e.get("hits", 0))))
    chosen: list[dict] = []
    running = 0
    origin_sum = 0
    fresh_cnt = stale_cnt = 0

    for e in ranked:
        line_len = len(e["key"]) + len(e["summary"]) + 36
        if chosen and running + line_len > max_chars:
            break
        status, _ = _entry_status(base, e)
        if status == "STALE":
            stale_cnt += 1
        else:
            fresh_cnt += 1
        chosen.append(e)
        running += line_len
        origin_sum += int(e.get("tokens_burnt_origin", 0))

    body, _, _ = _format_entries(base, chosen)
    sent_tok = telemetry.estimate_tokens(body)
    saved_tok = max(0, origin_sum - sent_tok)

    for e in chosen:
        e["hits"] = int(e.get("hits", 0)) + 1
    data["total_carry_forward_tokens_saved"] = int(data.get("total_carry_forward_tokens_saved", 0)) + saved_tok
    save_kb(data, base)

    header = (
        f"[KB BRIEF: {data.get('project', base.name)} | {len(chosen)}/{len(entries)} entries | "
        f"fresh={fresh_cnt} stale={stale_cnt} | total_saved_all_sessions≈{data['total_carry_forward_tokens_saved']:,} tok]"
    )
    out = f"{header}\n{body}"
    telemetry.record(
        tool="kb_brief",
        raw_chars=max(len(out), origin_sum * 4),
        sent_chars=len(out),
        host=host,
        route="kb-cache",
        note=base.name,
    )
    return out


def kb_bootstrap(root: str | Path = ".", use_worker: bool = True, backend: str = "auto", host: str | None = None) -> dict:
    """Seed .token-shield/kb.json ONCE from repo_map (+ optional 0-cloud-token local_worker summary)."""
    base = Path(root).expanduser().resolve()
    rmap = repo_map.build_repo_map(base, max_files=60, host=host)
    raw_repo_est = telemetry.estimate_tokens(rmap) * 10  # conservative symbol-to-body ratio

    kb_save(
        key="repo-layout",
        topic="architecture",
        kind="arch",
        summary=f"Project {base.name} layout indexed via repo_map ({rmap.count(chr(10)) + 1} files). Call repo_map for full symbol list.",
        source_files=[],
        tokens_burnt=raw_repo_est,
        root=base,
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
                    host=host,
                )
        except Exception as e:
            worker_route = f"unavailable ({e})"

    return {"kb_path": str(_kb_path(base)), "worker_route": worker_route, "entries": len(load_kb(base)["entries"])}
