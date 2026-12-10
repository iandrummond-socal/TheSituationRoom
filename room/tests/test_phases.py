"""DB ledger behavior on isolated fixture databases and export directories."""
import copy
import json
import os
import pathlib
import tempfile
import types
import unittest
from unittest.mock import patch

from room import db, mcp, phases, roomconfig
from room.occupancy import Principal
from room.store import Store
from room.tests import legacy_ledger


def fixture():
    ledger = {"_README": ["fixture"], "spec": "fixture#9", "extra": {"keep": True},
              "phases": [{"id": 12, "name": "Old", "observations": [
                  {"name": "One", "description": "d", "acceptance": "a"},
                  {"name": "Five", "description": "d", "acceptance": "b"}],
                  "gated": [{"key": "oc#9", "trigger": "later"}]},
                  {"id": 16, "name": "Current", "observations": [
                      {"name": "New", "description": "d", "acceptance": "c"}]}],
              "passed": [{"phase": 12, "by": "oc", "at": "old", "evidence": "walk"}],
              "observed": [{"phase": 12, "observation": "a", "by": "oc", "at": "old", "evidence": "yes"},
                           {"phase": 12, "observation": "b", "deferred": True, "evidence": "later"},
                           {"phase": 16, "observation": "c", "evidence": "yes"},
                           {"phase": 16, "observation": "historical unmatched", "identity": "original"}]}
    mapping = [{"phase": 12, "ordinal": 0, "item_id": "P12-1", "board_keys": [], "spec_part": "old.md"},
               {"phase": 12, "ordinal": 1, "item_id": "P12-5", "board_keys": [], "spec_part": "old.md"},
               {"phase": 16, "ordinal": 0, "item_id": "P16-8", "board_keys": ["oc#315"], "spec_part": "current.md"}]
    return ledger, mapping


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(os.path.realpath(self.tmp.name))       # /var is a link on macOS
        self.log = db.Log(self.root / "fixture.db")
        self.store = Store()
        db.record(self.log, self.store, frm="jake", to=["room"], kind="say", arc="T_arc", body="fixture authorization")
        self.service = phases.Ledger(self.log, self.store, "T_arc", self.root)
        self.source, self.mapping = fixture()
        self.counter = 0

    def tearDown(self):
        self.log.close()
        self.tmp.cleanup()

    def imported(self):
        return self.service.import_data(self.source, self.mapping, {"sha256": "fixture"}, "oc", 7)

    def mutate(self, op, **fields):
        self.counter += 1
        args = {"op": op, "request_id": str(self.counter),
                "expected_version": self.service.snapshot()["version"],
                "authority": ["room:1"], "evidence": "fixture walk", **fields}
        return self.service.mutate("oc", 7, args)

    def legacy(self, op, **fields):
        """A retired ruling (or an add on a ledger with no cutover) appended in its old shape: the history the fold still reads."""
        return legacy_ledger.rule(self.service, op, **fields)

    def row_version(self, item):
        return self.log.phase_read("SELECT row_version FROM phase_item_state WHERE item_id=?", (item,))[0][0]

    def set_state(self, item, state, **kw):
        return self.mutate("update", item_id=item, set={"state": state}, expected_row_version=self.row_version(item), **kw)

    def cut(self, dispositions=((16, "pass"),)):
        return self.mutate("cutover", dispositions=[{"phase_id": p, "action": a} for p, a in dispositions])


class ImportAndHistory(LedgerCase):
    def test_advisory_keys_are_opt_in_and_follow_historical_item_revisions(self):
        self.imported()
        before = self.log.head()
        original = self.service.snapshot()
        keyed = self.service.snapshot(before, include_board_keys=True)
        item = keyed["phases"][1]["observations"][0]
        self.assertEqual((item["item_id"], item["revision"], item["board_keys"]),
                         ("P16-8", 1, ["oc#315"]))
        self.assertEqual(keyed["phases"][0]["observations"][0]["board_keys"], [])
        self.legacy("amend", item_id="P16-8", fields={"board_keys": ["oc#333", "oc#334"]})
        current = self.service.snapshot(include_board_keys=True)["phases"][1]["observations"][0]
        self.assertEqual((current["revision"], current["board_keys"]), (1, ["oc#333", "oc#334"]))
        self.legacy("amend", item_id="P16-8", fields={"acceptance": "new behavior"})
        current = self.service.snapshot(include_board_keys=True)["phases"][1]["observations"][0]
        self.assertEqual(current["revision"], 2)
        self.assertEqual(self.service.snapshot(before, include_board_keys=True), keyed)
        self.assertEqual(self.service.snapshot(before), original)
        self.assertNotIn("board_keys", self.service.snapshot()["phases"][1]["observations"][0])

    def test_new_item_advisory_identity_does_not_change_default_export(self):
        self.imported()
        before = self.log.head()
        self.legacy("add_item", phase_id=16, item_id="P16-9", fields={
            "name": "No prose key", "description": "plain text", "acceptance": "new walk",
            "board_keys": ["oc#333"]})
        item = self.service.snapshot(include_board_keys=True)["phases"][1]["observations"][-1]
        self.assertEqual((item["item_id"], item["revision"], item["board_keys"]), ("P16-9", 1, ["oc#333"]))
        self.assertNotIn("P16-9", [i["item_id"] for p in self.service.snapshot(before, include_board_keys=True)["phases"]
                                 for i in p["observations"]])
        view = self.service.snapshot()
        self.service.render(view["version"], "oc", 7)
        exported = json.loads((self.root / "canon/phases.json").read_bytes())
        self.assertEqual(exported["phases"], view["phases"])
        self.assertNotIn("board_keys", exported["phases"][1]["observations"][-1])

    def test_roundtrip_stable_holes_unknown_fields_and_unmatched_history(self):
        self.imported()
        view = self.service.snapshot()
        for key in self.source:
            self.assertEqual(view[key], self.source[key], key)
        rows = self.log.phase_read("SELECT item_id FROM phase_items ORDER BY phase_id,ordinal")
        self.assertEqual([r[0] for r in rows], ["P12-1", "P12-5", "P16-8"])
        self.assertEqual(self.log.phase_read("SELECT item_id FROM phase_rulings WHERE kind='check' ORDER BY import_ordinal")[-1], (None,))
        self.assertEqual(self.store.phases["version"], 1)

    def test_bad_import_writes_nothing_and_same_source_is_one_shot(self):
        bad = copy.deepcopy(self.mapping)
        bad[1]["item_id"] = bad[0]["item_id"]
        with self.assertRaises(phases.PhaseError):
            self.service.import_data(self.source, bad, {"sha256": "fixture"}, "oc", 7)
        self.assertEqual(self.log.head(), 1)
        self.imported()
        before = self.log.head()
        self.imported()
        self.assertEqual(self.log.head(), before)
        with self.assertRaises(phases.PhaseError):
            self.service.import_data(self.source, self.mapping, {"sha256": "different"}, "oc", 7)

    def test_missing_import_fails_loud(self):
        with self.assertRaisesRegex(phases.PhaseError, "import"):
            self.service.snapshot()

    def test_reopen_keeps_pass_in_history_and_asof_then_repass_appends(self):
        self.imported()
        before = self.service.snapshot()["cursor"]
        self.legacy("reopen", phase_id=12)
        self.assertEqual(self.service.snapshot()["passed"], [])
        self.assertEqual(self.service.snapshot(before)["passed"], self.source["passed"])
        self.assertEqual(len(self.service.history()), 6)
        self.legacy("add_item", phase_id=12, item_id="P12-6", fields={"name": "More", "description": "d", "acceptance": "more", "board_keys": ["oc#2"]})
        self.legacy("check", item_id="P12-6")
        self.legacy("pass", phase_id=12)
        self.assertEqual(len(self.service.snapshot()["passed"]), 1)
        self.assertEqual(sum(r["kind"] == "pass" for r in self.service.history()), 2)

    def test_acceptance_amend_invalidates_check_metadata_preserves_it_and_asof_definition(self):
        self.imported()
        before = self.service.snapshot()["cursor"]
        self.legacy("amend", item_id="P16-8", fields={"description": "new metadata"})
        self.assertTrue(self.service.snapshot()["observed"])
        self.legacy("amend", item_id="P16-8", fields={"acceptance": "new requirement"})
        current = self.service.snapshot()
        self.assertNotIn("c", [r["observation"] for r in current["observed"]])
        self.assertEqual(self.service.snapshot(before)["phases"][1]["observations"][0]["acceptance"], "c")
        self.legacy("check", item_id="P16-8")
        self.legacy("pass", phase_id=16)
        self.assertIn(16, [r["phase"] for r in self.service.snapshot()["passed"]])
        self.assertIn("new requirement", [r["observation"] for r in self.service.snapshot()["observed"]])
        self.assertEqual(self.service.history()[3]["record"], self.source["observed"][2])

    def test_the_reserved_suffixes_and_an_oversized_authority_ref_are_refused_by_name_and_write_nothing(self):
        self.imported()
        head = self.log.head()
        for request in ("x#close", "x#derived16"):
            with self.subTest(request=request), self.assertRaisesRegex(phases.PhaseError, "request_id may not end in #close or #derived"):
                self.mutate("update", item_id="P16-8", set={"state": "open"}, expected_row_version=1, request_id=request)
        for ref in ("room:" + "9" * 20, "room:9223372036854775808"):
            with self.subTest(ref=ref), self.assertRaisesRegex(phases.PhaseError, "authority requires room refs to the owner's words or a note"):
                self.mutate("update", item_id="P16-8", set={"state": "open"}, expected_row_version=1, authority=[ref])
        self.assertEqual(self.log.head(), head)

    def test_create_and_move_in_the_old_shape_fold_and_an_unknown_op_is_refused(self):
        self.imported()
        self.legacy("add_phase", phase_id=22, fields={"name": "Added"})
        self.legacy("amend", item_id="P16-8", fields={"phase_id": 22})
        self.assertNotIn(22, [r["phase"] for r in self.service.snapshot()["passed"]])
        self.assertEqual([i["item_id"] for p in self.service.snapshot(include_board_keys=True)["phases"] if p["id"] == 22 for i in p["observations"]], ["P16-8"])
        with self.assertRaises(phases.PhaseError):
            self.mutate("delete", item_id="P12-1")

    def test_idempotency_version_and_transaction_rollback(self):
        self.imported()
        self.cut()
        args = {"op": "update", "item_id": "P12-1", "set": {"state": "open"}, "expected_row_version": self.row_version("P12-1"),
                "request_id": "repeat", "evidence": "walk", "authority": ["room:1"]}
        one = self.service.mutate("oc", 7, args)
        self.assertEqual(self.service.mutate("oc", 7, args), one)
        with self.assertRaises(phases.PhaseError):
            self.service.mutate("oc", 7, dict(args, evidence="different"))
        with self.assertRaises(phases.PhaseError):
            self.service.mutate("oc", 7, dict(args, request_id="new"))
        cursor, version = self.log.head(), self.service.snapshot()["version"]
        with patch.object(phases, "fold_sql", side_effect=RuntimeError("projection failed")):
            with self.assertRaises(RuntimeError):
                self.mutate("hold", phase_id=16, held=True)
        self.assertEqual((self.log.head(), self.service.snapshot()["version"]), (cursor, version))

    def test_rebuild_and_restart_preserve_projection_and_history(self):
        self.imported()
        self.legacy("reopen", phase_id=12)
        expected = self.service.snapshot()
        self.log.transact(lambda tx: [tx.run("DELETE FROM " + table) for table in ("phase_defs", "phase_items", "phase_rulings")])
        self.log.transact(lambda tx: tx.run("DELETE FROM projection_checkpoints WHERE name LIKE 'phase:%'"))
        self.log.transact(lambda tx: tx.run("UPDATE projection_checkpoints SET last_rowid=0 WHERE name='phase_ledger'"))
        self.log.close()
        self.log = db.Log(self.root / "fixture.db")
        self.service = phases.Ledger(self.log, self.store, "T_arc", self.root)
        self.assertEqual(self.service.snapshot(), expected)


