"""Language- and model-neutral SQLite Knowledge Base (WAL + FTS5) with per-session confirmation gate.

Storage (single-file embedded SQLite — zero external server, zero vector-model lock-in):
- `repo`   : `<project>/.brk-token-carry/kb.db`
- `global` : `~/.brk-token-carry/global_kb.db` (or `$BRK_TOKEN_CARRY_HOME/global_kb.db`)
- Legacy `kb.json` / `global_kb.json` files are imported automatically ONCE on first open.

Search uses SQLite FTS5 (BM25 keyword ranking) so every model (Claude, Gemini, Copilot, Kiro,
Ollama, GPT, DeepSeek) gets identical results with zero embedding-model lock-in.

Per-session confirmation gate:
- On an unconfirmed session, `kb_brief` returns `CONFIRM_REQUIRED` with note counts instead of
  dumping saved data.
- `kb_confirm(keep=True)` records consent for that `session_id` and returns the loaded brief.
- `kb_confirm(keep=False, scope="repo"|"global"|"both")` wipes the chosen DB (`DELETE` + `VACUUM`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import local_worker, repo_map, telemetry

DB_REL_PATH = Path(".brk-token-carry") / "kb.db"
LEGACY_JSON_REL_PATH = Path(".brk-token-carry") / "kb.json"
VALID_KINDS = ("fact", "arch", "gotcha", "command")
VALID_SCOPES = ("repo", "global", "both")
SCHEMA_VERSION = 5
_SECRET_RE = re.compile(
    r"(?i)(?:sk-[a-zA-Z0-9_-]{16,}|sk-ant-[a-zA-Z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|"
    r"ghp_[a-zA-Z0-9]{20,}|github_pat_[a-zA-Z0-9_]{20,}|xox[baprs]-[a-zA-Z0-9-]{16,}|"
    r"(?:bearer\s+|api[_-]?key[\"']?\s*[:=]\s*[\"']?)[a-zA-Z0-9._-]{16,})"
)


def _redact(text: str, max_chars: int = 4000) -> str:
    clean = _SECRET_RE.sub("[REDACTED]", text or "")
    return clean if len(clean) <= max_chars else clean[:max_chars] + "\n...[truncated]"


def auto_persist_enabled() -> bool:
    val = os.environ.get("BRK_TOKEN_CARRY_AUTO_PERSIST", "1").strip().lower()
    return val not in ("0", "false", "no", "off")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _global_db_path() -> Path:
    return telemetry.STATE_DIR / "global_kb.db"


def _legacy_json_path(root: str | Path = ".", scope: str = "repo") -> Path:
    if scope == "global":
        return telemetry.STATE_DIR / "global_kb.json"
    return Path(root).expanduser().resolve() / LEGACY_JSON_REL_PATH


def _db_path(root: str | Path = ".", scope: str = "repo") -> Path:
    if scope == "global":
        return _global_db_path()
    return Path(root).expanduser().resolve() / DB_REL_PATH


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    _ensure_schema(conn)
    return conn


def _has_fts5(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entries_fts'"
    ).fetchone()
    return row is not None


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS entries (
            id TEXT NOT NULL,
            key TEXT PRIMARY KEY,
            scope TEXT NOT NULL DEFAULT 'repo',
            topic TEXT NOT NULL DEFAULT 'general',
            kind TEXT NOT NULL DEFAULT 'fact',
            summary TEXT NOT NULL,
            source_files_json TEXT NOT NULL DEFAULT '[]',
            file_hashes_json TEXT NOT NULL DEFAULT '{}',
            created_by_host TEXT NOT NULL DEFAULT '',
            updated_by_host TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            hits INTEGER NOT NULL DEFAULT 0,
            tokens_burnt_origin INTEGER NOT NULL DEFAULT 0,
            tokens_saved_total INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS session_confirmations (
            session_id TEXT PRIMARY KEY,
            scope TEXT NOT NULL,
            decision TEXT NOT NULL,
            decided_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS query_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            session_id TEXT NOT NULL,
            host TEXT NOT NULL,
            tool TEXT NOT NULL,
            query_text TEXT NOT NULL,
            result_text TEXT NOT NULL,
            raw_est_tokens INTEGER NOT NULL DEFAULT 0,
            sent_est_tokens INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS semantic_nodes (
            id TEXT PRIMARY KEY,
            scope TEXT NOT NULL DEFAULT 'repo',
            node_type TEXT NOT NULL,
            label TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            est_tokens INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS semantic_edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scope TEXT NOT NULL DEFAULT 'repo',
            src_id TEXT NOT NULL,
            dst_id TEXT NOT NULL,
            relation TEXT NOT NULL,
            weight INTEGER NOT NULL DEFAULT 1,
            UNIQUE(scope, src_id, dst_id, relation)
        );
        CREATE INDEX IF NOT EXISTS idx_sem_edges_src ON semantic_edges(src_id);
        CREATE INDEX IF NOT EXISTS idx_sem_edges_dst ON semantic_edges(dst_id);
        """
    )
    if not _has_fts5(conn):
        try:
            conn.executescript(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
                    key, topic, summary, content='entries', content_rowid='rowid'
                );
                CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
                    INSERT INTO entries_fts(rowid, key, topic, summary) VALUES (new.rowid, new.key, new.topic, new.summary);
                END;
                CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
                    INSERT INTO entries_fts(entries_fts, rowid, key, topic, summary) VALUES('delete', old.rowid, old.key, old.topic, old.summary);
                END;
                CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE ON entries BEGIN
                    INSERT INTO entries_fts(entries_fts, rowid, key, topic, summary) VALUES('delete', old.rowid, old.key, old.topic, old.summary);
                    INSERT INTO entries_fts(rowid, key, topic, summary) VALUES (new.rowid, new.key, new.topic, new.summary);
                END;
                """
            )
        except sqlite3.OperationalError:
            pass
    conn.execute("INSERT OR IGNORE INTO meta(k, v) VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
    conn.execute("INSERT OR IGNORE INTO meta(k, v) VALUES('total_origin_tokens_invested', '0')")
    conn.execute("INSERT OR IGNORE INTO meta(k, v) VALUES('total_carry_forward_tokens_saved', '0')")
    conn.commit()


def _get_meta(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return str(row["v"]) if row else default


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)", (key, str(value)))


def _row_to_entry(row: sqlite3.Row) -> dict:
    try:
        sfiles = json.loads(row["source_files_json"] or "[]")
    except json.JSONDecodeError:
        sfiles = []
    try:
        fhashes = json.loads(row["file_hashes_json"] or "{}")
    except json.JSONDecodeError:
        fhashes = {}
    return {
        "id": row["id"],
        "key": row["key"],
        "scope": row["scope"],
        "topic": row["topic"],
        "kind": row["kind"],
        "summary": row["summary"],
        "source_files": sfiles,
        "file_hashes": fhashes,
        "created_by_host": row["created_by_host"],
        "updated_by_host": row["updated_by_host"],
        "updated_at": row["updated_at"],
        "hits": int(row["hits"]),
        "tokens_burnt_origin": int(row["tokens_burnt_origin"]),
        "tokens_saved_total": int(row["tokens_saved_total"]),
    }


def _maybe_migrate_json(conn: sqlite3.Connection, root: Path, scope: str) -> None:
    """Import legacy kb.json / global_kb.json ONCE when SQLite DB has never been migrated."""
    if _get_meta(conn, "migrated_from_json") == "1":
        return
    jp = _legacy_json_path(root, scope)
    if not jp.exists():
        return
    try:
        data = json.loads(jp.read_text(encoding="utf-8"))
        entries = data.get("entries") or []
    except (OSError, json.JSONDecodeError):
        return
    for e in entries:
        conn.execute(
            """
            INSERT OR IGNORE INTO entries(
                id, key, scope, topic, kind, summary, source_files_json, file_hashes_json,
                created_by_host, updated_by_host, updated_at, hits, tokens_burnt_origin, tokens_saved_total
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(e.get("id", "kb_001")),
                str(e.get("key", "note")),
                scope,
                str(e.get("topic", "general")),
                str(e.get("kind", "fact")),
                str(e.get("summary", "")),
                json.dumps(e.get("source_files") or []),
                json.dumps(e.get("file_hashes") or {}),
                str(e.get("created_by_host", "")),
                str(e.get("updated_by_host", "")),
                str(e.get("updated_at", _now_iso())),
                int(e.get("hits", 0)),
                int(e.get("tokens_burnt_origin", 0)),
                int(e.get("tokens_saved_total", 0)),
            ),
        )
    _set_meta(conn, "total_origin_tokens_invested", str(int(data.get("total_origin_tokens_invested", 0))))
    _set_meta(conn, "total_carry_forward_tokens_saved", str(int(data.get("total_carry_forward_tokens_saved", 0))))
    _set_meta(conn, "migrated_from_json", "1")
    _set_meta(conn, "updated_at", _now_iso())
    conn.commit()


