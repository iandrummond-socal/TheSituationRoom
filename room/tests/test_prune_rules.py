"""P45-2, standing cleanup rules (room/prune_rules.py): one tap approves a rule, runs need none, every run names its rule hash, a run over its
cap deletes nothing, and the fences hold rule or no rule. The Bot API is faked.

    python -m unittest room.tests.test_prune_rules
"""
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import db, prune_rules
from room.store import Store

ARC, ROOM, DAY = "T_arc", "tsar", 86400.0


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))       # /var is a link on macOS
        self.addCleanup(self._tmp.cleanup)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.project = self.tmp / "project"
        self.logs = self.project / "logs"
        self.logs.mkdir(parents=True)
        self.sent, self.tracked, self.clock = [], set(), [100 * DAY]
        self.r = self.make()

    def make(self):
        return prune_rules.Rules(self.store, self.log, ARC, lambda text, ref, buttons=None: self.sent.append((text, buttons)), ROOM,
                                 path=self.tmp / "rules.json", project=self.project, now=lambda: self.clock[0],
                                 tracked=lambda folder: self.tracked)

    def old(self, name, age_days=40, text="x" * 10):
        path = self.logs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        stamp = self.clock[0] - age_days * DAY
        os.utime(path, (stamp, stamp))
        return path

    def file(self, **kw):
        args = dict(folder="logs", days=30, glob="*.log", every_h=24, cap_files=10, cap_bytes=1000)
        return self.r.file("desk", **dict(args, **kw))

    def approve(self, out):
        return self.r.answer(out["id"], True, "phone")


