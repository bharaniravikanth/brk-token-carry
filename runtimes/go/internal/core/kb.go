package core

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

type KBEntry struct {
	ID                string            `json:"id"`
	Key               string            `json:"key"`
	Scope             string            `json:"scope"`
	Topic             string            `json:"topic"`
	Kind              string            `json:"kind"`
	Summary           string            `json:"summary"`
	SourceFiles       []string          `json:"source_files"`
	FileHashes        map[string]string `json:"file_hashes"`
	CreatedByHost     string            `json:"created_by_host,omitempty"`
	UpdatedByHost     string            `json:"updated_by_host,omitempty"`
	UpdatedAt         string            `json:"updated_at"`
	Hits              int               `json:"hits"`
	TokensBurntOrigin int               `json:"tokens_burnt_origin"`
	TokensSavedTotal  int               `json:"tokens_saved_total"`
}

type KBFile struct {
	SchemaVersion               int       `json:"schema_version"`
	Scope                       string    `json:"scope"`
	Project                     string    `json:"project"`
	UpdatedAt                   string    `json:"updated_at"`
	TotalOriginTokensInvested   int       `json:"total_origin_tokens_invested"`
	TotalCarryForwardTokensSave int       `json:"total_carry_forward_tokens_saved"`
	Entries                     []KBEntry `json:"entries"`
}

var (
	keySlugRe = regexp.MustCompile(`[^a-z0-9._:-]+`)
	wsRe      = regexp.MustCompile(`\s+`)
	validKind = map[string]bool{"fact": true, "arch": true, "gotcha": true, "command": true}
	kindRank  = map[string]int{"arch": 0, "command": 1, "gotcha": 2, "fact": 3}
)

func KBPath(root, scope string) string {
	if scope == "global" {
		return filepath.Join(StateDir(), "global_kb.json")
	}
	base, _ := filepath.Abs(root)
	return filepath.Join(base, ".brk-token-carry", "kb.json")
}

func loadKB(root, scope string) KBFile {
	sc := "repo"
	label := filepath.Base(root)
	if scope == "global" {
		sc = "global"
		label = "GLOBAL"
	}
	empty := KBFile{SchemaVersion: 2, Scope: sc, Project: label, UpdatedAt: NowISO(), Entries: []KBEntry{}}
	b, err := os.ReadFile(KBPath(root, sc))
	if err != nil {
		return empty
	}
	var kb KBFile
	if err := json.Unmarshal(b, &kb); err != nil {
		return empty
	}
	if kb.Entries == nil {
		kb.Entries = []KBEntry{}
	}
	if kb.Scope == "" {
		kb.Scope = sc
	}
	return kb
}

func saveKB(kb KBFile, root, scope string) (string, error) {
	if scope != "global" {
		scope = "repo"
	}
	kp := KBPath(root, scope)
	if err := os.MkdirAll(filepath.Dir(kp), 0o755); err != nil {
		return "", err
	}
	kb.Scope = scope
	kb.UpdatedAt = NowISO()
	b, err := json.MarshalIndent(kb, "", "  ")
	if err != nil {
		return "", err
	}
	return kp, os.WriteFile(kp, append(b, '\n'), 0o644)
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
	if len(e.FileHashes) == 0 {
		return "FRESH", nil
	}
	var stale []string
	for fp, oldH := range e.FileHashes {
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
	fhashes := map[string]string{}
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
			fhashes[rel] = h
		}
	}
	kb := loadKB(base, scope)
	if tokensBurnt < 0 {
		tokensBurnt = 0
	}
	idx := -1
	for i := range kb.Entries {
		if kb.Entries[i].Key == cleanKey {
			idx = i
			break
		}
	}
	action := "saved"
	var entry KBEntry
	if idx >= 0 {
		e := &kb.Entries[idx]
		e.Topic, e.Kind, e.Summary, e.SourceFiles, e.FileHashes = topic, kind, cleanSum, rels, fhashes
		e.Scope, e.UpdatedAt, e.UpdatedByHost = scope, NowISO(), HostTag(host)
		if tokensBurnt > e.TokensBurntOrigin {
			kb.TotalOriginTokensInvested += tokensBurnt - e.TokensBurntOrigin
			e.TokensBurntOrigin = tokensBurnt
		}
		entry = *e
		action = "updated"
	} else {
		pref := "kb_"
		if scope == "global" {
			pref = "gkb_"
		}
		entry = KBEntry{
			ID: fmt.Sprintf("%s%03d", pref, len(kb.Entries)+1), Key: cleanKey, Scope: scope,
			Topic: topic, Kind: kind, Summary: cleanSum, SourceFiles: rels, FileHashes: fhashes,
			CreatedByHost: HostTag(host), UpdatedAt: NowISO(), TokensBurntOrigin: tokensBurnt,
		}
		kb.Entries = append(kb.Entries, entry)
		kb.TotalOriginTokensInvested += tokensBurnt
	}
	kp, err := saveKB(kb, base, scope)
	return action, scope, entry, kp, err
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
		kb := loadKB(base, sc)
		var kept []KBEntry
		for _, e := range kb.Entries {
			if e.Key == keyOrID || e.ID == keyOrID {
				removed = true
				continue
			}
			kept = append(kept, e)
		}
		if len(kept) != len(kb.Entries) {
			kb.Entries = kept
			_, _ = saveKB(kb, base, sc)
		}
	}
	return removed
}

