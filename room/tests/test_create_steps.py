"""P46-1: the step bodies that wrap today's create calls (room/create_steps.py): the registry step's stamp provenance, the check, scaffold,
task and verify steps, and the table.

    python -m unittest room.tests.test_create_steps
"""
import contextlib
import hashlib
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import canon, card_step, config, create_flow, create_steps, guest_step, jsonstore, registry, resolve, room_tasks, roomconfig, roster_seed, scaffold, steward_link, trust_step, worktrees
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule

TOML = pathlib.Path(roomconfig.__file__).parent / "room.toml"

COMPLETE = {"complete": True, "marker": False, "git": True, "stamp": None, "group_ok": True, "foundation": True, "missing": [], "ignore_missing": []}

# A drive path is not absolute on POSIX, so the fixture project dirs are spelled per platform. The POSIX ones are
# realpath'd: the registry demands a canonical absolute path, and /tmp is a link on macOS.
PROJECT = "C:/p/beta" if os.name == "nt" else os.path.realpath("/tmp/p/beta")
PROJECT_B = "C:/p/b" if os.name == "nt" else os.path.realpath("/tmp/p/b")
PROJECT_CODE = "C:/p/code" if os.name == "nt" else os.path.realpath("/tmp/p/code")
SIBLING = PROJECT + "-wt"


def entry(root, room_id="beta"):
    return {"id": room_id, "display_name": "Beta", "project_dir": PROJECT, "arc": room_id, "port": 8792,
            "room_home": str(root / "homes" / room_id), "canon_foundation": None, "hidden": False}


class Base(unittest.TestCase):
    fake_seeds = True                  # P46-3: the registry step writes a roster seed; these tests keep an in-memory one, RosterSeed uses real files

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.store = create_flow.Store(self.root / "creates")
        self.rows = {}
        patcher = mock.patch("room.create_steps.registry.load", side_effect=lambda *path: dict(self.rows))      # registry.get passes load its optional path
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("room.create_steps.registry.homes", side_effect=lambda *path: [])          # P46-7: the marker proof reads the homes; not this machine's registry
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("room.create_steps.room_tasks.launch", return_value={"id": "beta", "launch": "launch requested"})      # no PowerShell, ever
        self.launch = patcher.start()
        self.addCleanup(patcher.stop)
        if self.fake_seeds:
            self.seeds = {}
            for name, fake in (("write", lambda home, chairs, project, cfg: self.seeds.update({str(home): chairs}) or "ab" * 32),
                               ("load", lambda home, project, cfg: self.seeds.get(str(home)) or create_steps.roster_seed.build(project, list(roster_seed.DEFAULT_ROSTER), cfg))):
                patcher = mock.patch.object(create_steps.roster_seed, name, fake)
                patcher.start()
                self.addCleanup(patcher.stop)
            patcher = mock.patch.object(create_steps.jsonstore, "file_sha256", lambda path: "ab" * 32)
            patcher.start()
            self.addCleanup(patcher.stop)

    def flow(self, form=None, names=("check", "scaffold", "registry", "task", "verify")):
        """The default form says scaffold false: the omitted key now builds an absent folder (orch 1005377), and these tests mean "no scaffold"
        on a path that does not exist. A form that names scaffold keeps its own value."""
        return self.bare({"scaffold": False, **(form or {"display_name": "Beta", "project_dir": PROJECT})}, names)

    def bare(self, form, names=("check", "scaffold", "registry", "task", "verify")):
        """A flow over exactly `form`, scaffold key and all (or none)."""
        return create_steps.new_flow(form, self.store, {name: create_steps.STEPS[name] for name in names})

    def states(self, flow):
        return {step["step"]: step["state"] for step in flow.record()["steps"]}


class Stamp(Base):
    def test_the_stamp_round_trips_and_a_missing_or_unreadable_one_reads_as_none(self):
        home = self.root / "stamped"
        self.assertIsNone(create_steps.read_stamp(home))
        create_steps.write_stamp(home, "ab" * 16)
        self.assertEqual(create_steps.read_stamp(home), "ab" * 16)
        (home / create_steps.STAMP).write_text("not json", encoding="utf-8")
        self.assertIsNone(create_steps.read_stamp(home))


