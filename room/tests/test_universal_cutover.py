"""P21-5 step 4: boot and anchor read the universal docs from the room's verified snapshot copy (ROOM_UNIVERSAL_SNAPSHOT), the
anchor keys them by logical name across a root change, and flag-off stays the legacy behavior (REV 471230, orch 471291)."""

import hashlib
import json
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import anchor, arcid, canon, config, db, roomconfig, universal_snapshot as snap
from room.store import Store
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule

FILER = json.dumps({"manifest_version": 1, "files": {}}).encode()
RULES, GOV, CORE = b"rules body\n", b"governor body\n", b"project canon body\n"


def set_of(rules=RULES, gov=GOV):
    return {"OWNER-RULES.md": rules, "The_Governor.md": gov, "BOOT.md": b"boot\n", snap.MANIFEST: FILER}


def read_line(i, path):
    raw = pathlib.Path(path).read_bytes()
    return f"READ {i} {pathlib.Path(path).as_posix()} sha256={hashlib.sha256(raw).hexdigest()} bytes={len(raw)}"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(mock.patch.stopall)
        self.root = pathlib.Path(os.path.realpath(tmp.name))       # /var is a link on macOS
        self.uni, self.fnd, self.manifests, self.copy = (self.root / n for n in ("universal", "foundation", "manifests", "copy"))
        for folder in (self.uni, self.fnd, self.manifests):
            folder.mkdir()
        for name, data in set_of().items():
            (self.uni / name).write_bytes(data)
        (self.fnd / "Coding_Harness_Canon.md").write_bytes(CORE)
        self.core = self.fnd / "Coding_Harness_Canon.md"
        mock.patch.object(config, "CANON_MANIFESTS", self.manifests).start()
        mock.patch.object(config, "UNIVERSAL_COPY", self.copy).start()
        mock.patch.dict(config.CANON_SOURCES, {config.PROJECT: {"universal": str(self.uni), "foundation": str(self.fnd)}}).start()
        real_project = arcid.project
        mock.patch.object(arcid, "project", side_effect=lambda arc: {"canon_foundation": str(self.fnd)}
                          if arc == config.ROOM_ARC else real_project(arc)).start()
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.parse(
            '[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\n')))
        self.ref = types.SimpleNamespace(generation=2, session_id="s2", booting=None, pending_ignition=None)
        self.turn = 5
        self.store = Store()
        self.log = db.Log(self.root / "room.db")
        self.addCleanup(self.log.close)
        self.service = anchor.Anchor(self.store, self.log, "T_arc",
                                     types.SimpleNamespace(ref=lambda chair: self.ref if chair == "oc" else None),
                                     types.SimpleNamespace(turn=lambda chair, session, generation: self.turn), lambda: ["oc"])

    def publish(self, **bodies):
        return snap.publish(self.copy, set_of(**bodies), "src", "2026-10-18T00:00:00Z")

    def snapshot_mode(self, on=True):
        mock.patch.object(config, "UNIVERSAL_SNAPSHOT", on).start()

    def manifest(self, rules, gov, extra=()):
        (self.manifests / "oc_g2.md").write_text("\n".join([read_line(1, rules), read_line(2, gov), read_line(3, self.core),
                                                            *extra]) + "\n", encoding="utf-8")

    def docs(self):
        return {d["name"]: d for d in self.service.serve("oc", 2, "s2")["docs"]}


