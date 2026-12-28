import { $, api, h, md, toast, sw, when, liveAgo, onBus, setText, debounce, STATUS_TEXT, PAGE, stale, calm, modal, busy, busyButton, confirmAction } from "./core.js";
import { G } from "./app.js";

const EMAIL = "support@hyperc.com";
const CATS = {
  problem: ["Report a problem", "Something is broken or behaves wrongly"],
  question: ["Ask for help", "How do I…? Something is unclear"],
  feature: ["Suggest a feature", "An idea that would make Business Builder better"],
  billing: ["Billing question", "Credits, your plan, a charge"],
  feedback: ["General feedback", "Tell HyperC what you think"],
  upgrade: ["Upgrade request", "More markets in parallel on a bigger machine"],
};
const SHORT = { problem: "Problem", question: "Question", feature: "Feature idea", billing: "Billing", feedback: "Feedback", upgrade: "Upgrade" };
const SEVS = { low: "Low — whenever you can", normal: "Normal", high: "High — it blocks my work", urgent: "Urgent — money or a live trade at stake" };
const STATUS = {
  open: ["Open", "HyperC has your ticket and will answer here and by email"],
  waiting_on_member: ["Needs your answer", "HyperC asked you something — reply below"],
  answered: ["Answered", "HyperC answered — reply if you need more, or close the ticket"],
  closed: ["Closed", "Done — reply or reopen it if the problem comes back"],
};
const PLACEHOLDER = {
  problem: "What did you try, what did you expect, and what happened instead — since when? Steps to reproduce help a lot.",
  question: "What are you trying to do, and where are you stuck?",
  feature: "What should Business Builder do, and what would it change for you?",
  billing: "What is it about — a charge, your credits, your plan?",
  feedback: "Anything you would like HyperC to know.",
  upgrade: "Optional: how many markets you want to run at once, and anything else HyperC should know.",
};
const EMAIL_RE = /^[^@\s<>"'(),;:]+@[^@\s<>"'(),;:]+\.[^@\s<>"'(),;:]+$/;
const LAST_BIZ = "hcb.support.lastBusiness";

const S = { main: null, data: null, open: null, filter: "all", form: null, banners: null, listBox: null, threadBox: null, grid: null,
  imp: null, impBox: null, chooser: null, more: null, formBox: null };

let unread = 0, unreadTip = "", inited = false;

function decorateNav() {
  const a = document.querySelector('#mainnav a[href="#/support"]');
  if (!a) return;
  let b = a.querySelector(":scope > .supcount");
  if (!unread) { if (b) b.remove(); return; }
  if (!b) { b = h("span", { class: "count supcount" }); a.appendChild(b); }
  b.textContent = unread;
  b.title = unreadTip || `${unread} ticket${unread === 1 ? "" : "s"} with a new reply from HyperC`;
}

async function refreshUnread() {
  try { const r = await api("support/unread"); unread = r.total ?? r.count ?? 0; unreadTip = r.tip || ""; } catch { return; }
  decorateNav();
}
const refreshUnreadSoon = debounce(refreshUnread, 800);
const reloadListSoon = debounce(() => { if (onPage()) { reloadList(); reloadImprovements(); } }, 1200);

function rememberBusiness() {
  const m = location.hash.match(/^#\/b\/([^/?]+)/);
  if (m) try { localStorage.setItem(LAST_BIZ, m[1]); } catch {  }
}

export function initSupport() {
  if (inited) return;
  inited = true;
  const nav = $("#mainnav");
  if (nav) new MutationObserver(decorateNav).observe(nav, { childList: true });
  onBus("state", ev => { if (ev.text === "support") { refreshUnreadSoon(); reloadListSoon(); } });
  window.addEventListener("hashchange", rememberBusiness);
  rememberBusiness();
  setInterval(refreshUnread, 60000);
  refreshUnread();
}
initSupport();

const onPage = () => S.main && S.main.isConnected && location.hash.startsWith("#/support");
const motion = () => (calm() ? "auto" : "smooth");

function setHash(qs) {
  if (onPage()) history.replaceState(null, "", "#/support" + (qs ? "?" + qs : ""));
}

function statusChip(st) {
  const [label, tip] = STATUS[st] || [st, ""];
  return h("span", { class: `sup-st st-${st}`, title: tip }, label);
}

function mailto(subject, body) {
  const b = body.length > 1600 ? body.slice(0, 1600) + "\n…" : body;
  return `mailto:${EMAIL}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(b)}`;
}

function mailButton(label = `Email ${EMAIL}`, subject = "Business Builder support", body = "", primary = false) {
  return h("a", { class: "btn sm" + (primary ? " primary" : " ghost"), href: mailto(subject, body), target: "_blank", rel: "noopener",
    tip: "Write to HyperC support with your own mail program instead (it opens a new message)" }, label);
}

function lastBusiness() {
  let id = "";
  try { id = localStorage.getItem(LAST_BIZ) || ""; } catch {  }
  const bs = G.businesses || [];
  if (bs.some(b => b.id === id)) return id;
  return bs.length ? [...bs].sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0))[0].id : "";
}

