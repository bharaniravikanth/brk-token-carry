// Shared SQLite (WAL + FTS5) Knowledge Base via system `sqlite3` CLI — zero crates, hex-escaped SQL.
use std::env;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use crate::core::{estimate_tokens, host_tag, now_iso, record_telemetry, state_dir};
use crate::json::{self, Val};
use crate::sha256::sha256_hex12;

const SCHEMA_SQL: &str = r#"
PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=5000;
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entries (
    id TEXT NOT NULL, key TEXT PRIMARY KEY, scope TEXT NOT NULL DEFAULT 'repo',
    topic TEXT NOT NULL DEFAULT 'general', kind TEXT NOT NULL DEFAULT 'fact',
    summary TEXT NOT NULL, source_files_json TEXT NOT NULL DEFAULT '[]',
    file_hashes_json TEXT NOT NULL DEFAULT '{}', created_by_host TEXT NOT NULL DEFAULT '',
    updated_by_host TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
    hits INTEGER NOT NULL DEFAULT 0, tokens_burnt_origin INTEGER NOT NULL DEFAULT 0,
    tokens_saved_total INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS session_confirmations (
    session_id TEXT PRIMARY KEY, scope TEXT NOT NULL, decision TEXT NOT NULL, decided_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS query_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL, session_id TEXT NOT NULL, host TEXT NOT NULL,
    tool TEXT NOT NULL, query_text TEXT NOT NULL, result_text TEXT NOT NULL,
    raw_est_tokens INTEGER NOT NULL DEFAULT 0, sent_est_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(key, topic, summary, content='entries', content_rowid='rowid');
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
INSERT OR IGNORE INTO meta(k,v) VALUES('schema_version','4');
INSERT OR IGNORE INTO meta(k,v) VALUES('total_origin_tokens_invested','0');
INSERT OR IGNORE INTO meta(k,v) VALUES('total_carry_forward_tokens_saved','0');
"#;

pub fn auto_persist_enabled() -> bool {
    match env::var("BRK_TOKEN_CARRY_AUTO_PERSIST") {
        Ok(v) => !matches!(v.trim().to_lowercase().as_str(), "0" | "false" | "no" | "off"),
        Err(_) => true,
    }
}

fn redact_text(s: &str, max_chars: usize) -> String {
    let mut out = String::with_capacity(s.len().min(max_chars + 16));
    let mut tok = String::new();
    let mut redact_next = false;
    let flush = |tok: &mut String, out: &mut String, redact_next: &mut bool| {
        if tok.is_empty() { return; }
        let low = tok.to_lowercase();
        let is_pref = tok.starts_with("sk-") || tok.starts_with("AIza") || tok.starts_with("ghp_")
            || tok.starts_with("github_pat_") || (tok.starts_with("xox") && tok.len() >= 20);
        if (is_pref && tok.len() >= 19) || (*redact_next && tok.len() >= 16) {
            out.push_str("[REDACTED]");
        } else if low == "bearer" || low == "api_key" || low == "api-key" || low == "apikey" {
            out.push_str(tok);
            *redact_next = true;
            tok.clear();
            return;
        } else {
            out.push_str(tok);
        }
        *redact_next = false;
        tok.clear();
    };
    for c in s.chars() {
        if c.is_ascii_alphanumeric() || c == '_' || c == '-' || c == '.' {
            tok.push(c);
        } else {
            flush(&mut tok, &mut out, &mut redact_next);
            out.push(c);
            if matches!(c, '\n' | ',' | '}' | ';') { redact_next = false; }
        }
    }
    flush(&mut tok, &mut out, &mut redact_next);
    if out.chars().count() <= max_chars { out } else { format!("{}\n...[truncated]", out.chars().take(max_chars).collect::<String>()) }
}

pub fn log_exchange(tool: &str, query_text: &str, result_text: &str, root: &str, scope: &str, host: &str) {
    if !auto_persist_enabled() { return; }
    let sc = if scope == "global" { "global" } else { "repo" };
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let db = kb_path(&base, sc);
    if ensure_db(&db).is_err() { return; }
    let now = now_iso();
    let sql = format!(
        "INSERT INTO query_log(ts,session_id,host,tool,query_text,result_text,raw_est_tokens,sent_est_tokens) VALUES({},{},{},{},{},{},{},{}); INSERT OR REPLACE INTO meta(k,v) VALUES('updated_at',{});",
        sql_text(&now), sql_text(&active_sid(host)), sql_text(&host_tag(host)), sql_text(tool),
        sql_text(&redact_text(query_text, 2000)), sql_text(&redact_text(result_text, 4000)),
        estimate_tokens(query_text), estimate_tokens(result_text), sql_text(&now)
    );
    let _ = run_sql(&db, &sql, false);
}

fn kb_path(base: &Path, scope: &str) -> PathBuf {
    if scope == "global" { state_dir().join("global_kb.db") } else { base.join(".brk-token-carry").join("kb.db") }
}

fn sql_text(s: &str) -> String {
    if s.is_empty() { return "''".into(); }
    let hex: String = s.as_bytes().iter().map(|b| format!("{b:02x}")).collect();
    format!("CAST(X'{hex}' AS TEXT)")
}

fn active_sid(host: &str) -> String {
    env::var("BRK_TOKEN_CARRY_SESSION").ok().filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| format!("{}-{}", host_tag(host), now_iso()))
}

fn run_sql(db: &Path, sql: &str, as_json: bool) -> Result<String, String> {
    if let Some(par) = db.parent() { let _ = fs::create_dir_all(par); }
    let mut cmd = Command::new("sqlite3");
    if as_json { cmd.args(["-bail", "-json"]); } else { cmd.arg("-bail"); }
    cmd.arg(db).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| format!("sqlite3 unavailable: {e}"))?;
    if let Some(mut stdin) = child.stdin.take() {
        stdin.write_all(format!("{sql}\n").as_bytes()).map_err(|e| e.to_string())?;
    }
    let out = child.wait_with_output().map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(format!("sqlite3 error: {}", String::from_utf8_lossy(&out.stderr).trim()));
    }
    Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