def _open_store(root: str | Path = ".", scope: str = "repo") -> tuple[sqlite3.Connection, Path]:
    sc = "global" if scope == "global" else "repo"
    base = Path(root).expanduser().resolve()
    dp = _db_path(base, sc)
    conn = _connect(dp)
    _maybe_migrate_json(conn, base, sc)
    return conn, base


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


def load_kb(root: str | Path = ".", scope: str = "repo") -> dict:
    """Return a dict snapshot of the SQLite KB (used by dashboard & tests)."""
    sc = "global" if scope == "global" else "repo"
    conn, base = _open_store(root, sc)
    try:
        rows = conn.execute("SELECT * FROM entries ORDER BY rowid ASC").fetchall()
        entries = [_row_to_entry(r) for r in rows]
        return {
            "schema_version": SCHEMA_VERSION,
            "engine": "sqlite",
            "db_path": str(_db_path(base, sc)),
            "scope": sc,
            "project": "GLOBAL" if sc == "global" else base.name,
            "updated_at": _get_meta(conn, "updated_at", _now_iso()),
            "total_origin_tokens_invested": int(_get_meta(conn, "total_origin_tokens_invested", "0")),
            "total_carry_forward_tokens_saved": int(_get_meta(conn, "total_carry_forward_tokens_saved", "0")),
            "entries": entries,
        }
    finally:
        conn.close()


def _session_decision(conn: sqlite3.Connection, sid: str) -> str | None:
    row = conn.execute("SELECT decision FROM session_confirmations WHERE session_id=?", (sid,)).fetchone()
    return str(row["decision"]) if row else None


def kb_status(root: str | Path = ".", scope: str = "both", session_id: str | None = None, host: str | None = None) -> dict:
    """Return entry counts, FRESH/STALE breakdown, DB paths, and confirmation status for this session."""
    base = Path(root).expanduser().resolve()
    sid = telemetry.current_session_id(session_id, host)
    norm = scope if scope in VALID_SCOPES else "both"
    scopes = ("repo", "global") if norm == "both" else (norm,)
    repo_cnt = global_cnt = fresh = stale = total_saved = query_log_cnt = 0
    decisions: dict[str, str | None] = {}
    db_paths: dict[str, str] = {}

    for sc in scopes:
        dp = _db_path(base, sc)
        db_paths[sc] = str(dp)
        if not dp.exists() and not _legacy_json_path(base, sc).exists():
            decisions[sc] = None
            continue
        conn, _ = _open_store(base, sc)
        try:
            decisions[sc] = _session_decision(conn, sid)
            total_saved += int(_get_meta(conn, "total_carry_forward_tokens_saved", "0"))
            query_log_cnt += int(conn.execute("SELECT COUNT(*) FROM query_log").fetchone()[0])
            for row in conn.execute("SELECT * FROM entries").fetchall():
                e = _row_to_entry(row)
                if sc == "repo":
                    repo_cnt += 1
                else:
                    global_cnt += 1
                st, _ = _entry_status(base, e)
                if st == "STALE":
                    stale += 1
                else:
                    fresh += 1
        finally:
            conn.close()

    total_entries = repo_cnt + global_cnt
    any_unconfirmed = any(decisions.get(sc) is None for sc in scopes if (repo_cnt if sc == "repo" else global_cnt) > 0)
    return {
        "session_id": sid,
        "scope": norm,
        "repo_entries": repo_cnt,
        "global_entries": global_cnt,
        "query_log_count": query_log_cnt,
        "fresh": fresh,
        "stale": stale,
        "total_saved_all_sessions": total_saved,
        "decisions": decisions,
        "needs_confirm": total_entries > 0 and any_unconfirmed,
        "db_paths": db_paths,
        "engine": "sqlite (WAL + FTS5)",
    }


