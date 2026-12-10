"""P23-206 stage 2, lane T, S2.2a: the Codex pane spawn (room/codex_spawn.py) and the two seams it needs in room/spawn.py. Synthetic: temp
directories, a stub launch that plays the shim's report, a synthetic token; no Codex process, no shim, no real ~/.codex, no live chairs root.

    python -m unittest room.tests.test_codex_spawn
"""
import json
import os
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from room import codex, codex_pane, codex_spawn, spawn
from room.spawn import SpawnError

TOKEN = "tok-synthetic-0123456789"
RELAY = {"type": "command", "command": "python3 ~/.codex/hooks/relay_mail.py", "timeout": 2}
# The distro takes the Codex build's pin from the machine config (P49-9), so codex.MANIFEST has no exe here unless a pin is set: the test supplies one.
MANIFEST = {**codex.MANIFEST, "exe": codex.MANIFEST["exe"] or os.path.abspath(os.path.join(os.sep, "synthetic", "codex.exe"))}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chairs = self.tmp / "chairs"
        self.ws = self.chairs / "engi99" / "work"
        self.cdir = self.chairs / "engi99" / "g1"
        self.cdir.mkdir(parents=True)
        binary = self.tmp / "bin"
        binary.mkdir()
        self.py = binary / ("python.exe" if os.name == "nt" else "python")       # which() appends .exe only on Windows
        self.py.write_bytes(b"MZ synthetic")
        self.py.chmod(0o755)                                                # which() checks the execute bit on POSIX
        self.user = self.tmp / "user"
        (self.user / ".codex").mkdir(parents=True)
        # the daemon's own environment: its ROOM_* identity must never reach the pane
        self.env = {"PATH": str(binary), "USERPROFILE": str(self.user), "ROOM_ID": "daemon", "ROOM_PORT": "8787", "KEEP": "1"}
        self.calls = []

    def spec(self, **kw):
        return dict(chair="engi99", generation=1, workspace=str(self.ws), model="gpt-x", sandbox="read-only", approval="on-request",
                    origin="http://127.0.0.1:5", room_id="scratch", token=TOKEN, python="python", script="C:/r/room/hook_codex.py",
                    session_script="C:/r/room/hook_codex_session.py", **kw)

    def launch(self, argv, env):
        """Plays the shim: records what the launch was handed, and writes the report the room waits for."""
        d = pathlib.Path(argv[argv.index("--dir") + 1])
        self.calls.append({"argv": argv, "env": env, "stale": [(d / "shim.json").exists(), (d / "codex_session.json").exists()]})
        (d / "shim.json").write_text(json.dumps({"nonce": argv[argv.index("--nonce") + 1], "shim_pid": 11, "shim_created": 1,
                                                 "child_pid": 12, "child_created": 2, "exit_code": None}), encoding="utf-8")

    def go(self, spec=None, launch=None, **kw):
        args = dict(launch=launch or self.launch, chairs=self.chairs, base_env=self.env, intended_python=str(self.py),
                    manifest=MANIFEST, check_binary=lambda manifest: None, report_timeout=1.0, reap_grace=0.0)
        return codex_spawn.spawn_pane(spec or self.spec(), **{**args, **kw})