fn ensure_db(db: &Path) -> Result<(), String> { run_sql(db, SCHEMA_SQL, false).map(|_| ()) }

fn query_rows(db: &Path, sql: &str) -> Vec<Val> {
    if ensure_db(db).is_err() { return vec![]; }
    let raw = match run_sql(db, sql, true) { Ok(s) => s, Err(_) => return vec![] };
    let Some(pos) = raw.find('[') else { return vec![]; };
    json::parse(&raw[pos..]).ok().and_then(|v| v.as_arr().cloned()).unwrap_or_default()
}

fn get_meta(db: &Path, k: &str, def: &str) -> String {
    let rows = query_rows(db, &format!("SELECT v FROM meta WHERE k={};", sql_text(k)));
    rows.first().map(|r| r.str_or("v", def).to_string()).unwrap_or_else(|| def.into())
}

fn file_hash(base: &Path, f: &str) -> Option<String> {
    let p = Path::new(f);
    let target = if p.is_absolute() { p.to_path_buf() } else { base.join(p) };
    fs::read(target).ok().map(|b| sha256_hex12(&b))
}

fn entry_status(base: &Path, e: &Val) -> (bool, Vec<String>) {
    let fh_str = e.str_or("file_hashes_json", "{}");
    let Ok(Val::Obj(fh)) = json::parse(fh_str) else { return (false, vec![]); };
    if fh.is_empty() { return (false, vec![]); }
    let mut stale = Vec::new();
    for (fp, old_v) in fh {
        if file_hash(base, &fp).as_deref() != old_v.as_str() {
            let p = Path::new(&fp);
            stale.push(if p.is_absolute() { p.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or(fp) } else { fp });
        }
    }
    (!stale.is_empty(), stale)
}

fn kind_rank(k: &str) -> i32 {
    match k { "arch" => 0, "command" => 1, "gotcha" => 2, _ => 3 }
}

