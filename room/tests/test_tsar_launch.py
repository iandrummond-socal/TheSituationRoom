"""P49-24: room/launcher_src/TsarLaunch.cs, the one compiled launcher every installed task names. Each test builds the real exe with the
in-box csc and runs it against a FAKE install root in a temp folder (a stand-in `room` package that prints what it was started with),
never the machine's %LOCALAPPDATA%\\TSaR. Windows only, as the launcher is."""
import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from room import install

SOURCE = pathlib.Path(install.__file__).with_name("launcher_src") / "TsarLaunch.cs"
SHA = "a" * 40
STAMP = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d"

# What the stand-in package does: print what it was started with, then exit with the code in <root>\exit_code.txt (default 0).
STAND_IN = (
    "import os, sys, pathlib\n"
    "print('MARK', pathlib.Path(sys.argv[0]).name, sys.argv[1:], os.getcwd(), os.environ.get('PYTHONMALLOC'), flush=True)\n"
    "code = pathlib.Path(sys.argv[0]).resolve().parents[2] / 'exit_code.txt'\n"
    "sys.exit(int(code.read_text()) if code.exists() else 0)\n")
HOLD = (
    "import pathlib, sys, time\n"
    "root = pathlib.Path(sys.argv[0]).resolve().parents[2]\n"
    "(root / 'started').write_text('1')\n"
    "deadline = time.time() + 60\n"
    "while not (root / 'stop').exists() and time.time() < deadline:\n"
    "    time.sleep(0.1)\n")


