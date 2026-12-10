"""Retired panes (oc g59 room:41001, on the owner's words room:40324/40501/40522): the adapter's retire and its refusals, and
occupancy's retire-or-stop at a lease close, the one kept pane per chair, the RAM floor and the orphan sweep.

The adapter and the room are real; the pane is a fake that records what it was asked, so nothing here starts a process.
The shim's own retire, on real processes, is pinned in test_shim (Generations, Answer).

    python -m unittest room.tests.test_retire
"""
import json
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import config, db, mcp, roles, roomconfig, shim
from room.adapter import AdapterError, ClaudeAdapter, Unsupported
from room.occupancy import HOLD_S, ORPHAN_GRACE_S, Flight, Occupancy, OccupantRef
from room.seating import Seating
from room.store import Store

ARC = "T_arc"


def runtime(chair, g, pid=1000, created=1):
    return {"key": f"{chair}.g{g}", "generation": g, "dir": f"x\\{chair}\\g{g}",
            "shim": {"pid": pid + g, "created": created}, "child": {"pid": pid + 100 + g, "created": created}}


class AdapterRetire(unittest.TestCase):
    def adapter(self, retire, rc=False):
        return ClaudeAdapter("c1", retire=retire, remote_control_of=lambda chair: rc)

    def test_a_clean_retire_returns_the_shims_echo(self):
        rt = runtime("c1", 2)
        echo = {"retired": "c1.g2", "killed": [[9, "bash.exe"]], "left": [rt["child"]["pid"]]}
        self.assertEqual(self.adapter(lambda h: echo).retire(rt), echo)

    def test_remote_control_refuses_so_the_room_stops_it(self):
        """cxc2 room:40972: phone input reaches the process around the shim, so an RC chair is never read-only."""
        asked = []
        with self.assertRaises(Unsupported) as c:
            self.adapter(lambda h: asked.append(h), rc=True).retire(runtime("c1", 2))
        self.assertIn("Remote Control", c.exception.detail)
        self.assertEqual(asked, [], "an RC chair's pane was asked to retire")

    def test_an_old_shim_that_does_not_know_the_verb_is_an_error(self):
        """Today's shim answers {"retire": true} as text, `text must be a non-empty string`, typing nothing (the RED
        control: read as success, the pane would be kept with its children running)."""
        def old(handle):
            raise shim.ShimError("chair 'c1.g2' refused the injection: text must be a non-empty string")
        with self.assertRaises(AdapterError) as c:
            self.adapter(old).retire(runtime("c1", 2))
        self.assertIn("text must be", c.exception.detail)

    def test_anything_left_in_the_job_but_the_vendor_is_an_error(self):
        rt = runtime("c1", 2)
        with self.assertRaises(AdapterError) as c:
            self.adapter(lambda h: {"killed": [], "left": [rt["child"]["pid"], 777]}).retire(rt)
        self.assertIn("777", c.exception.detail)

    def test_a_pane_from_before_generations_is_refused(self):
        with self.assertRaises(Unsupported):
            self.adapter(lambda h: {}).retire(dict(runtime("c1", 2), generation=None))


class FakePane:
    """The adapter surface occupancy uses for a pane: retire, stop, and where its chairs live."""
    host = "pane"

    def __init__(self, root, refuse=None):
        self.root, self.refuse = root, refuse
        self.retired, self.stopped = [], []

    def retire(self, handle):
        if self.refuse:
            raise AdapterError(self.refuse)
        self.retired.append(handle["key"])
        return {"retired": handle["key"], "killed": [[9, "bash.exe"]], "left": [handle["child"]["pid"]]}

    def stop(self, handle, others=()):
        self.stopped.append(handle["key"])
        return {"stopped": handle["key"]}

    def handle_of(self, row):
        return row.get("runtime")