pub fn kb_save(key: &str, summary: &str, topic: &str, kind: &str, files: &[String], tokens_burnt: i64, root: &str, scope: &str, host: &str) -> Result<String, String> {
    let sc = if scope == "global" { "global" } else { "repo" };
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let db = kb_path(&base, sc);
    ensure_db(&db)?;
    let norm_kind = if ["fact","arch","gotcha","command"].contains(&kind) { kind } else { "fact" };
    let norm_topic = if topic.trim().is_empty() { "general" } else { topic.trim() };
    let clean_sum: String = summary.split_whitespace().collect::<Vec<_>>().join(" ").chars().take(360).collect();
    let clean_key: String = key.trim().to_lowercase().chars().map(|c| if c.is_ascii_alphanumeric() || "._:-".contains(c) { c } else { '-' }).collect::<String>().trim_matches('-').to_string();
    let clean_key = if clean_key.is_empty() { "note".into() } else { clean_key };

    let mut rels = Vec::new();
    let mut fh_pairs = Vec::new();
    for sf in files {
        let ap = fs::canonicalize(sf).unwrap_or_else(|_| PathBuf::from(sf));
        let rel = if sc == "global" { ap.to_string_lossy().to_string() } else { ap.strip_prefix(&base).unwrap_or(&ap).to_string_lossy().replace('\\', "/") };
        rels.push(Val::Str(rel.clone()));
        if let Some(h) = file_hash(&base, &rel) { fh_pairs.push((rel, Val::Str(h))); }
    }
    let rels_json = json::stringify(&Val::Arr(rels));
    let mut fh_map = std::collections::BTreeMap::new();
    for (k, v) in fh_pairs { fh_map.insert(k, v); }
    let fh_json = json::stringify(&Val::Obj(fh_map));
    let origin = tokens_burnt.max(0);
    let now = now_iso();
    let htag = host_tag(host);
    let cur_tot: i64 = get_meta(&db, "total_origin_tokens_invested", "0").parse().unwrap_or(0);

    let ex = query_rows(&db, &format!("SELECT id, tokens_burnt_origin FROM entries WHERE key={};", sql_text(&clean_key)));
    if let Some(row) = ex.first() {
        let eid = row.str_or("id", "kb_001").to_string();
        let prev = row.i64_or("tokens_burnt_origin", 0);
        let new_orig = prev.max(origin);
        let sql = format!(
            "UPDATE entries SET topic={},kind={},summary={},source_files_json={},file_hashes_json={},updated_by_host={},updated_at={},scope={},tokens_burnt_origin={new_orig} WHERE key={}; INSERT OR REPLACE INTO meta(k,v) VALUES('total_origin_tokens_invested',{}); INSERT OR REPLACE INTO meta(k,v) VALUES('updated_at',{});",
            sql_text(norm_topic), sql_text(norm_kind), sql_text(&clean_sum), sql_text(&rels_json), sql_text(&fh_json),
            sql_text(&htag), sql_text(&now), sql_text(sc), sql_text(&clean_key), sql_text(&(cur_tot + (new_orig - prev)).to_string()), sql_text(&now)
        );
        run_sql(&db, &sql, false)?;
        Ok(format!("UPDATED [{sc}] {eid} ({clean_key}) -> {}", db.display()))
    } else {
        let cnt = query_rows(&db, "SELECT COUNT(*) AS c FROM entries;").first().map(|r| r.i64_or("c", 0)).unwrap_or(0);
        let eid = format!("{}_{:03}", if sc == "global" { "gkb" } else { "kb" }, cnt + 1);
        let sql = format!(
            "INSERT INTO entries(id,key,scope,topic,kind,summary,source_files_json,file_hashes_json,created_by_host,updated_by_host,updated_at,hits,tokens_burnt_origin,tokens_saved_total) VALUES({},{},{},{},{},{},{},{},{},{},{},0,{origin},0); INSERT OR REPLACE INTO meta(k,v) VALUES('total_origin_tokens_invested',{}); INSERT OR REPLACE INTO meta(k,v) VALUES('updated_at',{});",
            sql_text(&eid), sql_text(&clean_key), sql_text(sc), sql_text(norm_topic), sql_text(norm_kind), sql_text(&clean_sum),
            sql_text(&rels_json), sql_text(&fh_json), sql_text(&htag), sql_text(&htag), sql_text(&now), sql_text(&(cur_tot + origin).to_string()), sql_text(&now)
        );
        run_sql(&db, &sql, false)?;
        Ok(format!("SAVED [{sc}] {eid} ({clean_key}) -> {}", db.display()))
    }
}

pub fn kb_delete(key_or_id: &str, root: &str, scope: &str) -> bool {
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let scopes: Vec<&str> = match scope { "global" => vec!["global"], "both" => vec!["repo", "global"], _ => vec!["repo"] };
    let mut removed = false;
    for sc in scopes {
        let db = kb_path(&base, sc);
        if !db.exists() { continue; }
        let before = query_rows(&db, "SELECT id FROM entries;").len();
        let _ = run_sql(&db, &format!("DELETE FROM entries WHERE key={} OR id={};", sql_text(key_or_id), sql_text(key_or_id)), false);
        if query_rows(&db, "SELECT id FROM entries;").len() < before { removed = true; }
    }
    removed
}

