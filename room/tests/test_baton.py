"""oc#181 (owner room:131230, room:131575; oc rulings room:131504, room:131632): the OC handoff as a baton. The candidate
spawns once the document is filed even while the predecessor works, its boot ack waits for the predecessor to be idle with no
approval outstanding, and in Away mode the predecessor's lease outlives the successor's ack: it closes on wrap or after LEASE_IDLE_S
with no tool call from it. A non-OC chair keeps the ack-closes-lease cycle (test_requests). Over test_cutover's rig: a real
Occupancy, Requests, log and store, canon wired to a fixture tree, and a fake pane.

    python -m unittest room.tests.test_baton
"""
import types
from unittest import mock

from room.bridge import Waker
from room import config, ledger, mcp
from room.occupancy import HANDOFF_START_S, LEASE_IDLE_S, NOT_GOING_S, RECONCILE_MAX_S, Principal
from room.tests import test_cutover
from room.tests.test_cutover import ARC
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule


class Baton(test_cutover.Rig):
    def setUp(self):
        super().setUp()
        self.waker = Waker(lambda address, text: {})
        self.occ.mode = lambda: "away"

    def tick(self, seconds):
        self.now[0] += seconds
        self.occ.pass_("x1", self.store, self.log, ARC, None, self.waker)
        self.reqs.pass_()

    def g1(self, state):
        self.a.states[id(self.occ.ref("x1").handle)] = state

    def busy_hand_off(self):
        """g1 is booted and mid-turn when it files: the candidate g2 is up anyway. -> (rid, sha, ack)."""
        self.boot_g1()
        self.g1("busy")
        out = self.file_handoff("where I am, what is next")
        return out["request"], self.reqs.get(out["request"])["doc"]["sha256"], self.occ.booting("x1", "candidate")["ack"]

    def typed_to_g2(self):
        return [t for g, t in self.a.typed if g == 2]

    # ---- early spawn -------------------------------------------------------------------------------------------------
    def test_an_oc_handoff_spawns_the_candidate_while_the_predecessor_is_busy(self):
        rid, _, _ = self.busy_hand_off()
        self.assertEqual(self.state(rid), "starting")
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "candidate").generation), (1, 2))
        self.assertEqual(len(self.typed_to_g2()), 1)                   # its ignition went out; nothing else

    # ---- gated promotion ---------------------------------------------------------------------------------------------
    def test_a_boot_ack_while_the_predecessor_is_busy_is_ready_and_promotes_when_it_goes_idle(self):
        rid, sha, ack = self.busy_hand_off()
        out = self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.assertIn("waiting", out["boot"])
        self.assertEqual(out["boot"]["booted"], True)
        self.assertNotIn("promoted", out["boot"])
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "candidate").promote_ready), (1, True))
        self.assertIsNone(self.occ.booting("x1", "candidate"))
        self.tick(5)                                                   # still busy: nothing moves
        self.assertEqual(self.occ.generation("x1"), 1)
        self.g1("idle")
        self.tick(2)
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "prev").generation), (2, 1))
        self.assertEqual(self.events("occupant_activated")[-1]["meta"]["generation"], 2)
        (next_step,) = self.typed_to_g2()[1:]                          # typed once it is current, after its ignition
        self.assertIn(f"say to x1.prev citing sha256 {sha[:16]}", next_step)
        self.assertEqual(self.state(rid), "activated")

    def test_no_promotion_while_an_approval_is_outstanding(self):
        _, _, ack = self.busy_hand_off()
        self.g1("idle")
        held = [1]
        self.occ.approvals = types.SimpleNamespace(outstanding=lambda chair: held[0])
        out = self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.assertIn("waiting", out["boot"])
        self.tick(5)
        self.assertEqual(self.occ.generation("x1"), 1)
        held[0] = 0
        self.tick(2)
        self.assertEqual(self.occ.generation("x1"), 2)

    def test_an_oc_past_its_hard_stop_is_promoted_over_while_busy_unless_it_owes_an_approval(self):
        """Owner room:214319: the OC rules until the very promotion, so the successor never waits out its turn; a held
        approval it owes is still never dropped (REV room:214459)."""
        _, _, ack = self.busy_hand_off()
        held = [1]
        self.occ.approvals = types.SimpleNamespace(outstanding=lambda chair: held[0], oc_past_hard=lambda chair: True)
        out = self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.assertIn("waiting", out["boot"])
        self.tick(5)                                                   # busy and past hard, but an approval is held
        self.assertEqual(self.occ.generation("x1"), 1)
        held[0] = 0
        self.tick(2)                                                   # busy, past hard, nothing owed: promoted
        self.assertEqual((self.occ.generation("x1"), self.occ.ref("x1", "prev").generation), (2, 1))
        self.assertTrue(self.occ.lease_denies(Principal("x1", 1, "prev"), "answer"))   # the prior generation cannot rule
        self.assertFalse(self.occ.lease_denies(Principal("x1", 1, "prev"), "say"))

    def test_a_busy_oc_not_past_its_hard_stop_still_waits_for_idle(self):
        _, _, ack = self.busy_hand_off()
        self.occ.approvals = types.SimpleNamespace(outstanding=lambda chair: 0, oc_past_hard=lambda chair: False)
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.tick(5)
        self.assertEqual(self.occ.generation("x1"), 1)

    def test_an_idle_predecessor_promotes_at_the_ack_as_before(self):
        _, _, ack = self.hand_off()
        out = self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.assertEqual(out["boot"], {"booted": True, "promoted": True})

    def test_a_candidate_waiting_to_be_promoted_is_not_failed(self):
        _, _, ack = self.busy_hand_off()
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        for _ in range(4):
            self.tick(max(HANDOFF_START_S, NOT_GOING_S))              # past the start and not-going clocks, predecessor busy
        cand = self.occ.ref("x1", "candidate")
        self.assertEqual((getattr(cand, "generation", None), self.events("occupant_candidate_failed")), (2, []))
        self.assertEqual([e for e in self.events("not_going") if e["meta"]["generation"] == 2], [])
        self.g1("idle")
        self.tick(2)
        self.assertEqual(self.occ.generation("x1"), 2)                 # and it still promotes

    # ---- the warm lease ----------------------------------------------------------------------------------------------
    def promoted(self):
        rid, sha, ack = self.hand_off()
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.room.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": f"read it, sha256 {sha[:16]}"})
        self.reqs.pass_()
        return rid

    def test_an_oc_predecessor_s_lease_stays_open_after_the_successor_s_ack(self):
        rid = self.promoted()
        self.assertEqual(self.state(rid), "acked")
        self.assertEqual(self.occ.ref("x1", "prev").generation, 1)
        self.assertEqual(self.events("handoff_lease_closed"), [])
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "acked")                    # not wrapped: nothing closed it

    def test_in_live_mode_the_result_is_durable_successor_mail_before_release(self):
        self.occ.mode = lambda: "live"
        previous = self.occ.ref("x1")
        rid = self.promoted()
        self.assertEqual(self.state(rid), "acked")
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        result = self.result(rid)
        self.reqs.pass_()
        self.assertIsNone(self.occ.ref("x1", "prev"))
        inbox = self.room.call(Principal("x1", 2), "inbox", {})
        self.assertIn(result, [e["id"] for e in inbox["events"]])
        self.reqs.pass_()
        self.assertIsNone(self.occ.ref("x1", "prev"))
        self.assertFalse(previous.handle.alive)
        self.assertIn("confirmed", self.events("handoff_lease_closed")[-1]["meta"]["why"])
        self.assertIsNotNone(self.log.get(int(result.split(":")[1])))
        self.assertLess(int(result.split(":")[1]), int(self.events("handoff_lease_closed")[-1]["id"].split(":")[1]))
        stopped = self.events("occupant_stopped")[-1]["meta"]
        self.assertEqual((stopped["generation"], stopped["stop"]["proven"]), (1, True))

    def test_the_lease_closes_after_five_quiet_minutes_and_the_request_wraps(self):
        rid = self.promoted()
        self.tick(LEASE_IDLE_S - 1)
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.tick(2)
        self.assertIsNone(self.occ.ref("x1", "prev"))
        self.assertIn("predecessor quiet", self.events("handoff_lease_closed")[-1]["meta"]["why"])
        self.assertEqual(self.events("handoff_exchange_incomplete")[-1]["to"], ["jake", "x1"])
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "wrapped")

    def test_a_tool_call_from_the_predecessor_starts_the_clock_again(self):
        self.promoted()
        self.tick(LEASE_IDLE_S - 60)
        self.occ.heard("x1.prev")                                      # any authenticated call, either hook
        self.tick(LEASE_IDLE_S - 60)                                   # 2x that after the lease opened, 1x after the call
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.tick(61)
        self.assertIsNone(self.occ.ref("x1", "prev"))

    def test_the_quiet_clock_runs_only_after_the_successor_has_acked(self):
        _, _, ack = self.hand_off()
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})       # promoted, but no handoff ack yet
        self.tick(LEASE_IDLE_S * 2)
        self.assertEqual(self.occ.ref("x1", "prev").generation, 1)            # the predecessor still answers its questions

    def test_a_slow_ack_still_leaves_the_predecessor_its_five_quiet_minutes(self):
        rid, sha, ack = self.hand_off()
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.tick(LEASE_IDLE_S * 2)                                            # the successor reads for 10 min, then acks
        self.room.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": f"read it, sha256 {sha[:16]}"})
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "acked")
        self.assertEqual(self.occ.ref("x1", "prev").generation, 1)            # not closed by a clock the ack found run out
        self.tick(LEASE_IDLE_S - 1)
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.tick(2)
        self.assertIsNone(self.occ.ref("x1", "prev"))

    def test_the_predecessor_s_wrap_is_held_until_exchange_completion(self):
        rid = self.promoted()
        with self.assertRaisesRegex(mcp.ToolError, "exchange pending"):
            self.room.call(Principal("x1", 1, "prev"), "wrap", {})
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "acked")

    def result(self, rid, status="confirmed"):
        sha = self.reqs.get(rid)["doc"]["sha256"][:16]
        return self.room.call(Principal("x1", 1, "prev"), "say", {
            "to": "x1", "body": f"handoff exchange {rid} {sha}: {status}"})["id"]

    def test_exchange_prompts_once_with_narrow_predecessor_authority(self):
        rid = self.promoted()
        self.reqs.pass_()
        prompts = self.events("handoff_exchange_prompt")
        self.assertEqual([e["to"] for e in prompts], [["x1.prev"], ["x1"]])
        self.assertIn("1-2 questions", prompts[0]["body"])
        self.assertIn("no ruling authority", prompts[0]["body"])
        self.assertIn("explicitly say you have none", prompts[1]["body"])
        self.occ.ignite('x1')
        self.assertIn("keep orchestrating", self.typed_to_g2()[-1])
        for tool in ("answer", "handoff", "board", "note"):
            self.assertTrue(self.occ.lease_denies(Principal("x1", 1, "prev"), tool))
        self.assertEqual(self.occ.generation("x1"), 2)
        self.assertEqual(self.state(rid), "acked")

    def test_confirmed_and_corrected_deliver_in_each_mode(self):
        # Each case gets an independent handoff, so no fixture history is shared.
        for mode in ("live", "away", "dormant"):
            for status in ("confirmed", "corrected — held packet belongs to oc#320 (room:123)"):
                with self.subTest(mode=mode, status=status):
                    case = Baton()
                    case.setUp()
                    try:
                        case.occ.mode = lambda: mode
                        rid = case.promoted()
                        result = case.result(rid, status)
                        case.reqs.pass_()
                        self.assertIsNone(case.occ.ref("x1", "prev"))
                        inbox = case.room.call(Principal("x1", 2), "inbox", {})
                        self.assertEqual(next(e["body"] for e in inbox["events"] if e["id"] == result).split(": ", 1)[1], status)
                        case.reqs.pass_()
                        self.assertIsNone(case.occ.ref("x1", "prev"))
                        case.reqs.pass_()
                        self.assertEqual(case.reqs.get(rid)["exchange"]["status"], status.split(" ", 1)[0])
                        self.assertEqual(case.events("handoff_exchange_incomplete"), [])
                    finally:
                        case.doCleanups()

    def test_wrong_result_controls_do_not_release(self):
        rid = self.promoted()
        sha = self.reqs.get(rid)["doc"]["sha256"][:16]
        valid = f"handoff exchange {rid} {sha}: confirmed"
        bodies = ["> " + valid, "quoted\n" + valid, valid.replace(rid, "other-request"),
                  valid.replace(sha, "0" * 16), valid.replace("confirmed", "corrected — "),
                  valid + " extra", "ordinary conversation"]
        for body in bodies:
            self.room.call(Principal("x1", 1, "prev"), "say", {"to": "x1", "body": body})
        self.room.call(Principal("x1", 2), "say", {"to": "room", "body": valid})
        with mock.patch.object(config, "BRIDGE_ENABLED", True):     # @OC also names o2, who is not seated in this rig
            self.room.call(Principal("x1", 1, "prev"), "say", {"to": "@OC", "body": valid})
        self.assertEqual(self.reqs.exchange_result_meta(Principal("x1", 9, "prev"), ["x1"], valid), {})
        self.reqs.pass_()
        self.room.call(Principal("x1", 2), "inbox", {})
        self.reqs.pass_()
        self.assertNotIn("exchange_result", self.reqs.get(rid))
        self.assertIsNotNone(self.occ.ref("x1", "prev"))

    def test_result_before_document_ack_does_not_count(self):
        rid, sha, ack = self.hand_off()
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        self.reqs.pass_()
        self.result(rid)
        self.room.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": f"sha256 {sha[:16]}"})
        self.room.call(Principal("x1", 2), "inbox", {})
        self.reqs.pass_()
        self.assertNotIn("exchange_result", self.reqs.get(rid))
        self.assertIsNotNone(self.occ.ref("x1", "prev"))

    def test_chatter_cannot_extend_the_three_interval_ceiling(self):
        rid = self.promoted()
        acked_at = self.reqs.get(rid)["acked_at"]
        for _ in range(3):
            self.now[0] += LEASE_IDLE_S - 1
            self.occ.heard("x1.prev")
            self.reqs.pass_()
            self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.now[0] = acked_at + 3 * LEASE_IDLE_S - 1
        self.occ.heard("x1.prev")
        self.reqs.pass_()
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.now[0] += 1
        self.reqs.pass_()
        self.assertIsNone(self.occ.ref("x1", "prev"))
        for _ in range(3):
            self.reqs.pass_()
        self.assertEqual(len(self.events("handoff_exchange_incomplete")), 1)
        self.assertEqual(self.reqs.get(rid)["exchange"]["status"], "incomplete")
        self.assertIn("3x", self.reqs.get(rid)["exchange"]["why"])

    def test_a_result_write_failure_leaves_the_exchange_pending(self):
        rid = self.promoted()
        with mock.patch.object(self.log, "transact", side_effect=RuntimeError("write failed")):
            with self.assertRaisesRegex(RuntimeError, "write failed"):
                self.result(rid)
        self.reqs.pass_()
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.assertNotIn("exchange_result", self.reqs.get(rid))
        self.assertEqual(self.events("handoff_lease_closed"), [])

    def test_result_at_the_hard_ceiling_does_not_extend_the_exchange(self):
        rid = self.promoted()
        self.now[0] += 3 * LEASE_IDLE_S
        self.occ.heard("x1.prev")
        self.result(rid, "corrected — ownership correction (room:123)")
        self.reqs.pass_()
        self.assertIsNone(self.occ.ref("x1", "prev"))
        self.reqs.pass_()
        self.assertEqual(self.reqs.get(rid)["exchange"]["status"], "incomplete")

    def test_durable_result_finishes_after_an_interrupted_close(self):
        rid = self.promoted()
        self.result(rid)
        self.room.call(Principal("x1", 2), "inbox", {})
        with mock.patch.object(self.occ, "close_lease", side_effect=RuntimeError("interrupted close")):
            with self.assertRaisesRegex(RuntimeError, "interrupted close"):
                self.reqs.pass_()
        self.assertEqual(self.seating.last("x1")["prev"]["exchange"]["status"], "confirmed")
        self.reqs._cursor.clear()
        self.reqs.pass_()
        self.reqs.pass_()
        self.assertEqual(self.state(rid), "wrapped")
        self.assertEqual(len(self.events("handoff_lease_closed")), 1)
        self.assertEqual(len(self.events("handoff_exchange_prompt")), 2)

    # ---- the ledger reconcile (orch#178, owner room:682176) ----------------------------------------------------------
    def reconciling(self, entries=(), file_only=(), error=None):
        """A promoted OC handoff whose exchange is confirmed, over a DB ledger whose windowed snapshot the test controls (`self.snap`)."""
        rid = self.promoted()                 # the handoff document renders from the real snapshot, so the fake comes after it
        self.room.phase_ledger = types.SimpleNamespace(db_enabled=True, arc=ARC)
        self.snap = {"entries": list(entries), "file_only": list(file_only), "error": error}
        patch = mock.patch.object(ledger, "phase_snapshot", side_effect=lambda *a, **k: self.snap)
        patch.start()
        self.addCleanup(patch.stop)
        self.result(rid)
        self.room.call(Principal("x1", 2), "inbox", {})
        self.reqs.pass_()
        return rid

    def landing(self, key="oc#1", homes=(), row="room:1"):
        return {"key": key, "landings": [{"id": row, "sha": "a" * 40}], "homes": list(homes), "state": "built"}

    def test_a_landing_after_the_promotion_is_the_successors_and_does_not_block_the_predecessor(self):
        self.reconciling([self.landing("oc#1"), self.landing("oc#2", row="room:99999999")],
                         file_only=[{"id": "room:2", "sha": "b" * 40}, {"id": "room:99999999", "sha": "c" * 40}])
        self.assertLess(self.occ.reconcile_cutoff("x1", 1), 99999999)
        status = self.occ.reconcile_status("x1", 1, force=True)
        self.assertEqual(([r["key"] for r in status["keyed"]], [r["key"] for r in status["keyless"]]), (["oc#1"], ["keyless:room:2"]))

    def test_a_completed_exchange_keeps_the_lease_open_to_reconcile_and_opens_only_the_ledger_tools(self):
        prev = Principal("x1", 1, "prev")
        self.assertTrue(self.occ.lease_denies(prev, "ledger_unhomed"))          # before the exchange completes, as ever
        rid = self.reconciling([self.landing()])
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.assertEqual(len(self.events("handoff_reconcile_open")), 1)
        self.assertIn("ledger_unhomed kind=pending", self.events("handoff_exchange_prompt")[-1]["body"])
        for tool in ("ledger_unhomed", "ledger_open", "ledger_item", "ledger_add", "ledger_query", "ledger_update", "say", "wrap"):
            self.assertFalse(self.occ.lease_denies(prev, tool), tool)
        for tool in ("phase", "note", "answer", "handoff", "board"):
            self.assertTrue(self.occ.lease_denies(prev, tool), tool)
        self.assertEqual(self.state(rid), "acked")

    def test_a_keyed_landing_blocks_wrap_and_the_pass_until_the_ledger_deals_with_it(self):
        self.reconciling([self.landing(homes=[{"match": "mapped"}])])           # homed or not, it still blocks
        with self.assertRaisesRegex(mcp.ToolError, "not reconciled: 1 landings"):
            self.room.call(Principal("x1", 1, "prev"), "wrap", {})
        self.now[0] += 20
        self.reqs.pass_()
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.snap["entries"] = []                                               # a ledger check, defer or amend dealt with it
        self.now[0] += 20
        self.reqs.pass_()
        self.assertIsNone(self.occ.ref("x1", "prev"))
        self.assertEqual(self.events("handoff_unreconciled"), [])

    def test_keyless_landings_are_listed_and_never_block(self):
        self.reconciling(file_only=[{"id": "room:2", "sha": "b" * 40}])
        self.now[0] += 20
        self.reqs.pass_()
        self.assertIsNone(self.occ.ref("x1", "prev"))
        (row,) = self.events("handoff_unreconciled")
        self.assertTrue(row["meta"]["reconciled"])
        self.assertEqual(row["meta"]["keyless"], ["keyless:room:2"])
        self.assertIn("no ledger path", row["body"])

    def test_an_unreadable_ledger_holds_the_lease_and_the_clock_ends_it_loudly(self):
        self.reconciling(error="ledger down")
        self.now[0] += 20
        self.reqs.pass_()
        self.assertIsNotNone(self.occ.ref("x1", "prev"))                          # an error is never zero
        with self.assertRaisesRegex(mcp.ToolError, "ledger could not be read"):
            self.room.call(Principal("x1", 1, "prev"), "wrap", {})
        self.now[0] += RECONCILE_MAX_S
        self.reqs.pass_()
        self.assertIsNone(self.occ.ref("x1", "prev"))
        (row,) = self.events("handoff_unreconciled")
        self.assertFalse(row["meta"]["reconciled"])
        self.assertIn("UNRECONCILED", row["body"])
        self.assertIn("ledger unreadable: ledger down", row["body"])

    def test_a_quiet_predecessor_with_keyed_landings_ends_unreconciled_naming_the_window_and_keys(self):
        self.reconciling([self.landing("oc#1"), self.landing("oc#2")])
        self.now[0] += LEASE_IDLE_S
        self.reqs.pass_()
        self.assertIsNone(self.occ.ref("x1", "prev"))
        (row,) = self.events("handoff_unreconciled")
        self.assertEqual((row["meta"]["keys"], row["meta"]["reconciled"]), (["oc#1", "oc#2"], False))
        self.assertIn("room:0", row["body"])
        for _ in range(2):
            self.reqs.pass_()
        self.assertEqual(len(self.events("handoff_unreconciled")), 1)

    def test_a_predecessor_exit_during_the_reconcile_still_posts_the_unread_row(self):
        self.reconciling([self.landing()])
        previous = self.occ.ref("x1", "prev")
        self.a.exited = lambda h: h is previous.handle
        real_state = self.a.state
        self.a.state = lambda h: "gone" if h is previous.handle else real_state(h)
        self.tick(1)
        self.assertIsNone(self.occ.ref("x1", "prev"))
        (row,) = self.events("handoff_unreconciled")
        self.assertFalse(row["meta"]["reconciled"])
        self.assertIn("not read: prev exited", row["body"])
        self.assertIn("Pending keys: not read. Keyless: not read.", row["body"])
        self.assertEqual((row["meta"]["unread"], row["meta"]["error"]), (True, "not read: prev exited"))

    def test_a_restart_during_the_reconcile_posts_the_unread_row_once(self):
        self.reconciling([self.landing()])
        restored = self.make_occupancy()
        restored.restore()
        restored.restore()
        (row,) = self.events("handoff_unreconciled")
        self.assertIn("not read: daemon restart", row["body"])
        self.assertTrue(row["meta"]["unread"])
        self.assertFalse(self.occ.reconciling("x1", 1))

    def test_a_second_close_after_the_reconcile_ended_posts_nothing_more(self):
        self.reconciling(file_only=[{"id": "room:2", "sha": "b" * 40}])
        self.now[0] += 20
        self.reqs.pass_()
        self.assertEqual(len(self.events("handoff_unreconciled")), 1)
        self.assertIsNone(self.occ.close_lease("x1", "prev exited"))
        self.assertIsNone(self.occ.end_reconcile("x1", "reconciled", True, self.occ.reconcile_status("x1", 1, force=True)))
        self.assertEqual(len(self.events("handoff_unreconciled")), 1)

    def test_without_a_db_ledger_the_exchange_closes_the_lease_as_before(self):
        self.room.phase_ledger = None
        self.result(self.promoted())
        self.room.call(Principal("x1", 2), "inbox", {})
        self.reqs.pass_()
        self.assertIsNone(self.occ.ref("x1", "prev"))
        self.assertEqual(self.events("handoff_reconcile_open"), [])

    def test_repeat_ack_and_replayed_evidence_do_not_reset_the_ceiling(self):
        rid = self.promoted()
        original = self.reqs.get(rid)["acked_at"]
        self.now[0] += LEASE_IDLE_S - 1
        sha = self.reqs.get(rid)["doc"]["sha256"][:16]
        self.room.call(Principal("x1", 2), "say", {"to": "x1.prev", "body": f"ack again {sha}"})
        self.reqs._cursor.clear()
        self.reqs.pass_()
        self.assertEqual(self.reqs.get(rid)["acked_at"], original)
        self.assertEqual(len(self.events("handoff_exchange_prompt")), 2)

    def test_cancel_reports_incomplete_and_never_stops_the_successor(self):
        rid = self.promoted()
        current = self.occ.ref("x1").handle
        self.occ.cancel("x1")
        self.reqs.pass_()
        self.assertEqual(self.reqs.get(rid)["exchange"]["status"], "incomplete")
        self.assertTrue(current.alive)
        self.assertEqual(len(self.events("handoff_exchange_incomplete")), 1)
        self.assertEqual(self.occ.generation("x1"), 2)

    def test_restart_revokes_predecessor_and_reports_incomplete_once(self):
        rid = self.promoted()
        token = self.chairs.mint("x1", 1)
        restored = self.make_occupancy()
        restored.restore()
        restored.restore()
        self.assertIsNone(self.chairs.verify("x1", token))
        self.assertEqual(len(self.events("handoff_exchange_incomplete")), 1)
        self.reqs.pass_()
        self.assertEqual(self.reqs.get(rid)["exchange"]["status"], "incomplete")
        self.assertEqual(restored.generation("x1"), 2)

    def test_detached_predecessor_is_incomplete_without_blocking_current(self):
        rid = self.promoted()
        self.occ._set("x1", "prev", None)
        self.reqs.pass_()
        self.reqs.pass_()
        self.assertEqual(self.reqs.get(rid)["exchange"]["status"], "incomplete")
        self.assertEqual(len(self.events("handoff_exchange_incomplete")), 1)
        self.assertEqual(self.occ.generation("x1"), 2)

    def test_gone_without_exit_proof_does_not_end_the_exchange(self):
        rid = self.promoted()
        previous = self.occ.ref("x1", "prev")
        real_state = self.a.state
        self.a.state = lambda h: "gone" if h is previous.handle else real_state(h)
        self.a.exited = lambda h: False
        self.tick(1)
        self.assertIs(self.occ.ref("x1", "prev"), previous)
        self.assertEqual(self.events("handoff_exchange_incomplete"), [])
        self.assertEqual(self.state(rid), "acked")

    def test_proven_exit_before_document_ack_skips_the_quiz(self):
        rid, _, ack = self.hand_off()
        self.room.call(self.cand(), "say", {"to": "room", "body": ack})
        previous = self.occ.ref("x1", "prev")
        self.a.exited = lambda h: h is previous.handle
        self.reqs.pass_()
        self.reqs.pass_()
        self.assertEqual(self.events("handoff_exchange_prompt"), [])
        self.assertEqual(len(self.events("handoff_exchange_incomplete")), 1)
        self.assertEqual(self.reqs.get(rid)["exchange"]["status"], "incomplete")
        self.assertEqual(self.occ.generation("x1"), 2)

    def test_incomplete_notice_survives_a_write_gap_then_restart(self):
        rid = self.promoted()
        update = self.seating.update

        def interrupted(chair, **fields):
            if (fields.get("prev", {}).get("exchange") or {}).get("status") == "incomplete":
                raise RuntimeError("seating write failed")
            return update(chair, **fields)

        with mock.patch.object(self.seating, "update", side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, "seating write failed"):
                self.occ.cancel("x1")
        restored = self.make_occupancy()
        restored.restore()
        self.reqs.pass_()
        self.assertEqual(len(self.events("handoff_exchange_incomplete")), 1)
        self.assertEqual(self.reqs.get(rid)["exchange"]["status"], "incomplete")
        self.assertEqual(restored.generation("x1"), 2)

    def test_a_stale_completion_cannot_close_the_current_lease(self):
        rid = self.promoted()
        for request, old, new in (("other", 1, 2), (rid, 9, 2), (rid, 1, 9)):
            self.assertIsNone(self.occ.finish_exchange("x1", request, old, new, "confirmed", "stale"))
        self.assertIsNotNone(self.occ.ref("x1", "prev"))
        self.assertEqual(self.events("handoff_lease_closed"), [])