class Export(LedgerCase):
    def assert_output_bytes(self, result):
        for name, digest in result["outputs"].items():
            self.assertEqual(phases.sha((self.root / name).read_bytes()), digest, name)

    def restart_fixture(self):
        self.log.close()
        self.log = db.Log(self.root / "fixture.db")
        self.store = Store()
        self.service = phases.Ledger(self.log, self.store, "T_arc", self.root)

    def shrink_fixture(self):
        self.source["phases"][0]["observations"][0]["description"] = "x" * 12000
        self.source["phases"][0]["observations"][1]["description"] = "y" * 12000
        self.imported()
        first = self.service.render(1, "oc", 7)
        self.legacy("reopen", phase_id=12)
        self.legacy("amend", item_id="P12-1", fields={"description": "short"})
        return {name: digest for name, digest in first["outputs"].items() if "/Phase-12-" in name}

    def test_managed_shards_disappear_and_reappear_with_trusted_provenance(self):
        self.source["phases"][0]["observations"][0]["description"] = "x" * 12000
        self.source["phases"][0]["observations"][1]["description"] = "y" * 12000
        self.imported()
        first = self.service.render(1, "oc", 7)
        old_shard = next(name for name in first["outputs"] if "/Phase-12-" in name)
        trusted = (self.root / old_shard).read_bytes()
        self.legacy("reopen", phase_id=12)
        self.legacy("amend", item_id="P12-1", fields={"description": "short"})
        smaller = self.service.render(3, "oc", 7)
        self.assertNotIn(old_shard, smaller["outputs"])
        retired = set(first["outputs"]) - set(smaller["outputs"])
        index = (self.root / "canon/build-specs/The_Room_p6_Ledger.md").read_text(encoding="utf-8")
        for name in retired:
            self.assertFalse((self.root / name).exists(), name)
            self.assertNotIn(pathlib.PurePosixPath(name).name, index)
        self.assert_output_bytes(smaller)
        self.legacy("amend", item_id="P12-1", fields={"description": "x" * 12000})
        larger = self.service.render(4, "oc", 7)
        self.assertIn(old_shard, larger["outputs"])
        self.assert_output_bytes(larger)
        trusted = (self.root / old_shard).read_bytes()
        (self.root / old_shard).write_bytes(b"manual old shard")
        with self.assertRaisesRegex(phases.PhaseError, "manual"):
            self.service.render(4, "oc", 7)
        (self.root / old_shard).write_bytes(trusted)
        larger = self.service.render(4, "oc", 7)
        self.assertIn(old_shard, larger["outputs"])

    def test_altered_retirement_refuses_before_any_file_effect(self):
        retired = self.shrink_fixture()
        target = self.root / next(iter(retired))
        trusted = target.read_bytes()
        target.write_bytes(b"hand edited shard")
        unknown = target.parent / "Phase-999.md"
        unknown.write_bytes(b"unknown handwritten sibling")
        before = {path: path.read_bytes() for path in (self.root / "canon").rglob("*") if path.is_file()}
        with self.assertRaisesRegex(phases.PhaseError, target.name):
            self.service.render(3, "oc", 7)
        self.assertEqual({path: path.read_bytes() for path in (self.root / "canon").rglob("*") if path.is_file()}, before)
        # Restoring the recorded bytes permits cleanup without adopting the sibling.
        target.write_bytes(trusted)
        self.service.render(3, "oc", 7)
        self.assertEqual(unknown.read_bytes(), b"unknown handwritten sibling")

    def test_missing_completed_json_and_md_recover_same_frozen_version(self):
        original = self.root / "canon/phases.json"
        original.parent.mkdir()
        original.write_bytes(b"reviewed original JSON")
        self.service.import_data(self.source, self.mapping,
                                 {"initial_targets": {"canon/phases.json": phases.sha(original.read_bytes())}}, "oc", 7)
        first = self.service.render(1, "oc", 7)
        md = self.root / next(name for name in first["outputs"] if name.endswith("/Phase-16.md"))
        history = self.service.history()
        original.unlink()
        md.unlink()
        self.restart_fixture()
        recovered = self.service.render(1, "oc", 7)
        self.assertEqual(recovered["outputs"], first["outputs"])
        self.assertEqual(recovered["cursor"], first["cursor"])
        self.assertEqual(self.service.history(), history)
        self.assert_output_bytes(recovered)
        md.write_bytes(b"manual MD")
        original.unlink()
        with self.assertRaisesRegex(phases.PhaseError, md.name):
            self.service.render(1, "oc", 7)
        self.assertFalse(original.exists())
        self.assertEqual(md.read_bytes(), b"manual MD")

    def test_redirected_retirement_refuses_at_preflight_and_effect(self):
        retired = self.shrink_fixture()
        target = self.root / next(iter(retired))
        trusted = target.read_bytes()
        receipt = self.root / "copied-receipt.md"
        receipt.write_bytes(trusted)
        link_probe = self.root / "fixture-link"
        try:
            link_probe.symlink_to(receipt)
        except OSError as error:
            self.skipTest("fixture symlink unavailable: " + str(error))
        link_probe.unlink()
        before = {path: path.read_bytes() for path in (self.root / "canon").rglob("*") if path.is_file()}
        target.unlink()
        target.symlink_to(receipt)
        with self.assertRaisesRegex(phases.PhaseError, "redirected retirement target:.*" + target.name):
            self.service.render(3, "oc", 7)
        self.assertTrue(target.is_symlink())
        self.assertEqual(receipt.read_bytes(), trusted)
        self.assertEqual({path: path.read_bytes() for path in (self.root / "canon").rglob("*") if path.is_file()}, before)
        target.unlink()
        target.write_bytes(trusted)
        real = phases.atomic_write
        def redirect_after_preflight(path, raw):
            real(path, raw)
            if not target.is_symlink():
                target.unlink()
                target.symlink_to(receipt)
        with patch.object(phases, "atomic_write", side_effect=redirect_after_preflight):
            with self.assertRaisesRegex(phases.PhaseError, "redirected retirement target:.*" + target.name):
                self.service.render(3, "oc", 7)
        self.assertTrue(target.is_symlink())
        self.assertEqual(receipt.read_bytes(), trusted)
        self.assertEqual(self.service.snapshot()["export"]["status"], "error")
        self.assertTrue(all((self.root / name).exists() for name in retired))

    def failed_cleanup(self):
        retired = self.shrink_fixture()
        real = pathlib.Path.unlink
        removed = []
        def fail_second(path, *args, **kwargs):
            name = path.relative_to(self.root).as_posix()
            if name in retired:
                if removed:
                    raise OSError("isolated second retirement failure")
                removed.append(name)
            return real(path, *args, **kwargs)
        with patch.object(pathlib.Path, "unlink", new=fail_second):
            with self.assertRaisesRegex(OSError, "second retirement"):
                self.service.render(3, "oc", 7)
        self.assertEqual(len(removed), 1)
        self.assertFalse((self.root / removed[0]).exists())
        self.assertEqual(self.service.snapshot()["export"]["status"], "error")
        self.restart_fixture()
        return retired

    def test_partial_cleanup_reopens_and_retries_same_version(self):
        retired = self.failed_cleanup()
        plan = self.service.snapshot()["export"]["plan"]
        result = self.service.render(3, "oc", 7)
        self.assertEqual(result["cursor"], plan["cursor"])
        self.assertEqual(result["status"], "complete")
        for name in retired:
            self.assertFalse((self.root / name).exists(), name)
        self.assert_output_bytes(result)

    def test_partial_cleanup_then_mutation_keeps_retirements_and_refuses_edits(self):
        retired = self.failed_cleanup()
        remaining = next(self.root / name for name in retired if (self.root / name).exists())
        trusted = remaining.read_bytes()
        remaining.write_bytes(b"manual after failed cleanup")
        self.legacy("amend", item_id="P16-8", fields={"description": "newer version"})
        with self.assertRaisesRegex(phases.PhaseError, remaining.name):
            self.service.render(4, "oc", 7)
        self.assertEqual(remaining.read_bytes(), b"manual after failed cleanup")
        remaining.write_bytes(trusted)
        result = self.service.render(4, "oc", 7)
        for name in retired:
            self.assertFalse((self.root / name).exists(), name)
        self.assert_output_bytes(result)

    def test_fixed_pointer_names_actual_history_and_compatible_json_homes(self):
        self.imported()
        outputs = self.service.render(1, "oc", 7)["outputs"]
        pointer = "Full check/pass/reopen event references, immutable history and pass exceptions live in the DB phase history/audit. The JSON export carries effective observations and current passes with their record fields."
        for name in outputs:
            if name.endswith(".md"):
                self.assertIn(pointer, (self.root / name).read_text(encoding="utf-8"))
        exported = json.loads((self.root / "canon/phases.json").read_text(encoding="utf-8"))
        self.assertEqual(set(exported), set(self.source))

    def test_partial_export_then_mutation_recovers_on_new_version_and_rejects_changed_bytes(self):
        self.imported()
        self.service.render(1, "oc", 7)
        self.legacy("amend", item_id="P16-8", fields={"description": "version two"})
        real = phases.atomic_write
        def partial(path, raw):
            if path.name.endswith(".md"):
                raise OSError("isolated MD failure")
            real(path, raw)
        with patch.object(phases, "atomic_write", side_effect=partial):
            with self.assertRaises(OSError):
                self.service.render(2, "oc", 7)
        self.legacy("amend", item_id="P16-8", fields={"description": "version three"})
        result = self.service.render(3, "oc", 7)
        self.assertEqual(result["status"], "complete")
        exported = json.loads((self.root / "canon/phases.json").read_text(encoding="utf-8"))
        self.assertEqual(exported["phases"][1]["observations"][0]["description"], "version three")
        self.legacy("amend", item_id="P16-8", fields={"description": "version four"})
        with patch.object(phases, "atomic_write", side_effect=partial):
            with self.assertRaises(OSError):
                self.service.render(4, "oc", 7)
        (self.root / "canon/phases.json").write_bytes(b"manual change")
        self.legacy("amend", item_id="P16-8", fields={"description": "version five"})
        with self.assertRaisesRegex(phases.PhaseError, "manual"):
            self.service.render(5, "oc", 7)

    def test_first_partial_export_then_mutation_recovers_without_adopting_altered_output(self):
        path = self.root / "canon/phases.json"
        path.parent.mkdir()
        path.write_bytes(b"reviewed original")
        self.service.import_data(self.source, self.mapping,
                                 {"initial_targets": {"canon/phases.json": phases.sha(path.read_bytes())}}, "oc", 7)
        real = phases.atomic_write
        def partial(target, raw):
            if target.name.endswith(".md"):
                raise OSError("isolated first export failure")
            real(target, raw)
        with patch.object(phases, "atomic_write", side_effect=partial):
            with self.assertRaises(OSError):
                self.service.render(1, "oc", 7)
        trusted_partial = path.read_bytes()
        self.legacy("amend", item_id="P16-8", fields={"description": "fresh version"})
        path.write_bytes(b"altered first partial output")
        with self.assertRaisesRegex(phases.PhaseError, "manual"):
            self.service.render(2, "oc", 7)
        path.write_bytes(trusted_partial)
        self.assertEqual(self.service.render(2, "oc", 7)["status"], "complete")

    def test_new_output_path_refuses_existing_handwritten_file(self):
        self.imported()
        self.service.render(1, "oc", 7)
        self.legacy("add_phase", phase_id=22, fields={"name": "New"})
        target = self.root / "canon/build-specs/The_Room_p6_Ledger/Phase-22.md"
        target.write_bytes(b"handwritten material")
        with self.assertRaisesRegex(phases.PhaseError, "manual"):
            self.service.render(2, "oc", 7)
        self.assertEqual(target.read_bytes(), b"handwritten material")

    def test_final_utf8_boundary_and_indivisible_refusal(self):
        self.imported()
        view = self.service.snapshot()
        ids = {(12, 0): "P12-1", (12, 1): "P12-5", (16, 0): "P16-8"}
        baseline = phases.generated_outputs(view, ids)
        phase_name = "canon/build-specs/The_Room_p6_Ledger/Phase-12.md"
        size = len(baseline[phase_name])
        with patch.object(phases, "MD_CAP", size):
            exact = phases.generated_outputs(view, ids)
            self.assertEqual(len(exact[phase_name]), size)
        oversized = copy.deepcopy(view)
        oversized["phases"][0]["observations"][0]["description"] = "界" * 10000
        with self.assertRaisesRegex(phases.PhaseError, "single item"):
            phases.generated_outputs(oversized, ids)

    def test_empty_phase_is_represented_and_every_id_is_covered_once_in_order(self):
        self.imported()
        self.legacy("add_phase", phase_id=22, fields={"name": "Empty"})
        result = self.service.render(self.service.snapshot()["version"], "oc", 7)
        self.assertIn("canon/build-specs/The_Room_p6_Ledger/Phase-22.md", result["outputs"])
        body = "\n".join((self.root / name).read_text(encoding="utf-8") for name in result["outputs"] if "/Phase-" in name)
        for item in ("P12-1", "P12-5", "P16-8"):
            self.assertEqual(body.count("| " + item + " |"), 1)
        self.assertLess(body.index("| P12-1 |"), body.index("| P12-5 |"))

    def test_partial_phase_shard_retry_checks_all_output_hashes(self):
        self.source["phases"][0]["observations"][0]["description"] = "x" * 12000
        self.source["phases"][0]["observations"][1]["description"] = "y" * 12000
        original = self.root / "canon/phases.json"
        original.parent.mkdir()
        original.write_bytes(b"reviewed original JSON")
        self.service.import_data(self.source, self.mapping,
                                 {"initial_targets": {"canon/phases.json": phases.sha(original.read_bytes())}}, "oc", 7)
        before = self.service.snapshot()
        history = self.service.history()
        real = phases.atomic_write
        calls = []
        def partial(path, raw):
            calls.append(path)
            if len(calls) == 3:
                raise OSError("isolated second shard failure")
            real(path, raw)
        with patch.object(phases, "atomic_write", side_effect=partial):
            with self.assertRaises(OSError):
                self.service.render(1, "oc", 7)
        failed = self.service.snapshot()
        self.assertEqual(failed["export"]["status"], "error")
        self.assertEqual(failed["version"], before["version"])
        self.assertEqual(failed["export"]["plan"]["cursor"], before["cursor"])
        self.assertEqual(self.service.history(), history)
        self.assertIsNotNone(self.store.errors.get("phase_export"))
        expected = failed["export"]["plan"]["generated"]
        self.assertEqual(phases.sha(original.read_bytes()), expected["canon/phases.json"])
        self.assertTrue(calls[1].exists())
        self.assertFalse(calls[2].exists())
        self.restart_fixture()
        self.assertEqual(self.service.snapshot()["export"], failed["export"])
        result = self.service.render(1, "oc", 7)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["cursor"], before["cursor"])
        self.assertEqual(self.service.snapshot()["export"], result)
        self.assertEqual(self.service.history(), history)
        self.assertEqual(self.service.snapshot()["version"], before["version"])
        self.assertIsNone(self.store.errors.get("phase_export"))
        self.assertEqual(result["outputs"], expected)
        for name, expected_hash in expected.items():
            self.assertEqual(phases.sha((self.root / name).read_bytes()), expected_hash)

    def test_reopened_item_exports_inside_true_phase_in_definition_order(self):
        self.imported()
        self.legacy("reopen", phase_id=12)
        self.legacy("add_item", phase_id=12, item_id="P12-6", fields={"name": "Late", "description": "d", "acceptance": "late", "board_keys": ["oc#2"]})
        result = self.service.render(self.service.snapshot()["version"], "oc", 7)
        view = json.loads((self.root / "canon/phases.json").read_text(encoding="utf-8"))
        self.assertEqual([p["id"] for p in view["phases"]], [12, 16])
        self.assertEqual([i["name"] for i in view["phases"][0]["observations"]], ["One", "Five", "Late"])
        self.assertEqual(view["passed"], [])
        phase_file = next(name for name in result["outputs"] if name.endswith("/Phase-12.md"))
        self.assertIn("Late", (self.root / phase_file).read_text(encoding="utf-8"))
        index = (self.root / "canon/build-specs/The_Room_p6_Ledger.md").read_text(encoding="utf-8")
        self.assertLess(index.index("Phase 12"), index.index("Phase 16"))

    def test_a_phase_added_below_the_highest_takes_its_numeric_place_and_a_duplicate_is_still_refused(self):
        self.service.import_data({"_README": ["fixture"], "spec": "fixture#9", "phases": [], "passed": [], "observed": []}, [], {"sha256": "fixture"}, "oc", 7)
        for pid in (7, 9):
            self.mutate("add_phase", phase_id=pid, fields={"name": f"Phase {pid}"})
        before = self.log.head()
        self.mutate("add_phase", phase_id=8, fields={"name": "Phase 8"})
        view = self.service.snapshot()
        self.assertEqual([p["id"] for p in view["phases"]], [7, 8, 9])
        self.assertEqual(self.log.phase_read("SELECT phase_id,ordinal FROM phase_defs ORDER BY ordinal"), [(7, 0), (8, 1), (9, 2)])
        index = phases.generated_outputs(view, {})["canon/build-specs/The_Room_p6_Ledger.md"].decode()
        self.assertLess(index.index("Phase 7 "), index.index("Phase 8 "))
        self.assertLess(index.index("Phase 8 "), index.index("Phase 9 "))
        self.assertEqual([p["id"] for p in self.service.snapshot(before)["phases"]], [7, 9])      # the view at an earlier cursor is as it was
        self.mutate("add_phase", phase_id=10, fields={"name": "Phase 10"})                           # a phase above the highest still appends
        self.assertEqual(self.log.phase_read("SELECT phase_id,ordinal FROM phase_defs ORDER BY ordinal"), [(7, 0), (8, 1), (9, 2), (10, 3)])
        with self.assertRaisesRegex(phases.PhaseError, "phase already exists"):
            self.mutate("add_phase", phase_id=8, fields={"name": "Again"})
        self.assertEqual([p["id"] for p in self.service.snapshot()["phases"]], [7, 8, 9, 10])

    def test_partial_output_retry_same_cursor_refuses_manual_edit(self):
        self.imported()
        version = self.service.snapshot()["version"]
        real = phases.atomic_write
        calls = []
        def partial(path, raw):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("isolated disk failure")
            real(path, raw)
        with patch.object(phases, "atomic_write", side_effect=partial):
            with self.assertRaises(OSError):
                self.service.render(version, "oc", 7)
        partial_json = (self.root / "canon/phases.json").read_bytes()
        self.assertEqual(self.service.snapshot()["version"], version)
        self.assertEqual(self.service.snapshot()["export"]["status"], "error")
        self.service.render(version, "oc", 7)
        self.assertEqual((self.root / "canon/phases.json").read_bytes(), partial_json)
        self.assertEqual(self.service.snapshot()["export"]["status"], "complete")
        self.legacy("amend", item_id="P16-8", fields={"description": "changed"})
        (self.root / "canon/phases.json").write_text("manual", encoding="utf-8")
        with self.assertRaisesRegex(phases.PhaseError, "manual"):
            self.service.render(self.service.snapshot()["version"], "oc", 7)

    def test_generated_files_split_by_phase_and_keep_compatible_shape(self):
        self.source["phases"][0]["observations"][0]["description"] = "x" * 12000
        self.source["phases"][1]["observations"][0]["description"] = "y" * 12000
        self.imported()
        result = self.service.render(1, "oc", 7)
        view = json.loads((self.root / "canon/phases.json").read_text(encoding="utf-8"))
        self.assertEqual(set(view), set(self.source))
        outputs = result["outputs"]
        md = [name for name in outputs if name.endswith(".md")]
        self.assertGreater(len(md), 1)
        self.assertTrue(all((self.root / name).stat().st_size <= 20480 for name in md))
        for raw in self.source["observed"]:
            self.assertIn(raw, view["observed"])

    def test_one_oversized_phase_splits_at_whole_stable_id_items(self):
        self.source["phases"][0]["observations"][0]["description"] = "x" * 12000
        self.source["phases"][0]["observations"][1]["description"] = "y" * 12000
        self.imported()
        result = self.service.render(1, "oc", 7)
        files = [name for name in result["outputs"] if "/Phase-12-" in name]
        self.assertEqual(len(files), 2)
        texts = [(self.root / name).read_text(encoding="utf-8") for name in files]
        self.assertIn("P12-1", texts[0])
        self.assertIn("P12-5", texts[1])
        self.assertTrue(all((self.root / name).stat().st_size <= 20480 for name in files))

    def test_unmatched_history_stays_unattached_to_a_new_requirement(self):
        self.imported()
        self.legacy("add_item", phase_id=16, item_id="P16-9", fields={"name": "Old text", "description": "d", "acceptance": "historical unmatched", "board_keys": ["oc#2"]})
        self.assertEqual(self.service.history()[4]["item_id"], None)


