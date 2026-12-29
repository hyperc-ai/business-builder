import { api, h, toast, busy, applyTip, sw, safeUrl } from "./core.js";

const POLL_MS = 4000;

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/picturesettings.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/picturesettings.css" }));
}

export function put(el, ...kids) {
  el.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false && k !== ""));
}

export function link(label, url, cls = null) {
  const u = safeUrl(url, { hash: true });
  if (!u || !label) return null;
  return u.startsWith("#") ? h("a", { class: cls, href: u }, label)
    : h("a", { class: cls, href: u, target: "_blank", rel: "noopener noreferrer" }, label, " ↗");
}

export function picturesCard() {
  stylesheet();
  const card = h("div", { class: "card pc-card", id: "set-pictures" });
  const compare = h("div", { class: "pc-compare" });
  let compareFor = "";
  const inUse = () => { const a = document.activeElement; return !!a && a !== document.body && card.contains(a) && /^(input|select|textarea)$/i.test(a.tagName); };

  const draw = v => {
    const off = v.member ? null : true;
    const save = async patch => {
      try { await api("settings", { body: patch }); toast(v.saved, "success"); draw(await api("settings/pictures")); }
      catch (e) { toast(e.message, "error"); draw(v); }
    };
    const field = (spec, input, ...more) => {
      if (spec.tip) applyTip(input, spec.tip);
      return h("div", { class: "field" }, h("label", { tip: spec.tip || null }, spec.label), input, more);
    };
    const number = spec => {
      const i = h("input", { type: "number", min: spec.min, max: spec.max, step: spec.step, value: spec.value, disabled: off,
        "aria-label": spec.label, "data-key": spec.key, onchange: () => save({ [spec.key]: +i.value }) });
      return field(spec, i);
    };

    const step = x => h("li", { class: "pc-step", "data-state": x.state },
      h("span", { class: `badge ${{ done: "s-green", todo: "s-amber", look: "s-amber" }[x.state] || "s-grey"}` }, x.state_label),
      h("div", { class: "pc-steptext" }, h("div", null, x.title),
        x.text ? h("div", { class: "tiny muted" }, x.text) : null,
        (x.links || []).map(l => h("div", { class: "small" }, link(l.label, l.url)))));

    const k = v.key;
    const keyInput = h("input", { type: "password", class: "pc-key", placeholder: k.placeholder, autocomplete: "off", "aria-label": k.label, disabled: off });
    const keyBox = field(k, h("div", { class: "row" }, h("div", { class: "grow" }, keyInput),
      h("button", { class: "btn sm pc-keysave", tip: k.tip, disabled: off, onclick: busy(async () => {
        const r = await api("settings/pictures/key", { body: { key: keyInput.value } });
        toast(r.said, r.open ? "info" : "success");
        draw(r.pictures);
      }) }, k.save),
      k.ask ? h("button", { class: "btn sm ghost pc-ask", tip: k.ask_tip, disabled: off, onclick: busy(async () => {
        const r = await api("settings/pictures/ask", { body: {} });
        toast(r.said, r.ok ? "success" : "error");
        draw(r.pictures);
      }) }, k.ask) : null),
      k.line ? h("div", { class: "hint pc-keyline" }, k.line) : null,
      k.warn ? h("div", { class: "banner warn pc-keywarn" }, h("div", { class: "grow" }, k.warn), link(k.warn_link, k.url)) : null);

    const l = v.limits;
    const limits = h("div", { class: "pc-limits" }, h("h4", null, l.title),
      h("div", { class: "grid g2" }, number(l.business), number(l.install)),
      h("p", { class: "small pc-enough" }, l.line),
      h("p", { class: "tiny muted" }, [l.today, l.raised].filter(Boolean).join(" ")));

    const m = v.models;
    const model = x => h("li", { class: "pc-model" + (x.chosen ? " chosen" : ""), "data-model": x.id },
      h("div", { class: "pc-mname" }, h("b", null, x.label), x.good ? h("div", { class: "tiny muted" }, x.good) : null,
        h("div", { class: "tiny" }, h("span", { class: "pc-trains", "data-trains": x.trains }, x.trains_label),
          x.source ? [" · ", link(m.source, x.source)] : null, x.open_label ? ` · ${x.open_label}` : "")),
      h("div", { class: "pc-price" }, x.price_label),
      x.chosen ? h("span", { class: "chip on" }, m.chosen)
        : h("button", { class: "btn sm pc-use", disabled: off, "aria-label": `${m.choose}: ${x.label}`, onclick: busy(() => save({ [m.key]: x.id })) }, m.choose));
    const other = h("input", { type: "text", class: "pc-other", placeholder: m.other.placeholder, autocomplete: "off", spellcheck: "false", "aria-label": m.other.label, disabled: off });
    const models = h("div", { class: "pc-models" }, h("h4", { tip: m.tip }, m.title),
      h("ul", null, m.rows.map(model)),
      h("p", { class: "tiny muted" }, [m.look, m.read].filter(Boolean).join(" ")),
      field(m.other, h("div", { class: "row" }, h("div", { class: "grow" }, other),
        h("button", { class: "btn sm pc-otheruse", disabled: off, onclick: busy(async () => { if (other.value.trim()) await save({ [m.key]: other.value.trim() }); }) }, m.other.save))));

    const c = v.cutout;
    const cut = h("input", { type: "text", value: c.value, autocomplete: "off", spellcheck: "false", "aria-label": c.label, "data-key": c.key, disabled: off,
      onchange: () => save({ [c.key]: cut.value.trim() }) });
    const size = h("select", { "aria-label": v.size.label, "data-key": v.size.key, disabled: off, onchange: e => save({ [v.size.key]: e.target.value }) },
      v.size.options.map(o => h("option", { value: o.value, selected: o.value === v.size.value || null }, o.label)));
    const checkSwitch = sw(v.check.label, v.check.value, x => save({ [v.check.key]: x }), v.check.tip);
    if (off) checkSwitch.querySelector("input").disabled = true;

    put(card, h("h3", null, v.title),
      h("p", { class: "small dim" }, v.intro),
      v.note ? h("p", { class: "small muted" }, v.note) : null,
      h("h4", null, v.steps.title), h("ol", { class: "pc-steps" }, v.steps.rows.map(step)),
      keyBox, limits, models,
      h("div", { class: "grid g3" },
        field(c, cut, h("div", { class: "hint" }, [c.name, c.price_label, c.trains_label].filter(Boolean).join(" · "))),
        field(v.size, size), number(v.parallel)),
      h("div", { class: "pc-check", "data-key": v.check.key }, checkSwitch),
      v.try ? compare : null);
    const now = JSON.stringify(v.try || null);
    if (v.try && now !== compareFor) { compareFor = now; compareBox(compare, v.try, card); }
  };
  card.ready = api("settings/pictures").then(v => {
    draw(v);
    api("settings/pictures?fresh=1").then(x => { if (!inUse()) draw(x); }).catch(() => {  });
  });
  return card;
}

