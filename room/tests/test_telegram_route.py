"""oc#274 S2: the shared spool: one poller per bot by lock, routing, namespaced inbox, drain.

    python -m unittest room.tests.test_telegram_route
"""
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import db, registry, telegram
from room import telegram_route as route
from room.store import Store
from room.tests.test_telegram import ARC, TOKEN, UID, FakeApi, update

ROOMS = ["tsar", "kestrel"]
ACCT = route.account("123456789", UID)
# A drive path is not absolute on POSIX, so the fixture folders are spelled per platform.
LOCAL = r"C:\scratch\local" if os.name == "nt" else os.path.realpath("/tmp/scratch/local")
REGISTRY = r"C:\scratch\t\rooms.json" if os.name == "nt" else os.path.realpath("/tmp/scratch/t/rooms.json")
ELSEWHERE = r"C:\elsewhere\machine\rooms.json" if os.name == "nt" else os.path.realpath("/tmp/elsewhere/machine/rooms.json")
SPOOL = r"C:\x\spool" if os.name == "nt" else os.path.realpath("/tmp/x/spool")


class Root(unittest.TestCase):
    """P21-1: the spool's location is its own, so moving the registry file never moves the poll lock, offsets or inboxes."""

    def test_the_default_is_the_machine_folders_spool_whatever_the_registry_path_is(self):
        """P49-13: no fixed machine spool; the default is <machine folder>\\telegram, and registry.PATH never moves it."""
        with mock.patch.dict("os.environ", {"LOCALAPPDATA": LOCAL}):
            os.environ.pop("TELEGRAM_ROOT", None)
            os.environ.pop("ROOM_REGISTRY", None)
            with mock.patch.object(registry, "PATH", pathlib.Path(ELSEWHERE)):
                self.assertEqual(route.root(), pathlib.Path(LOCAL) / "TSaR" / "machine" / "telegram")

    def test_a_synthetic_registry_keeps_its_own_spool(self):
        with mock.patch.dict("os.environ", {"ROOM_REGISTRY": REGISTRY}):
            os.environ.pop("TELEGRAM_ROOT", None)
            self.assertEqual(route.root(), pathlib.Path(REGISTRY).parent / "telegram")

    def test_the_telegram_root_override_wins(self):
        with mock.patch.dict("os.environ", {"TELEGRAM_ROOT": SPOOL, "ROOM_REGISTRY": REGISTRY}):
            self.assertEqual(route.root(), pathlib.Path(SPOOL))


