"""P49-13 acceptance: a bare profile runs on neutral shipped defaults, and none of them names the owner's folders.

    python -m unittest room.tests.test_neutral_defaults

A fresh process with every ROOM_* variable cleared and a scratch LOCALAPPDATA reads the defaults the way a launched room does. The guards
the None defaults need (relay, boards, hook ledger, heartbeats, the two import tools) are checked in this process with the value patched.
The last test is the instrument: no string literal in the shipped modules this item changed names the owner's relay, hooks or
projects tree. Docstrings and comments are the P49-15 scrub's, not this item's.
"""
import ast
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from room import board, canon_import, canon_pairs, canon_serve, config, decls_cutover, fable, relay, roomconfig, runtime, writes
from room.registry_import import RegistryError
from room.seating import Seating

REPO = pathlib.Path(__file__).resolve().parents[2]

CHILD = r"""
import json
from room import canon_pairs, canon_serve, config, roomconfig, telegram_route
print(json.dumps({"relay": config.RELAY_ROOT, "boards": config.BOARDS_DIR, "reviews": config.REVIEWS_DIR, "bridge": config.BRIDGE_ENABLED,
                  "decls": str(config.DECLS_PATH), "dataclass_bridge": roomconfig.RoomConfig().bridge_enabled,
                  "filer": canon_serve.FILER_HEARTBEAT, "doorbell": canon_pairs.DOORBELL_HEARTBEAT,
                  "telegram": str(telegram_route.root())}, default=str))
"""

CHANGED = ("config", "roomconfig", "runtime", "writes", "board", "fable", "relay", "canon_import", "decls_cutover", "canon_serve",
           "canon_pairs", "telegram_route")
OWNER = re.compile(r"claude-(MCP|hooks|relay)|[A-Za-z]:[\\/]+projects[\\/]", re.I)      # a relay tree, or any absolute dev-root path


