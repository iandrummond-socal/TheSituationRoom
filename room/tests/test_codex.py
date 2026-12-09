"""The Codex adapter (Lane H), against fake_codex_app_server.py: the manifest checks, the launch gates, the
two mediated mutation classes, the question redirect, a manifest breach, and vendor state. No real codex
runs here; the live smoke of the pinned binary is `_scratch/codex_smoke/`.

    python -m unittest discover -s room/tests -t .
"""
import hashlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from room import approve, codex
from room.adapter import AdapterError, SpawnRequest
from room.tests import codex_pin, rootfix

FAKE = pathlib.Path(__file__).with_name("fake_codex_app_server.py")


def wait_for(pred, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


_PIN = mock.patch.dict(codex.MANIFEST, codex_pin.PIN)


def setUpModule():
    _PIN.start()        # the fleet's default build is pinned for the whole module: the launch tests read argv[0] and the hashes (P49-9)
    rootfix.pin(r"C:\projects\sample\tsar", tree=True)        # the Manifest test's fixtures spell the checkout as this literal root (P49-10 @ROOT@)


def tearDownModule():
    _PIN.stop()


class Manifest(unittest.TestCase):
    def test_the_manifest_is_built_from_the_machine_configs_pin_and_holds_none_without_one(self):
        pin = {"exe": r"D:\Programs\codex-room\0.164.0\codex.exe", "exe_sha256": "6F" * 32, "schema_sha256": "70" * 32}
        built, bare = codex.manifest_from_pin(pin), codex.manifest_from_pin({})
        self.assertEqual({k: built[k] for k in pin}, pin)
        self.assertEqual({k: bare[k] for k in pin}, dict.fromkeys(pin))
        for k in ("schema_file", "instructions"):
            self.assertEqual(built[k], bare[k])
        self.assertEqual(codex.pinned_exe(built), pin["exe"])

    def test_no_pinned_build_refuses_by_name_before_any_check_or_launch_reads_it(self):
        bare = codex.manifest_from_pin({})
        ran = []
        for call in (lambda: codex.pinned_exe(bare), lambda: codex.check_binary(bare), lambda: codex.check_schema(bare, run=lambda *a, **k: ran.append(a))):
            with self.assertRaisesRegex(codex.CodexError, "no Codex build is pinned.*codex_pin"):
                call()
        self.assertEqual(ran, [])

    def test_the_argv_is_the_manifest_and_carries_no_token(self):
        argv = codex.launch_argv(present=frozenset({"node_repl", "railway", "chrome-devtools"}))
        self.assertEqual(argv[:3], [codex.MANIFEST["exe"], "app-server", "--stdio"])
        self.assertNotIn("--strict-config", argv)             # it refuses to start on the owner's config (measured)
        pairs = list(zip(argv, argv[1:]))
        self.assertIn(("-c", 'approvals_reviewer="user"'), pairs)
        for f in codex.FEATURES_OFF:
            self.assertIn(("--disable", f), pairs)
        self.assertIn(("--enable", "default_mode_request_user_input"), pairs)
        for name in ("node_repl", "railway", "chrome-devtools"):
            self.assertIn(("-c", f"mcp_servers.{name}.enabled=false"), pairs)   # BARE key: quoted fails
        # The librarian stays on (P6-1 B, oc g59 room:41120), and every call to it asks, whatever the owner's config says.
        self.assertNotIn(("-c", "mcp_servers.tsar.enabled=false"), pairs)
        self.assertIn(("-c", 'mcp_servers.tsar.default_tools_approval_mode="prompt"'), pairs)
        # D48 slice 2: the chair launches no chrome-devtools server of its own; one the user's file defines is disabled like any extra.
        self.assertFalse(any("chrome-devtools-mcp" in a or "9223" in a or (".command=" in a and "mcp_servers.room." not in a) for a in argv))
        # S3b: the room's MCP is the stdio shim; only NAMES of the variables it needs are in argv, never a value, and no HTTP entry is left.
        self.assertIn(("-c", f"mcp_servers.room.command={codex.toml_str(sys.executable)}"), pairs)
        self.assertIn(("-c", f"mcp_servers.room.args=[{codex.toml_str(codex.CHAIR_MCP)}]"), pairs)
        self.assertIn(("-c", 'mcp_servers.room.env_vars=["ROOM_URL", "ROOM_ID", "ROOM_CHAIR", "ROOM_CHAIR_TOKEN"]'), pairs)
        self.assertIn(("-c", "mcp_servers.room.required=true"), pairs)
        self.assertFalse(any(k in a for a in argv for k in ("mcp_servers.room.url", "bearer_token_env_var", "env_http_headers")))
        self.assertFalse(any("Bearer" in a or "token=" in a.lower() for a in argv))

    def test_a_binary_that_is_not_the_pinned_one_is_refused_naming_both_hashes(self):
        with tempfile.TemporaryDirectory() as d:
            exe = pathlib.Path(d) / "codex.exe"
            exe.write_bytes(b"not codex")
            got = hashlib.sha256(b"not codex").hexdigest().upper()
            with self.assertRaises(codex.CodexError) as cm:
                codex.check_binary(dict(codex.MANIFEST, exe=str(exe)))
            self.assertIn(got, str(cm.exception))
            self.assertIn(codex.MANIFEST["exe_sha256"], str(cm.exception))
            codex.check_binary(dict(codex.MANIFEST, exe=str(exe), exe_sha256=got))          # the positive control
            with self.assertRaises(codex.CodexError):
                codex.check_binary(dict(codex.MANIFEST, exe=str(pathlib.Path(d) / "missing.exe")))

    def test_the_schema_is_pinned_by_the_file_the_binary_generates(self):
        def run(schema_bytes):
            def fake(argv, **kw):
                out = argv[argv.index("--out") + 1]
                pathlib.Path(out, codex.MANIFEST["schema_file"]).write_bytes(schema_bytes)
                return subprocess.CompletedProcess(argv, 0, "", "")
            return fake
        pinned = dict(codex.MANIFEST, schema_sha256=hashlib.sha256(b"v2").hexdigest())
        codex.check_schema(pinned, run=run(b"v2"))
        with self.assertRaises(codex.CodexError) as cm:
            codex.check_schema(pinned, run=run(b"v3"))
        self.assertIn(hashlib.sha256(b"v3").hexdigest().upper(), str(cm.exception))

    def test_the_shell_wrapper_is_unwrapped_by_the_room_not_by_codex(self):
        measured = ('"C:\\\\Program Files\\\\WindowsApps\\\\Microsoft.PowerShell_7.6.6.0_x64__8wekyb3d8bbwe\\\\pwsh.exe" '
                    '-Command "Set-Content -LiteralPath \'C:\\\\x\\\\y.txt\' -Value \'DENIED\'"')
        self.assertEqual(codex.unwrap(measured), ("PowerShell", "Set-Content -LiteralPath 'C:\\x\\y.txt' -Value 'DENIED'"))
        self.assertEqual(codex.unwrap('/bin/bash -lc "cat ../../state/room.token"'), ("Bash", "cat ../../state/room.token"))
        self.assertEqual(codex.unwrap("git status"), ("Bash", "git status"))              # no wrapper: judged whole
        self.assertEqual(codex.unwrap('pwsh -NoProfile "x"'), ("Bash", 'pwsh -NoProfile "x"'))   # unknown shape

    def test_the_judged_command_is_the_one_that_runs(self):
        """oc _757: Codex's approval string escapes `\\` and `"` inside a double-quoted argument; the room undoes both, so
        what it judges equals the argv the rollout records (cxv2's shot, 9-24 07:33)."""
        argv = ["C:\\Users\\someone\\AppData\\Local\\Microsoft\\WindowsApps\\pwsh.exe", "-NoProfile", "-Command",
                "node web\\tools\\shot.mjs 'http://127.0.0.1:8794/' "
                "'C:\\projects\\sample\\tsar\\_scratch\\design\\visual_refs_2026-09-23\\cxv2_r4_2688x1512.png' 10000 9234"]

        def esc(a):
            return '"' + a.replace("\\", "\\\\").replace('"', '\\"') + '"'
        approval = " ".join(esc(a) if (" " in a or '"' in a) else a.replace("\\", "\\\\") for a in argv)
        self.assertEqual(codex.unwrap(approval), ("PowerShell", argv[3]))
        # A literal quote in the command stays a quote; a backslash before a quote stays a backslash and a quote.
        self.assertEqual(codex.unwrap('pwsh -Command "echo \\"hi\\""'), ("PowerShell", 'echo "hi"'))
        self.assertEqual(codex.unwrap('pwsh -Command "echo \\\\\\"x"'), ("PowerShell", 'echo \\"x'))
        # A lone backslash (not an escape) is left alone, and four become two.
        self.assertEqual(codex.unwrap('pwsh -Command "dir C:\\x"'), ("PowerShell", "dir C:\\x"))
        self.assertEqual(codex.unwrap('pwsh -Command "dir \\\\\\\\server\\\\share"'), ("PowerShell", "dir \\\\server\\share"))
        # Not double-quoted: no backslash is undone.
        self.assertEqual(codex.unwrap("pwsh -Command 'dir C:\\\\x'"), ("PowerShell", "dir C:\\\\x"))
        self.assertEqual(codex.unwrap("pwsh -Command dir C:\\\\x"), ("PowerShell", "dir C:\\\\x"))
        # What the fix is for: cxv2's shot now meets the shot row (a test run for @VAL, oc 81059), and a doubled path never did.
        from room import rules, config
        r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        v = r.evaluate("PowerShell", {"command": codex.unwrap(approval)[1]}, r"C:\projects\sample\tsar", r"C:\projects\sample\tsar",
                       chair="cxv2")
        self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "test run", "@VAL"), v)

    def test_the_command_flag_is_found_after_other_switches(self):
        """occ `_53`: only the second word was checked, so `pwsh -NoProfile -Command …` was judged whole."""
        self.assertEqual(codex.unwrap('pwsh.exe -NoProfile -NonInteractive -Command "Get-Content x"'),
                         ("PowerShell", "Get-Content x"))
        self.assertEqual(codex.unwrap("bash --norc -c 'cat f'"), ("Bash", "cat f"))

    def test_an_encoded_body_stays_opaque_and_asks_for_judgment(self):
        """Opaque bodies retain their exact command text and escalate before default allow."""
        from room import config, rules
        for cmd in ("pwsh -EncodedCommand ZQBjAGgAbwA=", "powershell.exe -NoProfile -enc ZQBjAGgAbwA=",
                    "pwsh -e ZQBjAGgAbwA=", "pwsh -en ZQBjAGgAbwA=", "pwsh -enco ZQBjAGgAbwA=",
                    "pwsh -EncodedComman ZQBjAGgAbwA=", "pwsh -ec ZQBjAGgAbwA=", "powershell /EncodedCommand ZQ==",
                    "pwsh -EncodedArguments ZQ== -Command x"):
            with self.subTest(cmd=cmd):
                tool, body = codex.unwrap(cmd)
                self.assertEqual((tool, body), (codex.OPAQUE, cmd))
                ws = str(config.CHAIRS_ROOT / "x1" / "work")
                v = rules.Rules(config.RULES).evaluate(tool, {"command": body}, ws, ws, chair="x1")
                self.assertEqual((v["disposition"], v["class"]), ("escalate", "unjudged"), v)
                self.assertIn("encoded or opaque shell body", v["why"])


class RoomEvents(unittest.TestCase):
    """codex.room_events: what a notification puts in the log (cc2 `_91`, agreed in cc1 `_84`). The shapes are
    cxc's recorded 0.154.0 wire."""

    def one(self, method, params):
        evs = codex.room_events("x1", method, params)
        self.assertEqual(len(evs), 1, evs)
        ev = evs[0]
        self.assertEqual((ev["frm"], ev["to"]), ("x1", ["x1"]))              # its own record, nobody's mail
        return ev

    def test_redact_hides_the_credential_after_an_authorization_scheme(self):
        """P36-3: a short Basic value (under the 32-character mask) is cut with its scheme kept."""
        self.assertEqual(codex.redact("failed: Authorization: Basic Zm9vOmJhcg== here"), "failed: Authorization: Basic [redacted] here")
        self.assertEqual(codex.redact("Authorization: Bearer abc123"), "Authorization: Bearer [redacted]")
        self.assertEqual(codex.redact("token abc123 end"), "token abc123 end".replace("abc123", "[redacted]"))

    def test_redact_masks_a_short_url_password_and_leaves_plain_urls(self):
        """P36-3: userinfo in a URL has no keyword and is under the 32-character mask."""
        self.assertEqual(codex.redact("fatal: unable to access 'https://user:hunter2xyz@h.invalid/x.git/': 404"),
                         "fatal: unable to access 'https://user:[redacted]@h.invalid/x.git/': 404")
        for plain in ("curl http://host:8080/path", "mail a@b.example", "https://user@h.invalid/x"):
            with self.subTest(plain=plain):
                self.assertEqual(codex.redact(plain), plain)
        sha = "0123456789abcdef0123456789abcdef01234567"
        self.assertEqual(codex.mask_userinfo(f"git show {sha} https://u:pw@h/x"), f"git show {sha} https://u:[redacted]@h/x")

    def test_a_vendor_error_is_redacted_and_its_info_is_one_string(self):
        """The error message goes in the room-wide log: anything key-shaped is cut. codexErrorInfo is an enum word or an
        object (ts/v2/CodexErrorInfo.ts); either way the row carries one string."""
        key = "sk-proj-" + "Z" * 40
        err = {"message": f"unexpected status 401 Unauthorized: Incorrect API key provided: {key}",
               "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 401}}, "additionalDetails": None,
               "misalignment": None}
        ev = self.one("error", {"error": err, "willRetry": False, "threadId": "th", "turnId": "t"})
        self.assertEqual((ev["kind"], ev["meta"]["event"], ev["meta"]["turn"]), ("system", "vendor_error", "t"))
        self.assertNotIn("Z" * 32, json.dumps(ev))
        self.assertIn("Incorrect API key provided: [redacted]", ev["body"])
        self.assertEqual(ev["meta"]["codex_error_info"], '{"httpConnectionFailed": {"httpStatusCode": 401}}')
        ok = self.one("turn/completed", {"threadId": "th", "turn": {"id": "t", "status": "completed", "error": None}})
        self.assertEqual((ok["body"], "error" in ok["meta"]), ("x1 turn completed (completed)", False))

    def test_a_chair_s_own_output_is_loggable_and_nobody_s_mail(self):
        """The log refuses an empty `to`; `to=[chair]` from the chair is skipped by bridge.unread for everyone."""
        import tempfile as tf
        from room import bridge, db
        from room.store import Store
        with tf.TemporaryDirectory() as d:
            log, store = db.Log(pathlib.Path(d) / "room.db"), Store()
            ev = codex.room_events("x1", "item/completed", {"turnId": "t", "item": {"type": "agentMessage",
                                                                                   "id": "m", "text": "hi"}})[0]
            try:
                rec = db.record(log, store, arc="T", **ev)
                self.assertEqual(rec["to"], ["x1"])
                for reader in ("x1", "c1"):
                    self.assertEqual(bridge.unread(store, reader, bridge.NO_CUTOFF), [], reader)
            finally:
                log.close()

    def test_a_finished_agent_message_is_the_chair_s_words(self):
        ev = self.one("item/completed", {"threadId": "t", "turnId": "turn-1", "item": {
            "type": "agentMessage", "id": "msg_1", "text": "ALPHA-42", "phase": "final_answer"}})
        self.assertEqual((ev["kind"], ev["body"]), ("say", "ALPHA-42"))
        self.assertEqual({k: ev["meta"][k] for k in ("event", "vendor", "item", "item_id", "turn", "phase")},
                         {"event": "item", "vendor": "codex", "item": "agentMessage", "item_id": "msg_1",
                          "turn": "turn-1", "phase": "final_answer"})

    def test_the_user_side_a_command_and_a_patch(self):
        user = self.one("item/completed", {"turnId": "t1", "item": {"type": "userMessage", "id": "u", "content": [
            {"type": "text", "text": "Reply exactly ALPHA-42.", "text_elements": []}]}})
        self.assertEqual(user["body"], "Reply exactly ALPHA-42.")
        cmd = self.one("item/completed", {"turnId": "t1", "item": {"type": "commandExecution", "id": "exec-1",
                       "command": '"C:\\\\pwsh.exe" -Command "Set-Content x -Value y"', "status": "declined"}})
        self.assertEqual((cmd["body"], cmd["meta"]["status"]), ("Set-Content x -Value y", "declined"))
        patch = self.one("item/completed", {"turnId": "t1", "item": {"type": "fileChange", "id": "p", "status": "declined",
                         "changes": [{"path": "C:\\a.txt"}, {"path": "C:\\b.txt"}]}})
        self.assertEqual(patch["body"], "C:\\a.txt\nC:\\b.txt")

    def test_turn_boundaries_are_system_lines(self):
        ev = self.one("turn/completed", {"threadId": "t", "turn": {"id": "turn-1", "status": "interrupted", "durationMs": 268}})
        self.assertEqual(ev["kind"], "system")
        self.assertEqual((ev["meta"]["event"], ev["meta"]["status"], ev["meta"]["duration_ms"]), ("turn", "interrupted", 268))

    def test_what_would_bury_the_log_is_not_logged(self):
        for method, params in (("item/agentMessage/delta", {"delta": "AL"}),
                               ("item/completed", {"item": {"type": "reasoning", "summary": [], "content": []}}),
                               ("item/started", {"item": {"type": "agentMessage", "text": ""}}),
                               ("thread/status/changed", {"status": {"type": "idle"}}),
                               ("thread/tokenUsage/updated", {"tokenUsage": {}}),
                               ("account/rateLimits/updated", {}), ("mcpServer/startupStatus/updated", {})):
            with self.subTest(method=method):
                self.assertEqual(codex.room_events("x1", method, params), [])


