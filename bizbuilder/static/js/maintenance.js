import { api, h, toast, busy, PAGE, stale, confirmAction, onBus, lifecycle, debounce, ago, when, failed, editing,
  drafts, restoreDrafts, meterBar, int } from "./core.js";
import { confirmed } from "./confirmed.js";
import { bytes } from "./ops.js";
import { sheet } from "./sheet.js";

const CSS_V = "1";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/maintenance.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/maintenance.css" }));
}

const OPEN = new Map();
function kept(key, d) {
  if (OPEN.get(key)) d.open = true;
  d.addEventListener("toggle", () => OPEN.set(key, d.open));
  return d;
}

export async function renderMaintenance(main, params = new URLSearchParams()) {
  stylesheet();
  sheet("maintenance", CSS_V);
  const nav = PAGE.nav;
  const box = h("div", { class: "mt-page" }, h("div", { class: "loading" }, "Loading…"));
  main.appendChild(box);
  let v;
  try { v = await api("maintenance"); } catch (e) {
    if (stale(nav)) return;
    box.replaceChildren(h("div", { class: "banner error" }, String(e.message || e)));
    return;
  }
  if (stale(nav)) return;
  draw(box, v);
  if (params.has("past")) {
    const row = [...box.querySelectorAll(".mt-history li")].find(el => el.dataset.business === params.get("past"));
    (row || box.querySelector(".mt-history"))?.scrollIntoView({ block: "center" });
  }
  const life = lifecycle(box);
  const redraw = async () => {
    if (!life.alive() || stale(nav)) return;
    if (editing(box)) { soon(); return; }
    try {
      const nv = await api("maintenance");
      if (stale(nav) || !box.isConnected) return;
      const saved = drafts(box);
      const changed = [...box.querySelectorAll(".mt-settings input[data-changed]")];
      draw(box, nv);
      for (const el of changed) {
        const next = box.querySelector(`.mt-settings input[data-key="${el.dataset.key}"]`);
        if (next) { next.checked = el.checked; next.dataset.changed = "1"; }
      }
      restoreDrafts(box, saved);
    } catch (e) {  }
  };
  const soon = debounce(redraw, 700);
  life.on(onBus("state", ev => { if (ev && !ev.business_id && ["maintenance", "resources"].includes(ev.text)) soon(); }));
  life.every(15000, () => { if (box.querySelector(".mt-running")) soon(); });
}

function after(box, r) {
  if (r && r.said) toast(r.said, r.stuck_words ? "warn" : "success", r.stuck_words ? 10000 : 5000);
  if (r && r.proposals && r.title) draw(box, r);
}

function draw(box, v) {
  box.replaceChildren(
    head(box, v),
    disk(v.disk),
    proposalsCard(box, v.proposals, v.decided),
    pastMenusCard(box, v.past_menus || []),
    trashCard(box, v.trash),
    passesCard(v.passes),
    settingsCard(box, v.settings),
    manualCard(v.manual));
}

function head(box, v) {
  const st = v.status || {};
  const last = st.last;
  return h("div", { class: "card mt-head" },
    h("div", { class: "mt-headrow" },
      h("div", { class: "mt-headtext" }, h("h1", null, v.title), h("p", { class: "small dim" }, v.note)),
      h("button", { class: "btn primary", disabled: v.run.running || null, tip: v.run.tip,
        onclick: busy(async () => {
          try { after(box, await api("maintenance/run", { body: {} })); } catch (e) { failed(e); }
        }) }, v.run.label)),
    v.run.running ? h("p", { class: "small gold mt-running" }, v.run.running_words) : null,
    h("dl", { class: "kv mt-kv" },
      h("dt", null, st.last_label), h("dd", null, last ? [ago(last.started_at), " · ", last.trigger_words, " · ",
        h("span", { class: last.status === "failed" ? "neg" : "" }, last.summary || last.status_words)] : st.never),
      h("dt", null, st.next_words), h("dd", null, st.next_due || (st.next_at ? when(st.next_at) : "—"))));
}

