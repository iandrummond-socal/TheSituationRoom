"""The POSIX side of pushbroker.ipc: Unix-domain sockets stand in for the named pipes, with the same length-prefixed
frames and the peer-uid identity the pipe SDDL gives on Windows. Real sockets in a temp folder; nothing here is
Windows, so it skips there (test_push_ipc covers the named-pipe side).

    python -m unittest room.tests.test_push_ipc_posix
"""
import os
import pathlib
import socket
import stat
import struct
import tempfile
import threading
import time
import unittest

from pushbroker import ipc
from pushbroker.policy import Refused


@unittest.skipIf(os.name == "nt", "the Windows transport is named pipes, covered by test_push_ipc")
class SocketTransport(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(os.path.realpath(self._tmp.name))
        self.path = self.dir / "probe.sock"
        self.stop = threading.Event()

    def listener(self, path=None):
        server = ipc.pipe_server(str(path or self.path), ipc.sid("anyone"))
        self.addCleanup(server.close)
        return server

    def pair(self):
        """A listener from pipe_server and a connected client, with the accepted connection."""
        server = self.listener()
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(client.close)
        client.connect(str(self.path))
        conn = ipc.accept(server, self.stop)
        self.addCleanup(ipc.close, conn)
        return conn, client

    def test_the_socket_file_is_the_users_alone(self):
        self.listener()
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertTrue(stat.S_ISSOCK(os.stat(self.path).st_mode))

    def test_a_stale_socket_is_replaced_and_a_plain_file_is_refused(self):
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(self.path))
        stale.close()                                        # what a broker that ended leaves behind
        self.listener()                                      # replaced, not refused
        other = self.dir / "plain"
        other.write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(Refused, "not a socket"):
            ipc.pipe_server(str(other), ipc.sid("anyone"))

    def test_a_frame_round_trips_both_ways(self):
        server, client = self.pair()
        ipc.send(client, {"op": "push", "room_id": "r1"}, deadline=time.monotonic() + 5)
        self.assertEqual(ipc.receive(server, deadline=time.monotonic() + 5), {"op": "push", "room_id": "r1"})
        ipc.send(server, {"result": 1}, deadline=time.monotonic() + 5)
        self.assertEqual(ipc.receive(client, deadline=time.monotonic() + 5), {"result": 1})

    def test_the_idle_wait_reads_the_same_frame(self):
        server, client = self.pair()
        threading.Timer(0.1, lambda: ipc.send(client, {"hello": 1}, deadline=time.monotonic() + 5)).start()
        self.assertEqual(ipc.receive(server, timeout=5, stop=self.stop, wait_idle=True), {"hello": 1})

    def test_peer_identity_is_this_users_uid_on_both_ends(self):
        server, client = self.pair()
        self.assertEqual(ipc.peer_sid(client), str(os.getuid()))
        self.assertEqual(ipc.peer_sid(server), str(os.getuid()))

    def test_connect_names_the_peer_uid_and_refuses_another(self):
        self.listener()
        good = ipc.connect(str(self.path), str(os.getuid()), deadline=time.monotonic() + 5)
        self.addCleanup(good.close)
        self.path = self.dir / "second.sock"                # a fresh listener: a full backlog would block, not refuse
        self.listener()
        with self.assertRaisesRegex(Refused, "identity mismatch"):
            ipc.connect(str(self.path), str(os.getuid() + 1), deadline=time.monotonic() + 5)

    def test_connect_with_nobody_listening_names_the_wait_stage(self):
        with self.assertRaises(ipc.ConnectStageError) as caught:
            ipc.connect(str(self.path), str(os.getuid()), deadline=time.monotonic() + 0.3)
        self.assertEqual(caught.exception.stage, "wait")

    def test_an_oversized_frame_and_invalid_json_are_named_refusals(self):
        server, client = self.pair()
        client.sendall(struct.pack("!I", ipc.MAX_FRAME + 1))
        with self.assertRaisesRegex(Refused, "frame too large"):
            ipc.receive(server, deadline=time.monotonic() + 5)
        client.sendall(struct.pack("!I", 1) + b"{")
        with self.assertRaisesRegex(Refused, "invalid JSON"):
            ipc.receive(server, deadline=time.monotonic() + 5)

    def test_a_disconnect_and_an_expired_deadline_are_named(self):
        server, client = self.pair()
        with self.assertRaisesRegex(Refused, "deadline expired"):
            ipc.receive(server, deadline=time.monotonic() + 0.2)
        client.close()
        with self.assertRaisesRegex(Refused, "disconnected"):
            ipc.receive(server, deadline=time.monotonic() + 5)

    def test_accept_honours_stop(self):
        server = self.listener()
        self.stop.set()
        with self.assertRaisesRegex(Refused, "stopped"):
            ipc.accept(server, self.stop)


if __name__ == "__main__":
    unittest.main()
