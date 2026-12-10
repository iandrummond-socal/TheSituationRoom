"""room/roster.py: a failing `claude agents --json` serves the last good list, marked stale, for STALE_MAX_S (oc _546)."""
import json
import pathlib
import subprocess
import tempfile
import types
import unittest

from room import config, roster
from room.seating import Seating
from room.store import Store

AGENTS = [{"sessionId": "11111111-2222-3333-4444-555555555555", "name": "cc5", "pid": 42, "cwd": r"C:\nowhere",
           "kind": "interactive", "status": "idle", "startedAt": 1790000000000}]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def timeout():
    raise subprocess.TimeoutExpired(["claude", "agents", "--json"], roster.AGENTS_TIMEOUT_S)


class DeclarationsCache(unittest.TestCase):
    """oc room:18804 (cc5's profile, room:18767): load_declarations was re-parsed per chair per bridge pass, the daemon's
    #1 leaf. It now reads through jsonstore's one cached loader, strict: parsed once while the file is unchanged, parsed
    again after an atomic replace, and a missing, corrupt or non-dict file still RAISES, so migrate.declared still
    fails closed (None), exactly as before."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = pathlib.Path(self._tmp.name) / "anchor_sessions.json"

    def write(self, data):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        tmp.replace(self.path)                               # atomic, as the librarian writes it

    @staticmethod
    def decl(hid, instance, when):
        return {"decl": {"harness_id": hid, "instance": instance, "arc": "A", "seat": "s", "session": "S",
                         "declared_utc": when}}

    def test_parsed_once_while_unchanged_and_again_after_a_replace(self):
        from unittest import mock
        from room import jsonstore
        self.write({"sid1": self.decl("h1", "cc5", "2026-09-25T10:00:00Z")})
        real, calls = jsonstore.json.load, []
        with mock.patch.object(jsonstore.json, "load", lambda fh: calls.append(1) or real(fh)):
            for _ in range(5):
                self.assertEqual(roster.load_declarations(self.path)["h1"]["instance"], "cc5")
            self.assertEqual(len(calls), 1)
            self.write({"sid1": self.decl("h1", "cc5", "2026-09-25T10:00:00Z"),
                        "sid2": self.decl("h2", "oc", "2026-09-25T10:05:00Z")})
            self.assertEqual(sorted(roster.load_declarations(self.path)), ["h1", "h2"])
            self.assertEqual(len(calls), 2)

    def test_the_hot_read_copies_nothing_and_a_caller_cannot_reach_the_cache(self):
        """W1 A2 made every cache hit a deepcopy; on the 4.3 MB declarations file that pinned a core (desk_cc room:163376)."""
        from unittest import mock
        from room import jsonstore
        self.write({"sid1": self.decl("h1", "cc5", "2026-09-25T10:00:00Z")})
        roster.load_declarations(self.path)
        with mock.patch.object(jsonstore.copy, "deepcopy", side_effect=AssertionError("deepcopy on the hot read")):
            for _ in range(3):
                got = roster.load_declarations(self.path)
        got["h1"]["instance"] = "changed"
        self.assertEqual(roster.load_declarations(self.path)["h1"]["instance"], "cc5")

    def test_a_bad_file_still_fails_closed(self):
        from room import migrate
        self.write({"sid1": self.decl("h1", "cc5", "2026-09-25T10:00:00Z")})
        self.assertEqual(len(migrate.declared("cc5", "A", path=self.path)), 1)          # a good read is cached
        for bad, err in (("{not json", ValueError), ("[1, 2]", ValueError)):
            with self.subTest(bad=bad):
                self.write(bad)
                with self.assertRaises(err):
                    roster.load_declarations(self.path)
                self.assertIsNone(migrate.declared("cc5", "A", path=self.path))           # never the cached good one
        self.path.unlink()
        with self.assertRaises(OSError):
            roster.load_declarations(self.path)
        self.assertIsNone(migrate.declared("cc5", "A", path=self.path))

    def test_a_file_that_never_existed_means_no_relay(self):
        from room import migrate
        self.assertEqual(migrate.declared("cc5", "A", path=self.path.parent / "never-there.json"), [])


class StaleRoster(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        decls = pathlib.Path(self._tmp.name) / "anchor_sessions.json"
        decls.write_text(json.dumps({}), encoding="utf-8")
        self.saved = (config.DECLS_PATH, dict(roster._last))
        config.DECLS_PATH = decls
        roster._last.update(agents=None, at=None)
        self.store, self.clock = Store(), Clock()

    def tearDown(self):
        config.DECLS_PATH = self.saved[0]
        roster._last.clear()
        roster._last.update(self.saved[1])
        self._tmp.cleanup()

    def build(self, run):
        return roster.build_roster(self.store, run=run, clock=self.clock)

    def test_a_good_pass_is_current(self):
        rows = self.build(lambda: AGENTS)
        self.assertEqual([r["chair"] for r in rows], ["cc5"])
        self.assertIsNone(rows[0]["vendor_stale_s"])
        self.assertNotIn("roster_agents", self.store.errors)

    def test_a_failure_serves_the_last_list_marked_stale_and_says_so(self):
        self.build(lambda: AGENTS)
        self.clock.t += 40
        rows = self.build(timeout)
        self.assertEqual([r["session_id"] for r in rows], [AGENTS[0]["sessionId"]])
        self.assertEqual(rows[0]["vendor_stale_s"], 40)
        self.assertEqual(rows[0]["status"], "idle")               # the vendor's last word, as a frozen roster kept it
        self.assertIn("TimeoutExpired", self.store.errors["roster_agents"]["detail"])
        self.assertIn("40s ago", self.store.errors["roster_agents"]["detail"])

    def test_the_next_good_pass_clears_the_error_and_the_mark(self):
        self.build(lambda: AGENTS)
        self.clock.t += 10
        self.build(timeout)
        self.clock.t += 10
        rows = self.build(lambda: AGENTS)
        self.assertIsNone(rows[0]["vendor_stale_s"])
        self.assertNotIn("roster_agents", self.store.errors)

    def test_stale_age_counts_from_the_last_success_not_the_last_failure(self):
        self.build(lambda: AGENTS)
        for _ in range(3):
            self.clock.t += 60
            rows = self.build(timeout)
        self.assertEqual(rows[0]["vendor_stale_s"], 180)

    def test_past_the_bound_it_raises_as_it_always_did(self):
        self.build(lambda: AGENTS)
        self.clock.t += roster.STALE_MAX_S + 1
        with self.assertRaises(subprocess.TimeoutExpired):
            self.build(timeout)

    def test_a_failure_with_no_good_list_yet_raises(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.build(timeout)
        self.assertNotIn("roster_agents", self.store.errors)


class Occ:
    def __init__(self, sid):
        self.sid = sid

    def ref(self, chair, role="current"):
        return types.SimpleNamespace(session_id=self.sid) if role == "candidate" else None


class OwnRows(unittest.TestCase):
    """oc#257: a second room dropped a handoff candidate's row (in Occupancy, not yet Seating), so it read busy."""

    def seating(self, d, chairs):
        return Seating(pathlib.Path(d) / "seating.json", chairs=chairs)

    def test_the_candidate_is_kept_and_its_vendor_status_reaches_seating(self):
        with tempfile.TemporaryDirectory() as d:
            seating = self.seating(d, ("c1", "c2"))
            seating.record({"chair": "c1", "session_id": "pred"})
            agents = [{"session_id": s, "status": "idle"} for s in ("pred", "cand", "foreign")]
            kept = roster.own_rows(agents, seating, Occ("cand"))
            self.assertEqual([r["session_id"] for r in kept], ["pred", "cand"])
            seating.merge(kept)
            self.assertEqual(seating.vendor_status("cand"), "idle")
            self.assertIsNone(seating.vendor_status("foreign"))

    def test_no_occupancy_yet_and_empty_ids_own_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            seating = self.seating(d, ("c1",))
            agents = [{"session_id": s} for s in (None, "", "x")]
            self.assertEqual(roster.own_rows(agents, seating, None), [])
            self.assertEqual(roster.own_rows(agents, seating, Occ(None)), [])


