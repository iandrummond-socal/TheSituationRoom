// panels/roster.js — §5.7 THE ROSTER. Relay seats are display only. A ROOM chair (origin "room") also gets the controls
// the room offers it: spawn, resume, start fresh, remove, and on an OC row Switch, Replace, hand-off, Stop and the pick.
// One row per chair: label, seat, vendor, session id short, state, last event age, unread.
import {room, api, esc, shortId, ageLabel, fmtDateTime, chairColor, showError, errorLabel, clearError, store, FIX_Q} from "/web/room.js";
import {rowKey} from "/web/panel.js";
import {contextView, meterHtml} from "/web/panels/context-view.mjs";
import {teamChip} from "/web/panels/team-chip.mjs";
import * as guestList from "/web/panels/guests.js";
import * as spawnWait from "/web/panels/spawnwait.js";

const MODEL_LABELS = {
  codex: {"gpt-5.6-sol": "Sol 5.6", "gpt-6-sol": "Sol 6", "gpt-6.1-sol": "Sol 6.1"},
  claude: {"claude-opus-5-5": "Opus 5.5", "claude-opus-5-5[1m]": "Opus 5.5",
    "claude-sonnet-5[1m]": "Sonnet 5", "claude-sonnet-5-5": "Sonnet 5.5", "claude-fable-5-2": "Fable 5.2"}
};

// The seat's model as the pills write it (the launched id, a friendly name when known); the compact Roster card (P39) shows this alone.
export function modelLabel(r) {
  const vendor = r.vendor || "vendor unknown", model = r.model || "model unknown";
  return Object.hasOwn(MODEL_LABELS, vendor) && Object.hasOwn(MODEL_LABELS[vendor], model) ? MODEL_LABELS[vendor][model] : model;
}

export function modelPills(r) {
  const vendor = r.vendor || "vendor unknown";
  const vendorLabel = vendor === "codex" ? "Codex" : vendor === "claude" ? "Claude" : vendor;
  const label = modelLabel(r);
  const tone = vendor === "codex" || vendor === "claude" ? ` vendor-${vendor}` : "";
  return `<span class="team-models"><span class="team-model-pill${tone}" title="${esc(vendor)}">${esc(vendorLabel)}</span><span class="team-model-pill${tone}" title="${esc(r.model ? `Launched model: ${r.model}` : "Launched model unknown")}">${esc(label)}</span></span>`;
}

// oc#262: where a warm handoff stands (row.handoff, from Occupancy.handoff_phase). An extra label beside the observed
// state, never in its place: the state decides who is in the room, the label says what is happening to the seat.
const HANDOFF_WORDS = {requested: "handoff requested", booting: "successor booting", waiting: "successor ready, waits for idle",
                       promoting: "successor promoting", lease: "handed off, predecessor winding down"};
export const handoffLabel = (r) => {
  const h = r?.handoff;
  if (!h || !HANDOFF_WORDS[h.phase]) return "";
  return HANDOFF_WORDS[h.phase] + (h.candidate_generation ? ` (g${h.candidate_generation})` : "");
};

// ONE row per seat (cxw's QC #3: "the roster can show multiple rows named oc"). A seat is (arc, instance):
// the same name on two arcs is two seats and stays two rows, but two rows for ONE seat (the room's own row
// and the relay's, or a live session and a stale declaration) fold into one. The room's row wins, then a
// live one; the others ride along as `witnesses`, shown on hover, so nothing a source said is dropped.
export function mergeRows(rows) {
  const out = [], bySeat = new Map();
  const rank = (r) => (r.origin === "room" ? 0 : 2) + (["busy", "idle"].includes(r.state || r.status) ? 0 : 1);
  for (const r of rows || []) {
    if (!r.instance) { out.push(r); continue; }
    const k = `${r.arc || ""}\u0001${r.instance}`;
    const had = bySeat.get(k);
    if (!had) { const m = {...r, witnesses: []}; bySeat.set(k, m); out.push(m); continue; }
    const [win, lose] = rank(r) < rank(had) ? [{...r, witnesses: had.witnesses}, had] : [had, r];
    win.witnesses = [...win.witnesses, {origin: lose.origin || "relay", state: lose.state || lose.status, session_id: lose.session_id}];
    if (win !== had) { out[out.indexOf(had)] = win; bySeat.set(k, win); }
  }
  return out;
}

// The Roster and every summary of it share one definition of busy/idle. Callers decide which rows are
// visible (for example, the declared-only toggle); this helper decides the numbers shown to the owner.
export function stateCounts(rows) {
  const stateOf = (r) => r.state || r.status;
  const busy = rows.filter((r) => stateOf(r) === "busy").length;
  const idle = rows.filter((r) => stateOf(r) === "idle").length;
  return {busy, idle, other: rows.length - busy - idle, total: rows.length};
}

// oc#60: one checkbox per named permission the room offers (config.permissions, sealed in roomconfig). It shows the
// GRANTED value from the seat registry; rules.toml says what each one allows. Filesystem launch scope for Edit Skills,
// Configs and Use Disk changes at the next spawn. oc#105: shared by the Full roster table and Dashboard cards.
const nextSpawn = (perm) => (room.state?.config?.launch_permissions || []).includes(perm);
export function permBoxes(r, compact = false) {
  if (r.origin !== "room") return "";
  const conf = room.state?.config?.chairs?.[r.chair];
  const offered = Object.entries(room.state?.config?.permissions || {});     // [name, label]
  if (!conf || !offered.length) return "";
  const held = conf.permissions || [];
  const short = {"read-only shell": "shell"};     // the cards use the owner's names (room:78132, 88902)
  return offered.map(([p, label]) => {
    const display = label || p;
    const when = nextSpawn(p) ? "next spawn" : "next tool call";
    return ` <label class="quiet" title="Permission ${esc(p)}: rules.toml says what it allows; it applies from this chair's ${when}"><input type="checkbox" data-seat-perm="${esc(r.chair)}" data-perm="${esc(p)}" ${held.includes(p) ? "checked" : ""}> ${esc(compact ? short[display.toLowerCase()] || display : display)}${!compact && nextSpawn(p) ? " (next spawn)" : ""}</label>`;
  }).join("");
}

