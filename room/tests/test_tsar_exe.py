"""launcher/TSaR.cs, the app launcher (P49 preview Setup): the repo layout is unchanged, and a Setup install (packaged.txt beside the exe) starts
the frame from its product folder with the private tool folders in front of the child's PATH. Each test builds the real exe with the in-box
csc, plus a stand-in pythonw.exe that records how it was started, and runs both from a temp folder whose path has a space, with a fake
LOCALAPPDATA. Windows only. A refused install shows the exe's own message box, so a refusal test checks that the stand-in never ran, that the
exe is still waiting on its dialog, and then ends it."""
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

from room import install

SOURCE = pathlib.Path(install.__file__).resolve().parents[1] / "launcher" / "TSaR.cs"
STAND_IN = (
    "using System;\nusing System.IO;\n"
    "static class P { static void Main(string[] a) {\n"
    "  string here = AppDomain.CurrentDomain.BaseDirectory;\n"
    "  File.WriteAllText(Path.Combine(here, \"seen.txt\"), string.Join(\"|\", a) + \"\\n\" + Directory.GetCurrentDirectory() + \"\\n\" +\n"
    "    Environment.GetEnvironmentVariable(\"PATH\"));\n"
    "} }\n")


def csc(out, *sources, target="exe", references=()):
    argv = [str(install._csc()), "/nologo", f"/target:{target}", f"/out:{out}"]
    argv += [f"/reference:{name}" for name in references] + [str(source) for source in sources]
    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(done.stdout + done.stderr)


@unittest.skipUnless(os.name == "nt", "the launcher is a Windows exe, built with the in-box C# compiler")
class AppLauncher(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.built = tempfile.TemporaryDirectory()
        built = pathlib.Path(cls.built.name)
        cls.exe, cls.pythonw = built / "TSaR.exe", built / "pythonw.exe"
        csc(cls.exe, SOURCE, target="winexe", references=("System.Web.Extensions.dll", "System.Windows.Forms.dll"))
        stand_in = built / "stand_in.cs"
        stand_in.write_text(STAND_IN)
        csc(cls.pythonw, stand_in)

    @classmethod
    def tearDownClass(cls):
        cls.built.cleanup()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Test User ")                  # a space in the profile path, the case the preview must support
        self.addCleanup(tmp.cleanup)
        self.top = pathlib.Path(tmp.name)
        self.local = self.top / "AppData" / "Local"
        self.app = self.local / "TSaR" / "app"
        self.app.mkdir(parents=True)
        self.git, self.python = self.top / "Programs" / "TSaR" / "git" / "cmd", self.top / "Programs" / "TSaR" / "python"
        self.git.mkdir(parents=True)
        self.python.mkdir(parents=True)
        self.product = self.local / "TSaR" / "product"
        self.scripts = self.product / "frame" / ".venv" / "Scripts"
        self.scripts.mkdir(parents=True)
        (self.scripts / "pythonw.exe").write_bytes(self.pythonw.read_bytes())
        self.bin = self.top / "Programs" / "TSaR" / "bin"
        self.bin.mkdir(parents=True)
        (self.bin / "TSaR.exe").write_bytes(self.exe.read_bytes())
        (self.bin / "packaged.txt").write_text(f"{self.product}\r\n")
        (self.app / "path.txt").write_text(f"{self.git};{self.python}\r\n")

    def start(self, exe, *args):
        env = dict(os.environ, LOCALAPPDATA=str(self.local))
        return subprocess.Popen([str(exe), *args], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def seen(self, folder, wait=15):
        path = folder / "seen.txt"
        deadline = time.monotonic() + wait
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        return path.read_text().splitlines() if path.exists() else None

    def refused(self, why):
        process = self.start(self.bin / "TSaR.exe")
        self.addCleanup(self.end, process)
        time.sleep(2)
        self.assertIsNone(self.seen(self.scripts, wait=0), why)                 # the stand-in never ran
        self.assertIsNone(process.poll(), f"{why}: the exe should be waiting on its message box")
        self.end(process)                                                       # ending the process closes its message box

    @staticmethod
    def end(process):
        """Kill it and wait until it is gone: Windows will not delete a running exe, and its message box goes with it."""
        if process.poll() is None:
            process.kill()
        process.wait(timeout=30)

    def test_a_packaged_install_starts_the_frame_from_the_product_with_the_tool_folders_first(self):
        process = self.start(self.bin / "TSaR.exe")
        self.assertEqual(process.wait(timeout=30), 0)
        args, cwd, path = self.seen(self.scripts)
        self.assertEqual((args, cwd), ("-m|frame|--room|tsar", str(self.product)))
        self.assertTrue(path.startswith(f"{self.git};{self.python};"), path)

    def test_a_named_room_is_passed_through(self):
        self.assertEqual(self.start(self.bin / "TSaR.exe", "--room", "alpha").wait(timeout=30), 0)
        self.assertEqual(self.seen(self.scripts)[0], "-m|frame|--room|alpha")

    def test_the_repo_layout_is_unchanged_without_packaged_txt(self):
        repo = self.top / "repo"
        (repo / "launcher").mkdir(parents=True)
        (repo / "frame" / ".venv" / "Scripts").mkdir(parents=True)
        (repo / "launcher" / "TSaR.exe").write_bytes(self.exe.read_bytes())
        (repo / "frame" / ".venv" / "Scripts" / "pythonw.exe").write_bytes(self.pythonw.read_bytes())
        self.assertEqual(self.start(repo / "launcher" / "TSaR.exe").wait(timeout=30), 0)
        args, cwd, path = self.seen(repo / "frame" / ".venv" / "Scripts")
        self.assertEqual((args, cwd), ("-m|frame|--room|tsar", str(repo)))
        self.assertNotIn(str(self.git), path)                                    # no tool folders: the repo layout never reads path.txt

    def test_a_missing_or_invalid_install_is_refused_by_name_and_starts_nothing(self):
        cases = (
            ("no product folder", lambda: (self.bin / "packaged.txt").write_text(f"{self.top}\\nope\r\n")),
            ("relative product", lambda: (self.bin / "packaged.txt").write_text("product\r\n")),
            ("no frame venv", lambda: (self.scripts / "pythonw.exe").unlink()),
            ("no path.txt", lambda: (self.app / "path.txt").unlink()),
            ("folder not there", lambda: (self.app / "path.txt").write_text(f"{self.git};{self.top}\\nope\r\n")),
            ("placeholder", lambda: (self.app / "path.txt").write_text("C:\\%LOCALAPPDATA%\\git\r\n")),
        )
        for name, mutate in cases:
            with self.subTest(name):
                self.setUp()
                mutate()
                self.refused(name)


if __name__ == "__main__":
    unittest.main()
