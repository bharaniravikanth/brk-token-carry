# Contributing to brk-token-carry

Thanks for helping keep `brk-token-carry` fast, small, and dependency-free.

## Ground rules
- **Zero external dependencies:** Every runtime uses only its standard library (plus system `sqlite3` CLI for Java, Go, Rust, and Ruby, and OS `curl` for HTTPS inside Rust).
- **Shared disk contract:** If you change SQLite schema, `slice_cache.json`, or `telemetry.jsonl`, keep all six runtimes compatible (`python`, `java`, `go`, `rust`, `node`, `ruby`).
- **Never commit secrets or local state:** Keep `.env*` and `.brk-token-carry/` out of git.

## Running checks locally
```bash
# Python unit & MCP tests
python3 -m unittest discover -s tests -v

# Syntax checks for single-file runtimes
node --check runtimes/node/brk-token-carry.mjs
ruby -c runtimes/ruby/brk_token_carry.rb

# Build compiled runtimes
./runtimes/java/build.sh
./runtimes/go/build.sh
./runtimes/rust/build.sh
```

## Opening a pull request
1. Explain the problem you ran into and which runtime(s) or host(s) you touched.
2. Add or update a unit test in `tests/test_brk_token_carry.py` using `tempfile.TemporaryDirectory()` (never modify a user's live DB).
3. Keep docs plain and direct — avoid hype wording.