const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

function diagLines(d) {
  if (!d || typeof d !== "object") return [];
  const out = [];
  if (d.app) out.push(`App ${d.app.version} · ${d.app.edition} edition` + (d.capabilities ? ` · robots on ${d.capabilities.llm_provider === "byok" ? "your own DeepSeek key" : "HyperC"}` : ""));
  if (d.settings && typeof d.settings === "object") out.push(`Your settings (models, limits, switches — ${Object.keys(d.settings).length} values, no keys)`);
  const b = d.business;
  if (b && typeof b === "object") {
    out.push(`Business “${b.name}” (${b.market_id}) — stage ${b.stage}, ${STATUS_TEXT[b.status] || b.status}${b.status_reason ? ": " + b.status_reason : ""}`);
    const f = b.latest_fit;
    out.push(`Its last ${plural((b.runs || []).length, "robot run")}, ${plural((b.open_questions || []).length, "open question")}, latest fit: ${f ? f.status + (f.error_code ? ` (${f.error_code})` : "") : "none"}`);
  } else if (d.app) out.push("No business selected");
  if (Array.isArray(d.errors)) out.push(`${plural(d.errors.length, "recent error message")} (shortened)`);
  if (d.resources) out.push((d.resources.machine || {}).disk_source === "container" ? "This workspace's CPU, memory and its own storage" : "This machine's CPU, memory and disk");
  const known = new Set(["generated_at", "app", "capabilities", "settings", "business", "errors", "resources"]);
  const other = Object.keys(d).filter(k => !known.has(k));
  if (other.length) out.push(`Also: ${other.join(", ")}`);
  return out;
}

export async function renderSupport(main, params) {
  const nav = PAGE.nav;
  Object.assign(S, { main, open: null, form: null, data: null, imp: null });
  main.appendChild(h("div", { class: "pagehead sup-head" },
    h("div", { class: "grow" }, h("h1", null, "Support"),
      h("p", { class: "sub" }, "Report a problem, ask for help or suggest a feature. The HyperC team answers here — you also get the answer by email.")),
    h("div", { class: "row" }, mailButton())));
  const banners = S.banners = h("div");
  const chooser = S.chooser = h("div", { class: "sup-choose" });
  const formBox = S.formBox = h("div");
  S.impBox = h("div", { class: "card imp-list", hidden: true });
  S.grid = h("div", { class: "sup-grid" }, S.listBox = h("div", { class: "card sup-list" }), S.threadBox = h("div", { class: "sup-thread" }));
  main.append(banners, chooser, formBox, S.impBox, S.grid);
  S.listBox.appendChild(h("p", { class: "muted small" }, "Loading your tickets…"));
  const impLoad = api("improvements?ui=1").catch(() => null);

  for (const cat of ["problem", "question", "feature"]) {
    chooser.appendChild(h("button", { class: `sup-door sup-${cat}`, tip: `${CATS[cat][1]} — opens the form below`,
      onclick: () => openForm(formBox, cat) },
      h("span", { class: "ic", "aria-hidden": "true" }, cat === "problem" ? "!" : cat === "question" ? "?" : "+"),
      h("span", { class: "tx" }, h("b", null, CATS[cat][0]), h("span", { class: "small dim" }, CATS[cat][1]))));
  }
  chooser.appendChild(S.more = h("div", { class: "sup-more small" }, h("span", { class: "muted" }, "Also: "),
    ...["billing", "feedback", "upgrade"].map(cat => h("button", { class: "btn ghost sm", tip: `${CATS[cat][1]} — opens the form below`, onclick: () => openForm(formBox, cat) }, CATS[cat][0]))));

  let data;
  try { data = await api("support/tickets"); }
  catch (e) { data = { tickets: [], mode: "account", hub_error: e.message }; }
  if (stale(nav)) return;
  S.data = data;
  drawBanners(banners);
  drawList();
  if (params.get("ticket")) openTicket(params.get("ticket"));
  else S.threadBox.appendChild(S.data.tickets.length ? pickHint() : introCard());
  S.imp = await impLoad;
  if (stale(nav)) return;
  drawImpDoor();
  drawImprovements();
  const want = params.get("new");
  if (want === "improvement" && S.imp) openImprovementForm(formBox, params.get("business"));
  else if (want && CATS[want]) openForm(formBox, want, params.get("business"));
  refreshUnread();
}

const pickHint = () => h("div", { class: "empty sup-pick" }, "Pick a ticket to read the thread and reply.");

