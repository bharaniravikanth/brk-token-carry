#!/usr/bin/env node
// Zero-dependency Node.js 18+ MCP server & CLI for brk-token-carry (shares all files with Python/Java/Go/Rust/Ruby).
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import crypto from "node:crypto";
import http from "node:http";
import https from "node:https";
import readline from "node:readline";
import { spawnSync } from "node:child_process";

const VERSION = "1.3.0";
const IGNORE_DIRS = new Set([".git",".hg",".svn","node_modules",".venv","venv","__pycache__","dist","build","target",".next",".cache","renders","out","coverage","vendor","Pods",".dart_tool",".terraform",".brk-token-carry"]);
const CODE_EXTS = new Set([".py",".ts",".tsx",".mts",".cts",".js",".jsx",".mjs",".cjs",".java",".kt",".scala",".go",".rs",".c",".cc",".cpp",".cxx",".h",".hpp",".cs",".rb",".php",".swift",".dart",".ex",".exs",".lua",".sh",".bash",".zsh",".sql",".tf",".vue",".svelte"]);
const SKIP_NAMES = new Set(["if","for","while","switch","catch","return","new","try","else","end"]);
const KIND_ORDER = { arch: 0, command: 1, gotcha: 2, fact: 3 };

const PATTERNS = {
  py: /^\s*(?:async\s+)?(?:class|def)\s+([A-Za-z_]\w*)/,
  js: /^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:class|function|interface|type)\s+([A-Za-z_]\w*)|^\s*(?:export\s+)?const\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>/,
  java: /^\s*(@(?:RestController|Controller|Service|Repository|Component|Configuration|GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|RequestMapping|SpringBootApplication)(?:\([^)]*\))?)|^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:final\s+)?(?:abstract\s+)?(?:sealed\s+)?(?:class|interface|enum|record)\s+([A-Za-z_]\w*)|^\s*(?:public|private|protected)\s+(?:static\s+)?(?:final\s+)?[A-Za-z0-9_<>,[\]?\s]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:throws\s+[^{]+)?\{?\s*$/,
  kt: /^\s*(?:public|private|internal|protected|open|data|sealed|abstract|suspend)?\s*(?:class|interface|object|fun)\s+([A-Za-z_]\w*)/,
  scala: /^\s*(?:case\s+|sealed\s+|abstract\s+|final\s+)*(?:class|object|trait|def)\s+([A-Za-z_]\w*)/,
  go: /^(?:func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(|type\s+([A-Za-z_]\w*)\s+(?:struct|interface))/,
  rs: /^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait|impl)\s+([A-Za-z_]\w*)/,
  cs: /^\s*(?:public|private|protected|internal)?\s*(?:static\s+|async\s+|sealed\s+|abstract\s+|partial\s+)*(?:class|interface|struct|enum|record|namespace)\s+([A-Za-z_][\w.]*)/,
  rb: /^\s*(?:class|module|def)\s+([A-Za-z_][\w.:!?=]*)/,
  php: /^\s*(?:abstract\s+|final\s+)?(?:class|interface|trait|enum)\s+([A-Za-z_]\w*)|^\s*(?:public|private|protected)?\s*(?:static\s+)?function\s+([A-Za-z_]\w*)/,
  swift: /^\s*(?:public|private|internal|fileprivate|open)?\s*(?:final\s+)?(?:class|struct|enum|protocol|actor|func)\s+([A-Za-z_]\w*)/,
  dart: /^\s*(?:abstract\s+|sealed\s+|base\s+|mixin\s+)?(?:class|enum|extension)\s+([A-Za-z_]\w*)/,
  ex: /^\s*(?:defmodule|defprotocol|defp?)\s+([A-Za-z_][\w.]*)/,
  lua: /^\s*(?:local\s+)?function\s+([A-Za-z_][\w.:]*)/,
  sh: /^\s*(?:function\s+)?([A-Za-z_]\w*)\s*\(\s*\)\s*\{/,
  sql: /^\s*create\s+(?:or\s+replace\s+)?(?:temp(?:orary)?\s+)?(?:table|view|function|procedure|index|trigger)\s+(?:if\s+not\s+exists\s+)?([A-Za-z_][\w."]*)/i,
  tf: /^\s*(?:resource|data|module|variable|output)\s+"([^"]+)"(?:\s+"([^"]+)")?/,
  c: /^(?:class|struct|enum)\s+([A-Za-z_]\w*)|^[A-Za-z_][\w\s*]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*\{/,
};

const EXT_FAM = {
  ".py":"py",".ts":"js",".tsx":"js",".mts":"js",".cts":"js",".js":"js",".jsx":"js",".mjs":"js",".cjs":"js",".vue":"js",".svelte":"js",
  ".java":"java",".kt":"kt",".scala":"scala",".go":"go",".rs":"rs",".cs":"cs",".rb":"rb",".php":"php",".swift":"swift",
  ".dart":"dart",".ex":"ex",".exs":"ex",".lua":"lua",".sh":"sh",".bash":"sh",".zsh":"sh",".sql":"sql",".tf":"tf",
  ".c":"c",".cc":"c",".cpp":"c",".cxx":"c",".h":"c",".hpp":"c",
};

const stateDir = () => process.env.BRK_TOKEN_CARRY_HOME?.trim() ? path.resolve(process.env.BRK_TOKEN_CARRY_HOME.trim()) : path.join(os.homedir(), ".brk-token-carry");
const nowIso = () => new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
const estTok = (s) => (!s ? 0 : Math.max(1, Math.floor((s.length + 3) / 4)));
const sha12 = (buf) => crypto.createHash("sha256").update(buf).digest("hex").slice(0, 12);
const hostTag = (h) => (h && h.trim()) || process.env.BRK_TOKEN_CARRY_HOST?.trim() || "node-cli";
const sessionId = (h) => process.env.BRK_TOKEN_CARRY_SESSION?.trim() || `${hostTag(h)}-${nowIso().slice(0,10).replace(/-/g,"")}`;

function recordTelemetry(tool, rawChars, sentChars, host, route, note = "") {
  try {
    fs.mkdirSync(stateDir(), { recursive: true });
    const rawTok = Math.max(0, Math.floor((rawChars + 3) / 4));
    const sentTok = Math.max(0, Math.floor((sentChars + 3) / 4));
    const ev = { ts: nowIso(), session_id: sessionId(host), host: hostTag(host), tool, route, raw_chars: rawChars, sent_chars: sentChars, raw_est_tokens: rawTok, sent_est_tokens: sentTok, saved_est_tokens: Math.max(0, rawTok - sentTok) };
    if (note) ev.note = String(note).slice(0, 120);
    fs.appendFileSync(path.join(stateDir(), "telemetry.jsonl"), JSON.stringify(ev) + "\n", "utf8");
  } catch {}
}

function loadEvents() {
  const tf = path.join(stateDir(), "telemetry.jsonl");
  if (!fs.existsSync(tf)) return [];
  return fs.readFileSync(tf, "utf8").split(/\r?\n/).filter(Boolean).map(l => { try { return JSON.parse(l); } catch { return null; } }).filter(Boolean);
}

function statsSummary(asJson = false) {
  const events = loadEvents();
  const byHost = {}, byTool = {};
  let calls = 0, raw = 0, sent = 0, saved = 0;
  for (const e of events) {
    const r = Number(e.raw_est_tokens || 0), s = Number(e.sent_est_tokens || 0), sv = Number(e.saved_est_tokens || 0);
    const h = e.host || "unknown", t = e.tool || "unknown";
    calls++; raw += r; sent += s; saved += sv;
    byHost[h] ||= { calls: 0, raw: 0, sent: 0, saved: 0 };
    byTool[t] ||= { calls: 0, raw: 0, sent: 0, saved: 0 };
    for (const b of [byHost[h], byTool[t]]) { b.calls++; b.raw += r; b.sent += s; b.saved += sv; }
  }
  const pct = raw ? Math.round((saved * 1000) / raw) / 10 : 0;
  if (asJson) return JSON.stringify({ calls, raw_est_tokens: raw, sent_est_tokens: sent, saved_est_tokens: saved, pct_saved: pct, by_host: byHost, by_tool: byTool }, null, 2);
  if (!calls) return "No telemetry recorded yet. Run `brk-token-carry run -- <cmd>` or call an MCP tool.";
  const lines = ["brk-token-carry Telemetry Summary (est. ~4 chars/token)", "=".repeat(54), `Total Calls : ${calls}`, `Raw Tokens  : ${raw}`, `Sent Tokens : ${sent}`, `Saved Tokens: ${saved} (${pct}%)`, "", "By Tool:"];
  for (const [k, b] of Object.entries(byTool).sort((a,b) => b[1].saved - a[1].saved)) {
    const p = b.raw ? Math.round((b.saved * 1000) / b.raw) / 10 : 0;
    lines.push(`  - ${k.padEnd(18)} calls=${String(b.calls).padEnd(4)} raw=${String(b.raw).padStart(7)} sent=${String(b.sent).padStart(7)} saved=${String(b.saved).padStart(7)} (${p}%)`);
  }
  lines.push("", "By Host:");
  for (const [k, b] of Object.entries(byHost).sort((a,b) => b[1].saved - a[1].saved)) {
    const p = b.raw ? Math.round((b.saved * 1000) / b.raw) / 10 : 0;
    lines.push(`  - ${k.padEnd(18)} calls=${String(b.calls).padEnd(4)} saved=${String(b.saved).padStart(7)} (${p}%)`);
  }
  return lines.join("\n");
}

function sessionMetrics(root = ".", sid = "all", budget = 200000) {
  const b = Math.max(1, Number(budget) || 200000);
  const events = loadEvents();
  const filtered = sid && sid !== "all" ? events.filter(e => (e.session_id || `${e.host}-s1`) === sid) : events;
  const raw = filtered.reduce((acc, e) => acc + Number(e.raw_est_tokens || 0), 0);
  const burnt = filtered.reduce((acc, e) => acc + Number(e.sent_est_tokens || 0), 0);
  const saved = filtered.reduce((acc, e) => acc + Number(e.saved_est_tokens || 0), 0);
  const avail = Math.max(0, b - burnt);
  const pctUsed = Math.round(Math.min(100, (burnt / b) * 100) * 10) / 10;
  const pctSaved = raw ? Math.round((saved / raw) * 1000) / 10 : 0;
  return [
    `[brk-token-carry Session Metrics | session=${sid || "all"} | project=${path.basename(path.resolve(root))}]`,
    `Tokens Available : ${avail.toLocaleString()} / ${b.toLocaleString()} (${(100 - pctUsed).toFixed(1)}% left)`,
    `Tokens Burnt     : ${burnt.toLocaleString()} (${pctUsed}% of budget)`,
    `Tokens Saved     : ${saved.toLocaleString()} (${pctSaved}% vs ${raw.toLocaleString()} raw est.)`,
    `Calls            : ${filtered.length}`,
  ].join("\n");
}

function compactText(raw, maxErrors = 20, tailLines = 20, maxChars = 3200) {
  const cleaned = String(raw || "").replace(/\x1b\[[;?0-9]*[a-zA-Z]/g, "").replace(/\r/g, "\n");
  const rawLines = cleaned.split("\n");
  const lines = [];
  let prev = null, dup = 0, noise = 0;
  for (const ln of rawLines) {
    if (!ln.trim()) continue;
    if (/^\s*(?:frame=\s*\d+|\d{1,3}%|\[=+>*-*\]|Downloading|Progress|Extracting|Building \d+\/\d+|at (?:java\.base|jdk\.internal|org\.springframework\.aop|org\.apache\.catalina)[/.])/.test(ln)) { noise++; continue; }
    if (ln === prev) { dup++; continue; }
    if (dup > 0) { lines.push(`  ... (repeated ${dup} more time(s))`); dup = 0; }
    lines.push(ln); prev = ln;
  }
  if (dup > 0) lines.push(`  ... (repeated ${dup} more time(s))`);
  const errs = [];
  const seen = new Set();
  for (const ln of lines) {
    if (/(error|exception|failed|failure|fatal|panic|caused by:|traceback|\bwarn(?:ing)?\b|\[ERROR\]|\[WARNING\]|not found|cannot find)/i.test(ln)) {
      const s = ln.slice(0, 240);
      if (!seen.has(s)) { seen.add(s); errs.push(s); if (errs.length >= maxErrors) break; }
    }
  }
  const out = [`[lines=${rawLines.length} filtered_noise=${noise}]`];
  if (errs.length) { out.push("ERRORS/WARNINGS:"); for (const e of errs) out.push(`  ${e}`); }
  out.push("TAIL:");
  for (const ln of lines.slice(-Math.max(1, tailLines))) out.push(`  ${ln.slice(0, 220)}`);
  let text = out.join("\n");
  if (text.length > maxChars) text = text.slice(0, maxChars) + "\n... [truncated]";
  return text;
}

function runCompact(argv, cwd, maxErrors = 20, tailLines = 20, host) {
  const opts = { encoding: "utf8", maxBuffer: 64 * 1024 * 1024 };
  if (cwd) opts.cwd = cwd;
  const r = argv.length === 1 ? spawnSync(argv[0], { ...opts, shell: true }) : spawnSync(argv[0], argv.slice(1), opts);
  const raw = (r.stdout || "") + (r.stderr || "");
  const code = r.status ?? 1;
  const logDir = path.join(stateDir(), "logs");
  fs.mkdirSync(logDir, { recursive: true });
  const logPath = path.join(logDir, `cmd_${Date.now()}.log`);
  fs.writeFileSync(logPath, raw, "utf8");
  const output = `[exit=${code} | raw_log=${logPath}]\n${compactText(raw, maxErrors, tailLines)}`;
  recordTelemetry("run_compact", raw.length, output.length, host, "node-exec", argv.join(" "));
  return { exit_code: code, output };
}

function extractSymbols(text, ext) {
  const fam = EXT_FAM[ext] || "c";
  const pat = PATTERNS[fam];
  const out = [];
  text.split(/\r?\n/).forEach((line, idx) => {
    const m = pat.exec(line);
    if (!m) return;
    const groups = m.slice(1).filter(Boolean);
    const name = fam === "tf" ? groups.join(".") : groups[0];
    if (name && !SKIP_NAMES.has(name)) out.push(`L${idx + 1} ${name}`);
  });
  return out;
}

function walkCode(dir, out = []) {
  let entries;
  try { entries = fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name)); } catch { return out; }
  for (const e of entries) {
    if (e.isDirectory()) {
      if (IGNORE_DIRS.has(e.name) || e.name.startsWith(".")) continue;
      walkCode(path.join(dir, e.name), out);
    } else if (CODE_EXTS.has(path.extname(e.name).toLowerCase())) {
      out.push(path.join(dir, e.name));
    }
  }
  return out;
}

function buildRepoMap(root = ".", maxFiles = 80, host) {
  const base = path.resolve(root || ".");
  const files = walkCode(base);
  let rawChars = 0;
  const lines = [];
  for (let i = 0; i < files.length; i++) {
    if (i >= maxFiles) { lines.push(`... [capped at ${maxFiles} files]`); break; }
    let text;
    try { text = fs.readFileSync(files[i], "utf8"); } catch { continue; }
    rawChars += text.length;
    const rel = path.relative(base, files[i]).replace(/\\/g, "/");
    const syms = extractSymbols(text, path.extname(files[i]).toLowerCase());
    const lcnt = text.split("\n").length;
    lines.push(syms.length ? `${rel} (${lcnt}L): ${syms.slice(0, 20).join("; ")}${syms.length > 20 ? `; +${syms.length - 20} more` : ""}` : `${rel} (${lcnt}L)`);
  }
  const res = lines.length ? lines.join("\n") : `No matching source files found under ${base}`;
  recordTelemetry("repo_map", rawChars, res.length, host, "node-map", path.basename(base));
  return res;
}

function readSlice(filePath, startLine = 1, endLine = 120, force = false, host) {
  const p = path.resolve(filePath);
  const text = fs.readFileSync(p, "utf8");
  const lines = text.split("\n");
  const s = Math.max(1, Number(startLine) || 1);
  const e = Math.min(lines.length, Math.max(s, Number(endLine) || 120));
  const body = [];
  for (let i = s; i <= e; i++) body.push(`${i}: ${lines[i - 1]}`);
  const joined = body.join("\n");
  const digest = sha12(Buffer.from(joined, "utf8"));
  const key = `${p}:${s}-${e}`;
  const cf = path.join(stateDir(), "slice_cache.json");
  let cache = {};
  try { if (fs.existsSync(cf)) cache = JSON.parse(fs.readFileSync(cf, "utf8")); } catch {}
  if (!force && cache[key] === digest) {
    const msg = `UNCHANGED (cached sha256=${digest}) ${path.basename(p)}:${s}-${e} — reuse earlier context or pass force=true.`;
    recordTelemetry("read_slice", Math.max(text.length, joined.length), msg.length, host, "slice-cache", path.basename(p));
    return msg;
  }
  cache[key] = digest;
  fs.mkdirSync(stateDir(), { recursive: true });
  fs.writeFileSync(cf, JSON.stringify(cache, null, 2) + "\n", "utf8");
  const out = `[${path.basename(p)} L${s}-L${e}/${lines.length} sha256=${digest}]\n${joined}`;
  recordTelemetry("read_slice", text.length, out.length, host, "slice-read", path.basename(p));
  return out;
}

const kbPath = (base, sc) => sc === "global" ? path.join(stateDir(), "global_kb.json") : path.join(base, ".brk-token-carry", "kb.json");
const emptyKb = (label, sc) => ({ schema_version: 2, scope: sc, project: label, updated_at: nowIso(), total_origin_tokens_invested: 0, total_carry_forward_tokens_saved: 0, entries: [] });
function loadKb(base, sc) {
  const s = sc === "global" ? "global" : "repo";
  const kp = kbPath(base, s);
  if (!fs.existsSync(kp)) return emptyKb(s === "global" ? "GLOBAL" : path.basename(base), s);
  try { const d = JSON.parse(fs.readFileSync(kp, "utf8")); return Array.isArray(d.entries) ? d : emptyKb(path.basename(base), s); } catch { return emptyKb(path.basename(base), s); }
}
function saveKb(data, base, sc) {
  const s = sc === "global" ? "global" : "repo";
  const kp = kbPath(base, s);
  fs.mkdirSync(path.dirname(kp), { recursive: true });
  data.scope = s; data.updated_at = nowIso();
  fs.writeFileSync(kp, JSON.stringify(data, null, 2) + "\n", "utf8");
  return kp;
}
function entryStatus(base, e) {
  const fh = e.file_hashes || {};
  const stale = [];
  for (const [fp, oldH] of Object.entries(fh)) {
    const target = path.isAbsolute(fp) ? fp : path.join(base, fp);
    try { const cur = sha12(fs.readFileSync(target)); if (cur !== oldH) stale.push(path.isAbsolute(fp) ? path.basename(fp) : fp); }
    catch { stale.push(path.isAbsolute(fp) ? path.basename(fp) : fp); }
  }
  return stale.length ? ["STALE", stale] : ["FRESH", []];
}
function kbSave(key, summary, topic = "general", kind = "fact", files = [], tokensBurnt = 0, root = ".", scope = "repo", host) {
  const sc = scope === "global" ? "global" : "repo";
  const base = path.resolve(root || ".");
  const cleanKey = key.trim().toLowerCase().replace(/[^a-z0-9._:-]+/g, "-").replace(/^-+|-+$/g, "") || "note";
  const cleanSum = summary.trim().replace(/\s+/g, " ").slice(0, 360);
  const rels = [], fh = {};
  for (const sf of files || []) {
    const ap = path.resolve(sf);
    const rel = sc === "global" ? ap : path.relative(base, ap).replace(/\\/g, "/");
    rels.push(rel);
    try { fh[rel] = sha12(fs.readFileSync(ap)); } catch {}
  }
  const data = loadKb(base, sc);
  const origin = Math.max(0, Number(tokensBurnt) || 0);
  let entry = data.entries.find(e => e.key === cleanKey), action = "updated";
  if (entry) {
    Object.assign(entry, { topic, kind: KIND_ORDER[kind] !== undefined ? kind : "fact", summary: cleanSum, source_files: rels, file_hashes: fh, scope: sc, updated_at: nowIso(), updated_by_host: hostTag(host) });
    if (origin > (entry.tokens_burnt_origin || 0)) { data.total_origin_tokens_invested = (data.total_origin_tokens_invested || 0) + (origin - (entry.tokens_burnt_origin || 0)); entry.tokens_burnt_origin = origin; }
  } else {
    action = "saved";
    entry = { id: `${sc === "global" ? "gkb" : "kb"}_${String(data.entries.length + 1).padStart(3, "0")}`, key: cleanKey, scope: sc, topic, kind: KIND_ORDER[kind] !== undefined ? kind : "fact", summary: cleanSum, source_files: rels, file_hashes: fh, created_by_host: hostTag(host), updated_at: nowIso(), hits: 0, tokens_burnt_origin: origin, tokens_saved_total: 0 };
    data.entries.push(entry);
    data.total_origin_tokens_invested = (data.total_origin_tokens_invested || 0) + origin;
  }
  const kp = saveKb(data, base, sc);
  return `${action.toUpperCase()} [${sc}] ${entry.id} (${entry.key}) -> ${kp}`;
}
function loadScoped(base, scope = "both") {
  const list = scope === "repo" ? ["repo"] : scope === "global" ? ["global"] : ["repo", "global"];
  const stores = {}, items = [];
  for (const sc of list) { const d = loadKb(base, sc); stores[sc] = d; for (const e of d.entries) items.push([sc, e]); }
  return [items, stores];
}
function formatScoped(base, items) {
  let origin = 0;
  const lines = items.map(([sc, e]) => {
    const [st, sf] = entryStatus(base, e);
    origin += Number(e.tokens_burnt_origin || 0);
    return `- [${sc === "global" ? "GLOBAL" : "REPO"}] [${st === "STALE" ? `STALE: ${sf.slice(0,2).join(", ")}` : "FRESH"}] (${e.kind || "fact"}/${e.topic || "general"}) ${e.key}: ${e.summary}`;
  });
  return [lines.join("\n"), origin];
}
function kbBrief(root = ".", maxChars = 1800, scope = "both", host) {
  const base = path.resolve(root || ".");
  const [items, stores] = loadScoped(base, scope);
  if (!items.length) return `No KB yet for ${path.basename(base)} (scope=${scope}). Call kb_save once.`;
  items.sort((a, b) => (a[0] === b[0] ? (KIND_ORDER[a[1].kind] ?? 9) - (KIND_ORDER[b[1].kind] ?? 9) || (b[1].hits || 0) - (a[1].hits || 0) : a[0] === "repo" ? -1 : 1));
  const chosen = []; let used = 0, fresh = 0, stale = 0;
  for (const it of items) {
    const est = it[1].key.length + it[1].summary.length + 46;
    if (chosen.length && used + est > maxChars) break;
    if (entryStatus(base, it[1])[0] === "STALE") stale++; else fresh++;
    chosen.push(it); used += est;
  }
  const [body, origin] = formatScoped(base, chosen);
  const saved = Math.max(0, origin - estTok(body));
  const dirty = new Set();
  for (const [sc, e] of chosen) { e.hits = (e.hits || 0) + 1; dirty.add(sc); }
  for (const sc of dirty) {
    const scOrig = chosen.filter(([s]) => s === sc).reduce((a, [, e]) => a + Number(e.tokens_burnt_origin || 0), 0);
    if (origin > 0) stores[sc].total_carry_forward_tokens_saved = (stores[sc].total_carry_forward_tokens_saved || 0) + Math.round(saved * (scOrig / origin));
    saveKb(stores[sc], base, sc);
  }
  const totalAll = Object.values(stores).reduce((a, d) => a + Number(d.total_carry_forward_tokens_saved || 0), 0);
  const out = `[KB BRIEF (${scope}): ${path.basename(base)} | ${chosen.length}/${items.length} entries | fresh=${fresh} stale=${stale} | total_saved_all_sessions≈${totalAll} tok]\n${body}`;
  recordTelemetry("kb_brief", Math.max(out.length, origin * 4), out.length, host, `kb-${scope}`, path.basename(base));
  return out;
}
function kbRecall(query = "", topic = "", kind = "", maxItems = 12, root = ".", scope = "both", host) {
  const base = path.resolve(root || ".");
  const [items] = loadScoped(base, scope);
  if (!items.length) return "Knowledge base empty.";
  const terms = String(query || "").toLowerCase().split(/\W+/).filter(Boolean);
  const scored = items.map(([sc, e]) => {
    if (topic && String(e.topic || "").toLowerCase() !== topic.toLowerCase()) return [0, sc, e];
    if (kind && String(e.kind || "").toLowerCase() !== kind.toLowerCase()) return [0, sc, e];
    const hay = `${e.key} ${e.topic} ${e.summary}`.toLowerCase();
    const s = terms.length ? terms.reduce((a, t) => a + (String(e.key).toLowerCase().includes(t) ? 2 : hay.includes(t) ? 1 : 0), 0) : 1;
    return [s, sc, e];
  }).filter(x => x[0] > 0).sort((a, b) => b[0] - a[0]).slice(0, maxItems).map(([, sc, e]) => [sc, e]);
  if (!scored.length) return `No KB entries matched query='${query}'.`;
  const [body, origin] = formatScoped(base, scored);
  const out = `[KB RECALL (${scope}): ${scored.length}/${items.length} entries | origin_invested≈${origin} tok | carry_saved≈${Math.max(0, origin - estTok(body))} tok]\n${body}`;
  recordTelemetry("kb_recall", Math.max(out.length, origin * 4), out.length, host, `kb-${scope}`, query);
  return out;
}
function kbExport(root = ".", scope = "both", maxChars = 2400, host) {
  const base = path.resolve(root || ".");
  const [items] = loadScoped(base, scope);
  if (!items.length) return `No KB entries found for ${path.basename(base)}.`;
  const [body, origin] = formatScoped(base, items.slice(0, 20));
  const card = `# brk-token-carry Knowledge Card — ${path.basename(base)} (scope=${scope})\n> Paste once into ANY model.\n\n${body}\n`;
  recordTelemetry("kb_export", Math.max(card.length, origin * 4), card.length, host, `kb-export-${scope}`, path.basename(base));
  return card;
}
function kbDelete(keyOrId, root = ".", scope = "repo") {
  const base = path.resolve(root || ".");
  const list = scope === "both" ? ["repo", "global"] : [scope === "global" ? "global" : "repo"];
  let removed = false;
  for (const sc of list) {
    const d = loadKb(base, sc);
    const next = d.entries.filter(e => e.key !== keyOrId && e.id !== keyOrId);
    if (next.length < d.entries.length) { d.entries = next; saveKb(d, base, sc); removed = true; }
  }
  return removed;
}

function postJson(urlStr, headers, bodyObj) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlStr);
    const lib = u.protocol === "https:" ? https : http;
    const payload = JSON.stringify(bodyObj);
    const req = lib.request(u, { method: "POST", headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(payload), ...headers }, timeout: 60000 }, (res) => {
      let data = "";
      res.on("data", c => data += c);
      res.on("end", () => res.statusCode >= 200 && res.statusCode < 300 ? resolve(JSON.parse(data)) : reject(new Error(`HTTP ${res.statusCode}: ${data.slice(0,200)}`)));
    });
    req.on("error", reject);
    req.on("timeout", () => { req.destroy(new Error("timeout")); });
    req.write(payload); req.end();
  });
}

