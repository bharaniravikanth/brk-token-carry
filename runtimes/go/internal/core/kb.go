package core

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

const sqliteSchema = `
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
INSERT OR IGNORE INTO meta(k,v) VALUES('schema_version','4');
INSERT OR IGNORE INTO meta(k,v) VALUES('total_origin_tokens_invested','0');
INSERT OR IGNORE INTO meta(k,v) VALUES('total_carry_forward_tokens_saved','0');
`

var (
	secretRe  = regexp.MustCompile(`(?i)(?:sk-[a-zA-Z0-9_-]{16,}|sk-ant-[a-zA-Z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[a-zA-Z0-9]{20,}|github_pat_[a-zA-Z0-9_]{20,}|xox[baprs]-[a-zA-Z0-9-]{16,}|(?:bearer\s+|api[_-]?key["']?\s*[:=]\s*["']?)[a-zA-Z0-9._-]{16,})`)
	keySlugRe = regexp.MustCompile(`[^a-z0-9._:-]+`)
	wsRe      = regexp.MustCompile(`\s+`)
	validKind = map[string]bool{"fact": true, "arch": true, "gotcha": true, "command": true}
	kindRank  = map[string]int{"arch": 0, "command": 1, "gotcha": 2, "fact": 3}
)

func AutoPersistEnabled() bool {
	v := strings.ToLower(strings.TrimSpace(os.Getenv("BRK_TOKEN_CARRY_AUTO_PERSIST")))
	if v == "" {
		return true
	}
	return v != "0" && v != "false" && v != "no" && v != "off"
}

func redactText(s string, maxChars int) string {
	clean := secretRe.ReplaceAllString(s, "[REDACTED]")
	if len(clean) <= maxChars {
		return clean
	}
	return clean[:maxChars] + "\n...[truncated]"
}

func LogExchange(tool, queryText, resultText, root, scope, host string) {
	if !AutoPersistEnabled() {
		return
	}
	if scope != "global" {
		scope = "repo"
	}
	base, _ := filepath.Abs(root)
	db := KBPath(base, scope)
	if err := ensureDB(db); err != nil {
		return
	}
	now := NowISO()
	sql := fmt.Sprintf("INSERT INTO query_log(ts,session_id,host,tool,query_text,result_text,raw_est_tokens,sent_est_tokens) VALUES(%s,%s,%s,%s,%s,%s,%d,%d); INSERT OR REPLACE INTO meta(k,v) VALUES('updated_at',%s);",
		sqlText(now), sqlText(activeSID(host)), sqlText(HostTag(host)), sqlText(tool),
		sqlText(redactText(queryText, 2000)), sqlText(redactText(resultText, 4000)),
		EstimateTokens(queryText), EstimateTokens(resultText), sqlText(now))
	_, _ = runSQL(db, sql, false)
}

type KBEntry struct {
	ID                string `json:"id"`
	Key               string `json:"key"`
	Scope             string `json:"scope"`
	Topic             string `json:"topic"`
	Kind              string `json:"kind"`
	Summary           string `json:"summary"`
	SourceFilesJSON   string `json:"source_files_json"`
	FileHashesJSON    string `json:"file_hashes_json"`
	Hits              int    `json:"hits"`
	TokensBurntOrigin int    `json:"tokens_burnt_origin"`
}

func KBPath(root, scope string) string {
	if scope == "global" {
		return filepath.Join(StateDir(), "global_kb.db")
	}
	base, _ := filepath.Abs(root)
	return filepath.Join(base, ".brk-token-carry", "kb.db")
}

func sqlText(s string) string {
	if s == "" {
		return "''"
	}
	return "CAST(X'" + hex.EncodeToString([]byte(s)) + "' AS TEXT)"
}

func activeSID(host string) string {
	if v := strings.TrimSpace(os.Getenv("BRK_TOKEN_CARRY_SESSION")); v != "" {
		return v
	}
	return HostTag(host) + "-" + strings.ReplaceAll(NowISO()[:10], "-", "")
}

func runSQL(db, sql string, asJSON bool) (string, error) {
	_ = os.MkdirAll(filepath.Dir(db), 0o755)
	args := []string{"-bail", db}
	if asJSON {
		args = []string{"-bail", "-json", db}
	}
	cmd := exec.Command("sqlite3", args...)
	cmd.Stdin = strings.NewReader(sql + "\n")
	var out, errBuf bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errBuf
	if err := cmd.Run(); err != nil {
		return "", fmt.Errorf("sqlite3 error: %s %s", err, errBuf.String())
	}
	return strings.TrimSpace(out.String()), nil
}

