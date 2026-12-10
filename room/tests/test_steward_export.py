"""P23-4: what a room serves the Steward (room/steward_export.py): whitelist projections, the redaction backstop, own-arc scoping, named
refusals and caps. A real store and log over a temp root; no network, no link, no credential.

    python -m unittest room.tests.test_steward_export
"""
import dataclasses
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import board, db, mcp, roomconfig, steward_export as ex
from room.store import Store

ARC = "T_arc"
TOML = f'[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "{ARC}"\n[chairs.eng]\nvendor = "codex"\nroles = ["ENG"]\narc = "{ARC}"\n'
CURL = 'curl -H "Cookie: sid=abc123" https://x.test'


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)
        was = roomconfig.freeze(roomconfig.parse(TOML))
        self.addCleanup(roomconfig.freeze, was)
        self.store.roster = [{"chair": "oc", "arc": ARC, "state": "idle", "generation": 3, "unread": 0, "declared": True},
                             {"chair": "other", "arc": "Other_arc", "state": "busy", "generation": 1}]

    def say(self, body, arc=ARC, frm="oc"):
        return db.record(self.log, self.store, frm=frm, to=["room"], kind="say", arc=arc, body=body)

    def note(self, ruling):
        return self.room.call("oc", "note", {"ruling": ruling, "refs": ["room:1"]})

    def dumped(self, value):
        return json.dumps(value, sort_keys=True)


class Projection(Base):
    def test_unknown_fields_are_omitted_and_a_wrong_type_is_named(self):
        problems = []
        got = ex.project({"chair": "oc", "x_creds": "a" * 64, "generation": "three", "state": "idle"}, ex.ROSTER, "r", problems)
        self.assertEqual(got, {"chair": "oc", "state": "idle"})
        self.assertEqual(problems, ["r.generation: malformed"])

    def test_a_record_that_is_not_a_record_is_named_not_guessed(self):
        problems = []
        self.assertIsNone(ex.project("junk", ex.ROSTER, "r", problems))
        self.assertEqual(problems, ["r: not a record"])

    def test_a_credential_nested_in_a_payload_is_redacted(self):
        out = ex.scrub({"a": {"b": [CURL, {"cookie": "sid=abc123", "Authorization": "Bearer " + "k" * 40}]}})
        text = self.dumped(out)
        for secret in ("abc123", "k" * 40):
            self.assertNotIn(secret, text)

    def test_cookie_header_and_assignment_shapes_in_scalar_text_are_redacted(self):
        for text in (CURL, "set-cookie: sid=zzz9; Path=/", "run with pwd=hunter22 now", "auth=abcd1234 and session_id=sess9876",
                     "passwd: topsecret1"):
            with self.subTest(text=text):
                got = ex.scrub_text(text)
                self.assertIn("[redacted]", got)
                for secret in ("abc123", "zzz9", "hunter22", "abcd1234", "sess9876", "topsecret1"):
                    self.assertNotIn(secret, got)

    def test_the_free_text_limit_is_stated_not_hidden(self):
        # Spec 2.4: the regex does not guarantee that a short secret in plain prose is caught. Pinned so nobody reads it as a promise.
        self.assertEqual(ex.scrub_text("the word is swordfish"), "the word is swordfish")


class Brief(Base):
    def test_the_brief_carries_the_named_sections_scoped_to_its_arc(self):
        self.note("ship the pure core")
        out = ex.brief(self.store, ARC, "steward-test", mode="live", phases=lambda: {"phases": [{"id": 1, "name": "One"}, {"id": 2, "name": "Two"}],
                                                                                    "passed": [{"phase": 1}]})
        self.assertEqual(out["room"], {"room_id": "steward-test", "arc": ARC, "mode": "live"})
        self.assertEqual([r["chair"] for r in out["roster"]], ["oc"])
        self.assertEqual(out["roster"][0]["roles"], ["OC"])
        self.assertEqual(out["oc"]["chair"], "oc")
        self.assertIn("ship the pure core", out["notes"][0]["text"])
        self.assertEqual(out["phases"], [{"id": 2, "name": "Two"}])
        self.assertEqual(out["problems"], [])

    def test_the_notes_section_does_not_project_the_whole_log(self):
        """orch#154: notes cost grew with every hot event because rows_view projected the log; it reads the note bucket now."""
        for n in range(12):
            self.note(f"call {n}")
        want = ex.brief(self.store, ARC, "r")["notes"]
        self.assertEqual(len(want), 10)
        with mock.patch("room.ledger.project", side_effect=AssertionError("project")):
            self.assertEqual(ex.brief(self.store, ARC, "r")["notes"], want)

    def test_no_phase_service_or_two_oc_holders_say_so_by_name(self):
        out = ex.brief(self.store, ARC, "r")
        self.assertEqual(out["phases"], {"unknown": "no phase service on this daemon"})
        with mock.patch.object(roomconfig.RoomConfig, "holders", return_value=("oc", "oc2")):      # parse refuses two OCs on an arc
            out = ex.brief(self.store, ARC, "r")
        self.assertEqual(out["oc"], {"unknown": "more than one OC holder"})
        self.assertEqual(out["notes"], {"unknown": "more than one OC holder"})

    SID = "8c1d0b7e-1111-4a2b-9c3d-0f0e0d0c0b0a"

    def oc_row(self, sid, **over):
        return {"chair": "oc", "arc": ARC, "seat": "OC", "declared": True, "session_id": sid, **over}

    def test_the_oc_section_names_the_one_live_session_as_its_pane_and_the_uuid_survives_the_scrub(self):
        self.store.roster = [self.oc_row(self.SID), self.oc_row("s-old", declared=False), self.oc_row("s-other", arc="Other_arc")]
        out = ex.brief(self.store, ARC, "r")
        self.assertEqual((out["oc"]["chair"], out["oc"]["pane"]), ("oc", self.SID))
        self.assertNotIn("pane_unknown", out["oc"])

    def test_a_session_id_that_is_not_a_pane_key_is_named_never_exported(self):
        self.store.roster = [self.oc_row("pwd=hunter22 and more")]
        out = ex.brief(self.store, ARC, "r")
        self.assertNotIn("pane", out["oc"])
        self.assertIn("not a pane key", out["oc"]["pane_unknown"])
        self.assertNotIn("hunter22", self.dumped(out))

    def test_two_live_sessions_named_oc_or_none_give_no_pane_and_say_why(self):
        self.store.roster = [self.oc_row("s-a"), self.oc_row("s-b"), self.oc_row("s-c")]
        out = ex.brief(self.store, ARC, "r")
        self.assertNotIn("pane", out["oc"])
        self.assertIn("3 live sessions are named oc", out["oc"]["pane_unknown"])
        self.store.roster = [self.oc_row("s-a", declared=False), {"chair": "oc", "arc": ARC, "declared": True}]
        out = ex.brief(self.store, ARC, "r")
        self.assertNotIn("pane", out["oc"])
        self.assertIn("no live session", out["oc"]["pane_unknown"])

    def test_a_failing_section_is_named_and_the_others_still_serve(self):
        with mock.patch.object(board, "build_board", side_effect=RuntimeError("boom")):
            out = ex.brief(self.store, ARC, "r")
        self.assertEqual(out["board"], {"unknown": "board could not be built (RuntimeError)"})
        self.assertEqual(out["roster"][0]["chair"], "oc")
        self.assertIn("board: RuntimeError", out["problems"])

    @staticmethod
    def ticking(step=0.010):
        """An injected clock: each read is `step` seconds after the last, so every section is exactly one step long."""
        now = [-step]

        def clock():
            now[0] += step
            return now[0]
        return clock

    def test_timings_name_every_section_in_ms_and_leave_the_answer_untouched(self):
        want = self.dumped(ex.brief(self.store, ARC, "r"))
        timings = {}
        with mock.patch.object(ex, "CLOCK", self.ticking()):
            got = ex.brief(self.store, ARC, "r", timings=timings)
        self.assertEqual(self.dumped(got), want)
        self.assertEqual(timings, {name: 10 for name in ("roster", "oc", "notes", "board", "phases", "ledger", "asks_to_jake")})

    def test_a_failing_section_is_still_timed_and_keeps_its_unknown_result(self):
        timings = {}
        with mock.patch.object(board, "build_board", side_effect=RuntimeError("boom")), mock.patch.object(ex, "CLOCK", self.ticking()):
            out = ex.brief(self.store, ARC, "r", timings=timings)
        self.assertEqual(out["board"], {"unknown": "board could not be built (RuntimeError)"})
        self.assertEqual(timings["board"], 10)
        self.assertEqual(sorted(timings), ["asks_to_jake", "board", "ledger", "notes", "oc", "phases", "roster"])

    def test_a_clock_that_runs_backwards_gives_zero_never_a_negative_number(self):
        timings = {}
        with mock.patch.object(ex, "CLOCK", self.ticking(step=-1.0)):
            ex.brief(self.store, ARC, "r", timings=timings)
        self.assertEqual(set(timings.values()), {0})

    LEDGER_VIEW = {"phases": [{"id": 1, "observations": [{"acceptance": "a"}, {"acceptance": "b"}]},
                              {"id": 2, "observations": [{"acceptance": "c"}, {"acceptance": "d"}, {"acceptance": "e"}]}],
                   "observed": [{"phase": 1, "observation": "a"}, {"phase": 1, "observation": "b", "deferred": True},
                                {"phase": 2, "observation": "c", "deferred": True}, {"phase": 9, "observation": "gone"}],
                   "passed": [{"phase": 1}]}

    def test_the_ledger_counts_the_whole_ledger_passed_phases_included_and_phases_keeps_its_meaning(self):
        out = ex.brief(self.store, ARC, "r", phases=lambda: dict(self.LEDGER_VIEW))
        self.assertEqual(out["ledger"], {"total": 5, "done": 1, "deferred": 2})      # open = 2; phase 1 passed, still counted
        self.assertEqual([p["id"] for p in out["phases"]], [2])
        self.assertEqual(out["problems"], [])

    def test_the_ledger_is_unknown_not_zero_without_a_service_or_when_the_view_fails(self):
        self.assertEqual(ex.brief(self.store, ARC, "r")["ledger"], {"unknown": "no phase service on this daemon"})
        def boom():
            raise RuntimeError("x")
        out = ex.brief(self.store, ARC, "r", phases=boom)
        self.assertEqual(out["ledger"], {"unknown": "ledger could not be built (RuntimeError)"})

    def test_the_phase_view_is_taken_once_for_both_sections(self):
        calls = []
        ex.brief(self.store, ARC, "r", phases=lambda: calls.append(1) or dict(self.LEDGER_VIEW))
        self.assertEqual(len(calls), 1)

    def test_a_secret_in_a_note_is_redacted_but_the_note_stays_readable(self):
        self.note(f"ran {CURL} to check")
        text = self.dumped(ex.brief(self.store, ARC, "r"))
        self.assertIn("to check", text)
        self.assertNotIn("abc123", text)

    def test_an_oversize_section_becomes_a_named_marker(self):
        big = {"phases": [{"id": i, "name": f"phase {i} " + "w " * 50} for i in range(2000)], "passed": []}
        with mock.patch.object(ex, "BRIEF_BYTES", 2500):
            out = ex.brief(self.store, ARC, "r", phases=lambda: big)
        self.assertEqual(out["phases"], {"unknown": "phases was over the 2500 byte cap"})
        self.assertLessEqual(len(json.dumps(out).encode()), 2500)


