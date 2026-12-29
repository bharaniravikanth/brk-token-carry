package core

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"time"
)

const Version = "1.2.0"

var (
	ansiRe      = regexp.MustCompile(`\x1b\[[;?0-9]*[a-zA-Z]`)
	progressRe  = regexp.MustCompile(`^\s*(?:frame=\s*\d+|\d{1,3}%|\[=+>*-*\]|Downloading|Progress|Extracting|Building \d+/\d+).*$`)
	errLineRe   = regexp.MustCompile(`(?i)(error|exception|failed|failure|fatal|panic|caused by:|traceback|\bwarn(?:ing)?\b|\[ERROR\]|\[WARNING\]|undefined|not found|cannot find|compilation failed)`)
	noiseAtRe   = regexp.MustCompile(`^\s*at\s+(?:java\.base/|java\.lang\.reflect\.|jdk\.internal\.|org\.springframework\.aop\.|org\.apache\.catalina\.).*$`)
	pyPat       = regexp.MustCompile(`^\s*(?:async\s+)?(?:class|def)\s+([A-Za-z_]\w*)`)
	jsPat       = regexp.MustCompile(`^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:class|function|interface|type)\s+([A-Za-z_]\w*)|^\s*(?:export\s+)?const\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>`)
	javaAnnPat  = regexp.MustCompile(`^\s*@(RestController|Controller|Service|Repository|Component|Configuration|GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|RequestMapping|SpringBootApplication)(?:\(([^)]*)\))?`)
	javaTypePat = regexp.MustCompile(`^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:final\s+)?(?:abstract\s+)?(?:class|interface|enum|record)\s+([A-Za-z_]\w*)`)
	javaMethPat = regexp.MustCompile(`^\s*(?:public|private|protected)\s+(?:static\s+)?(?:final\s+)?[A-Za-z0-9_<>,\[\]?\s]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:throws\s+[^{]+)?\{?\s*$`)
	ktPat       = regexp.MustCompile(`^\s*(?:public|private|internal|protected|open|data|sealed|abstract|suspend)?\s*(?:class|interface|object|fun)\s+([A-Za-z_]\w*)`)
	goPat       = regexp.MustCompile(`^(?:func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(|type\s+([A-Za-z_]\w*)\s+(?:struct|interface))`)
	rsPat       = regexp.MustCompile(`^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait|impl)\s+([A-Za-z_]\w*)`)
	cPat        = regexp.MustCompile(`^(?:class|struct|enum)\s+([A-Za-z_]\w*)|^[A-Za-z_][\w\s\*]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*\{`)

	ignoreDirs = map[string]bool{
		".git": true, ".hg": true, ".svn": true, "node_modules": true, ".venv": true, "venv": true,
		"__pycache__": true, "dist": true, "build": true, "target": true, ".next": true, ".cache": true,
		"renders": true, "out": true, "coverage": true, ".brk-token-carry": true,
	}
	codeExts = map[string]bool{
		".py": true, ".ts": true, ".tsx": true, ".js": true, ".jsx": true, ".mjs": true,
		".java": true, ".kt": true, ".go": true, ".rs": true, ".c": true, ".cpp": true, ".h": true,
	}
	badNames = map[string]bool{"if": true, "for": true, "while": true, "switch": true, "catch": true, "return": true, "new": true, "try": true, "else": true}
)

func StateDir() string {
	if v := strings.TrimSpace(os.Getenv("BRK_TOKEN_CARRY_HOME")); v != "" {
		abs, err := filepath.Abs(v)
		if err == nil {
			return abs
		}
		return v
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".brk-token-carry")
}

func NowISO() string { return time.Now().UTC().Format(time.RFC3339) }

func EstimateTokens(s string) int {
	if s == "" {
		return 0
	}
	n := (len(s) + 3) / 4
	if n < 1 {
		return 1
	}
	return n
}

func SHA256Hex12(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:6])
}

func HostTag(explicit string) string {
	if strings.TrimSpace(explicit) != "" {
		return explicit
	}
	if v := strings.TrimSpace(os.Getenv("BRK_TOKEN_CARRY_HOST")); v != "" {
		return v
	}
	return "go-cli"
}

