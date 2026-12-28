
import { S, api, h, emit, on, listOf, when, errorWords, safeHref, openExternal, toast, sheet, saveBlob } from "./util.js";
import { t, setLang, choice, detect, NAMES, LANGS, onLang } from "./i18n.js";
import * as push from "./push.js";

const D = { el: null, scrim: null, open: false, view: "root", arg: null, q: "", qT: 0, onPick: null, onNew: null, fromMore: false, gen: 0,
  gmailAt: Date.now(), viaBusy: false };
const docked = () => { try { return matchMedia("(min-width: 1024px)").matches; } catch { return false; } };

const ACTIVE_TASK = ["queued", "running", "waiting_user", "paced"];

export function initDrawer({ onPickChat, onNewBot } = {}) {
  D.el = document.getElementById("drawer");
  D.scrim = document.getElementById("scrim");
  D.onPick = onPickChat;
  D.onNew = onNewBot;
  D.scrim.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", e => { if (e.key === "Escape" && D.open && !docked()) closeDrawer(); });
  try { matchMedia("(min-width: 1024px)").addEventListener("change", syncInert); } catch {  }
  onLang(() => render());
  on("unread", () => { if (D.view === "root") render(); });
  syncInert();
  render();
}

function syncInert() {
  if (!D.el) return;
  const hide = !docked() && !D.open;
  D.el.inert = hide;
  if (hide) D.el.setAttribute("aria-hidden", "true"); else D.el.removeAttribute("aria-hidden");
}

export function openDrawer() {
  D.open = true;
  D.el.classList.add("open");
  D.scrim.hidden = docked();
  syncInert();
  render();
}
export function closeDrawer() {
  if (D.fromMore) { D.fromMore = false; D.view = "root"; D.arg = null; render(); }
  D.open = false;
  D.el.classList.remove("open");
  D.scrim.hidden = true;
  syncInert();
}
export function toggleDrawer() { if (D.open) closeDrawer(); else openDrawer(); }
export function isOpen() { return D.open || docked(); }

export function updateChat(c) {
  if (!c || !c.id) return;
  const old = S.chats.get(c.id) || {};
  if (c.status === "archived") S.chats.delete(c.id);
  else S.chats.set(c.id, { ...old, ...c });
  if (D.view === "root") render();
}

export function refreshIf(view) { if (D.view === view && isOpen()) render(); }

export function show(view, arg = null) { D.view = view; D.arg = arg; render(); }

export function render() {
  if (!D.el) return;
  const gen = ++D.gen;
  const v = VIEWS[D.view] || VIEWS.root;
  D.el.replaceChildren(...v(gen));
}

function avatarFor(c) {
  if (!c || c.kind === "main") return h("span", { class: "avatar main", "aria-hidden": "true" });
  const name = String(c.name || "?");
  let n = 0;
  for (const ch of String(c.id || name)) n = (n * 31 + ch.charCodeAt(0)) >>> 0;
  return h("span", { class: `avatar c${(n % 6) + 1}`, "aria-hidden": "true" }, (name.trim()[0] || "?").toUpperCase());
}
export { avatarFor };

function item(label, { side, onClick, href, cls, icon } = {}) {
  const kids = [icon || null, h("span", { class: "grow" }, label), side !== undefined && side !== null && side !== "" ? h("span", { class: "side" }, side) : null];
  if (href) {
    const a = h("a", { class: ["d-item", cls], href, target: "_blank", rel: "noopener noreferrer" }, ...kids);
    a.addEventListener("click", e => { const nat = window.HyperCBotNative; if (nat && nat.openExternal) { e.preventDefault(); openExternal(href); } });
    return a;
  }
  const b = h("button", { class: ["d-item", cls], type: "button" }, ...kids);
  if (onClick) b.addEventListener("click", onClick);
  return b;
}

function panelHead(title, back = "root", arg = null) {
  const b = h("button", { class: "icon-btn", type: "button", "aria-label": t("back"), title: t("back") }, "←");
  b.addEventListener("click", () => {
    if (back === "root" && D.fromMore && !docked()) { closeDrawer(); return; }
    show(back, arg);
  });
  return h("div", { class: "panel-head" }, b, h("div", { class: "ptitle" }, title));
}

