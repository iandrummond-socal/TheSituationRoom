"""oc#49, the canon manifest (owner room:12409/12494/13046, oc g21 ruling room:13100, cxc2 room:13084): at every launch,
resume and handoff the room writes the occupant a manifest of the canon it must read; the one-line ignition names it and
the exact ack; until that ack the occupant is BOOTING (no wake, inbox page or nudge), and may Read only the manifest and
its READ files by the one narrow grant.

    python -m unittest room.tests.test_canon
"""
import hashlib
import json
import os
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from room import arcid, bridge, canon, config, db, mcp, resolve, rules
from room.occupancy import OccupantRef, Occupancy, Principal
from room.rules import Rules
from room.store import Store
from room.tests import selector_fixture, universal_fixture
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule


def fm(desc, body="body\n"):
    return f"---\ntype: canon\ndescription: {desc}\n---\n# Title\n\n{body}"


class Tree(unittest.TestCase):
    """A fixture universal root, foundation dir and manifest folder in a temp folder: no real canon is read here."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        root = pathlib.Path(os.path.realpath(self._tmp.name))       # /var is a link on macOS
        self.uni, self.fnd, self.out = root / "universal", root / "foundation", root / "manifests"
        self.uni.mkdir()
        self.fnd.mkdir()
        (self.uni / "changelog").mkdir()
        (self.uni / "changelog" / "CHANGELOG_x.md").write_text("no frontmatter here\n", encoding="utf-8")
        for name, desc in (("OWNER-RULES.md", "the rules index"), ("The_Governor.md", "the posture"),
                           ("BOOT.md", "ignition for tracks"), ("Claude_Relay.md", "the relay mailbox")):
            (self.uni / name).write_text(fm(desc, f"{name} BODY\n"), encoding="utf-8")
        # canon_filer's data file: the ONE source of index descriptions (oc room:13164). Claude_Relay.md isn't in it,
        # and the frontmatter's own description is deliberately different, so a test sees which source was read.
        (self.uni / ".canon-manifest.json").write_text(json.dumps({"manifest_version": 1, "files": {
            "OWNER-RULES.md": {"hash": "x", "desc": "FILER rules index", "bytes": 1},
            "The_Governor.md": {"hash": "x", "desc": "FILER posture", "bytes": 1},
            "BOOT.md": {"hash": "x", "desc": "FILER ignition", "bytes": 1}}}), encoding="utf-8")
        for name in ("Project_Canon.md", "Infrastructure.md"):
            (self.fnd / name).write_text(fm("foundation", f"{name} BODY\n"), encoding="utf-8")
        self.sources = {"universal": str(self.uni), "foundation": str(self.fnd)}

    def build(self, chair="c1", generation=3):
        return canon.manifest("proj", chair, generation, sources=self.sources, folder=self.out)


class Manifest(Tree):
    def test_it_lists_the_reads_in_order_then_the_index_and_carries_no_canon_text(self):
        m = self.build()
        self.assertEqual(m["path"], canon.shown(os.path.join(str(self.out), "c1_g3.md")))
        self.assertNotIn("\\", pathlib.Path(m["path"]).read_text(encoding="utf-8"), "every path in the one liftable spelling")
        text = pathlib.Path(m["path"]).read_text(encoding="utf-8")
        reads = [l.split()[2] for l in text.splitlines() if l.startswith("READ ")]
        self.assertEqual([os.path.basename(p) for p in reads],
                         ["OWNER-RULES.md", "The_Governor.md", "Infrastructure.md", "Project_Canon.md"])
        self.assertEqual((m["count"], m["reads"]), (4, reads))
        index = [l for l in text.splitlines() if l.startswith("INDEX ")]
        self.assertEqual([os.path.basename(l.split()[1]) for l in index],
                         ["BOOT.md", "Claude_Relay.md", "OWNER-RULES.md", "The_Governor.md"])
        self.assertEqual([l.split(" :: ")[1] for l in index],
                         ["FILER ignition", "(not indexed)", "FILER rules index", "FILER posture"])
        # oc room:13938: each INDEX line carries the librarian's fetch form, a literal string (it's not a READ entry).
        self.assertEqual([l.split(" :: ")[2] for l in index],
                         ["fetch universal BOOT.md", "fetch universal Claude_Relay.md", "fetch universal OWNER-RULES.md",
                          "fetch universal The_Governor.md"])
        self.assertNotIn("fetch universal", "\n".join(l for l in text.splitlines() if l.startswith("READ ")))
        self.assertNotIn("ignition for tracks", text, "the frontmatter is never a second source for the description")
        self.assertNotIn("CHANGELOG_x", text, "top level only")
        self.assertNotIn("BODY", text, "a manifest names files; it never carries their text")
        # The ack goes through the room tool, alone (oc g33 room:20967: said as a plain reply, the fence never saw it).
        for part in ("never `declare`", "relay steps", "status line", "your rules doc", "No work before", canon.ACK_HOWTO):
            self.assertIn(part, text)

    def test_each_entry_hash_and_size_is_the_file_s_and_the_manifest_sha_is_its_own_bytes(self):
        m = self.build()
        for e in m["entries"]:
            if e["role"] == "INDEX":
                self.assertEqual(set(e), {"role", "path", "description", "fetch"}, "an INDEX doc is checked, never read (E1)")
                continue
            raw = pathlib.Path(e["path"]).read_bytes()
            self.assertEqual((e["sha256"], e["size"]), (hashlib.sha256(raw).hexdigest(), len(raw)))
        self.assertEqual(m["sha256"], hashlib.sha256(pathlib.Path(m["path"]).read_bytes()).hexdigest())

    def test_each_generation_gets_its_own_file(self):
        self.assertNotEqual(self.build(generation=3)["path"], self.build(generation=4)["path"])

    def test_new_project_without_foundation_ignites_from_universal_canon(self):
        self.sources["foundation"] = None
        m = self.build()
        text = pathlib.Path(m["path"]).read_text(encoding="utf-8")
        self.assertEqual([os.path.basename(p) for p in m["reads"]], ["OWNER-RULES.md", "The_Governor.md"])
        self.assertIn("No foundation canon is configured", text)
        self.assertIn("booted proj 2 ", text)

    def test_a_skipped_scaffold_is_left_out_only_while_its_bytes_match(self):
        """oc#111 2a (oc room:61920, cxc2 61900): a foundation doc is skipped by name AND sha, so filling it in reads it."""
        infra = self.fnd / "Infrastructure.md"
        self.sources["skip"] = {"Infrastructure.md": hashlib.sha256(infra.read_bytes()).hexdigest()}
        m = self.build()
        self.assertEqual([os.path.basename(p) for p in m["reads"]], ["OWNER-RULES.md", "The_Governor.md", "Project_Canon.md"])
        self.assertIn("booted proj 3 ", pathlib.Path(m["path"]).read_text(encoding="utf-8"))
        infra.write_text("filled in\n", encoding="utf-8")
        self.assertEqual(self.build()["count"], 4)
        self.sources["skip"] = {"Infrastructure.md": "0" * 64}
        infra.write_text(fm("foundation", "Infrastructure.md BODY\n"), encoding="utf-8")
        self.assertEqual(self.build()["count"], 4)


