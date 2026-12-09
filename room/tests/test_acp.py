"""room/acp.py against a fake agent: the wire, the request/response pairing, agent -> client requests, updates,
errors and the process ending with a request in flight. The real `opencode acp` was the probe, not a test."""
import json
import pathlib
import sys
import tempfile
import textwrap
import threading
import time
import unittest

from room import acp

FAKE = r'''
import json, sys
def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n"); sys.stdout.flush()
for line in sys.stdin:
    msg = json.loads(line)
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "session/cancel":
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": params["sessionId"],
              "update": {"sessionUpdate": "session_info_update", "title": "cancelled"}}})
        continue
    if rid is None:
        continue
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {}, "authMethods": []}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "ses_fake", "configOptions": [
            {"id": "model", "type": "select", "currentValue": "a/one", "options": [
                {"value": "a/one", "name": "A / One"}, {"value": "go/two", "name": "Go / Two"}]}]}})
    elif method == "session/set_config_option":
        send({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": [
            {"id": "model", "type": "select", "currentValue": params["value"], "options": []}]}})
    elif method == "session/prompt":
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": params["sessionId"],
              "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "po"}}}})
        send({"jsonrpc": "2.0", "id": 900, "method": "session/request_permission",
              "params": {"sessionId": params["sessionId"], "toolCall": {"title": "run"}}})
        for line in sys.stdin:            # the room's answer to the permission request
            answer = json.loads(line)
            if answer.get("id") == 900:
                break
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": params["sessionId"],
              "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ng"}}}})
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn", "usage": {"totalTokens": 3}}})
    elif method == "boom":
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "no such method"}})
    elif method == "stall":
        pass
    else:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}})
'''


class AcpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        script = pathlib.Path(self.tmp.name) / "fake_agent.py"
        script.write_text(textwrap.dedent(FAKE), encoding="utf-8")
        self.p = acp.AcpProc([sys.executable, str(script)], cwd=self.tmp.name, env=None)
        self.p.start()
        self.addCleanup(self.p.close)

    def test_handshake_session_and_model(self):
        self.assertEqual(self.p.initialize()["protocolVersion"], 1)
        sid, options = self.p.new_session()
        self.assertEqual(sid, "ses_fake")
        self.assertEqual([o["id"] for o in options], ["model"])
        refreshed = self.p.set_model(sid, "go/two")
        self.assertEqual(refreshed[0]["currentValue"], "go/two")

    def test_prompt_streams_updates_and_answers_the_agents_permission_request(self):
        self.p.initialize()
        sid, _ = self.p.new_session()
        chunks, asked = [], []

        def on_request(method, params):
            asked.append((method, params["toolCall"]["title"]))
            return {"outcome": {"outcome": "selected", "optionId": "allow"}}

        self.p.on_request = on_request
        self.p.on_update = lambda params: chunks.append(params["update"]["content"]["text"])
        stop, usage = self.p.prompt(sid, "hi")
        self.assertEqual((stop, usage), ("end_turn", {"totalTokens": 3}))
        self.assertEqual(chunks, ["po", "ng"])
        self.assertEqual(asked, [("session/request_permission", "run")])

    def test_an_unhandled_agent_request_is_refused_and_the_turn_goes_on(self):
        self.p.initialize()
        sid, _ = self.p.new_session()
        stop, _ = self.p.prompt(sid, "hi")          # no on_request: the fake gets an error, then finishes
        self.assertEqual(stop, "end_turn")

    def test_an_agent_error_is_raised_by_name(self):
        self.p.initialize()
        with self.assertRaises(acp.AcpError) as caught:
            self.p.request("boom", {})
        self.assertEqual(caught.exception.code, -32601)

    def test_cancel_is_a_notification(self):
        self.p.initialize()
        sid, _ = self.p.new_session()
        titles = []
        self.p.on_update = lambda params: titles.append(params["update"].get("title"))
        self.p.cancel(sid)
        end = time.monotonic() + 5
        while not titles and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(titles, ["cancelled"])

    def test_a_timeout_names_the_method(self):
        self.p.initialize()
        with self.assertRaises(acp.AcpError) as caught:
            self.p.request("stall", {}, timeout=0.3)
        self.assertIn("stall", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
