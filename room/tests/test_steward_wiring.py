"""P23-4 S2: the Steward's reach into a linked room. The room's four routes (brief, state, read, say) through the real server, gate first;
the Steward room's five tools, admission first, with the link client mocked.

    python -m unittest room.tests.test_steward_wiring
"""
import http.client
import json
import os
import pathlib
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import config, db, mcp, registry, roomconfig, server, steward, steward_export, steward_link as link, steward_seat
from room.seatreg import SeatError
from room.seating import Seating
from room.store import Store

ARC = "ARC_ONE"
TOML = f'[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "{ARC}"\n[chairs.eng]\nvendor = "codex"\nroles = ["ENG"]\narc = "{ARC}"\n'
ROWS = {"alpha": {"id": "alpha", "arc": ARC}, "steward": {"id": "steward", "arc": "STEWARD"}}
TOKEN = "s" * 40
RID = "0123456789abcdef0123456789abcdef"
CURL = 'curl -H "Cookie: sid=abc123" https://x.test'


class Routes(unittest.TestCase):
    """The target room (alpha): GET brief/state, POST read/say, each behind the link bearer."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        token = self.tmp / "state" / "steward_link_in.token"
        token.parent.mkdir(parents=True)
        token.write_text(TOKEN, encoding="ascii")
        for patch in (mock.patch.object(config, "ROOM_HOME", self.tmp), mock.patch.object(config, "PROJECT", "alpha"),
                      mock.patch.object(config, "ROOM_ARC", ARC), mock.patch.object(registry, "load", lambda *a, **k: ROWS)):
            patch.start()
            self.addCleanup(patch.stop)
        was = roomconfig.freeze(roomconfig.parse(TOML))
        self.addCleanup(roomconfig.freeze, was)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.store.roster = [{"chair": "oc", "arc": ARC, "state": "idle", "generation": 3, "unread": 0, "declared": True}]
        self.seats = types.SimpleNamespace(occupancy=object())          # the seat registry (seatreg.Seats), which owns the occupancy
        room = types.SimpleNamespace(log=self.log, store=self.store, arc=ARC, mode=None, phase_ledger=None, seats=self.seats)
        seating = Seating(self.tmp / "seating.json", chairs=("oc", "eng"))      # the real class: it has no occupancy attribute
        self.srv =server.make_server(self.store, "tok", port=0, room=room, seating=seating)
        self.srv.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def send(self, method, path, body=None, token=TOKEN, receipt=RID, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}),
                   **({"X-Steward-Receipt": receipt} if receipt else {})}
        data = raw if raw is not None else (json.dumps(body) if body is not None else None)
        conn.request(method, path, data, headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def events(self, name):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == name]

    def test_every_route_refuses_a_bad_bearer_the_same_way_before_the_body_or_state_is_read(self):
        before = len(self.store.events)
        for method, path in (("GET", "/api/steward/brief"), ("GET", "/api/steward/state"), ("POST", "/api/steward/read"),
                             ("POST", "/api/steward/say"), ("POST", "/api/steward/seat_missing_role"),
                             ("POST", "/api/steward/stop_oc"), ("POST", "/api/steward/overrule_preview"),
                             ("POST", "/api/steward/overrule")):
            for token in (None, "", "z" * 40, "tok"):
                with self.subTest(path=path, token=token):
                    code, out = self.send(method, path, raw="{not json" if method == "POST" else None, token=token)
                    self.assertEqual((code, out), (403, {"error": "refused", "detail": link.REFUSED}))
        self.assertEqual(len(self.store.events), before)

    def test_the_overrule_routes_need_a_receipt_and_an_approvals_service_and_name_nothing_else(self):
        for path in ("/api/steward/overrule_preview", "/api/steward/overrule"):
            with self.subTest(path=path):
                code, out = self.send("POST", path, {"approval": "x"})            # this fixture has no approvals service
                self.assertEqual((code, "not enabled" in out["detail"]), (503, True))
        self.srv.approvals = types.SimpleNamespace(overrules=object())
        code, out = self.send("POST", "/api/steward/overrule", {"approval": "x"}, receipt="")
        self.assertEqual((code, "32 lowercase hex" in out["detail"]), (400, True))
        code, out = self.send("POST", "/api/steward/overrule_preview", {"approval": "x", "extra": 1})
        self.assertEqual((code, "exactly {approval}" in out["detail"], "extra" in out["detail"]), (400, True, True))

    def test_the_browser_token_is_not_a_link_credential(self):
        code, _ = self.send("GET", "/api/steward/brief", token=None)
        self.assertEqual(code, 403)
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", "/api/steward/brief", headers={"X-Room-Token": "tok", "X-Steward-Receipt": RID})
        self.assertEqual(conn.getresponse().status, 403)

    def test_brief_and_state_are_the_rooms_own_projection_with_one_summary_record(self):
        code, out = self.send("GET", "/api/steward/brief")
        self.assertEqual((code, out["receipt"]), (200, {"id": RID, "logged": True}))
        self.assertEqual((out["data"]["room"]["room_id"], out["data"]["room"]["arc"]), ("alpha", ARC))
        self.assertEqual(out["data"]["phases"], {"unknown": "no phase service on this daemon"})
        code, out = self.send("GET", "/api/steward/state", receipt="1" * 32)
        self.assertEqual(code, 200)
        self.assertEqual(out["data"]["requests"], {"unknown": "no request store on this daemon"})
        self.assertEqual(out["data"]["approvals"], {"unknown": "no approvals service on this daemon"})
        roots = out["data"]["roots"]                  # the daemon's own resolved paths and identity, a fixed whitelist
        self.assertEqual(set(roots), {"room_id", "boot_id", "code_ref", "home", "chairs", "state"})
        self.assertEqual((roots["room_id"], roots["home"], roots["chairs"], roots["state"]),
                         (config.PROJECT, str(config.ROOM_HOME), str(config.CHAIRS_ROOT), str(config.STATE)))
        self.assertEqual([(e["meta"]["kind"], e["meta"]["receipt_id"]) for e in self.events("steward_read")], [("brief", RID), ("state", "1" * 32)])
        self.assertNotIn(TOKEN, json.dumps(out))

    def test_the_one_summary_record_carries_ms_and_the_section_times_and_nothing_else_new(self):
        now = [-0.001]

        def clock():
            now[0] += 0.001
            return now[0]
        with mock.patch.object(steward_export, "CLOCK", clock):
            code, out = self.send("GET", "/api/steward/brief")
        self.assertEqual((code, out["receipt"], sorted(out)), (200, {"id": RID, "logged": True}, ["data", "receipt"]))
        [rec] = self.events("steward_read")
        self.assertEqual(set(rec["meta"]), {"event", "receipt_id", "kind", "ms", "sections"})
        self.assertEqual(rec["meta"]["sections"], {name: 1 for name in ("roster", "oc", "notes", "board", "phases", "ledger", "asks_to_jake")})
        self.assertEqual(rec["meta"]["ms"], 15)        # entry, seven one-step sections, the read before the record's own append
        self.assertEqual(rec["body"], f"steward brief {RID[:8]} ms=15 sections=roster=1,oc=1,notes=1,board=1,phases=1,ledger=1,asks_to_jake=1")
        self.assertEqual(len(self.events("steward_read")), 1)

    def test_a_read_has_ms_and_no_section_times_and_a_refusal_still_records_nothing(self):
        self.send("POST", "/api/steward/read", {"kind": "roster"})
        [rec] = self.events("steward_read")
        self.assertEqual((rec["meta"]["sections"], isinstance(rec["meta"]["ms"], int) and rec["meta"]["ms"] >= 0), ({}, True))
        self.assertRegex(rec["body"], rf"steward read:roster {RID[:8]} ms=\d+$")        # no sections clause for a read
        self.send("POST", "/api/steward/read", {"kind": "nope"})
        self.assertEqual(len(self.events("steward_read")), 1)

    def test_handoff_route_injects_only_a_read_only_metadata_snapshot(self):
        rid = "rq-oc-g3-01234567"
        self.srv.requests = types.SimpleNamespace(snapshot=mock.Mock(return_value=[
            {"id": rid, "arc": ARC, "chair": "oc", "generation": 3, "state": "failed", "why": "outage",
             "doc": {"sha256": "a" * 64, "size": 123, "path": "private path", "body": "private body"},
             "future_key": "private future field"}]))
        with mock.patch("builtins.open", side_effect=AssertionError("metadata reads no files")):
            code, out = self.send("POST", "/api/steward/read", {"kind": "handoff", "params": {"request": rid}})
        self.assertEqual(code, 200)
        self.assertEqual(out["data"]["request"], rid)
        self.assertEqual(out["data"]["doc"], {"sha256": "a" * 64, "size": 123, "availability": "retained"})
        self.assertNotIn("private", json.dumps(out))
        self.srv.requests.snapshot.assert_called_once_with()
        self.srv.requests = None
        code, out = self.send("POST", "/api/steward/read", {"kind": "handoff", "params": {"request": rid}}, receipt="1" * 32)
        self.assertEqual(code, 200)
        self.assertIn("unknown", out["data"])

    def test_the_rooms_real_mode_reaches_brief_and_state_as_its_word(self):
        class Mode:                                           # mode.Mode's real shapes: get() the dict, name() the word
            def get(self):
                return {"mode": "away", "source": "file", "since": 1.0, "by": "oc"}

            def name(self):
                return self.get()["mode"]
        self.srv.room.mode = Mode()
        self.assertEqual(self.send("GET", "/api/steward/brief")[1]["data"]["room"]["mode"], "away")
        self.assertEqual(self.send("GET", "/api/steward/state", receipt="1" * 32)[1]["data"]["mode"], "away")

    def durable_reads(self):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "steward_read"]

    def test_a_read_summary_that_committed_but_failed_to_publish_is_logged_and_catch_up_recovers_it(self):
        with mock.patch.object(self.srv.store, "upsert_event", side_effect=RuntimeError("stream")):
            code, out = self.send("GET", "/api/steward/brief")
        self.assertEqual((code, out["receipt"]), (200, {"id": RID, "logged": True}))         # the append committed
        self.assertEqual(len(self.durable_reads()), 1)
        self.assertEqual(self.events("steward_read"), [])                                    # not yet in the live stream
        self.assertGreaterEqual(db.catch_up(self.log, self.store), 1)
        self.assertEqual(len(self.events("steward_read")), 1)
        self.assertEqual(len(self.durable_reads()), 1)
        self.assertEqual(db.catch_up(self.log, self.store), 0)

    def test_a_read_whose_summary_could_not_be_appended_says_so_and_still_answers(self):
        with mock.patch.object(self.log, "append", side_effect=OSError("disk")):
            code, out = self.send("GET", "/api/steward/brief")
        self.assertEqual((code, out["receipt"]), (200, {"id": RID, "logged": False}))
        self.assertEqual(self.durable_reads(), [])

    def test_a_read_needs_a_receipt_header_and_a_valid_body(self):
        self.assertEqual(self.send("GET", "/api/steward/brief", receipt=None)[0], 400)
        self.assertEqual(self.send("GET", "/api/steward/brief", receipt="short")[0], 400)
        self.assertEqual(self.events("steward_read"), [])
        code, out = self.send("POST", "/api/steward/read", {"kind": "log", "params": {"arc": "Other_arc"}})
        self.assertEqual(code, 400)
        self.assertIn("arc", out["detail"])
        self.assertEqual(self.send("POST", "/api/steward/read", {"kind": "state"})[0], 400)
        self.assertEqual(self.events("steward_read"), [])               # a refusal records no summary

    def test_a_read_serves_its_kind_and_the_summary_names_the_kind_only(self):
        code, out = self.send("POST", "/api/steward/read", {"kind": "roster"})
        self.assertEqual(code, 200)
        self.assertEqual([r["chair"] for r in out["data"]["roster"]], ["oc"])
        [rec] = self.events("steward_read")
        self.assertEqual(rec["meta"]["kind"], "read:roster")
        self.assertRegex(rec["body"], rf"steward read:roster {RID[:8]} ms=\d+")

    def test_a_push_read_carries_the_rooms_cache_only_control_or_says_there_is_no_client(self):
        """P36-26 2a: server._steward_export hands the real read a cache-and-store provider; no push client is an explicit unavailable."""
        code, out = self.send("POST", "/api/steward/read", {"kind": "push"})
        self.assertEqual((code, out["data"]["control"]),
                         (200, {"state": "unavailable", "reason": "push client not running", "age_s": None, "data": None, "asks": {}}))
        view = {"state": "observed", "reason": None, "age_s": 2.0,
                "data": {"room_id": "alpha", "broker_now": 500.0, "grant": None, "pending": [
                    {"request_id": "b" * 32, "destination": "acme/widgets", "commit_oid": "c" * 40, "expires_utc": 900.0}]}}
        client = types.SimpleNamespace(arc=ARC, room_id="alpha", control_view=lambda: view)        # nothing else: a broker call would raise here
        self.srv.room.push_client = client
        code, out = self.send("POST", "/api/steward/read", {"kind": "push"}, receipt="1" * 32)
        control = out["data"]["control"]
        self.assertEqual((code, control["state"], control["data"]["pending"][0]["request_id"], control["asks"]), (200, "observed", "b" * 32, {}))

    def test_the_git_and_desk_kinds_reach_their_sources_through_the_route(self):
        view = {"main_tip": "ab" * 20, "prunable_sha": "cd" * 32, "worktrees": [], "branches": [], "errors": []}
        with mock.patch("room.server.steward_git.view", return_value=view) as seen:
            code, out = self.send("POST", "/api/steward/read", {"kind": "git"})
        self.assertEqual((code, out["data"]["main_tip"]), (200, "ab" * 20))
        self.assertEqual((seen.call_args.args, seen.call_args.kwargs), ((config.PROJECT_DIR,), {"only": None}))
        with mock.patch("room.server.steward_git.view", return_value=view) as seen:      # an exact lookup asks for that tree's dirt
            code, _ = self.send("POST", "/api/steward/read", {"kind": "git", "params": {"worktree": "_scratch/wt/x"}}, receipt="8" * 32)
        self.assertEqual((code, seen.call_args.kwargs), (200, {"only": ["_scratch/wt/x"]}))
        code, out = self.send("POST", "/api/steward/read", {"kind": "desk"})
        self.assertEqual((code, out["data"]["rows"]), (200, []))         # the real SQLite reader: no approval rows in this room
        self.assertEqual([e["meta"]["kind"] for e in self.events("steward_read")], ["read:git", "read:git", "read:desk"])

    def test_a_secret_in_a_chair_note_never_leaves_through_a_read(self):
        db.record(self.log, self.store, frm="oc", to=["room"], kind="say", arc=ARC, body=f"ran {CURL}")
        code, out = self.send("POST", "/api/steward/read", {"kind": "log", "params": {"since": 0, "boot": self.store.boot_id}})
        self.assertEqual(code, 200)
        self.assertNotIn("abc123", json.dumps(out))

    def say(self, to="oc", body="check the handoff", receipt=RID, **kw):
        return self.send("POST", "/api/steward/say", {"to": to, "body": body, **kw}, receipt=receipt)

    def test_a_say_is_one_native_event_from_the_steward_and_the_echo_says_logged(self):
        code, out = self.say()
        self.assertEqual((code, out["outcome"], out["to"]), (200, "ok", ["oc"]))
        self.assertTrue(out["detail"].startswith("logged room:"))
        [ev] = self.events("steward_say")
        self.assertEqual((ev["from"], ev["to"], ev["kind"], ev["body"]), ("stew@steward", ["oc"], "say", "check the handoff"))
        self.assertEqual(ev["meta"]["via"], "steward_link")
        self.assertNotEqual(ev["from"], "jake")

    def seat(self, **kw):
        return self.send("POST", "/api/steward/seat_missing_role", {"role": "OC", **kw})

    def test_a_seat_ask_is_one_steward_seat_call_and_the_echo_carries_the_receipt(self):
        result = {"outcome": "recovered", "seat": "oc", "how": "resume", "receipt": RID}
        with mock.patch.object(steward_seat, "seat", return_value=result) as seat:
            code, out = self.seat()
        self.assertEqual((code, out), (200, {"outcome": "recovered", "seat": "oc", "how": "resume", "receipt": {"id": RID}}))
        seats, _, _, receipt, role = seat.call_args.args
        kwargs = seat.call_args.kwargs
        self.assertEqual((seats, receipt, role), (self.seats, RID, "OC"))
        self.assertEqual((kwargs["fresh"], kwargs["vendor"], kwargs["models"]), (False, None, None))

    def test_a_seat_ask_passes_a_vendor_and_models_through_and_refuses_any_other_key_by_name(self):
        result = {"outcome": "targeted", "seat": "oc", "vendor": "codex", "receipt": RID}
        with mock.patch.object(steward_seat, "seat", return_value=result) as seat:
            code, out = self.seat(vendor="codex", models={"codex": "gpt-6-sol"})
            self.assertEqual((code, out["vendor"]), (200, "codex"))
            self.assertEqual((seat.call_args.kwargs["vendor"], seat.call_args.kwargs["models"]), ("codex", {"codex": "gpt-6-sol"}))
            seat.reset_mock()
            code, out = self.seat(vendor="codex", arc="x")
            self.assertEqual(code, 400)
            self.assertIn("arc", str(out))
            seat.assert_not_called()

    def stop(self, **body):
        return self.send("POST", "/api/steward/stop_oc", body)

    def test_a_stop_ask_is_one_stop_oc_call_and_the_echo_carries_the_receipt(self):
        result = {"outcome": "stopping", "seat": "oc", "generation": 3, "stopping": 3, "abandoned": None, "receipt": RID}
        with mock.patch.object(steward_seat, "stop_oc", return_value=result) as stop:
            code, out = self.stop(generation=3)
        self.assertEqual((code, out), (200, {**result, "receipt": {"id": RID}}))
        seats, _, _, receipt, generation = stop.call_args.args
        self.assertEqual((seats, receipt, generation), (self.seats, RID, 3))

    def test_a_stop_ask_takes_exactly_a_generation_and_keeps_a_refusals_status(self):
        with mock.patch.object(steward_seat, "stop_oc", side_effect=SeatError(409, "oc: handoff open")) as stop:
            for body, said in (({}, "exactly {generation}"), ({"generation": 3, "chair": "oc"}, "chair"), ({"chair": "oc"}, "chair")):
                with self.subTest(body=body):
                    code, out = self.stop(**body)
                    self.assertEqual(code, 400)
                    self.assertIn(said, out["detail"])
            stop.assert_not_called()
            code, out = self.stop(generation=3)
        self.assertEqual((code, out["detail"]), (409, "oc: handoff open"))

    def test_a_seat_ask_passes_fresh_only_as_a_real_boolean(self):
        with mock.patch.object(steward_seat, "seat", return_value={"outcome": "started", "seat": "oc"}) as seat:
            self.assertEqual(self.seat(fresh=True)[0], 200)
            self.assertEqual({k: v for k, v in seat.call_args.kwargs.items() if k != "reqs"},
                             {"fresh": True, "vendor": None, "models": None})
            seat.reset_mock()
            for bad in (1, "true", None):
                with self.subTest(fresh=bad):
                    code, out = self.seat(fresh=bad)
                    self.assertEqual(code, 400)
                    self.assertIn("fresh is true or false", out["detail"])
        seat.assert_not_called()

    def test_a_seat_refusal_keeps_its_status_and_reason(self):
        with mock.patch.object(steward_seat, "seat", side_effect=SeatError(409, "OC is occupied and not proved dead: oc: running")):
            code, out = self.seat()
        self.assertEqual(code, 409)
        self.assertIn("not proved dead", out["detail"])

    def test_a_seat_ask_takes_exactly_a_role_and_refuses_the_rest_by_name_before_any_seat_call(self):
        with mock.patch.object(steward_seat, "seat") as seat:
            for body, said in (({}, "exactly {role}"), ({"role": "OC", "chair": "oc"}, "chair"), ({"chair": "oc"}, "chair")):
                with self.subTest(body=body):
                    code, out = self.send("POST", "/api/steward/seat_missing_role", body)
                    self.assertEqual(code, 400)
                    self.assertIn(said, out["detail"])
        seat.assert_not_called()

    def through_caller(self, tool, answer, **args):
        """orch#176: this route's own 200 body through the Steward room's actual tool call (its _steward_result: echo, outcome arm, summary)."""
        room = mcp.Room(self.store, self.log, ARC)

        def reply(_room, _endpoint, body=None, receipt_id=None, **_kw):       # the caller mints a read's id: the body is the route's, with that id echoed
            return 200, {**answer, "receipt": {**answer["receipt"], "id": receipt_id}}, receipt_id
        with mock.patch.object(steward, "is_steward_room", return_value=True), mock.patch.object(link, "call", side_effect=reply):
            return room.call("oc", tool, {"room": "alpha", **args})

    def test_the_real_routes_answers_keep_their_outcome_word_through_the_actual_caller(self):
        code, brief = self.send("GET", "/api/steward/brief")
        self.assertEqual(code, 200)
        self.assertEqual(self.through_caller("room_brief", brief)["answer"]["data"], brief["data"])
        code, read = self.send("POST", "/api/steward/read", {"kind": "roster"})
        self.assertEqual(code, 200)
        self.assertEqual(self.through_caller("room_read", read, kind="roster")["answer"]["data"], read["data"])
        for label in ("sent", "replayed"):
            code, said = self.say()
            self.assertEqual((code, said.get("replayed", False)), (200, label == "replayed"))
            self.assertEqual(self.through_caller("room_say", said, to="oc", body="check the handoff", receipt_id=RID)["answer"]["outcome"], "ok")
        calls = [e["meta"] for e in self.events("steward_call")]
        self.assertEqual([(m["kind"], m["outcome"]) for m in calls], [("brief", "served"), ("read:roster", "served"), ("say", "ok"), ("say", "ok")])

    def test_the_real_seat_route_keeps_every_outcome_word_through_the_actual_caller(self):
        shapes = {steward_seat.RECOVERED: {"seat": "oc", "how": "resume"}, steward_seat.RELEASED: {"seat": "oc", "how": "fresh"},
                  steward_seat.STARTED: {"seat": "oc"}, steward_seat.SEATED: {"seat": "oc"}}
        for outcome, rest in shapes.items():
            with self.subTest(outcome=outcome), mock.patch.object(steward_seat, "seat", return_value={"outcome": outcome, **rest, "receipt": RID}):
                code, out = self.seat()
                self.assertEqual(code, 200)
                self.assertEqual(self.through_caller("room_seat", out, role="OC", receipt_id=RID)["answer"]["outcome"], outcome)
                self.assertEqual(self.events("steward_call")[-1]["meta"]["outcome"], outcome)

    def test_a_repeat_answers_the_first_outcome_and_sends_nothing_twice(self):
        first = self.say()[1]
        code, again = self.say()
        self.assertEqual((code, again["replayed"], again["outcome"], again["detail"]), (200, True, "ok", first["detail"]))
        self.assertEqual(len(self.events("steward_say")), 1)

    def test_one_receipt_id_for_a_different_message_is_refused(self):
        self.say()
        code, out = self.say(body="something else")
        self.assertEqual(code, 409)
        self.assertIn("different action", out["detail"])
        self.assertEqual(len(self.events("steward_say")), 1)

    def test_an_intent_with_no_outcome_is_for_the_sender_to_reconcile_never_rerun(self):
        sha = link.action_sha("say", "oc", {"body": "check the handoff"})
        link.once(self.log, self.store, RID, "say", sha)                # an earlier attempt that died before its outcome
        code, out = self.say()
        self.assertEqual(code, 409)
        self.assertIn("reconcile", out["detail"])
        self.assertEqual(self.events("steward_say"), [])

    def test_a_say_refuses_an_unknown_address_an_unhandled_key_and_an_oversize_body_by_name_before_any_intent(self):
        cases = [(dict(to="nobody"), 400, "nobody"), (dict(to="oc", extra=1), 400, "extra"), (dict(body="  "), 400, "empty"),
                 (dict(body="x" * (mcp.BODY_CAP + 1)), 413, "over")]
        for kw, status, said in cases:
            with self.subTest(kw=list(kw)):
                code, out = self.say(**kw)
                self.assertEqual(code, status)
                self.assertIn(said, out["detail"])
        self.assertEqual(self.events("steward_intent"), [])
        self.assertEqual(self.events("steward_say"), [])

    def test_a_say_failing_to_log_records_a_refused_outcome_and_names_it(self):
        with mock.patch.object(self.log, "append", side_effect=OSError("disk")):
            code, out = self.say()
        self.assertEqual(code, 503)
        code, again = self.say()
        self.assertEqual((code, again["outcome"]), (200, "refused"))         # the first outcome stands; the sender reconciles
        self.assertEqual(self.durable_says(), [])

    def durable_says(self):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "steward_say"]

    def test_a_say_that_committed_but_failed_to_publish_is_still_logged_and_a_retry_sends_no_second(self):
        with mock.patch.object(self.srv.store, "upsert_event", side_effect=RuntimeError("stream")):
            code, out = self.say()
        self.assertEqual((code, out["outcome"]), (200, "ok"))                # never a false "not logged" after a durable say
        self.assertIn("live stream was not updated", out["detail"])
        self.assertEqual(len(self.durable_says()), 1)
        self.assertEqual(self.live_says(), [])                               # committed, not yet in the stream
        code, again = self.say()
        self.assertEqual((code, again["replayed"], again["outcome"]), (200, True, "ok"))
        self.assertEqual(len(self.durable_says()), 1)
        self.assertGreaterEqual(db.catch_up(self.log, self.store), 1)        # the existing recovery publishes it (and the receipt rows)
        self.assertEqual(len(self.live_says()), 1)                           # one live say, and the durable one is still one
        self.assertEqual(len(self.durable_says()), 1)
        self.assertEqual(db.catch_up(self.log, self.store), 0)

    def live_says(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "steward_say"]


