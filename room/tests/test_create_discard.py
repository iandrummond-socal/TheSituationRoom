"""P46-12 Phase 1: discard a stuck or failed create (room/create_discard.py, the flow guards in room/create_flow.py, the route).

    python -m unittest room.tests.test_create_discard
"""
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import create_discard, create_flow, create_steps, push_step, registry, roomconfig, roster_seed, scaffold, switchboard_rooms, worktrees
from room.create_flow import StepError
from room.tests.test_switchboard_rooms import Base as RouteBase

IDLE = frozenset({"Ready", "Disabled", "Missing"})
CLEAN = {"room": {"id": "alpha"}, "credential": "revoked", "steward_link": {"room": "alpha", "state": "revoked", "left": []},
         "tasks": {"run": "removed", "helper": "removed"}, "note": "registration removed"}


TIP = "a" * 40
J1_WAIT = {"state": "waiting", "prompt": push_step.J1, "attempt": 1}      # P46-20: the push step at the owner's J1 wait on its first run, set by prepare: nothing was sent
J1_APPLY = {**J1_WAIT, "intent": {"owner": "octo", "repo": "proj", "tip": TIP},      # the same wait set by apply: the verdict cleared `applied` and kept the tip in the echo
            "echo": {"remote": "absent", "tip": TIP, "outcome": push_step.NO_CREDENTIAL, "status": None}}


