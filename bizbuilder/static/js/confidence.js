import { h } from "./core.js";
import { sheet } from "./sheet.js";

const CSS_V = "3";
if (typeof document !== "undefined") sheet("cycle", CSS_V);

export function confidenceTone(value) {
  if (!Number.isFinite(value) || value < -1 || value > 1) return null;
  if (value === -1) return "critical";
  if (value <= -.5) return "low";
  if (value < -.1) return "caution";
  return value < 0 ? "mild" : value === 0 ? "neutral" : "high";
}

export function confidenceAttrs(value, classes = "") {
  return { class: classes ? classes + " cc-value" : "cc-value", "data-cc": confidenceTone(value) };
}

export function confidenceLabel(label, value, tip = null) {
  return label ? h("span", { ...confidenceAttrs(value, "cy-cc-label tiny"), tip }, label) : null;
}