function chatsSorted() {
  return [...S.chats.values()].filter(c => c && c.status !== "archived").sort((a, b) =>
    (a.kind === "main" ? 0 : 1) - (b.kind === "main" ? 0 : 1) || (Number(b.last_msg_at || b.created_at || 0) - Number(a.last_msg_at || a.created_at || 0)));
}

function paceSide() {
  const p = S.boot && S.boot.pace;
  const pct = p && p.week && Number.isFinite(Number(p.week.pct)) ? Math.round(Number(p.week.pct)) : null;
  return pct === null ? "" : `${pct}%`;
}

async function fill(box, gen, load, draw) {
  box.replaceChildren(h("div", { class: "pad muted small" }, t("loading")));
  try {
    const r = await load();
    if (gen !== D.gen) return;
    box.replaceChildren(...[].concat(draw(r)));
  } catch (e) {
    if (gen !== D.gen) return;
    box.replaceChildren(h("div", { class: "pad muted small" }, t("load_failed", { detail: errorWords(e) || e.status || "" })));
  }
}

function statusWord(st) { const k = "st_" + String(st || ""); const w = t(k); return w === k ? String(st || "") : w; }

export function moreItems() {
  const open = view => () => {
    if (view === "contacts") D.q = "";
    show(view);
    if (!docked()) { D.fromMore = true; openDrawer(); }
  };
  const ps = push.state();
  const out = [
    [t("tasks"), "", open("tasks"), "tasks"],
    [t("schedule"), "", open("jobs"), "jobs"],
    [t("contacts"), "", open("contacts"), "contacts"],
    [t("memories"), "", open("memories"), "memories"],
    [t("plan_usage"), paceSide(), open("plan"), "plan"],
    [t("language"), choice() ? NAMES[choice()] : t("lang_auto", { lang: NAMES[detect()] }), open("language"), "language"],
    [t("browser_settings"), t("eng_" + engineNow()), open("browser"), "browser"],
  ];
  const g = gmailState();
  if (g) {
    const side = g.status === "connected" ? t("gmail_connected_as", { email: String(g.email || "") })
      : t(g.status === "reconnect" ? "gmail_reconnect" : "gmail_connect");
    out.push([t("gmail"), side, open("gmail"), "gmail"]);
  }
  out.push([t("email_via"), t("via_" + emailVia()), open("email"), "email-via"]);
  out.push(
    [t("notifications"), ps === "on" || ps === "native" ? t("on") : t("off"), () => toggleNotifications(), "notifications"]);
  const lo = logoutUrl();
  if (lo) out.push([t("sign_out"), "", () => signOut(lo), "signout"]);
  return out;
}