class Anchor(Base):
    def test_fresh_snapshot_boot_serves_the_copy_whole(self):
        a = self.publish()
        self.snapshot_mode()
        folder = self.copy / a["id"]
        self.manifest(folder / "OWNER-RULES.md", folder / "The_Governor.md")
        served = self.docs()
        self.assertEqual(served["The_Governor.md"]["text"], GOV.decode())
        self.assertEqual(pathlib.Path(served["The_Governor.md"]["path"]), (folder / "The_Governor.md"))
        self.assertFalse(any(d["changed_since_boot"] for d in served.values()))

    def test_a_generation_booted_on_the_source_survives_the_flag_and_sees_changes_whole(self):
        self.manifest(self.uni / "OWNER-RULES.md", self.uni / "The_Governor.md")           # booted legacy
        self.publish()
        self.snapshot_mode()
        first = self.docs()
        self.assertFalse(first["The_Governor.md"]["changed_since_boot"], "same bytes at the new path: not a change")
        (self.uni / "The_Governor.md").write_bytes(b"source moved on\n")                  # today's source is NOT the boot hash
        self.publish(gov=b"governor v2\n")
        second = self.docs()
        self.assertEqual(second["The_Governor.md"]["text"], "governor v2\n")
        self.assertTrue(second["The_Governor.md"]["changed_since_boot"])
        self.assertEqual(second["The_Governor.md"]["boot_sha256"], hashlib.sha256(GOV).hexdigest())

    def test_boot_on_a_then_the_copy_moves_to_b_unchanged_bodies_stay_unchanged(self):
        a = self.publish()
        self.snapshot_mode()
        folder = self.copy / a["id"]
        self.manifest(folder / "OWNER-RULES.md", folder / "The_Governor.md")
        self.docs()
        self.publish(gov=b"governor v2\n")                                                # B: only the Governor differs
        self.turn = 6
        self.service.pass_()
        self.turn = 7
        again = self.docs()
        self.assertFalse(again["OWNER-RULES.md"]["changed_since_boot"])
        self.assertFalse(again["OWNER-RULES.md"]["needs_full"], "the path moved, the bytes did not")
        self.assertTrue(again["The_Governor.md"]["changed_since_boot"])
        self.assertEqual(again["The_Governor.md"]["text"], "governor v2\n")

    def test_a_due_anchor_names_a_hash_change_after_a_root_change(self):
        a = self.publish()
        self.snapshot_mode()
        folder = self.copy / a["id"]
        self.manifest(folder / "OWNER-RULES.md", folder / "The_Governor.md")
        self.service.serve("oc", 2, "s2")
        self.publish(gov=b"governor v2\n")
        self.turn = 6
        self.service.pass_()
        self.service.pass_()
        [due] = [e for e in self.store.all_events() if e["meta"].get("event") == "anchor_due"]
        self.assertIn("hash change in The_Governor.md", due["body"])

    def test_a_missing_or_altered_copy_refuses_and_never_reads_the_source(self):
        a = self.publish()
        self.snapshot_mode()
        folder = self.copy / a["id"]
        self.manifest(folder / "OWNER-RULES.md", folder / "The_Governor.md")
        (self.uni / "The_Governor.md").write_bytes(b"source is fine and different\n")
        (folder / "The_Governor.md").write_bytes(b"altered copy")
        with self.assertRaisesRegex(anchor.AnchorError, "universal snapshot"):
            self.service.serve("oc", 2, "s2")
        (self.copy / snap.POINTER).unlink()
        with self.assertRaisesRegex(anchor.AnchorError, "universal snapshot"):
            self.service.serve("oc", 2, "s2")

    def test_flag_off_refuses_a_snapshot_booted_manifest_by_name_not_a_silent_downgrade(self):
        a = self.publish()
        folder = self.copy / a["id"]
        self.manifest(folder / "OWNER-RULES.md", folder / "The_Governor.md")
        with self.assertRaisesRegex(anchor.AnchorError, "not under the universal source"):
            self.service.serve("oc", 2, "s2")

    def test_duplicate_foreign_and_lookalike_entries_are_refused_by_name(self):
        a = self.publish()
        self.snapshot_mode()
        folder = self.copy / a["id"]
        foreign = self.root / "foreign"
        foreign.mkdir()
        (foreign / "OWNER-RULES.md").write_bytes(RULES)
        lookalike = self.copy / "not-a-snapshot-id"
        lookalike.mkdir()
        (lookalike / "OWNER-RULES.md").write_bytes(RULES)
        for label, rules, extra, text in (
                ("duplicate", folder / "OWNER-RULES.md", [read_line(4, self.uni / "OWNER-RULES.md")], "more than one entry"),
                ("foreign same basename", foreign / "OWNER-RULES.md", [], "not under the universal source"),
                ("lookalike folder", lookalike / "OWNER-RULES.md", [], "not under the universal source")):
            with self.subTest(label):
                self.manifest(rules, folder / "The_Governor.md", extra)
                with self.assertRaisesRegex(anchor.AnchorError, text):
                    self.service.serve("oc", 2, "s2")


