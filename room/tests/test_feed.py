"""room/feed.py and shim.Feed: a headless chair's screen on disk and read back by cursor (oc room:1686, piece 1).
No process runs here; the real headless shim is test_shim.Headless.
"""
import base64
import json
import pathlib
import sys
import tempfile
import threading
import unittest

from room import feed, shim


class FakePty:
    def __init__(self, cols=100, rows=30):
        self.size, self.resizes = (cols, rows), []

    def resize(self, cols, rows):
        self.resizes.append((cols, rows))
        self.size = (cols, rows)


def text(chunk):
    return base64.b64decode(chunk["data"]).decode("utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)          # cleanups run last-first: every Feed made later closes before this
        self.dir = pathlib.Path(self._tmp.name)
        self.pty = FakePty()

    def make(self, max_bytes=shim.FEED_MAX):
        f = shim.Feed(self.dir, self.pty, max_bytes)
        self.addCleanup(f.close)
        return f


class Reads(Base):
    def test_first_read_resets_and_carries_the_size(self):
        self.make().write(b"hello")
        c = feed.read(self.dir)
        self.assertEqual((text(c), c["reset"], c["cursor"], c["cols"], c["rows"]), ("hello", True, "0:5", 100, 30))

    def test_a_cursor_continues_without_reset(self):
        f = self.make()
        f.write(b"one ")
        c = feed.read(self.dir)
        f.write(b"two")
        c2 = feed.read(self.dir, c["cursor"])
        self.assertEqual((text(c2), c2["reset"], c2["cursor"]), ("two", False, "0:7"))
        self.assertEqual(text(feed.read(self.dir, c2["cursor"])), "")

    def test_a_bad_or_foreign_cursor_starts_over(self):
        self.make().write(b"abc")
        for bad in ("junk", "0:999", "-1:0", "7:0"):
            c = feed.read(self.dir, bad)
            self.assertEqual((text(c), c["reset"]), ("abc", True), bad)

    def test_a_chunk_is_capped(self):
        self.make().write(b"x" * 100)
        c = feed.read(self.dir, max_bytes=40)
        self.assertEqual((len(text(c)), c["cursor"]), (40, "0:40"))

    def test_no_feed_is_an_error_naming_the_path(self):
        with self.assertRaises(feed.FeedError) as cm:
            feed.read(self.dir)
        self.assertIn(str(self.dir), str(cm.exception))


class Rolls(Base):
    def test_a_full_segment_rolls_repaints_and_an_old_cursor_resets(self):
        f = self.make(max_bytes=10)
        f.write(b"0123456789")                       # hits the cap: segment 1 starts
        c_old = "0:10"
        self.assertEqual(json.loads((self.dir / "feed.json").read_text())["segment"], 1)
        self.assertEqual(self.pty.resizes, [(99, 30), (100, 30)], "a roll makes the child repaint")
        f.write(b"fresh")
        c = feed.read(self.dir, c_old)
        self.assertEqual((text(c), c["reset"], c["cursor"]), ("fresh", True, "1:5"))

    def test_only_the_last_two_segments_are_kept(self):
        f = self.make(max_bytes=4)
        for _ in range(4):
            f.write(b"abcd")
        self.assertEqual(sorted(p.name for p in self.dir.glob("feed.*.vt")), ["feed.3.vt", "feed.4.vt"])

    def test_the_index_follows_a_resize(self):
        f = self.make()
        self.pty.size = (80, 20)
        f.index()
        self.assertEqual(feed.read(self.dir)["cols"], 80)


class Riders(Base):
    """occ _105 on piece 1: J1 one set of layout names, J2 no re-parse or reopen while idle, J4 ShimError from feed; and the
    unlink race cxw logged."""

    def test_an_unchanged_index_is_parsed_once_and_the_segment_stays_open(self):
        f = self.make()
        f.write(b"a")
        r = feed.Reader(self.dir)
        self.addCleanup(r.close)
        r.read()
        fh = r._fh
        from unittest import mock
        with mock.patch.object(feed.json, "loads", side_effect=AssertionError("re-parsed an unchanged index")):
            f.write(b"b")
            c = r.read("0:1")
        self.assertEqual((text(c), r._fh), ("b", fh))

    def test_a_roll_reopens_on_the_new_segment(self):
        f = self.make(max_bytes=4)
        f.write(b"abcd")                             # rolls to segment 1
        r = feed.Reader(self.dir)
        self.addCleanup(r.close)
        c = r.read("0:4")
        self.assertEqual((c["reset"], r._seg), (True, 1))

    def test_the_layout_names_are_the_shims(self):
        self.make().write(b"x")
        self.assertTrue((self.dir / shim.FEED_INDEX).exists())
        self.assertTrue(shim.feed_path(self.dir, 0).exists())

    def test_shim_error_is_reachable_from_feed(self):
        self.assertIs(feed.ShimError, shim.ShimError)

    def test_a_readers_open_segment_never_blocks_the_prune(self):
        f = self.make(max_bytes=4)
        f.write(b"ab")
        r = feed.Reader(self.dir)
        self.addCleanup(r.close)
        r.read()                                      # holds segment 0 open, with delete sharing
        f.write(b"cd")                                # segment 1
        f.write(b"abcd")                              # segment 2: 0 is pruned although the reader still holds it
        self.assertFalse(shim.feed_path(self.dir, 0).exists())
        c = r.read("0:2")
        self.assertEqual((c["reset"], r._seg), (True, 2))

    def test_a_segment_held_by_a_plain_open_is_pruned_at_a_later_roll(self):
        f = self.make(max_bytes=4)
        f.write(b"abcd")                             # segment 1
        held = open(shim.feed_path(self.dir, 0), "rb")   # a viewer still on segment 0
        f.write(b"abcd")                             # segment 2: 0 is due but held, so it stays
        if sys.platform == "win32":
            self.assertTrue(shim.feed_path(self.dir, 0).exists(), "a plain open on Windows pins the segment")
        else:
            self.assertFalse(shim.feed_path(self.dir, 0).exists(), "POSIX unlink does not wait for a reader")
        held.close()
        f.write(b"abcd")                             # segment 3: 0 (and 1) go now
        self.assertEqual(sorted(p.name for p in self.dir.glob("feed.*.vt")), ["feed.2.vt", "feed.3.vt"])


class Follows(Base):
    def test_first_chunk_always_then_only_news_and_it_ends_when_idle(self):
        f = self.make()
        f.write(b"a")
        clock = [0.0]
        stop = threading.Event()
        got = []
        for c in feed.follow(self.dir, None, stop, poll=0, clock=lambda: clock[0], idle_s=5):
            got.append(text(c))
            if len(got) == 1:
                f.write(b"b")
            else:
                clock[0] = 10                       # nothing more arrives: idle ends it
        self.assertEqual(got, ["a", "b"])

    def test_stop_ends_it(self):
        self.make().write(b"a")
        stop = threading.Event()
        stop.set()
        self.assertEqual(list(feed.follow(self.dir, None, stop)), [])


class Panes(unittest.TestCase):
    """The chair -> its pane, for the routes: only a lane-T occupant with a dir has one."""

    class Occ:
        def __init__(self, refs):
            self.refs = refs

        def ref(self, chair):
            return self.refs.get(chair)

    class Ref:
        def __init__(self, handle):
            self.handle = handle

    def test_a_pane_handle_is_found_and_the_rest_are_named(self):
        occ = self.Occ({"cc5": self.Ref({"key": "cc5.g1", "dir": r"C:\x"}), "cxv2": self.Ref(object()),
                        "cc4": self.Ref(None)})
        self.assertEqual(feed.pane_of(occ, "cc5")["key"], "cc5.g1")
        for chair in ("cxv2", "cc4", "nobody"):
            with self.assertRaises(feed.FeedError) as cm:
                feed.pane_of(occ, chair)
            self.assertIn(repr(chair), str(cm.exception))
        with self.assertRaises(feed.FeedError):
            feed.pane_of(None, "cc5")

    def test_keys_to_a_chair_with_no_pane_never_reach_a_pipe(self):
        with self.assertRaises(feed.FeedError):
            feed.keys(self.Occ({}), "cc5", 1, "\r")

    def test_keys_for_another_generation_are_stale_and_never_reach_a_pipe(self):
        # occ W1: the generation check is occupancy.current_ref's, under the chair lock (feed's NotCurrent is gone)
        from room.tests.test_current_ref import rig
        from room.occupancy import Stale
        from unittest import mock
        with rig() as (occ, _):
            with mock.patch.object(feed.shim, "keys", side_effect=AssertionError("sent to the new occupant")):
                with self.assertRaises(Stale):
                    feed.keys(occ, "cc5", 1, "\r")


class TailText(Base):
    """oc#97: OC reads a pane's words, not its layout. The tail of the current segment with the VT escapes cut."""

    def test_the_tail_is_the_screen_s_words_with_no_escape_left(self):
        f = self.make()
        f.write(b"\x1b[2J\x1b[1;1H\x1b[1mDo you trust\x1b[0m the files in this folder?\r\n\x1b[32m> Yes\x1b[0m"
                b"\x1b]0;title\x07 \x1b[?25l")
        out = feed.tail_text(self.dir)
        self.assertIn("Do you trust the files in this folder?", out)
        self.assertIn("> Yes", out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("title", out)                       # an OSC window title is not screen text

    def test_it_is_capped_at_the_tail(self):
        f = self.make()
        f.write(b"OLD " * 5000 + b"NEWEST")
        out = feed.tail_text(self.dir, max_bytes=64)
        self.assertTrue(out.endswith("NEWEST"))
        self.assertLessEqual(len(out), 64)

    def test_no_feed_is_a_feed_error_naming_the_path(self):
        with self.assertRaises(feed.FeedError):
            feed.tail_text(self.dir / "absent")


if __name__ == "__main__":
    unittest.main()
