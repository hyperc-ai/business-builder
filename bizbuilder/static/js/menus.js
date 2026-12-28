import { h, api, busy, guard, md, toast, modal, confirmAction, PAGE, stale, liveAgo, isNum, num, int, ago, copyButton,
  debounce, safeUrl } from "./core.js";
import * as core from "./core.js";
import { confidenceAttrs } from "./confidence.js";
import { taskItem } from "./business.js";
import { openRun } from "./console.js";
import { lineChip, lineItemsTable } from "./lineitems.js";
import { sheet } from "./sheet.js";
import * as biz from "./business.js";

const CSS_V = "2";

const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false && k !== ""));
const predictionNote = (n, bid, opts) => typeof core.predictionNotice === "function" ? core.predictionNotice(n, bid, opts) : null;
const ITEMS = new Map();
const SHOWN = new Map();
const money = (v, u) => isNum(v) ? `${v < 0 ? "−" : ""}${(u && u.prefix) || ""}${Math.abs(v).toLocaleString("en-US",
  Math.abs(v) >= 1000 ? { maximumFractionDigits: 0 } : { minimumFractionDigits: 2, maximumFractionDigits: 2 })}${(u && u.suffix) || ""}` : null;
const qty = v => isNum(v) ? (Number.isInteger(v) ? int(v) : num(v)) : null;

function stylesheet() {
  if (typeof document === "undefined") return;
  if (!document.querySelector('link[href$="css/menuview.css"]')) {
    document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/menuview.css" }));
  }
  sheet("menuview", CSS_V);
}

let MODELS = null;
const models = () => (MODELS ||= api("p34/models").then(r => { if (!(r && r.models && r.models.length)) MODELS = null; return r || { models: [], default: "" }; },
  () => { MODELS = null; return { models: [], default: "" }; }));

const split = label => { const i = String(label || "").indexOf(" · "); return i < 0 ? [label, ""] : [label.slice(0, i), label.slice(i + 3)]; };
const stChip = (state, text, tip) => h("span", { class: `cy-st s-${state || "idle"}`, title: tip || null }, text);
const signed = x => x > 0 ? `+${x}` : String(x);
const kb = n => isNum(n) ? (n < 1024 ? `${n} B` : `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`) : "";
function dur(s) {
  if (!isNum(s)) return "—";
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  return `${(s / 3600).toFixed(1).replace(/\.0$/, "")} h`;
}
function actionButton(a, run, cls = "btn sm") {
  const btn = h("button", { class: cls, disabled: a.refusal ? true : null, tip: a.refusal || a.tip, onclick: busy(() => run(a)) }, a.label);
  return a.refusal ? h("span", { class: "cy-refused", tip: a.refusal }, btn) : btn;
}
const refusals = acts => acts.filter(a => a.refusal).map(a => h("div", { class: "cy-refusal" }, `${a.label}: ${a.refusal}`));

function idList(ids, W, cls = "") {
  const copy = x => { const btn = copyButton("", `${W.copy_tip}: ${x.value}`, () => x.value, { cls: "btn sm ghost cy-copy", icon: "⧉" });
    btn.setAttribute("aria-label", `${W.copy_tip}: ${x.label}`); return btn; };
  return h("dl", { class: "cy-ids" + (cls ? " " + cls : "") }, (ids || []).map(x => h("div", { class: "cy-id" },
    h("dt", null, x.label),
    h("dd", null, h("span", { class: x.copy ? "mono" : "" }, x.value), x.copy ? copy(x) : null,
      x.run ? h("button", { type: "button", class: "btn sm ghost cy-openrun", tip: W.open_run_tip, onclick: guard(() => openRun(x.value)) }, W.open_run) : null))));
}
const copyAll = (W, text) => copyButton(W.copy_all, W.copy_all_tip, () => text, { cls: "btn sm cy-copyall" });

function syncUrl(bid, V) {
  const q = V && V.params ? V.params.toString() : "";
  const hash = `#/b/${bid}/menus${q ? "?" + q : ""}`;
  if (location.hash !== hash) window.history.replaceState(null, "", hash);
}

