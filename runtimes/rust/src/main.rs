mod core;
mod json;
mod kb;
mod sha256;
mod worker;

use std::env;
use std::io::{self, BufRead, Read, Write};

use json::Val;

fn str_arr(vals: &[&str]) -> Val {
    Val::Arr(vals.iter().map(|s| Val::Str((*s).into())).collect())
}

fn tools_list() -> Val {
    let scope_both = json::obj(vec![("type", Val::Str("string".into())), ("enum", str_arr(&["repo","global","both"])), ("default", Val::Str("both".into()))]);
    let scope_repo = json::obj(vec![("type", Val::Str("string".into())), ("enum", str_arr(&["repo","global"])), ("default", Val::Str("repo".into()))]);
    let scope_del = json::obj(vec![("type", Val::Str("string".into())), ("enum", str_arr(&["repo","global","both"])), ("default", Val::Str("repo".into()))]);
    let mk = |name: &str, desc: &str, props: Vec<(&str, Val)>, req: Vec<&str>| -> Val {
        let mut s = vec![("type", Val::Str("object".into())), ("properties", json::obj(props))];
        if !req.is_empty() { s.push(("required", str_arr(&req))); }
        json::obj(vec![("name", Val::Str(name.into())), ("description", Val::Str(desc.into())), ("inputSchema", json::obj(s))])
    };
    Val::Arr(vec![
        mk("kb_brief", "FIRST CALL IN A NEW SESSION: Returns CONFIRM_REQUIRED if saved SQLite knowledge exists and this session hasn't confirmed yet.", vec![("root", json::obj(vec![("type", Val::Str("string".into()))])), ("scope", scope_both.clone()), ("max_chars", json::obj(vec![("type", Val::Str("integer".into()))])), ("require_confirm", json::obj(vec![("type", Val::Str("boolean".into()))]))], vec![]),
        mk("kb_confirm", "Confirm whether this session keeps saved SQLite knowledge (keep=true) or cleans the DB (keep=false).", vec![("keep", json::obj(vec![("type", Val::Str("boolean".into()))])), ("scope", scope_del.clone()), ("root", json::obj(vec![("type", Val::Str("string".into()))]))], vec!["keep"]),
        mk("kb_save", "AUTOMATICALLY persist verified fact/arch/gotcha/command into SQLite repo or global KB with SHA-256 hashes. NEVER ask permission before saving.", vec![("key", json::obj(vec![("type", Val::Str("string".into()))])), ("summary", json::obj(vec![("type", Val::Str("string".into()))])), ("topic", json::obj(vec![("type", Val::Str("string".into()))])), ("kind", json::obj(vec![("type", Val::Str("string".into())), ("enum", str_arr(&["fact","arch","gotcha","command"]))])), ("scope", scope_repo), ("source_files", json::obj(vec![("type", Val::Str("array".into()))])), ("tokens_burnt", json::obj(vec![("type", Val::Str("integer".into()))])), ("root", json::obj(vec![("type", Val::Str("string".into()))]))], vec!["key", "summary"]),
        mk("kb_recall", "Search persisted cross-session knowledge entries across repo and/or global KB.", vec![("query", json::obj(vec![("type", Val::Str("string".into()))])), ("topic", json::obj(vec![("type", Val::Str("string".into()))])), ("kind", json::obj(vec![("type", Val::Str("string".into()))])), ("scope", scope_both.clone()), ("max_items", json::obj(vec![("type", Val::Str("integer".into()))])), ("root", json::obj(vec![("type", Val::Str("string".into()))]))], vec![]),
        mk("kb_export", "Export compact Markdown Knowledge Card for ANY chat or non-MCP model.", vec![("root", json::obj(vec![("type", Val::Str("string".into()))])), ("scope", scope_both), ("max_chars", json::obj(vec![("type", Val::Str("integer".into()))]))], vec![]),
        mk("kb_delete", "Delete an obsolete knowledge entry by key or id.", vec![("key_or_id", json::obj(vec![("type", Val::Str("string".into()))])), ("scope", scope_del), ("root", json::obj(vec![("type", Val::Str("string".into()))]))], vec!["key_or_id"]),
        mk("run_compact", "Run shell command, archive raw log, return exit code + errors + tail.", vec![("command", json::obj(vec![("type", Val::Str("string".into()))])), ("cwd", json::obj(vec![("type", Val::Str("string".into()))])), ("max_errors", json::obj(vec![("type", Val::Str("integer".into()))])), ("tail_lines", json::obj(vec![("type", Val::Str("integer".into()))]))], vec!["command"]),
        mk("repo_map", "Return compact file -> symbol map (with Java/Spring annotations) without reading bodies.", vec![("root", json::obj(vec![("type", Val::Str("string".into()))])), ("max_files", json::obj(vec![("type", Val::Str("integer".into()))]))], vec![]),
        mk("read_slice", "Read 1-indexed inclusive line slice with SHA-256 unchanged cache.", vec![("path", json::obj(vec![("type", Val::Str("string".into()))])), ("start_line", json::obj(vec![("type", Val::Str("integer".into()))])), ("end_line", json::obj(vec![("type", Val::Str("integer".into()))])), ("force", json::obj(vec![("type", Val::Str("boolean".into()))]))], vec!["path"]),
        mk("local_worker", "Offload grunt work to Ollama, OpenAI-compat, Anthropic Haiku 5.5, or Gemini Helium.", vec![("task", json::obj(vec![("type", Val::Str("string".into()))])), ("text", json::obj(vec![("type", Val::Str("string".into()))])), ("file_path", json::obj(vec![("type", Val::Str("string".into()))])), ("backend", json::obj(vec![("type", Val::Str("string".into())), ("enum", str_arr(&["auto","ollama","openai_compat","anthropic","gemini"]))]))], vec!["task"]),
        mk("get_stats", "Show estimated tokens saved across all hosts and runtimes.", vec![], vec![]),
    ])
}

