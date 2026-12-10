"""The carry-over (C1/C2, oc `_396`, cxc S4/S5): a relay seat's mail survives its move into its room chair, against a
REAL room.db and a REAL relay tree in a temp dir. cc1's half (start, the seal's commit, abort's route) is stood in for by
recording its events as his contract (`_172`) names them; the ten-surface walk across both halves is his integration test.

The clock (db's `utc_now`) is driven, so the log itself holds the gap: replaying it into a fresh Store is a restart.

    python -m unittest room.tests.test_carry
"""
import os
import pathlib
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from room import batches, bridge, config, db, roomconfig
from room.relay import RelayScanner
from room.roomconfig import Chair, RoomConfig
from room.store import Store

ARC, X, MID = "T_arc", "cc9", "m1"


def at(h, m, s=0):
    return datetime(2026, 9, 23, h, m, s, tzinfo=timezone.utc)


def ep(h, m, s=0):
    return at(h, m, s).timestamp()


CARRY_FROM, ARRIVE, SEALED = ep(12, 0), ep(12, 5), ep(12, 5, 30)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = pathlib.Path(os.path.realpath(self._tmp.name))       # /var is a link on macOS
        self.root = tmp / "relay"
        self.arc = self.root / ARC
        for f in ("inbox", "read"):
            (self.arc / f).mkdir(parents=True)
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.addCleanup(self.log.close)
        self.clock = at(12, 1)
        p = mock.patch("room.db.utc_now", lambda: self.clock.strftime("%Y-%m-%dT%H:%M:%SZ"))
        p.start()
        self.addCleanup(p.stop)
        was = roomconfig.freeze(RoomConfig(chairs={X: Chair("claude", roles=("ENG",)), "c1": Chair("claude", roles=("ENG",))}))
        self.addCleanup(roomconfig.freeze, was)
        saved = (config.BRIDGE_ENABLED, config.ROOM_ARC)
        config.BRIDGE_ENABLED, config.ROOM_ARC = True, ARC
        self.addCleanup(lambda: (setattr(config, "BRIDGE_ENABLED", saved[0]), setattr(config, "ROOM_ARC", saved[1])))

    # ---- the world ----
    def when(self, h, m, s=0):
        self.clock = at(h, m, s)

    def room(self, frm, to, kind="say", body="x", meta=None, t=(12, 1)):
        self.when(*t)
        return db.record(self.log, self.store, frm=frm, to=to, kind=kind, arc=ARC, body=body, meta=meta)

    def relay(self, name, t=(12, 1), mtime=None, kind="report", folder="inbox", body="hello"):
        """A relay file stamped at `t` UTC (written as ET, as a seat writes it), its disk mtime `mtime` (default: t)."""
        stamp = datetime.fromtimestamp(ep(*t), config.ET).strftime("%Y-%m-%d %H:%M:%S ET   [WH clock]")
        p = self.arc / folder / name
        p.write_text(f"---\nrelay-origin: x\nrelay-written-at: {stamp}\nrelay-kind: {kind}\n---\n\n{body}\n", encoding="utf-8")
        m = ep(*(mtime or t))
        os.utime(p, (m, m))
        return p

    def scan(self):
        RelayScanner(self.store, root=self.root).scan()

    def seal(self, generation=1, t=(12, 5, 30), mid=MID):
        self.scan()
        lifetime = getattr(self, "lifetime", None)
        ids = bridge.seal(self.store, X, CARRY_FROM, SEALED, lifetime=lifetime)
        self.room("room", [X], "system", f"carry-over sealed for {X}", t=t,
                  meta={"event": "carry_over", "chair": X, "migration_id": mid, "generation": generation,
                        "carry_from": CARRY_FROM, "sealed_at": SEALED, "ids": ids, "lifetime": lifetime})
        return ids

    def enqueue(self):
        self.scan()
        self.when(12, 6)
        return bridge.enqueue(self.store, self.log, X, ARC, self.root,
                              seated_at=ARRIVE, occupant_at=ARRIVE)

    def unread(self, generation=1):
        return bridge.unread(self.store, X, ARRIVE, generation)

    def read(self, generation=1, n=None):
        """One inbox call, as `mcp._inbox` makes it: serve, then ack everything served."""
        page = self.unread(generation)[:n]
        self.when(12, 7)
        bridge.deliver(self.store, self.log, X, ARC, [e["id"] for e in page], "inbox", generation)
        return page

    def events(self, name):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == name]

    def origins(self, evs):
        return sorted(bridge.logical_origin(e, self.store) for e in evs)

    def manifest(self):
        out = {}
        for d, _, files in os.walk(self.root):
            for n in files:
                st = os.stat(os.path.join(d, n))
                out[os.path.relpath(os.path.join(d, n), self.root)] = (st.st_size, st.st_mtime_ns)
        return out