const VIEWS = {
  root() {
    const b = S.boot || {};
    const me = b.me && b.me.username ? "@" + b.me.username : "";
    const out = [h("div", { class: "d-head" }, avatarFor(null),
      h("div", { class: "who" }, h("b", null, t("app_name")), me ? h("span", null, me) : null))];
    const body = h("div", { class: "d-body" });
    body.appendChild(h("div", { class: "d-section" }, t("chats")));
    const nb = h("button", { id: "new-bot-btn", class: "new-bot-btn", type: "button", title: t("new_bot") },
      h("span", { class: "plus", "aria-hidden": "true" }, "+"), h("span", null, t("new_bot_btn")));
    nb.addEventListener("click", () => { if (!docked()) closeDrawer(); if (D.onNew) D.onNew(); });
    body.appendChild(nb);
    for (const c of chatsSorted()) {
      const unread = Number(c.unread || 0) > 0 && c.id !== S.chatId;
      const it = item(c.name || t("app_name"), { icon: avatarFor(c), cls: c.id === S.chatId ? "active" : "",
        onClick: () => { if (D.onPick) D.onPick(c.id); if (!docked()) closeDrawer(); } });
      it.dataset.chat = c.id;
      if (unread) it.appendChild(h("span", { class: "udot", "aria-label": String(c.unread), title: String(c.unread) }));
      if (c.kind === "main" && !enginesOf()) { body.appendChild(it); continue; }
      const optKey = c.kind === "main" ? "chat_settings" : "chat_options";
      const more = h("button", { class: "icon-btn d-more", type: "button", "aria-label": t(optKey, { name: c.name || "" }),
        title: t(optKey, { name: c.name || "" }), dataset: { chat: c.id } }, "⋯");
      more.addEventListener("click", e => { e.stopPropagation(); editChat(c.id); });
      body.appendChild(h("div", { class: "d-row" }, it, more));
    }
    const bb = b.builder && typeof b.builder === "object" ? b.builder : null;
    const bbHref = bb && bb.direct ? safeHref(String(bb.url || "")) : null;
    if (bbHref) {
      body.appendChild(h("div", { class: "d-sep" }));
      body.appendChild(item(t("builder"), { href: bbHref, side: "↗" }));
    }
    out.push(body);
    return out;
  },

  tasks(gen) {
    const box = h("div", { class: "list" });
    fill(box, gen, () => api("bot/tasks"), r => {
      const rows = listOf(r, "tasks");
      if (!rows.length) return h("div", { class: "pad muted small" }, t("empty_tasks"));
      return rows.map(tk => {
        const chips = [];
        if (ACTIVE_TASK.includes(tk.status)) {
          const c = h("button", { class: "chip small", type: "button" }, t("cancel"));
          c.addEventListener("click", async () => {
            try { await api(`bot/tasks/${encodeURIComponent(tk.id)}/cancel`, { body: {} }); render(); }
            catch (e) { toast(errorWords(e)); }
          });
          chips.push(c);
        }
        const res = String(tk.result || "").slice(0, 280);
        return h("div", { class: "row", dataset: { task: tk.id } },
          h("div", { class: "rt" }, String(tk.title || "")),
          h("div", { class: "rs" }, [statusWord(tk.status), tk.updated_at ? t("updated", { when: when(tk.updated_at) }) : ""].filter(Boolean).join(" · ")),
          res ? h("div", { class: "rs" }, res) : null,
          chips.length ? h("div", { class: "chips" }, chips) : null);
      });
    });
    return [panelHead(t("tasks")), h("div", { class: "d-body" }, box)];
  },

  jobs(gen) {
    const box = h("div", { class: "list" });
    fill(box, gen, () => api("bot/jobs"), r => {
      const rows = listOf(r, "jobs");
      if (!rows.length) return h("div", { class: "pad muted small" }, t("empty_jobs"));
      return rows.map(j => {
        const op = (name, label) => {
          const c = h("button", { class: "chip small", type: "button" }, label);
          c.addEventListener("click", async () => {
            try { await api(`bot/jobs/${encodeURIComponent(j.id)}/${name}`, { body: {} }); render(); }
            catch (e) { toast(errorWords(e)); }
          });
          return c;
        };
        const chips = [];
        if (j.status === "active") chips.push(op("pause", t("pause")));
        if (j.status === "paused") chips.push(op("resume", t("resume")));
        if (j.status === "active" || j.status === "paused") chips.push(op("cancel", t("cancel")));
        const bits = [statusWord(j.status)];
        if (j.when) bits.push(String(j.when));
        if (j.next_at && j.status === "active") bits.push(t("next_run", { when: j.next_when ? String(j.next_when) : when(j.next_at) }));
        if (j.last_at) bits.push(t("last_run", { when: when(j.last_at) }));
        if (j.runs) bits.push(t("runs", { n: j.runs }));
        return h("div", { class: "row", dataset: { job: j.id } },
          h("div", { class: "rt" }, String(j.title || "")),
          h("div", { class: "rs" }, bits.join(" · ")),
          chips.length ? h("div", { class: "chips" }, chips) : null);
      });
    });
    return [panelHead(t("schedule")), h("div", { class: "d-body" }, box)];
  },

  contacts() {
    const box = h("div", { class: "list" });
    const search = h("input", { class: "search", type: "search", placeholder: t("search_contacts"), "aria-label": t("search_contacts"), value: D.q, autocomplete: "off" });
    const load = () => fill(box, D.gen, () => api("bot/contacts" + (D.q ? `?q=${encodeURIComponent(D.q)}` : "")), r => {
      const rows = listOf(r, "contacts");
      if (!rows.length) return h("div", { class: "pad muted small" }, t("empty_contacts"));
      return rows.map(c => {
        const row = h("div", { class: "row clickable", role: "button", tabindex: "0", dataset: { contact: c.id } },
          h("div", { class: "rt" }, String(c.name || c.email || c.company || "—")),
          h("div", { class: "rs" }, [c.company, c.email, c.status].filter(Boolean).map(String).join(" · ")));
        const go = () => show("contact", c.id);
        row.addEventListener("click", go);
        row.addEventListener("keydown", e => { if (e.key === "Enter") go(); });
        return row;
      });
    });
    search.addEventListener("input", () => { clearTimeout(D.qT); D.qT = setTimeout(() => { D.q = search.value.trim(); load(); }, 300); });
    const csv = h("button", { class: "chip small", type: "button" }, t("download_csv"));
    csv.addEventListener("click", () => downloadCsv(csv));
    load();
    return [panelHead(t("contacts")), h("div", { class: "d-body" }, h("div", { class: "pad" }, search, csv), box)];
  },

  contact(gen) {
    const box = h("div", { class: "list" });
    const id = D.arg;
    fill(box, gen, () => api(`bot/contacts/${encodeURIComponent(id)}`), r => {
      const c = r && r.contact && typeof r.contact === "object" ? r.contact : (r || {});
      const hist = listOf(r && r.interactions ? r.interactions : (c.interactions || []), "interactions");
      const kv = h("dl", { class: "kv" });
      const add = (k, v) => { if (v === null || v === undefined || v === "" || (Array.isArray(v) && !v.length)) return; kv.appendChild(h("dt", null, t(k))); kv.appendChild(h("dd", null, v instanceof Node ? v : String(Array.isArray(v) ? v.join(", ") : v))); };
      add("f_email", c.email); add("f_phone", c.phone); add("f_company", c.company); add("f_role", c.role);
      add("f_status", c.status);
      if (c.url && safeHref(String(c.url))) add("f_url", h("a", { href: safeHref(String(c.url)), target: "_blank", rel: "noopener noreferrer" }, String(c.url)));
      let tags = c.tags;
      if (typeof tags === "string") { try { tags = JSON.parse(tags); } catch { tags = tags ? [tags] : []; } }
      add("f_tags", Array.isArray(tags) ? tags.map(String) : []);
      add("f_next_action", [c.next_action, c.next_action_at ? when(c.next_action_at) : ""].filter(Boolean).join(" · "));
      add("f_last_contact", c.last_contact_at ? when(c.last_contact_at) : "");
      add("f_notes", c.notes);
      const out = [h("div", { class: "row" }, h("div", { class: "rt" }, String(c.name || c.email || "—")), kv)];
      out.push(h("div", { class: "d-section" }, t("history")));
      if (!hist.length) out.push(h("div", { class: "pad muted small" }, t("no_history")));
      for (const x of hist) out.push(h("div", { class: "row" }, h("div", { class: "rs" }, [when(x.ts), x.kind].filter(Boolean).join(" · ")), h("div", null, String(x.summary || ""))));
      return out;
    });
    return [panelHead(t("contacts"), "contacts"), h("div", { class: "d-body" }, box)];
  },

  memories(gen) {
    const box = h("div", { class: "list" });
    fill(box, gen, () => api("bot/memories"), r => {
      const rows = listOf(r, "memories");
      if (!rows.length) return h("div", { class: "pad muted small" }, t("empty_memories"));
      return rows.map(mm => {
        const f = h("button", { class: "chip small", type: "button" }, t("forget"));
        f.addEventListener("click", async () => {
          try { await api(`bot/memories/${encodeURIComponent(mm.id)}/delete`, { body: {} }); render(); }
          catch (e) { toast(errorWords(e)); }
        });
        return h("div", { class: "row", dataset: { memory: mm.id } },
          h("div", null, String(mm.text || "")),
          h("div", { class: "rs" }, [mm.pinned ? t("pinned") : "", mm.kind || "", mm.updated_at ? when(mm.updated_at) : ""].filter(Boolean).join(" · ")),
          h("div", { class: "chips" }, f));
      });
    });
    return [panelHead(t("memories")), h("div", { class: "d-body" }, box)];
  },

  plan(gen) {
    const box = h("div", { class: "list" });
    fill(box, gen, () => api("bot/pace").catch(() => (S.boot && S.boot.pace) || {}), p => {
      if (S.boot && p && typeof p === "object") S.boot.pace = p;
      return planCard(p || {});
    });
    return [panelHead(t("plan_usage")), h("div", { class: "d-body" }, box)];
  },

  gmail() {
    const g = gmailState() || { status: "none" };
    const on = g.status === "connected";
    const rows = [h("div", { class: "row" }, h("div", { class: "rt" }, t("gmail")),
      h("div", { class: "rs" }, on ? t("gmail_connected_as", { email: String(g.email || "") }) : t(g.status === "reconnect" ? "gmail_reconnect" : "gmail_not_connected")),
      on && g.read ? h("div", { class: "rs" }, t("gmail_can_read")) : null)];
    const chips = [];
    const href = connectHref(g);
    if (href) {
      const a = h("a", { class: "chip", href, target: "_blank", rel: "noopener noreferrer" }, t(on ? "gmail_manage" : (g.status === "reconnect" ? "gmail_reconnect" : "gmail_connect")));
      a.addEventListener("click", e => { S.gmailAway = true; const nat = window.HyperCBotNative; if (nat && nat.openExternal) { e.preventDefault(); openExternal(href); } });
      chips.push(a);
    }
    if (on) {
      const d = h("button", { class: "chip danger", type: "button" }, t("gmail_disconnect"));
      d.dataset.item = "gmail-disconnect";
      d.addEventListener("click", () => disconnectGmail(d));
      chips.push(d);
    }
    if (chips.length) rows.push(h("div", { class: "pad" }, h("div", { class: "chips" }, chips)));
    rows.push(h("p", { class: "pad hint muted small" }, t("gmail_hint")));
    return [panelHead(t("gmail")), h("div", { class: "d-body" }, ...rows)];
  },

  email() {
    const cur = emailVia();
    const rows = EMAIL_VIAS.map(v => {
      const it = item(t("via_" + v), { side: v === cur ? "✓" : "", cls: v === cur ? "active" : "", onClick: () => pickVia(v) });
      it.dataset.via = v;
      it.setAttribute("aria-pressed", v === cur ? "true" : "false");
      return it;
    });
    return [panelHead(t("email_via")), h("div", { class: "d-body" }, ...rows,
      h("p", { class: "pad hint muted small" }, t("email_via_hint")))];
  },

  browser() {
    const cur = engineNow();
    const rows = BOT_ENGINES.map(code => {
      const it = item(t("eng_" + code), { side: code === cur ? "✓" : "", cls: code === cur ? "active" : "", onClick: () => pickBrowser({ browser_engine: code }) });
      it.dataset.engine = code;
      it.setAttribute("aria-pressed", code === cur ? "true" : "false");
      return it;
    });
    const v = visionOn();
    const vi = item(t("vision_item"), { side: v ? t("vision_yes") : t("vision_no"), onClick: () => pickBrowser({ vision: !v }) });
    vi.dataset.item = "vision";
    vi.setAttribute("aria-pressed", v ? "true" : "false");
    return [panelHead(t("browser_settings")), h("div", { class: "d-body" }, ...rows, h("div", { class: "d-sep" }), vi,
      h("p", { class: "pad hint muted small" }, t("browser_hint")))];
  },

  language() {
    const cur = choice();
    const rows = [["", t("lang_auto", { lang: NAMES[detect()] })], ...LANGS.map(l => [l, NAMES[l]])].map(([code, label]) => {
      const it = item(label, { side: code === cur ? "✓" : "", cls: code === cur ? "active" : "", onClick: () => pickLang(code) });
      it.dataset.lang = code || "auto";
      it.setAttribute("aria-pressed", code === cur ? "true" : "false");
      return it;
    });
    return [panelHead(t("language")), h("div", { class: "d-body" }, ...rows)];
  },
};

