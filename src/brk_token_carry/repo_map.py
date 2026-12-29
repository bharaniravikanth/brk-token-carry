"""Fast repository symbol map across 24+ extensions (classes, functions, routes, tables, resources — no bodies)."""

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
    "vendor",
    "Pods",
    ".dart_tool",
    ".terraform",
    ".brk-token-carry",
}
CODE_EXTS = {
    ".py", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs",
    ".java", ".kt", ".scala", ".go", ".rs", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp",
    ".cs", ".rb", ".php", ".swift", ".dart", ".ex", ".exs", ".lua",
    ".sh", ".bash", ".zsh", ".sql", ".tf", ".vue", ".svelte",
}

REGEX_PATTERNS: dict[str, re.Pattern[str]] = {
    "js": re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:class|function|interface|type)\s+([A-Za-z_]\w*)|^\s*(?:export\s+)?const\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>"),
    "java": re.compile(r"^\s*(@(?:RestController|Controller|Service|Repository|Component|Configuration|GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|RequestMapping|SpringBootApplication)(?:\([^)]*\))?)|^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:final\s+)?(?:abstract\s+)?(?:sealed\s+)?(?:class|interface|enum|record)\s+([A-Za-z_]\w*)|^\s*(?:public|private|protected)\s+(?:static\s+)?(?:final\s+)?[A-Za-z0-9_<>,\[\]?\s]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:throws\s+[^{]+)?\{?\s*$"),
    "kt": re.compile(r"^\s*(?:public|private|internal|protected|open|data|sealed|abstract|suspend)?\s*(?:class|interface|object|fun)\s+([A-Za-z_]\w*)"),
    "scala": re.compile(r"^\s*(?:case\s+|sealed\s+|abstract\s+|final\s+)*(?:class|object|trait|def)\s+([A-Za-z_]\w*)"),
    "go": re.compile(r"^(?:func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(|type\s+([A-Za-z_]\w*)\s+(?:struct|interface))"),
    "rs": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait|impl)\s+([A-Za-z_]\w*)"),
    "cs": re.compile(r"^\s*(?:public|private|protected|internal)?\s*(?:static\s+|async\s+|sealed\s+|abstract\s+|partial\s+)*(?:class|interface|struct|enum|record|namespace)\s+([A-Za-z_][\w.]*)"),
    "rb": re.compile(r"^\s*(?:class|module|def)\s+([A-Za-z_][\w.:!?=]*)"),
    "php": re.compile(r"^\s*(?:abstract\s+|final\s+)?(?:class|interface|trait|enum)\s+([A-Za-z_]\w*)|^\s*(?:public|private|protected)?\s*(?:static\s+)?function\s+([A-Za-z_]\w*)"),
    "swift": re.compile(r"^\s*(?:public|private|internal|fileprivate|open)?\s*(?:final\s+)?(?:class|struct|enum|protocol|actor|func)\s+([A-Za-z_]\w*)"),
    "dart": re.compile(r"^\s*(?:abstract\s+|sealed\s+|base\s+|mixin\s+)?(?:class|enum|extension)\s+([A-Za-z_]\w*)"),
    "ex": re.compile(r"^\s*(?:defmodule|defprotocol|defp?)\s+([A-Za-z_][\w.]*)"),
    "lua": re.compile(r"^\s*(?:local\s+)?function\s+([A-Za-z_][\w.:]*)"),
    "sh": re.compile(r"^\s*(?:function\s+)?([A-Za-z_]\w*)\s*\(\s*\)\s*\{"),
    "sql": re.compile(r"^\s*create\s+(?:or\s+replace\s+)?(?:temp(?:orary)?\s+)?(?:table|view|function|procedure|index|trigger)\s+(?:if\s+not\s+exists\s+)?([A-Za-z_][\w.\"]*)", re.IGNORECASE),
    "tf": re.compile(r'^\s*(?:resource|data|module|variable|output)\s+"([^"]+)"(?:\s+"([^"]+)")?'),
    "c": re.compile(r"^(?:class|struct|enum)\s+([A-Za-z_]\w*)|^[A-Za-z_][\w\s\*]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*\{"),
}

EXT_TO_FAMILY = {
    ".ts": "js", ".tsx": "js", ".mts": "js", ".cts": "js",
    ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js",
    ".vue": "js", ".svelte": "js",
    ".java": "java", ".kt": "kt", ".scala": "scala",
    ".go": "go", ".rs": "rs", ".cs": "cs",
    ".rb": "rb", ".php": "php", ".swift": "swift", ".dart": "dart",
    ".ex": "ex", ".exs": "ex", ".lua": "lua",
    ".sh": "sh", ".bash": "sh", ".zsh": "sh",
    ".sql": "sql", ".tf": "tf",
    ".c": "c", ".cc": "c", ".cpp": "c", ".cxx": "c", ".h": "c", ".hpp": "c",
}
SKIP_NAMES = {"if", "for", "while", "switch", "catch", "return", "new", "try", "else", "end"}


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
    fam = EXT_TO_FAMILY.get(ext, "c")
    pat = REGEX_PATTERNS[fam]
    out: list[str] = []
    for i, line in enumerate(text.splitlines(), 1):
        m = pat.match(line)
        if not m:
            continue
        if fam == "tf":
            parts = [g for g in m.groups() if g]
            name = ".".join(parts) if parts else None
        else:
            name = next((g for g in m.groups() if g), None)
        if name and name not in SKIP_NAMES:
            out.append(f"L{i} {name}")
    return out


def scan_repo_symbols(
    root: str | Path,
    max_files: int = 60,
    max_symbols_per_file: int = 12,
) -> list[dict]:
    """Return structured file->symbols data without emitting telemetry (for semantic graph persistence)."""
    base = Path(root).expanduser().resolve()
    out: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in DEFAULT_IGNORES and not d.startswith("."))
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            ext = p.suffix.lower()
            if ext not in CODE_EXTS:
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            syms = _extract_python(text) if ext == ".py" else _extract_regex(text, ext)
            out.append({
                "path": str(p.relative_to(base)),
                "lines": text.count("\n") + 1,
                "est_tokens": telemetry.estimate_tokens(text),
                "symbols": syms[:max_symbols_per_file],
                "total_symbols": len(syms),
            })
            if len(out) >= max_files:
                return out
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
            ext = p.suffix.lower()
            if ext not in CODE_EXTS:
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            raw_chars += len(text)
            syms = _extract_python(text) if ext == ".py" else _extract_regex(text, ext)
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