class Spawn(Base):
    def test_a_launch_hands_the_shim_the_whole_child_environment_and_echoes_the_runtime(self):
        (self.cdir / "shim.json").write_text('{"nonce": "old"}', encoding="utf-8")
        (self.cdir / "codex_session.json").write_text('{"session_id": "old"}', encoding="utf-8")
        echo = self.go()
        (call,) = self.calls
        self.assertEqual(call["stale"], [False, False])                 # the old report and the old receipt are gone BEFORE the shim starts
        env = call["env"]
        self.assertEqual((env["ROOM_URL"], env["ROOM_ID"], env["ROOM_CHAIR"], env["ROOM_CHAIR_TOKEN"]),
                         ("http://127.0.0.1:5", "scratch", "engi99", TOKEN))
        self.assertEqual(pathlib.Path(env["ROOM_CHAIR_DIR"]), self.cdir)
        self.assertNotIn("ROOM_PORT", env)                               # the daemon's own ROOM_* never reach the pane
        self.assertEqual(env["KEEP"], "1")
        self.assertNotIn("CODEX_HOME", env)
        self.assertEqual((echo["vendor"], echo["lane"], echo["headless"], echo["generation"]), ("codex", "T", True, 1))
        self.assertEqual((echo["pid"], echo["child_pid"]), (11, 12))
        self.assertEqual((echo["runtime"]["key"], echo["runtime"]["generation"], echo["runtime"]["shim"]["pid"]), ("engi99.g1", 1, 11))
        self.assertIsInstance(echo["t_launch"], float)
        self.assertEqual(len(pathlib.Path(self.cdir, "inject.key").read_text(encoding="ascii")), 64)

    def test_the_token_is_in_the_environment_and_nowhere_else(self):
        echo = self.go()
        call = self.calls[0]
        self.assertNotIn(TOKEN, " ".join(call["argv"]))
        self.assertNotIn(TOKEN, json.dumps(echo))
        for path in self.cdir.iterdir():
            self.assertNotIn(TOKEN, path.read_text(encoding="utf-8", errors="replace"), path.name)

    def test_the_shim_runs_headless_around_the_pinned_tui_argv_with_no_trust_bypass(self):
        self.go()
        argv = self.calls[0]["argv"]
        self.assertTrue(argv[1].endswith("shim.py"))
        self.assertIn("--headless", argv)
        self.assertIn("--pipe", argv)
        vendor = argv[argv.index("--") + 1:]
        self.assertEqual(vendor[0], MANIFEST["exe"])
        self.assertNotIn("--dangerously-bypass-hook-trust", vendor)
        self.assertEqual(vendor[vendor.index("--sandbox") + 1], "read-only")
        self.assertEqual(vendor[vendor.index("--ask-for-approval") + 1], "on-request")

    def test_a_user_hook_no_longer_refuses_and_is_echoed_by_digest_never_text(self):
        (self.user / ".codex" / "hooks.json").write_text(json.dumps({"hooks": {"PostToolUse": [{"hooks": [RELAY]}]}}), encoding="utf-8")
        echo = self.go()
        (hook,) = echo["user_hooks"]
        self.assertEqual((hook["event"], hook["digest16"]), ("PostToolUse", codex_pane.entry_digest(RELAY)[:16]))
        self.assertNotIn("relay_mail", json.dumps(echo))

    def test_a_launch_that_never_reports_a_shim_error_or_an_instant_exit_fail_by_name(self):
        for label, play, word in (("silent", lambda a, e: None, "never reported"),
                                  ("error", lambda a, e: self.report(a, error="boom"), "failed before its vendor ran"),
                                  ("exit", lambda a, e: self.report(a, exit_code=3), "exited at once with code 3")):
            with self.subTest(label), self.assertRaisesRegex(SpawnError, word):
                self.go(launch=play)

    def report(self, argv, **extra):
        d = pathlib.Path(argv[argv.index("--dir") + 1])
        (d / "shim.json").write_text(json.dumps({"nonce": argv[argv.index("--nonce") + 1], "shim_pid": 1, "child_pid": 2, **extra}), encoding="utf-8")

    def test_an_oserror_from_the_launch_is_a_spawn_error_carrying_the_echo(self):
        def boom(argv, env):
            raise OSError("no")
        with self.assertRaises(SpawnError) as cm:
            self.go(launch=boom)
        self.assertEqual(cm.exception.echo["chair"], "engi99")
        self.assertNotIn(TOKEN, json.dumps(cm.exception.echo))