class Fixture(unittest.TestCase):
    """The room, one fake pane per chair, a settable clock and free RAM, and the helpers both classes below read."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("c1", "c2"), arc=ARC)
        self.panes = {c: FakePane(self.dir / "chairs") for c in ("c1", "c2")}
        self.now, self.free = 10_000.0, 16 * 2**30
        self.occ = Occupancy(self.seating, self.panes, self.chairs, self.room, clock=lambda: self.now,
                             stopper=lambda fn: fn(), free_ram=lambda: self.free)

    def events(self, name):
        with self.store.lock:
            evs = sorted(self.store.events.values(), key=lambda e: e["seq"])
        return [e["meta"] for e in evs if (e.get("meta") or {}).get("event") == name]

    def close(self, chair, g, why="wrap"):
        """A lease on generation g, closed: the successor g+1 is current."""
        self.occ._set(chair, "current", OccupantRef(chair, g + 1, "s", runtime(chair, g + 1), {}))
        self.occ._set(chair, "prev", OccupantRef(chair, g, "s", runtime(chair, g), {}, role="prev"))
        return self.occ.close_lease(chair, why)

    def kept(self, chair):
        return ((self.seating.last(chair) or {}).get("retired") or {}).get("generation")

    def report(self, chair, g, alive=True, age=ORPHAN_GRACE_S + 1, exited=False, pipe=None):
        """A g<N>\\shim.json. `alive` names THIS test process (its real pid and creation time, which shim.alive
        confirms), so the sweep's own liveness check runs for real; the fake pane's stop kills nothing."""
        d = self.dir / "chairs" / chair / f"g{g}"
        d.mkdir(parents=True, exist_ok=True)
        me = os.getpid(), shim.created_at(shim.current_process())
        r = {"shim_pid": me[0], "shim_created": me[1] if alive else 1, "child_pid": 5, "child_created": 6,
             "started_at": self.now - age, "exit_code": 0 if exited else None, **({"pipe": pipe} if pipe else {})}
        (d / "shim.json").write_text(json.dumps(r), encoding="utf-8")


class Room(Fixture):
    def test_a_closed_lease_is_retired_and_kept_not_stopped(self):
        self.assertEqual(self.close("c1", 2), {"closed": 2, "why": "wrap"})
        self.assertEqual((self.panes["c1"].retired, self.panes["c1"].stopped), (["c1.g2"], []))
        self.assertEqual(self.kept("c1"), 2)
        ev = self.events("occupant_retired")[-1]
        self.assertEqual((ev["generation"], ev["why"], ev["retire"]["retired"]), (2, "wrap", 2))
        self.assertEqual(self.events("occupant_stopped"), [])

    def test_a_refused_retire_is_stopped_and_says_why(self):
        self.panes["c1"].refuse = "c1: Remote Control reaches the pane around the shim"
        self.close("c1", 2)
        self.assertEqual((self.panes["c1"].retired, self.panes["c1"].stopped), ([], ["c1.g2"]))
        self.assertIsNone(self.kept("c1"))
        stop = self.events("occupant_stopped")[-1]["stop"]
        self.assertIn("Remote Control", stop["retire_refused"])

    def test_each_chair_keeps_one_retiring_n_stops_n_minus_1(self):
        self.close("c1", 2)
        self.close("c1", 3, why="handoff done")
        self.assertEqual((self.panes["c1"].retired, self.panes["c1"].stopped), (["c1.g2", "c1.g3"], ["c1.g2"]))
        self.assertEqual(self.kept("c1"), 3)
        self.assertEqual(self.events("occupant_stopped")[-1]["why"], "retention")
        self.close("c2", 5)                                         # another chair's pane is its own
        self.assertEqual((self.kept("c1"), self.kept("c2")), (3, 5))

    def test_the_kept_pane_survives_a_restart_in_the_seating_record(self):
        self.close("c1", 2)
        again = Seating(self.dir / "seating.json", chairs=("c1", "c2"), arc=ARC)
        self.assertEqual(again.last("c1")["retired"]["runtime"]["key"], "c1.g2")

    def test_a_kept_panes_pipe_survives_the_seating_reload(self):
        pipe = shim.pipe_name("c1.g3", "t_arc")
        self.occ._set("c1", "current", OccupantRef("c1", 4, "s", runtime("c1", 4), {}))
        self.occ._set("c1", "prev", OccupantRef("c1", 3, "s", dict(runtime("c1", 3), pipe=pipe), {}, role="prev"))
        self.occ.close_lease("c1", "wrap")
        again = Seating(self.dir / "seating.json", chairs=("c1", "c2"), arc=ARC)
        self.assertEqual(again.last("c1")["retired"]["runtime"]["pipe"], pipe)

    def test_the_next_pass_stops_every_kept_pane_and_clears_its_slot_with_ram_free(self):
        """Owner room:906655: only an OC predecessor stays open (held); every other retired pane closes at once."""
        self.close("c1", 2)
        self.close("c2", 4)
        self.occ.reap()
        self.assertEqual((self.panes["c1"].stopped, self.panes["c2"].stopped), (["c1.g2"], ["c2.g4"]))
        self.assertEqual((self.kept("c1"), self.kept("c2")), (None, None))
        evs = self.events("occupant_stopped")
        self.assertEqual(sorted((e["generation"], e["why"]) for e in evs), [(2, "retired closed"), (4, "retired closed")])
        self.occ.reap()                                             # the slots are gone: no second stop
        self.assertEqual(len(self.events("occupant_stopped")), 2)

    def test_a_pass_while_a_kept_pane_is_still_stopping_does_not_stop_it_again_as_an_orphan(self):
        pending = []
        self.close("c1", 2)
        self.occ.stopper = pending.append                           # the stop is queued, not yet run
        self.report("c1", 2)                                       # its live pane, past the orphan grace
        self.occ.reap()
        self.occ.reap()                                             # a later pass, the stop still in flight
        self.assertEqual((len(pending), self.panes["c1"].stopped), (1, []))
        pending.pop()()
        self.assertEqual(self.panes["c1"].stopped, ["c1.g2"])
        self.assertEqual(self.occ._reaping, set())

    def test_the_ram_floor_finds_nothing_kept_to_stop(self):
        self.close("c1", 2)
        self.free = config.RAM_FLOOR_BYTES - 1
        self.occ.reap()
        self.assertEqual([e["why"] for e in self.events("occupant_stopped")], ["retired closed"])

    # ---- orphans: a live pane's own report under the chairs root (Fixture.report) ----
    def test_the_sweep_stops_a_live_pane_that_is_no_generation_the_room_holds(self):
        self.close("c1", 6)                                         # current g7, kept g6
        for g in (5, 6, 7):
            self.report("c1", g)
        self.occ.reap()
        self.assertEqual(self.panes["c1"].stopped, ["c1.g6", "c1.g5"])      # the kept g6 closes, then the orphan g5
        ev = self.events("occupant_stopped")[-1]
        self.assertEqual((ev["generation"], ev["why"]), (5, "orphan"))

    def test_an_orphans_stop_handle_carries_the_pipe_its_shim_bound_and_none_for_a_legacy_report(self):
        """Without it the stop would dial the legacy name, where a room-qualified shim is not listening."""
        self.occ._set("c1", "current", OccupantRef("c1", 7, "s", runtime("c1", 7), {}))
        pipe = shim.pipe_name("c1.g5", "t_arc")
        self.report("c1", 5, pipe=pipe)
        pane, real, seen = self.panes["c1"], self.panes["c1"].stop, []
        pane.stop = lambda handle, others=(): seen.append(handle) or real(handle, others)
        self.occ.reap()
        self.assertEqual([h["pipe"] for h in seen], [pipe])
        seen.clear()
        self.report("c1", 5)                                        # a shim older than room-qualified names reports none
        self.occ._reaping.clear()
        self.occ.reap()
        self.assertEqual(len(seen), 1)
        self.assertNotIn("pipe", seen[0])

    def test_the_sweep_leaves_young_dead_exited_and_candidate_panes_alone(self):
        self.occ._set("c1", "current", OccupantRef("c1", 9, "s", runtime("c1", 9), {}))
        self.occ._set("c1", "candidate", OccupantRef("c1", 10, None, None, {}, role="candidate"))
        self.report("c1", 3, age=5)                                 # a launch still in flight
        self.report("c1", 4, alive=False)                           # a pid that is no longer that process
        self.report("c1", 2, exited=True)                           # a pane that already ended
        self.report("c1", 10)                                       # the candidate's
        self.occ.reap()
        self.assertEqual(self.panes["c1"].stopped, [])

    def test_the_sweep_leaves_a_pane_whose_spawn_is_in_flight_alone(self):
        """oc#104: the start runs outside the chair's lock now, so the lock no longer hides it from the sweep."""
        self.occ._flights["c1"] = Flight(4, "resume", self.now)     # a resume keeps its number: no ref names g4 yet
        self.report("c1", 4)
        self.occ.reap()
        self.assertEqual(self.panes["c1"].stopped, [])

    def test_a_sweep_during_a_retire_does_not_take_the_pane_being_retired(self):
        """occ room:41591: mid-retire, the generation's ref is already cleared and it is not kept yet. A pass then must
        not stop it as an orphan (live, the retire runs on its own thread for 3+ s while the poller runs)."""
        self.report("c1", 2)
        pane, real = self.panes["c1"], self.panes["c1"].retire

        def retire_with_a_pass_inside(handle):
            self.occ.reap()
            return real(handle)
        pane.retire = retire_with_a_pass_inside
        self.close("c1", 2)
        self.assertEqual((pane.retired, pane.stopped, self.kept("c1")), (["c1.g2"], [], 2))

    def test_a_sweep_during_a_failed_candidates_stop_does_not_take_it(self):
        """occ room:45634: a failed candidate's ref is cleared before _stop_failed runs, and it is past ORPHAN_GRACE_S
        (NOT_GOING_S is the same 300 s). A pass then must not stop it a second time and label it an orphan."""
        self.occ._set("c1", "current", OccupantRef("c1", 2, "s", runtime("c1", 2), {}))
        self.report("c1", 3)
        pane, real = self.panes["c1"], self.panes["c1"].stop

        def stop_with_a_pass_inside(handle, others=()):
            self.occ.reap()
            return real(handle, others)
        pane.stop = stop_with_a_pass_inside
        self.occ._stop_failed("c1", pane, OccupantRef("c1", 3, None, runtime("c1", 3), {}, role="candidate"))
        self.assertEqual(pane.stopped, ["c1.g3"])
        self.assertEqual([e["why"] for e in self.events("occupant_stopped")], ["candidate failed"])

    def test_the_sweep_waits_for_a_chair_in_transition(self):
        self.report("c1", 5)
        with self.occ._chair("c1"):
            import threading
            t = threading.Thread(target=self.occ.reap)
            t.start()
            t.join(5)
        self.assertEqual(self.panes["c1"].stopped, [], "the sweep acted under a transition's lock")
        self.occ.reap()
        self.assertEqual(self.panes["c1"].stopped, ["c1.g5"])

    def test_a_new_seating_record_keeps_the_kept_pane(self):
        """A handoff's activation, a spawn and a resume each write a new seating record; the kept pane survives it."""
        self.close("c1", 2)
        self.seating.record({"chair": "c1", "session_id": "s4", "generation": 4})
        self.assertEqual(self.kept("c1"), 2)


