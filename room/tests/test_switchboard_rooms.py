"""P21-2 / T2 (contract §4): room management at the switchboard. Every route is machine-only; a wrong-port room is refused by name
before any room_tasks call; every mutation echoes; unregister revokes both copies of the room's credential."""
import ast
import io
import json
import os
import pathlib
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

from pushbroker import policy
from room import (bundled_room, create_flow, create_steps, push_step, registry, resolve, room_tasks, scaffold, scaffold_step, steward_link, switchboard, switchboard_creds,
                  switchboard_rooms)
from room.tests.test_switchboard import FLAGS_OFF

PROJECT = "C:/p/beta" if os.name == "nt" else "/tmp/p/beta"   # absolute paths on this platform
ALPHA_PROJECT = "C:/p/alpha" if os.name == "nt" else "/tmp/p/alpha"
ALPHA_HOME = "C:/h/alpha" if os.name == "nt" else "/tmp/h/alpha"
LOCAL_HOME = "C:/local/TSaR/rooms/alpha" if os.name == "nt" else "/tmp/local/TSaR/rooms/alpha"
MACHINE = pathlib.Path("C:/machine/rooms.json") if os.name == "nt" else pathlib.Path("/tmp/machine/rooms.json")

def P(name):
    """A project path under the fixture projects root, absolute on this platform."""
    return f"C:/p/{name}" if os.name == "nt" else f"/tmp/p/{name}"

OBSERVED_COMPLETE = {"complete": True, "marker": False, "git": True, "stamp": None, "group_ok": True, "foundation": True, "missing": [], "ignore_missing": []}

ENTRY = {"id": "alpha", "display_name": "Alpha", "project_dir": ALPHA_PROJECT, "arc": "alpha", "port": 8791,
         "room_home": ALPHA_HOME, "canon_foundation": None, "hidden": False}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.home = self.root / "homes" / "alpha"
        self.copy = self.home.joinpath(*switchboard_creds.ROOM_COPY)
        self.rooms = {"alpha": dict(ENTRY, room_home=str(self.home))}
        # homes reads the live dict, so a removed row has no home: only a home passed to revoke can find the room's copy
        self.steward_home = self.root / "homes" / "steward"
        self.store = switchboard_creds.Store(self.root, registered=lambda: set(self.rooms),
                                             homes=lambda room_id: str(self.steward_home) if room_id == "steward"
                                             else self.rooms[room_id]["room_home"])
        self.store.issue_room("alpha")
        self.alpha = self.copy.read_text(encoding="ascii")
        self.tasks = mock.Mock(spec=["ensure_task", "launch", "start", "stop", "launch_restart", "status", "read_receipt", "exclusive", "remove_tasks",
                                     "proof_many"])
        self.census = []                                  # P46-21: the seat read every stop and unregister takes; the tests set what it finds
        self.tasks.proof_many.side_effect = lambda entries: {
            "controls": {"pid_seen": True, "port_135": True, "null_lines": []},
            "rooms": {entry["id"]: {"task_state": "Disabled", "helper_running": False, "listener": False, "daemons": 0, "lifecycle": [],
                                    "census": list(self.census)} for entry in entries}}
        self.tasks.launch.return_value = {"id": "beta", "launch": "launch requested"}        # P46-6: the Task step launches after it ensures
        self.tasks.remove_tasks.side_effect = lambda row: {"id": row["id"], "run": "removed", "helper": "removed"}      # P46-6: unregister takes the room's tasks down
        self.tasks.exclusive.side_effect = lambda room_id: mock.MagicMock()
        self.tasks.status.return_value = {"up": False, "occupied": False, "error": None, "task_state": "Ready"}
        self.tasks.launch_restart.return_value = {"op_id": "op1", "room_id": "alpha"}
        self.tasks.read_receipt.return_value = {"state": "ok"}
        for target, value in (("registry.load", lambda: {k: dict(v) for k, v in self.rooms.items()}),):
            patcher = mock.patch(f"room.switchboard_rooms.{target}", side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, value in (("git_root", lambda folder, run=None: folder), ("trust", lambda root, path=None, replace=None: {"trust": "set", "keys": ["hasTrustDialogAccepted"]}),
                            ("read_trusted", lambda root, path=None: True)):        # P46-14: no route test reads a git root or ~/.claude.json
            patcher = mock.patch(f"room.trust_step.{name}", side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("ensure_task", "launch", "start", "stop", "launch_restart", "status", "read_receipt", "exclusive", "remove_tasks", "proof_many"):
            patcher = mock.patch(f"room.switchboard_rooms.room_tasks.{name}", getattr(self.tasks, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.row = {"id": "alpha", "port": 8791, "up": True, "boot_id": "b1", "code_ref": "abc", "error": None}
        patcher = mock.patch("room.switchboard_rooms.switchboard.room_row", side_effect=lambda entry: dict(self.row))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("room.switchboard_rooms.credential_watch")      # a route test starts no watcher thread
        self.watch = patcher.start()
        self.addCleanup(patcher.stop)
        # P46-1: a create writes its flow record under this test's folder, stamps no real home and starts no flow watch
        patcher = mock.patch.object(create_steps, "STORE", create_flow.Store(self.root / "creates"))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(create_steps, "write_stamp")
        self.stamp = patcher.start()
        self.addCleanup(patcher.stop)
        for owner, name, value in ((create_steps, "write_marker", mock.DEFAULT), (create_steps.Registry, "_marker", lambda self, entry: {"marked": True})):
            patcher = mock.patch.object(owner, name, value)      # P46-7: no route test proves a real worktrees root
            patcher.start()
            self.addCleanup(patcher.stop)
        # P46-3: the registry step also writes a roster seed into the room home, which these tests mock; an in-memory seed store stands in
        self.seeds = {}
        for name, fake in (("write", lambda home, chairs, project, cfg: self.seeds.update({str(home): chairs}) or "ab" * 32),
                           ("load", lambda home, project, cfg: self.seeds.get(str(home)) or create_steps.roster_seed.build(
                               project, list(create_steps.roster_seed.DEFAULT_ROSTER), cfg))):
            patcher = mock.patch.object(create_steps.roster_seed, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(create_steps, "jsonstore", mock.Mock(file_sha256=lambda path: "ab" * 32))
        patcher.start()
        self.addCleanup(patcher.stop)
        # the routes' tests run the flow through the boot step; the seats, guest, remote, push and card steps talk to a live room, gh or the broker and have their own tests
        patcher = mock.patch.object(create_steps, "STEPS", {name: step for name, step in create_steps.STEPS.items()
                                                            if name not in ("seats", "guest", "remote", "push", "card")})
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(create_flow, "arm_watch")
        self.flow_watch = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(create_steps, "steward_link")          # the boot step reads the link whole unless a test says it is not
        self.links = patcher.start().Links.return_value
        self.links.paired.return_value = True
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(create_steps, "credential_pairs", return_value=[])      # no pair to judge: the link alone decides in these route tests
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(create_steps.set_boot_arm, None)
        # P21-60/62: the machine proof is a frame-owned connection plus this page's Origin. The gate stands in for the live pid read
        # (room/peer.py, tested on its own): a request carrying X-Test-Frame passes it.
        srv = self.srv = switchboard.Switchboard(port=0, credentials=self.store, flags=FLAGS_OFF,
                                      machine_gate=lambda handler: (handler.headers.get("X-Test-Frame") == "1", "not a frame process"))
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(self, method, path, body=None, token="machine", raw=None, origin=True):
        """token="machine" is the frame-owned caller; any other token (None, a room's, a wrong one) is a caller without the proof."""
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        headers = {"X-Test-Frame": "1"} if token == "machine" else {"Authorization": f"Bearer {token}"} if token else {}
        if origin:
            headers["Origin"] = self.url
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())


class Auth(Base):
    PATHS = (("POST", "/api/rooms/create"), ("POST", "/api/rooms/hide"), ("POST", "/api/rooms/unregister"),
             ("POST", "/api/rooms/configure"), ("POST", "/api/rooms/start"), ("POST", "/api/rooms/stop"),
             ("POST", "/api/rooms/restart"), ("GET", "/api/rooms/restart?id=alpha"), ("GET", "/api/projects"), ("GET", "/api/rooms/gh_account"),
             ("GET", "/api/rooms/accounts"), ("POST", "/api/rooms/create/discard"))

    def test_every_route_refuses_a_caller_without_the_frame_proof_a_room_token_and_a_wrong_token_before_any_effect(self):
        for method, path in self.PATHS:
            for token in (None, self.alpha, "x" * 40):
                with self.subTest(path=path, token=bool(token)):
                    status, body = self.call(method, path, {"id": "alpha"} if method == "POST" else None, token=token)
                    self.assertEqual(status, 401)
                    self.assertIn("machine request refused: not a frame process", body["error"])
        for name in ("ensure_task", "start", "stop", "launch_restart", "status"):
            getattr(self.tasks, name).assert_not_called()

    def test_a_write_from_the_frame_needs_this_pages_exact_origin_and_a_read_may_omit_it(self):
        for method, path in self.PATHS:
            for origin, text in ((False, "a machine write needs Origin"), ("http://127.0.0.1:8787", "the Origin is not this page's")):
                if method == "GET" and origin is False:
                    continue
                with self.subTest(path=path, origin=origin):
                    status, body = self.call(method, path, {"id": "alpha"} if method == "POST" else None, origin=False) \
                        if origin is False else self.call_with_origin(method, path, origin)
                    self.assertEqual(status, 401)
                    self.assertIn(text if method == "POST" else "the Origin is not this page's", body["error"])
        for name in ("ensure_task", "start", "stop", "launch_restart", "status"):
            getattr(self.tasks, name).assert_not_called()
        self.assertEqual(self.call("GET", "/api/projects", origin=False)[0], 200)       # a same-origin GET may omit Origin

    def call_with_origin(self, method, path, origin):
        req = urllib.request.Request(self.url + path, data=b'{"id": "alpha"}' if method == "POST" else None, method=method,
                                     headers={"X-Test-Frame": "1", "Origin": origin})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())


class Projects(Base):
    def test_the_list_carries_the_editable_row_and_the_probe_but_no_folder_paths(self):
        self.rooms["beta"] = dict(ENTRY, id="beta", display_name="Beta", port=8792, hidden=True, canon_foundation="C:/f/beta")
        with mock.patch("room.switchboard_rooms.switchboard.room_row",           # Base's probe answers as alpha for every entry
                        side_effect=lambda entry: dict(self.row, id=entry["id"], port=entry["port"])):
            status, body = self.call("GET", "/api/projects")
        self.assertEqual(status, 200)
        by_id = {row["id"]: row for row in body["projects"]}
        self.assertEqual(set(by_id), {"alpha", "beta"})                                  # a hidden room is listed too
        self.assertEqual(set(by_id["alpha"]), {"id", "display_name", "arc", "port", "hidden", "canon_foundation",
                                               "up", "boot_id", "code_ref", "error", "boot_failure"})
        self.assertEqual((by_id["beta"]["canon_foundation"], by_id["beta"]["hidden"], by_id["beta"]["up"]), ("C:/f/beta", True, True))
        text = json.dumps(body)
        self.assertNotIn("project_dir", text)
        self.assertNotIn("room_home", text)
        self.assertNotIn("C:/p/", text)

    def test_a_probe_row_with_a_boot_failure_reaches_the_page_and_one_without_carries_none(self):
        """P49-39: the page reads this list, so a field the whitelist dropped would never be seen (§0.4)."""
        failed = {"reason": "room: not booting: bad room.toml", "since": "2026-11-25T01:02:03+00:00"}
        self.rooms["beta"] = dict(ENTRY, id="beta", display_name="Beta", port=8792)
        with mock.patch("room.switchboard_rooms.switchboard.room_row",
                        side_effect=lambda entry: dict(self.row, id=entry["id"], port=entry["port"], up=False,
                                                       **({"boot_failure": failed} if entry["id"] == "beta" else {}))):
            status, body = self.call("GET", "/api/projects")
        by_id = {row["id"]: row for row in body["projects"]}
        self.assertEqual((status, by_id["beta"]["boot_failure"], by_id["alpha"]["boot_failure"]), (200, failed, None))

    def test_a_registry_that_will_not_read_is_a_named_500(self):
        with mock.patch("room.switchboard_rooms.registry.load", side_effect=registry.RegistryError("bad file")):
            status, body = self.call("GET", "/api/projects")
        self.assertEqual(status, 500)
        self.assertIn("bad file", body["error"])


class Writes(Base):
    def test_create_echoes_the_new_room_and_ensures_its_task(self):
        with mock.patch("room.switchboard_rooms.registry.create", return_value=dict(ENTRY, id="beta")) as create:
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "Beta", "project_dir": PROJECT, "scaffold": False})
        self.assertEqual((status, body["room"]["id"], body["task_error"]), (200, "beta", None))
        create.assert_called_once_with(display_name="Beta", project_dir=PROJECT, notes=[])
        self.tasks.ensure_task.assert_called_once_with("beta")

    def test_create_arms_the_boot_watcher_once_with_the_servers_credentials_and_probe_after_the_task(self):
        """orch#152: the task starts the new room without run_lifecycle, so create itself arms the credential watcher."""
        order = []
        self.tasks.ensure_task.side_effect = lambda room_id: order.append("task")
        self.watch.arm_boot.side_effect = lambda *args: order.append("arm")
        with mock.patch("room.switchboard_rooms.registry.create", return_value=dict(ENTRY, id="beta")):
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "Beta", "project_dir": PROJECT, "scaffold": False})
        self.assertEqual(status, 200)
        self.watch.arm_boot.assert_called_once_with(self.srv.credentials, self.srv.fleet_rows)
        self.assertEqual(order, ["task", "arm"])

    def test_a_task_failure_arms_nothing_since_nothing_starts_and_a_watcher_that_raises_never_fails_the_create(self):
        self.tasks.ensure_task.side_effect = RuntimeError("no scheduler")
        with mock.patch("room.switchboard_rooms.registry.create", return_value=dict(ENTRY, id="beta")):
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "Beta", "project_dir": PROJECT, "scaffold": False})
        self.assertEqual((status, body["room"]["id"], body["task_error"]), (200, "beta", "RuntimeError: no scheduler"))
        self.watch.arm_boot.assert_not_called()
        self.tasks.ensure_task.side_effect = None
        self.watch.arm_boot.side_effect = RuntimeError("no thread")
        with mock.patch("room.switchboard_rooms.registry.create", return_value=dict(ENTRY, id="gamma")):
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "Gamma", "project_dir": P("gamma"), "scaffold": False})
        self.assertEqual((status, body["room"]["id"], body["task_error"]), (200, "gamma", None))
        self.watch.arm_boot.assert_called_once()

    def test_a_refused_create_arms_nothing(self):
        body = {"display_name": "Beta", "project_dir": PROJECT, "scaffold": False}
        with mock.patch("room.scaffold.scaffold") as build:        # no scaffold runs here: a real one writes the folder and the machine canon config
            with mock.patch("room.switchboard_rooms.registry.create", side_effect=registry.RegistryError("at most 100 rooms")):
                self.assertEqual(self.call("POST", "/api/rooms/create", body)[0], 400)      # the registry refuses; no scaffold was asked
            build.assert_not_called()
            build.side_effect = scaffold.ScaffoldError("git", "git init exited 128", [], [])
            with mock.patch("room.switchboard_rooms.registry.create") as create:
                self.assertEqual(self.call("POST", "/api/rooms/create", {**body, "scaffold": True})[0], 409)
            create.assert_not_called()
        self.assertEqual(self.call("POST", "/api/rooms/create", {"display_name": "x"})[0], 400)
        self.watch.arm_boot.assert_not_called()

    def test_create_reports_a_task_failure_after_the_registry_write_and_refuses_bad_input_by_name(self):
        self.tasks.ensure_task.side_effect = RuntimeError("no scheduler")
        with mock.patch("room.switchboard_rooms.registry.create", return_value=dict(ENTRY, id="beta")):
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "Beta", "project_dir": PROJECT, "scaffold": False})
        self.assertEqual((status, body["task_error"]), (200, "RuntimeError: no scheduler"))
        self.assertEqual(self.call("POST", "/api/rooms/create", {"display_name": "x"})[0], 400)
        status, body = self.call("POST", "/api/rooms/create", {"display_name": "x", "project_dir": "y", "port": 9})
        self.assertEqual(status, 400)
        self.assertIn("does not handle ['port']", body["error"])
        with mock.patch("room.switchboard_rooms.registry.create", side_effect=registry.RegistryError("project_dir is already registered")):
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "x", "project_dir": "y", "scaffold": False})
        self.assertEqual((status, body["error"]), (400, "project_dir is already registered"))

    def test_create_with_scaffold_builds_first_and_registers_after_and_a_non_boolean_scaffold_is_a_named_400(self):
        made = {"group": "beta", "canon_group": "added", "git": "ok", "done": []}
        with mock.patch("room.scaffold.scaffold", return_value=made) as build, mock.patch("room.scaffold_step.observe", return_value=OBSERVED_COMPLETE), \
                mock.patch("room.switchboard_rooms.registry.create", return_value=dict(ENTRY, id="beta")) as create:
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "Beta", "project_dir": PROJECT, "scaffold": True})
            self.assertEqual((status, body["scaffold"]), (200, made))
            build.assert_called_once()
            self.assertEqual(build.call_args.args, (PROJECT,))
            create.assert_called_once_with(display_name="Beta", project_dir=PROJECT,
                                           canon_foundation=os.path.join(PROJECT, "canon", "foundation"), notes=[])       # P46-2: the project's own foundation
            build.reset_mock()
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "Beta", "project_dir": PROJECT, "scaffold": "yes"})
            self.assertEqual((status, body["error"]), (400, "scaffold must be true or false"))      # orch#11's reason kept: no non-literal builds anything
            build.assert_not_called()
            create.assert_called_once()                                                              # still the one call from the true create above

    def test_a_failed_scaffold_registers_nothing_and_names_the_step_and_the_files_left(self):
        err = scaffold.ScaffoldError("git", "git init exited 128", ["check", "files"], ["CLAUDE.md", ".scaffold-incomplete"])
        with mock.patch("room.scaffold.scaffold", side_effect=err), \
                mock.patch("room.switchboard_rooms.registry.create") as create:
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "Beta", "project_dir": PROJECT, "scaffold": True})
        self.assertEqual(status, 409)
        for text in ("Failed at git", "check, files", "CLAUDE.md, .scaffold-incomplete", "no room was registered"):
            self.assertIn(text, body["error"])
        create.assert_not_called()
        (create_id,) = create_steps.STORE.ids()                                       # P46-6 F5: a failed scaffold is not discarded; its record and id stay for a Resume
        self.assertEqual(body["create_id"], create_id)

    def test_create_stores_the_form_with_its_blank_git_fields_filled_from_the_existing_repo(self):
        """G120-2: git_step.fill_blanks runs once on the posted body, before new_flow, so the stored form (read by git, remote, push and Verify) carries the values."""
        body = {"display_name": "Beta", "project_dir": PROJECT, "owner": "acme"}
        stop = RuntimeError("new_flow reached")
        with mock.patch("room.switchboard_rooms.git_step.fill_blanks", side_effect=lambda form: {**form, "repo": "widgets"}) as fill, \
                mock.patch("room.switchboard_rooms.create_steps.new_flow", side_effect=stop) as new_flow:
            with self.assertRaises(RuntimeError):
                switchboard_rooms.create_core(body, self.srv.credentials, self.srv.fleet_rows)
        fill.assert_called_once_with(body)
        new_flow.assert_called_once_with({**body, "repo": "widgets"})

    def test_a_bad_display_name_with_scaffold_is_refused_by_name_before_any_scaffold_or_registry_call(self):
        with mock.patch("room.scaffold.scaffold") as build, mock.patch("room.switchboard_rooms.registry.create") as create:
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "x" * 41, "project_dir": PROJECT, "scaffold": True})
        self.assertEqual((status, body["error"]), (400, "display_name must be 1-40 characters"))
        build.assert_not_called()
        create.assert_not_called()
        self.assertEqual((create_steps.STORE.ids(), "create_id" in body), ([], False))      # P46-6 F5: nothing happened, so no record is left and no id is handed back

    def test_a_registry_refusal_after_a_scaffold_reports_the_folder_and_the_canon_group_apart(self):
        made = {"group": "beta", "canon_group": "added", "git": "ok", "done": []}
        with mock.patch("room.scaffold.scaffold", return_value=made), mock.patch("room.scaffold_step.observe", return_value=OBSERVED_COMPLETE), \
                mock.patch("room.switchboard_rooms.registry.create", side_effect=registry.RegistryError("at most 100 rooms")):
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "Beta", "project_dir": PROJECT, "scaffold": True})
        self.assertEqual(status, 409)
        for text in ("was scaffolded", "canon group 'beta': added", "no room was registered", "at most 100 rooms", "Nothing was cleaned up"):
            self.assertIn(text, body["error"])

    def test_hide_echoes_and_refuses_unknown_rooms_non_booleans_and_extra_keys(self):
        with mock.patch("room.switchboard_rooms.registry.set_hidden", return_value=dict(ENTRY, hidden=True)) as hidden:
            status, body = self.call("POST", "/api/rooms/hide", {"id": "alpha", "hidden": True})
        self.assertEqual((status, body["room"]["hidden"]), (200, True))
        hidden.assert_called_once_with("alpha", True)
        self.assertEqual(self.call("POST", "/api/rooms/hide", {"id": "alpha", "hidden": "yes"})[0], 400)
        self.assertEqual(self.call("POST", "/api/rooms/hide", {"id": "nope", "hidden": True})[0], 404)
        self.assertEqual(self.call("POST", "/api/rooms/hide", {"id": "alpha", "hidden": True, "x": 1})[0], 400)
        self.assertEqual(self.call("POST", "/api/rooms/hide", raw=b"not json")[0], 400)

    def test_configure_takes_the_registry_fields_only_and_says_when_canon_applies(self):
        with mock.patch("room.switchboard_rooms.registry.preflight_configure", return_value=("New", None)), \
             mock.patch("room.switchboard_rooms.registry.configure", return_value=dict(ENTRY, display_name="New")) as configure:
            status, body = self.call("POST", "/api/rooms/configure", {"id": "alpha", "display_name": "New", "canon_foundation": None})
        self.assertEqual((status, body["room"]["display_name"], body["canon_effect"]), (200, "New", "next ignition"))
        configure.assert_called_once_with("alpha", "New", None)
        status, body = self.call("POST", "/api/rooms/configure",
                                 {"id": "alpha", "display_name": "New", "canon_foundation": None, "theme_color": "#fff"})
        self.assertEqual(status, 400)
        self.assertIn("does not handle ['theme_color']", body["error"])


