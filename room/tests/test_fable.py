"""oc#186, oc#188: QCA decides the Fable queue with the `fable` tool and the room carries it out headless (room/fable.py,
room/reviewer.py). A fake `run` stands in for the model call; run_in_job is tested on its own with a python child. The
live claude-hooks ledger is never read or written here.

    python -m unittest room.tests.test_fable
"""
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from room import changelog, config, db, fable, ledger, mcp, registry, reviewer, roomconfig, shim
from room.store import Store
from room.tests.registry_fixture import HISTORIC_TSAR, isolated_registry

ARC = "HARNESS_tsar"
REVIEW = "One real finding.\n\n```findings\nF1 | 2 | a real finding\n```\n\n    -- Frank the Fable Flibbertygibbiter"
CLAUDE = ["claude", "-p", "--model", "fable", "--safe-mode", "--tools", "Read,Grep,Glob", "--strict-mcp-config",
          "--no-session-persistence", "--restricted", "--permission-prompts", "none"]


def sha_of(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


class Base(unittest.TestCase):
    MARK = True

    def setUp(self):
        isolated_registry(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.state = self.dir / "_state.json"
        self.state.write_text("{}", encoding="utf-8")
        self.reviews = self.dir / "reviews"
        self.src = self.dir / "src" / "a.py"
        self.src.parent.mkdir()
        self.src.write_bytes(b"print('a')\n")
        self.addCleanup(patch.stopall)
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "qca": roomconfig.Chair("codex", roles=("QCA",), arc=ARC),
            "oc": roomconfig.Chair("claude", roles=("OC",), arc=ARC),
            "cc6": roomconfig.Chair("claude", roles=("ENG",), arc=ARC)})))
        self.store = Store()
        self.log = db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)
        self.calls, self.answers = [], []
        self.room.fable = fable.Fable(self.room, run=self.fake, reviews_dir=self.reviews, legacy_state=self.state, arc=ARC)
        if self.MARK:
            self.mark(self.src, "cc6")

    def fake(self, argv, timeout, data=b"", cwd=None):
        """The model call: records what it was sent and answers from self.answers, else with REVIEW."""
        self.calls.append({"argv": argv, "timeout": timeout, "prompt": data.decode("utf-8"), "cwd": cwd})
        return self.answers.pop(0) if self.answers else (0, REVIEW, "")

    def mark(self, path, author=None):
        """A fable_due event for one path at its disk bytes, as mark() records it."""
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="fable due",
                  meta={"event": fable.DUE, "old": "a", "head": "b",
                        "paths": [{"path": str(path), "sha": sha_of(path), "author": author}]})

    def sha(self):
        return sha_of(self.src)

    def call(self, chair="qca", **a):
        return self.room.call(chair, "fable", a)

    def refused(self, word, chair="qca", **a):
        with self.assertRaises(mcp.ToolError) as cm:
            self.call(chair, **a)
        self.assertIn(word, str(cm.exception))

    def outcomes(self):
        return [e for e in self.store.bucket(("event", fable.EVENT)) if e["meta"]["op"] == "outcome"]

    def carried(self, op="approve", **a):
        """Decide, then carry the one queued decision out on this thread. -> the outcome event."""
        self.call(op=op, path=str(self.src), sha=self.sha(), **a)
        if op == "approve":
            self.room.fable.carry(self.room.fable.work.get_nowait())
        (out,) = self.outcomes()
        return out

    def listed(self):
        return [r["path"] for r in self.call(op="list")["due"]]


