// fixtures.js — inline sample payloads shaped exactly like the contract, loaded only with ?fixtures=1.
// This is how the page gets reviewed before the daemon answers, and it must keep working after.
// Nothing here is real: names, times and bodies are invented to exercise every panel state.
// ONE exception, on purpose: the Codex chair rev_cx2's log is what Codex actually sent, replayed through the
// room's own mapping (web/tools/codex_fixture.py -> fixtures_codex.js), so its tile is proven on real traffic.
import {CODEX_EVENTS} from "/web/fixtures_codex.js";
import {selects} from "/web/panels/conversation-select.mjs";

const BOOT = "fx-" + Math.random().toString(36).slice(2, 8);
const ARC = "HARNESS_tsar", ARC2 = "Spare_Board";
const ROOMS = [{id: "tsar", display_name: "The Rust Room", project_dir: "C:/projects/sample/tsar",
  arc: ARC, port: 8787, room_home: "C:/projects/sample/tsar-room",
  canon_foundation: "C:/projects/sample/tsar/canon/foundation", hidden: false, status: {up: true}},
  {id: "kestrel", display_name: "Kestrel", project_dir: "C:/projects/sample/kestrel", arc: "kestrel", port: 8790,
  room_home: "C:/projects/sample/kestrel-room", canon_foundation: null, hidden: false, status: {up: true}},
  {id: "website", display_name: "Website", project_dir: "C:/projects/sample/website", arc: "website", port: 8791,
  room_home: "C:/projects/sample/website-room", canon_foundation: null, hidden: false, status: {up: false}}];
const now = () => new Date().toISOString();
const ago = (s) => new Date(Date.now() - s * 1000).toISOString();

let seq = 4800;
const relayId = (arc, from, to, n) => `relay:${arc}/from_${from}_to_${to}_${n}.md`;
function ev(o) {
  seq++;
  return Object.assign({seq, id: relayId(o.arc, o.from, o.to[0], seq), ts: o.ts || now(), arc: ARC, kind: "report",
    subject: "", body: "", attachments: [], read_by: [], source: {type: "relay_file", path: `C:\\projects\\sample\\claude-relay\\${o.arc || ARC}\\inbox\\from_${o.from}_to_${o.to[0]}_${seq}.md`, mtime: o.ts || now()}}, o);
}

const events = [
  ev({ts: ago(5400), from: "oc", to: ["all"], kind: "spec", read_by: ["eng_cc1", "eng_cc2"], subject: "Phase 1 work orders: daemon to eng_cc1, cockpit page to eng_cc2",
      body: "# Phase 1 work orders\n\nTwo seats, zero overlap.\n\n· **eng_cc1** owns `room\\` — the daemon, read-only over today's harness.\n· **eng_cc2** owns `web\\` — the cockpit page, built against fixtures first.\n\nThe contract is frozen. A change goes through me."}),
  ev({ts: ago(5100), from: "eng_cc1", to: ["oc"], kind: "report", read_by: ["oc"], subject: "Ack. Daemon skeleton up on :8787, /api/state answers with an empty roster",
      body: "Ack. Daemon skeleton up on :8787, `/api/state` answers with an empty roster.\n\nNext: relay-folder ingestion, then `claude agents --json`."}),
  ev({ts: ago(4900), from: "eng_cc1", to: ["room"], kind: "tool_call", read_by: [], subject: "Bash: python -m room.daemon --port 8787",
      body: "```\n{\"name\":\"Bash\",\"input\":{\"command\":\"python -m room.daemon --port 8787\",\"description\":\"Start the daemon\"}}\n```"}),
  ev({ts: ago(4895), from: "eng_cc1", to: ["room"], kind: "tool_result", read_by: [], subject: "→ room 0.1 listening on http://127.0.0.1:8787 (boot_id 7f3a…)",
      body: "```\nroom 0.1 listening on http://127.0.0.1:8787\nboot_id 7f3a12c9\nwatching 27 arcs under C:\\projects\\sample\\claude-relay\n```"}),
  ev({ts: ago(4200), from: "eng_cc2", to: ["oc"], kind: "report", read_by: ["oc"], subject: "Cockpit: six panels answer from fixtures; wiring to the daemon next",
      body: "Six panels answer from fixtures: stream, roster, board, Desk, broadcast, shoulder-surf.\n\nWiring to the daemon next. `?fixtures=1` stays as the review mode."}),
  ev({ts: ago(3900), from: "jake", to: ["all"], kind: "report", read_by: ["oc", "eng_cc1"], subject: "#broadcast keep the panels cheap. Phase 1 is scaffold.",
      body: "keep the panels cheap. Phase 1 is scaffold."}),
  ev({ts: ago(3600), from: "cobalt", to: ["jake"], kind: "ask", read_by: [], subject: "Desk: D1 board key, A1 restart the Filer",
      body: "## Decisions\n- D1: Key the board by project or by harness_id for Phase 1?\n  options: project | harness_id | both\n\n## Actions\n- A1: Restart the Filer so the tsar group is watched."}),
  ev({ts: ago(2400), from: "oc", to: ["eng_cc1"], kind: "correction", read_by: ["eng_cc1"], subject: "Correction: roster status is busy|idle|vacant, not a free string",
      body: "Correction: roster `status` is `busy|idle|vacant`, not a free string. `claude agents --json` gives the first two; a declared chair with no live pid is `vacant`."}),
  ev({ts: ago(1800), from: "eng_cc1", to: ["room"], kind: "tool_call", read_by: [], subject: "Bash: claude agents --json",
      body: "```\n{\"name\":\"Bash\",\"input\":{\"command\":\"claude agents --json\"}}\n```"}),
  ev({ts: ago(1795), from: "eng_cc1", to: ["room"], kind: "tool_result", read_by: [], subject: "→ 3 sessions: 2 busy, 1 idle",
      body: "```json\n[{\"pid\":65260,\"sessionId\":\"45ee9503-b449-46e7-a3b8-52ba7253851d\",\"name\":\"agent-07\",\"status\":\"busy\"},\n {\"pid\":41022,\"sessionId\":\"8c1d0b7e-1111-4a2b-9c3d-0f0e0d0c0b0a\",\"name\":\"eng_cc1\",\"status\":\"busy\"},\n {\"pid\":22910,\"sessionId\":\"a0b1c2d3-2222-4e5f-8899-aabbccddeeff\",\"name\":\"oc\",\"status\":\"idle\"}]\n```"}),
  ev({ts: ago(1500), arc: ARC2, from: "rev_cx", to: ["oc"], kind: "report", read_by: ["oc"], subject: "Spare: Build_Items split at 20 KB, two files, no renumbering",
      body: "Build_Items split at 20 KB into two files, no renumbering. Ready for review."}),
  ev({ts: ago(1200), from: "eng_cc1", to: ["oc"], kind: "priority", read_by: [], subject: "PRIORITY: daemon restarted with a new boot_id; pages must refetch",
      body: "Daemon restarted with a new boot_id after the ingestion change. Any page still showing seq < 4810 is stale."}),
  ev({ts: ago(600), from: "oc", to: ["eng_cc2"], kind: "query", read_by: [], subject: "Does the stream survive a boot_id change? Show me on fixtures.",
      body: "Does the stream survive a boot_id change? Show me on fixtures, then on the real daemon."}),
  ev({ts: ago(120), from: "jake", to: ["eng_cc1"], kind: "report", read_by: [], subject: "how's the roster looking",
      body: "how's the roster looking"}),
];

// The owner's own files carry a per-AUTHOR sequence, exactly as the relay names them, so the supersede
// label has a real filename to show and a real ordering to pick the newest from.
let ownerSeq = 0;
for (const e of events) if (e.from === "jake") {
  ownerSeq++;
  e.id = `relay:${e.arc}/from_jake_to_${e.to[0]}_${String(ownerSeq).padStart(3, "0")}.md`;
  e.seq_in_file = ownerSeq;
}