class RegistryStep(Base):
    def crashed(self, flow):
        """The registry step died after its intent was persisted: running, an intent, no applied."""
        record = flow.record()
        step = next(s for s in record["steps"] if s["step"] == "registry")
        step.update(state="running", attempt=1, intent={"kwargs": {"display_name": "Beta", "project_dir": PROJECT}})
        for before in record["steps"][:record["steps"].index(step)]:
            before["state"] = "skipped" if before["step"] == "scaffold" else "done"
        self.store.save(record)

    def test_a_create_registers_stamps_and_echoes_only_ids_and_the_port(self):
        flow = self.flow()
        made = entry(self.root)
        with mock.patch("room.create_steps.registry.create", return_value=made) as create:
            record = flow.advance(until="registry")
        create.assert_called_once_with(display_name="Beta", project_dir=PROJECT, notes=[])
        step = next(s for s in record["steps"] if s["step"] == "registry")
        self.assertEqual((step["state"], step["echo"], record["room_id"]), ("done", {"room_id": "beta", "port": 8792, "arc": "beta"}, "beta"))
        self.assertEqual(create_steps.read_stamp(made["room_home"]), flow.create_id)
        marker = pathlib.Path(made["room_home"]) / worktrees.SIBLING_MARKER                    # P46-7: exactly the flag, no path, and it proves the sibling root
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8")), {"sibling": True})
        self.assertEqual(worktrees.root(made["project_dir"], made["room_home"]), resolve.real(SIBLING))
        self.assertIs(step_applied(record)["marked"], True)

    def test_a_marker_that_cannot_be_written_or_proven_is_failed_by_name_and_leaves_none(self):
        """The unmarked room would put its builders back under _scratch/wt (dune lost three builds): never green, the row stays."""
        made = entry(self.root)
        home = pathlib.Path(made["room_home"])
        for label, rows, patch, wanted in (("a write failure", {}, mock.patch.object(create_steps, "write_marker", side_effect=OSError("disk full")), "OSError: disk full"),
                                           ("an overlap with another project", {"x": {"project_dir": SIBLING + "/app"}}, contextlib.nullcontext(),
                                            "overlaps")):
            with self.subTest(label=label), patch:
                self.rows = rows
                flow = self.flow()
                with mock.patch("room.create_steps.registry.create", return_value=made):
                    record = flow.advance(until="registry")
                step = next(s for s in record["steps"] if s["step"] == "registry")
                self.assertEqual(step["state"], "failed")
                self.assertIn("worktrees marker is not proven", step["reason"])
                self.assertIn(wanted, step["reason"])
                self.assertEqual(record["room_id"], "beta")                                    # the row exists; nothing was cleaned up
                self.assertFalse((home / worktrees.SIBLING_MARKER).exists())

    def test_a_resume_with_adopt_that_makes_the_row_itself_is_never_a_foreign_adoption(self):
        """revw 1031397: apply catches a failed stamp or marker write and returns quietly, so on Resume(adopt=True) with no row yet the verdict
        must still refuse: a row this apply made is this create's own, not an unrelated room the owner chose to adopt."""
        made = entry(self.root)
        for label, patches, wanted in (("stamp and marker", (mock.patch.object(create_steps, "write_stamp", side_effect=OSError("disk full")),
                                                             mock.patch.object(create_steps, "write_marker", side_effect=OSError("disk full"))), "stamp was not written"),
                                       ("marker only", (mock.patch.object(create_steps, "write_marker", side_effect=OSError("disk full")),), "worktrees marker is not proven")):
            with self.subTest(label=label), contextlib.ExitStack() as stack:
                self.rows = {}
                flow = self.flow()
                self.crashed(flow)
                for patch in patches:
                    stack.enter_context(patch)
                stack.enter_context(mock.patch("room.create_steps.registry.create", return_value=made))
                record = flow.advance(until="registry", resume=True, adopt=True)
                step = next(s for s in record["steps"] if s["step"] == "registry")
                self.assertEqual(step["state"], "failed")
                self.assertIn(wanted, step["reason"])

    def test_after_a_crash_the_one_row_stamped_for_this_create_is_adopted_and_registry_create_never_runs_again(self):
        flow = self.flow()
        made = entry(self.root)
        self.rows["beta"] = made
        create_steps.write_stamp(made["room_home"], flow.create_id)
        create_steps.write_marker(made["room_home"], made["project_dir"])
        self.crashed(flow)
        with mock.patch("room.create_steps.registry.create") as create:
            record = flow.advance(until="registry")
        create.assert_not_called()
        step = next(s for s in record["steps"] if s["step"] == "registry")
        self.assertEqual((step["state"], step["reason"], record["room_id"]), ("kept", "adopted after an interrupted run", "beta"))

    def test_a_row_for_this_project_with_no_stamp_or_another_creates_stamp_is_failed_never_adopted(self):
        for stamp in (None, "cd" * 16):
            with self.subTest(stamp=stamp):
                flow = self.flow()
                made = entry(self.root)
                self.rows = {"beta": made}
                if stamp:
                    create_steps.write_stamp(made["room_home"], stamp)
                self.crashed(flow)
                with mock.patch("room.create_steps.registry.create") as create:
                    record = flow.advance(until="registry")
                create.assert_not_called()
                step = next(s for s in record["steps"] if s["step"] == "registry")
                self.assertEqual(step["state"], "failed")
                self.assertIn("not provably this create's", step["reason"])

    def test_two_rows_for_one_project_are_ambiguous_even_when_one_is_stamped(self):
        flow = self.flow()
        first, second = entry(self.root, "beta"), entry(self.root, "beta2")
        self.rows = {"beta": first, "beta2": second}
        create_steps.write_stamp(first["room_home"], flow.create_id)
        self.crashed(flow)
        step = next(s for s in flow.advance(until="registry")["steps"] if s["step"] == "registry")
        self.assertEqual(step["state"], "failed")

    def test_no_row_after_a_crash_means_registry_create_runs(self):
        flow = self.flow()
        self.crashed(flow)
        made = entry(self.root)
        with mock.patch("room.create_steps.registry.create", return_value=made) as create:
            record = flow.advance(until="registry")
        create.assert_called_once()
        self.assertEqual(next(s for s in record["steps"] if s["step"] == "registry")["state"], "done")

    def test_a_foreign_row_passes_only_an_explicit_adopt_resume(self):
        flow = self.flow()
        made = entry(self.root)
        self.rows = {"beta": made}
        self.crashed(flow)
        flow.advance(until="registry")
        record = flow.advance(until="registry", resume=True, adopt=True)
        step = next(s for s in record["steps"] if s["step"] == "registry")
        self.assertEqual((step["state"], step["reason"], record["room_id"]), ("kept", "adopted by an explicit Resume", "beta"))
        self.assertIs(step_applied(record)["stamped"], False)         # an adopted unrelated row never claims a stamp it does not have
        self.assertFalse((pathlib.Path(made["room_home"]) / worktrees.SIBLING_MARKER).exists())      # P46-7: and its home is never written, so it is not failed for the marker

    def test_a_row_stamped_for_this_create_is_failed_by_name_unless_its_marker_is_exact_and_proven(self):
        """P46-7: adopted() reads presence AND root(), so a missing, malformed or sibling-overlapping marker never reads as a healthy root."""
        for label, text, rows in (("no marker", None, {}), ("a marker that names a path", '{"sibling": true, "root": "C:/x"}', {}),
                                  ("a flag that is not true", '{"sibling": false}', {}),
                                  ("a sibling over another project", '{"sibling": true}', {"x": {"project_dir": SIBLING + "/app"}})):
            with self.subTest(label=label):
                flow = self.flow()
                made = entry(self.root, "beta")
                self.rows = {"beta": made, **rows}
                create_steps.write_stamp(made["room_home"], flow.create_id)
                marker = pathlib.Path(made["room_home"]) / worktrees.SIBLING_MARKER
                marker.unlink(missing_ok=True)
                if text:
                    marker.write_text(text, encoding="utf-8")
                self.crashed(flow)
                with mock.patch("room.create_steps.registry.create") as create:
                    record = flow.advance(until="registry")
                create.assert_not_called()
                step = next(s for s in record["steps"] if s["step"] == "registry")
                self.assertEqual(step["state"], "failed")
                self.assertIn("worktrees marker is not proven", step["reason"])
                self.assertEqual(marker.read_text(encoding="utf-8") if text else marker.exists(), text or False)      # nothing is rewritten or repaired
                record = flow.advance(until="registry", resume=True, adopt=True)                                     # an explicit adopt skips the marker only for a FOREIGN row
                step = next(s for s in record["steps"] if s["step"] == "registry")
                self.assertEqual(step["state"], "failed")
                self.assertIn("worktrees marker is not proven", step["reason"])

    def test_an_ambiguous_adopt_is_failed_and_pins_nothing_so_a_later_resume_reads_back_again(self):
        flow = self.flow()
        self.rows = {"beta": entry(self.root, "beta"), "beta2": entry(self.root, "beta2")}
        self.crashed(flow)
        record = flow.advance(until="registry", resume=True, adopt=True)
        step = next(s for s in record["steps"] if s["step"] == "registry")
        self.assertEqual((step["state"], step["applied"], record["room_id"]), ("failed", None, None))
        self.rows = {}                                                # the second row is gone: the registry write is reachable again
        with mock.patch("room.create_steps.registry.create", return_value=entry(self.root)) as create:
            record = flow.advance(until="registry", resume=True)
        create.assert_called_once()
        self.assertEqual(next(s for s in record["steps"] if s["step"] == "registry")["state"], "done")


def step_applied(record):
    return next(s for s in record["steps"] if s["step"] == "registry")["applied"]


