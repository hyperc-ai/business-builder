import { api, h, toast, busy, applyTip, sw, confirmAction, safeUrl } from "./core.js";

const PAIR_LINK = /^hyperc-browser-link:\/\/pair#[\w=&%.\-:/~+]+$/;
const POLL_MS = 2000;

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/browserlink.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/browserlink.css" }));
}

function put(el, ...kids) {
  el.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false && k !== ""));
}

export function detectedOs() {
  const ua = typeof navigator === "undefined" ? "" : `${(navigator.userAgentData && navigator.userAgentData.platform) || ""} ${navigator.platform || ""} ${navigator.userAgent || ""}`;
  if (/win/i.test(ua)) return "windows";
  if (/mac|iphone|ipad/i.test(ua)) return "macos";
  if (/linux|x11|cros/i.test(ua)) return "linux";
  return "";
}

function openPairing(link) {
  if (!PAIR_LINK.test(String(link || ""))) return false;
  const a = h("a", { href: link, rel: "noopener", style: { display: "none" } });
  document.body.appendChild(a);
  try { a.click(); } finally { a.remove(); }
  return true;
}

export function linkCard(view, { onSettings } = {}) {
  stylesheet();
  const card = h("div", { class: "card bl-card", id: "set-browser-link" });
  let pairing = null, pollT = 0;
  const stopPoll = () => { clearTimeout(pollT); pollT = 0; };
  const refresh = async () => {
    const r = await api("browser-link");
    if (r && r.settings && r.settings.title) draw(r.settings);
    else put(card);
  };
  const poll = () => {
    stopPoll();
    pollT = setTimeout(async () => {
      if (!card.isConnected) return stopPoll();
      let st = null;
      try { st = await api("browser-link/pair"); } catch {  }
      if (st && st.state === "open") return poll();
      pairing = null;
      if (st && st.words) toast(st.words, st.state === "paired" ? "success" : "info");
      try { await refresh(); } catch {  }
    }, POLL_MS);
  };
  const saveSetting = async patch => {
    try {
      const r = await api("settings", { body: patch });
      toast("Saved", "success");
      if (r && r.browser && r.browser.link) draw(r.browser.link);
      if (onSettings) onSettings(r);
    } catch (e) { toast(e.message, "error"); draw(view); }
  };
  const download = v => {
    const d = v.download || {}, systems = d.systems || [];
    const mine = systems.find(x => x.os === detectedOs()) || null;
    const others = systems.filter(x => x !== mine);
    const link = (x, cls) => safeUrl(x.href) ? h("a", { class: cls, href: x.href, target: "_blank", rel: "noopener noreferrer", "data-os": x.os }, cls ? x.button : x.label, cls ? null : " ↗") : null;
    return h("div", { class: "bl-download" },
      mine ? link(mine, "btn sm primary bl-dl") : null,
      others.length ? h("span", { class: "small muted bl-others" }, mine ? `${d.other}: ` : "", others.map((x, i) => [i ? " · " : "", link(x, "")])) : null);
  };
  const pairBox = v => {
    const p = v.pair || {}, st = p.state || {};
    const mac = detectedOs() === "macos" && p.label_mac;
    const connect = h("button", { class: "btn sm bl-pair", tip: (mac ? p.tip_mac : p.tip) || null, disabled: v.available ? null : true, onclick: busy(async () => {
      const r = await api("browser-link/pair", { body: {} });
      pairing = r;
      if (!mac) openPairing(r.link);
      try { await refresh(); } catch { draw(view); }
      poll();
    }) }, mac ? p.label_mac : p.label);
    const code = pairing && pairing.code ? pairing.code : "";
    const copy = code ? h("button", { class: "btn sm ghost bl-copy", onclick: async () => {
      try { await navigator.clipboard.writeText(code); toast(p.copied || "Copied", "success"); } catch {  }
    } }, p.copy) : null;
    const open = pairing && PAIR_LINK.test(String(pairing.link || "")) ? h("a", { class: "bl-open small", href: pairing.link, tip: p.open_tip || null }, p.open) : null;
    const codeBox = code ? h("div", { class: "bl-codebox" }, h("div", { class: "small dim" }, mac ? p.code_label_mac || p.code_label : p.code_label),
      h("div", { class: "row" }, h("code", { class: "bl-code", "data-code": code }, code), copy)) : null;
    return h("div", { class: "bl-pairbox" },
      mac ? h("div", { class: "row bl-pairrow" }, connect) : h("div", { class: "row bl-pairrow" }, connect, open),
      codeBox,
      mac && open ? h("div", { class: "row bl-pairrow" }, open) : null,
      !code && st.words && st.state !== "open" && st.state !== "none" ? h("p", { class: "small muted bl-pairstate" }, st.words) : null,
      code && st.words ? h("p", { class: "small muted bl-pairstate" }, st.words) : null);
  };
  const deviceRow = d => h("li", { class: "bl-device", "data-device": d.id },
    h("span", { class: "bl-dot " + (d.online ? (d.paused ? "paused" : "online") : "offline"), "aria-hidden": "true" }),
    h("span", { class: "bl-dname" }, h("b", null, d.name), d.os ? ` · ${d.os}` : "", d.version_line ? h("span", { class: "tiny muted" }, ` · ${d.version_line}`) : null),
    h("span", { class: "small muted bl-dline" }, d.line),
    h("button", { class: "btn sm ghost bl-disconnect", tip: d.disconnect_tip || null, onclick: busy(async () => {
      if (!(await confirmAction({ title: d.disconnect, text: d.confirm, okText: d.disconnect, danger: true, steer: false }))) return;
      const r = await api(`browser-link/devices/${encodeURIComponent(d.id)}`, { method: "DELETE" });
      if (r && r.settings) draw(r.settings);
    }) }, d.disconnect));
  const siteRow = s => h("li", { class: "bl-site", "data-site": s.site },
    h("div", { class: "bl-sitehead" }, h("b", null, s.site), h("span", { class: "small muted" }, ` · ${s.line}`),
      s.businesses && s.businesses.length ? h("span", { class: "tiny muted" }, ` · ${s.businesses.join(", ")}`) : null),
    s.limited ? h("div", { class: "tiny muted bl-limited" }, s.limited) : null,
    h("div", { class: "row bl-siteacts" }, (s.actions || []).map(a => h("button", { class: "btn sm" + (a.choice === "member" ? " primary" : " ghost"), "data-choice": a.choice, tip: a.tip || null, onclick: busy(async () => {
      if (a.warn && !(await confirmAction({ title: `${a.label}: ${s.site}`, text: a.warn, okText: a.label, steer: false }))) return;
      const r = await api("browser-link/sites", { body: { site: s.site, choice: a.choice } });
      if (r && r.said) toast(r.said, "success");
      if (r && r.settings) draw(r.settings);
    }) }, a.label))));
  const uploadRow = b => h("li", { class: "bl-upload", "data-business": b.business },
    h("div", null, h("b", null, b.name), h("span", { class: "small muted" }, ` · ${b.line}`)),
    (b.sites || []).map(s => h("div", { class: "small muted bl-uploadsite", "data-site": s.site }, `${s.site}: ${s.line}`)));
  const switches = v => (v.switches || []).map(x => x.options
    ? (() => {
      const sel = h("select", { class: "bl-select", "aria-label": x.label, "data-key": x.key, onchange: e => saveSetting({ [x.key]: e.target.value }) },
        x.options.map(o => h("option", { value: o.value, selected: o.value === x.value || null }, o.label)));
      if (x.tip) applyTip(sel, x.tip);
      return h("div", { class: "field bl-field" }, h("label", { tip: x.tip || null }, x.label), sel);
    })()
    : h("div", { class: "bl-switch", "data-key": x.key }, sw(x.label, !!x.value, val => saveSetting({ [x.key]: val }), x.tip)));
  const draw = v => {
    view = v;
    const sites = (v.sites && v.sites.rows) || [];
    put(card, h("h3", null, v.title),
      h("p", { class: "small dim bl-intro" }, v.intro),
      v.leaves ? h("p", { class: "tiny muted bl-leaves" }, v.leaves) : null,
      v.unavailable ? h("div", { class: "banner info bl-unavailable" }, h("div", { class: "grow" }, v.unavailable)) : null,
      v.seam ? h("p", { class: "tiny muted" }, v.seam) : null,
      v.download ? download(v) : null,
      v.pair ? pairBox(v) : null,
      (v.devices || []).length ? h("ul", { class: "bl-devices" }, v.devices.map(deviceRow)) : v.none ? h("p", { class: "small muted bl-none" }, v.none) : null,
      v.sites ? h("div", { class: "bl-sites" }, h("h4", null, v.sites.title),
        sites.length ? h("ul", null, sites.map(siteRow)) : h("p", { class: "small muted" }, v.sites.none)) : null,
      v.uploads && (v.uploads.rows || []).length ? h("div", { class: "bl-sites bl-uploads" }, h("h4", null, v.uploads.title),
        h("p", { class: "tiny muted" }, v.uploads.hint), h("ul", null, v.uploads.rows.map(uploadRow))) : null,
      v.switches ? h("div", { class: "bl-switches" }, switches(v)) : null);
  };
  draw(view);
  return card;
}

export function offerBanner(el, link) {
  stylesheet();
  const o = link && link.offer;
  if (!o || !o.text) { put(el); el.hidden = true; return; }
  el.hidden = false;
  put(el, h("div", { class: "banner info bl-offer" }, h("div", { class: "grow" }, o.text),
    safeUrl(o.href, { hash: true }) ? h("a", { class: "btn sm primary", href: o.href, tip: o.tip || null }, o.label) : null));
}

export function insteadButton(link) {
  const i = link && link.instead;
  if (!i || !safeUrl(i.url, { hash: true })) return null;
  return h("a", { class: "btn sm ghost bl-instead", href: i.url, tip: i.tip || null }, i.label);
}