func ensureDB(db string) error {
	_, err := runSQL(db, sqliteSchema, false)
	return err
}

func queryEntries(db, sql string) []KBEntry {
	_ = ensureDB(db)
	raw, err := runSQL(db, sql, true)
	if err != nil || raw == "" {
		return nil
	}
	idx := strings.IndexByte(raw, '[')
	if idx < 0 {
		return nil
	}
	var rows []KBEntry
	_ = json.Unmarshal([]byte(raw[idx:]), &rows)
	return rows
}

func getMeta(db, key, def string) string {
	raw, err := runSQL(db, "SELECT v FROM meta WHERE k="+sqlText(key)+";", true)
	if err != nil || !strings.Contains(raw, "[") {
		return def
	}
	var rows []struct{ V string `json:"v"` }
	_ = json.Unmarshal([]byte(raw[strings.IndexByte(raw, '['):]), &rows)
	if len(rows) == 0 {
		return def
	}
	return rows[0].V
}

func fileHash(base, f string) string {
	p := f
	if !filepath.IsAbs(p) {
		p = filepath.Join(base, p)
	}
	b, err := os.ReadFile(p)
	if err != nil {
		return ""
	}
	return SHA256Hex12(b)
}

func entryStatus(base string, e KBEntry) (string, []string) {
	fh := map[string]string{}
	_ = json.Unmarshal([]byte(e.FileHashesJSON), &fh)
	if len(fh) == 0 {
		return "FRESH", nil
	}
	var stale []string
	for fp, oldH := range fh {
		if fileHash(base, fp) != oldH {
			if filepath.IsAbs(fp) {
				stale = append(stale, filepath.Base(fp))
			} else {
				stale = append(stale, fp)
			}
		}
	}
	if len(stale) > 0 {
		return "STALE", stale
	}
	return "FRESH", nil
}

func KBSave(key, summary, topic, kind string, sourceFiles []string, tokensBurnt int, root, scope, host string) (string, string, KBEntry, string, error) {
	if scope != "global" {
		scope = "repo"
	}
	base, _ := filepath.Abs(root)
	db := KBPath(base, scope)
	if err := ensureDB(db); err != nil {
		return "", scope, KBEntry{}, db, err
	}
	if !validKind[kind] {
		kind = "fact"
	}
	if strings.TrimSpace(topic) == "" {
		topic = "general"
	}
	cleanSum := strings.TrimSpace(wsRe.ReplaceAllString(summary, " "))
	if len(cleanSum) > 360 {
		cleanSum = cleanSum[:360]
	}
	cleanKey := strings.Trim(keySlugRe.ReplaceAllString(strings.ToLower(strings.TrimSpace(key)), "-"), "-")
	if cleanKey == "" {
		cleanKey = "note"
	}
	rels := []string{}
	fh := map[string]string{}
	for _, sf := range sourceFiles {
		ap, _ := filepath.Abs(sf)
		rel := ap
		if scope != "global" {
			if r, err := filepath.Rel(base, ap); err == nil && !strings.HasPrefix(r, "..") {
				rel = filepath.ToSlash(r)
			}
		}
		rels = append(rels, rel)
		if h := fileHash(base, rel); h != "" {
			fh[rel] = h
		}
	}
	relsB, _ := json.Marshal(rels)
	fhB, _ := json.Marshal(fh)
	if tokensBurnt < 0 {
		tokensBurnt = 0
	}
	ex := queryEntries(db, "SELECT id, tokens_burnt_origin FROM entries WHERE key="+sqlText(cleanKey)+";")
	now, htag := NowISO(), HostTag(host)
	curTot, _ := strconv.Atoi(getMeta(db, "total_origin_tokens_invested", "0"))
	action, eid := "saved", ""
	if len(ex) > 0 {
		action, eid = "updated", ex[0].ID
		newOrig := ex[0].TokensBurntOrigin
		if tokensBurnt > newOrig {
			newOrig = tokensBurnt
		}
		sql := fmt.Sprintf("UPDATE entries SET topic=%s,kind=%s,summary=%s,source_files_json=%s,file_hashes_json=%s,updated_by_host=%s,updated_at=%s,scope=%s,tokens_burnt_origin=%d WHERE key=%s; INSERT OR REPLACE INTO meta(k,v) VALUES('total_origin_tokens_invested',%s); INSERT OR REPLACE INTO meta(k,v) VALUES('updated_at',%s);",
			sqlText(topic), sqlText(kind), sqlText(cleanSum), sqlText(string(relsB)), sqlText(string(fhB)), sqlText(htag), sqlText(now), sqlText(scope), newOrig, sqlText(cleanKey), sqlText(strconv.Itoa(curTot+(newOrig-ex[0].TokensBurntOrigin))), sqlText(now))
		_, err := runSQL(db, sql, false)
		return action, scope, KBEntry{ID: eid, Key: cleanKey}, db, err
	}
	cntRows, _ := runSQL(db, "SELECT COUNT(*) AS c FROM entries;", true)
	cnt := 0
	var cArr []struct{ C int `json:"c"` }
	if strings.Contains(cntRows, "[") {
		_ = json.Unmarshal([]byte(cntRows[strings.IndexByte(cntRows, '['):]), &cArr)
		if len(cArr) > 0 {
			cnt = cArr[0].C
		}
	}
	pref := "kb_"
	if scope == "global" {
		pref = "gkb_"
	}
	eid = fmt.Sprintf("%s%03d", pref, cnt+1)
	sql := fmt.Sprintf("INSERT INTO entries(id,key,scope,topic,kind,summary,source_files_json,file_hashes_json,created_by_host,updated_by_host,updated_at,hits,tokens_burnt_origin,tokens_saved_total) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%d,0); INSERT OR REPLACE INTO meta(k,v) VALUES('total_origin_tokens_invested',%s); INSERT OR REPLACE INTO meta(k,v) VALUES('updated_at',%s);",
		sqlText(eid), sqlText(cleanKey), sqlText(scope), sqlText(topic), sqlText(kind), sqlText(cleanSum), sqlText(string(relsB)), sqlText(string(fhB)), sqlText(htag), sqlText(htag), sqlText(now), tokensBurnt, sqlText(strconv.Itoa(curTot+tokensBurnt)), sqlText(now))
	_, err := runSQL(db, sql, false)
	return action, scope, KBEntry{ID: eid, Key: cleanKey}, db, err
}

