"""room/layout.py over a FAKE OS: no window is opened or moved here. The real placement was measured on the box
(`from_cc2_to_oc_132.md` and the probe after it); these hold the logic to it."""
import json
import os
import pathlib
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from room import db, layout, mcp, shim
from room.server import make_server
from room.store import Store

PRIMARY = {"id": "DVGFFFF#uid1", "device": r"\\.\DISPLAY2", "bounds": (0, 0, 3840, 1080), "work": (0, 0, 3840, 1032),
           "dpi": 96, "primary": True}
PORTRAIT = {"id": "GSM76F9#uid3", "device": r"\\.\DISPLAY3", "bounds": (3840, -1315, 1080, 2560),
            "work": (3840, -1315, 1080, 2512), "dpi": 96, "primary": False}
SCEPTRE = {"id": "SPT8542#uid4", "device": r"\\.\DISPLAY4", "bounds": (-3440, -370, 3440, 1440),
           "work": (-3440, -370, 3440, 1392), "dpi": 144, "primary": False}


class FakeWin:
    def __init__(self, monitors, windows):
        self.mons = [dict(m) for m in monitors]
        self.windows = windows                  # hwnd -> {"rect", "title"?}
        self.launched, self.stuck = [], set()   # stuck: a window that will not move
        self.owners, self.sent, self.frame_says = {}, [], True     # a frame: tray hwnd -> pid, what it was asked, its answer
        self.maximized = set()

    def zoomed(self, hwnd):
        return hwnd in self.maximized

    def maximize(self, hwnd):
        self.maximized.add(hwnd)

    def monitors(self):
        return self.mons

    def monitor_of(self, hwnd):
        x, y, w, h = self.windows[hwnd]["rect"]
        cx, cy = x + w // 2, y + h // 2
        for m in self.mons:
            bx, by, bw, bh = m["bounds"]
            if bx <= cx < bx + bw and by <= cy < by + bh:
                return m["id"]
        return next(m["id"] for m in self.mons if m["primary"])

    def rect(self, hwnd):
        return self.windows[hwnd]["rect"] if hwnd in self.windows else None

    def place(self, hwnd, rect):
        if hwnd not in self.stuck:
            self.windows[hwnd]["rect"] = tuple(rect)
        return self.windows[hwnd]["rect"]

    def app_windows(self):
        return [(h, w["title"]) for h, w in self.windows.items() if w.get("title", "").endswith(layout.TITLE)]

    def launch_app(self, url):
        self.launched.append(url)
        if not url.endswith("never-comes"):
            self.windows[900 + len(self.launched)] = {"rect": (10, 10, 800, 600),
                                                      "title": "c1 · Shoulder-surf · The Rust Room"}

    def owner_pid(self, hwnd):
        return self.owners.get(hwnd, 0)

    def send_open(self, hwnd, url):
        self.sent.append((hwnd, url))
        if self.frame_says:
            self.windows[800 + len(self.sent)] = {"rect": (10, 10, 800, 600),
                                                  "title": "c1 · Shoulder-surf · The Rust Room"}
        return self.frame_says


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        # WT window 11 (c1, c2) on the portrait; WT window 12 (x9) on the Sceptre; the cockpit on the primary;
        # a pop-out on the Sceptre; a Chrome window this can't name.
        self.win = FakeWin([PRIMARY, PORTRAIT, SCEPTRE], {
            11: {"rect": (3900, -1200, 1000, 1800)},
            12: {"rect": (-3300, -300, 1600, 1000)},
            21: {"rect": (100, 50, 2400, 950), "title": "The Rust Room"},
            22: {"rect": (-1700, -300, 1500, 1200), "title": "c1 · Shoulder-surf · The Rust Room"},
            23: {"rect": (500, 500, 400, 300), "title": "Stream · The Rust Room"}})
        self.hosts = {"c1": 11, "c2": 11, "x9": 12}
        self.chairs = {c: {"key": c} for c in ("c1", "c2", "x9")}
        self.alive = set(self.chairs)

    def tearDown(self):
        self._tmp.cleanup()

    def host(self, handle):
        if handle["key"] == "mute":
            raise shim.ShimError("not listening")
        return self.hosts.get(handle["key"])

    def ping(self, handle):
        return handle["key"] in self.alive

    def save(self, chairs=None):
        return layout.save("walk", chairs or self.chairs, win=self.win, host=self.host, directory=self.dir)

    def restore(self, resume=None):
        return layout.restore("walk", self.chairs, resume or self.resume, "http://127.0.0.1:8787", win=self.win,
                              host=self.host, ping=self.ping, directory=self.dir, wait=0.2, frame_state=self.dir)

    def frame_up(self, pid=4242, tray=77, owner=None):
        """A frame's instance.json in the test's state dir, and its tray window owned by `owner` (default: `pid`)."""
        (pathlib.Path(self.dir) / "instance.json").write_text(json.dumps({"pid": pid, "tray_hwnd": tray,
                                                                          "window_hwnd": 78}), encoding="utf-8")
        self.win.owners[tray] = pid if owner is None else owner

    def resume(self, chair, window):
        self.resumed_into = getattr(self, "resumed_into", []) + [(chair, window)]
        self.alive.add(chair)
        return {"key": chair}


