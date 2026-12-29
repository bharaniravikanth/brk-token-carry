package core

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

func envOr(k, def string) string {
	if v := strings.TrimSpace(os.Getenv(k)); v != "" {
		return v
	}
	return def
}

func postJSON(url string, headers map[string]string, payload any, timeout time.Duration) ([]byte, error) {
	b, err := json.Marshal(payload)
	if err != nil {
		return nil, err
	}
	req, err := http.NewRequest("POST", url, bytes.NewReader(b))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	for k, v := range headers {
		req.Header.Set(k, v)
	}
	client := &http.Client{Timeout: timeout}
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		snip := string(body)
		if len(snip) > 200 {
			snip = snip[:200]
		}
		return nil, fmt.Errorf("HTTP %d: %s", resp.StatusCode, snip)
	}
	return body, nil
}

func callOllama(prompt, model string) (string, error) {
	url := strings.TrimRight(envOr("OLLAMA_HOST", "http://127.0.0.1:11434"), "/") + "/api/generate"
	raw, err := postJSON(url, nil, map[string]any{"model": model, "prompt": prompt, "stream": false}, 90*time.Second)
	if err != nil {
		return "", err
	}
	var res struct{ Response string `json:"response"` }
	_ = json.Unmarshal(raw, &res)
	return strings.TrimSpace(res.Response), nil
}

func callOpenAICompat(prompt, baseURL, model, key string) (string, error) {
	if baseURL == "" {
		return "", fmt.Errorf("BRK_TOKEN_CARRY_OPENAI_URL is not set")
	}
	if model == "" {
		return "", fmt.Errorf("BRK_TOKEN_CARRY_OPENAI_MODEL is not set")
	}
	hdrs := map[string]string{}
	if key != "" {
		hdrs["Authorization"] = "Bearer " + key
	}
	raw, err := postJSON(strings.TrimRight(baseURL, "/")+"/chat/completions", hdrs, map[string]any{
		"model": model, "messages": []map[string]string{{"role": "user", "content": prompt}}, "temperature": 0.1,
	}, 90*time.Second)
	if err != nil {
		return "", err
	}
	var res struct {
		Choices []struct {
			Message struct{ Content string `json:"content"` } `json:"message"`
		} `json:"choices"`
	}
	_ = json.Unmarshal(raw, &res)
	if len(res.Choices) == 0 {
		return "", nil
	}
	return strings.TrimSpace(res.Choices[0].Message.Content), nil
}

func callAnthropic(prompt, model string) (string, error) {
	key := envOr("ANTHROPIC_API_KEY", "")
	if key == "" {
		return "", fmt.Errorf("ANTHROPIC_API_KEY is not set")
	}
	raw, err := postJSON("https://api.anthropic.com/v1/messages", map[string]string{
		"x-api-key": key, "anthropic-version": "2023-06-01",
	}, map[string]any{
		"model": model, "max_tokens": 1024, "messages": []map[string]string{{"role": "user", "content": prompt}},
	}, 60*time.Second)
	if err != nil {
		return "", err
	}
	var res struct {
		Content []struct {
			Type string `json:"type"`
			Text string `json:"text"`
		} `json:"content"`
	}
	_ = json.Unmarshal(raw, &res)
	var out []string
	for _, c := range res.Content {
		if c.Type == "text" {
			out = append(out, c.Text)
		}
	}
	return strings.TrimSpace(strings.Join(out, "\n")), nil
}

func callGemini(prompt, model string) (string, error) {
	key := envOr("GEMINI_API_KEY", "")
	if key == "" {
		return "", fmt.Errorf("GEMINI_API_KEY is not set")
	}
	raw, err := postJSON("https://generativelanguage.googleapis.com/v1/interactions", map[string]string{
		"x-goog-api-key": key,
	}, map[string]any{"model": model, "input": prompt}, 60*time.Second)
	if err != nil {
		return "", err
	}
	var res struct {
		Steps []struct {
			Type    string `json:"type"`
			Content []struct {
				Type string `json:"type"`
				Text string `json:"text"`
			} `json:"content"`
		} `json:"steps"`
	}
	_ = json.Unmarshal(raw, &res)
	for i := len(res.Steps) - 1; i >= 0; i-- {
		if res.Steps[i].Type != "model_output" {
			continue
		}
		var out []string
		for _, c := range res.Steps[i].Content {
			if c.Type == "text" {
				out = append(out, c.Text)
			}
		}
		if len(out) > 0 {
			return strings.TrimSpace(strings.Join(out, "\n")), nil
		}
	}
	return "", nil
}

func RunLocalWorker(task, text, filePath, backend, host string) (string, string, error) {
	payload := text
	if filePath != "" {
		b, err := os.ReadFile(filePath)
		if err != nil {
			return "", "", err
		}
		payload = string(b)
	}
	rawLen := len(payload)
	trimmed := payload
	if len(trimmed) > 40000 {
		trimmed = trimmed[:40000]
	}
	prompt := fmt.Sprintf("Task: %s\nBe ultra-concise and factual. Return ONLY the requested answer.\n\nINPUT:\n%s", task, trimmed)
	if backend == "" {
		backend = "auto"
	}
	order := []string{backend}
	if backend == "auto" {
		order = []string{"ollama", "openai_compat", "anthropic", "gemini"}
	}
	var errs []string
	for _, b := range order {
		var (
			ans   string
			err   error
			route string
		)
		switch b {
		case "ollama":
			m := envOr("BRK_TOKEN_CARRY_OLLAMA_MODEL", "qwen2.5:7b")
			ans, err = callOllama(prompt, m)
			route = "ollama:" + m
		case "openai_compat":
			m := envOr("BRK_TOKEN_CARRY_OPENAI_MODEL", "")
			ans, err = callOpenAICompat(prompt, envOr("BRK_TOKEN_CARRY_OPENAI_URL", ""), m, envOr("BRK_TOKEN_CARRY_OPENAI_API_KEY", ""))
			route = "openai_compat:" + m
		case "anthropic":
			m := envOr("BRK_TOKEN_CARRY_ANTHROPIC_MODEL", "claude-haiku-5-5")
			ans, err = callAnthropic(prompt, m)
			route = "anthropic:" + m
		case "gemini":
			m := envOr("BRK_TOKEN_CARRY_GEMINI_MODEL", "gemini-helium")
			ans, err = callGemini(prompt, m)
			route = "gemini:" + m
		default:
			err = fmt.Errorf("unsupported backend: %s", b)
		}
		if err == nil {
			RecordTelemetry("local_worker", rawLen, len(ans), host, route, task)
			return route, ans, nil
		}
		errs = append(errs, b+": "+err.Error())
	}
	return "", "", fmt.Errorf("all local_worker backends failed: %s", strings.Join(errs, " | "))
}
