"""shim.py. The ConPTY tests are REAL: a real pseudoconsole and a Python child that writes what it
receives to a file (the shape proven in canon/evidence/conpty_probe.py). No Claude, zero tokens.

    python -m unittest discover -s room/tests -t .
"""
import ctypes
import json
import os
import pathlib
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from ctypes import wintypes

from room import shim
from room.shim import PseudoConsole, ShimError

CHILD_CAP_S = 120


def setUpModule():
    # shim.py is the ConPTY pane runtime; on POSIX the pane is a pty, pinned by test_spawn.HeadlessLaunch.
    if sys.platform != "win32":
        raise unittest.SkipTest("the ConPTY shim suite is Windows-only; the POSIX pane is test_spawn.HeadlessLaunch")


def _capped(source, seconds=CHILD_CAP_S):
    """A test child that ends itself after `seconds` (None: never). A shim ends when its child does, and a test's shim can be
    detached or hold a hidden console, so a test parent that dies (killed, timed out) strands both and the RAM with them
    (cc5#3). The cap bounds that to two minutes without a cleanup owner that must itself survive."""
    if seconds is None:
        return source
    return ("import os, threading\n"
            f"_cap = threading.Timer({seconds}, os._exit, [0]); _cap.daemon = True; _cap.start()\n") + source


# The child reads its console, which is the pseudoconsole, and writes each line to a file.
CHILD = _capped("import sys; f=open(sys.argv[1],'a',encoding='utf-8'); c=open('CONIN$','r',encoding='utf-8')\n"
                "for line in c:\n"
                "    f.write(line); f.flush()\n"
                "    if line.strip()=='QUIT': break\n")


