"""oc#30 (3): a page's pop-out opens as a frame window, only for the room's own origin, one window per page, and Quit
closes them all. No WebView2: webview.create_window is stubbed, and the Frame is a bare object with the fields popout()
and quit() read. The real window is the probe's (_scratch/probes/popout_probe.py) and smoke.py's.

    frame\\.venv\\Scripts\\python -m unittest frame.tests.test_popout
"""
import ctypes
import http.server
import inspect
import json
import queue
import threading
import time
import types
import unittest
from unittest import mock

from frame import host

ROOM = "http://127.0.0.1:8787/"


class Target(unittest.TestCase):
    def test_only_the_room_s_own_origin(self):
        for url in (ROOM + "web/chair.html?chair=cc6", "http://127.0.0.1:8787/", ROOM + "web/board.html#x"):
            self.assertEqual(host.popout_target(ROOM, url), url, url)
        for url in ("https://example.com/", "http://127.0.0.1:8788/web/chair.html", "https://127.0.0.1:8787/",
                    "http://localhost:8787/", "http://user:pw@127.0.0.1:8787/", "file:///C:/x.html",
                    "javascript:alert(1)", "http://127.0.0.1:99999999/", "", None):
            self.assertIsNone(host.popout_target(ROOM, url), url)


STEWARD = "http://127.0.0.1:8780/"


class StewardTarget(unittest.TestCase):
    def test_the_steward_origin_opens_only_when_named_and_exactly(self):
        self.assertEqual(host.popout_target(ROOM, STEWARD, (STEWARD,)), STEWARD)
        self.assertEqual(host.popout_target(ROOM, ROOM + "web/board.html", (STEWARD,)), ROOM + "web/board.html")
        self.assertIsNone(host.popout_target(ROOM, STEWARD))                       # not named: refused, as before
        for url in ("http://127.0.0.1:8781/", "https://127.0.0.1:8780/", "http://localhost:8780/", "http://u:p@127.0.0.1:8780/",
                    "file:///C:/x.html", "javascript:alert(1)", "http://127.0.0.1:99999999/", "", None):
            self.assertIsNone(host.popout_target(ROOM, url, (STEWARD,)), url)