export async function renderMenus(box, b, V) {
  const nav = PAGE.nav;
  stylesheet();
  box.classList.add("cy", "cy-menus");
  const params = (V && V.params) || new URLSearchParams();
  const list = await listMenus(b);
  if (stale(nav)) return;
  const want = params.get("menu");
  let sel = want || (list.current && list.current.id) || (list.menus[0] && list.menus[0].id) || null;
  let det = sel ? await loadDetail(sel) : null;
  if (stale(nav)) return;
  if (want && !det && list.menus.length) { sel = (list.current || list.menus[0]).id; det = await loadDetail(sel); if (stale(nav)) return; }
  let mods = null;

  const head = h("div"), listEl = h("div", { class: "card cy-mlist" }), main = h("div", { class: "cy-mmain" }), side = h("div", { class: "card cy-mside" });
  const keepEl = h("div", { class: "cy-keepfit" });
  const budgetEl = h("div", { class: "cy-budget" });
  let budget = null;
  const ctxEl = h("div", { class: "cy-ctx" });
  let ctxv = null;
  const fitLink = h("div", { class: "wf-fitdata-slot" });
  const fitData = () => import("./fitwindow.js").then(m => m.fitDataLink(fitLink, b, { explore: true })).catch(() => {});
  fitData();
  let retryT = 0;

  async function reload() {
    const [l, d] = await Promise.all([listMenus(b), sel ? loadDetail(sel) : null]);
    if (stale(nav) || !box.isConnected) return;
    Object.assign(list, l); det = d;
    fitData();
    drawHead(); drawList(); drawKeep(); loadBudget(); loadContext(); await drawMain();
  }
  async function select(mid) {
    if (mid === sel) return;
    sel = mid;
    params.set("menu", mid);
    syncUrl(b.id, V);
    const d = await loadDetail(mid);
    if (stale(nav) || sel !== mid) return;
    det = d;
    drawList(); await drawMain();
    main.scrollIntoView({ block: "nearest" });
  }

  function drawHead() {
    const acts = list.actions || [];
    clearTimeout(retryT);
    const wait = Math.max(0, ...acts.map(a => Number(a.retry_s) || 0));
    if (wait) retryT = setTimeout(() => {
      if (stale(nav) || !box.isConnected) return;
      listMenus(b).then(l => { if (!stale(nav) && box.isConnected) { Object.assign(list, l); drawHead(); } }, () => {});
    }, wait * 1000);
    const steer = h("textarea", { rows: 2, placeholder: "Optional comment for the robot (it follows it verbatim)…", "data-draft": "steer:menus-new",
      tip: "An instruction the robot follows verbatim when it assembles the new menu" });
    const run = async a => {
      if (a.op !== "new") return;
      const r = await api(`businesses/${b.id}/menus/new`, { body: steer.value.trim() ? { steer: steer.value.trim() } : {} });
      steer.value = ""; steer._typed = false;
      toast(r && r.current ? r.current.label : "Started", "success");
      if (r && r.current) { sel = r.current.id; params.set("menu", sel); syncUrl(b.id, V); }
      await reload();
    };
    put(head, h("div", { class: "pagehead cy-mhead" },
      h("div", null, h("h3", { style: { margin: 0 } }, list.label)),
      h("div", null, h("div", { class: "cy-acts" }, acts.map(a => actionButton(a, run, "btn sm primary"))),
        acts.some(a => !a.refusal) ? h("details", { class: "steer" }, h("summary", { tip: "Add an instruction the robot follows verbatim when it assembles the new menu" }, "steer comment"), steer) : null,
        refusals(acts))));
  }

  function drawList() {
    const items = list.menus.map(m => {
      const [name, word] = split(m.label), on = m.id === sel;
      return h("button", { class: "cy-mi" + (on ? " on" : ""), "aria-current": on ? "true" : null, tip: m.text, onclick: guard(() => select(m.id)) },
        h("div", { class: "t" }, name, stChip(m.state, word), m.questions_open ? h("span", { class: "q", title: `${m.questions_open} open question${m.questions_open === 1 ? "" : "s"} about this menu` }, m.questions_open) : null),
        h("div", { class: "s" }, m.expires_label || m.trigger_label, " · ", liveAgo(m.created_at, { fine: false })));
    });
    const pick = h("select", { "aria-label": "All menus", tip: "Open any of the latest menus", onchange: guard(e => select(e.target.value)) },
      list.menus.map(m => h("option", { value: m.id, selected: m.id === sel || null }, m.label)));
    const older = list.older ? h("button", { class: "btn sm ghost mv-older", tip: list.older.tip, onclick: busy(async () => {
      SHOWN.set(b.id, list.menus.length + 30);
      const more = await api(`businesses/${b.id}/menus?limit=30&offset=${list.menus.length}`);
      if (stale(nav) || !box.isConnected) return;
      list.menus = [...list.menus, ...more.menus.filter(m => !list.menus.some(x => x.id === m.id))];
      list.older = more.older;
      drawList();
    }) }, list.older.label) : null;
    put(listEl, h("h3", null, "Menus"),
      list.menus.length ? h("div", { class: "cy-mis" }, items, older) : h("p", { class: "small muted" }, (list.empty || {}).label || ""),
      list.menus.length ? h("div", { class: "cy-mchips" }, list.menus.slice(0, 10).map(m => {
        const [name] = split(m.label), on = m.id === sel;
        return h("span", { class: "chip" + (on ? " on" : ""), role: "button", tabindex: "0", "aria-pressed": on ? "true" : "false", tip: m.label,
          onclick: guard(() => select(m.id)), onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); guard(() => select(m.id))(); } } }, name.replace(/^Menu /, ""));
      }), pick, older ? older.cloneNode(true) : null) : null);
    const twin = listEl.querySelector(".cy-mchips .mv-older");
    if (twin && older) twin.onclick = () => older.click();
  }

  async function drawMain() {
    if (!det) {
      const e = list.empty;
      put(main, e ? h("div", { class: "card cy-empty" }, h("h3", null, e.label), h("p", { class: "dim" }, e.text)) : null);
      return;
    }
    const d = det;
    const fit = d.actions.find(a => a.op === "fit"), other = d.actions.filter(a => a.op !== "fit");
    if (fit && !mods) { mods = await models(); if (stale(nav) || det !== d) return; }
    const runAct = async a => {
      if (a.op === "keep_fit") {
        const ok = await confirmAction({ title: a.label, text: a.confirm, okText: a.label, okTip: a.tip, steer: false });
        if (!ok) return;
        const r = await api(`menus/${d.id}/keep-fit`, { body: { keep: a.keep } });
        if (stale(nav)) return;
        toast((r && r.said) || a.label, "success");
        await reload();
        return;
      }
      if (a.op !== "reassemble") return;
      const ok = await confirmAction({ title: a.label, text: a.confirm, okText: "Step back", okTip: a.tip, steer: true });
      if (!ok) return;
      const r = await api(`menus/${d.id}/reassemble`, { body: ok.steer ? { reason: ok.steer } : {} });
      toast((r && (r.note || (r.menu && r.menu.label))) || "Stepped back", "success");
      await reload();
    };
    const [name, word] = split(d.label);
    const cards = [
      h("div", { class: "card cy-mcard" },
        h("div", { class: "row spread" }, h("h3", { style: { margin: 0 } }, name, stChip(d.state, word)),
          d.portfolio ? h("a", { class: "btn sm", href: `#/b/${b.id}/portfolios?p=${d.portfolio.id}`, tip: "Open this menu's portfolio" }, d.portfolio.label, " →") : null),
        h("div", { class: "cy-sub" }, d.trigger_label),
        d.ids && d.ids.length ? h("div", { class: "cy-mids" }, idList(d.ids, d.id_words || {}, "inline"), copyAll(d.id_words || {}, d.copy_text)) : null,
        h("p", { style: { margin: ".35rem 0 0" } }, d.text),
        h("div", { class: "cy-times" },
          h("span", null, "Started ", h("b", null, liveAgo(d.created_at, { fine: false }))),
          d.ready_at ? h("span", null, "Ready ", h("b", null, liveAgo(d.ready_at, { fine: false }))) : null,
          d.expires_label ? h("span", null, h("b", null, d.expires_label)) : null,
          d.closed_at ? h("span", null, "Closed ", h("b", null, liveAgo(d.closed_at, { fine: false }))) : null,
          d.steps_back ? h("span", null, `Stepped back ${d.steps_back}×`) : null),
        d.error ? h("p", { class: "small neg", style: { margin: ".4rem 0 0" } }, d.error) : null,
        d.note && !d.text.includes(d.note.slice(0, 60)) ? h("p", { class: "small dim", style: { margin: ".3rem 0 0" } }, d.note) : null,
        ...(d.submission_events || []).map(e => h("div", { class: "small" },
          [e.submission?.replaceAll("_", " "), e.processing?.replaceAll("_", " "), e.code, e.feedback].filter(Boolean).join(" · "))),
        h("div", { class: "cy-steps", style: { marginTop: ".8rem" }, role: "list", "aria-label": "Steps of this menu" }, d.steps.map(s =>
          h("div", { class: `cy-step ${s.state}`, role: "listitem", title: `${s.title} — ${s.label || s.state}` },
            h("div", { class: "n" }, s.state === "active" ? h("span", { class: "livedot", "aria-hidden": "true" }) : null, s.state.replace("_", " ")),
            h("div", { class: "t" }, s.title), s.label && s.label !== s.state ? h("div", { class: "l" }, s.label) : null))),
        other.length ? h("div", { class: "cy-acts", style: { marginTop: ".8rem" } }, other.map(a => actionButton(a, runAct))) : null,
        refusals(other)),
      h("div", { class: "card cy-sect" }, h("h3", null, "Left out of the cart"),
        h("p", { class: "cy-lbl" }, d.excluded_label),
        d.excluded.length ? h("div", { class: "tablewrap", style: { maxHeight: "320px" } }, h("table", { class: "t cy-ex" },
          h("thead", null, h("tr", null, h("th", null, "Item"), h("th", null, "Why"), h("th", null, ""))),
          h("tbody", null, d.excluded.map(e => h("tr", null, h("td", { class: "mono small" }, e.key), h("td", { class: "small" }, e.label),
            h("td", { class: "num" }, h("button", { class: "btn sm ghost", tip: "Release the hold — only when you no longer hold it; asks to confirm", onclick: busy(async () => {
              const ok = await confirmAction({ title: "Release this item?", text: e.release_confirm, okText: "Release", okTip: "Release the hold on this item", danger: true, steer: false });
              if (!ok) return;
              const r = await api(`businesses/${b.id}/holds/release`, { body: { key: e.key } });
              toast((r && r.text) || "Released", "success");
              await reload();
            }) }, "Release"))))))) : null),
      d.questions.length ? h("div", { class: "card cy-sect" }, h("h3", null, "Questions about this menu"), d.questions.map(t => taskItem(t, () => reload()))) : null,
      attemptsCard(d, fit, mods, d.id_words || {}),
      list.items ? itemsCard(b, d, list.items, nav) : null,
      d.selection ? selectionCard(b, d) : null,
      d.files.length ? h("div", { class: "card cy-sect" }, h("h3", null, "The robot's working folder"),
        h("div", { class: "cy-files" }, d.files.map(f => h("button", { class: "btn sm cy-file", tip: `Open ${f.name}`, onclick: busy(() => openFile(d, f)) },
          f.name, h("span", { class: "tiny" }, `${kb(f.bytes)} · ${ago(f.modified)}`))))) : null,
    ];
    put(main, cards);
  }

  function attemptsCard(d, fit, mods, W) {
    const rows = d.attempts.map(a => {
      const notice = predictionNote(a.prediction_notice, b.id);
      const det_ = h("tr", { class: "cy-adet", hidden: true }, h("td", { colspan: "10" }, h("div", { class: "cy-adetin" },
        h("div", { class: "small dim" }, a.text), a.error ? h("div", { class: "small neg" }, a.error) : null,
        a.fit_evidence?.processing ? h("div", { class: "small" },
          h("b", {}, "Fit evidence"),
          h("div", {}, [a.fit_evidence.submission, a.fit_evidence.processing, a.fit_evidence.stop,
            a.fit_evidence.code].filter(Boolean).join(" · ").replaceAll("_", " ")),
          ...(a.fit_evidence.steps || []).map(step => h("div", {},
            [step.model || ("Step " + step.step), step.outcome.replaceAll("_", " "),
              step.added == null ? "" : step.added + " new picks", step.reason, step.code,
              step.refused, step.stop, step.hold, step.context_failure, step.feedback].filter(Boolean).join(" · ")))) : null,
        a.feedback_excerpt ? h("div", { class: "md", html: md(a.feedback_excerpt) }) : null,
        a.outcomes_label ? h("div", { class: "small dim lb-fitcount" }, a.outcomes_label) : null,
        a.groups_label ? h("div", { class: "small dim lb-fitcount" }, a.groups_label) : null,
        a.description_label ? h("div", { class: "small dim cy-adesc" }, a.description_label) : null,
        a.context_label ? h("div", { class: "small dim cy-actx" }, a.context_label) : null,
        notice,
        a.note ? h("div", { class: "small" }, a.note) : null,
        a.forgotten ? h("div", { class: "small muted" }, a.forgotten_label) : null,
        a.ids && a.ids.length ? h("div", { class: "cy-aids" }, idList(a.ids, W), copyAll(W, a.copy_text)) : null,
        h("div", { class: "tiny muted" }, liveAgo(a.created_at, { fine: false })))));
      const tog = h("button", { class: "cy-atog", "aria-expanded": "false", "aria-label": `Details of attempt #${a.seq}`, tip: "Show or hide this attempt's error, P34's feedback, notes and ids",
        onclick: () => { det_.hidden = !det_.hidden; tog.setAttribute("aria-expanded", det_.hidden ? "false" : "true"); tog.textContent = det_.hidden ? "▸" : "▾"; } }, "▸");
      const cc = a.params && a.params.confidence_correction;
      const cart = a.in_cart || {};
      const word = split(a.label)[1] || a.label;
      return h("tbody", null, h("tr", { class: a.forgotten ? "cy-forgot" : "", title: a.forgotten ? a.forgotten_label : null },
        h("td", null, tog), h("td", { class: "mono" }, `#${a.seq}`),
        h("td", { class: "cy-sess" }, a.fit_id ? copyButton(a.fit_id.slice(0, 8), `${a.fit_id} — ${W.session_tip || ""}`, () => a.fit_id, { cls: "cy-sid mono" }) : "—"),
        h("td", { class: "small" }, String(a.params_label || "").split(" · ")[0],
          a.sent_short ? h("div", { class: "tiny muted cy-asent", tip: a.sent_label || null }, a.sent_short, biz.lateChip?.(a.sent_unsettled)) : null,
          a.outcomes_short ? h("div", { class: "tiny muted cy-aout lb-fitcount", tip: a.outcomes_label || null }, a.outcomes_short) : null,
          a.description_short ? h("div", { class: "tiny muted cy-adesc", tip: a.description_label || null }, a.description_short) : null,
          a.context_short ? h("div", { class: "tiny muted cy-actx", tip: a.context_label || null }, a.context_short) : null),
        h("td", { class: "num", title: isNum(cc) ? null : "P34's default" }, isNum(cc) ?
          h("span", confidenceAttrs(cc), signed(cc)) : "—"),
        h("td", { class: "num" }, isNum(a.data_version) ? `v${a.data_version}` : "—"),
        h("td", { class: "num" }, isNum(a.n_selected) ? int(a.n_selected) : "—", isNum(cart.n) && cart.n !== a.n_selected ? h("span", { class: "muted" }, ` (${int(cart.n)})`) : null),
        h("td", { class: "num" }, isNum(a.predicted_profit_sum) ? num(a.predicted_profit_sum) : "—", isNum(cart.predicted) && cart.predicted !== a.predicted_profit_sum ? h("span", { class: "muted" }, ` (${num(cart.predicted)})`) : null,
          notice ? h("div", { class: "tiny gold", style: { whiteSpace: "normal" } }, "Earlier data") : null),
        h("td", { class: "num" }, a.status === "live" ? `${a.progress_pct ?? 0}%` : dur(a.duration_s)),
        h("td", { class: "small" }, stChip(a.status === "live" ? "working" : a.outcome === "selected" ? "ok" : ["failed", "rejected"].includes(a.status) ? "bad" : "idle", word),
          a.v2_label ? h("div", { class: "tiny muted cy-av2" }, a.v2_label) : null)), det_);
    });
    let form = null;
    if (fit) {
      const m = mods || { models: [], default: "" };
      const model = h("select", { "data-draft": `fit:${d.id}:model`, tip: "The P34 model for this fit. P34's default is progressive (v2): a fast first portfolio, then deeper updates, taken at the calculation budget. A named model runs on v1: one model, one answer." },
        h("option", { value: "" }, "P34 default (progressive)"), (m.models || []).map(x => h("option", { value: x.id }, x.label)));
      const cc = h("a", { ...confidenceAttrs(fit.confidence),
        href: "#/b/" + b.id + "/risk", tip: "Change model confidence on the Risk tab" },
        typeof fit.confidence === "number" ? (fit.confidence > 0 ? "+" : "") + fit.confidence.toFixed(2) + " · Risk" : "Check Risk");
      form = h("div", { class: "cy-fitform" },
        h("label", { class: "cy-f" }, h("span", { class: "cy-fl" }, "Model"), model),
        h("div", { class: "cy-f" }, h("span", { class: "cy-fl" }, "Confidence"), cc),
        actionButton(fit, async a => {
          const ok = await confirmAction({ title: a.label, text: a.confirm, okText: a.label, okTip: a.tip, steer: false });
          if (!ok) return;
          const body = {};
          if (model.value) body.model = model.value;
          const r = await api(`menus/${d.id}/fit`, { body });
          model._typed = false;
          toast(r && r.menu ? r.menu.label : "Submitted", "success");
          await reload();
        }, "btn sm primary"),
        fit.refusal ? h("div", { class: "cy-refusal", style: { flexBasis: "100%" } }, fit.refusal) : null);
    }
    return h("div", { class: "card cy-sect" }, h("h3", null, "Fit attempts"), fitLink, h("p", { class: "cy-lbl" }, d.attempts_label),
      d.attempts.length ? h("div", { class: "tablewrap cy-attwrap", style: { maxHeight: "420px" } }, h("table", { class: "t cy-att" },
        h("thead", null, h("tr", null, h("th", null, ""), h("th", null, "#"), h("th", { title: W.session_tip || null }, W.session || ""), h("th", null, "Model"),
          h("th", { class: "num", title: "Selectivity: higher = fewer, surer picks (— = P34's default)" }, "Selectivity"), h("th", { class: "num", title: "The data version the menu was built on" }, "Data v"),
          h("th", { class: "num", title: "Selected by P34 (in brackets: what is left for the cart after held items)" }, "Selected (in cart)"),
          h("th", { class: "num", title: "Predicted profit of the selection (in brackets: of what is left for the cart)" }, "Predicted (in cart)"),
          h("th", { class: "num" }, "Took"), h("th", null, "Outcome"))), rows)) : null,
      form);
  }

  function drawSide() {
    const ta = h("textarea", { rows: 6, "data-draft": "menu-instructions", maxlength: 20000, placeholder: "e.g. “Fetch the deals from the API first; skip bundles above 400 credits.”",
      tip: "Your own instructions for assembling a menu — the robot reads them as INSTRUCTIONS.md; they win over its runbook" }, list.instructions || "");
    put(side, h("h3", null, "How menus are assembled"),
      list.runbook && list.runbook.exists ? h("details", { class: "cy-runbook" }, h("summary", { tip: "The robot's own runbook (menu_runs/RUNBOOK.md): how it repeats a menu reliably" }, "The robot's runbook"),
        h("div", { class: "md", html: md(list.runbook.text) })) : null,
      h("h4", { style: { margin: ".8rem 0 .3rem" } }, "Your instructions"),
      h("p", { class: "small muted", style: { margin: "0 0 .4rem" } }, "The robot follows them at every menu; they win over its runbook."),
      ta, h("div", { class: "row", style: { marginTop: ".45rem" } }, h("button", { class: "btn sm primary", tip: "Save your instructions — the next menu is assembled with them", onclick: busy(async () => {
        const r = await api(`businesses/${b.id}/menu-instructions`, { method: "PUT", body: { text: ta.value } });
        ta._typed = false;
        list.instructions = r.instructions;
        toast(r.stored === "unchanged" ? "Unchanged" : "Saved", "success");
      }) }, "Save")), budgetEl, ctxEl, keepEl);
    drawKeep(); loadBudget(); loadContext();
  }

  function drawKeep() {
    const v = list.fit_past_expiry;
    if (!v) { put(keepEl); return; }
    const sws = v.switches || [{ id: "full", label: v.label, tip: v.tip, on: !!v.on }];
    const row = s => {
      const inp = h("input", { type: "checkbox", role: "switch", checked: !!s.on, "aria-label": s.label, "data-mode": s.id, onchange: busy(async () => {
        const want = inp.checked;
        try {
          const r = await api(`businesses/${b.id}/menu-settings`, { method: "PUT", body: { keep_fits_mode: want ? s.id : "off" } });
          if (stale(nav) || !box.isConnected) return;
          const had = document.activeElement === inp;
          list.fit_past_expiry = r.fit_past_expiry;
          toast(r.said, "success");
          drawKeep();
          if (had) { const i = keepEl.querySelector(`input[data-mode="${s.id}"]`); if (i) i.focus(); }
        } catch (e) { inp.checked = !want; throw e; }
      }) });
      return h("label", { class: "switch", tip: s.tip, style: { display: "flex", marginTop: ".3rem" } }, inp, h("span", { class: "tr" }), h("span", null, s.label));
    };
    put(keepEl, h("h4", { style: { margin: "1rem 0 .3rem" } }, v.title), sws.map(row),
      h("p", { class: "small muted", style: { margin: ".35rem 0 0" } }, v.text));
  }

  async function loadBudget() {
    try { budget = await api(`businesses/${b.id}/calc-budget`); } catch { budget = null; }
    if (stale(nav) || !box.isConnected) return;
    drawBudget();
  }
  function drawBudget() {
    const v = budget;
    if (!v) { put(budgetEl); return; }
    const save = async body => {
      const r = await api(`businesses/${b.id}/calc-budget`, { method: "PUT", body });
      if (stale(nav) || !box.isConnected) return;
      budget = r; toast(r.said, "success"); drawBudget();
    };
    const mins = h("input", { type: "number", min: 1, max: 10080, step: 1, value: isNum(v.minutes) ? String(v.minutes) : "30", class: "cy-bmin",
      "aria-label": "Time limit in minutes", tip: "Minutes after the fit is sent: the calculation is stopped then, whatever it has" });
    const seg = h("div", { class: "hx-seg cy-bseg", role: "group", "aria-label": v.title }, (v.options || []).map(o =>
      h("button", { type: "button", class: o.id === v.chosen ? "on" : "", "aria-pressed": o.id === v.chosen ? "true" : "false", "data-b": o.id, tip: o.tip,
        onclick: busy(() => o.id === "time" ? save({ mode: "time", minutes: Number(mins.value) || 30 }) :
          save({ mode: "progress", updates: o.id === "max" ? "max" : Number(o.id) })) }, o.label)));
    const ex = v.experiment || {};
    const exAct = (action, label) => h("button", { class: "btn sm" + (action === "start" ? " primary" : ""), onclick: busy(async () => {
      const r = await api(`businesses/${b.id}/calc-budget/experiment`, { body: { action } });
      if (stale(nav) || !box.isConnected) return;
      budget = r; toast(r.said, "success"); drawBudget();
    }) }, label);
    const hold = v.hold || null;
    const lift = busy(async () => {
      const r = await api(`businesses/${b.id}/deep-step/lift`, { body: {} });
      if (stale(nav) || !box.isConnected) return;
      budget = r; toast(r.said, "success"); drawBudget();
    });
    put(budgetEl, h("h4", { style: { margin: "1rem 0 .3rem" }, tip: v.tip }, v.title),
      h("p", { class: "small", style: { margin: "0 0 .35rem" } }, h("b", null, v.text)),
      seg, h("label", { class: "small muted cy-bminl" }, "Time limit: ", mins, " min"),
      h("p", { class: "small muted", style: { margin: ".35rem 0 0" } }, `Set by ${v.set_by}`, v.why ? ` — ${v.why}` : "", `. This market: ${v.tempo}.`),
      h("p", { class: "small muted", style: { margin: ".2rem 0 0" } }, v.reserve),
      v.cut ? h("p", { class: "small gold cy-bcut", role: "status", style: { margin: ".35rem 0 0" } }, "⚠ ", v.cut) : null,
      hold ? h("div", { class: "cy-bhold", style: { margin: ".35rem 0 0" } },
        hold.text ? h("p", { class: "small gold", role: "status", style: { margin: "0 0 .25rem" } }, "⏸ ", hold.text) : null,
        hold.lift ? h("button", { class: "btn sm", tip: hold.lift.tip, onclick: lift }, hold.lift.label) : null,
        hold.last ? h("p", { class: "small muted", style: { margin: ".2rem 0 0" } }, hold.last) : null) : null,
      v.measured ? h("p", { class: "small muted cy-bmeas", style: { margin: ".35rem 0 0" } }, v.measured) : null,
      v.evidence && v.evidence.length ? h("table", { class: "t small cy-bev" },
        h("thead", null, h("tr", null, h("th", null, "Update"), h("th", { class: "num" }, "Lands after"), h("th", { class: "num" }, "Trades"), h("th", { class: "num" }, "Predicted"))),
        h("tbody", null, v.evidence.map(e => h("tr", null, h("td", null, e.label), h("td", { class: "num" }, e.at), h("td", { class: "num" }, int(e.trades)), h("td", { class: "num" }, num(e.profit)))))) : null,
      v.no_reuse ? h("p", { class: "small muted cy-bnore", style: { margin: ".35rem 0 0" } }, v.no_reuse) : null,
      v.builds ? h("p", { class: "small muted cy-bbuild", style: { margin: ".2rem 0 0" } }, v.builds) : null,
      h("div", { class: "cy-bexp" }, h("p", { class: "small", style: { margin: ".4rem 0 .3rem" } }, h("b", null, "Experiment: "), ex.text || ""),
        ex.rec && v.source !== "experiment" ? h("button", { class: "btn sm", tip: ex.rec.why || "", onclick: busy(() => save({ ...ex.rec.budget })) }, `Apply: ${ex.rec.label}`) : null,
        ex.start ? exAct("start", ex.start_label) : null, ex.skip ? exAct("skip", ex.skip_label) : null));
  }

  async function loadContext() {
    try { ctxv = await api(`businesses/${b.id}/p34-context`); } catch { ctxv = null; }
    if (stale(nav) || !box.isConnected) return;
    drawContext();
  }
  function drawContext() {
    const v = ctxv;
    if (!v || !v.shown) { put(ctxEl); return; }
    const U = v.ui || {}, R = U.rows || {}, A = v.actions || {};
    const after = r => { if (stale(nav) || !box.isConnected) return; ctxv = r; toast(r.said, "success"); drawContext(); };
    const modeOk = !A.mode || A.mode.ok;
    const F = v.full_fits, UF = U.full_fits || {};
    let ff = null;
    if (F) {
      const inp = h("input", { type: "checkbox", role: "switch", checked: !!F.on, "aria-label": F.label, "data-ff": "full",
        disabled: modeOk ? null : true, onchange: busy(async () => {
          const want = inp.checked;
          try {
            if (want && !(await confirmAction({ title: UF.confirm_title, text: F.confirm, okText: UF.ok, okTip: F.label, steer: false }))) { inp.checked = false; return; }
            after(await api(`businesses/${b.id}/p34-context/mode`, { body: { mode: want ? "fresh" : "auto" } }));
            const i = ctxEl.querySelector("input[data-ff]"); if (i) i.focus();
          } catch (e) { inp.checked = !want; throw e; }
        }) });
      ff = h("div", { class: "cy-cff", style: { marginTop: ".5rem" } },
        h("label", { class: "switch", tip: modeOk ? F.help : A.mode.why, style: { display: "flex" } }, inp, h("span", { class: "tr" }), h("span", null, h("b", null, F.label))),
        h("p", { class: "small muted cy-cffhelp", style: { margin: ".2rem 0 0" } }, F.help),
        F.warn ? h("p", { class: "small cy-cffwarn", role: "note", style: { margin: ".2rem 0 0" } }, F.warn) : null,
        F.suggested ? h("p", { class: "small cy-cffsug", style: { margin: ".2rem 0 0" } }, F.suggested) : null);
    }
    const segOk = modeOk && !(F && F.on);
    const seg = h("div", { class: "hx-seg cy-cseg", role: "group", "aria-label": F ? U.mode_cached : U.mode }, (v.modes || []).filter(o => !F || o.value !== "fresh").map(o =>
      h("button", { type: "button", class: o.value === v.mode ? "on" : "", "aria-pressed": o.value === v.mode ? "true" : "false", "data-m": o.value,
        tip: segOk ? o.help : modeOk ? U.mode_cached_off : A.mode.why, disabled: segOk ? null : true,
        onclick: busy(async () => { if (o.value !== v.mode) after(await api(`businesses/${b.id}/p34-context/mode`, { body: { mode: o.value } })); }) }, o.label)));
    const act = (key, danger) => {
      const W = U[key] || {}, s = A[key] || {};
      const btn = h("button", { class: "btn sm" + (danger ? " ghost" : ""), "data-a": key, disabled: s.ok ? null : true, tip: s.ok ? W.tip : s.why,
        onclick: busy(async () => {
          const why = h("textarea", { rows: 2, class: "cy-cwhy", placeholder: U.why_placeholder, "aria-label": U.why_placeholder });
          const ok = await confirmAction({ title: W.confirm_title, text: W.confirm, okText: W.label, okTip: W.tip, danger, steer: false, extra: why });
          if (!ok) return;
          const w = why.value.trim();
          after(await api(`businesses/${b.id}/p34-context/${key}`, { body: w ? { why: w } : {} }));
        }) }, W.label);
      return s.ok ? btn : h("span", { class: "cy-refused", tip: s.why }, btn);
    };
    const kv = list => h("dl", { class: "kv cy-ckv" }, (list || []).map(r => [h("dt", null, r.label),
      h("dd", { title: r.tip || null, "data-k": r.key }, h("span", { class: r.copy ? "mono" : "" }, r.value), biz.lateChip?.(r.unsettled, v.unsettled),
        r.copy ? copyButton("", `Copy ${r.copy}`, () => r.copy, { cls: "btn sm ghost cy-copy", icon: "⧉" }) : null)]));
    put(ctxEl, h("h4", { style: { margin: "1rem 0 .3rem" }, tip: U.tip }, v.title),
      !v.context && !v.building ? h("p", { class: "small cy-cline", style: { margin: "0 0 .35rem" } }, h("b", null, v.line)) : null,
      v.context ? kv(v.context.rows) : null, v.building ? kv(v.building.rows) : null,
      h("p", { class: "small muted cy-crule", style: { margin: ".35rem 0 0" } }, h("b", null, `${R.rule}: `), v.next_rule),
      v.decision ? h("p", { class: "small cy-cdec", style: { margin: ".2rem 0 0" } }, h("b", null, `${v.decision.head}: `), v.decision.label) : null,
      ff, h("div", { class: "small muted", style: { margin: ".45rem 0 .2rem" } }, F ? U.mode_cached : U.mode), seg,
      h("div", { class: "cy-acts", style: { marginTop: ".5rem" } }, act("refresh", false), act("drop", true)),
      A.refresh && !A.refresh.ok && A.refresh.why ? h("div", { class: "cy-refusal" }, `${(U.refresh || {}).label}: ${A.refresh.why}`) : null);
  }

  drawHead(); drawList(); await drawMain(); drawSide();
  if (stale(nav)) return;
  box.append(head, h("div", { class: "cy-mgrid" }, listEl, main, side));
}