const roster = [
  {chair: "oc",  arc: ARC, seat: "OC", role: "OC", instance: "oc", origin: "room", title: "Holding the room together", session_id: "a0b1c2d3-2222-4e5f-8899-aabbccddeeff", name: "oc",   pid: 22910, cwd: "C:\\projects\\sample\\tsar", vendor: "claude", status: "idle", started_at: ago(7200), last_event_age_s: 600, unread: 2, declared: true},
  {chair: "eng_cc1", arc: ARC, seat: "CC", instance: "eng_cc1", session_id: "8c1d0b7e-1111-4a2b-9c3d-0f0e0d0c0b0a", name: "eng_cc1",  pid: 41022, cwd: "C:\\projects\\sample\\tsar\\room", vendor: "claude", status: "busy", started_at: ago(6900), last_event_age_s: 1200, unread: 1, declared: true, team: "alpha", team_label: "Routing", lead: "eng_cc2"},
  {chair: "eng_cc2", arc: ARC, seat: "CC", instance: "eng_cc2", session_id: "45ee9503-b449-46e7-a3b8-52ba7253851d", name: "agent-07", pid: 65260, cwd: "C:\\projects\\sample\\tsar\\web", vendor: "claude", status: "busy", started_at: ago(6800), last_event_age_s: 4200, unread: 1, declared: true, team: "alpha", team_label: "Routing", lead: "eng_cc2"},
  {chair: "qca_cc", arc: ARC, seat: "OC", instance: "qca_cc", session_id: "", name: "", pid: null, cwd: "", vendor: "claude", status: "vacant", started_at: null, last_event_age_s: null, unread: 0, declared: false},
  {chair: "rev_cx", arc: ARC2, seat: "CX", instance: "rev_cx", session_id: "0f9e8d7c-3333-4b6a-9d8e-7f6e5d4c3b2a", name: "codex-1", pid: 30411, cwd: "C:\\projects\\sample\\codex", vendor: "codex", status: "idle", started_at: ago(9000), last_event_age_s: 1500, unread: 0, declared: true},
  // Phase 2: a ROOM chair (origin "room"). It carries `state` from p4 §5.7's set and `can`, which is
  // what puts the spawn/resume button on its row. Vacant until the owner clicks spawn.
  {chair: "c1", arc: ARC, seat: "CC", instance: "c1", origin: "room", lane: "T", session_id: "", name: "", pid: null, cwd: "C:\\projects\\sample\\tsar\\_scratch\\chairs\\c1\\work", vendor: "claude", state: "vacant", status: "vacant", can: ["spawn"], started_at: null, last_event_age_s: null, unread: 0, declared: true},
  // Phase 3: a Codex ROOM chair (lane H). No .jsonl exists for it: its tile renders its room events. The
  // session is the recorded thread id; its state is the vendor's (`thread/status/changed`).
  {chair: "rev_cx2", arc: ARC, seat: "CX", instance: "rev_cx2", origin: "room", lane: "H", session_id: "01a0ce87-4511-7490-a21a-2e75b069c9d9", name: "rev_cx2", pid: null, cwd: "C:\\projects\\sample\\tsar\\_scratch\\chairs\\rev_cx2\\work", vendor: "codex", state: "idle", status: "idle", can: [], roles: [], started_at: ago(3000), last_event_age_s: 900, unread: 0, declared: true},
];

const board = {
  harness_id: "45ee9503-b449-46e7-a3b8-52ba7253851d", sid: "s-37fc74de", seat: "CC", instance: "eng_cc2", arc: ARC,
  created_utc: ago(6800), updated_utc: now(), next_id: 9,
  items: [
    {id: 1, section: "built",   lede: "room.js core",       summary: "one SSE, one state, boot_id reset, loud errors", added_utc: ago(6000), moved_utc: ago(5000), home: null, trigger: null, reason: null},
    {id: 2, section: "built",   lede: "Fixtures mode",      summary: "?fixtures=1 drives every panel without the daemon", added_utc: ago(6000), moved_utc: ago(4800), home: null, trigger: null, reason: null},
    {id: 3, section: "built",   lede: "Stream panel",       summary: "MINE/ALL, filters, tool events collapse", added_utc: ago(5900), moved_utc: ago(4000), home: null, trigger: null, reason: null},
    {id: 4, section: "tobuild", lede: "Wire to daemon",     summary: "replace fixtures with :8787 and walk it", added_utc: ago(5900), moved_utc: null, home: null, trigger: null, reason: null},
    {id: 5, section: "tobuild", lede: "Shoulder-surf live", summary: "poll /api/chair/<i>/transcript, expand tools", added_utc: ago(5800), moved_utc: null, home: null, trigger: null, reason: null},
    {id: 6, key: "eng_cc2#6", provenance: "claimed by eng_cc2", section: "deferred", lede: "Usage meter", events: [{op: "add", id: "room:4200", by: "oc"}, {op: "claim", id: "room:4210", by: "eng_cc2"}, {op: "defer", id: "room:4250", by: "eng_cc2"}], summary: "seven-day meter on the header (room:4242)",
      added_utc: ago(5800), moved_utc: ago(5700), home: "Phase 2", trigger: "usage endpoint returns numbers (room:4242, room:4250)", reason: null},
    {id: 7, section: "deferred", lede: "Layout save/restore", summary: "named layouts across monitors", added_utc: ago(5700), moved_utc: ago(5600), home: "Phase 2, p4 §6.4", trigger: "WT layout scripting walked (V7)", reason: null},
    {id: 8, key: "eng_cc2#8", provenance: "verified by oc", section: "skipped", lede: "Diff viewer",       summary: "tool results already show what changed", added_utc: ago(5700), moved_utc: ago(5600), home: "nowhere", trigger: "none", reason: "p4 §5.9: the cockpit is not a diff viewer"},
  ],
};

const desk = [
  {id: "room:9001", ask: "room:9001", source: "relay", arc: ARC, file: "from_cobalt_to_jake_10.md", from: "cobalt", written_at: ago(3 * 86400 + 3600), age_s: 3 * 86400 + 3600,
   items: [{tag: "D1", text: "Key the board by project or by harness_id for Phase 1?", options: ["project", "harness_id", "both"], state: "open", answer: null},
           {tag: "A1", text: "Restart the Filer so the tsar group is watched.", state: "open", answer: null}]},
  {id: "room:9002", ask: "room:9002", source: "room", arc: ARC, file: "from_eng_cc1_to_jake_4.md", from: "eng_cc1", written_at: ago(1500), age_s: 1500,
   items: [{tag: "D1", text: "May the daemon write its heartbeat under claude-hooks\\ledgers, or only under tsar\\?", state: "open", answer: null},
           {tag: "A1", text: "Turn on Remote Control for all sessions so the doorbell reaches eng_cc2.", state: "open", answer: null},
           {tag: "A2", text: "Open http://127.0.0.1:8787/ on the wall monitor.", state: "open", answer: null}]},
];

// The Desk's answered view: room/desk.py build_answered's rows, newest answer first, one ask head per answered item.
const answeredRow = (ask, from, file, asked, item, answer) => ({id: ask, ask, arc: ARC, file, from, source: "room",
  written_at: ago(asked), age_s: asked, item: Object.assign({pane: item.tag[0] === "D" ? "decision" : "action", options: [], state: "closed"},
  item, {answer: Object.assign({id: `room:${ask.slice(5)}1`}, answer)})});
const ANSWERED = [
  answeredRow("room:8801", "oc", "from_oc_to_jake_12.md", 7200, {tag: "D1", text: "Land the toast before or after phase evidence?"},
    {by: "jake", disposition: "done", ts: ago(600), text: "After. Phase evidence rides the restart.\nThe toast only needs the frame."}),
  answeredRow("room:8802", "eng_cc1", "from_eng_cc1_to_jake_5.md", 9000, {tag: "A1", text: "Reload the cockpit once the push lands."},
    {by: "oc", disposition: "withdrawn", ts: ago(1800), text: "Moot: the page reloads itself on a boot change."}),
];

// Transcript lines in the vendor's own JSONL shape (Claude): {type, message:{role, content[]}, timestamp}.
let txCursor = 0;
const txLine = (o) => Object.assign({uuid: "u" + (++txCursor), timestamp: now()}, o);
const transcript = {
  c1: [],   // the room chair: empty until it is spawned, then its walk shows up here as it happens
  eng_cc1: [
    txLine({type: "user", timestamp: ago(4000), message: {role: "user", content: [{type: "text", text: "HARNESS_tsar S1 — CC1. Build the Phase 1 daemon under room\\. Read-only over today's harness."}]}}),
    txLine({type: "assistant", timestamp: ago(3990), message: {role: "assistant", content: [{type: "text", text: "Booting tsar, declaring as eng_cc1, then reading p4 and the handoff."}]}}),
    txLine({type: "assistant", timestamp: ago(3980), message: {role: "assistant", content: [{type: "tool_use", id: "toolu_1", name: "Bash", input: {command: "ls c:/projects/sample/claude-relay/", description: "List relay arcs"}}]}}),
    txLine({type: "user", timestamp: ago(3975), message: {role: "user", content: [{type: "tool_result", tool_use_id: "toolu_1", content: "Alpha_Updates\nBeta_morningreport\nSpare_Board\nHARNESS_tsar\nSpare_Arc\n… 27 folders"}]}}),
    txLine({type: "assistant", timestamp: ago(3900), message: {role: "assistant", content: [{type: "text", text: "27 arcs. Ingestion walks every `inbox\\` and `read\\`, parses the `---` header, and treats the `.read` markers as read receipts."}]}}),
    txLine({type: "assistant", timestamp: ago(3800), message: {role: "assistant", content: [{type: "tool_use", id: "toolu_2", name: "Write", input: {file_path: "C:\\projects\\sample\\tsar\\room\\ingest.py", content: "# ingest.py — relay folders to events\n..."}}]}}),
    txLine({type: "user", timestamp: ago(3795), message: {role: "user", content: [{type: "tool_result", tool_use_id: "toolu_2", content: "File created successfully at: C:\\projects\\sample\\tsar\\room\\ingest.py"}]}}),
  ],
  eng_cc2: [
    txLine({type: "user", timestamp: ago(3000), message: {role: "user", content: [{type: "text", text: "HARNESS_tsar S1 — CC2. Build the cockpit page."}]}}),
    txLine({type: "assistant", timestamp: ago(2990), message: {role: "assistant", content: [{type: "text", text: "Reading p4 §5 twice, then writing room.js."}]}}),
  ],
  oc: [
    txLine({type: "user", timestamp: ago(7000), message: {role: "user", content: [{type: "text", text: "HARNESS_tsar S1 — OC. Orchestrate Phase 1."}]}}),
  ],
};
const liveLines = [
  () => txLine({type: "assistant", message: {role: "assistant", content: [{type: "tool_use", id: "t" + txCursor, name: "Bash", input: {command: "python -m pytest room/ -q", description: "Run the daemon tests"}}]}}),
  () => txLine({type: "user", message: {role: "user", content: [{type: "tool_result", tool_use_id: "t" + txCursor, content: "12 passed in 0.41s"}]}}),
  () => txLine({type: "assistant", message: {role: "assistant", content: [{type: "text", text: "Green. Next: the SSE endpoint with the 15 s heartbeat comment."}]}}),
  () => txLine({type: "assistant", message: {role: "assistant", content: [{type: "tool_use", id: "t" + txCursor, name: "Edit", input: {file_path: "C:\\projects\\sample\\tsar\\room\\server.py", old_string: "pass", new_string: "yield ': heartbeat\\n\\n'"}}]}}),
  () => txLine({type: "user", message: {role: "user", content: [{type: "tool_result", tool_use_id: "t" + txCursor, content: "The file has been updated."}]}}),
];

