"""Who each seat is and what it is doing (oc#5, room:1357): role, label, task, last_active_at, hidden, presence,
activity, and a row for each declared relay seat the roster does not list.

    python -m unittest room.tests.test_seats
"""
import json
import os
import pathlib
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from unittest import mock

from room import config, hidden_seats, roomconfig, seats
from room.store import Store as EventStore

ARC = config.ROOM_ARC
CFG = roomconfig.parse('''
[chairs.c1]
vendor = "claude"
walk = false

[chairs.x1]
vendor = "codex"
walk = false

[chairs.oc]
vendor = "claude"
roles = ["OC"]

[chairs.cc1]
vendor = "claude"
roles = ["ENG", "DESK"]

[chairs.cc2]
vendor = "claude"
roles = ["ENG"]

[chairs.cxc]
vendor = "codex"
roles = ["REV"]
''')
NOW = datetime(2026, 9, 24, 2, 0, tzinfo=timezone.utc).timestamp()
DECLS = {"cxv": {"seat": "CX", "what_for": "cockpit page"}, "cxc": {"seat": "CX", "what_for": "review"},
         "cc3": {"seat": "CC", "what_for": "frame probe"}}


def at(minutes_ago):
    return datetime.fromtimestamp(NOW - minutes_ago * 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, events):
        self.lock = threading.Lock()
        self.events = {f"e{i}": dict(e, seq=i) for i, e in enumerate(events)}


def say(frm, subject, minutes_ago, relay=False, kind="say"):
    return {"from": frm, "ts": at(minutes_ago), "kind": kind, "subject": subject,
            "source": {"type": "relay_file" if relay else "room"}}


def board(frm, op, key, minutes_ago, lede=None):
    return {"from": frm, "ts": at(minutes_ago), "kind": "system", "subject": f"board {op} {key}", "source": {"type": "room"},
            "meta": {"event": "board", "op": op, "key": key, "item": {"lede": lede} if lede else {}}}


def room_row(chair, state="idle", vendor="claude"):
    return {"origin": "room", "chair": chair, "vendor": vendor, "state": state, "session_id": "s-" + chair if state != "vacant"
            else None}


def run(rows, events, decls=DECLS):
    return {r["chair"]: r for r in seats.annotate(rows, Store(events), CFG, decls, NOW)}