async function downloadCsv(btn) {
  if (btn.dataset.busy) return;
  btn.dataset.busy = "1"; btn.classList.add("busy");
  try {
    saveBlob(await api("bot/contacts.csv", { as: "blob" }), "contacts.csv");
  } catch (e) {
    toast(errorWords(e) || t("error", { detail: e.status || "" }));
  } finally { delete btn.dataset.busy; btn.classList.remove("busy"); }
}

function editChat(id) {
  const c = S.chats.get(id);
  const eng = enginesOf();
  if (!c || (c.kind === "main" && !eng)) return;
  const sub = c.kind !== "main";
  const name = h("input", { type: "text", maxlength: "80", autocomplete: "off", value: c.name || "", "aria-label": t("new_bot_name") });
  const err = h("div", { class: "footer error", hidden: true });
  const save = h("button", { class: "chip primary", type: "submit" }, t("save"));
  const arch = h("button", { class: "chip danger", type: "button" }, t("archive"));
  const cur = c.engine === "codex" ? "codex" : "chat";
  const deepOk = !!(eng && eng.codex && eng.codex.available);
  const pick = (val, label) => h("button", { class: ["chip", cur === val ? "primary" : ""], type: "button",
    "aria-pressed": cur === val ? "true" : "false", disabled: val === "codex" && !deepOk && cur !== "codex",
    dataset: { engine: val } }, label);
  const quick = pick("chat", t("engine_chat")), deep = pick("codex", t("engine_codex"));
  const why = eng && eng.codex && !deepOk && eng.codex.why ? String(eng.codex.why) : "";
  const engBox = eng ? h("div", { class: "engine-pick" },
    h("span", { class: "label" }, t("engine")),
    h("div", { class: "chips", role: "group", "aria-label": t("engine") }, quick, deep),
    h("p", { class: "hint muted small" }, why || t("engine_hint"))) : null;
  const form = h("form", { class: "chat-edit", autocomplete: "off" },
    sub ? h("label", { class: "field" }, h("span", { class: "label" }, t("new_bot_name")), name) : null,
    sub ? h("div", { class: "chips" }, save) : null,
    engBox,
    sub ? h("div", { class: "d-sep" }) : null,
    sub ? h("p", { class: "hint muted small" }, t("archive_hint")) : null,
    sub ? h("div", { class: "chips" }, arch) : null, err);
  const s = sheet(t(sub ? "chat_options" : "chat_settings", { name: c.name || "" }), form);
  let busy = false, armed = 0;
  const patch = async (body, btn) => {
    if (busy) return;
    busy = true; btn.classList.add("busy"); err.hidden = true;
    try {
      const r = await api(`bot/chats/${encodeURIComponent(id)}`, { method: "PATCH", body });
      const chat = r && r.chat && typeof r.chat === "object" ? r.chat : null;
      s.close();
      if (chat && chat.id) emit("chat-changed", chat);
    } catch (e) {
      err.textContent = errorWords(e) || t("error", { detail: e.status || "" });
      err.hidden = false;
    } finally { busy = false; btn.classList.remove("busy"); }
  };
  form.addEventListener("submit", e => {
    e.preventDefault();
    const v = name.value.trim();
    if (!v) { name.focus(); return; }
    if (v === c.name) { s.close(); return; }
    patch({ name: v }, save);
  });
  arch.addEventListener("click", () => {
    if (!armed) {
      arch.textContent = t("archive_confirm", { name: c.name || "" });
      armed = setTimeout(() => { armed = 0; if (arch.isConnected) arch.textContent = t("archive"); }, 6000);
      return;
    }
    clearTimeout(armed); armed = 0;
    patch({ status: "archived" }, arch);
  });
  for (const b of [quick, deep]) {
    b.addEventListener("click", () => { if (b.dataset.engine !== cur) patch({ engine: b.dataset.engine }, b); });
  }
}