class Rules(Base):
    def test_a_rule_is_a_desk_item_with_a_dry_run_and_runs_only_after_one_approval(self):
        self.old("a.log"), self.old("b.log"), self.old("fresh.log", age_days=1), self.old("keep.txt")
        out = self.file()
        self.assertEqual(out["dry_run"]["files"], 2)
        self.assertIn("Dry run today: 2 files", self.store.events[out["ask"]]["body"])
        self.r.tick()
        self.assertTrue((self.logs / "a.log").exists())                 # pending: nothing runs
        self.assertIsNone(self.approve(out))
        self.r.tick()
        self.assertEqual(sorted(p.name for p in self.logs.iterdir()), ["fresh.log", "keep.txt"])
        self.assertIn(out["hash"], self.sent[-1][0])                    # the receipt carries the rule hash
        self.assertEqual(self.sent[-1][1][0][0], "Revoke rule")

    def test_the_cadence_holds_and_a_restart_keeps_the_rule(self):
        out = self.file()
        self.approve(out)
        self.old("a.log")
        self.r.tick()
        self.old("b.log")
        again = self.make()                                             # a restarted daemon reads the same record
        self.clock[0] += 3600
        again.tick()
        self.assertTrue((self.logs / "b.log").exists())                 # not due yet
        self.clock[0] += 24 * 3600
        again.tick()
        self.assertFalse((self.logs / "b.log").exists())

    def test_a_run_over_its_cap_deletes_nothing_and_says_so(self):
        for n in range(4):
            self.old(f"{n}.log")
        out = self.file(cap_files=3)
        self.approve(out)
        self.r.tick()
        self.assertEqual(len(list(self.logs.iterdir())), 4)
        self.assertIn("SKIPPED, nothing deleted", self.sent[-1][0])

    def test_a_revoked_or_denied_rule_never_runs_and_a_deny_tap_on_an_active_rule_revokes_it(self):
        self.old("a.log")
        denied = self.file()
        self.r.answer(denied["id"], False, "phone")
        active = self.file()
        self.approve(active)
        self.assertIsNone(self.r.answer(active["id"], False, "phone"))
        self.r.tick()
        self.assertTrue((self.logs / "a.log").exists())
        self.assertEqual(self.r.revoke(active["id"], "phone"), "already revoked")

    def test_fences_tracked_git_links_and_the_repo_root(self):
        self.old("t.log"), self.old("sub/ok.log")
        (self.logs / ".git").mkdir()
        (self.logs / ".git" / "x.log").write_text("x")
        os.utime(self.logs / ".git" / "x.log", (1, 1))
        self.tracked = {"logs/t.log"}
        out = self.file()
        self.approve(out)
        self.r.tick()
        self.assertTrue((self.logs / "t.log").exists() and (self.logs / ".git" / "x.log").exists())
        self.assertFalse((self.logs / "sub" / "ok.log").exists())
        for folder in (".", "", "..", "logs/.git", str(self.logs), "missing"):
            with self.subTest(folder=folder), self.assertRaises(prune_rules.RuleError):
                self.file(folder=folder)

    def test_a_revoke_that_lands_between_tick_and_run_stops_the_run(self):
        """revw 950667: tick picked the rule while it was active; the revoke completed before run took its lock. Nothing may delete."""
        self.old("a.log")
        out = self.file()
        self.approve(out)
        self.assertIsNone(self.r.revoke(out["id"], "phone"))
        self.r.run(out["id"])                                           # what tick would have called with its stale pick
        self.assertTrue((self.logs / "a.log").exists())
        self.assertEqual(self.r._rows()[out["id"]]["last_run"], 0.0)

    def test_a_field_out_of_bounds_is_refused_by_name(self):
        for bad in ({"days": 0}, {"glob": "a/b"}, {"every_h": "1"}, {"cap_files": 0}, {"glob": ""}):
            with self.subTest(bad=bad), self.assertRaises(prune_rules.RuleError):
                self.file(**bad)

    def test_the_desks_real_choices_approve_activates_deny_declines_and_done_is_refused(self):
        """P45-4/P45-6: through writes.desk_answer, the Desk's own path. A stray done is a 400 and the rule stays pending."""
        from room import writes
        self.old("a.log")
        yes, no, stray = self.file(), self.file(), self.file()
        writes.desk_answer({"ask": yes["ask"], "answers": [{"tag": "A1", "disposition": "approve"}]}, self.store, self.log)
        writes.desk_answer({"ask": no["ask"], "answers": [{"tag": "A1", "disposition": "deny"}]}, self.store, self.log)
        with self.assertRaises(writes.RoomError) as caught:
            writes.desk_answer({"ask": stray["ask"], "answers": [{"tag": "A1", "disposition": "done"}]}, self.store, self.log)
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(self.log.answers_of(stray["ask"]), [])
        self.r.sweep()
        rows = self.r._rows()
        self.assertEqual((rows[yes["id"]]["state"], rows[no["id"]]["state"], rows[stray["id"]]["state"]), ("active", "denied", "pending"))

    def test_only_the_owners_desk_approve_approves(self):
        out = self.file()
        db.record(self.log, self.store, frm="jake", to=["desk"], kind="answer", arc=ARC, refs=[out["ask"]], body="no",
                  meta={"disposition": "deny"})
        self.r.sweep()
        self.assertEqual(self.r.answer(out["id"], True, "phone"), "already denied; the first answer won")


