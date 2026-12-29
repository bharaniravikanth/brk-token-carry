package brktokencarry;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/** Shared SQLite (WAL + FTS5) Knowledge Base via system `sqlite3` CLI — zero JAR deps, safe hex-escaped SQL. */
public final class KnowledgeStore {
    private static final Set<String> KINDS = Set.of("fact", "arch", "gotcha", "command");
    private static final Map<String, Integer> KIND_ORDER = Map.of("arch", 0, "command", 1, "gotcha", 2, "fact", 3);
    private static final String SCHEMA_SQL = """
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
        INSERT OR IGNORE INTO meta(k, v) VALUES('schema_version', '4');
        INSERT OR IGNORE INTO meta(k, v) VALUES('total_origin_tokens_invested', '0');
        INSERT OR IGNORE INTO meta(k, v) VALUES('total_carry_forward_tokens_saved', '0');
        """;

    private static final java.util.regex.Pattern SECRET_RE = java.util.regex.Pattern.compile(
        "(?i)(?:sk-[a-zA-Z0-9_-]{16,}|sk-ant-[a-zA-Z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|"
        + "ghp_[a-zA-Z0-9]{20,}|github_pat_[a-zA-Z0-9_]{20,}|xox[baprs]-[a-zA-Z0-9-]{16,}|"
        + "(?:bearer\\s+|api[_-]?key[\"']?\\s*[:=]\\s*[\"']?)[a-zA-Z0-9._-]{16,})"
    );

    public static boolean autoPersistEnabled() {
        String val = System.getenv("BRK_TOKEN_CARRY_AUTO_PERSIST");
        if (val == null || val.isBlank()) return true;
        String low = val.trim().toLowerCase(Locale.ROOT);
        return !Set.of("0", "false", "no", "off").contains(low);
    }

    private static String redact(String s, int maxChars) {
        String clean = SECRET_RE.matcher(s == null ? "" : s).replaceAll("[REDACTED]");
        return clean.length() <= maxChars ? clean : clean.substring(0, maxChars) + "\n...[truncated]";
    }

    public static void logExchange(String tool, String queryText, String resultText, String root, String scope, String host) {
        if (!autoPersistEnabled()) return;
        try {
            String sc = "global".equals(scope) ? "global" : "repo";
            Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
            Path db = kbPath(base, sc);
            ensureDb(db);
            String now = Core.nowIso();
            String sql = "INSERT INTO query_log(ts,session_id,host,tool,query_text,result_text,raw_est_tokens,sent_est_tokens) VALUES("
                + sqlText(now) + "," + sqlText(activeSessionId(host)) + "," + sqlText(Core.hostTag(host)) + ","
                + sqlText(tool) + "," + sqlText(redact(queryText, 2000)) + "," + sqlText(redact(resultText, 4000)) + ","
                + Core.estimateTokens(queryText) + "," + Core.estimateTokens(resultText) + ");"
                + " INSERT OR REPLACE INTO meta(k,v) VALUES('updated_at'," + sqlText(now) + ");";
            runSql(db, sql, false);
        } catch (RuntimeException ignored) {}
    }

    private KnowledgeStore() {}

    public static Path kbPath(Path base, String scope) {
        return "global".equals(scope)
            ? Core.stateDir().resolve("global_kb.db")
            : base.resolve(".brk-token-carry").resolve("kb.db");
    }

    private static String sqlText(String s) {
        byte[] b = (s == null ? "" : s).getBytes(StandardCharsets.UTF_8);
        if (b.length == 0) return "''";
        StringBuilder sb = new StringBuilder("CAST(X'");
        for (byte x : b) sb.append(String.format("%02x", x & 0xff));
        sb.append("' AS TEXT)");
        return sb.toString();
    }

    private static String activeSessionId(String host) {
        String env = System.getenv("BRK_TOKEN_CARRY_SESSION");
        if (env != null && !env.isBlank()) return env.trim();
        return Core.hostTag(host) + "-" + Core.nowIso().substring(0, 10).replace("-", "");
    }