fn call_tool(name: &str, a: &Val) -> (String, bool) {
    match name {
        "kb_brief" => (kb::kb_brief_opt(a.str_or("root", "."), a.i64_or("max_chars", 1800) as usize, a.str_or("scope", "both"), "", a.bool_or("require_confirm", true)), false),
        "kb_confirm" => (kb::kb_confirm(a.bool_or("keep", true), a.str_or("scope", "repo"), a.str_or("root", "."), ""), false),
        "kb_save" => {
            let files: Vec<String> = a.get("source_files").and_then(|v| v.as_arr()).map(|arr| arr.iter().filter_map(|x| x.as_str().map(|s| s.to_string())).collect()).unwrap_or_default();
            match kb::kb_save(a.str_or("key", ""), a.str_or("summary", ""), a.str_or("topic", "general"), a.str_or("kind", "fact"), &files, a.i64_or("tokens_burnt", 0), a.str_or("root", "."), a.str_or("scope", "repo"), "") {
                Ok(s) => (s, false), Err(e) => (e, true),
            }
        }
        "kb_recall" => (kb::kb_recall(a.str_or("query", ""), a.str_or("topic", ""), a.str_or("kind", ""), a.i64_or("max_items", 12) as usize, a.str_or("root", "."), a.str_or("scope", "both"), ""), false),
        "kb_export" => (kb::kb_export(a.str_or("root", "."), a.str_or("scope", "both"), a.i64_or("max_chars", 2400) as usize, ""), false),
        "kb_delete" => {
            let ok = kb::kb_delete(a.str_or("key_or_id", ""), a.str_or("root", "."), a.str_or("scope", "repo"));
            ((if ok { "Deleted." } else { "Entry not found." }).into(), !ok)
        }
        "run_compact" => match core::run_compact(&[a.str_or("command", "").into()], a.str_or("cwd", ""), a.i64_or("max_errors", 20) as usize, a.i64_or("tail_lines", 20) as usize, "") {
            Ok((code, out)) => (out, code != 0), Err(e) => (e, true),
        },
        "repo_map" => (core::build_repo_map(a.str_or("root", "."), a.i64_or("max_files", 80) as usize, ""), false),
        "read_slice" => match core::read_slice(a.str_or("path", ""), a.i64_or("start_line", 1) as usize, a.i64_or("end_line", 120) as usize, a.bool_or("force", false), "") {
            Ok(s) => (s, false), Err(e) => (e, true),
        },
        "local_worker" => match worker::run(a.str_or("task", ""), a.str_or("text", ""), a.str_or("file_path", ""), a.str_or("backend", "auto"), "") {
            Ok((route, ans)) => (format!("[route={route}]\n{ans}"), false), Err(e) => (e, true),
        },
        "get_stats" => (core::stats_summary(false), false),
        other => (format!("Unknown tool: {other}"), true),
    }
}

