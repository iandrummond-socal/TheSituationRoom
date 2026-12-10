"""oc#279: managed-seat removal stops the headless test Chromes on the seat's worktrees, and nothing else.

    python -m unittest room.tests.test_chrome_sweep
"""
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from room import chrome_sweep, resolve, shim
from room import seatreg
from room.tests.test_seatreg import Base

ROOT = resolve.real(str(pathlib.Path(tempfile.gettempdir()) / "wt_oc279" / "one"))


def setUpModule():
    if sys.platform != "win32":
        raise unittest.SkipTest("chrome_sweep reads Windows command lines and the process table")


def row(pid, cmd, ppid=1, created=100):
    return {"pid": pid, "ppid": ppid, "cmd": cmd, "created": created}


def chrome(profile=f"{ROOT}\\_scratch\\cdp_1", *flags):
    return " ".join(['"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"', "--headless=new", f'--user-data-dir="{profile}"',
                     "--remote-debugging-port=9333", *flags])


class Fake:
    """The `end` seam: what it was asked to stop, by (pid, created), and what it answers."""
    def __init__(self, answers=None):
        self.calls, self.answers = [], answers or {}

    def __call__(self, pid, created):
        self.calls.append((pid, created))
        return self.answers.get(pid, "stopped")


class Selection(unittest.TestCase):
    def sweep(self, rows, roots=(ROOT,), live=lambda pid, created: True, **answers):
        end = Fake(answers)
        return chrome_sweep.sweep(list(roots), snap=rows, end=end, live=live), end

    def test_a_headless_browser_on_a_bound_profile_is_stopped(self):
        for flag in ("--headless", "--headless=new"):
            with self.subTest(flag=flag):
                cmd = chrome().replace("--headless=new", flag)
                report, end = self.sweep([row(10, cmd)])
                self.assertEqual((report["stopped"], end.calls), ([10], [(10, 100)]))

    def test_everything_else_is_left_alone(self):
        spared = {
            "visible": chrome().replace("--headless=new ", ""),
            "other headless value": chrome().replace("--headless=new", "--headless=old"),
            "conflicting headless": chrome("%s\\_scratch\\cdp_1" % ROOT, "--headless=old"),
            "unbound profile": chrome(f"{ROOT}x\\_scratch\\cdp_1"),       # a lookalike prefix
            "the root itself": chrome(ROOT),
            "no profile": '"chrome.exe" --headless=new about:blank',
            "two profiles": chrome() + f' --user-data-dir="{ROOT}\\_scratch\\cdp_2"',
            "unreadable": f'"chrome.exe --headless=new --user-data-dir={ROOT}\\_scratch\\p',      # an unbalanced quote
            "no command line": None,
            "a renderer": chrome() + " --type=renderer",
        }
        for name, cmd in spared.items():
            with self.subTest(name):
                report, end = self.sweep([row(10, cmd)])
                self.assertEqual((report["stopped"], end.calls), ([], []))

    def test_no_roots_touches_nothing_and_reads_no_table(self):
        called = []
        report = chrome_sweep.sweep([], snap=None, end=lambda *a: called.append(a), live=lambda *a: True)
        self.assertEqual((report["stopped"], called), ([], []))

    def test_children_go_first_and_only_those_created_after_a_live_parent(self):
        rows = [row(10, chrome(), created=100),
                row(11, '"chrome.exe" --type=renderer', ppid=10, created=110),
                row(12, '"chrome.exe" --type=gpu-process', ppid=11, created=120),
                row(13, '"chrome.exe" --type=utility', ppid=10, created=90),          # older than its "parent": a reused pid
                row(14, '"chrome.exe" --type=renderer', ppid=99, created=130)]       # someone else's
        report, end = self.sweep(rows)
        self.assertEqual([p for p, _ in end.calls], [12, 11, 10])
        self.assertEqual(report["stopped"], [12, 11, 10])

    def test_a_refused_stop_is_reported_and_never_counted_as_stopped(self):
        end = Fake({10: "NOT stopped: TerminateProcess failed, Windows error 5", 20: "reused"})
        report = chrome_sweep.sweep([ROOT], snap=[row(10, chrome()), row(20, chrome(f"{ROOT}\\_scratch\\cdp_2"))], end=end,
                                    live=lambda pid, created: True)
        self.assertEqual(report["stopped"], [])
        self.assertEqual(report["failed"], [[10, "NOT stopped: TerminateProcess failed, Windows error 5"]])
        self.assertEqual(report["skipped"], [20])

    def test_a_profile_with_spaces_in_a_quoted_argument_is_one_profile(self):
        report, end = self.sweep([row(10, chrome(f"{ROOT}\\with space\\p"))])
        self.assertEqual(report["stopped"], [10])

    def test_two_profile_spellings_or_the_spaced_spelling_alone_are_ambiguous_and_spared(self):
        spaced = f"--user-data-dir {ROOT}\\_scratch\\cdp_2"
        alone = '"chrome.exe" --headless=new ' + spaced + " about:blank"
        for name, cmd in (("equals plus spaced", chrome() + " " + spaced), ("spaced only", alone),
                          ("an empty value", chrome("")), ("a quote that never closes", chrome() + ' "tail')):
            with self.subTest(name):
                report, end = self.sweep([row(10, cmd)])
                self.assertEqual((report["stopped"], end.calls), ([], []))

    def test_an_exited_or_reused_parent_authorizes_no_child_stop(self):
        rows = [row(10, chrome(), created=100), row(11, '"chrome.exe" --type=renderer', ppid=10, created=110)]
        report, end = self.sweep(rows, live=lambda pid, created: False)
        self.assertEqual((report["stopped"], report["gone"], end.calls), ([], [10], []))
        # a middle process that is no longer itself: its own children are not followed
        rows += [row(12, '"chrome.exe" --type=gpu-process', ppid=11, created=120)]
        report, end = self.sweep(rows, live=lambda pid, created: pid != 11)
        self.assertEqual([p for p, _ in end.calls], [11, 10])

    def test_a_pid_reused_between_the_cim_read_and_the_handle_open_is_dropped(self):
        cim = [{"ProcessId": 10, "ParentProcessId": 1, "CommandLine": chrome(), "Created": 1_000_000_000},
               {"ProcessId": 20, "ParentProcessId": 1, "CommandLine": chrome(), "Created": 2_000_000_000}]
        saved = chrome_sweep._cim, chrome_sweep._created
        self.addCleanup(lambda: setattr(chrome_sweep, "_cim", saved[0]) or setattr(chrome_sweep, "_created", saved[1]))
        chrome_sweep._cim = lambda image: cim
        # pid 10 still the same process (100 ns ticks agree within a ms); pid 20 is now a different, newer process
        chrome_sweep._created = lambda pid: {10: 1_000_000_007, 20: 9_000_000_000, 30: 5, 40: 5}[pid]
        self.assertEqual([r["pid"] for r in chrome_sweep.snapshot()], [10])
        self.assertEqual(chrome_sweep.snapshot()[0]["created"], 1_000_000_007)      # the handle's exact value is what is kept
        cim += [{"ProcessId": 30, "ParentProcessId": 1, "CommandLine": chrome()},                       # no CreationDate
                {"ProcessId": 40, "ParentProcessId": 1, "CommandLine": chrome(), "Created": "garbage"}]
        self.assertEqual([r["pid"] for r in chrome_sweep.snapshot()], [10])           # unprovable identities are dropped

    def test_a_gone_process_is_not_a_stop(self):
        end = Fake({10: "gone"})
        report = chrome_sweep.sweep([ROOT], snap=[row(10, chrome())], end=end, live=lambda pid, created: True)
        self.assertEqual((report["stopped"], report["gone"]), ([], [10]))


