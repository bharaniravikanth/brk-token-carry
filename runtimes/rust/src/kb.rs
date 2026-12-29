use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};

use crate::core::{estimate_tokens, host_tag, now_iso, record_telemetry, state_dir};
use crate::json::{self, Val};
use crate::sha256::sha256_hex12;

fn kb_path(base: &Path, scope: &str) -> PathBuf {
    if scope == "global" { state_dir().join("global_kb.json") } else { base.join(".brk-token-carry").join("kb.json") }
}

fn empty_kb(label: &str, scope: &str) -> Val {
    json::obj(vec![
        ("schema_version", Val::Num(2.0)),
        ("scope", Val::Str(scope.into())),
        ("project", Val::Str(label.into())),
        ("updated_at", Val::Str(now_iso())),
        ("total_origin_tokens_invested", Val::Num(0.0)),
        ("total_carry_forward_tokens_saved", Val::Num(0.0)),
        ("entries", Val::Arr(vec![])),
    ])
}

fn load_kb(base: &Path, scope: &str) -> Val {
    let sc = if scope == "global" { "global" } else { "repo" };
    let label = if sc == "global" { "GLOBAL".to_string() } else { base.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_else(|| "repo".into()) };
    let p = kb_path(base, sc);
    fs::read_to_string(p).ok().and_then(|t| json::parse(&t).ok()).filter(|v| v.get("entries").is_some()).unwrap_or_else(|| empty_kb(&label, sc))
}

fn save_kb(mut data: Val, base: &Path, scope: &str) -> Result<PathBuf, String> {
    let sc = if scope == "global" { "global" } else { "repo" };
    let kp = kb_path(base, sc);
    if let Some(par) = kp.parent() { fs::create_dir_all(par).map_err(|e| e.to_string())?; }
    if let Some(m) = data.as_obj_mut() {
        m.insert("scope".into(), Val::Str(sc.into()));
        m.insert("updated_at".into(), Val::Str(now_iso()));
    }
    fs::write(&kp, json::stringify_pretty(&data) + "\n").map_err(|e| e.to_string())?;
    Ok(kp)
}

fn file_hash(base: &Path, f: &str) -> Option<String> {
    let p = Path::new(f);
    let target = if p.is_absolute() { p.to_path_buf() } else { base.join(p) };
    fs::read(target).ok().map(|b| sha256_hex12(&b))
}

fn entry_status(base: &Path, e: &Val) -> (bool, Vec<String>) {
    let Some(fh) = e.get("file_hashes").and_then(|v| v.as_obj()) else { return (false, vec![]); };
    if fh.is_empty() { return (false, vec![]); }
    let mut stale = Vec::new();
    for (fp, old_v) in fh {
        if file_hash(base, fp).as_deref() != old_v.as_str() {
            let p = Path::new(fp);
            let show = if p.is_absolute() { p.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_else(|| fp.clone()) } else { fp.clone() };
            stale.push(show);
        }
    }
    (!stale.is_empty(), stale)
}