class Undefer(LedgerCase):
    def setUp(self):
        super().setUp()
        self.imported()
        self.legacy("add_item", phase_id=16, item_id="P16-9", fields={"name": "N", "description": "d", "acceptance": "z", "board_keys": []})
        self.legacy("defer", item_id="P16-8", home="h", trigger="t")     # P16-9 stays open, so no ruling here closes phase 16

    def observed(self, cursor=None, **kw):
        return [r["observation"] for r in self.service.snapshot(cursor, **kw)["observed"]]

    def test_undefer_reopens_the_item_everywhere_and_history_keeps_the_deferral(self):
        before = self.service.snapshot()["cursor"]
        self.legacy("undefer", item_id="P16-8")
        self.assertNotIn("c", self.observed())
        self.assertEqual(self.observed(item_id="P16-8"), [])
        self.assertEqual(self.observed(phase_id=16), ["historical unmatched"])
        self.assertIn("c", self.observed(before))
        self.assertEqual([r["kind"] for r in self.service.snapshot(item_id="P16-8")["history"]],
                         ["check", "defer", "undefer"])

    def test_item_can_be_deferred_or_checked_again_after_an_undefer(self):
        self.legacy("undefer", item_id="P16-8")
        self.legacy("defer", item_id="P16-8", home="h2", trigger="t2")
        self.assertEqual([r.get("home") for r in self.service.snapshot(item_id="P16-8")["observed"]], ["h2"])
        self.legacy("undefer", item_id="P16-8")
        self.legacy("check", item_id="P16-8")
        self.assertEqual([r.get("deferred") for r in self.service.snapshot(item_id="P16-8")["observed"]], [None])

    def test_undefer_of_a_superseded_deferral_clears_nothing_current(self):
        self.legacy("amend", item_id="P16-8", fields={"acceptance": "new requirement"})
        self.legacy("check", item_id="P16-8")
        self.assertIn("new requirement", self.observed())

    def test_the_six_retired_ops_refuse_by_name_at_the_service_and_the_tool_and_write_nothing(self):
        room = mcp.Room(self.store, self.log, "T_arc")
        room.phase_ledger = self.service
        head = self.log.head()
        for op in ("amend", "check", "defer", "undefer", "pass", "reopen"):
            args = {"op": op, "item_id": "P16-8", "phase_id": 16, "expected_version": 1, "request_id": "r" + op,
                    "authority": ["room:1"], "evidence": "e"}
            with self.subTest(op=op):
                with self.assertRaisesRegex(phases.PhaseError, f"{op} has ended; .*(update|hold)"):
                    self.service.mutate("oc", 7, args)
                with self.assertRaisesRegex(mcp.ToolError, f"phase: {op} has ended; "):
                    room.call("eng", "phase", args)
        self.assertEqual(self.log.head(), head)


