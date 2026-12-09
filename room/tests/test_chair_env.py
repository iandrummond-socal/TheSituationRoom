"""room.chair_env: a chair's vendor process never inherits the daemon's API keys unless the machine config says so.

    python -m unittest room.tests.test_chair_env

No real profile is read: LOCALAPPDATA points into a temp dir and the machine config is written there.
"""
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import chair_env


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "data")})
        self._env.start()
        self.addCleanup(self._env.stop)
        os.environ.pop("ROOM_MACHINE_CONFIG", None)

    def config(self, **keys):
        from room import machine_config
        path = machine_config.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"universal_root": "/u", "product_root": "/p", "universal_docs": ["RULES.md"], **keys}))
        return path


class TheKeys(Base):
    BASE = {"ANTHROPIC_API_KEY": "a", "ANTHROPIC_AUTH_TOKEN": "b", "OPENAI_API_KEY": "c", "OPENAI_BASE_URL": "d",
            "HOME": "/home/x", "PATH": "/usr/bin"}

    def test_with_no_config_the_keys_are_removed_and_the_rest_kept(self):
        env = chair_env.child_env(self.BASE)
        for name in chair_env.KEY_VARS:
            self.assertNotIn(name, env)
        self.assertEqual(env["HOME"], "/home/x")
        self.assertEqual(env["PATH"], "/usr/bin")

    def test_the_machine_config_may_allow_them(self):
        self.config(chair_api_key=True)
        self.assertEqual(chair_env.child_env(self.BASE), self.BASE)

    def test_a_config_that_says_false_or_omits_it_still_removes_them(self):
        self.config()
        self.assertNotIn("ANTHROPIC_API_KEY", chair_env.child_env(self.BASE))
        self.config(chair_api_key=False)
        self.assertNotIn("ANTHROPIC_API_KEY", chair_env.child_env(self.BASE))

    def test_a_value_that_is_not_a_bool_is_refused_by_name(self):
        path = self.config()
        document = json.loads(path.read_text())
        document["chair_api_key"] = "true"
        path.write_text(json.dumps(document))
        with self.assertRaisesRegex(chair_env.EnvError, "true or false"):
            chair_env.permitted()

    def test_an_unreadable_config_refuses_rather_than_allowing(self):
        from room import machine_config
        path = machine_config.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json")
        with self.assertRaisesRegex(chair_env.EnvError, "cannot read"):
            chair_env.child_env(self.BASE)

    def test_an_explicit_answer_beats_the_file(self):
        self.config(chair_api_key=True)
        self.assertNotIn("ANTHROPIC_API_KEY", chair_env.child_env(self.BASE, allow=False))