class Utf8(unittest.TestCase):
    """F3: PowerShell's redirected output is read as UTF-8, and a byte that is not UTF-8 costs one row, never the sweep."""
    def test_a_real_powershell_round_trips_non_ascii_through_ps(self):
        self.assertEqual(chrome_sweep._ps("Write-Output ([string][char]0xE9 + [char]0x2603)"), "\u00e9\u2603")

    def test_cim_reads_a_non_ascii_command_line_intact_and_asks_for_utf8(self):
        out = json.dumps([{"ProcessId": 7, "ParentProcessId": 1, "CommandLine": "chrome.exe --user-data-dir=C:\\w\u00e9\u2603", "Created": 5}],
                         ensure_ascii=False)
        with mock.patch.object(chrome_sweep.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=out)) as run:
            rows = chrome_sweep._cim("chrome.exe")
        self.assertEqual(rows[0]["CommandLine"], "chrome.exe --user-data-dir=C:\\w\u00e9\u2603")
        (args,), kwargs = run.call_args
        self.assertIn("[Console]::OutputEncoding", args[-1])
        self.assertEqual((kwargs.get("encoding"), kwargs.get("errors"), kwargs.get("text")), ("utf-8", "replace", None))

    def test_ps_decodes_undefined_bytes_as_replacement_characters_not_an_exception(self):
        done = subprocess.CompletedProcess([], 0, stdout=b"ok \xff".decode("utf-8", "replace"))
        with mock.patch.object(chrome_sweep.subprocess, "run", return_value=done):
            self.assertEqual(chrome_sweep._ps("x"), "ok \ufffd")

    def test_a_root_with_non_ascii_in_its_name_matches_its_chrome(self):
        root = resolve.real(str(pathlib.Path(tempfile.gettempdir()) / "wt_\u00e9\u2603" / "one"))
        report = chrome_sweep.sweep([root], snap=[row(10, chrome(f"{root}\\_scratch\\cdp_1"))], end=Fake(),
                                    live=lambda pid, created: True)
        self.assertEqual(report["stopped"], [10])


