
import { api, rawFetch, h, hostOf, sleep, errorWords, toast, personHere } from "./util.js";
import { t } from "./i18n.js";

let cur = null;
const STATE_EVERY_MS = 3000;

export function isOpen() { return !!cur; }
export function closeBrowser() { if (cur) cur.close(); }

export function openBrowser({ mid = null, bid = "bot", task = null, url = "", post = null } = {}) {
  if (cur) cur.close();
  const root = document.getElementById("browser");
  const B = {
    mid, bid: String(bid || "bot"), task, url: String(url || ""), post,
    alive: true, seq: 0, w: 0, h: 0, touch: false, canDone: false, depth: 1, closed: false, opened: false,
    frameUrl: "", title: "", ctl: null, shown: null, chain: Promise.resolve(), stateT: 0, soonT: 0, wheelT: 0,
  };
  const base = B.bid === "bot" ? "bot/browser/" : `businesses/${encodeURIComponent(B.bid)}/browser/`;

  const btn = (label, txt, fn, cls) => {
    const b = h("button", { class: cls || "icon-btn", type: "button", "aria-label": label, title: label }, txt);
    b.addEventListener("click", e => { e.preventDefault(); fn(b); });
    return b;
  };
  const hostEl = h("div", { class: "br-host" });
  const dots = h("span", { class: "br-dots", "aria-hidden": "true" });
  const titleEl = h("div", { class: "br-ttl" });
  const where = h("div", { class: "br-where" }, h("div", { class: "br-host-row" }, hostEl), titleEl);
  const doneBtn = btn(t("br_done_tip"), t("br_done"), () => done(), "chip br-done");
  doneBtn.hidden = true;
  const top = h("div", { class: "br-top" },
    btn(t("br_back"), "←", () => send("nav", { op: "back" })),
    btn(t("br_forward"), "→", () => send("nav", { op: "forward" })),
    btn(t("br_reload"), "⟳", () => send("nav", { op: "reload" })),
    where, doneBtn,
    btn(t("br_close"), "✕", () => giveBack(), "icon-btn br-x"));
  const img = h("img", { alt: "", draggable: "false", class: "blank" });
  const msgText = h("div", { class: "br-msg-text" });
  const msgBtn = h("button", { class: "chip", type: "button", hidden: true });
  msgBtn.addEventListener("click", () => openUrl());
  const msg = h("div", { class: "br-msg", role: "status" }, msgText, msgBtn);
  const stage = h("div", { class: "br-stage" }, img, msg);
  const typeIn = h("input", { type: "text", autocomplete: "off", autocapitalize: "off", autocorrect: "off", spellcheck: "false",
    enterkeyhint: "enter", placeholder: t("br_type"), "aria-label": t("br_type") });
  const sendKeysBtn = btn(t("br_send_keys"), t("br_send_keys"), () => sendKeys(false), "chip small");
  const enterBtn = btn(t("br_enter"), t("br_enter"), () => sendKeys(true), "chip small");
  const bottom = h("div", { class: "br-bottom" }, typeIn, sendKeysBtn, enterBtn);
  const hint = h("div", { class: "br-hint" }, t("br_hint"));
  root.replaceChildren(top, stage, hint, bottom);
  root.hidden = false;
  root.setAttribute("role", "dialog");
  root.setAttribute("aria-modal", "true");
  root.setAttribute("aria-label", t("br_title"));
  document.body.classList.add("br-open");
  showMsg(t("br_connecting"));

  function showMsg(text, withOpen) {
    msgText.textContent = text;
    const host = hostOf(B.url);
    msgBtn.hidden = !(withOpen && B.url && host);
    if (!msgBtn.hidden) msgBtn.textContent = t("br_open", { host });
    msg.hidden = false;
  }

  function drawWhere() {
    hostEl.textContent = hostOf(B.frameUrl) || B.frameUrl || hostOf(B.url) || t("br_title");
    titleEl.textContent = B.title || "";
    dots.replaceChildren(...Array.from({ length: Math.min(Math.max(B.depth, 1), 6) }, () => h("i")));
    if (B.depth > 1) { hostEl.appendChild(dots); dots.title = t("br_depth", { n: B.depth }); } else dots.remove();
  }
  drawWhere();

  function setCanDone(v) { B.canDone = !!v; doneBtn.hidden = !B.canDone; }
  function applyStack(st) {
    if (!st || typeof st !== "object") return;
    if (st.can_done !== undefined) setCanDone(!!st.can_done);
    if (st.depth !== undefined) setDepth(Number(st.depth));
  }
  function setDepth(n) { const d = Number.isFinite(n) && n > 0 ? Math.floor(n) : 1; if (d !== B.depth) { B.depth = d; drawWhere(); } }

  function send(type, extra = {}) {
    B.chain = B.chain.then(async () => {
      if (!B.alive) return null;
      try {
        const r = await api(base + "input", { body: { type, ...extra, ...(B.bid !== "bot" ? { rec: false } : {}) } });
        if (r && r.stack) applyStack(r.stack);
        if (["nav", "mouse", "key", "open", "done_tab"].includes(type)) stateSoon();
        return r;
      } catch (e) {
        if (B.alive) toast(errorWords(e) || t("br_unavailable", { detail: e.status || "" }));
        return null;
      }
    });
    return B.chain;
  }

  function sendKeys(enter) {
    const text = typeIn.value;
    typeIn.value = "";
    if (text) send("keys", { text: text.slice(0, 5000) });
    if (enter) send("key", { key: "Enter" });
  }
  typeIn.addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); sendKeys(true); }
  });

  async function openUrl() {
    if (!B.url) return;
    B.opened = true;
    showMsg(t("br_connecting"));
    if (B.bid === "bot") {
      try { await api("bot/browser/open", { body: { url: B.url } }); stateSoon(); }
      catch (e) { toast(errorWords(e)); showMsg(t("br_closed"), true); }
    } else {
      send("open", { url: B.url, ...(B.task ? { task: B.task } : {}) });
    }
  }

  async function done() {
    if (!B.canDone) return;
    setCanDone(false);
    if (B.bid === "bot") {
      B.chain = B.chain.then(async () => {
        try {
          const r = await api("bot/browser/done", { body: {} });
          if (r && r.ok === false && r.said) toast(String(r.said));
          if (r) applyStack(r.stack || r);
        } catch (e) { toast(errorWords(e)); }
        stateSoon();
      });
    } else {
      send("done_tab");
    }
  }

  async function giveBack() {
    const pending = typeIn.value;
    if (pending) sendKeys(false);
    await B.chain.catch(() => null);
    try {
      if (B.mid) {
        if (B.post) await B.post(B.mid, { action: "done" });
        else await api(`bot/messages/${encodeURIComponent(B.mid)}/card`, { body: { action: "done" } });
      } else {
        await api(base + "control", { body: { who: "robot", ...(B.task ? { task: B.task } : {}) } });
      }
    } catch (e) {
      toast(errorWords(e));
    }
    close();
  }

  function pos(e) {
    const r = img.getBoundingClientRect();
    const nw = B.w || img.naturalWidth || r.width, nh = B.h || img.naturalHeight || r.height;
    const k = Math.min(r.width / nw, r.height / nh) || 1;
    const dw = nw * k, dh = nh * k, ox = (r.width - dw) / 2, oy = 0;
    const rx = (e.clientX - r.left - ox) / dw, ry = (e.clientY - r.top - oy) / dh;
    const fx = Math.min(Math.max(rx, 0), 1), fy = Math.min(Math.max(ry, 0), 1);
    const inside = rx >= 0 && rx <= 1 && ry >= 0 && ry <= 1;
    return { fx: Math.round(fx * 10000) / 10000, fy: Math.round(fy * 10000) / 10000, k, inside };
  }
  let pt = null, wheel = { dx: 0, dy: 0, at: null };
  const flushWheel = () => {
    B.wheelT = 0;
    const w = wheel; wheel = { dx: 0, dy: 0, at: null };
    if (Math.abs(w.dx) < 1 && Math.abs(w.dy) < 1) return;
    send("wheel", { dx: Math.round(w.dx), dy: Math.round(w.dy), ...(w.at ? { fx: w.at.fx, fy: w.at.fy } : {}) });
  };
  img.addEventListener("pointerdown", e => {
    if (e.button !== undefined && e.button > 0) return;
    e.preventDefault();
    try { img.setPointerCapture(e.pointerId); } catch {  }
    pt = { id: e.pointerId, x: e.clientX, y: e.clientY, lx: e.clientX, ly: e.clientY, moved: false };
  });
  img.addEventListener("pointermove", e => {
    if (!pt || e.pointerId !== pt.id) return;
    if (Math.hypot(e.clientX - pt.x, e.clientY - pt.y) > 8) pt.moved = true;
    if (!pt.moved) return;
    const p = pos(e);
    const k = p.k > 0 ? 1 / p.k : 1;
    wheel.dx += (pt.lx - e.clientX) * k; wheel.dy += (pt.ly - e.clientY) * k; wheel.at = p;
    pt.lx = e.clientX; pt.ly = e.clientY;
    if (!B.wheelT) B.wheelT = setTimeout(flushWheel, 120);
  });
  img.addEventListener("pointerup", e => {
    if (!pt || e.pointerId !== pt.id) return;
    const was = pt; pt = null;
    if (was.moved) return;
    if (!B.shown) return;
    const p = pos(e);
    if (!p.inside) return;
    send("mouse", { fx: p.fx, fy: p.fy, action: B.touch ? "tap" : "click" });
  });
  img.addEventListener("pointercancel", () => { pt = null; });
  img.addEventListener("contextmenu", e => e.preventDefault());
  stage.addEventListener("wheel", e => {
    if (!B.shown) return;
    e.preventDefault();
    wheel.dx += e.deltaX; wheel.dy += e.deltaY; wheel.at = pos(e);
    if (!B.wheelT) B.wheelT = setTimeout(flushWheel, 140);
  }, { passive: false });

  function applyState(s) {
    if (!s || typeof s !== "object") return;
    const f = s.frame && typeof s.frame === "object" ? s.frame : {};
    const prof = s.profile && typeof s.profile === "object" ? s.profile : {};
    B.touch = !!(s.touch ?? f.touch ?? prof.has_touch ?? prof.touch ?? false);
    applyStack(s.stack && typeof s.stack === "object" ? s.stack : f.depth !== undefined || f.can_done !== undefined ? f : s);
    B.closed = s.closed === true || s.open === false || f.closed === true;
    if (f.url && !B.frameUrl) { B.frameUrl = String(f.url); B.title = String(f.title || ""); drawWhere(); }
    if (B.closed) {
      if (B.url && !B.opened) openUrl();
      else if (!B.shown) showMsg(t("br_closed"), true);
    }
  }
  async function loadState() {
    clearTimeout(B.soonT); B.soonT = 0;
    if (!B.alive) return;
    try { applyState(await api(base + "state", { background: !personHere() })); } catch {  }
  }
  function stateSoon() { clearTimeout(B.soonT); B.soonT = setTimeout(loadState, 700); }
  async function stateLoop() {
    await loadState();
    while (B.alive) {
      await sleep(STATE_EVERY_MS);
      if (B.alive && !document.hidden) await loadState();
    }
  }

  async function frameLoop() {
    while (B.alive) {
      if (document.hidden) { await sleep(1000); continue; }
      try {
        B.ctl = new AbortController();
        const r = await rawFetch("api/" + base + "frame?after=" + B.seq, { signal: B.ctl.signal });
        if (!B.alive) break;
        if (r.status === 200) {
          const seq = Number(r.headers.get("X-Frame-Seq")) || 0;
          if (seq !== B.seq || !B.shown) {
            const u = URL.createObjectURL(await r.blob());
            img.src = u;
            try { await img.decode(); }
            catch (e) { URL.revokeObjectURL(u); if (B.shown) img.src = B.shown; throw e; }
            if (!B.alive) { URL.revokeObjectURL(u); break; }
            if (B.shown) URL.revokeObjectURL(B.shown);
            B.shown = u; B.seq = seq;
          } else {
            await r.arrayBuffer();
          }
          B.w = Number(r.headers.get("X-Frame-W")) || img.naturalWidth;
          B.h = Number(r.headers.get("X-Frame-H")) || img.naturalHeight;
          const cd = r.headers.get("X-Frame-Can-Done");
          if (cd !== null) setCanDone(cd === "1" || cd.toLowerCase() === "true");
          const dp = r.headers.get("X-Frame-Depth");
          if (dp !== null) setDepth(Number(dp));
          const fu = dec(r.headers.get("X-Frame-Url")), ft = dec(r.headers.get("X-Frame-Title"));
          if (fu !== B.frameUrl || ft !== B.title) {
            const moved = fu !== B.frameUrl;
            B.frameUrl = fu; B.title = ft; drawWhere();
            if (moved) stateSoon();
          }
          img.classList.remove("blank");
          msg.hidden = true;
          B.closed = false;
        } else if (r.status === 204) {
          await r.arrayBuffer().catch(() => null);
          if (!B.shown) showMsg(B.closed ? t("br_closed") : t("br_connecting"), true);
          await sleep(700);
        } else {
          let d = await r.text().catch(() => "");
          try { const j = JSON.parse(d); d = typeof j.detail === "string" ? j.detail : ""; } catch {  }
          if (!B.shown) showMsg(t("br_unavailable", { detail: String(d).slice(0, 160) }));
          else toast(t("br_unavailable", { detail: String(d).slice(0, 160) }), 2500);
          await sleep(3000);
        }
      } catch (e) {
        if (!B.alive) break;
        if (e && e.name === "AbortError") continue;
        if (!B.shown) showMsg(t("br_unavailable", { detail: "" }));
        await sleep(2000);
      }
    }
  }
  const dec = v => { try { return decodeURIComponent(v || ""); } catch { return String(v || ""); } };

  const onVis = () => { if (document.hidden && B.ctl) B.ctl.abort(); };
  document.addEventListener("visibilitychange", onVis);

  function close() {
    if (!B.alive) return;
    B.alive = false;
    if (B.ctl) B.ctl.abort();
    clearTimeout(B.soonT); clearTimeout(B.wheelT);
    document.removeEventListener("visibilitychange", onVis);
    if (B.shown) URL.revokeObjectURL(B.shown);
    B.shown = null;
    root.hidden = true;
    root.replaceChildren();
    document.body.classList.remove("br-open");
    if (cur === B) cur = null;
  }
  B.close = close;
  cur = B;
  stateLoop();
  frameLoop();
  return B;
}
