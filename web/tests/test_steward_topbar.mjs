// P38-4/5/8/9: the Steward window's Memory, Disk, Weekly usage and Project Status cards (panels/steward-topbar.js). Node, no browser: the module is pure
// over the GET /api/steward/topbar answer and the page's /api/rooms rows.
import assert from "node:assert/strict";
import test from "node:test";
import {readFileSync} from "node:fs";
import {PATH, bytes, ago, level, label, probeCard, usageCard, projects, projectsCard, cardsHtml, init} from "../panels/steward-topbar.js";

const GB = 1024 ** 3;
const NOW = Date.parse("2026-11-24T12:00:00Z"), at = (minutesAgo) => NOW / 1000 - minutesAgo * 60;

test("level: a ceiling key is near at 90% of its limit and critical at it; a below key is near within 10% over its floor and critical under it", () => {
  const up = (value) => level({value, threshold: 100, below: false}), low = (value) => level({value, threshold: 100, below: true});
  assert.deepEqual([up(89), up(90), up(99), up(100), up(150)], ["ok", "warn", "warn", "crit", "crit"]);
  assert.deepEqual([low(120), low(111), low(100), low(99), low(10)], ["ok", "warn", "warn", "crit", "crit"]);
});

test("labels name the reading: the two memory keys, a tree's size and growth, a drive; an unknown key shows as itself", () => {
  assert.deepEqual(["tsar_ws", "free_ram", "disk:tsar:size", "disk:tsar:growth", "disk:drive:C:", "odd"].map(label),
    ["TSaR memory", "Free RAM", "tsar size", "tsar growth", "Drive C: free", "odd"]);
  assert.equal(bytes(3.14 * GB), "3.1 GB");
  assert.equal(bytes(512 * 1024 ** 2), "512 MB");
  assert.equal(ago(at(5), NOW), "5m");
  assert.equal(ago(at(0.5), NOW), "30s");
  assert.equal(ago(undefined, NOW), "");
});

const memory = (status = "ok", extra = {}) => ({at: at(3), status, readings: [
  {key: "tsar_ws", value: 7.5 * GB, threshold: 8 * GB, below: false}, {key: "free_ram", value: 6 * GB, threshold: 1 * GB, below: true}], ...extra});