class Fences(Base):
    """P45-5: the data fences from f-r F1-F4, F9b. Each case is a red control: it fails on the P45-2 bytes."""

    def test_f2_every_windows_spelling_of_dotdot_dotgit_drive_or_root_is_refused_before_scan(self):
        for folder in ("logs\\..\\.git", "logs/..\\.git", "..\\logs", "logs\\..", "C:logs", "c:", "\\logs", "/logs", "\\\\srv\\share",
                       "logs:stream", ".git", "logs\\.git", "logs/.GIT", "logs/.git.", "logs/.git ", "\\\\?\\C:\\x", 7, None):
            with self.subTest(folder=folder), self.assertRaises(prune_rules.RuleError):
                self.file(folder=folder)
        self.assertEqual(self.r._rows(), {})

    def test_f2_a_backslash_folder_is_filed_normalized(self):
        self.old("sub/a.log")
        out = self.file(folder="logs\\sub")
        self.assertEqual(self.r._rows()[out["id"]]["folder"], "logs/sub")

    def test_f1_a_tracked_file_is_kept_whatever_case_git_spells_it(self):
        self.old("t.log")
        self.tracked = {"LOGS/T.LOG"}
        out = self.file()
        self.assertEqual(out["dry_run"]["files"], 0)
        self.approve(out)
        self.r.tick()
        self.assertTrue((self.logs / "t.log").exists())

    def test_f3_a_file_named_dotgit_is_never_deleted(self):
        pointer = self.old("sub/.git", text="gitdir: elsewhere")
        out = self.file(glob="*")
        self.approve(out)
        self.r.tick()
        self.assertTrue(pointer.exists())

    def test_f4_a_file_that_vanishes_mid_walk_is_skipped_not_a_failed_run(self):
        gone, kept = self.old("a.log"), self.old("b.log")
        out = self.file()
        self.approve(out)
        real = os.lstat

        def lstat(path, *a, **kw):
            if str(path).endswith("a.log"):
                raise FileNotFoundError(path)
            return real(path, *a, **kw)
        with mock.patch("room.prune_rules.os.lstat", lstat):
            self.r.tick()
        self.assertNotIn("FAILED", self.sent[-1][0])
        self.assertFalse(kept.exists())
        self.assertTrue(gone.exists())


class RealGit(unittest.TestCase):
    """F1 lookup and F9b: the real `git ls-files` seam, in a throwaway repo."""

    def test_lookup_ignores_the_callers_case_and_treats_glob_characters_literally(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            for folder in ("Logs", "a[1]", "ab"):
                (repo / folder).mkdir()
                (repo / folder / "x.log").write_text("x")
            git = ["git", "-C", str(repo)]
            subprocess.run(git + ["init", "-q"], check=True)
            subprocess.run(git + ["add", "."], check=True)
            r = prune_rules.Rules(Store(), None, ARC, None, ROOM, path=repo / "r.json", project=repo)
            self.assertEqual(r._tracked("logs"), {"Logs/x.log"})
            self.assertEqual(r._tracked("a[1]"), {"a[1]/x.log"})          # a glob reading would answer ab/x.log, or nothing


class Callbacks(Base):
    """The phone path through the real Telegram poller: an r: tap approves a rule, a later deny tap revokes it, and the due rule runs from the poll's sweep."""

    def setUp(self):
        super().setUp()
        from room import registry, telegram
        patch = mock.patch.object(registry, "PATH", self.tmp / "rooms.json")
        patch.start()
        self.addCleanup(patch.stop)
        self.t = telegram.Telegram(self.store, self.log, ARC, lambda: ["oc"], path=self.tmp / "telegram.json", api=lambda *a: [],
                                   now=lambda: 1.0, shared=self.tmp / "spool", rooms=lambda: [ROOM], legacy=lambda: {})
        self.t.rules = self.r
        self.addCleanup(self.t._release)
        (self.tmp / "telegram.json").write_text(json.dumps({"token": "123456789:AAEhBP0av28AAAAAAAAAAAAAAAAAAAAAAAA", "user_id": 42}),
                                                encoding="utf-8")

    def tap(self, n, data):
        cb = {"update_id": n, "callback_query": {"id": "c", "data": data, "from": {"id": 42},
                                                 "message": {"chat": {"id": 42, "type": "private"}}}}
        self.assertEqual(self.t._handle(self.t._reload(), cb), 1)
        self.t._drain()

    def test_approve_runs_on_the_poll_and_a_deny_tap_revokes(self):
        self.old("a.log")
        out = self.file()
        self.tap(1, f"r:{ROOM}:{out['id']}:a")
        self.t._sweep()                                                   # the poll's pass runs the due rule
        self.assertFalse((self.logs / "a.log").exists())
        self.old("b.log")
        self.clock[0] += 25 * 3600
        self.tap(2, f"r:{ROOM}:{out['id']}:d")                           # Revoke on the receipt's button
        self.t._sweep()
        self.assertTrue((self.logs / "b.log").exists())
        self.assertIn("REVOKED", " ".join(text for text, _ in self.sent))


if __name__ == "__main__":
    unittest.main()
