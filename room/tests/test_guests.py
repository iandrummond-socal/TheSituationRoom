"""Guest messaging (oc#202, canon/build-specs/contracts/guest_contract.md): registration, the credential path, the three tools,
directed-only mail served at most once, no relay file, and the connector.

    python -m unittest room.tests.test_guests
"""
import http.client
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import attest, bridge, claude_knock, codex, config, db, guest, guest_room, guests as guests_mod, jsonstore, mcp, roomconfig, seatreg
from room.roomconfig import Chair, RoomConfig
from room.server import make_server
from room.store import Store
from room.tests import codex_pin

ARC = config.ROOM_ARC
CHAIRS = ("cc1", "cc2", "oc")


def rpc(method, **params):
    return {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(os.path.realpath(self._tmp.name))       # /var is a link on macOS
        jsonstore._cache.clear()
        was = roomconfig.freeze(RoomConfig(chairs={c: Chair("claude", roles=("OC",) if c == "oc" else ("ENG",), arc=ARC)
                                                   for c in CHAIRS}))
        self.addCleanup(roomconfig.freeze, was)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.relay = set()
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        for c in CHAIRS:
            self.chairs.mint(c)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.guests = guests_mod.Guests(self.store, self.log, relay_names=lambda: self.relay, directory=self.dir / "guests")
        self.room.guests = self.guests
        self.groom = guest_room.GuestRoom(self.room, self.guests)
        self.srv = make_server(self.store, "tok", port=0, room=self.room, chairs=self.chairs)
        self.srv.guests, self.srv.guest_room = self.guests, self.groom
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    # ---- helpers
    def owner(self, path, body=None, origin=True):
        headers = {"Content-Type": "application/json", "X-Room-Token": "tok", **({"Origin": self.url} if origin else {})}
        return self._post(path, body, headers) if body is not None else self._get(path, headers)

    def _get(self, path, headers):
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url + path, headers=headers), timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def _post(self, path, body, headers):
        req = urllib.request.Request(self.url + path, method="POST", headers=headers, data=json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def add(self, name="cowork"):
        out = self.guests.add(name)
        return out, guest.token_of(name, self.dir / "guests")

    def call(self, name, token, tool, args=None, path="/guest/mcp", header="X-Room-Guest"):
        headers = {"Content-Type": "application/json", header: name, "Authorization": f"Bearer {token}"}
        code, out = self._post(path, rpc("tools/call", name=tool, arguments=args or {}), headers)
        return code, out

    def result(self, name, token, tool, args=None):
        code, out = self.call(name, token, tool, args)
        self.assertEqual(code, 200, out)
        return out["result"]

    def chair_say(self, room, chair, to, body="hi"):
        return mcp.handle(room, chair, rpc("tools/call", name="say", arguments={"to": to, "body": body}))["result"]


class Registration(Base):
    def test_a_guest_is_added_its_token_lands_in_a_file_and_nowhere_else(self):
        out, token = self.add()
        self.assertEqual(set(out), {"name", "fingerprint", "added"})
        self.assertNotIn(token, json.dumps(out))
        self.assertNotIn(token, (self.dir / "guests" / "guests.json").read_text(encoding="utf-8"))
        self.assertNotIn(token, json.dumps([e for e in self.store.all_events()]))
        self.assertEqual(len(token), 43)

    def test_names_that_collide_are_refused_each_by_name(self):
        self.relay = {"declaredpal"}
        for bad, word in [("oc", "seat"), ("cc1", "seat"), ("jake", "reserved"), ("room", "reserved"), ("phone", "reserved"),
                          ("huddle", "reserved"), ("all", "reserved"), ("eng", "reserved"), ("qc", "reserved"),
                          ("declaredpal", "relay"), ("Cowork", "lowercase"), ("a", "lowercase"), ("co-work", "lowercase"),
                          ("x" * 17, "lowercase")]:
            with self.assertRaises(guests_mod.GuestError, msg=bad) as cm:
                self.guests.add(bad)
            self.assertIn(word, str(cm.exception), bad)
        self.assertEqual(self.guests.names(), frozenset())

    def test_a_seat_label_is_refused_and_a_revoked_name_is_never_reused(self):
        with mock.patch.object(roomconfig, "id_label", lambda c: "pal" if c == "cc1" else None):
            with self.assertRaises(guests_mod.GuestError):
                self.guests.add("pal")
        self.add()
        self.guests.revoke("cowork")
        self.assertEqual(self.guests.names(strict=True), frozenset({"cowork"}))
        with self.assertRaises(guests_mod.GuestError) as cm:
            self.guests.add("cowork")
        self.assertIn("never reused", str(cm.exception))

    def test_a_corrupt_registry_is_refused_by_add_and_left_as_it_was(self):
        self.add()
        path = self.dir / "guests" / "guests.json"
        path.write_text('{"cowork": {"sha256"', encoding="utf-8")
        with self.assertRaises(guests_mod.GuestError):
            self.guests.names(strict=True)
        with self.assertRaises(guests_mod.GuestError) as cm:
            self.guests.add("chatgpt")
        self.assertIn("will not read", str(cm.exception))
        self.assertEqual(path.read_text(encoding="utf-8"), '{"cowork": {"sha256"')
        self.assertFalse((self.dir / "guests" / "chatgpt.token").exists())

    def test_the_first_add_on_a_missing_registry_still_works(self):
        self.assertEqual(self.add()[0]["name"], "cowork")

    def test_a_race_of_same_name_adds_registers_one_and_its_token_matches_the_row(self):
        n, gate, results = 8, threading.Barrier(8), []

        def go():
            gate.wait()
            try:
                results.append(self.guests.add("cowork")["fingerprint"])
            except guests_mod.GuestError as e:
                results.append(e)
        threads = [threading.Thread(target=go) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len([r for r in results if isinstance(r, str)]), 1)
        token = guest.token_of("cowork", self.dir / "guests")
        self.assertEqual(guests_mod._sha(token)[:16], results[[isinstance(r, str) for r in results].index(True)])
        self.assertEqual(guests_mod._sha(token), jsonstore.load(self.dir / "guests" / "guests.json")["cowork"]["sha256"])

    def test_a_second_revoke_is_refused_and_records_no_second_event(self):
        self.add()
        self.guests.revoke("cowork")
        with self.assertRaises(guests_mod.GuestError) as cm:
            self.guests.revoke("cowork")
        self.assertIn("already revoked", str(cm.exception))
        with self.assertRaises(guests_mod.GuestError) as cm:
            self.guests.revoke("nobody")
        self.assertIn("not a guest", str(cm.exception))
        events = [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == "guest_revoked"]
        self.assertEqual(len(events), 1)
        self.assertEqual(self.owner("/api/guests", {"op": "revoke", "name": "cowork"})[0], 400)

    def test_a_non_string_name_is_a_400_by_the_route_and_a_refusal_by_revoke(self):
        for op in ("add", "revoke"):
            for name in (["cowork"], 7, None, {"a": 1}):
                code, out = self.owner("/api/guests", {"op": op, "name": name})
                self.assertEqual(code, 400, (op, name))
                self.assertIn("a string", out["detail"])
        with self.assertRaises(guests_mod.GuestError):
            self.guests.revoke(["cowork"])
        self.assertEqual(self.guests.names(), frozenset())

    def test_a_token_file_that_will_not_unlink_does_not_turn_a_revoke_into_an_error(self):
        _, token = self.add()
        with mock.patch.object(pathlib.Path, "unlink", side_effect=PermissionError(13, "Access is denied")):
            code, out = self.owner("/api/guests", {"op": "revoke", "name": "cowork"})
        self.assertEqual((code, out["guest"]["revoked"]), (200, True), out)
        ev = [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == "guest_revoked"]
        self.assertEqual([e["meta"]["token_file_left"] for e in ev], ["Access is denied"])
        self.assertTrue((self.dir / "guests" / "cowork.token").exists())
        self.assertEqual(self.call("cowork", token, "inbox")[0], 403, "the registry row refuses the leftover token")

    def test_a_guest_name_can_never_be_a_seat_id_so_a_seat_cannot_share_a_guests_mail(self):
        """The seat grammar is <role>_<cc|cx>[n] with an underscore and a guest name has none. If the seat grammar loosens
        this trips, and a seat registry check against guest names is owed (QCA room:172497, oc room:172658)."""
        for seat in ("eng_cc1", "desk_cc", "rev_cx", "qca_cx", "val_cc", "oc_cc"):
            self.assertIsNone(guests_mod.NAME_RE.fullmatch(seat), seat)
        for name in ("cowork", "chatgpt", "eng1", "desk", "val2", "engcc1"):
            self.assertIsNone(roomconfig.SEAT_ID.fullmatch(name), name)
            self.assertIsNotNone(guests_mod.NAME_RE.fullmatch(name), name)
            with self.assertRaises(seatreg.SeatError):
                seatreg._check_name(name, Chair("claude", roles=("ENG",), arc=ARC))

    def test_the_cockpit_route_adds_and_revokes_echoes_the_row_and_never_the_token(self):
        code, out = self.owner("/api/guests", {"op": "add", "name": "cowork"})
        self.assertEqual(code, 200, out)
        token = guest.token_of("cowork", self.dir / "guests")
        self.assertNotIn(token, json.dumps(out))
        self.assertEqual(out["guest"]["name"], "cowork")
        self.assertEqual(out["connector"]["env"]["ROOM_ID"], config.PROJECT)       # the page's setup text reads this
        self.assertEqual((out["guest"]["revoked"], out["guest"]["unread"], out["guest"]["last_seen"]), (False, 0, None))
        code, out = self.owner("/api/guests", {"op": "add", "name": "oc"})
        self.assertEqual(code, 400)
        self.assertIn("seat", out["detail"])
        code, out = self.owner("/api/guests", {"op": "revoke", "name": "cowork"})
        self.assertEqual((code, out["guest"]["revoked"], "connector" in out), (200, True, False))
        self.assertFalse((self.dir / "guests" / "cowork.token").exists())
        self.assertEqual(self.owner("/api/guests")[1]["guests"][0]["name"], "cowork")

    def test_the_route_is_strict_about_origin_and_refuses_an_unknown_key_by_name(self):
        self.assertEqual(self.owner("/api/guests", {"op": "add", "name": "cowork"}, origin=False)[0], 403)
        code, out = self.owner("/api/guests", {"op": "add", "name": "cowork", "token": "x"})
        self.assertEqual(code, 400)
        self.assertEqual(self.guests.names(), frozenset())


class Credential(Base):
    def test_only_the_guests_own_token_on_the_guests_own_route_works(self):
        _, token = self.add()
        _, other = self.add("chatgpt")
        self.assertEqual(self.call("cowork", token, "inbox")[0], 200)
        refusals = [self.call("cowork", other, "inbox"), self.call("cowork", "nope", "inbox"),
                    self.call("ghost", token, "inbox"), self.call("cowork", self.chairs.mint("cc1"), "inbox")]
        self.assertEqual([c for c, _ in refusals], [403, 403, 403, 403])
        self.assertEqual({o["detail"] for _, o in refusals}, {"guest credential refused"})      # never says which names exist

    def test_a_guest_token_does_nothing_on_the_chair_route_and_a_chair_token_nothing_on_the_guest_route(self):
        _, token = self.add()
        code, _ = self.call("cowork", token, "inbox", path="/mcp", header="X-Room-Chair")
        self.assertIn(code, (401, 403))
        code, _ = self.call("cc1", self.chairs.mint("cc1"), "inbox")
        self.assertEqual(code, 403)

    def test_revoke_refuses_the_next_call(self):
        _, token = self.add()
        self.assertEqual(self.call("cowork", token, "inbox")[0], 200)
        self.guests.revoke("cowork")
        self.assertEqual(self.call("cowork", token, "inbox")[0], 403)

    def test_a_foreign_origin_is_refused(self):
        _, token = self.add()
        headers = {"Content-Type": "application/json", "X-Room-Guest": "cowork", "Authorization": f"Bearer {token}",
                   "Origin": "http://evil.example"}
        self.assertEqual(self._post("/guest/mcp", rpc("tools/list"), headers)[0], 403)


class ProofKey(Base):
    """G81 Track D: Guests.proof_key, the key a guest's proof is made with (attest.GUEST_CALL)."""

    def test_the_key_is_the_sha256_of_the_token_and_the_proof_a_connector_makes_matches(self):
        _, token = self.add()
        key = self.guests.proof_key("cowork")
        self.assertIsInstance(key, attest.ProofKey)
        self.assertEqual(key, attest.derive(token))
        nonce = attest.new_nonce()
        self.assertEqual(attest.mac(key, attest.GUEST_CALL, "cowork", "tsar", 9, nonce), attest.mac(attest.derive(token), attest.GUEST_CALL, "cowork", "tsar", 9, nonce))

    def test_unknown_malformed_and_revoked_names_have_no_key(self):
        self.add()
        for name in ("ghost", "Cowork", "", None, 5, "a" * 40):
            with self.subTest(name=name):
                self.assertIsNone(self.guests.proof_key(name))
        self.guests.revoke("cowork")
        self.assertIsNone(self.guests.proof_key("cowork"))

    def test_asking_for_a_key_does_not_stamp_last_seen(self):
        self.add()
        self.guests.proof_key("cowork")
        self.assertNotIn("cowork", self.guests.last_seen)


class Tools(Base):
    def test_tools_list_shows_the_guest_set_and_any_other_call_is_refused_by_name(self):
        _, token = self.add()
        headers = {"Content-Type": "application/json", "X-Room-Guest": "cowork", "Authorization": f"Bearer {token}"}
        code, out = self._post("/guest/mcp", rpc("tools/list"), headers)
        self.assertEqual([t["name"] for t in out["result"]["tools"]], list(self.groom.TOOLS))
        for tool in ("worktree", "handoff", "answer", "screen", "guest", "seat", "mode", "memory", "phone", "change"):
            res = self.result("cowork", token, tool, {})
            self.assertTrue(res["isError"], tool)
            self.assertIn(repr(tool), res["content"][0]["text"])
        self.assertEqual(sorted(self.groom.TOOLS), sorted(["say", "ask", "inbox", "checkin", "history", "log", "rows", "status",
                                                           "board", "note", "canon"]))

    def test_say_is_from_the_verified_id_and_a_from_argument_is_refused(self):
        _, token = self.add()
        res = self.result("cowork", token, "say", {"to": "cc1", "body": "hello", "from": "oc"})
        self.assertTrue(res["isError"])
        self.assertIn("from", res["content"][0]["text"])
        res = self.result("cowork", token, "say", {"to": "cc1", "body": "hello"})
        self.assertFalse(res["isError"], res)
        ev = self.store.events[res["structuredContent"]["id"]]
        self.assertEqual((ev["from"], ev["to"], ev["kind"], ev["meta"]), ("cowork", ["cc1"], "say", {"guest": True}))

    def test_say_reaches_only_addresses_a_guest_may_speak_to(self):
        _, token = self.add()
        self.add("chatgpt")
        for ok in ("cc1", ["cc1", "cc2"], "jake", "@OC", "chatgpt", "room", ["cc1", "room"]):
            self.assertFalse(self.result("cowork", token, "say", {"to": ok, "body": "x"})["isError"], ok)
        before = len(self.store.all_events())
        for bad in ("all", "huddle", "phone", "cc1.prev", "cowork", "nobody", "@ENG2", "OC", ["cc1", "all"]):
            res = self.result("cowork", token, "say", {"to": bad, "body": "x"})
            self.assertTrue(res["isError"], bad)
        self.assertEqual(len(self.store.all_events()), before, "a refused say records nothing")

    def test_say_to_a_revoked_guest_and_an_oversized_body_are_refused(self):
        _, token = self.add()
        self.add("chatgpt")
        self.guests.revoke("chatgpt")
        self.assertTrue(self.result("cowork", token, "say", {"to": "chatgpt", "body": "x"})["isError"])
        self.assertTrue(self.result("cowork", token, "say", {"to": "cc1", "body": "x" * (mcp.BODY_CAP + 1)})["isError"])

    def test_a_non_string_tool_name_is_a_refusal_not_a_500(self):
        _, token = self.add()
        for tool in (["say"], {"a": 1}, 7, None):
            res = self.result("cowork", token, tool, {})
            self.assertTrue(res["isError"], tool)

    def test_a_guest_say_to_a_role_records_who_the_role_reached(self):
        _, token = self.add()
        res = self.result("cowork", token, "say", {"to": ["cc1", "@OC"], "body": "x"})
        ev = self.store.events[res["structuredContent"]["id"]]
        self.assertEqual(ev["meta"], {"guest": True, "resolved_at_send": {"@OC": ["oc"]}})
        plain = self.store.events[self.result("cowork", token, "say", {"to": "cc1", "body": "y"})["structuredContent"]["id"]]
        self.assertEqual(plain["meta"], {"guest": True})

    def test_a_guest_says_into_the_room_in_an_arc_a_chair_reads(self):
        _, token = self.add()
        res = self.result("cowork", token, "say", {"to": "cc1", "body": "hello"})
        ev = self.store.events[res["structuredContent"]["id"]]
        self.assertEqual(ev["arc"], ARC)
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "cc1", bridge.NO_CUTOFF)], [ev["id"]])


