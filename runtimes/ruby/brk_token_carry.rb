#!/usr/bin/env ruby
# Zero-gem Ruby 2.6+ MCP server & CLI for brk-token-carry (shares all files with Python/Java/Go/Rust/Node).
require "digest"
require "fileutils"
require "json"
require "net/http"
require "open3"
require "pathname"
require "time"
require "uri"

VERSION = "1.3.0"
IGNORE_DIRS = %w[.git .hg .svn node_modules .venv venv __pycache__ dist build target .next .cache renders out coverage vendor Pods .dart_tool .terraform .brk-token-carry].freeze
CODE_EXTS = %w[.py .ts .tsx .mts .cts .js .jsx .mjs .cjs .java .kt .scala .go .rs .c .cc .cpp .cxx .h .hpp .cs .rb .php .swift .dart .ex .exs .lua .sh .bash .zsh .sql .tf .vue .svelte].freeze
SKIP_NAMES = %w[if for while switch catch return new try else end].freeze
KIND_ORDER = { "arch" => 0, "command" => 1, "gotcha" => 2, "fact" => 3 }.freeze

PATTERNS = {
  "py" => /^\s*(?:async\s+)?(?:class|def)\s+([A-Za-z_]\w*)/,
  "js" => /^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:class|function|interface|type)\s+([A-Za-z_]\w*)|^\s*(?:export\s+)?const\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>/,
  "java" => /^\s*(@(?:RestController|Controller|Service|Repository|Component|Configuration|GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|RequestMapping|SpringBootApplication)(?:\([^)]*\))?)|^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:final\s+)?(?:abstract\s+)?(?:sealed\s+)?(?:class|interface|enum|record)\s+([A-Za-z_]\w*)|^\s*(?:public|private|protected)\s+(?:static\s+)?(?:final\s+)?[A-Za-z0-9_<>,\[\]?\s]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:throws\s+[^{]+)?\{?\s*$/,
  "kt" => /^\s*(?:public|private|internal|protected|open|data|sealed|abstract|suspend)?\s*(?:class|interface|object|fun)\s+([A-Za-z_]\w*)/,
  "scala" => /^\s*(?:case\s+|sealed\s+|abstract\s+|final\s+)*(?:class|object|trait|def)\s+([A-Za-z_]\w*)/,
  "go" => /^(?:func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(|type\s+([A-Za-z_]\w*)\s+(?:struct|interface))/,
  "rs" => /^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait|impl)\s+([A-Za-z_]\w*)/,
  "cs" => /^\s*(?:public|private|protected|internal)?\s*(?:static\s+|async\s+|sealed\s+|abstract\s+|partial\s+)*(?:class|interface|struct|enum|record|namespace)\s+([A-Za-z_][\w.]*)/,
  "rb" => /^\s*(?:class|module|def)\s+([A-Za-z_][\w.:!?=]*)/,
  "php" => /^\s*(?:abstract\s+|final\s+)?(?:class|interface|trait|enum)\s+([A-Za-z_]\w*)|^\s*(?:public|private|protected)?\s*(?:static\s+)?function\s+([A-Za-z_]\w*)/,
  "swift" => /^\s*(?:public|private|internal|fileprivate|open)?\s*(?:final\s+)?(?:class|struct|enum|protocol|actor|func)\s+([A-Za-z_]\w*)/,
  "dart" => /^\s*(?:abstract\s+|sealed\s+|base\s+|mixin\s+)?(?:class|enum|extension)\s+([A-Za-z_]\w*)/,
  "ex" => /^\s*(?:defmodule|defprotocol|defp?)\s+([A-Za-z_][\w.]*)/,
  "lua" => /^\s*(?:local\s+)?function\s+([A-Za-z_][\w.:]*)/,
  "sh" => /^\s*(?:function\s+)?([A-Za-z_]\w*)\s*\(\s*\)\s*\{/,
  "sql" => /^\s*create\s+(?:or\s+replace\s+)?(?:temp(?:orary)?\s+)?(?:table|view|function|procedure|index|trigger)\s+(?:if\s+not\s+exists\s+)?([A-Za-z_][\w."]*)/i,
  "tf" => /^\s*(?:resource|data|module|variable|output)\s+"([^"]+)"(?:\s+"([^"]+)")?/,
  "c" => /^(?:class|struct|enum)\s+([A-Za-z_]\w*)|^[A-Za-z_][\w\s\*]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*\{/
}.freeze

EXT_FAM = {
  ".py" => "py", ".ts" => "js", ".tsx" => "js", ".mts" => "js", ".cts" => "js",
  ".js" => "js", ".jsx" => "js", ".mjs" => "js", ".cjs" => "js", ".vue" => "js", ".svelte" => "js",
  ".java" => "java", ".kt" => "kt", ".scala" => "scala", ".go" => "go", ".rs" => "rs",
  ".cs" => "cs", ".rb" => "rb", ".php" => "php", ".swift" => "swift", ".dart" => "dart",
  ".ex" => "ex", ".exs" => "ex", ".lua" => "lua", ".sh" => "sh", ".bash" => "sh", ".zsh" => "sh",
  ".sql" => "sql", ".tf" => "tf", ".c" => "c", ".cc" => "c", ".cpp" => "c", ".cxx" => "c", ".h" => "c", ".hpp" => "c"
}.freeze

def state_dir
  env = ENV["BRK_TOKEN_CARRY_HOME"].to_s.strip
  env.empty? ? File.join(Dir.home, ".brk-token-carry") : File.expand_path(env)
end

def now_iso
  Time.now.utc.iso8601
end

def est_tok(str)
  str.to_s.empty? ? 0 : [1, (str.length + 3) / 4].max
end

def sha12(bytes)
  Digest::SHA256.hexdigest(bytes)[0, 12]
end

def host_tag(explicit = nil)
  e = explicit.to_s.strip
  return e unless e.empty?
  env = ENV["BRK_TOKEN_CARRY_HOST"].to_s.strip
  env.empty? ? "ruby-cli" : env
end

def session_id(host = nil)
  env = ENV["BRK_TOKEN_CARRY_SESSION"].to_s.strip
  env.empty? ? "#{host_tag(host)}-#{Time.now.utc.strftime('%Y%m%d')}" : env
end

def record_telemetry(tool, raw_chars, sent_chars, host, route, note = "")
  FileUtils.mkdir_p(state_dir)
  raw_tok = [0, (raw_chars + 3) / 4].max
  sent_tok = [0, (sent_chars + 3) / 4].max
  ev = {
    "ts" => now_iso, "session_id" => session_id(host), "host" => host_tag(host),
    "tool" => tool, "route" => route, "raw_chars" => raw_chars, "sent_chars" => sent_chars,
    "raw_est_tokens" => raw_tok, "sent_est_tokens" => sent_tok,
    "saved_est_tokens" => [0, raw_tok - sent_tok].max
  }
  ev["note"] = note.to_s[0, 120] unless note.to_s.empty?
  File.open(File.join(state_dir, "telemetry.jsonl"), "a:UTF-8") { |f| f.puts(JSON.generate(ev)) }
rescue StandardError
  nil
end

def load_events
  tf = File.join(state_dir, "telemetry.jsonl")
  return [] unless File.exist?(tf)
  File.readlines(tf, encoding: "UTF-8").map do |ln|
    ln = ln.strip
    next nil if ln.empty?
    JSON.parse(ln) rescue nil
  end.compact
end

def stats_summary(as_json = false)
  events = load_events
  by_host = Hash.new { |h, k| h[k] = { "calls" => 0, "raw" => 0, "sent" => 0, "saved" => 0 } }
  by_tool = Hash.new { |h, k| h[k] = { "calls" => 0, "raw" => 0, "sent" => 0, "saved" => 0 } }
  calls = raw = sent = saved = 0
  events.each do |e|
    r = e["raw_est_tokens"].to_i
    s = e["sent_est_tokens"].to_i
    sv = e["saved_est_tokens"].to_i
    h = e["host"] || "unknown"
    t = e["tool"] || "unknown"
    calls += 1; raw += r; sent += s; saved += sv
    [by_host[h], by_tool[t]].each { |b| b["calls"] += 1; b["raw"] += r; b["sent"] += s; b["saved"] += sv }
  end
  pct = raw > 0 ? ((saved * 100.0) / raw).round(1) : 0.0
  if as_json
    return JSON.pretty_generate({ "calls" => calls, "raw_est_tokens" => raw, "sent_est_tokens" => sent, "saved_est_tokens" => saved, "pct_saved" => pct, "by_host" => by_host, "by_tool" => by_tool })
  end
  return "No telemetry recorded yet." if calls == 0
  lines = ["brk-token-carry Telemetry Summary (est. ~4 chars/token)", "=" * 54, "Total Calls : #{calls}", "Raw Tokens  : #{raw}", "Sent Tokens : #{sent}", "Saved Tokens: #{saved} (#{pct}%)", "", "By Tool:"]
  by_tool.sort_by { |_, b| -b["saved"] }.each do |k, b|
    p = b["raw"] > 0 ? ((b["saved"] * 100.0) / b["raw"]).round(1) : 0.0
    lines << format("  - %-18s calls=%-4d raw=%7d sent=%7d saved=%7d (%.1f%%)", k, b["calls"], b["raw"], b["sent"], b["saved"], p)
  end
  lines.push("", "By Host:")
  by_host.sort_by { |_, b| -b["saved"] }.each do |k, b|
    p = b["raw"] > 0 ? ((b["saved"] * 100.0) / b["raw"]).round(1) : 0.0
    lines << format("  - %-18s calls=%-4d saved=%7d (%.1f%%)", k, b["calls"], b["saved"], p)
  end
  lines.join("\n")
end

def session_metrics(root = ".", sid = "all", budget = 200_000)
  b = [1, budget.to_i].max
  events = load_events
  filtered = (!sid.to_s.empty? && sid != "all") ? events.select { |e| (e["session_id"] || "#{e['host']}-s1") == sid } : events
  raw = filtered.inject(0) { |a, e| a + e["raw_est_tokens"].to_i }
  burnt = filtered.inject(0) { |a, e| a + e["sent_est_tokens"].to_i }
  saved = filtered.inject(0) { |a, e| a + e["saved_est_tokens"].to_i }
  avail = [0, b - burnt].max
  pct_used = [100.0, (burnt * 100.0) / b].min.round(1)
  pct_saved = raw > 0 ? ((saved * 100.0) / raw).round(1) : 0.0
  [
    "[brk-token-carry Session Metrics | session=#{sid || 'all'} | project=#{File.basename(File.expand_path(root))}]",
    "Tokens Available : #{avail} / #{b} (#{(100.0 - pct_used).round(1)}% left)",
    "Tokens Burnt     : #{burnt} (#{pct_used}% of budget)",
    "Tokens Saved     : #{saved} (#{pct_saved}% vs #{raw} raw est.)",
    "Calls            : #{filtered.length}"
  ].join("\n")
end

def compact_text(raw, max_errors = 20, tail_lines = 20, max_chars = 3200)
  cleaned = raw.to_s.gsub(/\e\[[;?0-9]*[a-zA-Z]/, "").tr("\r", "\n")
  raw_lines = cleaned.split("\n")
  lines = []; prev = nil; dup = 0; noise = 0
  raw_lines.each do |ln|
    next if ln.strip.empty?
    if ln.match?(/^\s*(?:frame=\s*\d+|\d{1,3}%|Downloading|Progress|Extracting|at (?:java\.base|jdk\.internal|org\.springframework\.aop|org\.apache\.catalina)[\/.])/)
      noise += 1; next
    end
    if ln == prev
      dup += 1; next
    end
    if dup > 0
      lines << "  ... (repeated #{dup} more time(s))"; dup = 0
    end
    lines << ln; prev = ln
  end
  lines << "  ... (repeated #{dup} more time(s))" if dup > 0
  errs = []
  lines.each do |ln|
    if ln.match?(/(error|exception|failed|failure|fatal|panic|caused by:|traceback|\bwarn(?:ing)?\b|\[ERROR\]|\[WARNING\]|not found|cannot find)/i)
      s = ln[0, 240]
      errs << s unless errs.include?(s)
      break if errs.length >= max_errors
    end
  end
  out = ["[lines=#{raw_lines.length} filtered_noise=#{noise}]"]
  unless errs.empty?
    out << "ERRORS/WARNINGS:"
    errs.each { |e| out << "  #{e}" }
  end
  out << "TAIL:"
  lines.last([1, tail_lines].max).each { |ln| out << "  #{ln[0, 220]}" }
  text = out.join("\n")
  text.length > max_chars ? "#{text[0, max_chars]}\n... [truncated]" : text
end

def run_compact(argv, cwd = nil, max_errors = 20, tail_lines = 20, host = nil)
  opts = {}
  opts[:chdir] = cwd if cwd && !cwd.empty?
  out, status = argv.length == 1 ? Open3.capture2e(argv[0], opts) : Open3.capture2e(*argv, opts)
  code = status.exitstatus || 1
  log_dir = File.join(state_dir, "logs")
  FileUtils.mkdir_p(log_dir)
  log_path = File.join(log_dir, "cmd_#{(Time.now.to_f * 1000).to_i}.log")
  File.write(log_path, out, encoding: "UTF-8")
  res = "[exit=#{code} | raw_log=#{log_path}]\n#{compact_text(out, max_errors, tail_lines)}"
  record_telemetry("run_compact", out.length, res.length, host, "ruby-exec", argv.join(" "))
  [code, res]
end

def collect_code(dir, out = [])
  Dir.children(dir).sort.each do |name|
    p = File.join(dir, name)
    if File.directory?(p)
      next if IGNORE_DIRS.include?(name) || name.start_with?(".")
      collect_code(p, out)
    elsif CODE_EXTS.include?(File.extname(name).downcase)
      out << p
    end
  end
  out
rescue StandardError
  out
end

def build_repo_map(root = ".", max_files = 80, host = nil)
  base = File.expand_path(root.to_s.empty? ? "." : root)
  files = collect_code(base)
  raw_chars = 0; lines = []
  files.each_with_index do |f, i|
    if i >= max_files
      lines << "... [capped at #{max_files} files]"; break
    end
    text = File.read(f, encoding: "UTF-8", invalid: :replace, undef: :replace) rescue next
    raw_chars += text.length
    ext = File.extname(f).downcase
    fam = EXT_FAM[ext] || "c"
    pat = PATTERNS[fam]
    syms = []
    text.each_line.with_index(1) do |ln, idx|
      m = pat.match(ln)
      next unless m
      groups = m.captures.compact
      name = fam == "tf" ? groups.join(".") : groups.first
      syms << "L#{idx} #{name}" if name && !SKIP_NAMES.include?(name)
    end
    rel = Pathname.new(f).relative_path_from(Pathname.new(base)).to_s
    lcnt = text.count("\n") + 1
    if syms.empty?
      lines << "#{rel} (#{lcnt}L)"
    else
      extra = syms.length > 20 ? "; +#{syms.length - 20} more" : ""
      lines << "#{rel} (#{lcnt}L): #{syms.first(20).join('; ')}#{extra}"
    end
  end
  res = lines.empty? ? "No matching source files found under #{base}" : lines.join("\n")
  record_telemetry("repo_map", raw_chars, res.length, host, "ruby-map", File.basename(base))
  res
end

def read_slice(path_str, start_line = 1, end_line = 120, force = false, host = nil)
  p = File.expand_path(path_str)
  text = File.read(p, encoding: "UTF-8", invalid: :replace, undef: :replace)
  rows = text.split("\n", -1)
  s = [1, start_line.to_i].max
  e = [rows.length, [s, end_line.to_i].max].min
  body = (s..e).map { |i| "#{i}: #{rows[i - 1]}" }.join("\n")
  digest = sha12(body)
  key = "#{p}:#{s}-#{e}"
  cf = File.join(state_dir, "slice_cache.json")
  cache = File.exist?(cf) ? (JSON.parse(File.read(cf, encoding: "UTF-8")) rescue {}) : {}
  if !force && cache[key] == digest
    msg = "UNCHANGED (cached sha256=#{digest}) #{File.basename(p)}:#{s}-#{e} — reuse earlier context or pass force=true."
    record_telemetry("read_slice", [text.length, body.length].max, msg.length, host, "slice-cache", File.basename(p))
    return msg
  end
  cache[key] = digest
  FileUtils.mkdir_p(state_dir)
  File.write(cf, "#{JSON.pretty_generate(cache)}\n", encoding: "UTF-8")
  out = "[#{File.basename(p)} L#{s}-L#{e}/#{rows.length} sha256=#{digest}]\n#{body}"
  record_telemetry("read_slice", text.length, out.length, host, "slice-read", File.basename(p))
  out
end

def kb_path(base, sc)
  sc == "global" ? File.join(state_dir, "global_kb.json") : File.join(base, ".brk-token-carry", "kb.json")
end

def load_kb(base, sc)
  s = sc == "global" ? "global" : "repo"
  kp = kb_path(base, s)
  empty = { "schema_version" => 2, "scope" => s, "project" => s == "global" ? "GLOBAL" : File.basename(base), "updated_at" => now_iso, "total_origin_tokens_invested" => 0, "total_carry_forward_tokens_saved" => 0, "entries" => [] }
  return empty unless File.exist?(kp)
  d = JSON.parse(File.read(kp, encoding: "UTF-8")) rescue empty
  d["entries"].is_a?(Array) ? d : empty
end

def save_kb(data, base, sc)
  s = sc == "global" ? "global" : "repo"
  kp = kb_path(base, s)
  FileUtils.mkdir_p(File.dirname(kp))
  data["scope"] = s; data["updated_at"] = now_iso
  File.write(kp, "#{JSON.pretty_generate(data)}\n", encoding: "UTF-8")
  kp
end

def entry_status(base, e)
  fh = e["file_hashes"] || {}
  stale = []
  fh.each do |fp, old_h|
    target = Pathname.new(fp).absolute? ? fp : File.join(base, fp)
    if !File.file?(target) || sha12(File.binread(target)) != old_h
      stale << (Pathname.new(fp).absolute? ? File.basename(fp) : fp)
    end
  end
  stale.empty? ? ["FRESH", []] : ["STALE", stale]
end

def kb_save(key, summary, topic = "general", kind = "fact", files = [], tokens_burnt = 0, root = ".", scope = "repo", host = nil)
  sc = scope == "global" ? "global" : "repo"
  base = File.expand_path(root.to_s.empty? ? "." : root)
  ckey = key.to_s.strip.downcase.gsub(/[^a-z0-9._:-]+/, "-").gsub(/\A-+|-+\z/, "")
  ckey = "note" if ckey.empty?
  csum = summary.to_s.strip.gsub(/\s+/, " ")[0, 360]
  rels = []; fh = {}
  Array(files).each do |sf|
    ap = File.expand_path(sf)
    rel = sc == "global" ? ap : Pathname.new(ap).relative_path_from(Pathname.new(base)).to_s
    rels << rel
    fh[rel] = sha12(File.binread(ap)) if File.file?(ap)
  end
  data = load_kb(base, sc)
  origin = [0, tokens_burnt.to_i].max
  nkind = KIND_ORDER.key?(kind) ? kind : "fact"
  existing = data["entries"].find { |e| e["key"] == ckey }
  if existing
    prev = existing["tokens_burnt_origin"].to_i
    existing.merge!("topic" => topic, "kind" => nkind, "summary" => csum, "source_files" => rels, "file_hashes" => fh, "scope" => sc, "updated_at" => now_iso, "updated_by_host" => host_tag(host))
    if origin > prev
      existing["tokens_burnt_origin"] = origin
      data["total_origin_tokens_invested"] = data["total_origin_tokens_invested"].to_i + (origin - prev)
    end
    action = "updated"; entry = existing
  else
    action = "saved"
    entry = { "id" => format("%s_%03d", sc == "global" ? "gkb" : "kb", data["entries"].length + 1), "key" => ckey, "scope" => sc, "topic" => topic, "kind" => nkind, "summary" => csum, "source_files" => rels, "file_hashes" => fh, "created_by_host" => host_tag(host), "updated_at" => now_iso, "hits" => 0, "tokens_burnt_origin" => origin, "tokens_saved_total" => 0 }
    data["entries"] << entry
    data["total_origin_tokens_invested"] = data["total_origin_tokens_invested"].to_i + origin
  end
  kp = save_kb(data, base, sc)
  "#{action.upcase} [#{sc}] #{entry['id']} (#{entry['key']}) -> #{kp}"
end

def load_scoped(base, scope = "both")
  list = scope == "repo" ? ["repo"] : scope == "global" ? ["global"] : %w[repo global]
  stores = {}; items = []
  list.each { |sc| d = load_kb(base, sc); stores[sc] = d; d["entries"].each { |e| items << [sc, e] } }
  [items, stores]
end

def format_scoped(base, items)
  origin = 0
  lines = items.map do |sc, e|
    st, sf = entry_status(base, e)
    origin += e["tokens_burnt_origin"].to_i
    tag = st == "STALE" ? "STALE: #{sf.first(2).join(', ')}" : "FRESH"
    "- [#{sc == 'global' ? 'GLOBAL' : 'REPO'}] [#{tag}] (#{e['kind'] || 'fact'}/#{e['topic'] || 'general'}) #{e['key']}: #{e['summary']}"
  end
  [lines.join("\n"), origin]
end

def kb_brief(root = ".", max_chars = 1800, scope = "both", host = nil)
  base = File.expand_path(root.to_s.empty? ? "." : root)
  items, stores = load_scoped(base, scope)
  return "No KB yet for #{File.basename(base)}." if items.empty?
  items.sort_by! { |sc, e| [sc == "repo" ? 0 : 1, KIND_ORDER[e["kind"]] || 9, -e["hits"].to_i] }
  chosen = []; used = 0; fresh = 0; stale = 0
  items.each do |it|
    est = it[1]["key"].length + it[1]["summary"].length + 46
    break if !chosen.empty? && used + est > max_chars
    entry_status(base, it[1])[0] == "STALE" ? stale += 1 : fresh += 1
    chosen << it; used += est
  end
  body, origin = format_scoped(base, chosen)
  saved = [0, origin - est_tok(body)].max
  dirty = []
  chosen.each { |sc, e| e["hits"] = e["hits"].to_i + 1; dirty << sc unless dirty.include?(sc) }
  dirty.each do |sc|
    sc_orig = chosen.select { |s, _| s == sc }.inject(0) { |a, (_, e)| a + e["tokens_burnt_origin"].to_i }
    stores[sc]["total_carry_forward_tokens_saved"] = stores[sc]["total_carry_forward_tokens_saved"].to_i + (saved * sc_orig / origin.to_f).round if origin > 0
    save_kb(stores[sc], base, sc)
  end
  total_all = stores.values.inject(0) { |a, d| a + d["total_carry_forward_tokens_saved"].to_i }
  out = "[KB BRIEF (#{scope}): #{File.basename(base)} | #{chosen.length}/#{items.length} entries | fresh=#{fresh} stale=#{stale} | total_saved_all_sessions≈#{total_all} tok]\n#{body}"
  record_telemetry("kb_brief", [out.length, origin * 4].max, out.length, host, "kb-#{scope}", File.basename(base))
  out
end

def kb_recall(query = "", topic = "", kind = "", max_items = 12, root = ".", scope = "both", host = nil)
  base = File.expand_path(root.to_s.empty? ? "." : root)
  items, = load_scoped(base, scope)
  return "Knowledge base empty." if items.empty?
  terms = query.to_s.downcase.split(/\W+/).reject(&:empty?)
  picked = items.map do |sc, e|
    next nil if !topic.to_s.empty? && e["topic"].to_s.downcase != topic.downcase
    next nil if !kind.to_s.empty? && e["kind"].to_s.downcase != kind.downcase
    hay = "#{e['key']} #{e['topic']} #{e['summary']}".downcase
    score = terms.empty? ? 1 : terms.inject(0) { |a, t| a + (e["key"].to_s.downcase.include?(t) ? 2 : (hay.include?(t) ? 1 : 0)) }
    score > 0 ? [score, sc, e] : nil
  end.compact.sort_by { |x| -x[0] }.first(max_items).map { |_, sc, e| [sc, e] }
  return "No KB entries matched query='#{query}'." if picked.empty?
  body, origin = format_scoped(base, picked)
  out = "[KB RECALL (#{scope}): #{picked.length}/#{items.length} entries | origin_invested≈#{origin} tok | carry_saved≈#{[0, origin - est_tok(body)].max} tok]\n#{body}"
  record_telemetry("kb_recall", [out.length, origin * 4].max, out.length, host, "kb-#{scope}", query)
  out
end

def kb_export(root = ".", scope = "both", _max_chars = 2400, host = nil)
  base = File.expand_path(root.to_s.empty? ? "." : root)
  items, = load_scoped(base, scope)
  return "No KB entries found for #{File.basename(base)}." if items.empty?
  body, origin = format_scoped(base, items.first(20))
  card = "# brk-token-carry Knowledge Card — #{File.basename(base)} (scope=#{scope})\n> Paste once into ANY model.\n\n#{body}\n"
  record_telemetry("kb_export", [card.length, origin * 4].max, card.length, host, "kb-export-#{scope}", File.basename(base))
  card
end

def kb_delete(key_or_id, root = ".", scope = "repo")
  base = File.expand_path(root.to_s.empty? ? "." : root)
  list = scope == "both" ? %w[repo global] : [scope == "global" ? "global" : "repo"]
  removed = false
  list.each do |sc|
    d = load_kb(base, sc)
    kept = d["entries"].reject { |e| e["key"] == key_or_id || e["id"] == key_or_id }
    if kept.length < d["entries"].length
      d["entries"] = kept; save_kb(d, base, sc); removed = true
    end
  end
  removed
end

def post_json(url_str, headers, body_obj)
  uri = URI.parse(url_str)
  http = Net::HTTP.new(uri.host, uri.port)
  http.use_ssl = (uri.scheme == "https")
  http.read_timeout = 60
  req = Net::HTTP::Post.new(uri.request_uri, { "Content-Type" => "application/json" }.merge(headers))
  req.body = JSON.generate(body_obj)
  resp = http.request(req)
  raise "HTTP #{resp.code}: #{resp.body.to_s[0, 200]}" unless resp.code.to_i.between?(200, 299)
  JSON.parse(resp.body)
end

def run_worker(task, text = "", file_path = "", backend = "auto", host = nil)
  payload = !file_path.to_s.empty? ? File.read(file_path, encoding: "UTF-8") : text.to_s
  prompt = "Task: #{task}\nBe ultra-concise and factual. Return ONLY the requested answer.\n\nINPUT:\n#{payload[0, 40_000]}"
  order = (backend.to_s.empty? || backend == "auto") ? %w[ollama openai_compat anthropic gemini] : [backend]
  errs = []
  order.each do |b|
    begin
      case b
      when "ollama"
        m = ENV["BRK_TOKEN_CARRY_OLLAMA_MODEL"] || "qwen2.5:7b"
        base = (ENV["OLLAMA_HOST"] || "http://127.0.0.1:11434").sub(/\/+\z/, "")
        d = post_json("#{base}/api/generate", {}, { "model" => m, "prompt" => prompt, "stream" => false })
        ans = d["response"].to_s.strip; route = "ollama:#{m}"
      when "openai_compat"
        u = ENV["BRK_TOKEN_CARRY_OPENAI_URL"].to_s; m = ENV["BRK_TOKEN_CARRY_OPENAI_MODEL"].to_s
        raise "BRK_TOKEN_CARRY_OPENAI_URL/MODEL not set" if u.empty? || m.empty?
        hdrs = ENV["BRK_TOKEN_CARRY_OPENAI_API_KEY"].to_s.empty? ? {} : { "Authorization" => "Bearer #{ENV['BRK_TOKEN_CARRY_OPENAI_API_KEY']}" }
        d = post_json("#{u.sub(/\/+\z/, '')}/chat/completions", hdrs, { "model" => m, "messages" => [{ "role" => "user", "content" => prompt }], "temperature" => 0.1 })
        ans = d.dig("choices", 0, "message", "content").to_s.strip; route = "openai_compat:#{m}"
      when "anthropic"
        k = ENV["ANTHROPIC_API_KEY"].to_s; m = ENV["BRK_TOKEN_CARRY_ANTHROPIC_MODEL"] || "claude-haiku-5-5"
        raise "ANTHROPIC_API_KEY not set" if k.empty?
        d = post_json("https://api.anthropic.com/v1/messages", { "x-api-key" => k, "anthropic-version" => "2023-06-01" }, { "model" => m, "max_tokens" => 1024, "messages" => [{ "role" => "user", "content" => prompt }] })
        ans = Array(d["content"]).select { |c| c["type"] == "text" }.map { |c| c["text"] }.join("\n").strip; route = "anthropic:#{m}"
      when "gemini"
        k = ENV["GEMINI_API_KEY"].to_s; m = ENV["BRK_TOKEN_CARRY_GEMINI_MODEL"] || "gemini-helium"
        raise "GEMINI_API_KEY not set" if k.empty?
        d = post_json("https://generativelanguage.googleapis.com/v1/interactions", { "x-goog-api-key" => k }, { "model" => m, "input" => prompt })
        step = Array(d["steps"]).reverse.find { |s| s["type"] == "model_output" }
        ans = step ? Array(step["content"]).select { |c| c["type"] == "text" }.map { |c| c["text"] }.join("\n").strip : ""
        route = "gemini:#{m}"
      else
        raise "Unsupported backend: #{b}"
      end
      record_telemetry("local_worker", payload.length, ans.length, host, route, task)
      return [route, ans]
    rescue StandardError => e
      errs << "#{b}: #{e.message}"
    end
  end
  raise "All local_worker backends failed: #{errs.join(' | ')}"
end

TOOLS = [
  { "name" => "kb_brief", "description" => "Return compact repo + global KB card with FRESH/STALE tags.", "inputSchema" => { "type" => "object", "properties" => { "root" => { "type" => "string" }, "scope" => { "type" => "string", "enum" => %w[repo global both] }, "max_chars" => { "type" => "integer" } } } },
  { "name" => "kb_save", "description" => "Save verified fact/arch/gotcha/command with SHA-256 hashes.", "inputSchema" => { "type" => "object", "properties" => { "key" => { "type" => "string" }, "summary" => { "type" => "string" }, "topic" => { "type" => "string" }, "kind" => { "type" => "string", "enum" => %w[fact arch gotcha command] }, "scope" => { "type" => "string", "enum" => %w[repo global] }, "source_files" => { "type" => "array" }, "tokens_burnt" => { "type" => "integer" }, "root" => { "type" => "string" } }, "required" => %w[key summary] } },
  { "name" => "kb_recall", "description" => "Search persisted knowledge entries.", "inputSchema" => { "type" => "object", "properties" => { "query" => { "type" => "string" }, "topic" => { "type" => "string" }, "kind" => { "type" => "string" }, "scope" => { "type" => "string", "enum" => %w[repo global both] }, "max_items" => { "type" => "integer" }, "root" => { "type" => "string" } } } },
  { "name" => "kb_export", "description" => "Export Markdown Knowledge Card for non-MCP chats.", "inputSchema" => { "type" => "object", "properties" => { "root" => { "type" => "string" }, "scope" => { "type" => "string", "enum" => %w[repo global both] }, "max_chars" => { "type" => "integer" } } } },
  { "name" => "kb_delete", "description" => "Delete obsolete knowledge entry.", "inputSchema" => { "type" => "object", "properties" => { "key_or_id" => { "type" => "string" }, "scope" => { "type" => "string", "enum" => %w[repo global both] }, "root" => { "type" => "string" } }, "required" => ["key_or_id"] } },
  { "name" => "run_compact", "description" => "Run command, archive raw log, return exit code + errors + tail.", "inputSchema" => { "type" => "object", "properties" => { "command" => { "type" => "string" }, "cwd" => { "type" => "string" }, "max_errors" => { "type" => "integer" }, "tail_lines" => { "type" => "integer" } }, "required" => ["command"] } },
  { "name" => "repo_map", "description" => "Compact symbol map across 24+ extensions (no bodies).", "inputSchema" => { "type" => "object", "properties" => { "root" => { "type" => "string" }, "max_files" => { "type" => "integer" } } } },
  { "name" => "read_slice", "description" => "Bounded line read with SHA-256 unchanged cache.", "inputSchema" => { "type" => "object", "properties" => { "path" => { "type" => "string" }, "start_line" => { "type" => "integer" }, "end_line" => { "type" => "integer" }, "force" => { "type" => "boolean" } }, "required" => ["path"] } },
  { "name" => "local_worker", "description" => "Offload grunt work to Ollama, OpenAI-compat, Anthropic Haiku 5.5, or Gemini Helium.", "inputSchema" => { "type" => "object", "properties" => { "task" => { "type" => "string" }, "text" => { "type" => "string" }, "file_path" => { "type" => "string" }, "backend" => { "type" => "string", "enum" => %w[auto ollama openai_compat anthropic gemini] } }, "required" => ["task"] } },
  { "name" => "session_metrics", "description" => "Return per-session Tokens Available, Burnt, and Saved.", "inputSchema" => { "type" => "object", "properties" => { "root" => { "type" => "string" }, "session_id" => { "type" => "string" }, "budget" => { "type" => "integer" } } } },
  { "name" => "get_stats", "description" => "Show cumulative estimated tokens saved.", "inputSchema" => { "type" => "object", "properties" => {} } }
].freeze

def call_tool(name, a)
  case name
  when "kb_brief" then [kb_brief(a["root"] || ".", (a["max_chars"] || 1800).to_i, a["scope"] || "both"), false]
  when "kb_save" then [kb_save(a["key"], a["summary"], a["topic"] || "general", a["kind"] || "fact", a["source_files"], a["tokens_burnt"] || 0, a["root"] || ".", a["scope"] || "repo"), false]
  when "kb_recall" then [kb_recall(a["query"] || "", a["topic"] || "", a["kind"] || "", (a["max_items"] || 12).to_i, a["root"] || ".", a["scope"] || "both"), false]
  when "kb_export" then [kb_export(a["root"] || ".", a["scope"] || "both", (a["max_chars"] || 2400).to_i), false]
  when "kb_delete" then ok = kb_delete(a["key_or_id"], a["root"] || ".", a["scope"] || "repo"); [ok ? "Deleted." : "Entry not found.", !ok]
  when "run_compact" then code, out = run_compact([a["command"]], a["cwd"], (a["max_errors"] || 20).to_i, (a["tail_lines"] || 20).to_i); [out, code != 0]
  when "repo_map" then [build_repo_map(a["root"] || ".", (a["max_files"] || 80).to_i), false]
  when "read_slice" then [read_slice(a["path"], (a["start_line"] || 1).to_i, (a["end_line"] || 120).to_i, !!a["force"]), false]
  when "local_worker" then route, ans = run_worker(a["task"], a["text"], a["file_path"], a["backend"] || "auto"); ["[route=#{route}]\n#{ans}", false]
  when "session_metrics" then [session_metrics(a["root"] || ".", a["session_id"] || "all", (a["budget"] || 200_000).to_i), false]
  when "get_stats" then [stats_summary(false), false]
  else ["Unknown tool: #{name}", true]
  end
end

def serve_mcp
  $stdout.sync = true
  $stdin.each_line do |line|
    t = line.strip
    next if t.empty?
    begin
      msg = JSON.parse(t)
    rescue StandardError => e
      puts JSON.generate({ "jsonrpc" => "2.0", "id" => nil, "error" => { "code" => -32700, "message" => e.message } })
      next
    end
    id = msg["id"]
    method = msg["method"]
    params = msg["params"] || {}
    case method
    when "initialize"
      puts JSON.generate({ "jsonrpc" => "2.0", "id" => id, "result" => { "protocolVersion" => params["protocolVersion"] || "2024-11-05", "capabilities" => { "tools" => {} }, "serverInfo" => { "name" => "brk-token-carry", "version" => VERSION, "runtime" => "ruby" } } })
    when "notifications/initialized", "notifications/cancelled" then next
    when "ping" then puts JSON.generate({ "jsonrpc" => "2.0", "id" => id, "result" => {} })
    when "tools/list" then puts JSON.generate({ "jsonrpc" => "2.0", "id" => id, "result" => { "tools" => TOOLS } })
    when "tools/call"
      begin
        text, is_err = call_tool(params["name"], params["arguments"] || {})
        puts JSON.generate({ "jsonrpc" => "2.0", "id" => id, "result" => { "content" => [{ "type" => "text", "text" => text }], "isError" => is_err } })
      rescue StandardError => e
        puts JSON.generate({ "jsonrpc" => "2.0", "id" => id, "result" => { "content" => [{ "type" => "text", "text" => "Error: #{e.message}" }], "isError" => true } })
      end
    else
      puts JSON.generate({ "jsonrpc" => "2.0", "id" => id, "error" => { "code" => -32601, "message" => "Method not found: #{method}" } }) unless id.nil?
    end
  end
end

def flag_val(args, name, default = "")
  i = args.index(name)
  (i && i + 1 < args.length) ? args[i + 1] : default
end

cmd = ARGV[0] || "help"
case cmd
when "mcp" then serve_mcp
when "version", "--version" then puts "brk-token-carry #{VERSION} (ruby)"
when "stats" then puts stats_summary(ARGV.include?("--json"))
when "map" then puts build_repo_map((ARGV[1] && !ARGV[1].start_with?("--")) ? ARGV[1] : ".", flag_val(ARGV, "--max-files", "80").to_i)
when "slice" then puts read_slice(ARGV[1], flag_val(ARGV, "--start", ARGV[2] || 1), flag_val(ARGV, "--end", ARGV[3] || 120), ARGV.include?("--force"))
when "run"
  dash = ARGV.index("--")
  sub = dash ? ARGV[(dash + 1)..-1] : ARGV[1..-1]
  code, out = run_compact(sub, flag_val(ARGV, "--cwd", nil), flag_val(ARGV, "--max-errors", "20").to_i, flag_val(ARGV, "--tail-lines", "20").to_i)
  puts out; exit(code)
when "metrics" then puts session_metrics(flag_val(ARGV, "--root", "."), flag_val(ARGV, "--session", "all"), flag_val(ARGV, "--budget", "200000").to_i)
when "kb"
  act = ARGV[1]
  case act
  when "brief" then puts kb_brief(flag_val(ARGV, "--root", "."), flag_val(ARGV, "--max-chars", "1800").to_i, flag_val(ARGV, "--scope", "both"))
  when "save" then puts kb_save(ARGV[2], ARGV[3], flag_val(ARGV, "--topic", "general"), flag_val(ARGV, "--kind", "fact"), flag_val(ARGV, "--files", "").split(",").reject(&:empty?), flag_val(ARGV, "--tokens-burnt", "0").to_i, flag_val(ARGV, "--root", "."), flag_val(ARGV, "--scope", "repo"))
  when "recall" then puts kb_recall((ARGV[2] && !ARGV[2].start_with?("--")) ? ARGV[2] : "", flag_val(ARGV, "--topic", ""), flag_val(ARGV, "--kind", ""), flag_val(ARGV, "--max-items", "12").to_i, flag_val(ARGV, "--root", "."), flag_val(ARGV, "--scope", "both"))
  when "export" then puts kb_export(flag_val(ARGV, "--root", "."), flag_val(ARGV, "--scope", "both"), flag_val(ARGV, "--max-chars", "2400").to_i)
  when "delete"
    ok = kb_delete(ARGV[2], flag_val(ARGV, "--root", "."), flag_val(ARGV, "--scope", "repo"))
    puts(ok ? "Deleted." : "Entry not found."); exit(ok ? 0 : 1)
  end
when "local"
  text = ARGV.include?("--stdin") ? $stdin.read : flag_val(ARGV, "--text", "")
  route, ans = run_worker(ARGV[1], text, flag_val(ARGV, "--file", ""), flag_val(ARGV, "--backend", "auto"))
  puts "[route=#{route}]\n#{ans}"
else
  puts "brk-token-carry (Ruby zero-gem runtime v#{VERSION})\nCommands: mcp | map | slice | run | local | kb {brief,save,recall,export,delete} | metrics | stats | version"
end
