// panels/chair.js — §5.8 SHOULDER-SURF. Renders one chair's transcript live, tool calls and results
// expanded on click. It is a READ of files through the daemon, never a second attach.
// Polls GET /api/chair/<instance>/transcript?since=<cursor>&limit=200. A line is either the vendor's own
// JSONL object (Claude: {type, message:{role, content[]}, timestamp}) or a plain string; both render.
import {room, api, esc, md, fmtTime, shortId, chairColor, showError, errorLabel, clearError, FIX_Q, PARAMS, setOptions, store} from "/web/room.js";
import {followTail, rowKey as keyOf} from "/web/panel.js";
import {selects} from "/web/panels/conversation-select.mjs";
import * as drafts from "/web/panels/drafts.js";

const POLL_MS = 2000;
const nameOf = (file) => file.name || "screenshot.png";
// Match the Team/Roster cards; room.css owns the two actual colors.
export function generationClass(value) {
  const generation = Number(value);
  return Number.isInteger(generation) && generation > 0 ? (generation % 2 ? "gen-a" : "gen-b") : "";
}

// The cockpit's CENTER chair: this arc's OC, pinned by {arc, chair}, never by one disposable session.
// Each roster refresh resolves that identity to its current session. Otherwise exactly ONE declared
// OC-seat row with a session on this arc, or nothing. Never a guess: on
// 9-23 the name `oc` was three live sessions, and the one OC-seat row on HARNESS_tsar was the RETIRED
// OC, so any rule by name, or "first match", would have shown the wrong OC confidently.
const OWNER_ROLES = ["OC", "STEW"];      // room/roles.py OWNER_ROLES: in the Steward room the owner seat holds STEW (P37-28b)
export const isOcRow = (r) => !!r && (OWNER_ROLES.includes(r.seat) || OWNER_ROLES.includes(r.role) || (r.roles || []).some((x) => OWNER_ROLES.includes(x)));
export function bindCenter(roster, arc, pin) {
  const rows = roster || [];
  const oc = rows.filter((r) => isOcRow(r) && r.session_id && r.arc === arc);
  if (pin && typeof pin === "object" && pin.arc === arc && pin.chair) {
    const matches = rows.filter((x) => x.session_id && x.arc === pin.arc && (x.chair || x.instance) === pin.chair);
    const r = matches.find((x) => x.declared) || matches[0];
    if (r && isOcRow(r)) return {key: r.session_id, row: r, why: `pinned to ${pin.chair} · ${pin.arc}`, candidates: oc};
  }
  const hits = oc.filter((r) => r.declared && arc && r.arc === arc);
  if (hits.length === 1) return {key: hits[0].session_id, row: hits[0], why: `the one OC seat on ${arc}`, candidates: oc};
  return {key: "", row: null, candidates: oc,
          why: !arc ? "no arc chosen: pick this arc's OC" : hits.length ? `${hits.length} OC seats on ${arc}: pick one` : `No OC seated on ${arc}`};
}
function oneLine(s, n = 160) { s = String(s ?? "").replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n) + "…" : s; }
function baseName(s) { return String(s || "").replace(/\\/g, "/").split("/").filter(Boolean).pop() || ""; }
function toolSummary(block) {
  const inp = block.input || {};
  const target = inp.file_path || inp.path;
  const hint = target ? baseName(target) : inp.command || inp.description || inp.pattern || inp.query || inp.url || JSON.stringify(inp);
  const short = oneLine(hint, 54);
  return short && short !== "{}" ? `${block.name} · ${short}` : block.name;
}
function resultSummary(text) {
  const path = String(text || "").match(/(?:created successfully at|updated|wrote|files?:)\s*:?\s*([^\r\n]+)/i)?.[1];
  return path ? `Result · ${baseName(path.trim())}` : `Result · ${oneLine(text, 54) || "empty"}`;
}
const resultMark = (text, explicit = false) => explicit || /(?:\bfailed\b|\berror\b|exit code\s+[1-9]\d*)/i.test(String(text || "")) ? "✗" : "✓";
function contentText(c) {
  if (typeof c === "string") return c;
  if (Array.isArray(c)) return c.map((b) => typeof b === "string" ? b : b.text || (b.type ? `[${b.type}]` : JSON.stringify(b))).join("\n");
  return c == null ? "" : JSON.stringify(c);
}
const USER_SPILL_PREFIXES = ["[tool_result]", "<local-command", "<command-name>", "<command-message>", "<system-reminder>"];
// Twin of room/bridge.py's inbox-wake text at bridge.py:711; edit both together if that text changes.
export const isRoomInboxWake = (text) => /^#room: [1-9]\d* new, below\. \(Nothing below\? Call mcp__room__inbox\.\)$/.test(String(text || "").trim());   // room/bridge.py WAKE_LINE; hide bare wakes, show a wake carrying mail
export function transcriptLane(raw) {
  let ln = raw;
  if (typeof raw === "string") { try { ln = JSON.parse(raw); } catch (_) { return "activity"; } }
  if (!ln || typeof ln !== "object") return "activity";
  const text = String(ln.text ?? (typeof ln.message?.content === "string" ? ln.message.content : "")).trim();
  const type = String(ln.type || ln.role || ln.message?.role || "").toLowerCase();
  const tools = Array.isArray(ln.tools) ? ln.tools : [];
  if (tools.length) return "activity";
  // Conversation is the room's direct owner↔chair log. Transcript prose, including text emitted
  // between tool calls, belongs in Activity or split mode would discard it as a duplicate reply.
  if (type === "assistant") return "activity";
  if (type === "user") {
    const lower = text.toLowerCase();
    const wake = lower.includes("another claude session sent a message") || /^#(?:relay|room)\b/i.test(text);
    return wake || USER_SPILL_PREFIXES.some((prefix) => lower.startsWith(prefix)) ? "activity" : "conversation";
  }
  return "activity";
}
// The daemon's own line shape: {n, type, role, ts, uuid, tools[], text}, where `text` is prefixed
// "[tool_use <Name>] <json>" or "[tool_result] <output>" for tool traffic. Those collapse to one line.
function renderDaemonLine(ln) {
  const t = ln.ts ? `<span class="t">${fmtTime(ln.ts)}</span>` : "";
  const text = String(ln.text ?? "");
  if ((ln.role === "user" || ln.type === "user") && isRoomInboxWake(text)) return [];
  const d = document.createElement("div");
  const use = text.match(/^\[tool_use ([^\]]*)\]\s*([\s\S]*)$/);
  const res = text.match(/^\[tool_result\]\s*([\s\S]*)$/);
  const thinking = text.match(/^\[thinking\]\s*([\s\S]*)$/i);
  if (use || res || thinking) {
    let parsed = {};
    if (use) try { parsed = JSON.parse(use[2]); } catch (_) {}
    const label = use ? toolSummary({name: use[1], input: parsed}) : res ? `${resultMark(res[1])} ${resultSummary(res[1])}` : "Thinking";
    let full = use ? use[2] : res ? res[1] : thinking[1];
    try { full = JSON.stringify(JSON.parse(full), null, 2); } catch (_) {}
    d.className = "ln tool";
    d.innerHTML = `<div class="line">${t}${esc(label)}</div><div class="full"><pre>${esc(full)}</pre></div>`;
    d.querySelector(".line").addEventListener("click", () => d.classList.toggle("open"));
    return [d];
  }
  if (!text.trim()) return [];
  d.className = "ln " + (ln.role === "user" || ln.type === "user" ? "user" : "assistant");
  d.innerHTML = t + md(text);
  return [d];
}

function chatStamp(ev) {
  const time = fmtTime(ev.ts);
  const turn = Number(ev.turn);
  const marker = ev.turn != null && Number.isFinite(turn) && turn > 0 ? `<b>(Turn #${esc(turn)})</b><i>|</i>` : "";
  return `<span class="t">${marker}${esc(time)}</span>`;
}