function drawBanners(box) {
  box.innerHTML = "";
  const d = S.data;
  if (d.hub_error) box.appendChild(h("div", { class: "banner warn" }, h("div", { class: "grow" },
    h("b", null, "HyperC support can't be reached right now. "),
    `Your tickets are shown as last seen here, and new ones cannot be sent (${d.hub_error}). Email ${EMAIL} instead — we read it all.`),
    mailButton("Email support", "Business Builder support", "", true)));
  if (d.mode === "email") box.appendChild(h("div", { class: "banner info" }, h("div", null,
    h("b", null, d.free_key ? "Your free key has no HyperC account yet. " : "No P34 account on this install. "),
    "HyperC answers you by email: the form asks for your address. Your tickets are remembered on this machine so you can follow the replies here.")));
}

function introCard() {
  return h("div", { class: "card sup-intro" }, h("h3", null, "How support works"),
    h("ol", { class: "small dim" },
      h("li", null, "Pick what it is above and describe it. For problems, leave “Include diagnostics” on — it shows HyperC what your robots and this app were doing, without any of your keys or data."),
      h("li", null, "HyperC support gets it by email at once and answers here; you get the answer by email too."),
      h("li", null, "A new reply shows as a dot next to Support in the top menu and in your notifications.")));
}

function openForm(box, cat, businessId) {
  const d = S.data || {};
  box.innerHTML = "";
  const F = S.form = { cat, diag: null, diagOn: cat === "problem" };
  const bs = G.businesses || [];
  const startBiz = businessId && bs.some(b => b.id === businessId) ? businessId : lastBusiness();
  const title = h("h3", { class: "grow", style: { margin: 0 } }, CATS[cat][0]);
  const catSel = h("select", { tip: "What kind of request this is (it decides who at HyperC looks at it first)",
    onchange: () => { F.cat = catSel.value; setText(title, CATS[F.cat][0]); desc.placeholder = PLACEHOLDER[F.cat]; } },
    Object.entries(CATS).map(([k, [l]]) => h("option", { value: k, selected: k === cat || null }, l)));
  const sevSel = h("select", { tip: "How much this hurts — HyperC answers urgent ones first" },
    Object.entries(SEVS).map(([k, l]) => h("option", { value: k, selected: k === "normal" || null }, l)));
  const bizSel = h("select", { tip: "The business this is about — its state goes into the diagnostics",
    onchange: () => loadDiag() },
    h("option", { value: "" }, "— not about one business —"),
    bs.map(b => h("option", { value: b.id, selected: b.id === startBiz || null }, `${b.name} · ${b.market_name || b.market_id}`)));
  const subj = h("input", { type: "text", maxlength: 160, placeholder: "One line: what is it about?",
    value: cat === "upgrade" ? ((G.boot && G.boot.upgrade) || {}).subject || "" : "" });
  const count = h("span", { class: "tiny muted" }, "0/160");
  const upd = () => { count.textContent = `${subj.value.length}/160`; };
  subj.addEventListener("input", upd); upd();
  const desc = h("textarea", { rows: 7, maxlength: 20000, placeholder: PLACEHOLDER[cat] });
  const email = h("input", { type: "text", inputmode: "email", class: "sup-email", placeholder: "you@example.com", value: (d.contact || {}).email || "", autocomplete: "email" });
  const name = h("input", { type: "text", maxlength: 120, placeholder: "optional", value: (d.contact || {}).name || "", autocomplete: "name" });
  const preview = h("div", { class: "sup-diagbody" });
  const diagBox = h("details", { class: "sup-diag" }, h("summary", { tip: "See exactly what is attached before you send it" }, "Preview what is sent"), preview);
  const diagSw = sw("Include diagnostics", F.diagOn, v => { F.diagOn = v; diagBox.hidden = !v; if (v && !F.diag) loadDiag(); },
    "Attach this app's state and the selected business's robot runs, fit and recent errors — never keys, tokens, vault entries, files or data tables");
  diagBox.hidden = !F.diagOn;
  const fail = h("div");
  const send = h("button", { class: "btn primary", tip: "Send this to HyperC support — they are notified by email at once", onclick: () => submit() }, "Send to HyperC");

  async function loadDiag() {
    if (!F.diagOn) { F.diag = null; return; }
    preview.innerHTML = "";
    preview.appendChild(h("p", { class: "muted small" }, "Collecting…"));
    const bid = bizSel.value;
    try {
      const dg = await api("support/diagnostics" + (bid ? "?business_id=" + encodeURIComponent(bid) : ""));
      if (bizSel.value !== bid) return;
      F.diag = dg;
      preview.innerHTML = "";
      preview.append(h("ul", { class: "small" }, diagLines(dg).map(l => h("li", null, l))),
        h("pre", { class: "sup-json" }, JSON.stringify(dg, null, 2)));
    } catch (e) { F.diag = null; preview.innerHTML = ""; preview.appendChild(h("p", { class: "small neg" }, `Could not collect diagnostics: ${e.message}`)); }
  }

  async function submit() {
    fail.innerHTML = "";
    const body = { category: F.cat, severity: sevSel.value, subject: subj.value.trim(), body: desc.value.trim(), business_id: bizSel.value || null };
    if (!body.subject) { toast("Add a subject — one line saying what it is about.", "error"); subj.focus(); return; }
    if (!body.body && F.cat !== "upgrade") { toast("Describe it in a few words so HyperC can help.", "error"); desc.focus(); return; }
    if (d.mode === "email") {
      if (!EMAIL_RE.test(email.value.trim())) { toast("Add a valid email address — HyperC answers you there.", "error"); email.focus(); return; }
      body.email = email.value.trim(); body.name = name.value.trim();
    }
    if (F.diagOn) { if (F.diag) body.diagnostics = F.diag; else body.include_diagnostics = true; }
    send.disabled = true; setText(send, "Sending…");
    try {
      const r = await api("support/tickets", { body });
      toast("Sent — HyperC support has your ticket and was notified by email.", "success", 7000);
      box.innerHTML = ""; S.form = null;
      await reloadList();
      openTicket(r.id);
    } catch (e) {
      if (e.status >= 500) {
        const text = `${body.body}\n\n---\nCategory: ${F.cat} · severity ${body.severity}` + (body.business_id ? ` · business ${bizSel.selectedOptions[0].textContent}` : "")
          + (F.diag ? `\n${diagLines(F.diag).join("\n")}` : "");
        fail.appendChild(h("div", { class: "banner error" }, h("div", { class: "grow" }, h("b", null, "Not sent. "), e.message),
          mailButton("Send it by email instead", `[Business Builder] ${body.subject}`, text, true)));
      } else toast(e.message, "error", 8000);
    } finally { send.disabled = false; setText(send, "Send to HyperC"); }
  }

  const fields = [
    h("div", { class: "grid g3" },
      h("div", { class: "field" }, h("label", null, "What is it"), catSel),
      h("div", { class: "field" }, h("label", null, "How urgent"), sevSel),
      h("div", { class: "field" }, h("label", null, "Business"), bizSel)),
    h("div", { class: "field" }, h("label", { class: "row spread" }, h("span", null, "Subject"), count), subj),
    h("div", { class: "field" }, h("label", null, "Description"), desc),
    d.mode === "email" ? h("div", { class: "grid g2" },
      h("div", { class: "field" }, h("label", null, "Your email (HyperC answers here)"), email),
      h("div", { class: "field" }, h("label", null, "Your name"), name)) : null,
    h("div", { class: "sup-diagrow" }, diagSw,
      h("div", { class: "hint" }, "Never sent: your keys, tokens, vault entries, files, data tables or workspace link.")),
    diagBox, fail,
    h("div", { class: "mfoot" },
      h("button", { class: "btn ghost", tip: "Close the form; nothing is sent", onclick: () => { box.innerHTML = ""; S.form = null; setHash(S.open ? "ticket=" + S.open : ""); } }, "Cancel"),
      send)];
  box.appendChild(h("div", { class: "card sup-form" },
    h("div", { class: "row", style: { marginBottom: ".7rem" } }, title,
      h("button", { class: "btn ghost sm", tip: "Close the form; nothing is sent", onclick: () => { box.innerHTML = ""; S.form = null; setHash(S.open ? "ticket=" + S.open : ""); } }, "×")),
    ...fields));
  setHash(`new=${cat}` + (bizSel.value ? `&business=${encodeURIComponent(bizSel.value)}` : ""));
  if (F.diagOn) loadDiag();
  box.scrollIntoView({ block: "start", behavior: motion() });
  setTimeout(() => (cat === "upgrade" ? desc : subj).focus({ preventScroll: true }), 50);
}