type scopedRef struct {
	scope string
	entry *KBEntry
}

func formatScoped(base string, items []scopedRef) (string, int) {
	var sb strings.Builder
	originSum := 0
	for i, it := range items {
		st, stale := entryStatus(base, *it.entry)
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
		originSum += it.entry.TokensBurntOrigin
	}
	return sb.String(), originSum
}

func loadScoped(base, scope string) ([]scopedRef, map[string]*KBFile) {
	if scope == "" {
		scope = "both"
	}
	order := []string{"repo", "global"}
	if scope == "repo" || scope == "global" {
		order = []string{scope}
	}
	stores := map[string]*KBFile{}
	var items []scopedRef
	for _, sc := range order {
		kb := loadKB(base, sc)
		stores[sc] = &kb
		for i := range stores[sc].Entries {
			items = append(items, scopedRef{scope: sc, entry: &stores[sc].Entries[i]})
		}
	}
	return items, stores
}

func KBBrief(root string, maxChars int, scope, host string) string {
	if scope == "" {
		scope = "both"
	}
	base, _ := filepath.Abs(root)
	items, stores := loadScoped(base, scope)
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
	used, fresh, stale := 0, 0, 0
	for _, it := range items {
		est := len(it.entry.Key) + len(it.entry.Summary) + 46
		if len(chosen) > 0 && used+est > maxChars {
			break
		}
		if st, _ := entryStatus(base, *it.entry); st == "STALE" {
			stale++
		} else {
			fresh++
		}
		chosen = append(chosen, it)
		used += est
	}
	body, originSum := formatScoped(base, chosen)
	sentTok := EstimateTokens(body)
	savedTok := originSum - sentTok
	if savedTok < 0 {
		savedTok = 0
	}
	dirty := map[string]bool{}
	for _, it := range chosen {
		it.entry.Hits++
		dirty[it.scope] = true
	}
	for sc := range dirty {
		scOrigin := 0
		for _, it := range chosen {
			if it.scope == sc {
				scOrigin += it.entry.TokensBurntOrigin
			}
		}
		if originSum > 0 {
			stores[sc].TotalCarryForwardTokensSave += int(float64(savedTok)*float64(scOrigin)/float64(originSum) + 0.5)
		}
		_, _ = saveKB(*stores[sc], base, sc)
	}
	totalAll := 0
	for _, st := range stores {
		totalAll += st.TotalCarryForwardTokensSave
	}
	out := fmt.Sprintf("[KB BRIEF (%s): %s | %d/%d entries | fresh=%d stale=%d | total_saved_all_sessions≈%d tok]\n%s",
		scope, filepath.Base(base), len(chosen), len(items), fresh, stale, totalAll, body)
	rawChars := originSum * 4
	if len(out) > rawChars {
		rawChars = len(out)
	}
	RecordTelemetry("kb_brief", rawChars, len(out), host, "kb-"+scope, filepath.Base(base))
	return out
}

