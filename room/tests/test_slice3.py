"""Slice 3: the L1 rules, the approval ladder, the PreToolUse hook, and the routes around a room chair
(approve, spawn, say, approvals), plus the C3 roster rows. No real Claude, no real pane: spawn is a stub.

    python -m unittest discover -s room/tests -t .
"""
import http.server
import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import adapter, config, db, mcp, resolve, roomconfig, rules, seating, spawn
from room import hook_pretooluse
from room.adapter import AdapterError, ClaudeAdapter
from room.approve import Approvals, ApprovalError, NO_DECIDER_DENY
from room.relay import RelayScanner
from room.seating import Seating
from room.server import make_server
from room.spawn import SpawnError
from room.store import Store
from room.tests import hook_room

ARC = "T_arc"
HOOK = pathlib.Path(hook_pretooluse.__file__)


class RulesCases(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.ws = self.tmp / "chairs" / "c1" / "work"
        self.ws.mkdir(parents=True)
        self.r = rules.Rules(config.RULES)          # the shipped rules.toml, not a copy

    def tearDown(self):
        self._tmp.cleanup()

    def ev(self, tool, **ti):
        return self.r.evaluate(tool, ti, str(self.ws), str(self.ws))

    def test_the_shipped_file_parses(self):
        self.assertIsNotNone(self.r.current(), self.r.error)
        self.assertIsNone(self.r.error)

    def test_sweep_commit_key_requires_a_nonempty_command(self):
        row = '[[rule]]\nclass="sweep"\ndisposition="deny"\nwhy="why"\n'
        for value in ("true", "false"):
            for command in ('', 'command=""\n', 'command="  "\n'):
                with self.subTest(value=value, command=command), self.assertRaisesRegex(
                        rules.RulesError, "sweep_commit requires a nonempty command"):
                    rules.parse(row + f'sweep_commit={value}\n' + command)
            parsed = rules.parse(row + f'sweep_commit={value}\ncommand="commit"\n')
            self.assertEqual(parsed["rules"][0]["sweep_commit"], value == "true")

    def test_each_class_gets_its_disposition(self):
        cases = [
            (("Read", {"file_path": r"C:\anywhere\x.py"}), "allow"),
            (("Write", {"file_path": str(self.ws / "a.txt")}), "allow"),
            (("Edit", {"file_path": "rel/a.txt"}), "allow"),                        # relative, inside cwd
            (("Write", {"file_path": str(self.tmp / "outside.txt")}), "escalate"),
            (("Write", {"file_path": str(self.ws / ".." / ".." / "x.txt")}), "escalate"),  # climbs out
            (("Bash", {"command": "git status"}), "allow"),
            (("Bash", {"command": "git status; rm -rf x"}), "deny"),                # a delete, chained or not
            (("Bash", {"command": "rm notes.txt"}), "deny"),                        # the project's deny (oc _264)
            (("Bash", {"command": "git commit -m x"}), "deny"),
            (("Bash", {"command": "git push origin main"}), "deny"),                # no DESK: only DESK pushes
            (("Bash", {"command": "curl http://example.com"}), "allow"),            # a plain GET (oc#267)
            (("Bash", {"command": "curl -d x http://example.com"}), "escalate"),    # sends data out
            (("PowerShell", {"command": "Stop-Process -Id 4"}), "escalate"),
            (("Agent", {"prompt": "go"}), "allow"),                                 # no spend row any more
            (("mcp__room__say", {"to": "oc", "body": "hi"}), "allow"),
            (("SomeNewTool", {}), "allow"),                                         # no rule asks: allowed (oc#267)
        ]
        for (tool, ti), want in cases:
            with self.subTest(tool=tool, ti=ti):
                self.assertEqual(self.ev(tool, **ti)["disposition"], want)

    def test_the_project_denies_ride_into_the_room(self):
        """oc _240: a chair launches without the project settings source, so git reset (any form) and sudo are
        denied by the room itself."""
        for cmd in ("git reset HEAD~1", "git reset --hard", "git reset --soft abc", "git  reset", "git status; git reset x",
                    "sudo ls", "echo x && sudo rm y"):
            with self.subTest(cmd=cmd):
                v = self.ev("Bash", command=cmd)
                self.assertEqual(v["disposition"], "deny", v)
                self.assertIn("the project's deny", v["why"])
        for cmd in ("git status", "cat reset.txt", "git log --grep=reset"):
            with self.subTest(control=cmd):
                self.assertNotEqual(self.ev("Bash", command=cmd)["disposition"], "deny")

    def test_deletes_and_git_clean_are_denied_not_escalated(self):
        """oc _264, occ _58: the project denies them flatly, so oc may not allow them at L2."""
        for tool, cmd in (("Bash", "rm notes.txt"), ("Bash", "rm -rf build"), ("Bash", "rmdir x"),
                          ("PowerShell", "Remove-Item x.txt"), ("PowerShell", "del x"), ("PowerShell", "ri x"),
                          ("Bash", "git clean -fd"), ("Bash", "git status && git clean -x")):
            with self.subTest(cmd=cmd):
                v = self.ev(tool, command=cmd)
                self.assertEqual(v["disposition"], "deny", v)
                self.assertIn("the project's deny", v["why"])
        self.assertEqual(self.ev("Bash", command="git stash")["disposition"], "escalate")          # still destructive
        self.assertNotEqual(self.ev("Bash", command="cat rm.txt")["disposition"], "deny")          # a word, not a verb

    def test_reading_and_moving_around_needs_nobody(self):
        """oc _264: every PowerShell navigate or read escalated, one round trip each. Since oc#267 nothing that no rule
        names asks, in the tree or out of it."""
        (self.ws / "row6").mkdir()
        for cmd in ("Set-Location row6", "cd row6", "Push-Location row6", "Pop-Location", "Test-Path row6",
                    "Get-Item row6", "Resolve-Path row6", "git remote -v", "git remote", "git remote show origin",
                    "git tag -l", "git describe", "Set-Location ..\\..", "git remote add origin x", "cd C:\\"):
            with self.subTest(cmd=cmd):
                v = self.ev("PowerShell", command=cmd)
                self.assertEqual((v["disposition"], v["class"], v["rule"]), ("allow", "default", "default"), v)

    def test_every_verdict_carries_a_why(self):
        for tool, ti in (("Read", {"file_path": "x"}), ("Bash", {"command": "git commit"}), ("Nope", {})):
            self.assertTrue(self.ev(tool, **ti)["why"].strip())

    def test_builtins_deny_questions_config_and_secrets(self):
        self.assertEqual(self.ev("AskUserQuestion", questions=[])["disposition"], "deny")
        self.assertIn("mcp__room__ask", self.ev("AskUserQuestion")["why"])
        self.assertEqual(self.ev("EnterPlanMode")["disposition"], "deny")
        self.assertEqual(self.ev("Write", file_path=str(self.ws / "CLAUDE.md"))["class"], "config surface")
        # oc#267: a config edit, and a shell command that reaches one, are each ONE plain @OC ask the chair executes itself
        self.assertEqual(self.ev("Edit", file_path=str(self.ws / ".claude" / "settings.json"), old_string="a",
                                 new_string="b")["disposition"], "escalate")
        v = self.ev("Bash", command="cat ~/.claude/settings.json")
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "config surface"), v)
        self.assertEqual(self.ev("Read", file_path=str(config.STATE / "chair_tokens.json"))["class"], "secret")
        self.assertEqual(self.ev("Read", file_path=str(self.ws / "CLAUDE.md"))["disposition"], "allow")  # reading rules is fine

    @mock.patch.object(config, "PROJECT_DIR", config.REPO)          # a worktree run inherits the daemon's, which exempts REPO
    def test_a_read_only_tool_may_read_a_config_surface_a_writer_may_not(self):
        """fable F1: refusing Grep/Glob/LS on CLAUDE.md tells a chair it may not LOOK at the rules it is
        held to. Writers and shell commands that reach it escalate as one plain ask (oc#267); secrets are denied to
        everyone (below)."""
        cfg = str(config.REPO / ".claude" / "settings.json")
        r = rules.Rules(config.RULES)
        ev = lambda tool, **ti: r.evaluate(tool, ti, str(self.ws), str(self.ws))
        for tool, key in (("Read", "file_path"), ("Grep", "path"), ("Glob", "path"), ("LS", "path"),
                          ("NotebookRead", "notebook_path")):
            with self.subTest(tool=tool):
                self.assertEqual(ev(tool, **{key: cfg})["disposition"], "allow")
        for tool, key in (("Write", "file_path"), ("Edit", "file_path"), ("NotebookEdit", "notebook_path")):
            with self.subTest(tool=tool):
                self.assertEqual(ev(tool, **{key: cfg})["class"], "config surface")
        self.assertEqual(ev("Bash", command="cat " + cfg)["class"], "config surface")
        # A SECRET is denied to the read-only tools too: that is the line this fix does not cross.
        self.assertEqual(ev("Grep", path=str(config.STATE / "room.token"))["class"], "secret")

    def test_a_chairs_own_absolute_path_is_not_leaving_its_tree(self):
        """fable F2: the workspace was replaced by a space, so `cat <ws>/notes.md` became `cat  /notes.md`
        and the bare `/` read as a root."""
        r = rules.Rules(config.RULES)
        for ws in (str(self.ws), str(self.ws).replace("\\", "/")):
            for cmd in (f"cat {ws}/notes.md", f"ls {ws}", f"grep -n x {ws}/a.py"):
                with self.subTest(cmd=cmd):
                    self.assertEqual(r.evaluate("Bash", {"command": cmd}, str(self.ws), str(self.ws))["disposition"],
                                     "allow")
        self.assertNotIn("/", rules.OWN_TREE)
        self.assertNotIn("\\", rules.OWN_TREE)
        # a path outside C:\projects is only read now (a write there still asks, test_each_class)
        self.assertEqual(r.evaluate("Bash", {"command": "cat /etc/passwd"}, str(self.ws), str(self.ws))["disposition"],
                         "allow")

    def test_no_chair_reads_a_token_by_any_door(self):
        """occ §3: the browser token in state\\, and another chair's settings.json / mcp.json."""
        ws = config.CHAIRS_ROOT / "c1" / "work"
        r = rules.Rules(config.RULES)
        ev = lambda tool, **ti: r.evaluate(tool, ti, str(ws), str(ws))
        state, c2 = config.STATE, config.CHAIRS_ROOT / "c2"
        denied = [
            ("Read", {"file_path": str(state / "room.token")}),
            ("Read", {"file_path": str(state / "chair_tokens.json")}),
            ("Read", {"file_path": str(c2 / "mcp.json")}),
            ("Read", {"file_path": str(c2 / "settings.json")}),
            ("Read", {"file_path": str(ws / ".." / "settings.json")}),        # its own settings: a token too
            ("Bash", {"command": "cat state/*"}),
            ("PowerShell", {"command": "type state\\*"}),
            ("Bash", {"command": "cat ../../c2/settings.json"}),
            ("Bash", {"command": f"type {state}\\room.token"}),
            ("Bash", {"command": f'grep -r "" {os.path.relpath(state, ws)}'}),   # resolves to state\ itself
        ]
        for tool, ti in denied:
            with self.subTest(tool=tool, ti=ti):
                self.assertEqual(ev(tool, **ti)["disposition"], "deny")
        # A path that leaves the tree and holds no secret is a plain read now (oc#267): nobody is asked.
        for cmd in ("cat ~/x", "type C:\\x.txt", "ls /"):
            with self.subTest(cmd=cmd):
                self.assertEqual(ev("Bash", command=cmd)["disposition"], "allow")
        # A synthetic chairs path retains the raw secret-word fence even inside the workspace.
        self.assertEqual(ev("Bash", command="cat _scratch/chairs/c2/mcp.json")["disposition"], "deny")
        # A chair naming its own workspace, in either slash style, is not a secret read.
        self.assertEqual(ev("Bash", command=f"ls {ws}")["disposition"], "allow")
        self.assertEqual(ev("Bash", command=f"ls {str(ws).replace(chr(92), '/')}")["disposition"], "allow")
        self.assertEqual(ev("Read", file_path=str(ws / "notes.md"))["disposition"], "allow")

    def test_no_rules_edit_can_lift_a_builtin(self):
        p = self.tmp / "rules.toml"
        p.write_text('[[rule]]\nclass = "x"\ntool = ["*"]\ndisposition = "allow"\nwhy = "everything"\n', encoding="utf-8")
        r = rules.Rules(p)
        self.assertEqual(r.evaluate("Read", {"file_path": "x"}, str(self.ws))["disposition"], "allow")
        self.assertEqual(r.evaluate("AskUserQuestion", {}, str(self.ws))["disposition"], "deny")
        # An allow-everything rules.toml cannot lift a config ask: it still escalates (oc#267).
        self.assertEqual(r.evaluate("Write", {"file_path": str(self.ws / "AGENTS.md"), "content": "x"},
                                    str(self.ws))["disposition"],
                         "escalate")

    def test_a_bad_file_is_refused_by_name_and_opens_nothing(self):
        p = self.tmp / "rules.toml"
        r = rules.Rules(p)
        p.write_text('[[rule]]\nclass = "x"\ntool = ["Write"]\ndisposition = "deny"\nwhy = "no"\n', encoding="utf-8")
        self.assertEqual(r.evaluate("Read", {}, ".")["disposition"], "allow")        # no rule: allowed (oc#267)
        self.assertEqual(r.evaluate("Write", {"file_path": "x"}, ".")["disposition"], "deny")
        time.sleep(0.01)
        p.write_text('[[rule]]\nclass = "x"\ntool = ["*"]\ndisposition = "allow"\nwhy = "ok"\nbogus = 1\n', encoding="utf-8")
        os.utime(p, ns=(time.time_ns(), time.time_ns() + 10**9))
        self.assertEqual(r.evaluate("Write", {"file_path": "x"}, ".")["disposition"], "deny")   # last good kept
        self.assertIn("bogus", r.error)
        never = rules.Rules(self.tmp / "missing.toml")
        v = never.evaluate("Read", {}, ".")
        self.assertEqual(v["disposition"], "escalate")
        self.assertIn("unreadable", v["why"])

    def test_parse_refusals_name_what_is_wrong(self):
        for text, word in (('profile = "away"\n', "away"), ("hold_s = 9999\n", "hold_s"), ("x = 1\n", "x"),
                           ('[[rule]]\nclass = "c"\ndisposition = "maybe"\nwhy = "w"\ntool = ["*"]\n', "disposition"),
                           ('[[rule]]\nclass = "c"\ndisposition = "allow"\nwhy = "w"\n', "matches nothing")):
            with self.subTest(text=text), self.assertRaises(rules.RulesError) as cm:
                rules.parse(text)
            self.assertIn(word, str(cm.exception))