class Fields(unittest.TestCase):
    def test_role_and_label_come_from_room_toml(self):
        out = run([room_row("cc1"), room_row("oc"), room_row("cc2"), room_row("c1"), room_row("cxc", "vacant", "codex")], [])
        self.assertEqual((out["cc1"]["role"], out["cc1"]["label"]), ("ENG", "Engineer + Desk"))
        self.assertEqual((out["oc"]["role"], out["oc"]["label"]), ("OC", "Orchestrator"))
        self.assertEqual((out["cc2"]["role"], out["cc2"]["label"]), ("ENG", "Engineer"))
        self.assertEqual((out["c1"]["role"], out["c1"]["label"]), (None, "Test chair"))
        self.assertEqual(out["cxc"]["label"], "Reviewer")

    LABELED = roomconfig.parse('''
[chairs.oc]
vendor = "claude"
roles = ["OC"]

[chairs.eng_cc1]
vendor = "claude"
roles = ["ENG", "DESK"]

[chairs.rev_cx]
vendor = "codex"
roles = ["REV"]

[chairs.c1]
vendor = "claude"
walk = false
''')

    def test_every_row_carries_the_label_its_id_spells_and_every_held_role(self):
        rows = [room_row("eng_cc1"), room_row("oc"), room_row("rev_cx", "idle", "codex"), room_row("c1"), room_row("cc2")]
        out = {r["chair"]: r for r in seats.annotate(rows, Store([say("cxv", "cockpit", 3, relay=True)]), self.LABELED, DECLS, NOW)}
        self.assertEqual((out["eng_cc1"]["seat_label"], out["eng_cc1"]["seat_roles"]), ("ENG_cc1", ["ENG", "DESK"]))
        self.assertEqual((out["oc"]["seat_label"], out["rev_cx"]["seat_label"]), ("OC_cc", "REV_cx"))
        self.assertEqual((out["c1"]["seat_label"], out["cc2"]["seat_label"], out["cxv"]["seat_label"]), (None, None, None))

    def test_a_label_is_the_ids_whether_or_not_the_seat_is_live(self):
        out = seats.annotate([room_row("eng_cc1", "vacant")], Store([]), self.LABELED, DECLS, NOW)
        self.assertEqual(out[0]["seat_label"], "ENG_cc1")

    def test_the_task_is_the_newest_open_claim(self):
        ev = [board("oc", "add", "oc#5", 30, "the room readable to the owner"), board("oc", "add", "oc#6", 29, "the tiles"),
              board("cc2", "claim", "oc#5", 20), say("cc2", "plan for oc#5", 10)]
        t = run([room_row("cc2")], ev)["cc2"]["task"]
        self.assertEqual(t, {"text": "the room readable to the owner", "source": "board", "key": "oc#5", "at": at(20)})

    def test_a_claim_moved_out_of_tobuild_falls_back_to_the_newest_message(self):
        ev = [board("oc", "add", "oc#5", 30, "the room readable to the owner"), board("cc2", "claim", "oc#5", 20),
              say("cc2", "older", 15), board("cc1", "done", "oc#5", 12), say("cc2", "RT: the build is green", 5)]
        t = run([room_row("cc2")], ev)["cc2"]["task"]
        self.assertEqual(t, {"text": "RT: the build is green", "source": "say", "key": None, "at": at(5)})

    def test_of_two_open_claims_the_newer_is_the_task(self):
        ev = [board("oc", "add", "a#1", 40, "first"), board("oc", "add", "a#2", 39, "second"),
              board("cc2", "claim", "a#1", 30), board("cc2", "claim", "a#2", 20)]
        self.assertEqual(run([room_row("cc2")], ev)["cc2"]["task"]["key"], "a#2")

    def test_an_older_open_claim_still_counts_when_the_newer_one_closed(self):
        ev = [board("oc", "add", "a#1", 40, "first"), board("oc", "add", "a#2", 39, "second"),
              board("cc2", "claim", "a#1", 30), board("cc2", "claim", "a#2", 20), board("cc2", "done", "a#2", 10)]
        self.assertEqual(run([room_row("cc2")], ev)["cc2"]["task"]["key"], "a#1")

    def test_an_item_claimed_again_by_another_chair_is_no_longer_the_first_claimants_task(self):
        ev = [board("oc", "add", "a#1", 40, "first"), board("cc2", "claim", "a#1", 30), board("cc3", "claim", "a#1", 20)]
        out = run([room_row("cc2"), room_row("cc3")], ev)
        self.assertEqual((out["cc2"]["task"], out["cc3"]["task"]["key"]), (None, "a#1"))

    def test_a_system_row_is_never_the_task_and_a_long_subject_is_cut(self):
        ev = [{"from": "cc2", "ts": at(3), "kind": "system", "subject": "cc2 is gone", "source": {"type": "room"}},
              say("cc2", "x " * 200, 4)]
        t = run([room_row("cc2")], ev)["cc2"]["task"]
        self.assertEqual(t["source"], "say")
        self.assertLessEqual(len(t["text"]), seats.TASK_CHARS)
        self.assertTrue(t["text"].endswith("…"))

    def test_no_events_means_no_task_and_no_activity_time(self):
        r = run([room_row("cc2")], [])["cc2"]
        self.assertEqual((r["task"], r["last_active_at"]), (None, None))

    def test_last_active_is_the_newest_event_of_any_kind(self):
        ev = [say("cc2", "a", 30), board("cc2", "claim", "x#1", 2)]
        self.assertEqual(run([room_row("cc2")], ev)["cc2"]["last_active_at"], at(2))

    def test_test_chairs_are_hidden_and_nothing_else_is(self):
        out = run([room_row("c1"), room_row("x1", "vacant", "codex"), room_row("cc2")], [])
        self.assertEqual((out["c1"]["hidden"], out["x1"]["hidden"], out["cc2"]["hidden"]), (True, True, False))
        self.assertEqual(out["c1"]["hidden_why"], "a test chair")

    def test_every_input_field_is_kept(self):
        r = run([dict(room_row("cc2"), can=["spawn"], pid=7)], [])["cc2"]
        self.assertEqual((r["can"], r["pid"], r["state"]), (["spawn"], 7, "idle"))


