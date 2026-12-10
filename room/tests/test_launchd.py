"""room.launchd: the switchboard as a login agent, with launchctl and the filesystem injected.

    python -m unittest room.tests.test_launchd

No launchctl runs and no real LaunchAgents folder is touched: `run` is a fake and every path is passed in.
"""
import os
import pathlib
import plistlib
import tempfile
import unittest
from unittest import mock

from room import launchd


class Done:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.path = self.root / "LaunchAgents" / f"{launchd.LABEL}.plist"
        self._env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "data"), "PATH": "/usr/bin:/bin"})
        self._env.start()
        self.addCleanup(self._env.stop)

    def writes(self, path):
        return launchd.install("/py/python3", pathlib.Path("/repo"), path=path,
                               run=lambda *a, **k: Done(0))


class TheDocument(Base):
    def test_it_runs_the_switchboard_at_login_with_the_room_environment(self):
        data = launchd.document("/py/python3", "/repo", {"ROOM_HOME": "/rooms/tsar"})
        self.assertEqual(data["Label"], launchd.LABEL)
        self.assertEqual(data["ProgramArguments"], ["/py/python3", "-m", "room.switchboard"])
        self.assertEqual(data["WorkingDirectory"], "/repo")
        self.assertTrue(data["RunAtLoad"])
        self.assertTrue(data["KeepAlive"])
        self.assertEqual(data["EnvironmentVariables"]["PYTHONPATH"], "/repo")
        self.assertEqual(data["EnvironmentVariables"]["ROOM_HOME"], "/rooms/tsar")     # the profile first run was given
        self.assertEqual(data["EnvironmentVariables"]["PATH"], "/usr/bin:/bin")        # so git and the vendor CLIs resolve
        self.assertIn(launchd.MARKER, data["Comment"])
        self.assertTrue(data["StandardErrorPath"].endswith("switchboard.log"))