class Refusal(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


class FakeLinks:
    def __init__(self):
        self.value = {"room": "alpha", "linked": True, "verifiers": {"steward": True, "room": True}, "presenters": {"steward": True, "room": True}}

    def state(self, room_id):
        return json.loads(json.dumps(self.value))


def tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(pathlib.Path(root).rglob("*")):
        digest.update(str(path.relative_to(root)).encode() + (path.read_bytes() if path.is_file() else b"<dir>"))
    return digest.hexdigest()


class Fix(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.store = create_flow.Store(self.root / "creates")
        self.project = self.root / "project"
        (self.project / "canon").mkdir(parents=True)
        (self.project / "canon" / "BOOT.md").write_text("create: stamp\n", encoding="utf-8")
        self.sources = self.root / "canon_sources.json"
        self.sources.write_text('{"alpha": {"root": "x"}}', encoding="utf-8")
        self.rows, self.calls, self.links = {}, [], FakeLinks()
        self.status = {"up": False, "occupied": False, "error": None, "task_state": "Ready"}
        self.answer, self.raises, self.before = json.loads(json.dumps(CLEAN)), None, None
        patcher = mock.patch.object(registry, "load", side_effect=lambda: {key: dict(value) for key, value in self.rows.items()})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.deps = create_discard.Deps(self.unregister, Refusal, lambda room_id: dict(self.status), IDLE, self.links, clock=lambda: 100.0)

    def unregister(self, room_id):
        self.calls.append(room_id)
        if self.before:
            self.before()                         # an effect that lands before the refusal, like the link revoke
        if self.raises:
            raise self.raises
        self.rows.pop(room_id, None)
        return self.answer

    def make(self, room=True, stamped=True, form=None, **steps):
        """A record on disk for a create that stopped. `room` registers the row `alpha` (stamped with this create_id when `stamped`)."""
        form = {"display_name": "Alpha", "project_dir": str(self.project), "scaffold": True, **(form or {})}
        record = create_flow.new_record(self.store, form, ["check", "scaffold", "git", "registry", "task", "guest", "remote", "push"])
        rows = {step["step"]: step for step in record["steps"]}
        rows["check"]["state"] = "done"
        rows["scaffold"].update(state="done", applied={"mode": "new", "group": "alpha", "canon_group": "added"})
        rows["registry"]["state"] = "failed"
        for name, fields in steps.items():
            rows[name].update(fields)
        if room:
            home = self.root / "homes" / "alpha"
            home.mkdir(parents=True, exist_ok=True)
            create_steps.write_stamp(home, record["create_id"] if stamped else "someone-elses")
            self.rows["alpha"] = {"id": "alpha", "room_home": str(home), "port": 8791, "project_dir": str(self.project)}
            record["room_id"] = "alpha"
        self.store.save(record)
        return record["create_id"]

    def run_discard(self, create_id):
        return create_discard.discard(self.store, create_id, self.deps)

    def refused(self, create_id, status, text):
        with self.assertRaises(StepError) as caught:
            self.run_discard(create_id)
        self.assertEqual(caught.exception.status, status)
        self.assertRegex(caught.exception.message, text)
        return caught.exception

    def nothing_done(self, create_id):
        self.assertEqual(self.calls, [])
        self.assertIsNone(create_discard.load_receipt(self.store, create_id))
        self.assertFalse(self.store.load(create_id).get("discarding"))


class Eligibility(Fix):
    def test_a_green_create_is_refused_and_nothing_moves(self):
        create_id = self.make()
        record = self.store.load(create_id)
        for step in record["steps"]:
            step["state"] = "done"
        record["steps"].append(create_flow._row("verify"))
        record["steps"][-1]["state"] = "done"
        self.store.save(record)
        self.refused(create_id, 409, "finished green")
        self.nothing_done(create_id)

    def test_a_push_waiting_on_a_tap_or_running_or_applied_but_not_final_is_refused(self):
        for fields in ({"state": "waiting", "prompt": "tap the push on your phone"}, {"state": "running"}, {"state": "failed", "applied": {"tip": "a" * 40}}):
            with self.subTest(fields=fields):
                create_id = self.make(push=fields)
                error = self.refused(create_id, 409, "push step")
                self.assertIn(f"is {fields['state']}", error.message)
                self.assertEqual("on a prompt (tap the push on your phone)" in error.message, bool(fields.get("prompt")))
                self.assertEqual("a push attempt is recorded" in error.message, "applied" in fields)
                self.assertNotIn("has been sent", error.message)
                self.nothing_done(create_id)
                self.rows.clear()

    def test_a_first_run_j1_wait_is_discarded_in_both_modes_and_never_says_a_commit_was_pushed(self):
        """P46-20 (orch 1044216): the J1 prompt on the push step's first run sent nothing, so it is not in flight."""
        for label, fields in (("prepare", J1_WAIT), ("apply", J1_APPLY)):
            with self.subTest(label):
                self.rows.clear()
                self.calls.clear()
                out = self.run_discard(self.make(push=fields))
                self.assertEqual((out["outcome"], self.calls), ("discarded", ["alpha"]))
                self.assertNotIn("pushed commit", " ".join(out["kept"]))

    def test_a_j1_wait_that_is_not_proved_first_run_and_nothing_sent_is_still_refused(self):
        cases = {"attempt 2": {**J1_WAIT, "attempt": 2}, "attempt 0": {**J1_WAIT, "attempt": 0},
                 "applied submitted": {**J1_WAIT, "applied": {"outcome": "submitted"}},
                 "echo submitted": {**J1_APPLY, "echo": {**J1_APPLY["echo"], "outcome": "submitted"}},
                 "echo ambiguous": {**J1_APPLY, "echo": {**J1_APPLY["echo"], "outcome": "ambiguous"}},
                 "J3 prompt": {**J1_WAIT, "prompt": push_step.PROMPT}, "J1 prompt but running": {**J1_WAIT, "state": "running"}}
        for label, fields in cases.items():
            with self.subTest(label):
                create_id = self.make(push=fields)
                self.refused(create_id, 409, "push step")
                self.nothing_done(create_id)
                self.rows.clear()

    def test_nothing_sent_is_one_exact_shape(self):
        for push in (dict(J1_WAIT), dict(J1_WAIT, applied=None), dict(J1_APPLY), dict(J1_WAIT, echo={"outcome": None})):
            self.assertIs(create_discard._nothing_sent(push), True, push)
        for push in ({}, dict(J1_WAIT, state="failed"), dict(J1_WAIT, prompt=None), dict(J1_WAIT, prompt="J1"), dict(J1_WAIT, attempt=2), dict(J1_WAIT, applied={}),
                     dict(J1_WAIT, echo={"outcome": "approval pending"})):
            self.assertIs(create_discard._nothing_sent(push), False, push)

    def test_a_remote_create_that_may_have_happened_is_refused(self):
        create_id = self.make(remote={"state": "failed", "applied": {"created": "unknown"}})
        self.refused(create_id, 409, "GitHub repo create may have happened")
        self.nothing_done(create_id)

    def test_a_row_that_is_not_provably_this_creates_is_refused_by_name(self):
        create_id = self.make(stamped=False)
        self.refused(create_id, 409, "not provably this create's")
        self.nothing_done(create_id)
        self.assertIn("alpha", self.rows)

    def test_the_foreign_row_refusal_offers_no_unregister_or_adopt_remedy(self):
        create_id = self.make(room=False)
        home = self.root / "homes" / "beta"
        home.mkdir(parents=True)
        create_steps.write_stamp(home, "someone-elses")
        self.rows["beta"] = {"id": "beta", "room_home": str(home), "port": 8792, "project_dir": str(self.project), "arc": "beta"}
        record = self.store.load(create_id)
        next(step for step in record["steps"] if step["step"] == "registry")["intent"] = {"kwargs": {"project_dir": str(self.project)}}
        self.store.save(record)
        error = self.refused(create_id, 409, "not provably this create's")
        self.assertIn("leaves it alone", error.message)
        for advice in ("unregister it", "adopt"):
            self.assertNotIn(advice, error.message)
        self.nothing_done(create_id)
        self.assertIn("beta", self.rows)

    def test_a_room_that_is_up_or_unproved_is_refused_with_stop_first_and_nothing_is_stopped(self):
        create_id = self.make()
        for patch in ({"up": True}, {"occupied": True}, {"error": "port read failed"}, {"task_state": "Running"}, {"up": None}):
            with self.subTest(patch=patch):
                self.status = {"up": False, "occupied": False, "error": None, "task_state": "Ready", **patch}
                self.refused(create_id, 409, "stop the room first")
                self.nothing_done(create_id)

    def test_an_unreadable_status_read_is_no_proof(self):
        create_id = self.make()
        self.deps.status = mock.Mock(side_effect=OSError("powershell"))
        self.refused(create_id, 409, "not provably down")
        self.nothing_done(create_id)

    def test_an_unreadable_registry_is_a_named_503_never_a_gone_row(self):
        create_id = self.make()
        with mock.patch.object(registry, "load", side_effect=registry.RegistryError("torn")):
            self.refused(create_id, 503, "registry will not read")
        self.nothing_done(create_id)

    def test_a_step_actually_running_holds_the_lock_and_gets_a_409_with_no_effects_while_a_persisted_running_label_alone_does_not(self):
        create_id = self.make(registry={"state": "running"})                 # a `running` label the crash left: the lock is free, so it is discardable
        self.assertEqual(self.run_discard(create_id)["state"], "done")
        self.rows.clear()
        self.calls.clear()
        create_id = self.make()
        held, release = threading.Event(), threading.Event()

        def step_mid_run():                                                  # what Flow.advance does: it holds the create's lock for the whole run
            with self.store.lock(create_id):
                held.set()
                release.wait(10)
        worker = threading.Thread(target=step_mid_run)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(10))
        self.refused(create_id, 409, "running now")
        self.nothing_done(create_id)


class Unwind(Fix):
    def test_an_inactive_stamped_room_is_unregistered_and_the_receipt_is_done_and_the_record_gone(self):
        create_id = self.make(remote={"state": "done"}, push={"state": "done", "echo": {"tip": "b" * 40}},
                              form={"owner": "acme", "repo": "alpha", "guest": "bob"}, guest={"state": "done"})
        before = (tree_hash(self.project), self.sources.read_bytes())
        got = self.run_discard(create_id)
        self.assertEqual(self.calls, ["alpha"])
        self.assertEqual((got["outcome"], got["state"], got["residuals"]), ("discarded", "done", []))
        self.assertIsNone(self.store.load(create_id))
        receipt = create_discard.load_receipt(self.store, create_id)
        self.assertEqual((receipt["state"], receipt["room_id"], receipt["scaffold"]["canon_group"]), ("done", "alpha", "added"))
        kept = " | ".join(got["kept"])
        for named in (str(self.project), "canon group 'alpha' (added)", "GitHub repo acme/alpha", "never deletes", "b" * 40, "guest 'bob'",
                      f"room home {self.root / 'homes' / 'alpha'} (retired; no never-booted create files remain"):       # P46-6: the stamp-only home was cleared
            self.assertIn(named, kept)
        self.assertNotIn("fills it in", kept)
        self.assertEqual((tree_hash(self.project), self.sources.read_bytes()), before)       # the folder and the canon sources are untouched

    def kept_text(self, **steps):
        return " | ".join(self.run_discard(self.make(form={"owner": "acme", "repo": "alpha"}, **steps))["kept"])

    def test_a_repo_and_folder_that_were_already_there_are_named_kept_never_for_deletion(self):
        """G120-3: an established remote and an existing folder (scaffold adopted it, or the git step kept history that was not this create's)."""
        adopted = {"mode": "adopt", "group": "alpha", "canon_group": "present"}
        for label, steps in (("scaffold adopt", {"scaffold": {"applied": adopted}}), ("scaffold fill", {"scaffold": {"applied": {**adopted, "mode": "fill"}}}),
                             ("git kept-existing", {"git": {"state": "kept", "echo": {"root_commit": {"action": "kept-existing", "ours": False}}}})):
            with self.subTest(label):
                kept = self.kept_text(remote={"state": "kept", "echo": {"action": "established"}}, **steps)
                self.assertIn(f"project folder {self.project} {create_discard.EXISTING_FOLDER}", kept)
                self.assertIn("GitHub repo acme/alpha (it already existed with its history; this create did not create or change it, and it is not to be deleted)", kept)
                self.assertNotIn("the owner removes it", kept)
                self.assertNotIn("never deletes", kept)
                self.rows.clear()
                self.calls.clear()

    def test_a_folder_and_repo_this_create_made_keep_todays_text(self):
        for label, steps in (("created", {"remote": {"state": "done", "echo": {"action": "created"}}}),
                             ("adopted empty repo", {"remote": {"state": "kept", "echo": {"action": "adopted"}}}),
                             ("scaffold kept alone", {"scaffold": {"applied": {"mode": "kept", "group": "alpha", "canon_group": "present"}}, "remote": {"state": "done"}}),
                             ("git root made here", {"git": {"state": "done", "echo": {"root_commit": {"action": "made", "ours": True}}}, "remote": {"state": "done"}})):
            with self.subTest(label):
                kept = self.kept_text(**steps)
                self.assertIn(f"project folder {self.project} (holds .git; the owner removes it)", kept)
                self.assertIn("GitHub repo acme/alpha (this flow never deletes one; delete it on GitHub yourself)", kept)
                self.assertNotIn("an existing project", kept)
                self.rows.clear()
                self.calls.clear()

    def test_the_receipt_is_on_disk_before_the_flag_and_before_unregister_runs(self):
        create_id = self.make()
        seen = {}
        self.before = lambda: seen.update(receipt=create_discard.load_receipt(self.store, create_id), flag=self.store.load(create_id).get("discarding"))
        self.run_discard(create_id)
        self.assertEqual(seen["receipt"]["state"], "pending")
        self.assertTrue(seen["flag"])

    def test_a_record_with_no_room_discards_without_an_unregister_and_names_the_leftovers(self):
        create_id = self.make(room=False)
        got = self.run_discard(create_id)
        self.assertEqual((self.calls, got["state"], got["undone"]), ([], "done", {"room": "none was registered"}))
        self.assertIn(str(self.project), " ".join(got["kept"]))
        self.assertNotIn("room home", " ".join(got["kept"]))              # no room was made, so no home is retained
        self.assertIsNone(self.store.load(create_id))

    def test_a_room_the_crash_registered_but_the_record_never_saved_is_found_by_its_stamp_and_unregistered(self):
        create_id = self.make(room=False)
        home = self.root / "homes" / "alpha"
        home.mkdir(parents=True)
        create_steps.write_stamp(home, create_id)
        self.rows["alpha"] = {"id": "alpha", "room_home": str(home), "port": 8791, "project_dir": str(self.project), "arc": "alpha"}
        record = self.store.load(create_id)
        {step["step"]: step for step in record["steps"]}["registry"]["intent"] = {"kwargs": {"project_dir": str(self.project)}, "roster": []}
        self.store.save(record)
        self.run_discard(create_id)
        self.assertEqual(self.calls, ["alpha"])

    def test_a_row_on_the_creates_folder_without_its_stamp_is_refused_not_skipped(self):
        create_id = self.make(room=False)
        home = self.root / "homes" / "alpha"
        home.mkdir(parents=True)
        create_steps.write_stamp(home, "someone-elses")
        self.rows["alpha"] = {"id": "alpha", "room_home": str(home), "port": 8791, "project_dir": str(self.project), "arc": "alpha"}
        record = self.store.load(create_id)
        {step["step"]: step for step in record["steps"]}["registry"]["intent"] = {"kwargs": {"project_dir": str(self.project)}, "roster": []}
        self.store.save(record)
        self.refused(create_id, 409, "not provably this create's")
        self.nothing_done(create_id)
        self.assertIn("alpha", self.rows)
        create_steps.write_stamp(home, create_id)                          # ours now, but a second row on the same folder is ambiguous
        self.rows["beta"] = dict(self.rows["alpha"], id="beta")
        self.refused(create_id, 409, "not provably this create's")
        self.nothing_done(create_id)
        self.assertEqual(set(self.rows), {"alpha", "beta"})

    def test_a_receipt_that_will_not_write_sets_nothing(self):
        create_id = self.make()
        with mock.patch.object(create_discard, "_write", side_effect=OSError("disk full")):
            self.refused(create_id, 500, "receipt was not written")
        self.nothing_done(create_id)

    def test_a_flag_that_will_not_save_removes_the_pending_receipt(self):
        create_id = self.make()
        real = self.store.save

        def save(record):
            if record.get("discarding"):
                raise StepError(500, "not written")
            return real(record)
        with mock.patch.object(self.store, "save", side_effect=save):
            self.refused(create_id, 500, "not written")
        self.nothing_done(create_id)

    def test_a_refusal_with_no_effect_clears_the_flag_and_the_pending_receipt(self):
        create_id = self.make()
        self.raises = Refusal(409, "room alpha has a peer that still needs it")
        self.refused(create_id, 409, "peer that still needs it")
        self.assertEqual(self.calls, ["alpha"])
        self.assertIsNone(create_discard.load_receipt(self.store, create_id))
        self.assertFalse(self.store.load(create_id).get("discarding"))

    def test_a_refusal_after_the_link_was_revoked_keeps_the_flag_and_a_blocked_receipt_and_a_repeat_finishes(self):
        create_id = self.make()
        self.before = lambda: self.links.value.update(linked=False, verifiers={"steward": False, "room": False})
        self.raises = Refusal(409, "room alpha stays registered: its steward link verifier did not go")
        error = self.refused(create_id, 409, "repeat Discard to finish")
        self.assertIn("link", error.message)
        receipt = create_discard.load_receipt(self.store, create_id)
        self.assertEqual(receipt["state"], "blocked")
        self.assertIn("link", receipt["blocked"])
        self.assertTrue(self.store.load(create_id)["discarding"])
        self.before, self.raises = None, None                   # the repeat: the row is still there, the proof holds, unregister_core runs again
        got = self.run_discard(create_id)
        self.assertEqual((self.calls, got["state"]), (["alpha", "alpha"], "done"))
        self.assertIsNone(self.store.load(create_id))

    def test_a_repeat_with_the_flag_set_and_the_row_still_present_runs_unregister_again(self):
        create_id = self.make()
        record = self.store.load(create_id)
        record["discarding"] = {"ts": 1}
        self.store.save(record)
        create_discard._write(self.store, {"create_id": create_id, "state": "pending", "room_id": "alpha", "ts": 1, "kept": [], "residuals": [],
                                           "room": dict(self.rows["alpha"])})
        got = self.run_discard(create_id)
        self.assertEqual((self.calls, got["state"]), (["alpha"], "done"))

    def test_a_repeat_that_cannot_prove_no_effect_never_clears_the_flag(self):
        create_id = self.make()
        record = self.store.load(create_id)
        record["discarding"] = {"ts": 1}
        self.store.save(record)
        create_discard._write(self.store, {"create_id": create_id, "state": "pending", "room_id": "alpha", "ts": 1, "kept": [], "residuals": [],
                                           "room": dict(self.rows["alpha"])})
        self.raises = Refusal(409, "not provably down")
        self.refused(create_id, 409, "repeat Discard to finish")
        self.assertTrue(self.store.load(create_id)["discarding"])
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["state"], "blocked")