func KBDelete(keyOrID, root, scope string) bool {
	base, _ := filepath.Abs(root)
	scopes := []string{"repo"}
	if scope == "global" {
		scopes = []string{"global"}
	} else if scope == "both" {
		scopes = []string{"repo", "global"}
	}
	removed := false
	for _, sc := range scopes {
		db := KBPath(base, sc)
		if _, err := os.Stat(db); err != nil {
			continue
		}
		before := len(queryEntries(db, "SELECT id FROM entries;"))
		_, _ = runSQL(db, "DELETE FROM entries WHERE key="+sqlText(keyOrID)+" OR id="+sqlText(keyOrID)+";", false)
		if len(queryEntries(db, "SELECT id FROM entries;")) < before {
			removed = true
		}
	}
	return removed
}

func KBConfirm(keep bool, scope, root, host string) string {
	base, _ := filepath.Abs(root)
	sid := activeSID(host)
	if scope == "" {
		scope = "repo"
	}
	if keep {
		for _, s := range []string{"repo", "global"} {
			db := KBPath(base, s)
			if _, err := os.Stat(db); err != nil {
				continue
			}
			_, _ = runSQL(db, fmt.Sprintf("INSERT OR REPLACE INTO session_confirmations(session_id,scope,decision,decided_at) VALUES(%s,%s,'keep',%s);", sqlText(sid), sqlText(s), sqlText(NowISO())), false)
		}
		return fmt.Sprintf("CONFIRMED [KEEP | session=%s]\n%s", sid, KBBrief(root, 1800, "both", host))
	}
	targets := []string{"repo"}
	if scope == "global" {
		targets = []string{"global"}
	} else if scope == "both" {
		targets = []string{"repo", "global"}
	}
	deleted := 0
	for _, s := range targets {
		db := KBPath(base, s)
		if _, err := os.Stat(db); err != nil {
			continue
		}
		deleted += len(queryEntries(db, "SELECT id FROM entries;"))
		qRaw, _ := runSQL(db, "SELECT COUNT(*) AS c FROM query_log;", true)
		var qArr []struct{ C int `json:"c"` }
		if strings.Contains(qRaw, "[") {
			_ = json.Unmarshal([]byte(qRaw[strings.IndexByte(qRaw, '['):]), &qArr)
			if len(qArr) > 0 {
				deleted += qArr[0].C
			}
		}
		_, _ = runSQL(db, fmt.Sprintf("DELETE FROM entries; DELETE FROM query_log; INSERT OR REPLACE INTO meta(k,v) VALUES('total_origin_tokens_invested','0'); INSERT OR REPLACE INTO meta(k,v) VALUES('total_carry_forward_tokens_saved','0'); INSERT OR REPLACE INTO session_confirmations(session_id,scope,decision,decided_at) VALUES(%s,%s,'clean',%s); VACUUM;", sqlText(sid), sqlText(s), sqlText(NowISO())), false)
	}
	return fmt.Sprintf("CLEANED [session=%s | scope=%s | deleted=%d entries]", sid, scope, deleted)
}

