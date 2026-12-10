"""R5 / P36-1: the GETs that serve the room's private content need the room token, and the frame's toast poller may instead prove it
is the live frame instance (peer.frame_host_owned), for the three toast paths only.

    python -m unittest room.tests.test_private_get
"""
import json
import os
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import peer, server
from room.server import make_server
from room.store import Store

PRIVATE = sorted(server.PRIVATE_GET) + ["/api/chair/oc/transcript", "/api/chair/oc/feed"]
PUBLIC = ["/api/identity", "/api/layouts", "/api/web-version"]
FRAME_IMAGE = r"c:\tsar\frame\.venv\scripts\pythonw.exe"


class Base(unittest.TestCase):
    def setUp(self):
        srv = make_server(Store(), "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.srv, self.url = srv, f"http://127.0.0.1:{srv.server_address[1]}"

    def status(self, path, headers=None, method="GET"):
        request = urllib.request.Request(self.url + path, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code


class Gate(Base):
    def test_every_private_path_refuses_no_token_and_a_wrong_one(self):
        for path in PRIVATE:
            if path == "/events":
                continue                                    # an open stream is read below, by HEAD
            with self.subTest(path=path):
                self.assertEqual(self.status(path), 403)
                self.assertEqual(self.status(path, {"X-Room-Token": "wrong"}), 403)

    def test_head_events_is_gated_too(self):
        self.assertEqual(self.status("/events", method="HEAD"), 403)
        self.assertEqual(self.status("/events", {"X-Room-Token": self.srv.token}, method="HEAD"), 200)

    def test_the_token_opens_the_private_reads(self):
        for path in ("/api/state", "/api/stream?since=0&limit=5", "/api/guests", "/api/keys", "/api/spawns"):
            with self.subTest(path=path):
                self.assertNotEqual(self.status(path, {"X-Room-Token": self.srv.token}), 403)

    def test_the_public_paths_need_nothing(self):
        for path in PUBLIC:
            with self.subTest(path=path):
                self.assertEqual(self.status(path), 200)

    def test_the_private_set_is_exactly_the_reviewed_one(self):
        self.assertEqual(sorted(server.PRIVATE_GET), sorted({
            "/api/state", "/api/phases", "/api/notices", "/api/stream", "/events", "/api/activity", "/api/projectmap", "/api/conversation",
            "/api/huddle", "/api/huddle/cross", "/api/guests", "/api/keys", "/api/desk/answered", "/api/lists", "/api/cmds", "/api/progress",
            "/api/directives", "/api/spawns", "/api/away", "/api/approvals", "/api/steward/topbar", "/api/remote", "/api/steward/pushlog", "/api/push/status"}))
        self.assertEqual(sorted(server.TOAST_GET), ["/api/notices", "/api/phases", "/api/state"])


class FrameHost(Base):
    """The toast poller sends no token. A proved frame host gets the three toast paths and nothing else."""

    def proved(self, ok=True, pid=4242):
        return mock.patch.multiple(peer, owner_pid=mock.Mock(return_value=pid), frame_host_owned=mock.Mock(return_value=(ok, "")))

    def test_a_proved_frame_host_reads_the_toast_paths_without_a_token(self):
        with self.proved():
            for path in sorted(server.TOAST_GET):
                with self.subTest(path=path):
                    self.assertNotEqual(self.status(path), 403)

    def test_a_proved_frame_host_gets_no_other_private_path(self):
        with self.proved():
            for path in PRIVATE:
                if path in server.TOAST_GET or path == "/events":
                    continue
                with self.subTest(path=path):
                    self.assertEqual(self.status(path), 403)

    def test_an_unproved_caller_and_an_ambiguous_owner_are_refused(self):
        with self.proved(ok=False):
            self.assertEqual(self.status("/api/state"), 403)
        with self.proved(pid=None):
            self.assertEqual(self.status("/api/state"), 403)

    def test_a_page_with_an_origin_header_is_not_the_poller(self):
        with self.proved():
            self.assertEqual(self.status("/api/state", {"Origin": "http://evil.example"}), 403)

    def test_a_wrong_token_is_not_rescued_by_the_proof(self):
        with self.proved():
            self.assertEqual(self.status("/api/state", {"X-Room-Token": "wrong"}), 403)

    def test_a_proof_that_raises_fails_closed(self):
        with mock.patch.object(peer, "owner_pid", side_effect=OSError("table")):
            self.assertEqual(self.status("/api/state"), 403)


class HostProof(unittest.TestCase):
    """peer.frame_host_owned: the socket owner must be the pid AND creation time the frame wrote, on the registered frame image."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = pathlib.Path(self.dir.name)

    def marker(self, **fields):
        (self.state / "instance.json").write_text(json.dumps(dict({"pid": 100, "created": 777, "broker": {"key": "secret"}}, **fields)), encoding="utf-8")

    def check(self, pid=100, image=FRAME_IMAGE, created=777, frame=FRAME_IMAGE):
        return peer.frame_host_owned(pid, state=self.state, process=lambda p: (image, created) if p == pid else None, image=lambda: frame)

    def test_the_live_frame_instance_passes(self):
        self.marker()
        self.assertEqual(self.check(), (True, ""))

    def test_a_second_process_on_the_same_image_fails(self):
        self.marker()
        self.assertFalse(self.check(pid=200)[0])

    def test_a_recycled_pid_with_another_creation_time_fails(self):
        self.marker()
        self.assertFalse(self.check(created=778)[0])

    def test_another_executable_fails(self):
        self.marker()
        self.assertFalse(self.check(image=r"c:\other\pythonw.exe")[0])
        self.assertFalse(self.check(image=r"c:\x\msedgewebview2.exe")[0])

    def test_an_old_marker_without_created_or_a_bad_marker_fails(self):
        (self.state / "instance.json").write_text(json.dumps({"pid": 100}), encoding="utf-8")
        self.assertFalse(self.check()[0])
        for bad in ({"pid": 100, "created": 0}, {"pid": True, "created": 777}, {"pid": 100, "created": "777"}, {"pid": -1, "created": 777}):
            self.marker(**bad)
            with self.subTest(bad=bad):
                self.assertFalse(self.check()[0])
        (self.state / "instance.json").write_text("not json", encoding="utf-8")
        self.assertFalse(self.check()[0])

    def test_no_marker_or_an_unresolved_registry_fails_closed(self):
        self.assertFalse(self.check()[0])
        self.marker()
        self.assertFalse(self.check(frame=None)[0])

    def test_the_reason_never_echoes_the_marker(self):
        self.marker()
        self.assertNotIn("secret", " ".join(self.check(pid=200)[1:]))


@unittest.skipUnless(os.name == "nt", "the venv pythonw.exe redirector and the WebView2 frame are Windows")
class RedirectorShape(unittest.TestCase):
    """The frame as it really runs (measured on the live box): the venv's pythonw.exe is a redirector that starts the base interpreter, and
    the base interpreter is the process that owns the toast poller's sockets. A stub that returns the venv path for the socket owner
    cannot see that, which is how the first frame_host_owned refused the real frame."""
    BASE = r"c:\program files\python313\pythonw.exe"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = pathlib.Path(self.dir.name)
        (root / "frame" / ".venv" / "Scripts").mkdir(parents=True)
        self.redirector = str(root / "frame" / ".venv" / "Scripts" / "pythonw.exe").lower()
        self.cfg = root / "frame" / ".venv" / "pyvenv.cfg"
        self.cfg.write_text("home = C:\\Program Files\\Python313\nversion = 3.13.14\n", encoding="utf-8")
        self.state = root / "state"
        self.state.mkdir()
        self.mark(43444, 2000)
        self.procs = {3412: (self.redirector, 1000), 43444: (self.BASE, 2000), 5555: (self.BASE, 2000), 6666: (r"c:\other\pythonw.exe", 900)}
        self.parent = {43444: 3412, 5555: 6666}

    def mark(self, pid, created):
        (self.state / "instance.json").write_text(json.dumps({"pid": pid, "created": created, "broker": "x"}), encoding="utf-8")

    def check(self, pid=43444):
        return peer.frame_host_owned(pid, state=self.state, process=self.procs.get, image=lambda: self.redirector,
                                     parents=lambda: dict(self.parent))

    def test_the_real_two_process_shape_is_admitted(self):
        self.assertEqual(self.check(), (True, ""))

    def test_the_base_interpreter_under_another_parent_is_refused(self):
        self.mark(5555, 2000)
        self.assertFalse(self.check(5555)[0])

    def test_a_parent_that_is_the_base_interpreter_is_refused(self):
        self.procs[3412] = (self.BASE, 1000)
        self.assertFalse(self.check()[0])

    def test_a_parent_that_started_after_the_child_is_refused(self):
        self.procs[3412] = (self.redirector, 3000)
        self.assertFalse(self.check()[0])

    def test_a_missing_parent_or_process_is_refused(self):
        self.parent.pop(43444)
        self.assertFalse(self.check()[0])
        self.parent[43444] = 3412
        del self.procs[3412]
        self.assertFalse(self.check()[0])

    def test_a_missing_or_relative_home_is_refused(self):
        self.cfg.write_text("home = python313\n", encoding="utf-8")
        self.assertFalse(self.check()[0])
        self.cfg.unlink()
        self.assertFalse(self.check()[0])

    def test_a_recycled_pid_with_another_creation_time_is_refused(self):
        self.procs[43444] = (self.BASE, 2001)
        self.assertFalse(self.check()[0])

    def test_the_venv_executable_itself_is_still_admitted(self):
        self.mark(3412, 1000)
        self.assertEqual(self.check(3412), (True, ""))


@unittest.skipUnless(os.name == "nt", "the process snapshot is Win32 (peer.ctypes.WinDLL)")
class SnapshotFailure(unittest.TestCase):
    def test_a_failed_process_snapshot_is_an_empty_table_and_nothing_raises(self):
        k32 = mock.MagicMock()
        k32.CreateToolhelp32Snapshot.return_value = peer.INVALID_HANDLE
        with mock.patch.object(peer.ctypes, "WinDLL", return_value=k32):
            self.assertEqual(peer._parents(), {})
        k32.Process32FirstW.assert_not_called()
        k32.CloseHandle.assert_not_called()


if __name__ == "__main__":
    unittest.main()
