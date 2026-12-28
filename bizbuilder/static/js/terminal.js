import { api, h, toast, setText, TOUCH, safeUrl } from "./core.js";

const CDN = "https://cdn.jsdelivr.net/npm/";
const XTERM = {
  css: { href: CDN + "@xterm/xterm@5.5.0/css/xterm.css", integrity: "sha384-8Xk9wy/gzEDUKrXtrmCFa2bBuK3BpjpDuL/p0SeKQX19Khl/M+lHOgD/CyYf7efP" },
  js: { src: CDN + "@xterm/xterm@5.5.0/lib/xterm.js", integrity: "sha384-M169f14mRZOXm3hD/v2Ti0ThIT/RnAQagXA9nlE15yHAtrW19gdePJh/HaTzUOe/" },
  fit: { src: CDN + "@xterm/addon-fit@0.10.0/lib/addon-fit.js", integrity: "sha384-iF+jqbuti4XlB64clWgFWYEscb+UnSRv3VgVikGYZu+otNFnSHr7y7NcKfBnGizn" },
};
const sleep = ms => new Promise(r => setTimeout(r, ms));

function addTag(tag, attrs) {
  return new Promise((resolve, reject) => {
    const el = document.createElement(tag);
    Object.assign(el, attrs);
    el.crossOrigin = "anonymous";
    el.onload = () => resolve(el);
    el.onerror = () => { el.remove(); reject(new Error(`${attrs.src || attrs.href} did not load`)); };
    document.head.appendChild(el);
  });
}

let xtermLoad = null;
export function loadXterm(timeoutMs = 5000) {
  if (window.Terminal && window.FitAddon) return Promise.resolve(true);
  if (!xtermLoad) {
    const load = Promise.all([addTag("link", { rel: "stylesheet", ...XTERM.css }), addTag("script", XTERM.js)])
      .then(() => addTag("script", XTERM.fit)).then(() => !!(window.Terminal && window.FitAddon));
    xtermLoad = Promise.race([load, sleep(timeoutMs).then(() => false)]).catch(() => false)
      .then(ok => { if (!ok) xtermLoad = null; return ok; });
  }
  return xtermLoad;
}

