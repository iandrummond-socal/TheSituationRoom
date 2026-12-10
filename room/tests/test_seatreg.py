"""oc#50, dynamic seats (oc g21 room:13144, 13169, 13205; cxc2 room:13210, 22987, 23546; oc g37 room:23557): the seat
registry in room state, behind roomconfig.current(). A temp registry, chairs root and log; no live state is touched.

    python -m unittest room.tests.test_seatreg
"""
import dataclasses
import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import __main__ as daemon
from room import arcid, chrome_sweep, codex, config, db, hidden_arcs, hidden_seats, jsonstore, mcp, resolve, roles, roomconfig, seatreg, silence, steward
from room.occupancy import Occupancy, OccupantRef, Principal, Refused
from room.adapter import AdapterError
from room.rules import Rules
from room.seating import Seating
from room.server import make_server
from room.store import Store

_FULL = mock.patch.object(config, "CODEX_PIN", {"exe": "C:/codex/codex.exe"})      # full review mode (P49-8): a default Codex build is pinned


def setUpModule():
    _FULL.start()


def tearDownModule():
    _FULL.stop()

TOML = '''
[chairs.oc]
vendor = "claude"
roles = ["OC"]
[chairs.cc1]
vendor = "claude"
roles = ["ENG", "DESK"]
[chairs.occ]
vendor = "claude"
roles = ["QC"]
[chairs.cxc2]
vendor = "codex"
roles = ["REV"]
'''
# One rule that tests a role, so a grant is seen by the rules' authorization with no restart.
# oc#267: no rule matching is an ALLOW, so the fixture asks for a Read by everyone who is not the Desk
DESK_READS = '[[rule]]\nclass = "desk"\ntool = ["Read"]\nlacks = "DESK"\ndisposition = "escalate"\nwhy = "only the desk reads"\n'


class Occ:
    """The occupancy's two faces the registry uses: the chair's lock, and why a chair is not vacant."""

    def __init__(self):
        self.busy = {}
        self.revoked, self.released, self.recovered = [], [], []
        self.kept, self.refuse_recover = None, None      # release's answer; why recover_dead refuses

    def chair_lock(self, name):
        return threading.RLock()

    def vacancy(self, name):
        return list(self.busy.get(name, []))

    def release(self, name):
        self.released.append(name)
        return self.kept

    def revoke_stale(self, name):
        self.revoked.append(name)
        return []

    def recover_dead(self, name, generation, resume=False):
        self.recovered.append((name, generation))
        if self.refuse_recover:
            raise Refused(self.refuse_recover)
        self.busy.pop(name, None)
        return {"recovered": generation}


class Base(unittest.TestCase):
    TOML = TOML

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))       # /var is a link on macOS
        self.path = self.tmp / "state" / "seats.json"
        saved_identity = arcid.PATH
        arcid.PATH = self.tmp / "arc_identity.json"
        self.addCleanup(setattr, arcid, "PATH", saved_identity)
        saved_hidden = hidden_arcs.PATH
        hidden_arcs.PATH = self.tmp / "hidden_arcs.json"
        self.addCleanup(setattr, hidden_arcs, "PATH", saved_hidden)
        saved_seats = hidden_seats.PATH
        hidden_seats.PATH = self.tmp / "hidden_seats.json"
        self.addCleanup(setattr, hidden_seats, "PATH", saved_seats)
        for name, value in (("CHAIRS_ROOT", self.tmp / "chairs"),):
            self.addCleanup(setattr, config, name, getattr(config, name))
            setattr(config, name, value)
        self.addCleanup(setattr, chrome_sweep, "roots_of", chrome_sweep.roots_of)    # oc#279: a remove reads no live bindings
        chrome_sweep.roots_of = lambda chair: []
        self.toml = roomconfig.parse(self.TOML)
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        cfg, self.note = seatreg.boot(self.toml, self.path)
        roomconfig.freeze(cfg)
        self.occ, self.adapters, self.dropped, self.rows, self.errs = Occ(), {}, [], [], {}
        self.seats = self.make()

    def make(self, make_adapter=None, record=None, path=None):
        return seatreg.Seats(self.occ, self.adapters, make_adapter or (lambda name, chair: ("adapter", name)),
                             lambda name, chair: self.dropped.append(name), record or self.record,
                             errors=self.errs.__setitem__, path=path or self.path)

    def record(self, to, body, meta):
        self.rows.append((to, body, meta))
        return {"id": f"room:{len(self.rows)}"}

    def on_disk(self):
        return set(json.loads(self.path.read_text(encoding="utf-8"))["chairs"])

    def refused(self, by, op, req, status, word):
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.apply(by, op, req)
        self.assertEqual(cm.exception.status, status, cm.exception.detail)
        self.assertIn(word, cm.exception.detail)


class Boot(Base):
    def test_room_toml_seeds_an_absent_registry_once_and_later_drift_is_named_and_ignored(self):
        self.assertIn("seeded from room.toml", self.note)
        self.assertEqual(self.on_disk(), {"oc", "cc1", "occ", "cxc2"})
        grown = roomconfig.parse(TOML + '[chairs.eng_cc9]\nvendor = "claude"\n')
        cfg, note = seatreg.boot(grown, self.path)
        self.assertNotIn("eng_cc9", cfg.chairs, "room.toml seeds once; it is not authority on a later boot")
        self.assertIn("differs on cc1, eng_cc9, oc", note)
        self.assertEqual(cfg.registry, str(self.path))

    def test_an_empty_registry_is_seeded(self):
        self.path.write_text('{"chairs": {}}', encoding="utf-8")
        cfg, note = seatreg.boot(self.toml, self.path)
        self.assertIn("seeded", note)
        self.assertEqual(set(cfg.chairs), {"oc", "cc1", "occ", "cxc2"})

    def test_a_registry_that_will_not_read_stops_the_boot_and_is_never_reseeded(self):
        for text, word in (("{not json", "will not read"), ('{"chairs": {"cc1": {"vendor": "gpt"}}}', "vendor"),
                           ('{"rows": {}}', "no chairs table")):
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8")
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    seatreg.boot(self.toml, self.path)
                self.assertIn(word, str(cm.exception))
                self.assertEqual(self.path.read_text(encoding="utf-8"), text, "never reseeded over")
                with self.assertRaises(SystemExit) as cm:
                    daemon.load_seats(self.toml, self.path)
                self.assertIn("not booting", str(cm.exception))

    def test_an_added_seat_survives_a_restart_and_room_toml_does_not_revert_it(self):
        self.seats.apply("jake", "add", {"name": "engi8", "vendor": "claude", "roles": ["ENG"]})
        cfg, _ = daemon.load_seats(self.toml, self.path)          # the next boot, on the same room.toml
        self.assertIs(roomconfig.current(), cfg)
        self.assertEqual(cfg.roles_of("engi8"), ("ENG",))

    def reviewer_on(self, model):
        """room.toml with the REV seat on Claude and `model`; the OC runs the vendor fallback, opus-5-5[1m]."""
        return roomconfig.parse(TOML.replace('[chairs.cxc2]\nvendor = "codex"', '[chairs.cxc2]\nvendor = "claude"')
                                + f'[chairs.cxc2.models]\nclaude = "{model}"\n')

    def test_limited_review_stops_the_boot_on_a_same_base_pair_for_a_fresh_seed_and_a_read_registry(self):
        """P49-8: no seat change made the pair, so _decorrelated never saw it. Both routes refuse it by name, spelling aside."""
        for model in ("claude-opus-5-5", "claude-opus-5-5[1m]"):
            fresh, held = self.tmp / "fresh.json", self.tmp / "held.json"
            for path in (fresh, held):
                path.unlink(missing_ok=True)
            toml = self.reviewer_on(model)
            seatreg.boot(toml, held)                                    # full review: the registry holds the pair
            before = held.read_text(encoding="utf-8")
            with self.subTest(model=model), mock.patch.object(config, "CODEX_PIN", {}):
                for path, route in ((fresh, r"^cxc2"), (held, r"^the seat registry .*: cxc2")):
                    with self.assertRaisesRegex(roomconfig.RoomConfigError, route + r" \(REV\) and oc \(OC\) both run on claude-opus-5-5: "
                                                r"LIMITED review.*different underlying model.*room\.toml.*seat registry row.*"
                                                r"\(a chair's own model outranks its role's; cxc2 set one\)$"):
                        seatreg.boot(toml, path)
                self.assertFalse(fresh.exists(), "a refused seed is never saved")
                self.assertEqual(held.read_text(encoding="utf-8"), before)

    def test_limited_review_boots_a_different_base_pair_and_full_review_boots_the_same_base_pair(self):
        sonnet, same = self.reviewer_on("claude-sonnet-5-5"), self.reviewer_on("claude-opus-5-5")
        for toml, mode in ((sonnet, {}), (same, {"exe": "C:/codex/codex.exe"})):
            with self.subTest(base=toml.model_of("cxc2")), mock.patch.object(config, "CODEX_PIN", mode):
                path = self.tmp / "ok.json"
                path.unlink(missing_ok=True)
                seeded, read = seatreg.boot(toml, path), seatreg.boot(toml, path)       # the fresh seed, then the registry it wrote
                self.assertEqual(("seeded" in seeded[1], "seeded" in read[1]), (True, False))
                self.assertEqual((seeded[0].chairs["cxc2"].vendor, read[0].chairs["cxc2"].vendor), ("claude", "claude"))
        with mock.patch.object(config, "CODEX_PIN", {}):
            self.path.write_text('{"chairs": {}}', encoding="utf-8")
            self.assertIn("seeded", seatreg.boot(self.toml, self.path)[1])         # a Codex REV is no same-vendor pair


class BehaviorAuthority(Base):
    def test_moved_manager_authorizes_but_preserves_self_and_last_manager_guards(self):
        cfg = roomconfig.current()
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "manages_seats"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["REV"]["behaviors"] += ("manages_seats",)
        with mock.patch.object(roles, "ROLE_TABLE", table):
            seatreg._authorize("cxc2", "engi8", ("engi",), cfg, target_arc=config.ROOM_ARC)
            with self.assertRaises(seatreg.SeatError):
                seatreg._authorize("oc", "engi8", ("ENG",), cfg, target_arc=config.ROOM_ARC)
            with self.assertRaises(seatreg.SeatError):
                seatreg._authorize("cxc2", "cxc2", ("REV",), cfg, target_arc=config.ROOM_ARC)
            with self.assertRaisesRegex(seatreg.SeatError, "last OC stays"):
                seatreg._check(cfg, {n: c for n, c in cfg.chairs.items() if n != "cxc2"})

    def test_moved_commits_requires_the_source_projects_tree(self):
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "commits"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["REV"]["behaviors"] += ("commits",)
        with mock.patch.object(roles, "ROLE_TABLE", table):
            for i, arc in enumerate(("PROJECT_A", "PROJECT_B")):
                repo = self.tmp / arc
                repo.mkdir()
                arcid.create(arc, arc, repo_root=str(repo))
                name = "rev_cc" + str(i + 2)
                req = {"name": name, "vendor": "claude", "roles": ["Reviewer"], "arc": arc}
                self.seats.apply("jake", "add", req)
                self.assertEqual(roomconfig.current().chairs[name].workspace, str(repo))
            self.refused("jake", "add", {"name": "rev_cc4", "vendor": "claude", "roles": ["REV"],
                         "arc": "PROJECT_A", "tree": "own"}, 400, "tree=project")

    def test_exact_oc_id_and_single_manager_role_remain_target_requirements(self):
        cfg = roomconfig.current()
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "manages_seats"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["REV"]["behaviors"] += ("manages_seats",)
        with mock.patch.object(roles, "ROLE_TABLE", table):
            chairs = dict(cfg.chairs, oc=dataclasses.replace(cfg.chairs["oc"], roles=("REV",)))
            roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))
            self.assertEqual(self.seats.target_chair("oc", {"vendor": "codex"}).roles, ("REV",))
            with self.assertRaises(seatreg.SeatError):
                self.seats.target_chair("cxc2", {"vendor": "claude"})
            chairs["oc"] = dataclasses.replace(chairs["oc"], roles=("REV", "ENG"))
            roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))
            with self.assertRaises(seatreg.SeatError):
                self.seats.target_chair("oc", {"vendor": "codex"})


class RelayRemove(Base):
    """oc#222: `remove` of a declared relay participant hides it (hidden_seats); `restore` lifts it; nothing else does."""

    def setUp(self):
        super().setUp()
        self.decls = self.tmp / "decls.json"
        rows = {"s1": ("probe_cx", config.ROOM_ARC), "s2": ("cxother", "OTHER_ARC"), "s3": ("noarc", None)}
        self.decls.write_text(json.dumps({sid: {"decl": {"harness_id": sid, "instance": inst, "arc": arc, "seat": "CX",
                                                          "declared_utc": "2026-10-04T00:00:00Z"}}
                                          for sid, (inst, arc) in rows.items()}), encoding="utf-8")
        self.seats.decls_path = self.decls

    def test_oc_removes_a_declared_relay_participant_naming_its_arc_and_instance(self):
        before = self.path.read_text(encoding="utf-8")
        out = self.seats.apply("oc", "remove", {"name": "probe_cx"})
        self.assertEqual((out["kind"], out["hidden"], out["arc"], out["instance"], out["event"]),
                         ("relay", True, config.ROOM_ARC, "probe_cx", "room:1"))
        self.assertIn("removed from room roster; relay declaration/history remain", out["note"])
        self.assertEqual(hidden_seats.load(), {"probe_cx"})
        self.assertEqual(self.path.read_text(encoding="utf-8"), before, "the seat registry is untouched")
        meta = self.rows[0][2]
        self.assertEqual((meta["event"], meta["kind"], meta["arc"], meta["instance"]),
                         ("seat_removed", "relay", config.ROOM_ARC, "probe_cx"))
        self.assertEqual(self.occ.revoked, [], "no occupancy path for a relay name")
        self.refused("oc", "remove", {"name": "probe_cx"}, 409, "already removed")

    def test_authority_unknown_other_arc_and_a_managed_name(self):
        self.refused("cc1", "remove", {"name": "probe_cx"}, 403, "holds no OC")
        self.refused("oc", "remove", {"name": "oc"}, 403, "own seat")
        self.refused("oc", "remove", {"name": "nobody_cx"}, 404, "not a seat or a declared relay participant")
        self.refused("oc", "remove", {"name": "cxother"}, 404, "not a seat")        # declared on another arc only
        self.assertEqual(hidden_seats.load(), set())
        # a managed name takes today's path: a busy seat is refused for being busy, never tombstoned
        self.occ.busy["cxc2"] = ["it holds a pane"]
        self.refused("oc", "remove", {"name": "cxc2"}, 409, "not vacant")
        self.assertEqual(hidden_seats.load(), set())

    def test_a_declaration_with_no_arc_counts_and_an_unreadable_declarations_file_fails_loud(self):
        self.assertTrue(self.seats.apply("oc", "remove", {"name": "noarc"})["hidden"])
        self.decls.write_text("{not json", encoding="utf-8")
        self.refused("oc", "remove", {"name": "probe_cx"}, 500, "will not read")
        self.decls.unlink()                      # no file at all: nobody is declared, the old 404 stands
        self.refused("oc", "remove", {"name": "probe_cx"}, 404, "not a seat or a declared relay participant")
        self.assertEqual(hidden_seats.load(), {"noarc"})

    def test_only_an_explicit_restore_lifts_it(self):
        self.seats.apply("oc", "remove", {"name": "probe_cx"})
        self.refused("oc", "add", {"name": "probe_cx", "vendor": "codex", "roles": ["ENG"]}, 409, "op=restore")
        self.refused("cc1", "restore", {"name": "probe_cx"}, 403, "holds no OC")
        self.refused("oc", "restore", {"name": "cxc2"}, 409, "managed seat")
        self.refused("oc", "restore", {"name": "nobody_cx"}, 404, "nothing to restore")
        self.assertEqual(hidden_seats.load(), {"probe_cx"})
        out = self.seats.apply("oc", "restore", {"name": "probe_cx"})
        self.assertEqual((out["kind"], out["hidden"], out["instance"]), ("relay", False, "probe_cx"))
        self.assertEqual(hidden_seats.load(), set())
        self.assertEqual(self.rows[-1][2]["event"], "seat_restored")