class Mail(Base):
    def send(self, to, frm="cc1"):
        return db.record(self.log, self.store, frm=frm, to=to, kind="say", arc=ARC, body=f"to {to}")["id"]

    def test_the_inbox_is_directed_mail_only_served_once(self):
        _, token = self.add()
        mine = [self.send(["cowork"]), self.send(["cowork", "cc2"])]
        self.send(["room"])
        self.send(["@OC"])
        self.send(["cc2"])
        db.record(self.log, self.store, frm="room", to=["cowork"], kind="system", arc=ARC, body="a system line")
        res = self.result("cowork", token, "inbox")["structuredContent"]
        self.assertEqual([e["id"] for e in res["events"]], mine)
        self.assertFalse(res["more"])
        self.assertEqual(sorted(res["delivered"]), sorted(mine))
        self.assertEqual(self.result("cowork", token, "inbox")["structuredContent"]["events"], [])

    def test_checkin_counts_and_consumes_nothing_repeats_and_restarts_included(self):
        _, token = self.add()
        self.assertEqual(self.result("cowork", token, "checkin")["structuredContent"],
                         {"unread_count": 0, "newest_id": None, "next_check_s": 120, "action": "nothing waits"})
        first, newest = self.send(["cowork"]), self.send(["cowork"])
        receipts = len(self.log.by_kind("delivered", chair="cowork"))
        for _ in range(2):
            res = self.result("cowork", token, "checkin")["structuredContent"]
            self.assertEqual((res["unread_count"], res["newest_id"]), (2, newest))
            self.assertIn("main agent", res["action"])
            self.assertNotIn("events", res, "no bodies")
        again = guests_mod.Guests(self.store, self.log, directory=self.dir / "guests")
        self.assertEqual(len(again.unread("cowork")), 2, "a restart's checkin consumed nothing either")
        self.assertEqual(len(self.log.by_kind("delivered", chair="cowork")), receipts, "checkin writes no receipt")
        self.assertEqual([e["id"] for e in self.result("cowork", token, "inbox")["structuredContent"]["events"]], [first, newest])
        self.assertEqual(self.result("cowork", token, "checkin")["structuredContent"]["unread_count"], 0)

    def test_checkin_next_check_follows_the_rooms_mode_and_takes_no_argument(self):
        _, token = self.add()
        for mode, secs in (("live", 120), ("away", 300), ("dormant", 1800)):
            self.room.mode = mock.Mock(name=mode)
            self.room.mode.name.return_value = mode
            self.assertEqual(self.result("cowork", token, "checkin")["structuredContent"]["next_check_s"], secs, mode)
        self.assertEqual(config.GUEST_CHECK_S, {"live": 120, "away": 300, "dormant": 1800})
        self.assertTrue(self.result("cowork", token, "checkin", {"peek": True})["isError"])

    def test_the_receipt_is_written_before_the_answer_so_a_lost_answer_is_read_but_unseen(self):
        self.add()
        lost = self.send(["cowork"])
        res = self.groom.call("cowork", "inbox", {})          # the answer exists here; pretend the transport dropped it
        self.assertEqual([e["id"] for e in res["events"]], [lost])
        self.assertEqual(self.groom.call("cowork", "inbox", {})["events"], [])
        hist = self.groom.call("cowork", "history", {})
        self.assertEqual([e["id"] for e in hist["events"]], [lost], "history recovers it")

    def test_a_restart_does_not_redeliver(self):
        _, token = self.add()
        self.send(["cowork"])
        self.result("cowork", token, "inbox")
        store2 = Store()
        db.replay(self.log, store2)
        again = guests_mod.Guests(store2, self.log, directory=self.dir / "guests")
        self.assertEqual(again.unread("cowork"), [])

    def test_a_limit_pages_whole_messages_and_more_says_so(self):
        _, token = self.add()
        ids = [self.send(["cowork"]) for _ in range(3)]
        first = self.result("cowork", token, "inbox", {"limit": 2})["structuredContent"]
        self.assertEqual(([e["id"] for e in first["events"]], first["more"]), (ids[:2], True))
        second = self.result("cowork", token, "inbox", {"limit": 2})["structuredContent"]
        self.assertEqual(([e["id"] for e in second["events"]], second["more"]), (ids[2:], False))
        self.assertTrue(self.result("cowork", token, "inbox", {"limit": 0})["isError"])
        self.assertTrue(self.result("cowork", token, "inbox", {"since": 3})["isError"])

    def test_history_is_the_guests_own_correspondence_and_its_receipts(self):
        _, token = self.add()
        self.add("chatgpt")
        got = self.send(["cowork"])
        self.send(["cc2"], frm="cc1")
        self.send(["chatgpt"])
        sent = self.result("cowork", token, "say", {"to": "cc1", "body": "yo"})["structuredContent"]["id"]
        self.result("cowork", token, "inbox")
        hist = self.result("cowork", token, "history")["structuredContent"]
        self.assertEqual([e["id"] for e in hist["events"]], [got, sent])
        self.assertEqual(len(hist["receipts"]), 1)
        self.assertEqual(hist["receipts"][0]["refs"], [got])

    def test_overlapping_inbox_calls_serve_each_message_once(self):
        self.add()
        self.send(["cowork"])
        gate, got = threading.Barrier(6), []

        def go():
            gate.wait()
            got.append(len(self.groom.call("cowork", "inbox", {})["events"]))
        threads = [threading.Thread(target=go) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(got), 1)

    def test_history_under_the_byte_cap_keeps_the_newest_and_says_older_exists(self):
        self.add()
        ids = [self.db_say(f"{i}" * 300) for i in range(6)]
        with mock.patch.object(mcp, "READ_BYTES", 1200):
            hist = self.groom.call("cowork", "history", {})
        got = [e["id"] for e in hist["events"]]
        self.assertTrue(0 < len(got) < 6)
        self.assertEqual(got, ids[-len(got):])
        self.assertTrue(hist["older"])

    def db_say(self, body):
        return db.record(self.log, self.store, frm="cc1", to=["cowork"], kind="say", arc=ARC, body=body)["id"]

    def test_the_roster_row_counts_unread_and_last_seen_is_the_last_authenticated_call(self):
        _, token = self.add()
        self.assertEqual(self.guests.rows()[0]["last_seen"], None)
        self.send(["cowork"])
        self.assertEqual(self.guests.rows()[0]["unread"], 1)
        self.result("cowork", token, "inbox")
        row = self.guests.rows()[0]
        self.assertEqual(row["unread"], 0)
        self.assertIsInstance(row["last_seen"], int)


