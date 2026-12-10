"""oc#302 step 1: the switchboard lists the registered rooms read-only, and a room is up only as its registered id."""
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from room import boot_failure, coderef, registry, switchboard, switchboard_creds
from room.flags import SWITCHBOARD_KEYS, Flags
from room.tests.switchboard_flags import FLAGS_OFF

SHA = "a" * 40


def row(room_id, port):
    return {"id": room_id, "display_name": room_id, "project_dir": "C:/p", "arc": room_id.upper(), "port": port,
            "room_home": "C:/p-room", "canon_foundation": None, "hidden": False}


class FakeRoom(HTTPServer):
    """A listener answering /api/identity with `body` (a dict) or, when `body` is None, a 404 like an old daemon."""

    def __init__(self, body):
        class H(BaseHTTPRequestHandler):
            def do_GET(h):
                data = json.dumps(body).encode() if body is not None else b"{}"
                h.send_response(200 if body is not None else 404)
                h.send_header("Content-Length", str(len(data)))
                h.end_headers()
                h.wfile.write(data)

            def log_message(h, *a):
                pass
        super().__init__(("127.0.0.1", 0), H)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def port(self):
        return self.server_address[1]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RoomRows(unittest.TestCase):
    def serve(self, body):
        fake = FakeRoom(body)
        self.addCleanup(fake.server_close)
        self.addCleanup(fake.shutdown)
        return fake

    def test_up_only_as_the_registered_id_with_its_ref(self):
        fake = self.serve({"room_id": "alpha", "boot_id": "b1", "code_ref": SHA})
        self.assertEqual(switchboard.room_row(row("alpha", fake.port)),
                         {"id": "alpha", "port": fake.port, "up": True, "boot_id": "b1", "code_ref": SHA, "secret_fence": False,
                          "error": None})

    def test_secret_fence_is_carried_only_when_the_room_says_true(self):
        for said, want in ((True, True), (False, False), ("yes", False), (1, False), (None, False)):
            fake = self.serve({"room_id": "alpha", "boot_id": "b1", "code_ref": SHA, "secret_fence": said})
            self.assertIs(switchboard.room_row(row("alpha", fake.port))["secret_fence"], want)
        fake = self.serve({"room_id": "alpha", "boot_id": "b1", "code_ref": SHA})      # a room that predates the field
        self.assertIs(switchboard.room_row(row("alpha", fake.port))["secret_fence"], False)

    def test_a_room_that_predates_code_ref_is_up_with_unknown(self):
        fake = self.serve({"room_id": "alpha", "boot_id": "b1"})
        out = switchboard.room_row(row("alpha", fake.port))
        self.assertEqual((out["up"], out["code_ref"]), (True, "unknown"))

    def test_a_different_room_on_the_port_is_down_and_named(self):
        fake = self.serve({"room_id": "beta", "boot_id": "b1", "code_ref": SHA})
        out = switchboard.room_row(row("alpha", fake.port))
        self.assertFalse(out["up"])
        self.assertIsNone(out["boot_id"])
        self.assertIn("'beta'", out["error"])
        self.assertIn("'alpha'", out["error"])

    def test_a_refused_connection_is_down_without_an_error(self):
        with mock.patch.object(switchboard.local_http, "identity", return_value=None):
            out = switchboard.room_row(row("alpha", 8999))
        self.assertEqual((out["up"], out["error"]), (False, None))

    def home_with(self, doc=None, raw=None):
        home = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        if doc is not None or raw is not None:
            (home / boot_failure.NAME).write_text(raw if raw is not None else json.dumps(doc), encoding="utf-8")
        return str(home)

    def down_row(self, **entry):
        with mock.patch.object(switchboard.local_http, "identity", return_value=None):
            return switchboard.room_row(dict(row("alpha", 8999), **entry))

    GOOD = {"phase": "failed", "reason": "room: not booting: bad room.toml", "since": "2026-11-25T01:02:03+00:00"}

    def test_a_down_room_carries_its_last_refused_boot_as_a_field_of_its_own(self):
        """P49-39: the reason rides `boot_failure`, never `error`: the fleet gate and the stopped proof read `error`."""
        out = self.down_row(room_home=self.home_with(self.GOOD))
        self.assertEqual((out["up"], out["error"], out["boot_failure"]),
                         (False, None, {"reason": self.GOOD["reason"], "since": self.GOOD["since"]}))
        self.assertNotIn("boot_failure", self.down_row(room_home=self.home_with()))              # no file: the plain down row

    def test_a_missing_home_or_an_unreadable_or_odd_file_adds_nothing(self):
        """The Steward's own probe row passes no room_home (steward_row), and a stale or damaged file is never a guess."""
        self.assertNotIn("boot_failure", self.down_row(room_home=None))
        steward = dict(row("alpha", 8999))
        del steward["room_home"]
        with mock.patch.object(switchboard.local_http, "identity", return_value=None):
            self.assertNotIn("boot_failure", switchboard.room_row(steward))
        for raw in ("not json", "[]", json.dumps({"phase": "up", "reason": "x", "since": "t"}),
                    json.dumps({"phase": "failed", "reason": "", "since": "t"}), json.dumps({"phase": "failed", "reason": "x"}),
                    json.dumps({"phase": "failed", "reason": 7, "since": "t"})):
            with self.subTest(raw=raw):
                self.assertNotIn("boot_failure", self.down_row(room_home=self.home_with(raw=raw)))

    def test_an_up_row_or_an_identity_error_row_never_carries_a_stale_failure(self):
        home = self.home_with(self.GOOD)
        fake = self.serve({"room_id": "alpha", "boot_id": "b1", "code_ref": SHA})
        self.assertNotIn("boot_failure", switchboard.room_row(dict(row("alpha", fake.port), room_home=home)))
        other = self.serve({"room_id": "beta", "boot_id": "b1", "code_ref": SHA})
        wrong = switchboard.room_row(dict(row("alpha", other.port), room_home=home))
        self.assertEqual((wrong["up"], "boot_failure" in wrong), (False, False))
        hang = urllib.error.URLError(TimeoutError("timed out"))
        with mock.patch.object(switchboard.local_http, "identity", side_effect=hang):
            self.assertNotIn("boot_failure", switchboard.room_row(dict(row("alpha", 8999), room_home=home)))

    def test_a_closed_port_is_down_whether_refused_or_timed_out(self):
        out = switchboard.room_row(row("alpha", free_port()))       # Windows may time out before it refuses
        self.assertFalse(out["up"])
        self.assertIn(out["error"], (None, f"port {out['port']} gave no answer within 1 s"))

    def test_a_hang_is_down_and_says_no_answer(self):
        hang = urllib.error.URLError(TimeoutError("timed out"))
        with mock.patch.object(switchboard.local_http, "identity", side_effect=hang):
            out = switchboard.room_row(row("alpha", 8999))
        self.assertEqual((out["up"], out["error"]), (False, "port 8999 gave no answer within 1 s"))
        self.assertTrue(out["unanswered"])               # orch#81: the mark a start or restart may pass; no other error carries it

    def test_an_unreadable_answer_is_down_with_the_error(self):
        fake = self.serve(None)
        out = switchboard.room_row(row("alpha", fake.port))
        self.assertFalse(out["up"])
        self.assertIn("without a readable room identity", out["error"])


