"""oc#291, oc#295: an ENG chair (not DESK) that makes a structured write (Edit, Write, MultiEdit, NotebookEdit) into a
_scratch/wt tree the Desk did not bind to it asks @OC, and so does a chair holding a live binding that writes main's checkout;
an unbound chair keeps today's verdict in the checkout, and its own bound worktree, the rest of _scratch and sibling repos
keep theirs. The rule is rules.toml's `protected_write`, judged by rules._protected_write over every resolved target and
looked up (at most once per call) only for a rule that carries the key.

    python -m unittest room.tests.test_eng_write_bound
"""

import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import config, resolve, rules, worktrees
from room.tests.test_roles import Frozen

ROLES = {"eng": ("ENG",), "eng2": ("ENG",), "free": ("ENG",), "dsk": ("ENG", "DESK"), "oc": ("OC",), "rev": ("REV",)}


def junction(link, target):
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        pathlib.Path(link).symlink_to(target, target_is_directory=True)   # the POSIX form of a directory junction


class Bound(Frozen):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(os.path.realpath(tmp.name))
        self.proj = self.root / "proj"
        self.mine = self.proj / "_scratch" / "wt" / "mine"
        self.theirs = self.proj / "_scratch" / "wt" / "theirs"
        self.unbound = self.proj / "_scratch" / "wt" / "unbound"
        for d in (self.proj / "room", self.mine / "room", self.theirs / "room", self.unbound / "room",
                  self.proj / "_scratch" / "notes", self.proj / "trash", self.root / "sibling" / "room"):
            d.mkdir(parents=True)
        for obj, name, value in ((config, "PROJECT_DIR", self.proj), (config, "REPO", self.proj),
                                 (resolve, "PROJECTS_ROOT", str(self.root))):
            patch = mock.patch.object(obj, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.bound = {"eng": [str(self.mine)], "eng2": [str(self.theirs)]}
        self.lookups = []
        self.rule = self.make()

    def make(self, bound_of=None):
        def default(chair):
            self.lookups.append(chair)
            return self.bound.get(chair, [])
        rule = rules.Rules(config.RULES, roles_of=lambda c: ROLES.get(c, ()), permissions_of=lambda c: (),
                           bound_of=bound_of or default)
        self.assertIsNotNone(rule.current(), rule.error)
        return rule

    def verdict(self, path, chair="eng", tool="Edit", rule=None):
        return (rule or self.rule).evaluate(tool, {"file_path": str(path).replace("\\", "/"), "old_string": "a", "new_string": "b"},
                                            str(self.mine), str(self.mine), chair=chair)

    def asks(self, path, chair="eng", **kw):
        v = self.verdict(path, chair, **kw)
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "write outside the bound tree"), (str(path), v))

    def passes(self, path, chair="eng", **kw):
        v = self.verdict(path, chair, **kw)
        self.assertNotEqual((v["disposition"], v["class"]), ("escalate", "write outside the bound tree"), (str(path), v))
        self.assertEqual(v["disposition"], "allow", (str(path), v))


