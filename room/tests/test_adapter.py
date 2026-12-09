"""The vendor seam (room/adapter.py, p5 §7.2): the contract both adapters are held to, each verb on each, and
what the room's consumers read off them. Every verb takes the occupant's handle (W1), so two occupants of one chair
are two handles. The Codex lane drives fake_codex_app_server.py; the Claude lane a stubbed launch, a fake inject
and stop, and pane reports written in a temp chairs root. Nothing here reads live state.

    python -m unittest discover -s room/tests -t .
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

from room import adapter, codex, config, db, mcp, seating, spawn, steward
from room.adapter import REFUSED, VERBS, AdapterError, ClaudeAdapter, SpawnRequest, Unsupported
from room.tests.test_codex import FAKE, wait_for

ORIGIN = "http://127.0.0.1:1"
SID = "11111111-2222-3333-4444-555555555555"


class IgnitionProject(unittest.TestCase):
    def test_project_b_ignition_names_only_its_project(self):
        line = adapter.ignition("oc_b", "PROJECT_B", ("OC",), "C:/work/b", "Project B")
        self.assertIn("arc PROJECT_B, project Project B.", line)
        self.assertNotIn("The Rust Room", line)


class IgnitionPostureCard(unittest.TestCase):
    """P49-51: a chair in any install is told to read a packaged card by absolute path, not to invoke a skill the
    install may not have."""
    SKILLS = ("orchestrator", "engineer", "repodesk", "qcauditor", "reviewer", "validator", "steward", "lead")

    def card_of(self, line):
        marker = "posture card: "
        self.assertIn(marker, line)
        return pathlib.Path(line.split(marker, 1)[1].split(".md.", 1)[0] + ".md")

    def test_each_role_selects_a_real_nonempty_packaged_card(self):
        by_role = {"OC": "orchestrator", "ENG": "engineer", "DESK": "repodesk", "QCA": "qcauditor",
                   "REV": "reviewer", "VAL": "validator", "STEW": "steward", "LEAD": "lead"}
        self.assertEqual(set(by_role.values()), set(self.SKILLS))
        for role, skill in by_role.items():
            card = self.card_of(adapter.ignition("c1", "A_arc", (role,), "C:/w", "proj"))
            self.assertEqual(card, config.REPO / "room" / "postures" / f"{skill}.md")
            self.assertTrue(card.is_absolute() and card.is_file() and card.stat().st_size > 0, str(card))

    def test_the_primary_role_and_an_alias_pick_the_card(self):
        self.assertEqual(self.card_of(adapter.ignition("c1", "A", ("ENG", "REV"), "C:/w", "p")).name, "engineer.md")
        self.assertEqual(self.card_of(adapter.ignition("c1", "A", ("Desk",), "C:/w", "p")).name, "repodesk.md")

    def test_the_steward_chair_gets_the_steward_card(self):
        line = adapter.ignition(steward.PRIMARY, "A", ("OC",), "C:/w", steward.ROOM_ID)
        self.assertEqual(self.card_of(line).name, "steward.md")

    def test_no_role_names_no_card_or_skill(self):
        line = adapter.ignition("c1", "A", (), "C:/w", "p")
        self.assertNotIn("posture", line)


class ClaudeRig:
    """A Claude chair in a temp root: `launch` echoes like spawn_chair with a runtime per generation, `inject`
    records what it typed where, `stop` records what it stopped, and `pane()` writes the reports the witnesses
    read."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name) / "chairs"
        (self.root / "c1").mkdir(parents=True)
        self.typed, self.specs, self.stopped, self.vendor = [], [], [], {}

        def launch(spec):
            self.specs.append(spec)
            g = len(self.specs)
            gdir = self.root / "c1" / f"g{g}"
            gdir.mkdir(parents=True, exist_ok=True)
            return {"chair": spec["chair"], "action": "resume" if spec.get("resume") else "spawn",
                    "session_id": spec.get("resume") or SID, "argv": ["wt.exe"], "files": {}, "wt_window": "room",
                    "workspace": str(self.root / "c1" / "work"), "pid": 42, "child_pid": 43, "at": "t",
                    "runtime": {"key": f"c1.g{g}", "generation": spec.get("generation") or g, "dir": str(gdir)}}
        self.launch = launch

        def stop(h, others=()):
            """As the real shim does: that generation's report says it exited; no other generation's is touched."""
            self.stopped.append(h["key"])
            self.others = [o["key"] for o in others]
            report = pathlib.Path(h["dir"]) / "shim.json"
            data = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
            report.write_text(json.dumps(dict(data, exit_code=0, stopped_by="room")), encoding="utf-8")
            return {"stopped": h["key"]}
        self.c1 = ClaudeAdapter("c1", launch=launch, root=self.root, vendor_status=self.vendor.get,
                                inject=lambda h, text: self.typed.append((h["key"], text)) or {"ok": 1}, stop=stop,
                                keys=lambda h, raw: self.typed.append((h["key"], raw)) or {"bytes": len(raw)})

    def tearDown(self):
        self._tmp.cleanup()

    def pane(self, handle, drawn=True, status="idle", **report):
        report = {"shim_pid": os.getpid(), "argv": ["claude", "--session-id", SID], "started_at": time.time() - 5,
                  **report}
        d = pathlib.Path(handle["dir"])
        (d / "shim.json").write_text(json.dumps(report), encoding="utf-8")
        status_file = d / "status.json"
        if drawn:
            status_file.write_text(json.dumps({"session_id": SID, "context_window": {"used_percentage": 12}}),
                                   encoding="utf-8")
        elif status_file.exists():
            status_file.unlink()
        self.vendor[SID] = status