class CancelHandoff(Base):
    """orch#44: `seat cancel_handoff`, an OC's pre-activation escape. It runs under the chair's lock, and never closes a lease."""

    def setUp(self):
        super().setUp()
        outer = self
        self.lock, self.calls, self.candidate, self.cancelled = threading.RLock(), [], None, None

        class Occ2(Occ):
            def chair_lock(self, name):
                return outer.lock

            def ref(self, name, role="current"):
                outer.calls.append(("ref", name, role, outer.lock._is_owned()))
                return outer.candidate

            def cancel(self, name):
                outer.calls.append(("occ.cancel", name, outer.lock._is_owned()))
                return {"cancelled": outer.candidate.generation}

        class Reqs:
            def cancel(self, name, by="cockpit"):
                outer.calls.append(("req.cancel", name, by, outer.lock._is_owned()))
                return outer.cancelled

        self.seats.occupancy, self.seats.requests = Occ2(), Reqs()

    def test_a_request_is_withdrawn_under_the_lock_and_the_candidate_is_left_to_it(self):
        self.cancelled = {"cancelled_request": "r1"}
        out = self.seats.lifecycle("oc", "cancel_handoff", {"name": "cxc2"})
        self.assertEqual(out, {"op": "cancel_handoff", "seat": "cxc2", "by": "oc", "cancelled_request": "r1"})
        self.assertEqual(self.calls, [("req.cancel", "cxc2", "oc", True)])

    def test_a_bare_candidate_is_stopped_under_the_lock(self):
        self.candidate = mock.Mock(generation=10)
        out = self.seats.lifecycle("oc", "cancel_handoff", {"name": "cxc2"})
        self.assertEqual((out["cancelled_candidate"], out["cancelled"], out["by"]), (10, 10, "oc"))
        self.assertEqual(self.calls, [("req.cancel", "cxc2", "oc", True), ("ref", "cxc2", "candidate", True),
                                      ("occ.cancel", "cxc2", True)])

    def test_with_no_request_and_no_candidate_it_is_a_409_and_never_reaches_the_lease_close(self):
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.lifecycle("oc", "cancel_handoff", {"name": "cxc2"})
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("no handoff request or candidate", cm.exception.detail)
        self.assertNotIn("occ.cancel", [c[0] for c in self.calls])

    def test_authority_and_shape_are_refused_by_name_before_anything_is_touched(self):
        for by, req, status, word in (("cc1", {"name": "cxc2"}, 403, "holds no OC"), ("oc", {"name": "oc"}, 403, "own seat"),
                                      ("jake", {"name": "cxc2"}, 403, "require an OC"), ("oc", {"name": "missing"}, 404, "not a seat"),
                                      ("oc", {"name": "cxc2", "generation": 3}, 400, "takes ['name']")):
            with self.subTest(by=by, req=req):
                with self.assertRaises(seatreg.SeatError) as cm:
                    self.seats.lifecycle(by, "cancel_handoff", req)
                self.assertEqual(cm.exception.status, status, cm.exception.detail)
                self.assertIn(word, cm.exception.detail)
        self.assertEqual(self.calls, [])

    def test_an_oc_that_loses_its_role_before_the_transition_cancels_nothing(self):
        lock, cfg = self.lock, roomconfig.current()

        class Racing:
            """The first entry is the outer one, after the early guard: the OC loses its role just as the lock is taken."""
            def __enter__(self):
                lock.acquire()
                oc = cfg.chairs["oc"]
                roomconfig.freeze(dataclasses.replace(
                    cfg, chairs={**cfg.chairs, "oc": dataclasses.replace(oc, roles=type(oc.roles)(["ENG"]))}))

            def __exit__(self, *exc):
                lock.release()

        self.seats.occupancy.chair_lock = lambda name: Racing()
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.lifecycle("oc", "cancel_handoff", {"name": "cxc2"})
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(self.calls, [])