async function reloadList() {
  try { S.data = { ...S.data, ...(await api("support/tickets")) }; } catch { return; }
  if (S.banners) drawBanners(S.banners);
  drawList();
  const row = S.open && S.data.tickets.find(t => t.id === S.open);
  const draft = S.threadBox && S.threadBox.querySelector(".sup-reply textarea");
  if (row && row.member_unread > 0 && !(draft && draft.value.trim())) openTicket(S.open);
}

const FILTERS = {
  all: ["All", "Every ticket you sent", () => true],
  unread: ["New reply", "Tickets with a HyperC reply you have not read", t => t.member_unread > 0],
  active: ["Open", "Tickets HyperC or you still work on", t => t.status !== "closed"],
  closed: ["Closed", "Finished tickets", t => t.status === "closed"],
};

function drawList() {
  const box = S.listBox;
  if (!box) return;
  box.innerHTML = "";
  const all = (S.data && S.data.tickets) || [];
  box.appendChild(h("div", { class: "row spread", style: { marginBottom: ".5rem" } }, h("h3", { style: { margin: 0 } }, "Your tickets"),
    h("div", { class: "row sup-filters" }, Object.entries(FILTERS).map(([k, [label, tip, fn]]) => {
      const n = all.filter(fn).length;
      return h("button", { class: "chip" + (S.filter === k ? " on" : ""), tip, onclick: () => { S.filter = k; drawList(); } }, label, k !== "all" && n ? h("b", null, ` ${n}`) : null);
    }))));
  if (!all.length) {
    box.appendChild(h("p", { class: "muted small" }, "No tickets yet. What you send shows up here with HyperC's replies."));
    return;
  }
  const shown = all.filter(FILTERS[S.filter][2]);
  if (!shown.length) box.appendChild(h("p", { class: "muted small" }, "Nothing here."));
  for (const t of shown) {
    const who = t.last_author === "staff" ? "HyperC: " : t.last_author === "member" ? "You: " : "";
    box.appendChild(h("a", { class: "sup-item" + (t.member_unread ? " unread" : "") + (S.open === t.id ? " on" : ""), href: `#/support?ticket=${t.id}`,
      title: t.member_unread ? "HyperC replied — open the ticket to read it" : "Open this ticket",
      onclick: e => { e.preventDefault(); openTicket(t.id); } },
      h("div", { class: "top" }, t.member_unread ? h("span", { class: "sup-dot", title: "New reply from HyperC" }) : null,
        h("span", { class: "sj" }, t.subject || t.id), statusChip(t.status)),
      h("div", { class: "tiny muted" }, `${t.kind_label || SHORT[t.category] || t.category} · ${t.id} · updated `, liveAgo(t.updated_at, { fine: false })),
      t.preview ? h("div", { class: "small dim prev" }, who, t.preview) : null));
  }
}