def wait_for(path, text, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.exists() and text in path.read_text(encoding="utf-8"):
            return True
        time.sleep(0.1)
    return False


class CodePages(unittest.TestCase):
    """Item 3, 9-23: the pane starts at code page 437 and the pumps move ConPTY's UTF-8 as raw bytes."""

    class FakeK32:
        def __init__(self, cp_in, cp_out):
            self.cp = [cp_in, cp_out]
            self.calls = []

        def GetConsoleCP(self):
            return self.cp[0]

        def GetConsoleOutputCP(self):
            return self.cp[1]

        def SetConsoleCP(self, n):
            self.calls.append(("in", n))
            self.cp[0] = n

        def SetConsoleOutputCP(self, n):
            self.calls.append(("out", n))
            self.cp[1] = n

    def test_both_pages_go_to_utf8_and_come_back(self):
        k = self.FakeK32(437, 437)
        was = shim._code_pages(k, (shim.UTF8, shim.UTF8))
        self.assertEqual((was, k.cp), ((437, 437), [65001, 65001]))
        shim._code_pages(k, was)
        self.assertEqual(k.cp, [437, 437])

    def test_run_sets_utf8_before_the_pumps_and_restores_in_finally(self):
        """run() needs a real console, so its wiring is checked at source, the way test_slice3 checks bridge_pass."""
        import inspect
        src = inspect.getsource(shim.run)
        body, fin = src.split("    finally:", 1)
        self.assertIn("code_pages = _code_pages(k32, (UTF8, UTF8))", body)
        self.assertLess(body.index("_code_pages(k32, (UTF8, UTF8))"), body.index("_serve("))
        self.assertIn("_code_pages(k32, code_pages)", fin)


class StartupInfo(unittest.TestCase):
    def test_null_std_handles_always(self):
        si = shim.startup_info(None)
        self.assertTrue(si.StartupInfo.dwFlags & shim.STARTF_USESTDHANDLES)
        self.assertFalse(si.StartupInfo.hStdInput)
        self.assertFalse(si.StartupInfo.hStdOutput)
        self.assertFalse(si.StartupInfo.hStdError)
        self.assertEqual(si.StartupInfo.cb, ctypes.sizeof(shim.STARTUPINFOEXW))


class RealConPTY(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.out = self.dir / "received.txt"
        self.pty = PseudoConsole(100, 30)
        self.pty.spawn(_cmd(self.out))
        # Drain output, or conhost blocks once its buffer fills.
        self._drain = threading.Thread(target=lambda: [None for _ in iter(lambda: self.pty.read(), b"")], daemon=True)
        self._drain.start()

    def tearDown(self):
        try:
            self.pty.write(b"QUIT\r")
            self.pty.wait(5)
        finally:
            self.pty.close()
            self._tmp.cleanup()

    def test_keys_reach_the_child(self):
        self.pty.write(b"ROOM-KEYS-OK\r")
        self.assertTrue(wait_for(self.out, "ROOM-KEYS-OK"), "the child never received the keys")

    def test_resize_is_forwarded(self):
        self.pty.resize(80, 20)
        self.assertEqual(self.pty.size, (80, 20))
        self.pty.write(b"AFTER-RESIZE\r")
        self.assertTrue(wait_for(self.out, "AFTER-RESIZE"), "the child stopped receiving after a resize")

    def test_injection_end_to_end(self):
        chair = "t" + secrets.token_hex(4)          # a pipe name no other run can hold
        saved = shim.CHAIRS
        shim.CHAIRS = self.dir
        try:
            (self.dir / chair).mkdir()
            key = secrets.token_bytes(32)
            (self.dir / chair / "inject.key").write_text(key.hex(), encoding="ascii")
            stop = threading.Event()
            ln = shim.listen(chair, key)
            threading.Thread(target=shim.serve_injections, args=(self.pty, chair, ln, stop), daemon=True).start()
            echo = shim.inject(chair, "ROOM-INJECT-OK")
            self.assertEqual(echo["chair"], chair)
            self.assertEqual(echo["bytes"], len("ROOM-INJECT-OK") + 1)
            self.assertTrue(wait_for(self.out, "ROOM-INJECT-OK"), "the injected line never reached the child")
            with self.assertRaises(ShimError) as c:
                shim.inject(chair, "two\nlines")
            self.assertIn("one line", str(c.exception))
            stop.set()
        finally:
            shim.CHAIRS = saved


def _cmd(out):
    script = pathlib.Path(out).with_name("child.py")
    script.write_text(CHILD, encoding="utf-8")
    return f'"{sys.executable}" "{script}" "{out}"'


# A generation's vendor stand-in: it starts a grandchild, records its pid, then writes every line its console receives
# to a file. The grandchild gets its OWN hidden console (CREATE_NO_WINDOW), the way a vendor's background servers
# can: closing the pseudoconsole ends everything attached to it, so a grandchild on the shared console would die
# without the job and prove nothing about it.
GEN_CHILD = ("import subprocess, sys\n"
             "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], creationflags=0x08000000)\n"
             "open(sys.argv[2], 'w').write(str(g.pid))\n" + CHILD)


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


def _children(pid):
    """[(pid, image)] of `pid`'s direct children now (a Toolhelp snapshot): what the retire pin asks of the shim."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for f in (k.Process32FirstW, k.Process32NextW):
        f.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k.CreateToolhelp32Snapshot(0x2, 0)                  # TH32CS_SNAPPROCESS
    e, out = _PROCESSENTRY32W(), []
    e.dwSize = ctypes.sizeof(e)
    try:
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.th32ParentProcessID == pid:
                out.append((e.th32ProcessID, e.szExeFile))
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return out


class Generations(unittest.TestCase):
    """W1 lane T with the REAL shim.py: two generations of one chair, each in its own hidden console, each hosting a
    child that starts a grandchild. Zero tokens, no WT window."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.chair = "t" + secrets.token_hex(4)          # pipe names no other run can hold
        (self.root / "child.py").write_text(GEN_CHILD, encoding="utf-8")
        self.gens, self.procs = {}, []
        self.addCleanup(self._cleanup)                     # runs even when a launch below fails, unlike tearDown
        for g in (1, 2):
            self.gens[g] = self._launch(g)

    def _launch(self, g):
        d = self.root / self.chair / f"g{g}"
        d.mkdir(parents=True)
        (d / "inject.key").write_text(secrets.token_hex(32), encoding="ascii")
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0                                  # a real console, hidden: run() needs one
        key, nonce = f"{self.chair}.g{g}", secrets.token_hex(4)
        self.procs.append(subprocess.Popen(
            [sys.executable, str(pathlib.Path(shim.__file__)), "--chair", self.chair, "--key", key, "--dir", str(d),
             "--nonce", nonce, "--cwd", str(d), "--", sys.executable, str(self.root / "child.py"), str(d / "got.txt"),
             str(d / "grandchild.pid")], creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=si))
        end = time.monotonic() + 15
        while time.monotonic() < end:
            try:
                r = json.loads((d / "shim.json").read_text(encoding="utf-8"))
                # The pid FILE can exist before the child has written the pid into it (oc#75: a flaky int('')), so wait
                # for a pid that parses, not for the file.
                gpid = int((d / "grandchild.pid").read_text())
                if r.get("nonce") == nonce:
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.1)
        else:
            self.fail(f"generation {g}'s shim never reported in")
        h = shim.k32.OpenProcess(shim.PROCESS_QUERY_LIMITED_INFORMATION, False, gpid)
        gcreated = shim.created_at(h)
        shim.k32.CloseHandle(h)
        return {"key": key, "generation": g, "dir": str(d),
                "shim": {"pid": r["shim_pid"], "created": r["shim_created"]},
                "child": {"pid": r["child_pid"], "created": r["child_created"]}, "grandchild": (gpid, gcreated)}

    def _cleanup(self):
        idents = [i for rt in self.gens.values() for i in ((rt["shim"]["pid"], rt["shim"]["created"]),
                                                           (rt["child"]["pid"], rt["child"]["created"]), rt["grandchild"])]
        for ident in idents:
            if shim.alive(*ident):                         # identity-checked: only what this test started
                h = shim.k32.OpenProcess(shim.PROCESS_TERMINATE, False, ident[0])
                shim.k32.TerminateProcess(h, 1)
                shim.k32.CloseHandle(h)
        for p in self.procs:                              # a shim this test started, even one that never reported
            if p.poll() is None:
                p.kill()                                    # its job closes with it and takes the child's tree
            p.wait(10)
        # A killed child's handles close a moment after its exit code is set, so its got.txt can still be open when
        # the directory goes: retry, rather than fail a passing test on the OS's timing.
        end = time.monotonic() + 10
        while True:
            try:
                self._tmp.cleanup()
                return
            except PermissionError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.2)

    def got(self, g):
        return pathlib.Path(self.gens[g]["dir"], "got.txt")

    def test_each_generation_hears_only_its_own_pipe(self):
        shim.inject(self.gens[1], "TO-G1")
        shim.inject(self.gens[2], "TO-G2")
        self.assertTrue(wait_for(self.got(1), "TO-G1") and wait_for(self.got(2), "TO-G2"))
        self.assertNotIn("TO-G2", self.got(1).read_text(encoding="utf-8"))
        self.assertNotIn("TO-G1", self.got(2).read_text(encoding="utf-8"))

    def test_the_other_generations_key_is_refused(self):
        crossed = dict(self.gens[2], dir=self.gens[1]["dir"])     # g2's pipe, g1's key
        with self.assertRaises(ShimError):
            shim.inject(crossed, "WRONG-KEY")
        time.sleep(0.5)
        self.assertNotIn("WRONG-KEY", self.got(2).read_text(encoding="utf-8") if self.got(2).exists() else "")

    def test_stop_ends_one_generation_its_child_and_grandchild_and_nothing_else(self):
        g1, g2 = self.gens[1], self.gens[2]
        self.assertTrue(shim.alive(*g1["grandchild"]))
        out = shim.stop(g1, others=[g2])
        self.assertEqual(out["stopped"], g1["key"])
        self.assertEqual(out["others_alive"], [g2["key"]])
        v = out["verified"]
        self.assertEqual((v["shim_gone"], v["child_gone"], v["pipe_closed"], v["stopped_by"]), (True, True, True, "room"))
        self.assertIn("pipe", v["how"])
        self.assertFalse(shim.alive(*g1["grandchild"]), "the job did not take the grandchild")
        self.assertEqual(self.procs[0].wait(10), 0, "a room stop exits 0, so WT closes the tab")
        for ident in ((g2["shim"]["pid"], g2["shim"]["created"]), (g2["child"]["pid"], g2["child"]["created"]), g2["grandchild"]):
            self.assertTrue(shim.alive(*ident))
        shim.inject(g2, "G2-STILL-HERE")
        self.assertTrue(wait_for(self.got(2), "G2-STILL-HERE"))

    def test_a_stop_that_leaves_another_generation_dead_is_not_a_clean_stop(self):
        """`others` is checked after the stop: one that no longer answers makes the stop an error, not a success."""
        g1, g2 = self.gens[1], self.gens[2]
        gone = dict(g2, shim={"pid": g2["shim"]["pid"], "created": 1})      # g2's record, no longer its process
        with self.assertRaises(ShimError) as c:
            shim.stop(g1, others=[gone])
        self.assertIn("did not answer afterwards", str(c.exception))
        self.assertFalse(shim.alive(g1["shim"]["pid"], g1["shim"]["created"]), "g1 itself was still stopped")

    def test_a_record_that_no_longer_matches_kills_nothing(self):
        """A pid the box has reused is not the process spawn recorded: nothing is killed, and it says so."""
        g2 = self.gens[2]
        stale = {"key": "t-gone.g9", "dir": g2["dir"], "shim": {"pid": g2["shim"]["pid"], "created": 1},
                 "child": {"pid": g2["child"]["pid"], "created": 1}}
        out = shim.stop(stale, timeout=1)
        self.assertIn("nothing was killed", out["verified"]["how"])
        self.assertTrue(shim.alive(g2["shim"]["pid"], g2["shim"]["created"]), "a live shim with that pid was killed")

    def test_host_answers_for_its_own_generation(self):
        """Outside a WT pane there is no hosting window (a hidden console has no owner): the answer says so, per
        generation, rather than failing. The WT case is measured live (`from_cc2_to_oc_132.md` probe)."""
        for g in (1, 2):
            echo = shim._call(self.gens[g], {"host": True})
            self.assertEqual(echo["key"], self.gens[g]["key"])
            self.assertIn("hwnd", echo)
        self.assertIsNone(shim.host(self.gens[1]))

    def test_a_pane_from_before_generations_is_refused_by_name(self):
        with self.assertRaises(ShimError) as c:
            shim.stop({"key": self.chair, "dir": self.gens[1]["dir"], "generation": None})
        self.assertIn("spawned before generations", str(c.exception))

    def test_retire_ends_the_childs_processes_keeps_the_child_and_refuses_input(self):
        """oc g59 room:41001: the grandchild (in the job) is ended, the child and its shim stay up, the job holds the
        child alone, and nothing typed reaches it afterwards. The other generation is untouched, and stop still works."""
        g1, g2 = self.gens[1], self.gens[2]
        # The pseudoconsole's conhost is the SHIM's child, made before the job, so never a job member. (A conhost the
        # vendor's own children get, like the grandchild's hidden console, IS in the job and is ended with them.)
        pty_hosts = [pid for pid, image in _children(g1["shim"]["pid"]) if image.lower() == "conhost.exe"]
        self.assertTrue(pty_hosts, "positive control: the shim hosts no conhost, so this pin would prove nothing")
        out = shim.retire(g1)
        self.assertEqual((out["retired"], out["left"]), (g1["key"], [g1["child"]["pid"]]))
        self.assertIn(g1["grandchild"][0], [pid for pid, _ in out["killed"]])
        self.assertFalse(set(pty_hosts) & {pid for pid, _ in out["killed"]}, (pty_hosts, out["killed"]))
        self.assertTrue(all(shim.alive(pid) for pid in pty_hosts), "the pane's own conhost did not survive the retire")
        self.assertFalse(shim.alive(*g1["grandchild"]), "the retire did not end the grandchild")
        for ident in ((g1["shim"]["pid"], g1["shim"]["created"]), (g1["child"]["pid"], g1["child"]["created"])):
            self.assertTrue(shim.alive(*ident), "a retire must keep the pane up")
        for send in (lambda: shim.inject(g1, "AFTER-RETIRE"), lambda: shim.keys(g1, "x")):
            with self.assertRaises(ShimError) as c:
                send()
            self.assertIn("retired", str(c.exception))
        time.sleep(0.5)
        self.assertNotIn("AFTER-RETIRE", self.got(1).read_text(encoding="utf-8") if self.got(1).exists() else "")
        self.assertTrue(shim.ping(g1))
        self.assertTrue(shim.alive(*g2["grandchild"]), "a retire reached another generation")
        v = shim.stop(g1, others=[g2])["verified"]
        self.assertEqual((v["shim_gone"], v["child_gone"], v["pipe_closed"]), (True, True, True))