class BareProfileDefaults(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        (self.base / "local").mkdir()

    def child(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_") and k != "TELEGRAM_ROOT"}
        env.update(LOCALAPPDATA=str(self.base / "local"), ROOM_HOME=str(self.base / "home"), ROOM_ID="tsar")
        done = subprocess.run([sys.executable, "-c", CHILD], cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_a_fresh_process_has_no_relay_boards_reviews_or_bridge_and_reads_the_machine_folder(self):
        out = self.child()
        machine = self.base / "local" / "TSaR" / "machine"
        self.assertIsNone(out["relay"])
        self.assertIsNone(out["boards"])
        self.assertIsNone(out["reviews"])
        self.assertFalse(out["bridge"])
        self.assertFalse(out["dataclass_bridge"])
        self.assertEqual(pathlib.Path(out["decls"]), machine / "canon_decls.json")        # no decls_moved marker is needed to get here
        self.assertEqual(pathlib.Path(out["telegram"]), machine / "telegram")
        self.assertIsNone(out["filer"])
        self.assertIsNone(out["doorbell"])

    def test_the_shipped_room_toml_leaves_the_bridge_off(self):
        self.assertFalse(roomconfig.load(REPO / "room" / "room.toml").bridge_enabled)

    def test_the_shipped_room_toml_names_no_workspace_so_a_fresh_chair_gets_its_own_folder(self):
        """P49-15: a stranger's seed must not point a chair at the owner's checkout. A chair that names no workspace and was never
        seated resolves to CHAIRS_ROOT/<chair>/work (seating.workspace)."""
        cfg = roomconfig.load(REPO / "room" / "room.toml")
        self.assertEqual([c for c, v in cfg.chairs.items() if v.workspace], [])
        was = roomconfig.freeze(cfg)
        self.addCleanup(roomconfig.freeze, was)
        s = Seating(self.base / "seats.json", chairs=tuple(cfg.chairs), arc="neutral-arc")
        for chair in cfg.chairs:
            self.assertEqual(s.workspace(chair), str(config.CHAIRS_ROOT / chair / "work"), chair)

    def test_a_workspace_in_the_toml_is_what_the_check_above_catches(self):
        """Red control for the test above: the same load of a toml that names one reports it."""
        toml = self.base / "room.toml"
        ws = "C:\\elsewhere\\tree" if os.name == "nt" else os.path.realpath("/tmp/elsewhere/tree")   # absolute on this platform
        toml.write_text(f'[chairs.orch]\nvendor = "claude"\nworkspace = {json.dumps(ws)}\nroles = ["OC"]\n', encoding="utf-8")
        cfg = roomconfig.load(toml)
        self.assertEqual([c for c, v in cfg.chairs.items() if v.workspace], ["orch"])


class NoneGuards(unittest.TestCase):
    def test_an_unset_relay_is_refused_by_name_where_it_is_read(self):
        with mock.patch.object(config, "RELAY_ROOT", None):
            with self.assertRaisesRegex(ValueError, "ROOM_RELAY_ROOT"):
                relay.RelayScanner(mock.Mock())
            with self.assertRaises(writes.RoomError) as caught:
                writes.arc_dir("some-arc")
        self.assertEqual(caught.exception.status, 404)
        self.assertIn("ROOM_RELAY_ROOT", str(caught.exception))

    def test_the_bridge_on_with_no_relay_refuses_the_boot_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            toml = pathlib.Path(tmp) / "room.toml"
            toml.write_text('[bridge]\nenabled = true\n\n[chairs.orch]\nvendor = "claude"\nroles = ["OC"]\n', encoding="utf-8")
            clean = {k: v for k, v in os.environ.items() if k != "ROOM_BRIDGE"}
            with mock.patch.dict(os.environ, clean, clear=True), mock.patch.object(config, "RELAY_ROOT", None), \
                    mock.patch.object(config, "PROJECT", "tsar"):
                with self.assertRaises(SystemExit) as caught:
                    runtime.load_config(toml, launch_path=pathlib.Path(tmp) / "launch_policy.toml")
        self.assertIn("ROOM_RELAY_ROOT", str(caught.exception))

    def test_no_boards_folder_imports_nothing_and_reports_nothing_missing(self):
        with mock.patch.object(config, "BOARDS_DIR", None):
            self.assertEqual(board.import_files(mock.Mock(), mock.Mock()), ([], []))

    def test_no_hook_ledger_skips_the_fable_legacy_import(self):
        with mock.patch.object(config, "REVIEWS_DIR", None), mock.patch.object(config, "PROJECT", "tsar"):
            reviewer = fable.Fable(mock.Mock())
            self.assertIsNone(reviewer.legacy_state)
            self.assertIsNone(reviewer.import_legacy())

    def test_no_heartbeat_file_answers_the_no_heartbeat_result(self):
        with mock.patch.object(canon_serve, "FILER_HEARTBEAT", None), mock.patch.object(canon_pairs, "DOORBELL_HEARTBEAT", None):
            self.assertEqual(canon_serve._heartbeat(), (None, None))
            self.assertEqual(canon_pairs._doorbell_heartbeat(), {})

    def test_the_two_import_tools_have_no_default_source(self):
        with self.assertRaisesRegex(RegistryError, "--sources"):
            canon_import.verify()
        with self.assertRaisesRegex(RegistryError, "--sources"):
            canon_import.import_config(sources="only-one.json")
        for call in (decls_cutover.import_decls, decls_cutover.verify, decls_cutover.set_marker):
            with self.assertRaisesRegex(RegistryError, "--source"):
                call()


class CodeLiteralInstrument(unittest.TestCase):
    def test_no_string_literal_in_the_changed_modules_names_the_owners_trees(self):
        hits = []
        for name in CHANGED:
            path = REPO / "room" / f"{name}.py"
            tree = ast.parse(path.read_text(encoding="utf-8"))
            docs = {id(node.body[0].value) for node in ast.walk(tree)
                    if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body
                    and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs and OWNER.search(node.value):
                    hits.append(f"{name}.py:{node.lineno}: {node.value[:80]!r}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