class State(Base):
    def requests(self):
        return [{"id": "rq-oc-g1-abcd1234", "kind": "handoff", "chair": "oc", "arc": ARC, "generation": 1, "state": "done",
                 "created_at": 100.0, "why": CURL, "token": "t" * 40, "doc": {"path": "C:/w/h.md", "sha256": "a" * 8, "token": "t" * 40}},
                {"id": "rq-x", "chair": "x", "arc": "Other_arc", "state": "done", "created_at": 1}]

    def test_state_projects_named_fields_only_and_names_what_it_does_not_serve(self):
        out = ex.state(self.store, ARC, mode="live", requests=self.requests)
        text = self.dumped(out)
        self.assertEqual([r["id"] for r in out["requests"]], ["rq-oc-g1-abcd1234"])
        self.assertEqual(out["requests"][0]["doc"], {"path": "C:/w/h.md", "sha256": "aaaaaaaa"})
        for absent in ("t" * 40, "abc123", '"why"', '"token"'):
            self.assertNotIn(absent, text)
        self.assertEqual(sorted(out["seats"]), ["eng", "oc"])
        self.assertEqual(out["seats"]["oc"]["roles"], ["OC"])
        self.assertEqual(out["not_served"], ex.NOT_SERVED)

    def test_timings_name_every_state_section_and_leave_the_answer_untouched(self):
        want = self.dumped(ex.state(self.store, ARC))
        timings, step, now = {}, 0.005, [-0.005]

        def clock():
            now[0] += step
            return now[0]
        with mock.patch.object(ex, "CLOCK", clock):
            got = ex.state(self.store, ARC, timings=timings)
        self.assertEqual(self.dumped(got), want)
        self.assertEqual(timings, {name: 5 for name in ("seats", "seating", "lifecycle", "role_limits", "requests", "failures", "approvals", "usage")})

    def test_usage_is_the_whitelist_with_refresh_kept_and_never_a_source_a_plan_or_a_secret(self):
        self.store.usage = {"reporters": [{"id": "codex", "label": "Codex", "source": "eng3's rollout", "plan": "plus", "read_at": "2026-11-24T20:00:00Z",
                                           "refresh": "on_turn", "token": "t" * 40,
                                           "windows": [{"id": "w10080", "label": "Weekly", "minutes": 10080, "used_pct": 12.5, "resets_at": None,
                                                        "x": 1}]}],
                            "absent": {"claude": "no chair"}}
        out = ex.state(self.store, ARC)["usage"]
        self.assertEqual(out, {"reporters": [{"id": "codex", "label": "Codex", "read_at": "2026-11-24T20:00:00Z", "refresh": "on_turn",
                                              "windows": [{"id": "w10080", "label": "Weekly", "minutes": 10080, "used_pct": 12.5}]}]})
        self.assertNotIn("t" * 40, self.dumped(out))

    def test_a_meter_not_read_yet_is_unknown_and_no_reporter_is_an_empty_list(self):
        self.assertEqual(ex.state(self.store, ARC)["usage"], {"unknown": "the usage meter has not been read yet"})
        self.store.usage = {"reporters": [], "absent": {}}
        self.assertEqual(ex.state(self.store, ARC)["usage"], {"reporters": []})

    # A drive path is not absolute on POSIX, so the room's home is spelled per platform (the registry compares it).
    HOME = "C:\\rooms\\alpha" if os.name == "nt" else os.path.realpath("/tmp/rooms/alpha")
    ROOTS = {"room_id": "alpha", "boot_id": "22dbbbf1c80c", "code_ref": "a" * 40, "home": HOME,
             "chairs": os.path.join(HOME, "chairs"), "state": os.path.join(HOME, "state")}
    ENTRY = {"id": "alpha", "room_home": HOME}
    SAME_CHAIRS = "c:/ROOMS/alpha/chairs/" if os.name == "nt" else ROOTS["chairs"] + "/"      # same folder, another spelling
    ELSEWHERE = "D:\\elsewhere" if os.name == "nt" else os.path.realpath("/tmp/elsewhere")

    def test_roots_are_a_fixed_whitelist_and_absent_roots_say_unknown(self):
        out = ex.state(self.store, ARC, roots=dict(self.ROOTS, token="t" * 40, env={"PATH": "x"}, requested="C:/other"))
        self.assertEqual(out["roots"], self.ROOTS)
        self.assertNotIn("C:/other", self.dumped(out))
        self.assertEqual(ex.state(self.store, ARC)["roots"], {"unknown": "this daemon reports no roots"})

    def test_roots_check_is_ok_only_on_exact_agreement_on_this_boot_and_ref(self):
        check = lambda section, boot="22dbbbf1c80c", ref="a" * 40: ex.roots_check(section, self.ENTRY, boot, ref)
        self.assertEqual(check(self.ROOTS), (True, ""))
        self.assertTrue(check(dict(self.ROOTS, chairs=self.SAME_CHAIRS))[0])        # same folder, another spelling
        for label, got in (("marker", {"unknown": "this daemon reports no roots"}), ("none", None),
                           ("chairs override", check(dict(self.ROOTS, chairs=os.path.join(self.ELSEWHERE, "chairs")))),
                           ("state override", check(dict(self.ROOTS, state=os.path.join(self.ELSEWHERE, "state")))),
                           ("other room", check(dict(self.ROOTS, room_id="beta"))),
                           ("redacted", check(dict(self.ROOTS, home="[redacted]"))),
                           ("stale boot", check(self.ROOTS, boot="ffffffffffff")),
                           ("other ref", check(self.ROOTS, ref="b" * 40)),
                           ("no expected boot", check(self.ROOTS, boot=None))):
            with self.subTest(case=label):
                self.assertFalse(got[0] if isinstance(got, tuple) else ex.roots_check(got, self.ENTRY, "22dbbbf1c80c", "a" * 40)[0])
        for key in self.ROOTS:
            with self.subTest(missing=key):
                self.assertFalse(check({k: v for k, v in self.ROOTS.items() if k != key})[0])

    def test_roots_check_never_raises_on_a_bad_entry_and_names_the_cause_without_echoing_a_value(self):
        check = lambda section=None, entry=None, boot="22dbbbf1c80c", ref="a" * 40: ex.roots_check(
            self.ROOTS if section is None else section, self.ENTRY if entry is None else entry, boot, ref)
        for label, entry in (("none", False), ("no home", {"id": "alpha"}), ("no id", {"room_home": self.HOME}),
                             ("home not a string", {"id": "alpha", "room_home": None}),
                             ("home relative", {"id": "alpha", "room_home": "rooms/alpha"})):
            with self.subTest(entry=label):
                self.assertEqual(check(entry=entry), (False, "the registry entry is malformed"))
        causes = ((dict(self.ROOTS, home=os.path.join(os.path.dirname(self.HOME), "[redacted]", "alpha")), "roots.home was redacted by the export scrub"),
                  (dict(self.ROOTS, chairs=os.path.sep + "x" * 258 + "…"), "roots.chairs was clipped at the export cap"),
                  ({k: v for k, v in self.ROOTS.items() if k != "code_ref"}, "roots.code_ref is missing (the daemon may not know its ref)"),
                  ({k: v for k, v in self.ROOTS.items() if k != "state"}, "roots.state is missing"))
        for section, why in causes:
            with self.subTest(why=why):
                self.assertEqual(check(section), (False, why))
        self.assertEqual(check(boot=None), (False, "the expected boot_id is not known"))
        self.assertTrue(all("alpha" not in why and "xxx" not in why for _, why in (check(s)[0:2] for s, _ in causes)))

    def test_a_malformed_roots_argument_is_a_named_unknown_not_null(self):
        for bad in ("C:/x", ["home"], 7):
            with self.subTest(roots=bad):
                self.assertEqual(ex.state(self.store, ARC, roots=bad)["roots"], {"unknown": "roots was malformed"})
        self.assertEqual(ex.state(self.store, ARC, roots=None)["roots"], {"unknown": "this daemon reports no roots"})

    def test_failures_are_the_allowlisted_kinds_with_no_body_or_payload(self):
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body=f"failed with {CURL}",
                  meta={"event": "canon_manifest_failed", "chair": "oc", "raw": "Traceback " + "x" * 50})
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="not a failure", meta={"event": "other"})
        out = ex.state(self.store, ARC)
        self.assertEqual([f["kind"] for f in out["failures"]], ["canon_manifest_failed"])
        self.assertNotIn("Traceback", self.dumped(out))
        self.assertNotIn("abc123", self.dumped(out))

    def test_approvals_serve_ids_and_state_never_the_call_or_its_hash(self):
        class Fake:
            def rows(self, arc):
                row = {"approval": "room:9", "chair": "eng", "generation": 2, "state": "denied", "mode": "retry",
                       "reason": "", "available": True, "call_sha256": "f" * 64, "call": {"tool_input": CURL}}
                return {"approvals": [row], "answered": [], "due": 1}
        out = ex.state(self.store, ARC, overrules=Fake())
        self.assertEqual(out["approvals"]["open"][0]["approval"], "room:9")
        self.assertEqual(out["approvals"]["due"], 1)
        self.assertNotIn("f" * 64, self.dumped(out))
        self.assertNotIn("abc123", self.dumped(out))

    def test_a_malformed_request_is_named_in_problems(self):
        out = ex.state(self.store, ARC, requests=lambda: [{"id": "rq-1", "arc": ARC, "generation": "g1"}])
        self.assertIn("requests[rq-1].generation: malformed", out["problems"])