class EndByIdentityFallback(unittest.TestCase):
    """R14a: the hung-shim fallback ends a process on ONE handle (shim.end_by_identity), never alive() then a second open."""

    def setUp(self):
        self.proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (self.proc.kill(), self.proc.wait(10)))
        h = shim.k32.OpenProcess(shim.PROCESS_QUERY_LIMITED_INFORMATION, False, self.proc.pid)
        self.created = shim.created_at(h)
        shim.k32.CloseHandle(h)

    def test_the_recorded_process_is_ended(self):
        how = shim._end_by_identity((self.proc.pid, self.created), "pipe down")
        self.assertIn("terminated by identity", how)
        self.assertIsNotNone(self.proc.wait(10))

    def test_a_pid_with_another_creation_time_is_left_alone(self):
        how = shim._end_by_identity((self.proc.pid, self.created + 1), "pipe down")
        self.assertIn("nothing was killed", how)
        self.assertIsNone(self.proc.poll(), "a reused pid was terminated")

    def test_a_wmi_creation_time_within_the_slack_ends_the_process_and_one_beyond_it_does_not(self):
        """P46-21: a census row's creation time comes from WMI, which differs from the handle's by a few ticks; the slack is only the caller's."""
        self.assertEqual(shim.end_by_identity(self.proc.pid, self.created + 21, slack=20), "reused")
        self.assertEqual(shim.end_by_identity(self.proc.pid, self.created + 1), "reused")             # no slack: exact, as before
        self.assertIsNone(self.proc.poll(), "a process outside the slack was terminated")
        self.assertEqual(shim.end_by_identity(self.proc.pid, self.created - 20, slack=20), "stopped")
        self.assertIsNotNone(self.proc.wait(10))

    def test_it_never_does_the_two_step_liveness_then_open(self):
        from unittest import mock
        with mock.patch.object(shim, "alive", side_effect=AssertionError("alive() then a second open")):
            shim._end_by_identity((self.proc.pid, self.created + 1), "pipe down")

    def test_a_terminate_that_does_not_take_raises_by_name(self):
        from unittest import mock
        with mock.patch.object(shim, "end_by_identity", return_value="NOT stopped: still running 5.0s after TerminateProcess"):
            with self.assertRaises(ShimError) as c:
                shim._end_by_identity((self.proc.pid, self.created), "pipe down")
        self.assertIn("NOT stopped", str(c.exception))


