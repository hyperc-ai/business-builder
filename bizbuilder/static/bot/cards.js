
import { S, api, h, linkify, safeHref, openExternal, errorWords, when, hostOf } from "./util.js";
import { t } from "./i18n.js";

const DONE_STATES = ["done", "answered", "closed", "saved", "sent", "skipped", "cancelled", "expired"];

function stateOf(c) {
  const st = String(c.state || c.status || "");
  if (st === "superseded" || c.superseded) return "superseded";
  if (c.done === true || DONE_STATES.includes(st)) return "done";
  return "";
}

const str = v => (v === null || v === undefined ? "" : String(v));
const PREVIEW_FOLD_CHARS = 600, PREVIEW_FOLD_LINES = 14;
const obj = v => (v && typeof v === "object" && !Array.isArray(v) ? v : {});

export function renderCard(m, ctx) {
  const c = m.card && typeof m.card === "object" ? m.card : { type: "info", body: m.text || "" };
  const type = String(c.type || "info");
  const st = stateOf(c);
  const el = h("div", { class: ["card", "card-" + type.replace(/[^a-z_-]/gi, ""), st], dataset: { type } });
  const ref = obj(c.ref);
  const source = str(c.source) || (ref.business ? `${t("source_builder")} · ${str(ref.business)}` : (ref.business_id ? t("source_builder") : ""));
  if (source) el.appendChild(h("div", { class: "source" }, source));
  if (c.title) el.appendChild(h("div", { class: "title" }, str(c.title)));
  if (c.body && type !== "approval") el.appendChild(h("div", { class: "body" }, linkify(str(c.body))));
  (RENDER[type] || RENDER.info)(el, c, m, ctx, st, ref);
  const said = str(c.said || c.footer);
  el.appendChild(h("div", { class: "footer", hidden: !said }, said));
  return el;
}

function footer(el) { return el.querySelector(":scope > .footer"); }
function say(el, text, kind) {
  const f = footer(el);
  if (!f) return;
  f.textContent = str(text);
  f.className = "footer" + (kind ? " " + kind : "");
  f.hidden = !text;
}

async function act(el, m, ctx, body, btn) {
  if (el.dataset.busy) return null;
  el.dataset.busy = "1";
  if (btn) btn.classList.add("busy");
  say(el, t("working"));
  try {
    const r = await ctx.post(m, body);
    if (el.isConnected) say(el, r && r.said ? r.said : "", r && r.said ? "ok" : "");
    return r;
  } catch (e) {
    const b = e && e.body ? e.body : {};
    const words = errorWords(e) || t("error", { detail: (e && e.status) || "" });
    const fresh = b.message && typeof b.message === "object" && b.message.id ? b.message : null;
    if (fresh) {
      if (fresh.card && typeof fresh.card === "object") fresh.card = { ...fresh.card, said: words };
      ctx.redraw(fresh);
    } else if (el.isConnected) say(el, words, "error");
    if (b.card && typeof b.card === "object" && b.card.id) ctx.redraw(b.card);
    return Promise.reject(e);
  } finally {
    delete el.dataset.busy;
    if (btn) btn.classList.remove("busy");
  }
}
const quiet = p => (p && p.catch ? p.catch(() => null) : p);

function chip(label, onClick, cls) {
  const b = h("button", { class: ["chip", cls], type: "button" }, label);
  b.addEventListener("click", e => { e.preventDefault(); onClick(b); });
  return b;
}

function options(c) {
  const out = [];
  (Array.isArray(c.options) ? c.options : []).forEach((o, i) => {
    if (o && typeof o === "object") out.push({ id: o.id ?? i, label: str(o.label ?? o.value ?? o.id ?? "") });
    else if (o !== null && o !== undefined) out.push({ id: i, label: str(o) });
  });
  return out.filter(o => o.label);
}

function optionChips(el, c, m, ctx) {
  const opts = options(c);
  if (!opts.length) return;
  el.appendChild(h("div", { class: "chips" }, opts.map((o, i) =>
    chip(o.label, b => quiet(act(el, m, ctx, { action: "option", option: o.id }, b)), c.step === "confirm" && i === 0 ? "primary" : ""))));
}

