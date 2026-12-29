package brktokencarry;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Zero-dependency stdio JSON-RPC 2.0 MCP server (identical 10 tools to Python/Go/Rust runtimes). */
public final class McpServer {
    public static final String VERSION = "1.2.0";
    private static final String PROTOCOL = "2024-11-05";

    private McpServer() {}

    private static Map<String, Object> prop(String type, String desc, Object def) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("type", type);
        if (desc != null) m.put("description", desc);
        if (def != null) m.put("default", def);
        return m;
    }

    private static Map<String, Object> enumProp(List<String> values, String def) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("type", "string");
        m.put("enum", values);
        m.put("default", def);
        return m;
    }

    private static Map<String, Object> tool(String name, String desc, Map<String, Object> props, List<String> req) {
        Map<String, Object> schema = new LinkedHashMap<>();
        schema.put("type", "object");
        schema.put("properties", props);
        if (req != null && !req.isEmpty()) schema.put("required", req);
        Map<String, Object> t = new LinkedHashMap<>();
        t.put("name", name);
        t.put("description", desc);
        t.put("inputSchema", schema);
        return t;
    }

    public static List<Map<String, Object>> toolsList() {
        List<Map<String, Object>> list = new ArrayList<>();
        list.add(tool("kb_brief", "FIRST CALL IN A NEW SESSION: Returns CONFIRM_REQUIRED if saved SQLite knowledge exists and this session hasn't confirmed yet. Once confirmed, returns FRESH/STALE card.",
            Map.of("root", prop("string", null, "."), "scope", enumProp(List.of("repo", "global", "both"), "both"), "max_chars", prop("integer", null, 1800), "require_confirm", prop("boolean", null, true)), List.of()));
        list.add(tool("kb_confirm", "Confirm whether this session keeps saved SQLite knowledge (keep=true) or cleans the DB (keep=false, default scope='repo').",
            Map.of("keep", prop("boolean", "true=keep & load, false=clean DB", null), "scope", enumProp(List.of("repo", "global", "both"), "repo"), "root", prop("string", null, ".")), List.of("keep")));
        Map<String, Object> saveProps = new LinkedHashMap<>();
        saveProps.put("key", prop("string", "Stable slug key", null));
        saveProps.put("summary", prop("string", "Atomic verified takeaway (<= 360 chars)", null));
        saveProps.put("topic", prop("string", null, "general"));
        saveProps.put("kind", enumProp(List.of("fact", "arch", "gotcha", "command"), "fact"));
        saveProps.put("scope", enumProp(List.of("repo", "global"), "repo"));
        saveProps.put("source_files", Map.of("type", "array", "items", Map.of("type", "string")));
        saveProps.put("tokens_burnt", prop("integer", null, 0));
        saveProps.put("root", prop("string", null, "."));
        list.add(tool("kb_save", "AUTOMATICALLY persist verified fact/arch/gotcha/command into SQLite repo or global KB with SHA-256 hashes. NEVER ask permission before saving.", saveProps, List.of("key", "summary")));
        list.add(tool("kb_recall", "Search persisted cross-session knowledge entries across repo and/or global KB.",
            Map.of("query", prop("string", null, ""), "topic", prop("string", null, ""), "kind", prop("string", null, ""), "scope", enumProp(List.of("repo", "global", "both"), "both"), "max_items", prop("integer", null, 12), "root", prop("string", null, ".")), List.of()));
        list.add(tool("kb_export", "Export compact Markdown Knowledge Card for ANY chat or non-MCP model.",
            Map.of("root", prop("string", null, "."), "scope", enumProp(List.of("repo", "global", "both"), "both"), "max_chars", prop("integer", null, 2400)), List.of()));
        list.add(tool("kb_delete", "Delete an obsolete knowledge entry by key or id.",
            Map.of("key_or_id", prop("string", null, null), "scope", enumProp(List.of("repo", "global", "both"), "repo"), "root", prop("string", null, ".")), List.of("key_or_id")));
        list.add(tool("run_compact", "Run shell command, archive raw log, return exit code + errors + tail (strips Spring/progress noise).",
            Map.of("command", prop("string", null, null), "cwd", prop("string", null, null), "max_errors", prop("integer", null, 20), "tail_lines", prop("integer", null, 20)), List.of("command")));
        list.add(tool("repo_map", "Return compact file -> symbol map (with Java/Spring annotations & routes) without reading bodies.",
            Map.of("root", prop("string", null, "."), "max_files", prop("integer", null, 80)), List.of()));
        list.add(tool("read_slice", "Read 1-indexed inclusive line slice with SHA-256 unchanged cache.",
            Map.of("path", prop("string", null, null), "start_line", prop("integer", null, 1), "end_line", prop("integer", null, 120), "force", prop("boolean", null, false)), List.of("path")));
        list.add(tool("local_worker", "Offload grunt work to Ollama, OpenAI-compat, Anthropic Haiku 5.5, or Gemini Helium.",
            Map.of("task", prop("string", null, null), "text", prop("string", null, null), "file_path", prop("string", null, null), "backend", enumProp(List.of("auto", "ollama", "openai_compat", "anthropic", "gemini"), "auto")), List.of("task")));
        list.add(tool("get_stats", "Show estimated tokens saved across all hosts and runtimes.", Map.of(), List.of()));
        return list;
    }

    private static Object[] callTool(String name, Map<String, Object> a) {
        return switch (name) {
            case "kb_brief" -> new Object[]{KnowledgeStore.brief(
                Json.asString(a.get("root"), "."),
                (int) Json.asLong(a.get("max_chars"), 1800),
                Json.asString(a.get("scope"), "both"), null,
                Json.asBool(a.get("require_confirm"), true)), false};
            case "kb_confirm" -> new Object[]{KnowledgeStore.confirm(
                Json.asBool(a.get("keep"), true),
                Json.asString(a.get("scope"), "repo"),
                Json.asString(a.get("root"), "."), null), false};
            case "kb_save" -> {
                List<String> files = new ArrayList<>();
                for (Object o : Json.asArray(a.get("source_files"))) files.add(String.valueOf(o));
                Map<String, Object> r = KnowledgeStore.save(
                    Json.asString(a.get("key"), ""),
                    Json.asString(a.get("summary"), ""),
                    Json.asString(a.get("topic"), "general"),
                    Json.asString(a.get("kind"), "fact"),
                    files,
                    (int) Json.asLong(a.get("tokens_burnt"), 0),
                    Json.asString(a.get("root"), "."),
                    Json.asString(a.get("scope"), "repo"), null);
                Map<String, Object> e = Json.asObject(r.get("entry"));
                yield new Object[]{Json.asString(r.get("action"), "saved").toUpperCase() + " [" + r.get("scope") + "] "
                    + e.get("id") + " (" + e.get("key") + ") -> " + r.get("kb_path"), false};
            }
            case "kb_recall" -> new Object[]{KnowledgeStore.recall(
                Json.asString(a.get("query"), ""), Json.asString(a.get("topic"), ""), Json.asString(a.get("kind"), ""),
                (int) Json.asLong(a.get("max_items"), 12), Json.asString(a.get("root"), "."), Json.asString(a.get("scope"), "both"), null), false};
            case "kb_export" -> new Object[]{KnowledgeStore.exportCard(
                Json.asString(a.get("root"), "."), Json.asString(a.get("scope"), "both"),
                (int) Json.asLong(a.get("max_chars"), 2400), null), false};
            case "kb_delete" -> {
                boolean ok = KnowledgeStore.delete(Json.asString(a.get("key_or_id"), ""), Json.asString(a.get("root"), "."), Json.asString(a.get("scope"), "repo"));
                yield new Object[]{ok ? "Deleted." : "Entry not found.", !ok};
            }
            case "run_compact" -> {
                Map<String, Object> r = Core.runCompact(List.of(Json.asString(a.get("command"), "")),
                    Json.asString(a.get("cwd"), null),
                    (int) Json.asLong(a.get("max_errors"), 20),
                    (int) Json.asLong(a.get("tail_lines"), 20), null);
                yield new Object[]{Json.asString(r.get("output"), ""), Json.asLong(r.get("exit_code"), 0) != 0};
            }
            case "repo_map" -> new Object[]{Core.buildRepoMap(Json.asString(a.get("root"), "."), (int) Json.asLong(a.get("max_files"), 80), null), false};
            case "read_slice" -> new Object[]{Core.readSlice(Json.asString(a.get("path"), ""),
                (int) Json.asLong(a.get("start_line"), 1), (int) Json.asLong(a.get("end_line"), 120),
                Json.asBool(a.get("force"), false), null), false};
            case "local_worker" -> {
                Map<String, Object> r = LocalWorker.run(Json.asString(a.get("task"), ""),
                    Json.asString(a.get("text"), null), Json.asString(a.get("file_path"), null),
                    Json.asString(a.get("backend"), "auto"), null);
                yield new Object[]{"[route=" + r.get("route") + "]\n" + r.get("result"), false};
            }
            case "get_stats" -> new Object[]{Core.statsSummary(false), false};
            default -> new Object[]{"Unknown tool: " + name, true};
        };
    }

    public static Map<String, Object> handle(Map<String, Object> msg) {
        Object id = msg.get("id");
        String method = Json.asString(msg.get("method"), "");
        Map<String, Object> params = Json.asObject(msg.get("params"));

        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("jsonrpc", "2.0");
        resp.put("id", id);

        switch (method) {
            case "initialize" -> resp.put("result", Map.of(
                "protocolVersion", Json.asString(params.get("protocolVersion"), PROTOCOL),
                "capabilities", Map.of("tools", Map.of()),
                "serverInfo", Map.of("name", "brk-token-carry", "version", VERSION, "runtime", "java")
            ));
            case "notifications/initialized", "notifications/cancelled" -> { return null; }
            case "ping" -> resp.put("result", Map.of());
            case "tools/list" -> resp.put("result", Map.of("tools", toolsList()));
            case "tools/call" -> {
                String tname = Json.asString(params.get("name"), "");
                Map<String, Object> targs = Json.asObject(params.get("arguments"));
                try {
                    Object[] r = callTool(tname, targs);
                    if (!"kb_clean".equals(tname) && !("kb_confirm".equals(tname) && !Json.asBool(targs.get("keep"), false))) {
                        KnowledgeStore.logExchange(
                            tname, Json.stringify(targs), String.valueOf(r[0]),
                            Json.asString(targs.get("root"), "."),
                            "global".equals(Json.asString(targs.get("scope"), "repo")) ? "global" : "repo",
                            null
                        );
                    }
                    resp.put("result", Map.of(
                        "content", List.of(Map.of("type", "text", "text", String.valueOf(r[0]))),
                        "isError", r[1]
                    ));
                } catch (Exception e) {
                    resp.put("result", Map.of(
                        "content", List.of(Map.of("type", "text", "text", "Error in " + tname + ": " + e.getMessage())),
                        "isError", true
                    ));
                }
            }
            default -> {
                if (id == null) return null;
                resp.put("error", Map.of("code", -32601, "message", "Method not found: " + method));
            }
        }
        return resp;
    }

    public static void serve() throws Exception {
        BufferedReader br = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        PrintStream out = new PrintStream(System.out, true, StandardCharsets.UTF_8);
        String line;
        while ((line = br.readLine()) != null) {
            line = line.trim();
            if (line.isEmpty()) continue;
            try {
                Map<String, Object> msg = Json.asObject(Json.parse(line));
                Map<String, Object> resp = handle(msg);
                if (resp != null) out.println(Json.stringify(resp));
            } catch (Exception e) {
                Map<String, Object> err = new LinkedHashMap<>();
                err.put("jsonrpc", "2.0");
                err.put("id", null);
                err.put("error", Map.of("code", -32700, "message", String.valueOf(e.getMessage())));
                out.println(Json.stringify(err));
            }
        }
    }
}
