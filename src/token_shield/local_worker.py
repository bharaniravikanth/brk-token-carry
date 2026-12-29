"""Tiered cheap worker routing: Ollama (0 cloud tokens) first, Gemini API optional fallback."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from . import telemetry

DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
DEFAULT_OLLAMA_MODEL = os.environ.get("TOKEN_SHIELD_OLLAMA_MODEL", "qwen2.5:7b")
DEFAULT_GEMINI_MODEL = os.environ.get("TOKEN_SHIELD_GEMINI_MODEL", "gemini-helium")


def _call_ollama(prompt: str, model: str, timeout: int = 90) -> str:
    url = f"{DEFAULT_OLLAMA_URL.rstrip('/')}/api/generate"
    body = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data.get("response", "")).strip()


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
    # Extract trailing model_output text from Interactions API response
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
    """Offload cheap grunt work (summarize, extract JSON, diff triage, commit msg) off frontier tokens.

    backend: 'auto' (Ollama -> Gemini fallback), 'ollama', or 'gemini'.
    """
    payload = text or ""
    if file_path:
        payload = Path(file_path).expanduser().read_text(encoding="utf-8", errors="replace")
    raw_len = len(payload)
    trimmed = payload[:max_input_chars]
    prompt = (
        f"Task: {task}\n"
        "Be concise, factual, and return ONLY the requested answer (no filler).\n\n"
        f"INPUT:\n{trimmed}"
    )

    used_route = ""
    result = ""
    errors: list[str] = []

    backends = ["ollama", "gemini"] if backend == "auto" else [backend]
    for b in backends:
        try:
            if b == "ollama":
                result = _call_ollama(prompt, DEFAULT_OLLAMA_MODEL)
                used_route = f"ollama:{DEFAULT_OLLAMA_MODEL}"
                break
            if b == "gemini":
                result = _call_gemini(prompt, DEFAULT_GEMINI_MODEL)
                used_route = f"gemini:{DEFAULT_GEMINI_MODEL}"
                break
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
