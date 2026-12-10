"""P23-2 F2a: the Steward product host (room/host.py), its descriptor (room/service.py) and room_tasks.task_exists.
Every path is a temp root; no test probes the real 8781, queries a real task or boots a whole room.

    python -m unittest room.tests.test_host
"""
import contextlib
import dataclasses
import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import flags as flag_file, host, push_step, registry, room_tasks, runtime, service, steward_link, switchboard
from room.tests.registry_fixture import HISTORIC_TSAR
from room.tests.test_runtime import Holder, Listener, port_free

REPO = pathlib.Path(__file__).resolve().parents[2]


class Root(unittest.TestCase):
    """A temp LOCALAPPDATA with an installed version holding the Steward's canon, and an empty registry path."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(os.path.realpath(tmp.name))       # /var is a link on macOS
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "local")})
        env.start()
        self.addCleanup(env.stop)
        self.version = self.root / "app" / ("a" * 40)
        (self.version / "canon" / "steward").mkdir(parents=True)
        (self.version / "INSTALLED_REF").write_text("a" * 40 + "\n", encoding="ascii")
        for name in service.REQUIRED:
            (self.version / "canon" / "steward" / name).write_text("x", encoding="utf-8")
        self.registry_path = self.root / "rooms.json"
        patch = mock.patch.object(registry, "PATH", self.registry_path)
        patch.start()
        self.addCleanup(patch.stop)
        self.desc = service.steward(self.version)

    def register(self, *rows, retired=()):
        self.registry_path.write_text(json.dumps({"version": 1, "rooms": {r["id"]: r for r in rows},
                                                  "retired_homes": list(retired)}), encoding="utf-8")

    def row(self, room_id, **changes):
        row = dict(HISTORIC_TSAR, id=room_id, display_name=room_id, arc=room_id.upper(), port=8800,
                   project_dir=str(self.root / "p" / room_id), room_home=str(self.root / "homes" / room_id))
        return {**row, **changes}


class Descriptor(Root):
    def test_the_descriptor_is_the_product_layout(self):
        local = self.root / "local" / "TSaR"
        self.assertEqual((self.desc.id, self.desc.arc, self.desc.port, self.desc.tag), ("steward", "steward", 8781, "steward"))
        self.assertEqual(self.desc.home, str(local / "rooms" / "steward"))
        self.assertEqual(self.desc.workspace, str(local / "steward" / "workspace"))
        self.assertEqual(self.desc.foundation, str(self.version / "canon" / "steward"))
        self.assertEqual(set(self.desc.row()), registry.FIELDS)

    def test_lookup_is_the_registry_for_every_registered_id_and_the_descriptor_for_steward(self):
        self.register(dict(HISTORIC_TSAR), self.row("kestrel"))
        for room_id in ("tsar", "kestrel"):
            self.assertEqual(service.lookup(room_id), registry.get(room_id))
        with self.assertRaises(registry.RegistryError):
            service.lookup("nope")
        steward = service.lookup("steward")
        self.assertEqual((steward["id"], steward["port"], steward["room_home"]), ("steward", 8781, self.desc.home))

    def test_lookup_ignores_a_legacy_steward_row(self):
        self.register(self.row("steward", port=8799))
        self.assertEqual(service.lookup("steward")["port"], 8781)


class Bind(Root):
    def test_bind_sets_the_identity_and_makes_the_switchboard_the_telegram_owner(self):
        environ = {}
        host.bind(self.desc, environ, modules={})
        self.assertEqual(environ, {"ROOM_ID": "steward", "ROOM_PROJECT_DIR": self.desc.workspace, "ROOM_ARC": "steward",
                                   "ROOM_PORT": "8781", "ROOM_HOME": self.desc.home,
                                   "ROOM_CANON_FOUNDATION": self.desc.foundation, "ROOM_TAG": "steward",
                                   "ROOM_TELEGRAM_VIA_SWITCHBOARD": "1"})
        got = flag_file.load(self.root / "none.json", flag_file.ROOM_KEYS, environ)
        self.assertIs(got["telegram_via_switchboard"], True)
        host.bind(self.desc, environ, modules={})        # the same values again: nothing clashes

    def test_a_stray_value_refuses_by_name_and_binds_nothing(self):
        for key in ("ROOM_HOME", "ROOM_ID", "ROOM_CANON_FOUNDATION", "ROOM_TELEGRAM_VIA_SWITCHBOARD"):
            with self.subTest(key=key):
                environ = {key: "C:/elsewhere", "OTHER": "kept"}
                with self.assertRaises(host.BindError) as cm:
                    host.bind(self.desc, environ, modules={})
                self.assertIn(key, str(cm.exception))
                self.assertEqual(environ, {key: "C:/elsewhere", "OTHER": "kept"})

    def test_inherited_room_variables_outside_the_bound_set_are_stripped_by_name_and_the_gate_reads_the_machine_registry(self):
        """F4 (f-r 577967; revw 579710 bound 3): the task's environment never redirects the production host. registry read
        ROOM_REGISTRY when room.host imported it, so the strip re-reads PATH and the gate judges the machine's registry."""
        elsewhere, machine = self.root / "elsewhere.json", registry.machine_path()
        elsewhere.write_text(json.dumps({"version": 1, "rooms": {}, "retired_homes": []}), encoding="utf-8")
        machine.parent.mkdir(parents=True)
        squatter = self.row("kestrel", port=8781)
        machine.write_text(json.dumps({"version": 1, "rooms": {"kestrel": squatter}, "retired_homes": []}), encoding="utf-8")
        environ = {"ROOM_REGISTRY": str(elsewhere), "ROOM_STATE": "C:/x", "ROOM_CHAIR_TOKEN": "fake-token-value",
                   "room_bridge": "1", "ROOM_ID": "steward", "SWITCHBOARD_PORT": "8790", "PATH": "p"}
        registry.PATH = elsewhere                           # what registry read at import, from ROOM_REGISTRY
        clear = {"task_exists": lambda name: False, "probe": lambda port: False}
        self.assertEqual(host.conflicts(self.desc, **clear), [])
        gone = host.strip_inherited(self.desc, environ)
        self.assertEqual(gone, ["ROOM_CHAIR_TOKEN", "ROOM_REGISTRY", "ROOM_STATE", "room_bridge"])
        self.assertEqual(environ, {"ROOM_ID": "steward", "SWITCHBOARD_PORT": "8790", "PATH": "p"})   # bound and non-ROOM_ kept
        self.assertEqual(registry.PATH, machine)
        self.assertEqual(host.conflicts(self.desc, **clear), ["registry row 'kestrel' claims the Steward's id, arc, tag or port"])

    def test_main_prints_the_stripped_names_never_their_values(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"ROOM_CHAIR_TOKEN": "fake-token-value", "ROOM_DB": "C:/db"}), \
                mock.patch.object(service, "steward", return_value=self.desc), mock.patch.object(host, "bind"), \
                mock.patch.object(host.machine_config, "require"), \
                mock.patch.object(host, "run", return_value=0), contextlib.redirect_stdout(out):
            self.assertEqual(host.main(), 0)
            self.assertNotIn("ROOM_CHAIR_TOKEN", os.environ)
        # the runner's own ROOM_* are stripped and named too, so the line is checked for these two, not as a whole
        self.assertRegex(out.getvalue(), r"^room\.host: ignoring inherited .*\bROOM_CHAIR_TOKEN\b.*\bROOM_DB\b")
        self.assertNotIn("fake-token-value", out.getvalue())

    def refused_main(self, **environ):
        with mock.patch.dict(os.environ, environ), mock.patch.object(service, "steward", return_value=self.desc), \
                mock.patch.object(host, "bind") as bind, mock.patch.object(host, "run") as run, self.assertRaises(SystemExit) as caught:
            host.main()
        bind.assert_not_called()
        run.assert_not_called()
        return str(caught.exception)

    def test_main_refuses_by_name_before_binding_when_the_machine_config_is_missing(self):
        said = self.refused_main()
        self.assertIn("room.host: not starting:", said)
        self.assertIn("python -m room.init", said)

    def test_an_inherited_machine_config_override_cannot_satisfy_the_check(self):
        """revw 1070135: require() runs after strip_inherited, so a ROOM_MACHINE_CONFIG in the task's environment is gone before the
        check and the machine's real (here absent) config.json is the file judged, the one room.config reads."""
        good = self.root / "good.json"
        good.write_text(json.dumps({"universal_root": str(self.root), "universal_docs": ["House_Rules.md"], "product_root": str(self.root)}), encoding="utf-8")
        said = self.refused_main(ROOM_MACHINE_CONFIG=str(good))
        self.assertIn("room.host: not starting:", said)
        self.assertIn(str(registry.machine_path().parent / "config.json"), said)

    def test_config_imported_first_refuses(self):
        environ = {}
        with self.assertRaises(host.BindError):
            host.bind(self.desc, environ, modules={"room.config": object()})
        self.assertEqual(environ, {})

    def test_importing_the_host_imports_no_config(self):
        code = "import sys, room.host; print(sorted(m for m in ('room.config', 'room.switchboard', 'room.runtime') if m in sys.modules))"
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "[]"), out.stderr)


