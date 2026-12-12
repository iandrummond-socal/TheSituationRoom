"""P21-60/62: room/peer.py. owner_pid reads the live Windows TCP table (this test's own loopback sockets); frame_owned is judged on fake
process tables so every refusal has its own case.

    python -m unittest room.tests.test_peer
"""
import json
import os
import socket
import tempfile
import types
import unittest
from unittest import mock

from room import peer

FRAME = ("c:\\projects\\sample\\tsar\\frame\\.venv\\scripts\\pythonw.exe" if os.name == "nt"
         else "/tmp/projects/sample/tsar/frame/.venv/scripts/pythonw.exe")       # a backslash is no separator on POSIX
WEBVIEW = "c:\\program files (x86)\\microsoft\\edgewebview\\application\\155\\msedgewebview2.exe"


@unittest.skipUnless(os.name == "nt", "the process table and loopback table are read through Win32 (iphlpapi/kernel32)")
class OwnerPid(unittest.TestCase):
    def test_a_live_loopback_connection_resolves_to_its_own_process_and_a_closed_one_to_nothing(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)
        port = server.getsockname()[1]
        client = socket.create_connection(("127.0.0.1", port))
        accepted, _ = server.accept()
        self.addCleanup(accepted.close)
        client_port = client.getsockname()[1]
        self.assertEqual(peer.owner_pid(client_port, port), os.getpid())
        self.assertIsNone(peer.owner_pid(client_port, port + 1))                    # the pair must match, not just the client port
        client.close()
        accepted.close()
        self.assertIsNone(peer.owner_pid(client_port, port))                        # a closed socket has no owner