class Operation(Base):
    """REV 471809 / orch 471833: one pinned snapshot per operation, the anchor's freshness line, and provenance for a historical parent."""

    def test_an_anchor_serve_resolves_one_snapshot_and_says_which_and_that_freshness_is_unknown(self):
        a = self.publish()
        self.snapshot_mode()
        folder = self.copy / a["id"]
        self.manifest(folder / "OWNER-RULES.md", folder / "The_Governor.md")
        with mock.patch.object(snap, "current", wraps=snap.current) as current:
            served = self.service.serve("oc", 2, "s2")
        self.assertEqual(current.call_count, 1, "one resolution for every doc and the note")
        self.assertEqual(served["universal"]["id"], a["id"])
        self.assertEqual(served["universal"]["applied_utc"], "2026-10-18T00:00:00Z")
        self.assertIn("Freshness unknown", served["universal"]["freshness"])

    def test_a_flip_during_a_serve_cannot_mix_versions_or_mislabel_them(self):
        a = self.publish()
        self.snapshot_mode()
        folder = self.copy / a["id"]
        self.manifest(folder / "OWNER-RULES.md", folder / "The_Governor.md")
        real = snap.current

        def flip_after(root):
            got = real(root)
            if not getattr(flip_after, "flipped", False):
                flip_after.flipped = True
                self.publish(rules=b"rules B\n", gov=b"governor B\n")           # the pointer moves right after we pinned A
            return got

        with mock.patch.object(snap, "current", side_effect=flip_after):
            served = self.service.serve("oc", 2, "s2")
        texts = {d["name"]: d["text"] for d in served["docs"]}
        self.assertEqual((texts["OWNER-RULES.md"], texts["The_Governor.md"]), (RULES.decode(), GOV.decode()), "all of A")
        self.assertEqual(served["universal"]["id"], a["id"], "labelled with A's metadata")
        again = self.service.serve("oc", 2, "s2")                                # the next operation sees B, whole
        self.assertEqual({d["name"]: d["text"] for d in again["docs"]}["The_Governor.md"], "governor B\n")
        self.assertNotEqual(again["universal"]["id"], a["id"])

    def test_a_flip_during_a_manifest_build_labels_the_bytes_that_were_read(self):
        a = self.publish()
        self.snapshot_mode()
        real = snap.current
        calls = []

        def flip_after(root):
            got = real(root)
            calls.append(got["id"])
            if len(calls) == 1:
                self.publish(gov=b"governor B\n")
            return got

        with mock.patch.object(snap, "current", side_effect=flip_after):
            got = canon.manifest("kestrel", "oc", 3, sources={"universal": str(self.uni), "foundation": None})
        self.assertEqual(calls, [a["id"]], "one resolution for the entries and the note")
        text = pathlib.Path(got["path"]).read_text("utf-8")
        self.assertIn(f"Universal canon: snapshot {a['id']}", text)
        self.assertTrue(all(a["id"] in p for p in got["reads"]))

    def test_the_anchor_says_nothing_about_snapshots_in_legacy_mode(self):
        self.manifest(self.uni / "OWNER-RULES.md", self.uni / "The_Governor.md")
        self.assertNotIn("universal", self.service.serve("oc", 2, "s2"))

    def test_a_historical_parent_must_be_a_real_verified_version_without_a_link(self):
        a = self.publish()
        self.snapshot_mode()
        folder = self.copy / a["id"]
        fake = self.copy / "0123456789abcdef"                                    # an id-shaped folder that was never published
        fake.mkdir()
        (fake / "OWNER-RULES.md").write_bytes(RULES)
        (fake / "The_Governor.md").write_bytes(GOV)
        self.manifest(fake / "OWNER-RULES.md", fake / "The_Governor.md")
        with self.assertRaisesRegex(anchor.AnchorError, "not under the universal source"):
            self.service.serve("oc", 2, "s2")
        self.manifest(folder / "OWNER-RULES.md", folder / "The_Governor.md")      # the real one passes ...
        self.service.serve("oc", 2, "s2")
        real = canon.resolve.same_forms                                          # ... but not through a linked alias
        with mock.patch.object(canon.resolve, "same_forms",
                               side_effect=lambda p, *a: None if self.copy.as_posix().lower() in str(p).replace("\\", "/").lower()
                               else real(p, *a)):
            with self.assertRaisesRegex(anchor.AnchorError, "not under the universal source"):
                self.service.serve("oc", 2, "s2")
        self.publish(gov=b"governor B\n")                                        # a historical version damaged after boot
        (folder / "BOOT.md").write_bytes(b"damaged history")
        with self.assertRaisesRegex(anchor.AnchorError, "not under the universal source"):
            self.service.serve("oc", 2, "s2")