async function openTicket(id) {
  S.open = id;
  setHash("ticket=" + encodeURIComponent(id));
  S.grid.classList.add("has-ticket");
  drawList();
  S.threadBox.innerHTML = "";
  S.threadBox.appendChild(h("div", { class: "card" }, h("p", { class: "muted small" }, "Loading the thread…")));
  let t;
  try { t = await api(`support/tickets/${encodeURIComponent(id)}`); }
  catch (e) {
    if (S.open !== id) return;
    S.threadBox.innerHTML = "";
    S.threadBox.appendChild(h("div", { class: "card" }, backButton(), h("div", { class: "banner " + (e.status === 404 ? "info" : "error") },
      h("div", { class: "grow" }, e.status === 404 ? "This ticket is not on your account (or no longer exists)." : e.message)),
      e.status >= 500 ? mailButton(`Email ${EMAIL} about ${id}`, `Business Builder ticket ${id}`) : null));
    return;
  }
  if (S.open !== id) return;
  drawThread(t);
  const row = ((S.data && S.data.tickets) || []).find(x => x.id === id);
  if (row) { Object.assign(row, { member_unread: 0, status: t.status }); drawList(); }
  refreshUnread();
  const m = $("#main"), mr = m ? m.getBoundingClientRect() : { top: 0, bottom: window.innerHeight };
  if (S.threadBox.getBoundingClientRect().top > mr.top + (mr.bottom - mr.top) * 0.5) S.threadBox.scrollIntoView({ block: "start", behavior: motion() });
}

function backButton() {
  return h("button", { class: "btn ghost sm sup-back", tip: "Back to the list of your tickets", onclick: () => {
    S.open = null; S.grid.classList.remove("has-ticket"); setHash(""); drawList();
    S.threadBox.innerHTML = ""; S.threadBox.appendChild(pickHint());
  } }, "← All tickets");
}

function msgEl(m) {
  if (m.author === "system") return h("div", { class: "sup-msg sys" }, h("span", null, m.body), h("span", { class: "tiny muted" }, " · ", when(m.ts)));
  const staff = m.author === "staff";
  return h("div", { class: "sup-msg " + (staff ? "staff" : "me") },
    h("div", { class: "mh" }, h("b", null, staff ? `${m.author_name || "HyperC support"}` : "You"), staff ? h("span", { class: "sup-team" }, "HyperC") : null,
      h("span", { class: "tiny muted" }, when(m.ts))),
    m.body ? h("div", { class: "mb md", html: md(m.body) }) : h("div", { class: "mb muted small" }, "(no message)"));
}