async function runWorker(task, text = "", filePath = "", backend = "auto", host) {
  const payload = filePath ? fs.readFileSync(filePath, "utf8") : (text || "");
  const prompt = `Task: ${task}\nBe ultra-concise and factual. Return ONLY the requested answer.\n\nINPUT:\n${payload.slice(0, 40000)}`;
  const order = !backend || backend === "auto" ? ["ollama", "openai_compat", "anthropic", "gemini"] : [backend];
  const errs = [];
  for (const b of order) {
    try {
      let route = "", ans = "";
      if (b === "ollama") {
        const m = process.env.BRK_TOKEN_CARRY_OLLAMA_MODEL || "qwen2.5:7b";
        const d = await postJson(`${(process.env.OLLAMA_HOST || "http://127.0.0.1:11434").replace(/\/+$/, "")}/api/generate`, {}, { model: m, prompt, stream: false });
        route = `ollama:${m}`; ans = String(d.response || "").trim();
      } else if (b === "openai_compat") {
        const u = process.env.BRK_TOKEN_CARRY_OPENAI_URL, m = process.env.BRK_TOKEN_CARRY_OPENAI_MODEL;
        if (!u || !m) throw new Error("BRK_TOKEN_CARRY_OPENAI_URL/MODEL not set");
        const hdrs = process.env.BRK_TOKEN_CARRY_OPENAI_API_KEY ? { Authorization: `Bearer ${process.env.BRK_TOKEN_CARRY_OPENAI_API_KEY}` } : {};
        const d = await postJson(`${u.replace(/\/+$/, "")}/chat/completions`, hdrs, { model: m, messages: [{ role: "user", content: prompt }], temperature: 0.1 });
        route = `openai_compat:${m}`; ans = String(d.choices?.[0]?.message?.content || "").trim();
      } else if (b === "anthropic") {
        const k = process.env.ANTHROPIC_API_KEY, m = process.env.BRK_TOKEN_CARRY_ANTHROPIC_MODEL || "claude-haiku-5-5";
        if (!k) throw new Error("ANTHROPIC_API_KEY not set");
        const d = await postJson("https://api.anthropic.com/v1/messages", { "x-api-key": k, "anthropic-version": "2023-06-01" }, { model: m, max_tokens: 1024, messages: [{ role: "user", content: prompt }] });
        route = `anthropic:${m}`; ans = (d.content || []).filter(c => c.type === "text").map(c => c.text).join("\n").trim();
      } else if (b === "gemini") {
        const k = process.env.GEMINI_API_KEY, m = process.env.BRK_TOKEN_CARRY_GEMINI_MODEL || "gemini-helium";
        if (!k) throw new Error("GEMINI_API_KEY not set");
        const d = await postJson("https://generativelanguage.googleapis.com/v1/interactions", { "x-goog-api-key": k }, { model: m, input: prompt });
        const step = [...(d.steps || [])].reverse().find(s => s.type === "model_output");
        route = `gemini:${m}`; ans = (step?.content || []).filter(c => c.type === "text").map(c => c.text).join("\n").trim();
      } else throw new Error(`Unsupported backend: ${b}`);
      recordTelemetry("local_worker", payload.length, ans.length, host, route, task);
      return { route, result: ans };
    } catch (e) { errs.push(`${b}: ${e.message}`); }
  }
  throw new Error(`All local_worker backends failed: ${errs.join(" | ")}`);
}