class Unregister(Base):
    def test_tsar_and_unknown_rooms_are_refused(self):
        self.rooms["tsar"] = dict(ENTRY, id="tsar")
        self.assertEqual(self.call("POST", "/api/rooms/unregister", {"id": "tsar"})[0], 403)
        self.assertEqual(self.call("POST", "/api/rooms/unregister", {"id": "nope"})[0], 404)

    def test_a_room_not_provably_down_is_refused_and_the_registry_is_untouched(self):
        for status in ({"up": True, "occupied": True, "error": None, "task_state": "Running"},
                       {"up": False, "occupied": True, "error": None, "task_state": "Ready"},
                       {"up": False, "occupied": False, "error": "boom", "task_state": "Ready"},
                       {"up": False, "occupied": False, "error": None, "task_state": "Running"},
                       {"up": False, "occupied": False, "error": None, "task_state": "Queued"},
                       {"up": False, "occupied": False, "error": None, "task_state": "Unknown"},
                       {"up": False, "occupied": False, "error": None, "task_state": None},
                       {"up": False, "occupied": False, "error": None}):
            self.tasks.status.return_value = status
            with mock.patch("room.switchboard_rooms.registry.remove") as remove:
                code, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
            self.assertEqual(code, 409)
            self.assertIn("not provably down", body["error"])
            remove.assert_not_called()
        self.assertTrue(self.store.room(self.alpha))

    def refused_unregister(self, why):
        with mock.patch("room.switchboard_rooms.registry.remove") as remove:
            code, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
        self.assertEqual(code, 409, body)
        remove.assert_not_called()
        self.assertTrue(self.store.room(self.alpha))                         # nothing was revoked either
        self.assertIn(why, body["error"])

    def test_a_room_with_a_seat_process_still_running_is_refused_by_name_and_nothing_changes(self):
        """P46-21: the room_tasks status says down, but a shim and a claude survive the stop: unregister refuses, it never ends them."""
        self.census = [{"pid": 10, "name": "python.exe", "created": 4, "shape": "shim"}, {"pid": 11, "name": "claude.exe", "created": 5, "shape": "claude"}]
        self.refused_unregister("still has seat processes running (python.exe 10, claude.exe 11); Stop the room first")

    def test_a_recorded_codex_app_server_that_is_live_refuses_the_unregister_too(self):
        (self.home / "state").mkdir(parents=True, exist_ok=True)
        (self.home / "state" / "codex_appservers.json").write_text(json.dumps({"7.8": {"pid": 7, "created": 8}}), encoding="utf-8")
        with mock.patch("room.room_stop.identity_state", return_value="live"):
            self.refused_unregister("Codex app-server 7")

    def test_an_unreadable_seat_read_refuses_the_unregister_and_is_never_an_empty_answer(self):
        self.tasks.proof_many.side_effect = room_tasks.RoomTaskError("the process read failed")
        self.refused_unregister("its seat processes could not be read (the process read failed)")
        self.tasks.proof_many.side_effect = lambda entries: {"controls": {"pid_seen": True, "port_135": False, "null_lines": []},
                                                              "rooms": {"alpha": {"census": []}}}
        self.refused_unregister("a positive control is missing")
        (self.home / "state").mkdir(parents=True, exist_ok=True)
        self.tasks.proof_many.side_effect = lambda entries: {"controls": {"pid_seen": True, "port_135": True, "null_lines": []},
                                                              "rooms": {"alpha": {"census": []}}}
        (self.home / "state" / "codex_appservers.json").write_text("not json", encoding="utf-8")
        self.refused_unregister("ledger will not read")

    def test_unregister_removes_the_row_deletes_the_token_file_and_the_token_no_longer_works(self):
        def remove(room_id):
            return self.rooms.pop(room_id)
        with mock.patch("room.switchboard_rooms.registry.remove", side_effect=remove):
            status, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
        self.assertEqual((status, body["room"]["id"], body["credential"]), (200, "alpha", "revoked"))
        self.assertFalse((self.root / "room" / "alpha.token").exists())
        self.assertFalse(self.copy.exists())                                 # the room's own copy goes too, found by the removed row's home
        self.assertIsNone(self.store.room(self.alpha))
        self.assertNotIn(self.alpha, json.dumps(body))
        self.assertIsNone(body["created"])                                   # no create stamp in the home: no Create made this room

    def unregistering(self, stamp, retire):
        """unregister_retiring on alpha, its home stamped with `stamp` (None: no stamp file), create_discard.retire replaced by `retire`."""
        if stamp is not None:
            self.home.mkdir(parents=True, exist_ok=True)
            (self.home / create_steps.STAMP).write_text(json.dumps({"create_id": stamp}), encoding="utf-8")
        with mock.patch("room.switchboard_rooms.registry.remove", side_effect=lambda room_id: self.rooms.pop(room_id)), \
                mock.patch.object(switchboard_rooms.create_discard, "retire", retire):
            return switchboard_rooms.unregister_retiring(types.SimpleNamespace(credentials=self.store), "alpha")

    def test_the_unregister_of_a_create_made_room_retires_its_folder_with_the_servers_deps_and_answers_created(self):
        retire = mock.Mock(return_value={"create_id": "a" * 32, "outcome": "discarded", "retired": True})
        answer = self.unregistering("a" * 32, retire)
        self.assertEqual((answer["room"]["id"], answer["credential"], answer["created"]), ("alpha", "revoked", retire.return_value))
        store, create_id, deps = retire.call_args.args
        self.assertEqual((store, create_id, deps.trash, deps.unregister is not None), (create_steps.STORE, "a" * 32, switchboard_rooms._trash_folder, True))

    def test_a_room_no_create_made_is_never_retired(self):
        for stamp in (None, "not-a-create-id", "A" * 32):
            with self.subTest(stamp=stamp):
                self.rooms["alpha"] = dict(ENTRY, room_home=str(self.home))
                retire = mock.Mock()
                self.assertIsNone(self.unregistering(stamp, retire)["created"])
                retire.assert_not_called()

    def test_a_retire_the_unregister_could_not_finish_never_undoes_it_and_the_answer_names_why(self):
        retire = mock.Mock(side_effect=create_flow.StepError(409, "this create did not finish green; Discard it instead"))
        answer = self.unregistering("b" * 32, retire)
        self.assertEqual((answer["room"]["id"], answer["created"]),
                         ("alpha", {"create_id": "b" * 32, "refused": "this create did not finish green; Discard it instead", "status": 409}))
        self.assertNotIn("alpha", self.rooms)
        self.assertIn("files kept", answer["note"])                          # nothing moved: the unregister's own note stands
        self.rooms["alpha"] = dict(ENTRY, room_home=str(self.home))
        for status in (503, 500):                                            # the status rides beside the message: a 503 may pass on a repeat, a 500 may follow an effect
            self.rooms["alpha"] = dict(ENTRY, room_home=str(self.home))
            torn = self.unregistering("b" * 32, mock.Mock(side_effect=create_flow.StepError(status, f"step said {status}")))
            self.assertEqual(torn["created"], {"create_id": "b" * 32, "refused": f"step said {status}", "status": status})

    def test_the_note_says_the_project_folder_moved_only_when_it_did(self):
        moved = mock.Mock(return_value={"create_id": "a" * 32, "folder": {"outcome": "trashed", "entry": "p.1", "request": "r1"}})
        answer = self.unregistering("a" * 32, moved)
        self.assertIn("the project folder was moved to the Steward's trash", answer["note"])
        self.assertNotIn("files kept", answer["note"])
        self.rooms["alpha"] = dict(ENTRY, room_home=str(self.home))                 # moved, but its request did not file: the note promises none
        unfiled = self.unregistering("a" * 32, mock.Mock(return_value={"create_id": "a" * 32, "folder": {"outcome": "trashed", "entry": "p.1", "unfiled": "no broker"}}))
        self.assertIn("moved to the Steward's trash (see `created`", unfiled["note"])
        self.assertNotIn("was filed", unfiled["note"])
        self.rooms["alpha"] = dict(ENTRY, room_home=str(self.home))
        for folder in ({"outcome": "gone"}, {"outcome": "refused", "reason": "x"}, None):
            self.rooms["alpha"] = dict(ENTRY, room_home=str(self.home))
            kept = self.unregistering("a" * 32, mock.Mock(return_value={"create_id": "a" * 32, "folder": folder}))
            self.assertIn("files kept", kept["note"])

    def test_unregister_takes_the_removed_rows_run_task_and_helper_down_and_answers_what_each_became(self):
        removed = dict(self.rooms["alpha"])
        with mock.patch("room.switchboard_rooms.registry.remove", return_value=removed):
            status, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
        self.assertEqual((status, body["tasks"]), (200, {"id": "alpha", "run": "removed", "helper": "removed"}))
        self.tasks.remove_tasks.assert_called_once_with(removed)                  # the row the registry gave back, not a fresh read
        self.assertIn("`tasks`", body["note"])

    def test_a_task_removal_that_fails_never_undoes_the_unregister_and_the_answer_says_not_removed(self):
        for exc in (room_tasks.RoomTaskError("the run task is Running"), OSError("powershell gone"), ValueError("bad row")):
            with self.subTest(exc=type(exc).__name__), mock.patch("room.switchboard_rooms.registry.remove", return_value=dict(self.rooms["alpha"])):
                self.tasks.remove_tasks.side_effect = exc
                status, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
            self.assertEqual(status, 200)
            self.assertEqual((body["room"]["id"], body["tasks"]["run"], body["tasks"]["helper"]), ("alpha", f"NOT removed: {exc}", f"NOT removed: {exc}"))

    def test_a_refused_unregister_removes_no_task(self):
        self.tasks.status.return_value = {"up": True, "occupied": True, "error": None, "task_state": "Running"}
        self.assertEqual(self.call("POST", "/api/rooms/unregister", {"id": "alpha"})[0], 409)
        self.tasks.remove_tasks.assert_not_called()

    def test_a_disabled_or_taskless_room_that_is_down_can_be_unregistered(self):
        for state in ("Disabled", "Missing"):
            self.tasks.status.return_value = {"up": False, "occupied": False, "error": None, "task_state": state}
            with mock.patch("room.switchboard_rooms.registry.remove", return_value=dict(self.rooms["alpha"])) as remove:
                self.assertEqual(self.call("POST", "/api/rooms/unregister", {"id": "alpha"})[0], 200, state)
            remove.assert_called_once_with("alpha")

    def gone_row(self):
        row = self.rooms.pop("alpha")                                     # the room left the registry before anything proved its cleanup
        return {"id": row["id"], "port": row["port"], "room_home": row["room_home"], "project_dir": row["project_dir"]}

    def test_the_cleanup_of_a_room_already_gone_is_confirmed_from_the_receipts_row_in_unregister_cores_words(self):
        row = self.gone_row()
        answer = switchboard_rooms._confirm_gone(self.store, row)
        self.assertEqual(answer, {"tasks": {"id": "alpha", "run": "removed", "helper": "removed"}, "credential": "revoked",
                                  "steward_link": {"room": "alpha", "state": "revoked", "left": []}})
        self.tasks.remove_tasks.assert_called_once_with(row)
        self.assertFalse(self.copy.exists())                              # the room's own copy goes too, found by the receipt's home
        self.assertIsNone(self.store.room(self.alpha))
        self.assertNotIn(self.alpha, json.dumps(answer))
        self.assertEqual(switchboard_rooms._confirm_gone(self.store, row)["credential"], "absent")        # idempotent

    def test_a_registered_room_or_an_unreadable_registry_is_refused_before_anything_is_touched(self):
        row = dict(self.rooms["alpha"])
        with self.assertRaises(switchboard_rooms.Refusal) as caught:
            switchboard_rooms._confirm_gone(self.store, row)
        self.assertEqual(caught.exception.status, 409)
        with mock.patch("room.switchboard_rooms.registry.load", side_effect=registry.RegistryError("bad")), \
                self.assertRaises(switchboard_rooms.Refusal) as caught:
            switchboard_rooms._confirm_gone(self.store, row)
        self.assertEqual(caught.exception.status, 503)
        self.tasks.remove_tasks.assert_not_called()
        self.assertTrue(self.copy.exists())

    def test_a_part_that_cannot_be_confirmed_is_named_in_the_answer_never_raised(self):
        row = self.gone_row()
        self.tasks.remove_tasks.side_effect = room_tasks.RoomTaskError("the run task is Running")
        with mock.patch.object(steward_link.Links, "revoke", side_effect=switchboard_creds.CredentialError("held")):
            answer = switchboard_rooms._confirm_gone(self.store, row)
        self.assertEqual((answer["tasks"]["run"], answer["steward_link"]), ("NOT removed: the run task is Running", {"state": "NOT revoked: held", "left": []}))
        self.assertEqual(answer["credential"], "revoked")

    def test_the_discard_wires_the_gone_room_confirmation_to_the_servers_credentials(self):
        server = types.SimpleNamespace(credentials=self.store)
        with mock.patch.object(switchboard_rooms.create_discard, "discard") as discard, \
                mock.patch.object(switchboard_rooms, "_confirm_gone", return_value={"tasks": {}}) as confirm:
            switchboard_rooms.create_discard_core(server, "a" * 32)
            self.assertEqual(discard.call_args.args[2].confirm({"id": "alpha"}), {"tasks": {}})
        confirm.assert_called_once_with(self.store, {"id": "alpha"})

    def test_the_discard_wires_the_home_delete_request_to_the_servers_broker(self):
        server = types.SimpleNamespace(credentials=self.store)
        with mock.patch.object(switchboard_rooms.create_discard, "discard") as discard, \
                mock.patch.object(switchboard_rooms, "_request_home_delete", return_value={"id": "r"}) as request:
            switchboard_rooms.create_discard_core(server, "a" * 32)
            self.assertEqual(discard.call_args.args[2].home_request(ALPHA_HOME, "a" * 32), {"id": "r"})
        request.assert_called_once_with(server, ALPHA_HOME, "a" * 32)

    def test_the_home_delete_request_is_filed_as_the_steward_on_the_hosts_broker_or_refuses_by_name(self):
        broker = mock.Mock()
        broker.file_home_once.return_value = {"id": "r", "ask": "room:1"}
        up = types.SimpleNamespace(host=types.SimpleNamespace(delete_broker=lambda: broker))
        self.assertEqual(switchboard_rooms._request_home_delete(up, ALPHA_HOME, "a" * 32), {"id": "r", "ask": "room:1"})
        broker.file_home_once.assert_called_once_with(switchboard_rooms.roomconfig.STEWARD_ID, ALPHA_HOME, "a" * 32)
        for server in (types.SimpleNamespace(), types.SimpleNamespace(host=types.SimpleNamespace(delete_broker=lambda: None))):
            with self.assertRaisesRegex(RuntimeError, "not running here"):
                switchboard_rooms._request_home_delete(server, ALPHA_HOME, "a" * 32)

    def test_an_unreadable_registry_is_a_named_503_not_a_generic_500(self):
        with mock.patch("room.switchboard_rooms.registry.load", side_effect=registry.RegistryError("rooms.json is not valid")):
            for path, body in (("/api/rooms/unregister", {"id": "alpha"}), ("/api/rooms/hide", {"id": "alpha", "hidden": True}),
                               ("/api/rooms/start", {"id": "alpha"})):
                status, answer = self.call("POST", path, body)
                self.assertEqual(status, 503, path)
                self.assertIn("room registry will not read", answer["error"])
                self.assertIn("rooms.json is not valid", answer["error"])

    def link_files(self):
        """alpha's four steward link files, written as Links.enroll writes them."""
        folder = self.steward_home / "state" / steward_link.LINK_DIR
        paths = {"steward_in": folder / "alpha.in", "steward_out": folder / "alpha.out",
                 "room_in": self.home.joinpath(*steward_link.ROOM_IN), "room_out": self.home.joinpath(*steward_link.ROOM_OUT)}
        for path in paths.values():
            switchboard_creds.Store._write_new(path, "t" * 43)
        return paths

    def locked(self, *held):
        """Path.unlink refuses the given paths and works for the rest."""
        real = pathlib.Path.unlink

        def unlink(path, *args, **kwargs):
            if path in held:
                raise PermissionError("locked")
            return real(path, *args, **kwargs)
        return mock.patch.object(pathlib.Path, "unlink", unlink)

    def test_unregister_revokes_the_steward_link_and_a_re_registered_id_inherits_nothing(self):
        """P23-26: the link files outlive the row unless unregister revokes them, and a re-registered id would honor the old tokens."""
        paths = self.link_files()
        token = paths["steward_in"].read_text(encoding="ascii")
        self.assertEqual(steward_link.verify_event(token, self.steward_home / "state"), "alpha")
        with mock.patch("room.switchboard_rooms.registry.remove", side_effect=lambda room_id: self.rooms.pop(room_id)):
            status, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
        self.assertEqual((status, body["steward_link"]), (200, {"room": "alpha", "state": "revoked", "left": []}))
        self.assertFalse(any(path.exists() for path in paths.values()))
        self.rooms["alpha"] = dict(ENTRY, room_home=str(self.home))               # the same id registered again
        self.assertIsNone(steward_link.verify_event(token, self.steward_home / "state"))
        self.assertFalse(steward_link.check_in(token, self.home))

    def test_a_steward_link_verifier_that_will_not_go_refuses_the_unregister_and_the_row_stays(self):
        paths = self.link_files()
        for stuck in ("steward_in", "room_in"):
            with self.subTest(stuck=stuck), mock.patch("room.switchboard_rooms.registry.remove") as remove, \
                 self.locked(paths[stuck]):
                status, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
            self.assertEqual(status, 409)
            self.assertIn(f"verifier did not go ({stuck})", body["error"])
            remove.assert_not_called()
            self.assertTrue(self.store.room(self.alpha))                         # the credential is untouched too

    def test_a_presenter_left_behind_is_reported_not_refused(self):
        paths = self.link_files()
        with mock.patch("room.switchboard_rooms.registry.remove", side_effect=lambda room_id: self.rooms.pop(room_id)), \
             self.locked(paths["steward_out"]):
            status, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
        self.assertEqual((status, body["steward_link"]["state"], body["steward_link"]["left"]), (200, "partly revoked", ["steward_out"]))

    def test_an_owner_with_peers_is_refused_before_its_steward_link_is_touched(self):
        """P23-26 f-r F1: registry.remove refuses the owner of a shared project folder, but only after the link was revoked."""
        paths = self.link_files()
        self.rooms["beta"] = dict(ENTRY, id="beta", arc="beta", port=8792, room_home=str(self.root / "homes" / "beta"))
        with mock.patch("room.switchboard_rooms.registry.remove") as remove:
            status, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
        self.assertEqual(status, 409)
        self.assertIn("alpha is the designated owner of its project folder; unregister its peers first: beta", body["error"])
        self.assertNotIn("already revoked", body["error"])
        remove.assert_not_called()
        self.assertTrue(all(path.exists() for path in paths.values()))             # all four link files intact
        self.assertTrue(self.store.room(self.alpha))

    def test_a_remove_that_fails_after_the_link_went_says_so(self):
        for exc, code, said in ((registry.RegistryError("rooms.json changed"), 409, "rooms.json changed"),
                                (OSError("disk full"), 500, "room registry was not written: disk full")):
            paths = self.link_files()
            with self.subTest(exc=type(exc).__name__), mock.patch("room.switchboard_rooms.registry.remove", side_effect=exc):
                status, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
            self.assertEqual(status, code)
            self.assertIn(said, body["error"])
            self.assertIn("Its steward link was already revoked; the row remains or is unconfirmed", body["error"])
            self.assertFalse(any(path.exists() for path in paths.values()))

    def test_a_failed_token_delete_is_named_in_the_echo_and_the_removal_stands(self):
        def remove(room_id):
            return self.rooms.pop(room_id)
        with mock.patch("room.switchboard_rooms.registry.remove", side_effect=remove), \
             self.locked(self.root / "room" / "alpha.token", self.copy):
            status, body = self.call("POST", "/api/rooms/unregister", {"id": "alpha"})
        self.assertEqual(status, 200)
        self.assertIn("NOT revoked", body["credential"])
        self.assertIn("PermissionError", body["credential"])
        self.assertIsNone(self.store.room(self.alpha))                       # registry membership already closes it