class Broadcast(Base):
    """oc#224: The owner's cockpit broadcast to all reaches each live guest as directed mail, and nothing wider."""
    def setUp(self):
        super().setUp()
        saved = (config.BRIDGE_ENABLED, config.RELAY_ROOT)
        self.addCleanup(lambda: (setattr(config, "BRIDGE_ENABLED", saved[0]), setattr(config, "RELAY_ROOT", saved[1])))
        config.BRIDGE_ENABLED = False

    def post(self, target="all", kind="priority", body="stop at 5"):
        code, out = self.owner("/api/broadcast", {"arc": ARC, "target": target, "kind": kind, "body": body})
        self.assertEqual(code, 200, out)
        return out

    def test_each_live_guest_gets_it_once_a_revoked_and_a_later_guest_get_none(self):
        _, a = self.add("alpha")
        self.add("beta")
        self.guests.revoke("beta")
        out = self.post()
        self.assertEqual(out["guests"], {"sent": ["alpha"], "failed": []})
        self.add("gamma")                                             # registered after the send
        got = self.result("alpha", a, "inbox")["structuredContent"]["events"]
        self.assertEqual([(e["from"], e["to"], e["kind"], e["body"], e["refs"]) for e in got],
                         [("jake", ["alpha"], "order", "stop at 5", [out["room"]])])
        self.assertEqual(self.result("alpha", a, "inbox")["structuredContent"]["events"], [])
        self.assertEqual((self.guests.unread("beta"), self.guests.unread("gamma")), ([], []))

    def test_a_directed_broadcast_and_another_arc_are_not_fanned_out(self):
        self.add("alpha")
        self.assertNotIn("guests", self.post(target="cc1"))
        code, out = self.owner("/api/broadcast", {"arc": "OTHER_arc", "target": "all", "body": "x"})
        self.assertEqual(code, 200, out)
        self.assertNotIn("guests", out)
        self.assertEqual(self.guests.unread("alpha"), [])

    def test_a_guest_the_write_missed_is_named_and_the_others_still_get_it(self):
        self.add("alpha")
        self.add("beta")
        real = db.record

        def flaky(log, store, **f):
            if f.get("to") == ["alpha"]:
                raise OSError("disk full")
            return real(log, store, **f)
        with mock.patch.object(guests_mod.db, "record", flaky):
            out = self.post()
        self.assertEqual(out["guests"]["sent"], ["beta"])
        self.assertEqual(out["guests"]["failed"], [{"name": "alpha", "error": "OSError: disk full"}])
        self.assertEqual(len(self.guests.unread("beta")), 1)

    def test_with_the_bridge_on_the_relay_file_is_written_and_the_guest_refs_it(self):
        relay = self.dir / "relay"
        (relay / ARC / "inbox").mkdir(parents=True)
        config.RELAY_ROOT, config.BRIDGE_ENABLED = relay, True
        self.add("alpha")
        out = self.post(kind="report")
        self.assertEqual(out["filename"], "from_jake_to_all_001.md")
        self.assertEqual(out["guests"]["sent"], ["alpha"])
        (ev,) = self.guests.unread("alpha")
        self.assertEqual((ev["kind"], ev["refs"]), ("say", [f"relay:{ARC}/from_jake_to_all_001.md"]))


class NoRelay(Base):
    def test_a_chair_says_to_a_guest_natively_bridge_on_or_off_and_never_writes_a_relay_file(self):
        self.add()
        for enabled in (True, False):
            with mock.patch.object(config, "BRIDGE_ENABLED", enabled):
                relay_root = self.dir / f"relay{enabled}"
                (relay_root / ARC / "inbox").mkdir(parents=True)
                room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=relay_root)
                room.guests = self.guests
                res = self.chair_say(room, "cc1", "cowork")
                self.assertFalse(res["isError"], res)
                self.assertEqual(res["structuredContent"]["relayed"], [])
                self.assertEqual(list((relay_root / ARC / "inbox").iterdir()), [])
        self.assertEqual(len(self.guests.unread("cowork")), 2)

    def test_without_the_guest_the_same_say_is_a_relay_address_which_is_what_the_edit_prevents(self):
        with mock.patch.object(config, "BRIDGE_ENABLED", False):
            room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=self.dir)
            self.assertTrue(self.chair_say(room, "cc1", "cowork")["isError"])

    def test_a_relay_instance_declared_later_under_a_guest_name_fails_loudly_bridge_on_or_off(self):
        self.add()
        for enabled in (True, False):
            with mock.patch.object(config, "BRIDGE_ENABLED", enabled):
                room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=self.dir)
                room.guests, room.declared = self.guests, lambda arc: {"cowork": {}}
                res = self.chair_say(room, "cc1", "cowork")
                self.assertTrue(res["isError"], enabled)
                self.assertIn("both a guest and a declared relay instance", res["content"][0]["text"])
        self.assertEqual(self.guests.unread("cowork"), [])

    def test_a_chair_cannot_say_to_a_revoked_guest(self):
        self.add()
        self.guests.revoke("cowork")
        with mock.patch.object(config, "BRIDGE_ENABLED", False):
            room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=self.dir)
            room.guests = self.guests
            res = self.chair_say(room, "cc1", "cowork")
            self.assertTrue(res["isError"])
            self.assertIn("revoked guest", res["content"][0]["text"])


class Connector(Base):
    def through(self, line, name, token, room_id=config.PROJECT):
        return guest.relay(line, name, token, self.url + "/guest/mcp", room_id)

    def test_the_connector_relays_a_line_with_the_guests_own_token(self):
        _, token = self.add()
        out = self.through(json.dumps(rpc("tools/list")), "cowork", token)
        self.assertEqual([t["name"] for t in json.loads(out)["result"]["tools"]], list(guest_room.GuestRoom.TOOLS))

    def test_a_wrong_token_is_not_sent_and_comes_back_as_a_jsonrpc_error_with_the_apps_own_id_and_a_notification_stays_silent(self):
        self.add()
        out = json.loads(self.through(json.dumps(rpc("tools/list")), "cowork", "wrong"))
        self.assertEqual((out["id"], out["error"]["code"]), (7, -32000))
        self.assertIn("was not sent", out["error"]["message"])
        note = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertIsNone(self.through(note, "cowork", "wrong"))

    def test_the_token_goes_only_to_a_room_that_proved_it_is_this_room(self):
        _, token = self.add()
        seen = []

        class Squatter(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append((self.path, self.headers.get("Authorization")))
                body = json.dumps({"proof": "0" * 64} if self.path == "/guest/prove" else {"ok": 1}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        squat = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Squatter)
        threading.Thread(target=squat.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (squat.shutdown(), squat.server_close()))
        out = json.loads(guest.relay(json.dumps(rpc("tools/list")), "cowork", token,
                                     f"http://127.0.0.1:{squat.server_address[1]}/guest/mcp", config.PROJECT))
        self.assertIn("was not sent", out["error"]["message"])
        self.assertEqual([path for path, _ in seen], ["/guest/prove"])
        self.assertNotIn(token, repr(seen))

    def test_a_proof_for_another_room_id_is_refused(self):
        _, token = self.add()
        out = json.loads(self.through(json.dumps(rpc("tools/list")), "cowork", token, room_id="elsewhere"))
        self.assertIn("was not sent", out["error"]["message"])

    def test_no_room_id_sends_nothing(self):
        _, token = self.add()
        for bad in (None, "", "Bad Id", 5):
            with self.subTest(room_id=bad):
                out = json.loads(self.through(json.dumps(rpc("tools/list")), "cowork", token, room_id=bad))
                self.assertIn("no room id", out["error"]["message"])

    def test_a_reply_over_the_cap_is_a_named_error_never_a_cut_line(self):
        _, token = self.add()
        with mock.patch.object(guest, "REPLY_CAP", 10):
            out = json.loads(self.through(json.dumps(rpc("tools/list")), "cowork", token))
        self.assertIn("was not shown", out["error"]["message"])

    def test_a_non_2xx_answer_keeps_its_status_in_the_error(self):
        _, token = self.add()
        with self.assertRaises(guest.RelayError) as caught:
            guest.post(json.dumps(rpc("tools/list")), "cowork", token, self.url + "/guest/nope", config.PROJECT)
        self.assertEqual(caught.exception.status, 403)           # the room's own refusal of a path it does not serve, status kept

    def test_main_speaks_utf_8_on_a_cp1252_default_stdio(self):
        _, token = self.add()
        say = rpc("tools/call", name="say", arguments={"to": "cc1", "body": "café ☕ \U0001f600"})
        stdin = io.TextIOWrapper(io.BytesIO((json.dumps(say, ensure_ascii=False) + "\n").encode("utf-8")), encoding="cp1252")
        raw = io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding="cp1252", write_through=True)
        with (mock.patch.object(guest, "connection", lambda: (self.url + "/guest/mcp", self.dir / "guests")),
              mock.patch.dict(guest.os.environ, {"ROOM_ID": config.PROJECT})):
            guest.main(["cowork"], stdin, stdout)
        ev = [e for e in self.store.all_events() if e.get("from") == "cowork"][-1]
        self.assertEqual(ev["body"], "café ☕ \U0001f600")
        self.assertEqual(json.loads(raw.getvalue().decode("utf-8"))["result"]["isError"], False)

    def test_a_transport_failure_is_an_error_line_not_a_traceback(self):
        cases = ((attest.NotSent(ConnectionRefusedError("down")), "not reachable, nothing sent"),
                 (attest.MaybeSent(http.client.IncompleteRead(b"x")), "may have been acted on"),
                 (attest.MaybeSent(http.client.BadStatusLine("junk")), "may have been acted on"),
                 ((200, b"\xff"), "could not be read"))
        for result, words in cases:
            kw = {"return_value": result} if isinstance(result, tuple) else {"side_effect": result}
            with mock.patch.object(guest.attest, "request", **kw):
                out = json.loads(self.through(json.dumps(rpc("ping")), "cowork", "t"))
            self.assertEqual((out["id"], out["error"]["code"]), (7, -32000), result)
            self.assertIn(words, out["error"]["message"])

    def registry_with(self, **rooms):
        """A rooms.json holding `rooms` ({id: (port, room_home)}) patched in as registry.PATH."""
        path = self.dir / "rooms.json"
        path.write_text(json.dumps({"version": 1, "rooms": {
            rid: {"id": rid, "display_name": rid, "project_dir": str(self.dir / rid), "arc": rid, "port": port,
                  "room_home": str(home), "canon_foundation": None, "hidden": False}
            for rid, (port, home) in {"tsar": (8787, self.dir / "tsar-room"), **rooms}.items()}}), encoding="utf-8")
        p = mock.patch.object(guest.registry, "PATH", path)
        p.start()
        self.addCleanup(p.stop)

    def test_the_connector_derives_endpoint_and_token_folder_from_its_room_id(self):
        home = self.dir / "alpha-room"
        self.registry_with(alpha=(9123, home), beta=(9124, self.dir / "beta-room"))
        with mock.patch.dict(guest.os.environ, {"ROOM_ID": "beta"}, clear=False):
            guest.os.environ.pop("ROOM_URL", None)
            self.assertEqual(guest.connection(), ("http://127.0.0.1:9124/guest/mcp", self.dir / "beta-room" / "state" / "guests"))
        with mock.patch.dict(guest.os.environ, {"ROOM_ID": "alpha", "ROOM_URL": "http://127.0.0.1:1/"}):   # no longer a source
            self.assertEqual(guest.connection(), ("http://127.0.0.1:9123/guest/mcp", home / "state" / "guests"))

    def test_the_connector_has_no_default_room_and_refuses_an_unknown_one(self):
        self.registry_with(alpha=(9123, self.dir / "alpha-room"))
        for env, word in (({}, "ROOM_ID is not set"), ({"ROOM_ID": "nosuch"}, "not a room")):
            with mock.patch.dict(guest.os.environ, env):
                if "ROOM_ID" not in env:
                    guest.os.environ.pop("ROOM_ID", None)
                with self.assertRaises(SystemExit) as cm:
                    guest.connection()
            self.assertIn(word, str(cm.exception), env)

    def test_the_builtin_steward_room_is_located_from_its_descriptor_not_the_registry(self):
        """P23-242: `steward` is never a registry row, so locate() reads service.lookup's descriptor: port 8781, the default home."""
        self.registry_with(alpha=(9123, self.dir / "alpha-room"))
        home = (self.dir / "TSaR" / "rooms" / "steward").resolve()
        with mock.patch.dict(guest.os.environ, {"LOCALAPPDATA": str(self.dir)}):
            self.assertEqual(guest.locate("steward"), ("http://127.0.0.1:8781/guest/mcp", home / "state" / "guests"))
            self.assertEqual(guest.locate("alpha")[0], "http://127.0.0.1:9123/guest/mcp")            # a registered room is unchanged
            with self.assertRaisesRegex(guest.GuestError, "not a room"):
                guest.locate("nosuch")
        with mock.patch.dict(guest.os.environ):
            guest.os.environ.pop("LOCALAPPDATA", None)
            with self.assertRaisesRegex(guest.GuestError, "LOCALAPPDATA is not set"):
                guest.locate("steward")

    def test_main_reads_the_token_file_proxies_each_line_and_names_a_missing_guest(self):
        _, token = self.add()
        stdin, stdout = io.StringIO(json.dumps(rpc("tools/list")) + "\n\n" + json.dumps(rpc("ping")) + "\n"), io.StringIO()
        with (mock.patch.object(guest, "connection", lambda: (self.url + "/guest/mcp", self.dir / "guests")),
              mock.patch.dict(guest.os.environ, {"ROOM_ID": config.PROJECT})):
            guest.main(["cowork"], stdin, stdout)
            lines = stdout.getvalue().splitlines()
            self.assertEqual(len(lines), 2)
            with self.assertRaises(SystemExit) as cm:
                guest.main(["nobody"], io.StringIO(), io.StringIO())
        self.assertIn("Settings > Guests", str(cm.exception))


