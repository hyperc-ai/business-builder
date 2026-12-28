import { api, busy, confirmAction, h, lifecycle, when } from "./core.js";

const active = row => row && ["scheduled", "running"].includes(row.status);
const labels = { scheduled: "Queued", running: "Preparing", failed: "Failed", cancelled: "Cancelled" };

export async function renderDocuments(box, b, view, guest) {
  if (guest) {
    box.append(h("div", { class: "banner info" }, "Only the owner can request or download business documents."));
    return;
  }
  const path = `businesses/${b.id}/documents`;
  const { types, history, available, why } = await api(path);
  const versions = new Map();
  for (const row of [...history].reverse()) {
    if (row.status !== "done") continue;
    row.version = (versions.get(row.kind) || 0) + 1;
    versions.set(row.kind, row.version);
  }
  const redraw = () => { if (box.isConnected) view.redraw(); };
  if (history.some(active)) lifecycle(box).every(15000, () => { if (!document.hidden) redraw(); });

  function download(row, type, primary = false) {
    return h("a", { class: primary ? "btn sm primary" : "btn sm", href: `api/${path}/${row.id}/download`, download: "",
      "aria-label": `Download ${type.title}, version ${row.version} (${type.format})`,
      tip: `Download version ${row.version} from ${when(row.last_at)}` }, "Download");
  }

  function card(type) {
    const rows = history.filter(r => r.kind === type.kind);
    const latest = rows.find(r => r.version);
    const job = rows.find(active);
    const action = latest ? "New version" : rows[0]?.status === "failed" ? "Try again" : "Request";
    const request = h("button", { class: latest ? "btn sm" : "btn sm primary", disabled: !available,
      "aria-label": `${action} · ${type.title}`, tip: why || `Prepare ${type.title} from the current business`,
      onclick: busy(async () => {
        await api(path, { body: { kind: type.kind } });
        redraw();
      }) }, action);
    const cancel = job && h("button", { class: "btn sm ghost", tip: "Stop this request",
      onclick: busy(async () => {
        if (!await confirmAction({ title: `Stop preparing ${type.title}?`, steer: false,
          text: "You can still download earlier versions.", okText: "Stop request" })) return;
        await api(`chats/${job.chat_id}/tasks/${job.id}/cancel`, { body: {} });
        redraw();
      }) }, "Cancel");
    return h("section", { class: "card doc-card", "data-kind": type.kind },
      h("div", { class: "row spread" }, h("h3", null, type.title), h("span", { class: "badge plain" }, type.format)),
      h("div", { class: "dim small" }, type.description),
      latest && h("div", { class: "small muted" }, `Version ${latest.version} · ${when(latest.last_at)}`),
      rows[0]?.status === "failed" && h("div", { class: "small neg", role: "status" }, rows[0].result),
      h("div", { class: "row doc-actions" },
        latest && download(latest, type, true),
        job ? [h("span", { class: "badge s-blue", role: "status" }, labels[job.status]), cancel] : request));
  }

  function entry(row) {
    const type = types.find(t => t.kind === row.kind);
    const note = row.status === "failed" ? row.result : row.status === "scheduled" ? row.wait : "";
    return h("div", { class: "row doc-version", "data-status": row.status },
      h("div", { class: "grow" },
        h("div", { class: "row" }, h("b", null, type.title),
          row.version ? h("span", { class: "small pos" }, `Version ${row.version}`) :
            h("span", { class: row.status === "failed" ? "small neg" : "small muted" }, labels[row.status])),
        h("div", { class: "small dim" }, `${when(row.last_at || row.created_at)} · ${row.stage} · ${row.business_status.replaceAll("_", " ")}`,
          row.name !== b.name ? ` · ${row.name}` : ""),
        note && h("div", { class: "small dim" }, note),
        row.version && row.headline && h("details", { class: "small dim" },
          h("summary", null, "Business at the time"), row.headline)),
      row.version && download(row, type));
  }

  box.className = "bizdocs";
  box.append(h("h2", null, "Documents"),
    h("p", { class: "dim" }, "Business chat drafts from the current business records, even during setup. Requests run in the background and count toward your usage limits. Review each draft before sharing it."),
    ...(!available ? [h("div", { class: "banner warn" }, why)] : []),
    h("div", { class: "grid g2" }, types.map(card)),
    h("section", { class: "card doc-history" }, h("h3", null, "Version history"),
      history.length ? history.map(entry) : h("div", { class: "dim small" }, "Each request will appear here with its date and business stage. New versions keep earlier downloads available.")));
}
