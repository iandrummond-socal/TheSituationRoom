"""room.firstrun: the six steps a machine with no installer needs, each idempotent and each refusing rather than guessing.

    python -m unittest room.tests.test_firstrun

No switchboard starts, no vendor config is touched and no real profile is read: LOCALAPPDATA points into a temp dir, and
the starter, the canon prover, room.init and vendor_mcp.run are injected. The machine's own files are never written.
"""
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import firstrun


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.app = self.root / "app"
        self.flags = self.root / "switchboard_secret" / "flags.json"
        self.calls = []
        # A bare machine: machine_config.path() and registry.machine_path() both point inside the temp dir.
        self._env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "data")})
        self._env.start()
        self.addCleanup(self._env.stop)
        os.environ.pop("ROOM_MACHINE_CONFIG", None)

    def seed(self, *a, **k):
        self.calls.append(("profile", a))
        return {"action": "seeded", "steps": []}

    def machine(self):
        from room import registry
        return registry.machine_path()

    def run_it(self, **kw):
        kw.setdefault("universal", str(self.root / "universal"))
        kw.setdefault("docs", ["RULES.md"])
        kw.setdefault("profile_run", self.seed)
        kw.setdefault("vendor_run", lambda vendors, python, forwarder, flag: {n: "unchanged" for n in vendors})
        kw.setdefault("starter", lambda app_root, repo, dry_run=False: "already up")
        kw.setdefault("prover", lambda: "tsar")
        return firstrun.run(self.root / "repo", self.app, self.flags, **kw)


class TheProfile(Base):
    def test_a_machine_with_no_profile_is_seeded_before_anything_else(self):
        report = self.run_it()
        self.assertEqual(report["profile"], "seeded")
        self.assertEqual(self.calls[0][0], "profile")
        self.assertEqual(self.calls[0][1][0], str(self.root / "universal"))
        self.assertEqual(self.calls[0][1][1], str(self.root / "repo"))
        self.assertEqual(self.calls[0][1][2], ["RULES.md"])

    def test_a_bare_machine_with_no_docs_refuses_and_names_room_init(self):
        with self.assertRaisesRegex(firstrun.FirstRunError, "room.init"):
            self.run_it(universal=None, docs=None)
        self.assertEqual(self.calls, [])                      # nothing else ran
        self.assertFalse(self.flags.exists())

    def test_a_machine_already_seeded_is_left_alone(self):
        path = self.machine()
        path.parent.mkdir(parents=True)
        path.write_text('{"version": 1, "rooms": {}}')
        (path.parent / "config.json").write_text("{}")
        report = self.run_it()
        self.assertEqual(report["profile"], "already seeded")
        self.assertEqual(self.calls, [])                      # room.init was never called

    def test_a_half_seeded_machine_refuses_by_name(self):
        from room import init
        path = self.machine()
        path.parent.mkdir(parents=True)
        path.write_text('{"version": 1, "rooms": {}}')
        (path.parent / "flags.json").write_text("{}")

        def refuses(*a, **k):
            raise init.InitError("check", "flags.json already exists; init seeds a fresh machine only")

        with self.assertRaisesRegex(firstrun.FirstRunError, "never repaired in place"):
            self.run_it(profile_run=refuses)

    def test_the_secret_flags_path_is_the_one_resolve_names(self):
        from room import resolve
        self.assertEqual(firstrun.secret_flags_path(), resolve.switchboard_secret_dir() / "flags.json")

    def test_the_bundled_room_trigger_can_be_armed_with_the_profile(self):
        seen = {}

        def fake(universal, product, docs, bundled=False):
            seen.update(universal=universal, product=product, docs=docs, bundled=bundled)

        report = self.run_it(bundled=True, profile_run=fake)
        self.assertEqual(report["profile"], "seeded")
        self.assertTrue(seen["bundled"], "room.init's eighth file is what gives a fresh machine a room to register")
        self.assertEqual(seen["product"], str(self.root / "repo"))


class TheCodexPin(Base):
    PIN = {"exe": "/bin/codex", "exe_sha256": "A" * 64, "schema_sha256": "B" * 64}

    def test_a_machine_with_no_codex_says_so_and_writes_nothing(self):
        self.assertEqual(firstrun.pin_codex_build(found=""), "no codex on PATH")

    def test_an_existing_pin_is_left_alone(self):
        from room import machine_config
        path = machine_config.path()
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"codex_pin": self.PIN, "universal_root": "/u", "product_root": "/p",
                                    "universal_docs": ["RULES.md"]}))
        self.assertEqual(firstrun.pin_codex_build(found="/bin/codex"), "already pinned")

    def test_an_unpinned_machine_pins_the_build(self):
        from room import machine_config
        path = machine_config.path()
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"universal_root": "/u", "product_root": "/p", "universal_docs": ["RULES.md"]}))
        seen = []

        def pin(**k):
            seen.append(k)
            return {"action": "set", "version": "9.9.9"}

        self.assertEqual(firstrun.pin_codex_build(found="/bin/codex", pin_run=pin), "pinned 9.9.9")
        self.assertEqual(seen, [{}])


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


