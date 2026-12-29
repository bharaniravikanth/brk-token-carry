package brktokencarry;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Universal cheap-worker router: ollama -> openai_compat -> anthropic (Haiku 5.5) -> gemini (Helium). */
public final class LocalWorker {
    private static final HttpClient HTTP = HttpClient.newBuilder()
        .connectTimeout(Duration.ofSeconds(10))
        .build();

    private LocalWorker() {}

    private static String env(String name, String def) {
        String v = System.getenv(name);
        return (v != null && !v.isBlank()) ? v.trim() : def;
    }

    private static String postJson(String url, Map<String, String> headers, Map<String, Object> body, int timeoutSec)
        throws IOException, InterruptedException {
        HttpRequest.Builder b = HttpRequest.newBuilder()
            .uri(URI.create(url))
            .timeout(Duration.ofSeconds(timeoutSec))
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(Json.stringify(body), StandardCharsets.UTF_8));
        headers.forEach(b::header);
        HttpResponse<String> resp = HTTP.send(b.build(), HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
        if (resp.statusCode() < 200 || resp.statusCode() >= 300) {
            throw new RuntimeException("HTTP " + resp.statusCode() + ": " + resp.body().substring(0, Math.min(200, resp.body().length())));
        }
        return resp.body();
    }

    private static String callOllama(String prompt, String model) throws Exception {
        String base = env("OLLAMA_HOST", "http://127.0.0.1:11434").replaceAll("/+$", "");
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("model", model);
        body.put("prompt", prompt);
        body.put("stream", false);
        Map<String, Object> data = Json.asObject(Json.parse(postJson(base + "/api/generate", Map.of(), body, 90)));
        return Json.asString(data.get("response"), "").trim();
    }

    private static String callOpenAiCompat(String prompt, String baseUrl, String model, String apiKey) throws Exception {
        if (baseUrl.isBlank()) throw new RuntimeException("BRK_TOKEN_CARRY_OPENAI_URL is not set.");
        if (model.isBlank()) throw new RuntimeException("BRK_TOKEN_CARRY_OPENAI_MODEL is not set.");
        Map<String, String> headers = new LinkedHashMap<>();
        if (!apiKey.isBlank()) headers.put("Authorization", "Bearer " + apiKey);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("model", model);
        body.put("messages", List.of(Map.of("role", "user", "content", prompt)));
        body.put("temperature", 0.1);
        String url = baseUrl.replaceAll("/+$", "") + "/chat/completions";
        Map<String, Object> data = Json.asObject(Json.parse(postJson(url, headers, body, 90)));
        List<Object> choices = Json.asArray(data.get("choices"));
        if (choices.isEmpty()) return "";
        return Json.asString(Json.asObject(Json.asObject(choices.get(0)).get("message")).get("content"), "").trim();
    }

    private static String callAnthropic(String prompt, String model) throws Exception {
        String key = env("ANTHROPIC_API_KEY", "");
        if (key.isBlank()) throw new RuntimeException("ANTHROPIC_API_KEY is not set.");
        Map<String, String> headers = Map.of("x-api-key", key, "anthropic-version", "2023-06-01");
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("model", model);
        body.put("max_tokens", 1024);
        body.put("messages", List.of(Map.of("role", "user", "content", prompt)));
        Map<String, Object> data = Json.asObject(Json.parse(postJson("https://api.anthropic.com/v1/messages", headers, body, 60)));
        List<String> out = new ArrayList<>();
        for (Object item : Json.asArray(data.get("content"))) {
            Map<String, Object> blk = Json.asObject(item);
            if ("text".equals(blk.get("type"))) out.add(Json.asString(blk.get("text"), ""));
        }
        return String.join("\n", out).trim();
    }

    private static String callGemini(String prompt, String model) throws Exception {
        String key = env("GEMINI_API_KEY", "");
        if (key.isBlank()) throw new RuntimeException("GEMINI_API_KEY is not set.");
        Map<String, String> headers = Map.of("x-goog-api-key", key);
        Map<String, Object> body = Map.of("model", model, "input", prompt);
        Map<String, Object> data = Json.asObject(Json.parse(postJson("https://generativelanguage.googleapis.com/v1/interactions", headers, body, 60)));
        List<Object> steps = Json.asArray(data.get("steps"));
        for (int i = steps.size() - 1; i >= 0; i--) {
            Map<String, Object> st = Json.asObject(steps.get(i));
            if (!"model_output".equals(st.get("type"))) continue;
            List<String> texts = new ArrayList<>();
            for (Object c : Json.asArray(st.get("content"))) {
                Map<String, Object> cm = Json.asObject(c);
                if ("text".equals(cm.get("type"))) texts.add(Json.asString(cm.get("text"), ""));
            }
            if (!texts.isEmpty()) return String.join("\n", texts).trim();
        }
        return "";
    }

    public static Map<String, Object> run(String task, String text, String filePath, String backend, String host) {
        String payload = text == null ? "" : text;
        if (filePath != null && !filePath.isBlank()) {
            try { payload = Files.readString(Paths.get(filePath), StandardCharsets.UTF_8); }
            catch (IOException e) { throw new RuntimeException("Cannot read file: " + filePath, e); }
        }
        int rawLen = payload.length();
        String trimmed = rawLen > 40000 ? payload.substring(0, 40000) : payload;
        String prompt = "Task: " + task + "\nBe ultra-concise and factual. Return ONLY the requested answer.\n\nINPUT:\n" + trimmed;

        String norm = (backend == null || backend.isBlank()) ? "auto" : backend;
        List<String> order = "auto".equals(norm)
            ? List.of("ollama", "openai_compat", "anthropic", "gemini")
            : List.of(norm);
        List<String> errs = new ArrayList<>();
        String route = "";
        String result = "";

        for (String b : order) {
            try {
                switch (b) {
                    case "ollama" -> {
                        String m = env("BRK_TOKEN_CARRY_OLLAMA_MODEL", "qwen2.5:7b");
                        result = callOllama(prompt, m);
                        route = "ollama:" + m;
                    }
                    case "openai_compat" -> {
                        String u = env("BRK_TOKEN_CARRY_OPENAI_URL", "");
                        String m = env("BRK_TOKEN_CARRY_OPENAI_MODEL", "");
                        String k = env("BRK_TOKEN_CARRY_OPENAI_API_KEY", "");
                        result = callOpenAiCompat(prompt, u, m, k);
                        route = "openai_compat:" + m;
                    }
                    case "anthropic" -> {
                        String m = env("BRK_TOKEN_CARRY_ANTHROPIC_MODEL", "claude-haiku-5-5");
                        result = callAnthropic(prompt, m);
                        route = "anthropic:" + m;
                    }
                    case "gemini" -> {
                        String m = env("BRK_TOKEN_CARRY_GEMINI_MODEL", "gemini-helium");
                        result = callGemini(prompt, m);
                        route = "gemini:" + m;
                    }
                    default -> throw new RuntimeException("Unsupported backend: " + b);
                }
                break;
            } catch (Exception e) {
                errs.add(b + ": " + e.getMessage());
            }
        }
        if (route.isEmpty()) throw new RuntimeException("All local_worker backends failed: " + String.join(" | ", errs));
        Core.recordTelemetry("local_worker", rawLen, result.length(), host, route, task);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("route", route);
        out.put("result", result);
        out.put("raw_chars", rawLen);
        out.put("sent_chars", result.length());
        return out;
    }
}
