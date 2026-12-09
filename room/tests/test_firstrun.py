"""room.firstrun: the five steps a machine with no installer needs, each idempotent and each refusing rather than guessing.

    python -m unittest room.tests.test_firstrun

No switchboard starts and no vendor config is touched: the starter, the canon prover and vendor_mcp.run are injected. The
app root and the flags file live in a temp dir, so the real %LOCALAPPDATA% is never written.
"""
import pathlib
import tempfile
import unittest

from room import firstrun


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.app = self.root / "app"
        self.flags = self.root / "switchboard_secret" / "flags.json"
        self.calls = []

    def run_it(self, **kw):
        kw.setdefault("vendor_run", lambda vendors, python, forwarder, flag: {n: "unchanged" for n in vendors})
        kw.setdefault("starter", lambda app_root, repo, dry_run=False: "already up")
        kw.setdefault("prover", lambda: "tsar")
        return firstrun.run(self.root / "repo", self.app, self.flags, **kw)


class TheForwarder(Base):
    def test_it_names_the_clone_and_runs_its_canon_stdio(self):
        text = firstrun.forwarder_text(pathlib.Path("/tmp/a clone"))
        compile(text, "canon_stdio.py", "exec")            # a published file that cannot parse would fail every chair launch
        self.assertIn("/tmp/a clone", text)
        self.assertIn("from room.canon_stdio import main", text)

    def test_a_different_forwarder_is_not_replaced_unless_asked(self):
        self.app.mkdir(parents=True)
        (self.app / "canon_stdio.py").write_text("# an install's launcher\n")
        with self.assertRaisesRegex(firstrun.FirstRunError, "already holds a different forwarder"):
            self.run_it()
        report = self.run_it(replace_forwarder=True)
        self.assertEqual(report["forwarder"], "written")
        self.assertIn("room.canon_stdio", (self.app / "canon_stdio.py").read_text())


class ThePythonFile(Base):
    def test_a_foreign_interpreter_is_refused_not_replaced(self):
        self.app.mkdir(parents=True)
        (self.app / "python.txt").write_text("/some/other/python\n")
        with self.assertRaisesRegex(firstrun.FirstRunError, "already names another interpreter"):
            self.run_it()
        report = self.run_it(replace_python=True)
        self.assertEqual(report["python"], "written")


class TheCanonFlag(Base):
    def test_it_merges_and_keeps_every_other_flag(self):
        self.flags.parent.mkdir(parents=True)
        self.flags.write_text('{"letters": true, "canon": false}')
        self.assertEqual(firstrun.enable_canon(self.flags), "written")
        self.assertEqual(firstrun.enable_canon(self.flags), "unchanged")
        import json
        self.assertEqual(json.loads(self.flags.read_text()), {"letters": True, "canon": True})

    def test_a_file_it_cannot_trust_refuses_by_name(self):
        self.flags.parent.mkdir(parents=True)
        self.flags.write_text("{not json")
        with self.assertRaisesRegex(firstrun.FirstRunError, "cannot be read as flags"):
            firstrun.enable_canon(self.flags)
        self.flags.write_text('{"canon": "yes"}')
        with self.assertRaisesRegex(firstrun.FirstRunError, "not true or false"):
            firstrun.enable_canon(self.flags)
        self.flags.write_text('{"canon": true, "invented": true}')
        with self.assertRaisesRegex(firstrun.FirstRunError, "does not know"):
            firstrun.enable_canon(self.flags)


class TheOrder(Base):
    def test_canon_is_proved_before_any_vendor_entry_is_written(self):
        seen = []

        def prover():
            seen.append("prove")
            return "tsar"

        def writer(vendors, python, forwarder, flag):
            seen.append(("write", sorted(vendors), python, forwarder, flag))
            return {n: "written" for n in vendors}

        self.run_it(prover=prover, vendor_run=writer, vendors=("claude",))
        self.assertEqual(seen[0], "prove")
        self.assertEqual(seen[1][0], "write")
        self.assertEqual(seen[1][1], ["claude"])
        self.assertEqual(seen[1][4], True)

    def test_a_canon_route_that_does_not_answer_writes_no_entry(self):
        def writer(*a, **k):
            raise AssertionError("no vendor entry may be written when canon is not proved")

        def prover():
            raise firstrun.FirstRunError("the switchboard's canon route did not answer")

        with self.assertRaisesRegex(firstrun.FirstRunError, "did not answer"):
            self.run_it(prover=prover, vendor_run=writer)

    def test_a_dry_run_writes_nothing_and_asks_no_one(self):
        def boom(*a, **k):
            raise AssertionError("a dry run must not start anything")

        report = self.run_it(dry_run=True, starter=boom, prover=boom, vendor_run=boom)
        self.assertTrue(report["dry_run"])
        self.assertFalse(self.app.exists())
        self.assertFalse(self.flags.exists())
        self.assertEqual(report["vendors"], {"claude": "not written (dry run)", "codex": "not written (dry run)"})


class TheSwitchboard(Base):
    def test_a_listening_port_is_left_alone(self):
        self.assertEqual(firstrun.listening(port=1), False)     # nothing binds 1 as an unprivileged process


class TheProductDirs(unittest.TestCase):
    def test_posix_uses_the_platform_data_dir_not_the_windows_home_shape(self):
        """First run measured this: switchboard_secret under ~/AppData/Local while install used ~/Library/Application Support."""
        import os
        import sys
        from room import resolve, userdirs
        if sys.platform == "win32":
            self.skipTest("LOCALAPPDATA is the platform spelling there")
        want = os.path.realpath(os.path.join(userdirs.local_appdata(), "TSaR", "switchboard_secret"))
        self.assertEqual(str(resolve.switchboard_secret_dir()), want)
        self.assertNotIn(os.path.join("AppData", "Local"), str(resolve.switchboard_secret_dir()))