class RosterSeed(Base):
    """P46-3: the form's roster. A bad one is refused before the row exists; the seed is written beside the stamp and read back; a crash after
    the row exists adopts a seed that is there and equals the roster, and a missing one is named, never green. Real files, no fakes."""
    fake_seeds = False

    def setUp(self):
        super().setUp()
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.load(str(TOML))))
        self.project = self.root / "proj"
        self.project.mkdir()
        self.made = {**entry(self.root), "project_dir": str(self.project)}

    def create(self, **form):
        flow = create_steps.new_flow({"display_name": "Beta", "project_dir": str(self.project), "scaffold": False, **form}, self.store,
                                     {name: create_steps.STEPS[name] for name in ("check", "scaffold", "registry")})
        with mock.patch("room.create_steps.registry.create", return_value=self.made) as made:
            return flow, made, flow.advance(until="registry")

    def seed(self):
        return json.loads((pathlib.Path(self.made["room_home"]) / roster_seed.SEED_FILE).read_text(encoding="utf-8"))["chairs"]

    def test_an_omitted_roster_seeds_the_default_team_and_an_empty_one_the_oc_alone(self):
        flow, _, record = self.create()
        step = next(s for s in record["steps"] if s["step"] == "registry")
        self.assertEqual(step["state"], "done")
        self.assertEqual(list(self.seed()), ["orch", "desk", "revw", "vali", "qc_a"])
        self.assertEqual(step["applied"]["seats"], ["orch", "desk", "revw", "vali", "qc_a"])
        self.assertEqual(step["applied"]["roster_sha"], jsonstore.file_sha256(pathlib.Path(self.made["room_home"]) / roster_seed.SEED_FILE))
        self.assertEqual(step["echo"], {"room_id": "beta", "port": 8792, "arc": "beta"})                       # the echo is unchanged: no seat names, no path
        (pathlib.Path(self.made["room_home"]) / roster_seed.SEED_FILE).unlink()
        _, _, record = self.create(roster=[])
        self.assertEqual(list(self.seed()), ["orch"])

    def test_a_roster_names_its_seats_and_an_eng_is_only_there_on_request(self):
        self.create(roster=["DESK", "ENG", "ENG"])
        self.assertEqual(list(self.seed()), ["orch", "desk", "engi", "engi2"])
        self.assertEqual(self.seed()["desk"]["permissions"], [])                                                  # role defaults only: no grant is written

    def test_a_bad_roster_is_refused_by_name_before_registry_create_runs(self):
        for bad in ("DESK", 5, None, [5], ["OC"], ["STEW"], ["NOPE"], ["ENG"] * 17, ["ENG"] * 150):
            with self.subTest(roster=bad):
                _, made, record = self.create(roster=bad)
                step = next(s for s in record["steps"] if s["step"] == "registry")
                self.assertEqual((step["state"], step["echo"]), ("failed", {"status": 400}))
                self.assertIn("roster", step["reason"])
                made.assert_not_called()

    def intent(self, record):
        return next(s for s in record["steps"] if s["step"] == "registry")["intent"]

    def test_an_ordinary_create_carries_no_oc_vendor_in_its_intent_and_seeds_a_claude_oc(self):
        _, _, record = self.create(roster=[])
        self.assertEqual(set(self.intent(record)), {"kwargs", "roster", "grants"})
        self.assertEqual((self.seed()["orch"]["vendor"], self.seed()["orch"]["remote_control"]), ("claude", True))

    def test_an_ordinary_create_on_a_one_vendor_machine_seeds_its_oc_on_that_vendor_and_both_or_no_key_stays_claude(self):
        """The public distro's vendors setting reaches the OC through the ordinary form too: no oc_vendor in the intent, none sent."""
        for vendors, want in (("codex", ("codex", False)), ("claude", ("claude", True)), ("both", ("claude", True)), (None, ("claude", True))):
            with self.subTest(vendors=vendors), mock.patch.object(config, "VENDORS", vendors):
                self.setUp()
                _, _, record = self.create(roster=[])
                self.assertNotIn("oc_vendor", self.intent(record))
                self.assertEqual((self.seed()["orch"]["vendor"], self.seed()["orch"]["remote_control"]), want)

    def test_oc_vendor_codex_seeds_a_codex_oc_without_remote_control_and_is_kept_in_the_intent(self):
        _, _, record = self.create(roster=[], oc_vendor="codex")
        self.assertEqual(self.intent(record)["oc_vendor"], "codex")
        self.assertEqual((self.seed()["orch"]["vendor"], self.seed()["orch"]["remote_control"]), ("codex", False))
        step = create_steps.STEPS["registry"]
        self.assertEqual(step._seed(self.intent(record), self.made)["seats"], ["orch"])                          # an adopted seed is judged against the same vendor
        self.assertEqual(step._seed({**self.intent(record), "oc_vendor": "claude"}, self.made), {})            # and a seed for the other vendor is not adopted

    def test_oc_model_is_the_orch_rows_own_model_and_a_form_without_it_names_none(self):
        _, _, record = self.create(roster=[], oc_model="claude-sonnet-5-5")
        self.assertEqual((self.seed()["orch"]["models"], self.seed()["orch"]["remote_control"]), ({"claude": "claude-sonnet-5-5"}, False))
        step = create_steps.STEPS["registry"]
        self.assertEqual(step._seed(self.intent(record), self.made)["seats"], ["orch"])
        self.assertEqual(step._seed({**self.intent(record), "oc_model": None}, self.made), {})     # the model is part of what an adopted seed must equal

    def test_a_bad_oc_vendor_is_refused_by_the_first_step_before_anything_is_built(self):
        for bad in (None, "", "Claude", "gemini", 3, ["codex"], True):
            with self.subTest(oc_vendor=bad):
                _, made, record = self.create(oc_vendor=bad)
                step = next(s for s in record["steps"] if s["step"] == "check")
                self.assertEqual((step["state"], step["echo"]), ("failed", {"status": 400}))
                self.assertIn("oc_vendor", step["reason"])
                made.assert_not_called()
                self.assertFalse((pathlib.Path(self.made["room_home"]) / roster_seed.SEED_FILE).exists())

    def test_the_desk_grants_the_form_chose_are_seeded_and_kept_in_the_intent(self):
        for form, held, kept in (({}, [], []), ({"desk_grants": []}, [], []), ({"desk_grants": ["configs", "delete"]}, ["configs", "delete"], ["configs", "delete"]),
                                 ({"desk_grants": ["delete"], "roster": ["DESK", "VAL"]}, ["delete"], ["delete"]), ({"roster": []}, None, [])):
            with self.subTest(form=form):
                path = pathlib.Path(self.made["room_home"]) / roster_seed.SEED_FILE
                if path.exists():
                    path.unlink()
                _, _, record = self.create(**form)
                self.assertEqual(self.intent(record)["grants"], kept)
                if held is not None:
                    self.assertEqual(self.seed()["desk"]["permissions"], held)
                    self.assertTrue(all(row["permissions"] == [] for n, row in self.seed().items() if n != "desk"))

    def test_a_bad_grant_or_a_grant_with_no_desk_is_refused_by_name_before_registry_create_runs(self):
        for form in ({"desk_grants": "delete"}, {"desk_grants": None}, {"desk_grants": ["use_disk"]}, {"desk_grants": ["delete", "delete"]},
                     {"desk_grants": [5]}, {"desk_grants": ["delete"], "roster": ["VAL"]}, {"desk_grants": ["delete"], "roster": []}):
            with self.subTest(form=form):
                _, made, record = self.create(**form)
                step = next(s for s in record["steps"] if s["step"] == "registry")
                self.assertEqual((step["state"], step["echo"]), ("failed", {"status": 400}))
                self.assertIn("desk_grants", step["reason"])
                made.assert_not_called()

    def test_a_resume_and_an_adopt_use_the_intents_grants_not_the_forms(self):
        flow, _, _ = self.create(desk_grants=["configs", "delete"])
        crashed = flow.record()
        step = next(s for s in crashed["steps"] if s["step"] == "registry")
        self.assertEqual(step["intent"]["grants"], ["configs", "delete"])
        step.update(state="running", applied=None)
        self.rows = {"beta": self.made}
        self.store.save(crashed)
        with mock.patch("room.create_steps.registry.create") as again:
            record = flow.advance(until="registry")
        again.assert_not_called()
        step = next(s for s in record["steps"] if s["step"] == "registry")
        self.assertEqual((step["state"], step["applied"]["seats"][0]), ("kept", "orch"))                       # the seed on disk equals what the intent's grants build
        stale = flow.record()
        next(s for s in stale["steps"] if s["step"] == "registry").update(state="running", applied=None, intent={**step["intent"], "grants": []})
        self.store.save(stale)
        step = next(s for s in flow.advance(until="registry")["steps"] if s["step"] == "registry")
        self.assertEqual(step["state"], "failed")                                                              # a seed with grants is not the empty-grants roster
        self.assertIn("roster seed is not there", step["reason"])

    def test_a_seed_that_cannot_be_written_leaves_the_row_and_is_failed_by_name(self):
        with mock.patch("room.create_steps.roster_seed.write", side_effect=OSError("disk full")):
            _, _, record = self.create()
        step = next(s for s in record["steps"] if s["step"] == "registry")
        self.assertEqual(step["state"], "failed")
        self.assertIn("roster seed is not there", step["reason"])
        self.assertIn("OSError: disk full", step["reason"])
        self.assertEqual(record["room_id"], "beta")                                                               # the row exists; nothing was cleaned up

    def test_a_crash_after_the_row_adopts_a_seed_that_is_there_and_names_one_that_is_not(self):
        flow, _, _ = self.create()
        crashed = flow.record()
        step = next(s for s in crashed["steps"] if s["step"] == "registry")
        step.update(state="running", applied=None, intent={"kwargs": {"display_name": "Beta", "project_dir": str(self.project)}, "roster": list(roster_seed.DEFAULT_ROSTER)})
        self.rows = {"beta": self.made}
        self.store.save(crashed)
        with mock.patch("room.create_steps.registry.create") as again:
            record = flow.advance(until="registry")
        again.assert_not_called()
        step = next(s for s in record["steps"] if s["step"] == "registry")
        self.assertEqual((step["state"], step["applied"]["seats"][0]), ("kept", "orch"))
        self.assertTrue(step["applied"]["roster_sha"])
        (pathlib.Path(self.made["room_home"]) / roster_seed.SEED_FILE).unlink()
        crashed = flow.record()
        next(s for s in crashed["steps"] if s["step"] == "registry").update(state="running", applied=None)
        self.store.save(crashed)
        step = next(s for s in flow.advance(until="registry")["steps"] if s["step"] == "registry")
        self.assertEqual(step["state"], "failed")
        self.assertIn("roster seed is not there", step["reason"])