class RowUpdate(LedgerCase):
    """The generic row update and the phase_state rows beside the rulings fold (orch ledger simplification S1)."""

    def setUp(self):
        super().setUp()
        self.imported()
        self.cut()
        for n in (9, 10):          # open items that keep phase 16 from passing under the cases below
            self.mutate("add_item", phase_id=16, item_id=f"P16-{n}", fields={"name": f"N{n}", "description": "d", "acceptance": f"z{n}", "board_keys": []})

    def row(self, item):
        return self.log.phase_read("SELECT state,home,trigger_text,row_version FROM phase_item_state WHERE item_id=?", (item,))[0]

    def update(self, item, change, version=None, **kw):
        return self.mutate("update", item_id=item, set=change, expected_row_version=self.row(item)[3] if version is None else version, **kw)

    def fold_states(self):
        """{item: (state, home, trigger)} as the rulings fold answers it."""
        live = {(r["phase"], r["observation"]): r for r in self.service.snapshot()["observed"]}
        return {i["item_id"]: ((r := live.get((p["id"], i["acceptance"]))) and ("deferred" if r.get("deferred") else "checked") or "open",
                               r.get("home") if r else None, r.get("trigger") if r else None)
                for p in self.service.snapshot(include_board_keys=True)["phases"] for i in p["observations"]}

    def columns(self):
        return {i: tuple(r[:3]) for i, *r in self.log.phase_read("SELECT item_id,state,home,trigger_text FROM phase_item_state")}

    def test_the_state_rows_agree_with_the_rulings_fold_across_every_op_and_a_rebuild(self):
        self.legacy("defer", item_id="P16-9", home="h", trigger="t")
        self.legacy("undefer", item_id="P16-9")
        self.legacy("check", item_id="P16-9")
        self.legacy("amend", item_id="P16-9", fields={"name": "renamed"})                    # not a new requirement: the check stands
        self.legacy("amend", item_id="P16-8", fields={"acceptance": "new requirement"})      # a new requirement: its check is gone
        self.update("P16-10", {"state": "deferred", "home": "later", "trigger": "when"})
        self.assertEqual(self.columns(), self.fold_states())
        self.assertEqual(self.columns()["P12-5"], ("deferred", None, None))
        self.assertEqual((self.columns()["P16-9"][0], self.columns()["P16-8"][0]), ("checked", "open"))
        before = self.columns()
        self.log.transact(lambda tx: tx.run("UPDATE projection_checkpoints SET last_rowid=0 WHERE name='phase_state'"))
        self.log.close()
        self.log = db.Log(self.root / "fixture.db")                           # the refiled events change nothing
        self.assertEqual(self.columns(), before)
        self.log.transact(lambda tx: tx.run("DELETE FROM phase_item_state"))
        self.log.transact(lambda tx: tx.run("UPDATE projection_checkpoints SET last_rowid=0 WHERE name='phase_state'"))
        self.log.close()
        self.log = db.Log(self.root / "fixture.db")                           # a rebuild from nothing gives the same rows
        self.assertEqual(self.columns(), before)

    def test_every_row_change_bumps_the_row_version_and_a_stale_update_writes_nothing(self):
        version = self.row("P16-9")[3]
        self.legacy("check", item_id="P16-9")
        self.assertEqual(self.row("P16-9")[3], version + 1)
        head = self.log.head()
        with self.assertRaisesRegex(phases.PhaseError, "row moved"):
            self.update("P16-9", {"state": "open"}, version=version)
        self.assertEqual(self.log.head(), head)
        self.update("P16-9", {"state": "open"})
        self.assertEqual(self.row("P16-9")[:1], ("open",))

    def test_state_rules_checked_needs_evidence_deferred_needs_home_and_trigger_open_clears_them(self):
        self.update("P16-9", {"state": "checked"})
        self.assertIn("z9", [r["observation"] for r in self.service.snapshot()["observed"]])
        for bad in ({"state": "deferred"}, {"state": "deferred", "home": "h"}, {"home": "h"}, {"state": "maybe"}, {"bogus": 1}, {}):
            with self.subTest(bad=bad), self.assertRaises(phases.PhaseError):
                self.update("P16-10", bad)
        self.update("P16-10", {"state": "deferred", "home": "h", "trigger": "t"})
        self.assertEqual(self.row("P16-10")[:3], ("deferred", "h", "t"))
        self.update("P16-10", {"home": "h2"})                                  # an already-deferred row may edit its home alone
        self.assertEqual(self.row("P16-10")[1:3], ("h2", "t"))
        self.update("P16-10", {"state": "checked"})
        self.assertEqual(self.row("P16-10")[:3], ("checked", None, None))      # the history keeps the deferral; the row does not
        kinds = [r["kind"] for r in self.service.snapshot(item_id="P16-10")["history"]]
        self.assertEqual([k for k in kinds if k not in ("pass", "reopen")], ["add_item", "update", "update", "update"])      # derived rows come and go

    def test_changing_acceptance_on_a_checked_row_names_its_evidence_effect_and_state_is_order_independent(self):
        self.update("P16-9", {"state": "checked"})
        with self.assertRaisesRegex(phases.PhaseError, "requires evidence_effect"):
            self.update("P16-9", {"acceptance": "new text"})
        dropped = self.update("P16-10", {"name": "x"}, evidence_effect="keep")      # nothing to keep or invalidate: dropped and echoed, no longer refused
        self.assertIn("keep not applied", dropped["evidence_effect"])
        self.update("P16-9", {"acceptance": "new text"}, evidence_effect="invalidate")
        self.assertEqual(self.row("P16-9")[0], "open")
        self.assertNotIn("new text", [r["observation"] for r in self.service.snapshot()["observed"]])
        self.update("P16-9", {"state": "checked"})
        self.update("P16-9", {"acceptance": "newer", "name": "Kept"}, evidence_effect="keep")
        self.assertEqual(self.row("P16-9")[0], "checked")
        kept = [r for r in self.service.snapshot()["observed"] if r["observation"] == "newer"]
        self.assertEqual((len(kept), kept[0]["evidence_effect"]), (1, "keep"))
        self.update("P16-9", {"acceptance": "newest", "state": "deferred", "home": "h", "trigger": "t"}, evidence_effect="invalidate")
        self.assertEqual(self.row("P16-9")[:3], ("deferred", "h", "t"))      # an explicit state in the call wins over the reset

    def test_metadata_and_terms_edits_keep_the_live_proof_and_its_attribution_and_keep_names_both(self):
        self.update("P16-9", {"state": "checked"}, evidence="first walk")
        proof = [r for r in self.service.snapshot()["observed"] if r["observation"] == "z9"]
        self.update("P16-9", {"name": "Reworded", "description": "d2", "board_keys": ["oc#5"]}, evidence="typo fix")
        self.assertEqual([r for r in self.service.snapshot()["observed"] if r["observation"] == "z9"], proof)      # untouched
        self.assertEqual([r["evidence"] for r in self.service.snapshot(item_id="P16-9")["observed"]], ["first walk"])
        self.update("P16-9", {"acceptance": "new ask"}, evidence="same state, new ask", evidence_effect="keep")
        kept = next(r for r in self.service.snapshot()["observed"] if r["observation"] == "new ask")
        self.assertEqual((kept["evidence"], kept["original"]["evidence"], kept["live"]), ("same state, new ask", "first walk", "keep"))
        self.update("P16-10", {"state": "deferred", "home": "h", "trigger": "t"}, evidence="deferred then")      # this closes phase 16
        self.update("P16-10", {"home": "h2"}, evidence="moved the home")       # terms only: no state or requirement moved
        standing = next(r for r in self.service.snapshot()["observed"] if r["observation"] == "z10")
        self.assertEqual((standing["home"], standing["trigger"], standing["evidence"]), ("h2", "t", "deferred then"))
        self.assertEqual(self.service.snapshot(item_id="P16-10")["observed"], [standing])      # the selected view agrees

    def test_a_no_change_update_is_refused_and_an_edit_in_a_passed_phase_needs_no_reopen(self):
        head = self.log.head()
        with self.assertRaisesRegex(phases.PhaseError, "already holds"):
            self.update("P16-9", {"state": "open"})
        self.assertEqual(self.log.head(), head)
        self.update("P12-5", {"state": "checked"})                            # a built deferral keeps the phase passed
        self.update("P12-1", {"name": "Reworded"})                            # an edit that touches no evidence changes no status
        self.assertEqual((self.row("P12-5")[0], len(self.service.snapshot()["passed"])), ("checked", 1))
        self.update("P12-5", {"state": "open"})                               # an open row in a passed phase unpasses it by itself
        self.assertEqual(self.service.snapshot()["passed"], [])

    def test_an_update_that_observes_the_last_open_item_closes_the_phase_and_replays_whole(self):
        self.update("P16-9", {"state": "checked"})
        args = {"op": "update", "item_id": "P16-10", "set": {"state": "checked"}, "expected_row_version": self.row("P16-10")[3],
                "request_id": "same", "evidence": "walk", "authority": ["room:1"]}
        one = self.service.mutate("oc", 7, args)
        self.assertEqual(one["derived"], [{"phase_id": 16, "op": "pass"}])
        head = self.log.head()
        self.assertEqual(self.service.mutate("oc", 7, args), one)               # the replay answers the first result, writes nothing
        self.assertEqual(self.log.head(), head)