class Outcomes(Fix):
    def test_tasks_not_removed_is_partial_with_a_named_owner_and_next_step_and_never_done(self):
        create_id = self.make()
        self.answer["tasks"] = {"run": "NOT removed: access denied", "helper": "removed"}
        got = self.run_discard(create_id)
        self.assertEqual((got["outcome"], got["state"]), ("discarded_partial", "partial"))
        self.assertEqual(len(got["residuals"]), 1)
        self.assertIn("run task", got["residuals"][0]["what"])
        self.assertEqual(got["residuals"][0]["owner"], "Stew or the Desk")
        self.assertIn("remove_tasks", got["residuals"][0]["next"])
        self.assertIsNone(self.store.load(create_id))
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["state"], "partial")

    def test_a_task_left_installed_as_kept_is_partial_with_an_owner_and_no_blind_removal_advice(self):
        create_id = self.make()
        self.answer["tasks"] = {"run": "kept: TSaR alpha is not the exact installed form", "helper": "absent"}
        got = self.run_discard(create_id)
        self.assertEqual((got["outcome"], got["state"]), ("discarded_partial", "partial"))
        self.assertEqual(len(got["residuals"]), 1)
        self.assertIn("kept: TSaR alpha", got["residuals"][0]["what"])
        self.assertEqual(got["residuals"][0]["owner"], "Stew or the Desk")
        self.assertIn("approved tools", got["residuals"][0]["next"])
        self.assertNotIn("remove_tasks", got["residuals"][0]["next"])

    def test_removed_and_absent_tasks_stay_clean(self):
        create_id = self.make()
        self.answer["tasks"] = {"run": "removed", "helper": "absent"}
        self.assertEqual(self.run_discard(create_id)["state"], "done")

    def test_a_credential_not_revoked_and_a_partly_revoked_link_are_each_partial(self):
        for field, value, text in (("credential", "NOT revoked: locked", "credential"),
                                   ("steward_link", {"room": "alpha", "state": "partly revoked", "left": ["room_in"]}, "Steward link")):
            with self.subTest(field=field):
                self.rows.clear()
                create_id = self.make()
                self.answer = {**json.loads(json.dumps(CLEAN)), field: value}
                got = self.run_discard(create_id)
                self.assertEqual(got["state"], "partial")
                self.assertIn(text, got["residuals"][0]["what"])
                self.assertEqual(got["residuals"][0]["owner"], "Stew")

    def test_a_crash_after_the_row_went_closes_interrupted_never_done_when_the_home_still_carries_the_stamp(self):
        create_id = self.make()
        record = self.store.load(create_id)
        record["discarding"] = {"ts": 1}
        self.store.save(record)
        create_discard._write(self.store, {"create_id": create_id, "state": "pending", "room_id": "alpha", "ts": 1, "kept": ["folder"], "residuals": [],
                                           "room": dict(self.rows["alpha"])})
        self.rows.clear()                                    # the row went; unregister's remaining work is unproved
        got = self.run_discard(create_id)
        self.assertEqual((self.calls, got["outcome"], got["state"]), ([], "discarded_interrupted", "interrupted"))
        self.assertIn("not confirmed removed", got["residuals"][0]["what"])
        self.assertIsNone(self.store.load(create_id))

    def gone_row(self, create_id, stamped=True):
        """The record names room alpha and its registry step applied it, but the row is already gone on the FIRST call (no discarding flag yet)."""
        record = self.store.load(create_id)
        {step["step"]: step for step in record["steps"]}["registry"]["applied"] = {"room_id": "alpha", "entry": dict(self.rows["alpha"])}
        self.store.save(record)
        self.rows.clear()
        if not stamped:
            (self.root / "homes" / "alpha" / create_steps.STAMP).unlink()

    def test_a_first_call_for_a_room_whose_row_is_already_gone_is_interrupted_never_done_when_its_home_is_stamped(self):
        create_id = self.make()
        self.gone_row(create_id)
        got = self.run_discard(create_id)
        self.assertEqual((self.calls, got["outcome"], got["state"], got["room_id"]), ([], "discarded_interrupted", "interrupted", "alpha"))
        self.assertIn("not confirmed removed", got["residuals"][0]["what"])
        self.assertEqual(got["residuals"][0]["owner"], "Stew or the Desk")
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["state"], "interrupted")
        self.assertIsNone(self.store.load(create_id))

    def test_a_first_call_for_a_room_whose_row_is_gone_and_whose_home_has_no_stamp_is_refused_by_name(self):
        create_id = self.make()
        self.gone_row(create_id, stamped=False)
        error = self.refused(create_id, 409, "recorded home does not carry this create's stamp")
        self.assertNotIn("no home carries", error.message)
        self.nothing_done(create_id)

    def test_a_record_that_will_not_drop_answers_fail_loud_keeps_the_flag_and_a_repeat_drops_it(self):
        create_id = self.make()
        with mock.patch.object(self.store, "drop", return_value=False):
            self.refused(create_id, 500, "would not be removed")
            self.refused(create_id, 500, "would not be removed")             # the repeat: the receipt is final, the drop still refuses
        self.assertEqual(self.calls, ["alpha"])                                # unregister ran once, never twice
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["state"], "done")
        self.assertTrue(self.store.load(create_id)["discarding"])
        got = self.run_discard(create_id)                                      # the unlink works now: the same answer, the record gone
        self.assertEqual((got["state"], self.calls), ("done", ["alpha"]))
        self.assertIsNone(self.store.load(create_id))

    def test_a_missing_row_with_no_stamp_in_the_home_is_refused_and_everything_is_kept(self):
        create_id = self.make()
        record = self.store.load(create_id)
        record["discarding"] = {"ts": 1}
        self.store.save(record)
        create_discard._write(self.store, {"create_id": create_id, "state": "pending", "room_id": "alpha", "ts": 1, "kept": [], "residuals": [],
                                           "room": dict(self.rows["alpha"])})
        (self.root / "homes" / "alpha" / create_steps.STAMP).unlink()
        self.rows.clear()
        self.refused(create_id, 409, "not provably this create's work")
        self.assertTrue(self.store.load(create_id)["discarding"])
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["state"], "pending")

    def test_a_final_receipt_with_the_record_still_there_just_drops_the_record(self):
        create_id = self.make()
        record = self.store.load(create_id)
        record["discarding"] = {"ts": 1}
        self.store.save(record)
        create_discard._write(self.store, {"create_id": create_id, "state": "partial", "room_id": "alpha", "ts": 1, "kept": [], "residuals": [{"what": "x"}]})
        got = self.run_discard(create_id)
        self.assertEqual((got["state"], self.calls), ("partial", []))
        self.assertIsNone(self.store.load(create_id))

    def test_a_discarded_create_answers_from_its_receipt_and_an_unknown_one_is_404(self):
        create_id = self.make()
        self.run_discard(create_id)
        self.assertEqual(self.run_discard(create_id)["outcome"], "discarded")        # a repeat after the end is the same answer, not a second unwind
        self.assertEqual(self.calls, ["alpha"])
        self.refused("f" * 32, 404, "no create record")


