package brktokencarry;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileVisitResult;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Shared telemetry, log compactor, Java/Spring-aware repo_map, and SHA-256 slice cache. */
public final class Core {
    private static final Pattern ANSI = Pattern.compile("\\u001B\\[[;?0-9]*[a-zA-Z]");
    private static final Pattern PROGRESS = Pattern.compile("^\\s*(?:frame=\\s*\\d+|\\d{1,3}%|\\[=+>*-*\\]|Downloading|Progress|Extracting|Building \\d+/\\d+).*$");
    private static final Pattern ERR_LINE = Pattern.compile(
        "(?i)(error|exception|failed|failure|fatal|panic|caused by:|traceback|\\bwarn(?:ing)?\\b|\\[ERROR\\]|\\[WARNING\\]|undefined|not found|cannot find|compilation failed)"
    );
    private static final Pattern FRAMEWORK_NOISE = Pattern.compile(
        "^\\s*at\\s+(?:java\\.base/|java\\.lang\\.reflect\\.|jdk\\.internal\\.|org\\.springframework\\.aop\\.|org\\.springframework\\.cglib\\.|org\\.apache\\.catalina\\.).*$"
    );
    private static final Set<String> IGNORES = Set.of(
        ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__",
        "dist", "build", "target", ".next", ".cache", "renders", "out", "coverage", ".brk-token-carry"
    );
    private static final Set<String> CODE_EXTS = Set.of(
        ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".java", ".kt", ".go", ".rs", ".c", ".cpp", ".h"
    );
    private static final Pattern PY_PAT = Pattern.compile("^\\s*(?:async\\s+)?(?:class|def)\\s+([A-Za-z_]\\w*)");
    private static final Pattern JS_PAT = Pattern.compile("^\\s*(?:export\\s+)?(?:default\\s+)?(?:async\\s+)?(?:class|function|interface|type)\\s+([A-Za-z_]\\w*)|^\\s*(?:export\\s+)?const\\s+([A-Za-z_]\\w*)\\s*=\\s*(?:async\\s*)?(?:\\([^)]*\\)|[A-Za-z_]\\w*)\\s*=>");
    private static final Pattern JAVA_ANN = Pattern.compile("^\\s*@(RestController|Controller|Service|Repository|Component|Configuration|GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|RequestMapping|SpringBootApplication)(?:\\(([^)]*)\\))?");
    private static final Pattern JAVA_TYPE = Pattern.compile("^\\s*(?:public|private|protected)?\\s*(?:static\\s+)?(?:final\\s+)?(?:abstract\\s+)?(?:sealed\\s+)?(?:class|interface|enum|record)\\s+([A-Za-z_]\\w*)");
    private static final Pattern JAVA_METH = Pattern.compile("^\\s*(?:public|private|protected)\\s+(?:static\\s+)?(?:final\\s+)?(?:synchronized\\s+)?[A-Za-z0-9_<>,\\[\\]?\\s]+\\s+([A-Za-z_]\\w*)\\s*\\([^;]*\\)\\s*(?:throws\\s+[^{]+)?\\{?\\s*$");
    private static final Pattern KT_PAT = Pattern.compile("^\\s*(?:public|private|internal|protected|open|data|sealed|abstract|suspend)?\\s*(?:class|interface|object|fun)\\s+([A-Za-z_]\\w*)");
    private static final Pattern GO_PAT = Pattern.compile("^(?:func\\s+(?:\\([^)]+\\)\\s*)?([A-Za-z_]\\w*)\\s*\\(|type\\s+([A-Za-z_]\\w*)\\s+(?:struct|interface))");
    private static final Pattern RS_PAT = Pattern.compile("^\\s*(?:pub(?:\\([^)]*\\))?\\s+)?(?:async\\s+)?(?:fn|struct|enum|trait|impl)\\s+([A-Za-z_]\\w*)");
    private static final Pattern C_PAT = Pattern.compile("^(?:class|struct|enum)\\s+([A-Za-z_]\\w*)|^[A-Za-z_][\\w\\s\\*]+\\s+([A-Za-z_]\\w*)\\s*\\([^;]*\\)\\s*\\{");
    private static final Set<String> BAD_NAMES = Set.of("if", "for", "while", "switch", "catch", "return", "new", "try", "else");