class ClaudeNeeded(unittest.TestCase):
    """A Codex-only PC has no claude CLI: a room with no use for the list must not ask for it, or the pass raises before it publishes a row."""

    def occupancy(self, vendor):
        ref = types.SimpleNamespace(adapter=types.SimpleNamespace(vendor=vendor) if vendor else None)
        return types.SimpleNamespace(ref=lambda chair, role="current": ref if role == "candidate" else None)

    def test_only_a_claude_seat_or_a_booting_claude_successor_needs_the_list(self):
        codex = {"oc": types.SimpleNamespace(vendor="codex"), "desk": types.SimpleNamespace(vendor="codex")}
        for occupancy in (None, self.occupancy(None), self.occupancy("codex")):
            self.assertFalse(roster.claude_needed(codex, occupancy))
        self.assertTrue(roster.claude_needed(codex, self.occupancy("claude")))
        self.assertTrue(roster.claude_needed({**codex, "eng": types.SimpleNamespace(vendor="claude")}, None))

    def test_the_roster_pass_asks_for_the_list_only_then_or_in_the_dev_room(self):
        source = pathlib.Path(roster.__file__).with_name("runtime.py").read_text(encoding="utf-8")
        self.assertIn('agents = build_roster(store) if config.dev_room() or claude_needed(roomconfig.current().chairs, occ.get("o")) else []', source)


if __name__ == "__main__":
    unittest.main()
