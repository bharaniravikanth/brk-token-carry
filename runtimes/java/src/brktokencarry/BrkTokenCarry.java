package brktokencarry;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

/** CLI entrypoint for brk-token-carry Java 21 runtime (zero external dependencies). */
public final class BrkTokenCarry {
    private BrkTokenCarry() {}

    private static String flagVal(List<String> args, String name, String def) {
        for (int i = 0; i < args.size() - 1; i++) {
            if (name.equals(args.get(i))) return args.get(i + 1);
        }
        return def;
    }

    private static boolean hasFlag(List<String> args, String name) {
        return args.contains(name);
    }

    private static List<String> positionals(List<String> args, String... valuedFlags) {
        List<String> out = new ArrayList<>();
        List<String> vf = List.of(valuedFlags);
        for (int i = 0; i < args.size(); i++) {
            String a = args.get(i);
            if ("--".equals(a)) { out.addAll(args.subList(i + 1, args.size())); break; }
            if (vf.contains(a)) { i++; continue; }
            if (a.startsWith("--")) continue;
            out.add(a);
        }
        return out;
    }

    public static void main(String[] rawArgs) throws Exception {
        if (rawArgs.length == 0 || "help".equals(rawArgs[0]) || "--help".equals(rawArgs[0])) {
            System.out.println("""
                brk-token-carry (Java 21 zero-dependency runtime v1.2.0)
                Commands:
                  mcp
                  map [root] [--max-files N]
                  slice <path> [start] [end] [--force]
                  run [--cwd DIR] [--max-errors N] [--tail-lines N] -- <cmd...>
                  local <task> [--text T | --file P | --stdin] [--backend auto|ollama|openai_compat|anthropic|gemini]
                  kb brief [--root R] [--scope repo|global|both] [--max-chars N]
                  kb save <key> <summary> [--topic T] [--kind fact|arch|gotcha|command] [--scope repo|global] [--files a,b] [--tokens-burnt N] [--root R]
                  kb recall [query] [--topic T] [--kind K] [--scope repo|global|both] [--max-items N] [--root R]
                  kb export [--root R] [--scope repo|global|both] [--max-chars N]
                  kb delete <key_or_id> [--scope repo|global|both] [--root R]
                  stats [--json]
                  version""");
            return;
        }
        String cmd = rawArgs[0];
        List<String> rest = Arrays.asList(rawArgs).subList(1, rawArgs.length);
        String host = flagVal(rest, "--host", null);

        switch (cmd) {
            case "mcp" -> McpServer.serve();
            case "version", "--version" -> System.out.println("brk-token-carry " + McpServer.VERSION + " (java)");
            case "stats" -> System.out.println(Core.statsSummary(hasFlag(rest, "--json")));
            case "map" -> {
                List<String> pos = positionals(rest, "--max-files", "--host");
                String root = pos.isEmpty() ? "." : pos.get(0);
                int mf = Integer.parseInt(flagVal(rest, "--max-files", "80"));
                System.out.println(Core.buildRepoMap(root, mf, host));
            }
            case "slice" -> {
                List<String> pos = positionals(rest, "--host");
                if (pos.isEmpty()) { System.err.println("Usage: slice <path> [start] [end]"); System.exit(2); }
                int s = pos.size() > 1 ? Integer.parseInt(pos.get(1)) : 1;
                int e = pos.size() > 2 ? Integer.parseInt(pos.get(2)) : 120;
                System.out.println(Core.readSlice(pos.get(0), s, e, hasFlag(rest, "--force"), host));
            }
            case "run" -> {
                int dash = rest.indexOf("--");
                List<String> subCmd = dash >= 0 ? rest.subList(dash + 1, rest.size()) : positionals(rest, "--cwd", "--max-errors", "--tail-lines", "--host");
                if (subCmd.isEmpty()) { System.err.println("Usage: run -- <command>"); System.exit(2); }
                Map<String, Object> r = Core.runCompact(subCmd, flagVal(rest, "--cwd", null),
                    Integer.parseInt(flagVal(rest, "--max-errors", "20")),
                    Integer.parseInt(flagVal(rest, "--tail-lines", "20")), host);
                System.out.println(r.get("output"));
                System.exit((int) Json.asLong(r.get("exit_code"), 0));
            }
            case "local" -> {
                List<String> pos = positionals(rest, "--text", "--file", "--backend", "--host");
                if (pos.isEmpty()) { System.err.println("Usage: local <task> [--text|--file|--stdin]"); System.exit(2); }
                String text = hasFlag(rest, "--stdin") ? new String(System.in.readAllBytes(), StandardCharsets.UTF_8) : flagVal(rest, "--text", null);
                Map<String, Object> r = LocalWorker.run(pos.get(0), text, flagVal(rest, "--file", null), flagVal(rest, "--backend", "auto"), host);
                System.out.println("[route=" + r.get("route") + "]\n" + r.get("result"));
            }
            case "kb" -> handleKb(rest, host);
            default -> { System.err.println("Unknown command: " + cmd); System.exit(2); }
        }
    }