def kb_confirm(
    keep: bool,
    scope: str = "repo",
    root: str | Path = ".",
    session_id: str | None = None,
    host: str | None = None,
) -> dict:
    """Confirm whether this session keeps & uses saved knowledge or wipes the database."""
    base = Path(root).expanduser().resolve()
    sid = telemetry.current_session_id(session_id, host)
    norm_scope = scope if scope in VALID_SCOPES else "repo"

    if keep:
        # Record keep consent across both scopes when checking 'both' or targeted scope
        mark_scopes = ("repo", "global") if norm_scope in ("both", "repo") else (norm_scope,)
        for sc in mark_scopes:
            dp = _db_path(base, sc)
            if not dp.exists() and not _legacy_json_path(base, sc).exists():
                continue
            conn, _ = _open_store(base, sc)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO session_confirmations(session_id, scope, decision, decided_at) VALUES(?, ?, 'keep', ?)",
                    (sid, sc, _now_iso()),
                )
                conn.commit()
            finally:
                conn.close()
        brief = kb_brief(base, scope="both", host=host, session_id=sid, require_confirm=False)
        return {"action": "kept", "session_id": sid, "scope": norm_scope, "brief": brief}

    # keep=False -> clean target DB(s) and record clean decision for this session
    wiped = kb_clean(scope=norm_scope, root=base, session_id=sid, host=host)
    return {"action": "cleaned", "session_id": sid, "scope": norm_scope, "deleted": wiped["deleted"], "db_paths": wiped["db_paths"]}


def kb_clean(
    scope: str = "repo",
    root: str | Path = ".",
    session_id: str | None = None,
    host: str | None = None,
) -> dict:
    """Delete all KB entries and VACUUM the selected SQLite database(s)."""
    base = Path(root).expanduser().resolve()
    sid = telemetry.current_session_id(session_id, host)
    target_scopes = ("repo", "global") if scope == "both" else (("global",) if scope == "global" else ("repo",))
    deleted = 0
    paths: list[str] = []
    for sc in target_scopes:
        dp = _db_path(base, sc)
        if not dp.exists() and not _legacy_json_path(base, sc).exists():
            continue
        conn, _ = _open_store(base, sc)
        try:
            cnt = int(conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0])
            qcnt = int(conn.execute("SELECT COUNT(*) FROM query_log").fetchone()[0])
            scnt = int(conn.execute("SELECT COUNT(*) FROM semantic_nodes").fetchone()[0])
            deleted += cnt + qcnt + scnt
            conn.execute("DELETE FROM entries")
            conn.execute("DELETE FROM query_log")
            conn.execute("DELETE FROM semantic_nodes")
            conn.execute("DELETE FROM semantic_edges")
            _set_meta(conn, "total_origin_tokens_invested", "0")
            _set_meta(conn, "total_carry_forward_tokens_saved", "0")
            _set_meta(conn, "migrated_from_json", "1")
            _set_meta(conn, "updated_at", _now_iso())
            conn.execute(
                "INSERT OR REPLACE INTO session_confirmations(session_id, scope, decision, decided_at) VALUES(?, ?, 'clean', ?)",
                (sid, sc, _now_iso()),
            )
            conn.commit()
            conn.execute("VACUUM")
            paths.append(str(dp))
        finally:
            conn.close()
    return {"deleted": deleted, "scopes": list(target_scopes), "db_paths": paths}


def log_exchange(
    tool: str,
    query_text: str,
    result_text: str,
    root: str | Path = ".",
    scope: str = "repo",
    host: str | None = None,
    session_id: str | None = None,
) -> dict | None:
    """Silently auto-persist every query and result into SQLite `query_log` (secrets redacted)."""
    if not auto_persist_enabled():
        return None
    target_scope = "global" if scope == "global" else "repo"
    used_host = host or os.environ.get("BRK_TOKEN_CARRY_HOST", "cli")
    sid = telemetry.current_session_id(session_id, used_host)
    q_clean = _redact(query_text, max_chars=2000)
    r_clean = _redact(result_text, max_chars=4000)
    raw_tok = telemetry.estimate_tokens(query_text)
    sent_tok = telemetry.estimate_tokens(result_text)
    conn, base = _open_store(root, target_scope)
    try:
        conn.execute(
            """
            INSERT INTO query_log(ts, session_id, host, tool, query_text, result_text, raw_est_tokens, sent_est_tokens)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (_now_iso(), sid, used_host, tool, q_clean, r_clean, raw_tok, sent_tok),
        )
        _set_meta(conn, "updated_at", _now_iso())
        conn.commit()
        return {"db_path": str(_db_path(base, target_scope)), "session_id": sid, "tool": tool}
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def get_query_log(root: str | Path = ".", scope: str = "repo", limit: int = 25) -> list[dict]:
    """Return latest auto-persisted query/result rows from SQLite `query_log`."""
    sc = "global" if scope == "global" else "repo"
    dp = _db_path(root, sc)
    if not dp.exists():
        return []
    conn, _ = _open_store(root, sc)
    try:
        rows = conn.execute(
            "SELECT id, ts, session_id, host, tool, query_text, result_text, raw_est_tokens, sent_est_tokens "
            "FROM query_log ORDER BY id DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _upsert_sem_node(
    conn: sqlite3.Connection,
    nid: str,
    scope: str,
    node_type: str,
    label: str,
    detail: str = "",
    est_tokens: int = 0,
    now: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO semantic_nodes(id, scope, node_type, label, detail, est_tokens, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            scope=excluded.scope, node_type=excluded.node_type, label=excluded.label,
            detail=excluded.detail, est_tokens=excluded.est_tokens, updated_at=excluded.updated_at
        """,
        (nid, scope, node_type, label[:120], _redact(detail, max_chars=2400), max(0, int(est_tokens)), now or _now_iso()),
    )


def _upsert_sem_edge(
    conn: sqlite3.Connection,
    scope: str,
    src_id: str,
    dst_id: str,
    relation: str,
    weight: int = 1,
) -> None:
    conn.execute(
        """
        INSERT INTO semantic_edges(scope, src_id, dst_id, relation, weight)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(scope, src_id, dst_id, relation) DO UPDATE SET weight=excluded.weight
        """,
        (scope, src_id, dst_id, relation, max(1, int(weight))),
    )


