#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
if command -v cargo >/dev/null 2>&1; then
  cargo build --release
  mkdir -p "$ROOT/bin"
  cp "$ROOT/target/release/brk-token-carry" "$ROOT/bin/brk-token-carry"
else
  mkdir -p "$ROOT/bin"
  rustc --edition=2021 -O "$ROOT/src/main.rs" -o "$ROOT/bin/brk-token-carry"
fi
echo "Built $ROOT/bin/brk-token-carry"