function input(attrs) {
  return h("input", { autocomplete: "off", autocapitalize: "off", autocorrect: "off", spellcheck: "false", ...attrs });
}
function field(label, ctl) { return h("label", { class: "field" }, h("span", { class: "label" }, label), ctl); }

function growing(el) {
  const fit = () => { el.style.height = "auto"; el.style.height = Math.min(el.scrollHeight, 132) + "px"; };
  el.addEventListener("input", fit);
  return el;
}

function doneLine(el, st, text) {
  el.appendChild(h("div", { class: st === "superseded" ? "hint" : "answer" }, st === "superseded" ? t("superseded") : (text || t("done"))));
}

const RENDER = {
  question(el, c, m, ctx, st) {
    if (st) { doneLine(el, st, c.answer ? t("answered", { answer: str(c.answer) }) : ""); return; }
    if (c.hint) el.appendChild(h("div", { class: "hint" }, str(c.hint)));
    else if (c.member_only) el.appendChild(h("div", { class: "hint" }, t("member_only")));
    if (c.step === "confirm" && c.answer) el.appendChild(h("div", { class: "answer" }, t("answered", { answer: str(c.answer) })));
    const link = c.button && c.step !== "confirm" ? safeHref(str(c.url || c.href || "")) : "";
    if (link) el.appendChild(h("div", { class: "chips" }, chip(str(c.button), () => openExternal(link), "primary")));
    optionChips(el, c, m, ctx);
    if (c.reply && c.step !== "confirm") {
      const box = growing(h("textarea", { rows: "1", maxlength: "4000", placeholder: t("reply_placeholder"), "aria-label": t("reply_placeholder"), autocomplete: "off" }));
      const go = b => {
        const text = box.value.trim();
        if (!text) return;
        act(el, m, ctx, { action: "reply", text }, b).then(() => { box.value = ""; }, e => {
          const code = (e && e.body && e.body.code) || (e && e.detail && e.detail.code);
          if (code === "secret") { box.value = ""; if (el.isConnected) say(el, errorWords(e) || t("secret_refused"), "error"); }
        });
      };
      const btn = chip(t("reply"), go, "primary");
      box.addEventListener("keydown", e => {
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !matchMedia("(pointer: coarse)").matches) { e.preventDefault(); go(btn); }
      });
      el.appendChild(h("div", { class: "reply-row" }, box, btn));
    }
  },

  credential(el, c, m, ctx, st, ref) {
    const list = Array.isArray(c.fields) ? c.fields.map(String) : null;
    const f = list ? {} : obj(c.fields);
    const url = str(f.url || ref.url || c.url || "");
    const site = str(c.domain || f.domain || ref.domain || ref.site || hostOf(url));
    if (st) { doneLine(el, st, str(c.footer) ? "" : t("cred_saved")); return; }
    if (c.hint) el.appendChild(h("div", { class: "hint" }, str(c.hint)));
    if (site) el.appendChild(h("div", { class: "site-line" }, t("cred_site", { site })));
    const kind = str(f.kind || ref.kind || "login");
    if (kind === "mailbox" || kind === "signin" || kind === "phone") { if (c.body) el.appendChild(h("div", { class: "hint" }, str(c.body))); return; }
    const bb = ref.task_id !== undefined && ref.task_id !== null && ref.task_id !== "" && !!ref.vault_name;
    const wantsUrl = !url && !bb && (ref.origin === "paste" || (list ? list.includes("url") : false));
    const user = kind === "api_key" || kind === "code" || kind === "totp" ? null
      : input({ type: "text", name: "hcb-bot-user", value: str(f.username || ""), inputmode: "email" });
    const pass = input({ type: "password", name: "hcb-bot-secret" });
    const totpOn = list ? list.includes("totp") : f.totp !== false && c.totp !== false && kind === "login";
    const totp = totpOn ? input({ type: "text", name: "hcb-bot-totp" }) : null;
    const notes = list && list.includes("notes") ? input({ type: "text", name: "hcb-bot-notes" }) : null;
    const urlIn = wantsUrl ? input({ type: "url", name: "hcb-bot-url", inputmode: "url", placeholder: "https://" }) : null;
    const form = h("form", { class: "cred-form", autocomplete: "off" },
      urlIn ? field(t("cred_url"), urlIn) : null,
      user ? field(t("cred_username"), user) : null,
      field(kind === "api_key" ? t("cred_key") : t("cred_password"), pass),
      totp ? field(t("cred_totp"), totp) : null,
      notes ? field(t("cred_notes"), notes) : null,
      h("div", { class: "hint" }, t("cred_note")));
    const clear = () => { for (const x of [pass, totp, user, notes, urlIn]) if (x) x.value = ""; };
    const save = async btn => {
      if (el.dataset.busy) return;
      if (!pass.value) { say(el, t("cred_missing"), "error"); return; }
      const prefill = str(f.username || "");
      let body = { message_id: m.id, username: user ? user.value.trim() : "", secret: pass.value };
      if (totp && totp.value.trim()) body.totp = totp.value.trim();
      if (notes && notes.value.trim()) body.notes = notes.value.trim();
      if (urlIn && urlIn.value.trim()) body.url = urlIn.value.trim();
      clear();
      el.dataset.busy = "1"; btn.classList.add("busy"); say(el, t("working"));
      const p = api("bot/vault", { body });
      body = null;
      try {
        const r = await p;
        if (r && r.message && typeof r.message === "object" && r.message.id) ctx.redraw(r.message);
        else if (el.isConnected) {
          el.classList.add("done");
          form.remove(); btn.remove();
          say(el, (r && r.said) || t("cred_saved"), "ok");
        }
      } catch (e) {
        if (user) user.value = prefill;
        say(el, errorWords(e) || t("error", { detail: e.status }), "error");
      } finally {
        delete el.dataset.busy; btn.classList.remove("busy");
      }
    };
    const btn = chip(t("cred_save"), b => save(b), "primary");
    form.addEventListener("submit", e => { e.preventDefault(); save(btn); });
    el.appendChild(form);
    el.appendChild(h("div", { class: "chips" }, btn));
  },

  login(el, c, m, ctx, st, ref) {
    const url = str(ref.url || c.url || "");
    const host = str(ref.host || hostOf(url));
    if (st) { doneLine(el, st); return; }
    if (c.hint) el.appendChild(h("div", { class: "hint" }, str(c.hint)));
    if (host) el.appendChild(h("div", { class: "site-line" }, host));
    const bid = str(ref.browser || "bot");
    const task = ref.task_id ?? ref.task ?? null;
    const go = async b => {
      let to = url;
      if (bid !== "bot") {
        let r;
        try { r = await act(el, m, ctx, { action: "open" }, b); } catch { return; }
        const fresh = r && r.message && typeof r.message === "object" && r.message.card ? r.message.card : null;
        if (!r || r.ok === false || (fresh && stateOf(fresh))) {
          if (r && r.ok === false && el.isConnected) say(el, str(r.said) || t("error", { detail: "" }), "error");
          return;
        }
        if (typeof r.url === "string" && safeHref(r.url)) to = r.url;
      }
      ctx.openBrowser({ mid: m.id, bid, task, url: to });
    };
    el.appendChild(h("div", { class: "chips" }, chip(str(c.button) || t("open_browser"), go, "primary")));
  },

  approval(el, c, m, ctx, st, ref) {
    const draft = obj(ref.draft || c.draft);
    const hasDraft = ["to", "cc", "subject", "body"].some(k => draft[k] !== undefined && draft[k] !== null && draft[k] !== "");
    if (c.sender) el.appendChild(h("div", { class: "hint sender" }, str(c.sender)));
    const text = hasDraft
      ? `${t("to")}: ${str(draft.to)}${draft.cc ? `\n${t("cc")}: ${str(draft.cc)}` : ""}\n${t("subject")}: ${str(draft.subject)}\n\n${str(draft.body)}`
      : str(c.body);
    if (text) {
      const pv = h("div", { class: "preview" }, linkify(text));
      el.appendChild(pv);
      const lines = text.split("\n").length;
      if (text.length > PREVIEW_FOLD_CHARS || lines > PREVIEW_FOLD_LINES) {
        pv.classList.add("folded");
        const tog = h("button", { class: "chip small preview-toggle", type: "button", "aria-expanded": "false" }, t("show_all"));
        tog.addEventListener("click", e => {
          e.preventDefault();
          const open = pv.classList.toggle("folded") === false;
          tog.textContent = open ? t("show_less") : t("show_all");
          tog.setAttribute("aria-expanded", open ? "true" : "false");
        });
        el.appendChild(h("div", { class: "chips preview-more" }, tog));
      }
    }
    if (st) { doneLine(el, st); return; }
    let ids = options(c).map(o => ({ id: String(o.id), label: o.label }));
    if (!ids.length || ids.every(o => /^\d+$/.test(o.id))) {
      const raw = Array.isArray(c.options) && c.options.length && c.options.every(o => typeof o === "string") ? c.options : ["send", "edit", "skip"];
      ids = raw.map(x => ({ id: String(x), label: "" }));
    }
    const label = o => (o.label && o.label !== o.id ? o.label : (t("approve_" + o.id) !== "approve_" + o.id ? t("approve_" + o.id) : o.id));
    const row = h("div", { class: "chips" });
    for (const o of ids) {
      row.appendChild(chip(label(o), b => {
        const p = act(el, m, ctx, { action: o.id, option: o.id }, b);
        if (o.id === "edit") quiet(p).then(r => { if (r) { const inp = document.getElementById("input"); if (inp) inp.focus(); } });
        else quiet(p);
      }, o.id === "send" ? "primary" : ""));
    }
    el.appendChild(row);
  },

  upgrade(el, c, m, ctx, st, ref) {
    const plan = c.plan && typeof c.plan === "object" ? [str(c.plan.title), str(c.plan.price)].filter(Boolean).join(" · ") : str(c.plan);
    if (plan) el.appendChild(h("div", { class: "hint" }, plan));
    if (st === "superseded") { doneLine(el, st); return; }
    const href = safeHref(str(c.url || ref.url || (S.boot && S.boot.upgrade_url) || ""));
    const lab = str(c.button) || (options(c)[0] || {}).label || t("upgrade");
    if (href) el.appendChild(h("div", { class: "chips" }, chip(lab, () => openExternal(href), "primary")));
  },

  connect(el, c, m, ctx, st, ref) {
    if (st) { doneLine(el, st); return; }
    const href = safeHref(str(c.url || ref.url || ""));
    if (href && href.startsWith("https:")) el.appendChild(h("div", { class: "chips" }, chip(str(c.button) || t("connect_open"), () => { S.gmailAway = true; openExternal(href); }, "primary")));
  },

  info(el, c, m, ctx, st) {
    if (st) { doneLine(el, st, str(c.answer)); return; }
    if (c.hint) el.appendChild(h("div", { class: "hint" }, str(c.hint)));
    optionChips(el, c, m, ctx);
  },

  portfolio(el, c, m, ctx, st, ref) {
    if (c.hint) el.appendChild(h("div", { class: "hint" }, str(c.hint)));
    const exp = c.expiry || ref.expiry || c.expires_at || ref.until;
    if (exp) el.appendChild(h("div", { class: "hint" }, typeof exp === "number" ? t("expires", { when: when(exp) }) : str(exp)));
    if (st) { doneLine(el, st); return; }
    const href = safeHref(str(c.url || ref.url || ref.href || ""));
    const lab = (options(c)[0] || {}).label || t("open_portfolio");
    if (href) el.appendChild(h("div", { class: "chips" }, chip(lab, () => openExternal(href), "primary")));
  },
};