class Save(Base):
    def test_it_reads_the_windows_off_the_os_and_groups_chairs_by_their_wt_window(self):
        lay = self.save()
        self.assertEqual([(w["name"], w["chairs"], w["monitor"]) for w in lay["windows"]],
                         [("room", ["c1", "c2"], PORTRAIT["id"]), ("room-2", ["x9"], SCEPTRE["id"])])
        # the offset is from the MONITOR's origin, so a rearranged monitor still gets its windows back
        self.assertEqual(lay["windows"][0]["at"], [3900 - 3840, -1200 + 1315, 1000, 1800])
        self.assertEqual([(c["page"], c["monitor"]) for c in lay["cockpit"]],
                         [("/", PRIMARY["id"]), ("/web/chair.html?chair=c1", SCEPTRE["id"])])
        self.assertEqual(layout.load("walk", self.dir)["windows"], lay["windows"])
        self.assertEqual(layout.names(self.dir), ["walk"])

    def test_what_it_cannot_record_is_named(self):
        lay = self.save(dict(self.chairs, mute={"key": "mute"}))
        self.assertTrue(any(s.startswith("mute: its pane did not answer") for s in lay["skipped"]), lay["skipped"])
        self.assertTrue(any("Stream · The Rust Room" in s for s in lay["skipped"]), lay["skipped"])

    def test_main_window_uses_the_selected_arcs_name(self):
        self.win.windows[21]["title"] = "Elsewhere · The Rust Room"
        with patch.object(layout.arcid, "load", return_value={"T_arc": {"project_name": "Current"},
                                                            "other": {"project_name": "Elsewhere"}}):
            lay = layout.save("walk", self.chairs, win=self.win, host=self.host, directory=self.dir,
                              project_name="Current")
        self.assertIn({"page": "/", "title": "Elsewhere · The Rust Room", "monitor": PRIMARY["id"],
                       "at": [100, 50, 2400, 950], "maximized": False}, lay["cockpit"])
        self.assertTrue(any("Stream · The Rust Room" in s for s in lay["skipped"]), lay["skipped"])

    def test_a_bad_name_is_refused(self):
        for bad in ("", "../x", "a" * 61, "a/b"):
            with self.subTest(bad=bad), self.assertRaises(layout.LayoutError):
                layout.save(bad, self.chairs, win=self.win, host=self.host, directory=self.dir)
        with self.assertRaises(layout.LayoutError):
            layout.load("never-saved", self.dir)