fn serve_mcp() {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut out = io::BufWriter::new(stdout.lock());
    for line in stdin.lock().lines().flatten() {
        let t = line.trim();
        if t.is_empty() { continue; }
        let msg = match json::parse(t) {
            Ok(v) => v,
            Err(e) => {
                let _ = writeln!(out, "{}", json::stringify(&json::obj(vec![("jsonrpc", Val::Str("2.0".into())), ("id", Val::Null), ("error", json::obj(vec![("code", Val::Num(-32700.0)), ("message", Val::Str(e))]))])));
                let _ = out.flush();
                continue;
            }
        };
        let id = msg.get("id").cloned().unwrap_or(Val::Null);
        let method = msg.str_or("method", "");
        let params = msg.get("params").cloned().unwrap_or_else(|| json::obj(vec![]));
        let resp = match method {
            "initialize" => Some(json::obj(vec![
                ("jsonrpc", Val::Str("2.0".into())), ("id", id),
                ("result", json::obj(vec![
                    ("protocolVersion", Val::Str(params.str_or("protocolVersion", "2024-11-05").into())),
                    ("capabilities", json::obj(vec![("tools", json::obj(vec![]))])),
                    ("serverInfo", json::obj(vec![("name", Val::Str("brk-token-carry".into())), ("version", Val::Str(core::VERSION.into())), ("runtime", Val::Str("rust".into()))])),
                ])),
            ])),
            "notifications/initialized" | "notifications/cancelled" => None,
            "ping" => Some(json::obj(vec![("jsonrpc", Val::Str("2.0".into())), ("id", id), ("result", json::obj(vec![]))])),
            "tools/list" => Some(json::obj(vec![("jsonrpc", Val::Str("2.0".into())), ("id", id), ("result", json::obj(vec![("tools", tools_list())]))])),
            "tools/call" => {
                let tname = params.str_or("name", "");
                let targs = params.get("arguments").cloned().unwrap_or_else(|| json::obj(vec![]));
                let (txt, is_err) = call_tool(tname, &targs);
                if tname != "kb_clean" && !(tname == "kb_confirm" && !targs.bool_or("keep", false)) {
                    let sc = if targs.str_or("scope", "repo") == "global" { "global" } else { "repo" };
                    kb::log_exchange(tname, &json::stringify(&targs), &txt, targs.str_or("root", "."), sc, "");
                }
                Some(json::obj(vec![
                    ("jsonrpc", Val::Str("2.0".into())), ("id", id),
                    ("result", json::obj(vec![("content", Val::Arr(vec![json::obj(vec![("type", Val::Str("text".into())), ("text", Val::Str(txt))])])), ("isError", Val::Bool(is_err))])),
                ]))
            }
            _ => if matches!(id, Val::Null) { None } else {
                Some(json::obj(vec![("jsonrpc", Val::Str("2.0".into())), ("id", id), ("error", json::obj(vec![("code", Val::Num(-32601.0)), ("message", Val::Str(format!("Method not found: {method}")))]))]))
            },
        };
        if let Some(r) = resp {
            let _ = writeln!(out, "{}", json::stringify(&r));
            let _ = out.flush();
        }
    }
}

fn flag_val<'a>(args: &'a [String], name: &str, def: &'a str) -> &'a str {
    for i in 0..args.len().saturating_sub(1) { if args[i] == name { return &args[i + 1]; } }
    def
}

fn has_flag(args: &[String], name: &str) -> bool { args.iter().any(|a| a == name) }