pub fn kb_confirm(keep: bool, scope: &str, root: &str, host: &str) -> String {
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let sid = active_sid(host);
    let sc = if scope.is_empty() { "repo" } else { scope };
    if keep {
        for s in ["repo", "global"] {
            let db = kb_path(&base, s);
            if !db.exists() { continue; }
            let _ = run_sql(&db, &format!("INSERT OR REPLACE INTO session_confirmations(session_id,scope,decision,decided_at) VALUES({},{},'keep',{});", sql_text(&sid), sql_text(s), sql_text(&now_iso())), false);
        }
        return format!("CONFIRMED [KEEP | session={sid}]\n{}", kb_brief_opt(root, 1800, "both", host, false));
    }
    let targets: Vec<&str> = match sc { "global" => vec!["global"], "both" => vec!["repo", "global"], _ => vec!["repo"] };
    let mut deleted = 0usize;
    for s in targets {
        let db = kb_path(&base, s);
        if !db.exists() { continue; }
        deleted += query_rows(&db, "SELECT id FROM entries;").len();
        deleted += query_rows(&db, "SELECT COUNT(*) AS c FROM query_log;").first().map(|r| r.i64_or("c", 0).max(0) as usize).unwrap_or(0);
        let _ = run_sql(&db, &format!("DELETE FROM entries; DELETE FROM query_log; INSERT OR REPLACE INTO meta(k,v) VALUES('total_origin_tokens_invested','0'); INSERT OR REPLACE INTO meta(k,v) VALUES('total_carry_forward_tokens_saved','0'); INSERT OR REPLACE INTO session_confirmations(session_id,scope,decision,decided_at) VALUES({},{},'clean',{}); VACUUM;", sql_text(&sid), sql_text(s), sql_text(&now_iso())), false);
    }
    format!("CLEANED [session={sid} | scope={sc} | deleted={deleted} entries]")
}

fn format_items(base: &Path, items: &[(String, Val)]) -> (String, i64) {
    let mut lines = Vec::new();
    let mut origin = 0i64;
    for (sc, e) in items {
        let (is_stale, sf) = entry_status(base, e);
        let sc_tag = if sc == "global" { "[GLOBAL]" } else { "[REPO]" };
        let st_tag = if is_stale { format!("[STALE: {}]", sf.iter().take(2).cloned().collect::<Vec<_>>().join(", ")) } else { "[FRESH]".into() };
        lines.push(format!("- {sc_tag} {st_tag} ({}/{}) {}: {}", e.str_or("kind", "fact"), e.str_or("topic", "general"), e.str_or("key", ""), e.str_or("summary", "")));
        origin += e.i64_or("tokens_burnt_origin", 0);
    }
    (lines.join("\n"), origin)
}

pub fn kb_brief_opt(root: &str, max_chars: usize, scope: &str, host: &str, require_confirm: bool) -> String {
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let norm = if scope.is_empty() { "both" } else { scope };
    let sid = active_sid(host);
    let scopes: Vec<&str> = match norm { "repo" => vec!["repo"], "global" => vec!["global"], _ => vec!["repo", "global"] };
    let mut items = Vec::new();
    let (mut repo_cnt, mut glob_cnt, mut fresh, mut stale, mut total_saved) = (0usize, 0usize, 0usize, 0usize, 0i64);
    let mut unconfirmed = false;
    for sc in scopes {
        let db = kb_path(&base, sc);
        if !db.exists() { continue; }
        let rows = query_rows(&db, "SELECT * FROM entries;");
        if !rows.is_empty() && require_confirm {
            let dec = query_rows(&db, &format!("SELECT decision FROM session_confirmations WHERE session_id={};", sql_text(&sid)));
            if dec.is_empty() { unconfirmed = true; }
        }
        total_saved += get_meta(&db, "total_carry_forward_tokens_saved", "0").parse::<i64>().unwrap_or(0);
        for r in rows {
            if sc == "repo" { repo_cnt += 1; } else { glob_cnt += 1; }
            if entry_status(&base, &r).0 { stale += 1; } else { fresh += 1; }
            items.push((sc.to_string(), r));
        }
    }
    if require_confirm && unconfirmed && !items.is_empty() {
        return format!("[CONFIRM_REQUIRED | session={sid} | repo={repo_cnt} global={glob_cnt} notes (fresh={fresh} stale={stale})]\nSaved SQLite knowledge exists from previous sessions. Ask the user: 'Continue with saved knowledge?' Then call `kb_confirm(keep=true)` to load & reuse it, OR `kb_confirm(keep=false, scope=\"repo\")` to wipe the DB.");
    }
    let bname = base.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
    if items.is_empty() { return format!("No KB yet for {bname} (scope={norm}). Call `kb_save` once."); }
    items.sort_by_key(|(sc, e)| (if sc == "repo" { 0 } else { 1 }, kind_rank(e.str_or("kind", "fact")), -e.i64_or("hits", 0)));
    let mut chosen = Vec::new();
    let mut used = 0usize;
    for it in &items {
        let est = it.1.str_or("key", "").len() + it.1.str_or("summary", "").len() + 46;
        if !chosen.is_empty() && used + est > max_chars { break; }
        chosen.push(it.clone());
        used += est;
    }
    let (body, origin) = format_items(&base, &chosen);
    let saved = (origin - estimate_tokens(&body)).max(0);
    for (sc, e) in &chosen {
        let _ = run_sql(&kb_path(&base, sc), &format!("UPDATE entries SET hits=hits+1 WHERE key={};", sql_text(e.str_or("key", ""))), false);
    }
    let out = format!("[KB BRIEF ({norm}, sqlite): {bname} | {}/{} entries | fresh={fresh} stale={stale} | total_saved_all_sessions≈{} tok]\n{body}", chosen.len(), items.len(), total_saved + saved);
    record_telemetry("kb_brief", out.len().max((origin * 4) as usize), out.len(), host, &format!("sqlite-{norm}"), &bname);
    out
}

