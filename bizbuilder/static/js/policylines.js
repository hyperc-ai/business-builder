import { h } from "./core.js";

export function codeSpans(t) {
  const parts = String(t).split("`");
  if (parts.length % 2 === 0) parts.push(parts.splice(-2).join("`"));
  return parts.map((part, i) => (i % 2 ? (part ? h("code", null, part) : "") : part)).filter(x => x !== "");
}

export function policyItem(x) {
  if (x && typeof x === "object") {
    return [x.label || x.key, " (", h("code", null, x.key), "): ", x.word || String(x.value ?? "")];
  }
  const m = /^(.*?) \(`([^`]+)`\): ([\s\S]*)$/.exec(String(x));
  return m ? [m[1], " (", h("code", null, m[2]), "): ", m[3]] : codeSpans(x);
}

export function policyLines(lines, items) {
  const ls = (lines || []).map(String);
  const lead = ls.length && !/^-\s/.test(ls[0]) ? ls[0] : null;
  const rest = (lead === null ? ls : ls.slice(1)).map(l => l.replace(/^-\s+/, ""));
  return { lead, items: (items || []).length ? items : rest };
}