class RegisteredRooms(unittest.TestCase):
    """P21-62: with the Steward as the home, room cockpits open (and keep their titles) by the registered-room list."""
    ROOM_PAGE = "http://127.0.0.1:8790/web/chair.html?chair=oc"

    def test_the_list_comes_off_the_home_pages_api_rooms_and_any_failure_is_empty(self):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = b'{"installed": {}, "rooms": [{"id": "a", "port": 8790}, {"id": "b", "port": 8791}]}'
        with mock.patch("frame.host.urllib.request.urlopen", return_value=answer) as opened:
            self.assertEqual(host.fetch_room_origins(STEWARD), ("http://127.0.0.1:8790/", "http://127.0.0.1:8791/"))
        self.assertEqual(opened.call_args.args[0], "http://127.0.0.1:8780/api/rooms")
        for bad in (OSError("down"), ValueError("html"), KeyError("rooms"), TypeError("none")):
            with self.subTest(bad=bad), mock.patch("frame.host.urllib.request.urlopen", side_effect=bad):
                self.assertEqual(host.fetch_room_origins(STEWARD), ())
        answer.__enter__.return_value.read.return_value = b'{"rooms": [{"port": "x"}]}'
        with mock.patch("frame.host.urllib.request.urlopen", return_value=answer):
            self.assertEqual(host.fetch_room_origins(STEWARD), ())

    def test_a_registered_room_opens_and_is_titled_the_steward_opens_untitled_and_an_unregistered_port_is_refused(self):
        f = frame()
        f.url, f.steward, f.rooms_fn = STEWARD, (STEWARD,), lambda: ("http://127.0.0.1:8790/",)
        self.assertEqual(f.allowed(self.ROOM_PAGE), self.ROOM_PAGE)
        self.assertTrue(f.titled(self.ROOM_PAGE))
        self.assertEqual(f.allowed(STEWARD), STEWARD)
        self.assertFalse(f.titled(STEWARD))                                        # layout.py finds room windows by title
        self.assertIsNone(f.allowed("http://127.0.0.1:8791/"))
        self.assertFalse(f.titled("http://127.0.0.1:8791/"))

    def test_no_answer_from_the_list_refuses_every_room_and_the_list_is_reused_within_the_ttl(self):
        f, calls = frame(), []
        f.url, f.steward = STEWARD, (STEWARD,)
        f.rooms_fn = lambda: calls.append(1) or ()
        self.assertIsNone(f.allowed(self.ROOM_PAGE))                              # fail closed
        self.assertIsNone(f.allowed(self.ROOM_PAGE))
        self.assertEqual(len(calls), 1)
        with mock.patch("frame.host.time.monotonic", return_value=f._rooms_at + host.ROOMS_TTL_S):
            f.allowed(self.ROOM_PAGE)
        self.assertEqual(len(calls), 2)

    def test_the_builtin_steward_opens_only_while_the_switchboard_reports_it_up_on_its_fixed_port(self):
        """P23-2 F3 (revw 579886, orch 579859): the builtin Steward room has no registry row, so /api/rooms never lists 8781. The
        frame allows it only while the switchboard's health has components.steward up on that port; anything else refuses it."""
        def health(body):
            answer = mock.MagicMock()
            answer.__enter__.return_value.read.return_value = json.dumps(body).encode()
            return answer
        up = {"state": "up", "port": 8781}
        with mock.patch("frame.host.urllib.request.urlopen", return_value=health({"components": {"steward": up}})) as opened:
            self.assertEqual(host.fetch_steward_origin(STEWARD, 8781), ("http://127.0.0.1:8781/",))
        self.assertEqual(opened.call_args.args[0], "http://127.0.0.1:8780/api/health")
        refused = [{"components": {"steward": {**up, "state": state}}} for state in ("starting", "blocked", "failed", "stopping", "not launched")]
        refused += [{"components": {"steward": {**up, "port": port}}} for port in (8790, "8781")]
        refused += [{"service": "tsar-switchboard"}, {"components": {}}, []]                      # a plain switchboard has no components
        for body in refused:
            with self.subTest(body=body), mock.patch("frame.host.urllib.request.urlopen", return_value=health(body)):
                self.assertEqual(host.fetch_steward_origin(STEWARD, 8781), ())
        for bad in (OSError("down"), ValueError("html")):
            with self.subTest(bad=bad), mock.patch("frame.host.urllib.request.urlopen", side_effect=bad):
                self.assertEqual(host.fetch_steward_origin(STEWARD, 8781), ())
        self.assertIn("fetch_steward_origin(self.steward[0], self.steward_port)", inspect.getsource(host.Frame._read_rooms))   # on the rooms TTL

    def test_the_page_marker_reads_a_cockpit_conn_or_the_flag_the_steward_module_sets_never_static_markup(self):
        for part in ("getElementById('conn')?.textContent", "dataset?.stewardReady", "'steward'", "null"):
            self.assertIn(part, host.PAGE_MARK_JS)
        self.assertNotIn("'rows'", host.PAGE_MARK_JS)                              # #rows is in the static markup before any JS runs


class Events:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, fn):
        self.handlers.append(fn)
        return self

    def fire(self):
        for fn in self.handlers:
            fn()


class FakeWindow:
    def __init__(self, title, url, js_api=None, text_select=False):     # pywebview 6.2.1's own default
        self._title, self.url, self.js_api, self.native, self.ran, self.calls = title, url, js_api, None, [], []
        self.text_select = text_select
        self.titles = []                         # every title set on it, in order
        self.events = types.SimpleNamespace(loaded=Events(), closed=Events())

    @property
    def title(self):
        return self._title

    @title.setter
    def title(self, text):
        self._title = text
        self.titles.append(text)

    def get_current_url(self):
        return self.url

    def run_js(self, js):
        self.ran.append(js)

    def restore(self):
        self.calls.append("restore")

    def show(self):
        self.calls.append("show")

    def destroy(self):
        self.calls.append("destroy")