class Presence(unittest.TestCase):
    def test_seated_vacant_and_relay(self):
        out = run([room_row("cc2", "busy"), room_row("oc", "vacant"), room_row("cxc", "vacant", "codex")],
                  [say("cxc", "review: NO-PASS", 3, relay=True)])
        self.assertEqual({c: (r["presence"], r["activity"]) for c, r in out.items()},
                         {"cc2": ("room", "busy"), "oc": ("vacant", "vacant"), "cxc": ("relay", "active")})
        # cxc works on the relay: its relay row is the one drawn, and its empty room chair (still `can` spawn) hides behind it
        rows = seats.annotate([room_row("cxc", "vacant", "codex")], Store([say("cxc", "review: NO-PASS", 3, relay=True)]),
                              CFG, DECLS, NOW)
        self.assertEqual([(r["origin"], r["state"], r["hidden"]) for r in rows],
                         [("room", "vacant", True), ("relay", "active", False)])

    def test_a_relay_seat_goes_idle_after_ten_minutes(self):
        out = run([room_row("cxc", "vacant", "codex")], [say("cxc", "review", 11, relay=True)])
        self.assertEqual((out["cxc"]["presence"], out["cxc"]["activity"]), ("relay", "idle"))

    def test_a_declared_relay_sender_without_a_row_gets_one(self):
        out = run([room_row("cc2")], [say("cxv", "tiles: field names agreed", 4, relay=True)])
        r = out["cxv"]
        self.assertEqual((r["origin"], r["vendor"], r["label"], r["presence"], r["activity"], r["hidden"]),
                         ("relay", "codex", "Codex seat", "relay", "active", False))
        self.assertEqual((r["task"]["text"], r["what_for"], r["can"]), ("tiles: field names agreed", "cockpit page", []))
        self.assertEqual(r["state"], "active")
        self.assertEqual(run([], [say("cxv", "x", 11, relay=True)])["cxv"]["state"], "idle")

    def test_an_undeclared_sender_or_the_owner_is_not_a_seat(self):
        out = run([], [say("oc_out", "STOP", 2, relay=True), say("jake", "go", 2, relay=True)], decls={"jake": {"seat": "J"}})
        self.assertEqual(out, {})

    def test_a_relay_seat_ages_out_after_a_day(self):
        self.assertNotIn("cxv", run([], [say("cxv", "old", 24 * 60 + 1, relay=True)]))
        self.assertIn("cxv", run([], [say("cxv", "recent", 24 * 60 - 1, relay=True)]))

    def test_room_mail_alone_does_not_make_a_relay_seat(self):
        self.assertNotIn("cxv", run([], [say("cxv", "via the room", 2)]))

    def test_a_vacant_room_row_hides_behind_its_seats_own_relay_row(self):
        relay_oc = {"origin": None, "chair": "oc", "vendor": "claude", "state": "busy", "session_id": "vs-1", "arc": ARC}
        rows = seats.annotate([room_row("oc", "vacant"), relay_oc], Store([say("oc", "GO", 1, relay=True)]), CFG, DECLS, NOW)
        room, relay = rows
        self.assertEqual((room["hidden"], relay["hidden"]), (True, False))
        self.assertEqual((relay["presence"], relay["activity"], relay["role"]), ("relay", "busy", "OC"))

    def test_a_seated_room_chair_is_never_hidden_for_its_relay_twin(self):
        relay_twin = {"origin": None, "chair": "cc2", "vendor": "claude", "state": "idle", "session_id": "vs-2", "arc": ARC}
        room = seats.annotate([room_row("cc2", "busy"), relay_twin], Store([]), CFG, DECLS, NOW)[0]
        self.assertFalse(room["hidden"])

    def test_a_room_chairs_mirrored_mail_is_not_relay_traffic(self):
        # room:1576: cxv2, a detached room chair, read `relay` because the bridge's copy of its own say came back in.
        mine = dict(say("cc2", "to cxw", 2), meta={"relay_files": ["from_cc2_to_cxw_4.md"]})
        mirror = dict(say("cc2", "to cxw", 2, relay=True), source={"type": "relay_file",
                                                                  "path": os.path.join(os.sep, "relay", "A", "inbox", "from_cc2_to_cxw_4.md")})
        r = run([room_row("cc2", "detached")], [mine, mirror])["cc2"]
        self.assertEqual((r["presence"], r["activity"]), ("vacant", "detached"))
        # positive control: a relay file the room did not write still counts
        other = dict(say("cc2", "by hand", 2, relay=True), source={"type": "relay_file",
                                                                  "path": os.path.join(os.sep, "relay", "A", "inbox", "from_cc2_to_cxw_5.md")})
        self.assertEqual(run([room_row("cc2", "detached")], [mine, mirror, other])["cc2"]["presence"], "relay")