class EndByIdentityClassification(unittest.TestCase):
    """Fable shim F1/F2: a terminate-rights open denied on a reused pid reads "reused", and a terminate that lost a race with the
    process's own exit reads "gone"; neither ever kills on a query-only handle. A fake k32 drives each Windows answer."""

    CREATED, QUERY, FULL = 100, 11, 22

    def run_end(self, *, open_full, open_query=None, created_of=None, terminate=True, exit_codes=(shim.STILL_ACTIVE,), err=5, slack=0):
        from unittest import mock
        k = mock.Mock()
        opened = []

        def open_process(access, inherit, pid):
            opened.append(access)
            if access & shim.PROCESS_TERMINATE:
                return open_full
            return open_query

        codes = list(exit_codes)

        def exit_code(h, ref):
            ref._obj.value = codes.pop(0) if len(codes) > 1 else codes[0]
            return 1

        k.OpenProcess.side_effect = open_process
        k.GetExitCodeProcess.side_effect = exit_code
        k.TerminateProcess.return_value = int(terminate)
        k.WaitForSingleObject.return_value = shim.WAIT_OBJECT_0
        with mock.patch.object(shim, "k32", k), mock.patch.object(shim.ctypes, "get_last_error", return_value=err), \
                mock.patch.object(shim, "created_at", side_effect=lambda h: (created_of or {}).get(h)):
            return shim.end_by_identity(7, self.CREATED, slack=slack), k

    def test_a_denied_open_reads_reused_only_beyond_the_slack(self):
        out, _ = self.run_end(open_full=None, open_query=self.QUERY, created_of={self.QUERY: self.CREATED + 5}, slack=20)
        self.assertEqual(out, "NOT stopped: OpenProcess failed, Windows error 5")      # within the slack it is the same process: unproven, not reused
        out, _ = self.run_end(open_full=None, open_query=self.QUERY, created_of={self.QUERY: self.CREATED + 21}, slack=20)
        self.assertEqual(out, "reused")

    def test_a_denied_open_on_a_reused_pid_reads_reused_and_never_terminates(self):
        out, k = self.run_end(open_full=None, open_query=self.QUERY, created_of={self.QUERY: self.CREATED + 1})
        self.assertEqual(out, "reused")
        k.TerminateProcess.assert_not_called()
        k.CloseHandle.assert_called_once_with(self.QUERY)

    def test_a_denied_open_that_matches_or_cannot_be_read_stays_not_stopped_with_the_original_error(self):
        for name, query, created_of in (("matched", self.QUERY, {self.QUERY: self.CREATED}),
                                        ("unreadable time", self.QUERY, {}), ("query open fails too", None, {})):
            with self.subTest(name):
                out, k = self.run_end(open_full=None, open_query=query, created_of=created_of)
                self.assertEqual(out, "NOT stopped: OpenProcess failed, Windows error 5")
                k.TerminateProcess.assert_not_called()

    def test_a_failed_terminate_on_a_process_that_has_exited_reads_gone(self):
        out, _ = self.run_end(open_full=self.FULL, created_of={self.FULL: self.CREATED}, terminate=False,
                              exit_codes=(shim.STILL_ACTIVE, 0))
        self.assertEqual(out, "gone")

    def test_a_failed_terminate_on_a_running_process_keeps_the_original_error(self):
        out, k = self.run_end(open_full=self.FULL, created_of={self.FULL: self.CREATED}, terminate=False, err=5)
        self.assertEqual(out, "NOT stopped: TerminateProcess failed, Windows error 5")
        k.CloseHandle.assert_called_once_with(self.FULL)


class OrphanNeverForceEnded(unittest.TestCase):
    """R13a: a runtime found on disk by the orphan sweep (orphan=True) is stopped through its authenticated pipe or not at all.
    A forged report naming a real, unrelated process, with no pipe behind it, must cost that process nothing."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (self.proc.kill(), self.proc.wait(10)))
        h = shim.k32.OpenProcess(shim.PROCESS_QUERY_LIMITED_INFORMATION, False, self.proc.pid)
        ident = {"pid": self.proc.pid, "created": shim.created_at(h)}
        shim.k32.CloseHandle(h)
        # No inject.key and no listener in this dir: the pipe cannot answer, whatever the report claims.
        self.runtime = {"key": "t-forged.g1", "generation": 1, "dir": self.tmp.name, "shim": ident, "child": dict(ident)}

    def test_a_dead_pipe_refuses_by_name_and_terminates_nothing(self):
        from unittest import mock
        with mock.patch.object(shim, "end_by_identity", side_effect=AssertionError("force-ended")), \
                mock.patch.object(shim.k32, "TerminateProcess", side_effect=AssertionError("TerminateProcess")):
            with self.assertRaises(ShimError) as c:
                shim.stop(dict(self.runtime, orphan=True), timeout=1)
        self.assertIn("not force-ended", str(c.exception))
        self.assertIsNone(self.proc.poll(), "an unrelated process named by a forged report was ended")

    def test_the_same_dead_pipe_on_a_room_written_runtime_still_falls_back(self):
        out = shim.stop(self.runtime, timeout=3)            # shim and child are the one sleeper; the fallback ends it by identity
        self.assertIn("terminated by identity", out["verified"]["how"])
        self.assertIsNotNone(self.proc.wait(10), "the unmarked fallback no longer ends a hung shim")

    def test_the_marker_survives_the_adapters_forwarding(self):
        from room import adapter
        seen = []
        a = adapter.ClaudeAdapter.__new__(adapter.ClaudeAdapter)
        a._stopper = lambda handle, others=(): seen.append(handle)
        a.chair = "t"
        a.stop(dict(self.runtime, orphan=True))
        self.assertTrue(seen[0].get("orphan"))


class Alive(unittest.TestCase):
    """The room's one liveness check (occ `_75` #2): by pid, and by identity when a creation time is given."""

    def test_by_pid_and_by_identity(self):
        import os
        h = shim.k32.OpenProcess(shim.PROCESS_QUERY_LIMITED_INFORMATION, False, os.getpid())
        created = shim.created_at(h)
        shim.k32.CloseHandle(h)
        self.assertTrue(shim.alive(os.getpid()))
        self.assertTrue(shim.alive(os.getpid(), created))
        self.assertFalse(shim.alive(os.getpid(), created + 1), "a creation time that does not match is not this process")
        for bad in (0, -1, None, "12"):
            self.assertFalse(shim.alive(bad), bad)

    def test_the_adapter_asks_the_same_check(self):
        import inspect
        from room import adapter
        self.assertIn("shim.alive(pid, created)", inspect.getsource(adapter.pid_alive))

    def test_a_reused_pid_is_not_the_recorded_shim(self):
        """P37-6A R14b: pane_witness asks the report's (shim_pid, shim_created), so a live process on a dead shim's pid reads
        as gone; a report with no shim_created keeps the bare-pid check."""
        import json
        import os
        import tempfile
        from room import adapter
        h = shim.k32.OpenProcess(shim.PROCESS_QUERY_LIMITED_INFORMATION, False, os.getpid())
        created = shim.created_at(h)
        shim.k32.CloseHandle(h)
        with tempfile.TemporaryDirectory() as folder:
            report = os.path.join(folder, "shim.json")
            for fields, up in (({"shim_created": created}, True), ({"shim_created": created + 1}, False), ({}, True)):
                with open(report, "w", encoding="utf-8") as fh:
                    json.dump({"shim_pid": os.getpid(), **fields}, fh)
                self.assertEqual(adapter.pane_witness(folder)["up"], up, fields)