const DATA_STATE = { ok: "ok", warn: "warn", full: "crit" };

function disk(d) {
  if (!d) return null;
  const bd = d.business_data;
  return h("div", { class: "card mt-disk" }, h("h3", null, d.title), h("p", { class: "small dim" }, d.note),
    bd ? h("div", { class: "mt-data", tip: bd.tip }, meterBar({ label: bd.label, right: bd.right,
      frac: typeof bd.pct === "number" ? bd.pct / 100 : 0, sub: bd.sub, state: DATA_STATE[bd.level] || "ok", cls: "lg" })) : null,
    (d.rows || []).map(r => h("div", { class: "mt-diskrow" },
      h("div", { class: "mt-bar", tip: r.line },
        h("i", { class: "app", style: { width: `${pct(r.app, r.total)}%` } }),
        h("i", { class: "other", style: { width: `${pct(r.other, r.total)}%` } })),
      h("div", { class: `small ${r.level === "critical" ? "neg" : r.level === "warn" ? "gold" : ""}` }, r.line))),
    d.largest_other_words ? h("p", { class: "tiny muted mt-wrap" }, d.largest_other_label, " ",
      d.largest_other_words) : null,
    d.database ? h("p", { class: "tiny muted" }, d.database.words) : null,
    d.tmp ? h("p", { class: "small gold mt-wrap" }, d.tmp) : null);
}

const pct = (a, t) => (t ? Math.max(0, Math.min(100, 100 * (a || 0) / t)) : 0);

function proposalItem(box, p) {
  const acts = (p.actions || []).map(a => h("button", {
    class: `btn sm${a.op === "apply" ? (a.danger ? " danger" : " primary") : " ghost"}`,
    disabled: a.refusal ? true : null, tip: a.refusal || a.tip,
    onclick: confirmed(a.confirm ? { title: p.title, text: a.confirm, okText: a.label, danger: !!a.danger,
      steer: false, okTip: a.tip } : null, async () => {
      const body = a.op === "apply" && p.plan_key ? { plan_key: p.plan_key } : {};
      try { after(box, await api(`maintenance/proposals/${p.id}/${a.op}`, { body })); } catch (e) { failed(e); }
    }) }, a.label));
  return h("li", { class: `mt-prop ${p.status}`, "data-id": p.id },
    h("div", { class: "mt-proptop" },
      h("span", { class: "badge plain" }, p.kind_words),
      p.business ? h("span", { class: "small" }, p.business) : null,
      h("span", { class: "tiny muted" }, p.status_words, " · ", p.by, " · ", ago(p.created_at))),
    h("div", { class: "mt-proptitle" }, p.title),
    h("div", { class: "small dim mt-wrap" }, p.why),
    p.risk ? h("div", { class: "tiny gold mt-wrap" }, p.risk) : null,
    p.bytes_words ? h("div", { class: "tiny" }, p.bytes_words) : null,
    p.robot_words ? h("div", { class: "tiny muted mt-wrap" }, p.robot_words) : null,
    p.wait ? h("div", { class: "tiny gold" }, p.wait) : null,
    p.refusal ? h("div", { class: "tiny neg mt-wrap" }, p.refusal) : null,
    p.said && p.status !== "open" ? h("div", { class: "tiny mt-wrap" }, p.said) : null,
    acts.length ? h("div", { class: "row mt-acts" }, acts) : null);
}

function proposalsCard(box, P, D) {
  const items = (P && P.items) || [];
  const dec = (D && D.items) || [];
  return h("div", { class: "card mt-props" }, h("h3", null, P.title),
    items.length ? h("ul", { class: "mt-list" }, items.map(p => proposalItem(box, p))) : h("p", { class: "small muted" }, P.none),
    dec.length ? kept("decided", h("details", { class: "mt-decided" }, h("summary", { class: "small" }, D.title),
      h("ul", { class: "mt-list" }, dec.map(p => proposalItem(box, p))))) : null);
}