class FrameOwned(unittest.TestCase):
    def check(self, parents, info, pid=300, image=lambda: peer._normal(FRAME)):
        return peer.frame_owned(pid, parents=lambda: parents, process=lambda p: info.get(p), image=image)

    def test_a_lookalike_frame_tree_elsewhere_is_refused_and_the_exact_path_matches_in_any_case_or_slash_form(self):
        other = ("c:\\other\\tree\\frame\\.venv\\scripts\\pythonw.exe" if os.name == "nt"
                 else "/tmp/other/tree/frame/.venv/scripts/pythonw.exe")
        ok, why = self.check({300: 200, 200: 100}, {300: (WEBVIEW, 30), 200: (WEBVIEW, 20), 100: (other, 10)})
        self.assertFalse(ok)
        self.assertIn("not under the cockpit frame", why)
        # Another case and slash form is the same file only where the filesystem folds case (Windows).
        respelled = FRAME.upper().replace("\\", "/") if os.name == "nt" else FRAME.replace("\\", "/")
        self.assertEqual(self.check({300: 100}, {300: (WEBVIEW, 30), 100: (respelled, 10)})[0], True)

    def test_a_frame_the_machine_config_cannot_name_fails_closed(self):
        ok, why = self.check({300: 100}, {300: (WEBVIEW, 30), 100: (FRAME, 10)}, image=lambda: None)
        self.assertFalse(ok)
        self.assertIn("cannot be resolved", why)

    def test_frame_image_is_the_machine_configs_product_root_frame_venv_and_none_when_unresolvable(self):
        self.assertEqual(peer.frame_image(lambda: {"product_root": "C:/product"}), peer._normal("C:/product/frame/.venv/Scripts/pythonw.exe"))
        for failure in (peer.machine_config.MachineConfigError("bad"), KeyError("product_root"), OSError("gone")):
            def fails(failure=failure):
                raise failure
            self.assertIsNone(peer.frame_image(fails))
        self.assertIsNone(peer.frame_image(lambda: {}))

    def test_the_default_loader_reads_the_config_file_and_an_absent_one_fails_closed_with_no_registry(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ROOM_MACHINE_CONFIG": os.path.join(tmp, "config.json")}):
            self.assertIsNone(peer.frame_image())                       # no file: load() is {}, so no product_root
            with open(os.path.join(tmp, "config.json"), "w", encoding="utf-8") as stream:
                json.dump({"product_root": tmp}, stream)
            self.assertEqual(peer.frame_image(), peer._normal(os.path.join(tmp, "frame", ".venv", "Scripts", "pythonw.exe")))

    def test_a_webview_process_under_the_frame_host_passes(self):
        # network service 300 <- browser 200 <- frame pythonw 100, each started before its child
        self.assertEqual(self.check({300: 200, 200: 100}, {300: (WEBVIEW, 30), 200: (WEBVIEW, 20), 100: (FRAME, 10)}), (True, ""))

    def test_a_process_that_is_not_webview_is_refused_even_under_the_frame_host(self):
        ok, why = self.check({300: 100}, {300: ("c:\\program files\\python313\\python.exe", 30), 100: (FRAME, 10)})
        self.assertFalse(ok)
        self.assertIn("not a WebView2 process", why)

    def test_a_webview_that_is_not_under_the_frame_is_refused(self):
        ok, why = self.check({300: 200, 200: 1}, {300: (WEBVIEW, 30), 200: (WEBVIEW, 20), 1: ("c:\\windows\\explorer.exe", 5)})
        self.assertFalse(ok)
        self.assertIn("not under the cockpit frame", why)

    def test_a_parent_started_after_its_child_is_a_reused_pid_and_breaks_the_chain(self):
        ok, why = self.check({300: 200, 200: 100}, {300: (WEBVIEW, 30), 200: (WEBVIEW, 20), 100: (FRAME, 25)})
        self.assertFalse(ok)
        self.assertIn("not trustworthy", why)

    def test_an_unreadable_or_missing_process_is_refused(self):
        self.assertFalse(self.check({300: 200}, {300: (WEBVIEW, 30)})[0])           # the parent cannot be opened
        self.assertFalse(self.check({}, {300: (WEBVIEW, 30)})[0])                   # no parent row
        self.assertFalse(self.check({300: 200}, {})[0])                             # the caller itself cannot be opened

    def test_a_chain_longer_than_the_hop_limit_is_refused(self):
        n = peer.MAX_HOPS + 2
        parents = {300 - i: 300 - i - 1 for i in range(n)}
        info = {300 - i: (WEBVIEW, 300 - i) for i in range(n + 1)}
        info[300 - n] = (FRAME, 1)
        self.assertFalse(self.check(parents, info)[0])


class VendorAncestor(unittest.TestCase):
    CLAUDE, PY = "c:\\users\\someone\\.local\\bin\\claude.exe", "c:\\program files\\python313\\python.exe"

    CODEX = "c:\\program files\\windowsapps\\openai\\codex.exe"

    def find(self, parents, info, pid=300, images=("claude.exe",)):
        return peer.vendor_ancestor(pid, images, parents=lambda: parents, process=lambda p: info.get(p))

    def test_the_proxys_direct_claude_parent_is_found_with_its_start_time_and_image(self):
        self.assertEqual(self.find({300: 200}, {300: (self.PY, 30), 200: (self.CLAUDE, 20)}), (200, 20, "claude.exe"))

    def test_the_process_itself_counts_and_the_nearest_match_wins_over_one_further_up(self):
        self.assertEqual(self.find({300: 200, 200: 100}, {300: (self.CLAUDE, 30), 200: (self.PY, 20), 100: (self.CLAUDE, 10)}),
                         (300, 30, "claude.exe"))
        self.assertEqual(self.find({300: 200, 200: 100}, {300: (self.PY, 30), 200: (self.CLAUDE, 20), 100: (self.CLAUDE, 10)}),
                         (200, 20, "claude.exe"))

    def test_the_nearest_vendor_of_any_listed_image_wins_and_a_farther_one_is_never_reached(self):
        both = ("claude.exe", "codex.exe")
        # proxy <- codex.exe <- claude.exe: the Codex is the guest's app, the Claude above it is only who started that
        self.assertEqual(self.find({300: 200, 200: 100}, {300: (self.PY, 30), 200: (self.CODEX, 20), 100: (self.CLAUDE, 10)}, images=both),
                         (200, 20, "codex.exe"))
        # proxy <- claude.exe <- codex.exe: the reverse nesting resolves the nearer Claude
        self.assertEqual(self.find({300: 200, 200: 100}, {300: (self.PY, 30), 200: (self.CLAUDE, 20), 100: (self.CODEX, 10)}, images=both),
                         (200, 20, "claude.exe"))

    def test_a_lookalike_image_name_is_not_the_vendor(self):
        why = self.find({300: 200}, {300: (self.PY, 30), 200: ("c:\\tools\\notclaude.exe", 20)})
        self.assertIsInstance(why, str)
        self.assertIn("no claude.exe", why)

    def test_a_chain_with_no_vendor_a_missing_row_or_an_unreadable_process_gives_a_reason(self):
        for parents, info in (({300: 200}, {300: (self.PY, 30), 200: (self.PY, 20)}), ({}, {300: (self.PY, 30)}),
                              ({300: 200}, {300: (self.PY, 30)}), ({300: 200}, {})):
            with self.subTest(parents=parents):
                self.assertIsInstance(self.find(parents, info), str)
        self.assertIsInstance(self.find({}, {}, pid=None), str)

    def test_a_parent_started_after_its_child_is_a_reused_pid_and_is_refused(self):
        why = self.find({300: 200}, {300: (self.PY, 30), 200: (self.CLAUDE, 35)})
        self.assertIsInstance(why, str)
        self.assertIn("not trustworthy", why)

    def test_a_chain_longer_than_the_hop_limit_finds_nothing(self):
        n = peer.MAX_HOPS + 2
        parents = {300 - i: 300 - i - 1 for i in range(n)}
        info = {300 - i: (self.PY, 300 - i) for i in range(n)}
        info[300 - n] = (self.CLAUDE, 1)
        self.assertIsInstance(self.find(parents, info), str)
        info[300 - peer.MAX_HOPS] = (self.CLAUDE, 1)                # exactly MAX_HOPS parents up is still reached
        self.assertEqual(self.find(parents, info), (300 - peer.MAX_HOPS, 1, "claude.exe"))


@unittest.skipUnless(os.name != "nt", "lsof is the POSIX socket table")
class OwnerPidPosix(unittest.TestCase):
    """The macOS owner lookup: lsof parsed with an injected table, plus one live loopback pair."""

    def test_lsof_rows_are_read_as_pid_and_both_ports(self):
        done = types.SimpleNamespace(returncode=0, stderr="", stdout=(
            "p111\nn127.0.0.1:5000->127.0.0.1:8787\np222\nn127.0.0.1:5001->127.0.0.1:8787\nn*:9999\n"))
        self.assertEqual(peer._lsof_rows(run=lambda *a, **k: done), [(111, 5000, 8787), (222, 5001, 8787)])

    def test_only_one_owner_of_the_exact_pair_is_an_answer(self):
        with mock.patch.object(peer, "_lsof_rows", return_value=[(111, 5000, 8787)]):
            self.assertEqual(peer.owner_pid(5000, 8787), 111)
            self.assertIsNone(peer.owner_pid(5000, 8788))
        with mock.patch.object(peer, "_lsof_rows", return_value=[(111, 5000, 8787), (222, 5000, 8787)]):
            self.assertIsNone(peer.owner_pid(5000, 8787))

    def test_an_unavailable_or_failed_lsof_is_no_rows(self):
        def boom(*args, **kwargs):
            raise OSError("private sentinel")
        self.assertEqual(peer._lsof_rows(run=boom), [])
        self.assertEqual(peer._lsof_rows(run=lambda *a, **k: types.SimpleNamespace(returncode=2, stdout="", stderr="")), [])

    def test_a_live_loopback_connection_resolves_to_its_own_process(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)
        port = server.getsockname()[1]
        client = socket.create_connection(("127.0.0.1", port))
        accepted, _ = server.accept()
        self.addCleanup(accepted.close)
        try:
            self.assertEqual(peer.owner_pid(client.getsockname()[1], port), os.getpid())
        finally:
            client.close()


class FrameOwnedMac(unittest.TestCase):
    """macOS frame ownership: the WebKit helper's responsible process must be the frame that started the room."""

    WEBKIT = ("/System/Library/Frameworks/WebKit.framework/Versions/A/XPCServices/"
              "com.apple.WebKit.Networking.xpc/Contents/MacOS/com.apple.WebKit.Networking")

    def check(self, pid=300, frame=100, responsible=lambda p: 100, image=lambda p: FrameOwnedMac.WEBKIT):
        return peer.frame_owned_mac(pid, frame, responsible=responsible, image=image)

    def test_a_webkit_helper_responsible_to_the_frame_passes(self):
        self.assertEqual(self.check(), (True, ""))

    def test_a_process_that_is_not_a_webkit_helper_is_refused(self):
        ok, why = self.check(image=lambda p: "/usr/bin/python3")
        self.assertFalse(ok)
        self.assertIn("not a WebKit process", why)

    def test_a_helper_responsible_to_another_app_is_refused(self):
        ok, why = self.check(responsible=lambda p: 999)
        self.assertFalse(ok)
        self.assertIn("not under the cockpit frame", why)

    def test_an_unreadable_lookup_an_absent_frame_or_no_owner_refuses(self):
        def boom(pid):
            raise OSError("private sentinel")

        for kwargs in ({"responsible": boom}, {"image": boom}, {"frame": None}, {"frame": 0}, {"pid": None}, {"pid": 0}):
            with self.subTest(kwargs=kwargs):
                ok, why = self.check(**kwargs)
                self.assertFalse(ok)
                self.assertNotIn("sentinel", why)


if __name__ == "__main__":
    unittest.main()
