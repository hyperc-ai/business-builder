import { api, h, copyButton, setText, setTip, failed, toast, busy, safeUrl } from "./core.js";
import { newEntryDialog, testPanel } from "./signinsteps.js";

const POS_KEY = "hcb.loginCard.pos";
const REVEAL_MS = 90000;
const FETCH_DEBOUNCE_MS = 250;
const MARGIN = 8;
const KEY_STEP = 20;

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/loginbubble.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/loginbubble.css" }));
}

function loadPos() {
  try { const p = JSON.parse(localStorage.getItem(POS_KEY) || "null"); if (p && isFinite(p.fx) && isFinite(p.fy)) return p; } catch {  }
  return null;
}
function savePos(p) { try { localStorage.setItem(POS_KEY, JSON.stringify(p)); } catch {  } }

export function loginCard(bid, host) {
  stylesheet();
  let url = "", view = null, dismissed = "", open = false, min = false, seq = 0, fetchT = null, who = "";
  let rec = null;
  let after = null;
  let vaultData = null;
  let pos = loadPos();
  const W = () => (view && view.words) || {};

  const count = h("span", { class: "lgb-n" });
  const button = h("button", { class: "btn sm ghost lgb-open", type: "button", hidden: true, "aria-expanded": "false",
    onclick: () => { if (open && !min) hide(true); else show(); } },
  h("span", { class: "lgb-keyicon", "aria-hidden": "true" }, "🔑"), h("span", { class: "lgb-blabel" }, "Logins"), count);

  const title = h("b", { class: "lgb-title" });
  const minBtn = h("button", { class: "lgb-icon", type: "button", "aria-label": "Minimize", onclick: e => { e.stopPropagation(); setMin(!min); } }, "–");
  const closeBtn = h("button", { class: "lgb-icon", type: "button", "aria-label": "Close", onclick: e => { e.stopPropagation(); hide(true); } }, "×");
  const head = h("div", { class: "lgb-head", tabindex: 0 },
    h("span", { class: "lgb-grip", "aria-hidden": "true" }), h("span", { class: "lgb-keyicon", "aria-hidden": "true" }, "🔑"), title, minBtn, closeBtn);
  const body = h("div", { class: "lgb-body" });
  const card = h("section", { class: "lgb", role: "dialog", "aria-modal": "false", hidden: true }, head, body);
  host.appendChild(card);
  const pageSec = h("section", { class: "card lgb-newentry", hidden: true });
  const placeSec = () => { if (!pageSec.isConnected) { const lb = host.closest(".livebrowser") || host; if (lb.parentNode) lb.after(pageSec); } };

  const room = () => {
    const hr = host.getBoundingClientRect(), cr = card.getBoundingClientRect();
    return { w: Math.max(0, hr.width - cr.width - 2 * MARGIN), h: Math.max(0, hr.height - cr.height - 2 * MARGIN), hr };
  };
  const place = () => {
    if (card.hidden) return;
    const r = room();
    const p = pos || { fx: 1, fy: 0 };
    card.style.left = `${MARGIN + Math.round(Math.min(Math.max(p.fx, 0), 1) * r.w)}px`;
    card.style.top = `${MARGIN + Math.round(Math.min(Math.max(p.fy, 0), 1) * r.h)}px`;
  };
  const moveTo = (x, y) => {
    const r = room();
    pos = { fx: r.w ? Math.min(Math.max((x - MARGIN) / r.w, 0), 1) : 0, fy: r.h ? Math.min(Math.max((y - MARGIN) / r.h, 0), 1) : 0 };
    place();
  };
  let drag = null;
  head.addEventListener("pointerdown", e => {
    if (e.button !== 0 || e.target.closest("button")) return;
    const cr = card.getBoundingClientRect();
    drag = { id: e.pointerId, dx: e.clientX - cr.left, dy: e.clientY - cr.top, moved: false };
    try { head.setPointerCapture(e.pointerId); } catch {  }
    card.classList.add("lgb-dragging");
    e.preventDefault();
  });
  head.addEventListener("pointermove", e => {
    if (!drag || drag.id !== e.pointerId) return;
    const hr = host.getBoundingClientRect();
    drag.moved = true;
    moveTo(e.clientX - hr.left - drag.dx, e.clientY - hr.top - drag.dy);
  });
  const endDrag = e => {
    if (!drag || drag.id !== e.pointerId) return;
    card.classList.remove("lgb-dragging");
    if (drag.moved) savePos(pos);
    drag = null;
  };
  head.addEventListener("pointerup", endDrag);
  head.addEventListener("pointercancel", endDrag);
  head.addEventListener("keydown", e => {
    const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (d) {
      e.preventDefault();
      const step = KEY_STEP * (e.shiftKey ? 3 : 1), hr = host.getBoundingClientRect(), cr = card.getBoundingClientRect();
      moveTo(cr.left - hr.left + d[0] * step, cr.top - hr.top + d[1] * step);
      savePos(pos);
    } else if (e.key === "Escape") {
      e.preventDefault(); hide(true);
    }
  });
  const ro = typeof ResizeObserver === "function" ? new ResizeObserver(() => place()) : null;
  if (ro) { ro.observe(host); ro.observe(card); }

  const sync = () => {
    button.setAttribute("aria-expanded", String(open && !min));
    card.classList.toggle("lgb-min", min);
    minBtn.textContent = min ? "+" : "–";
    const w = W();
    minBtn.setAttribute("aria-label", min ? (w.expand_tip || "Expand") : (w.minimize || "Minimize"));
    minBtn.title = min ? (w.expand_tip || "") : (w.minimize_tip || "");
    closeBtn.setAttribute("aria-label", w.close || "Close");
    closeBtn.title = w.close_tip || "";
    head.title = w.drag_tip || "";
    head.setAttribute("aria-label", `${(view && view.title) || ""} — ${w.drag_tip || ""}`);
  };
  const show = () => {
    if (!view) return;
    open = true; min = false; card.hidden = false;
    sync(); place();
  };
  const hide = byMember => {
    if (byMember && view) dismissed = view.key;
    if (byMember && after) { after = null; if (view) draw(); }
    open = false; card.hidden = true;
    clearSecrets();
    sync();
  };
  const setMin = m => { min = m; if (m) clearSecrets(); sync(); place(); };

  const reveal = name => api(`vault/${encodeURIComponent(name)}/reveal`, { body: {} });
  let hiders = [];
  const clearSecrets = () => { for (const f of hiders) f(); hiders = []; };

  const row = (label, value, ...actions) => h("div", { class: "lgb-row" },
    h("span", { class: "lgb-k" }, label), value, h("span", { class: "lgb-acts" }, ...actions));

  const passwordRow = e => {
    const w = W();
    if (e.shared) return h("div", { class: "lgb-row lgb-note" }, h("span", { class: "lgb-k" }, w.password), h("span", { class: "lgb-v small muted" }, e.shared_note));
    if (!e.has_secret) return row(w.password, h("span", { class: "lgb-v muted" }, w.no_password));
    const val = h("code", { class: "lgb-v lgb-secret", "aria-live": "polite" }, "••••••••");
    let shown = false, timer = null;
    const conceal = () => { clearTimeout(timer); shown = false; val.textContent = "••••••••"; val.classList.remove("lgb-shown"); setText(toggle, w.reveal); setTip(toggle, w.reveal_tip); };
    const toggle = h("button", { class: "btn sm ghost", type: "button", tip: w.reveal_tip, onclick: async ev => {
      const btn = ev.currentTarget;
      if (shown) { conceal(); return; }
      btn.disabled = true;
      try {
        const r = await reveal(e.name);
        if (!val.isConnected) return;
        shown = true; val.textContent = r.secret || ""; val.classList.add("lgb-shown");
        setText(toggle, w.hide); setTip(toggle, w.hide_tip);
        clearTimeout(timer); timer = setTimeout(conceal, REVEAL_MS);
        hiders.push(conceal);
      } catch (err) { failed(err); } finally { btn.disabled = false; }
    } }, w.reveal);
    const copy = copyButton(w.copy, w.copy_pass_tip, async () => (await reveal(e.name)).secret || "", { cls: "btn sm", done: w.copied });
    return row(w.password, val, toggle, copy);
  };

  const codeRow = e => {
    const w = W();
    if (e.shared) return h("div", { class: "lgb-row lgb-note" }, h("span", { class: "lgb-k" }, w.code), h("span", { class: "lgb-v small muted" }, e.shared_note));
    const val = h("code", { class: "lgb-v lgb-code", "aria-live": "polite" }, "••••••");
    const left = h("span", { class: "tiny muted lgb-left" });
    let cur = null, timer = null;
    const stop = () => { clearInterval(timer); cur = null; val.textContent = "••••••"; left.textContent = ""; };
    const fetchCode = async () => {
      const t0 = performance.now(), r = await reveal(e.name);
      cur = { code: r.secret || "", until: t0 + (Number(r.valid_for) || 30) * 1000 };
      val.textContent = cur.code;
      clearInterval(timer);
      const tick = () => {
        if (!val.isConnected) { clearInterval(timer); return; }
        const s = Math.max(0, Math.ceil((cur.until - performance.now()) / 1000));
        if (!s) { stop(); left.textContent = w.code_expired; } else left.textContent = ` ${String(w.code_left || "{s} s").replace("{s}", s)}`;
      };
      timer = setInterval(tick, 250); tick();
      hiders.push(stop);
      return cur.code;
    };
    const get = h("button", { class: "btn sm ghost", type: "button", tip: w.code_tip, onclick: async ev => {
      const btn = ev.currentTarget; btn.disabled = true;
      try { await fetchCode(); } catch (err) { failed(err); } finally { btn.disabled = false; }
    } }, w.code_get);
    const copy = copyButton(w.copy, w.code_copy_tip, async () => (cur && cur.until - performance.now() > 3000) ? cur.code : fetchCode(), { cls: "btn sm", done: w.copied });
    return row(w.code, h("span", { class: "lgb-v" }, val, left), get, copy);
  };

  const entry = e => {
    const w = W();
    if (e.other_site) {
      return h("div", { class: `lgb-entry lgb-other${e.exact ? " lgb-exact" : ""}`, "data-login": e.name },
        h("div", { class: "lgb-ehead" }, h("b", { class: "lgb-name" }, e.name), e.badge ? h("span", { class: "lgb-badge" }, e.badge) : null),
        h("p", { class: "small muted lgb-elsewhere" }, e.other_site));
    }
    const user = e.username
      ? row(w.username, h("code", { class: "lgb-v lgb-user" }, e.username), copyButton(w.copy, w.copy_user_tip, () => e.username, { cls: "btn sm", done: w.copied }))
      : (e.kind === "totp" ? null : row(w.username, h("span", { class: "lgb-v muted" }, w.no_username)));
    return h("div", { class: `lgb-entry${e.exact ? " lgb-exact" : ""}`, "data-login": e.name },
      h("div", { class: "lgb-ehead" }, h("b", { class: "lgb-name" }, e.name), e.badge ? h("span", { class: "lgb-badge" }, e.badge) : null),
      user,
      e.kind === "totp" ? codeRow(e) : passwordRow(e));
  };

  const fmt = (s, kw = {}) => String(s || "").replace(/\{(\w+)\}/g, (m, k) => (k in kw ? String(kw[k]) : m));
  const recSlot = h("div", { class: "lgb-rec-slot" });
  const afterSlot = h("div", { class: "lgb-rec-slot", "data-r": "after-slot" });
  const pick = (st, key, dflt) => (rec[key][st.n] !== undefined ? rec[key][st.n] : dflt);
  const optOf = (options, name) => (options || []).find(o => o.name && o.name === name);
  const defaultScope = r => {
    let set = null;
    const meet = o => { const ok = o ? o.ok_for || [] : []; set = set === null ? new Set(ok) : new Set([...set].filter(x => ok.includes(x))); };
    for (const st of r.steps) {
      if (st.type === "credentials") meet(optOf(st.options, pick(st, "picks", st.entry)));
      else if (st.type === "sso") { const v = pick(st, "picks", st.entry); if (v) meet(optOf(st.options, v)); }
      else if (st.type === "code") {
        const src = pick(st, "src", st.source);
        if (src === "email") meet(optOf(st.mailbox.options, pick(st, "mb", st.mailbox.entry)));
        else if (src === "totp") meet(optOf(st.totp.options, pick(st, "totp", st.totp.entry)));
      }
    }
    const all = (r.businesses || []).map(b => b.id);
    const ids = set === null ? all : all.filter(x => set.has(x));
    return ids.length ? ids : [r.business];
  };
  const existing = r => (r.signins || []).find(x => x.name === rec.name.trim()) || null;
  const scopeNow = r => {
    if (rec.scope !== null) return rec.scope;
    const ex = existing(r);
    return ex ? ex.scope : defaultScope(r);
  };
  const scopeLabel = (r, sc) => {
    const w = r.words || {};
    if (sc === "*") return w.rec_all || "";
    const ids = Array.isArray(sc) ? sc : [];
    if (ids.length === 1) return ((r.businesses || []).find(b => b.id === ids[0]) || {}).label || ids[0];
    return fmt(w.rec_usable_n, { n: ids.length });
  };

  const openNew = async (r, kind, ctx, done) => {
    try {
      if (!vaultData) vaultData = await api("vault");
    } catch (e) { failed(e); return; }
    placeSec();
    const K = (vaultData.kinds || []).find(k => k.key === "signin") || {};
    const sc = scopeNow(r);
    const e = await newEntryDialog({ kind, n: ctx.n, name: ctx.name || "", url: ctx.url || "", scope: sc === "*" ? "*" : sc,
      forBid: bid, K, kinds: vaultData.kinds, mailbox: vaultData.mailbox, usable: vaultData.usable_by, entries: vaultData.entries, mount: pageSec });
    if (!e) return;
    done(e.name);
    await load();
  };

  const select = (options, value, first, attrs) => {
    const sel = h("select", attrs);
    const os = [h("option", { value: "" }, first)];
    for (const o of options || []) {
      os.push(o.divider ? h("option", { value: "", disabled: true, "data-divider": "1" }, o.label) : h("option", { value: o.name }, o.label));
    }
    sel.append(...os);
    sel.value = value && (options || []).some(o => o.name === value) ? value : "";
    return sel;
  };

  const recStep = (r, st) => {
    const w = r.words || {};
    const redraw = () => drawRec(r);
    const parts = [h("div", { class: "lgb-rec-says small" }, h("b", null, fmt(w.rec_step_n, { n: st.n })), " ", st.says || "")];
    const newBtn = (label, kind, ctx, set, hl) => h("button", { class: "btn sm ghost lgb-rec-new" + (hl ? " lgb-rec-new-hl" : ""), type: "button",
      "data-r": "new", tip: fmt(w.rec_new_tip, { kind: ctx.kindLabel || kind }), onclick: busy(() => openNew(r, kind, ctx, set)) }, label);
    if (st.type === "credentials" || st.type === "sso") {
      const v = pick(st, "picks", st.entry);
      const sel = select(st.options, v, st.type === "sso" ? st.session : w.rec_choose, { "data-r": "entry", "aria-label": fmt(w.rec_step_n, { n: st.n }) });
      sel.addEventListener("change", () => { rec.picks[st.n] = sel.value; redraw(); });
      const none = !(st.options || []).some(o => o.name);
      parts.push(h("div", { class: "lgb-rec-pick" }, sel,
        newBtn(w.rec_new, "login", { n: st.n, name: (st.new || {}).name || "", url: (st.new || {}).url || "", kindLabel: st.kind }, name => { rec.picks[st.n] = name; },
          st.type === "sso" ? !!st.missing && !v : none)));
      if ((st.type === "credentials" && none) || (st.type === "sso" && st.missing && !v)) parts.push(h("p", { class: "tiny muted lgb-rec-hint" }, fmt(w.rec_new_missing, { kind: st.kind || "" })));
    } else if (st.type === "code") {
      const src = pick(st, "src", st.source);
      const radio = (key, label) => h("label", { class: "lgb-rec-src" }, h("input", { type: "radio", name: `lgb-src-${r.id}-${st.n}`, value: key, "data-r": `src-${key}`,
        checked: src === key || null, onchange: () => { rec.src[st.n] = key; redraw(); } }), h("span", null, label));
      const sub = [];
      if (src === "email") {
        const mv = pick(st, "mb", st.mailbox.entry);
        const sel = select(st.mailbox.options, mv, w.rec_choose, { "data-r": "mailbox", "aria-label": w.rec_mailbox });
        sel.addEventListener("change", () => { rec.mb[st.n] = sel.value; redraw(); });
        const from = h("input", { type: "text", autocomplete: "off", spellcheck: "false", "data-r": "from", placeholder: st.from_ph || "", value: pick(st, "from", ""),
          oninput: e => { rec.from[st.n] = e.target.value; } });
        sub.push(h("div", { class: "lgb-rec-field" }, h("span", { class: "lgb-k" }, w.rec_mailbox), h("div", { class: "lgb-rec-pick" }, sel,
          newBtn(w.rec_new_mailbox, "mailbox", { n: st.n }, name => { rec.mb[st.n] = name; }, !(st.mailbox.options || []).some(o => o.name)))));
        sub.push(h("label", { class: "lgb-rec-field" }, h("span", { class: "lgb-k" }, w.rec_from), from));
      } else if (src === "totp") {
        const tv = pick(st, "totp", st.totp.entry);
        const sel = select(st.totp.options, tv, w.rec_choose, { "data-r": "totp", "aria-label": w.rec_totp });
        sel.addEventListener("change", () => { rec.totp[st.n] = sel.value; redraw(); });
        sub.push(h("div", { class: "lgb-rec-field" }, h("span", { class: "lgb-k" }, w.rec_totp), h("div", { class: "lgb-rec-pick" }, sel,
          newBtn(w.rec_new_totp, "totp", { n: st.n, url: (st.totp.new || {}).url || "" }, name => { rec.totp[st.n] = name; }, !(st.totp.options || []).some(o => o.name)))));
      } else if (src === "sms") {
        sub.push(h("p", { class: "tiny muted lgb-rec-hint" }, w.rec_code_sms_note));
      }
      parts.push(h("fieldset", { class: "lgb-rec-code", "data-r": "code" }, h("legend", { class: "small" }, w.rec_code_q),
        h("div", { class: "lgb-rec-srcs" }, radio("email", w.rec_code_email), radio("totp", w.rec_code_totp), radio("sms", w.rec_code_sms)), ...sub));
    }
    return h("div", { class: "lgb-rec-step", "data-rstep": String(st.n), "data-type": st.type }, ...parts);
  };

  const recSteps = r => {
    const w = r.words || {}, out = [];
    const withFields = (o, keys) => { const f = Object.fromEntries(Object.entries(o._f || {}).filter(([k, v]) => v && keys.includes(k))); delete o._f; if (Object.keys(f).length) o.fields = f; return o; };
    for (const st of r.steps) {
      if (st.type === "credentials") {
        const e = pick(st, "picks", st.entry);
        if (!e) return { why: fmt(w.rec_entry_need, { n: st.n }) };
        out.push(withFields({ type: "credentials", entry: e, _f: st.fields, ...(st.lead ? { lead: true } : {}) }, ["identifier", "password", "submit"]));
      } else if (st.type === "sso") {
        out.push(withFields({ type: "sso", provider: st.provider, entry: pick(st, "picks", st.entry) || "", _f: st.fields, ...(st.lead ? { lead: true } : {}) }, ["start"]));
      } else if (st.type === "code") {
        const src = pick(st, "src", st.source);
        if (src === "email") {
          const e = pick(st, "mb", st.mailbox.entry);
          if (!e) return { why: fmt(w.rec_entry_need, { n: st.n }) };
          const o = { type: "email_code", entry: e, _f: st.fields };
          const fr = String(pick(st, "from", "") || "").trim();
          if (fr) o.from = fr;
          out.push(withFields(o, ["code", "submit"]));
        } else if (src === "totp") {
          const e = pick(st, "totp", st.totp.entry);
          if (!e) return { why: fmt(w.rec_entry_need, { n: st.n }) };
          out.push(withFields({ type: "totp", entry: e, _f: st.fields }, ["code", "submit"]));
        } else if (src === "sms") out.push({ type: "member_step", why: st.sms_why });
        else return { why: fmt(w.rec_code_need, { n: st.n }) };
      } else if (st.type === "member_step") out.push({ type: "member_step", why: st.why, ...(st.lead ? { lead: true } : {}) });
    }
    return { steps: out };
  };

  const recSection = r => {
    const w = r.words || {};
    if (!rec || rec.id !== r.id) rec = { id: r.id, picks: {}, src: {}, mb: {}, totp: {}, from: {}, name: r.name || "", scope: null, err: r.taken || "", usableOpen: false };
    const ex = existing(r);
    const sc = scopeNow(r);
    const name = h("input", { type: "text", autocomplete: "off", spellcheck: "false", "data-r": "name", value: rec.name, maxlength: "80",
      oninput: e => { rec.name = e.target.value; const nx = existing(r); upd.hidden = !nx; setText(upd, nx ? nx.update : ""); if (rec.scope === null) syncScope(); } });
    const upd = h("p", { class: "tiny lgb-rec-update", "data-r": "update", hidden: !ex }, ex ? ex.update : "");
    const all = h("input", { type: "checkbox", "data-r": "scope-all", checked: sc === "*" || null });
    const boxes = (r.businesses || []).map(b => ({ id: b.id, box: h("input", { type: "checkbox", "data-r": "scope", value: b.id, checked: (sc !== "*" && sc.includes(b.id)) || null }), b }));
    const sum = h("summary", { class: "small", "data-r": "usable" });
    const list = h("div", { class: "lgb-rec-bizs" }, boxes.map(x => h("label", { class: "lgb-rec-biz" }, x.box, h("span", null, x.b.label))));
    const syncSum = () => { const cur = scopeNow(r); setText(sum, `${w.rec_usable || ""}: ${scopeLabel(r, cur)}`); list.hidden = cur === "*"; };
    const syncScope = () => { const cur = scopeNow(r); all.checked = cur === "*"; for (const x of boxes) x.box.checked = cur !== "*" && cur.includes(x.id); syncSum(); };
    const touched = () => { rec.scope = all.checked ? "*" : boxes.filter(x => x.box.checked).map(x => x.id); syncSum(); };
    all.addEventListener("change", touched);
    for (const x of boxes) x.box.addEventListener("change", touched);
    const usable = h("details", { class: "lgb-rec-usable", title: w.rec_usable_tip || null, open: rec.usableOpen || null,
      ontoggle: e => { rec.usableOpen = e.currentTarget.open; } }, sum,
    h("label", { class: "lgb-rec-biz" }, all, h("span", null, w.rec_all)), list);
    syncSum();
    const err = h("p", { class: "small lgb-rec-err", role: "alert", hidden: !rec.err }, rec.err || "");
    const say = t => { rec.err = t || ""; setText(err, rec.err); err.hidden = !rec.err; };
    const save = h("button", { class: "btn sm primary", type: "button", "data-r": "save", tip: w.rec_save_tip, onclick: busy(async () => {
      const got = recSteps(r);
      if (got.why) { say(got.why); return; }
      const bodyOut = { name: rec.name.trim(), steps: got.steps };
      if (!(existing(r) && rec.scope === null)) bodyOut.scope = scopeNow(r);
      let res;
      try { res = await api(`signin-recordings/${encodeURIComponent(r.id)}/save`, { body: bodyOut }); }
      catch (e) {
        const d = e && e.body && e.body.detail;
        if (e.status === 409 && d && typeof d === "object" && d.offer) { rec.name = d.offer; rec.err = d.words || ""; drawRec(r); return; }
        say(String((e && e.message) || "")); return;
      }
      if (res.said) toast(res.said, "success");
      const tp = testPanel({ W: res.verify || {} });
      after = { id: r.id, said: res.said || "", tp, entry: res.entry, words: w };
      rec = null;
      await load(true);
      tp.show(res.entry, { forBid: bid });
    }) }, w.rec_save);
    const notNow = h("button", { class: "btn sm ghost", type: "button", "data-r": "not-now", tip: w.rec_not_now_tip, onclick: busy(async () => {
      const res = await api(`signin-recordings/${encodeURIComponent(r.id)}/dismiss`, { body: {} });
      if (res.said) toast(res.said, "info");
      rec = null;
      await load(true);
    }) }, w.rec_not_now);
    const edit = r.edit && safeUrl(r.edit, { hash: true });
    if (!r.steps.length) {
      return h("div", { class: "lgb-rec", "data-recording": String(r.id) },
        r.unsupported ? h("p", { class: "small lgb-missing" }, r.unsupported) : null, h("div", { class: "lgb-rec-acts" }, notNow));
    }
    return h("div", { class: "lgb-rec", "data-recording": String(r.id) },
      r.summary ? h("p", { class: "small lgb-rec-summary", "data-r": "summary" }, r.summary) : null,
      r.unsupported ? h("p", { class: "tiny lgb-missing" }, r.unsupported) : null,
      h("p", { class: "tiny muted" }, w.rec_intro),
      ...r.steps.map(st => recStep(r, st)),
      h("label", { class: "lgb-rec-field lgb-rec-name" }, h("span", { class: "lgb-k" }, w.rec_name), name),
      upd, usable, err,
      h("div", { class: "lgb-rec-acts" }, save, notNow,
        edit ? h("a", { class: "small lgb-rec-edit", href: edit, "data-r": "edit", title: w.rec_edit_tip || null }, w.rec_edit) : null));
  };
  let recDrawn = "";
  const drawRec = r => {
    recDrawn = JSON.stringify(r);
    const a = document.activeElement;
    let was = null;
    if (a && a !== recSlot && recSlot.contains(a) && a.getAttribute("data-r")) {
      const st = a.closest("[data-rstep]");
      was = { step: st ? st.getAttribute("data-rstep") : null, r: a.getAttribute("data-r"),
        sel: typeof a.selectionStart === "number" && a.type === "text" ? [a.selectionStart, a.selectionEnd] : null };
    }
    recSlot.replaceChildren(recSection(r));
    if (!was) return;
    const scope = was.step === null ? recSlot : recSlot.querySelector(`[data-rstep="${CSS.escape(was.step)}"]`);
    const el = scope && [...scope.querySelectorAll(`[data-r="${CSS.escape(was.r)}"]`)]
      .find(x => was.step !== null || !x.closest("[data-rstep]"));
    if (!el) return;
    el.focus({ preventScroll: true });
    if (was.sel) { try { el.setSelectionRange(was.sel[0], was.sel[1]); } catch {  } }
  };
  const afterSection = () => h("div", { class: "lgb-rec lgb-rec-after", "data-r": "after" },
    h("p", { class: "small lgb-rec-summary" }, after.said), h("p", { class: "tiny muted" }, (after.words || {}).rec_test_intro || ""), after.tp.el);

  const draw = () => {
    const v = view, w = W();
    clearSecrets();
    setText(title, v.title);
    card.setAttribute("aria-label", v.title);
    const n = v.count || 0;
    count.textContent = n ? ` ${n}` : "";
    setText(button.querySelector(".lgb-blabel"), w.button || "Logins");
    button.title = w.button_tip || "";
    button.hidden = !(n || (v.missing || []).length || v.recording || after);
    const guesses = (v.guessed || []).map(entry);
    if (v.recording) { if (!recSlot.firstChild || JSON.stringify(v.recording) !== recDrawn) drawRec(v.recording); }
    else recDrawn = "";
    const showAfter = !!after && (!v.recording || v.recording.id !== after.id);
    if (showAfter) { if (afterSlot._after !== after) { afterSlot._after = after; afterSlot.replaceChildren(afterSection()); } }
    else { afterSlot._after = null; afterSlot.replaceChildren(); }
    const head = [showAfter ? afterSlot : null, v.recording ? recSlot : null].filter(Boolean);
    const rest = [
      v.why ? h("p", { class: "small lgb-why" }, v.why) : null,
      ...(v.missing || []).map(m => h("p", { class: "small lgb-missing", role: "status" }, m.text, " ",
        m.link ? h("a", { href: m.link.url, title: m.link.tip || null }, m.link.label) : null)),
      ...(v.exact || []).map(entry),
      v.exact && v.exact.length && guesses.length
        ? h("details", { class: "lgb-more" }, h("summary", { class: "small" }, `${v.more || ""} (${guesses.length})`), ...guesses)
        : guesses,
      v.empty && !v.recording && !after ? h("p", { class: "small muted" }, v.empty) : null,
      (n ? h("p", { class: "tiny muted lgb-how" }, w.how) : null),
      v.vault ? h("p", { class: "tiny lgb-foot" }, h("a", { href: v.vault.url, title: v.vault.tip || null }, v.vault.label)) : null,
    ].flat().filter(Boolean);
    if (head.length && head.every((x, i) => body.childNodes[i] === x)) {
      const last = head[head.length - 1];
      while (last.nextSibling) last.nextSibling.remove();
      body.append(...rest);
    } else body.replaceChildren(...head, ...rest);
    sync();
  };

  const load = async (force = false) => {
    const mine = ++seq;
    let v;
    try { v = await api(`businesses/${encodeURIComponent(bid)}/browser/logins?url=${encodeURIComponent(url)}`); }
    catch { return; }
    if (mine !== seq || !card.isConnected) return;
    const was = view;
    view = v;
    if (force === true || !was || was.key !== v.key || JSON.stringify(was) !== JSON.stringify(v)) draw();
    const any = (v.count || 0) || (v.missing || []).length || v.recording || after;
    if (!any) { if (open) hide(false); return; }
    if (v.auto && v.key !== dismissed && !open) show();
    else if (open) place();
  };
  const refresh = () => { clearTimeout(fetchT); fetchT = setTimeout(load, FETCH_DEBOUNCE_MS); };
  return {
    button,
    update(u) { const next = String(u || ""); if (next === url && view) return; url = next; refresh(); },
    refresh,
    driving(w) { if (w !== who) { who = w; if (view) refresh(); } },
    destroy() { clearTimeout(fetchT); seq++; clearSecrets(); if (ro) ro.disconnect(); card.remove(); button.remove(); pageSec.remove(); after = null; },
  };
}