func RecordTelemetry(tool string, rawChars, sentChars int, host, route, note string) {
	dir := StateDir()
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return
	}
	rawTok := (rawChars + 3) / 4
	sentTok := (sentChars + 3) / 4
	saved := rawTok - sentTok
	if saved < 0 {
		saved = 0
	}
	if len(note) > 120 {
		note = note[:120]
	}
	ev := map[string]any{
		"ts":               NowISO(),
		"host":             HostTag(host),
		"tool":             tool,
		"route":            route,
		"raw_chars":        rawChars,
		"sent_chars":       sentChars,
		"raw_est_tokens":   rawTok,
		"sent_est_tokens":  sentTok,
		"saved_est_tokens": saved,
	}
	if note != "" {
		ev["note"] = note
	}
	line, err := json.Marshal(ev)
	if err != nil {
		return
	}
	f, err := os.OpenFile(filepath.Join(dir, "telemetry.jsonl"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		return
	}
	defer f.Close()
	_, _ = f.Write(append(line, '\n'))
}

type bucket struct {
	Calls int `json:"calls"`
	Raw   int `json:"raw"`
	Sent  int `json:"sent"`
	Saved int `json:"saved"`
}

func StatsSummary(asJSON bool) string {
	tf := filepath.Join(StateDir(), "telemetry.jsonl")
	byHost := map[string]*bucket{}
	byTool := map[string]*bucket{}
	calls, raw, sent, saved := 0, 0, 0, 0
	if f, err := os.Open(tf); err == nil {
		defer f.Close()
		sc := bufio.NewScanner(f)
		for sc.Scan() {
			var ev struct {
				Host  string `json:"host"`
				Tool  string `json:"tool"`
				Raw   int    `json:"raw_est_tokens"`
				Sent  int    `json:"sent_est_tokens"`
				Saved int    `json:"saved_est_tokens"`
			}
			if err := json.Unmarshal(sc.Bytes(), &ev); err != nil {
				continue
			}
			if ev.Host == "" {
				ev.Host = "unknown"
			}
			if ev.Tool == "" {
				ev.Tool = "unknown"
			}
			calls++
			raw += ev.Raw
			sent += ev.Sent
			saved += ev.Saved
			if byHost[ev.Host] == nil {
				byHost[ev.Host] = &bucket{}
			}
			if byTool[ev.Tool] == nil {
				byTool[ev.Tool] = &bucket{}
			}
			for _, b := range []*bucket{byHost[ev.Host], byTool[ev.Tool]} {
				b.Calls++
				b.Raw += ev.Raw
				b.Sent += ev.Sent
				b.Saved += ev.Saved
			}
		}
	}
	pct := 0.0
	if raw > 0 {
		pct = float64(int(float64(saved)*1000.0/float64(raw)+0.5)) / 10.0
	}
	if asJSON {
		b, _ := json.MarshalIndent(map[string]any{
			"calls": calls, "raw_est_tokens": raw, "sent_est_tokens": sent,
			"saved_est_tokens": saved, "pct_saved": pct, "by_host": byHost, "by_tool": byTool,
		}, "", "  ")
		return string(b)
	}
	if calls == 0 {
		return "No telemetry recorded yet. Run `brk-token-carry run -- <cmd>` or call an MCP tool."
	}
	var sb strings.Builder
	fmt.Fprintf(&sb, "brk-token-carry Telemetry Summary (est. ~4 chars/token)\n%s\n", strings.Repeat("=", 54))
	fmt.Fprintf(&sb, "Total Calls : %d\nRaw Tokens  : %d\nSent Tokens : %d\nSaved Tokens: %d (%.1f%%)\n\nBy Tool:\n", calls, raw, sent, saved, pct)
	for name, b := range byTool {
		p := 0.0
		if b.Raw > 0 {
			p = float64(b.Saved) * 100.0 / float64(b.Raw)
		}
		fmt.Fprintf(&sb, "  - %-18s calls=%-4d raw=%7d sent=%7d saved=%7d (%.1f%%)\n", name, b.Calls, b.Raw, b.Sent, b.Saved, p)
	}
	sb.WriteString("\nBy Host:\n")
	for name, b := range byHost {
		p := 0.0
		if b.Raw > 0 {
			p = float64(b.Saved) * 100.0 / float64(b.Raw)
		}
		fmt.Fprintf(&sb, "  - %-18s calls=%-4d saved=%7d (%.1f%%)\n", name, b.Calls, b.Saved, p)
	}
	return strings.TrimRight(sb.String(), "\n")
}