class CodexRig:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        env = dict(os.environ, FAKE_LOG=str(self.dir / "fake.jsonl"), CODEX_HOME=str(self.dir / "codex_home"))
        self.gate, self.answer, self.judged, self.sessions = threading.Event(), "deny", [], []
        self.gate.set()

        def judge(chair, tool, tool_input, cwd, item, generation=None, session=None, *,
                  action_context=None, policy_deny=None):
            self.judged.append((tool, generation))
            self.sessions.append(session)
            self.gate.wait(10)
            return {"decision": self.answer, "rung": "L1"}

        def factory(chair, cwd, room_url, token, judge, **kw):
            kw.update(validate=False, env=env,
                      popen=lambda argv, **k: subprocess.Popen([sys.executable, str(FAKE), *argv[1:]], **k))
            return codex.CodexChair(chair, cwd, room_url, token, judge, **kw)
        self.fleet = codex.Fleet(("x1",), lambda chair: self.dir / chair / "work", judge, factory=factory,
                                 validate=False, model_of=lambda chair: "gpt-5.6-sol")
        self.x1 = self.fleet.adapter("x1")

    def tearDown(self):
        self.gate.set()
        self.fleet.stop_all()
        self._tmp.cleanup()

    def records(self, request):
        path = self.dir / "fake.jsonl"
        recs = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
        return [r["params"] for r in recs if r.get("request") == request]

    def turn_texts(self):
        return ["".join(i.get("text", "") for i in p.get("input") or []) for p in self.records("turn/start")]

    def hold_a_turn_open(self, h):
        """A turn waiting on an approval the judge has not answered: a live turn to steer and interrupt."""
        self.gate.clear()
        self.x1.deliver(h, "WAIT_APPROVAL")
        self.assertTrue(wait_for(lambda: self.x1.state(h) == "waiting-approval"), self.x1.state(h))


