"""P45-1, the delete broker (room/deletes.py): a request is one Decision Desk item plus phone buttons, the first answer wins, and the
receipt names what went and what did not. The Bot API is faked.

    python -m unittest room.tests.test_deletes
"""
import io
import json
import os
import pathlib
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from room import db, desk, deletes, registry, telegram, writes
from room import telegram_route as route
from room.store import Store

ARC, ROOM, UID, TOKEN = "T_arc", "tsar", 42, "123456789:AAEhBP0av28AAAAAAAAAAAAAAAAAAAAAAAA"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))       # /var is a link on macOS
        self.addCleanup(self._tmp.cleanup)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.trash = self.tmp / "project" / "trash"
        self.trash.mkdir(parents=True)
        (self.trash / ".gitignore").write_text("*\n")
        self.sent, self.tracked, self.clock = [], set(), [1000.0]
        self.d = self.make()

    def make(self):
        return deletes.Deletes(self.store, self.log, ARC, lambda text, ref, buttons=None: self.sent.append((text, buttons)), ROOM,
                               path=self.tmp / "requests.json", project=self.tmp / "project", now=lambda: self.clock[0],
                               tracked=lambda: self.tracked)

    def put(self, name, text="x" * 100):
        path = self.trash / name
        if name.endswith("/"):
            path.mkdir()
        else:
            path.write_text(text)
        return path