class ChairRig(unittest.TestCase):
    """A CodexChair driving the fake. `judge` records what the room was asked and answers from a table.
    Helpers only: the tests live in the subclasses, so none runs twice."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.log = self.dir / "fake.jsonl"
        self.asked, self.answer, self.threads, self.events = [], "allow", [], []
        self.action_contexts = []
        self.policy_denials = []
        self.env = dict(os.environ, FAKE_LOG=str(self.log), CODEX_HOME=str(self.dir / "codex_home"))   # no config.toml: never the owner's
        self.chairs = []

    def tearDown(self):
        for c in self.chairs:
            c.stop()
        self._tmp.cleanup()

    def popen(self, argv, **kw):
        return subprocess.Popen([sys.executable, str(FAKE), *argv[1:]], **kw)

    def judge(self, chair, tool, tool_input, cwd, item_id, **kw):
        self.asked.append((tool, tool_input))
        self.action_contexts.append(kw.get("action_context"))
        policy = kw.get("policy_deny")
        self.policy_denials.append(policy)
        if policy:
            return {"decision": "deny", "rung": "L1", "reason": policy["why"]}
        if isinstance(self.answer, Exception):
            raise self.answer
        # The ladder's verdict, as the production judge returns it; a bare word sets its decision at L1.
        return self.answer if isinstance(self.answer, dict) else {"decision": self.answer, "rung": "L1"}

    def chair(self, model=None, title=None, **env):
        c = codex.CodexChair("x1", self.dir, "http://127.0.0.1:8787/mcp", "tok-secret", self.judge,
                             on_event=lambda *a: self.events.append(a[1]),
                             on_thread=lambda chair, tid: self.threads.append(tid), popen=self.popen,
                             validate=False, env=dict(self.env, **env), model=model, title=title)
        self.chairs.append(c)
        return c

    def records(self):
        return [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def replies_to(self, method):
        return [r["reply"] for r in self.records() if r.get("server_request") == method]

    def deliver_racing_a_stop(self, c, text):
        """A breach stops the chair from the reader thread, which can come before turn/start's own reply is read:
        then deliver sees the app-server exit. Either order is the breach working."""
        try:
            c.deliver(text)
        except codex.CodexError as e:
            self.assertRegex(str(e), "app-server (exited|is gone)")

    def run_turn(self, c, text):
        c.deliver(text)
        self.assertTrue(wait_for(lambda: c.state == "idle" and c.turn_id is None), f"{text}: state {c.state}")


class OverruleBinding(ChairRig):
    def scripted(self, c, method, params=None, changes=None):
        script = {"method": method, "params": params or {}}
        if changes is not None:
            script["changes"] = changes
        self.run_turn(c, "OVERRULE_CALL:" + json.dumps(script))

    def test_whole_patch_carries_content_kinds_and_all_reached_targets_once(self):
        c = self.chair()
        c.start()
        a, b, d = (str(self.dir / x) for x in ("add.txt", "old.txt", "gone.txt"))
        moved = str(self.dir / "new.txt")
        changes = [{"path": a, "kind": {"type": "add"}, "diff": "added bytes\n"},
                   {"path": b, "kind": {"type": "update", "move_path": moved}, "diff": "-old\n+new\n"},
                   {"path": d, "kind": {"type": "delete"}, "diff": "deleted bytes\n"}]
        self.answer = {"decision": "allow", "rung": "Jake overrule"}
        self.scripted(c, "item/fileChange/requestApproval", {"grantRoot": None, "reason": None}, changes)
        self.assertEqual(len(self.asked), 1)
        ctx = self.action_contexts[0]
        self.assertEqual(ctx["method"], "item/fileChange/requestApproval")
        self.assertEqual(ctx["changes"], changes)
        self.assertEqual(ctx["checks"], [{"tool_name": "Write", "tool_input": {"file_path": p, "mutation": k}}
                                         for p, k in ((a, "add"), (b, "move"), (moved, "add"), (d, "delete"))])
        self.assertEqual(self.replies_to("item/fileChange/requestApproval")[-1], {"decision": "accept"})

    def test_same_path_different_patch_bytes_reaches_judge_as_different_action(self):
        c = self.chair()
        c.start()
        target = str(self.dir / "same.txt")
        for content in ("first\n", "second\n"):
            self.scripted(c, "item/fileChange/requestApproval", changes=[
                {"path": target, "kind": {"type": "add"}, "diff": content}])
        self.assertEqual(self.action_contexts[0]["changes"][0]["diff"], "first\n")
        self.assertEqual(self.action_contexts[1]["changes"][0]["diff"], "second\n")
        self.assertNotEqual(self.action_contexts[0]["changes"], self.action_contexts[1]["changes"])

    def test_shell_binding_retains_original_wrapper_and_execution_context(self):
        c = self.chair()
        c.start()
        params = {"command": 'pwsh -NoProfile -Command "echo same"', "cwd": str(self.dir),
                  "environmentId": "synthetic-environment", "kind": "command",
                  "networkApprovalContext": {"host": "example.invalid", "protocol": "https"},
                  "proposedExecpolicyAmendment": ["echo"], "reason": "fixture"}
        self.scripted(c, "item/commandExecution/requestApproval", params)
        ctx = self.action_contexts[0]
        self.assertEqual(ctx["method"], "item/commandExecution/requestApproval")
        for key, value in params.items():
            self.assertEqual(ctx["params"][key], value, key)
        self.assertEqual(self.asked[0], ("PowerShell", {"command": "echo same"}))
        self.assertEqual(self.replies_to("item/commandExecution/requestApproval")[-1], {"decision": "accept"})

    def test_unsupported_stdin_is_unavailable_not_a_command_permission(self):
        c = self.chair()
        c.start()
        self.scripted(c, "item/commandExecution/requestApproval", {"kind": "writeStdin", "command": "input"})
        self.assertEqual(self.replies_to("item/commandExecution/requestApproval")[-1], {"decision": "decline"})
        self.assertEqual(self.asked, [])

    def test_incomplete_patch_is_unavailable_not_a_path_only_grant(self):
        c = self.chair()
        c.start()
        self.scripted(c, "item/fileChange/requestApproval", changes=[
            {"path": str(self.dir / "missing-diff.txt"), "kind": {"type": "add"}}])
        self.assertEqual(self.replies_to("item/fileChange/requestApproval")[-1], {"decision": "decline"})
        self.assertEqual(self.asked, [])

    def test_patch_announcement_without_thread_and_turn_is_unavailable(self):
        c = self.chair()
        c.start()
        c.turn_id = "current-turn"
        c._on_item({"item": {"type": "fileChange", "id": "missing-identity",
                              "changes": [{"path": str(self.dir / "a.txt"),
                                           "kind": {"type": "add"}, "diff": "complete bytes\n"}]}})
        decision, _, _, _ = c._approve("write", {"threadId": c.thread_id, "turnId": c.turn_id,
                                                "itemId": "missing-identity"})
        self.assertEqual(decision, "decline")
        self.assertEqual(self.asked, [])

    def test_patch_changed_during_hold_never_accepts_the_approved_old_snapshot(self):
        c = self.chair()
        c.start()
        target = str(self.dir / "held.txt")
        contexts = []

        def judge(chair, tool, ti, cwd, item, **kw):
            contexts.append(kw["action_context"])
            c._on_patch_updated({"threadId": c.thread_id, "turnId": c.turn_id, "itemId": item,
                                 "changes": [{"path": target, "kind": {"type": "add"}, "diff": "changed\n"}]})
            return {"decision": "allow", "rung": "Jake overrule"}

        c.judge = judge
        self.scripted(c, "item/fileChange/requestApproval", changes=[
            {"path": target, "kind": {"type": "add"}, "diff": "approved\n"}])
        self.assertEqual(contexts[0]["changes"][0]["diff"], "approved\n")
        self.assertEqual(self.replies_to("item/fileChange/requestApproval")[-1], {"decision": "decline"})

    def test_foreign_thread_patch_cannot_replace_current_snapshot(self):
        c = self.chair()
        c.start()
        observed = []

        def judge(chair, tool, ti, cwd, item, **kw):
            observed.append(kw["action_context"])
            c._on_patch_updated({"threadId": "another-thread", "turnId": c.turn_id, "itemId": item,
                                 "changes": [{"path": str(self.dir / "foreign.txt"),
                                              "kind": {"type": "add"}, "diff": "foreign\n"}]})
            return {"decision": "allow", "rung": "L1"}

        c.judge = judge
        changes = [{"path": str(self.dir / "current.txt"), "kind": {"type": "add"}, "diff": "current\n"}]
        self.scripted(c, "item/fileChange/requestApproval", changes=changes)
        self.assertEqual(observed[0]["changes"], changes)
        self.assertEqual(self.replies_to("item/fileChange/requestApproval")[-1], {"decision": "accept"})


class Chair(ChairRig):
    def test_start_validates_gates_and_persists_the_thread(self):
        c = self.chair()
        self.assertEqual(c.start(), "thr-1")
        self.assertEqual((c.state, self.threads), ("idle", ["thr-1"]))
        self.assertEqual(codex.Fleet(("x1",), None, None).adapter("x1").capabilities()["nudge"], "best-effort")
        first = next(r for r in self.records() if "env_token" in r)
        self.assertEqual((first["env_token"], first["env_chair"]), ("tok-secret", "x1"))   # env, not argv
        self.assertNotIn("tok-secret", json.dumps(first["argv"]))

    def test_resume_asks_for_the_same_thread(self):
        c = self.chair()
        self.assertEqual(c.start(thread_id="thr-old"), "thr-old")
        resume = [r for r in self.records() if r.get("request") == "thread/resume"]
        self.assertEqual(resume[0]["params"]["threadId"], "thr-old")

    def named(self):
        return [r["params"] for r in self.records() if r.get("request") == "thread/name/set"]

    def test_the_thread_is_named_once_on_start_and_on_resume(self):
        """P37-22: The owner's Codex app lists threads by name; the room sets one after the id is known, on both paths."""
        c = self.chair(title="REVW-cx.g107.tsar")
        c.start()
        self.assertEqual(self.named(), [{"threadId": "thr-1", "name": "REVW-cx.g107.tsar"}])
        c.stop()
        c.start("thr-old")
        self.assertEqual(self.named()[-1], {"threadId": "thr-old", "name": "REVW-cx.g107.tsar"})
        self.assertEqual(len(self.named()), 2)

    def test_a_chair_with_no_title_sets_no_name(self):
        self.chair().start()
        self.assertEqual(self.named(), [])

    def test_a_refused_name_is_a_logged_event_and_the_start_goes_on(self):
        c = self.chair(title="STEW-cx.g50.steward", FAKE_NAME_FAILS="1")
        self.assertEqual(c.start(), "thr-1")
        self.assertEqual(c.state, "idle")
        self.assertIn(codex.NAME_FAILED, self.events)
        rows = codex.room_events("x1", codex.NAME_FAILED, {"thread": "thr-1", "name": "STEW-cx.g50.steward",
                                                           "why": "CodexError: refused"})
        self.assertEqual(rows[0]["meta"]["event"], "thread_name_failed")
        self.assertIn("STEW-cx.g50.steward", rows[0]["body"])

    def test_a_resume_with_no_path_asks_the_thread_for_it(self):
        c = self.chair(FAKE_RESUME_NO_PATH="1")
        c.start(thread_id="thr-old")
        self.assertEqual(c.rollout, "C:/fake/sessions/rollout-thr-old.jsonl")
        read = [r for r in self.records() if r.get("request") == "thread/read"]
        self.assertEqual(read[0]["params"], {"threadId": "thr-old", "includeTurns": False})

    def test_a_path_the_resume_named_is_not_read_again_and_a_fresh_start_never_reads(self):
        c = self.chair()
        c.start(thread_id="thr-old")
        self.assertEqual(c.rollout, "C:/fake/sessions/rollout-thr-old.jsonl")
        c.stop()
        self.chair(FAKE_RESUME_NO_PATH="1").start()
        self.assertEqual([r for r in self.records() if r.get("request") == "thread/read"], [])

    def test_a_failed_or_empty_thread_read_leaves_the_rollout_unrecorded_and_the_spawn_up(self):
        for env in ({"FAKE_READ_FAILS": "1"}, {"FAKE_READ_NO_PATH": "1"}):
            with self.subTest(env=env):
                c = self.chair(FAKE_RESUME_NO_PATH="1", **env)
                self.assertEqual(c.start(thread_id="thr-old"), "thr-old")
                self.assertEqual((c.rollout, c.state), (None, "idle"))

    def test_the_model_rides_start_and_resume_and_the_reply_is_checked(self):
        """oc#40 slice 1 (cxc2 room:14134): the room's model goes on thread/start AND thread/resume, and the thread's
        effective model, which the pinned schema REQUIRES in both responses, must be the one asked for."""
        c = self.chair(model="gpt-5.6-sol")
        c.start()
        self.assertEqual(c.model_effective, "gpt-5.6-sol")
        c.stop()
        c.start("thr-2")
        self.assertEqual(c.model_effective, "gpt-5.6-sol")
        sent = [r["params"] for r in self.records() if r.get("request") in ("thread/start", "thread/resume")]
        self.assertEqual([p.get("model") for p in sent], ["gpt-5.6-sol", "gpt-5.6-sol"])

    def test_a_model_not_honoured_or_not_reported_fails_the_launch_closed(self):
        for env, word in (({"FAKE_MODEL": "gpt-5.5"}, "gpt-5.5"), ({"FAKE_NO_MODEL": "1"}, "no effective model")):
            for resume in (None, "thr-9"):
                with self.subTest(env=env, resume=resume):
                    c = self.chair(model="gpt-5.6-sol", **env)
                    with self.assertRaises(codex.CodexError) as cm:
                        c.start(resume)
                    self.assertIn(word, str(cm.exception))
                    self.assertEqual(c.state, "failed")

    def test_an_mcp_server_the_manifest_does_not_name_stops_the_launch(self):
        c = self.chair(FAKE_EXTRA_MCP="newsrv")
        with self.assertRaises(codex.CodexError) as cm:
            c.start()
        self.assertIn("newsrv", str(cm.exception))
        self.assertEqual(c.state, "failed")
        self.assertTrue(wait_for(lambda: c.rpc.proc.poll() is not None))           # the child is stopped

    def test_the_config_gate_alone_refuses_an_extra_server_not_yet_live(self):
        """Each gate must stand on its own: here the runtime has not started the extra server yet."""
        c = self.chair(FAKE_EXTRA_MCP="newsrv", FAKE_EXTRA_NOT_LIVE="1")
        with self.assertRaises(codex.CodexError) as cm:
            c.start()
        self.assertIn("effective config enables", str(cm.exception))
        self.assertFalse([r for r in self.records() if r.get("request") == "thread/start"])   # refused before

    def test_a_live_server_the_config_did_not_show_stops_the_launch(self):
        c = self.chair(FAKE_LIVE_EXTRA="sneaky")
        with self.assertRaises(codex.CodexError) as cm:
            c.start()
        self.assertIn("sneaky", str(cm.exception))

    def test_a_room_that_refuses_the_chair_fails_the_start(self):
        c = self.chair(FAKE_ROOM_REFUSED="1")
        with self.assertRaises(codex.CodexError) as cm:
            c.start()
        self.assertIn("required MCP", str(cm.exception))
        self.assertEqual(c.state, "failed")

    def test_a_wrong_effective_feature_stops_the_launch(self):
        """The flags ask; config/read says what took. A layer that turns a pinned feature back on, or the
        question tool off, is refused before the chair takes a turn."""
        for forced, word in (("hooks=true", "hooks"), ("default_mode_request_user_input=false", "default_mode")):
            with self.subTest(forced=forced):
                c = self.chair(FAKE_FORCE_FEATURE=forced)
                with self.assertRaises(codex.CodexError) as cm:
                    c.start()
                self.assertIn(word, str(cm.exception))
                self.assertEqual(c.state, "failed")

    def test_reviewer_override_beats_the_project_default(self):
        c = self.chair()
        self.assertEqual(c.start(), "thr-1")  # fake starts with auto_review below the launch -c
        self.assertEqual(c.state, "idle")

    def test_resume_overrides_saved_auto_review_and_shell_reaches_the_room(self):
        c = self.chair()
        c.start()
        self.assertEqual(c.rpc.request("config/read", {})["config"]["approvals_reviewer"], "user")
        saved = c.rpc.request("thread/resume", {"threadId": "thr-old", "approvalPolicy": "on-request",
                                               "sandbox": "read-only"})
        self.assertEqual(saved["approvalsReviewer"], "auto_review")  # positive control for the original mismatch
        c.stop()
        self.assertEqual(c.start(thread_id="thr-old"), "thr-old")
        self.run_turn(c, "SHELL:Set-Content probe.txt probe")
        self.assertEqual(self.asked, [("Bash", {"command": "Set-Content probe.txt probe"})])
        self.assertEqual(self.replies_to("item/commandExecution/requestApproval"), [{"decision": "accept"}])
        self.assertIn(codex.MEDIATED, self.events)
        self.assertFalse([r for r in self.records() if "auto_review" in r])

    def test_each_turn_overrides_reviewer_drift_before_shell_mediation(self):
        c = self.chair(FAKE_TURN_REVIEWER="auto_review")
        c.start()
        for command in ("echo first", "echo second"):
            self.run_turn(c, "SHELL:" + command)
        self.assertEqual([r["turn_reviewer"] for r in self.records() if "turn_reviewer" in r], ["user", "user"])
        self.assertEqual(len(self.asked), 2)
        self.assertEqual(len(self.replies_to("item/commandExecution/requestApproval")), 2)
        self.assertFalse([r for r in self.records() if "auto_review" in r])

    def test_bad_thread_settings_fail_start_and_resume_before_registering_or_delivering(self):
        cases = [("approvalsReviewer", "auto_review"), ("approvalsReviewer", None),
                 ("approvalPolicy", "never"), ("approvalPolicy", {"granular": {"rules": True}}),
                 ("sandbox", "read-only"), ("sandbox", {"type": "workspaceWrite"}),
                 ("sandbox", None)]
        for thread_id in (None, "thr-old"):
            for field, value in cases + [(field, "missing") for field in
                                         ("approvalsReviewer", "approvalPolicy", "sandbox")]:
                with self.subTest(thread_id=thread_id, field=field, value=value):
                    env = ({"FAKE_OMIT_THREAD_SETTING": field} if value == "missing" else
                           {"FAKE_THREAD_SETTINGS": json.dumps({field: value})})
                    c = self.chair(**env)
                    cursor = len(self.records())
                    with self.assertRaises(codex.CodexError) as error:
                        c.start(thread_id=thread_id)
                    self.assertIn(field, str(error.exception))
                    self.assertIn(repr(None if value == "missing" else value), str(error.exception))
                    self.assertEqual(c.state, "failed")
                    self.assertFalse(self.threads)
                    self.assertTrue(wait_for(lambda: c.rpc.proc.poll() is not None))
                    with self.assertRaises(codex.CodexError):
                        c.deliver("must not run")
                    self.assertFalse([r for r in self.records()[cursor:] if r.get("request") in
                                      ("mcpServerStatus/list", "turn/start")])

    def test_wrong_or_missing_effective_reviewer_stops_before_a_thread(self):
        for reviewer in ("auto_review", ""):
            with self.subTest(reviewer=reviewer):
                c = self.chair(FAKE_FORCE_REVIEWER=reviewer)
                with self.assertRaises(codex.CodexError) as cm:
                    c.start()
                self.assertIn("approvals_reviewer", str(cm.exception))
                self.assertIn(repr(reviewer or None), str(cm.exception))
                self.assertEqual(c.state, "failed")
                self.assertFalse([r for r in self.records() if r.get("request") == "thread/start"])

    def test_a_shell_command_is_judged_by_the_room_and_answered(self):
        c = self.chair()
        c.start()
        wrapped = '"C:\\\\pwsh.exe" -Command "Remove-Item x"'
        for answer, decision in (("deny", "decline"), ("allow", "accept")):
            with self.subTest(answer=answer):
                self.answer = answer
                self.run_turn(c, "SHELL:" + wrapped)
                self.assertEqual(self.replies_to("item/commandExecution/requestApproval")[-1], {"decision": decision})
                self.assertEqual(self.asked[-1], ("PowerShell", {"command": "Remove-Item x"}))

    def test_a_patch_is_judged_on_every_path_it_touches(self):
        c = self.chair()
        c.start()
        target = str(self.dir / "new.txt")
        self.answer = "deny"
        self.run_turn(c, "PATCH:" + target)
        self.assertEqual(self.replies_to("item/fileChange/requestApproval")[-1], {"decision": "decline"})
        self.assertEqual(self.asked[-1], ("Write", {"file_path": target, "mutation": "add"}))
        self.answer = "allow"
        self.run_turn(c, "PATCH:" + target)
        self.assertEqual(self.replies_to("item/fileChange/requestApproval")[-1], {"decision": "accept"})

    def test_a_move_is_judged_at_both_ends(self):
        """occ `_53`, checked against the pinned schema: PatchChangeKind `update` carries `move_path`."""
        c = self.chair()
        c.start()
        src, dst = str(self.dir / "a.txt"), str(self.dir / ".." / "elsewhere.txt")
        self.answer = "allow"
        self.run_turn(c, f"MOVE:{src}|{dst}")
        self.assertEqual(self.asked, [("Write", {"file_path": src, "mutation": "move"})])
        self.assertEqual(self.action_contexts[-1]["checks"],
                         [{"tool_name": "Write", "tool_input": {"file_path": src, "mutation": "move"}},
                          {"tool_name": "Write", "tool_input": {"file_path": dst, "mutation": "add"}}])

    def test_a_patch_updated_after_its_announcement_is_judged_as_updated(self):
        c = self.chair()
        c.start()
        first, then = str(self.dir / "ok.txt"), str(self.dir / "changed.txt")
        self.run_turn(c, f"PATCH_UPDATED:{first}|{then}")
        self.assertEqual(self.asked[-1], ("Write", {"file_path": then, "mutation": "add"}))
        self.assertNotIn(("Write", {"file_path": first, "mutation": "add"}), self.asked)

    def test_a_patch_whose_files_were_never_announced_is_declined_unasked(self):
        c = self.chair()
        c.start()
        self.run_turn(c, "PATCH_UNSEEN")
        self.assertEqual(self.replies_to("item/fileChange/requestApproval")[-1], {"decision": "decline"})
        self.assertEqual(self.asked, [])

    def test_another_threads_turns_and_status_never_move_this_chairs_turn(self):
        c = self.chair()
        c.start()
        c.turn_id, c.state = "own-turn", "busy"
        for method, params in (("turn/started", {"turn": {"id": "child-turn"}}),
                               ("turn/completed", {"turn": {"id": "child-turn", "status": "completed"}}),
                               ("thread/status/changed", {"status": {"type": "idle"}}),
                               ("thread/status/changed", {"status": {"type": "systemError"}}),
                               ("error", {"willRetry": False, "error": {"codexErrorInfo": "other"}})):
            c._notify(method, dict(params, threadId="child-thread"))
        self.assertEqual((c.turn_id, c.state, c._fatal, c._episode), ("own-turn", "busy", None, None))
        self.assertEqual(self.events.count("turn/started"), 1)           # still said, only not acted on
        item = {"type": "fileChange", "id": "own-patch",
                "changes": [{"path": str(self.dir / "a.txt"), "kind": {"type": "add"}, "diff": "x\n"}]}
        own = {"threadId": c.thread_id, "turnId": "own-turn"}
        c._notify("item/started", dict(own, item=item))
        self.assertEqual(c._approve("write", dict(own, itemId="own-patch"))[0], "accept")
        c._notify("turn/completed", {"threadId": c.thread_id, "turn": {"id": "own-turn", "status": "completed"}})
        self.assertIsNone(c.turn_id)

    def test_a_patch_decline_names_the_check_that_failed_even_with_no_steer(self):
        c = self.chair()
        c.start()
        said = []
        c.on_event = lambda chair, method, params: said.append(params["why"]) if method == codex.DECLINED else None
        change = [{"path": str(self.dir / "a.txt"), "kind": {"type": "add"}, "diff": "secret bytes\n"}]

        def announce(item, running, changes=change, thread=None, turn="t1"):
            c.turn_id = running
            c._on_item({"threadId": thread or c.thread_id, "turnId": turn,
                        "item": {"type": "fileChange", "id": item, "changes": changes}})

        def ask(item, turn="t1", thread=None):
            got = c._approve("write", {"threadId": thread or c.thread_id, "turnId": turn, "itemId": item})
            self.assertEqual(got[0], "decline")
            self.assertEqual(got[3], said[-1])
            return said[-1]

        announce("thread", "t1", thread="child-thread")
        announce("none", None)
        announce("other", "t2")
        announce("empty", "t1", changes=[])
        announce("kept", "t1")
        for item, cause in (("never", "never announced"),
                            ("thread", "announcement dropped: thread mismatch"),
                            ("none", "announcement dropped: turn mismatch, no turn running"),
                            ("other", "announcement dropped: turn mismatch, another turn running"),
                            ("empty", "announced changes empty or not a list")):
            with self.subTest(item):
                self.assertEqual(ask(item), f"complete patch unavailable for this thread, turn and item ({cause})")
        kept = dict(c._changes["kept"])
        announce("kept", None, changes=[])                               # a stale repeat leaves the kept patch alone
        self.assertEqual(c._changes["kept"], kept)
        self.assertIn("(request names another turn)", ask("kept", turn="t9"))
        self.assertIn("(request names another thread)", ask("kept", thread="child-thread"))
        announce("none", "t1")                                           # a valid arrival clears the old reason
        self.assertNotIn("none", c._dropped)
        self.assertNotIn("secret bytes", " ".join(said))
        self.assertEqual(self.asked, [])
        seen = {}
        c.on_event = lambda chair, method, params: seen.update({method: params})
        c.turn_id = "t9"                                                 # another turn runs, so the steer is skipped
        c._request("item/fileChange/requestApproval",
                   {"threadId": c.thread_id, "turnId": "t1", "itemId": "never"}).after(c.rpc)
        self.assertRegex(seen[codex.STEERED]["outcome"], "^skipped")
        self.assertIn("(never announced)", codex.room_events("x1", codex.DECLINED, seen[codex.DECLINED])[0]["body"])

    def test_a_ladder_that_fails_never_approves(self):
        c = self.chair()
        c.start()
        self.answer = RuntimeError("the ladder broke")
        self.run_turn(c, "SHELL:git push")
        self.assertEqual(self.replies_to("item/commandExecution/requestApproval")[-1], {"decision": "decline"})

    def test_a_question_is_sent_to_the_room(self):
        c = self.chair()
        c.start()
        self.run_turn(c, "ASK")
        answer = self.replies_to("item/tool/requestUserInput")[-1]
        self.assertEqual(answer, {"answers": {"q1": {"answers": [codex.ASK_THE_ROOM]}}})
        self.assertIn("mcp__room__ask", codex.ASK_THE_ROOM)

    def test_a_question_answered_away_is_in_the_log(self):
        """oc `_308`: row 4 found the question path wrote no room event; the stream is the owner's window."""
        seen = []
        c = self.chair()
        c.on_event = lambda chair, method, params: seen.append((method, params))
        c.start()
        self.run_turn(c, "ASK")
        asked = [p for m, p in seen if m == codex.ASKED]
        self.assertEqual(len(asked), 1)
        ev = codex.room_events("x1", codex.ASKED, asked[0])[0]
        self.assertEqual((ev["kind"], ev["frm"], ev["to"], ev["meta"]["event"]), ("system", "x1", ["x1"], "asked"))
        self.assertEqual(ev["meta"]["questions"], ["Which?"])
        self.assertIn("Which?", ev["body"])

    def test_a_manifest_breach_stops_the_chair(self):
        c = self.chair()
        c.start()
        self.deliver_racing_a_stop(c, "BREACH")
        self.assertTrue(wait_for(lambda: c.state == "failed"))
        self.assertIn("item/tool/call", c.failure)
        self.assertTrue(wait_for(lambda: c.rpc.proc.poll() is not None))           # and its app-server stopped
        with self.assertRaises(codex.CodexError):
            c.deliver("anything")

    def test_a_system_error_is_said_in_the_log_with_its_redacted_stderr(self):
        """oc g45 room:29531 (occ 29563): a failure the room acts on itself is one logged row saying why, with the
        vendor's status and the app-server's last stderr lines, and nothing token-shaped reaches the room-wide log."""
        seen = []
        c = self.chair()
        c.on_event = lambda chair, method, params: seen.append((method, params))
        c.start()
        self.deliver_racing_a_stop(c, "SYSTEM_ERROR")
        self.assertTrue(wait_for(lambda: c.state == "failed"))
        self.assertTrue(wait_for(lambda: c.rpc.proc.poll() is not None))           # the room stopped it, as before
        (failed,) = [p for m, p in seen if m == codex.FAILED]                      # one emitter, one row
        self.assertNotIn(codex.EXITED, [m for m, _ in seen])                       # its own kill is not an exit too
        (ev,) = codex.room_events("x1", codex.FAILED, failed, 5)
        self.assertEqual((ev["kind"], ev["meta"]["event"], ev["meta"]["generation"], ev["meta"]["why"]),
                         ("system", "failed", 5, "the thread reported systemError"))
        self.assertIn("model not available", ev["meta"]["status"])
        self.assertIn("warming up", ev["body"])
        self.assertIn("request failed: Authorization: Bearer [redacted]", ev["body"])
        self.assertIn("model refused for key [redacted] on this account", ev["body"])
        self.assertNotIn("tok-secret", json.dumps(ev))
        self.assertNotIn("Q" * 32, json.dumps(ev))

    def test_the_vendor_s_reason_reaches_the_log_whichever_order_the_death_comes_in(self):
        """oc g46 room:29940, 30280: cxc2 died 3 times on a 401 the log never showed. Each `error` notification is a row,
        retries included, so the reason is logged BEFORE the systemError kills the chair; the failed turn/completed,
        when it comes first, says it too. The order is not captured, so both are pinned."""
        for script, completes in (("AUTH_401", True), ("AUTH_401_NO_COMPLETE", False)):
            with self.subTest(script=script):
                seen = []
                c = self.chair()
                c.on_event = lambda chair, method, params: seen.append((method, params))
                c.start()
                self.deliver_racing_a_stop(c, script)
                self.assertTrue(wait_for(lambda: c.state == "failed"))
                rows = [ev for m, p in seen for ev in codex.room_events("x1", m, p)]
                errors = [r for r in rows if r["meta"]["event"] == "vendor_error"]
                self.assertEqual([r["meta"]["will_retry"] for r in errors], [True, True, False])
                for r in errors:
                    self.assertIn("401 Unauthorized: Incorrect API key provided", r["body"])
                    self.assertEqual(r["meta"]["codex_error_info"], "unauthorized")
                self.assertIn("it will not retry", errors[-1]["body"])
                failed_turns = [r for r in rows if r["meta"]["event"] == "turn" and r["meta"]["status"] == "failed"]
                self.assertEqual(len(failed_turns), 1 if completes else 0)
                if completes:
                    self.assertIn("completed (failed): unexpected status 401", failed_turns[0]["body"])
                self.assertEqual([r["meta"]["why"] for r in rows if r["meta"]["event"] == "failed"],
                                 ["the thread reported systemError"])

    def test_a_system_error_row_carries_the_last_notifications_as_metadata_only(self):
        """oc#244 (c), REV 272850: the row that says why a systemError killed a chair names the last notifications, as
        metadata (method, turn, status words, the error's enum name, willRetry) and never a payload or a message."""
        keys = {"at", "method", "turn", "status", "turn_status", "error_info", "will_retry"}
        for script in ("SYSTEM_ERROR", "AUTH_401"):
            with self.subTest(script=script):
                seen = []
                c = self.chair()
                c.on_event = lambda chair, method, params: seen.append((method, params))
                c.start()
                self.deliver_racing_a_stop(c, script)
                self.assertTrue(wait_for(lambda: c.state == "failed"))
                (failed,) = [p for m, p in seen if m == codex.FAILED]
                (ev,) = codex.room_events("x1", codex.FAILED, failed, 5)
                recent = ev["meta"]["recent"]
                self.assertTrue(0 < len(recent) <= codex.RECENT_KEPT)
                self.assertTrue(all(set(r) <= keys for r in recent), recent)
                self.assertEqual((recent[-1]["method"], recent[-1]["status"]), ("thread/status/changed", "systemError"))
                self.assertIn("Recent:", ev["body"])
                for text in ("model not available", "Incorrect API key", "unexpected status 401"):
                    self.assertNotIn(text, json.dumps(recent))
                if script == "AUTH_401":
                    errors = [r for r in recent if r["method"] == "error"]
                    self.assertEqual([r["will_retry"] for r in errors], [True, True, False])
                    self.assertEqual({r["error_info"] for r in errors}, {"unauthorized"})
                    self.assertIn(("turn/completed", "failed"),
                                  [(r["method"], r.get("turn_status")) for r in recent])

    def test_the_ring_is_bounded_skips_streams_and_survives_odd_shapes(self):
        c = self.chair()
        for i in range(50):
            c._remember("item/started", {"turnId": f"t{i}"})
        c._remember("item/agentMessage/delta", {"delta": "secret words"})
        c._remember("mcpServer/startupStatus/updated", {"status": "ready"})        # a string status, not a {type}
        c._remember("error", {"error": "plain text, not an object"})
        c._remember("turn/completed", {"turn": {"id": "t9", "status": "failed", "error": {"codexErrorInfo": {"httpConnectionFailed": {"x": 1}}}}})
        recent = list(c._recent)
        self.assertEqual(len(recent), codex.RECENT_KEPT)
        self.assertNotIn("delta", json.dumps(recent).lower())
        self.assertEqual((recent[-1]["turn_status"], recent[-1]["error_info"]), ("failed", "httpConnectionFailed"))
        self.assertEqual(recent[-3]["status"], "ready")

    def test_a_failure_that_is_not_a_system_error_carries_no_ring(self):
        seen = []
        c = self.chair()
        c.on_event = lambda chair, method, params: seen.append((method, params))
        c.start()
        self.deliver_racing_a_stop(c, "BREACH")
        self.assertTrue(wait_for(lambda: c.state == "failed"))
        (failed,) = [p for m, p in seen if m == codex.FAILED]
        self.assertNotIn("recent", failed)
        (ev,) = codex.room_events("x1", codex.FAILED, failed, 5)
        self.assertNotIn("recent", ev["meta"])
        self.assertNotIn("Recent:", ev["body"])

    # ---- oc#244 (b): a bare systemError after a retried stream drop is survived, with one retry -------------------------
    def drop_chair(self):
        seen = []
        c = self.chair()
        c.on_event = lambda chair, method, params: seen.append((method, params))
        c.start()
        return c, seen

    def steps(self, seen):
        return [e["meta"]["step"] for m, p in seen if m in (codex.DEGRADED, codex.RECOVERED)
                for e in codex.room_events("x1", m, p)]

    def settled(self, c):
        self.assertTrue(wait_for(lambda: c.degraded and c.state == "idle" and c.turn_id is None), f"state {c.state}")

    def test_a_stream_drop_burst_then_system_error_is_survived_and_one_retry_recovers(self):
        c, seen = self.drop_chair()
        c.deliver("DROP_ONCE")
        self.settled(c)                                          # idle and no turn: the Waker's next pass can wake it
        self.assertNotIn(codex.FAILED, [m for m, _ in seen])
        (row,) = [e for m, p in seen if m == codex.DEGRADED for e in codex.room_events("x1", m, p)]
        self.assertEqual((row["to"], row["kind"], row["meta"]["step"]), (["@OC"], "say", "survived"))
        self.assertIn("error_info=responseStreamDisconnected", row["body"])
        c.deliver("DROP_ONCE")                                   # the wake after it: the same thread, which now works
        self.assertTrue(wait_for(lambda: c.degraded is None and c.state == "idle"), f"state {c.state}")
        self.assertEqual((self.steps(seen), c.thread_id), (["survived", "recovered"], "thr-1"))
        self.assertEqual([r["request"] for r in self.records() if r.get("request") == "thread/start"], ["thread/start"])

    def test_the_timer_firing_with_the_turn_still_running_fails_the_chair_and_never_marks_it_done(self):
        """REV room:275483: a timeout is not terminal evidence. The turn never completed and the thread never went idle, so it
        may still be running: the chair fails loudly (no survived row, no retry, no second turn on top of it)."""
        c, seen = self.drop_chair()
        with mock.patch.object(codex, "SETTLE_S", 0.3):
            c.deliver("DROP_ONCE_NOIDLE")
            self.assertTrue(wait_for(lambda: c._episode is not None))
            self.assertEqual(c.state, "busy")                    # not idle while waiting: no wake lands, and it stays live
            self.assertTrue(wait_for(lambda: c.state == "failed"), f"state {c.state}")
        self.assertIn("neither completed nor went idle", c.failure)
        self.assertEqual((c.degraded, self.steps(seen)), (None, []))
        self.assertEqual(len([1 for m, _ in seen if m == codex.FAILED]), 1)

    def test_the_timer_firing_with_no_turn_in_flight_still_settles_as_survived(self):
        c = self.chair()
        c.state = "busy"                                         # live: an unstarted chair is "gone", and a dead one settles nothing
        c._episode = {"turn": None}                              # a systemError that arrived between turns: nothing could still run
        c._settle(timed_out=True)
        self.assertEqual((c.state, c.degraded["attempt"]), ("idle", None))

    def test_a_failed_retry_fails_the_chair_loudly_and_starts_no_fresh_thread(self):
        """REV room:275565: rung 2 is gone. The one retry on the same thread drops again: the chair fails (one FAILED row), and
        no thread/start follows, because a bare new thread would pass for a booted chair with no ignition, canon or role."""
        c, seen = self.drop_chair()
        c.deliver("DROP_ALWAYS")
        self.settled(c)
        c.deliver("DROP_ALWAYS")                                 # the retry on thr-1 drops again
        self.assertTrue(wait_for(lambda: c.state == "failed"), f"state {c.state}")
        self.assertIn("recovery failed", c.failure)
        self.assertEqual(self.steps(seen), ["survived"])
        self.assertEqual(len([1 for m, _ in seen if m == codex.FAILED]), 1)
        self.assertEqual(self.threads, ["thr-1"])
        self.assertEqual([r["request"] for r in self.records() if r.get("request") == "thread/start"], ["thread/start"])

    # The 429 the vendor gives after its own retries, in the shape qc_a's drops carried (room:688989, 690079).
    RATE_LIMITED = {"responseTooManyFailedAttempts": {"httpStatusCode": 429}}

    def capacity_signals(self, c, turn, error_first=False, info="serverOverloaded"):
        signals = [("thread/status/changed", {"status": {"type": "systemError"}}),
                   ("error", {"turnId": turn, "willRetry": False,
                              "error": {"codexErrorInfo": info, "message": "Selected model is at capacity."}})]
        for method, params in reversed(signals) if error_first else signals:
            c._notify(method, params)

    def test_capacity_waits_for_terminal_evidence_then_one_new_wake_recovers_on_the_same_thread(self):
        for error_first in (False, True):
            for terminal in ("completed", "idle"):
                with self.subTest(error_first=error_first, terminal=terminal):
                    prior_threads, record_cursor = list(self.threads), len(self.records())
                    c, seen = self.drop_chair()
                    with mock.patch.object(c.rpc, "request", return_value={"turn": {"id": "capacity-turn"}}) as request:
                        c.deliver("original input")
                        self.capacity_signals(c, "capacity-turn", error_first)
                        self.assertEqual((c.state, c.turn_id, c.degraded), ("busy", "capacity-turn", None))
                        self.assertIsNone(c.rpc.proc.poll())
                        self.assertEqual(request.call_count, 1)
                        if terminal == "completed":
                            c._notify("turn/completed", {"turn": {"id": "capacity-turn", "status": "failed",
                                                                  "error": {"codexErrorInfo": "serverOverloaded"}}})
                        else:
                            c._notify("thread/status/changed", {"status": {"type": "idle"}})
                        self.settled(c)
                        self.assertEqual(request.call_count, 1)
                    (row,) = [e for m, p in seen if m == codex.DEGRADED for e in codex.room_events("x1", m, p)]
                    self.assertEqual((row["to"], row["kind"]), (["@OC"], "say"))
                    self.assertIn("a vendor error", row["body"])
                    self.assertIn("error_info=serverOverloaded", row["body"])
                    self.assertNotIn(codex.FAILED, [m for m, _ in seen])
                    self.run_turn(c, "new wake")
                    self.assertEqual((self.steps(seen), c.thread_id, self.threads),
                                     (["survived", "recovered"], "thr-1", prior_threads + ["thr-1"]))
                    inputs = [r["params"]["input"] for r in self.records()[record_cursor:] if r.get("request") == "turn/start"]
                    self.assertEqual(inputs, [[{"type": "text", "text": "new wake", "text_elements": []}]])
                    c.stop()

    def test_capacity_without_completion_or_idle_times_out_without_retry(self):
        c, seen = self.drop_chair()
        with mock.patch.object(codex, "SETTLE_S", 0.3):
            with mock.patch.object(c.rpc, "request", return_value={"turn": {"id": "capacity-live"}}) as request:
                c.deliver("original input")
                self.capacity_signals(c, "capacity-live")
                self.assertEqual(c.state, "busy")
                self.assertTrue(wait_for(lambda: c.state == "failed"))
                self.assertEqual(request.call_count, 1)
        self.assertIn("neither completed nor went idle", c.failure)
        self.assertEqual((c.degraded, self.steps(seen)), (None, []))
        self.assertNotIn("capacity-live", c._done)
        self.assertTrue(wait_for(lambda: c.rpc.proc.poll() is not None))

    def test_a_second_capacity_failure_is_final_with_no_fresh_thread_or_input_replay(self):
        c, seen = self.drop_chair()
        with mock.patch.object(c.rpc, "request", side_effect=[{"turn": {"id": "capacity-first"}},
                                                            {"turn": {"id": "capacity-retry"}}]) as request:
            c.deliver("original input")
            self.capacity_signals(c, "capacity-first")
            c._notify("turn/completed", {"turn": {"id": "capacity-first", "status": "failed"}})
            self.settled(c)
            c.deliver("next wake")
            self.capacity_signals(c, "capacity-retry")
            self.assertEqual([call.args for call in request.call_args_list],
                             [("turn/start", {"threadId": "thr-1", "input": [{"type": "text", "text": "original input", "text_elements": []}],
                                              "approvalsReviewer": "user"}),
                              ("turn/start", {"threadId": "thr-1", "input": [{"type": "text", "text": "next wake", "text_elements": []}],
                                              "approvalsReviewer": "user"})])
        self.assertTrue(c.dead)
        self.assertIn("recovery failed", c.failure)
        self.assertEqual((self.steps(seen), self.threads), (["survived"], ["thr-1"]))
        self.assertEqual(len([1 for m, _ in seen if m == codex.FAILED]), 1)
        self.assertTrue(wait_for(lambda: c.rpc.proc.poll() is not None))

    def test_a_rate_limit_degrades_the_chair_and_one_new_wake_recovers_on_the_same_thread(self):
        prior_threads = list(self.threads)
        c, seen = self.drop_chair()
        with mock.patch.object(c.rpc, "request", return_value={"turn": {"id": "limit-turn"}}):
            c.deliver("original input")
            self.capacity_signals(c, "limit-turn", info=self.RATE_LIMITED)
            self.assertEqual((c.state, c.degraded), ("busy", None))          # waiting for terminal evidence, still live
            c._notify("turn/completed", {"turn": {"id": "limit-turn", "status": "failed"}})
            self.settled(c)
        (row,) = [e for m, p in seen if m == codex.DEGRADED for e in codex.room_events("x1", m, p)]
        self.assertIn("error_info=responseTooManyFailedAttempts", row["body"])
        self.assertNotIn(codex.FAILED, [m for m, _ in seen])
        self.run_turn(c, "new wake")
        self.assertEqual((self.steps(seen), c.thread_id, self.threads), (["survived", "recovered"], "thr-1", prior_threads + ["thr-1"]))

    def test_a_second_rate_limit_on_the_one_retry_is_final_with_no_fresh_thread_or_replay(self):
        c, seen = self.drop_chair()
        with mock.patch.object(c.rpc, "request", side_effect=[{"turn": {"id": "limit-first"}},
                                                            {"turn": {"id": "limit-retry"}}]) as request:
            c.deliver("original input")
            self.capacity_signals(c, "limit-first", info=self.RATE_LIMITED)
            c._notify("turn/completed", {"turn": {"id": "limit-first", "status": "failed"}})
            self.settled(c)
            c.deliver("next wake")
            self.capacity_signals(c, "limit-retry", info=self.RATE_LIMITED)
            self.assertEqual([call.args[1]["input"][0]["text"] for call in request.call_args_list], ["original input", "next wake"])
        self.assertTrue(c.dead)
        self.assertIn("recovery failed", c.failure)
        self.assertEqual((self.steps(seen), self.threads), (["survived"], ["thr-1"]))
        self.assertEqual(len([1 for m, _ in seen if m == codex.FAILED]), 1)

    def test_a_rate_limit_whose_turn_never_settles_times_out_without_retry(self):
        c, seen = self.drop_chair()
        with mock.patch.object(codex, "SETTLE_S", 0.3):
            with mock.patch.object(c.rpc, "request", return_value={"turn": {"id": "limit-live"}}) as request:
                c.deliver("original input")
                self.capacity_signals(c, "limit-live", info=self.RATE_LIMITED)
                self.assertTrue(wait_for(lambda: c.state == "failed"))
                self.assertEqual(request.call_count, 1)
        self.assertIn("neither completed nor went idle", c.failure)
        self.assertEqual((c.degraded, self.steps(seen)), (None, []))

    def test_routing_discovery_error_during_system_error_still_fails(self):
        c, seen = self.drop_chair()
        with mock.patch.object(c.rpc, "request", return_value={"turn": {"id": "routing-turn"}}):
            c.deliver("original input")
        c._notify("thread/status/changed", {"status": {"type": "systemError"}})
        c._notify("error", {"turnId": "routing-turn", "willRetry": False,
                            "error": {"codexErrorInfo": "other",
                                      "message": "selected workspace missing from routing discovery"}})
        self.assertTrue(c.dead)
        self.assertIn("vendor error other, not retried", c.failure)
        self.assertEqual(self.steps(seen), [])
        self.assertTrue(wait_for(lambda: c.rpc.proc.poll() is not None))

    def test_only_exact_capacity_or_retried_stream_errors_leave_system_error_survivable(self):
        c = self.chair()
        net = {"error": {"codexErrorInfo": "responseStreamDisconnected"}, "willRetry": True}
        c._on_error(net)
        self.assertIsNone(c._fatal)
        for will_retry in (False, True):
            for info in ("serverOverloaded", self.RATE_LIMITED):
                c._on_error({"error": {"codexErrorInfo": info}, "willRetry": will_retry})
                self.assertIsNone(c._fatal)
        for odd in (dict(net, willRetry=False), {"error": {"codexErrorInfo": {"responseTooManyFailed": {}}}, "willRetry": False},
                    {"error": {"codexErrorInfo": "response_too_many_failed_attempts"}, "willRetry": False}, {"error": {"codexErrorInfo": "unauthorized"}, "willRetry": True},
                    {"error": {"codexErrorInfo": "unauthorized"}, "willRetry": False},
                    {"error": {"codexErrorInfo": "server_overloaded"}, "willRetry": True},
                    {"error": {"codexErrorInfo": "httpConnectionFailed"}, "willRetry": True},
                    {"error": {"message": "Selected model is at capacity."}, "willRetry": False},
                    {"error": {"message": "no info"}, "willRetry": True}, {"error": "text", "willRetry": True}):
            with self.subTest(odd=odd):
                c._fatal = None
                c._on_error(odd)
                self.assertIsNotNone(c._fatal)

    def test_state_is_the_vendor_s_word(self):
        c = self.chair()
        c.start()
        c.deliver("hello")
        self.assertTrue(wait_for(lambda: "thread/status/changed" in self.events))
        self.assertTrue(wait_for(lambda: c.state == "idle" and c.turn_id is None))
        self.assertIn("turn/completed", self.events)

    def test_steer_and_interrupt_name_the_running_turn(self):
        c = self.chair()
        c.start()
        with self.assertRaises(codex.CodexError):
            c.steer("x")                                       # nothing running
        c.turn_id = "turn-7"
        c.steer("instead, stop")
        c.interrupt()
        reqs = {r["request"]: r["params"] for r in self.records() if r.get("request") in ("turn/steer", "turn/interrupt")}
        self.assertEqual(reqs["turn/steer"]["expectedTurnId"], "turn-7")
        self.assertEqual(reqs["turn/interrupt"]["turnId"], "turn-7")

    def test_a_gone_chair_refuses_to_deliver(self):
        c = self.chair()
        c.start()
        c.stop()
        with self.assertRaises(codex.CodexError):
            c.deliver("x")

    def test_unanswered_turn_start_fails_the_chair_without_retry(self):
        c = self.chair()
        c.start()
        with mock.patch.object(c.rpc, "request", side_effect=codex.NoReply("turn/start", 30)) as request:
            with self.assertRaises(codex.NoReply):
                c.deliver("wake")
        self.assertEqual(request.call_count, 1)
        self.assertTrue(c.dead)
        self.assertIn("turn/start unanswered", c.failure)
        self.assertIn("30s", c.failure)
        self.assertEqual(self.events.count(codex.FAILED), 1)

    def test_turn_start_waits_the_start_timeout_not_the_rpc_timeout(self):
        """P23-235: two idle Stew deaths were turn/start unanswered at 30 s; it now gets START_TIMEOUT_S (120)."""
        c = self.chair()
        c.start()
        with mock.patch.object(c.rpc, "request", return_value={"turn": {"id": "t-1"}}) as request:
            c.deliver("wake")
        self.assertEqual(request.call_args.args[0], "turn/start")
        self.assertEqual(request.call_args.kwargs["timeout"], codex.START_TIMEOUT_S)
        self.assertEqual(codex.START_TIMEOUT_S, 120)

    def test_a_slow_turn_start_reply_inside_the_new_wait_keeps_the_app_server(self):
        """Scaled: the old 30 s wait (Rpc.request's default) is patched to 1 s, START_TIMEOUT_S to 10 s. A reply 2 s late is
        answered under the new wait and was the old failure; the same reply under a 1 s START_TIMEOUT_S is the failure control."""
        c = self.chair(FAKE_DELAY="turn/start:2")
        c.start()
        with mock.patch.object(codex.Rpc.request, "__defaults__", (1,)), mock.patch.object(codex, "START_TIMEOUT_S", 10):
            turn = c.deliver("wake")
        self.assertTrue(turn)
        self.assertFalse(c.dead)
        self.assertIsNone(c.rpc.proc.poll())
        self.assertEqual(self.events.count(codex.FAILED), 0)
        slow = self.chair(FAKE_DELAY="turn/start:2")
        slow.start()
        with mock.patch.object(codex, "START_TIMEOUT_S", 1), self.assertRaises(codex.NoReply):
            slow.deliver("wake")
        self.assertTrue(slow.dead)