class Occupants(Base):
    """State freeze A: seating, lifecycle and role limits, read only from the roster rows and the room config."""

    def rows(self):
        return [{"chair": "oc", "arc": ARC, "state": "idle", "presence": "here", "generation": 3, "vendor": "claude", "pid": 4242,
                 "model": "claude-opus-x", "cwd": "C:/w/oc", "spawned_at": 1760000000.5, "session_id": "sess-secret-1234",
                 "token": "t" * 40, "handoff": {"phase": "requested", "candidate_generation": None, "since": 1760000100.0},
                 "handoff_override": {"chair": "oc", "generation": 3, "session": "sess-secret-1234", "until_turn": 9, "until_pct": None,
                                      "expires_at": 1760009999.0, "by": "jake"},
                 "oc_target": {"vendor": "codex", "models": {"codex": "gpt-x"}, "rev": 7, "at": 1760000200.0,
                               "launch": {"env": {"KEY": "launch-secret-value"}, "argv": ["--dangerous"]}},
                 "context": {"used": 100000, "window": 200000, "pct": 50.0, "read_at": "2026-10-20T20:00:00Z", "seam": 70000, "limit": 80000,
                             "limit_source": "configured", "limit_reason": None, "error": "Traceback raw"}},
                {"chair": "eng", "arc": ARC, "state": "vacant", "generation": 1},
                {"chair": "other", "arc": "Other_arc", "state": "busy", "generation": 9, "pid": 1},
                {"chair": "ghost", "arc": ARC, "hidden": True, "state": "idle"}]

    def test_seating_serves_the_occupant_fields_apart_from_the_configured_ones_and_nothing_else(self):
        self.store.roster = self.rows()
        out = ex.state(self.store, ARC)
        by = {r["chair"]: r for r in out["seating"]}
        self.assertEqual(sorted(by), ["eng", "oc"])                                  # another arc's seat and a hidden one are not served
        self.assertEqual((by["oc"]["occupant_pid"], by["oc"]["occupant_model"], by["oc"]["occupant_workspace"], by["oc"]["spawned_at"]),
                         (4242, "claude-opus-x", "C:/w/oc", 1760000000.5))
        self.assertNotIn("occupant_pid", by["eng"])                                   # a vacant seat is not assumed to run anything
        text = self.dumped(out)
        for absent in ("sess-secret-1234", "t" * 40, '"session_id"', "launch-secret-value", "--dangerous", "Traceback raw"):
            self.assertNotIn(absent, text)

    def test_booted_is_true_only_for_a_seat_whose_current_generation_has_a_logged_boot_ack_in_this_arc(self):
        self.store.roster = self.rows()
        by = lambda: {r["chair"]: r["booted"] for r in ex.state(self.store, ARC)["seating"]}
        self.assertEqual(by(), {"oc": False, "eng": False})                           # no ack yet: false, never absent
        for chair, gen, arc, event in (("oc", 2, ARC, "booted"),                       # an earlier generation's ack is not the current one's
                                       ("oc", 3, ARC, "boot_ack_refused"),             # a refused ack is not an ack
                                       ("eng", 1, "Other_arc", "booted"),              # another arc's event is not this room's
                                       ("oc", 3, ARC, "occupant_activated")):
            db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=arc, body=event,
                      meta={"event": event, "chair": chair, "generation": gen})
        self.assertEqual(by(), {"oc": False, "eng": False})
        db.record(self.log, self.store, frm="room", to=["oc"], kind="system", arc=ARC, body="oc generation 3 booted",
                  meta={"event": "booted", "chair": "oc", "generation": 3, "sha256": "s" * 64, "manifest": "C:/m/oc.md"})
        self.assertEqual(by(), {"oc": True, "eng": False})
        self.assertNotIn("C:/m/oc.md", self.dumped(ex.state(self.store, ARC)["seating"]))         # the manifest path is not served

    def test_a_codex_seats_real_start_text_survives_seating_record_and_row(self):
        from room.seating import Seating
        echo = {"chair": "oc", "action": "spawn", "session_id": "s-1", "generation": 1, "pid": 321, "workspace": "C:/w/oc", "model": "gpt-x",
                "at": "2026-10-20 16:34:49 ET   [WH clock]"}                     # what CodexAdapter's spawn echo carries (codex.py:1548)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        seating = Seating(pathlib.Path(tmp.name) / "seating.json", chairs=("oc",), arc=ARC)
        seating.record(echo)
        row = seating._row("oc", {}, set())
        self.assertEqual(row["spawned_at"], echo["at"])
        self.store.roster = [row]
        [seat] = ex.state(self.store, ARC)["seating"]
        self.assertEqual((seat["spawned_at"], seat["occupant_pid"], seat["occupant_model"]), (echo["at"], 321, "gpt-x"))
        self.assertNotIn("seating[oc].spawned_at: malformed", ex.state(self.store, ARC)["problems"])

    def test_a_start_time_that_is_neither_text_nor_a_number_is_named(self):
        self.store.roster = [{"chair": "oc", "arc": ARC, "state": "idle", "spawned_at": {"x": 1}}, {"chair": "eng", "arc": ARC, "spawned_at": True}]
        self.assertEqual(sum("spawned_at: malformed" in p for p in ex.state(self.store, ARC)["problems"]), 2)

    def test_a_malformed_roster_field_is_named_and_the_row_still_serves(self):
        rows = self.rows()
        rows[0]["pid"], rows[0]["handoff"], rows[0]["context"] = "4242", "requested", ["x"]
        self.store.roster = rows
        out = ex.state(self.store, ARC)
        for named in ("seating[oc].occupant_pid: malformed", "lifecycle[oc].handoff: malformed", "lifecycle[oc].context: malformed"):
            self.assertIn(named, out["problems"])
        self.assertEqual({r["chair"] for r in out["lifecycle"]}, {"oc", "eng"})

    def test_lifecycle_is_the_rosters_own_fields_never_a_session_or_a_launch_row(self):
        self.store.roster = self.rows()
        by = {r["chair"]: r for r in ex.state(self.store, ARC)["lifecycle"]}
        oc = by["oc"]
        self.assertEqual((oc["generation"], oc["state"]), (3, "idle"))
        self.assertEqual(oc["handoff"], {"phase": "requested", "since": 1760000100.0})
        self.assertEqual(oc["hold"], {"generation": 3, "until_turn": 9, "expires_at": 1760009999.0, "by": "jake"})
        self.assertEqual(oc["target"], {"vendor": "codex", "models": {"codex": "gpt-x"}, "rev": 7, "at": 1760000200.0})
        self.assertEqual(oc["context"]["pct"], 50.0)
        self.assertEqual(by["eng"], {"chair": "eng", "generation": 1, "state": "vacant"})      # no hold, no target: absent, not invented

    def test_an_unbuilt_roster_is_unknown_not_empty(self):
        self.store.roster = []
        out = ex.state(self.store, ARC)
        for section in ("seating", "lifecycle"):
            self.assertEqual(out[section], {"unknown": "the roster has not been built yet"})

    def test_lifecycle_never_calls_the_request_store(self):
        self.store.roster = self.rows()
        with mock.patch("room.requests.Requests.hold_for", side_effect=AssertionError("hold_for can clear a hold")):
            self.assertTrue(ex.state(self.store, ARC, requests=lambda: [])["lifecycle"])

    def test_role_limits_are_numbers_from_the_defaults_or_the_configured_table_and_the_window_adjusted_ones_stay_apart(self):
        self.store.roster = self.rows()
        out = ex.state(self.store, ARC)
        self.assertEqual(out["role_limits"]["source"], "defaults")
        self.assertEqual(set(out["role_limits"]["seats"]), {"oc", "eng"})
        for lim in out["role_limits"]["roles"].values():
            self.assertEqual(set(lim), {"seam", "handoff", "hard"})
        table = {"OC": {"seam": 11, "handoff": 22, "hard": 33}, "ENG": {"seam": 1, "handoff": 2, "hard": 3}}
        was = roomconfig.freeze(dataclasses.replace(roomconfig.current(), role_limits=table))
        self.addCleanup(roomconfig.freeze, was)
        out = ex.state(self.store, ARC)
        self.assertEqual((out["role_limits"]["source"], out["role_limits"]["roles"]), ("configured", table))
        self.assertEqual(out["role_limits"]["seats"]["oc"], table["OC"])
        ctx = next(r for r in out["lifecycle"] if r["chair"] == "oc")["context"]
        self.assertEqual((ctx["seam"], ctx["limit"]), (70000, 80000))                          # window-adjusted, not the configured 11 and 22

    def test_not_served_names_only_what_is_still_unbuilt(self):
        self.assertEqual(ex.NOT_SERVED, ["codex_appservers", "approval tool and summarized input", "occupant booting flag (see lifecycle handoff phase)"])

    def test_an_oversize_lifecycle_becomes_a_named_marker(self):
        self.store.roster = [{"chair": f"c{i}", "arc": ARC, "state": "idle", "generation": i} for i in range(400)]
        with mock.patch.object(ex, "STATE_BYTES", 3000):
            out = ex.state(self.store, ARC)
        self.assertLessEqual(len(json.dumps(out).encode()), 3000)
        self.assertEqual(out["lifecycle"], {"unknown": "lifecycle was over the 3000 byte cap"})