class Contract:
    """p6 §9: anything the second adapter cannot express is a seam defect. Every adapter lists exactly the p5 §7.2
    verbs, and each verb does what its level says: a refused level raises Unsupported, any other does not. And two
    occupants of one chair are two handles: stopping one leaves the other as it was."""

    def adapter(self):
        raise NotImplementedError

    def live(self, handle):
        """Put the occupant where every verb has something to act on."""
        raise NotImplementedError

    def spawn(self, a, g=1, resume=None):
        echo, handle = a.spawn(SpawnRequest(a.chair, f"tok{g}", ORIGIN, resume=resume, generation=g))
        return echo, handle

    def test_capabilities_name_exactly_the_p5_verbs(self):
        a = self.adapter()
        self.assertEqual(set(a.capabilities()), set(VERBS))
        self.assertIn(a.lane, ("T", "H"))
        for attr in ("vendor", "seat", "host", "SPAWN_MODES"):
            self.assertTrue(getattr(a, attr), attr)

    def test_every_verb_does_what_its_capability_says(self):
        a = self.adapter()
        levels = a.capabilities()
        _, h = self.spawn(a)
        self.live(h)
        calls = {"observe": lambda: a.observe(lambda *e: None), "state": lambda: a.state(h), "usage": lambda: a.usage(h),
                 "approvals": a.approvals, "nudge": lambda: a.nudge(h, "steer"), "interrupt": lambda: a.interrupt(h),
                 "deliver": lambda: a.deliver(h, "ping"), "stop": lambda: a.stop(h)}
        for verb in ("observe", "state", "usage", "approvals", "nudge", "interrupt", "deliver", "stop"):
            with self.subTest(verb=verb, level=levels[verb]):
                if levels[verb] in REFUSED:
                    with self.assertRaises(Unsupported):
                        calls[verb]()
                else:
                    try:
                        calls[verb]()
                    except Unsupported as e:
                        self.fail(f"{verb} is {levels[verb]} but raised Unsupported: {e}")

    def test_a_spawn_mode_it_does_not_build_is_refused_by_name(self):
        a = self.adapter()
        self.assertNotIn("fork", a.SPAWN_MODES)
        with self.assertRaises(Unsupported) as cm:
            a.spawn(SpawnRequest(a.chair, "tok", ORIGIN, fork="some-session"))
        self.assertIn("fork", cm.exception.detail)

    def test_two_occupants_are_two_handles(self):
        """W1: a predecessor and its successor both answer, and stopping one leaves the other untouched."""
        a = self.adapter()
        _, h1 = self.spawn(a, 1)
        _, h2 = self.spawn(a, 2)
        self.live(h1)
        self.live(h2)
        self.assertEqual((a.state(h1), a.state(h2)), ("idle", "idle"))
        if a.capabilities()["stop"] in REFUSED:
            return
        a.stop(h1)
        self.assertTrue(wait_for(lambda: a.state(h2) == "idle"))
        self.assertIn(a.state(h1), ("gone", None))


class ClaudeContract(ClaudeRig, Contract, unittest.TestCase):
    def adapter(self):
        return self.c1

    def live(self, handle):
        self.pane(handle, status="idle")

    def test_two_occupants_are_two_handles(self):
        super().test_two_occupants_are_two_handles()
        self.assertEqual(self.stopped, ["c1.g1"])            # the stop reached g1's runtime and no other


class CodexContract(CodexRig, Contract, unittest.TestCase):
    def adapter(self):
        return self.x1

    def live(self, handle):
        self.assertTrue(wait_for(lambda: self.x1.state(handle) == "idle"), self.x1.state(handle))
        if self.gate.is_set() and not getattr(self, "_holding", False):
            self._holding = True
            self.hold_a_turn_open(handle)

    def test_two_occupants_are_two_handles(self):
        a = self.x1
        _, h1 = self.spawn(a, 1)
        _, h2 = self.spawn(a, 2)
        self.assertTrue(wait_for(lambda: (a.state(h1), a.state(h2)) == ("idle", "idle")))
        a.stop(h1)
        self.assertEqual((a.state(h1), a.state(h2)), ("gone", "idle"))
        a.deliver(h2, "still here")
        self.assertIn("still here", self.turn_texts())

    def test_each_occupant_s_approval_carries_its_generation(self):
        """The Codex callback's principal: the judge hears which generation's app-server asked."""
        _, h = self.spawn(self.x1, 7)
        self.x1.deliver(h, "SHELL:git status")
        self.assertTrue(wait_for(lambda: self.judged))
        self.assertEqual(self.judged[-1], ("Bash", 7))

    def test_each_occupant_s_approval_carries_its_own_thread_id(self):
        """The audit's session for a Codex approval is the thread id of the connection that asked (the oc#47 canary
        found it recorded as "unknown", room:35323)."""
        echo, h = self.spawn(self.x1, 7)
        self.x1.deliver(h, "SHELL:git status")
        self.assertTrue(wait_for(lambda: self.sessions))
        self.assertTrue(echo["session_id"])
        self.assertEqual(self.sessions[-1], echo["session_id"])


