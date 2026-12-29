// Zero-crate HTTP worker:
// - Plain HTTP (local Ollama / local LM Studio / llama.cpp / vLLM): pure Rust std::net::TcpStream
// - HTTPS (remote OpenAI-compat / Anthropic Haiku 5.5 / Gemini Helium): delegates to system `curl`
use std::env;
use std::fs;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::process::{Command, Stdio};

use crate::core::record_telemetry;
use crate::json::{self, Val};

fn env_or(k: &str, def: &str) -> String {
    env::var(k).ok().filter(|s| !s.trim().is_empty()).unwrap_or_else(|| def.into())
}

fn post_http_plain(url: &str, auth: &str, body: &str) -> Result<String, String> {
    let rest = url.strip_prefix("http://").ok_or("not plain http")?;
    let (host_port, path) = match rest.split_once('/') { Some((h, p)) => (h, format!("/{p}")), None => (rest, "/".into()) };
    let addr = if host_port.contains(':') { host_port.to_string() } else { format!("{host_port}:80") };
    let mut stream = TcpStream::connect(&addr).map_err(|e| format!("connect {addr}: {e}"))?;
    let mut req = format!("POST {path} HTTP/1.1\r\nHost: {host_port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n", body.len());
    if !auth.is_empty() { req.push_str(&format!("Authorization: Bearer {auth}\r\n")); }
    req.push_str("\r\n");
    req.push_str(body);
    stream.write_all(req.as_bytes()).map_err(|e| e.to_string())?;
    let mut resp = String::new();
    stream.read_to_string(&mut resp).map_err(|e| e.to_string())?;
    let (head, payload) = resp.split_once("\r\n\r\n").ok_or("bad HTTP response")?;
    let status = head.lines().next().unwrap_or("");
    if !status.contains(" 2") { return Err(format!("{status}: {}", &payload[..payload.len().min(200)])); }
    Ok(payload.to_string())
}

fn post_via_curl(url: &str, headers: &[(&str, &str)], body: &str) -> Result<String, String> {
    let mut cmd = Command::new("curl");
    cmd.args(["-sS", "-f", "--max-time", "60", "-X", "POST", url, "-H", "Content-Type: application/json"]);
    for (k, v) in headers { cmd.args(["-H", &format!("{k}: {v}")]); }
    cmd.args(["--data-binary", "@-"]).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| format!("curl unavailable: {e}"))?;
    if let Some(mut stdin) = child.stdin.take() { stdin.write_all(body.as_bytes()).map_err(|e| e.to_string())?; }
    let out = child.wait_with_output().map_err(|e| e.to_string())?;
    if !out.status.success() { return Err(String::from_utf8_lossy(&out.stderr).trim().to_string()); }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}

fn post_json(url: &str, headers: &[(&str, &str)], body: &Val) -> Result<Val, String> {
    let s = json::stringify(body);
    let raw = if url.starts_with("http://") {
        let auth = headers.iter().find(|(k, _)| k.eq_ignore_ascii_case("Authorization")).map(|(_, v)| v.trim_start_matches("Bearer ").trim()).unwrap_or("");
        post_http_plain(url, auth, &s)?
    } else {
        post_via_curl(url, headers, &s)?
    };
    json::parse(&raw)
}