    private Core() {}

    public static Path stateDir() {
        String env = System.getenv("BRK_TOKEN_CARRY_HOME");
        if (env != null && !env.isBlank()) return Paths.get(env).toAbsolutePath().normalize();
        return Paths.get(System.getProperty("user.home"), ".brk-token-carry");
    }

    public static Path telemetryFile() {
        return stateDir().resolve("telemetry.jsonl");
    }

    public static Path sliceCacheFile() {
        return stateDir().resolve("slice_cache.json");
    }

    public static String nowIso() {
        return DateTimeFormatter.ISO_INSTANT.format(Instant.now().truncatedTo(java.time.temporal.ChronoUnit.SECONDS));
    }

    public static int estimateTokens(String text) {
        if (text == null || text.isEmpty()) return 0;
        return Math.max(1, (text.length() + 3) / 4);
    }

    public static String sha256Hex12(byte[] data) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] h = md.digest(data);
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < 6; i++) sb.append(String.format("%02x", h[i]));
            return sb.toString();
        } catch (Exception e) {
            throw new RuntimeException(e);
        }
    }

    public static String hostTag(String explicit) {
        if (explicit != null && !explicit.isBlank()) return explicit;
        String env = System.getenv("BRK_TOKEN_CARRY_HOST");
        return (env != null && !env.isBlank()) ? env : "java-cli";
    }

    public static void recordTelemetry(String tool, int rawChars, int sentChars, String host, String route, String note) {
        try {
            Files.createDirectories(stateDir());
            int rawTok = Math.max(0, (rawChars + 3) / 4);
            int sentTok = Math.max(0, (sentChars + 3) / 4);
            int savedTok = Math.max(0, rawTok - sentTok);
            Map<String, Object> ev = new LinkedHashMap<>();
            ev.put("ts", nowIso());
            ev.put("host", hostTag(host));
            ev.put("tool", tool);
            ev.put("route", route == null ? "java" : route);
            ev.put("raw_chars", rawChars);
            ev.put("sent_chars", sentChars);
            ev.put("raw_est_tokens", rawTok);
            ev.put("sent_est_tokens", sentTok);
            ev.put("saved_est_tokens", savedTok);
            if (note != null && !note.isBlank()) {
                ev.put("note", note.length() > 120 ? note.substring(0, 120) : note);
            }
            Files.writeString(
                telemetryFile(),
                Json.stringify(ev) + "\n",
                StandardCharsets.UTF_8,
                StandardOpenOption.CREATE,
                StandardOpenOption.APPEND
            );
        } catch (IOException ignored) {}
    }

    public static String statsSummary(boolean asJson) {
        Path tf = telemetryFile();
        long calls = 0, raw = 0, sent = 0, saved = 0;
        Map<String, long[]> byHost = new HashMap<>();
        Map<String, long[]> byTool = new HashMap<>();
        if (Files.exists(tf)) {
            try {
                for (String ln : Files.readAllLines(tf, StandardCharsets.UTF_8)) {
                    ln = ln.trim();
                    if (ln.isEmpty()) continue;
                    try {
                        Map<String, Object> ev = Json.asObject(Json.parse(ln));
                        long r = Json.asLong(ev.get("raw_est_tokens"), 0);
                        long s = Json.asLong(ev.get("sent_est_tokens"), 0);
                        long sv = Json.asLong(ev.get("saved_est_tokens"), 0);
                        String h = Json.asString(ev.get("host"), "unknown");
                        String t = Json.asString(ev.get("tool"), "unknown");
                        calls++;
                        raw += r;
                        sent += s;
                        saved += sv;
                        long[] hb = byHost.computeIfAbsent(h, k -> new long[4]);
                        long[] tb = byTool.computeIfAbsent(t, k -> new long[4]);
                        hb[0]++; hb[1] += r; hb[2] += s; hb[3] += sv;
                        tb[0]++; tb[1] += r; tb[2] += s; tb[3] += sv;
                    } catch (RuntimeException ignored) {}
                }
            } catch (IOException ignored) {}
        }
        double pct = raw > 0 ? Math.round((saved * 1000.0) / raw) / 10.0 : 0.0;
        if (asJson) {
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("calls", calls);
            out.put("raw_est_tokens", raw);
            out.put("sent_est_tokens", sent);
            out.put("saved_est_tokens", saved);
            out.put("pct_saved", pct);
            Map<String, Object> bh = new LinkedHashMap<>();
            byHost.forEach((k, v) -> {
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("calls", v[0]); m.put("raw", v[1]); m.put("sent", v[2]); m.put("saved", v[3]);
                bh.put(k, m);
            });
            Map<String, Object> bt = new LinkedHashMap<>();
            byTool.forEach((k, v) -> {
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("calls", v[0]); m.put("raw", v[1]); m.put("sent", v[2]); m.put("saved", v[3]);
                bt.put(k, m);
            });
            out.put("by_host", bh);
            out.put("by_tool", bt);
            return Json.stringifyPretty(out);
        }
        if (calls == 0) return "No telemetry recorded yet. Run `brk-token-carry run -- <cmd>` or call an MCP tool.";
        StringBuilder sb = new StringBuilder();
        sb.append("brk-token-carry Telemetry Summary (est. ~4 chars/token)\n");
        sb.append("=".repeat(54)).append('\n');
        sb.append(String.format("Total Calls : %d%n", calls));
        sb.append(String.format("Raw Tokens  : %,d%n", raw));
        sb.append(String.format("Sent Tokens : %,d%n", sent));
        sb.append(String.format("Saved Tokens: %,d (%.1f%%)%n%nBy Tool:%n", saved, pct));
        byTool.entrySet().stream()
            .sorted((a, b) -> Long.compare(b.getValue()[3], a.getValue()[3]))
            .forEach(e -> {
                long[] v = e.getValue();
                double p = v[1] > 0 ? Math.round((v[3] * 1000.0) / v[1]) / 10.0 : 0.0;
                sb.append(String.format("  - %-18s calls=%-4d raw=%,7d sent=%,7d saved=%,7d (%.1f%%)%n", e.getKey(), v[0], v[1], v[2], v[3], p));
            });
        sb.append("\nBy Host:\n");
        byHost.entrySet().stream()
            .sorted((a, b) -> Long.compare(b.getValue()[3], a.getValue()[3]))
            .forEach(e -> {
                long[] v = e.getValue();
                double p = v[1] > 0 ? Math.round((v[3] * 1000.0) / v[1]) / 10.0 : 0.0;
                sb.append(String.format("  - %-18s calls=%-4d saved=%,7d (%.1f%%)%n", e.getKey(), v[0], v[3], p));
            });
        return sb.toString().stripTrailing();
    }

    public static String compactText(String raw, int maxErrors, int tailLines, int maxChars) {
        String cleaned = ANSI.matcher(raw == null ? "" : raw).replaceAll("").replace("\r", "\n");
        String[] rawLines = cleaned.split("\n", -1);
        List<String> lines = new ArrayList<>();
        String prev = null;
        int dupCount = 0;
        int noiseSkipped = 0;
        for (String ln : rawLines) {
            if (ln.isBlank()) continue;
            if (PROGRESS.matcher(ln).matches() || FRAMEWORK_NOISE.matcher(ln).matches()) {
                noiseSkipped++;
                continue;
            }
            if (ln.equals(prev)) {
                dupCount++;
                continue;
            }
            if (dupCount > 0) {
                lines.add("  ... (repeated " + dupCount + " more time(s))");
                dupCount = 0;
            }
            lines.add(ln);
            prev = ln;
        }
        if (dupCount > 0) lines.add("  ... (repeated " + dupCount + " more time(s))");

        Set<String> errors = new LinkedHashSet<>();
        for (String ln : lines) {
            if (ERR_LINE.matcher(ln).find()) {
                errors.add(ln.length() > 240 ? ln.substring(0, 240) : ln);
                if (errors.size() >= maxErrors) break;
            }
        }
        StringBuilder sb = new StringBuilder();
        sb.append("[lines=").append(rawLines.length).append(" filtered_noise=").append(noiseSkipped).append("]\n");
        if (!errors.isEmpty()) {
            sb.append("ERRORS/WARNINGS:\n");
            for (String e : errors) sb.append("  ").append(e).append('\n');
        }
        int start = Math.max(0, lines.size() - Math.max(1, tailLines));
        sb.append("TAIL:\n");
        for (int i = start; i < lines.size(); i++) {
            String ln = lines.get(i);
            sb.append("  ").append(ln.length() > 220 ? ln.substring(0, 220) : ln).append('\n');
        }
        String out = sb.toString().stripTrailing();
        if (out.length() > maxChars) out = out.substring(0, maxChars) + "\n... [truncated]";
        return out;
    }

    public static Map<String, Object> runCompact(List<String> cmd, String cwd, int maxErrors, int tailLines, String host) {
        try {
            ProcessBuilder pb;
            if (cmd.size() == 1) {
                boolean win = System.getProperty("os.name", "").toLowerCase(Locale.ROOT).contains("win");
                pb = win ? new ProcessBuilder("cmd.exe", "/c", cmd.get(0)) : new ProcessBuilder("/bin/sh", "-c", cmd.get(0));
            } else {
                pb = new ProcessBuilder(cmd);
            }
            if (cwd != null && !cwd.isBlank()) pb.directory(Paths.get(cwd).toFile());
            pb.redirectErrorStream(true);
            Process p = pb.start();
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            try (InputStream in = p.getInputStream()) {
                in.transferTo(baos);
            }
            int code = p.waitFor();
            String raw = baos.toString(StandardCharsets.UTF_8);

            Path logDir = stateDir().resolve("logs");
            Files.createDirectories(logDir);
            String stamp = DateTimeFormatter.ofPattern("yyyyMMdd_HHmmss_SSS").withZone(ZoneOffset.UTC).format(Instant.now());
            Path logFile = logDir.resolve("cmd_" + stamp + ".log");
            Files.writeString(logFile, raw, StandardCharsets.UTF_8);

            String compact = compactText(raw, maxErrors, tailLines, 3200);
            String output = "[exit=" + code + " | raw_log=" + logFile + "]\n" + compact;
            recordTelemetry("run_compact", raw.length(), output.length(), host, "java-exec", String.join(" ", cmd));

            Map<String, Object> res = new LinkedHashMap<>();
            res.put("exit_code", code);
            res.put("log_path", logFile.toString());
            res.put("output", output);
            return res;
        } catch (Exception e) {
            throw new RuntimeException("run_compact failed: " + e.getMessage(), e);
        }
    }

    public static String buildRepoMap(String root, int maxFiles, String host) {
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        List<Path> files = new ArrayList<>();
        try {
            Files.walkFileTree(base, new SimpleFileVisitor<>() {
                @Override
                public FileVisitResult preVisitDirectory(Path dir, BasicFileAttributes attrs) {
                    if (!dir.equals(base)) {
                        String name = dir.getFileName().toString();
                        if (IGNORES.contains(name) || name.startsWith(".")) return FileVisitResult.SKIP_SUBTREE;
                    }
                    return FileVisitResult.CONTINUE;
                }
                @Override
                public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) {
                    String name = file.getFileName().toString();
                    int dot = name.lastIndexOf('.');
                    if (dot >= 0 && CODE_EXTS.contains(name.substring(dot).toLowerCase(Locale.ROOT))) {
                        files.add(file);
                    }
                    return FileVisitResult.CONTINUE;
                }
            });
        } catch (IOException ignored) {}
        files.sort(Comparator.comparing(Path::toString));

        int rawChars = 0;
        List<String> lines = new ArrayList<>();
        int count = 0;
        for (Path f : files) {
            if (count >= maxFiles) {
                lines.add("... [capped at " + maxFiles + " files]");
                break;
            }
            try {
                String text = Files.readString(f, StandardCharsets.UTF_8);
                rawChars += text.length();
                String name = f.getFileName().toString();
                String ext = name.substring(name.lastIndexOf('.')).toLowerCase(Locale.ROOT);
                List<String> syms = extractSymbols(text, ext);
                int lineCnt = text.isEmpty() ? 1 : text.split("\n", -1).length;
                String rel = base.relativize(f).toString().replace('\\', '/');
                if (!syms.isEmpty()) {
                    List<String> shown = syms.size() > 20 ? syms.subList(0, 20) : syms;
                    String extra = syms.size() > 20 ? "; +" + (syms.size() - 20) + " more" : "";
                    lines.add(rel + " (" + lineCnt + "L): " + String.join("; ", shown) + extra);
                } else {
                    lines.add(rel + " (" + lineCnt + "L)");
                }
                count++;
            } catch (IOException ignored) {}
        }
        String result = lines.isEmpty() ? "No matching source files found under " + base : String.join("\n", lines);
        recordTelemetry("repo_map", rawChars, result.length(), host, "java-map", base.getFileName() == null ? "" : base.getFileName().toString());
        return result;
    }

    private static List<String> extractSymbols(String text, String ext) {
        List<String> out = new ArrayList<>();
        String[] rows = text.split("\n", -1);
        for (int i = 0; i < rows.length; i++) {
            String line = rows[i];
            int ln = i + 1;
            if (ext.equals(".java")) {
                Matcher ma = JAVA_ANN.matcher(line);
                if (ma.find()) {
                    String ann = "@" + ma.group(1) + (ma.group(2) != null && !ma.group(2).isBlank() ? "(" + ma.group(2).trim() + ")" : "");
                    out.add("L" + ln + " " + ann);
                    continue;
                }
                Matcher mt = JAVA_TYPE.matcher(line);
                if (mt.find()) {
                    out.add("L" + ln + " " + mt.group(1));
                    continue;
                }
                Matcher mm = JAVA_METH.matcher(line);
                if (mm.find()) {
                    String name = mm.group(1);
                    if (!BAD_NAMES.contains(name)) out.add("L" + ln + " " + name + "()");
                }
                continue;
            }
            Pattern pat = switch (ext) {
                case ".py" -> PY_PAT;
                case ".kt" -> KT_PAT;
                case ".go" -> GO_PAT;
                case ".rs" -> RS_PAT;
                case ".ts", ".tsx", ".js", ".jsx", ".mjs" -> JS_PAT;
                default -> C_PAT;
            };
            Matcher m = pat.matcher(line);
            if (m.find()) {
                String sym = null;
                for (int g = 1; g <= m.groupCount(); g++) {
                    if (m.group(g) != null) { sym = m.group(g); break; }
                }
                if (sym != null && !BAD_NAMES.contains(sym)) out.add("L" + ln + " " + sym);
            }
        }
        return out;
    }

    public static String readSlice(String pathStr, int startLine, int endLine, boolean force, String host) {
        try {
            Path p = Paths.get(pathStr).toAbsolutePath().normalize();
            byte[] rawBytes = Files.readAllBytes(p);
            String text = new String(rawBytes, StandardCharsets.UTF_8);
            String[] lines = text.split("\n", -1);
            int s = Math.max(1, startLine);
            int e = Math.min(lines.length, Math.max(s, endLine));
            StringBuilder sliceBuf = new StringBuilder();
            for (int i = s; i <= e; i++) {
                sliceBuf.append(i).append(": ").append(lines[i - 1]);
                if (i < e) sliceBuf.append('\n');
            }
            String body = sliceBuf.toString();
            String digest = sha256Hex12(body.getBytes(StandardCharsets.UTF_8));
            String key = p + ":" + s + "-" + e;

            Map<String, Object> cache = new LinkedHashMap<>();
            Path cf = sliceCacheFile();
            if (Files.exists(cf)) {
                try { cache = Json.asObject(Json.parse(Files.readString(cf, StandardCharsets.UTF_8))); }
                catch (RuntimeException ignored) {}
            }
            if (!force && digest.equals(Json.asString(cache.get(key), ""))) {
                String msg = "UNCHANGED (cached sha256=" + digest + ") " + p.getFileName() + ":" + s + "-" + e + " — reuse earlier context or pass force=true.";
                recordTelemetry("read_slice", Math.max(text.length(), body.length()), msg.length(), host, "slice-cache", p.getFileName().toString());
                return msg;
            }
            cache.put(key, digest);
            Files.createDirectories(stateDir());
            Files.writeString(cf, Json.stringifyPretty(cache) + "\n", StandardCharsets.UTF_8);
            String out = "[" + p.getFileName() + " L" + s + "-L" + e + "/" + lines.length + " sha256=" + digest + "]\n" + body;
            recordTelemetry("read_slice", text.length(), out.length(), host, "slice-read", p.getFileName().toString());
            return out;
        } catch (IOException ex) {
            throw new RuntimeException("read_slice failed: " + ex.getMessage(), ex);
        }
    }
}