class ClaudeVerbs(ClaudeRig, unittest.TestCase):
    def test_spawn_hands_the_token_only_to_the_pane_s_config(self):
        echo, _ = self.c1.spawn(SpawnRequest("c1", "tok-1", ORIGIN))
        spec = self.specs[-1]
        self.assertEqual(spec["room_mcp"], {"url": f"{ORIGIN}/mcp"})                      # S3b: no headers; the token is hook_env's alone
        self.assertEqual(spec["hook_env"], {"ROOM_URL": ORIGIN, "ROOM_ID": config.PROJECT, "ROOM_CHAIR": "c1", "ROOM_CHAIR_TOKEN": "tok-1"})
        self.assertNotIn("resume", spec)
        self.assertNotIn("tok-1", json.dumps(echo))
        self.c1.spawn(SpawnRequest("c1", "tok-2", ORIGIN, resume=SID))
        self.assertEqual(self.specs[-1]["resume"], SID)

    def test_the_echo_is_the_launcher_s_and_the_handle_its_runtime(self):
        """occ `_70` #2: spawn returns the launcher's dict as it is, and the handle beside it (spawn.handle_of)."""
        echo, handle = self.c1.spawn(SpawnRequest("c1", "t", ORIGIN, generation=3))
        self.assertEqual(self.specs[-1]["generation"], 3)       # lane T names the runtime by the room's generation
        self.assertEqual(echo["runtime"]["key"], "c1.g1")
        self.assertEqual(handle, echo["runtime"])

    def test_a_row_from_before_generations_is_the_legacy_handle(self):
        h = self.c1.handle_of({"session_id": SID})
        self.assertEqual((h["dir"], h["generation"]), (str(self.root / "c1"), None))
        with self.assertRaises(Unsupported) as cm:
            self.c1.stop(h)                                    # it cannot prove which pane it would stop
        self.assertIn("before generations", cm.exception.detail)

    def test_a_launch_refusal_is_400_and_a_failed_launch_502_with_its_echo(self):
        def refuse(spec):
            raise spawn.SpawnError("hook missing: x")

        def fail(spec):
            raise spawn.SpawnError("the shim never reported in", {"chair": "c1", "session_id": SID})
        for launch, status, echo in ((refuse, 400, None), (fail, 502, {"chair": "c1", "session_id": SID})):
            with self.subTest(status=status), self.assertRaises(AdapterError) as cm:
                ClaudeAdapter("c1", launch=launch, root=self.root).spawn(SpawnRequest("c1", "t", ORIGIN))
            self.assertEqual((cm.exception.status, cm.exception.echo), (status, echo))

    def test_state_is_one_word_from_the_three_witnesses(self):
        _, h = self.c1.spawn(SpawnRequest("c1", "t", ORIGIN))
        self.assertIsNone(self.c1.state(h))                             # no pane report at all
        self.pane(h, drawn=False)
        self.assertEqual(self.c1.state(h), "starting")                  # up, not past its dialog
        self.pane(h, status="idle")
        self.assertEqual(self.c1.state(h), "idle")
        self.pane(h, status="busy")
        self.assertEqual(self.c1.state(h), "busy")
        self.pane(h, exit_code=0)
        self.assertEqual(self.c1.state(h), "gone")
        (pathlib.Path(h["dir"]) / "shim.json").unlink()
        (pathlib.Path(h["dir"]) / "shim.json").mkdir()                  # open() raises, not ENOENT
        self.assertEqual(self.c1.state(h), "unreadable")

    def test_usage_is_the_statusline_s_context_window(self):
        _, h = self.c1.spawn(SpawnRequest("c1", "t", ORIGIN))
        self.assertIsNone(self.c1.usage(h))
        self.pane(h)
        self.assertEqual(self.c1.usage(h), {"context_window": {"used_percentage": 12}})

    def test_the_rest(self):
        _, h = self.c1.spawn(SpawnRequest("c1", "t", ORIGIN))
        self.assertEqual(self.c1.approvals(), "hook")
        self.assertEqual(self.c1.observe(lambda *a: None), "transcript")
        with self.assertRaises(Unsupported):
            self.c1.nudge(h, "x")
        self.assertEqual(self.c1.interrupt(h), {"bytes": 1})         # oc room:5088: Stop is Esc into the pane
        self.assertEqual(self.typed[-1], (h["key"], "\x1b"))

    def test_stop_is_lane_t_s_and_a_failed_proof_is_named(self):
        """cc2's lane T gives the real stop (shim.stop): a stop it cannot verify is an AdapterError naming why."""
        from room import shim
        a = ClaudeAdapter("c1", launch=self.launch, root=self.root)
        self.assertIs(a._stopper, shim.stop)
        self.assertEqual(a.capabilities()["stop"], adapter.SUPPORTED)

        def unproven(h, others):
            raise shim.ShimError("c1.g1: stop NOT verified: {'child_gone': False}")
        a = ClaudeAdapter("c1", launch=self.launch, root=self.root, stop=unproven)
        _, h = a.spawn(SpawnRequest("c1", "t", ORIGIN))
        with self.assertRaises(AdapterError) as cm:
            a.stop(h)
        self.assertIn("NOT verified", cm.exception.detail)

    def test_every_launch_appends_the_room_s_common_text(self):
        """oc `_299`: the file x1 gets as developerInstructions, appended to Claude's own prompt, resume included."""
        files = {"settings": "s.json", "mcp_config": "m.json"}
        for resume in (None, SID):
            with self.subTest(resume=resume):
                argv = spawn.build_argv("c1", "C:/c", "C:/w", files, SID, resume, "claude", "python", "n",
                                        model="claude-opus-5-5[1m]")
                vendor = argv[argv.index("--", argv.index("--nonce")) + 1:]
                self.assertEqual(vendor[vendor.index("--append-system-prompt-file") + 1], str(spawn.CHAIR_TEXT))
                self.assertNotIn("--system-prompt", vendor)                     # appended, never replacing
        self.assertEqual(pathlib.Path(spawn.CHAIR_TEXT).resolve(), pathlib.Path(codex.MANIFEST["instructions"]).resolve())
        self.assertIn("TSAR_CLEAN_INSTRUCTIONS_SENTINEL_7F3A", pathlib.Path(spawn.CHAIR_TEXT).read_text(encoding="utf-8"))
        self.assertIn("Every non-OC chair is exempt", pathlib.Path(spawn.CHAIR_TEXT).read_text(encoding="utf-8"))
        self.assertIn("one shell command per call", pathlib.Path(spawn.CHAIR_TEXT).read_text(encoding="utf-8"))
        self.assertIn("an overrule by the owner, or by the Steward on the owner's delegated authority",
                      pathlib.Path(spawn.CHAIR_TEXT).read_text(encoding="utf-8"))