class GuestTool(Base):
    """P17: the OC's `guest` room tool over the same Guests service as POST /api/guests. OC holders only, the token never in an
    answer, an event that says who."""

    def tool(self, chair, **args):
        return self.room.call(chair, "guest", args)

    def events(self, kind):
        return [e["meta"] for e in self.store.all_events() if (e.get("meta") or {}).get("event") == kind]

    def test_an_oc_adds_a_guest_and_gets_the_row_the_fingerprint_and_ready_never_the_token_or_a_connector(self):
        out = self.tool("oc", op="add", name="cowork")
        token = guest.token_of("cowork", self.dir / "guests")
        self.assertEqual(set(out), {"guest", "fingerprint", "ready"})
        self.assertIn("Copy join prompt", out["ready"])
        self.assertEqual((out["guest"]["name"], out["guest"]["revoked"]), ("cowork", False))
        self.assertEqual(out["fingerprint"], guests_mod._sha(token)[:16])
        self.assertNotIn(token, json.dumps(out))
        self.assertNotIn(token, json.dumps(list(self.store.all_events())))
        self.assertEqual(self.events("guest_added")[0]["by"], "oc")

    def test_the_connector_block_runs_the_connector_from_any_directory(self):
        c = guests_mod.Guests.connector("cowork")             # the cockpit route's add echo still carries it for old entries
        self.assertTrue(pathlib.Path(c["command"]).is_file())
        self.assertEqual(c["args"], ["-m", "room.guest", "cowork"])
        self.assertTrue((pathlib.Path(c["env"]["PYTHONPATH"]) / "room" / "guest.py").is_file())
        self.assertEqual(c["env"]["ROOM_ID"], config.PROJECT)
        self.assertEqual(set(c["env"]), {"PYTHONPATH", "ROOM_ID"})

    def test_an_oc_revokes_and_the_guests_next_call_is_refused(self):
        _, token = self.add()
        self.result("cowork", token, "inbox")                            # it works until the revoke
        out = self.tool("oc", op="revoke", name="cowork")
        self.assertEqual((out["guest"]["revoked"], out["fingerprint"]), (True, None))
        self.assertNotIn("connector", out)
        self.assertEqual(self.call("cowork", token, "inbox")[0], 403)
        self.assertEqual(self.events("guest_revoked")[0]["by"], "oc")

    def test_list_is_the_cockpits_rows(self):
        self.tool("oc", op="add", name="cowork")
        self.assertEqual(self.tool("oc", op="list"), {"guests": self.guests.rows()})
        with self.assertRaises(mcp.ToolError):
            self.tool("oc", op="list", name="cowork")

    def test_the_cockpit_route_still_records_the_owner_as_who(self):
        self.assertEqual(self.owner("/api/guests", {"op": "add", "name": "cowork"})[0], 200)
        self.assertEqual(self.events("guest_added")[0]["by"], "jake")

    def test_no_chair_but_an_oc_holder_gets_it_and_nothing_is_written(self):
        for chair in ("cc1", "cc2"):                                     # both ENG
            for args in ({"op": "add", "name": "cowork"}, {"op": "revoke", "name": "cowork"}, {"op": "list"}):
                with self.subTest(chair=chair, args=args):
                    with self.assertRaises(mcp.ToolError) as cm:
                        self.tool(chair, **args)
                    self.assertIn("only an OC holder", str(cm.exception))
        self.assertEqual((self.guests.names(), self.events("guest_added")), (frozenset(), []))
        self.assertFalse((self.dir / "guests" / "cowork.token").exists())

    def test_a_guest_cannot_reach_the_tool(self):
        _, token = self.add()
        with self.assertRaises(mcp.ToolError):
            self.groom.call("cowork", "guest", {"op": "list"})
        self.assertTrue(self.result("cowork", token, "guest", {"op": "list"})["isError"])

    def test_what_the_service_refuses_the_tool_refuses_by_name_and_malformed_asks_are_refused(self):
        for args, word in (({"op": "add", "name": "jake"}, "reserved"), ({"op": "add", "name": "oc"}, "seat"),
                           ({"op": "add", "name": 7}, "needs a name"), ({"op": "add"}, "needs a name"),
                           ({"op": "revoke", "name": "nobody"}, "not a guest"), ({"op": "nap", "name": "cowork"}, "add, revoke, wake or list"),
                           ({"op": "add", "name": "cowork", "token": "x"}, "token")):
            with self.subTest(args=args):
                with self.assertRaises(mcp.ToolError) as cm:
                    self.tool("oc", **args)
                self.assertIn(word, str(cm.exception))
        self.assertEqual(self.guests.names(), frozenset())

    def test_a_capped_oc_is_refused(self):
        self.room.capped, self.room.cap_why = (lambda chair: "hard"), (lambda chair: "the room has ended this generation")
        with self.assertRaises(mcp.ToolError) as cm:
            self.tool("oc", op="add", name="cowork")
        self.assertIn("ended this generation", str(cm.exception))
        self.assertEqual(self.guests.names(), frozenset())