def frame():
    f = host.Frame.__new__(host.Frame)          # no tray, no pystray: only what popout() and quit() read
    f.url, f.quitting, f.hwnd = ROOM, False, None
    f.api, f.popouts, f.pop_lock, f.opens = host.FrameApi(f), {}, threading.Lock(), queue.Queue(host.MAX_POPOUTS)
    f.window = f.api._window = FakeWindow("main", ROOM)
    f.raised = 0
    f.toast_opens = types.SimpleNamespace(ready=lambda: None)       # loaded() releases a toast clicked before the page was up (P14)
    f.raise_ = lambda: setattr(f, "raised", f.raised + 1)
    return f


class Popout(unittest.TestCase):
    def setUp(self):
        self.made = []
        patch = mock.patch("webview.create_window", side_effect=lambda *a, **k: self.made.append(FakeWindow(*a, **k))
                           or self.made[-1])
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_page_s_bridge_opens_one_frame_window_that_gets_the_same_keys(self):
        f, url = frame(), ROOM + "web/chair.html?chair=cc6"
        self.assertTrue(f.api.popout(url))
        [w] = self.made
        self.assertEqual(w.url, url)
        self.assertIsInstance(w.js_api, host.FrameApi)                    # its own ↗ works too, through its own api
        self.assertIsNot(w.js_api, f.api)
        self.assertIs(w.js_api._window, w)
        self.assertTrue(w.text_select)            # owner room:52375: pywebview's default injects body {user-select: none}
        w.events.loaded.fire()
        self.assertEqual(w.ran, [host.RELOAD_KEYS, host.POPOUT, host.ZOOM_WHEEL, host.TITLE_SYNC])

    def test_the_steward_page_opens_as_a_frame_window_with_the_keys_and_no_title_sync_and_only_when_the_frame_names_it(self):
        f = frame()
        self.assertFalse(f.api.popout(STEWARD))                                    # a bare frame names no Steward
        self.assertEqual(self.made, [])
        f.steward = (STEWARD,)
        self.assertTrue(f.api.popout(STEWARD))
        [w] = self.made
        self.assertEqual(w.url, STEWARD)
        w.events.loaded.fire()
        self.assertEqual(w.ran, [host.RELOAD_KEYS, host.POPOUT, host.ZOOM_WHEEL])  # a room page alone gets its title on the window

    def test_a_page_that_is_not_the_room_s_gets_no_title_sync(self):
        f = frame()
        f.window.url = "https://example.com/"
        f.loaded()
        self.assertEqual(f.window.ran, [host.RELOAD_KEYS, host.POPOUT, host.ZOOM_WHEEL])

    def test_a_url_that_cannot_be_read_still_gets_the_keys_and_pop_outs(self):
        """occ 34203: the title's failure costs only the title, never F5/Ctrl+R or the ↗."""
        f = frame()

        def unreadable():
            raise RuntimeError("mid-navigation")
        f.window.get_current_url = unreadable
        with self.assertLogs("frame", "WARNING"):
            f.loaded()
        self.assertEqual(f.window.ran, [host.RELOAD_KEYS, host.POPOUT, host.ZOOM_WHEEL])

    def test_the_frame_s_own_url_raises_the_main_window_and_opens_none(self):
        f = frame()
        self.assertTrue(f.popout(ROOM))
        self.assertEqual((f.raised, self.made), (1, []))

    def test_past_the_cap_nothing_opens_but_an_open_one_still_comes_forward(self):
        f = frame()
        urls = [ROOM + f"web/chair.html?chair=c{i}" for i in range(host.MAX_POPOUTS + 1)]
        self.assertTrue(all(f.popout(u) for u in urls[:-1]))
        self.assertFalse(f.popout(urls[-1]))
        self.assertEqual(len(self.made), host.MAX_POPOUTS)
        self.assertTrue(f.popout(urls[0]))
        self.assertEqual(self.made[0].calls, ["restore", "show"])

    def test_a_second_click_raises_the_open_one_and_a_closed_one_opens_again(self):
        f, url = frame(), ROOM + "web/chair.html?chair=cc6"
        f.popout(url)
        f.popout(url)
        self.assertEqual(len(self.made), 1)
        self.assertEqual(self.made[0].calls, ["restore", "show"])
        self.made[0].events.closed.fire()
        f.popout(url)
        self.assertEqual(len(self.made), 2)

    def test_another_origin_is_refused_and_opens_nothing(self):
        f = frame()
        self.assertFalse(f.api.popout("https://example.com/"))
        self.assertEqual((self.made, f.popouts), ([], {}))

    def test_quit_destroys_every_pop_out_before_the_main_window_and_opens_none_after(self):
        f = frame()
        f.save_geometry = lambda: None
        f.popout(ROOM + "web/chair.html?chair=a")
        f.popout(ROOM + "web/chair.html?chair=b")
        f.quit()
        self.assertEqual([w.calls for w in self.made], [["destroy"], ["destroy"]])
        self.assertEqual(f.window.calls, ["destroy"])
        self.assertFalse(f.popout(ROOM + "web/chair.html?chair=c"))
        self.assertEqual(len(self.made), 2)

    def test_the_script_takes_only_blank_links_of_the_page_s_own_origin(self):
        for part in ('a[target="_blank"]', "a.origin !== location.origin", "window.pywebview.api.popout(a.href)",
                     "preventDefault", "window.__framePopout", "}, true)"):
            self.assertIn(part, host.POPOUT)