class Refusals(Base):
    def refused(self, word, spec=None, **kw):
        with self.assertRaisesRegex(SpawnError, word) as cm:
            self.go(spec, **kw)
        self.assertEqual(self.calls, [], "nothing is launched on a refusal")
        self.assertNotIn(TOKEN, str(cm.exception))

    def test_the_spec_is_refused_by_key_name(self):
        for label, spec, word in (("terminal", self.spec(terminal=True), "no Windows Terminal route"),
                                  ("unknown", self.spec(bogus=1), "does not handle \\['bogus'\\]"),
                                  ("generation", self.spec() | {"generation": 0}, "generation"),
                                  ("relative workspace", self.spec() | {"workspace": "rel/ws"}, "workspace must be an absolute path"),
                                  ("sandbox", self.spec() | {"sandbox": "yolo"}, "sandbox must be one of"),
                                  ("approval", self.spec() | {"approval": "yolo"}, "approval must be one of"),
                                  ("origin", self.spec() | {"origin": "http://example.com"}, "origin must be"),
                                  ("model", self.spec() | {"model": "bad model"}, "model must be"),
                                  ("empty token", self.spec() | {"token": " "}, "token must be a non-empty string"),
                                  ("not a dict", ["x"], "must be a JSON object")):
            with self.subTest(label):
                self.refused(word, spec)

    def test_a_python_that_is_not_the_rooms_refuses_before_any_launch(self):
        self.refused("not on the pane child's PATH", self.spec() | {"python": "nopython"})

    def test_a_user_config_the_room_cannot_read_refuses_but_a_user_hook_does_not(self):
        (self.user / ".codex" / "hooks.json").write_text("{not json", encoding="utf-8")
        self.refused("cannot be checked")

    def test_a_binary_that_fails_its_pin_refuses(self):
        def bad(manifest):
            raise codex.CodexError("the codex exe does not match the manifest sha256")
        self.refused("does not match the manifest sha256", check_binary=bad)

    def test_a_stubbed_launch_needs_its_own_chairs_root_and_a_workspace_under_it(self):
        with self.assertRaisesRegex(SpawnError, "must pass its own chairs= root"):
            codex_spawn.spawn_pane(self.spec(), launch=self.launch, base_env=self.env, check_binary=lambda m: None)
        with self.assertRaisesRegex(SpawnError, "keeps its workspace under its own root"):
            self.go(self.spec() | {"workspace": str(self.tmp / "elsewhere")})
        self.assertEqual(self.calls, [])


class Seams(unittest.TestCase):
    """The two edits in spawn.py: the headless launch takes an env (None is as before), and shim_command is the one writer of the shim's launch."""

    def test_the_headless_launch_passes_env_through_and_none_is_the_daemons_as_before(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        with mock.patch.object(spawn.subprocess, "Popen") as popen:
            spawn._launch_headless(["x"], tmp / "err", {"A": "1"})
            spawn._launch_headless(["x"], tmp / "err")
        self.assertEqual([c.kwargs["env"] for c in popen.call_args_list], [{"A": "1"}, None])

    def test_shim_command_shapes(self):
        vendor = ["codex.exe", "--cd", "w"]
        head = spawn.shim_command("c1", "D:/c/g1", "D:/w", vendor, "n0", "py", "c1.g1", headless=True, room="r")
        self.assertEqual(head[:5], ["py", str(spawn.SHIM), "--headless", "--size", spawn.HEADLESS_SIZE])
        self.assertEqual(head[head.index("--") + 1:], vendor)
        self.assertEqual(head[head.index("--key") + 1], "c1.g1")
        self.assertEqual(head[head.index("--nonce") + 1], "n0")
        tab = spawn.shim_command("c1", "D:/c/g1", "D:/w", vendor, "n0", "py", "c1.g1", window="room")
        self.assertEqual(tab[:5], ["wt.exe", "-w", "room", "new-tab", "--title"])
        with self.assertRaisesRegex(SpawnError, "carries ';'"):
            spawn.shim_command("c1", "D:/c/g1", "D:/w", ["a;b"], "n0", "py", "c1.g1")


if __name__ == "__main__":
    unittest.main()