function plainRenderer() {
  const pre = h("pre", { class: "termpre", tabindex: "0", "aria-live": "polite" });
  const lines = [];
  let cur = "", carry = "";
  const MAX = 3000;
  const write = data => {
    data = carry + data; carry = "";
    const esc = data.lastIndexOf("\x1b");
    if (esc >= 0 && data.length - esc < 40 && !/[\x07@-~]/.test(data.slice(esc + 2))) { carry = data.slice(esc); data = data.slice(0, esc); }
    const re = /\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[([0-?]*)[ -/]*([@-~])|\x1b[ -/]*[0-~]|\r\n|[\r\n\b]|[\x00-\x08\x0b-\x1f\x7f]|[^\x00-\x1f\x7f\x1b]+/g;
    let m;
    while ((m = re.exec(data))) {
      const t = m[0];
      if (t === "\r\n" || t === "\n") { lines.push(cur); cur = ""; }
      else if (t === "\r") cur = "";
      else if (t === "\b") cur = cur.slice(0, -1);
      else if (m[2] === "A") { for (let i = +(m[1] || 1); i > 0 && lines.length; i--) cur = lines.pop(); }
      else if (m[2] === "K" && m[1] === "2") cur = "";
      else if (m[2] === "J" && (m[1] === "2" || m[1] === "3")) { lines.length = 0; cur = ""; }
      else if (t[0] !== "\x1b" && t.charCodeAt(0) >= 32) cur += t;
    }
    if (lines.length > MAX) lines.splice(0, lines.length - MAX);
    const stick = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
    pre.textContent = lines.concat([cur]).join("\n");
    if (stick) pre.scrollTop = pre.scrollHeight;
  };
  return { el: pre, write, focus: () => pre.focus({ preventScroll: true }), size: () => ({ cols: 100, rows: 30 }), fit() {}, dispose() {}, plain: true };
}

function xtermRenderer(onData) {
  const box = h("div", { class: "termxt" });
  const narrow = window.innerWidth < 600;
  const css = getComputedStyle(document.documentElement);
  const term = new window.Terminal({
    cursorBlink: true, scrollback: 3000, fontSize: narrow ? 12 : 13, convertEol: false,
    fontFamily: (css.getPropertyValue("--mono") || "monospace").trim(),
    theme: { background: "#05080d", foreground: "#e6e9ef", cursor: "#E9AF45", selectionBackground: "#344057" },
    linkHandler: { allowNonHttpProtocols: false, activate: (_e, uri) => { if (/^https?:\/\//i.test(uri)) window.open(uri, "_blank", "noopener,noreferrer"); } },
  });
  const fit = new window.FitAddon.FitAddon();
  term.loadAddon(fit);
  term.onData(onData);
  return {
    el: box, term, write: d => term.write(d), focus: () => term.focus(),
    open() { term.open(box); try { fit.fit(); } catch {  } },
    fit() { try { fit.fit(); } catch {  } },
    size: () => ({ cols: term.cols, rows: term.rows }), dispose: () => term.dispose(), plain: false,
  };
}

const KEYS = [["Enter", "\r", "Press Enter in the program"], ["Esc", "\x1b", "Press Escape (many prompts cancel or go back with it)"],
  ["Tab", "\t", "Press Tab"], ["↑", "\x1b[A", "Arrow up — move up in a menu"], ["↓", "\x1b[B", "Arrow down — move down in a menu"],
  ["Ctrl+C", "\x03", "Interrupt the program (usually cancels it)"]];

function shortUrl(u) {
  try { const x = new URL(u); const p = x.pathname.length > 28 ? x.pathname.slice(0, 26) + "…" : x.pathname; return x.host + p + (x.search ? "?…" : ""); }
  catch { return u.slice(0, 60); }
}

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch {  }
  const ta = h("textarea", { style: { position: "fixed", opacity: "0" } }, text);
  document.body.appendChild(ta); ta.select();
  let ok = false; try { ok = document.execCommand("copy"); } catch { ok = false; }
  ta.remove(); return ok;
}

export function openTerminal({ title = "Terminal", runtime, purpose, help = "", attach = null, onDone } = {}) {
  return new Promise(resolve => {
    let id = attach, after = 0, alive = true, closed = false, finished = null, renderer = null, ro = null;
    let reading = null;
    const onVis = () => { if (document.hidden && reading) reading.abort(); };
    document.addEventListener("visibilitychange", onVis);
    const status = h("span", { class: "termstate run" }, "starting…");
    const linksBox = h("div", { class: "termlinks", hidden: true });
    const note = h("div", { class: "termnote", hidden: true });
    const screen = h("div", { class: "termscreen" }, h("div", { class: "termwait" }, "Loading the terminal…"));
    const secret = purpose === "login";
    const paste = h("input", { type: secret ? "password" : "text", autocomplete: "off", spellcheck: "false", autocapitalize: "off",
      "aria-label": "Text to send to the program", placeholder: secret ? "Paste a code or key (hidden)" : "Type or paste, then Send" });
    const confirmBar = h("div", { class: "termconfirm", hidden: true });
    const helpEl = h("p", { class: "termhelp small dim", hidden: !help || null }, help);

    let chain = Promise.resolve(), pend = "", timer = null;
    const flush = () => {
      clearTimeout(timer); timer = null;
      if (!pend || !id) return chain;
      const data = pend; pend = "";
      return (chain = chain.then(() => api(`terminal/${id}/input`, { body: { data } }).catch(e => {
        if (e.status === 409 || e.status === 404) return;
        toast(`Terminal: ${e.message}`, "error");
      })));
    };
    const send = (data, now = false) => {
      if (!alive || closed) return chain;
      pend += data;
      if (now || pend.length > 512) return flush();
      clearTimeout(timer); timer = setTimeout(flush, 25);
      return chain;
    };
    const sendLine = () => { const v = paste.value; paste.value = ""; send(v + "\r", true); if (renderer && !TOUCH) renderer.focus(); };
    paste.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); sendLine(); } });

    const closeBtn = h("button", { class: "btn sm", tip: "Close this window — a program that is still running is stopped first", onclick: () => askClose() }, "Close");
    const box = h("div", { class: "termbox", role: "dialog", "aria-modal": "true", "aria-label": title },
      h("div", { class: "termhead" }, h("div", { class: "grow" }, h("b", null, title), " ", status), closeBtn),
      helpEl, linksBox, note, screen,
      h("div", { class: "termkeys" }, KEYS.map(([label, seq, tip]) => h("button", { class: "btn sm ghost", tip, onclick: () => { send(seq, true); if (renderer && !TOUCH) renderer.focus(); } }, label))),
      h("div", { class: "termpaste" }, paste,
        h("button", { class: "btn sm primary", tip: "Send this text to the program, then Enter", onclick: sendLine }, "Send")),
      confirmBar);
    const ov = h("div", { class: "termov" }, box);
    document.body.appendChild(ov);
    const prevFocus = document.activeElement;

    const setStatus = (text, cls) => { status.className = "termstate " + cls; status.textContent = text; };
    const renderLinks = raw => {
      const links = (raw || []).filter(u => safeUrl(u));
      if (!links.length || linksBox.dataset.n === String(links.length) + links[links.length - 1]) return;
      linksBox.dataset.n = String(links.length) + links[links.length - 1];
      linksBox.hidden = false;
      linksBox.replaceChildren(h("div", { class: "tiny muted" }, links.length > 1 ? "Links from the program — open them in your browser:" : "Link from the program — open it in your browser:"),
        ...links.map(u => h("div", { class: "termlink" },
          h("a", { href: u, target: "_blank", rel: "noopener noreferrer", class: "btn primary", tip: `Open ${u} in a new tab` }, "Open ", h("span", { class: "termurl" }, shortUrl(u)), " ↗"),
          h("button", { class: "btn sm", tip: "Copy the full address, e.g. to open it on another device", onclick: async ev => {
            const b = ev.currentTarget, ok = await copyText(u); setText(b, ok ? "Copied ✓" : "Copy failed");
          } }, "Copy"))));
    };

    const finish = r => {
      if (finished) return;
      alive = false; finished = r || { alive: false };
      const code = finished.exit_code;
      setStatus(code === null || code === undefined ? "ended" : code === 0 ? "finished" : `exited (code ${code})`, code === 0 ? "ok" : "end");
      const res = finished.result;
      if (res) { note.hidden = false; note.className = "termnote " + (res.ok ? "ok" : "bad"); note.textContent = res.message; }
      confirmBar.hidden = true;
      closeBtn.classList.add("primary");
      if (!TOUCH) closeBtn.focus();
      onDone && onDone(finished);
    };

    const teardown = () => {
      closed = true;
      if (reading) reading.abort();
      document.removeEventListener("visibilitychange", onVis);
      window.removeEventListener("resize", onResize);
      if (ro) ro.disconnect();
      if (renderer) renderer.dispose();
      ov.remove();
      if (prevFocus && prevFocus.focus) prevFocus.focus({ preventScroll: true });
      resolve(finished || { alive: false, closed: true });
    };
    const askClose = () => {
      if (!alive || !id) { if (id && !finished) api(`terminal/${id}`, { method: "DELETE" }).catch(() => {}); teardown(); return; }
      confirmBar.hidden = false;
      confirmBar.replaceChildren(h("span", { class: "grow small" }, "The program is still running. Stop it and close?"),
        h("button", { class: "btn sm danger", tip: "Stop the program and close this window", onclick: async () => {
          await flush(); try { await api(`terminal/${id}`, { method: "DELETE" }); } catch {  }
          finish({ alive: false, exit_code: null, result: null }); teardown();
        } }, "Stop and close"),
        h("button", { class: "btn sm ghost", tip: "Keep the program running", onclick: () => { confirmBar.hidden = true; } }, "Keep it open"));
    };

    let lastSize = "", sizeT = null;
    const pushSize = () => {
      if (!renderer || renderer.plain || !id || !alive) return;
      renderer.fit();
      const s = renderer.size(), key = `${s.cols}x${s.rows}`;
      if (key === lastSize) return;
      lastSize = key;
      chain = chain.then(() => api(`terminal/${id}/resize`, { body: s }).catch(() => {}));
    };
    const onResize = () => { clearTimeout(sizeT); sizeT = setTimeout(pushSize, 150); };
    window.addEventListener("resize", onResize);

    (async () => {
      const ok = await loadXterm();
      if (closed) return;
      renderer = ok ? xtermRenderer(d => send(d)) : plainRenderer();
      screen.replaceChildren(renderer.el);
      if (!ok) screen.prepend(h("div", { class: "termfallback tiny muted" }, "Simple view (the full terminal could not load) — type in the box below."));
      if (renderer.open) renderer.open();
      if (typeof ResizeObserver === "function") { ro = new ResizeObserver(onResize); ro.observe(screen); }
      if (!id) {
        try {
          const r = await api(`agents/${runtime}/terminal`, { body: { purpose, ...renderer.size() } });
          id = r.id;
          if (!help && r.help) { helpEl.textContent = r.help; helpEl.hidden = false; }
        } catch (e) {
          finish({ alive: false, exit_code: null, result: { ok: false, message: e.message } });
          setStatus("could not start", "end");
          return;
        }
      }
      if (closed) { api(`terminal/${id}`, { method: "DELETE" }).catch(() => {}); return; }
      pushSize();
      setStatus("running", "run");
      if (!TOUCH) renderer.focus();
      while (!closed) {
        if (document.hidden) { await sleep(1000); continue; }
        let r;
        try { reading = new AbortController(); r = await api(`terminal/${id}/read?after=${after}&wait=20`, { signal: reading.signal }); }
        catch (e) {
          if (e.name === "AbortError") continue;
          if (e.status === 404) { finish({ alive: false, exit_code: null, result: { ok: false, message: "This terminal was closed on the server." } }); break; }
          await sleep(1500); continue;
        }
        finally { reading = null; }
        if (closed) break;
        if (r.data) renderer.write(r.data);
        after = r.next;
        renderLinks(r.links);
        if (r.captured && note.hidden) { note.hidden = false; note.className = "termnote ok"; note.textContent = "Token captured and stored in the vault — it is never shown here."; }
        if (!r.alive && !r.data) { finish(r); break; }
      }
    })();
  });
}