class Boot(Base):
    SOURCES = None

    def sources(self):
        return {"universal": str(self.uni), "foundation": None}

    def test_snapshot_mode_boots_from_the_copy_with_its_hashes_and_never_the_source(self):
        a = self.publish(rules=b"copy rules\n")
        self.snapshot_mode()
        entries = canon.entries_of("kestrel", self.sources())
        reads = [e for e in entries if e["role"] == "READ"]
        self.assertEqual([pathlib.Path(e["path"]).parent for e in reads], [self.copy / a["id"]] * 2)
        self.assertEqual(reads[0]["sha256"], hashlib.sha256(b"copy rules\n").hexdigest())
        self.assertTrue(all(pathlib.Path(e["path"]).parent == self.copy / a["id"] for e in entries if e["role"] == "INDEX"))

    def test_snapshot_mode_without_a_valid_copy_refuses_by_name(self):
        self.snapshot_mode()
        with self.assertRaisesRegex(canon.CanonError, "universal snapshot"):
            canon.entries_of("kestrel", self.sources())
        a = self.publish()
        (self.copy / a["id"] / "BOOT.md").write_bytes(b"x")
        with self.assertRaisesRegex(canon.CanonError, "universal snapshot"):
            canon.entries_of("kestrel", self.sources())

    def test_flag_off_is_the_source_exactly(self):
        self.publish(rules=b"copy rules\n")
        reads = [e for e in canon.entries_of("kestrel", self.sources()) if e["role"] == "READ"]
        self.assertEqual([pathlib.Path(e["path"]).parent for e in reads], [self.uni] * 2)
        self.assertEqual(reads[0]["sha256"], hashlib.sha256(RULES).hexdigest())

    def test_the_manifest_says_which_snapshot_and_that_freshness_is_unknown(self):
        a = self.publish()
        self.snapshot_mode()
        got = canon.manifest("kestrel", "oc", 3, sources=self.sources())
        text = pathlib.Path(got["path"]).read_text("utf-8")
        self.assertIn(f"Universal canon: snapshot {a['id']}", text)
        self.assertIn("Freshness unknown", text)

    def workspace(self, target):
        ws = self.root / "ws"
        ws.mkdir(exist_ok=True)
        (ws / "CLAUDE.md").write_text(f"@{pathlib.Path(target).as_posix()}\n", encoding="utf-8")
        return ws

    def test_import_in_snapshot_mode_needs_the_imported_files_bytes_to_equal_the_snapshot_body(self):
        self.publish()                                                                  # same RULES bytes as the source file
        self.snapshot_mode()
        ws = self.workspace(self.uni / "OWNER-RULES.md")
        entries = canon.entries_of("kestrel", self.sources(), workspace=ws, vendor="claude")
        self.assertEqual([e["role"] for e in entries if e["path"].endswith("OWNER-RULES.md") and e["role"] != "INDEX"], ["IMPORT"])
        (self.uni / "OWNER-RULES.md").write_bytes(b"the imported file moved on\n")
        entries = canon.entries_of("kestrel", self.sources(), workspace=ws, vendor="claude")
        self.assertEqual([e["role"] for e in entries if e["path"].endswith("OWNER-RULES.md") and e["role"] != "INDEX"], ["READ"])
        # another file named in CLAUDE.md, or none, is a READ too
        ws = self.workspace(self.root / "elsewhere" / "OWNER-RULES.md")
        entries = canon.entries_of("kestrel", self.sources(), workspace=ws, vendor="claude")
        self.assertEqual([e["role"] for e in entries if e["path"].endswith("OWNER-RULES.md") and e["role"] != "INDEX"], ["READ"])


if __name__ == "__main__":
    unittest.main()
