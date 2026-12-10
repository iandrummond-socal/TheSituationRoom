"""orch#53 S5: the product canon server's declare/undeclare and their store (room/canon_decls.py).

Pinned here: writes are refused by name until the decls_moved marker exists and every room reports the new path; the marker check, the
room check, the first-write flag and the save all happen under the one lock rollback holds; declare writes only the caller's own
sid; undeclare keeps the legacy librarian's any-sid reach and records the verified caller; an imported record grants no ownership; the store is
read by the room's own parser; and the output matches the legacy librarian's where it should (the oracle is its source, skipped when it is
not on the machine)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from room import canon_decls, canon_sessions, decls_cutover, roster
from room.canon_decls import DeclError, Decls
from room.canon_sessions import StoreError
from room.registry_import import RegistryError
from room.tests.test_canon_serve import NOW, ORACLE, FixedClock, load_oracle

OWNER, OTHER, IMPORTED = "sid_owner", "sid_other", "sid_imported"


class FakeSessions:
    def get(self, sid):
        return {"instance": "codex"} if sid in (OWNER, OTHER) else None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.off = []
        self.decls = Decls(self.base / "machine", rooms_off=lambda path: list(self.off))
        self.relay = self.base / "relay"
        for patch in (mock.patch.object(canon_decls, "relay_root", lambda: self.relay),
                      mock.patch.object(canon_decls, "datetime", FixedClock),
                      mock.patch.object(canon_decls, "SESSIONS", [FakeSessions()]),
                      mock.patch.object(canon_decls, "_stamp", lambda tool: None),
                      mock.patch.object(canon_decls, "STORE", [self.decls])):
            patch.start()
            self.addCleanup(patch.stop)
        self.moved()

    def moved(self):
        self.decls.folder.mkdir(parents=True, exist_ok=True)
        self.decls.marker.write_bytes(b"")

    def seed(self, data):
        self.decls.folder.mkdir(parents=True, exist_ok=True)
        self.decls.path.write_text(json.dumps(data), encoding="utf-8")

    def store(self):
        return json.loads(self.decls.path.read_text(encoding="utf-8"))

    def as_(self, caller, fn, *args, **kwargs):
        token = canon_sessions.CURRENT.set(caller)
        try:
            return fn(*args, **kwargs)
        finally:
            canon_sessions.CURRENT.reset(token)


class Gate(Base):
    def test_no_marker_refuses_by_name_and_writes_nothing(self):
        self.decls.marker.unlink()
        with self.assertRaisesRegex(DeclError, "decls_moved marker is absent"):
            self.as_(OWNER, canon_decls.declare, arc="P_one", seat="cc", instance="cc1")
        self.assertFalse(self.decls.path.exists() or self.decls.written.exists())

    def test_a_room_off_the_new_path_refuses_by_name_and_writes_nothing(self):
        self.off = ["fde"]
        for call in (lambda: canon_decls.declare(arc="P_one"), lambda: canon_decls.undeclare(OWNER)):
            with self.assertRaisesRegex(DeclError, r"every room reports.*\['fde'\]"):
                self.as_(OWNER, call)
        self.assertFalse(self.decls.path.exists() or self.decls.written.exists())

    def test_the_room_check_names_down_wrong_id_missing_key_old_path_and_unreadable_rooms(self):
        want = str(self.decls.path)
        # same file, spelled differently: case-folded on Windows, a trailing slash on a case-sensitive POSIX disk
        answers = {1: {"room_id": "ok", "decls_path": want.replace("\\", "/").upper() if os.name == "nt" else want + "/"},
                   2: None, 3: {"room_id": "other", "decls_path": want}, 4: {"room_id": "oldbuild"},
                   5: {"room_id": "stale", "decls_path": r"c:\claude-MCP\config\anchor_sessions.json"}, 6: OSError("hung")}
        rooms = {name: {"port": port} for port, name in zip(answers, ("ok", "down", "wrong", "oldbuild", "stale", "hung"))}

        def identity(port):
            if isinstance(answers[port], Exception):
                raise answers[port]
            return answers[port]
        with mock.patch.object(canon_decls.registry, "load", lambda: rooms), mock.patch.object(canon_decls.local_http, "identity", identity):
            self.assertEqual(canon_decls.rooms_off_new_path(want), ["down", "wrong", "oldbuild", "stale", "hung"])

    def test_an_unreadable_registry_refuses_by_name_and_is_never_read_as_no_rooms_off(self):
        with mock.patch.object(canon_decls.registry, "load", side_effect=RegistryError("rooms.json is not JSON")):
            with self.assertRaisesRegex(DeclError, "room registry is unreadable: rooms.json is not JSON"):
                canon_decls.rooms_off_new_path(self.decls.path)
            self.decls.rooms_off = canon_decls.rooms_off_new_path
            with self.assertRaisesRegex(DeclError, "room registry is unreadable"):
                self.as_(OWNER, canon_decls.declare, arc="P_one")
        self.assertFalse(self.decls.path.exists() or self.decls.written.exists())

    def test_a_corrupt_store_fails_loud_and_is_not_replaced(self):
        self.decls.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(StoreError):
            self.as_(OWNER, canon_decls.declare, arc="P_one")
        self.assertEqual(self.decls.path.read_text(encoding="utf-8"), "{not json")

    def test_a_failed_save_fails_the_call_and_leaves_the_flag_so_rollback_stays_refused(self):
        with mock.patch.object(canon_decls, "_write", side_effect=OSError("disk full")), self.assertRaises(StoreError):
            self.as_(OWNER, canon_decls.declare, arc="P_one")
        self.assertTrue(self.decls.has_written() and not self.decls.path.exists())
        with self.assertRaisesRegex(RegistryError, "rollback refused"):
            decls_cutover.rollback(self.decls)


class Lock(Base):
    def test_the_precheck_and_the_write_are_one_critical_section_with_rollback(self):
        """REV 521888: a writer that passed its marker check cannot write after rollback removed the marker. Order 1: the writer is
        inside the lock (held at its room check) when rollback starts: rollback waits, then finds the flag and refuses."""
        inside, release, result = threading.Event(), threading.Event(), {}

        def rooms_off(path):
            inside.set()
            release.wait(10)
            return []
        self.decls.rooms_off = rooms_off
        writer = threading.Thread(target=lambda: result.update(text=self.as_(OWNER, canon_decls.declare, arc="P_one", seat="cc", instance="cc1")))
        writer.start()
        self.assertTrue(inside.wait(10))

        def roll():
            try:
                decls_cutover.rollback(self.decls)
            except RegistryError as exc:
                result["rollback"] = str(exc)
        roller = threading.Thread(target=roll)
        roller.start()
        time.sleep(0.3)
        self.assertTrue(roller.is_alive() and self.decls.marker.exists())             # rollback is waiting on the lock
        release.set()
        writer.join(10)
        roller.join(10)
        self.assertIn("DECLARED", result["text"])
        self.assertIn("rollback refused", result["rollback"])
        self.assertTrue(self.decls.marker.exists() and OWNER in self.store())

    def test_rollback_first_means_the_next_write_is_refused(self):
        decls_cutover.rollback(self.decls)
        with self.assertRaisesRegex(DeclError, "marker is absent"):
            self.as_(OWNER, canon_decls.declare, arc="P_one")
        self.assertFalse(self.decls.written.exists())

    @unittest.skipUnless(os.name == "nt", "the lock holder uses msvcrt")
    def test_another_process_holding_the_lock_blocks_a_write_by_name(self):
        holder = subprocess.Popen([sys.executable, "-c", (
            "import msvcrt,sys,time\n"
            f"h=open({str(self.decls.lockfile)!r},'a+b'); h.seek(0); msvcrt.locking(h.fileno(), msvcrt.LK_NBLCK, 1)\n"
            "print('held', flush=True); time.sleep(20)")], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (holder.kill(), holder.wait(10), holder.stdout.close()))      # the lock file must be free before the tmp dir goes
        self.assertEqual(holder.stdout.readline().strip(), "held")
        with mock.patch.object(canon_decls, "LOCK_WAIT_S", 0.3), self.assertRaisesRegex(DeclError, "held by another process"):
            self.as_(OWNER, canon_decls.declare, arc="P_one")
        self.assertFalse(self.decls.path.exists())


class Declare(Base):
    def test_it_writes_the_callers_own_record_with_the_old_schema_and_the_room_parser_reads_it(self):
        text = self.as_(OWNER, canon_decls.declare, session="S1", arc="P_one", what_for="  build   the thing ", seat="cc",
                        instance="CC1", harness_id=" h1 ")
        rec = self.store()[OWNER]
        self.assertEqual(rec["decl"], {"session": "S1", "arc": "P_one", "what_for": "build the thing", "what_for_utc": "2026-10-19T15:00:00Z",
                                       "seat": "CC", "instance": "cc1", "harness_id": "h1", "declared_utc": "2026-10-19T15:00:00Z"})
        self.assertEqual((rec["instance"], rec["last_tool"], rec["heartbeat"]), ("codex", "declare", False))
        self.assertTrue(text.startswith(f"===== DECLARED · {OWNER} =====\nDECLARED S1 · arc P_one · seat CC/cc1"))
        self.assertTrue(self.decls.written.exists())
        row = roster.load_declarations(self.decls.path)["h1"]
        self.assertEqual((row["seat"], row["instance"], row["arc"], row["sid"]), ("CC", "cc1", "P_one", OWNER))

    def test_only_the_fields_passed_change_and_an_empty_sid_means_the_caller(self):
        self.as_(OWNER, canon_decls.declare, arc="P_one", seat="cc", instance="cc1", what_for="one")
        self.as_(OWNER, canon_decls.declare, sid=OWNER, what_for="two")
        decl = self.store()[OWNER]["decl"]
        self.assertEqual((decl["arc"], decl["seat"], decl["what_for"]), ("P_one", "CC", "two"))

    def test_it_refuses_another_sid_no_fields_and_an_unverified_caller_without_writing(self):
        self.assertIn("sid names another session", self.as_(OWNER, canon_decls.declare, sid=OTHER, arc="P_one"))
        self.assertIn("needs at least one of", self.as_(OWNER, canon_decls.declare))
        self.assertIn("needs a verified session", canon_decls.declare(arc="P_one"))
        self.assertFalse(self.decls.path.exists())

    def test_an_imported_sid_has_no_owner_and_cannot_be_declared_onto(self):
        before = {IMPORTED: {"decl": {"arc": "P_one", "seat": "CC", "instance": "cc1", "harness_id": "h1", "declared_utc": "2026-10-01T00:00:00Z"}}}
        self.seed(before)
        self.assertIn("sid names another session", self.as_(OWNER, canon_decls.declare, sid=IMPORTED, what_for="mine now"))
        self.assertEqual(self.store(), before)
        self.as_(OWNER, canon_decls.declare, arc="P_one", seat="cc", instance="cc1", harness_id="h1")         # recovery: a new owned session
        self.assertEqual(roster.load_declarations(self.decls.path)["h1"]["sid"], OWNER)

    def test_a_new_seat_seeds_the_arcs_broadcasts_as_read_and_a_redeclare_seeds_none(self):
        inbox = self.relay / "P_one" / "inbox"
        inbox.mkdir(parents=True)
        for name in ("from_oc_to_all_1.md", "from_cc2_to_all_2.md", "from_oc_to_cc1_3.md", "from_cc1_to_all_4.md", "notes.txt"):
            (inbox / name).write_text("x")
        first = self.as_(OWNER, canon_decls.declare, arc="P_one", seat="cc", instance="cc1")
        self.assertIn("seeded 2 existing broadcast(s) as already-read for 'cc1'", first)
        self.assertEqual(sorted(p.name for p in inbox.glob("*.read")), ["from_cc2_to_all_2.md.cc1.read", "from_oc_to_all_1.md.cc1.read"])
        (inbox / "from_oc_to_all_5.md").write_text("x")
        again = self.as_(OWNER, canon_decls.declare, what_for="after compaction", arc="P_one", instance="cc1")
        self.assertNotIn("seeded", again)
        self.assertFalse((inbox / "from_oc_to_all_5.md.cc1.read").exists())                 # unread mail stays unread

    def test_an_arc_or_instance_that_is_not_a_relay_name_is_refused_by_name_and_touches_nothing(self):
        inbox = self.relay / "P_one" / "inbox"
        inbox.mkdir(parents=True)
        (inbox / "from_oc_to_all_1.md").write_text("x")
        for fields in (dict(arc="..\\..\\x"), dict(arc="P_one/../x"), dict(arc="C:\\x"), dict(arc="a b"), dict(arc="-lead"),
                       dict(arc="P_one", instance="../x"), dict(arc="P_one", instance="a\\b"), dict(arc="P_one", instance="cc.1")):
            with self.subTest(fields=fields):
                with self.assertRaisesRegex(DeclError, r"(arc|instance) .* is not a relay name"):
                    self.as_(OWNER, canon_decls.declare, seat="cc", **fields)
        self.assertFalse(self.decls.path.exists() or self.decls.written.exists())
        self.assertEqual([p.name for p in inbox.iterdir()], ["from_oc_to_all_1.md"])
        self.as_(OWNER, canon_decls.declare, arc="\\HARNESS_tsar/", instance=" Engi-5 ")                       # edge slashes and case still normalise
        self.assertEqual(self.store()[OWNER]["decl"]["arc"], "HARNESS_tsar")
        self.assertEqual(self.store()[OWNER]["decl"]["instance"], "engi-5")

    def test_the_arc_warnings_never_refuse(self):
        text = self.as_(OWNER, canon_decls.declare, arc="Nowhere_arc", what_for="w " * 21)
        self.assertIn("⚠ ARC NOT ON DISK", text)
        self.assertIn("⚠ what_for is 21 words", text)
        self.assertEqual(self.store()[OWNER]["decl"]["arc"], "Nowhere_arc")


class Undeclare(Base):
    def seeded(self):
        self.seed({IMPORTED: {"instance": "x", "decl": {"arc": "P_one", "seat": "CC", "instance": "cc1", "harness_id": "h1",
                                                         "declared_utc": "2026-10-01T00:00:00Z"}}})

    def test_any_declared_sid_can_be_retired_by_a_verified_caller_who_is_recorded(self):
        self.seeded()
        text = self.as_(OTHER, canon_decls.undeclare, IMPORTED)
        self.assertEqual(text, f"===== UNDECLARED · {IMPORTED} =====\nRemoved from arc P_one (was seat CC/cc1, harness_id h1). Record kept.")
        decl = self.store()[IMPORTED]["decl"]
        self.assertEqual((decl.get("arc"), decl["undeclared_from_arc"], decl["undeclared_by"], decl["undeclared_utc"]),
                         (None, "P_one", OTHER, "2026-10-19T15:00:00Z"))
        self.assertEqual((decl["seat"], decl["instance"], decl["harness_id"]), ("CC", "cc1", "h1"))
        self.assertIsNone(roster.load_declarations(self.decls.path)["h1"]["arc"])
        again = self.as_(OTHER, canon_decls.undeclare, IMPORTED)
        self.assertEqual(again, f"===== NOT ON AN ARC · {IMPORTED} =====\nNothing changed. It was taken off P_one at 2026-10-19T15:00:00Z.")

    def test_it_refuses_an_unverified_caller_an_empty_sid_and_an_unknown_sid_and_changes_nothing(self):
        self.seeded()
        before = self.store()
        self.assertIn("needs a verified session", canon_decls.undeclare(IMPORTED))
        self.assertIn("requires sid=", self.as_(OTHER, canon_decls.undeclare, ""))
        self.assertIn("no session record for sid 'nope'", self.as_(OTHER, canon_decls.undeclare, "nope"))
        self.assertEqual(self.store(), before)
        self.assertFalse(self.decls.written.exists())

    def test_an_owner_can_retire_itself_and_come_back_with_the_stamps_cleared(self):
        self.as_(OWNER, canon_decls.declare, arc="P_one", seat="cc", instance="cc1")
        self.as_(OWNER, canon_decls.undeclare, OWNER)
        self.as_(OWNER, canon_decls.declare, arc="P_one")
        decl = self.store()[OWNER]["decl"]
        self.assertEqual(decl["arc"], "P_one")
        self.assertFalse({"undeclared_from_arc", "undeclared_utc", "undeclared_by"} & set(decl))


class Moving(FixedClock):
    """The pinned clock, movable: a test sets `Moving.at`."""
    at = NOW

    @classmethod
    def now(cls, tz=None):
        return cls.at if tz else cls.at.replace(tzinfo=None)


class Stamp(Base):
    """S5b liveness: a declared, verified session's calls stamp its record; the board reads them at once."""

    def setUp(self):
        super().setUp()
        Moving.at, self.tick = NOW, [1000.0]
        self.decls.clock = lambda: self.tick[0]
        patch = mock.patch.object(canon_decls, "datetime", Moving)
        patch.start()
        self.addCleanup(patch.stop)
        self.as_(OWNER, canon_decls.declare, arc="P_one", seat="cc", instance="cc1")

    def later(self, seconds, mono=0.0):
        Moving.at = NOW + timedelta(seconds=seconds)
        self.tick[0] += mono

    def seen(self):
        rec = self.decls.overlay(self.decls.read())[OWNER]
        return rec["last_call_utc"], rec["last_tool"], rec["heartbeat"]

    def test_a_declared_sessions_call_is_seen_at_once_and_anchor_and_now_are_heartbeats(self):
        self.later(3 * 3600)
        self.decls.stamp(OWNER, "fetch")
        self.assertEqual(self.seen(), ("2026-10-19T18:00:00Z", "fetch", False))
        self.decls.stamp(OWNER, "anchor")
        self.assertEqual(self.seen()[1:], ("anchor", True))
        self.decls.stamp(OWNER, "now")
        self.assertEqual(self.seen()[1:], ("now", True))

    def test_disk_is_written_the_first_time_then_at_most_every_sixty_seconds_with_the_flag_first(self):
        self.later(60)
        self.decls.stamp(OWNER, "fetch")
        self.assertEqual(self.store()[OWNER]["last_tool"], "fetch")                         # the first stamp persists
        self.later(90, mono=30)
        self.decls.stamp(OWNER, "tree")
        self.assertEqual(self.store()[OWNER]["last_tool"], "fetch")                         # 30 s later: memory only
        self.assertEqual(self.seen()[1], "tree")
        self.later(150, mono=40)
        self.decls.stamp(OWNER, "canon")
        self.assertEqual(self.store()[OWNER]["last_tool"], "canon")                         # 70 s since the last save
        self.assertTrue(self.decls.written.exists())

    def test_a_session_that_never_declared_and_a_call_with_no_verified_session_stamp_nothing(self):
        before = self.decls.path.read_bytes()
        self.decls.stamp(OTHER, "fetch")
        canon_decls.stamp("fetch")                                                          # no CURRENT
        self.assertEqual((self.decls.stamps, self.decls.path.read_bytes()), ({}, before))
        self.as_(OTHER, canon_decls.stamp, "fetch")
        self.assertEqual(self.decls.stamps, {})
        self.as_(OWNER, canon_decls.stamp, "fetch")
        self.assertEqual(list(self.decls.stamps), [OWNER])

    def test_no_marker_means_nothing_reaches_disk_but_the_board_still_sees_it(self):
        self.decls.marker.unlink()
        before = self.decls.path.read_bytes()
        self.later(120)
        self.decls.stamp(OWNER, "fetch")
        self.assertEqual(self.decls.path.read_bytes(), before)
        self.assertEqual(self.seen()[1], "fetch")

    def test_a_failed_save_fails_the_stamp_by_name_and_the_value_is_kept(self):
        self.later(120)
        with mock.patch.object(canon_decls, "_write", side_effect=OSError("disk full")), self.assertRaises(StoreError):
            self.decls.stamp(OWNER, "fetch")
        self.assertEqual(self.seen()[1], "fetch")

    def test_the_board_read_survives_other_threads_stamping_new_sessions(self):
        """Stress pin: overlay used to iterate the live stamps dict, so a first stamp from another request thread raised RuntimeError."""
        self.decls.stamps.update({f"s{i}": {"last_call_utc": "x", "last_tool": "t", "heartbeat": False} for i in range(2000)})
        stop, errors = threading.Event(), []

        def stamper():
            n = 0
            while not stop.is_set():
                self.decls.stamps[f"new{n}"] = {"last_call_utc": "x", "last_tool": "t", "heartbeat": False}
                self.decls.stamps.pop(f"new{n - 50}", None)                                  # bounded: the size still changes, the dict stays small
                n += 1
        thread = threading.Thread(target=stamper)
        thread.start()
        try:
            for _ in range(200):
                try:
                    self.decls.overlay({OWNER: {}})
                except RuntimeError as exc:
                    errors.append(str(exc))
                    break
        finally:
            stop.set()
            thread.join(10)
        self.assertEqual(errors, [])

    def test_a_flush_never_overwrites_an_undeclare_or_revives_the_arc_or_makes_a_record(self):
        self.later(60)
        self.decls.stamp(OWNER, "fetch")
        self.as_(OTHER, canon_decls.undeclare, OWNER)
        self.later(180, mono=100)
        self.decls.stamp(OWNER, "tree")
        decl = self.store()[OWNER]["decl"]
        self.assertNotIn("arc", decl)
        self.assertEqual(decl["undeclared_by"], OTHER)
        self.assertEqual(self.store()[OWNER]["last_tool"], "tree")
        gone = self.store()
        del gone[OWNER]
        self.seed(gone)
        self.later(400, mono=100)
        self.decls.stamp(OWNER, "canon")                                                    # the cache still knows the sid
        self.assertNotIn(OWNER, self.store())