class BootStep(Base):
    """orch#152 as a step: done only when the link reads whole, armed once per process and on a person's Resume."""

    def setUp(self):
        super().setUp()
        self.armed = []
        create_steps.set_boot_arm(lambda: self.armed.append(1) or True)
        self.addCleanup(create_steps.set_boot_arm, None)
        patcher = mock.patch.object(create_steps, "steward_link")
        self.links = patcher.start().Links.return_value
        self.addCleanup(patcher.stop)
        self.files = {}
        for role in ("outbound", "delivery"):                          # each credential pair: the room's copy and the switchboard's, one valid token
            mine, theirs = self.root / f"{role}_room.token", self.root / f"{role}_switchboard.token"
            mine.write_text("a" * 43, encoding="ascii")
            theirs.write_text("a" * 43, encoding="ascii")
            self.files[role] = (mine, theirs)
        patcher = mock.patch.object(create_steps, "credential_pairs", lambda room_id: [(role, *pair) for role, pair in self.files.items()])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.flow_ = self.flow(names=("check", "boot"))
        record = self.flow_.record()
        record["room_id"] = "beta"
        self.store.save(record)

    def boot(self, resume=False):
        return next(s for s in self.flow_.advance(resume=resume)["steps"] if s["step"] == "boot")

    def test_an_armed_watcher_alone_is_not_done_the_link_must_read_whole(self):
        self.links.paired.return_value = False
        step = self.boot()
        self.assertEqual((step["state"], len(self.armed)), ("waiting", 1))
        self.assertIn("not issued yet", step["reason"])
        self.links.paired.return_value = True
        self.assertEqual((self.boot()["state"], len(self.armed)), ("done", 1))     # judged again, never armed again

    def test_a_poll_in_the_same_process_does_not_supersede_its_own_watcher_but_a_resume_arms_once_more(self):
        self.links.paired.return_value = False
        self.boot()
        self.boot()
        self.assertEqual(len(self.armed), 1)
        self.boot(resume=True)                                        # a person asked: it re-arms (the next watch tick applies it)
        self.boot()
        self.assertEqual(len(self.armed), 2)

    def test_a_watcher_armed_by_another_process_is_armed_again_once_here(self):
        self.links.paired.return_value = False
        self.boot()
        record = self.flow_.record()
        next(s for s in record["steps"] if s["step"] == "boot")["applied"]["epoch"] = "another-process"
        self.store.save(record)
        self.boot()
        self.boot()
        self.assertEqual(len(self.armed), 2)

    def test_a_watcher_that_would_not_arm_and_an_unreadable_link_are_waiting_and_named_never_done(self):
        create_steps.set_boot_arm(lambda: False)
        self.links.paired.side_effect = RuntimeError("will not read")
        step = self.boot()
        self.assertEqual(step["state"], "waiting")
        self.assertIn("could not be read (RuntimeError)", step["reason"])
        self.assertNotEqual(create_flow.outcome(self.flow_.record()), "green")

    def test_a_paired_link_over_a_missing_short_or_unequal_credential_pair_stays_waiting_and_names_the_pair(self):
        self.links.paired.return_value = True                          # ensure_fleet can skip a pair and still pair the link
        mine, theirs = self.files["delivery"]
        for damage in ("missing", "short", "unequal"):
            with self.subTest(damage=damage):
                mine.write_text("a" * 43, encoding="ascii")
                theirs.write_text("a" * 43, encoding="ascii")
                if damage == "missing":
                    theirs.unlink()
                elif damage == "short":
                    theirs.write_text("a" * 5, encoding="ascii")
                else:
                    theirs.write_text("b" * 43, encoding="ascii")
                step = self.boot()
                self.assertEqual(step["state"], "waiting")
                self.assertIn("credential pair is not valid and matching: delivery", step["reason"])
        mine.write_text("a" * 43, encoding="ascii")
        theirs.write_text("a" * 43, encoding="ascii")
        self.assertEqual(self.boot()["state"], "done")                 # both pairs valid and the link whole