class Floor(Base):
    def test_the_floor_covers_room_mail_older_than_any_relay_file(self):
        """oc `_402` (b): The owner's /api/say to a vacant X writes no relay file, so a floor from files alone leaves it below."""
        self.room("jake", [X], t=(11, 50))
        self.relay("from_oc_to_cc9_4.md", t=(11, 55))
        self.relay("from_doorbell_to_all_9.md", t=(10, 0))                       # apparatus, never mail
        self.room("c1", ["room"], t=(10, 0))                                       # room-wide: nobody in particular
        self.scan()
        self.assertEqual(bridge.carry_floor(self.store, X), ep(11, 50))

    def test_role_mail_counts_and_the_floor_takes_the_earlier_of_stamp_and_mtime(self):
        self.room("c1", ["@ENG"], t=(11, 58))
        self.relay("from_oc_to_cc9_5.md", t=(11, 59), mtime=(11, 40))
        self.scan()
        self.assertEqual(bridge.carry_floor(self.store, X), ep(11, 40))

    def test_nothing_owed_is_no_floor(self):
        self.relay("from_oc_to_cc9_6.md", folder="read")                          # X read it already
        self.room(X, ["c1"])                                                       # its own
        self.scan()
        self.assertIsNone(bridge.carry_floor(self.store, X))


class Seal(Base):
    def test_one_id_per_message_from_both_sides(self):
        f = "from_c1_to_cc9_1.md"
        e = self.room("c1", [X], meta={"relay_files": [f]})                       # a chair's say, mirrored to vacant X
        self.relay(f)
        self.relay("from_oc_to_cc9_7.md")
        owner_msg = self.room("jake", [X], kind="order")
        self.room("c1", ["room"])                                                  # room-wide: not X's
        self.room("jake", [X], t=(11, 59))                                         # below carry_from
        ids = self.seal()
        self.assertEqual(ids, sorted([e["id"], "from_oc_to_cc9_7.md", owner_msg["id"]]))

    def test_a_file_stamped_before_carry_from_and_written_after_it_is_sealed(self):
        """(c): the seat read the clock at 11:59:58, `start` set carry_from at 12:00, the file landed at 12:00:03."""
        self.relay("from_oc_to_cc9_8.md", t=(11, 59, 58), mtime=(12, 0, 3))
        self.assertEqual(self.seal(), ["from_oc_to_cc9_8.md"])

    def test_a_message_whose_twin_x_already_read_is_not_owed(self):
        f = "from_c1_to_cc9_2.md"
        self.room("c1", [X], meta={"relay_files": [f]})
        self.relay(f, folder="read")                                               # the old seat read the file
        self.assertEqual(self.seal(), [])

    def test_a_cockpit_answer_is_owed_as_its_events_not_its_copy(self):
        copy = "from_jake_to_cc9_001.md"
        ans = self.room("jake", [X], kind="answer", meta={"tag": "D1", "relay_file": f"{ARC}/{copy}"})
        self.relay(copy)
        self.assertEqual(self.seal(), [ans["id"]])


