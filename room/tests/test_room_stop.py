"""P25-1: the stopped-room proof (six checks, each failing closed). Identity checks run for real against this process;
everything else is a fixture folder."""
import json
import os
import pathlib
import tempfile
import time
import unittest
from unittest import mock

from room import room_stop, shim

ME = os.getpid(), shim.created_at(shim.current_process())
GONE_PID = 4000000004                    # no such process: OpenProcess fails with ERROR_INVALID_PARAMETER
OLD = time.time() - 10 * 86400


def batch(**mine):
    room = {"task_state": "Disabled", "helper_running": False, "listener": False, "daemons": 0, "lifecycle": [], "census": []}
    return {"controls": {"pid_seen": True, "port_135": True, "null_lines": []}, "rooms": {"alpha": {**room, **mine}}}


class Identity(unittest.TestCase):
    def test_the_four_outcomes_each_with_its_control(self):
        self.assertEqual(room_stop.identity_state(*ME), "live")                                  # positive control: this very process
        self.assertEqual(room_stop.identity_state(ME[0], ME[1] + 1), "reused")
        self.assertEqual(room_stop.identity_state(GONE_PID, 5), "gone")
        for bad in ((None, 5), (ME[0], None), (0, 5), (ME[0], True), ("1", 5)):
            self.assertEqual(room_stop.identity_state(*bad), "unreadable", bad)

    def test_a_pid_alone_is_gone_running_or_unreadable_and_only_gone_proves_anything(self):
        self.assertEqual(room_stop.pid_state(ME[0]), "running")                                  # positive control: this very process
        self.assertEqual(room_stop.pid_state(GONE_PID), "gone")
        for bad in (None, 0, -5, "1", True):
            self.assertEqual(room_stop.pid_state(bad), "unreadable", bad)


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name) / "alpha"
        (self.home / "state").mkdir(parents=True)
        self.entry = {"id": "alpha", "port": 8791, "room_home": str(self.home)}
        self.row = {"id": "alpha", "up": False, "error": None}

    def gen(self, chair="c1", g=1, report=None, key=True, revoked=False, age=None):
        d = self.home / "chairs" / chair / f"g{g}"
        d.mkdir(parents=True, exist_ok=True)
        if report is not None:
            (d / "shim.json").write_text(report if isinstance(report, str) else json.dumps(report), encoding="utf-8")
        for name, wanted in (("inject.key", key), ("inject.key.revoked", revoked)):
            if wanted:
                (d / name).write_text("00" * 32, encoding="ascii")
                if age is not None:
                    os.utime(d / name, (age, age))
        return d

    def pairs(self, shim_state="gone", child_state="gone"):
        pick = {"gone": (GONE_PID, 5), "live": ME, "reused": (ME[0], ME[1] + 1)}
        (sp, sc), (cp, cc) = pick[shim_state], pick[child_state]
        return {"shim_pid": sp, "shim_created": sc, "child_pid": cp, "child_created": cc}

    def prove(self, b=None, probe=lambda port, timeout: None, row=None):
        return room_stop.proved_stopped(self.entry, row or self.row, b or batch(), probe)

    def refused(self, why, **kw):
        proved, got = self.prove(**kw)
        self.assertFalse(proved, got)
        self.assertIn(why, got)