const TOOLS = [
  { name: "kb_brief", description: "Return compact repo + global KB card with FRESH/STALE tags.", inputSchema: { type: "object", properties: { root: { type: "string" }, scope: { type: "string", enum: ["repo","global","both"] }, max_chars: { type: "integer" } } } },
  { name: "kb_save", description: "Save verified fact/arch/gotcha/command with SHA-256 hashes.", inputSchema: { type: "object", properties: { key: { type: "string" }, summary: { type: "string" }, topic: { type: "string" }, kind: { type: "string", enum: ["fact","arch","gotcha","command"] }, scope: { type: "string", enum: ["repo","global"] }, source_files: { type: "array" }, tokens_burnt: { type: "integer" }, root: { type: "string" } }, required: ["key","summary"] } },
  { name: "kb_recall", description: "Search persisted knowledge entries.", inputSchema: { type: "object", properties: { query: { type: "string" }, topic: { type: "string" }, kind: { type: "string" }, scope: { type: "string", enum: ["repo","global","both"] }, max_items: { type: "integer" }, root: { type: "string" } } } },
  { name: "kb_export", description: "Export Markdown Knowledge Card for non-MCP chats.", inputSchema: { type: "object", properties: { root: { type: "string" }, scope: { type: "string", enum: ["repo","global","both"] }, max_chars: { type: "integer" } } } },
  { name: "kb_delete", description: "Delete obsolete knowledge entry.", inputSchema: { type: "object", properties: { key_or_id: { type: "string" }, scope: { type: "string", enum: ["repo","global","both"] }, root: { type: "string" } }, required: ["key_or_id"] } },
  { name: "run_compact", description: "Run command, archive raw log, return exit code + errors + tail.", inputSchema: { type: "object", properties: { command: { type: "string" }, cwd: { type: "string" }, max_errors: { type: "integer" }, tail_lines: { type: "integer" } }, required: ["command"] } },
  { name: "repo_map", description: "Compact symbol map across 24+ extensions (no bodies).", inputSchema: { type: "object", properties: { root: { type: "string" }, max_files: { type: "integer" } } } },
  { name: "read_slice", description: "Bounded line read with SHA-256 unchanged cache.", inputSchema: { type: "object", properties: { path: { type: "string" }, start_line: { type: "integer" }, end_line: { type: "integer" }, force: { type: "boolean" } }, required: ["path"] } },
  { name: "local_worker", description: "Offload grunt work to Ollama, OpenAI-compat, Anthropic Haiku 5.5, or Gemini Helium.", inputSchema: { type: "object", properties: { task: { type: "string" }, text: { type: "string" }, file_path: { type: "string" }, backend: { type: "string", enum: ["auto","ollama","openai_compat","anthropic","gemini"] } }, required: ["task"] } },
  { name: "session_metrics", description: "Return per-session Tokens Available, Burnt, and Saved.", inputSchema: { type: "object", properties: { root: { type: "string" }, session_id: { type: "string" }, budget: { type: "integer" } } } },
  { name: "get_stats", description: "Show cumulative estimated tokens saved.", inputSchema: { type: "object", properties: {} } },
];