pub fn run(task: &str, text: &str, file_path: &str, backend: &str, host: &str) -> Result<(String, String), String> {
    let payload = if !file_path.is_empty() {
        fs::read_to_string(file_path).map_err(|e| e.to_string())?
    } else { text.to_string() };
    let raw_len = payload.len();
    let trimmed: String = payload.chars().take(40000).collect();
    let prompt = format!("Task: {task}\nBe ultra-concise and factual. Return ONLY the requested answer.\n\nINPUT:\n{trimmed}");
    let order: Vec<&str> = match backend { "" | "auto" => vec!["ollama", "openai_compat", "anthropic", "gemini"], other => vec![other] };
    let mut errs = Vec::new();
    for b in order {
        let res = match b {
            "ollama" => {
                let m = env_or("BRK_TOKEN_CARRY_OLLAMA_MODEL", "qwen2.5:7b");
                let url = format!("{}/api/generate", env_or("OLLAMA_HOST", "http://127.0.0.1:11434").trim_end_matches('/'));
                let body = json::obj(vec![("model", Val::Str(m.clone())), ("prompt", Val::Str(prompt.clone())), ("stream", Val::Bool(false))]);
                post_json(&url, &[], &body).map(|v| (format!("ollama:{m}"), v.str_or("response", "").trim().to_string()))
            }
            "openai_compat" => {
                let base = env_or("BRK_TOKEN_CARRY_OPENAI_URL", "");
                let m = env_or("BRK_TOKEN_CARRY_OPENAI_MODEL", "");
                if base.is_empty() || m.is_empty() { Err("BRK_TOKEN_CARRY_OPENAI_URL/MODEL not set".into()) }
                else {
                    let key = env_or("BRK_TOKEN_CARRY_OPENAI_API_KEY", "");
                    let auth = format!("Bearer {key}");
                    let hdrs: Vec<(&str, &str)> = if key.is_empty() { vec![] } else { vec![("Authorization", &auth)] };
                    let url = format!("{}/chat/completions", base.trim_end_matches('/'));
                    let body = json::obj(vec![("model", Val::Str(m.clone())), ("messages", Val::Arr(vec![json::obj(vec![("role", Val::Str("user".into())), ("content", Val::Str(prompt.clone()))])])), ("temperature", Val::Num(0.1))]);
                    post_json(&url, &hdrs, &body).map(|v| {
                        let txt = v.get("choices").and_then(|c| c.as_arr()).and_then(|a| a.first()).and_then(|f| f.get("message")).map(|msg| msg.str_or("content", "")).unwrap_or("");
                        (format!("openai_compat:{m}"), txt.trim().to_string())
                    })
                }
            }
            "anthropic" => {
                let key = env_or("ANTHROPIC_API_KEY", "");
                let m = env_or("BRK_TOKEN_CARRY_ANTHROPIC_MODEL", "claude-haiku-5-5");
                if key.is_empty() { Err("ANTHROPIC_API_KEY not set".into()) }
                else {
                    let body = json::obj(vec![("model", Val::Str(m.clone())), ("max_tokens", Val::Num(1024.0)), ("messages", Val::Arr(vec![json::obj(vec![("role", Val::Str("user".into())), ("content", Val::Str(prompt.clone()))])]))]);
                    post_json("https://api.anthropic.com/v1/messages", &[("x-api-key", &key), ("anthropic-version", "2023-06-01")], &body).map(|v| {
                        let out = v.get("content").and_then(|c| c.as_arr()).map(|arr| arr.iter().filter(|b| b.str_or("type", "") == "text").map(|b| b.str_or("text", "")).collect::<Vec<_>>().join("\n")).unwrap_or_default();
                        (format!("anthropic:{m}"), out.trim().to_string())
                    })
                }
            }
            "gemini" => {
                let key = env_or("GEMINI_API_KEY", "");
                let m = env_or("BRK_TOKEN_CARRY_GEMINI_MODEL", "gemini-helium");
                if key.is_empty() { Err("GEMINI_API_KEY not set".into()) }
                else {
                    let body = json::obj(vec![("model", Val::Str(m.clone())), ("input", Val::Str(prompt.clone()))]);
                    post_json("https://generativelanguage.googleapis.com/v1/interactions", &[("x-goog-api-key", &key)], &body).map(|v| {
                        let txt = v.get("steps").and_then(|s| s.as_arr()).and_then(|steps| {
                            steps.iter().rev().find(|st| st.str_or("type", "") == "model_output").and_then(|st| st.get("content")).and_then(|c| c.as_arr()).map(|cs| cs.iter().filter(|x| x.str_or("type", "") == "text").map(|x| x.str_or("text", "")).collect::<Vec<_>>().join("\n"))
                        }).unwrap_or_default();
                        (format!("gemini:{m}"), txt.trim().to_string())
                    })
                }
            }
            other => Err(format!("unsupported backend: {other}")),
        };
        match res {
            Ok((route, ans)) => { record_telemetry("local_worker", raw_len, ans.len(), host, &route, task); return Ok((route, ans)); }
            Err(e) => errs.push(format!("{b}: {e}")),
        }
    }
    Err(format!("all local_worker backends failed: {}", errs.join(" | ")))
}