// Shapes mirror the live daemon: arcs are objects, board is {dir, error, sections, boards[]},
// usage carries a number nothing measured and says so.
const state = () => ({
  boot_id: BOOT, now: now(), cursor: seq, room_id: "tsar", room_arc: ARC,
  // ARC2 is a retired arc: it kept `read\` and lost `inbox\`, so it is readable but NOT writable.
  // The broadcast picker must not offer it; the header picker still may.
  arcs: [{arc: ARC, files: events.filter((e) => e.arc === ARC).length, events: events.filter((e) => e.arc === ARC).length, latest_ts: now(), writable: true, supersede_target: supersedeTarget(ARC)},
         {arc: ARC2, files: 1, events: 1, latest_ts: ago(1500), writable: false, supersede_target: supersedeTarget(ARC2)}],
  roster, board: {dir: "c:\\projects\\sample\\claude-hooks\\boards", error: null, sections: ["built", "tobuild", "deferred", "skipped"], boards: [board]}, desk,
  tests,
  // room.toml's seat profiles as Settings > Roles shows them (roomconfig): each role's colour, which the Roster and the
  // Huddle paint with (tiles.roleColor).
  config: {roles: {OC: {name: "Orchestrator", color: "#9b6bff"}, CC: {name: "Coordinator", color: "#e3b62b"}}},
  reviews: {
    due: [
      {path: "C:\\projects\\sample\\tsar\\web\\panels\\chair.js", file: "chair.js", seat: "eng_cc2", reviewer: "rev_cx3", queued_at: ago(930)},
      {path: "C:\\projects\\sample\\tsar\\room\\activity.py", file: "activity.py", seat: "eng_cc1", queued_at: ago(1800)},
      {path: "C:\\projects\\sample\\tsar\\web\\room.css", file: "room.css", seat: "rev_cx2", queued_at: ago(2600)},
    ],
    completed: [
      {path: "C:\\projects\\sample\\tsar\\room\\occupancy.py", file: "occupancy.py", reviewed_at: ago(1200)},
      {path: "C:\\projects\\sample\\tsar\\room\\state.py", file: "state.py", reviewed_at: ago(2900)},
      {path: "C:\\projects\\sample\\tsar\\web\\panels\\screen.js", file: "screen.js", reviewed_at: ago(4100)},
    ],
  },
  usage: {error: "no live usage source in Phase 1", carried: {seven_day: 0.76, five_hour: 0.11, read_at: "2026-09-20 20:18 ET", source: "cc's live read, carried by the S2 handoff; NOT measured by this daemon"}, seven_day: null, five_hour: null},
  errors: {},
});

// The daemon's rule (eng_cc1, writes.supersede_target; oc's ruling in _69): a broadcast supersedes only
// The owner's newest from_jake_to_all_ on that arc. A Desk answer, however new, is never the target.
function supersedeTarget(arc) {
  let best = null;
  for (const e of events) {
    const m = e.arc === arc && String(e.id).match(/\/(from_jake_to_all_(\d+)\.md)$/);
    if (m && (!best || Number(m[2]) > best.n)) best = {file: m[1], n: Number(m[2])};
  }
  return best ? best.file : null;
}

function matchQuery(path) {
  const u = new URL(path, "http://fixtures/");
  return {path: u.pathname, q: u.searchParams};
}
const delay = (ms) => new Promise((r) => setTimeout(r, ms));

// The Project map's tree and git views (room/projectmap.py), shaped like /api/projectmap?view=tree|git.
// room/progress.py's card: ten rings, one over its goal, long labels. `pct` is the room's whole-number 0..100 (half up).
const PROGRESS_RINGS = [["Phase 1", 40, 40], ["Phase 2", 18, 24], ["Phase 3", 7, 30], ["Number of Boogers", 1234, 5000], ["Landed this week", 12, 10],
  ["Observed on the installed tip", 0, 8], ["Phase 7", 33, 99], ["Gated", 5, 6], ["Deferred with trigger", 2, 3], ["Phase 10", 1, 100]];
// &progress=N (1..10) opens the Progress tab with the first N rings, for a screenshot of the card at its real size.
const progressN = Math.min(10, Math.max(1, Number(new URLSearchParams(location.search).get("progress")) || 10));
if (new URLSearchParams(location.search).has("progress")) {
  for (const key of ["*", ARC]) try { localStorage.setItem("tsar.lists.view." + key, JSON.stringify({tab: "progress", listId: null, itemKey: null})); } catch (_) {}
}
const progressCard = () => ({arc: ARC, title: "P36 build progress", by: "oc", event: "fx-progress", seq: 1, rings: PROGRESS_RINGS.slice(0, progressN).map(([label, current, goal]) =>
  ({label, current, goal, pct: Math.min(100, Math.max(0, Math.floor((current / goal) * 100 + 0.5))), over: current > goal}))});
const nFiles = (dir, n) => Array.from({length: n}, (_, i) => ({path: `${dir}/file${String(i).padStart(2, "0")}.py`, mark: ""}));
const PROJECTMAP_FILES = [{path: "AGENTS.md", mark: ""}, {path: "room/server.py", mark: "M"}, {path: "room/tests/test_x.py", mark: ""},
  {path: "web/panels/new view.js", mark: "??"},
  ...nFiles("dense", 14),                                   // a folder with many direct files
  ...nFiles("cols12", 12), ...nFiles("cols13", 13), ...nFiles("cols25", 25),   // the chunking cases (1 column; 7+6; 9+9+7)
  {path: "dup/a/same.py", mark: ""}, {path: "dup/b/same.py", mark: ""},                     // one basename in two folders
  {path: "odd/<b onclick=x>\"q'.py", mark: "M"}, {path: "odd/a-very-long-file-name-that-has-to-be-cut-with-an-ellipsis-to-fit.py", mark: ""}];
const PROJECTMAP = {
  tree: {files: PROJECTMAP_FILES, count: PROJECTMAP_FILES.length, changed: PROJECTMAP_FILES.filter((f) => f.mark).length, errors: []},
  git: {worktrees: [
    {path: ".", branch: "main", detached: false, flags: [], head: "224004d0000000000000000000000000000000aa", subject: "frame: pop-outs", time: Math.floor(Date.now() / 1000) - 600},
    {path: "_scratch/wt/projmap", branch: "", detached: true, flags: [], head: "d562eb30000000000000000000000000000000bb", subject: "codemap: oc#57", time: Math.floor(Date.now() / 1000) - 90000}],
  graph: "* 224004d (HEAD -> main) frame: pop-outs\n* d562eb3 codemap: oc#57\n", errors: []},
};

// The Project map's diff view (oc#148): one changed file with a context, an added and a removed line, a binary file and
// an omitted untracked count. The snapshot moves when a test posts a comment against a stale one (`staleSnapshot`).
const DIFF = {files: [
  {path: "room/server.py", binary: false, hunks: [{header: "@@ -10,3 +10,4 @@", lines: [
    {k: " ", n: 10, t: "def handler():"}, {k: "-", n: null, t: "    return 0"}, {k: "+", n: 11, t: "    return 1"},
    {k: "+", n: 12, t: "    # a new comment"}, {k: " ", n: 13, t: "    done()"}]}]},
  {path: "web/logo.bin", binary: true, hunks: []}], untracked_omitted: 2, truncated: false, errors: []};
let snapshotVersion = 1;
const DIFF_SNAPSHOT = () => `fixture-snapshot-${snapshotVersion}`;
// oc#177: two open lists, one per arc, in the shape of room/lists.py rows. The first list's second item has no link and its
// third has a hostile one, which the tool would have refused: the card must draw no button for either.
const listItem = (key, lede, extra = {}) => ({key, lede, description: "", links: [], state: "open", comment: "", ...extra});
const LISTS = [
  {id: "Lfix0001", arc: ARC, title: "Jobs to apply to", by: "eng_cc5", event: "room:9401", items: [
    listItem("j1", "Staff Engineer, Acme", {description: "Remote, platform team.", links: [{label: "Apply", url: "https://example.com/jobs/1"}]}),
    listItem("j2", "Principal Engineer, Globex", {description: "No link on this one."}),
    listItem("j3", "Architect, Initech", {description: "Hostile link.", links: [{label: "", url: "javascript:alert(1)"}]})]},
  {id: "Lfix0002", arc: ARC, title: "Repos to audit", by: "oc", event: "room:9402", items: [listItem("r1", "tsar"), listItem("r2", "claude-hooks")]},
  {id: "Lfix0003", arc: ARC2, title: "Board cleanup", by: "oc", event: "room:9403", items: [listItem("b1", "Close stale rows")]},
];
const listRows = (arc) => LISTS.filter((l) => !arc || l.arc === arc).map((l) => ({...structuredClone(l), counts: ["complete", "defer", "dismiss", "open"]
  .reduce((n, s) => ({...n, [s]: l.items.filter((i) => i.state === s).length}), {})}));