function compareBox(el, t, card) {
  const select = (label, options, value) => h("select", { "aria-label": label }, options.map(o => h("option", { value: o.id, selected: o.id === value || null }, o.label || o.name)));
  const biz = select(t.business, t.businesses, t.businesses[0].id);
  const a = select(t.title, t.models, t.models[0].id), b = select(t.with, t.models, (t.models[1] || t.models[0]).id);
  const said = h("p", { class: "small pc-tryprice", role: "status" });
  const acts = h("div", { class: "row pc-tryacts" }), out = h("div", { class: "pc-tryout" });
  let asked = 0, poll = 0;
  const show = v => {
    clearTimeout(poll);
    put(out, h("p", { class: "small", role: "status" }, `${v.business.name}. ${v.said}`),
      h("div", { class: "pc-pairs" }, h("div", { class: "pc-pair pc-head tiny muted" }, h("span", null, t.own), v.models.map(m => h("span", null, m.label))),
        v.rows.map(r => h("div", { class: "pc-pair" }, picture(r.own, t.own),
          r.made.map((x, i) => x.image ? picture(x.image, v.models[i].label)
            : h("span", { class: "tiny muted pc-none" }, x.why || (v.left ? "…" : "—")))))));
    if (v.left) poll = setTimeout(async () => { if (card.isConnected) try { show(await api("settings/pictures/compare")); } catch {  } }, POLL_MS);
  };
  const price = async () => {
    const n = ++asked;
    put(acts); put(said, t.wait);
    try {
      const p = await api(`settings/pictures/compare?${new URLSearchParams({ business: biz.value, a: a.value, b: b.value })}`);
      if (n !== asked) return;
      put(said, p.text);
      put(acts, h("button", { class: "btn sm pc-trygo", tip: p.tip, onclick: busy(async () => {
        const r = await api("settings/pictures/compare", { body: { business: biz.value, models: [a.value, b.value], n: p.n, usd: p.usd } });
        toast(r.toast, "success");
        put(acts); put(said);
        show(r);
      }) }, p.go));
    } catch (e) { if (n === asked) put(said, e.message); }
  };
  for (const s of [biz, a, b]) s.addEventListener("change", price);
  put(el, h("h4", null, t.title), h("p", { class: "tiny muted" }, t.text),
    h("div", { class: "row pc-tryrow" }, biz, a, h("span", { class: "small" }, t.with), b,
      h("button", { class: "btn sm ghost pc-tryask", onclick: busy(price) }, t.ask),
      t.show ? h("button", { class: "btn sm ghost pc-tryshow", onclick: busy(async () => show(await api("settings/pictures/compare"))) }, t.show) : null),
    said, acts, out);
}

function picture(x, alt) {
  const why = x.state === "rejected" ? x.why : "";
  return h("span", { class: "pc-pic" + (why ? " no" : "") },
    h("a", { href: x.url, target: "_blank", rel: "noopener" }, h("img", { src: x.thumb, alt: x.alt || alt, loading: "lazy" })),
    why ? h("span", { class: "tiny" }, why) : null);
}