# A headless vendor stand-in: it draws to its console (the pseudoconsole) and echoes every line it receives, so the feed
# shows both, and writes each line to a file, so a test knows it arrived.
HEADLESS_BODY = ("import sys\n"
                 "o=open('CONOUT$','w',encoding='utf-8'); o.write('HEADLESS-HELLO\\n'); o.flush()\n"
                 "f=open(sys.argv[1],'a',encoding='utf-8'); c=open('CONIN$','r',encoding='utf-8')\n"
                 "for line in c:\n"
                 "    f.write(line); f.flush(); o.write('ECHO:'+line.strip()+'\\n'); o.flush()\n"
                 "    if line.strip()=='QUIT': break\n")


class HeadlessBase(unittest.TestCase):
    """Piece 1 (oc room:1686) with the REAL shim.py --headless, launched DETACHED with no console at all, the way piece 2
    will launch it. Zero tokens, no window. `cap` is the child's self-exit, in seconds (cc5#3)."""
    cap = CHILD_CAP_S

    def setUp(self):
        from room import feed
        self.feed = feed
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.chair = "t" + secrets.token_hex(4)
        self.dir = self.root / self.chair / "g1"
        self.dir.mkdir(parents=True)
        (self.root / "child.py").write_text(_capped(HEADLESS_BODY, self.cap), encoding="utf-8")
        (self.dir / "inject.key").write_text(secrets.token_hex(32), encoding="ascii")
        self.rt, self.proc = None, None
        self.addCleanup(self._cleanup)
        nonce = secrets.token_hex(4)
        self.proc = subprocess.Popen(
            [sys.executable, str(pathlib.Path(shim.__file__)), "--headless", "--size", "100x30", "--chair", self.chair,
             "--key", f"{self.chair}.g1", "--dir", str(self.dir), "--nonce", nonce, "--cwd", str(self.dir), "--",
             sys.executable, str(self.root / "child.py"), str(self.dir / "got.txt")],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=0x00000008 | 0x08000000)           # DETACHED_PROCESS | CREATE_NO_WINDOW: no console at all
        end = time.monotonic() + 15
        while time.monotonic() < end:
            try:
                r = json.loads((self.dir / "shim.json").read_text(encoding="utf-8"))
                if r.get("nonce") == nonce:
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.1)
        else:
            self.fail("the headless shim never reported in")
        self.assertIsNone(r.get("error"), r)
        self.report = r
        self.rt = {"key": f"{self.chair}.g1", "generation": 1, "dir": str(self.dir),
                   "shim": {"pid": r["shim_pid"], "created": r["shim_created"]},
                   "child": {"pid": r["child_pid"], "created": r["child_created"]}}

    def _cleanup(self):
        if self.rt:
            for ident in ((self.rt["shim"]["pid"], self.rt["shim"]["created"]), (self.rt["child"]["pid"], self.rt["child"]["created"])):
                if shim.alive(*ident):
                    h = shim.k32.OpenProcess(shim.PROCESS_TERMINATE, False, ident[0])
                    shim.k32.TerminateProcess(h, 1)
                    shim.k32.CloseHandle(h)
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
        if self.proc:
            self.proc.wait(10)
        end = time.monotonic() + 10
        while True:
            try:
                self._tmp.cleanup()
                return
            except PermissionError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.2)

    def screen(self, text, timeout=10.0):
        """The feed's whole current segment once it contains `text`, else what it had at the deadline."""
        import base64
        end, got = time.monotonic() + timeout, b""
        while time.monotonic() < end:
            got = base64.b64decode(self.feed.read(self.dir)["data"])
            if text.encode() in got:
                break
            time.sleep(0.1)
        return got.decode("utf-8", "replace")

class HeadlessStranded(HeadlessBase):
    cap = 2

    def test_a_shim_whose_test_parent_died_ends_with_its_capped_child(self):
        """cc5#3: nothing here quits the child, as a killed test parent wouldn't; the cap ends it and the shim follows."""
        end = time.monotonic() + 15
        while self.proc.poll() is None and time.monotonic() < end:
            time.sleep(0.1)
        self.assertIsNotNone(self.proc.poll(), "the shim outlived its child's cap")


class Headless(HeadlessBase):
    def test_it_reports_headless_and_the_feed_shows_the_childs_screen(self):
        self.assertTrue(self.report["headless"])
        ix = json.loads((self.dir / "feed.json").read_text(encoding="utf-8"))
        self.assertEqual((ix["segment"], ix["cols"], ix["rows"]), (0, 100, 30))
        self.assertIn("HEADLESS-HELLO", self.screen("HEADLESS-HELLO"))

    def test_a_round_trip_through_the_pipe_shows_in_the_feed(self):
        shim.inject(self.rt, "ROUND-TRIP")
        self.assertTrue(wait_for(self.dir / "got.txt", "ROUND-TRIP"))
        self.assertIn("ECHO:ROUND-TRIP", self.screen("ECHO:ROUND-TRIP"))

    def test_keys_go_raw_and_a_newline_is_theirs_to_send(self):
        echo = shim.keys(self.rt, "RAW-KEYS\r")
        self.assertEqual(echo["bytes"], len("RAW-KEYS\r"))
        self.assertTrue(wait_for(self.dir / "got.txt", "RAW-KEYS"))
        for bad in ("", "x" * (shim.KEYS_MAX + 1)):
            with self.assertRaises(ShimError):
                shim.keys(self.rt, bad)

    def test_resize_is_applied_and_named_in_the_index(self):
        self.assertEqual(shim.resize(self.rt, 90, 25)["size"], [90, 25])
        ix = json.loads((self.dir / "feed.json").read_text(encoding="utf-8"))
        self.assertEqual((ix["cols"], ix["rows"]), (90, 25))
        for bad in ((5, 25), (90, 999)):
            with self.assertRaises(ShimError):
                shim.resize(self.rt, *bad)

    def test_host_is_none_headless(self):
        self.assertIsNone(shim.host(self.rt))

    def test_stop_is_verified_and_the_feed_stays_readable(self):
        self.screen("HEADLESS-HELLO")
        out = shim.stop(self.rt)
        v = out["verified"]
        self.assertEqual((v["shim_gone"], v["child_gone"], v["pipe_closed"], v["stopped_by"]), (True, True, True, "room"))
        self.assertEqual(self.proc.wait(10), 0)
        self.assertIn("HEADLESS-HELLO", self.screen("HEADLESS-HELLO", timeout=1))