class StewardRow(unittest.TestCase):
    """The builtin Steward's fleet row (P23-2 plan r3 §1.4, orch 577936). identity is stubbed: no test probes the real 8781."""

    class Host:
        def __init__(self, absent, boot=None):
            self.absent, self.own_boot = (lambda: absent), (lambda: boot)

    def row(self, host, answer):
        kw = {"side_effect": answer} if isinstance(answer, BaseException) else {"return_value": answer}
        with mock.patch.object(switchboard.local_http, "identity", **kw) as probe:
            out = switchboard.steward_row(host)
        self.assertEqual(probe.call_args.args, (8781, switchboard.STEWARD_PROBE_S))
        return out

    def test_genuinely_absent_needs_no_runtime_here_and_a_refused_port(self):
        for host in (None, self.Host(absent=True)):
            self.assertIsNone(self.row(host, None))
        self.assertGreater(switchboard.STEWARD_PROBE_S, 2.05)         # Windows refuses a closed loopback port after ~2 s (10-21)

    def test_a_runtime_that_may_be_executing_or_a_port_that_is_not_refused_is_a_row(self):
        starting = self.row(self.Host(absent=False), None)
        self.assertEqual((starting["up"], starting["builtin"], starting["owned"]), (False, True, False))
        hang = urllib.error.URLError(TimeoutError("timed out"))
        for answer in (hang, OSError("reset"), {"room_id": "other"}):
            with self.subTest(answer=repr(answer)[:40]):
                out = self.row(None, answer)
                self.assertTrue(out["builtin"] and out["error"] and not out["owned"])

    def test_only_this_hosts_own_up_runtime_is_owned_and_a_squatter_never_is(self):
        squat = {"room_id": "steward", "boot_id": "b9", "secret_fence": True}
        for host in (None, self.Host(absent=True), self.Host(absent=False, boot=None), self.Host(absent=False, boot="b1")):
            with self.subTest(host=host and host.own_boot()):
                out = self.row(host, squat)
                self.assertEqual((out["up"], out["secret_fence"], out["owned"]), (True, True, False))
        self.assertTrue(self.row(self.Host(absent=False, boot="b9"), squat)["owned"])

    def test_fleet_rows_are_the_registered_rows_plus_the_steward_unless_absent(self):
        with mock.patch.object(switchboard, "rooms", return_value=[{"id": "alpha"}]), \
                mock.patch.object(switchboard, "steward_row", side_effect=[None, {"id": "steward"}]) as steward:
            self.assertEqual(switchboard.fleet_rows(prove=lambda rows: rows), [{"id": "alpha"}])
            self.assertEqual(switchboard.fleet_rows("h", prove=lambda rows: rows), [{"id": "alpha"}, {"id": "steward"}])
        self.assertEqual([c.args for c in steward.call_args_list], [(None,), ("h",)])

    def test_fleet_rows_runs_the_proof_on_the_registered_rows_only_never_the_builtin_steward(self):
        seen = []
        with mock.patch.object(switchboard, "rooms", return_value=[{"id": "alpha"}]), \
                mock.patch.object(switchboard, "steward_row", return_value={"id": "steward", "builtin": True}):
            out = switchboard.fleet_rows(prove=lambda rows: seen.append(rows) or [{**rows[0], "stopped": True}])
        self.assertEqual(seen, [[{"id": "alpha"}]])
        self.assertEqual(out, [{"id": "alpha", "stopped": True}, {"id": "steward", "builtin": True}])


