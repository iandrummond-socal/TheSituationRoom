import assert from "node:assert/strict";
import test from "node:test";
import {readFileSync} from "node:fs";
import {activeRooms, pickerRooms, setWindowPalette, roomOrigin, cardHtml, listHtml, frameHtml, openingHtml, terminalHtml,
        STEWARD_CARDS, stewardCardsHtml, stewardCardFrameHtml, RESTART_KEY, restartOp, restartMessage, pendingRestartOp, dismissRestartResult} from "../panels/active-rooms.js";

const rows = [
  {id: "steward", display_name: "Steward", port: 8781, status: {up: true}},
  {id: "tsar", display_name: "The Rust Room", arc: "HARNESS_tsar", port: 8787, status: {up: true}},
  {id: "kestrel", display_name: "Jade Lab", arc: "kestrel", port: 8790, status: {up: true}, hidden: true},
  {id: "website", display_name: "Osprey", port: 8791, status: {up: false}},
  {id: "cobalt_main", display_name: "COBALT", port: 8788, status: {up: null}},
];

test("only rooms that are up and not this one are active; hidden ones show when asked for", () => {
  assert.deepEqual(activeRooms(rows, "steward").map((r) => r.id), ["tsar"]);
  assert.deepEqual(activeRooms(rows, "steward", true).map((r) => r.id), ["tsar", "kestrel"]);
});

test("the masthead picker never lists the Steward, and the Steward window has no picker rows at all; the current room and other up rooms stay", () => {
  assert.deepEqual(pickerRooms(rows, "steward"), []);
  assert.deepEqual(pickerRooms(rows, "steward", true), []);
  assert.deepEqual(pickerRooms(rows, "tsar").map((r) => r.id), ["tsar"]);
  assert.deepEqual(pickerRooms(rows, "tsar", true).map((r) => r.id), ["tsar", "kestrel"]);
  assert.deepEqual(pickerRooms(rows, "website").map((r) => r.id), ["tsar", "website"]);
});

test("the Steward palette attribute is set for the Steward room and cleared for any other room", () => {
  const root = {dataset: {}};
  setWindowPalette(root, "steward");
  assert.equal(root.dataset.window, "steward");
  setWindowPalette(root, "tsar");
  assert.equal("window" in root.dataset, false);
  setWindowPalette(root, "");
  assert.equal("window" in root.dataset, false);
});