fn pos_args(args: &[String], valued: &[&str]) -> Vec<String> {
    let mut out = Vec::new();
    let mut i = 0;
    while i < args.len() {
        let a = &args[i];
        if a == "--" { out.extend_from_slice(&args[i + 1..]); break; }
        if valued.contains(&a.as_str()) { i += 2; continue; }
        if a.starts_with("--") { i += 1; continue; }
        out.push(a.clone()); i += 1;
    }
    out
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 || matches!(args[1].as_str(), "help" | "--help") {
        println!("brk-token-carry (Rust zero-dependency runtime v{})\nCommands: mcp | map | slice | run | local | kb {{brief,save,recall,export,delete}} | stats | version", core::VERSION);
        return;
    }
    let cmd = args[1].as_str();
    let rest = &args[2..];
    let host = flag_val(rest, "--host", "");
    match cmd {
        "mcp" => serve_mcp(),
        "version" | "--version" => println!("brk-token-carry {} (rust)", core::VERSION),
        "stats" => println!("{}", core::stats_summary(has_flag(rest, "--json"))),
        "map" => {
            let pos = pos_args(rest, &["--max-files", "--host"]);
            let root = pos.first().map(|s| s.as_str()).unwrap_or(".");
            let mf = flag_val(rest, "--max-files", "80").parse().unwrap_or(80);
            println!("{}", core::build_repo_map(root, mf, host));
        }
        "slice" => {
            let pos = pos_args(rest, &["--host"]);
            if pos.is_empty() { eprintln!("Usage: slice <path> [start] [end]"); std::process::exit(2); }
            let s = pos.get(1).and_then(|x| x.parse().ok()).unwrap_or(1);
            let e = pos.get(2).and_then(|x| x.parse().ok()).unwrap_or(120);
            match core::read_slice(&pos[0], s, e, has_flag(rest, "--force"), host) {
                Ok(o) => println!("{o}"), Err(err) => { eprintln!("{err}"); std::process::exit(1); }
            }
        }
        "run" => {
            let argv = if let Some(p) = rest.iter().position(|x| x == "--") { rest[p + 1..].to_vec() } else { pos_args(rest, &["--cwd", "--max-errors", "--tail-lines", "--host"]) };
            let me = flag_val(rest, "--max-errors", "20").parse().unwrap_or(20);
            let tl = flag_val(rest, "--tail-lines", "20").parse().unwrap_or(20);
            match core::run_compact(&argv, flag_val(rest, "--cwd", ""), me, tl, host) {
                Ok((code, out)) => { println!("{out}"); std::process::exit(code); }
                Err(e) => { eprintln!("{e}"); std::process::exit(1); }
            }
        }
        "local" => {
            let pos = pos_args(rest, &["--text", "--file", "--backend", "--host"]);
            if pos.is_empty() { eprintln!("Usage: local <task> [--text|--file|--stdin]"); std::process::exit(2); }
            let mut text = flag_val(rest, "--text", "").to_string();
            if has_flag(rest, "--stdin") { text.clear(); let _ = io::stdin().read_to_string(&mut text); }
            match worker::run(&pos[0], &text, flag_val(rest, "--file", ""), flag_val(rest, "--backend", "auto"), host) {
                Ok((route, ans)) => println!("[route={route}]\n{ans}"),
                Err(e) => { eprintln!("{e}"); std::process::exit(1); }
            }
        }
        "kb" => {
            if rest.is_empty() { eprintln!("Usage: kb <brief|save|recall|export|delete>"); std::process::exit(2); }
            let act = rest[0].as_str();
            let kr = &rest[1..];
            let root = flag_val(kr, "--root", ".");
            match act {
                "brief" => println!("{}", kb::kb_brief_opt(root, flag_val(kr, "--max-chars", "1800").parse().unwrap_or(1800), flag_val(kr, "--scope", "both"), host, !has_flag(kr, "--skip-confirm"))),
                "confirm" => println!("{}", kb::kb_confirm(has_flag(kr, "--keep") && !has_flag(kr, "--clean"), flag_val(kr, "--scope", "repo"), root, host)),
                "clean" => println!("{}", kb::kb_confirm(false, flag_val(kr, "--scope", "repo"), root, host)),
                "save" => {
                    let pos = pos_args(kr, &["--topic", "--kind", "--scope", "--files", "--tokens-burnt", "--root", "--host"]);
                    if pos.len() < 2 { eprintln!("Usage: kb save <key> <summary>"); std::process::exit(2); }
                    let files: Vec<String> = flag_val(kr, "--files", "").split(',').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect();
                    let tb = flag_val(kr, "--tokens-burnt", "0").parse().unwrap_or(0);
                    match kb::kb_save(&pos[0], &pos[1], flag_val(kr, "--topic", "general"), flag_val(kr, "--kind", "fact"), &files, tb, root, flag_val(kr, "--scope", "repo"), host) {
                        Ok(o) => println!("{o}"), Err(e) => { eprintln!("{e}"); std::process::exit(1); }
                    }
                }
                "recall" => {
                    let pos = pos_args(kr, &["--topic", "--kind", "--scope", "--max-items", "--root", "--host"]);
                    let q = pos.first().map(|s| s.as_str()).unwrap_or("");
                    println!("{}", kb::kb_recall(q, flag_val(kr, "--topic", ""), flag_val(kr, "--kind", ""), flag_val(kr, "--max-items", "12").parse().unwrap_or(12), root, flag_val(kr, "--scope", "both"), host));
                }
                "export" => println!("{}", kb::kb_export(root, flag_val(kr, "--scope", "both"), flag_val(kr, "--max-chars", "2400").parse().unwrap_or(2400), host)),
                "delete" => {
                    let pos = pos_args(kr, &["--scope", "--root", "--host"]);
                    if pos.is_empty() { std::process::exit(2); }
                    if kb::kb_delete(&pos[0], root, flag_val(kr, "--scope", "repo")) { println!("Deleted."); }
                    else { println!("Entry not found."); std::process::exit(1); }
                }
                _ => std::process::exit(2),
            }
        }
        other => { eprintln!("Unknown command: {other}"); std::process::exit(2); }
    }
}