class QueueSnapshot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.spool = pathlib.Path(tmp.name) / "spool"

    def test_accounts_keep_separate_watermarks_and_rows_without_reading_bodies_or_mutating(self):
        first, second = route.account("123", 11), route.account("123", 22)
        for acct in (first, second):
            route.put(self.spool, acct, "tsar", 7, {"text": "PRIVATE BODY"})
        route.put(self.spool, first, "kestrel", 7, {"text": "OTHER BODY"})
        (self.spool / first / "mark_tsar").write_text("7", encoding="utf-8")
        route.save_offset(self.spool, "123", 8)
        route.save_offset(self.spool, "456", 0)
        for path in self.spool.rglob("*"):
            if path.is_file():
                os.utime(path, (1700000000, 1700000000))
        before = {p.relative_to(self.spool): (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.spool.rglob("*") if p.is_file()}
        real_open = pathlib.Path.open

        def open_counter(path, *args, **kwargs):
            if path.suffix == ".json":
                self.fail("queue observation opened an envelope")
            return real_open(path, *args, **kwargs)

        with mock.patch.object(pathlib.Path, "open", open_counter):
            result = route.queue_snapshot(self.spool)
        self.assertEqual(before, {p.relative_to(self.spool): (p.read_bytes(), p.stat().st_mtime_ns)
                                  for p in self.spool.rglob("*") if p.is_file()})
        bot, empty = result["bots"]
        self.assertEqual((bot["bot_id"], bot["saved_offset"], bot["offset_updated_at"]),
                         ("123", 8, "2023-11-14T22:13:20Z"))
        self.assertEqual(sorted((r["dest_room"], r["state"]) for r in bot["updates"]),
                         [("kestrel", "queued"), ("tsar", "delivered"), ("tsar", "queued")])
        self.assertTrue(all(r["spool_updated_at"] == "2023-11-14T22:13:20Z" for r in bot["updates"]))
        self.assertEqual((empty["saved_offset"], empty["updates"]), (0, []))
        self.assertEqual(set(bot), {"bot_id", "saved_offset", "offset_updated_at", "updates"})
        self.assertTrue(all(set(r) == {"update_id", "dest_room", "state", "spool_updated_at"} for r in bot["updates"]))
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_missing_root_and_offset_are_distinct_from_zero_and_junk_is_ignored(self):
        self.assertEqual(route.queue_snapshot(self.spool), {"bots": []})
        route.put(self.spool, "123_11", "tsar", 7, {})
        (self.spool / "unrelated").mkdir()
        (self.spool / "123_11" / "inbox" / "tsar" / "notes.json").write_text("junk", encoding="utf-8")
        bot = route.queue_snapshot(self.spool)["bots"][0]
        self.assertIsNone(bot["saved_offset"])
        self.assertIsNone(bot["offset_updated_at"])
        self.assertEqual(len(bot["updates"]), 1)

    def test_malformed_offset_or_watermark_is_named_without_content(self):
        route.put(self.spool, "123_11", "tsar", 7, {})
        for path, what in ((self.spool / "123" / "offset", "offset"),
                           (self.spool / "123_11" / "mark_tsar", "room watermark")):
            path.parent.mkdir(exist_ok=True)
            path.write_text("PRIVATE broken value", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, f"^Telegram {what} is malformed$"):
                route.queue_snapshot(self.spool)
            path.unlink()

    def test_unreadable_counter_and_listing_are_errors_not_empty_queue(self):
        route.save_offset(self.spool, "123", 8)
        with mock.patch.object(pathlib.Path, "open", side_effect=PermissionError("PRIVATE path")):
            with self.assertRaisesRegex(ValueError, "^Telegram offset is unreadable$"):
                route.queue_snapshot(self.spool)
        with mock.patch.object(pathlib.Path, "iterdir", side_effect=PermissionError("PRIVATE path")):
            with self.assertRaisesRegex(ValueError, "^Telegram queue metadata is unreadable$"):
                route.queue_snapshot(self.spool)

    def test_concurrently_drained_file_is_skipped(self):
        route.put(self.spool, "123_11", "tsar", 7, {})
        real_stat = pathlib.Path.stat

        def stat(path, *args, **kwargs):
            if path.suffix == ".json":
                raise FileNotFoundError()
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(pathlib.Path, "stat", stat):
            self.assertEqual(route.queue_snapshot(self.spool)["bots"][0]["updates"], [])


class Route(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sp = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def go(self, text, reply=None, live=("tsar", "kestrel")):
        return route.route(self.sp, ACCT, text, reply, ROOMS, live)

    def test_order_is_reply_then_prefix_then_newest_running_sender_then_the_one_running_room(self):
        self.assertEqual(self.go("hello", live=("tsar",)), ("tsar", "hello", "only room"))
        route.record_sent(self.sp, ACCT, 11, "kestrel")
        self.assertEqual(self.go("hello"), ("kestrel", "hello", "last sender"))
        route.record_sent(self.sp, ACCT, 12, "tsar")
        self.assertEqual(self.go("hello", reply=11), ("kestrel", "hello", "reply"))       # the reply beats the newest sender
        self.assertEqual(self.go("@tsar do it", reply=11), ("kestrel", "@tsar do it", "reply"))
        self.assertEqual(self.go("@kestrel do it"), ("kestrel", "do it", "prefix"))

    def test_oc289_12b_unaddressed_text_never_goes_to_a_room_that_is_not_running_and_has_no_default(self):
        route.record_sent(self.sp, ACCT, 11, "kestrel")
        route.record_sent(self.sp, ACCT, 12, "tsar")
        self.assertEqual(self.go("hi", live=("kestrel",)), ("kestrel", "hi", "last sender"))      # newest sender tsar is down: next one
        self.assertEqual(self.go("hi", live=("tsar",)), ("tsar", "hi", "last sender"))
        sp = self.sp / "fresh"                                                                  # nobody has sent yet
        self.assertEqual(route.route(sp, ACCT, "hi", None, ROOMS, {"kestrel"}), ("kestrel", "hi", "only room"))
        room, why, how = route.route(sp, ACCT, "hi", None, ROOMS, {"tsar", "kestrel"})            # many running, no sender
        self.assertEqual((room, how), (None, "rejected"))
        self.assertIn("kestrel, tsar", why)
        self.assertIn("@room", why)
        self.assertEqual(route.route(sp, ACCT, "hi", None, ROOMS, set())[::2], (None, "rejected"))

    def test_an_explicit_address_goes_to_a_room_that_is_not_running(self):
        route.record_sent(self.sp, ACCT, 11, "kestrel")
        self.assertEqual(self.go("@kestrel hi", live=("tsar",)), ("kestrel", "hi", "prefix"))
        self.assertEqual(self.go("hi", reply=11, live=("tsar",)), ("kestrel", "hi", "reply"))

    def test_an_unregistered_at_name_is_rejected_by_name_never_delivered(self):
        room, why, how = self.go("@jerb do it")
        self.assertEqual((room, how), (None, "rejected"))
        self.assertIn("@jerb", why)
        self.assertIn("kestrel", why)

    def test_a_colon_or_comma_after_the_name_still_addresses_the_room(self):
        for text in ("@kestrel, do it", "@kestrel: do it", "@kestrel do it"):
            with self.subTest(text=text):
                self.assertEqual(self.go(text), ("kestrel", "do it", "prefix"))

    def test_a_malformed_leading_at_is_rejected_even_with_a_last_sender_and_never_falls_back(self):
        route.record_sent(self.sp, ACCT, 11, "tsar")
        for text in ("@kestrel,do it", "@ do it", "@@kestrel do it"):
            with self.subTest(text=text):
                self.assertEqual((self.go(text)[0], self.go(text)[2]), (None, "rejected"))
        self.assertEqual(self.go("@kestrelX do it")[2], "rejected")
        self.assertEqual(self.go("@kestrel,do it", reply=11)[2], "reply")        # reply-to still outranks the text

    def test_the_typed_name_is_matched_without_case_and_delivered_to_the_registered_spelling(self):
        self.assertEqual(self.go("@KESTREL do it"), ("kestrel", "do it", "prefix"))
        self.assertEqual(route.route(self.sp, ACCT, "@tsar x", None, ["TSaR", "kestrel"], {"TSaR"}), ("TSaR", "x", "prefix"))

    def stew(self, text, reply=None, rooms=ROOMS, live=("tsar", "kestrel")):
        return route.route(self.sp, ACCT, text, reply, rooms, live, ("steward",))

    def test_p23_234_the_builtin_steward_is_addressed_by_its_reserved_id_even_beside_a_same_named_row(self):
        for text in ("@steward hi", "@STEWARD hi", "@steward: hi"):
            with self.subTest(text=text):
                self.assertEqual(self.stew(text), ("steward", "hi", "prefix"))
        self.assertEqual(self.stew("@steward hi", rooms=[*ROOMS, "Steward"])[0], "steward")     # the builtin wins, with its own spelling
        self.assertEqual(self.go("@steward hi")[2], "rejected")                                  # no builtin passed: still a typo

    def test_p23_234_an_unknown_or_longer_name_stays_rejected_and_the_message_lists_the_steward(self):
        room, why, how = self.stew("@stewardx hi")
        self.assertEqual((room, how), (None, "rejected"))
        self.assertIn("steward", why)
        self.assertEqual(self.stew("@stew hi")[2], "rejected")

    def test_p23_234_a_reply_to_a_message_the_steward_sent_goes_to_it_and_never_without_the_builtin_passed(self):
        route.record_sent(self.sp, ACCT, 21, "steward")
        self.assertEqual(self.stew("do it", reply=21, live=("tsar",)), ("steward", "do it", "reply"))
        self.assertEqual(self.go("do it", reply=21)[2], "rejected")                              # no builtin passed: the old behavior
        self.assertEqual(self.go("do it", live=("tsar",)), ("tsar", "do it", "only room"))       # unaddressed, no builtin passed: the Steward never qualifies

    def test_orch409_a_live_steward_that_sent_last_gets_unaddressed_text_as_the_last_sender(self):
        fresh = self.sp / "fresh"
        route.record_sent(fresh, ACCT, 22, "steward")                                           # the steward is the newest sender
        self.assertEqual(route.route(fresh, ACCT, "hi", None, ROOMS, {"kestrel", "steward"}, ("steward",)), ("steward", "hi", "last sender"))
        self.assertEqual(route.route(fresh, ACCT, "hi", None, ROOMS, {"steward"}, ("steward",)), ("steward", "hi", "last sender"))   # even with no room running
        self.assertEqual(route.route(fresh, ACCT, "hi", None, ROOMS, {"kestrel", "steward"})[0], "kestrel")                         # builtin not passed: the old route
        self.assertEqual(route.route(fresh, ACCT, "@kestrel hi", None, ROOMS, {"kestrel", "steward"}, ("steward",)), ("kestrel", "hi", "prefix"))   # an explicit address still wins

    def test_orch409_a_room_that_sent_after_the_steward_gets_the_text(self):
        fresh = self.sp / "fresh"
        route.record_sent(fresh, ACCT, 22, "steward")
        route.record_sent(fresh, ACCT, 23, "kestrel")                                           # a registered room sent later
        self.assertEqual(route.route(fresh, ACCT, "hi", None, ROOMS, {"kestrel", "steward"}, ("steward",)), ("kestrel", "hi", "last sender"))

    def test_orch409_a_steward_that_sent_last_but_is_not_live_is_skipped_for_the_newest_live_room_sender(self):
        fresh = self.sp / "fresh"
        route.record_sent(fresh, ACCT, 22, "kestrel")
        route.record_sent(fresh, ACCT, 23, "steward")                                           # the steward is the newest sender, and down
        self.assertEqual(route.route(fresh, ACCT, "hi", None, ROOMS, {"kestrel", "tsar"}, ("steward",)), ("kestrel", "hi", "last sender"))
        sp = self.sp / "nosender"
        route.record_sent(sp, ACCT, 24, "steward")                                              # only the down steward ever sent
        self.assertEqual(route.route(sp, ACCT, "hi", None, ROOMS, {"kestrel"}, ("steward",)), ("kestrel", "hi", "only room"))
        self.assertEqual(route.route(sp, ACCT, "hi", None, ROOMS, set(), ("steward",))[::2], (None, "rejected"))

    def test_a_stray_file_in_an_inbox_is_skipped_and_the_rest_still_come_back(self):
        route.put(self.sp, ACCT, "tsar", 7, {"text": "a"})
        (self.sp / ACCT / "inbox" / "tsar" / "notes.json").write_text("{}", encoding="utf-8")
        self.assertEqual([(uid, env) for _, uid, _, env in route.pending(self.sp, "tsar")], [(7, {"text": "a"})])

    def test_an_unknown_reply_target_falls_through_and_the_ledger_is_capped(self):
        self.assertEqual(self.go("x", reply=999)[2], "rejected")          # no sender, two running: no default room
        for n in range(route.ROUTES_MAX + 20):
            route.record_sent(self.sp, ACCT, n, "kestrel")
        self.assertEqual(len(route._sent(self.sp, ACCT)), route.ROUTES_MAX)

    def test_ids_of_independent_bots_and_pairings_do_not_collide(self):
        other = route.account("555555555", UID)
        route.record_sent(self.sp, ACCT, 5, "kestrel")
        route.record_sent(self.sp, other, 5, "tsar")
        self.assertEqual(route.route(self.sp, other, "x", 5, ROOMS, ROOMS)[0], "tsar")
        self.assertEqual(route.route(self.sp, ACCT, "x", 5, ROOMS, ROOMS)[0], "kestrel")
        route.put(self.sp, ACCT, "tsar", 7, {"text": "a"})
        route.put(self.sp, other, "tsar", 7, {"text": "b"})
        self.assertEqual(sorted(e["text"] for _, _, _, e in route.pending(self.sp, "tsar")), ["a", "b"])


class Rooms(unittest.TestCase):
    """Two rooms' daemons on one spool and one bot: a Telegram each, each with its own log and OC."""
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)    # registered first, so it runs last: after every lock a test took is released
        self.sp, self.api = self.tmp / "spool", FakeApi()
        patch = mock.patch.object(registry, "PATH", self.tmp / "rooms.json")
        patch.start()
        self.addCleanup(patch.stop)
        (self.tmp / "tel.json").write_text(json.dumps({"token": TOKEN, "user_id": UID}), encoding="utf-8")
        self.logs, self.stores = [], {}
        self.running = set(ROOMS)                              # the peers a probe finds running
        self.t = {name: self.room(name) for name in ROOMS}

    def tearDown(self):
        for t in self.t.values():
            t._release()
        for log in self.logs:
            log.close()

    def room(self, name):
        log, store = db.Log(self.tmp / f"{name}.db"), Store()
        self.logs.append(log)
        self.stores[name] = store
        return telegram.Telegram(store, log, ARC, lambda: ["oc"], path=self.tmp / "tel.json", api=self.api, room_id=name,
                                 shared=self.sp, rooms=lambda: list(ROOMS), probe=lambda r: r in self.running,
                                 legacy=lambda: {r: self.tmp / r for r in ROOMS})

    def says(self, name):
        return [e["body"] for e in self.stores[name].events.values() if e["from"] == "jake"]

    def polls(self):
        return len([c for c in self.api.calls if c[1] == "getUpdates"])

    def test_one_poller_per_bot_and_the_other_room_takes_over_when_it_lets_go(self):
        self.api.batches = [[], []]
        self.t["tsar"].pass_()
        self.t["kestrel"].pass_()
        self.assertEqual(self.polls(), 1)
        self.t["tsar"]._release()
        self.t["kestrel"].pass_()
        self.assertEqual(self.polls(), 2)

    def test_a_text_polled_by_tsar_reaches_the_room_it_is_routed_to_and_only_that_one(self):
        self.api.batches = [[update(5, "@kestrel status?")]]
        self.t["tsar"].pass_()
        self.assertEqual(self.says("tsar"), [])
        self.t["kestrel"].pass_()
        self.assertEqual((self.says("kestrel"), self.polls()), (["[via telegram] status?"], 1))
        self.t["kestrel"].pass_()
        self.assertEqual(len(self.says("kestrel")), 1)

    def test_a_typo_is_rejected_with_a_named_reply_and_the_offset_still_moves(self):
        self.api.batches = [[update(5, "@jerb status?")]]
        self.t["tsar"].pass_()
        self.assertIn("Not delivered", self.api.sent()[0])
        self.assertEqual((route.offset(self.sp, "123456789"), self.says("tsar"), self.says("kestrel")), (6, [], []))

    def test_a_down_room_drains_its_spool_at_its_next_pass_even_with_no_pairing(self):
        self.api.batches = [[update(5, "@kestrel later")]]
        self.t["tsar"].pass_()
        (self.tmp / "tel.json").unlink()                       # the pairing is gone; the backlog is not lost
        self.t["kestrel"].pass_()
        self.assertEqual(self.says("kestrel"), ["[via telegram] later"])

    def test_an_unaddressed_text_goes_to_the_last_sender_and_the_owner_is_told_where(self):
        route.record_sent(self.sp, ACCT, 3, "kestrel")
        self.api.batches = [[update(5, "anyone?")]]
        self.t["tsar"].pass_()
        self.assertEqual(self.api.sent(), ["routed to kestrel"])
        self.t["kestrel"].pass_()
        self.assertEqual(len(self.says("kestrel")), 1)

    def test_oc289_12b_an_unaddressed_text_with_two_rooms_running_and_no_sender_is_rejected_naming_them(self):
        self.api.batches = [[update(5, "anyone?")]]
        self.t["tsar"].pass_()
        self.assertIn("Not delivered: no default room (kestrel, tsar are running)", self.api.sent()[0])
        self.assertEqual((route.offset(self.sp, "123456789"), self.says("tsar"), self.says("kestrel")), (6, [], []))

    def test_oc289_12b_the_one_running_room_takes_it_and_a_down_peer_is_never_the_default(self):
        self.running = {"tsar"}                                # kestrel is not running
        self.api.batches = [[update(5, "anyone?")]]
        self.t["tsar"].pass_()
        self.assertEqual(self.api.sent(), ["routed to tsar"])
        self.assertEqual(len(self.says("tsar")), 1)

    def test_oc289_12b_an_explicit_address_to_a_down_room_is_delivered_with_one_waiting_reply(self):
        self.running = {"tsar"}
        self.api.batches = [[update(5, "@kestrel later")]]
        self.t["tsar"].pass_()
        self.assertEqual(self.api.sent(), ["kestrel is not running; your text waits for it."])
        self.t["kestrel"].pass_()                                # it starts and drains
        self.assertEqual(self.says("kestrel"), ["[via telegram] later"])

    def test_p23_234_at_steward_spools_for_the_steward_daemon_which_drains_it_as_one_the_owner_say(self):
        stew = self.room("steward")
        self.t["steward"] = stew                                  # tearDown releases it
        self.running = {*ROOMS, "steward"}
        self.api.batches = [[update(5, "@steward status?")]]
        self.t["tsar"].pass_()
        self.assertEqual((self.api.sent(), self.says("tsar"), self.says("steward")), ([], [], []))      # spooled, not yet drained
        stew.pass_()
        stew.pass_()
        self.assertEqual(self.says("steward"), ["[via telegram] status?"])
        self.assertEqual((self.says("tsar"), self.says("kestrel")), ([], []))

    def test_p23_234_at_steward_while_it_is_down_waits_with_one_reply_and_drains_late(self):
        self.api.batches = [[update(5, "@steward later")]]       # steward is not in self.running
        self.t["tsar"].pass_()
        self.assertEqual(self.api.sent(), ["steward is not running; your text waits for it."])
        stew = self.room("steward")
        self.t["steward"] = stew
        stew.pass_()
        self.assertEqual(self.says("steward"), ["[via telegram] later"])

    def test_no_oc_in_the_target_room_is_told_to_the_owner_by_name(self):
        self.t["kestrel"].oc_holders = lambda: []
        self.api.batches = [[update(5, "@kestrel hello")]]
        self.t["tsar"].pass_()
        self.t["kestrel"].pass_()
        self.assertEqual(self.api.sent(), ["No OC is seated in kestrel, so that was not delivered."])
        self.assertEqual(route.pending(self.sp, "kestrel"), [])

    def notes(self, name):
        return [e["body"] for e in self.stores[name].events.values() if e["from"] == "room"]

    def test_a_text_nobody_could_be_told_about_is_kept_in_the_log_before_the_file_goes(self):
        self.t["kestrel"].oc_holders = lambda: []
        self.api.batches = [[update(5, "@kestrel keep this")]]
        self.t["tsar"].pass_()
        self.api.fail = {"sendMessage": "network down"}
        self.t["kestrel"].pass_()
        self.assertTrue(any("keep this" in body for body in self.notes("kestrel")))
        self.assertEqual(route.pending(self.sp, "kestrel"), [])

    def test_an_envelope_without_text_is_recorded_and_dropped_not_a_stalled_drain(self):
        bad = [[1], 5, {"text": 5}, {}, "text"]
        for n, envelope in enumerate(bad, start=9):
            route.put(self.sp, ACCT, "kestrel", n, envelope)
        route.put(self.sp, ACCT, "kestrel", 20, {"text": "after"})
        self.t["kestrel"].pass_()
        self.assertEqual(self.says("kestrel"), ["[via telegram] after"])
        self.assertEqual(len([b for b in self.notes("kestrel") if "without text" in b]), len(bad))
        self.assertEqual(route.pending(self.sp, "kestrel"), [])

    def test_the_old_per_room_offset_seeds_the_shared_one_once_and_a_config_for_another_bot_releases_the_lock(self):
        for name, value in (("tsar", "41"), ("kestrel", "57")):          # the HIGHEST wins; no room is special
            (self.tmp / name).mkdir()
            (self.tmp / name / "telegram_offset_123456789").write_text(value, encoding="utf-8")
        self.api.batches = [[]]
        self.t["tsar"].pass_()
        self.assertEqual(self.api.calls[0][2]["offset"], 57)
        (self.tmp / "tel.json").write_text(json.dumps({"token": "555555555:" + "C" * 30, "user_id": UID}), encoding="utf-8")
        self.api.batches = [[]]
        self.t["tsar"].pass_()
        self.assertEqual(self.t["tsar"].pollock.botid, "555555555")
        self.api.batches = [[]]
        free = route.PollLock(self.sp, "123456789")
        self.addCleanup(free.release)
        self.assertTrue(free.try_acquire())                                              # the old bot's lock is free

    def test_the_token_is_in_no_spool_file(self):
        self.api.batches = [[update(5, "@kestrel hi")]]
        self.t["tsar"].pass_()
        for p in self.sp.rglob("*"):
            if p.is_file() and p.name != "poll.lock":
                self.assertNotIn("AAEhBP0av28", p.read_text(encoding="utf-8"))