class Proof(Fixture):
    def test_a_clean_stopped_room_is_proved_and_the_evidence_says_recorded_only(self):
        self.gen(report=self.pairs("gone", "reused"), key=True)
        proved, why = self.prove()
        self.assertTrue(proved, why)
        self.assertIn("1 pane report(s) gone", why)
        self.assertIn("recorded only", why)

    def test_a_room_that_is_up_or_has_a_real_error_is_not_a_candidate(self):
        self.refused("up or its port", row={**self.row, "up": True})
        self.refused("up or its port", row={**self.row, "error": "port 8791 reports room_id 'x'"})
        self.assertTrue(self.prove(row={**self.row, "error": "no answer", "unanswered": True})[0])

    def test_s1_the_task_must_be_disabled(self):
        for state in ("Ready", "Running", "Queued", "Missing", None):
            self.refused("not Disabled", b=batch(task_state=state))

    def test_s2_an_operation_in_flight_or_an_unreadable_receipt_is_not_proved(self):
        self.refused("helper task", b=batch(helper_running=True))
        self.refused("helper task", b=batch(helper_running=None))
        receipt = self.home / "restart.json"
        for body, why in (({"state": "running", "ts": time.time(), "op_id": "x"}, "in flight"),
                          ({"state": "accepted", "ts": time.time() - 5}, "in flight"),
                          ({"state": "bogus", "ts": 1}, "unsupported state"),
                          ({"state": "ok"}, "no timestamp"),
                          ({"state": "ok", "ts": 1, "room_id": "beta"}, "names room"),
                          ([1], "unsupported state"), ("not json{", "not JSON")):
            receipt.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
            self.refused(why)
        receipt.write_text(json.dumps({"state": "running", "ts": time.time() - 99999}), encoding="utf-8")
        self.assertTrue(self.prove()[0])                                           # stale in flight with no helper: not a block
        receipt.unlink()
        receipt.mkdir()                                                            # unreadable as a file
        self.refused("will not read")

    def test_s3_a_listener_an_answer_or_an_incomplete_read_is_not_proved(self):
        self.refused("listens on port", b=batch(listener=True))
        self.refused("listens on port", b=batch(listener=None))
        b = batch()
        b["controls"]["port_135"] = False
        self.refused("incomplete (port 135", b=b)
        self.refused("answers", probe=lambda port, timeout: {"room_id": "alpha"})
        self.refused("no clean refusal", probe=mock.Mock(side_effect=OSError("timed out")))
        self.refused("no clean refusal", probe=mock.Mock(side_effect=ValueError("bad body")))

    def test_s4_a_daemon_a_lifecycle_process_or_an_incomplete_read_is_not_proved(self):
        self.refused("1 daemon", b=batch(daemons=1))
        self.refused("None daemon", b=batch(daemons=None))
        self.refused("lifecycle operation", b=batch(lifecycle=[4242]))
        b = batch()
        b["controls"]["pid_seen"] = False
        self.refused("incomplete (this script", b=b)
        b = batch()
        b["controls"]["null_lines"] = ["claude.exe"]
        self.refused("census is unreadable", b=b)

    def test_the_unreadable_census_names_each_row_and_the_listener_owner_first(self):
        b = batch(listener_pid=[900])
        b["controls"]["null_lines"] = [{"name": "node.exe", "pid": 5, "created": 1}, {"name": "python.exe", "pid": 900, "created": 2}]
        self.refused("no command line: python.exe 900 created 2 room-associated, node.exe 5 created 1 global fallback", b=b)
        b["controls"]["null_lines"] = [{"name": "node.exe", "pid": 5, "created": None}, "claude.exe"]
        self.refused("node.exe 5 created unavailable global fallback, claude.exe None created unavailable (legacy row) global fallback", b=b)
        b["controls"].update(null_lines=[{"name": "wt.exe", "pid": 6, "created": 4}], null_gone=2, null_resolved=1)
        self.refused("wt.exe 6 created 4 global fallback; rechecked once: 2 gone, 1 resolved", b=b)
        b["controls"]["null_lines"] = None
        self.refused("no-command-line control is missing or malformed", b=b)

    def test_a_process_naming_the_chairs_folder_blocks_with_no_report_at_all(self):
        """A shim still spawning, or a stream chair: no shim.json yet, but the process table sees it."""
        self.gen(report=None, key=False)
        self.refused("names its chairs folder (python.exe 321)", b=batch(census=[{"pid": 321, "name": "python.exe", "created": 1}]))
        self.refused("census returned nothing", b=batch(census=None))

    def test_s5_every_report_pair_must_be_gone_or_reused(self):
        self.gen(report=self.pairs("live", "gone"))
        self.refused("shim")
        shutil_target = self.home / "chairs"
        for p in shutil_target.rglob("shim.json"):
            p.write_text(json.dumps(self.pairs("gone", "live")), encoding="utf-8")
        self.refused("child")
        for p in shutil_target.rglob("shim.json"):
            p.write_text("{not json", encoding="utf-8")
        self.refused("not JSON")
        for p in shutil_target.rglob("shim.json"):
            p.write_text("[1]", encoding="utf-8")
        self.refused("not an object")

    def test_a_pair_that_will_not_identify_is_not_proved(self):
        self.gen(report={**self.pairs(), "child_created": 0})                           # present but not a usable creation time
        self.refused("child")

    def test_an_attempted_generation_is_not_proved_at_any_age(self):
        """spawn.py writes inject.key then launches; a report may never come, and a WT launch can land late. Age proves nothing."""
        for age in (None, OLD):
            d = self.gen(report=None, key=True, age=age)
            self.refused("unaccounted for")
            (d / "inject.key").unlink()
        self.assertTrue(self.prove()[0])                                               # no key left: nothing can launch from it

    def test_an_incomplete_report_with_a_key_is_still_an_attempted_launch(self):
        self.gen(report={"shim_pid": ME[0], "shim_created": ME[1], "error": "pty failed"}, key=True)
        self.refused("unaccounted for")

    def test_a_present_incomplete_report_blocks_with_or_without_a_key_except_the_documented_early_failure(self):
        for report in ({}, {"shim_pid": ME[0]}, {"exit_code": 1}, {"error": 5}, {"error": None}):
            d = self.gen(report=report, key=False)
            self.refused("not a complete report")                                    # no key and still not proved
            (d / "shim.json").unlink()
        d = self.gen(report={"error": "no PseudoConsole"}, key=False)
        self.assertTrue(self.prove()[0])                                           # string error and no key: the shim never ran a vendor
        (d / "inject.key").write_text("00" * 32, encoding="ascii")
        self.refused("unaccounted for")                                              # the same report with a key is an attempted launch

    def test_a_present_incomplete_report_is_unreadable_even_with_a_key(self):
        for report in ({}, {"shim_pid": ME[0]}, {"exit_code": 1}, {"error": 5}, {"error": None}):
            d = self.gen(report=report, key=True)
            self.assertEqual(room_stop.generation_state(d)[0], "unreadable", report)
            self.refused("not a complete report")
            (d / "shim.json").unlink()
            (d / "inject.key").unlink()
        d = self.gen(report={"error": "no PseudoConsole"}, key=True)
        self.assertEqual(room_stop.generation_state(d)[0], "attempted")                # the documented early failure stays explicit

    UNPAIRED = {"chair": "c1", "key": "c1", "nonce": "n1", "headless": True, "error": "OSError: boom", "exit_code": 1,
                "exited_at": 1760000000.5}

    def test_the_exact_headless_error_report_with_a_key_is_unpaired_error_and_the_proof_names_it(self):
        d = self.gen(report=self.UNPAIRED, key=True)
        self.assertEqual(room_stop.generation_state(d)[0], "unpaired_error")       # never closed
        proved, got = self.prove()
        self.assertTrue(proved, got)
        self.assertIn("1 headless error report(s) with no pid pairs", got)
        self.assertIn("empty chairs-folder census", got)
        self.assertIn("does not say the launch never happened", got)

    def test_any_other_report_shape_with_a_key_keeps_its_old_verdict(self):
        bad = [{k: v for k, v in self.UNPAIRED.items() if k != "exited_at"}, {**self.UNPAIRED, "headless": False},
               {**self.UNPAIRED, "headless": 1}, {**self.UNPAIRED, "exit_code": True}, {**self.UNPAIRED, "exit_code": 2},
               {**self.UNPAIRED, "exited_at": True}, {**self.UNPAIRED, "exited_at": 0}, {**self.UNPAIRED, "exited_at": "now"},
               {**self.UNPAIRED, "error": ""}, {**self.UNPAIRED, "error": 5}, {**self.UNPAIRED, "nonce": None},
               {**self.UNPAIRED, "extra": 1}, {**self.UNPAIRED, "shim_pid": 1}, {**self.UNPAIRED, "shim_pid": 1, "shim_created": 2}]
        for report in bad:
            d = self.gen(report=report, key=True)
            self.assertNotEqual(room_stop.generation_state(d)[0], "unpaired_error", report)
            self.assertFalse(self.prove()[0], report)
            (d / "shim.json").unlink()
        d = self.gen(report=None, key=True)                                         # a key and no report at all
        self.assertEqual(room_stop.generation_state(d)[0], "attempted")
        self.refused("unaccounted for")

    def test_an_unpaired_error_is_accepted_only_past_every_other_gate(self):
        self.gen(report=self.UNPAIRED, key=True)
        self.assertTrue(self.prove()[0])
        self.refused("names its chairs folder", b=batch(census=[{"name": "shim.py", "pid": 7}]))      # a live shim names its --dir

    def test_an_accounted_generation_with_a_stale_key_on_disk_is_still_proved_by_the_gate(self):
        """spawn_chair re-keys and unlinks the report before any launch, so a stale key beside a gone report starts nothing."""
        d = self.gen(report=self.pairs("gone", "gone"), key=True)
        self.assertTrue(self.prove()[0])
        self.assertTrue((d / "inject.key").exists())

    def test_a_revoked_key_closes_the_generation_and_a_plain_missing_one_too(self):
        self.gen(report=None, key=False, revoked=True)
        self.gen(chair="c2", report=None, key=False)
        self.assertTrue(self.prove()[0])

    def test_a_missing_home_is_not_proved_but_a_missing_chairs_folder_is_no_panes(self):
        self.assertTrue(self.prove()[0])
        self.entry["room_home"] = str(self.home / "nope")
        self.refused("room home is missing")

    def test_s6_a_recorded_app_server_must_be_gone_and_an_unreadable_ledger_is_not_proved(self):
        ledger = self.home / "state" / "codex_appservers.json"
        ledger.write_text(json.dumps({"1.1": {"pid": GONE_PID, "created": 5}, "2.2": {"pid": ME[0], "created": ME[1] + 1}}))
        proved, why = self.prove()
        self.assertTrue(proved, why)
        self.assertIn("2 recorded app-server(s) gone", why)
        ledger.write_text(json.dumps({"1.1": {"pid": ME[0], "created": ME[1]}}))
        self.refused("recorded Codex app-server")
        ledger.write_text("nope")
        self.refused("ledger will not read")
        ledger.write_text("[]")
        self.refused("not an object of rows")