class HandoffRead(Base):
    def test_superseded_proof_is_whitelisted_and_original_unreconciled_state_is_preserved(self):
        rid, later = "rq-oc-g3-01234567", "rq-oc-g5-87654321"
        for name, gen, fields in (("handoff_unreconciled", 3, {"successor": 4, "reconciled": False}),
                                  ("occupant_activated", 6, {"predecessor": 5, "request": later, "sha256": "b" * 64}),
                                  ("request_acked", 5, {"request": later, "sha256": "b" * 64, "kind": "handoff"})):
            db.record(self.log, self.store, frm="room", to=["oc"], kind="system", arc=ARC, body="evidence",
                      meta={"event": name, "chair": "oc", "generation": gen, "raw": "private event field", **fields})
        out = self.read_handoff([self.record(state="wrapped", successor=4)])
        self.assertEqual(out["alert"]["resolution"], "superseded")
        self.assertEqual((out["alert"]["superseding_request"], out["alert"]["superseding_generation"]), (later, 6))
        self.assertEqual((out["state"], out["reconcile"]), ("wrapped", "unreconciled"))
        self.assertNotIn("private", self.dumped(out))

    def record(self, **over):
        return {"id": "rq-oc-g3-01234567", "arc": ARC, "chair": "oc", "generation": 3, "state": "failed",
                "why": CURL, "doc": {"sha256": "a" * 64, "size": 200, "path": "never-open-this", "body": "private body"},
                "future_field": "private future data", "session_id": "private session", **over}

    def read_handoff(self, records=None, **params):
        return ex.read(self.store, ARC, {"kind": "handoff", "params": {"request": "rq-oc-g3-01234567", **params}},
                       requests=(lambda: records) if records is not None else None)

    def test_exact_metadata_read_is_whitelisted_and_never_reads_a_file_or_mutates_the_snapshot(self):
        record = self.record()
        before = self.dumped(record)
        with mock.patch("builtins.open", side_effect=AssertionError("no file reads")):
            out = self.read_handoff([record])
        self.assertEqual(self.dumped(record), before)
        self.assertEqual(out["doc"], {"sha256": "a" * 64, "size": 200, "availability": "retained"})
        text = self.dumped(out)
        for absent in ("private body", "private future data", "private session", "never-open-this", "abc123"):
            self.assertNotIn(absent, text)
        self.assertEqual(out["generation"], 3)
        self.assertEqual(self.read_handoff([self.record(doc_kept=False)])["doc"]["availability"], "expired")

    def test_exact_request_is_not_lost_beyond_the_state_tail_and_other_arcs_are_not_selected(self):
        records = [self.record(id=f"rq-oc-g{n}-01234567", generation=n) for n in range(4, 34)] + [self.record()]
        self.assertEqual(self.read_handoff(records)["generation"], 3)
        self.assertIn("unknown", self.read_handoff([self.record(arc="Other_arc")]))
        self.assertIn("unknown", self.read_handoff())
        self.assertIn("unknown", self.read_handoff([]))

    def test_body_paging_path_arc_and_invalid_identifiers_are_refused(self):
        for params in ({"part": 1}, {"path": "x"}, {"arc": "Other_arc"}, {"request": "latest"}, {"receipt_id": "bad"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.read_handoff([self.record()], **params)


class Read(Base):
    def test_unknown_kind_params_and_an_arc_override_are_refused_by_name(self):
        for body, said in (({"kind": "state"}, "kind"), ({"kind": "log", "params": {"arc": "Other_arc"}}, "arc"),
                           ({"kind": "log", "params": {"path": "x"}}, "path"), ({"kind": "roster", "params": {"q": "x"}}, "q"),
                           ({"kind": "log", "extra": 1}, "nothing else"), ("log", "kind")):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, said):
                ex.read(self.store, ARC, body)

    def test_log_limit_is_capped_and_typed(self):
        for limit in (51, "9", True):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                ex.read(self.store, ARC, {"kind": "log", "params": {"limit": limit}})

    def test_a_log_read_is_own_arc_and_drops_meta_and_redacts_bodies(self):
        self.say(f"first {CURL}")
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="plain",
                  meta={"event": "x", "token": "t" * 40, "raw": "R" * 60})
        self.say("elsewhere", arc="Other_arc")
        out = ex.read(self.store, ARC, {"kind": "log", "params": {"since": 0, "boot": self.store.boot_id}})
        text = self.dumped(out)
        self.assertNotIn("elsewhere", text)
        self.assertNotIn("abc123", text)
        self.assertNotIn("t" * 40, text)
        self.assertNotIn('"meta"', text)
        self.assertIn("first", text)

    def test_a_bad_cursor_is_a_refusal_not_a_server_error(self):
        with self.assertRaisesRegex(ValueError, "cursor"):
            ex.read(self.store, ARC, {"kind": "log", "params": {"since": 5}})

    def test_rows_board_and_roster_reads(self):
        self.note("a ruling")
        rows = ex.read(self.store, ARC, {"kind": "rows", "params": {"kind": "note"}})
        self.assertEqual(rows["rows"][0]["text"], "a ruling")
        self.assertEqual(ex.read(self.store, ARC, {"kind": "board"})["arc"], ARC)
        self.assertEqual([r["chair"] for r in ex.read(self.store, ARC, {"kind": "roster"})["roster"]], ["oc"])

    def fill(self, n=30):
        return [self.say(f"event {i} " + "w " * 300)["id"] for i in range(n)]

    def test_an_oversize_read_is_cut_to_the_exact_cap(self):
        self.fill(40)
        params = {"since": 0, "boot": self.store.boot_id, "limit": 50}
        paged = len(mcp.log_page(self.store, dict(params), ARC)["events"])          # the page itself ends near 16 KB, before any cut
        with mock.patch.object(ex, "READ_BYTES", 6000):
            out = ex.read(self.store, ARC, {"kind": "log", "params": params})
        self.assertTrue(out["more"])
        self.assertEqual(out["cut"], {"events": paged - len(out["events"])})
        self.assertLessEqual(ex._size(out), 6000)

    def test_an_oversize_two_page_replay_serves_every_event_once_in_order(self):
        ids = self.fill(30)
        seen, since = [], 0
        with mock.patch.object(ex, "READ_BYTES", 4000):
            for _ in range(60):
                out = ex.read(self.store, ARC, {"kind": "log", "params": {"since": since, "boot": self.store.boot_id}})
                seen += [e["id"] for e in out["events"]]
                if not out["more"]:
                    break
                since = out["cursor"]
        self.assertEqual([i for i in seen if i in ids], ids)
        self.assertEqual(len(seen), len(set(seen)))

    def test_a_bare_tail_trims_its_old_end_and_says_where_it_now_starts(self):
        ids = self.fill(30)
        with mock.patch.object(ex, "READ_BYTES", 4000):
            out = ex.read(self.store, ARC, {"kind": "log"})
        self.assertTrue(out["tail"] and out["older"])
        self.assertEqual(out["events"][-1]["id"], ids[-1])
        self.assertEqual(out["oldest_seq"], out["events"][0]["seq"])
        self.assertLessEqual(ex._size(out), 4000)

    def test_a_board_read_with_only_deferred_lines_is_still_capped_and_names_the_cut(self):
        line = lambda tag, i: f"{tag} item {i} " + "w " * 90          # spaces: a long unbroken run would itself be redacted short
        shown = {"tobuild": [], "deferred": [line("d", i) for i in range(100)], "skipped": [line("s", i) for i in range(30)],
                 "built": {"counts": {}}}
        with mock.patch.object(mcp, "board_show", return_value=shown), mock.patch.object(ex, "READ_BYTES", 3000):
            out = ex.read(self.store, ARC, {"kind": "board"})
        self.assertLessEqual(ex._size(out), 3000)
        self.assertTrue(out["cut"]["deferred"] > 0)

    def test_a_failure_event_is_withheld_from_the_log_as_it_is_from_state(self):
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="Traceback RAWDETAIL here",
                  meta={"event": "canon_manifest_failed", "chair": "oc"})
        db.record(self.log, self.store, frm="eng", to=["jake"], kind="ask", arc=ARC, body=f"- D1: allow Bash \"{CURL}\"?",
                  meta={"ask_type": "approval"})
        logged = ex.read(self.store, ARC, {"kind": "log", "params": {"since": 0, "boot": self.store.boot_id}})
        text = self.dumped([logged, ex.state(self.store, ARC)])
        self.assertNotIn("RAWDETAIL", text)
        self.assertNotIn("abc123", text)
        self.assertEqual([(e["withheld"], e.get("event")) for e in logged["events"] if "withheld" in e],
                         [("system event", "canon_manifest_failed"), ("approval ask", None)])