class HomeClear(Fix):
    """P46-6 (orch 1028161/1028381, revw 1028352): a clean Discard clears a never-booted retained home, shaped like p466walk's after its create
    (the stamp and the roster seed, which the registry step writes before anything boots), so the same name can be created again."""

    def setUp(self):
        super().setUp()
        self.home = self.root / "homes" / "alpha"

    def shaped(self, log=True, marker=True, **steps):
        """A create whose home holds the seed, the stamp, the worktrees marker (P46-7; marker=False is a home made before it) and (by default) the
        room.log an orphaned task would write."""
        create_id = self.make(**steps)
        (self.home / "roster_seed.json").write_text('{"chairs": {}}', encoding="utf-8")
        if marker:
            (self.home / "wt_root.json").write_text('{"sibling": true}', encoding="utf-8")
        if log:
            (self.home / "room.log").write_text("boot\n", encoding="utf-8")
        return create_id

    def names(self):
        return sorted(path.name for path in self.home.iterdir())

    def unlinks(self):
        """Patch os.unlink to record the name of each file removed from the room home (pathlib's unlink is os.unlink too) and still delete."""
        seen, real = [], os.unlink
        patcher = mock.patch.object(os, "unlink", side_effect=lambda path, **kw: (seen.append(pathlib.Path(path).name) if pathlib.Path(path).parent == self.home else None, real(path, **kw))[1])
        patcher.start()
        self.addCleanup(patcher.stop)
        return seen

    def test_a_clean_discard_clears_the_seed_then_the_marker_then_the_stamp_and_the_home_is_reusable(self):
        create_id = self.shaped()
        order = self.unlinks()
        got = self.run_discard(create_id)
        self.assertEqual((got["outcome"], got["home"]), ("discarded", {"outcome": "cleared", "removed": ["roster_seed.json", "wt_root.json", "create.json"]}))
        self.assertEqual((order, self.names()), (["roster_seed.json", "wt_root.json", "create.json"], ["room.log"]))
        self.assertEqual(registry._retired_reuse(str(self.home)), "retained room.log")
        self.assertIn(f"room home {self.home} (retired; no never-booted create files remain", " | ".join(got["kept"]))
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["home"], got["home"])
        (self.home / "room.log").unlink()
        self.assertEqual(registry._retired_reuse(str(self.home)), "empty")

    def test_a_home_made_before_the_marker_existed_clears_without_one(self):
        create_id = self.shaped(marker=False)
        order = self.unlinks()
        got = self.run_discard(create_id)
        self.assertEqual(got["home"], {"outcome": "cleared", "removed": ["roster_seed.json", "create.json"]})
        self.assertEqual((order, self.names()), (["roster_seed.json", "create.json"], ["room.log"]))

    def test_a_repeat_after_the_clear_unlinks_nothing_and_a_new_room_on_the_home_is_never_touched(self):
        create_id = self.shaped()
        self.run_discard(create_id)
        order = self.unlinks()
        create_steps.write_stamp(self.home, "a" * 32)              # a later create reused the name and stamped the home
        self.rows["alpha"] = {"id": "alpha", "room_home": str(self.home), "port": 8792, "project_dir": str(self.project)}
        self.assertEqual(self.run_discard(create_id)["home"]["outcome"], "cleared")
        self.assertEqual((order, self.names()), ([], ["create.json", "room.log"]))

    def test_an_interruption_at_each_unlink_keeps_what_it_did_not_remove_and_a_repeat_finishes(self):
        for failing, left, removed_first in (("roster_seed.json", ["create.json", "roster_seed.json", "wt_root.json"], []),
                                             ("wt_root.json", ["create.json", "wt_root.json"], ["roster_seed.json"]),
                                             ("create.json", ["create.json"], ["roster_seed.json", "wt_root.json"])):
            with self.subTest(failing):
                self.rows.clear()
                create_id = self.shaped(log=False)
                real = create_discard.os.unlink

                def unlink(path, failing=failing, real=real):
                    if pathlib.Path(path).name == failing:
                        raise PermissionError("held")
                    real(path)
                with mock.patch.object(create_discard.os, "unlink", side_effect=unlink):
                    got = self.run_discard(create_id)
                self.assertEqual((got["state"], got["home"]["outcome"], got["home"]["removed"]), ("done", "kept", removed_first))
                self.assertIn(f"could not remove {failing} (PermissionError)", got["home"]["reason"])
                self.assertEqual(self.names(), left)                  # the stamp is removed last, so it is still there to prove ownership
                self.assertIn("not cleared: could not remove", " | ".join(got["kept"]))
                again = self.run_discard(create_id)                   # the record is gone: the receipt's repeat finishes
                self.assertEqual((again["home"]["outcome"], again["home"]["removed"], self.names()),
                                 ("cleared", [name for name in ("roster_seed.json", "wt_root.json", "create.json") if name not in removed_first], []))

    def test_a_crash_after_the_stamp_went_but_before_the_receipt_saved_repeats_as_cleared_with_nothing_removed(self):
        create_id = self.shaped(log=False)
        self.run_discard(create_id)
        receipt = create_discard.load_receipt(self.store, create_id)
        receipt.pop("home")
        create_discard._write(self.store, receipt)
        order = self.unlinks()
        self.assertEqual(self.run_discard(create_id)["home"], {"outcome": "cleared", "removed": []})
        self.assertEqual((order, self.names()), ([], []))

    def test_a_booted_or_foreign_or_odd_home_is_left_untouched_and_named(self):
        def folder(name):
            return lambda home: (home / name).mkdir()

        def other_file(home):
            (home / "notes.txt").write_text("x", encoding="utf-8")

        def seed_is_a_folder(home):
            (home / "roster_seed.json").unlink()
            (home / "roster_seed.json").mkdir()

        def marker_is_a_folder(home):
            (home / "wt_root.json").unlink()
            (home / "wt_root.json").mkdir()

        def foreign_stamp(home):               # Discard proves the stamp first, so the other create's lands between that proof and the home step
            self.before = lambda: create_steps.write_stamp(home, "someone-elses")

        def row_on_home(home):
            self.rows["other"] = {"id": "other", "room_home": str(home), "port": 8793, "project_dir": str(self.project)}
        cases = (("state", folder("state"), "state"), ("chairs", folder("chairs"), "chairs"), ("other file", other_file, "notes.txt"),
                 ("seed is a folder", seed_is_a_folder, "roster_seed.json"), ("marker is a folder", marker_is_a_folder, "wt_root.json"),
                 ("foreign stamp", foreign_stamp, "not this create's"),
                 ("a row holds the home", row_on_home, "a registered room holds this home"))
        for label, prepare, reason in cases:
            with self.subTest(label):
                self.rows.clear()
                self.before = None
                shutil.rmtree(self.home, ignore_errors=True)                 # each case starts from its own home
                create_id = self.shaped()
                prepare(self.home)
                before, names, order = tree_hash(self.home), self.names(), self.unlinks()
                late_stamp = self.before is not None                         # the foreign stamp is written during the run, so the tree differs by it
                got = self.run_discard(create_id)
                self.assertEqual((got["state"], got["home"]["outcome"], order, self.names()), ("done", "kept", [], names))
                self.assertTrue(late_stamp or tree_hash(self.home) == before, "a kept home is byte-for-byte untouched")
                self.assertIn(reason, got["home"]["reason"])
                self.assertIn("(retired, its files kept; it may block a later create on this folder", " | ".join(got["kept"]))
                self.assertNotIn(str(self.home), got["home"]["reason"])

    def test_a_stampless_home_reads_cleared_only_when_both_setup_files_are_absent_and_never_unlinks(self):
        order = self.unlinks()
        self.home.mkdir(parents=True)
        cid = "a" * 32                                                        # no row, no stamp: the clear is called as the receipt's repeat would
        (self.home / "roster_seed.json").write_text("{}", encoding="utf-8")   # the seed with no stamp: not provably this create's
        self.assertEqual(create_discard._clear_home(str(self.home), cid)["outcome"], "kept")
        self.assertEqual((self.names(), order), (["roster_seed.json"], []))
        (self.home / "roster_seed.json").unlink()                             # both gone, nothing else in it: nothing to clear
        order.clear()
        self.assertEqual(create_discard._clear_home(str(self.home), cid), {"outcome": "cleared", "removed": []})
        self.assertEqual(order, [])

    def test_a_partial_discard_never_clears_the_home(self):
        self.answer = {**CLEAN, "credential": "NOT revoked: stuck"}
        create_id = self.shaped()
        got = self.run_discard(create_id)
        self.assertEqual((got["state"], "home" in got, self.names()), ("partial", False, ["create.json", "room.log", "roster_seed.json", "wt_root.json"]))

    def test_an_unreadable_registry_or_home_blocks_the_clear_by_name(self):
        create_id = self.shaped()
        registry.load.side_effect = registry.RegistryError("will not read")
        reason, present = create_discard._home_blocker(str(self.home), create_id)
        self.assertRegex(reason, "the registry will not read")
        self.assertEqual(present, ["roster_seed.json", "wt_root.json", "create.json"])
        with mock.patch.object(create_discard.os, "scandir", side_effect=PermissionError("denied")):
            self.assertEqual(create_discard._home_blocker(str(self.home), create_id), ("its home cannot be listed (PermissionError)", []))
        self.assertEqual(self.names(), ["create.json", "room.log", "roster_seed.json", "wt_root.json"])

    def test_the_setup_files_are_exactly_what_the_registry_step_writes(self):
        """A new pre-boot writer in the registry step must break this, not the owner's re-create."""
        self.assertEqual(create_discard.SETUP_FILES, ("roster_seed.json", "wt_root.json", "create.json"))
        self.assertEqual((roster_seed.SEED_FILE, worktrees.SIBLING_MARKER, create_steps.STAMP), create_discard.SETUP_FILES)


class FlowGuards(Fix):
    def test_a_discarding_record_runs_no_step_and_reads_discarding(self):
        ran = []

        class Probe(create_flow.Step):
            name = "check"

            def prepare(self, ctx):
                ran.append("prepare")
                return create_flow.done()
        record = create_flow.new_record(self.store, {"display_name": "X", "project_dir": "C:/p/x"}, ["check"])
        record["discarding"] = {"ts": 1}
        self.store.save(record)
        flow = create_flow.Flow(self.store, {"check": Probe()}, record["create_id"])
        self.assertEqual(flow.advance(resume=True)["steps"][0]["state"], "pending")
        self.assertEqual(ran, [])
        self.assertTrue(create_flow.view(flow.record())["discarding"])
        self.assertNotIn("discarding", create_flow.view(create_flow.new_record(self.store, {"display_name": "Y", "project_dir": "C:/p/y"}, ["check"])))

    def test_rearm_all_skips_a_discarding_record_and_cancel_watch_supersedes_a_watch(self):
        record = create_flow.new_record(self.store, {"display_name": "X", "project_dir": "C:/p/x"}, ["check"])
        record["discarding"] = {"ts": 1}
        self.store.save(record)
        with mock.patch.object(create_flow, "arm_watch") as arm:
            create_flow.rearm_all(mock.Mock(), self.store)
        arm.assert_not_called()
        before = create_flow._WATCHES.get(record["create_id"], 0)
        create_flow.cancel_watch(record["create_id"])
        self.assertEqual(create_flow._WATCHES[record["create_id"]], before + 1)


class Route(RouteBase):
    def make(self, **steps):
        form = {"display_name": "Alpha", "project_dir": "C:/p/alpha", "scaffold": False}
        record = create_flow.new_record(create_steps.STORE, form, ["check", "registry", "task"])
        rows = {step["step"]: step for step in record["steps"]}
        rows["check"]["state"] = "done"
        rows["registry"]["state"] = "failed"
        record["room_id"] = "alpha"
        create_steps.STORE.save(record)
        return record["create_id"]

    def test_the_route_discards_echoes_the_receipt_and_the_status_route_serves_it_after_the_record_is_gone(self):
        create_id = self.make()
        with mock.patch.object(create_steps, "read_stamp", return_value=create_id), \
             mock.patch.object(switchboard_rooms, "unregister_core", return_value={"room": {"id": "alpha"}, "credential": "revoked", "steward_link": None,
                                                                                    "tasks": {"run": "removed", "helper": "removed"}}):
            status, body = self.call("POST", "/api/rooms/create/discard", {"create_id": create_id})
        self.assertEqual((status, body["outcome"], body["state"], body["room_id"]), (200, "discarded", "done", "alpha"))
        self.assertIsNone(create_steps.STORE.load(create_id))
        status, body = self.call("GET", f"/api/rooms/create?id={create_id}")
        self.assertEqual((status, body["outcome"]), (200, "discarded"))

    def test_an_unknown_key_is_refused_by_name_and_a_missing_id_is_a_400_and_a_stranger_is_401(self):
        create_id = self.make()
        status, body = self.call("POST", "/api/rooms/create/discard", {"create_id": create_id, "force": True})
        self.assertEqual(status, 400)
        self.assertIn("force", body["error"])
        self.assertEqual(self.call("POST", "/api/rooms/create/discard", {})[0], 400)
        self.assertEqual(self.call("POST", "/api/rooms/create/discard", {"create_id": create_id}, token="not-a-machine")[0], 401)
        self.assertIsNotNone(create_steps.STORE.load(create_id))

    def test_a_refusal_names_the_create_and_a_discarding_create_cannot_be_resumed(self):
        create_id = self.make()
        self.tasks.status.return_value = {"up": True, "occupied": False, "error": None, "task_state": "Running"}
        with mock.patch.object(create_steps, "read_stamp", return_value=create_id):
            status, body = self.call("POST", "/api/rooms/create/discard", {"create_id": create_id})
        self.assertEqual(status, 409)
        self.assertIn("stop the room first", body["error"])
        self.assertEqual(body["create_id"], create_id)
        record = create_steps.STORE.load(create_id)
        record["discarding"] = {"ts": 1}
        create_steps.STORE.save(record)
        status, body = self.call("POST", "/api/rooms/create/resume", {"create_id": create_id})
        self.assertEqual(status, 409)
        self.assertIn("repeat Discard", body["error"])
        status, body = self.call("GET", f"/api/rooms/create?id={create_id}")
        self.assertTrue(body["discarding"])
        self.assertIn("discard", body)