PINNED = b'{"url": "http://127.0.0.1:8787/web/chair.html?chair=c1"}'     # room/tests/test_layout.py pins the sender's


class Wire(unittest.TestCase):
    """G2: Restore's WM_COPYDATA. One magic, exactly {"url": str}, capped, no NUL, no control characters."""

    def test_the_pinned_bytes_decode_to_their_url(self):
        self.assertEqual(host.decode_open(host.COPYDATA_MAGIC, PINNED), ROOM + "web/chair.html?chair=c1")
        self.assertEqual((host.COPYDATA_MAGIC, host.COPYDATA_MAX), (0x54530001, 2048))

    def test_everything_else_is_refused(self):
        big = b'{"url": "' + b"a" * host.COPYDATA_MAX + b'"}'
        for dw, raw in ((0x54530002, PINNED), (0, PINNED), (host.COPYDATA_MAGIC, b""), (host.COPYDATA_MAGIC, big),
                        (host.COPYDATA_MAGIC, PINNED + b"\0"), (host.COPYDATA_MAGIC, b'{"url": "\xff"}'),
                        (host.COPYDATA_MAGIC, b"not json"), (host.COPYDATA_MAGIC, b'["http://127.0.0.1:8787/"]'),
                        (host.COPYDATA_MAGIC, b'{"url": "http://127.0.0.1:8787/", "x": 1}'),
                        (host.COPYDATA_MAGIC, b'{"url": 7}'), (host.COPYDATA_MAGIC, b'{"URL": "x"}'),
                        (host.COPYDATA_MAGIC, b'{"url": "http://127.0.0.1:8787/\\u0000"}'),
                        (host.COPYDATA_MAGIC, b'{"url": "http://127.0.0.1:8787/\\n"}'),
                        (host.COPYDATA_MAGIC, "﻿".encode() + PINNED)):
            with self.subTest(dw=dw, raw=raw[:60]), self.assertRaises(ValueError):
                host.decode_open(dw, raw)


def copydata(dw, raw, cb=None):
    """A COPYDATASTRUCT in this process's memory, as the tray's WndProc gets it: -> (lparam, what keeps it alive)."""
    buf = ctypes.create_string_buffer(raw, len(raw)) if raw else None
    cds = host.COPYDATASTRUCT(dw, len(raw) if cb is None else cb, ctypes.cast(buf, ctypes.c_void_p) if buf else None)
    return ctypes.addressof(cds), (cds, buf)


