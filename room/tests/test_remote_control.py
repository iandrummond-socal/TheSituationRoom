"""Claude's Remote Control per chair (oc#18, owner room:5324): room.toml's `remote_control = true` turns it on for that
chair only; every other chair keeps both keys off. The key travels room.toml -> adapter -> spawn spec -> the chair's
own --settings, where flag-source keys outrank the owner's user `remoteControlAtStartup: true`.

    python -m unittest room.tests.test_remote_control
"""
import ast
import dataclasses
import json
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import adapter, roles, roomconfig, spawn

BASE = '[chairs.a]\nvendor = "claude"\n'


class Config(unittest.TestCase):
    def test_off_unless_named(self):
        self.assertIs(roomconfig.parse(BASE).chairs["a"].remote_control, False)
        self.assertIs(roomconfig.parse(BASE + "remote_control = true\n").chairs["a"].remote_control, True)

    def test_the_accessor_is_false_for_a_chair_not_named(self):
        """occ room:10300 (2): one accessor shape beside autocompact_of. The old inline lambda indexed cfg.chairs and
        raised KeyError for a chair room.toml does not name."""
        cfg = roomconfig.parse(BASE + "remote_control = true\n")
        self.assertEqual({k: cfg.remote_control_of(k) for k in ("a", "nobody")}, {"a": True, "nobody": False})

    def test_a_claude_oc_or_desk_has_it_by_role(self):
        """oc#193 (owner room:142657): every OC and DESK the owner reaches from a phone, with no per-seat flag."""
        cfg = roomconfig.RoomConfig(chairs={
            "oc": roomconfig.Chair("claude", roles=("OC",)), "dsk": roomconfig.Chair("claude", roles=("DESK",)),
            "cc1": roomconfig.Chair("claude", roles=("ENG",)), "cxo": roomconfig.Chair("codex", roles=("OC",))})
        self.assertEqual({k: cfg.remote_control_of(k) for k in cfg.chairs},
                         {"oc": True, "dsk": True, "cc1": False, "cxo": False})

    def test_refused_by_name_when_not_a_bool_or_on_a_codex_chair(self):
        for text in (BASE + 'remote_control = "yes"\n', '[chairs.x]\nvendor = "codex"\nremote_control = true\n'):
            with self.subTest(text=text):
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    roomconfig.parse(text)
                self.assertIn("remote_control", str(cm.exception))


class Files(unittest.TestCase):
    def settings(self, remote_control):
        with tempfile.TemporaryDirectory() as d:
            files = spawn.chair_files("a", pathlib.Path(d), {"url": "http://127.0.0.1:8787/mcp"}, {}, {"command": "w"},
                                      "python", remote_control=remote_control)
            return json.loads(files["settings"].read_text(encoding="utf-8"))

    def test_a_named_chair_registers_and_every_other_is_disabled(self):
        on, off = self.settings(True), self.settings(False)
        self.assertEqual((on["remoteControlAtStartup"], on["disableRemoteControl"]), (True, False))
        self.assertEqual((off["remoteControlAtStartup"], off["disableRemoteControl"]), (False, True))

    def test_a_named_chair_pages_the_owner_even_right_after_a_typed_wake(self):
        """oc room:144968: the room's wakes are keyboard input, which Claude's presence check reads as the owner at the
        terminal, so a chair with Remote Control turns that check off. A chair without it is left alone."""
        self.assertEqual(self.settings(True)["env"]["CLAUDE_CODE_DISABLE_NOTIFICATION_PRESENCE_CHECK"], "1")
        self.assertNotIn("CLAUDE_CODE_DISABLE_NOTIFICATION_PRESENCE_CHECK", self.settings(False)["env"])