// The two-lane reader (Activity | divider | Conversation) and its Conversation bubbles. The Huddle tab draws with these
// same three, so the Orchestrator and the Huddle are one interface (oc#196, owner room:148575).
// The feed and its "N new ↓" pill share one box, so the pill anchors to the feed's bottom, never the composer below it.
const FEED = `<div class="tx-wrap"><div class="scroll tx" data-conversation></div><button class="jump"></button></div>`;
export const splitLayout = (composer) => `<div class="chair-split" data-chair-split>
      <section class="transcript-lane activity-lane"><header><span class="lane-label"><i class="work-state-dot" data-chair-state></i>Activity</span><b data-activity-count></b></header><div class="scroll tx" data-activity></div></section>
      <div class="transcript-divider" data-transcript-divider role="separator" aria-label="Resize activity and conversation" aria-orientation="vertical" aria-valuemin="25" aria-valuemax="72" tabindex="0"><i></i></div>
      <section class="transcript-lane conversation-lane"><header><span>Conversation</span><b data-conversation-count></b></header>${FEED}${composer}</section>
    </div>`;
// Drag or arrow keys move the divider; every split shares one stored size.
export function bindDivider(body) {
  const split = body.querySelector("[data-chair-split]"), divider = body.querySelector("[data-transcript-divider]");
  let splitPct = Math.min(72, Math.max(25, Number(store.get("chair.centerSplitX", 44)) || 44));
  const setSplit = (value, persist = false) => {
    splitPct = Math.min(72, Math.max(25, value));
    split.style.setProperty("--activity-size", `${splitPct}%`);
    divider.setAttribute("aria-valuenow", String(Math.round(splitPct)));
    if (persist) store.set("chair.centerSplitX", Math.round(splitPct));
  };
  setSplit(splitPct);
  divider.addEventListener("pointerdown", (e) => { divider.setPointerCapture(e.pointerId); divider.classList.add("drag"); });
  divider.addEventListener("pointermove", (e) => {
    if (!divider.hasPointerCapture(e.pointerId)) return;
    const rect = split.getBoundingClientRect(); setSplit((e.clientX - rect.left) / rect.width * 100);
  });
  divider.addEventListener("pointerup", (e) => { divider.releasePointerCapture(e.pointerId); divider.classList.remove("drag"); setSplit(splitPct, true); });
  divider.addEventListener("keydown", (e) => {
    if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    e.preventDefault(); setSplit(splitPct + (e.key === "ArrowRight" ? 3 : -3), true);
  });
}
// One Conversation line: the owner's on the right (.ln.user), a chair's on the left (.ln.assistant). `self` is the pane's own
// chair, tinted by generation; `head` and `text` let the Huddle put a seat name up top and cut its routing prefix.
export function bubble(ev, {self = "", head = chatStamp(ev), text = ev.body || ev.subject || ""} = {}) {
  const d = document.createElement("div");
  d.dataset.id = ev.id; d.className = `ln ${ev.from === "jake" ? "user" : "assistant"}`;
  if (self && ev.from === self) {
    d.classList.add("oc-reply");
    const tint = generationClass(ev.meta?.generation);
    if (tint) d.classList.add(tint);
  }
  d.innerHTML = head + md(text);
  return d;
}

// One transcript line -> zero or more DOM rows. Accepts the daemon's shape or the raw vendor JSONL.
export function renderLine(raw) {
  let ln = raw;
  if (typeof raw === "string") { try { ln = JSON.parse(raw); } catch (_) { if (isRoomInboxWake(raw)) return []; const d = document.createElement("div"); d.className = "ln raw"; d.textContent = raw; return [d]; } }
  if (ln && typeof ln.text === "string" && !ln.message) return renderDaemonLine(ln);
  const out = [], t = ln.timestamp ? `<span class="t">${fmtTime(ln.timestamp)}</span>` : "";
  const blocks = ln.message && Array.isArray(ln.message.content) ? ln.message.content
               : ln.message && typeof ln.message.content === "string" ? [{type: "text", text: ln.message.content}] : null;
  if (!blocks) {
    if (ln.type === "text" || ln.text) { const d = document.createElement("div"); d.className = "ln"; d.innerHTML = t + md(ln.text || ""); return [d]; }
    if (["queue-operation", "bridge-session", "summary", "file-history-snapshot"].includes(ln.type)) return [];   // vendor bookkeeping
    const d = document.createElement("div"); d.className = "ln raw"; d.textContent = oneLine(JSON.stringify(ln), 300); return [d];
  }
  for (const b of blocks) {
    const d = document.createElement("div");
    if (b.type === "text") { if (!b.text || !b.text.trim() || ((ln.type === "user" || ln.message?.role === "user") && isRoomInboxWake(b.text))) continue; d.className = "ln " + (ln.type === "user" ? "user" : "assistant"); d.innerHTML = t + md(b.text); }
    else if (b.type === "tool_use") { d.className = "ln tool"; d.innerHTML = `<div class="line">${t}${esc(toolSummary(b))}</div><div class="full"><pre>${esc(JSON.stringify(b.input, null, 2))}</pre></div>`; }
    else if (b.type === "tool_result") { const txt = contentText(b.content); d.className = "ln tool"; d.innerHTML = `<div class="line">${t}${resultMark(txt, b.is_error)} ${esc(resultSummary(txt))}</div><div class="full"><pre>${esc(txt)}</pre></div>`; }
    else if (b.type === "thinking") continue;   // p0: the room does not show thinking beyond what the screen shows
    else { d.className = "ln raw"; d.textContent = `[${b.type}] ${oneLine(JSON.stringify(b), 200)}`; }
    if (d.classList.contains("tool")) d.querySelector(".line").addEventListener("click", () => d.classList.toggle("open"));
    out.push(d);
  }
  return out;
}