class Changes(Base):
    def test_add_assigns_next_free_name_and_preserves_explicit_names(self):
        req = {"vendor": "claude", "roles": ["ENG"], "tree": "own"}
        self.assertEqual(self.seats.apply("jake", "add", req)["seat"], "engi")
        self.assertEqual(self.seats.apply("jake", "add", req)["seat"], "engi2")
        self.assertEqual(self.seats.apply("jake", "add", {**req, "name": "engi8"})["seat"], "engi8")
        self.assertEqual(self.seats.apply("jake", "add", {"vendor": "codex", "roles": ["REV"]})["seat"], "revw")
        self.assertEqual(self.on_disk() - {"oc", "cc1", "occ", "cxc2"},
                         {"engi", "engi2", "engi8", "revw"})

    def test_generated_name_skips_removed_relay_names(self):
        hidden_seats.set_hidden("engi", True)
        out = self.seats.apply("jake", "add", {"vendor": "codex", "roles": ["ENG"]})
        self.assertEqual(out["seat"], "engi2")

    def test_oc_start_stop_authority_and_generation_are_checked_before_transition(self):
        calls = []
        class LifecycleOcc(Occ):
            def spawn(self, name, origin, **kw):
                kw["guard"]()
                calls.append(("start", name, origin, kw["vacant_only"], kw["by"]))
                return {"generation": 7}

            def stop(self, name, generation, **kw):
                kw["guard"]()
                calls.append(("stop", name, generation, kw["idle_only"], kw["protect_handoff"],
                              kw["exact_current"]))
                return {"stopping": generation}

        self.seats.occupancy = LifecycleOcc()
        self.seats.origin = "http://127.0.0.1:9876"
        self.assertEqual(self.seats.lifecycle("oc", "start", {"name": "cxc2"})["generation"], 7)
        self.assertEqual(self.seats.lifecycle("oc", "stop", {"name": "cxc2", "generation": 7})["stopping"], 7)
        self.assertEqual(calls, [("start", "cxc2", self.seats.origin, True, "oc"),
                                 ("stop", "cxc2", 7, True, True, True)])
        for by, name, word in (("cc1", "cxc2", "holds no OC"), ("oc", "oc", "own seat"),
                               ("oc", "missing", "not a seat")):
            with self.subTest(by=by, name=name):
                with self.assertRaises(seatreg.SeatError) as cm:
                    self.seats.lifecycle(by, "start", {"name": name})
                self.assertIn(word, cm.exception.detail)
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.lifecycle("oc", "stop", {"name": "cxc2", "generation": True})
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(seatreg.SeatError) as cm:                        # P37-1 #4: a seat stopping itself is refused
            self.seats.lifecycle("oc", "stop", {"name": "oc", "generation": 1})
        self.assertEqual(cm.exception.status, 403)
        self.assertIn("own seat", cm.exception.detail)
        self.assertEqual(len(calls), 2)

    def test_the_owner_adds_a_seat_live_persisted_and_logged(self):
        out = self.seats.apply("jake", "add", {"name": "engi8", "vendor": "claude", "roles": ["ENG"], "tree": "project"})
        self.assertEqual((out["seat"], out["event"]), ("engi8", "room:1"))
        self.assertEqual(roomconfig.current().chairs["engi8"].workspace, str(config.PROJECT_DIR))
        self.assertIn("engi8", self.on_disk())
        self.assertEqual(self.adapters["engi8"], ("adapter", "engi8"))
        self.assertEqual(self.rows[0][2]["event"], "seat_added")

    def test_project_arc_and_tree_resolution(self):
        repo = self.tmp / "project_repo"
        repo.mkdir()
        arcid.create("PROJECT_B", "Project B", repo_root=str(repo))
        self.seats.apply("jake", "add", {"name": "engi4", "vendor": "claude", "roles": ["ENG"],
                                           "arc": "PROJECT_B", "tree": "project"})
        cfg = roomconfig.current()
        self.assertEqual((cfg.arc_of("engi4"), cfg.chairs["engi4"].workspace), ("PROJECT_B", str(repo)))
        self.assertIsNone(cfg.arc_of("missing"))
        self.refused("jake", "add", {"name": "engi5", "vendor": "claude", "roles": ["ENG"],
                                  "arc": "NO_PROJECT"}, 400, "NO_PROJECT")
        arcid.create("PROJECT_C", "Project C")
        self.seats.apply("jake", "add", {"name": "engi6", "vendor": "claude", "roles": ["ENG"],
                                           "arc": "PROJECT_C", "tree": "project"})
        self.assertIsNone(roomconfig.current().chairs["engi6"].workspace)
        self.assertTrue((config.CHAIRS_ROOT / "engi6" / "work").is_dir())

    def test_seating_into_a_hidden_project_restores_it(self):
        arcid.create("PROJECT_B", "Project B")
        hidden_arcs.set_hidden("PROJECT_B", True)
        changed = []
        self.seats.arcs_changed = lambda: changed.append(1)
        out = self.seats.apply("jake", "add", {"name": "engi4", "vendor": "claude", "roles": ["ENG"],
                                                   "arc": "PROJECT_B"})
        self.assertEqual(out["chair"]["arc"], "PROJECT_B")
        self.assertNotIn("PROJECT_B", hidden_arcs.load())
        self.assertEqual(changed, [1])

    def test_the_no_restart_pin(self):
        """Add, then with NO restart: resolve.chair_work, rules authorization, silence classification, seating and
        spawn's `configured`, and the walk denominator all see the new seat (oc room:13205, cxc2 room:13210)."""
        rules_path = self.tmp / "rules.toml"
        rules_path.write_text(DESK_READS, encoding="utf-8")
        rules, ws = Rules(rules_path), self.tmp / "ws"
        ws.mkdir()
        (ws / "f.txt").write_text("x", encoding="utf-8")
        read = {"file_path": str(ws / "f.txt")}
        seating = Seating(self.tmp / "seating.json")
        before = roomconfig.current().walk()["denominator"]
        self.assertFalse(seating.configured("engi8"))
        self.assertEqual(rules.evaluate("Read", read, str(ws), str(ws), chair="engi8")["disposition"], "escalate")

        self.seats.apply("jake", "add", {"name": "engi8", "vendor": "claude", "roles": ["ENG"]})
        self.seats.apply("jake", "roles", {"name": "cc1", "roles": ["ENG"]})
        own = roomconfig.current().chairs["engi8"]
        saved = self.path.read_bytes()
        self.refused("oc", "roles", {"name": "engi8", "roles": ["ENG", "DESK"]},
                     400, "works in its own chair folder, where DESK cannot commit")
        unchanged = roomconfig.current().chairs["engi8"]
        self.assertEqual((unchanged.roles, unchanged.workspace), (own.roles, own.workspace))
        self.assertEqual(self.path.read_bytes(), saved)

        self.seats.apply("jake", "add", {"name": "engi9", "vendor": "claude", "roles": ["ENG"], "tree": "project"})
        self.assertEqual(rules.roles("engi9"), ("ENG",))
        self.assertEqual(rules.evaluate("Read", read, str(ws), str(ws), chair="engi9")["disposition"], "escalate")
        self.seats.apply("oc", "roles", {"name": "engi9", "roles": ["ENG", "DESK"]})

        work = config.CHAIRS_ROOT / "engi8" / "work"
        self.assertTrue(work.is_dir(), "its own tree is built before the seat is published")
        self.assertEqual(resolve.chair_work((work / "a.py").as_posix(), str(ws)), "engi8")    # a shell word: / not \
        self.assertEqual(rules.roles("engi9"), ("ENG", "DESK"))
        self.assertEqual(rules.evaluate("Read", read, str(ws), str(ws), chair="engi9")["disposition"], "allow")
        seen = set()
        silence.Silence(Store(), None, config.ROOM_ARC, turn_at=lambda chair: seen.add(chair))._episode([], time.time())
        self.assertIn("engi8", seen, "the silence alarm counts the new seat as a chair")
        self.assertTrue(seating.configured("engi8"))
        self.assertIn("engi8", [r["chair"] for r in seating.merge([])])
        self.assertEqual(seating.workspace("engi8"), str(work))
        self.assertEqual(roomconfig.current().walk()["denominator"], before + 2)

    def test_an_oc_chair_manages_eng_qc_rev_and_desk_never_oc_nor_itself(self):
        self.seats.apply("oc", "add", {"name": "engi8", "vendor": "claude", "roles": ["ENG"], "tree": "project"})
        self.refused("oc", "roles", {"name": "engi8", "roles": ["ENG", "DESK"]}, 409, "revoke it from its holder")
        self.seats.apply("oc", "roles", {"name": "cc1", "roles": ["ENG"]})
        self.seats.apply("oc", "roles", {"name": "engi8", "roles": ["ENG", "DESK"]})       # the pin: DESK from OC's tool
        self.assertEqual(roomconfig.current().holders("DESK"), ("engi8",))
        self.refused("oc", "roles", {"name": "engi8", "roles": ["ENG", "OC"]}, 403, "only from the cockpit")
        self.refused("oc", "add", {"name": "orch2", "vendor": "claude", "roles": ["OC"]}, 403, "only from the cockpit")
        self.refused("oc", "roles", {"name": "oc", "roles": ["OC", "ENG"]}, 403, "its own seat")
        self.refused("cc1", "add", {"name": "engi9", "vendor": "claude", "roles": ["ENG"]}, 403, "holds no OC")
        self.refused("engi8", "roles", {"name": "cc1", "roles": ["QC"]}, 403, "holds no OC")
        self.refused("jake", "roles", {"name": "engi8", "roles": ["ENG", "OC"]}, 409, "one OC per arc")
        arcid.create("PROJECT_B", "Project B")
        self.seats.apply("jake", "add", {"name": "orch2", "vendor": "claude", "roles": ["OC"], "arc": "PROJECT_B"})
        self.assertEqual(roomconfig.current().holders("OC"), ("oc",))
        self.assertEqual(roomconfig.current().holders("OC", "PROJECT_B"), ("orch2",))
        self.assertEqual(roomconfig.current().holders("OC", "*"), ("oc", "orch2"))

    def test_the_last_oc_is_never_removed_or_unroled(self):
        self.refused("jake", "remove", {"name": "oc"}, 409, "no OC")
        self.refused("jake", "roles", {"name": "oc", "roles": ["ENG"]}, 409, "no OC")
        self.assertEqual(roomconfig.current().holders("OC"), ("oc",))

    def test_only_a_vacant_seat_is_removed(self):
        self.seats.apply("jake", "add", {"name": "revw9", "vendor": "codex", "roles": ["REV"]})
        self.occ.seating = Seating(self.tmp / "seating.json", chairs=("revw9",))
        self.occ.seating.update("revw9", generation=1, session_id="retired-thread")
        archived = []
        self.occ.archive_terminal = lambda chair, tid, later=True: archived.append((chair, tid, later))
        self.occ.busy["revw9"] = ["it has a current occupant", "a credential of it is live"]
        self.refused("oc", "remove", {"name": "revw9"}, 409, "it has a current occupant; a credential of it is live")
        self.assertIn("revw9", roomconfig.current().chairs)
        self.occ.busy.clear()
        out = self.seats.apply("oc", "remove", {"name": "revw9"})
        self.assertIsNone(out["chair"])
        self.assertNotIn("revw9", roomconfig.current().chairs)
        self.assertNotIn("revw9", self.on_disk())
        self.assertNotIn("revw9", self.adapters)
        self.assertEqual(self.dropped, ["revw9"])
        self.assertEqual(archived, [("revw9", "retired-thread", False)])

    def test_a_remove_with_the_observed_generation_releases_a_proven_dead_occupant(self):
        self.seats.apply("jake", "add", {"name": "revw9", "vendor": "codex", "roles": ["REV"]})
        self.occ.busy["revw9"] = ["it has a current occupant", "a credential of it is live"]
        self.seats.apply("oc", "remove", {"name": "revw9", "generation": 3})
        self.assertEqual(self.occ.recovered, [("revw9", 3)])
        self.assertNotIn("revw9", roomconfig.current().chairs)
        self.assertNotIn("revw9", self.on_disk())

    def test_a_failed_release_never_removes_the_seat(self):
        """No proof, a live or stale occupant: the registry keeps the seat. (Partial cleanup after a proven release is unchanged.)"""
        self.seats.apply("jake", "add", {"name": "revw9", "vendor": "codex", "roles": ["REV"]})
        self.occ.busy["revw9"] = ["it has a current occupant", "a credential of it is live"]
        self.occ.refuse_recover = "revw9 generation 3: its process is still running"
        self.refused("oc", "remove", {"name": "revw9", "generation": 3}, 409, "is still running")
        self.assertEqual(self.occ.recovered, [("revw9", 3)])
        self.assertIn("revw9", roomconfig.current().chairs)
        self.assertIn("revw9", self.on_disk())
        self.assertEqual(self.occ.released, [])

    def test_authority_is_checked_before_vacancy(self):
        """occ oc#50 (d): a caller with no authority is refused as that, and learns nothing of the seat's occupancy."""
        self.occ.busy["cc1"] = ["it has a current occupant"]
        self.refused("cc1", "remove", {"name": "cc1"}, 403, "holds no OC")
        self.refused("jake", "remove", {"name": "revw9"}, 404, "not a seat")

    def test_an_r7_registry_row_with_model_null_boots_and_a_named_one_refuses(self):
        """oc#40 meets oc#50 (oc room:27523): R7 seeded each row with the old placeholder `"model": null`. It boots as
        "no override"; a non-null `model`, or `model` beside `models`, refuses by name; the next write carries only `models`."""
        rows = json.loads(self.path.read_text(encoding="utf-8"))
        for row in rows["chairs"].values():
            row.pop("models", None)
            row["model"] = None                                                   # exactly what R7 wrote
        self.path.write_text(json.dumps(rows), encoding="utf-8")
        cfg, _ = seatreg.boot(self.toml, self.path)
        self.assertEqual(cfg.model_of("cc1"), "claude-opus-5-5[1m]")
        self.assertEqual(cfg.chairs["cc1"].models, {})
        for bad, word in (("opus", "retired"), (None, "both")):
            with self.subTest(bad=bad):
                row = dict(rows["chairs"]["cc1"], model=bad)
                if bad is None:
                    row["models"] = {}
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    roomconfig.parse_chair("cc1", row)
                self.assertIn(word, str(cm.exception))
        roomconfig.freeze(cfg)
        self.make().apply("jake", "roles", {"name": "occ", "roles": ["QC"]})     # any write converges the file
        stored = json.loads(self.path.read_text(encoding="utf-8"))["chairs"]
        self.assertTrue(all("model" not in r and "models" in r for r in stored.values()))

    def test_a_runtime_add_is_held_to_what_startup_is(self):
        """oc room:27523: the cross-chair model check runs in seatreg._check too. Two roles naming different Claude models
        with no chair override is refused at runtime exactly as room.toml's parse refuses it."""
        toml = TOML + ('[roles.ENG.models]\nclaude = "claude-opus-5-5[1m]"\n'
                       '[roles.QC.models]\nclaude = "claude-opus-5-5"\n')
        cfg = dataclasses.replace(roomconfig.current(), role_models=roomconfig.parse(toml).role_models)
        roomconfig.freeze(cfg)
        self.refused("jake", "add", {"name": "engi8", "vendor": "claude", "roles": ["ENG", "QCA"]}, 400, "different")
        self.make().apply("jake", "add", {"name": "engi9", "vendor": "claude", "roles": ["ENG", "QCA"],
                                          "models": {"claude": "claude-opus-5-5[1m]"}})   # the chair settles it (1M: a
        self.assertEqual(roomconfig.current().model_of("engi9"), "claude-opus-5-5[1m]")  # 200k one is over its ceiling)

    def test_models_replaces_an_occupied_seat_s_model_map_live_and_persisted(self):
        """oc#93 (b), cxc2 room:36218: `models` REPLACES the seat's whole map, validated as add is; an occupied chair is
        allowed with no teardown (its adapter is neither dropped nor rebuilt, so the running process keeps its model
        until its next spawn); OC's tool may do it for a REV seat."""
        self.occ.busy["cxc2"] = ["it has a current occupant"]
        self.adapters["cxc2"] = before = ("adapter", "cxc2")
        was = roomconfig.current().chairs["cxc2"]
        # The one non-fallback id, so the clear below still shows a change (oc#93 step 3 made 6 the fallback).
        out = self.seats.apply("oc", "models", {"name": "cxc2", "models": {"codex": "gpt-5.6-sol"}})
        now = roomconfig.current().chairs["cxc2"]
        self.assertEqual(roomconfig.current().model_of("cxc2"), "gpt-5.6-sol")
        self.assertEqual((now.vendor, now.roles, now.workspace), (was.vendor, was.roles, was.workspace))
        self.assertIs(self.adapters["cxc2"], before)
        self.assertEqual(self.dropped, [])
        stored = json.loads(self.path.read_text(encoding="utf-8"))["chairs"]["cxc2"]
        self.assertEqual(stored["models"], {"codex": "gpt-5.6-sol"})
        self.assertEqual((out["seat"], self.rows[-1][2]["event"]), ("cxc2", "seat_models"))
        self.seats.apply("oc", "models", {"name": "cxc2", "models": {}})                 # replace, not merge
        self.assertEqual(roomconfig.current().model_of("cxc2"), "gpt-6.1-sol")

    def test_models_refuses_an_unknown_id_or_a_stray_field_and_changes_nothing(self):
        was, disk = roomconfig.current(), self.path.read_bytes()
        for req, word in (({"name": "cxc2", "models": {"codex": "gpt-7-sol"}}, "gpt-7-sol"),
                          ({"name": "cxc2", "models": {"codex": "gpt-6-sol"}, "roles": ["REV"]}, "does not take"),
                          ({"name": "cxc2"}, "needs models")):
            with self.subTest(req=req):
                self.refused("oc", "models", req, 400, word)
                self.assertIs(roomconfig.current(), was)
                self.assertEqual(self.path.read_bytes(), disk)

    def test_the_owner_flips_remote_control_on_an_occupied_claude_seat_for_its_next_launch_only(self):
        """oc#59 (oc g54 room:36497, cxc2 room:36470): The owner's `remote_control` op sets the flag live and persisted; an
        occupied seat keeps its occupant and adapter (nothing restarts), and the next launch reads the new value through
        roomconfig.current(), as adapter.remote_control_of does. The event names the old value, the new one and the actor."""
        self.occ.busy["cc1"] = ["it has a current occupant"]
        self.adapters["cc1"] = before = ("adapter", "cc1")
        was = roomconfig.current().chairs["cc1"]
        out = self.seats.apply("jake", "remote_control", {"name": "cc1", "remote_control": True})
        now = roomconfig.current().chairs["cc1"]
        self.assertIs(roomconfig.current().chairs["cc1"].remote_control, True)   # the flag; cc1's DESK role has it anyway (oc#193)
        self.assertEqual((now.vendor, now.roles, now.workspace, now.models), (was.vendor, was.roles, was.workspace, was.models))
        self.assertIs(self.adapters["cc1"], before)
        self.assertEqual(self.dropped, [])
        self.assertEqual(self.occ.busy["cc1"], ["it has a current occupant"])
        self.assertIs(json.loads(self.path.read_text(encoding="utf-8"))["chairs"]["cc1"]["remote_control"], True)
        to, body, meta = self.rows[-1]
        self.assertEqual((to, meta["event"], meta["by"], meta["old"], meta["new"]),
                         (["cc1"], "seat_remote_control", "jake", False, True))
        self.assertIn("next launch", body)
        self.assertEqual(out["seat"], "cc1")
        self.seats.apply("jake", "remote_control", {"name": "cc1", "remote_control": False})
        self.assertIs(roomconfig.current().chairs["cc1"].remote_control, False)
        self.assertEqual((self.rows[-1][2]["old"], self.rows[-1][2]["new"]), (True, False))

    def test_remote_control_is_the_owners_alone_and_a_bad_ask_changes_nothing(self):
        """An access boundary (RC puts a chair on the owner's phone): OC and every chair are refused by the registry itself,
        not by a hidden checkbox, and the op stays out of OC's MCP seat tool. A Codex seat, a non-bool, a missing value
        and a stray field are refused. The config and the bytes on disk are unchanged either way."""
        was, disk = roomconfig.current(), self.path.read_bytes()
        for by, req, status, word in (
                ("oc", {"name": "cc1", "remote_control": True}, 403, "owner"),
                ("cc1", {"name": "occ", "remote_control": True}, 403, "owner"),
                ("jake", {"name": "cxc2", "remote_control": True}, 400, "remote_control"),
                ("jake", {"name": "cc1", "remote_control": "yes"}, 400, "remote_control"),
                ("jake", {"name": "cc1"}, 400, "needs remote_control"),
                ("jake", {"name": "cc1", "remote_control": True, "roles": ["ENG"]}, 400, "does not take"),
                ("jake", {"name": "nobody", "remote_control": True}, 404, "not a seat")):
            with self.subTest(by=by, req=req):
                self.refused(by, "remote_control", req, status, word)
                self.assertIs(roomconfig.current(), was)
                self.assertEqual(self.path.read_bytes(), disk)
        self.assertNotIn("remote_control", mcp.Room.TOOLS["seat"]["properties"]["op"]["enum"])

    def test_the_roster_offers_remote_control_for_claude_room_seats_on_next_launch(self):
        """The page's half (oc#59): a checkbox posting the op, labelled for the NEXT launch, never implying the running
        process changed. A source pin: the roster has no DOM test of its own."""
        js = (pathlib.Path(__file__).resolve().parents[2] / "web" / "panels" / "roster.js").read_text(encoding="utf-8")
        for part in ('api.post("/api/seat", {op: "remote_control", name, remote_control: on})', "Remote Control on next launch",
                     'r.origin === "room" && r.vendor === "claude"', "data-seat-rc", "next spawn, resume or handoff"):
            self.assertIn(part, js)