class ProveStopped(unittest.TestCase):
    """prove_stopped marks only down registered rows (no error, or only a missing answer); the prover and the read are injected."""
    ENTRIES = {i: {"id": i, "port": 9000 + n, "room_home": f"C:/h/{i}"} for n, i in enumerate(("a", "b", "c", "d"))}

    def rows(self):
        return [{"id": "a", "up": True, "error": None}, {"id": "b", "up": False, "error": None},
                {"id": "c", "up": False, "error": "no answer", "unanswered": True},
                {"id": "d", "up": False, "error": "port 9003 reports room_id 'x'"}]

    def test_only_down_rows_with_no_error_or_a_missing_answer_are_candidates_and_the_input_is_not_mutated(self):
        rows, asked = self.rows(), []
        out = switchboard.prove_stopped(rows, self.ENTRIES, proof=lambda entries: asked.append([e["id"] for e in entries]) or {"rooms": {}},
                                        prove=lambda entry, row, batch: (entry["id"] == "b", f"why {entry['id']}"))
        self.assertEqual(asked, [["b", "c"]])                                        # one read for both candidates
        self.assertEqual(out[0], rows[0])
        self.assertEqual((out[1]["stopped"], out[1]["stopped_why"]), (True, "why b"))
        self.assertNotIn("stopped", out[2])
        self.assertEqual(out[2]["stopped_why"], "why c")
        self.assertEqual(out[3], rows[3])                                            # a real error is never a candidate
        self.assertNotIn("stopped_why", rows[1])

    def test_no_candidates_means_no_read(self):
        proof = mock.Mock()
        rows = [{"id": "a", "up": True, "error": None}]
        self.assertEqual(switchboard.prove_stopped(rows, self.ENTRIES, proof=proof), rows)
        proof.assert_not_called()

    def test_a_failed_read_gives_every_candidate_its_reason_and_proves_none(self):
        out = switchboard.prove_stopped(self.rows(), self.ENTRIES, proof=mock.Mock(side_effect=RuntimeError("CIM down")),
                                        prove=mock.Mock(side_effect=AssertionError("no verdict without a read")))
        self.assertFalse(any(row.get("stopped") for row in out))
        self.assertIn("the stopped-room read failed (RuntimeError: CIM down)", out[1]["stopped_why"])
        self.assertIn("CIM down", out[2]["stopped_why"])

    def test_a_row_the_registry_does_not_know_is_not_proved(self):
        out = switchboard.prove_stopped([{"id": "zz", "up": False, "error": None}], self.ENTRIES, proof=mock.Mock(),
                                        prove=mock.Mock(side_effect=AssertionError))
        self.assertNotIn("stopped", out[0])
        self.assertIn("not in the registry", out[0]["stopped_why"])


class TestFlags(unittest.TestCase):
    def test_the_shared_override_is_truthy_so_switchboard_never_falls_through_to_the_live_flags_file(self):
        """R20: Switchboard.__init__ reads `flags or load_flags()`; an empty or falsy override would silently open this machine's flags.json."""
        self.assertTrue(bool(FLAGS_OFF))
        self.assertEqual({name: FLAGS_OFF[name] for name in SWITCHBOARD_KEYS}, {name: False for name in SWITCHBOARD_KEYS})