class Serve(Base):
    def setUp(self):
        super().setUp()
        self.lifetime = bridge.relay_lifetime(self.store, X, ARC,
            {"harness_id": "incumbent", "instance": X, "arc": ARC,
             "declared_utc": "2026-09-23T11:00:00Z"}, CARRY_FROM)

    def test_a_sealed_unread_incumbent_broadcast_reaches_its_successor(self):
        p = self.relay("from_oc_to_all_23.md", t=(12, 2), kind="priority", body="incumbent order")
        self.assertEqual(self.seal(), [p.name])
        made = self.enqueue()
        self.assertEqual([(e["kind"], e["body"]) for e in made], [("order", "incumbent order\n")])
        self.assertEqual(self.origins(self.unread()), [p.name])
        self.assertTrue(p.with_name(p.name + f".{X}.read").exists())

    def test_gap_mail_is_served_to_the_generation_it_was_sealed_to_and_no_other(self):
        owner_msg = self.room("jake", [X])
        self.seal(generation=1)
        self.assertEqual([e["id"] for e in self.unread(1)], [owner_msg["id"]])
        self.assertEqual(self.unread(2), [])                                       # a later occupant never inherits it
        self.assertEqual([e["id"] for e in self.unread(None)], [owner_msg["id"]])     # unwired: late over lost

    def test_the_gap_relay_file_is_enqueued_not_dropped_as_history(self):
        self.relay("from_oc_to_cc9_9.md")
        self.seal()
        made = self.enqueue()
        self.assertEqual(len(made), 1)
        self.assertEqual(self.origins(self.unread()), ["from_oc_to_cc9_9.md"])
        self.assertTrue((self.arc / "read" / "from_oc_to_cc9_9.md").exists())

    def test_control_without_a_carry_the_same_file_is_history(self):
        self.relay("from_oc_to_cc9_9.md")
        self.assertEqual(self.enqueue(), [])
        self.assertEqual(self.unread(), [])

    def test_a_mirrored_pair_is_served_once_and_read_once(self):
        f = "from_c1_to_cc9_3.md"
        e = self.room("c1", [X], meta={"relay_files": [f]})
        self.relay(f)
        self.seal()
        self.assertEqual(self.enqueue(), [])                                       # the file is read for X, not sent
        self.assertEqual([x["id"] for x in self.read()], [e["id"]])
        self.assertEqual(self.unread(), [])
        self.assertTrue((self.arc / "read" / f).exists())

    def test_the_nudge_carries_a_gap_order_and_settle_does_not_retire_it(self):
        order = self.room("jake", [X], kind="order", body="stop the build")
        self.seal()
        self.assertEqual(bridge.settle(self.store, self.log, X, ARC, ARRIVE), [])
        self.assertEqual(batches.make(self.store, self.log, X, ARC, ARRIVE, 1, "S1", "nudge")["ids"], [order["id"]])
        self.assertIn("stop the build", batches.make(self.store, self.log, X, ARC, ARRIVE, 1, "S1", "nudge")["text"])
        self.assertEqual([e["id"] for e in self.unread()], [order["id"]])       # a nudge is not a read

    def test_control_without_a_carry_settle_retires_it(self):
        order = self.room("jake", [X], kind="order")
        self.assertEqual(bridge.settle(self.store, self.log, X, ARC, ARRIVE), [order["id"]])


