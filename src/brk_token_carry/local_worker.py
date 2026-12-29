"""Model-agnostic cheap worker routing across ALL major AI providers:
1. Local Ollama (0 cloud tokens — Qwen, Llama, Gemma, Inkling, Mistral, DeepSeek, etc.)
2. Any OpenAI-compatible server (LM Studio, llama.cpp, vLLM, OpenRouter, Groq, OpenAI,
   DeepSeek, Azure AI Foundry — note: GitHub Models API was retired July 30, 2026)
3. Anthropic Messages API (`claude-haiku-5-5` via `ANTHROPIC_API_KEY`)
4. Gemini Interactions API (`gemini-helium` via `GEMINI_API_KEY`)
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from . import telemetry

VALID_BACKENDS = ("auto", "ollama", "openai_compat", "anthropic", "gemini")

DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
DEFAULT_OLLAMA_MODEL = os.environ.get("BRK_TOKEN_CARRY_OLLAMA_MODEL", "qwen2.5:7b")
DEFAULT_OPENAI_URL = os.environ.get("BRK_TOKEN_CARRY_OPENAI_URL", "")
DEFAULT_OPENAI_MODEL = os.environ.get("BRK_TOKEN_CARRY_OPENAI_MODEL", "")
DEFAULT_ANTHROPIC_MODEL = os.environ.get("BRK_TOKEN_CARRY_ANTHROPIC_MODEL", "claude-haiku-5-5")
DEFAULT_GEMINI_MODEL = os.environ.get("BRK_TOKEN_CARRY_GEMINI_MODEL", "gemini-helium")


def _call_ollama(prompt: str, model: str, timeout: int = 90) -> str:
    url = f"{os.environ.get('OLLAMA_HOST', DEFAULT_OLLAMA_URL).rstrip('/')}/api/generate"
    body = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data.get("response", "")).strip()


def _call_openai_compat(prompt: str, base_url: str, model: str, api_key: str = "", timeout: int = 90) -> str:
    if not base_url:
        raise RuntimeError("BRK_TOKEN_CARRY_OPENAI_URL is not set.")
    if not model:
        raise RuntimeError("BRK_TOKEN_CARRY_OPENAI_MODEL is not set.")
    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    choices = data.get("choices") or []
    return str(choices[0]["message"]["content"]).strip() if choices else ""


def _call_anthropic(prompt: str, model: str, timeout: int = 60) -> str:
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set.")
    url = "https://api.anthropic.com/v1/messages"
    body = json.dumps({
        "model": model,
        "max_tokens": 1024,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    texts = [blk.get("text", "") for blk in data.get("content", []) if blk.get("type") == "text"]
    return "\n".join(texts).strip()


def _call_gemini(prompt: str, model: str, timeout: int = 60) -> str:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set.")
    url = "https://generativelanguage.googleapis.com/v1/interactions"
    body = json.dumps({"model": model, "input": prompt}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    chunks: list[str] = []
    for step in reversed(data.get("steps", [])):
        if step.get("type") != "model_output":
            continue
        texts = [c.get("text", "") for c in step.get("content", []) if c.get("type") == "text"]
        if texts:
            chunks = texts
            break
    return "\n".join(chunks).strip()


def run_local_worker(
    task: str,
    text: str | None = None,
    file_path: str | None = None,
    backend: str = "auto",
    max_input_chars: int = 40000,
    host: str | None = None,
) -> dict:
    """Offload cheap grunt work off frontier cloud tokens across ANY model backend.

    backend: 'auto' (ollama -> openai_compat -> anthropic -> gemini),
             'ollama', 'openai_compat', 'anthropic', or 'gemini'.
    """
    payload = text or ""
    if file_path:
        payload = Path(file_path).expanduser().read_text(encoding="utf-8", errors="replace")
    raw_len = len(payload)
    trimmed = payload[:max_input_chars]
    prompt = (
        f"Task: {task}\n"
        "Be ultra-concise and factual. Return ONLY the requested answer (no preamble, no filler).\n\n"
        f"INPUT:\n{trimmed}"
    )

    used_route = ""
    result = ""
    errors: list[str] = []

    backends = ["ollama", "openai_compat", "anthropic", "gemini"] if backend == "auto" else [backend]
    for b in backends:
        try:
            if b == "ollama":
                model = os.environ.get("BRK_TOKEN_CARRY_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL)
                result = _call_ollama(prompt, model)
                used_route = f"ollama:{model}"
                break
            if b == "openai_compat":
                url = os.environ.get("BRK_TOKEN_CARRY_OPENAI_URL", DEFAULT_OPENAI_URL)
                model = os.environ.get("BRK_TOKEN_CARRY_OPENAI_MODEL", DEFAULT_OPENAI_MODEL)
                key = os.environ.get("BRK_TOKEN_CARRY_OPENAI_API_KEY", "")
                result = _call_openai_compat(prompt, url, model, api_key=key)
                used_route = f"openai_compat:{model}"
                break
            if b == "anthropic":
                model = os.environ.get("BRK_TOKEN_CARRY_ANTHROPIC_MODEL", DEFAULT_ANTHROPIC_MODEL)
                result = _call_anthropic(prompt, model)
                used_route = f"anthropic:{model}"
                break
            if b == "gemini":
                model = os.environ.get("BRK_TOKEN_CARRY_GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
                result = _call_gemini(prompt, model)
                used_route = f"gemini:{model}"
                break
            raise RuntimeError(f"Unsupported backend: {b}")
        except (urllib.error.URLError, TimeoutError, RuntimeError, OSError, json.JSONDecodeError) as e:
            errors.append(f"{b}: {e}")

    if not used_route:
        raise RuntimeError(f"All local_worker backends failed: {' | '.join(errors)}")

    telemetry.record(
        tool="local_worker",
        raw_chars=raw_len,
        sent_chars=len(result),
        host=host,
        route=used_route,
        note=task[:80],
    )
    return {"route": used_route, "result": result, "raw_chars": raw_len, "sent_chars": len(result)}