class CodexVerbs(CodexRig, unittest.TestCase):
    def spawn(self, g=1, resume=None):
        return self.x1.spawn(SpawnRequest("x1", "tok", ORIGIN, resume=resume, generation=g))

    def test_the_echo_carries_the_old_keys(self):
        echo, h = self.spawn()
        self.assertEqual(set(echo), {"chair", "action", "session_id", "workspace", "pid", "rollout", "at", "model", "exe", "vendor"})
        self.assertEqual(echo["vendor"], "codex")              # P42-3 (385a88ae): the echo names the vendor, so the archive sweep can read it
        self.assertEqual(echo["model"], "gpt-5.6-sol")         # oc#40 slice 1: the app-server's effective model
        self.assertEqual(set(echo["exe"]), {"path", "sha256"})  # P11-14: the binary this generation launched
        self.assertEqual((echo["chair"], echo["action"], echo["session_id"]), ("x1", "spawn", "thr-1"))
        self.assertEqual(echo["rollout"], "C:/fake/sessions/rollout-thr-1.jsonl")
        self.assertIsInstance(h, codex.CodexChair)
        self.assertEqual(h.room_url, f"{ORIGIN}/mcp")

    def test_the_thread_is_named_with_the_claude_session_name_and_the_generation(self):
        """P37-22: the Codex thread's name is spawn._session_name(spawn.key(<ID>-cx, generation), room), as a Claude chair's."""
        self.spawn(107)
        self.assertEqual(self.records("thread/name/set"), [{"threadId": "thr-1", "name": f"X1-cx.g107.{config.PROJECT}"}])

    def test_the_steward_reads_stew_in_caps_not_its_display_label(self):
        """revw 882828: the Steward's id is `stew` with no role stem, so a display label would give "Stew.g50.steward"."""
        a = self.fleet.add("stew")
        with unittest.mock.patch.object(config, "PROJECT", "steward"):
            a.spawn(SpawnRequest("stew", "tok", ORIGIN, generation=50))
        self.assertEqual(self.records("thread/name/set"), [{"threadId": "thr-1", "name": "STEW-cx.g50.steward"}])

    def test_a_name_the_formatter_refuses_is_a_logged_event_and_the_chair_is_still_spawned_unnamed(self):
        a = self.fleet.add("x!")
        seen = []
        a.sink = lambda chair, method, params, generation: seen.append((chair, method, generation))
        echo, _ = a.spawn(SpawnRequest("x!", "tok", ORIGIN, generation=2))
        self.assertEqual(echo["session_id"], "thr-1")
        self.assertEqual(self.records("thread/name/set"), [])
        self.assertIn(("x!", codex.NAME_FAILED, 2), seen)

    def test_a_spawn_starts_one_and_touches_no_other(self):
        """The room decides what happens to another occupant of the chair; the adapter starts only its own."""
        _, h1 = self.spawn(1)
        _, h2 = self.spawn(2, resume="thr-1")
        self.assertTrue(wait_for(lambda: self.x1.state(h1) == "idle" and self.x1.state(h2) == "idle"))

    def test_nudge_steers_the_open_turn_and_interrupt_ends_it(self):
        _, h = self.spawn()
        self.assertTrue(wait_for(lambda: self.x1.state(h) == "idle"))
        with self.assertRaises(AdapterError):
            self.x1.nudge(h, "nothing is running")                   # a steer needs a turn
        self.hold_a_turn_open(h)
        turn = h.turn_id
        self.assertEqual(self.x1.nudge(h, "ROOM: an order waits"), {"steered": turn})
        steer = self.records("turn/steer")[-1]
        self.assertEqual((steer["expectedTurnId"], steer["input"][0]["text"]), (turn, "ROOM: an order waits"))
        self.assertEqual(self.x1.interrupt(h), {"interrupted": turn})
        self.assertEqual(self.records("turn/interrupt")[-1]["turnId"], turn)

    def test_state_is_one_word_and_stop_proves_the_exit(self):
        self.assertIsNone(self.x1.state(None))
        _, h = self.spawn()
        self.assertTrue(wait_for(lambda: self.x1.state(h) == "idle"))
        self.hold_a_turn_open(h)                                      # waiting-approval, said as itself
        self.gate.set()
        self.assertTrue(wait_for(lambda: self.x1.state(h) == "idle"))
        out = self.x1.stop(h)
        self.assertEqual((out["stopped"], self.x1.state(h)), ("thr-1", "gone"))
        self.assertIsNotNone(out["rc"])

    def test_observe_sends_every_notification_with_its_generation(self):
        seen = []
        self.assertEqual(self.x1.observe(lambda chair, method, params, g: seen.append((chair, method, g))), "protocol")
        _, h = self.spawn(4)
        self.x1.deliver(h, "hello")
        self.assertTrue(wait_for(lambda: ("x1", "turn/completed", 4) in seen))

    def test_usage_and_approvals(self):
        _, h = self.spawn()
        self.assertIsNone(self.x1.usage(h))
        h._notify("thread/tokenUsage/updated", {"tokenUsage": {"total": {"inputTokens": 5}}})
        self.assertEqual(self.x1.usage(h), {"total": {"inputTokens": 5}})
        self.assertEqual(self.x1.approvals(), "protocol")
        self.assertIsNone(self.x1.handle_of({"session_id": "thr-1"}))    # an app-server does not outlive its daemon

    def test_an_app_server_that_dies_on_its_own_is_gone_and_said(self):
        """oc `_314`: a dead app-server reads gone, the log says why, and a delivery after it fails by name."""
        seen = []
        self.x1.observe(lambda chair, method, params, g: seen.append((method, params)))
        _, h = self.spawn()
        self.assertTrue(wait_for(lambda: self.x1.state(h) == "idle"))
        self.x1.deliver(h, "EXIT_IDLE")
        self.assertTrue(wait_for(lambda: self.x1.state(h) == "gone"), self.x1.state(h))
        exits = [p for m, p in seen if m == codex.EXITED]
        self.assertEqual([p["rc"] for p in exits], [3])
        ev = codex.room_events("x1", codex.EXITED, exits[0], 1)[0]
        self.assertEqual((ev["kind"], ev["meta"]["event"], ev["meta"]["rc"], ev["meta"]["generation"]),
                         ("system", "exited", 3, 1))
        with self.assertRaises(AdapterError) as cm:
            self.x1.deliver(h, "#room: 1 new for you.")
        self.assertIn("exited (rc 3)", cm.exception.detail)

    def test_a_stop_the_room_asked_for_is_not_a_death(self):
        seen = []
        self.x1.observe(lambda chair, method, params, g: seen.append(method))
        _, h = self.spawn()
        self.x1.stop(h)
        time.sleep(0.5)                                                   # the reader has seen its EOF
        self.assertEqual(self.x1.state(h), "gone")
        self.assertNotIn(codex.EXITED, seen)

    def test_a_pinned_binary_mismatch_is_an_adapter_error_naming_it(self):
        from unittest import mock
        self.fleet.validate = True
        with mock.patch.object(codex, "check_binary", mock.Mock(side_effect=codex.CodexError("the manifest pins B"))):
            with self.assertRaises(AdapterError) as cm:
                self.spawn()
        self.assertEqual((cm.exception.status, cm.exception.detail), (502, "the manifest pins B"))