class Restore(Base):
    def test_live_chairs_stay_and_every_window_goes_back_where_it_was(self):
        self.save()
        saved = {h: w["rect"] for h, w in self.win.windows.items()}
        for h in (11, 12, 21, 22):
            self.win.windows[h]["rect"] = (0, 0, 640, 480)          # The owner's desk, disturbed
        rep = self.restore()
        self.assertEqual(getattr(self, "resumed_into", []), [])     # nothing alive was respawned
        for h in (11, 12, 21, 22):
            self.assertEqual(self.win.windows[h]["rect"], saved[h], h)
        self.assertTrue(all(p["exact"] for p in rep["placed"]) and len(rep["placed"]) == 4, rep)
        self.assertEqual((rep["fallback"], rep["moved"], rep["failed"]), ([], [], []))

    def test_a_maximized_window_is_maximized_again_and_the_rest_are_not(self):
        self.win.maximized.update({11, 21})
        lay = self.save()
        self.assertEqual([w["maximized"] for w in lay["windows"]], [True, False])
        self.win.maximized.clear()
        self.restore()
        self.assertEqual(self.win.maximized, {11, 21})

    def test_a_layout_saved_before_the_maximized_field_restores_unmaximized(self):
        lay = self.save()
        for item in lay["windows"] + lay["cockpit"]:
            del item["maximized"]
        pathlib.Path(self.dir, "walk.json").write_text(json.dumps(lay), encoding="utf-8")
        rep = self.restore()
        self.assertEqual((self.win.maximized, rep["failed"]), (set(), []))

    def test_a_dead_chair_is_resumed_into_its_saved_window(self):
        self.save()
        self.alive.discard("x9")
        rep = self.restore()
        self.assertEqual(self.resumed_into, [("x9", "room-2")])
        self.assertEqual(rep["resumed"], ["x9 into room-2"])

    def test_a_rearranged_monitor_takes_its_windows_with_it(self):
        self.save()
        next(m for m in self.win.mons if m["id"] == PORTRAIT["id"])["bounds"] = (5000, 0, 1080, 2560)
        self.restore()
        self.assertEqual(self.win.windows[11]["rect"], (5000 + 60, 0 + 115, 1000, 1800))

    def test_a_missing_monitor_puts_its_windows_on_the_primary_and_says_so(self):
        self.save()
        self.win.mons = [m for m in self.win.mons if m["id"] != SCEPTRE["id"]]
        rep = self.restore()
        self.assertEqual(len(rep["fallback"]), 2, rep["fallback"])         # room-2 and the pop-out
        x, y, w, h = self.win.windows[12]["rect"]
        self.assertTrue(0 <= x and x + w <= 3840 and 0 <= y and y + h <= 1032, (x, y, w, h))

    def test_a_chair_in_another_wt_window_is_named_not_moved(self):
        self.save()
        self.hosts["c2"] = 12
        rep = self.restore()
        self.assertEqual(len(rep["moved"]), 1)
        self.assertIn("c2", rep["moved"][0])

    def test_a_closed_cockpit_window_is_reopened_then_placed(self):
        """No frame running (no instance.json): Chrome, and the report says so."""
        self.save()
        del self.win.windows[22]
        rep = self.restore()
        self.assertEqual(self.win.launched, ["http://127.0.0.1:8787/web/chair.html?chair=c1"])
        self.assertEqual(rep["fallback"], ["cockpit /web/chair.html?chair=c1: no frame running, so it opened in Chrome"])
        self.assertTrue(any(p["what"] == "/web/chair.html?chair=c1" and p["exact"] for p in rep["placed"]))

    def test_with_a_frame_running_it_reopens_in_the_frame_not_chrome(self):
        """G2: the frame's tray window gets the url; Chrome never starts."""
        self.save()
        del self.win.windows[22]
        self.frame_up()
        rep = self.restore()
        self.assertEqual((self.win.sent, self.win.launched), ([(77, "http://127.0.0.1:8787/web/chair.html?chair=c1")], []))
        self.assertEqual((rep["fallback"], rep["failed"]), ([], []))
        self.assertTrue(any(p["what"] == "/web/chair.html?chair=c1" and p["exact"] for p in rep["placed"]))

    def test_a_frame_that_refuses_is_a_failure_with_no_chrome_instead(self):
        self.save()
        del self.win.windows[22]
        self.frame_up()
        self.win.frame_says = False
        rep = self.restore()
        self.assertEqual(self.win.launched, [])
        self.assertEqual(len(self.win.sent), 1)
        self.assertEqual(rep["failed"], ["cockpit /web/chair.html?chair=c1: the frame refused to open it, or did not "
                                         "answer (its frame.log says)"])
        self.assertFalse(any(p["what"] == "/web/chair.html?chair=c1" for p in rep["placed"]))

    def test_a_stale_instance_file_means_no_frame(self):
        """A killed frame leaves instance.json behind: a dead window, or one another pid now owns, is no frame."""
        self.save()
        del self.win.windows[22]
        for owner in (0, 999):
            with self.subTest(owner=owner):
                self.win.windows = {h: w for h, w in self.win.windows.items() if h < 800}    # the last round's reopen
                self.win.launched, self.win.sent = [], []
                self.frame_up(owner=owner)
                self.restore()
                self.assertEqual((len(self.win.launched), self.win.sent), (1, []))

    def test_frame_tray_reads_only_a_well_formed_instance_file(self):
        path = pathlib.Path(self.dir) / "instance.json"
        self.assertIsNone(layout.frame_tray(self.win, self.dir))                     # no file
        for bad in ("", "{", "[]", '{"pid": 4242}', '{"pid": "x", "tray_hwnd": 77}', '{"pid": 0, "tray_hwnd": 77}'):
            with self.subTest(bad=bad):
                path.write_text(bad, encoding="utf-8")
                self.win.owners[77] = 0
                self.assertIsNone(layout.frame_tray(self.win, self.dir))
        self.frame_up()
        self.assertEqual(layout.frame_tray(self.win, self.dir), 77)

    def test_the_wire_is_the_bytes_the_frame_decodes(self):
        """frame/tests/test_popout.py pins these same bytes on the receiving side."""
        self.assertEqual(layout.frame_message("http://127.0.0.1:8787/web/chair.html?chair=c1"),
                         b'{"url": "http://127.0.0.1:8787/web/chair.html?chair=c1"}')
        self.assertEqual((layout.FRAME_MAGIC, layout.FRAME_MAX, layout.FRAME_CLASS),
                         (0x54530001, 2048, "WindowsForms10.Window"))

    def test_a_window_that_will_not_land_is_reported_not_exact(self):
        self.save()
        self.win.windows[11]["rect"] = (0, 0, 640, 480)
        self.win.stuck.add(11)
        rep = self.restore()
        self.assertFalse(next(p for p in rep["placed"] if p["what"] == "room")["exact"])

    def test_a_chair_that_cannot_be_resumed_is_named(self):
        self.save()
        self.alive.discard("x9")

        def refuse(chair, window):
            raise RuntimeError("spawn refused")
        rep = self.restore(resume=refuse)
        self.assertTrue(any(f.startswith("x9: could not resume it") for f in rep["failed"]), rep["failed"])
        self.assertTrue(any(f.startswith("room-2: none of") for f in rep["failed"]), rep["failed"])