class BootDeclaration(Base):
    UNDECLARED = ["⚠ UNDECLARED — declare(sid, session=, arc=, what_for=, seat=, instance=) before your first turn ends."]

    def test_it_records_session_arc_and_what_for_on_the_attached_session_and_prints_the_block(self):
        lines = canon_decls.boot_declaration(OWNER, "S1", "P_one", "  build   it ")
        self.assertEqual(lines[0], "DECLARED S1 · arc P_one · seat (no seat)/(no token) · \"build it\" · desktop codex")
        rec = self.store()[OWNER]
        self.assertEqual((rec["instance"], rec["decl"]["session"], rec["decl"]["what_for"]), ("codex", "S1", "build it"))
        self.assertNotIn("seat", rec["decl"])

    def test_with_no_arguments_it_shows_an_existing_declaration_and_writes_nothing(self):
        self.as_(OWNER, canon_decls.declare, arc="P_one", seat="cc", instance="cc1")
        before = self.decls.path.read_bytes()
        lines = canon_decls.boot_declaration(OWNER, "", "", "")
        self.assertTrue(lines[0].startswith("DECLARED (no session) · arc P_one · seat CC/cc1"))
        self.assertEqual(self.decls.path.read_bytes(), before)
        self.assertEqual(canon_decls.boot_declaration(OTHER, "", "", ""), self.UNDECLARED)

    def test_a_refused_write_is_a_warning_line_and_never_an_exception(self):
        self.decls.marker.unlink()
        lines = canon_decls.boot_declaration(OWNER, "S1", "P_one", "")
        self.assertEqual(lines[:1], self.UNDECLARED)
        self.assertTrue(lines[1].startswith("⚠ DECLARATION NOT RECORDED — ") and "marker is absent" in lines[1])
        self.moved()
        self.off = ["fde"]
        self.assertIn("['fde']", canon_decls.boot_declaration(OWNER, "S1", "", "")[1])
        self.assertFalse(self.decls.path.exists())

    def test_an_unreadable_registry_or_a_bad_arc_is_a_named_warning_line_and_never_an_exception(self):
        self.decls.rooms_off = canon_decls.rooms_off_new_path
        with mock.patch.object(canon_decls.registry, "load", side_effect=RegistryError("rooms.json is missing")):
            lines = canon_decls.boot_declaration(OWNER, "S1", "P_one", "")
        self.assertEqual(lines[:1], self.UNDECLARED)
        self.assertTrue(lines[1].startswith("⚠ DECLARATION NOT RECORDED — ") and "room registry is unreadable: rooms.json is missing" in lines[1])
        self.decls.rooms_off = lambda path: []
        lines = canon_decls.boot_declaration(OWNER, "S1", "..\\x", "")
        self.assertTrue(lines[1].startswith("⚠ DECLARATION NOT RECORDED — ") and "is not a relay name" in lines[1])
        self.assertFalse(self.decls.path.exists())

    def test_an_unreadable_store_is_a_warning_too_with_or_without_arguments(self):
        self.decls.path.write_text("{bad", encoding="utf-8")
        self.assertIn("⚠ DECLARATIONS UNREADABLE — ", canon_decls.boot_declaration(OWNER, "", "", "")[1])
        self.assertIn("⚠ DECLARATION NOT RECORDED — ", canon_decls.boot_declaration(OWNER, "S1", "", "")[1])
        self.assertEqual(self.decls.path.read_text(encoding="utf-8"), "{bad")