class Permissions(Base):
    """Pin the grant operation with a probe-only permission vocabulary and empty table seeds."""
    PERM = "probe-perm"

    def setUp(self):
        self.addCleanup(setattr, roomconfig, "PERMISSIONS", roomconfig.PERMISSIONS)
        roomconfig.PERMISSIONS = {self.PERM: "probe"}
        patch = mock.patch.object(roles, "ROLE_TABLE", {r: {**row, "permissions": ()} for r, row in roles.ROLE_TABLE.items()})
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def test_the_owner_grants_and_revokes_live_persisted_and_audited(self):
        self.occ.busy["cc1"] = ["it has a current occupant"]
        was = roomconfig.current().chairs["cc1"]
        out = self.seats.apply("jake", "permission", {"name": "cc1", "permission": self.PERM, "enabled": True})
        now = roomconfig.current().chairs["cc1"]
        self.assertEqual(roomconfig.current().permissions_of("cc1"), (self.PERM,))
        self.assertEqual((now.roles, now.models, now.remote_control), (was.roles, was.models, was.remote_control))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["chairs"]["cc1"]["permissions"], [self.PERM])
        self.assertEqual(roomconfig.current().summary()["chairs"]["cc1"]["permissions"], [self.PERM])
        self.assertEqual(roomconfig.current().summary()["permissions"], {self.PERM: "probe"})
        to, body, meta = self.rows[-1]
        self.assertEqual((to, meta["event"], meta["by"], meta["permission"], meta["old"], meta["new"]),
                         (["cc1"], "seat_permission", "jake", self.PERM, [], [self.PERM]))
        self.assertIn("granted", body)
        self.assertEqual((out["seat"], out["chair"]["permissions"]), ("cc1", [self.PERM]))
        self.seats.apply("jake", "permission", {"name": "cc1", "permission": self.PERM, "enabled": True})   # idempotent
        self.assertEqual(roomconfig.current().permissions_of("cc1"), (self.PERM,))
        self.seats.apply("jake", "permission", {"name": "cc1", "permission": self.PERM, "enabled": False})
        self.assertEqual(roomconfig.current().permissions_of("cc1"), ())
        self.assertEqual((self.rows[-1][2]["old"], self.rows[-1][2]["new"]), ([self.PERM], []))
        self.assertIn("revoked", self.rows[-1][1])

    def test_a_grant_survives_the_other_seat_ops(self):
        self.seats.apply("jake", "permission", {"name": "cc1", "permission": self.PERM, "enabled": True})
        self.seats.apply("jake", "remote_control", {"name": "cc1", "remote_control": True})
        self.seats.apply("jake", "roles", {"name": "cc1", "roles": ["ENG"]})
        self.assertEqual(roomconfig.current().permissions_of("cc1"), (self.PERM,))

    def test_only_the_owner_or_an_oc_grants_and_a_bad_ask_changes_nothing(self):
        """A chair that holds no OC may not widen a chair's authority (oc#204: OC may, on another seat)."""
        was, disk = roomconfig.current(), self.path.read_bytes()
        for by, req, status, word in (
                ("cc1", {"name": "occ", "permission": self.PERM, "enabled": True}, 403, "holds no OC"),
                ("jake", {"name": "cc1", "permission": "push", "enabled": True}, 400, "permission must be one of"),
                ("jake", {"name": "cc1", "permission": "DESK", "enabled": True}, 400, "permission must be one of"),
                ("jake", {"name": "cc1", "permission": self.PERM, "enabled": "yes"}, 400, "enabled"),
                ("jake", {"name": "cc1", "permission": self.PERM}, 400, "enabled"),
                ("jake", {"name": "cc1", "permission": self.PERM, "enabled": True, "roles": []}, 400, "does not take"),
                ("jake", {"name": "nobody", "permission": self.PERM, "enabled": True}, 404, "not a seat")):
            with self.subTest(by=by, req=req):
                self.refused(by, "permission", req, status, word)
                self.assertIs(roomconfig.current(), was)
                self.assertEqual(self.path.read_bytes(), disk)
        self.assertIn("permission", mcp.Room.TOOLS["seat"]["properties"]["op"]["enum"])

    def test_a_registry_row_naming_an_unknown_permission_does_not_boot(self):
        rows = json.loads(self.path.read_text(encoding="utf-8"))
        rows["chairs"]["cc1"]["permissions"] = ["not-sealed"]
        self.path.write_text(json.dumps(rows), encoding="utf-8")
        with self.assertRaises(roomconfig.RoomConfigError) as cm:
            seatreg.boot(self.toml, self.path)
        self.assertIn("not a permission", str(cm.exception))

    def test_the_roster_offers_each_sealed_permission_and_trusts_only_the_state(self):
        """The page's half: one checkbox per offered name, the op posted, success only when the re-read state agrees."""
        js = (pathlib.Path(__file__).resolve().parents[2] / "web" / "panels" / "roster.js").read_text(encoding="utf-8")
        for part in ('api.post("/api/seat", {op: "permission", name, permission: perm, enabled: on})',
                     "room.state?.config?.permissions", "data-seat-perm", "await room.refetchState()",
                     "esc(compact ? short[display.toLowerCase()] || display : display)",
                     "Do not assume it changed", "next tool call"):
            self.assertIn(part, js)

    def test_refusals_are_by_name_and_change_nothing(self):
        was, disk = roomconfig.current(), self.path.read_bytes()
        for op, req, status, word in (
                ("add", {"name": "engi8", "vendor": "claude", "roles": [], "workspace": "C:/x"}, 400, "workspace"),
                ("add", {"name": "engi8", "vendor": "claude", "roles": [], "model": "opus"}, 400, "does not take"),
                ("add", {"name": "engi8", "vendor": "claude", "roles": [], "models": {"claude": "opus"}}, 400,
                 "not in the catalog"),                                                     # oc#40: an unknown id
                ("add", {"name": "Cc8", "vendor": "claude", "roles": []}, 400, "lowercase"),
                ("add", {"name": "doorbell", "vendor": "claude", "roles": []}, 400, "not a chair id"),   # parse_chair's
                ("add", {"name": "c" * 33, "vendor": "claude", "roles": []}, 400, "at most 32"),
                ("add", {"name": "cc1", "vendor": "claude", "roles": []}, 409, "already a seat"),
                ("add", {"name": "engi8", "vendor": "gpt", "roles": []}, 400, "vendor"),
                ("add", {"name": "engi8", "vendor": "claude", "roles": ["BOSS"]}, 400, "not a role"),
                ("add", {"name": "engi8", "vendor": "claude", "roles": "ENG"}, 400, "list of role names"),
                ("add", {"name": "engi8", "vendor": "claude", "roles": [], "tree": "C:/x"}, 400, "tree"),
                ("add", {"vendor": "claude", "roles": []}, 400, "primary role"),
                ("drop", {"name": "cc1"}, 400, "op must be"),
                ("roles", {"name": "nobody", "roles": []}, 404, "not a seat")):
            with self.subTest(op=op, req=req):
                self.refused("jake", op, req, status, word)
        self.assertIs(roomconfig.current(), was)
        self.assertEqual(self.path.read_bytes(), disk)
        self.assertEqual((self.rows, self.adapters), ([], {}))

    def test_a_seat_that_will_not_build_is_never_published(self):
        def boom(name, chair):
            raise AdapterError("no binary")
        self.seats = self.make(make_adapter=boom)
        was = roomconfig.current()
        self.refused("jake", "add", {"name": "revw9", "vendor": "codex", "roles": ["REV"]}, 500, "no binary")
        self.assertIs(roomconfig.current(), was)
        self.assertNotIn("revw9", self.on_disk())
        self.assertEqual((self.adapters, self.dropped, self.rows), ({}, ["revw9"], []))
        self.assertFalse((config.CHAIRS_ROOT / "revw9").exists(), "occ oc#50 (c): the folder it made is taken back")

    def test_a_failed_add_keeps_a_folder_it_did_not_make_and_names_one_it_could_not_take_back(self):
        def boom(name, chair):
            if name == "revw9":
                (config.CHAIRS_ROOT / name / "work" / "left.txt").write_text("x", encoding="utf-8")
            raise AdapterError("no binary")
        self.seats = self.make(make_adapter=boom)
        self.refused("jake", "add", {"name": "revw9", "vendor": "codex", "roles": ["REV"]}, 500, "left behind")
        (config.CHAIRS_ROOT / "revw8" / "work").mkdir(parents=True)
        self.refused("jake", "add", {"name": "revw8", "vendor": "codex", "roles": ["REV"]}, 500, "nothing changed")
        self.assertTrue((config.CHAIRS_ROOT / "revw8" / "work").is_dir(), "a folder that was there before stays")

    def test_a_registry_write_that_fails_publishes_nothing(self):
        self.seats = self.make(path=self.tmp)                     # a directory: the atomic replace cannot land there
        was = roomconfig.current()
        self.refused("jake", "add", {"name": "engi8", "vendor": "claude", "roles": ["ENG"]}, 500, "nothing changed")
        self.assertIs(roomconfig.current(), was)
        self.assertEqual((self.adapters, self.rows), ({}, []))

    def test_a_remove_whose_registry_write_fails_never_says_nothing_changed(self):
        """Fable F3: release() has already stopped a kept pane by then, so the refusal says so."""
        self.seats.apply("jake", "add", {"name": "revw9", "vendor": "codex", "roles": ["REV"]})
        self.seats = self.make(path=self.tmp)
        self.refused("jake", "remove", {"name": "revw9"}, 500, "its kept pane, if it had one, is already stopped")
        self.assertIn("revw9", roomconfig.current().chairs)

    def test_a_failed_log_row_is_loud_and_never_rolls_the_change_back(self):
        def broken(to, body, meta):
            raise OSError("disk full")
        self.seats = self.make(record=broken)
        out = self.seats.apply("jake", "add", {"name": "engi8", "vendor": "claude", "roles": ["ENG"]})
        self.assertIn("its log row failed", out["audit_error"])
        self.assertIn("disk full", self.errs["seats"])
        self.assertIn("engi8", roomconfig.current().chairs, "persisted and published: the change is true")
        self.assertIn("engi8", self.on_disk())


class OCPermission(Base):
    def test_oc_can_grant_and_revoke_every_sealed_permission_for_another_seat(self):
        for permission in roomconfig.PERMISSIONS:
            with self.subTest(permission=permission):
                before = roomconfig.current().permissions_of("cc1")
                req = {"name": "cc1", "permission": permission, "enabled": True}
                self.seats.apply("oc", "permission", req)
                self.assertEqual(roomconfig.current().permissions_of("cc1"), tuple(dict.fromkeys((*before, permission))))
                self.assertEqual(self.rows[-1][2]["by"], "oc")
                self.seats.apply("oc", "permission", dict(req, enabled=False))
                self.assertEqual(roomconfig.current().permissions_of("cc1"), tuple(p for p in before if p != permission))
        self.assertIn("permission", mcp.Room.TOOLS["seat"]["properties"]["op"]["enum"])

    def test_oc_cannot_set_its_own_seat_and_a_non_oc_cannot_set_any(self):
        before = roomconfig.current().permissions_of("oc")
        for permission in roomconfig.PERMISSIONS:
            with self.subTest(permission=permission):
                self.refused("oc", "permission", {"name": "oc", "permission": permission, "enabled": True}, 403,
                             "own seat")
        self.refused("cc1", "permission", {"name": "occ", "permission": "git_push", "enabled": True}, 403, "holds no OC")
        self.assertEqual(roomconfig.current().permissions_of("oc"), before)

    def test_remote_control_stays_the_owners_alone(self):
        self.refused("oc", "remote_control", {"name": "cc1", "remote_control": True}, 403, "owner")


class StewardPermissions(Base):
    """P37-28a: the Steward's own chair holds every permission inherently, and the seat route refuses to change that."""
    TOML = TOML + '[chairs.stew]\nvendor = "codex"\nroles = ["OC"]\narc = "steward"\n'

    def in_steward_room(self, yes=True):
        patch = mock.patch.object(steward, "is_steward_room", return_value=yes)
        patch.start()
        self.addCleanup(patch.stop)

    def test_present_stew_in_the_steward_room_holds_all_six_and_elsewhere_its_own_list(self):
        self.assertEqual(roomconfig.current().permissions_of("stew"), roomconfig.current().chairs["stew"].permissions)
        self.in_steward_room()
        self.assertEqual(roomconfig.current().permissions_of("stew"), tuple(roomconfig.PERMISSIONS))
        self.assertEqual(len(roomconfig.current().permissions_of("stew")), 6)
        self.assertEqual(roomconfig.current().permissions_of("oc"), roomconfig.current().chairs["oc"].permissions)

    def test_an_absent_stew_holds_nothing(self):
        self.in_steward_room()
        cfg = dataclasses.replace(roomconfig.current(), chairs={n: c for n, c in roomconfig.current().chairs.items() if n != "stew"})
        self.assertEqual(cfg.permissions_of("stew"), ())

    def test_grant_and_revoke_on_stew_are_refused_by_name_with_nothing_saved_or_logged(self):
        self.in_steward_room()
        disk, rows, was = self.path.read_bytes(), len(self.rows), roomconfig.current().permissions_of("stew")
        for enabled in (True, False):
            for permission in roomconfig.PERMISSIONS:
                with self.subTest(permission=permission, enabled=enabled):
                    self.refused("jake", "permission", {"name": "stew", "permission": permission, "enabled": enabled},
                                 400, "inherently")
        self.assertEqual((self.path.read_bytes(), len(self.rows), roomconfig.current().permissions_of("stew")),
                         (disk, rows, was))

    def test_outside_the_steward_room_stew_is_an_ordinary_seat(self):
        self.seats.apply("jake", "permission", {"name": "stew", "permission": "browser", "enabled": True})
        self.assertIn("browser", roomconfig.current().permissions_of("stew"))


class StewRoleMigration(Base):
    """P37-28b: the Steward room's boot moves stew's row from OC to STEW, once, in one registry write."""
    TOML = '[chairs.stew]\nvendor = "codex"\nroles = ["OC"]\narc = "steward"\n[chairs.cc1]\nvendor = "claude"\nroles = ["ENG"]\n'
    STEWARD_ROOM = True

    def setUp(self):
        patch = mock.patch.object(steward, "is_steward_room", return_value=self.STEWARD_ROOM)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def roles_on_disk(self):
        return json.loads(self.path.read_text(encoding="utf-8"))["chairs"]["stew"]["roles"]

    def test_the_boot_flips_oc_to_stew_in_the_registry_and_a_second_boot_is_a_no_op(self):
        self.assertIn("seeded from room.toml", self.note)
        # the seeding boot wrote room.toml's row; the NEXT boot reads the registry and moves the role
        cfg, note = seatreg.boot(self.toml, self.path)
        self.assertIn("OC role became STEW", note)
        self.assertEqual((self.roles_on_disk(), cfg.chairs["stew"].roles), (["STEW"], ("STEW",)))
        self.assertEqual(cfg.holders("OC", "steward"), ("stew",))
        before = self.path.read_bytes()
        cfg, note = seatreg.boot(self.toml, self.path)
        self.assertNotIn("became STEW", note)
        self.assertEqual((self.path.read_bytes(), cfg.chairs["stew"].roles), (before, ("STEW",)))


class StewRoleMigrationOtherRoom(StewRoleMigration):
    STEWARD_ROOM = False

    def test_the_boot_flips_oc_to_stew_in_the_registry_and_a_second_boot_is_a_no_op(self):
        cfg, note = seatreg.boot(self.toml, self.path)
        self.assertNotIn("became STEW", note)
        self.assertEqual((self.roles_on_disk(), cfg.chairs["stew"].roles), (["OC"], ("OC",)))


SEEDED = seatreg.SEEDED_KEY


