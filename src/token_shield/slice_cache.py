"""SHA-256 line-slice reader that skips re-sending unchanged file slices."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import telemetry

CACHE_FILE = telemetry.STATE_DIR / "slice_cache.json"


def _load_cache() -> dict[str, str]:
    if not CACHE_FILE.exists():
        return {}
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_cache(data: dict[str, str]) -> None:
    telemetry.STATE_DIR.mkdir(parents=True, exist_ok=True)
    # Keep bounded
    if len(data) > 500:
        keys = list(data.keys())[-300:]
        data = {k: data[k] for k in keys}
    CACHE_FILE.write_text(json.dumps(data, indent=1), encoding="utf-8")


def read_slice(
    path: str | Path,
    start_line: int = 1,
    end_line: int = 120,
    force: bool = False,
    host: str | None = None,
) -> str:
    """Read only [start_line..end_line] (1-indexed, inclusive) and cache its SHA-256 digest."""
    p = Path(path).expanduser().resolve()
    full_text = p.read_text(encoding="utf-8", errors="replace")
    all_lines = full_text.splitlines()
    s = max(1, start_line)
    e = min(len(all_lines), max(s, end_line))
    chunk_lines = [f"{idx}: {all_lines[idx - 1]}" for idx in range(s, e + 1)]
    chunk = "\n".join(chunk_lines)

    digest = hashlib.sha256(chunk.encode("utf-8")).hexdigest()[:16]
    cache_key = f"{p}:{s}-{e}"
    cache = _load_cache()
    if not force and cache.get(cache_key) == digest:
        msg = f"UNCHANGED (cached sha256={digest}) {p.name}:{s}-{e} ({e - s + 1}L) — pass force=true to resend."
        telemetry.record(tool="read_slice_hit", raw_chars=len(full_text), sent_chars=len(msg), host=host, route="cache", note=cache_key)
        return msg

    cache[cache_key] = digest
    _save_cache(cache)
    header = f"[{p.name}:{s}-{e} of {len(all_lines)}L sha256={digest}]"
    out = f"{header}\n{chunk}"
    telemetry.record(tool="read_slice", raw_chars=len(full_text), sent_chars=len(out), host=host, route="local", note=cache_key)
    return out
