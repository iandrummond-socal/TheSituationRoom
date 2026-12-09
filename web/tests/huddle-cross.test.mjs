import assert from "node:assert/strict";
import test from "node:test";
import {MARKER, stateWord, roomTicksHtml, partialsText, replyWho, replyText, turnLabel, threadsHtml} from "../panels/huddle-cross.js";

const rooms = [{id: "tsar", display_name: "The Rust Room"}, {id: "website", display_name: "Osprey"}, {id: "x", display_name: "<b>x</b>"}];

test("a tick per active room, escaped, with the ticked ones checked; none says so", () => {
  const html = roomTicksHtml(rooms, new Set(["website"]));
  assert.match(html, /data-xroom value="tsar"> The Rust Room/);
  assert.match(html, /value="website" checked/);
  assert.doesNotMatch(html, /value="tsar" checked/);
  assert.match(html, /&lt;b&gt;x&lt;\/b&gt;/);
  assert.match(roomTicksHtml([], new Set()), /no other room is up/);
});

test("every state reads as the daemon's word; refused reads as not sent; an unknown word is kept, never upgraded", () => {
  assert.deepEqual(["queued", "unconfirmed", "not queued", "refused"].map(stateWord), ["queued", "unconfirmed", "not queued", "not sent"]);
  assert.equal(stateWord("pending"), "unknown (pending)");
  assert.equal(stateWord("delivered"), "unknown (delivered)");       // nothing here ever claims a delivery
});

test("a partial reads as a partial and names each room that did not go with its reason", () => {
  const rows = [{room: "tsar", state: "queued"}, {room: "website", state: "refused", reason: "its brief is unavailable (unreachable)"},
                {room: "x", state: "queued"}];
  assert.equal(partialsText(rows, rooms), "2 queued, 1 not sent: Osprey (its brief is unavailable (unreachable))");
  assert.equal(partialsText([{room: "tsar", state: "unconfirmed"}], rooms), "1 unconfirmed");
  assert.equal(partialsText([{room: "tsar", state: "not queued", reason: "the switchboard refused it (HTTP 404)"}], rooms),
    "1 not sent: The Rust Room (the switchboard refused it (HTTP 404))");
  assert.equal(partialsText([{room: "tsar", state: "pending"}], rooms), "1 unknown state: The Rust Room (unknown (pending))");
  assert.equal(partialsText([], rooms), "no room answered");
  assert.doesNotMatch(partialsText([{room: "tsar", state: "queued"}], rooms), /deliver/i);
});

test("a reply names its room and chair from the recorded address and drops the daemon's marker line", () => {
  assert.equal(replyWho("oc@osprey"), "osprey · oc");
  assert.equal(replyWho("oc"), "oc");
  const body = "[huddle h-0123456789ab | jake, soc, oc@osprey | reply to soc@steward]\nmy answer";
  assert.match(body, MARKER);
  assert.equal(replyText(body), "my answer");
  assert.equal(replyText("no marker here"), "no marker here");
});

test("a thread lists each send with its rows and the replies the daemon grouped, or says there is none yet", () => {
  const sends = [{id: "h-0123456789ab", created: 100, rooms: [{room: "website", state: "queued"}],
                  replies: [{from: "oc@osprey", body: "[huddle h-0123456789ab | jake | reply to a@b]\n<hi>"}]},
                 {id: "h-ba9876543210", created: 90, rooms: [{room: "website", state: "refused", reason: "no OC holder"}], replies: []}];
  const html = threadsHtml(sends, rooms, (secs) => `t${secs}`);
  assert.match(html, /data-xhuddle="h-0123456789ab"[\s\S]*t100[\s\S]*1 queued[\s\S]*osprey · oc[\s\S]*&lt;hi&gt;/);
  assert.doesNotMatch(html, /\[huddle h-/);
  assert.match(html, /data-xhuddle="h-ba9876543210"[\s\S]*1 not sent: Osprey \(no OC holder\)[\s\S]*no reply yet/);
  assert.match(threadsHtml([], rooms), /no cross-room messages yet/);
});

test("a pane turn reads \"chair · room tag\", and a reply the daemon stamped as a turn is named in the strip without its body", () => {
  assert.equal(turnLabel("oc@website"), "oc · website");
  assert.equal(turnLabel("oc"), "oc");
  const sends = [{id: "h-0123456789ab", created: 100, rooms: [{room: "website", state: "queued"}],
                  replies: [{from: "oc@website", body: "no marker, <b>ack</b>", meta: {huddle: true}}, {from: "oc@osprey", body: "older <i>reply</i>"}]}];
  const html = threadsHtml(sends, rooms, (secs) => `t${secs}`);
  assert.match(html, /website · oc[\s\S]*answered in the conversation/);
  assert.doesNotMatch(html, /no marker/);
  assert.match(html, /osprey · oc[\s\S]*older &lt;i&gt;reply&lt;\/i&gt;/);
});