class Install(Base):
    def test_it_writes_the_plist_and_loads_it(self):
        loaded = {"v": False}

        def run(argv, **k):
            if argv[:2] == ["launchctl", "print"]:
                return Done(0 if loaded["v"] else 113, stderr="could not find service")
            if argv[1] == "bootstrap":
                loaded["v"] = True
            return Done(0)

        out = launchd.install("/py/python3", pathlib.Path("/repo"), path=self.path, run=run)
        self.assertTrue(out["wrote"])
        self.assertEqual(out["loaded"], "loaded")
        data = plistlib.loads(self.path.read_bytes())
        self.assertEqual(data["Label"], launchd.LABEL)

    def test_a_plist_that_is_not_ours_is_never_overwritten(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(plistlib.dumps({"Label": "com.example.other", "Comment": "someone else's"}))
        with self.assertRaisesRegex(launchd.LaunchdError, "was not written by this module"):
            self.writes(self.path)
        self.assertEqual(plistlib.loads(self.path.read_bytes())["Label"], "com.example.other")

    def test_an_agent_already_loaded_is_left_alone(self):
        calls = []

        def run(argv, **k):
            calls.append(argv)
            return Done(0 if argv[:2] == ["launchctl", "print"] else 81, stderr="already bootstrapped")

        out = launchd.install("/py/python3", pathlib.Path("/repo"), path=self.path, run=run)
        self.assertEqual(out["loaded"], "already loaded")
        self.assertNotIn("bootstrap", " ".join(sum(calls, [])))

    def test_a_dry_run_writes_nothing(self):
        out = launchd.install("/py/python3", pathlib.Path("/repo"), dry_run=True, path=self.path)
        self.assertFalse(out["wrote"])
        self.assertFalse(self.path.exists())


class Status(Base):
    def test_it_reads_launchctl_and_reports_a_pid(self):
        self.writes(self.path)
        out = launchd.status(run=lambda *a, **k: Done(0, stdout="\tstate = running\n\tpid = 4242\n"), path=self.path)
        self.assertTrue(out["installed"])
        self.assertTrue(out["loaded"])
        self.assertEqual(out["detail"], "pid = 4242")

    def test_not_loaded_when_launchctl_does_not_know_the_label(self):
        self.writes(self.path)
        out = launchd.status(run=lambda *a, **k: Done(113, stderr="could not find service"), path=self.path)
        self.assertTrue(out["installed"])
        self.assertFalse(out["loaded"])


class Home(unittest.TestCase):
    """home() must not depend on a Windows-only variable: macOS has no LOCALAPPDATA unless room.userdirs set it."""

    def without_localappdata(self):
        environment = mock.patch.dict(os.environ, {}, clear=False)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("LOCALAPPDATA", None)

    def test_macos_falls_back_to_application_support(self):
        self.without_localappdata()
        with mock.patch.object(launchd.sys, "platform", "darwin"):
            self.assertEqual(launchd.home(), pathlib.Path.home() / "Library" / "Application Support" / "TSaR")

    def test_a_platform_with_no_data_directory_and_no_localappdata_refuses(self):
        self.without_localappdata()
        with mock.patch.object(launchd.sys, "platform", "linux"):
            with self.assertRaisesRegex(launchd.LaunchdError, "LOCALAPPDATA is not set"):
                launchd.home()


class PushAgents(Base):
    """The push broker and client are two more login agents of this same helper."""

    def test_both_agents_are_separate_jobs_with_their_own_logs(self):
        broker = launchd.document("/py/python3", "/repo", agent=launchd.PUSH_BROKER)
        client = launchd.document("/py/python3", "/repo", agent=launchd.PUSH_CLIENT)
        self.assertEqual(broker["Label"], "com.tsar.push-broker")
        self.assertEqual(client["Label"], "com.tsar.push-client")
        self.assertEqual(broker["ProgramArguments"], ["/py/python3", "-m", "pushbroker.service", "run", "broker"])
        self.assertEqual(client["ProgramArguments"], ["/py/python3", "-m", "pushbroker.service", "run", "client"])
        self.assertTrue(broker["StandardOutPath"].endswith("push-broker.log"))
        self.assertTrue(client["StandardOutPath"].endswith("push-client.log"))
        self.assertIn(launchd.MARKER, broker["Comment"])

    def test_paths_and_control_use_the_agents_own_label(self):
        self.assertTrue(str(launchd.plist_path(launchd.PUSH_CLIENT)).endswith("com.tsar.push-client.plist"))
        calls = []

        def run(argv, **k):
            calls.append(argv)
            return Done(0)

        self.assertEqual(launchd.start(launchd.PUSH_BROKER, run=run, path=self.path), "started")
        self.assertEqual(calls[-1], ["launchctl", "kickstart", "-k", f"{launchd.domain()}/com.tsar.push-broker"])
        self.assertEqual(launchd.stop(launchd.PUSH_BROKER, run=run), "stopped")
        self.assertEqual(calls[-1], ["launchctl", "bootout", f"{launchd.domain()}/com.tsar.push-broker"])

    def test_stopping_an_agent_that_is_not_loaded_is_not_an_error(self):
        out = launchd.stop(launchd.PUSH_CLIENT, run=lambda *a, **k: Done(113, stderr="No such process"))
        self.assertEqual(out, "not loaded")


class Uninstall(Base):
    def test_it_bootouts_and_removes_ours(self):
        self.writes(self.path)
        calls = []

        def run(argv, **k):
            calls.append(argv)
            return Done(0 if argv[1] != "print" or True else 1)

        out = launchd.uninstall(self.path, run=run)
        self.assertTrue(out["removed"])
        self.assertFalse(self.path.exists())

    def test_a_file_that_is_not_ours_is_left(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(plistlib.dumps({"Label": "com.example.other"}))
        out = launchd.uninstall(self.path, run=lambda *a, **k: Done(113, stderr="no service"))
        self.assertFalse(out["removed"])
        self.assertTrue(self.path.exists())