class Arcs(unittest.TestCase):
    """room:1576: other arcs' seats appeared as tiles, and cc3 twice (once per arc)."""

    def agent(self, chair, arc, sid):
        return {"origin": None, "chair": chair, "vendor": "claude", "status": "idle", "session_id": sid, "arc": arc}

    def test_a_session_on_another_arc_or_none_is_hidden_and_this_arcs_is_not(self):
        rows = seats.annotate([self.agent("cc3", ARC, "a"), self.agent("cc3", "Spare_Arc", "b"),
                               self.agent("qc", "COBALT_fluxengine", "c"), self.agent("cc6.g1", None, "d")],
                              Store([]), CFG, DECLS, NOW)
        self.assertEqual([(r["chair"], r["hidden"], r["hidden_why"]) for r in rows],
                         [("cc3", False, None), ("cc3", True, "another arc (Spare_Arc)"),
                          ("qc", True, "another arc (COBALT_fluxengine)"),
                          ("cc6.g1", True, "not declared on this arc, and quiet 30 min")])

    def test_another_arcs_relay_mail_makes_no_seat_and_no_activity(self):
        ev = [dict(say("cxv", "elsewhere", 2, relay=True), arc="COBALT_fluxengine")]
        self.assertNotIn("cxv", run([], ev))
        self.assertIsNone(run([room_row("cc2")], [dict(say("cc2", "elsewhere", 2), arc="COBALT_fluxengine")])["cc2"]["last_active_at"])

    def test_an_undeclared_session_is_shown_while_it_writes_and_hidden_once_quiet(self):
        live = dict(self.agent("ocr", None, "e"), last_event_age_s=60)
        quiet = dict(self.agent("ocr2", None, "f"), last_event_age_s=31 * 60)
        rows = seats.annotate([live, quiet], Store([]), CFG, DECLS, NOW)
        self.assertEqual([r["hidden"] for r in rows], [False, True])

    def test_a_relay_seat_declared_with_no_arc_hides_only_once_quiet(self):
        decls = {"cxwr": {"seat": "CX", "on_arc": False}, "cxv": {"seat": "CX", "on_arc": True}}
        old = run([], [say("cxwr", "walk report", 31, relay=True), say("cxv", "tiles", 31, relay=True)], decls)
        self.assertEqual((old["cxwr"]["hidden"], old["cxwr"]["hidden_why"]), (True, "not declared on this arc, and quiet 30 min"))
        self.assertFalse(old["cxv"]["hidden"])                               # declared on this arc: shown however quiet
        self.assertFalse(run([], [say("cxwr", "walk report", 5, relay=True)], decls)["cxwr"]["hidden"])

    def test_a_removed_relay_participant_is_hidden_and_fresh_mail_does_not_revive_it(self):
        """oc#222: hidden by name whatever its origin; its mail still counts as activity, and restoring shows it again."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        saved = hidden_seats.PATH
        hidden_seats.PATH = pathlib.Path(tmp.name) / "hidden_seats.json"
        self.addCleanup(setattr, hidden_seats, "PATH", saved)
        ev, decls = [say("cxv", "tiles", 1, relay=True)], {"cxv": {"seat": "CX", "on_arc": True}}
        self.assertEqual((run([], ev, decls)["cxv"]["hidden"], run([], ev, decls)["cxv"]["removed"]), (False, False))
        hidden_seats.set_hidden("cxv", True)
        row = run([], ev, decls)["cxv"]
        self.assertEqual((row["origin"], row["hidden"], row["removed"], row["hidden_why"]),
                         ("relay", True, True, "removed from the roster by OC"))
        agent = seats.annotate([self.agent("cxv", ARC, "a")], Store([]), CFG, DECLS, NOW)[0]
        self.assertEqual((agent["hidden"], agent["removed"]), (True, True))
        hidden_seats.set_hidden("cxv", False)
        self.assertFalse(run([], ev, decls)["cxv"]["hidden"])

    def test_a_vacant_room_row_is_not_hidden_behind_a_hidden_twin(self):
        rows = seats.annotate([room_row("oc", "vacant"), self.agent("oc", "COBALT_fluxengine", "x")], Store([]), CFG, DECLS, NOW)
        self.assertEqual([r["hidden"] for r in rows], [False, True])


class Retired(unittest.TestCase):
    """oc _780: the owner's pane hid the live QC chair and the orchestrator as "a test chair". walk = false is a TEST chair
    only with no roles; a retired seat keeps its roles and shows while it is live. The four rows oc measured at 08:09."""

    LIVE = roomconfig.parse('''
[chairs.c1]
vendor = "claude"
walk = false

[chairs.oc]
vendor = "claude"
roles = ["OC"]
walk = false

[chairs.occ]
vendor = "claude"
roles = ["QC"]
walk = false

[chairs.cxw]
vendor = "codex"
roles = ["REV"]
''')

    def annotate(self, rows, events=()):
        decls = {"cxw": {"seat": "CX", "what_for": "walks the screen", "on_arc": True}}
        return seats.annotate(rows, Store(list(events)), self.LIVE, decls, NOW)

    def test_the_live_qc_room_chair_shows(self):
        row = self.annotate([dict(room_row("occ", "idle"), pid=56552)])[0]
        self.assertEqual((row["hidden"], row["hidden_why"], row["label"]), (False, None, "QC Auditor"))

    def test_the_live_orchestrator_on_the_relay_shows_and_its_empty_room_chair_says_ended(self):
        live_oc = {"origin": None, "chair": "oc", "vendor": "claude", "status": "busy", "session_id": "2cd2a66a", "arc": ARC,
                   "last_event_age_s": 5}
        room_oc, relay = self.annotate([room_row("oc", "vacant"), live_oc])
        self.assertEqual((relay["hidden"], relay["role"]), (False, "OC"))
        self.assertEqual((room_oc["hidden"], room_oc["hidden_why"]), (True, "ended: a retired seat with no one in its room chair"))

    def test_a_quiet_predecessor_is_hidden_for_what_it_is_not_as_a_test_chair(self):
        old_oc = {"origin": None, "chair": "oc", "vendor": "claude", "status": "idle", "session_id": "c35f2672",
                  "last_event_age_s": 3 * 3600}
        row = self.annotate([old_oc])[0]
        self.assertEqual((row["hidden"], row["hidden_why"]), (True, "not declared on this arc, and quiet 30 min"))

    def test_a_relay_seat_that_never_took_its_room_chair_shows_as_its_relay_row(self):
        rows = self.annotate([room_row("cxw", "detached", "codex")], [say("cxw", "walk: PASS", 3, relay=True)])
        room, relay = rows
        self.assertEqual((room["hidden"], room["hidden_why"]), (True, "working on the relay: its relay row is shown"))
        self.assertEqual((relay["origin"], relay["chair"], relay["hidden"], relay["activity"]), ("relay", "cxw", False, "active"))

    def test_a_test_chair_is_still_hidden(self):
        self.assertEqual(self.annotate([room_row("c1", "idle")])[0]["hidden_why"], "a test chair")


class Declarations(unittest.TestCase):
    def test_an_unreadable_store_shows_no_relay_seat(self):
        self.assertEqual(seats.declared(r"C:\no\such\anchor_sessions.json"), {})

    def test_only_this_arcs_declarations_count(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "anchor_sessions.json"
            decl = lambda inst, arc, utc: {"decl": {"instance": inst, "seat": "CC", "arc": arc, "declared_utc": utc,
                                                    "harness_id": f"h-{inst}-{arc}-{utc}"}}
            p.write_text(json.dumps({"s1": decl("cc3", ARC, "2026-09-24T01"), "s2": decl("cc3", "Spare_Arc", "2026-09-24T02"),
                                     "s3": decl("qc", "COBALT_fluxengine", "2026-09-24T01"),
                                     "s4": decl("cc3", None, "2026-09-24T03"), "s5": decl("cxwr", None, "2026-09-23T15")}),
                         encoding="utf-8")
            out = seats.declared(str(p), ARC)
        self.assertEqual(set(out), {"cc3", "cxwr"})
        # this arc's declaration wins, though another arc's and an arc-less one are newer
        self.assertEqual((out["cc3"]["declared_utc"], out["cc3"]["on_arc"]), ("2026-09-24T01", True))
        self.assertFalse(out["cxwr"]["on_arc"])

    def test_the_roster_parser_is_the_one_parser(self):
        """occ G4: seats reads the declarations through roster.load_declarations, so the two cannot disagree. A record
        with no harness_id is not a declaration to either of them."""
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "anchor_sessions.json"
            p.write_text(json.dumps({"s1": {"decl": {"instance": "cxv", "seat": "CX", "arc": ARC, "harness_id": "h1",
                                                     "what_for": "cockpit page", "declared_utc": "2026-09-24T01"}},
                                     "s2": {"decl": {"instance": "ghost", "seat": "CC", "arc": ARC}}}), encoding="utf-8")
            self.assertEqual(seats.declared(str(p), ARC),
                             {"cxv": {"seat": "CX", "what_for": "cockpit page", "declared_utc": "2026-09-24T01",
                                      "on_arc": True}})


class Tasks(unittest.TestCase):
    """oc room:1582: a stale message is not a task; a relay seat's own open board item is."""

    def test_a_message_older_than_30_min_is_no_task(self):
        self.assertIsNone(run([room_row("cc2")], [say("cc2", "STOP", 31)])["cc2"]["task"])
        self.assertEqual(run([room_row("cc2")], [say("cc2", "STOP", 29)])["cc2"]["task"]["text"], "STOP")

    def test_a_stale_message_still_counts_as_activity(self):
        self.assertEqual(run([room_row("cc2")], [say("cc2", "STOP", 31)])["cc2"]["last_active_at"], at(31))

    def test_a_relay_seats_own_open_item_is_its_task_over_a_newer_message(self):
        own = board("cxv", "add", "hid#3", 20, "role tiles")
        own["meta"]["owner"] = "cxv"
        t = run([], [own, say("cxv", "chatter", 2, relay=True)])["cxv"]["task"]
        self.assertEqual((t["source"], t["key"], t["text"]), ("board", "hid#3", "role tiles"))

    def test_of_an_owned_item_and_a_claim_the_newer_is_the_task(self):
        own = board("cxv", "add", "hid#3", 20, "role tiles")
        own["meta"]["owner"] = "cxv"
        ev = [board("oc", "add", "oc#9", 30, "frame"), own, board("cxv", "claim", "oc#9", 10), say("cxv", "x", 2, relay=True)]
        self.assertEqual(run([], ev)["cxv"]["task"]["key"], "oc#9")

    def test_an_owned_item_that_is_done_is_no_task(self):
        own = board("cxv", "add", "hid#3", 20, "role tiles")
        own["meta"]["owner"] = "cxv"
        ev = [own, board("cxv", "done", "hid#3", 10), say("cxv", "x", 2, relay=True)]
        self.assertEqual(run([], ev)["cxv"]["task"]["source"], "say")


