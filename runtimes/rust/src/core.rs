use std::collections::{BTreeMap, HashSet};
use std::env;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::json::{self, Val};
use crate::sha256::sha256_hex12;

pub const VERSION: &str = "1.2.0";

const IGNORES: &[&str] = &[
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__",
    "dist", "build", "target", ".next", ".cache", "renders", "out", "coverage", ".brk-token-carry",
];
const CODE_EXTS: &[&str] = &["py", "ts", "tsx", "js", "jsx", "mjs", "java", "kt", "go", "rs", "c", "cpp", "h"];

pub fn state_dir() -> PathBuf {
    if let Ok(v) = env::var("BRK_TOKEN_CARRY_HOME") {
        if !v.trim().is_empty() { return PathBuf::from(v.trim()); }
    }
    let home = env::var("HOME").or_else(|_| env::var("USERPROFILE")).unwrap_or_else(|_| ".".into());
    PathBuf::from(home).join(".brk-token-carry")
}

pub fn now_iso() -> String {
    let secs = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs();
    format!("{secs}Z")
}

pub fn estimate_tokens(s: &str) -> i64 {
    if s.is_empty() { 0 } else { ((s.len() + 3) / 4).max(1) as i64 }
}

pub fn host_tag(explicit: &str) -> String {
    if !explicit.trim().is_empty() { return explicit.to_string(); }
    env::var("BRK_TOKEN_CARRY_HOST").ok().filter(|s| !s.trim().is_empty()).unwrap_or_else(|| "rust-cli".into())
}

pub fn record_telemetry(tool: &str, raw_chars: usize, sent_chars: usize, host: &str, route: &str, note: &str) {
    let dir = state_dir();
    let _ = fs::create_dir_all(&dir);
    let raw_tok = ((raw_chars + 3) / 4) as i64;
    let sent_tok = ((sent_chars + 3) / 4) as i64;
    let saved = (raw_tok - sent_tok).max(0);
    let mut pairs = vec![
        ("ts", Val::Str(now_iso())),
        ("host", Val::Str(host_tag(host))),
        ("tool", Val::Str(tool.into())),
        ("route", Val::Str(route.into())),
        ("raw_chars", Val::Num(raw_chars as f64)),
        ("sent_chars", Val::Num(sent_chars as f64)),
        ("raw_est_tokens", Val::Num(raw_tok as f64)),
        ("sent_est_tokens", Val::Num(sent_tok as f64)),
        ("saved_est_tokens", Val::Num(saved as f64)),
    ];
    if !note.is_empty() {
        let trunc: String = note.chars().take(120).collect();
        pairs.push(("note", Val::Str(trunc)));
    }
    let line = json::stringify(&json::obj(pairs)) + "\n";
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(dir.join("telemetry.jsonl")) {
        let _ = f.write_all(line.as_bytes());
    }
}