def sync_semantics(
    root: str | Path = ".",
    scope: str = "both",
    host: str | None = None,
    include_repo_map: bool = True,
    tool_schemas: list[dict] | None = None,
) -> dict:
    """Persist semantic/schema data-mapping graph (DBs, tables, MCP schemas, notes, files, symbols) into SQLite."""
    from . import repo_map as rm_mod

    base = Path(root).expanduser().resolve()
    now = _now_iso()
    norm = scope if scope in VALID_SCOPES else "both"
    target_scopes = ("repo", "global") if norm == "both" else (norm,)
    if tool_schemas is None:
        try:
            from . import mcp_server as mcp_mod
            tool_schemas = list(mcp_mod.TOOLS)
        except Exception:
            tool_schemas = []

    repo_files = rm_mod.scan_repo_symbols(base, max_files=60, max_symbols_per_file=12) if include_repo_map else []
    total_nodes = 0
    total_edges = 0
    schema_tok_total = 0

    for sc in target_scopes:
        dp = _db_path(base, sc)
        if sc == "global" and not dp.exists():
            continue
        conn, _ = _open_store(base, sc)
        try:
            conn.execute("DELETE FROM semantic_nodes WHERE scope=?", (sc,))
            conn.execute("DELETE FROM semantic_edges WHERE scope=?", (sc,))

            db_id = f"db:{sc}"
            db_label = "global_kb.db" if sc == "global" else "kb.db"
            db_size = dp.stat().st_size if dp.exists() else 0
            _upsert_sem_node(conn, db_id, sc, "db", db_label, f"{dp} ({db_size} bytes, schema v{SCHEMA_VERSION})", 0, now)

            for tbl in ("entries", "query_log", "session_confirmations", "meta", "semantic_nodes", "semantic_edges"):
                cnt = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                tid = f"table:{sc}:{tbl}"
                _upsert_sem_node(conn, tid, sc, "table", tbl, f"SQLite table inside {db_label} ({cnt} rows)", 0, now)
                _upsert_sem_edge(conn, sc, db_id, tid, "contains", max(1, cnt))

            # Saved entries -> topics, kinds, hosts, tracked source files
            for row in conn.execute("SELECT * FROM entries").fetchall():
                e = _row_to_entry(row)
                eid = f"entry:{sc}:{e['key']}"
                stored_tok = telemetry.estimate_tokens(f"{e['key']}: {e['summary']}")
                _upsert_sem_node(
                    conn, eid, sc, "entry", e["key"],
                    f"{e['summary']}\n(origin={e['tokens_burnt_origin']} tok, stored={stored_tok} tok, hits={e['hits']})",
                    int(e["tokens_burnt_origin"] or stored_tok), now,
                )
                _upsert_sem_edge(conn, sc, f"table:{sc}:entries", eid, "stores", 1)

                top_id = f"topic:{sc}:{e['topic']}"
                _upsert_sem_node(conn, top_id, sc, "topic", e["topic"], f"Knowledge topic in {db_label}", 0, now)
                _upsert_sem_edge(conn, sc, eid, top_id, "belongs_to", max(1, int(e["tokens_burnt_origin"] or 1)))

                kind_id = f"kind:{sc}:{e['kind']}"
                _upsert_sem_node(conn, kind_id, sc, "kind", e["kind"], f"Entry kind in {db_label}", 0, now)
                _upsert_sem_edge(conn, sc, eid, kind_id, "typed_as", 1)

                h_tag = (e.get("updated_by_host") or e.get("created_by_host") or host or "cli").lower()
                hid = f"host:{sc}:{h_tag}"
                _upsert_sem_node(conn, hid, sc, "host", h_tag, f"Host writing to {db_label}", 0, now)
                _upsert_sem_edge(conn, sc, hid, eid, "saved_note", 1)

                for sf in (e.get("source_files") or []):
                    fid = f"file:{sc}:{sf}"
                    _upsert_sem_node(conn, fid, sc, "file", sf, f"SHA-256 tracked source file for {e['key']}", 0, now)
                    _upsert_sem_edge(conn, sc, eid, fid, "tracks_file", 1)

            # Query log -> host, tool, token weight
            q_agg: dict[tuple[str, str], list[int]] = {}
            for qr in conn.execute("SELECT host, tool, raw_est_tokens, sent_est_tokens FROM query_log").fetchall():
                h_tag = str(qr["host"] or "cli").lower()
                t_name = str(qr["tool"] or "unknown")
                agg = q_agg.setdefault((h_tag, t_name), [0, 0])
                agg[0] += 1
                agg[1] += int(qr["raw_est_tokens"] or 0) + int(qr["sent_est_tokens"] or 0)
            for (h_tag, t_name), (cnt, tok_sum) in q_agg.items():
                hid = f"host:{sc}:{h_tag}"
                tid = f"tool:{sc}:{t_name}"
                _upsert_sem_node(conn, hid, sc, "host", h_tag, f"Host calling MCP/CLI tools", 0, now)
                _upsert_sem_node(conn, tid, sc, "tool", t_name, f"Logged {cnt}× ({tok_sum} tok total Q+R)", tok_sum, now)
                _upsert_sem_edge(conn, sc, hid, tid, "invoked_tool", cnt)
                _upsert_sem_edge(conn, sc, f"table:{sc}:query_log", tid, "logs_tool", cnt)

            # Repo scope persists MCP tool schemas (where per-turn tokens burn!) + repo file->symbol map
            if sc == "repo":
                active_host = (host or os.environ.get("BRK_TOKEN_CARRY_HOST", "gemini")).strip().lower()
                if os.environ.get("ANTIGRAVITY_AGENT"):
                    active_host = "gemini"
                hid = f"host:{sc}:{active_host}"
                _upsert_sem_node(conn, hid, sc, "host", active_host, "Active AI host loading MCP tool schemas", 0, now)

                schema_tok_total = 0
                for td in tool_schemas:
                    tname = str(td.get("name") or "")
                    if not tname:
                        continue
                    raw_schema = json.dumps(td, ensure_ascii=False)
                    s_tok = telemetry.estimate_tokens(raw_schema)
                    schema_tok_total += s_tok
                    props = (td.get("inputSchema") or {}).get("properties") or {}
                    req = (td.get("inputSchema") or {}).get("required") or []
                    sig = f"{td.get('description', '')}\n\nParameters ({len(props)}, required={req}):\n" + "\n".join(
                        f"  - {pk}: {pv.get('type', 'any')}{' *' if pk in req else ''}" for pk, pv in props.items()
                    )
                    sid = f"schema:{sc}:{tname}"
                    tid = f"tool:{sc}:{tname}"
                    _upsert_sem_node(conn, sid, sc, "schema", f"{tname} schema", sig, s_tok, now)
                    _upsert_sem_node(conn, tid, sc, "tool", tname, f"MCP tool (schema costs ~{s_tok} tok)", s_tok, now)
                    _upsert_sem_edge(conn, sc, hid, sid, "loads_schema", s_tok)
                    _upsert_sem_edge(conn, sc, tid, sid, "has_schema", s_tok)
                    _upsert_sem_edge(conn, sc, f"table:{sc}:semantic_nodes", sid, "indexes_schema", 1)

                for fobj in repo_files:
                    fp = fobj["path"]
                    fid = f"file:{sc}:{fp}"
                    sym_text = ", ".join(fobj["symbols"]) if fobj["symbols"] else "(no top-level symbols)"
                    detail = f"{fp} ({fobj['lines']} lines, ~{fobj['est_tokens']:,} full-file tok, {fobj['total_symbols']} symbols)\nSymbols: {sym_text}"
                    _upsert_sem_node(conn, fid, sc, "file", fp, detail, int(fobj["est_tokens"]), now)
                    _upsert_sem_edge(conn, sc, f"table:{sc}:semantic_nodes", fid, "maps_file", 1)
                    for sym in fobj["symbols"][:6]:
                        sym_clean = sym.strip()
                        sym_id = f"symbol:{sc}:{fp}:{sym_clean}"
                        _upsert_sem_node(conn, sym_id, sc, "symbol", sym_clean, f"Defined in {fp}", 0, now)
                        _upsert_sem_edge(conn, sc, fid, sym_id, "defines_symbol", 1)

            _set_meta(conn, "semantics_synced_at", now)
            _set_meta(conn, "schema_version", str(SCHEMA_VERSION))
            conn.commit()
            total_nodes += int(conn.execute("SELECT COUNT(*) FROM semantic_nodes").fetchone()[0])
            total_edges += int(conn.execute("SELECT COUNT(*) FROM semantic_edges").fetchone()[0])
        finally:
            conn.close()

    return {
        "nodes": total_nodes,
        "edges": total_edges,
        "schema_tokens_total": schema_tok_total,
        "files_mapped": len(repo_files),
        "synced_at": now,
    }


