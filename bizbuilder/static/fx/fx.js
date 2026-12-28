
const KEY = "hcb.fx";
const me = import.meta.url;
const tag = document.querySelector('script[src*="static/fx/fx.js"]');
const DEFAULTS = {
  on: !(tag && tag.dataset.fx === "off"),
  visuals: true,
  sound: !(tag && tag.dataset.fxSound === "off"),
  music: true,
  volume: 0.6,
  intensity: "normal",
};
const S = { ...DEFAULTS };
let session = null;
try {
  const v = new URLSearchParams(location.search).get("fx") || (location.hash.match(/[?&]fx=(on|off)\b/) || [])[1];
  if (v === "off" || v === "on") session = v === "on";
} catch {  }
try { Object.assign(S, JSON.parse(localStorage.getItem(KEY) || "{}")); } catch {  }
if (session !== null) S.on = session;

let dir = null, starting = null, broken = false;

function save() {
  try { const { on, visuals, sound, music, volume, intensity } = S; localStorage.setItem(KEY, JSON.stringify({ on, visuals, sound, music, volume, intensity })); }
  catch {  }
}

async function start() {
  if (dir || starting || broken) return starting;
  starting = import(new URL("./director.js", me).href).then(m => {
    if (!S.on) return;
    dir = new m.Director(S, { onFail: e => { console.warn("[effects] too many errors — switched off for this page view", e); broken = true; stop(); paint(); } });
    dir.start();
  }).catch(e => { console.warn("[effects] could not start", e); broken = true; paint(); })
    .finally(() => { starting = null; });
  return starting;
}

function stop() { if (dir) { const d = dir; dir = null; d.stop(); } }

function changed(gesture = false) {
  save();
  if (S.on && !broken) { start().then(() => { if (dir) { if (gesture) dir.unlock(); dir.apply(); } }); }
  else stop();
  paint();
}