class ImportedRules(Tree):
    """oc#350: a Claude chair whose launch CLAUDE.md already imports OWNER-RULES whole is not told to read it a second time."""

    def setUp(self):
        super().setUp()
        self.ws = pathlib.Path(self._tmp.name) / "ws"
        (self.ws / "sub").mkdir(parents=True)

    def claude_md(self, *lines, folder=None):
        (folder or self.ws).joinpath("CLAUDE.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def build_for(self, workspace=None, vendor="claude"):
        return canon.manifest("proj", "c1", 3, sources=self.sources, folder=self.out,
                              workspace=workspace or self.ws, vendor=vendor)

    def names(self, m):
        return [os.path.basename(p) for p in m["reads"]]

    def test_an_evidenced_import_replaces_the_read_and_the_ack_counts_only_real_reads(self):
        self.claude_md("@" + (self.uni / "OWNER-RULES.md").as_posix(), "# project")
        m = self.build_for()
        self.assertEqual((self.names(m), m["count"]), (["The_Governor.md", "Infrastructure.md", "Project_Canon.md"], 3))
        [rules] = [e for e in m["entries"] if e["role"] == "IMPORT"]
        self.assertEqual(rules["sha256"], hashlib.sha256((self.uni / "OWNER-RULES.md").read_bytes()).hexdigest())
        self.assertEqual(rules["via"], canon.shown(self.ws / "CLAUDE.md"))
        self.assertEqual(rules["via_sha256"], hashlib.sha256((self.ws / "CLAUDE.md").read_bytes()).hexdigest())
        text = pathlib.Path(m["path"]).read_text(encoding="utf-8")
        self.assertEqual(len([l for l in text.splitlines() if l.startswith("IMPORT ")]), 1)
        self.assertEqual(len([l for l in text.splitlines() if l.startswith("READ ")]), 3)
        self.assertIn("booted proj 3 ", text)

    def test_a_relative_import_and_an_ancestors_file_count_as_evidence(self):
        self.claude_md("@../universal/OWNER-RULES.md")
        self.assertEqual(self.names(self.build_for(self.ws / "sub"))[0], "The_Governor.md")

    def test_any_doubt_keeps_the_ordinary_read(self):
        rules = "@" + (self.uni / "OWNER-RULES.md").as_posix()
        cases = {"no import line": dict(lines=["# nothing"]),
                 "another file": dict(lines=["@" + (self.uni / "The_Governor.md").as_posix()]),
                 "not at line start": dict(lines=["see " + rules]),
                 "a missing target": dict(lines=["@" + (self.uni / "Nope.md").as_posix()]),
                 "codex": dict(lines=[rules], vendor="codex"),
                 "no vendor": dict(lines=[rules], vendor=None),
                 "no CLAUDE.md": dict(lines=None)}
        for label, case in cases.items():
            with self.subTest(label):
                (self.ws / "CLAUDE.md").unlink(missing_ok=True)
                if case["lines"] is not None:
                    self.claude_md(*case["lines"])
                m = self.build_for(vendor=case.get("vendor", "claude"))
                self.assertEqual((self.names(m)[0], m["count"]), ("OWNER-RULES.md", 4))
                self.assertFalse([e for e in m["entries"] if e["role"] == "IMPORT"])
        m = canon.manifest("proj", "c1", 3, sources=self.sources, folder=self.out, vendor="claude")
        self.assertEqual(m["count"], 4, "no workspace: the old behaviour")


class Refusals(Tree):
    def refused(self, why):
        with self.assertRaises(canon.CanonError) as cm:
            self.build()
        self.assertIn(why, str(cm.exception))

    def test_an_unknown_project_is_refused_by_name(self):
        with self.assertRaises(canon.CanonError) as cm:
            canon.manifest("nosuch", "c1", 1, folder=self.out)
        self.assertIn("nosuch", str(cm.exception))

    def test_a_missing_read_file_fails(self):
        (self.uni / "The_Governor.md").unlink()
        self.refused("The_Governor.md")

    def test_an_empty_read_file_fails(self):
        (self.fnd / "Infrastructure.md").write_text("", encoding="utf-8")
        self.refused("empty")

    def test_a_doc_the_filer_does_not_list_is_not_indexed_not_a_failure(self):
        (self.uni / "Lore.md").write_text("# no frontmatter at all\n", encoding="utf-8")
        text = pathlib.Path(self.build()["path"]).read_text(encoding="utf-8")
        self.assertIn("Lore.md :: (not indexed)", text)

    def test_no_filer_manifest_means_nothing_is_indexed(self):
        (self.uni / ".canon-manifest.json").unlink()
        m = self.build()
        self.assertEqual({e["description"] for e in m["entries"] if e["role"] == "INDEX"}, {"(not indexed)"})

    def test_a_filer_manifest_that_is_not_the_filer_s_shape_fails(self):
        (self.uni / ".canon-manifest.json").write_text("not json", encoding="utf-8")
        self.refused(".canon-manifest.json")

    def test_an_empty_foundation_fails(self):
        for f in self.fnd.iterdir():
            f.unlink()
        self.refused("foundation")

    def test_a_linked_doc_fails(self):
        link = self.fnd / "Linked.md"
        try:
            os.symlink(self.fnd / "Infrastructure.md", link)
        except (OSError, NotImplementedError):
            self.skipTest("this box refuses symlinks without the privilege")
        self.refused("link")


class ProjectArc(Tree):
    def setUp(self):
        super().setUp()
        saved_path = arcid.PATH
        arcid.PATH = pathlib.Path(self._tmp.name) / "arc_identity.json"
        self.addCleanup(setattr, arcid, "PATH", saved_path)
        saved_sources = config.CANON_SOURCES["tsar"]
        config.CANON_SOURCES["tsar"] = self.sources
        self.addCleanup(config.CANON_SOURCES.__setitem__, "tsar", saved_sources)

    def test_project_manifest_reads_its_own_foundation(self):
        b_folder = pathlib.Path(self._tmp.name) / "b_foundation"
        b_folder.mkdir()
        (b_folder / "B.md").write_text(fm("B canon"), encoding="utf-8")
        arcid.create("PROJECT_B", "Project B", canon_foundation=str(b_folder))
        label, sources = canon.project_for_arc("PROJECT_B")
        m = canon.manifest(label, "oc_b", 1, sources=sources, folder=self.out)
        self.assertEqual(label, "Project B")
        self.assertEqual([pathlib.Path(p).name for p in m["reads"]],
                         ["OWNER-RULES.md", "The_Governor.md", "B.md"])

    def test_project_without_foundation_boots_but_empty_foundation_fails_loud(self):
        arcid.create("PROJECT_B", "Project B")
        label, sources = canon.project_for_arc("PROJECT_B")
        m = canon.manifest(label, "oc_b", 1, sources=sources, folder=self.out)
        self.assertEqual([pathlib.Path(p).name for p in m["reads"]], ["OWNER-RULES.md", "The_Governor.md"])
        empty = pathlib.Path(self._tmp.name) / "empty"
        empty.mkdir()
        arcid.set_identity("PROJECT_B", canon_foundation=str(empty))
        label, sources = canon.project_for_arc("PROJECT_B")
        with self.assertRaisesRegex(canon.CanonError, "empty.*no .md docs"):
            canon.manifest(label, "oc_b", 1, sources=sources, folder=self.out)


class SubjectManifest(Tree):
    def setUp(self):
        super().setUp()
        (self.fnd / canon.PROJECT_INDEX).write_text('---\ntype: index\n---\n# Canon index\n', encoding='utf-8')
        for name in canon.PROJECT_CORE:
            path = self.fnd / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(f'Full body {name}\n', encoding='utf-8')
        self.card = self.fnd.parent / 'project' / 'Anchor_Card.md'
        self.card.parent.mkdir()
        self.write_card()

    def write_card(self, review='PASS REV room:1'):
        docs = canon.project_docs(self.fnd)
        sources = ''.join(f'  {name}: {doc["sha256"]}\n' for name, doc in docs.items())
        self.card.write_text(f'---\nreview: {review}\nsources:\n{sources}---\n'
                             '## §A — universal summary\nnot a project rule\n'
                             '## §C — project rules\nReviewed project summary\n', encoding='utf-8')

    def build(self, chair='c1', generation=3):
        return canon.manifest('tsar', chair, generation, sources=self.sources, folder=self.out)

    def test_snapshot_is_generation_bound_project_only_and_index_follows_it(self):
        manifest = self.build()
        paths = manifest['reads']
        snapshot = self.out / 'c1_g3_rules.md'
        self.assertEqual(paths[paths.index(snapshot.as_posix()) + 1], (self.fnd / canon.PROJECT_INDEX).as_posix())
        entry = next(e for e in manifest['entries'] if e.get('path') == snapshot.as_posix())
        text = snapshot.read_text(encoding='utf-8')
        self.assertIn('card_sha256: ' + canon.read_doc(self.card)['sha256'], text)
        self.assertIn('review: PASS REV room:1', text)
        self.assertIn('Reviewed project summary', text)
        self.assertNotIn('universal summary', text)
        self.assertTrue(text.endswith(canon.navigation(self.fnd) + '\n'))
        coverage = canon.snapshot_sources(snapshot, entry['sha256'], self.fnd)
        self.assertEqual(coverage, {n: d['sha256'] for n, d in canon.project_docs(self.fnd).items()})
        self.write_card('PENDING REV')
        self.assertEqual(canon.snapshot_sources(snapshot, entry['sha256'], self.fnd), coverage)
        snapshot.write_text(text + 'changed', encoding='utf-8')
        self.assertEqual(canon.snapshot_sources(snapshot, entry['sha256'], self.fnd), {})

    def test_missing_pending_stale_and_malformed_cards_fall_back_to_all_core_reads(self):
        for cause in ('missing', 'pending', 'stale', 'malformed'):
            with self.subTest(cause=cause):
                self.write_card()
                if cause == 'missing':
                    self.card.unlink()
                elif cause == 'pending':
                    self.write_card('PENDING REV')
                elif cause == 'stale':
                    (self.fnd / canon.PROJECT_CORE[0]).write_text('Changed real ruling\n', encoding='utf-8')
                else:
                    self.card.write_text('review: PASS REV\n', encoding='utf-8')
                manifest = self.build()
                self.assertFalse(any(p.endswith('_rules.md') for p in manifest['reads']))
                for name in canon.PROJECT_CORE:
                    self.assertIn((self.fnd / name).as_posix(), manifest['reads'])
                self.assertEqual(manifest['reads'][-1], (self.fnd / canon.PROJECT_INDEX).as_posix())

    def test_missing_required_body_refuses_instead_of_a_partial_boot(self):
        (self.fnd / canon.PROJECT_CORE[1]).unlink()
        with self.assertRaisesRegex(canon.CanonError, 'Authority_and_Approvals.*missing'):
            self.build()

    def test_other_projects_do_not_select_tsars_subjects_or_snapshot(self):
        manifest = canon.manifest('another', 'c1', 3, sources=self.sources, folder=self.out)
        self.assertFalse(any(p.endswith('_rules.md') for p in manifest['reads']))
        self.assertFalse(any('/Coding_Harness_Canon/' in p for p in manifest['reads']))


class TheRealTsarManifest(unittest.TestCase):
    """Against tsar's real foundation (read-only; the manifest goes to a temp folder): it builds and names the canon. The universal
    folder is a temp one holding the fixture's doc names, because a bare profile has no machine config and so no universal root."""

    def test_the_tsar_manifest_builds(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as out, tempfile.TemporaryDirectory() as uni:
            for name in universal_fixture.OWNER_DOCS:
                (pathlib.Path(uni) / name).write_text(f"universal {name}\n", encoding="utf-8")
            with mock.patch.dict(config.CANON_SOURCES, {"tsar": {**config.CANON_SOURCES["tsar"], "universal": uni}}):
                m = canon.manifest("tsar", "probe", 1, folder=out)
        names = [os.path.basename(p) for p in m["reads"]]
        self.assertEqual(names[:2], ["OWNER-RULES.md", "The_Governor.md"])
        foundation = pathlib.Path(config.CANON_SOURCES["tsar"]["foundation"])
        shipped = sorted(p.name for p in foundation.glob("*.md"))
        self.assertTrue(shipped, "the real foundation has docs")
        self.assertTrue(set(shipped) <= set(names), (shipped, names))
        self.assertEqual(m["count"], len(names))


# ---- the ignition, the fence, the ack, and the grant -----------------------------------------------------------------
class FakeRoom:
    def __init__(self, folder):
        self.store = Store()
        self.log = db.Log(pathlib.Path(folder) / "room.db")
        self.arc = config.ROOM_ARC

    def _arc(self, chair):
        return self.arc


class FakeAdapter:
    host = "pane"

    def __init__(self):
        self.delivered = []

    def state(self, handle):
        return "idle"

    def deliver(self, handle, text):
        self.delivered.append(text)
        return {"ok": True}


class Boot(Tree):
    def setUp(self):
        super().setUp()
        self.room = FakeRoom(self._tmp.name)
        self.a = FakeAdapter()
        self.o = Occupancy(seating=None, adapters={"c1": self.a}, chairs=None, room=self.room,
                           canon=lambda chair, g: canon.manifest("proj", chair, g, sources=self.sources, folder=self.out))
        self.ref = OccupantRef("c1", 3, "sess", {"dir": "x"}, {})
        self.o._set("c1", "current", self.ref)
        self.me = Principal("c1", 3)

    def events(self, name):
        return [e for e in self.room.store.events.values() if (e.get("meta") or {}).get("event") == name]

    def test_the_ignition_is_one_line_naming_the_manifest_and_the_exact_ack(self):
        self.o.arm(self.ref, "ROOM IGNITION. You are chair c1.")
        self.o.ignite("c1")
        (turn,) = self.a.delivered
        m = self.o.booting("c1")
        self.assertNotIn("\n", turn, "the pane's typed turn is one line (shim._on_text)")
        self.assertTrue(turn.startswith("ROOM IGNITION. You are chair c1."))
        self.assertIn(m["path"], turn)
        self.assertIn(f"booted proj 4 {m['sha256']}", turn)
        # It names the room tool and the ack alone: oc g33 said the ack as a plain reply and stayed fenced (room:20967).
        self.assertIn(canon.ACK_HOWTO, turn)
        self.assertTrue(turn.endswith(f"The ack: booted proj 4 {m['sha256']}"), "the ack is the text's last word")
        (ev,) = self.events("ignition")
        self.assertEqual((ev["meta"]["manifest"], ev["meta"]["sha256"], ev["meta"]["count"]), (m["path"], m["sha256"], 4))
        self.assertNotIn("BODY", str(ev), "the log carries metadata, never canon contents")
        self.assertNotIn("entries", ev["meta"], "path + sha + count only: the file on disk is the list (occ R1)")

    def test_the_fence_holds_until_the_exact_ack_from_the_current_occupant_after_ignition(self):
        self.o.arm(self.ref, "ROOM IGNITION.")
        ack = self.o.booting("c1")["ack"]
        self.assertEqual(self.o.boot_ack(self.me, ack)["booted"], False, "before the ignition went out")
        self.o.ignite("c1")
        self.assertTrue(self.o.pending("c1"), "delivered but not acked: the bridge pass still wakes nothing")
        self.assertEqual(self.o.boot_ack(Principal("c1", 2), ack)["booted"], False, "another generation")
        self.assertEqual(self.o.boot_ack(Principal("c1", 3, "prev"), ack), None, "a predecessor's say is never an ack")
        wrong = ack.rsplit(" ", 1)[0] + " " + "0" * 64
        self.assertEqual(self.o.boot_ack(self.me, wrong)["booted"], False, "a wrong sha")
        self.assertEqual(self.o.boot_ack(self.me, "booted proj 3 " + ack.split()[-1])["booted"], False, "a wrong count")
        self.assertIsNone(self.o.boot_ack(self.me, "hello"), "an ordinary say is not about booting")
        self.assertTrue(self.o.pending("c1"))
        self.assertEqual(self.o.boot_ack(self.me, f"  {ack}  "), {"booted": True})
        self.assertFalse(self.o.pending("c1"), "released: the next pass wakes its mail once")
        self.assertIsNone(self.o.booting("c1"))
        self.assertEqual(len(self.events("booted")), 1)
        self.assertEqual(len(self.events("boot_ack_refused")), 4)

    def test_the_accepted_boot_event_carries_the_manifests_doc_names_modes_and_hashes_and_never_a_path(self):
        self.o.arm(self.ref, "ROOM IGNITION.")
        m = self.o.booting("c1")
        self.o.ignite("c1")
        self.o.boot_ack(self.me, m["ack"])
        (ev,) = self.events("booted")
        docs = ev["meta"]["docs"]
        want = canon.boot_docs(m["entries"])
        self.assertEqual(docs, want)
        reads = [e for e in m["entries"] if e["role"] == "READ"]
        self.assertEqual(len(reads), 4)
        self.assertEqual([d for d in docs if d["mode"] == "read"], [{"name": pathlib.PureWindowsPath(e["path"]).name, "mode": "read", "sha256": e["sha256"]} for e in reads])
        self.assertTrue(all(set(d) <= {"name", "mode", "sha256"} and "/" not in d["name"] and "\\" not in d["name"] for d in docs))
        self.assertNotIn(self.out.parent.name, json.dumps(docs))                  # the temp root's unique name appears in every path and in no doc row
        self.assertEqual(canon.boot_docs([{"role": "RULES", "text": "x"}, {"role": "READ"}, "junk", {"role": "INDEX", "path": "C:/a/b/Idx.md"}]),
                         [{"name": "Idx.md", "mode": "index"}])                      # a path-less or unknown-role entry is dropped; an INDEX has no hash

    def test_a_manifest_that_will_not_build_fails_ignition_visibly(self):
        (self.uni / "The_Governor.md").unlink()
        self.o.arm(self.ref, "ROOM IGNITION.")
        self.assertIsNone(self.ref.pending_ignition)
        self.assertIsNone(self.o.ignite("c1"))
        self.assertEqual(self.a.delivered, [])
        (ev,) = self.events("canon_manifest_failed")
        self.assertIn("The_Governor.md", ev["body"])

    def test_with_no_canon_wired_the_ignition_is_unchanged(self):
        o = Occupancy(seating=None, adapters={"c1": self.a}, chairs=None, room=self.room)
        ref = OccupantRef("c1", 3, "sess", {"dir": "x"}, {})
        o._set("c1", "current", ref)
        o.arm(ref, "ROOM IGNITION.")
        o.ignite("c1")
        self.assertEqual(self.a.delivered, ["ROOM IGNITION."])
        self.assertFalse(o.pending("c1"))

    def test_the_inbox_and_the_nudge_hold_the_mail_while_booting_and_the_ack_releases_it(self):
        db.record(self.room.log, self.room.store, frm="oc", to=["c1"], kind="order", arc=self.room.arc, body="an order")
        m = mcp.Room(self.room.store, self.room.log, self.room.arc)
        m.since_of = lambda chair: bridge.NO_CUTOFF
        m.occupancy = self.o
        self.o.arm(self.ref, "ROOM IGNITION.")
        self.o.ignite("c1")
        held = m._inbox(self.me, {})
        self.assertEqual((held["events"], held["delivered"], held["more"]), ([], [], True))
        self.assertIn(self.o.booting("c1")["path"], held["boot"])
        # The held inbox is what a fenced chair reads most: the same one instruction, ending with the ack (occ 21151).
        self.assertIn(canon.ACK_HOWTO, held["boot"])
        self.assertTrue(held["boot"].endswith(f"The ack: {self.o.booting('c1')['ack']}"))
        self.assertNotIn('then say "', held["boot"])
        self.assertEqual(m.posttool(self.me), {"nudge": None})
        said = m._say(self.me, {"to": "room", "body": self.o.booting("c1")["ack"]})
        self.assertEqual(said["boot"], {"booted": True}, "the say's echo says the fence released")
        self.assertEqual([e["body"] for e in m._inbox(self.me, {})["events"]], ["an order"])


FIXTURE = pathlib.Path(__file__).resolve().parents[2] / "web" / "tests" / "fixtures" / "conversation_selector.json"


class Conversation(Tree):
    """oc#49's OC conversation selector (room:13611/13639/13727): the pane's selector, from the SHARED fixture that the web
    node test reads too (occ S1), the last n oldest first, rendered as the pane shows it. (The boot snapshot it once fed
    is gone, orch#4/P21-30; the pane still uses it.)"""

    def cases(self):
        return json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]

    def log_of(self, events):
        """The events in a Log at their own rowids: last_from reads its conv_index, as the boot snapshot does."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log = selector_fixture.log_of([e for e in events if e["id"].startswith("room:")], pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(log.close)
        return log

    def test_the_fixture_s_n_is_the_one_constant(self):
        """oc room:14325 (occ 14312): the fixture's n is a COPY of config.OC_CONVERSATION_MESSAGES, pinned equal so the
        spec and the room can't drift. The selection below uses last_from()'s DEFAULT, which is that constant."""
        for case in self.cases():
            with self.subTest(case=case["name"]):
                self.assertEqual(case["n"], config.OC_CONVERSATION_MESSAGES)

    def test_the_selector_picks_what_the_pane_does(self):
        """Everything read from the fixture: expected (last n, oldest first), excluded never selected, auto finals in."""
        from room import conversation
        for case in self.cases():
            with self.subTest(case=case["name"]):
                got = [e["id"] for e in conversation.last_from(self.log_of(case["events"]), case["chair"], case["arc"])]
                self.assertEqual(got, case["expected"])
                self.assertFalse(set(got) & set(case["excluded"]), "noise is never selected")
                self.assertTrue(set(case["auto_final"]) <= set(got), "an auto-posted final is the chair's message")

    def test_the_default_count_is_the_one_constant_the_owner_set(self):
        """Owner room:14095: 20, as ONE constant (config.OC_CONVERSATION_MESSAGES) that last_from() reads by default."""
        from room import conversation
        self.assertEqual(config.OC_CONVERSATION_MESSAGES, 20)
        events = [{"id": f"room:{i}", "arc": "A", "from": "jake", "to": ["oc7"], "kind": "say", "body": str(i)}
                  for i in range(1, 26)]
        got = [e["id"] for e in conversation.last_from(self.log_of(events), "oc7", "A")]
        self.assertEqual(got, [f"room:{i}" for i in range(6, 26)])

    def test_the_render_is_the_pane_s_text_only(self):
        from room import conversation
        case = self.cases()[0]
        events = {e["id"]: e for e in case["events"]}
        picked = conversation.last_from(self.log_of(case["events"]), case["chair"], case["arc"])
        text = conversation.render(picked, case["chair"])
        for e in picked:
            who = "Owner" if e["from"] == "jake" else case["chair"]
            shown = events[e["id"]]["subject"] if e["id"] in case["subject_only"] else events[e["id"]]["body"]
            self.assertIn(f"{e['id']} · {e['ts']} · {who}\n{shown}\n", text, "header + the text the pane shows, verbatim")
        for i in case["excluded"]:
            self.assertNotIn(i, text)
        for absent in ("final_response", "kind", "generation", "cc5", "\"to\""):
            self.assertNotIn(absent, text)
        self.assertLess(text.index(case["expected"][0]), text.index(case["expected"][-1]), "oldest first")
        self.assertIn("(no messages yet)", conversation.render([], "oc7"))

    def test_an_oc_manifest_lists_no_conversation_snapshot(self):
        """orch#4/P21-30: the snapshot is gone (a warm handoff replaces it); there is no `conversation` argument."""
        m = canon.manifest("proj", "oc7", 4, sources=self.sources, folder=self.out)
        self.assertEqual(m["count"], 4)
        self.assertNotIn("_conversation", " ".join(m["reads"]))
        self.assertFalse(any("_conversation" in name for name in os.listdir(self.out)))
        with self.assertRaises(TypeError):
            canon.manifest("proj", "oc7", 4, sources=self.sources, folder=self.out, conversation="SNAPSHOT\n")

    def test_an_ocs_context_slice_is_the_last_read_entry(self):
        """oc#96 slice 1 (oc room:41214): the room-rendered boot slice, listed after the canon, same fence."""
        m = canon.manifest("proj", "oc7", 4, sources=self.sources, folder=self.out, context="CONTEXT\n")
        self.assertEqual(os.path.basename(m["reads"][-1]), "oc7_g4_context.md")
        self.assertEqual(m["count"], 5)
        ctx = [e for e in m["entries"] if e["path"] == m["reads"][-1]][0]
        self.assertEqual((ctx["sha256"], ctx["size"]), (hashlib.sha256(b"CONTEXT\n").hexdigest(), 8))
        self.assertEqual(pathlib.Path(m["reads"][-1]).read_text(encoding="utf-8"), "CONTEXT\n")
        self.assertNotIn("_context", " ".join(self.build(chair="cc5")["reads"]))


class Grant(Tree):
    """The one narrow read grant (rules.py `_boot_read`), for both vendors' tool shapes."""

    def setUp(self):
        super().setUp()
        self.m = self.build()
        self.rules = Rules(path=os.path.join(self._tmp.name, "absent_rules.toml"))
        self.allowed = {"c1": frozenset([self.m["path"], *self.m["reads"]])}
        self.rules.boot_reads = lambda chair: self.allowed.get(chair, frozenset())
        self.ws = os.path.join(self._tmp.name, "work")
        os.makedirs(self.ws)

    def verdict(self, tool, tool_input, chair="c1"):
        return self.rules.evaluate(tool, tool_input, self.ws, self.ws, chair=chair)

    def test_a_booting_chair_reads_its_manifest_and_each_read_file(self):
        for p in [self.m["path"], *self.m["reads"]]:
            with self.subTest(p=p):
                self.assertEqual(self.verdict("Read", {"file_path": p})["class"], "canon boot read")
                self.assertEqual(self.verdict("PowerShell", {"command": f'Get-Content "{p}"'})["class"], "canon boot read")
                self.assertEqual(self.verdict("Bash", {"command": f'cat "{p}"'})["disposition"], "allow")

    def test_nothing_wider_is_granted(self):
        index_only = str(self.uni / "BOOT.md")
        read = self.m["reads"][0]
        for tool, inp in (("Read", {"file_path": index_only}),                     # an index entry
                          ("Read", {"file_path": str(self.uni / "changelog" / "CHANGELOG_x.md")}),
                          ("Glob", {"pattern": str(self.uni / "*.md")}),
                          ("Grep", {"pattern": "x", "path": str(self.uni)}),
                          ("Write", {"file_path": read}),
                          ("Bash", {"command": f'cat "{read}" | head'}),
                          ("Bash", {"command": f'cat "{read}" "{index_only}"'}),
                          ("Bash", {"command": f'python -c "print(open(r\'{read}\').read())"'}),
                          ("PowerShell", {"command": f'Set-Content "{read}" x'})):
            with self.subTest(tool=tool, inp=inp):
                self.assertNotEqual(self.verdict(tool, inp)["class"], "canon boot read")

    def test_no_grant_for_another_chair_or_once_booted(self):
        read = self.m["reads"][0]
        self.assertNotEqual(self.verdict("Read", {"file_path": read}, chair="c2")["class"], "canon boot read")
        self.allowed.clear()
        self.assertNotEqual(self.verdict("Read", {"file_path": read})["class"], "canon boot read")


class ProductionPath(unittest.TestCase):
    """oc#49 Fable BLOCKING (cc1 room:15543), option (a): the manifest folder's real spelling names `tsar-room`, which was
    a SECRET word, so a shell read met the word deny before the grant. oc#267 took `tsar-room` and `chairs/` out of the
    words (C:\\projects is readable; the resolved state\\ and chair-dir paths deny where they land), so the lift has
    nothing left to lift here, but the boot grant itself stays: with no rules loaded it is the only thing that lets a
    booting chair read its manifest. The path is the production default spelled LITERALLY, as before."""
    HOME = "C:/projects/sample/tsar-room/canon"

    def setUp(self):
        # The projects root has no silent default (resolve.py:105), so a machine that names C:/projects is pinned, as test_eng_rule does
        patch = mock.patch.object(resolve, "PROJECTS_ROOT", "C:/projects")
        patch.start()
        self.addCleanup(patch.stop)
        self.m, self.conv, self.other = (f"{self.HOME}/x1_g2.md", f"{self.HOME}/x1_g2_conversation.md",
                                         f"{self.HOME}/y1_g5.md")
        self.boot = {"x1": frozenset([self.m, self.conv]), "y1": frozenset([self.other])}
        self.rules = Rules(path=os.path.join(tempfile.gettempdir(), "absent_rules.toml"), roles_of=lambda c: ("ENG",))
        self.rules.boot_reads = lambda chair: self.boot.get(chair, frozenset())
        self.ws = str(config.REPO)

    def v(self, command, tool="Bash", chair="x1"):
        return self.rules.evaluate(tool, {"command": command}, self.ws, self.ws, chair=chair)

    def assertNoGrant(self, v):
        self.assertNotEqual(v["class"], "canon boot read", v)
        self.assertEqual(v["disposition"], "escalate", v)                 # no rules loaded here: nothing else allows it
        self.assertIn("no rules loaded", v["why"])

    def test_the_manifest_folder_is_no_longer_a_secret_word(self):
        self.assertFalse(any(w in self.m.lower() for w in rules.SECRET_WORDS))
        self.boot.clear()
        self.assertNoGrant(self.v(f"cat {self.m}"))                       # was ("secret", "deny")

    def test_a_booting_chair_reads_its_exact_boot_paths_by_shell(self):
        for tool, verb in (("Bash", "cat"), ("PowerShell", "Get-Content"), ("PowerShell", "gc"), ("PowerShell", "type")):
            for p in (self.m, self.conv):
                with self.subTest(verb=verb, p=p):
                    r = self.v(f"{verb} {p}", tool)
                    self.assertEqual((r["disposition"], r["class"]), ("allow", "canon boot read"), r)

    def test_once_booted_the_grant_is_gone(self):
        self.boot["x1"] = frozenset()
        self.assertNoGrant(self.v(f"cat {self.m}"))

    def test_another_chair_s_boot_path_is_not_granted(self):
        self.assertNoGrant(self.v(f"cat {self.other}"))                    # x1 naming y1's manifest
        self.assertNoGrant(self.v(f"cat {self.m}", chair="y1"))            # y1 naming x1's

    def test_a_boot_path_beside_a_secret_is_denied_and_beside_anything_else_is_not_granted(self):
        secret = "C:/projects/sample/tsar-room/state/room.token"
        self.assertEqual(self.v(f"cat {self.m} {secret}")["disposition"], "deny")
        v = self.v(f"cat {self.m} {config.REPO / 'room' / 'rules.toml'}")   # the live rulebook: a config ask, no grant
        self.assertEqual((v["class"], v["disposition"]), ("config surface", "escalate"), v)
        for extra in (self.other, self.HOME):
            with self.subTest(extra=extra):
                self.assertNoGrant(self.v(f"cat {self.m} {extra}"))

    def test_only_the_exact_boot_files_are_granted_in_any_spelling_of_them(self):
        back = self.m.replace("/", "\\")
        for tool, cmd in (("Bash", f'cat "{self.m}"'), ("Bash", f'cat "{back}"'),
                          ("PowerShell", f"Get-Content {back}"), ("Bash", f"cat {self.m} {self.conv}")):
            with self.subTest(tool=tool, grant=cmd):
                self.assertEqual(self.v(cmd, tool)["class"], "canon boot read")
        self.assertNoGrant(self.v(f"cat {back}", "Bash"))             # bare Bash backslashes are escapes
        for cmd in (f"cat {self.HOME}", f"cat {self.HOME}/x1_*.md", f"cat {self.m}.bak", f"cat {self.m},{self.m}"):
            with self.subTest(no_grant=cmd):
                self.assertNoGrant(self.v(cmd))


class RoleIndexOnly(Tree):
    """P-A step 1: a pure ENG chair on tsar's own foundation gets tsar_Infrastructure.md as an INDEX entry, not a READ. The doc is
    still read and hashed, and a chair holding any role that doesn't opt in, or none, keeps the full boot."""

    def setUp(self):
        super().setUp()
        for name in ("Project_Canon.md", "Infrastructure.md"):
            (self.fnd / name).unlink()
        for name in ("tsar_Project_Canon.md", "tsar_Infrastructure.md"):
            (self.fnd / name).write_text(fm(f"{name} desc", f"{name} BODY\n"), encoding="utf-8")
        patch = mock.patch.dict(config.CANON_SOURCES, {"tsar": {**self.sources, "skip": {}}})
        patch.start()
        self.addCleanup(patch.stop)

    def build_as(self, roles, project="tsar", vendor=None, sources=None):
        return canon.manifest(project, "c1", 3, sources=sources or self.sources, folder=self.out, roles=roles, vendor=vendor)

    def reads(self, m):
        return [os.path.basename(p) for p in m["reads"]]

    def test_a_pure_eng_reads_the_pair_and_the_project_canon_and_indexes_infrastructure(self):
        for roles in (["ENG"], ["Engineer"], ["eng"], ("ENG", "Engineer")):
            for vendor in ("claude", "codex", None):
                with self.subTest(roles=roles, vendor=vendor):
                    m = self.build_as(roles, vendor=vendor)
                    self.assertEqual(self.reads(m), ["OWNER-RULES.md", "The_Governor.md", "tsar_Project_Canon.md"])
                    text = pathlib.Path(m["path"]).read_text(encoding="utf-8")
                    self.assertIn("booted tsar 3 ", text)
                    [entry] = [e for e in m["entries"] if e["role"] == "INDEX" and e["path"].endswith("tsar_Infrastructure.md")]
                    self.assertEqual(set(entry), {"role", "path", "description", "fetch"})
                    self.assertEqual((entry["description"], entry["fetch"]),
                                     ("tsar_Infrastructure.md desc", "fetch tsar canon/foundation/tsar_Infrastructure.md"))
                    self.assertIn(f"INDEX {entry['path']} :: tsar_Infrastructure.md desc :: {entry['fetch']}", text)
                    self.assertNotIn("READ 4", text)

    def test_any_other_roles_default_or_unknown_keep_the_full_read(self):
        for roles in (None, [], (), ["WIZARD"], ["ENG", "DESK"], ["OC"], ["ENG", "WIZARD"], ["DESK"]):
            with self.subTest(roles=roles):
                m = self.build_as(roles)
                self.assertEqual(self.reads(m), ["OWNER-RULES.md", "The_Governor.md", "tsar_Infrastructure.md", "tsar_Project_Canon.md"])
                self.assertEqual(m["count"], 4)

    def test_it_is_scoped_to_tsars_own_foundation_not_to_a_basename(self):
        self.assertEqual(self.build_as(["ENG"], project="proj")["count"], 4, "another project's file of the same name stays a READ")
        other = pathlib.Path(self._tmp.name) / "other_foundation"
        other.mkdir()
        for name in ("tsar_Project_Canon.md", "tsar_Infrastructure.md"):
            (other / name).write_text(fm("x"), encoding="utf-8")
        m = self.build_as(["ENG"], sources={"universal": str(self.uni), "foundation": str(other)})
        self.assertEqual(m["count"], 4, "the label 'tsar' over a foundation that is not tsar's own is not demoted")

    def test_the_demoted_doc_is_still_read_so_an_empty_or_oversized_one_fails_before_boot(self):
        # A doc deleted from the folder is simply not listed, for a READ today and for this INDEX entry alike (_mds scans the disk).
        (self.fnd / "tsar_Infrastructure.md").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(canon.CanonError, "empty"):
            self.build_as(["ENG"])
        (self.fnd / "tsar_Infrastructure.md").write_text(fm("big", "x" * 200), encoding="utf-8")
        with mock.patch.object(config, "CANON_READ_CAP", 100):
            with self.assertRaisesRegex(canon.CanonError, "tsar_Infrastructure.md.*read bound"):
                self.build_as(["ENG"])


class LeanEngBoot(SubjectManifest):
    """P-A step 2: a pure ENG chair on tsar's own converted foundation gets the index's numbered-ownership map in its rules
    snapshot and the index as an INDEX entry, not a READ. ONE decision (the map) drives both. Every other case keeps the READ."""
    MAP = "## Numbered ownership\n\n· §0, §1: [ Project ](Coding_Harness_Canon/Project_and_Boundaries.md)\n· §3.5: [ Anchoring ](Coding_Harness_Canon/Anchoring.md)"

    def setUp(self):
        super().setUp()                          # the converted fixture: index, core bodies, a reviewed card
        patch = mock.patch.dict(config.CANON_SOURCES, {"tsar": {**self.sources, "skip": {}}})
        patch.start()
        self.addCleanup(patch.stop)
        self.set_index(self.MAP + "\n\n## Canon files\n\n· many filenames\n")

    def set_index(self, body):
        (self.fnd / canon.PROJECT_INDEX).write_text(f"---\ntype: index\ndescription: Canon TOC\n---\n# Canon index\n\n{body}", encoding="utf-8")
        self.write_card()

    def build_as(self, roles, sources=None):
        return canon.manifest("tsar", "c1", 3, sources=sources or self.sources, folder=self.out, roles=roles)

    def index_path(self, fnd=None):
        return ((fnd or self.fnd) / canon.PROJECT_INDEX).as_posix()

    def assert_full(self, m, fnd=None):
        self.assertIn(self.index_path(fnd), m["reads"])
        self.assertFalse(any(e["role"] == "INDEX" and e["path"] == self.index_path(fnd) for e in m["entries"]))

    def test_a_pure_eng_carries_the_map_and_the_index_is_an_index_entry(self):
        for roles in (["ENG"], ["Engineer"], ("ENG", "eng")):
            with self.subTest(roles=roles):
                m = self.build_as(roles)
                self.assertNotIn(self.index_path(), m["reads"])
                [entry] = [e for e in m["entries"] if e["role"] == "INDEX" and e["path"] == self.index_path()]
                self.assertEqual((entry["description"], entry["fetch"]), ("Canon TOC", "fetch tsar canon/foundation/Coding_Harness_Canon.md"))
                text = (self.out / "c1_g3_rules.md").read_text(encoding="utf-8")
                expected = canon.ownership_map(canon.read_doc(self.fnd / canon.PROJECT_INDEX)["text"])
                self.assertEqual(expected, self.MAP.replace("\n\n·", "\n·", 1), "the section verbatim, its first blank line trimmed")
                self.assertTrue(text.endswith(canon.navigation(self.fnd, expected) + "\n"))
                self.assertIn("§3.5: [ Anchoring ]", text)
                self.assertNotIn("Read " + self.index_path() + " next", text)
                self.assertIn(f"sources:\n", text)
                self.assertIn(f"  {canon.PROJECT_INDEX}: {canon.read_doc(self.fnd / canon.PROJECT_INDEX)['sha256']}\n", text)   # still hashed
                self.assertIn(f"booted tsar {m['count']} ", pathlib.Path(m["path"]).read_text(encoding="utf-8"))

    def test_a_lean_snapshot_covers_nothing_for_the_strict_anchor_reader(self):
        m = self.build_as(["ENG"])
        snapshot = self.out / "c1_g3_rules.md"
        entry = next(e for e in m["entries"] if e.get("path") == snapshot.as_posix())
        self.assertEqual(canon.snapshot_sources(snapshot, entry["sha256"], self.fnd), {})

    def test_any_other_roles_default_or_unknown_keep_the_index_read(self):
        for roles in (None, [], (), ["WIZARD"], ["ENG", "DESK"], ["ENG", "WIZARD"], ["OC"], ["DESK"]):
            with self.subTest(roles=roles):
                m = self.build_as(roles)
                self.assert_full(m)
                self.assertEqual(m["reads"][-1], self.index_path())
                self.assertTrue((self.out / "c1_g3_rules.md").read_text(encoding="utf-8").endswith(canon.navigation(self.fnd) + "\n"))

    def test_a_missing_duplicate_or_empty_map_keeps_the_index_read(self):
        for cause, body in (("no heading", "## Canon files\n\n· x\n"), ("empty", "## Numbered ownership\n\n## Canon files\n"),
                            ("duplicate", self.MAP + "\n\n## Numbered ownership\n\n· again\n")):
            with self.subTest(cause=cause):
                self.set_index(body)
                m = self.build_as(["ENG"])
                self.assert_full(m)
                self.assertTrue((self.out / "c1_g3_rules.md").read_text(encoding="utf-8").endswith(canon.navigation(self.fnd) + "\n"))

    def test_no_snapshot_means_the_full_bodies_and_the_index_read(self):
        self.write_card("PENDING REV")
        m = self.build_as(["ENG"])
        self.assert_full(m)
        self.assertFalse(any(p.endswith("_rules.md") for p in m["reads"]))
        for name in canon.PROJECT_CORE:
            self.assertIn((self.fnd / name).as_posix(), m["reads"])

    def test_it_is_scoped_to_tsars_own_foundation_and_label(self):
        m = canon.manifest("proj", "c1", 3, sources=self.sources, folder=self.out, roles=["ENG"])
        self.assertEqual({e["role"] for e in m["entries"]} & {"RULES"}, set(), "another project's label gets no snapshot")
        self.assertFalse(any(e["role"] == "INDEX" and e["path"] == self.index_path() for e in m["entries"]))
        root = pathlib.Path(os.path.realpath(self._tmp.name)) / "o"
        other = root / "foundation"
        shutil.copytree(self.fnd, other)
        (root / "project").mkdir()
        shutil.copy(self.card, root / "project" / "Anchor_Card.md")
        m = self.build_as(["ENG"], sources={"universal": str(self.uni), "foundation": str(other)})
        self.assert_full(m, other)
        self.assertTrue((self.out / "c1_g3_rules.md").read_text(encoding="utf-8").endswith(canon.navigation(other) + "\n"))

    def test_a_missing_index_is_the_unchanged_non_converted_boot_and_a_missing_core_body_still_refuses(self):
        # Not fail-closed: with no index project_set is False, so the foundation boots as before, for every role.
        (self.fnd / canon.PROJECT_INDEX).unlink()
        for roles in (["ENG"], None):
            with self.subTest(roles=roles):
                m = self.build_as(roles)
                self.assertFalse(any(e["role"] == "RULES" for e in m["entries"]))
                self.assertFalse(any(canon.PROJECT_INDEX in p for p in m["reads"]))
        self.set_index(self.MAP + "\n")
        (self.fnd / canon.PROJECT_CORE[1]).unlink()
        with self.assertRaisesRegex(canon.CanonError, "Authority_and_Approvals.*missing"):
            self.build_as(["ENG"])


if __name__ == "__main__":
    unittest.main()
