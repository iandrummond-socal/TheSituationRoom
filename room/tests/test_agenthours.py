"""Agent Hours: terminal events, boot replay, and room-arc identity persistence."""
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from room import agenthours, arcid, db, roomconfig


class _Store:
    def upsert_event(self, event):
        pass


class AgentHours(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.log = db.Log(root / "room.db")
        self.addCleanup(self.log.close)
        self.path = root / "arc_identity.json"
        self.store = _Store()
        times = iter(f"2026-01-01T{hour:02d}:00:00Z" for hour in range(12))
        clock = patch.object(db, "utc_now", side_effect=lambda: next(times))
        clock.start()
        self.addCleanup(clock.stop)
        cfg = roomconfig.RoomConfig(chairs={"cc1": roomconfig.Chair(vendor="claude"),
                                          "cx1": roomconfig.Chair(vendor="codex")})
        current = roomconfig.current
        roomconfig.current = lambda: cfg
        self.addCleanup(setattr, roomconfig, "current", current)

    def event(self, chair, name, generation, **meta):
        return db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc="HARNESS_tsar",
                         body=name, meta={"chair": chair, "event": name, "generation": generation, **meta})

    def test_seed_replay_and_future_end_credit_once(self):
        self.event("cc1", "spawn", 1, action="spawn")
        self.event("cc1", "occupant_vacated", 1)
        self.event("cx1", "spawn", 1, action="spawn")
        agenthours.Tracker(self.log, self.path)
        totals = arcid.load(self.path)["HARNESS_tsar"]["agent_hours"]
        self.assertEqual(totals["claude"], 1)
        self.assertEqual(totals["codex"], 0)
        cursor = arcid.load(self.path)["HARNESS_tsar"]["agent_hours_cursor"]
        second = agenthours.Tracker(self.log, self.path)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"], totals)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours_cursor"], cursor)
        second.record(self.store, chair="cx1", event="occupant_vacated", body="ended",
                      arc="HARNESS_tsar", generation=1)
        ended = arcid.load(self.path)["HARNESS_tsar"]
        self.assertEqual(ended["agent_hours"]["codex"], 1)
        self.assertGreater(ended["agent_hours_cursor"], cursor)
        third = agenthours.Tracker(self.log, self.path)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"], ended["agent_hours"])
        self.assertEqual(third.totals["HARNESS_tsar"], ended["agent_hours"])

    def test_fresh_spawn_closes_predecessor_resume_does_not(self):
        tracker = agenthours.Tracker(self.log, self.path)
        tracker.record(self.store, chair="cc1", event="spawn", body="up", arc="HARNESS_tsar",
                       generation=1, action="spawn")
        tracker.record(self.store, chair="cc1", event="spawn", body="resume", arc="HARNESS_tsar",
                       generation=1, action="resume")
        self.assertEqual(tracker.totals.get("HARNESS_tsar", {})["claude"], 0)
        tracker.record(self.store, chair="cc1", event="spawn", body="replacement", arc="HARNESS_tsar",
                       generation=2, action="spawn", predecessor=1)
        hours = arcid.load(self.path)["HARNESS_tsar"]["agent_hours"]["claude"]
        self.assertEqual(hours, 2, "resume keeps the generation's original start")
        tracker.record(self.store, chair="cc1", event="occupant_vacated", body="late", arc="HARNESS_tsar",
                       generation=1)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"]["claude"], hours)

    def test_cross_vendor_swap_bills_the_predecessor_to_its_own_vendor(self):
        """P37-7 R32: the registry already names the successor's vendor at a swap; the spawn row's stamp bills each generation."""
        for chair, stamp in (("cc1", "claude"), ("cc1", "codex")):     # the registry (cc1 = claude) is wrong for the second
            self.event(chair, "spawn", 1 if stamp == "claude" else 2, action="spawn", vendor=stamp,
                       **({"predecessor": 1} if stamp == "codex" else {}))
        self.event("cc1", "occupant_vacated", 2)
        # hour 0 spawn g1 (claude), hour 1 spawn g2 (codex) ends g1: 1h claude; hour 2 g2 vacated: 1h codex
        live = agenthours.Tracker(self.log, self.path)
        self.assertEqual((live.totals["HARNESS_tsar"]["claude"], live.totals["HARNESS_tsar"]["codex"]), (1, 1))
        # the same history through the live path
        fresh = pathlib.Path(self.tmp.name) / "arc2.json"
        log2 = db.Log(pathlib.Path(self.tmp.name) / "room2.db")
        self.addCleanup(log2.close)
        tracker = agenthours.Tracker(log2, fresh)
        tracker.record(self.store, chair="cc1", event="spawn", body="up", arc="A", generation=1, action="spawn", vendor="claude")
        tracker.record(self.store, chair="cc1", event="spawn", body="swap", arc="A", generation=2, action="spawn",
                       vendor="codex", predecessor=1)
        tracker.record(self.store, chair="cc1", event="occupant_vacated", body="end", arc="A", generation=2)
        self.assertEqual((tracker.totals["A"]["claude"], tracker.totals["A"]["codex"]), (1, 1))

    def test_an_untagged_spawn_row_falls_back_to_the_current_vendor(self):
        self.event("cc1", "spawn", 1, action="spawn")
        self.event("cc1", "occupant_vacated", 1)
        self.assertEqual(agenthours.Tracker(self.log, self.path).totals["HARNESS_tsar"]["claude"], 1)

    def test_identity_edit_preserves_counters(self):
        agenthours.Tracker(self.log, self.path)
        with patch.object(arcid, "PATH", self.path):
            arcid.set_identity("HARNESS_tsar", project_name="The Rust Room")
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"],
                         {"claude": 0.0, "codex": 0.0})

    def test_restart_replays_end_appended_before_counter_write(self):
        self.event("cc1", "spawn", 1, action="spawn")
        agenthours.Tracker(self.log, self.path)
        self.event("cc1", "occupant_vacated", 1)
        agenthours.Tracker(self.log, self.path)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"]["claude"], 1)
        agenthours.Tracker(self.log, self.path)
        self.assertEqual(arcid.load(self.path)["HARNESS_tsar"]["agent_hours"]["claude"], 1)

    def test_handoff_activation_ends_predecessor_and_candidate_failure_ends_candidate(self):
        tracker = agenthours.Tracker(self.log, self.path)
        tracker.record(self.store, chair="cc1", event="spawn", body="up", arc="HARNESS_tsar",
                       generation=1, action="spawn")
        tracker.record(self.store, chair="cc1", event="occupant_candidate", body="candidate", arc="HARNESS_tsar",
                       generation=2, predecessor=1)
        tracker.record(self.store, chair="cc1", event="occupant_candidate_failed", body="failed",
                       arc="HARNESS_tsar", generation=2)
        self.assertEqual(tracker.totals["HARNESS_tsar"]["claude"], 1)
        tracker.record(self.store, chair="cc1", event="occupant_candidate", body="successor", arc="HARNESS_tsar",
                       generation=3, predecessor=1)
        tracker.record(self.store, chair="cc1", event="occupant_activated", body="active", arc="HARNESS_tsar",
                       generation=3, predecessor=1)
        self.assertEqual(tracker.totals["HARNESS_tsar"]["claude"], 5)


if __name__ == "__main__":
    unittest.main()