class ReviewAmendments(ChairRig):
    """cxc's Lane H review (`from_cxc_to_oc_19.md`) and oc `_270`, as ruled in oc `_264`/`_270`. Each asserts
    the reason, not only the outcome."""

    def declined(self):
        return [p for m, p in self.notified if m == codex.DECLINED]

    def chair(self, **env):
        c = super().chair(**env)
        self.notified = []
        c.on_event = lambda chair, method, params: (self.events.append(method), self.notified.append((method, params)))
        return c

    def test_the_room_s_own_tool_call_is_approved_and_another_server_s_is_declined_in_the_log(self):
        """oc `_270`: x1's mcp__room__inbox was rejected client-side with no room event."""
        c = self.chair()
        c.start()
        self.run_turn(c, "ELICIT_ROOM")
        self.assertEqual(self.replies_to("mcpServer/elicitation/request")[-1]["action"], "accept")
        self.assertEqual(self.declined(), [])
        self.run_turn(c, "ELICIT_OTHER")
        self.assertEqual(self.replies_to("mcpServer/elicitation/request")[-1]["action"], "decline")
        self.assertEqual(self.declined()[-1]["method"], "mcpServer/elicitation/request")
        self.assertIn("'railway'", self.declined()[-1]["why"])
        self.assertIn(("-c", 'mcp_servers.room.default_tools_approval_mode="approve"'),
                      list(zip(codex.launch_argv(), codex.launch_argv()[1:])))

    def test_an_unserved_request_is_never_silent(self):
        c = self.chair()
        c.start()
        self.run_turn(c, "UNKNOWN_REQ")
        self.assertEqual(self.declined()[-1]["method"], "attestation/generate")
        ev = codex.room_events("x1", codex.DECLINED, self.declined()[-1])[0]
        self.assertEqual((ev["kind"], ev["meta"]["event"]), ("system", "declined"))
        self.assertIn("attestation/generate", ev["body"])

    def test_a_legacy_approval_is_a_manifest_breach(self):
        """Amendment 1: 0 of 2 fired, and they answer in another shape; a breach, not a mapping."""
        c = self.chair()
        c.start()
        self.deliver_racing_a_stop(c, "LEGACY")
        self.assertTrue(wait_for(lambda: c.state == "failed"))
        self.assertIn("execCommandApproval", c.failure)
        self.assertIn("manifest breach", self.declined()[-1]["why"])
        self.assertNotIn("execCommandApproval", codex.APPROVALS)

    def test_a_wait_is_named_and_is_never_idle(self):
        """Amendment 2: waitingOnApproval and waitingOnUserInput were collapsed to busy."""
        import threading as th
        for script, word in (("WAIT_APPROVAL", "waiting-approval"), ("WAIT_INPUT", "waiting-input")):
            with self.subTest(script=script):
                c = self.chair()
                c.start()
                gate, seen = th.Event(), []
                def judge(*a, c=c, **kw):
                    seen.append(c.state)
                    gate.wait(5)
                    return {"decision": "deny", "rung": "L1"}
                c.judge = judge
                c.deliver(script)
                self.assertTrue(wait_for(lambda: seen))
                self.assertEqual(seen[0], word)
                a = codex.Fleet(("x1",), None, None).adapter("x1")
                self.assertEqual(a.state(c), word)
                gate.set()
                self.assertTrue(wait_for(lambda: c.state == "idle"))
                c.stop()

    def test_stop_closes_all_three_pipes(self):
        """Amendment 3: only stdin was closed, and every other pipe warned at exit."""
        c = self.chair()
        c.start()
        proc = c.rpc.proc
        c.stop()
        self.assertTrue(proc.stdin.closed and proc.stdout.closed and proc.stderr.closed)

    def test_the_shim_variables_are_in_the_launch_env_by_value_and_in_argv_by_name_only(self):
        """S3b: the app-server is started with the four variables the room's stdio shim forwards (env_vars names them); the token
        value appears in the env and nowhere in argv. Fake values; the launch is stopped at popen."""
        seen = {}
        def capture(argv, **kw):
            seen.update(argv=argv, env=kw["env"])
            raise OSError("stop here")
        c = codex.CodexChair("x1", self.dir, "http://127.0.0.1:8787/mcp", "tok-FAKE-1", self.judge, popen=capture, validate=False, env=self.env)
        with self.assertRaises(codex.CodexError):
            c.start()
        for name, want in (("ROOM_URL", "http://127.0.0.1:8787"), ("ROOM_ID", codex.config.PROJECT), ("ROOM_CHAIR", "x1"),
                           ("ROOM_CHAIR_TOKEN", "tok-FAKE-1")):
            self.assertEqual(seen["env"].get(name), want, name)
        self.assertFalse(any("tok-FAKE-1" in a for a in seen["argv"]))
        self.assertEqual(sorted(codex.CHAIR_MCP_VARS), sorted(["ROOM_URL", "ROOM_ID", "ROOM_CHAIR", "ROOM_CHAIR_TOKEN"]))

    def test_a_startup_failure_of_any_kind_fails_the_chair_and_stops_it(self):
        """Amendment 4: an OSError or TimeoutExpired left the chair `starting` with its child alive."""
        def raising(argv, **kw):
            raise OSError("the system cannot find the file specified")
        c = codex.CodexChair("x1", self.dir, "u", "t", self.judge, popen=raising, validate=False, env=self.env)
        with self.assertRaises(codex.CodexError) as cm:
            c.start()
        self.assertIn("OSError while starting", str(cm.exception))
        self.assertEqual(c.state, "failed")
        from unittest import mock
        timeout = subprocess.TimeoutExpired(["codex", "app-server", "generate-json-schema"], 120)
        with mock.patch.object(codex, "check_binary", lambda m: None), \
             mock.patch.object(codex, "check_schema", mock.Mock(side_effect=timeout)):
            c = codex.CodexChair("x1", self.dir, "u", "t", self.judge, popen=self.popen, validate=True, env=self.env)
            with self.assertRaises(codex.CodexError) as cm:
                c.start()
        self.assertIn("TimeoutExpired while starting", str(cm.exception))
        self.assertEqual(c.state, "failed")

    # ---- oc#248: a user mcp_servers.room table is refused before any app-server starts ---------------------------------
    def home_with(self, text):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        if text is not None:
            with open(os.path.join(d.name, "config.toml"), "w", encoding="utf-8") as fh:
                fh.write(text)
        return {"CODEX_HOME": d.name}, os.path.join(d.name, "config.toml")

    def test_a_user_room_table_is_refused_by_name_and_path_quoted_or_not(self):
        stdio = "[mcp_servers.room]\ncommand = 'python'\nargs = ['-m', 'room.guest']\n"
        for text in (stdio, stdio.replace("mcp_servers.room", 'mcp_servers."room"'),
                     "mcp_servers = { room = { command = 'python' } }\n"):
            with self.subTest(text=text):
                env, path = self.home_with(text)
                with self.assertRaises(codex.CodexError) as cm:
                    codex.check_user_config(env)
                self.assertIn(path, str(cm.exception))
                self.assertIn("room_guest", str(cm.exception))

    def test_no_room_table_passes_the_preflight_absent_file_included(self):
        env, _ = self.home_with("[mcp_servers.room_guest]\ncommand = 'python'\n[mcp_servers.railway]\ncommand = 'railway'\n")
        self.assertEqual(codex.check_user_config(env), (frozenset({"room_guest", "railway"}), []))   # no `-m room.guest` args
        self.assertEqual(codex.check_user_config(self.home_with(None)[0]), (frozenset(), []))      # no config.toml at all
        with self.assertRaises(codex.CodexError) as cm:                              # a file it cannot parse is refused loudly
            codex.check_user_config(self.home_with("[mcp_servers\n")[0])
        self.assertIn("cannot be checked", str(cm.exception))

    # ---- oc#299: the user's guest connectors, whatever they are called, are disabled for the chair, never in the file --------
    GUESTS = ("[mcp_servers.alpha]\ncommand = 'python'\nargs = ['-m', 'room.guest', 'a']\n[mcp_servers.alpha.env]\nROOM_ID = 'r1'\n"
              "[mcp_servers.beta]\ncommand = 'python'\nargs = ['-m', 'room.guest', 'b']\n[mcp_servers.beta.env]\nROOM_ID = 'r2'\n")

    def test_every_guest_connector_is_found_by_its_args_and_disabled_in_the_launch(self):
        env, path = self.home_with(self.GUESTS + "[mcp_servers.room_guest]\ncommand = 'python'\nargs = ['-m', 'room.guest', 'c']\n")
        before = pathlib.Path(path).read_bytes()
        present, guests = codex.check_user_config(env)
        self.assertEqual(guests, ["alpha", "beta", "room_guest"])
        argv = codex.launch_argv(present=present, guests=guests)
        for name in guests:
            self.assertEqual(argv.count(f"mcp_servers.{name}.enabled=false"), 1, name)       # a guest is deduped with the extras
        self.assertEqual(pathlib.Path(path).read_bytes(), before)                               # the user's file is never changed

    def test_an_unrelated_server_is_not_a_guest_but_the_launch_still_disables_it(self):
        env, _ = self.home_with(self.GUESTS + "[mcp_servers.newsrv]\ncommand = 'python'\nargs = ['-m', 'room', 'guest']\n"
                                "[mcp_servers.tail]\ncommand = 'python'\nargs = ['room.guest', '-m']\n")
        present, guests = codex.check_user_config(env)
        self.assertEqual(guests, ["alpha", "beta"])                    # not substring, not reversed, not by name
        self.assertTrue({"newsrv", "tail"} <= present)
        argv = codex.launch_argv(present=present, guests=guests)
        for name in ("newsrv", "tail"):
            self.assertIn(f"mcp_servers.{name}.enabled=false", argv)       # the allowlist: any bare-key server the file defines
        # the effective-config gate that refuses an enabled extra is unchanged: test_the_config_gate_alone_refuses_an_extra_...

    def test_only_a_server_the_file_defines_is_disabled_by_the_launch(self):
        """Measured on codex-cli 0.160.1: a bare `-c mcp_servers.<absent>.enabled=false` builds a transport-less table and the
        app-server exits "invalid transport" naming another table, so no chair starts."""
        flag = "mcp_servers.{}.enabled=false".format
        argv = codex.launch_argv(present=frozenset({"node_repl", "railway", "alpha"}), guests=["alpha", "beta"])
        self.assertIn(flag("node_repl"), argv)
        self.assertIn(flag("railway"), argv)
        self.assertIn(flag("alpha"), argv)
        self.assertNotIn(flag("room_guest"), argv)                       # absent from the file
        self.assertNotIn(flag("beta"), argv)                             # a guest name not in `present` (never happens from the file)
        none = codex.launch_argv(present=frozenset())
        self.assertFalse([a for a in none if a.endswith(".enabled=false")])
        every = codex.launch_argv()                                 # no file read: nothing disabled, the gate refuses an extra
        self.assertFalse([a for a in every if a.endswith(".enabled=false")])
        mixed = codex.launch_argv(present=frozenset({"room", "tsar", "perplexity-computer", "a.b"}))
        self.assertEqual([a for a in mixed if a.endswith(".enabled=false")], [flag("perplexity-computer")])   # needed and non-bare names skipped

    def test_a_guest_name_the_launch_cannot_disable_is_refused_by_name(self):
        """Measured: codex splits a quoted `-c` key at its dot (`mcp_servers."a.b"` -> table `"a`), so a dotted or otherwise
        non-bare guest name cannot be disabled per chair."""
        for name in ("a.b", "c d"):
            with self.subTest(name=name):
                env, path = self.home_with(f"[mcp_servers.'{name}']\ncommand = 'python'\nargs = ['-m', 'room.guest', 'x']\n")
                with self.assertRaises(codex.CodexError) as cm:
                    codex.check_user_config(env)
                self.assertIn(repr(name), str(cm.exception))
                self.assertIn(path, str(cm.exception))

    def test_a_guest_on_a_name_the_chair_needs_is_refused_by_name(self):
        for name in ("tsar",):
            with self.subTest(name=name):
                env, path = self.home_with(f"[mcp_servers.{name}]\ncommand = 'python'\nargs = ['-m', 'room.guest', 'g']\n")
                with self.assertRaises(codex.CodexError) as cm:
                    codex.check_user_config(env)
                self.assertIn(name, str(cm.exception))
                self.assertIn(path, str(cm.exception))

    def test_the_started_chair_launches_with_the_guests_it_read(self):
        env, _ = self.home_with(self.GUESTS)
        c = self.chair(**env)
        c.start()
        self.assertEqual(c.guests, ["alpha", "beta"])                  # the argv itself is pinned above; the live check is owed
        c.stop()

    def test_start_refuses_the_conflicting_config_before_any_app_server_is_spawned_validated_or_not(self):
        """REV room:276004: the fleet constructs every chair with validate=False, so the check must not hang off validate."""
        env, _ = self.home_with("[mcp_servers.room]\ncommand = 'python'\n")
        for validate in (False, True):
            with self.subTest(validate=validate):
                spawned = mock.Mock(side_effect=AssertionError("an app-server was spawned"))
                with mock.patch.object(codex, "check_binary", lambda m: None), \
                     mock.patch.object(codex, "check_schema", lambda m: None):
                    c = codex.CodexChair("x1", self.dir, "u", "t", self.judge, popen=spawned, validate=validate,
                                         env=dict(self.env, **env))
                    with self.assertRaises(codex.CodexError):
                        c.start()
                self.assertEqual((c.state, spawned.call_count), ("failed", 0))

    def test_the_launch_reads_the_owners_agents_md_and_skills_and_keeps_codex_s_base(self):
        """oc room:4918 (owner room:4929): the AGENTS.md chain and the skill catalog load, so nothing on the launch
        caps them. oc `_287`: Codex's own base instructions stay, so nothing on the launch replaces them."""
        argv = codex.launch_argv()
        self.assertFalse(any(k in a for a in argv for k in ("project_doc_max_bytes", "skills.max_context_tokens")))
        self.assertFalse(any(k in a for a in argv for k in ("model_instructions_file", "base_instructions",
                                                              "developer_instructions")))
        for var in ("CODEX_HOME", "USERPROFILE", "HOME"):
            self.assertFalse(any(var in a for a in argv))                          # no home swap (deferred)

    def test_the_room_s_text_is_appended_on_start_and_resume(self):
        """oc `_287` #1 and #4: the room's common text rides as developerInstructions, never baseInstructions,
        and still carries the parity probe's sentinel."""
        text = codex.room_instructions()
        self.assertIn("TSAR_CLEAN_INSTRUCTIONS_SENTINEL_7F3A", text)
        self.assertIn("mcp__room__inbox", text)
        c = self.chair()
        c.start()
        c.stop()
        c.start("thr-1")
        sent = [r["params"] for r in self.records() if r.get("request") in ("thread/start", "thread/resume")]
        self.assertEqual(len(sent), 2)
        for params in sent:
            self.assertEqual(params.get("developerInstructions"), text)
            self.assertNotIn("baseInstructions", params)

    def test_the_rollout_is_the_app_server_s_own_thread_path(self):
        """oc `_287` #5 / cc2 `_117`: the tile reads the rollout the app-server names, on start and on resume."""
        c = self.chair()
        c.start()
        self.assertEqual(c.rollout, "C:/fake/sessions/rollout-thr-1.jsonl")
        c.stop()
        c.start("thr-7")
        self.assertEqual(c.rollout, "C:/fake/sessions/rollout-thr-7.jsonl")

    def test_a_turn_the_room_started_is_not_idle_before_the_vendor_says_active(self):
        """The vendor's `active` can come after turn/start returns: a wake must not land on the open turn."""
        c = self.chair()
        c.start()
        a = codex.Fleet(("x1",), None, None).adapter("x1")
        self.assertEqual(a.state(c), "idle")
        c._running("turn-x")
        self.assertEqual(c.state, "idle")                  # the vendor's word
        self.assertEqual(a.state(c), "busy")                # the room's one word
        c._on_turn_completed({"turn": {"id": "turn-x"}})
        self.assertEqual(a.state(c), "idle")
        c._running("turn-x")                               # a late start reply for a finished turn
        self.assertEqual(a.state(c), "idle")

    def test_a_failed_room_tool_call_is_in_the_log(self):
        """cc2 `_109`: a rejected MCP call was only in Codex's own rollout."""
        ev = codex.room_events("x1", "item/completed", {"turnId": "t", "item": {
            "type": "mcpToolCall", "id": "exec-1", "server": "room", "tool": "inbox", "status": "failed",
            "error": {"message": "user rejected MCP tool call"}}})[0]
        self.assertEqual(ev["body"], "room.inbox failed: user rejected MCP tool call")
        self.assertEqual(ev["meta"]["status"], "failed")