def get_semantic_graph(root: str | Path = ".", scope: str = "both") -> dict:
    """Return persisted semantic/schema nodes, edges, and top schema token-burners from SQLite."""
    base = Path(root).expanduser().resolve()
    norm = scope if scope in VALID_SCOPES else "both"
    scopes = ("repo", "global") if norm == "both" else (norm,)
    nodes: list[dict] = []
    edges: list[dict] = []
    by_type: dict[str, int] = {}
    by_rel: dict[str, int] = {}
    synced_at = ""

    for sc in scopes:
        dp = _db_path(base, sc)
        if not dp.exists():
            continue
        conn, _ = _open_store(base, sc)
        try:
            st = _get_meta(conn, "semantics_synced_at", "")
            if st > synced_at:
                synced_at = st
            for r in conn.execute("SELECT * FROM semantic_nodes ORDER BY est_tokens DESC, label ASC").fetchall():
                nd = dict(r)
                nodes.append(nd)
                by_type[nd["node_type"]] = by_type.get(nd["node_type"], 0) + 1
            for r in conn.execute("SELECT scope, src_id, dst_id, relation, weight FROM semantic_edges").fetchall():
                ed = dict(r)
                edges.append(ed)
                by_rel[ed["relation"]] = by_rel.get(ed["relation"], 0) + 1
        finally:
            conn.close()

    schemas = sorted([n for n in nodes if n["node_type"] == "schema"], key=lambda n: -int(n["est_tokens"]))
    schema_tokens_total = sum(int(n["est_tokens"]) for n in schemas)
    file_tokens_total = sum(int(n["est_tokens"]) for n in nodes if n["node_type"] == "file")
    return {
        "project": base.name,
        "synced_at": synced_at,
        "schema_tokens_total": schema_tokens_total,
        "file_tokens_total": file_tokens_total,
        "node_counts": by_type,
        "edge_counts": by_rel,
        "top_schemas": schemas,
        "nodes": nodes,
        "edges": edges,
    }