class Requests(Base):
    def test_a_request_is_a_desk_item_and_phone_buttons_for_the_same_id(self):
        self.put("a.txt"), self.put("b.txt")
        out = self.d.file("desk", "all")
        self.assertEqual((out["entries"], out["bytes"], out["phone"]), (2, 200, "sent"))
        ask = self.store.events[out["ask"]]
        self.assertEqual((ask["kind"], ask["to"]), ("ask", ["jake"]))
        self.assertEqual(ask["meta"]["delete_list"], [["a.txt", 100], ["b.txt", 100]])      # the names ride the card's list, not its face
        text, buttons = self.sent[0]
        self.assertEqual([b[1] for b in buttons], [f"d:{ROOM}:{out['id']}:a", f"d:{ROOM}:{out['id']}:d"])

    def test_the_phone_tap_deletes_exactly_the_listed_names_and_closes_the_desk_item(self):
        self.put("a.txt"), self.put("keep.txt")
        out = self.d.file("desk", ["a.txt"])
        self.put("later.txt")                                    # added after the ask: never touched
        self.d.tap(f"d:{ROOM}:{out['id']}:a")
        self.assertFalse((self.trash / "a.txt").exists())
        self.assertTrue((self.trash / "keep.txt").exists() and (self.trash / "later.txt").exists())
        answers = self.log.answers_of(out["ask"])
        self.assertTrue(answers and answers[0]["meta"]["administrative"])
        self.d.tap(f"d:{ROOM}:{out['id']}:a")                    # a second tap: the first answer won
        self.assertIn("already done", self.sent[-1][0])

    def test_a_deny_deletes_nothing(self):
        self.put("a.txt")
        out = self.d.file("desk", "all")
        self.d.tap(f"d:{ROOM}:{out['id']}:d")
        self.assertTrue((self.trash / "a.txt").exists())
        self.assertEqual(self.d.decide(out["id"], True, "phone"), "already denied; the first answer won")

    def test_the_owners_desk_answer_wins_and_the_late_tap_is_refused(self):
        """P45-4: the answer comes through the real desk_answer path (the Desk's own `approve` choice), not a fabricated event."""
        self.put("a.txt")
        out = self.d.file("desk", "all")
        writes.desk_answer({"ask": out["ask"], "answers": [{"tag": "A1", "disposition": "approve"}]}, self.store, self.log)
        self.d.sweep()
        self.assertFalse((self.trash / "a.txt").exists())
        self.d.tap(f"d:{ROOM}:{out['id']}:a")
        self.assertIn("already done", self.sent[-1][0])

    def test_a_delete_ask_takes_only_approve_or_deny_and_a_stray_answer_is_refused_unrecorded(self):
        """P45-6: The owner's thumbs-up sent `done` and declined three requests. Anything but approve/deny is a 400, nothing recorded."""
        self.put("a.txt")
        out = self.d.file("desk", "all")
        for disposition in ("done", "answered", "deferred", "withdrawn"):
            with self.subTest(disposition=disposition):
                with self.assertRaises(writes.RoomError) as caught:
                    writes.desk_answer({"ask": out["ask"], "answers": [{"tag": "A1", "disposition": disposition, "text": "ok"}]},
                                       self.store, self.log)
                self.assertEqual(caught.exception.status, 400)
                self.assertEqual(self.log.answers_of(out["ask"]), [])
                self.d.sweep()
                self.assertEqual(self.d._rows()[out["id"]]["state"], "pending")
                self.assertTrue((self.trash / "a.txt").exists())
        writes.desk_answer({"ask": out["ask"], "answers": [{"tag": "A1", "disposition": "deny"}]}, self.store, self.log)
        self.d.sweep()
        self.assertEqual(self.d._rows()[out["id"]]["state"], "denied")
        self.assertTrue((self.trash / "a.txt").exists())

    def test_an_options_item_takes_answered_with_exactly_one_of_its_options_and_nothing_else(self):
        """P46-15: the card's buttons post disposition answered with the option's own text; a reply that is not exactly an option is a 400, unrecorded."""
        ask = db.record(self.log, self.store, frm="desk", to=["jake"], kind="ask", arc=ARC, meta={"ask_type": "decision"},
                        body="- A1: ship it?\n  options: Ship now | Hold | Ship Tuesday\n- A2: a free-form note")
        for item, text in (("A1", "ship now"), ("A1", " Hold"), ("A1", "Hold "), ("A1", "Maybe"), ("A1", ""), ("A1", "Hold | Ship now"), ("A2", "anything")):
            with self.subTest(item=item, text=text), self.assertRaises(writes.RoomError) as caught:      # A2 has no options at all
                writes.desk_answer({"ask": ask["id"], "answers": [{"tag": item, "disposition": "answered", "text": text}]}, self.store, self.log)
            self.assertEqual(caught.exception.status, 400)
            self.assertEqual(self.log.answers_of(ask["id"]), [])
        with self.assertRaises(writes.RoomError):      # one bad item refuses the whole send: nothing is recorded for the good one either
            writes.desk_answer({"ask": ask["id"], "answers": [{"tag": "A1", "disposition": "answered", "text": "Hold"},
                                                              {"tag": "A2", "disposition": "answered", "text": "x"}]}, self.store, self.log)
        self.assertEqual(self.log.answers_of(ask["id"]), [])
        out = writes.desk_answer({"ask": ask["id"], "answers": [{"tag": "A1", "disposition": "answered", "text": "Ship Tuesday"}]}, self.store, self.log)
        [recorded] = self.log.answers_of(ask["id"])
        self.assertEqual((len(out["answered"]), recorded["meta"]["tag"], recorded["meta"]["disposition"], recorded["meta"]["reply"]), (1, "A1", "answered", "Ship Tuesday"))
        row = desk.build_desk(list(self.store.events.values()))[0]
        states = {it["tag"]: it["state"] for r in row if r["id"] == ask["id"] for it in r["items"]}
        self.assertEqual(states, {"A1": "closed", "A2": "open"})      # the option answer closed its item; the other stays open
        with self.assertRaises(writes.RoomError) as again:
            writes.desk_answer({"ask": ask["id"], "answers": [{"tag": "A1", "disposition": "answered", "text": "Hold"}]}, self.store, self.log)
        self.assertEqual(again.exception.status, 409)      # the first answer won

    def test_an_option_named_approve_on_an_approvable_ask_never_grants_anything(self):
        """P46-15: the approve/deny meta path stays exclusive. An approvable ask with an option literally named Approve still takes only approve or deny."""
        meta = {"ask_type": "decision", "delete_request": "r1"}
        ask = db.record(self.log, self.store, frm="desk", to=["jake"], kind="ask", arc=ARC, meta=meta, body="- A1: delete the list?\n  options: Approve | Deny")
        for text in ("Approve", "Deny", ""):
            with self.subTest(text=text), self.assertRaises(writes.RoomError) as caught:
                writes.desk_answer({"ask": ask["id"], "answers": [{"tag": "A1", "disposition": "answered", "text": text}]}, self.store, self.log)
            self.assertEqual(caught.exception.status, 400)
            self.assertEqual(self.log.answers_of(ask["id"]), [])
        writes.desk_answer({"ask": ask["id"], "answers": [{"tag": "A1", "disposition": "deny"}]}, self.store, self.log)
        self.assertEqual(len(self.log.answers_of(ask["id"])), 1)

    def test_approve_is_offered_only_on_delete_asks(self):
        plain = db.record(self.log, self.store, frm="desk", to=["jake"], kind="ask", arc=ARC, body="- A1: an ordinary question",
                          meta={"ask_type": "decision"})
        with self.assertRaises(writes.RoomError) as caught:
            writes.desk_answer({"ask": plain["id"], "answers": [{"tag": "A1", "disposition": "approve"}]}, self.store, self.log)
        self.assertEqual(caught.exception.status, 400)
        row = desk.build_desk(list(self.store.events.values()))[0]
        self.assertEqual({r["id"]: r["approvable"] for r in row}, {plain["id"]: False})     # the three delete asks are answered; this one is open

    def test_only_an_approvable_delete_ask_carries_the_full_list_on_its_desk_row(self):
        self.put("a.txt"), self.put("b.txt")
        out = self.d.file("desk", "all")
        plain = db.record(self.log, self.store, frm="desk", to=["jake"], kind="ask", arc=ARC, body="- A1: an ordinary question",
                          meta={"ask_type": "decision", "delete_list": [["x", 1]]})     # not a delete request: the list is never shown
        rows = {r["id"]: r for r in desk.build_desk(list(self.store.events.values()))[0]}
        self.assertEqual(rows[out["ask"]]["detail"], [{"name": "a.txt", "bytes": 100}, {"name": "b.txt", "bytes": 100}])
        self.assertNotIn("detail", rows[plain["id"]])

    def test_the_phone_decision_is_logged_as_the_choice_approve_or_decline_not_the_end_state(self):
        """P45-7: an approved delete used to log "decided on the phone: done"."""
        bodies = lambda: sorted(e["body"] for e in self.store.events.values() if str(e.get("body", "")).startswith("decided on the phone"))
        self.put("a.txt"), self.put("b.txt")
        yes, no = self.d.file("desk", ["a.txt"]), self.d.file("desk", ["b.txt"])
        self.d.tap(f"d:{ROOM}:{yes['id']}:a")
        self.d.tap(f"d:{ROOM}:{no['id']}:d")
        self.assertEqual(bodies(), ["decided on the phone: approve", "decided on the phone: decline"])

    def test_only_the_owners_approve_approves(self):
        self.put("a.txt")
        out = self.d.file("desk", "all")
        db.record(self.log, self.store, frm="jake", to=["desk"], kind="answer", arc=ARC, refs=[out["ask"]], body="no",
                  meta={"disposition": "deny"})
        self.d.sweep()
        self.assertTrue((self.trash / "a.txt").exists())

    def test_a_changed_entry_is_kept_and_named_and_the_rest_still_go(self):
        self.put("a.txt"), self.put("b.txt")
        out = self.d.file("desk", "all")
        (self.trash / "b.txt").write_text("grew " * 50)
        self.d.tap(f"d:{ROOM}:{out['id']}:a")
        self.assertFalse((self.trash / "a.txt").exists())
        self.assertTrue((self.trash / "b.txt").exists())
        self.assertIn("deleted 1 of 2", self.sent[-1][0])
        self.assertIn("b.txt: changed since the ask", self.sent[-1][0])

    def test_a_request_survives_a_restart_and_expires_after_a_day(self):
        self.put("a.txt")
        out = self.d.file("desk", "all")
        again = self.make()
        self.clock[0] += deletes.TTL_S + 1
        again.sweep()
        self.assertTrue((self.trash / "a.txt").exists())
        self.assertEqual(again.decide(out["id"], True, "phone"), "already expired; the first answer won")

    def test_fences_a_git_dir_and_a_tracked_name_are_refused(self):
        (self.trash / "repo").mkdir()
        (self.trash / "repo" / ".git").mkdir()
        self.put("t.txt"), self.put("ok.txt")
        self.tracked = {"t.txt"}
        out = self.d.file("desk", "all")
        self.assertEqual(out["entries"], 1)
        self.assertEqual(len(out["refused"]), 2)
        self.assertTrue(all(x.startswith(("repo", "t.txt")) for x in out["refused"]))
        with self.assertRaises(deletes.DeleteError):
            self.d.file("desk", ["nope"])

    def test_a_wrong_room_or_garbage_tap_does_nothing(self):
        self.put("a.txt")
        out = self.d.file("desk", "all")
        for data in (f"d:other:{out['id']}:a", "d:tsar:zzzz:a", None, "x"):
            self.d.tap(data)
        self.assertTrue((self.trash / "a.txt").exists())