class ProtectedWrite(Bound):
    def test_the_bound_worktree_the_rest_of_scratch_and_a_sibling_repo_keep_today_s_verdict(self):
        for label, path in (("bound wt", self.mine / "room" / "x.py"), ("scratch notes", self.proj / "_scratch" / "notes" / "n.md"),
                            ("trash", self.proj / "trash" / "t.txt"), ("a sibling repo", self.root / "sibling" / "room" / "x.py")):
            for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                with self.subTest(label=label, tool=tool):
                    self.passes(path, tool=tool)

    def test_main_another_chair_s_worktree_and_an_unbound_one_ask(self):
        for label, path in (("main", self.proj / "room" / "x.py"), ("main root file", self.proj / "README.md"),
                            ("another chair's wt", self.theirs / "room" / "x.py"), ("an unbound wt", self.unbound / "room" / "x.py"),
                            ("the wt root", self.proj / "_scratch" / "wt" / "stray.txt")):
            for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                with self.subTest(label=label, tool=tool):
                    self.asks(path, tool=tool)

    def test_a_link_or_dotdot_into_main_asks_on_the_resolved_target(self):
        junction(self.mine / "link", self.proj / "room")
        self.asks(self.mine / "link" / "x.py")
        self.asks(self.mine / ".." / ".." / ".." / "room" / "x.py")
        self.asks(self.mine / ".." / "theirs" / "room" / "x.py")
        self.passes(self.mine / "room" / ".." / "room" / "x.py")

    def test_every_resolved_target_is_judged_not_just_one(self):
        res = {"judged": [("a", resolve.real(str(self.mine / "a.py")), "workspace"),
                          ("b", resolve.real(str(self.proj / "room" / "b.py")), "projects")]}
        self.assertTrue(rules._protected_write("Edit", res, lambda: [str(self.mine)]))
        self.assertFalse(rules._protected_write("Edit", {"judged": res["judged"][:1]}, lambda: [str(self.mine)]))

    def test_a_lookup_failure_or_a_stale_binding_asks_and_unrelated_paths_do_not_look_up(self):
        def broken(chair):
            raise worktrees.WorktreeError("cannot list the repo's worktrees")
        rule = self.make(broken)
        self.asks(self.mine / "room" / "x.py", rule=rule)
        self.passes(self.proj / "_scratch" / "notes" / "n.md", rule=rule)
        self.bound["eng"] = []                                             # the Desk unbound it
        self.asks(self.mine / "room" / "x.py")
        self.lookups.clear()
        self.passes(self.proj / "_scratch" / "notes" / "n.md")
        self.passes(self.root / "sibling" / "room" / "x.py")
        self.assertEqual(self.lookups, [])

    def test_desk_oc_and_non_writes_are_unchanged(self):
        self.passes(self.proj / "room" / "x.py", chair="dsk")
        self.passes(self.proj / "room" / "x.py", chair="oc")
        v = self.verdict(self.proj / "room" / "x.py", tool="Read")
        self.assertEqual(v["disposition"], "allow", v)
        self.assertFalse(rules._protected_write("Read", {"judged": [("a", resolve.real(str(self.proj / "room" / "x.py")), "projects")]},
                                                lambda: []))

    def test_an_unbound_engineer_keeps_today_s_verdict_in_the_checkout_but_not_in_a_worktree(self):
        """kestrel's engineers work the checkout itself with no worktree: a successful, empty lookup is not a binding."""
        for label, path in (("checkout code", self.proj / "room" / "x.py"), ("checkout root file", self.proj / "README.md"),
                            ("scratch notes", self.proj / "_scratch" / "notes" / "n.md"), ("trash", self.proj / "trash" / "t.txt")):
            with self.subTest(label=label):
                self.passes(path, chair="free")
        for label, path in (("another chair's wt", self.theirs / "room" / "x.py"), ("an unbound wt", self.unbound / "room" / "x.py"),
                            ("the wt root", self.proj / "_scratch" / "wt" / "stray.txt")):
            with self.subTest(label=label):
                self.asks(path, chair="free")

    def test_a_bound_engineer_writing_the_checkout_asks_and_a_failed_lookup_asks_for_anyone(self):
        self.asks(self.proj / "room" / "x.py", chair="eng")
        self.asks(self.theirs / "room" / "x.py", chair="eng")                   # a bound caller into another owner's wt
        rule = self.make(mock.Mock(side_effect=worktrees.WorktreeError("cannot list the repo's worktrees")))
        for chair in ("eng", "free"):
            with self.subTest(chair=chair):
                self.asks(self.proj / "room" / "x.py", chair=chair, rule=rule)
                self.passes(self.proj / "_scratch" / "notes" / "n.md", chair=chair, rule=rule)

    def test_a_workspace_setting_on_main_exempts_nothing_for_a_bound_chair_only(self):
        for chair, asks in (("eng", True), ("free", False)):
            v = self.rule.evaluate("Edit", {"file_path": str(self.proj / "room" / "x.py"), "old_string": "a", "new_string": "b"},
                                   str(self.proj), str(self.proj), chair=chair)
            self.assertEqual(v["class"] == "write outside the bound tree", asks, (chair, v))

    def test_the_lookup_runs_once_for_a_matching_write_and_never_for_the_rest(self):
        self.asks(self.theirs / "room" / "x.py")
        self.assertEqual(self.lookups, ["eng"])                              # one lookup, though the rule list is longer
        self.lookups.clear()
        for chair in ("dsk", "oc", "rev"):                                   # the rule's holds/lacks stop these first
            self.verdict(self.theirs / "room" / "x.py", chair=chair)
        self.rule.evaluate("Write", {"content": "x"}, str(self.mine), str(self.mine), chair="eng")    # no path at all
        self.rule.evaluate("Bash", {"command": "echo hi"}, str(self.mine), str(self.mine), chair="eng")
        self.assertEqual(self.lookups, [])

    def test_a_config_path_in_main_keeps_its_own_ask(self):
        v = self.verdict(self.proj / ".git" / "config")
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("escalate", "config surface", "builtin"), v)

    def test_a_secret_inside_main_still_denies(self):
        """A synthetic room state dir cut inside the temp main: the secret deny outranks the new ask, for every writer."""
        state = self.proj / "state"
        state.mkdir()
        with mock.patch.object(config, "STATE", state):
            for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                with self.subTest(tool=tool):
                    v = self.verdict(state / "room.token", tool=tool)
                    self.assertEqual((v["disposition"], v["class"], v["rule"]), ("deny", "secret", "builtin"), v)


if __name__ == "__main__":
    unittest.main()