pub fn stats_summary(as_json: bool) -> String {
    let tf = state_dir().join("telemetry.jsonl");
    let mut calls = 0i64;
    let mut raw = 0i64;
    let mut sent = 0i64;
    let mut saved = 0i64;
    let mut by_host: BTreeMap<String, [i64; 4]> = BTreeMap::new();
    let mut by_tool: BTreeMap<String, [i64; 4]> = BTreeMap::new();

    if let Ok(text) = fs::read_to_string(tf) {
        for ln in text.lines() {
            let t = ln.trim();
            if t.is_empty() { continue; }
            if let Ok(v) = json::parse(t) {
                let r = v.i64_or("raw_est_tokens", 0);
                let s = v.i64_or("sent_est_tokens", 0);
                let sv = v.i64_or("saved_est_tokens", 0);
                let h = v.str_or("host", "unknown").to_string();
                let tl = v.str_or("tool", "unknown").to_string();
                calls += 1; raw += r; sent += s; saved += sv;
                let hb = by_host.entry(h).or_insert([0; 4]);
                hb[0] += 1; hb[1] += r; hb[2] += s; hb[3] += sv;
                let tb = by_tool.entry(tl).or_insert([0; 4]);
                tb[0] += 1; tb[1] += r; tb[2] += s; tb[3] += sv;
            }
        }
    }
    let pct = if raw > 0 { ((saved as f64) * 1000.0 / (raw as f64)).round() / 10.0 } else { 0.0 };
    if as_json {
        let mut bh = BTreeMap::new();
        for (k, v) in by_host {
            bh.insert(k, json::obj(vec![("calls", Val::Num(v[0] as f64)), ("raw", Val::Num(v[1] as f64)), ("sent", Val::Num(v[2] as f64)), ("saved", Val::Num(v[3] as f64))]));
        }
        let mut bt = BTreeMap::new();
        for (k, v) in by_tool {
            bt.insert(k, json::obj(vec![("calls", Val::Num(v[0] as f64)), ("raw", Val::Num(v[1] as f64)), ("sent", Val::Num(v[2] as f64)), ("saved", Val::Num(v[3] as f64))]));
        }
        return json::stringify_pretty(&json::obj(vec![
            ("calls", Val::Num(calls as f64)), ("raw_est_tokens", Val::Num(raw as f64)),
            ("sent_est_tokens", Val::Num(sent as f64)), ("saved_est_tokens", Val::Num(saved as f64)),
            ("pct_saved", Val::Num(pct)), ("by_host", Val::Obj(bh)), ("by_tool", Val::Obj(bt)),
        ]));
    }
    if calls == 0 { return "No telemetry recorded yet. Run `brk-token-carry run -- <cmd>` or call an MCP tool.".into(); }
    let mut out = format!(
        "brk-token-carry Telemetry Summary (est. ~4 chars/token)\n{}\nTotal Calls : {calls}\nRaw Tokens  : {raw}\nSent Tokens : {sent}\nSaved Tokens: {saved} ({pct:.1}%)\n\nBy Tool:\n",
        "=".repeat(54)
    );
    for (k, v) in by_tool {
        let p = if v[1] > 0 { (v[3] as f64) * 100.0 / (v[1] as f64) } else { 0.0 };
        out.push_str(&format!("  - {k:<18} calls={:<4} raw={:>7} sent={:>7} saved={:>7} ({p:.1}%)\n", v[0], v[1], v[2], v[3]));
    }
    out.push_str("\nBy Host:\n");
    for (k, v) in by_host {
        let p = if v[1] > 0 { (v[3] as f64) * 100.0 / (v[1] as f64) } else { 0.0 };
        out.push_str(&format!("  - {k:<18} calls={:<4} saved={:>7} ({p:.1}%)\n", v[0], v[3]));
    }
    out.trim_end().to_string()
}

fn strip_ansi(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut chars = s.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\x1b' && chars.peek() == Some(&'[') {
            chars.next();
            while let Some(nc) = chars.next() {
                if nc.is_ascii_alphabetic() { break; }
            }
        } else {
            out.push(c);
        }
    }
    out
}

fn is_noise(line: &str) -> bool {
    let t = line.trim_start();
    t.starts_with("frame=") || t.starts_with("Downloading") || t.starts_with("Progress")
        || t.starts_with("Extracting") || t.starts_with("Building ")
        || t.starts_with("at java.base/") || t.starts_with("at jdk.internal.")
        || t.starts_with("at org.springframework.aop.") || t.starts_with("at org.apache.catalina.")
}

fn is_err_line(line: &str) -> bool {
    let l = line.to_lowercase();
    ["error", "exception", "failed", "failure", "fatal", "panic", "caused by:", "traceback", "[error]", "[warning]", "warning:", "warn ", "not found", "cannot find"]
        .iter().any(|k| l.contains(k))
}

pub fn compact_text(raw: &str, max_errors: usize, tail_lines: usize, max_chars: usize) -> String {
    let cleaned = strip_ansi(raw).replace('\r', "\n");
    let raw_lines: Vec<&str> = cleaned.split('\n').collect();
    let mut lines: Vec<String> = Vec::new();
    let mut prev = String::new();
    let mut dup = 0usize;
    let mut noise = 0usize;
    for ln in &raw_lines {
        if ln.trim().is_empty() { continue; }
        if is_noise(ln) { noise += 1; continue; }
        if *ln == prev { dup += 1; continue; }
        if dup > 0 { lines.push(format!("  ... (repeated {dup} more time(s))")); dup = 0; }
        prev = (*ln).to_string();
        lines.push((*ln).to_string());
    }
    if dup > 0 { lines.push(format!("  ... (repeated {dup} more time(s))")); }

    let mut seen = HashSet::new();
    let mut errs = Vec::new();
    for ln in &lines {
        if is_err_line(ln) {
            let s: String = ln.chars().take(240).collect();
            if seen.insert(s.clone()) {
                errs.push(s);
                if errs.len() >= max_errors { break; }
            }
        }
    }
    let mut out = format!("[lines={} filtered_noise={noise}]\n", raw_lines.len());
    if !errs.is_empty() {
        out.push_str("ERRORS/WARNINGS:\n");
        for e in errs { out.push_str(&format!("  {e}\n")); }
    }
    out.push_str("TAIL:\n");
    let start = lines.len().saturating_sub(tail_lines.max(1));
    for ln in &lines[start..] {
        let s: String = ln.chars().take(220).collect();
        out.push_str(&format!("  {s}\n"));
    }
    let mut trimmed = out.trim_end().to_string();
    if trimmed.len() > max_chars {
        trimmed.truncate(max_chars);
        trimmed.push_str("\n... [truncated]");
    }
    trimmed
}