class Honesty(Base):
    def test_a_large_sweep_is_one_card_with_the_full_list_behind_it_and_the_tap_deletes_exactly_that_list(self):
        names = [f"entry_with_a_fairly_long_name_{n:03d}.txt" for n in range(99)]
        for name in names:
            self.put(name)
        out = self.d.file("desk", "all")
        self.assertEqual(out["entries"], 99)
        ask = self.store.events[out["ask"]]
        self.assertEqual(len([e for e in self.store.events.values() if e["kind"] == "ask"]), 1)
        self.assertIn("Delete 99 entries (", ask["body"])
        self.assertNotIn(names[0], ask["body"])                              # the face carries count and size, the names are behind it
        listed = [n for n, _ in ask["meta"]["delete_list"]]
        stored = [e["name"] for e in self.d._rows()[out["id"]]["entries"]]
        self.assertEqual((listed, stored), (names, names))                  # what the owner can open is what the tap deletes
        self.put("later.txt")
        self.d.tap(f"d:{ROOM}:{out['id']}:a")
        self.assertEqual(sorted(p.name for p in self.trash.iterdir()), [".gitignore", "later.txt"])

    def test_a_list_over_the_card_bound_is_refused_by_name_not_cut(self):
        for n in range(3):
            self.put(f"{'n' * 40}_{n}.txt")
        with mock.patch.object(deletes, "LIST_CHARS", 100):
            with self.assertRaises(deletes.DeleteError) as caught:
                self.d.file("desk", "all")
            self.assertIn("smaller batches", str(caught.exception))
            self.assertEqual(self.d.file("desk", [f"{'n' * 40}_0.txt"])["entries"], 1)

    def test_a_directory_that_fails_midway_is_reported_as_partly_deleted(self):
        folder = self.put("dir/")
        (folder / "a.txt").write_text("x")
        (folder / "b.txt").write_text("x")
        out = self.d.file("desk", ["dir"])

        def half(path):
            (pathlib.Path(path) / "a.txt").unlink()
            raise PermissionError("b.txt is open")
        with mock.patch.object(deletes.shutil, "rmtree", side_effect=half):
            self.d.tap(f"d:{ROOM}:{out['id']}:a")
        self.assertTrue(folder.exists())
        self.assertIn("deleted 0 of 1", self.sent[-1][0])
        self.assertIn("PARTLY deleted", self.sent[-1][0])