class Mediation(ChairRig):
    """oc `_316`: row 7's patch was allowed at L1 with no room event. Every approval the room answers for a
    Codex chair, allow at L1 included, is in the log with its kind, targets, rung and verdict."""

    def chair(self, **env):
        c = super().chair(**env)
        self.mediated = []
        c.on_event = lambda chair, method, params: self.mediated.append(params) if method == codex.MEDIATED else None
        return c

    def one(self, script, answer):
        self.answer = answer
        c = self.chair()
        c.start()
        self.run_turn(c, script)
        self.assertEqual(len(self.mediated), 1, self.mediated)
        return self.mediated[0], codex.room_events("x1", codex.MEDIATED, self.mediated[0])[0]

    def test_an_l1_allow_of_a_patch_is_in_the_log(self):
        path = str(self.dir / "in_tree.txt")
        params, ev = self.one(f"PATCH:{path}", {"decision": "allow", "rung": "L1", "reason": "in tree"})
        self.assertEqual((params["kind"], params["decision"], params["targets"], params["rungs"]),
                         ("write", "accept", [path], ["L1"]))
        self.assertEqual((ev["kind"], ev["frm"], ev["to"], ev["meta"]["event"]), ("system", "x1", ["x1"], "mediated"))
        self.assertEqual((ev["meta"]["decision"], ev["meta"]["rungs"], ev["meta"]["item_id"]), ("accept", ["L1"], "patch-1"))
        self.assertIn(path, ev["body"])
        self.assertIn("accept at L1", ev["body"])

    def test_a_shell_decline_at_any_rung_is_in_the_log(self):
        params, ev = self.one("SHELL:git push origin main", {"decision": "deny", "rung": "L4", "reason": "no DESK"})
        self.assertEqual((params["kind"], params["decision"], params["targets"], params["rungs"]),
                         ("shell", "decline", ["git push origin main"], ["L4"]))
        self.assertIn("decline at L4", ev["body"])

    def test_the_adapter_s_own_decline_and_a_failed_ladder_are_in_the_log(self):
        params, ev = self.one("PATCH_UNSEEN", "allow")
        self.assertEqual((params["decision"], params["targets"], params["rungs"]), ("decline", [], ["adapter"]))
        self.assertIn("nothing it could judge", ev["body"])
        params, _ = self.one("SHELL:ls", RuntimeError("ladder down"))
        self.assertEqual((params["decision"], params["rungs"]), ("decline", ["error: RuntimeError"]))

    def test_logging_changes_no_decision(self):
        """oc `_317`: logging only. The reply to the app-server is the ladder's decision."""
        params, _ = self.one("SHELL:git status", {"decision": "allow", "rung": "L1"})
        self.assertEqual((params["decision"], params["rungs"]), ("accept", ["L1"]))
        self.assertEqual(self.replies_to("item/commandExecution/requestApproval")[-1], {"decision": "accept"})


