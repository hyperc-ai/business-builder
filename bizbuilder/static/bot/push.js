
import { S, api, h, emit, errorWords, toast } from "./util.js";
import { t, lang } from "./i18n.js";

const ID_KEY = "hcb.bot.push.id";
const ASKED_KEY = "hcb.bot.push.asked";

const ls = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {  } },
  del(k) { try { localStorage.removeItem(k); } catch {  } },
};

export const native = () => (window.HyperCBotNative && typeof window.HyperCBotNative === "object" ? window.HyperCBotNative : null);
export const webPushSupported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window && window.isSecureContext !== false;
export const isIOS = () => /iPad|iPhone|iPod/.test(navigator.userAgent || "") || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
export function standalone() {
  try { return matchMedia("(display-mode: standalone)").matches || navigator.standalone === true; } catch { return false; }
}
export const needsHomeScreen = () => !native() && isIOS() && !("PushManager" in window) && !standalone();

export const swUrl = () => new URL("sw.js", location.href).href;
export const swScope = () => new URL("./", location.href).href;

let regP = null;
export function registerSW() {
  if (!("serviceWorker" in navigator)) return Promise.resolve(null);
  if (!regP) {
    regP = navigator.serviceWorker.register(swUrl(), { scope: swScope() }).catch(e => {
      regP = null;
      console.warn("service worker", e && e.message ? e.message : e);
      return null;
    });
  }
  return regP;
}

export function state() {
  const settingOn = !(S.boot && S.boot.settings && (S.boot.settings.push === false || S.boot.settings["bot.push"] === false));
  if (native()) return ls.get(ID_KEY) && settingOn ? "native" : "off";
  if (needsHomeScreen()) return "ios";
  if (!webPushSupported()) return "unsupported";
  if (Notification.permission === "denied") return "denied";
  return Notification.permission === "granted" && ls.get(ID_KEY) && settingOn ? "on" : "off";
}

function b64ToBytes(s) {
  const pad = "=".repeat((4 - (s.length % 4)) % 4);
  const raw = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, c => c.charCodeAt(0));
}

async function vapidKey() {
  const k = S.boot && S.boot.push && S.boot.push.vapid_key;
  if (k) return String(k);
  try {
    const c = await api("bot/push/config");
    if (c && c.vapid_key) { if (S.boot) S.boot.push = { ...(S.boot.push || {}), vapid_key: c.vapid_key }; return String(c.vapid_key); }
  } catch {  }
  return "";
}

async function register(body) {
  const r = await api("bot/push/register", { body: { ...body, lang: lang() } });
  const id = r && (r.id || r.device_id || (r.device && (r.device.id || r.device.device_id)));
  if (id) ls.set(ID_KEY, String(id));
  else ls.set(ID_KEY, "1");
  return r;
}

async function saveSetting(on) {
  try {
    await api("bot/settings", { body: { push: !!on } });
    if (S.boot) S.boot.settings = { ...(S.boot.settings || {}), push: !!on };
  } catch {  }
}

export async function enable() {
  const nat = native();
  if (nat && typeof nat.registerPush === "function") {
    await saveSetting(true);
    await nat.registerPush();
    return "pending";
  }
  if (needsHomeScreen()) return "ios";
  if (!webPushSupported()) return "unsupported";
  let perm = Notification.permission;
  if (perm === "default") perm = await Notification.requestPermission();
  if (perm !== "granted") return "denied";
  const key = await vapidKey();
  if (!key) throw new Error(t("notif_unsupported"));
  const reg = await registerSW();
  if (!reg) throw new Error(t("notif_unsupported"));
  await navigator.serviceWorker.ready;
  let sub = await reg.pushManager.getSubscription();
  if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(key) });
  await register({ platform: "webpush", subscription: sub.toJSON() });
  await saveSetting(true);
  return "on";
}