class Resilience(Base):
    """Fable F1: no tap, however it fails, may hold the spool; an approved request always ends and says how."""

    def test_an_already_decided_tap_during_a_send_outage_does_not_raise(self):
        self.put("a.txt")
        out = self.d.file("desk", "all")
        self.d.tap(f"d:{ROOM}:{out['id']}:a")

        def down(*args, **kwargs):
            raise telegram.TelegramError("send: down")
        self.d.send = down
        self.d.tap(f"d:{ROOM}:{out['id']}:a")                    # the "already done" reply cannot go out: still no raise

    def test_an_execute_that_raises_after_approval_still_ends_and_says_so(self):
        self.put("a.txt")
        out = self.d.file("desk", "all")
        with mock.patch.object(self.d, "_execute", side_effect=deletes.DeleteError("trash/ vanished")):
            self.d.tap(f"d:{ROOM}:{out['id']}:a")
        self.assertEqual(self.d._rows()[out["id"]]["state"], "done")
        self.assertIn("execution failed", self.sent[-1][0])
        self.assertTrue(self.log.answers_of(out["ask"]))          # the Desk item closed

    def test_a_raising_tap_does_not_hold_the_spool_and_a_steward_or_unknown_tap_is_answered(self):
        from room import registry, service
        patch = mock.patch.object(registry, "PATH", self.tmp / "rooms.json")
        patch.start()
        self.addCleanup(patch.stop)
        calls = []
        t = telegram.Telegram(self.store, self.log, ARC, lambda: ["oc"], path=self.tmp / "telegram.json",
                              api=lambda token, method, params, timeout: calls.append((method, params)) or [],
                              now=lambda: 1.0, shared=self.tmp / "spool", rooms=lambda: [ROOM], legacy=lambda: {})
        self.addCleanup(t._release)
        t.deletes = self.d
        (self.tmp / "telegram.json").write_text(json.dumps({"token": TOKEN, "user_id": UID}), encoding="utf-8")
        cfg = t._reload()

        def tap(n, data):
            return t._handle(cfg, {"update_id": n, "callback_query": {"id": "c", "data": data, "from": {"id": UID},
                                                                      "message": {"chat": {"id": UID, "type": "private"}}}})
        self.assertEqual(tap(1, f"d:{service.ID}:{'a' * 12}:a"), 1)       # the Steward is no registry row, yet its tap is taken
        self.assertEqual(tap(2, f"d:nowhere:{'a' * 12}:a"), 0)
        self.assertIn(("answerCallbackQuery", {"callback_query_id": "c", "text": "Not accepted"}), calls)
        self.assertEqual(tap(3, f"d:{ROOM}:{'b' * 12}:a"), 1)             # an accepted tap for THIS room: the one the drain will run
        self.assertEqual(len(route.pending(t.shared, t.room_id)), 1)
        with mock.patch.object(t.deletes, "tap", side_effect=RuntimeError("boom")) as failing:
            t._drain()
        failing.assert_called_once()                                     # the failing tap really ran
        self.assertEqual(route.pending(t.shared, t.room_id), [])         # and its file is gone: the spool moves on