class WallabyGate(ChairRig):
    """P6-1 B, B2-direct (cxc2 room:41092, oc g59 41120). On 0.157 a tsar call elicits before it runs, with
    the server typed, the args structured and the tool NAME only in the prose (cc5 39083). The room parses that prose
    with one exact pattern and judges the call as the Claude tool it is. Anything it cannot map is declined, logged and
    never judged: no inferred name, no silent allow."""

    def chair(self, **env):
        c = super().chair(**env)
        self.notified = []
        c.on_event = lambda chair, method, params: (self.events.append(method), self.notified.append((method, params)))
        return c

    def ask(self, c, **o):
        self.run_turn(c, "ELICIT_WALLABY:" + json.dumps(o))
        return self.replies_to("mcpServer/elicitation/request")[-1]["action"]

    def ran(self):
        return [r["ran"] for r in self.records() if "ran" in r]

    def said(self, method):
        return [p for m, p in self.notified if m == method]

    def test_a_known_wallaby_read_is_judged_as_the_claude_tool_and_runs(self):
        c = self.chair()
        c.start()
        self.assertEqual(self.ask(c, tool="fetch", params={"group": "universal", "path": "BOOT.md"}), "accept")
        self.assertEqual(self.asked[-1], ("mcp__tsar__fetch", {"group": "universal", "path": "BOOT.md"}))
        self.assertEqual(self.ran(), ["fetch"])
        m = self.said(codex.MEDIATED)[-1]
        self.assertEqual((m["kind"], m["decision"], m["targets"]), ("wallaby", "accept", ["mcp__tsar__fetch"]))

    def test_a_judge_deny_declines_and_the_call_never_runs(self):
        c = self.chair()
        c.start()
        self.answer = "deny"
        self.assertEqual(self.ask(c, tool="declare", params={"seat": "CC"}), "decline")
        self.assertEqual(self.asked[-1][0], "mcp__tsar__declare")
        self.assertEqual(self.ran(), [])
        self.assertEqual(self.said(codex.MEDIATED)[-1]["decision"], "decline")

    def test_every_request_it_cannot_map_is_declined_unjudged_and_logged(self):
        good = 'Allow the tsar MCP server to run tool "fetch"?'
        cases = {
            "another server in the prose": {"tool": "fetch", "message": good.replace("tsar", "room")},
            "a quote in the name": {"tool": "fetch", "message": good.replace('"fetch"', '"fe"tch"')},
            "a control character": {"tool": "fetch", "message": good.replace("fetch", "fe\u0001tch")},
            "extra wording": {"tool": "fetch", "message": good + " Also rm -rf."},
            "an unknown tool": {"tool": "format_disk"},
            "not a tool call": {"tool": "fetch", "meta": {"codex_approval_kind": "other", "tool_params": {}}},
            "no structured args": {"tool": "fetch", "meta": {"codex_approval_kind": "mcp_tool_call"}},
            "args not an object": {"tool": "fetch", "meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": "x"}},
        }
        c = self.chair()
        c.start()
        for why, o in cases.items():
            with self.subTest(why=why):
                asked, declined = len(self.asked), len(self.said(codex.DECLINED))
                self.assertEqual(self.ask(c, **o), "decline")
                self.assertEqual(len(self.asked), asked, "an unmapped request is never judged")
                self.assertEqual(len(self.said(codex.DECLINED)), declined + 1)
                self.assertEqual(self.said(codex.DECLINED)[-1]["server"], "tsar")
        self.assertEqual(self.ran(), [], "a decline has zero effect")

    def test_the_launch_admits_the_librarian_and_still_stops_a_third_server(self):
        c = self.chair()
        self.assertEqual(c.start(), "thr-1")                  # the fake's config enables tsar now
        for env in ({"FAKE_EXTRA_MCP": "newsrv"}, {"FAKE_LIVE_EXTRA": "sneaky"}):
            with self.subTest(env=env), self.assertRaises(codex.CodexError):
                self.chair(**env).start()


class BrowserGate(ChairRig):
    def chair(self, **env):
        c = super().chair(**env)
        self.notified = []
        c.on_event = lambda chair, method, params: (self.events.append(method), self.notified.append((method, params)))
        return c

    def said(self, method):
        return [params for event, params in self.notified if event == method]

    def ask(self, c, **o):
        self.run_turn(c, "ELICIT_WALLABY:" + json.dumps(dict(o, server="chrome-devtools")))
        return self.replies_to(codex.ELICIT)[-1]["action"]

    def ran(self):
        return [r["ran"] for r in self.records() if r.get("server") == "chrome-devtools" and "ran" in r]

    def test_a_chrome_devtools_call_is_declined_unjudged_as_an_elicitation_from_a_server_that_is_not_the_room(self):
        """D48 slice 2: the route is gone; a call from a stray chrome-devtools server hits the generic decline, never the ladder."""
        c = self.chair()
        c.start()
        for tool, params in (("list_pages", {}), ("take_snapshot", {"pageId": 3}), ("click", {"uid": "4"})):
            with self.subTest(tool=tool):
                self.assertEqual(self.ask(c, tool=tool, params=params), "decline")
        self.assertEqual(self.asked, [])
        self.assertEqual(self.ran(), [])
        self.assertEqual(len(self.said(codex.DECLINED)), 3)
        self.assertTrue(all("'chrome-devtools'" in p["why"] and "not the room" in p["why"] for p in self.said(codex.DECLINED)))

    def test_an_effective_config_that_enables_chrome_devtools_fails_the_exact_server_gate(self):
        c = self.chair()
        c.start()
        features = {**{f: True for f in codex.FEATURES_ON}, **{f: False for f in codex.FEATURES_OFF}}
        servers = {"room": {}, codex.WALLABY: {}}
        c.rpc.request = lambda method, params, s=servers: {"config": {"approvals_reviewer": "user", "features": features, "mcp_servers": s}}
        c._gate_config()                                                                              # the positive control
        servers["chrome-devtools"] = {}
        with self.assertRaisesRegex(codex.CodexError, r"extra \['chrome-devtools'\]"):
            c._gate_config()

    def test_a_missing_wallaby_names_where_to_enable_it(self):
        """cc10#3: the one server the launch doesn't supply is named, with the file that enables it."""
        c = self.chair()
        c.start()
        features = {**{f: True for f in codex.FEATURES_ON}, **{f: False for f in codex.FEATURES_OFF}}
        for servers, want in (({"room": {}},
                               f"enable [mcp_servers.{codex.WALLABY}] in ~/.codex/config.toml"),
                              ({"room": {}, codex.WALLABY: {}, "railway": {}},
                               "extra ['railway']: disable each in ~/.codex/config.toml")):
            with self.subTest(servers=sorted(servers)):
                c.rpc.request = lambda method, params, s=servers: {"config": {"approvals_reviewer": "user", "features": features, "mcp_servers": s}}
                with self.assertRaises(codex.CodexError) as cm:
                    c._gate_config()
                self.assertIn(want, str(cm.exception))


class NodeReplGate(ChairRig):
    """orch#228 route A: a Browser chair's node_repl `js` calls are judged on their whole structured args before they run."""
    CODE = "var browsers = await agent.browsers.list(); nodeRepl.write(browsers);"

    def said(self, method):
        return [params for event, params in self.notified if event == method]

    def chair(self, browser=True, **env):
        c = codex.CodexChair("x1", self.dir, "http://127.0.0.1:8787/mcp", "tok-secret", self.judge,
                             on_event=lambda chair, method, params: (self.events.append(method), self.notified.append((method, params))),
                             popen=self.popen, validate=False, env=dict(self.env, **env), browser=browser)
        self.notified = []
        if browser:        # the fake app-server reports no plugin table; _gate_config and _gate_mcp are pinned below
            c._gate_config = c._gate_mcp = lambda: None
        self.chairs.append(c)
        return c

    def ask(self, c, **o):
        ChairRig.run_turn(self, c, "ELICIT_WALLABY:" + json.dumps(dict(o, server=codex.NODE_REPL)))
        return self.replies_to(codex.ELICIT)[-1]["action"]

    def js(self, c, **o):
        return self.ask(c, **dict({"tool": "js", "params": {"code": self.CODE}}, **o))

    def test_a_js_call_is_judged_with_its_whole_args_and_mediated(self):
        c = self.chair()
        c.start()
        args = {"code": self.CODE, "title": "List browsers", "extra": 1}
        self.assertEqual(self.js(c, params=args), "accept")
        self.assertEqual(self.asked[-1], ("mcp__node_repl__js", args))
        self.assertEqual(self.said(codex.MEDIATED)[-1]["kind"], "node_repl")
        self.answer = {"decision": "deny", "rung": "L2"}
        self.assertEqual(self.js(c), "decline")

    def test_a_judge_that_raises_declines(self):
        c = self.chair()
        c.start()
        self.answer = RuntimeError("ladder down")
        self.assertEqual(self.js(c), "decline")
        self.assertEqual(self.said(codex.MEDIATED)[-1]["decision"], "decline")

    def test_a_request_it_cannot_map_exactly_is_declined_unjudged(self):
        c = self.chair()
        c.start()
        for label, o in (("another tool", dict(tool="evaluate")), ("no code", dict(params={"title": "t"})),
                         ("empty code", dict(params={"code": "  "})), ("code not a string", dict(params={"code": 5})),
                         ("not a tool call", dict(meta={"codex_approval_kind": "other", "tool_params": {"code": "x"}})),
                         ("another server named", dict(message='Allow the room MCP server to run tool "js"?'))):
            with self.subTest(label):
                self.assertEqual(self.js(c, **o), "decline")
        self.assertEqual(self.asked, [], "a malformed envelope must not reach the judge")

    def test_a_selector_key_that_would_hide_the_code_from_the_approval_card_is_declined_unjudged(self):
        c = self.chair()
        c.start()
        for key in codex.PREVIEW_SELECTORS:
            with self.subTest(key):
                self.assertEqual(self.js(c, params={"code": self.CODE, key: "innocent"}), "decline")
                self.assertIn(key, self.said(codex.DECLINED)[-1]["why"])
        self.assertEqual(self.asked, [], "a selector key must never reach the judge")
        self.assertEqual(self.js(c, params={"code": self.CODE, "title": "t"}), "accept")

    def test_the_preview_selectors_are_approve_whats_own_order(self):
        for key in codex.PREVIEW_SELECTORS:        # a key _what shows first hides everything after it; red control below
            self.assertEqual(approve._what({key: "shown", "code": "hidden"}), "shown")
        self.assertIn("hidden", approve._what({"code": "hidden", "extra": 1}))

    def test_a_chair_that_did_not_hold_browser_at_spawn_is_declined_unjudged(self):
        c = self.chair(browser=False)
        c.start()
        self.assertEqual(self.js(c), "decline")
        self.assertEqual(self.asked, [])
        self.assertIn("did not hold Browser", self.said(codex.DECLINED)[-1]["why"])

    ORIGIN = "https://example.com"

    def origin(self, c, origin=None, **over):
        """The plugin's origin gate as browser-service.mjs BB sends it (orch D48), reshaped by `over` for the red controls."""
        origin = origin or self.ORIGIN
        meta = {"codex_approval_kind": "mcp_tool_call", "codex_sensitive_action": True, "codex_request_type": "approval_request",
                "connector_id": "browser-use", "connector_name": "Browser use", "tool_name": "access_browser_origin",
                "tool_title": "Access browser origin", "tool_params": {"origin": origin}, "tool_params_display": [], "origin": origin}
        meta.update(over.pop("meta", {}))
        message = over.pop("message", "Allow Browser use to access " + origin + "?")
        return self.ask(c, **dict({"message": message, "meta": meta, "tool": "access_browser_origin"}, **over))

    def test_the_plugins_origin_gate_is_judged_as_one_origin_for_this_conversation_and_accepts_plainly(self):
        c = self.chair()
        c.start()
        self.assertEqual(self.origin(c), "accept")
        self.assertEqual(self.asked[-1], ("mcp__node_repl__origin", {"origin": self.ORIGIN, "for": "this Codex conversation"}))
        reply = self.replies_to(codex.ELICIT)[-1]
        self.assertEqual((reply["action"], reply.get("content"), reply.get("_meta")), ("accept", {}, None))
        self.assertEqual(self.said(codex.MEDIATED)[-1]["targets"],
                         ["mcp__node_repl__origin " + self.ORIGIN + " for this Codex conversation"])
        self.answer = {"decision": "deny", "rung": "L2"}
        self.assertEqual(self.origin(c), "decline")
        self.answer = RuntimeError("ladder down")
        self.assertEqual(self.origin(c, "https://other.example.com:8443"), "decline")
        self.assertEqual(self.said(codex.MEDIATED)[-1]["decision"], "decline")

    def test_the_origin_gate_accepts_null_the_empty_object_and_the_protocols_empty_form_only(self):
        c = self.chair()
        c.start()
        self.assertEqual(self.origin(c), "accept")                      # the fake's default is the protocol's empty form
        self.assertEqual(self.origin(c, schema={"type": "object", "properties": {}}), "accept")
        self.assertEqual(self.origin(c, schema=None), "accept")
        self.assertEqual(self.origin(c, schema={}), "accept")

    def test_a_refused_origin_ask_names_the_check_that_failed_and_no_value(self):
        c = self.chair()
        c.start()
        o = self.ORIGIN
        for label, kw in (("schema", dict(schema={"type": "object", "properties": {}, "required": []})),
                          ("schema", dict(schema=True)),
                          ("mode", dict(mode="openai/form")),
                          ("tool", dict(meta={"tool_name": "raw_cdp"})),
                          ("kind", dict(meta={"codex_approval_kind": "browser_auth"})),
                          ("connector", dict(meta={"connector_id": "other"})),
                          ("tool_params", dict(meta={"tool_params": {"origin": o, "extra": 1}})),
                          ("meta_origin", dict(meta={"origin": "https://evil.example"})),
                          ("message", dict(message="Allow Browser use to access " + o + "/a?",
                                           meta={"origin": o + "/a", "tool_params": {"origin": o + "/a"}})),
                          ("origin_form", dict(message="Allow Browser use to access " + o + ":99999?",
                                               meta={"origin": o + ":99999", "tool_params": {"origin": o + ":99999"}}))):
            with self.subTest(label, kw=sorted(kw)):
                self.assertEqual(self.origin(c, **kw), "decline")
                self.assertEqual(self.said(codex.DECLINED)[-1]["why"], "origin ask refused: " + label)
        self.assertEqual(self.js(c, params={"code": self.CODE}), "accept")      # a js call keeps its own reasons

    def test_any_other_origin_shape_is_declined_unjudged_and_js_still_works(self):
        c = self.chair()
        c.start()
        o, evil = self.ORIGIN, "https://evil.example"
        for label, kw in (("message origin differs from meta", dict(meta={"origin": evil})),
                          ("message origin differs from params", dict(meta={"tool_params": {"origin": evil}})),
                          ("extra tool_params key", dict(meta={"tool_params": {"origin": o, "extra": 1}})),
                          ("http origin", dict(message="Allow Browser use to access http://example.com?",
                                               meta={"origin": "http://example.com", "tool_params": {"origin": "http://example.com"}})),
                          ("a path", dict(message="Allow Browser use to access " + o + "/a?", meta={"origin": o + "/a", "tool_params": {"origin": o + "/a"}})),
                          ("userinfo", dict(message="Allow Browser use to access https://u@example.com?",
                                            meta={"origin": "https://u@example.com", "tool_params": {"origin": "https://u@example.com"}})),
                          ("another connector", dict(meta={"connector_id": "other"})),
                          *[(name, dict(meta={"tool_name": name})) for name in ("browser_history", "upload_file", "download_file", "raw_cdp")],
                          ("another kind", dict(meta={"codex_approval_kind": "browser_auth"})),
                          ("connector name differs from the message", dict(meta={"connector_name": "Cloud browser"})),
                          ("a schema carrying fields", dict(schema={"type": "object", "properties": {"approved": {"type": "boolean"}}})),
                          ("a literal true schema", dict(schema=True)),
                          ("another mode", dict(mode="openai/form")),
                          *[(f"unknown schema key {key}", dict(schema={key: {}})) for key in ("anyOf", "$ref", "additionalProperties")]):
            with self.subTest(label):
                self.assertEqual(self.origin(c, **kw), "decline")
        self.assertEqual(self.asked, [], "a shape that is not the exact origin gate must not reach the judge")
        self.assertEqual(self.js(c), "accept")

    def test_a_chair_without_browser_never_reaches_the_origin_judge(self):
        c = self.chair(browser=False)
        c.start()
        self.assertEqual(self.origin(c), "decline")
        self.assertEqual(self.asked, [])

    def servers(self, **extra):
        return {"room": {}, "tsar": {}, **extra}

    def gate(self, browser, plugins, servers, plugins_feature):
        c = codex.CodexChair("x1", self.dir, "u", "t", self.judge, validate=False, env=self.env, browser=browser)
        features = {**{f: True for f in codex.FEATURES_ON}, **{f: False for f in codex.FEATURES_OFF}, "plugins": plugins_feature}
        cfg = {"approvals_reviewer": "user", "features": features, "mcp_servers": servers}
        if plugins is not None:
            cfg["plugins"] = plugins
        c.rpc = types.SimpleNamespace(request=lambda method, params: {"config": cfg})
        return c

    def test_the_effective_config_gate_pins_the_exact_plugin_set_and_node_repl_mode(self):
        node = {codex.NODE_REPL: {"default_tools_approval_mode": "prompt"}}
        only = {codex.PLUGIN: {"enabled": True}, "pdf@x": {"enabled": False}}
        self.gate(True, only, self.servers(**node), True)._gate_config()                      # the positive control
        approve = {codex.NODE_REPL: {"default_tools_approval_mode": "approve"}}
        for label, c in (("another plugin on", self.gate(True, {**only, "pdf@x": {"enabled": True}}, self.servers(**node), True)),
                         ("chrome plugin missing", self.gate(True, {"pdf@x": {"enabled": False}}, self.servers(**node), True)),
                         ("no plugin table", self.gate(True, None, self.servers(**node), True)),
                         ("plugins feature off", self.gate(True, only, self.servers(**node), False)),
                         ("node_repl missing", self.gate(True, only, self.servers(), True)),
                         ("node_repl not prompt", self.gate(True, only, self.servers(**approve), True)),
                         ("plugins feature on for a non-holder", self.gate(False, {}, self.servers(), True)),
                         ("node_repl on for a non-holder", self.gate(False, {}, self.servers(**node), False))):
            with self.subTest(label), self.assertRaises(codex.CodexError):
                c._gate_config()
        self.gate(False, {}, self.servers(), False)._gate_config()                            # a non-holder is as before

    def test_native_js_repl_is_disabled_at_launch_and_refused_by_the_gate_for_every_chair(self):
        for browser in (False, True):
            with self.subTest(browser=browser):
                argv = codex.launch_argv(browser=browser)
                self.assertIn(("--disable", "js_repl"), list(zip(argv, argv[1:])))
                self.assertNotIn(("--enable", "js_repl"), list(zip(argv, argv[1:])))
                plugins = {codex.PLUGIN: {"enabled": True}} if browser else {}
                servers = self.servers(**({codex.NODE_REPL: {"default_tools_approval_mode": "prompt"}} if browser else {}))
                self.gate(browser, plugins, servers, browser)._gate_config()           # js_repl False passes: the red control
                for label, js_repl in (("on", True), ("missing", None)):
                    c = self.gate(browser, plugins, servers, browser)
                    read = c.rpc.request

                    def patched(method, params, read=read, js_repl=js_repl):
                        cfg = read(method, params)["config"]
                        cfg["features"] = {**cfg["features"], **({} if js_repl is None else {"js_repl": js_repl})}
                        if js_repl is None:
                            del cfg["features"]["js_repl"]
                        return {"config": cfg}
                    c.rpc = types.SimpleNamespace(request=patched)
                    with self.subTest(js_repl=label), self.assertRaises(codex.CodexError) as cm:
                        c._gate_config()
                    self.assertIn("js_repl", str(cm.exception))

    def test_the_live_mcp_gate_allows_node_repl_only_to_a_holder(self):
        live = lambda *names: types.SimpleNamespace(request=lambda m, p: {
            "data": [{"name": n, "runtimeStatus": "connected", "tools": {"js": {"name": "js", "inputSchema": {}}}} for n in names]})
        holder, other = self.gate(True, {}, {}, True), self.gate(False, {}, {}, False)
        holder.thread_id = other.thread_id = "t"
        holder.rpc = other.rpc = live("room", "tsar", codex.NODE_REPL)
        holder._gate_mcp()
        with self.assertRaises(codex.CodexError):
            other._gate_mcp()


    def startup_snapshot(self, browser, status, js=True, extra=False, command=None, error=None, stderr=(), token="room-test-token"):
        node = {codex.NODE_REPL: dict({"default_tools_approval_mode": "prompt"}, **({} if command is None else {"command": command}))} if browser else {}
        c = self.gate(browser, {codex.PLUGIN: {"enabled": True}} if browser else {}, self.servers(**node), browser)
        c.token = token
        cfg = c.rpc.request("config/read", {})["config"]
        tools = {"js": {"name": "js", "inputSchema": {}}} if js else {}
        data = [] if status == "missing" else [dict({"name": codex.NODE_REPL, "runtimeStatus": status, "tools": tools},
                                                    **({} if error is None else {"toolsError": error}))]
        if extra:
            data.append({"name": "other", "runtimeStatus": "connected", "tools": {}})
        responses = {
            "config/read": {"config": cfg},
            "thread/start": {"thread": {"id": "t"}, "model": "gpt-test", "approvalPolicy": "on-request",
                             "approvalsReviewer": "user", "sandbox": {"type": "readOnly"}},
            "mcpServerStatus/list": {"data": data}}
        c.rpc = types.SimpleNamespace(request=lambda m, p, **kw: responses[m], notify=lambda m: None,
                                      stderr=list(stderr), close=lambda: None)
        c._launch = lambda env: None
        self.notified = []
        c.on_event = lambda chair, method, params: self.notified.append((method, params))
        c.start()
        return c


    def test_browser_startup_snapshot_warns_and_stays_idle(self):
        cases = [(s, True) for s in ("missing", None, "disabled", "notStarted", "starting",
                                    "authenticationRequired", "failed", "cancelled")] + [("connected", False)]
        for status, js in cases:
            with self.subTest(status=status, js=js):
                c = self.startup_snapshot(True, status, js)
                self.assertEqual(c.state, "idle")
                self.assertIsNone(c.failure)
                self.assertEqual(self.notified, [("room/browserUnavailable", {"status": status, "js": status != "missing" and js})])

    def test_connected_browser_with_js_is_silent(self):
        self.assertEqual(self.startup_snapshot(True, "connected").state, "idle")
        self.assertEqual(self.notified, [])

    def test_nonholder_snapshots_remain_silent(self):
        for status in ("missing", None, "disabled", "notStarted"):
            with self.subTest(status=status):
                self.assertEqual(self.startup_snapshot(False, status).state, "idle")
                self.assertEqual(self.notified, [])

    def test_extra_server_refusal_precedes_browser_warning(self):
        with self.assertRaisesRegex(codex.CodexError, "other"):
            self.startup_snapshot(True, "failed", extra=True)
        self.assertNotIn("room/browserUnavailable", [m for m, _ in self.notified])


    def test_browser_warning_is_one_nonterminal_row_to_seat_and_oc(self):
        rows = codex.room_events("x1", "room/browserUnavailable", {"status": "connected", "js": False}, 8)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["kind"], row["to"]), ("say", ["x1", "@OC"]))
        self.assertEqual(row["meta"], {"vendor": "codex", "chair": "x1", "generation": 8,
                                      "event": "browser_unavailable", "server": "node_repl", "status": "connected"})
        self.assertIn("unavailable in this startup snapshot", row["body"])
        self.assertIn("js missing", row["body"])
        self.assertNotIn("gone", row["body"])

    def test_browser_warning_names_why_node_repl_is_down(self):
        gone = os.path.join(tempfile.gettempdir(), "no_such_codex_package", "node_repl.exe")
        stderr = ["WARN other server noise", "node_repl: 1", "NODE_REPL: 2", "unrelated", "node_repl: 3", "node_repl: 4"]
        c = self.startup_snapshot(True, "failed", command=gone, error="spawn ENOENT", stderr=stderr)
        self.assertEqual((c.state, c.failure), ("idle", None))
        want = {"status": "failed", "js": True, "error": "spawn ENOENT", "stderr": ["NODE_REPL: 2", "node_repl: 3", "node_repl: 4"],
                "exe": gone, "exe_exists": False}
        self.assertEqual(self.notified, [("room/browserUnavailable", want)])
        row = codex.room_events("x1", "room/browserUnavailable", want, 8)[0]
        self.assertEqual(row["to"], ["x1", "@OC"])
        self.assertEqual({k: row["meta"][k] for k in want if k not in ("js",)}, {k: v for k, v in want.items() if k != "js"})
        self.assertIn("; error: spawn ENOENT", row["body"])
        self.assertIn(f"; configured exe missing: {gone}", row["body"])
        self.assertIn("; stderr: NODE_REPL: 2 | node_repl: 3 | node_repl: 4", row["body"])

    def test_browser_warning_says_when_the_configured_exe_is_there(self):
        c = self.startup_snapshot(True, "failed", command=sys.executable)
        self.assertEqual(self.notified, [("room/browserUnavailable", {"status": "failed", "js": True, "exe": sys.executable, "exe_exists": True})])
        body = codex.room_events("x1", "room/browserUnavailable", self.notified[0][1], 8)[0]["body"]
        self.assertIn("configured exe present", body)

    def test_browser_warning_leaves_out_what_it_cannot_read_and_stays_idle(self):
        for label, kw in (("no command", {}), ("relative command", {"command": "node_repl.exe"}), ("non-string command", {"command": ["x"]}),
                          ("non-string error", {"error": 7}), ("blank error", {"error": "  "}),
                          ("non-string stderr lines", {"stderr": [None, 5, b"node_repl"]})):
            with self.subTest(label):
                c = self.startup_snapshot(True, "failed", **kw)
                self.assertEqual((c.state, c.failure), ("idle", None))
                self.assertEqual(self.notified, [("room/browserUnavailable", {"status": "failed", "js": True})])

    def test_browser_warning_redacts_every_new_string_and_caps_it(self):
        token = "TOKEN-VALUE-abc"
        blob = "k" * 40
        command = os.path.join(tempfile.gettempdir(), blob, "node_repl.exe")
        c = self.startup_snapshot(True, "failed", command=command, token=token,
                                  error=f"Bearer hunter2 {token} " + "e" * 300,
                                  stderr=[f"node_repl failed {token} {blob} " + "s" * 300])
        payload = self.notified[0][1]
        body = codex.room_events("x1", "room/browserUnavailable", payload, 8)[0]["body"]
        for secret in (token, blob, "hunter2"):
            self.assertNotIn(secret, json.dumps(payload))
            self.assertNotIn(secret, body)
        self.assertTrue(len(payload["error"]) <= 200 and all(len(s) <= 200 for s in payload["stderr"]) and len(payload["exe"]) <= 200)