class LegacyReports(Fixture):
    REPORT = {"chair": "c1", "shim_pid": 2012, "child_pid": 44316,
              "started_at": 100.0, "exited_at": 200.0, "exit_code": 4294967295}

    def legacy(self, report=None, chair="c1", key=False):
        unit = self.home / "chairs" / chair
        unit.mkdir(parents=True, exist_ok=True)
        (unit / "shim.json").write_text(json.dumps(self.REPORT if report is None else report), encoding="utf-8")
        if key:
            (unit / "inject.key").write_text("00" * 32, encoding="ascii")
        return unit

    def check(self, read, census=None):
        with mock.patch.object(room_stop.room_tasks, "created_snapshot", read):
            return self.prove(b=batch(census=census or []))

    def test_both_absent_accounts_legacy_reports(self):
        self.legacy(key=True)
        self.legacy(chair="c2")
        read = mock.Mock(return_value={"control": True, "rows": {}})
        proved, why = self.check(read)
        self.assertTrue(proved, why)
        self.assertIn("2 pane report(s) gone", why)
        self.assertEqual(read.call_count, 1)    # one per proof, shared across both reports

    def test_either_present_pid_including_reuse_or_unknown_creation_blocks_proof(self):
        self.legacy()
        for pid in (2012, 44316):
            for created in (1, 99999999, None):
                with self.subTest(pid=pid, created=created):
                    proved, why = self.check(mock.Mock(return_value={"control": True, "rows": {str(pid): created}}))
                    self.assertFalse(proved)
                    for text in ("c1", "shim_created", "child_created", str(pid), "present"):
                        self.assertIn(text, why)

    def test_failed_or_partial_snapshot_blocks_proof_with_the_reason(self):
        self.legacy()
        for result in (None, {"control": False, "rows": {}}, {"control": True, "rows": []}, {"rows": {}}):
            with self.subTest(result=result):
                proved, why = self.check(mock.Mock(return_value=result))
                self.assertFalse(proved)
                self.assertIn("snapshot incomplete", why)
        proved, why = self.check(mock.Mock(side_effect=OSError("CIM failed")))
        self.assertFalse(proved)
        self.assertIn("snapshot read failed (OSError: CIM failed)", why)

    def test_malformed_and_one_creation_field_reports_are_never_legacy(self):
        bad = [{}, {"exit_code": 1}, {**self.REPORT, "shim_created": 1000}, {**self.REPORT, "child_created": None}]
        for field, value in (("shim_pid", 0), ("child_pid", True), ("exit_code", None), ("exit_code", True),
                             ("started_at", None), ("exited_at", float("nan")), ("exited_at", float("inf")),
                             ("exited_at", True), ("exited_at", 50)):
            bad.append({**self.REPORT, field: value})
        for report in bad:
            with self.subTest(report=report):
                self.legacy(report)
                read = mock.Mock(return_value={"control": True, "rows": {}})
                proved, why = self.check(read)
                self.assertFalse(proved)
                self.assertIn("not a complete report", why)
                read.assert_not_called()

    def test_legacy_accounting_does_not_bypass_the_process_census(self):
        self.legacy()
        proved, why = self.check(mock.Mock(return_value={"control": True, "rows": {}}),
                                 census=[{"name": "claude.exe", "pid": 9, "created": None}])
        self.assertFalse(proved)
        self.assertIn("names its chairs folder", why)

    def dated(self, read):
        """A dated pair whose handle the OS refuses, accounted against the snapshot `read` returns (the stopped proof's fallback)."""
        self.gen(report=self.pairs())
        with mock.patch.object(room_stop, "identity_state", return_value="unreadable"), \
                mock.patch.object(room_stop.room_tasks, "created_snapshot", read):
            return self.prove()

    def test_an_unreadable_dated_pair_is_accounted_by_absence_or_a_different_creation_time(self):
        for rows in ({}, {"4242": 7}, {"1": 5, str(GONE_PID): 5 + 10 ** 12}):      # absent, an unrelated pid, then reused far past the slack
            with self.subTest(rows=rows):
                read = mock.Mock(return_value={"control": True, "rows": rows})
                proved, why = self.dated(read)
                self.assertTrue(proved, why)
                self.assertEqual(read.call_count, 1)        # one read per proof, shared by every pair and unit

    def test_an_unreadable_dated_pair_with_the_same_invalid_or_no_creation_time_still_blocks(self):
        same, none = "is unreadable (unresolved: same creation time", "is unreadable (unresolved: the snapshot has no creation time"
        for rows, cause in (({str(GONE_PID): 5}, same), ({str(GONE_PID): None}, none), ({str(GONE_PID): 0}, none),
                            ({str(GONE_PID): True}, none)):
            with self.subTest(rows=rows):
                proved, why = self.dated(mock.Mock(return_value={"control": True, "rows": rows}))
                self.assertFalse(proved)
                self.assertIn(cause, why)       # the block names the snapshot's own reason

    def test_an_unreadable_dated_pair_with_a_failed_or_incomplete_snapshot_still_blocks(self):
        for read, cause in ((mock.Mock(return_value=None), "snapshot incomplete"),
                            (mock.Mock(return_value={"control": False, "rows": {}}), "snapshot incomplete"),
                            (mock.Mock(return_value={"control": True, "rows": []}), "snapshot incomplete"),
                            (mock.Mock(side_effect=OSError("CIM failed")), "snapshot read failed (OSError: CIM failed)")):
            with self.subTest(cause=cause):
                proved, why = self.dated(read)
                self.assertFalse(proved)
                self.assertIn("is unreadable (unresolved: " + cause, why)


