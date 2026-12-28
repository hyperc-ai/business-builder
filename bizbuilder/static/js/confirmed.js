import { busyButton, confirmAction } from "./core.js";

export const confirmed = (spec, fn) => async e => {
  const btn = e && e.currentTarget;
  if (btn && (btn.disabled || btn.classList.contains("pending"))) return undefined;
  const s = typeof spec === "function" ? spec(e) : spec;
  if (s && !(await confirmAction(s))) return undefined;
  return busyButton(btn, () => fn(e));
};