OID, ATTEMPT = "a" * 40, "7" * 32          # an attempt id may start with a digit: it is a digest, not an id


class PushRead(Base):
    """S6c (orch#144): read kind push, a fixed-field projection of the room's own push_refused and push_broker events."""

    def refused(self, reason="approval pending; resubmit after the tap", arc=ARC, **meta):
        return db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=arc, body="push refused: " + reason,
                         meta={"event": "push_refused", "chair": "eng", "generation": 2, "owner": "acme", "repo": "widgets",
                               "commit_oid": OID, **meta})["id"]

    def broker(self, result, arc=ARC, **meta):
        return db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=arc, body="push broker: " + json.dumps(result),
                         meta={"event": "push_broker", "push_attempt": result.get("attempt_id"), "result": result, **meta})["id"]

    def push(self, **params):
        return ex.read(self.store, ARC, {"kind": "push", "params": params})

    def test_a_refusal_row_carries_the_fixed_fields_and_nothing_else(self):
        eid = self.refused(token="T" * 50, extra="E" * 50)
        [row] = self.push()["rows"]
        row.pop("ts")
        self.assertEqual(row, {"id": eid, "event": "push_refused", "chair": "eng", "destination": "acme/widgets", "commit_oid": OID[:12],
                               "reason": "approval pending; resubmit after the tap"})
        self.assertNotIn("E" * 50, self.dumped(self.push()))

    def test_a_broker_row_projects_the_result_and_never_the_workspace_account_or_session(self):
        result = {"attempt_id": ATTEMPT, "room_id": "alpha", "destination": "acme/widgets", "commit_oid": OID, "status": "accepted",
                  "reason": "GitHub nonforce main receipt", "completed": True, "admitted_utc": 1.5, "workspace": "C:/secret/ws",
                  "account": "acme-key", "directory_id": [1, 2], "registry_digest": "d" * 64}
        eid = self.broker(result, actor={"chair": "steward", "generation": 0, "session": "SESSIONX"}, secret_meta="S" * 50,
                          request={"owner": "acme", "repo": "widgets", "commit_oid": OID, "ref": "refs/heads/feat"})
        [row] = self.push()["rows"]
        row.pop("ts")
        self.assertEqual(row, {"id": eid, "event": "push_broker", "chair": "steward", "destination": "acme/widgets", "commit_oid": OID[:12],
                               "ref": "refs/heads/feat", "status": "accepted", "reason": "GitHub nonforce main receipt", "attempt_id": ATTEMPT})
        text = self.dumped(self.push())
        for hidden in ("C:/secret", "acme-key", "directory_id", "registry_digest", "d" * 64, "S" * 50, "SESSIONX", "admitted_utc"):
            self.assertNotIn(hidden, text)

    def test_secret_text_in_a_reason_is_scrubbed_and_another_arcs_events_are_excluded(self):
        self.refused(f"ran {CURL}")
        self.refused("elsewhere", arc="Other_arc")
        self.broker({"attempt_id": ATTEMPT, "status": "refused", "reason": "other room"}, arc="Other_arc")
        out = self.push()
        self.assertEqual(len(out["rows"]), 1)
        self.assertNotIn("abc123", self.dumped(out))
        self.assertNotIn("elsewhere", self.dumped(out))
        self.assertNotIn("other room", self.dumped(out))

    def test_a_missing_field_stays_missing_and_a_wrong_typed_one_is_named_not_served(self):
        self.broker({"attempt_id": ATTEMPT, "status": "pending"})
        self.broker({"attempt_id": ATTEMPT[::-1], "status": 5, "reason": "x"})
        self.refused(commit_oid=None)
        out = self.push()
        by_event = {r["event"]: r for r in out["rows"]}
        self.assertEqual(set(by_event["push_refused"]) & {"commit_oid", "ref", "status"}, set())
        pending = [r for r in out["rows"] if r.get("status") == "pending"][0]
        self.assertEqual(set(pending), {"id", "ts", "event", "attempt_id", "status"})
        self.assertIn("malformed", self.dumped(out["problems"]))
        self.assertNotIn("status", [r for r in out["rows"] if r.get("reason") == "x"][0])

    def test_rows_come_newest_first_with_a_limit_a_more_count_and_typed_params(self):
        ids = [self.refused(f"reason {i}") for i in range(5)]
        out = self.push(limit=2)
        self.assertEqual(([r["id"] for r in out["rows"]], out["more"], out["arc"]), (ids[::-1][:2], 3, ARC))
        for limit in (0, 51, True, "5", None):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "limit"):
                self.push(limit=limit)
        with self.assertRaisesRegex(ValueError, "does not take.*since"):
            self.push(since=1)

    def test_the_log_read_still_withholds_these_system_events(self):
        self.refused("PRIVATE reason text")
        self.broker({"attempt_id": ATTEMPT, "status": "refused", "reason": "PRIVATE broker text"})
        logged = ex.read(self.store, ARC, {"kind": "log", "params": {"since": 0, "boot": self.store.boot_id}})
        self.assertNotIn("PRIVATE", self.dumped(logged))
        self.assertEqual([(e["withheld"], e["event"]) for e in logged["events"] if e.get("event", "").startswith("push_")],
                         [("system event", "push_refused"), ("system event", "push_broker")])

    def test_an_oversize_push_read_is_cut_to_the_cap_and_the_cut_is_counted_in_more(self):
        for i in range(30):
            self.refused("w " * 140)
        with mock.patch.object(ex, "READ_BYTES", 3000):
            out = self.push(limit=30)
        self.assertLessEqual(ex._size(out), 3000)
        self.assertTrue(out["cut"]["rows"] > 0)
        self.assertEqual(len(out["rows"]) + out["more"], 30)
        self.assertIn("push", ex.READ_KINDS)

    # ---- P36-26 2a: the push control view --------------------------------------------------------------------------
    def view(self, **over):
        """push_approval.status's shape, with the fields the Steward must never receive left in."""
        base = {"state": "observed", "reason": None, "age_s": 3.5, "room_id": "alpha",
                "data": {"room_id": "alpha", "broker_now": 1000.0,
                         "grant": {"destination": "acme/widgets", "approved_utc": 900.0, "expires_utc": 5000.0},
                         "pending": [{"request_id": "a" * 32, "destination": "acme/widgets", "commit_oid": OID, "expires_utc": 2000.0}]},
                "asks": {"a" * 32: "room:77"}}
        return {**base, **over}

    def with_control(self, view, **params):
        return ex.read(self.store, ARC, {"kind": "push", "params": params}, control=lambda: view)

    def test_control_is_the_fixed_shape_and_nothing_else_leaves_with_it(self):
        view = self.view()
        view["token"], view["data"]["grant"]["grant_id"], view["data"]["pending"][0]["workspace"] = "T" * 40, "g-SECRET", "C:/secret"
        got = self.with_control(view)["control"]
        self.assertEqual(got, {"state": "observed", "reason": None, "age_s": 3.5, "asks": {"a" * 32: "room:77"},
                               "data": {"broker_now": 1000.0, "grant": {"destination": "acme/widgets", "expires_utc": 5000.0}, "pending_omitted": 0,
                                        "pending": [{"request_id": "a" * 32, "destination": "acme/widgets", "commit_oid": OID, "expires_utc": 2000.0}]}})
        for hidden in ("approved_utc", "grant_id", "SECRET", "alpha", "workspace", "T" * 40):
            self.assertNotIn(hidden, json.dumps(got))

    def test_no_provider_is_no_field_and_a_raising_or_malformed_view_is_unavailable_with_a_reason(self):
        self.assertNotIn("control", self.push())                                   # an older room: the Steward says "not sampled"
        def boom():
            raise RuntimeError("secret boom")
        got = ex.read(self.store, ARC, {"kind": "push", "params": {}}, control=boom)["control"]
        self.assertEqual((got["state"], got["reason"], got["data"]), ("unavailable", "the push control view could not be read (RuntimeError)", None))
        self.assertNotIn("boom", json.dumps(got))
        self.assertEqual(self.with_control({"state": "unavailable", "reason": "push client not running"})["control"],
                         {"state": "unavailable", "reason": "push client not running", "age_s": None, "data": None, "asks": {}})
        for bad in ({"grant": {"destination": "nope", "expires_utc": 1.0}}, {"grant": {"destination": "a/b", "expires_utc": float("nan")}},
                    {"broker_now": True}, {"broker_now": "1"}, {"pending": "x"}):
            with self.subTest(bad=bad):
                got = self.with_control(self.view(data={**self.view()["data"], **bad}))["control"]
                self.assertEqual((got["state"], got["reason"], got["data"]), ("unavailable", "the push control view was malformed", None))
        self.assertEqual(self.with_control(self.view(state="bogus"))["control"]["state"], "unavailable")

    def test_a_missing_grant_is_a_real_null_and_a_bad_reason_or_age_becomes_none(self):
        data = {**self.view()["data"], "grant": None}
        got = self.with_control(self.view(data=data, reason=7, age_s=-1.0))["control"]
        self.assertEqual((got["data"]["grant"], got["reason"], got["age_s"]), (None, None, None))

    def test_pending_past_the_cap_keeps_the_nearest_expiry_and_every_omission_is_counted(self):
        rows = [{"request_id": f"{i:032x}", "destination": "o/r", "commit_oid": OID, "expires_utc": float(100 - i)} for i in range(25)]
        rows += [{"request_id": "zz", "destination": "o/r", "commit_oid": OID, "expires_utc": 1.0}, "junk"]
        asks = {f"{i:032x}": f"room:{i}" for i in range(25)}
        asks[f"{24:032x}"] = "not an ask"
        got = self.with_control(self.view(data={**self.view()["data"], "pending": rows}, asks=asks))["control"]
        self.assertEqual([p["request_id"] for p in got["data"]["pending"]], [f"{i:032x}" for i in range(24, 4, -1)])
        self.assertEqual(got["data"]["pending_omitted"], 7)                       # 5 past the cap + 2 unusable
        self.assertEqual((len(got["asks"]), f"{24:032x}" in got["asks"], f"{0:032x}" in got["asks"]), (19, False, False))

    def test_twenty_maximal_pending_rows_fit_the_read_cap_with_control_whole_and_the_rows_cut_first(self):
        dest = "a" * 100 + "/" + "b" * 100                                         # the broker's maximum: 201 characters with the slash
        rows = [{"request_id": f"{i:032x}", "destination": dest, "commit_oid": "f" * 64, "expires_utc": 2000.0 + i} for i in range(20)]
        for _ in range(30):
            self.refused("w " * 140)
        data = {**self.view()["data"], "pending": rows, "grant": {"destination": dest, "approved_utc": 900.0, "expires_utc": 5000.0}}
        got = self.with_control(self.view(data=data, asks={f"{i:032x}": f"room:{10 ** 18 + i}" for i in range(20)}), limit=30)
        self.assertLessEqual(ex._size(got), ex.READ_BYTES)
        self.assertEqual([p["request_id"] for p in got["control"]["data"]["pending"]], [f"{i:032x}" for i in range(20)])   # a 32-hex id is not scrubbed
        self.assertEqual([p["destination"] for p in got["control"]["data"]["pending"]], [dest] * 20)       # nor a 100+100 destination, after the scrub
        self.assertEqual(got["control"]["data"]["grant"]["destination"], dest)
        self.assertEqual((got["control"]["data"]["pending_omitted"], len(got["control"]["asks"])), (0, 20))
        self.assertTrue(got["cut"]["rows"] > 0)

    def test_a_long_real_repo_name_survives_the_redactor_on_the_grant_and_every_pending_row(self):
        """Fable F1: the redactor cuts any 32-character run, which a valid owner/repo name can be."""
        long = "acme/customer-billing-reconciliation-service"
        data = {**self.view()["data"], "grant": {"destination": long, "approved_utc": 900.0, "expires_utc": 5000.0},
                "pending": [{"request_id": "a" * 32, "destination": long, "commit_oid": OID, "expires_utc": 2000.0}]}
        got = self.with_control(self.view(data=data))["control"]["data"]
        self.assertEqual((got["grant"]["destination"], got["pending"][0]["destination"]), (long, long))
        self.assertNotIn("redacted", json.dumps(got))

    def test_a_destination_the_broker_would_refuse_or_a_redactor_blank_is_never_kept(self):
        good = {"request_id": "a" * 32, "destination": "acme/widgets", "commit_oid": OID, "expires_utc": 2000.0}
        bad = ["acme/[redacted]", "a/b/c", "acme", "/repo", "acme/", "../x", "x/..", "a b/c", "o/" + "r" * 101, "x" * 101 + "/r", 7, None]
        rows = [{**good, "destination": d} for d in bad] + [good, {**good, "request_id": "b" * 32, "destination": "x" * 100 + "/" + "y" * 100}]
        got = self.with_control(self.view(data={**self.view()["data"], "pending": rows}))["control"]["data"]
        self.assertEqual(([p["request_id"] for p in got["pending"]], got["pending_omitted"]), (["a" * 32, "b" * 32], len(bad)))
        self.assertEqual([p["destination"] for p in got["pending"]], ["acme/widgets", "x" * 100 + "/" + "y" * 100])       # the 201-character one, after the scrub
        for d in bad:
            with self.subTest(grant=d):                                           # a bad non-null grant is the whole view, never "no grant"
                got = self.with_control(self.view(data={**self.view()["data"], "grant": {"destination": d, "expires_utc": 5000.0}}))["control"]
                self.assertEqual((got["state"], got["data"]), ("unavailable", None))

    def test_a_huge_number_is_refused_by_name_and_the_read_still_answers(self):
        """Fable F2: finite() has a magnitude ceiling, so a multi-thousand-digit int cannot swell control past the read cap."""
        self.assertEqual([ex.finite(v) for v in (0, -1.5, 10 ** 14, ex.FINITE_MAX - 1, ex.FINITE_MAX, 10 ** 5000, float("inf"), float("nan"), True, "1")],
                         [True, True, True, True, False, False, False, False, False, False])
        huge = 10 ** 5000
        data = {**self.view()["data"], "pending": [{"request_id": "a" * 32, "destination": "o/r", "commit_oid": OID, "expires_utc": huge}]}
        got = self.with_control(self.view(data=data, age_s=huge))
        self.assertEqual((got["control"]["data"]["pending"], got["control"]["data"]["pending_omitted"], got["control"]["age_s"]), ([], 1, None))
        for bad in ({"broker_now": huge}, {"grant": {"destination": "o/r", "expires_utc": huge}}):
            got = self.with_control(self.view(data={**self.view()["data"], **bad}))
            self.assertEqual((got["control"]["state"], got["control"]["data"], "rows" in got), ("unavailable", None, True))
            self.assertLessEqual(ex._size(got), ex.READ_BYTES)

    def test_projecting_a_projection_changes_nothing_and_keeps_the_carried_omission(self):
        rows = [{"request_id": f"{i:032x}", "destination": "o/r", "commit_oid": OID, "expires_utc": float(i)} for i in range(22)]
        once = ex.project_control(self.view(data={**self.view()["data"], "pending": rows}, asks={f"{3:032x}": "room:3"}))
        self.assertEqual((once["data"]["pending_omitted"], len(once["asks"])), (2, 1))
        self.assertEqual(ex.project_control(once), once)

    def test_a_validated_hash_and_a_long_id_survive_while_prose_and_secret_keys_do_not(self):
        sha, rid = "ab12" * 16, "rq-engineer_with_a_long_chair_name-g12-abcd1234"
        reqs = [{"id": rid, "kind": "handoff", "chair": "oc", "arc": ARC, "generation": 1, "state": "done", "created_at": 1,
                 "doc": {"path": "C:/w/h.md", "sha256": sha}}]
        self.note(f"prose hash {sha} and Cookie: sid=abc123")
        out = ex.state(self.store, ARC, requests=lambda: reqs)
        self.assertEqual((out["requests"][0]["id"], out["requests"][0]["doc"]["sha256"]), (rid, sha))
        brief = self.dumped(ex.brief(self.store, ARC, "r"))
        self.assertNotIn(sha, brief)
        self.assertNotIn("abc123", brief)
        self.assertEqual(ex.scrub({"cookie": sha, "sha256": ex.Keep(sha)}), {"cookie": "[redacted]", "sha256": sha})