function enginesOf() {
  const e = S.boot && S.boot.engines;
  return e && typeof e === "object" && e.codex && typeof e.codex === "object" ? e : null;
}

function planCard(p) {
  const b = S.boot || {};
  const plan = (b.plan && typeof b.plan === "object") ? b.plan : {};
  const out = [];
  const st = String(p.state || "");
  const words = { ok: "pace_ok", slowed: "pace_slowed", paused: "pace_paused", requests_out: "pace_requests_out", no_plan: "pace_no_plan" }[st];
  const week = p.week && typeof p.week === "object" ? p.week : {};
  const pct = Number.isFinite(Number(week.pct)) ? Math.max(0, Math.min(100, Math.round(Number(week.pct)))) : null;
  const req = p.requests && typeof p.requests === "object" ? p.requests : {};
  const meter = h("div", { class: ["meter", pct !== null && pct >= 85 ? "warn" : ""], role: "meter", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(pct ?? 0) }, h("span"));
  meter.firstChild.style.setProperty("--pct", `${pct ?? 0}%`);
  const card = h("div", { class: "row" },
    h("div", { class: "rt" }, t("plan_name", { plan: plan.title || plan.code || "—" })),
    words ? h("div", { class: "rs" }, t(words)) : null,
    meter,
    pct !== null ? h("div", { class: "rs" }, t("week_used", { pct })) : null,
    Number.isFinite(Number(req.quota)) && Number(req.quota) > 0 ? h("div", { class: "rs" }, t("requests_left", { left: Number(req.left ?? 0), quota: Number(req.quota) })) : null,
    req.next_at && Number(req.left ?? 1) <= 0 ? h("div", { class: "rs" }, t("next_request", { when: when(req.next_at) })) : null,
    p.resume_at ? h("div", { class: "rs" }, t("resumes", { when: when(p.resume_at) })) : null,
    typeof p.words === "string" && p.words ? h("div", { class: "rs" }, p.words) : null);
  out.push(card);
  const up = safeHref(String(b.upgrade_url || (plan.next && plan.next.url) || ""));
  if (up) {
    const btn = h("button", { class: "chip primary", type: "button" }, t("upgrade") + (plan.next && plan.next.title ? ` · ${plan.next.title}` : ""));
    btn.addEventListener("click", () => openExternal(up));
    out.push(h("div", { class: "pad" }, btn));
  }
  return out;
}