class UnseatReseat(Base):
    """P46-38: the seat tool's remove and restore on a guest name. An unseat ends the credential and keeps the name; a reseat gives the
    same name a new token. A plain revoke is still the permanent burn."""

    def seat(self, chair, **args):
        return self.room.call(chair, "seat", args)

    def events(self, kind):
        return [e["meta"] for e in self.store.all_events() if (e.get("meta") or {}).get("event") == kind]

    def row(self, name="cowork"):
        return next(r for r in self.guests.rows() if r["name"] == name)

    def test_an_unseat_stops_the_credential_keeps_the_name_and_says_who(self):
        _, token = self.add()
        self.result("cowork", token, "inbox")
        out = self.seat("oc", op="remove", name="cowork")
        self.assertEqual((out["op"], out["kind"], out["by"], out["fingerprint"]), ("remove", "guest", "oc", None))
        self.assertEqual((out["guest"]["revoked"], out["guest"]["unseated"]), (True, True))
        self.assertEqual(self.call("cowork", token, "inbox")[0], 403)
        self.assertFalse((self.dir / "guests" / "cowork.token").exists())
        self.assertEqual(self.guests.names(), frozenset({"cowork"}))
        self.assertEqual((self.events("guest_unseated")[0]["by"], self.events("guest_revoked")), ("oc", []))
        with self.assertRaises(guests_mod.GuestError) as cm:
            self.guests.add("cowork")
        self.assertIn("unseated", str(cm.exception))
        self.assertNotIn("never reused", str(cm.exception))

    def test_a_reseat_is_the_same_name_on_a_new_token_with_its_history_and_the_old_token_stays_dead(self):
        _, old = self.add()
        added = self.row()["added"]
        self.seat("oc", op="remove", name="cowork")
        out = self.seat("oc", op="restore", name="cowork")
        new = guest.token_of("cowork", self.dir / "guests")
        self.assertNotEqual(new, old)
        self.assertEqual((out["op"], out["kind"], out["fingerprint"]), ("restore", "guest", guests_mod._sha(new)[:16]))
        self.assertEqual((out["guest"]["revoked"], out["guest"]["unseated"], out["guest"]["added"]), (False, False, added))
        self.assertEqual(self.call("cowork", old, "inbox")[0], 403)
        self.result("cowork", new, "inbox")
        self.assertEqual(self.guests.claim("cowork"), {"name": "cowork"})
        self.assertTrue(self.guests.live("cowork"), "live again, so the join prompt (invite, which the Join tests cover) is served for it")
        self.assertEqual(self.events("guest_reseated")[0]["by"], "oc")
        for blob in (json.dumps(out), json.dumps(list(self.store.all_events()))):
            self.assertNotIn(new, blob)

    def test_a_plain_revoke_is_never_reseated_a_seated_guest_is_not_restored_and_a_second_unseat_is_refused(self):
        self.add("burned")
        self.add("live")
        self.guests.revoke("burned")
        for args, word in (({"op": "restore", "name": "burned"}, "never reseated"), ({"op": "restore", "name": "live"}, "not unseated"),
                           ({"op": "remove", "name": "burned"}, "already revoked")):
            with self.subTest(args=args):
                with self.assertRaises(mcp.ToolError) as cm:
                    self.seat("oc", **args)
                self.assertIn(word, str(cm.exception))
        self.seat("oc", op="remove", name="live")
        with self.assertRaises(mcp.ToolError) as cm:
            self.seat("oc", op="remove", name="live")
        self.assertIn("already unseated", str(cm.exception))
        self.assertEqual((self.row("burned")["unseated"], self.events("guest_reseated")), (False, []))

    def test_only_the_current_oc_unseats_with_only_a_name_and_nothing_is_written_on_a_refusal(self):
        self.add()
        for chair in ("cc1", "cc2"):
            for op in ("remove", "restore"):
                with self.subTest(chair=chair, op=op):
                    with self.assertRaises(mcp.ToolError) as cm:
                        self.seat(chair, op=op, name="cowork")
                    self.assertIn("OC", str(cm.exception))
        for extra in ({"generation": 1}, {"vendor": "claude"}):
            with self.subTest(extra=extra):
                with self.assertRaises(mcp.ToolError) as cm:
                    self.seat("oc", op="remove", name="cowork", **extra)
                self.assertIn("takes only name", str(cm.exception))
        self.assertEqual((self.row()["revoked"], self.events("guest_unseated")), (False, []))
        self.assertTrue((self.dir / "guests" / "cowork.token").exists())

    def test_an_unseat_drops_the_wake_and_the_guest_comes_back_unarmed(self):
        self.add()
        self.guests.set_wake("cowork", "claude_remote", session=THREAD, by="oc")
        self.seat("oc", op="remove", name="cowork")
        self.seat("oc", op="restore", name="cowork")
        self.assertEqual(self.row()["wake"], {"kind": "self_armed"})

    def test_a_reseat_clears_a_wake_written_after_the_unseat_and_the_old_sessions_last_seen(self):
        _, token = self.add()
        self.result("cowork", token, "inbox")                                    # the guest's own call stamps last_seen
        self.assertIsNotNone(self.row()["last_seen"])
        self.guests.revoke("cowork", keep_name=True)
        wake = {"kind": "claude_remote", "session": THREAD}
        jsonstore.update(self.guests.path, lambda t: t["cowork"].update({"wake": wake}))      # a stale write that landed after the unseat
        self.assertEqual(self.row()["wake"], wake)
        self.guests.reseat("cowork")
        self.assertEqual((self.row()["wake"], self.row()["last_seen"]), ({"kind": "self_armed"}, None))

    def test_an_unseated_guest_can_be_burned_without_a_new_token_and_never_reseated_after(self):
        _, token = self.add()
        self.guests.revoke("cowork", keep_name=True)
        out = self.guests.revoke("cowork", by="jake")
        self.assertEqual(out, {"name": "cowork", "token_file_left": None})
        self.assertEqual((self.row()["revoked"], self.row()["unseated"]), (True, False))
        self.assertFalse((self.dir / "guests" / "cowork.token").exists(), "no token was minted to burn the name")
        self.assertEqual(self.call("cowork", token, "inbox")[0], 403)
        self.assertEqual(len(self.events("guest_revoked")), 1)
        for call, word in ((lambda: self.guests.revoke("cowork"), "already revoked"), (lambda: self.guests.revoke("cowork", keep_name=True), "already revoked"),
                           (lambda: self.guests.reseat("cowork"), "never reseated")):
            with self.assertRaises(guests_mod.GuestError) as cm:
                call()
            self.assertIn(word, str(cm.exception))

    def test_the_cockpit_route_unseats_reseats_and_burns_and_echoes_the_stored_row_never_the_token(self):
        self.owner("/api/guests", {"op": "add", "name": "cowork"})
        code, out = self.owner("/api/guests", {"op": "unseat", "name": "cowork"})
        self.assertEqual((code, out["guest"]["revoked"], out["guest"]["unseated"], out["fingerprint"], "connector" in out), (200, True, True, None, False))
        self.assertFalse((self.dir / "guests" / "cowork.token").exists())
        code, out = self.owner("/api/guests", {"op": "add", "name": "cowork"})
        self.assertEqual(code, 400)
        self.assertIn("unseated", out["detail"])
        code, out = self.owner("/api/guests", {"op": "reseat", "name": "cowork"})
        new = guest.token_of("cowork", self.dir / "guests")
        self.assertEqual((code, out["guest"]["revoked"], out["guest"]["unseated"], out["fingerprint"]), (200, False, False, guests_mod._sha(new)[:16]))
        self.assertNotIn(new, json.dumps(out))
        self.assertNotIn(new, json.dumps(list(self.store.all_events())))
        self.assertEqual(self.events("guest_reseated")[0]["by"], "jake")
        code, out = self.owner("/api/guests", {"op": "reseat", "name": "cowork"})                # seated: not unseated
        self.assertEqual(code, 400)
        self.assertIn("not unseated", out["detail"])
        self.owner("/api/guests", {"op": "unseat", "name": "cowork"})
        code, out = self.owner("/api/guests", {"op": "revoke", "name": "cowork"})                # the burn works on an unseated row
        self.assertEqual((code, out["guest"]["revoked"], out["guest"]["unseated"]), (200, True, False))
        code, out = self.owner("/api/guests", {"op": "reseat", "name": "cowork"})
        self.assertEqual(code, 400)
        self.assertIn("never reseated", out["detail"])

    def test_the_route_refuses_an_unknown_op_and_key_by_name_and_writes_nothing(self):
        self.owner("/api/guests", {"op": "add", "name": "cowork"})
        for body in ({"op": "restore", "name": "cowork"}, {"op": "unseat", "name": "cowork", "keep_name": True}, {"op": "reseat"}):
            with self.subTest(body=body):
                code, out = self.owner("/api/guests", body)
                self.assertEqual(code, 400)
                self.assertIn("unseat|reseat", out["detail"])
        self.assertEqual((self.row()["revoked"], self.row()["unseated"]), (False, False))
        self.assertTrue((self.dir / "guests" / "cowork.token").exists())

    def test_an_oc_burns_an_unseated_guest_through_the_guest_tool(self):
        self.add()
        self.seat("oc", op="remove", name="cowork")
        out = self.room.call("oc", "guest", {"op": "revoke", "name": "cowork"})
        self.assertEqual((out["guest"]["revoked"], out["guest"]["unseated"]), (True, False))
        with self.assertRaises(mcp.ToolError) as cm:
            self.seat("oc", op="restore", name="cowork")
        self.assertIn("never reseated", str(cm.exception))

    def test_a_guest_of_another_arc_is_refused_by_both_oc_tools_and_nothing_is_written(self):
        self.add()
        with mock.patch.object(guests_mod.Guests, "arc_of", staticmethod(lambda name: "elsewhere")):
            for call in (lambda: self.seat("oc", op="remove", name="cowork"), lambda: self.room.call("oc", "guest", {"op": "revoke", "name": "cowork"})):
                with self.subTest(call=call):
                    with self.assertRaises(mcp.ToolError) as cm:
                        call()
                    self.assertIn("belongs to arc elsewhere", str(cm.exception))
        self.assertEqual((self.row()["revoked"], self.events("guest_unseated"), self.events("guest_revoked")), (False, [], []))
        self.assertTrue((self.dir / "guests" / "cowork.token").exists())

    def test_an_unreadable_registry_is_a_named_refusal_on_seat_remove_and_never_a_seat_lookup(self):
        self.add()
        path = self.dir / "guests" / "guests.json"
        path.write_text('{"cowork": {"sha256"', encoding="utf-8")
        for op in ("remove", "restore"):
            with self.subTest(op=op):
                with self.assertRaises(mcp.ToolError) as cm:
                    self.seat("oc", op=op, name="cowork")
                self.assertIn("will not read", str(cm.exception))
        self.assertEqual(path.read_text(encoding="utf-8"), '{"cowork": {"sha256"')
        self.assertTrue((self.dir / "guests" / "cowork.token").exists())


THREAD ="01a106c9-00ec-7511-a354-eb94cabc9083"
OTHER_THREAD = "01a106c9-00ec-7511-a354-eb94cabc9084"