class Callbacks(Base):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(registry, "PATH", self.tmp / "rooms.json")
        patch.start()
        self.addCleanup(patch.stop)
        self.calls = []
        self.t = telegram.Telegram(self.store, self.log, ARC, lambda: ["oc"], path=self.tmp / "telegram.json",
                                   api=lambda token, method, params, timeout: self.calls.append((method, params)) or [],
                                   now=lambda: 1.0, shared=self.tmp / "spool", rooms=lambda: [ROOM], legacy=lambda: {})
        self.t.deletes = self.d
        self.addCleanup(self.t._release)
        (self.tmp / "telegram.json").write_text(json.dumps({"token": TOKEN, "user_id": UID}), encoding="utf-8")

    def cb(self, n, data, uid=UID, chat=UID, kind="private"):
        return {"update_id": n, "callback_query": {"id": "c", "data": data, "from": {"id": uid},
                                                   "message": {"chat": {"id": chat, "type": kind}}}}

    def test_the_owners_tap_is_spooled_then_drained_into_the_delete(self):
        self.put("a.txt")
        out = self.d.file("desk", "all")
        cfg = self.t._reload()
        self.assertEqual(self.t._handle(cfg, self.cb(1, f"d:{ROOM}:{out['id']}:a")), 1)
        self.t._drain()
        self.assertFalse((self.trash / "a.txt").exists())
        self.assertIn(("answerCallbackQuery", {"callback_query_id": "c", "text": "Recorded"}), self.calls)

    def test_a_tap_from_anyone_else_or_another_chat_is_dropped(self):
        self.put("a.txt")
        out = self.d.file("desk", "all")
        cfg = self.t._reload()
        for update in (self.cb(1, f"d:{ROOM}:{out['id']}:a", uid=7), self.cb(2, f"d:{ROOM}:{out['id']}:a", chat=7),
                       self.cb(3, f"d:{ROOM}:{out['id']}:a", kind="group"), self.cb(4, f"d:nowhere:{out['id']}:a")):
            self.assertEqual(self.t._handle(cfg, update), 0)
        self.t._drain()
        self.assertTrue((self.trash / "a.txt").exists())


CID = "b" * 32