func KBRecall(query, topic, kind string, maxItems int, root, scope, host string) string {
	if scope == "" {
		scope = "both"
	}
	base, _ := filepath.Abs(root)
	items, stores := loadScoped(base, scope)
	if len(items) == 0 {
		return "Knowledge base empty. Save facts with kb_save."
	}
	var terms []string
	for _, t := range regexp.MustCompile(`\W+`).Split(strings.ToLower(query), -1) {
		if t != "" {
			terms = append(terms, t)
		}
	}
	type scored struct {
		score int
		ref   scopedRef
	}
	var list []scored
	for _, it := range items {
		if topic != "" && !strings.EqualFold(it.entry.Topic, topic) {
			continue
		}
		if kind != "" && !strings.EqualFold(it.entry.Kind, kind) {
			continue
		}
		key := strings.ToLower(it.entry.Key)
		hay := strings.ToLower(key + " " + it.entry.Topic + " " + it.entry.Summary)
		sc := 0
		if len(terms) == 0 {
			sc = 1
		} else {
			for _, t := range terms {
				if strings.Contains(key, t) {
					sc += 2
				} else if strings.Contains(hay, t) {
					sc++
				}
			}
		}
		if sc > 0 {
			list = append(list, scored{score: sc, ref: it})
		}
	}
	sort.SliceStable(list, func(i, j int) bool { return list[i].score > list[j].score })
	if len(list) > maxItems {
		list = list[:maxItems]
	}
	if len(list) == 0 {
		return fmt.Sprintf("No KB entries matched query='%s'.", query)
	}
	var picked []scopedRef
	for _, s := range list {
		picked = append(picked, s.ref)
	}
	body, originSum := formatScoped(base, picked)
	sentTok := EstimateTokens(body)
	savedTok := originSum - sentTok
	if savedTok < 0 {
		savedTok = 0
	}
	dirty := map[string]bool{}
	for _, it := range picked {
		it.entry.Hits++
		dirty[it.scope] = true
	}
	for sc := range dirty {
		_, _ = saveKB(*stores[sc], base, sc)
	}
	out := fmt.Sprintf("[KB RECALL (%s): %d/%d entries | origin_invested≈%d tok | carry_saved≈%d tok]\n%s",
		scope, len(picked), len(items), originSum, savedTok, body)
	rawChars := originSum * 4
	if len(out) > rawChars {
		rawChars = len(out)
	}
	RecordTelemetry("kb_recall", rawChars, len(out), host, "kb-"+scope, query)
	return out
}

func KBExport(root, scope string, maxChars int, host string) string {
	if scope == "" {
		scope = "both"
	}
	base, _ := filepath.Abs(root)
	items, _ := loadScoped(base, scope)
	if len(items) == 0 {
		return fmt.Sprintf("No KB entries found for %s (scope=%s).", filepath.Base(base), scope)
	}
	sort.SliceStable(items, func(i, j int) bool {
		if items[i].scope != items[j].scope {
			return items[i].scope == "repo"
		}
		return kindRank[items[i].entry.Kind] < kindRank[items[j].entry.Kind]
	})
	var picked []scopedRef
	used := 0
	for _, it := range items {
		est := len(it.entry.Key) + len(it.entry.Summary) + 48
		if len(picked) > 0 && used+est > maxChars {
			break
		}
		picked = append(picked, it)
		used += est
	}
	body, originSum := formatScoped(base, picked)
	card := fmt.Sprintf("# brk-token-carry Knowledge Card — %s (scope=%s)\n> Paste once into ANY model (Claude, Gemini, Copilot, Kiro, ChatGPT, Ollama).\n\n%s\n", filepath.Base(base), scope, body)
	rawChars := originSum * 4
	if len(card) > rawChars {
		rawChars = len(card)
	}
	RecordTelemetry("kb_export", rawChars, len(card), host, "kb-export-"+scope, filepath.Base(base))
	return card
}