const DIRECTIVES = {orders: [{key: "o1", no: "SO1", text: "Nothing existing is sacred.", owner: "", by: "oc"}], goals: [{key: "g1", no: "G2", text: "Finish P21", owner: "engi5", by: "oc"}],
  closed: [{key: "g0", no: "G1", text: "Ship the SOP card", owner: "", by: "oc"}]};   // closed: goals the Orch marked done, kept for the owner to remove
const directiveView = () => ({arc: "HARNESS_tsar", orders: structuredClone(DIRECTIVES.orders), goals: structuredClone(DIRECTIVES.goals), closed: structuredClone(DIRECTIVES.closed), bytes: 300, bound: 8192});
let listFail = null;                                                   // a test's way of making the next mark refuse
export const failNextMark = (message) => { listFail = message; };
export const publishList = (list) => {                                  // a chair publishes: the log event a page hears live
  LISTS.unshift({event: `room:${9500 + LISTS.length}`, by: "eng_cc5", ...list});
  driven?.append({id: LISTS[0].event, seq: ++seq, ts: now(), arc: list.arc, from: "eng_cc5", to: ["room"], kind: "system", body: "list published: " + list.title,
    meta: {event: "list", op: "publish", id: list.id, title: list.title, items: list.items, chair: "eng_cc5"}});
};
export const moveDiff = () => { snapshotVersion++; };                 // a test's way of changing the diff under an open modal

// The Project map's Code view is the schema-2 document (room/codemap_graph.py): the shared test fixture, read when asked.
const CODEMAP_URL = "/web/tests/fixtures/codemap_v2.json";

export async function get(path) {
  await delay(120);
  const {path: p, q} = matchQuery(path);
  if (p === "/api/rooms") return {current: new URLSearchParams(location.search).get("as") === "steward" ? "steward" : "tsar",    // &as=steward: the Steward window
                                  rooms: structuredClone(ROOMS), steward: "about:blank", steward_room: "about:blank"};   // a frame that loads nothing, so the page console stays clean with no Steward up
  if (p === "/api/state") return state();
  if (p === "/api/push/status") {        // P36-26 C: this room's broker control view. A page test sets globalThis.__fixturePush to a function returning the answer; the default is a quiet observed room
    globalThis.__pushReads = (globalThis.__pushReads || 0) + 1;
    return globalThis.__fixturePush ? globalThis.__fixturePush() : {state: "observed", reason: null, age_s: 0, room_id: "tsar", asks: {},
      data: {room_id: "tsar", broker_now: Date.now() / 1000, grant: null, pending: []}};
  }
  if (p === "/api/steward/pushlog") {      // P38-1 Piece 1: the Steward's all-room push log. A page test sets globalThis.__fixturePushLog to a function returning the answer (or throwing); the default is two sampled rooms and two rows
    if (globalThis.__fixturePushLog) return globalThis.__fixturePushLog();
    const at = Date.now() / 1000;
    return {cut: 0, limit: 200, rooms: [{room: "tsar", sampled_at: at - 20, rows: 2, more: 0}, {room: "website", sampled_at: at - 20, rows: 0, more: 0}],
      rows: [{id: "r2", ts: new Date().toISOString(), room: "tsar", status: "pushed", chair: "dsk", destination: "origin/main", ref: "refs/heads/main", commit_oid: "abcdef0123456789abcdef0123456789abcdef01"},
             {id: "r1", ts: new Date().toISOString(), room: "tsar", status: "pushed", chair: "dsk", destination: "origin/main", ref: "refs/heads/main", commit_oid: "0123456789abcdef0123456789abcdef01234567"}]};
  }
  if (p === "/api/phases") return structuredClone(PHASES);
  if (p === "/api/spawns") return spawnReport();
  if (p === "/api/approvals/overrules") return {approvals: [], answered: [], due: 0};   // no permission calls in the fixture room
  if (p === "/api/codemap") return (await fetch(CODEMAP_URL)).json();
  if (p === "/api/projectmap" && q.get("view") === "diff") {           // oc#148: the diff of one worktree, and who a comment reaches
    const wt = q.get("worktree");
    if (!PROJECTMAP.git.worktrees.some((w) => w.path === wt)) throw new Error(`/api/projectmap: ${JSON.stringify(wt)} is not a worktree of this repo`);
    return structuredClone({worktree: wt, chair: wt === "." ? null : "eng_cc1", ...DIFF, snapshot: DIFF_SNAPSHOT()});
  }
  if (p === "/api/projectmap") {
    if (!PROJECTMAP[q.get("view")]) throw new Error(`/api/projectmap: view must be one of tree, git, got ${JSON.stringify(q.get("view"))}`);
    return structuredClone(PROJECTMAP[q.get("view")]);
  }
  if (p === "/api/stream") {
    if (q.has("id")) {
      const hit = [...OLDER, ...ARCHIVE, ...events].find((e) => e.id === q.get("id"));
      if (!hit) throw new Error(`not found: no event ${q.get("id")} in the room log`);
      return {boot_id: BOOT, event: structuredClone(hit)};
    }
    const limit = Number(q.get("limit") || 500);
    let out = [...ARCHIVE, ...events];
    if (q.get("arc")) out = out.filter((e) => e.arc === q.get("arc"));
    if (q.get("from")) out = out.filter((e) => e.from === q.get("from"));
    if (q.get("kind")) out = out.filter((e) => e.kind === q.get("kind"));
    if (q.get("q")) { const s = q.get("q").toLowerCase(); out = out.filter((e) => [e.subject, e.body, e.from, (e.to || []).join(" ")].join("\n").toLowerCase().includes(s)); }
    if (q.has("before")) {
      const before = Number(q.get("before"));
      out = out.filter((e) => e.seq < before).slice(-limit);
      return {boot_id: BOOT, cursor: out.length ? out[0].seq : before, before, events: out, more: out.length >= limit};
    }
    const since = Number(q.get("since") || 0);
    out = out.filter((e) => e.seq > since).slice(0, limit);
    return {boot_id: BOOT, cursor: out.length ? out[out.length - 1].seq : since, events: out};
  }
  const m = p.match(/^\/api\/chair\/([^/]+)\/transcript$/);
  if (m) {
    const chair = decodeURIComponent(m[1]);
    if (chair === "qca_cc") throw new Error("no transcript: chair qca_cc is vacant (no session id declared)");
    // The page asks by session_id (names are not unique); the daemon resolves it to the chair. So do we.
    const inst = (roster.find((r) => r.session_id && r.session_id === chair) || {}).instance || chair;
    const lines = transcript[inst];
    if (!lines) throw new Error(`no transcript: unknown chair '${chair}'`);
    const since = Number(q.get("since") || 0), limit = Number(q.get("limit") || 200);
    const out = lines.slice(since, since + limit);
    return {cursor: since + out.length, session_id: (roster.find((r) => r.instance === inst) || {}).session_id || "", lines: out};
  }
  if (p === "/api/lists") return {arc: q.get("arc") || "", lists: listRows(q.get("arc"))};
  if (p === "/api/progress") return {arc: q.get("arc") || "", progress: progressCard()};
  if (p === "/api/directives") return {...directiveView(), arc: q.get("arc")};
  if (p === "/api/huddle/cross") return {arc: q.get("arc"), sends: structuredClone(crossSends)};      // the Steward room's sends and the replies it grouped
  if (p === "/api/huddle") return {members: huddleMembers.slice(), events: events.filter((e) => e.meta?.huddle && e.arc === q.get("arc")).slice(-200)};
  if (p === "/api/desk/answered") {
    if (!q.get("arc")) throw new Error("refused: arc is required");
    const rows = ANSWERED.filter((r) => r.arc === q.get("arc"));
    return {arc: q.get("arc"), total: rows.length, answered: structuredClone(rows)};
  }
  if (p === "/api/away") {             // room/away.py's shape: no marker is a first look; any marker gets one of each kind
    const watermark = {rowid: 900, at: ago(0)};
    if (!q.get("since")) return {arc: q.get("arc"), watermark, since: null, kinds: null};
    const line = (id, text, go) => ({id, ts: ago(300), text, go});
    const moves = Array.from({length: 20}, (_, i) => line(`room:fixture-8${i}`, `board done eng_cc5#${i}: item ${i}`, "board"));
    return {arc: q.get("arc"), watermark, since: {rowid: Number(q.get("since")), at: q.get("at")}, kinds: {
      desk: {count: 1, lines: [line("room:fixture-801", "oc: Approve the away list?", "desk")]},
      tests: {count: 1, lines: [line("test:room.writes", "writes: 13 of 14 passed", "tests")]},
      board: {count: 23, lines: moves},
      failures: {count: 1, lines: [line("room:fixture-802", "eng_cc1 generation 3: its spawn was abandoned", "roster")]},
    }};
  }
  if (p === "/api/conversation") {     // room/server.py _conversation over these events: oc is the one OC holder
    const arc = q.get("arc"), limit = Number(q.get("limit") || 50), before = q.get("before");
    const conv = events.filter((e) => selects(e, arc, "oc"));
    const upto = before ? conv.findIndex((e) => e.id === before) : conv.length;
    if (upto < 0) throw new Error(`before ${JSON.stringify(before)} is not one of oc's Conversation events in ${arc}`);
    const got = conv.slice(0, upto).slice(-limit), more = upto > got.length;
    return {identity: {arc, seat: "OC", chair: "oc"}, events: got, older_before: more && got.length ? got[0].id : null, more};
  }
  if (p === "/api/guests") {                        // room/guests.py rows(): three live guests and a revoked one, which no card shows (oc#223)
    const row = (name, unread, last_seen, revoked = false) => ({name, revoked, unseated: false, added: 1790000000, unread, last_seen});
    return {guests: [row("chatgpt", 0, null), row("cowork", 2, 1790000100), row("cursor", 1, null), row("oldapp", 0, null, true)]};
  }
  throw new Error(`fixtures: no GET for ${p}`);
}