class Labels(unittest.TestCase):
    """roomconfig.id_label (oc#200): a seat's label is its id, `<role>_<cc|cx>[n]` with the role uppercased. The shared table
    room/tests/seat_labels.json pins it, and web/panels/seat-label.mjs, from the other side."""
    TABLE = json.loads((pathlib.Path(__file__).parent / "seat_labels.json").read_text(encoding="utf-8"))

    def test_every_row_of_the_shared_table(self):
        for row in self.TABLE:
            cfg = roomconfig.RoomConfig(chairs={row["chair"]: roomconfig.parse_chair(row["chair"],
                  {"vendor": row["vendor"]})}) if "stem" in row else roomconfig.RoomConfig()
            self.assertEqual(roomconfig.id_label(row["chair"], cfg), row["label"], row["why"])

    def test_a_non_string_id_has_no_label(self):
        self.assertIsNone(roomconfig.id_label(None))
        self.assertIsNone(roomconfig.id_label(7))

    def test_a_label_names_its_chair_and_an_old_id_names_only_itself(self):
        cfg = roomconfig.RoomConfig(chairs={n: roomconfig.parse_chair(n, {"vendor": "claude", "roles": ["ENG"]})
                                            for n in ("eng_cc1", "cc5")})
        was = roomconfig.freeze(cfg)
        self.addCleanup(roomconfig.freeze, was)
        self.assertEqual([roomconfig.resolve_address(a) for a in ("ENG_cc1", "eng_cc1", "cc5", "ENG_cc5", "jake", "@ENG")],
                         ["eng_cc1", "eng_cc1", "cc5", "ENG_cc5", "jake", "@ENG"])
        self.assertEqual((roomconfig.address_names("eng_cc1"), roomconfig.address_names("cc5"),
                          roomconfig.address_names("nobody")),
                         (frozenset({"ENG_cc1", "eng_cc1@" + config.ROOM_TAG, "ENG_cc1@" + config.ROOM_TAG}),
                          frozenset({"cc5@" + config.ROOM_TAG}), frozenset()))
        self.assertEqual((roomconfig.labels_of("eng_cc1"), roomconfig.labels_of("cc5")), (("ENG_cc1",), ()))