// oc#60: ONE POST, then the room's state is re-read, and the proof is the granted list there, not the 200 (cxc2
// room:38507: success only after the persisted echo; a refusal names why). Returns the result line for the caller
// to paint where the tick happened: {tone: ok|warn|bad, text}.
export async function grantPermission(name, perm, on) {
  try {
    const r = await api.post("/api/seat", {op: "permission", name, permission: perm, enabled: on});
    await room.refetchState();
    const now = (room.state?.config?.chairs?.[name]?.permissions || []).includes(perm);
    if (r?.seat !== name || now !== on)
      return {tone: "bad", text: `Permission ${perm} for ${name}: the room said OK, but its state reads ${now ? "granted" : "not granted"}. Do not assume it changed.${r?.audit_error ? " " + r.audit_error : ""}`};
    if (r.audit_error)
      return {tone: "warn", text: `Permission ${perm} for ${name}: ${r.audit_error}`};
    if (typeof r.event !== "string" || !/^room:\d+$/.test(r.event))
      return {tone: "bad", text: `Permission ${perm} for ${name}: state reads ${now ? "granted" : "not granted"}, but the room returned no seat_permission event. Do not assume it was recorded.`};
    return {tone: "ok", text: `Permission ${perm} ${on ? "granted to" : "revoked from"} ${name} (${r.event}). It applies from the chair's ${nextSpawn(perm) ? "next spawn" : "next tool call"}.`};
  } catch (e) {
    return {tone: "warn", text: `Permission ${perm} for ${name} REFUSED: ${e.message}`};
  }
}

function headroom(r) {
  return meterHtml(contextView(r));
}