    private static String runSql(Path db, String sql, boolean jsonMode) {
        try {
            Files.createDirectories(db.getParent());
            List<String> cmd = jsonMode
                ? List.of("sqlite3", "-bail", "-json", db.toString())
                : List.of("sqlite3", "-bail", db.toString());
            ProcessBuilder pb = new ProcessBuilder(cmd);
            pb.redirectErrorStream(true);
            Process p = pb.start();
            try (OutputStream os = p.getOutputStream()) {
                os.write((sql + "\n").getBytes(StandardCharsets.UTF_8));
            }
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            try (InputStream in = p.getInputStream()) { in.transferTo(baos); }
            int code = p.waitFor();
            String out = baos.toString(StandardCharsets.UTF_8).trim();
            if (code != 0) throw new RuntimeException("sqlite3 error (" + code + "): " + out);
            return out;
        } catch (IOException | InterruptedException e) {
            throw new RuntimeException("sqlite3 failed on " + db + ": " + e.getMessage(), e);
        }
    }

    private static void ensureDb(Path db) {
        runSql(db, SCHEMA_SQL, false);
    }

    private static List<Map<String, Object>> queryRows(Path db, String selectSql) {
        ensureDb(db);
        String out = runSql(db, selectSql, true);
        if (out.isBlank()) return List.of();
        int idx = out.indexOf('[');
        if (idx < 0) return List.of();
        List<Map<String, Object>> res = new ArrayList<>();
        for (Object o : Json.asArray(Json.parse(out.substring(idx)))) res.add(Json.asObject(o));
        return res;
    }

    private static String getMeta(Path db, String key, String def) {
        List<Map<String, Object>> rows = queryRows(db, "SELECT v FROM meta WHERE k=" + sqlText(key) + ";");
        return rows.isEmpty() ? def : Json.asString(rows.get(0).get("v"), def);
    }

    private static String fileHash(Path base, String relOrAbs) {
        Path p = Paths.get(relOrAbs);
        if (!p.isAbsolute()) p = base.resolve(p);
        try {
            if (!Files.isRegularFile(p)) return null;
            return Core.sha256Hex12(Files.readAllBytes(p));
        } catch (IOException e) {
            return null;
        }
    }

    private static String entryStatus(Path base, Map<String, Object> row, List<String> staleOut) {
        Map<String, Object> fh = Json.asObject(Json.parse(Json.asString(row.get("file_hashes_json"), "{}")));
        if (fh.isEmpty()) return "FRESH";
        for (Map.Entry<String, Object> e : fh.entrySet()) {
            String cur = fileHash(base, e.getKey());
            if (!Json.asString(e.getValue(), "").equals(cur)) {
                Path fp = Paths.get(e.getKey());
                staleOut.add(fp.isAbsolute() ? fp.getFileName().toString() : e.getKey());
            }
        }
        return staleOut.isEmpty() ? "FRESH" : "STALE";
    }

    private record Scoped(String scope, Map<String, Object> row) {}