const host = document.createElement("div");
host.id = "hcb-fx-ui";
host.setAttribute("data-html2canvas-ignore", "");
const root = host.attachShadow({ mode: "open" });
root.innerHTML = `
<style>
  :host { all: initial; }
  * { box-sizing: border-box; font: 13px/1.4 Inter, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
  .fab { position: fixed; z-index: 2147483645; right: calc(max(22px, env(safe-area-inset-right)) + var(--hcb-dock-right, 0px));
    bottom: calc(max(87px, calc(env(safe-area-inset-bottom) + 87px)) + var(--hcb-dock-bottom, 0px));
    width: 34px; height: 34px; border-radius: 50%; border: 1px solid #414350; background: #252731; color: #E9AF45; cursor: pointer;
    display: grid; place-items: center; box-shadow: 0 4px 14px #0004; opacity: .78; transition: opacity .15s, transform .15s; padding: 0; }
  .fab:hover, .fab:focus-visible, .fab[aria-expanded="true"] { opacity: 1; transform: scale(1.06); }
  .fab:focus-visible { outline: 2px solid #E9AF45; outline-offset: 2px; }
  .fab.off { color: #828b9c; }
  .fab.off .slash { display: block; }
  .slash { display: none; }
  .mute { position: fixed; z-index: 2147483645; right: calc(max(66px, calc(env(safe-area-inset-right) + 66px)) + var(--hcb-dock-right, 0px));
    bottom: calc(max(74px, calc(env(safe-area-inset-bottom) + 74px)) + var(--hcb-dock-bottom, 0px));
    width: 60px; height: 60px; padding: 4px 0 0; border-radius: 16px; border: 1px solid #414350; background: #252731; color: #F3C96E;
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 1px; cursor: pointer;
    box-shadow: 0 4px 14px #0004; transition: border-color .15s, color .15s, transform .15s; }
  .mute:hover { transform: scale(1.05); }
  .mute:focus-visible { outline: 2px solid #E9AF45; outline-offset: 2px; }
  .mute svg { overflow: visible; }
  .mute .ml { font-size: 10.5px; line-height: 1.2; font-weight: 700; letter-spacing: .07em; text-transform: uppercase; color: #B9BFCC; }
  .mute .w { opacity: calc(.5 + var(--lvl, 0) * 1.6); transition: opacity .08s; }
  .mute .x, .mute .xb { display: none; }
  .mute.wait .w { opacity: .3; }
  .mute.off { color: #828b9c; border-color: #7a3b31; }
  .mute.off .ml { color: #EE765F; }
  .mute.off .w { display: none; }
  .mute.off .x, .mute.off .xb { display: inline; }
  .mute .lvl { position: absolute; inset: -4px; border-radius: 19px; border: 2px solid #E9AF45; pointer-events: none;
    opacity: min(1, calc(var(--lvl, 0) * 2.5)); transform: scale(calc(1 + var(--lvl, 0) * .1)); transition: opacity .08s, transform .08s; }
  .mute.off .lvl { display: none; }
  @media (max-width: 600px) {           /* a phone: smaller, closer to the edge */
    .mute { width: 46px; height: 46px; right: 50px; border-radius: 13px; padding-top: 3px; }
    .mute svg { width: 22px; height: 22px; }
    .mute .ml { font-size: 8.5px; }
    .mute .lvl { border-radius: 16px; }
    .fab { width: 30px; height: 30px; right: calc(14px + var(--hcb-dock-right, 0px)); bottom: calc(82px + var(--hcb-dock-bottom, 0px)); }
    .mute { right: calc(50px + var(--hcb-dock-right, 0px)); bottom: calc(74px + var(--hcb-dock-bottom, 0px)); }
    .panel { right: calc(10px + var(--hcb-dock-right, 0px)); width: min(262px, calc(100vw - 20px)); }
  }
  .panel { position: fixed; z-index: 2147483645; right: calc(max(22px, env(safe-area-inset-right)) + var(--hcb-dock-right, 0px));
    bottom: calc(max(146px, calc(env(safe-area-inset-bottom) + 146px)) + var(--hcb-dock-bottom, 0px));
    width: 262px; padding: 14px 14px 12px; border-radius: 14px; border: 1px solid #2A3345; background: #151c29; color: #EEF0F4;
    box-shadow: 0 18px 60px #0007; }
  .panel[hidden] { display: none; }
  h2 { margin: 0 0 2px; font-size: 14px; font-weight: 650; color: #EEF0F4; }
  p { margin: 0 0 10px; color: #828b9c; font-size: 12px; }
  .row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 6px 0; }
  .row + .row { border-top: 1px solid #1f2838; }
  .row.sub { padding-left: 10px; }
  .row.dim { opacity: .45; pointer-events: none; }
  label { color: #B9BFCC; cursor: pointer; }
  .sw { position: relative; width: 34px; height: 20px; flex: none; }
  .sw input { position: absolute; inset: 0; opacity: 0; margin: 0; cursor: pointer; }
  .sw i { position: absolute; inset: 0; border-radius: 10px; background: #344057; transition: background .15s; pointer-events: none; }
  .sw i::after { content: ""; position: absolute; top: 3px; left: 3px; width: 14px; height: 14px; border-radius: 50%; background: #EEF0F4; transition: transform .15s; }
  .sw input:checked + i { background: #E9AF45; }
  .sw input:checked + i::after { transform: translateX(14px); }
  .sw input:focus-visible + i { outline: 2px solid #F3C96E; outline-offset: 2px; }
  input[type=range] { width: 120px; accent-color: #E9AF45; }
  .seg { display: inline-flex; border: 1px solid #344057; border-radius: 8px; overflow: hidden; }
  .seg button { border: 0; background: transparent; color: #B9BFCC; padding: 3px 8px; cursor: pointer; font-size: 12px; }
  .seg button[aria-pressed="true"] { background: #E9AF45; color: #1a1406; font-weight: 650; }
  .test { margin-top: 10px; width: 100%; padding: 7px; border-radius: 8px; border: 1px solid #344057; background: #1b2433; color: #F3C96E; cursor: pointer; font-weight: 600; }
  .test:hover { background: #222c3d; }
  .note { margin: 8px 0 0; font-size: 11px; color: #828b9c; }
</style>
<button class="mute" type="button" aria-pressed="false" title="Sounds are on — press to mute">
  <span class="lvl" aria-hidden="true"></span>
  <svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path d="M3.5 9.5H7l4.5-4v13L7 14.5H3.5z" fill="currentColor" fill-opacity=".2"/>
    <path class="w" d="M15 9.3a3.8 3.8 0 0 1 0 5.4"/>
    <path class="w" d="M17.8 6.6a7.6 7.6 0 0 1 0 10.8"/>
    <path class="xb" d="M3 3.5 21 20.5" stroke="#252731" stroke-width="5"/>
    <path class="x" d="M3 3.5 21 20.5" stroke="#EE765F" stroke-width="2.4"/>
  </svg>
  <span class="ml">Mute</span>
</button>
<button class="fab" type="button" aria-haspopup="dialog" aria-expanded="false" aria-controls="fxp" title="Effects and sounds">
  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
    <path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M6 18l2.5-2.5M15.5 8.5 18 6"/>
    <path class="slash" d="M4 20 20 4" stroke-width="2.2"/>
  </svg>
</button>
<div class="panel" id="fxp" role="dialog" aria-label="Effects and sounds" hidden>
  <h2>Effects and sounds</h2>
  <p>Sparks, fireworks and sounds as you work and as your robots and markets do. They never change what the app does.</p>
  <div class="row"><label for="fx-on">Effects</label><span class="sw"><input id="fx-on" type="checkbox" role="switch" data-k="on"><i></i></span></div>
  <div class="row sub" data-dep><label for="fx-vis">Particles and fireworks</label><span class="sw"><input id="fx-vis" type="checkbox" role="switch" data-k="visuals"><i></i></span></div>
  <div class="row sub" data-dep><label for="fx-snd">Sounds</label><span class="sw"><input id="fx-snd" type="checkbox" role="switch" data-k="sound"><i></i></span></div>
  <div class="row sub" data-dep data-snd><label for="fx-mus">Markets and robots at work</label><span class="sw"><input id="fx-mus" type="checkbox" role="switch" data-k="music"><i></i></span></div>
  <div class="row sub" data-dep data-snd><label for="fx-vol">Volume</label><input id="fx-vol" type="range" min="0" max="1" step="0.05"></div>
  <div class="row sub" data-dep><span>Amount</span><span class="seg" role="group" aria-label="Amount">
    <button type="button" data-i="subtle">Subtle</button><button type="button" data-i="normal">Normal</button><button type="button" data-i="max">Max</button></span></div>
  <button class="test" type="button" data-dep>Play a test</button>
  <p class="note" id="fx-note"></p>
</div>`;
const $ = s => root.querySelector(s);
const fab = $(".fab"), panel = $(".panel"), mute = $(".mute");

