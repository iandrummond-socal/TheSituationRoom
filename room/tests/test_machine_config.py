"""P49-2 (G134): room/machine_config.py reads the machine-local first-run file strictly, require() refuses a launch without it, and
room.config takes its universal root from it (None when the file is absent: no fallback path).

    python -m unittest room.tests.test_machine_config

Every path is under a temp folder; nothing here reads or writes the real machine folder.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from room import machine_config, registry

REPO = pathlib.Path(__file__).resolve().parents[2]
# A drive path is not absolute on POSIX, so the fixture folders are spelled per platform.
CODEX_ROOM = "D:\\Programs\\codex-room" if os.name == "nt" else os.path.realpath("/tmp/Programs/codex-room")
CODEX_HOME = "D:\\codex" if os.name == "nt" else os.path.realpath("/tmp/codex")
WORK = "D:\\work" if os.name == "nt" else os.path.realpath("/tmp/work")
OVER = "E:\\over" if os.name == "nt" else os.path.realpath("/tmp/over")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.path = self.dir / machine_config.FILE
        self.universal, self.product = str(self.dir / "universal"), str(self.dir / "product")
        self.docs = ["House_Rules.md", "How_We_Work.md"]

    def write(self, text):
        self.path.write_text(text, encoding="utf-8")

    def both(self):
        return json.dumps({"universal_root": self.universal, "universal_docs": self.docs, "product_root": self.product})


class Load(Base):
    def refused(self, text, *words):
        self.write(text)
        with self.assertRaises(machine_config.MachineConfigError) as caught:
            machine_config.load(self.path)
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertIn(str(self.path), str(caught.exception))          # the file is named, never its text

    def test_no_file_is_an_empty_answer(self):
        self.assertEqual(machine_config.load(self.path), {})

    def test_a_good_file_returns_its_keys(self):
        self.write(self.both())
        self.assertEqual(machine_config.load(self.path),
                         {"universal_root": self.universal, "universal_docs": self.docs, "product_root": self.product})
        self.write("{}")
        self.assertEqual(machine_config.load(self.path), {})

    def test_a_bad_file_refuses_by_name_and_never_reads_as_no_file(self):
        self.refused("{not json", "not valid UTF-8 JSON")
        self.refused('["universal_root"]', "must be a JSON object")
        self.refused(json.dumps({"universal_root": self.universal, "python_exe": self.universal}), "unknown key", "python_exe")
        self.refused('{"universal_root": "relative\\\\path"}', "universal_root", "absolute")
        self.refused('{"product_root": "relative"}', "product_root", "absolute")
        self.refused('{"universal_root": "C:universal"}', "absolute")          # drive-relative is not absolute
        self.refused('{"universal_root": 7}', "absolute")
        self.refused('{"universal_root": null}', "absolute")

    def test_gh_account_is_an_optional_login_and_a_bad_one_refuses_by_name(self):
        self.write(json.dumps({"gh_account": "acme-co"}))
        self.assertEqual(machine_config.load(self.path), {"gh_account": "acme-co"})
        for value in ('"-x"', '"a b"', '""', '7', 'null', '"%s"' % ("a" * 40)):
            self.refused('{"gh_account": %s}' % value, "gh_account", "must be a GitHub login")

    PIN = {"exe": os.path.join(CODEX_ROOM, "0.164.0", "codex.exe"), "exe_sha256": "6F" * 32, "schema_sha256": "70" * 32}

    def test_every_known_key_has_its_own_check(self):
        self.assertEqual(set(machine_config.CHECKS), set(machine_config.KEYS))

    def test_codex_home_and_a_complete_codex_pin_are_optional_and_returned_as_given(self):
        self.write(json.dumps({"codex_home": CODEX_ROOM, "codex_pin": self.PIN}))
        self.assertEqual(machine_config.load(self.path), {"codex_home": CODEX_ROOM, "codex_pin": self.PIN})
        self.refused('{"codex_home": "relative"}', "codex_home", "absolute")

    def test_projects_root_is_an_optional_absolute_path_and_a_bad_one_refuses_by_name(self):
        self.write(json.dumps({"projects_root": WORK}))
        self.assertEqual(machine_config.load(self.path), {"projects_root": WORK})
        for value in ('"relative"', '"C:projects"', '7', 'null', '["D:\\\\work"]'):
            self.refused('{"projects_root": %s}' % value, "projects_root", "absolute")
        self.assertNotIn("projects_root", machine_config.REQUIRED)

    def test_time_zone_is_an_optional_iana_name_by_shape_and_a_bad_one_refuses_by_name(self):
        for good in ("America/Chicago", "America/Argentina/Buenos_Aires", "Etc/GMT+5", "UTC"):
            self.write(json.dumps({"time_zone": good}))
            self.assertEqual(machine_config.load(self.path), {"time_zone": good})
        for value in ('"Chicago"', '"America/"', '"/Chicago"', '"America/Chi cago"', '"..\\\\x/y"', '""', '"utc"', '7', 'null', '["UTC"]'):
            self.refused('{"time_zone": %s}' % value, "time_zone", "IANA zone name")
        self.assertNotIn("time_zone", machine_config.REQUIRED)

    def test_vendors_is_an_optional_choice_of_claude_codex_or_both_and_anything_else_refuses_by_name(self):
        for good in ("claude", "codex", "both"):
            self.write(json.dumps({"vendors": good}))
            self.assertEqual(machine_config.load(self.path), {"vendors": good})
        for value in ('"Claude"', '"all"', '""', '7', 'null', '["claude"]', '{}'):
            self.refused('{"vendors": %s}' % value, "vendors", "claude")
        self.assertNotIn("vendors", machine_config.REQUIRED)

    def test_the_writers_check_also_looks_the_zone_up_and_utc_needs_no_data(self):
        self.assertEqual(machine_config.check_known_zone("America/Chicago"), "America/Chicago")
        self.assertEqual(machine_config.check_known_zone("UTC"), "UTC")
        for bad in ("Nowhere/Land", "Chicago", 7):
            with self.assertRaises(ValueError):
                machine_config.check_known_zone(bad)
        with mock.patch.object(machine_config.zoneinfo, "ZoneInfo", side_effect=AssertionError("UTC needs no zone data")):
            self.assertEqual(machine_config.check_known_zone("UTC"), "UTC")

    def test_a_partial_or_malformed_codex_pin_refuses_by_name(self):
        for value, words in ((json.dumps({"exe": self.PIN["exe"]}), ("missing exe_sha256, schema_sha256",)),
                             (json.dumps({**self.PIN, "extra": 1}), ("unknown 'extra'",)),
                             (json.dumps({**self.PIN, "exe": "codex.exe"}), ("exe must be an absolute path",)),
                             (json.dumps({**self.PIN, "exe_sha256": "6F"}), ("exe_sha256 must be 64 hex",)),
                             (json.dumps({**self.PIN, "schema_sha256": 7}), ("schema_sha256 must be 64 hex",)),
                             ('"codex.exe"', ("must be an object",)), ("null", ("must be an object",)), ("{}", ("missing exe, exe_sha256, schema_sha256",))):
            self.refused('{"codex_pin": %s}' % value, "codex_pin", *words)

    def test_a_bad_universal_docs_list_refuses_by_name(self):
        for value, word in (("[]", "non-empty list"), ('"House_Rules.md"', "non-empty list"), ("null", "non-empty list"),
                            ('["sub/House_Rules.md"]', "not a plain .md file name"), ('["a\\\\b.md"]', "not a plain .md file name"),
                            ('["notes.txt"]', "not a plain .md file name"), ('[""]', "not a plain .md file name"), ("[7]", "not a plain .md file name"),
                            ('["Rules.md", "RULES.md"]', "listed twice")):
            self.refused('{"universal_docs": %s}' % value, "universal_docs", word)

    def test_non_utf8_bytes_refuse(self):
        self.path.write_bytes(b"\xff\xfe{")
        with self.assertRaises(machine_config.MachineConfigError):
            machine_config.load(self.path)

    def test_an_unreadable_file_refuses_rather_than_reading_as_absent(self):
        self.path.mkdir()                          # a folder where the file should be: open fails with an OSError that is not "missing"
        with self.assertRaises(machine_config.MachineConfigError) as caught:
            machine_config.load(self.path)
        self.assertIn("unreadable", str(caught.exception))


class Require(Base):
    """require() is the launch points' check; config.py's import never calls it."""

    def refused(self, *words):
        with self.assertRaises(machine_config.MachineConfigError) as caught:
            machine_config.require(self.path)
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_an_absent_file_refuses_and_says_to_run_init(self):
        self.refused("is missing at", str(self.path), "python -m room.init")

    def test_a_file_without_a_required_key_refuses_naming_each_missing_key(self):
        self.write("{}")
        self.refused("lacks", "universal_root", "product_root", "universal_docs", str(self.path))
        self.write(json.dumps({"universal_root": self.universal, "product_root": self.product}))
        self.refused("lacks", "universal_docs")

    def test_a_good_file_returns_its_keys(self):
        self.write(self.both())
        self.assertEqual(machine_config.require(self.path),
                         {"universal_root": self.universal, "universal_docs": self.docs, "product_root": self.product})

    def test_gh_account_is_never_required_and_is_returned_when_present(self):
        self.write(json.dumps({"universal_root": self.universal, "universal_docs": self.docs, "product_root": self.product, "gh_account": "acme-co"}))
        self.assertEqual(machine_config.require(self.path)["gh_account"], "acme-co")
        self.write(self.both())
        self.assertNotIn("gh_account", machine_config.require(self.path))

    def test_a_bad_file_still_refuses_by_load(self):
        self.write("{not json")
        self.refused("not valid UTF-8 JSON")


class Where(Base):
    def test_the_file_sits_beside_the_machine_registry(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.dir)}):
            os.environ.pop("ROOM_MACHINE_CONFIG", None)
            self.assertEqual(machine_config.path(), registry.machine_path().parent / "config.json")
            self.assertEqual(machine_config.path(), self.dir / "TSaR" / "machine" / "config.json")

    def test_the_env_names_another_file_for_a_test_or_scratch_profile(self):
        with mock.patch.dict(os.environ, {"ROOM_MACHINE_CONFIG": str(self.dir / "c.json")}):
            self.assertEqual(machine_config.path(), self.dir / "c.json")


class ConfigImport(Base):
    """A FRESH process imports room.config: the universal root moves with the file, is None without one, and a bad file stops the
    import by name."""

    def imported(self, text=None):
        if text is not None:
            self.write(text)
        env = {key: value for key, value in os.environ.items() if not key.startswith("ROOM_")}
        env.update(ROOM_MACHINE_CONFIG=str(self.path), ROOM_HOME=str(self.dir / "home"), ROOM_ID="tsar")
        code = "from room import config; print(config.CANON_SOURCES[config.PROJECT]['universal'])"
        return subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, timeout=60)

    def test_no_file_leaves_the_universal_root_none(self):
        done = self.imported()
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "None"), done.stderr)

    def test_a_file_moves_the_universal_root(self):
        done = self.imported(self.both())
        self.assertEqual((done.returncode, done.stdout.strip()), (0, self.universal), done.stderr)

    def test_the_universal_docs_are_the_files_list_and_empty_without_one(self):
        code = "from room import config; print(','.join(config.UNIVERSAL_DOCS))"
        for text, want in ((self.both(), ",".join(self.docs)), (None, "")):
            if text is not None:
                self.write(text)
            env = {key: value for key, value in os.environ.items() if not key.startswith("ROOM_")}
            env.update(ROOM_MACHINE_CONFIG=str(self.path), ROOM_HOME=str(self.dir / "home"), ROOM_ID="tsar")
            done = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual((done.returncode, done.stdout.strip()), (0, want), done.stderr)
            self.path.unlink(missing_ok=True)

    def test_the_codex_keys_reach_config_and_are_none_and_empty_without_them(self):
        code = "from room import config; print(config.CODEX_HOME, sorted(config.CODEX_PIN))"
        pin = {"exe": os.path.join(CODEX_HOME, "codex.exe"), "exe_sha256": "6F" * 32, "schema_sha256": "70" * 32}
        for text, want in ((json.dumps({"codex_home": CODEX_HOME, "codex_pin": pin}), f"{CODEX_HOME} ['exe', 'exe_sha256', 'schema_sha256']"), ("{}", "None []")):
            self.write(text)
            env = {key: value for key, value in os.environ.items() if not key.startswith("ROOM_")}
            env.update(ROOM_MACHINE_CONFIG=str(self.path), ROOM_HOME=str(self.dir / "home"), ROOM_ID="tsar")
            done = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual((done.returncode, done.stdout.strip()), (0, want), done.stderr)

    def test_the_projects_root_is_the_env_else_the_file_else_none(self):
        code = "from room import config, resolve; print(config.PROJECTS_ROOT_CFG, resolve.PROJECTS_ROOT)"
        for text, over, want in ((json.dumps({"projects_root": WORK}), None, f"{WORK} {WORK}"), ("{}", None, "None None"),
                                 (json.dumps({"projects_root": WORK}), OVER, f"{WORK} {OVER}")):
            self.write(text)
            env = {key: value for key, value in os.environ.items() if not key.startswith("ROOM_")}
            env.update(ROOM_MACHINE_CONFIG=str(self.path), ROOM_HOME=str(self.dir / "home"), ROOM_ID="tsar")
            if over:
                env["ROOM_PROJECTS_ROOT"] = over
            done = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual((done.returncode, done.stdout.strip()), (0, want), done.stderr)

    def test_the_time_zone_is_bound_by_config_and_every_clock_reader_follows_it(self):
        """P49-23: a fresh process. The stamp's label and time, the relay parse of it and config.ET all follow the machine config's zone; no zone is UTC."""
        code = ("import datetime\nfrom room import config, relay, writes\n"
                "s = writes.stamp(); u = relay.written_at_utc(s)\n"
                "gap = abs((datetime.datetime.strptime(u, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc) - datetime.datetime.now(datetime.timezone.utc)).total_seconds())\n"
                "print(config.TIME_ZONE, s.split()[2], s.endswith('[WH clock]'), gap < 5, str(config.ET))")
        for text, want in (("{}", r"UTC UTC True True UTC"), (json.dumps({"time_zone": "America/New_York"}), r"America/New_York ET True True America/New_York"),
                           (json.dumps({"time_zone": "America/Los_Angeles"}), r"America/Los_Angeles P[SD]T True True America/Los_Angeles")):
            self.write(text)
            env = {key: value for key, value in os.environ.items() if not key.startswith("ROOM_")}
            env.update(ROOM_MACHINE_CONFIG=str(self.path), ROOM_HOME=str(self.dir / "home"), ROOM_ID="tsar")
            done = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertRegex(done.stdout.strip(), "^" + want + "$")

    def test_a_bad_file_stops_the_import_by_name(self):
        done = self.imported('{"universal_root": "relative"}')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("MachineConfigError", done.stderr)
        self.assertIn("universal_root must be an absolute path", done.stderr)


if __name__ == "__main__":
    unittest.main()