class Assets(Root):
    def test_an_installed_version_with_every_required_file_passes(self):
        self.assertIsNone(host.missing_assets(self.desc, self.version))

    def test_each_refusal_names_itself(self):
        (self.version / "canon" / "steward" / service.REQUIRED[1]).unlink()
        self.assertIn(service.REQUIRED[1], host.missing_assets(self.desc, self.version))
        other = dataclasses.replace(self.desc, foundation=str(self.root / "elsewhere"))
        self.assertIn("outside", host.missing_assets(other, self.version))
        (self.version / "INSTALLED_REF").unlink()
        self.assertIn("not an installed version", host.missing_assets(self.desc, self.version))


class Gate(Root):
    def gate(self, task=False, port=False):
        return host.conflicts(self.desc, task_exists=lambda name: task, probe=lambda p: port)

    def test_a_fresh_machine_is_clear(self):
        self.assertEqual(self.gate(), [])                   # no registry file, no task, nothing on the port, no home
        self.register(dict(HISTORIC_TSAR))
        self.assertEqual(self.gate(), [])

    def test_a_row_claiming_the_stewards_id_arc_tag_or_port_blocks(self):
        for row in (self.row("steward"), self.row("x", arc="steward"), self.row("x", arc="STEWARD"),
                    self.row("x", port=8781)):
            with self.subTest(row=row["id"] + "/" + row["arc"]):
                self.register(row)
                self.assertTrue(any("claims the Steward" in f for f in self.gate()))

    def test_a_live_or_retired_home_equal_nested_or_containing_blocks(self):
        home = pathlib.Path(self.desc.home)
        for other in (home, home / "inner", home.parent):
            with self.subTest(other=str(other)):
                self.register(self.row("x", room_home=str(other)))
                self.assertTrue(any("collides" in f for f in self.gate()))
                self.register(retired=[str(other)])
                self.assertTrue(any("collides" in f for f in self.gate()))

    def test_a_task_a_listener_or_a_check_that_cant_tell_blocks(self):
        self.assertIn("exists", " ".join(self.gate(task=True)))
        self.assertIn("can't be ruled out", " ".join(self.gate(task=None)))
        self.assertIn("is taken", " ".join(self.gate(port=True)))
        self.assertIn("can't be probed", " ".join(self.gate(port=None)))
        self.registry_path.write_text("{", encoding="utf-8")
        self.assertIn("won't read", " ".join(self.gate()))

    def test_only_a_home_the_host_made_may_hold_files(self):
        state = pathlib.Path(self.desc.home) / "state"
        state.mkdir(parents=True)
        (state / "room.db").write_text("x", encoding="utf-8")
        self.assertIn("didn't make", " ".join(self.gate()))
        (state / host.OWNER).write_text("{}", encoding="utf-8")
        self.assertEqual(self.gate(), [])