    public static Map<String, Object> save(
        String key, String summary, String topic, String kind, List<String> sourceFiles,
        int tokensBurnt, String root, String scope, String host
    ) {
        String sc = "global".equals(scope) ? "global" : "repo";
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        Path db = kbPath(base, sc);
        ensureDb(db);

        String normKind = KINDS.contains(kind) ? kind : "fact";
        String normTopic = (topic == null || topic.isBlank()) ? "general" : topic.trim();
        String cleanSum = summary.trim().replaceAll("\\s+", " ");
        if (cleanSum.length() > 360) cleanSum = cleanSum.substring(0, 360);
        String cleanKey = key.trim().toLowerCase(Locale.ROOT).replaceAll("[^a-z0-9._:-]+", "-").replaceAll("^-+|-+$", "");
        if (cleanKey.isEmpty()) cleanKey = "note";

        List<String> rels = new ArrayList<>();
        Map<String, Object> fhashes = new LinkedHashMap<>();
        if (sourceFiles != null) {
            for (String sf : sourceFiles) {
                Path sp = Paths.get(sf).toAbsolutePath().normalize();
                String rel = ("global".equals(sc) || !sp.startsWith(base)) ? sp.toString() : base.relativize(sp).toString().replace('\\', '/');
                rels.add(rel);
                String h = fileHash(base, rel);
                if (h != null) fhashes.put(rel, h);
            }
        }
        List<Map<String, Object>> ex = queryRows(db, "SELECT id, tokens_burnt_origin FROM entries WHERE key=" + sqlText(cleanKey) + ";");
        long origin = Math.max(0, tokensBurnt);
        String now = Core.nowIso();
        String htag = Core.hostTag(host);
        String action, eid;
        if (!ex.isEmpty()) {
            eid = Json.asString(ex.get(0).get("id"), "kb_001");
            long prev = Json.asLong(ex.get(0).get("tokens_burnt_origin"), 0);
            long newOrig = Math.max(prev, origin);
            long curTot = Long.parseLong(getMeta(db, "total_origin_tokens_invested", "0"));
            String sql = "UPDATE entries SET topic=" + sqlText(normTopic) + ", kind=" + sqlText(normKind)
                + ", summary=" + sqlText(cleanSum) + ", source_files_json=" + sqlText(Json.stringify(rels))
                + ", file_hashes_json=" + sqlText(Json.stringify(fhashes)) + ", updated_by_host=" + sqlText(htag)
                + ", updated_at=" + sqlText(now) + ", scope=" + sqlText(sc) + ", tokens_burnt_origin=" + newOrig
                + " WHERE key=" + sqlText(cleanKey) + ";"
                + " INSERT OR REPLACE INTO meta(k,v) VALUES('total_origin_tokens_invested'," + sqlText(String.valueOf(curTot + Math.max(0, newOrig - prev))) + ");"
                + " INSERT OR REPLACE INTO meta(k,v) VALUES('updated_at'," + sqlText(now) + ");";
            runSql(db, sql, false);
            action = "updated";
        } else {
            long cnt = Json.asLong(queryRows(db, "SELECT COUNT(*) AS c FROM entries;").get(0).get("c"), 0);
            eid = ("global".equals(sc) ? "gkb_" : "kb_") + String.format("%03d", cnt + 1);
            long curTot = Long.parseLong(getMeta(db, "total_origin_tokens_invested", "0"));
            String sql = "INSERT INTO entries(id,key,scope,topic,kind,summary,source_files_json,file_hashes_json,created_by_host,updated_by_host,updated_at,hits,tokens_burnt_origin,tokens_saved_total) VALUES("
                + sqlText(eid) + "," + sqlText(cleanKey) + "," + sqlText(sc) + "," + sqlText(normTopic) + "," + sqlText(normKind) + "," + sqlText(cleanSum)
                + "," + sqlText(Json.stringify(rels)) + "," + sqlText(Json.stringify(fhashes)) + "," + sqlText(htag) + "," + sqlText(htag) + "," + sqlText(now) + ",0," + origin + ",0);"
                + " INSERT OR REPLACE INTO meta(k,v) VALUES('total_origin_tokens_invested'," + sqlText(String.valueOf(curTot + origin)) + ");"
                + " INSERT OR REPLACE INTO meta(k,v) VALUES('updated_at'," + sqlText(now) + ");";
            runSql(db, sql, false);
            action = "saved";
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("action", action);
        out.put("scope", sc);
        out.put("entry", Map.of("id", eid, "key", cleanKey));
        out.put("kb_path", db.toString());
        return out;
    }

    public static boolean delete(String keyOrId, String root, String scope) {
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        List<String> scopes = "both".equals(scope) ? List.of("repo", "global") : List.of("global".equals(scope) ? "global" : "repo");
        boolean removed = false;
        for (String sc : scopes) {
            Path db = kbPath(base, sc);
            if (!Files.exists(db)) continue;
            long before = Json.asLong(queryRows(db, "SELECT COUNT(*) AS c FROM entries;").get(0).get("c"), 0);
            runSql(db, "DELETE FROM entries WHERE key=" + sqlText(keyOrId) + " OR id=" + sqlText(keyOrId) + ";", false);
            long after = Json.asLong(queryRows(db, "SELECT COUNT(*) AS c FROM entries;").get(0).get("c"), 0);
            if (after < before) removed = true;
        }
        return removed;
    }

    public static String confirm(boolean keep, String scope, String root, String host) {
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        String sid = activeSessionId(host);
        String sc = (scope == null || scope.isBlank()) ? "repo" : scope;
        if (keep) {
            for (String s : List.of("repo", "global")) {
                Path db = kbPath(base, s);
                if (!Files.exists(db)) continue;
                runSql(db, "INSERT OR REPLACE INTO session_confirmations(session_id,scope,decision,decided_at) VALUES("
                    + sqlText(sid) + "," + sqlText(s) + ",'keep'," + sqlText(Core.nowIso()) + ");", false);
            }
            return "CONFIRMED [KEEP | session=" + sid + "]\n" + brief(root, 1800, "both", host, false);
        }
        List<String> targets = "both".equals(sc) ? List.of("repo", "global") : List.of("global".equals(sc) ? "global" : "repo");
        long deleted = 0;
        for (String s : targets) {
            Path db = kbPath(base, s);
            if (!Files.exists(db)) continue;
            deleted += Json.asLong(queryRows(db, "SELECT COUNT(*) AS c FROM entries;").get(0).get("c"), 0);
            deleted += Json.asLong(queryRows(db, "SELECT COUNT(*) AS c FROM query_log;").get(0).get("c"), 0);
            runSql(db, "DELETE FROM entries; DELETE FROM query_log; INSERT OR REPLACE INTO meta(k,v) VALUES('total_origin_tokens_invested','0'); INSERT OR REPLACE INTO meta(k,v) VALUES('total_carry_forward_tokens_saved','0'); INSERT OR REPLACE INTO session_confirmations(session_id,scope,decision,decided_at) VALUES("
                + sqlText(sid) + "," + sqlText(s) + ",'clean'," + sqlText(Core.nowIso()) + "); VACUUM;", false);
        }
        return "CLEANED [session=" + sid + " | scope=" + sc + " | deleted=" + deleted + " entries]";
    }

    private static long formatEntries(Path base, List<Scoped> items, StringBuilder sb) {
        long originSum = 0;
        for (int i = 0; i < items.size(); i++) {
            Scoped s = items.get(i);
            List<String> stale = new ArrayList<>();
            String status = entryStatus(base, s.row, stale);
            String scTag = "global".equals(s.scope) ? "[GLOBAL]" : "[REPO]";
            String stTag = "STALE".equals(status) ? "[STALE: " + String.join(", ", stale.subList(0, Math.min(2, stale.size()))) + "]" : "[FRESH]";
            if (i > 0) sb.append('\n');
            sb.append("- ").append(scTag).append(' ').append(stTag).append(" (")
              .append(Json.asString(s.row.get("kind"), "fact")).append('/')
              .append(Json.asString(s.row.get("topic"), "general")).append(") ")
              .append(Json.asString(s.row.get("key"), "")).append(": ")
              .append(Json.asString(s.row.get("summary"), ""));
            originSum += Json.asLong(s.row.get("tokens_burnt_origin"), 0);
        }
        return originSum;
    }

    public static String brief(String root, int maxChars, String scope, String host) {
        return brief(root, maxChars, scope, host, true);
    }

    public static String brief(String root, int maxChars, String scope, String host, boolean requireConfirm) {
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        String norm = (scope == null || scope.isBlank()) ? "both" : scope;
        String sid = activeSessionId(host);
        List<String> scopes = "both".equals(norm) ? List.of("repo", "global") : List.of("global".equals(norm) ? "global" : "repo");
        List<Scoped> items = new ArrayList<>();
        int repoCnt = 0, globCnt = 0, fresh = 0, stale = 0;
        boolean unconfirmed = false;
        long totalSavedAll = 0;
        for (String sc : scopes) {
            Path db = kbPath(base, sc);
            if (!Files.exists(db)) continue;
            List<Map<String, Object>> rows = queryRows(db, "SELECT * FROM entries;");
            if (!rows.isEmpty() && requireConfirm) {
                List<Map<String, Object>> dec = queryRows(db, "SELECT decision FROM session_confirmations WHERE session_id=" + sqlText(sid) + ";");
                if (dec.isEmpty()) unconfirmed = true;
            }
            totalSavedAll += Long.parseLong(getMeta(db, "total_carry_forward_tokens_saved", "0"));
            for (Map<String, Object> r : rows) {
                items.add(new Scoped(sc, r));
                if ("repo".equals(sc)) repoCnt++; else globCnt++;
                List<String> sf = new ArrayList<>();
                if ("STALE".equals(entryStatus(base, r, sf))) stale++; else fresh++;
            }
        }
        if (requireConfirm && unconfirmed && !items.isEmpty()) {
            return "[CONFIRM_REQUIRED | session=" + sid + " | repo=" + repoCnt + " global=" + globCnt + " notes (fresh=" + fresh + " stale=" + stale + ")]\n"
                + "Saved SQLite knowledge exists from previous sessions. Ask the user: 'Continue with saved knowledge?' "
                + "Then call `kb_confirm(keep=true)` to load & reuse it, OR `kb_confirm(keep=false, scope=\"repo\")` to wipe the DB.";
        }
        if (items.isEmpty()) return "No KB yet for " + base.getFileName() + " (scope=" + norm + "). Call `kb_save` once to persist understanding.";

        items.sort(Comparator.comparingInt((Scoped s) -> "repo".equals(s.scope) ? 0 : 1)
            .thenComparingInt(s -> KIND_ORDER.getOrDefault(Json.asString(s.row.get("kind"), "fact"), 9))
            .thenComparingLong(s -> -Json.asLong(s.row.get("hits"), 0)));
        List<Scoped> chosen = new ArrayList<>();
        int running = 0;
        for (Scoped s : items) {
            int est = Json.asString(s.row.get("key"), "").length() + Json.asString(s.row.get("summary"), "").length() + 46;
            if (!chosen.isEmpty() && running + est > maxChars) break;
            chosen.add(s);
            running += est;
        }
        StringBuilder body = new StringBuilder();
        long originSum = formatEntries(base, chosen, body);
        long savedTok = Math.max(0, originSum - Core.estimateTokens(body.toString()));
        Set<String> dirty = new HashSet<>();
        for (Scoped s : chosen) {
            runSql(kbPath(base, s.scope), "UPDATE entries SET hits=hits+1 WHERE key=" + sqlText(Json.asString(s.row.get("key"), "")) + ";", false);
            dirty.add(s.scope);
        }
        if (originSum > 0) {
            for (String sc : dirty) {
                long scOrig = chosen.stream().filter(x -> sc.equals(x.scope)).mapToLong(x -> Json.asLong(x.row.get("tokens_burnt_origin"), 0)).sum();
                Path db = kbPath(base, sc);
                long cur = Long.parseLong(getMeta(db, "total_carry_forward_tokens_saved", "0"));
                long add = Math.round(savedTok * (scOrig / (double) originSum));
                runSql(db, "INSERT OR REPLACE INTO meta(k,v) VALUES('total_carry_forward_tokens_saved'," + sqlText(String.valueOf(cur + add)) + ");", false);
                totalSavedAll += add;
            }
        }
        String out = String.format("[KB BRIEF (%s, sqlite): %s | %d/%d entries | fresh=%d stale=%d | total_saved_all_sessions≈%,d tok]\n%s",
            norm, base.getFileName(), chosen.size(), items.size(), fresh, stale, totalSavedAll, body);
        Core.recordTelemetry("kb_brief", (int) Math.max(out.length(), originSum * 4), out.length(), host, "sqlite-" + norm, String.valueOf(base.getFileName()));
        return out;
    }

    public static String recall(String query, String topic, String kind, int maxItems, String root, String scope, String host) {
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        String norm = (scope == null || scope.isBlank()) ? "both" : scope;
        List<String> scopes = "both".equals(norm) ? List.of("repo", "global") : List.of("global".equals(norm) ? "global" : "repo");
        List<Scoped> picked = new ArrayList<>();
        int totalCount = 0;
        String q = (query == null ? "" : query.trim());
        String[] terms = q.isEmpty() ? new String[0] : q.split("\\W+");
        StringBuilder fts = new StringBuilder();
        for (String t : terms) {
            if (t.isBlank()) continue;
            if (fts.length() > 0) fts.append(" OR ");
            fts.append('"').append(t).append('"');
        }
        for (String sc : scopes) {
            Path db = kbPath(base, sc);
            if (!Files.exists(db)) continue;
            totalCount += (int) Json.asLong(queryRows(db, "SELECT COUNT(*) AS c FROM entries;").get(0).get("c"), 0);
            StringBuilder where = new StringBuilder();
            if (topic != null && !topic.isBlank()) where.append(" AND LOWER(e.topic)=LOWER(").append(sqlText(topic)).append(')');
            if (kind != null && !kind.isBlank()) where.append(" AND LOWER(e.kind)=LOWER(").append(sqlText(kind)).append(')');
            String sql = fts.length() > 0
                ? "SELECT e.* FROM entries_fts JOIN entries e ON e.rowid=entries_fts.rowid WHERE entries_fts MATCH " + sqlText(fts.toString()) + where + " ORDER BY bm25(entries_fts), e.hits DESC LIMIT " + maxItems + ";"
                : "SELECT e.* FROM entries e WHERE 1=1" + where + " ORDER BY e.hits DESC LIMIT " + maxItems + ";";
            for (Map<String, Object> r : queryRows(db, sql)) picked.add(new Scoped(sc, r));
        }
        if (totalCount == 0) return "Knowledge base empty. Save facts with kb_save.";
        if (picked.isEmpty()) return "No KB entries matched query='" + query + "'.";
        if (picked.size() > maxItems) picked = picked.subList(0, maxItems);
        StringBuilder body = new StringBuilder();
        long originSum = formatEntries(base, picked, body);
        long savedTok = Math.max(0, originSum - Core.estimateTokens(body.toString()));
        String out = String.format("[KB RECALL (%s): %d/%d entries | origin_invested≈%,d tok | carry_saved≈%,d tok]\n%s",
            norm, picked.size(), totalCount, originSum, savedTok, body);
        Core.recordTelemetry("kb_recall", (int) Math.max(out.length(), originSum * 4), out.length(), host, "sqlite-" + norm, q);
        return out;
    }

    public static String exportCard(String root, String scope, int maxChars, String host) {
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        String norm = (scope == null || scope.isBlank()) ? "both" : scope;
        List<Scoped> items = new ArrayList<>();
        for (String sc : ("both".equals(norm) ? List.of("repo", "global") : List.of("global".equals(norm) ? "global" : "repo"))) {
            Path db = kbPath(base, sc);
            if (!Files.exists(db)) continue;
            for (Map<String, Object> r : queryRows(db, "SELECT * FROM entries;")) items.add(new Scoped(sc, r));
        }
        if (items.isEmpty()) return "No KB entries found for " + base.getFileName() + " (scope=" + norm + ").";
        StringBuilder body = new StringBuilder();
        long originSum = formatEntries(base, items.subList(0, Math.min(20, items.size())), body);
        String card = "# brk-token-carry Knowledge Card — " + base.getFileName() + " (scope=" + norm + ")\n> Paste once into ANY model.\n\n" + body + "\n";
        Core.recordTelemetry("kb_export", (int) Math.max(card.length(), originSum * 4), card.length(), host, "sqlite-export-" + norm, String.valueOf(base.getFileName()));
        return card;
    }
}