// The test board: what room.testrun and web/tools/testboard.mjs write, one row per test file. One red
// suite and one the daemon could not read, so both failure renders are always on screen in fixtures.
const tests = [
  {suite: "room.bridge", section: "room", label: "bridge", passed: 27, total: 27, ok: true, ran_at: ago(240),
    checkout: "C:\\projects\\sample\\tsar\\_scratch\\wt\\eng_cc2", revision: "198c48b9ee73992001a385c2cca8a8a047ce69b1", dirty: true,
    stale: "ran in another checkout: C:\\projects\\sample\\tsar\\_scratch\\wt\\eng_cc2"},
  {suite: "room.spawn", section: "room", label: "spawn", passed: 19, total: 19, ok: true, ran_at: ago(240),
    checkout: "C:\\projects\\sample\\tsar", revision: "1d09332f0b1a0e0f3c8f1e0d5a7c2b9e4d6f8a10", dirty: false},
  {suite: "room.writes", section: "room", label: "writes", passed: 13, total: 14, ok: false, ran_at: ago(600)},
  {suite: "room.shim", section: "room", label: "shim", passed: 6, total: 6, ok: true, ran_at: ago(3600)},
  {suite: "web.cockpit_walk", section: "web", label: "cockpit_walk", passed: 19, total: 19, ok: true, ran_at: ago(900)},
  {suite: "web.broadcast_supersede", ok: false, error: "unreadable: Expecting value: line 1 column 1"},
];

// ---------------- Phase 2: the ledger, the spawn, and one chair walking all six observations ----------------
// Mirrors canon/phases.json's shape (oc, 06:53): observations[] per phase, no prose `walk`, `passed` append-only.
const PHASES = {
  _README: ["fixture copy of canon/phases.json's shape; status is derived, never stored"],
  phases: [
    {id: 1, name: "The cockpit over today's harness", observations: ["The owner opens one window", "Sees the stream", "Sees the roster with busy/idle", "Sees a board", "Sees the Desk", "Sees one seat's transcript live", "Sends one broadcast and a seat wakes"]},
    {id: 2, name: "One chair in the room, lane T, beside the live relay", observations: ["Chair spawned from the cockpit", "A cockpit message wakes it while idle", "An order reaches it mid-turn", "A Write outside its tree escalates to @OC and is answered", "AskUserQuestion is denied and the seat asks the room", "The chair dies and is resumed"],
      gated: [{key: "oc#901", name: "Fixture gated row <b>one</b>", trigger: "a fixture trigger fires"},
        {key: "eng_cc9#902", name: "Fixture gated row two", trigger: "The owner asks for it"}]},
    {id: 3, name: "The second vendor and the second chair", observations: ["A two-chair exchange", "One approval per vendor", "One role denial"]},
    {id: 4, name: "The room replaces the relay", observations: ["A full working session with no relay file written"]},
  ],
  passed: [{phase: 1, at: "2026-09-21T02:21:07Z", at_et: "2026-09-20 22:21:07 ET", by: "oc", evidence: "HARNESS_tsar/from_jake_to_all_007.md"}],
  observed: [
    {phase: 2, observation: "Chair spawned from the cockpit", at: ago(4200), by: "oc", evidence: "room:12 chair appeared in the live roster (HARNESS_tsar/from_oc_to_jake_12.md)"},
    {phase: 2, observation: "A cockpit message wakes it while idle", at: ago(3900), by: "oc", evidence: "room:999 message and wake receipt"},
    {phase: 2, observation: "An order reaches it mid-turn", at: ago(3600), by: "oc", evidence: "room:fixture-203 order delivered during work"},
    {phase: 2, observation: "A Write outside its tree escalates to @OC and is answered", at: ago(3300), by: "oc", deferred: true, evidence: "fixture deferral proves the distinct tracker state"},
  ],
};

// The evidence above cites room:12, older than anything the fixture Stream loads, and room:999, which no log holds. Only
// /api/stream?id= reaches room:12, as on the daemon, whose store holds the whole replayed log (phase 14).
const OLDER = [{seq: 12, id: "room:12", ts: ago(86400), arc: ARC, kind: "report", from: "oc", to: ["jake"], subject: "", attachments: [],
  read_by: [], refs: [], meta: {}, source: {type: "room"},
  body: "Chair c1 is in the live roster.\n\n" + Array.from({length: 40}, (_, i) => `· check ${i + 1}: seen in /api/state`).join("\n") + "\n\nEND OF EVIDENCE"}];

// 600 older reports, seq 1000-1599, below every page that starts at cursor-2000, so Messages has an older page to
// load and a search has something only the server can find (the oldest). The newest carries the refs a jump
// resolves four ways: room:1598 held, room:12 by id, room:999 not in the log, and a relay file, not a room event.
const ARCHIVE = Array.from({length: 600}, (_, i) => ({seq: 1000 + i, id: `room:${1000 + i}`, ts: ago(172800 - i * 60), arc: ARC,
  kind: "report", from: "archivist", to: ["oc"], subject: "", attachments: [], read_by: [], meta: {}, source: {type: "room"},
  refs: i === 599 ? ["room:1598", "room:12", "room:999", relayId(ARC, "oc", "eng_cc1", 7)] : [],
  body: i === 0 ? "The oldest archived report." : i === 599 ? "Archived report citing four refs." : `Archived report ${i}.`}));

// A room-native event: id room:<n>, source.type room, same shape as a relay event otherwise (eng_cc1, C4).
function roomEv(o) {
  seq++;
  return Object.assign({seq, id: `room:${seq}`, ts: now(), arc: ARC, kind: "say", subject: "", body: "", attachments: [], read_by: [], refs: [], meta: {},
                        source: {type: "room"}}, o);
}
function emitRoom(e) { events.push(e); driven?.append(e); return e; }
// rev_cx2's recorded log joins the fixture stream with fresh seqs; its ids and times are the generated ones.
for (const e of CODEX_EVENTS) events.push(roomEv(structuredClone(e)));
const c1 = () => roster.find((r) => r.instance === "c1");
function setChair(patch) { Object.assign(c1(), patch, {last_event_age_s: 0}); driven?.emit("roster", roster); }
const later = (ms, fn) => setTimeout(fn, ms);