class Decide(Base):
    def test_list_shows_the_due_path_with_its_sha_author_and_open_decision(self):
        (row,) = self.call(op="list")["due"]
        self.assertEqual((row["path"], row["sha"], row["seat"], row["decided"]), (str(self.src), self.sha(), "cc6", None))
        ev = self.call(op="approve", path=str(self.src), sha=self.sha())
        self.assertEqual(self.call(op="list")["due"][0]["decided"], ev["id"])

    def test_only_a_qc_holder_decides(self):
        self.refused("only a QCA holder", chair="cc6", op="list")

    def test_a_decision_names_due_bytes_and_one_open_decision_per_path(self):
        self.refused("not due", op="approve", path=str(self.dir / "other.py"), sha=self.sha())
        self.refused("list again", op="approve", path=str(self.src), sha="0" * 64)
        self.refused("needs a reason", op="decline", path=str(self.src), sha=self.sha())
        self.refused("belongs to decline", op="approve", path=str(self.src), sha=self.sha(), reason="x")
        self.call(op="approve", path=str(self.src), sha=self.sha())
        self.refused("already decided", op="decline", path=str(self.src), sha=self.sha(), reason="docs only")

    def test_focus_is_one_short_line_on_an_approval_only(self):
        self.refused("focus is one line", op="decline", path=str(self.src), sha=self.sha(), reason="x", focus="races")
        self.refused("focus is one line", op="approve", path=str(self.src), sha=self.sha(), focus="x" * 301)
        self.refused("focus is one line", op="approve", path=str(self.src), sha=self.sha(), focus="a\nb")
        self.call(op="approve", path=str(self.src), sha=self.sha(), focus="x" * 300)

    def test_the_hook_queue_is_never_read(self):
        """oc#188: the due set is the room's marks; a path only the hook queued is not listed."""
        other = self.dir / "src" / "b.py"
        other.write_bytes(b"b = 1\n")
        (self.dir / "_queue.jsonl").write_text(json.dumps({"path": str(other), "arc": ARC}) + "\n", encoding="utf-8")
        with patch.object(config, "REVIEWS_DIR", self.dir):
            self.assertEqual(self.listed(), [str(self.src)])

    def test_restore_hands_back_only_decisions_with_no_outcome(self):
        self.carried()
        self.src.write_bytes(b"new bytes\n")
        self.mark(self.src, "cc6")
        self.call(op="approve", path=str(self.src), sha=self.sha())
        self.room.fable.work = fable.queue.Queue()
        self.room.fable.restore()
        (ev,) = [self.room.fable.work.get_nowait()]
        self.assertEqual((ev["meta"]["sha"], self.room.fable.work.empty()), (self.sha(), True))