class CopyData(unittest.TestCase):
    def test_a_good_ask_is_queued_not_opened_in_the_wndproc(self):
        f = frame()
        with mock.patch("webview.create_window") as made:
            lp, keep = copydata(host.COPYDATA_MAGIC, PINNED)
            self.assertEqual(f.on_copydata(lp), 1)
            made.assert_not_called()
        self.assertEqual(f.opens.get_nowait(), ROOM + "web/chair.html?chair=c1")

    def test_a_bad_ask_is_refused_and_queues_nothing(self):
        f = frame()
        for dw, raw, cb in ((1, PINNED, None), (host.COPYDATA_MAGIC, b"{}", None),
                            (host.COPYDATA_MAGIC, PINNED, host.COPYDATA_MAX + 1),     # refused before it is read
                            (host.COPYDATA_MAGIC, b"", 5)):                           # a length with no data
            with self.subTest(dw=dw, raw=raw, cb=cb), self.assertLogs("frame", "WARNING"):
                lp, keep = copydata(dw, raw, cb)
                self.assertEqual(f.on_copydata(lp), 0)
        self.assertTrue(f.opens.empty())

    def test_a_full_queue_refuses(self):
        f = frame()
        for _ in range(host.MAX_POPOUTS):
            f.opens.put_nowait("x")
        lp, keep = copydata(host.COPYDATA_MAGIC, PINNED)
        with self.assertLogs("frame", "WARNING"):
            self.assertEqual(f.on_copydata(lp), 0)

    def test_the_opener_thread_opens_through_popout_and_one_failure_does_not_stop_it(self):
        f, seen, done = frame(), [], threading.Event()

        def popout(url):                      # popout() is where the origin check lives, so every open goes through it
            seen.append(url)
            if url == "bad":
                raise RuntimeError("boom")
            done.set()
        f.popout = popout
        for url in ("bad", ROOM + "web/chair.html?chair=c1"):
            f.opens.put_nowait(url)
        with self.assertLogs("frame", "ERROR"):
            threading.Thread(target=f.open_queued, daemon=True).start()
            self.assertTrue(done.wait(5))
        self.assertEqual(seen, ["bad", ROOM + "web/chair.html?chair=c1"])


class Title(unittest.TestCase):
    def setUp(self):
        patch = mock.patch("webview.create_window", side_effect=lambda *a, **k: FakeWindow(*a, **k))
        patch.start()
        self.addCleanup(patch.stop)

    def test_each_window_s_api_titles_only_its_own_window(self):
        f = frame()
        f.popout(ROOM + "web/chair.html?chair=a")
        f.popout(ROOM + "web/chair.html?chair=b")
        a, b = f.popouts[ROOM + "web/chair.html?chair=a"], f.popouts[ROOM + "web/chair.html?chair=b"]
        self.assertTrue(a.js_api.title("a · Shoulder-surf · The Rust Room"))
        self.assertTrue(f.api.title("The Rust Room"))
        self.assertEqual((a.titles, b.titles, f.window.titles),
                         (["a · Shoulder-surf · The Rust Room"], [], ["The Rust Room"]))
        # the api has no way to name another window: its only arguments are the text
        self.assertEqual([n for n in dir(a.js_api) if not n.startswith("_")], ["popout", "title"])

    def test_control_characters_go_the_length_is_capped_and_unchanged_is_a_no_op(self):
        f = frame()
        f.api.title("The\0 Sit‮uation\n Room")
        f.api.title("The Rust Room")
        f.api.title("x" * 500)
        self.assertEqual(f.window.titles, ["The Rust Room", "x" * host.TITLE_MAX])

    def test_off_the_room_s_origin_it_does_nothing(self):
        f = frame()
        f.window.url = "https://example.com/"
        self.assertFalse(f.api.title("Evil · The Rust Room"))
        self.assertFalse(f.api.title(7))
        self.assertEqual(f.window.titles, [])

    def test_the_script_watches_the_whole_head(self):
        for part in ("api.title(last)", "MutationObserver(send)", "document.head", "subtree: true", "characterData: true",
                     "window.__frameTitle", "document.title !== last"):
            self.assertIn(part, host.TITLE_SYNC)


REAL_FETCH_ROWS = host.fetch_room_rows          # ToastRooms.setUp replaces host.fetch_room_rows


class NavWindow(FakeWindow):
    """The main window for a toast click: records roomOpen asks and navigations; the test moves `url` when a page 'loads'."""

    def __init__(self, url):
        super().__init__("main", url)
        self.opened, self.loads, self.load_error = [], [], None

    def evaluate_js(self, js):
        self.opened.append(js)
        return True

    def load_url(self, url):
        if self.load_error:
            raise self.load_error
        self.loads.append(url)