func CompactText(raw string, maxErrors, tailLines, maxChars int) string {
	cleaned := strings.ReplaceAll(ansiRe.ReplaceAllString(raw, ""), "\r", "\n")
	rawLines := strings.Split(cleaned, "\n")
	var lines []string
	prev := ""
	dup, noise := 0, 0
	for _, ln := range rawLines {
		if strings.TrimSpace(ln) == "" {
			continue
		}
		if progressRe.MatchString(ln) || noiseAtRe.MatchString(ln) {
			noise++
			continue
		}
		if ln == prev {
			dup++
			continue
		}
		if dup > 0 {
			lines = append(lines, fmt.Sprintf("  ... (repeated %d more time(s))", dup))
			dup = 0
		}
		lines = append(lines, ln)
		prev = ln
	}
	if dup > 0 {
		lines = append(lines, fmt.Sprintf("  ... (repeated %d more time(s))", dup))
	}
	seen := map[string]bool{}
	var errs []string
	for _, ln := range lines {
		if errLineRe.MatchString(ln) {
			s := ln
			if len(s) > 240 {
				s = s[:240]
			}
			if !seen[s] {
				seen[s] = true
				errs = append(errs, s)
				if len(errs) >= maxErrors {
					break
				}
			}
		}
	}
	var sb strings.Builder
	fmt.Fprintf(&sb, "[lines=%d filtered_noise=%d]\n", len(rawLines), noise)
	if len(errs) > 0 {
		sb.WriteString("ERRORS/WARNINGS:\n")
		for _, e := range errs {
			fmt.Fprintf(&sb, "  %s\n", e)
		}
	}
	if tailLines < 1 {
		tailLines = 1
	}
	start := len(lines) - tailLines
	if start < 0 {
		start = 0
	}
	sb.WriteString("TAIL:\n")
	for _, ln := range lines[start:] {
		if len(ln) > 220 {
			ln = ln[:220]
		}
		fmt.Fprintf(&sb, "  %s\n", ln)
	}
	out := strings.TrimRight(sb.String(), "\n")
	if len(out) > maxChars {
		out = out[:maxChars] + "\n... [truncated]"
	}
	return out
}

func RunCompact(argv []string, cwd string, maxErrors, tailLines int, host string) (int, string, string, error) {
	if len(argv) == 0 {
		return 2, "", "", fmt.Errorf("empty command")
	}
	var cmd *exec.Cmd
	if len(argv) == 1 {
		if runtime.GOOS == "windows" {
			cmd = exec.Command("cmd.exe", "/c", argv[0])
		} else {
			cmd = exec.Command("/bin/sh", "-c", argv[0])
		}
	} else {
		cmd = exec.Command(argv[0], argv[1:]...)
	}
	if cwd != "" {
		cmd.Dir = cwd
	}
	var buf bytes.Buffer
	cmd.Stdout = &buf
	cmd.Stderr = &buf
	err := cmd.Run()
	exitCode := 0
	if err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			exitCode = ee.ExitCode()
		} else {
			return 1, "", "", err
		}
	}
	raw := buf.String()
	logDir := filepath.Join(StateDir(), "logs")
	_ = os.MkdirAll(logDir, 0o755)
	logPath := filepath.Join(logDir, fmt.Sprintf("cmd_%s.log", time.Now().UTC().Format("20060102_150405_000")))
	_ = os.WriteFile(logPath, []byte(raw), 0o644)
	compact := CompactText(raw, maxErrors, tailLines, 3200)
	out := fmt.Sprintf("[exit=%d | raw_log=%s]\n%s", exitCode, logPath, compact)
	RecordTelemetry("run_compact", len(raw), len(out), host, "go-exec", strings.Join(argv, " "))
	return exitCode, logPath, out, nil
}

func extractSymbols(text, ext string) []string {
	var out []string
	for i, line := range strings.Split(text, "\n") {
		ln := i + 1
		if ext == ".java" {
			if m := javaAnnPat.FindStringSubmatch(line); m != nil {
				ann := "@" + m[1]
				if len(m) > 2 && strings.TrimSpace(m[2]) != "" {
					ann += "(" + strings.TrimSpace(m[2]) + ")"
				}
				out = append(out, fmt.Sprintf("L%d %s", ln, ann))
				continue
			}
			if m := javaTypePat.FindStringSubmatch(line); m != nil {
				out = append(out, fmt.Sprintf("L%d %s", ln, m[1]))
				continue
			}
			if m := javaMethPat.FindStringSubmatch(line); m != nil && !badNames[m[1]] {
				out = append(out, fmt.Sprintf("L%d %s()", ln, m[1]))
			}
			continue
		}
		var pat *regexp.Regexp
		switch ext {
		case ".py":
			pat = pyPat
		case ".kt":
			pat = ktPat
		case ".go":
			pat = goPat
		case ".rs":
			pat = rsPat
		case ".ts", ".tsx", ".js", ".jsx", ".mjs":
			pat = jsPat
		default:
			pat = cPat
		}
		if m := pat.FindStringSubmatch(line); m != nil {
			for _, g := range m[1:] {
				if g != "" && !badNames[g] {
					out = append(out, fmt.Sprintf("L%d %s", ln, g))
					break
				}
			}
		}
	}
	return out
}