class OtherSteps(Base):
    def test_check_refuses_a_long_display_name_whenever_the_scaffold_step_will_run_and_not_when_the_form_says_false(self):
        for label, extra in (("true", {"scaffold": True}), ("omitted", {})):
            with self.subTest(label):
                record = self.bare({"display_name": "x" * 41, "project_dir": PROJECT, **extra}).advance()      # revw 1005449 (2): auto mode gets the preflight too
                self.assertEqual((record["steps"][0]["state"], record["steps"][0]["echo"]), ("failed", {"status": 400}))
        record = self.flow({"display_name": "x" * 41, "project_dir": PROJECT}).advance(until="check")           # scaffold false (flow's default)
        self.assertEqual(record["steps"][0]["state"], "done")

    def test_check_refuses_a_scaffold_that_is_not_a_literal_true_or_false_by_name_and_1_and_0_and_null_are_not_booleans(self):
        for value in ("yes", "false", 1, 0, [], {}, None):
            with self.subTest(value=value):
                record = self.bare({"display_name": "B", "project_dir": PROJECT, "scaffold": value}).advance()
                step = record["steps"][0]
                self.assertEqual((step["state"], step["echo"], step["reason"]), ("failed", {"status": 400}, "scaffold must be true or false"))
                self.assertEqual({row["state"] for row in record["steps"][1:]}, {"pending"})          # nothing after it ran

    def test_a_scaffold_false_skips_the_step_and_a_refusal_maps_to_todays_409_text(self):
        record = self.flow({"display_name": "B", "project_dir": PROJECT, "scaffold": False}).advance(until="scaffold")
        self.assertEqual(record["steps"][1]["state"], "skipped")
        err = scaffold.ScaffoldError("git", "git init exited 128", ["check", "files"], ["CLAUDE.md"])
        with mock.patch("room.scaffold.scaffold", side_effect=err):
            step = self.flow({"display_name": "B", "project_dir": PROJECT, "scaffold": True}).advance(until="scaffold")["steps"][1]
        self.assertEqual((step["state"], step["echo"]), ("failed", {"status": 409}))
        for text in ("Failed at git", "check, files", "CLAUDE.md", "no room was registered"):
            self.assertIn(text, step["reason"])

    def test_a_registry_refusal_after_a_scaffold_names_the_folder_and_group_apart(self):
        made = {"group": "beta", "canon_group": "added", "git": "ok", "done": ["check"]}
        flow = self.flow({"display_name": "B", "project_dir": PROJECT, "scaffold": True})
        with mock.patch("room.scaffold.scaffold", return_value=made), mock.patch("room.scaffold_step.observe", return_value=COMPLETE), \
                mock.patch("room.create_steps.registry.create", side_effect=registry.RegistryError("at most 100 rooms")):
            step = flow.advance()["steps"][2]
        self.assertEqual((step["state"], step["echo"]), ("failed", {"status": 409}))
        for text in ("was scaffolded", "canon group 'beta': added", "no room was registered", "at most 100 rooms", "Nothing was cleaned up"):
            self.assertIn(text, step["reason"])

    def test_the_registry_gets_the_scaffolded_projects_foundation_unless_the_form_names_one_and_never_after_a_skip(self):
        made = {"group": "beta", "canon_group": "added", "git": "ok", "done": ["check"], "added": ["CLAUDE.md"]}
        form = {"display_name": "B", "project_dir": PROJECT, "scaffold": True}
        want = os.path.join(PROJECT, "canon", "foundation")
        for extra, expected in (({}, want), ({"canon_foundation": "C:/mine"}, "C:/mine")):
            with self.subTest(form=extra), mock.patch("room.scaffold.scaffold", return_value=made), mock.patch("room.scaffold_step.observe", return_value=COMPLETE), \
                    mock.patch("room.create_steps.registry.create", return_value=entry(self.root)) as create, mock.patch("room.create_steps.room_tasks.ensure_task"):
                self.flow({**form, **extra}).advance(until="registry")
            self.assertEqual(create.call_args.kwargs["canon_foundation"], expected)
        with mock.patch("room.create_steps.registry.create", return_value=entry(self.root)) as create, mock.patch("room.create_steps.room_tasks.ensure_task"):
            self.flow({"display_name": "B", "project_dir": PROJECT}).advance(until="registry")           # scaffold false: the form's own fields only
        self.assertNotIn("canon_foundation", create.call_args.kwargs)

    def test_an_adopted_group_seeds_the_room_id_only_when_it_differs_from_the_folder_and_the_form_gave_no_arc(self):
        """G120: the registry's generated-id base is the adopted group; arc stays None, so registry.create's one-room-per-folder refusal still runs."""
        form = {"display_name": "E", "project_dir": PROJECT_CODE, "scaffold": True}
        for group, extra, base in (("egret", {}, "egret"), ("egret", {"arc": "mine"}, None), ("code", {}, None)):
            made = {"group": group, "canon_group": "present", "git": "kept", "done": ["check"], "added": ["CLAUDE.md"]}
            with self.subTest(group=group, extra=extra), mock.patch("room.scaffold.scaffold", return_value=made), \
                    mock.patch("room.scaffold_step.observe", return_value=COMPLETE), \
                    mock.patch("room.create_steps.registry.create", return_value=entry(self.root)) as create, mock.patch("room.create_steps.room_tasks.ensure_task"):
                self.flow({**form, **extra}).advance(until="registry")
                self.assertEqual(create.call_args.kwargs.get("base"), base)
                self.assertEqual(create.call_args.kwargs.get("arc"), extra.get("arc"))

    def test_verify_names_the_steps_with_no_body_and_the_steps_not_finished_and_is_never_green_with_either(self):
        with mock.patch("room.create_steps.registry.create", return_value=entry(self.root)), \
                mock.patch("room.create_steps.room_tasks.ensure_task"):
            record = self.flow().advance()
        self.assertEqual(create_flow.outcome(record), "waiting")
        reason = record["steps"][-1]["reason"]
        for name in ("git", "boot", "guest", "seats", "remote", "push", "card"):         # this flow's table is five steps, so every other name is missing
            self.assertIn(name, reason)

    def test_the_table_lists_the_steps_in_contract_order_and_a_record_lists_only_steps_with_a_body(self):
        self.assertEqual(list(create_steps.STEPS), [n for n in create_flow.STEP_NAMES if n in create_steps.STEPS])
        self.assertEqual(list(create_steps.STEPS)[-1], "verify")
        self.assertEqual([s["step"] for s in self.flow().record()["steps"]], ["check", "scaffold", "registry", "task", "verify"])

    def test_a_task_waits_and_runs_nothing_when_start_now_is_off(self):
        with mock.patch("room.create_steps.registry.create", return_value=entry(self.root)), \
                mock.patch("room.create_steps.room_tasks.ensure_task") as ensure:
            flow = self.flow({"display_name": "B", "project_dir": PROJECT_B, "start_now": False})
            flow.advance(until="task")
        self.assertEqual((self.states(flow)["task"], ensure.call_count, self.launch.call_count), ("waiting", 0, 0))

    def test_a_task_starts_only_for_a_literal_true_or_no_key_and_any_other_value_pauses_it(self):
        for value in (False, 0, "false", None):
            with self.subTest(start_now=value), mock.patch("room.create_steps.registry.create", return_value=entry(self.root)), \
                    mock.patch("room.create_steps.room_tasks.ensure_task") as ensure:
                flow = self.flow({"display_name": "B", "project_dir": PROJECT_B, "start_now": value})
                flow.advance(until="task")
                self.assertEqual((self.states(flow)["task"], ensure.call_count, self.launch.call_count), ("waiting", 0, 0))
        with mock.patch("room.create_steps.registry.create", return_value=entry(self.root)), \
                mock.patch("room.create_steps.room_tasks.ensure_task") as ensure:
            flow = self.flow({"display_name": "B", "project_dir": PROJECT_B, "start_now": True})
            flow.advance(until="task")
        self.assertEqual((self.states(flow)["task"], ensure.call_count, self.launch.call_count), ("done", 1, 1))

    def task_step(self, flow):
        return next(s for s in flow.record()["steps"] if s["step"] == "task")

    def test_a_task_ensures_then_launches_the_room_the_registry_step_made(self):
        calls = mock.Mock()
        with mock.patch("room.create_steps.registry.create", return_value=entry(self.root)), \
                mock.patch("room.create_steps.room_tasks.ensure_task", calls.ensure):
            self.launch.side_effect = calls.launch
            calls.launch.return_value = {"id": "beta", "launch": "launch requested"}
            flow = self.flow()
            flow.advance(until="task")
        self.assertEqual(calls.mock_calls, [mock.call.ensure("beta"), mock.call.launch("beta")])
        self.assertEqual(self.states(flow)["task"], "done")

    def test_the_three_launch_words_reach_the_echo_and_none_of_them_says_the_daemon_is_up(self):
        for word in ("launch requested", "already running", "in progress"):
            with self.subTest(word=word), mock.patch("room.create_steps.registry.create", return_value=entry(self.root)), \
                    mock.patch("room.create_steps.room_tasks.ensure_task"):
                self.launch.return_value = {"id": "beta", "launch": word}
                flow = self.bare({"scaffold": False, "display_name": "B", "project_dir": PROJECT_B}, names=("check", "scaffold", "registry", "task"))
                flow.advance(until="task")
                step = self.task_step(flow)
                self.assertEqual((step["state"], step["echo"]), ("done", {"task": "ensured", "launch": word}))
                self.assertNotIn("started", step["echo"])
                self.assertNotIn("launched", step["echo"])

    def test_a_failed_launch_fails_the_task_step_by_name_and_a_resume_launches_again(self):
        with mock.patch("room.create_steps.registry.create", return_value=entry(self.root)), \
                mock.patch("room.create_steps.room_tasks.ensure_task") as ensure:
            self.launch.side_effect = room_tasks.RoomTaskError("port 8792 reports room_id 'other', expected 'beta'")
            flow = self.flow()
            flow.advance(until="task")
            step = self.task_step(flow)
            self.assertEqual(step["state"], "failed")
            self.assertIn("port 8792 reports room_id 'other'", step["reason"])
            self.launch.side_effect = None
            flow.advance(until="task", resume=True)
        self.assertEqual((self.task_step(flow)["state"], self.launch.call_count), ("done", 2))

    def test_a_task_record_saved_before_launch_existed_still_reads_done_with_no_launch_word(self):
        step = create_steps.STEPS["task"]
        verdict = step.verdict(None, {"room_id": "beta"}, {"ensured": True}, None)
        self.assertEqual((verdict.state, verdict.echo), ("done", {"task": "ensured"}))


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


