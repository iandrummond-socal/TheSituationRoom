"""P23-206 stage 2, S2.1: the Codex pane's launch pieces (room/codex_pane.py). Pure and synthetic: temp directories, synthetic values,
no Codex process, no live config, no credential.

    python -m unittest room.tests.test_codex_pane
"""
import json
import os
import pathlib
import shutil
import tempfile
import tomllib
import unittest

from room import codex, codex_pane, hook_codex

WS = os.path.abspath(os.path.join(os.sep, "work", "seat"))
PY, SCRIPT = "python", os.path.abspath(os.path.join(os.sep, "room", "hook_codex.py"))
SESSION = os.path.abspath(os.path.join(os.sep, "room", "hook_codex_session.py"))
# The distro takes the Codex build's pin from the machine config (P49-9), so codex.MANIFEST has no exe here unless a pin is set: the test supplies one.
MANIFEST = {**codex.MANIFEST, "exe": codex.MANIFEST["exe"] or os.path.abspath(os.path.join(os.sep, "synthetic", "codex.exe"))}
RELAY = {"type": "command", "command": "python3 ~/.codex/hooks/relay_mail.py", "timeout": 2}
USER_HOOKS = {"description": "User-scoped Codex hooks.", "hooks": {"PostToolUse": [{"hooks": [RELAY]}]}}


def argv(**kw):
    args = dict(manifest=MANIFEST, workspace=WS, model="gpt-x", sandbox="workspace-write", approval="on-request",
                python=PY, script=SCRIPT, session_script=SESSION)
    return codex_pane.launch_argv_tui(**{**args, **kw})


def pairs(a):
    """The `-c key=value` overrides of an argv as {key: value}."""
    return {v.split("=", 1)[0]: v.split("=", 1)[1] for f, v in zip(a, a[1:]) if f == "-c"}


class Argv(unittest.TestCase):
    def test_exact_head_and_flags(self):
        a = argv()
        self.assertEqual(a[:7], [MANIFEST["exe"], "--cd", WS, "--sandbox", "workspace-write", "--ask-for-approval", "on-request"])
        self.assertNotIn("app-server", a)

    def test_no_trust_bypass_and_hooks_stay_on(self):
        a = argv()
        self.assertNotIn("--dangerously-bypass-hook-trust", a)
        disabled = [v for f, v in zip(a, a[1:]) if f == "--disable"]
        self.assertNotIn("hooks", disabled)
        self.assertEqual(disabled, [f for f in codex.FEATURES_OFF if f != "hooks"])
        self.assertEqual([v for f, v in zip(a, a[1:]) if f == "--enable"], ["hooks"])       # stated, not left to a default

    def test_three_events_register_with_the_explicit_timeout_and_the_event_on_argv(self):
        c = pairs(argv())
        events = ("PreToolUse", "PermissionRequest", "SessionStart")
        self.assertEqual({k for k in c if k.startswith("hooks.")}, {f"hooks.{e}" for e in events})
        for event, path in zip(events, (SCRIPT, SCRIPT, SESSION)):
            table = tomllib.loads(f"x={c[f'hooks.{event}']}")["x"]
            self.assertEqual(table[0]["matcher"], ".*")
            h = table[0]["hooks"][0]
            self.assertEqual((h["type"], h["command"], h["timeout"]), ("command", f"{PY} {path} {event}", hook_codex.HOOK_TIMEOUT_S))
        self.assertEqual(c["hooks.PreToolUse"], hook_codex.hook_table(PY, SCRIPT, "PreToolUse"))
        self.assertEqual(c["hooks.SessionStart"], hook_codex.hook_table(PY, SESSION, "SessionStart"))

    def test_the_inspection_argv_shares_every_pane_input_after_its_own_head(self):
        tui, app = argv(), codex_pane.inspect_argv(MANIFEST, "gpt-x", PY, SCRIPT, SESSION)
        self.assertEqual(app[:3], [MANIFEST["exe"], "app-server", "--stdio"])
        self.assertEqual(app[3:], tui[7:])
        self.assertEqual(codex_pane.registered(PY, SCRIPT, SESSION)["SessionStart"],
                         (".*", f"{PY} {SESSION} SessionStart", hook_codex.HOOK_TIMEOUT_S))

    def test_room_overrides_ride_along_and_launch_argv_is_unchanged_by_the_extraction(self):
        present, guests = frozenset({"other", "room_guest"}), ["room_guest"]
        tail = codex.room_overrides(present, guests)
        self.assertTrue(set(tail) <= set(argv(present=present, guests=guests)))
        self.assertEqual(argv(present=present, guests=guests)[-len(tail):], tail)
        app = codex.launch_argv(present=present, guests=guests)
        self.assertEqual(app[-len(tail):], tail)
        c = pairs(argv(present=present, guests=guests))
        self.assertEqual(c["approvals_reviewer"], '"user"')
        self.assertEqual(c["mcp_servers.other.enabled"], "false")
        self.assertEqual(c["mcp_servers.room.required"], "true")
        self.assertEqual(c["mcp_servers.room.default_tools_approval_mode"], '"approve"')

    def test_model_notify_and_no_secrets(self):
        c = pairs(argv(model="gpt-x"))
        self.assertEqual((c["model"], c["notify"]), ('"gpt-x"', "[]"))
        flat = " ".join(argv())
        self.assertEqual(flat.count("ROOM_CHAIR_TOKEN"), 1)               # the MCP shim's env_vars NAME list, never a value
        self.assertEqual(pairs(argv())["mcp_servers.room.env_vars"], codex.CHAIR_MCP_ENV)
        for word in ("bearer", "Bearer"):
            self.assertNotIn(word, flat)

    def test_refusals_by_name(self):
        for kw, word in ((dict(workspace="rel/dir"), "absolute"), (dict(sandbox="none"), "sandbox"), (dict(approval="always"), "approval"),
                         (dict(model=""), "model"), (dict(model=None), "model"), (dict(model="a\nb"), "model"),
                         (dict(python="C:/Program Files/Python313/python.exe"), "hook command"),
                         (dict(script="C:/room dir/hook_codex.py"), "hook command"),
                         (dict(session_script="C:/room dir/s.py"), "hook command")):
            with self.subTest(kw=kw):
                with self.assertRaisesRegex(codex_pane.PaneError, word):
                    argv(**kw)