test("every Steward palette rule in room.css is scoped to the Steward window in the dark theme, so the console is untouched", () => {
  const css = readFileSync(new URL("../room.css", import.meta.url), "utf8");
  // Every palette rule is the one that starts at :root[data-window="steward"], wherever in the file it sits (the masthead's palette rules come after
  // its layout rules), so no section appended later can break the scan; comments are stripped so one never reads as a selector.
  const code = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const selectors = [...code.matchAll(/([^{}]*)\{/g)].map((m) => m[1].trim()).filter((s) => s.includes(':root[data-window="steward"]'));
  assert.ok(selectors.length, "the palette rules were found");
  for (const list of selectors) for (const one of list.split(",")) assert.match(one, /\.region( |$)/, one);   // under a pane, never nav, top bar, gutter or pills
  for (const list of selectors) for (const one of list.split(","))
    assert.ok(one.trim().startsWith(':root[data-window="steward"][data-theme="dark"]'), one);
  assert.match(code, /--arc-theme: #[0-9a-f]{6} !important/);      // beats paintArcIdentity's inline write
});

test("the Steward palette reaches only the three panes: no body, menu or top-bar rule, and the variables sit on .region", () => {
  const css = readFileSync(new URL("../room.css", import.meta.url), "utf8");
  const start = css.indexOf("The Steward window's own palette");
  const block = css.slice(start, css.indexOf("The Steward window's masthead", start));      // the palette section, ending where the masthead's layout begins
  assert.match(block, /:root\[data-window="steward"\]\[data-theme="dark"\] \.region \{\s*--bg:/);
  assert.doesNotMatch(block, /\bbody\b|\.nav-|\.mode-slider|\.command-header/);
});

test("the Steward's centre tabs read: inactive is plain muted text, active a dark pill with a border and light text, no silver fill", () => {
  const css = readFileSync(new URL("../room.css", import.meta.url), "utf8");
  const rule = (sel) => css.match(new RegExp(":root\\[data-window=\"steward\"\\]\\[data-theme=\"dark\"\\] \\.region " + sel + " \\{([^}]*)\\}"))?.[1] ?? "";
  assert.match(rule("\\.center-tabs button"), /background: transparent; color: var\(--muted\)/);
  const active = rule("\\.center-tabs button\\[aria-selected=\"true\"\\]");
  assert.match(active, /background: rgba\(44, 46, 49/);
  assert.match(active, /border-color: var\(--line\)/);
  assert.match(active, /color: #fff/);
});

test("the Steward host's pages (switchboard.css, framed as Projects) wear the cockpit's blues, not a neutral gray", () => {
  const sb = readFileSync(new URL("../switchboard/switchboard.css", import.meta.url), "utf8");
  const room = readFileSync(new URL("../room.css", import.meta.url), "utf8");
  const root = (css) => css.match(/:root \{([^}]*)\}/)[1];
  assert.equal(root(sb).match(/--bg: (#[0-9a-f]{6})/)[1], root(room).match(/--bg: (#[0-9a-f]{6})/)[1]);
  assert.doesNotMatch(sb, /#0e1116|#161b22|#21262d/);
});

test("Active Rooms cards use the roster's three-column grid, and Open OC sits on the card", () => {
  const css = readFileSync(new URL("../room.css", import.meta.url), "utf8");
  const rule = (name) => css.match(new RegExp("^" + name.replace(/\./g, "\\.") + " \\{([^}]*)\\}", "m"))?.[1] ?? "";
  assert.ok(rule(".team-grid").includes("calc((100% - 16px) / 3 - 1px)"));
  assert.ok(rule(".room-cards").includes("calc((100% - 16px) / 3 - 1px)"));
  assert.match(rule(".room-card-row"), /position: relative/);
  assert.match(rule(".room-card-oc"), /position: absolute/);
});

test("the Steward window's ribbon is the six Steward cards in place of Project and Phase; the Orders and Goals slots and their painting are gone", () => {
  const css = readFileSync(new URL("../room.css", import.meta.url), "utf8");
  const page = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dir = readFileSync(new URL("../panels/directives.js", import.meta.url), "utf8");
  const ribbon = page.slice(page.indexOf('<div class="status-ribbon">'), page.indexOf('<span id="regionTabs"'));
  // P38-9: the Steward ribbon is six cards (Memory, Disk, Weekly usage, Rulings, Stew Commands, Project Status); Project, Phase, this room's Usage and the stats strip are not drawn.
  assert.match(css, /html\[data-window="steward"\] #projectProgress, html\[data-window="steward"\] #walk, html\[data-window="steward"\] #usage, html\[data-window="steward"\] #stats \{ display: none; \}/);
  assert.match(ribbon, /id="stewardMemory"[^]*id="stewardDisk"[^]*id="stewardUsage"[^]*id="stewardRulings" class="steward-slot" hidden[^]*id="projectProgress"/);   // in the ribbon, ahead of Project
  assert.match(ribbon, /id="stewardProjects"/);
  assert.match(css, /html\[data-window="steward"\] \.status-ribbon \{ grid-template-columns: repeat\(6, minmax\(0, 1fr\)\); \}/);
  assert.doesNotMatch(page, /steward-left|stewardLeftEl|stewardDirectivesEl/);          // and not in the left pane
  assert.match(page, /els\.left\.replaceChildren\(steward \? stewLeftEl : teamEl\)/);
  assert.doesNotMatch(page, /stewardSlots|paintStewardDirectives|stewardDirectivesHtml/);     // Orders and Goals left the ribbon: nothing binds or paints their slots
  assert.match(page, /directives\.init\(\(\) => \{ if \(!typingInControl\(\)\) paintControl\(\); \}\);/);
  // The six cards sit in their order and share one height; scoped to the Steward window and its slots, so other windows keep theirs.
  assert.match(css, /html\[data-window="steward"\] #stewardMemory \{ order: 1; \} html\[data-window="steward"\] #stewardDisk \{ order: 2; \} html\[data-window="steward"\] #stewardUsage \{ order: 3; \}/);
  assert.match(css, /html\[data-window="steward"\] #stewardRulings \{ order: 4; \} html\[data-window="steward"\] #buildTelemetry \{ order: 5; \} html\[data-window="steward"\] #stewardProjects \{ order: 6; \}/);
  assert.match(css, /\.steward-slot \.summary-card \{[^}]*height: 190px;/);
  assert.match(css, /html\[data-window="steward"\] \.status-ribbon \.steward-topcard, html\[data-window="steward"\] \.status-ribbon \.build-telemetry \{ height: 190px; \}/);
  assert.match(css, /\.steward-slot\[hidden\], \.steward-topcard\[hidden\] \{ display: none; \}/);
  assert.match(dir, /export function bind\(el\)[\s\S]*"input", onInput[\s\S]*"click", onClick[\s\S]*"keydown", onKeydown/);
});

test("the centre's Orchestrator tab and the Broadcast target read Stew in the Steward window and Orchestrator everywhere else", () => {
  const page = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const tabs = readFileSync(new URL("../panels/huddle.js", import.meta.url), "utf8");
  const chair = readFileSync(new URL("../panels/chair.js", import.meta.url), "utf8");
  assert.match(page, /const ocLabel = \(\) => inStewardWindow\(\) \? "Stew" : "Orchestrator"/);
  assert.match(page, /panelEl\("center", chair, \{bind, ocLabel,/);
  assert.match(page, /huddle\.centerTabs\([^]*\{ws: \(\) => ws, ocLabel,/);
  assert.match(page, /centerTabs\.relabel\(\)/);
  assert.match(tabs, /const ocLabel = \(\) => opts\.ocLabel\?\.\(\) \|\| "Orchestrator"/);
  assert.match(tabs, /<span data-tab-label>Orchestrator<\/span>/);          // built with the default; relabel() sets the window's name
  assert.match(tabs, /querySelector\("\[data-tab-label\]"\)\.textContent = ocLabel\(\)/);
  // The label reads currentRoomId while the panels are built, so it and inStewardWindow must be initialized before the first panel is (a TDZ throw blanks the cockpit).
  const at = (s) => page.indexOf(s);
  assert.ok(at("let currentRoomId") > 0 && at("let currentRoomId") < at("const ocLabel") && at("const inStewardWindow") < at("const ocLabel"));
  assert.ok(at("const ocLabel") < at('panelEl("center", chair'));
  assert.equal(page.split("let currentRoomId").length, 2);
  assert.match(chair, /isOcRow\(r\) \? opts\.ocLabel\?\.\(\) \|\| "Orchestrator"/);
});

test("Open OC opens a modal over the page and never touches the centre pane", () => {
  const page = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const open = page.slice(page.indexOf("async function openRoomFrame"), page.indexOf("function buildDashboard"));
  assert.match(open, /agent-modal room-oc-modal/);
  assert.doesNotMatch(open, /center\.hidden|els\.center/);
});

test("a card names the room, its arc and says up; a hidden room says hidden; markup in a name is escaped", () => {
  const html = cardHtml({id: "x", display_name: "<b>x</b>", arc: "A&B", status: {up: true}, hidden: true});
  assert.match(html, /data-room="x"/);
  assert.match(html, /&lt;b&gt;x&lt;\/b&gt;/);
  assert.match(html, /A&amp;B/);
  assert.match(html, /room-card-hidden/);
  assert.doesNotMatch(html, /<b>x<\/b>/);
});

test("the list says Active Rooms with its count, and says so when no other room is up", () => {
  assert.match(listHtml(rows, "steward"), /Active Rooms[\s\S]*data-room="tsar"/);
  assert.doesNotMatch(listHtml(rows, "steward"), /data-room="kestrel"/);
  assert.match(listHtml([rows[0]], "steward"), /No other room is up/);
});

test("Open OC frames the room's own page on the OC's session key, with the chair named and a close; both are escaped", () => {
  const html = frameHtml(rows[1], {chair: "oc", pane: "8c1d0b7e-1111-4a2b-9c3d-0f0e0d0c0b0a"});
  assert.match(html, /<iframe[^>]*src="http:\/\/127\.0\.0\.1:8787\/\?agent=8c1d0b7e-1111-4a2b-9c3d-0f0e0d0c0b0a&amp;embed=1"/);
  assert.match(html, /data-room-back/);
  assert.match(html, /OC · oc/);
  assert.doesNotMatch(html, /data-oc-note|chair\.html/);
  assert.match(frameHtml(rows[1], {chair: "a b", pane: 'a"b'}), /agent=a%22b&amp;embed=1/);
});

test("a chair name with no pane key (the duplicate-name case), or a room with no whole-number port, frames nothing and says why", () => {
  for (const [room, oc] of [[rows[1], {chair: "oc", pane: null}], [{...rows[1], port: "8787"}, {chair: "oc", pane: "p"}], [{...rows[1], port: null}, null]]) {
    const html = frameHtml(room, oc, "room tsar: 3 live sessions are named oc");
    assert.doesNotMatch(html, /<iframe/);
    assert.match(html, /data-oc-note[^>]*>OC unavailable \(room tsar: 3 live sessions are named oc\)/);
    assert.match(html, /data-room-back/);
  }
});

test("a room's origin is built only from a whole-number port", () => {
  assert.equal(roomOrigin(rows[1]), "http://127.0.0.1:8787");
  for (const port of ["8787", 0, -1, 65536, 1.5, null, undefined, NaN]) assert.equal(roomOrigin({port}), null, String(port));
  assert.equal(roomOrigin(null), null);
});

test("a card is a row: the card opens the room and Open OC is a sibling button, never nested", () => {
  const html = cardHtml(rows[1]);
  assert.match(html, /^<div class="room-card-row"><button type="button" class="room-card" data-room="tsar"/);
  assert.match(html, /<\/button><button type="button" class="room-card-oc" data-open-oc="tsar" aria-label="Open The Rust Room OC">Open OC<\/button><\/div>$/);
  assert.equal(html.match(/<button/g).length, 2);
  assert.doesNotMatch(html.slice(html.indexOf('data-room=') , html.indexOf('</button>')), /data-open-oc/);
});

test("while the OC is being asked for there is a bar with a close and no frame", () => {
  const html = openingHtml(rows[1]);
  assert.match(html, /data-room-back/);
  assert.match(html, /opening…/);
  assert.doesNotMatch(html, /<iframe/);
});

test("the Steward card has one button per Steward page card, each an id steward.html carries and steward.mjs accepts", () => {
  const html = stewardCardsHtml();
  assert.equal(html.match(/<button/g).length, STEWARD_CARDS.length);
  const page = readFileSync(new URL("../switchboard/steward.html", import.meta.url), "utf8").replace(/<!--[^]*?-->/g, "");
  const mjs = readFileSync(new URL("../switchboard/steward.mjs", import.meta.url), "utf8");
  for (const [id, label] of STEWARD_CARDS) {
    assert.ok(html.includes(`data-steward-card="${id}"`) && html.includes(`>${label}</button>`), id);
    assert.equal(page.split(`id="${id}"`).length, 2, `steward.html carries ${id} once`);
    assert.ok(mjs.includes(`"${id}"`), `steward.mjs accepts ${id}`);
  }
  assert.deepEqual(STEWARD_CARDS.map(([, label]) => label), ["Steward Seat", "Restart the Steward", "Steward Settings", "Switchboard Flags", "Steward Agent", "Rooms", "Telegram Queue"]);
});

test("the Steward card is titled Stew Commands and its buttons are themed tiles (P38-7): tile shape, hover, focus and press states, the var() colours a fallback, and the Steward palette rules carry the colours in the Steward window", () => {
  const css = readFileSync(new URL("../room.css", import.meta.url), "utf8");
  const rule = (suffix) => css.match(new RegExp("^\\.steward-card \\.steward-card-buttons" + suffix + " \\{([^}]*)\\}", "m"))?.[1] ?? "";
  assert.match(stewardCardsHtml(), /<span class="telemetry-kicker">Stew Commands<\/span>/);
  assert.equal(css.match(/^\.steward-card-buttons(?: button)?(?::hover)? \{/gm)?.length, 1, "one unscoped container rule, no old button or hover rule beside the tile block");
  assert.match(css, /^html\[data-window="steward"\] \.status-ribbon \.steward-card-buttons button \{[^}]*background: var\(--lt-surface, rgba\(52, 54, 58, \.84\)\)/m);
  assert.match(css, /^html\[data-window="steward"\] \.status-ribbon \.steward-card-buttons button:hover \{[^}]*background: var\(--lt-raised, rgba\(84, 87, 92, \.72\)\)/m);
  assert.doesNotMatch(css, /#stewardOrders/);
  const tile = rule(" button");
  assert.match(tile, /flex: 1 1 calc\(33\.333% - 6px\)/);
  assert.match(tile, /color: var\(--ink\)/);
  assert.match(tile, /border: 1px solid var\(--line\)/);
  assert.match(tile, /var\(--glass\)/);
  assert.match(rule(" button:hover"), /var\(--panel2\)/);
  assert.match(rule(" button:focus-visible"), /outline: 2px solid/);
  assert.match(rule(" button:active"), /translateY\(1px\)/);
  assert.match(stewardCardsHtml(), /class="steward-card-buttons"/);      // the markup the block styles is unchanged
});

test("a Steward card frames only the switchboard's own /steward page with ?card=<id>, or names why it cannot", () => {
  const html = stewardCardFrameHtml("http://127.0.0.1:8780/", "steward-restart");
  assert.match(html, /<iframe class="room-frame" title="Restart the Steward" src="http:\/\/127\.0\.0\.1:8780\/steward\?card=steward-restart"><\/iframe>/);
  assert.match(html, /data-room-back/);
  for (const [origin, id] of [[undefined, "rooms-card"], ["http://evil.example:8780/", "rooms-card"], ["http://127.0.0.1:8780/x", "rooms-card"], ["http://127.0.0.1:8780/", "nope"]]) {
    const bad = stewardCardFrameHtml(origin, id);
    assert.doesNotMatch(bad, /<iframe/, String(origin));
    assert.match(bad, /data-steward-card-note/);
  }
});

test("the dashboard swaps the Build Board slot only in the Steward window, with no /api/steward call of its own for the cards", () => {
  const page = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const paint = page.slice(page.indexOf("function paintBuildTelemetry"), page.indexOf("function paintStats"));
  assert.match(paint, /const steward = inStewardWindow\(\);/);
  assert.match(paint, /if \(steward\) \{ const html = activeRooms\.stewardCardsHtml\(\);[^]*return; \}\r?\n  const b = board\.summary\(s\.board, room\.arc \|\| ""\);/);
  assert.ok(paint.includes('["role", "button"], ["tabindex", "0"], ["aria-label", "Open build items"]'), "other rooms get the slot's own attributes back");
  assert.match(page, /<div id="buildTelemetry" class="telemetry-card build-telemetry" role="button" tabindex="0" data-open-build aria-label="Open build items"><\/div>/);
  assert.match(page, /stewardCard && inStewardWindow\(\)\) \{ openStewardCard/);
  assert.equal([...page.matchAll(/\/api\/steward\/(settings|restart)/g)].length, 0);
});

test("a restart in flight survives the cockpit's own boot reset: the op is kept, the reloaded page reopens the restart card on it, and its verdict clears it", () => {
  const items = new Map();                                                    // sessionStorage: it outlives location.reload(), the page's variables do not
  const storage = {getItem: (k) => items.get(k) ?? null, setItem: (k, v) => items.set(k, v), removeItem: (k) => items.delete(k)};
  const op = {op_id: "op-1f", old_boot_id: "6fe2894e4f92"};
  restartMessage(storage, {steward: "restart-op", op});                       // the framed page, right after the POST answered 202
  restartMessage(storage, {steward: "restart-done", op_id: "other"});         // another op's verdict leaves it alone
  restartMessage(storage, {steward: "restart-op", op: {op_id: "x y", old_boot_id: "b"}});   // a malformed op is not kept over it
  restartMessage(storage, {steward: "nope"}); restartMessage(storage, null);
  assert.deepEqual(JSON.parse(items.get(RESTART_KEY)), op);
  // ---- room.js reset(): the page reloads. Nothing in memory survives; the storage does.
  const reopened = pendingRestartOp(storage);
  assert.deepEqual(reopened, op);
  const html = stewardCardFrameHtml("http://127.0.0.1:8780/", "steward-restart", reopened);
  assert.match(html, /src="http:\/\/127\.0\.0\.1:8780\/steward\?card=steward-restart&amp;op=op-1f&amp;old=6fe2894e4f92"/);
  assert.doesNotMatch(stewardCardFrameHtml("http://127.0.0.1:8780/", "rooms-card", reopened), /op=/);       // only the restart card carries an op
  assert.doesNotMatch(stewardCardFrameHtml("http://127.0.0.1:8780/", "steward-restart"), /op=/);           // and a fresh click has none
  dismissRestartResult(storage);                                              // closing the card while the restart is still in flight keeps it
  assert.deepEqual(pendingRestartOp(storage), op);
  // The verdict and the boot reload race (revw 728598): a verdict that lands first must not clear the op, or the reload that follows loses it.
  restartMessage(storage, {steward: "restart-done", op_id: "op-1f"});
  assert.deepEqual(pendingRestartOp(storage), op);
  assert.equal(JSON.parse(items.get(RESTART_KEY)).done, true);
  assert.deepEqual(pendingRestartOp(storage), op);                            // ...so a second reload still reopens it
  restartMessage(storage, {steward: "restart-op", op: {op_id: "op-2g", old_boot_id: "b2"}});   // a new restart replaces it and is not done
  assert.equal(JSON.parse(items.get(RESTART_KEY)).done, undefined);
  restartMessage(storage, {steward: "restart-done", op_id: "op-2g"});
  dismissRestartResult(storage);                                              // only the owner's dismissal of a finished result clears it
  assert.equal(pendingRestartOp(storage), null);
  items.set(RESTART_KEY, "{not json"); assert.equal(pendingRestartOp(storage), null); dismissRestartResult(storage);
  for (const bad of [null, {}, {op_id: "a", old_boot_id: "a/b"}, {op_id: "a".repeat(65), old_boot_id: "b"}, {op_id: 5, old_boot_id: "b"}]) assert.equal(restartOp(bad), null);
});

test("the dashboard reopens a pending restart once, after the rooms list names the Steward origin, and listens only to that origin", () => {
  const page = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  assert.match(page, /e\.origin !== stewardOrigin\(\)\) return;\s+activeRooms\.restartMessage\(sessionStorage, e\.data\);/);
  assert.match(page, /const op = inStewardWindow\(\) && !restartResumed && room\.rooms\?\.steward \? activeRooms\.pendingRestartOp\(sessionStorage\) : null;/);
  assert.match(page, /room\.emit\("steward-rooms"\); resumeStewardRestart\(\);/);
  assert.match(page, /function dismissRoomFrame\(\) \{ activeRooms\.dismissRestartResult\(sessionStorage\); closeRoomFrame\(\); \}/);
  assert.match(page, /if \(e\.target === modal\) dismissRoomFrame\(\);/);                       // the backdrop and the × are the owner's dismissals
  assert.match(page, /\[data-room-back\]"\)\) \{ dismissRoomFrame\(\); return; \}/);
  assert.equal([...page.matchAll(/function openRoomModal/g)].length, 1);     // one modal shell for Open OC and the Steward cards (QCA S2)
  assert.doesNotMatch(readFileSync(new URL("../room.js", import.meta.url), "utf8"), /steward\.restart|RESTART_KEY/);   // the normal boot reload is untouched
});

test("the right pane frames the terminal page on the localhost name and follows only a whole port", () => {
  assert.equal(terminalHtml(8781), `<iframe class="terminal-frame" title="Terminal" src="http://localhost:8781/terminal" allow="clipboard-read; clipboard-write"></iframe>`);
  for (const bad of ["", "80x", "8781/evil", "1.2", undefined, "123456"]) assert.doesNotMatch(terminalHtml(bad), /<iframe/, String(bad));
});