TIP, OTHER = "a" * 40, "b" * 40


class VerifyFirstAnchor(Base):
    """Live clause 1: the new room's configured foundation against the OC's accepted boot manifest, read over the Steward link. Clause 4 (the
    remote head against the oid the push step accepted) is pinned here too, on the same proved case."""
    DOCS ={"A.md": "alpha", "B.md": "beta"}

    def setUp(self):
        super().setUp()
        self.found = self.root / "found"
        self.found.mkdir()
        patcher = mock.patch.object(create_steps, "steward_link")
        self.link = patcher.start()
        self.addCleanup(patcher.stop)
        self.link.StewardLinkError = steward_link.StewardLinkError
        patcher = mock.patch.object(create_steps, "card_step", mock.Mock(state_of=lambda record: self.card, NO_REVIEWER=card_step.NO_REVIEWER))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.verify = create_steps.Verify(call=self.remote)
        self.reset()

    def reset(self):
        """The proved case, which each test then damages one way."""
        for name, text in self.DOCS.items():
            (self.found / name).write_text(text, encoding="utf-8")
        self.rows = {"beta": dict(entry(self.root), canon_foundation=str(self.found))}
        self.manifest = {"chair": "oc", "generation": 3, "source": "boot_manifest", "problems": [],
                         "docs": [{"name": name, "mode": "read", "sha256": sha(text)} for name, text in self.DOCS.items()]
                                 + [{"name": "OWNER-RULES.md", "mode": "import", "sha256": sha("rules")}]}
        self.seating = [{"chair": "oc", "generation": 3, "booted": True, "roles": ["OC"]}, {"chair": "engi", "generation": 1, "booted": True, "roles": ["ENG"]}]
        self.seeded, self.card = ["oc", "engi"], "reviewed"
        self.head, self.asked = (200, {"status": "head", "oid": TIP}, "r"), []
        self.status, self.link_fail = 200, None
        self.link.call.side_effect = self.answer

    def answer(self, room_id, endpoint, body=None):
        if self.link_fail:
            raise self.link_fail
        return self.status, {"data": self.manifest if endpoint == "read" else {"seating": self.seating}}, "r"

    def remote(self, room_id, endpoint, body=None):
        """Clause 4's read: `self.head` is the broker's answer (a StewardLinkError is raised), every call is kept in `self.asked`."""
        self.asked.append((room_id, endpoint, body))
        if isinstance(self.head, Exception):
            raise self.head
        return self.head

    def judged(self, push=None):
        """The verdict with the registry step and, when `push` is a row, the push step with the owner and repo its form names."""
        steps = [{"step": "registry", "state": "done", "applied": {"seats": self.seeded}}] + ([push] if push else [])
        ctx = create_flow.Ctx({"create_id": "a" * 32, "room_id": "beta", "form": {"owner": "acme", "repo": "web"} if push else {}, "steps": steps})
        return self.verify.verdict(ctx, {"room_id": "beta"}, {}, self.verify.readback(ctx, {"room_id": "beta"}))

    def waits(self, text):
        got = self.judged()
        self.assertEqual(got.state, "waiting")
        self.assertIn(text, got.reason)

    def test_every_foundation_doc_as_a_read_doc_with_its_digest_in_the_booted_current_oc_manifest_is_done(self):
        got = self.judged()
        self.assertEqual((got.state, got.echo), ("done", {"first_anchor": "proved", "docs": 2, "oc_generation": 3, "seats": "booted", "card": "reviewed"}))
        self.link.call.assert_any_call("beta", "read", {"kind": "anchor", "params": {}})

    def test_the_oc_booted_is_green_with_the_other_seeded_seats_named_when_they_are_not_booted_yet(self):
        """G121: with exactly one seeded OC in the seat list, only the OC gates clause 2; a seat that is booting or absent is named in the echo."""
        self.seating[1]["booted"] = False
        got = self.judged()
        self.assertEqual((got.state, got.echo["seats"]), ("done", "OC booted; not booted: engi"))
        self.reset()
        self.seeded = ["oc", "engi", "desk"]                             # seeded by the registry step, absent from the room's seat list
        got = self.judged()
        self.assertEqual((got.state, got.echo["seats"]), ("done", "OC booted; not booted: desk"))

    def test_an_oc_not_booted_or_no_single_oc_keeps_the_seats_gating(self):
        self.seating[0]["booted"] = False
        self.waits("seats not booted: oc")
        self.reset()
        self.seating[1].update(roles=["OC"], booted=False)               # two seeded OC rows: no single OC, so every seat gates as before
        self.waits("seats not booted: engi")
        self.reset()
        self.seating[0]["roles"] = []                                    # no OC row at all
        self.seating[1]["booted"] = False
        self.waits("seats not booted: engi")

    def test_a_seat_list_or_seed_that_cannot_be_read_still_waits_and_is_named(self):
        self.reset()
        self.seeded = None
        self.waits("the registry step recorded no seats")
        self.reset()
        self.seating = {"unknown": "the roster has not been built yet"}
        self.waits("the room's seat list is not readable")

    def test_a_card_that_is_not_reviewed_waits_and_names_its_state_and_a_stale_one_never_stays_green(self):
        for state in ("starter", "pending", "stale", "absent", "unknown", "not built", "not started", "skipped"):
            with self.subTest(card=state):
                self.reset()
                self.card = state
                self.waits(f"card: {state}")
        self.reset()
        self.assertEqual(self.judged().state, "done")
        self.card = card_step.NO_REVIEWER                                   # P49-69: the one skip that is accepted
        got = self.judged()
        self.assertEqual((got.state, got.echo["card"]), ("done", card_step.NO_REVIEWER))

    def test_a_digest_that_differs_fails_by_name_and_a_resume_judges_it_again(self):
        self.manifest["docs"][1]["sha256"] = sha("old beta")
        got = self.judged()
        self.assertEqual(got.state, "failed")
        self.assertIn("B.md", got.reason)
        self.assertNotIn("A.md", got.reason)
        self.manifest["docs"][1]["sha256"] = sha("beta")
        self.assertEqual(self.judged().state, "done")

    def test_a_doc_the_manifest_does_not_prove_waits_and_is_named_never_done_or_failed(self):
        cases = {"missing": (lambda m: m["docs"].pop(0), "A.md is not in the manifest"),
                 "twice": (lambda m: m["docs"].append(dict(m["docs"][0])), "A.md is listed twice"),
                 "index": (lambda m: m["docs"][0].update(mode="index"), "A.md is not a read doc"),
                 "no digest": (lambda m: m["docs"][0].pop("sha256"), "A.md has no digest"),
                 "withheld": (lambda m: m["docs"][0].update(sha256="withheld by scrub"), "A.md has no digest")}
        for label, (damage, text) in cases.items():
            with self.subTest(label):
                self.reset()
                damage(self.manifest)
                self.waits(text)

    def test_a_manifest_that_is_not_the_booted_current_generation_of_the_oc_waits(self):
        cases = {"stale generation": lambda: self.seating[0].update(generation=4), "not booted": lambda: self.seating[0].update(booted=False),
                 "not the OC": lambda: self.seating[0].update(roles=["ENG"]), "no seat": lambda: self.seating.pop(0),
                 "two seats": lambda: self.seating.append(dict(self.seating[0])), "no chair": lambda: self.manifest.pop("chair")}
        for label, damage in cases.items():
            with self.subTest(label):
                self.reset()
                damage()
                self.waits("not the booted current generation")

    def test_an_unknown_manifest_a_room_that_does_not_answer_and_an_unreadable_foundation_wait_and_are_named(self):
        self.manifest = {"chair": "oc", "unknown": "no accepted boot ack for this chair in the log"}
        self.waits("no readable boot manifest: no accepted boot ack")
        self.reset()
        self.status = 500
        self.waits("answered 500 without data")
        for kind in ("not-enrolled", "unreachable", "timeout"):
            self.reset()
            self.link_fail = steward_link.StewardLinkError(kind, "x")
            self.waits(f"did not answer ({kind})")
        self.reset()
        self.rows["beta"]["canon_foundation"] = None
        self.waits("no canon foundation folder")
        self.reset()
        self.rows = {}
        self.waits("not in the registry")
        self.reset()
        for name in self.DOCS:
            (self.found / name).unlink()
        self.waits("could not be read")

    def push_row(self, **over):
        return {"step": "push", "state": "done", "intent": {"owner": "acme", "repo": "web", "tip": TIP}, "echo": {"tip": TIP}, **over}

    def test_a_remote_head_equal_to_the_oid_the_push_accepted_is_done_and_the_read_names_the_owner_and_repo(self):
        got = self.judged(self.push_row())
        self.assertEqual((got.state, got.echo["remote"]), ("done", "head is the accepted oid"))
        self.assertEqual(self.asked, [("beta", "remote", {"owner": "acme", "repo": "web"})])

    def test_a_kept_already_pushed_row_has_no_intent_so_its_echo_tip_is_the_accepted_oid(self):
        self.assertEqual(self.judged(self.push_row(state="kept", intent=None)).state, "done")
        self.head = (200, {"status": "head", "oid": OTHER}, "r")
        got = self.judged(self.push_row(state="kept", intent=None))
        self.assertEqual((got.state, got.echo["remote"]), ("done", f"remote main moved from {TIP[:12]} to {OTHER[:12]}"))

    def test_a_present_head_that_differs_passes_with_the_moved_echo_and_never_claims_equality(self):      # revw 1003429, orch 1003665: Push proved the accepted oid itself
        self.head = (200, {"status": "head", "oid": OTHER}, "r")
        got = self.judged(self.push_row())
        self.assertEqual((got.state, got.echo["remote"]), ("done", f"remote main moved from {TIP[:12]} to {OTHER[:12]}"))
        self.assertNotIn("accepted oid", got.echo["remote"])
        self.head = (200, {"status": "head", "oid": TIP}, "r")
        self.assertEqual(self.judged(self.push_row()).echo["remote"], "head is the accepted oid")

    def test_a_remote_with_no_head_fails_naming_the_accepted_oid_and_a_resume_judges_it_again(self):
        self.head = (200, {"status": "absent"}, "r")
        got = self.judged(self.push_row())
        self.assertEqual(got.state, "failed")
        self.assertIn(f"remote main has no head, but the push step accepted {TIP[:12]}", got.reason)
        self.head = (200, {"status": "head", "oid": TIP}, "r")
        self.assertEqual(self.judged(self.push_row()).state, "done")

    def test_a_remote_head_that_cannot_be_read_waits_and_is_named_never_green(self):
        cases = {"link": steward_link.StewardLinkError("timeout", "x"), "no push client": (503, {"error": "no push client"}, "r"),
                 "broker failed": (200, {"status": "failed", "reason": "git said no"}, "r"), "no usable answer": (200, {"status": "weird"}, "r")}
        for label, answer in cases.items():
            with self.subTest(label):
                self.head = answer
                got = self.judged(self.push_row())
                self.assertEqual(got.state, "waiting")
                self.assertIn("the remote head could not be read", got.reason)

    def test_a_refused_remote_read_fails_by_name(self):
        for code in (400, 409):
            with self.subTest(code=code):
                self.head = (code, {"error": "refused", "detail": "bound elsewhere"}, "r")
                got = self.judged(self.push_row())
                self.assertEqual(got.state, "failed")
                self.assertIn("the remote head read was refused", got.reason)

    def test_a_push_row_that_recorded_no_accepted_oid_waits_and_asks_nothing(self):
        got = self.judged(self.push_row(intent=None, echo=None))
        self.assertEqual(got.state, "waiting")
        self.assertIn("the push step recorded no accepted oid", got.reason)
        self.assertEqual(self.asked, [])

    def test_a_skipped_push_or_no_push_row_leaves_the_clause_unasked_and_the_echo_unchanged(self):
        for row in (self.push_row(state="skipped", intent=None, echo=None), None):
            self.asked.clear()
            got = self.judged(row)
            self.assertEqual((got.state, "remote" in got.echo, self.asked), ("done", False, []))

    def test_seating_that_is_not_a_list_is_unproved_not_a_crash(self):
        self.seating = {"unknown": "the roster has not been built yet"}
        self.waits("not the booted current generation")

    def test_prepare_waits_for_a_room_and_for_every_step_then_hands_the_room_to_the_readback(self):
        steps = [{"step": name, "state": "done"} for name in create_flow.STEP_NAMES if name != "verify"]
        ctx = create_flow.Ctx({"create_id": "a" * 32, "room_id": None, "form": {}, "steps": steps})
        self.assertEqual(self.verify.prepare(ctx).reason, "not green: no room is registered yet")
        ctx.record["room_id"] = "beta"
        self.assertEqual(self.verify.prepare(ctx), {"room_id": "beta"})
        steps[2]["state"] = "waiting"
        self.assertIn(f"steps not finished: {steps[2]['step']}", self.verify.prepare(ctx).reason)

    def test_the_table_has_every_step_in_contract_order_and_none_without_a_body(self):
        names = list(create_steps.STEPS)
        self.assertEqual(names, ["check", "scaffold", "git", "registry", "trust", "task", "boot", "seats", "guest", "remote", "push", "card", "verify"])
        self.assertEqual(names, list(create_flow.STEP_NAMES))
        for name, step in create_steps.STEPS.items():
            self.assertEqual(step.name, name)

    def test_trust_runs_after_the_registry_and_before_the_task_that_starts_the_room_and_so_its_first_pane(self):
        """P46-14 (orch 1013943): the new room's daemon starts its roster seats at its own start, and Claude reads trust when a pane opens, so a
        key written after the task launch cannot clear that dialog. The step needs the git root, so it comes after scaffold and git."""
        names = list(create_flow.STEP_NAMES)
        self.assertLess(names.index("git"), names.index("trust"))
        self.assertLess(names.index("registry"), names.index("trust"))
        self.assertLess(names.index("trust"), names.index("task"))
        self.assertLess(names.index("trust"), names.index("seats"))

    def run_trust_flow(self, trust_effect, ensure_effect=None):
        """check..task over a scaffolded form, with the trust writer and the git root patched (no test reaches the real ~/.claude.json)."""
        made = {"group": "beta", "canon_group": "added", "git": "ok", "done": ["check"], "mode": "new", "added": ["CLAUDE.md"]}      # trust needs the actual mode: new
        form = {"display_name": "B", "project_dir": PROJECT, "scaffold": True}
        with mock.patch("room.scaffold.scaffold", return_value=made), mock.patch("room.scaffold_step.observe", return_value=COMPLETE), \
                mock.patch("room.create_steps.registry.create", return_value=entry(self.root)), \
                mock.patch("room.create_steps.room_tasks.ensure_task", side_effect=ensure_effect) as ensure, \
                mock.patch("room.trust_step.git_root", return_value=PROJECT), mock.patch("room.trust_step.trust", side_effect=trust_effect) as trust, \
                mock.patch("room.trust_step.read_trusted", return_value=True):
            flow = self.bare(form, names=("check", "scaffold", "registry", "trust", "task"))
            flow.advance()
        return flow, ensure, trust

    def test_a_trust_refusal_stops_the_flow_before_the_task_so_nothing_is_launched(self):
        refusal = trust_step.TrustRefused("~/.claude.json changed while it was being read; trust was not written")
        flow, ensure, trust = self.run_trust_flow(refusal)
        step = next(s for s in flow.record()["steps"] if s["step"] == "trust")
        self.assertEqual((step["state"], step["echo"]), ("failed", {"status": 409}))
        self.assertIn("changed while it was being read", step["reason"])
        self.assertEqual((self.states(flow)["task"], ensure.call_count, self.launch.call_count), ("pending", 0, 0))

    def test_the_trust_write_happens_before_the_task_is_ensured_and_launched(self):
        order = []
        self.launch.side_effect = lambda room_id: order.append("launch") or {"id": room_id, "launch": "launch requested"}
        flow, _, trust = self.run_trust_flow(lambda *args: order.append("trust") or {"trust": "set", "keys": ["hasTrustDialogAccepted"]},
                                             lambda room_id: order.append("ensure"))
        self.assertEqual(order, ["trust", "ensure", "launch"])
        self.assertEqual(self.states(flow)["trust"], "done")