class RealProcess(unittest.TestCase):
    def test_a_real_process_with_the_markers_is_stopped_by_identity_and_a_bystander_is_not(self):
        with tempfile.TemporaryDirectory() as d:
            root = resolve.real(d)
            target = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "--headless",
                                       f"--user-data-dir={root}\\_scratch\\cdp_x"])
            bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "--headless",
                                          f"--user-data-dir={root}x\\_scratch\\cdp_y"])
            try:
                rows = [r for r in chrome_sweep.snapshot("python.exe") if r["pid"] in (target.pid, bystander.pid)]
                self.assertEqual(len(rows), 2)
                report = chrome_sweep.sweep([root], snap=rows)
                self.assertEqual((report["stopped"], report["failed"]), ([target.pid], []))
                self.assertIsNotNone(target.wait(10))
                self.assertIsNone(bystander.poll())
            finally:
                for p in (target, bystander):
                    p.kill()
                    p.wait()


class SeatRemoval(Base):
    """seatreg.apply: the sweep runs once, after a successful save, with roots read before the seat is vacated."""

    def setUp(self):
        super().setUp()
        self.order, self.swept = [], []
        self.addCleanup(setattr, chrome_sweep, "sweep", chrome_sweep.sweep)
        chrome_sweep.roots_of = lambda chair: (self.order.append(("roots", chair, list(self.occ.released))) or [ROOT])
        chrome_sweep.sweep = self.fake_sweep
        self.report = {"stopped": [7], "gone": [], "failed": [], "skipped": []}
        self.add_cc9()

    def fake_sweep(self, roots):
        self.order.append(("sweep", list(self.occ.released), self.path.exists() and "cc9" in self.on_disk()))
        self.swept.append(list(roots))
        return self.report

    def add_cc9(self):
        self.seats.apply("jake", "add", {"name": "eng_cc9", "vendor": "claude", "roles": ["ENG"]})

    def test_a_remove_reads_roots_before_vacating_and_sweeps_after_the_save(self):
        out = self.seats.apply("jake", "remove", {"name": "eng_cc9"})
        self.assertEqual(self.swept, [[ROOT]])
        self.assertEqual(self.order[0], ("roots", "eng_cc9", []))                # read before release()
        self.assertEqual(self.order[1][0], "sweep")
        self.assertEqual(self.order[1][1], ["eng_cc9"])                          # after release()
        self.assertNotIn("eng_cc9", self.on_disk())                              # the save had landed
        self.assertEqual(out["chrome"], self.report)
        self.assertIn("1 stopped", self.rows[-1][1])

    def test_oc264_the_sweep_runs_with_the_registry_and_chair_locks_free(self):
        """f-r seatreg F2: a 60 s CIM query under either lock blocked every seat op and failed an OC promotion."""
        locks = {}
        self.occ.chair_lock = lambda name: locks.setdefault(name, threading.RLock())
        seen = {}

        def sweep(roots):
            def probe():
                seen["registry"] = self.seats._lock.acquire(blocking=False)
                seen["chair"] = locks["eng_cc9"].acquire(blocking=False)
                for key, lock in (("registry", self.seats._lock), ("chair", locks["eng_cc9"])):
                    if seen[key]:
                        lock.release()
            t = threading.Thread(target=probe)      # another thread: an RLock is re-entrant for its owner
            t.start()
            t.join()
            return self.report
        chrome_sweep.sweep = sweep
        self.seats.apply("jake", "remove", {"name": "eng_cc9"})
        self.assertEqual(seen, {"registry": True, "chair": True})

    def test_a_failed_stop_is_named_in_the_log_row(self):
        self.report = {"stopped": [], "gone": [], "failed": [[7, "NOT stopped: x"]], "skipped": []}
        self.seats.apply("jake", "remove", {"name": "eng_cc9"})
        self.assertIn("NOT all stopped", self.rows[-1][1])

    def test_a_failed_save_does_not_sweep(self):
        def boom(path, chairs):
            raise OSError("disk")
        self.addCleanup(setattr, seatreg, "_save", seatreg._save)
        seatreg._save = boom
        self.refused("jake", "remove", {"name": "eng_cc9"}, 500, "not written")
        self.assertEqual(self.swept, [])

    def test_unreadable_bindings_skip_the_sweep_by_name_and_the_seat_is_still_removed(self):
        def bad(chair):
            raise ValueError("cannot list")
        chrome_sweep.roots_of = bad
        out = self.seats.apply("jake", "remove", {"name": "eng_cc9"})
        self.assertIn("unreadable", out["chrome"]["skipped_why"])
        self.assertEqual(self.swept, [])
        self.assertNotIn("eng_cc9", self.on_disk())


if __name__ == "__main__":
    unittest.main()
