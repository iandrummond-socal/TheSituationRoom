"""P46-7: a room whose home holds wt_root.json {"sibling": true} keeps its builder worktrees in ONE computed sibling folder,
<parent>/<project folder>-wt, outside the project. worktrees.root() names it; every judging site in rules.py reads it.
Unmarked rooms (tsar included) keep <project>/_scratch/wt byte for byte. A root that cannot be proven fails closed.

    python -m unittest room.tests.test_wt_root
"""

import os
import pathlib
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from room import config, registry, resolve, rules, steward_gitops, worktrees
from room.tests import test_eng_write_bound as base

MARK = '{"sibling": true}'


def junction(link, target):
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        pathlib.Path(link).symlink_to(target, target_is_directory=True)   # the POSIX form of a directory junction


def linked(project, tree):
    """A registered linked worktree as git writes it: a .git FILE naming <project>/.git/worktrees/<name>, which names it back."""
    tree.mkdir(parents=True, exist_ok=True)
    admin = project / ".git" / "worktrees" / tree.name
    admin.mkdir(parents=True, exist_ok=True)
    (tree / ".git").write_text(f"gitdir: {admin.as_posix()}\n", encoding="utf-8")
    (admin / "gitdir").write_text(f"{(tree / '.git').as_posix()}\n", encoding="utf-8")
    return str(tree)


