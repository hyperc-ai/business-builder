
const SCOPE = self.registration.scope;
const ICON = new URL("../static/bot/icon.svg", self.location.href).href;

self.addEventListener("install", () => { self.skipWaiting(); });
self.addEventListener("activate", event => { event.waitUntil(self.clients.claim()); });

function text(v, max) {
  return (v === null || v === undefined ? "" : String(v)).slice(0, max);
}

function target(url) {
  let hash = "";
  try {
    const u = new URL(String(url || ""), SCOPE);
    const m = /^#c=([A-Za-z0-9_-]{1,64})$/.exec(u.hash || "");
    hash = m ? `#c=${m[1]}` : "";
    if (u.origin === new URL(SCOPE).origin && u.pathname.startsWith(new URL(SCOPE).pathname)) return u.origin + u.pathname + hash;
  } catch {  }
  return SCOPE + hash;
}

self.addEventListener("push", event => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch { d = { body: event.data ? event.data.text() : "" }; }
  if (!d || typeof d !== "object") d = {};
  const title = text(d.title, 80) || "HyperC Bot";
  const tag = text(d.tag, 64);
  const opts = { body: text(d.body, 200), icon: ICON, badge: ICON, data: { url: target(d.url) } };
  if (tag) { opts.tag = tag; opts.renotify = true; }
  event.waitUntil(self.registration.showNotification(title, opts));
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const url = target(event.notification.data && event.notification.data.url);
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const c of wins) {
      if (c.url.startsWith(SCOPE)) {
        try { await c.focus(); } catch {  }
        c.postMessage({ type: "hcb-bot-open", url });
        return;
      }
    }
    await self.clients.openWindow(url);
  })());
});