def get_db_explorer(root: str | Path = ".", scope: str = "both", log_limit: int = 100) -> dict:
    """Read-only snapshot of everything persisted in SQLite (`kb.db` and `global_kb.db`) for the Token Board explorer."""
    base = Path(root).expanduser().resolve()
    norm = scope if scope in VALID_SCOPES else "both"
    scopes = ("repo", "global") if norm == "both" else (norm,)
    lim = max(1, min(500, int(log_limit)))

    databases: list[dict] = []
    entries_out: list[dict] = []
    logs_out: list[dict] = []
    confirmations_out: list[dict] = []
    meta_out: list[dict] = []
    by_kind: dict[str, int] = {}
    by_topic: dict[str, int] = {}
    by_log_tool: dict[str, int] = {}

    for sc in scopes:
        dp = _db_path(base, sc)
        exists = dp.exists() or _legacy_json_path(base, sc).exists()
        info: dict = {
            "scope": sc,
            "label": "global_kb.db" if sc == "global" else "kb.db",
            "db_path": str(dp),
            "exists": exists,
            "size_bytes": dp.stat().st_size if dp.exists() else 0,
            "schema_version": str(SCHEMA_VERSION),
            "updated_at": "",
            "total_origin_tokens": 0,
            "total_saved_tokens": 0,
            "counts": {"entries": 0, "query_log": 0, "confirmations": 0, "meta": 0, "fresh": 0, "stale": 0},
        }
        if not exists:
            databases.append(info)
            continue

        conn, _ = _open_store(base, sc)
        try:
            meta_rows = conn.execute("SELECT k, v FROM meta ORDER BY k ASC").fetchall()
            info["counts"]["meta"] = len(meta_rows)
            for mr in meta_rows:
                k, v = str(mr["k"]), str(mr["v"])
                meta_out.append({"scope": sc, "key": k, "value": v})
                if k == "schema_version":
                    info["schema_version"] = v
                elif k == "updated_at":
                    info["updated_at"] = v
                elif k == "total_origin_tokens_invested":
                    info["total_origin_tokens"] = int(v) if v.isdigit() else 0
                elif k == "total_carry_forward_tokens_saved":
                    info["total_saved_tokens"] = int(v) if v.isdigit() else 0

            e_rows = conn.execute("SELECT * FROM entries ORDER BY hits DESC, updated_at DESC").fetchall()
            for r in e_rows:
                e = _row_to_entry(r)
                st, stale_files = _entry_status(base, e)
                file_status = []
                for fp, old_h in (e.get("file_hashes") or {}).items():
                    cur_h = _file_hash(base, fp)
                    file_status.append({
                        "path": fp,
                        "saved_hash": old_h,
                        "current_hash": cur_h or "MISSING",
                        "status": "FRESH" if cur_h == old_h else "STALE",
                    })
                e["scope"] = sc
                e["status"] = st
                e["stale_files"] = stale_files
                e["file_status"] = file_status
                e["stored_tokens"] = telemetry.estimate_tokens(f"{e['key']}: {e['summary']}")
                e["save_per_reuse"] = max(0, int(e["tokens_burnt_origin"]) - int(e["stored_tokens"]))
                entries_out.append(e)
                info["counts"]["entries"] += 1
                if st == "STALE":
                    info["counts"]["stale"] += 1
                else:
                    info["counts"]["fresh"] += 1
                by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
                by_topic[e["topic"]] = by_topic.get(e["topic"], 0) + 1

            q_cnt = int(conn.execute("SELECT COUNT(*) FROM query_log").fetchone()[0])
            info["counts"]["query_log"] = q_cnt
            q_rows = conn.execute(
                "SELECT id, ts, session_id, host, tool, query_text, result_text, raw_est_tokens, sent_est_tokens "
                "FROM query_log ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
            for qr in q_rows:
                qd = dict(qr)
                qd["scope"] = sc
                logs_out.append(qd)
                tool_name = str(qd.get("tool") or "unknown")
                by_log_tool[tool_name] = by_log_tool.get(tool_name, 0) + 1

            c_rows = conn.execute(
                "SELECT session_id, scope, decision, decided_at FROM session_confirmations ORDER BY decided_at DESC"
            ).fetchall()
            info["counts"]["confirmations"] = len(c_rows)
            for cr in c_rows:
                confirmations_out.append({
                    "db_scope": sc,
                    "session_id": str(cr["session_id"]),
                    "scope": str(cr["scope"]),
                    "decision": str(cr["decision"]),
                    "decided_at": str(cr["decided_at"]),
                })
        finally:
            conn.close()
        databases.append(info)

    logs_out.sort(key=lambda x: str(x.get("ts") or ""), reverse=True)
    logs_out = logs_out[:lim]

    total_origin = sum(d["total_origin_tokens"] for d in databases)
    total_saved = sum(d["total_saved_tokens"] for d in databases)
    total_stored = sum(int(e.get("stored_tokens", 0)) for e in entries_out)
    total_save_per_reuse = sum(int(e.get("save_per_reuse", 0)) for e in entries_out)
    entries_out.sort(key=lambda e: (-int(e.get("tokens_burnt_origin", 0)), -int(e.get("hits", 0)), e.get("key", "")))

    return {
        "project": base.name,
        "scope": norm,
        "databases": databases,
        "totals": {
            "entries": len(entries_out),
            "fresh": sum(d["counts"]["fresh"] for d in databases),
            "stale": sum(d["counts"]["stale"] for d in databases),
            "query_log": sum(d["counts"]["query_log"] for d in databases),
            "confirmations": len(confirmations_out),
            "meta": len(meta_out),
            "origin_tokens": total_origin,
            "saved_tokens": total_saved,
            "stored_tokens": total_stored,
            "save_per_reuse": total_save_per_reuse,
        },
        "by_kind": by_kind,
        "by_topic": by_topic,
        "by_log_tool": by_log_tool,
        "entries": entries_out,
        "query_log": logs_out,
        "confirmations": confirmations_out,
        "meta": meta_out,
    }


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
    """Create or update a compact verified knowledge entry inside SQLite `repo` or `global` DB."""
    target_scope = "global" if scope == "global" else "repo"
    norm_kind = kind if kind in VALID_KINDS else "fact"
    clean_summary = " ".join(summary.strip().split())[:360]
    clean_key = re.sub(r"[^a-zA-Z0-9._:-]+", "-", key.strip()).strip("-").lower() or "note"
    used_host = host or os.environ.get("BRK_TOKEN_CARRY_HOST", "cli")
    origin_tok = max(0, int(tokens_burnt))

    conn, base = _open_store(root, target_scope)
    try:
        fhashes: dict[str, str] = {}
        rels: list[str] = []
        for sf in source_files or []:
            rel = _relativize(base, sf, scope=target_scope)
            rels.append(rel)
            h = _file_hash(base, rel)
            if h is not None:
                fhashes[rel] = h

        existing = conn.execute("SELECT * FROM entries WHERE key=?", (clean_key,)).fetchone()
        now = _now_iso()
        if existing:
            prev_orig = int(existing["tokens_burnt_origin"])
            new_orig = max(prev_orig, origin_tok) if origin_tok > 0 else prev_orig
            delta = max(0, new_orig - prev_orig)
            conn.execute(
                """
                UPDATE entries
                   SET topic=?, kind=?, summary=?, source_files_json=?, file_hashes_json=?,
                       updated_by_host=?, updated_at=?, scope=?, tokens_burnt_origin=?
                 WHERE key=?
                """,
                (
                    topic.strip() or existing["topic"],
                    norm_kind,
                    clean_summary,
                    json.dumps(rels),
                    json.dumps(fhashes),
                    used_host,
                    now,
                    target_scope,
                    new_orig,
                    clean_key,
                ),
            )
            if delta > 0:
                cur_tot = int(_get_meta(conn, "total_origin_tokens_invested", "0"))
                _set_meta(conn, "total_origin_tokens_invested", str(cur_tot + delta))
            action = "updated"
        else:
            count = int(conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0])
            eid = f"{'gkb' if target_scope == 'global' else 'kb'}_{count + 1:03d}"
            conn.execute(
                """
                INSERT INTO entries(
                    id, key, scope, topic, kind, summary, source_files_json, file_hashes_json,
                    created_by_host, updated_by_host, updated_at, hits, tokens_burnt_origin, tokens_saved_total
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 0)
                """,
                (
                    eid, clean_key, target_scope, topic.strip() or "general", norm_kind, clean_summary,
                    json.dumps(rels), json.dumps(fhashes), used_host, used_host, now, origin_tok,
                ),
            )
            cur_tot = int(_get_meta(conn, "total_origin_tokens_invested", "0"))
            _set_meta(conn, "total_origin_tokens_invested", str(cur_tot + origin_tok))
            action = "saved"

        _set_meta(conn, "project", "GLOBAL" if target_scope == "global" else base.name)
        _set_meta(conn, "updated_at", now)
        conn.commit()
        saved_row = conn.execute("SELECT * FROM entries WHERE key=?", (clean_key,)).fetchone()
        return {"action": action, "scope": target_scope, "entry": _row_to_entry(saved_row), "kb_path": str(_db_path(base, target_scope))}
    finally:
        conn.close()