class BrowserLaunch(unittest.TestCase):
    PLUGINS = ("pdf@x", codex.PLUGIN, "code-review@y-z")

    def test_a_chair_without_browser_launches_exactly_as_before(self):
        present = frozenset({"node_repl", "railway"})
        plain = codex.launch_argv(present=present)
        self.assertEqual(plain, codex.launch_argv(present=present, browser=False, plugins=self.PLUGINS))
        pairs = list(zip(plain, plain[1:]))
        self.assertIn(("--disable", "plugins"), pairs)
        self.assertNotIn(("--enable", "plugins"), pairs)
        self.assertIn(("-c", "mcp_servers.node_repl.enabled=false"), pairs)
        self.assertFalse(any(a.startswith("plugins.") for a in plain))

    def test_a_browser_chair_enables_plugins_explicitly_and_only_the_chrome_plugin(self):
        argv = codex.launch_argv(present=frozenset({"node_repl", "railway"}), browser=True, plugins=self.PLUGINS)
        pairs = list(zip(argv, argv[1:]))
        self.assertIn(("--enable", "plugins"), pairs)
        self.assertNotIn(("--disable", "plugins"), pairs)
        for f in codex.FEATURES_OFF:
            if f != "plugins":
                self.assertIn(("--disable", f), pairs)                 # apps, hooks and the approval alternatives stay off
        self.assertIn(("-c", "plugins.pdf@x.enabled=false"), pairs)
        self.assertIn(("-c", "plugins.code-review@y-z.enabled=false"), pairs)
        self.assertIn(("-c", f"plugins.{codex.PLUGIN}.enabled=true"), pairs)
        self.assertNotIn(("-c", f"plugins.{codex.PLUGIN}.enabled=false"), pairs)
        self.assertFalse(any(a.startswith("plugins.") and '"' in a for a in argv), "a quote would become part of the key")
        self.assertNotIn(("-c", "mcp_servers.node_repl.enabled=false"), pairs)
        self.assertIn(("-c", "mcp_servers.node_repl.enabled=true"), pairs)
        self.assertIn(("-c", 'mcp_servers.node_repl.default_tools_approval_mode="prompt"'), pairs)
        self.assertIn(("-c", "mcp_servers.railway.enabled=false"), pairs)       # other extras still off

    def test_user_plugins_reads_names_only_and_refuses_a_name_it_cannot_switch_off(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"CODEX_HOME": d}
            self.assertEqual(codex.user_plugins(env), frozenset())                      # no file
            pathlib.Path(d, "config.toml").write_text('[plugins."a@b"]\nenabled = true\n[plugins.c-d]\nenabled = false\n', encoding="utf-8")
            self.assertEqual(codex.user_plugins(env), frozenset({"a@b", "c-d"}))
            pathlib.Path(d, "config.toml").write_text('[plugins."a.b@c"]\nenabled = true\n', encoding="utf-8")
            with self.assertRaises(codex.CodexError) as cm:
                codex.user_plugins(env)
            self.assertIn("a.b@c", str(cm.exception))
            pathlib.Path(d, "config.toml").write_text("[plugins\n", encoding="utf-8")
            with self.assertRaises(codex.CodexError):
                codex.user_plugins(env)


class ReaderClose(unittest.TestCase):
    """cc10#2: a pipe close() shuts under the reader's readline (its 2 s join lapsed) still releases every waiter and
    calls on_exit, so no request waits out its timeout on a reader that is already gone."""

    def test_a_pipe_closed_under_readline_releases_waiters_and_calls_on_exit(self):
        go = threading.Event()

        class Closed:
            def readline(self):
                go.wait(5)
                raise ValueError("I/O operation on closed file")

        proc = types.SimpleNamespace(stdin=io.BytesIO(), stdout=Closed(), stderr=io.BytesIO(b""), pid=1,
                                     poll=lambda: 1)
        exits, errors = [], []
        rpc = codex.Rpc(["x"], {}, None, lambda *a: None, lambda *a: None, popen=lambda argv, **kw: proc,
                        on_exit=exits.append)

        def ask():
            try:
                rpc.request("m", {}, timeout=3)
            except codex.CodexError as e:
                errors.append(e)
        t = threading.Thread(target=ask)
        t.start()
        self.assertTrue(wait_for(lambda: rpc._pending))
        go.set()
        t.join(5)
        self.assertEqual(exits, [rpc])
        self.assertEqual(len(errors), 1)
        self.assertNotIsInstance(errors[0], codex.NoReply)             # released, not timed out
        self.assertIn("app-server exited", str(errors[0]))


class SecretReadAudit(ChairRig):
    """A read-only sandbox lets Codex read the whole disk without asking, so a read never reaches the judge (REV
    room:268565). The audit looks at each FINISHED command's text and tells OC when it names a room secret."""

    def audit(self, command, item_id="it1", status="completed", cwd=None):
        got = []
        c = codex.CodexChair("x1", self.dir, "http://127.0.0.1:8787/mcp", "tok-secret", self.judge,
                             on_event=lambda chair, method, params: got.append((method, params)),
                             on_thread=lambda chair, tid: None, popen=self.popen, validate=False, env=self.env)
        self.chairs.append(c)
        done = {"item": {"type": "commandExecution", "id": item_id, "command": command, "status": status},
                "turnId": "t1"}
        if cwd is not None:
            done["item"]["cwd"] = str(cwd)
        c._on_item_done(done)
        return c, done, got

    def test_a_command_naming_a_room_secret_says_so_to_oc(self):
        from room import config
        for command in (self.wrapper("Get-Content " + str(config.CHAIRS_ROOT / "eng_cc7/g1/feed.0.vt") + " -Raw"),
                        self.wrapper("Get-Content " + str(config.STATE / "room.token"))):
            with self.subTest(command=command):
                _, _, got = self.audit(command)
                self.assertEqual([m for m, _ in got], [codex.SECRET_READ])
                row = codex.room_events("x1", got[0][0], got[0][1], 3)[0]
                self.assertEqual((row["to"], row["kind"], row["frm"]), (["@OC"], "say", "x1"))
                self.assertEqual((row["meta"]["event"], row["meta"]["generation"], row["meta"]["item_id"]),
                                 ("secret_read", 3, "it1"))
                self.assertNotIn(command, json.dumps(row))       # the word is named, the command text is not copied

    def test_captured_state_key_command_in_judge_and_audit(self):
        from room import config, rules
        command = (pathlib.Path(__file__).with_name("fixtures") / "oc304_command.txt").read_text(encoding="utf-8")
        r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        workspace = str(self.dir)
        tool, inner = codex.unwrap(command)
        print("oc304 normalized:", json.dumps({"tool": tool, "command": inner}), flush=True)
        self.assertEqual(tool, "Bash", repr(inner))
        matcher = rules.secret_word_hit
        judge_text, audit_text = [], []
        with mock.patch.object(rules, "secret_word_hit",
                               side_effect=lambda low, folders=None: (judge_text.append((low, folders)), matcher(low, folders))[1]):
            verdict = r.evaluate(tool, {"command": inner}, workspace, workspace, chair="x1")
        with mock.patch.object(rules, "secret_word_hit",
                               side_effect=lambda low, folders=None: (audit_text.append((low, folders)), matcher(low, folders))[1]):
            events = self.audit(command)[2]
        self.assertTrue(judge_text, verdict)
        low, folders = judge_text[0]
        keys = list(rules.STATE_KEY.finditer(folders))
        raw_hits = {word: low.count(word) for word in rules.SECRET_WORDS if word in low}
        print("oc304 matcher inputs:", json.dumps({"judge": judge_text, "audit": audit_text,
              "keys": [key.group() for key in keys], "raw_hits": raw_hits}), flush=True)
        self.assertEqual(len(keys), 2, repr(judge_text[0]))
        self.assertEqual(raw_hits, {"state\\": 2}, repr(judge_text[0]))
        self.assertIsNone(matcher(low, folders))
        self.assertNotEqual(verdict["class"], "secret", verdict)
        self.assertEqual(events, [])

    @staticmethod
    def wrapper(body):
        return 'pwsh -Command "' + body.replace("\\", "\\\\").replace('"', '\\"') + '"'

    def test_state_key_wrapper_depth_in_judge_and_audit(self):
        from room import config, rules
        r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        workspace = str(self.dir)

        key = r'''python -c 'd={\"state\": 1}' '''
        plain = r"""pwsh -Command 'echo {\\"state\\": 1}'"""
        plain_tool, plain_body = codex.unwrap(plain)
        print("oc304 plain wrapper:", json.dumps({"tool": plain_tool, "command": plain_body}), flush=True)
        self.assertEqual((plain_tool, plain_body), ("PowerShell", r'''echo {\"state\": 1}'''))
        for text in (key, plain):
            with self.subTest(command=text):
                tool, inner = codex.unwrap(text)
                self.assertNotEqual(r.evaluate(tool, {"command": inner}, workspace, workspace, chair="x1")["class"], "secret")
                self.assertEqual(self.audit(text)[2], [])
        nested = self.wrapper(key)
        tool, body = codex.unwrap(nested)
        print("oc304 nested wrapper:", json.dumps({"tool": tool, "command": body}), flush=True)
        self.assertEqual((tool, body), ("Bash", nested))
        self.assertEqual(list(rules.STATE_KEY.finditer(body)), [])
        self.assertEqual(r.evaluate(tool, {"command": body}, workspace, workspace, chair="x1")["class"], "secret")
        self.assertEqual(self.audit(nested)[2], [])

    def test_state_key_secret_neighbors_in_judge_and_audit(self):
        from room import config, rules
        r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        workspace = str(self.dir)
        command = (pathlib.Path(__file__).with_name("fixtures") / "oc304_command.txt").read_text(encoding="utf-8")
        captured_inner = codex.unwrap(command)[1]
        key = r'''python -c 'd={\"state\": 1}' '''
        secret = "C:/projects/sample/tsar-room/state/room.token"
        for body in (secret + " " + key, key + " " + secret, key + " " + secret + " " + key):
            for text in (body, self.wrapper(body)):
                with self.subTest(command=text):
                    tool, judged = codex.unwrap(text)
                    verdict = r.evaluate(tool, {"command": judged}, workspace, workspace, chair="x1")
                    self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)
                    self.assertEqual([m for m, _ in self.audit(text)[2]], [codex.SECRET_READ])
        for text in (secret + " " + command, command + " " + secret,
                     captured_inner + " " + key + " " + secret + " " + key,
                     command + " chair_tokens", command + r" state\file"):
            with self.subTest(command=text):
                tool, body = codex.unwrap(text)
                self.assertEqual(r.evaluate(tool, {"command": body}, workspace, workspace, chair="x1")["class"], "secret")
                expected = [] if text == command + r" state\file" else [codex.SECRET_READ]
                self.assertEqual([m for m, _ in self.audit(text)[2]], expected)

    def test_search_folder_views_and_shell_modes_match_judge_and_audit(self):
        from room import config, resolve, rules
        r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        workspace = str(self.dir)
        captured = r"rg -n 'state =|state\(|delay\(' web/fixtures.js"
        commands = (captured, r"rg -ne'state\(' --regexp='chairs/' file",
                    r"grep '^[+-]' file", r"Select-String -Pattern:'state\(' -Path:file",
                    r"rg 'state\(' web/fixtures.js | head -3",
                    r"grep '^[+-]' room/__init__.py | head -2",
                    r"rg -e 'state\(|chairs/' safe.txt|head -n 3|tail --lines=2",
                    r"rg --regexp='state\(' -f'safe patterns' safe.txt | tail -2",
                    r"Select-String -Pattern:'state\(' -LiteralPath:'safe file' | head -3",
                    r"rg 'state/|chairs/' safe.txt | head --lines=0")
        for command in commands:
            wrappers = (command, self.wrapper(command), "bash -lc '" + command.replace("'", '"') + "'")
            for text in wrappers:
                with self.subTest(text=text):
                    tool, normalized = codex.unwrap(text)
                    if text == self.wrapper(command):
                        self.assertEqual((tool, normalized), ("PowerShell", command))
                    matcher, classifier = rules.secret_word_hit, resolve.search_slots
                    judge_views, audit_views, judge_modes, audit_modes = [], [], [], []
                    with mock.patch.object(rules, "secret_word_hit", side_effect=lambda low, folders=None:
                                           (judge_views.append((low, folders)), matcher(low, folders))[1]), \
                         mock.patch.object(resolve, "search_slots", side_effect=lambda cmd, msys=False:
                                           (judge_modes.append((cmd, msys)), classifier(cmd, msys))[1]):
                        verdict = r.evaluate(tool, {"command": normalized}, workspace, workspace, chair="x1")
                    with mock.patch.object(rules, "secret_word_hit", side_effect=lambda low, folders=None:
                                           (audit_views.append((low, folders)), matcher(low, folders))[1]), \
                         mock.patch.object(resolve, "search_slots", side_effect=lambda cmd, msys=False:
                                           (audit_modes.append((cmd, msys)), classifier(cmd, msys))[1]):
                        events = self.audit(text)[2]
                    self.assertIn((normalized, tool == "Bash"), judge_modes)
                    self.assertIn((normalized, tool == "Bash"), audit_modes)
                    if tool == "PowerShell" or not command.startswith("Select-String"):
                        self.assertNotEqual(verdict["class"], "secret", verdict)
                        self.assertEqual(events, [])

    def test_search_secret_neighbors_match_judge_and_audit(self):
        from room import config, rules
        r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        workspace = str(self.dir)
        for search in (r"rg 'state\(' file", r"rg -ne'state\(' --regexp='chairs/' file",
                       r"grep '^[+-]' file", r"Select-String -Pattern:'state\(' -Path:file"):
            for secret in ("state/x", "room.token", "chair_tokens"):
                for tail in ("", " | head -2"):
                    command = search + " " + secret + tail
                    for text in (self.wrapper(command), "bash -lc '" + command.replace("'", '"') + "'"):
                        with self.subTest(text=text):
                            tool, normalized = codex.unwrap(text)
                            denied = r.evaluate(tool, {"command": normalized}, workspace, workspace, chair="x1")
                            self.assertEqual((denied["disposition"], denied["class"]), ("deny", "secret"), denied)
                            expected = [] if secret == "state/x" else [codex.SECRET_READ]
                            self.assertEqual([m for m, _ in self.audit(text)[2]], expected)

    def test_invalid_pipeline_keeps_raw_secret_notice_in_both_shell_modes(self):
        from room import config, rules
        r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        workspace = str(self.dir)
        for suffix in (" | head -2 | tail -f", " | head -2 >state/x", " | head -2 #comment",
                       " | head -2 state/x", " | grep -v 'chairs/'"):
            command = r"rg 'state\(' safe.txt" + suffix
            for text in (self.wrapper(command), "bash -lc '" + command.replace("'", '"') + "'"):
                with self.subTest(text=text):
                    tool, normalized = codex.unwrap(text)
                    denied = r.evaluate(tool, {"command": normalized}, workspace, workspace, chair="x1")
                    self.assertEqual((denied["disposition"], denied["class"]), ("deny", "secret"), denied)
                    self.assertEqual(self.audit(text)[2], [])

    def test_exotic_whitespace_preserves_raw_folder_view_and_audit_notice(self):
        from room import config, resolve, rules
        workspace = str(self.dir)
        roots = resolve.Roots(workspace, state=workspace + "/protected", chairs=workspace + "/seats",
                              projects=workspace, homes=[])
        r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        for separator in ("\u00a0", "\v", "\f", "\u2003"):
            for command in ("rg 'state/" + separator + "alpha' safe.txt",
                            "rg 'state/" + separator + "alpha' safe.txt | head -2",
                            "cat 'state/" + separator + "alpha'"):
                for text in (self.wrapper(command), "bash -lc '" + command.replace("'", '"') + "'"):
                    with self.subTest(text=text), mock.patch.object(resolve, "Roots", return_value=roots):
                        tool, normalized = codex.unwrap(text)
                        self.assertEqual(resolve.search_folder_view(normalized, tool == "Bash"), normalized)
                        verdict = r.evaluate(tool, {"command": normalized}, workspace, workspace, chair="x1")
                        self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)
                        self.assertIn("nonstandard shell whitespace", verdict["why"])
                        matcher, views = rules.secret_word_hit, []
                        with mock.patch.object(rules, "secret_word_hit", side_effect=lambda low, folders=None:
                                               (views.append((low, folders)), matcher(low, folders))[1]):
                            events = self.audit(text)[2]
                        self.assertEqual(events, [])

    def test_unsupported_search_wrapper_preserves_raw_secret_notice(self):
        from room import config, rules
        text = r"pwsh -NoProfile 'rg state\( file'"
        self.assertEqual(codex.unwrap(text), ("Bash", text))
        r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        verdict = r.evaluate("Bash", {"command": text}, str(self.dir), str(self.dir), chair="x1")
        self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)
        self.assertEqual(self.audit(text)[2], [])

    def test_the_boot_manifest_and_ordinary_commands_are_not_flagged(self):
        for command in ("Get-Content C:/projects/sample/tsar-room/canon/eng_cx5_g2.md",
                        "git -C C:/projects/sample/tsar status", "ls", f"cat {self.dir}/notes.md"):
            with self.subTest(command=command):
                self.assertEqual(self.audit(command)[2], [])

    def test_state_traversals_flag_but_ordinary_canon_reads_do_not(self):
        for command in (r"Get-Content C:\projects\sample\tsar-room\canon\..\state\room.token",
                        "cat C:/projects/sample/tsar-room/canon/sub/../../state/room.token"):
            with self.subTest(command=command):
                self.assertEqual([m for m, _ in self.audit(command)[2]], [codex.SECRET_READ])
        self.assertEqual(self.audit("cat C:/projects/sample/tsar-room/canon/foundation/x.md")[2], [])

    def test_one_item_is_audited_once(self):
        c, done, got = self.audit("cat C:/projects/sample/tsar-room/state/room.token")
        c._on_item_done(done)
        self.assertEqual(len(got), 1)

    def test_a_check_that_fails_is_said_to_oc_not_skipped(self):
        c, _, got = self.audit("ls", "it0")
        with mock.patch.object(codex.rules.resolve, "Roots", side_effect=RuntimeError("boom")):
            c._on_item_done({"item": {"type": "commandExecution", "id": "it2", "command": "ls"}, "turnId": "t1"})
        self.assertEqual([m for m, _ in got], [codex.SECRET_READ_ERROR])
        row = codex.room_events("x1", got[0][0], got[0][1])[0]
        self.assertEqual((row["to"], row["meta"]["event"]), (["@OC"], "secret_read_error"))
        self.assertIn("boom", row["body"])

    def test_only_a_finished_command_is_audited(self):
        c, _, got = self.audit("ls")
        c._on_item_done({"item": {"type": "fileChange", "id": "f1", "changes": []}, "turnId": "t1"})
        c._on_item_done({"item": {"type": "agentMessage", "id": "m1", "text": "tsar-room/state/room.token"}})
        self.assertEqual(got, [])

    def fixture_roots(self):
        from room import resolve
        home = self.dir / "audit-room"
        return resolve.Roots(str(self.dir), state=home / "state", chairs=home / "chairs",
                             projects=str(self.dir), homes=[])

    def test_declined_is_skipped_but_other_finished_statuses_are_audited(self):
        from room import resolve
        roots = self.fixture_roots()
        command = self.wrapper("Get-Content " + roots.pairs[0][0] + "/private.txt")
        with mock.patch.object(resolve, "Roots", side_effect=RuntimeError("must not check declined")):
            self.assertEqual(self.audit(command, status="declined")[2], [])
        for status in ("completed", "failed", "interrupted", None, "unexpected"):
            with self.subTest(status=status), mock.patch.object(resolve, "Roots", return_value=roots):
                _, _, got = self.audit(command, status=status)
                self.assertEqual([m for m, _ in got], [codex.SECRET_READ])
                row = codex.room_events("x1", *got[0], 3)[0]
                self.assertIn("finished command names a protected path/credential", row["body"])
                self.assertNotIn("ran a command", row["body"])
                self.assertEqual(row["meta"]["status"], status)
                self.assertNotIn(command, json.dumps(row))

    def test_work_paths_and_inert_fixture_words_do_not_alert(self):
        from room import resolve
        roots = self.fixture_roots()
        state, chairs = roots.pairs[0]
        commands = [self.wrapper("Get-Content " + chairs + "/" + chair + "/work/repo/notes.md")
                    for chair in ("x1", "peer", "desk-seeded")]
        commands += [self.wrapper("Add-Content -LiteralPath tests.py -Value 'chairs\\ state/ fixture'"),
                     self.wrapper("Get-Content " + str(self.dir / "fake-room/chairs/x/runtime.txt")),
                     self.wrapper("Get-Content " + state + "-backup/notes.txt")]
        with mock.patch.object(resolve, "Roots", return_value=roots):
            for command in commands:
                with self.subTest(command=command):
                    self.assertEqual(self.audit(command)[2], [])
            self.assertEqual(self.audit(self.wrapper("Get-Content notes.md"), cwd=chairs + "/peer/work")[2], [])
            for command in (self.wrapper("Get-Content private.txt"), self.wrapper("Get-Content ../private.txt")):
                cwd = state if "../" not in command else chairs + "/peer/work"
                self.assertEqual([m for m, _ in self.audit(command, cwd=cwd)[2]], [codex.SECRET_READ])

    def test_genuine_neighbor_and_pattern_vs_file_operands(self):
        from room import resolve
        roots = self.fixture_roots()
        secret = roots.pairs[0][0] + "/private.txt"
        negative = self.wrapper("rg '" + secret + "' safe.txt")
        positives = (self.wrapper("rg 'chairs/' " + secret),
                     self.wrapper("echo 'fixture chairs/ state/' '" + secret + "'"))
        with mock.patch.object(resolve, "Roots", return_value=roots):
            self.assertEqual(self.audit(negative)[2], [])
            for command in positives:
                self.assertEqual([m for m, _ in self.audit(command)[2]], [codex.SECRET_READ])

    def test_credential_pattern_keeps_conservative_fallback_but_folder_pattern_does_not(self):
        from room import resolve
        roots = self.fixture_roots()
        with mock.patch.object(resolve, "Roots", return_value=roots):
            self.assertEqual([m for m, _ in self.audit(self.wrapper("rg 'room.token' safe.txt"))[2]],
                             [codex.SECRET_READ])
            for pattern in ("chairs/", "state/"):
                with self.subTest(pattern=pattern):
                    self.assertEqual(self.audit(self.wrapper("rg '" + pattern + "' safe.txt"))[2], [])

    def test_holder_cwd_requires_bounded_recursive_query_and_wildcard_reach(self):
        from room import resolve
        roots = self.fixture_roots()
        home = str(self.dir / "audit-room")
        with mock.patch.object(resolve, "Roots", return_value=roots):
            for command in (self.wrapper("git status"), self.wrapper("Get-Content safe.txt"),
                            self.wrapper("rg needle safe.txt")):
                self.assertEqual(self.audit(command, cwd=home)[2], [])
            for command in (self.wrapper("rg needle ."), self.wrapper("rg needle"),
                            self.wrapper("Get-Content " + home + "/state/*")):
                self.assertEqual([m for m, _ in self.audit(command, cwd=home)[2]], [codex.SECRET_READ])
            self.assertEqual(self.audit(self.wrapper("Get-Content " + str(self.dir / "outside/*")))[2], [])

    def test_rg_glob_filter_values_are_not_path_operands(self):
        from room import resolve
        roots = self.fixture_roots()
        home = str(self.dir / "audit-room")
        with mock.patch.object(resolve, "Roots", return_value=roots):
            for command in ("rg --files safe -g '*x*'", "rg -l needle safe.txt --glob='*x*'"):
                with self.subTest(command=command):
                    self.assertEqual(self.audit(self.wrapper(command), cwd=home)[2], [])
            for command in ("rg -l needle -g '*x*' " + home + "/state/*", "rg --files " + home + "/state -g '*x*'"):
                with self.subTest(command=command):
                    self.assertEqual([m for m, _ in self.audit(self.wrapper(command), cwd=home)[2]],
                                     [codex.SECRET_READ])

    def test_recursive_named_holder_commands_report_without_search_spans(self):
        from room import resolve
        roots = self.fixture_roots()
        home = str(self.dir / "audit-room").replace("\\", "/")
        chairs = roots.pairs[0][1]
        commands = ("find " + home + " -type f -exec cat {} +",
                    "Get-ChildItem -Recurse " + home + " | Get-Content",
                    "cp -r " + chairs + " safe-out",
                    "dir /s " + home)
        with mock.patch.object(resolve, "Roots", return_value=roots):
            for command in commands:
                with self.subTest(command=command):
                    events = self.audit(self.wrapper(command))[2]
                    self.assertEqual([method for method, _ in events], [codex.SECRET_READ])
                    self.assertEqual(events[0][1]["word"], "recursive protected path")
            for command in ("ls " + home, "git -C " + home + " status",
                            "Get-Content " + home + "/safe.txt",
                            "Get-ChildItem -Recurse " + chairs + "/peer/work",
                            "cp -r " + home + "/safe-dir safe-out"):
                with self.subTest(command=command):
                    self.assertEqual(self.audit(self.wrapper(command))[2], [])

    def test_pattern_file_search_reports_only_implicit_holder_cwd(self):
        from room import resolve
        roots = self.fixture_roots()
        home = str(self.dir / "audit-room")
        forms = ("rg -f patterns.txt", "rg --file patterns.txt", "rg --file=patterns.txt",
                 "rg -fpatterns.txt", "rg -nfpatterns.txt")
        with mock.patch.object(resolve, "Roots", return_value=roots):
            for command in forms:
                for target in ("", " safe.txt"):
                    with self.subTest(command=command, target=target):
                        events = self.audit(self.wrapper(command + target), cwd=home)[2]
                        self.assertEqual([method for method, _ in events],
                                         [] if target else [codex.SECRET_READ])
                self.assertEqual(self.audit(self.wrapper(command), cwd=roots.pairs[0][1] + "/peer/work")[2], [])
            protected = roots.pairs[0][0] + "/patterns.txt"
            self.assertEqual([method for method, _ in
                              self.audit(self.wrapper("rg -f " + protected + " safe.txt"), cwd=home)[2]],
                             [codex.SECRET_READ])
            for command in ("rg -f patterns.txt --unknown", "rg -f patterns.txt | sort",
                            "rg 'find -r chairs/' safe.txt"):
                with self.subTest(command=command):
                    self.assertEqual(self.audit(self.wrapper(command), cwd=home)[2], [])

    def test_msys_and_mocked_alias_reach_actual_root(self):
        if sys.platform != "win32":
            self.skipTest("an MSYS alias (/c/x) and a C:/ root are Windows shapes; a POSIX checkout has neither")
        from room import resolve
        roots = resolve.Roots(str(self.dir), state="C:/fixture-room/state", chairs="C:/fixture-room/chairs",
                              projects=str(self.dir), homes=[])
        with mock.patch.object(resolve, "Roots", return_value=roots):
            command = "bash -lc 'cat /c/fixture-room/state/private.txt'"
            self.assertEqual([m for m, _ in self.audit(command)[2]], [codex.SECRET_READ])
            real = resolve.real
            alias = str(self.dir / "alias/private.txt")
            with mock.patch.object(resolve, "real", side_effect=lambda path:
                                   roots.pairs[0][0] + "/private.txt" if str(path).replace("\\", "/").lower() ==
                                   alias.replace("\\", "/").lower() else real(path)):
                self.assertEqual([m for m, _ in self.audit(self.wrapper("Get-Content " + alias))[2]], [codex.SECRET_READ])

    def test_registry_failure_is_an_audit_error_not_secret_reach(self):
        from room import registry, resolve
        with mock.patch.object(resolve, "_homes", side_effect=registry.RegistryError("fixture registry unavailable")):
            _, _, got = self.audit(self.wrapper("Get-Content safe.txt"))
        self.assertEqual([m for m, _ in got], [codex.SECRET_READ_ERROR])
        self.assertIn("registry unavailable", got[0][1]["error"])