class GitRead(Base):
    """S7a (orch#144): read kind git projects steward_git.view's record field by field."""
    HEAD = "ab" * 20

    def view(self, **over):
        wt = {"path": ".", "branch": "main", "head": self.HEAD, "detached": False, "flags": [], "bound_chair": None, "dirty_count": 1,
              "inventory": [{"path": "a.txt", "xy": "M"}], "inventory_truncated": False, "inventory_sha": "cd" * 32}
        return {"main_tip": self.HEAD, "prunable_sha": "ef" * 32, "worktrees": [wt], "branches": [{"name": "main", "tip": self.HEAD,
                "merged_into_main": True}], "errors": [], **over}

    def read(self, raw):
        return ex.read(self.store, ARC, {"kind": "git"}, git=lambda: raw)

    def test_the_contract_fields_are_served_with_full_oids(self):
        out = self.read(self.view())
        self.assertEqual((out["main_tip"], out["worktrees"][0]["head"], out["branches"][0]["tip"]), (self.HEAD,) * 3)
        self.assertEqual(out["worktrees"][0]["inventory"], [{"path": "a.txt", "xy": "M"}])
        self.assertEqual((out["worktrees"][0]["inventory_sha"], out["prunable_sha"]), ("cd" * 32, "ef" * 32))

    def test_an_unlisted_field_and_secret_text_never_pass_through(self):
        raw = self.view(token="T" * 50, extra="E" * 50)
        raw["worktrees"][0].update(diff="D" * 50, content="C" * 50)
        raw["worktrees"][0]["inventory"][0]["body"] = "B" * 50
        raw["errors"] = [f"git: {CURL}"]
        text = self.dumped(self.read(raw))
        for hidden in ("T" * 50, "E" * 50, "D" * 50, "C" * 50, "B" * 50, "abc123"):
            self.assertNotIn(hidden, text)

    def test_a_wrong_typed_field_is_named_and_omitted_and_no_source_says_unknown(self):
        raw = self.view()
        raw["worktrees"][0]["head"] = 12
        out = self.read(raw)
        self.assertNotIn("head", out["worktrees"][0])
        self.assertIn("malformed", self.dumped(out["problems"]))
        self.assertIn("unknown", ex.read(self.store, ARC, {"kind": "git"}))
        with self.assertRaisesRegex(ValueError, "does not take.*path"):
            ex.read(self.store, ARC, {"kind": "git", "params": {"path": "C:/x"}}, git=lambda: raw)

    def test_a_worktree_with_no_dirty_fields_is_served_without_an_inventory_never_an_empty_one(self):
        raw = self.view()
        for key in ("dirty_count", "inventory", "inventory_truncated", "inventory_sha"):
            del raw["worktrees"][0][key]
        row = self.read(raw)["worktrees"][0]
        self.assertNotIn("inventory", row)
        self.assertNotIn("dirty_count", row)

    def test_the_branch_cut_flag_is_served(self):
        self.assertIs(self.read(self.view(branches_truncated=True))["branches_truncated"], True)

    def lookup(self, raw, **params):
        asked = []

        def git(only=None):
            asked.append(only)
            return raw
        return ex.read(self.store, ARC, {"kind": "git", "params": params}, git=git), asked

    def test_an_exact_worktree_lookup_asks_for_that_trees_dirt_and_answers_only_it(self):
        raw = self.view()
        raw["worktrees"].append({**raw["worktrees"][0], "path": "_scratch/wt/far", "bound_chair": "engi2"})
        out, asked = self.lookup(raw, worktree="_scratch/wt/far")
        self.assertEqual(([w["path"] for w in out["worktrees"]], out["worktrees"][0]["bound_chair"], out["branches"], asked),
                         (["_scratch/wt/far"], "engi2", [], [["_scratch/wt/far"]]))
        out, _ = self.lookup(raw, worktree="_scratch/wt/none")
        self.assertEqual((out["worktrees"], out["errors"]), ([], ["_scratch/wt/none is not a worktree of this repo"]))

    def test_an_exact_branch_lookup_answers_the_branch_and_the_trees_on_it(self):
        raw = self.view()
        raw["branches"].append({"name": "far", "tip": "cd" * 20, "merged_into_main": False})
        raw["worktrees"].append({**raw["worktrees"][0], "path": "_scratch/wt/far", "branch": "far"})
        out, asked = self.lookup(raw, branch="far")
        self.assertEqual(([b["name"] for b in out["branches"]], [w["path"] for w in out["worktrees"]], asked), (["far"], ["_scratch/wt/far"], [[]]))
        out, _ = self.lookup(raw, branch="nope")
        self.assertEqual((out["branches"], out["errors"]), ([], ["nope is not a branch of this repo"]))

    def test_the_lookup_takes_one_string_not_both_and_not_a_long_one(self):
        for params in ({"worktree": "a", "branch": "b"}, {"branch": 5}, {"worktree": "x" * 201}, {"branch": ""}):
            with self.assertRaisesRegex(ValueError, "one worktree path or one branch name"):
                self.lookup(self.view(), **params)