    private static void handleKb(List<String> args, String host) {
        if (args.isEmpty()) { System.err.println("Usage: kb <brief|save|recall|export|delete>"); System.exit(2); }
        String act = args.get(0);
        List<String> rest = args.subList(1, args.size());
        String root = flagVal(rest, "--root", ".");
        switch (act) {
            case "brief" -> System.out.println(KnowledgeStore.brief(root, Integer.parseInt(flagVal(rest, "--max-chars", "1800")), flagVal(rest, "--scope", "both"), host, !hasFlag(rest, "--skip-confirm")));
            case "confirm" -> System.out.println(KnowledgeStore.confirm(hasFlag(rest, "--keep") && !hasFlag(rest, "--clean"), flagVal(rest, "--scope", "repo"), root, host));
            case "clean" -> System.out.println(KnowledgeStore.confirm(false, flagVal(rest, "--scope", "repo"), root, host));
            case "save" -> {
                List<String> pos = positionals(rest, "--topic", "--kind", "--scope", "--files", "--tokens-burnt", "--root", "--host");
                if (pos.size() < 2) { System.err.println("Usage: kb save <key> <summary>"); System.exit(2); }
                String filesStr = flagVal(rest, "--files", "");
                List<String> files = filesStr.isBlank() ? List.of() : Arrays.stream(filesStr.split(",")).map(String::trim).filter(s -> !s.isEmpty()).toList();
                Map<String, Object> r = KnowledgeStore.save(pos.get(0), pos.get(1), flagVal(rest, "--topic", "general"),
                    flagVal(rest, "--kind", "fact"), files, Integer.parseInt(flagVal(rest, "--tokens-burnt", "0")),
                    root, flagVal(rest, "--scope", "repo"), host);
                Map<String, Object> e = Json.asObject(r.get("entry"));
                System.out.println(Json.asString(r.get("action"), "saved").toUpperCase() + " [" + r.get("scope") + "] " + e.get("id") + " (" + e.get("key") + ") -> " + r.get("kb_path"));
            }
            case "recall" -> {
                List<String> pos = positionals(rest, "--topic", "--kind", "--scope", "--max-items", "--root", "--host");
                String q = pos.isEmpty() ? "" : pos.get(0);
                System.out.println(KnowledgeStore.recall(q, flagVal(rest, "--topic", ""), flagVal(rest, "--kind", ""),
                    Integer.parseInt(flagVal(rest, "--max-items", "12")), root, flagVal(rest, "--scope", "both"), host));
            }
            case "export" -> System.out.println(KnowledgeStore.exportCard(root, flagVal(rest, "--scope", "both"), Integer.parseInt(flagVal(rest, "--max-chars", "2400")), host));
            case "delete" -> {
                List<String> pos = positionals(rest, "--scope", "--root", "--host");
                if (pos.isEmpty()) { System.err.println("Usage: kb delete <key_or_id>"); System.exit(2); }
                boolean ok = KnowledgeStore.delete(pos.get(0), root, flagVal(rest, "--scope", "repo"));
                System.out.println(ok ? "Deleted." : "Entry not found.");
                if (!ok) System.exit(1);
            }
            default -> { System.err.println("Unknown kb action: " + act); System.exit(2); }
        }
    }
}