const muted = () => !S.on || !S.sound || broken;

function paintMute() {
  const off = muted(), ready = !!(dir && dir.sound.ready);
  mute.classList.toggle("off", off);
  mute.classList.toggle("wait", !off && !ready);
  mute.setAttribute("aria-pressed", String(off));
  mute.querySelector(".ml").textContent = off ? "Muted" : "Mute";
  mute.title = broken ? "Effects stopped after an error — reload the page to try again"
    : off ? "Muted — press to turn the sounds on"
    : ready ? "Sounds are on — press to mute"
    : "Sounds are on; the browser lets them start after your first click on the page — press to mute";
}

function paint() {
  paintMute();
  fab.classList.toggle("off", !S.on || broken);
  fab.title = broken ? "Effects stopped after an error — reload the page to try again" : S.on ? "Effects and sounds: on" : "Effects and sounds: off";
  for (const i of root.querySelectorAll("input[data-k]")) i.checked = !!S[i.dataset.k];
  $("#fx-vol").value = String(S.volume);
  for (const b of root.querySelectorAll(".seg button")) b.setAttribute("aria-pressed", String(b.dataset.i === S.intensity));
  for (const r of root.querySelectorAll("[data-dep]")) r.classList.toggle("dim", !S.on || broken);
  for (const r of root.querySelectorAll("[data-snd]")) if (S.on) r.classList.toggle("dim", !S.sound);
  const calm = document.documentElement.classList.contains("calm");
  $("#fx-note").textContent = broken ? "Stopped after an error; reload the page to try again."
    : calm && S.visuals ? "Animations are off in Settings, so particles stay hidden; sounds still play."
    : S.sound ? "Sounds start after your first click (a browser rule). Kept for this browser." : "Kept for this browser.";
}

function open(on) {
  panel.hidden = !on;
  fab.setAttribute("aria-expanded", String(on));
  if (on) paint();
}

fab.addEventListener("click", () => open(panel.hidden));
mute.addEventListener("click", () => {
  if (broken) return;
  if (muted()) {
    S.on = true; S.sound = true;
    changed(true);
    start().then(() => { if (dir) { const r = mute.getBoundingClientRect(); dir.chime(r.left + r.width / 2, r.top + r.height / 2); } });
  } else { S.sound = false; changed(true); }
});
let lvl = 0;
setInterval(() => {
  const live = !!(dir && S.sound && dir.sound.ready);
  const v = live ? dir.sound.level() : 0;
  const next = Math.max(v, lvl * 0.72);
  if (Math.abs(next - lvl) > 0.004 || (next === 0 && lvl !== 0)) { lvl = next < 0.005 ? 0 : next; mute.style.setProperty("--lvl", lvl.toFixed(3)); }
  const wait = !muted() && !live;
  if (mute.classList.contains("wait") !== wait) paintMute();
}, 70);
root.addEventListener("change", e => {
  const i = e.target;
  if (i.dataset && i.dataset.k) { S[i.dataset.k] = i.checked; changed(true); }
});
$("#fx-vol").addEventListener("input", e => { S.volume = Number(e.target.value); if (dir) dir.apply(); });
$("#fx-vol").addEventListener("change", () => changed(true));
for (const b of root.querySelectorAll(".seg button")) b.addEventListener("click", () => { S.intensity = b.dataset.i; changed(true); });
$(".test").addEventListener("click", () => { if (!S.on || broken) return; start().then(() => dir && dir.demo()); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && !panel.hidden) open(false); }, { capture: true, passive: true });
document.addEventListener("pointerdown", e => { if (!panel.hidden && !e.composedPath().includes(host)) open(false); }, { capture: true, passive: true });
window.addEventListener("storage", e => {
  if (e.key !== KEY) return;
  try { Object.assign(S, JSON.parse(e.newValue || "{}")); } catch { return; }
  if (S.on && !broken) start().then(() => dir && dir.apply()); else stop();
  paint();
});

document.body.appendChild(host);
paint();
const overlay = document.getElementById("overlay");
const aside = () => {
  const busy = !!(overlay && overlay.querySelector(".modal"));
  host.style.display = busy ? "none" : "";
  if (busy && !panel.hidden) open(false);
};
if (overlay) new MutationObserver(aside).observe(overlay, { childList: true });
aside();
if (S.on) start();
window.hcbFx = { get director() { return dir; }, settings: S, demo: () => dir && dir.demo(), muted };