type scopedRef struct {
	scope string
	entry KBEntry
}

func formatScoped(base string, items []scopedRef) (string, int) {
	var sb strings.Builder
	origin := 0
	for i, it := range items {
		st, stale := entryStatus(base, it.entry)
		scTag := "[REPO]"
		if it.scope == "global" {
			scTag = "[GLOBAL]"
		}
		stTag := "[FRESH]"
		if st == "STALE" {
			if len(stale) > 2 {
				stale = stale[:2]
			}
			stTag = "[STALE: " + strings.Join(stale, ", ") + "]"
		}
		if i > 0 {
			sb.WriteByte('\n')
		}
		fmt.Fprintf(&sb, "- %s %s (%s/%s) %s: %s", scTag, stTag, it.entry.Kind, it.entry.Topic, it.entry.Key, it.entry.Summary)
		origin += it.entry.TokensBurntOrigin
	}
	return sb.String(), origin
}

func KBBrief(root string, maxChars int, scope, host string) string {
	return KBBriefOpt(root, maxChars, scope, host, true)
}

func KBBriefOpt(root string, maxChars int, scope, host string, requireConfirm bool) string {
	if scope == "" {
		scope = "both"
	}
	base, _ := filepath.Abs(root)
	sid := activeSID(host)
	scopes := []string{"repo", "global"}
	if scope == "repo" || scope == "global" {
		scopes = []string{scope}
	}
	var items []scopedRef
	repoCnt, globCnt, fresh, stale, totalSaved := 0, 0, 0, 0, 0
	unconfirmed := false
	for _, sc := range scopes {
		db := KBPath(base, sc)
		if _, err := os.Stat(db); err != nil {
			continue
		}
		rows := queryEntries(db, "SELECT * FROM entries;")
		if len(rows) > 0 && requireConfirm {
			decRaw, _ := runSQL(db, "SELECT decision FROM session_confirmations WHERE session_id="+sqlText(sid)+";", true)
			if !strings.Contains(decRaw, "decision") {
				unconfirmed = true
			}
		}
		sv, _ := strconv.Atoi(getMeta(db, "total_carry_forward_tokens_saved", "0"))
		totalSaved += sv
		for _, r := range rows {
			items = append(items, scopedRef{scope: sc, entry: r})
			if sc == "repo" {
				repoCnt++
			} else {
				globCnt++
			}
			if st, _ := entryStatus(base, r); st == "STALE" {
				stale++
			} else {
				fresh++
			}
		}
	}
	if requireConfirm && unconfirmed && len(items) > 0 {
		return fmt.Sprintf("[CONFIRM_REQUIRED | session=%s | repo=%d global=%d notes (fresh=%d stale=%d)]\nSaved SQLite knowledge exists from previous sessions. Ask the user: 'Continue with saved knowledge?' Then call `kb_confirm(keep=true)` to load & reuse it, OR `kb_confirm(keep=false, scope=\"repo\")` to wipe the DB.", sid, repoCnt, globCnt, fresh, stale)
	}
	if len(items) == 0 {
		return fmt.Sprintf("No KB yet for %s (scope=%s). Call `kb_save` once to persist understanding.", filepath.Base(base), scope)
	}
	sort.SliceStable(items, func(i, j int) bool {
		if items[i].scope != items[j].scope {
			return items[i].scope == "repo"
		}
		if kindRank[items[i].entry.Kind] != kindRank[items[j].entry.Kind] {
			return kindRank[items[i].entry.Kind] < kindRank[items[j].entry.Kind]
		}
		return items[i].entry.Hits > items[j].entry.Hits
	})
	var chosen []scopedRef
	used := 0
	for _, it := range items {
		est := len(it.entry.Key) + len(it.entry.Summary) + 46
		if len(chosen) > 0 && used+est > maxChars {
			break
		}
		chosen = append(chosen, it)
		used += est
	}
	body, origin := formatScoped(base, chosen)
	saved := origin - EstimateTokens(body)
	if saved < 0 {
		saved = 0
	}
	for _, it := range chosen {
		_, _ = runSQL(KBPath(base, it.scope), "UPDATE entries SET hits=hits+1 WHERE key="+sqlText(it.entry.Key)+";", false)
	}
	out := fmt.Sprintf("[KB BRIEF (%s, sqlite): %s | %d/%d entries | fresh=%d stale=%d | total_saved_all_sessions≈%d tok]\n%s",
		scope, filepath.Base(base), len(chosen), len(items), fresh, stale, totalSaved+saved, body)
	rawChars := origin * 4
	if len(out) > rawChars {
		rawChars = len(out)
	}
	RecordTelemetry("kb_brief", rawChars, len(out), host, "sqlite-"+scope, filepath.Base(base))
	return out
}