class RoleDefaults(Base):
    """Role-table defaults seed only new seats and true role gains; saved grants and revokes survive boot."""
    DESK3 = ("edit_skills", "use_disk", "git_push")

    def setUp(self):
        table = {r: {**row, "permissions": self.DESK3 if r == "DESK" else ("configs",) if r in ("QCA", "REV") else ()}
                 for r, row in roles.ROLE_TABLE.items()}
        patch = mock.patch.object(roles, "ROLE_TABLE", table)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def perms(self, name):
        return roomconfig.current().permissions_of(name)

    def test_the_first_boot_seeds_new_seats_without_a_migration_marker(self):
        self.assertEqual((self.perms("cc1"), self.perms("occ"), self.perms("cxc2"), self.perms("oc")),
                         (self.DESK3, ("configs",), ("configs",), ()))
        self.assertNotIn(SEEDED, json.loads(self.path.read_text(encoding="utf-8")))
        self.assertIn("seeded from room.toml", self.note)

    def test_a_desk_transfer_moves_the_three_and_a_new_desk_seat_gets_them(self):
        self.seats.apply("jake", "roles", {"name": "cc1", "roles": ["ENG"]})
        self.assertEqual(self.perms("cc1"), (), "the old holder loses its three")
        self.seats.apply("jake", "add", {"name": "desk", "vendor": "claude", "roles": ["DESK"]})
        self.assertEqual(self.perms("desk"), self.DESK3)

    def test_a_loss_keeps_what_another_held_role_supplies_and_a_gain_adds_only_that_role(self):
        self.seats.apply("jake", "add", {"name": "qc_a9", "vendor": "codex", "roles": ["QCA", "REV"]})
        self.assertEqual(self.perms("qc_a9"), ("configs",))
        self.seats.apply("jake", "roles", {"name": "qc_a9", "roles": ["QCA"]})
        self.assertEqual(self.perms("qc_a9"), ("configs",), "QCA still supplies it")
        self.seats.apply("oc", "permission", {"name": "qc_a9", "permission": "browser", "enabled": True})
        self.seats.apply("jake", "roles", {"name": "qc_a9", "roles": ["QCA", "REV"]})
        self.assertEqual(self.perms("qc_a9"), ("configs", "browser"), "a grant outside the defaults is untouched")

    def test_a_revoked_default_survives_a_restart_and_an_unrelated_role_edit(self):
        self.seats.apply("oc", "permission", {"name": "cc1", "permission": "edit_skills", "enabled": False})
        cfg, note = seatreg.boot(self.toml, self.path)
        roomconfig.freeze(cfg)
        self.assertEqual(self.perms("cc1"), ("use_disk", "git_push"))
        self.assertNotIn("seeded once", note)
        self.seats.apply("jake", "roles", {"name": "cc1", "roles": ["ENG", "DESK", "REV"]})
        self.assertEqual(self.perms("cc1"), ("use_disk", "git_push", "configs"))

    def test_an_unmarked_existing_registry_is_never_reseeded(self):
        self.path.write_text(json.dumps({"chairs": {"oc": {"vendor": "claude", "roles": ["OC"]},
                                                    "cc1": {"vendor": "claude", "roles": ["ENG", "DESK"]}}}),
                             encoding="utf-8")
        cfg, note = seatreg.boot(self.toml, self.path)
        roomconfig.freeze(cfg)
        before = self.path.read_bytes()
        self.assertEqual((self.perms("cc1"), self.perms("oc")), ((), ()))
        self.assertNotIn("seeded once", note)
        self.assertNotIn(SEEDED, json.loads(before))
        cfg, note = seatreg.boot(self.toml, self.path)
        self.assertEqual(cfg.permissions_of("cc1"), ())
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn("seeded once", note)

    def test_a_retired_permission_in_a_role_default_or_a_saved_seat_is_dropped_on_load(self):
        """Retired permissions are dropped from the table and saved seat reads without reseeding the seat."""
        source = pathlib.Path(roles.__file__).with_name("roles.toml").read_text(encoding="utf-8")
        table = roles.validate(source.replace('permissions = ["use_disk", "git_push"]',
                                             'permissions = ["full_shell", "use_disk", "readonly_shell"]'))
        self.assertEqual(table.rows["DESK"]["permissions"], ("use_disk",))
        path = self.tmp / "retired" / "seats.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"chairs": {"oc": {"vendor": "claude", "roles": ["OC"]},
                                               "cc1": {"vendor": "claude", "roles": ["ENG", "DESK"],
                                                       "permissions": ["full_shell", "git_push", "readonly_shell"]}},
                                    SEEDED: "oc#204"}), encoding="utf-8")
        cfg, note = seatreg.boot(self.toml, path)
        self.assertEqual(cfg.permissions_of("cc1"), ("git_push",))

    def test_a_revised_table_preserves_saved_grants_revokes_and_marker(self):
        self.seats.apply("oc", "permission", {"name": "cc1", "permission": "use_disk", "enabled": False})
        self.seats.apply("oc", "permission", {"name": "occ", "permission": "browser", "enabled": True})
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        saved[SEEDED] = "oc#204"
        self.path.write_text(json.dumps(saved), encoding="utf-8")
        before = self.path.read_bytes()
        changed = {r: {**row, "permissions": ("delete",)} for r, row in roles.ROLE_TABLE.items()}
        with mock.patch.object(roles, "ROLE_TABLE", changed):
            cfg, note = seatreg.boot(self.toml, self.path)
        self.assertEqual(cfg.permissions_of("cc1"), ("edit_skills", "git_push"))
        self.assertEqual(cfg.permissions_of("occ"), ("configs", "browser"))
        self.assertEqual(self.path.read_bytes(), before, "boot must not rewrite saved permissions or the old marker")

    def test_a_role_default_must_be_a_sealed_permission(self):
        for bad in ('permissions = ["root"]', 'permissions = "use_disk"'):
            with self.subTest(bad=bad), self.assertRaises(roomconfig.RoomConfigError) as cm:
                roomconfig.parse(f'[roles.DESK]\n{bad}\n[chairs.oc]\nvendor = "claude"\n')
            self.assertIn("roles.toml", str(cm.exception))


class DeleteGrant(Base):
    """Delete is off by default and granted only by an explicit tick, to a seat of any role (G100); revoking is always allowed."""

    def grant(self, name, enabled=True, by="jake"):
        return self.seats.apply(by, "permission", {"name": name, "permission": "delete", "enabled": enabled})

    def test_any_seat_takes_the_tick_whatever_its_role(self):
        """G100: the tick is the owner's per-seat grant; a QCA or REV seat can hold it like OC or DESK."""
        for name in ("occ", "cxc2"):
            with self.subTest(name=name):
                self.assertNotIn("delete", roomconfig.current().permissions_of(name))
                out = self.grant(name)
                self.assertIn("delete", out["chair"]["permissions"])
                self.assertIn("delete", roomconfig.current().permissions_of(name))

    def test_an_oc_or_desk_seat_takes_an_explicit_grant_and_nothing_else_turns_it_on(self):
        for name in ("oc", "cc1"):
            self.assertNotIn("delete", roomconfig.current().permissions_of(name), name)      # a seeded seat starts OFF
        out = self.grant("cc1")
        self.assertIn("delete", out["chair"]["permissions"])
        self.assertIn("delete", roomconfig.current().permissions_of("cc1"))
        self.assertEqual(self.rows[-1][2]["new"], self.rows[-1][2]["old"] + ["delete"])
        self.assertNotIn("delete", roomconfig.current().permissions_of("oc"))

    def test_an_added_seat_and_a_role_gain_start_off(self):
        self.seats.apply("jake", "add", {"name": "engi8", "vendor": "claude", "roles": ["ENG"]})
        self.assertNotIn("delete", roomconfig.current().permissions_of("engi8"))
        self.grant("cc1")
        self.seats.apply("jake", "roles", {"name": "cc1", "roles": ["ENG"]})
        self.grant("cc1", enabled=False)
        self.seats.apply("jake", "roles", {"name": "cc1", "roles": ["ENG", "REV"]})            # a role gained: the tick stays off
        self.assertNotIn("delete", roomconfig.current().permissions_of("cc1"))
        for row in roles.ROLE_TABLE.values():
            self.assertNotIn("delete", row["permissions"])                                   # no role seeds it

    def test_a_role_default_may_never_be_delete(self):
        source = pathlib.Path(roles.__file__).with_name("roles.toml").read_text(encoding="utf-8")
        with self.assertRaises(roles.RoleTableError) as cm:
            roles.validate(source.replace('permissions = ["use_disk", "git_push"]', 'permissions = ["use_disk", "delete"]'))
        self.assertIn("never a role default", str(cm.exception))

    def test_revoking_is_always_allowed_even_on_a_seat_that_changed_its_role(self):
        self.grant("cc1")
        self.seats.apply("jake", "roles", {"name": "cc1", "roles": ["ENG"]})                   # a role change keeps the tick
        self.assertIn("delete", roomconfig.current().permissions_of("cc1"))
        self.grant("cc1", enabled=False)
        self.assertNotIn("delete", roomconfig.current().permissions_of("cc1"))

    def test_the_runtime_helper_needs_the_tick_and_nothing_else(self):
        self.assertTrue(roles.may_delete(("delete",)))
        self.assertTrue(roles.may_delete(("use_disk", "delete")))
        for perms in ((), ("use_disk",), ("browser", "git_push")):
            with self.subTest(perms=perms):
                self.assertFalse(roles.may_delete(perms))


class Vendors(Base):
    def test_a_codex_fleet_takes_and_drops_a_seat(self):
        fleet = codex.Fleet(("x1",), None, None)
        a = fleet.add("x2")
        self.assertIs(fleet.adapter("x2"), a)
        fleet.remove("x2")
        self.assertFalse(fleet.handles("x2"))
        self.assertTrue(fleet.handles("x1"))

    def test_vacancy_names_each_reason_and_a_spawn_finds_a_removed_seat_gone(self):
        chairs = mcp.Chairs(self.tmp / "tokens.json")
        adapters = {"x": object()}
        occ = Occupancy(Seating(self.tmp / "s.json", chairs=("x",)), adapters, chairs, None)
        self.assertEqual(occ.vacancy("x"), [])
        chairs.mint("x", 1)
        occ._set("x", "current", OccupantRef("x", 1, "s1", None, {}))
        self.assertEqual(occ.vacancy("x"), ["it has a current occupant", "a credential of it is live"])
        with self.assertRaises(AdapterError) as cm:
            occ.spawn("x", "http://127.0.0.1:1", guard=lambda: adapters.pop("x"))   # a remove lands mid-spawn
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("no longer a seat", str(cm.exception))


class KeptPane(Base):
    """cc6#10 (oc g78 room:65315, cxc2 65272): no reaper loops a removed seat, so the remove stops its kept pane first,
    and an unproven stop keeps the seat for a retry."""

    def setUp(self):
        super().setUp()
        self.log = db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.store, chairs = Store(), mcp.Chairs(self.tmp / "tokens.json")
        self.seating = Seating(self.tmp / "seating.json", chairs=("engi8",))
        self.occ = Occupancy(self.seating, self.adapters, chairs, mcp.Room(self.store, self.log, "A", chairs=chairs),
                             stopper=lambda fn: fn())
        self.seats = self.make()
        self.seats.apply("jake", "add", {"name": "engi8", "vendor": "claude", "roles": ["ENG"]})
        self.stops, self.refuse = [], None
        self.adapters["engi8"] = self                            # the pane's adapter: stop() below
        self.dropped.clear()

    def stop(self, handle, others):
        self.stops.append(handle)
        self.reaping_seen = set(self.occ._reaping)       # what the reaper would see while this stop runs
        if self.refuse:
            raise AdapterError(self.refuse)

    def keep(self):
        self.seating.update("engi8", retired={"generation": 2, "runtime": {"key": "engi8.2"}, "at": 1.0})

    def hold(self):
        self.seating.update("engi8", hold=[{"generation": 3, "runtime": {"key": "engi8.3"}, "held_at": 1.0,
                                              "expires_at": 9e9}])

    def stopped(self):
        with self.store.lock:
            metas = [e.get("meta") or {} for e in self.store.events.values()]
        return [m for m in metas if m.get("event") == "occupant_stopped"]

    def test_the_remove_stops_the_kept_pane_then_removes_the_seat(self):
        self.keep()
        self.seats.apply("jake", "remove", {"name": "engi8"})
        self.assertEqual(self.stops, [{"key": "engi8.2"}])
        (m,) = self.stopped()
        self.assertEqual((m["generation"], m["why"], m["stop"]["proven"]), (2, "seat removed", True))
        self.assertIsNone(self.seating.last("engi8")["retired"])
        self.assertNotIn("engi8", roomconfig.current().chairs)
        self.assertEqual(self.dropped, ["engi8"])

    def test_the_remove_stops_a_held_oc_pane_too_and_clears_its_entry(self):
        """oc#200 occupancy F1: a held predecessor is a live pane; removing the seat must not orphan it."""
        self.hold()
        self.seats.apply("jake", "remove", {"name": "engi8"})
        self.assertEqual(self.stops, [{"key": "engi8.3"}])
        (m,) = self.stopped()
        self.assertEqual((m["generation"], m["why"], m["stop"]["proven"]), (3, "seat removed", True))
        self.assertEqual(self.seating.last("engi8")["hold"], [])
        self.assertNotIn("engi8", roomconfig.current().chairs)

    def test_the_reaper_is_kept_off_a_held_pane_while_a_remove_stops_it_and_is_released_after(self):
        """oc#200 occupancy F1 (Fable, QCA take room:161385): the remove marks the generation so _reap_holds skips it."""
        self.hold()
        self.seats.apply("jake", "remove", {"name": "engi8"})
        self.assertIn(("engi8", 3), self.reaping_seen)
        self.assertNotIn(("engi8", 3), self.occ._reaping)

    def test_a_remove_waits_when_the_reaper_already_holds_the_generation(self):
        self.hold()
        self.occ._reaping.add(("engi8", 3))
        self.refused("jake", "remove", {"name": "engi8"}, 409, "already being stopped")
        self.assertEqual(self.stops, [])
        self.occ._reaping.discard(("engi8", 3))

    def test_an_unproven_held_stop_refuses_the_remove_and_keeps_the_entry(self):
        self.hold()
        self.refuse = "the shim did not answer"
        self.refused("jake", "remove", {"name": "engi8"}, 409, "held pane, generation 3, was not stopped")
        self.assertEqual(self.seating.last("engi8")["hold"][0]["generation"], 3)
        self.assertNotIn(("engi8", 3), self.occ._reaping, "a failed stop releases the reaper's mark too")
        self.assertIn("engi8", roomconfig.current().chairs)
        self.refuse = None

    def test_an_unproven_stop_refuses_the_remove_and_keeps_the_pane_for_a_retry(self):
        self.keep()
        self.refuse = "the shim did not answer"
        self.refused("jake", "remove", {"name": "engi8"}, 409, "kept pane, generation 2, was not stopped")
        self.assertEqual(self.seating.last("engi8")["retired"]["generation"], 2)
        self.assertIn("engi8", roomconfig.current().chairs)
        self.assertIn("engi8", self.on_disk())
        self.assertIs(self.adapters["engi8"], self)
        self.assertEqual(self.dropped, [])
        self.refuse = None
        self.seats.apply("jake", "remove", {"name": "engi8"})           # the retry
        self.assertNotIn("engi8", roomconfig.current().chairs)

    def test_a_seat_with_no_kept_pane_is_removed_with_no_stop(self):
        self.seats.apply("jake", "remove", {"name": "engi8"})
        self.assertEqual((self.stops, self.stopped()), ([], []))
        self.assertNotIn("engi8", roomconfig.current().chairs)


class Surfaces(Base):
    def setUp(self):
        super().setUp()
        self.store = Store()
        self.log = db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        self.room.seats = self.seats

    def call(self, who, args):
        return mcp.handle(self.room, who, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "seat", "arguments": args}})["result"]

    def test_the_tool_s_principal_is_the_calling_chair(self):
        r = self.call("oc", {"op": "add", "name": "engi8", "vendor": "claude", "roles": ["ENG"]})
        self.assertFalse(r["isError"], r)
        self.assertEqual(r["structuredContent"]["by"], "oc")
        r = self.call("cc1", {"op": "remove", "name": "engi8"})
        self.assertTrue(r["isError"])
        self.assertIn("holds no OC", r["content"][0]["text"])
        with self.assertRaises(mcp.ToolError):
            self.room.call(Principal("oc", 3, "prev"), "seat", {"op": "remove", "name": "engi8"})
        self.assertIn("engi8", roomconfig.current().chairs)

    def test_the_cockpit_route_is_the_owner_and_needs_the_room_s_origin(self):
        srv = make_server(self.store, "tok", port=0, room=self.room)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        srv.origin = url
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def post(body, origin=True):
            req = urllib.request.Request(url + "/api/seat", method="POST", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "X-Room-Token": "tok",
                                                  **({"Origin": url} if origin else {})})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        self.assertEqual(post({"op": "add", "name": "orch2", "vendor": "claude", "roles": ["OC"]}, origin=False)[0], 403)
        status, out = post({"op": "add", "name": "orch2", "vendor": "claude", "roles": ["OC"]})
        self.assertEqual((status, "This arc already has its OC (oc)." in out["detail"], "orch2" in out["detail"]),
                         (409, True, False))
        arcid.create("PROJECT_B", "Project B")
        status, out = post({"op": "add", "name": "orch2", "vendor": "claude", "roles": ["OC"], "arc": "PROJECT_B"})
        self.assertEqual((status, out["by"]), (200, "jake"))
        self.assertEqual(roomconfig.current().holders("OC", "*"), ("oc", "orch2"))
        status, out = post({"op": "remove", "name": "oc"})
        self.assertEqual(status, 200)
        status, out = post({"op": "remove", "name": "orch2"})
        self.assertEqual((status, "no OC" in out["detail"]), (409, True))