class Carry(Base):
    def test_an_approval_reviews_the_bytes_on_stdin_and_says_the_review_to_qca_and_the_author(self):
        out = self.carried()
        (call,) = self.calls
        self.assertEqual(call["argv"], CLAUDE)
        self.assertIn("adversarially", call["prompt"])
        self.assertIn(f"--- SOURCE FILE: {os.path.abspath(self.src)} ---\nprint('a')\n", call["prompt"])
        self.assertEqual((out["meta"]["status"], out["meta"]["model"], out["to"], out["kind"]),
                         ("reviewed", "fable", ["qca", "cc6"], "say"))
        self.assertIn("F1 | 2 | a real finding", out["body"])
        review = pathlib.Path(out["meta"]["review"])
        self.assertEqual(review, self.reviews / reviewer.name_for(str(self.src), self.sha()))
        header = review.read_text(encoding="utf-8")
        self.assertIn(f"reviewed_sha256: {self.sha()}\n", header)
        self.assertRegex(header, r"\nreviewed_at: '\d{4}-\d\d-\d\dT\d\d:\d\d[+-]\d\d:\d\d'\n")      # P49-23: the machine's zone, as an offset, not a fixed ET
        self.assertNotIn("reviewed_at_et", header)
        self.assertNotIn(str(self.src), self.listed(), "a review of these bytes discharges them")

    def no_git(self):
        """No .git anywhere above a file (the temp dir may sit under a repo on another box): only .git probes miss."""
        real = os.path.exists
        return patch.object(os.path, "exists", lambda p: False if os.path.basename(p) == ".git" else real(p))

    def test_a_worktree_file_is_reviewed_from_its_own_worktree_not_main_or_the_daemons_cwd(self):
        """P11-28: the model is started in the nearest .git holder (a worktree's pointer FILE counts, and is not followed to
        main), and the prompt carries the file's full path."""
        main, wt = self.dir / "main", self.dir / "main_wt" / "p11"
        (main / ".git" / "worktrees" / "p11").mkdir(parents=True)
        (wt / "room").mkdir(parents=True)
        (wt / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'p11'}\n", encoding="utf-8")
        src = wt / "room" / "b.py"
        src.write_bytes(b"print('b')\n")
        self.mark(src, "cc6")
        self.call(op="approve", path=str(src), sha=sha_of(src))
        self.room.fable.carry(self.room.fable.work.get_nowait())
        (call,) = self.calls
        self.assertEqual(call["cwd"], str(wt))
        self.assertNotEqual(call["cwd"], str(main))
        self.assertIn(f"--- SOURCE FILE: {src} ---\n", call["prompt"])
        self.assertIn(f"Your working directory is {wt}.", call["prompt"])

    def test_a_file_under_a_git_directory_root_and_one_under_none(self):
        root = self.dir / "repo"
        (root / ".git").mkdir(parents=True)
        (root / "a" / "b").mkdir(parents=True)
        self.assertEqual(reviewer.work_root(root / "a" / "b" / "x.py"), (str(root), True))
        with self.no_git():
            self.assertEqual(reviewer.work_root(self.src), (str(self.src.parent), False))
        self.assertEqual(reviewer.call_model.__defaults__[-1], None, "cwd defaults to the old behavior")

    def test_no_git_root_is_named_in_the_prompt_and_the_run_starts_in_the_files_folder(self):
        with self.no_git():
            self.carried()
        (call,) = self.calls
        self.assertEqual(call["cwd"], str(self.src.parent))
        self.assertIn(f"No git root holds this file, so your working directory is its folder, {self.src.parent}.",
                      call["prompt"])

    def test_focus_reaches_the_prompt_the_review_and_the_outcome(self):
        out = self.carried(focus="the job's timeout path")
        self.assertIn("look especially at: the job's timeout path\n", self.calls[0]["prompt"])
        self.assertIn("focus: 'the job''s timeout path'\n", pathlib.Path(out["meta"]["review"]).read_text(encoding="utf-8"))
        self.assertIn("Focus: the job's timeout path", out["body"])

    def test_an_answer_with_no_findings_index_is_failed_and_nothing_is_written(self):
        """room:139631: a model turn that ended early is not a review."""
        self.answers = [(0, "I'll check three things first.", "")]
        out = self.carried()
        self.assertEqual((out["meta"]["status"], out["to"]), ("failed", ["qca", "oc"]))
        self.assertIn("no findings index", out["body"])
        self.assertNotIn("review", out["meta"])
        self.assertFalse(self.reviews.exists())
        self.assertIn(str(self.src), self.listed(), "a failure discharges nothing")

    def test_read_serves_the_whole_review_of_the_credited_bytes(self):
        """oc room:141433: QCA rules from the prose, not only the index."""
        out = self.carried()
        res = self.call(op="read", path=str(self.src), sha=self.sha())
        self.assertEqual((res["review"], "cut" in res), (out["meta"]["review"], False))
        self.assertIn("One real finding.", res["text"])
        with patch.object(reviewer, "READ_BYTES", 40):
            self.assertIn("cut", self.call(op="read", path=str(self.src), sha=self.sha()))
        self.refused("no review", op="read", path=str(self.src), sha="0" * 64)
        review = pathlib.Path(out["meta"]["review"])
        review.write_text(review.read_text(encoding="utf-8").replace(self.sha(), "1" * 64), encoding="utf-8")
        self.refused("doesn't name the bytes", op="read", path=str(self.src), sha=self.sha())

    def test_the_fallback_model_runs_only_after_a_budget_wall(self):
        self.answers = [(1, "", "Credit balance is too low"), (0, REVIEW, "")]
        out = self.carried()
        self.assertEqual([c["argv"][3] for c in self.calls], ["fable", "opus"])
        self.assertEqual(self.calls[1]["argv"], CLAUDE[:3] + ["opus"] + CLAUDE[4:], "the fallback is fenced the same (orch#108)")
        self.assertEqual((out["meta"]["status"], out["meta"]["model"]), ("reviewed", "opus"))

    def test_any_other_failure_stops_without_spending_the_fallback(self):
        self.answers = [(1, "", "")]
        out = self.carried()
        self.assertEqual((len(self.calls), out["meta"]["status"]), (1, "failed"))
        self.assertIn("rc=1", out["body"])

    def test_a_cli_that_does_not_know_the_fence_fails_closed_with_no_second_attempt(self):
        """orch#108: an unknown option is not a quota wall, so no other attempt, fenced or not, follows it."""
        self.answers = [(1, "", "error: unknown option '--restricted'")]
        out = self.carried()
        self.assertEqual((len(self.calls), out["meta"]["status"]), (1, "failed"))
        self.assertEqual(self.calls[0]["argv"], CLAUDE)

    def test_a_file_over_the_body_limit_is_failed_with_no_call(self):
        with patch.object(reviewer, "BODY_MAX", 5):
            out = self.carried()
        self.assertEqual((out["meta"]["status"], self.calls), ("failed", []))

    def test_a_review_already_on_file_for_the_bytes_is_credited_with_no_call(self):
        """A restart between the review and its outcome event never pays twice."""
        self.reviews.mkdir()
        (self.reviews / reviewer.name_for(str(self.src), self.sha())).write_text(
            f"---\nreviewed_sha256: {self.sha()}\n---\n\n{REVIEW}\n", encoding="utf-8")
        out = self.carried()
        self.assertEqual((out["meta"]["status"], self.calls), ("reviewed", []))
        self.assertIn("already on file", out["body"])

    def test_a_decline_is_recorded_at_once_with_no_run(self):
        res = self.call(op="decline", path=str(self.src), sha=self.sha(), reason="-docs only, no code")
        (out,) = self.outcomes()
        self.assertEqual((res["state"], out["meta"]["status"], out["to"], self.calls), ("declined", "declined", ["qca"], []))
        self.assertTrue(self.room.fable.work.empty())
        self.assertEqual(self.listed(), [])

    def test_bytes_moved_before_the_run_are_stale_and_nothing_runs(self):
        self.call(op="approve", path=str(self.src), sha=self.sha())
        self.src.write_bytes(b"edited after the decision\n")
        self.room.fable.carry(self.room.fable.work.get_nowait())
        (out,) = self.outcomes()
        self.assertEqual((out["meta"]["status"], self.calls), ("stale", []))

    def test_a_run_past_the_ceiling_is_failed(self):
        with patch.object(self.room.fable, "run", side_effect=subprocess.TimeoutExpired("claude", 3)):
            out = self.carried()
        self.assertEqual(out["meta"]["status"], "failed")
        self.assertIn("ceiling", out["body"])

    def test_an_outcome_that_cannot_be_recorded_stays_shown_past_a_later_success_and_the_worker_lives_on(self):
        """Fable F2 on e6d8f82b (cxqc room:140482): an escape from carry used to end the only worker thread. The stranded
        decision stays open, so a later success must not clear its error (cxqc room:140772)."""
        self.call(op="approve", path=str(self.src), sha=self.sha())
        first = self.room.fable.work.get_nowait()
        with patch.object(self.room.fable, "_outcome", side_effect=RuntimeError("the log is locked")):
            self.room.fable._step(first)
        other = self.dir / "src" / "b.py"
        other.write_bytes(b"print('b')\n")
        self.mark(other)
        self.call(op="approve", path=str(other), sha=sha_of(other))
        self.room.fable._step(self.room.fable.work.get_nowait())
        self.assertEqual([e["meta"]["path"] for e in self.outcomes()], [str(other)], "the worker carried the next decision")
        detail = self.store.errors[fable.EVENT]["detail"]
        self.assertIn(first["id"], detail)
        self.assertIn("the log is locked", detail)
        self.assertEqual([e["id"] for e in self.room.fable.open_decisions()], [first["id"]])