class ResumeAfterFailed(Base):
    """orch 994833 / revw 994768: a Resume of a step that failed after its effect was recorded reads back first. Provenance decides, so an
    effect that is there is never made twice and one that is not ours still needs a person's adopt."""

    def steps_of(self, flow):
        return {s["step"]: s for s in flow.record()["steps"]}

    def test_registry_an_unstamped_row_still_needs_adopt_after_a_resume(self):
        made = entry(self.root)
        flow = self.flow(names=("check", "scaffold", "registry"))
        with mock.patch("room.create_steps.registry.create", return_value=made), mock.patch.object(create_steps, "write_stamp", side_effect=OSError("disk full")):
            flow.advance()
        self.rows = {"beta": made}
        self.assertEqual(self.steps_of(flow)["registry"]["state"], "failed")
        with mock.patch("room.create_steps.registry.create") as again:
            flow.advance(resume=True)
        step = self.steps_of(flow)["registry"]
        self.assertEqual(step["state"], "failed")
        self.assertIn("Resume with adopt", step["reason"])
        again.assert_not_called()                                              # the row exists: it is never created twice
        flow.advance(resume=True, adopt=True)
        self.assertEqual(self.steps_of(flow)["registry"]["state"], "kept")

    def guest_flow(self, rows, adds):
        """A flow of the real GuestStep over a fake room: `rows` is the room's guest list, `adds` collects each add's receipt."""
        def call(room_id, endpoint, body=None, receipt_id=None):
            if endpoint == "read":
                return 200, {"data": {"guests": rows, "complete": True}}, "r"
            if body.get("op") == "add":
                adds.append(receipt_id)
                return self.add_answer
            return 200, {"prompt": "join"}, "r"
        patcher = mock.patch.object(guest_step, "steward_link", mock.Mock(call=call, StewardLinkError=steward_link.StewardLinkError))
        patcher.start()
        self.addCleanup(patcher.stop)
        flow = create_steps.new_flow({"display_name": "B", "project_dir": PROJECT_B, "guest": "gus"}, self.store, {"guest": guest_step.GuestStep()})
        record = flow.record()
        record["room_id"] = "beta"
        self.store.save(record)
        return flow

    def test_guest_a_foreign_row_still_needs_adopt_and_is_never_added_again(self):
        rows, adds = [{"name": "gus", "added_by": "someone-else", "joined": True, "wake": "codex_queue", "revoked": False}], []
        self.add_answer = 200, {"outcome": "added"}, "r"
        flow = self.guest_flow(rows, adds)
        flow.advance()
        self.assertEqual(self.steps_of(flow)["guest"]["state"], "failed")
        flow.advance(resume=True)
        step = self.steps_of(flow)["guest"]
        self.assertEqual((step["state"], len(adds)), ("failed", 1))              # the Resume read back and found it foreign: no second add
        self.assertIn("Resume with adopt", step["reason"])
        flow.advance(resume=True, adopt=True)
        self.assertEqual((self.steps_of(flow)["guest"]["state"], len(adds)), ("kept", 1))

    def test_guest_a_pending_add_keeps_the_same_receipt_when_a_resume_asks_again(self):
        rows, adds = [], []
        self.add_answer = 409, {"detail": "pending: an add is pending"}, "r"
        flow = self.guest_flow(rows, adds)
        flow.advance()
        step = self.steps_of(flow)["guest"]
        self.assertEqual(step["state"], "failed")
        self.assertIn("pending", step["reason"])
        flow.advance(resume=True)
        self.assertEqual(len(adds), 2)
        self.assertEqual(adds[0], adds[1])
        self.assertEqual(adds[0], guest_step.receipt_of(flow.create_id))

    def test_card_a_deleted_card_is_written_again_once_by_a_resume_and_a_second_resume_does_not_write(self):
        class Cards:
            present, unreadable, writes = False, True, 0

            def card_path(self, foundation, arc):
                return "C:/p/anchors/beta/card.md"

            def build(self, project, foundation, universal):
                return "text"

            def write(self, path, text):
                self.writes += 1
                self.present = True
                return "written"

            def read_state(self, path, foundation, universal):
                if self.unreadable:
                    raise canon.CanonError("a source will not read")
                return {"state": "starter" if self.present else "absent", "review": "starter", "stale": [], "uncovered": []}
        cards = Cards()
        self.rows = {"beta": dict(entry(self.root), project_dir=PROJECT, canon_foundation=os.path.join(PROJECT, "canon", "foundation"))}
        said = lambda room_id, endpoint, body=None, receipt_id=None: (200, {"receipt": {"id": receipt_id}, "outcome": "ok"}, receipt_id)   # the ask never reaches the real link
        flow = create_steps.new_flow({"display_name": "B", "project_dir": PROJECT}, self.store, {"card": card_step.CardStep(call=said)})
        record = flow.record()
        record["room_id"] = "beta"
        self.store.save(record)
        with mock.patch.object(card_step, "starter_card", cards), mock.patch.object(card_step, "universal_root", lambda: "C:/u"):
            flow.advance()
            self.assertEqual((self.steps_of(flow)["card"]["state"], cards.writes), ("failed", 1))      # written, then its sources would not read
            cards.present, cards.unreadable = False, False                                          # the card is deleted and the sources read again
            flow.advance(resume=True)
            self.assertEqual((self.steps_of(flow)["card"]["state"], cards.writes), ("waiting", 2))     # rewritten once, waiting for its review
            flow.advance(resume=True)
            self.assertEqual((self.steps_of(flow)["card"]["state"], cards.writes), ("waiting", 2))     # a waiting step re-judges, never rewrites