class Consumers(unittest.TestCase):
    def test_build_makes_one_adapter_per_chair(self):
        fleet = codex.Fleet(("x1",), None, None)
        adapters = adapter.build(("c1",), fleet)
        self.assertEqual(sorted(adapters), ["c1", "x1"])
        self.assertIsInstance(adapters["c1"], ClaudeAdapter)
        self.assertIs(adapters["x1"], fleet.adapter("x1"))

    def test_the_roster_row_carries_the_adapter_s_lane_and_capabilities(self):
        with tempfile.TemporaryDirectory() as d:
            s = seating.Seating(pathlib.Path(d) / "seating.json", chairs=("c1", "x1"), arc="A")
            s.adapters = adapter.build(("c1",), codex.Fleet(("x1",), None, None), root=pathlib.Path(d) / "chairs")
            rows = {r["chair"]: r for r in s.merge([])}
        for chair, vendor, seat, lane in (("c1", "claude", "CC", "T"), ("x1", "codex", "CX", "H")):
            with self.subTest(chair=chair):
                row = rows[chair]
                self.assertEqual((row["vendor"], row["seat"], row["lane"]), (vendor, seat, lane))
                self.assertEqual(row["capabilities"], s.adapters[chair].capabilities())
                self.assertEqual((row["state"], row["can"]), ("vacant", ["spawn"]))

    def test_each_adapter_says_where_its_transcript_is(self):
        """oc `_310`: a room chair's adapter names its transcript and its compactor; a seat outside the room is read
        by the adapter of its row's vendor."""
        from room import server
        from room.store import Store
        import urllib.request
        self.assertIs(server.BY_VENDOR["claude"], ClaudeAdapter)
        self.assertIs(server.BY_VENDOR["codex"], codex.CodexAdapter)
        self.assertIsNot(ClaudeAdapter.TAILER, codex.CodexAdapter.TAILER)
        with tempfile.TemporaryDirectory() as d:
            own = pathlib.Path(d) / "own.jsonl"
            own.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "from the adapter"},
                                       "timestamp": "2026-09-23T00:00:00Z"}) + "\n", encoding="utf-8")

            class Own(ClaudeAdapter):
                @staticmethod
                def transcript_of(row, store, log=None):
                    return str(own)
            store = Store()
            store.set_roster([{"origin": "room", "chair": "c9", "instance": "c9", "vendor": "claude", "session_id": "s9"},
                              {"chair": "cxz", "instance": "cxz", "vendor": "codex", "session_id": "t9"}])
            log = db.Log(pathlib.Path(d) / "room.db")
            srv = server.make_server(store, "t", port=0, adapters={"c9": Own("c9")}, room=mcp.Room(store, log, "T_arc"))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}/api/chair"
            try:
                with urllib.request.urlopen(urllib.request.Request(f"{base}/c9/transcript", headers={"X-Room-Token": "t"})) as r:
                    body = json.loads(r.read())
                self.assertEqual(body["path"], str(own))
                self.assertIn("from the adapter", json.dumps(body["lines"]))
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(urllib.request.Request(f"{base}/cxz/transcript", headers={"X-Room-Token": "t"}))
                self.assertEqual(cm.exception.code, 404)
                self.assertIn("rollout not recorded", json.loads(cm.exception.read())["detail"])
            finally:
                srv.shutdown(); srv.server_close(); log.close()


if __name__ == "__main__":
    unittest.main()