export async function disable({ quiet = false, keepSetting = false } = {}) {
  const id = ls.get(ID_KEY);
  let endpoint = "";
  try {
    const reg = "serviceWorker" in navigator ? await navigator.serviceWorker.getRegistration(swScope()) : null;
    const sub = reg && reg.pushManager ? await reg.pushManager.getSubscription() : null;
    if (sub) { endpoint = sub.endpoint || ""; await sub.unsubscribe().catch(() => false); }
  } catch {  }
  try {
    if (id && id !== "1") await api("bot/push/unregister", { body: { device_id: id } });
    else if (quiet && (id || endpoint)) await api("bot/push/unregister", { body: {} });
  } catch (e) {
    if (!quiet) throw e;
  } finally {
    ls.del(ID_KEY);
  }
  if (!keepSetting && !quiet) await saveSetting(false);
}

export async function signOut() { await disable({ quiet: true, keepSetting: true }); }

window.hypercBotPushToken = async (arg = {}) => {
  const token = arg && typeof arg.token === "string" ? arg.token : "";
  if (!token) return false;
  const nat = native();
  const platform = String((arg && arg.platform) || (nat && nat.platform) || "");
  if (!["apns", "fcm"].includes(platform)) return false;
  try { await register({ platform, token }); emit("push", "on"); return true; }
  catch (e) { toast(t("notif_failed", { detail: errorWords(e) })); return false; }
};

export function setBadge(n) {
  const v = Math.max(0, Number(n) || 0);
  const nat = native();
  if (nat && typeof nat.setBadge === "function") { try { nat.setBadge(v); } catch {  } return; }
  try {
    if (navigator.setAppBadge) (v ? navigator.setAppBadge(v) : navigator.clearAppBadge()).catch(() => null);
  } catch {  }
}

export async function init() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.addEventListener("message", e => {
      const d = e.data;
      if (d && typeof d === "object" && d.type === "hcb-bot-open" && typeof d.url === "string") emit("open-url", d.url);
    });
    registerSW();
  }
  const settingOn = !(S.boot && S.boot.settings && (S.boot.settings.push === false || S.boot.settings["bot.push"] === false));
  if (!settingOn) return;
  const nat = native();
  if (nat) {
    if (ls.get(ID_KEY) && typeof nat.registerPush === "function") { try { await nat.registerPush(); } catch {  } }
    return;
  }
  if (!webPushSupported() || Notification.permission !== "granted" || !ls.get(ID_KEY)) return;
  try {
    const reg = await registerSW();
    if (!reg) return;
    await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) {
      const key = await vapidKey();
      if (!key) return;
      sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(key) });
      await register({ platform: "webpush", subscription: sub.toJSON() });
    }
  } catch (e) { console.warn("push refresh", e && e.message ? e.message : e); }
}

export function maybeOfferChip() {
  const box = document.getElementById("chips");
  if (!box || box.querySelector(".push-chip") || ls.get(ASKED_KEY)) return;
  const st = state();
  if (st === "on" || st === "native" || st === "denied" || st === "unsupported") return;
  const done = () => { ls.set(ASKED_KEY, String(Date.now())); wrap.remove(); };
  const x = h("button", { class: "chip small", type: "button", "aria-label": t("dismiss"), title: t("dismiss") }, "✕");
  x.addEventListener("click", done);
  let main;
  if (st === "ios") {
    main = h("div", { class: "chip small ios-hint", role: "note" }, t("ios_hint"));
  } else {
    main = h("button", { class: "chip small", type: "button" }, t("notif_chip"));
    main.addEventListener("click", async () => {
      done();
      try {
        const r = await enable();
        toast(r === "denied" ? t("notif_denied") : r === "unsupported" ? t("notif_unsupported") : r === "ios" ? t("ios_hint") : t("notif_on"));
      } catch (e) { toast(t("notif_failed", { detail: errorWords(e) })); }
      emit("push", state());
    });
  }
  const wrap = h("div", { class: "chips push-chip" }, main, x);
  box.appendChild(wrap);
}
