// panel.js — boots a standalone panel page (/web/stream.html, /web/chair.html?chair=cc1, …).
// Same panel module as the cockpit, its own SSE connection, the same token parked by index.html.
import {room, store, esc, shortId, panelHeader} from "/web/room.js";

// A chair's PANE key: its session when it has one, else its instance. Instance names are not unique (three
// live sessions were named `oc`), so the daemon answers 409 rather than guess. One definition, because a
// tile's ↗ hands the chair panel this key, and two copies that drift open the wrong pane (occ `_54`).
export const rowKey = (r) => r.session_id || r.instance;

// Follow the newest line of a scroll box; count what lands below while the reader is scrolled up, and
// show it on `jump` ("N new ↓"). ONE copy for every panel: chair.js and stream.js each had their own,
// and they had already drifted (occ `_43` #2: stream re-pinned on the next frame, chair did not, so a
// chair pane whose images or fonts landed late stopped a few pixels short of the bottom).
export function followTail(scroll, jump) {
  let following = true, unseen = 0;
  const gap = () => scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight;
  const paint = () => { if (!jump) return; jump.textContent = `${unseen} new ↓`; jump.style.display = unseen ? "block" : "none"; };
  const pin = () => { scroll.scrollTop = scroll.scrollHeight; requestAnimationFrame(() => { if (following) scroll.scrollTop = scroll.scrollHeight; }); };
  scroll.addEventListener("scroll", () => { if (gap() < 80) { following = true; if (unseen) { unseen = 0; paint(); } } else following = false; }, {passive: true});
  if (jump) jump.addEventListener("click", () => { following = true; unseen = 0; paint(); pin(); });
  return {
    get following() { return following; },
    // `n` rows just landed at the bottom: stay pinned, or count them for the jump button.
    added(n) { if (!n) return; if (following) pin(); else { unseen += n; paint(); } },
    // The reader went somewhere on purpose (a ref jump): stop following until they come back down.
    release() { following = false; },
    // Follow again with nothing scrolled (a panel shown after hiding, whose box fired no scroll to say so).
    follow() { following = true; },
    // A full repaint: keep following if we were, and forget the count.
    repainted() { if (following) pin(); unseen = 0; paint(); },
    pin,
  };
}

// A host whose innerHTML is replaced wholesale recreates every scroller inside it at the top, so the owner loses their place on each
// update (owner room:802488; the Roster's own read-and-restore is the same fix, orch#9). Run `paint` through this: it reads each
// scrolled descendant's place, keyed by tag, classes and its order among the same, and puts it back on the repainted one.
// A scroller the paint no longer makes is dropped, and the browser clamps a place the new content is too short for. Both axes: a
// sideways place (the usage gauges, a long command line) is kept the same way as a vertical one.
export function keepScroll(host, paint) {
  const key = (e) => e.tagName.toLowerCase() + [...e.classList].map((c) => "." + CSS.escape(c)).join("");
  const kept = [...host.querySelectorAll("*")].filter((e) => e.scrollTop > 0 || e.scrollLeft > 0).map((e) => {
    const sel = key(e);
    return {sel, n: [...host.querySelectorAll(sel)].indexOf(e), top: e.scrollTop, left: e.scrollLeft};
  });
  paint();
  for (const {sel, n, top, left} of kept) { const e = host.querySelectorAll(sel)[n]; if (e) { e.scrollTop = top; e.scrollLeft = left; } }
}

// A pop-out whose panel module (/web/panels/<name>.js, or what it imports) will not import, mount or start says so and
// offers a reload, rather than staying blank. A failure of /web/room.js itself, imported above, is outside this: panel.js
// never loads, so there is no banner to show.
function bootFailed(name, e) {
  console.error(`panel ${name} failed to load`, e);
  document.body.innerHTML = `<section class="panel" style="height:100vh;border:0;border-radius:0">${panelHeader(name)}`
    + `<div class="body"><div class="error" role="alert">⚠ ${esc(name)} panel failed to load: ${esc(e?.message || String(e))} `
    + `<button type="button" data-reload>Reload</button></div></div></section>`;
  document.querySelector("[data-reload]").addEventListener("click", () => location.reload());
}

// The header's status line. Until the first connect "connecting…" is not a fault, so a healthy boot does not flash red;
// after that, anything but live (or fixtures) is red, including an open stream with no state yet.
function watchStatus(sub) {
  let everUp = false;
  room.on("status", (st) => {
    everUp ||= st.connected;
    const live = st.connected && st.hasState, quiet = st.fixtures || live || (!everUp && !st.error);
    sub.textContent = st.fixtures ? "FIXTURES" : live ? `live · boot ${shortId(st.bootId)}`
      : quiet ? "connecting…" : `⚠ ${st.error || (st.connected ? "no state" : "disconnected")}`;
    sub.style.color = quiet ? "" : "var(--bad)";
  });
}

export async function boot(name, opts = {}) {
  document.documentElement.dataset.theme = store.get("theme", "dark");      // first, so a failure banner is themed too
  let info;
  try {
    const mod = await import(`/web/panels/${name}.js`);
    document.body.innerHTML = `<section class="panel" style="height:100vh;border:0;border-radius:0">${panelHeader(name)}<div class="body"></div></section>`;
    info = mod.mount(document.querySelector(".body"), opts);
    if (typeof info?.title !== "string") throw new Error("its mount() did not return {title}");   // undefined, or an async mount's Promise
    document.querySelector("h2").textContent = info.title;
    document.title = `${info.title} · The Rust Room`;
    watchStatus(document.querySelector(".sub"));
    await room.start();
  } catch (e) { bootFailed(name, e); return null; }   // the callers ignore the result, so no rethrow: one banner, not two
  return info;
}