class Tools(unittest.TestCase):
    """The Steward room's tools: admission before anything is read or called."""
    NAMES = ("rooms", "room_brief", "room_state", "room_read", "room_say", "room_seat", "room_stop_oc", "room_overrule_preview", "room_overrule")
    SHA = "ab" * 32
    ARGS = {"rooms": {}, "room_brief": {"room": "alpha"}, "room_state": {"room": "alpha"}, "room_read": {"room": "alpha", "kind": "roster"},
            "room_say": {"room": "alpha", "to": "oc", "body": "hello"}, "room_seat": {"room": "alpha", "role": "OC"}, "room_stop_oc": {"room": "alpha", "generation": 3}, "room_git": {"room": "alpha"},
            "room_overrule_preview": {"room": "alpha", "approval": "room:9"},
            "room_overrule": {"room": "alpha", "approval": "room:9", "call_sha256": "ab" * 32, "finding": "a false deny of a read"}}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        was = roomconfig.freeze(roomconfig.parse(TOML.replace(ARC, "T_arc")))
        self.addCleanup(roomconfig.freeze, was)
        self.steward_room = mock.patch.object(steward, "is_steward_room", return_value=True)
        self.steward_room.start()
        self.addCleanup(self.steward_room.stop)
        self.reply = self.logged = None
        self.stamps = {"concurrent": 3, "identity_ms": 4, "opener_start_ms": 5, "opener_end_ms": 15005, "error_stage": "opener", "end_ms": 15006}
        self.calls = mock.patch.object(link, "call", side_effect=self.answer)
        self.fake = self.calls.start()
        self.addCleanup(self.calls.stop)

    def answer(self, room, endpoint, body=None, receipt_id=None, **kw):
        """The linked room's valid reply, echoing the receipt id it was given, unless a test set `reply` to something else."""
        if kw.get("stamps") is not None:
            kw["stamps"].update(self.stamps)
        if callable(self.reply):
            return self.reply(receipt_id)
        if endpoint == "say":
            return 200, {"receipt": {"id": receipt_id}, "outcome": "ok", "detail": "logged room:1", "id": "room:1", "to": ["oc"]}, receipt_id
        if endpoint == "seat_missing_role":
            return 200, {"receipt": {"id": receipt_id}, "outcome": "recovered", "seat": "oc", "how": "resume"}, receipt_id
        if endpoint == "stop_oc":
            return 200, {"receipt": {"id": receipt_id}, "outcome": "stopping", "seat": "oc", "generation": body["generation"],
                         "stopping": body["generation"], "abandoned": None}, receipt_id
        if endpoint == "overrule_preview":
            return 200, {"receipt": {"id": receipt_id}, "approval": body["approval"], "call_sha256": self.SHA, "chair": "eng", "mode": "retry",
                         "state": "denied", "available": True, "call": {"tool_name": "Read"}}, receipt_id
        if endpoint == "overrule":
            return 200, {"receipt": {"id": receipt_id}, "outcome": "issued", "approval": body["approval"], "call_sha256": body["call_sha256"],
                         "chair": "eng", "mode": "retry", "state": "issued", "by": "steward", "id": "room:77"}, receipt_id
        return 200, {"receipt": {"id": receipt_id, "logged": True if self.logged is None else self.logged}, "data": {}}, receipt_id

    def use(self, name, chair="oc", **over):
        return self.room.call(chair, name, {**self.ARGS[name], **over})

    def summaries(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "steward_call"]

    def test_nothing_is_read_or_called_outside_the_steward_room_or_by_anyone_but_the_oc(self):
        for name in self.NAMES:
            with self.subTest(name=name, case="not the steward room"), mock.patch.object(steward, "is_steward_room", return_value=False), \
                    self.assertRaisesRegex(mcp.ToolError, "only the Steward room"):
                self.use(name)
            with self.subTest(name=name, case="not the OC"), self.assertRaisesRegex(mcp.ToolError, "current OC holder"):
                self.use(name, chair="eng")
        self.fake.assert_not_called()
        self.assertEqual([e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "steward_call"], [])

    def test_a_predecessor_is_not_the_current_oc(self):
        prev = types.SimpleNamespace(chair="oc", role="prev", address="oc.prev")
        with self.assertRaisesRegex(mcp.ToolError, "current OC holder"):
            self.room._room_brief(prev, {"room": "alpha"})
        self.fake.assert_not_called()

    def test_the_tools_use_only_the_fixed_endpoints_and_send_exactly_the_checked_body(self):
        self.use("room_brief")
        self.use("room_state")
        self.use("room_read", params={"limit": 5})
        out = self.use("room_say", receipt_id=RID)
        self.assertEqual([c.args[1] for c in self.fake.call_args_list], ["brief", "state", "read", "say"])
        self.assertEqual(self.fake.call_args_list[2].args[2], {"kind": "roster", "params": {"limit": 5}})
        self.assertEqual(self.fake.call_args_list[3].args[2], {"to": "oc", "body": "hello"})
        self.assertEqual(self.fake.call_args_list[3].kwargs["receipt_id"], RID)
        self.assertEqual((out["room"], out["receipt_id"], out["steward_logged"]), ("alpha", RID, True))

    def test_a_brief_summary_carries_the_calls_phase_stamps_in_meta_and_body_and_a_failed_one_too(self):
        self.use("room_brief")
        [rec] = self.summaries()
        self.assertEqual(rec["meta"]["timing"], self.stamps)
        self.assertIn("timing: concurrent=3 identity_ms=4 opener_start_ms=5 opener_end_ms=15005 error_stage=opener end_ms=15006", rec["body"])
        self.reply = lambda rid: (503, {"detail": "busy"}, rid)
        with self.assertRaises(mcp.ToolError):
            self.use("room_brief")
        self.assertEqual(self.summaries()[-1]["meta"]["timing"], self.stamps)
        self.assertEqual(self.summaries()[-1]["meta"]["outcome"], "answered 503")

    def test_room_seat_sends_the_fixed_endpoint_and_only_the_role_and_keeps_the_outcome_word(self):
        out = self.use("room_seat", receipt_id=RID)
        [call] = self.fake.call_args_list
        self.assertEqual((call.args[1], call.args[2], call.kwargs["receipt_id"]), ("seat_missing_role", {"role": "OC"}, RID))
        self.assertEqual((out["receipt_id"], out["answer"]["outcome"]), (RID, "recovered"))
        self.assertEqual({k: self.summaries()[-1]["meta"][k] for k in ("kind", "outcome")}, {"kind": "seat", "outcome": "recovered"})

    def test_room_git_keeps_the_outcome_word_of_a_ran_ambiguous_or_repeated_answer_with_an_id_only_receipt(self):
        """orch#176: a git 200 has receipt {id} and no `logged`; it used to end in a KeyError after the op had run."""
        shapes = {"ran": {"exit": 0}, "ambiguous": {"reason": "git did not say"}, "ran, repeat": {"exit": 0, "repeat": True}}
        for label, rest in shapes.items():
            outcome = label.split(",")[0]
            self.reply = lambda rid, rest=rest, outcome=outcome: (200, {"receipt": {"id": rid}, "op": "worktree_stash_remove", "outcome": outcome, **rest}, rid)
            with self.subTest(label=label):
                out = self.use("room_git", op="worktree_stash_remove", receipt_id=RID)
                self.assertEqual((out["receipt_id"], out["answer"]["outcome"]), (RID, outcome))
                self.assertEqual({k: self.summaries()[-1]["meta"][k] for k in ("kind", "outcome")}, {"kind": "git", "outcome": outcome})

    def test_room_seat_sends_fresh_only_when_true_and_only_for_the_oc(self):
        self.use("room_seat", receipt_id=RID, fresh=True)
        self.assertEqual(self.fake.call_args.args[2], {"role": "OC", "fresh": True})
        self.fake.reset_mock()
        self.use("room_seat", receipt_id=RID, fresh=False)
        self.assertEqual(self.fake.call_args.args[2], {"role": "OC"})
        self.fake.reset_mock()
        for args in ({"fresh": 1}, {"fresh": "yes"}, {"role": "VAL", "fresh": True}):
            with self.subTest(args=args), self.assertRaisesRegex(mcp.ToolError, "fresh is true or false"):
                self.use("room_seat", **args)
        self.fake.assert_not_called()

    def test_room_seat_sends_vendor_and_models_only_when_named_and_needs_the_vendor_echoed(self):
        self.reply = lambda rid: (200, {"receipt": {"id": rid}, "outcome": "targeted", "seat": "oc", "vendor": "codex"}, rid)
        out = self.use("room_seat", receipt_id=RID, vendor="codex", models={"codex": "gpt-6-sol"})
        self.assertEqual(self.fake.call_args.args[2], {"role": "OC", "vendor": "codex", "models": {"codex": "gpt-6-sol"}})
        self.assertEqual(out["answer"]["outcome"], "targeted")
        self.fake.reset_mock()
        self.use("room_seat", receipt_id=RID, vendor="codex")
        self.assertEqual(self.fake.call_args.args[2], {"role": "OC", "vendor": "codex"})
        self.reply = lambda rid: (200, {"receipt": {"id": rid}, "outcome": "targeted", "seat": "oc", "vendor": "claude"}, rid)
        with self.assertRaises(mcp.ToolError):
            self.use("room_seat", receipt_id=RID, vendor="codex")       # an answer that does not repeat the vendor is no success

    def seat_form(self, **args):
        return self.room.call("oc", "room_seat", {"room": "alpha", **args})

    def test_room_seat_seat_form_sends_the_seat_op_endpoint_with_only_the_ops_keys_and_checks_the_echo(self):
        self.reply = lambda rid: (200, {"receipt": {"id": rid}, "outcome": "stopping", "seat": "engi", "op": "stop", "generation": 3}, rid)
        out = self.seat_form(seat="engi", op="stop", generation=3, force=True, receipt_id=RID)
        [call] = self.fake.call_args_list
        self.assertEqual((call.args[1], call.args[2]), ("seat_op", {"seat": "engi", "op": "stop", "generation": 3, "force": True}))
        self.assertEqual(out["answer"]["outcome"], "stopping")
        self.fake.reset_mock()
        self.reply = lambda rid: (200, {"receipt": {"id": rid}, "outcome": "started", "seat": "engi", "op": "start", "generation": 4}, rid)
        self.seat_form(seat="engi", op="start", resume=True, terminal=True, receipt_id=RID)
        self.assertEqual(self.fake.call_args.args[2], {"seat": "engi", "op": "start", "resume": True, "terminal": True})
        for gen in ({}, {"generation": "4"}, {"generation": True}, {"generation": None}):       # revw 881722: a start echo carries a whole generation
            self.reply = lambda rid, gen=gen: (200, {"receipt": {"id": rid}, "outcome": "started", "seat": "engi", "op": "start", **gen}, rid)
            with self.subTest(start_generation=gen), self.assertRaises(mcp.ToolError):
                self.seat_form(seat="engi", op="start", receipt_id=RID)
        for wrong in ({"outcome": "started", "seat": "engi", "op": "stop", "generation": 3}, {"outcome": "stopping", "seat": "other", "op": "stop", "generation": 3},
                      {"outcome": "stopping", "seat": "engi", "op": "stop", "generation": 4}):
            self.reply = lambda rid, wrong=wrong: (200, {"receipt": {"id": rid}, **wrong}, rid)
            with self.subTest(wrong=wrong), self.assertRaises(mcp.ToolError):
                self.seat_form(seat="engi", op="stop", generation=3, receipt_id=RID)

    def test_room_seat_seat_form_is_refused_by_name_before_any_call(self):
        self.fake.reset_mock()
        for args in ({"seat": "engi"}, {"op": "start"}, {"seat": "engi", "op": "restart"}, {"seat": "", "op": "start"},
                     {"seat": "engi", "op": "start", "role": "OC"}, {"seat": "engi", "op": "start", "vendor": "codex"},
                     {"seat": "engi", "op": "start", "generation": 1}, {"seat": "engi", "op": "stop"},
                     {"seat": "engi", "op": "stop", "generation": True}, {"seat": "engi", "op": "recover", "generation": 1},
                     {"seat": "engi", "op": "start", "resume": "yes"}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.seat_form(**args)
        self.fake.assert_not_called()

    def test_room_seat_refuses_a_bad_vendor_or_models_before_any_call(self):
        self.fake.reset_mock()
        for args in ({"vendor": "gpt"}, {"models": {"codex": "x"}}, {"vendor": "codex", "models": {"claude": "x"}},
                     {"vendor": "codex", "models": {"codex": 5}}, {"vendor": "codex", "models": "x"}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.use("room_seat", **args)
        self.fake.assert_not_called()

    def test_room_stop_oc_sends_the_fixed_endpoint_and_only_the_generation_and_keeps_the_outcome_word(self):
        out = self.use("room_stop_oc", receipt_id=RID)
        [call] = self.fake.call_args_list
        self.assertEqual((call.args[1], call.args[2], call.kwargs["receipt_id"]), ("stop_oc", {"generation": 3}, RID))
        self.assertEqual((out["receipt_id"], out["answer"]["outcome"]), (RID, "stopping"))
        self.assertEqual({k: self.summaries()[-1]["meta"][k] for k in ("kind", "outcome")}, {"kind": "stop_oc", "outcome": "stopping"})

    def test_room_stop_oc_refuses_a_generation_that_is_not_a_whole_number_before_any_call(self):
        for generation in (True, "3", None, 3.5):
            with self.subTest(generation=generation), self.assertRaisesRegex(mcp.ToolError, "generation is a whole number"):
                self.use("room_stop_oc", generation=generation)
        self.fake.assert_not_called()

    def test_a_stop_answer_is_a_success_only_in_the_pinned_shapes(self):
        """revw 797271/797488: stopping is always the named generation; abandoned is a whole number iff the outcome says so, and is not
        required to equal it (a current occupant at g plus a flight at g+1)."""
        ok = {"stopping": ({"outcome": "stopping", "stopping": 3, "abandoned": None}, "stopping"),
              "flight only": ({"outcome": "abandoned", "stopping": 3, "abandoned": 3}, "abandoned"),
              "occupant and flight": ({"outcome": "abandoned", "stopping": 3, "abandoned": 4}, "abandoned")}
        for label, (shape, word) in ok.items():
            self.reply = lambda rid, s=shape: (200, {"receipt": {"id": rid}, "seat": "oc", "generation": 3, **s}, rid)
            with self.subTest(label=label):
                self.assertEqual(self.use("room_stop_oc")["answer"]["outcome"], word)
        bad = [{"outcome": "stopping", "stopping": 4, "abandoned": None}, {"outcome": "stopping", "stopping": 3, "abandoned": 4},
               {"outcome": "abandoned", "stopping": 3, "abandoned": None}, {"outcome": "abandoned", "stopping": 3, "abandoned": True},
               {"outcome": "done", "stopping": 3, "abandoned": None}, {"outcome": "stopping", "stopping": 3}]
        for shape in bad:
            self.reply = lambda rid, s=shape: (200, {"receipt": {"id": rid}, "seat": "oc", "generation": 3, **s}, rid)
            with self.subTest(shape=shape), self.assertRaisesRegex(mcp.ToolError, "without the expected receipt echo"):
                self.use("room_stop_oc")
        self.reply = lambda rid: (200, {"receipt": {"id": rid}, "seat": "oc", "generation": 9, "outcome": "stopping", "stopping": 3, "abandoned": None}, rid)
        with self.assertRaisesRegex(mcp.ToolError, "without the expected receipt echo"):
            self.use("room_stop_oc")

    def test_the_overrule_tools_send_the_fixed_endpoints_and_exactly_the_checked_body(self):
        pre = self.use("room_overrule_preview", receipt_id=RID)
        out = self.use("room_overrule", receipt_id=RID)
        pre_call, call = self.fake.call_args_list
        self.assertEqual((pre_call.args[1], pre_call.args[2]), ("overrule_preview", {"approval": "room:9"}))
        self.assertEqual((call.args[1], call.args[2]), ("overrule", {"approval": "room:9", "call_sha256": self.SHA, "finding": "a false deny of a read"}))
        self.assertEqual((pre["answer"]["chair"], out["answer"]["outcome"], out["answer"]["by"]), ("eng", "issued", "steward"))
        self.assertEqual([self.summaries()[i]["meta"]["outcome"] for i in (0, 1)], ["read", "issued"])      # a preview is a read, an issue keeps its word

    def test_the_overrule_tools_refuse_bad_arguments_before_any_call(self):
        for name, over, said in (("room_overrule_preview", {"approval": ""}, "approval is"), ("room_overrule_preview", {"approval": 7}, "approval is"),
                                 ("room_overrule", {"approval": None}, "approval is"), ("room_overrule", {"call_sha256": "xyz"}, "64-hex"),
                                 ("room_overrule", {"call_sha256": "AB" * 32}, "64-hex"), ("room_overrule", {"finding": " "}, "finding is"),
                                 ("room_overrule", {"finding": 3}, "finding is")):
            with self.subTest(name=name, over=over), self.assertRaisesRegex(mcp.ToolError, said):
                self.use(name, **over)
        self.fake.assert_not_called()

    def test_an_overrule_answer_is_a_success_only_with_the_named_call_and_the_pinned_fields(self):
        good = {"outcome": "issued", "approval": "room:9", "call_sha256": self.SHA, "chair": "eng", "mode": "retry", "state": "issued",
                "by": "steward", "id": "room:77"}
        for key, value in (("approval", "room:8"), ("call_sha256", "cd" * 32), ("chair", ""), ("mode", "held"), ("state", "consumed"),
                           ("by", "jake"), ("id", "77"), ("outcome", "refused")):
            self.reply = lambda rid, k=key, v=value: (200, {"receipt": {"id": rid}, **good, k: v}, rid)
            with self.subTest(key=key), self.assertRaisesRegex(mcp.ToolError, "without the expected receipt echo.*do not rerun"):
                self.use("room_overrule")
        self.reply = lambda rid: (200, {"receipt": {"id": "f" * 32}, **good}, rid)
        with self.assertRaisesRegex(mcp.ToolError, "without the expected receipt echo"):
            self.use("room_overrule")

    def test_a_preview_answer_is_a_success_only_with_the_named_approval_and_an_open_deny(self):
        good = {"approval": "room:9", "call_sha256": self.SHA, "chair": "eng", "mode": "retry", "state": "denied", "available": True, "call": {}}
        for key, value in (("approval", "room:8"), ("state", "pending"), ("available", False), ("call", "x"), ("mode", "held"), ("chair", None)):
            self.reply = lambda rid, k=key, v=value: (200, {"receipt": {"id": rid}, **good, k: v}, rid)
            with self.subTest(key=key), self.assertRaisesRegex(mcp.ToolError, "without the expected receipt echo"):
                self.use("room_overrule_preview")

    def test_room_seat_refuses_a_role_outside_the_whitelist_before_any_call(self):
        for role in ("ENG", "REV", "oc", "", None, 5):
            with self.subTest(role=role), self.assertRaisesRegex(mcp.ToolError, "role is one of"):
                self.use("room_seat", role=role)
        self.fake.assert_not_called()

    def test_a_replayed_seat_outcome_keeps_its_own_word(self):
        shapes = {"released, not started": {"seat": "oc", "how": "fresh", "reason": "no slot"}, "started": {"seat": "oc"},
                  "recovered": {"seat": "oc", "how": "resume"}, "added, not started": {"seat": "vali", "reason": "no slot"},
                  "unknown": {"reason": "this receipt's result was recorded but cannot be read; nothing was re-run"}}
        for outcome, rest in shapes.items():
            self.reply = lambda rid, o=outcome, r=rest: (200, {"receipt": {"id": rid}, "repeat": True, "outcome": o, **r}, rid)
            self.assertEqual(self.use("room_seat")["answer"]["outcome"], outcome)
            self.assertEqual(self.summaries()[-1]["meta"]["outcome"], outcome)

    def test_each_call_leaves_one_summary_with_no_filter_or_body_and_names_a_target_log_miss(self):
        self.use("room_read", params={"q": "secret-ish"})
        self.logged = False
        self.use("room_read", params={"q": "secret-ish"})
        self.use("room_say", body="a long private message")
        recs = self.summaries()
        self.assertEqual([r["meta"]["kind"] for r in recs], ["read:roster", "read:roster", "say"])
        self.assertEqual([r["meta"]["outcome"] for r in recs], ["served", "served; the room could not log it", "ok"])
        for r in recs:
            self.assertNotIn("secret-ish", json.dumps(r))
            self.assertNotIn("private message", json.dumps(r))

    def test_a_refused_call_is_a_named_tool_error_that_keeps_the_receipt_id(self):
        self.reply = lambda rid: (409, {"error": "refused", "detail": "this receipt id was used for a different action"}, rid)
        with self.assertRaisesRegex(mcp.ToolError, f"answered 409: this receipt id.*receipt_id {RID}"):
            self.use("room_say", receipt_id=RID)
        [rec] = self.summaries()
        self.assertEqual((rec["meta"]["receipt_id"], rec["meta"]["outcome"]), (RID, "answered 409"))

    def test_a_cut_reply_names_the_minted_id_and_leaves_a_summary_so_a_say_can_be_reconciled(self):
        for given in (None, RID):
            with mock.patch.object(link, "call", side_effect=link.StewardLinkError("unreachable", "room alpha did not answer")) as call, \
                    self.assertRaises(mcp.ToolError) as caught:
                self.use("room_say", **({"receipt_id": given} if given else {}))
            sent = call.call_args.kwargs["receipt_id"]                       # minted before the call and passed explicitly
            self.assertRegex(sent, r"[0-9a-f]{32}")
            self.assertEqual(sent, given or sent)
            self.assertIn(f"receipt_id {sent}", str(caught.exception))
            self.assertIn("never replayed automatically", str(caught.exception))
            meta = self.summaries()[-1]["meta"]
            self.assertEqual({k: meta[k] for k in ("room", "kind", "receipt_id", "outcome")},
                             {"room": "alpha", "kind": "say", "receipt_id": sent, "outcome": "failed: unreachable"})
            self.assertNotIn("hello", json.dumps(self.summaries()[-1]))

    def test_a_200_without_the_endpoints_receipt_echo_is_unknown_never_a_success(self):
        bad = {"room_brief": [None, {}, {"receipt": {}}, {"receipt": {"id": "f" * 32, "logged": True}, "data": {}},
                              {"receipt": {"id": "ID", "logged": "yes"}, "data": {}}, {"receipt": {"id": "ID", "logged": True}}],
               "room_say": [{}, {"receipt": {"id": "f" * 32}, "outcome": "ok", "detail": "x"}, {"receipt": {"id": "ID"}, "outcome": "done", "detail": "x"},
                            {"receipt": {"id": "ID"}, "outcome": "ok"}],
               "room_seat": [{}, {"receipt": {"id": "f" * 32}, "outcome": "recovered", "seat": "oc", "how": "resume"},
                             {"receipt": {"id": "ID"}, "outcome": "done", "seat": "oc"}, {"receipt": {"id": "ID"}},
                             # a matching receipt with no usable seat result (§0.4): every one of these must stay unknown, never a success
                             {"receipt": {"id": "ID"}, "outcome": "recovered"},
                             {"receipt": {"id": "ID"}, "outcome": "recovered", "seat": "oc"},
                             {"receipt": {"id": "ID"}, "outcome": "recovered", "seat": "oc", "how": "sideways"},
                             {"receipt": {"id": "ID"}, "outcome": "released, not started", "seat": "oc"},
                             {"receipt": {"id": "ID"}, "outcome": "started"}, {"receipt": {"id": "ID"}, "outcome": "seated", "seat": ""},
                             {"receipt": {"id": "ID"}, "outcome": "added, not started", "seat": 5},
                             {"receipt": {"id": "ID"}, "outcome": "unknown"}, {"receipt": {"id": "ID"}, "outcome": "refused", "seat": "oc"}]}
        for name, answers in bad.items():
            for answer in answers:
                with self.subTest(name=name, answer=answer):
                    self.reply = lambda rid, a=answer: (200, json.loads(json.dumps(a).replace('"ID"', json.dumps(rid))) if a is not None else None, rid)
                    with self.assertRaisesRegex(mcp.ToolError, "without the expected receipt echo.*receipt_id [0-9a-f]{32}"):
                        self.use(name)
                    self.assertEqual(self.summaries()[-1]["meta"]["outcome"], "unverified reply")
        self.assertNotIn("served", [r["meta"]["outcome"] for r in self.summaries()])

    def test_a_replayed_or_refused_say_keeps_its_own_outcome_word(self):
        for outcome in ("refused", "unknown"):
            self.reply = lambda rid, o=outcome: (200, {"receipt": {"id": rid}, "replayed": True, "outcome": o, "detail": "from the first attempt"}, rid)
            self.assertEqual(self.use("room_say")["answer"]["outcome"], outcome)
            self.assertEqual(self.summaries()[-1]["meta"]["outcome"], outcome)

    def test_a_transport_failure_before_any_send_is_a_named_tool_error(self):
        with mock.patch.object(link, "call", side_effect=link.StewardLinkError("not-enrolled", "room alpha is not enrolled")), \
                self.assertRaisesRegex(mcp.ToolError, "not-enrolled"):
            self.use("room_brief")

    def test_rooms_serves_every_registered_row_and_counts_them(self):
        rows = [{"id": "alpha", "state": "up", "linked": True}, {"id": "beta", "state": "not-listening", "linked": False},
                {"id": "gamma", "state": "error", "linked": False},
                {"id": "delta", "state": "stopped", "linked": True, "stopped": True, "stopped_why": "six checks hold"},
                {"id": "epsilon", "state": "unknown", "linked": False, "stopped": False, "stopped_why": "census incomplete"}]
        with mock.patch.object(link, "room_rows", return_value=rows) as room_rows:
            self.assertEqual(self.use("rooms"), {"rooms": rows, "listed": 5, "linked": 2, "up": 1})
        room_rows.assert_called_once_with(config.STATE, mock.ANY)
        self.assertIsInstance(room_rows.call_args.args[1], link.Links)       # linked is the paired readback, never file presence

    def test_an_unreadable_registry_is_an_error_not_an_empty_list(self):
        with mock.patch.object(link, "room_rows", side_effect=link.StewardLinkError("registry", "the room registry will not read: x")), \
                self.assertRaisesRegex(mcp.ToolError, "rooms: registry"):
            self.use("rooms")

    # ---- G79 Phase B: rooms census=true, synthetic reads only ----------------------------------------------------------
    BOOT, REF = "22dbbbf1c80c", "a" * 40

    def census_rows(self, *ids, **over):
        return [dict({"id": i, "state": "up", "linked": True, "boot_id": self.BOOT, "code_ref": self.REF}, **over) for i in ids]

    ROOMS = "C:\\rooms" if os.name == "nt" else os.path.realpath("/tmp/rooms")      # a drive path is not absolute on POSIX

    def roots_answer(self, room, receipt, **over):
        home = os.path.join(self.ROOMS, room)
        roots = dict({"room_id": room, "boot_id": self.BOOT, "code_ref": self.REF, "home": home,
                      "chairs": os.path.join(home, "chairs"), "state": os.path.join(home, "state")}, **over)
        return 200, {"receipt": {"id": receipt, "logged": True}, "data": {"roots": roots}}, receipt

    def census(self, entries, rows, call):
        """Run rooms census=true with the registry, the rows and every state read injected; -> (result, the room ids asked)."""
        asked = []

        def fake(room, endpoint, body=None, receipt_id=None, **kw):
            asked.append((room, endpoint, body))
            return call(room, receipt_id)

        self.fake.side_effect = fake
        with mock.patch.object(registry, "load", return_value=entries), mock.patch.object(link, "room_rows", return_value=rows):
            return self.use("rooms", census=True), asked

    def test_census_counts_n_of_m_from_each_up_linked_rooms_own_state_read(self):
        entries = {n: {"id": n, "room_home": os.path.join(self.ROOMS, n)} for n in ("alpha", "beta", "gamma")}
        out, asked = self.census(entries, self.census_rows("alpha", "beta", "gamma"), lambda room, rid: self.roots_answer(room, rid))
        self.assertEqual((out["census"]["total"], out["census"]["match"], out["census"]["unknown"]), (3, 3, 0))
        self.assertEqual(sorted(asked), [("alpha", "state", None), ("beta", "state", None), ("gamma", "state", None)])
        self.assertNotIn(self.ROOMS, json.dumps(out["census"]))              # a verdict never echoes a path

    def test_a_failed_refused_unverified_or_unasked_room_is_unknown_and_still_counted(self):
        entries = {n: {"id": n, "room_home": os.path.join(self.ROOMS, n)} for n in ("alpha", "beta", "gamma", "delta", "epsilon")}
        rows = (self.census_rows("alpha") + self.census_rows("beta") + self.census_rows("gamma") + self.census_rows("delta")
                + self.census_rows("epsilon", state="stopped"))

        def call(room, rid):
            if room == "beta":
                raise link.StewardLinkError("timeout", "no answer")
            if room == "gamma":
                return 503, {"detail": "busy"}, rid
            if room == "delta":
                return self.roots_answer(room, "f" * 32)                        # a 200 that does not echo OUR receipt
            return self.roots_answer(room, rid)

        out, asked = self.census(entries, rows, call)
        self.assertEqual((out["census"]["total"], out["census"]["match"], out["census"]["unknown"]), (5, 1, 4))
        self.assertEqual(sorted(room for room, _, _ in asked), ["alpha", "beta", "delta", "gamma"])    # the stopped one is not asked
        self.assertEqual({r["id"]: r["verdict"] for r in out["census"]["rooms"]},
                         {"alpha": "MATCH", "beta": "UNKNOWN", "gamma": "UNKNOWN", "delta": "UNKNOWN", "epsilon": "UNKNOWN"})

    def test_census_asks_only_registered_rooms_and_takes_no_room_argument(self):
        entries = {"alpha": {"id": "alpha", "room_home": os.path.join(self.ROOMS, "alpha")}}
        out, asked = self.census(entries, self.census_rows("alpha", "ghost"), lambda room, rid: self.roots_answer(room, rid))
        self.assertEqual([room for room, _, _ in asked], ["alpha"])
        self.assertEqual(out["census"]["total"], 1)
        with self.assertRaisesRegex(mcp.ToolError, "room"):
            self.use("rooms", census=True, room="ghost")

    def test_census_refuses_an_unreadable_or_empty_registry_and_empty_or_malformed_rows_by_name(self):
        for name, entries, rows, pattern in (("empty registry", {}, self.census_rows("alpha"), "nothing to count"),
                                             ("bad entry", {"alpha": "x"}, self.census_rows("alpha"), "malformed row"),
                                             ("no rows", {"alpha": {}}, [], "rows are empty or malformed"),
                                             ("bad row", {"alpha": {}}, [{"state": "up"}], "rows are empty or malformed"),
                                             ("no id", {"alpha": {}}, [{"state": "up", "linked": True}], "rows are empty or malformed"),
                                             ("no linked", {"alpha": {}}, [{"id": "alpha", "state": "up"}], "rows are empty or malformed")):
            with self.subTest(name), mock.patch.object(registry, "load", return_value=entries), \
                    mock.patch.object(link, "room_rows", return_value=rows), self.assertRaisesRegex(mcp.ToolError, pattern):
                self.use("rooms", census=True)
        with mock.patch.object(registry, "load", side_effect=registry.RegistryError("bad")), \
                mock.patch.object(link, "room_rows", return_value=self.census_rows("alpha")), \
                self.assertRaisesRegex(mcp.ToolError, "will not read"):
            self.use("rooms", census=True)
        with self.assertRaisesRegex(mcp.ToolError, "census is true or false"), mock.patch.object(link, "room_rows", return_value=[]):
            self.use("rooms", census="yes")

    def test_rooms_without_census_reads_nothing_else(self):
        with mock.patch.object(link, "room_rows", return_value=self.census_rows("alpha")):
            out = self.use("rooms")
        self.assertNotIn("census", out)
        self.fake.assert_not_called()

    def test_an_unknown_argument_is_refused_by_name(self):
        with self.assertRaises(mcp.ToolError):
            self.use("room_brief", path="/api/state")
        self.fake.assert_not_called()


if __name__ == "__main__":
    unittest.main()
