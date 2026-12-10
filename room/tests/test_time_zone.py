"""P49-23: room.set_zone sets the machine config's time_zone on a seeded machine (one key, echo-checked), and the stamp label follows the zone.

    python -m unittest room.tests.test_time_zone

Every file is under a temp folder; nothing here reads or writes the real machine folder.
"""
import contextlib
import io
import json
import os
import pathlib
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock
from zoneinfo import ZoneInfo

from room import config, machine_config, set_zone

# A drive path is not absolute on POSIX, and the strict reader refuses a relative root.
U, P = ("C:\\u", "C:\\p") if os.name == "nt" else (os.path.realpath("/tmp/u"), os.path.realpath("/tmp/p"))
SEEDED = {"universal_root": U, "universal_docs": ["House_Rules.md"], "product_root": P, "gh_account": "acme"}


class SetZone(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.file = self.dir / machine_config.FILE

    def seed(self, document=SEEDED):
        self.file.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def test_it_sets_only_time_zone_keeps_every_other_key_in_order_and_echoes_the_read_back_value(self):
        self.seed()
        done = set_zone.run("America/New_York", self.file)
        self.assertEqual((done["action"], done["time_zone"], done["was"]), ("set", "America/New_York", "UTC"))
        held = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertEqual(list(held), [*SEEDED, "time_zone"])
        self.assertEqual({k: v for k, v in held.items() if k != "time_zone"}, SEEDED)
        self.assertEqual(machine_config.load(self.file)["time_zone"], "America/New_York")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), [machine_config.FILE])         # no temp debris

    def test_a_second_call_changes_the_one_value_and_reports_the_old_one(self):
        self.seed({**SEEDED, "time_zone": "America/New_York"})
        done = set_zone.run("America/Chicago", self.file)
        self.assertEqual((done["was"], done["time_zone"]), ("America/New_York", "America/Chicago"))
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8")), {**SEEDED, "time_zone": "America/Chicago"})

    def test_an_unknown_zone_refuses_by_name_and_leaves_the_file_byte_for_byte(self):
        self.seed()
        before = self.file.read_bytes()
        for bad in ("Nowhere/Land", "Chicago", "", "utc"):
            with self.assertRaises(set_zone.SetZoneError) as caught:
                set_zone.run(bad, self.file)
            self.assertIn("time_zone", str(caught.exception))
            self.assertEqual(self.file.read_bytes(), before, bad)

    def test_an_absent_machine_config_refuses_and_creates_nothing(self):
        with self.assertRaises(set_zone.SetZoneError) as caught:
            set_zone.run("America/Chicago", self.file)
        self.assertIn("python -m room.init", str(caught.exception))
        self.assertFalse(self.file.exists())

    def test_a_file_the_strict_reader_refuses_is_refused_and_not_rewritten(self):
        self.file.write_text('{"universal_root": "relative"}', encoding="utf-8")
        before = self.file.read_bytes()
        with self.assertRaises(machine_config.MachineConfigError):
            set_zone.run("America/Chicago", self.file)
        self.assertEqual(self.file.read_bytes(), before)

    def test_a_failed_read_back_is_an_error_not_a_success(self):
        self.seed()
        real = machine_config.load
        calls = []

        def lying(file=None):
            calls.append(file)
            out = real(file)
            return {**out, "time_zone": "UTC"} if len(calls) == 4 else out        # the fourth read is the writer's read-back
        with mock.patch.object(set_zone.machine_config, "load", lying):
            with self.assertRaises(set_zone.SetZoneError) as caught:
                set_zone.run("America/Chicago", self.file)
        self.assertIn("the reader holds", str(caught.exception))

    def test_the_cli_prints_the_echo_and_refuses_with_a_nonzero_exit(self):
        self.seed()
        with mock.patch.dict(os.environ, {"ROOM_MACHINE_CONFIG": str(self.file)}):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(set_zone.main(["America/Denver"]), 0)
            self.assertEqual(json.loads(out.getvalue())["time_zone"], "America/Denver")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(set_zone.main(["Nowhere/Land"]), 1)
            self.assertIn("set_zone:", err.getvalue())
        self.assertEqual(machine_config.load(self.file)["time_zone"], "America/Denver")


class Label(unittest.TestCase):
    """The label is "ET" on a New York machine in both winter and summer, the zone's own abbreviation elsewhere, "UTC" with no zone."""

    def test_new_york_keeps_the_legacy_label_year_round(self):
        ny = ZoneInfo("America/New_York")
        with mock.patch.object(config, "TIME_ZONE", "America/New_York"):
            for moment in (datetime(2026, 1, 15, 12, tzinfo=ny), datetime(2026, 7, 15, 12, tzinfo=ny)):
                self.assertEqual(config.zone_label(moment), "ET")

    def test_another_zone_uses_its_own_abbreviation_and_no_zone_is_utc(self):
        la = ZoneInfo("America/Los_Angeles")
        with mock.patch.object(config, "TIME_ZONE", "America/Los_Angeles"):
            self.assertEqual(config.zone_label(datetime(2026, 1, 15, 12, tzinfo=la)), "PST")
            self.assertEqual(config.zone_label(datetime(2026, 7, 15, 12, tzinfo=la)), "PDT")
        with mock.patch.object(config, "TIME_ZONE", "UTC"):
            self.assertEqual(config.zone_label(datetime(2026, 7, 15, 12, tzinfo=timezone.utc)), "UTC")

    def test_the_stamp_is_the_wire_shape_in_the_configured_zone(self):
        la = ZoneInfo("America/Los_Angeles")
        with mock.patch.object(config, "TIME_ZONE", "America/Los_Angeles"), mock.patch.object(config, "ET", la), \
                mock.patch.object(config, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 1, 15, 20, 7, 3, tzinfo=timezone.utc).astimezone(la)
            self.assertEqual(config.wh_stamp(), "2026-01-15 12:07:03 PST   [WH clock]")


if __name__ == "__main__":
    unittest.main()