class Cutover(LedgerCase):
    """Derived pass, hold and the one cutover (orch ledger simplification S2). The fixture's phase 12 is passed by a legacy ruling
    and phase 16 has every row checked but no pass: the one phase the cutover has to name."""

    def setUp(self):
        super().setUp()
        self.imported()

    def passed(self):
        return sorted(p["phase"] for p in self.service.snapshot()["passed"])

    def test_the_cutover_names_exactly_the_phases_it_changes_and_passes_them_at_its_own_stamp(self):
        for bad in ([], [{"phase_id": 16, "action": "keep"}], [{"phase_id": 16, "action": "pass"}, {"phase_id": 12, "action": "pass"}], "all"):
            with self.subTest(bad=bad), self.assertRaisesRegex(phases.PhaseError, "dispositions"):
                self.mutate("cutover", dispositions=bad)
        self.assertEqual(self.passed(), [12])
        done = self.cut()
        self.assertEqual((self.passed(), done["derived"]), ([12, 16], [{"phase_id": 16, "op": "pass"}]))
        row = next(p for p in self.service.snapshot()["passed"] if p["phase"] == 16)
        self.assertEqual((row["derived"], row["by"], row["evidence"]), (True, "oc", "derived: fixture walk"))
        self.assertEqual(self.service.snapshot()["cutover"]["by"], "oc")
        with self.assertRaisesRegex(phases.PhaseError, "already done"):
            self.cut(())

    def test_a_held_disposition_keeps_the_phase_unpassed_and_releasing_the_hold_passes_it(self):
        self.cut(((16, "hold"),))
        view = self.service.snapshot()
        self.assertEqual((view["held"], self.passed()), ([16], [12]))
        out = self.mutate("hold", phase_id=16, held=False)
        self.assertEqual((out["derived"], self.passed(), self.service.snapshot()["held"]), ([{"phase_id": 16, "op": "pass"}], [12, 16], []))
        out = self.mutate("hold", phase_id=12, held=True)                       # a hold unpasses a passed phase, in the same transaction
        self.assertEqual((out["derived"], self.passed()), ([{"phase_id": 12, "op": "reopen"}], [16]))
        with self.assertRaisesRegex(phases.PhaseError, "already held"):
            self.mutate("hold", phase_id=12, held=True)
        with self.assertRaisesRegex(phases.PhaseError, "held true or false"):
            self.mutate("hold", phase_id=12, held="yes")

    def test_hold_and_the_legacy_pass_ops_have_their_turn_and_a_stale_hold_names_the_current_version(self):
        with self.assertRaisesRegex(phases.PhaseError, "cutover first"):
            self.mutate("hold", phase_id=16, held=True)
        self.cut()
        for op in ("pass", "reopen"):
            with self.subTest(op=op), self.assertRaisesRegex(phases.PhaseError, f"{op} has ended; .*hold"):
                self.mutate(op, phase_id=12)
        version = self.service.snapshot()["version"]
        head = self.log.head()
        with self.assertRaisesRegex(phases.PhaseError, f"stale expected_version \\(the ledger is at version {version}\\)"):
            self.mutate("hold", phase_id=16, held=True, expected_version=version - 1)
        with self.assertRaisesRegex(phases.PhaseError, "#derived"):
            self.mutate("hold", phase_id=16, held=True, request_id="mine#derived16")
        self.assertEqual(self.log.head(), head)

    def test_an_edit_settles_both_ends_of_a_move_in_one_transaction_and_a_replay_answers_the_whole_result(self):
        self.cut()
        self.mutate("add_item", phase_id=12, item_id="P12-6", fields={"name": "N", "description": "d", "acceptance": "z", "board_keys": []})
        self.assertEqual(self.passed(), [16])                                   # an open row in a passed phase unpasses it
        args = {"op": "update", "item_id": "P12-6", "set": {"phase_id": 16}, "expected_row_version": 1, "request_id": "move",
                "evidence": "walk", "authority": ["room:1"]}
        one = self.service.mutate("oc", 7, args)
        self.assertEqual(one["derived"], [{"phase_id": 12, "op": "pass"}, {"phase_id": 16, "op": "reopen"}])
        self.assertEqual(self.passed(), [12])
        head = self.log.head()
        self.assertEqual(self.service.mutate("oc", 7, args), one)               # the first final result: the last derived row's version and cursor
        self.assertEqual((self.log.head(), one["cursor"]), (head, head))
        self.set_state("P12-6", "checked")
        self.assertEqual(self.passed(), [12, 16])

    def test_editing_a_passed_phase_needs_no_reopen_and_a_deferred_row_stays_deferred(self):
        self.cut()
        row = self.log.phase_read("SELECT row_version FROM phase_item_state WHERE item_id='P12-1'")[0][0]
        out = self.mutate("update", item_id="P12-1", set={"state": "open"}, expected_row_version=row)
        self.assertEqual((out["derived"], self.passed()), ([{"phase_id": 12, "op": "reopen"}], [16]))
        columns = dict(self.log.phase_read("SELECT item_id,state FROM phase_item_state"))
        self.assertEqual((columns["P12-5"], columns["P16-8"]), ("deferred", "checked"))
        self.set_state("P12-1", "checked")
        self.assertEqual(self.passed(), [12, 16])
        self.assertEqual(sum(bool(r.get("deferred")) for r in self.service.snapshot()["observed"] if r["phase"] == 12), 1)

    def test_an_empty_phase_is_unpassed_and_a_phase_passes_when_its_only_row_is_checked(self):
        self.cut()
        before = self.log.head()
        self.mutate("add_phase", phase_id=17, fields={"name": "Empty"})
        self.assertEqual((self.passed(), self.log.head() - before), ([12, 16], 1))     # no derived row for a phase with no rows
        self.mutate("add_item", phase_id=17, item_id="P17-1", fields={"name": "N", "description": "d", "acceptance": "q", "board_keys": []})
        self.assertEqual(self.passed(), [12, 16])
        self.set_state("P17-1", "checked")
        self.assertEqual(self.passed(), [12, 16, 17])

    def test_as_of_before_the_cutover_is_the_legacy_ledger_and_after_it_the_derived_one_and_the_export_is_unchanged(self):
        before = self.log.head()
        self.cut()
        legacy = self.service.snapshot(before)
        self.assertEqual((self.passed(), [p["phase"] for p in legacy["passed"]], legacy["cutover"], legacy["held"]), ([12, 16], [12], None, []))
        self.assertEqual(self.service.snapshot(self.log.head()), self.service.snapshot())
        self.mutate("hold", phase_id=12, held=True)
        self.assertEqual(self.service.snapshot(self.log.head()), self.service.snapshot())
        exported = json.loads(self.service._outputs(self.service.snapshot())["canon/phases.json"])
        self.assertTrue({"held", "cutover", "version", "cursor", "export"}.isdisjoint(exported))
        self.assertEqual([r["phase"] for r in exported["passed"]], [16])

    def two_way(self, arc):
        """A second ledger on `arc`: phase 12 passed by a legacy ruling with an open row (the rows don't pass it) and phase 16
        passed by its rows only. -> (service, cut, update)."""
        source = copy.deepcopy(self.source)
        source["observed"] = [r for r in source["observed"] if r.get("observation") != "a"]
        service = phases.Ledger(self.log, self.store, arc, self.root)
        db.record(self.log, self.store, frm="jake", to=["room"], kind="say", arc=arc, body="authorization")
        ref = f"room:{self.log.head()}"
        service.import_data(source, self.mapping, {"sha256": "fixture"}, "oc", 7)
        n = [0]

        def write(**args):
            n[0] += 1
            return service.mutate("oc", 7, dict({"request_id": f"{arc}-{n[0]}", "authority": [ref], "evidence": "walk"}, **args))

        def cut(dispositions):
            return write(op="cutover", dispositions=[{"phase_id": p, "action": a} for p, a in dispositions],
                         expected_version=service.snapshot()["version"])

        def update(item, state):
            row = self.log.phase_read("SELECT row_version FROM phase_item_state WHERE arc=? AND item_id=?", (arc, item))[0][0]
            return write(op="update", item_id=item, set={"state": state}, expected_row_version=row)
        return service, cut, update

    def test_the_cutover_names_both_directions_exactly_and_each_direction_has_its_own_actions(self):
        service, cut, _ = self.two_way("U_arc")
        head = self.log.head()
        for bad in ([], [(16, "pass")], [(12, "reopen")], [(12, "pass"), (16, "pass")], [(12, "reopen"), (16, "reopen")],
                    [(12, "reopen"), (12, "hold"), (16, "pass")], [(12, "reopen"), (16, "pass"), (99, "hold")]):
            with self.subTest(bad=bad), self.assertRaisesRegex(phases.PhaseError, r"dispositions must name exactly.*rows pass \[16\].*don't pass \[12\]"):
                cut(bad)
        self.assertEqual(self.log.head(), head)
        out = cut([(12, "reopen"), (16, "pass")])
        view = service.snapshot()
        self.assertEqual((sorted(p["phase"] for p in view["passed"]), view["held"], out["derived"]),
                         ([16], [], [{"phase_id": 12, "op": "reopen"}, {"phase_id": 16, "op": "pass"}]))
        self.assertEqual(view["cutover"]["by"], "oc")

    def test_reopen_sets_no_flag_so_the_rows_pass_the_phase_later_and_hold_does_set_one(self):
        service, cut, update = self.two_way("V_arc")
        cut([(12, "reopen"), (16, "pass")])
        out = update("P12-1", "checked")                                       # the last open row: the rows now pass phase 12
        self.assertEqual((out["derived"], sorted(p["phase"] for p in service.snapshot()["passed"])), ([{"phase_id": 12, "op": "pass"}], [12, 16]))
        held, cut2, update2 = self.two_way("W_arc")
        out = cut2([(12, "hold"), (16, "hold")])
        view = held.snapshot()
        self.assertEqual((view["held"], view["passed"], out["derived"]), ([12, 16], [], [{"phase_id": 12, "op": "reopen"}]))
        self.assertNotIn("derived", update2("P12-1", "checked"))           # held: the rows alone don't pass it

    def test_an_empty_legacy_passed_phase_takes_reopen_too(self):
        source = copy.deepcopy(self.source)
        source["phases"].append({"id": 20, "name": "Empty", "observations": []})
        source["passed"].append({"phase": 20, "by": "oc", "at": "old", "evidence": "walk"})
        service = phases.Ledger(self.log, self.store, "X_arc", self.root)
        db.record(self.log, self.store, frm="jake", to=["room"], kind="say", arc="X_arc", body="authorization")
        args = {"op": "cutover", "expected_version": 1, "request_id": "x", "authority": [f"room:{self.log.head()}"], "evidence": "walk"}
        service.import_data(source, self.mapping, {"sha256": "fixture"}, "oc", 7)
        with self.assertRaisesRegex(phases.PhaseError, r"don't pass \[20\]"):
            service.mutate("oc", 7, dict(args, dispositions=[{"phase_id": 16, "action": "pass"}]))
        out = service.mutate("oc", 7, dict(args, dispositions=[{"phase_id": 16, "action": "pass"}, {"phase_id": 20, "action": "reopen"}]))
        self.assertEqual(out["derived"], [{"phase_id": 16, "op": "pass"}, {"phase_id": 20, "op": "reopen"}])

    def test_every_write_but_the_cutover_is_refused_on_a_ledger_without_one_and_reads_stay_open(self):
        self.imported()
        head = self.log.head()
        version = self.service.snapshot()["version"]
        for op, kw in (("add_phase", {"phase_id": 22, "fields": {"name": "N"}}), ("hold", {"phase_id": 16, "held": True}),
                       ("update", {"item_id": "P16-8", "set": {"state": "open"}, "expected_row_version": 1}),
                       ("add_item", {"phase_id": 16, "item_id": "P16-9", "fields": {"name": "N", "description": "d", "acceptance": "z", "board_keys": []}})):
            with self.subTest(op=op), self.assertRaisesRegex(phases.PhaseError, "^this ledger has not had its cutover; run the cutover first: phase op=cutover with dispositions"):
                self.mutate(op, **kw)
        self.assertEqual(self.log.head(), head)
        self.assertEqual((self.service.snapshot()["version"], self.service.history() is not None), (version, True))
        self.assertEqual(phases.UNCUT, "this ledger has not had its cutover; run the cutover first: phase op=cutover with dispositions ([] when no phase's "
                                       "status changes) before any other write")         # the string the install notice quotes

    def test_the_replay_lookup_of_derived_rows_carries_the_event_predicate_and_answers_the_same(self):
        self.imported()
        self.cut()
        self.mutate("add_item", phase_id=12, item_id="P12-6", fields={"name": "N", "description": "d", "acceptance": "z", "board_keys": []})
        args = {"op": "update", "item_id": "P12-6", "set": {"phase_id": 16}, "expected_row_version": self.row_version("P12-6"), "request_id": "move",
                "evidence": "walk", "authority": ["room:1"]}
        one = self.service.mutate("oc", 7, args)
        seen = []
        real = self.log.transact

        class Spy:
            def __init__(self, tx):
                self.tx = tx

            def __getattr__(self, name):
                return getattr(self.tx, name)

            def query(self, sql, *rest):
                seen.append(sql)
                return self.tx.query(sql, *rest)
        with patch.object(self.log, "transact", side_effect=lambda fn: real(lambda tx: fn(Spy(tx)))):
            self.assertEqual(self.service.mutate("oc", 7, args), one)
        lookup = [q for q in seen if "$.derived_from" in q]
        self.assertEqual(len(lookup), 1)
        self.assertIn("json_extract(meta_json,'$.event')='phase_rule'", lookup[0])