func BuildRepoMap(root string, maxFiles int, host string) string {
	if root == "" {
		root = "."
	}
	base, err := filepath.Abs(root)
	if err != nil {
		base = root
	}
	var files []string
	_ = filepath.WalkDir(base, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if d.IsDir() {
			if path != base {
				name := d.Name()
				if ignoreDirs[name] || strings.HasPrefix(name, ".") {
					return filepath.SkipDir
				}
			}
			return nil
		}
		if codeExts[strings.ToLower(filepath.Ext(d.Name()))] {
			files = append(files, path)
		}
		return nil
	})
	sort.Strings(files)
	rawChars := 0
	var lines []string
	for i, f := range files {
		if i >= maxFiles {
			lines = append(lines, fmt.Sprintf("... [capped at %d files]", maxFiles))
			break
		}
		data, err := os.ReadFile(f)
		if err != nil {
			continue
		}
		text := string(data)
		rawChars += len(text)
		rel, _ := filepath.Rel(base, f)
		rel = filepath.ToSlash(rel)
		syms := extractSymbols(text, strings.ToLower(filepath.Ext(f)))
		lineCnt := strings.Count(text, "\n") + 1
		if len(syms) > 0 {
			extra := ""
			if len(syms) > 20 {
				extra = fmt.Sprintf("; +%d more", len(syms)-20)
				syms = syms[:20]
			}
			lines = append(lines, fmt.Sprintf("%s (%dL): %s%s", rel, lineCnt, strings.Join(syms, "; "), extra))
		} else {
			lines = append(lines, fmt.Sprintf("%s (%dL)", rel, lineCnt))
		}
	}
	res := fmt.Sprintf("No matching source files found under %s", base)
	if len(lines) > 0 {
		res = strings.Join(lines, "\n")
	}
	RecordTelemetry("repo_map", rawChars, len(res), host, "go-map", filepath.Base(base))
	return res
}

func ReadSlice(pathStr string, startLine, endLine int, force bool, host string) (string, error) {
	p, err := filepath.Abs(pathStr)
	if err != nil {
		p = pathStr
	}
	raw, err := os.ReadFile(p)
	if err != nil {
		return "", err
	}
	text := string(raw)
	lines := strings.Split(text, "\n")
	if startLine < 1 {
		startLine = 1
	}
	if endLine > len(lines) {
		endLine = len(lines)
	}
	if endLine < startLine {
		endLine = startLine
	}
	var sb strings.Builder
	for i := startLine; i <= endLine; i++ {
		fmt.Fprintf(&sb, "%d: %s", i, lines[i-1])
		if i < endLine {
			sb.WriteByte('\n')
		}
	}
	body := sb.String()
	digest := SHA256Hex12([]byte(body))
	key := fmt.Sprintf("%s:%d-%d", p, startLine, endLine)
	cacheFile := filepath.Join(StateDir(), "slice_cache.json")
	cache := map[string]string{}
	if b, err := os.ReadFile(cacheFile); err == nil {
		_ = json.Unmarshal(b, &cache)
	}
	if !force && cache[key] == digest {
		msg := fmt.Sprintf("UNCHANGED (cached sha256=%s) %s:%d-%d — reuse earlier context or pass force=true.", digest, filepath.Base(p), startLine, endLine)
		rawLen := len(text)
		if len(body) > rawLen {
			rawLen = len(body)
		}
		RecordTelemetry("read_slice", rawLen, len(msg), host, "slice-cache", filepath.Base(p))
		return msg, nil
	}
	cache[key] = digest
	_ = os.MkdirAll(StateDir(), 0o755)
	if b, err := json.MarshalIndent(cache, "", "  "); err == nil {
		_ = os.WriteFile(cacheFile, append(b, '\n'), 0o644)
	}
	out := fmt.Sprintf("[%s L%d-L%d/%d sha256=%s]\n%s", filepath.Base(p), startLine, endLine, len(lines), digest, body)
	RecordTelemetry("read_slice", len(text), len(out), host, "slice-read", filepath.Base(p))
	return out, nil
}