class CreatedEntries(Base):
    """P46-18: a folder trash.move_created moved (its record beside it, its BOOT.md stamp) is the one .git-holding entry the broker lists and deletes."""

    def made(self, name="made.1234", record=True, stamp=CID, record_stamp=CID, entry_in_record=None):
        folder = self.trash / name
        (folder / "canon").mkdir(parents=True)
        (folder / "canon" / "BOOT.md").write_text(f"---\ncreate: {stamp}\n---\n", encoding="utf-8")
        (folder / ".git" / "objects").mkdir(parents=True)
        packed = folder / ".git" / "objects" / "pack"
        packed.write_text("x" * 50)
        packed.chmod(stat.S_IREAD)                                  # git's object files are read-only
        if record:
            (self.trash / ".created").mkdir(exist_ok=True)
            (self.trash / ".created" / f"{name}.json").write_text(json.dumps({"entry": entry_in_record or name, "create_id": record_stamp}), encoding="utf-8")
        return folder

    def test_a_proved_entry_is_listed_with_its_git_and_the_record_is_not(self):
        folder = self.made()
        self.put("a.txt")
        out = self.d.file("desk", "all")
        self.assertEqual(out["entries"], 2)                                   # a.txt and the folder; .created is no entry
        listed = dict(self.store.events[out["ask"]]["meta"]["delete_list"])
        self.assertEqual(set(listed), {"a.txt", folder.name})
        self.assertGreater(listed[folder.name], 50)                           # the .git file's bytes count on the owner's card
        with self.assertRaises(deletes.DeleteError):
            self.d.file("desk", [".created"])

    def test_a_lookalike_is_refused_every_way(self):
        for label, kwargs in (("no record", {"record": False}), ("a record for another entry", {"entry_in_record": "other.9999"}),
                              ("a record for another create", {"record_stamp": "c" * 32}), ("no stamp", {"stamp": ""})):
            with self.subTest(label), self.assertRaisesRegex(deletes.DeleteError, "holds a .git"):
                self.made(**kwargs)
                try:
                    self.d.file("desk", ["made.1234"])
                finally:
                    shutil.rmtree(self.trash / "made.1234", onexc=lambda f, p, e: (os.chmod(p, stat.S_IWRITE), f(p)))
                    shutil.rmtree(self.trash / ".created", ignore_errors=True)

    def test_a_nested_git_inside_a_proved_entry_is_still_refused(self):
        folder = self.made()
        (folder / "sub" / ".git").mkdir(parents=True)
        with self.assertRaisesRegex(deletes.DeleteError, "holds a .git"):
            self.d.file("desk", [folder.name])

    def test_the_approved_delete_removes_the_folder_with_its_read_only_git_and_its_record(self):
        folder = self.made()
        out = self.d.file("desk", [folder.name])
        self.d.tap(f"d:{ROOM}:{out['id']}:a")
        self.assertFalse(folder.exists())
        self.assertFalse((self.trash / ".created" / f"{folder.name}.json").exists())
        self.assertIn("deleted 1 of 1", self.sent[-1][0])

    def test_the_stamp_is_checked_again_at_execute(self):
        folder = self.made()
        out = self.d.file("desk", [folder.name])
        (folder / "canon" / "BOOT.md").write_text("---\ncreate: someone-else\n---\n", encoding="utf-8")
        self.d.tap(f"d:{ROOM}:{out['id']}:a")
        self.assertTrue(folder.exists())
        self.assertIn("no longer provably a folder a Create made", self.sent[-1][0])

    def test_file_once_files_a_new_entry_and_finds_any_earlier_request_in_every_state_without_a_second_ask(self):
        self.put("e.txt")
        first = self.d.file_once("stew", "e.txt")
        asks = len([e for e in self.store.events.values() if e.get("kind") == "ask"])
        self.assertEqual(asks, 1)
        for decide in (lambda: None, lambda: self.d.tap(f"d:{ROOM}:{first['id']}:d")):          # pending, then denied
            again = self.d.file_once("stew", "e.txt")
            self.assertEqual((again["id"], again["ask"]), (first["id"], first["ask"]))
            self.assertEqual(len([e for e in self.store.events.values() if e.get("kind") == "ask"]), 1)
            decide()
        self.assertEqual(self.d.file_once("stew", "e.txt")["state"], "denied")
        self.put("f.txt")
        self.assertNotEqual(self.d.file_once("stew", "f.txt")["id"], first["id"])                # another entry is its own request

    def test_file_once_returns_a_pending_or_approved_row_before_a_decided_one_and_never_asks_again(self):
        self.put("e.txt")
        old = self.d.file("desk", ["e.txt"])
        self.d.tap(f"d:{ROOM}:{old['id']}:d")                                                 # the first row is denied; a later one is pending
        later = self.d.file("desk", ["e.txt"])
        asks = len([e for e in self.store.events.values() if e.get("kind") == "ask"])
        got = self.d.file_once("stew", "e.txt")
        self.assertEqual((got["id"], got["state"]), (later["id"], "pending"))
        self.assertEqual(len([e for e in self.store.events.values() if e.get("kind") == "ask"]), asks)

    def test_an_unreadable_subtree_refuses_the_measure_instead_of_counting_less(self):
        folder = self.put("dir/")
        (folder / "inner.txt").write_text("x")
        real = os.walk

        def failing(path, **kw):
            kw["onerror"](PermissionError(13, "Access is denied", str(folder / "locked")))
            return real(path, **kw)
        with mock.patch.object(deletes.os, "walk", side_effect=failing), self.assertRaisesRegex(deletes.DeleteError, "cannot inspect .*locked"):
            deletes.measure(folder)

    def test_the_tracked_check_is_skipped_only_for_the_stewards_own_workspace_with_no_git_above_it(self):
        workspace = self.tmp / "steward" / "workspace"
        workspace.mkdir(parents=True)

        def deletes_for(room, project):
            return deletes.Deletes(self.store, self.log, ARC, lambda *a, **k: None, room, path=self.tmp / "r2.json", project=project)
        with mock.patch.object(deletes.service, "lookup", return_value={"project_dir": str(workspace)}), \
                mock.patch.object(deletes.subprocess, "run", side_effect=OSError("git is not asked")):
            self.assertEqual(deletes_for("steward", workspace)._tracked(), set())          # the workspace: nothing there can be tracked
            with self.assertRaisesRegex(deletes.DeleteError, "git could not say"):
                deletes_for("tsar", workspace)._tracked()                                    # another room's root with no .git still asks git
            with self.assertRaisesRegex(deletes.DeleteError, "git could not say"):
                deletes_for("steward", self.tmp)._tracked()                                  # a path that is not the Steward's workspace
            (self.tmp / "steward" / ".git").mkdir()
            with self.assertRaisesRegex(deletes.DeleteError, "git could not say"):
                deletes_for("steward", workspace)._tracked()                                 # a git folder above it: a failing git still refuses