class ToastRooms(unittest.TestCase):
    """P25-3: the toasts and the automation gate follow every room the switchboard reports up, not the home the window opened on."""
    A, B, C = "http://127.0.0.1:8790/", "http://127.0.0.1:8791/", "http://127.0.0.1:8792/"

    @staticmethod
    def row(room_id, port, up, error=None):
        """A row in the shape the switchboard's /api/rooms emits (room_row): up and error at the top level."""
        return {"id": room_id, "port": port, "up": up, "boot_id": "b" * 12 if up else None, "code_ref": "c" * 40 if up else None,
                "secret_fence": up, "error": error}

    def setUp(self):
        self.rows = [self.row("a", 8790, True), self.row("b", 8791, True), self.row("c", 8792, False)]
        for target, fake in (("frame.host.fetch_room_rows", lambda home: self.rows),
                             ("frame.host.fetch_steward_origin", lambda home, port: ())):
            patch = mock.patch(target, fake)
            patch.start()
            self.addCleanup(patch.stop)
        self.f = frame()
        self.f.url, self.f.steward, self.f.steward_port = STEWARD, (STEWARD,), 8781
        self.f.rooms_fn = self.f._read_rooms
        self.f.window = self.window = NavWindow(self.A + "web/chair.html")
        self.f.toast_opens = self.opens = host.toasts.Opens(self.f.open_in_page)
        self.opens.ready()

    def test_the_rows_come_back_whole_and_a_bad_port_or_a_failed_read_is_none(self):
        row = self.row("a", 8790, True)
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = json.dumps({"rooms": [row]}).encode()
        with mock.patch("frame.host.urllib.request.urlopen", return_value=answer):
            self.assertEqual(REAL_FETCH_ROWS(STEWARD), [row])
        answer.__enter__.return_value.read.return_value = b'{"rooms": [{"port": "x"}]}'
        with mock.patch("frame.host.urllib.request.urlopen", return_value=answer):
            self.assertIsNone(REAL_FETCH_ROWS(STEWARD))
        with mock.patch("frame.host.urllib.request.urlopen", side_effect=OSError("down")):
            self.assertIsNone(REAL_FETCH_ROWS(STEWARD))

    def test_up_rooms_are_the_up_and_error_free_rows_and_authorization_still_lists_the_down_ones(self):
        self.rows.append(self.row("d", 8793, True, "identity mismatch"))
        self.rows.append({"port": 8794, "up": True, "error": None})                        # no id
        self.assertEqual(self.f.rooms_up(), {"a": self.A, "b": self.B})
        self.assertEqual(self.f.room_origins(), (self.A, self.B, self.C, "http://127.0.0.1:8793/", "http://127.0.0.1:8794/"))
        self.assertIsNotNone(self.f.allowed(self.C))                              # c is down, yet a pop-out to it is still allowed

    def test_rows_copied_from_the_real_switchboard_answer_make_the_up_rooms_live(self):
        """orch#219: GET :8780/api/rooms, 10-28 08:39 ET, two rooms up and two down (the switchboard's rows, up and error top-level)."""
        self.rows = [
            {"id": "tsar", "port": 8787, "up": True, "boot_id": "2f8a1b2085e5", "code_ref": "87624ab30c6688de26e8fc8234cbac728bb441ae",
             "secret_fence": True, "error": None},
            {"id": "kestrel", "port": 8790, "up": True, "boot_id": "df420282189e", "code_ref": "27595c73fc862ce049ef234bb21681759948313f",
             "secret_fence": True, "error": None},
            {"id": "website", "port": 8791, "up": False, "boot_id": None, "code_ref": None, "secret_fence": False,
             "error": "port 8791 gave no answer within 1 s", "unanswered": True}]
        self.assertEqual(self.f.rooms_up(), {"tsar": "http://127.0.0.1:8787/", "kestrel": self.A})
        self.assertEqual(self.f.live_origins(), [self.A, "http://127.0.0.1:8787/"])   # the window shows kestrel, so it is first

    def test_a_list_that_answers_after_the_old_one_second_still_yields_rows(self):
        """orch#219: the switchboard's /api/rooms took ~1.02 s with two rooms down and a 1 s read timed out, so frame control was shut.
        A real server answers after 1.2 s: the default wait gets the rows, and a short passed timeout is honoured (None)."""
        body = json.dumps({"rooms": [self.row("tsar", 8787, True)]}).encode()

        class Slow(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(1.2)
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        home = f"http://127.0.0.1:{server.server_address[1]}/"
        self.assertEqual(REAL_FETCH_ROWS(home), [self.row("tsar", 8787, True)])
        self.assertIsNone(REAL_FETCH_ROWS(home, timeout=0.3))

    def test_a_room_list_that_does_not_answer_is_none_not_empty(self):
        self.rows = None
        self.assertIsNone(self.f.rooms_up())
        self.assertEqual(self.f.room_origins(), ())

    def test_live_origins_put_the_shown_room_first_and_never_count_a_page_that_is_no_room(self):
        self.window.url = self.B + "web/x.html"
        self.assertEqual(self.f.live_origins(), [self.B, self.A])
        self.window.url = STEWARD + "console"                                      # the Steward console answers 200 with every room down
        self.assertEqual(self.f.live_origins(), [self.A, self.B])
        self.rows = [self.row("a", 8790, False)]
        f = self.f
        with mock.patch("frame.host.time.monotonic", return_value=(f._rooms_at or 0) + host.ROOMS_TTL_S):
            self.assertEqual(f.live_origins(), [])

    def test_a_click_on_the_room_the_window_shows_asks_the_page(self):
        self.opens.click("a/desk:room:5")
        self.opens.flush()
        self.assertEqual(self.window.loads, [])
        self.assertEqual(len(self.window.opened), 1)
        self.assertIn('window.roomOpen("desk", "room:5")', self.window.opened[0])

    def test_a_click_on_another_room_navigates_once_and_the_targets_load_delivers_it_once_to_the_right_page(self):
        self.opens.click("b/desk:room:5")
        self.opens.flush()
        self.assertEqual(self.window.loads, [self.B])
        self.opens.flush(); self.opens.flush()                                     # the tray raising again while the page loads
        self.assertEqual((self.window.loads, self.window.opened), ([self.B], []))  # nothing reached the OLD page's roomOpen
        self.window.url = self.B                                                   # the target page loaded
        self.opens.ready()
        self.assertEqual(len(self.window.opened), 1)
        self.assertIn('window.roomOpen("desk", "room:5")', self.window.opened[0])
        self.opens.flush()
        self.assertEqual((len(self.window.opened), self.window.loads), (1, [self.B]))

    def test_the_old_pages_own_load_event_mid_navigation_neither_delivers_nor_drops_nor_navigates_again(self):
        self.opens.click("b/phase:3")
        self.opens.flush()
        self.opens.ready()                                                          # the old page's loaded event, window still on A
        self.assertEqual((self.window.loads, self.window.opened), ([self.B], []))
        self.window.url = self.B
        self.opens.ready()
        self.assertEqual(len(self.window.opened), 1)

    def test_a_different_room_loaded_in_its_place_drops_the_click_with_a_log_and_never_loops(self):
        self.opens.click("b/phase:3")
        self.opens.flush()
        self.window.url = self.C
        with self.assertLogs("frame", "WARNING"):
            self.opens.ready()
        self.opens.flush()
        self.assertEqual((self.window.loads, self.window.opened), ([self.B], []))

    def test_a_room_that_is_not_up_or_a_navigation_that_fails_drops_the_click_and_the_queue_flows_on(self):
        self.opens.click("c/phase:1")                                               # c is down
        with self.assertLogs("frame", "WARNING"):
            self.opens.flush()
        self.assertEqual(self.window.loads, [])
        self.window.load_error = RuntimeError("closing")
        self.opens.click("b/phase:2")
        with self.assertLogs("frame", "WARNING"):
            self.opens.flush()
        self.window.load_error = None
        self.opens.click("a/phase:4")                                               # still delivered: the hold was released
        self.opens.flush()
        self.assertEqual(len(self.window.opened), 1)
        self.assertIn('window.roomOpen("phase", 4)', self.window.opened[0])


if __name__ == "__main__":
    unittest.main()
