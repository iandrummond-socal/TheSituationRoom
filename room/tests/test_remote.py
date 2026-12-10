"""P20-1 (orch#297): the phone page's own door. A temp root and a real socket on port 0; no live state is touched.

    python -m unittest room.tests.test_remote

The boundary under test is the SOCKET: the remote handler has four routes, and every other path or method is refused whatever Host
or forwarding header arrives, and no cockpit token or page can come out of it (REV room:1121477, 1122020).
"""
import http.client
import json
import pathlib
import socket
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import config, db, jsonstore, mcp, remote, roomconfig, server
from room.seating import Seating
from room.store import Store

ARC = "T_arc"
COCKPIT_TOKEN = "cockpit-token-never-leaves"
CHAIRS = ("c1", "c2")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        for name, value in (("STATE", self.dir / "state"), ("WEB_DIR", pathlib.Path(__file__).resolve().parents[2] / "web")):
            p = mock.patch.object(config, name, value)
            p.start()
            self.addCleanup(p.stop)
        jsonstore._cache.clear()
        cfg = types.SimpleNamespace(holders=lambda role, arc=None: ("c1",))
        p = mock.patch.object(roomconfig, "current", return_value=cfg)
        p.start()
        self.addCleanup(p.stop)


class Store_(Base):
    def test_a_bearer_is_shown_once_and_only_its_sha256_is_kept(self):
        out = remote.Devices().add("myphone")
        raw = remote.devices_path().read_text(encoding="utf-8")
        self.assertNotIn(out["token"], raw)
        self.assertIn(remote._digest(out["token"]), raw)
        self.assertEqual(remote.Devices().verify(out["token"]), "myphone")
        self.assertEqual([r["name"] for r in remote.Devices().rows()], ["myphone"])
        self.assertNotIn("sha256", remote.Devices().rows()[0], "the list never carries the digest")

    def test_a_wrong_empty_or_revoked_bearer_verifies_nothing(self):
        d = remote.Devices()
        out = d.add("myphone")
        for bad in ("", "x", out["token"] + "x", out["token"][:-1]):
            self.assertIsNone(d.verify(bad))
        d.revoke("myphone")
        self.assertIsNone(d.verify(out["token"]))
        self.assertEqual(d.rows(), [])

    def test_names_are_checked_by_name_and_bounded(self):
        d = remote.Devices()
        for bad in ("A", "1ab", "a", "x" * 17, "a b", "", None, 7):
            with self.subTest(bad=bad), self.assertRaises(remote.RemoteError) as cm:
                d.add(bad)
            self.assertEqual(cm.exception.status, 400)
        d.add("one")
        with self.assertRaises(remote.RemoteError) as cm:
            d.add("one")
        self.assertEqual(cm.exception.status, 409)
        for i in range(remote.DEVICES_MAX - 1):
            d.add(f"dev{i}")
        with self.assertRaises(remote.RemoteError) as cm:
            d.add("onemore")
        self.assertIn("at most", cm.exception.detail)
        with self.assertRaises(remote.RemoteError) as cm:
            d.revoke("nobody")
        self.assertEqual(cm.exception.status, 404)