class Consume(Base):
    def test_consumed_only_when_every_item_is_read_the_second_call_included(self):
        a, b = self.room("jake", [X], body="a"), self.room("oc", [X], body="b")
        self.seal()
        self.read(n=1)
        self.assertEqual(self.events("carry_over_consumed"), [])
        self.read()
        [c] = self.events("carry_over_consumed")
        self.assertEqual((c["meta"]["migration_id"], c["meta"]["generation"], c["meta"]["count"]), (MID, 1, 2))
        self.assertIsNone(bridge.carry_of(self.store, X))
        self.assertEqual(self.read(), [])                                          # the SECOND call: nothing again
        self.assertEqual({a["id"], b["id"]}, {o for e in self.events("delivered") for o in e["meta"].get("origins", [])})

    def test_a_read_by_another_generation_does_not_consume_it(self):
        self.room("jake", [X])
        self.seal(generation=1)
        self.read(generation=2)
        self.assertEqual(self.events("carry_over_consumed"), [])

    def test_only_an_ack_keyed_to_the_sealed_generation_counts(self):
        """The key is {migration_id, origin, target_generation}: a record for generation 2, however it got into the
        log, is not generation 1 reading its set."""
        owner_msg = self.room("jake", [X])
        self.seal(generation=1)
        self.room("room", [X], "system", meta={"event": "delivered", "chair": X, "via": "inbox", "migration_id": MID,
                                               "generation": 2, "origins": [owner_msg["id"]]})
        self.enqueue()
        self.assertEqual(self.events("carry_over_consumed"), [])

    def test_a_nudge_is_not_a_read_of_the_set(self):
        self.room("jake", [X], kind="order")
        self.seal()
        batches.make(self.store, self.log, X, ARC, ARRIVE, 1, "S1", "nudge")
        self.enqueue()
        self.assertEqual(self.events("carry_over_consumed"), [])
        self.read()
        self.assertEqual(len(self.events("carry_over_consumed")), 1)

    def test_a_file_scanned_after_the_seal_is_late_and_the_set_waits_for_it(self):
        self.room("jake", [X])
        self.seal()
        self.relay("from_oc_to_cc9_10.md", t=(12, 4))                              # written before the seal, scanned after
        self.enqueue()
        [late] = self.events("carry_over_late")
        self.assertEqual(late["meta"]["ids"], ["from_oc_to_cc9_10.md"])
        self.read(n=1)
        self.assertEqual(self.events("carry_over_consumed"), [])                  # one of two: the late one waits
        self.read()
        self.assertEqual(len(self.events("carry_over_consumed")), 1)

    def test_a_late_file_after_the_set_was_consumed_is_still_delivered_and_recorded(self):
        """The scanner can lag the last read: the ack may come first, and the file is mail anyway, never history."""
        self.room("jake", [X])
        self.seal()
        self.read()
        self.assertEqual(len(self.events("carry_over_consumed")), 1)
        self.relay("from_oc_to_cc9_18.md", t=(12, 4))
        self.assertEqual(len(self.enqueue()), 1)
        self.assertEqual(self.origins(self.unread()), ["from_oc_to_cc9_18.md"])
        self.assertEqual(self.events("carry_over_late")[0]["meta"]["ids"], ["from_oc_to_cc9_18.md"])

    def test_an_empty_set_is_consumed_on_the_first_pass(self):
        self.seal()
        self.enqueue()
        self.assertEqual(len(self.events("carry_over_consumed")), 1)

    def test_a_restart_serves_and_counts_the_same_set(self):
        a = self.room("jake", [X], body="a")
        self.relay("from_oc_to_cc9_11.md")
        self.seal()
        self.enqueue()
        self.read(n=1)
        before = [e["id"] for e in self.unread()]
        self.store = Store()                                                       # the daemon restarts: the log is all
        db.replay(self.log, self.store)
        self.scan()
        self.assertEqual([e["id"] for e in self.unread()], before)
        self.assertEqual(bridge.carry_of(self.store, X)["ids"], {a["id"], "from_oc_to_cc9_11.md"})
        self.read()
        self.assertEqual(len(self.events("carry_over_consumed")), 1)