CID2 = "c" * 32


class RetiredHomes(Base):
    """P46-20 B: a retired room home a Create made is the broker's other kind of entry: filed from a proved receipt, measured by names and sizes,
    and deleted IN PLACE on the owner's answer after the proof is made again. The registry's retired list and live rows are faked."""

    def setUp(self):
        super().setUp()
        self.local = self.tmp / "local"
        self.homes = self.local / "TSaR" / "rooms"
        self.homes.mkdir(parents=True)
        patcher = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.retired, self.live, self.unreadable = [], [], False

        def retired_homes(path=None):
            if self.unreadable:
                raise registry.RegistryError("torn")
            return list(self.retired)

        def load(path=None):
            if self.unreadable:
                raise registry.RegistryError("torn")
            return {f"r{i}": {"id": f"r{i}", "room_home": home} for i, home in enumerate(self.live)}
        for name, fake in (("retired_homes", retired_homes), ("load", load)):
            patcher = mock.patch.object(registry, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def home(self, name="alpha", stamp=CID, retired=True):
        """A booted retired home: state\\room.db, a chair token, a read-only file in a chair's work\\, and (with `stamp`) create.json at the root."""
        home = self.homes / name
        (home / "state").mkdir(parents=True)
        (home / "chairs" / "oc" / "work").mkdir(parents=True)
        (home / "state" / "room.db").write_text("d" * 40)
        (home / "chairs" / "oc" / "token").write_text("t" * 20)
        locked = home / "chairs" / "oc" / "work" / "ro.txt"
        locked.write_text("r")
        locked.chmod(stat.S_IREAD)
        if stamp:
            (home / "create.json").write_text(json.dumps({"create_id": stamp}), encoding="utf-8")
        if retired:
            self.retired.append(str(home))
        return home

    def asks(self):
        return len([e for e in self.store.events.values() if e.get("kind") == "ask"])

    def test_a_proved_home_is_one_request_with_a_home_entry_measured_by_names_and_it_needs_no_trash(self):
        home = self.home()
        shutil.rmtree(self.trash)                                           # this broker's project has no trash/ at all
        out = self.d.file_home_once("stew", str(home), CID)
        self.assertEqual((out["entries"], out["refused"], out["phone"]), (1, [], "sent"))
        [entry] = self.d._rows()[out["id"]]["entries"]
        stamp_bytes = len(json.dumps({"create_id": CID}))
        self.assertEqual((entry["home"], entry["create_id"], entry["kind"], entry["files"], entry["bytes"]), (str(home), CID, "d", 4, 40 + 20 + 1 + stamp_bytes))
        self.assertEqual(self.store.events[out["ask"]]["meta"]["delete_list"][0][0], "alpha (retired room home)")
        self.assertIn("retired room homes", self.sent[0][0])
        self.assertNotIn("trash/", self.sent[0][0])

    def test_a_second_call_finds_the_request_in_every_state_and_asks_nobody_again(self):
        home = self.home()
        first = self.d.file_home_once("stew", str(home), CID)
        for decide in (lambda: None, lambda: self.d.tap(f"d:{ROOM}:{first['id']}:d")):          # pending, then denied
            again = self.d.file_home_once("stew", str(home), CID)
            self.assertEqual((again["id"], again["ask"], self.asks()), (first["id"], first["ask"], 1))
            decide()
        self.assertEqual(self.d.file_home_once("stew", str(home), CID)["state"], "denied")
        self.assertTrue(home.exists())

    def test_a_later_create_on_the_same_path_gets_its_own_request_and_each_executes_on_its_own_stamp(self):
        home = self.home()
        old = self.d.file_home_once("stew", str(home), CID)
        (home / "create.json").write_text(json.dumps({"create_id": CID2}), encoding="utf-8")      # the path, reused by a later create
        new = self.d.file_home_once("stew", str(home), CID2)
        self.assertNotEqual(new["id"], old["id"])
        self.assertEqual(self.asks(), 2)
        self.assertEqual(self.d.file_home_once("stew", str(home), CID)["id"], old["id"])          # the old create still finds its own
        self.d.tap(f"d:{ROOM}:{old['id']}:a")                                                    # the old request, the new create's stamp
        self.assertTrue(home.exists())
        self.assertIn("create stamp is not this create's", self.sent[-1][0])
        self.d.tap(f"d:{ROOM}:{new['id']}:a")
        self.assertFalse(home.exists())
        self.assertIn("deleted 1 of 1", self.sent[-1][0])

    def test_a_home_that_is_not_provably_this_creates_retired_one_is_refused_and_nothing_is_filed(self):
        def elsewhere():
            home = self.tmp / "elsewhere" / "alpha"
            home.mkdir(parents=True)
            (home / "create.json").write_text(json.dumps({"create_id": CID}), encoding="utf-8")
            self.retired.append(str(home))
            return home

        def holding_a_git():
            home = self.home("gitty")
            (home / "chairs" / "oc" / "work" / ".git").mkdir()
            return home

        def unreadable():
            self.unreadable = True
            return self.home("torn")

        def live():
            home = self.home("busy")
            self.live.append(str(home))
            return home

        def missing():
            home = self.homes / "gone"
            self.retired.append(str(home))
            return home
        cases = [("outside the rooms folder", elsewhere, CID, "not the default home"),
                 ("nested in a home", lambda: self.home("outer") / "chairs", CID, "not the default home"),
                 ("the steward's own name", lambda: self.home("steward"), CID, "not the default home"),
                 ("a relative path", lambda: pathlib.Path("alpha"), CID, "not the default home"),
                 ("a live row on it", live, CID, "not a retired one"),
                 ("not in retired_homes", lambda: self.home("fresh", retired=False), CID, "not a retired one"),
                 ("no stamp", lambda: self.home("bare", stamp=None), CID, "create stamp"),
                 ("another create's stamp", lambda: self.home("theirs", stamp=CID2), CID, "create stamp"),
                 ("a bad create id", lambda: self.home("badid"), "nope", "32-hex"),
                 ("a home that is missing", missing, CID, "missing"),
                 ("a .git inside", holding_a_git, CID, "holds a .git"),
                 ("an unreadable registry", unreadable, CID, "will not read")]
        for label, build, create_id, why in cases:
            with self.subTest(label):
                path = build()
                with self.assertRaisesRegex(deletes.DeleteError, why):
                    self.d.file_home_once("stew", str(path), create_id)
                self.assertEqual((self.asks(), self.sent), (0, []))
                self.unreadable = False

    def test_the_approved_delete_removes_that_home_alone_including_its_read_only_files(self):
        home, other = self.home(), self.home("beta", stamp=CID2)
        out = self.d.file_home_once("stew", str(home), CID)
        self.d.tap(f"d:{ROOM}:{out['id']}:a")
        self.assertFalse(home.exists())
        self.assertTrue((other / "state" / "room.db").exists())
        self.assertIn("deleted 1 of 1", self.sent[-1][0])
        self.assertEqual(self.retired, [str(home), str(other)])             # the registry's list is not this broker's to edit

    def test_an_approved_home_is_kept_and_named_when_it_no_longer_proves_or_measures_the_same(self):
        for label, spoil, why in (("grew", lambda h: (h / "state" / "more").write_text("x"), "changed since the ask"),
                                  ("became_live", lambda h: self.live.append(str(h)), "not a retired one"),
                                  ("lost_stamp", lambda h: (h / "create.json").unlink(), "create stamp"),
                                  ("left_retired", lambda h: self.retired.clear(), "not a retired one")):
            with self.subTest(label):
                home = self.home(label)
                out = self.d.file_home_once("stew", str(home), CID)
                spoil(home)
                self.d.tap(f"d:{ROOM}:{out['id']}:a")
                self.assertTrue((home / "state" / "room.db").exists())
                self.assertIn("NOT fully deleted", self.sent[-1][0])
                self.assertIn(why, self.sent[-1][0])
                self.retired.clear(), self.live.clear()

    def test_nothing_inside_state_or_chairs_is_ever_opened(self):
        home = self.home()
        opened, real = [], io.open

        def spy(file, *args, **kwargs):
            opened.append(os.fspath(file) if not isinstance(file, int) else "")
            return real(file, *args, **kwargs)
        with mock.patch("io.open", spy), mock.patch("builtins.open", spy):
            out = self.d.file_home_once("stew", str(home), CID)
            self.d.tap(f"d:{ROOM}:{out['id']}:a")
        self.assertFalse(home.exists())
        self.assertTrue(any(path.endswith("create.json") for path in opened))             # the control: the spy sees the stamp's open
        self.assertEqual([path for path in opened if str(home / "state") in path or str(home / "chairs") in path], [])


if __name__ == "__main__":
    unittest.main()
