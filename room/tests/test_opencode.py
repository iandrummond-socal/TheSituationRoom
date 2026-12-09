"""room/opencode.py against a fake ACP agent: a seat starts, takes a model, turns a prompt into streamed text and
usage, and every tool call goes to a judge. The judge's allow runs the tool, its deny refuses it, and a seat with no
judge refuses everything. The real `opencode acp` was the probe, not a test."""
import json
import pathlib
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

from room import adapter, opencode

FAKE = r'''
import json, sys
def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n"); sys.stdout.flush()
def permission(rid, sid, kind):
    send({"jsonrpc": "2.0", "id": 900, "method": "session/request_permission",
          "params": {"sessionId": sid, "toolCall": {"title": kind + " a file", "kind": kind, "toolCallId": "call_1",
                     "rawInput": {"command": "echo hi", "path": "/tmp/x.txt", "content": "hi", "pattern": "x"}},
                     "options": [{"optionId": "allow-1", "name": "Allow once", "kind": "allow_once"},
                                 {"optionId": "reject-1", "name": "Reject", "kind": "reject_once"}]}})
    for line in sys.stdin:
        answer = json.loads(line)
        if answer.get("id") == 900:
            return answer["result"]["outcome"].get("optionId")
for line in sys.stdin:
    msg = json.loads(line)
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if rid is None:
        continue
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {}, "authMethods": []}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "ses_fake", "configOptions": []}})
    elif method == "session/set_config_option":
        send({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": [{"id": "model", "currentValue": params["value"]}]}})
    elif method == "session/prompt":
        text = params["prompt"][0]["text"]
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": params["sessionId"],
              "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text[:2]}}}})
        chosen = permission(rid, params["sessionId"], "read" if "read" in text else "execute")
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": params["sessionId"],
              "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text[2:]}}}})
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": chosen or "cancelled", "usage": {"totalTokens": 7,
              "inputTokens": 5, "outputTokens": 2}}})
'''


class SeatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.script = self.root / "fake_agent.py"
        self.script.write_text(textwrap.dedent(FAKE), encoding="utf-8")
        self.events = []
        self.asked = []
        self.seat = opencode.OpenCodeSeat(
            "engi9", 1,
            {"argv": [sys.executable, str(self.script)], "cwd": self.tmp.name, "env": None, "cdir": self.root,
             "mcp_servers": [], "model": "go/two", "session_id": None, "echo": {}},
            lambda event, text, **meta: self.events.append((event, text, meta)))
        self.addCleanup(self.seat.proc.close if self.seat.proc.proc else lambda: None)
        self.seat.start()

    def wait_idle(self, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.seat.state in ("idle", "gone") and not self.seat.queue:
                return
            time.sleep(0.02)
        self.fail(f"still {self.seat.state}")

    def test_start_opens_a_session_and_takes_the_model(self):
        self.assertEqual(self.seat.session_id, "ses_fake")
        self.assertEqual(self.seat.state, "idle")

    def judge_allow(self, *a, **k):
        self.asked.append(a[0:4])
        return {"decision": "allow", "reason": "a rule allows it", "rung": "L1"}

    def judge_deny(self, *a, **k):
        self.asked.append(a[0:4])
        return {"decision": "deny", "reason": "a rule denies it", "rung": "L1"}

    def test_text_and_usage_arrive(self):
        self.seat.judge = self.judge_allow
        self.seat.send("read the canon")
        self.wait_idle()
        self.assertEqual("".join(self.seat.last_text), "read the canon")
        self.assertEqual(self.seat.last_usage["totalTokens"], 7)

    def test_the_judge_allow_runs_the_tool_and_the_event_names_the_rung(self):
        self.seat.judge = self.judge_allow
        self.seat.send("execute the build")
        self.wait_idle()
        (chair, tool, tool_input, cwd), = self.asked
        self.assertEqual((chair, tool, tool_input), ("engi9", "Bash", {"command": "echo hi", "cwd": None}))
        self.assertEqual(cwd, self.tmp.name)
        allowed = [e for e in self.events if e[0] == "acp_permission"]
        self.assertEqual(allowed[0][2]["decision"], "allow")
        self.assertIn("acp_turn", [e[0] for e in self.events])

    def test_the_judge_deny_refuses_the_tool(self):
        self.seat.judge = self.judge_deny
        self.seat.send("execute the build")
        self.wait_idle()
        refused = [e for e in self.events if e[0] == "acp_permission"]
        self.assertEqual(refused[0][2]["decision"], "deny")
        self.assertIn("a rule denies it", refused[0][1])

    def test_a_seat_with_no_judge_refuses_everything(self):
        self.seat.send("read the canon")
        self.wait_idle()
        refused = [e for e in self.events if e[0] == "acp_permission"]
        self.assertEqual(refused[0][2]["decision"], "deny")
        self.assertIn("no room judge", refused[0][1])

    def test_the_adapter_spawns_a_seat_takes_a_turn_and_stops(self):
        judge = lambda *a, **k: {"decision": "allow", "reason": "ok", "rung": "L1"}
        a = opencode.OpenCodeAdapter("engi9", model_of=lambda chair: "go/two", workspace_of=lambda chair: str(self.root / "work"),
                                     root=self.root / "chairs", acp_argv=[sys.executable, str(self.script)], judge=judge)
        echo, handle = a.spawn(adapter.SpawnRequest(chair="engi9", token="t0ken", origin="http://127.0.0.1:8787", generation=1))
        self.assertEqual(echo["session_id"], "ses_fake")
        self.assertEqual(echo["host"], "acp")
        a.deliver(handle, "read it")
        end = time.monotonic() + 10
        while a.state(handle) == "busy" and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(a.state(handle), "idle")
        self.assertEqual(a.usage(handle)["context_window"], 7)
        stopped = a.stop(handle)
        self.assertEqual(a.state(handle), "gone")
        self.assertIn("rc", stopped)

    def test_stop_ends_the_process(self):
        out = self.seat.stop()
        self.assertEqual(self.seat.state, "gone")
        self.assertTrue(self.seat.dead)
        self.assertIn("rc", out)


if __name__ == "__main__":
    unittest.main()


class TheCanonServer(unittest.TestCase):
    """A seat reads canon too, and an OpenCode-only machine has no Claude config to copy the entry from."""

    def test_the_products_forwarder_wins_when_first_run_published_it(self):
        from room import install
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / install.STDIO_LAUNCHER).write_text("#", encoding="utf-8")
            with mock.patch.object(install, "read_python", return_value="/py/python3"), \
                 mock.patch.object(install, "default_root", return_value=pathlib.Path(tmp)):
                entry = opencode.canon_server("/py/python3")
        self.assertEqual(entry, {"name": "tsar", "command": "/py/python3",
                                 "args": [str(pathlib.Path(tmp) / install.STDIO_LAUNCHER)]})

    def test_without_an_install_root_the_persons_own_entry_is_used(self):
        from room import install, spawn

        def none():
            raise install.InstallError("no python.txt")

        with mock.patch.object(install, "read_python", side_effect=none), \
             mock.patch.object(spawn, "find_wallaby", return_value={"command": "/c", "args": ["/f"], "env": {"K": "V"}}):
            entry = opencode.canon_server("/py")
        self.assertEqual(entry, {"name": "tsar", "command": "/c", "args": ["/f"], "env": [{"name": "K", "value": "V"}]})

    def test_the_room_and_canon_are_both_on_the_seat(self):
        servers = opencode.mcp_servers({"python": "/py", "hook_env": {"ROOM_URL": "x"}})
        self.assertEqual([s["name"] for s in servers], ["room", "tsar"])