class Wall(unittest.TestCase):
    """cc1#9 (REV room:201372): only an explicit wall phrase spends the fallback model. The phrases are candidates, none captured."""
    def test_a_wall_phrase_is_a_wall_in_either_stream(self):
        for text in ("Credit balance is too low", "You're out of extra usage", "Claude usage limit reached", "rate_limit_error",
                     "Rate limit exceeded", "exceeded your current quota", "Quota exceeded", "insufficient credits",
                     "overloaded_error", "The API is overloaded", "HTTP 429", "error: 429 Too Many Requests"):
            with self.subTest(text=text):
                self.assertTrue(reviewer._budget_wall(text))

    def test_an_ordinary_failure_that_names_a_wall_word_is_not_a_wall(self):
        for text in ("insufficient permissions", "balance.py:429: KeyError", "credit_card.py failed", "quota.py not found",
                     "Traceback in rate_limiter.py", "1429 files", "", None):
            with self.subTest(text=text):
                self.assertFalse(reviewer._budget_wall(text))


class Fence(unittest.TestCase):
    """REV room:141423: only a complete findings fence credits a review."""
    def test_a_complete_fence_is_the_last_one_with_only_rows_in_it(self):
        self.assertEqual(reviewer.fence(REVIEW), "```findings\nF1 | 2 | a real finding\n```")
        self.assertEqual(reviewer.fence("nothing found\n```findings\n```\n"), "```findings\n```")
        self.assertEqual(reviewer.fence("```findings\nF1 | 1 | old\n```\nthen\n```findings\nF1 | 3 | new\n```"),
                         "```findings\nF1 | 3 | new\n```")

    def test_an_open_unrelated_or_prose_fence_credits_nothing(self):
        for text in ("```findings\nF1 | 2 | never closed\n", "```findingsx\nF1 | 2 | c\n```",
                     "```findings\nI'll check three things first.\n```", "```python\nx = 1\n```", "no fence"):
            self.assertIsNone(reviewer.fence(text), text)

    def test_an_unknown_severity_or_a_repeated_id_credits_nothing(self):
        """A6, outside review 10-2: the index is machine-read, so its severity is a digit and an id is one finding. 4-6 stay
        legal: saved reviews carry them (1,663 rows)."""
        for rows in ("F1 | banana | claim", "F1 | 7 | claim", "F1 | 0 | claim", "F1 | | claim", "F1 | 2 | one\nF1 | 3 | two"):
            with self.subTest(rows=rows):
                self.assertIsNone(reviewer.fence(f"prose\n```findings\n{rows}\n```"))
        both = "```findings\nF1 | 6 | a\nF2 | 1 | b\n```"
        self.assertEqual(reviewer.fence(both), both)

    def test_an_index_over_the_budget_keeps_whole_rows_and_closes_its_fence(self):
        """QCA F5 (room:144239): room:139371, 139673 and 140416 posted a byte-cut index with its fence left open."""
        rows = [f"F{n} | 3 | " + "x" * 120 for n in range(1, 11)]
        got = reviewer.fence("\n".join(["```findings", *rows, "```"]))
        block, note = got.rsplit("\n", 1)
        self.assertLessEqual(len(block.encode("utf-8")), reviewer.FINDINGS_BYTES)
        self.assertTrue(block.endswith("\n```"), block[-40:])
        kept = block.splitlines()[1:-1]
        self.assertEqual(kept, rows[:len(kept)])                    # whole rows, in order
        self.assertEqual(note, f"[cut to {len(kept)} of 10 findings at {reviewer.FINDINGS_BYTES} bytes]")

    def test_one_row_over_the_budget_is_kept_with_its_claim_cut_not_dropped(self):
        """cc1#10: a fence with zero rows reads as 'no findings', so a single long finding must survive, whole fence closed."""
        for claim in ("x" * 3000, "é" * 1500):
            with self.subTest(claim=claim[:2]):
                got = reviewer.fence(f"```findings\nF1 | 1 | {claim}\n```")
                block, note = got.rsplit("\n", 1)
                self.assertLessEqual(len(block.encode("utf-8")), reviewer.FINDINGS_BYTES)
                lines = block.splitlines()
                self.assertEqual((len(lines), lines[0], lines[-1]), (3, "```findings", "```"))
                self.assertTrue(lines[1].startswith("F1 | 1 | ") and lines[1].endswith("…"), lines[1][-10:])
                self.assertEqual(note, f"[cut to 1 of 1 findings at {reviewer.FINDINGS_BYTES} bytes]")