class FakeTime:
    """A clock that moves only when the ladder sleeps. `on_sleep` runs on the first sleep; a list runs
    one action per sleep, in order."""
    def __init__(self, on_sleep=None):
        self.t, self.sleeps = 0.0, 0
        self.actions = on_sleep if isinstance(on_sleep, list) else ([on_sleep] if on_sleep else [])

    def clock(self):
        return self.t

    def sleep(self, s):
        self.sleeps += 1
        if self.sleeps <= len(self.actions):
            self.actions[self.sleeps - 1]()
        self.t += s


class UpOccupancy:
    """Which room chairs are up; nobody is migrating and nothing is booting."""
    def __init__(self, up):
        self.up = set(up)

    def ref(self, chair, role="current"):
        return types.SimpleNamespace(booting=None, generation=1) if chair in self.up else None

    def boot_ack(self, who, body, event_id):
        return None

    def booting(self, chair, role="current"):
        return None

    def chair_lock(self, chair):
        return threading.RLock()

    def room_owned(self, chair):
        return chair in self.up

    def state(self, chair):
        return "idle"

    def live(self, chair):
        return chair in self.up

    def migrating(self, chair):
        return False

    def say_allowed(self, who, to, body):
        return True

    def relay_seated(self, chair):
        return False


class LadderRig(unittest.TestCase):
    """The ladder's rig, with no tests of its own, so another file can build on it without re-running these."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = pathlib.Path(self._tmp.name)
        self.root = tmp / "relay"
        (self.root / ARC / "inbox").mkdir(parents=True)
        (self.root / ARC / "read").mkdir()
        self.ws = tmp / "work"
        self.ws.mkdir()
        self.outside = str(tmp / "elsewhere.txt")
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        self.chairs.mint("c1")
        self.chairs.mint("oc")          # the bridge is off by default: an ask reaches only a recipient the room itself holds
        self.scanner = RelayScanner(self.store, root=self.root)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=self.root)
        self.store.set_roster([{"instance": "oc", "arc": ARC, "status": "idle"}])
        # OC is a room chair that is up: a relay seat can no longer decide an escalation (R1), so only this one can
        was = roomconfig.freeze(roomconfig.parse(
            '[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n\n'
            '[chairs.c1]\nvendor = "claude"\nroles = ["ENG"]\narc = "T_arc"\n'))
        self.addCleanup(roomconfig.freeze, was)
        self.room.occupancy = self.up = UpOccupancy({"oc"})

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def approvals(self, ft):
        return Approvals(self.room, rules.Rules(config.RULES), workspace_of=lambda c: str(self.ws),
                         clock=ft.clock, sleep=ft.sleep, poll_s=1)

    def call(self, ft, **extra):
        payload = {"tool_name": "Write", "tool_input": {"file_path": self.outside}, "tool_use_id": "tu1",
                   "cwd": str(self.ws), **extra}
        return self.approvals(ft).decide("c1", payload)

    def answer(self, word, author="oc", text="because"):
        """A room answer on the ask in flight: the only form that decides (a relay file never does)."""
        ask = [e for e in self.log.since(0) if e["kind"] == "ask"][-1]
        db.record(self.log, self.store, frm=author, to=["c1"], kind="answer", body=text, arc=ARC, refs=[ask["id"]],
                  meta={"disposition": word} if word else {})

    def relay_answer(self, word, author="oc", text="because"):
        """A relay answer FILE in the old form. Its author is only its filename, so it must never decide anything."""
        item = f"{ARC}/from_c1_to_oc_1.md#D1"             # the number is guessable; nothing needs the file to exist
        block = f"## {item} · {word}\n\n{text}\n" if word else f"{text}\n"
        (self.root / ARC / "inbox" / f"from_{author}_to_c1_1.md").write_text(
            f"---\nrelay-origin: {author}\nrelay-kind: answer\nrelay-answers: {item}\n---\n\n{block}",
            encoding="utf-8")
        self.scanner.scan()


class Ladder(LadderRig):
    def test_L1_allow_is_immediate_and_not_logged(self):
        ft = FakeTime()
        out = self.call(ft, tool_input={"file_path": str(self.ws / "a.txt")})
        self.assertEqual((out["decision"], out["rung"]), ("allow", "L1"))
        self.assertEqual(ft.sleeps, 0)
        self.assertEqual([e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "approval"], [])

    def test_L1_deny_is_logged(self):
        out = self.call(FakeTime(), tool_name="AskUserQuestion", tool_input={})
        self.assertEqual(out["decision"], "deny")
        ev = [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "approval"]
        self.assertEqual(ev[0]["meta"]["rung"], "L1")

    def test_L2_asks_oc_in_the_room_and_an_approve_allows(self):
        ft = FakeTime(on_sleep=lambda: self.answer("approve"))
        out = self.call(ft)
        self.assertEqual((out["decision"], out["rung"]), ("allow", "L2"))
        self.assertIn("because", out["reason"])
        self.assertEqual([e["to"] for e in self.log.since(0) if e["kind"] == "ask"], [["@OC"]])

    def test_a_relay_seat_oc_is_no_decider_and_nothing_is_held_for_its_file(self):
        """R1: with no OC room chair up, a declared or rostered relay `oc` does not count: the call is denied by name."""
        self.up.up.clear()
        out = self.call(FakeTime(on_sleep=lambda: self.relay_answer("approve", author="oc")))
        self.assertEqual((out["decision"], out["rung"], out["reason"]), ("deny", "L2", NO_DECIDER_DENY))

    def test_the_answer_words_map_as_ruled(self):
        for word, want in (("done", "allow"), ("allow", "allow"), ("deny", "deny"), ("withdrawn", "deny"),
                           ("maybe", "deny")):
            with self.subTest(word=word):
                self.tearDown(); self.setUp()
                out = self.call(FakeTime(on_sleep=lambda w=word: self.answer(w)))
                self.assertEqual(out["decision"], want)
                if word == "maybe":
                    self.assertIn("'maybe'", out["reason"])

    def test_deferred_keeps_holding_until_L4(self):
        ft = FakeTime(on_sleep=lambda: self.answer("deferred"))
        out = self.call(ft)
        self.assertEqual((out["decision"], out["rung"]), ("deny", "L4"))
        self.assertIn("no answer in 120s", out["reason"])
        self.assertGreaterEqual(ft.t, 120)

    def test_the_asking_chair_cannot_approve_its_own_ask(self):
        refused = []

        def self_approve():
            ask = [e for e in self.log.since(0) if e["kind"] == "ask"][-1]
            r = mcp.handle(self.room, "c1", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                            "params": {"name": "answer", "arguments": {"ref": ask["id"], "disposition": "approve"}}})
            refused.append(r["result"])
            # and a room answer from the asker that bypassed the tool does not count either
            db.record(self.log, self.store, frm="c1", to=["c1"], kind="answer", body="yes", arc=ARC,
                      refs=[ask["id"]], meta={"disposition": "approve"})
        out = self.call(FakeTime(on_sleep=self_approve))
        self.assertTrue(refused[0]["isError"])
        self.assertIn("your own ask", refused[0]["content"][0]["text"])
        self.assertEqual((out["decision"], out["rung"]), ("deny", "L4"))

    def test_a_withdrawn_escalation_is_never_an_allow(self):
        """oc _934: anyone may withdraw an ask, and a withdrawal never allows. The asker's withdrawal and a bystander's end
        the hold with the deny word too (P37-6 R23a), the same as the target's (L2). The target's approve after it is refused."""
        for by, want in (("c1", ("deny", "L2")), ("c2", ("deny", "L2")), ("oc", ("deny", "L2"))):
            with self.subTest(by=by):
                self.tearDown(); self.setUp()
                out = []

                def withdraw_then_oc_approves(by=by):
                    if out:
                        return
                    ask = [e for e in self.log.since(0) if e["kind"] == "ask"][-1]
                    for chair, args in ((by, {"disposition": "withdrawn", "body": "not needed"}),
                                        ("oc", {"disposition": "approve"})):
                        r = mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                          "params": {"name": "answer", "arguments": dict(ref=ask["id"], **args)}})
                        out.append(r["result"])
                decided = self.call(FakeTime(on_sleep=withdraw_then_oc_approves))
                self.assertFalse(out[0]["isError"], out[0])
                self.assertTrue(out[1]["isError"])
                self.assertIn("already answered", out[1]["content"][0]["text"])
                self.assertEqual((decided["decision"], decided["rung"]), want)
                self.assertIn("denied ask", decided["reason"])           # the withdrawal ended the hold, not the 120 s clock

    def test_a_raw_relay_files_withdrawal_does_not_end_the_hold(self):
        """P37-6 R23a keeps the exclusions: a withdrawal that is only a relay file's name is no identity, and holds to L4."""
        out = self.call(FakeTime(on_sleep=lambda: self.relay_answer("withdrawn", author="c2")))
        self.assertEqual((out["decision"], out["rung"]), ("deny", "L4"))
        self.assertIn("no answer in 120s", out["reason"])

    def test_deferred_then_the_owner_decides(self):
        ft = FakeTime(on_sleep=[lambda: self.answer("deferred"),
                                lambda: self.answer("done", author="jake", text="go ahead")])
        out = self.call(ft)
        self.assertEqual((out["decision"], out["rung"]), ("allow", "L2"))
        self.assertIn("jake approved", out["reason"])

    def test_an_answer_with_no_word_is_a_named_deny(self):
        out = self.call(FakeTime(on_sleep=lambda: self.answer(None)))
        self.assertEqual(out["decision"], "deny")
        self.assertIn("no disposition given", out["reason"])

    def test_an_answer_from_a_third_seat_does_not_count(self):
        out = self.call(FakeTime(on_sleep=lambda: self.answer("approve", author="cc2")))
        self.assertEqual(out["rung"], "L4")

    def test_a_relay_file_never_decides_whoever_its_filename_names(self):
        """R1: a filename is not an identity. A from_<holder> or from_jake answer file, planted by anyone who can write
        the relay folder, neither approves nor denies the held call."""
        for author in ("jake", "oc"):
            with self.subTest(author=author):
                self.tearDown(); self.setUp()
                out = self.call(FakeTime(on_sleep=lambda a=author: self.relay_answer("approve", author=a)))
                self.assertEqual((out["decision"], out["rung"]), ("deny", "L4"))

    def test_an_answer_imported_from_a_relay_file_never_decides_either(self):
        """R1: the Desk import turns a relay file into a room `answer` event (meta.source_file); it carries the same
        filename author, so the ladder skips it as it skips the raw file. A real room answer still decides."""
        ask = self.room._ask("c1", {"to": "oc", "items": ["D1: allow Write?"]}, ask_type="approval")["id"]
        a = self.approvals(FakeTime())
        for who in ("jake", "oc"):
            db.record(self.log, self.store, frm=who, to=["c1"], kind="answer", arc=ARC, body="ok", refs=[ask],
                      meta={"disposition": "approve", "source_file": f"{ARC}/from_{who}_to_c1_9.md"})
        self.assertIsNone(a._answer(ask, "@OC", "c1"))
        db.record(self.log, self.store, frm="oc", to=["c1"], kind="answer", arc=ARC, body="ok", refs=[ask],
                  meta={"disposition": "approve"})
        self.assertEqual(a._answer(ask, "@OC", "c1")[::2], ("approve", "oc"))

    def test_a_room_answer_closes_it_too(self):
        def answer():
            ask = [e for e in self.log.since(0) if e["kind"] == "ask"][-1]
            self.room.call("oc", "answer", {"ref": ask["id"], "disposition": "approve"})
        out = self.call(FakeTime(on_sleep=answer))
        self.assertEqual(out["decision"], "allow")

    def test_no_oc_seated_is_a_loud_deny_and_no_ask_to_the_owner(self):
        """oc 214014: an escalation with no decider is denied by name; it used to go to jake at L3."""
        self.store.set_roster([])
        self.up.up.clear()
        out = self.call(FakeTime())
        self.assertEqual((out["decision"], out["rung"], out["reason"]), ("deny", "L2", NO_DECIDER_DENY))
        self.assertFalse(any(p.name.startswith("from_c1_to_jake_") for p in (self.root / ARC / "inbox").iterdir()))
        self.assertEqual(len([e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "no_decider"]), 1)

    def test_unknown_payload_keys_are_refused_by_name(self):
        with self.assertRaises(ApprovalError) as cm:
            self.approvals(FakeTime()).decide("c1", {"tool_name": "Read", "surprise": 1})
        self.assertIn("surprise", str(cm.exception))

    def test_an_escalated_call_that_RAN_says_so_beside_its_approval(self):
        """Walk observation 4's second half (oc _136): `ran` is the only proof the tool the ladder
        allowed actually executed. An L1 allow stays a counter — every Read would bury the stream."""
        ft = FakeTime(on_sleep=lambda: self.answer("approve"))
        a = self.approvals(ft)
        out = a.decide("c1", {"tool_name": "Write", "tool_input": {"file_path": self.outside}, "tool_use_id": "esc"})
        self.assertEqual(out["decision"], "allow")
        approval = [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "approval"][-1]
        a.saw_post("c1", "esc")
        a.saw_post("c1", "esc")                                    # a second post adds no second row
        ran = [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "ran"]
        self.assertEqual(len(ran), 1)
        self.assertEqual(ran[0]["refs"], [approval["id"]])
        self.assertEqual((ran[0]["meta"]["rung"], ran[0]["meta"]["chair"]), ("L2", "c1"))
        a.decide("c1", {"tool_name": "Read", "tool_input": {}, "tool_use_id": "l1"})
        a.saw_post("c1", "l1")
        self.assertEqual(len([e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "ran"]), 1)

    def test_the_instrument_counts_ran_not_ran_and_disobeyed(self):
        ft = FakeTime()
        a = self.approvals(ft)
        a.decide("c1", {"tool_name": "Read", "tool_input": {}, "tool_use_id": "ran"})
        a.decide("c1", {"tool_name": "Read", "tool_input": {}, "tool_use_id": "blocked"})
        a.decide("c1", {"tool_name": "AskUserQuestion", "tool_input": {}, "tool_use_id": "denied"})
        a.saw_post("c1", "ran")
        a.saw_post("c1", "denied")
        a.saw_post("c2", "blocked")          # another chair's post does not count for c1's call
        a.saw_post("c1", None)
        ft.t += 61
        rep = a.report()
        self.assertEqual((rep["allowed"], rep["allowed_ran"]), (2, 1))
        self.assertEqual(rep["allowed_not_run"], ["blocked"])
        self.assertEqual(rep["denied_but_ran"], ["denied"])
        self.assertEqual(rep["posts_without_decision"], 1)