class Spec(unittest.TestCase):
    def test_ignition_commit_sentence_follows_behavior_including_aliases(self):
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "commits"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["ENG"]["behaviors"] += ("commits",)
        with mock.patch.object(roles, "ROLE_TABLE", table):
            yes = adapter.ignition("eng", "A_arc", ("engi", "revw"), "C:/fixture", "tsar")
            no = adapter.ignition("desk", "B_arc", ("Desk",), "C:/fixture", "tsar")
        self.assertIn("commit and push are yours", yes)
        self.assertIn("commit and push are denied", no)
        self.assertIn("posture card: ", yes)
        self.assertIn("/room/postures/engineer.md.", yes)

    def spawned(self, remote_control_of=None, label_of=None, generation=1):
        seen = []
        a = adapter.ClaudeAdapter("a", launch=lambda spec: seen.append(spec) or {}, remote_control_of=remote_control_of,
                                  label_of=label_of)
        req = type("Req", (), dict(mode=next(iter(a.SPAWN_MODES)), chair="a", origin="http://127.0.0.1:8787",
                                   token="t", resume=None, generation=generation, window=None, terminal=False))()
        a.spawn(req)
        return seen[0]

    def test_the_adapter_names_the_session_by_its_launch_label(self):
        """oc room:144958: <label>.g<N>, the label alone before generations, and no remote_name without a label."""
        self.assertEqual(self.spawned(label_of=lambda chair: "ENG_cc1", generation=30)["remote_name"], "ENG_cc1.g30")
        self.assertEqual(self.spawned(label_of=lambda chair: "OC_cc", generation=None)["remote_name"], "OC_cc")
        self.assertNotIn("remote_name", self.spawned(label_of=lambda chair: None))
        self.assertNotIn("remote_name", self.spawned())

    def test_the_adapter_carries_it_only_when_on(self):
        self.assertIs(self.spawned(lambda chair: True)["remote_control"], True)
        self.assertNotIn("remote_control", self.spawned(lambda chair: False))
        self.assertNotIn("remote_control", self.spawned())

    def test_spawn_refuses_a_non_bool(self):
        with self.assertRaises(spawn.SpawnError) as cm:
            spawn.validate({"chair": "a", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, "remote_control": "yes",
                            "model": "claude-opus-5-5[1m]"})
        self.assertIn("remote_control", cm.exception.detail)


class DaemonLaunch(unittest.TestCase):
    def test_target_launch_keeps_row_callbacks_but_reads_commit_and_permissions_from_current_registry(self):
        path = pathlib.Path(adapter.__file__).with_name("runtime.py")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_boot")
        names = {"claude_kw_of", "build_launch_adapter"}
        nodes = [n for n in main.body if isinstance(n, ast.FunctionDef) and n.name in names]
        self.assertEqual({n.name for n in nodes}, names)
        specs, observed = [], []

        def make(chair, cfg_of, **kw):
            a = adapter.ClaudeAdapter(chair, launch=lambda spec: specs.append(spec) or {}, **kw)
            a.observe = observed.append
            return a

        ns = dict(role_table=roles, roomconfig=roomconfig, dataclasses=dataclasses,
                  seating=types.SimpleNamespace(vendor_status=lambda sid: None, workspace=lambda chair: "C:/fixture"),
                  claude_adapter=make, seat_adapter=make, codex_event=object())
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "commits"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["ENG"]["behaviors"] += ("commits",)
        cfg = roomconfig.RoomConfig(chairs={
            "a": roomconfig.Chair("claude", roles=("REV", "ENG"), permissions=("use_disk",), arc="A_arc")})
        launch = dict(vendor="claude", roles=["DESK"], permissions=[], models={"claude": "claude-sonnet-5-5"},
                      autocompact="100k", remote_control=True, mods=True, mail="native")
        req = types.SimpleNamespace(mode="fresh", chair="a", origin="http://fixture", token="fixture",
                                    resume=None, generation=3, window=None, terminal=False)
        with mock.patch.object(roomconfig, "current", return_value=cfg), \
                mock.patch.object(roles, "ROLE_TABLE", table):
            a = ns["build_launch_adapter"]("a", launch)
            a.spawn(req)
            spec = specs[-1]
            self.assertTrue(spec["desk"])
            self.assertTrue(spec["use_disk"])
            self.assertEqual((spec["model"], spec["mail"], spec["autocompact"], spec["workspace"]),
                             ("claude-sonnet-5-5", "native", "100k", "C:/fixture"))
            self.assertTrue(spec["mods"])
            self.assertTrue(spec["remote_control"])
            self.assertEqual(observed, [ns["codex_event"]])
            changed = dataclasses.replace(cfg, chairs={"a": roomconfig.Chair("claude", roles=("DESK",))})
            with mock.patch.object(roomconfig, "current", return_value=changed):
                a.spawn(req)
            self.assertNotIn("desk", specs[-1])
            self.assertNotIn("use_disk", specs[-1])
            self.assertEqual(specs[-1]["model"], "claude-sonnet-5-5")
            self.assertEqual(specs[-1]["mail"], "native")


if __name__ == "__main__":
    unittest.main()