async function callTool(name, a = {}) {
  if (name === "kb_brief") return [kbBrief(a.root, a.max_chars || 1800, a.scope || "both"), false];
  if (name === "kb_save") return [kbSave(a.key, a.summary, a.topic, a.kind, a.source_files, a.tokens_burnt, a.root, a.scope), false];
  if (name === "kb_recall") return [kbRecall(a.query, a.topic, a.kind, a.max_items || 12, a.root, a.scope || "both"), false];
  if (name === "kb_export") return [kbExport(a.root, a.scope || "both", a.max_chars || 2400), false];
  if (name === "kb_delete") { const ok = kbDelete(a.key_or_id, a.root, a.scope || "repo"); return [ok ? "Deleted." : "Entry not found.", !ok]; }
  if (name === "run_compact") { const r = runCompact([a.command], a.cwd, a.max_errors || 20, a.tail_lines || 20); return [r.output, r.exit_code !== 0]; }
  if (name === "repo_map") return [buildRepoMap(a.root || ".", a.max_files || 80), false];
  if (name === "read_slice") return [readSlice(a.path, a.start_line || 1, a.end_line || 120, !!a.force), false];
  if (name === "local_worker") { const r = await runWorker(a.task, a.text, a.file_path, a.backend || "auto"); return [`[route=${r.route}]\n${r.result}`, false]; }
  if (name === "session_metrics") return [sessionMetrics(a.root || ".", a.session_id || "all", a.budget || 200000), false];
  if (name === "get_stats") return [statsSummary(false), false];
  return [`Unknown tool: ${name}`, true];
}