class Join(Base):
    """P23-81: the join prompt the owner copies from the cockpit and the codeless claim the switchboard makes with the guest's name."""
    BOOT_DOC = "canon/BOOT.md"

    def setUp(self):
        super().setUp()
        self.proj = self.dir / "proj"
        (self.proj / "canon").mkdir(parents=True)
        (self.proj / self.BOOT_DOC).write_text("boot", encoding="utf-8")
        self.groups = {"tsar": {"root": str(self.proj), "boot_doc": self.BOOT_DOC}}
        for patch in (mock.patch.object(config, "PROJECT_DIR", self.proj), mock.patch.object(guests_mod.canon_serve, "_groups", lambda: self.groups),
                      mock.patch.dict(config.CANON_SOURCES[config.PROJECT], {"foundation": str(self.proj / "canon")})):
            patch.start()
            self.addCleanup(patch.stop)

    def invite(self, name="cowork"):
        if name not in self.guests.names():
            self.add(name)
        code, out = self.owner("/api/guests", {"op": "invite", "name": name})
        self.assertEqual(code, 200, out)
        return out

    def claim(self, name, origin=False, **extra):
        return self.owner("/guest/claim", {"guest": name, **extra}, origin=origin)

    def events_of(self, kind):
        return [e["meta"] for e in self.store.all_events() if (e.get("meta") or {}).get("event") == kind]

    def test_the_cockpit_click_returns_a_prompt_with_no_code_and_writes_nothing(self):
        self.add()
        before = (len(list(self.store.all_events())), jsonstore.load(self.guests.path)["cowork"])
        out = self.invite()
        head = (f'Run /boot tsar, then join TSaR as guest `cowork` in room `{config.PROJECT}`: call the tsar '
                f'`join` tool with room "{config.PROJECT}" and guest "cowork".')
        self.assertTrue(out["prompt"].startswith(head), "the Claude-side words are unchanged")
        self.assertEqual(out["prompt"], head + guests_mod.CODEX_THREAD)
        # P40-2: a Codex guest states its own thread id; the prompt sends it to no rollout lookup, whole-message match or recency guess
        for words in ("also pass `thread`", "your own Codex thread id, a lowercase UUID", "if you cannot tell what it is, join without it"):
            self.assertIn(words, out["prompt"])
        for gone in ("newest", "rollout", "whole message", "exactly equal", "sessions"):
            self.assertNotIn(gone, out["prompt"].lower())
        self.assertNotIn("expires", out)
        self.assertNotRegex(out["prompt"], r"TSAR-JOIN|\bcode\b")      # a join code (the word "Codex" is not one)
        self.assertEqual((len(list(self.store.all_events())), jsonstore.load(self.guests.path)["cowork"]), before)
        self.assertEqual(self.events_of("guest_invited"), [])
        self.assertEqual(self.invite()["prompt"], out["prompt"], "a prompt is not spent: fetching it again is the same text")

    def test_an_invite_for_an_unknown_or_revoked_guest_is_refused_and_an_extra_key_is_named(self):
        self.assertEqual(self.owner("/api/guests", {"op": "invite", "name": "nobody"})[0], 400)
        self.add()
        self.guests.revoke("cowork")
        self.assertEqual(self.owner("/api/guests", {"op": "invite", "name": "cowork"})[0], 400)
        self.assertEqual(self.owner("/api/guests", {"op": "invite", "name": "cowork", "code": "x"})[0], 400)

    def test_a_live_guest_claims_with_its_name_alone_and_again_after_a_drop(self):
        self.add()
        self.assertEqual(self.claim("cowork"), (200, {"name": "cowork"}))
        self.assertEqual(self.claim("cowork"), (200, {"name": "cowork"}), "nothing is spent: a rejoin is the reconnect")
        self.assertEqual(self.events_of("guest_claimed"), [{"event": "guest_claimed", "guest": "cowork"}] * 2)
        self.assertEqual(set(jsonstore.load(self.guests.path)["cowork"]), {"sha256", "epoch", "revoked_at"}, "a claim stores nothing")

    def test_every_refusal_is_the_same_text(self):
        self.add()
        unknown = self.claim("nobody")
        self.guests.revoke("cowork")
        revoked = self.claim("cowork")
        self.assertEqual((unknown[0], revoked[0]), (403, 403))
        self.assertEqual(unknown[1]["detail"], revoked[1]["detail"])

    def test_the_claim_route_takes_no_origin_and_refuses_a_code_or_any_unknown_key_by_name(self):
        self.add()
        self.assertEqual(self.claim("cowork", origin=True)[0], 403)
        for key in ("code", "x"):
            status, out = self.claim("cowork", **{key: "TSAR-JOIN-AAAAAAAA"})
            self.assertEqual(status, 400)
            self.assertIn(f"refused: {key}", out["detail"])
        self.assertEqual(self.owner("/guest/claim", {"wake": {"kind": "none"}}, origin=False)[0], 400, "no guest named")
        self.assertEqual(self.claim("cowork")[0], 200)

    def test_two_sessions_bound_to_one_guest_both_work_and_the_last_join_that_arms_owns_the_wake(self):
        _, token = self.add()
        second = "99999999-2222-3333-4444-555555555555"
        with mock.patch.object(claude_knock, "check", return_value=None):          # both processes verify; the registry read is pinned above
            self.assertEqual(self.claim("cowork", wake=self.wake())[0], 200)
            self.assertEqual(self.wake_row(), {"kind": "claude_remote", "session": self.SESSION})
            self.assertIn("result", self.call("cowork", token, "checkin")[1])
            self.assertEqual(self.claim("cowork", wake=self.wake(session=second, pid=self.PID + 1))[0], 200)
        self.assertEqual(self.wake_row(), {"kind": "claude_remote", "session": second}, "the second arming join owns the wake")
        self.assertIn("result", self.call("cowork", token, "checkin")[1], "the guest's calls work after the second join")
        self.assertEqual(self.claim("cowork", wake={"kind": "unarmed", "why": "no process"})[0], 200)
        self.assertEqual(self.wake_row(), {"kind": "claude_remote", "session": second}, "a join that cannot arm keeps it")

    # ---- the /boot project in the prompt: the canon group rooted at the room's folder (guests.boot_tag)
    def prompt_tag(self):
        return self.invite()["prompt"].split(", then join", 1)[0]

    def test_the_boot_project_is_the_group_rooted_at_the_room_folder_not_the_room_id(self):
        # A case-different spelling is the same folder only where the filesystem folds case (Windows).
        self.groups = {"acme-website": {"root": str(self.proj).upper() if os.name == "nt" else str(self.proj), "boot_doc": self.BOOT_DOC},
                       "elsewhere": {"root": str(self.dir / "other"), "boot_doc": self.BOOT_DOC}}
        self.assertEqual(self.prompt_tag(), "Run /boot acme-website")

    def test_no_rooted_group_and_no_canon_foundation_is_universal(self):
        self.groups = {"elsewhere": {"root": str(self.dir / "other")}}
        with mock.patch.dict(config.CANON_SOURCES[config.PROJECT], {"foundation": None}):
            self.assertEqual(self.prompt_tag(), "Run /boot universal")

    def test_a_content_only_rooted_group_is_universal(self):
        self.groups = {"tsar": {"root": str(self.proj)}}
        self.assertEqual(self.prompt_tag(), "Run /boot universal")

    def test_no_rooted_group_with_a_canon_foundation_is_an_error_naming_the_folder_never_universal(self):
        self.groups = {"elsewhere": {"root": str(self.dir / "other"), "boot_doc": self.BOOT_DOC}}
        self.add()
        status, out = self.owner("/api/guests", {"op": "invite", "name": "cowork"})
        self.assertEqual(status, 400)
        self.assertIn(f"no canon group is rooted at {self.proj}", out["detail"])
        self.assertNotIn("universal", out["detail"])

    def test_two_groups_on_one_root_a_missing_boot_doc_file_and_an_unreadable_group_list_are_errors(self):
        self.add()
        self.groups = {"a": {"root": str(self.proj), "boot_doc": self.BOOT_DOC}, "b": {"root": str(self.proj), "boot_doc": self.BOOT_DOC}}
        self.assertIn("['a', 'b']", self.owner("/api/guests", {"op": "invite", "name": "cowork"})[1]["detail"])
        self.groups = {"tsar": {"root": str(self.proj), "boot_doc": "canon/GONE.md"}}
        self.assertIn("canon/GONE.md, which is not a file", self.owner("/api/guests", {"op": "invite", "name": "cowork"})[1]["detail"])
        for error in (FileNotFoundError("no file"), json.JSONDecodeError("bad", "", 0)):
            with mock.patch.object(guests_mod.canon_serve, "_groups", side_effect=error):
                status, out = self.owner("/api/guests", {"op": "invite", "name": "cowork"})
            self.assertEqual(status, 400)
            self.assertIn("canon group list will not read", out["detail"])

    # ---- the join arms the wake (a Claude Code guest's session, derived by the switchboard and re-checked here)
    SESSION, PID, START = "11111111-2222-3333-4444-555555555555", 4242, 133000000000000000

    def record(self, **over):
        """A Claude Code registry record for PID, in a temp sessions folder, with PID's process 'running' since START."""
        folder = self.dir / "claude_sessions"
        folder.mkdir(exist_ok=True)
        rec = {"pid": self.PID, "sessionId": self.SESSION, "procStart": self.START, "bridgeSessionId": "session_abc123", **over}
        (folder / f"{self.PID}.json").write_text(json.dumps(rec), encoding="utf-8")
        for patch in (mock.patch.object(claude_knock, "SESSIONS", folder),
                      mock.patch.object(claude_knock, "_process_started", lambda pid: self.START if pid == self.PID else None)):
            patch.start()
            self.addCleanup(patch.stop)

    def wake(self, **over):
        return {"kind": "claude_remote", "session": self.SESSION, "pid": self.PID, "proc_start": self.START, **over}

    def wake_row(self):
        return jsonstore.load(self.guests.path)["cowork"].get("wake")

    def test_a_matching_record_arms_claude_remote_and_the_event_names_the_process(self):
        self.record()
        self.add()
        status, out = self.claim("cowork", wake=self.wake())
        self.assertEqual(status, 200, out)
        self.assertEqual(out["wake"], {"armed": True, "kind": "claude_remote", "reason": None,
                                       "effective": {"kind": "claude_remote", "session": self.SESSION}})
        self.assertEqual(self.wake_row(), {"kind": "claude_remote", "session": self.SESSION})
        set_event = self.events_of("guest_wake_set")[-1]
        self.assertEqual((set_event["by"], set_event["source"], set_event["pid"], set_event["proc_start"]),
                         ("join", "join", self.PID, self.START))

    def test_a_record_that_does_not_match_arms_nothing_and_names_why(self):
        self.record()
        cases = {"another session": self.wake(session="99999999-2222-3333-4444-555555555555"),
                 "another start time": self.wake(proc_start=self.START + 1), "another pid": self.wake(pid=self.PID + 1)}
        for label, wake in cases.items():
            with self.subTest(label):
                name = label.split()[-1] + "x"
                self.add(name)
                status, out = self.claim(name, wake=wake)
                self.assertEqual(status, 200, out)
                self.assertEqual((out["wake"]["armed"], out["wake"]["reason"], out["wake"]["effective"]),
                                 (False, claude_knock.REASONS[3], {"kind": "self_armed"}))
        self.assertEqual(len(self.events_of("guest_wake_unarmed")), 3)

    def test_a_session_without_remote_control_is_unarmed_and_oc_is_told_once_per_join(self):
        self.record(bridgeSessionId=None)
        self.add()
        out = self.claim("cowork", wake=self.wake())[1]
        self.assertEqual((out["wake"]["armed"], out["wake"]["reason"]), (False, claude_knock.REASONS[4]))
        self.assertIsNone(self.wake_row())
        self.assertEqual(len(self.events_of("guest_wake_unarmed")), 1)
        told = [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == "guest_wake_gave_up"]
        self.assertEqual([e["to"] for e in told], [["oc"]])
        self.assertIn("not armed", told[0]["body"])

    def test_a_rejoin_that_cannot_arm_keeps_the_wake_in_force_and_names_it(self):
        self.record(bridgeSessionId=None)
        self.add()
        self.guests.set_wake("cowork", "claude_remote", by="oc", session="99999999-2222-3333-4444-555555555555")
        out = self.claim("cowork", wake=self.wake())[1]
        self.assertEqual(out["wake"]["effective"], {"kind": "claude_remote", "session": "99999999-2222-3333-4444-555555555555"})
        self.assertEqual(self.wake_row(), out["wake"]["effective"])

    def test_an_opt_out_sets_the_row_and_an_unarmed_note_is_recorded_as_given(self):
        for kind in ("none", "self_armed"):
            with self.subTest(kind):
                name = "g" + kind.replace("_", "")
                self.add(name)
                out = self.claim(name, wake={"kind": kind})[1]
                self.assertEqual((out["wake"]["armed"], out["wake"]["kind"], out["wake"]["effective"]["kind"], out["wake"]["reason"]),
                                 (False, kind, kind, None))
        self.add("noproof")
        out = self.claim("noproof", wake={"kind": "unarmed", "why": "no Claude Code process above this MCP connection"})[1]
        self.assertEqual((out["wake"]["reason"], out["wake"]["effective"]), ("no Claude Code process above this MCP connection",
                                                                              {"kind": "self_armed"}))

    def test_an_opt_out_that_cannot_be_saved_is_not_applied_and_the_old_wake_is_the_effective_one(self):
        self.add()
        self.guests.set_wake("cowork", "claude_remote", by="oc", session=self.SESSION)
        with mock.patch.object(self.guests, "set_wake", side_effect=OSError("disk full")):
            out = self.claim("cowork", wake={"kind": "none"})[1]
        self.assertEqual((out["wake"]["armed"], out["wake"]["effective"]), (False, {"kind": "claude_remote", "session": self.SESSION}))
        self.assertIn("could not be saved", out["wake"]["reason"])

    def test_a_malformed_wake_is_a_400_by_name_and_arms_nothing(self):
        self.record()
        self.add()
        bad = ({"kind": "claude_remote", "session": "nope", "pid": self.PID, "proc_start": self.START},
               self.wake(pid=True), self.wake(pid=0), self.wake(extra=1), {"kind": "claude_remote"}, {"kind": "codex_queue", "thread": "x"},
               {"kind": []}, {"kind": {}}, {"kind": None}, {"kind": 7},
               {"kind": "none", "session": self.SESSION}, {"kind": "unarmed", "why": ""}, {"kind": "unarmed", "why": "x" * 201}, "auto", [])
        for wake in bad:
            with self.subTest(wake=wake):
                self.assertEqual(self.claim("cowork", wake=wake)[0], 400)
        self.assertEqual(self.claim("cowork", wake=None)[0], 400, "a null wake is malformed, not absent")
        self.assertIsNone(self.wake_row(), "no malformed try armed anything")
        self.assertEqual(self.claim("cowork", wake=self.wake())[0], 200)

    # ---- a Codex guest's join: the thread the guest named, armed only when its rollout file is on this machine
    def codex_sessions(self, rollout=True):
        folder = self.dir / "codex_sessions"
        (folder / "2026" / "11").mkdir(parents=True, exist_ok=True)
        if rollout:
            (folder / "2026" / "11" / f"rollout-2026-11-14T01-02-03-{THREAD}.jsonl").write_text("{}", encoding="utf-8")
        self.guests.sessions = folder

    def test_a_codex_thread_with_a_rollout_arms_codex_queue_and_the_event_names_the_join(self):
        self.codex_sessions()
        self.add()
        status, out = self.claim("cowork", wake={"kind": "codex_queue", "thread": THREAD})
        self.assertEqual(status, 200, out)
        self.assertEqual(out["wake"], {"armed": True, "kind": "codex_queue", "reason": None,
                                       "effective": {"kind": "codex_queue", "thread": THREAD}})
        self.assertEqual(self.wake_row(), {"kind": "codex_queue", "thread": THREAD})
        set_event = self.events_of("guest_wake_set")[-1]
        self.assertEqual((set_event["by"], set_event["source"], set_event["thread"]), ("join", "join", THREAD))

    def test_a_codex_thread_with_no_rollout_arms_nothing_keeps_the_wake_in_force_and_tells_oc(self):
        self.codex_sessions(rollout=False)
        self.add()
        out = self.claim("cowork", wake={"kind": "codex_queue", "thread": THREAD})[1]
        self.assertEqual((out["wake"]["armed"], out["wake"]["effective"]), (False, {"kind": "self_armed"}))
        self.assertIn("no Codex session file", out["wake"]["reason"])
        self.assertIsNone(self.wake_row())
        self.assertEqual(len(self.events_of("guest_wake_unarmed")), 1)
        self.guests.set_wake("cowork", "claude_remote", by="oc", session=self.SESSION)
        out = self.claim("cowork", wake={"kind": "codex_queue", "thread": THREAD})[1]
        self.assertEqual(out["wake"]["effective"], {"kind": "claude_remote", "session": self.SESSION}, "a rejoin that cannot arm changes nothing")

    def test_a_codex_join_wake_takes_exactly_a_lowercase_thread(self):
        self.codex_sessions()
        self.add()
        for wake in ({"kind": "codex_queue"}, {"kind": "codex_queue", "thread": THREAD.upper()}, {"kind": "codex_queue", "thread": 7},
                     {"kind": "codex_queue", "thread": THREAD, "session": self.SESSION}, {"kind": "codex_queue", "thread": THREAD, "pid": 1}):
            with self.subTest(wake=wake):
                self.assertEqual(self.claim("cowork", wake=wake)[0], 400)
        self.assertIsNone(self.wake_row())

    # ---- the Steward's read of the guests (view): safe fields only
    def view(self):
        return {row["name"]: row for row in self.guests.view()}

    def test_the_view_says_who_added_each_guest_whether_it_joined_and_why_its_wake_is_unarmed(self):
        self.codex_sessions()
        self.guests.add("stewarded", by="steward:" + "a" * 32)
        self.add("cowork")
        self.add("armed")
        self.assertEqual(self.view()["stewarded"], {"name": "stewarded", "revoked": False, "unseated": False, "wake": "self_armed", "joined": False,
                                                    "added_by": "steward:" + "a" * 32, "unarmed_why": None})
        self.assertEqual(self.view()["cowork"]["added_by"], "jake")
        self.claim("cowork", wake={"kind": "unarmed", "why": "no thread was given"})
        self.claim("armed", wake={"kind": "codex_queue", "thread": THREAD})
        now = self.view()
        self.assertEqual((now["cowork"]["joined"], now["cowork"]["wake"], now["cowork"]["unarmed_why"]), (True, "self_armed", "no thread was given"))
        self.assertEqual((now["armed"]["joined"], now["armed"]["wake"], now["armed"]["unarmed_why"]), (True, "codex_queue", None))
        self.assertNotIn(THREAD, json.dumps(self.guests.view()), "the thread id is never in the view")

    def test_a_later_armed_join_clears_the_reason_and_a_revoke_shows(self):
        self.codex_sessions()
        self.add()
        self.claim("cowork", wake={"kind": "unarmed", "why": "no thread was given"})
        self.assertEqual(self.view()["cowork"]["unarmed_why"], "no thread was given")
        self.claim("cowork", wake={"kind": "codex_queue", "thread": THREAD})
        self.assertEqual((self.view()["cowork"]["wake"], self.view()["cowork"]["unarmed_why"]), ("codex_queue", None))
        self.guests.revoke("cowork")
        self.assertIs(self.view()["cowork"]["revoked"], True)
        self.assertIs(self.view()["cowork"]["unseated"], False, "a plain revoke is the burn: the Steward's read tells it from an unseat")
        self.add("parked")
        self.guests.revoke("parked", keep_name=True)
        self.assertEqual((self.view()["parked"]["revoked"], self.view()["parked"]["unseated"]), (True, True))

    def test_a_registry_that_will_not_read_raises_and_never_reads_as_no_guests(self):
        self.add()
        self.guests.path.write_text("{not json", encoding="utf-8")
        jsonstore._cache.clear()
        with self.assertRaises(guests_mod.GuestError):
            self.guests.view()
        self.guests.path.unlink()
        jsonstore._cache.clear()
        self.assertEqual(self.guests.view(), [], "no registry file yet is no guests")


