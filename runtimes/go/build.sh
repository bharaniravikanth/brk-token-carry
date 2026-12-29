#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$ROOT/bin"
cd "$ROOT"
go build -o "$ROOT/bin/brk-token-carry" ./cmd/brk-token-carry
echo "Built $ROOT/bin/brk-token-carry"