class Env(unittest.TestCase):
    def test_values_ride_in_the_env_and_base_is_kept(self):
        env = codex_pane.child_env({"PATH": "p", "X": "1"}, "http://127.0.0.1:1", "tsar", "engi99", "tok-synthetic", pathlib.Path("D:/c/g1"))
        self.assertEqual(env["ROOM_CHAIR_TOKEN"], "tok-synthetic")
        self.assertEqual((env["ROOM_URL"], env["ROOM_ID"], env["ROOM_CHAIR"]), ("http://127.0.0.1:1", "tsar", "engi99"))
        self.assertTrue(env["ROOM_CHAIR_DIR"].endswith("g1"))
        self.assertEqual((env["PATH"], env["X"]), ("p", "1"))
        self.assertNotIn("CODEX_HOME", env)
        self.assertNotIn("tok-synthetic", " ".join(argv()))

    def test_an_empty_value_refuses_by_name(self):
        for i, key in enumerate(codex_pane.ENV_KEYS):
            vals = ["u", "r", "c", "t", "d"]
            vals[i] = None if key == "ROOM_CHAIR_DIR" else " "
            with self.subTest(key=key):
                with self.assertRaisesRegex(codex_pane.PaneError, key):
                    codex_pane.child_env({}, *vals)


class Interpreter(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def exe(self, d, name="python.exe" if os.name == "nt" else "python"):   # which() appends .exe only on Windows
        p = self.tmp / d
        p.mkdir()
        f = p / name
        f.write_bytes(b"MZ synthetic")
        os.chmod(f, 0o755)
        return f

    def test_the_intended_interpreter_resolves(self):
        mine = self.exe("mine")
        got = codex_pane.check_child_interpreter("python", {"PATH": str(mine.parent)}, str(mine))
        self.assertTrue(os.path.samefile(got, mine))

    def test_first_on_path_wins_and_another_interpreter_refuses(self):
        other, mine = self.exe("other"), self.exe("mine")
        env = {"PATH": os.pathsep.join((str(other.parent), str(mine.parent)))}
        with self.assertRaisesRegex(codex_pane.PaneError, "not the room's interpreter"):
            codex_pane.check_child_interpreter("python", env, str(mine))

    def test_not_found_and_missing_intended_refuse(self):
        mine = self.exe("mine")
        with self.assertRaisesRegex(codex_pane.PaneError, "not on the pane child's PATH"):
            codex_pane.check_child_interpreter("python", {"PATH": str(self.tmp / "empty")}, str(mine))
        with self.assertRaisesRegex(codex_pane.PaneError, "cannot compare"):
            codex_pane.check_child_interpreter("python", {"PATH": str(mine.parent)}, str(self.tmp / "gone.exe"))


class UserHooks(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home, self.ws = self.tmp / "home", self.tmp / "ws"
        (self.ws / ".codex").mkdir(parents=True)
        self.home.mkdir()
        self.env = {"CODEX_HOME": str(self.home)}

    def check(self):
        return codex_pane.check_user_hooks(self.env, str(self.ws))

    def test_no_files_no_hooks(self):
        self.assertEqual(self.check(), [])

    def test_the_users_relay_hook_is_returned_by_file_event_and_digest_and_no_longer_refuses(self):
        """D1 (OC 1250237, revw3 1250284), superseding OC 1150305: the owner's own hook stays in a pane. The return is evidence: the file, the
        event and the entry's digest, never the command text."""
        path = self.home / "hooks.json"
        path.write_text(json.dumps(USER_HOOKS), encoding="utf-8")
        found = self.check()
        self.assertEqual(found, [(str(path), "PostToolUse", codex_pane.entry_digest(RELAY))])
        self.assertNotIn("relay_mail", repr(found))

    def test_there_is_still_no_allow_list_parameter(self):
        """The check takes no digest to wave through: every entry is reported, none is judged here (the trusted preflight judges the room's)."""
        (self.home / "hooks.json").write_text(json.dumps(USER_HOOKS), encoding="utf-8")
        with self.assertRaises(TypeError):
            codex_pane.check_user_hooks(self.env, str(self.ws), {codex_pane.entry_digest(RELAY)})

    def test_the_workspace_layer_and_config_toml_count(self):
        (self.ws / ".codex" / "hooks.json").write_text(json.dumps(USER_HOOKS), encoding="utf-8")
        self.assertEqual([e for _, e, _ in self.check()], ["PostToolUse"])
        (self.ws / ".codex" / "hooks.json").unlink()
        (self.home / "config.toml").write_text('[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ntype = "command"\ncommand = "x"\n', encoding="utf-8")
        self.assertEqual([e for _, e, _ in self.check()], ["Stop"])

    def test_a_config_toml_with_no_hooks_and_an_empty_hooks_table_have_none(self):
        (self.home / "config.toml").write_text('[mcp_servers.x]\ncommand = "y"\n', encoding="utf-8")
        (self.home / "hooks.json").write_text('{"hooks": {}}', encoding="utf-8")
        self.assertEqual(self.check(), [])

    def test_codex_own_hooks_state_trust_table_is_not_a_hook(self):
        """Step 0's first live STOP: `hooks.state` is Codex's trust record (enabled, trusted_hash), not an event holding matcher groups."""
        (self.home / "config.toml").write_text('[hooks.state."k"]\nenabled = true\ntrusted_hash = "abc"\n', encoding="utf-8")
        (self.home / "hooks.json").write_text('{"hooks": {"state": {"k": {"trusted_hash": "abc"}}}}', encoding="utf-8")
        self.assertEqual(self.check(), [])

    def test_a_state_table_never_hides_a_real_hook_and_a_malformed_event_still_refuses(self):
        (self.home / "hooks.json").write_text('{"hooks": {"state": {"k": {"enabled": true}}, "Stop": [{"hooks": [{"type": "command", "command": "x"}]}]}}',
                                              encoding="utf-8")
        self.assertEqual([e for _, e, _ in self.check()], ["Stop"])                      # reported beside the state table, never hidden by it
        (self.home / "hooks.json").write_text('{"hooks": {"State": [{"hooks": [{"type": "command", "command": "x"}]}]}}', encoding="utf-8")
        self.assertEqual([e for _, e, _ in self.check()], ["State"])                     # only the exact key `state` is Codex's own table
        (self.home / "hooks.json").write_text('{"hooks": {"state": {}, "Stop": {"hooks": []}}}', encoding="utf-8")
        with self.assertRaisesRegex(codex_pane.PaneError, "not a list"):
            self.check()
        (self.home / "hooks.json").unlink()
        (self.home / "config.toml").write_text('[hooks.state."k"]\nenabled = true\n[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ntype = "command"\ncommand = "x"\n',
                                               encoding="utf-8")
        self.assertEqual([e for _, e, _ in self.check()], ["Stop"])

    def test_unreadable_or_unrecognised_shapes_refuse(self):
        for text, word in (("{not json", "cannot be checked"), ('{"hooks": ["a"]}', "not a table"),
                           ('{"hooks": {"Stop": {"hooks": []}}}', "not a list"), ('{"hooks": {"Stop": [{"nohooks": 1}]}}', "not a list")):
            with self.subTest(text=text):
                (self.home / "hooks.json").write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(codex_pane.PaneError, word):
                    self.check()

    def test_the_files_are_read_never_changed(self):
        path = self.home / "hooks.json"
        path.write_text(json.dumps(USER_HOOKS), encoding="utf-8")
        before = path.read_bytes()
        self.assertEqual(len(self.check()), 1)
        self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