class Wake(Base):
    """oc#227: a codex_queue guest's unread mail is nudged once per batch by `codex queue` on its thread; a self_armed or
    none guest is never pushed to; a failure is an event, a retry and, after three, OC is told."""

    def setUp(self):
        super().setUp()
        codex_pin.use(self)
        self.now, self.calls, self.rc = [1000.0], [], 0
        self.sessions = self.dir / "sessions"
        self.sessions.mkdir()
        self.guests.run = self.fake
        self.guests.clock = lambda: self.now[0]
        self.guests.sessions = self.sessions
        self.add("chatgpt")
        self.guests.set_wake("chatgpt", "codex_queue", THREAD, by="oc")

    def fake(self, argv, **kw):
        self.calls.append((argv, kw))
        return mock.Mock(returncode=self.rc, stderr="boom" if self.rc else "", stdout="")

    def mail(self, to="chatgpt"):
        return db.record(self.log, self.store, frm="cc1", to=[to], kind="say", arc=ARC, body="x")["id"]

    def events(self, kind, store=None):
        return [e["meta"] for e in (store or self.store).all_events() if (e.get("meta") or {}).get("event") == kind]

    def activity(self, at, thread=THREAD):
        """The thread's rollout, last written at `at` on the test clock."""
        rollout = self.sessions / f"rollout-2026-10-04T07-59-58-{thread}.jsonl"
        rollout.write_text("{}", encoding="utf-8")
        os.utime(rollout, (at, at))

    def restarted(self):
        """The guests a restarted daemon builds: a new store replayed from the log."""
        store = Store()
        db.replay(self.log, store)
        again = guests_mod.Guests(store, self.log, directory=self.dir / "guests", run=self.fake)
        again.sessions, again.clock = self.sessions, lambda: self.now[0]
        return again

    def test_a_nudge_with_no_pinned_build_is_a_named_failure_and_runs_nothing(self):
        with mock.patch.dict(codex.MANIFEST, {"exe": None}):
            why = self.guests._queue(THREAD, "x")
        self.assertIn("no Codex build is pinned", why)
        self.assertEqual(self.calls, [])

    def test_set_wake_checks_the_kind_the_thread_and_the_guest(self):
        for args, word in ((("chatgpt", "ring", None), "wake kind"), (("chatgpt", "codex_queue", "not-a-uuid"), "lowercase UUID"),
                           (("chatgpt", "codex_queue", None), "needs thread"), (("chatgpt", "none", THREAD), "takes no thread"),
                           (("nobody", "none", None), "not a live guest")):
            with self.subTest(args=args):
                with self.assertRaises(guests_mod.GuestError) as cm:
                    self.guests.set_wake(*args)
                self.assertIn(word, str(cm.exception))
        row = next(r for r in self.guests.rows() if r["name"] == "chatgpt")
        self.assertEqual(row["wake"], {"kind": "codex_queue", "thread": THREAD})

    def test_one_nudge_stays_outstanding_a_restart_keeps_it_and_reading_the_mail_clears_it(self):
        first = self.mail()
        self.guests.wake_pass()
        self.guests.wake_pass()
        (argv, kw), = self.calls
        self.assertEqual(argv[1:], ["queue", "--thread", THREAD, "--message", guests_mod.WAKE_TEXT.format(name="chatgpt")])
        self.assertNotIn(first, argv[-1], "the line carries no mail content")
        self.assertEqual(kw["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0), "the hidden daemon's child never opens a console")
        self.assertEqual(self.events("guest_wake")[0]["covered"], [first])
        again = guests_mod.Guests(self.store, self.log, directory=self.dir / "guests", run=self.fake)
        again.sessions = self.sessions
        again.clock = lambda: self.now[0]
        again.wake_pass()
        self.assertEqual(len(self.calls), 1, "a restart replays the room's events and finds the nudge outstanding")
        self.mail()
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 1, "new mail while the nudge waits queues no second one: it will find both")
        self.assertEqual(self.groom.call("chatgpt", "checkin", {})["unread_count"], 2)
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 1, "checkin reads nothing: the nudge is still outstanding")
        self.groom.call("chatgpt", "inbox", {})
        third = self.mail()
        self.guests.wake_pass()
        self.assertEqual((len(self.calls), self.events("guest_wake")[-1]["covered"]), (2, [third]),
                         "after an inbox read, new mail is nudged at once")

    def test_a_nudge_sent_before_an_unseat_does_not_hold_back_the_reseated_guests_first_one(self):
        self.mail()
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 1)
        self.guests.revoke("chatgpt", by="oc", keep_name=True)
        self.now[0] += 5
        self.guests.reseat("chatgpt", by="oc")
        self.guests.set_wake("chatgpt", "codex_queue", THREAD, by="oc")
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 2, "the old nudge went to the old session: the unread mail is nudged to the new one")
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 2, "and that new nudge is outstanding as usual")

    def test_the_same_unread_mail_is_nudged_again_once_per_timeout_after_activity_and_never_in_between(self):
        first = self.mail()
        self.guests.wake_pass()
        for expected in (2, 3):                         # two full intervals: the refreshed event must not block the next one
            self.activity(self.now[0] + 1)              # the thread's rollout is written after the last nudge
            self.now[0] += guests_mod.WAKE_REARM_S - 1
            self.guests.wake_pass()
            self.assertEqual(len(self.calls), expected - 1, "inside the interval: still outstanding")
            self.now[0] += 1
            self.guests.wake_pass()
            self.assertEqual(len(self.calls), expected)
            self.assertEqual(self.events("guest_wake")[-1]["at"], self.now[0])
        self.assertEqual(self.events("guest_wake")[-1]["covered"], [first])

    def test_a_codex_nudge_holds_while_no_activity_is_observed_since_it_across_a_restart(self):
        self.mail()
        self.guests.wake_pass()

        def intervals(guests):
            for _ in range(4):
                self.now[0] += guests_mod.WAKE_REARM_S
                guests.wake_pass()
        intervals(self.guests)                              # no rollout file
        self.activity(999.0)                                # last written before the nudge
        intervals(self.guests)
        blind = self.restarted()
        blind.sessions = mock.Mock(rglob=mock.Mock(side_effect=OSError("denied")))
        intervals(blind)                                    # the rollout will not read
        intervals(self.restarted())
        self.assertEqual(len(self.calls), 1)

    def test_activity_after_a_codex_nudge_rearms_it_once_the_thread_is_quiet(self):
        self.mail()
        self.guests.wake_pass()
        self.activity(self.now[0] + guests_mod.WAKE_REARM_S - 60)
        self.now[0] += guests_mod.WAKE_REARM_S
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 1, "activity observed under 120 s ago: still quiet-gated")
        self.now[0] += 60
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 2)

    def test_a_nudge_queued_on_another_thread_does_not_hold_the_new_one(self):
        self.mail()
        self.guests.wake_pass()
        self.guests.set_wake("chatgpt", "codex_queue", OTHER_THREAD, by="oc")
        self.guests.wake_pass()
        self.assertEqual([argv[3] for argv, _ in self.calls], [THREAD, OTHER_THREAD])

    def test_an_hour_with_no_activity_tells_oc_once_per_nudge_across_a_restart(self):
        self.mail()
        self.guests.wake_pass()
        self.now[0] += 3599
        self.guests.wake_pass()
        self.assertEqual(self.events("guest_wake_stalled"), [])
        self.now[0] += 1
        self.guests.wake_pass()
        self.guests.wake_pass()
        (told,) = self.events("guest_wake_stalled")
        self.assertEqual((told["guest"], told["thread"], told["nudged"]), ("chatgpt", THREAD, 1000.0))
        (say,) = [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == "guest_wake_stalled"]
        self.assertEqual((say["kind"], guests_mod.to_of(say)), ("say", ["oc"]))
        again = self.restarted()
        self.now[0] += 3600
        again.wake_pass()
        self.assertEqual((len(self.events("guest_wake_stalled", again.store)), len(self.calls)), (1, 1))

    def test_a_cleared_repointed_reseated_or_since_active_nudge_raises_no_stall_alert(self):
        def an_hour_then(change):
            self.now[0] += 3600
            change()
            self.guests.wake_pass()

        def cleared():
            self.groom.call("chatgpt", "inbox", {})
            self.mail()

        def repointed():
            self.guests.set_wake("chatgpt", "codex_queue", OTHER_THREAD, by="oc")

        def reseated():
            self.guests.revoke("chatgpt", by="oc", keep_name=True)
            self.guests.reseat("chatgpt", by="oc")
            repointed()
        self.mail()
        self.guests.wake_pass()
        for change in (cleared, repointed, reseated, lambda: self.activity(self.now[0] - 200, OTHER_THREAD)):
            an_hour_then(change)
        self.assertEqual((len(self.calls), self.events("guest_wake_stalled")), (5, []), "each change: a fresh nudge, no alert")

    def test_a_guest_wake_event_with_no_time_is_not_outstanding_for_the_same_batch_or_a_new_one(self):
        first = self.mail()
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="legacy wake",
                  meta={"event": "guest_wake", "guest": "chatgpt", "thread": THREAD, "covered": [first]})
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 1, "the same batch, covered by an event that predates the latch")
        self.assertIn("at", self.events("guest_wake")[-1])
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 1, "and now it carries a time and holds")

    def test_no_mail_revoked_none_and_self_armed_are_never_queued(self):
        self.guests.wake_pass()
        self.add("cowork")
        self.add("cursor")
        self.guests.set_wake("cowork", "self_armed")
        self.mail("cowork"), self.mail("cursor")
        self.guests.wake_pass()
        self.assertEqual(self.calls, [])
        row = next(r for r in self.guests.rows() if r["name"] == "cursor")
        self.assertEqual(row["wake"], {"kind": "self_armed"}, "a guest nobody set is self_armed, never a Codex queue")
        self.mail()
        self.guests.revoke("chatgpt")
        self.guests.wake_pass()
        self.assertEqual(self.calls, [])

    def test_a_rollout_written_under_120_s_ago_defers_the_wake_and_an_old_one_does_not(self):
        rollout = self.sessions / f"rollout-2026-10-04T07-59-58-{THREAD}.jsonl"
        rollout.write_text("{}", encoding="utf-8")
        self.mail()
        self.now[0] = rollout.stat().st_mtime + 60
        self.guests.wake_pass()
        self.assertEqual(self.calls, [], "mid-turn: not yet")
        self.now[0] = rollout.stat().st_mtime + 121
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 1)

    def test_a_failure_is_named_retried_three_times_then_told_to_oc_once(self):
        self.rc = 3
        self.mail()
        for _ in range(6):
            self.guests.wake_pass()
            self.now[0] += guests_mod.WAKE_RETRY_S
        self.assertEqual(len(self.calls), guests_mod.WAKE_TRIES, "no fourth try for this batch")
        failed = self.events("guest_wake_failed")
        self.assertEqual([f["tries"] for f in failed], [1, 2, 3])
        self.assertIn("exit 3: boom", failed[0]["why"])
        self.assertEqual(self.events("guest_wake"), [])
        (told,) = self.events("guest_wake_gave_up")
        self.assertTrue(next(r for r in self.guests.rows() if r["name"] == "chatgpt")["wake_failing"])
        self.rc = 0
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), guests_mod.WAKE_TRIES, "it stays stopped until the mail is read")
        self.groom.call("chatgpt", "inbox", {})
        self.guests.wake_pass()
        self.assertFalse(next(r for r in self.guests.rows() if r["name"] == "chatgpt")["wake_failing"], "read: the batch is over")

    def test_an_oc_sets_the_wake_through_the_tool_and_a_non_oc_and_a_stray_key_are_refused(self):
        out = self.room.call("oc", "guest", {"op": "wake", "name": "chatgpt", "kind": "self_armed"})
        self.assertEqual(out, {"name": "chatgpt", "wake": {"kind": "self_armed"}})
        self.assertEqual(self.events("guest_wake_set")[-1]["by"], "oc")
        for chair, args, word in (("cc1", {"op": "wake", "name": "chatgpt", "kind": "none"}, "only an OC"),
                                  ("oc", {"op": "wake", "name": "chatgpt", "kind": "none", "token": "x"}, "token"),
                                  ("oc", {"op": "add", "name": "zz", "kind": "none"}, "kind")):
            with self.subTest(args=args):
                with self.assertRaises(mcp.ToolError) as cm:
                    self.room.call(chair, "guest", args)
                self.assertIn(word, str(cm.exception))