async function listMenus(b) {
  const want = Math.max(30, SHOWN.get(b.id) || 30);
  const l = await api(`businesses/${b.id}/menus?limit=${Math.min(want, 200)}`);
  for (let off = 200; off < want && l.older; off += 200) {
    const more = await api(`businesses/${b.id}/menus?limit=${Math.min(want - off, 200)}&offset=${off}`);
    l.menus = [...l.menus, ...more.menus];
    l.older = more.older;
  }
  return l;
}

function itemsCard(b, d, W, nav) {
  const st = ITEMS.get(d.id) || { open: false, offset: 0, q: "", sort: "profit", attempt: "", data: null };
  ITEMS.set(d.id, st);
  const body = h("div", { class: "mv-ibody" });
  const sum = h("summary", { tip: W.tip }, h("h3", null, W.label), h("span", { class: "small muted mv-isum" }, st.data ? st.data.source_label : W.summary));
  const card = h("details", { class: "card mv-items", open: st.open || null }, sum, body);
  let seq = 0;
  async function load() {
    const my = ++seq;
    const qs = new URLSearchParams({ offset: String(st.offset), limit: "50", q: st.q, sort: st.sort });
    if (st.attempt) qs.set("attempt", st.attempt);
    try {
      const r = await api(`menus/${encodeURIComponent(d.id)}/items?${qs}`);
      if (my !== seq || stale(nav)) return;
      st.data = r;
      if (typeof r.offset === "number") st.offset = r.offset;
      draw();
    } catch (e) {
      if (my !== seq || stale(nav)) return;
      if (e.status === 404 && st.attempt) { st.attempt = ""; return load(); }
      put(body, h("div", { class: "banner error" }, String(e.message || e)));
    }
  }
  function cell(v, v2, u, X) {
    const a = money(v, u);
    if (a === null) return h("td", { class: "num muted", title: X.unknown_tip }, X.unknown);
    return h("td", { class: "num" }, a, isNum(v2) ? `–${money(v2, u)}` : "");
  }
  function draw() {
    const X = st.data;
    if (!X) { put(body, h("div", { class: "mv-wait small muted" }, "…")); return; }
    sum.querySelector(".mv-isum").textContent = X.source_label || W.summary;
    const C = X.columns || {}, T = X.column_tips || {};
    const q = h("input", { type: "search", class: "mv-q", placeholder: X.search.placeholder, value: st.q, "aria-label": X.search.placeholder, tip: X.search.tip });
    q.addEventListener("input", debounce(() => { st.q = q.value.trim(); st.offset = 0; load(); }, 300));
    const sort = h("label", { class: "mv-f" }, h("span", { class: "mv-fl" }, X.sort_label),
      h("select", { class: "mv-sort", onchange: e => { st.sort = e.target.value; st.offset = 0; load(); } },
        X.sorts.map(o => h("option", { value: o.id, selected: o.id === X.sort || null }, o.label))));
    const att = X.attempts && X.attempts.length > 1 ? h("label", { class: "mv-f" }, h("span", { class: "mv-fl" }, X.attempt_label),
      h("select", { class: "mv-att", onchange: e => { st.attempt = e.target.value; st.offset = 0; load(); } },
        X.attempts.map(a => h("option", { value: a.id, selected: (X.attempt && a.id === X.attempt.id) || null }, a.label)))) : null;
    const P = X.pager, last = Math.min(X.offset + X.limit, X.total);
    const pager = X.total > X.limit ? h("div", { class: "row mv-pager" },
      h("button", { class: "btn sm ghost", tip: P.prev_tip, disabled: X.offset === 0 || null, onclick: () => { st.offset = Math.max(0, X.offset - X.limit); load(); } }, P.prev),
      h("span", { class: "small muted" }, P.range.replace("{a}", int(X.offset + 1)).replace("{b}", int(last)).replace("{n}", int(X.total))),
      h("button", { class: "btn sm ghost", tip: P.next_tip, disabled: last >= X.total || null, onclick: () => { st.offset = X.offset + X.limit; load(); } }, P.next)) : null;
    const dash = h("span", { class: "muted", title: X.no_prediction_tip }, X.no_prediction);
    const rows = X.rows.map(r => {
      const url = safeUrl(r.url);
      return h("tr", null,
        h("td", { class: "mv-offer" }, r.title ? h("div", { class: "mv-title" }, r.title) : null,
          h("button", { type: "button", class: "mono small mv-key mv-keybtn", tip: X.key_tip, onclick: guard(() => openKey(b, r.key)) }, r.key),
          r.line && X.lines ? lineChip(r.line, X.lines.words, guard(() => openLine(d, r))) : null),
        h("td", { class: "small" }, url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer", tip: X.link_tip }, X.link) : h("span", { class: "muted" }, X.unknown)),
        h("td", { class: "num" }, isNum(r.options) ? int(r.options) : h("span", { class: "muted", title: X.unknown_tip }, X.unknown),
          r.qty_range ? h("div", { class: "tiny muted" }, r.qty_range) : null),
        X.lines ? withTip(cell(r.unit_cost, r.unit_cost_max, X.unit, X), X.lines.words.cost_tip) : cell(r.unit_cost, r.unit_cost_max, X.unit, X),
        cell(r.unit_price, r.unit_price_max, X.unit, X),
        h("td", { class: "num" }, isNum(r.pred_qty) ? qty(r.pred_qty) : dash.cloneNode(true)),
        h("td", { class: "num" }, isNum(r.pred_profit) ? money(r.pred_profit, X.unit) : dash.cloneNode(true)),
        h("td", { class: "small" }, r.held ? h("span", { class: "badge s-gold", title: r.held_label }, X.held_word) : ""),
        h("td", { class: "small" }, r.in_portfolio ? h("a", { href: `#/b/${b.id}/portfolios?p=${r.in_portfolio.tid}`, tip: r.in_portfolio.tip }, r.in_portfolio.label) : ""));
    });
    const keys = ["offer", "link", "options", "cost", "price", "pred_qty", "pred_profit", "held", "portfolio"];
    const numeric = new Set(["options", "cost", "price", "pred_qty", "pred_profit"]);
    put(body,
      X.source_label ? h("p", { class: "cy-lbl mv-src" }, X.source_label) : null,
      X.lines ? h("p", { class: "small dim li-trace", title: X.lines.tip || null }, X.lines.label) : null,
      X.offers ? h("p", { class: "small dim mv-pred" }, X.predicted_label) : null,
      X.note ? h("p", { class: "small muted" }, X.note) : null,
      X.offers ? h("div", { class: "row mv-tools" }, q, sort, att, pager) : null,
      X.found_label ? h("p", { class: "small muted mv-found" }, X.found_label) : null,
      rows.length ? h("div", { class: "tablewrap mv-iwrap" }, h("table", { class: "t mv-itab" },
        h("thead", null, h("tr", null, keys.map(k => h("th", { class: numeric.has(k) ? "num" : null, title: T[k] || null }, C[k] || "")))),
        h("tbody", null, rows))) : null,
      X.empty ? h("div", { class: "mv-empty" }, h("b", null, X.empty.label), h("p", { class: "small dim" }, X.empty.text)) : null);
  }
  card.addEventListener("toggle", () => {
    if (card.open === st.open) return;
    st.open = card.open;
    if (card.open) { draw(); load(); }
  });
  if (st.open) { draw(); load(); }
  return card;
}

const withTip = (td, tip) => { if (tip) td.title = tip; return td; };

async function openLine(d, r) {
  const x = await api(`menus/${encodeURIComponent(d.id)}/lines?${new URLSearchParams({ key: r.key })}`);
  const W = x.lines.words;
  let close = null;
  close = modal(h("div", { class: "mv-dealbox" },
    h("h2", null, r.title || r.key), h("p", { class: "small mono muted" }, r.key),
    x.lines.label ? h("p", { class: "small dim", title: x.lines.tip || null }, x.lines.label) : null,
    h("h4", null, W.items_label), lineItemsTable(x.line, W, money, x.unit),
    h("div", { class: "mfoot" }, h("button", { class: "btn", onclick: () => close && close() }, W.close))), { wide: true });
}

function openKey(b, key) {
  return import("./business.js").then(m => {
    if (m.keyDrawer) return m.keyDrawer(b, key);
    location.hash = `#/b/${b.id}/catalog?table=catalog&q=${encodeURIComponent(key)}`;
  });
}

async function loadDetail(mid) {
  try { return await api(`menus/${encodeURIComponent(mid)}`); }
  catch (e) { if (e.status === 404 && !/unknown business/i.test(String(e.message || ""))) return null; throw e; }
}

function selectionCard(b, d) {
  const s = d.selection, a = d.attempts.find(x => x.id === s.attempt_id), cart = s.in_cart || {};
  const shown = s.rows.slice(0, 300);
  return h("div", { class: "card cy-sect" }, h("h3", null, "Selection", a ? h("span", { class: "small muted", style: { fontWeight: 500 } }, `attempt #${a.seq}`) : null),
    h("p", { class: "cy-lbl" }, `${int(s.n_selected)} of ${int(s.n_rows)} rows selected · predicted ${num(s.predicted_profit_sum)}`,
      isNum(cart.n) ? ` · in the cart ${int(cart.n)} · predicted ${num(cart.predicted)}` : ""),
    predictionNote(s.prediction_notice, b.id),
    shown.length ? h("div", { class: "tablewrap", style: { maxHeight: "420px" } }, h("table", { class: "t" },
      h("thead", null, h("tr", null, h("th", null, "Key"), h("th", { class: "num" }, "Qty"), h("th", { class: "num" }, "Profit"), h("th", null, "Held"))),
      h("tbody", null, shown.map(r => h("tr", null,
        h("td", { class: "mono small" }, h("a", { href: `#/b/${b.id}/catalog?table=catalog&q=${encodeURIComponent(r.key)}`, tip: "Look this key up in the unit catalogue" }, String(r.key))),
        h("td", { class: "num" }, num(r.qty)), h("td", { class: "num" }, num(r.profit)),
        h("td", { class: "small" }, r.held ? [h("span", { class: "badge s-gold" }, "held"), " ", h("span", { class: "muted" }, r.held_label)] : "")))))) : null,
    s.rows.length > shown.length ? h("p", { class: "small muted" }, `The first ${shown.length} of ${int(s.rows.length)} rows are shown.`) : null);
}

async function openFile(d, f) {
  fileModal(await api(`menus/${encodeURIComponent(d.id)}/file?name=${encodeURIComponent(f.name)}`));
}

export function fileModal(r) {
  const mdFile = /\.(md|markdown|txt)$/i.test(r.name);
  let close = null;
  close = modal(h("div", null, h("h2", null, r.name), h("p", { class: "small muted" }, `${kb(r.bytes)} · ${ago(r.modified)}`),
    mdFile ? h("div", { class: "md cy-filebody", html: md(r.text) }) : h("div", { class: "cy-filebody" }, h("pre", null, r.text)),
    h("div", { class: "mfoot" }, h("button", { class: "btn", tip: "Close this file", onclick: () => close && close() }, "Close"))), { wide: true });
}