class Abort(Base):
    def setUp(self):
        super().setUp()
        self.lifetime = bridge.relay_lifetime(self.store, X, ARC,
            {"harness_id": "incumbent", "instance": X, "arc": ARC,
             "declared_utc": "2026-09-23T11:00:00Z"}, CARRY_FROM)

    def world(self):
        """One of each: room-native with no twin; a mirrored pair; a directed file; a nudged order; a broadcast the carry
        marks; a broadcast X had genuinely read before; and a file someone else moved."""
        self.native = self.room("jake", [X], body="native")
        self.pair_file = "from_c1_to_cc9_12.md"
        self.pair = self.room("c1", [X], meta={"relay_files": [self.pair_file]})
        self.relay(self.pair_file)
        self.relay("from_oc_to_cc9_13.md")
        self.order = self.room("oc", [X], kind="order", body="nudged")
        self.relay("from_oc_to_all_14.md")
        genuine = self.relay("from_oc_to_all_15.md")
        genuine.with_name(genuine.name + f".{X}.read").write_text("")
        self.seal()
        self.enqueue()

    def test_it_partitions_first_and_puts_back_only_what_it_did(self):
        self.world()
        self.when(12, 7)
        # the order: a summary, never read. deliver(via nudge) names it alone: since oc#65 a real nudge() also covers
        # the say, the pair and the broadcast, and this test pins the partition, not the nudge's scope.
        bridge.deliver(self.store, self.log, X, ARC, [self.order["id"]], "nudge")         # exactly nudge()'s call
        served = self.unread()
        directed = next(e for e in served if bridge.logical_origin(e, self.store) == "from_oc_to_cc9_13.md")
        bridge.deliver(self.store, self.log, X, ARC, [directed["id"]], "inbox", 1)   # handed over, never acked as a set
        self.relay("from_x_to_cc9_16.md", folder="read")                           # someone else's read: not the carry's
        r = bridge.abort(self.store, self.log, X, MID, self.root)
        self.assertEqual(r["delivered_to_failed_successor"],
                         sorted([{"origin": "from_oc_to_cc9_13.md", "why": "delivered_not_acked"},
                                 {"origin": self.order["id"], "why": "nudged_not_read"}], key=lambda d: d["origin"]))
        self.assertEqual(r["undelivered"], sorted([self.native["id"], self.pair["id"], "from_oc_to_all_14.md"]))
        inbox = {p.name for p in (self.arc / "inbox").iterdir()}
        self.assertIn(self.pair_file, inbox)                                       # moved back
        self.assertNotIn("from_oc_to_cc9_13.md", inbox)                            # handed over: stays read, listed
        self.assertTrue((self.arc / "read" / "from_x_to_cc9_16.md").exists())      # never the carry's to move
        self.assertNotIn(f"from_oc_to_all_14.md.{X}.read", inbox)                  # the carry's marker: removed
        self.assertIn(f"from_oc_to_all_15.md.{X}.read", inbox)                     # a genuine read: kept
        [name] = r["mirrored"]                                                     # only the native one, not the pair
        self.assertEqual(r["mirrored"][name], self.native["id"])
        text = (self.arc / "inbox" / name).read_text(encoding="utf-8")
        self.assertIn(f"relay-origin-id: {self.native['id']}\n", text)
        self.assertTrue(name.startswith(f"from_jake_to_{X}_"))
        self.assertNotIn(self.order["id"], r["mirrored"].values())                 # ambiguous: listed, never replayed

    def test_a_second_abort_does_nothing_and_says_so(self):
        self.world()
        first = bridge.abort(self.store, self.log, X, MID, self.root)
        after = self.manifest()
        again = bridge.abort(self.store, self.log, X, MID, self.root)
        self.assertTrue(again["again"])
        self.assertEqual({k: again[k] for k in first if k != "again"}, {k: first[k] for k in first if k != "again"})
        self.assertEqual(self.manifest(), after)
        self.assertEqual(len(self.events("abort_replay")), 1)

    def test_a_rerun_after_a_crash_does_not_mirror_twice(self):
        self.world()
        name = bridge._mirror(self.root, ARC, X, self.native, self.native["id"])
        self.assertEqual(bridge._mirror(self.root, ARC, X, self.native, self.native["id"]), name)

    def test_the_mirror_is_its_origin_so_a_later_carry_dedupes_it(self):
        self.world()
        r = bridge.abort(self.store, self.log, X, MID, self.root)
        [name] = [f for f, o in r["mirrored"].items() if o == self.native["id"]]
        self.scan()
        rel = next(e for e in self.store.events.values() if e["id"].endswith(name))
        self.assertEqual(bridge.logical_origin(rel, self.store), self.native["id"])

    def test_with_the_bridge_off_it_partitions_and_touches_no_file(self):
        self.world()
        before = self.manifest()
        config.BRIDGE_ENABLED = False
        r = bridge.abort(self.store, self.log, X, MID, self.root)
        self.assertEqual((r["moved_back"], r["markers_removed"], r["mirrored"]), ([], [], {}))
        self.assertEqual(self.manifest(), before)

    def test_an_unknown_migration_is_refused_by_name(self):
        with self.assertRaises(bridge.BridgeError) as c:
            bridge.abort(self.store, self.log, X, "nope", self.root)
        self.assertIn("nope", str(c.exception))

    def test_after_an_abort_the_set_is_not_served(self):
        self.world()
        self.room("room", [X], "system", meta={"event": "migration_aborted", "chair": X, "migration_id": MID})
        self.assertIsNone(bridge.carry_of(self.store, X))
        self.assertEqual([e for e in self.unread() if bridge.logical_origin(e, self.store) == self.native["id"]], [])