// POST /api/chair/spawn (oc#242, room/spawnjobs.py): after its own checks the POST ADMITS the start and answers {accepted}; the
// outcome is one spawn_result event and a row in GET /api/spawns. A page load is a fresh module, so a job that must survive
// "a reload" is seeded from the URL: ?spawnstate=running (finishes after 5 s, long enough for a test to start a second one against it) | interrupted (a restart killed it).
// The branch comes from ?spawn=ok (default) | terminal | refuse | mute | slow (never finishes).
// `ok` echoes what the daemon sends since oc#16 b2, a headless chair with no window (spawn.py); `terminal` is the
// diagnostic WT-pane spawn. `mute` is the signature defect on purpose: an ok result that says nothing was done.
const spawnJobs = {};                       // chair -> the GET /api/spawns row
let spawnCount = 0;
function endSpawn(row, outcome) {
  Object.assign(row, {state: "done", finished: now()}, outcome);
  const {id, chair, verb, ok, status, error, detail, echo} = row;
  emitRoom(roomEv({from: "room", to: ["room"], kind: "system", meta: {event: "spawn_result", id, chair, verb, ok, status, error, detail, echo},
                   body: `seat-spawn result ${chair}: ${ok ? "ok" : `${error}: ${detail}`}`}));
}
function runSpawn(row, resume, mode) {
  const wt = mode === "terminal", r = c1();
  if (mode === "refuse") return endSpawn(row, {ok: false, status: 400, error: "refused", detail: "hook missing: C:\\projects\\sample\\tsar\\room\\hook_pretooluse.py", echo: {}});
  if (mode === "mute") return endSpawn(row, {ok: true, echo: {}});
  if (resume && !r.session_id) return endSpawn(row, {ok: false, status: 409, error: "refused", detail: `chair ${row.chair} has no session to resume`, echo: {}});
  const session_id = resume ? r.session_id : "c1c1c1c1-" + Math.random().toString(16).slice(2, 6) + "-4000-8000-" + Math.random().toString(16).slice(2, 14).padEnd(12, "0");
  const pid = 70000 + Math.floor(Math.random() * 9000), child_pid = pid + 17;
  setChair({state: "idle", status: "idle", can: [], session_id, pid, name: "c1"});
  emitRoom(roomEv({from: "c1", to: ["room"], kind: "system", meta: {event: resume ? "resume" : "spawn"}, body: `${wt ? "pane up in Terminal window 'room'" : "up headless"}, session ${session_id.slice(0, 8)}`}));
  endSpawn(row, {ok: true, echo: {chair: "c1", action: resume ? "resume" : "spawn", generation: 1, pid, child_pid, wt_window: wt ? "room" : null, session_id, at: now()}});
}
function spawnChair(body) {
  const unknown = Object.keys(body || {}).filter((k) => !["chair", "resume"].includes(k));
  if (unknown.length) throw new Error(`bad request: /api/chair/spawn does not handle ${JSON.stringify(unknown)}`);
  const r = c1(); if (!r || r.instance !== body.chair) throw new Error(`not found: no room chair '${body.chair}'`);
  if (spawnJobs.c1?.state === "running") throw new Error("already starting");
  const mode = new URLSearchParams(location.search).get("spawn") || "ok", resume = !!body.resume, verb = resume ? "resume" : "spawn";
  const row = {id: `Sfix${++spawnCount}`, chair: "c1", verb, at: now(), state: "running"};
  spawnJobs.c1 = row;
  emitRoom(roomEv({from: "room", to: ["room"], kind: "system", meta: {event: "spawn_accepted", id: row.id, chair: "c1", verb}, body: `seat-spawn accepted c1: ${verb} ${row.id}`}));
  if (mode !== "slow") later(700, () => runSpawn(row, resume, mode));
  return {accepted: row.id, chair: "c1", verb};
}
const spawnSeed = new URLSearchParams(location.search).get("spawnstate");
if (spawnSeed === "running") {
  spawnJobs.c1 = {id: "Sfixrun", chair: "c1", verb: "spawn", at: now(), state: "running"};
  later(5000, () => runSpawn(spawnJobs.c1, false, "ok"));
} else if (spawnSeed === "interrupted") spawnJobs.c1 = {id: "Sfixint", chair: "c1", verb: "spawn", at: ago(30), state: "interrupted"};
function spawnReport() {
  const latest = structuredClone(spawnJobs);
  for (const row of Object.values(latest)) delete row.chair;      // the daemon's rows carry the chair as their key
  return {running: Object.values(spawnJobs).filter((j) => j.state === "running").map(({chair, id, verb, at}) => ({chair, id, verb, since: at})), latest};
}

// POST /api/say. A say wakes an idle chair; an order reaches it mid-turn, and then the fixture plays the
// rest of the walk: an escalation to @OC answered, a denied AskUserQuestion, then the chair dies.
let huddleMembers = [];                     // POST /api/huddle: the arc's ticked chairs; the owner is implicit
const crossSends = [{id: "h-aaaaaaaaaaaa", created: Date.now() / 1000 - 600, arc: ARC, local: ["oc"],      // POST /api/huddle/cross adds to the front
  rooms: [{room: "tsar", address: "oc@harness_tsar", state: "queued"}],
  replies: [{id: "room:9001", from: "oc@harness_tsar", body: "[huddle h-aaaaaaaaaaaa | jake, oc, oc@harness_tsar | reply to oc@steward]\nOn it."}]}];
function sayToChair(body) {
  const unknown = Object.keys(body || {}).filter((k) => !["chair", "kind", "body", "arc"].includes(k));
  if (unknown.length) throw new Error(`bad request: /api/say does not handle ${JSON.stringify(unknown)}`);
  if (body.chair === "huddle") {              // room/huddle.py: the stored `to` is the owner plus the literal member ids, meta.huddle, a prefixed body
    if (!huddleMembers.length) throw new Error("refused: the huddle has no members; tick a chair first");
    const to = huddleMembers.slice();         // the sender is left out of `to`, so the owner's own send omits jake
    const e = emitRoom(roomEv({from: "jake", to, kind: "say", huddle: true, meta: {huddle: true}, subject: body.body.slice(0, 120),
                               body: `[huddle with jake, ${to.join(", ")}: reply with to="huddle"]\n${body.body}`}));
    return {seq: e.seq, to, kind: "say"};
  }
  if (!["say", "order"].includes(body.kind)) throw new Error(`bad request: kind must be say or order, got ${JSON.stringify(body.kind)}`);
  const r = roster.find((row) => row.origin === "room" && row.instance === body.chair);
  if (!r) throw new Error(`not found: no room chair '${body.chair}'`);
  const e = emitRoom(roomEv({from: "jake", to: [body.chair], kind: body.kind, subject: body.body.slice(0, 120), body: body.body}));
  if (body.chair !== "c1") return {seq: e.seq, to: [body.chair], kind: body.kind};
  if (body.kind === "say") {
    later(900, () => { setChair({state: "busy", status: "busy"});
      emitRoom(roomEv({from: "c1", to: ["jake"], kind: "say", refs: [e.id], body: "Awake. Reading the room, then starting on the brief."})); });
  } else {
    later(900, () => emitRoom(roomEv({from: "c1", to: ["jake"], kind: "report", refs: [e.id], body: "Order received mid-turn; switching to it now."})));
    later(2500, () => {
      emitRoom(roomEv({from: "c1", to: ["room"], kind: "tool_call", subject: "Write: C:\\projects\\sample\\tsar\\room\\server.py", body: "```\n{\"name\":\"Write\",\"input\":{\"file_path\":\"C:\\\\projects\\\\sample\\\\tsar\\\\room\\\\server.py\"}}\n```"}));
      setChair({state: "waiting-approval", status: "waiting-approval"});
      const ask = emitRoom(roomEv({from: "c1", to: ["@OC"], kind: "ask", meta: {event: "escalate", rung: "L2"}, body: "- D1: allow Write to C:\\projects\\sample\\tsar\\room\\server.py? It is outside c1's tree."}));
      later(2000, () => { emitRoom(roomEv({from: "oc", to: ["c1"], kind: "answer", refs: [ask.id], body: "- D1: denied. server.py is eng_cc1's; write your change to your own tree and report it."}));
        setChair({state: "busy", status: "busy"}); });
    });
    later(6500, () => {
      emitRoom(roomEv({from: "c1", to: ["room"], kind: "system", meta: {event: "deny", rule: "builtin.ask_user_question", reason: "ROOM: ask @OC with room.ask, or jake for a decision"}, body: "AskUserQuestion"}));
      emitRoom(roomEv({from: "c1", to: ["jake"], kind: "ask", body: "- D1: should the new endpoint live under /api/chair or /api/room?"}));
    });
    later(9500, () => { setChair({state: "vacant", status: "vacant", pid: null, can: ["resume"]});
      emitRoom(roomEv({from: "c1", to: ["room"], kind: "system", meta: {event: "death"}, body: "the vendor exited (code 1); the pane closed"})); });
  }
  return {seq: e.seq, to: [body.chair], kind: body.kind};
}