class FolderFix(Fix):
    """P46-18: Deps with a fake trash broker and a fake delete request, so the folder step's own decisions are what is pinned."""

    def setUp(self):
        super().setUp()
        self.moved, self.filed, self.trash_error, self.request_error = [], [], None, None
        self.deps = create_discard.Deps(self.unregister, Refusal, lambda room_id: dict(self.status), IDLE, self.links, clock=lambda: 100.0,
                                        trash=self.trash, request=self.request)

    def trash(self, project_dir, create_id):
        self.moved.append((project_dir, create_id))
        if self.trash_error:
            raise self.trash_error
        return {"entry": "project.abcd"}

    def request(self, entry):
        self.filed.append(entry)
        if self.request_error:
            raise self.request_error
        return {"id": "req1", "ask": "room:9"}

    def new(self, **steps):
        """A create that built its folder new (the scaffold intent), on a fresh registry."""
        self.rows.clear()
        steps.setdefault("scaffold", {"intent": {"mode": "new"}})
        return self.make(**steps)

    def legacy(self, cid, state="done", mode="new", push=None, owner="Jake"):
        """A Phase 1 receipt: no project_dir, no built_new, a push dict with no tip or applied, the path only in its first kept line.
        `owner` is the word in that line: the stored receipts carry the legacy stored word, the neutral text says "the owner"."""
        create_id = cid * 32
        create_discard._write(self.store, {
            "create_id": create_id, "state": state, "room_id": None, "ts": 1, "room": None, "remote": {}, "guest": None, "residuals": [],
            "scaffold": {"mode": mode, "group": "alpha", "canon_group": "added"}, "push": push or {"state": None, "echo": None},
            "kept": [f"project folder {self.project} (holds .git; {owner} removes it)", "canon group 'alpha' (present)"], "undone": {"room": "none was registered"}})
        return create_id


class FolderStep(FolderFix):
    def test_a_clean_discard_of_a_new_unpushed_create_trashes_the_folder_and_files_one_request(self):
        create_id = self.new()
        out = self.run_discard(create_id)
        self.assertEqual((out["outcome"], self.moved, self.filed), ("discarded", [(str(self.project), create_id)], ["project.abcd"]))
        self.assertEqual(out["folder"], {"outcome": "trashed", "entry": "project.abcd", "request": "req1", "ask": "room:9"})
        self.assertIn("moved to the Steward's trash/project.abcd", out["kept"][0])
        self.assertIn("delete request req1 was filed and none is filed again; consult its answer on the Desk", out["kept"][0])
        self.assertNotIn("last recorded", out["kept"][0])
        self.assertNotIn("for good", out["kept"][0])
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["folder"], out["folder"])

    def test_discarding_the_bundled_seed_removes_the_room_and_leaves_every_file_of_the_persons_clone(self):
        """P49-27: the seed's scaffold row is what the real scaffold.scaffold answers for a git repo (applied mode "adopt", not "new"), on a real
        scratch repo of the distro's own files; a Discard unregisters the row and moves nothing, and the clone's tree is byte-identical after."""
        clone = self.root / "clone"
        for rel, text in {"CLAUDE.md": "c\n", "AGENTS.md": "a\n", ".gitignore": "x\n", "canon/BOOT.md": "boot\n", "canon/foundation/Project_Canon.md": "# p\n",
                          "canon/changelog/_README.md": "r\n"}.items():
            (clone / rel).parent.mkdir(parents=True, exist_ok=True)
            (clone / rel).write_text(text, encoding="utf-8", newline="\n")
        subprocess.run(["git", "-C", str(clone), "init", "-q"], check=True, capture_output=True, timeout=60)
        sources = self.root / "seed_sources.json"
        sources.write_text("{}", encoding="utf-8")
        with mock.patch.object(scaffold, "_imports", return_value=""):
            applied = scaffold.scaffold(str(clone), sources=str(sources), create_id="a" * 32)
        self.assertEqual(applied["mode"], "adopt")
        before = tree_hash(clone)                                  # after the seed's own writes: what a Discard must leave alone
        self.project = clone
        create_id = self.make(form={"scaffold": True, "start_now": False}, scaffold={"intent": {"mode": "fill"}, "applied": applied})
        out = self.run_discard(create_id)
        self.assertEqual((out["outcome"], out["folder"]["outcome"], self.moved, self.filed, self.rows), ("discarded", "refused", [], [], {}))
        self.assertEqual(self.calls, ["alpha"])                    # the registry row went through unregister
        self.assertEqual(tree_hash(clone), before)
        for rel in ("CLAUDE.md", "AGENTS.md", ".gitignore", "canon/BOOT.md", "canon/foundation/Project_Canon.md"):
            self.assertTrue((clone / rel).is_file(), rel)

    def test_pending_and_skipped_pushes_prove_no_push(self):
        for state in ("pending", "skipped"):
            with self.subTest(state):
                self.assertEqual(self.run_discard(self.new(push={"state": state}))["folder"]["outcome"], "trashed")

    def test_a_first_run_j1_wait_moves_a_stamped_new_folder_and_the_receipt_freezes_the_proof(self):
        """P46-20: the folder move takes the same proof through the receipt's frozen flag, so a repeat does not need the record's push step."""
        self.assertEqual(self.run_discard(self.new(push=J1_WAIT))["folder"]["outcome"], "trashed")
        self.trash_error = ValueError("source's canon/BOOT.md does not carry this create's stamp")
        create_id = self.new(push=J1_APPLY)
        out = self.run_discard(create_id)
        self.assertEqual((out["outcome"], out["folder"]["outcome"]), ("discarded", "refused"))
        self.assertIn("does not carry this create's stamp", out["folder"]["reason"])      # the broker's refusal: the push gate did not stop it
        self.assertNotIn("cannot prove no push", out["folder"]["reason"])
        self.assertIs(create_discard.load_receipt(self.store, create_id)["push"]["nothing_sent"], True)
        self.trash_error = None
        again = self.run_discard(create_id)
        self.assertEqual((again["folder"]["outcome"], self.moved[-1]), ("trashed", (str(self.project), create_id)))

    def test_no_push_reads_a_frozen_true_flag_and_nothing_else_new(self):
        for push, want in (({"state": "waiting", "nothing_sent": True}, True), ({"state": "waiting", "nothing_sent": "yes"}, False),
                           ({"state": "waiting", "nothing_sent": False}, False), ({"state": "waiting", "echo": None}, False),
                           ({"state": "pending", "nothing_sent": False}, True)):
            self.assertIs(create_discard._no_push(push), want, push)

    def test_a_folder_not_built_new_or_that_may_have_pushed_is_left_named_and_never_moved(self):
        cases = [("fill", {"scaffold": {"intent": {"mode": "fill"}, "applied": {"mode": "fill"}}}, "did not build the folder new"),
                 ("bundled clone", {"scaffold": {"intent": {"mode": "fill"}, "applied": {"mode": "adopt"}}}, "did not build the folder new"),      # P49-27: what scaffold.scaffold answers for the person's own clone
                 ("failed", {"push": {"state": "failed"}}, "cannot prove no push"), ("done", {"push": {"state": "done"}}, "cannot prove no push"),
                 ("kept", {"push": {"state": "kept"}}, "cannot prove no push"), ("waiting", {"push": {"state": "waiting"}}, "cannot prove no push"),
                 ("echo", {"push": {"state": "pending", "echo": {"tip": "a" * 40}}}, "cannot prove no push")]
        for label, steps, why in cases:
            with self.subTest(label):
                out = self.run_discard(self.new(**steps))
                self.assertEqual((out["outcome"], out["folder"]["outcome"], self.moved), ("discarded", "refused", []))
                self.assertRegex(out["folder"]["reason"], why)
                self.assertIn("not moved", out["kept"][0])

    def test_an_existing_repos_refused_move_line_says_kept_and_a_folder_this_create_built_still_says_the_owner_removes_it(self):
        out = self.run_discard(self.new(scaffold={"intent": {"mode": "fill"}, "applied": {"mode": "fill"}}))
        self.assertEqual(out["folder"]["outcome"], "refused")
        self.assertIn(f"project folder {self.project} {create_discard.EXISTING_FOLDER}; not moved", out["kept"][0])
        self.assertNotIn("the owner removes it", out["kept"][0])
        built = self.run_discard(self.new(push={"state": "done"}))                     # built here, but a push may have left: refused with today's text
        self.assertIn(f"project folder {self.project} (holds .git; the owner removes it); not moved", built["kept"][0])

    def test_a_registered_room_on_the_same_project_refuses_a_normal_discards_move_and_a_repeat_moves_once_it_is_gone(self):
        create_id = self.new()
        self.rows["beta"] = {"id": "beta", "room_home": str(self.root / "homes" / "beta"), "port": 8792, "project_dir": str(self.project), "arc": "beta"}
        out = self.run_discard(create_id)
        self.assertEqual((out["outcome"], out["folder"]["outcome"], self.moved, self.filed), ("discarded", "refused", [], []))
        self.assertIn("room beta is registered on this project folder", out["folder"]["reason"])
        self.rows.pop("beta")
        again = self.run_discard(create_id)
        self.assertEqual((again["folder"]["outcome"], self.moved), ("trashed", [(str(self.project), create_id)]))

    def test_a_partial_discard_never_trashes_the_folder(self):
        self.answer = {**CLEAN, "credential": "NOT revoked: stuck"}
        out = self.run_discard(self.new())
        self.assertEqual((out["outcome"], self.moved), ("discarded_partial", []))
        self.assertIn("ended partial", out["folder"]["reason"])

    def test_the_brokers_refusal_is_the_reason_and_a_repeat_tries_again(self):
        self.trash_error = ValueError("source's canon/BOOT.md does not carry this create's stamp")
        create_id = self.new()
        out = self.run_discard(create_id)
        self.assertEqual((out["outcome"], out["folder"]["outcome"], self.filed), ("discarded", "refused", []))
        self.assertIn("does not carry this create's stamp", out["kept"][0])
        self.trash_error = None
        again = self.run_discard(create_id)
        self.assertEqual((again["folder"]["outcome"], self.filed), ("trashed", ["project.abcd"]))

    def test_a_request_that_would_not_file_is_named_filed_by_a_repeat_and_never_filed_twice(self):
        self.request_error = RuntimeError("the Steward's delete broker is not running here")
        create_id = self.new()
        out = self.run_discard(create_id)
        self.assertEqual(out["folder"]["outcome"], "trashed")
        self.assertIn("not running here", out["folder"]["unfiled"])
        self.assertIn("no delete request filed", out["kept"][0])
        self.request_error = None
        filed = self.run_discard(create_id)
        self.assertEqual(filed["folder"]["request"], "req1")
        self.assertNotIn("unfiled", filed["folder"])
        self.run_discard(create_id)
        self.run_discard(create_id)          # a filed request is final for the folder, whatever the owner answered: no third request, no second move
        self.assertEqual((len(self.filed), len(self.moved)), (2, 1))

    def test_a_request_created_but_not_recorded_is_found_by_the_repeat_and_nobody_is_asked_again(self):
        made = []

        def once(entry):                  # the broker's file_once, as a model: filed the first time, found (here already denied) afterwards
            if not made:
                made.append(entry)
                return {"id": "req1", "ask": "room:9"}
            return {"id": "req1", "ask": "room:9", "state": "denied"}
        self.deps.request = once
        real = create_discard._write

        def flaky(store, receipt):        # the write that would record the request fails; the one after the move already stands
            if (receipt.get("folder") or {}).get("request"):
                raise OSError("disk full")
            return real(store, receipt)
        create_id = self.new()
        with mock.patch.object(create_discard, "_write", side_effect=flaky), self.assertRaises(StepError) as caught:
            self.run_discard(create_id)
        self.assertEqual((caught.exception.status, made, len(self.moved)), (500, ["project.abcd"], 1))
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["folder"], {"outcome": "trashed", "entry": "project.abcd"})
        later = self.run_discard(create_id)
        self.assertEqual((later["folder"]["request"], later["folder"]["state"], made, len(self.moved)), ("req1", "denied", ["project.abcd"], 1))
        self.assertIn("consult its answer on the Desk (last recorded state: denied)", later["kept"][0])
        self.assertNotIn("for good", later["kept"][0])

    def test_an_old_receipt_is_judged_on_its_push_state_and_echo_and_its_folder_stamp_is_the_brokers_to_prove(self):
        out = self.run_discard(self.legacy("d"))
        self.assertEqual(self.moved, [(str(self.project), "d" * 32)])
        self.assertEqual(out["folder"]["outcome"], "trashed")
        self.assertIn(f"project folder {self.project} moved", out["kept"][0])
        for cid, kwargs in (("e", {"push": {"state": "failed", "echo": None}}), ("f", {"push": {"state": "done", "echo": {"tip": "a" * 40}}}),
                            ("1", {"push": {"state": "kept", "echo": None}}), ("2", {"push": {"state": "running", "echo": None}}),
                            ("3", {"mode": "fill"}), ("4", {"state": "partial"})):
            with self.subTest(cid):
                before = len(self.moved)
                refused = self.run_discard(self.legacy(cid, **kwargs))
                self.assertEqual((refused["folder"]["outcome"], len(self.moved)), ("refused", before))
                self.assertIn(f"project folder {self.project} (holds .git; the owner removes it); not moved", refused["kept"][0])
        skipped = self.run_discard(self.legacy("5", push={"state": "skipped", "echo": None}))
        self.assertEqual(skipped["folder"]["outcome"], "trashed")

    def test_a_stored_receipt_and_a_neutral_one_recover_the_same_folder_path_through_the_settle_step(self):
        """P49-15: the kept line's word moved from the legacy receipt wording to "the owner"; a receipt stored before it still names its folder, and the
        folder step (_settle_folder, via KEPT_FOLDER) reads both spellings to the one path."""
        for cid, word in (("6", "Jake"), ("7", "the owner")):
            with self.subTest(word):
                before = len(self.moved)
                out = self.run_discard(self.legacy(cid, owner=word))
                self.assertEqual(self.moved[before:], [(str(self.project), cid * 32)])
                self.assertEqual(out["folder"]["outcome"], "trashed")
                self.assertIn(f"project folder {self.project} moved", out["kept"][0])