class Held(Fixture):
    """An OC predecessor is held in Away/Dormant, stopped in Live; c1 holds OC, c2 does not."""

    def setUp(self):
        super().setUp()
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "c1": roomconfig.Chair("claude", roles=("OC",)), "c2": roomconfig.Chair("claude", roles=("ENG",))})))
        self.panes["c1"].refuse = "c1: Remote Control reaches the pane around the shim"
        self.mode = "away"
        self.occ.mode = lambda: self.mode

    def held(self, chair):
        return [(e["generation"], e["expires_at"]) for e in (self.seating.last(chair) or {}).get("hold") or []]

    def move_hold_flag(self):
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "held_when_away"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["REV"]["behaviors"] += ("held_when_away",)
        patch = mock.patch.object(roles, "ROLE_TABLE", table)
        patch.start()
        self.addCleanup(patch.stop)
        roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "c1": roomconfig.Chair("claude", roles=("ENG", "REV")),
            "c2": roomconfig.Chair("claude", roles=("OC",))}))

    def test_moved_hold_flag_preserves_mode_lease_and_credential_effects(self):
        self.move_hold_flag()
        for generation, mode in ((62, "away"), (63, "dormant"), (64, "live")):
            with self.subTest(mode=mode):
                self.mode = mode
                self.seating.update("c1", prev={"generation": generation, "lease_open": True, "at": self.now})
                self.occ._set("c1", "current", OccupantRef("c1", generation + 1, "s", runtime("c1", generation + 1), {}))
                self.occ._set("c1", "prev", OccupantRef("c1", generation, "s", runtime("c1", generation), {}, role="prev"))
                credential = self.chairs.mint("c1", generation)
                if mode != "live":
                    self.assertIsNone(self.occ.close_lease("c1", "ack", on_ack=True))
                    self.assertIsNotNone(self.occ.ref("c1", "prev"))
                    self.assertTrue(self.seating.last("c1")["prev"]["lease_open"])
                    self.assertEqual(self.chairs.verify("c1", credential), generation)
                self.assertEqual(self.occ.close_lease("c1", "wrap"), {"closed": generation, "why": "wrap"})
                self.assertIsNone(self.occ.ref("c1", "prev"))
                self.assertFalse(self.seating.last("c1")["prev"]["lease_open"])
                self.assertIsNone(self.chairs.verify("c1", credential))
                self.assertEqual(self.chairs.revoked("c1", credential), generation)
                self.assertEqual(generation in [g for g, _ in self.held("c1")], mode != "live")
                self.assertEqual(f"c1.g{generation}" in self.panes["c1"].stopped, mode == "live")
        self.assertEqual([e["generation"] for e in self.events("occupant_held")], [62, 63])
        self.assertEqual([e["generation"] for e in self.events("occupant_stopped")], [64])
        self.assertEqual(self.panes["c1"].retired, [])
        self.close("c2", 5)
        self.assertEqual((self.panes["c2"].retired, self.held("c2")), (["c2.g5"], []))

    def test_moved_hold_flag_never_holds_a_predecessor_on_an_old_adapter(self):
        self.move_hold_flag()
        old = FakePane(self.dir / "chairs")
        for generation, mode in ((62, "away"), (63, "dormant")):
            with self.subTest(mode=mode):
                ref = OccupantRef("c1", generation, "s", runtime("c1", generation), {}, role="prev")
                out = self.occ._retire_or_stop("c1", old, ref, "wrap", mode)
                self.assertTrue(out["proven"])
        self.assertEqual((old.stopped, old.retired, self.held("c1")), (["c1.g62", "c1.g63"], [], []))
        self.assertEqual(self.panes["c1"].stopped, [])
        self.assertEqual([e["generation"] for e in self.events("occupant_stopped")], [62, 63])

    def test_moved_hold_flag_cannot_hold_a_codex_handle_without_shim_identity(self):
        self.move_hold_flag()
        handle = types.SimpleNamespace(thread_id="fixture-thread")
        codex = types.SimpleNamespace(vendor="codex", host="app-server", stop=mock.Mock(return_value={"stopped": 62}))
        self.occ.adapters["c1"] = codex
        ref = OccupantRef("c1", 62, "fixture-thread", handle, {}, role="prev")
        out = self.occ._retire_or_stop("c1", codex, ref, "wrap", "away")
        self.assertTrue(out["proven"])
        self.assertIn("identity", out["not_held"])
        codex.stop.assert_called_once_with(handle, [])
        self.assertEqual((self.held("c1"), self.events("occupant_held"), self.events("occupant_retired")), ([], [], []))
        self.assertEqual(self.events("occupant_stopped")[-1]["stop"], out)

    def handoff(self, chair, g):
        """g+1 activates now (occupancy._activate_locked writes the lease record's `at`), then g's lease closes."""
        self.seating.update(chair, prev={"generation": g, "lease_open": True, "at": self.now})
        return self.close(chair, g)

    def test_an_oc_predecessor_is_held_live_never_retired_or_stopped(self):
        t0 = self.now
        self.handoff("c1", 62)
        self.assertEqual((self.panes["c1"].retired, self.panes["c1"].stopped), ([], []))
        self.assertEqual(self.held("c1"), [(62, t0 + HOLD_S)])
        ev = self.events("occupant_held")[-1]
        self.assertEqual((ev["generation"], ev["hold"]["expires_at"]), (62, t0 + HOLD_S))
        self.assertIsNone(self.kept("c1"))

    def test_live_stops_the_predecessor_without_retiring_or_holding_it(self):
        self.mode = "live"
        self.handoff("c1", 62)
        self.assertEqual((self.panes["c1"].stopped, self.panes["c1"].retired, self.held("c1")),
                         (["c1.g62"], [], []))
        self.assertTrue(self.events("occupant_stopped")[-1]["stop"]["proven"])

    def test_dormant_holds_the_predecessor(self):
        self.mode = "dormant"
        self.handoff("c1", 62)
        self.assertEqual((self.held("c1")[0][0], self.panes["c1"].stopped), (62, []))

    def test_close_snapshots_mode_before_the_async_stop(self):
        pending = []
        self.occ.stopper = pending.append
        self.mode = "away"
        self.handoff("c1", 62)
        self.mode = "live"
        pending.pop()()
        self.assertEqual((self.held("c1")[0][0], self.panes["c1"].stopped), (62, []))

    def test_restore_uses_the_mode_at_lease_close(self):
        for mode in ("live", "away"):
            with self.subTest(mode=mode):
                self.mode = mode
                g = 62 if mode == "live" else 64
                self.seating.record({"chair": "c1", "generation": g + 1, "session_id": "current",
                                     "runtime": runtime("c1", g + 1),
                                     "prev": {"generation": g, "session_id": "prior", "lease_open": True,
                                              "at": self.now, "echo": {"runtime": runtime("c1", g)}}})
                again = Occupancy(self.seating, self.panes, self.chairs, self.room, clock=lambda: self.now,
                                  stopper=lambda fn: fn(), free_ram=lambda: self.free, mode=lambda: self.mode)
                again.restore()
                self.assertFalse(self.seating.last("c1")["prev"]["lease_open"])
                self.assertEqual(g in [e[0] for e in self.held("c1")], mode == "away")
                self.assertEqual(f"c1.g{g}" in self.panes["c1"].stopped, mode == "live")

    def test_the_clock_starts_at_the_handoff_and_a_replayed_close_keeps_one_entry(self):
        """A restart that replays the lease close (restore -> _close_recorded_lease) finds the entry and keeps its expiry,
        which counts from the handoff, not the close."""
        t0 = self.now
        self.seating.update("c1", prev={"generation": 62, "lease_open": True, "at": t0})
        self.now += 600                                                   # the lease closed ten minutes after the handoff
        self.close("c1", 62)
        self.now += 3600
        self.occ._retire_or_stop("c1", self.panes["c1"], OccupantRef("c1", 62, "s", runtime("c1", 62), {}, role="prev"),
                                 "daemon restart", "away")
        self.assertEqual(self.held("c1"), [(62, t0 + HOLD_S)])
        self.assertEqual(self.panes["c1"].stopped, [])

    def test_an_oc_pane_with_no_recorded_identity_is_stopped_not_held(self):
        """A hold is stopped later by identity, so none is recorded without one."""
        self.occ._set("c1", "current", OccupantRef("c1", 63, "s", runtime("c1", 63), {}))
        self.occ._set("c1", "prev", OccupantRef("c1", 62, "s", {"key": "c1.g62", "generation": 62, "dir": "x"}, {},
                                                role="prev"))
        self.occ.close_lease("c1", "wrap")
        self.assertEqual((self.panes["c1"].stopped, self.held("c1")), (["c1.g62"], []))
        self.assertIn("identity", self.events("occupant_stopped")[-1]["stop"]["not_held"])

    def test_a_chair_that_holds_no_oc_role_is_unchanged(self):
        self.close("c2", 4)
        self.assertEqual((self.panes["c2"].retired, self.held("c2"), self.kept("c2")), (["c2.g4"], [], 4))

    def test_two_handoffs_inside_4_h_hold_both_and_each_stops_at_its_own_expiry(self):
        t0 = self.now
        self.handoff("c1", 62)
        self.now += 3600
        self.handoff("c1", 63)
        self.assertEqual(self.held("c1"), [(62, t0 + HOLD_S), (63, t0 + 3600 + HOLD_S)])
        self.assertEqual(self.panes["c1"].stopped, [])
        self.now = t0 + HOLD_S
        self.occ.reap()
        self.assertEqual((self.panes["c1"].stopped, self.held("c1")), (["c1.g62"], [(63, t0 + 3600 + HOLD_S)]))
        ev = self.events("occupant_stopped")[-1]
        self.assertEqual((ev["generation"], ev["why"], ev["stop"]["proven"]), (62, "held expired", True))
        self.now += 3600
        self.occ.reap()
        self.assertEqual((self.panes["c1"].stopped, self.held("c1")), (["c1.g62", "c1.g63"], []))

    def test_an_unproven_expiry_stop_keeps_the_entry_retries_and_reports_once(self):
        self.handoff("c1", 62)
        pane, tries = self.panes["c1"], []

        def unproven(handle, others=()):
            tries.append(handle["key"])
            raise AdapterError("c1.g62 did not answer its stop")
        pane.stop = unproven
        self.now += HOLD_S
        self.occ.reap()
        self.occ.reap()
        self.assertEqual((tries, self.held("c1")[0][0]), (["c1.g62", "c1.g62"], 62))
        self.assertEqual([e["stop"]["proven"] for e in self.events("occupant_stopped")], [False])
        del pane.stop                                                     # the class's stop answers again
        self.occ.reap()
        self.assertEqual((pane.stopped, self.held("c1")), (["c1.g62"], []))

    def test_the_ram_floor_stops_a_held_oc_and_the_sweep_does_not_repeat_it(self):
        self.handoff("c1", 62)
        self.report("c1", 62)                                             # its live pane, past the orphan grace
        self.free = config.RAM_FLOOR_BYTES - 1
        self.occ.reap()
        self.assertEqual((self.panes["c1"].stopped, self.held("c1")), (["c1.g62"], []))
        ev = self.events("occupant_stopped")[-1]
        self.assertEqual((ev["why"], ev["free"]), ("ram floor", self.free))
        self.occ.reap()
        self.assertEqual(self.panes["c1"].stopped, ["c1.g62"])

    def test_the_retired_step_stops_a_kept_pane_and_leaves_a_held_oc_alone(self):
        self.handoff("c1", 62)
        self.close("c2", 4)
        self.occ.reap()
        self.assertEqual((self.panes["c2"].stopped, self.panes["c1"].stopped), (["c2.g4"], []))
        self.assertEqual([g for g, _ in self.held("c1")], [62])

    def test_floor_takes_the_oldest_hold_first(self):
        self.handoff("c1", 62)
        self.now += 60
        self.handoff("c1", 63)
        self.free = config.RAM_FLOOR_BYTES - 1
        self.occ.reap()
        self.assertEqual(self.panes["c1"].stopped, ["c1.g62"])
        self.occ.reap()
        self.assertEqual(self.panes["c1"].stopped, ["c1.g62", "c1.g63"])

    def test_failed_oldest_hold_does_not_starve_the_next_hold(self):
        self.handoff("c1", 62)
        self.now += 60
        self.handoff("c1", 63)
        pane, real = self.panes["c1"], self.panes["c1"].stop

        def fail_oldest(handle, others=()):
            if handle["key"] == "c1.g62":
                raise AdapterError("stop unproven")
            return real(handle, others)

        pane.stop = fail_oldest
        self.free = config.RAM_FLOOR_BYTES - 1
        self.occ.reap()
        self.assertEqual([e[0] for e in self.held("c1")], [62, 63])
        self.occ.reap()
        self.assertEqual((pane.stopped, [e[0] for e in self.held("c1")]), (["c1.g63"], [62]))
        del pane.stop
        self.occ.reap()
        self.assertEqual((pane.stopped, self.held("c1")), (["c1.g63", "c1.g62"], []))

    def test_the_hold_survives_a_new_record_and_a_restart(self):
        t0 = self.now
        self.handoff("c1", 62)
        self.seating.record({"chair": "c1", "session_id": "s64", "generation": 64})
        again = Seating(self.dir / "seating.json", chairs=("c1", "c2"), arc=ARC)
        self.assertEqual([(e["generation"], e["expires_at"]) for e in again.last("c1")["hold"]], [(62, t0 + HOLD_S)])


if __name__ == "__main__":
    unittest.main()
