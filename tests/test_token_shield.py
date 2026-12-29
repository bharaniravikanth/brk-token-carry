"""Unit & integration tests for token-shield."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC = str(Path(__file__).resolve().parent.parent / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)


class TestTokenShield(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        os.environ["TOKEN_SHIELD_HOME"] = str(self.tmp_path / "state")
        # Reload dynamic paths bound at import time
        from token_shield import slice_cache, telemetry
        telemetry.STATE_DIR = self.tmp_path / "state"
        telemetry.TELEMETRY_FILE = telemetry.STATE_DIR / "telemetry.jsonl"
        slice_cache.CACHE_FILE = telemetry.STATE_DIR / "slice_cache.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_compactor_strips_noise_and_keeps_errors(self) -> None:
        from token_shield.compactor import compact_text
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
        from token_shield import compactor, telemetry
        cmd = f'{sys.executable} -c "print(\'ok line\\n\' * 300); print(\'ERROR: boom\')"'
        res = compactor.run_compact(cmd, host="kiro")
        self.assertEqual(res["exit_code"], 0)
        self.assertTrue(Path(res["log_path"]).exists())
        self.assertIn("ERROR: boom", res["output"])
        stats = telemetry.summarize()
        self.assertEqual(stats["calls"], 1)
        self.assertGreater(stats["saved_est_tokens"], 500)

    def test_repo_map_python_and_java(self) -> None:
        from token_shield.repo_map import build_repo_map
        (self.tmp_path / "app.py").write_text("class Greeter:\n    def hello(self):\n        return 'hi'\n", encoding="utf-8")
        (self.tmp_path / "Main.java").write_text("public class Main {\n    public static void main(String[] a) {\n    }\n}\n", encoding="utf-8")
        m = build_repo_map(self.tmp_path)
        self.assertIn("class Greeter (hello)", m)
        self.assertIn("Main", m)
        self.assertNotIn("return 'hi'", m)

    def test_slice_cache_hit(self) -> None:
        from token_shield.slice_cache import read_slice
        f = self.tmp_path / "demo.txt"
        f.write_text("\n".join(f"line {i}" for i in range(1, 201)), encoding="utf-8")
        first = read_slice(f, 10, 20)
        second = read_slice(f, 10, 20)
        self.assertIn("10: line 10", first)
        self.assertIn("UNCHANGED (cached", second)
        forced = read_slice(f, 10, 20, force=True)
        self.assertIn("10: line 10", forced)

    def test_init_all_four_hosts(self) -> None:
        from token_shield.adapters import init_workspace
        out = self.tmp_path / "proj"
        res = init_workspace(out, hosts=["all"])
        self.assertEqual(set(res["hosts"]), {"claude", "gemini", "copilot", "kiro"})
        for expected in [
            "CLAUDE.md",
            ".claudeignore",
            ".mcp.json",
            "GEMINI.md",
            ".geminiignore",
            ".agents/skills/token-shield/SKILL.md",
            ".github/copilot-instructions.md",
            ".copilotignore",
            ".vscode/mcp.json",
            ".kiro/steering/core.md",
            ".kiro/steering/java.md",
            ".kiro/steering/handoff.md",
            ".kiroignore",
            ".kiro/settings/mcp.json",
            ".kiro/hooks/token-shield.json",
        ]:
            self.assertTrue((out / expected).exists(), f"Missing {expected}")

    def test_mcp_stdio_handshake_and_tools(self) -> None:
        env = dict(os.environ, PYTHONPATH=SRC, TOKEN_SHIELD_HOME=str(self.tmp_path / "mcp_state"), TOKEN_SHIELD_HOST="gemini")
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "repo_map", "arguments": {"root": str(self.tmp_path)}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_stats", "arguments": {}}},
        ]
        stdin_data = "\n".join(json.dumps(r) for r in reqs) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "token_shield.mcp_server"],
            input=stdin_data,
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
            check=True,
        )
        resps = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(resps), 4)
        self.assertEqual(resps[0]["result"]["serverInfo"]["name"], "token-shield")
        tool_names = [t["name"] for t in resps[1]["result"]["tools"]]
        self.assertEqual(tool_names, ["run_compact", "repo_map", "read_slice", "local_worker", "get_stats"])
        self.assertIn("Total Calls : 1", resps[3]["result"]["content"][0]["text"])

    def test_local_worker_openai_compat_routing(self) -> None:
        from unittest import mock
        from token_shield import local_worker, telemetry
        with (
            mock.patch.dict(os.environ, {"TOKEN_SHIELD_OPENAI_URL": "http://127.0.0.1:1234/v1", "TOKEN_SHIELD_OPENAI_MODEL": "demo-local"}),
            mock.patch("token_shield.local_worker._call_openai_compat", return_value="concise summary") as m_call,
        ):
            res = local_worker.run_local_worker("summarize", text="x" * 4000, backend="openai_compat", host="copilot")
        m_call.assert_called_once()
        self.assertEqual(res["route"], "openai_compat:demo-local")
        self.assertEqual(res["result"], "concise summary")
        stats = telemetry.summarize()
        self.assertGreater(stats["saved_est_tokens"], 900)


if __name__ == "__main__":
    unittest.main()