SESSION = "72e396de-c0a4-415d-9548-ead482c71a13"


class ClaudeWake(Base):
    """orch#106: a claude_remote guest's unread mail is knocked once per batch by the room's helper, given the session id only;
    the room names a failure from the helper's exit code alone, never its output; quiet is the session transcript's mtime."""

    def setUp(self):
        super().setUp()
        self.now, self.calls, self.rc, self.raise_ = [1000.0], [], 0, None
        self.transcripts = self.dir / "projects"
        (self.transcripts / "C--code").mkdir(parents=True)
        self.guests.run = self.fake
        self.guests.clock = lambda: self.now[0]
        self.guests.transcripts = self.transcripts
        self.add("ccguest")
        self.guests.set_wake("ccguest", "claude_remote", by="oc", session=SESSION)

    def fake(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.raise_:
            raise self.raise_
        return mock.Mock(returncode=self.rc, stdout="tok-SECRET body", stderr="tok-SECRET trace")

    def mail(self):
        return db.record(self.log, self.store, frm="cc1", to=["ccguest"], kind="say", arc=ARC, body="x")["id"]

    def events(self, kind):
        return [e["meta"] for e in self.store.all_events() if (e.get("meta") or {}).get("event") == kind]

    def assertNoSecret(self):
        for e in self.store.all_events():
            self.assertNotIn("tok-SECRET", json.dumps({"body": e.get("body"), "meta": e.get("meta")}))

    def test_set_wake_keeps_each_address_to_its_own_kind(self):
        for args, kw, word in ((("ccguest", "claude_remote"), {}, "needs session"),
                               (("ccguest", "claude_remote"), {"session": "Not-A-Uuid"}, "lowercase UUID"),
                               (("ccguest", "claude_remote", THREAD), {"session": SESSION}, "takes no thread"),
                               (("ccguest", "codex_queue", THREAD), {"session": SESSION}, "takes no session"),
                               (("ccguest", "self_armed"), {"session": SESSION}, "takes no session")):
            with self.subTest(args=args, kw=kw):
                with self.assertRaises(guests_mod.GuestError) as cm:
                    self.guests.set_wake(*args, **kw)
                self.assertIn(word, str(cm.exception))
        row = next(r for r in self.guests.rows() if r["name"] == "ccguest")
        self.assertEqual(row["wake"], {"kind": "claude_remote", "session": SESSION})
        out = self.room.call("oc", "guest", {"op": "wake", "name": "ccguest", "kind": "claude_remote", "session": SESSION})
        self.assertEqual(out, {"name": "ccguest", "wake": {"kind": "claude_remote", "session": SESSION}})

    def test_one_knock_per_batch_by_session_id_only_and_a_restart_does_not_repeat_it(self):
        first = self.mail()
        self.guests.wake_pass()
        self.guests.wake_pass()
        (argv, kw), = self.calls
        self.assertEqual(argv, [sys.executable, "-m", "room.claude_knock", SESSION], "the session id is the only argument")
        self.assertEqual((kw["cwd"], kw["timeout"], kw["stdout"], kw["stderr"], kw["creationflags"]),
                         (config.REPO, guests_mod.KNOCK_TIMEOUT_S, subprocess.DEVNULL, subprocess.DEVNULL,
                          getattr(subprocess, "CREATE_NO_WINDOW", 0)))
        self.assertEqual(self.events("guest_wake")[0], {"event": "guest_wake", "guest": "ccguest", "session": SESSION,
                                                         "covered": [first], "at": 1000.0})
        again = guests_mod.Guests(self.store, self.log, directory=self.dir / "guests", run=self.fake,
                                  transcripts=self.transcripts)
        again.clock = lambda: self.now[0]
        again.wake_pass()
        self.assertEqual(len(self.calls), 1, "a restart replays the room's events and finds the knock outstanding")
        self.mail()
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 1, "new mail while the knock waits sends no second one")
        self.now[0] += guests_mod.WAKE_REARM_S
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 2, "past the timeout it is presumed lost and sent once more")
        self.groom.call("ccguest", "inbox", {})
        self.mail()
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 3, "after an inbox read, new mail is knocked at once")

    def test_a_transcript_written_under_120_s_ago_defers_the_knock_and_an_old_one_does_not(self):
        transcript = self.transcripts / "C--code" / f"{SESSION}.jsonl"
        transcript.write_text("{}", encoding="utf-8")
        self.mail()
        self.now[0] = transcript.stat().st_mtime + 60
        self.guests.wake_pass()
        self.assertEqual(self.calls, [], "mid-turn: not yet")
        self.now[0] = transcript.stat().st_mtime + 121
        self.guests.wake_pass()
        self.assertEqual(len(self.calls), 1)

    def test_a_failure_is_named_from_the_exit_code_alone_retried_three_times_then_told_to_oc(self):
        self.rc = 6
        self.mail()
        for _ in range(5):
            self.guests.wake_pass()
            self.now[0] += guests_mod.WAKE_RETRY_S
        self.assertEqual(len(self.calls), guests_mod.WAKE_TRIES, "each try runs the helper again; no fourth")
        failed = self.events("guest_wake_failed")
        self.assertEqual([f["tries"] for f in failed], [1, 2, 3])
        self.assertEqual(failed[0]["why"], "exit 6: " + claude_knock.REASONS[6])
        (told,) = [e["body"] for e in self.store.all_events() if (e.get("meta") or {}).get("event") == "guest_wake_gave_up"]
        self.assertIn(f"session {SESSION} and that Remote Control is on", told)
        self.assertNoSecret()

    def test_a_timeout_says_the_knock_may_have_landed_and_a_helper_that_will_not_start_is_named_by_type(self):
        self.mail()
        for exc, word in ((subprocess.TimeoutExpired(["x"], 20, output=b"tok-SECRET"), "may have landed"),
                          (OSError("tok-SECRET in a path"), "did not run (OSError)")):
            with self.subTest(exc=type(exc).__name__):
                self.raise_ = exc
                self.guests.wake_pass()
                self.assertIn(word, self.events("guest_wake_failed")[-1]["why"])
                self.now[0] += guests_mod.WAKE_RETRY_S
        self.assertNoSecret()


if __name__ == "__main__":
    unittest.main()
