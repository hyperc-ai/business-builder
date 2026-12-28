import { api, h, onLeave } from "./core.js";

const EVENT = "hyperc-achievements-preferences";
const CHANNEL = "hyperc-achievements-preferences-v1";
const STORAGE = "hyperc-achievements-preferences-updated-v1";

export function renderAchievementsSettings(box) {
  const stop = new AbortController();
  let alive = true, known = false, saved = true, busy = false, channel = null;
  const input = h("input", { type: "checkbox", checked: true, disabled: true,
    "aria-label": "Show achievement interface", "aria-describedby": "achievements-display-status" });
  const status = h("p", { class: "hint", id: "achievements-display-status", "aria-live": "polite" }, "Loading your saved preference…");
  const retry = h("button", { class: "btn sm", type: "button", hidden: true, onclick: () => load() }, "Retry");
  box.replaceChildren(h("h3", null, "Achievements"),
    h("p", { class: "dim small" }, "Show the achievement drawer, badges, reveals and Service Record across Business Builder and Market Hub. Activity and progress keep being recorded when hidden."),
    h("label", { class: "switch" }, input, h("span", { class: "tr" }), h("span", null, "Show achievement interface")), status, retry);

  function draw(message = "") {
    input.checked = saved;
    input.disabled = busy || !known;
    retry.disabled = busy;
    if (message) status.textContent = message;
    else status.textContent = saved
      ? "Shown across Business Builder and Market Hub. Your choice is saved to your account."
      : "Hidden across Business Builder and Market Hub. Activity and progress continue.";
  }
  async function preferences(options = {}) {
    const controller = new AbortController();
    const cancel = () => controller.abort();
    stop.signal.addEventListener("abort", cancel, { once: true });
    const timeout = setTimeout(cancel, 4000);
    try {
      const value = await api("achievements/preferences", { ...options, signal: controller.signal });
      if (!value || value.enabled === false || value.available === false || value.unavailable || typeof value.show_achievements !== "boolean") throw Error("Preference unavailable");
      return value.show_achievements;
    } finally {
      clearTimeout(timeout);
      stop.signal.removeEventListener("abort", cancel);
    }
  }
  async function load() {
    if (!alive || busy) return;
    busy = true;
    draw(known ? "Checking your saved preference…" : "Loading your saved preference…");
    try {
      const value = await preferences();
      if (!alive) return;
      saved = value;
      known = true;
      retry.hidden = true;
      draw();
    } catch (_) {
      if (!alive) return;
      retry.hidden = false;
      draw("Achievement display settings are unavailable. Your saved choice has not changed. Try again.");
    } finally {
      busy = false;
      if (alive) { input.disabled = !known; retry.disabled = false; }
    }
  }
  function announce() {
    const detail = { updated_at: Date.now() };
    window.dispatchEvent(new CustomEvent(EVENT, { detail }));
    try {
      if (channel) { channel.postMessage(detail); return; }
    } catch (_) {  }
    try { localStorage.setItem(STORAGE, JSON.stringify(detail)); } catch (_) {  }
  }
  input.addEventListener("change", async () => {
    if (!known || busy || !alive) { input.checked = saved; return; }
    const requested = input.checked;
    busy = true;
    input.disabled = true;
    status.textContent = "Saving your preference…";
    retry.hidden = true;
    try {
      const value = await preferences({ method: "PATCH", body: { show_achievements: requested } });
      if (!alive) return;
      if (value !== requested) throw Error("Preference was not saved");
      saved = value;
      draw();
      announce();
    } catch (_) {
      if (alive) draw("The save could not be confirmed. Showing your last confirmed choice. Reload or try again.");
    } finally {
      busy = false;
      if (alive) input.disabled = false;
    }
  }, { signal: stop.signal });
  window.addEventListener(EVENT, () => load(), { signal: stop.signal });
  window.addEventListener("focus", () => load(), { signal: stop.signal });
  window.addEventListener("storage", event => { if (event.key === STORAGE) load(); }, { signal: stop.signal });
  try {
    channel = new BroadcastChannel(CHANNEL);
    channel.addEventListener("message", () => load());
  } catch (_) {  }
  const unleave = onLeave(dispose);
  function dispose() {
    if (!alive) return;
    alive = false;
    stop.abort();
    channel?.close();
    unleave();
  }
  return { ready: load(), dispose };
}