class ShowSelectors(LedgerCase):
    def setUp(self):
        super().setUp()
        self.imported()

    def test_item_selector_returns_its_definition_and_evidence_only(self):
        view = self.service.snapshot(item_id="P12-5")
        self.assertEqual(view["selected"], {"phase_id": 12, "item_id": "P12-5"})
        self.assertEqual([i["item_id"] for i in view["phases"][0]["observations"]], ["P12-5"])
        self.assertEqual(view["phases"][0]["gated"], self.source["phases"][0]["gated"])
        self.assertEqual(view["observed"], [self.source["observed"][1]])
        self.assertEqual(view["passed"], self.source["passed"])
        self.assertEqual([r["kind"] for r in view["history"]], ["pass", "defer"])
        full = self.service.snapshot()
        self.assertEqual((view["version"], view["cursor"], view["export"]), (full["version"], full["cursor"], full["export"]))

    def test_phase_selector_and_matching_pair(self):
        view = self.service.snapshot(phase_id=12)
        self.assertEqual([i["item_id"] for i in view["phases"][0]["observations"]], ["P12-1", "P12-5"])
        self.assertEqual(view["observed"], self.source["observed"][:2])
        self.assertEqual(self.service.snapshot(phase_id=16, item_id="P16-8")["observed"], [self.source["observed"][2]])
        self.assertEqual(self.service.snapshot(phase_id=16)["observed"], self.source["observed"][2:])

    def test_evidence_follows_amend_reopen_and_the_as_of_cursor(self):
        before = self.service.snapshot()["cursor"]
        self.legacy("amend", item_id="P16-8", fields={"acceptance": "new requirement"})
        self.assertEqual(self.service.snapshot(item_id="P16-8")["observed"], [])
        self.legacy("reopen", phase_id=12)
        view = self.service.snapshot(item_id="P12-1")
        self.assertEqual((view["passed"], [r["kind"] for r in view["history"]]), ([], ["pass", "check", "reopen"]))
        old = self.service.snapshot(before, item_id="P16-8")
        self.assertEqual(old["observed"], [self.source["observed"][2]])
        self.assertEqual(old["phases"][0]["observations"][0]["revision"], 1)

    def test_bad_selectors_are_refused_by_name_against_the_as_of_state(self):
        before = self.service.snapshot()["cursor"]
        self.legacy("add_item", phase_id=16, item_id="P16-9", fields={"name": "Later", "description": "d", "acceptance": "z", "board_keys": []})
        self.assertEqual(self.service.snapshot(item_id="P16-9")["selected"]["phase_id"], 16)
        for kwargs, text in (({"item_id": "P16-9", "cursor": before}, "unknown item_id"), ({"phase_id": 99}, "unknown phase_id"),
                             ({"item_id": "P12-1", "phase_id": 16}, "is in phase 12"), ({"phase_id": "12"}, "non-negative integer"),
                             ({"phase_id": True}, "non-negative integer"), ({"phase_id": -1}, "non-negative integer"), ({"item_id": "nope"}, "item id")):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(phases.PhaseError, text):
                self.service.snapshot(**kwargs)

    def test_unfiltered_show_is_unchanged_and_a_filtered_read_writes_nothing(self):
        head = self.log.head()
        view = self.service.snapshot()
        self.assertEqual(view["phases"], self.source["phases"])
        self.assertEqual(view["observed"], self.source["observed"])
        self.service.snapshot(item_id="P12-1")
        self.assertEqual((self.log.head(), self.service.snapshot()), (head, view))

    def test_tool_takes_the_selectors_on_show_only_and_the_file_service_refuses_them(self):
        room = mcp.Room(self.store, self.log, "T_arc")
        room.phase_ledger = self.service
        self.assertEqual(room.call("eng", "phase", {"op": "show", "item_id": "P12-1"})["selected"]["item_id"], "P12-1")
        with self.assertRaises(mcp.ToolError):
            room.call("eng", "phase", {"op": "history", "phase_id": 12})
        with self.assertRaises(mcp.ToolError):
            room.call("eng", "phase", {"op": "show", "item_id": "P99-1"})
        path = self.root / "phases.json"
        path.write_text(json.dumps(self.source))
        with self.assertRaisesRegex(phases.PhaseError, "no phase_id or item_id filter"):
            phases.FileLedger(self.store, "OTHER", self.root, "jade_lab", path).snapshot(phase_id=12)


class ToolGate(LedgerCase):
    def setUp(self):
        super().setUp()
        cfg = roomconfig.RoomConfig(chairs={name: roomconfig.Chair("codex", roles=(role,), arc=arc)
                                           for name, role, arc in (("oc", "OC", "T_arc"), ("eng", "ENG", "T_arc"), ("other", "OC", "other"))})
        old = roomconfig.freeze(cfg)
        self.addCleanup(roomconfig.freeze, old)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        self.room.phase_ledger = self.service
        self.ref = types.SimpleNamespace(generation=7, session_id="session", stopping=False, booting=False)
        import threading
        self.room.occupancy = types.SimpleNamespace(ref=lambda chair: self.ref, chair_lock=lambda chair: threading.RLock(),
                                                    lease_denies=lambda who, name: "not current")
        self.imported()

    def test_only_verified_current_own_arc_oc_can_write_reads_open(self):
        args = {"op": "cutover", "dispositions": [{"phase_id": 16, "action": "pass"}], "authority": ["room:1"], "evidence": "walk",
                "request_id": "x", "expected_version": 1}
        for who in ("oc", Principal("oc", 6, "current"), Principal("oc", 7, "prev"),
                    Principal("eng", 7, "current"), Principal("other", 7, "current")):
            with self.subTest(who=who), self.assertRaises(mcp.ToolError):
                self.room.call(who, "phase", args)
        self.assertEqual(self.room.call("eng", "phase", {"op": "show"})["version"], 1)
        self.room.call(Principal("oc", 7, "current"), "phase", args)
        self.assertEqual(sorted(p["phase"] for p in self.service.snapshot()["passed"]), [12, 16])

    def test_attribution_and_unknown_keys_are_not_caller_owned(self):
        who = Principal("oc", 7, "current")
        self.cut()
        args = {"op": "update", "item_id": "P16-8", "set": {"state": "open"}, "expected_row_version": 1, "authority": ["room:1"],
                "evidence": "walk", "request_id": "x"}
        for key in ("by", "at", "generation", "arc"):
            with self.assertRaises(mcp.ToolError):
                self.room.call(who, "phase", dict(args, **{key: "forged"}))
        self.room.call(who, "phase", args)
        row = [r for r in self.service.history() if r["kind"] == "update"][-1]["record"]
        self.assertEqual((row["by"], row["generation"]), ("oc", 7))
        self.assertNotEqual(row["at"], "old")


