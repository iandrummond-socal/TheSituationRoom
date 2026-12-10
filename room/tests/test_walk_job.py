"""walk390 containment (orch 594502 C, REV 594465 #4): the walk runner's Chrome is inside the kill-on-close job, so it is gone
after (a) a timeout, (b) the runner alone killed and (c) the job's holder killed. LIVE: a real node runner and a real headless
Chrome against a loopback fixture, with the runner's http test seam. Each case first sees the walk's Chrome running (the
positive control), then counts chrome.exe processes whose command line carries that walk's profile, by Win32_Process."""
import functools
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from room import chrome_sweep, shim, walk

ROOT = pathlib.Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


def chromes(profile):
    return [r for r in chrome_sweep.snapshot() if str(profile).lower() in (r["cmd"] or "").lower()]


def until(pred, s):
    deadline = time.monotonic() + s
    while time.monotonic() < deadline:
        got = pred()
        if got:
            return got
        time.sleep(0.25)
    return pred()


@unittest.skipUnless(os.name == "nt", "reads the walk's Chrome from the Windows process table (Win32_Process), as test_chrome_sweep does")
@unittest.skipUnless(NODE, "node is not on PATH")
class Containment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        (self.tmp / "index.html").write_text("<!doctype html><title>walk job</title>", encoding="utf-8")
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(self.tmp))
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.profile = self.tmp / "profile"
        port = self.srv.server_address[1]
        self.spec = json.dumps({"url": f"http://127.0.0.1:{port}/", "steps": [{"op": "wait", "ms": 10000}] * 9,
                                "device": walk.DEVICES["iphone"], "hosts": [f"127.0.0.1:{port}"], "profile": str(self.profile),
                                "out_dir": str(self.tmp / "shots"), "stamp": "t", "deadline_ms": 100_000, "read_bytes": 8192,
                                "total_read_bytes": 32768, "http": True, "allow": [f"127.0.0.1:{port}"]}).encode()
        self.argv = [NODE, str(ROOT / "web" / "tools" / "walk.mjs")]

    def in_thread(self, timeout):
        box = {}

        def go():
            try:
                box["result"] = shim.run_in_job(self.argv, timeout, env=dict(os.environ), data=self.spec, what="the walk runner")
            except BaseException as e:      # noqa: BLE001 — the case reads it
                box["error"] = e
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t, box

    def assert_gone(self, why):
        self.assertTrue(until(lambda: not chromes(self.profile), 10), f"{why}, still running: {chromes(self.profile)}")

    def test_a_timeout_ends_the_walks_chrome(self):
        t, box = self.in_thread(timeout=20)
        self.assertTrue(until(lambda: chromes(self.profile), 15), "positive control: the walk's Chrome came up")
        t.join(40)
        self.assertIsInstance(box.get("error"), subprocess.TimeoutExpired)
        self.assert_gone("after a timeout")

    def test_the_runner_killed_alone_ends_the_walks_chrome(self):
        t, box = self.in_thread(timeout=90)
        up = until(lambda: [r for r in chromes(self.profile) if "--type=" not in (r["cmd"] or "")], 15)
        self.assertTrue(up, "positive control: the walk's Chrome came up")
        runner = up[0]["ppid"]
        subprocess.run(["taskkill", "/PID", str(runner), "/F"], capture_output=True, check=True)     # no /T: the runner only
        t.join(30)
        self.assertFalse(t.is_alive(), "run_in_job returned when its runner died")
        self.assert_gone("after the runner alone was killed")

    def test_the_holder_killed_ends_the_walks_chrome(self):
        spec = self.tmp / "spec.json"
        spec.write_bytes(self.spec)
        holder = subprocess.Popen([sys.executable, "-c", "import json, os, sys; from room import shim; "
                                   f"shim.run_in_job({self.argv!r}, 90, env=dict(os.environ), data=open({str(spec)!r}, 'rb').read())"],
                                  cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.addCleanup(holder.kill)
        self.assertTrue(until(lambda: chromes(self.profile), 20), "positive control: the walk's Chrome came up")
        subprocess.run(["taskkill", "/PID", str(holder.pid), "/F"], capture_output=True, check=True)  # no /T: the holder only
        holder.wait(10)
        self.assert_gone("after the job's holder was killed")


if __name__ == "__main__":
    unittest.main()