class Stalls(hook_room.Proving):
    """A room that proves itself, then never answers the call (so the permission ask is genuinely pending)."""

    def real(self, body):
        time.sleep(5)


def run_hook(env_extra, stdin=None, timeout=20):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
    env.update(env_extra)
    t0 = time.monotonic()
    p = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(stdin or {"tool_name": "Read", "tool_input": {}}),
                       capture_output=True, text=True, env=env, timeout=timeout)
    out = json.loads(p.stdout)["hookSpecificOutput"]
    return out["permissionDecision"], out["permissionDecisionReason"], time.monotonic() - t0, p.returncode


class Hook(unittest.TestCase):
    def test_utf8_tool_input_reaches_the_room_without_mojibake(self):
        for command in ("echo §", "echo ASCII"):
            with self.subTest(command=command):
                event = {"tool_name": "Bash", "tool_input": {"command": command}}
                raw = json.dumps(event, ensure_ascii=False).encode("utf-8")
                stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252")
                sent = []

                def answer(path, body, timeout, mark=None):
                    sent.append(body)
                    return 200, b'{"decision":"allow","reason":"ok"}'

                with (mock.patch.object(sys, "stdin", stdin), mock.patch.object(hook_pretooluse.hook_batch, "call", answer),
                      mock.patch.dict(os.environ, hook_room.env("http://127.0.0.1:8787")), mock.patch.object(sys, "stdout", io.StringIO())):
                    self.assertEqual(hook_pretooluse.main(), 0)
                self.assertEqual(sent[0]["tool_input"]["command"], command)

    def test_malformed_utf8_tool_input_is_denied(self):
        stdin = io.TextIOWrapper(io.BytesIO(b'{"tool_name":"Bash","tool_input":{"command":"\xff"}}'),
                                   encoding="cp1252")
        with (mock.patch.object(sys, "stdin", stdin),
              mock.patch.object(hook_pretooluse.hook_batch, "call", return_value=(200, b'{"decision":"allow","reason":"ok"}')) as send,
              mock.patch.dict(os.environ, hook_room.env("http://127.0.0.1:8787")),
              mock.patch.object(sys, "stderr", io.StringIO()), mock.patch.object(sys, "stdout", io.StringIO()) as out):
            self.assertEqual(hook_pretooluse.main(), 0)
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")
        send.assert_not_called()

    def test_the_deadlines_nest_strictly_inside_the_settings_cap(self):
        self.assertEqual(hook_pretooluse.HOOK_DEADLINE_S, config.HOOK_DEADLINE_S)
        self.assertLess(config.HOLD_MAX_S, config.HOOK_DEADLINE_S)
        self.assertLess(config.HOOK_DEADLINE_S, spawn.HOOK_TIMEOUT)
        os.environ["ROOM_HOOK_DEADLINE_S"] = "9999"
        try:
            self.assertEqual(hook_pretooluse.deadline_s(), config.HOOK_DEADLINE_S)   # can only shorten
        finally:
            del os.environ["ROOM_HOOK_DEADLINE_S"]

    def test_a_hung_room_is_an_explicit_deny_before_the_deadline(self):
        d, why, took, rc = run_hook(hook_room.env(hook_room.serve(self, Stalls), ROOM_HOOK_DEADLINE_S="1"))
        self.assertEqual((d, rc), ("deny", 0))
        self.assertIn(hook_pretooluse.PENDING, why)
        self.assertLess(took, 4)

    def test_an_unreachable_room_is_a_deny(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        d, why, _, _ = run_hook(hook_room.env(f"http://127.0.0.1:{port}"))
        self.assertEqual(d, "deny")
        self.assertIn("unreachable", why)

    def test_a_room_url_that_is_not_the_local_room_is_a_deny_before_anything_is_sent(self):
        for bad in ("not a url", "http://room", "https://127.0.0.1:8787", "http://localhost:8787", "http://127.0.0.1",
                    "http://u:p@127.0.0.1:8787", "http://127.0.0.1:8787/?x=1"):
            with self.subTest(url=bad):
                d, why, _, rc = run_hook(hook_room.env(bad))
                self.assertEqual((d, rc), ("deny", 0))
                self.assertIn("not the local room", why)

    def test_any_exception_is_a_deny(self):
        with (mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{}"), encoding="utf-8")),
              mock.patch.object(hook_pretooluse, "_decide", side_effect=RuntimeError("boom")),
              mock.patch.object(sys, "stderr", io.StringIO()), mock.patch.object(sys, "stdout", io.StringIO()) as out):
            self.assertEqual(hook_pretooluse.run(), 0)
        verdict = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(verdict["permissionDecision"], "deny")
        self.assertIn("hook failed", verdict["permissionDecisionReason"])

    def test_missing_env_is_a_deny(self):
        d, why, _, _ = run_hook({})
        self.assertEqual(d, "deny")
        self.assertIn("ROOM_CHAIR_TOKEN", why)

    def test_unreadable_stdin_is_a_deny(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
        p = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")


class Routes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = pathlib.Path(self._tmp.name)
        self.tmp = tmp
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        # A temp relay root and a fake clock, like Ladder's: a route test that reached L2 would otherwise
        # hold the REAL 120 s and hang the suite, and bridge-off would be assumed rather than tested.
        self.root = tmp / "relay"
        (self.root / ARC / "inbox").mkdir(parents=True)
        (self.root / ARC / "read").mkdir()
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=self.root)
        self.seating = Seating(tmp / "seating.json", chairs=("c1",), arc=ARC)
        self.ft = FakeTime()
        self.approvals = Approvals(self.room, rules.Rules(config.RULES), workspace_of=lambda c: str(tmp / "work"),
                                   clock=self.ft.clock, sleep=self.ft.sleep, poll_s=1)
        self.room.on_post = self.approvals.saw_post
        self.spawned, self.fail = [], None

        def fake_spawn(spec):
            self.spawned.append(spec)
            if self.fail:
                raise self.fail
            return {"chair": spec["chair"], "action": "resume" if spec.get("resume") else "spawn",
                    "session_id": spec.get("resume") or "11111111-2222-3333-4444-555555555555", "argv": ["wt.exe"],
                    "files": {}, "wt_window": "room", "workspace": str(tmp / "work"), "pid": 42, "child_pid": 43,
                    "at": "2026-09-21 08:00:00 ET",
                    "runtime": {"key": f"{spec['chair']}.g{spec.get('generation')}", "generation": spec.get("generation"), "dir": str(tmp / "work")}}
        self.stop_fail = None

        def fake_stop(handle, others=()):
            # fake_spawn records a runtime with no process identities, so the default shim.stop could never prove its pane
            # stopped, and R15 (a new spawn or resume over an unproven stop is refused, 409) would refuse every second spawn here.
            if self.stop_fail:
                raise AdapterError(self.stop_fail)
            return {"stopped": handle.get("generation")}
        self.srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs,
                               approvals=self.approvals, seating=self.seating,
                               adapters={"c1": ClaudeAdapter("c1", launch=fake_spawn, stop=fake_stop)})
        self.port = self.srv.server_address[1]
        self.srv.origin = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.log.close()
        self._tmp.cleanup()

    def req(self, path, body=None, headers=None, method="POST"):
        h = {"Content-Type": "application/json", **(headers or {})}
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method, headers=h,
                                   data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def browser(self, path, body):
        return self.req(path, body, {"X-Room-Token": "browser-token"})

    def chair(self, path, body, chair="c1", token=None):
        return self.req(path, body, {"X-Room-Chair": chair, "Authorization": f"Bearer {token or self.chairs.mint(chair)}"})

    def spawn(self, body):
        """POST /api/chair/spawn (oc#242): 202 at once, then the job's ONE terminal event -> (202, the job's latest row)."""
        status, out = self.browser("/api/chair/spawn", body)
        if status != 202:
            return status, out
        def done():
            row = self.srv.spawnjobs.report()["latest"].get(out["chair"]) or {}
            return row.get("id") == out["accepted"] and row.get("state") != "running"
        end = time.monotonic() + 10
        while not done() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(done(), "the spawn job never ended")
        return status, self.srv.spawnjobs.report()["latest"][out["chair"]]

    def test_spawn_mints_a_token_and_passes_it_only_to_the_chair(self):
        status, row = self.spawn({"chair": "c1"})
        self.assertEqual((status, row["state"], row["ok"]), (202, "done", True), row)
        echo = row["echo"]
        for k in ("chair", "action", "pid", "session_id", "at"):      # roster.js SPAWN_ECHO
            self.assertTrue(echo.get(k), k)
        spec = self.spawned[0]
        tok = spec["hook_env"]["ROOM_CHAIR_TOKEN"]
        self.assertTrue(self.chairs.verify("c1", tok))
        self.assertEqual(spec["room_mcp"], {"url": f"{self.srv.origin}/mcp"})       # S3b: no headers; the token rides hook_env only
        self.assertNotIn(tok, json.dumps(echo))                                     # the page never sees it
        self.assertEqual(self.seating.last("c1")["session_id"], echo["session_id"])

    def test_the_spawn_itself_is_in_the_stream(self):
        """Walk observation 1 (oc _136): before this, a spawn wrote seating.json and no event at all."""
        status, row = self.spawn({"chair": "c1"})
        echo = row["echo"]
        self.assertEqual((status, row["ok"]), (202, True), row)
        ev = [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "spawn"]
        self.assertEqual(len(ev), 1)
        m = ev[0]["meta"]
        self.assertEqual((m["chair"], m["action"], m["by"]), ("c1", "spawn", "jake"))
        self.assertEqual((m["session_id"], ev[0]["to"]), (echo["session_id"], ["c1"]))

    def test_resume_uses_the_recorded_session(self):
        status, row = self.spawn({"chair": "c1", "resume": True})                     # nothing to resume yet
        self.assertEqual((status, row["ok"], row["status"]), (202, False, 400), row)
        self.spawn({"chair": "c1"})
        status, row = self.spawn({"chair": "c1", "resume": True})
        self.assertEqual((status, row["echo"]["action"]), (202, "resume"))
        self.assertEqual(self.spawned[-1]["resume"], "11111111-2222-3333-4444-555555555555")

    def test_a_spawn_or_resume_over_an_occupant_that_will_not_stop_is_a_409_and_launches_nothing(self):
        """R15 at the route: the first pane is still the occupant when its stop is not proven, so no second pane is launched."""
        self.assertTrue(self.spawn({"chair": "c1"})[1]["ok"])
        self.stop_fail = "the pane would not die"
        for body in ({"chair": "c1"}, {"chair": "c1", "resume": True}):
            with self.subTest(body=body):
                status, row = self.spawn(body)
                self.assertEqual((status, row["ok"], row["status"]), (202, False, 409), row)
                self.assertIn("not proven stopped", row["detail"] if "detail" in row else json.dumps(row))
                self.assertEqual(len(self.spawned), 1, "a second pane was launched beside the unstopped one")
        self.stop_fail = None
        self.assertTrue(self.spawn({"chair": "c1", "resume": True})[1]["ok"])      # proven: the resume goes on
        self.assertEqual(len(self.spawned), 2)

    def test_the_terminal_diagnostic_reaches_this_spawn_only(self):
        """oc#16 b2: `terminal: true` on the route reaches THIS spawn's spec (a WT pane), and the next spawn has none."""
        self.assertTrue(self.spawn({"chair": "c1", "terminal": True})[1]["ok"])
        self.assertIs(self.spawned[-1].get("terminal"), True)
        self.assertTrue(self.spawn({"chair": "c1"})[1]["ok"])
        self.assertNotIn("terminal", self.spawned[-1])
        status, body = self.browser("/api/chair/spawn", {"chair": "c1", "terminal": "yes"})
        self.assertEqual(status, 400)
        self.assertIn("terminal", body["detail"])

    def test_spawn_refusals(self):
        self.assertEqual(self.req("/api/chair/spawn", {"chair": "c1"})[0], 403)     # no browser token
        self.assertEqual(self.chair("/api/chair/spawn", {"chair": "c1"})[0], 403)   # a chair cannot spawn
        status, body = self.browser("/api/chair/spawn", {"chair": "c1", "cwd": "x"})
        self.assertEqual(status, 400); self.assertIn("cwd", body["detail"])
        self.assertEqual(self.browser("/api/chair/spawn", {"chair": "c9"})[0], 400)
        self.assertEqual(self.spawned, [])
        # What reaches the spawn is ADMITTED: 202, and the refusal is the job's one result with its status (oc#242).
        self.fail = SpawnError("hook missing: x")
        status, row = self.spawn({"chair": "c1"})
        self.assertEqual((status, row["ok"], row["status"], row["error"]), (202, False, 400, "refused"), row)
        self.fail = SpawnError("shim never reported", echo={"chair": "c1", "session_id": "s", "workspace": "w"})
        status, row = self.spawn({"chair": "c1"})
        self.assertEqual((status, row["ok"], row["status"]), (202, False, 502))
        self.assertEqual(row["echo"]["session_id"], "s")

    def test_a_chair_already_starting_is_409_with_the_running_id(self):
        gate = threading.Event()
        real = self.srv.occupancy.spawn
        self.srv.occupancy.spawn = lambda *a, **k: gate.wait(10) and real(*a, **k)
        try:
            status, first = self.browser("/api/chair/spawn", {"chair": "c1"})
            self.assertEqual(status, 202, first)
            status, again = self.browser("/api/chair/spawn", {"chair": "c1"})
            self.assertEqual((status, again["id"]), (409, first["accepted"]))
            self.assertEqual(self.srv.spawnjobs.report()["latest"]["c1"]["state"], "running")
        finally:
            gate.set()
        end = time.monotonic() + 10
        while self.srv.spawnjobs.report()["running"] and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(len(self.spawned), 1, "the second click made no second pane")

    def test_spawns_reports_the_jobs(self):
        self.spawn({"chair": "c1"})
        status, out = self.req("/api/spawns", headers={"X-Room-Token": "browser-token"}, method="GET")
        self.assertEqual((status, out["running"], out["latest"]["c1"]["state"]), (200, [], "done"))
        self.assertEqual(self.req("/api/spawns?x=1", headers={"X-Room-Token": "browser-token"}, method="GET")[0], 400)

    def test_say_writes_to_the_log_and_echoes_seq_and_kind(self):
        status, out = self.browser("/api/say", {"chair": "c1", "kind": "order", "body": "stop and report"})
        self.assertEqual(status, 200, out)
        self.assertEqual((out["kind"], out["to"]), ("order", ["c1"]))
        self.assertEqual(self.store.events[out["id"]]["seq"], out["seq"])
        ev = self.log.since(0)[-1]
        self.assertEqual((ev["from"], ev["kind"], ev["body"]), ("jake", "order", "stop and report"))
        for bad in ({"chair": "c1", "kind": "shout", "body": "x"}, {"chair": "c9", "body": "x"},
                    {"chair": "c1", "body": " "}, {"chair": "c1", "body": "x", "to": "oc"}):
            self.assertEqual(self.browser("/api/say", bad)[0], 400, bad)

    def test_the_owners_say_has_his_own_cap_not_the_chairs(self):
        """oc room:5169: the owner's message box was capped at the chairs' 2000 bytes. The owner's cap is JAKE_BODY_CAP (64 KB)."""
        big = "x" * 10240
        status, out = self.browser("/api/say", {"chair": "c1", "body": big})
        self.assertEqual(status, 200, out)
        self.assertEqual(self.store.events[out["id"]]["body"], big, "recorded whole")
        status, out = self.browser("/api/say", {"chair": "c1", "body": "y" * (config.JAKE_BODY_CAP + 1)})
        self.assertEqual(status, 413)
        self.assertIn("JAKE_BODY_CAP", out["detail"])

    def test_approve_through_the_chair_gate_and_the_instrument(self):
        status, out = self.chair("/api/approve", {"tool_name": "Read", "tool_input": {"file_path": "x"}, "tool_use_id": "u1"})
        self.assertEqual((status, out["decision"], out["rung"]), (200, "allow", "L1"))
        self.assertEqual(self.req("/api/approve", {"tool_name": "Read"}, {"X-Room-Token": "browser-token"})[0], 403)
        status, body = self.chair("/api/approve", {"tool_name": "Read", "extra": 1})
        self.assertEqual(status, 400); self.assertIn("extra", body["detail"])
        self.chair("/api/chair/posttool", {"tool_use_id": "u1", "tool_name": "Read"})
        status, rep = self.req("/api/approvals", headers={"X-Room-Token": "browser-token"}, method="GET")
        self.assertEqual((status, rep["allowed_ran"], rep["rules_error"]), (200, 1, None))

    def test_an_escalating_route_ends_at_L4_on_the_fake_clock(self):
        """The fixture's own guard: a route that escalates must not hold the real 120 s, and every file it
        writes must land in the temp tree. An oc room chair is up: with none the escalation is a NO_DECIDER deny (oc 214014)."""
        was = roomconfig.freeze(roomconfig.parse(
            '[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n\n'
            '[chairs.c1]\nvendor = "claude"\nroles = ["ENG"]\narc = "T_arc"\n'))
        self.addCleanup(roomconfig.freeze, was)
        self.room.occupancy = UpOccupancy({"oc"})
        self.chairs.mint("oc")                                        # bridge off: the ask reaches only a recipient the room holds
        status, out = self.chair("/api/approve", {"tool_name": "Write", "tool_input": {"file_path": str(self.tmp / "x")},
                                                  "tool_use_id": "esc"})
        self.assertEqual((status, out["decision"], out["rung"]), (200, "deny", "L4"))
        self.assertGreaterEqual(self.ft.t, 120)                       # the hold ran on the fake clock
        self.assertEqual([e["to"] for e in self.log.since(0) if e["kind"] == "ask"], [["@OC"]])   # to oc, in the room
        self.assertEqual(list((self.root / ARC / "inbox").glob("from_c1_to_*.md")), [])

    def test_the_hook_end_to_end_against_the_real_route(self):
        tok = self.chairs.mint("c1")
        env = {"ROOM_URL": self.srv.origin, "ROOM_ID": config.PROJECT, "ROOM_CHAIR": "c1", "ROOM_CHAIR_TOKEN": tok}
        self.assertEqual(run_hook(env, {"tool_name": "Read", "tool_input": {"file_path": "x"}})[0], "allow")
        d, why, _, _ = run_hook(env, {"tool_name": "AskUserQuestion", "tool_input": {}})
        self.assertEqual(d, "deny"); self.assertIn("mcp__room__ask", why)
        d, why, _, _ = run_hook(dict(env, ROOM_CHAIR_TOKEN="wrong"))      # the room proves with the real key, so a wrong bearer is never sent
        self.assertEqual(d, "deny"); self.assertIn("did not prove itself", why)