async function pickLang(code) {
  setLang(code);
  D.view = "language"; render();
  try { await api("bot/settings", { body: { lang: code } }); }
  catch (e) { console.warn("language not saved:", errorWords(e) || e.status); }
}


function gmailState() {
  const c = S.boot && S.boot.connectors && typeof S.boot.connectors === "object" ? S.boot.connectors : null;
  const g = c && c.google && typeof c.google === "object" ? c.google : null;
  return g && ["connected", "reconnect", "none"].includes(String(g.status)) ? g : null;
}

function connectHref(g) {
  const href = safeHref(String((g && g.connect_url) || ""));
  return href && href.startsWith("https:") ? href : null;
}

function setGmail(g) {
  if (!S.boot || !g || typeof g !== "object") return;
  S.boot.connectors = { ...(S.boot.connectors && typeof S.boot.connectors === "object" ? S.boot.connectors : {}), google: g };
}

const GMAIL_RECHECK_MS = 60000;
async function refreshGmail() {
  if (document.visibilityState === "hidden") return;
  if (!S.gmailAway && Date.now() - (D.gmailAt || 0) < GMAIL_RECHECK_MS) return;
  S.gmailAway = false;
  D.gmailAt = Date.now();
  try {
    const r = await api("bot/connectors?fresh=1");
    setGmail(r && r.google);
    if (D.view === "root" || D.view === "gmail") render();
  } catch (e) { console.warn("gmail status not read:", errorWords(e) || e.status); }
}
window.addEventListener("focus", refreshGmail);
document.addEventListener("visibilitychange", refreshGmail);