class Record(Base):
    """Phase 4 row 5's receipt is a `room:N`: each save and restore is one room event carrying what the echo says,
    so a reader can count placed, exact and every flag from the log alone (cxw `_54`, oc `_382`)."""

    def setUp(self):
        super().setUp()
        self.store = Store()
        self.log = db.Log(pathlib.Path(self.dir) / "room.db")

    def tearDown(self):
        self.log.close()                          # before the temp dir goes: Windows will not delete an open room.db
        super().tearDown()

    def record(self, verb, result):
        ev = layout.record(self.log, self.store, "T_arc", verb, result)
        self.assertEqual([e["id"] for e in self.log.since(0)], [ev["id"]])     # durable: in room.db, not only the store
        return self.log.since(0)[0]

    def test_a_save_records_its_counts_and_every_monitor_with_its_dpi(self):
        ev = self.record("save", self.save(dict(self.chairs, mute={"key": "mute"})))
        self.assertEqual((ev["from"], ev["to"], ev["kind"]), ("room", ["room"], "system"))
        m = ev["meta"]
        self.assertEqual((m["event"], m["verb"], m["by"], m["name"], m["wt"], m["cockpit"]), ("layout", "save", "jake", "walk", 2, 2))
        self.assertEqual(len(m["skipped"]), 2)
        self.assertEqual([(x["id"], x["dpi"], x["primary"]) for x in m["monitors"]],
                         [(PRIMARY["id"], 96, True), (PORTRAIT["id"], 96, False), (SCEPTRE["id"], 144, False)])
        self.assertEqual(ev["body"], "layout saved walk: 2 WT, 2 cockpit, 2 skipped, on 3 monitors")

    def test_a_clean_restore_records_every_placement_exact(self):
        self.save()
        ev = self.record("restore", self.restore())
        m = ev["meta"]
        self.assertEqual((m["verb"], m["name"], m["exact"], m["total"]), ("restore", "walk", 4, 4))
        self.assertTrue(all(p["exact"] for p in m["placed"]))
        self.assertEqual((m["resumed"], m["fallback"], m["moved"], m["failed"]), ([], [], [], []))
        self.assertEqual(ev["body"], "layout restored walk: placed 4/4")

    def test_every_flag_the_page_shows_survives_into_the_event(self):
        """The walk's UNKNOWN criteria key on these: not exact, on the primary, moved, failed, resumed."""
        self.save()
        self.win.mons = [m for m in self.win.mons if m["id"] != SCEPTRE["id"]]    # room-2 and the pop-out: on the primary
        self.hosts["c2"] = 99                                                       # c2 in another WT window: moved
        self.win.windows[99] = {"rect": (0, 0, 10, 10)}
        self.win.windows[11]["rect"] = (0, 0, 640, 480)
        self.win.stuck.add(11)                                                      # room will not land: not exact
        self.alive.discard("x9")                                                    # resumed
        del self.win.windows[21]                                                    # the cockpit reopens but never comes up: failed
        rep = self.restore()
        m = self.record("restore", rep)["meta"]
        self.assertEqual(m["total"], len(rep["placed"]))
        self.assertEqual(m["exact"], sum(p["exact"] for p in rep["placed"]))
        self.assertLess(m["exact"], m["total"])
        self.assertIn({"what": "room", "exact": False}, [{k: p[k] for k in ("what", "exact")} for p in m["placed"]])
        for flag in ("resumed", "fallback", "moved", "failed"):
            self.assertEqual(m[flag], rep[flag], flag)
            self.assertTrue(m[flag], flag)
        self.assertEqual(len(m["fallback"]), 3)      # room-2 and the pop-out on the primary; the cockpit, in Chrome

    def test_a_failure_is_in_the_event_and_the_body(self):
        self.save()
        self.alive.discard("x9")

        def refuse(chair, window):
            raise RuntimeError("spawn refused")
        ev = self.record("restore", self.restore(resume=refuse))
        self.assertEqual(len(ev["meta"]["failed"]), 2)
        self.assertIn(", 2 failed", ev["body"])