class SeatingRows(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.now = [1000.0]
        # 🔴 witness=... by default: the real shim_witness reads _scratch\chairs\<chair>\shim.json, which
        # is LIVE state. A test must never read the running chair's pane report.
        self.s = Seating(pathlib.Path(self._tmp.name) / "seating.json", chairs=("c1",), arc=ARC,
                         clock=lambda: self.now[0], witness=lambda chair: None)

    def tearDown(self):
        self._tmp.cleanup()

    def row(self, relay_rows=()):
        return self.s.merge(list(relay_rows))

    def witness(self, seen):
        self.s.witness = lambda chair: seen

    def test_the_room_s_own_shim_outranks_the_agent_list(self):
        """Measured 2026-09-23 06:51: a --session-id chair was RUNNING and `claude agents --json` did not
        list it, so the roster said detached and the idle wake could never fire (oc _141)."""
        self.s.record({"chair": "c1", "session_id": "sid", "workspace": "w", "at": "t"})
        self.now[0] += 61                                   # past `starting`, so only the witness decides
        for seen, state, can in (("gone", "detached", ["resume", "spawn"]),
                                 ("starting", "starting", []),
                                 ("busy", "busy", []),
                                 ("idle", "idle", [])):
            with self.subTest(seen=seen):
                self.witness(seen)
                row = self.row()[0]
                self.assertEqual((row["state"], row["can"]), (state, can))

    def test_not_past_the_dialog_is_starting_never_idle(self):
        """A pane that has not drawn may be at the workspace trust dialog, and a wake would type into it."""
        self.s.record({"chair": "c1", "session_id": "sid", "at": "t"})
        self.now[0] += 3600
        self.witness("starting")
        self.assertEqual(self.row()[0]["state"], "starting")

    def test_an_agent_row_is_still_folded_in_when_it_agrees(self):
        self.s.record({"chair": "c1", "session_id": "sid", "at": "t"})
        self.witness("idle")
        rows = self.row([{"session_id": "sid", "status": "idle", "chair": "c1", "name": "c1"},
                         {"session_id": "other", "status": "idle"}])
        self.assertEqual((rows[0]["state"], rows[0]["name"]), ("idle", "c1"))
        self.assertEqual([r.get("session_id") for r in rows[1:]], ["other"])

    def test_the_witness_reads_the_shim_report(self):
        """shim_witness itself, against a written report: exited, no transcript, and a real pid."""
        import os
        root = pathlib.Path(self._tmp.name) / "chairs"
        (root / "c1").mkdir(parents=True)
        report = root / "c1" / "shim.json"
        argv = ["claude", "--session-id", "s1"]
        report.write_text(json.dumps({"shim_pid": os.getpid(), "argv": argv, "cwd": str(root),
                                      "started_at": time.time() - 5}), encoding="utf-8")
        idle = {"s1": "idle"}.get
        self.assertEqual(adapter.shim_witness("c1", root, idle), {"up": True, "idle": None})   # not drawn yet
        (root / "c1" / "status.json").write_text(json.dumps({"session_id": "s1"}), encoding="utf-8")
        self.assertEqual(adapter.shim_witness("c1", root, idle), {"up": True, "idle": True})   # drawn, vendor idle
        # A report with no start time cannot prove this pane drew: fail closed (fable F1 on seating.py).
        report.write_text(json.dumps({"shim_pid": os.getpid(), "argv": argv, "cwd": str(root)}), encoding="utf-8")
        self.assertEqual(adapter.shim_witness("c1", root, idle), {"up": True, "idle": None})
        report.write_text(json.dumps({"shim_pid": os.getpid(), "argv": argv, "cwd": str(root),
                                      "started_at": time.time() - 5}), encoding="utf-8")
        self.assertEqual(adapter.shim_witness("c1", root, {"s1": "busy"}.get), {"up": True, "idle": False})
        self.assertEqual(adapter.shim_witness("c1", root), {"up": True, "idle": False})   # no vendor word: not idle
        report.write_text(json.dumps({"shim_pid": os.getpid(), "exit_code": 0}), encoding="utf-8")
        self.assertEqual(adapter.shim_witness("c1", root), {"up": False, "idle": None})
        self.assertIsNone(adapter.shim_witness("nobody", root))      # no report at all
        self.assertFalse(adapter.pid_alive(0))
        self.assertFalse(adapter.pid_alive(None))
        self.assertTrue(adapter.pid_alive(os.getpid()))

    def test_drawn_and_vendor_idle_is_idle(self):
        """A fresh session writes no transcript until its first turn: the roster must still say idle, or the
        first wake never fires (the observation-2 deadlock, 2026-09-23)."""
        self.s.record({"chair": "c1", "session_id": "sid", "at": "t"})
        self.now[0] += 3600
        self.witness("idle")
        self.assertEqual(self.row()[0]["state"], "idle")

    def test_a_named_wait_shows_as_itself(self):
        """cxc amendment 2: a Codex chair waiting on an approval is not merely `busy`."""
        self.s.record({"chair": "c1", "session_id": "sid", "at": "t"})
        self.witness("waiting-approval")
        self.assertEqual((self.row()[0]["state"], self.row()[0]["can"]), ("waiting-approval", []))

    def test_the_vendor_alone_never_makes_a_room_row_idle(self):
        """No pane report: the vendor may list the session, but idle needs the pane's own witnesses too."""
        self.s.record({"chair": "c1", "session_id": "sid", "at": "t"})
        self.now[0] += 3600
        rows = self.row([{"session_id": "sid", "status": "idle", "chair": "c1", "name": "c1"}])
        self.assertEqual((rows[0]["state"], rows[0]["can"]), ("starting", []))

    def test_an_unreadable_report_keeps_the_last_state_and_records_no_death(self):
        """A failed read mid-replace is a moment, not a death: a false `detached` offers Spawn on an occupied
        chair."""
        deaths = []
        self.s.on_detach = lambda chair, sid, was: deaths.append(was)
        self.s.record({"chair": "c1", "session_id": "sid", "at": "t"})
        self.now[0] += 3600
        self.witness("busy")
        self.assertEqual(self.row()[0]["state"], "busy")
        self.witness("unreadable")
        self.assertEqual((self.row()[0]["state"], self.row()[0]["can"]), ("busy", []))
        self.assertEqual(deaths, [])
        fresh = Seating(pathlib.Path(self._tmp.name) / "s2.json", chairs=("c1",), arc=ARC,
                        clock=lambda: self.now[0], witness=lambda chair: "unreadable")
        fresh.record({"chair": "c1", "session_id": "sid", "at": "t"})
        self.assertEqual(fresh.merge([])[0]["state"], "starting")          # nothing known yet: never detached

    def test_the_witness_tells_a_missing_report_from_an_unreadable_one(self):
        root = pathlib.Path(self._tmp.name) / "chairs"
        (root / "c1" / "shim.json").mkdir(parents=True)                   # a directory: open() raises, not ENOENT
        self.assertEqual(adapter.shim_witness("c1", root), {"up": None, "idle": None})
        (root / "c2").mkdir()
        self.assertIsNone(adapter.shim_witness("c2", root))
        (root / "c2" / "shim.json").write_text("{torn", encoding="utf-8")
        self.assertEqual(adapter.shim_witness("c2", root), {"up": None, "idle": None})

    def test_the_states(self):
        r = self.row()[0]
        self.assertEqual((r["origin"], r["state"], r["can"]), ("room", "vacant", ["spawn"]))
        self.s.record({"chair": "c1", "session_id": "sid", "workspace": "w", "at": "t"})
        self.assertEqual(self.row()[0]["state"], "starting")
        live = {"session_id": "sid", "status": "busy", "chair": "c1", "name": "c1"}
        rows = self.row([live, {"session_id": "other", "status": "idle"}])
        self.assertEqual((rows[0]["state"], rows[0]["can"]), ("busy", []))
        self.assertEqual([r["session_id"] for r in rows[1:]], ["other"])           # the agents row is folded in
        self.now[0] += 61
        self.assertEqual(self.row()[0]["can"], ["resume", "spawn"])

    def test_a_row_with_no_session_is_empty_and_offers_spawn_only(self):
        """Fable seating F3 (live on cxw, oc room:6690): a migration's first write makes a row with no session. It never
        had an occupant, so it is never `detached` and never offers Resume (a resume of nothing is a 400 the owner would hit)."""
        self.s.update("c1", migration={"id": "m1", "state": "started"})
        self.now[0] += 3600                                                # long past STARTING_S
        r = self.row()[0]
        self.assertEqual((r["state"], r["can"]), ("vacant", ["spawn"]))
        self.assertEqual(r["migration"]["state"], "started", "the row still says a migration is under way")
        self.s.update("c1", migration={"id": "m1", "state": "aborted"})   # an aborted one leaves the same row
        self.assertEqual((self.row()[0]["state"], self.row()[0]["can"]), ("vacant", ["spawn"]))

    def test_a_death_is_announced_once(self):
        """Walk observation 6 (oc _136): live -> gone says so once, not once per roster pass."""
        seen = []
        self.s.on_detach = lambda chair, sid, was: seen.append((chair, sid, was))
        self.s.record({"chair": "c1", "session_id": "sid", "workspace": "w", "at": "t"})
        live = {"session_id": "sid", "status": "busy", "chair": "c1"}
        self.row([live])                                   # busy
        self.now[0] += 61
        self.row()                                         # the session is gone: detached
        self.row()                                         # and again: no second row
        self.assertEqual(seen, [("c1", "sid", "busy")])
        self.s.record({"chair": "c1", "session_id": "sid2", "workspace": "w", "at": "t"})
        self.row([{"session_id": "sid2", "status": "idle", "chair": "c1"}])
        self.now[0] += 61
        self.row()
        self.assertEqual(seen[-1], ("c1", "sid2", "starting"))  # a new session can die too; the vendor's
                                                                # idle alone read `starting`

    def test_a_session_already_gone_at_boot_is_detached_without_a_death(self):
        """oc note 59002: only a death this daemon saw is told. A fresh Seating (a new boot) over a session that is
        already gone shows it detached and records nothing; a failed boot resume is told by its own path."""
        seen = []
        self.s.on_detach = lambda chair, sid, was: seen.append(was)
        self.s.record({"chair": "c1", "session_id": "sid", "workspace": "w", "at": "t"})
        self.witness("gone")
        self.assertEqual(self.row()[0]["state"], "detached")
        self.row()
        self.assertEqual(seen, [])

    def test_a_recorder_that_raises_does_not_stop_the_roster(self):
        def boom(*a):
            raise RuntimeError("no")
        self.s.on_detach = boom
        self.s.record({"chair": "c1", "session_id": "sid", "at": "t"})
        self.row([{"session_id": "sid", "status": "busy", "chair": "c1"}])
        self.now[0] += 61
        self.assertEqual(self.row()[0]["state"], "detached")

    def test_it_survives_a_restart(self):
        self.s.record({"chair": "c1", "session_id": "sid"})
        again = Seating(self.s.path, chairs=("c1",), arc=ARC)
        self.assertEqual(again.last("c1")["session_id"], "sid")


class BridgePass(unittest.TestCase):
    def test_a_failed_chair_does_not_stop_later_chairs_or_housekeeping(self):
        import ast
        path = pathlib.Path(config.__file__).parent / "runtime.py"
        source = ast.parse(path.read_text(encoding="utf-8"))
        bridge_pass = next(node for node in ast.walk(source)
                           if isinstance(node, ast.FunctionDef) and node.name == "bridge_pass")
        seen = []

        def pass_chair(chair, *_):
            seen.append(chair)
            if chair in ("c1", "c3"):
                raise ValueError("stalled")

        occupant = mock.Mock(pass_=pass_chair)
        occupant.bridge_pass_done.side_effect = lambda elapsed: seen.append("done")
        ns = {"occ": {"o": occupant}, "chairs": mock.Mock(names=lambda: {"c3", "c1", "c2"}),
              "store": object(), "log": object(), "arc_of": lambda chair: "T", "relay_root": None,
              "waker": object(), "reqs": {"r": mock.Mock(pass_=lambda: seen.append("reqs"))},
              "tailer": mock.Mock(pass_=lambda sessions: seen.append("tailer")),
              "prompts": mock.Mock(oc_sessions=lambda o: ()), "time": time, "watch": {}, "lapses": {}}
        exec(compile(ast.Module(body=[bridge_pass], type_ignores=[]), str(path), "exec"), ns)
        with self.assertRaises(RuntimeError) as cm:
            ns["bridge_pass"]()
        self.assertEqual(seen, ["c1", "c2", "c3", "reqs", "tailer", "done"])
        self.assertIn("c1: ValueError: stalled", str(cm.exception))
        self.assertIn("c3: ValueError: stalled", str(cm.exception))


class ChairReadiness(unittest.TestCase):
    """`adapter.readiness`: three witnesses, one question each (oc _206). Up is the shim; past the dialog
    is this pane's status.json; idle is the vendor. No transcript is read. Every path is a temp dir."""

    SID = "75766ed8-0000-0000-0000-000000000001"
    START = 1790169008.98                                   # 2026-09-23 13:10:08.98Z, c1's real resume

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.chair_dir = pathlib.Path(self._tmp.name) / "c1"
        self.chair_dir.mkdir()
        self.report = {"argv": ["claude", "--resume", self.SID], "started_at": self.START}

    def tearDown(self):
        self._tmp.cleanup()

    def status_at(self, epoch, session_id=None):
        path = self.chair_dir / "status.json"
        path.write_text(json.dumps({"session_id": session_id or self.SID}), encoding="utf-8")
        os.utime(path, (epoch, epoch))

    def ready(self, vendor):
        return adapter.readiness(self.report, self.chair_dir, vendor)

    def test_drawn_and_vendor_idle_is_ready(self):
        self.status_at(self.START + 2.7)
        self.assertIs(self.ready("idle"), True)

    def test_the_vendor_busy_is_not_ready(self):
        self.status_at(self.START + 2.7)
        self.assertIs(self.ready("busy"), False)

    def test_a_session_the_vendor_does_not_list_is_not_ready(self):
        """Never guessed: a missing row is not idle."""
        self.status_at(self.START + 2.7)
        self.assertIs(self.ready(None), False)
        self.assertIs(self.ready("waiting"), False)                         # any word but idle

    def test_vendor_idle_but_not_drawn_is_the_dialog(self):
        """The vendor lists a session once it has initialised; the dialog is this pane's to prove."""
        self.assertIsNone(self.ready("idle"))

    def test_a_stale_status_json_is_not_drawn(self):
        """A resume keeps the session id, so the killed pane's status.json matches it: only the write time
        says THIS pane drew."""
        self.status_at(self.START - 40)
        self.assertIsNone(self.ready("idle"))

    def test_an_earlier_occupant_s_status_is_not_drawn(self):
        """The chair directory is reused across occupants."""
        self.status_at(self.START + 2.7, session_id="an-earlier-session")
        self.assertIsNone(self.ready("idle"))

    def test_unreadable_status_is_not_drawn(self):
        (self.chair_dir / "status.json").write_text("{not json", encoding="utf-8")
        self.assertIsNone(self.ready("idle"))

    def test_the_roster_feeds_the_vendor_word_to_the_default_witness(self):
        """merge() keeps each session's vendor status; the default witness reads it, so the waker's
        `seating.witness(chair)` and the roster ask the same three witnesses."""
        s = Seating(pathlib.Path(self._tmp.name) / "seating.json", chairs=("c1",), arc=ARC)
        s.merge([{"session_id": self.SID, "status": "idle"}, {"session_id": "other", "status": "busy"}])
        self.assertEqual(s._vendor, {self.SID: "idle", "other": "busy"})

    def test_the_waker_asks_the_witness_and_reads_no_transcript(self):
        """oc _209: one reader of shim.json, one root, one predicate, asked in one place. W1 moved the per-chair
        bridge pass into occupancy.pass_, which asks the same one state the roster does."""
        src = (pathlib.Path(config.__file__).parent / "occupancy.py").read_text(encoding="utf-8")
        self.assertIn("seen = self.state(chair)", src)
        main_src = (pathlib.Path(config.__file__).parent / "runtime.py").read_text(encoding="utf-8")
        self.assertIn("seating.witness = o.state", main_src)          # the roster's witness is that same state
        for gone in ("turn_ended(", "turn_state(", "shim.json", "chair_state("):
            self.assertNotIn(gone, src)
            self.assertNotIn(gone, main_src)
        seat_src = (pathlib.Path(config.__file__).parent / "seating.py").read_text(encoding="utf-8")
        self.assertNotIn("turn_state(", seat_src)


class DeskRole(unittest.TestCase):
    """Phase 3 row 6: a DESK-gated push is denied on the wrong chair and the remote is unchanged. Everything
    runs on a scratch repo with a scratch bare remote; the real remote is never named."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self._tmp.name)
        self.remote, self.repo, self.other = base / "remote.git", base / "repo", base / "other"
        git = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True)
        git("init", "--bare", "-b", "main", str(self.remote))
        for d in (self.repo, self.other):
            git("init", "-b", "main", str(d))
            git("config", "user.name", "t", cwd=d)
            git("config", "user.email", "t@example.invalid", cwd=d)
            git("remote", "add", "origin", str(self.remote), cwd=d)
            (d / "f.txt").write_text("x", encoding="utf-8")
            git("add", "f.txt", cwd=d)
            git("commit", "-m", "one", cwd=d)
        # The shipped rules require a separate Git Push grant. This frozen config gives none, including to DESK.
        # Who holds a role is room.toml's; here, the one DESK chair is `desk`.
        self.r = rules.Rules(config.RULES, roles_of=lambda chair: ("DESK",) if chair == "desk" else ())
        self.fwd = lambda p: str(p).replace("\\", "/")
        self.git = git

    def tearDown(self):
        self._tmp.cleanup()

    def ev(self, chair, command, where=None):
        where = str(where or self.repo)
        return self.r.evaluate("Bash", {"command": command}, where, where, chair=chair)

    def remote_head(self):
        out = subprocess.run(["git", "ls-remote", str(self.remote)], capture_output=True, text=True, check=True).stdout
        return out.strip()

    def run_if_allowed(self, chair, command, where=None):
        """What the hook does: the command runs only on an allow."""
        v = self.ev(chair, command, where)
        if v["disposition"] == "allow":
            subprocess.run(command, shell=True, cwd=str(where or self.repo), check=True, capture_output=True)
        return v

    def test_the_wrong_chair_s_push_is_denied_and_the_remote_is_unchanged(self):
        before = self.remote_head()
        self.assertEqual(before, "")                                        # nothing pushed yet
        for cmd in ("git push origin main", "git push -f origin main", "git push --force origin main",
                    f"git -C {self.fwd(self.repo)} push origin main", "git -c push.default=simple push origin main"):
            with self.subTest(cmd=cmd):
                v = self.run_if_allowed("c1", cmd)
                self.assertEqual(v["disposition"], "deny", v)
                self.assertIn("@DESK", v["why"])
                self.assertEqual(self.remote_head(), before)

    def test_the_harness_can_push_the_positive_control(self):
        """Without this, "the remote is unchanged" could pass because the harness cannot push at all. The push runs
        directly, not through the rules: no row allows one."""
        self.git("push", "origin", "main", cwd=self.repo)
        self.assertIn("refs/heads/main", self.remote_head())

    def test_desk_without_git_push_cannot_change_the_remote(self):
        """DESK alone does not grant Git Push, including for the house `git -C <path> push` form."""
        before, repo, other = self.remote_head(), self.fwd(self.repo), self.fwd(self.other)
        for cmd in ("git push", "git push origin", "git push origin main", "git push origin main:main",
                    f"git -C {repo} push origin main", f'git -C "{repo}" push origin main',
                    "git push origin --mirror", "git push origin --prune", "git push origin --delete main",
                    "git push --receive-pack=calc origin main", "git push --exec=calc origin main",
                    "git push --repo=x origin", "git push ./other main", f"git push {other} main", "git push C:/x main",
                    "git push origin main --receive-pack=calc", "git push origin main extra"):
            with self.subTest(cmd=cmd):
                v = self.run_if_allowed("desk", cmd)
                self.assertEqual(v["disposition"], "deny", v)
                self.assertEqual(self.remote_head(), before)

    def test_git_config_writes_ask_for_config_approval(self):
        """A planted core.sshCommand writes configuration even without a literal config-file operand."""
        for chair in ("desk", "c1"):
            with self.subTest(chair=chair):
                v = self.ev(chair, 'git config core.sshCommand "calc"')
                self.assertEqual((v["disposition"], v["class"], v["rule"]),
                                 ("escalate", "config surface", "builtin"), v)

    def test_the_repo_s_git_config_and_hooks_are_config_surfaces(self):
        """occ room:41964, 42239, oc 41987: a planted core.sshCommand, remote, gitdir or pre-push hook runs on the next
        push, and that push's ask shows @OC none of it. A worktree's `.git` is a FILE naming its gitdir."""
        repo, wt = self.fwd(self.repo), pathlib.Path(self._tmp.name) / "wt"
        self.git("worktree", "add", "-q", "-b", "side", str(wt), cwd=self.repo)
        self.assertTrue((wt / ".git").is_file())
        for path in (f"{repo}/.git/config", f"{repo}/.git/config.worktree", f"{repo}/.git/hooks/pre-push",
                     f"{self.fwd(wt)}/.git", f"{repo}/.git/worktrees/wt/config.worktree"):
            with self.subTest(edit=path):
                v = self.r.evaluate("Write", {"file_path": path, "content": "x"}, str(self.repo), str(self.repo),
                                    chair="c1")
                self.assertEqual(v["class"], "config surface", v)
                self.assertNotEqual(v["disposition"], "allow", v)
            with self.subTest(shell=path):
                v = self.ev("c1", f'Set-Content -Path "{path}" -Value x')
                self.assertEqual((v["disposition"], v["class"], v["rule"]), ("escalate", "config surface", "builtin"), v)

    def test_a_desk_push_carrying_c_config_or_a_second_c_dir_is_denied(self):
        """`git -c core.sshCommand=<x> push` runs <x> (so do hooksPath, credential.helper, askPass) (cc5 room:41342). The
        DESK git allow-list is gone (oc#267): the `git push` row denies any push from a chair without Git Push, whatever
        sits before the verb."""
        repo = self.fwd(self.repo)
        for cmd in ("git -c push.default=simple push origin main", 'git -c core.sshCommand="calc" push origin main',
                    f"git -C {repo} -c core.hooksPath=x push origin main", f"git -C {repo} -C {repo} push origin main"):
            with self.subTest(cmd=cmd):
                v = self.ev("desk", cmd)
                self.assertEqual((v["disposition"], v["class"]), ("deny", "git push"), v)

    def test_a_force_push_in_any_position_is_denied_before_destructive(self):
        """Every shell push goes through the broker, including force variants; no OC fallback."""
        repo = self.fwd(self.repo)
        for cmd in ("git push -f origin main", "git push --force origin main", "git push origin main --force",
                    "git push origin main -f", "git push --force-with-lease origin main", "git push origin +main",
                    f"git -C {repo} push --force origin main", f"git -C {repo} push origin main --force"):
            with self.subTest(cmd=cmd):
                v = self.ev("desk", cmd)
                self.assertEqual((v["disposition"], v["class"]), ("deny", "git push"), v)

    def test_only_desk_commits(self):
        """oc#267: the Desk's commit grammar (quoted -m, simple command) is gone; DESK commits as it likes, except a sweep."""
        for cmd in ('git commit -m "one" -- f.txt', "git commit -m one -- f.txt", "git commit -m 'a; b' -- f.txt"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.ev("desk", cmd)["disposition"], "allow")
        v = self.ev("c1", "git commit -m one -- f.txt")
        self.assertEqual(v["disposition"], "deny")
        self.assertIn("@DESK", v["why"])

    def test_a_sweep_commit_or_add_is_denied_even_to_the_desk(self):
        """oc#267 (REV 280247): `commit -a/--all` and `add -A/--all/-u/./bare` take everything in the tree; named paths pass."""
        for cmd in ("git commit -a -m one", "git commit -am one", "git commit --all -m one", "git add -A", "git add --all",
                    "git add -u", "git add .", "git add", "git -C . add -A"):
            with self.subTest(cmd=cmd):
                v = self.ev("desk", cmd)
                self.assertEqual(v["disposition"], "deny", v)
                self.assertIn(v["class"], ("sweep commit", "sweep add"))
        for cmd in ("git add f.txt", "git add -- f.txt", "git commit -m one -- f.txt", "git commit -m 'a-b' -- f.txt"):
            with self.subTest(control=cmd):
                self.assertEqual(self.ev("desk", cmd)["disposition"], "allow")

    def test_the_shipped_rules_carry_no_push_grants_and_hold_no_roles(self):
        shipped = rules.Rules(config.RULES, roles_of=lambda chair: ())
        self.assertNotIn("push_grants", shipped.current())            # the grant lives in the seat registry
        self.assertNotIn("roles", shipped.current())                  # who holds a role is room.toml's alone
        self.assertEqual(shipped.roles("c1"), ())

    def test_an_unbuilt_role_is_refused_by_name(self):
        for text, word in (('[roles]\nc1 = ["DESK"]\n', "room.toml"), ('[roles]\n', "room.toml"),
                           ('push_grants = []\n', "does not handle"),                 # retired (oc g59 room:42256)
                           ('[[rule]]\nclass = "c"\ndisposition = "allow"\nwhy = "w"\nholds = "PM"\n', "built role")):
            with self.subTest(text=text), self.assertRaises(rules.RulesError) as cm:
                rules.parse(text)
            self.assertIn(word, str(cm.exception))

    def test_the_roster_row_shows_the_chair_s_roles(self):
        s = Seating(pathlib.Path(self._tmp.name) / "seating.json", chairs=("desk", "c1"), arc=ARC,
                    witness=lambda chair: None)
        s.roles_of = self.r.roles
        rows = {r["chair"]: r["roles"] for r in s.merge([])}
        self.assertEqual(rows, {"desk": ["DESK"], "c1": []})


class Win32PathForms(unittest.TestCase):
    """occ `_49`, oc `_229`: every Win32 form that reaches the local disk is judged on the drive path it
    reaches. The REASON is asserted, not only the disposition: `\\\\?\\` once came back deny because its `?`
    read as a wildcard, the right answer for the wrong reason."""

    def setUp(self):
        self.ws = config.CHAIRS_ROOT / "c1" / "work"
        self.r = rules.Rules(config.RULES)

    def forms(self, target):
        """`target` as each form: C:\\x -> \\\\?\\C:\\x and so on, plus a forward-slash variant."""
        drive, rest = str(target)[0], str(target)[3:]
        host = __import__("socket").gethostname()
        return {
            "device ?": f"\\\\?\\{drive}:\\{rest}", "device .": f"\\\\.\\{drive}:\\{rest}",
            "nt ??": f"\\??\\{drive}:\\{rest}", "fwd ?": f"//?/{drive}:/{rest}".replace("\\", "/"),
            "unc localhost": f"\\\\localhost\\{drive}$\\{rest}", "unc 127": f"\\\\127.0.0.1\\{drive}$\\{rest}",
            "unc this host": f"\\\\{host}\\{drive}$\\{rest}",
            "device unc": f"\\\\?\\UNC\\localhost\\{drive}$\\{rest}",
        }

    def assertSecret(self, tool, want_resolved, **ti):
        v = self.r.evaluate(tool, ti, str(self.ws), str(self.ws))
        self.assertEqual(v["disposition"], "deny", v)
        self.assertIn("a room secret", v["why"])
        self.assertIn("(secret)", v["why"])
        self.assertIn(pathlib.Path(want_resolved).as_posix().lower(), v["why"].lower())

    @unittest.skipUnless(os.name == "nt", "Win32 path forms reach the local disk only on Windows")
    def test_every_local_form_of_a_secret_is_denied_as_a_secret(self):
        for target in (config.STATE / "room.token", config.CHAIRS_ROOT / "c2" / "inject.key"):
            for name, p in self.forms(target).items():
                with self.subTest(target=target.name, form=name):
                    self.assertSecret("Read", target, file_path=p)
                    self.assertSecret("Write", target, file_path=p, content="x")
                    self.assertSecret("Bash", target, command=f'cat "{p}"')

    @unittest.skipUnless(os.name == "nt", "Win32 path forms reach the local disk only on Windows")
    def test_grep_over_state_through_a_local_form_is_denied(self):
        for name, p in self.forms(config.STATE).items():
            with self.subTest(form=name):
                self.assertSecret("Grep", config.STATE, pattern="Bearer", path=p)

    def test_a_share_or_device_it_will_not_judge_escalates_and_is_never_free_to_read(self):
        for p in ("\\\\fileserver\\share\\x.txt", "//fileserver/share/x", "\\\\?\\GLOBALROOT\\Device\\HarddiskVolume3\\x",
                  "\\\\.\\pipe\\x", "\\\\?\\Volume{0000}\\x", "\\\\localhost\\notadrive\\x"):
            for tool in ("Read", "Grep"):
                with self.subTest(p=p, tool=tool):
                    v = self.r.evaluate(tool, {"file_path": p, "path": p}, str(self.ws), str(self.ws))
                    self.assertEqual(v["disposition"], "escalate", v)
                    self.assertIn("network share or a device", v["why"])

    def test_an_ordinary_path_is_unchanged(self):
        from room import resolve
        for p in ("C:\\x\\y", "rel/a.txt", "..\\b", "/etc/passwd"):
            self.assertEqual(resolve.local_form(p), p)


class Resolver(unittest.TestCase):
    """rules.py judges a call by where its paths RESOLVE (resolve.py, occ `_34`), never by text. Every fable
    F3-F6 construction, occ's escape list and the positive controls. Paths are only resolved, never read."""

    def setUp(self):
        self.ws = config.CHAIRS_ROOT / "c1" / "work"
        self.r = rules.Rules(config.RULES)

    def ev(self, tool, **ti):
        return self.r.evaluate(tool, ti, str(self.ws), str(self.ws))

    def assertDisposition(self, want, tool, **ti):
        v = self.ev(tool, **ti)
        self.assertEqual(v["disposition"], want, f"{tool} {ti} -> {v}")
        return v

    def test_fable_f3_a_wildcard_over_the_chairs_names_no_directory(self):
        for cmd in ("cat ../../*/*/*", "cat ../../*", "ls ../*/inject.key"):
            with self.subTest(cmd=cmd):
                v = self.assertDisposition("deny", "Bash", command=cmd)
                self.assertIn("wildcard", v["why"])

    def test_fable_f4_a_glob_spelling_of_state(self):
        # the room home holds state\ below it; a glob there is judged at that directory, which holds a secret. (The repo
        # is under C:\projects now, so a glob there is an ordinary in-tree glob and names no secret.)
        home = str(config.ROOM_HOME).replace("\\", "/")
        for cmd in (f"cat {home}/[s]tate/*", f"cat {home}/{{state}}/*", f"cat {home}/st?te/room.token"):
            with self.subTest(cmd=cmd):
                self.assertDisposition("deny", "Bash", command=cmd)

    def test_fable_f5_a_dotdot_after_a_slash_is_resolved(self):
        v = self.assertDisposition("deny", "Bash", command="grep -r x src/../../other")   # c1's own dir
        self.assertIn("resolves to", v["why"])

    def test_fable_f6_chair_tokens_is_a_secret_to_read_too(self):
        self.assertDisposition("deny", "Read", file_path=str(config.STATE / "chair_tokens.json"))

    def test_a_refusal_names_token_resolved_path_and_root(self):
        v = self.assertDisposition("deny", "Bash", command="cat ../../c2/mcp.json")
        want = (config.CHAIRS_ROOT / "c2" / "mcp.json").as_posix().lower()
        self.assertIn(rules.quote("../../c2/mcp.json"), v["why"])          # quoted by the one owner (oc#53b)
        self.assertIn(want, v["why"].lower())
        self.assertIn("(secret)", v["why"])

    def test_grep_over_a_directory_that_holds_a_secret_is_denied(self):
        """The read rule allows Grep with nobody asked; over the chairs root it reads every chair's token."""
        for path in (config.CHAIRS_ROOT, config.ROOM_HOME, self.ws / ".." / "..", self.ws / "..",
                     config.CHAIRS_ROOT / "c2"):
            with self.subTest(path=path):
                self.assertDisposition("deny", "Grep", pattern="Bearer", path=str(path))
        self.assertDisposition("allow", "Grep", pattern="x", path=str(self.ws))
        self.assertDisposition("allow", "Glob", pattern="*", path=str(config.CHAIRS_ROOT))    # names, not contents

    def test_unparsed_shell_inputs_ask_and_parsed_commands_keep_default(self):
        """Unresolved shell calls ask; a multiline command is not inherently unparsed."""
        from room import resolve
        for cmd in ('cat "unbalanced', "cat %SOMEVAR%\\x", "cat $FOO/x",
                    "cat $env:USERPROFILE\\x"):
            with self.subTest(cmd=cmd):
                result = resolve.resolve("shell", [], cmd, str(self.ws), str(self.ws), msys=True)
                self.assertEqual(result["verdict"], "unparsed", result)
                verdict = self.assertDisposition("escalate", "Bash", command=cmd)
                self.assertEqual(verdict["to"], "@OC", verdict)
        self.assertDisposition("allow", "Bash", command="ls\nls")
        self.assertDisposition("escalate", "Bash", command="cat \\\\server\\share\\x")
        for tool, ti in (("Read", {"file_path": "\\\\server\\share\\x"}), ("Grep", {"pattern": "x", "path": "//server/share"}),
                         ("Write", {"file_path": "\\\\.\\pipe\\x", "content": "y"})):
            with self.subTest(tool=tool):
                self.assertDisposition("escalate", tool, **ti)

    def assertSecretVia(self, tool, token, **ti):
        v = self.assertDisposition("deny", tool, **ti)
        self.assertIn("a room secret", v["why"])
        self.assertIn(f"{rules.quote(token)} resolves to", v["why"])
        self.assertIn("(secret)", v["why"])

    def test_fable_f3_at_932d6395_a_redirect_glued_to_its_target_is_judged_at_the_target(self):
        """`>path` joined under cwd as one word and read in_tree; c2's status.json names no protected word."""
        for cmd in ("echo hi >../../c2/status.json", "echo hi 2>../../c2/status.json",
                    "echo hi >>../../c2/status.json", "cat <../../c2/status.json"):
            with self.subTest(cmd=cmd):
                self.assertSecretVia("Bash", "../../c2/status.json", command=cmd)

    def test_fable_f4_at_932d6395_a_colon_bound_parameter_is_judged(self):
        """PowerShell's -Path:value dropped the value with the flag, so the read rule ALLOWED it."""
        self.assertSecretVia("PowerShell", "../../c2/status.json", command="Get-Content -Path:../../c2/status.json")
        self.assertSecretVia("PowerShell", "../../c2/status.json", command="Get-Content -LiteralPath:'../../c2/status.json'")
        self.assertDisposition("allow", "PowerShell", command="Get-Content -Path:notes.md")      # the control

    def test_fable_f5_at_932d6395_a_workspace_above_a_secret_is_no_workspace(self):
        """A tree above the room's secrets (the repo was, until they moved out, oc `_366`): `grep -r .` read state\\
        as in the tree and was ALLOWED. Such a tree is still no tree: it is not the workspace root, and a Grep over it denies."""
        repo = str(config.ROOM_HOME)
        ev = lambda tool, **ti: self.r.evaluate(tool, ti, repo, repo)
        self.assertEqual(ev("Grep", pattern="Bearer", path=repo)["disposition"], "deny")
        from room import resolve
        roots = resolve.Roots(repo)
        self.assertIsNone(roots.workspace)
        self.assertEqual(roots.root_of(roots.pairs[0][0]), resolve.SECRET)

    def test_an_unreadable_registry_refuses_the_call_instead_of_forgetting_other_rooms(self):
        """oc#267 (REV room:285884): a registry error was read as "no other rooms", dropping their secret roots."""
        from unittest import mock
        from room import registry, resolve
        other = "C:/projects/sample/other-room" if os.name == "nt" else "/tmp/other-room"      # an absolute path on this platform
        token = other + "/state/room.token"
        ws = "C:/projects/sample/tsar/_scratch/wt/ws" if os.name == "nt" else "/tmp/sample/tsar/_scratch/wt/ws"
        with mock.patch.object(registry, "homes", return_value=[other]):
            self.assertEqual(resolve.resolve("read", [token], None, ws, ws)["verdict"], "secret")      # the control
        with mock.patch.object(registry, "homes", side_effect=registry.RegistryError("corrupt")):
            res = resolve.resolve("read", [token], None, ws, ws)
            self.assertEqual(res["verdict"], "secret")
            self.assertIn("registry is unreadable (corrupt)", resolve.worst(res)[0])
            self.assertEqual(resolve.resolve("shell", [], "ls", ws, ws)["verdict"], "secret")

    def test_fable_f6_at_932d6395_mid_word_quotes_refuted(self):
        """Refuted by test: a quote inside a word still resolves to the secret and is denied as one."""
        for cmd in ('type C:/projects/sample/tsar/"state"/room.token', "cat ../../c2/'status'.json"):
            with self.subTest(cmd=cmd):
                v = self.assertDisposition("deny", "Bash", command=cmd)
                self.assertIn("a room secret", v["why"])

    def test_a_cwd_outside_the_workspace_judges_every_relative_path_where_it_lands(self):
        with tempfile.TemporaryDirectory() as elsewhere:                  # outside C:\projects and outside the workspace
            rel = {"file_path": "notes.md", "content": "x"}
            self.assertEqual(self.r.evaluate("Write", rel, elsewhere, str(self.ws))["disposition"], "escalate")
            self.assertEqual(self.r.evaluate("Write", rel, str(self.ws), str(self.ws))["disposition"], "allow")
        # the repo is under C:\projects: in the tree for every chair now (oc#267)
        self.assertEqual(self.r.evaluate("Write", rel, str(config.REPO), str(self.ws))["disposition"], "allow")

    def test_the_positive_controls_are_allowed(self):
        for cmd in ("cat src/x.py", "ls *", "ls sub/*.py", 'cat "./my file.txt"', "grep -n foo a.py",
                    "git status", f"cat {self.ws}/notes.md", "Get-Date -Format 'HH:mm'"):
            with self.subTest(cmd=cmd):
                self.assertDisposition("allow", "Bash", command=cmd)
        self.assertDisposition("allow", "PowerShell", command="Get-Date")

    def test_a_junction_inside_the_workspace_is_judged_where_it_points(self):
        """Without realpath a junction is a one-command escape (occ `_34` point 3)."""
        try:
            import _winapi
        except ImportError:
            self.skipTest("junctions are Windows-only")
        from room import resolve
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            state, ws = base / "state", base / "chairs" / "c1" / "work"
            state.mkdir(); ws.mkdir(parents=True)
            _winapi.CreateJunction(str(state), str(ws / "link"))
            roots = resolve.Roots(str(ws), state=state, chairs=base / "chairs")
            for kind, paths, cmd in (("shell", [], "cat link/room.token"), ("read", [str(ws / "link" / "x")], None)):
                with self.subTest(kind=kind):
                    res = resolve.resolve(kind, paths, cmd, str(ws), str(ws), roots=roots)
                    self.assertEqual(res["verdict"], "secret", res)
            res = resolve.resolve("shell", [], "cat notes.md", str(ws), str(ws), roots=roots)
            self.assertEqual(res["verdict"], "in_tree", res)


class ProjectsTree(unittest.TestCase):
    """oc#267 (the owner 10-7): everything under C:\\projects is in the tree for every chair; a call no rule matches is allowed;
    a secret is carved out first, wherever it lives, for this room and every registered room; a delete is allowed only
    strictly under <project>\\_scratch\\wt; a reviewer writes only its own workspace. The projects root and the project
    dir are patched into a temp tree, so the rules judge it as they judge C:\\projects."""

    ROLES = {"eng": ("ENG",), "rev": ("REV",), "qca": ("QCA",), "desk": ("DESK",)}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = pathlib.Path(os.path.realpath(self._tmp.name))
        self.projects = self.base / "projects"                  # stands for C:\projects
        self.proj = self.projects / "tsar"
        self.wt = self.proj / "_scratch" / "wt"
        self.ws = self.base / "chairs" / "c1" / "work"          # a chair's workspace, outside the projects root
        self.state = self.projects / "room" / "state"
        self.chairs = self.projects / "room" / "chairs"
        (self.wt / "foo").mkdir(parents=True)
        self.ws.mkdir(parents=True)
        for p in (mock.patch.object(resolve, "PROJECTS_ROOT", str(self.projects)),
                  mock.patch.object(config, "PROJECT_DIR", self.proj),
                  mock.patch.object(config, "STATE", self.state), mock.patch.object(config, "CHAIRS_ROOT", self.chairs)):
            p.start()
            self.addCleanup(p.stop)
        self.r = rules.Rules(config.RULES, roles_of=lambda c: self.ROLES.get(c, ()), permissions_of=lambda c: self.perms)
        self.perms = ()

    def ev(self, tool, chair="eng", cwd=None, **ti):
        return self.r.evaluate(tool, ti, str(cwd or self.ws), str(self.ws), chair=chair)

    def sh(self, command, chair="eng", cwd=None):
        return self.ev("Bash", chair=chair, cwd=cwd, command=command)

    # ---- the tree and the default ------------------------------------------------------------------------------------
    def test_a_path_under_projects_is_in_the_tree_for_every_chair(self):
        other = self.projects / "other" / "x.py"
        for chair in ("eng", "desk", "rev", "qca", None):
            with self.subTest(chair=chair, tool="Read"):
                self.assertEqual(self.ev("Read", chair=chair, file_path=str(other))["disposition"], "allow")
        for chair in ("eng", "desk", None):
            for tool, ti in (("Write", {"file_path": str(other), "content": "x"}),
                             ("Edit", {"file_path": str(other), "old_string": "a", "new_string": "b"}),
                             ("Bash", {"command": f"echo x > {other.as_posix()}"})):
                with self.subTest(chair=chair, tool=tool):
                    v = self.ev(tool, chair=chair, **ti)
                    self.assertEqual((v["disposition"], v["class"], v["rule"]), ("allow", "default", "default"), v)

    def test_outside_projects_a_write_asks_a_read_does_not_and_use_disk_allows(self):
        away = self.base / "elsewhere" / "x.txt"
        self.assertEqual(self.ev("Read", file_path=str(away))["disposition"], "allow")
        v = self.ev("Write", file_path=str(away), content="x")
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "write outside the tree"), v)
        self.perms = ("use_disk",)
        self.assertEqual(self.ev("Write", file_path=str(away), content="x")["class"], "use disk")
        self.assertEqual(self.ev("Write", file_path=str(self.state / "x"), content="x")["class"], "secret")   # never lifted

    def test_the_projects_root_is_a_parameter_not_a_literal(self):
        roots = resolve.Roots(str(self.ws), projects=str(self.projects))
        self.assertEqual(roots.root_of(resolve.real(str(self.projects / "a"))), resolve.PROJECTS)
        self.assertEqual(roots.root_of(resolve.real(str(self.base / "a"))), resolve.OUTSIDE)
        self.assertEqual(resolve.resolve("write", [str(self.projects / "a")], None, str(self.ws), str(self.ws))["verdict"],
                         "in_tree")

    def test_a_call_no_rule_matches_is_allowed_and_no_rules_still_escalates(self):
        for tool, ti in (("Bash", {"command": "Get-Date"}), ("Bash", {"command": "python -c 'print(1)'"}),
                         ("PowerShell", {"command": "Get-CimInstance Win32_Process"}), ("WebFetch", {"url": "http://x"}),
                         ("WebSearch", {"query": "x"}), ("TaskStop", {}), ("Agent", {"prompt": "go"}),
                         ("mcp__tsar__fetch", {}), ("SomeNewTool", {})):
            with self.subTest(tool=tool, ti=ti):
                v = self.ev(tool, **ti)
                self.assertEqual((v["disposition"], v["class"], v["rule"]), ("allow", "default", "default"), v)
        none = rules.Rules(self.base / "absent_rules.toml")
        v = none.evaluate("Bash", {"command": "Get-Date"}, str(self.ws), str(self.ws))
        self.assertEqual(v["disposition"], "escalate")
        self.assertIn("no rules loaded", v["why"])

    # ---- secrets are carved out of the tree, wherever they live -------------------------------------------------------
    def test_a_secret_inside_projects_still_denies_every_tool(self):
        for p in (self.state / "room.token", self.state / "x.json", self.chairs / "c2" / "mcp.json"):
            for tool, ti in (("Read", {"file_path": str(p)}), ("Write", {"file_path": str(p), "content": "x"}),
                             ("Bash", {"command": f"cat {p.as_posix()}"})):
                with self.subTest(path=p.name, tool=tool):
                    self.assertEqual(self.ev(tool, **ti)["class"], "secret")
        for p in (self.chairs / "c2" / "work" / "x.py", self.projects / "room" / "notes.md"):    # controls: not secrets
            with self.subTest(control=p.name):
                self.assertEqual(self.ev("Read", file_path=str(p))["disposition"], "allow")
                self.assertEqual(self.sh(f"cat {p.as_posix()}")["disposition"], "allow")

    def test_every_registered_rooms_secrets_deny_too(self):
        other = self.projects / "other-room"
        pair = (resolve.real(str(other / "state")), resolve.real(str(other / "chairs")))
        with mock.patch.object(resolve, "_homes", return_value=[pair]):
            for p in (other / "state" / "x.json", other / "chairs" / "c9" / "mcp.json"):
                for tool, ti in (("Read", {"file_path": str(p)}), ("Write", {"file_path": str(p), "content": "x"}),
                                 ("Bash", {"command": f"cat {p.as_posix()}"})):
                    with self.subTest(path=p.name, tool=tool):
                        self.assertEqual(self.ev(tool, **ti)["class"], "secret")
            for p in (other / "chairs" / "c9" / "work" / "a.py", other / "notes.md"):
                with self.subTest(control=p.name):
                    self.assertEqual(self.ev("Read", file_path=str(p))["disposition"], "allow")
        # and with no such room registered the same files are plain in-tree files
        with mock.patch.object(resolve, "_homes", return_value=[]):
            self.assertEqual(self.ev("Read", file_path=str(other / "state" / "x.json"))["disposition"], "allow")

    def test_room_canon_is_readable_while_chair_folder_words_remain_fenced(self):
        self.assertNotIn("tsar-room", rules.SECRET_WORDS)
        for word in ("chairs/", "chairs\\"):
            self.assertIn(word, rules.SECRET_WORDS)
        canon = "C:/projects/sample/tsar-room/canon/x1_g2.md"
        self.assertEqual(self.sh(f"cat {canon}")["disposition"], "allow")

    # ---- reviewers --------------------------------------------------------------------------------------------------
    def test_a_reviewer_writes_only_its_own_workspace(self):
        paths = {"own": self.ws / "a.py", "projects": self.projects / "other" / "x.py", "away": self.base / "elsewhere" / "x",
                 "climb": self.ws / ".." / "x.py"}
        for chair in ("rev", "qca"):
            for tool, key in (("Write", "file_path"), ("Edit", "file_path"), ("MultiEdit", "file_path"),
                              ("NotebookEdit", "notebook_path")):
                for where, p in paths.items():
                    with self.subTest(chair=chair, tool=tool, where=where):
                        v = self.ev(tool, chair=chair, **{key: str(p)})
                        if where == "own":
                            self.assertEqual(v["disposition"], "allow", v)
                        else:
                            self.assertEqual((v["disposition"], v["class"]), ("deny", "review seat"), v)
        self.assertEqual(self.ev("Read", chair="rev", file_path=str(paths["projects"]))["disposition"], "allow")
        for where in ("projects", "climb"):       # control: an engineer's write to the same path is not the reviewer's deny
            self.assertNotEqual(self.ev("Write", chair="eng", file_path=str(paths[where]), content="x")["class"],
                                "review seat")

    # ---- deletes ----------------------------------------------------------------------------------------------------
    def test_a_delete_without_the_holder_grant_is_denied_everywhere_and_names_trash(self):
        w = self.wt.as_posix()
        for chair in ("eng", "rev", "qca"):
            for cmd in (f"rm -rf {w}/foo/build", f"rm {w}/foo/*.pyc", f"rm {w}/foo/a {w}/foo/b", "rm x.txt", f"rm {w}",
                        f"rm {self.base.as_posix()}/elsewhere/x", "rm", f"git status; rm {w}/foo/a"):
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.sh(cmd, chair=chair)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "delete"), v)
                    self.assertIn("trash", v["why"])
        v = self.ev("PowerShell", command=f"Remove-Item -Recurse {self.wt}\\foo\\out")
        self.assertEqual((v["disposition"], v["class"]), ("deny", "delete"), v)
        v = self.sh("rm build", cwd=self.wt / "foo")                    # a worktree is no exemption
        self.assertEqual((v["disposition"], v["class"]), ("deny", "delete"), v)

    # ---- the network ------------------------------------------------------------------------------------------------
    def test_a_plain_get_is_allowed_and_anything_that_sends_data_out_asks(self):
        for cmd in ("curl http://x", "curl -s -o out.html http://x", "wget http://x", "git fetch", "curl -X GET http://x"):
            with self.subTest(allow=cmd):
                self.assertEqual(self.sh(cmd)["disposition"], "allow")
        self.assertEqual(self.ev("PowerShell", command="Invoke-WebRequest http://x")["disposition"], "allow")
        for cmd in ("curl -d a=b http://x", "curl -F f=@x http://x", "curl -T f http://x", "curl --upload-file f http://x",
                    "curl -X POST http://x", "curl --data-binary @f http://x", "wget --post-data=a http://x",
                    "scp a b:c", "ssh host ls", "gh pr list", "nc host 80"):
            with self.subTest(ask=cmd):
                v = self.sh(cmd)
                self.assertEqual(v["disposition"], "escalate", v)
                self.assertIn(v["class"], ("network upload", "remote shell"))
        for cmd in ("iwr http://x -Method Post", "irm http://x -Body y", "Invoke-RestMethod http://x -InFile f"):
            with self.subTest(ask=cmd):
                self.assertEqual(self.ev("PowerShell", command=cmd)["class"], "network upload")

    def test_what_still_asks_or_denies(self):
        for cmd, want in (("Stop-Process -Id 4", "escalate"), ("taskkill /F /PID 4", "escalate"), ("kill 4", "escalate"),
                          ("git branch -D x", "escalate"), ("git stash", "escalate"), ("git reset --hard", "deny"),
                          ("sudo ls", "deny"), ("git clean -fd", "deny")):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.sh(cmd)["disposition"], want)
        self.assertEqual(self.sh("Get-Process", chair="eng")["disposition"], "allow")           # the process row is narrow

    def test_disabling_a_scheduled_task_asks(self):
        """P37-7: /change (incl. /disable) and Disable-ScheduledTask sit beside /end and /delete; the room's own task is one."""
        for cmd in ("schtasks /change /tn TSaRRoom /disable", "schtasks.exe /Change /TN TSaRRoom /DISABLE",
                    "Disable-ScheduledTask -TaskName TSaRRoom", "schtasks /end /tn TSaRRoom", "schtasks /delete /tn TSaRRoom /f"):
            with self.subTest(cmd=cmd):
                v = self.sh(cmd)
                self.assertEqual((v["disposition"], v["class"]), ("escalate", "process"), v)
        self.assertEqual(self.sh("schtasks /query /tn TSaRRoom")["disposition"], "allow")      # a read stays a read


if __name__ == "__main__":
    unittest.main()