function drawThread(t) {
  const box = S.threadBox;
  box.innerHTML = "";
  const closed = t.status === "closed";
  const ta = h("textarea", { rows: 4, maxlength: 20000, placeholder: closed ? "Write to reopen the ticket…" : "Your reply…" });
  const sendBtn = h("button", { class: "btn primary", tip: closed ? "Send your reply — this reopens the ticket and notifies HyperC by email" : "Send your reply — HyperC support is notified by email",
    onclick: async () => {
      if (!ta.value.trim()) { toast("Write a message first.", "error"); ta.focus(); return; }
      sendBtn.disabled = true; setText(sendBtn, "Sending…");
      try { drawThread(await api(`support/tickets/${encodeURIComponent(t.id)}/messages`, { body: { body: ta.value } })); toast("Reply sent.", "success"); reloadList(); }
      catch (e) { toast(e.message, "error", 8000); sendBtn.disabled = false; setText(sendBtn, "Send reply"); }
    } }, "Send reply");
  const op = closed ? "reopen" : "close";
  const opBtn = h("button", { class: "btn" + (closed ? "" : " ghost"),
    tip: closed ? "Open the ticket again — HyperC sees it in their queue" : "Close the ticket — the problem is solved or no longer matters (you can reopen it)",
    onclick: async () => {
      opBtn.disabled = true;
      try { drawThread(await api(`support/tickets/${encodeURIComponent(t.id)}/${op}`, { body: {} })); toast(closed ? "Ticket reopened." : "Ticket closed.", "success"); reloadList(); }
      catch (e) { toast(e.message, "error"); opBtn.disabled = false; }
    } }, closed ? "Reopen ticket" : "Close ticket");
  const st = STATUS[t.status] || [t.status, ""];
  box.appendChild(h("div", { class: "card sup-ticket" },
    backButton(),
    h("h2", { class: "sup-subject" }, t.subject),
    h("div", { class: "row small", style: { marginBottom: ".2rem" } }, statusChip(t.status),
      h("span", { class: "dim" }, [t.kind_label || SHORT[t.category] || t.category, `${t.severity} severity`, t.business_name, `opened ${when(t.ts)}`, t.id]
        .filter(Boolean).join(" · "))),
    h("p", { class: "small muted", style: { margin: "0 0 .8rem" } }, st[1]),
    h("div", { class: "sup-msgs" }, (t.messages || []).map(msgEl)),
    t.diagnostics ? h("details", { class: "sup-diag" }, h("summary", { tip: "What this ticket carried about your app when you sent it" }, "Diagnostics you sent"),
      h("div", { class: "sup-diagbody" }, h("ul", { class: "small" }, diagLines(t.diagnostics).map(l => h("li", null, l))),
        h("pre", { class: "sup-json" }, JSON.stringify(t.diagnostics, null, 2)))) : null,
    h("div", { class: "sup-reply" }, ta,
      h("div", { class: "row spread", style: { marginTop: ".5rem" } }, opBtn,
        h("div", { class: "row" }, closed ? h("span", { class: "tiny muted" }, "Replying reopens it.") : null, sendBtn)))));
}

async function reloadImprovements() {
  if (!S.impBox || !S.impBox.isConnected) return;
  try { S.imp = await api("improvements?ui=1"); } catch { return; }
  drawImpDoor();
  drawImprovements();
}

function drawImpDoor() {
  const w = S.imp && S.imp.ui;
  if (!w || !S.chooser || S.chooser.querySelector(".sup-improve")) return;
  S.chooser.insertBefore(h("button", { class: "sup-door sup-improve", tip: w.door.tip, onclick: () => openImprovementForm(S.formBox) },
    h("span", { class: "ic", "aria-hidden": "true" }, "↑"),
    h("span", { class: "tx" }, h("b", null, w.door.label), h("span", { class: "small dim" }, w.door.sub))), S.more);
}

function drawImprovements() {
  const box = S.impBox, d = S.imp;
  if (!box) return;
  if (!d || !d.ui) { box.hidden = true; return; }
  const w = d.ui.section;
  box.hidden = false;
  box.innerHTML = "";
  box.appendChild(h("div", { class: "row spread imp-head" },
    h("div", { class: "grow" }, h("h3", { style: { margin: 0 } }, w.title), h("p", { class: "small dim imp-sub" }, w.sub)),
    h("div", { class: "small muted imp-mode" }, h("span", { tip: d.send_mode_tip }, d.send_mode_text), " ",
      h("a", { href: "#/settings", tip: w.settings.tip }, w.settings.label))));
  if (!d.items.length) { box.appendChild(h("p", { class: "muted small imp-empty" }, w.empty)); return; }
  box.appendChild(h("div", { class: "imp-items" }, d.items.map(impItem)));
}