export function mount(body, opts = {}) {
  // A bound center pane and the dashboard's agent overlay use the same two-lane reader. The overlay
  // supplies a fixed chair instead of pretending that every detailed conversation is the OC.
  const splitTranscript = (!!opts.bind || !!opts.split) && !opts.compact;
  // oc#183 (owner room:131365): the message box spans the pane; under it, order, Attach and the chips on the left (the
  // chips wrap inside the left box, so never under Send), and Send on the right. Every result and error the box raises
  // sits between them (owner room:134766) and wraps in its own slot, so a long refusal never pushes Send off the pane.
  const composer = `<div class="row chair-composer" data-say>
      <textarea rows="2" data-msg placeholder="message this seat…"></textarea>
      <div class="composer-bar"><div class="composer-left">
        <label data-orderwrap hidden title="an order reaches a working chair mid-turn; a plain message waits for it to go idle"><input type="checkbox" data-order> order</label>
        <button type="button" class="chair-attach" data-attachwrap title="Attach a file">Attach</button><input type="file" data-attach multiple hidden>
        <select data-target hidden aria-label="Send to"><option value="route"></option><option value="broadcast">Broadcast</option></select>
        <span class="composer-flags" data-bc-flags hidden>
          <label title="sends kind: priority — wakes every seat mid-turn"><input type="checkbox" data-bc-priority> Priority</label>
          <label data-bc-suplabel><input type="checkbox" data-bc-supersedes> Supersedes</label></span>
        <div class="chair-files" data-files hidden></div></div>
      <span class="note result"></span>
      <div class="composer-right"><button data-send>Send</button></div></div></div>`;
  const transcript = splitTranscript ? splitLayout(composer) : FEED;
  body.innerHTML = `<div class="toolbar"><label>chair <select data-chair></select></label>
      <span class="note" data-sid></span><span style="flex:1"></span><span class="note" data-count></span></div>
    ${transcript}
    ${splitTranscript ? "" : composer}`;
  const sel = body.querySelector("[data-chair]"), scroll = body.querySelector("[data-conversation]"), activityScroll = body.querySelector("[data-activity]"), sidEl = body.querySelector("[data-sid]"), countEl = body.querySelector("[data-count]"), jump = body.querySelector(".jump");
  const activityCountEl = body.querySelector("[data-activity-count]"), conversationCountEl = body.querySelector("[data-conversation-count]");
  const chairStateEl = body.querySelector("[data-chair-state]");
  const sayRow = body.querySelector("[data-say]"), msgEl = body.querySelector("[data-msg]"), sayBtn = sayRow.querySelector("[data-send]"), sayResult = sayRow.querySelector(".result");
  const orderWrap = sayRow.querySelector("[data-orderwrap]"), orderEl = sayRow.querySelector("[data-order]");
  const attachWrap = sayRow.querySelector("[data-attachwrap]"), attachEl = sayRow.querySelector("[data-attach]"), filesEl = sayRow.querySelector("[data-files]");
  // The Conversation lane's target: the bound route (option 0, named for whoever is bound) or a broadcast to the whole arc.
  // Nothing about it is stored, so every mount, send and reload starts on the bound route.
  const targetEl = sayRow.querySelector("[data-target]"), flagsEl = sayRow.querySelector("[data-bc-flags]");
  const priEl = sayRow.querySelector("[data-bc-priority]"), supEl = sayRow.querySelector("[data-bc-supersedes]"), supLabel = sayRow.querySelector("[data-bc-suplabel]");
  let files = [], sending = false, bcChair = "", bcArc = "", bcArcs = null;
  const broadcasting = () => splitTranscript && targetEl.value === "broadcast";
  const supersedeTarget = () => ((bcArcs || room.state?.arcs || []).find((a) => a.arc === room.arc) || {}).supersede_target || null;
  function resetTarget(why) {
    targetEl.value = "route"; priEl.checked = supEl.checked = false;
    if (why) { sayResult.className = "note result"; sayResult.textContent = why; }
  }
  const paintFiles = () => {
    filesEl.replaceChildren(); filesEl.hidden = !files.length;
    files.forEach((file, index) => {
      const chip = document.createElement("span"), remove = document.createElement("button");
      chip.className = "chair-file"; chip.append(document.createTextNode(`${nameOf(file)} · ${(file.size / 1024).toFixed(1)} KB`));
      remove.type = "button"; remove.textContent = "×"; remove.title = `Remove ${nameOf(file)}`;
      remove.addEventListener("click", () => { files.splice(index, 1); paintFiles(); });
      chip.append(remove); filesEl.append(chip);
    });
  };
  const addFiles = (items) => {
    const incoming = Array.from(items || []);
    if (sending || !incoming.length) return;
    if (broadcasting()) { sayResult.textContent = "A broadcast carries no files: switch the target back to attach"; sayResult.className = "note result bad"; return; }
    if (files.length + incoming.length > 10) { sayResult.textContent = "At most 10 files per message"; sayResult.className = "note result bad"; return; }
    files.push(...incoming); paintFiles(); sayResult.textContent = "";
  };
  async function upload(file) {
    const result = await api.upload(`/api/attachment?name=${encodeURIComponent(nameOf(file))}`, file);
    if (!result.id) throw new Error(`${nameOf(file)}: upload returned no attachment id`);
    return result.id;
  }
  const TAIL = 200;   // how far back a fresh open reads; a wall panel wants the live end, not session one
  // opts.compact: a role tile. It watches and reads: no chair picker, no message box (p7 §14.1).
  // opts.bind(): the cockpit's center. Returns bindCenter()'s {key, why, candidates}; the picker becomes
  //   "auto" plus a pin, and opts.onPin(sessionId | "") stores the pin in the workspace.
  // opts.events: the instance whose ROOM EVENTS stand in when there is no transcript to read. A Codex
  //   chair has no .jsonl (oc `_227`): its tile renders from the log, and nothing here asks the vendor.
  if (opts.compact) { body.querySelector(".toolbar").hidden = true; body.querySelector("[data-say]").hidden = true; }
  let chair = opts.chair || PARAMS.get("chair") || "", label = PARAMS.get("label") || "";
  let cursor = 0, lines = 0, conversationLines = 0, activityLines = 0, timer = null, inflight = false, opened = false, mode = "transcript";
  let ringTimer = null, ring = null, ringBusy = false;   // P36-34: the Steward window's live Activity feed (GET /api/activity); ring = {chair, boot, cursor, active, shown}
  let pendingEchoes = [];
  let conversationLoad = 0;
  const tail = followTail(scroll, jump);
  // P20-9: the Conversation keeps the reader's place across a repaint of the same conversation. `shownId` names what is painted
  // (arc|chair); `resume` is the place captured before start() clears the box.
  let shownId = "", resume = null;
  // P20-9: a view hop (display:none, then shown) resets this box to the top. `place` is the last place seen WITH layout: top, the
  // follow flag and the first visible row with its offset are taken synchronously on every scroll (a binary search: a handful of
  // offsetTop reads on clean layout), so a hop right after a scroll loses nothing and no callback runs after the hide. Nothing is recorded while `hidden`
  // (set by the observer's zero-size callback), so the scroll a hide or show fires itself can't overwrite it. The observer restores
  // on the way back to a real size; followTail's own listener runs first (registered above) and may have flipped `following`.
  const place = {top: 0, follow: true, row: null, off: 0};
  let hidden = false;
  scroll.addEventListener("scroll", () => {
    if (hidden || !scroll.clientHeight) return;
    const kids = scroll.children, top = scroll.scrollTop;
    let lo = 0, hi = kids.length;                                    // offsetTop only grows down the box: first row ending below the top
    while (lo < hi) { const mid = (lo + hi) >> 1; if (kids[mid].offsetTop + kids[mid].offsetHeight > top) hi = mid; else lo = mid + 1; }
    place.top = top; place.follow = tail.following;
    place.row = kids[lo] || null; place.off = place.row ? top - place.row.offsetTop : 0;
  }, {passive: true});
  new ResizeObserver(() => {
    if (!scroll.clientHeight) { hidden = true; return; }
    if (!hidden) { if (tail.following) tail.pin(); return; }          // a width change rewraps the rows taller and the browser anchors scrollTop: a reader at the tail stays there; one scrolled up is left alone
    hidden = false;
    if (place.follow) { tail.follow(); tail.pin(); return; }
    tail.release();                                                  // the re-show scroll may have set following; the reader was up the box
    scroll.scrollTop = place.row?.isConnected ? place.row.offsetTop + place.off : place.top;
  }).observe(scroll);
  const activityTail = activityScroll ? followTail(activityScroll) : null;
  // P23-67: activity lines keep only the newest MAX_ACTIVITY, as the Huddle's merged lane does (huddle-activity.js), so a
  // long session's tool output doesn't pile up in the page. In a one-scroll pane only the lines marked data-lane="activity"
  // are trimmed here. A line above the cut says how many went. Conversation lines have their own cap (trimConversation).
  const MAX_ACTIVITY = 600;
  let trimmed = 0;
  const activityCount = () => trimmed ? `${activityLines - trimmed} of ${activityLines}` : `${activityLines}`;
  function trimActivity() {
    const box = activityScroll || scroll, rows = box.querySelectorAll(':scope > [data-lane="activity"]');
    const extra = rows.length - MAX_ACTIVITY;
    if (extra <= 0) return;
    for (let i = 0; i < extra; i++) rows[i].remove();     // the browser's scroll anchoring keeps a reader's place
    trimmed += extra;
    let note = box.querySelector(":scope > [data-trimmed]");
    if (!note) { note = document.createElement("div"); note.className = "note"; note.dataset.trimmed = ""; box.prepend(note); }
    note.textContent = `${trimmed} older activity line${trimmed === 1 ? "" : "s"} trimmed`;
  }
  // P23-67(a): live appends keep the newest convCap conversation rows (a probe on a fresh page grew the renderer ~0.16 MiB per
  // row, unbounded). Only a live append trims, and only down to convCap; "load older" raises convCap to what the reader now
  // holds plus a full cap of live rows, so a page they asked for stays until that many new rows arrive. A pane paged from the route points its
  // "load older" at the oldest row kept, so what was trimmed is one click away; any other pane says how many went.
  const MAX_CONVERSATION = 300, CONV_ROWS = ':scope > :not([data-lane="activity"]):not(.note):not(.empty):not(.optimistic)';
  let convCap = MAX_CONVERSATION, convTrimmed = 0, pagedFromRoute = false;
  const conversationCount = () => convTrimmed ? `${scroll.querySelectorAll(CONV_ROWS).length} shown` : `${conversationLines}`;
  function trimConversation() {
    const rows = scroll.querySelectorAll(CONV_ROWS), extra = rows.length - convCap;
    if (extra <= 0) return;
    for (let i = 0; i < extra; i++) rows[i].remove();
    convTrimmed += extra;
    if (pagedFromRoute) {
      const oldest = [...scroll.querySelectorAll(CONV_ROWS)].find((r) => /^room:\d+$/.test(r.dataset.id || ""));
      if (oldest) { older = oldest.dataset.id; paintOlder(""); }
    } else {
      let note = scroll.querySelector(":scope > [data-conv-trimmed]");
      if (!note) { note = document.createElement("div"); note.className = "note"; note.dataset.convTrimmed = ""; scroll.prepend(note); }
      note.textContent = `${convTrimmed} older conversation line${convTrimmed === 1 ? "" : "s"} trimmed`;
    }
    if (conversationCountEl) conversationCountEl.textContent = conversationCount();
  }
  const lineText = (raw) => {
    let ln = raw; if (typeof raw === "string") try { ln = JSON.parse(raw); } catch (_) { return ""; }
    return String(ln?.text ?? (typeof ln?.message?.content === "string" ? ln.message.content : "")).trim();
  };
  const isUserLine = (raw) => {
    let ln = raw; if (typeof raw === "string") try { ln = JSON.parse(raw); } catch (_) { return false; }
    return String(ln?.type || ln?.role || ln?.message?.role || "").toLowerCase() === "user";
  };
  const sizeComposer = () => {
    msgEl.style.height = "auto";
    msgEl.style.height = `${Math.min(120, Math.max(30, msgEl.scrollHeight))}px`;
    msgEl.style.overflowY = msgEl.scrollHeight > 120 ? "auto" : "hidden";
  };
  const echoPrompt = (text) => {
    if (!splitTranscript) return null;
    const empty = scroll.querySelector(".empty"); if (empty) empty.remove();
    const el = renderDaemonLine({type: "user", role: "user", ts: new Date().toISOString(), text})[0];
    if (!el) return null;
    const echo = {text: text.trim(), el};
    el.classList.add("optimistic"); scroll.appendChild(el); pendingEchoes.push(echo);
    conversationLines++; if (conversationCountEl) conversationCountEl.textContent = conversationCount(); tail.added(1);
    return echo;
  };
  const discardEcho = (echo) => {
    if (!echo) return;
    const index = pendingEchoes.indexOf(echo);
    if (index >= 0) pendingEchoes.splice(index, 1);
    if (echo.el.isConnected) { echo.el.remove(); conversationLines = Math.max(0, conversationLines - 1); }
    if (conversationCountEl) conversationCountEl.textContent = conversationCount();
  };

  if (splitTranscript) bindDivider(body);

  // 🔴 TWO DIFFERENT KEYS ON THE SAME ROW, and they are not interchangeable.
  // The PANE is addressed by session_id: instance names are not unique across the box (three live
  // sessions are named `oc`) and the daemon answers 409 rather than guessing which one.
  // The MESSAGE is addressed by instance: the relay filename is `from_jake_to_<instance>_<n>.md`
  // and the instance is what the doorbell routes on. An undeclared row has no instance to route to.
  const rowFor = (k) => (room.state?.roster || []).find((r) => keyOf(r) === k);
  function paintChairState() {
    if (!chairStateEl) return;
    const r = rowFor(chair), state = String(r?.state || r?.status || "").toLowerCase();
    chairStateEl.className = `work-state-dot${state ? " " + state : ""}`;
    chairStateEl.title = state || "vacant";
    chairStateEl.setAttribute("aria-label", state || "vacant");
  }
  function fillChairs() {
    if (opts.bind) return fillBound();
    const chairs = (room.state?.roster || []).filter((r) => r.instance);
    if (!chair) chair = keyOf(chairs.find((r) => r.status === "busy") || chairs[0] || {}) || "";
    const items = chairs.map((r) => ({value: keyOf(r), label: `${r.seat_label ? `${r.seat_label} (${r.chair})` : r.chair || r.instance} · ${r.state || r.status}${r.session_id ? " · " + shortId(r.session_id) : ""}`, style: `color:${chairColor(r.instance)}`}));
    if (!items.length) items.push({value: "", label: "(no chairs)"});
    // The chair being watched stays in the list even after it leaves the roster.
    if (chair && !items.some((o) => o.value === chair)) items.push({value: chair, label: `${label || chair} · not on roster`});
    setOptions(sel, items, chair);   // never rebuilt under an open popup; see room.js setOptions
    paintSay(); paintChairState();
  }
  // The Steward window says what the owner can do when no OC is seated (G93, owner 881182); every other room keeps "No OC seated on <arc>".
  const ocEmpty = (why) => opts.steward?.() && /^No OC seated on /.test(why || "")
    ? `${opts.ocLabel?.() || "Stew"} isn't seated. Use the Restart the Steward card.` : why;
  // The center: the picker reads "auto: <why>" or a pin, and the bound chair follows the roster.
  let boundWhy = "", boundArc = null;
  function fillBound() {
    const b = opts.bind();
    const arcChanged = boundArc !== room.arc;
    boundArc = room.arc;
    boundWhy = b.why;
    const pinned = b.why.startsWith("pinned");
    const items = [{value: "", label: pinned ? "auto (unpin)" : `auto: ${b.why}`},
                   ...b.candidates.map((r) => ({value: r.session_id, label: `${r.instance || "?"} · ${r.arc || "no arc"} · ${shortId(r.session_id)} · ${r.state || r.status}`,
                                                style: `color:${chairColor(r.instance)}`}))];
    if (pinned && !items.some((o) => o.value === b.key)) items.push({value: b.key, label: `${shortId(b.key)} · not on the roster`});
    setOptions(sel, items, pinned ? b.key : "");
    sel.title = b.why;
    // The Steward window's center reads room events when its session has no transcript to map (a handoff successor has no
    // spawn event, P36 rollout): the events instance follows the bound row on every bind and pin, never a fixed name.
    if (opts.steward?.()) opts.events = b.row ? (b.row.instance || b.row.chair || "") : "";
    if (arcChanged || b.key !== chair) { chair = b.key; label = b.row ? (b.row.chair || b.row.instance) : ""; start(); }
    paintSay(); paintChairState();
    opts.onPop?.(popHref());
  }
  // The pane's own window (↗). The cockpit's bound OC pane opens with split=1 so the popout reads the owner's Conversation (P37-24);
  // a shoulder-surf of any other chair stays the plain transcript. Built live: the OC is bound after mount.
  function popHref() {
    return `/web/chair.html?chair=${encodeURIComponent(chair)}${opts.bind && chair ? "&split=1" : ""}`
      + `${opts.bind && label ? `&label=${encodeURIComponent(label)}` : ""}${FIX_Q ? "&fixtures=1" : ""}`;
  }
  // [OWNER, 2026-09-20 21:17 ET, verbatim, relayed by oc:] "Put an input box at the bottom of the
  // Shoulder Surf screen that lets me message just that session like I'm messaging you here."
  // This is p4 §5.8's prompt box, restored: it POSTs the same endpoint with target: <instance>.
  // A ROOM chair (Phase 2) is not a relay seat: its mail is the room's log, so the box posts
  // /api/say, and gets the `order` checkbox. The broadcast box stays relay-only and always `all`.
  const isRoom = (r) => !!(r && r.origin === "room");
  // Phase 14: the box shows the bound chair's own unsent draft. Every keystroke is saved (below), so leaving a chair or
  // reloading loses nothing; the box is replaced only when the chair changes, never while it is being typed in.
  let boxKey;
  const draftKey = () => { const r = rowFor(chair); return r && r.instance ? drafts.chairKey(r.arc, r.instance) : null; };
  function syncDraft() {
    const key = draftKey();
    if (key === boxKey) return;
    if (boxKey) drafts.put(boxKey, msgEl.value);
    boxKey = key;
    msgEl.value = key ? drafts.get(key) || "" : "";
    sizeComposer();
  }
  // The send echo: the draft is gone only if nothing newer was typed for that chair, and the box is cleared only if it
  // still shows that chair.
  function sentDraft(key, text) {
    drafts.clearIf(key, (d) => typeof d === "string" && d.trim() === text);
    if (key === boxKey && msgEl.value.trim() === text) msgEl.value = "";
  }
  function paintSay() {
    if (!opts.compact) syncDraft();
    const r = rowFor(chair);
    const can = !!(r && r.instance && (isRoom(r) || r.declared));
    // The target names the bound route: "Orchestrator" only when an OC is bound. A change of chair or arc while Broadcast is
    // chosen puts the select back on that route, so a Send never goes somewhere the pane no longer shows.
    targetEl.hidden = !splitTranscript;
    targetEl.options[0].textContent = isOcRow(r) ? opts.ocLabel?.() || "Orchestrator" : (r && (r.seat_label || r.chair || r.instance)) || "Chair";
    if (broadcasting() && (bcChair !== chair || bcArc !== room.arc)) resetTarget(`target reset: the pane's ${bcChair !== chair ? "chair" : "arc"} changed`);
    const bc = broadcasting();
    flagsEl.hidden = !bc;
    const target = supersedeTarget();
    supEl.disabled = !target; if (!target) supEl.checked = false;
    supLabel.title = target ? `Retires ${target}` : "Nothing to supersede on this arc";
    // A broadcast needs no chair and carries no files or order: the attach box stays in place, disabled, and the order box is
    // disabled and unticked (an order is never part of a broadcast).
    // Read-only while sending, never disabled: a disabled focused box drops focus, and the owner sends message after message.
    msgEl.readOnly = sending; msgEl.disabled = !bc && !can; sayBtn.disabled = sending || (!bc && !can);
    attachWrap.hidden = !isRoom(r) && !bc;
    attachWrap.disabled = bc;
    attachEl.disabled = bc || !can || sending;
    orderWrap.hidden = !isRoom(r) && !bc;
    if (bc || !isRoom(r)) orderEl.checked = false;
    orderEl.disabled = bc;
    if (bc) { msgEl.placeholder = `broadcast to every seat on ${room.arc || "the arc"}…`; sayRow.title = "POST /api/broadcast: the whole arc, verbatim"; }
    else if (can && isRoom(r)) { msgEl.placeholder = `message room chair ${r.instance}…`; sayRow.title = `writes a say or order to ${r.instance} in the room's log`; }
    else if (can) { msgEl.placeholder = `message ${r.instance}…`; sayRow.title = `writes from_jake_to_${r.instance}_<n>.md on ${r.arc}`; }
    else { msgEl.placeholder = r ? `${r.chair || r.instance} is undeclared — nothing to route a message to` : "pick a declared chair to message it"; sayRow.title = ""; }
  }
  // A real click on Send focuses the button, and the button is disabled while sending, so focus falls to the page. Put it back in
  // the box only if it was on the button or nowhere at click time and still is: never pull it from where the owner moved it.
  const idle = (el) => el === sayBtn || el === document.body;
  const refocus = (held) => { if (idle(held) && idle(document.activeElement)) msgEl.focus(); };
  // The same POST and payload the dashboard's Broadcast card sends. The box is what you see is what is sent: switching
  // target never touched the text or the chair's draft, and queued files block the send rather than being dropped.
  async function sayBroadcast() {
    const sentText = msgEl.value.trim(), sentKey = draftKey(), arc = room.arc;
    if (sending || !sentText) return;
    const fail = (text) => { sayResult.className = "note result bad"; sayResult.textContent = text; };
    if (files.length) return fail(`NOT SENT: remove the ${files.length} attached file${files.length === 1 ? "" : "s"} or switch the target back; a broadcast carries no files`);
    if (!arc) return fail("NOT SENT: no arc chosen");
    const held = document.activeElement;
    const payload = {arc, target: "all", kind: priEl.checked ? "priority" : "report", body: sentText};
    if (supEl.checked && !supEl.disabled && supersedeTarget()) payload.supersedes = true;
    sending = true; paintSay(); sayResult.className = "note result"; sayResult.textContent = "sending…";
    let sent = false, line = "", bad = false;
    try {
      const r = await api.post("/api/broadcast", payload); sent = true;
      // Sent is sent: the box is cleared before anything else can fail, so one Enter never sends it twice.
      sentDraft(sentKey, sentText); sizeComposer(); resetTarget();
      if (payload.supersedes && !r.supersedes) throw new Error("message sent, but the supersede was not recorded");
      line = r.room ? `Sent as ${r.room} #${r.seq}` : `Sent ${r.filename || r.path}${r.supersedes ? " · retired " + r.supersedes : ""}`;
    } catch (e) { line = sent ? e.message : `NOT SENT: ${e.message}`; bad = true; }
    if (sent) {
      try { bcArcs = (await api.get("/api/state")).arcs || null; }
      catch (e) { line += ` · state not refreshed: ${e.message}`; }   // the send's own colour stands
    }
    sayResult.className = "note result " + (bad ? "bad" : "ok"); sayResult.textContent = line;
    sending = false; paintSay(); refocus(held);
  }
  async function say() {
    if (broadcasting()) return sayBroadcast();
    const held = document.activeElement;
    const r = rowFor(chair), sentText = msgEl.value.trim(), sentFiles = files.slice(), sentKey = draftKey();
    if (sending || !r || !r.instance || (!sentText && !sentFiles.length) || (sentFiles.length && !isRoom(r))) return;
    sending = true; paintSay(); sayResult.className = "note result"; sayResult.textContent = "sending…";
    // Put the optimistic line down before the POST. The room can publish its canonical event over SSE
    // before the POST promise resolves; echoing only after the await made the owner's message appear twice.
    const optimistic = sentFiles.length ? null : echoPrompt(sentText);
    try {
      if (isRoom(r)) {
        const kind = orderEl.checked ? "order" : "say";
        const ids = [];
        for (const file of sentFiles) { sayResult.textContent = `uploading ${nameOf(file)}…`; ids.push(await upload(file)); }
        const out = await api.post("/api/say", {chair: r.instance, kind, body: sentText, ...(ids.length ? {attachments: ids} : {})});
        // The echo is the answer: a 200 without the seq and kind it logged did not log anything we can see.
        if (!out || out.seq == null || out.kind !== kind) {
          discardEcho(optimistic);
          sayResult.className = "note result bad";
          sayResult.textContent = `the daemon said OK but its answer has no ${out && out.seq == null ? "seq" : "matching kind"} — do not assume ${r.instance} got it`;
          return;
        }
        sayResult.className = "note result ok"; sayResult.textContent = `${out.kind} #${out.seq} → ${[].concat(out.to).join(", ")}`;
        sentDraft(sentKey, sentText);
        if (ids.length) { files = files.filter((file) => !sentFiles.includes(file)); paintFiles(); }
        orderEl.checked = false; sizeComposer();
      } else {
        const out = await api.post("/api/broadcast", {arc: r.arc, target: r.instance, kind: "report", body: sentText});
        sayResult.className = "note result ok"; sayResult.textContent = `wrote ${out.filename || out.path}`;
        sentDraft(sentKey, sentText); sizeComposer();
      }
    } catch (e) { discardEcho(optimistic); sayResult.className = "note result bad"; sayResult.textContent = `NOT SENT: ${e.message}`; }
    finally { sending = false; paintSay(); refocus(held); }
  }
  function start() {
    if (files.length) { files = []; paintFiles(); sayResult.className = "note result"; sayResult.textContent = "attachments cleared when changing chairs"; }
    if (shownId && scroll.clientHeight) resume = {id: shownId, top: scroll.scrollTop, follow: tail.following};   // before the clear below; a second start() before the load lands keeps the first capture
    shownId = "";
    clearInterval(timer); clearInterval(ringTimer); ringTimer = ring = null; scroll.replaceChildren(); if (activityScroll) activityScroll.replaceChildren(); cursor = 0; lines = 0; conversationLines = 0; activityLines = 0; trimmed = 0; convCap = MAX_CONVERSATION; convTrimmed = 0; pagedFromRoute = false; pendingEchoes = []; conversationLoad++; inflight = false; older = null; opened = false; mode = "transcript"; clearError(body); countEl.textContent = ""; sidEl.textContent = "";
    if (activityCountEl) activityCountEl.textContent = "";
    if (conversationCountEl) conversationCountEl.textContent = "";
    if (!chair) { scroll.innerHTML = `<div class="empty">${esc(opts.bind ? ocEmpty(boundWhy) || "pick a chair" : "pick a chair")}</div>`; return; }
    if (opts.onChair) opts.onChair(chair);
    if (splitTranscript) loadRoomConversation(conversationLoad);
    poll(); timer = setInterval(() => room.whenFree(poll), POLL_MS);
  }
  const conversationIdentity = () => {
    const row = rowFor(chair) || (opts.bind ? opts.bind().row : null);
    return row && (!opts.bind || row.arc === room.arc) ? {arc: row.arc, chair: row.chair || row.instance, row} : null;
  };
  const directConversationEvent = (ev, identity = conversationIdentity()) => selects(ev, identity?.arc, identity?.chair);
  const roomConversationLine = (ev) => bubble(ev, {self: conversationIdentity()?.chair});
  // oc#41 (cxu#71): the OC pane pages the owner's Conversation from the room's one index (GET /api/conversation, the room
  // half 7ae5c04), so a busy room never pushes older messages out of reach. Any other chair reads the last 2000 arc
  // events as before, and so does an OC pane the route refuses, which then SAYS so rather than quietly showing less.
  let older = null;   // the route's older_before: the `before` of the next older page, or null when there is none
  const conversationPage = (identity, before) => api.get(`/api/conversation?arc=${encodeURIComponent(identity.arc)}&seat=OC`
    + `&limit=${TAIL}${before ? `&before=${encodeURIComponent(before)}` : ""}`);
  async function streamConversation(identity) {
    const since = Math.max(0, Number(room.state?.cursor || 0) - 2000);
    const r = await api.get(`/api/stream?arc=${encodeURIComponent(identity.arc)}&since=${since}&limit=2000`);
    return (r.events || []).filter((ev) => directConversationEvent(ev, identity)).slice(-TAIL);
  }
  function paintOlder(note) {
    scroll.querySelector("[data-older]")?.remove();
    if (!older && !note) return;
    const d = document.createElement("div");
    d.className = "note"; d.dataset.older = "";
    d.innerHTML = older ? `<button class="quiet" data-load-older>load older</button>` : esc(note);
    scroll.prepend(d);
  }
  async function loadRoomConversation(loadId) {
    const identity = conversationIdentity();
    if (!identity) return;
    let nextOlder = null, viaRoute = false;   // `older` is set only once this load is known current (a stale load must not clobber it)
    try {
      let events = null, note = "", emptyMessage = "no direct messages with this seat yet";
      if (isOcRow(identity.row)) {
        try {
          const r = await conversationPage(identity);
          if (loadId !== conversationLoad) return;
          if (r?.identity?.arc !== identity.arc || r?.identity?.chair !== identity.chair)
            throw new Error(r?.identity?.chair ? `the room's OC is ${r.identity.chair} on ${r.identity.arc || "another arc"}, not ${identity.chair} on ${identity.arc}` : `No OC seated on ${identity.arc}`);
          events = (r.events || []).filter((ev) => directConversationEvent(ev, identity));
          nextOlder = r.more ? r.older_before : null; viaRoute = true;
        } catch (e) {
          if (opts.bind && /No OC seated on /.test(e.message)) { events = []; emptyMessage = ocEmpty(e.message); }
          else note = `older history unavailable: ${e.message}`;
        }
      }
      if (!events) events = await streamConversation(identity);
      if (loadId !== conversationLoad) return;
      older = nextOlder; pagedFromRoute = viaRoute; convCap = MAX_CONVERSATION; convTrimmed = 0;
      // A row the append handler added while the fetch was in flight is newer than the page; and an optimistic echo is not in it until
      // its own event is. Both survive the repaint (an echo only when the page does not already carry the owner's same text).
      const ids = new Set(events.map((ev) => ev.id)), jakeTexts = events.filter((ev) => ev.from === "jake").map((ev) => String(ev.body || "").trim());
      const echoEls = new Set();
      pendingEchoes = pendingEchoes.filter((echo) => jakeTexts.includes(echo.text) ? false : (echoEls.add(echo.el), true));
      const kept = [...scroll.children].filter((el) => echoEls.has(el) || (el.dataset.id && !ids.has(el.dataset.id)));
      scroll.replaceChildren();
      for (const ev of events) scroll.appendChild(roomConversationLine(ev));
      for (const el of kept) scroll.appendChild(el);
      conversationLines = events.length + kept.length;
      if (conversationCountEl) conversationCountEl.textContent = conversationCount();
      if (!events.length && !kept.length) scroll.innerHTML = `<div class="empty">${esc(emptyMessage)}</div>`;
      paintOlder(note);
      // The same conversation (arc and seat) comes back to where the reader was; another one starts at its tail.
      const id = `${identity.arc}|${identity.chair}`, same = resume?.id === id;
      if (!same) tail.follow();
      tail.repainted();
      if (same && !resume.follow) scroll.scrollTop = resume.top;
      shownId = id; resume = null;
    } catch (e) { if (loadId === conversationLoad) showError(body, e, "conversation unreadable"); }
  }
  async function loadOlder(button) {
    const identity = conversationIdentity(), loadId = conversationLoad, before = older;
    if (!identity || !before) return;
    button.disabled = true;
    try {
      const r = await conversationPage(identity, before);
      if (loadId !== conversationLoad) return;
      if (r?.identity?.arc !== identity.arc || r?.identity?.chair !== identity.chair) throw new Error(`conversation identity changed on ${identity.arc}`);
      const height = scroll.scrollHeight, top = scroll.scrollTop, frag = document.createDocumentFragment();
      const events = (r.events || []).filter((ev) => directConversationEvent(ev, identity));
      for (const ev of events) frag.appendChild(roomConversationLine(ev));
      scroll.querySelector("[data-older]")?.remove();
      scroll.querySelector(".empty")?.remove();
      scroll.prepend(frag);
      older = r.more ? r.older_before : null;
      conversationLines += events.length;
      convCap = Math.max(convCap, scroll.querySelectorAll(CONV_ROWS).length + MAX_CONVERSATION);   // asked for: kept, with a full cap of live rows to come
      if (conversationCountEl) conversationCountEl.textContent = conversationCount();
      paintOlder("");
      scroll.scrollTop = top + (scroll.scrollHeight - height);     // the reader stays on the message they were reading
    } catch (e) { if (loadId === conversationLoad) { older = null; paintOlder(`older page unavailable: ${e.message}`); } }
  }
  scroll.addEventListener("click", (e) => { const b = e.target.closest("[data-load-older]"); if (b && !b.disabled) loadOlder(b); });
  // ---- the room-events feed: what the log says this chair did, for a chair with no transcript ----
  const ofChair = (ev) => (!opts.bind || ev.arc === room.arc) && (ev.from === opts.events || (ev.meta || {}).chair === opts.events);
  // A vendor's items arrive as room events with `meta.item` naming what they were (codex.room_events):
  // drawn like a transcript's lines, so a Codex tile reads like a Claude one. Anything else: one line.
  function eventLine(ev) {
    const d = document.createElement("div");
    d.dataset.id = ev.id;
    const m = ev.meta || {}, t = `<span class="t">${fmtTime(ev.ts)}</span>`;
    const status = m.status ? ` · ${esc(m.status)}${m.status === "declined" ? " ⚠" : ""}` : "";
    if (m.item === "agentMessage" || m.item === "userMessage") {
      d.className = "ln ev " + (m.item === "userMessage" ? "user" : "assistant");
      if (m.item === "agentMessage" && /^\[thinking\]/i.test(String(ev.body || "").trim())) d.hidden = true;
      d.innerHTML = t + md(ev.body || "");
    } else if (m.item === "commandExecution" || m.item === "fileChange") {
      d.className = "ln ev tool";
      const mark = m.status === "declined" || m.status === "failed" ? "✗" : "✓";
      const what = m.item === "commandExecution" ? `${mark} Command · ${oneLine(ev.body, 54)}` : `${mark} Files · ${baseName(oneLine(ev.body, 100))}`;
      d.innerHTML = `<div class="line">${t}${esc(what)}${status}</div><div class="full"><pre>${esc(ev.body || "")}</pre></div>`;
      d.querySelector(".line").addEventListener("click", () => d.classList.toggle("open"));
    } else if (m.event === "turn") {
      d.className = "ln ev sys";
      d.innerHTML = `${t}turn ${esc(m.status || "")}${m.duration_ms != null ? ` in ${(m.duration_ms / 1000).toFixed(1)} s` : ""}`;
    } else {
      d.className = "ln ev " + (ev.kind === "system" ? "sys" : "assistant");
      const head = (ev.subject || (ev.body || "").split("\n")[0] || "").trim();
      d.innerHTML = `${t}<span class="tag">${esc(ev.kind)}</span> ${esc(oneLine(head, 240))}`;
    }
    return d;
  }
  async function toEvents(why) {
    const loadId = conversationLoad, arc = opts.bind ? room.arc : "";
    clearInterval(timer); timer = null; clearInterval(ringTimer); ringTimer = ring = null; mode = "events"; if (!splitTranscript) { scroll.replaceChildren(); conversationLines = 0; convCap = MAX_CONVERSATION; convTrimmed = 0; }
    if (activityScroll) activityScroll.replaceChildren(); lines = 0; activityLines = 0; trimmed = 0;
    sidEl.textContent = `${opts.events} · room events (${why})`;
    try {
      const r = await api.get(`/api/stream?from=${encodeURIComponent(opts.events)}&limit=${TAIL}${arc ? `&arc=${encodeURIComponent(arc)}` : ""}`);
      if (loadId !== conversationLoad) return;
      const evs = (r.events || []).filter((ev) => (!arc || ev.arc === arc) && !isRoomInboxWake(ev.body) && !(splitTranscript && directConversationEvent(ev))).slice(-TAIL);
      for (const ev of evs) {
        if (body.querySelector(`[data-id="${CSS.escape(ev.id)}"]`)) continue;   // an append that landed while this page was in flight (cc1#13)
        const line = eventLine(ev), activity = splitTranscript || line.classList.contains("tool") || line.classList.contains("sys");
        if (activity) line.dataset.lane = "activity";
        (activity && activityScroll ? activityScroll : scroll).appendChild(line);
        activity ? activityLines++ : conversationLines++;
      }
      lines = evs.length;
      trimActivity();
      if (!lines) (activityScroll || scroll).innerHTML = `<div class="empty">no room events from ${esc(opts.events)} yet</div>`;
      countEl.textContent = `${lines} room events`;
      if (activityCountEl) activityCountEl.textContent = activityCount();
      tail.repainted(); if (activityTail) activityTail.repainted();
      if (opts.steward?.() && activityScroll) { pollRing(loadId); ringTimer = setInterval(() => room.whenFree(() => pollRing(loadId)), POLL_MS); }
    } catch (e) { if (loadId === conversationLoad) showError(body, e, `room events unreadable for ${opts.events}`); }
  }
  // P36-34: in the Steward window the Activity lane shows what the seat is doing (the room's per-chair ring: text, tool calls,
  // results), not its mail. Ring items replace the room-event rows once the ring returns any; an empty or failed read leaves the
  // room events. The ring's ids restart with the daemon, so a new boot_id or a different bound chair starts the cursor over.
  async function pollRing(loadId) {
    if (loadId !== conversationLoad || mode !== "events") return;
    const target = opts.events;
    if (!target) return;
    if (ring && ring.chair !== target) ring = null;
    if (ringBusy) return; ringBusy = true;   // one read in flight, as poll() keeps
    try {
      let r = await api.get(`/api/activity?chair=${encodeURIComponent(target)}&since=${ring ? ring.cursor : 0}`);
      if (loadId !== conversationLoad || mode !== "events") return;
      if (ring && ring.boot !== r.boot_id) {
        r = await api.get(`/api/activity?chair=${encodeURIComponent(target)}&since=0`);
        if (loadId !== conversationLoad || mode !== "events") return;
        if (ring.active && !(r.items || []).length) return void setTimeout(() => toEvents("ring restarted, no items yet"));   // a restarted host's ring starts empty: the room events come back, not a blank lane
        if (ring.active) { activityScroll.replaceChildren(); activityLines = 0; trimmed = 0; ring.shown = 0; }
      }
      ring = ring || {chair: target, boot: r.boot_id, cursor: 0, active: false, shown: 0};
      ring.boot = r.boot_id; ring.cursor = r.cursor;
      const items = r.items || [];
      if (!items.length) return;
      if (!ring.active) { activityScroll.replaceChildren(); activityLines = 0; trimmed = 0; ring.active = true; }
      for (const it of items) {
        const line = document.createElement("div");
        line.className = "ln ev " + (it.kind === "text" ? "assistant" : it.kind === "tool" ? "tool" : "sys"); line.dataset.lane = "activity";
        line.innerHTML = `<span class="tag">${esc(it.kind)}</span> ${esc(oneLine(it.body, 400))}`;
        activityScroll.appendChild(line); activityLines++; ring.shown++;
      }
      trimActivity();
      countEl.textContent = `${ring.shown} activity items`;
      if (activityCountEl) activityCountEl.textContent = activityCount();
      activityTail.added(items.length);
    } catch (_) { /* a failed ring read never blanks the lane: the room events stay */ }
    finally { ringBusy = false; }
  }
  room.on("append", (ev) => {
    if (splitTranscript && directConversationEvent(ev) && !scroll.querySelector(`[data-id="${CSS.escape(ev.id)}"]`)) {
      const empty = scroll.querySelector(".empty"); if (empty) empty.remove();
      if (ev.from === "jake") {
        const pending = pendingEchoes.findIndex((echo) => echo.text === String(ev.body || "").trim());
        if (pending >= 0) { pendingEchoes[pending].el.remove(); pendingEchoes.splice(pending, 1); conversationLines = Math.max(0, conversationLines - 1); }
      }
      scroll.appendChild(roomConversationLine(ev)); conversationLines++;
      trimConversation();
      if (conversationCountEl) conversationCountEl.textContent = conversationCount();
      tail.added(1);
    }
    if (mode !== "events" || (ring?.active && splitTranscript) || !ofChair(ev) || isRoomInboxWake(ev.body) || (splitTranscript && directConversationEvent(ev)) || body.querySelector(`[data-id="${CSS.escape(ev.id)}"]`)) return;
    const e = (activityScroll || scroll).querySelector(".empty"); if (e) e.remove();
    const line = eventLine(ev), activity = splitTranscript || line.classList.contains("tool") || line.classList.contains("sys");
    if (activity) line.dataset.lane = "activity";
    (activity && activityScroll ? activityScroll : scroll).appendChild(line); lines++; activity ? activityLines++ : conversationLines++;
    if (activity) trimActivity(); else trimConversation();
    countEl.textContent = `${lines} room events`; activity ? activityTail?.added(1) : tail.added(1);
    if (activityCountEl) activityCountEl.textContent = activityCount();
  });
  async function poll() {
    if (inflight || !chair || mode !== "transcript") return; inflight = true;
    const loadId = conversationLoad, polledChair = chair, arc = opts.bind ? room.arc : "";
    try {
      const r = await api.get(`/api/chair/${encodeURIComponent(polledChair)}/transcript?since=${cursor}&limit=${TAIL}${arc ? `&arc=${encodeURIComponent(arc)}` : ""}`);
      if (loadId !== conversationLoad || polledChair !== chair) return;
      clearError(body);
      if (r.chair) label = r.chair;
      const seatLabel = r.chair && (room.state?.roster || []).find((x) => x.chair === r.chair && x.seat_label)?.seat_label;
      sidEl.textContent = [seatLabel ? `${seatLabel} (${r.chair})` : r.chair || label, r.session_id ? "session " + shortId(r.session_id) : ""].filter(Boolean).join(" · ");
      // 🔴 Open at the TAIL. Early lines are filtered as unrenderable, so `since=0` can return an empty
      // page on a long transcript and paint a blank pane — measured on the live daemon, 20:58.
      if (!opened) {
        opened = true;
        const start = Math.max(0, (r.total || 0) - TAIL);
        if (start > (r.cursor || 0)) { cursor = start; inflight = false; return poll(); }
      }
      const conversationFrag = document.createDocumentFragment(), activityFrag = document.createDocumentFragment();
      let added = 0, addedConversation = 0, addedActivity = 0;
      for (const raw of r.lines || []) {
        const kind = transcriptLane(raw), lane = splitTranscript ? kind : "conversation";
        if (!splitTranscript && lane === "conversation" && isUserLine(raw)) {
          const pending = pendingEchoes.findIndex((echo) => echo.text === lineText(raw));
          if (pending >= 0) {
            pendingEchoes[pending].el.remove(); pendingEchoes.splice(pending, 1);
            conversationLines = Math.max(0, conversationLines - 1);
          }
        }
        for (const el of renderLine(raw)) {
          if (splitTranscript && lane === "conversation") continue;
          // A one-scroll pane trims tool and raw rows only: a reply is conversation, like the owner's prompt (P23-69, REV 598146).
          if (splitTranscript ? kind === "activity" : el.matches(".tool, .raw")) el.dataset.lane = "activity";
          (lane === "activity" ? activityFrag : conversationFrag).appendChild(el);
          added++; lane === "activity" ? addedActivity++ : addedConversation++;
        }
      }
      if (addedConversation) { scroll.appendChild(conversationFrag); conversationLines += addedConversation; tail.added(addedConversation); }
      if (addedActivity && activityScroll) { activityScroll.appendChild(activityFrag); activityLines += addedActivity; activityTail.added(addedActivity); }
      else if (addedActivity) { scroll.appendChild(activityFrag); conversationLines += addedActivity; tail.added(addedActivity); }
      if (added) { lines += added; trimActivity(); trimConversation(); }
      const before = cursor;
      if (r.cursor != null) cursor = r.cursor;
      countEl.textContent = `${lines} lines · cursor ${cursor}${r.total != null ? " of " + r.total : ""}`;
      if (activityCountEl) activityCountEl.textContent = activityCount();
      if (conversationCountEl) conversationCountEl.textContent = conversationCount();
      if (!lines && !(r.lines || []).length && !scroll.children.length) {
        scroll.innerHTML = "";
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.textContent = r.note || "transcript is empty so far";     // the daemon may say why a seat has none
        scroll.appendChild(empty);
      }
      else if (added) { const e = scroll.querySelector(".empty"); if (e) e.remove(); }
      // A long backlog: keep pulling pages without waiting for the next tick. The daemon skips
      // vendor bookkeeping lines, so `lines` can be short while `cursor` still moves.
      if (cursor > before && ((r.total != null && cursor < r.total) || (r.lines || []).length >= TAIL)) { inflight = false; return poll(); }
    } catch (e) {
      if (loadId !== conversationLoad || polledChair !== chair) return;
      // No transcript to read (a Codex chair has none, or the daemon cannot map this session): the log
      // still knows what the chair did. Only a chair that was handed `opts.events` falls back; the
      // plain shoulder-surf keeps its loud error.
      if (opts.events && !lines) { inflight = false; return toEvents(e.message.slice(0, 80)); }
      showError(body, e, `transcript unreadable for ${chair}`);
    }
    finally { if (loadId === conversationLoad) inflight = false; }
  }
  sel.addEventListener("change", () => {
    if (opts.bind) { if (opts.onPin) opts.onPin(sel.value); fillBound(); return; }
    chair = sel.value; start(); paintSay();
  });
  sayBtn.addEventListener("click", say);
  attachWrap.addEventListener("click", () => attachEl.click());
  attachEl.addEventListener("change", () => { addFiles(attachEl.files); attachEl.value = ""; });
  // In Broadcast mode paste and drop still land in addFiles, which refuses them out loud.
  const takesFiles = () => isRoom(rowFor(chair)) || broadcasting();
  msgEl.addEventListener("paste", (e) => {
    const pasted = Array.from(e.clipboardData?.files || []);
    if (pasted.length && takesFiles()) { e.preventDefault(); addFiles(pasted); }
  });
  sayRow.addEventListener("dragover", (e) => { if (takesFiles() && Array.from(e.dataTransfer?.types || []).includes("Files")) { e.preventDefault(); sayRow.classList.add("drag-files"); } });
  sayRow.addEventListener("dragleave", (e) => { if (!sayRow.contains(e.relatedTarget)) sayRow.classList.remove("drag-files"); });
  sayRow.addEventListener("drop", (e) => { sayRow.classList.remove("drag-files"); if (takesFiles() && e.dataTransfer?.files.length) { e.preventDefault(); addFiles(e.dataTransfer.files); } });
  targetEl.addEventListener("change", () => { bcChair = chair; bcArc = room.arc; if (broadcasting()) { sayResult.textContent = ""; sayResult.className = "note result"; } priEl.checked = supEl.checked = false; paintSay(); });
  msgEl.addEventListener("input", () => { sizeComposer(); if (boxKey) drafts.put(boxKey, msgEl.value); });
  msgEl.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.shiftKey) return;
    e.preventDefault(); say();
  });
  sizeComposer();
  room.on("state", () => { bcArcs = null; fillChairs(); if (!timer && mode === "transcript") start(); });
  room.on("roster", fillChairs);
  room.on("reset", () => { clearInterval(timer); timer = null; showError(body, new Error("daemon restarted: re-reading the transcript"), "stale"); });
  room.on("error", (e) => showError(body, e, errorLabel(e)));
  return {title: opts.bind ? "OC" : "Shoulder-surf", pop: popHref(), popHref,
          // A tile switching instance: the chair key, and the instance whose room events stand in for it.
          setChair(c, events) { if (events !== undefined) opts.events = events; chair = c; fillChairs(); start(); },
          rebind() { if (opts.bind) fillBound(); },          stop() { clearInterval(timer); timer = null; clearInterval(ringTimer); ringTimer = null; mode = "stopped"; }};
}
