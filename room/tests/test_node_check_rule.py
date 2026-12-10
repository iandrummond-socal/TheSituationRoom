"""oc#243: `node --check <one in-tree JS file>` is allowed for every role; every other shape still asks @VAL.

    python -m unittest room.tests.test_node_check_rule
"""
import os
import pathlib
import subprocess
import tempfile

from room import config, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"


def setUpModule():
    rootfix.pin(REPO, tree=True)        # rules.toml's @ROOT@ is this literal root here (P49-10)


CHAIRS = ("cc2", "oc", "occ", "cxc", "c1")      # an ENG, an OC, a QC, a REV and a chair holding no role
# The default cwd and workspace must be secret-free: the repo root can hold a room home (a live or retired one under
# _scratch), which judges as outside and keeps the allow from matching.
CLEAN = REPO + r"\_scratch\wt\cc6_nodecheck"


class NodeCheckRule(Frozen):
    def setUp(self):
        super().setUp()
        self.policy = rules.Rules(config.RULES)
        self.assertIsNotNone(self.policy.current(), self.policy.error)

    def verdict(self, command, chair="cc2", tool="Bash", cwd=CLEAN, workspace=CLEAN):
        return self.policy.evaluate(tool, {"command": command}, cwd, workspace, chair=chair)

    def assertAllowed(self, command, **kw):
        verdict = self.verdict(command, **kw)
        self.assertEqual((verdict["disposition"], verdict["class"]), ("allow", "node syntax check"), (command, verdict))

    def assertStillAsksVal(self, command, **kw):
        verdict = self.verdict(command, **kw)
        self.assertEqual((verdict["disposition"], verdict["class"], verdict["to"]), ("escalate", "test run", "@VAL"),
                         (command, verdict))

    def assertNotTheCheckRow(self, command, **kw):
        """oc#267: outside the row's grammar a command is never this allow (it is the default, or the VAL ask for an
        odd dashed file name)."""
        verdict = self.verdict(command, **kw)
        self.assertNotEqual(verdict["class"], "node syntax check", (command, verdict))

    def test_one_in_tree_file_is_allowed_to_every_role_in_either_shell(self):
        for chair in CHAIRS:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(chair=chair, tool=tool):
                    self.assertAllowed("node --check web/app.js", chair=chair, tool=tool)

    def test_the_accepted_spellings(self):
        for command in (
            "node --check web/app.js",
            "node --check web\\app.js",
            "node --check web/tests/test_x.mjs",
            "node --check tools/x.cjs",
            "node --check app.js",
            "node.exe --check web/app.js",
            "node --check 'web/app.js'",
            'node --check "web/app.js"',
            "  node --check web/app.js  ",
            "node --check C:/projects/sample/tsar/web/app.js",
            "node --check C:\\projects\\sample\\tsar\\_scratch\\wt\\cc6_nodecheck\\web\\app.js",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command)

    def test_a_second_argument_an_option_or_another_verb_is_not_the_allow(self):
        for command in (
            "node --check web/app.js web/b.js",
            "node --check web/app.js --input-type=module",
            "node --check --max-old-space-size=1 web/app.js",
            "node --check -e web/app.js",
            "node --check -r.js",
            "node --check --foo.js",
            "node --check -.js",
            "node --check web/-r.js",
            "node --check --require.js",
            "node --check -p web/app.js",
            "node --check",
            "node web/app.js --check",
            "node web/app.js",
            "node -e 'process.exit()'",
            "node --eval 1",
            "node -c web/app.js",
            "node --check=web/app.js",
            "node --check --require x.js web/app.js",
            "nodejs --check web/app.js",
            "node --check web/app.txt",
            "node --check web/app",
            "node --check .",
            "node --check web/",
            "node --check web/.js/",
            "python -m py_compile room/server.py",
            "powershell -Command \"[scriptblock]::Create('1')\"",
        ):
            with self.subTest(command=command):
                self.assertNotTheCheckRow(command)

    def test_chained_piped_redirected_and_substituted_forms_are_not_the_allow(self):
        for command in (
            "node --check web/app.js; calc",
            "node --check web/app.js && calc",
            "node --check web/app.js || calc",
            "node --check web/app.js | cat",
            "node --check web/app.js > out.txt",
            "node --check web/app.js 2>&1",
            "node --check web/app.js & calc",
            "node --check $(calc).js",
            "node --check `calc`.js",
            "node --check $env:TEMP/a.js",
            "node --check web/app.js\ncalc",
            "calc; node --check web/app.js",
            "echo x | node --check web/app.js",
        ):
            with self.subTest(command=command):
                self.assertNotTheCheckRow(command)

    def test_a_path_that_climbs_or_leaves_the_named_tree_is_not_the_allow(self):
        for command in (
            "node --check ../app.js",
            "node --check web/../../app.js",
            "node --check ../../../Windows/x.js",
            "node --check C:/Windows/x.js",
            "node --check C:/projects/sample/tsar-room/x.js",
            "node --check C:/projects/sample/tsar/../x.js",
            "node --check //server/share/x.js",
            "node --check \\\\server\\share\\x.js",
            "node --check D:/x.js",
        ):
            with self.subTest(command=command):
                self.assertNotTheCheckRow(command)

    def test_a_file_anywhere_under_projects_is_allowed_since_oc_267(self):
        """Everything under C:\\projects is in the tree for every chair, so another tree's file is the allow too."""
        work = REPO + r"\_scratch\wt\cc6_nodecheck"
        self.assertAllowed("node --check web/app.js", cwd=work, workspace=work)
        self.assertAllowed("node --check C:/projects/sample/tsar/web/app.js", cwd=work, workspace=work)
        self.assertAllowed("node --check C:/projects/sample/tsar/_scratch/wt/other/web/app.js", cwd=work, workspace=work)

    def test_a_cwd_outside_projects_still_asks_val(self):
        self.assertStillAsksVal("node --check web/app.js", cwd=r"C:\Windows\Temp", workspace=REPO)

    def test_a_junction_that_points_out_of_the_tree_still_asks(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = pathlib.Path(os.path.realpath(raw))
            ws, outside = tmp / "ws", tmp / "outside"
            (ws / "real").mkdir(parents=True)
            outside.mkdir()
            for f in (ws / "real" / "x.js", outside / "x.js"):
                f.write_text("1\n", encoding="utf-8")
            if os.name == "nt":
                made = subprocess.run(["cmd", "/c", "mklink", "/J", str(ws / "link"), str(outside)], capture_output=True)
                self.assertEqual(made.returncode, 0, made.stderr)
            else:
                os.symlink(outside, ws / "link", target_is_directory=True)      # a junction has no POSIX form
            self.assertAllowed("node --check real/x.js", cwd=str(ws), workspace=str(ws))      # the positive control
            self.assertStillAsksVal("node --check link/x.js", cwd=str(ws), workspace=str(ws))