class FoldCache(unittest.TestCase):
    def add(self, store, eid, event):
        store.upsert_event(dict(event, id=eid, arc=ARC))

    def equal_to_full(self, store):
        self.assertEqual(seats._fold_cached(store, ARC), seats._fold(tuple(store.events.values()), ARC))

    def test_chronological_appends_and_board_changes_match_full_fold(self):
        store = EventStore()
        self.add(store, "one", say("cc2", "start", 40))
        self.equal_to_full(store)
        with mock.patch.object(seats, "_fold_state", wraps=seats._fold_state) as full:
            self.equal_to_full(store)
            self.assertEqual(full.call_count, 1)  # only equal_to_full's reference computation
            self.add(store, "two", say("cc2", "later", 30))
            self.equal_to_full(store)
            self.assertEqual(full.call_count, 2)  # chronological append did not rebuild the cached fold
            self.add(store, "add", board("oc", "add", "oc#5", 20, "the tile"))
            self.add(store, "claim", board("cc2", "claim", "oc#5", 15))
            self.equal_to_full(store)
            self.assertEqual(full.call_count, 3)
            self.add(store, "done", board("oc", "done", "oc#5", 10))
            self.equal_to_full(store)
            self.assertEqual(full.call_count, 4)

    def test_late_timestamp_republish_and_retroactive_mirror_match_full_fold(self):
        for change in ("late", "republish", "mirror"):
            with self.subTest(change=change):
                store = EventStore()
                base = say("cc2", "from relay", 40, relay=True)
                base["source"]["path"] = "from_cc2_to_x_1.md"
                self.add(store, "one", base)
                self.equal_to_full(store)
                if change == "late":
                    self.add(store, "two", say("cc2", "older", 50))
                elif change == "republish":
                    self.add(store, "one", say("cc2", "republished", 30))
                else:
                    mirrored = say("cc2", "room copy", 30)
                    mirrored["meta"] = {"relay_files": ["from_cc2_to_x_1.md"]}
                    self.add(store, "two", mirrored)
                with mock.patch.object(seats, "_fold_state", wraps=seats._fold_state) as full:
                    self.equal_to_full(store)
                    self.assertEqual(full.call_count, 2)  # fallback plus reference fold

    def test_upsert_during_build_is_not_published_under_new_version(self):
        store = EventStore()
        self.add(store, "one", say("cc2", "first", 40))
        original = seats._fold_state

        def racing(events, arc):
            result = original(events, arc)
            self.add(store, "two", say("cc2", "arrived during fold", 30))
            return result

        with mock.patch.object(seats, "_fold_state", side_effect=racing):
            seats._fold_cached(store, ARC)
        self.assertFalse(hasattr(store, "_seats_fold_cache"))
        self.equal_to_full(store)


if __name__ == "__main__":
    unittest.main()
