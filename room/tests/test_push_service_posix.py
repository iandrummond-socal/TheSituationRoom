"""The push broker and client as real POSIX sockets: one client request end to end through both runtimes.

    python -m unittest room.tests.test_push_service_posix

Both service runtimes are the real ones, on a temporary data root and socket folder; only the Git engine,
the Telegram bot poll and the grant sweeper are replaced, so the frames, the peer-uid checks and the
broker's own dispatch are exercised. Skips on Windows, where test_push_service covers the named-pipe side.
"""
import json
import os
import pathlib
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from pushbroker import ipc, service


@unittest.skipIf(os.name == "nt", "the POSIX socket transport; test_push_service covers the Windows side")
class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(os.path.realpath(self.tmp.name))
        self.root = self.dir / "pushroot"
        for kind in ("broker", "client"):
            (self.root / kind).mkdir(parents=True)
            os.chmod(self.root / kind, 0o700)
        os.chmod(self.root, 0o700)
        self.sockets = self.dir / "sockets"
        self.sockets.mkdir()
        self.registry = self.dir / "rooms.json"
        self.registry.write_text(json.dumps({"version": 1, "rooms": {
            "r1": {"id": "r1", "project_dir": str(self.dir)}}}), encoding="utf-8")
        broker_cfg = {"machine": "probe", "git": "/usr/bin/git", "ssh": "/usr/bin/ssh",
                      "registry": str(self.registry), "accounts": {},
                      "telegram": {"token": "", "user_id": 1},
                      "clients": {"machine_client": {"credential": "c" * 64}}}
        self.client_cfg = {"client_id": "machine_client", "credential": "c" * 64,
                           "room_user_sid": str(os.getuid()), "registry": str(self.registry)}
        for kind, cfg in (("broker", broker_cfg), ("client", self.client_cfg)):
            path = self.root / kind / "config.json"
            path.write_text(json.dumps(cfg), encoding="utf-8")
            os.chmod(path, 0o600)
        self.broker_pipe, self.client_pipe = self.sockets / "broker.sock", self.sockets / "client.sock"
        self.stop = threading.Event()
        patches = [patch.object(service, "ROOT", self.root),
                   patch.object(ipc, "BROKER_PIPE", str(self.broker_pipe)),
                   patch.object(ipc, "CLIENT_PIPE", str(self.client_pipe))]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.broker = service.BrokerRuntime(broker_cfg, self.root / "broker", self.stop)
        self.broker.background = lambda: None          # no Telegram poll in a test
        self.broker.sweeper = lambda: None
        self.client = service.ClientRuntime(self.client_cfg, self.stop)
        self.threads = []

    def serve(self):
        for runtime in (self.broker, self.client):
            thread = threading.Thread(target=runtime.serve, daemon=True)
            thread.start()
            self.threads.append(thread)

    def connect(self, path):
        end = time.monotonic() + 10
        while True:
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.connect(str(path))
                return probe
            except (FileNotFoundError, ConnectionRefusedError):
                probe.close()
                if time.monotonic() >= end:
                    raise
                time.sleep(0.02)

    def request(self, message):
        probe = self.connect(self.client_pipe)
        self.addCleanup(ipc.close, probe)
        ipc.send(probe, message)
        return ipc.receive(probe, deadline=time.monotonic() + 10)

    def message(self, op, credential=None, body=None):
        return {"room_id": "r1", "credential": credential, "op": op, "body": {} if body is None else body,
                "actor": {}, "deadline": time.monotonic() + 10}

    def tearDown(self):
        self.stop.set()
        for thread in self.threads:
            thread.join(10)
        self.assertFalse(any(thread.is_alive() for thread in self.threads), "a service loop did not stop")

    def test_register_then_accounts_travels_client_to_broker_and_back(self):
        self.serve()
        credential = self.request(self.message("register"))["result"]["credential"]
        self.assertEqual(len(credential), 64)
        stored = json.loads((self.root / "client" / "rooms.json").read_text(encoding="utf-8"))
        self.assertEqual(set(stored), {"r1"})
        self.assertNotIn(credential, json.dumps(stored))          # only the digest is stored
        reply = self.request(self.message("accounts", credential=credential))
        self.assertEqual(reply, {"result": {"accounts": []}})

    def test_a_wrong_credential_is_a_definite_pre_forward_refusal(self):
        self.serve()
        self.request(self.message("register"))
        reply = self.request(self.message("accounts", credential="0" * 64))
        self.assertEqual(reply.get("unforwarded"), True)
        self.assertIn("authentication refused", reply["error"])

    def test_the_runner_refuses_an_unknown_kind_and_an_unprotected_config(self):
        from pushbroker import policy
        with self.assertRaises(SystemExit):
            service.run("nobody")
        os.chmod(self.root / "client" / "config.json", 0o666)
        with self.assertRaisesRegex(policy.Refused, "owner or DACL invalid"):
            service.run("client", stop=threading.Event())