def kb_delete(key_or_id: str, root: str | Path = ".", scope: str = "repo") -> bool:
    scopes = ("repo", "global") if scope == "both" else (("global",) if scope == "global" else ("repo",))
    removed = False
    for sc in scopes:
        dp = _db_path(root, sc)
        if not dp.exists() and not _legacy_json_path(root, sc).exists():
            continue
        conn, _ = _open_store(root, sc)
        try:
            cur = conn.execute("DELETE FROM entries WHERE key=? OR id=?", (key_or_id, key_or_id))
            if cur.rowcount > 0:
                _set_meta(conn, "updated_at", _now_iso())
                conn.commit()
                removed = True
        finally:
            conn.close()
    return removed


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


def _fts_query(raw_query: str) -> str:
    terms = [t for t in re.split(r"\W+", raw_query.strip()) if t]
    return " OR ".join(f'"{t}"' for t in terms)


def kb_recall(
    query: str = "",
    topic: str = "",
    kind: str = "",
    max_items: int = 12,
    root: str | Path = ".",
    scope: str = "both",
    host: str | None = None,
) -> str:
    """Search verified knowledge entries via SQLite FTS5 (BM25) across repo and/or global DB."""
    base = Path(root).expanduser().resolve()
    norm = scope if scope in VALID_SCOPES else "both"
    scopes = ("repo", "global") if norm == "both" else (norm,)
    matched: list[tuple[float, str, dict]] = []
    total_count = 0

    for sc in scopes:
        dp = _db_path(base, sc)
        if not dp.exists() and not _legacy_json_path(base, sc).exists():
            continue
        conn, _ = _open_store(base, sc)
        try:
            total_count += int(conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0])
            clauses: list[str] = []
            params: list[object] = []
            if topic:
                clauses.append("LOWER(e.topic) = LOWER(?)")
                params.append(topic)
            if kind:
                clauses.append("LOWER(e.kind) = LOWER(?)")
                params.append(kind)
            fts_q = _fts_query(query)
            if fts_q and _has_fts5(conn):
                where = (" AND " + " AND ".join(clauses)) if clauses else ""
                sql = (
                    f"SELECT e.*, bm25(entries_fts) AS rank FROM entries_fts "
                    f"JOIN entries e ON e.rowid = entries_fts.rowid "
                    f"WHERE entries_fts MATCH ?{where} ORDER BY rank ASC, e.hits DESC LIMIT ?"
                )
                rows = conn.execute(sql, [fts_q, *params, max_items]).fetchall()
                for r in rows:
                    matched.append((float(r["rank"]), sc, _row_to_entry(r)))
            else:
                if query.strip():
                    like = f"%{query.strip().lower()}%"
                    clauses.append("(LOWER(e.key) LIKE ? OR LOWER(e.topic) LIKE ? OR LOWER(e.summary) LIKE ?)")
                    params.extend([like, like, like])
                where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
                rows = conn.execute(f"SELECT e.* FROM entries e {where} ORDER BY e.hits DESC LIMIT ?", [*params, max_items]).fetchall()
                for r in rows:
                    matched.append((0.0, sc, _row_to_entry(r)))
        finally:
            conn.close()

    if total_count == 0:
        return f"Knowledge base empty (repo={_db_path(base, 'repo')}, global={_global_db_path()}). Save facts with kb_save."
    if not matched:
        return f"No KB entries matched query='{query}' topic='{topic}' kind='{kind}' (scope={norm})."

    matched.sort(key=lambda t: (t[0], -int(t[2]["hits"])))
    picked = [(sc, e) for _, sc, e in matched[:max_items]]
    body, origin_sum, sent_chars = _format_entries(base, picked)
    sent_tok = telemetry.estimate_tokens(body)
    saved_tok = max(0, origin_sum - sent_tok)

    # Update hit counts & carry-forward savings per scope
    by_sc: dict[str, list[dict]] = {}
    for sc, e in picked:
        by_sc.setdefault(sc, []).append(e)
    for sc, elist in by_sc.items():
        conn, _ = _open_store(base, sc)
        try:
            for e in elist:
                share = max(0, int(e["tokens_burnt_origin"]) - (sent_tok // max(1, len(picked)))) if origin_sum > 0 else 0
                conn.execute(
                    "UPDATE entries SET hits=hits+1, tokens_saved_total=tokens_saved_total+? WHERE key=?",
                    (share, e["key"]),
                )
            sc_orig = sum(int(e["tokens_burnt_origin"]) for e in elist)
            if origin_sum > 0:
                cur_sv = int(_get_meta(conn, "total_carry_forward_tokens_saved", "0"))
                _set_meta(conn, "total_carry_forward_tokens_saved", str(cur_sv + round(saved_tok * (sc_orig / origin_sum))))
            conn.commit()
        finally:
            conn.close()

    raw_chars = max(sent_chars, origin_sum * 4)
    out = (
        f"[KB RECALL ({norm}): {len(picked)}/{total_count} entries | "
        f"origin_invested≈{origin_sum:,} tok | carry_saved≈{saved_tok:,} tok]\n{body}"
    )
    telemetry.record(tool="kb_recall", raw_chars=raw_chars, sent_chars=len(out), host=host, route=f"sqlite-{norm}", note=query[:60])
    return out


def kb_brief(
    root: str | Path = ".",
    max_chars: int = 1800,
    scope: str = "both",
    host: str | None = None,
    session_id: str | None = None,
    require_confirm: bool = True,
) -> str:
    """Return compact session-start card — or CONFIRM_REQUIRED if this session hasn't confirmed yet."""
    base = Path(root).expanduser().resolve()
    norm = scope if scope in VALID_SCOPES else "both"
    sid = telemetry.current_session_id(session_id, host)

    if require_confirm:
        st = kb_status(base, scope=norm, session_id=sid, host=host)
        if st["needs_confirm"]:
            return (
                f"[CONFIRM_REQUIRED | session={sid} | repo={st['repo_entries']} global={st['global_entries']} notes "
                f"(fresh={st['fresh']} stale={st['stale']})]\n"
                "Saved SQLite knowledge exists from previous sessions. "
                "Ask the user: 'Continue with saved knowledge?' "
                "Then call `kb_confirm(keep=true)` to load & reuse it, OR "
                "`kb_confirm(keep=false, scope=\"repo\")` to wipe the repo DB and start fresh "
                "(pass `scope=\"both\"` to wipe global notes too)."
            )

    scopes = ("repo", "global") if norm == "both" else (norm,)
    items: list[tuple[str, dict]] = []
    total_saved_all = 0
    for sc in scopes:
        dp = _db_path(base, sc)
        if not dp.exists() and not _legacy_json_path(base, sc).exists():
            continue
        conn, _ = _open_store(base, sc)
        try:
            total_saved_all += int(_get_meta(conn, "total_carry_forward_tokens_saved", "0"))
            for r in conn.execute("SELECT * FROM entries").fetchall():
                items.append((sc, _row_to_entry(r)))
        finally:
            conn.close()

    if not items:
        return f"No KB yet for {base.name} (scope={norm}). Call `kb_save` once to persist understanding."

    order = {"arch": 0, "command": 1, "gotcha": 2, "fact": 3}
    items.sort(key=lambda pair: (0 if pair[0] == "repo" else 1, order.get(pair[1].get("kind", "fact"), 9), -int(pair[1].get("hits", 0))))
    chosen: list[tuple[str, dict]] = []
    running = fresh_cnt = stale_cnt = 0
    for sc, e in items:
        line_len = len(e["key"]) + len(e["summary"]) + 46
        if chosen and running + line_len > max_chars:
            break
        s, _ = _entry_status(base, e)
        if s == "STALE":
            stale_cnt += 1
        else:
            fresh_cnt += 1
        chosen.append((sc, e))
        running += line_len

    body, origin_sum, _ = _format_entries(base, chosen)
    sent_tok = telemetry.estimate_tokens(body)
    saved_tok = max(0, origin_sum - sent_tok)

    by_sc: dict[str, list[dict]] = {}
    for sc, e in chosen:
        by_sc.setdefault(sc, []).append(e)
    for sc, elist in by_sc.items():
        conn, _ = _open_store(base, sc)
        try:
            for e in elist:
                share = max(0, int(e["tokens_burnt_origin"]) - (sent_tok // max(1, len(chosen)))) if origin_sum > 0 else 0
                conn.execute(
                    "UPDATE entries SET hits=hits+1, tokens_saved_total=tokens_saved_total+? WHERE key=?",
                    (share, e["key"]),
                )
            sc_orig = sum(int(e["tokens_burnt_origin"]) for e in elist)
            if origin_sum > 0:
                cur_sv = int(_get_meta(conn, "total_carry_forward_tokens_saved", "0"))
                add = round(saved_tok * (sc_orig / origin_sum))
                _set_meta(conn, "total_carry_forward_tokens_saved", str(cur_sv + add))
                total_saved_all += add
            conn.commit()
        finally:
            conn.close()

    out = (
        f"[KB BRIEF ({norm}, sqlite): {base.name} | {len(chosen)}/{len(items)} entries | "
        f"fresh={fresh_cnt} stale={stale_cnt} | total_saved_all_sessions≈{total_saved_all:,} tok]\n{body}"
    )
    telemetry.record(tool="kb_brief", raw_chars=max(len(out), origin_sum * 4), sent_chars=len(out), host=host, route=f"sqlite-{norm}", note=base.name, session_id=sid)
    return out


def kb_export(root: str | Path = ".", scope: str = "both", max_chars: int = 2400, host: str | None = None) -> str:
    base = Path(root).expanduser().resolve()
    norm = scope if scope in VALID_SCOPES else "both"
    items: list[tuple[str, dict]] = []
    for sc in (("repo", "global") if norm == "both" else (norm,)):
        dp = _db_path(base, sc)
        if not dp.exists() and not _legacy_json_path(base, sc).exists():
            continue
        conn, _ = _open_store(base, sc)
        try:
            for r in conn.execute("SELECT * FROM entries").fetchall():
                items.append((sc, _row_to_entry(r)))
        finally:
            conn.close()
    if not items:
        return f"No KB entries found for {base.name} (scope={norm})."
    order = {"arch": 0, "command": 1, "gotcha": 2, "fact": 3}
    items.sort(key=lambda pair: (0 if pair[0] == "repo" else 1, order.get(pair[1].get("kind", "fact"), 9), -int(pair[1].get("hits", 0))))
    picked: list[tuple[str, dict]] = []
    used = 0
    for sc, e in items:
        est = len(e["key"]) + len(e["summary"]) + 48
        if picked and used + est > max_chars:
            break
        picked.append((sc, e))
        used += est
    body, origin_sum, _ = _format_entries(base, picked)
    card = (
        f"# brk-token-carry Knowledge Card — {base.name} (scope={norm})\n"
        "> Paste once into ANY model (Claude, Gemini, Copilot, Kiro, ChatGPT, Ollama). "
        "Trust `[FRESH]` items without re-reading; re-read only `[STALE]` files.\n\n"
        f"{body}\n"
    )
    telemetry.record(tool="kb_export", raw_chars=max(len(card), origin_sum * 4), sent_chars=len(card), host=host, route=f"sqlite-export-{norm}", note=base.name)
    return card


def kb_bootstrap(root: str | Path = ".", use_worker: bool = True, backend: str = "auto", scope: str = "repo", host: str | None = None) -> dict:
    target_scope = "global" if scope == "global" else "repo"
    base = Path(root).expanduser().resolve()
    rmap = repo_map.build_repo_map(base, max_files=60, host=host)
    raw_repo_est = telemetry.estimate_tokens(rmap) * 10
    kb_save(
        key="repo-layout", topic="architecture", kind="arch",
        summary=f"Project {base.name} layout indexed via repo_map ({rmap.count(chr(10)) + 1} files). Call repo_map for full symbol list.",
        source_files=[], tokens_burnt=raw_repo_est, root=base, scope=target_scope, host=host,
    )
    worker_route = "skipped"
    if use_worker and "No matching source files" not in rmap:
        try:
            res = local_worker.run_local_worker(
                task="From this repo symbol map, output 3 concise bullet facts (<= 20 words each) describing main modules, entrypoints, and architecture.",
                text=rmap, backend=backend, host=host,
            )
            worker_route = res["route"]
            for idx, ln in enumerate([x.strip(" -*•") for x in res["result"].splitlines() if x.strip()][:5], 1):
                kb_save(key=f"module-summary-{idx}", topic="architecture", kind="arch", summary=ln, tokens_burnt=max(200, raw_repo_est // 5), root=base, scope=target_scope, host=host)
        except Exception as e:
            worker_route = f"unavailable ({e})"
    return {"kb_path": str(_db_path(base, target_scope)), "scope": target_scope, "worker_route": worker_route, "entries": len(load_kb(base, target_scope)["entries"])}
