"""room/tests/test_registry.py v1.0: independent room index and cold canon boot."""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from room import canon, config, registry, resolve
from room.tests import universal_fixture
from room.tests.registry_fixture import HISTORIC_TSAR


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(os.path.realpath(self.temp.name))       # /var is a link on macOS
        self.path = self.root / "rooms.json"
        self.path.write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(HISTORIC_TSAR)}}), encoding="utf-8")
        local = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "local")})
        local.start()
        self.addCleanup(local.stop)

    def test_create_adds_a_new_room_without_foundation_in_a_c_home(self):
        project = self.root / "2 New Project"
        project.mkdir()
        entry = registry.create("New Project", str(project), path=self.path)
        self.assertEqual(entry["room_home"], str(self.root / "local" / "TSaR" / "rooms" / entry["id"]))
        self.assertEqual(entry["id"], "project_2_new_project")
        self.assertEqual(entry["arc"], entry["id"])
        self.assertIsNone(entry["canon_foundation"])
        self.assertFalse(entry["hidden"])
        self.assertNotEqual(entry["port"], 8787)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertEqual(set(data["rooms"]), {"tsar", entry["id"]})
        self.assertEqual(registry.get(entry["id"], self.path), entry)

    def test_create_refuses_duplicate_project_and_hide_updates_one_entry(self):
        project = self.root / "alpha"
        project.mkdir()
        entry = registry.create("Alpha", str(project), path=self.path)
        with self.assertRaisesRegex(registry.RegistryError, "project_dir is already registered"):
            registry.create("Again", str(project), path=self.path)
        self.assertTrue(registry.set_hidden(entry["id"], True, self.path)["hidden"])
        self.assertFalse(registry.get("tsar", self.path)["hidden"])

    def test_a_generated_id_base_names_the_room_but_the_folder_is_still_one_room_and_a_given_arc_ignores_it(self):
        """G120: Create hands an adopted canon group's name as `base`; the id starts from it, and arc stays None, so the duplicate-folder refusal runs."""
        project = self.root / "code"
        project.mkdir()
        entry = registry.create("Egret", str(project), base="Egret-Nest", path=self.path)
        self.assertEqual((entry["id"], entry["arc"]), ("egret_nest", "egret_nest"))
        with self.assertRaisesRegex(registry.RegistryError, "project_dir is already registered"):
            registry.create("Again", str(project), base="egret", path=self.path)
        other = self.root / "other"
        other.mkdir()
        self.assertEqual(registry.create("O", str(other), arc="mine", base="ignored", path=self.path)["id"], "mine")

    def replacing(self, fail, tries=None):
        """registry._write with os.replace failing as `fail` says; -> (calls made, set_hidden's outcome or the error raised)."""
        real, calls = os.replace, []

        def replace(temp, path):
            calls.append(temp)
            if fail(len(calls)):
                raise fail.error
            return real(temp, path)
        with mock.patch.object(registry, "REPLACE_RETRY_S", 0.2), mock.patch.object(registry, "REPLACE_RETRY_STEP_S", 0.01), \
                mock.patch.object(registry.os, "replace", side_effect=replace):
            try:
                return calls, registry.set_hidden("tsar", True, self.path)
            except OSError as exc:
                return calls, exc

    def test_a_replace_blocked_by_a_readers_open_handle_is_retried_and_writes_once(self):
        def fail(n):
            return n <= 2
        fail.error = PermissionError(13, "Access is denied")
        calls, row = self.replacing(fail)
        self.assertEqual(len(calls), 3)
        self.assertTrue(row["hidden"])
        self.assertTrue(registry.get("tsar", self.path)["hidden"])
        self.assertEqual(list(self.root.glob("rooms-*.tmp")), [])

    def test_a_replace_that_never_succeeds_raises_the_original_leaves_the_registry_and_cleans_the_temp(self):
        before = self.path.read_text(encoding="utf-8")

        def fail(n):
            return True
        fail.error = PermissionError(13, "Access is denied")
        calls, error = self.replacing(fail)
        self.assertIs(error, fail.error)
        self.assertGreater(len(calls), 1)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual(list(self.root.glob("rooms-*.tmp")), [])

    def test_another_os_error_is_not_retried(self):
        def fail(n):
            return True
        fail.error = OSError(5, "disk error")
        calls, error = self.replacing(fail)
        self.assertIs(error, fail.error)
        self.assertEqual(len(calls), 1)
        self.assertEqual(list(self.root.glob("rooms-*.tmp")), [])

    def test_remove_drops_only_the_named_row_and_never_tsar(self):
        project = self.root / "zeta"
        project.mkdir()
        entry = registry.create("Zeta", str(project), path=self.path)
        before = registry.get("tsar", self.path)
        self.assertEqual(registry.remove(entry["id"], self.path), entry)
        self.assertEqual(registry.load(self.path), {"tsar": before})
        self.assertEqual(registry.retired_homes(self.path), [entry["room_home"]])
        self.assertTrue(project.is_dir())
        with self.assertRaisesRegex(registry.RegistryError, "unknown room"):
            registry.remove(entry["id"], self.path)
        with self.assertRaisesRegex(registry.RegistryError, "cannot be unregistered"):
            registry.remove("tsar", self.path)
        self.assertEqual(set(registry.load(self.path)), {"tsar"})

    def test_a_removed_rooms_home_stays_fenced_by_the_real_resolver(self):
        project = self.root / "eta"
        project.mkdir()
        entry = registry.create("Eta", str(project), path=self.path)
        home = pathlib.Path(entry["room_home"])
        registry.remove(entry["id"], self.path)
        state, chairs = resolve.real(str(home / "state")), resolve.real(str(home / "chairs"))
        with mock.patch.object(registry, "PATH", self.path):
            roots = resolve.Roots(str(project))
            self.assertEqual(roots.root_of(state + "/room.token"), resolve.SECRET)
            self.assertEqual(roots.root_of(chairs + "/c1/token.json"), resolve.SECRET)
            self.assertEqual(roots.root_of(resolve.real(str(self.root))), resolve.HOLDS_SECRET)   # an ancestor still reads it
            self.assertNotEqual(roots.root_of(chairs + "/c1/work/notes.md"), resolve.SECRET)      # a chair's work\ stays its own
            self.assertEqual(roots.root_of(resolve.real(str(project))), resolve.WORKSPACE)        # the carve-outs stay bounded
            self.assertEqual(resolve.resolve("read", [state + "/room.token"], None, str(project), str(project))["verdict"], "secret")
            with mock.patch.object(registry, "homes", return_value=[HISTORIC_TSAR["room_home"]]):  # control: without the retired home it is open
                self.assertNotEqual(resolve.Roots(str(project)).root_of(state + "/room.token"), resolve.SECRET)

    def test_the_builtin_stewards_home_is_fenced_with_no_registry_row(self):
        home = self.root / "local" / "TSaR" / "rooms" / "steward"
        state, chairs = resolve.real(str(home / "state")), resolve.real(str(home / "chairs"))
        project = self.make("fenced")
        with mock.patch.object(registry, "PATH", self.path):
            self.assertNotIn("steward", registry.load())
            roots = resolve.Roots(str(project))
            self.assertEqual(roots.root_of(state + "/room.db"), resolve.SECRET)
            self.assertEqual(roots.root_of(chairs + "/c1/token.json"), resolve.SECRET)
            self.assertNotEqual(roots.root_of(chairs + "/c1/work/notes.md"), resolve.SECRET)      # a chair's work\ stays its own

    def test_create_refuses_a_retired_home_and_a_malformed_retired_list_fails_closed(self):
        project = self.root / "theta"
        project.mkdir()
        entry = registry.create("Theta", str(project), path=self.path)
        state = pathlib.Path(entry["room_home"]) / "state"
        state.mkdir(parents=True)
        (state / "room.token").write_text("secret", encoding="utf-8")         # a retired home that still holds secrets
        registry.remove(entry["id"], self.path)
        with self.assertRaisesRegex(registry.RegistryError, "room_home is retired"):
            registry.create("Theta Again", str(project), arc=entry["id"], path=self.path)      # an explicit arc keeps the refusal; a generated id skips the home (P46-24)
        good = json.loads(self.path.read_text(encoding="utf-8"))
        live = HISTORIC_TSAR["room_home"]
        # The duplicate is spelled the way this platform's path comparison sees it: case-folded on Windows, exact on POSIX.
        duplicate = [entry["room_home"], entry["room_home"].upper() if os.name == "nt" else entry["room_home"]]
        for bad in ("oops", ["relative/home"], duplicate, [live]):
            self.path.write_text(json.dumps(dict(good, retired_homes=bad)), encoding="utf-8")
            with self.assertRaises(registry.RegistryError, msg=repr(bad)):
                registry.load(self.path)
            with mock.patch.object(registry, "PATH", self.path), self.assertRaises(registry.RegistryError):
                resolve.Roots(str(project))
        self.path.write_text(json.dumps(good), encoding="utf-8")
        self.assertEqual(registry.retired_homes(self.path), [entry["room_home"]])

    def retire(self, name, prepare=None):
        """Create and remove a room named `name`, `prepare(home)` seeding its home between; -> (project, entry, home)."""
        project = self.root / name
        project.mkdir()
        entry = registry.create(name.title(), str(project), path=self.path)
        home = pathlib.Path(entry["room_home"])
        if prepare:
            home.mkdir(parents=True)
            prepare(home)
        registry.remove(entry["id"], self.path)
        self.assertIn(str(home), registry.retired_homes(self.path))
        return project, entry, home

    def test_a_retired_home_that_is_absent_empty_or_holds_only_room_log_is_reused_and_echoed(self):
        """P36-35: the orphaned run task logs to <home>\\room.log, so a retired home always holds that one file; it is daemon stdout
        outside the state and chairs fence. The row leaves retired_homes in the write that registers the room again, the log stays."""
        cases = {"absent": None, "empty": lambda home: None, "room_log": lambda home: (home / "room.log").write_text("boot\n", encoding="utf-8")}
        for name, prepare in cases.items():
            with self.subTest(name):
                project, entry, home = self.retire(f"re_{name}", prepare)
                notes = []
                again = registry.create("Again", str(project), path=self.path, notes=notes)
                self.assertEqual((again["id"], again["room_home"]), (entry["id"], str(home)))
                self.assertNotIn(str(home), registry.retired_homes(self.path))
                self.assertEqual(len(notes), 1)
                self.assertNotIn(str(home), notes[0])                      # path-free: the line names the case, never the folder
                self.assertEqual(notes[0], f"retired room home reused ({'retained room.log' if name == 'room_log' else name})")
                if name == "room_log":
                    self.assertEqual((home / "room.log").read_text(encoding="utf-8"), "boot\n")

    def test_a_retired_home_with_anything_but_one_ordinary_room_log_is_refused_untouched(self):
        def log_and_other(home):
            (home / "room.log").write_text("boot\n", encoding="utf-8")
            (home / "restart.log").write_text("x", encoding="utf-8")

        def log_is_a_folder(home):
            (home / "room.log").mkdir()

        def chairs_only(home):
            (home / "chairs").mkdir()

        def hidden_extra(home):
            (home / "room.log").write_text("boot\n", encoding="utf-8")
            (home / ".secret").write_text("k", encoding="utf-8")
        for name, prepare in (("log_and_other", log_and_other), ("log_is_a_folder", log_is_a_folder), ("chairs_only", chairs_only), ("hidden_extra", hidden_extra)):
            with self.subTest(name):
                project, entry, home = self.retire(f"no_{name}", prepare)
                before = sorted(p.name for p in home.iterdir())
                notes = []
                with self.assertRaisesRegex(registry.RegistryError, "room_home is retired, its files still hold secrets"):
                    registry.create("Again", str(project), arc=entry["id"], path=self.path, notes=notes)      # explicit arc: the refusal stands (P46-24)
                self.assertEqual((notes, str(home) in registry.retired_homes(self.path), sorted(p.name for p in home.iterdir())), ([], True, before))

    def test_a_generated_id_skips_a_retired_home_that_cannot_be_reused_and_an_explicit_arc_keeps_the_refusal(self):
        """P46-24 (orch#376, Stew 1040722): fail, Discard, retry on the same folder. The booted room's home keeps state\\ and chairs\\ (secrets), so the
        retry takes <id>_2 on a fresh home instead of dead-ending; the old home is only named, never opened or changed."""
        project, entry, home = self.retire("burn", lambda h: (h / "state").mkdir())
        before = sorted(p.name for p in home.iterdir())
        notes = []
        again = registry.create("Again", str(project), path=self.path, notes=notes)
        self.assertEqual((entry["id"], again["id"], again["arc"]), ("burn", "burn_2", "burn_2"))
        self.assertEqual(again["room_home"], registry.default_home("burn_2"))
        self.assertNotEqual(again["room_home"], str(home))
        self.assertEqual((notes, str(home) in registry.retired_homes(self.path), sorted(p.name for p in home.iterdir())), ([], True, before))
        with self.assertRaisesRegex(registry.RegistryError, "room_home is retired, its files still hold secrets"):
            registry.create("Explicit", str(project), arc="burn", path=self.path)        # an explicit arc is the caller's own choice: its refusal stands
        registry.remove(again["id"], self.path)                                          # the second home is empty (never booted) and reusable
        self.assertEqual(registry.create("Third", str(project), path=self.path)["id"], "burn_2")

    def test_a_failed_write_leaves_the_reuse_note_unsaid_and_the_home_retired(self):
        """f-r F3 (qc_a 1003282): the note is appended only after the write that makes it true."""
        project, entry, home = self.retire("re_failed_write", lambda h: (h / "room.log").write_text("boot\n", encoding="utf-8"))
        notes = []
        with mock.patch.object(registry, "_write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            registry.create("Again", str(project), path=self.path, notes=notes)
        self.assertEqual((notes, str(home) in registry.retired_homes(self.path)), ([], True))

    def test_cap_accepts_max_rooms_and_refuses_one_more_in_create_and_on_read(self):
        with mock.patch.object(registry, "MAX_ROOMS", 2):
            one, two = self.root / "one", self.root / "two"
            one.mkdir()
            two.mkdir()
            entry = registry.create("One", str(one), path=self.path)          # tsar + one = MAX_ROOMS rooms
            self.assertEqual(len(registry.load(self.path)), 2)
            with self.assertRaisesRegex(registry.RegistryError, "at most 2 rooms"):
                registry.create("Two", str(two), path=self.path)
            data = json.loads(self.path.read_text(encoding="utf-8"))
            data["rooms"]["extra"] = dict(data["rooms"][entry["id"]])
            self.path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(registry.RegistryError, "exceeds 2 rooms"):
                registry.load(self.path)

    def test_registry_refuses_duplicate_port_on_read(self):
        project = self.root / "beta"
        project.mkdir()
        entry = registry.create("Beta", str(project), path=self.path)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["rooms"][entry["id"]]["port"] = 8787
        self.path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(registry.RegistryError, "duplicate port"):
            registry.load(self.path)

    def test_registry_loads_without_a_tsar_row_and_a_missing_file_refuses_by_name(self):
        self.path.unlink()
        with self.assertRaisesRegex(registry.RegistryError, "is missing.*registry_import"):      # no row is invented
            registry.load(self.path)
        project = self.root / "epsilon"
        project.mkdir()
        with self.assertRaisesRegex(registry.RegistryError, "is missing"):      # a writer never creates the registry
            registry.create("Epsilon", str(project), path=self.path)
        self.assertFalse(self.path.exists())
        self.path.write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(HISTORIC_TSAR)}}), encoding="utf-8")
        entry = registry.create("Epsilon", str(project), path=self.path)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        del data["rooms"]["tsar"]
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(set(registry.load(self.path)), {entry["id"]})
        self.assertEqual(registry.get(entry["id"], self.path), entry)

    def test_configure_changes_name_and_foundation_but_keeps_room_root(self):
        project, foundation = self.root / "delta", self.root / "canon"
        project.mkdir(); foundation.mkdir()
        old = registry.create("Delta", str(project), path=self.path)
        new = registry.configure(old["id"], "Delta Two", str(foundation), self.path)
        self.assertEqual((new["display_name"], new["canon_foundation"]),
                         ("Delta Two", str(foundation.resolve())))
        self.assertEqual((new["project_dir"], new["room_home"], new["port"]),
                         (old["project_dir"], old["room_home"], old["port"]))
        self.assertIsNone(registry.configure(old["id"], "Delta Two", None, self.path)["canon_foundation"])
        with self.assertRaisesRegex(registry.RegistryError, "existing directory"):
            registry.configure(old["id"], "Delta Three", str(self.root / "missing"), self.path)
        self.assertEqual(registry.get(old["id"], self.path)["display_name"], "Delta Two")

    def make(self, name):
        project = self.root / name
        project.mkdir(exist_ok=True)
        return project

    def test_create_with_an_arc_uses_it_as_the_id_and_may_share_a_project_dir(self):
        project = self.make("shared")
        first = registry.create("First", str(project), path=self.path)
        second = registry.create("Second", str(project), arc="second_arc", path=self.path)
        self.assertEqual((second["id"], second["arc"]), ("second_arc", "second_arc"))
        self.assertEqual(second["project_dir"], first["project_dir"])
        self.assertNotEqual(second["room_home"], first["room_home"])
        for arc, why in (("second_arc", "already in use"), ("Bad Arc", "letters, digits and underscore"), ("shared", "already in use")):
            with self.subTest(arc=arc), self.assertRaisesRegex(registry.RegistryError, why):
                registry.create("Third", str(project), arc=arc, path=self.path)
        with self.assertRaisesRegex(registry.RegistryError, "project_dir is already registered"):
            registry.create("Again", str(project), path=self.path)          # no arc: unchanged

    def test_a_mixed_case_arc_is_kept_as_typed_and_its_lowercase_is_the_id(self):
        project = self.make("cobalt")
        made = registry.create("COBALT", str(project), arc="COBALT_Main", path=self.path)
        self.assertEqual((made["id"], made["arc"]), ("cobalt_main", "COBALT_Main"))
        row = registry.load(self.path)["cobalt_main"]                          # persisted, and the file still validates
        self.assertEqual((row["id"], row["arc"]), ("cobalt_main", "COBALT_Main"))
        self.assertTrue(row["room_home"].lower().endswith("cobalt_main"))
        for arc in ("cobalt_main", "COBALT_MAIN", "Cobalt_Main"):                    # a case variant is the same room
            with self.subTest(arc=arc), self.assertRaisesRegex(registry.RegistryError, "already in use"):
                registry.create("Again", str(project), arc=arc, path=self.path)

    def test_an_arc_outside_the_grammar_is_refused_with_the_plain_sentence(self):
        project = self.make("grammar")
        for arc in ("Bad Arc", "1abc", "_abc", "has-hyphen", "", "A" * 65, "K_room", 7, b"abc"):
            with self.subTest(arc=arc), self.assertRaisesRegex(registry.RegistryError, "letters, digits and underscore, "
                                                               "starting with a letter, up to 64 characters"):
                registry.create("Bad", str(project), arc=arc, path=self.path)

    def test_the_builtin_stewards_id_arc_tag_and_home_are_refused_by_name_and_it_is_never_configured(self):
        """P23-2 plan r3 §1.4: the Steward is the product's builtin room, never a registry row; a legacy row still reads."""
        for arc in ("steward", "Steward", "STEWARD"):
            with self.subTest(arc=arc), self.assertRaisesRegex(registry.RegistryError, "builtin Steward's reserved id"):
                registry.create("S", str(self.make("some_project")), arc=arc, path=self.path)
        with self.assertRaisesRegex(registry.RegistryError, "builtin Steward's reserved id"):
            registry.create("S", str(self.make("steward")), path=self.path)      # a folder named steward slugs to it
        home = self.root / "local" / "TSaR" / "rooms" / "steward"
        for project in (home / "inside", self.root / "local"):
            project.mkdir(parents=True, exist_ok=True)
            with self.subTest(project=str(project)), self.assertRaisesRegex(registry.RegistryError, "builtin Steward's home"):
                registry.create("P", str(project), arc="placed", path=self.path)
        self.assertEqual(set(registry.load(self.path)), {"tsar"})          # nothing was written
        with self.assertRaisesRegex(registry.RegistryError, "not configured here"):
            registry.configure("steward", "Steward", None, self.path)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["rooms"]["steward"] = {**HISTORIC_TSAR, "id": "steward", "arc": "steward", "port": 8799,
                                    "project_dir": str(self.make("legacy")), "room_home": str(self.root / "legacy_home")}
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(registry.get("steward", self.path)["port"], 8799)    # a legacy row never breaks the read

    def test_an_arc_on_tsars_own_project_dir_is_refused_by_name(self):
        with self.assertRaisesRegex(registry.RegistryError, "tsar's project_dir"):
            registry.create("Second tsar", HISTORIC_TSAR["project_dir"], arc="second_tsar", path=self.path)

    def test_display_name_is_one_to_forty_characters_and_existing_long_rows_stay_valid(self):
        project = self.make("named")
        for bad in ("", "  ", "x" * 41, None):
            with self.subTest(bad=bad), self.assertRaisesRegex(registry.RegistryError, "1-40 characters"):
                registry.create(bad, str(project), path=self.path)
        entry = registry.create("x" * 40, str(project), path=self.path)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["rooms"][entry["id"]]["display_name"] = "y" * 80
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(registry.get(entry["id"], self.path)["display_name"], "y" * 80)

    def test_default_home_is_under_localappdata_and_refuses_a_file_there_by_name(self):
        home = pathlib.Path(registry.default_home("alpha"))
        self.assertEqual(home, (self.root / "local" / "TSaR" / "rooms" / "alpha").resolve())
        home.parent.mkdir(parents=True)
        home.write_text("not a folder", encoding="utf-8")
        with self.assertRaisesRegex(registry.RegistryError, "exists and is not a folder"):
            registry.default_home("alpha")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": ""}), self.assertRaisesRegex(registry.RegistryError, "LOCALAPPDATA"):
            registry.default_home("alpha")

    def test_create_refuses_a_home_inside_or_above_a_project_dir_and_a_home_holding_data(self):
        project = self.make("proj")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(project / "inside")}), \
                self.assertRaisesRegex(registry.RegistryError, "inside or above"):          # the home lands inside a repo
            registry.create("Proj", str(project), path=self.path)
        above = self.root / "local" / "TSaR" / "rooms" / "homeabove" / "repo"
        above.mkdir(parents=True)
        with self.assertRaisesRegex(registry.RegistryError, "inside or above"):             # the repo lands inside the home
            registry.create("Above", str(above), arc="homeabove", path=self.path)
        busy = self.root / "local" / "TSaR" / "rooms" / "busy"
        busy.mkdir(parents=True)
        (busy / "state.db").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(registry.RegistryError, "already contains data"):
            registry.create("Busy", str(self.make("busy")), path=self.path)

    def test_the_owner_cannot_unregister_while_peers_share_its_project_dir(self):
        project = self.make("pair")
        owner = registry.create("Owner", str(project), path=self.path)
        peer = registry.create("Peer", str(project), arc="peer_arc", path=self.path)
        with self.assertRaisesRegex(registry.RegistryError, "peer_arc"):
            registry.remove(owner["id"], self.path)
        self.assertEqual(set(registry.load(self.path)), {"tsar", owner["id"], "peer_arc"})
        self.assertEqual(registry.remove(peer["id"], self.path)["id"], "peer_arc")            # a non-owner leaves freely
        self.assertEqual(registry.remove(owner["id"], self.path)["id"], owner["id"])          # now sole: unregisters

    def test_shared_role_is_sole_owner_or_peer_by_file_order_and_fails_loudly_on_a_bad_registry(self):
        project = self.make("trio")
        registry.create("First", str(project), arc="first_arc", path=self.path)
        registry.create("Second", str(project), arc="second_arc", path=self.path)
        registry.create("Third", str(project), arc="third_arc", path=self.path)
        role = lambda arc, folder=project: registry.shared_role(str(folder), arc, self.path)         # noqa: E731
        self.assertEqual([role(a) for a in ("first_arc", "second_arc", "third_arc")], ["owner", "peer", "peer"])
        self.assertEqual(role("ghost_arc"), "sole")                       # an arc not in the registry
        self.assertEqual(role("first_arc", self.root / "elsewhere"), "sole")        # the arc is not on that folder
        self.assertEqual(role("tsar_arc_is_not_a_row", HISTORIC_TSAR["project_dir"]), "sole")
        registry.remove("third_arc", self.path)
        registry.remove("second_arc", self.path)                          # the peers leave first; order is preserved
        self.assertEqual(role("first_arc"), "sole")
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(registry.RegistryError):
            role("first_arc")

    def test_stored_needs_the_real_file_and_the_row(self):
        self.path.unlink()
        with self.assertRaisesRegex(registry.RegistryError, "is missing"):
            registry.stored("tsar", self.path)
        self.path.write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(HISTORIC_TSAR)}}), encoding="utf-8")
        self.assertEqual(registry.stored("tsar", self.path)["room_home"], HISTORIC_TSAR["room_home"])
        with self.assertRaisesRegex(registry.RegistryError, "has no row"):
            registry.stored("ghost", self.path)
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(registry.RegistryError):
            registry.stored("tsar", self.path)

    def test_bound_home_prefers_the_env_lazily_and_refuses_an_empty_or_relative_one(self):
        with mock.patch.object(registry, "stored", side_effect=AssertionError("stored read")):
            with mock.patch.dict(os.environ, {"ROOM_HOME": str(self.root / "named")}):
                self.assertEqual(registry.bound_home("tsar"), str(self.root / "named"))
            for bad in ("", "relative/home"):
                with self.subTest(bad=bad), mock.patch.dict(os.environ, {"ROOM_HOME": bad}), \
                        self.assertRaisesRegex(registry.RegistryError, "absolute"):
                    registry.bound_home("tsar")
        env = {k: v for k, v in os.environ.items() if k != "ROOM_HOME"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(registry, "PATH", self.path):
            self.assertEqual(registry.bound_home("tsar"), HISTORIC_TSAR["room_home"])

    def test_config_import_with_no_env_and_no_row_fails_by_name(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
        env["ROOM_REGISTRY"] = str(self.root / "absent.json")
        run = subprocess.run([sys.executable, "-B", "-c", "from room import config"], cwd=config.REPO, env=env,
                             capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("is missing", run.stderr)

    def test_room_selector_loads_project_config_before_daemon_import(self):
        project = self.root / "gamma"
        project.mkdir()
        entry = registry.create("Gamma", str(project), path=self.path)
        env = os.environ.copy()
        env["ROOM_REGISTRY"] = str(self.path)
        machine = self.root / "machine_config.json"                  # a launch needs the machine config (P49-2 require()); a temp file
        machine.write_text(json.dumps({"universal_root": str(self.root), "universal_docs": ["House_Rules.md"], "product_root": str(self.root)}), encoding="utf-8")
        env["ROOM_MACHINE_CONFIG"] = str(machine)
        for key in ("ROOM_ID", "ROOM_PROJECT_DIR", "ROOM_ARC", "ROOM_PORT", "ROOM_HOME", "ROOM_CANON_FOUNDATION"):
            env.pop(key, None)
        script = (
            "import json, sys; sys.argv = ['room', '--room', 'gamma']; "
            "import room.__main__; from room import config; "
            "print(json.dumps([config.PROJECT, str(config.PROJECT_DIR), config.ROOM_ARC, "
            "config.PORT, str(config.ROOM_HOME), config.CANON_SOURCES[config.PROJECT]['foundation']]))"
        )
        run = subprocess.run([sys.executable, "-c", script], cwd=config.REPO, env=env,
                             capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(run.stdout), [entry["id"], entry["project_dir"], entry["arc"],
                                                entry["port"], entry["room_home"], None])


class MoveHomeTests(unittest.TestCase):
    """P36-17: registry.move_home renames a room's home and flips its row in one lock, behind a proof asked right before the rename."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name).resolve()
        self.project, self.home = self.root / "proj", self.root / "proj-room"
        self.project.mkdir()
        (self.home / "state").mkdir(parents=True)
        (self.home / "state" / "room.db").write_bytes(b"db")
        self.new = self.root / "local" / "TSaR" / "rooms" / "tsar"
        self.path = self.root / "rooms.json"
        row = dict(HISTORIC_TSAR, project_dir=str(self.project), room_home=str(self.home), canon_foundation=None)
        self.path.write_text(json.dumps({"version": 1, "rooms": {"tsar": row}}), encoding="utf-8")
        self.asked = []

    def proof(self, ok=True, why="the room is up"):
        def prove(row):
            self.asked.append((row["room_home"], self.home.exists()))
            return (True, "proved") if ok else (False, why)
        return prove

    def data(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_a_move_renames_flips_the_row_and_retires_the_old_home_after_the_proof(self):
        row, evidence = registry.move_home("tsar", str(self.new), self.proof(), path=self.path)
        self.assertEqual((row["room_home"], evidence), (str(self.new), "proved"))
        self.assertEqual(self.asked, [(str(self.home), True)], "asked once, while the old home still existed")
        self.assertEqual((self.new / "state" / "room.db").read_bytes(), b"db")
        self.assertFalse(self.home.exists())
        data = self.data()
        self.assertEqual((data["rooms"]["tsar"]["room_home"], data["retired_homes"]), (str(self.new), [str(self.home)]))
        self.assertEqual(registry.homes(self.path), [str(self.new), str(self.home)], "the old home stays fenced")

    def test_a_proof_that_is_not_true_moves_nothing(self):
        for answer in ((False, "its port answers"), (None, "ambiguous"), ("yes", "a string is not a proof")):
            with self.subTest(answer=answer), self.assertRaisesRegex(registry.RegistryError, "not proved stopped, nothing moved"):
                registry.move_home("tsar", str(self.new), lambda row, answer=answer: answer, path=self.path)
            self.assertTrue((self.home / "state" / "room.db").exists())
            self.assertFalse(self.new.exists())
            self.assertEqual(self.data()["rooms"]["tsar"]["room_home"], str(self.home))

    def test_a_rename_that_fails_changes_nothing(self):
        with mock.patch.object(registry.os, "rename", side_effect=PermissionError("in use")), \
                self.assertRaisesRegex(registry.RegistryError, "the rename failed, nothing changed"):
            registry.move_home("tsar", str(self.new), self.proof(), path=self.path)
        self.assertEqual(self.data()["rooms"]["tsar"]["room_home"], str(self.home))
        self.assertNotIn("retired_homes", self.data())

    def test_a_registry_write_that_fails_after_the_rename_renames_it_back(self):
        with mock.patch.object(registry, "_write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            registry.move_home("tsar", str(self.new), self.proof(), path=self.path)
        self.assertTrue((self.home / "state" / "room.db").exists())
        self.assertFalse(self.new.exists())
        real = os.rename
        calls = []

        def rename(src, dst):
            calls.append((src, dst))
            if len(calls) == 2:
                raise PermissionError("held")
            real(src, dst)
        with mock.patch.object(registry, "_write", side_effect=OSError("disk full")), \
                mock.patch.object(registry.os, "rename", side_effect=rename), \
                self.assertRaisesRegex(registry.RegistryError, "could not be renamed back.*files are at"):
            registry.move_home("tsar", str(self.new), self.proof(), path=self.path)

    def test_targets_are_refused_before_the_proof_is_asked(self):
        other = dict(HISTORIC_TSAR, id="other", arc="other", port=8799, project_dir=str(self.root / "o"), room_home=str(self.root / "o-room"),
                     canon_foundation=None)
        (self.root / "o").mkdir()
        data = self.data()
        data["rooms"]["other"], data["retired_homes"] = other, [str(self.root / "gone")]
        self.path.write_text(json.dumps(data), encoding="utf-8")
        (self.root / "taken").mkdir()
        for target, word in ((self.home, "already"), (self.root / "o-room", "registered room's home"),
                             (self.root / "gone", "retired, its files still hold secrets"), (self.root / "taken", "the target exists"),
                             (self.project / "inside", "inside or above a registered project"),
                             (self.root, "inside or above a registered project"), ("relative\\path", "absolute path")):
            with self.subTest(target=str(target)), self.assertRaisesRegex(registry.RegistryError, word):
                registry.move_home("tsar", str(target), self.proof(), path=self.path)
        with self.assertRaisesRegex(registry.RegistryError, "unknown room"):
            registry.move_home("nope", str(self.new), self.proof(), path=self.path)
        self.assertEqual(self.asked, [])

    def test_check_move_reads_the_same_refusals_and_changes_nothing(self):
        self.assertEqual(registry.check_move("tsar", str(self.new), path=self.path), (str(self.home), str(self.new)))
        self.assertTrue(self.home.exists())
        with self.assertRaisesRegex(registry.RegistryError, "is not a retired home to move back to"):
            registry.check_move("tsar", str(self.new), back=True, path=self.path)

    def test_a_move_back_returns_to_a_retired_home_that_is_gone_and_drops_it_from_the_list(self):
        registry.move_home("tsar", str(self.new), self.proof(), path=self.path)
        row, _ = registry.move_home("tsar", str(self.home), self.proof(), back=True, path=self.path)
        self.assertEqual(row["room_home"], str(self.home))
        self.assertEqual((self.home / "state" / "room.db").read_bytes(), b"db")
        self.assertFalse(self.new.exists())
        self.assertEqual(self.data()["retired_homes"], [])
        with self.assertRaisesRegex(registry.RegistryError, "is not a retired home to move back to"):
            registry.move_home("tsar", str(self.new), self.proof(), back=True, path=self.path)
        registry.move_home("tsar", str(self.new), self.proof(), path=self.path)          # and it can go forward again
        self.assertEqual(self.data()["retired_homes"], [str(self.home)])


class ColdCanonTests(unittest.TestCase):
    def test_empty_foundation_boots_from_universal_docs(self):
        names = ("House_Rules.md", "How_We_Work.md")          # a person's own names: the boot reads the configured list, not two fixed files
        universal_fixture.use(self, names)
        with tempfile.TemporaryDirectory() as root:
            uni = pathlib.Path(root) / "universal"
            uni.mkdir()
            for name in names:
                (uni / name).write_text(name, encoding="utf-8")
            with mock.patch.dict(config.CANON_SOURCES, {"new_room": {"universal": str(uni), "foundation": ""}}):
                manifest = canon.manifest("new_room", "oc", 1, folder=pathlib.Path(root) / "manifests")
            self.assertEqual(manifest["count"], len(names))
            self.assertEqual([pathlib.Path(p).name for p in manifest["reads"]], list(names))

    def test_an_empty_universal_list_refuses_the_boot_by_name(self):
        universal_fixture.use(self, ())
        with tempfile.TemporaryDirectory() as root:
            uni = pathlib.Path(root) / "universal"
            uni.mkdir()
            (uni / "Anything.md").write_text("x", encoding="utf-8")
            with mock.patch.dict(config.CANON_SOURCES, {"new_room": {"universal": str(uni), "foundation": ""}}):
                with self.assertRaisesRegex(canon.CanonError, "no universal docs are configured"):
                    canon.manifest("new_room", "oc", 1, folder=pathlib.Path(root) / "manifests")


if __name__ == "__main__":
    unittest.main()