CONFIRMED = {"tasks": {"run": "absent", "helper": "removed"}, "credential": "absent", "steward_link": {"room": "alpha", "state": "revoked", "left": []}}


class Confirming(FolderFix):
    """FolderFix with deps.confirm wired to a fake: the cleanup answer of a room that is already gone from the registry."""

    def setUp(self):
        super().setUp()
        self.confirmed, self.confirm_error, self.confirm_answer = [], None, json.loads(json.dumps(CONFIRMED))
        self.home_filed, self.home_error = [], None
        self.with_confirm()

    def with_confirm(self, confirm=True, home=True):
        self.deps = create_discard.Deps(self.unregister, Refusal, lambda room_id: dict(self.status), IDLE, self.links, clock=lambda: 100.0,
                                        trash=self.trash, request=self.request, confirm=self.confirm if confirm else None,
                                        home_request=self.home_request if home else None)

    def home_request(self, home, create_id):
        self.home_filed.append((home, create_id))
        if self.home_error:
            raise self.home_error
        return {"id": "hreq1", "ask": "room:7"}

    def confirm(self, row):
        self.confirmed.append(row)
        if self.confirm_error:
            raise self.confirm_error
        return json.loads(json.dumps(self.confirm_answer)) if isinstance(self.confirm_answer, dict) else self.confirm_answer


class GoneRoom(Confirming):
    """A room unregistered BEFORE the Discard ran: Discard cannot see that unregister's answer, so deps.confirm re-proves tasks, credential and link,
    and only an all-clean answer takes the interrupted receipt to done and on to the folder step."""

    def gone(self, confirm=True, stamped=True):
        """A new create whose room row is already gone on the first Discard."""
        create_id = self.new()
        record = self.store.load(create_id)
        {step["step"]: step for step in record["steps"]}["registry"]["applied"] = {"room_id": "alpha", "entry": dict(self.rows["alpha"])}
        self.store.save(record)
        self.rows.clear()
        if not stamped:
            (self.root / "homes" / "alpha" / create_steps.STAMP).unlink()
        self.with_confirm(confirm)
        return create_id

    def test_a_confirmed_cleanup_takes_the_gone_room_to_done_and_runs_the_folder_step_in_the_same_call(self):
        create_id = self.gone()
        out = self.run_discard(create_id)
        self.assertEqual((out["outcome"], out["state"], out["residuals"], self.calls), ("discarded", "done", [], []))
        self.assertEqual([(row["id"], row["port"], row["project_dir"]) for row in self.confirmed], [("alpha", 8791, str(self.project))])
        self.assertEqual(self.confirmed[0]["room_home"], str(self.root / "homes" / "alpha"))
        self.assertEqual((out["folder"]["outcome"], self.moved, self.filed), ("trashed", [(str(self.project), create_id)], ["project.abcd"]))
        self.assertEqual(out["undone"]["credential"], "absent")
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["state"], "done")

    def test_the_final_interrupted_receipt_is_confirmed_once_by_the_next_discard_and_never_again(self):
        create_id = self.gone(confirm=False)
        first = self.run_discard(create_id)
        self.assertEqual((first["state"], first["folder"]["outcome"], self.moved, self.confirmed), ("interrupted", "refused", [], []))
        self.with_confirm()
        out = self.run_discard(create_id)                       # the record is gone: the receipt's repeat
        self.assertEqual((out["state"], out["folder"]["outcome"], len(self.confirmed), len(self.moved), len(self.filed)), ("done", "trashed", 1, 1, 1))
        for _ in range(2):
            again = self.run_discard(create_id)
            self.assertEqual((again["state"], len(self.confirmed), len(self.moved), len(self.filed)), ("done", 1, 1, 1))

    def test_a_named_residual_makes_it_partial_and_moves_no_folder(self):
        for label, answer in (("task", {**CONFIRMED, "tasks": {"run": "NOT removed: Running", "helper": "absent"}}),
                              ("kept task", {**CONFIRMED, "tasks": {"run": "kept: not ours", "helper": "absent"}}),
                              ("credential", {**CONFIRMED, "credential": "NOT revoked: room 'alpha': credential not revoked: x"}),
                              ("link", {**CONFIRMED, "steward_link": {"room": "alpha", "state": "NOT revoked: nope", "left": []}}),
                              ("partly revoked link", {**CONFIRMED, "steward_link": {"room": "alpha", "state": "partly revoked", "left": ["room_in"]}})):
            with self.subTest(label):
                self.rows.clear()
                self.confirm_answer = answer
                out = self.run_discard(self.gone())
                self.assertEqual((out["state"], out["folder"]["outcome"], self.moved), ("partial", "refused", []))
                self.assertTrue(out["residuals"])

    def test_nothing_unproved_promotes_and_a_repeat_tries_again(self):
        create_id = self.gone()
        for label, error in (("a raise", RuntimeError("boom")), ("a refusal", Refusal(409, "room alpha is registered"))):
            with self.subTest(label):
                self.confirm_error = error
                out = self.run_discard(create_id)
                self.assertEqual((out["state"], out["folder"]["outcome"], self.moved), ("interrupted", "refused", []))
                self.assertIn("not confirmed removed", out["residuals"][0]["what"])
        self.confirm_error = None
        self.assertEqual(self.run_discard(create_id)["state"], "done")
        self.assertEqual(len(self.moved), 1)

    def test_a_malformed_answer_stays_interrupted(self):
        for answer in (None, "clean", ["x"]):
            with self.subTest(answer=answer):
                self.confirm_answer = answer
                out = self.run_discard(self.gone())
                self.assertEqual((out["state"], self.moved), ("interrupted", []))
                self.rows.clear()

    def test_a_registered_row_or_a_missing_stamp_or_no_confirm_is_never_confirmed(self):
        create_id = self.gone()
        self.rows["alpha"] = {"id": "alpha", "room_home": str(self.root / "homes" / "alpha"), "port": 8791, "project_dir": str(self.project)}
        record = self.store.load(create_id)                           # the row came back before the repeat: the first call is the unwind path
        self.assertEqual(record["room_id"], "alpha")
        receipt = {"create_id": create_id, "state": "interrupted", "room_id": "alpha", "ts": 1, "kept": [], "residuals": [], "built_new": True,
                   "project_dir": str(self.project), "undone": {"room": create_discard.GONE},
                   "room": {"id": "alpha", "room_home": str(self.root / "homes" / "alpha"), "port": 8791},
                   "scaffold": {"mode": "new"}, "push": {"state": None, "echo": None}}
        self.store.drop(create_id)
        create_discard._write(self.store, receipt)
        self.assertEqual(self.run_discard(create_id)["state"], "interrupted")          # a registered row: unregister is its path
        self.rows.clear()
        (self.root / "homes" / "alpha" / create_steps.STAMP).unlink()
        self.assertEqual(self.run_discard(create_id)["state"], "interrupted")          # no stamp: not provably this create's
        create_steps.write_stamp(self.root / "homes" / "alpha", create_id)
        self.with_confirm(confirm=False)
        self.assertEqual(self.run_discard(create_id)["state"], "interrupted")          # no confirm wired: today's behaviour
        self.assertEqual((self.confirmed, self.moved), ([], []))
        for hole in ("port", "room_home"):
            self.with_confirm()
            receipt["room"] = {"id": "alpha", "room_home": str(self.root / "homes" / "alpha"), "port": 8791, hole: None}
            create_discard._write(self.store, receipt)
            self.assertEqual(self.run_discard(create_id)["state"], "interrupted")      # a receipt with no port or home cannot name its tasks
        self.assertEqual(self.confirmed, [])