class Routes(unittest.TestCase):
    def setUp(self):
        self.srv = switchboard.Switchboard(port=0, flags=FLAGS_OFF)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def get(self, path, headers=None, method="GET"):
        req = urllib.request.Request(self.url + path, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_binds_loopback_only(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    def test_the_push_client_is_the_composed_hosts_and_none_for_a_standalone_switchboard_or_a_host_that_is_not_up(self):
        self.assertIsNone(self.srv.push_client())            # no host composed
        for client in ("client", None):
            self.srv.host = mock.Mock(push_client=mock.Mock(return_value=client))
            self.assertEqual(self.srv.push_client(), client)

    def test_health_names_the_service_and_this_process(self):
        code, out = self.get("/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(set(out), {"service", "version", "installed", "boot_id", "pid", "started", "flags", "time_zone"})
        self.assertEqual((out["service"], out["boot_id"], out["version"]),
                         ("tsar-switchboard", self.srv.boot_id, coderef.launch_ref()))
        self.assertEqual(out["flags"], {name: {"on": False, "source": "default"} for name in SWITCHBOARD_KEYS})

    def test_health_carries_the_machine_configs_time_zone_and_utc_when_it_names_none(self):
        """P49-23: the Steward page formats its times in this; a machine config with no time_zone reads UTC."""
        for loaded, want in (({"time_zone": "America/Los_Angeles"}, "America/Los_Angeles"), ({}, "UTC")):
            with mock.patch.object(switchboard.machine_config, "load", return_value=loaded):
                srv = switchboard.Switchboard(port=0, flags=FLAGS_OFF)
            self.addCleanup(srv.server_close)
            self.assertEqual(srv.health()["time_zone"], want)

    def test_health_flags_are_the_four_fixed_names_values_only(self):
        self.srv.flags = Flags({"letters": True, "telegram": False, "universal": True, "canon": False, "extra": True},     # health reads the snapshot;
                               {"letters": "file", "telegram": "file", "universal": "env", "canon": "C:/x\\flags.json", "extra": "file"})  # no route is re-registered
        self.assertEqual(self.srv.health()["flags"], {"letters": {"on": True, "source": "file"}, "telegram": {"on": False, "source": "file"},
                                                 "universal": {"on": True, "source": "env"}, "canon": {"on": False, "source": "unknown"}})

    def test_rooms_lists_each_registered_room_and_exposes_no_paths(self):
        up = FakeRoom({"room_id": "alpha", "boot_id": "b1", "code_ref": SHA})
        self.addCleanup(up.server_close)
        self.addCleanup(up.shutdown)
        entries = {"alpha": row("alpha", up.port), "beta": row("beta", free_port())}
        with mock.patch.object(registry, "load", return_value=entries):
            code, out = self.get("/api/rooms")
        self.assertEqual(code, 200)
        self.assertEqual(set(out["installed"]), {"ref", "error"})          # said once at the top, never per room
        self.assertEqual([(r["id"], r["up"]) for r in out["rooms"]], [("alpha", True), ("beta", False)])
        self.assertEqual(set(out["rooms"][0]), {"id", "port", "up", "boot_id", "code_ref", "secret_fence", "error"})
        self.assertNotIn("C:/p", json.dumps(out))

    def test_a_registry_that_will_not_read_is_a_named_500(self):
        with mock.patch.object(registry, "load", side_effect=registry.RegistryError("bad file")):
            code, out = self.get("/api/rooms")
        self.assertEqual(code, 500)
        self.assertIn("bad file", out["error"])

    def test_every_write_method_is_refused_by_name(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            req = urllib.request.Request(self.url + "/api/rooms", method=method, data=b"{}")
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(req, timeout=10)
            self.assertEqual(error.exception.code, 405, method)
            self.assertIn(method, json.loads(error.exception.read())["error"])

    def test_a_foreign_host_header_is_421_and_an_unknown_route_404(self):
        self.assertEqual(self.get("/api/health", {"Host": "outside.example"})[0], 421)
        self.assertEqual(self.get("/api/nope")[0], 404)


class ProjectsPage(unittest.TestCase):
    """The page's eight fixed files: exact paths, no credential, and nothing else is ever served from disk."""
    NAMES = {"/": "index.html", "/console": "console.html", "/steward": "steward.html", "/steward.mjs": "steward.mjs",
             "/queue.mjs": "queue.mjs", "/switchboard.mjs": "switchboard.mjs", "/preview.mjs": "preview.mjs", "/switchboard.css": "switchboard.css"}
    ROOMS = {"tsar": {"port": 8787}, "kestrel": {"port": 8790}}

    def setUp(self):
        self.srv = switchboard.Switchboard(port=0, flags=FLAGS_OFF)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def fetch(self, path, headers=None, method="GET"):
        req = urllib.request.Request(self.url + path, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_the_eight_files_are_served_byte_for_byte_with_no_token_and_safe_headers(self):
        types = {"/": "text/html", "/console": "text/html", "/steward": "text/html", "/steward.mjs": "text/javascript",
                 "/queue.mjs": "text/javascript", "/switchboard.mjs": "text/javascript", "/preview.mjs": "text/javascript",
                 "/switchboard.css": "text/css"}
        for path, name in self.NAMES.items():
            with self.subTest(path=path), mock.patch.object(switchboard.registry, "load", return_value=self.ROOMS):
                code, headers, data = self.fetch(path)
                self.assertEqual(code, 200)
                self.assertEqual(data, (switchboard.ASSET_DIR / name).read_bytes())
                self.assertTrue(headers["Content-Type"].startswith(types[path]))
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
                self.assertIn("frame-ancestors http://127.0.0.1:8781 http://127.0.0.1:8787 http://127.0.0.1:8790",
                              headers["Content-Security-Policy"])

    def ancestors(self, registry_answer):
        with mock.patch.object(switchboard.registry, "load", **registry_answer):
            policy = self.fetch("/")[1]["Content-Security-Policy"]
        return policy.partition("frame-ancestors ")[2]

    def test_frame_ancestors_lists_exactly_the_stewards_and_the_registered_origins_read_per_request(self):
        self.assertEqual(self.ancestors({"return_value": self.ROOMS}),
                         "http://127.0.0.1:8781 http://127.0.0.1:8787 http://127.0.0.1:8790")
        self.assertEqual(self.ancestors({"return_value": {"tsar": {"port": 8787}, "new": {"port": 8795}}}),
                         "http://127.0.0.1:8781 http://127.0.0.1:8787 http://127.0.0.1:8795")      # a newly registered room: no restart
        self.assertNotIn("*", self.ancestors({"return_value": self.ROOMS}))

    def test_an_empty_or_unreadable_registry_leaves_only_the_stewards_origin_and_says_so(self):
        self.assertEqual(self.ancestors({"return_value": {}}), "http://127.0.0.1:8781")
        for bad in (switchboard.registry.RegistryError("will not read"), KeyError("port"), TypeError("row")):
            with self.subTest(bad=type(bad).__name__), mock.patch("sys.stderr") as err:
                self.assertEqual(self.ancestors({"side_effect": bad}), "http://127.0.0.1:8781")
            self.assertIn("frame-ancestors are the Steward's alone", "".join(call.args[0] for call in err.write.call_args_list))

    def test_nothing_else_is_served_not_a_sibling_a_traversal_or_a_write(self):
        for path in ("/index.html", "/switchboard.js", "/switchboard.mjs/", "/../room/switchboard.py", "/%2e%2e/room/switchboard.py",
                     "/switchboard.mjs/../../room/switchboard.py", "/web/switchboard/index.html", "//etc/passwd"):
            with self.subTest(path=path):
                code, _, data = self.fetch(path)
                self.assertEqual(code, 404)
                self.assertNotIn(b"def ", data)
        req = urllib.request.Request(self.url + "/", method="POST", data=b"{}")
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(error.exception.code, 404)                      # a write verb on a page path is not the page

    def test_a_foreign_host_is_421_on_a_page_path_before_any_file_is_read(self):
        with mock.patch.object(pathlib.Path, "read_bytes") as read:
            self.assertEqual(self.fetch("/", {"Host": "outside.example"})[0], 421)
        read.assert_not_called()

    def test_an_unreadable_file_is_a_named_404_and_the_server_keeps_answering(self):
        with tempfile.TemporaryDirectory() as empty, mock.patch.object(switchboard, "ASSET_DIR", pathlib.Path(empty)):
            code, _, data = self.fetch("/switchboard.mjs")
        self.assertEqual(code, 404)
        self.assertIn(b"switchboard.mjs", data)
        self.assertEqual(self.fetch("/api/health")[0], 200)

    def test_the_page_has_no_inline_script_style_or_handler_so_the_csp_holds(self):
        html = (switchboard.ASSET_DIR / "index.html").read_text(encoding="utf-8")
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)")
        self.assertNotRegex(html, r"\sstyle\s*=")
        self.assertNotRegex(html, r"\son[a-z]+\s*=")


class FakeCredentials:
    """A store with one room token, standing in for the credential helper. "m-tok" is a token nothing issued."""

    def issued(self):
        return True

    def room(self, token):
        return "alpha" if token == "r-tok" else None


class RouterHook(unittest.TestCase):
    """P21-1 T1 step 2 (contract §0): the router hook, its auth kinds, and fail-closed machine and room routes."""

    def start(self, credentials=None, gate=None):
        if credentials is None:                  # never the machine's real folder
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            credentials = switchboard_creds.Store(tmp.name)
        # the machine proof (a frame-owned connection, room/peer.py) stands in as a gate; the default lets the test's own client pass
        srv = switchboard.Switchboard(port=0, credentials=credentials, flags=FLAGS_OFF, machine_gate=gate or (lambda handler: (True, "")))
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"
        self.seen = []

        def who(request, caller):
            self.seen.append((caller, request.query))
            return 200, {"Content-Type": "application/json"}, b'{"ok": true}'
        srv.router.register("GET", "/api/t/machine", who, auth="machine")
        srv.router.register("GET", "/api/t/room", who, auth="room")
        return srv

    def call(self, path, headers=None, method="GET"):
        req = urllib.request.Request(self.url + path, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_the_two_diagnostic_reads_answer_byte_for_byte_as_before(self):
        srv = self.start()
        status, headers, body = self.call("/api/health")
        self.assertEqual((status, headers["Content-Type"], body), (200, "application/json", json.dumps(srv.health()).encode()))
        with mock.patch.object(registry, "load", side_effect=registry.RegistryError("bad file")):
            status, _, body = self.call("/api/rooms")
        self.assertEqual((status, body), (500, json.dumps({"error": "registry: bad file"}).encode()))

    def test_a_room_route_is_closed_while_nothing_is_issued(self):
        self.start()
        for headers in ({}, {"Authorization": "Bearer m-tok"}, {"Authorization": "Bearer r-tok"}):
            with self.subTest(headers=headers):
                status, _, body = self.call("/api/t/room", headers)
                self.assertEqual(status, 401)
                self.assertIn("no room credential is issued", json.loads(body)["error"])
        self.assertEqual(self.seen, [])

    def test_a_machine_route_needs_the_frame_proof_and_takes_no_token(self):
        verdicts = iter([(False, "the calling process is not under the cockpit frame"), (True, ""), (True, "")])
        self.start(FakeCredentials(), gate=lambda handler: next(verdicts))
        status, _, body = self.call("/api/t/machine", {"Authorization": "Bearer m-tok"})     # a token is no proof
        self.assertEqual((status, json.loads(body)["error"]),
                         (401, "machine request refused: the calling process is not under the cockpit frame"))
        self.assertEqual(self.seen, [])
        self.assertEqual(self.call("/api/t/machine?x=1")[0], 200)                            # the proof alone passes a read
        self.assertEqual(self.seen, [(switchboard.Machine(), {"x": "1"})])

    def test_a_machine_write_needs_this_pages_exact_origin_and_a_read_may_omit_it_but_not_send_another(self):
        srv = self.start()
        srv.router.register("POST", "/api/t/write", lambda request, caller: (200, {}, b"{}"), auth="machine")
        origin = f"http://127.0.0.1:{srv.server_address[1]}"
        for headers in ({}, {"Origin": "null"}, {"Origin": "http://127.0.0.1:8787"}, {"Origin": origin + "/"}, {"Origin": "http://localhost:" + origin.split(":")[2]}):
            with self.subTest(method="POST", headers=headers):
                status, _, body = self.call("/api/t/write", headers, "POST")
                self.assertEqual(status, 401)
        self.assertEqual(self.call("/api/t/write", {"Origin": origin}, "POST")[0], 200)
        self.assertEqual(self.call("/api/t/machine")[0], 200)                                # a same-origin GET omits Origin
        self.assertEqual(self.call("/api/t/machine", {"Origin": origin})[0], 200)
        self.assertEqual(self.call("/api/t/machine", {"Origin": "http://127.0.0.1:8787"})[0], 401)
        self.assertEqual(self.call("/api/t/machine", {"Origin": "null"})[0], 401)

    def test_the_room_caller_comes_from_the_token_never_from_a_header_the_caller_names(self):
        self.start(FakeCredentials())
        self.assertEqual(self.call("/api/t/room", {"Authorization": "Bearer m-tok", "X-Room": "beta"})[0], 401)
        self.assertEqual(self.call("/api/t/room", {"Authorization": "Bearer r-tok", "X-Room": "beta"})[0], 200)
        self.assertEqual(self.seen, [(switchboard.Room("alpha"), {})])

    def test_register_refuses_a_missing_or_unknown_auth_and_auth_none_beyond_the_two_reads(self):
        router = switchboard.Router()
        noop = lambda request, caller: (200, {}, b"")
        with self.assertRaises(TypeError):
            router.register("GET", "/api/x", noop)
        with self.assertRaises(ValueError):
            router.register("GET", "/api/x", noop, auth="guest")
        for method, path in (("GET", "/api/x"), ("POST", "/api/health")):
            with self.subTest(method=method, path=path), self.assertRaises(ValueError):
                router.register(method, path, noop, auth="none")
        router.register("GET", "/api/health", noop, auth="none")
        with self.assertRaises(ValueError):
            router.register("GET", "/api/health", noop, auth="none")

    def test_unknown_path_is_404_and_a_known_path_with_the_wrong_method_is_405_with_allow(self):
        self.start()
        self.assertEqual(self.call("/api/nope")[0], 404)
        status, headers, body = self.call("/api/health", method="DELETE")
        self.assertEqual((status, headers["Allow"]), (405, "GET"))
        self.assertIn("DELETE", json.loads(body)["error"])

    def test_a_handler_that_raises_is_a_named_500_and_the_server_keeps_answering(self):
        srv = self.start()

        def boom(request, caller):
            raise RuntimeError("secret detail")
        srv.router.register("GET", "/api/t/boom", boom, auth="machine")
        srv.credentials = FakeCredentials()
        with mock.patch("room.switchboard.traceback.print_exc"):
            status, _, body = self.call("/api/t/boom", {"Authorization": "Bearer m-tok"})
        self.assertEqual((status, json.loads(body)["error"]), (500, "/api/t/boom failed: RuntimeError"))
        self.assertNotIn(b"secret detail", body)
        self.assertEqual(self.call("/api/health")[0], 200)

    def test_a_malformed_answer_is_a_named_500_before_any_byte_and_the_server_keeps_answering(self):
        srv = self.start(FakeCredentials())
        for name, answer in (("none", None), ("two", (200, {})), ("text", (200, {}, "str body")),
                             ("status", ("200", {}, b"")), ("header", (200, {"X": 1}, b""))):
            srv.router.register("GET", f"/api/t/{name}", lambda request, caller, answer=answer: answer, auth="machine")
            with self.subTest(answer=name):
                status, _, body = self.call(f"/api/t/{name}", {"Authorization": "Bearer m-tok"})
                self.assertEqual((status, json.loads(body)["error"]), (500, f"/api/t/{name} returned a malformed answer"))
        self.assertEqual(self.call("/api/health")[0], 200)

    def test_a_send_that_fails_after_the_status_line_is_logged_and_dropped_not_answered_twice(self):
        srv = self.start(FakeCredentials())
        real, calls = switchboard.Handler._send, []

        def failing(handler, status, headers, data):
            calls.append(status)
            if len(calls) == 1:
                raise BrokenPipeError("peer went away")
            return real(handler, status, headers, data)
        with mock.patch.object(switchboard.Handler, "_send", failing), mock.patch("room.switchboard.sys.stderr") as err:
            with self.assertRaises(Exception):
                self.call("/api/t/machine", {"Authorization": "Bearer m-tok"})
        self.assertEqual(calls, [200])
        self.assertIn("BrokenPipeError", "".join(call.args[0] for call in err.write.call_args_list))
        self.assertEqual(self.call("/api/health")[0], 200)

    def test_a_malformed_request_target_is_a_named_400(self):
        import socket
        self.start()
        port = int(self.url.rsplit(":", 1)[1])
        with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            # absolute-form: http.server collapses a leading "//" into a path, and this one urlsplit really rejects
            sock.sendall(f"GET http://[::1 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode())
            reply = b""
            while chunk := sock.recv(4096):
                reply += chunk
        self.assertTrue(reply.startswith(b"HTTP/1.1 400"))
        self.assertIn(b"malformed request target", reply)
        self.assertEqual(self.call("/api/health")[0], 200)

    def test_register_refuses_a_method_the_handler_does_not_bind(self):
        router = switchboard.Router()
        noop = lambda request, caller: (200, {}, b"")
        for method in ("HEAD", "OPTIONS", "get", "", "TRACE"):
            with self.subTest(method=method), self.assertRaises(ValueError):
                router.register(method, "/api/x", noop, auth="machine")
        for method in switchboard.METHODS:
            router.register(method, "/api/x", noop, auth="machine")

    def test_a_body_is_read_only_after_the_credential_check_and_is_bounded(self):
        srv = self.start(FakeCredentials())
        seen = []
        srv.router.register("POST", "/api/t/post", lambda request, caller: (seen.append(request.body) or (200, {}, b"{}")),
                            auth="machine")

        def post(data, headers=None):
            req = urllib.request.Request(self.url + "/api/t/post", data=data, method="POST", headers=headers or {})
            try:
                with urllib.request.urlopen(req, timeout=10) as response:
                    return response.status
            except urllib.error.HTTPError as e:
                return e.code
        self.assertEqual(post(b"{}"), 401)
        self.assertEqual(seen, [])                                             # never read, never handed to a handler
        self.assertEqual(post(b'{"a": 1}', {"Origin": self.url}), 200)
        self.assertEqual(seen, [b'{"a": 1}'])
        import socket
        port = int(self.url.rsplit(":", 1)[1])
        for length, code in ((switchboard.MAX_BODY + 1, b"HTTP/1.1 413"), ("-5", b"HTTP/1.1 400"), ("x", b"HTTP/1.1 400")):
            with self.subTest(length=length), socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
                # headers only: the server refuses on the header and never waits for or reads a body
                sock.sendall(f"POST /api/t/post HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
                             f"Content-Length: {length}\r\nConnection: close\r\n\r\n".encode())
                reply = b""
                while chunk := sock.recv(4096):
                    reply += chunk
                self.assertTrue(reply.startswith(code), reply[:40])
        self.assertEqual(len(seen), 1)

    def test_route_modules_register_on_the_new_server_and_a_foreign_host_is_421_on_any_verb(self):
        added = []
        with mock.patch.object(switchboard, "ROUTE_MODULES", (lambda register, flags: added.append((register, flags)),)):
            srv = self.start()
        self.assertEqual(added, [(srv.router.register, srv.flags)])
        self.assertEqual(self.call("/api/health", {"Host": "outside.example"}, "POST")[0], 421)


class ModuleEntry(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "the frame gate identifies a WebView2 process (room/peer.py)")
    def test_the_real_frame_gate_runs_under_python_dash_m_and_refuses_a_plain_client(self):
        """The task launches `python -m room.switchboard`: its machine routes must run the real frame gate (room/peer.py), which refuses
        this test's own process, with or without the page's Origin. (A passing proof needs a live frame: REV's live gate.)"""
        home = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        secret = home / "AppData" / "Local" / "TSaR" / "switchboard_secret"       # the profile spelling resolve reads, under a throwaway home
        secret.mkdir(parents=True)
        token = "m" * 40
        (secret / "machine.token").write_text(token, encoding="ascii")       # a leftover file: nothing reads it, so it grants nothing
        port = free_port()
        env = {**os.environ, "USERPROFILE": str(home), "HOME": str(home), "LOCALAPPDATA": str(home / "AppData" / "Local"),
               "SWITCHBOARD_PORT": str(port)}
        proc = subprocess.Popen([sys.executable, "-m", "room.switchboard"], cwd=pathlib.Path(switchboard.__file__).parent.parent,
                                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.kill)
        url = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                urllib.request.urlopen(url + "/api/health", timeout=2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            self.fail("the switchboard did not come up under -m")

        def post(auth):
            req = urllib.request.Request(url + "/api/rooms/create", data=b"{}", method="POST", headers=auth)
            try:
                with urllib.request.urlopen(req, timeout=10) as response:
                    return response.status
            except urllib.error.HTTPError as e:
                return e.code
        self.assertEqual(post({}), 401)
        self.assertEqual(post({"Origin": url, "Authorization": f"Bearer {token}"}), 401)      # right Origin and a real token: not a frame process


class LaunchRef(unittest.TestCase):
    def setUp(self):
        coderef.launch_ref.cache_clear()
        self.addCleanup(coderef.launch_ref.cache_clear)

    def run_git(self, **result):
        return mock.patch("room.coderef.subprocess.run", return_value=mock.Mock(**result))

    def test_a_full_sha_is_the_ref(self):
        with self.run_git(stdout=SHA + "\n", returncode=0):
            self.assertEqual(coderef.launch_ref(), SHA)

    def test_git_missing_slow_or_odd_is_unknown_never_a_raise(self):
        for effect in (OSError("no git"), subprocess.TimeoutExpired("git", 5)):
            coderef.launch_ref.cache_clear()
            with mock.patch("room.coderef.subprocess.run", side_effect=effect):
                self.assertEqual(coderef.launch_ref(), "unknown")
        coderef.launch_ref.cache_clear()
        with self.run_git(stdout="not a sha", returncode=0):
            self.assertEqual(coderef.launch_ref(), "unknown")
        coderef.launch_ref.cache_clear()
        with self.run_git(stdout=SHA, returncode=128):
            self.assertEqual(coderef.launch_ref(), "unknown")

    def test_read_once_per_process(self):
        with self.run_git(stdout=SHA, returncode=0) as run:
            coderef.launch_ref()
            coderef.launch_ref()
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