ACCOUNTS = [{"label": "acct1", "owner": "acme"}]
PUSH_CLIENT = types.SimpleNamespace(accounts=lambda identity: ACCOUNTS)      # stands in for the Steward runtime's push client


class FakeRuntime:
    """runtime's surface for Host: start(port, stop) -> a runtime with serve()/stop(), and Stopped."""
    Stopped = runtime.Stopped

    def __init__(self, test, block=None, fail=None, stop_error=None):
        self.calls, self.block, self.fail, self.test, self.stop_error = [], block, fail, test, stop_error

    def start(self, port, stop):
        self.calls.append("start")
        if self.block is not None:
            self.block.wait(5)
        if self.fail is not None:
            raise self.fail
        calls, stop_error = self.calls, self.stop_error
        served = threading.Event()

        class Rt:
            srv = types.SimpleNamespace(store=types.SimpleNamespace(boot_id="b1"), room=types.SimpleNamespace(push_client=PUSH_CLIENT))

            def serve(self):
                calls.append("serve")
                served.wait(5)

            def stop(self):
                calls.append("stop")
                served.set()
                if stop_error is not None:
                    raise stop_error
        return Rt()


class Lifecycle(Root):
    def host_with(self, rt, blocked=()):
        h = host.Host(self.desc, self.version, rt, gate=lambda: list(blocked))
        h.launch()
        return h

    def settle(self, h, phase):
        for _ in range(500):
            if h.phase == phase:
                return
            threading.Event().wait(0.01)
        self.fail(f"phase {h.phase!r}, never {phase!r}")

    def test_a_blocked_gate_acquires_and_initialises_nothing(self):
        rt = FakeRuntime(self)
        h = self.host_with(rt, blocked=["task TSaRRoom_steward exists"])
        h.worker.join(5)
        self.assertEqual((h.phase, h.reason, rt.calls), ("blocked", "task TSaRRoom_steward exists", []))
        self.assertFalse(pathlib.Path(self.desc.home).exists())
        self.assertTrue(h.absent())
        self.assertTrue(h.stop())

    def test_up_then_stop_serves_then_releases_once(self):
        rt = FakeRuntime(self)
        h = self.host_with(rt)
        self.settle(h, "up")
        self.assertFalse(h.absent())
        self.assertEqual(h.own_boot(), "b1")                # its own runtime's boot, only while up
        self.assertEqual(h.component()["boot_id"], "b1")     # and health carries it for install's read-back
        self.assertTrue((pathlib.Path(self.desc.home) / "state" / host.OWNER).is_file())
        self.assertTrue(pathlib.Path(self.desc.workspace).is_dir())
        self.assertTrue(h.stop())
        self.assertEqual(rt.calls[:2], ["start", "serve"])
        self.assertIn("stop", rt.calls)
        self.assertEqual((h.component()["state"], h.component()["boot_id"], h.own_boot()), ("stopping", None, None))

    def test_the_push_client_is_the_hosts_own_runtimes_only_while_it_is_up(self):
        rt = FakeRuntime(self)
        self.assertIsNone(host.Host(self.desc, self.version, rt).push_client())      # never launched: nothing to read the broker with
        h = self.host_with(rt)
        self.settle(h, "up")
        self.assertIs(h.push_client(), PUSH_CLIENT)
        self.assertTrue(h.stop())
        self.assertIsNone(h.push_client())                   # stopping: the client is gone with the runtime

    def test_the_steward_room_is_the_hosts_own_runtimes_only_while_it_is_up(self):
        rt = FakeRuntime(self)
        self.assertIsNone(host.Host(self.desc, self.version, rt).steward_room())
        h = self.host_with(rt)
        self.settle(h, "up")
        room, store = h.steward_room()
        self.assertIs(room, h.runtime.srv.room)
        self.assertEqual(store.boot_id, "b1")
        self.assertTrue(h.stop())
        self.assertIsNone(h.steward_room())

    def test_a_blocked_host_has_no_push_client(self):
        h = self.host_with(FakeRuntime(self), blocked=["task TSaRRoom_steward exists"])
        h.worker.join(5)
        self.assertIsNone(h.push_client())
        self.assertTrue(h.stop())

    def test_a_runtime_stop_that_fails_is_cleanup_not_confirmed(self):
        """revw 579059: Runtime.stop's "room stop incomplete" is printed by _stop, and must still make stop() False."""
        rt = FakeRuntime(self, stop_error=RuntimeError("room stop incomplete: a release step failed"))
        h = self.host_with(rt)
        self.settle(h, "up")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(h.stop())
        self.assertIn("steward runtime stop failed (printed above); cleanup NOT confirmed", out.getvalue())

    def test_a_switchboard_shutdown_that_is_not_confirmed_says_so_and_returns_false(self):
        hold, done = threading.Event(), threading.Event()
        loop = threading.Thread(target=done.wait, args=(5,), daemon=True)
        loop.start()
        server = types.SimpleNamespace(shutdown=lambda: hold.wait(5))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertFalse(host._end_loop(server, loop, timeout=0.1))
        hold.set(), done.set()
        self.assertIn("did not confirm shutdown in 0.1s", out.getvalue())
        self.assertTrue(host._end_loop(server, threading.Thread(target=lambda: None)))     # no loop running: nothing to end

    def test_a_launched_worker_still_at_its_gate_is_not_absent(self):
        """The fleet pass reads absent() as "no runtime can be executing": a launch whose gate hasn't answered yet may still start."""
        gate, rt = threading.Event(), FakeRuntime(self)
        h = host.Host(self.desc, self.version, rt, gate=lambda: gate.wait(5) and [])
        self.assertTrue(h.absent())                         # never launched
        h.launch()
        self.assertEqual(h.phase, "not launched")
        self.assertFalse(h.absent())
        gate.set()
        self.settle(h, "up")
        self.assertTrue(h.stop())

    def test_a_boot_refused_by_systemexit_is_failed_by_name_not_starting_forever(self):
        rt = FakeRuntime(self, fail=SystemExit("room: not booting: room.toml is malformed"))
        with contextlib.redirect_stderr(io.StringIO()):
            h = self.host_with(rt)
            h.worker.join(5)
        self.assertEqual((h.phase, h.reason), ("failed", "SystemExit: room: not booting: room.toml is malformed"))
        self.assertTrue(h.absent())

    def test_a_free_port_reads_as_refused_on_this_platform_not_cant_tell(self):
        with socket.socket() as s:                          # a port nothing listens on: Windows refuses only after ~2 s (10-21)
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.assertIs(host.answers(port), False)

    def test_start_returning_after_stop_never_serves(self):
        gate = threading.Event()
        rt = FakeRuntime(self, block=gate)
        h = self.host_with(rt)
        self.settle(h, "starting")
        stopper = threading.Thread(target=h.stop)
        stopper.start()
        threading.Timer(0.2, gate.set).start()          # start returns only after stop() has set the flag
        stopper.join(10)
        self.assertEqual((h.phase, h.reason), ("failed", "stopped during start"))
        self.assertEqual(rt.calls, ["start", "stop"])
        self.assertTrue(h.absent())

    def test_a_raise_in_start_is_failed_by_name_and_absent_once_exited(self):
        rt = FakeRuntime(self, fail=ValueError("boot broke"))
        with contextlib.redirect_stderr(io.StringIO()):
            h = self.host_with(rt)
            h.worker.join(5)
        self.assertEqual((h.phase, h.reason), ("failed", "ValueError: boot broke"))
        self.assertTrue(h.absent())

    def test_a_stop_after_bind_and_a_session_unwinds_and_never_serves(self):
        """The real runtime.start: its listener bound and a fake session held, then the host's stop arrives."""
        order, bound, release = [], threading.Event(), threading.Event()

        def fake_boot(port, stop, held, started, started_at):
            held["o"] = Holder("o", order)
            held["srv"] = srv = Listener(order)
            self.port, self.srv = srv.server_address[1], srv
            bound.set()
            release.wait(5)
            runtime._check(stop, "the server bind")
            return runtime.Runtime(srv, stop, held)
        with mock.patch.object(runtime, "_boot", fake_boot), contextlib.redirect_stdout(io.StringIO()):
            h = self.host_with(runtime)
            self.assertTrue(bound.wait(5))
            stopper = threading.Thread(target=h.stop)
            stopper.start()
            threading.Timer(0.2, release.set).start()
            stopper.join(10)
        self.assertEqual((h.phase, h.reason), ("failed", "stopped during start"))
        self.assertEqual(order, ["o.stop_all", "srv.server_close"])
        self.assertTrue(port_free(self.port))
        self.assertFalse(self.srv.entered.is_set())