class DeskRead(Base):
    """S7a (orch#144): read kind desk, the DESK holder's denied and escalated approvals by class and rule, from SQLite."""

    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.parse(TOML + f'[chairs.dsk]\nvendor = "claude"\nroles = ["DESK"]\narc = "{ARC}"\n'))
        self.addCleanup(roomconfig.freeze, was)

    def approval(self, chair="dsk", decision="deny", arc=ARC, **meta):
        return db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=arc, body="Bash: git -C x stash PRIVATE: deny",
                         meta={"event": "approval", "chair": chair, "tool": "Bash", "rung": "L1", "decision": decision, "class": "destructive",
                               "rule": "destructive", "session_id": "SESS", **meta})["id"]

    def read(self, **params):
        return ex.read(self.store, ARC, {"kind": "desk", "params": params}, approvals=lambda n: self.log.by_kind("approval", arc=ARC, newest_n=n))

    def test_only_a_desk_holders_non_allow_rows_with_fixed_fields(self):
        want = self.approval()
        self.approval(decision="allow")
        self.approval(chair="eng")
        self.approval(arc="Other_arc")
        [row] = self.read()["rows"]
        row.pop("ts")
        self.assertEqual(row, {"id": want, "chair": "dsk", "tool": "Bash", "rung": "L1", "decision": "deny", "class": "destructive",
                               "rule": "destructive"})

    def test_the_call_text_and_session_are_never_served(self):
        self.approval(note="N" * 50)
        text = self.dumped(self.read())
        for hidden in ("PRIVATE", "stash", "SESS", "N" * 50):
            self.assertNotIn(hidden, text)

    def test_the_scan_window_is_named_and_older_rows_hidden_by_masking_ones_are_flagged(self):
        old = self.approval()                                    # a real older DESK denial ...
        for _ in range(6):
            self.approval(chair="eng", decision="allow")         # ... masked by later approvals of other chairs
        with mock.patch.object(ex, "DESK_SCAN", 6):
            out = self.read()
        self.assertEqual((out["rows"], out["horizon"]), ([], {"scanned": 6, "older_unread": True}))
        with mock.patch.object(ex, "DESK_SCAN", 7):
            out = self.read()
        self.assertEqual(([r["id"] for r in out["rows"]], out["horizon"]), ([old], {"scanned": 7, "older_unread": False}))
        self.assertEqual(self.read()["horizon"], {"scanned": 7, "older_unread": False})

    def test_newest_first_with_a_limit_a_more_count_and_no_source_says_unknown(self):
        ids = [self.approval() for _ in range(4)]
        out = self.read(limit=3)
        self.assertEqual(([r["id"] for r in out["rows"]], out["more"]), (ids[::-1][:3], 1))
        for limit in (0, 51, True, "2"):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "limit"):
                self.read(limit=limit)
        self.assertIn("unknown", ex.read(self.store, ARC, {"kind": "desk"}))


class LiveThreadsRead(Base):
    """P42-3: read kind live_threads, ids only; complete is true only for a whole, well-formed answer from a restored room."""

    UUID = "019a4f2e-7c1b-7d3a-9e55-0a1b2c3d4e5f"

    def read(self, rows, **params):
        return ex.read(self.store, ARC, {"kind": "live_threads", "params": params}, threads=None if rows is None else (lambda: rows))

    def test_it_serves_only_the_five_id_fields_and_is_complete(self):
        out = self.read([{"chair": "eng", "generation": 2, "slot": "current", "thread_id": self.UUID, "token": "SECRET", "workspace": "C:/w"},
                         {"slot": "appserver", "thread_id": "thr-2"}])
        self.assertEqual(out["seats"], [{"chair": "eng", "generation": 2, "slot": "current", "thread_id": self.UUID},
                                        {"slot": "appserver", "thread_id": "thr-2"}])
        self.assertIs(out["complete"], True)
        self.assertNotIn("SECRET", self.dumped(out))

    def test_a_malformed_row_or_a_daemon_with_no_occupancy_is_not_complete(self):
        out = self.read([{"slot": "appserver", "thread_id": "bad id with spaces"}])
        self.assertIs(out["complete"], False)
        out = self.read(None)
        self.assertEqual((out["complete"], "seats" in out), (False, False))

    def test_a_row_missing_or_null_in_a_required_field_is_not_complete(self):
        ok = {"chair": "eng", "generation": 2, "slot": "current", "thread_id": self.UUID}
        for bad in ({"slot": "appserver"}, {"slot": "appserver", "thread_id": None}, dict(ok, thread_id=None), {"chair": "eng", "slot": "seating", "thread_id": "t"},
                    {"thread_id": "t"}, {k: v for k, v in ok.items() if k != "chair"}, dict(ok, slot="bogus"), {"slot": "held", "thread_id": "t"}):
            with self.subTest(row=bad):
                self.assertIs(self.read([ok, bad])["complete"], False)
        self.assertIs(self.read([ok, {"slot": "appserver", "thread_id": "t"}])["complete"], True)

    def test_a_trimmed_list_is_not_complete_and_a_param_is_refused(self):
        with mock.patch.object(ex, "READ_BYTES", 600):
            out = self.read([{"slot": "appserver", "thread_id": f"thr-{i:04d}"} for i in range(200)])
        self.assertIs(out["complete"], False)
        with self.assertRaisesRegex(ValueError, "live_threads does not take"):
            self.read([], since=1)


