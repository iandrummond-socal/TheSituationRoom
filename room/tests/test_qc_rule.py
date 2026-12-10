"""The QC chair under oc#267 (the owner 10-7): its instrument (pinned ruff and complexipy, occ's QC scripts, read-only git) has no
row any more, so each is allowed by default like any command. What still binds a QC or REV chair: a write outside its OWN
workspace is DENIED (rules.toml's `own_tree = false` review-seat rows) even under C:\\projects, a commit or push is denied,
and a chain that carries a delete is denied.

    python -m unittest room.tests.test_qc_rule
"""
import os
import pathlib
import tempfile

from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

WINDOWS = os.name == "nt"
# A drive path is not absolute on POSIX, so the pinned checkout, its tools and the outside targets are spelled per platform.
PROJECTS = "C:/projects/sample" if WINDOWS else os.path.realpath("/tmp/projects/sample")
REPO = r"C:\projects\sample\tsar" if WINDOWS else os.path.join(PROJECTS, "tsar")
OTHER = r"C:\projects\sample\other" if WINDOWS else os.path.join(PROJECTS, "other")
USER_HOME = r"C:\Users\someone" if WINDOWS else os.path.realpath("/tmp/users/someone")
V = REPO + (r"\_scratch\qc\.venv\Scripts" if WINDOWS else "/_scratch/qc/.venv/Scripts")
T = REPO + (r"\_scratch\compaction\occ_tools" if WINDOWS else "/_scratch/compaction/occ_tools")


def setUpModule():
    rootfix.pin(REPO, projects=PROJECTS)       # the fixtures spell the checkout as this literal root (P49-10 @ROOT@), under a projects root
DEFAULT_ALLOWED = [
    rf"{V}\ruff.exe check {REPO}\room\bridge.py",
    rf"{V}\ruff.exe check --fix {REPO}\room",
    rf"{V}\complexipy.exe {REPO}\room\migrate.py",
    rf"{V}\python.exe {T}\qc_commit.py 01b55d3",
    rf"{V}\python.exe -c print(1)",
    rf"git -C {REPO} show --stat 01b55d3",
    rf"git -C {REPO}\_scratch\wt\browser diff",
    rf"git -C {OTHER} show",
    rf"git -C {REPO} diff --output=x.patch",
]
STILL_STOPPED = {
    rf"{V}\ruff.exe --version; git -C {REPO} commit -m x": "deny",       # a commit
    rf"git -C {REPO} push origin main": "deny",
    rf"{V}\ruff.exe check {REPO}\room; Remove-Item x": "deny",           # a delete in a chain
}


class QcDefault(Frozen):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = str(pathlib.Path(self._tmp.name))
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, command, tool="PowerShell"):
        return self.r.evaluate(tool, {"command": command}, self.ws, self.ws, chair=chair)

    def test_the_qc_instrument_is_allowed_by_default_for_every_chair(self):
        for chair in ("occ", "cc2", "cxc", "c1", None):
            for cmd in DEFAULT_ALLOWED:
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(chair=chair, cmd=cmd, tool=tool):
                        v = self.ev(chair, cmd, tool)
                        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_commit_a_push_and_a_delete_are_still_denied(self):
        for chair in ("occ", "cxc"):
            for cmd, want in STILL_STOPPED.items():
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertEqual(self.ev(chair, cmd)["disposition"], want)


class ReviewSeatOwnTree(Frozen):
    """oc#267: REV and QCA write only inside their OWN workspace. Everything under C:\\projects is in the tree for an
    author, but `own_tree = false` denies a reviewer there, and outside C:\\projects too."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = pathlib.Path(self._tmp.name)
        self.r = rules.Rules(config.RULES, permissions_of=lambda c: ())
        self.assertIsNotNone(self.r.current(), self.r.error)

    def write(self, chair, path, tool="Write"):
        ti = {"file_path": str(path), "content": "x"} if tool == "Write" else \
             {"file_path": str(path), "old_string": "a", "new_string": "b"}
        return self.r.evaluate(tool, ti, str(self.ws), str(self.ws), chair=chair)

    def test_a_reviewer_writes_inside_its_own_workspace(self):
        for chair in ("cxc", "cxw", "occ"):
            for tool in ("Write", "Edit"):
                with self.subTest(chair=chair, tool=tool):
                    v = self.write(chair, self.ws / "notes" / "x.md", tool)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_reviewer_is_denied_a_write_outside_its_workspace_under_c_projects_or_not(self):
        for chair in ("cxc", "cxw", "occ"):
            for target in (os.path.join(REPO, "room", "x.py"), os.path.join(OTHER, "x.py"),
                           os.path.join(USER_HOME, "x.txt"), str(self.ws.parent / "sibling.txt")):
                for tool in ("Write", "Edit"):
                    with self.subTest(chair=chair, target=target, tool=tool):
                        v = self.write(chair, target, tool)
                        self.assertEqual((v["disposition"], v["class"]), ("deny", "review seat"), v)

    def test_one_stray_path_spoils_it_and_an_author_is_not_a_reviewer(self):
        v = self.r.evaluate("MultiEdit", {"file_path": os.path.join(REPO, "room", "x.py"), "edits": []},
                            str(self.ws), str(self.ws), chair="cxc")
        self.assertEqual((v["disposition"], v["class"]), ("deny", "review seat"), v)
        for chair in ("cc2", "c1", None):
            v = self.write(chair, os.path.join(REPO, "room", "x.py"))
            self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), (chair, v))
            v = self.write(chair, os.path.join(USER_HOME, "x.txt"))
            self.assertEqual((v["disposition"], v["class"]), ("escalate", "write outside the tree"), (chair, v))


class RoleKeyType(Frozen):
    """A `holds`/`lacks` that is not a string (a TOML array) is a RulesError, so a bad rules edit keeps the last good
    policy instead of raising past Rules.current (oc room:137666)."""
    ROW = ('profile = "present"\nhold_s = 120\n\n[[rule]]\nclass = "probe"\nwhy = "probe"\ndisposition = "allow"\n'
           'tool = ["Bash"]\n{key} = {value}\n')

    def test_an_array_role_does_not_parse(self):
        for key in ("holds", "lacks"):
            with self.subTest(key=key), self.assertRaises(rules.RulesError) as cm:
                rules.parse(self.ROW.format(key=key, value='["QCA"]'))
            self.assertIn("must name a built role", str(cm.exception))

    def test_the_old_qc_spelling_still_parses(self):
        rules.parse(self.ROW.format(key="holds", value='"QC"'))