const EMAIL_VIAS = ["auto", "gmail_api", "smtp", "gmail"];

function emailVia() {
  const v = String((S.boot && S.boot.settings && S.boot.settings.email_via) || "auto");
  return EMAIL_VIAS.includes(v) ? v : "auto";
}

function setVia(v) {
  if (!S.boot) return;
  S.boot.settings = { ...(S.boot.settings && typeof S.boot.settings === "object" ? S.boot.settings : {}), email_via: v };
}

async function pickVia(v) {
  if (D.viaBusy || v === emailVia()) return;
  const prev = emailVia();
  D.viaBusy = true;
  setVia(v); render();
  try {
    const r = await api("bot/settings", { body: { email_via: v } });
    if (r && r.settings && typeof r.settings === "object" && S.boot) S.boot.settings = { ...(S.boot.settings || {}), ...r.settings };
  } catch (e) {
    setVia(prev);
    toast(errorWords(e) || t("error", { detail: e.status || "" }));
  } finally {
    D.viaBusy = false;
    if (D.view === "email" || D.view === "root") render();
  }
}

async function disconnectGmail(btn) {
  if (btn.dataset.busy) return;
  if (!btn.dataset.armed) {
    btn.dataset.armed = "1";
    btn.textContent = t("gmail_disconnect_confirm");
    setTimeout(() => { if (btn.isConnected && !btn.dataset.busy) { delete btn.dataset.armed; btn.textContent = t("gmail_disconnect"); } }, 6000);
    return;
  }
  btn.dataset.busy = "1"; btn.classList.add("busy");
  try {
    const r = await api("bot/connectors/google/disconnect", { body: {} });
    setGmail(r && r.google);
    toast(r && r.said ? String(r.said) : t("gmail_disconnected"));
    render();
  } catch (e) {
    if (e && e.body && e.body.google) setGmail(e.body.google);
    toast(errorWords(e) || t("error", { detail: e.status || "" }));
  } finally { delete btn.dataset.busy; btn.classList.remove("busy"); }
}