def other_room_file():
    """A non-tsar room's file as the real ones are: phase 0, observed records keyed by `acceptance` (one repeated), extra pass keys."""
    return {"_README": ["The DB ledger is tsar-only, so this file IS the ledger.", "Second line."], "spec": "plan.md",
            "phases": [{"id": 0, "name": "Zero", "observations": [{"name": "A", "description": "d", "acceptance": "a"},
                                                                  {"name": "B", "description": "d", "acceptance": "b"}]},
                       {"id": 1, "name": "One", "observations": [{"name": "C", "description": "d", "acceptance": "c"}],
                        "gated": [{"what": "later", "trigger": "t"}]}],
            "observed": [{"phase": 0, "acceptance": "a", "by": "oc", "at": "t", "evidence": "e1"},
                         {"phase": 0, "acceptance": "a", "by": "oc", "at": "t2", "evidence": "e2"},
                         {"phase": 0, "acceptance": "b", "by": "oc", "at": "t", "evidence": "e3"}],
            "passed": [{"phase": 1, "by": "oc", "at": "t", "evidence": "e", "session": "s", "changelog": "x/"}]}


class AdoptFile(LedgerCase):
    ARC = "OTHER"

    def setUp(self):
        super().setUp()
        self.repo = self.root / "other"
        self.path = self.repo / "canon/phases.json"
        self.path.parent.mkdir(parents=True)
        db.record(self.log, self.store, frm="jake", to=["room"], kind="say", arc=self.ARC, body="fixture authorization")
        self.owner_ref = f"room:{self.log.head()}"

    def boot(self, doc=None, raw=None, project="jade_lab", dev_room=False):
        if doc is not None or raw is not None:
            self.path.write_bytes(raw if raw is not None else json.dumps(doc).encode())
        return phases.service_for(self.log, self.store, self.ARC, self.repo, project, self.path, dev_room)

    def imports(self):
        return self.log.phase_read("SELECT COUNT(*) FROM events WHERE arc=? AND json_extract(meta_json,'$.event')='phase_import'", (self.ARC,))[0][0]

    def rule(self, ledger, op, **fields):
        self.counter += 1
        return ledger.mutate("oc", 7, {"op": op, "request_id": str(self.counter), "expected_version": ledger.snapshot()["version"],
                                      "authority": [self.owner_ref], "evidence": "walk", **fields})

    def test_the_file_is_adopted_whole_and_phase_zero_works(self):
        doc = other_room_file()
        ledger = self.boot(doc)
        self.assertIsInstance(ledger, phases.Ledger)
        view = ledger.snapshot()
        self.assertEqual(view["phases"], doc["phases"])
        self.assertEqual(view["observed"], [dict(r, observation=r["acceptance"]) for r in doc["observed"]])
        self.assertEqual(view["passed"], doc["passed"])
        self.assertEqual((view["spec"], view["_README"]), ("plan.md", [phases.DB_AUTHORITY_LINE, "Second line."]))
        source = self.log.phase_read("SELECT json_extract(meta_json,'$.payload.source.source_text'),"
                                     " json_extract(meta_json,'$.payload.source.counts') FROM events WHERE arc=?"
                                     " AND json_extract(meta_json,'$.event')='phase_import'", (self.ARC,))[0]
        self.assertEqual(json.loads(source[0]), doc)
        self.assertEqual(json.loads(source[1]), {"phases": 2, "items": 3, "observed": 3, "passed": 1, "gated": 1})
        self.assertEqual(ledger.snapshot(item_id="P0-1")["selected"], {"phase_id": 0, "item_id": "P0-1"})
        self.assertEqual(ledger.snapshot(phase_id=0)["phases"][0]["id"], 0)
        for op, kw in (("check", {"item_id": "P0-1"}), ("pass", {"phase_id": 0}), ("reopen", {"phase_id": 0})):
            legacy_ledger.rule(ledger, op, authority=[self.owner_ref], **kw)
        ledger.render(ledger.snapshot()["version"], "oc", 7)
        self.assertEqual(json.loads(self.path.read_bytes())["phases"][0]["id"], 0)
        self.assertTrue((self.repo / "canon/build-specs/The_Room_p6_Ledger/Phase-0.md").is_file())

    def test_a_later_boot_uses_the_db_and_never_rereads_the_file(self):
        ledger = self.boot(other_room_file())
        legacy_ledger.rule(ledger, "check", authority=[self.owner_ref], item_id="P0-1")
        ledger.render(ledger.snapshot()["version"], "oc", 7)
        version = ledger.snapshot()["version"]
        again = self.boot(raw=b"{ not json")
        self.assertIsInstance(again, phases.Ledger)
        self.assertEqual((again.snapshot()["version"], self.imports()), (version, 1))

    def test_a_missing_file_seeds_an_empty_ledger_and_an_unreadable_one_does_not(self):
        ledger = self.boot()
        view = ledger.snapshot()
        self.assertEqual((view["phases"], view["observed"], view["passed"], view["_README"]), ([], [], [], [phases.DB_AUTHORITY_LINE]))
        self.rule(ledger, "cutover", dispositions=[])
        self.rule(ledger, "add_phase", phase_id=0, fields={"name": "Zero"})
        self.log.close()
        self.log = db.Log(self.root / "fresh.db")
        self.path.write_bytes(b"{}")
        with patch.object(pathlib.Path, "read_bytes", side_effect=PermissionError):
            service = self.boot()
        self.assertIsInstance(service, phases.FileLedger)
        self.assertIn("unreadable", service.error)
        self.assertEqual(self.imports(), 0)

    def test_a_malformed_or_unreproduced_file_keeps_the_file_and_shows_why(self):
        twice = other_room_file()
        twice["passed"] = [{"phase": 1, "by": "oc", "evidence": "first"}, {"phase": 1, "by": "oc", "evidence": "second"}]
        clash = other_room_file()
        clash["observed"][0]["observation"] = "b"
        nulled, counted = other_room_file(), other_room_file()
        nulled["phases"][1]["gated"] = None       # null and an integer have no len(): the source-shape errors this guard catches
        counted["phases"][1]["gated"] = 3
        for raw in (b"{ not json", json.dumps(twice).encode(), json.dumps(clash).encode(), json.dumps(nulled).encode(),
                    json.dumps(counted).encode()):
            with self.subTest(raw=raw[:20]):
                service = self.boot(raw=raw)
                self.assertIsInstance(service, phases.FileLedger)
                service.poll()
                self.assertTrue(self.store.errors["phases"]["detail"].startswith("migration failed:"))
                self.assertEqual((self.path.read_bytes(), self.imports()), (raw, 0))
                with self.assertRaisesRegex(phases.PhaseError, "serves its file"):
                    service.import_manifest("x", "y", "oc", 7)

    def test_an_adopted_room_never_falls_back_to_its_file(self):
        ledger = self.boot(other_room_file())
        with patch.object(phases.Ledger, "snapshot", side_effect=phases.PhaseError("db unreadable")):
            service = self.boot(other_room_file())
            service.poll()
        self.assertIsInstance(service, phases.Ledger)
        self.assertEqual(self.store.errors["phases"]["detail"], "db unreadable")
        self.assertEqual(self.imports(), 1)

    def test_the_pinned_import_is_tsars_alone(self):
        with self.assertRaisesRegex(phases.PhaseError, "tsar's"):
            self.boot(other_room_file()).import_manifest("_scratch/import.json", "not a hash", "oc", 7)

    def test_a_stamped_room_named_tsar_adopts_its_file_and_a_later_boot_keeps_the_import(self):
        """P49-50c: the project name alone does not make the dev room; the caller's dev_room decides, so a Create-made tsar has a ledger."""
        doc = other_room_file()
        ledger = self.boot(doc, project="tsar", dev_room=False)
        self.assertIsInstance(ledger, phases.Ledger)
        self.assertEqual((ledger.snapshot()["phases"], self.imports()), (doc["phases"], 1))
        again = self.boot(raw=b"{ not json", project="tsar", dev_room=False)
        self.assertIsInstance(again, phases.Ledger)
        self.assertEqual((again.snapshot()["version"], self.imports()), (ledger.snapshot()["version"], 1))
        self.assertEqual(self.boot(project="tsar", dev_room=False).snapshot()["phases"], doc["phases"])

    def test_the_dev_room_still_needs_the_reviewed_import_and_never_adopts_a_file(self):
        ledger = self.boot(other_room_file(), project="tsar", dev_room=True)
        self.assertIsInstance(ledger, phases.Ledger)
        self.assertEqual(self.imports(), 0)
        with self.assertRaisesRegex(phases.PhaseError, "phase import is absent"):
            ledger.snapshot()

    def args(self, op, **fields):
        self.counter += 1
        return {"op": op, "request_id": f"r{self.counter}", "authority": [self.owner_ref], "evidence": "walk", **fields}

    def test_the_first_write_on_an_empty_ledger_cuts_it_over_with_the_write_and_a_replay_does_not_cut_twice(self):
        """G122: no phase and no ruling means no legacy status to dispose of, so the cutover is written with the first op, in its transaction."""
        ledger = self.boot()
        version, head = ledger.snapshot()["version"], self.log.head()
        item = {"name": "N", "description": "d", "acceptance": "z", "board_keys": []}
        with self.assertRaisesRegex(phases.PhaseError, "unknown phase_id"):                # the requested op refuses: neither event is written
            ledger.mutate("oc", 7, self.args("add_item", expected_version=version, phase_id=3, item_id="P3-1", fields=item))
        self.assertEqual((self.log.head(), ledger.snapshot()["cutover"]), (head, None))
        args = self.args("add_phase", expected_version=version, phase_id=1, fields={"name": "N"})
        out = ledger.mutate("oc", 7, args)
        self.assertEqual((out["cutover"], out["version"]), ("implicit", version + 2))
        view = ledger.snapshot()
        self.assertEqual(([p["id"] for p in view["phases"]], view["cutover"]["evidence"]), ([1], "implicit cutover of an empty ledger: walk"))
        self.assertEqual(ledger.mutate("oc", 7, args), out)
        self.assertEqual(self.log.phase_read("SELECT COUNT(*) FROM events WHERE arc=? AND json_extract(meta_json,'$.op')='cutover'", (self.ARC,))[0][0], 1)
        ledger.mutate("oc", 7, self.args("hold", expected_version=out["version"], phase_id=1, held=True))      # cut over now: the next write needs nothing more

    def test_a_goals_or_orders_directive_of_this_arc_is_authority_and_a_notification_or_another_arc_is_not(self):
        def event(frm="room", kind="system", arc=None, **meta):
            db.record(self.log, self.store, frm=frm, to=["room"], kind=kind, arc=arc or self.ARC, meta=meta, body="x")
            return f"room:{self.log.head()}"
        directive = {"event": "directive", "board": "goals", "op": "add", "key": "g1", "by": "orch"}
        ledger = self.boot()
        version = ledger.snapshot()["version"]
        for label, ref in (("a notification", event(kind="say", **dict(directive, event="directive_jake"))),
                           ("another arc", event(arc="X_arc", **directive)), ("a plain say", event(frm="orch", kind="say")),
                           ("an unknown board", event(**dict(directive, board="stuff"))), ("not the room's line", event(frm="orch", **directive))):
            with self.subTest(case=label), self.assertRaisesRegex(phases.PhaseError, "authority ref refused: room:[0-9]+ is (neither|on another)"):
                ledger.mutate("oc", 7, self.args("add_phase", expected_version=version, phase_id=1, fields={"name": "N"}, authority=[ref]))
        self.assertEqual(ledger.snapshot()["cutover"], None)
        for number, board in enumerate(("goals", "orders"), 1):
            ledger.mutate("oc", 7, self.args("add_phase", expected_version=ledger.snapshot()["version"], phase_id=number, fields={"name": "N"},
                                             authority=[event(**dict(directive, board=board))]))
        self.assertEqual([p["id"] for p in ledger.snapshot()["phases"]], [1, 2])


