# Security Policy

## Local-first model
- `brk-token-carry` runs locally over `stdio` JSON-RPC 2.0 pipes between your editor and the child process.
- All data stays in `<repo>/.brk-token-carry/kb.db` and `~/.brk-token-carry/` unless you explicitly configure and invoke a cloud fallback route in `local_worker`.
- Automatic `query_log` persistence scrubs common token/key formats (`sk-...`, `sk-ant-...`, `AIza...`, `ghp_...`, `github_pat_...`, `xox...`, `Bearer ...`, `api_key=...`) to `[REDACTED]` before writing to SQLite. Disable logging anytime with `BRK_TOKEN_CARRY_AUTO_PERSIST=0`.

## Reporting a vulnerability
Please do not open a public issue with exploit details or exposed credentials. Use GitHub's **Private vulnerability reporting** on this repository (Security tab -> Advisories -> Report a vulnerability), or include minimal reproduction steps without secrets.
