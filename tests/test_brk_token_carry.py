"""Unit & integration tests for brk-token-carry."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SRC = str(Path(__file__).resolve().parent.parent / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)


class TestBrkTokenCarry(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        os.environ["BRK_TOKEN_CARRY_HOME"] = str(self.tmp_path / "state")
        from brk_token_carry import slice_cache, telemetry
        telemetry.STATE_DIR = self.tmp_path / "state"
        telemetry.TELEMETRY_FILE = telemetry.STATE_DIR / "telemetry.jsonl"
        slice_cache.CACHE_FILE = telemetry.STATE_DIR / "slice_cache.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_compactor_strips_noise_and_keeps_errors(self) -> None:
        from brk_token_carry.compactor import compact_text
        noisy = "\n".join(
            ["\x1b[32mINFO: compiling...\x1b[0m"] * 80
            + ["frame= 120 fps=24 elapsed=00:05"] * 50
            + ["ERROR: NullPointerException in PaymentService.java:42"]
            + ["Build finished."]
        )
        out = compact_text(noisy, max_errors=10, tail_lines=5, max_chars=800)
        self.assertIn("NullPointerException", out)
        self.assertLess(len(out), len(noisy) // 4)

    def test_run_compact_archives_raw_log_and_records_telemetry(self) -> None:
        from brk_token_carry import compactor, telemetry
        cmd = f'{sys.executable} -c "print(\'ok line\\n\' * 300); print(\'ERROR: boom\')"'
        res = compactor.run_compact(cmd, host="kiro")
        self.assertEqual(res["exit_code"], 0)
        self.assertTrue(Path(res["log_path"]).exists())
        self.assertIn("ERROR: boom", res["output"])
        stats = telemetry.summarize()
        self.assertEqual(stats["calls"], 1)
        self.assertGreater(stats["saved_est_tokens"], 500)

    def test_repo_map_python_and_java(self) -> None:
        from brk_token_carry.repo_map import build_repo_map
        (self.tmp_path / "app.py").write_text("class Greeter:\n    def hello(self):\n        return 'hi'\n", encoding="utf-8")
        (self.tmp_path / "Main.java").write_text("@RestController\npublic class Main {\n    public static void main(String[] a) {\n    }\n}\n", encoding="utf-8")
        m = build_repo_map(self.tmp_path)
        self.assertIn("class Greeter (hello)", m)
        self.assertIn("@RestController", m)
        self.assertIn("Main", m)
        self.assertNotIn("return 'hi'", m)

    def test_runtime_switching_java_go_rust(self) -> None:
        from brk_token_carry.adapters import init_workspace, install_global
        for rt, marker in [
            ("java", "brk-token-carry.jar"),
            ("go", "runtimes/go/bin/brk-token-carry"),
            ("rust", "runtimes/rust/bin/brk-token-carry"),
            ("node", "brk-token-carry.mjs"),
            ("ruby", "brk_token_carry.rb"),
        ]:
            out = self.tmp_path / f"proj_{rt}"
            res = init_workspace(out, hosts=["claude", "kiro", "copilot"], runtime=rt)
            self.assertEqual(res["runtime"], rt)
            claude_mcp = json.loads((out / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["brk-token-carry"]
            serialized = json.dumps(claude_mcp)
            self.assertIn(marker, serialized)
            g = install_global(hosts=["kiro"], runtime=rt, home_dir=self.tmp_path / f"home_{rt}", platform_name="darwin")
            self.assertEqual(g["runtime"], rt)
            kiro_mcp = json.loads((self.tmp_path / f"home_{rt}" / ".kiro" / "settings" / "mcp.json").read_text(encoding="utf-8"))
            self.assertIn(marker, json.dumps(kiro_mcp))

    def test_repo_map_polyglot_extensions(self) -> None:
        from brk_token_carry.repo_map import build_repo_map
        (self.tmp_path / "App.cs").write_text("public class OrderService {}\n", encoding="utf-8")
        (self.tmp_path / "schema.sql").write_text("CREATE TABLE invoices (id INT);\n", encoding="utf-8")
        (self.tmp_path / "infra.tf").write_text('resource "aws_s3_bucket" "logs" {}\n', encoding="utf-8")
        (self.tmp_path / "View.swift").write_text("public struct ContentView {}\n", encoding="utf-8")
        (self.tmp_path / "Api.php").write_text("class UserController {}\n", encoding="utf-8")
        (self.tmp_path / "worker.rb").write_text("module Jobs\n  def run_now; end\nend\n", encoding="utf-8")
        m = build_repo_map(self.tmp_path)
        for expected in ["OrderService", "invoices", "aws_s3_bucket.logs", "ContentView", "UserController", "Jobs"]:
            self.assertIn(expected, m)

    def test_slice_cache_hit(self) -> None:
        from brk_token_carry.slice_cache import read_slice
        f = self.tmp_path / "demo.txt"
        f.write_text("\n".join(f"line {i}" for i in range(1, 201)), encoding="utf-8")
        first = read_slice(f, 10, 20)
        second = read_slice(f, 10, 20)
        self.assertIn("10: line 10", first)
        self.assertIn("UNCHANGED (cached", second)
        forced = read_slice(f, 10, 20, force=True)
        self.assertIn("10: line 10", forced)

    def test_init_all_four_hosts(self) -> None:
        from brk_token_carry.adapters import init_workspace
        out = self.tmp_path / "proj"
        res = init_workspace(out, hosts=["all"])
        self.assertEqual(set(res["hosts"]), {"claude", "gemini", "copilot", "kiro"})
        for expected in [
            "CLAUDE.md",
            ".claudeignore",
            ".mcp.json",
            "GEMINI.md",
            ".geminiignore",
            ".agents/skills/brk-token-carry/SKILL.md",
            ".github/copilot-instructions.md",
            ".copilotignore",
            ".vscode/mcp.json",
            ".kiro/steering/core.md",
            ".kiro/steering/java.md",
            ".kiro/steering/handoff.md",
            ".kiroignore",
            ".kiro/settings/mcp.json",
            ".kiro/hooks/brk-token-carry.json",
        ]:
            self.assertTrue((out / expected).exists(), f"Missing {expected}")

    def test_install_global_non_destructive_and_idempotent(self) -> None:
        from brk_token_carry.adapters import install_global
        fake_home = self.tmp_path / "home"
        (fake_home / ".claude").mkdir(parents=True)
        (fake_home / ".claude.json").write_text(json.dumps({"mcpServers": {"existing-tool": {"command": "echo"}}}), encoding="utf-8")
        (fake_home / ".claude" / "CLAUDE.md").write_text("# My Personal Rule\nKeep responses brief.\n", encoding="utf-8")
        (fake_home / ".gemini" / "config").mkdir(parents=True)
        (fake_home / ".gemini" / "config" / "mcp_config.json").write_text(json.dumps({"mcpServers": {"cavalry": {"command": "cav"}}}), encoding="utf-8")

        dry = install_global(hosts=["all"], home_dir=fake_home, platform_name="darwin", dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertFalse((fake_home / ".kiro" / "settings" / "mcp.json").exists())

        res = install_global(hosts=["all"], home_dir=fake_home, platform_name="darwin")
        self.assertEqual(set(res["hosts"]), {"claude", "gemini", "copilot", "kiro"})
        self.assertTrue((fake_home / ".claude.json.brk-token-carry.bak").exists())
        self.assertTrue((fake_home / ".gemini" / "config" / "mcp_config.json.brk-token-carry.bak").exists())

        claude_cfg = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
        self.assertIn("existing-tool", claude_cfg["mcpServers"])
        self.assertIn("brk-token-carry", claude_cfg["mcpServers"])

        claude_md = (fake_home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("My Personal Rule", claude_md)
        self.assertIn("<!-- brk-token-carry:start -->", claude_md)

        ag_cfg = json.loads((fake_home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("cavalry", ag_cfg["mcpServers"])
        self.assertIn("brk-token-carry", ag_cfg["mcpServers"])
        self.assertTrue((fake_home / ".gemini" / "config" / "skills" / "brk-token-carry" / "SKILL.md").exists())
        self.assertTrue((fake_home / "Library" / "Application Support" / "Code" / "User" / "mcp.json").exists())
        self.assertTrue((fake_home / ".kiro" / "settings" / "mcp.json").exists())
        self.assertTrue((fake_home / ".kiro" / "steering" / "brk-token-carry.md").exists())

        # Re-running updates idempotently (no duplicate marker blocks)
        install_global(hosts=["claude"], home_dir=fake_home, platform_name="darwin")
        claude_md_2 = (fake_home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertEqual(claude_md_2.count("<!-- brk-token-carry:start -->"), 1)

    def test_mcp_stdio_handshake_and_tools(self) -> None:
        env = dict(os.environ, PYTHONPATH=SRC, BRK_TOKEN_CARRY_HOME=str(self.tmp_path / "mcp_state"), BRK_TOKEN_CARRY_HOST="gemini")
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "repo_map", "arguments": {"root": str(self.tmp_path)}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_stats", "arguments": {}}},
        ]
        stdin_data = "\n".join(json.dumps(r) for r in reqs) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "brk_token_carry.mcp_server"],
            input=stdin_data,
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
            check=True,
        )
        resps = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(resps), 4)
        self.assertEqual(resps[0]["result"]["serverInfo"]["name"], "brk-token-carry")
        tool_names = [t["name"] for t in resps[1]["result"]["tools"]]
        self.assertEqual(
            tool_names,
            [
                "kb_brief",
                "kb_confirm",
                "kb_save",
                "kb_recall",
                "kb_export",
                "kb_delete",
                "run_compact",
                "repo_map",
                "read_slice",
                "local_worker",
                "session_metrics",
                "get_stats",
            ],
        )
        self.assertIn("Total Calls : 1", resps[3]["result"]["content"][0]["text"])

    def test_kb_repo_and_global_scope_staleness_and_export(self) -> None:
        from brk_token_carry import knowledge_store, telemetry
        src = self.tmp_path / "auth.py"
        src.write_text("def verify(tok): return True\n", encoding="utf-8")

        knowledge_store.kb_save(
            key="auth-flow",
            topic="auth",
            kind="arch",
            summary="verify() validates bearer tokens using HS256 secret.",
            source_files=[str(src)],
            tokens_burnt=12000,
            root=self.tmp_path,
            scope="repo",
            host="claude",
        )
        knowledge_store.kb_save(
            key="global-style",
            topic="standards",
            kind="fact",
            summary="Use structured logs across every microservice.",
            tokens_burnt=5000,
            root=self.tmp_path,
            scope="global",
            host="kiro",
        )

        # Simulated Session 2 in another repo -> still carries forward GLOBAL knowledge after confirmation!
        other_repo = self.tmp_path / "other_project"
        other_repo.mkdir()
        other_pending = knowledge_store.kb_brief(root=other_repo, scope="both", host="copilot", session_id="s2-other")
        self.assertIn("CONFIRM_REQUIRED", other_pending)
        other_brief = knowledge_store.kb_confirm(True, scope="both", root=other_repo, session_id="s2-other", host="copilot")["brief"]
        self.assertIn("[GLOBAL]", other_brief)
        self.assertIn("global-style", other_brief)
        self.assertNotIn("auth-flow", other_brief)

        # Original repo brief requires confirm on new session, then merges BOTH repo + global
        pending = knowledge_store.kb_brief(root=self.tmp_path, scope="both", host="kiro", session_id="s3-orig")
        self.assertIn("CONFIRM_REQUIRED", pending)
        brief = knowledge_store.kb_confirm(True, scope="both", root=self.tmp_path, session_id="s3-orig", host="kiro")["brief"]
        self.assertIn("[REPO]", brief)
        self.assertIn("[GLOBAL]", brief)
        self.assertIn("fresh=2 stale=0", brief)

        # Modify source file -> STALE flagged only on repo auth-flow
        src.write_text("def verify(tok): return tok.startswith('v2_')\n", encoding="utf-8")
        recalled = knowledge_store.kb_recall(query="auth", root=self.tmp_path, scope="both", host="gemini")
        self.assertIn("[STALE: auth.py]", recalled)

        # Export Markdown Knowledge Card for non-MCP / web chat models
        card = knowledge_store.kb_export(root=self.tmp_path, scope="both", host="cli")
        self.assertIn("# brk-token-carry Knowledge Card", card)
        self.assertIn("global-style", card)
        self.assertIn("auth-flow", card)

        stats = telemetry.summarize()
        self.assertIn("kb_brief", stats["by_tool"])
        self.assertIn("kb_recall", stats["by_tool"])
        self.assertIn("kb_export", stats["by_tool"])
        self.assertGreater(stats["saved_est_tokens"], 25000)

        self.assertTrue(knowledge_store.kb_delete("auth-flow", root=self.tmp_path, scope="repo"))
        self.assertTrue(knowledge_store.kb_delete("global-style", root=self.tmp_path, scope="global"))
        self.assertFalse(knowledge_store.kb_delete("global-style", root=self.tmp_path, scope="both"))

    def test_sqlite_json_migration_and_clean_on_no(self) -> None:
        from brk_token_carry import knowledge_store
        legacy_dir = self.tmp_path / ".brk-token-carry"
        legacy_dir.mkdir(parents=True)
        (legacy_dir / "kb.json").write_text(json.dumps({
            "schema_version": 2,
            "total_origin_tokens_invested": 5000,
            "total_carry_forward_tokens_saved": 12000,
            "entries": [{
                "id": "kb_001", "key": "legacy-note", "scope": "repo", "topic": "arch",
                "kind": "arch", "summary": "Migrated from JSON into SQLite FTS5.",
                "source_files": [], "file_hashes": {}, "hits": 2, "tokens_burnt_origin": 5000,
            }],
        }), encoding="utf-8")

        # Save a global entry too — wiping repo only must NOT delete global!
        knowledge_store.kb_save("keep-global", "Global rule survives repo clean.", scope="global", root=self.tmp_path, host="python")

        st = knowledge_store.kb_status(self.tmp_path, scope="both", session_id="fresh-sess")
        self.assertTrue(st["needs_confirm"])
        self.assertEqual(st["repo_entries"], 1)
        self.assertEqual(st["global_entries"], 1)

        # User answers "No" on default scope="repo" -> cleans repo SQLite DB only
        wiped = knowledge_store.kb_confirm(False, scope="repo", root=self.tmp_path, session_id="fresh-sess", host="python")
        self.assertEqual(wiped["action"], "cleaned")
        self.assertEqual(wiped["deleted"], 1)
        self.assertEqual(len(knowledge_store.load_kb(self.tmp_path, scope="repo")["entries"]), 0)
        self.assertEqual(len(knowledge_store.load_kb(self.tmp_path, scope="global")["entries"]), 1)

        # Re-opening repo DB must NOT resurrect migrated legacy kb.json
        self.assertEqual(len(knowledge_store.load_kb(self.tmp_path, scope="repo")["entries"]), 0)


    def test_local_worker_openai_compat_routing(self) -> None:
        from brk_token_carry import local_worker, telemetry
        with (
            mock.patch.dict(os.environ, {"BRK_TOKEN_CARRY_OPENAI_URL": "http://127.0.0.1:1234/v1", "BRK_TOKEN_CARRY_OPENAI_MODEL": "demo-local"}),
            mock.patch("brk_token_carry.local_worker._call_openai_compat", return_value="concise summary") as m_call,
        ):
            res = local_worker.run_local_worker("summarize", text="x" * 4000, backend="openai_compat", host="copilot")
        m_call.assert_called_once()
        self.assertEqual(res["route"], "openai_compat:demo-local")
        self.assertEqual(res["result"], "concise summary")
        stats = telemetry.summarize()
        self.assertGreater(stats["saved_est_tokens"], 900)

    def test_local_worker_anthropic_and_auto_fallback_order(self) -> None:
        from brk_token_carry import local_worker
        with (
            mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test", "BRK_TOKEN_CARRY_ANTHROPIC_MODEL": "claude-haiku-5-5"}),
            mock.patch("brk_token_carry.local_worker._call_ollama", side_effect=RuntimeError("offline")),
            mock.patch("brk_token_carry.local_worker._call_openai_compat", side_effect=RuntimeError("unset")),
            mock.patch("brk_token_carry.local_worker._call_anthropic", return_value="haiku answer") as m_anth,
            mock.patch("brk_token_carry.local_worker._call_gemini", return_value="gemini answer") as m_gem,
        ):
            res = local_worker.run_local_worker("triage", text="y" * 2000, backend="auto", host="claude")
        m_anth.assert_called_once()
        m_gem.assert_not_called()
        self.assertEqual(res["route"], "anthropic:claude-haiku-5-5")
        self.assertEqual(res["result"], "haiku answer")


    def test_auto_persist_query_log_redaction_toggle_and_clean(self) -> None:
        from brk_token_carry import knowledge_store
        fake_openai = "sk-" + "a1b2c3d4" * 4
        fake_google = "AIza" + "SyAbCdEfGhIjKlMnOpQrStUv"
        fake_gh = "ghp_" + "1234567890abcdefghij1234"
        fake_gh_pat = "github_pat_" + "AbCdEf1234567890_xyz"
        fake_bearer = "Bearer " + "tok_secret_value_1234567890"

        query = f"key={fake_openai} g={fake_google} gh={fake_gh} pat={fake_gh_pat}"
        result = f"Authorization: {fake_bearer}\nok=true"
        logged = knowledge_store.log_exchange("repo_map", query, result, root=self.tmp_path, scope="repo", host="gemini")
        self.assertIsNotNone(logged)

        rows = knowledge_store.get_query_log(root=self.tmp_path, scope="repo", limit=10)
        self.assertEqual(len(rows), 1)
        for secret in (fake_openai, fake_google, fake_gh, fake_gh_pat, "tok_secret_value_1234567890"):
            self.assertNotIn(secret, rows[0]["query_text"])
            self.assertNotIn(secret, rows[0]["result_text"])
        self.assertIn("[REDACTED]", rows[0]["query_text"])
        self.assertIn("[REDACTED]", rows[0]["result_text"])

        # BRK_TOKEN_CARRY_AUTO_PERSIST=0 disables silent logging cleanly
        with mock.patch.dict(os.environ, {"BRK_TOKEN_CARRY_AUTO_PERSIST": "0"}):
            self.assertIsNone(knowledge_store.log_exchange("repo_map", "q2", "r2", root=self.tmp_path, scope="repo"))
        self.assertEqual(len(knowledge_store.get_query_log(root=self.tmp_path, scope="repo")), 1)

        # Global note survives repo clean; repo query_log is wiped cleanly
        knowledge_store.kb_save("survive", "Global note stays.", root=self.tmp_path, scope="global", host="gemini")
        knowledge_store.kb_save("drop-me", "Repo note goes.", root=self.tmp_path, scope="repo", host="gemini")
        wiped = knowledge_store.kb_confirm(False, scope="repo", root=self.tmp_path, session_id="wipe-test", host="gemini")
        self.assertEqual(wiped["action"], "cleaned")
        self.assertEqual(len(knowledge_store.get_query_log(root=self.tmp_path, scope="repo")), 0)
        self.assertEqual(len(knowledge_store.load_kb(self.tmp_path, scope="repo")["entries"]), 0)
        self.assertEqual(len(knowledge_store.load_kb(self.tmp_path, scope="global")["entries"]), 1)

    def test_mcp_tools_call_auto_persists_query_log(self) -> None:
        env = dict(
            os.environ,
            PYTHONPATH=SRC,
            BRK_TOKEN_CARRY_HOME=str(self.tmp_path / "mcp_log_state"),
            BRK_TOKEN_CARRY_HOST="gemini",
        )
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "repo_map", "arguments": {"root": str(self.tmp_path)}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "kb_save", "arguments": {"key": "auto-note", "summary": "Saved without prompt.", "root": str(self.tmp_path), "scope": "repo"}}},
        ]
        proc = subprocess.run(
            [sys.executable, "-m", "brk_token_carry.mcp_server"],
            input="\n".join(json.dumps(r) for r in reqs) + "\n",
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
            check=True,
        )
        resps = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(resps), 3)
        from brk_token_carry import knowledge_store
        rows = knowledge_store.get_query_log(root=self.tmp_path, scope="repo", limit=10)
        self.assertEqual({r["tool"] for r in rows}, {"repo_map", "kb_save"})

    def test_antigravity_host_budget_and_override(self) -> None:
        from brk_token_carry import dashboard, telemetry
        base_clear = {
            "ANTIGRAVITY_AGENT": "", "ANTIGRAVITY_GEMINI_DIR": "", "ANTIGRAVITY_VSCODE_HOST": "",
            "GEMINI_CLI": "", "GEMINI_CLI_VERSION": "", "GEMINI_CLI_HOME": "",
            "CLAUDECODE": "", "CLAUDE_CODE_ENTRYPOINT": "", "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "", "ANTHROPIC_MODEL": "",
            "KIRO_SESSION": "", "KIRO_TERM": "", "TERM_PROGRAM": "", "VSCODE_PID": "",
            "BRK_TOKEN_CARRY_HOST": "", "BRK_TOKEN_CARRY_BUDGET": "",
        }
        cases = [
            ({"ANTIGRAVITY_AGENT": "1"}, 1_048_576, "antigravity"),
            # Antigravity also sets VSCODE_PID / TERM_PROGRAM=vscode; Antigravity must win.
            ({"ANTIGRAVITY_VSCODE_HOST": "1", "VSCODE_PID": "99", "TERM_PROGRAM": "vscode"}, 1_048_576, "antigravity"),
            ({"GEMINI_CLI": "1"}, 1_048_576, "gemini"),
            ({"CLAUDECODE": "1"}, 200_000, "claude"),
            ({"CLAUDE_CODE_MAX_CONTEXT_TOKENS": "1048576"}, 1_048_576, "claude-env"),
            ({"CLAUDECODE": "1", "ANTHROPIC_MODEL": "opus[1m]"}, 1_048_576, "claude-1m"),
            ({"KIRO_SESSION": "abc"}, 200_000, "kiro"),
            ({"TERM_PROGRAM": "vscode"}, 128_000, "copilot"),
            ({"ANTIGRAVITY_AGENT": "1", "BRK_TOKEN_CARRY_BUDGET": "50000"}, 50_000, "env"),
        ]
        for extra, exp_budget, exp_src in cases:
            with mock.patch.dict(os.environ, {**base_clear, **extra}, clear=False):
                snap = dashboard.build_snapshot(root=self.tmp_path)
                self.assertEqual((snap["budget"], snap["budget_source"]), (exp_budget, exp_src), f"Failed for {extra}")

        # Explicit override wins over everything
        with mock.patch.dict(os.environ, {**base_clear, "ANTIGRAVITY_AGENT": "1"}, clear=False):
            snap_ov = dashboard.build_snapshot(root=self.tmp_path, budget_override=32_000)
            self.assertEqual((snap_ov["budget"], snap_ov["budget_source"]), (32_000, "override"))

        # Selecting a session from another host picks that host's preset when no env/saved budget is set
        telemetry.record("repo_map", 4000, 400, host="copilot", session_id="copilot-pick")
        with mock.patch.dict(os.environ, base_clear, clear=False):
            snap_sess = dashboard.build_snapshot(root=self.tmp_path, session_id="copilot-pick")
            self.assertEqual((snap_sess["budget"], snap_sess["budget_source"]), (128_000, "copilot"))

    def test_clear_all_data_wipes_dbs_cache_logs_and_telemetry(self) -> None:
        from brk_token_carry import dashboard, knowledge_store, slice_cache, telemetry
        f = self.tmp_path / "code.py"
        f.write_text("x = 1\n", encoding="utf-8")
        knowledge_store.kb_save("repo-note", "Repo note.", root=self.tmp_path, scope="repo", host="gemini")
        knowledge_store.kb_save("global-note", "Global note.", root=self.tmp_path, scope="global", host="gemini")
        knowledge_store.log_exchange("get_stats", "{}", "ok", root=self.tmp_path, scope="repo", host="gemini")
        knowledge_store.sync_semantics(root=self.tmp_path, scope="both", host="gemini")
        slice_cache.read_slice(f, 1, 1, host="gemini")
        log_dir = telemetry.STATE_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "cmd_1.log").write_text("noise\n", encoding="utf-8")
        dashboard.save_budget(500_000)

        # Repo-only clear preserves global_kb.db and ui_budget.json
        r1 = dashboard.clear_all_data(root=self.tmp_path, include_global=False)
        self.assertGreater(r1["deleted_db_rows"], 0)
        self.assertGreaterEqual(r1["cleared_file_count"], 3)
        self.assertEqual(len(knowledge_store.load_kb(self.tmp_path, scope="repo")["entries"]), 0)
        self.assertEqual(len(knowledge_store.get_query_log(self.tmp_path, scope="repo")), 0)
        self.assertEqual(len(knowledge_store.get_semantic_graph(self.tmp_path, scope="repo")["nodes"]), 0)
        self.assertEqual(len(knowledge_store.load_kb(self.tmp_path, scope="global")["entries"]), 1)
        self.assertFalse(telemetry.TELEMETRY_FILE.exists())
        self.assertFalse(slice_cache.CACHE_FILE.exists())
        self.assertFalse((log_dir / "cmd_1.log").exists())
        self.assertEqual(dashboard.load_budget()["default"], 500_000)

        # Include global wipes global_kb.db too
        r2 = dashboard.clear_all_data(root=self.tmp_path, include_global=True)
        self.assertGreater(r2["deleted_db_rows"], 0)
        self.assertEqual(len(knowledge_store.load_kb(self.tmp_path, scope="global")["entries"]), 0)

    def test_semantic_graph_schemas_files_and_clean(self) -> None:
        from brk_token_carry import knowledge_store
        src = self.tmp_path / "orders.py"
        src.write_text("class OrderService:\n    def list_orders(self):\n        return []\n", encoding="utf-8")
        knowledge_store.kb_save("orders-api", "OrderService lists orders.", topic="orders", kind="arch", source_files=[str(src)], tokens_burnt=5000, root=self.tmp_path, scope="repo", host="gemini")
        knowledge_store.log_exchange("kb_save", '{"key":"orders-api"}', "SAVED", root=self.tmp_path, scope="repo", host="gemini")

        sync = knowledge_store.sync_semantics(root=self.tmp_path, scope="repo", host="gemini")
        self.assertGreater(sync["nodes"], 15)
        self.assertGreater(sync["edges"], 20)
        self.assertGreater(sync["schema_tokens_total"], 400)
        self.assertEqual(sync["files_mapped"], 1)

        g = knowledge_store.get_semantic_graph(root=self.tmp_path, scope="repo")
        types = g["node_counts"]
        self.assertIn("schema", types)
        self.assertIn("file", types)
        self.assertIn("symbol", types)
        self.assertIn("entry", types)
        self.assertIn("topic", types)
        self.assertTrue(any(e["relation"] == "loads_schema" for e in g["edges"]))
        self.assertTrue(any(e["relation"] == "defines_symbol" for e in g["edges"]))

        # Cleaning repo DB wipes semantic_nodes & semantic_edges too
        knowledge_store.kb_confirm(False, scope="repo", root=self.tmp_path, session_id="clean-sem", host="gemini")
        g_after = knowledge_store.get_semantic_graph(root=self.tmp_path, scope="repo")
        self.assertEqual(len(g_after["nodes"]), 0)
        self.assertEqual(len(g_after["edges"]), 0)

    def test_db_explorer_snapshot_and_html_embed(self) -> None:
        from brk_token_carry import dashboard, knowledge_store
        src = self.tmp_path / "svc.py"
        src.write_text("def run(): return 1\n", encoding="utf-8")
        knowledge_store.kb_save("svc-arch", "run() returns status code 1.", topic="arch", kind="arch", source_files=[str(src)], tokens_burnt=4000, root=self.tmp_path, scope="repo", host="gemini")
        knowledge_store.kb_save("global-tip", "Keep logs structured.", topic="standards", kind="fact", tokens_burnt=2000, root=self.tmp_path, scope="global", host="gemini")
        # Reusing via kb_brief should credit per-entry tokens_saved_total too
        knowledge_store.kb_brief(root=self.tmp_path, scope="both", session_id="brief-s1", host="gemini", require_confirm=False)
        knowledge_store.log_exchange("repo_map", '{"root":"."}', "svc.py (1L)", root=self.tmp_path, scope="repo", host="antigravity")
        src.write_text("def run(): return 2\n", encoding="utf-8")

        exp = knowledge_store.get_db_explorer(root=self.tmp_path, scope="both", log_limit=20)
        self.assertEqual(exp["totals"]["entries"], 2)
        self.assertEqual(exp["totals"]["fresh"], 1)
        self.assertEqual(exp["totals"]["stale"], 1)
        self.assertEqual(exp["totals"]["query_log"], 1)
        self.assertEqual(exp["totals"]["origin_tokens"], 6000)
        self.assertGreater(exp["totals"]["saved_tokens"], 5000)
        self.assertGreater(exp["totals"]["stored_tokens"], 0)
        self.assertGreater(exp["totals"]["save_per_reuse"], 5000)
        self.assertEqual(exp["by_kind"], {"arch": 1, "fact": 1})
        stale_entry = next(e for e in exp["entries"] if e["key"] == "svc-arch")
        self.assertEqual(stale_entry["status"], "STALE")
        self.assertEqual(stale_entry["file_status"][0]["status"], "STALE")
        self.assertGreater(stale_entry["tokens_saved_total"], 3000)

        out = dashboard.export_html(self.tmp_path / "explorer.html", root=self.tmp_path)
        html = out.read_text(encoding="utf-8")
        self.assertIn("SQLite Data Explorer", html)
        self.assertIn("svc-arch", html)
        self.assertIn("global-tip", html)

    def test_dashboard_sessions_budget_and_html_export(self) -> None:
        from brk_token_carry import dashboard, knowledge_store, telemetry
        telemetry.record("repo_map", 48000, 1200, host="gemini", session_id="gemini-a", note="spring-orders")
        telemetry.record("run_compact", 16000, 800, host="gemini", session_id="gemini-a", note="mvn test")
        telemetry.record("local_worker", 40000, 1000, host="kiro", session_id="kiro-b", note="ollama:qwen2.5:7b")
        knowledge_store.kb_save("orders-api", "GET /orders returns JSON list", root=self.tmp_path, scope="repo", host="gemini")
        knowledge_store.kb_save("kiro-only", "Unrelated host note", root=self.tmp_path, scope="repo", host="kiro")
        knowledge_store.log_exchange("get_stats", "{}", "stats text here", root=self.tmp_path, scope="repo", host="gemini")
        knowledge_store.log_exchange("get_stats", "{}", "kiro stats", root=self.tmp_path, scope="repo", host="kiro")

        dashboard.save_budget(100_000)
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1", "BRK_TOKEN_CARRY_HOST": ""}, clear=False):
            # Default view shows ONLY active host (Antigravity / gemini), no kiro garbage!
            snap_ag = dashboard.build_snapshot(root=self.tmp_path, session_id="all")
            self.assertEqual(snap_ag["active_host"], "antigravity")
            self.assertEqual(snap_ag["budget"], 100_000)
            self.assertEqual(snap_ag["summary"]["query_log_calls"], 1)
            self.assertEqual([e["key"] for e in snap_ag["kb_explorer"]["entries"]], ["orders-api"])
            self.assertEqual([s["session_id"] for s in snap_ag["sessions"]], ["gemini-a"])

            # Single-session check
            snap_a = dashboard.build_snapshot(root=self.tmp_path, session_id="gemini-a")
            self.assertEqual(snap_a["summary"]["burnt"], 500)
            self.assertEqual(snap_a["summary"]["available"], 99_500)
            self.assertEqual(snap_a["summary"]["saved"], 15_500)

            # Opt-in include_all_hosts shows kiro too
            snap_all = dashboard.build_snapshot(root=self.tmp_path, session_id="all", include_all_hosts=True)
            self.assertEqual(len(snap_all["sessions"]), 2)
            self.assertEqual(len(snap_all["kb_explorer"]["entries"]), 2)

            html_out = dashboard.export_html(self.tmp_path / "board.html", root=self.tmp_path, session_id="all")
            html_text = html_out.read_text(encoding="utf-8")
            self.assertIn("Token Board", html_text)
            self.assertIn("Session Summary", html_text)
            self.assertIn("Save Note", html_text)
            self.assertIn("Project Notes DB", html_text)
            self.assertIn("Call History", html_text)
            self.assertNotIn("comfy", html_text.lower())
            self.assertNotIn("SAMPLE_PREVIEW", html_text)
            self.assertNotIn("kiro-b", html_text)
            self.assertIn("gemini-a", html_text)

            txt = dashboard.format_session_metrics_text(snap_a)
            self.assertIn("Tokens Available : 99,500", txt)
            self.assertIn("Tokens Used      : 500", txt)
            self.assertIn("Tokens Saved     : 15,500", txt)


if __name__ == "__main__":
    unittest.main()