test("a probe card draws every reading as a labeled bar, the worst flag in the head, critical first, and how old the sample is", () => {
  const html = probeCard("Memory", memory(), NOW);
  assert.match(html, /<span class="telemetry-kicker">Memory<\/span><strong class="tb-head tb-warn">NEAR CRITICAL<\/strong>/);
  assert.match(html, /data-key="tsar_ws"[^]*TSaR memory[^]*7\.5 GB of 8\.0 GB[^]*<b class="tb-flag">NEAR CRITICAL<\/b>/);
  assert.match(html, /data-key="free_ram"[^]*Free RAM[^]*6\.0 GB free · floor 1\.0 GB/);
  assert.match(html, /<i style="width:93\.8%"><\/i>/);                     // 7.5 of 8 GB
  assert.match(html, /<u style="left:16\.7%"><\/u>/);                       // the floor tick: 1 GB on a 6 GB scale
  assert.match(html, /sampled 3m ago/);
  const crit = probeCard("Memory", {at: at(1), status: "ok", readings: [{key: "tsar_ws", value: 9 * GB, threshold: 8 * GB, below: false}, ...memory().readings]}, NOW);
  assert.ok(crit.indexOf('data-key="tsar_ws"') < crit.indexOf('data-key="free_ram"'));
  assert.match(crit, /tb-head tb-crit">CRITICAL/);
  assert.match(probeCard("Memory", {at: at(1), status: "ok", readings: [{key: "free_ram", value: 8 * GB, threshold: GB, below: true}]}, NOW), /tb-head tb-ok">OK/);
});

test("a failed last probe keeps the older reading on screen and says so; no sample, an empty list or a non-number is unavailable, never a bar at 0", () => {
  assert.match(probeCard("Disk", memory("failed", {failed_at: at(4)}), NOW), /the last probe FAILED 4m ago, showing the reading before it/);
  for (const section of [undefined, null, {}, {readings: []}, {readings: [{key: "x", value: "9", threshold: 1}]}, {readings: [{key: "x", value: null, threshold: 1}]}]) {
    const html = probeCard("Disk", section, NOW);
    assert.match(html, /Disk<\/span><p class="tb-unavailable">Unavailable: /);
    assert.doesNotMatch(html, /tb-bar/);
  }
});

const reporter = (id, extra = {}) => ({id, label: id === "claude" ? "Claude" : "Codex", room: "tsar", sampled_at: at(1), read_at: new Date(NOW - 60000).toISOString(),
  windows: [{id: `${id}-7d`, label: "Weekly", minutes: 10080, used_pct: 42, resets_at: new Date(NOW + 86400000).toISOString()},
            {id: `${id}-5h`, label: "Session", minutes: 300, used_pct: 10, resets_at: new Date(NOW + 3600000).toISOString()}], ...extra});

test("weekly usage draws only the weekly windows of each vendor's reporter, titled Weekly usage, with the source room in the hover", () => {
  const html = usageCard({usage: {reporters: [reporter("claude"), reporter("codex")]}}, NOW);
  assert.match(html, /<span class="telemetry-kicker">Weekly usage<\/span>/);
  assert.equal((html.match(/usage-gauge-wrap/g) || []).length, 2);
  assert.match(html, /data-window-id="claude-7d"/);
  assert.match(html, /data-window-id="codex-7d"/);
  assert.doesNotMatch(html, /-5h/);
  assert.match(html, /42% used/);
  assert.match(html, /from room tsar/);
});

test("a reporter's refresh flag survives to the gauge's freshness: an on_turn reporter read 3 h ago reads 'last turn', not STALE", () => {
  const old = new Date(NOW - 3 * 3600000).toISOString();
  assert.match(usageCard({usage: {reporters: [reporter("codex", {read_at: old, refresh: "on_turn"})]}}, NOW), /last turn 3h ago/);
  assert.match(usageCard({usage: {reporters: [reporter("codex", {read_at: old})]}}, NOW), /STALE · reported 3h ago/);
});

test("no reporter, none with a weekly window, or no usage key is unavailable", () => {
  const none = {id: "claude", label: "Claude", windows: [{id: "5h", label: "Session", minutes: 300, used_pct: 1}]};
  for (const data of [{}, {usage: {}}, {usage: {reporters: []}}, {usage: {reporters: [none]}}]) assert.match(usageCard(data, NOW), /Weekly usage<\/span><p class="tb-unavailable">Unavailable: /);
});

const rooms = [{id: "steward", status: {up: true}}, {id: "tsar", display_name: "The Rust Room", status: {up: true}}, {id: "jade", display_name: "Jade Lab", status: {up: false}},
  {id: "kestrel", status: {up: true}}, {id: "old", status: {up: false}}, {id: "odd", status: {up: null}}];
const sample = (room, total, done, deferred, minutes = 12) => ({room, sampled_at: at(minutes), total, done, deferred});

test("projects: percent is (done + deferred) / total; no items is no percent; a room with no sample says so; the state is the port's word, never a mode", () => {
  const data = {projects: [sample("tsar", 200, 100, 30), sample("jade", 10, 10, 0, 90), sample("odd", 0, 0, 0), sample("ghost", 4, 1, 0), sample("shy", 10, 5, 0)]};
  const hidden = [{id: "shy", hidden: true, status: {up: false}}, {id: "hush", hidden: true, status: {up: false}}];     // hidden: one sampled, one never read
  const list = projects(data, rooms.concat(hidden));
  assert.deepEqual(list.map((p) => [p.id, p.state, p.pct]), [["kestrel", "running", null], ["tsar", "running", 65], ["ghost", null, 25], ["jade", "stopped", 100], ["odd", "unknown", null],
    ["old", "stopped", null], ["shy", "stopped", 50]]);
  const html = projectsCard(data, rooms.concat(hidden), NOW);
  assert.match(html, /data-room="tsar"[^]*The Rust Room <em class="tb-state">running<\/em>[^]*<i style="width:65%"><\/i>[^]*65%/);
  assert.match(html, /data-room="tsar" title="130 of 200 items · checked 12m ago"/);
  assert.match(html, /data-room="jade"[^]*stopped[^]*100%/);
  assert.match(html, /data-room="odd" title="no ledger items"[^]*tb-empty[^]*—/);
  assert.match(html, /data-room="kestrel" title="no check-in sample yet"/);
  assert.match(html, /data-room="old" title="no check-in sample yet"[^]*stopped[^]*tb-empty[^]*—/);     // a stopped room never read is listed, not absent
  assert.match(html, /data-room="shy"[^]*50%/);                                 // a hidden room keeps its row once it has a sample
  assert.doesNotMatch(html, /data-room="steward"|data-room="hush"/);           // the Steward is not a project; a hidden room never read is not listed
  assert.doesNotMatch(html, /Abeyant/);
});

test("projects: nothing sampled and no room to list is unavailable, not an empty list of zeros", () => {
  for (const none of [[], [{id: "steward", status: {up: true}}], [{id: "hush", hidden: true, status: {up: false}}]])
    assert.match(projectsCard({}, none, NOW), /Project Status<\/span><p class="tb-unavailable">Unavailable: no room has a ledger sample yet/);
  assert.match(projectsCard({}, [{id: "old", status: {up: false}}], NOW), /data-room="old"/);       // a lone stopped room is a row, not Unavailable
  assert.match(projectsCard(undefined, undefined, NOW), /Unavailable/);
});

test("cardsHtml: a failed read makes every card say why; an answer fills each card from its own section", () => {
  const down = cardsHtml({data: null, error: "404 not found"}, rooms, NOW);
  assert.deepEqual(Object.keys(down), ["memory", "disk", "usage", "projects"]);
  for (const html of Object.values(down)) assert.match(html, /Unavailable: 404 not found/);
  const up = cardsHtml({data: {memory: memory(), usage: {reporters: [reporter("claude")]}, projects: [sample("tsar", 10, 5, 0)]}, error: ""}, rooms, NOW);
  assert.match(up.memory, /TSaR memory/);
  assert.match(up.disk, /Disk<\/span><p class="tb-unavailable">/);
  assert.match(up.usage, /claude-7d/);
  assert.match(up.projects, /50%/);
});

function rig({active = true} = {}) {
  const urls = [], pending = [], painted = [];
  const api = {get: (path) => { urls.push(path); return new Promise((ok, no) => pending.push({ok, no})); }};
  const bar = init({api, active: () => active, repaint: () => painted.push(bar.view().data ? "data" : bar.view().error)});
  return {bar, urls, pending, painted};
}

test("init reads the one cached GET once when the window is the Steward's, again on refresh, and never outside it", async () => {
  const off = rig({active: false});
  await off.bar.refresh(); off.bar.ensure();
  assert.deepEqual(off.urls, []);
  const on = rig();
  on.bar.ensure(); on.bar.ensure();
  assert.deepEqual(on.urls, [PATH]);
  assert.equal(PATH, "/api/steward/topbar");
  on.pending[0].ok({memory: memory()});
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(on.painted, ["data"]);
  on.bar.refresh();
  assert.equal(on.urls.length, 2);
});

test("an older read that lands after a newer one is dropped, and a failed read clears the data and names the error", async () => {
  const r = rig();
  r.bar.refresh(); r.bar.refresh();
  r.pending[1].ok({memory: memory()});
  await new Promise((x) => setImmediate(x));
  r.pending[0].ok({usage: {reporters: []}});
  await new Promise((x) => setImmediate(x));
  assert.ok(r.bar.view().data.memory && !r.bar.view().data.usage);
  r.bar.refresh();
  r.pending[2].no(new Error("room said 503"));
  await new Promise((x) => setImmediate(x));
  assert.deepEqual(r.bar.view(), {data: null, error: "room said 503"});
});

test("the page: the four new slots are in the ribbon, the Orders and Goals slots are gone, and the Abeyant card is not drawn in the Steward window", () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  for (const id of ["stewardMemory", "stewardDisk", "stewardUsage", "stewardProjects", "stewardRulings"]) assert.match(html, new RegExp(`id="${id}"`));
  for (const id of ["stewardOrders", "stewardGoals"]) assert.doesNotMatch(html, new RegExp(`<div id="${id}"`));
  assert.match(html, /const html = inStewardWindow\(\) \? "" :[^]*?desk-card/);
});