class Routes(unittest.TestCase):
    """The daemon's three layout routes. A save here reads the REAL monitors and windows, read-only, and writes to a
    temp dir; no chair is configured, so nothing is spawned or moved."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.saved, layout.LAYOUTS = layout.LAYOUTS, pathlib.Path(self._tmp.name)
        store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.srv = make_server(store, "t", port=0, room=mcp.Room(store, self.log, "T_arc"))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.log.close()
        layout.LAYOUTS = self.saved
        self._tmp.cleanup()

    def call(self, path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-Room-Token": "t", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    @unittest.skipUnless(os.name == "nt", "the display layer (layout.Win) is Win32 user32/shcore")
    def test_restore_resumes_through_the_occupancy_into_the_saved_window(self):
        """W1 wiring: handles come from the occupancy (lane T only), and a dead chair comes back through the
        occupancy's own resume, into its saved WT window. The stub handle answers no pipe, so nothing is placed."""
        self_dir = self._tmp.name

        class Ref:
            def __init__(self, handle):
                self.handle = handle

        class Occ:
            calls = []

            def ref(self, chair):
                return Ref({"key": f"t-none-{chair}", "dir": str(pathlib.Path(self_dir) / chair)})

            def spawn(self, chair, origin, resume=False, window=None):
                self.calls.append((chair, resume, window))
                return {"chair": chair, "runtime": {"key": f"t-none-{chair}.g1", "dir": str(pathlib.Path(self_dir) / chair)}}
        self.srv.occupancy = Occ()
        self.srv.adapters = {"c1": type("A", (), {"lane": "T"})(), "x1": type("A", (), {"lane": "H"})()}
        (pathlib.Path(self_dir) / "walk.json").write_text(json.dumps(
            {"name": "walk", "windows": [{"name": "room-2", "chairs": ["c1"], "monitor": "gone", "at": [0, 0, 10, 10]}],
             "cockpit": [], "monitors": [], "skipped": []}), encoding="utf-8")
        code, rep = self.call("/api/layout/restore", {"name": "walk"})
        self.assertEqual(code, 200)
        self.assertEqual(Occ.calls, [("c1", True, "room-2")])            # x1 (lane H) is not a layout's business
        self.assertEqual(rep["resumed"], ["c1 into room-2"])
        self.assertTrue(any(f.startswith("c1: its pane did not answer after resume") for f in rep["failed"]), rep)
        [ev] = self.events()
        self.assertEqual((rep["event"], ev["meta"]["verb"], ev["meta"]["resumed"], ev["meta"]["failed"]),
                         (ev["id"], "restore", rep["resumed"], rep["failed"]))

    def events(self):
        return [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == "layout"]

    @unittest.skipUnless(os.name == "nt", "the display layer (layout.Win) is Win32 user32/shcore")
    def test_save_list_and_the_refusals(self):
        code, lay = self.call("/api/layout/save", {"name": "walk"})
        self.assertEqual(code, 200)
        self.assertEqual(lay["windows"], [])                      # no lane-T chair on this daemon
        self.assertTrue(lay["monitors"] and all(m["id"] for m in lay["monitors"]))
        # the echo names its receipt, and the receipt is in room.db with the monitors the save read off the OS
        [ev] = self.events()
        self.assertEqual((lay["event"], ev["meta"]["verb"]), (ev["id"], "save"))
        self.assertEqual([m["id"] for m in ev["meta"]["monitors"]], [m["id"] for m in lay["monitors"]])
        self.assertTrue(all(isinstance(m["dpi"], int) for m in ev["meta"]["monitors"]))
        self.assertEqual(self.call("/api/layouts"), (200, {"layouts": ["walk"]}))
        code, err = self.call("/api/layout/save", {"name": "walk", "force": True})
        self.assertEqual(code, 400)
        self.assertIn("takes {name}", err["detail"])
        code, err = self.call("/api/layout/restore", {"name": "never-saved"})
        self.assertEqual((code, err["detail"]), (404, "no saved layout named 'never-saved'"))
        self.assertEqual(len(self.events()), 1)                   # a refusal did nothing, so it records nothing

    def test_a_room_less_daemon_refuses_before_saving_anything(self):
        self.srv.room = None
        code, err = self.call("/api/layout/save", {"name": "walk"})
        self.assertEqual(code, 503)
        self.assertIn("recorded in its log", err["detail"])
        self.assertEqual(layout.names(), [])                      # nothing saved that the log does not know about


