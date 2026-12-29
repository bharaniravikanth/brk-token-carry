"""Fast repository symbol map (classes, functions, line numbers only — no bodies)."""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path

from . import telemetry

DEFAULT_IGNORES = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "target",
    ".next",
    ".cache",
    "renders",
    "out",
    "coverage",
    ".token-shield",
}
CODE_EXTS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".java", ".kt", ".go", ".rs", ".c", ".cpp", ".h",
}

REGEX_PATTERNS: dict[str, re.Pattern[str]] = {
    "js": re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:class|function|interface|type)\s+([A-Za-z_]\w*)|^\s*(?:export\s+)?const\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>"),
    "java": re.compile(r"^\s*(@(?:RestController|Controller|Service|Repository|Component|Configuration|GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|RequestMapping|SpringBootApplication)(?:\([^)]*\))?)|^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:final\s+)?(?:abstract\s+)?(?:sealed\s+)?(?:class|interface|enum|record)\s+([A-Za-z_]\w*)|^\s*(?:public|private|protected)\s+(?:static\s+)?(?:final\s+)?[A-Za-z0-9_<>,\[\]?\s]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:throws\s+[^{]+)?\{?\s*$"),
    "kt": re.compile(r"^\s*(?:public|private|internal|protected|open|data|sealed|abstract|suspend)?\s*(?:class|interface|object|fun)\s+([A-Za-z_]\w*)"),
    "go": re.compile(r"^(?:func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(|type\s+([A-Za-z_]\w*)\s+(?:struct|interface))"),
    "rs": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait|impl)\s+([A-Za-z_]\w*)"),
    "c": re.compile(r"^(?:class|struct|enum)\s+([A-Za-z_]\w*)|^[A-Za-z_][\w\s\*]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*\{"),
}


def _extract_python(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            suffix = f" ({', '.join(methods[:8])}{'...' if len(methods) > 8 else ''})" if methods else ""
            out.append(f"L{node.lineno} class {node.name}{suffix}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(f"L{node.lineno} def {node.name}()")
    return out


def _extract_regex(text: str, ext: str) -> list[str]:
    if ext in {".ts", ".tsx", ".js", ".jsx", ".mjs"}:
        pat = REGEX_PATTERNS["js"]
    elif ext == ".java":
        pat = REGEX_PATTERNS["java"]
    elif ext == ".kt":
        pat = REGEX_PATTERNS["kt"]
    elif ext == ".go":
        pat = REGEX_PATTERNS["go"]
    elif ext == ".rs":
        pat = REGEX_PATTERNS["rs"]
    else:
        pat = REGEX_PATTERNS["c"]

    out: list[str] = []
    for i, line in enumerate(text.splitlines(), 1):
        m = pat.match(line)
        if not m:
            continue
        name = next((g for g in m.groups() if g), None)
        if name and name not in {"if", "for", "while", "switch", "catch", "return"}:
            out.append(f"L{i} {name}")
    return out


def build_repo_map(root: str | Path, max_files: int = 80, max_symbols_per_file: int = 20, host: str | None = None) -> str:
    """Return a compact file->symbols map, logging estimated tokens saved vs reading full files."""
    base = Path(root).expanduser().resolve()
    entries: list[str] = []
    raw_chars = 0
    count = 0

    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in DEFAULT_IGNORES and not d.startswith("."))
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            if p.suffix.lower() not in CODE_EXTS:
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            raw_chars += len(text)
            syms = _extract_python(text) if p.suffix.lower() == ".py" else _extract_regex(text, p.suffix.lower())
            rel = p.relative_to(base)
            line_cnt = text.count("\n") + 1
            if syms:
                shown = "; ".join(syms[:max_symbols_per_file])
                if len(syms) > max_symbols_per_file:
                    shown += f"; +{len(syms) - max_symbols_per_file} more"
                entries.append(f"{rel} ({line_cnt}L): {shown}")
            else:
                entries.append(f"{rel} ({line_cnt}L)")
            count += 1
            if count >= max_files:
                break
        if count >= max_files:
            entries.append(f"... [capped at {max_files} files]")
            break

    result = "\n".join(entries) if entries else f"No matching source files found under {base}"
    telemetry.record(tool="repo_map", raw_chars=raw_chars, sent_chars=len(result), host=host, route="local", note=str(base.name))
    return result