class Retire(Confirming):
    """P46-20: a GREEN create whose room is already unregistered. Its folder goes the way D4's does, pushed or not, after the proof of the gone room."""

    def green(self, **steps):
        """A finished create (every step done, verify done) whose registry step recorded the room, which has since left the registry."""
        create_id = self.new(**steps)
        record = self.store.load(create_id)
        for step in record["steps"]:
            step["state"] = "done"
        {step["step"]: step for step in record["steps"]}["registry"]["applied"] = {"room_id": "alpha", "entry": dict(self.rows["alpha"])}
        record["steps"].append(create_flow._row("verify"))
        record["steps"][-1]["state"] = "done"
        self.store.save(record)
        self.rows.clear()
        return create_id

    def edit(self, create_id, mutate):
        record = self.store.load(create_id)
        mutate({step["step"]: step for step in record["steps"]}, record)
        self.store.save(record)

    def nothing_retired(self, create_id):
        self.assertEqual((self.moved, self.filed, self.calls), ([], [], []))
        self.assertIsNone(create_discard.load_receipt(self.store, create_id))
        self.assertIsNotNone(self.store.load(create_id))

    def test_a_pushed_green_create_is_retired_its_folder_trashed_and_one_request_filed_through_discard_or_retire(self):
        create_id = self.green(push={"state": "done", "echo": {"tip": "a" * 40}})
        out = self.run_discard(create_id)
        self.assertEqual((out["outcome"], out["state"], out["retired"], out["residuals"], self.calls), ("discarded", "done", True, [], []))
        self.assertEqual((out["folder"]["outcome"], self.moved, self.filed), ("trashed", [(str(self.project), create_id)], ["project.abcd"]))
        self.assertEqual([(row["id"], row["port"], row["project_dir"]) for row in self.confirmed], [("alpha", 8791, str(self.project))])
        self.assertIn("pushed commit " + "a" * 40, " ".join(out["kept"]))
        self.assertIsNotNone(self.store.load(create_id))              # the green record stays; the receipt is the retire's
        self.assertTrue(create_discard.load_receipt(self.store, create_id)["retired"])
        for call in (self.run_discard, lambda cid: create_discard.retire(self.store, cid, self.deps)):
            again = call(create_id)                                   # a repeat never confirms, moves or files again
            self.assertEqual((again["state"], again["folder"], len(self.confirmed), len(self.moved), len(self.filed)), ("done", out["folder"], 1, 1, 1))

    def test_a_clean_retired_receipt_asks_once_to_delete_the_retired_home_and_a_repeat_asks_nothing_more(self):
        home = str(self.root / "homes" / "alpha")
        create_id = self.green()
        out = self.run_discard(create_id)
        self.assertEqual((out["home_delete"], self.home_filed), ({"request": "hreq1", "ask": "room:7"}, [(home, create_id)]))
        line = next(text for text in out["kept"] if text.startswith("room home "))
        self.assertIn(f"room home {home} (retired; delete request hreq1 was filed and none is filed again", line)
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["home_delete"], out["home_delete"])
        for _ in range(2):
            again = self.run_discard(create_id)
            self.assertEqual((again["home_delete"], len(self.home_filed)), (out["home_delete"], 1))

    def test_a_refused_home_request_is_named_leaves_the_folder_step_alone_and_a_repeat_tries_again(self):
        create_id = self.green()
        self.home_error = ValueError("the home's create stamp is not this create's")
        out = self.run_discard(create_id)
        self.assertEqual((out["folder"]["outcome"], out["home_delete"]), ("trashed", {"refused": "ValueError: the home's create stamp is not this create's"}))
        line = next(text for text in out["kept"] if text.startswith("room home "))
        self.assertIn("not deleted: ValueError: the home's create stamp is not this create's; repeat Discard tries again", line)
        self.home_error = None
        self.assertEqual((self.run_discard(create_id)["home_delete"], len(self.home_filed), len(self.moved)), ({"request": "hreq1", "ask": "room:7"}, 2, 1))
        self.with_confirm(home=False)
        self.assertEqual(self.run_discard(self.green())["home_delete"], {"refused": "RuntimeError: no delete broker is wired here"})

    def test_no_home_request_is_filed_for_a_partial_retire_or_a_normal_discard(self):
        self.confirm_answer = {**CONFIRMED, "credential": "NOT revoked: stuck"}
        self.assertNotIn("home_delete", self.run_discard(self.green()))
        self.confirm_answer = json.loads(json.dumps(CONFIRMED))
        self.assertNotIn("home_delete", self.run_discard(self.new()))
        self.assertEqual(self.home_filed, [])

    def test_a_retired_receipt_never_runs_the_home_step_so_the_stamp_stays_the_homes_proof(self):
        home = self.root / "homes" / "alpha"
        out = self.run_discard(self.green())
        self.assertNotIn("home", out)
        self.assertTrue((home / create_steps.STAMP).exists())
        self.assertIn(f"room home {home} (retired; delete request hreq1 was filed", " ".join(out["kept"]))      # asked to delete in place, nothing cleared

    def test_the_normal_discard_still_refuses_the_pushed_folder(self):
        out = self.run_discard(self.new(push={"state": "done", "echo": {"tip": "a" * 40}}))
        self.assertEqual((out["folder"]["outcome"], self.moved, "retired" in out), ("refused", [], False))
        self.assertIn("cannot prove no push", out["folder"]["reason"])

    def test_a_folder_that_is_already_gone_is_clean_with_no_move_and_no_request(self):
        create_id = self.green()
        shutil.rmtree(self.project)
        out = self.run_discard(create_id)
        self.assertEqual((out["state"], out["folder"], self.moved, self.filed), ("done", {"outcome": "gone"}, [], []))
        self.assertIn("was already gone; nothing to move", out["kept"][0])
        self.project.mkdir()                                          # the path is back (the owner made a new folder there): gone is final like trashed
        again = self.run_discard(create_id)
        self.assertEqual((again["folder"], self.moved, self.filed), ({"outcome": "gone"}, [], []))

    def test_a_registered_room_on_the_same_project_whatever_its_arc_refuses_the_move_and_a_repeat_moves_once_it_is_gone(self):
        create_id = self.green()
        self.rows["beta"] = {"id": "beta", "room_home": str(self.root / "homes" / "beta"), "port": 8792, "project_dir": str(self.project), "arc": "beta"}
        out = self.run_discard(create_id)
        self.assertEqual((out["state"], out["folder"]["outcome"], self.moved, self.filed), ("done", "refused", [], []))
        self.assertIn("room beta is registered on this project folder", out["folder"]["reason"])
        with mock.patch.object(registry, "load", side_effect=registry.RegistryError("torn")):      # an unread registry rules nothing out
            self.assertIn("will not read", self.run_discard(create_id)["folder"]["reason"])
        self.assertEqual(self.moved, [])
        self.rows.pop("beta")
        again = self.run_discard(create_id)
        self.assertEqual((again["folder"]["outcome"], self.moved), ("trashed", [(str(self.project), create_id)]))

    def test_absent_is_proved_only_by_a_missing_child_in_a_folder_that_lists(self):
        self.assertFalse(create_discard._absent(str(self.project)))
        self.assertTrue(create_discard._absent(str(self.project / "nope")))
        self.assertFalse(create_discard._absent(str(self.root / "no drive" / "nope")))          # the parent is missing too: no proof
        with mock.patch.object(os, "lstat", side_effect=PermissionError("denied")):
            self.assertFalse(create_discard._absent(str(self.project / "nope")))

    def test_nothing_unproved_retires_anything(self):
        stamped = self.root / "homes" / "alpha" / create_steps.STAMP
        cases = [("a stamp that is someone else's", lambda cid: create_steps.write_stamp(stamped.parent, "someone-elses"), 409, "does not carry this create's stamp"),
                 ("a room that is registered", lambda cid: self.rows.update(alpha={"id": "alpha", "room_home": str(stamped.parent), "port": 8791,
                                                                                    "project_dir": str(self.project)}), 409, "finished green and its room is registered"),
                 ("another room's id", lambda cid: self.edit(cid, lambda by, record: by["registry"]["applied"]["entry"].update(id="beta")), 409, "does not record a room"),
                 ("another project folder", lambda cid: self.edit(cid, lambda by, record: by["registry"]["applied"]["entry"].update(project_dir=str(self.root))),
                  409, "does not record a room"),
                 ("no recorded entry", lambda cid: self.edit(cid, lambda by, record: by["registry"].update(applied=None)), 409, "does not record a room"),
                 ("no recorded port", lambda cid: self.edit(cid, lambda by, record: by["registry"]["applied"]["entry"].update(port=None)), 409, "does not record a room")]
        for label, spoil, status, text in cases:
            with self.subTest(label):
                create_id = self.green()                          # its home is stamped with this create_id by make()
                spoil(create_id)
                self.refused(create_id, status, text)
                self.nothing_retired(create_id)
                self.assertEqual(self.confirmed, [])
                self.store.drop(create_id)

    def test_an_unreadable_registry_a_missing_confirm_and_a_failing_confirm_move_nothing_and_a_repeat_tries_again(self):
        create_id = self.green()
        with mock.patch.object(registry, "load", side_effect=registry.RegistryError("torn")):
            self.refused(create_id, 503, "registry will not read")
        self.with_confirm(confirm=False)
        self.refused(create_id, 409, "no cleanup confirmation")
        self.with_confirm()
        self.confirm_error = Refusal(409, "room alpha is registered")
        self.refused(create_id, 409, "not confirmed removed")
        self.nothing_retired(create_id)
        self.confirm_error = None
        self.assertEqual(self.run_discard(create_id)["state"], "done")
        self.assertEqual(len(self.moved), 1)

    def test_a_named_residual_is_partial_and_moves_no_folder(self):
        self.confirm_answer = {**CONFIRMED, "credential": "NOT revoked: stuck"}
        out = self.run_discard(self.green())
        self.assertEqual((out["state"], out["retired"], out["folder"]["outcome"], self.moved), ("partial", True, "refused", []))
        self.assertIn("ended partial", out["folder"]["reason"])
        self.assertTrue(out["residuals"])

    def test_a_partial_retire_confirms_again_on_a_repeat_and_finishes_once_the_residual_is_cleared(self):
        self.confirm_answer = {**CONFIRMED, "tasks": {"run": "NOT removed: Running", "helper": "absent"}}
        create_id = self.green()
        first = self.run_discard(create_id)
        self.assertEqual((first["state"], first["folder"]["outcome"], len(self.confirmed), self.moved, self.home_filed), ("partial", "refused", 1, [], []))
        still = self.run_discard(create_id)                           # the residual is still there: confirmed again, still partial, nothing moves
        self.assertEqual((still["state"], len(self.confirmed), self.moved), ("partial", 2, []))
        self.confirm_answer = json.loads(json.dumps(CONFIRMED))        # fixed by hand
        done = self.run_discard(create_id)
        self.assertEqual((done["state"], done["residuals"], done["folder"]["outcome"], len(self.moved), len(self.filed), len(self.home_filed)),
                         ("done", [], "trashed", 1, 1, 1))
        again = self.run_discard(create_id)                            # a done receipt is final: no confirm, no second move or request
        self.assertEqual((again["state"], len(self.confirmed), len(self.moved), len(self.filed), len(self.home_filed)), ("done", 3, 1, 1, 1))

    def test_a_receipt_that_will_not_write_moves_nothing_and_says_so(self):
        create_id = self.green()
        with mock.patch.object(create_discard, "_write", side_effect=OSError("disk full")):
            self.refused(create_id, 500, "receipt was not written")
        self.assertEqual((self.moved, self.filed), ([], []))

    def test_retire_refuses_a_create_that_did_not_finish_green_and_a_missing_record_and_a_busy_create(self):
        stuck = self.new()
        with self.assertRaises(StepError) as caught:
            create_discard.retire(self.store, stuck, self.deps)
        self.assertEqual((caught.exception.status, self.moved), (409, []))
        self.assertIn("did not finish green", caught.exception.message)
        with self.assertRaises(StepError) as caught:
            create_discard.retire(self.store, "f" * 32, self.deps)
        self.assertEqual(caught.exception.status, 404)
        green = self.green()
        with self.store.lock(green):
            held = threading.Event()
            result = {}

            def other():
                try:
                    create_discard.retire(self.store, green, self.deps)
                except StepError as exc:
                    result["status"] = exc.status
                held.set()
            worker = threading.Thread(target=other)
            worker.start()
            self.assertTrue(held.wait(10))
            worker.join()
        self.assertEqual(result["status"], 409)