function impItem(it) {
  const w = S.imp.ui.section, t = it.ticket;
  const meta = [it.by_label, it.area_label, it.impact_label, it.business_name ? `${w.about} ${it.business_name}` : null].filter(Boolean).join(" · ");
  const acts = it.actions.map(a => a.key === "thread"
    ? h("a", { class: "btn sm", href: t.link, tip: a.tip, onclick: e => { e.preventDefault(); openTicket(t.id); } }, a.label)
    : h("button", { class: "btn sm" + (a.key === "discard" ? " ghost" : " primary"), "data-act": a.key, tip: a.tip,
      onclick: e => backTo(e.currentTarget, it, a.key, () => (a.key === "discard" ? discardImprovement(it) : sendImprovement(it))) },
      a.label));
  if (it.email) acts.push(h("a", { class: "btn sm ghost", href: mailto(it.email.subject, it.email.body), target: "_blank", rel: "noopener", tip: it.email.tip }, it.email.label));
  return h("div", { class: `imp-item st-${it.status}`, id: `imp-${it.id}`, "data-id": it.id, attn: it.status === "draft" ? `imp:${it.id}` : null },
    h("div", { class: "top" }, h("span", { class: `imp-st st-${it.status}`, tip: it.status_tip }, it.status_label), h("span", { class: "sj" }, it.title)),
    h("div", { class: "tiny muted" }, meta, " · ", liveAgo(it.created_at, { fine: false })),
    it.reason ? h("div", { class: "small dim imp-reason" }, it.reason) : null,
    t && t.last_reply ? h("div", { class: "small imp-reply" + (t.unread ? " unread" : "") },
      t.unread ? h("span", { class: "sup-dot" }) : null, h("b", null, w.reply), " ", t.last_reply) : null,
    acts.length ? h("div", { class: "row imp-actions" }, acts) : null);
}

async function backTo(btn, it, key, fn) {
  await busyButton(btn, fn);
  const a = document.activeElement;
  if (a && a !== document.body) return;
  const el = btn.isConnected ? btn : document.querySelector(`#imp-${CSS.escape(it.id)} [data-act="${key}"]`);
  if (el && !el.disabled) el.focus({ preventScroll: true });
}

function askEmail() {
  const w = S.imp.ui.email_prompt, f = S.imp.ui.form;
  return new Promise(resolve => {
    const email = h("input", { type: "text", inputmode: "email", class: "sup-email", placeholder: f.email.placeholder, autocomplete: "email" });
    const name = h("input", { type: "text", maxlength: 120, placeholder: f.name.placeholder, autocomplete: "name" });
    let done = false;
    const finish = v => { if (!done) { done = true; close(); resolve(v); } };
    const ok = () => {
      const v = email.value.trim();
      if (!EMAIL_RE.test(v)) { toast(f.check_email, "error"); email.focus(); return; }
      finish({ email: v, name: name.value.trim() });
    };
    email.addEventListener("keydown", e => { if (e.key === "Enter") ok(); });
    const close = modal(h("div", null, h("h2", null, w.title), h("p", { class: "dim" }, w.text),
      h("div", { class: "field" }, h("label", null, f.email.label), email),
      h("div", { class: "field" }, h("label", null, f.name.label), name),
      h("div", { class: "mfoot" },
        h("button", { class: "btn ghost", tip: f.cancel.tip, onclick: () => finish(null) }, f.cancel.label),
        h("button", { class: "btn primary", tip: w.ok_tip, onclick: ok }, w.ok))),
    { onClose: () => { if (!done) { done = true; resolve(null); } } });
  });
}

const outcome = st => (st === "sent" ? "success" : st === "failed" ? "error" : "info");

async function sendImprovement(it) {
  let body = {};
  if (S.imp.contact_needed && !(S.imp.contact || {}).email) {
    const c = await askEmail();
    if (!c) return;
    body = c;
  }
  const r = await api(`improvements/${encodeURIComponent(it.id)}/send`, { body });
  toast(r.said, outcome(r.improvement.status), 8000);
  await reloadImprovements();
  if (r.improvement.ticket_id) reloadList();
  refreshUnread();
}

async function discardImprovement(it) {
  const w = S.imp.ui.discard;
  if (!(await confirmAction({ title: w.title, text: w.text, okText: w.ok, okTip: w.ok_tip, danger: true, steer: false }))) return;
  const r = await api(`improvements/${encodeURIComponent(it.id)}/discard`, { body: {} });
  toast(r.said, "success");
  await reloadImprovements();
  refreshUnread();
}

function flashItem(id) {
  const el = document.getElementById(`imp-${id}`);
  if (!el) return;
  el.scrollIntoView({ block: "nearest", behavior: motion() });
  el.classList.add("flash");
  setTimeout(() => el.classList.remove("flash"), 2400);
}