class Pages(unittest.TestCase):
    def test_the_pop_out_title_is_the_one_restore_reads(self):
        """The title lives in chair.html and restore matches it by CHAIR_PAGE: an edit to either turns this red,
        instead of restore silently no longer finding pop-outs (occ `_73` #2)."""
        html = (pathlib.Path(__file__).resolve().parents[2] / "web" / "chair.html").read_text(encoding="utf-8")
        template = next(line for line in html.splitlines() if "document.title =" in line)
        self.assertIn("document.title = `${c}" + layout.CHAIR_PAGE + "`", template)

    def test_the_main_title_is_the_one_save_reads(self):
        """index.html titles the main cockpit "<project_name> · TITLE" and page_of matches exactly that: a change to the
        JS shape turns this red, instead of Save silently skipping the owner's main window again (occ LOG 1, room:34888)."""
        html = (pathlib.Path(__file__).resolve().parents[2] / "web" / "index.html").read_text(encoding="utf-8")
        visible = re.sub(r"<!--.*?-->|/\*.*?\*/|^[ \t]*//[^\n]*$", "", html, flags=re.S | re.M)
        lines = [ln.strip() for ln in visible.splitlines() if re.match(r"^[ \t]*document\.title\s*=", ln)]
        self.assertEqual(lines, ['document.title = (row?.project_name ? row.project_name + " · " : "") + '
                                 f'"{layout.TITLE}";'])

    def test_page_of(self):
        self.assertEqual(layout.page_of("The Rust Room"), "/")
        self.assertEqual(layout.page_of("c1 · Shoulder-surf · The Rust Room"), "/web/chair.html?chair=c1")
        self.assertIsNone(layout.page_of("Stream · The Rust Room"))

    def test_page_of_named_project(self):
        """index.html titles the main cockpit "<project_name> · TITLE"; only that exact name reads as "/" (room:34758)."""
        self.assertEqual(layout.page_of("The Rust Room · The Rust Room", "The Rust Room"), "/")
        self.assertEqual(layout.page_of("Proj · The Rust Room", "Proj"), "/")
        self.assertIsNone(layout.page_of("Stream · The Rust Room", "Proj"))      # a panel pop-out, still no page
        self.assertIsNone(layout.page_of("Other · The Rust Room", "Proj"))
        self.assertEqual(layout.page_of("c1 · Shoulder-surf · The Rust Room", "Proj"), "/web/chair.html?chair=c1")
        self.assertEqual(layout.page_of("The Rust Room", "Proj"), "/")


if __name__ == "__main__":
    unittest.main()