class Answer(unittest.TestCase):
    """`_answer` as a handler list (occ _105 J3): each kind reaches its handler, in the old order, and text is the rest."""

    class Pty:
        size = (100, 30)
        retired = False
        pid = 4242

        def __init__(self):
            self.wrote = []

        def retire(self):
            self.retired = True
            return {"killed": [[7, "bash.exe"]], "left": [self.pid]}

        def write(self, b):
            self.wrote.append(b)
            return len(b)

        def resize(self, c, r):
            self.size = (c, r)

    def ask(self, msg, can_stop=True, feed=None, headless=None):
        pty = self.Pty()
        return shim._answer(msg, pty, "c9", "c9.g1", can_stop, feed, headless), pty

    def test_each_kind_and_its_order(self):
        self.assertEqual(self.ask({"ping": True})[0], ({"pong": "c9.g1"}, False))
        self.assertEqual(self.ask({"stop": True})[0], ({"stopping": "c9.g1"}, True))
        self.assertEqual(self.ask({"ping": True, "stop": True})[0][0], {"pong": "c9.g1"})      # ping first, as before
        (reply, _), pty = self.ask({"keys": "\x1b"})
        self.assertEqual((reply["bytes"], pty.wrote), (1, [b"\x1b"]))
        self.assertEqual(self.ask({"resize": [80, 20]})[0][0]["size"], [80, 20])
        (reply, _), pty = self.ask({"text": "hi"})
        self.assertEqual(pty.wrote, [b"hi", b"\r"])
        self.assertIsNone(self.ask({"host": True}, feed=object())[0][0]["hwnd"])             # headless: no window

    def test_every_typed_line_waits_the_same_settle_before_its_enter(self):
        """oc#270, orch#121: an Enter inside the paste window is a newline, so a short wake line waits as long as a long one."""
        from unittest import mock
        self.assertEqual(shim.SETTLE_S, 0.4)
        for text in ("hi", "x" * 3000):
            with mock.patch.object(shim.time, "sleep") as sleep:
                (reply, _), pty = self.ask({"text": text})
            sleep.assert_called_once_with(shim.SETTLE_S)
            self.assertEqual(pty.wrote, [text.encode(), b"\r"])

    def test_host_answers_by_headless_not_by_having_a_feed(self):
        """oc#16 b1: a WT pane tees a feed and still has a window, so layout must still find it."""
        from unittest import mock

        class Index:
            calls = 0

            def index(self):
                Index.calls += 1
        with mock.patch.object(shim, "host_window", return_value=4242):
            self.assertEqual(self.ask({"host": True}, feed=Index(), headless=False)[0][0]["hwnd"], 4242)
            self.assertIsNone(self.ask({"host": True}, feed=Index(), headless=True)[0][0]["hwnd"])
            self.assertEqual(self.ask({"host": True})[0][0]["hwnd"], 4242)                    # no feed: a WT pane
        self.ask({"resize": [80, 20]}, feed=Index(), headless=False)
        self.assertEqual(Index.calls, 1, "a teed feed is re-indexed on a resize, as a headless one is")

    def test_retire_answers_and_then_keys_and_text_are_refused_but_resize_and_ping_are_not(self):
        pty = self.Pty()
        reply, stop_after = shim._answer({"retire": True}, pty, "c9", "c9.g1", True)
        self.assertEqual((reply["retired"], reply["child"], reply["left"], stop_after), ("c9.g1", 4242, [4242], False))
        for msg in ({"keys": "\x1b"}, {"text": "hi"}):
            self.assertEqual(shim._answer(msg, pty, "c9", "c9.g1", True)[0], {"error": shim.RETIRED})
        self.assertEqual(pty.wrote, [], "a retired pane was typed into")
        self.assertEqual(shim._answer({"resize": [80, 20]}, pty, "c9", "c9.g1", True)[0]["size"], [80, 20])
        self.assertEqual(shim._answer({"ping": True}, pty, "c9", "c9.g1", True)[0], {"pong": "c9.g1"})

    def test_a_stop_that_cannot_stop_falls_through_to_text_as_before(self):
        self.assertEqual(self.ask({"stop": True}, can_stop=False)[0], ({"error": "text must be a non-empty string"}, False))

    def test_bad_requests_are_named(self):
        self.assertIn("error", self.ask({"keys": ""})[0][0])
        self.assertIn("error", self.ask({"resize": [1, 1]})[0][0])
        self.assertIn("one line", self.ask({"text": "a\nb"})[0][0]["error"])
        self.assertIn("error", self.ask("not a dict")[0][0])


class Tee(unittest.TestCase):
    """oc#16 b1 (oc room:22925): a WT pane's output goes to WT FIRST, then to the generation's Feed; a failing feed is
    dropped and never stalls the WT pane (cxc2 room:23013: the error rides the exit report, not a live write)."""

    class Feed:
        def __init__(self, fail_on=None):
            self.got, self.indexed, self.fail_on = [], 0, fail_on

        def write(self, data):
            if data == self.fail_on:
                raise OSError(28, "No space left on device")
            self.got.append(data)

        def index(self):
            self.indexed += 1

    def test_both_surfaces_in_order_and_the_size_follows(self):
        order, feed = [], self.Feed()
        tee = shim._Tee(lambda d: order.append(("wt", d)), feed)
        feed.write = (lambda w: lambda d: (order.append(("feed", d)), w(d)))(feed.write)
        tee(b"a")
        tee(b"b")
        self.assertEqual(order, [("wt", b"a"), ("feed", b"a"), ("wt", b"b"), ("feed", b"b")])
        tee.index()
        self.assertEqual((feed.got, feed.indexed, tee.error), ([b"a", b"b"], 1, None))

    def test_a_failing_feed_is_dropped_and_the_wt_pane_goes_on(self):
        wt, feed = [], self.Feed(fail_on=b"boom")
        tee = shim._Tee(wt.append, feed)
        for chunk in (b"a", b"boom", b"c", b"d"):
            tee(chunk)
        tee.index()
        self.assertEqual(wt, [b"a", b"boom", b"c", b"d"], "WT got every byte")
        self.assertEqual((feed.got, feed.indexed), ([b"a"], 0), "the feed stopped at its failure and was never touched again")
        self.assertIn("No space left", tee.error)

    def test_a_feed_that_cannot_open_never_stops_the_wt_pane(self):
        """occ F1 (room:23236): Feed() raising at construction gives (None, why), so run() still serves the pane with no
        feed, and the tee carries the error to the exit report. A good dir gives a real Feed."""
        import tempfile
        from unittest import mock

        class Pty:
            size = (80, 24)
        with mock.patch.object(shim, "Feed", side_effect=PermissionError(13, "Access is denied")):
            feed, why = shim._open_feed("C:/nowhere", Pty())
        self.assertIsNone(feed)
        self.assertIn("Access is denied", why)
        tee = shim._Tee(lambda data: None, feed)
        tee.error = why
        tee(b"still drawn in WT")
        self.assertEqual(tee.error, why)
        with tempfile.TemporaryDirectory() as d:
            feed, why = shim._open_feed(d, Pty())
            try:
                self.assertIsNone(why)
                self.assertTrue((pathlib.Path(d) / shim.FEED_INDEX).exists())
            finally:
                feed.close()

    def test_the_report_says_headless_and_feed_apart_and_carries_the_feed_error(self):
        import tempfile
        import threading

        class Pty:
            pid, created, size = 1, 1, (80, 24)

            def wait(self):
                return 0

            def end(self):
                pass

        class Ln:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def accept(self):
                time.sleep(0.01)
                raise OSError("no client")

        with tempfile.TemporaryDirectory() as d:
            for headless, feed, err in ((False, object(), "OSError: disk"), (True, object(), None), (None, None, None)):
                tee = shim._Tee(lambda data: None, None)
                tee.error = err
                stop = threading.Event()
                try:
                    shim._serve("c9", pathlib.Path(d), "n", ["x"], d, "c9.g1", Pty(), Ln(), stop, [], feed,
                                headless=headless, tee=tee)
                finally:
                    stop.set()
                report = json.loads((pathlib.Path(d) / "shim.json").read_text(encoding="utf-8"))
                with self.subTest(headless=headless):
                    want = feed is not None if headless is None else headless
                    self.assertEqual((report["headless"], report["feed"]), (want, feed is not None))
                    self.assertEqual(report.get("feed_error"), err)