async function toggleNotifications(el) {
  const ps = push.state();
  try {
    if (ps === "on" || ps === "native") {
      await push.disable();
      toast(t("off"));
    } else {
      const r = await push.enable();
      if (r === "denied") toast(t("notif_denied"));
      else if (r === "unsupported") toast(t("notif_unsupported"));
      else if (r === "ios") toast(t("ios_hint"), 8000);
      else toast(t("notif_on"));
    }
  } catch (e) {
    toast(t("notif_failed", { detail: errorWords(e) }));
  }
  if (!el || el.isConnected) render();
}

export function logoutUrl() {
  const b = S.boot || {};
  const own = safeHref(String(b.logout_url || ""));
  if (own) return own;
  const host = location.hostname;
  if (host === "localhost" || host === "127.0.0.1" || host === "[::1]" || host.endsWith(".localhost")) return null;
  if (location.pathname.startsWith("/chat/")) return new URL("/app/bot/logout", location.origin).href;
  return new URL("/app/logout?next=builder", location.origin).href;
}

async function signOut(href) {
  try { await push.signOut(); } catch (e) { console.warn("push sign-out", e); }
  try {
    const drop = [];
    for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); if (k && k.startsWith("hcb.bot.")) drop.push(k); }
    for (const k of drop) localStorage.removeItem(k);
  } catch {  }
  emit("signout");
  location.assign(href);
}

const BOT_ENGINES = ["auto", "shell", "chrome", "chromium", "cdp"];

function botSettings() { return S.boot && S.boot.settings && typeof S.boot.settings === "object" ? S.boot.settings : {}; }

function engineNow() {
  const v = String(botSettings().browser_engine || "auto");
  return BOT_ENGINES.includes(v) ? v : "auto";
}

function visionOn() { return botSettings().vision !== false; }

async function pickBrowser(change) {
  if (D.browserBusy || !S.boot) return;
  const prev = { ...botSettings() };
  D.browserBusy = true;
  S.boot.settings = { ...prev, ...change }; render();
  try {
    const r = await api("bot/settings", { body: change });
    if (r && r.settings && typeof r.settings === "object") S.boot.settings = { ...(S.boot.settings || {}), ...r.settings };
  } catch (e) {
    S.boot.settings = prev;
    toast(errorWords(e) || t("error", { detail: e.status || "" }));
  } finally {
    D.browserBusy = false;
    if (D.view === "browser" || D.view === "root") render();
  }
}