class Port(Base):
    def write(self, text):
        remote._dir().mkdir(parents=True, exist_ok=True)
        remote.port_path().write_text(text, encoding="utf-8")

    def test_absent_means_off_and_a_good_file_names_the_port(self):
        self.assertIsNone(remote.load_port())
        self.write('{"port": 8791}')
        self.assertEqual(remote.load_port(), 8791)

    def test_a_wrong_file_is_refused_by_name(self):
        for text in ("{", "[]", '{"port": "8791"}', '{"port": true}', '{"port": 80}', '{"port": 70000}', '{"port": 8791, "host": "0.0.0.0"}',
                     json.dumps({"port": config.PORT})):
            with self.subTest(text=text):
                self.write(text)
                with self.assertRaises(ValueError) as cm:
                    remote.load_port()
                self.assertIn("port.json", str(cm.exception))

    def test_valid_port_is_a_real_int_in_range_that_is_not_the_cockpits(self):
        for good in (1024, 8805, 65535):
            self.assertTrue(remote.valid_port(good), good)
        for bad in (True, False, None, "8805", 8805.0, 1023, 65536, 0, -1, config.PORT):
            self.assertFalse(remote.valid_port(bad), repr(bad))

    def test_save_writes_exactly_the_one_key_clear_removes_it_and_both_read_back(self):
        self.assertEqual(remote.save_port(8805), 8805)
        self.assertEqual(json.loads(remote.port_path().read_text(encoding="utf-8")), {"port": 8805})
        self.assertEqual(remote.load_port(), 8805)
        self.assertEqual(remote.save_port(8806), 8806)
        self.assertIsNone(remote.save_port(None))
        self.assertFalse(remote.port_path().exists())
        self.assertIsNone(remote.save_port(None), "clearing an absent setting is not an error")

    def test_save_repairs_a_wrong_file_and_clear_removes_one(self):
        self.write("{")
        self.assertEqual(remote.save_port(8805), 8805)
        self.write("{")
        self.assertIsNone(remote.save_port(None))

    def test_a_bad_port_is_refused_by_name_and_the_old_setting_is_kept(self):
        remote.save_port(8805)
        for bad in (True, "8805", 80, 70000, config.PORT, 1.5, [], {}):
            with self.subTest(bad=bad), self.assertRaises(remote.RemoteError) as cm:
                remote.save_port(bad)
            self.assertEqual(cm.exception.status, 400)
            self.assertEqual(remote.load_port(), 8805)

    def test_a_write_failure_raises_and_a_readback_mismatch_is_a_named_500(self):
        remote.save_port(8805)
        with mock.patch.object(jsonstore, "write_atomic", side_effect=OSError("disk full")), self.assertRaises(OSError):
            remote.save_port(8806)
        self.assertEqual(remote.load_port(), 8805, "the old setting survives a failed write")
        with mock.patch.object(remote, "load_port", return_value=9999), self.assertRaises(remote.RemoteError) as cm:
            remote.save_port(8806)
        self.assertEqual(cm.exception.status, 500)
        self.assertIn("reads back", cm.exception.detail)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Listener(Base):
    def setUp(self):
        super().setUp()
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)
        self.seating = Seating(self.dir / "seating.json", chairs=CHAIRS, arc=ARC)
        self.devices = remote.Devices()
        self.token = self.devices.add("myphone")["token"]
        self.srv = remote.RemoteServer(0, self.store, self.room, self.seating, self.devices)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]

    def call(self, method, path, body=None, bearer="ok", headers=None):
        h = {} if headers is None else dict(headers)
        if bearer == "ok":
            h["Authorization"] = "Bearer " + self.token
        elif bearer:
            h["Authorization"] = bearer
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        if data is not None:
            h["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=data, headers=h)
            r = conn.getresponse()
            raw = r.read()
            return r.status, raw, r
        finally:
            conn.close()

    def j(self, *a, **k):
        status, raw, _ = self.call(*a, **k)
        return status, json.loads(raw)

    # ---- the boundary -----------------------------------------------------------------------------------------------
    def test_only_four_routes_exist_whatever_the_host_or_headers_say(self):
        self.assertEqual(sorted(remote.ROUTES), ["/api/remote/conversation", "/api/remote/say", "/api/remote/state", "/remote"])
        spoof = {"Host": f"127.0.0.1:{config.PORT}", "X-Forwarded-For": "203.0.113.9", "CF-Connecting-IP": "203.0.113.9", "Origin": f"http://127.0.0.1:{config.PORT}",
                 "X-Room-Token": COCKPIT_TOKEN}
        cockpit = ["/", "/index.html", "/web/index.html", "/web/room.js", "/events", "/api/state", "/api/conversation?arc=a&seat=OC", "/api/stream", "/mcp", "/api/say",
                   "/api/chair/screen", "/api/guests", "/api/remote", "/api/identity", "/api/keys", "/api/mode", "/favicon.ico", "/remote/", "/remote/x",
                   "/api/remote/devices", "/api/remote/state/x"]
        for path in cockpit:
            for method in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
                with self.subTest(path=path, method=method):
                    status, raw, _ = self.call(method, path, b"{}" if method in ("POST", "PUT", "PATCH") else None, headers=spoof)
                    self.assertEqual(status, 404, (status, raw[:200]))
                    self.assertNotIn(COCKPIT_TOKEN.encode(), raw)
                    self.assertNotIn(b"room-token", raw)

    def test_the_share_family_needs_no_bearer_takes_get_and_head_only_and_gets_the_path_without_its_query(self):
        self.assertEqual(self.call("GET", "/share/abc", bearer=None)[0], 404)                  # no Code Map: nothing is there
        asked = []
        self.srv.shares = types.SimpleNamespace(
            serve=lambda path: asked.append(path) or (200, "text/plain", b"frozen", {"Referrer-Policy": "no-referrer"}))
        status, raw, r = self.call("GET", "/share/abc?x=1", bearer=None)
        self.assertEqual((status, raw, r.getheader("Referrer-Policy"), r.getheader("Cache-Control")), (200, b"frozen", "no-referrer", "no-store"))
        self.assertEqual(self.call("HEAD", "/share/abc", bearer=None)[:2], (200, b""))
        self.assertEqual(self.call("POST", "/share/abc", b"{}")[0], 405)
        self.assertEqual(asked, ["/share/abc", "/share/abc"])

    def test_a_stalled_partial_request_is_dropped_by_the_server(self):
        self.assertTrue(0 < remote.RemoteHandler.timeout <= 60, "the handler has a bounded socket timeout")
        with mock.patch.object(remote.RemoteHandler, "timeout", 0.3), socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(b"GET /api/remote/sta")          # half a request line, then silence
            self.assertEqual(s.recv(1), b"", "the server closed the idle connection")

    def test_each_route_takes_its_one_method_only(self):
        for method, path in (("POST", "/remote"), ("PUT", "/remote"), ("HEAD", "/remote"), ("POST", "/api/remote/state"), ("DELETE", "/api/remote/state"),
                             ("POST", "/api/remote/conversation"), ("GET", "/api/remote/say"), ("PUT", "/api/remote/say"), ("OPTIONS", "/api/remote/say")):
            with self.subTest(method=method, path=path):
                status, _, r = self.call(method, path, b"{}" if method in ("POST", "PUT") else None)
                self.assertEqual(status, 405)

    def test_the_page_opens_with_no_bearer_and_carries_no_token_or_data(self):
        status, raw, r = self.call("GET", "/remote", bearer=None)
        self.assertEqual(status, 200)
        self.assertTrue(r.getheader("Content-Type").startswith("text/html"))
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        text = raw.decode("utf-8")
        self.assertNotIn("room-token", text)
        self.assertNotIn(self.token, text)
        self.assertEqual(self.call("GET", "/remote?x=1", bearer=None)[0], 400)

    def test_data_and_say_refuse_a_missing_wrong_malformed_or_revoked_bearer(self):
        calls = (("GET", "/api/remote/state", None), ("GET", "/api/remote/conversation", None), ("POST", "/api/remote/say", {"chair": "c1", "body": "hi"}))
        for bearer in (None, "Bearer nope", "Basic " + self.token, self.token, "Bearer", "Bearer "):
            for method, path, body in calls:
                with self.subTest(bearer=bearer, path=path):
                    status, out = self.j(method, path, body, bearer=bearer)
                    self.assertEqual(status, 401, out)
        self.devices.revoke("myphone")
        for method, path, body in calls:
            with self.subTest(revoked=path):
                self.assertEqual(self.j(method, path, body)[0], 401)
        self.assertEqual([e for e in self.log.since(0) if e.get("from") == "jake"], [], "nothing was recorded by a refused say")

    # ---- the data ---------------------------------------------------------------------------------------------------
    def test_state_is_the_trimmed_roster_and_the_configured_chairs(self):
        self.store.roster = [{"chair": "c1", "origin": "room", "role": "OC", "vendor": "claude", "model": "m", "state": "idle", "arc": ARC,
                              "cwd": "C:/secret/path", "session_id": "abc", "context": {"pct": 9}},
                             {"origin": "relay", "chair": None, "state": "busy"}]
        status, out = self.j("GET", "/api/remote/state")
        self.assertEqual(status, 200, out)
        self.assertEqual(out["roster"], [{"chair": "c1", "role": "OC", "vendor": "claude", "model": "m", "state": "idle", "arc": ARC}])
        self.assertEqual((out["default_chair"], out["chairs"], out["arc"]), ("c1", list(CHAIRS), ARC))
        self.assertNotIn(b"secret", self.call("GET", "/api/remote/state")[1])
        self.assertEqual(self.j("GET", "/api/remote/state?x=1")[0], 400)

    def test_say_reaches_one_chair_and_the_echo_is_the_recorded_event(self):
        status, out = self.j("POST", "/api/remote/say", {"chair": "c2", "body": "  from the phone  "})
        self.assertEqual(status, 200, out)
        self.assertEqual((out["to"], out["kind"]), (["c2"], "say"))
        ev = next(e for e in self.log.since(0) if e["id"] == out["id"])
        self.assertEqual((ev["from"], ev["to"], ev["kind"], ev["body"], ev["arc"]), ("jake", ["c2"], "say", "from the phone", ARC))
        self.assertEqual(ev["meta"], {"via": "remote", "device": "myphone"})
        with self.store.lock:
            live = self.store.events[out["id"]]
        self.assertEqual((live["from"], live["to"], live["body"]), ("jake", ["c2"], "from the phone"), "the live stream has it too")

    def test_say_refuses_what_it_does_not_handle_by_name(self):
        cases = (({"chair": "c1", "body": "x", "kind": "order"}, 400, "exactly"), ({"chair": "c1", "body": "x", "attachments": []}, 400, "exactly"),
                 ({"chair": "c1", "body": "x", "arc": "other"}, 400, "exactly"), ({"chair": "c1"}, 400, "exactly"), ({"body": "x"}, 400, "exactly"),
                 ({"chair": "huddle", "body": "x"}, 400, "not a room chair"), ({"chair": "nobody", "body": "x"}, 400, "not a room chair"),
                 ({"chair": ["c1"], "body": "x"}, 400, "not a room chair"), ({"chair": "c1", "body": "   "}, 400, "empty"),
                 ({"chair": "c1", "body": 5}, 400, "empty"), ({"chair": "c1", "body": "x" * (config.JAKE_BODY_CAP + 1)}, 413, "JAKE_BODY_CAP"))
        for body, want, word in cases:
            with self.subTest(body=str(body)[:60]):
                status, out = self.j("POST", "/api/remote/say", body)
                self.assertEqual(status, want, out)
                self.assertIn(word, out["detail"])
        for raw, want in ((b"", 400), (b"[]", 400), (b"{not json", 400)):
            with self.subTest(raw=raw):
                self.assertEqual(self.j("POST", "/api/remote/say", raw)[0], want)
        self.assertEqual([e for e in self.log.since(0) if e.get("from") == "jake"], [], "no refusal recorded anything")

    def test_conversation_pages_one_chairs_thread_and_trims_events(self):
        self.j("POST", "/api/remote/say", {"chair": "c1", "body": "one"})
        db.record(self.log, self.store, frm="c1", to=["jake"], kind="say", body="reply", arc=ARC, meta={"secret": "x"})
        db.record(self.log, self.store, frm="c2", to=["jake"], kind="say", body="other chair", arc=ARC)
        status, out = self.j("GET", "/api/remote/conversation?chair=c1&limit=1")
        self.assertEqual(status, 200, out)
        self.assertEqual([e["body"] for e in out["events"]], ["reply"])
        self.assertEqual(set(out["events"][0]), set(remote.EVENT_KEYS))
        self.assertTrue(out["more"])
        status, older = self.j("GET", f"/api/remote/conversation?chair=c1&before={out['older_before']}")
        self.assertEqual([e["body"] for e in older["events"]], ["one"])
        self.assertEqual(self.j("GET", "/api/remote/conversation")[1]["chair"], "c1", "the one OC is the default")

    def test_conversation_refuses_what_it_does_not_take_by_name(self):
        for q, word in (("?chair=c1&arc=x", "not ['arc']"), ("?chair=nobody", "not a room chair"), ("?chair=c1&limit=0", "limit"),
                        ("?chair=c1&limit=51", "limit"), ("?chair=c1&limit=x", "limit"), ("?chair=c1&before=", "blank"),
                        ("?chair=c1&before=room:999999", "not one of"), ("?chair=c1&chair=c2", "once")):
            with self.subTest(q=q):
                status, out = self.j("GET", "/api/remote/conversation" + q)
                self.assertEqual(status, 400, out)
                self.assertIn(word, out["detail"])
        with mock.patch.object(roomconfig, "current", return_value=types.SimpleNamespace(holders=lambda role, arc=None: ("c1", "c2"))):
            self.assertIn("chair is required", self.j("GET", "/api/remote/conversation")[1]["detail"])

    def test_no_response_ever_carries_the_cockpit_token_or_a_device_digest(self):
        self.store.roster = [{"chair": "c1", "origin": "room", "state": "idle"}]
        seen = b""
        for method, path, body in (("GET", "/remote", None), ("GET", "/api/remote/state", None), ("GET", "/api/remote/conversation?chair=c1", None),
                                   ("POST", "/api/remote/say", {"chair": "c1", "body": "hi"}), ("GET", "/nope", None)):
            seen += self.call(method, path, body)[1]
        self.assertNotIn(COCKPIT_TOKEN.encode(), seen)
        self.assertNotIn(remote._digest(self.token).encode(), seen)


class Start(Base):
    def setUp(self):
        super().setUp()
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)
        self.seating = Seating(self.dir / "seating.json", chairs=CHAIRS, arc=ARC)

    def write(self, text):
        remote._dir().mkdir(parents=True, exist_ok=True)
        remote.port_path().write_text(text, encoding="utf-8")

    def test_no_port_file_means_off_and_no_error(self):
        self.assertIsNone(remote.start(self.store, self.room, self.seating))
        self.assertNotIn("remote_listener", self.store.errors)

    def test_a_named_port_binds_loopback_and_close_frees_it(self):
        port = free_port()
        self.write(json.dumps({"port": port}))
        listener = remote.start(self.store, self.room, self.seating)
        self.assertEqual((listener.port, listener.server.server_address[0]), (port, "127.0.0.1"))
        with socket.create_connection(("127.0.0.1", port), timeout=5):
            pass
        listener.close()
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # macOS holds the accepted connection's port in TIME_WAIT
            s.bind(("127.0.0.1", port))          # released

    def test_a_bind_that_fails_is_a_named_error_and_no_other_port_is_tried(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            port = busy.getsockname()[1]
            self.write(json.dumps({"port": port}))
            with mock.patch.object(remote.sys.stderr, "write") as err, \
                    mock.patch.object(remote, "RemoteServer", wraps=remote.RemoteServer) as made:
                self.assertIsNone(remote.start(self.store, self.room, self.seating))
        self.assertRegex(self.store.errors["remote_listener"]["detail"], r"^(OSError|PermissionError): ")      # Windows refuses a busy port as 10013
        self.assertIn("NOT started", "".join(c.args[0] for c in err.call_args_list))
        self.assertEqual([c.args[0] for c in made.call_args_list], [port], "one attempt, on the named port only")

    def test_a_second_server_on_a_taken_port_raises_instead_of_sharing_it(self):
        first = remote.RemoteServer(0, self.store, self.room, self.seating, remote.Devices())
        self.addCleanup(first.server_close)
        with self.assertRaises(OSError):
            second = remote.RemoteServer(first.server_address[1], self.store, self.room, self.seating, remote.Devices())
            second.server_close()

    def test_a_bad_port_file_starts_nothing_and_says_why(self):
        self.write('{"port": 8791, "host": "0.0.0.0"}')
        self.assertIsNone(remote.start(self.store, self.room, self.seating))
        self.assertIn("port.json", self.store.errors["remote_listener"]["detail"])

    def test_the_runtime_closes_the_phones_listener_before_the_cockpits(self):
        from room import runtime
        names = [name for name, _ in runtime.RELEASE]
        self.assertLess(names.index("remote"), names.index("srv"))
        self.assertEqual(dict(runtime.RELEASE)["remote"], "close")

    def test_the_server_has_no_host_argument_to_widen(self):
        self.assertEqual(remote.HOST, "127.0.0.1")
        with mock.patch.object(remote.ThreadingHTTPServer, "__init__", return_value=None) as init:
            remote.RemoteServer(9, None, None, None, None)
        self.assertEqual(init.call_args.args[0], ("127.0.0.1", 9))


class Cockpit(Base):
    """The mint and revoke routes live on the MAIN listener, strict Origin; the main table has no remote read or say."""

    def setUp(self):
        super().setUp()
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)
        seating = Seating(self.dir / "seating.json", chairs=CHAIRS, arc=ARC)
        self.srv = server.make_server(self.store, COCKPIT_TOKEN, port=0, room=self.room, seating=seating)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def call(self, method, path, body=None, token=COCKPIT_TOKEN, origin=True):
        h = {**({"X-Room-Token": token} if token else {}), **({"Origin": self.url} if origin is True else {"Origin": origin} if origin else {})}
        data = None if body is None else json.dumps(body).encode()
        if data is not None:
            h["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        try:
            conn.request(method, path, body=data, headers=h)
            r = conn.getresponse()
            return r.status, json.loads(r.read() or b"{}")
        finally:
            conn.close()

    def test_mint_shows_the_token_once_and_the_file_holds_only_its_digest(self):
        status, out = self.call("POST", "/api/remote", {"op": "add", "name": "myphone"})
        self.assertEqual(status, 200, out)
        self.assertEqual(out["device"]["name"], "myphone")
        self.assertEqual(remote.Devices().verify(out["token"]), "myphone")
        self.assertNotIn(out["token"], remote.devices_path().read_text(encoding="utf-8"))
        status, listed = self.call("GET", "/api/remote")
        self.assertEqual(status, 200, listed)
        self.assertNotIn(out["token"], json.dumps(listed))
        self.assertNotIn("sha256", json.dumps(listed))
        self.assertEqual((listed["port"], listed["listening"], listed["error"]), (None, None, None))
        self.assertEqual([d["name"] for d in listed["devices"]], ["myphone"])

    def test_revoke_echoes_no_device_and_the_bearer_stops_working(self):
        token = self.call("POST", "/api/remote", {"op": "add", "name": "myphone"})[1]["token"]
        status, out = self.call("POST", "/api/remote", {"op": "revoke", "name": "myphone"})
        self.assertEqual((status, out), (200, {"device": None}))
        self.assertIsNone(remote.Devices().verify(token))
        self.assertEqual(self.call("POST", "/api/remote", {"op": "revoke", "name": "myphone"})[0], 404)

    def test_mint_and_revoke_are_strict_and_refuse_every_other_shape_by_name(self):
        body = {"op": "add", "name": "myphone"}
        self.assertEqual(self.call("POST", "/api/remote", body, token=None)[0], 403)
        self.assertEqual(self.call("POST", "/api/remote", body, token="wrong")[0], 403)
        self.assertEqual(self.call("POST", "/api/remote", body, origin=False)[0], 403, "an absent Origin is refused on this route")
        self.assertEqual(self.call("POST", "/api/remote", body, origin="http://evil.example")[0], 403)
        for bad in ({"op": "add"}, {"op": "invite", "name": "x"}, {"op": "add", "name": 5}, {"op": "add", "name": "ok", "port": 1}, {"op": "add", "name": "Bad Name"}):
            with self.subTest(bad=bad):
                status, out = self.call("POST", "/api/remote", bad)
                self.assertEqual(status, 400, out)
        self.assertEqual(remote.Devices().rows(), [], "no refusal minted anything")

    def test_the_door_port_saves_and_clears_and_the_echo_is_what_the_file_reads_back(self):
        status, out = self.call("POST", "/api/remote", {"op": "port", "port": 8805})
        self.assertEqual((status, out), (200, {"port": 8805}))
        self.assertEqual(json.loads(remote.port_path().read_text(encoding="utf-8")), {"port": 8805})
        status, listed = self.call("GET", "/api/remote")
        self.assertEqual((listed["port"], listed["listening"]), (8805, None), "saved, and nothing opened by the write")
        self.assertIsNone(getattr(self.srv, "remote", None), "the write starts no listener")
        status, out = self.call("POST", "/api/remote", {"op": "port", "port": None})
        self.assertEqual((status, out), (200, {"port": None}))
        self.assertFalse(remote.port_path().exists())
        self.assertEqual(self.call("POST", "/api/remote", {"op": "port", "port": None})[1], {"port": None}, "clearing nothing is fine")

    def test_the_door_port_refuses_every_other_shape_by_name_and_keeps_the_old_setting(self):
        self.call("POST", "/api/remote", {"op": "port", "port": 8805})
        for bad in ({"op": "port"}, {"op": "port", "port": True}, {"op": "port", "port": "8805"}, {"op": "port", "port": 80}, {"op": "port", "port": 70000},
                    {"op": "port", "port": config.PORT}, {"op": "port", "port": 8806, "name": "x"}, {"op": "port", "port": 8806, "host": "0.0.0.0"},
                    {"op": "port", "port": 1.5}):
            with self.subTest(bad=bad):
                status, out = self.call("POST", "/api/remote", bad)
                self.assertEqual(status, 400, out)
                self.assertEqual(remote.load_port(), 8805)
        self.assertEqual(remote.Devices().rows(), [], "a port op never touches the bearers")

    def test_the_door_port_is_strict_origin_and_token_only(self):
        body = {"op": "port", "port": 8805}
        self.assertEqual(self.call("POST", "/api/remote", body, token=None)[0], 403)
        self.assertEqual(self.call("POST", "/api/remote", body, token="wrong")[0], 403)
        self.assertEqual(self.call("POST", "/api/remote", body, origin=False)[0], 403)
        self.assertEqual(self.call("POST", "/api/remote", body, origin="http://evil.example")[0], 403)
        self.assertFalse(remote.port_path().exists(), "no refusal wrote anything")

    def test_a_failed_save_or_clear_is_a_visible_500_not_a_success(self):
        self.call("POST", "/api/remote", {"op": "port", "port": 8805})
        with mock.patch.object(jsonstore, "write_atomic", side_effect=OSError("disk full")):
            status, out = self.call("POST", "/api/remote", {"op": "port", "port": 8806})
        self.assertEqual(status, 500, out)
        self.assertIn("not saved", out["detail"])
        self.assertEqual(remote.load_port(), 8805)
        with mock.patch.object(remote, "load_port", return_value=9999):
            status, out = self.call("POST", "/api/remote", {"op": "port", "port": 8806})
        self.assertEqual(status, 500, out)

    def test_the_list_is_a_private_get(self):
        self.assertIn("/api/remote", server.PRIVATE_GET)
        self.assertEqual(self.call("GET", "/api/remote", token=None)[0], 403)

    def test_the_main_listener_has_no_remote_read_or_say_and_only_the_one_management_route(self):
        self.assertEqual(sorted(p for p in server.Handler.POST_ROUTES if "remote" in p), ["/api/remote"])
        self.assertTrue(server.Handler.POST_ROUTES["/api/remote"][1], "strict Origin")
        for path in ("/api/remote/state", "/api/remote/conversation", "/api/remote/say", "/remote"):
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", path)[0], 404)
                self.assertEqual(self.call("POST", path, {})[0], 404)


if __name__ == "__main__":
    unittest.main()