pub fn run_compact(argv: &[String], cwd: &str, max_errors: usize, tail_lines: usize, host: &str) -> Result<(i32, String), String> {
    if argv.is_empty() { return Err("empty command".into()); }
    let mut cmd = if argv.len() == 1 {
        if cfg!(windows) {
            let mut c = Command::new("cmd.exe"); c.args(["/c", &argv[0]]); c
        } else {
            let mut c = Command::new("/bin/sh"); c.args(["-c", &argv[0]]); c
        }
    } else {
        let mut c = Command::new(&argv[0]); c.args(&argv[1..]); c
    };
    if !cwd.is_empty() { cmd.current_dir(cwd); }
    let output = cmd.output().map_err(|e| format!("exec failed: {e}"))?;
    let code = output.status.code().unwrap_or(1);
    let mut raw = String::from_utf8_lossy(&output.stdout).into_owned();
    raw.push_str(&String::from_utf8_lossy(&output.stderr));

    let log_dir = state_dir().join("logs");
    let _ = fs::create_dir_all(&log_dir);
    let ms = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis();
    let log_path = log_dir.join(format!("cmd_{ms}.log"));
    let _ = fs::write(&log_path, &raw);
    let compact = compact_text(&raw, max_errors, tail_lines, 3200);
    let res = format!("[exit={code} | raw_log={}]\n{compact}", log_path.display());
    record_telemetry("run_compact", raw.len(), res.len(), host, "rust-exec", &argv.join(" "));
    Ok((code, res))
}

fn first_ident(s: &str) -> Option<&str> {
    let end = s.find(|c: char| !(c.is_ascii_alphanumeric() || c == '_')).unwrap_or(s.len());
    if end == 0 { None } else { Some(&s[..end]) }
}

fn extract_symbols(text: &str, ext: &str) -> Vec<String> {
    let mut out = Vec::new();
    for (i, line) in text.lines().enumerate() {
        let ln = i + 1;
        let t = line.trim_start();
        let sym: Option<String> = match ext {
            "py" => t.strip_prefix("async ").unwrap_or(t)
                .strip_prefix("class ").or_else(|| t.strip_prefix("async ").unwrap_or(t).strip_prefix("def "))
                .and_then(first_ident).map(|n| n.to_string()),
            "rs" => {
                let s = t.strip_prefix("pub(crate) ").or_else(|| t.strip_prefix("pub ")).unwrap_or(t);
                let s = s.strip_prefix("async ").unwrap_or(s);
                ["fn ", "struct ", "enum ", "trait ", "impl "].iter().find_map(|kw| s.strip_prefix(kw)).and_then(first_ident).map(|n| n.to_string())
            }
            "go" => {
                if let Some(rest) = t.strip_prefix("func ") {
                    let after_recv = if rest.starts_with('(') { rest.split_once(')').map(|(_, r)| r.trim_start()).unwrap_or(rest) } else { rest };
                    first_ident(after_recv).map(|n| n.to_string())
                } else {
                    t.strip_prefix("type ").and_then(first_ident).map(|n| n.to_string())
                }
            }
            "java" => {
                if t.starts_with('@') {
                    let anns = ["@RestController","@Controller","@Service","@Repository","@Component","@GetMapping","@PostMapping","@PutMapping","@DeleteMapping","@RequestMapping","@SpringBootApplication"];
                    anns.iter().find(|a| t.starts_with(**a)).map(|_| t.to_string())
                } else {
                    let words: Vec<&str> = t.split_whitespace().collect();
                    let kw = ["class", "interface", "enum", "record"];
                    words.iter().position(|w| kw.contains(w))
                        .and_then(|idx| words.get(idx + 1))
                        .and_then(|tok| first_ident(tok))
                        .map(|n| n.to_string())
                        .or_else(|| {
                            if (t.starts_with("public ") || t.starts_with("protected ") || t.starts_with("private ")) && t.contains('(') && !t.contains(';') {
                                t.split_once('(').and_then(|(lhs, _)| lhs.split_whitespace().last()).and_then(first_ident).map(|n| format!("{n}()"))
                            } else { None }
                        })
                }
            }
            "kt" => ["class ", "interface ", "object ", "fun "].iter().find_map(|kw| t.find(kw).and_then(|p| first_ident(&t[p + kw.len()..]))).map(|n| n.to_string()),
            _ => {
                let s = t.strip_prefix("export ").unwrap_or(t);
                let s = s.strip_prefix("default ").unwrap_or(s);
                let s = s.strip_prefix("async ").unwrap_or(s);
                ["class ", "function ", "interface ", "type ", "struct ", "enum "].iter().find_map(|kw| s.strip_prefix(kw)).and_then(first_ident).map(|n| n.to_string())
            }
        };
        if let Some(name) = sym {
            if !["if","for","while","switch","catch","return","new","try","else"].contains(&name.as_str()) {
                out.push(format!("L{ln} {name}"));
            }
        }
    }
    out
}