def build(directory):
    exe = directory / "tsar_launch.exe"
    done = subprocess.run([str(install._csc()), "/nologo", "/target:winexe", "/optimize+", f"/out:{exe}", str(SOURCE)],
                          capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(done.stdout + done.stderr)
    return exe


@unittest.skipUnless(os.name == "nt", "the launcher is a Windows exe, built with the in-box C# compiler")
class Launcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.built = tempfile.TemporaryDirectory()
        cls.exe = build(pathlib.Path(cls.built.name))

    @classmethod
    def tearDownClass(cls):
        cls.built.cleanup()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.log = self.root / "out.log"
        shutil.copyfile(self.exe, self.root / "tsar_launch.exe")
        self.version = self.root / SHA
        (self.version / "room").mkdir(parents=True)
        (self.version / "INSTALLED_REF").write_text(SHA + "\n")
        (self.version / "room" / "__init__.py").write_text("")
        for module in ("__main__", "room_tasks", "switchboard", "switchboard_restart"):
            (self.version / "room" / f"{module}.py").write_text(STAND_IN)
        (self.root / "current.txt").write_text(SHA + "\n")
        (self.root / "python.txt").write_text(sys.executable + "\n")

    def run_exe(self, *args, timeout=60):
        env = {key: value for key, value in os.environ.items() if key != "PYTHONMALLOC"}     # the test run may carry one; only the exe may set it
        return subprocess.run([str(self.root / "tsar_launch.exe"), *args], capture_output=True, text=True, timeout=timeout, env=env)

    def lines(self):
        return self.log.read_text(encoding="ascii").splitlines() if self.log.exists() else []

    def test_run_room_starts_python_m_room_in_the_version_folder_and_logs_start_and_exit(self):
        done = self.run_exe("run-room", "alpha", str(self.log))
        self.assertEqual(done.returncode, 0)
        lines = self.lines()
        self.assertRegex(lines[0], rf"^run_room {STAMP} alpha START$")
        self.assertRegex(lines[-1], rf"^run_room {STAMP} alpha EXIT 0$")
        self.assertIn(f"MARK __main__.py ['--room', 'alpha'] {self.version} None", lines[1])  # -m room --room alpha, cwd = the version folder

    def test_only_tsar_gets_the_windows_heap(self):
        self.run_exe("run-room", "tsar", str(self.log))
        self.assertTrue(any(line.endswith("malloc") for line in self.lines()), self.lines())

    def test_the_childs_exit_code_is_the_exes_and_is_logged(self):
        (self.root / "exit_code.txt").write_text("7")
        self.assertEqual(self.run_exe("run-room", "alpha", str(self.log)).returncode, 7)
        self.assertRegex(self.lines()[-1], rf"^run_room {STAMP} alpha EXIT 7$")

    def test_a_refused_argument_is_exit_2_and_a_wrong_count_is_exit_2_unlogged(self):
        for args in (("run-room", "Bad", str(self.log)), ("run-room", "1x", str(self.log)), ("run-room", "a" * 65, str(self.log)),
                     ("run-room", "alpha", 'C:\\x"y.log'), ("run-switchboard", f'{self.log}"')):
            with self.subTest(args=args):
                self.assertEqual(self.run_exe(*args).returncode, 2)
        self.assertEqual([line.split()[-2:] for line in self.lines() if "START" not in line], [["EXIT", "2"]] * 3)    # the id refusals log
        before = self.lines()
        for args in ((), ("run-room",), ("run-room", "alpha"), ("run-room", "alpha", str(self.log), "extra"), ("run-switchboard",),
                     ("run-switchboard", "a", "b"), ("restart-room", "alpha", "x"), ("restart-switchboard", "x"), ("bogus", "x")):
            with self.subTest(args=args):
                self.assertEqual(self.run_exe(*args).returncode, 2)
        self.assertEqual(self.lines(), before)                                                # a wrong count has no log path: unlogged

    def test_a_missing_or_invalid_pointer_or_version_is_exit_3(self):
        for name, mutate in (("no pointer", lambda: (self.root / "current.txt").unlink()),
                             ("short sha", lambda: (self.root / "current.txt").write_text("abc\n")),
                             ("upper-case sha", lambda: (self.root / "current.txt").write_text("A" * 40 + "\n")),
                             ("no marker", lambda: (self.version / "INSTALLED_REF").unlink())):
            with self.subTest(name):
                mutate()
                self.assertEqual(self.run_exe("run-room", "alpha", str(self.log)).returncode, 3)
                self.assertRegex(self.lines()[-1], rf"^run_room {STAMP} alpha EXIT 3$")
                (self.root / "current.txt").write_text(SHA + "\n")
                (self.version / "INSTALLED_REF").write_text(SHA + "\n")

    def test_a_missing_or_invalid_interpreter_file_is_exit_4(self):
        for text in (None, "relative\\python.exe\n", f"{self.root}\\nope.exe\n", '"C:\\x\\python.exe"\n', "\n"):
            with self.subTest(text=text):
                if text is None:
                    (self.root / "python.txt").unlink()
                else:
                    (self.root / "python.txt").write_text(text)
                self.assertEqual(self.run_exe("run-room", "alpha", str(self.log)).returncode, 4)

    def test_the_steward_runs_host_when_the_version_has_it_and_the_bare_switchboard_otherwise(self):
        (self.version / "room" / "host.py").write_text(STAND_IN)
        self.run_exe("run-switchboard", str(self.log))
        self.assertRegex(self.lines()[0], rf"^run_switchboard {STAMP} START$")                  # no room id in the line
        self.assertTrue(self.lines()[1].startswith("MARK host.py []"), self.lines())              # python -u -m room.host
        (self.version / "room" / "host.py").unlink()
        self.log.unlink()
        self.assertEqual(self.run_exe("run-switchboard", str(self.log)).returncode, 0)
        self.assertTrue(self.lines()[1].startswith("MARK switchboard.py []"), self.lines())      # a version that predates room\host.py
        self.assertRegex(self.lines()[-1], rf"^run_switchboard {STAMP} EXIT 0$")

    def test_the_restart_verbs_pass_their_arguments_and_log_under_their_own_names(self):
        self.run_exe("restart-room", "alpha", str(self.root / "restart.json"), str(self.log))
        self.assertRegex(self.lines()[0], rf"^restart_room {STAMP} alpha START$")
        self.assertIn("MARK room_tasks.py " + repr(["restart", "alpha", "--status-file", str(self.root / "restart.json")]), self.lines()[1])
        self.log.unlink()
        self.run_exe("restart-switchboard", str(self.root / "receipt.json"), str(self.log))
        self.assertRegex(self.lines()[0], rf"^restart_switchboard {STAMP} START$")
        self.assertIn("MARK switchboard_restart.py " + repr(["run", "--receipt-file", str(self.root / "receipt.json")]), self.lines()[1])

    def test_it_waits_for_the_child(self):
        (self.version / "room" / "__main__.py").write_text(
            "import time, pathlib\ntime.sleep(2)\npathlib.Path(__file__).with_name('done').write_text('1')\n")
        env = {key: value for key, value in os.environ.items() if key != "PYTHONMALLOC"}
        start = time.monotonic()
        # DEVNULL, not pipes: a child that inherits the test's pipes keeps them open until it exits, so subprocess.run would wait for the
        # child itself and the test could not tell an exe that waits from one that does not (red control C2, run 5a3f7c20)
        done = subprocess.run([str(self.root / "tsar_launch.exe"), "run-room", "alpha", str(self.log)], timeout=60, env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(done.returncode, 0)
        self.assertGreaterEqual(time.monotonic() - start, 2)
        self.assertTrue((self.version / "room" / "done").exists())                               # the child finished before the exe returned

    def test_an_unopenable_log_is_skipped_and_never_the_reason_the_launch_fails(self):
        done = self.run_exe("run-room", "alpha", str(self.root / "no_such_folder" / "x.log"))
        self.assertNotIn(done.returncode, (2, 3, 4, 5))                                          # the launcher's own log was skipped; cmd's redirect failed
        self.assertFalse((self.root / "no_such_folder").exists())

    def seen_path(self):
        """Replace the stand-in with one that records the PATH it was started with; -> that PATH, or None when it never ran."""
        (self.version / "room" / "__main__.py").write_text(
            "import os, pathlib, sys\n"
            "(pathlib.Path(sys.argv[0]).resolve().parents[2] / 'path_seen.txt').write_text(os.environ['PATH'])\n")
        done = self.run_exe("run-room", "alpha", str(self.log))
        seen = self.root / "path_seen.txt"
        return done, (seen.read_text() if seen.exists() else None)

    def test_without_a_path_file_the_childs_path_is_the_callers(self):
        done, seen = self.seen_path()
        self.assertEqual((done.returncode, seen), (0, os.environ["PATH"]))

    def test_a_path_file_puts_its_folders_in_front_of_the_childs_path(self):
        git, tools = self.root / "git dir" / "cmd", self.root / "tools"
        git.mkdir(parents=True)
        tools.mkdir()
        (self.root / "path.txt").write_text(f"{git};{tools}\r\n")
        done, seen = self.seen_path()
        self.assertEqual((done.returncode, seen), (0, f"{git};{tools};{os.environ['PATH']}"))

    def test_an_invalid_path_file_is_exit_6_logged_and_starts_nothing(self):
        good = self.root / "good"
        good.mkdir()
        for name, text in (("empty", "\n"), ("relative", "good\n"), ("missing folder", f"{self.root}\\nope\n"), ("a quote", f'"{good}"\n'),
                           ("one bad of two", f"{good};{self.root}\\nope\n"), ("two lines", f"{good}\n{good}\n"),
                           ("placeholder", "C:\\%LOCALAPPDATA%\\git\n"), ("too long", ("C:\\" + "a" * 60 + ";") * 40 + "\n")):
            with self.subTest(name):
                (self.root / "path.txt").write_text(text)
                done, seen = self.seen_path()
                self.assertEqual((done.returncode, seen), (6, None))
                self.assertRegex(self.lines()[-1], rf"^run_room {STAMP} alpha EXIT 6$")

    def test_the_selftest_prints_its_own_sha256_and_launches_nothing(self):
        done = self.run_exe("--selftest")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, hashlib.sha256((self.root / "tsar_launch.exe").read_bytes()).hexdigest()))
        self.assertEqual(self.lines(), [])


