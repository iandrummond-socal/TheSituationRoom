import hashlib
import os
import pathlib
import tempfile
import threading
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from room import anchor, arcid, batches, bridge, canon, config, db, mcp, roomconfig
from room.store import Store
from room.tests import universal_fixture
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule


class AnchorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(os.path.realpath(self.tmp.name))       # /var is a link on macOS
        self.uni, self.fnd, self.manifests = root / "universal", root / "foundation", root / "manifests"
        for folder in (self.uni, self.fnd, self.manifests):
            folder.mkdir()
        self.paths = [self.uni / "OWNER-RULES.md", self.uni / "The_Governor.md",
                      self.fnd / "Coding_Harness_Canon.md"]
        for i, path in enumerate(self.paths):
            path.write_bytes(f"full canon body {i}\n".encode("utf-8"))
        lines = []
        for i, path in enumerate(self.paths, 1):
            raw = path.read_bytes()
            lines.append(f"READ {i} {path.as_posix()} sha256={hashlib.sha256(raw).hexdigest()} bytes={len(raw)}")
        (self.manifests / "oc_g2.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(config, "CANON_MANIFESTS", self.manifests).start()
        mock.patch.dict(config.CANON_SOURCES, {config.PROJECT: {"universal": str(self.uni),
                                                                "foundation": str(self.fnd)}}).start()
        # canon.project_for_arc takes the room arc's foundation from arcid.project, not from CANON_SOURCES (canon.py:38-40)
        real_project = arcid.project
        mock.patch.object(arcid, "project", side_effect=lambda arc: {"canon_foundation": str(self.fnd)}
                          if arc == config.ROOM_ARC else real_project(arc)).start()
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.parse(
            '[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\n'
            '[chairs.cc1]\nvendor = "claude"\nroles = ["ENG"]\n')))
        self.ref = types.SimpleNamespace(generation=2, session_id="s2", booting=None, pending_ignition=None)
        self.occupancy = types.SimpleNamespace(ref=lambda chair: self.ref if chair == "oc" else None)
        self.turn = 5
        self.activity = types.SimpleNamespace(turn=lambda chair, session, generation: self.turn)
        self.store = Store()
        self.log = db.Log(root / "room.db")
        self.addCleanup(self.log.close)
        self.service = anchor.Anchor(self.store, self.log, "T_arc", self.occupancy, self.activity,
                                     lambda: ["oc"])

    def test_full_current_bodies_even_unchanged_and_drift_flagged(self):
        first = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["text"] for d in first["docs"]],
                         [p.read_bytes().decode("utf-8") for p in self.paths])
        self.assertEqual([d["changed_since_boot"] for d in first["docs"]], [False] * 3)
        self.paths[1].write_bytes(b"changed full body\n")
        second = self.service.serve("oc", 2, "s2")
        self.assertEqual(second["docs"][1]["text"], "changed full body\n")
        self.assertTrue(second["docs"][1]["changed_since_boot"])
        self.assertEqual(second["docs"][1]["sha256"], hashlib.sha256(self.paths[1].read_bytes()).hexdigest())
        self.assertFalse(any("full canon body" in e["body"] or "changed full body" in e["body"]
                             for e in self.store.all_events()))

    def own_arc_of_another_project(self, paths, foundation):
        """A new room's daemon: ROOM_ID is not tsar, so ROOM_ARC is the project's own arc and the OC sits on it."""
        src = {"universal": str(self.uni), "foundation": foundation}
        mock.patch.dict(config.CANON_SOURCES, {"kestrel": src}).start()
        mock.patch.object(config, "PROJECT", "kestrel").start()
        mock.patch.object(config, "ROOM_ARC", "kestrel").start()
        mock.patch.object(arcid, "project", return_value={"canon_foundation": foundation, "project_name": "Kestrel"}).start()
        lines = [f"READ {i} {p.as_posix()} sha256={hashlib.sha256(p.read_bytes()).hexdigest()} bytes={p.stat().st_size}"
                 for i, p in enumerate(paths, 1)]
        (self.manifests / "oc_g2.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_another_projects_own_arc_serves_its_foundation_not_tsars_canon(self):
        project_doc = self.fnd / "Kestrel_Project_Canon.md"
        project_doc.write_bytes(b"kestrel canon\n")
        self.paths[2].unlink()                     # tsar's Coding_Harness_Canon is not in this room at all
        self.own_arc_of_another_project([*self.paths[:2], project_doc], str(self.fnd))
        served = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["name"] for d in served["docs"]], ["OWNER-RULES.md", "The_Governor.md", "Kestrel_Project_Canon.md"])
        self.assertEqual([d["mode"] for d in served["docs"]], ["full"] * 3)
        self.assertNotIn("missing", served)
        self.turn = 15
        self.service.pass_()
        self.service.pass_()
        [due] = self.dues()
        self.assertIn("all 3 docs, the card or each whole body", due["body"])
        self.assertNotIn("MISSING", due["body"])

    def test_an_unconfigured_foundation_is_named_in_the_serve_and_the_due_message(self):
        self.own_arc_of_another_project(self.paths[:2], None)
        served = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["name"] for d in served["docs"]], ["OWNER-RULES.md", "The_Governor.md"])
        self.assertIn("no foundation canon is configured for kestrel", served["missing"])
        self.turn = 15
        self.service.pass_()
        self.service.pass_()
        [due] = self.dues()
        self.assertIn("MISSING: no foundation canon is configured for kestrel", due["body"])

    def project_card(self, arc="kestrel", review="PASS REV room:1", names=None):
        folder = self.fnd.parent / "anchors" / arc
        folder.mkdir(parents=True, exist_ok=True)
        card = folder / "Anchor_Card.md"
        names = names or ("OWNER-RULES.md", "The_Governor.md", "Kestrel_Project_Canon.md")
        paths = [self.uni / "OWNER-RULES.md", self.uni / "The_Governor.md",
                 self.fnd / "Kestrel_Project_Canon.md"]
        sources = "".join(f"  {name}: {hashlib.sha256(path.read_bytes()).hexdigest()}\n"
                          for name, path in zip(names, paths))
        card.write_text(f"---\nreview: {review}\nsources:\n{sources}---\n# reviewed card\n", encoding="utf-8")
        return card

    def test_another_room_uses_its_own_reviewed_card_and_source_keys(self):
        project_doc = self.fnd / "Kestrel_Project_Canon.md"
        project_doc.write_bytes(b"kestrel canon\n")
        self.own_arc_of_another_project([*self.paths[:2], project_doc], str(self.fnd))
        card = self.project_card()
        first = self.service.serve("oc", 2, "s2")
        self.assertEqual(first["docs"][0]["path"], str(card))
        self.assertEqual([d["mode"] for d in first["docs"]], ["card"] * 4)
        self.assertEqual(first["total_bytes"], card.stat().st_size)
        project_doc.write_bytes(b"changed kestrel canon\n")
        self.project_card()                          # a newly matching card cannot cover unapplied source bytes
        second = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["mode"] for d in second["docs"]], ["card", "card", "card", "full"])
        third = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["mode"] for d in third["docs"]], ["full"] * 3)

    def test_project_card_key_mismatch_and_bad_or_missing_card_fall_back_to_full(self):
        project_doc = self.fnd / "Kestrel_Project_Canon.md"
        project_doc.write_bytes(b"kestrel canon\n")
        self.own_arc_of_another_project([*self.paths[:2], project_doc], str(self.fnd))
        self.assertEqual([d["mode"] for d in self.service.serve("oc", 2, "s2")["docs"]], ["full"] * 3)
        self.project_card(names=("OWNER-RULES.md", "The_Governor.md", "Wrong.md"))
        second = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["mode"] for d in second["docs"]], ["card", "card", "card", "full"])
        self.project_card(review="pending REV")
        third = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["mode"] for d in third["docs"]], ["full"] * 3)
        self.assertIsNone(self.service._card_path("../other"))
        self.assertIsNone(self.service._card_path("missing"))

    def test_the_serve_reports_the_cards_state_and_whether_this_anchor_served_it(self):
        """P46-10: a starter or pending card is never served, so only this key tells the OC it exists and where its review stands."""
        project_doc = self.fnd / "Kestrel_Project_Canon.md"
        project_doc.write_bytes(b"kestrel canon\n")
        self.own_arc_of_another_project([*self.paths[:2], project_doc], str(self.fnd))
        self.assertEqual(self.service.serve("oc", 2, "s2")["card"], {"state": "absent", "review": None, "served": False})
        self.project_card(review="starter, unreviewed")
        second = self.service.serve("oc", 2, "s2")
        self.assertEqual(second["card"], {"state": "starter", "review": "starter, unreviewed", "served": False})
        self.assertEqual([d["mode"] for d in second["docs"]], ["full"] * 3)
        self.project_card()
        third = self.service.serve("oc", 2, "s2")                         # anchor 3 is the backstop: all whole, the card unused
        self.assertEqual(third["card"], {"state": "reviewed", "review": "PASS REV room:1", "served": False})
        fourth = self.service.serve("oc", 2, "s2")
        self.assertEqual(fourth["card"], {"state": "reviewed", "review": "PASS REV room:1", "served": True})
        self.assertEqual([d["mode"] for d in fourth["docs"]], ["card"] * 4)
        project_doc.write_bytes(b"changed kestrel canon\n")                  # the PASS card no longer matches the file
        fifth = self.service.serve("oc", 2, "s2")
        self.assertEqual(fifth["card"]["state"], "stale")

    def test_hosted_steward_card_uses_keys_relative_to_its_foundation(self):
        steward = self.fnd.parent / "steward"
        steward.mkdir()
        docs = [steward / "The_Steward.md", steward / "Steward_Charter.md"]
        for path in docs:
            path.write_text(path.name + "\n", encoding="utf-8")
        paths = [*self.paths[:2], *docs]
        (self.manifests / "oc_g2.md").write_text(
            "\n".join(self.read_line(i, path) for i, path in enumerate(paths, 1)) + "\n", encoding="utf-8")
        previous = roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "oc": roomconfig.Chair("claude", roles=("OC",), arc="steward")}))
        self.addCleanup(roomconfig.freeze, previous)
        mock.patch.object(arcid, "project", return_value={"canon_foundation": str(steward),
                                                          "project_name": "Steward"}).start()
        card = steward.parent / "anchors" / "steward" / "Anchor_Card.md"
        card.parent.mkdir(parents=True)
        sources = "".join(f"  {path.name}: {hashlib.sha256(path.read_bytes()).hexdigest()}\n" for path in paths)
        card.write_text("---\nreview: PASS REV room:1\nsources:\n" + sources + "---\n# Steward card\n")
        result = self.service.serve("oc", 2, "s2")
        self.assertEqual(result["docs"][0]["path"], str(card))
        self.assertEqual([d["name"] for d in result["docs"][1:]],
                         ["OWNER-RULES.md", "The_Governor.md", "The_Steward.md", "Steward_Charter.md"])
        self.assertEqual([d["mode"] for d in result["docs"]], ["card"] * 5)

    def import_line(self, path, via="C:/ws/CLAUDE.md"):
        return f"IMPORT {path.as_posix()} sha256={hashlib.sha256(path.read_bytes()).hexdigest()} " \
               f"bytes={path.stat().st_size} via={via} via_sha256={'a' * 64}"

    def read_line(self, i, path):
        return f"READ {i} {path.as_posix()} sha256={hashlib.sha256(path.read_bytes()).hexdigest()} bytes={path.stat().st_size}"

    def own_room_manifest(self, identity, sop=None):
        """R27: the real non-tsar boot shape: IMPORT rules, the chair's identity and sop, the Governor, the foundation, the context."""
        project_doc, context = self.fnd / "Kestrel_Project_Canon.md", self.manifests / "oc_g2_context.md"
        project_doc.write_bytes(b"kestrel canon\n")
        context.write_bytes(b"context\n")
        sop = sop or self.manifests / "oc_g2_sop.md"
        for path in (self.manifests / "oc_g2_identity.md", sop):
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(path.name.encode() + b"\n")
        self.own_arc_of_another_project(self.paths[:2], str(self.fnd))
        lines = [self.import_line(self.paths[0]), self.read_line(1, identity), self.read_line(2, sop),
                 self.read_line(3, self.paths[1]), self.read_line(4, project_doc), self.read_line(5, context)]
        (self.manifests / "oc_g2.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_the_chairs_own_identity_and_sop_reads_may_sit_between_the_import_and_the_governor(self):
        self.own_room_manifest(self.manifests / "oc_g2_identity.md")
        served = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["name"] for d in served["docs"]], ["OWNER-RULES.md", "The_Governor.md", "Kestrel_Project_Canon.md"])
        self.assertEqual([d["mode"] for d in served["docs"]], ["full"] * 3)

    def test_only_this_chairs_and_generations_files_under_the_manifests_are_exempt(self):
        other_gen, elsewhere = self.manifests / "oc_g1_identity.md", self.fnd.parent / "oc_g2_identity.md"
        elsewhere.write_bytes(b"elsewhere\n")
        other_gen.write_bytes(b"older\n")
        for label, identity in (("another generation", other_gen), ("another folder", elsewhere)):
            self.own_room_manifest(identity)
            with self.assertRaises(anchor.AnchorError, msg=label) as caught:
                self.service.serve("oc", 2, "s2")
            self.assertIn("not first in boot order", str(caught.exception), label)
        self.own_room_manifest(self.manifests / "oc_g2_identity.md", sop=self.manifests / "oc_g2_sop.md.bak")
        with self.assertRaises(anchor.AnchorError):
            self.service.serve("oc", 2, "s2")

    def test_an_imported_the_owner_rules_is_served_whole_and_marked_import(self):
        (self.manifests / "oc_g2.md").write_text("\n".join([
            self.import_line(self.paths[0]), self.read_line(1, self.paths[1]), self.read_line(2, self.paths[2])]) + "\n")
        first = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["name"] for d in first["docs"]], ["OWNER-RULES.md", "The_Governor.md", "Coding_Harness_Canon.md"])
        self.assertEqual([d["boot_coverage"] for d in first["docs"]][:2], ["import", "full"])
        self.assertEqual(first["docs"][0]["text"], self.paths[0].read_bytes().decode("utf-8"))
        self.assertFalse(first["docs"][0]["changed_since_boot"])
        self.paths[0].write_bytes(b"owner rules changed\n")
        self.assertTrue(self.service.serve("oc", 2, "s2")["docs"][0]["changed_since_boot"])

    def test_an_imported_universal_keeps_a_non_tsar_foundation_offset(self):
        project_doc = self.fnd / "Kestrel_Project_Canon.md"
        project_doc.write_bytes(b"kestrel canon\n")
        self.paths[2].unlink()
        self.own_arc_of_another_project([*self.paths[:2], project_doc], str(self.fnd))
        (self.manifests / "oc_g2.md").write_text("\n".join([
            self.import_line(self.paths[0]), self.read_line(1, self.paths[1]), self.read_line(2, project_doc)]) + "\n")
        served = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["name"] for d in served["docs"]], ["OWNER-RULES.md", "The_Governor.md", "Kestrel_Project_Canon.md"])
        self.assertEqual([d["boot_coverage"] for d in served["docs"]], ["import", "full", "full"])

    def test_import_is_refused_for_anything_but_the_owner_rules_or_beside_a_read_of_it(self):
        manifest = self.manifests / "oc_g2.md"
        manifest.write_text("\n".join([self.read_line(1, self.paths[0]), self.import_line(self.paths[1]),
                                       self.read_line(2, self.paths[2])]) + "\n")
        with self.assertRaisesRegex(anchor.AnchorError, "IMPORT is only valid"):
            self.service.serve("oc", 2, "s2")
        manifest.write_text("\n".join([self.import_line(self.paths[0]), self.read_line(1, self.paths[0]),
                                       self.read_line(2, self.paths[1]), self.read_line(3, self.paths[2])]) + "\n")
        with self.assertRaisesRegex(anchor.AnchorError, "duplicate READ"):
            self.service.serve("oc", 2, "s2")
        manifest.write_text("\n".join([self.import_line(self.paths[0]).replace(" via_sha256=" + "a" * 64, ""),
                                       self.read_line(1, self.paths[1]), self.read_line(2, self.paths[2])]) + "\n")
        with self.assertRaisesRegex(anchor.AnchorError, "line 1 is a malformed IMPORT entry"):
            self.service.serve("oc", 2, "s2")

    def test_a_folder_name_with_spaces_reads_and_imports_by_its_whole_path(self):
        """walk-005: the guest's universal folder was "Her Stuff"; the \\S+ path group dropped its READ and IMPORT lines and the anchor said missing READ."""
        spaced = self.uni.parent / "Her Stuff"
        spaced.mkdir()
        docs = [spaced / "OWNER-RULES.md", spaced / "The_Governor.md"]
        for doc in docs:
            doc.write_bytes(f"spaced {doc.name}\n".encode("utf-8"))
        mock.patch.dict(config.CANON_SOURCES, {config.PROJECT: {"universal": str(spaced), "foundation": str(self.fnd)}}).start()
        manifest = self.manifests / "oc_g2.md"
        prose = ["Read each READ file below, in full and in order.", "", "INDEX C:/Her Stuff/x.md :: an index line :: fetch universal x.md"]
        manifest.write_text("\n".join(prose + [self.read_line(1, docs[0]), self.read_line(2, docs[1]), self.read_line(3, self.paths[2])]) + "\n", encoding="utf-8")
        served = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["text"] for d in served["docs"]][:2], ["spaced OWNER-RULES.md\n", "spaced The_Governor.md\n"])
        self.assertEqual([d["boot_coverage"] for d in served["docs"]], ["full", "full", "full"])
        manifest.write_text("\n".join([self.import_line(docs[0], via="C:/Her Stuff/My Project/CLAUDE.md"), self.read_line(1, docs[1]),
                                       self.read_line(2, self.paths[2])]) + "\n", encoding="utf-8")
        served = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["boot_coverage"] for d in served["docs"]], ["import", "full", "full"])
        self.assertEqual(served["docs"][0]["text"], "spaced OWNER-RULES.md\n")

    def test_a_manifest_entry_line_that_does_not_parse_is_refused_by_name_not_dropped(self):
        """A READ or IMPORT line with a bad tail used to vanish and surface as a later missing READ; prose and INDEX lines stay ignored."""
        manifest, good = self.manifests / "oc_g2.md", [self.read_line(2, self.paths[1]), self.read_line(3, self.paths[2])]
        for label, line, kind in (("short sha", f"READ 1 {self.paths[0].as_posix()} sha256={'0' * 63} bytes=1", "READ"),
                                  ("no bytes", self.read_line(1, self.paths[0]).rsplit(" bytes=", 1)[0], "READ"),
                                  ("no via_sha256", self.import_line(self.paths[0]).replace(" via_sha256=" + "a" * 64, ""), "IMPORT"),
                                  ("short via_sha256", self.import_line(self.paths[0]).replace("a" * 64, "a" * 63), "IMPORT")):
            manifest.write_text("\n".join(["a prose line", line] + good) + "\n", encoding="utf-8")
            with self.subTest(label), self.assertRaisesRegex(anchor.AnchorError, f"manifest .*oc_g2.md: line 2 is a malformed {kind} entry"):
                self.service.serve("oc", 2, "s2")

    def test_missing_manifest_or_read_names_failure(self):
        (self.manifests / "oc_g2.md").unlink()
        with self.assertRaisesRegex(anchor.AnchorError, "manifest .*oc_g2.md"):
            self.service.serve("oc", 2, "s2")
        (self.manifests / "oc_g2.md").write_text("READ 1 bad sha256=" + "0" * 64 + " bytes=1\n")
        with self.assertRaisesRegex(anchor.AnchorError, "missing READ .*OWNER-RULES.md"):
            self.service.serve("oc", 2, "s2")

    def stub_foundation(self):
        """P49-34: the bundled room is id tsar on a person's clone, whose foundation holds scaffold stubs and no Coding_Harness_Canon.md; the
        boot manifest lists what is there."""
        stub = self.fnd / "TSaR_Project_Canon.md"
        stub.write_bytes(b"scaffold stub\n")
        self.paths[2].unlink()
        lines = [f"READ {i} {p.as_posix()} sha256={hashlib.sha256(p.read_bytes()).hexdigest()} bytes={p.stat().st_size}"
                 for i, p in enumerate([*self.paths[:2], stub], 1)]
        (self.manifests / "oc_g2.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_a_stub_foundation_serves_and_nudges_by_the_generic_path_not_missing_read(self):
        self.stub_foundation()
        served = self.service.serve("oc", 2, "s2")
        self.assertEqual([d["name"] for d in served["docs"]], ["OWNER-RULES.md", "The_Governor.md", "TSaR_Project_Canon.md"])
        self.assertEqual([d["mode"] for d in served["docs"]], ["full"] * 3)
        self.turn = 15
        self.service.pass_()
        self.service.pass_()
        [due] = self.dues()
        self.assertIn("all 3 docs", due["body"])
        self.assertNotIn("anchor_chairs", self.store.errors)

    def test_an_absent_or_unset_foundation_is_not_tsars_and_never_raises(self):
        for foundation in (None, str(self.fnd / "nowhere")):
            with self.subTest(foundation=foundation):
                with mock.patch.object(arcid, "project", return_value={"canon_foundation": foundation}):
                    self.assertFalse(anchor._is_tsar(config.ROOM_ARC))
        self.assertTrue(anchor._is_tsar(config.ROOM_ARC))                # the index is present in this room's own foundation

    def dues(self, store=None):
        return [e for e in (store or self.store).all_events() if e["meta"].get("event") == "anchor_due"]

    def reading(self, used, age_s=0, store=None):
        at = datetime.now(timezone.utc) - timedelta(seconds=age_s)
        (store or self.store).set_roster([{"chair": "oc", "session_id": "s2", "context": {"used": used, "read_at": at.isoformat()}}])

    def test_no_reading_falls_back_to_turns_since_the_serve_and_never_repeats_after_it(self):
        self.turn = 1
        self.service.pass_()
        self.turn = 10
        self.service.pass_()
        self.assertEqual(self.dues(), [])
        self.turn = 11
        self.service.pass_()
        self.service.pass_()
        [due] = self.dues()
        self.assertIn("fallback", due["body"])
        restored = Store()
        db.replay(self.log, restored)
        anchor.Anchor(restored, self.log, "T_arc", self.occupancy, self.activity, lambda: ["oc"]).pass_()
        self.assertEqual(len(self.dues(restored)), 1)
        self.service.serve("oc", 2, "s2")                      # the fallback turn count restarts AT the serve (REV 163728)
        self.service.pass_()
        self.turn = 20
        self.service.pass_()
        self.assertEqual(len(self.dues()), 1)
        self.turn = 21
        self.service.pass_()
        self.assertEqual([d["meta"]["bucket"] for d in self.dues()], [1, 2])

    def test_growth_trigger_baseline_after_serve_and_reset_on_a_falling_or_stale_reading(self):
        self.reading(100_000)
        self.service.pass_()                                    # the baseline
        self.reading(100_000 + anchor.GROWTH_TOKENS - 1)
        self.service.pass_()
        self.assertEqual(self.dues(), [])
        self.reading(100_000 + anchor.GROWTH_TOKENS)
        self.service.pass_()
        [due] = self.dues()
        self.assertIn(f"growth {anchor.GROWTH_TOKENS} tokens", due["body"])
        self.assertNotIn("5/5", due["body"])
        self.service.serve("oc", 2, "s2")
        self.turn += 1                                          # the serve's own turn takes no baseline
        self.reading(400_000, age_s=-1)                         # read after the serve
        self.service.pass_()                                    # the first observation after the serve is the baseline
        self.reading(400_000 + anchor.GROWTH_TOKENS - 1, age_s=-1)
        self.service.pass_()
        self.assertEqual(len(self.dues()), 1)
        self.reading(50_000, age_s=-1)                          # a handoff or compaction: the baseline falls with it
        self.service.pass_()
        self.reading(50_000 + anchor.GROWTH_TOKENS - 1, age_s=-1)
        self.service.pass_()
        self.assertEqual(len(self.dues()), 1)
        self.reading(50_000 + anchor.GROWTH_TOKENS, age_s=-1)
        self.service.pass_()
        self.assertEqual(len(self.dues()), 2)

    def restarted(self):
        """A daemon restart: a new Anchor on a store replayed from the same log."""
        restored = Store()
        db.replay(self.log, restored)
        return restored, anchor.Anchor(restored, self.log, "T_arc", self.occupancy, self.activity, lambda: ["oc"])

    def test_a_reading_from_before_the_serve_is_no_baseline_even_across_a_restart(self):
        """P23-112: the statusline lags the anchor result, so the first reading after a serve can predate the anchor."""
        for restart in (False, True):
            with self.subTest(restart=restart):
                self.setUp()
                store, service = self.store, self.service
                after = 100_000 + anchor.GROWTH_TOKENS - 20_000           # the anchor's 40k plus 20k of other growth
                self.reading(100_000, age_s=5)                  # taken before the anchor entered context
                service.serve("oc", 2, "s2")
                if restart:
                    store, service = self.restarted()
                    self.reading(100_000, age_s=5, store=store)
                service.pass_()                                 # the pre-serve reading must not become the baseline
                self.turn += 1
                self.reading(after, age_s=-1, store=store)
                service.pass_()                                 # the first post-serve reading is the baseline
                self.reading(after + anchor.GROWTH_TOKENS - 1, age_s=-1, store=store)
                service.pass_()
                self.assertEqual(self.dues(store), [])
                self.reading(after + anchor.GROWTH_TOKENS, age_s=-1, store=store)
                service.pass_()                                 # 60k of growth after the post-serve baseline still fires
                [due] = self.dues(store)
                self.assertIn(f"growth {anchor.GROWTH_TOKENS} tokens", due["body"])

    def test_no_baseline_or_growth_inside_the_serves_own_turn_and_one_after_it(self):
        """orch#257: a reading stamped after the serve but still in its turn can predate the payload; it must neither
        baseline nor feed growth, across a restart too. The next turn baselines and 60k of growth still fires."""
        for restart in (False, True):
            with self.subTest(restart=restart):
                self.setUp()
                store, service = self.store, self.service
                self.service.serve("oc", 2, "s2")
                if restart:
                    store, service = self.restarted()
                for used in (100_000, 100_000 + anchor.GROWTH_TOKENS + 1):     # low, then high: both inside the serve's turn
                    self.reading(used, age_s=-1, store=store)
                    service.pass_()
                self.assertEqual(self.dues(store), [])
                self.turn += 1
                self.reading(100_000, age_s=-1, store=store)
                service.pass_()                                 # the baseline
                self.assertEqual(self.dues(store), [])
                self.reading(100_000 + anchor.GROWTH_TOKENS, age_s=-1, store=store)
                service.pass_()
                [due] = self.dues(store)
                self.assertIn(f"growth {anchor.GROWTH_TOKENS} tokens", due["body"])

    def test_a_source_change_is_due_with_no_usable_reading_after_a_serve(self):
        self.reading(100_000, age_s=5)
        self.service.serve("oc", 2, "s2")
        self.paths[1].write_bytes(b"governor moved\n")
        self.turn += 1
        self.service.pass_()
        [due] = self.dues()
        self.assertIn("hash change in The_Governor.md", due["body"])
        self.assertNotIn("growth", due["body"])

    def test_a_stale_reading_drops_the_baseline_and_uses_turns_until_a_fresh_one_returns(self):
        self.turn = 1
        self.reading(100_000)
        self.service.pass_()
        self.reading(900_000, age_s=anchor.READING_MAX_AGE_S + 5)     # far past growth, but stale: ignored
        self.service.pass_()
        self.assertEqual(self.dues(), [])
        self.turn = 1 + anchor.FALLBACK_TURNS
        self.service.pass_()
        self.assertIn("fallback", self.dues()[0]["body"])

    def test_a_source_changed_since_the_last_applied_is_due_but_not_after_it_is_served(self):
        self.turn = 1
        self.service.pass_()
        self.paths[1].write_bytes(b"governor moved\n")            # vs the BOOT manifest until a first serve
        self.turn = 2
        self.service.pass_()
        [due] = self.dues()
        self.assertIn("hash change in The_Governor.md", due["body"])
        self.service.serve("oc", 2, "s2")
        self.turn = 3
        self.service.pass_()
        self.assertEqual(len(self.dues()), 1)                    # compared with what was served, not with boot
        self.paths[0].write_bytes(b"rules moved\n")
        self.turn = 4
        self.service.pass_()
        self.assertIn("hash change in OWNER-RULES.md", self.dues()[-1]["body"])

    def test_a_source_that_cannot_be_read_does_not_stop_the_next_holder_and_is_retried_the_same_turn(self):
        """F4: a read error on one chair's sources used to raise out of pass_ and mark the turn checked."""
        other = types.SimpleNamespace(generation=2, session_id="s9", booting=None, pending_ignition=None)
        self.occupancy.ref = lambda chair: {"oc": self.ref, "oc2": other}.get(chair)
        self.service.holders = lambda: ["oc2", "oc"]               # the failing chair comes first (no manifest for oc2)
        self.turn = 1
        self.service.pass_()
        self.turn = 11
        self.service.pass_()
        self.assertEqual([d["meta"]["chair"] for d in self.dues()], ["oc"])
        self.assertIn("oc2", self.store.errors["anchor_chairs"]["detail"])
        self.paths[1].write_bytes(b"governor moved\n")
        real = anchor.canon.read_doc
        calls = []

        def flaky(path, *a, **k):
            calls.append(path)
            if len(calls) == 1:
                raise anchor.canon.CanonError("changed while it was read; try again")
            return real(path, *a, **k)
        self.service._due.clear()
        self.service.holders = lambda: ["oc"]
        self.turn = 12
        with mock.patch.object(anchor.canon, "read_doc", flaky):
            self.service.pass_()
            self.service.pass_()
        self.assertTrue(any("hash change" in d["body"] for d in self.dues()))

    def test_a_new_session_in_the_same_generation_restarts_the_turn_marks(self):
        """F7: a boot resume keeps the generation and a new session counts turns from 1."""
        self.turn = 40
        self.service.pass_()
        self.service.serve("oc", 2, "s2")
        self.ref.session_id, self.turn = "s3", 1
        self.service.pass_()
        self.turn = 1 + anchor.FALLBACK_TURNS
        self.service.pass_()
        [due] = self.dues()
        self.assertIn("fallback", due["body"])

    def test_the_due_reaches_the_oc_by_inbox_and_nudge(self):
        """oc#115: anchor_due was a system line, so no inbox, nudge or waker served it. A `say` to the OC is mail."""
        self.turn = 1
        self.service.pass_()
        self.turn = 11
        self.service.pass_()
        [first] = [e for e in bridge.unread(self.store, "oc", bridge.NO_CUTOFF) if e["meta"].get("event") == "anchor_due"]
        self.assertEqual((first["kind"], first["to"], first["meta"]["bucket"]), ("say", ["oc"], 1))
        self.assertIn(first["id"], batches.make(self.store, self.log, "oc", config.ROOM_ARC, bridge.NO_CUTOFF, None, None, "nudge")["ids"])

    def card_service(self, card_text):
        card = pathlib.Path(self.tmp.name) / "Anchor_Card.md"
        card.write_text(card_text, encoding="utf-8")
        mock.patch.object(anchor, "CARD", card).start()
        return anchor.Anchor(self.store, self.log, config.ROOM_ARC, self.occupancy, self.activity, lambda: ["oc"])

    def subject_set(self, fresh=False, generation=2):
        self.paths[2].write_text('---\ntype: index\n---\n# Canon index\n', encoding='utf-8')
        for name in canon.PROJECT_CORE:
            path = self.fnd / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(f'operative source {name}\n', encoding='utf-8')
        self.subject_card = self.fnd.parent / 'project' / 'Anchor_Card.md'
        self.subject_card.parent.mkdir(exist_ok=True)
        self.refresh_subject_card()
        mock.patch.object(anchor, 'CARD', self.subject_card).start()
        if fresh:
            canon.manifest('tsar', 'oc', generation, sources={'universal': str(self.uni), 'foundation': str(self.fnd)},
                           folder=self.manifests)
        return anchor.Anchor(self.store, self.log, config.ROOM_ARC, self.occupancy, self.activity, lambda: ['oc'])

    def refresh_subject_card(self):
        docs = {n: canon.read_doc(self.uni / n) for n in universal_fixture.OWNER_DOCS}
        docs.update(canon.project_docs(self.fnd))
        sources = ''.join(f'  {n}: {doc["sha256"]}\n' for n, doc in docs.items())
        self.subject_card.write_text('---\nreview: PASS REV room:1\nsources:\n' + sources +
                                     '---\n## §C — reviewed project rules\nsummary\n', encoding='utf-8')

    def test_fresh_snapshot_baseline_is_summary_coverage_not_current_card_or_full_boot_read(self):
        service = self.subject_set(fresh=True)
        boot_hash = canon.read_doc(self.fnd / canon.PROJECT_CORE[0])['sha256']
        first = service.serve('oc', 2, 's2')
        core = next(d for d in first['docs'] if d['name'] == canon.PROJECT_CORE[0])
        self.assertEqual((core['boot_coverage'], core['mode'], core['boot_sha256']), ('summary', 'card', boot_hash))
        self.assertNotIn('text', core)
        (self.fnd / canon.PROJECT_CORE[0]).write_bytes(b'changed approved rule\n')
        self.refresh_subject_card()                   # matching new card cannot erase the changed-source full read
        self.turn += 1
        service.pass_()
        self.assertIn(canon.PROJECT_CORE[0], self.dues()[-1]['body'])
        second = service.serve('oc', 2, 's2')
        core = next(d for d in second['docs'] if d['name'] == canon.PROJECT_CORE[0])
        self.assertEqual(core['boot_sha256'], boot_hash)
        self.assertEqual(core['mode'], 'full')
        self.assertEqual(core['text'], 'changed approved rule\n')
        self.assertTrue(core['changed_since_boot'])
        third = service.serve('oc', 2, 's2')
        self.assertEqual(len(third['docs']), 8)
        self.assertTrue(all(d['mode'] == 'full' and 'text' in d for d in third['docs']))

    def test_legacy_manifest_serves_unapplied_core_full_even_if_the_current_card_matches(self):
        service = self.subject_set()
        first = service.serve('oc', 2, 's2')
        cores = [d for d in first['docs'] if d['name'] in canon.PROJECT_CORE]
        self.assertEqual(len(cores), 5)
        self.assertTrue(all(d['boot_coverage'] == 'unapplied' and d['boot_sha256'] is None
                            and d['mode'] == 'full' and 'text' in d for d in cores))
        second = service.serve('oc', 2, 's2')
        self.assertTrue(all(d['mode'] == 'card' for d in second['docs'] if d['name'] in canon.PROJECT_CORE))
        third = service.serve('oc', 2, 's2')
        self.assertEqual([d['name'] for d in third['docs']], [*universal_fixture.OWNER_DOCS, canon.PROJECT_INDEX, *canon.PROJECT_CORE])

    def test_missing_or_tampered_generation_snapshot_never_fabricates_summary_coverage(self):
        for generation, failure in enumerate(('missing', 'tampered'), 2):
            with self.subTest(failure=failure):
                self.ref.generation, self.ref.session_id = generation, f's{generation}'
                service = self.subject_set(fresh=True, generation=generation)
                path = self.manifests / f'oc_g{generation}_rules.md'
                if failure == 'missing':
                    path.unlink()
                else:
                    path.write_text(path.read_text(encoding='utf-8') + 'changed', encoding='utf-8')
                docs = service.serve('oc', generation, self.ref.session_id)['docs']
                self.assertTrue(all(d['mode'] == 'full' and d['boot_coverage'] == 'unapplied'
                                    for d in docs if d['name'] in canon.PROJECT_CORE))

    def card(self, review="PASS REV", shas=None):
        shas = shas or [hashlib.sha256(p.read_bytes()).hexdigest() for p in self.paths]
        names = ("OWNER-RULES.md", "The_Governor.md", "Coding_Harness_Canon.md")
        sources = "".join(f"  {n}: {s}\n" for n, s in zip(names, shas))
        return f"---\ntype: card\nreview: {review}\nsources:\n{sources}generated: x\n---\n# card body\n"

    def test_card_served_for_matching_sources_a_mismatch_whole_and_every_third_anchor_all_whole(self):
        service = self.card_service(self.card())
        first = service.serve("oc", 2, "s2")
        self.assertEqual([(d["name"], d["mode"], "text" in d) for d in first["docs"]],
                         [("Anchor_Card.md", "card", True), ("OWNER-RULES.md", "card", False),
                          ("The_Governor.md", "card", False), ("Coding_Harness_Canon.md", "card", False)])
        self.assertEqual(first["docs"][2]["sha256"], hashlib.sha256(self.paths[1].read_bytes()).hexdigest())
        self.assertEqual(first["total_bytes"], first["docs"][0]["size"])      # only the card's bytes
        self.paths[1].write_bytes(b"governor moved\n")
        second = service.serve("oc", 2, "s2")
        self.assertEqual([(d["name"], d["mode"]) for d in second["docs"]],
                         [("Anchor_Card.md", "card"), ("OWNER-RULES.md", "card"),
                          ("The_Governor.md", "full"), ("Coding_Harness_Canon.md", "card")])
        self.assertEqual(second["docs"][2]["text"], "governor moved\n")
        third = service.serve("oc", 2, "s2")                      # the backstop: all three whole, no card
        self.assertEqual([(d["name"], d["mode"], "text" in d) for d in third["docs"]],
                         [(n, "full", True) for n in ("OWNER-RULES.md", "The_Governor.md", "Coding_Harness_Canon.md")])

    def test_a_pending_or_missing_card_serves_everything_whole(self):
        for text in (self.card(review="pending REV"), self.card(review="FAIL REV"), self.card(review="accepted"),
                     self.card(review=""), "not a card"):                # F5: only a stated PASS counts, the rest fail closed
            with self.subTest(text=text[:12]):
                served = self.card_service(text).serve("oc", 2, "s2")
                self.assertEqual([(d["mode"], "text" in d) for d in served["docs"]], [("full", True)] * 3)

    def poll_once(self, fn):
        """The daemon's real poller wrapper around fn, for exactly one iteration."""
        from room.__main__ import poller
        stop = threading.Event()

        def once():
            try:
                fn()
            finally:
                stop.set()
        poller("anchor", 0.05, once, self.store, stop)

    def test_a_chairs_anchor_failure_survives_the_poller_and_clears_only_on_recovery(self):
        other = types.SimpleNamespace(generation=2, session_id="s9", booting=None, pending_ignition=None)
        self.occupancy.ref = lambda chair: {"oc": self.ref, "oc2": other}.get(chair)
        self.service.holders = lambda: ["oc2", "oc"]               # no manifest for oc2: it can never anchor
        self.turn = 1
        self.service.pass_()
        self.turn = 11
        self.poll_once(self.service.pass_)
        self.assertIn("oc2", self.store.errors["anchor_chairs"]["detail"])    # the wrapper's success did not wipe it
        self.assertNotIn("anchor", self.store.errors)
        self.poll_once(lambda: 1 / 0)                              # a wrapper exception shows beside it, not instead
        self.assertIn("ZeroDivisionError", self.store.errors["anchor"]["detail"])
        self.assertIn("oc2", self.store.errors["anchor_chairs"]["detail"])
        self.service.holders = lambda: ["oc"]
        self.poll_once(self.service.pass_)
        self.assertNotIn("anchor_chairs", self.store.errors)

    def test_an_unreadable_project_index_is_a_named_anchor_refusal_at_the_tool_boundary(self):
        service = self.card_service(self.card())
        room = mcp.Room(self.store, self.log, "T_arc")
        room.occupancy, room.anchor_service = self.occupancy, service
        with mock.patch.object(canon, "project_set", side_effect=canon.CanonError("changed while it was read")):
            with self.assertRaisesRegex(anchor.AnchorError, "changed while it was read"):
                service.serve("oc", 2, "s2")
            with self.assertRaisesRegex(mcp.ToolError, "anchor: .*changed while it was read"):
                room.call("oc", "anchor", {})

    def test_non_oc_and_stale_occupant_refused(self):
        room = mcp.Room(self.store, self.log, "T_arc")
        room.occupancy, room.anchor_service = self.occupancy, self.service
        with self.assertRaisesRegex(mcp.ToolError, "only an OC holder"):
            room.call("cc1", "anchor", {})
        with self.assertRaisesRegex(anchor.AnchorError, "no current booted occupant"):
            self.service.serve("oc", 1, "old")

    def test_project_anchor_serves_its_foundation_block_not_boot_snapshots(self):
        old_path = arcid.PATH
        arcid.PATH = self.manifests / "arc_identity.json"
        self.addCleanup(setattr, arcid, "PATH", old_path)
        b_folder = self.manifests.parent / "b_foundation"
        b_folder.mkdir()
        b_docs = [b_folder / "B_One.md", b_folder / "B_Two.md"]
        for i, path in enumerate(b_docs):
            path.write_text(f"B canon {i}\n", encoding="utf-8")
        arcid.create("PROJECT_B", "Project B", canon_foundation=str(b_folder))
        previous = roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "oc": roomconfig.Chair("claude", roles=("OC",), arc="PROJECT_B")}))
        self.addCleanup(roomconfig.freeze, previous)
        paths = [*self.paths[:2], *b_docs, self.manifests / "oc_g2_context.md"]
        lines = []
        for i, path in enumerate(paths, 1):
            raw = path.read_bytes() if path.exists() else b"snapshot\n"
            lines.append(f"READ {i} {path.as_posix()} sha256={hashlib.sha256(raw).hexdigest()} bytes={len(raw)}")
        (self.manifests / "oc_g2.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.service.pass_()
        self.turn = 15
        self.service.pass_()
        [due] = [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == "anchor_due"]
        self.assertIn("all 4 docs, the card or each whole body", due["body"])
        self.assertIn("B_Two.md", due["body"])
        result = self.service.serve("oc", 2, "s2")
        served = [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == "anchor_served"]
        self.assertEqual([e["arc"] for e in served], ["PROJECT_B"])
        self.assertFalse(any(e["arc"] == "T_arc" for e in served))
        restored = Store()
        db.replay(self.log, restored)
        anchor.Anchor(restored, self.log, "T_arc", self.occupancy, self.activity,
                      lambda: ["oc"]).pass_()
        self.assertEqual(sum((e.get("meta") or {}).get("event") == "anchor_due"
                             for e in restored.all_events()), 1)
        self.assertEqual([d["name"] for d in result["docs"]],
                         ["OWNER-RULES.md", "The_Governor.md", "B_One.md", "B_Two.md"])
        self.assertEqual(result["doc_count"], 4)
        self.assertEqual(result["total_bytes"], sum(path.stat().st_size for path in paths[:-1]))


if __name__ == "__main__":
    unittest.main()
