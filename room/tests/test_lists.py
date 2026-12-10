"""Lists (oc#177): the `list` tool, the fold, GET /api/lists and POST /api/lists/mark, over a real log and store.
A mark follows its item KEY, never its position; a republish keeps a mark only for a key it still holds; a list event is a
record (not mail, wakes nobody) and comes back through boot replay; every refusal names its cause and writes nothing.
"""
import json
import os
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from room import db, lists, mcp, roomconfig
from room.server import make_server
from room.store import Store

ARC = "T_arc"
CONFIG = "".join(f'[chairs.{chair}]\nvendor = "claude"\nroles = ["{role}"]\narc = "{arc}"\n'
                 for chair, role, arc in (("c1", "ENG", ARC), ("c2", "ENG", ARC), ("o1", "OC", ARC), ("x1", "ENG", "Other")))


def items(*keys):
    return [{"lede": f"Job {k}", "key": k} for k in keys]


class Lists(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        was = roomconfig.freeze(roomconfig.parse(CONFIG))
        self.addCleanup(roomconfig.freeze, was)
        self.store, self.log = Store(), db.Log(root / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)
        self.srv = make_server(self.store, "tok", port=0, room=self.room)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tool(self, args, chair="c1"):
        r = mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                          "params": {"name": "list", "arguments": args}})["result"]
        return r["structuredContent"] if not r["isError"] else r["content"][0]["text"]

    def publish(self, *keys, chair="c1", **over):
        return self.tool({"op": "publish", "title": "Jobs", "items": items(*keys), **over}, chair)

    def http(self, path, body=None, origin=True):
        headers = {"Content-Type": "application/json", "X-Room-Token": "tok", **({"Origin": self.url} if origin else {})}
        req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET", headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def mark(self, list_id, key, state, arc=ARC):
        return self.http("/api/lists/mark", {"arc": arc, "id": list_id, "item_key": key, "state": state})

    def states(self, arc=ARC):
        return {i["key"]: i["state"] for r in lists.rows(lists.events_of(self.store), arc) for i in r["items"]}

    # ---- publish -------------------------------------------------------------------------------------------------
    def test_a_publish_echoes_its_keys_and_is_a_record_not_mail(self):
        out = self.tool({"op": "publish", "title": "Jobs", "items": [{"lede": "A", "key": "mine"}, {"lede": "B"}]})
        self.assertEqual((out["arc"], out["action"]), (ARC, "publish"))
        self.assertEqual(out["items"][0], "mine")
        self.assertRegex(out["items"][1], r"^i[0-9a-f]{8}$")
        ev = self.store.events[out["event"]]
        self.assertEqual((ev["kind"], ev["meta"]["event"]), ("system", "list"))
        self.assertEqual(self.store.bucket(("mail",)), ())                      # not mail: nothing to wake
        self.assertEqual(lists.rows(lists.events_of(self.store), ARC)[0]["by"], "c1")

    def test_the_arc_is_the_chairs_not_an_argument(self):
        self.assertIn("does not take", self.tool({"op": "publish", "title": "t", "items": items("a"), "arc": "Other"}))
        self.publish("a", chair="x1")
        self.assertEqual(lists.rows(lists.events_of(self.store), "Other")[0]["by"], "x1")
        self.assertEqual(self.tool({"op": "show"}, "c1")["lists"], [])           # c1 does not see another arc's lists

    def test_bad_publishes_are_refused_by_name_and_write_nothing(self):
        bad = [({"title": "", "items": items("a")}, "title is required"),
               ({"title": "t", "items": []}, "1 to 50"),
               ({"title": "t", "items": items(*[f"k{n}" for n in range(51)])}, "1 to 50"),
               ({"title": "t", "items": [{"lede": ""}]}, "lede is required"),
               ({"title": "t", "items": ["x"]}, "item 1 must be an object"),
               ({"title": "t", "items": [{"lede": "x", "bogus": 1}]}, "does not take"),
               ({"title": "t", "items": items("a", "a")}, "duplicate item key 'a'"),
               ({"title": "t", "items": [{"lede": "x", "key": "has space"}]}, "key must be"),
               ({"title": "t", "items": [{"lede": "x" * 201}]}, "lede is over 200"),
               ({"title": "t", "items": [{"lede": "x", "link": "javascript:alert(1)"}]}, "http or https"),
               ({"title": "t", "items": [{"lede": "x", "link": "data:text/html,hi"}]}, "http or https"),
               ({"title": "t", "items": [{"lede": "x", "link": "https://"}]}, "http or https"),
               ({"title": "t", "items": [{"lede": "x", "link": "https://a.com/x y"}]}, "http or https"),
               ({"title": "t", "items": [{"lede": "x", "link": "ftp://a.com/x"}]}, "http or https")]
        for args, why in bad:
            with self.subTest(why=why, args=str(args)[:50]):
                out = self.tool({"op": "publish", **args})
                self.assertIsInstance(out, str)
                self.assertIn(why, out)
        self.assertEqual(self.store.bucket(("event", "list")), ())

    def test_a_good_link_and_label_come_through(self):
        out = self.tool({"op": "publish", "title": "t", "items": [
            {"lede": "x", "link": "https://a.com/j?id=1", "link_label": "Apply"}]})
        (item,) = lists.rows(lists.events_of(self.store), ARC)[0]["items"]
        self.assertEqual(item["links"], [{"label": "Apply", "url": "https://a.com/j?id=1"}])    # the shorthand, as one link
        self.assertNotIn("link", item)
        self.assertEqual(out["action"], "publish")

    def links_of(self, links, **item):
        out = self.tool({"op": "publish", "title": "t", "items": [{"lede": "x", **item, "links": links}]})
        return out if isinstance(out, str) else lists.rows(lists.events_of(self.store), ARC)[0]["items"][0]["links"]

    def test_one_item_mixes_a_web_link_a_folder_and_a_document_in_order(self):
        local = "C:/Users/someone/Jobs" if os.name == "nt" else "/Users/someone/Jobs"
        mixed = [{"label": "Apply", "url": "https://a.com/j"},
                 {"label": "Folder", "url": local.replace("/", "\\") if os.name == "nt" else local},
                 {"label": "Cover letter", "url": local + "/Cover Letter.pdf"}]
        self.assertEqual(self.links_of(mixed), mixed)                           # a path with a space is fine in a button

    def test_a_file_url_is_kept_as_the_drive_path_and_nothing_must_exist(self):
        url, want = (("file:///C:/Users/someone/Not%20Yet/resume.pdf", "C:/Users/someone/Not Yet/resume.pdf") if os.name == "nt"
                     else ("file:///Users/someone/Not%20Yet/resume.pdf", "/Users/someone/Not Yet/resume.pdf"))
        got = self.links_of([{"label": "R", "url": url}])
        self.assertEqual(got, [{"label": "R", "url": want}])

    def test_local_targets_the_open_route_would_refuse_are_refused_at_publish_by_name(self):
        from room import config
        home = "C:/Users/someone" if os.name == "nt" else "/Users/someone"
        bad = [("\\\\host\\share\\a.pdf", "drive path"), ("relative\\a.pdf", "http or https address or a local drive"),
               (f"{home}/keys/id_rsa", "credential"), (f"{home}/work/.env", "credential"),
               (str(config.ROOM_HOME / "state" / "room.token"), "room secret"),
               ("file://host/share/a.pdf", "local drive path"), ("file:///C:/a.pdf?x=1", "local drive path")]
        if os.name == "nt":     # an alternate data stream is a Windows path form
            bad.insert(2, ("C:\\a.pdf:stream", "alternate data stream"))
        for url, why in bad:
            with self.subTest(url=url):
                out = self.links_of([{"label": "x", "url": url}])
                self.assertIsInstance(out, str)
                self.assertIn(why, out)
        self.assertEqual(self.store.bucket(("event", "list")), ())

    def test_link_shapes_are_refused_by_name(self):
        for links, why in (([{"url": "https://a.com"}] * 7, "at most 6"), ([{"label": "x"}], "url is required"),
                           ([{"label": "x" * 31, "url": "https://a.com"}], "label is over 30"),
                           ([{"label": "x", "url": "https://a.com", "bogus": 1}], "label and url"), (["https://a.com"], "label and url"),
                           ("https://a.com", "list of at most 6")):
            with self.subTest(why=why):
                self.assertIn(why, self.links_of(links))
        both = self.tool({"op": "publish", "title": "t", "items": [{"lede": "x", "link": "https://a.com", "links": []}]})
        self.assertIn("not both", both)

    def test_a_list_published_before_links_still_reads_with_its_one_button(self):
        old = {"event": "list", "op": "publish", "id": "Lold00001", "chair": "c1", "title": "Old", "items": [
            {"key": "a", "lede": "A", "description": "", "link": "https://a.com/1", "link_label": "Apply"},
            {"key": "b", "lede": "B", "description": "", "link": "", "link_label": ""}]}
        ev = db.record(self.log, self.store, frm="c1", to=["room"], kind="system", arc=ARC, body="old list", meta=old)
        self.assertTrue(ev["id"])
        a, b = lists.rows(lists.events_of(self.store), ARC)[0]["items"]
        self.assertEqual((a["links"], b["links"]), ([{"label": "Apply", "url": "https://a.com/1"}], []))
        self.assertEqual(self.tool({"op": "show"})["lists"][0]["items"][0]["links"], a["links"])

    # ---- ownership -------------------------------------------------------------------------------------------------
    def test_only_the_publisher_or_the_arcs_oc_changes_a_list(self):
        lid = self.publish("a")["id"]
        self.assertIn("only that chair or the arc's OC", self.publish("a", chair="c2", id=lid))
        self.assertIn("only that chair", self.tool({"op": "close", "id": lid}, "c2"))
        self.assertIn("not an open list", self.publish("a", chair="x1", id=lid))          # another arc: it isn't theirs to see
        self.assertEqual(self.publish("a", chair="o1", id=lid)["id"], lid)                # OC may replace it
        self.assertEqual(self.tool({"op": "show"})["lists"][0]["by"], "c1")               # the publisher stays the owner
        self.assertEqual(self.publish("a", chair="c1", id=lid)["id"], lid)

    def test_close_needs_an_open_list_and_a_closed_one_cannot_be_replaced(self):
        self.assertIn("close needs an id", self.tool({"op": "close"}))
        self.assertIn("not an open list", self.tool({"op": "close", "id": "nope"}))
        lid = self.publish("a")["id"]
        self.assertEqual(self.tool({"op": "close", "id": lid})["action"], "close")
        self.assertEqual(self.tool({"op": "show"})["lists"], [])
        self.assertIn("not an open list", self.publish("a", id=lid))
        self.assertIn("not an open list", self.tool({"op": "show", "id": lid}))

    # ---- keys and marks --------------------------------------------------------------------------------------------
    def test_a_mark_follows_its_key_not_its_position_across_a_reorder(self):
        lid = self.publish("a", "b", "c")["id"]
        self.assertEqual(self.mark(lid, "b", "complete")[0], 200)
        self.publish("b", "a", "c", id=lid)                                # b moves from position 2 to 1
        self.assertEqual(self.states(), {"b": "complete", "a": "open", "c": "open"})
        (row,) = lists.rows(lists.events_of(self.store), ARC)
        self.assertEqual([i["key"] for i in row["items"]], ["b", "a", "c"])

    def test_a_keyless_republish_carries_no_mark_and_a_dropped_key_stays_open_when_added_back(self):
        first = self.tool({"op": "publish", "title": "t", "items": [{"lede": "x"}, {"lede": "y"}]})
        lid, key = first["id"], first["items"][0]
        self.mark(lid, key, "defer")
        again = self.tool({"op": "publish", "id": lid, "title": "t", "items": [{"lede": "x"}, {"lede": "y"}]})
        self.assertNotIn(key, again["items"])                              # a keyless item is a new identity
        self.assertEqual(set(self.states().values()), {"open"})
        self.publish("a", "b", id=lid)
        self.mark(lid, "b", "complete")
        self.publish("a", id=lid)                                          # b dropped: its mark goes with it
        self.publish("a", "b", id=lid)                                     # added back: starts open
        self.assertEqual(self.states(), {"a": "open", "b": "open"})

    def comments(self, arc=ARC):
        return {i["key"]: i["comment"] for r in lists.rows(lists.events_of(self.store), arc) for i in r["items"]}

    def comment(self, lid, key, text, state="open"):
        return self.http("/api/lists/mark", {"arc": ARC, "id": lid, "item_key": key, "state": state, "comment": text})

    def test_a_comment_follows_its_key_across_a_reorder_and_drops_with_it(self):
        lid = self.publish("a", "b", "c")["id"]
        status, out = self.comment(lid, "b", "  applied Tuesday  ", "defer")
        self.assertEqual((status, out["comment"]), (200, "applied Tuesday"))
        self.publish("b", "a", "c", id=lid)                                # b moves from position 2 to 1
        self.assertEqual(self.comments(), {"b": "applied Tuesday", "a": "", "c": ""})
        self.publish("a", "c", id=lid)                                     # b dropped: its comment goes with it
        self.publish("a", "b", "c", id=lid)                                # added back: empty
        self.assertEqual(self.comments(), {"a": "", "b": "", "c": ""})
        keyless = self.tool({"op": "publish", "id": lid, "title": "t", "items": [{"lede": "x"}]})
        self.assertEqual(set(self.comments().values()), {""})               # a keyless item is a new identity
        self.assertEqual(len(keyless["items"]), 1)

    def test_a_comment_is_set_cleared_or_kept_and_the_echo_is_the_effective_one(self):
        lid = self.publish("a")["id"]
        self.assertEqual(self.comment(lid, "a", "first")[1]["comment"], "first")
        status, out = self.mark(lid, "a", "complete")                       # no `comment` key: keep, and the echo says so
        self.assertEqual((status, out["comment"], self.comments()), (200, "first", {"a": "first"}))
        self.assertEqual(self.comment(lid, "a", "")[1]["comment"], "")     # "" clears it
        self.assertEqual(self.comments(), {"a": ""})

    def test_a_bad_comment_is_refused_and_writes_nothing(self):
        lid = self.publish("a")["id"]
        before = len(self.log.since(0))
        for text, why in (("x" * 2001, "over 2000"), (7, "must be a string"), (["x"], "must be a string")):
            with self.subTest(why=why):
                status, out = self.comment(lid, "a", text)
                self.assertEqual(status, 400)
                self.assertIn(why, out["detail"])
        self.assertEqual(self.comment(lid, "a", "y" * 2000)[0], 200)        # the cap itself is allowed
        self.assertEqual(len(self.log.since(0)), before + 1)

    def test_a_marked_comment_wakes_nobody_until_the_list_is_done(self):
        lid = self.publish("a", "b")["id"]
        self.comment(lid, "a", "half done", "complete")
        self.assertEqual(self.store.bucket(("mail",)), ())                  # a comment rides a system line
        self.assertEqual(self.tool({"op": "show"})["lists"][0]["items"][0]["comment"], "half done")

    def test_list_done_is_one_mail_to_the_publisher_and_oc_when_every_item_is_marked(self):
        lid = self.publish("a", "b")["id"]
        self.comment(lid, "a", "applied", "complete")
        status, out = self.mark(lid, "a", "complete")
        self.assertNotIn("done", out)                                       # one item is still open
        status, out = self.comment(lid, "b", "not for me", "defer")
        (done,) = self.store.bucket(("event", "list_done"))
        self.assertEqual(out["done"], done["id"])
        self.assertEqual((done["from"], done["kind"], done["to"]), ("room", "say", ["c1", "o1"]))
        self.assertEqual(self.store.bucket(("mail",)), (done,))             # it is mail: the one delivery, a wake each
        self.assertEqual(done["meta"]["items"], [{"key": "a", "lede": "Job a", "state": "complete", "comment": "applied"},
                                                 {"key": "b", "lede": "Job b", "state": "defer", "comment": "not for me"}])
        self.assertEqual((done["meta"]["title"], done["meta"]["publisher"]), ("Jobs", "c1"))
        self.assertIn("1 complete, 1 deferred", done["body"])
        self.assertIn("· defer · Job b — not for me", done["body"])
        self.mark(lid, "b", "defer")                                        # a re-mark of a finished list is no transition
        self.assertEqual(len(self.store.bucket(("event", "list_done"))), 1)

    def test_list_done_fires_again_after_an_unmark_and_a_re_complete(self):
        lid = self.publish("a")["id"]
        self.mark(lid, "a", "complete")
        self.mark(lid, "a", "open")
        self.assertEqual(len(self.store.bucket(("event", "list_done"))), 1)
        self.mark(lid, "a", "defer")
        self.assertEqual(len(self.store.bucket(("event", "list_done"))), 2)

    def test_list_done_goes_once_when_the_publisher_is_the_oc_and_replay_does_not_refire_it(self):
        lid = self.publish("a", chair="o1")["id"]
        self.mark(lid, "a", "complete")
        (done,) = self.store.bucket(("event", "list_done"))
        self.assertEqual(done["to"], ["o1"])
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(len(fresh.bucket(("event", "list_done"))), 1)
        self.assertEqual(self.states(), {"a": "complete"})

    def test_the_last_mark_wins_and_open_reverts_it(self):
        lid = self.publish("a")["id"]
        for state in ("complete", "defer", "open"):
            self.assertEqual(self.mark(lid, "a", state)[1]["state"], state)
            self.assertEqual(self.states(), {"a": state})

    def marked_at(self, arc=ARC):
        return {i["key"]: i.get("marked_at") for r in lists.rows(lists.events_of(self.store), arc) for i in r["items"]}

    def test_a_ruled_item_carries_the_mark_events_own_ts_and_the_echo_says_so(self):
        lid = self.publish("a", "b")["id"]
        status, out = self.mark(lid, "a", "complete")
        self.assertEqual((status, out["marked_at"]), (200, self.store.events[out["event"]]["ts"]))
        self.assertEqual(self.marked_at(), {"a": out["marked_at"], "b": None})      # an open item has no time at all
        status, again = self.mark(lid, "a", "defer")                                # a re-mark moves it to the new mark's ts
        self.assertEqual(self.marked_at()["a"], self.store.events[again["event"]]["ts"])

    def test_open_clears_the_time_and_a_dropped_key_loses_it_while_a_kept_key_keeps_it(self):
        lid = self.publish("a", "b", "c")["id"]
        for key in "abc":
            self.mark(lid, key, "dismiss")
        stamped = self.marked_at()
        out = self.mark(lid, "a", "open")[1]
        self.assertEqual(out["marked_at"], "")                                      # the echo clears it for the card
        self.publish("b", "c", id=lid)                                              # a dropped; b and c retained
        self.assertEqual(self.marked_at(), {"b": stamped["b"], "c": stamped["c"]})
        self.publish("a", "b", "c", id=lid)                                         # a added back: starts open, no time
        self.assertEqual(self.marked_at(), {"a": None, "b": stamped["b"], "c": stamped["c"]})

    def test_the_time_survives_replay_and_a_closed_list_takes_none(self):
        lid = self.publish("a")["id"]
        self.mark(lid, "a", "defer")
        before = self.marked_at()
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual({i["key"]: i.get("marked_at") for r in lists.rows(lists.events_of(fresh), ARC) for i in r["items"]}, before)
        self.tool({"op": "close", "id": lid})
        self.assertEqual(self.marked_at(), {})

    def test_dismiss_is_a_ruling_that_counts_and_finishes_a_list(self):
        lid = self.publish("a", "b", "c")["id"]
        self.mark(lid, "a", "complete")
        self.mark(lid, "b", "dismiss")
        (shown,) = self.tool({"op": "show"})["lists"]
        self.assertEqual(shown["counts"], {"complete": 1, "defer": 0, "dismiss": 1, "open": 1})
        self.assertEqual(self.store.bucket(("event", "list_done")), ())             # c is still open
        self.mark(lid, "b", "open")                                                 # the dismiss toggles back like the others
        self.assertEqual(self.states(), {"a": "complete", "b": "open", "c": "open"})
        self.mark(lid, "b", "dismiss")
        status, out = self.comment(lid, "c", "n/a", "dismiss")
        (done,) = self.store.bucket(("event", "list_done"))                         # mixed complete + dismissed delivers once
        self.assertEqual(out["done"], done["id"])
        self.assertIn("1 complete, 0 deferred, 2 dismissed", done["body"])
        self.assertIn("· dismiss · Job c — n/a", done["body"])
        self.mark(lid, "c", "dismiss")
        self.assertEqual(len(self.store.bucket(("event", "list_done"))), 1)

    def test_an_all_dismissed_list_delivers_done_once(self):
        lid = self.publish("a")["id"]
        self.mark(lid, "a", "dismiss")
        self.assertEqual(len(self.store.bucket(("event", "list_done"))), 1)

    def test_a_mark_is_a_record_from_the_room_and_wakes_nobody(self):
        lid = self.publish("a", "b")["id"]                                  # one item still open: not the completion mail
        status, out = self.mark(lid, "a", "complete")
        ev = self.store.events[out["event"]]
        self.assertEqual((status, out["item_key"], ev["kind"], ev["from"], ev["meta"]["event"]),
                         (200, "a", "system", "room", "list_mark"))
        self.assertEqual(self.store.bucket(("mail",)), ())

    def test_mark_refusals_name_the_cause_and_write_nothing(self):
        lid = self.publish("a")["id"]
        before = len(self.log.since(0))
        cases = [({"arc": ARC, "id": lid, "item_key": "a", "state": "done"}, 400, "state must be one of"),
                 ({"arc": ARC, "id": lid, "item_key": "zzz", "state": "complete"}, 404, "has no item 'zzz'"),
                 ({"arc": ARC, "id": "nope", "item_key": "a", "state": "complete"}, 404, "not an open list"),
                 ({"arc": "Other", "id": lid, "item_key": "a", "state": "complete"}, 404, "not an open list"),
                 ({"arc": ARC, "id": lid, "item_key": "a"}, 400, "state must be a non-empty string"),
                 ({"arc": ARC, "id": lid, "item_key": "a", "state": "complete", "extra": 1}, 400, "does not handle"),
                 ({"arc": ARC, "id": lid, "item_key": 3, "state": "complete"}, 400, "item_key must be")]
        for body, code, why in cases:
            with self.subTest(why=why):
                status, out = self.http("/api/lists/mark", body)
                self.assertEqual(status, code)
                self.assertIn(why, out["detail"])
        status, out = self.http("/api/lists/mark", {"arc": ARC, "id": lid, "item_key": "a", "state": "complete"}, origin=False)
        self.assertEqual(status, 403)                                      # strict: an absent Origin is refused
        self.assertEqual(len(self.log.since(0)), before)
        self.tool({"op": "close", "id": lid})
        self.assertEqual(self.mark(lid, "a", "complete")[0], 404)          # a closed list takes no mark

    # ---- reads -----------------------------------------------------------------------------------------------------
    def test_show_and_the_route_carry_keys_states_and_counts(self):
        lid = self.publish("a", "b", "c")["id"]
        self.mark(lid, "a", "complete")
        self.mark(lid, "c", "defer")
        (shown,) = self.tool({"op": "show"})["lists"]
        self.assertEqual([(i["key"], i["state"]) for i in shown["items"]], [("a", "complete"), ("b", "open"), ("c", "defer")])
        self.assertEqual(shown["counts"], {"complete": 1, "defer": 1, "dismiss": 0, "open": 1})
        self.assertEqual(self.tool({"op": "show", "id": lid})["lists"], [shown])
        status, out = self.http("/api/lists?arc=" + ARC)
        self.assertEqual((status, out["arc"], out["lists"]), (200, ARC, [shown]))

    def test_the_route_serves_every_arc_when_none_is_named_and_refuses_unknown_keys(self):
        self.publish("a")
        self.publish("z", chair="x1")
        status, out = self.http("/api/lists")
        self.assertEqual((status, sorted(r["arc"] for r in out["lists"])), (200, ["Other", ARC]))
        self.assertEqual(self.http("/api/lists?arc=Other")[1]["lists"][0]["by"], "x1")
        self.assertEqual(self.http("/api/lists?bogus=1")[0], 400)

    def test_newest_publish_first(self):
        first, second = self.publish("a")["id"], self.publish("b")["id"]
        self.assertEqual([r["id"] for r in lists.rows(lists.events_of(self.store), ARC)], [second, first])

    def test_boot_replay_restores_lists_and_marks(self):
        lid = self.publish("a", "b")["id"]
        self.mark(lid, "b", "complete")
        self.publish("b", "a", id=lid)
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(lists.rows(lists.events_of(fresh), ARC), lists.rows(lists.events_of(self.store), ARC))
        self.assertEqual({i["key"]: i["state"] for i in lists.rows(lists.events_of(fresh), ARC)[0]["items"]},
                         {"a": "open", "b": "complete"})


if __name__ == "__main__":
    unittest.main()