pub fn kb_save(key: &str, summary: &str, topic: &str, kind: &str, files: &[String], tokens_burnt: i64, root: &str, scope: &str, host: &str) -> Result<String, String> {
    let sc = if scope == "global" { "global" } else { "repo" };
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let norm_kind = if ["fact","arch","gotcha","command"].contains(&kind) { kind } else { "fact" };
    let norm_topic = if topic.trim().is_empty() { "general" } else { topic.trim() };
    let clean_sum: String = summary.split_whitespace().collect::<Vec<_>>().join(" ").chars().take(360).collect();
    let clean_key: String = key.trim().to_lowercase().chars().map(|c| if c.is_ascii_alphanumeric() || "._:-".contains(c) { c } else { '-' }).collect::<String>().trim_matches('-').to_string();
    let clean_key = if clean_key.is_empty() { "note".into() } else { clean_key };

    let mut rels = Vec::new();
    let mut fhashes = BTreeMap::new();
    for sf in files {
        let ap = fs::canonicalize(sf).unwrap_or_else(|_| PathBuf::from(sf));
        let rel = if sc == "global" { ap.to_string_lossy().to_string() } else { ap.strip_prefix(&base).unwrap_or(&ap).to_string_lossy().replace('\\', "/") };
        rels.push(Val::Str(rel.clone()));
        if let Some(h) = file_hash(&base, &rel) { fhashes.insert(rel, Val::Str(h)); }
    }

    let mut data = load_kb(&base, sc);
    let origin = tokens_burnt.max(0);
    let (action, eid) = {
        let m = data.as_obj_mut().unwrap();
        let total_orig = m.get("total_origin_tokens_invested").and_then(|v| v.as_f64()).unwrap_or(0.0) as i64;
        let entries = m.get_mut("entries").and_then(|v| if let Val::Arr(a) = v { Some(a) } else { None }).unwrap();
        if let Some(pos) = entries.iter().position(|e| e.get("key").and_then(|v| v.as_str()) == Some(&clean_key)) {
            let em = entries[pos].as_obj_mut().unwrap();
            let prev = em.get("tokens_burnt_origin").and_then(|v| v.as_f64()).unwrap_or(0.0) as i64;
            em.insert("topic".into(), Val::Str(norm_topic.into()));
            em.insert("kind".into(), Val::Str(norm_kind.into()));
            em.insert("summary".into(), Val::Str(clean_sum));
            em.insert("source_files".into(), Val::Arr(rels));
            em.insert("file_hashes".into(), Val::Obj(fhashes));
            em.insert("scope".into(), Val::Str(sc.into()));
            em.insert("updated_at".into(), Val::Str(now_iso()));
            em.insert("updated_by_host".into(), Val::Str(host_tag(host)));
            if origin > prev { em.insert("tokens_burnt_origin".into(), Val::Num(origin as f64)); }
            let id = em.get("id").and_then(|v| v.as_str()).unwrap_or("kb").to_string();
            if origin > prev { m.insert("total_origin_tokens_invested".into(), Val::Num((total_orig + origin - prev) as f64)); }
            ("UPDATED", id)
        } else {
            let id = format!("{}_{:03}", if sc == "global" { "gkb" } else { "kb" }, entries.len() + 1);
            entries.push(json::obj(vec![
                ("id", Val::Str(id.clone())), ("key", Val::Str(clean_key.clone())), ("scope", Val::Str(sc.into())),
                ("topic", Val::Str(norm_topic.into())), ("kind", Val::Str(norm_kind.into())), ("summary", Val::Str(clean_sum)),
                ("source_files", Val::Arr(rels)), ("file_hashes", Val::Obj(fhashes)), ("created_by_host", Val::Str(host_tag(host))),
                ("updated_at", Val::Str(now_iso())), ("hits", Val::Num(0.0)), ("tokens_burnt_origin", Val::Num(origin as f64)),
                ("tokens_saved_total", Val::Num(0.0)),
            ]));
            m.insert("total_origin_tokens_invested".into(), Val::Num((total_orig + origin) as f64));
            ("SAVED", id)
        }
    };
    let kp = save_kb(data, &base, sc)?;
    Ok(format!("{action} [{sc}] {eid} ({clean_key}) -> {}", kp.display()))
}

pub fn kb_delete(key_or_id: &str, root: &str, scope: &str) -> bool {
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let scopes: Vec<&str> = match scope { "global" => vec!["global"], "both" => vec!["repo", "global"], _ => vec!["repo"] };
    let mut removed = false;
    for sc in scopes {
        let mut data = load_kb(&base, sc);
        let changed = {
            let entries = data.as_obj_mut().unwrap().get_mut("entries").and_then(|v| if let Val::Arr(a) = v { Some(a) } else { None }).unwrap();
            let before = entries.len();
            entries.retain(|e| e.str_or("key", "") != key_or_id && e.str_or("id", "") != key_or_id);
            entries.len() < before
        };
        if changed { let _ = save_kb(data, &base, sc); removed = true; }
    }
    removed
}

fn kind_rank(k: &str) -> i32 {
    match k { "arch" => 0, "command" => 1, "gotcha" => 2, _ => 3 }
}