@unittest.skipUnless(ORACLE.is_file(), "the legacy librarian's canon_librarian.py is not on this machine")
class Parity(Base):
    """The pure halves against the legacy librarian's own source on the same inputs, the clock pinned."""

    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp_dir.cleanup)
        base = Path(cls.tmp_dir.name)
        cls.old = load_oracle(base / "canon_sources.json", base / "old.log", base / "hb.json")

    def test_decl_apply_and_decl_lines_match_for_a_sequence_of_declarations(self):
        old_rec, new_rec = {}, {}
        for name, value in (("_relay_root", lambda: self.relay), ("_expected_session", lambda project: (None, None))):
            patch = mock.patch.object(self.old, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        for args in (dict(session="S1", arc="P_one\\", what_for="  a   b ", seat="cc", instance=" CC1 ", harness_id=" h "),
                     dict(what_for="a b"), dict(what_for="changed"), dict(seat="oc"), dict(arc="/P_two/")):
            self.old._decl_apply(old_rec, **args)
            canon_decls.decl_apply(new_rec, **args)
            self.assertEqual(new_rec, old_rec)
        old_rec["instance"] = new_rec["instance"] = "codex"
        self.assertEqual(canon_decls.decl_lines(new_rec), self.old._decl_lines(old_rec, ""))
        for rec in ({}, {"decl": {"what_for": " ".join("w" * 30)}}):
            self.assertEqual(canon_decls.decl_lines(rec), self.old._decl_lines(rec, ""))

    def test_seeding_matches(self):
        for module_inbox in ("old", "new"):
            inbox = self.relay / module_inbox / "inbox"
            inbox.mkdir(parents=True)
            for name in ("from_oc_to_all_1.md", "from_cc2_to_all_2.md", "from_oc_to_cc1_3.md", "from_cc1_to_all_4.md", "junk.md"):
                (inbox / name).write_text("x")
        with mock.patch.object(self.old, "_relay_root", lambda: self.relay / "old"):
            old = self.old._seed_broadcast_markers("", "CC1")
        new = canon_decls.seed_broadcast_markers("new", "CC1")
        self.assertEqual(old, new)
        self.assertEqual(sorted(p.name for p in (self.relay / "old" / "inbox").glob("*.read")),
                         sorted(p.name for p in (self.relay / "new" / "inbox").glob("*.read")))

    def test_undeclare_text_matches_wallaby_but_for_its_reverse_hint(self):
        sessions = self.base / "anchor_sessions.json"
        record = {"instance": "x", "decl": {"arc": "P_one", "seat": "CC", "instance": "cc1", "harness_id": "h1"}}
        sessions.write_text(json.dumps({IMPORTED: record}), encoding="utf-8")
        self.seed({IMPORTED: record})
        with mock.patch.object(self.old, "ANCHOR_SESSIONS", sessions), mock.patch.object(self.old, "_session_persist", lambda sid: None):
            old = self.old.undeclare(IMPORTED)
        new = self.as_(OTHER, canon_decls.undeclare, IMPORTED)
        self.assertEqual(old, new + f" Reverse with declare(sid='{IMPORTED}', arc='P_one').")


if __name__ == "__main__":
    unittest.main()