class ReplyEvidence(unittest.TestCase):
    """The answer to an approval is recorded where it is WRITTEN, not only where it is decided: an accept the app-server
    never received reads as a hang (REV 267165). A failed write is a loud row, never a swallowed CodexError."""

    def rig(self, method, on_request, stdin=None):
        lines = [json.dumps({"id": 7, "method": method, "params": {"itemId": "it1", "turnId": "t1"}}).encode() + b"\n"]
        done = threading.Event()

        class Wire:
            def readline(self):
                if lines:
                    return lines.pop(0)
                done.wait(5)                    # the reader stays up until the test has seen its notifications
                return b""
        proc = types.SimpleNamespace(stdin=stdin or io.BytesIO(), stdout=Wire(), stderr=io.BytesIO(b""), pid=1,
                                     poll=lambda: None)
        self.addCleanup(done.set)
        seen = []
        rpc = codex.Rpc(["x"], {}, None, lambda m, p: seen.append((m, p)), on_request, popen=lambda argv, **kw: proc)
        return rpc, proc, seen

    def test_an_approval_reply_is_recorded_with_its_id_item_decision_and_size(self):
        rpc, proc, seen = self.rig("item/fileChange/requestApproval", lambda m, p: {"decision": "accept"})
        self.assertTrue(wait_for(lambda: seen))
        method, params = seen[0]
        written = proc.stdin.getvalue()
        self.assertEqual(method, codex.REPLIED)
        self.assertEqual((params["id"], params["itemId"], params["decision"], params["bytes"]),
                         (7, "it1", "accept", len(written)))
        self.assertEqual(json.loads(written), {"id": 7, "result": {"decision": "accept"}})
        row = codex.room_events("c1", method, params, 2)[0]
        self.assertEqual((row["meta"]["event"], row["meta"]["decision"], row["meta"]["item_id"], row["meta"]["bytes"]),
                         ("replied", "accept", "it1", len(written)))

    def test_a_failed_write_is_a_loud_row_and_does_not_raise(self):
        class Dead:
            def write(self, data):
                raise OSError("broken pipe")
            flush = write
        rpc, proc, seen = self.rig("item/fileChange/requestApproval", lambda m, p: {"decision": "accept"}, Dead())
        self.assertTrue(wait_for(lambda: seen))
        method, params = seen[0]
        self.assertEqual((method, params["id"], params["itemId"]), (codex.REPLY_FAILED, 7, "it1"))
        self.assertIn("broken pipe", params["error"])
        row = codex.room_events("c1", method, params)[0]
        self.assertEqual(row["meta"]["event"], "reply_failed")
        self.assertIn("never saw the answer", row["body"])

    def test_an_error_reply_to_an_approval_is_recorded_as_one(self):
        def boom(method, params):
            raise RuntimeError("ladder down")
        rpc, proc, seen = self.rig("item/commandExecution/requestApproval", boom)
        self.assertTrue(wait_for(lambda: seen))
        self.assertEqual((seen[0][0], seen[0][1]["error"]), (codex.REPLIED, "ladder down"))
        self.assertNotIn("decision", seen[0][1])

    def test_a_reply_s_after_runs_once_the_write_succeeded_and_never_after_a_failed_one(self):
        """oc#282: the steer behind a decline must follow the decline frame on the wire, and never follow a failed write."""
        class Pipe:
            def __init__(self, broken):
                self.broken, self.data = broken, b""

            def write(self, d):
                if self.broken:
                    raise OSError("broken pipe")
                self.data += d

            def flush(self):
                pass
        for broken in (False, True):
            with self.subTest(broken=broken):
                pipe, ran = Pipe(broken), []
                reply = codex.Reply(decision="decline")
                reply.after = lambda rpc: ran.append((rpc, pipe.data))
                rpc, _, seen = self.rig("item/commandExecution/requestApproval", lambda m, p: reply, pipe)
                self.assertTrue(wait_for(lambda: seen))
                time.sleep(0.2)
                self.assertEqual(len(ran), 0 if broken else 1)
                if not broken:
                    self.assertIs(ran[0][0], rpc)                                       # the Rpc that wrote it
                    self.assertIn(b'"decline"', ran[0][1])                              # and already written

    def test_a_request_that_is_not_an_approval_adds_no_row(self):
        rpc, proc, seen = self.rig(codex.ELICIT, lambda m, p: {"action": "accept", "content": {}, "_meta": None})
        self.assertTrue(wait_for(lambda: proc.stdin.getvalue()))
        self.assertEqual(seen, [])


class DenialSteer(ChairRig):
    """oc#282: the approval reply carries only the decision, so a Codex chair denied by the room saw "rejected by user"
    and nothing of the verdict's reason. The room steers the reason into the declined turn, after the decline is written.
    This proves the protocol and the order on the fake; that a real model reads it is shown by a real chair's next deny."""
    REASON = "command is 14907 bytes, over the 2000-byte cap. Put the script under _scratch and run that, or split it."

    def steers(self):
        return [r for r in self.records() if r.get("request") == "turn/steer"]

    def stub(self, running="turn-1"):
        """A chair with no process: its Rpc is a recorder, for the guards that need a state a live fake can't hold."""
        c = self.chair()
        calls = []

        def request(method, params, **kw):
            calls.append((method, params))
            if isinstance(self.answer, Exception):
                raise self.answer
            return {}
        c.rpc, c.thread_id, c.turn_id, c.state = types.SimpleNamespace(request=request, close=lambda: None), "thr-1", running, "busy"
        c.on_event = lambda *a: calls.append(("event", a[1], a[2]))
        return c, calls

    PARAMS = {"threadId": "thr-1", "turnId": "turn-1", "itemId": "it-1"}

    def test_a_denied_shell_command_gets_its_reason_steered_into_its_turn_after_the_decline(self):
        self.env["FAKE_HOLD_TURN"] = "1"
        c = self.chair()
        c.start()
        self.answer = {"decision": "deny", "rung": "L1", "reason": self.REASON}
        self.run_turn(c, "SHELL:git push")
        recs = self.records()
        ask = next(r for r in recs if r.get("server_request") == "item/commandExecution/requestApproval")
        self.assertEqual(ask["reply"], {"decision": "decline"})               # the verdict and the reply are unchanged
        steer = self.steers()
        self.assertEqual(len(steer), 1)
        self.assertLess(next(i for i, r in enumerate(recs) if "reply_frame" in r), recs.index(steer[0]))   # decline first
        self.assertEqual((steer[0]["params"]["threadId"], steer[0]["params"]["expectedTurnId"]),
                         ("thr-1", ask["params"]["turnId"]))
        text = steer[0]["params"]["input"][0]["text"]
        self.assertIn(self.REASON, text)                                       # verbatim, fix included
        self.assertIn("exec-1", text)
        self.assertIn("not approved", text)
        self.assertIn(codex.STEERED, self.events)

    def test_an_allowed_command_is_never_steered(self):
        c = self.chair()
        c.start()
        self.answer = "allow"
        self.run_turn(c, "SHELL:git status")
        self.assertEqual(self.steers(), [])
        self.assertNotIn(codex.STEERED, self.events)

    def test_the_adapters_own_declines_steer_their_real_why_and_invent_no_fix(self):
        self.env["FAKE_HOLD_TURN"] = "1"
        c = self.chair()
        c.start()
        self.run_turn(c, "PATCH_UNSEEN")
        self.answer = RuntimeError("the ladder broke: secret detail")
        self.run_turn(c, "SHELL:git push")
        said = [s["params"]["input"][0]["text"] for s in self.steers()]
        self.assertEqual(len(said), 2)
        self.assertIn("complete patch unavailable for this thread, turn and item", said[0])
        self.assertIn("ladder failed (RuntimeError)", said[1])
        self.assertNotIn("secret detail", said[1])

    def test_a_denied_patch_names_the_path_and_the_verdicts_reason(self):
        self.env["FAKE_HOLD_TURN"] = "1"
        c = self.chair()
        c.start()
        target = str(self.dir / "new.txt")
        self.answer = {"decision": "deny", "rung": "L2", "reason": "outside your tree"}
        self.run_turn(c, "PATCH:" + target)
        self.assertIn(f"{target}: outside your tree", self.steers()[0]["params"]["input"][0]["text"])

    def test_a_verdict_with_no_reason_says_only_the_rung(self):
        c, calls = self.stub()
        c.judge = lambda *a, **kw: {"decision": "deny", "rung": "L3"}
        reply = c._request("item/commandExecution/requestApproval", dict(self.PARAMS, command="git push"))
        reply.after(c.rpc)
        steer = [x for x in calls if x[0] == "turn/steer"]
        self.assertIn("the room's rules declined it at L3.", steer[0][1]["input"][0]["text"])

    def test_only_a_decline_carries_a_steer_and_the_decision_is_never_cancel(self):
        c, _ = self.stub()
        for answer, decision, steered in (("allow", "accept", False), ("deny", "decline", True)):
            with self.subTest(answer=answer):
                c.judge = lambda *a, answer=answer, **kw: {"decision": answer, "rung": "L1", "reason": "r"}
                reply = c._request("item/commandExecution/requestApproval", dict(self.PARAMS, command="ls"))
                self.assertEqual((dict(reply), reply.after is not None), ({"decision": decision}, steered))

    def test_a_steer_that_is_stale_or_unaddressable_is_skipped_and_logged_without_a_retry(self):
        cases = {"another app-server": lambda c: setattr(c, "rpc", types.SimpleNamespace(request=None, close=lambda: None)),
                 "the turn already completed": lambda c: c._done.add("turn-1"),
                 "another turn is running": lambda c: setattr(c, "turn_id", "turn-9"),
                 "the chair is dead": lambda c: setattr(c, "state", "failed")}
        for name, stale in cases.items():
            with self.subTest(name):
                c, calls = self.stub()
                rpc = c.rpc
                stale(c)
                c._steer_denial(rpc, self.PARAMS, "why")
                self.assertEqual([x for x in calls if x[0] == "turn/steer"], [])
                self.assertRegex(calls[-1][2]["outcome"], "^skipped")
        for name, params in (("no turn", {"threadId": "thr-1", "itemId": "i"}),
                             ("another thread", dict(self.PARAMS, threadId="thr-2"))):
            with self.subTest(name):
                c, calls = self.stub()
                c._steer_denial(c.rpc, params, "why")
                self.assertEqual([x[0] for x in calls], ["event"])

    def test_a_failed_steer_is_one_row_with_no_reason_and_no_retry(self):
        c, calls = self.stub()
        self.answer = codex.NoReply("turn/steer", 30, "")
        c._steer_denial(c.rpc, self.PARAMS, "the secret reason text")
        self.assertEqual([x[0] for x in calls], ["turn/steer", "event"])
        self.assertRegex(calls[1][2]["outcome"], "^steer failed: NoReply$")
        self.assertEqual(set(calls[1][2]), {"itemId", "turnId", "outcome"})
        self.assertNotIn("secret reason", json.dumps(codex.room_events("x1", codex.STEERED, calls[1][2])))

    def test_a_vendor_error_that_echoes_the_refusal_text_stays_out_of_the_row(self):
        """REV 294400: a regex cannot make arbitrary vendor text safe, so the row carries the exception class alone."""
        c, calls = self.stub()
        self.answer = codex.CodexError("turn/steer: bad input: ROOM DENIED the call because the plumbing is unplugged")
        c._steer_denial(c.rpc, self.PARAMS, "because the plumbing is unplugged")
        row = codex.room_events("x1", codex.STEERED, calls[-1][2])[0]
        self.assertEqual(calls[-1][2]["outcome"], "steer failed: CodexError")
        self.assertNotIn("plumbing", json.dumps(row))