class Lifecycle(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("room.switchboard_rooms.switchboard_drain.drain", return_value=[])     # the drain has its own module tests
        self.drain = patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_stop_drains_the_seats_before_the_listener_and_a_refused_drain_leaves_it_up(self):
        """P45-10 (orch#340): a live room's seats stop first; a seat that won't makes a named 409 and room_tasks.stop never runs."""
        order = []
        self.drain.side_effect = lambda room_id: order.append(("drain", room_id))
        self.tasks.stop.side_effect = lambda room_id: order.append(("stop", room_id))
        self.proof(True)
        self.assertEqual(self.call("POST", "/api/rooms/stop", {"id": "alpha"})[0], 200)
        self.assertEqual(order, [("drain", "alpha"), ("stop", "alpha")])
        self.tasks.stop.reset_mock()
        self.drain.side_effect = switchboard_rooms.switchboard_drain.DrainRefused("Stop did not shut room alpha down. oc: still running")
        status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
        self.assertEqual(status, 409)
        self.assertIn("oc: still running", body["error"])
        self.tasks.stop.assert_not_called()

    def test_a_room_that_is_not_answering_is_not_drained(self):
        self.row["up"] = False
        self.proof(True)
        self.assertEqual(self.call("POST", "/api/rooms/stop", {"id": "alpha"})[0], 200)
        self.drain.assert_not_called()

    def test_start_and_restart_echo_and_call_room_tasks_once(self):
        status, body = self.call("POST", "/api/rooms/start", {"id": "alpha"})
        self.assertEqual((status, body["room"]["id"]), (200, "alpha"))
        self.tasks.start.assert_called_once_with("alpha")
        status, body = self.call("POST", "/api/rooms/restart", {"id": "alpha"})
        self.assertEqual((status, body["restarting"], body["op_id"], body["room"]["id"]), (202, True, "op1", "alpha"))
        self.tasks.launch_restart.assert_called_once_with("alpha")

    def proof(self, stopped, why="task Disabled, port refuses, no daemon", record=None):
        def prove(rows, entries):
            if record is not None:
                record.append("proof")          # where the proof ran, relative to the lock
            return [{"id": "alpha", "stopped": stopped, "stopped_why": why}]
        patcher = mock.patch("room.switchboard_rooms.switchboard.prove_stopped", side_effect=prove)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_stop_stops_then_proves_under_one_lock_and_echoes_the_proof(self):
        """P45-9 (owner room:955753): the operator Stop returns on the listener-pid stop (room_tasks.ps1), not R13b's command-line match."""
        held = []
        self.proof(True, record=held)
        lock = mock.MagicMock()
        lock.__enter__.side_effect = lambda *a: held.append("in")
        lock.__exit__.side_effect = lambda *a: held.append("out")
        self.tasks.exclusive.side_effect = lambda room_id: lock
        self.tasks.stop.side_effect = lambda room_id: held.append("stop")
        status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
        self.assertEqual((status, body["room"]["id"], body["stopped"], body["proof"]), (200, "alpha", True, "task Disabled, port refuses, no daemon"))
        self.tasks.stop.assert_called_once_with("alpha")
        self.assertEqual(held, ["in", "stop", "proof", "out"])
        self.assertIn("stop", switchboard_rooms.DONE)

    def census_of(self, **mine):
        """The seat read of a room whose daemon is gone, with a shim and a claude left behind; `mine` overrides its row."""
        self.census = [{"pid": 10, "name": "python.exe", "created": 4, "shape": "shim"}, {"pid": 11, "name": "claude.exe", "created": 5, "shape": "claude"}]
        base = self.tasks.proof_many.side_effect

        def read(entries):
            got = base(entries)
            got["rooms"]["alpha"].update(mine)
            return got
        self.tasks.proof_many.side_effect = read

    def test_a_stop_ends_the_surviving_seats_between_the_stop_and_the_proof_and_echoes_what_it_did(self):
        """P46-21 (orch#373): the kill is one step over the census, after room_tasks.stop and before the fresh proof, under the same lock."""
        order = []
        self.census_of()
        self.tasks.stop.side_effect = lambda room_id: order.append("stop")
        self.proof(True, record=order)

        def end(pid, created, wait_s=5.0, slack=0):
            order.append(("end", pid, created, slack))
            return "stopped"
        with mock.patch("room.room_stop.shim.end_by_identity", side_effect=end):
            status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
        self.assertEqual(status, 200, body)
        self.assertEqual(order, ["stop", ("end", 10, 4, switchboard_rooms.room_stop.WMI_SLACK_TICKS),
                                 ("end", 11, 5, switchboard_rooms.room_stop.WMI_SLACK_TICKS), "proof"])
        self.assertEqual(body["seats_ended"], ["python.exe 10 (shim): stopped", "claude.exe 11 (claude): stopped"])
        self.assertIs(body["stopped"], True)

    def test_a_clean_stop_ends_nothing_and_adds_no_seats_key(self):
        self.proof(True)
        with mock.patch("room.room_stop.shim.end_by_identity") as end:
            status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
        self.assertEqual(status, 200)
        end.assert_not_called()
        self.assertNotIn("seats_ended", body)

    def test_nothing_is_ended_while_a_listener_or_daemon_remains_and_the_proof_still_decides(self):
        self.census_of(listener=True)
        self.proof(False, "something listens on port 8791")
        with mock.patch("room.room_stop.shim.end_by_identity") as end:
            status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
        end.assert_not_called()
        self.assertEqual(status, 409)
        self.assertIn("seat processes were not ended: a listener, a daemon or a lifecycle operation is still there", body["error"])

    def test_a_seat_that_will_not_end_is_named_in_the_409_and_a_kill_outcome_is_never_the_proof(self):
        self.census_of()
        self.proof(False, "a process names its chairs folder (python.exe 10)")
        with mock.patch("room.room_stop.shim.end_by_identity", return_value="NOT stopped: TerminateProcess failed, Windows error 5"):
            status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
        self.assertEqual(status, 409)
        self.assertIn("seat processes: python.exe 10 (shim): NOT stopped: TerminateProcess failed", body["error"])
        self.assertNotIn("stopped", body)

    def test_an_unreadable_seat_read_is_a_named_409_even_when_the_fresh_proof_reads_green(self):
        """Orch GO 1038540 (b): a failed read rules no survivor out, so Stop never answers `stopped` on it."""
        self.proof(True)
        for why, fail in (("the process read failed", room_tasks.RoomTaskError("the process read failed")), ("bad ledger", ValueError("bad ledger"))):
            with self.subTest(why=why):
                self.tasks.proof_many.side_effect = fail
                status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
                self.assertEqual(status, 409, body)
                self.assertIn(f"its seat processes could not be read ({why}); none was ended", body["error"])
                self.assertNotIn("stopped", body)

    def test_a_stop_whose_proof_fails_is_a_named_409_and_never_a_stopped_echo(self):
        self.proof(False, "a Claude pane is still running")
        status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
        self.assertEqual(status, 409)
        self.assertIn("not proved stopped", body["error"])
        self.assertIn("a Claude pane is still running", body["error"])
        self.assertNotIn("stopped", body)

    def test_a_stop_the_task_helper_refuses_is_a_409_and_proves_nothing(self):
        self.tasks.stop.side_effect = room_tasks.RoomTaskError("port 8791 listener changed before room alpha could be stopped")
        with mock.patch("room.switchboard_rooms.switchboard.prove_stopped") as proved:
            status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
        self.assertEqual(status, 409)
        self.assertIn("listener changed", body["error"])
        proved.assert_not_called()

    def test_a_stop_on_the_stewards_own_port_is_refused_before_anything_is_stopped(self):
        self.rooms["alpha"]["port"] = switchboard_rooms.service.PORT
        status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
        self.assertEqual(status, 409)
        self.assertIn("cannot be stopped", body["error"])
        self.tasks.stop.assert_not_called()

    def test_stop_refuses_an_unknown_room_and_an_unhandled_key_by_name(self):
        self.assertEqual(self.call("POST", "/api/rooms/stop", {"id": "nope"})[0], 404)
        status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha", "force": True})
        self.assertEqual(status, 400)
        self.assertIn("force", body["error"])
        self.tasks.stop.assert_not_called()

    def test_a_port_that_answers_as_another_room_is_not_stopped(self):
        self.row["error"] = "port 8791 reports room_id 'other', expected 'alpha'"
        status, body = self.call("POST", "/api/rooms/stop", {"id": "alpha"})
        self.assertEqual(status, 409)
        self.assertIn("reports room_id 'other'", body["error"])
        self.tasks.stop.assert_not_called()

    def test_a_start_on_the_stewards_own_port_is_refused_before_anything_is_launched(self):
        self.rooms["alpha"]["port"] = switchboard_rooms.service.PORT
        status, body = self.call("POST", "/api/rooms/start", {"id": "alpha"})
        self.assertEqual(status, 409)
        self.assertIn("own port", body["error"])
        self.tasks.start.assert_not_called()

    def test_an_accepted_start_arms_the_credential_watcher_once(self):
        self.watch.arm_start.assert_not_called()
        self.assertEqual(self.call("POST", "/api/rooms/start", {"id": "alpha"})[0], 200)
        self.watch.arm_start.assert_called_once_with("alpha", 8791, self.store, self.srv.fleet_rows)     # the builtin Steward's row too
        self.watch.arm_restart.assert_not_called()

    def test_an_accepted_restart_arms_the_watcher_with_its_op_id_and_the_boot_it_was_on(self):
        self.assertEqual(self.call("POST", "/api/rooms/restart", {"id": "alpha"})[0], 202)
        self.watch.arm_restart.assert_called_once_with("alpha", 8791, "op1", "b1", self.store, self.srv.fleet_rows)
        self.watch.arm_start.assert_not_called()

    def test_a_room_that_was_down_restarts_with_no_boot_to_exclude(self):
        self.row.update(up=False, boot_id=None)
        self.call("POST", "/api/rooms/restart", {"id": "alpha"})
        self.assertIsNone(self.watch.arm_restart.call_args.args[3])

    def test_a_refused_start_or_restart_arms_nothing(self):
        self.tasks.start.side_effect = room_tasks.RoomTaskError("room alpha has a lifecycle operation in flight")
        self.tasks.launch_restart.side_effect = room_tasks.RoomTaskError("restart helper is already running")
        self.assertEqual(self.call("POST", "/api/rooms/start", {"id": "alpha"})[0], 409)
        self.assertEqual(self.call("POST", "/api/rooms/restart", {"id": "alpha"})[0], 409)
        self.watch.arm_start.assert_not_called()
        self.watch.arm_restart.assert_not_called()

    def test_a_watcher_that_cannot_be_armed_never_fails_the_accepted_write(self):
        self.watch.arm_start.side_effect = RuntimeError("C:/secret/path")
        self.watch.arm_restart.side_effect = RuntimeError("C:/secret/path")
        self.assertEqual(self.call("POST", "/api/rooms/start", {"id": "alpha"})[0], 200)
        status, body = self.call("POST", "/api/rooms/restart", {"id": "alpha"})
        self.assertEqual((status, body["op_id"]), (202, "op1"))

    def test_a_port_that_is_not_provably_this_room_is_refused_by_name_before_any_room_tasks_call(self):
        self.row["error"] = "port 8791 reports room_id 'other', expected 'alpha'"
        for action in ("start", "restart"):
            status, body = self.call("POST", f"/api/rooms/{action}", {"id": "alpha"})
            self.assertEqual(status, 409)
            self.assertIn("reports room_id 'other', expected 'alpha'", body["error"])
        for name in ("start", "launch_restart"):
            getattr(self.tasks, name).assert_not_called()

    def test_a_room_that_is_simply_down_may_be_started(self):
        self.row.update(up=False, error=None)
        self.assertEqual(self.call("POST", "/api/rooms/start", {"id": "alpha"})[0], 200)
        self.tasks.start.assert_called_once_with("alpha")

    def test_a_probe_timeout_is_unknown_so_start_and_restart_pass_it_to_the_task_helpers(self):
        """orch#81: Windows can take over a second to refuse a closed port, so a never-started room timed out its own precheck. This pins the
        ROUTE's dispatch only: that the helpers then refuse a wrong or live occupant, and that IgnoreNew suppresses a second launch of a
        Running task, belong to room_tasks.ps1 and are not proved here."""
        self.row.update(up=False, boot_id=None, error="port 8791 gave no answer within 1 s", unanswered=True)
        self.assertEqual(self.call("POST", "/api/rooms/start", {"id": "alpha"})[0], 200)
        self.tasks.start.assert_called_once_with("alpha")
        self.watch.arm_start.assert_called_once()
        status, body = self.call("POST", "/api/rooms/restart", {"id": "alpha"})
        self.assertEqual((status, body["restarting"]), (202, True))
        self.assertIsNone(self.watch.arm_restart.call_args.args[3])

    def test_an_unreadable_answer_without_the_timeout_mark_still_refuses_a_start(self):
        self.row.update(error="port 8791 answered without a readable room identity: reset")
        self.assertEqual(self.call("POST", "/api/rooms/start", {"id": "alpha"})[0], 409)
        self.tasks.start.assert_not_called()

    def test_a_refusal_is_logged_with_the_route_status_and_reason_and_no_body(self):
        self.row["error"] = "port 8791 reports room_id 'other', expected 'alpha'"
        with mock.patch("sys.stdout", io.StringIO()) as out:
            self.call("POST", "/api/rooms/start", {"id": "alpha"})
        line = out.getvalue()
        self.assertIn("rooms refused /api/rooms/start 409: room alpha is not provably on its port", line)
        self.assertNotIn('"id"', line)

    def test_task_failures_are_named_and_unknown_rooms_and_extra_keys_refuse(self):
        self.tasks.start.side_effect = room_tasks.RoomTaskError("room alpha has a lifecycle operation in flight")
        status, body = self.call("POST", "/api/rooms/start", {"id": "alpha"})
        self.assertEqual((status, body["error"]), (409, "room alpha has a lifecycle operation in flight"))
        self.assertEqual(self.call("POST", "/api/rooms/start", {"id": "nope"})[0], 404)
        self.assertEqual(self.call("POST", "/api/rooms/start", {"id": "alpha", "force": True})[0], 400)
        self.assertEqual(self.call("POST", "/api/rooms/start", {"id": "../x"})[0], 400)

    def test_the_restart_receipt_reads_the_receipt_and_what_answers_now(self):
        with mock.patch("room.switchboard_rooms.local_http.identity", return_value={"room_id": "alpha", "boot_id": "b2"}):
            status, body = self.call("GET", "/api/rooms/restart?id=alpha")
        self.assertEqual((status, body), (200, {"receipt": {"state": "ok"}, "live": {"room_id": "alpha", "boot_id": "b2"}}))
        with mock.patch("room.switchboard_rooms.local_http.identity", side_effect=OSError("down")):
            self.assertIsNone(self.call("GET", "/api/rooms/restart?id=alpha")[1]["live"])
        self.assertEqual(self.call("GET", "/api/rooms/restart?id=nope")[0], 404)


class MoveHome(Base):
    """P36-17: move_home_core's order, its restores and its refusals, with every effect faked (registry.move_home and room_tasks have
    their own tests)."""
    OLD, NEW = ALPHA_HOME, LOCAL_HOME

    def setUp(self):
        super().setUp()
        self.real_proved = switchboard_rooms._proved_stopped
        self.calls = []
        self.proof = (True, "proved")
        self.tasks_result = {"id": "alpha", "run": "migrated", "helper": "migrated"}

        def started(room):
            self.calls.append("start")
            self.row.update(boot_id="b2")
        stop = mock.Mock(side_effect=lambda room: self.calls.append("stop"))
        self.tasks.start.side_effect = started
        self.migrate = mock.Mock(side_effect=lambda room, old: self.calls.append(("migrate", old)) or self.tasks_result)

        def move(room, new, proved, back=False):
            self.calls.append(("move", new, back, proved(dict(self.rooms[room]))))
            return dict(self.rooms[room], room_home=new), self.proof[1]
        self.move = mock.Mock(side_effect=move)
        self.check = mock.Mock(return_value=(self.OLD, self.NEW))
        for name, fake in (("room_tasks.stop", stop), ("room_tasks.migrate_tasks", self.migrate), ("registry.move_home", self.move),
                           ("registry.check_move", self.check), ("registry.default_home", mock.Mock(return_value=self.NEW)),
                           ("_proved_stopped", mock.Mock(side_effect=lambda entry: self.proof))):
            patcher = mock.patch(f"room.switchboard_rooms.{name}", fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_move(self, back_to=None):
        return switchboard_rooms.move_home_core(self.srv, "alpha", back_to)

    def test_the_order_is_stop_prove_move_migrate_start_and_the_answer_echoes_it(self):
        out = self.run_move()
        self.assertEqual(self.calls, ["stop", ("move", self.NEW, False, (True, "proved")), ("migrate", self.OLD), "start"])
        self.assertEqual((out["from"], out["to"], out["started"], out["boot_id_before"]), (self.OLD, self.NEW, "ok", "b1"))
        self.assertEqual((out["room"]["room_home"], out["tasks"]), (self.NEW, self.tasks_result))
        self.watch.arm_start.assert_called_once_with("alpha", 8791, self.store, self.srv.fleet_rows)
        self.check.assert_called_once_with("alpha", self.NEW, back=False)

    def test_an_undo_names_the_retired_home_and_moves_back(self):
        self.check.return_value = (self.NEW, self.OLD)
        out = self.run_move(self.OLD)
        self.check.assert_called_once_with("alpha", self.OLD, back=True)
        self.assertEqual(self.calls[1][:3], ("move", self.OLD, True))
        self.assertEqual((out["from"], out["to"]), (self.NEW, self.OLD))

    def test_a_refusal_before_the_stop_touches_nothing(self):
        self.check.side_effect = registry.RegistryError("the target exists: X")
        with self.assertRaises(switchboard_rooms.Refusal) as c:
            self.run_move()
        self.assertEqual((c.exception.status, self.calls), (409, []))
        self.tasks.start.assert_not_called()

    def test_a_proof_that_fails_refuses_and_starts_the_room_again(self):
        self.move.side_effect = registry.RegistryError("alpha: not proved stopped, nothing moved: a pane is live")
        with self.assertRaises(switchboard_rooms.Refusal) as c:
            self.run_move()
        self.assertEqual(c.exception.status, 409)
        self.assertIn("not proved stopped", c.exception.message)
        self.assertIn("was started again", c.exception.message)
        self.migrate.assert_not_called()
        self.tasks.start.assert_called_once_with("alpha")

    def test_an_oserror_from_the_registry_move_moves_nothing_and_starts_the_room_again(self):
        """Fable 792211 F2: makedirs before the rename, or a write rolled back after it, raises OSError, not RegistryError."""
        for failure in (PermissionError("makedirs denied"), OSError("disk full")):
            with self.subTest(failure=str(failure)):
                self.calls.clear()
                self.tasks.start.reset_mock()
                self.migrate.reset_mock()
                self.move.side_effect = failure
                with self.assertRaises(switchboard_rooms.Refusal) as c:
                    self.run_move()
                self.assertEqual(c.exception.status, 409)
                self.assertIn(str(failure), c.exception.message)
                self.assertIn("was started again", c.exception.message)
                self.migrate.assert_not_called()
                self.tasks.start.assert_called_once_with("alpha")

    def test_a_registry_error_from_migrate_tasks_still_undoes_the_move_and_restarts_the_room(self):
        """Fable 792404 F1: room_tasks reads the registry, so migrate_tasks can raise RegistryError (a ValueError)."""
        def migrate(room, frm):
            if frm == self.OLD:
                raise registry.RegistryError("rooms.json will not read")
            return self.tasks_result
        self.migrate.side_effect = migrate
        with self.assertRaises(switchboard_rooms.Refusal) as c:
            self.run_move()
        self.assertEqual(c.exception.status, 409)
        self.assertIn("the move was undone; its tasks were put back; the room was started again", c.exception.message)
        self.assertEqual([call[:3] for call in self.calls if isinstance(call, tuple) and call[0] == "move"],
                         [("move", self.NEW, False), ("move", self.OLD, True)])
        self.tasks.start.assert_called_once_with("alpha")

    def test_a_registry_error_from_the_restore_or_the_final_start_is_named_not_raised_through(self):
        self.migrate.side_effect = registry.RegistryError("unreadable")
        with self.assertRaises(switchboard_rooms.Refusal) as c:
            self.run_move()
        self.assertEqual(c.exception.status, 500)
        self.assertIn("its tasks could not be put back (unreadable)", c.exception.message)
        self.migrate.side_effect = None
        self.tasks.start.side_effect = registry.RegistryError("unreadable")
        self.assertEqual(self.run_move()["started"], "failed: unreadable")

    def test_a_probe_that_fails_after_a_good_start_is_a_non_ok_started_not_a_refused_move(self):
        """Fable 792404 F2: the move has landed; the answer carries it, with the probe's reason in `started`."""
        probes = iter([dict(self.row), dict(self.row, error="port 8791 answered without a readable room identity: reset")])
        with mock.patch("room.switchboard_rooms.switchboard.room_row", side_effect=lambda entry: next(probes)):
            out = self.run_move()
        self.assertTrue(out["started"].startswith("started but the probe failed ("), out["started"])
        self.assertIn("answered without a readable room identity: reset", out["started"])
        self.assertEqual((out["to"], out["room"]["room_home"]), (self.NEW, self.NEW))

    def test_a_start_that_cannot_be_retried_says_its_state_is_unconfirmed_not_stopped(self):
        self.tasks.start.side_effect = room_tasks.RoomTaskError("task would not start")
        with mock.patch("room.switchboard_rooms.room_tasks.stop", side_effect=room_tasks.RoomTaskError("port still held")):
            with self.assertRaises(switchboard_rooms.Refusal) as c:
                self.run_move()
        self.assertIn("the room could not be started again (task would not start); its state is unconfirmed", c.exception.message)
        self.assertNotIn("it is stopped", c.exception.message)

    def test_an_oserror_from_the_undo_is_the_loud_500_with_the_room_stopped(self):
        self.migrate.side_effect = room_tasks.RoomTaskError("mismatch")
        self.move.side_effect = [({"id": "alpha", "room_home": self.NEW, "port": 8791}, "ev"), OSError("disk full")]
        with self.assertRaises(switchboard_rooms.Refusal) as c:
            self.run_move()
        self.assertEqual(c.exception.status, 500)
        self.assertIn("the move could not be undone (disk full)", c.exception.message)
        self.tasks.start.assert_not_called()

    def test_a_stop_that_fails_moves_nothing_and_starts_the_room_again(self):
        with mock.patch("room.switchboard_rooms.room_tasks.stop", side_effect=room_tasks.RoomTaskError("port still held")):
            with self.assertRaises(switchboard_rooms.Refusal) as c:
                self.run_move()
        self.assertEqual(c.exception.status, 409)
        self.move.assert_not_called()
        self.tasks.start.assert_called_once_with("alpha")

    def test_tasks_that_do_not_follow_undo_the_move_and_start_the_room(self):
        def migrate(room, frm):
            if frm == self.OLD:
                raise room_tasks.RoomTaskError("not in the exact expected form")
            return self.tasks_result
        self.migrate.side_effect = migrate
        with self.assertRaises(switchboard_rooms.Refusal) as c:
            self.run_move()
        self.assertEqual((c.exception.status, [call[:3] for call in self.calls if isinstance(call, tuple)]),
                         (409, [("move", self.NEW, False), ("move", self.OLD, True)]))
        self.assertIn("the move was undone; its tasks were put back; the room was started again", c.exception.message)
        self.tasks.start.assert_called_once_with("alpha")

    def test_a_helper_write_that_fails_after_the_run_task_moved_puts_both_tasks_back_before_the_start(self):
        """revw 791527: migrate_tasks writes the run task, then the helper. The restore is a second migrate_tasks from the NEW home, run
        after the row is back and before any start, so the start never meets a run task still on the new home's form."""
        def migrate(room, frm):
            self.calls.append(("migrate", frm))
            if frm == self.OLD:                          # the forward attempt: the run task moved, then the helper write failed
                raise room_tasks.RoomTaskError("helper write failed")
            return self.tasks_result
        self.migrate.side_effect = migrate
        with self.assertRaises(switchboard_rooms.Refusal) as c:
            self.run_move()
        self.assertEqual(c.exception.status, 409)
        self.assertEqual(self.calls, ["stop", ("move", self.NEW, False, (True, "proved")), ("migrate", self.OLD),
                                      ("move", self.OLD, True, (True, "proved")), ("migrate", self.NEW), "start"])

    def test_tasks_that_cannot_be_put_back_are_a_500_that_still_names_it_and_does_not_hide_the_start(self):
        self.migrate.side_effect = room_tasks.RoomTaskError("mismatch")
        with self.assertRaises(switchboard_rooms.Refusal) as c:
            self.run_move()
        self.assertEqual(c.exception.status, 500)
        self.assertIn("its tasks could not be put back (mismatch)", c.exception.message)
        self.assertIn("the room was started again", c.exception.message)
        self.assertEqual(self.migrate.call_count, 2)

    def test_tasks_that_do_not_follow_and_an_undo_that_fails_are_a_loud_500_with_the_room_stopped(self):
        self.migrate.side_effect = room_tasks.RoomTaskError("mismatch")
        self.move.side_effect = [({"id": "alpha", "room_home": self.NEW, "port": 8791}, "ev"), registry.RegistryError("rename failed")]
        with self.assertRaises(switchboard_rooms.Refusal) as c:
            self.run_move()
        self.assertEqual(c.exception.status, 500)
        self.assertIn("the room is stopped", c.exception.message)
        self.tasks.start.assert_not_called()

    def test_a_start_that_fails_after_a_good_move_is_reported_not_hidden(self):
        self.tasks.start.side_effect = room_tasks.RoomTaskError("task would not start")
        out = self.run_move()
        self.assertTrue(out["started"].startswith("failed: "))
        self.assertEqual(out["to"], self.NEW)
        self.watch.arm_start.assert_not_called()

    def test_a_room_that_starts_but_does_not_answer_as_a_new_boot_is_reported(self):
        self.tasks.start.side_effect = None            # the boot id stays b1
        out = self.run_move()
        self.assertTrue(out["started"].startswith("started but the room does not answer as a new boot"))

    def test_a_room_on_the_stewards_port_is_refused_before_anything(self):
        self.rooms["alpha"]["port"] = switchboard_rooms.service.PORT
        with self.assertRaises(switchboard_rooms.Refusal):
            self.run_move()
        self.check.assert_not_called()

    def test_the_proof_is_the_stopped_room_read_and_a_failed_read_is_no_proof(self):
        judge = self.real_proved
        with mock.patch("room.switchboard_rooms.switchboard.prove_stopped") as prove:
            prove.return_value = [{"stopped": True, "stopped_why": "task Disabled"}]
            self.assertEqual(judge({"id": "alpha"}), (True, "task Disabled"))
            prove.return_value = [{"up": True}]
            self.assertEqual(judge({"id": "alpha"}), (False, "the room is not down"))
            prove.return_value = [{"stopped_why": "a pane is live"}]
            self.assertEqual(judge({"id": "alpha"}), (False, "a pane is live"))
            prove.side_effect = OSError("powershell failed")
            ok, why = judge({"id": "alpha"})
        self.assertFalse(ok)
        self.assertIn("the stopped-room read failed", why)


LEAVES = {"switchboard_creds", "switchboard_port"}      # the only switchboard_* modules a room module may import
# install.py is the operator CLI that moves a running Steward; switchboard_ctl is its client (stdlib and a leaf only) and no
# chair path imports install.py, so a running chair still never depends on the switchboard.
# CLI_ONLY also carries explicit RUNTIME exceptions, each named, each with its reason; there is no blanket switchboard exemption and the
# two leaves above stay pure:
#   steward_start.py (orch#138 c2) is switchboard_ctl's second client. An OC's steward_start call runs the same stdlib-only Controller, and
#     nothing a chair's approval or context reading does reaches the switchboard's server code through it.
#   steward_link.py imports room.switchboard lazily, in room_rows only: the Steward room's `rooms` tool (mcp._rooms, behind _steward_gate)
#     is the one caller, so an ordinary room's approvals and context never import the switchboard through it.
CLI_ONLY = {"install.py": {"switchboard_ctl"},
            "steward_start.py": {"switchboard_ctl"},
            "steward_link.py": {"switchboard"},
            "host.py": {"switchboard"}}         # room.host IS the product process composing both (P23-2); no room module imports it


def imported_switchboard_names(path):
    """Every room.switchboard* module `path` imports, at any depth (function-local imports included), by name."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            found.update(name for name in ([node.module] if node.module else [alias.name for alias in node.names]))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "room":
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").startswith("room."):
            found.add(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            found.update(alias.name.split(".")[1] for alias in node.names if alias.name.startswith("room."))
    return {name.split(".")[0] for name in found if name.split(".")[0].startswith("switchboard")}


class CreateFlowRoutes(Base):
    """P46-1: Create Room is a recorded flow; the routes read it and Resume re-enters it."""
    BODY = {"display_name": "Beta", "project_dir": PROJECT, "scaffold": False}

    def create(self, body=None, **kwargs):
        with mock.patch("room.switchboard_rooms.registry.create", return_value=dict(ENTRY, id="beta"), **kwargs):
            return self.call("POST", "/api/rooms/create", body or self.BODY)

    def steps(self, answer):
        return {step["step"]: step for step in answer["steps"]}

    def test_a_create_answers_with_its_flow_and_stamps_the_room_it_made_and_arms_one_watch(self):
        status, body = self.create()
        self.assertEqual(status, 200)
        self.assertEqual({key: self.steps(body)[key]["state"] for key in ("check", "scaffold", "registry", "task", "boot", "verify")},
                         {"check": "done", "scaffold": "skipped", "registry": "done", "task": "done", "boot": "done", "verify": "pending"})
        self.assertEqual((body["outcome"], body["room"]["id"], body["scaffold"]), ("running", "beta", None))
        self.stamp.assert_called_once_with(ALPHA_HOME, body["create_id"])
        self.flow_watch.assert_called_once()
        self.assertEqual(self.flow_watch.call_args.args[2], body["create_id"])

    def test_a_create_names_what_it_reused_path_free_and_an_ordinary_create_names_nothing(self):
        self.assertEqual(self.create()[1]["reused"], [])

        def create(**kwargs):
            kwargs["notes"].append("retired room home reused (retained room.log)")
            return dict(ENTRY, id="beta")
        made = {"group": "beta", "canon_group": "replaced", "git": "ok", "done": [], "replaced_root": "C:/old/beta", "new_root": PROJECT}
        with mock.patch("room.scaffold.scaffold", return_value=made), mock.patch("room.scaffold_step.observe", return_value=OBSERVED_COMPLETE), \
                mock.patch("room.switchboard_rooms.registry.create", side_effect=create):
            status, body = self.call("POST", "/api/rooms/create", {"display_name": "Beta", "project_dir": PROJECT, "scaffold": True})
        self.assertEqual((status, body["reused"]), (200, ["canon group 'beta': its old root is gone", "retired room home reused (retained room.log)"]))
        self.assertNotIn("C:/old", json.dumps(body["reused"]))

    def test_the_status_route_reads_the_record_path_free_and_advances_nothing(self):
        _, made = self.create()
        before = create_steps.STORE.load(made["create_id"])
        status, body = self.call("GET", f"/api/rooms/create?id={made['create_id']}")
        self.assertEqual((status, body["create_id"], body["room_id"]), (200, made["create_id"], "beta"))
        for text in (PROJECT, ALPHA_HOME, "intent", "applied"):
            self.assertNotIn(text, json.dumps(body))
        self.assertEqual(create_steps.STORE.load(made["create_id"])["steps"], before["steps"])
        self.assertEqual(self.call("GET", f"/api/rooms/create?id={'0' * 32}")[0], 404)
        self.assertEqual(self.call("GET", "/api/rooms/create?id=nope")[0], 400)
        self.assertEqual(self.call("GET", f"/api/rooms/create?id={made['create_id']}&x=1")[0], 400)

    def test_creates_core_lists_a_real_create_with_its_full_id_and_names_an_unreadable_folder_instead_of_listing_none(self):
        """P46-22: the Steward's `creates` read, on the records a real create left; a folder that will not list is the core's named 500."""
        _, made = self.create()
        out = switchboard_rooms.creates_core()
        self.assertEqual(out["skipped"], 0)
        (row,) = [r for r in out["creates"] if r["create_id"] == made["create_id"]]
        self.assertEqual((row["room_id"], row["project_dir"], set(row)), ("beta", PROJECT, {"create_id", "room_id", "project_dir", "outcome", "ts"}))
        before = create_steps.STORE.load(made["create_id"])
        switchboard_rooms.creates_core()
        self.assertEqual(create_steps.STORE.load(made["create_id"])["steps"], before["steps"])
        with mock.patch.object(create_steps.STORE, "folder", return_value=pathlib.Path(__file__)), self.assertRaises(switchboard_rooms.Refusal) as caught:
            switchboard_rooms.creates_core()
        self.assertEqual((caught.exception.status, "will not list" in caught.exception.message), (500, True))

    def test_a_refused_registry_write_keeps_todays_refusal_records_the_failed_step_and_arms_nothing(self):
        with mock.patch("room.switchboard_rooms.registry.create", side_effect=registry.RegistryError("at most 100 rooms")):
            status, body = self.call("POST", "/api/rooms/create", self.BODY)
        self.assertEqual((status, body["error"]), (400, "at most 100 rooms"))
        (record,) = [create_steps.STORE.load(i) for i in create_steps.STORE.ids()]
        self.assertEqual(body["create_id"], record["create_id"])                  # engi6 997177: the page tracks the create a refusal came from
        self.assertEqual([step["state"] for step in record["steps"]][:5], ["done", "skipped", "skipped", "failed", "pending"])
        self.assertEqual(create_flow.outcome(record), "failed")
        self.tasks.ensure_task.assert_not_called()
        self.watch.arm_boot.assert_not_called()
        self.flow_watch.assert_not_called()

    def test_the_create_route_takes_the_git_keys_and_a_partial_git_form_is_a_409_before_any_room_row(self):
        self.assertTrue(set(create_steps.GIT_KEYS) <= switchboard_rooms.CREATE_FIELDS)
        with mock.patch("room.switchboard_rooms.registry.create") as create:
            status, body = self.call("POST", "/api/rooms/create", dict(self.BODY, owner="octo"))
        self.assertEqual(status, 409)
        self.assertIn("the git step needs", body["error"])
        (record,) = [create_steps.STORE.load(i) for i in create_steps.STORE.ids()]
        self.assertEqual(body["create_id"], record["create_id"])                  # a refused git step carries its record's id
        create.assert_not_called()
        (record,) = [create_steps.STORE.load(i) for i in create_steps.STORE.ids()]
        self.assertEqual([step["state"] for step in record["steps"]][:5], ["done", "skipped", "failed", "pending", "pending"])
        self.tasks.ensure_task.assert_not_called()
        self.flow_watch.assert_not_called()

    def test_start_now_false_registers_the_room_but_starts_nothing_and_reads_paused_until_resume(self):
        status, body = self.create(dict(self.BODY, start_now=False))
        self.assertEqual((status, body["outcome"], self.steps(body)["registry"]["state"], self.steps(body)["trust"]["state"], self.steps(body)["task"]["state"]),
                         (200, "paused", "done", "waiting", "pending"))      # P49-27: trust waits first (it writes the person's Claude config), so the task is not reached
        self.assertIn("start-now is off", self.steps(body)["trust"]["reason"])
        self.tasks.ensure_task.assert_not_called()
        self.tasks.launch.assert_not_called()
        self.watch.arm_boot.assert_not_called()
        self.flow_watch.assert_not_called()
        status, after = self.call("POST", "/api/rooms/create/resume", {"create_id": body["create_id"]})
        self.assertEqual((status, self.steps(after)["task"]["state"]), (200, "done"))
        self.tasks.ensure_task.assert_called_once_with("beta")
        self.tasks.launch.assert_called_once_with("beta")
        self.watch.arm_boot.assert_called_once_with(self.srv.credentials, self.srv.fleet_rows)
        self.assertEqual((after["outcome"], self.steps(after)["verify"]["state"]), ("waiting", "waiting"))      # verify names the steps with no body yet
        self.assertIn("steps with no body yet", self.steps(after)["verify"]["reason"])

    def test_a_resume_of_the_previews_paused_room_is_refused_by_name_before_start_now_flips_and_an_ordinary_resume_is_unchanged(self):
        status, body = self.create(dict(self.BODY, start_now=False))
        reason = "the TSaR room starts once its provider connects; use Connect in setup"
        with mock.patch("room.switchboard_preview.resume_refusal", return_value=reason) as guard:
            status, refused = self.call("POST", "/api/rooms/create/resume", {"create_id": body["create_id"]})
        self.assertEqual((status, refused["error"], refused["create_id"]), (409, reason, body["create_id"]))
        guard.assert_called_once_with(body["create_id"])
        self.assertIs(create_steps.STORE.load(body["create_id"])["form"]["start_now"], False)      # the flag never flipped
        self.tasks.ensure_task.assert_not_called()
        status, after = self.call("POST", "/api/rooms/create/resume", {"create_id": body["create_id"]})      # no preview seed here: the ordinary Resume starts it
        self.assertEqual((status, self.steps(after)["task"]["state"]), (200, "done"))

    def test_a_task_failure_is_the_flows_failed_step_and_todays_task_error_and_resume_retries_it_and_arms_the_boot_watcher_then(self):
        self.tasks.ensure_task.side_effect = RuntimeError("no scheduler")
        status, body = self.create()
        self.assertEqual((status, body["task_error"], body["outcome"], self.steps(body)["task"]["state"]),
                         (200, "RuntimeError: no scheduler", "failed", "failed"))
        self.watch.arm_boot.assert_not_called()
        self.tasks.ensure_task.side_effect = None
        status, after = self.call("POST", "/api/rooms/create/resume", {"create_id": body["create_id"]})
        self.assertEqual((status, self.steps(after)["task"]["state"], self.steps(after)["task"]["attempt"]), (200, "done", 2))
        self.watch.arm_boot.assert_called_once_with(self.srv.credentials, self.srv.fleet_rows)

    def test_a_boot_that_is_not_linked_waits_is_watched_and_a_resume_arms_it_again(self):
        self.links.paired.return_value = False
        status, body = self.create()
        self.assertEqual((status, body["outcome"], self.steps(body)["boot"]["state"]), (200, "waiting", "waiting"))
        self.assertIn("not issued yet", self.steps(body)["boot"]["reason"])
        self.watch.arm_boot.assert_called_once()
        self.flow_watch.assert_called_once()
        status, after = self.call("POST", "/api/rooms/create/resume", {"create_id": body["create_id"]})
        self.assertEqual((status, after["outcome"], self.steps(after)["boot"]["state"]), (200, "waiting", "waiting"))
        self.assertEqual(self.watch.arm_boot.call_count, 1)             # the Resume cleared the applied watcher; the watch's next tick arms it
        self.assertEqual(self.flow_watch.call_count, 2)

    def test_a_resume_names_the_create_when_the_record_will_not_save(self):
        _, made = self.create()
        with mock.patch("room.create_flow.jsonstore.write_atomic", side_effect=OSError("disk full")), mock.patch("room.create_flow.time.sleep"):
            status, body = self.call("POST", "/api/rooms/create/resume", {"create_id": made["create_id"]})
        self.assertEqual(status, 200)                                   # the flow answers; a step that could not save is failed by name
        self.assertEqual(body["create_id"], made["create_id"])

    def test_a_stamp_that_could_not_be_written_is_a_named_failure_that_only_an_adopt_resume_passes(self):
        self.stamp.side_effect = OSError("disk full")
        row = dict(ENTRY, id="beta", project_dir=self.BODY["project_dir"])             # the one row: the create makes it and the Resume's readback finds it (the seed's seats name its folder)
        with mock.patch("room.switchboard_rooms.registry.create", return_value=row):
            status, body = self.call("POST", "/api/rooms/create", self.BODY)
        self.assertEqual(status, 409)
        self.assertIn("create stamp was not written", body["error"])
        (create_id,) = create_steps.STORE.ids()
        self.assertIn(f"(create {create_id}, room beta)", body["error"])
        with mock.patch("room.create_steps.registry.load", return_value={"beta": row}):      # the row the create made is in the registry now
            status, again = self.call("POST", "/api/rooms/create/resume", {"create_id": create_id})
            self.assertEqual((status, self.steps(again)["registry"]["state"]), (200, "failed"))               # read back: a row with no stamp is not provably this create's
            status, adopted = self.call("POST", "/api/rooms/create/resume", {"create_id": create_id, "adopt": True})
        self.assertEqual((status, self.steps(adopted)["registry"]["state"], self.steps(adopted)["task"]["state"]), (200, "kept", "done"))

    def test_resume_refuses_an_unknown_key_a_bad_adopt_and_an_unknown_flow_by_name(self):
        _, made = self.create()
        self.assertEqual(self.call("POST", "/api/rooms/create/resume", {"create_id": made["create_id"], "port": 1})[0], 400)
        self.assertEqual(self.call("POST", "/api/rooms/create/resume", {"create_id": made["create_id"], "adopt": "yes"})[0], 400)
        self.assertEqual(self.call("POST", "/api/rooms/create/resume", {"create_id": "0" * 32})[0], 404)
        self.assertEqual(self.call("POST", "/api/rooms/create/resume", {})[0], 400)

    def test_the_new_routes_refuse_a_caller_without_the_frame_proof(self):
        for method, path, body in (("GET", "/api/rooms/create?id=" + "0" * 32, None),
                                   ("POST", "/api/rooms/create/resume", {"create_id": "0" * 32})):
            for token in (None, self.alpha, "x" * 40):
                self.assertEqual(self.call(method, path, body, token=token)[0], 401)

    def test_the_create_route_takes_the_remote_account_and_guest_keys_and_still_refuses_an_unknown_one_by_name(self):
        for key in ("owner", "repo", "git_name", "git_email", "gh_confirm", "account", "roster", "desk_grants", "guest", "guest_thread", "oc_vendor"):
            self.assertIn(key, switchboard_rooms.CREATE_FIELDS)
        status, body = self.call("POST", "/api/rooms/create", {"display_name": "B", "project_dir": P("b"), "visibility": "public"})
        self.assertEqual(status, 400)
        self.assertIn("does not handle ['visibility']", body["error"])


class Accounts(Base):
    """orch 990315 / revw 998794: the Create form's dropdown reads the broker's enrolled accounts in-process, through this host's own up Steward
    push client only; a standalone switchboard, an unbound read or a refusing broker is a named 502, never an empty list."""
    ROWS = [{"label": "acct1", "owner": "acme"}]

    def bind(self, client_of):
        push_step.bind_accounts(client_of)
        self.addCleanup(push_step.bind_accounts, None)

    def test_a_composed_host_answers_label_and_owner_rows_from_its_own_steward_client(self):
        seen = []
        self.bind(lambda: types.SimpleNamespace(accounts=lambda identity: seen.append(identity) or self.ROWS))
        self.assertEqual(self.call("GET", "/api/rooms/accounts"), (200, {"accounts": self.ROWS}))
        self.assertEqual(len(seen), 1)

    def test_a_standalone_switchboard_an_unbound_read_and_a_refusing_broker_are_each_a_named_502(self):
        def refuse(identity):
            raise policy.Refused("broker offline")
        for name, client_of in (("standalone", lambda: None), ("unbound", None), ("refused", lambda: types.SimpleNamespace(accounts=refuse))):
            with self.subTest(name):
                push_step.bind_accounts(client_of)
                self.addCleanup(push_step.bind_accounts, None)
                status, body = self.call("GET", "/api/rooms/accounts")
                self.assertEqual(status, 502)
                self.assertIn("account list unavailable", body["error"])

    def test_a_malformed_list_is_a_named_502_never_an_empty_list(self):
        for answer in ((409, {"error": "x"}, "r"), (200, {}, "r"), (200, {"accounts": [{"label": "a", "owner": "o", "fp": "f"}]}, "r"),
                       (200, {"accounts": [{"label": "a"}]}, "r"), (200, {"accounts": [{"label": "a", "owner": 3}]}, "r")):
            with self.subTest(answer=answer), mock.patch("room.switchboard_rooms.push_step.step_call", return_value=answer):
                status, body = self.call("GET", "/api/rooms/accounts")
                self.assertEqual(status, 502)
                self.assertIn("accounts:", body["error"])

    def test_the_core_the_steward_route_shares_answers_the_rows_and_refuses_an_unreadable_list_by_name(self):
        """orch#363: accounts_core is the one read behind the form's dropdown and the Steward's op=accounts."""
        with mock.patch("room.switchboard_rooms.push_step.step_call", return_value=(200, {"accounts": self.ROWS}, "r")):
            self.assertEqual(switchboard_rooms.accounts_core(), {"accounts": self.ROWS})
        for answer in ((409, {"error": "x"}, "r"), (200, {"accounts": "x"}, "r"), (200, {"accounts": [{"label": "a", "owner": "o", "fp": "f"}]}, "r")):
            with self.subTest(answer=answer), mock.patch("room.switchboard_rooms.push_step.step_call", return_value=answer):
                with self.assertRaises(switchboard_rooms.Refusal) as refused:
                    switchboard_rooms.accounts_core()
                self.assertEqual(refused.exception.status, 502)
                self.assertIn("accounts:", refused.exception.message)

    def test_a_query_is_refused_by_name_before_any_read(self):
        with mock.patch("room.switchboard_rooms.push_step.step_call") as read:
            status, body = self.call("GET", "/api/rooms/accounts?owner=x")
        self.assertEqual((status, body), (400, {"error": "/api/rooms/accounts takes no query"}))
        read.assert_not_called()


class GhAccount(Base):
    """P46-5 (b): the Create form's account line. One read-only G2 through gh_remote, never a token, a path or raw gh output."""

    def stub(self, login="octo", error=None):
        gh = mock.Mock()
        if error:
            gh.login.side_effect = error
        else:
            gh.login.return_value = login
        patcher = mock.patch("room.switchboard_rooms._gh", return_value=gh)
        patcher.start()
        self.addCleanup(patcher.stop)
        return gh

    def test_it_answers_the_login_and_where_gh_gets_its_credential_and_nothing_else(self):
        gh = self.stub("octo")
        with mock.patch("room.switchboard_rooms.gh_remote.credential_source", return_value="stored"):
            status, body = self.call("GET", "/api/rooms/gh_account")
        self.assertEqual((status, body), (200, {"login": "octo", "credential": "stored"}))
        gh.login.assert_called_once_with()

    def test_each_gh_failure_is_a_named_409_never_an_empty_login(self):
        for name in ("gh_missing", "gh_not_logged_in", "gh_timeout", "gh_read_failed"):
            with self.subTest(name):
                self.stub(error=switchboard_rooms.gh_remote.GhError(name, "a fixed phrase"))
                status, body = self.call("GET", "/api/rooms/gh_account")
                self.assertEqual(status, 409)
                self.assertEqual(body, {"error": f"{name}: a fixed phrase"})

    def test_a_query_is_refused_by_name_before_gh_is_asked(self):
        gh = self.stub("octo")
        status, body = self.call("GET", "/api/rooms/gh_account?owner=x")
        self.assertEqual((status, body), (400, {"error": "/api/rooms/gh_account takes no query"}))
        gh.login.assert_not_called()

    def test_the_client_is_built_with_a_neutral_folder_and_not_a_repo_and_the_products_own_gh_login_folder(self):
        with mock.patch("room.switchboard_rooms.registry.machine_path", return_value=MACHINE), \
                mock.patch("room.gh_remote.machine_config.load", return_value={}), mock.patch("room.switchboard_rooms.gh_remote.Gh") as gh:
            switchboard_rooms._gh()
        self.assertEqual(gh.call_args.kwargs, {"cwd": str(MACHINE.parent), "config_dir": str(resolve.gh_config_dir()), "account": None})


class SeedBundled(Base):
    """P49-27: the switchboard's one-time seed of the TSaR room on the person's clone, through create_core, paused. The trigger file is a temp file
    and config.json's product_root a stub; the create flow runs on the Base fixtures (no real folder, registry, task or credential is touched)."""
    CLONE = P("tsar")

    def setUp(self):
        super().setUp()
        self.lines = []
        self.trigger = self.root / "bundled_room.json"
        for owner, name, value in ((bundled_room, "path", lambda: self.trigger),
                                   (bundled_room.machine_config, "load", lambda: {"product_root": self.CLONE}),
                                   (scaffold, "scaffold", mock.Mock(return_value={"group": "tsar", "canon_group": "added", "git": "kept", "done": []})),
                                   (scaffold_step, "observe", mock.Mock(return_value=OBSERVED_COMPLETE))):
            patcher = mock.patch.object(owner, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def seed(self):
        switchboard_rooms.seed_bundled(self.srv, say=self.lines.append)

    def made(self):
        return mock.patch("room.switchboard_rooms.registry.create", return_value=dict(ENTRY, id="tsar", project_dir=self.CLONE))

    def other_flow(self, folder, **form):
        return create_flow.new_record(create_steps.STORE, {"display_name": "X", "project_dir": folder, **form}, ["check"])

    def test_no_trigger_or_a_spent_one_does_nothing(self):
        with self.made() as create:
            self.seed()
            bundled_room.save("seeded")
            self.seed()
            bundled_room.save("failed", None, "why")
            self.seed()
        create.assert_not_called()
        self.assertEqual(create_steps.STORE.ids(), [])
        self.assertEqual(self.lines[0], "bundled room: no trigger")

    def test_a_pending_trigger_registers_and_scaffolds_once_and_the_flow_reads_paused_with_no_task(self):
        bundled_room.save("pending")
        with self.made() as create:
            self.seed()
        create.assert_called_once()
        self.assertEqual((create.call_args.kwargs["display_name"], create.call_args.kwargs["project_dir"]), ("TSaR", self.CLONE))
        (create_id,) = create_steps.STORE.ids()
        record = create_steps.STORE.load(create_id)
        states = {step["step"]: step["state"] for step in record["steps"]}
        self.assertEqual((states["check"], states["scaffold"], states["git"], states["registry"], states["trust"], states["task"], states["boot"]),
                         ("done", "done", "skipped", "done", "waiting", "pending", "pending"))      # trust waits first: nothing of the person's is written, no task is reached
        self.assertEqual((create_flow.outcome(record), next(s for s in record["steps"] if s["step"] == "task")["intent"]), ("paused", None))
        self.assertEqual(record["form"], {"display_name": "TSaR", "project_dir": self.CLONE, "scaffold": True, "start_now": False})   # no git, owner, repo or account key
        for call in (self.tasks.ensure_task, self.tasks.launch, self.watch.arm_boot, self.flow_watch):
            call.assert_not_called()
        self.assertEqual(bundled_room.load(), {"version": 1, "state": "seeded", "create_id": create_id, "reason": None})

    def test_a_resume_of_the_seeded_create_starts_the_room(self):
        bundled_room.save("pending")
        with self.made():
            self.seed()
        (create_id,) = create_steps.STORE.ids()
        status, after = self.call("POST", "/api/rooms/create/resume", {"create_id": create_id})
        self.assertEqual((status, next(s for s in after["steps"] if s["step"] == "task")["state"]), (200, "done"))
        self.tasks.ensure_task.assert_called_once_with("tsar")

    def test_a_room_already_on_the_clone_creates_nothing_and_is_echoed(self):
        self.rooms["tsar"] = dict(ENTRY, id="tsar", project_dir=self.CLONE)
        bundled_room.save("pending")
        with self.made() as create:
            self.seed()
        create.assert_not_called()
        self.assertEqual(create_steps.STORE.ids(), [])
        self.assertEqual(bundled_room.load()["state"], "seeded")
        self.assertIn("already registered", self.lines[-1])

    def test_a_room_already_on_the_clone_hands_back_the_one_create_on_it_so_the_page_can_follow_it(self):
        """revw 1096679: the crash between the flow's record and the trigger write, with the row already made, still leaves the create_id readable."""
        mine = self.other_flow(self.CLONE, start_now=False)
        self.other_flow(P("elsewhere"))
        self.rooms["tsar"] = dict(ENTRY, id="tsar", project_dir=self.CLONE)
        bundled_room.save("pending")
        with self.made() as create:
            self.seed()
        create.assert_not_called()
        self.assertEqual(bundled_room.load(), {"version": 1, "state": "seeded", "create_id": mine["create_id"], "reason": None})
        self.assertEqual(self.call("GET", "/api/rooms/bundled"), (200, {"state": "seeded", "create_id": mine["create_id"]}))

    def test_two_creates_on_the_clone_with_a_room_already_there_stop_by_name(self):
        ids = sorted(self.other_flow(self.CLONE)["create_id"] for _ in range(2))
        self.rooms["tsar"] = dict(ENTRY, id="tsar", project_dir=self.CLONE)
        bundled_room.save("pending")
        self.seed()
        got = bundled_room.load()
        self.assertEqual(got["state"], "failed")
        for create_id in ids:
            self.assertIn(create_id, got["reason"])

    def test_the_create_id_is_on_disk_before_the_first_step_and_a_second_start_makes_no_second_flow(self):
        bundled_room.save("pending")
        with mock.patch.object(create_flow.Flow, "advance", side_effect=RuntimeError("boom")), self.made() as create:
            self.seed()                                              # an unexpected error: swallowed, the trigger stays pending
        create.assert_not_called()
        (create_id,) = create_steps.STORE.ids()
        self.assertEqual(bundled_room.load(), {"version": 1, "state": "pending", "create_id": create_id, "reason": None})
        with self.made() as create:
            self.seed()
        create.assert_not_called()                                   # the file's create_id finds the record: no second flow, nothing run here
        self.assertEqual(create_steps.STORE.ids(), [create_id])
        self.assertEqual(bundled_room.load()["state"], "seeded")

    def test_a_flow_made_before_the_file_was_written_is_found_by_the_exhaustive_scan_even_past_twenty_records(self):
        mine = self.other_flow(self.CLONE, start_now=False)
        for n in range(25):
            self.other_flow(P(f"other{n}"))
        self.assertGreater(len(create_steps.STORE.ids()), create_flow.RECENT_CAP + 1)
        bundled_room.save("pending")
        with self.made() as create:
            self.seed()
        create.assert_not_called()
        self.assertEqual((bundled_room.load()["state"], bundled_room.load()["create_id"]), ("seeded", mine["create_id"]))

    def test_two_flows_on_the_clone_or_a_record_that_will_not_read_stop_the_seed_by_name(self):
        for case in ("two", "junk"):
            with self.subTest(case=case):
                for create_id in create_steps.STORE.ids():
                    create_steps.STORE.path(create_id).unlink()
                if case == "two":
                    ids = sorted(self.other_flow(self.CLONE)["create_id"] for _ in range(2))
                else:
                    create_steps.STORE.folder().mkdir(parents=True, exist_ok=True)
                    ids = ["f" * 32]
                    create_steps.STORE.path(ids[0]).write_text("{not json", encoding="utf-8")
                bundled_room.save("pending")
                with self.made() as create:
                    self.seed()
                create.assert_not_called()
                got = bundled_room.load()
                self.assertEqual(got["state"], "failed")
                for create_id in ids:
                    self.assertIn(create_id, got["reason"])

    def test_a_refused_create_is_failed_in_the_file_and_never_retried_by_the_next_start(self):
        bundled_room.save("pending")
        with mock.patch("room.switchboard_rooms.registry.create", side_effect=registry.RegistryError("at most 100 rooms")):
            self.seed()
        got = bundled_room.load()
        self.assertEqual(got["state"], "failed")
        self.assertIn("at most 100 rooms", got["reason"])
        with self.made() as create:
            self.seed()
        create.assert_not_called()

    def test_a_failed_flow_found_by_the_scan_is_failed_in_the_file_and_not_run(self):
        record = self.other_flow(self.CLONE, start_now=False)
        record["steps"][0].update(state="failed", reason="the check said no")
        create_steps.STORE.save(record)
        bundled_room.save("pending")
        with self.made() as create:
            self.seed()
        create.assert_not_called()
        got = bundled_room.load()
        self.assertEqual((got["state"], got["create_id"], got["reason"]), ("failed", record["create_id"], "the check said no"))

    def test_create_core_without_a_flow_is_todays_call_and_a_given_flow_is_the_one_used(self):
        body = {"display_name": "Beta", "project_dir": PROJECT, "scaffold": False}
        with self.made():
            made = switchboard_rooms.create_core(body, self.srv.credentials, self.srv.fleet_rows)
            flow = create_steps.new_flow(dict(body, display_name="Gamma"))
            given = switchboard_rooms.create_core(dict(body, display_name="Gamma"), self.srv.credentials, self.srv.fleet_rows, flow=flow)
        self.assertNotEqual(made["create_id"], given["create_id"])
        self.assertEqual(given["create_id"], flow.create_id)
        self.assertEqual(len(create_steps.STORE.ids()), 2)

    def test_the_bundled_read_answers_state_and_create_id_takes_no_query_key_and_needs_the_frame(self):
        self.assertEqual(self.call("GET", "/api/rooms/bundled"), (200, {"state": "none", "create_id": None}))
        bundled_room.save("seeded", "ab" * 16)
        self.assertEqual(self.call("GET", "/api/rooms/bundled"), (200, {"state": "seeded", "create_id": "ab" * 16}))
        status, body = self.call("GET", "/api/rooms/bundled?x=1")
        self.assertEqual(status, 400)
        self.assertIn("no query key", body["error"])
        for token in (None, self.alpha, "x" * 40):
            self.assertEqual(self.call("GET", "/api/rooms/bundled", token=token)[0], 401)
        self.trigger.write_text("{}", encoding="utf-8")
        self.assertEqual(self.call("GET", "/api/rooms/bundled")[0], 500)


class RearmCreates(unittest.TestCase):
    def test_a_cold_watch_gets_the_servers_boot_watcher_and_one_that_raises_answers_false(self):
        server = mock.Mock()
        self.addCleanup(create_steps.set_boot_arm, None)
        with mock.patch("room.create_flow.rearm_all") as rearm, mock.patch("room.switchboard.credential_watch.arm_boot") as arm:
            switchboard.rearm_creates(say=lambda text: None, server=server)
            rearm.assert_called_once()
            self.assertIs(create_steps._BOOT["arm"](), True)
            arm.assert_called_once_with(server.credentials, server.fleet_rows)
            arm.side_effect = RuntimeError("no thread")
            self.assertIs(create_steps._BOOT["arm"](), False)


class SwitchboardDown(unittest.TestCase):
    ROOM_DIR = pathlib.Path(switchboard_rooms.__file__).parent

    def test_no_room_module_imports_the_switchboard_but_the_two_leaves(self):
        """A running chair's approval and context reading never depend on the switchboard: no room module imports room.switchboard or any
        server-side switchboard_* module (letters, delivery, telegram, rooms). The credential reader and the port constant are leaves."""
        offenders = {path.name: sorted(imported_switchboard_names(path) - LEAVES - CLI_ONLY.get(path.name, set()))
                     for path in self.ROOM_DIR.glob("*.py")
                     if not path.name.startswith("switchboard")}
        self.assertEqual({name: bad for name, bad in offenders.items() if bad}, {})

    def test_the_leaves_import_no_switchboard_module_and_the_scan_sees_a_known_import(self):
        for leaf in LEAVES:
            with self.subTest(leaf=leaf):
                self.assertEqual(imported_switchboard_names(self.ROOM_DIR / f"{leaf}.py"), set())
        self.assertIn("switchboard_creds", imported_switchboard_names(self.ROOM_DIR / "letters_out.py"))       # the scan is not blind

    def test_the_scan_sees_every_import_form_of_a_server_side_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "x.py"
            for source, expected in (("from room import switchboard", {"switchboard"}),
                                     ("from room import switchboard_letters, config", {"switchboard_letters"}),
                                     ("from . import switchboard_rooms", {"switchboard_rooms"}),
                                     ("from room.switchboard import Switchboard", {"switchboard"}),
                                     ("import room.switchboard_telegram", {"switchboard_telegram"}),
                                     ("from room import config", set())):
                with self.subTest(source=source):
                    path.write_text(source, encoding="utf-8")
                    self.assertEqual(imported_switchboard_names(path), expected)


if __name__ == "__main__":
    unittest.main()