class Wedged(unittest.TestCase):
    """cxw F3: a pane that takes a request and never answers costs one waiting thread, not one per click."""

    def test_the_second_request_to_a_silent_pane_is_refused_on_its_lock_and_it_clears_after(self):
        key = "t" + secrets.token_hex(4)
        with tempfile.TemporaryDirectory() as d:
            where = pathlib.Path(d)
            authkey = secrets.token_bytes(32)
            (where / "inject.key").write_text(authkey.hex(), encoding="ascii")
            ln = shim.listen(key, authkey)
            release = threading.Event()

            def silent():
                with ln.accept() as conn:
                    conn.recv()
                    release.wait(10)            # wedged: holds the request, answers only when released
                    conn.send({"pong": key})
            t = threading.Thread(target=silent, daemon=True)
            t.start()
            target = {"key": key, "dir": str(where)}
            with self.assertRaises(ShimError) as first:
                shim._call(target, {"ping": True}, timeout=0.5)
            self.assertIn("did not answer", str(first.exception))
            self.assertIsInstance(first.exception, shim.ShimTimeout)         # its thread is running: the request may land late
            before = threading.active_count()
            with self.assertRaises(ShimError) as second:
                shim._call(target, {"ping": True}, timeout=0.5)
            self.assertIn("has not answered its last request", str(second.exception))
            self.assertNotIsInstance(second.exception, shim.ShimTimeout)     # the lock refusal started nothing
            self.assertIsInstance(second.exception, shim.ShimBusy)           # and says so: nothing of it can land
            self.assertEqual(threading.active_count(), before, "no second thread left behind")
            release.set()
            t.join(5)
            lock = shim._pane_lock(key)
            self.assertTrue(lock.acquire(timeout=5), "the late answer released the pane")
            lock.release()
            ln.close()
            with self.assertRaises(ShimError) as third:            # it answered at last: the pane is askable again
                shim._call(target, {"ping": True}, timeout=1)
            self.assertIn("not listening", str(third.exception))     # (its listener is closed now, and it says so)