class GitRegistration(Base):
    """The git step is opt-in: a form with none of its keys skips it, one with some is its own refusal, answered 409."""

    def record(self, form):
        steps = [{"step": "scaffold", "state": "skipped", "applied": None, "echo": None}]
        return create_flow.Ctx({"create_id": "a" * 32, "room_id": None, "form": form, "steps": steps})

    def test_a_form_with_no_git_key_skips_the_step_and_the_step_is_in_the_table_before_registry(self):
        got = create_steps.STEPS["git"].prepare(self.record({"display_name": "B", "project_dir": PROJECT_B}))
        self.assertEqual(got.state, "skipped")
        names = list(create_steps.STEPS)
        self.assertLess(names.index("scaffold"), names.index("git"))
        self.assertLess(names.index("git"), names.index("registry"))

    def test_a_form_with_some_git_keys_is_a_named_409_not_a_skip(self):
        for key in create_steps.GIT_KEYS:
            with self.subTest(key=key):
                got = create_steps.STEPS["git"].prepare(self.record({"project_dir": PROJECT_B, key: "x"}))
                self.assertEqual((got.state, got.echo), ("failed", {"status": 409}))
                self.assertIn("needs", got.reason)

    def test_a_create_without_git_keys_runs_the_git_step_as_skipped(self):
        flow = self.flow(names=("check", "scaffold", "git", "registry"))
        with mock.patch("room.create_steps.registry.create", return_value=entry(self.root)):
            flow.advance(until="registry")
        self.assertEqual(self.states(flow), {"check": "done", "scaffold": "skipped", "git": "skipped", "registry": "done"})


if __name__ == "__main__":
    unittest.main()
