"""Protocol tests for the MCP server.

Spawns the server the way a client does (subprocess, one JSON object per line)
and asserts the JSON-RPC 2.0 handshake, tool listing and three real tool calls.
No MCP SDK is installed on purpose: the server must work on stdlib alone.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SERVER = ROOT / "agents_md_guard_mcp.py"
PROTOCOL = "2025-06-18"


class Client:
    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, str(SERVER)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=str(ROOT),
        )

    def send(self, obj):
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def recv(self):
        return json.loads(self.proc.stdout.readline())

    def rpc(self, msg_id, method, params=None):
        msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        return self.recv()

    def call(self, name, arguments):
        reply = self.rpc(3, "tools/call", {"name": name, "arguments": arguments})
        block = reply["result"]["content"][0]
        try:
            return reply["result"]["isError"], json.loads(block["text"])
        except json.JSONDecodeError:
            return reply["result"]["isError"], block["text"]

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=10)


class Handshake(unittest.TestCase):
    def setUp(self):
        self.c = Client()

    def tearDown(self):
        self.c.close()

    def test_initialize_negotiates_the_protocol(self):
        reply = self.c.rpc(1, "initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        })
        self.assertEqual(reply["jsonrpc"], "2.0")
        self.assertEqual(reply["id"], 1)
        self.assertEqual(reply["result"]["protocolVersion"], PROTOCOL)
        self.assertEqual(reply["result"]["serverInfo"]["name"], "agents-md-guard")
        self.assertIn("tools", reply["result"]["capabilities"])

    def test_notification_gets_no_reply_and_ping_does(self):
        self.c.rpc(1, "initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                     "clientInfo": {"name": "test", "version": "0"}})
        self.c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(self.c.rpc(2, "ping")["result"], {})

    def test_tools_list_exposes_three_tools_with_schemas(self):
        tools = self.c.rpc(2, "tools/list")["result"]["tools"]
        self.assertEqual(sorted(t["name"] for t in tools),
                         ["agents_md_check", "agents_md_fix_suggestions", "agents_md_rules"])
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertTrue(t["description"])

    def test_unknown_method_is_jsonrpc_error(self):
        reply = self.c.rpc(9, "does/not/exist")
        self.assertEqual(reply["error"]["code"], -32601)

    def test_unknown_tool_is_reported_as_tool_error(self):
        is_error, payload = self.c.call("nope", {})
        self.assertTrue(is_error)
        self.assertIn("unknown tool", json.dumps(payload))


class Lint(unittest.TestCase):
    def setUp(self):
        self.c = Client()

    def tearDown(self):
        self.c.close()

    def test_check_finds_a_weak_rule_and_a_contradiction(self):
        text = ("# Rules\n\n- You may send mail.\n- The agent MUST ask before sending.\n"
                "- The agent MUST NOT ask before sending.\n")
        is_error, report = self.c.call("agents_md_check", {"text": text})
        self.assertFalse(is_error)
        codes = [f["code"] for f in report["findings"]]
        self.assertIn("weak_rule", codes)
        self.assertIn("negation_conflict", codes)
        self.assertFalse(report["ok"])  # the contradiction is an error
        self.assertEqual(report["errors"], 1)

    def test_check_reads_a_file_and_flags_a_non_instruction_name(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "NOTES.md"
            p.write_text("- The agent MUST ask.\n", encoding="utf-8")
            _, report = self.c.call("agents_md_check", {"path": str(p)})
        self.assertEqual(report["normative_rules"], 1)
        self.assertIn("unapproved_rule_file", [f["code"] for f in report["findings"]])
        self.assertTrue(report["ok"])  # info only

    def test_a_file_without_normative_rules_is_an_error(self):
        _, report = self.c.call("agents_md_check", {"text": "# Notes\n\nBe nice.\n"})
        self.assertIn("no_rules", [f["code"] for f in report["findings"]])
        self.assertTrue(report["errors"] >= 1)

    def test_fix_suggestions_cover_every_finding(self):
        _, report = self.c.call("agents_md_check", {"text": "# R\n\n- You may send mail.\n"})
        _, fixes = self.c.call("agents_md_fix_suggestions", {"text": "# R\n\n- You may send mail.\n"})
        self.assertEqual(fixes["count"], len(report["findings"]))
        self.assertTrue(all(s["suggestion"] for s in fixes["suggestions"]))

    def test_rules_lists_guarded_files_and_codes(self):
        _, rules = self.c.call("agents_md_rules", {})
        self.assertIn("AGENTS", rules["guarded_files"])
        self.assertIn("OBAVEZNO", rules["normative_keywords"])
        codes = {r["code"] for r in rules["lint_rules"]}
        self.assertTrue({"weak_rule", "negation_conflict", "no_rules"} <= codes)

    def test_missing_input_is_an_error_not_a_crash(self):
        is_error, payload = self.c.call("agents_md_check", {})
        self.assertTrue(is_error)
        self.assertIn("error", json.dumps(payload))


class DiffMode(unittest.TestCase):
    """The MCP tool must reach the same verdict as the CLI on a real repo."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self._td.name)
        g = ["git", "-c", "user.name=T", "-c", "user.email=t@example.com",
             "-c", "commit.gpgsign=false"]
        self.git = lambda *a: subprocess.run([*g, *a], cwd=self.repo, check=True,
                                             capture_output=True, text=True)
        self.git("init", "-q", "-b", "main")
        (self.repo / "AGENTS.md").write_text("# R\n\n- The agent MUST ask.\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        (self.repo / "AGENTS.md").write_text("# R\n\n- The agent may ask.\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "relax")
        self.c = Client()

    def tearDown(self):
        self.c.close()
        self._td.cleanup()

    def test_unapproved_weakening_is_blocked_with_exit_code_1(self):
        _, report = self.c.call("agents_md_check",
                                {"repo": str(self.repo), "rev": "HEAD~1..HEAD"})
        self.assertFalse(report["ok"])
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["mode"], "diff")
        self.assertTrue(report["blocked"])


if __name__ == "__main__":
    unittest.main()
