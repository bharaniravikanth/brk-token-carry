#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
if [ -d "/opt/homebrew/opt/openjdk@21/bin" ]; then
  export PATH="/opt/homebrew/opt/openjdk@21/bin:$PATH"
fi
mkdir -p "$ROOT/build/classes"
javac --release 21 -d "$ROOT/build/classes" "$ROOT"/src/brktokencarry/*.java
jar --create --file "$ROOT/build/brk-token-carry.jar" --main-class brktokencarry.BrkTokenCarry -C "$ROOT/build/classes" .
echo "Built $ROOT/build/brk-token-carry.jar"