class HomeKeptRequest(Confirming):
    """P46-24 (orch#376, revw 1041055): a normal clean Discard whose clearing step KEPT a booted home (state\\ and chairs\\ stay) asks the owner once to
    delete it, so the dead home does not sit as garbage; a partial or interrupted Discard asks nothing."""

    def booted(self, create_id=None):
        """A create's home as a booted room leaves it: the stamp plus a state folder (never opened by anything here)."""
        create_id = create_id or self.new()
        home = self.root / "homes" / "alpha"
        (home / "state").mkdir(exist_ok=True)
        return create_id, home

    def test_a_clean_discard_that_kept_a_booted_home_asks_once_and_a_repeat_returns_the_same_request(self):
        create_id, home = self.booted()
        out = self.run_discard(create_id)
        self.assertEqual((out["outcome"], out["home"]["outcome"]), ("discarded", "kept"))
        self.assertEqual((out["home_delete"], self.home_filed), ({"request": "hreq1", "ask": "room:7"}, [(str(home), create_id)]))
        self.assertIn("delete request hreq1 was filed and none is filed again", " | ".join(out["kept"]))
        self.assertTrue((home / "state").is_dir())                                   # the request is the owner's tap: nothing is removed here
        self.assertEqual(create_discard.load_receipt(self.store, create_id)["home_delete"], out["home_delete"])
        again = self.run_discard(create_id)
        self.assertEqual((again["home_delete"], len(self.home_filed)), (out["home_delete"], 1))

    def test_a_refused_request_is_named_and_a_repeat_tries_again_and_no_broker_keeps_todays_receipt(self):
        self.home_error = ValueError("the home's create stamp is not this create's")
        create_id, _ = self.booted()
        out = self.run_discard(create_id)
        self.assertEqual(out["home_delete"], {"refused": "ValueError: the home's create stamp is not this create's"})
        self.assertIn("not deleted: ValueError", " | ".join(out["kept"]))
        self.home_error = None
        self.assertEqual((self.run_discard(create_id)["home_delete"], len(self.home_filed)), ({"request": "hreq1", "ask": "room:7"}, 2))
        self.with_confirm(home=False)
        bare_id, _ = self.booted(self.new())
        bare = self.run_discard(bare_id)
        self.assertEqual(("home_delete" in bare, len(self.home_filed)), (False, 2))
        self.assertIn("(retired, its files kept; it may block a later create on this folder", " | ".join(bare["kept"]))

    def test_a_partial_or_interrupted_discard_asks_nothing(self):
        self.answer = {**CLEAN, "credential": "NOT revoked: stuck"}
        create_id, _ = self.booted()
        self.assertEqual(self.run_discard(create_id)["outcome"], "discarded_partial")
        self.assertEqual(("home_delete" in (create_discard.load_receipt(self.store, create_id) or {}), self.home_filed), (False, []))
        self.answer = json.loads(json.dumps(CLEAN))
        gone_id = self.new()                                       # a room whose row is already gone, with no cleanup answer: interrupted
        record = self.store.load(gone_id)
        {step["step"]: step for step in record["steps"]}["registry"]["applied"] = {"room_id": "alpha", "entry": dict(self.rows["alpha"])}
        self.store.save(record)
        self.rows.clear()
        self.with_confirm(confirm=False)
        self.booted(gone_id)
        self.assertEqual(self.run_discard(gone_id)["outcome"], "discarded_interrupted")
        self.assertEqual(("home_delete" in (create_discard.load_receipt(self.store, gone_id) or {}), self.home_filed), (False, []))


class Wiring(unittest.TestCase):
    def test_the_folder_goes_to_the_stewards_workspace_never_this_processs_project(self):
        with mock.patch.object(switchboard_rooms.service, "lookup", return_value={"project_dir": "C:/steward/ws"}), \
                mock.patch.object(switchboard_rooms.trash, "move_created", return_value={"entry": "e"}) as moved:
            self.assertEqual(switchboard_rooms._trash_folder("C:/made", "a" * 32), {"entry": "e"})
        moved.assert_called_once_with("C:/made", "a" * 32, "C:/steward/ws")

    def test_the_request_is_filed_as_the_steward_on_the_hosts_broker_or_refuses_by_name(self):
        broker = mock.Mock()
        broker.file_once.return_value = {"id": "r", "ask": "room:1"}
        up = types.SimpleNamespace(host=types.SimpleNamespace(delete_broker=lambda: broker))
        self.assertEqual(switchboard_rooms._request_delete(up, "e"), {"id": "r", "ask": "room:1"})
        broker.file_once.assert_called_once_with(roomconfig.STEWARD_ID, "e")
        for server in (types.SimpleNamespace(), types.SimpleNamespace(host=types.SimpleNamespace(delete_broker=lambda: None))):
            with self.assertRaisesRegex(RuntimeError, "not running here"):
                switchboard_rooms._request_delete(server, "e")


if __name__ == "__main__":
    unittest.main()