let driven = null;
let attachmentSeq = 0;
export async function upload(path, blob) {
  const {path: endpoint} = matchQuery(path);
  if (endpoint !== "/api/attachment" || !(blob instanceof Blob)) throw new Error("fixture upload: expected /api/attachment and raw file bytes");
  return {id: `fixture-attachment-${++attachmentSeq}`};
}
export async function post(path, body) {
  await delay(200);
  const {path: p} = matchQuery(path);
  if (p === "/api/guests" && body.op === "invite") {      // room/guests.py invite: the guest and its join prompt; "cursor" answers as another guest
    const guest = {name: body.name === "cursor" ? "other" : body.name, revoked: false};
    return {guest, prompt: `Run /boot tsar, then join TSaR as guest ${body.name}: FIXTURE-ONLY`};
  }
  if (p === "/api/guests" && (body.op === "unseat" || body.op === "reseat")) {      // room/server.py _guests_set: the stored row; a reseat carries the new token's fingerprint
    const unseat = body.op === "unseat";
    return {guest: {name: body.name, revoked: unseat, unseated: unseat}, fingerprint: unseat ? null : "fixture0fingerpr"};
  }
  if (p === "/api/push/extend") {      // room/push_approval.py extend: the room's echo of an added grant; globalThis.__fixtureExtend (a page test's) answers instead, and every body is kept
    (globalThis.__extendBodies ||= []).push(structuredClone(body));
    if (globalThis.__fixtureExtend) return globalThis.__fixtureExtend(body);
    return {room: "tsar", hours: body.hours, status: "extended", expires_utc: body.expires_utc + body.hours * 3600};
  }
  if (p === "/api/push/decide") {      // room/server.py _push_decide: the room's own echo; globalThis.__fixtureDecide (a page test's) answers instead, and sees each body
    (globalThis.__decideBodies ||= []).push(structuredClone(body));
    if (globalThis.__fixtureDecide) return globalThis.__fixtureDecide(body);
    return {...body, state: "confirmed", outcome: body.action === "approve" ? "approved" : "denied", ask: "room:55", publication: "published"};
  }
  if (p === "/api/rooms/create") {
    const id = body.arc || String(body.project_dir || "").split(/[\\/]/).pop().toLowerCase().replace(/[^a-z0-9]+/g, "_") || "project";
    if (ROOMS.some((r) => r.id === id)) throw new Error(body.arc ? "arc already in use" : "project folder already registered");
    const room = {id, display_name: body.display_name, project_dir: body.project_dir, arc: id,
      port: 8787 + ROOMS.length, room_home: "C:/Users/you/AppData/Local/TSaR/rooms/" + id,
      canon_foundation: body.canon_foundation || null, hidden: false, status: {up: false}};
    ROOMS.push(room);
    return {room: structuredClone(room), task_error: null};
  }
  if (p === "/api/rooms/unregister") {
    const at = ROOMS.findIndex((r) => r.id === body.id);
    if (at < 0) throw new Error("unknown room");
    if (ROOMS[at].status.up !== false) throw new Error("room is not provably down");
    return {room: structuredClone(ROOMS.splice(at, 1)[0]), note: "registration removed; files kept; the scheduled tasks' outcome is in `tasks`"};
  }
  if (p === "/api/steward/oc") {
    if (!ROOMS.some((r) => r.id === body.room)) throw new Error(`unknown room ${body.room}`);
    return {room: body.room, oc_chair: "oc", oc_pane: "a0b1c2d3-2222-4e5f-8899-aabbccddeeff", receipt: {id: "0".repeat(32)}};
  }
  if (p === "/api/rooms/hide" || p === "/api/rooms/start") {
    const room = ROOMS.find((r) => r.id === body.id);
    if (!room) throw new Error("unknown room");
    if (p.endsWith("/hide")) room.hidden = body.hidden;
    if (p.endsWith("/start")) room.status.up = true;
    return {room: structuredClone(room)};
  }
  if (p === "/api/broadcast") {
    if (!body.body || !body.body.trim()) throw new Error("bad request: empty body");
    const arc = body.arc || ARC;
    // The daemon resolves the supersede target from disk and echoes back what it wrote.
    let supersedes = null;
    if (body.supersedes) {
      supersedes = supersedeTarget(arc);
      if (!supersedes) throw new Error(`nothing to supersede: no from_jake_to_all_ file exists in ${arc}`);
    }
    ownerSeq++;
    const to = body.target || "all";
    const e = ev({arc, from: "jake", to: [to], kind: body.kind || "report", subject: body.body.split("\n")[0].slice(0, 120), body: body.body});
    e.id = `relay:${arc}/from_jake_to_${to}_${String(ownerSeq).padStart(3, "0")}.md`;
    e.seq_in_file = ownerSeq;
    if (supersedes) e.supersedes = supersedes;
    events.push(e); driven?.append(e);
    // The seats "read" it a few seconds later: the daemon RE-PUBLISHES the same id under a new seq
    // with read_by grown. The page must swap the row in place, never show a second copy.
    const readers = roster.filter((r) => r.arc === e.arc && r.declared && (to === "all" || r.instance === to)).map((r) => r.instance);
    readers.forEach((r, i) => setTimeout(() => { const re = Object.assign({}, e, {seq: ++seq, read_by: [...e.read_by, r]}); e.read_by = re.read_by; driven?.append(re); }, 3000 + i * 2500));
    const filename = e.id.split("/").pop();
    return {path: `C:\\projects\\sample\\claude-relay\\${arc}\\inbox\\${filename}`, filename, seq: e.seq, supersedes};
  }
  if (p === "/api/desk/answer") {
    const ask = desk.find((a) => a.ask === body.ask);          // the daemon answers an ask by its log id (row 3)
    if (!ask) throw new Error(`${JSON.stringify(body.ask)} is not an ask to jake in the room log`);
    ownerSeq++;
    for (const a of body.answers || []) {
      const it = ask.items.find((i) => i.tag === a.tag);
      if (it) { it.state = a.disposition; it.answer = a.text || ""; }
    }
    ownerSeq++;
    const filename = `from_jake_to_${ask.from}_${String(ownerSeq).padStart(3, "0")}.md`;
    // An answered ask leaves the Desk once every item is closed.
    if (ask.items.every((i) => i.state !== "open")) desk.splice(desk.indexOf(ask), 1);
    driven?.emit("desk", desk);
    const e = ev({arc: ask.arc, from: "jake", to: [ask.from], kind: "answer", subject: `answer: ${body.answers.map((a) => a.tag + " " + a.disposition).join(", ")}`,
                  body: body.answers.map((a) => `- ${a.tag}: ${a.disposition}${a.text ? " — " + a.text : ""}`).join("\n")});
    e.id = `relay:${ask.arc}/${filename}`;   // a Desk answer outnumbers the last broadcast, and must never become its target
    events.push(e); driven?.append(e);
    return {ask: ask.ask, answered: body.answers.map((a, i) => `room:${9100 + ownerSeq * 10 + i}`), to: ask.from,
            relay_file: `${ask.arc}/${filename}`, filename};
  }
  if (p === "/api/chair/spawn") return spawnChair(body);
  if (p === "/api/chair/handoff/hold") {
    const row = roster.find((r) => r.origin === "room" && r.chair === body.chair);
    if (!row || row.role !== "OC" || !(row.vendor === "claude" || row.vendor === "codex"))
      throw new Error("hold not supported for this chair in v1");
    if (body.clear === true) {
      const cleared = !!row.handoff_override;
      row.handoff_override = null; driven?.emit("roster", roster);
      return {chair: row.chair, cleared};
    }
    const h = {chair: row.chair, generation: 1, session: row.session_id,
      until_turn: body.until_turn ?? null, until_pct: body.until_pct ?? null,
      expires_at: Date.now() / 1000 + 24 * 3600, by: "jake"};
    row.handoff_override = h; driven?.emit("roster", roster);
    return {hold: h, cancelled_requests: ["rq-fixture-pending"]};
  }
  if (p === "/api/say") return sayToChair(body);
  if (p === "/api/diff/comment") {                                     // oc#148: the daemon's refusals, by name
    const keys = ["arc", "worktree", "file", "line", "snapshot", "body"], extra = Object.keys(body || {}).filter((k) => !keys.includes(k));
    if (extra.length) throw new Error(`/api/diff/comment does not handle ${JSON.stringify(extra)}`);
    if (body.worktree === ".") throw new Error(`no chair is bound to ${body.worktree}; the Desk binds one when it cuts the worktree`);
    if (body.snapshot !== DIFF_SNAPSHOT()) throw new Error("the diff changed since you loaded it; reload it and comment again");
    const anchor = DIFF.files.flatMap((f) => f.hunks.flatMap((h) => h.lines.filter((l) => l.k === "+").map((l) => `${f.path}:${l.n}`)));
    if (!anchor.includes(`${body.file}:${body.line}`)) throw new Error(`${body.file}:${body.line} is not an added line of ${body.worktree}'s diff`);
    return {seq: 9990, id: "room:9990", to: ["eng_cc1"], kind: "say", worktree: body.worktree, file: body.file, line: body.line};
  }
  if (p === "/api/file/open") {                                         // room/files.py open_file: the daemon's answers, by name
    const extra = Object.keys(body || {}).filter((k) => !["path", "via"].includes(k));
    if (extra.length) throw new Error(`/api/file/open does not handle ${JSON.stringify(extra)}`);
    if (body.via !== undefined && body.via !== "list") throw new Error(`via must be one of ["list"], got ${JSON.stringify(body.via)}`);
    if (!/^[A-Za-z]:[\\/]/.test(body.path || "")) throw new Error(`${JSON.stringify(body.path)} is not a drive path`);
    if (/\.(pem|key)$|[\\/]\.env$/i.test(body.path)) throw new Error(`cannot open ${JSON.stringify(body.path)}: it is a credential file`);
    if (body.via === "list") {                                          // the Lists policy: a folder and a document open, anything else is shown
      const name = body.path.split(/[\\/]/).pop(), ext = /\.[^.]+$/.test(name) ? name.slice(name.lastIndexOf(".")).toLowerCase() : "";
      if (ext && !/^\.(pdf|docx?|xlsx?|pptx?|txt|md|csv|rtf|odt|png|jpe?g|gif|webp)$/.test(ext))
        return {path: body.path, kind: "file", action: "reveal", message: `shown in Explorer, not opened (${ext} is not a document type)`};
      if (!ext) return {path: body.path, kind: "dir", action: "default_app", message: "opened in its default app"};
    }
    return {path: body.path, kind: "file", action: "default_app", message: "opened in its default app"};
  }
  if (p === "/api/huddle/cross") {                                    // room/huddle_cross.py: kestrel has no OC holder, every other room queues
    const extra = Object.keys(body || {}).filter((k) => !["body", "rooms"].includes(k));
    if (extra.length || !Array.isArray(body.rooms) || typeof body.body !== "string") throw new Error("/api/huddle/cross takes exactly {body, rooms}");
    const rows = body.rooms.map((id) => id === "kestrel" ? {room: id, address: null, state: "refused", reason: "no OC holder"}
      : {room: id, address: `oc@${id}`, state: "queued", delivery_id: "d".repeat(32)});
    const send = {id: "h-bbbbbbbbbbbb", created: Date.now() / 1000, arc: ARC, local: ["oc"], rooms: rows, replies: []};
    crossSends.unshift(send);
    return {id: send.id, local: send.local, rooms: rows};
  }
  if (p === "/api/huddle") {                                          // room/huddle.py: refuses an unknown chair by name, echoes
    const extra = Object.keys(body || {}).filter((k) => !["arc", "members"].includes(k));
    if (extra.length) throw new Error(`/api/huddle does not handle ${JSON.stringify(extra)}`);
    const unknown = (body.members || []).filter((m) => !roster.some((r) => (r.chair || r.instance) === m));
    if (unknown.length) throw new Error(`unknown chair ${JSON.stringify(unknown[0])}`);
    huddleMembers = body.members.slice();
    return {arc: body.arc, members: huddleMembers.slice()};
  }
  if (p === "/api/lists/mark") {                                      // room/lists.py mark: the daemon's refusals, by name
    const keys = ["arc", "id", "item_key", "state", "comment"], extra = Object.keys(body || {}).filter((k) => !keys.includes(k));
    if (extra.length) throw new Error(`/api/lists/mark does not handle ${JSON.stringify(extra)}`);
    if (listFail) { const message = listFail; listFail = null; throw new Error(message); }
    if (!["complete", "defer", "dismiss", "open"].includes(body.state)) throw new Error(`state must be one of complete, defer, dismiss, open, got ${JSON.stringify(body.state)}`);
    const lst = LISTS.find((l) => l.arc === body.arc && l.id === body.id);
    if (!lst) throw new Error(`${JSON.stringify(body.id)} is not an open list in ${body.arc}`);
    const item = lst.items.find((i) => i.key === body.item_key);
    if (!item) throw new Error(`list ${JSON.stringify(body.id)} has no item ${JSON.stringify(body.item_key)}`);
    if ("comment" in body) {
      if (typeof body.comment !== "string") throw new Error("comment must be a string");
      item.comment = body.comment.trim();
    }
    item.state = body.state;
    if (item.state === "open") delete item.marked_at; else item.marked_at = now();
    return {event: `room:${9700 + ++seq}`, id: body.id, item_key: body.item_key, state: body.state, comment: item.comment, marked_at: item.marked_at || ""};
  }
  if (p === "/api/directives") {                                      // room/directives.py write: the daemon's refusals, by name
    const keys = ["arc", "board", "op", "key", "text", "owner"], extra = Object.keys(body || {}).filter((k) => !keys.includes(k));
    if (extra.length) throw new Error(`a directive write does not take ${JSON.stringify(extra)}`);
    const rows = body.board === "orders" || body.board === "goals" ? DIRECTIVES[body.board] : null;
    if (!rows) throw new Error(`board must be one of orders, goals, got ${JSON.stringify(body.board)}`);
    if (body.op === "add") {
      if (JSON.stringify(rows).length + body.text.length > 450) throw new Error("that would make the boot payload over the 450 bound: remove or finish something first");
      rows.push({key: body.key || `${body.board[0]}${++seq}`, no: `${body.board === "orders" ? "SO" : "G"}${++seq}`, text: body.text, owner: body.owner || "", by: "jake"});
      const e = rows[rows.length - 1];
      return {event: `room:${9700 + ++seq}`, board: body.board, op: "add", key: e.key, entry: {...e}, bytes: 300, bound: 8192};
    }
    if (body.board === "goals" && body.op === "remove" && DIRECTIVES.closed.some((r) => r.no === body.key)) {        // a closed goal goes by its number
      DIRECTIVES.closed = DIRECTIVES.closed.filter((r) => r.no !== body.key);
      return {event: `room:${9700 + ++seq}`, board: "goals", op: "remove", key: body.key, entry: null, bytes: 300, bound: 8192};
    }
    const at = rows.findIndex((r) => r.key === body.key);
    if (at < 0) throw new Error(`${body.board} has no entry ${JSON.stringify(body.key)}`);
    if (body.op === "edit") { rows[at] = {...rows[at], text: body.text, by: "jake"}; return {event: `room:${9700 + ++seq}`, board: body.board, op: "edit", key: body.key, entry: {...rows[at]}, bytes: 300, bound: 8192}; }
    rows.splice(at, 1);
    return {event: `room:${9700 + ++seq}`, board: body.board, op: body.op, key: body.key, entry: null, bytes: 300, bound: 8192};
  }
  if (p === "/api/chair/title") {
    const extra = Object.keys(body || {}).filter((k) => !["chair", "title"].includes(k));
    if (extra.length) throw new Error(`chair title does not handle ${extra.join(", ")}`);
    const row = roster.find((r) => (r.chair || r.instance) === body.chair);
    if (!row) throw new Error(`unknown chair ${JSON.stringify(body.chair)}`);
    const title = String(body.title || "").trim();
    if (title.length > 120) throw new Error("title must be 120 characters or fewer");
    row.title = title || null; driven?.emit("roster", roster);
    return {chair: row.chair || row.instance, title: row.title};
  }
  throw new Error(`fixtures: no POST for ${p}`);
}