@unittest.skipUnless(os.name == "nt", "the launcher is a Windows exe, built with the in-box C# compiler")
class RunningExeSwap(unittest.TestCase):
    """The reason publish renames aside: every live task holds a running tsar_launch.exe, which Windows lets you rename but not overwrite."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.addCleanup(self.release)
        build(self.root)
        self.version = self.root / SHA
        (self.version / "room").mkdir(parents=True)
        (self.version / "INSTALLED_REF").write_text(SHA + "\n")
        (self.version / "room" / "__init__.py").write_text("")
        (self.version / "room" / "switchboard.py").write_text(HOLD)
        (self.root / "current.txt").write_text(SHA + "\n")
        (self.root / "python.txt").write_text(sys.executable + "\n")
        self.new = self.root / ".new.exe"
        self.new.write_bytes((self.root / "tsar_launch.exe").read_bytes() + b"\0")             # a different, still-valid PE
        self.running = subprocess.Popen([str(self.root / "tsar_launch.exe"), "run-switchboard", str(self.root / "sb.log")])
        deadline = time.monotonic() + 30
        while not (self.root / "started").exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue((self.root / "started").exists(), "the held launch never started its child")

    def release(self):
        (self.root / "stop").write_text("1")
        self.running.wait(timeout=60)

    def test_a_running_exe_cannot_be_overwritten_but_publish_swaps_it_and_clears_the_aside_once_nothing_runs_it(self):
        with self.assertRaises(PermissionError):                                                 # positive control: the problem is real
            os.replace(self.new, self.root / "tsar_launch.exe")
        left = install._publish_exe(self.new, self.root)
        self.assertEqual(len(left), 1)                                                           # the running one, renamed aside
        self.assertRegex(left[0], r"^\.tsar_launch\.exe\.old\.\d+$")
        self.assertTrue((self.root / "tsar_launch.exe").read_bytes().endswith(b"\0"))             # the new bytes are live
        self.release()
        self.new.write_bytes((self.root / "tsar_launch.exe").read_bytes() + b"\0")
        self.assertEqual(install._publish_exe(self.new, self.root), [])                          # nothing runs the aside now: cleared
        self.assertEqual([p.name for p in self.root.glob(".tsar_launch.exe.old.*")], [])

    def test_a_failed_second_replace_restores_the_previous_exe_and_says_so(self):
        before = (self.root / "tsar_launch.exe").read_bytes()
        real, calls = os.replace, []

        def flaky(source, target):
            calls.append((pathlib.Path(source).name, pathlib.Path(target).name))
            if len(calls) == 2:
                raise PermissionError("forced")
            return real(source, target)

        with mock.patch.object(install.os, "replace", flaky), self.assertRaisesRegex(
                install.InstallError, r"publishing tsar_launch\.exe failed \(PermissionError\); the previous exe is restored"):
            install._publish_exe(self.new, self.root)
        self.assertEqual((self.root / "tsar_launch.exe").read_bytes(), before)                   # the stable path is never absent
        self.assertEqual(len(calls), 3)

    def test_a_failed_restore_is_reported_with_where_the_previous_exe_is(self):
        real, calls = os.replace, []

        def broken(source, target):
            calls.append(1)
            if len(calls) >= 2:
                raise PermissionError("forced")
            return real(source, target)

        with mock.patch.object(install.os, "replace", broken), self.assertRaisesRegex(
                install.InstallError, r"RESTORING THE PREVIOUS EXE FAILED \(PermissionError\); it is at .*\.tsar_launch\.exe\.old\.\d+"):
            install._publish_exe(self.new, self.root)


if __name__ == "__main__":
    unittest.main()
