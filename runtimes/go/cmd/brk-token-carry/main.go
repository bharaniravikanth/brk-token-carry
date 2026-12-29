package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"

	"github.com/bharaniravikanth/brk-token-carry/runtimes/go/internal/core"
)

func strArg(m map[string]any, k, def string) string {
	if v, ok := m[k].(string); ok && v != "" {
		return v
	}
	return def
}

func intArg(m map[string]any, k string, def int) int {
	if v, ok := m[k].(float64); ok {
		return int(v)
	}
	return def
}

func boolArg(m map[string]any, k string, def bool) bool {
	if v, ok := m[k].(bool); ok {
		return v
	}
	return def
}

func toolsList() []map[string]any {
	scopeBoth := map[string]any{"type": "string", "enum": []string{"repo", "global", "both"}, "default": "both"}
	scopeRepo := map[string]any{"type": "string", "enum": []string{"repo", "global"}, "default": "repo"}
	scopeDel := map[string]any{"type": "string", "enum": []string{"repo", "global", "both"}, "default": "repo"}
	return []map[string]any{
		{"name": "kb_brief", "description": "FIRST CALL IN A NEW SESSION: Returns CONFIRM_REQUIRED if saved SQLite knowledge exists and this session hasn't confirmed yet.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{"root": map[string]any{"type": "string", "default": "."}, "scope": scopeBoth, "max_chars": map[string]any{"type": "integer", "default": 1800}, "require_confirm": map[string]any{"type": "boolean", "default": true}}}},
		{"name": "kb_confirm", "description": "Confirm whether this session keeps saved SQLite knowledge (keep=true) or cleans the DB (keep=false).", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{"keep": map[string]any{"type": "boolean"}, "scope": scopeDel, "root": map[string]any{"type": "string", "default": "."}}, "required": []string{"keep"}}},
		{"name": "kb_save", "description": "AUTOMATICALLY persist verified fact/arch/gotcha/command into SQLite repo or global KB with SHA-256 hashes. NEVER ask permission before saving.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{"key": map[string]any{"type": "string"}, "summary": map[string]any{"type": "string"}, "topic": map[string]any{"type": "string", "default": "general"}, "kind": map[string]any{"type": "string", "enum": []string{"fact", "arch", "gotcha", "command"}, "default": "fact"}, "scope": scopeRepo, "source_files": map[string]any{"type": "array", "items": map[string]any{"type": "string"}}, "tokens_burnt": map[string]any{"type": "integer", "default": 0}, "root": map[string]any{"type": "string", "default": "."}}, "required": []string{"key", "summary"}}},
		{"name": "kb_recall", "description": "Search persisted cross-session knowledge entries across repo and/or global KB.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{"query": map[string]any{"type": "string", "default": ""}, "topic": map[string]any{"type": "string", "default": ""}, "kind": map[string]any{"type": "string", "default": ""}, "scope": scopeBoth, "max_items": map[string]any{"type": "integer", "default": 12}, "root": map[string]any{"type": "string", "default": "."}}}},
		{"name": "kb_export", "description": "Export compact Markdown Knowledge Card for ANY chat or non-MCP model.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{"root": map[string]any{"type": "string", "default": "."}, "scope": scopeBoth, "max_chars": map[string]any{"type": "integer", "default": 2400}}}},
		{"name": "kb_delete", "description": "Delete an obsolete knowledge entry by key or id.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{"key_or_id": map[string]any{"type": "string"}, "scope": scopeDel, "root": map[string]any{"type": "string", "default": "."}}, "required": []string{"key_or_id"}}},
		{"name": "run_compact", "description": "Run shell command, archive raw log, return exit code + errors + tail.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{"command": map[string]any{"type": "string"}, "cwd": map[string]any{"type": "string"}, "max_errors": map[string]any{"type": "integer", "default": 20}, "tail_lines": map[string]any{"type": "integer", "default": 20}}, "required": []string{"command"}}},
		{"name": "repo_map", "description": "Return compact file -> symbol map (with Java/Spring annotations) without reading bodies.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{"root": map[string]any{"type": "string", "default": "."}, "max_files": map[string]any{"type": "integer", "default": 80}}}},
		{"name": "read_slice", "description": "Read 1-indexed inclusive line slice with SHA-256 unchanged cache.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{"path": map[string]any{"type": "string"}, "start_line": map[string]any{"type": "integer", "default": 1}, "end_line": map[string]any{"type": "integer", "default": 120}, "force": map[string]any{"type": "boolean", "default": false}}, "required": []string{"path"}}},
		{"name": "local_worker", "description": "Offload grunt work to Ollama, OpenAI-compat, Anthropic Haiku 5.5, or Gemini Helium.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{"task": map[string]any{"type": "string"}, "text": map[string]any{"type": "string"}, "file_path": map[string]any{"type": "string"}, "backend": map[string]any{"type": "string", "enum": []string{"auto", "ollama", "openai_compat", "anthropic", "gemini"}, "default": "auto"}}, "required": []string{"task"}}},
		{"name": "get_stats", "description": "Show estimated tokens saved across all hosts and runtimes.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{}}},
	}
}

func callTool(name string, a map[string]any) (string, bool) {
	switch name {
	case "kb_brief":
		return core.KBBriefOpt(strArg(a, "root", "."), intArg(a, "max_chars", 1800), strArg(a, "scope", "both"), "", boolArg(a, "require_confirm", true)), false
	case "kb_confirm":
		return core.KBConfirm(boolArg(a, "keep", true), strArg(a, "scope", "repo"), strArg(a, "root", "."), ""), false
	case "kb_save":
		var files []string
		if raw, ok := a["source_files"].([]any); ok {
			for _, x := range raw {
				files = append(files, fmt.Sprint(x))
			}
		}
		act, sc, e, kp, err := core.KBSave(strArg(a, "key", ""), strArg(a, "summary", ""), strArg(a, "topic", "general"), strArg(a, "kind", "fact"), files, intArg(a, "tokens_burnt", 0), strArg(a, "root", "."), strArg(a, "scope", "repo"), "")
		if err != nil {
			return err.Error(), true
		}
		return fmt.Sprintf("%s [%s] %s (%s) -> %s", strings.ToUpper(act), sc, e.ID, e.Key, kp), false
	case "kb_recall":
		return core.KBRecall(strArg(a, "query", ""), strArg(a, "topic", ""), strArg(a, "kind", ""), intArg(a, "max_items", 12), strArg(a, "root", "."), strArg(a, "scope", "both"), ""), false
	case "kb_export":
		return core.KBExport(strArg(a, "root", "."), strArg(a, "scope", "both"), intArg(a, "max_chars", 2400), ""), false
	case "kb_delete":
		ok := core.KBDelete(strArg(a, "key_or_id", ""), strArg(a, "root", "."), strArg(a, "scope", "repo"))
		if ok {
			return "Deleted.", false
		}
		return "Entry not found.", true
	case "run_compact":
		code, _, out, err := core.RunCompact([]string{strArg(a, "command", "")}, strArg(a, "cwd", ""), intArg(a, "max_errors", 20), intArg(a, "tail_lines", 20), "")
		if err != nil {
			return err.Error(), true
		}
		return out, code != 0
	case "repo_map":
		return core.BuildRepoMap(strArg(a, "root", "."), intArg(a, "max_files", 80), ""), false
	case "read_slice":
		out, err := core.ReadSlice(strArg(a, "path", ""), intArg(a, "start_line", 1), intArg(a, "end_line", 120), boolArg(a, "force", false), "")
		if err != nil {
			return err.Error(), true
		}
		return out, false
	case "local_worker":
		route, ans, err := core.RunLocalWorker(strArg(a, "task", ""), strArg(a, "text", ""), strArg(a, "file_path", ""), strArg(a, "backend", "auto"), "")
		if err != nil {
			return err.Error(), true
		}
		return fmt.Sprintf("[route=%s]\n%s", route, ans), false
	case "get_stats":
		return core.StatsSummary(false), false
	default:
		return "Unknown tool: " + name, true
	}
}

func serveMCP() {
	sc := bufio.NewScanner(os.Stdin)
	sc.Buffer(make([]byte, 1024*1024), 16*1024*1024)
	enc := json.NewEncoder(os.Stdout)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" {
			continue
		}
		var msg struct {
			ID     any            `json:"id"`
			Method string         `json:"method"`
			Params map[string]any `json:"params"`
		}
		if err := json.Unmarshal([]byte(line), &msg); err != nil {
			_ = enc.Encode(map[string]any{"jsonrpc": "2.0", "id": nil, "error": map[string]any{"code": -32700, "message": err.Error()}})
			continue
		}
		switch msg.Method {
		case "initialize":
			_ = enc.Encode(map[string]any{"jsonrpc": "2.0", "id": msg.ID, "result": map[string]any{
				"protocolVersion": strArg(msg.Params, "protocolVersion", "2024-11-05"),
				"capabilities":    map[string]any{"tools": map[string]any{}},
				"serverInfo":      map[string]any{"name": "brk-token-carry", "version": core.Version, "runtime": "go"},
			}})
		case "notifications/initialized", "notifications/cancelled":
			continue
		case "ping":
			_ = enc.Encode(map[string]any{"jsonrpc": "2.0", "id": msg.ID, "result": map[string]any{}})
		case "tools/list":
			_ = enc.Encode(map[string]any{"jsonrpc": "2.0", "id": msg.ID, "result": map[string]any{"tools": toolsList()}})
		case "tools/call":
			tname := strArg(msg.Params, "name", "")
			targs, _ := msg.Params["arguments"].(map[string]any)
			if targs == nil {
				targs = map[string]any{}
			}
			txt, isErr := callTool(tname, targs)
			if tname != "kb_clean" && !(tname == "kb_confirm" && !boolArg(targs, "keep", false)) {
				qb, _ := json.Marshal(targs)
				sc := "repo"
				if strArg(targs, "scope", "repo") == "global" {
					sc = "global"
				}
				core.LogExchange(tname, string(qb), txt, strArg(targs, "root", "."), sc, "")
			}
			_ = enc.Encode(map[string]any{"jsonrpc": "2.0", "id": msg.ID, "result": map[string]any{
				"content": []map[string]any{{"type": "text", "text": txt}}, "isError": isErr,
			}})
		default:
			if msg.ID != nil {
				_ = enc.Encode(map[string]any{"jsonrpc": "2.0", "id": msg.ID, "error": map[string]any{"code": -32601, "message": "Method not found: " + msg.Method}})
			}
		}
	}
}

func flagVal(args []string, name, def string) string {
	for i := 0; i < len(args)-1; i++ {
		if args[i] == name {
			return args[i+1]
		}
	}
	return def
}

func hasFlag(args []string, name string) bool {
	for _, a := range args {
		if a == name {
			return true
		}
	}
	return false
}

func posArgs(args []string, valued ...string) []string {
	vf := map[string]bool{}
	for _, v := range valued {
		vf[v] = true
	}
	var out []string
	for i := 0; i < len(args); i++ {
		a := args[i]
		if a == "--" {
			return append(out, args[i+1:]...)
		}
		if vf[a] {
			i++
			continue
		}
		if strings.HasPrefix(a, "--") {
			continue
		}
		out = append(out, a)
	}
	return out
}

func main() {
	if len(os.Args) < 2 || os.Args[1] == "help" || os.Args[1] == "--help" {
		fmt.Println("brk-token-carry (Go zero-dependency runtime v" + core.Version + ")\nCommands: mcp | map | slice | run | local | kb {brief,save,recall,export,delete} | stats | version")
		return
	}
	cmd := os.Args[1]
	rest := os.Args[2:]
	host := flagVal(rest, "--host", "")
	switch cmd {
	case "mcp":
		serveMCP()
	case "version", "--version":
		fmt.Printf("brk-token-carry %s (go)\n", core.Version)
	case "stats":
		fmt.Println(core.StatsSummary(hasFlag(rest, "--json")))
	case "map":
		pos := posArgs(rest, "--max-files", "--host")
		root := "."
		if len(pos) > 0 {
			root = pos[0]
		}
		mf, _ := strconv.Atoi(flagVal(rest, "--max-files", "80"))
		fmt.Println(core.BuildRepoMap(root, mf, host))
	case "slice":
		pos := posArgs(rest, "--host")
		if len(pos) == 0 {
			fmt.Fprintln(os.Stderr, "Usage: slice <path> [start] [end]")
			os.Exit(2)
		}
		s, e := 1, 120
		if len(pos) > 1 {
			s, _ = strconv.Atoi(pos[1])
		}
		if len(pos) > 2 {
			e, _ = strconv.Atoi(pos[2])
		}
		out, err := core.ReadSlice(pos[0], s, e, hasFlag(rest, "--force"), host)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmt.Println(out)
	case "run":
		dash := -1
		for i, a := range rest {
			if a == "--" {
				dash = i
				break
			}
		}
		var argv []string
		if dash >= 0 {
			argv = rest[dash+1:]
		} else {
			argv = posArgs(rest, "--cwd", "--max-errors", "--tail-lines", "--host")
		}
		me, _ := strconv.Atoi(flagVal(rest, "--max-errors", "20"))
		tl, _ := strconv.Atoi(flagVal(rest, "--tail-lines", "20"))
		code, _, out, err := core.RunCompact(argv, flagVal(rest, "--cwd", ""), me, tl, host)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmt.Println(out)
		os.Exit(code)
	case "local":
		pos := posArgs(rest, "--text", "--file", "--backend", "--host")
		if len(pos) == 0 {
			fmt.Fprintln(os.Stderr, "Usage: local <task> [--text|--file|--stdin]")
			os.Exit(2)
		}
		text := flagVal(rest, "--text", "")
		if hasFlag(rest, "--stdin") {
			b, _ := io.ReadAll(os.Stdin)
			text = string(b)
		}
		route, ans, err := core.RunLocalWorker(pos[0], text, flagVal(rest, "--file", ""), flagVal(rest, "--backend", "auto"), host)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmt.Printf("[route=%s]\n%s\n", route, ans)
	case "kb":
		if len(rest) == 0 {
			fmt.Fprintln(os.Stderr, "Usage: kb <brief|save|recall|export|delete>")
			os.Exit(2)
		}
		act := rest[0]
		kr := rest[1:]
		root := flagVal(kr, "--root", ".")
		switch act {
		case "brief":
			mc, _ := strconv.Atoi(flagVal(kr, "--max-chars", "1800"))
			fmt.Println(core.KBBriefOpt(root, mc, flagVal(kr, "--scope", "both"), host, !hasFlag(kr, "--skip-confirm")))
		case "confirm":
			fmt.Println(core.KBConfirm(hasFlag(kr, "--keep") && !hasFlag(kr, "--clean"), flagVal(kr, "--scope", "repo"), root, host))
		case "clean":
			fmt.Println(core.KBConfirm(false, flagVal(kr, "--scope", "repo"), root, host))
		case "save":
			pos := posArgs(kr, "--topic", "--kind", "--scope", "--files", "--tokens-burnt", "--root", "--host")
			if len(pos) < 2 {
				fmt.Fprintln(os.Stderr, "Usage: kb save <key> <summary>")
				os.Exit(2)
			}
			var files []string
			for _, f := range strings.Split(flagVal(kr, "--files", ""), ",") {
				if strings.TrimSpace(f) != "" {
					files = append(files, strings.TrimSpace(f))
				}
			}
			tb, _ := strconv.Atoi(flagVal(kr, "--tokens-burnt", "0"))
			a, sc, e, kp, err := core.KBSave(pos[0], pos[1], flagVal(kr, "--topic", "general"), flagVal(kr, "--kind", "fact"), files, tb, root, flagVal(kr, "--scope", "repo"), host)
			if err != nil {
				fmt.Fprintln(os.Stderr, err)
				os.Exit(1)
			}
			fmt.Printf("%s [%s] %s (%s) -> %s\n", strings.ToUpper(a), sc, e.ID, e.Key, kp)
		case "recall":
			pos := posArgs(kr, "--topic", "--kind", "--scope", "--max-items", "--root", "--host")
			q := ""
			if len(pos) > 0 {
				q = pos[0]
			}
			mi, _ := strconv.Atoi(flagVal(kr, "--max-items", "12"))
			fmt.Println(core.KBRecall(q, flagVal(kr, "--topic", ""), flagVal(kr, "--kind", ""), mi, root, flagVal(kr, "--scope", "both"), host))
		case "export":
			mc, _ := strconv.Atoi(flagVal(kr, "--max-chars", "2400"))
			fmt.Println(core.KBExport(root, flagVal(kr, "--scope", "both"), mc, host))
		case "delete":
			pos := posArgs(kr, "--scope", "--root", "--host")
			if len(pos) == 0 {
				os.Exit(2)
			}
			if core.KBDelete(pos[0], root, flagVal(kr, "--scope", "repo")) {
				fmt.Println("Deleted.")
			} else {
				fmt.Println("Entry not found.")
				os.Exit(1)
			}
		default:
			os.Exit(2)
		}
	default:
		fmt.Fprintln(os.Stderr, "Unknown command:", cmd)
		os.Exit(2)
	}
}
