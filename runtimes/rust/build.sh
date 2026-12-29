#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
if command -v cargo >/dev/null 2>&1; then
  cargo build --release
  mkdir -p "$ROOT/bin"
  cp "$ROOT/target/release/token-shield" "$ROOT/bin/token-shield"
else
  mkdir -p "$ROOT/bin"
  rustc --edition=2021 -O "$ROOT/src/main.rs" -o "$ROOT/bin/token-shield"
fi
echo "Built $ROOT/bin/token-shield"