class GuestsRead(Base):
    """P46-8: read kind guests, the six safe fields per guest; complete is true only for a whole, well-formed, uncut answer."""

    ROW = {"name": "cowork", "revoked": False, "wake": "codex_queue", "joined": True, "added_by": "steward:" + "a" * 32, "unarmed_why": None}

    def read(self, rows, **params):
        return ex.read(self.store, ARC, {"kind": "guests", "params": params}, guests=None if rows is None else (lambda: rows))

    def test_it_serves_only_the_six_fields_and_keeps_the_receipt_bound_added_by_whole(self):
        out = self.read([{**self.ROW, "thread": "01a106c9-00ec-7511-a354-eb94cabc9083", "session": "S", "token": "SECRET", "sha256": "f" * 64},
                         {**self.ROW, "name": "other", "unarmed_why": "no thread was given"}])
        self.assertEqual(out["guests"][0], {k: v for k, v in self.ROW.items() if v is not None})
        self.assertEqual(out["guests"][1]["unarmed_why"], "no thread was given")
        self.assertIs(out["complete"], True)
        self.assertEqual(out["guests"][0]["added_by"], "steward:" + "a" * 32, "a 32-hex receipt id is not mistaken for a token")
        for secret in ("01a106c9", "SECRET", "f" * 64):
            self.assertNotIn(secret, self.dumped(out))

    def test_an_unseated_flag_is_served_so_a_recoverable_guest_reads_apart_from_a_burned_one_and_a_malformed_flag_is_not_complete(self):
        out = self.read([{**self.ROW, "revoked": True, "unseated": True}, {**self.ROW, "name": "burned", "revoked": True, "unseated": False}])
        self.assertEqual((out["guests"][0]["unseated"], out["guests"][1]["unseated"], out["complete"]), (True, False, True))
        self.assertIs(self.read([{**self.ROW, "unseated": "yes"}])["complete"], False)
        self.assertIs(self.read([self.ROW])["complete"], True, "an older room that sends no flag is still complete")

    def test_an_unreadable_registry_or_a_daemon_with_none_is_unknown_never_no_guests(self):
        out = self.read(None)
        self.assertEqual((out["complete"], "guests" in out), (False, False))
        self.assertIn("no guest registry", out["unknown"])
        out = ex.read(self.store, ARC, {"kind": "guests"}, guests=mock.Mock(side_effect=ValueError("corrupt")))
        self.assertEqual((out["complete"], "guests" in out), (False, False))
        self.assertIn("ValueError", out["unknown"])

    def test_a_malformed_field_is_not_complete(self):
        for bad in ({"revoked": "no"}, {"joined": 1}, {"name": "bad name"}, {"unarmed_why": 7}):
            with self.subTest(bad=bad):
                self.assertIs(self.read([self.ROW, {**self.ROW, "name": "x1", **bad}])["complete"], False)
        self.assertIs(self.read([]).get("complete"), True)

    def test_a_row_missing_a_reconciling_field_is_not_complete_but_a_null_added_by_or_reason_is(self):
        for key in ("name", "revoked", "wake", "joined"):
            for gone in ({key: None}, {k: v for k, v in self.ROW.items() if k != key}):
                with self.subTest(key=key, gone=sorted(gone)):
                    row = {**self.ROW, **gone} if key in gone else gone
                    self.assertIs(self.read([self.ROW, row])["complete"], False)
        self.assertIs(self.read([{**self.ROW, "added_by": None, "unarmed_why": None}])["complete"], True)

    def test_a_trimmed_list_is_not_complete_and_a_param_is_refused(self):
        with mock.patch.object(ex, "READ_BYTES", 700):
            out = self.read([{**self.ROW, "name": f"g{i:03d}"} for i in range(100)])
        self.assertIs(out["complete"], False)
        self.assertIn("guests", out["cut"])
        with self.assertRaisesRegex(ValueError, "guests does not take"):
            self.read([], name="cowork")


class AnchorRead(Base):
    """P46: read kind `anchor`, the boot manifest's doc names, modes and hashes from the accepted `booted` event; never a path or text."""
    SHA = "a" * 64
    DOCS = [{"name": "OWNER-RULES.md", "mode": "read", "sha256": "1" * 64}, {"name": "T_arc_Project_Canon.md", "mode": "read", "sha256": "2" * 64},
            {"name": "Coding_Index.md", "mode": "index"}]

    def read(self, **params):
        return ex.read(self.store, ARC, {"kind": "anchor", "params": params})

    def boot(self, chair="oc", generation=3, docs=None, arc=ARC, event="booted"):
        db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=arc, body=f"{chair} {event}",
                  meta={"event": event, "chair": chair, "generation": generation, "sha256": self.SHA, "count": 2,
                        "manifest": "C:/secret/place/oc_g3.md", **({"docs": docs} if docs is not None else {})})

    def test_kind_is_listed_and_an_unknown_param_is_refused_by_name(self):
        self.assertIn("anchor", ex.READ_KINDS)
        with self.assertRaisesRegex(ValueError, "anchor does not take"):
            self.read(since=1)

    def test_no_ack_or_no_docs_says_unknown_never_an_empty_answer_that_reads_as_served(self):
        self.assertIn("no accepted boot ack", self.read()["unknown"])
        self.boot(event="boot_ack_refused", docs=self.DOCS)                         # a refused ack is not an ack
        self.boot(arc="Other_arc", docs=self.DOCS)                                  # another arc's is not this room's
        self.assertIn("no accepted boot ack", self.read()["unknown"])
        self.boot(docs=[])
        self.assertEqual(self.read()["unknown"], "the boot event names no docs")
        self.assertNotIn("docs", self.read())

    def test_the_default_chair_is_the_oc_and_the_answer_is_names_modes_and_hashes_only(self):
        self.boot(docs=self.DOCS)
        out = self.read()
        self.assertEqual((out["chair"], out["generation"], out["source"], out["count"], out["sha256"]), ("oc", 3, "boot_manifest", 2, self.SHA))
        self.assertEqual(out["docs"], self.DOCS)
        self.assertNotIn("C:/secret/place", self.dumped(out))
        self.assertEqual(out["problems"], [])

    def test_the_newest_generation_wins_and_a_named_chair_must_be_this_rooms(self):
        self.boot(generation=2, docs=[{"name": "Old.md", "mode": "read", "sha256": "3" * 64}])
        self.boot(generation=3, docs=self.DOCS)
        self.boot(generation=1, docs=[{"name": "Older.md", "mode": "read"}])           # logged later, an older generation
        self.assertEqual(self.read()["generation"], 3)
        self.boot(chair="eng", generation=1, docs=[{"name": "Eng.md", "mode": "index"}])
        self.assertEqual(self.read(chair="eng")["docs"], [{"name": "Eng.md", "mode": "index"}])
        for bad in ("other", "nobody", 7):
            with self.subTest(chair=bad), self.assertRaisesRegex(ValueError, "name of a chair of this room"):
                self.read(chair=bad)

    def test_a_resumed_generation_that_acks_a_new_manifest_serves_the_newest_ack(self):
        first = [{"name": "Old.md", "mode": "read", "sha256": "3" * 64}]
        self.boot(generation=3, docs=first)
        self.boot(generation=3, docs=self.DOCS)                                       # same generation, later event: its newer manifest
        self.assertEqual(self.read()["docs"], self.DOCS)
        self.boot(generation=2, docs=first)                                           # logged last, an older generation: never wins
        self.assertEqual(self.read()["docs"], self.DOCS)

    def test_a_malformed_doc_row_is_named_and_dropped_not_served(self):
        self.boot(docs=self.DOCS + [{"name": "x.md", "mode": "read", "sha256": "not-a-digest"}, "junk"])
        out = self.read()
        self.assertEqual(out["docs"][:3], self.DOCS)
        self.assertEqual(out["docs"][3], {"name": "x.md", "mode": "read"})
        self.assertIn("anchor.docs[3].sha256: malformed", out["problems"])


if __name__ == "__main__":
    unittest.main()