class SealRace(Base):
    """Rehearsals 324e9b90 and d34a5e49 (cc2 `_163`/`_167`): the bridge pass runs outside the chair lock, and between
    `migration_started` and the seal the chair can look seated by an earlier occupant's row. A pass in that window cut at
    the row's time and read the gap files unrecorded; the seal then owned items nothing had recorded moving, and the
    abort had nothing to put back."""

    def start(self, mid=MID):
        self.room("room", [X], "system", meta={"event": "migration_started", "chair": X, "migration_id": mid,
                                               "carry_from": CARRY_FROM}, t=(12, 0, 1))

    def test_a_pass_between_the_start_and_the_seal_takes_nothing(self):
        self.start()
        g = self.relay("from_cc1_to_cc9_20.md", t=(12, 2))
        self.assertEqual(self.enqueue(), [])                                       # seated, not sealed: hold
        self.assertTrue(g.exists(), "the gap file stays in inbox\\ until the seal names it")
        self.seal()
        self.assertEqual(len(self.enqueue()), 1)                                   # sealed: it is the carry's mail
        self.assertEqual(self.origins(self.unread()), ["from_cc1_to_cc9_20.md"])
        [read] = self.events("carry_read")
        self.assertEqual(read["meta"]["moved"], [os.path.join(ARC, "read", g.name)])

    def test_the_abort_then_puts_it_back(self):
        """The move-back half, on the path the rehearsal meant to run: sealed, read for the chair, aborted unread."""
        self.start()
        g = self.relay("from_cc1_to_cc9_21.md", t=(12, 2))
        self.enqueue()
        self.seal()
        self.enqueue()
        self.assertFalse(g.exists())
        r = bridge.abort(self.store, self.log, X, MID, self.root)
        self.assertEqual((r["undelivered"], r["moved_back"]), ([g.name], [os.path.join(ARC, "inbox", g.name)]))
        self.assertTrue(g.exists())
        self.assertFalse((self.arc / "read" / g.name).exists())

    def test_settle_in_the_window_retires_no_gap_order(self):
        self.start()
        order = self.room("jake", [X], kind="order")
        self.assertEqual(bridge.settle(self.store, self.log, X, ARC, ARRIVE), [])
        self.assertEqual(self.events("delivered"), [])                        # not retired...
        # ...and not nudged either while the inbox cannot serve it (Fable F3, oc#67): the seal makes it the carry's
        self.assertIsNone(batches.make(self.store, self.log, X, ARC, ARRIVE, 1, "S1", "nudge"))
        self.assertEqual(self.unread(), [])

    def test_an_abort_before_any_seal_releases_the_hold(self):
        self.start()
        self.room("room", [X], "system", meta={"event": "migration_aborted", "chair": X, "migration_id": MID})
        self.relay("from_cc1_to_cc9_22.md", t=(12, 2))
        self.assertEqual(self.enqueue(), [])                                       # plain history again, as before any migration
        self.assertTrue((self.arc / "read" / "from_cc1_to_cc9_22.md").exists())