function pastMenusCard(box, rows) {
  const eligible = rows.filter(r => !r.refusal);
  const button = (items, scope, mode, label) => h("button", {
    class: "btn sm " + (mode === "permanent" ? "danger" : "ghost"),
    onclick: busy(async () => {
      const targets = items.map(r => ({ business_id: r.target, version: r.version, scope }));
      const body = { targets, mode };
      try {
        const p = await api("maintenance/history/preview", { body });
        if (!box.isConnected) return;
        if (!await confirmAction({ title: label + "?", text: p.confirm, okText: p.action, danger: true, steer: false })) return;
        after(box, await api("maintenance/history/apply", { body: { ...body, plan_key: p.plan_key } }));
      } catch (e) {
        failed(e);
        if (box.isConnected) draw(box, await api("maintenance"));
      }
    })
  }, label);
  const actions = (items, scope, suffix) => h("div", { class: "row mt-acts" },
    button(items, scope, "trash", "Move " + suffix + " to trash"),
    button(items, scope, "permanent", "Delete " + suffix + " permanently"));
  const total = eligible.reduce((n, r) => n + r.bytes, 0);
  const count = eligible.every(r => r.count != null) ? eligible.reduce((n, r) => n + r.count, 0) : null;
  return h("div", { class: "card mt-history" },
    h("h3", null, "Past menus"),
    h("p", { class: "small dim" }, "History used by P34. Sizes cover whole tables. Moving menus to Trash may leave disk space in use. Permanent deletion skips Trash."),
    rows.length ? h("ul", { class: "mt-list" }, rows.map(r =>
      h("li", { class: "mt-tr", "data-business": r.target },
        h("div", { class: "mt-trname" }, h("b", null, r.label), r.archived ? " · Archived" : "",
          " · ", h("a", { href: "#/b/" + r.target + "/history_menus" }, "History")),
        r.refusal ? h("span", { class: "small gold" }, r.refusal) : [
          h("div", { class: "small dim" }, r.count == null ? "Count on review" : int(r.count) + " past menus",
            " · ", bytes(r.bytes), r.sent != null ? " · " + int(r.sent) + " in next fit window" : "",
            r.marked ? " · " + (r.marked === "all" ? "All" : int(r.marked)) + " marked" : ""),
          r.marked && r.marked !== "all" ? actions([r], "marked", "marked menus") : null,
          actions([r], "all", "all past menus")
        ]))) : h("p", { class: "small muted" }, "No past menus."),
    eligible.length > 1 ? h("div", { class: "mt-acts" },
      h("b", null, int(eligible.length) + " eligible businesses · " + bytes(total),
        count != null ? " · " + int(count) + " past menus" : ""),
      actions(eligible, "all", "all past menus across businesses")) : null);
}

function trashCard(box, T) {
  const es = T.entries || [];
  return h("div", { class: "card mt-trash" }, h("h3", null, T.title), h("p", { class: "small dim" }, T.note),
    es.length ? h("ul", { class: "mt-list" }, es.map(e => h("li", { class: "mt-tr" },
      h("div", { class: "mt-trname" }, h("b", null, e.label), e.was ? h("span", { class: "tiny muted" }, " · ", e.was) : null),
      h("div", { class: "tiny muted" }, e.bytes_words, " · ", ago(e.deleted_at), " · ", T.due_words, " ", when(e.due_at)),
      h("button", { class: "btn sm danger", tip: e.tip, onclick: confirmed({ title: e.label_delete, text: e.confirm, okText: e.label_delete, danger: true, steer: false }, async () => {
        try { after(box, await api(`maintenance/trash/${encodeURIComponent(e.name)}/delete`, { body: {} })); } catch (x) { failed(x); }
      }) }, e.label_delete)))) : h("p", { class: "small muted" }, T.none),
    T.empty ? h("div", { class: "row" }, h("span", { class: "small" }, T.total_words),
      h("button", { class: "btn sm danger", tip: T.empty.tip, onclick: confirmed({ title: T.empty.label, text: T.empty.confirm, okText: T.empty.label, danger: true, steer: false }, async () => {
        try { after(box, await api("maintenance/trash/empty", { body: { names: T.empty.names || [] } })); } catch (x) { failed(x); }
      }) }, T.empty.label)) : null);
}