export function mount(body) {
  // Status is the column the owner reads from across the room, so it comes early and the table never
  // scrolls sideways to reach it. arc and cwd ride in the row's tooltip instead of a column.
  // Add a seat from the room's role and model catalog. The server assigns its identity.
  body.innerHTML = `<div class="toolbar"><label><input type="checkbox" data-declared> declared chairs only</label><span style="flex:1"></span><span class="note"></span></div>
    <div class="toolbar" data-seatadd><b>Add seat</b>
      <select data-seat-role aria-label="Role"></select> <span class="quiet">Another role? Ask OC (seat roles op).</span>
      <select data-seat-vendor aria-label="Vendor"></select>
      <select data-seat-model aria-label="Model"></select>
      <select data-seat-tree aria-label="Where the seat works"><option value="own">works in its own folder</option><option value="project">works in the project repo</option></select>
      <button data-seat-add>Add</button></div>
    <div class="note result" data-seatres hidden></div>
    <div class="note result" data-spawnres hidden></div>
    <div class="note result" data-renameres hidden></div>
    <div class="scroll"><table><thead><tr>
      <th>name</th><th>status</th><th>headroom</th><th>last</th><th>unread</th><th>seat</th><th>vendor</th><th>session</th>
    </tr></thead><tbody></tbody></table></div>`;
  const tbody = body.querySelector("tbody"), note = body.querySelector(".note"), onlyDeclared = body.querySelector("[data-declared]");
  const spawnRes = body.querySelector("[data-spawnres]"), renameRes = body.querySelector("[data-renameres]");
  const seatRes = body.querySelector("[data-seatres]"), seatAdd = body.querySelector("[data-seatadd]");
  let rows = [], stamped = Date.now();
  let renaming = null;
  let holdEdit = null;
  const inflight = new Set();   // chairs with a spawn POST out; survives every repaint
  onlyDeclared.checked = store.get("roster.declaredOnly", true);
  onlyDeclared.addEventListener("change", () => {
    store.set("roster.declaredOnly", onlyDeclared.checked); paint(); room.emit("rosterFilter", onlyDeclared.checked);
  });

  // Relay seats carry `status` (busy|idle|vacant). Room chairs carry `state` from p4 §5.7's set.
  const stateOf = (r) => r.state || r.status;
  // Every state the room can say. An unlisted one renders as `unknown`, which is styled like an error,
  // so a normal state missing from this list looks like a fault: `starting` did, on the walk.
  const statusClass = (s) => ["busy", "idle", "vacant", "waiting-approval", "detached", "handing-off",
                              "starting", "resuming", "stopping"].includes(s) ? s : "unknown";
  // oc#218: a detached seat offers what the room proved it may do (r.recover, from Occupancy.recovery), never what its state
  // alone suggests. Each button sends the generation this row showed, so a click can't land on a successor.
  function recoverButtons(r) {
    const rec = r.recover, busy = inflight.has(r.instance);
    if (rec.blocked) return ` <span class="note" data-recover-blocked title="the room will not release this seat">${esc(rec.blocked)}</span>`;
    const btn = (verb, label, tip) => ` <button class="spawn" data-spawn="${esc(r.instance)}" data-verb="${verb}" data-generation="${esc(rec.generation)}" ${busy ? "disabled" : ""} title="${tip}">${busy ? label + "…" : label}</button>`;
    return (rec.resume ? btn("resume", "Resume", "resume this seat's last session in a new pane") : "")
      + (rec.fresh ? btn("fresh", "Start fresh", "start a new session in this seat") : "");
  }
  // oc#246: a dead or vacant OC can change vendor in place. The click releases the dead occupant at the generation this row
  // showed (the room refuses a live one), swaps the seat, then starts it fresh: a resume never crosses vendors.
  // The switch offers every vendor the sealed catalog registers (claude, codex, opencode), never a fixed pair.
  let switchEdit = null;      // {chair, vendor, model}: the switch being picked, one row at a time
  function ocSwitchButton(r) {
    const rec = r.recover, ready = rec ? !rec.blocked && rec.fresh : stateOf(r) === "vacant";
    const cat = room.state?.config?.catalog || {};
    if (r.origin !== "room" || r.role !== "OC" || !r.chair || !ready || !cat[r.vendor]) return "";
    const t = r.oc_target;    // oc#264: a pending pick is what Switch applies
    if (switchEdit?.chair !== r.chair) {
      const want = t?.vendor && cat[t.vendor] ? t.vendor : Object.keys(cat).find((v) => v !== r.vendor) || r.vendor;
      return ` <button class="quiet" data-oc-switch-open data-oc-chair="${esc(r.chair)}" ${inflight.has(r.chair) ? "disabled" : ""} title="release this OC if it is dead, switch it to ${esc(want)}, and start it fresh (its old session stays history)">Change</button>`;
    }
    const ids = cat[switchEdit.vendor]?.ids || [], opt = (v, cur) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(v)}</option>`;
    return ` <span class="hold-editor"><select data-oc-switch-vendor aria-label="Switch OC vendor">${Object.keys(cat).map((v) => opt(v, switchEdit.vendor)).join("")}</select> <select data-oc-switch-model aria-label="Switch OC model"><option value="">role default</option>${ids.map((id) => opt(id, switchEdit.model)).join("")}</select> <button data-oc-switch-go data-oc-chair="${esc(r.chair)}" data-generation="${esc(rec ? rec.generation : "")}">Switch and start fresh</button> <button class="quiet" data-oc-switch-dismiss>×</button></span>`;
  }
  function spawnButton(r) {
    return spawnVerbs(r) + ocSwitchButton(r);
  }
  function spawnVerbs(r) {
    if (r.origin !== "room") return "";
    if (r.recover) return recoverButtons(r);
    const verb = (r.can || []).includes("resume") ? "resume" : (r.can || []).includes("spawn") ? "spawn" : "";
    if (!verb) return "";
    const busy = inflight.has(r.instance);
    return ` <button class="spawn" data-spawn="${esc(r.instance)}" data-verb="${verb}" ${busy ? "disabled" : ""}
      title="${verb === "spawn" ? "start this chair in a Windows Terminal pane" : "resume this chair's last session in a new pane"}">${busy ? verb + "ing…" : verb}</button>`
      + (stateOf(r) === "vacant" ? ` <button class="quiet" data-seat-remove="${esc(r.instance)}" title="remove this vacant seat from the room (live, no restart)">remove</button>` : "");
  }
  // oc#59: the owner's Remote Control switch for a Claude room seat. It shows the CONFIGURED value, which the seat reads at its
  // next spawn, resume or handoff; ticking it never restarts the chair, and the result line says so (cxc2 room:36470).
  function rcBox(r) {
    if (!(r.origin === "room" && r.vendor === "claude")) return "";
    const conf = room.state?.config?.chairs?.[r.chair];
    if (!conf) return "";
    return ` <label class="quiet" title="Remote Control on next launch: takes effect at this chair's next spawn, resume or handoff; the running process is unchanged"><input type="checkbox" data-seat-rc="${esc(r.chair)}" ${conf.remote_control ? "checked" : ""}> RC next launch</label>`;
  }
  function holdControl(r) {
    if (r.origin !== "room") return "";
    if (r.role !== "OC" || !(r.vendor === "claude" || r.vendor === "codex")) return "";
    const h = r.handoff_override;
    if (h) {
      const target = h.until_turn != null ? `turn ${h.until_turn}` : `${h.until_pct}% context`;
      return ` <span class="chip" title="Expires ${esc(fmtDateTime(h.expires_at * 1000))}">Handoff held until ${esc(target)} · expires ${esc(fmtDateTime(h.expires_at * 1000))}</span> <button class="quiet" data-hold-clear="${esc(r.chair)}">Clear hold</button>`;
    }
    if (holdEdit?.chair !== r.chair) return ` <button class="quiet" data-hold-open="${esc(r.chair)}">Hold handoff</button>`;
    return ` <span class="hold-editor">Hold until <select data-hold-mode="${esc(r.chair)}"><option value="turn" ${holdEdit.mode === "turn" ? "selected" : ""}>turn</option><option value="pct" ${holdEdit.mode === "pct" ? "selected" : ""}>context %</option></select> <input type="number" data-hold-value="${esc(r.chair)}" min="1" max="${holdEdit.mode === "pct" ? (r.vendor === "codex" ? "84" : "89") : "999"}" value="${esc(holdEdit.value)}" aria-label="Handoff hold target"> <button data-hold-set="${esc(r.chair)}">Set (expires in 24h)</button> <button class="quiet" data-hold-dismiss="${esc(r.chair)}">×</button></span>`;
  }
  // oc#264: the owner replaces or re-models a LIVE OC. The pick is PENDING (the live OC keeps ruling) until a handoff promotes it
  // and a failed boot keeps the old OC. Stop is the fallback for a hung OC and leaves no OC until the fresh one boots.
  let replaceEdit = null, stopAsk = null;      // each names the OC chair it belongs to, so one row's edit never shows on another
  const LIVE_OC = ["idle", "busy", "waiting-approval", "starting", "handing-off"];
  function ocReplace(r) {
    if (r.origin !== "room" || r.role !== "OC" || !r.chair || !LIVE_OC.includes(stateOf(r))) return "";
    const t = r.oc_target, cat = room.state?.config?.catalog || {};
    if (t) return ` <span class="chip" data-oc-pending title="the live OC rules until a handoff promotes this">Next OC: ${esc(t.vendor)} ${esc(t.models?.[t.vendor] || "role default")} · pending</span> <button class="quiet" data-oc-retry data-oc-chair="${esc(r.chair)}">Ask OC to hand off</button> <button class="quiet" data-oc-clear data-oc-chair="${esc(r.chair)}">Cancel pick</button>` + stopControl(r);
    if (replaceEdit?.chair !== r.chair) return ` <button class="quiet" data-oc-repl-open data-oc-chair="${esc(r.chair)}" title="pick the vendor and model of the next OC">Replace OC…</button>` + stopControl(r);
    const ids = cat[replaceEdit.vendor]?.ids || [], opt = (v, cur) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(v)}</option>`;
    return ` <span class="hold-editor"><select data-oc-repl-vendor aria-label="Next OC vendor">${Object.keys(cat).map((v) => opt(v, replaceEdit.vendor)).join("")}</select> <select data-oc-repl-model aria-label="Next OC model"><option value="">role default</option>${ids.map((id) => opt(id, replaceEdit.model)).join("")}</select> <button data-oc-repl-set data-oc-chair="${esc(r.chair)}">Set pick</button> <button class="quiet" data-oc-repl-dismiss>×</button></span>`;
  }
  // orch#221: the owner sets any non-OC room seat's vendor and model for its NEXT spawn, and it stays until they change it. A model
  // change is always allowed (the running process keeps its model); a vendor change needs the seat vacant, as the OC's does.
  let pickEdit = null;
  function seatPick(r) {
    const conf = room.state?.config?.chairs?.[r.chair], cat = room.state?.config?.catalog || {};
    if (r.origin !== "room" || r.role === "OC" || !conf) return "";
    // The stored pick against the running row: a role-default model cannot be compared, so only an explicit one or a vendor differs.
    const want = conf.models?.[conf.vendor] || "", differs = conf.vendor !== r.vendor || (want && r.model && want !== r.model);
    const chip = differs ? ` <span class="chip" data-pick-pending title="stored for this seat; the running process keeps what it launched with">next spawn: ${esc(conf.vendor)} ${esc(want || "role default")}</span>` : "";
    if (pickEdit?.chair !== r.chair) return chip + ` <button class="quiet" data-pick-open="${esc(r.chair)}" title="pick the vendor and model this seat runs at its next spawn">Vendor/model…</button>`;
    const rec = r.recover, vacant = rec ? !rec.blocked && rec.fresh : stateOf(r) === "vacant";
    const opt = (v, cur) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(v)}</option>`;
    const ids = cat[pickEdit.vendor]?.ids || [];
    return chip + ` <span class="hold-editor"><select data-pick-vendor aria-label="Next spawn vendor" ${vacant ? "" : 'disabled title="stop the seat to change its vendor"'}>${Object.keys(cat).map((v) => opt(v, pickEdit.vendor)).join("")}</select> <select data-pick-model aria-label="Next spawn model"><option value="">role default</option>${ids.map((id) => opt(id, pickEdit.model)).join("")}</select> <button data-pick-set>Set for next spawn</button> <button class="quiet" data-pick-dismiss>×</button></span>`;
  }
  // The room's state is re-read and the proof is the stored vendor and model there, not the 200 (tsar_Project_Canon §0.4).
  async function pickSeatSet() {
    const {chair, vendor, model} = pickEdit, conf = room.state?.config?.chairs?.[chair];
    const rec = rows.find((r) => r.chair === chair)?.recover, models = model ? {[vendor]: model} : {};
    seatRes.hidden = false; seatRes.className = "note result"; seatRes.textContent = `${chair} next spawn: asking the room…`;
    try {
      const change = conf?.vendor !== vendor;
      const r = await api.post("/api/seat", change ? {op: "vendor", name: chair, vendor, models, ...(rec ? {generation: Number(rec.generation)} : {})}
        : {op: "models", name: chair, models});
      await room.refetchState();
      const now = room.state?.config?.chairs?.[chair];
      if (r?.seat !== chair || now?.vendor !== vendor || (now?.models?.[vendor] || "") !== model) {
        seatRes.className = "note result bad";
        seatRes.textContent = `${chair} next spawn: the room said OK, but its state reads ${now?.vendor} ${now?.models?.[now?.vendor] || "role default"}. Do not assume it changed.`;
      } else {
        seatRes.className = `note result ${r.audit_error ? "warn" : "ok"}`;
        seatRes.textContent = `${chair} will run ${vendor} ${model || "role default"} at its next spawn${change ? "; its old session stays history and it starts fresh" : "; the running process is unchanged"}.${r.audit_error ? " " + r.audit_error : ""}`;
      }
    } catch (e) { seatRes.className = "note result warn"; seatRes.textContent = `${chair} next spawn REFUSED: ${e.message}`; }
    pickEdit = null; paint();
  }
  function stopControl(r) {
    if (stopAsk !== r.chair) return ` <button class="quiet" data-oc-stop data-oc-chair="${esc(r.chair)}" title="only for an OC that will not hand off">Stop OC…</button>`;
    return ` <span class="hold-editor">Stop leaves NO OC until a fresh one boots. <button data-oc-stop-go="${esc(r.generation)}" data-oc-chair="${esc(r.chair)}">Stop OC</button> <button class="quiet" data-oc-stop-no>×</button></span>`;
  }
  // oc#223: outside-app guests (GET /api/guests, not the roster state) after the chairs: a guest chip, unread and last seen,
  // and none of a chair's status, controls or transcript link. No wake or presence claim (guest_contract §4).
  let guests = [], guestsErr = null;
  function guestTrs() {
    return guestList.live(guests).map((g) => `<tr class="guest" title="${esc(guestList.line(g))}">
        <td><span class="roster-name">${esc(g.name)}</span></td>
        <td><span class="chip plain">guest</span></td><td></td>
        <td class="num">${g.last_seen == null ? "—" : ageLabel(Date.now() / 1000 - g.last_seen)}</td>
        <td class="num">${g.unread ? `<span class="unread-n">${g.unread}</span>` : "0"}</td>
        <td colspan="3">${esc(guestList.wakeWord(g))} · ${esc(guestList.seen(g))} ${guestList.joinControl(g.name, esc)}</td></tr>`).join("");
  }
  async function loadGuests() {
    try { guests = (await api.get("/api/guests")).guests || []; guestsErr = null; }
    catch (e) { guestsErr = e.message; }      // a daemon without guests answers 503: said in the note, not an empty list
    paint();
  }
  function paint() {
    const arcRows = rows.filter((r) => r.arc === room.arc && !r.removed);      // oc#222: a removed relay participant is not listed
    const shown = onlyDeclared.checked ? arcRows.filter((r) => r.declared) : arcRows;
    const nGuests = guestList.live(guests).length;
    const guestNote = (nGuests ? ` · ${nGuests} guest${nGuests > 1 ? "s" : ""}` : "") + (guestsErr ? ` · guests unreadable: ${guestsErr}` : "");
    if (!shown.length) {
      tbody.innerHTML = (arcRows.length || !nGuests ? `<tr><td colspan="8" class="empty">${arcRows.length ? "no declared chairs — untick the box to see every live session" : "no chairs on this arc"}</td></tr>` : "") + guestTrs();
      note.textContent = (arcRows.length ? `0 of ${arcRows.length} shown` : "") + guestNote; return;
    }
    const drift = (Date.now() - stamped) / 1000;   // ages tick locally between roster pushes
    const rank = {busy: 0, "waiting-approval": 0, idle: 1, detached: 2, vacant: 2};
    const sorted = [...shown].sort((a, b) => (rank[stateOf(a)] ?? 3) - (rank[stateOf(b)] ?? 3) || (a.chair || "").localeCompare(b.chair || ""));
    tbody.innerHTML = sorted.map((r) => {
      const age = r.last_event_age_s == null ? "—" : ageLabel(r.last_event_age_s + drift);
      // 🔴 Key the link on session_id, not instance: three live sessions can be named `oc`, and the
      // daemon correctly answers 409 rather than guessing which one the owner meant.
      const key = rowKey(r);
      const href = `/web/chair.html?chair=${encodeURIComponent(key)}&label=${encodeURIComponent(r.chair || r.instance)}${FIX_Q ? "&fixtures=1" : ""}`;
      const tip = [r.seat_label ? `chair ${r.chair} · roles ${(r.seat_roles || []).join(", ")}` : "", r.arc, r.name, r.pid ? "pid " + r.pid : "", r.cwd,
                   ...(r.witnesses || []).map((w) => `also seen: ${w.origin} says ${w.state || "?"}${w.session_id ? " (" + shortId(w.session_id) + ")" : ""}`)].filter(Boolean).join(" · ");
      const label = r.display_name || r.seat_label || r.chair || r.instance;
      const editing = renaming?.sessionId === r.session_id;
      const nameCell = editing
        ? `<span class="inline-rename roster-rename"><input data-roster-name maxlength="40" value="${esc(renaming.value)}" aria-label="Agent display name"><button data-roster-name-save ${renaming.saving ? "disabled" : ""}>Save</button><button class="quiet" data-roster-name-cancel title="Cancel rename">×</button></span>`
        : `<span class="roster-name"><a href="${href}" target="_blank" style="color:${chairColor(r.instance)};font-weight:700;text-decoration:none" title="look over ${esc(r.instance)}'s shoulder">${esc(label)}</a>${r.session_id ? `<button class="rename-trigger" data-roster-name-edit="${esc(r.session_id)}" title="Rename ${esc(r.instance)}" aria-label="Rename ${esc(r.instance)}">✎</button>` : ""}</span>`;
      return `<tr class="${r.declared ? "" : "undeclared"}" title="${esc(tip)}">
        <td>${nameCell}${teamChip(r)}</td>
        <td><span class="st ${statusClass(stateOf(r))}">${esc(stateOf(r) || "?")}</span>${handoffLabel(r) ? ` <small class="note" data-handoff="${esc(r.handoff.phase)}">${esc(handoffLabel(r))}</small>` : ""}${spawnButton(r)}${holdControl(r)}${ocReplace(r)}</td>
        <td>${headroom(r)}</td>
        <td class="num">${age}</td>
        <td class="num">${r.unread ? `<span class="unread-n">${r.unread}</span>` : "0"}</td>
        <td>${esc(r.seat || "")}${r.declared ? "" : " <span class='chip plain'>undecl</span>"}</td>
        <td>${esc(r.vendor)}${seatPick(r)}${rcBox(r)}${permBoxes(r)}</td>
        <td><code title="${esc(r.session_id || "")}">${esc(shortId(r.session_id)) || "—"}</code></td></tr>`;
    }).join("") + guestTrs();
    const counts = stateCounts(shown);
    note.textContent = `${shown.length} of ${arcRows.length} · ${counts.busy} busy · ${counts.idle} idle · ${counts.other} vacant or unknown${guestNote}`;
  }
  function startRename(sessionId) {
    const row = rows.find((r) => r.session_id === sessionId); if (!row) return;
    renaming = {sessionId, value: row.display_name || row.chair || row.instance || "", saving: false}; paint();
    requestAnimationFrame(() => { const input = tbody.querySelector("[data-roster-name]"); input?.focus(); input?.select(); });
  }
  async function saveRename() {
    if (!renaming || renaming.saving) return;
    const editor = renaming;
    editor.saving = true; paint();
    const sessionId = editor.sessionId, prior = rows.find((r) => r.session_id === sessionId), oldLabel = prior?.display_name || prior?.chair || prior?.instance || "agent";
    try {
      const out = await api.post("/api/seat/name", {session_id: sessionId, name: editor.value});
      rows.forEach((r) => { if (r.session_id === sessionId) r.display_name = out.display_name; });
      (room.state?.roster || []).forEach((r) => { if (r.session_id === sessionId) r.display_name = out.display_name; });
      if (renaming === editor) {
        renaming = null;
        renameRes.hidden = false; renameRes.className = "note result ok";
        renameRes.textContent = `${oldLabel} is now shown as ${out.display_name || prior?.instance || oldLabel}.`;
      }
      room.emit("roster", room.state?.roster || rows);
    } catch (e) {
      if (renaming === editor) {
        renameRes.hidden = false; renameRes.className = "note result bad";
        renameRes.textContent = `Rename ${oldLabel} REFUSED: ${e.message}`;
      }
    } finally {
      if (renaming === editor) editor.saving = false;
      paint();
    }
  }
  // 🔴 ONE CLICK, ONE POST, AND THE RESULT EVENT IS THE ANSWER (oc#242). The POST admits the start and answers at once;
  // the outcome is one spawn_result event, read by id and again after a reload. No retry: a second spawn is a second pane.
  function show(row) { const out = spawnWait.render(row); spawnRes.hidden = false; spawnRes.className = `note result ${out.cls}`; spawnRes.textContent = out.text; }
  async function spawn(chair, verb, generation) {
    if (inflight.has(chair)) return;
    inflight.add(chair); paint();
    spawnRes.hidden = false; spawnRes.className = "note result"; spawnRes.textContent = spawnWait.startingText(verb, chair);
    const recovering = generation !== undefined;     // oc#218: the observed generation rides, and a failed start never falls back to the other verb
    const payload = recovering ? {chair, generation: Number(generation), action: verb} : verb === "resume" ? {chair, resume: true} : {chair};
    try {
      show(await spawnWait.startSpawn(recovering ? "/api/chair/recover" : "/api/chair/spawn", payload));
    } catch (e) {
      // A named refusal is an answer, not a crash: amber, in the daemon's own words.
      spawnRes.className = "note result warn";
      spawnRes.textContent = `${verb} ${chair} REFUSED: ${e.message}`;
    } finally { inflight.delete(chair); paint(); }
  }
  async function switchOcVendor(chair, vendor, generation, models = {}) {
    if (!chair || inflight.has(chair)) return;
    seatRes.hidden = false; seatRes.className = "note result"; seatRes.textContent = `${chair} to ${vendor}: asking the room…`;
    try {
      const same = room.state?.config?.chairs?.[chair]?.vendor === vendor;      // oc#264: a pending model-only pick keeps the vendor
      const r = await api.post("/api/seat", same ? {op: "models", name: chair, models}
        : {op: "vendor", name: chair, vendor, models, ...(generation !== "" ? {generation: Number(generation)} : {})});
      await room.refetchState();
      if (r?.seat !== chair || room.state?.config?.chairs?.[chair]?.vendor !== vendor) throw new Error("the room's state does not confirm the vendor change");
    } catch (e) {
      seatRes.className = "note result warn"; seatRes.textContent = `${chair} to ${vendor} REFUSED: ${e.message}. The seat is unchanged or vacant on its old vendor; retry.`;
      return;
    }
    seatRes.className = "note result ok"; seatRes.textContent = `${chair} is now ${vendor}, vacant. Starting it fresh…`;
    await ocTarget(chair, {clear: true});      // the pick is applied: its chip must not linger (a clear with none pending answers 200, cleared false)
    await spawn(chair, "spawn");
  }
  // A reload mid-start: a running job gets its spinner back and its result renders when it lands; otherwise the newest
  // finished or interrupted row from the last 10 minutes is shown, so the answer outlives the page that asked.
  async function resumeSpawns() {
    let latest;
    try { latest = (await spawnWait.latestSpawn()).latest; } catch (_) { return; }      // an old daemon has no /api/spawns
    const rowsNow = Object.values(latest);
    for (const row of rowsNow.filter((r) => r.state === "running")) {
      if (inflight.has(row.chair)) continue;
      inflight.add(row.chair); paint();
      spawnRes.hidden = false; spawnRes.className = "note result"; spawnRes.textContent = spawnWait.startingText(row.verb, row.chair);
      spawnWait.awaitSpawn(row.chair, row.id).then(show).finally(() => { inflight.delete(row.chair); paint(); });
    }
    if (rowsNow.some((r) => r.state === "running")) return;
    const stamp = (r) => Date.parse(r.finished || r.at) || 0;
    const recent = rowsNow.filter((r) => Date.now() - stamp(r) < 10 * 60 * 1000).sort((a, b) => stamp(b) - stamp(a))[0];
    if (recent) show(recent);
  }
  // oc#50: ONE POST, then the room's own state is re-read. The proof is that state listing the seat (or no longer
  // listing it), not the 200 alone (tsar_Project_Canon §0.4). The roster row follows on the next roster pass.
  async function seat(op, req) {
    seatRes.hidden = false; seatRes.className = "note result"; seatRes.textContent = `${op} seat ${req.name || "(new)"}: asking the room…`;
    try {
      const r = await api.post("/api/seat", {op, ...req});
      await room.refetchState();
      const name = op === "add" ? r?.seat : req.name;
      const stored = room.state?.config?.chairs?.[name];
      const listed = !!stored;
      const ok = !!name && (op === "add" || r?.seat === name) && (op !== "add" || (stored?.vendor === req.vendor && stored?.roles?.[0] === req.roles?.[0]
        && stored?.models?.[req.vendor] === req.models?.[req.vendor])) && listed === (op === "add");
      seatRes.className = `note result ${!ok ? "bad" : r.audit_error ? "warn" : "ok"}`;
      seatRes.textContent = !ok
        ? `${op} seat ${name || "(unnamed)"}: the room said OK, but its state does not confirm the change. Do not assume it happened.`
        : `${op === "add" ? "Added" : "Removed"} seat ${name}${r.event ? ` (${r.event})` : ""}: the room's state ${listed ? "lists it" : "no longer lists it"}, no restart.${r.audit_error ? " " + r.audit_error : ""}`;
    } catch (e) {
      seatRes.className = "note result warn"; seatRes.textContent = `${op} seat ${req.name || "(new)"} REFUSED: ${e.message}`;
    }
  }
  // oc#59: ONE POST, then the room's state is re-read, and the proof is the configured value there, not the 200.
  async function remoteControl(name, on) {
    seatRes.hidden = false; seatRes.className = "note result"; seatRes.textContent = `Remote Control for ${name}: asking the room…`;
    try {
      const r = await api.post("/api/seat", {op: "remote_control", name, remote_control: on});
      await room.refetchState();
      const now = room.state?.config?.chairs?.[name]?.remote_control;
      const ok = r?.seat === name && now === on;
      seatRes.className = `note result ${!ok ? "bad" : r.audit_error ? "warn" : "ok"}`;
      seatRes.textContent = !ok
        ? `Remote Control for ${name}: the room said OK, but its state reads ${now}. Do not assume it changed.`
        : `Remote Control on next launch for ${name}: ${on ? "on" : "off"}${r.event ? ` (${r.event})` : ""}. It takes effect at the chair's next spawn, resume or handoff; the running process is unchanged.${r.audit_error ? " " + r.audit_error : ""}`;
    } catch (e) {
      seatRes.className = "note result warn"; seatRes.textContent = `Remote Control for ${name} REFUSED: ${e.message}`;
    }
    paint();
  }
  async function permission(name, perm, on) {
    seatRes.hidden = false; seatRes.className = "note result"; seatRes.textContent = `Permission ${perm} for ${name}: asking the room…`;
    const out = await grantPermission(name, perm, on);
    seatRes.className = `note result ${out.tone}`; seatRes.textContent = out.text;
    seatRes.hidden = out.tone === "ok";        // owner room:78632: a recorded tick needs no line; warn and bad still show
    paint();
  }
  // oc#264: each POST's echo is checked, never its 200 (tsar_Project_Canon §0.4); the roster row follows on its next pass.
  async function ocTarget(chair, body) {
    if (!chair) return;
    const clear = body.clear === true;
    seatRes.hidden = false; seatRes.className = "note result"; seatRes.textContent = `${clear ? "Cancel" : "Set"} the next-OC pick: asking the room…`;
    try {
      const out = await api.post("/api/chair/target", {chair, ...body});
      if (out?.chair !== chair || (clear ? out.cleared === undefined : out.target?.vendor !== body.vendor))
        throw new Error("the room did not echo the pick");
      for (const r of room.state?.roster || []) if (r.chair === chair) r.oc_target = clear ? null : out.target;
      if (replaceEdit?.chair === chair) replaceEdit = null;      // another OC row's half-filled editor stays open
      seatRes.className = "note result ok";
      seatRes.textContent = clear ? "Pick cancelled." : `Pick set: ${body.vendor}. The OC was asked to hand off and keeps ruling until its successor boots.`;
      room.emit("roster", room.state?.roster || rows);
    } catch (e) { seatRes.className = "note result warn"; seatRes.textContent = `Next-OC pick REFUSED: ${e.message}`; }
  }
  async function ocStop(chair, generation) {
    if (!chair) return;
    seatRes.hidden = false; seatRes.className = "note result"; seatRes.textContent = "Stop OC: asking the room…";
    try {
      const out = await api.post("/api/chair/stop", {chair, generation: Number(generation)});
      if (out?.stopping !== Number(generation)) throw new Error("the room did not echo the stop");
      stopAsk = null; seatRes.className = "note result ok";
      seatRes.textContent = `${chair} stopping. Once its exit is proven, the card offers Switch.`;
    } catch (e) { seatRes.className = "note result warn"; seatRes.textContent = `Stop OC REFUSED: ${e.message}`; }
    paint();
  }
  async function handoffHold(chair, clear = false) {
    const payload = clear ? {chair, clear: true} : {
      chair, [holdEdit.mode === "pct" ? "until_pct" : "until_turn"]: Number(holdEdit.value)
    };
    seatRes.hidden = false; seatRes.className = "note result";
    seatRes.textContent = `${clear ? "Clear" : "Set"} handoff hold for ${chair}: asking the room…`;
    try {
      const out = await api.post("/api/chair/handoff/hold", payload);
      const ok = clear ? out?.chair === chair && out?.cleared === true :
        out?.hold?.chair === chair && out?.hold?.by === "jake";
      if (!ok) throw new Error("the room did not echo the hold change");
      for (const r of room.state?.roster || []) if (r.chair === chair) r.handoff_override = clear ? null : out.hold;
      holdEdit = null;
      seatRes.className = "note result ok";
      seatRes.textContent = clear ? `${chair}: handoff hold cleared.` :
        `${chair}: handoff held; cancelled ${out.cancelled_requests?.join(", ") || "no pending request"}. Expires ${fmtDateTime(out.hold.expires_at * 1000)}, or earlier at its target or safety limit.`;
      room.emit("roster", room.state?.roster || rows);
    } catch (e) {
      seatRes.className = "note result warn";
      seatRes.textContent = `${chair}: handoff hold REFUSED: ${e.message}`;
    }
  }
  tbody.addEventListener("change", (e) => {
    const box = e.target.closest("input[data-seat-rc]");
    if (box) { remoteControl(box.dataset.seatRc, box.checked); return; }
    const perm = e.target.closest("input[data-seat-perm]");
    if (perm) permission(perm.dataset.seatPerm, perm.dataset.perm, perm.checked);
  });
  seatAdd.querySelector("[data-seat-add]").addEventListener("click", (e) => {
    e.preventDefault();
    const role = seatAdd.querySelector("[data-seat-role]").value;
    const vendor = seatAdd.querySelector("[data-seat-vendor]").value;
    const model = seatAdd.querySelector("[data-seat-model]").value;
    if (!role || !vendor) return;
    seat("add", {vendor, roles: [role], ...(model ? {models: {[vendor]: model}} : {}),
                 tree: seatAdd.querySelector("[data-seat-tree]").value});
  });
  tbody.addEventListener("click", (e) => {
    const inv = e.target.closest("button[data-invite]");      // P23-110: the guest row's Copy join prompt, same path as Settings
    if (inv) {
      guestList.invite(inv.dataset.invite, {post: (path, body) => api.post(path, body), clipboard: (t) => navigator.clipboard.writeText(t), changed: paint});
      return;
    }
    const cat = room.state?.config?.catalog || {};
    const ocChair = e.target.closest("[data-oc-chair]")?.dataset.ocChair;      // the row's own chair; never a literal
    if (e.target.closest("[data-oc-repl-open]") && ocChair) { replaceEdit = {chair: ocChair, vendor: room.state?.config?.chairs?.[ocChair]?.vendor || Object.keys(cat)[0], model: ""}; paint(); return; }
    if (e.target.closest("[data-oc-repl-dismiss]")) { replaceEdit = null; paint(); return; }
    const pickOpen = e.target.closest("[data-pick-open]");
    if (pickOpen) {
      const chair = pickOpen.dataset.pickOpen, conf = room.state?.config?.chairs?.[chair];
      if (conf) { pickEdit = {chair, vendor: conf.vendor, model: conf.models?.[conf.vendor] || ""}; paint(); }
      return;
    }
    if (e.target.closest("[data-pick-dismiss]")) { pickEdit = null; paint(); return; }
    if (e.target.closest("[data-pick-set]") && pickEdit) { pickSeatSet(); return; }
    if (e.target.closest("[data-oc-repl-set]") && replaceEdit) {
      const {chair, vendor, model} = replaceEdit; ocTarget(chair, {vendor, models: model ? {[vendor]: model} : {}}); return;
    }
    const retry = e.target.closest("[data-oc-retry]");
    if (retry && ocChair) { const t = rows.find((r) => r.chair === ocChair)?.oc_target; if (t) ocTarget(ocChair, {vendor: t.vendor, models: t.models || {}}); return; }
    if (e.target.closest("[data-oc-clear]") && ocChair) { ocTarget(ocChair, {clear: true}); return; }
    if (e.target.closest("[data-oc-stop]") && ocChair) { stopAsk = ocChair; paint(); return; }
    if (e.target.closest("[data-oc-stop-no]")) { stopAsk = null; paint(); return; }
    const go = e.target.closest("[data-oc-stop-go]");
    if (go) { ocStop(go.dataset.ocChair, go.dataset.ocStopGo); return; }
    const holdOpen = e.target.closest("[data-hold-open]");
    if (holdOpen) { holdEdit = {chair: holdOpen.dataset.holdOpen, mode: "turn", value: ""}; paint(); return; }
    if (e.target.closest("[data-hold-dismiss]")) { holdEdit = null; paint(); return; }
    const holdSet = e.target.closest("[data-hold-set]");
    if (holdSet) { handoffHold(holdSet.dataset.holdSet); return; }
    const holdClear = e.target.closest("[data-hold-clear]");
    if (holdClear) { handoffHold(holdClear.dataset.holdClear, true); return; }
    const swapOpen = e.target.closest("[data-oc-switch-open]");
    if (swapOpen && !swapOpen.disabled) {
      const chair = swapOpen.dataset.ocChair, r = rows.find((x) => x.chair === chair), cat = room.state?.config?.catalog || {};
      const t = r?.oc_target, vendor = t?.vendor && cat[t.vendor] ? t.vendor : Object.keys(cat).find((v) => v !== r?.vendor) || Object.keys(cat)[0];
      switchEdit = {chair, vendor, model: t?.models?.[vendor] || ""}; paint(); return;
    }
    if (e.target.closest("[data-oc-switch-dismiss]")) { switchEdit = null; paint(); return; }
    const swapGo = e.target.closest("[data-oc-switch-go]");
    if (swapGo) {
      const {chair, vendor, model} = switchEdit, generation = swapGo.dataset.generation;
      switchEdit = null; switchOcVendor(chair, vendor, generation, model ? {[vendor]: model} : {}); return;
    }
    const gone = e.target.closest("button[data-seat-remove]");
    if (gone) { e.preventDefault(); seat("remove", {name: gone.dataset.seatRemove}); return; }
    const edit = e.target.closest("[data-roster-name-edit]");
    if (edit) { e.preventDefault(); startRename(edit.dataset.rosterNameEdit); return; }
    if (e.target.closest("[data-roster-name-save]")) { e.preventDefault(); saveRename(); return; }
    if (e.target.closest("[data-roster-name-cancel]")) { e.preventDefault(); renaming = null; paint(); return; }
    const b = e.target.closest("button[data-spawn]");
    if (b && !b.disabled) spawn(b.dataset.spawn, b.dataset.verb, b.dataset.generation);
  });
  tbody.addEventListener("change", (e) => {
    if (switchEdit && e.target.matches("[data-oc-switch-vendor]")) { switchEdit = {chair: switchEdit.chair, vendor: e.target.value, model: ""}; paint(); return; }
    if (switchEdit && e.target.matches("[data-oc-switch-model]")) { switchEdit.model = e.target.value; return; }
    if (pickEdit && e.target.matches("[data-pick-vendor]")) { pickEdit = {chair: pickEdit.chair, vendor: e.target.value, model: ""}; paint(); return; }
    if (pickEdit && e.target.matches("[data-pick-model]")) { pickEdit.model = e.target.value; return; }
    if (!replaceEdit) return;
    if (e.target.matches("[data-oc-repl-vendor]")) { replaceEdit = {chair: replaceEdit.chair, vendor: e.target.value, model: ""}; paint(); }
    else if (e.target.matches("[data-oc-repl-model]")) replaceEdit.model = e.target.value;
  });
  tbody.addEventListener("input", (e) => { if (renaming && e.target.matches("[data-roster-name]")) renaming.value = e.target.value; });
  tbody.addEventListener("input", (e) => { if (holdEdit && e.target.matches("[data-hold-value]")) holdEdit.value = e.target.value; });
  tbody.addEventListener("change", (e) => { if (holdEdit && e.target.matches("[data-hold-mode]")) { holdEdit.mode = e.target.value; paint(); } });
  tbody.addEventListener("keydown", (e) => {
    if (!e.target.matches("[data-roster-name]")) return;
    if (e.key === "Enter") { e.preventDefault(); saveRename(); }
    if (e.key === "Escape") { e.preventDefault(); renaming = null; paint(); }
  });

  function take(list) { rows = mergeRows(Array.isArray(list) ? list : []); stamped = Date.now(); clearError(body); paint(); }
  // The form offers only the room's role and model catalog, keeping the owner's selections across state refreshes. A role's
  // new_seat default (orch#89) preselects its vendor at setup and on a role change, until the owner picks a vendor themself.
  let seatLists = "", seatCatalog = {}, seatRoleModels = {}, seatDefaults = {}, vendorPicked = false;
  function fillSeatForm(cfg) {
    const catalog = cfg?.catalog || {}, vendors = Object.keys(catalog), roles = cfg?.role_keys || [];
    const key = JSON.stringify([catalog, roles, cfg?.role_models, cfg?.role_seats]);
    if (key === seatLists) return;
    seatLists = key;
    seatCatalog = catalog;
    seatRoleModels = cfg?.role_models || {};
    seatDefaults = cfg?.role_seats || {};
    const vendor = seatAdd.querySelector("[data-seat-vendor]"), was = vendor.value;
    vendor.innerHTML = vendors.map((v) => `<option value="${esc(v)}"${v === was ? " selected" : ""}>${esc(v)}</option>`).join("");
    const role = seatAdd.querySelector("[data-seat-role]"), chosen = role.value;
    role.innerHTML = roles.map((r) => `<option value="${esc(r)}"${r === chosen ? " selected" : ""}>${esc(r)}</option>`).join("");
    if (!roles.includes(chosen)) role.value = roles.includes("ENG") ? "ENG" : roles[0] || "";
    if (!vendorPicked) roleVendor();
    fillModels();
  }
  function roleVendor() {
    const want = seatDefaults[seatAdd.querySelector("[data-seat-role]").value]?.vendor;
    if (want && seatCatalog[want]) seatAdd.querySelector("[data-seat-vendor]").value = want;
  }
  function fillModels(reset = false) {
    const vendor = seatAdd.querySelector("[data-seat-vendor]").value;
    const role = seatAdd.querySelector("[data-seat-role]").value;
    const model = seatAdd.querySelector("[data-seat-model]"), chosen = reset ? "" : model.value;
    const ids = seatCatalog[vendor]?.ids || [];
    const seatModel = seatDefaults[role]?.vendor === vendor ? seatDefaults[role].model : "";
    const defaultModel = seatModel || seatRoleModels[role]?.[vendor] || seatCatalog[vendor]?.fallback || "";
    model.innerHTML = `<option value="">Role default${defaultModel ? ` (${esc(defaultModel)})` : ""}</option>`
      + ids.map((id) => `<option value="${esc(id)}">${esc(id)}</option>`).join("");
    model.value = ids.includes(chosen) ? chosen : "";
  }
  seatAdd.querySelector("[data-seat-vendor]").addEventListener("change", () => { vendorPicked = true; fillModels(true); });
  seatAdd.querySelector("[data-seat-role]").addEventListener("change", () => { vendorPicked = false; roleVendor(); fillModels(true); });
  fillSeatForm(room.state?.config);

  room.on("state", (s) => { fillSeatForm(s.config); take(s.roster); });
  room.on("roster", take);
  room.on("arc", () => { renaming = null; holdEdit = null; paint(); });
  room.on("reset", () => { rows = []; paint(); showError(body, new Error("daemon restarted: waiting for the new roster"), "stale"); });
  room.on("error", (e) => showError(body, e, errorLabel(e, "roster unreadable")));
  const tick = () => { if (!renaming) loadGuests(); };      // repaints, so ages tick; the guest list is read each time
  setInterval(() => room.whenFree(tick), 5000);
  loadGuests();
  resumeSpawns();
  return {title: "Roster", pop: "/web/roster.html" + FIX_Q};
}