class Lifetime(Base):
    def spawn(self, t=(12, 0), session="first"):
        return self.room("room", [X], "system", t=t,
                         meta={"event": "spawn", "chair": X, "session_id": session})

    def test_selected_declaration_requires_valid_incumbent_evidence(self):
        selected = {"harness_id": "incumbent", "instance": X, "arc": ARC,
                    "declared_utc": "2026-09-23T11:00:00Z"}
        for changes, word in (({"declared_utc": None}, "declared_utc"),
                              ({"declared_utc": "bad"}, "declared_utc"),
                              ({"declared_utc": "2026-09-23T12:01:00Z"}, "migration start"),
                              ({"harness_id": ""}, "harness_id"),
                              ({"instance": "another"}, "instance"),
                              ({"arc": "another"}, "arc")):
            with self.subTest(changes=changes), self.assertRaisesRegex(bridge.BridgeError, word):
                bridge.relay_lifetime(self.store, X, ARC, dict(selected, **changes), CARRY_FROM)
        self.room("room", [X], "system", t=(11, 30), meta={"event": "seat_added", "seat": X})
        lifetime = bridge.relay_lifetime(self.store, X, ARC, selected, CARRY_FROM)
        self.assertEqual(bridge.broadcast_floor(self.store.all_events(), X, ARC, lifetime), ep(11, 0))

    def test_unspawned_chair_carries_directed_mail_but_no_archive_order(self):
        archive = self.relay("from_oc_to_all_70.md", t=(11, 30), kind="priority")
        direct = self.relay("from_oc_to_cc9_70.md", t=(11, 0))
        self.scan()
        self.assertEqual(bridge.carry_floor(self.store, X), ep(11, 0))
        self.assertEqual(bridge.seal(self.store, X, ep(11, 0), SEALED), [direct.name])
        self.assertNotIn(archive.name, self.seal())
        self.spawn(t=(12, 5))
        live = self.relay("from_oc_to_all_71.md", t=(12, 6), kind="priority")
        self.assertEqual(self.origins(self.enqueue()), [live.name])

    def test_first_spawn_floor_survives_successor_and_resume(self):
        self.spawn()
        self.spawn(t=(12, 5), session="successor")
        self.spawn(t=(12, 6), session="successor")
        self.assertEqual(bridge.broadcast_floor(self.store.all_events(), X, ARC), CARRY_FROM)
        old = self.relay("from_oc_to_all_72.md", t=(11, 59))
        owed = self.relay("from_oc_to_all_73.md", t=(12, 2))
        self.assertEqual(self.seal(), [owed.name])
        self.assertEqual(self.origins(self.enqueue()), [owed.name])
        self.assertNotIn(old.name, bridge.carry_of(self.store, X)["ids"])

    def test_late_broadcast_uses_pinned_descriptor_after_restart(self):
        self.lifetime = bridge.relay_lifetime(self.store, X, ARC,
            {"harness_id": "incumbent", "instance": X, "arc": ARC,
             "declared_utc": "2026-09-23T12:00:00Z"}, CARRY_FROM)
        self.seal()
        restored = Store()
        for e in self.log.since(0):
            restored.upsert_event(e)
        self.store = restored
        archive = self.relay("from_oc_to_all_74.md", t=(11, 59))
        owed = self.relay("from_oc_to_all_75.md", t=(12, 2))
        self.assertEqual(self.origins(self.enqueue()), [owed.name])
        self.assertEqual(bridge.carry_of(self.store, X)["late"], {owed.name})
        self.assertNotIn(archive.name, bridge.carry_of(self.store, X)["late"])

    def test_consumed_descriptor_preserves_late_incumbent_broadcast(self):
        self.lifetime = bridge.relay_lifetime(self.store, X, ARC,
            {"harness_id": "incumbent", "instance": X, "arc": ARC,
             "declared_utc": "2026-09-23T12:00:00Z"}, CARRY_FROM)
        self.seal()
        self.enqueue()
        self.assertIsNone(bridge.carry_of(self.store, X))
        self.relay("from_oc_to_all_76.md", t=(11, 59))
        owed = self.relay("from_oc_to_all_77.md", t=(12, 2))
        live = self.relay("from_oc_to_all_78.md", t=(12, 6))
        self.assertEqual(self.origins(self.enqueue()), [owed.name, live.name])

    def test_legacy_owned_archive_cannot_bypass_missing_floor(self):
        archive = self.relay("from_oc_to_all_79.md", t=(12, 2))
        self.room("room", [X], "system", meta={"event": "carry_over", "chair": X,
                  "migration_id": MID, "generation": 1, "carry_from": CARRY_FROM, "ids": [archive.name]})
        direct = self.relay("from_oc_to_cc9_79.md", t=(12, 2))
        self.assertEqual(self.origins(self.enqueue()), [direct.name])
        self.assertIn(f"bridge_lifetime:{X}", self.store.errors)

    def test_consumed_legacy_late_broadcast_uses_current_spawn_floor(self):
        self.spawn(t=(12, 5))
        self.seal()
        self.enqueue()
        self.assertIsNone(bridge.carry_of(self.store, X))
        self.relay("from_oc_to_all_80.md", t=(12, 2))
        live = self.relay("from_oc_to_all_81.md", t=(12, 6))
        self.assertEqual(self.origins(self.enqueue()), [live.name])

    def test_removed_identity_does_not_reuse_old_seal_or_declaration(self):
        self.lifetime = bridge.relay_lifetime(self.store, X, ARC,
            {"harness_id": "incumbent", "instance": X, "arc": ARC,
             "declared_utc": "2026-09-23T11:00:00Z"}, CARRY_FROM)
        self.spawn()
        self.seal()
        self.room("room", [X], "system", t=(12, 6), meta={"event": "seat_removed", "seat": X})
        self.room("room", [X], "system", t=(12, 7), meta={"event": "seat_added", "seat": X})
        self.assertIsNone(bridge.carry_of(self.store, X))
        self.assertIsNone(bridge.broadcast_floor(self.store.all_events(), X, ARC, self.lifetime))
        self.spawn(t=(12, 8))
        self.assertEqual(bridge.broadcast_floor(self.store.all_events(), X, ARC, self.lifetime), ep(12, 8))
        with self.assertRaisesRegex(bridge.BridgeError, "removed"):
            bridge.relay_lifetime(self.store, X, ARC,
                {"harness_id": "old", "instance": X, "arc": ARC,
                 "declared_utc": "2026-09-23T11:00:00Z"}, ep(12, 8))

    def test_consumed_carry_does_not_override_a_handoff_successor_cutoff(self):
        self.spawn()
        self.seal()
        self.enqueue()
        self.assertIsNone(bridge.carry_of(self.store, X))
        self.room("room", [X], "system", t=(12, 5),
                  meta={"event": "occupant_activated", "chair": X, "generation": 2})
        self.relay("from_oc_to_all_82.md", t=(12, 2))
        live = self.relay("from_oc_to_all_83.md", t=(12, 6))
        direct = self.relay("from_oc_to_cc9_83.md", t=(12, 6))
        self.assertEqual(self.origins(self.enqueue()), sorted([live.name, direct.name]))


class MarkRead(Base):
    def test_a_marker_it_found_is_not_claimed(self):
        p = self.relay("from_oc_to_all_17.md")
        p.with_name(p.name + f".{X}.read").write_text("")
        self.scan()
        ev = next(e for e in self.store.events.values() if e["id"].endswith(p.name))
        self.assertEqual(bridge.mark_read(ev, X, self.root), "already marked")


if __name__ == "__main__":
    unittest.main()
