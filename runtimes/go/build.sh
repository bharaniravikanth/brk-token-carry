#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$ROOT/bin"
cd "$ROOT"
go build -o "$ROOT/bin/token-shield" ./cmd/token-shield
echo "Built $ROOT/bin/token-shield"