func KBRecall(query, topic, kind string, maxItems int, root, scope, host string) string {
	if scope == "" {
		scope = "both"
	}
	base, _ := filepath.Abs(root)
	scopes := []string{"repo", "global"}
	if scope == "repo" || scope == "global" {
		scopes = []string{scope}
	}
	var terms []string
	for _, t := range regexp.MustCompile(`\W+`).Split(strings.TrimSpace(query), -1) {
		if t != "" {
			terms = append(terms, `"`+t+`"`)
		}
	}
	fts := strings.Join(terms, " OR ")
	var picked []scopedRef
	total := 0
	for _, sc := range scopes {
		db := KBPath(base, sc)
		if _, err := os.Stat(db); err != nil {
			continue
		}
		total += len(queryEntries(db, "SELECT id FROM entries;"))
		where := ""
		if topic != "" {
			where += " AND LOWER(e.topic)=LOWER(" + sqlText(topic) + ")"
		}
		if kind != "" {
			where += " AND LOWER(e.kind)=LOWER(" + sqlText(kind) + ")"
		}
		sql := fmt.Sprintf("SELECT e.* FROM entries e WHERE 1=1%s ORDER BY e.hits DESC LIMIT %d;", where, maxItems)
		if fts != "" {
			sql = fmt.Sprintf("SELECT e.* FROM entries_fts JOIN entries e ON e.rowid=entries_fts.rowid WHERE entries_fts MATCH %s%s ORDER BY bm25(entries_fts), e.hits DESC LIMIT %d;", sqlText(fts), where, maxItems)
		}
		for _, r := range queryEntries(db, sql) {
			picked = append(picked, scopedRef{scope: sc, entry: r})
		}
	}
	if total == 0 {
		return "Knowledge base empty. Save facts with kb_save."
	}
	if len(picked) == 0 {
		return fmt.Sprintf("No KB entries matched query='%s'.", query)
	}
	if len(picked) > maxItems {
		picked = picked[:maxItems]
	}
	body, origin := formatScoped(base, picked)
	saved := origin - EstimateTokens(body)
	if saved < 0 {
		saved = 0
	}
	out := fmt.Sprintf("[KB RECALL (%s): %d/%d entries | origin_invested≈%d tok | carry_saved≈%d tok]\n%s",
		scope, len(picked), total, origin, saved, body)
	rawChars := origin * 4
	if len(out) > rawChars {
		rawChars = len(out)
	}
	RecordTelemetry("kb_recall", rawChars, len(out), host, "sqlite-"+scope, query)
	return out
}

func KBExport(root, scope string, maxChars int, host string) string {
	if scope == "" {
		scope = "both"
	}
	base, _ := filepath.Abs(root)
	scopes := []string{"repo", "global"}
	if scope == "repo" || scope == "global" {
		scopes = []string{scope}
	}
	var items []scopedRef
	for _, sc := range scopes {
		db := KBPath(base, sc)
		if _, err := os.Stat(db); err != nil {
			continue
		}
		for _, r := range queryEntries(db, "SELECT * FROM entries;") {
			items = append(items, scopedRef{scope: sc, entry: r})
		}
	}
	if len(items) == 0 {
		return fmt.Sprintf("No KB entries found for %s (scope=%s).", filepath.Base(base), scope)
	}
	if len(items) > 20 {
		items = items[:20]
	}
	body, origin := formatScoped(base, items)
	card := fmt.Sprintf("# brk-token-carry Knowledge Card — %s (scope=%s)\n> Paste once into ANY model.\n\n%s\n", filepath.Base(base), scope, body)
	rawChars := origin * 4
	if len(card) > rawChars {
		rawChars = len(card)
	}
	RecordTelemetry("kb_export", rawChars, len(card), host, "sqlite-export-"+scope, filepath.Base(base))
	return card
}