pub fn kb_recall(query: &str, topic: &str, kind: &str, max_items: usize, root: &str, scope: &str, host: &str) -> String {
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let norm = if scope.is_empty() { "both" } else { scope };
    let scopes: Vec<&str> = match norm { "repo" => vec!["repo"], "global" => vec!["global"], _ => vec!["repo", "global"] };
    let fts = query.split(|c: char| !c.is_alphanumeric()).filter(|s| !s.is_empty()).map(|t| format!("\"{t}\"")).collect::<Vec<_>>().join(" OR ");
    let mut picked = Vec::new();
    let mut total = 0usize;
    for sc in scopes {
        let db = kb_path(&base, sc);
        if !db.exists() { continue; }
        total += query_rows(&db, "SELECT id FROM entries;").len();
        let mut wh = String::new();
        if !topic.is_empty() { wh.push_str(&format!(" AND LOWER(e.topic)=LOWER({})", sql_text(topic))); }
        if !kind.is_empty() { wh.push_str(&format!(" AND LOWER(e.kind)=LOWER({})", sql_text(kind))); }
        let sql = if !fts.is_empty() {
            format!("SELECT e.* FROM entries_fts JOIN entries e ON e.rowid=entries_fts.rowid WHERE entries_fts MATCH {}{wh} ORDER BY bm25(entries_fts), e.hits DESC LIMIT {max_items};", sql_text(&fts))
        } else {
            format!("SELECT e.* FROM entries e WHERE 1=1{wh} ORDER BY e.hits DESC LIMIT {max_items};")
        };
        for r in query_rows(&db, &sql) { picked.push((sc.to_string(), r)); }
    }
    if total == 0 { return "Knowledge base empty. Save facts with kb_save.".into(); }
    if picked.is_empty() { return format!("No KB entries matched query='{query}'."); }
    picked.truncate(max_items);
    let (body, origin) = format_items(&base, &picked);
    let saved = (origin - estimate_tokens(&body)).max(0);
    let out = format!("[KB RECALL ({norm}): {}/{total} entries | origin_invested≈{origin} tok | carry_saved≈{saved} tok]\n{body}", picked.len());
    record_telemetry("kb_recall", out.len().max((origin * 4) as usize), out.len(), host, &format!("sqlite-{norm}"), query);
    out
}

pub fn kb_export(root: &str, scope: &str, _max_chars: usize, host: &str) -> String {
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let norm = if scope.is_empty() { "both" } else { scope };
    let mut items = Vec::new();
    for sc in match norm { "repo" => vec!["repo"], "global" => vec!["global"], _ => vec!["repo", "global"] } {
        let db = kb_path(&base, sc);
        if !db.exists() { continue; }
        for r in query_rows(&db, "SELECT * FROM entries;") { items.push((sc.to_string(), r)); }
    }
    let bname = base.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
    if items.is_empty() { return format!("No KB entries found for {bname} (scope={norm})."); }
    items.truncate(20);
    let (body, origin) = format_items(&base, &items);
    let card = format!("# brk-token-carry Knowledge Card — {bname} (scope={norm})\n> Paste once into ANY model.\n\n{body}\n");
    record_telemetry("kb_export", card.len().max((origin * 4) as usize), card.len(), host, &format!("sqlite-export-{norm}"), &bname);
    card
}
