"""Browser room routes expose the registry and refuse ambiguous writes."""
import contextlib
import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import arcid, canon, config, registry, service, switchboard_port
from room.server import make_server
from room.store import Store
from room.tests.registry_fixture import HISTORIC_TSAR


TSAR = {"id": "tsar", "display_name": "TSaR", "project_dir": "C:/projects/sample/tsar",
        "arc": "HARNESS_tsar", "port": 8787, "room_home": "C:/projects/sample/tsar-room",
        "canon_foundation": None, "hidden": False}
ROOM_B = dict(TSAR, id="roomb", display_name="Room B", port=8788)


REAL_MARKER_PATH = registry.marker_path


def isolate_marker(case):
    """Point the fleet marker at a temp folder, so a test never reads the real one on this machine. -> the marker's path."""
    folder = tempfile.TemporaryDirectory()
    case.addCleanup(folder.cleanup)
    marker = pathlib.Path(folder.name) / registry.MARKER
    patch = mock.patch.object(registry, "marker_path", return_value=marker)
    patch.start()
    case.addCleanup(patch.stop)
    return marker


class RoomRoutes(unittest.TestCase):
    def setUp(self):
        self.marker = isolate_marker(self)
        none = pathlib.Path(tempfile.mkdtemp()) / "restart.json"       # no restart receipt, whatever is on this disk
        patch = mock.patch("room.room_tasks.receipt_path", return_value=none)
        patch.start()
        self.addCleanup(patch.stop)
        self.srv = make_server(Store(), "tok", port=0)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def request(self, path, body=None, token="tok"):
        req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-Room-Token": token,
                                              "Origin": self.url})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_identity_is_small_and_reads_existing_daemon_state(self):
        with urllib.request.urlopen(self.url + "/api/identity", timeout=10) as response:
            identity = json.loads(response.read())
        self.assertEqual(set(identity), {"room_id", "boot_id", "pid", "code_ref", "key_fence", "secret_fence", "decls_path", "models"})
        self.assertEqual(identity["decls_path"], str(config.DECLS_PATH))
        self.assertEqual(identity["code_ref"], self.srv.code_ref)
        self.assertIs(identity["key_fence"], True)
        self.assertIs(identity["secret_fence"], True)
        self.assertEqual(identity["room_id"], config.PROJECT)
        self.assertEqual(identity["boot_id"], self.srv.store.boot_id)
        self.assertEqual(identity["pid"], os.getpid())
        self.assertIn("gpt-6.1-sol", identity["models"])
        bad_host = urllib.request.Request(self.url + "/api/identity", headers={"Host": "outside.example"})
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(bad_host, timeout=10)
        self.assertEqual(error.exception.code, 421)

    def test_first_successful_identity_get_marks_boot_once(self):
        marked = threading.Event()
        stages = []

        def marker(stage):
            stages.append(stage)
            marked.set()

        self.srv.boot_marker = marker
        head = urllib.request.Request(self.url + "/api/identity", method="HEAD")
        with urllib.request.urlopen(head, timeout=10) as response:
            self.assertEqual(response.status, 200)
        self.assertFalse(marked.is_set())
        bad_host = urllib.request.Request(self.url + "/api/identity", headers={"Host": "outside.example"})
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(bad_host, timeout=10)
        self.assertFalse(marked.is_set())

        for _ in range(2):
            with urllib.request.urlopen(self.url + "/api/identity", timeout=10) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())["boot_id"], self.srv.store.boot_id)
        self.assertTrue(marked.wait(2))
        self.assertEqual(stages, ["first successful /api/identity answer"])

    @mock.patch("room.server.room_tasks.status_many")
    @mock.patch("room.server.registry.load", return_value={"tsar": TSAR})
    def test_list_identifies_this_daemon_without_self_probe(self, load, status_many):
        code, out = self.request("/api/rooms")
        self.assertEqual((code, out["current"], out["rooms"][0]["status"]["up"]), (200, "tsar", True))
        self.assertEqual(out["rooms"][0]["room_home"], TSAR["room_home"])
        self.assertEqual(out["steward"], f"http://127.0.0.1:{switchboard_port.PORT}/")      # P21-67 D: the Projects iframe's origin, never a literal
        self.assertEqual(out["steward_room"], f"http://127.0.0.1:{service.PORT}/")          # orch#140: the Steward room's own cockpit
        self.assertIsNotNone(out["rooms"][0]["status"]["observed_at"])
        code, state = self.request("/api/state")
        self.assertEqual((code, state["room_id"], state["room_arc"]), (200, "tsar", "HARNESS_tsar"))

    def test_state_carries_the_review_mode_the_daemon_snapshotted(self):
        """P49-8: /api/state's `review_mode` is models.review_mode() as the daemon reads it, so the cockpit badge follows one authority."""
        for pin, expected in (({}, "limited"), ({"exe": "x", "exe_sha256": "y", "schema_sha256": "z"}, "full")):
            with self.subTest(pin=bool(pin)), mock.patch.object(config, "CODEX_PIN", pin):
                code, state = self.request("/api/state")
                self.assertEqual((code, state["review_mode"]), (200, expected))

    @mock.patch("room.server.room_tasks.status_many")
    @mock.patch("room.server.registry.load", return_value={"tsar": TSAR, "roomb": ROOM_B})
    def test_slow_peer_refresh_does_not_hold_get(self, load, status_many):
        release = threading.Event()
        self.addCleanup(release.set)
        status_many.side_effect = lambda peers: (release.wait(2), {"roomb": {"up": True, "id": "roomb"}})[1]
        time.sleep(0.05)
        status_many.assert_not_called()  # a running server alone never starts PowerShell
        started = time.monotonic()
        code, out = self.request("/api/rooms")
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual((code, out["rooms"][1]["status"]["up"]), (200, None))
        self.assertIsNone(out["rooms"][1]["status"]["observed_at"])
        release.set()
        for _ in range(20):
            _, out = self.request("/api/rooms")
            if out["rooms"][1]["status"]["up"] is True:
                break
            time.sleep(0.05)
        self.assertTrue(out["rooms"][1]["status"]["up"])
        self.assertIsNotNone(out["rooms"][1]["status"]["observed_at"])
        self.assertGreaterEqual(out["rooms"][1]["status"]["age"], 0)
        status_many.assert_called_once_with([ROOM_B])

    @mock.patch("room.server.room_tasks.status_many", return_value={"roomb": {"id": "roomb", "up": True}})
    @mock.patch("room.server.registry.load", return_value={"tsar": TSAR, "roomb": ROOM_B})
    def test_stale_cache_waits_for_another_get(self, load, status_many):
        self.request("/api/rooms")
        for _ in range(20):
            if status_many.call_count and not self.srv.peer_statuses.refreshing:
                break
            time.sleep(0.05)
        self.assertEqual(status_many.call_count, 1)
        self.srv.peer_statuses.last_refresh = time.time() - 11
        time.sleep(0.05)
        self.assertEqual(status_many.call_count, 1)
        self.request("/api/rooms")
        for _ in range(20):
            if status_many.call_count == 2:
                break
            time.sleep(0.05)
        self.assertEqual(status_many.call_count, 2)

    def steward_list(self, identity, cached=None):
        """GET /api/rooms as the Steward room, peers tsar (8787) and roomb (8788) probed by `identity(port, timeout)`; `cached` seeds the
        PowerShell batch's row for roomb. -> roomb's status."""
        with mock.patch.object(config, "PROJECT", service.ID), \
                mock.patch("room.server.registry.load", return_value={"tsar": TSAR, "roomb": ROOM_B}), \
                mock.patch("room.server.room_tasks.status_many", return_value={}), \
                mock.patch("room.server.local_http.identity", side_effect=identity) as probe:
            if cached is not None:
                self.srv.peer_statuses.set("roomb", cached)
            code, out = self.request("/api/rooms")
        self.assertEqual(code, 200)
        self.probe = probe
        return next(row["status"] for row in out["rooms"] if row["id"] == "roomb")

    def test_steward_list_reads_up_from_the_probe_on_the_first_get(self):
        status = self.steward_list(lambda port, timeout: {"room_id": "roomb", "boot_id": "b1", "code_ref": "r1"} if port == 8788 else None)
        self.assertEqual((status["up"], status["boot_id"], status["code_ref"], status["error"], status["age"]), (True, "b1", "r1", None, 0))
        self.assertEqual(sorted(call.args[0] for call in self.probe.call_args_list), [8787, 8788])
        self.assertTrue(all(call.args[1] == 1 for call in self.probe.call_args_list))      # the bound, never the batch's 20 s

    def test_steward_list_refused_probe_is_down_even_from_a_cached_up(self):
        status = self.steward_list(lambda port, timeout: None, cached={"id": "roomb", "up": True, "boot_id": "old"})
        self.assertEqual((status["up"], status["boot_id"]), (False, None))

    def test_steward_list_other_room_on_the_port_is_down_with_the_reason_even_from_a_cached_up(self):
        status = self.steward_list(lambda port, timeout: {"room_id": "other", "boot_id": "b9"}, cached={"id": "roomb", "up": True})
        self.assertIs(status["up"], False)
        self.assertIn("'other'", status["error"])
        self.assertIn("'roomb'", status["error"])

    def test_steward_list_a_hang_or_error_keeps_the_cached_value_and_makes_none_up(self):
        def hangs(port, timeout):
            raise TimeoutError("timed out")
        self.assertIs(self.steward_list(hangs, cached={"id": "roomb", "up": True})["up"], True)
        self.assertIsNone(self.steward_list(hangs, cached={"id": "roomb", "up": None})["up"])     # an unknown stays unknown, never up
        def garbled(port, timeout):
            raise ValueError("not an object")
        self.assertIs(self.steward_list(garbled, cached={"id": "roomb", "up": True})["up"], True)

    def test_steward_list_probes_the_peers_concurrently(self):
        both = threading.Barrier(2, timeout=5)         # a sequential probe never gets the second caller there: the wait breaks
        def identity(port, timeout):
            both.wait()
            return {"room_id": "tsar" if port == 8787 else "roomb", "boot_id": "b"}
        self.assertIs(self.steward_list(identity)["up"], True)

    @mock.patch("room.server.local_http.identity")
    @mock.patch("room.server.room_tasks.status_many", return_value={})
    @mock.patch("room.server.registry.load", return_value={"tsar": TSAR, "roomb": ROOM_B})
    def test_another_room_does_not_probe_its_peers(self, load, status_many, identity):
        code, out = self.request("/api/rooms")
        self.assertEqual(code, 200)
        identity.assert_not_called()                  # the fresh probe is the Steward's; a room keeps the batch and its own latency

    @mock.patch("room.server.room_tasks.status_many", return_value={})
    @mock.patch("room.server.room_tasks.start", return_value={"id": "roomb", "up": True})
    @mock.patch("room.server.registry.load", return_value={"tsar": TSAR, "roomb": ROOM_B})
    def test_start_updates_cached_row(self, load, start, status_many):
        code, out = self.request("/api/rooms/start", {"id": "roomb"})
        self.assertEqual((code, out["room"]["status"]["up"]), (200, True))
        _, listed = self.request("/api/rooms")
        self.assertTrue(listed["rooms"][1]["status"]["up"])
        self.assertIsNotNone(listed["rooms"][1]["status"]["observed_at"])
        start.assert_called_once_with("roomb")

    @mock.patch("room.server.room_tasks.ensure_task", return_value={"up": False})
    @mock.patch("room.server.registry.create", return_value=TSAR)
    def test_create_needs_folder_and_name_but_not_foundation(self, create, ensure):
        body = {"display_name": "TSaR", "project_dir": TSAR["project_dir"]}
        code, out = self.request("/api/rooms/create", body)
        self.assertEqual((code, out["room"]["id"], out["task_error"]), (200, "tsar", None))
        create.assert_called_once_with(**body)
        ensure.assert_called_once_with("tsar")
        code, _ = self.request("/api/rooms/create", dict(body, room_home="C:/elsewhere"))
        self.assertEqual(code, 400)
        self.assertEqual(create.call_count, 1)
        code, _ = self.request("/api/rooms/create", dict(body, arc="typed"))        # the one optional arc passes through
        self.assertEqual(code, 200)
        create.assert_called_with(**dict(body, arc="typed"))

    @mock.patch("room.server.arcid.set_identity", return_value={"project_name": "New name", "theme_color": "#AABBCC"})
    @mock.patch("room.server.registry.configure", return_value=dict(TSAR, display_name="New name"))
    def test_configure_only_this_room_and_echoes_live_identity(self, configure, identity):
        tmp = tempfile.TemporaryDirectory()          # the preflight needs the folder to exist; an export carries no canon\foundation
        self.addCleanup(tmp.cleanup)
        foundation = pathlib.Path(os.path.realpath(tmp.name)) / "foundation"       # the route resolves what it is given
        foundation.mkdir()
        body = {"id": "tsar", "display_name": "New name", "theme_color": "#aabbcc", "canon_foundation": str(foundation)}
        code, out = self.request("/api/rooms/configure", body)
        self.assertEqual((code, out["room"]["display_name"], out["identity"]["theme_color"]),
                         (200, "New name", "#AABBCC"))
        self.assertEqual(out["canon_effect"], "next ignition")
        configure.assert_called_once_with("tsar", "New name", str(foundation))
        identity.assert_called_once_with(config.ROOM_ARC, project_name="New name", theme_color="#aabbcc")
        code, _ = self.request("/api/rooms/configure", dict(body, id="other"))
        self.assertEqual(code, 403)
        code, _ = self.request("/api/rooms/configure", dict(body, project_dir="elsewhere"))
        self.assertEqual(code, 400)
        code, _ = self.request("/api/rooms/configure", body, token="wrong")
        self.assertEqual(code, 403)
        self.assertEqual(configure.call_count, 1)

    def test_configured_foundation_reaches_own_arc_without_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(os.path.realpath(tmp))       # the route resolves what it is given
            foundation = root / "foundation"
            foundation.mkdir()
            (root / "rooms.json").write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(HISTORIC_TSAR)}}),
                                             encoding="utf-8")
            with mock.patch.object(registry, "PATH", root / "rooms.json"), \
                 mock.patch.object(arcid, "PATH", root / "identity.json"):
                body = {"id": "tsar", "display_name": "New name", "theme_color": None,
                        "canon_foundation": str(foundation)}
                code, out = self.request("/api/rooms/configure", body)
                self.assertEqual((code, out["room"]["canon_foundation"]), (200, str(foundation)))
                self.assertEqual(arcid.project(config.ROOM_ARC)["canon_foundation"], str(foundation))
                self.assertEqual(canon.project_for_arc(config.ROOM_ARC)[1]["foundation"], str(foundation))

    def test_bad_foundation_does_not_change_name_or_theme(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "rooms.json").write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(HISTORIC_TSAR)}}),
                                             encoding="utf-8")
            with mock.patch.object(registry, "PATH", root / "rooms.json"), \
                 mock.patch.object(arcid, "PATH", root / "identity.json"):
                original = registry.get("tsar")
                body = {"id": "tsar", "display_name": "Changed", "theme_color": "#123456",
                        "canon_foundation": str(root / "missing")}
                code, out = self.request("/api/rooms/configure", body)
                self.assertEqual(code, 400)
                self.assertIn("canon_foundation", out["detail"])
                self.assertEqual(registry.get("tsar"), original)
                self.assertEqual(arcid.load(), {})

    # ---- P21-2: ROOM_REGISTRY_WRITES_VIA_SWITCHBOARD ---------------------------------------------------------------
    def moved(self):
        patch = mock.patch.object(config, "REGISTRY_WRITES_VIA_SWITCHBOARD", True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_flag_is_off_by_default(self):
        self.assertFalse(config.REGISTRY_WRITES_VIA_SWITCHBOARD)
        self.assertFalse(config.registry_writes_moved())                    # no marker, no override

    # ---- the fleet marker -------------------------------------------------------------------------------------------
    def test_the_marker_sits_beside_the_machine_registry_and_nothing_else_turns_it_on(self):
        real = REAL_MARKER_PATH()                                           # the function itself, not this class's temp patch
        self.assertEqual(real.name, "registry_writes_via_switchboard")
        self.assertEqual(real.parent, registry.machine_path().parent)

    def test_absent_is_off_present_is_on_and_the_contents_are_never_read(self):
        self.assertFalse(registry.writes_moved())
        self.marker.write_text("not json, not read", encoding="utf-8")
        with mock.patch("builtins.open", side_effect=AssertionError("the marker's contents were opened")):
            self.assertTrue(registry.writes_moved())
            self.assertTrue(config.registry_writes_moved())
        self.marker.unlink()
        self.assertFalse(config.registry_writes_moved())

    def test_any_lookup_error_other_than_missing_refuses(self):
        for error in (PermissionError(5, "denied"), NotADirectoryError(20, "not a dir"), OSError(22, "odd")):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(pathlib.Path, "lstat", side_effect=error):
                    self.assertTrue(registry.writes_moved())
        with mock.patch.object(pathlib.Path, "lstat", side_effect=FileNotFoundError(2, "missing")):
            self.assertFalse(registry.writes_moved())

    def test_the_env_override_can_force_on_but_never_turns_a_present_marker_off(self):
        self.marker.write_text("", encoding="utf-8")
        with mock.patch.object(config, "REGISTRY_WRITES_VIA_SWITCHBOARD", False):
            self.assertTrue(config.registry_writes_moved())
        self.marker.unlink()
        with mock.patch.object(config, "REGISTRY_WRITES_VIA_SWITCHBOARD", True):
            self.assertTrue(config.registry_writes_moved())

    def test_a_marker_written_while_the_room_runs_refuses_the_next_request_with_no_restart(self):
        with mock.patch("room.server.registry.set_hidden", return_value=dict(TSAR, hidden=True)) as hide, \
             mock.patch("room.server.registry.load", return_value={"tsar": TSAR}), \
             mock.patch("room.server.room_tasks.status_many", return_value={}):
            self.assertEqual(self.request("/api/rooms/hide", {"id": "tsar", "hidden": True})[0], 200)
            self.marker.write_text("", encoding="utf-8")
            code, out = self.request("/api/rooms/hide", {"id": "tsar", "hidden": True})
        self.assertEqual((code, out["error"]), (403, "refused"))
        self.assertIn("switchboard", out["detail"])
        self.assertEqual(hide.call_count, 1)                                # only the first, pre-marker request wrote

    def test_configure_takes_one_marker_snapshot_per_request(self):
        """A marker removed between two reads must not turn a refused rename into a silent 200 that drops it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            foundation = self.configured_room(root)
            with mock.patch.object(registry, "PATH", root / "rooms.json"), \
                 mock.patch.object(arcid, "PATH", root / "identity.json"), \
                 mock.patch.object(registry, "writes_moved", side_effect=[True, False]) as read:
                body = {"id": "tsar", "display_name": "Renamed", "theme_color": "#123456", "canon_foundation": str(foundation)}
                code, out = self.request("/api/rooms/configure", body)
                self.assertEqual((code, out["error"]), (403, "refused"))
                self.assertEqual(read.call_count, 1)
                self.assertEqual(arcid.load(), {})

    def test_with_the_flag_on_the_six_whole_write_routes_refuse_by_name_and_write_nothing(self):
        """configure is the seventh and splits: its registry half refuses (below), its theme stays this room's."""
        self.moved()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        writers = {name: stack.enter_context(mock.patch(target)) for name, target in (
            ("create", "room.server.registry.create"), ("configure", "room.server.registry.configure"),
            ("hide", "room.server.registry.set_hidden"), ("remove", "room.server.registry.remove"),
            ("ensure", "room.server.room_tasks.ensure_task"), ("start", "room.server.room_tasks.start"),
            ("restart", "room.server.room_tasks.launch_restart"),
            ("identity", "room.server.arcid.set_identity"))}
        bodies = {"create": {"display_name": "X", "project_dir": "C:/x"},
                  "hide": {"id": "tsar", "hidden": True}, "unregister": {"id": "roomb"},
                  "start": {"id": "roomb"}, "restart": {"id": "roomb"}}
        for action, body in bodies.items():
            with self.subTest(action=action):
                code, out = self.request(f"/api/rooms/{action}", body)
                self.assertEqual((code, out["error"]), (403, "refused"))
                self.assertIn("switchboard", out["detail"])
                self.assertIn(f"/api/rooms/{action}", out["detail"])
        for name, writer in writers.items():
            with self.subTest(writer=name):
                writer.assert_not_called()

    @mock.patch("room.server.room_tasks.status_many", return_value={})
    @mock.patch("room.server.registry.load", return_value={"tsar": TSAR})
    def test_with_the_flag_on_the_reads_still_answer(self, load, status_many):
        self.moved()
        code, out = self.request("/api/rooms")
        self.assertEqual((code, out["current"]), (200, "tsar"))
        code, _ = self.request("/api/rooms/restart?id=tsar")
        self.assertEqual(code, 200)

    def configured_room(self, root, name="TSaR"):
        foundation = root / "foundation"
        foundation.mkdir()
        (root / "rooms.json").write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(
            HISTORIC_TSAR, display_name=name, canon_foundation=str(foundation.resolve()))}}), encoding="utf-8")
        return foundation

    def test_with_the_flag_on_configure_still_saves_the_theme_when_name_and_foundation_are_unchanged(self):
        self.moved()
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            foundation = self.configured_room(root)
            with mock.patch.object(registry, "PATH", root / "rooms.json"), \
                 mock.patch.object(arcid, "PATH", root / "identity.json"):
                before = registry.get("tsar")
                body = {"id": "tsar", "display_name": "TSaR", "theme_color": "#123456", "canon_foundation": str(foundation)}
                code, out = self.request("/api/rooms/configure", body)
                self.assertEqual((code, out["identity"]["theme_color"], out["room"]["display_name"]), (200, "#123456", "TSaR"))
                self.assertEqual(registry.get("tsar"), before)                 # the registry half was not written
                self.assertNotIn("project_name", arcid.load().get(config.ROOM_ARC, {}))   # nor the identity's copy of the name

    def test_with_the_flag_on_configure_refuses_a_changed_name_or_foundation_and_writes_neither_record(self):
        self.moved()
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            foundation = self.configured_room(root)
            other = root / "other"
            other.mkdir()
            with mock.patch.object(registry, "PATH", root / "rooms.json"), \
                 mock.patch.object(arcid, "PATH", root / "identity.json"):
                before = registry.get("tsar")
                for change in ({"display_name": "Renamed"}, {"canon_foundation": str(other)}):
                    with self.subTest(change=change):
                        body = dict({"id": "tsar", "display_name": "TSaR", "theme_color": "#123456",
                                     "canon_foundation": str(foundation)}, **change)
                        code, out = self.request("/api/rooms/configure", body)
                        self.assertEqual((code, out["error"]), (403, "refused"))
                        self.assertIn("switchboard", out["detail"])
                        self.assertEqual(registry.get("tsar"), before)
                        self.assertEqual(arcid.load(), {})                       # the theme in the same request is not saved either

    @mock.patch("room.server.room_tasks.status_many", return_value={})
    @mock.patch("room.server.registry.set_hidden", return_value=dict(TSAR, hidden=True))
    @mock.patch("room.server.registry.load", return_value={"tsar": TSAR})
    def test_hide_requires_boolean_and_echoes_persisted_entry(self, load, hide, status):
        code, out = self.request("/api/rooms/hide", {"id": "tsar", "hidden": True})
        self.assertEqual((code, out["room"]["hidden"]), (200, True))
        hide.assert_called_once_with("tsar", True)
        code, _ = self.request("/api/rooms/hide", {"id": "tsar", "hidden": "yes"})
        self.assertEqual(code, 400)
        self.assertEqual(hide.call_count, 1)

    DOWN = {"id": "roomb", "up": False, "occupied": False, "task_state": "Ready", "error": None}

    @mock.patch("room.server.registry.remove")
    @mock.patch("room.server.room_tasks.status", return_value=DOWN)
    @mock.patch("room.server.registry.load", return_value={"tsar": TSAR, "roomb": ROOM_B})
    def test_unregister_here_is_an_unconditional_named_refusal_that_touches_nothing(self, load, status, remove):
        """orch#144 S3: the switchboard and the Steward's room_lifecycle unregister are the only writers; this route never mutates."""
        for body in ({"id": "roomb"}, {"id": "tsar"}, {"id": "ghost"}, {"id": "Bad Id"}, {"id": "roomb", "x": 1}, {}):
            for moved in (False, True):                                      # whatever the fleet marker says
                with mock.patch.object(config, "registry_writes_moved", return_value=moved):
                    code, out = self.request("/api/rooms/unregister", body)
                self.assertEqual(code, 403, (body, moved))
                self.assertIn("moved to the switchboard", out["detail"])
                self.assertIn("room_lifecycle unregister", out["detail"])
        self.assertEqual(self.request("/api/rooms/unregister", {"id": "roomb"}, token="wrong")[0], 403)
        status.assert_not_called()
        remove.assert_not_called()

    @mock.patch("room.server.registry.load", return_value={"tsar": TSAR})
    def test_there_is_no_stop_route(self, load):
        """R13b: the operator Stop is removed; the route is unrouted (a wrong token is refused before routing, so it says nothing)."""
        self.assertEqual(self.request("/api/rooms/stop", {"id": "tsar"})[0], 404)


if __name__ == "__main__":
    unittest.main()