class HandshakeRetry(ChairRig):
    """cc10, oc g57 room:39970 and g58 40065: at the 12:50Z restart cxc2's resume hung at initialize, the chair was
    declared gone, and the REV seat stayed down unseen (room:39189). A handshake with no reply gets ONE more
    app-server; nothing is committed before it answers. Only the final failure says the chair is gone."""

    def setUp(self):
        super().setUp()
        self.procs = []
        for name in ("RPC_TIMEOUT_S", "INIT_TIMEOUT_S"):
            patch = mock.patch.object(codex, name, 1)
            patch.start()
            self.addCleanup(patch.stop)

    def popen(self, argv, **kw):
        self.procs.append(super().popen(argv, **kw))
        return self.procs[-1]

    def hang(self, method, n):
        return f"{method}:{self.dir / 'hangs.txt'}:{n}"

    def test_one_silent_handshake_gets_one_more_app_server_and_the_chair_comes_up(self):
        c = self.chair(FAKE_HANG=self.hang("initialize", 1))
        self.assertEqual((c.start(), c.state), ("thr-1", "idle"))
        self.assertEqual(len(self.procs), 2)
        self.assertTrue(wait_for(lambda: self.procs[0].poll() is not None), "the silent app-server is stopped")
        self.assertIsNone(self.procs[1].poll())
        self.assertEqual((self.events.count(codex.RETRYING), self.events.count(codex.FAILED)), (1, 0))

    def test_the_retry_row_says_retrying_and_never_gone(self):
        row, = codex.room_events("x1", codex.RETRYING, {"why": "initialize: no reply in 30s", "stderr": ["w"]})
        self.assertIn("initialize: no reply in 30s; retrying once", row["body"])
        self.assertNotIn("gone", row["body"])
        self.assertEqual(row["meta"]["event"], "retrying")

    def test_a_second_silent_handshake_fails_the_start_and_leaves_no_app_server(self):
        c = self.chair(FAKE_HANG=self.hang("initialize", 2))
        with self.assertRaises(codex.CodexError) as cm:
            c.start()
        self.assertIn("initialize: no reply", str(cm.exception))
        self.assertEqual((c.state, len(self.procs)), ("failed", 2))
        self.assertTrue(wait_for(lambda: all(p.poll() is not None for p in self.procs)))
        self.assertEqual((self.events.count(codex.RETRYING), self.events.count(codex.FAILED)), (1, 1))

    def test_the_final_silence_names_free_ram(self):
        """A starved box answered initialize at 145 s (room:197015): the failure carries the free RAM, so the next one shows why."""
        with mock.patch.object(codex.shim, "free_ram", return_value=int(1.1 * 2**30)):
            c = self.chair(FAKE_HANG=self.hang("initialize", 2))
            with self.assertRaises(codex.NoReply) as cm:
                c.start()
        self.assertIn("initialize: no reply in 1s (1.1 GiB RAM free)", str(cm.exception))

    def test_an_unreadable_ram_figure_never_masks_the_timeout(self):
        with mock.patch.object(codex.shim, "free_ram", side_effect=OSError("no")):
            c = self.chair(FAKE_HANG=self.hang("initialize", 2))
            with self.assertRaises(codex.NoReply) as cm:
                c.start()
        self.assertEqual(str(cm.exception), "initialize: no reply in 1s")

    def test_initialize_gets_its_own_timeout_and_close_kills_the_tree_by_pid(self):
        seen, request, runs = {}, codex.Rpc.request, []

        def spy(rpc, method, params, timeout=codex.RPC_TIMEOUT_S):
            seen[method] = timeout
            return request(rpc, method, params, timeout)
        real = codex.subprocess.run

        def run(argv, **kw):
            runs.append(argv)
            return real(argv, **kw)
        with mock.patch.object(codex, "INIT_TIMEOUT_S", 180), mock.patch.object(codex.Rpc, "request", spy), \
                mock.patch.object(codex.subprocess, "run", run):
            c = self.chair()
            c.start()
            pid = c.rpc.proc.pid
            c.rpc.close()
        self.assertEqual(seen["initialize"], 180)
        self.assertIn(["taskkill", "/PID", str(pid), "/T", "/F"], runs)

    def test_close_still_kills_when_taskkill_cannot_run(self):
        """Fable F3 (room:198248): an OSError launching taskkill must not escape close and leave the app-server running."""
        for err in (OSError("no taskkill"), codex.subprocess.TimeoutExpired("taskkill", 10)):
            with self.subTest(err=type(err).__name__):
                c = self.chair()
                c.start()
                proc = c.rpc.proc
                with mock.patch.object(codex.subprocess, "run", side_effect=err):
                    c.rpc.close()
                self.assertTrue(wait_for(lambda: proc.poll() is not None), "the app-server is stopped")

    def test_a_silent_resume_is_never_retried(self):
        """thread/resume may already have taken the thread: it fails once, as before."""
        with mock.patch.object(codex, "RESUME_TIMEOUT_S", 1):
            c = self.chair(FAKE_HANG=self.hang("thread/resume", 1))
            with self.assertRaises(codex.CodexError):
                c.start("thr-old")
        self.assertEqual(len(self.procs), 1)
        self.assertNotIn(codex.RETRYING, self.events)

    def test_resume_waits_300s_and_start_120s(self):
        """oc g65 room:48290 on cxc2 48251: two boot resumes timed out at 120 s, so resume alone gets 300 s."""
        seen, request = {}, codex.Rpc.request

        def spy(rpc, method, params, timeout=codex.RPC_TIMEOUT_S):
            seen[method] = timeout
            return request(rpc, method, params, timeout)
        with mock.patch.object(codex.Rpc, "request", spy):
            self.chair().start("thr-old")
            self.chair().start()
        self.assertEqual((seen["thread/resume"], seen["thread/start"]), (300, 120))


class TerminalArchive(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.rows = [
            {"id": "guardian", "parentThreadId": "main", "originator": "tsar-room",
             "source": {"subAgent": {"other": "guardian"}}},
            {"id": "kestrel", "parentThreadId": "main", "originator": "tsar-room",
             "source": {"subAgent": {"thread_spawn": {"parent_thread_id": "main", "depth": 1}}}},
            {"id": "nested", "parentThreadId": "kestrel", "originator": "tsar-room",
             "source": {"subAgent": {"thread_spawn": {"parent_thread_id": "kestrel", "depth": 2}}}},
            {"id": "foreign", "parentThreadId": "main", "originator": "desktop",
             "source": {"subAgent": {"other": "guardian"}}},
            {"id": "unrelated", "parentThreadId": "other", "originator": "tsar-room",
             "source": {"subAgent": {"other": "guardian"}}},
        ]
        self.rpc = types.SimpleNamespace(proc=types.SimpleNamespace(poll=lambda: None), request=self.request)
        self.fleet = codex.Fleet((), lambda _: "", lambda *_: None, validate=False)
        self.results = []
        self.fleet.archive_event = lambda chair, tid, result: self.results.append((chair, tid, result))

    def request(self, method, params, timeout=None):
        self.calls.append((method, params))
        if method == "thread/list":
            self.assertIn("subAgentOther", params["sourceKinds"])
            return {"data": self.rows[:3] if not params.get("cursor") else self.rows[3:],
                    "nextCursor": "page2" if not params.get("cursor") else None}
        return {}

    def test_only_exact_room_descendants_are_archived_deepest_first(self):
        self.fleet.archive_terminal("engi", "main", types.SimpleNamespace(rpc=self.rpc))
        archived = [p["threadId"] for m, p in self.calls if m == "thread/archive"]
        self.assertEqual(archived, ["nested", "guardian", "kestrel", "main"])
        self.assertIn("3 child", self.results[-1][2])

    def test_no_server_waits_for_next_start_and_a_removed_seat_does_not(self):
        self.fleet.archive_terminal("engi", "old")
        self.assertEqual(self.fleet._archive_later["engi"], {"old"})
        self.fleet.archive_waiting("engi", types.SimpleNamespace(thread_id="new", rpc=self.rpc))
        self.assertIn(("thread/archive", {"threadId": "old"}), self.calls)
        self.fleet.archive_terminal("gone", "removed", later=False)
        self.assertNotIn("gone", self.fleet._archive_later)
        self.assertIn("manual sweep", self.results[-1][2])


class FleetWiring(unittest.TestCase):
    """codex.Fleet and its CodexAdapter driving the fake, handle by handle; and the spawn route going through the
    room's Occupancy to the chair's adapter. The ignition's delivery is the room's now (test_occupancy.py)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        env = dict(os.environ, FAKE_LOG=str(self.dir / "fake.jsonl"), CODEX_HOME=str(self.dir / "codex_home"))
        self.made = []

        def factory(chair, cwd, room_url, token, judge, **kw):
            kw.update(validate=False, env=env,
                      popen=lambda argv, **k: subprocess.Popen([sys.executable, str(FAKE), *argv[1:]], **k))
            self.made.append(codex.CodexChair(chair, cwd, room_url, token, judge, **kw))
            return self.made[-1]
        self.fleet = codex.Fleet(("x1",), lambda chair: self.dir / chair / "work",
                                 lambda *a, **k: {"decision": "deny"}, factory=factory, validate=False,
                                 model_of=lambda chair: "gpt-5.6-sol")
        self.x1 = self.fleet.adapter("x1")

    def tearDown(self):
        self.fleet.stop_all()
        self._tmp.cleanup()

    def spawn(self, resume=None, g=1):
        return self.x1.spawn(SpawnRequest("x1", "tok", "http://127.0.0.1:1", resume=resume, generation=g))

    def test_spawn_state_deliver_and_resume(self):
        echo, h = self.spawn()
        self.assertEqual((echo["action"], echo["session_id"]), ("spawn", "thr-1"))
        self.assertTrue((self.dir / "x1" / "work").is_dir())
        self.assertEqual(self.x1.state(h), "idle")
        self.assertTrue(self.x1.deliver(h, "hello")["turn"].startswith("turn-"))
        again, h2 = self.spawn(resume="thr-1")
        self.assertEqual((again["action"], again["session_id"]), ("resume", "thr-1"))
        self.assertIsNot(h2, h)

    def test_a_predecessor_still_live_on_its_own_rpc_is_not_the_current_occupant_once_a_successor_is_promoted(self):
        """oc#282 (REV 294400): the same Rpc, thread and turn are not proof of the current occupant; the fleet's
        `current` answers per generation, and the steer asks it at post-send time."""
        current = [1]
        self.fleet.current = lambda chair, generation: generation == current[0]
        _, old = self.spawn(g=1)
        _, new = self.spawn(g=2)
        self.assertEqual((old.is_current(), new.is_current()), (True, False))
        current[0] = 2                                                         # the successor is promoted
        self.assertEqual((old.is_current(), new.is_current()), (False, True))
        old.turn_id, old.state = "turn-1", "busy"
        calls = []
        old.rpc.request = lambda *a, **k: calls.append(a)                      # the real Rpc, so tearDown still stops its child
        old.on_event = lambda *a: calls.append(a[1:])
        old._steer_denial(old.rpc, {"threadId": old.thread_id, "turnId": "turn-1", "itemId": "i"}, "why")
        self.assertEqual([c[0] for c in calls], [codex.STEERED])               # no turn/steer, only the skip row
        self.assertRegex(calls[0][1]["outcome"], "^skipped: .*current occupant")

    def test_the_fleet_hands_each_spawn_the_chairs_browser_permission_and_a_holder_must_pass_the_gate(self):
        """orch#228 route A: browser_of is read at each spawn. Default False is the launch every chair had before. A holder is
        launched with the plugin set, and the fake app-server (no plugin table) fails its effective-config gate loudly."""
        self.spawn()
        self.assertFalse(self.made[-1].browser)
        self.fleet.browser_of = lambda chair: True
        with self.assertRaises(AdapterError) as cm:
            self.spawn(g=2)
        self.assertTrue(self.made[-1].browser)
        self.assertIn("plugins", str(cm.exception))      # the features gate names it first: the fake reports plugins off

    def test_the_ignition_names_the_chair_its_roles_and_its_tree(self):
        from room import adapter
        text = adapter.ignition("x1", "HARNESS_tsar", (), "C:/w", "tsar")
        for part in ("chair x1", "arc HARNESS_tsar", "project tsar", "Roles: none", "do not hold DESK", "C:/w"):
            self.assertIn(part, text)
        self.assertIn("You hold DESK", adapter.ignition("x1", "A", ("DESK",), "C:/w", "tsar"))

    def test_the_ignition_carries_only_the_chair_s_facts_and_the_file_the_rules(self):
        """occ `_64` #2: one policy is written once. The rules every chair shares are in chair_instructions.md."""
        from room import adapter
        text, rules = adapter.ignition("x1", "A", (), "C:/w", "tsar"), codex.room_instructions()
        for rule in ("A deny is final", "escalation waits for the room's answer", "Stay in your working tree", "mcp__room__inbox",
                     "one shell command per call"):
            self.assertIn(rule, rules)
            self.assertNotIn(rule, text)
        for rule in ("held original continues in place without a retry", "retry only the exact call named in that record once",
                     "The owner's written go can also release work a completed deny blocked", "any new deny stops that attempt and goes back to the owner",
                     "chimichanga counts only when it names the blocked work or deny"):
            self.assertIn(rule, rules)

    def test_a_chair_it_does_not_hold_is_refused(self):
        with self.assertRaises(AdapterError):
            self.fleet.adapter("c1")
        with self.assertRaises(AdapterError):
            self.x1.deliver(None, "no app-server yet")

    def test_the_fleet_makes_one_adapter_per_chair(self):
        self.assertIs(self.fleet.adapter("x1"), self.x1)

    def test_plain_start_and_recover_use_the_current_row_exe_in_check_launch_and_echo(self):
        candidate = {**codex.MANIFEST, "exe": r"D:\candidate\codex.exe", "exe_sha256": "A" * 64,
                     "schema_sha256": "B" * 64}
        selected = [candidate]
        self.fleet.manifest_of = lambda chair: selected[0]
        checked = []
        original = self.x1._check
        self.x1._check = lambda manifest=None: (checked.append(manifest), original(manifest))
        first, _ = self.spawn()
        self.assertEqual(first["exe"], {"path": candidate["exe"], "sha256": candidate["exe_sha256"]})
        self.assertIs(self.made[-1].manifest, candidate)
        selected[0] = codex.MANIFEST
        resumed, _ = self.spawn(resume=first["session_id"], g=2)
        fresh, _ = self.spawn(g=3)
        self.assertEqual([r["exe"]["path"] for r in (first, resumed, fresh)],
                         [candidate["exe"], codex.MANIFEST["exe"], codex.MANIFEST["exe"]])
        self.assertEqual(checked, [candidate, codex.MANIFEST, codex.MANIFEST])

    def test_a_stopped_chair_reads_gone_and_the_fleet_stops_what_it_started(self):
        _, h = self.spawn()
        _, h2 = self.spawn(g=2)
        self.x1.stop(h)
        self.assertEqual((self.x1.state(h), self.x1.state(h2)), ("gone", "idle"))
        self.fleet.stop_all()
        self.assertEqual(self.x1.state(h2), "gone")

    def test_the_spawn_route_takes_the_chair_s_adapter(self):
        """The owner's click on a Codex chair: the token is minted for the chair's generation and handed to the chair's
        adapter; the Claude chair's adapter is never called; the stream says the adapter's host, app-server."""
        from room import db, mcp
        from room.seating import Seating
        from room.server import make_server
        from room.store import Store
        import threading, urllib.request, urllib.error
        store, log = Store(), db.Log(self.dir / "room.db")
        chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        room = mcp.Room(store, log, "T_arc", chairs=chairs, relay_root=self.dir)
        seating = Seating(self.dir / "seating.json", chairs=("c1", "x1"), arc="T_arc", witness=lambda chair: None)
        got, panes, stopped = [], [], []

        class Stub:
            host, fail = "app-server", None

            def spawn(self, req):
                got.append(req)
                if self.fail:
                    raise self.fail
                return ({"chair": req.chair, "action": "resume" if req.resume else "spawn", "session_id": "thr-9",
                         "workspace": "w", "pid": 7, "at": "t", "rollout": "C:/r/rollout-thr-9.jsonl"},
                        f"handle-g{req.generation}")

            def state(self, handle):
                return "idle"

            def stop(self, handle, others=()):
                stopped.append(handle)

        class Pane:
            host = "pane"

            def spawn(self, req):
                panes.append(req)
        stub = Stub()
        srv = make_server(store, "browser-token", port=0, room=room, chairs=chairs, seating=seating,
                          adapters={"x1": stub, "c1": Pane()})
        port = srv.server_address[1]
        srv.origin = f"http://127.0.0.1:{port}"
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def raw(body):
            r = urllib.request.Request(f"http://127.0.0.1:{port}/api/chair/spawn", method="POST",
                                       data=json.dumps(body).encode(),
                                       headers={"Content-Type": "application/json", "X-Room-Token": "browser-token"})
            try:
                with urllib.request.urlopen(r) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        def post(body):
            """oc#242: the POST is 202 and the job's one result is the answer -> (200 | the refusal's status, echo | refusal)."""
            status, out = raw(body)
            self.assertEqual(status, 202, out)
            self.assertTrue(wait_for(lambda: (srv.spawnjobs.report()["latest"].get("x1") or {}).get("id") == out["accepted"]
                                     and srv.spawnjobs.report()["latest"]["x1"]["state"] != "running"))
            row = srv.spawnjobs.report()["latest"]["x1"]
            return (200, row["echo"]) if row["ok"] else (row["status"], {"detail": row["detail"]})
        try:
            status, echo = post({"chair": "x1"})
            self.assertEqual((status, echo["session_id"], echo["generation"]), (200, "thr-9", 1))
            self.assertEqual(panes, [])
            req = got[-1]
            self.assertEqual((req.chair, req.origin, req.resume, req.generation),
                             ("x1", f"http://127.0.0.1:{port}", None, 1))
            self.assertEqual(req.token, chairs._tokens["x1.g1"])                # this generation's credential
            spawned = [e for e in store.events.values() if (e.get("meta") or {}).get("event") == "spawn"]
            self.assertIn("app-server up", spawned[-1]["body"])
            self.assertEqual(spawned[-1]["meta"]["rollout"], "C:/r/rollout-thr-9.jsonl")    # cc2 `_117`'s reader
            self.assertEqual(seating.last("x1")["session_id"], "thr-9")
            status, _ = post({"chair": "x1", "resume": True})
            self.assertEqual((status, got[-1].resume, got[-1].generation), (200, "thr-9", 1))   # a resume keeps g
            self.assertEqual(stopped, ["handle-g1"])                            # the resumed occupant's old handle
            status, echo = post({"chair": "x1"})
            self.assertEqual((status, echo["generation"]), (200, 2))            # a fresh spawn takes the next one
            self.assertEqual(chairs.generations("x1"), {2})                     # and every older credential is gone
            stub.fail = AdapterError("codex at X is sha256 A; the manifest pins B")
            status, body = post({"chair": "x1"})
            self.assertEqual(status, 502)
            self.assertIn("the manifest pins", body["detail"])
        finally:
            srv.shutdown(); srv.server_close()
            log.close()


class OrphanLedger(ChairRig):
    """oc#104 slice 2: every app-server's identity is on disk before it is spoken to, and closed only on a proven exit;
    the next boot ends an earlier boot's open ones by identity, on one handle (64608, 35956, 50668 on 9-26)."""

    def setUp(self):
        super().setUp()
        self.path = self.dir / "state" / "codex_appservers.json"

    def rows(self):
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def sleeper(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (p.kill(), p.wait(5)))
        return p

    def test_an_app_server_is_recorded_before_it_is_spoken_to_and_closed_when_it_exits(self):
        ledger, seen = codex.Ledger(self.path, "b1"), []
        spoken = self.popen

        def popen(argv, **kw):
            p = spoken(argv, **kw)
            seen.append(p)
            return p
        self.popen = popen
        c = self.chair()
        c.track = ledger.track("x1", 3)
        c.start()
        (row,) = self.rows().values()
        self.assertEqual((row["pid"], row["chair"], row["generation"], row["boot_id"]), (seen[0].pid, "x1", 3, "b1"))
        c.stop()
        self.assertEqual(self.rows(), {})                              # the exit is proven, so the record is closed

    def test_an_app_server_whose_identity_cannot_be_recorded_is_stopped_and_the_start_fails(self):
        """cxc2 room:46742 #3: the room never has a live app-server it isn't tracking."""
        seen, spoken = [], self.popen

        def popen(argv, **kw):
            seen.append(spoken(argv, **kw))
            return seen[-1]

        class Broken:
            def record(self, proc):
                raise OSError("disk full")
        self.popen = popen
        c = self.chair()
        c.track = Broken()
        with self.assertRaises(codex.CodexError) as cm:
            c.start()
        self.assertIn("could not be recorded", str(cm.exception))
        self.assertIsNotNone(seen[0].poll())                           # stopped, not left running

    def test_the_sweep_ends_an_earlier_boot_s_live_app_server_by_identity(self):
        p = self.sleeper()
        codex.Ledger(self.path, "old").record(p, "x1", 8)
        (row,) = codex.Ledger(self.path, "new").sweep()
        self.assertEqual((row["result"], row["chair"], row["generation"]), ("stopped", "x1", 8))
        self.assertIsNotNone(p.poll())
        self.assertEqual(self.rows(), {})

    def test_a_reused_pid_is_never_killed_and_its_record_is_closed(self):
        p = self.sleeper()
        key = codex.Ledger(self.path, "old").record(p, "x1", 8)
        rows = self.rows()
        rows[key]["created"] += 1                                      # the same pid, another process's birth
        self.path.write_text(json.dumps(rows), encoding="utf-8")
        (row,) = codex.Ledger(self.path, "new").sweep()
        self.assertEqual(row["result"], "reused")
        self.assertIsNone(p.poll())                                    # untouched
        self.assertEqual(self.rows(), {})

    def test_an_identity_that_cannot_be_read_is_unproven_not_a_reuse(self):
        """cxc2 room:47440: a failed creation-time read keeps the row and the process, so that chair is skipped."""
        p = self.sleeper()
        codex.Ledger(self.path, "old").record(p, "x1", 8)
        seam = "created_at" if sys.platform == "win32" else "_created_at"   # the name each platform's end_by_identity reads
        with mock.patch.object(codex.shim, seam, return_value=None):
            (row,) = codex.Ledger(self.path, "new").sweep()
        self.assertTrue(row["result"].startswith("NOT"), row["result"])
        self.assertIsNone(p.poll())                                    # untouched
        self.assertEqual(len(self.rows()), 1)                          # kept for the next boot

    def test_this_boot_s_own_app_servers_are_not_swept(self):
        p = self.sleeper()
        codex.Ledger(self.path, "b1").record(p, "x1", 8)
        self.assertEqual(codex.Ledger(self.path, "b1").sweep(), [])
        self.assertIsNone(p.poll())
        self.assertEqual(len(self.rows()), 1)

    def test_an_exited_one_is_closed_as_gone(self):
        p = self.sleeper()
        codex.Ledger(self.path, "old").record(p, "x1", 8)
        p.kill()
        p.wait(5)
        (row,) = codex.Ledger(self.path, "new").sweep()
        self.assertEqual(row["result"], "gone")
        self.assertEqual(self.rows(), {})


if __name__ == "__main__":
    unittest.main()