class OneNameGrammar(unittest.TestCase):
    """occ W3: roomconfig.CHAIR is the one name grammar. spawn keeps a literal (it also runs as a bare script), pinned."""

    def test_every_room_name_check_is_roomconfig_s(self):
        from room import spawn, writes
        self.assertEqual(spawn.TOKEN_RE.pattern, f"^{roomconfig.CHAIR}$")
        self.assertEqual(writes.TOKEN_RE.pattern, f"^{roomconfig.CHAIR}$")
        self.assertIs(mcp.CHAIR_RE, roomconfig.CHAIR_ID)
        self.assertIsNone(writes.TOKEN_RE.match("a" * 33), "the bound the writes copy used to drop")


class NewSeatDefaults(Base):
    """orch#89 (the owner 552834, revw 553201): a role's room.toml new_seat default is copied into a NEW seat's own row at add.
    Only an absent vendor takes it; absent models take its model when the vendor is the default's."""
    TOML = TOML + ('[roles.QCA]\nnew_seat = {vendor = "claude", model = "claude-sonnet-5-5"}\n'
                   '[roles.REV]\nnew_seat = {vendor = "codex"}\n'
                   '[roles.VAL]\nnew_seat = {vendor = "claude", model = "claude-sonnet-5-5"}\n')
    SONNET = {"claude": "claude-sonnet-5-5"}

    def stored(self, name):
        return json.loads(self.path.read_text(encoding="utf-8"))["chairs"][name]

    def test_an_absent_vendor_and_models_take_the_role_default_and_survive_a_reload(self):
        for req, name, vendor, models in (({"roles": ["QC"]}, "qc_a", "claude", self.SONNET),
                                          ({"roles": ["REV"]}, "revw", "codex", {}),
                                          ({"roles": ["VAL"], "vendor": "claude"}, "vali", "claude", self.SONNET),
                                          ({"roles": ["VAL"], "name": "vali5"}, "vali5", "claude", self.SONNET)):
            with self.subTest(req=req):
                self.assertEqual(self.seats.apply("jake", "add", req)["seat"], name)
                self.assertEqual((self.stored(name)["vendor"], self.stored(name)["models"]), (vendor, models))
        cfg, _ = seatreg.boot(self.toml, self.path)
        self.assertEqual([cfg.model_of(n) for n in ("qc_a", "revw", "vali", "vali5")],
                         ["claude-sonnet-5-5", roomconfig.models.fallback("codex"), "claude-sonnet-5-5", "claude-sonnet-5-5"])

    def test_what_the_request_supplies_wins(self):
        """An alternate vendor gets no Claude model; supplied models, even {}, replace; a bad vendor is still refused."""
        self.seats.apply("jake", "add", {"roles": ["VAL"], "vendor": "codex"})
        self.seats.apply("jake", "add", {"roles": ["QCA"], "models": {}})
        self.seats.apply("jake", "add", {"roles": ["REV"], "vendor": "claude", "models": self.SONNET})
        self.assertEqual([(self.stored(n)["vendor"], self.stored(n)["models"]) for n in ("vali", "qc_a", "revw")],
                         [("codex", {}), ("claude", {}), ("claude", self.SONNET)])
        disk = self.path.read_bytes()
        for req, word in (({"roles": ["VAL"], "vendor": ""}, "registered vendor"),
                          ({"roles": ["VAL"], "vendor": "gpt"}, "registered vendor"),
                          ({"roles": ["VAL"], "vendor": None, "name": "vali7"}, "vendor"),
                          ({"roles": ["ENG"]}, "registered vendor"),                  # OC, ENG, DESK name no default
                          ({"roles": [["QCA"]]}, "primary role")):                    # Fable F2: a 400, never a TypeError
            with self.subTest(req=req):
                self.refused("jake", "add", req, 400, word)
        self.assertEqual(self.path.read_bytes(), disk)

    def test_a_seated_chair_resolves_the_same_model_before_and_after(self):
        self.assertEqual(roomconfig.current().role_models, {"QCA": {}, "REV": {}, "VAL": {}}, "new_seat names no role model")
        self.assertEqual(roomconfig.current().model_of("occ"), roomconfig.parse(TOML).model_of("occ"))
        self.assertEqual(self.stored("occ").get("models"), {})

    def test_the_steward_s_missing_val_is_added_on_sonnet_and_a_vacant_holder_is_only_started(self):
        """revw condition 3: steward_seat adds VAL with an explicit claude vendor and no models."""
        from room import steward_seat
        req = {"roles": ["VAL"], **steward_seat.DEFAULTS["VAL"]}
        self.assertEqual(self.seats.seat_missing("VAL", req, "steward"), ("add", "vali"))
        self.assertEqual(self.stored("vali")["models"], self.SONNET)
        disk = self.path.read_bytes()
        self.assertEqual(self.seats.seat_missing("VAL", req, "steward"), ("start", "vali"))
        self.assertEqual(self.path.read_bytes(), disk, "starting an existing holder writes nothing")


class LimitedNewSeatDefaults(Base):
    """P49-8 (revw3 1185695): in LIMITED review an added REV with no vendor follows its arc's owner, on another underlying model,
    not room.toml's new_seat codex. A supplied vendor or models stays as sent; full mode keeps the room.toml default."""
    TOML = NewSeatDefaults.TOML
    stored = NewSeatDefaults.stored
    SONNET = NewSeatDefaults.SONNET

    def add(self, req, pin):
        with mock.patch.object(config, "CODEX_PIN", pin):
            name = self.seats.apply("jake", "add", req)["seat"]
        return self.stored(name)["vendor"], self.stored(name)["models"]

    def test_a_limited_rev_with_no_vendor_follows_the_owner_on_another_model(self):
        self.assertEqual(self.add({"roles": ["REV"]}, {}), ("claude", self.SONNET))

    def test_what_the_request_supplies_wins_and_full_mode_keeps_the_room_toml_default(self):
        for req, pin, want in (({"roles": ["REV"], "vendor": "codex"}, {}, ("codex", {})),
                               ({"roles": ["REV"]}, {"exe": "C:/codex/codex.exe"}, ("codex", {}))):
            with self.subTest(req=req, pin=pin):
                self.assertEqual(self.add(req, pin), want)
        with mock.patch.object(config, "CODEX_PIN", {}):     # a supplied {} is kept: oc's own base, so the pair is refused, not filled
            self.refused("jake", "add", {"roles": ["REV"], "models": {}}, 409, "LIMITED review")

    def test_a_single_vendor_machine_seats_every_new_chair_on_its_vendor_and_a_supplied_vendor_stays(self):
        """The public distro's vendors setting: a codex-only machine's QCA (room.toml new_seat claude) is a Codex seat, a claude-only machine's REV
        (new_seat codex) a Claude one. A supplied vendor is left as sent, so a wrong one is refused by name as before."""
        for vendors, role, want in (("codex", "QCA", "codex"), ("claude", "REV", "claude")):
            with self.subTest(vendors=vendors, role=role), mock.patch.object(config, "VENDORS", vendors):
                self.assertEqual(self.add({"roles": [role]}, {"exe": "C:/codex/codex.exe"})[0], want)

    def test_the_owner_is_the_one_on_the_new_seat_s_arc(self):
        """orch2 on PROJECT_B runs Sonnet, so a REV there takes another base; the room arc's REV still pairs with oc."""
        arcid.create("PROJECT_B", "Project B")
        self.seats.apply("jake", "add", {"name": "orch2", "vendor": "claude", "roles": ["OC"], "arc": "PROJECT_B",
                                         "models": self.SONNET})
        vendor, models = self.add({"roles": ["REV"], "arc": "PROJECT_B"}, {})
        self.assertEqual(vendor, "claude")
        self.assertNotEqual(roomconfig.models.base_of("claude", models["claude"]), roomconfig.models.base_of("claude", "claude-sonnet-5-5"))
        self.assertEqual(self.add({"roles": ["REV"]}, {}), ("claude", self.SONNET))


class SeatForm(unittest.TestCase):
    def test_the_roster_seat_form_reads_the_rooms_roles_and_vendors(self):
        """cc7#1: roster.js keeps no role or vendor list of its own; /api/state's config serves both."""
        s = roomconfig.parse(TOML).summary()
        self.assertEqual((s["role_keys"], list(s["catalog"])), (list(roomconfig.ROLES), list(roomconfig.models.vendors())))
        js = (pathlib.Path(__file__).resolve().parents[2] / "web" / "panels" / "roster.js").read_text(encoding="utf-8")
        for part in ("cfg?.role_keys", "cfg?.catalog", "Object.keys(catalog)", "cfg?.role_models", "cfg?.role_seats",
                     "Role default", "fillSeatForm(s.config)", "if (!vendorPicked) roleVendor();",
                     "vendorPicked = false; roleVendor();"):
            self.assertIn(part, js)
        for gone in ('value="codex"', "ROLES"):
            self.assertNotIn(gone, js)


class FirstOcVendor(Base):
    def test_vacant_first_oc_can_choose_codex_before_ignition(self):
        self.occ.seating = Seating(self.tmp / "seating.json", chairs=("oc",))
        out = self.seats.apply("jake", "vendor", {"name": "oc", "vendor": "codex",
                                                  "models": {"codex": "gpt-6-sol"}})
        self.assertEqual((out["chair"]["vendor"], roomconfig.current().chairs["oc"].vendor), ("codex", "codex"))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["chairs"]["oc"]["models"],
                         {"codex": "gpt-6-sol"})
        self.occ.busy["oc"] = ["a spawn is in flight"]
        self.refused("jake", "vendor", {"name": "oc", "vendor": "claude"}, 409, "observed generation")
        self.assertEqual(self.occ.recovered, [], "an unnamed generation releases nothing")


class OcVendorInPlace(Base):
    """oc#246 (REV room:276742, 276804): a dead or vacant OC changes vendor in place, id `oc` kept. Order: prevalidate, prove
    and release the dead occupant on the old adapter, release kept panes, vacancy, durable fresh-required mark, then
    persist, publish and swap. Any refusal before the publish leaves the registry on the old vendor."""

    def setUp(self):
        super().setUp()
        self.occ.seating = Seating(self.tmp / "seating.json", chairs=("oc",))
        self.occ.seating.update("oc", generation=2, session_id="claude-session")        # an ignited OC, now dead
        self.occ.busy["oc"] = ["it has a current occupant", "a credential of it is live"]

    def vendor_now(self):
        return roomconfig.current().chairs["oc"].vendor

    def swap(self, **extra):
        return self.seats.apply("jake", "vendor", {"name": "oc", "vendor": "codex", "models": {"codex": "gpt-6-sol"},
                                                    "generation": 2, **extra})

    def test_a_dead_oc_is_released_then_swapped_and_marked_fresh_required(self):
        out = self.swap()
        self.assertEqual((self.occ.recovered, self.occ.released, self.vendor_now()), ([("oc", 2)], ["oc"], "codex"))
        self.assertEqual(out["chair"]["stream"], False)
        self.assertTrue(self.occ.seating.last("oc")["fresh_required"])
        self.assertEqual(self.occ.seating.last("oc")["session_id"], "claude-session", "the old session stays history")
        self.assertEqual(self.dropped, ["oc"])

    def test_a_codex_vendor_swap_names_the_old_thread_for_archive(self):
        self.swap()
        self.occ.seating.update("oc", session_id="codex-old", fresh_required=False)
        archived = []
        self.occ.archive_terminal = lambda chair, tid, later=True: archived.append((chair, tid, later))
        self.seats.apply("jake", "vendor", {"name": "oc", "vendor": "claude", "generation": 2})
        self.assertEqual(archived, [("oc", "codex-old", False)])

    def test_an_already_vacant_ignited_oc_swaps_without_a_generation(self):
        self.occ.busy.clear()
        self.seats.apply("jake", "vendor", {"name": "oc", "vendor": "codex"})
        self.assertEqual((self.occ.recovered, self.vendor_now()), ([], "codex"))
        self.assertTrue(self.occ.seating.last("oc")["fresh_required"])

    def test_a_seat_never_ignited_needs_no_mark_and_makes_no_row(self):
        self.occ.seating, self.occ.busy = Seating(self.tmp / "none.json", chairs=("oc",)), {}
        self.seats.apply("jake", "vendor", {"name": "oc", "vendor": "codex"})
        self.assertIsNone(self.occ.seating.last("oc"))

    def test_oc264_a_registry_write_failure_after_the_stop_does_not_claim_nothing_changed(self):
        def boom(path, chairs):
            raise OSError("disk")
        self.addCleanup(setattr, seatreg, "_save", seatreg._save)
        seatreg._save = boom
        with self.assertRaises(seatreg.SeatError) as cm:
            self.swap()
        self.assertNotIn("nothing changed", cm.exception.detail)
        self.assertIn("fresh start", cm.exception.detail)
        self.assertEqual(self.vendor_now(), "claude")

    def test_a_live_occupant_is_refused_and_nothing_changes(self):
        self.occ.refuse_recover = "oc generation 2 is alive"
        self.refused("jake", "vendor", {"name": "oc", "vendor": "codex", "generation": 2}, 409, "is alive")
        self.assertEqual((self.vendor_now(), self.occ.released, self.dropped), ("claude", [], []))
        self.assertNotIn("fresh_required", self.occ.seating.last("oc"))

    def test_a_refused_kept_pane_release_stops_before_any_swap(self):
        self.occ.kept = "its kept pane, generation 1, was not stopped"
        self.refused("jake", "vendor", {"name": "oc", "vendor": "codex", "generation": 2}, 409, "kept pane")
        self.assertEqual((self.vendor_now(), self.dropped), ("claude", []))
        self.assertNotIn("fresh_required", self.occ.seating.last("oc"))

    def test_a_vendor_or_model_the_catalog_refuses_is_refused_before_anything_is_released(self):
        self.refused("jake", "vendor", {"name": "oc", "vendor": "codex", "models": {"codex": "no-such-model"},
                                         "generation": 2}, 400, "model")
        self.assertEqual((self.occ.recovered, self.occ.released), ([], []))

    def test_the_same_vendor_is_refused_and_points_at_start_fresh(self):
        self.refused("jake", "vendor", {"name": "oc", "vendor": "claude", "generation": 2}, 409, "Start fresh")
        self.assertEqual(self.occ.recovered, [])

    def test_a_vendor_adapter_that_cannot_be_built_leaves_the_seat_vacant_on_the_old_vendor(self):
        def broken(name, chair):
            raise RuntimeError("no binary")
        self.seats = self.make(make_adapter=broken)
        self.refused("jake", "vendor", {"name": "oc", "vendor": "codex", "generation": 2}, 500, "old vendor")
        self.assertEqual(self.vendor_now(), "claude")

    def test_another_seat_cannot_take_the_vendor_op(self):
        self.refused("oc", "vendor", {"name": "oc", "vendor": "codex"}, 403, "own seat")