class Easier(LedgerCase):
    """G122: the phase tool tells the caller what to send, and still refuses everything it refused."""

    def setUp(self):
        super().setUp()
        self.imported()
        self.cut()

    def refused(self, pattern, op, **fields):
        head = self.log.head()
        with self.assertRaisesRegex(phases.PhaseError, pattern):
            self.mutate(op, **fields)
        self.assertEqual(self.log.head(), head)

    def test_a_call_with_no_request_id_gets_one_echoed_and_an_empty_one_is_still_refused(self):
        args = {"op": "hold", "phase_id": 16, "held": True, "expected_version": self.service.snapshot()["version"],
                "authority": ["room:1"], "evidence": "fixture walk"}
        out = self.service.mutate("oc", 7, args)
        self.assertRegex(out["request_id"], r"^ph-[0-9a-f]{16}$")
        self.assertEqual(self.service.mutate("oc", 7, dict(args, request_id=out["request_id"])), out)      # a retry with the echoed id dedupes, same answer
        self.refused("request_id requires a nonempty string", "hold", phase_id=16, held=False, request_id="")

    def test_each_refusal_says_what_to_send(self):
        version, row = self.service.snapshot()["version"], self.row_version("P16-8")
        hold = {"phase_id": 16, "held": True}
        self.refused(f"expected_version requires an integer; the ledger is at version {version}", "hold", expected_version=None, **hold)
        self.refused(f"you sent {version - 1}; nothing was written; re-read", "hold", expected_version=version - 1, **hold)
        self.refused(r"expected_row_version \(P16-8 is at row version [0-9]+\)", "update", item_id="P16-8", set={"state": "open"}, expected_row_version=None)
        self.refused("evidence requires a nonempty string: say what you checked", "hold", evidence="", **hold)
        self.refused(r'a list like \["room:1054435"\]', "hold", authority="room:1", **hold)
        self.refused("room:99999 is not a message in the log", "hold", authority=["room:99999"], **hold)
        self.refused("home and trigger belong to a deferred row: set state=deferred", "update", item_id="P16-8", set={"home": "x"}, expected_row_version=row)
        self.refused("a goal key such as G12 is not a board key", "add_item", phase_id=16, item_id="P16-9",
                     fields={"name": "N", "description": "d", "acceptance": "z", "board_keys": ["G12"]})

    def test_a_phase_id_inside_fields_is_the_phase_id_and_two_that_differ_are_refused(self):
        self.mutate("add_phase", fields={"name": "Inner", "phase_id": 30})
        self.assertIn(30, [p["id"] for p in self.service.snapshot()["phases"]])
        self.mutate("add_item", item_id="P30-1", fields={"name": "N", "description": "d", "acceptance": "z", "board_keys": [], "phase_id": 30})
        self.refused("phase_id is given twice and differs: 31 at the top, 32 in fields", "add_phase", phase_id=31, fields={"name": "N", "phase_id": 32})

    def test_an_evidence_effect_that_does_not_apply_is_dropped_and_echoed_and_a_bad_value_still_refuses(self):
        args = {"op": "update", "item_id": "P16-8", "set": {"description": "reworded"}, "evidence_effect": "keep", "request_id": "fx",
                "expected_row_version": self.row_version("P16-8"), "authority": ["room:1"], "evidence": "fixture walk"}
        out = self.service.mutate("oc", 7, args)
        self.assertIn("keep not applied", out["evidence_effect"])
        self.assertNotIn("evidence_effect", self.service.history()[-1]["record"])            # the record is what applied
        self.assertEqual(self.service.mutate("oc", 7, args), out)                            # a replay answers the notice too
        self.refused("evidence_effect must be invalidate or keep", "update", item_id="P16-8", set={"description": "again"},
                     evidence_effect="maybe", expected_row_version=self.row_version("P16-8"))

    def test_the_tool_description_lists_what_each_op_needs(self):
        text = mcp.Room.TOOLS["phase"]["description"]
        for part in ("request_id is optional", "Required per op", "add_phase: phase_id", "update: item_id, set, expected_row_version", "cutover: dispositions"):
            self.assertIn(part, text)


class RemoveAndRenumber(LedgerCase):
    """P32-1: an EMPTY, unheld phase can be removed or moved to a free number; anything else is refused by name and writes nothing."""

    def setUp(self):
        super().setUp()
        self.imported()
        self.cut()
        for pid in (20, 30, 40):
            self.mutate("add_phase", phase_id=pid, fields={"name": f"Phase {pid}"})

    def order(self):
        return self.log.phase_read("SELECT phase_id,ordinal FROM phase_defs ORDER BY ordinal")

    def refused(self, pattern, op, **fields):
        head = self.log.head()
        with self.assertRaisesRegex(phases.PhaseError, pattern):
            self.mutate(op, **fields)
        self.assertEqual(self.log.head(), head)

    def test_removing_a_middle_phase_leaves_no_gap_and_the_next_add_orders_right(self):
        before = self.log.head()
        out = self.mutate("remove_phase", phase_id=30)
        self.assertEqual(set(out), {"id", "version", "cursor"})
        self.assertEqual(self.order(), [(12, 0), (16, 1), (20, 2), (40, 3)])
        self.mutate("add_phase", phase_id=50, fields={"name": "Phase 50"})
        self.mutate("add_phase", phase_id=35, fields={"name": "Phase 35"})
        self.assertEqual(self.order(), [(12, 0), (16, 1), (20, 2), (35, 3), (40, 4), (50, 5)])
        self.assertEqual([p["id"] for p in self.service.snapshot(before)["phases"]], [12, 16, 20, 30, 40])      # as-of keeps it
        last = [r for r in self.service.history() if r["kind"] == "remove_phase"]
        self.assertEqual([(r["phase_id"], r["record"]["phase"]) for r in last], [(30, 30)])

    def test_renumber_moves_an_empty_phase_to_its_numeric_place_and_keeps_its_name(self):
        out = self.mutate("renumber", phase_id=40, new_phase_id=14)
        self.assertEqual(set(out), {"id", "version", "cursor"})
        self.assertEqual(self.order(), [(12, 0), (14, 1), (16, 2), (20, 3), (30, 4)])
        view = self.service.snapshot()
        self.assertEqual([(p["id"], p["name"]) for p in view["phases"]][1], (14, "Phase 40"))
        self.mutate("renumber", phase_id=14, new_phase_id=99)
        self.assertEqual(self.order(), [(12, 0), (16, 1), (20, 2), (30, 3), (99, 4)])
        row = [r for r in self.service.history() if r["kind"] == "renumber"][0]
        self.assertEqual((row["phase_id"], row["record"]["renumbered_to"]), (40, 14))

    def test_a_phase_with_items_a_held_phase_a_taken_number_and_a_missing_phase_are_refused_by_name(self):
        self.refused("phase 16 has 1 item.s.; only an empty phase can be removed", "remove_phase", phase_id=16)
        self.refused("phase 12 has 2 item.s.; only an empty phase can be renumbered", "renumber", phase_id=12, new_phase_id=13)
        self.mutate("hold", phase_id=30, held=True)
        self.refused("phase 30 is held", "remove_phase", phase_id=30)
        self.refused("phase 30 is held", "renumber", phase_id=30, new_phase_id=31)
        self.refused("phase 16 already exists", "renumber", phase_id=20, new_phase_id=16)
        self.refused("new_phase_id is the phase's own number", "renumber", phase_id=20, new_phase_id=20)
        self.refused("unknown phase_id", "remove_phase", phase_id=77)
        self.refused("phase_id requires", "renumber", phase_id=20)

    def test_a_replay_answers_the_same_and_the_tool_description_lists_both_ops(self):
        args = {"op": "remove_phase", "phase_id": 20, "request_id": "rm1", "expected_version": self.service.snapshot()["version"],
                "authority": ["room:1"], "evidence": "fixture walk"}
        first = self.service.mutate("oc", 7, args)
        self.assertEqual(self.service.mutate("oc", 7, args), first)
        self.assertEqual(self.order(), [(12, 0), (16, 1), (30, 2), (40, 3)])
        text = mcp.Room.TOOLS["phase"]["description"]
        self.assertIn("remove_phase: phase_id", text)
        self.assertIn("renumber: phase_id, new_phase_id", text)

    def test_rebuild_replays_a_removal_and_a_renumber(self):
        self.mutate("remove_phase", phase_id=30)
        self.mutate("renumber", phase_id=40, new_phase_id=14)
        expected, order = self.service.snapshot(), self.order()
        self.log.transact(lambda tx: [tx.run("DELETE FROM " + table) for table in ("phase_defs", "phase_items", "phase_rulings")])
        self.log.transact(lambda tx: tx.run("DELETE FROM projection_checkpoints WHERE name LIKE 'phase:%'"))
        self.log.transact(lambda tx: tx.run("UPDATE projection_checkpoints SET last_rowid=0 WHERE name='phase_ledger'"))
        self.log.close()
        self.log = db.Log(self.root / "fixture.db")
        self.service = phases.Ledger(self.log, self.store, "T_arc", self.root)
        self.assertEqual((self.service.snapshot(), self.order()), (expected, order))


if __name__ == "__main__":
    unittest.main()
