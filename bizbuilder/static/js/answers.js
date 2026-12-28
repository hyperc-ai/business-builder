import { h, api, busy, toast, failed, confirmAction } from "./core.js";

export async function runProposal(bid, p) {
  if (!p || !p.action) return false;
  const id = p.business_id || bid;
  if (!id) return false;
  const record = confirmed => (p.task_id ? api(`tasks/${p.task_id}/proposal`, { body: { confirmed } }).catch(() => null)
    : null);
  const ok = await confirmAction({ title: p.label, text: p.confirm, okText: p.ok || p.label, okTip: p.ok_tip || p.confirm, steer: false, danger: !!p.danger });
  if (!ok) {
    const r = await record(false);
    if (r && typeof r.said === "string" && r.said) toast(r.said, "info");
    return false;
  }
  try {
    const a = p.args || {}, steer = typeof p.steer === "string" ? p.steer : "";
    let r = null;
    switch (p.action) {
      case "pause_business": r = await api(`businesses/${id}/pause`, { body: {} }); break;
      case "resume_business": r = await api(`businesses/${id}/resume`, { body: steer ? { steer } : {} }); break;
      case "switch_flags": {
        const body = {}; if (typeof a.data === "boolean") body.data = a.data; if (typeof a.run === "boolean") body.run = a.run;
        r = await api(`businesses/${id}/flags`, { body }); break;
      }
      case "rework": case "simplify": r = await api(`businesses/${id}/action`, { body: { action: p.action, steer } }); break;
      case "new_menu": r = await api(`businesses/${id}/action`, { body: { action: "recompute", steer } }); break;
      default: return false;
    }
    if (r && r.ok === false) { toast(r.detail || p.refused || "", "error"); return false; }
    await record(true);
    const said = (r && typeof r.said === "string" && r.said) || p.done;
    if (said) toast(said, "success");
    return true;
  } catch (e) { failed(e); return false; }
}

export function sendButton(bid, text, offer, after) {
  if (!offer || !text) return null;
  return h("button", { class: "btn sm primary sendrobot", tip: offer.tip, onclick: busy(async () => {
    let r;
    try { r = await api(`businesses/${bid}/route`, { body: { text, place: offer.place } }); }
    catch (e) { failed(e); return; }
    if (r.said && !r.propose) toast(r.said, "success");
    if (after) after(r);
    if (r.propose) await runProposal(bid, r.propose);
  }) }, offer.label);
}