class TheBareMachine(unittest.TestCase):
    def test_the_module_imports_with_no_profile_at_all(self):
        """The bug this pins: firstrun imported resolve/spawn, which import room.config, which needs the registry it creates."""
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run([sys.executable, "-c", "import room.firstrun"],
                                  env={**os.environ, "LOCALAPPDATA": tmp}, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-800:])


class TheProductDirs(unittest.TestCase):
    def test_posix_uses_the_platform_data_dir_not_the_windows_home_shape(self):
        """First run measured this: switchboard_secret under ~/AppData/Local while install used ~/Library/Application Support."""
        import sys
        from room import resolve, userdirs
        if sys.platform == "win32":
            self.skipTest("LOCALAPPDATA is the platform spelling there")
        want = os.path.realpath(os.path.join(userdirs.local_appdata(), "TSaR", "switchboard_secret"))
        self.assertEqual(str(resolve.switchboard_secret_dir()), want)
        self.assertNotIn(os.path.join("AppData", "Local"), str(resolve.switchboard_secret_dir()))


class ThePrompt(unittest.TestCase):
    def test_it_asks_for_a_folder_and_the_doc_names(self):
        import io
        out = io.StringIO()
        folder, names = firstrun.prompt_for_docs(io.StringIO("/tmp/rules\nRULES.md NOTES.md\n"), out)
        self.assertEqual(folder, "/tmp/rules")
        self.assertEqual(names, ["RULES.md", "NOTES.md"])
        self.assertIn("universal docs", out.getvalue())

    def test_an_empty_answer_refuses_by_name(self):
        import io
        with self.assertRaisesRegex(firstrun.FirstRunError, "--universal"):
            firstrun.prompt_for_docs(io.StringIO("\n"), io.StringIO())
        with self.assertRaisesRegex(firstrun.FirstRunError, "--universal"):
            firstrun.prompt_for_docs(io.StringIO("/tmp/rules\n\n"), io.StringIO())


class AnOpenCodeOnlyMachine(Base):
    def test_no_claude_or_codex_entry_is_attempted(self):
        def writer(*a, **k):
            raise AssertionError("OpenCode needs no vendor config entry")

        report = self.run_it(vendors=("opencode",), vendor_run=writer, starter=lambda *a, **k: "already up")
        self.assertEqual(report["vendors"], {"opencode": "not needed: the seat supplies its own MCP servers"})
        self.assertEqual(report["codex_pin"], "not selected")

    def test_a_mixed_selection_still_writes_the_mcp_vendors(self):
        def writer(vendors, python, forwarder, flag):
            self.assertEqual(sorted(vendors), ["claude"])
            return {"claude": "written"}

        report = self.run_it(vendors=("claude", "opencode"), vendor_run=writer,
                             starter=lambda *a, **k: "already up")
        self.assertEqual(report["vendors"]["claude"], "written")
        self.assertIn("not needed", report["vendors"]["opencode"])


class AStarterDoc(Base):
    def test_it_writes_a_starter_and_never_overwrites_one(self):
        folder = self.root / "universal"
        written, docs = firstrun.starter_docs(folder)
        self.assertEqual((pathlib.Path(written), docs), (folder, ["RULES.md"]))
        text = (folder / "RULES.md").read_text()
        self.assertIn("starter, not", text)
        (folder / "RULES.md").write_text("# Mine\n")
        firstrun.starter_docs(folder)
        self.assertEqual((folder / "RULES.md").read_text(), "# Mine\n")      # the person's edit wins

    def test_enter_at_the_prompt_offers_the_starter(self):
        import io
        out = io.StringIO()
        folder, docs = firstrun.prompt_for_docs(io.StringIO("\n\n"), out, starter_folder=self.root / "u")
        self.assertEqual((pathlib.Path(folder), docs), (self.root / "u", ["RULES.md"]))
        self.assertTrue((self.root / "u" / "RULES.md").is_file())
        self.assertIn("starter", out.getvalue())

    def test_a_named_folder_with_no_names_still_refuses(self):
        import io
        with self.assertRaisesRegex(firstrun.FirstRunError, "--universal"):
            firstrun.prompt_for_docs(io.StringIO("/tmp/rules\n\n"), io.StringIO())


class TheDryRunStarter(Base):
    def test_a_dry_run_plans_the_starter_without_writing_one(self):
        """--starter-docs --dry-run used to refuse for missing docs: the flag was read inside the not-dry branch."""
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = firstrun.main(["--dry-run", "--starter-docs"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn('"profile": "seeded"', out.getvalue())
        self.assertFalse((self.root / "data" / "TSaR" / "universal").exists(), "a dry run writes nothing")