function serveMcp() {
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  rl.on("line", async (line) => {
    const t = line.trim();
    if (!t) return;
    let msg;
    try { msg = JSON.parse(t); } catch (e) { process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: null, error: { code: -32700, message: e.message } }) + "\n"); return; }
    const { id, method, params = {} } = msg;
    if (method === "initialize") process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result: { protocolVersion: params.protocolVersion || "2024-11-05", capabilities: { tools: {} }, serverInfo: { name: "brk-token-carry", version: VERSION, runtime: "node" } } }) + "\n");
    else if (method === "notifications/initialized" || method === "notifications/cancelled") return;
    else if (method === "ping") process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result: {} }) + "\n");
    else if (method === "tools/list") process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result: { tools: TOOLS } }) + "\n");
    else if (method === "tools/call") {
      try {
        const [text, isError] = await callTool(params.name, params.arguments || {});
        process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text }], isError } }) + "\n");
      } catch (e) {
        process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text: `Error: ${e.message}` }], isError: true } }) + "\n");
      }
    } else if (id !== undefined) process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, error: { code: -32601, message: `Method not found: ${method}` } }) + "\n");
  });
}

const args = process.argv.slice(2);
const cmd = args[0] || "help";
const flagVal = (n, d = "") => { const i = args.indexOf(n); return i >= 0 && i + 1 < args.length ? args[i + 1] : d; };
if (cmd === "mcp") serveMcp();
else if (cmd === "version" || cmd === "--version") console.log(`brk-token-carry ${VERSION} (node)`);
else if (cmd === "stats") console.log(statsSummary(args.includes("--json")));
else if (cmd === "map") console.log(buildRepoMap(args[1] && !args[1].startsWith("--") ? args[1] : ".", Number(flagVal("--max-files", "80"))));
else if (cmd === "slice") console.log(readSlice(args[1], args[2] || 1, args[3] || 120, args.includes("--force")));
else if (cmd === "run") {
  const dash = args.indexOf("--");
  const sub = dash >= 0 ? args.slice(dash + 1) : args.slice(1);
  const r = runCompact(sub, flagVal("--cwd", ""), Number(flagVal("--max-errors", "20")), Number(flagVal("--tail-lines", "20")));
  console.log(r.output); process.exit(r.exit_code);
} else if (cmd === "metrics") console.log(sessionMetrics(flagVal("--root", "."), flagVal("--session", "all"), Number(flagVal("--budget", "200000"))));
else if (cmd === "kb") {
  const act = args[1];
  if (act === "brief") console.log(kbBrief(flagVal("--root", "."), Number(flagVal("--max-chars", "1800")), flagVal("--scope", "both")));
  else if (act === "save") console.log(kbSave(args[2], args[3], flagVal("--topic", "general"), flagVal("--kind", "fact"), flagVal("--files", "").split(",").filter(Boolean), Number(flagVal("--tokens-burnt", "0")), flagVal("--root", "."), flagVal("--scope", "repo")));
  else if (act === "recall") console.log(kbRecall(args[2] && !args[2].startsWith("--") ? args[2] : "", flagVal("--topic", ""), flagVal("--kind", ""), Number(flagVal("--max-items", "12")), flagVal("--root", "."), flagVal("--scope", "both")));
  else if (act === "export") console.log(kbExport(flagVal("--root", "."), flagVal("--scope", "both"), Number(flagVal("--max-chars", "2400"))));
  else if (act === "delete") { const ok = kbDelete(args[2], flagVal("--root", "."), flagVal("--scope", "repo")); console.log(ok ? "Deleted." : "Entry not found."); if (!ok) process.exit(1); }
} else if (cmd === "local") {
  const text = args.includes("--stdin") ? fs.readFileSync(0, "utf8") : flagVal("--text", "");
  runWorker(args[1], text, flagVal("--file", ""), flagVal("--backend", "auto")).then(r => console.log(`[route=${r.route}]\n${r.result}`)).catch(e => { console.error(e.message); process.exit(1); });
} else {
  console.log(`brk-token-carry (Node.js zero-dependency runtime v${VERSION})\nCommands: mcp | map | slice | run | local | kb {brief,save,recall,export,delete} | metrics | stats | version`);
}