class BootWatcher(Lifecycle):
    def test_a_watcher_armed_before_the_host_attaches_judges_the_hosts_own_runtime_as_owned(self):
        """f-r 579880 F1 (QCA 579981): start()'s boot pass runs before run() attaches the host. A watcher it arms keeps that
        pass's probe, which must recognize the host's own Steward once composed, never report it as a squatter."""
        self.register()
        flags = flag_file.load(self.root / "none.json", flag_file.SWITCHBOARD_KEYS, {})
        real, issue, armed = switchboard.Switchboard, switchboard.issue_credentials, []
        answer = {"id": "steward", "port": 8781, "up": True, "error": None, "boot_id": "b1", "secret_fence": True}
        with mock.patch.object(switchboard, "Switchboard", lambda: real(port=0, flags=flags)), \
                mock.patch.object(switchboard, "issue_credentials",
                                  lambda creds, probe: issue(creds, probe, say=lambda line: None, arm=lambda c, p: armed.append(p))), \
                mock.patch.object(switchboard, "room_row", return_value=answer):
            halt = threading.Event()
            server = switchboard.start(halt)
            self.addCleanup(switchboard.stop, server, halt)
            self.addCleanup(push_step.bind_accounts, None)
            self.assertEqual(len(armed), 1)                 # blocked: 8781 answers and no host owns it yet
            self.assertFalse(armed[0]()[0]["owned"])
            with self.assertRaises(steward_link.StewardLinkError):      # start bound the account read, and a switchboard with no host has no client
                push_step.read_accounts()
            server.host = self.host_with(FakeRuntime(self))
            self.addCleanup(server.host.stop)
            self.settle(server.host, "up")
            rows = armed[0]()                               # the retained probe, after composition
            self.assertEqual(push_step.read_accounts(), ACCOUNTS)       # composed and up: this host's own Steward client answers
        self.assertEqual([(r["id"], r["owned"]) for r in rows], [("steward", True)])