fn collect_files(dir: &Path, out: &mut Vec<PathBuf>) {
    let entries = match fs::read_dir(dir) { Ok(e) => e, Err(_) => return };
    for e in entries.flatten() {
        let p = e.path();
        let name = e.file_name().to_string_lossy().to_string();
        if p.is_dir() {
            if IGNORES.contains(&name.as_str()) || name.starts_with('.') { continue; }
            collect_files(&p, out);
        } else if let Some(ext) = p.extension().and_then(|x| x.to_str()) {
            if CODE_EXTS.contains(&ext.to_lowercase().as_str()) { out.push(p); }
        }
    }
}

pub fn build_repo_map(root: &str, max_files: usize, host: &str) -> String {
    let base = fs::canonicalize(if root.is_empty() { "." } else { root }).unwrap_or_else(|_| PathBuf::from(root));
    let mut files = Vec::new();
    collect_files(&base, &mut files);
    files.sort();
    let mut raw_chars = 0usize;
    let mut lines = Vec::new();
    for (i, f) in files.iter().enumerate() {
        if i >= max_files { lines.push(format!("... [capped at {max_files} files]")); break; }
        let text = match fs::read_to_string(f) { Ok(t) => t, Err(_) => continue };
        raw_chars += text.len();
        let ext = f.extension().and_then(|x| x.to_str()).unwrap_or("").to_lowercase();
        let syms = extract_symbols(&text, &ext);
        let rel = f.strip_prefix(&base).unwrap_or(f).to_string_lossy().replace('\\', "/");
        let lcnt = text.split('\n').count();
        if syms.is_empty() {
            lines.push(format!("{rel} ({lcnt}L)"));
        } else {
            let extra = if syms.len() > 20 { format!("; +{} more", syms.len() - 20) } else { String::new() };
            let shown: Vec<&str> = syms.iter().take(20).map(|s| s.as_str()).collect();
            lines.push(format!("{rel} ({lcnt}L): {}{extra}", shown.join("; ")));
        }
    }
    let res = if lines.is_empty() { format!("No matching source files found under {}", base.display()) } else { lines.join("\n") };
    let note = base.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
    record_telemetry("repo_map", raw_chars, res.len(), host, "rust-map", &note);
    res
}

pub fn read_slice(path_str: &str, start_line: usize, end_line: usize, force: bool, host: &str) -> Result<String, String> {
    let p = fs::canonicalize(path_str).unwrap_or_else(|_| PathBuf::from(path_str));
    let text = fs::read_to_string(&p).map_err(|e| format!("read failed: {e}"))?;
    let lines: Vec<&str> = text.split('\n').collect();
    if lines.is_empty() { return Ok(String::new()); }
    let s = start_line.max(1).min(lines.len());
    let e = end_line.max(s).min(lines.len());
    let body = (s..=e).map(|i| format!("{i}: {}", lines[i - 1])).collect::<Vec<_>>().join("\n");
    let digest = sha256_hex12(body.as_bytes());
    let key = format!("{}:{s}-{e}", p.display());
    let cf = state_dir().join("slice_cache.json");
    let mut cache = fs::read_to_string(&cf).ok().and_then(|t| json::parse(&t).ok()).and_then(|v| v.as_obj().cloned()).unwrap_or_default();
    let fname = p.file_name().map(|x| x.to_string_lossy().to_string()).unwrap_or_default();
    if !force && cache.get(&key).and_then(|v| v.as_str()) == Some(digest.as_str()) {
        let msg = format!("UNCHANGED (cached sha256={digest}) {fname}:{s}-{e} — reuse earlier context or pass force=true.");
        record_telemetry("read_slice", text.len().max(body.len()), msg.len(), host, "slice-cache", &fname);
        return Ok(msg);
    }
    cache.insert(key, Val::Str(digest.clone()));
    let _ = fs::create_dir_all(state_dir());
    let _ = fs::write(&cf, json::stringify_pretty(&Val::Obj(cache)) + "\n");
    let out = format!("[{fname} L{s}-L{e}/{} sha256={digest}]\n{body}", lines.len());
    record_telemetry("read_slice", text.len(), out.len(), host, "slice-read", &fname);
    Ok(out)
}