class Reap(Fixture):
    """P46-21: a stopped room's surviving seats are ended by identity, on a clean read only, and the proof stays a separate read."""
    SHIM = {"pid": 10, "name": "python.exe", "created": 4, "shape": "shim"}
    CLAUDE = {"pid": 11, "name": "claude.exe", "created": 5, "shape": "claude"}
    OTHER = {"pid": 12, "name": "python.exe", "created": 6, "shape": "other"}

    def ledger(self, **rows):
        (self.home / "state" / "codex_appservers.json").write_text(json.dumps(rows), encoding="utf-8")

    def reap(self, b=None):
        self.ended = []

        def end(pid, created, wait_s=5.0, slack=0):
            self.ended.append((pid, created, slack))
            return "stopped"
        return room_stop.reap_seats(self.entry, b or batch(), end=end)

    def test_it_ends_a_shim_and_a_claude_row_shims_first_with_the_wmi_slack_and_leaves_any_other_shape(self):
        out, skipped = self.reap(batch(census=[self.OTHER, self.CLAUDE, self.SHIM]))
        self.assertIsNone(skipped)
        self.assertEqual(self.ended, [(10, 4, room_stop.WMI_SLACK_TICKS), (11, 5, room_stop.WMI_SLACK_TICKS)])
        self.assertEqual(out, ["python.exe 10 (shim): stopped", "claude.exe 11 (claude): stopped", "python.exe 12: left alone (shape 'other')"])

    def test_nothing_is_ended_while_a_listener_a_daemon_or_a_lifecycle_operation_remains(self):
        for mine in ({"listener": True}, {"daemons": 1}, {"daemons": None}, {"lifecycle": [99]}):
            with self.subTest(mine=mine):
                out, skipped = self.reap(batch(census=[self.SHIM], **mine))
                self.assertEqual((out, self.ended), ([], []))
                self.assertIn("still there", skipped)

    def test_an_incomplete_or_unreadable_read_ends_nothing_and_raises(self):
        broken = batch(census=[self.SHIM])
        reads = {"no process control": {**broken, "controls": {"pid_seen": False, "port_135": True, "null_lines": []}},
                 "no listener control": {**broken, "controls": {"pid_seen": True, "port_135": False, "null_lines": []}},
                 "unreadable lines": {**broken, "controls": {"pid_seen": True, "port_135": True, "null_lines": [{"name": "claude.exe", "pid": 3}]}},
                 "no census": batch(census=None),
                 "a census row that is not an object": batch(census=["10"])}
        for why, b in reads.items():
            with self.subTest(why=why), self.assertRaises(ValueError):
                self.reap(b)
            self.assertEqual(self.ended, [], why)
        (self.home / "state" / "codex_appservers.json").write_text("not json", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ledger will not read"):
            self.reap(batch(census=[self.SHIM]))
        self.assertEqual(self.ended, [])

    def test_a_recorded_codex_app_server_is_ended_by_its_exact_pair_only_while_live(self):
        self.ledger(live={"pid": ME[0], "created": ME[1]}, gone={"pid": GONE_PID, "created": 5},
                    reused={"pid": ME[0], "created": ME[1] + 1}, odd={"pid": ME[0], "created": None})
        out, _ = self.reap()
        self.assertEqual(self.ended, [(ME[0], ME[1], 0)])                       # exact: no slack on a handle's own creation time
        self.assertEqual(out, [f"Codex app-server {ME[0]}: stopped", f"Codex app-server {ME[0]}: left alone (its identity does not read)"])

    def test_a_process_that_will_not_end_is_named_and_proves_nothing(self):
        out, _ = room_stop.reap_seats(self.entry, batch(census=[self.SHIM]), end=lambda pid, created, wait_s=5.0, slack=0: "reused")
        self.assertEqual(out, ["python.exe 10 (shim): reused"])
        self.refused("names its chairs folder", b=batch(census=[self.SHIM]))      # the proof reads fresh and still refuses

    def test_a_row_with_no_usable_identity_is_not_ended(self):
        out, _ = self.reap(batch(census=[{**self.SHIM, "created": None}, {**self.CLAUDE, "pid": 0}]))
        self.assertEqual(self.ended, [])
        self.assertEqual(out, ["python.exe 10 (shim): NOT stopped: no usable identity", "claude.exe 0 (claude): NOT stopped: no usable identity"])

    def test_seats_left_names_the_census_and_the_live_app_servers_and_fails_closed_on_a_bad_read(self):
        self.assertEqual(room_stop.seats_left(self.entry, batch()), [])
        self.ledger(live={"pid": ME[0], "created": ME[1]}, gone={"pid": GONE_PID, "created": 5})
        self.assertEqual(room_stop.seats_left(self.entry, batch(census=[self.CLAUDE])), ["claude.exe 11", f"Codex app-server {ME[0]}"])
        with self.assertRaises(ValueError):
            room_stop.seats_left(self.entry, batch(census=None))
        with self.assertRaises(ValueError):
            room_stop.seats_left(self.entry, {**batch(), "controls": {"pid_seen": True, "port_135": False, "null_lines": []}})


if __name__ == "__main__":
    unittest.main()
