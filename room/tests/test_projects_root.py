"""P49-21: no silent C:/projects. With no projects root configured, the tree every chair may reach is this room's own project
folder plus a sibling worktrees root worktrees.root proves; a configured root (env override, else the machine config's
`projects_root`) is that one root. Secrets are judged first either way.

    python -m unittest room.tests.test_projects_root
"""

import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, registry, resolve, worktrees

MARK = '{"sibling": true}'
# A drive path is not absolute on POSIX, where it would read as a folder under the cwd: the same outside tree, spelled per platform.
AWAY = "C:/projects/zzz/x.py" if os.name == "nt" else os.path.realpath("/tmp/projects/zzz/x.py")
SAMPLE = ("C:/projects/sample/tsar/room/x.py" if os.name == "nt" else os.path.realpath("/tmp/projects/sample/tsar/room/x.py"))


class ProjectsTree(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(os.path.realpath(tmp.name))
        self.proj, self.home = self.base / "dune", self.base / "home"
        self.state, self.chairs = self.proj / "room" / "state", self.proj / "room" / "chairs"
        self.ws = self.base / "chairs" / "c1" / "work"           # a chair's workspace, outside the project
        for d in (self.proj, self.home, self.state, self.chairs, self.ws):
            d.mkdir(parents=True)
        self.rows, self.homes = {}, []
        for obj, name, value in ((resolve, "PROJECTS_ROOT", None), (config, "PROJECT_DIR", self.proj), (config, "ROOM_HOME", self.home),
                                 (config, "STATE", self.state), (config, "CHAIRS_ROOT", self.chairs),
                                 (registry, "load", lambda path=None: self.rows), (registry, "homes", lambda path=None: list(self.homes))):
            patch = mock.patch.object(obj, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def mark(self, text=MARK):
        (self.home / worktrees.SIBLING_MARKER).write_text(text, encoding="utf-8")

    def where(self, path):
        return resolve.Roots(str(self.ws)).root_of(resolve.real(str(path)))

    def verdict(self, path):
        return resolve.resolve("write", [str(path)], None, str(self.ws), str(self.ws))["verdict"]

    def test_unset_the_rooms_own_project_is_in_the_tree_and_nothing_else_is(self):
        self.assertEqual(self.where(self.proj / "a" / "x.py"), resolve.PROJECTS)
        self.assertEqual(self.verdict(self.proj / "a" / "x.py"), "in_tree")
        for away in (self.base / "other" / "x.py", self.base / "dune-wt" / "x.py", self.base / "dune2" / "x.py"):
            with self.subTest(away=str(away)):
                self.assertEqual(self.where(away), resolve.OUTSIDE)
                self.assertEqual(self.verdict(away), "outside")

    def test_unset_an_unrelated_c_projects_path_is_outside_the_project(self):
        for away in (AWAY, SAMPLE):
            with self.subTest(away=away):
                self.assertEqual(self.where(away), resolve.OUTSIDE)
                self.assertEqual(self.verdict(away), "outside")

    def test_unset_a_proven_sibling_worktrees_root_is_in_the_tree(self):
        self.mark()
        self.assertEqual(self.where(self.base / "dune-wt" / "leaf" / "x.py"), resolve.PROJECTS)
        self.assertEqual(self.verdict(self.base / "dune-wt" / "leaf" / "x.py"), "in_tree")
        self.assertEqual(self.where(self.proj / "a.py"), resolve.PROJECTS)                          # the project stays in
        for away in (self.base / "other" / "x.py", self.base / "dune-wt2" / "x.py", self.base / "dune-wt-room" / "x.py"):
            with self.subTest(away=str(away)):
                self.assertEqual(self.where(away), resolve.OUTSIDE)

    def test_unset_an_unprovable_sibling_leaves_only_the_project(self):
        for label, text in (("not true", '{"sibling": false}'), ("names a path", '{"sibling": true, "root": "C:/elsewhere"}'), ("not json", "x")):
            with self.subTest(label=label):
                self.mark(text)
                with self.assertRaises(worktrees.WorktreeRootError):
                    worktrees.root()
                self.assertEqual(self.where(self.base / "dune-wt" / "leaf" / "x.py"), resolve.OUTSIDE)
                self.assertEqual(self.where(self.proj / "a.py"), resolve.PROJECTS)
        self.rows = {"x": {"project_dir": str(self.base / "dune-wt")}}                               # a registered room over the sibling
        self.mark()
        with self.assertRaises(worktrees.WorktreeRootError):
            worktrees.root()
        self.assertEqual(self.where(self.base / "dune-wt" / "leaf" / "x.py"), resolve.OUTSIDE)

    def test_a_configured_root_is_that_whole_root_and_nothing_narrower(self):
        with mock.patch.object(resolve, "PROJECTS_ROOT", str(self.base)):
            for inside in (self.base / "other" / "x.py", self.base / "dune-wt" / "x.py", self.proj / "a.py"):
                with self.subTest(inside=str(inside)):
                    self.assertEqual(self.where(inside), resolve.PROJECTS)
            self.assertEqual(self.where(AWAY), resolve.OUTSIDE)
            self.assertEqual(resolve.Roots(str(self.ws), projects=str(self.proj)).root_of(resolve.real(str(self.base / "other"))),
                             resolve.OUTSIDE)                                                        # the argument wins over the patch

    def test_a_secret_is_judged_before_the_tree_in_every_case(self):
        secret = (self.state / "room.db", self.chairs / "c1" / "token.txt")
        for label, patches in (("unset", {"PROJECTS_ROOT": None}), ("configured", {"PROJECTS_ROOT": str(self.base)})):
            with self.subTest(label=label), mock.patch.multiple(resolve, **patches):
                for path in secret:
                    self.assertEqual(self.where(path), resolve.SECRET, path)
                    self.assertEqual(self.verdict(path), "secret")
                self.assertEqual(self.where(self.chairs / "c1" / "work" / "a.py"), resolve.PROJECTS)   # a chair's work is not a secret

    def test_the_tree_follows_the_project_dir_not_the_code_root(self):
        app = self.base / "app" / "abc123"
        app.mkdir(parents=True)
        with mock.patch.object(config, "REPO", app):
            self.assertEqual(self.where(self.proj / "a.py"), resolve.PROJECTS)
            self.assertEqual(self.where(app / "room" / "x.py"), resolve.OUTSIDE)


if __name__ == "__main__":
    unittest.main()