fn load_scoped(base: &Path, scope: &str) -> (Vec<(String, Val)>, BTreeMap<String, Val>) {
    let list: Vec<&str> = match scope { "repo" => vec!["repo"], "global" => vec!["global"], _ => vec!["repo", "global"] };
    let mut stores = BTreeMap::new();
    let mut items = Vec::new();
    for sc in list {
        let d = load_kb(base, sc);
        if let Some(arr) = d.get("entries").and_then(|v| v.as_arr()) {
            for e in arr { items.push((sc.to_string(), e.clone())); }
        }
        stores.insert(sc.to_string(), d);
    }
    (items, stores)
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

pub fn kb_brief(root: &str, max_chars: usize, scope: &str, host: &str) -> String {
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let norm = if scope.is_empty() { "both" } else { scope };
    let (mut items, mut stores) = load_scoped(&base, norm);
    let bname = base.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
    if items.is_empty() { return format!("No KB yet for {bname} (scope={norm}). Call `kb_save` once to persist understanding."); }

    items.sort_by_key(|(sc, e)| (if sc == "repo" { 0 } else { 1 }, kind_rank(e.str_or("kind", "fact")), -e.i64_or("hits", 0)));
    let mut chosen = Vec::new();
    let mut used = 0usize;
    let mut fresh = 0usize;
    let mut stale = 0usize;
    for it in &items {
        let est = it.1.str_or("key", "").len() + it.1.str_or("summary", "").len() + 46;
        if !chosen.is_empty() && used + est > max_chars { break; }
        if entry_status(&base, &it.1).0 { stale += 1; } else { fresh += 1; }
        chosen.push(it.clone());
        used += est;
    }
    let (body, origin) = format_items(&base, &chosen);
    let sent_tok = estimate_tokens(&body);
    let saved = (origin - sent_tok).max(0);
    let mut dirty = HashSet::new();
    for (sc, e) in &chosen {
        let key = e.str_or("key", "").to_string();
        if let Some(d) = stores.get_mut(sc) {
            if let Some(Val::Arr(arr)) = d.as_obj_mut().and_then(|m| m.get_mut("entries")) {
                if let Some(item) = arr.iter_mut().find(|x| x.str_or("key", "") == key) {
                    let h = item.i64_or("hits", 0) + 1;
                    item.as_obj_mut().unwrap().insert("hits".into(), Val::Num(h as f64));
                }
            }
        }
        dirty.insert(sc.clone());
    }
    let mut total_all = 0i64;
    for sc in &dirty {
        let sc_orig: i64 = chosen.iter().filter(|(s, _)| s == sc).map(|(_, e)| e.i64_or("tokens_burnt_origin", 0)).sum();
        if let Some(d) = stores.get_mut(sc) {
            if origin > 0 {
                let prev = d.i64_or("total_carry_forward_tokens_saved", 0);
                let add = ((saved as f64) * (sc_orig as f64) / (origin as f64)).round() as i64;
                d.as_obj_mut().unwrap().insert("total_carry_forward_tokens_saved".into(), Val::Num((prev + add) as f64));
            }
            let _ = save_kb(d.clone(), &base, sc);
        }
    }
    for d in stores.values() { total_all += d.i64_or("total_carry_forward_tokens_saved", 0); }
    let out = format!("[KB BRIEF ({norm}): {bname} | {}/{} entries | fresh={fresh} stale={stale} | total_saved_all_sessions≈{total_all} tok]\n{body}", chosen.len(), items.len());
    record_telemetry("kb_brief", out.len().max((origin * 4) as usize), out.len(), host, &format!("kb-{norm}"), &bname);
    out
}

pub fn kb_recall(query: &str, topic: &str, kind: &str, max_items: usize, root: &str, scope: &str, host: &str) -> String {
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let norm = if scope.is_empty() { "both" } else { scope };
    let (items, _) = load_scoped(&base, norm);
    if items.is_empty() { return "Knowledge base empty. Save facts with kb_save.".into(); }
    let terms: Vec<String> = query.to_lowercase().split(|c: char| !c.is_alphanumeric()).filter(|s| !s.is_empty()).map(|s| s.to_string()).collect();
    let mut scored = Vec::new();
    for it in &items {
        if !topic.is_empty() && !it.1.str_or("topic", "").eq_ignore_ascii_case(topic) { continue; }
        if !kind.is_empty() && !it.1.str_or("kind", "").eq_ignore_ascii_case(kind) { continue; }
        let key = it.1.str_or("key", "").to_lowercase();
        let hay = format!("{key} {} {}", it.1.str_or("topic", ""), it.1.str_or("summary", "")).to_lowercase();
        let sc: i32 = if terms.is_empty() { 1 } else { terms.iter().map(|t| if key.contains(t) { 2 } else if hay.contains(t) { 1 } else { 0 }).sum() };
        if sc > 0 { scored.push((sc, it.clone())); }
    }
    scored.sort_by(|a, b| b.0.cmp(&a.0));
    let picked: Vec<(String, Val)> = scored.into_iter().take(max_items).map(|(_, x)| x).collect();
    if picked.is_empty() { return format!("No KB entries matched query='{query}'."); }
    let (body, origin) = format_items(&base, &picked);
    let saved = (origin - estimate_tokens(&body)).max(0);
    let out = format!("[KB RECALL ({norm}): {}/{} entries | origin_invested≈{origin} tok | carry_saved≈{saved} tok]\n{body}", picked.len(), items.len());
    record_telemetry("kb_recall", out.len().max((origin * 4) as usize), out.len(), host, &format!("kb-{norm}"), query);
    out
}

pub fn kb_export(root: &str, scope: &str, max_chars: usize, host: &str) -> String {
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let norm = if scope.is_empty() { "both" } else { scope };
    let (mut items, _) = load_scoped(&base, norm);
    let bname = base.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
    if items.is_empty() { return format!("No KB entries found for {bname} (scope={norm})."); }
    items.sort_by_key(|(sc, e)| (if sc == "repo" { 0 } else { 1 }, kind_rank(e.str_or("kind", "fact"))));
    let mut picked = Vec::new();
    let mut used = 0usize;
    for it in items {
        let est = it.1.str_or("key", "").len() + it.1.str_or("summary", "").len() + 48;
        if !picked.is_empty() && used + est > max_chars { break; }
        picked.push(it);
        used += est;
    }
    let (body, origin) = format_items(&base, &picked);
    let card = format!("# brk-token-carry Knowledge Card — {bname} (scope={norm})\n> Paste once into ANY model (Claude, Gemini, Copilot, Kiro, ChatGPT, Ollama).\n\n{body}\n");
    record_telemetry("kb_export", card.len().max((origin * 4) as usize), card.len(), host, &format!("kb-export-{norm}"), &bname);
    card
}