class Composition(Root):
    def test_the_host_serves_the_switchboard_first_and_only_it_reports_components(self):
        flags = flag_file.load(self.root / "none.json", flag_file.SWITCHBOARD_KEYS, {})
        servers, seen = [], {}

        issued = []

        def start(halt):
            servers.insert(0, switchboard.Switchboard(port=0, flags=flags))
            return servers[0]

        def wait(loop):
            self.assertTrue(loop.is_alive(), "the switchboard serves before the Steward is launched")
            seen["health"] = servers[0].health()
            if seen.get("interrupt"):
                raise KeyboardInterrupt
        sb = types.SimpleNamespace(start=start, stop=switchboard.stop,
                                   issue_credentials=lambda creds, probe: issued.append((creds, probe)))
        for interrupt, code in ((True, 0), (False, 1)):        # an operator's interrupt is 0; a loop that ended on its own is 1
            seen["interrupt"] = interrupt
            with self.subTest(interrupt=interrupt), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(host.run(self.desc, self.version, sb, FakeRuntime(self), wait=wait,
                                          gate=lambda: ["port 8781 is taken"]), code)
                # the post-launch fleet pass, judged against this host's own Steward
                self.assertEqual(issued[-1], (servers[0].credentials, servers[0].fleet_rows))
        steward = seen["health"]["components"]["steward"]
        self.assertEqual((steward["state"] in ("not launched", "blocked"), steward["port"]), (True, 8781))
        self.assertEqual(seen["health"]["components"]["switchboard"], {"state": "up"})
        plain = switchboard.Switchboard(port=0, flags=flags)
        self.addCleanup(plain.server_close)
        self.assertNotIn("components", plain.health())      # a standalone switchboard takes the non-host path

    def test_an_interrupt_after_a_failed_runtime_stop_exits_1(self):
        """revw 579059: an operator's interrupt is 0 only when cleanup is confirmed."""
        flags = flag_file.load(self.root / "none.json", flag_file.SWITCHBOARD_KEYS, {})
        servers = []

        def start(halt):
            servers.insert(0, switchboard.Switchboard(port=0, flags=flags))
            return servers[0]

        def wait(loop):
            for _ in range(500):
                if servers[0].host.phase == "up":
                    raise KeyboardInterrupt
                threading.Event().wait(0.01)
            self.fail(f"the Steward never came up: {servers[0].host.phase}")
        sb = types.SimpleNamespace(start=start, stop=switchboard.stop, issue_credentials=lambda creds, probe: [])
        rt = FakeRuntime(self, stop_error=RuntimeError("room stop incomplete: a release step failed"))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(host.run(self.desc, self.version, sb, rt, wait=wait, gate=lambda: []), 1)

    def test_a_holder_stuck_in_release_still_reaches_the_deadline_line_and_the_switchboard_stop(self):
        """The real Runtime, serving, with a fleet whose stop_all blocks: run() still stops the switchboard and returns."""
        flags = flag_file.load(self.root / "none.json", flag_file.SWITCHBOARD_KEYS, {})
        order, unstick, servers, sb_stopped = [], threading.Event(), [], []

        class Stuck(Holder):
            def stop_all(self):
                super().stop_all()
                unstick.wait(10)

        def fake_boot(port, stop, held, started, started_at):
            held["o"], held["fleet"] = Holder("o", order), Stuck("fleet", order)
            held["srv"] = self.srv = Listener(order)
            return runtime.Runtime(self.srv, stop, held)

        def start(halt):
            servers.append(switchboard.Switchboard(port=0, flags=flags))
            return servers[0]

        def stop(server, halt):
            sb_stopped.append(True)
            switchboard.stop(server, halt)

        def wait(loop):
            for _ in range(500):
                if servers[0].host.phase == "up" and self.srv.entered.is_set():
                    return
                threading.Event().wait(0.01)
            self.fail(f"the Steward never served: {servers[0].host.phase}")
        out = io.StringIO()
        with mock.patch.object(runtime, "_boot", fake_boot), contextlib.redirect_stdout(out):
            sb = types.SimpleNamespace(start=start, stop=stop, issue_credentials=lambda creds, probe: [])
            self.assertEqual(host.run(self.desc, self.version, sb, runtime, wait=wait, gate=lambda: [], join_s=0.5), 1)
            self.assertEqual((order, sb_stopped), (["o.stop_all", "fleet.stop_all"], [True]))
            unstick.set()
            for _ in range(500):
                if "srv.server_close" in order:
                    break
                threading.Event().wait(0.01)
        self.assertIn("its runtime stop (serve loop end, then RELEASE) still running after 0.5s; cleanup NOT confirmed",
                      out.getvalue())
        self.assertEqual(order, ["o.stop_all", "fleet.stop_all", "srv.server_close"])


class TaskExists(unittest.TestCase):
    def answer(self, returncode, stderr=""):
        done = subprocess.CompletedProcess([], returncode, "", stderr)
        with mock.patch.object(room_tasks.subprocess, "run", return_value=done) as run:
            got = room_tasks.task_exists("TSaRRoom_steward")
        self.assertEqual(run.call_args.args[0], ["schtasks.exe", "/Query", "/TN", "TSaRRoom_steward"])
        return got

    def test_present_absent_and_cant_tell(self):
        self.assertIs(self.answer(0), True)
        self.assertIs(self.answer(1, "ERROR: The system cannot find the file specified.\n"), False)
        self.assertIsNone(self.answer(1, "ERROR: Access is denied.\n"))
        with mock.patch.object(room_tasks.subprocess, "run", side_effect=OSError("no schtasks")):
            self.assertIsNone(room_tasks.task_exists("TSaRRoom_steward"))


if __name__ == "__main__":
    unittest.main()