function openImprovementForm(box, businessId) {
  const d = S.imp;
  if (!d || !d.ui || !box) return;
  const w = d.ui.form, lim = d.limits;
  box.innerHTML = "";
  S.form = { cat: "improvement" };
  const bs = G.businesses || [];
  const startBiz = businessId && bs.some(b => b.id === businessId) ? businessId : "";
  const title = h("input", { type: "text", maxlength: lim.title[1], placeholder: w.title_field.placeholder });
  const count = h("span", { class: "tiny muted" }, `0/${lim.title[1]}`);
  title.addEventListener("input", () => { count.textContent = `${title.value.length}/${lim.title[1]}`; });
  const problem = h("textarea", { rows: 5, maxlength: lim.problem[1], placeholder: w.problem.placeholder });
  const proposal = h("textarea", { rows: 5, maxlength: lim.proposal[1], placeholder: w.proposal.placeholder });
  const evidence = h("textarea", { rows: 3, maxlength: lim.evidence_max, placeholder: w.evidence.placeholder });
  const area = h("select", { tip: w.area.tip }, d.ui.areas.map(a => h("option", { value: a.key, title: a.hint, selected: a.key === "other" || null }, a.label)));
  const impact = h("select", { tip: w.impact.tip }, d.ui.impacts.map(i => h("option", { value: i.key, title: i.hint, selected: i.key === "normal" || null }, i.label)));
  const biz = h("select", { tip: w.business.tip }, h("option", { value: "" }, w.business.none),
    bs.map(b => h("option", { value: b.id, selected: b.id === startBiz || null }, `${b.name} · ${b.market_name || b.market_id}`)));
  const email = h("input", { type: "text", inputmode: "email", class: "sup-email", placeholder: w.email.placeholder, value: (d.contact || {}).email || "", autocomplete: "email" });
  const name = h("input", { type: "text", maxlength: 120, placeholder: w.name.placeholder, value: (d.contact || {}).name || "", autocomplete: "name" });
  const close = () => { box.innerHTML = ""; S.form = null; setHash(S.open ? "ticket=" + S.open : ""); };
  const send = h("button", { class: "btn primary", tip: w.send.tip, onclick: () => submit() }, w.send.label);

  async function submit() {
    const body = { title: title.value.trim(), problem: problem.value.trim(), proposal: proposal.value.trim(), evidence: evidence.value.trim(),
      area: area.value, impact: impact.value, business_id: biz.value || null };
    if (body.title.length < lim.title[0] || /[\r\n]/.test(body.title)) { toast(w.check_title, "error"); title.focus(); return; }
    if (body.problem.length < lim.problem[0]) { toast(w.check_text, "error"); problem.focus(); return; }
    if (body.proposal.length < lim.proposal[0]) { toast(w.check_text, "error"); proposal.focus(); return; }
    if (d.contact_needed) {
      if (!EMAIL_RE.test(email.value.trim())) { toast(w.check_email, "error"); email.focus(); return; }
      body.email = email.value.trim(); body.name = name.value.trim();
    }
    send.disabled = true; setText(send, w.send.busy);
    try {
      const r = await api("improvements", { body });
      toast(r.said, outcome(r.improvement.status), 8000);
      close();
      await reloadImprovements();
      if (r.improvement.ticket_id) reloadList();
      refreshUnread();
      flashItem(r.improvement.id);
    } catch (e) {
      if (e.status === 409 && e.detail && e.detail.id) { toast(w.duplicate, "error", 8000); flashItem(e.detail.id); }
      else toast(e.message, "error", 9000);
    } finally { send.disabled = false; setText(send, w.send.label); }
  }

  box.appendChild(h("div", { class: "card sup-form imp-form" },
    h("div", { class: "row", style: { marginBottom: ".5rem" } }, h("h3", { class: "grow", style: { margin: 0 } }, w.title),
      h("button", { class: "btn ghost sm", tip: w.cancel.tip, onclick: close }, "×")),
    h("p", { class: "small dim", style: { marginTop: 0 } }, w.intro),
    h("div", { class: "field" }, h("label", { class: "row spread" }, h("span", null, w.title_field.label), count), title),
    h("div", { class: "grid g3" },
      h("div", { class: "field" }, h("label", null, w.area.label), area),
      h("div", { class: "field" }, h("label", null, w.impact.label), impact),
      h("div", { class: "field" }, h("label", null, w.business.label), biz)),
    h("div", { class: "field" }, h("label", null, w.problem.label), problem),
    h("div", { class: "field" }, h("label", null, w.proposal.label), proposal),
    h("div", { class: "field" }, h("label", null, w.evidence.label), evidence),
    d.contact_needed ? h("div", { class: "grid g2" },
      h("div", { class: "field" }, h("label", null, w.email.label), email),
      h("div", { class: "field" }, h("label", null, w.name.label), name)) : null,
    h("div", { class: "hint" }, w.never),
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", tip: w.cancel.tip, onclick: close }, w.cancel.label), send)));
  setHash("new=improvement" + (biz.value ? `&business=${encodeURIComponent(biz.value)}` : ""));
  box.scrollIntoView({ block: "start", behavior: motion() });
  setTimeout(() => title.focus({ preventScroll: true }), 50);
}