class Root(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(os.path.realpath(tmp.name))
        self.proj, self.home = self.base / "dune", self.base / "home"
        for d in (self.proj, self.home):
            d.mkdir()
        self.rows, self.homes = {}, []
        for name, value in (("load", lambda path=None: self.rows), ("homes", lambda path=None: list(self.homes))):
            patch = mock.patch.object(registry, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def mark(self, text=MARK):
        (self.home / worktrees.SIBLING_MARKER).write_text(text, encoding="utf-8")

    def root(self):
        return worktrees.root(self.proj, self.home)

    def test_no_marker_is_the_old_literal_exactly(self):
        self.assertEqual(self.root(), resolve.real(str(self.proj / "_scratch" / "wt")))
        self.assertFalse(worktrees.marked(self.home))

    def test_the_marker_names_the_one_computed_sibling(self):
        self.mark()
        self.assertEqual(self.root(), resolve.real(str(self.base / "dune-wt")))
        self.assertTrue(worktrees.marked(self.home))

    def test_a_marker_that_names_a_path_or_is_not_exactly_the_flag_is_refused_by_name(self):
        for text in ('{"sibling": true, "root": "C:/elsewhere"}', '{"root": "C:/elsewhere"}', '{"sibling": false}', '{"sibling": 1}',
                     "[]", "null", "not json", ""):
            with self.subTest(text=text):
                self.mark(text)
                with self.assertRaisesRegex(worktrees.WorktreeRootError, "sibling"):
                    self.root()

    def test_a_link_or_junction_on_the_sibling_is_refused(self):
        self.mark()
        other = self.base / "other"
        other.mkdir()
        junction(self.base / "dune-wt", other)
        with self.assertRaisesRegex(worktrees.WorktreeRootError, "link or junction"):
            self.root()

    def test_an_overlap_with_another_project_or_any_room_home_is_refused_and_the_own_row_is_not_one(self):
        self.mark()
        self.rows = {"dune": {"project_dir": str(self.proj)}}
        self.assertEqual(self.root(), resolve.real(str(self.base / "dune-wt")))          # the room's own folder
        for label, rows, homes in (("another project at the sibling", {"x": {"project_dir": str(self.base / "dune-wt")}}, []),
                                   ("another project inside it", {"x": {"project_dir": str(self.base / "dune-wt" / "app")}}, []),
                                   ("another project above it", {"x": {"project_dir": str(self.base)}}, []),
                                   ("a room home inside it", {}, [str(self.base / "dune-wt" / "home")])):
            with self.subTest(label=label):
                self.rows, self.homes = rows, homes
                with self.assertRaisesRegex(worktrees.WorktreeRootError, "overlaps"):
                    self.root()

    def test_an_absent_room_home_is_refused_by_root_and_marked_but_an_existing_one_with_no_marker_is_the_old_layout(self):
        """P46-7 F1: a home that is not there is never read as "no marker"."""
        gone = self.base / "nohome"
        for call in (lambda: worktrees.root(self.proj, gone), lambda: worktrees.marked(gone)):
            with self.assertRaisesRegex(worktrees.WorktreeRootError, "room home"):
                call()
        (self.base / "afile").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(worktrees.WorktreeRootError, "room home"):
            worktrees.root(self.proj, self.base / "afile")
        self.assertEqual(self.root(), resolve.real(str(self.proj / "_scratch" / "wt")))

    def test_a_marker_that_is_a_link_is_refused_by_root_and_marked(self):
        """P46-7 F2: a symlink (or reparse point) standing in for the marker is refused, even when its target is the exact marker."""
        target = self.base / "real_marker.json"
        target.write_text(MARK, encoding="utf-8")
        try:
            os.symlink(target, self.home / worktrees.SIBLING_MARKER)
        except (OSError, NotImplementedError):
            self.skipTest("this account cannot create a symlink")
        for call in (self.root, lambda: worktrees.marked(self.home)):
            with self.assertRaisesRegex(worktrees.WorktreeRootError, "link or reparse point"):
                call()

    def test_a_marker_that_reads_as_a_symlink_or_a_reparse_point_is_refused_without_making_one(self):
        """The same F2 refusal where this account cannot create a symlink: lstat answers a link mode or the Windows reparse attribute for the marker only."""
        self.mark()
        real = pathlib.Path.lstat
        for label, mode, attrs in (("a symlink mode", stat.S_IFLNK, 0), ("a reparse point", stat.S_IFREG, 0x400)):
            fake = mock.Mock(st_mode=mode, st_file_attributes=attrs)
            with self.subTest(label=label), mock.patch.object(pathlib.Path, "lstat", lambda p, *a, **k: fake if p.name == worktrees.SIBLING_MARKER else real(p, *a, **k)):
                for call in (self.root, lambda: worktrees.marked(self.home)):
                    with self.assertRaisesRegex(worktrees.WorktreeRootError, "link or reparse point"):
                        call()

    def test_a_sibling_over_the_stewards_home_or_a_product_secret_folder_is_refused(self):
        """P46-7 F3: the rowless Steward home and the secret roots are overlaps too, either way round."""
        self.mark()
        sibling = self.base / "dune-wt"
        for name, spot in (("steward_homes", sibling / "steward"), ("steward_homes", self.base), ("secret_roots", sibling / "keys"),
                           ("secret_roots", self.base)):
            with self.subTest(name=name, spot=str(spot)), mock.patch.object(resolve, name, return_value=(resolve.real(str(spot)),)):
                with self.assertRaisesRegex(worktrees.WorktreeRootError, "overlaps"):
                    self.root()
        self.assertEqual(self.root(), resolve.real(str(sibling)))                               # the real ones overlap nothing here

    def test_a_deeply_nested_marker_is_a_refusal_not_a_crash(self):
        """P46-7 F4: json.loads raises RecursionError on it; that is read like any other bad content."""
        self.mark("[" * 100000)
        with self.assertRaisesRegex(worktrees.WorktreeRootError, "sibling"):
            self.root()

    def test_an_unreadable_registry_is_refused_not_read_as_no_overlap(self):
        self.mark()
        with mock.patch.object(registry, "load", side_effect=registry.RegistryError("no file")):
            with self.assertRaisesRegex(worktrees.WorktreeRootError, "registry cannot be read"):
                self.root()


class Marked(base.Bound):
    """rules.py with a marked room: the sibling holds the builders' trees, and it sits OUTSIDE the project."""

    def setUp(self):
        super().setUp()
        self.home = self.root / "home"
        self.home.mkdir()
        (self.home / worktrees.SIBLING_MARKER).write_text(MARK, encoding="utf-8")
        self.sib = self.root / "proj-wt"
        for name in ("mine", "theirs", "unbound"):
            (self.sib / name / "room").mkdir(parents=True)
        for obj, name, value in ((config, "ROOM_HOME", self.home), (registry, "load", lambda path=None: {}),
                                 (registry, "homes", lambda path=None: [])):
            patch = mock.patch.object(obj, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.bound = {"eng": [str(self.sib / "mine")], "eng2": [str(self.sib / "theirs")]}

    def test_the_bound_sibling_tree_passes_and_main_asks_for_its_builder(self):
        for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.passes(self.sib / "mine" / "room" / "x.py", tool=tool)
                self.asks(self.proj / "room" / "x.py", tool=tool)

    def test_an_unbound_or_foreign_sibling_write_asks_and_so_does_the_root_itself(self):
        for chair in ("eng", "free"):
            for label, path in (("another chair's tree", self.sib / "theirs" / "room" / "x.py"),
                                ("an unbound tree", self.sib / "unbound" / "room" / "x.py"),
                                ("the root itself", self.sib / "stray.txt")):
                for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                    with self.subTest(chair=chair, label=label, tool=tool):
                        self.asks(path, chair=chair, tool=tool)

    def test_a_failed_binding_lookup_asks_in_the_sibling_too(self):
        rule = self.make(mock.Mock(side_effect=worktrees.WorktreeError("cannot list the repo's worktrees")))
        self.asks(self.sib / "mine" / "room" / "x.py", rule=rule)

    def test_a_marker_that_cannot_be_proven_makes_every_structured_write_ask(self):
        (self.home / worktrees.SIBLING_MARKER).write_text('{"sibling": false}', encoding="utf-8")
        self.assertEqual(rules._wt_root(), worktrees.NO_ROOT)
        self.asks(self.sib / "mine" / "room" / "x.py")
        self.asks(self.proj / "_scratch" / "notes" / "n.md")

    def test_the_old_scratch_wt_is_a_plain_drawer_in_a_marked_room(self):
        """The marker is the opt-in: _scratch/wt is no longer the builders' root, so it is not judged as one."""
        self.passes(self.proj / "_scratch" / "wt" / "unbound" / "room" / "x.py", chair="free")

    def test_a_config_named_file_in_the_sibling_is_code_under_review_and_a_live_one_is_not(self):
        judged = rules.config_surface_test()
        self.assertFalse(judged(resolve.real(str(self.sib / "mine" / ".claude" / "settings.json"))))
        self.assertTrue(judged(resolve.real(str(self.proj / ".claude" / "settings.json"))))
        self.assertTrue(judged(resolve.real(str(self.root / "elsewhere-wt" / "mine" / ".claude" / "settings.json"))))

    def test_a_registered_sibling_worktree_is_one_and_a_planted_or_old_layout_folder_is_not(self):
        self.assertTrue(rules._registered_worktree(linked(self.proj, self.sib / "mine")))
        self.assertFalse(rules._registered_worktree(str(self.sib / "unbound")))                   # planted: no .git file
        self.assertFalse(rules._registered_worktree(linked(self.proj, self.proj / "_scratch" / "wt" / "old")))   # the old layout
        self.assertFalse(rules._registered_worktree(str(self.sib)))                               # the root itself
        self.assertFalse(rules._registered_worktree(str(self.sib / "mine" / "room")))             # two levels down
        (self.home / worktrees.SIBLING_MARKER).write_text("{}", encoding="utf-8")
        self.assertFalse(rules._registered_worktree(str(self.sib / "mine")))                      # an unprovable root fails closed

    def test_the_stewards_worktree_add_remove_and_stash_are_refused_by_name_in_a_marked_room(self):
        for op in steward_gitops.HALF_OPS:
            with self.subTest(op=op):
                with self.assertRaises(steward_gitops._Stop) as caught:
                    steward_gitops._prepare({"op": op, "args": {}, "expect": {}}, "C:/proj", "C:/proj", lambda *a, **k: self.fail("git ran"))
                self.assertEqual(caught.exception.outcome, steward_gitops.REFUSED)
                self.assertIn("P46-7b", caught.exception.fields["reason"])
        with self.assertRaises(steward_gitops._Stop) as caught:                                       # status is a read and is not refused here
            steward_gitops._prepare({"op": "status", "args": {"worktree": "x"}, "expect": {}}, "C:/proj", "C:/proj",
                                    lambda *a, **k: {"errors": [], "worktrees": []})
        self.assertNotIn("P46-7b", caught.exception.fields["reason"])


class Unmarked(base.Bound):
    def setUp(self):
        super().setUp()
        self.home = self.root / "home"
        self.home.mkdir()
        patch = mock.patch.object(config, "ROOM_HOME", self.home)
        patch.start()
        self.addCleanup(patch.stop)

    def test_every_site_reads_the_old_literal_exactly(self):
        literal = resolve.real(str(self.proj / "_scratch" / "wt"))
        self.assertEqual(worktrees.root(), literal)
        self.assertEqual(rules._wt_root(), literal)
        self.assertFalse(worktrees.marked(self.home))
        self.assertTrue(rules._registered_worktree(linked(self.proj, self.mine)))
        self.asks(self.unbound / "room" / "x.py")
        self.passes(self.mine / "room" / "x.py")


if __name__ == "__main__":
    unittest.main()