class OnePerPane(unittest.TestCase):
    """cxc2 F1: requests that arrive AT ONCE for one pane. A wedged pane gets exactly one connection attempt, however
    many callers race; a healthy pane serves them all, one after another. The pipe client is faked, so nothing binds."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.where = pathlib.Path(self._tmp.name)
        (self.where / "inject.key").write_text(secrets.token_hex(32), encoding="ascii")
        self.target = {"key": "t" + secrets.token_hex(4), "dir": str(self.where)}

    def race(self, n, timeout):
        barrier, out = threading.Barrier(n), []

        def call():
            barrier.wait()
            try:
                out.append(shim._call(self.target, {"ping": True}, timeout=timeout))
            except ShimError as e:
                out.append(e)
        callers = [threading.Thread(target=call) for _ in range(n)]
        for c in callers:
            c.start()
        for c in callers:
            c.join(10)
        return out

    def client(self, gate=None, count=None):
        class Conn:
            def __enter__(s):
                if count is not None:
                    count.append(1)
                if gate is not None:
                    gate.wait(10)
                return s

            def __exit__(s, *a):
                return False

            def send(s, msg):
                pass

            def recv(s):
                return {"pong": "ok"}
        return lambda *a, **kw: Conn()

    def test_racing_callers_against_a_wedged_pane_make_one_attempt(self):
        from unittest import mock
        gate, tries = threading.Event(), []
        with mock.patch("multiprocessing.connection.Client", self.client(gate, tries)):
            out = self.race(6, timeout=0.5)
            self.assertEqual(len(tries), 1, "one connection attempt for the wedged pane, not one per caller")
            self.assertTrue(all(isinstance(o, ShimError) for o in out), out)
            gate.set()                                   # the pane answers at last
            lock = shim._pane_lock(self.target["key"])
            self.assertTrue(lock.acquire(timeout=5))
            lock.release()
            self.assertEqual(shim._call(self.target, {"ping": True}, timeout=2), {"pong": "ok"})

    def test_racing_callers_against_a_healthy_pane_are_all_served(self):
        from unittest import mock
        tries = []
        with mock.patch("multiprocessing.connection.Client", self.client(count=tries)):
            out = self.race(6, timeout=5)
        self.assertEqual(out, [{"pong": "ok"}] * 6)
        self.assertEqual(len(tries), 6)


class JobLimits(unittest.TestCase):
    """M1 (oc room:1686): what a child of this process would face. Values depend on the box; the shape does not."""

    def test_it_answers_and_leaves_no_child(self):
        seen = []
        real = subprocess.Popen

        def spy(*a, **kw):
            p = real(*a, **kw)
            seen.append(p)
            return p
        from unittest import mock
        with mock.patch.object(shim.subprocess, "Popen", spy):
            out = shim.job_limits()
        self.assertIsInstance(out["in_job"], bool)
        if out["in_job"]:
            self.assertTrue("flags" in out or "flags_error" in out, out)
            self.assertIn("breakaway", out)
            self.assertTrue(out["breakaway"].startswith(("refused", "still in a job", "out of every job", "could not ask")), out)
        for p in seen:
            self.assertFalse(shim.alive(p.pid), f"the breakaway probe child {p.pid} is still running")


class InjectErrors(unittest.TestCase):
    def test_no_key_is_named(self):
        saved = shim.CHAIRS
        with tempfile.TemporaryDirectory() as d:
            shim.CHAIRS = pathlib.Path(d)
            try:
                with self.assertRaises(ShimError) as c:
                    shim.inject("nobody", "hi")
                self.assertIn("no usable injection key", str(c.exception))
            finally:
                shim.CHAIRS = saved

    def test_no_listener_is_named(self):
        saved = shim.CHAIRS
        with tempfile.TemporaryDirectory() as d:
            shim.CHAIRS = pathlib.Path(d)
            chair = "t" + secrets.token_hex(4)
            (shim.CHAIRS / chair).mkdir()
            (shim.CHAIRS / chair / "inject.key").write_text(secrets.token_hex(32), encoding="ascii")
            try:
                with self.assertRaises(ShimError) as c:
                    shim.inject(chair, "hi", timeout=3)
                self.assertIn("not listening", str(c.exception))
            finally:
                shim.CHAIRS = saved


class PipeNames(unittest.TestCase):
    """A pipe's first instance is exclusive, so a name with no room id lets one room's shim lock another room's out of the
    same chair and generation (WinError 5). The handle carries the name its shim bound."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.where = pathlib.Path(self.tmp.name)
        self.authkey = secrets.token_bytes(32)
        (self.where / "inject.key").write_text(self.authkey.hex(), encoding="ascii")
        self.key = "t" + secrets.token_hex(4) + ".g1"

    def answer(self, ln, tag):
        """One listener that answers its one ping with its own tag, so a caller shows which pipe it reached."""
        def serve():
            with ln.accept() as conn:
                conn.recv()
                conn.send({"pong": tag})
        threading.Thread(target=serve, daemon=True).start()

    def test_the_name_is_legacy_without_a_room_and_qualified_with_one(self):
        self.assertEqual(shim.pipe_name("c1.g7"), r"\\.\pipe\room-chair-c1.g7")
        self.assertEqual(shim.pipe_name("c1.g7", "tsar"), r"\\.\pipe\room-tsar-chair-c1.g7")
        for bad in ("", "Tsar", "a-b", "1x", "a.b", "x" * 65):
            with self.subTest(room=bad), self.assertRaises(ShimError):
                shim.pipe_name("c1.g7", bad)

    def test_the_room_grammar_is_the_registrys(self):
        from room import registry
        self.assertEqual(shim.ROOM_ID.pattern, registry.ID.pattern)

    def test_two_rooms_seating_one_chair_and_generation_both_listen_and_each_is_reached_by_its_own_handle(self):
        a, b = "ta" + secrets.token_hex(3), "tb" + secrets.token_hex(3)
        la = shim.listen(self.key, self.authkey, shim.pipe_name(self.key, a))
        lb = shim.listen(self.key, self.authkey, shim.pipe_name(self.key, b))
        self.addCleanup(la.close)
        self.addCleanup(lb.close)
        self.answer(la, a)
        self.answer(lb, b)
        for room, tag in ((a, a), (b, b)):
            with self.subTest(room=room):
                handle = {"key": self.key, "dir": str(self.where), "pipe": shim.pipe_name(self.key, room)}
                self.assertEqual(shim._call(handle, {"ping": True}, timeout=5)["pong"], tag)

    def test_red_control_two_legacy_names_collide(self):
        """The bug itself: the second listener on one legacy name is refused with WinError 5."""
        first = shim.listen(self.key, self.authkey)
        self.addCleanup(first.close)
        with self.assertRaises(PermissionError):
            shim.listen(self.key, self.authkey)

    def test_a_handle_with_no_pipe_is_the_legacy_name(self):
        ln = shim.listen(self.key, self.authkey)
        self.addCleanup(ln.close)
        self.answer(ln, "legacy")
        handle = {"key": self.key, "dir": str(self.where)}
        self.assertEqual(shim._call(handle, {"ping": True}, timeout=5)["pong"], "legacy")

    def test_a_present_bad_pipe_fails_by_name_and_never_falls_back_to_the_legacy_listener(self):
        ln = shim.listen(self.key, self.authkey)
        self.addCleanup(ln.close)
        self.answer(ln, "legacy")
        for bad in ("", None, 7, r"\\.\pipe\room-chair-" + self.key, r"\\server\pipe\room-tsar-chair-" + self.key,
                    r"\\.\pipe\room-Tsar-chair-" + self.key, "room-tsar-chair-" + self.key):
            with self.subTest(pipe=bad):
                handle = {"key": self.key, "dir": str(self.where), "pipe": bad}
                with self.assertRaises(ShimError) as c:
                    shim._call(handle, {"ping": True}, timeout=1)
                self.assertIn("not a room pipe name", str(c.exception))
                self.assertFalse(shim.ping(handle))
        legacy = {"key": self.key, "dir": str(self.where)}      # the legacy listener was never touched: it still answers
        self.assertEqual(shim._call(legacy, {"ping": True}, timeout=5)["pong"], "legacy")

    def test_listen_refuses_a_name_that_is_not_a_room_pipe(self):
        for bad in ("", r"\\.\pipe\x", r"\\.\pipe\room-chair-" + self.key):
            with self.subTest(pipe=bad), self.assertRaises(ShimError):
                shim.listen(self.key, self.authkey, bad)

    def test_the_report_names_the_bound_pipe_only_when_one_was_given(self):
        class Pty:
            pid, created, size = 1, 1, (80, 24)

            def wait(self):
                return 0

            def end(self):
                pass

        class Ln:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def accept(self):
                time.sleep(0.01)
                raise OSError("no client")

        pipe = shim.pipe_name(self.key, "tsar")
        for given, expect in ((pipe, {"pipe": pipe}), (None, {})):
            with self.subTest(pipe=given):
                (self.where / "shim.json").unlink(missing_ok=True)
                stop = threading.Event()
                try:
                    shim._serve("c9", self.where, "n", ["x"], str(self.where), self.key, Pty(), Ln(), stop, [],
                                None, headless=True, pipe=given)
                finally:
                    stop.set()
                report = json.loads((self.where / "shim.json").read_text(encoding="utf-8"))
                self.assertEqual({k: report[k] for k in expect}, expect)
                self.assertEqual("pipe" in report, given is not None)


class BareScriptBootstrap(unittest.TestCase):
    """G141 M2 source candidate (not an observed cause): a pane's shim runs as a bare script with ROOM_ID set by the launch and no
    ROOM_HOME. Importing room.config there needs a registry row for that room, and a missing one raises before main() can write
    shim.json. This pins that the bare script starts without one (import and argparse only, not a pane launch)."""

    def test_a_shim_for_a_room_with_no_registry_row_and_no_room_home_starts(self):
        with tempfile.TemporaryDirectory() as d:
            env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
            env.update(ROOM_ID="nosuchroom", ROOM_REGISTRY=str(pathlib.Path(d) / "rooms.json"))      # a registry file that does not exist
            done = subprocess.run([sys.executable, str(pathlib.Path(shim.__file__)), "--help"], env=env, capture_output=True, text=True,
                                  timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(done.returncode, 0, done.stderr[-400:])
        self.assertIn("--dir", done.stdout)


if __name__ == "__main__":
    unittest.main()