class SeatVendorAndDecorrelation(Base):
    """orch#221 / P23-205: any seat's vendor changes while it is vacant, and a change that CREATES a same-vendor REV/OC pair is
    The owner's alone (revw 728268, orch 728279)."""
    SONNET = {"claude": "claude-sonnet-5-5"}

    def setUp(self):
        super().setUp()
        self.occ.seating = Seating(self.tmp / "seating.json", chairs=("oc", "cc1", "cxc2"))

    def vendor_of(self, name):
        return roomconfig.current().chairs[name].vendor

    def test_a_vacant_non_oc_seat_changes_vendor_and_starts_fresh(self):
        self.occ.seating.update("cc1", generation=1, session_id="claude-session")
        out = self.seats.apply("oc", "vendor", {"name": "cc1", "vendor": "codex"})
        self.assertEqual((out["seat"], out["chair"]["vendor"], self.vendor_of("cc1")), ("cc1", "codex", "codex"))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["chairs"]["cc1"]["vendor"], "codex")
        self.assertTrue(self.occ.seating.last("cc1")["fresh_required"])
        self.assertEqual((self.occ.released, self.dropped), (["cc1"], ["cc1"]))

    def test_leaving_codex_drops_the_candidate_exe_and_keeps_no_remote_control(self):
        cfg = roomconfig.current()
        row = dict(roomconfig.chair_row(cfg.chairs["cxc2"]), exe="codex-0.1.2-abcdef12")
        self.assertEqual(roomconfig.parse_chair("cxc2", row).exe, "codex-0.1.2-abcdef12")
        chairs = {**cfg.chairs, "cxc2": roomconfig.parse_chair("cxc2", row)}
        roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))
        out = self.seats.apply("jake", "vendor", {"name": "cxc2", "vendor": "claude", "models": self.SONNET})
        self.assertNotIn("exe", out["chair"])
        self.assertFalse(out["chair"]["remote_control"], "REV has no remote_control_default")

    def test_remote_control_is_seeded_from_the_role_default_only_by_the_owners_vendor_change(self):
        """qca 729767 F1: an OC's vendor hops never re-enable the owner's Remote Control; the owner's own return seeds the role default."""
        rc = lambda: roomconfig.current().chairs["cc1"].remote_control
        self.seats.apply("jake", "remote_control", {"name": "cc1", "remote_control": True})
        self.seats.apply("oc", "vendor", {"name": "cc1", "vendor": "codex"})
        self.assertFalse(rc(), "a Codex seat has no Remote Control")
        self.seats.apply("oc", "vendor", {"name": "cc1", "vendor": "claude"})
        self.assertFalse(rc(), "an OC's return to Claude keeps the old flag, off")
        self.seats.apply("jake", "vendor", {"name": "cc1", "vendor": "codex"})
        self.seats.apply("jake", "vendor", {"name": "cc1", "vendor": "claude"})
        self.assertTrue(rc(), "The owner's return seeds DESK's role default")

    def test_an_occupied_seat_is_refused_by_name_and_nothing_changes(self):
        self.occ.busy["cc1"] = ["it has a current occupant"]
        self.refused("jake", "vendor", {"name": "cc1", "vendor": "codex"}, 409, "not vacant")
        self.assertEqual((self.vendor_of("cc1"), self.occ.released, self.dropped), ("claude", [], []))

    def test_an_unknown_key_is_refused_by_name(self):
        self.refused("jake", "vendor", {"name": "cc1", "vendor": "codex", "model": "x"}, 400, "does not take")

    def test_a_non_the_owner_vendor_change_creating_a_same_vendor_rev_oc_pair_is_refused_before_anything_moves(self):
        self.refused("oc", "vendor", {"name": "cxc2", "vendor": "claude", "models": self.SONNET}, 409, "cross-model")
        self.assertEqual((self.vendor_of("cxc2"), self.occ.released, self.dropped), ("codex", [], []))

    def test_a_non_the_owner_add_of_a_same_vendor_rev_is_refused(self):
        self.refused("oc", "add", {"vendor": "claude", "roles": ["REV"], "models": self.SONNET}, 409, "cross-model")
        self.assertEqual(self.on_disk(), {"oc", "cc1", "occ", "cxc2"})

    def test_a_non_the_owner_role_gain_of_rev_on_the_ocs_vendor_is_refused(self):
        self.seats.apply("jake", "models", {"name": "cc1", "models": self.SONNET})
        self.refused("oc", "roles", {"name": "cc1", "roles": ["ENG", "DESK", "REV"]}, 409, "cross-model")
        self.assertEqual(roomconfig.current().chairs["cc1"].roles, ("ENG", "DESK"))

    def test_limited_review_refuses_a_same_base_pair_even_for_the_owner_and_covers_model_changes(self):
        """P49-8 (REV 1067217, the owner 1067024): with no default Codex build pinned, a REV on the OC's underlying model is refused for every
        caller, through a vendor change and through a models change of either seat. One base means one model, whatever the window."""
        with mock.patch.object(config, "CODEX_PIN", {}):
            same = {"name": "cxc2", "vendor": "claude", "models": {"claude": "claude-opus-5-5"}}       # the OC runs opus-5-5[1m]: the same base
            self.refused("jake", "vendor", same, 409, "different underlying model")
            self.assertEqual(self.vendor_of("cxc2"), "codex")
            self.seats.apply("jake", "vendor", {"name": "cxc2", "vendor": "claude", "models": self.SONNET})
            self.refused("jake", "models", {"name": "cxc2", "models": {"claude": "claude-opus-5-5[1m]"}}, 409, "different underlying model")
            self.refused("jake", "models", {"name": "oc", "models": self.SONNET}, 409, "different underlying model")
            self.assertEqual(roomconfig.current().chairs["cxc2"].models, self.SONNET)

    def test_full_review_mode_still_lets_the_owner_create_the_pair_and_a_model_change_is_not_blocked(self):
        self.seats.apply("jake", "vendor", {"name": "cxc2", "vendor": "claude", "models": {"claude": "claude-opus-5-5[1m]"}})       # the OC's own base
        self.seats.apply("jake", "models", {"name": "cxc2", "models": self.SONNET})
        self.assertEqual(roomconfig.current().chairs["cxc2"].models, self.SONNET)

    def test_the_roster_picker_posts_vendor_or_models_and_checks_the_stored_row(self):
        js = (pathlib.Path(__file__).resolve().parents[2] / "web" / "panels" / "roster.js").read_text(encoding="utf-8")
        for part in ('r.role === "OC"', "data-pick-open", "data-pick-set", '{op: "vendor", name: chair, vendor, models',
                     '{op: "models", name: chair, models}', "now?.vendor !== vendor", "the room said OK, but its state reads",
                     "stop the seat to change its vendor", "data-pick-pending", "next spawn: ${esc(conf.vendor)}",
                     "conf.vendor !== r.vendor || (want && r.model && want !== r.model)"):
            self.assertIn(part, js)

    def test_the_owner_may_create_the_pair_and_an_unrelated_change_does_not_reblock_it(self):
        self.seats.apply("jake", "vendor", {"name": "cxc2", "vendor": "claude", "models": self.SONNET})
        self.assertEqual(self.vendor_of("cxc2"), "claude")
        out = self.seats.apply("oc", "add", {"vendor": "claude", "roles": ["ENG"]})
        self.assertIn(out["seat"], roomconfig.current().chairs)


class Limits(Base):
    """oc#182 (note room:131904, oc room:131965, 132035): each role's lifecycle limits are live room state beside the
    registry, seeded from config once, set by the owner alone, checked whole, audited, and a chair takes the lowest of its
    roles'. A hard stop over a model's ceiling is named, never a boot stop; a live edit or seat change that makes one is
    refused."""

    def limits_file(self):
        return json.loads((self.path.parent / "role_limits.json").read_text(encoding="utf-8"))["roles"]

    def set(self, role, seam, handoff, hard, by=seatreg.JAKE):
        return self.seats.set_limits(by, role, {"seam": seam, "handoff": handoff, "hard": hard})

    def test_boot_seeds_the_defaults_once_and_keeps_the_owners_numbers(self):
        self.assertIn("role limits", self.note)
        self.assertEqual(self.limits_file(), roomconfig.default_limits())
        self.set("ENG", 100_000, 200_000, 300_000)
        cfg, note = seatreg.boot(self.toml, self.path)
        self.assertNotIn("role limits", note)
        self.assertEqual(cfg.role_limits["ENG"], {"seam": 100_000, "handoff": 200_000, "hard": 300_000})

    def test_a_limits_file_that_will_not_read_stops_the_boot(self):
        (self.path.parent / "role_limits.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(roomconfig.RoomConfigError) as cm:
            seatreg.boot(self.toml, self.path)
        self.assertIn("will not read", str(cm.exception))

    def test_a_saved_qc_row_carries_over_to_qca_and_the_file_converges(self):
        """oc#185: The owner's saved QC numbers must not be orphaned, and a QC key must not stop the boot."""
        mine = {"seam": 111_000, "handoff": 222_000, "hard": 333_000}
        path = self.path.parent / "role_limits.json"
        path.write_text(json.dumps({"roles": {"QC": mine}}), encoding="utf-8")
        cfg, _ = seatreg.boot(self.toml, self.path)
        roomconfig.freeze(cfg)
        self.assertEqual((cfg.role_limits["QCA"], "QC" in cfg.role_limits), (mine, False))
        self.assertEqual(cfg.limits_of("occ"), mine)                       # occ holds QC in this rig: it takes QCA's
        self.assertEqual((self.limits_file()["QCA"], "QC" in self.limits_file()), (mine, False))

    def test_the_owner_sets_a_role_live_and_the_change_is_audited_with_old_and_new(self):
        echo = self.set("ENG", 100_000, 200_000, 300_000)
        new = {"seam": 100_000, "handoff": 200_000, "hard": 300_000}
        self.assertEqual((echo["old"], echo["new"]), (roomconfig.default_limits()["ENG"], new))
        self.assertEqual(self.limits_file()["ENG"], new)
        self.assertEqual(roomconfig.current().limits_of("occ"), roomconfig.default_limits()["QCA"])
        to, body, meta = self.rows[-1]
        self.assertEqual((meta["event"], meta["old"]["hard"], meta["new"]["hard"]), ("role_limits", 550_000, 300_000))
        self.assertIn("hard stop 300k (was 350k, 450k, 550k)", body)

    def test_a_multi_role_chair_takes_the_lowest_of_each(self):
        self.set("DESK", 100_000, 200_000, 300_000)
        self.set("ENG", 150_000, 180_000, 400_000)
        self.assertEqual(roomconfig.current().limits_of("cc1"), {"seam": 100_000, "handoff": 180_000, "hard": 300_000})

    def test_only_the_owner_sets_limits_and_a_bad_set_changes_nothing(self):
        with self.assertRaises(seatreg.SeatError) as cm:
            self.set("ENG", 1, 2, 3, by="oc")
        self.assertEqual(cm.exception.status, 403)
        for req in ({"seam": 3, "handoff": 2, "hard": 4}, {"seam": 1, "handoff": 2, "hard": 3.5},
                    {"seam": 1, "handoff": 2}, {"seam": 1, "handoff": 2, "hard": 3, "turn": 40}, {"seam": 0, "handoff": 2, "hard": 3}):
            with self.subTest(req=req):
                with self.assertRaises(seatreg.SeatError) as cm:
                    self.seats.set_limits(seatreg.JAKE, "ENG", req)
                self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(seatreg.SeatError):
            self.set("PM", 1, 2, 3)
        self.assertEqual(self.limits_file(), roomconfig.default_limits())

    def test_a_hard_stop_over_a_models_ceiling_is_named_at_boot_and_refused_live(self):
        """claude-opus-5-5 is a 200k model: its ceiling is 180k, under every default hard stop."""
        small = roomconfig.parse(TOML + '[chairs.cc7]\nvendor = "claude"\nroles = ["ENG"]\n'
                                        'models = {claude = "claude-opus-5-5"}\n')
        path = self.tmp / "b" / "seats.json"
        cfg, _ = seatreg.boot(small, path)                              # never a boot stop
        self.assertEqual(len(cfg.limit_errors()), 1)
        self.assertIn("cc7 (ENG): hard stop 550k is at or above claude-opus-5-5's ceiling 180k", cfg.limit_errors()[0])
        roomconfig.freeze(cfg)
        seats = self.make(path=path)
        with self.assertRaises(seatreg.SeatError) as cm:
            seats.set_limits(seatreg.JAKE, "ENG", {"seam": 100_000, "handoff": 150_000, "hard": 190_000})
        self.assertIn("cc7", cm.exception.detail)
        seats.set_limits(seatreg.JAKE, "ENG", {"seam": 100_000, "handoff": 150_000, "hard": 170_000})
        self.assertEqual((roomconfig.current().limit_errors(), self.errs["role_limits"]), ([], None))

    def test_a_seat_change_that_puts_a_chair_over_its_ceiling_is_refused(self):
        self.refused(seatreg.JAKE, "models", {"name": "cc1", "models": {"claude": "claude-opus-5-5"}}, 400, "ceiling")
        self.seats.apply(seatreg.JAKE, "remote_control", {"name": "cc1", "remote_control": True})   # moves no limit

    def test_the_cockpit_route_is_the_owner_and_names_what_it_takes(self):
        store, log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(log.close)
        room = mcp.Room(store, log, "T_arc")
        room.seats = self.seats
        srv = make_server(store, "tok", port=0, room=room)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        srv.origin = url
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def post(body, origin=True):
            req = urllib.request.Request(url + "/api/roles/limits", method="POST", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "X-Room-Token": "tok",
                                                  **({"Origin": url} if origin else {})})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        body = {"role": "OC", "seam": 250_000, "handoff": 350_000, "hard": 450_000}
        self.assertEqual(post(body, origin=False)[0], 403)
        self.assertEqual(post(dict(body, turn=40))[0], 400)
        for field in ("name", "title", "purpose", "skill", "permissions", "aliases", "order", "behaviors"):
            with self.subTest(field=field):
                status, out = post({**body, field: "changed"})
                self.assertEqual(status, 400)
                self.assertIn(field, out["detail"])
                self.assertIn("roles.toml", out["detail"])
        status, out = post(body)
        self.assertEqual((status, out["by"], out["new"]["hard"]), (200, "jake", 450_000))
        self.assertEqual(roomconfig.current().summary()["role_limits"]["OC"]["hard"], 450_000)


class LockOrder(Base):
    """oc#264 f-r (seatreg F1): the promotion holds the chair's lock and takes the registry's in publish_target, so apply takes
    the chair's lock FIRST. Before, apply held the registry lock while it waited for the chair's: a models/mods/mail change
    on the OC during an activation held publish_target out for its whole wait, and the promotion failed."""

    def test_a_change_waiting_on_the_chair_lock_does_not_hold_the_registry_lock(self):
        locks = {}
        self.occ.chair_lock = lambda name: locks.setdefault(name, threading.RLock())
        done = threading.Event()
        holder = threading.Event()

        def promotion():            # what _activate_locked is: the chair's lock held while the registry is published
            with locks.setdefault("cc1", threading.RLock()):
                holder.set()
                done.wait(10)
        t = threading.Thread(target=promotion)
        t.start()
        holder.wait(5)
        change = threading.Thread(target=lambda: self.seats.apply("jake", "mods", {"name": "cc1", "mods": True}))
        change.start()
        change.join(0.3)
        try:
            self.assertTrue(change.is_alive(), "the change should be waiting on the chair lock")
            self.assertTrue(self.seats._lock.acquire(blocking=False), "the waiting change holds the registry lock")
            self.seats._lock.release()
        finally:
            done.set()
            t.join(5)
            change.join(5)
        self.assertFalse(change.is_alive())

    def test_publish_target_names_a_failed_candidate_when_the_registry_stays_busy(self):
        self.seats._lock.acquire()
        self.addCleanup(self.seats._lock.release)
        real = self.seats._lock

        class Short:                # the 30 s wait, shortened for the test
            def acquire(self, timeout=None):
                return real.acquire(timeout=0.05)

            def release(self):
                real.release()
        self.seats._lock = Short()
        self.addCleanup(setattr, self.seats, "_lock", real)
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.publish_target("cc1", roomconfig.current().chairs["cc1"])
        self.assertEqual(cm.exception.status, 503)
        self.assertIn("candidate is stopped", cm.exception.detail)
        self.assertNotIn("retried", cm.exception.detail)