class Job(unittest.TestCase):
    """run_in_job: the child starts suspended, runs only once it is in the job, and the job ends with the run."""
    def test_stdin_reaches_the_child_and_its_output_comes_back(self):
        rc, out, err = fable.run_in_job([sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read().upper())"],
                                        30, b"abc")
        self.assertEqual((rc, out, err), (0, "ABC", ""))

    def test_the_child_starts_in_the_cwd_it_is_given_and_otherwise_in_the_daemons(self):
        with tempfile.TemporaryDirectory() as d:
            rc, out, _ = fable.run_in_job([sys.executable, "-c", "import os; print(os.getcwd())"], 30, cwd=d)
            self.assertEqual(os.path.normcase(os.path.realpath(out.strip())), os.path.normcase(os.path.realpath(d)))
        rc, out, _ = fable.run_in_job([sys.executable, "-c", "import os; print(os.getcwd())"], 30)
        self.assertEqual(os.path.normcase(os.path.realpath(out.strip())), os.path.normcase(os.path.realpath(os.getcwd())))

    def test_the_model_env_keeps_only_the_allowed_names_case_insensitively_and_never_adds_one(self):
        self.assertEqual(len(fable.ENV_ALLOW), 16)
        got = fable.model_env({"SystemRoot": "C:\\W", "Path": "p", "CLAUDE_CODE_OAUTH_TOKEN": "t", "ANTHROPIC_API_KEY": "k",
                               "ROOM_TOKEN": "r", "HOME": "h"})
        self.assertEqual(got, {"SystemRoot": "C:\\W", "Path": "p"}, "absent names are not synthesized; HOME is not kept")

    def test_the_child_sees_only_the_allowed_environment(self):
        """orch#108: the Popen env itself, read back from a real child, not the helper's return value."""
        extra = {"CLAUDE_CODE_OAUTH_TOKEN": "t", "ANTHROPIC_API_KEY": "k", "ROOM_TOKEN": "r", "ORCH108_PROBE": "x"}
        with patch.dict(os.environ, extra):
            rc, out, err = fable.run_in_job([sys.executable, "-c", "import json, os; print(json.dumps(sorted(os.environ)))"], 30)
        self.assertEqual(rc, 0, err)
        names = {n.upper() for n in json.loads(out)}
        # macOS's CoreFoundation adds these two to every child whatever env it was given.
        self.assertLessEqual(names, set(fable.ENV_ALLOW) | {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"})
        self.assertIn("SYSTEMROOT" if os.name == "nt" else "PATH", names,
                      "positive control: an allowed name present in the daemon reaches the child")
        self.assertFalse(names & {n.upper() for n in extra})

    def test_a_timeout_stops_the_child_and_what_it_started(self):
        """The grandchild holds the pipes, as a model call's own children can (cxqc room:138831)."""
        with tempfile.TemporaryDirectory() as d:
            pidfile = os.path.join(d, "child.pid")
            script = (f"import subprocess, sys, time; c = subprocess.Popen([sys.executable, '-c', 'import time; "
                      f"time.sleep(30)']); open({pidfile!r}, 'w').write(str(c.pid)); time.sleep(60)")
            t0 = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                fable.run_in_job([sys.executable, "-c", script], 3)
            self.assertLess(time.monotonic() - t0, 15, "the ceiling held with a grandchild on the pipes")
            pid = int(pathlib.Path(pidfile).read_text())
            deadline = time.time() + 5
            while shim.alive(pid) and time.time() < deadline:
                time.sleep(0.1)
            self.assertFalse(shim.alive(pid), "the job took the grandchild down with it")


class Import(Base):
    """oc#188, REV room:140370: the hook ledger is read once, read-only, for outcomes that discharge a due row's bytes."""
    def entry(self, **e):
        self.state.write_text(json.dumps({os.path.normcase(os.path.abspath(self.src)): e}), encoding="utf-8")

    def legacy_review(self, fenced=True):
        p = self.dir / "legacy.md"
        p.write_text("# review\n\n" + ("```findings\n```\n" if fenced else "no index\n"), encoding="utf-8")
        return str(p)

    def test_a_fenced_review_at_the_marked_bytes_is_imported_once(self):
        self.entry(sha=self.sha(), decision="reviewed", review=self.legacy_review())
        before = self.state.stat().st_mtime_ns
        ev = self.room.fable.import_legacy()
        self.assertEqual(ev["meta"]["paths"], [{"path": str(self.src), "sha": self.sha(), "status": "reviewed",
                                                "review": str(self.dir / "legacy.md")}])
        self.assertEqual(self.listed(), [])
        self.assertIsNone(self.room.fable.import_legacy(), "it runs once per arc")
        self.assertEqual(self.state.stat().st_mtime_ns, before, "the ledger is never written")

    def test_a_review_with_no_findings_index_is_not_imported(self):
        self.entry(sha=self.sha(), decision="reviewed", review=self.legacy_review(fenced=False))
        self.assertEqual(self.room.fable.import_legacy()["meta"]["paths"], [])
        self.assertEqual(self.listed(), [str(self.src)])

    def test_a_decline_imports_only_at_the_marked_bytes(self):
        self.entry(sha="0" * 64, decision="declined")
        self.assertEqual(self.room.fable.import_legacy()["meta"]["paths"], [])
        self.assertEqual(self.listed(), [str(self.src)])

    def test_an_unreadable_ledger_records_nothing_and_the_next_boot_tries_again(self):
        self.state.write_text("{not json", encoding="utf-8")
        self.assertIsNone(self.room.fable.import_legacy())
        self.assertIn("runs again at the next boot", self.store.errors[fable.EVENT]["detail"])
        self.entry(sha=self.sha(), decision="declined")
        self.room.fable.restore()
        self.assertEqual(self.listed(), [])


class DueSet(Base):
    """oc#189: the room marks the code each observed move of main changed as due for QCA."""
    MARK = False

    def setUp(self):
        super().setUp()
        self.repo = self.dir / "repo"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        self.base = self.commit({"room/x.py": b"x = 0\n"}, "base")
        patch.object(fable, "DUE_BASE", self.base).start()
        self.room.fable = fable.Fable(self.room, run=self.fake, reviews_dir=self.reviews, legacy_state=self.state,
                                      repo=self.repo, arc=ARC)

    def git(self, *args):
        done = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def commit(self, files, subject):
        for rel, data in files.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_bytes(data)
        self.git("add", "-A")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def rendered(self, old, head):
        """The changelog Watch's record of one observed move of main, as changelog.pass_ writes it."""
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="changelog rendered",
                  meta={"event": changelog.RENDERED, "old": old, "head": head})

    def full(self, rel):
        return os.path.normpath(os.path.join(self.repo, rel))

    def due(self):
        """The listed rows in this repo: {repo-relative path: (sha, seat)}."""
        rows = [r for r in self.call(op="list")["due"] if r["path"].startswith(str(self.repo))]
        return {os.path.relpath(r["path"], self.repo).replace("\\", "/"): (r["sha"], r["seat"]) for r in rows}

    def disk(self, rel):
        return hashlib.sha256((self.repo / rel).read_bytes()).hexdigest()

    def test_a_repo_without_the_due_base_gets_a_baseline_mark_and_no_error(self):
        """oc#269: a second project's repo has no tsar DUE_BASE. Its first mark is a forward-only baseline at the head."""
        with patch.object(fable, "DUE_BASE", "a4d40f1bdc26d6f3fe6436c43c7795a3241aa26b"):
            h1 = self.commit({"room/x.py": b"x = 1\n"}, "h1")
            self.rendered(self.base, h1)
            ev = self.room.fable.mark()
            self.assertEqual((ev["meta"]["old"], ev["meta"]["head"], ev["meta"]["paths"]), (h1, h1, []))
            self.assertIn("baseline, forward only", ev["body"])
            self.assertIsNone(self.room.fable.mark())                 # a repeat at the same head leaves it alone
            h2 = self.commit({"room/x.py": b"x = 2\n"}, "h2")
            self.rendered(h1, h2)
            self.assertEqual(self.room.fable.mark()["meta"]["old"], h1)    # the next move uses it as old

    def test_a_move_marks_its_code_once_and_leaves_canon_markdown_binary_and_generated_out(self):
        head = self.commit({"room/x.py": b"x = 1\n", "room/tests/test_x.py": b"import x\n", "canon/phases.json": b"{}\n",
                            "notes.md": b"# n\n", "logo.png": b"\x89PNG\x00\x01", ".canon-manifest.json": b"{}\n"}, "move")
        self.rendered(self.base, head)
        ev = self.room.fable.mark()
        self.assertEqual((ev["meta"]["old"], ev["meta"]["head"]), (self.base, head))
        self.assertEqual(self.due(), {"room/x.py": (self.disk("room/x.py"), None),
                                      "room/tests/test_x.py": (self.disk("room/tests/test_x.py"), None)})
        self.assertIsNone(self.room.fable.mark())
        self.assertEqual(len(self.store.bucket(("event", fable.DUE))), 1)

    def test_an_older_move_records_nothing_while_main_is_past_it_then_the_current_head_takes_the_whole_range(self):
        """REV room:139612, the red control oc named (room:139627): disk holds h2's bytes, so h1 gets no mark."""
        h1 = self.commit({"room/x.py": b"x = 1\n", "room/a.py": b"a = 1\n"}, "h1")
        h2 = self.commit({"room/x.py": b"x = 2\n"}, "h2")
        self.rendered(self.base, h1)
        self.assertIsNone(self.room.fable.mark())
        self.assertEqual(self.store.bucket(("event", fable.DUE)), ())
        self.rendered(h1, h2)
        ev = self.room.fable.mark()
        self.assertEqual((ev["meta"]["old"], ev["meta"]["head"]), (self.base, h2))
        self.assertEqual({p["path"]: p["sha"] for p in ev["meta"]["paths"]},
                         {self.full("room/x.py"): self.disk("room/x.py"), self.full("room/a.py"): self.disk("room/a.py")})

    def test_an_outcome_at_the_marked_bytes_discharges_and_a_newer_move_reopens(self):
        h1 = self.commit({"room/x.py": b"x = 1\n"}, "h1")
        self.rendered(self.base, h1)
        self.room.fable.mark()
        self.call(op="decline", path=self.full("room/x.py"), sha=self.disk("room/x.py"), reason="a constant")
        self.assertEqual(self.due(), {})
        h2 = self.commit({"room/x.py": b"x = 2\n"}, "h2")
        self.rendered(h1, h2)
        self.room.fable.mark()
        self.assertEqual(self.due(), {"room/x.py": (self.disk("room/x.py"), None)})
        (self.repo / "room" / "x.py").write_bytes(b"x = 3, not landed\n")
        self.assertEqual(self.due(), {}, "a mark is due only while disk holds the bytes it marked")

    def test_the_author_is_the_chair_whose_landed_change_row_names_the_path(self):
        h1 = self.commit({"room/x.py": b"x = 1\n", "room/y.py": b"y = 1\n"}, "h1")
        landed = ledger.record_change(self.log, self.store, "cc9", 1, ARC, ["ENG"], {
            "line": "x", "key": "oc#1", "files": [r"C:\projects\sample\tsar\_scratch\wt\cc9_x\room\x.py"]})
        ledger.record_change(self.log, self.store, "cc7", 1, ARC, ["ENG"], {"line": "y", "key": "", "files": ["room/y.py"]})
        ledger.land(self.log, self.store, "dsk", ARC, h1[:7], [landed["id"]])
        self.rendered(self.base, h1)
        self.room.fable.mark()
        self.assertEqual({k: v[1] for k, v in self.due().items()}, {"room/x.py": "cc9", "room/y.py": None})
        ev = self.call(op="approve", path=self.full("room/x.py"), sha=self.disk("room/x.py"))
        (decision,) = [e for e in self.store.bucket(("event", fable.EVENT)) if e["id"] == ev["id"]]
        self.assertEqual(decision["meta"]["author"], "cc9")

    def test_a_peer_queues_only_what_its_landed_rows_name_and_the_owner_keeps_every_code_path(self):
        root = self.dir
        registry_path = root / "rooms.json"
        registry_path.write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(HISTORIC_TSAR)}}), encoding="utf-8")
        repo = self.repo.resolve()
        with patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local")}):
            for arc in ("owner_arc", "peer_arc"):
                registry.create(f"Room {arc}", str(repo), arc=arc, path=registry_path)
        h1 = self.commit({"room/x.py": b"x = 1\n", "room/y.py": b"y = 1\n"}, "h1")
        named = ledger.record_change(self.log, self.store, "cc9", 1, "peer_arc", ["ENG"], {"line": "x", "key": "", "files": ["room/x.py"]})
        ledger.land(self.log, self.store, "dsk", "peer_arc", h1[:7], [named["id"]])         # the filter reads the row's files, not its author
        for arc in ("owner_arc", "peer_arc"):
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=arc, body="changelog rendered",
                      meta={"event": changelog.RENDERED, "old": self.base, "head": h1})
        got = {}
        with patch.object(registry, "PATH", registry_path):
            for arc in ("owner_arc", "peer_arc"):
                ev = fable.Fable(self.room, run=self.fake, reviews_dir=self.reviews, legacy_state=self.state,
                                 repo=repo, arc=arc).mark()
                got[arc] = sorted(os.path.relpath(p["path"], repo).replace("\\", "/") for p in ev["meta"]["paths"])
        self.assertEqual(got, {"owner_arc": ["room/x.py", "room/y.py"], "peer_arc": ["room/x.py"]})

    def amend(self, files, subject):
        for rel, data in files.items():
            (self.repo / rel).write_bytes(data)
        self.git("add", "-A")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--amend", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def test_a_mark_after_main_was_amended_starts_at_the_merge_base_and_says_so(self):
        """oc#293: the last mark's head left main (a fresh commit amended), so the mark must not stick on it."""
        h1 = self.commit({"room/x.py": b"x = 1\n"}, "h1")
        self.rendered(self.base, h1)
        self.room.fable.mark()
        h1b = self.amend({"room/x.py": b"x = 2\n", "room/z.py": b"z = 1\n"}, "h1, amended")
        self.rendered(h1, h1b)
        ev = self.room.fable.mark()
        self.assertEqual((ev["meta"]["old"], ev["meta"]["base"], ev["meta"]["head"]), (h1, self.base, h1b))
        self.assertEqual({p["path"] for p in ev["meta"]["paths"]}, {self.full("room/x.py"), self.full("room/z.py")})
        self.assertIn("main was rewritten past the last mark", ev["body"])
        self.assertIsNone(self.room.fable.mark())                                           # one notice: the cursor moved

    def test_a_pure_rewind_marks_an_empty_window_and_moves_the_cursor(self):
        h1 = self.commit({"room/x.py": b"x = 1\n"}, "h1")
        self.rendered(self.base, h1)
        self.room.fable.mark()
        self.git("reset", "--hard", self.base)
        self.rendered(h1, self.base)
        ev = self.room.fable.mark()
        self.assertEqual((ev["meta"]["base"], ev["meta"]["head"], ev["meta"]["paths"]), (self.base, self.base, []))
        self.assertIsNone(self.room.fable.mark())

    def test_a_failure_in_the_shared_window_helper_is_not_swallowed(self):
        h1 = self.commit({"room/x.py": b"x = 1\n"}, "h1")
        self.rendered(self.base, h1)
        with patch.object(changelog, "window_base", side_effect=changelog.ChangelogError("git merge-base exited 128: bad", 128)):
            with self.assertRaises(changelog.ChangelogError):
                self.room.fable.mark()
        self.assertEqual(self.store.bucket(("event", fable.DUE)), ())


if __name__ == "__main__":
    unittest.main()
