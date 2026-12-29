package brktokencarry;

import java.io.IOException;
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

/** Shared repo + global persistent Knowledge Base matching Python kb.json schema v2. */
public final class KnowledgeStore {
    private static final Set<String> KINDS = Set.of("fact", "arch", "gotcha", "command");
    private static final Map<String, Integer> KIND_ORDER = Map.of("arch", 0, "command", 1, "gotcha", 2, "fact", 3);

    private KnowledgeStore() {}

    public static Path kbPath(Path base, String scope) {
        return "global".equals(scope) ? Core.stateDir().resolve("global_kb.json") : base.resolve(".brk-token-carry").resolve("kb.json");
    }

    private static Map<String, Object> emptyKb(String label, String scope) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("schema_version", 2);
        m.put("scope", scope);
        m.put("project", label);
        m.put("updated_at", Core.nowIso());
        m.put("total_origin_tokens_invested", 0L);
        m.put("total_carry_forward_tokens_saved", 0L);
        m.put("entries", new ArrayList<>());
        return m;
    }

    public static Map<String, Object> loadKb(Path base, String scope) {
        String sc = "global".equals(scope) ? "global" : "repo";
        String label = "global".equals(sc) ? "GLOBAL" : (base.getFileName() == null ? "repo" : base.getFileName().toString());
        Path kp = kbPath(base, sc);
        if (!Files.exists(kp)) return emptyKb(label, sc);
        try {
            Map<String, Object> d = Json.asObject(Json.parse(Files.readString(kp, StandardCharsets.UTF_8)));
            if (!d.containsKey("entries")) return emptyKb(label, sc);
            return d;
        } catch (Exception e) {
            return emptyKb(label, sc);
        }
    }

    public static Path saveKb(Map<String, Object> data, Path base, String scope) {
        String sc = "global".equals(scope) ? "global" : "repo";
        Path kp = kbPath(base, sc);
        try {
            Files.createDirectories(kp.getParent());
            data.put("scope", sc);
            data.put("updated_at", Core.nowIso());
            Files.writeString(kp, Json.stringifyPretty(data) + "\n", StandardCharsets.UTF_8);
            return kp;
        } catch (IOException e) {
            throw new RuntimeException("Cannot write KB: " + kp, e);
        }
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

    private static String entryStatus(Path base, Map<String, Object> entry, List<String> staleOut) {
        Map<String, Object> fh = Json.asObject(entry.get("file_hashes"));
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

    public static Map<String, Object> save(
        String key, String summary, String topic, String kind, List<String> sourceFiles,
        int tokensBurnt, String root, String scope, String host
    ) {
        String sc = "global".equals(scope) ? "global" : "repo";
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        String normKind = KINDS.contains(kind) ? kind : "fact";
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

        Map<String, Object> data = loadKb(base, sc);
        List<Object> entries = Json.asArray(data.get("entries"));
        Map<String, Object> existing = null;
        for (Object o : entries) {
            Map<String, Object> em = Json.asObject(o);
            if (cleanKey.equals(em.get("key"))) { existing = em; break; }
        }
        long originTok = Math.max(0, tokensBurnt);
        String action;
        Map<String, Object> entry;
        if (existing != null) {
            existing.put("topic", (topic == null || topic.isBlank()) ? "general" : topic.trim());
            existing.put("kind", normKind);
            existing.put("summary", cleanSum);
            existing.put("source_files", rels);
            existing.put("file_hashes", fhashes);
            existing.put("updated_at", Core.nowIso());
            existing.put("updated_by_host", Core.hostTag(host));
            existing.put("scope", sc);
            if (originTok > 0) {
                long prev = Json.asLong(existing.get("tokens_burnt_origin"), 0);
                existing.put("tokens_burnt_origin", Math.max(prev, originTok));
                data.put("total_origin_tokens_invested", Json.asLong(data.get("total_origin_tokens_invested"), 0) + Math.max(0, originTok - prev));
            }
            entry = existing;
            action = "updated";
        } else {
            entry = new LinkedHashMap<>();
            entry.put("id", ("global".equals(sc) ? "gkb_" : "kb_") + String.format("%03d", entries.size() + 1));
            entry.put("key", cleanKey);
            entry.put("scope", sc);
            entry.put("topic", (topic == null || topic.isBlank()) ? "general" : topic.trim());
            entry.put("kind", normKind);
            entry.put("summary", cleanSum);
            entry.put("source_files", rels);
            entry.put("file_hashes", fhashes);
            entry.put("created_by_host", Core.hostTag(host));
            entry.put("updated_at", Core.nowIso());
            entry.put("hits", 0L);
            entry.put("tokens_burnt_origin", originTok);
            entry.put("tokens_saved_total", 0L);
            entries.add(entry);
            data.put("entries", entries);
            data.put("total_origin_tokens_invested", Json.asLong(data.get("total_origin_tokens_invested"), 0) + originTok);
            action = "saved";
        }
        Path kp = saveKb(data, base, sc);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("action", action);
        out.put("scope", sc);
        out.put("entry", entry);
        out.put("kb_path", kp.toString());
        return out;
    }

    public static boolean delete(String keyOrId, String root, String scope) {
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        List<String> scopes = "both".equals(scope) ? List.of("repo", "global") : List.of("global".equals(scope) ? "global" : "repo");
        boolean removed = false;
        for (String sc : scopes) {
            Map<String, Object> data = loadKb(base, sc);
            List<Object> entries = Json.asArray(data.get("entries"));
            int before = entries.size();
            entries.removeIf(o -> {
                Map<String, Object> m = Json.asObject(o);
                return keyOrId.equals(m.get("key")) || keyOrId.equals(m.get("id"));
            });
            if (entries.size() < before) {
                data.put("entries", entries);
                saveKb(data, base, sc);
                removed = true;
            }
        }
        return removed;
    }

    private record Scoped(String scope, Map<String, Object> entry) {}

    private static List<Scoped> loadScoped(Path base, String scope, Map<String, Map<String, Object>> stores) {
        String norm = (scope == null || scope.isBlank()) ? "both" : scope;
        List<String> list = "both".equals(norm) ? List.of("repo", "global") : List.of("global".equals(norm) ? "global" : "repo");
        List<Scoped> items = new ArrayList<>();
        for (String sc : list) {
            Map<String, Object> d = loadKb(base, sc);
            stores.put(sc, d);
            for (Object o : Json.asArray(d.get("entries"))) items.add(new Scoped(sc, Json.asObject(o)));
        }
        return items;
    }

    private static long formatEntries(Path base, List<Scoped> items, StringBuilder sb) {
        long originSum = 0;
        for (int i = 0; i < items.size(); i++) {
            Scoped s = items.get(i);
            List<String> stale = new ArrayList<>();
            String status = entryStatus(base, s.entry, stale);
            String scTag = "global".equals(s.scope) ? "[GLOBAL]" : "[REPO]";
            String stTag = "STALE".equals(status) ? "[STALE: " + String.join(", ", stale.subList(0, Math.min(2, stale.size()))) + "]" : "[FRESH]";
            if (i > 0) sb.append('\n');
            sb.append("- ").append(scTag).append(' ').append(stTag).append(" (")
              .append(Json.asString(s.entry.get("kind"), "fact")).append('/')
              .append(Json.asString(s.entry.get("topic"), "general")).append(") ")
              .append(Json.asString(s.entry.get("key"), "")).append(": ")
              .append(Json.asString(s.entry.get("summary"), ""));
            originSum += Json.asLong(s.entry.get("tokens_burnt_origin"), 0);
        }
        return originSum;
    }

    public static String brief(String root, int maxChars, String scope, String host) {
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        String normScope = (scope == null || scope.isBlank()) ? "both" : scope;
        Map<String, Map<String, Object>> stores = new LinkedHashMap<>();
        List<Scoped> items = loadScoped(base, normScope, stores);
        if (items.isEmpty()) return "No KB yet for " + base.getFileName() + " (scope=" + normScope + "). Call `kb_save` once to persist understanding.";

        items.sort(Comparator.comparingInt((Scoped s) -> "repo".equals(s.scope) ? 0 : 1)
            .thenComparingInt(s -> KIND_ORDER.getOrDefault(Json.asString(s.entry.get("kind"), "fact"), 9))
            .thenComparingLong(s -> -Json.asLong(s.entry.get("hits"), 0)));

        List<Scoped> chosen = new ArrayList<>();
        int running = 0, fresh = 0, stale = 0;
        for (Scoped s : items) {
            int est = Json.asString(s.entry.get("key"), "").length() + Json.asString(s.entry.get("summary"), "").length() + 46;
            if (!chosen.isEmpty() && running + est > maxChars) break;
            List<String> sf = new ArrayList<>();
            if ("STALE".equals(entryStatus(base, s.entry, sf))) stale++; else fresh++;
            chosen.add(s);
            running += est;
        }
        StringBuilder body = new StringBuilder();
        long originSum = formatEntries(base, chosen, body);
        int sentTok = Core.estimateTokens(body.toString());
        long savedTok = Math.max(0, originSum - sentTok);
        Set<String> dirty = new HashSet<>();
        for (Scoped s : chosen) {
            s.entry.put("hits", Json.asLong(s.entry.get("hits"), 0) + 1);
            dirty.add(s.scope);
        }
        long totalAll = 0;
        for (String sc : dirty) {
            long scOrigin = chosen.stream().filter(x -> sc.equals(x.scope)).mapToLong(x -> Json.asLong(x.entry.get("tokens_burnt_origin"), 0)).sum();
            if (originSum > 0) {
                long cur = Json.asLong(stores.get(sc).get("total_carry_forward_tokens_saved"), 0);
                stores.get(sc).put("total_carry_forward_tokens_saved", cur + Math.round(savedTok * (scOrigin / (double) originSum)));
            }
            saveKb(stores.get(sc), base, sc);
        }
        for (Map<String, Object> st : stores.values()) totalAll += Json.asLong(st.get("total_carry_forward_tokens_saved"), 0);
        String out = String.format("[KB BRIEF (%s): %s | %d/%d entries | fresh=%d stale=%d | total_saved_all_sessions≈%,d tok]\n%s",
            normScope, base.getFileName(), chosen.size(), items.size(), fresh, stale, totalAll, body);
        Core.recordTelemetry("kb_brief", (int) Math.max(out.length(), originSum * 4), out.length(), host, "kb-" + normScope, String.valueOf(base.getFileName()));
        return out;
    }

    public static String recall(String query, String topic, String kind, int maxItems, String root, String scope, String host) {
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        String normScope = (scope == null || scope.isBlank()) ? "both" : scope;
        Map<String, Map<String, Object>> stores = new LinkedHashMap<>();
        List<Scoped> items = loadScoped(base, normScope, stores);
        if (items.isEmpty()) return "Knowledge base empty. Save facts with kb_save.";
        String[] terms = (query == null ? "" : query.toLowerCase(Locale.ROOT)).split("\\W+");
        List<String> qTerms = new ArrayList<>();
        for (String t : terms) if (!t.isBlank()) qTerms.add(t);

        List<Object[]> scored = new ArrayList<>();
        for (Scoped s : items) {
            if (topic != null && !topic.isBlank() && !topic.equalsIgnoreCase(Json.asString(s.entry.get("topic"), ""))) continue;
            if (kind != null && !kind.isBlank() && !kind.equalsIgnoreCase(Json.asString(s.entry.get("kind"), ""))) continue;
            String key = Json.asString(s.entry.get("key"), "").toLowerCase(Locale.ROOT);
            String hay = (key + " " + Json.asString(s.entry.get("topic"), "") + " " + Json.asString(s.entry.get("summary"), "")).toLowerCase(Locale.ROOT);
            int sc = qTerms.isEmpty() ? 1 : 0;
            for (String t : qTerms) sc += key.contains(t) ? 2 : (hay.contains(t) ? 1 : 0);
            if (sc > 0) scored.add(new Object[]{sc, s});
        }
        scored.sort((a, b) -> Integer.compare((int) b[0], (int) a[0]));
        List<Scoped> picked = new ArrayList<>();
        for (int i = 0; i < Math.min(maxItems, scored.size()); i++) picked.add((Scoped) scored.get(i)[1]);
        if (picked.isEmpty()) return "No KB entries matched query='" + query + "'.";

        StringBuilder body = new StringBuilder();
        long originSum = formatEntries(base, picked, body);
        int sentTok = Core.estimateTokens(body.toString());
        long savedTok = Math.max(0, originSum - sentTok);
        Set<String> dirty = new HashSet<>();
        for (Scoped s : picked) {
            s.entry.put("hits", Json.asLong(s.entry.get("hits"), 0) + 1);
            dirty.add(s.scope);
        }
        for (String sc : dirty) saveKb(stores.get(sc), base, sc);
        String out = String.format("[KB RECALL (%s): %d/%d entries | origin_invested≈%,d tok | carry_saved≈%,d tok]\n%s",
            normScope, picked.size(), items.size(), originSum, savedTok, body);
        Core.recordTelemetry("kb_recall", (int) Math.max(out.length(), originSum * 4), out.length(), host, "kb-" + normScope, query == null ? "" : query);
        return out;
    }

    public static String exportCard(String root, String scope, int maxChars, String host) {
        Path base = Paths.get(root == null || root.isBlank() ? "." : root).toAbsolutePath().normalize();
        String normScope = (scope == null || scope.isBlank()) ? "both" : scope;
        Map<String, Map<String, Object>> stores = new LinkedHashMap<>();
        List<Scoped> items = loadScoped(base, normScope, stores);
        if (items.isEmpty()) return "No KB entries found for " + base.getFileName() + " (scope=" + normScope + ").";
        items.sort(Comparator.comparingInt((Scoped s) -> "repo".equals(s.scope) ? 0 : 1)
            .thenComparingInt(s -> KIND_ORDER.getOrDefault(Json.asString(s.entry.get("kind"), "fact"), 9)));
        List<Scoped> picked = new ArrayList<>();
        int used = 0;
        for (Scoped s : items) {
            int est = Json.asString(s.entry.get("key"), "").length() + Json.asString(s.entry.get("summary"), "").length() + 48;
            if (!picked.isEmpty() && used + est > maxChars) break;
            picked.add(s);
            used += est;
        }
        StringBuilder body = new StringBuilder();
        long originSum = formatEntries(base, picked, body);
        String card = "# brk-token-carry Knowledge Card — " + base.getFileName() + " (scope=" + normScope + ")\n"
            + "> Paste once into ANY model (Claude, Gemini, Copilot, Kiro, ChatGPT, Ollama).\n\n" + body + "\n";
        Core.recordTelemetry("kb_export", (int) Math.max(card.length(), originSum * 4), card.length(), host, "kb-export-" + normScope, String.valueOf(base.getFileName()));
        return card;
    }
}