class Names(Base):
    """oc#200: a seat's name is its label, `<first role>_<cc|cx>[n]`; its first role is in the name and cannot change."""

    @staticmethod
    def seat(name, vendor="claude", roles=("ENG",)):
        return {"name": name, "vendor": vendor, "roles": list(roles)}

    def test_a_name_must_be_the_label_of_its_first_role_and_vendor_and_say_so(self):
        for name, vendor, roles in (("cc9", "claude", ["ENG"]), ("eng_cc", "claude", ["ENG"]), ("desk", "claude", ["ENG"]),
                                    ("eng_cx1", "claude", ["ENG"]), ("rev_cc1", "codex", ["REV"]), ("eng_cc01", "claude", ["ENG"]),
                                    ("x_cc1", "claude", ["ENG"]), ("eng_cc1x", "claude", ["ENG"]), ("rev_cx", "codex", [])):
            with self.subTest(name=name):
                self.refused("jake", "add", self.seat(name, vendor, roles), 400, "primary role stem")
                self.assertNotIn(name, roomconfig.current().chairs)
        for name, vendor, roles in (("engi3", "claude", ["ENG"]), ("vali", "claude", ["VAL"]), ("revw", "codex", ["REV"]),
                                    ("qc_a2", "codex", ["QCA", "ENG"])):
            with self.subTest(name=name):
                out = self.seats.apply("jake", "add", self.seat(name, vendor, roles))
                tag = roomconfig.VENDOR_TAGS[vendor].upper()
                self.assertEqual((out["seat"], roomconfig.id_label(name)), (name, f"{name.upper()} [{tag}]"))

    def test_an_alias_at_add_is_stored_as_its_canonical_role(self):
        self.seats.apply("jake", "add", self.seat("qc_a3", "codex", ["qc_a"]))
        self.assertEqual(roomconfig.current().roles_of("qc_a3"), ("QCA",))
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["chairs"]["qc_a3"]["roles"], ["QCA"])

    def test_the_first_role_cannot_change_but_the_ones_after_it_can(self):
        self.refused("jake", "roles", {"name": "cc1", "roles": ["DESK", "ENG"]}, 400, "first role")
        self.refused("jake", "roles", {"name": "cc1", "roles": []}, 400, "first role")
        self.assertEqual(roomconfig.current().roles_of("cc1"), ("ENG", "DESK"))
        self.seats.apply("jake", "roles", {"name": "cc1", "roles": ["ENG"]})
        self.assertEqual(roomconfig.current().roles_of("cc1"), ("ENG",))

    def test_removing_a_seat_drops_it_from_the_huddle_and_clears_a_stale_credential_first(self):
        self.seats.apply("jake", "add", self.seat("engi3"))
        path = self.path.parent / "huddle.json"
        jsonstore.write_atomic(path, {"A_arc": {"members": ["engi3", "oc"]}, "B_arc": {"members": ["oc"]}})
        self.seats.apply("jake", "remove", {"name": "engi3"})
        self.assertEqual(jsonstore.load(path), {"A_arc": {"members": ["oc"]}, "B_arc": {"members": ["oc"]}})
        self.assertEqual(self.occ.revoked, ["engi3"], "revoke_stale runs before the vacancy check")


class ArcScope(Base):
    """R26b: an OC manages only its own arc's seats. orch2 is the OC of PROJECT_B; oc, cc1 and cxc2 sit on the room's arc."""

    def setUp(self):
        super().setUp()
        repo = self.tmp / "project_b"
        repo.mkdir()
        arcid.create("PROJECT_B", "Project B", repo_root=str(repo))
        self.seats.apply("jake", "add", {"name": "orch2", "vendor": "claude", "roles": ["OC"], "arc": "PROJECT_B"})
        self.seats.apply("jake", "add", {"name": "engi2", "vendor": "claude", "roles": ["ENG"], "arc": "PROJECT_B"})
        self.seats.origin = "http://127.0.0.1:9876"
        self.before = self.on_disk()

    def test_a_foreign_arc_oc_is_refused_on_every_seat_op_and_nothing_changes(self):
        for op, req in (("remove", {"name": "cc1"}), ("roles", {"name": "cc1", "roles": ["ENG"]}),
                        ("mods", {"name": "cc1", "mods": True}),
                        ("add", {"name": "engi4", "vendor": "claude", "roles": ["ENG"]})):      # an add lands on the room's arc
            with self.subTest(op=op):
                self.refused("orch2", op, req, 403, "manages seats on PROJECT_B only")
        for op, extra in (("start", {}), ("stop", {"generation": 1}), ("recover", {"generation": 1, "action": "fresh"}),
                          ("cancel_handoff", {})):
            with self.subTest(op=op), self.assertRaisesRegex(seatreg.SeatError, "manages seats on PROJECT_B only"):
                self.seats.lifecycle("orch2", op, {"name": "cc1", **extra})
        with self.assertRaisesRegex(seatreg.SeatError, "manages seats on PROJECT_B only"):      # second_read's call: the room's reviewer
            self.seats.lifecycle("orch2", "start", {"name": "cxc2"})
        self.assertEqual(self.on_disk(), self.before)
        self.assertEqual((self.occ.recovered, self.occ.released, self.dropped), ([], [], []))

    def test_the_same_arc_oc_is_unchanged_and_so_is_the_room_arc_oc(self):
        self.seats.apply("orch2", "mods", {"name": "engi2", "mods": True})
        self.seats.apply("oc", "mods", {"name": "cc1", "mods": True})
        self.seats.apply("orch2", "add", {"name": "engi3", "vendor": "claude", "roles": ["ENG"], "arc": "PROJECT_B"})
        self.assertIn("engi3", self.on_disk())
        self.refused("oc", "mods", {"name": "engi2", "mods": True}, 403, "manages seats on ")

    def test_a_missing_actor_or_target_arc_fails_closed_and_the_owner_is_not_scoped(self):
        cfg = roomconfig.current()
        with self.assertRaisesRegex(seatreg.SeatError, "no known arc"):
            seatreg._authorize("oc", "cc1", ("ENG",), cfg, "mods", target_arc=None)
        with self.assertRaises(seatreg.SeatError):
            seatreg._authorize("ghost", "cc1", ("ENG",), cfg, "mods", target_arc=config.ROOM_ARC)
        seatreg._authorize(seatreg.JAKE, "cc1", ("ENG",), cfg, "mods", target_arc=None)

    def test_a_relay_name_is_the_room_arcs_so_a_foreign_oc_cannot_hide_it(self):
        self.refused("orch2", "remove", {"name": "someone"}, 403, "manages seats on PROJECT_B only")

    def test_recover_rechecks_scope_under_the_lock_through_both_steps(self):
        seen = []

        class RecoverOcc(Occ):
            def recover(self_, name, generation, action, origin, by="jake", guard=None):
                seen.append(("first", by))
                guard()                                           # step one: the release
                cfg = roomconfig.current()                        # the actor is re-arced before the start step
                moved = dict(cfg.chairs, oc=dataclasses.replace(cfg.chairs["oc"], arc="PROJECT_B"))
                roomconfig.freeze(dataclasses.replace(cfg, chairs=moved))
                with self.assertRaisesRegex(seatreg.SeatError, "manages seats on PROJECT_B only"):
                    guard()                                       # step two: the start
                seen.append(("second", "refused"))
                return {"generation": 2}

        self.seats.occupancy = RecoverOcc()
        self.seats.lifecycle("oc", "recover", {"name": "cc1", "generation": 1, "action": "fresh"})
        self.assertEqual(seen, [("first", "oc"), ("second", "refused")])


class StewardAuthority(Base):
    """P37-19: the Steward's principal changes the vendor or models of a seat holding OC/DESK/VAL on this arc, and nothing else; its
    picks are held to the REV/OC cross-model rule at submission and at promotion, which the owner's cockpit pick is not. The fixture's REV
    (cxc2) is codex and its OC claude, so a codex OC would make a pair."""

    def setUp(self):
        super().setUp()
        self.occ.seating = Seating(self.tmp / "seating.json", chairs=())       # a vendor op reads the seat's saved row

    def codex_oc(self):
        return dataclasses.replace(roomconfig.current().chairs["oc"], vendor="codex")

    def test_the_steward_may_do_the_vendor_and_models_ops_on_a_steward_role_seat_and_no_other_op(self):
        cfg = roomconfig.current()
        for op in ("add", "remove", "restore", "roles", "permission", "remote_control", "mods", "mail", "stream"):
            with self.subTest(op=op), self.assertRaisesRegex(seatreg.SeatError, "the Steward may start, stop or recover"):
                seatreg._authorize("steward", "cc1", ["DESK"], cfg, op, target_arc=config.ROOM_ARC)
        for op in ("vendor", "start", "stop", "recover"):
            with self.subTest(op=op, arc="other"), self.assertRaisesRegex(seatreg.SeatError, "the Steward may start, stop or recover"):
                seatreg._authorize("steward", "cc1", ["DESK"], cfg, op, target_arc="OTHER_ARC")
        self.refused("steward", "vendor", {"name": "occ", "vendor": "codex"}, 403, "DESK/VAL seat")      # a QC seat is no Steward role
        self.assertEqual(roomconfig.current().chairs["cc1"].vendor, "claude")
        self.seats.apply("steward", "vendor", {"name": "cc1", "vendor": "codex"})
        self.assertEqual(roomconfig.current().chairs["cc1"].vendor, "codex")

    def test_p3721_the_steward_starts_stops_and_recovers_any_managed_seat_and_only_it_may_resume_or_open_a_terminal(self):
        calls = []

        class LifecycleOcc(Occ):
            def spawn(self, name, origin, **kw):
                kw["guard"]()
                calls.append(("start", name, {k: kw[k] for k in ("resume", "terminal") if k in kw}))
                return {"generation": 3}

            def stop(self, name, generation, **kw):
                kw["guard"]()
                calls.append(("stop", name, generation, kw["idle_only"]))
                return {"stopping": generation}

            def recover(self, name, generation, action, origin, by="jake", guard=None):
                guard()
                calls.append(("recover", name, generation, action, by))
                return {"generation": generation + 1}

        self.seats.occupancy = LifecycleOcc()
        self.seats.origin = "http://127.0.0.1:9876"
        for name in ("cxc2", "occ", "cc1"):                                  # a REV, a QC and a DESK seat: not only the OC/DESK/VAL roles
            self.seats.lifecycle("steward", "start", {"name": name})
        self.seats.lifecycle("steward", "start", {"name": "cxc2", "resume": True, "terminal": True})
        self.assertEqual(self.seats.lifecycle("steward", "stop", {"name": "occ", "generation": 4, "force": True})["stopping"], 4)
        self.assertEqual(self.seats.lifecycle("steward", "recover", {"name": "cxc2", "generation": 4, "action": "resume"})["generation"], 5)
        self.assertEqual(calls, [("start", "cxc2", {}), ("start", "occ", {}), ("start", "cc1", {}),
                                 ("start", "cxc2", {"resume": True, "terminal": True}), ("stop", "occ", 4, False),
                                 ("recover", "cxc2", 4, "resume", "steward")])
        with self.assertRaises(seatreg.SeatError) as cm:                     # the OC tool keeps neither option
            self.seats.lifecycle("oc", "start", {"name": "cxc2", "resume": True})
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaisesRegex(seatreg.SeatError, "true or false"):
            self.seats.lifecycle("steward", "start", {"name": "cxc2", "resume": "yes"})
        cfg = roomconfig.current()
        roomconfig.freeze(dataclasses.replace(cfg, chairs={**cfg.chairs, "occ": dataclasses.replace(cfg.chairs["occ"], arc="OTHER_ARC")}))
        with self.assertRaisesRegex(seatreg.SeatError, "the Steward may start, stop or recover"):
            self.seats.lifecycle("steward", "stop", {"name": "occ", "generation": 4})
        self.assertEqual(len(calls), 6, "nothing moved on the refused ones")

    def test_the_steward_is_held_to_the_cross_model_rule_on_a_vendor_op_and_the_owner_is_not(self):
        self.refused("steward", "vendor", {"name": "oc", "vendor": "codex"}, 409, "cross-model")
        self.assertEqual(roomconfig.current().chairs["oc"].vendor, "claude")
        self.seats.apply("jake", "vendor", {"name": "oc", "vendor": "codex"})
        self.assertEqual(roomconfig.current().chairs["oc"].vendor, "codex")

    def test_a_live_oc_target_is_checked_for_the_steward_and_not_for_the_owners_default(self):
        with self.assertRaisesRegex(seatreg.SeatError, "cross-model"):
            self.seats.target_chair("oc", {"vendor": "codex"}, by="steward")
        self.assertEqual(self.seats.target_chair("oc", {"vendor": "codex"}).vendor, "codex")

    def test_a_missing_oc_the_steward_adds_is_checked_for_the_pair(self):
        cfg = roomconfig.current()
        roomconfig.freeze(dataclasses.replace(cfg, chairs={k: v for k, v in cfg.chairs.items() if k != "oc"}))
        with self.assertRaisesRegex(seatreg.SeatError, "cross-model"):
            self.seats.seat_missing("OC", {"roles": ["OC"], "vendor": "codex", "tree": "own"}, "steward")
        self.assertEqual(self.on_disk(), {"oc", "cc1", "occ", "cxc2"}, "nothing was written")

    def test_the_promotion_rechecks_the_pair_unless_the_frozen_target_is_the_owners(self):
        chair = self.codex_oc()
        for by in (None, "steward", "room", "unknown"):
            with self.subTest(by=by), self.assertRaisesRegex(seatreg.SeatError, "cross-model"):
                self.seats.publish_target("oc", chair, True, by)
        self.assertEqual(roomconfig.current().chairs["oc"].vendor, "claude")
        self.seats.publish_target("oc", chair, True, "jake")
        self.assertEqual(roomconfig.current().chairs["oc"].vendor, "codex")

    def test_the_promotion_sees_a_reviewer_that_changed_while_the_target_waited(self):
        cfg = roomconfig.current()
        roomconfig.freeze(dataclasses.replace(cfg, chairs={**cfg.chairs, "cxc2": dataclasses.replace(cfg.chairs["cxc2"], vendor="claude")}))
        self.seats.publish_target("oc", self.codex_oc(), True, "steward")                    # REV is claude now: no pair, so it passes
        self.assertEqual(roomconfig.current().chairs["oc"].vendor, "codex")

    def test_the_rollback_publish_is_never_checked(self):
        self.seats.publish_target("oc", self.codex_oc(), False)
        self.assertEqual(roomconfig.current().chairs["oc"].vendor, "codex")


if __name__ == "__main__":
    unittest.main()