function passesCard(P) {
  const items = (P && P.items) || [];
  return h("div", { class: "card mt-passes" }, h("h3", null, P.title),
    items.length ? h("ul", { class: "mt-list" }, items.map(p => h("li", { class: "mt-pass" },
      h("div", { class: "small" }, h("b", null, `#${p.id}`), " · ", p.trigger_words, " · ", ago(p.started_at), " · ",
        h("span", { class: p.status === "failed" ? "neg" : p.status === "running" ? "gold" : "" }, p.status_words)),
      p.summary ? h("div", { class: "tiny dim mt-wrap" }, p.summary) : null,
      p.research_words ? h("div", { class: "tiny muted mt-wrap" }, p.research_words) : null))) : h("p", { class: "small muted" }, P.none));
}

function settingsCard(box, S) {
  const vals = { ...S.values };
  const inputs = {};
  const field = f => {
    let el;
    if (f.kind === "choice") {
      el = h("select", { "data-draft": f.key }, f.choices.map(c => h("option", { value: String(c.value), selected: String(vals[f.key]) === String(c.value) || null }, c.label)));
    } else if (f.kind === "bool") {
      el = h("input", { type: "checkbox", checked: !!vals[f.key], "data-key": f.key,
        onchange: () => { el.dataset.changed = "1"; } });
      return h("label", { class: "switch mt-field", tip: f.tip }, inputs[f.key] = el, h("span", { class: "tr" }), h("span", null, f.label));
    } else if (f.kind === "text") {
      el = h("textarea", { "data-draft": f.key, rows: 3, maxlength: f.max, placeholder: f.placeholder || "" });
      el.value = vals[f.key] || "";
    } else {
      el = h("input", { type: "number", "data-draft": f.key, min: f.min, max: f.max, step: f.step, value: vals[f.key] });
    }
    inputs[f.key] = el;
    return h("div", { class: `field mt-field${f.kind === "text" ? " wide" : ""}` }, h("label", null, f.label), el, h("div", { class: "hint" }, f.tip));
  };
  const save = busy(async () => {
    const body = {};
    for (const f of S.fields) {
      const el = inputs[f.key];
      body[f.key] = f.kind === "bool" ? el.checked : f.kind === "text" ? el.value : Number(el.value);
    }
    try { after(box, await api("maintenance/settings", { body })); } catch (e) { failed(e); }
  });
  return h("div", { class: "card mt-settings" }, h("h3", null, S.title),
    h("div", { class: "mt-fields" }, S.fields.map(field)),
    h("div", { class: "row" }, h("button", { class: "btn sm primary", tip: S.save_tip, onclick: save }, S.save)));
}

function manualCard(M) {
  if (!M) return null;
  return h("div", { class: "card mt-manual" }, kept("manual", h("details", null,
    h("summary", { class: "small", tip: M.tip }, M.title), h("pre", { class: "mt-pre" }, M.text))));
}

export async function renderSettingsCard(box) {
  stylesheet();
  sheet("maintenance", CSS_V);
  const nav = PAGE.nav;
  let s;
  try { s = await api("maintenance/summary"); } catch (e) { return; }
  if (stale(nav)) return;
  box.replaceChildren(h("div", { class: "card mt-summary" }, h("h3", null, s.title),
    h("p", { class: "small dim" }, s.note),
    h("p", { class: "small" }, s.line),
    h("p", { class: "small" }, s.open_words),
    h("a", { class: "btn sm", href: s.url }, s.link_label)));
}