// Drive a Room the way the daemon would: state, then a trickle of appends, roster flips and desk changes.
const trickle = [
  () => ev({from: "eng_cc1", to: ["room"], kind: "tool_call", subject: "Bash: python -m pytest room/ -q", body: "```\n{\"name\":\"Bash\",\"input\":{\"command\":\"python -m pytest room/ -q\"}}\n```"}),
  () => ev({from: "eng_cc1", to: ["room"], kind: "tool_result", subject: "→ 12 passed in 0.41s", body: "```\n12 passed in 0.41s\n```"}),
  () => ev({from: "eng_cc1", to: ["oc"], kind: "report", subject: "SSE endpoint up: hello, append, roster, desk, board, heartbeat every 15 s", body: "SSE endpoint up: `hello`, `append`, `roster`, `desk`, `board`, `: heartbeat` every 15 s.\n\nNext: `/api/chair/<i>/transcript`."}),
  () => ev({from: "oc", to: ["eng_cc1"], kind: "report", subject: "Good. Ship the transcript endpoint, then stop and report.", body: "Good. Ship the transcript endpoint, then stop and report."}),
  () => ev({from: "eng_cc2", to: ["oc"], kind: "report", subject: "Cockpit wired to :8787; boot_id reset walked on fixtures", body: "Cockpit wired to :8787. The boot_id reset is walked on fixtures: state dropped, refetched, stream re-loaded."}),
  // A re-publish: oc's query to eng_cc2 gets read (same id, new seq, read_by grown). Exercises the swap-in-place path.
  () => { const q = events.find((x) => x.from === "oc" && x.to[0] === "eng_cc2"); return Object.assign({}, q, {seq: ++seq, read_by: ["eng_cc2"]}); },
  // A late rescan of an OLD file: it must land where its ts puts it, not at the bottom.
  () => ev({ts: ago(4500), from: "qca_cc", to: ["oc"], kind: "report", read_by: ["oc"], subject: "(late-discovered) Spot-review of the contract header", body: "Found on rescan: this file is older than most of the stream and must sort into place."}),
];
export function drive(room) {
  driven = room;
  const s = state();
  room.setArc(s.room_arc);
  room.bootId = s.boot_id; room.state = s; room.cursor = s.cursor; room.connected = true;
  room.emit("state", s); room.emit("status", room.status());
  // ?timers=0: none of the scripted demo events below fire, for a page test that makes its own (orch#86).
  if (new URLSearchParams(location.search).get("timers") === "0") return;
  let i = 0;
  setInterval(() => { const e = trickle[i++ % trickle.length](); events.push(e); room.append(e); }, 8000);
  setInterval(() => {
    const r = roster.find((x) => x.instance === "oc"); r.status = r.status === "idle" ? "busy" : "idle"; r.last_event_age_s = 0;
    roster.forEach((x) => { if (x.last_event_age_s != null && x !== r) x.last_event_age_s += 15; });
    room.emit("roster", roster);
  }, 15000);
  setInterval(() => transcript.eng_cc1.push(liveLines[Math.floor(Math.random() * liveLines.length)]()), 4000);
  // A live ask lands on the Desk while the owner watches: the card must pulse and the header light up.
  setTimeout(() => {
    desk.push({id: `${ARC}/from_eng_cc2_to_jake_9.md`, arc: ARC, file: "from_eng_cc2_to_jake_9.md", from: "eng_cc2", written_at: now(), age_s: 0,
      items: [{tag: "D1", text: "Walk demo: a live ask landing while you watch. Answer it from here.", options: ["looks right", "needs work"], state: "open", answer: null},
              {tag: "A1", text: "Walk demo: tick this to prove an action item closes.", state: "open", answer: null}]});
    room.emit("desk", desk);
  }, 30000);
  // A builder reruns the red suite and it goes green: the board updates on the `tests` push.
  setTimeout(() => { const r = tests.find((t) => t.suite === "room.writes"); Object.assign(r, {passed: 14, ok: true, ran_at: now()}); room.emit("tests", tests); }, 20000);
  // 🔴 Once, two minutes in, the daemon "restarts": a new boot_id arrives and the page must throw everything away.
  setTimeout(() => { seq += 100; const nb = "fx-restart-" + Math.random().toString(36).slice(2, 6); room.reset(nb); room.bootId = nb;
    const s2 = state(); room.state = s2; room.cursor = s2.cursor; room.emit("state", s2); room.emit("status", room.status()); }, 120000);
}
