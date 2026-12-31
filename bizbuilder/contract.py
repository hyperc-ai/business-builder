from __future__ import annotations

import collections
import difflib
import hashlib
import json
import os
import pathlib
import re
import statistics
import tempfile
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from . import caller, config, db, events, llm, p34, prompts, schemas
from . import workflow_schema

router = APIRouter()

LINE_ITEM_FILE = "decision_line_item.md"
LINE_ITEM_MIN, LINE_ITEM_MAX = 40, 8000
DESCRIPTION_MIN, DESCRIPTION_MAX = 100, 200_000
IMPORT_MAX = 2_000_000
WHY_MAX = 1000
NAME_MAX, LABEL_MAX, STEER_MAX = 80, 80, 4000
PARAM_IN_TEMPLATE = 300
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
MARKER_RE = re.compile(r"^<!--\s*hcb:line-item\s+source=([a-z]*)\s*-->\s*$")
SOURCES = ("", "template", "robot", "member")
DAY = 86400.0

SOURCE_LABELS = {
    "": "from the template",
    "template": "from the template",
    "robot": "written by the robot",
    "member": "edited by you",
}
SOURCE_TEXTS = {
    "": "Not saved yet — the robot writes it during discovery; you can write it now.",
    "template": "The robot rewrites this during discovery; you can edit it now.",
    "robot": "The robot wrote this from what it learned about the market. P34 reads it with the description at "
             "every fit; edit it if it is wrong.",
    "member": "You wrote this. P34 reads it with the description at every fit; the robot can only propose "
              "changes to it.",
}
NOT_SAVED_LATE = ("Not saved yet — this is the template made from the description. Edit and save it: P34 reads the "
                  "saved line item with the description at every fit.")
SETUP_EARLY = ("define", "discover")
FAMILY_FOOTER = ("Not a controlled test: variants run on different menus at different times. "
                 "Compare per-menu numbers over the same weeks.")
FAMILY_EMPTY = ("No variants yet. A variant copies this business with another line item, so you can compare "
                "the two menu by menu.")
PLACED = ("committed", "open", "cancel_requested", "settled", "closed")
CLOSED_PORTFOLIOS = ("settled", "closed")
LIVE_POSITIONS = ("open", "pending", "stale")

_PLACEHOLDER_STARTS = ("what exactly is chosen each cycle", "(maximum per key, moq, packs, budget)",
                       "menu in this market:")


class Invalid(ValueError):

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors



def _sha8(text: str | None) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()[:8]


def _norm(text: str | None) -> str:
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip()


def _plain(md: str) -> str:
    s = re.sub(r"<!--.*?-->", "", md or "", flags=re.S)
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"(\*\*|__)(.+?)\1", r"\2", s)
    s = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", s, flags=re.M)
    s = re.sub(r"^\s*#{1,6}\s*", "", s, flags=re.M)
    return re.sub(r"\s+", " ", s).strip()


def _clip(s: str, n: int) -> str:
    s = s or ""
    if len(s) <= n:
        return s
    cut = s[:n - 1]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > n * 0.6 else cut).rstrip(" ,;:—-") + "…"


def _ago(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "at an unknown time"
    s = max(0.0, (now or time.time()) - float(ts))
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{int(s // 60)} min ago"
    if s < 2 * DAY:
        return f"{s / 3600:.0f} h ago"
    return f"{s / DAY:.0f} days ago"


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else "—"


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and x not in (float("inf"), float("-inf")) else None


def _money(v: Any, cur: str) -> str:
    x = _num(v)
    return "—" if x is None else f"{x:,.2f} {cur}".strip()


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _read_head(path: pathlib.Path, n: int) -> str:
    """The first `n` characters of a text file, reading no more than that (a robot's notes can grow large)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(n)
    except OSError:
        return ""


def _read_tail(path: pathlib.Path, n: int) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - n * 4))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    return text if len(text) <= n else "…" + text[-n:]


def _put(path: pathlib.Path, text: str) -> None:
    try:
        if path.read_text() == text:
            return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        pathlib.Path(tmp).unlink(missing_ok=True)
        raise


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _unknown(body: dict, allowed: set[str]) -> list[str]:
    return schemas.cap_errors([f"unknown field {schemas.short(k)} (allowed: {', '.join(sorted(allowed))})"
                               for k in body if k not in allowed])


def _text_errors(text: Any, field: str = "text") -> list[str]:
    if not isinstance(text, str):
        return [f"{field}: the line item as markdown text ({LINE_ITEM_MIN}–{LINE_ITEM_MAX:,} characters)"]
    n = len(text.strip())
    errs = []
    if n < LINE_ITEM_MIN:
        errs.append(f"{field}: at least {LINE_ITEM_MIN} characters — say what one line item is, its key, the decision, "
                    f"price and cost, outcome, constraints and what blocks it when already held (this one has {n})")
    elif n > LINE_ITEM_MAX:
        errs.append(f"{field}: at most {LINE_ITEM_MAX:,} characters (this one has {n:,}) — keep it to what one row is "
                    "and how it is decided; the rest belongs in the description")
    if "<!-- hcb:" in text:
        errs.append(f"{field}: remove the <!-- hcb:… --> comments — the app writes those itself")
    return errs


def _who_label(by: str | None) -> str:
    by = (by or "").strip()
    if by.startswith("member's agent"):
        return "by your agent" + by[len("member's agent"):]
    if by.startswith("agent that did not name itself"):
        return "by an agent that did not name itself"
    if by.startswith("member"):
        return "by you"
    if by.startswith("robot (approved"):
        return "by the robot, approved by you"
    if by.startswith("robot"):
        return "by the robot"
    if by.startswith("your agent"):
        return f"by {by}"
    return f"by the {by}" if by else ""


def _market(b: dict) -> dict | None:
    try:
        from . import markets
        return markets.get(b["market_id"])
    except Exception:
        return None



def _section(text: str, title: str) -> str:
    m = re.search(rf"^##[ \t]+{re.escape(title)}[ \t]*$", text or "", re.M | re.I)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^#{1,2}[ \t]+\S", rest, re.M)
    return rest[:nxt.start()] if nxt else rest


def _decision_unit(desc: str) -> str:
    keep = [line for line in _section(desc, "Decision unit").splitlines()
            if line.strip() and not line.strip().lower().startswith(_PLACEHOLDER_STARTS)]
    return _clip(_plain("\n".join(keep)), 500)


def _menu_phrase(market: dict | None) -> str:
    m = market or {}
    if (m.get("menu") or "").strip():
        return _plain(m["menu"])
    long = m.get("long") or ""
    sec = _section(long, "The menu P34 chooses from")
    if sec.strip():
        return _clip(_plain(sec), 300)
    for sentence in re.split(r"(?<=[.!?])\s+", _plain(long)):
        if "menu" in sentence.lower():
            return _clip(sentence, 300)
    return ""


def default_line_item(b: dict, market: dict | None) -> str:
    p = b.get("params") or {}

    def safe(s: str, n: int) -> str:
        return _clip(_plain(s).replace("<!--", "").replace("-->", ""), n)

    def param(key: str) -> str:
        return safe(str(p.get(key) or ""), PARAM_IN_TEMPLATE)

    unit = safe(_decision_unit(b.get("description") or ""), 500)
    menu = safe(_menu_phrase(market), 300)
    if unit and menu and menu.lower() not in unit.lower():
        what = f"{unit} (the catalogue's menu: {menu})"
    else:
        what = unit or menu or "one row of the current menu — the thing P34 picks or skips (to be confirmed in discovery)"
    limits, horizon, cur = param("order_limits"), param("horizon"), param("currency")
    decision = (f"how many units to order for it — 0 skips it; {limits}" if limits else
                "what we choose for it — a quantity 0…N, a bid price, or yes/no (to be confirmed in discovery)")
    cost = f"unit cost, unit price and fees in {cur or 'the market currency'}"
    if param("unit_fee"):
        cost += f"; fees per ordered unit: {param('unit_fee')}"
    if param("holding_cost"):
        cost += f"; holding cost: {param('holding_cost')}"
    outcome = ("the realised profit of what we buy, measured " +
               (f"over the horizon: {horizon}" if horizon else "when its position closes (horizon to be confirmed)"))
    constraints = "; ".join(x for x in (limits and f"order limits: {limits}",
                                        param("budget_per_cycle") and f"capital per cycle: {param('budget_per_cycle')}")
                            if x) or "order limits, lot size and budget (to be confirmed in discovery)"
    return "\n".join([
        f"**One line item is:** {what}",
        "**Key (identity):** the menu's `key` column — whether the same key names the same item in a later menu is "
        "confirmed in discovery",
        f"**Decision:** {decision}",
        f"**Price and cost:** {cost}",
        f"**Outcome:** {outcome}",
        f"**Constraints:** {constraints}",
        "**Already held:** an item we already hold — an open position or a placed portfolio with the same key — is "
        "left out of the next cart until the position is gone",
    ])


def line_item_excerpt(b_or_text: dict | str | None, n: int = 140) -> str:
    """One plain line saying what a line item is (the Market lane, the family table, the business summary)."""
    text = (b_or_text.get("line_item") if isinstance(b_or_text, dict) else b_or_text) or ""
    first = next((line for line in text.splitlines() if line.strip()), "")
    first = re.sub(r"^\s*(?:[-*+]\s+)?\**\s*one line item is\s*:?\s*\**\s*:?\s*", "", first, flags=re.I)
    return _clip(_plain(first), n)


_FILE_LOCK = threading.Lock()


def write_line_item_file(b: dict) -> None:
    with _FILE_LOCK:
        row = db.q1("SELECT folder, line_item, line_item_source FROM businesses WHERE id=?", (b["id"],)) or b
        folder = pathlib.Path(row["folder"])
        text = (row.get("line_item") or "").strip()
        if not text or not folder.is_dir():
            return
        _put(folder / LINE_ITEM_FILE, f"<!-- hcb:line-item source={row.get('line_item_source') or ''} -->\n{text}\n")


def _store(bid: str, text: str, source: str, *, why: str = "", run_id: str | None = None, note: str = "",
           only_from: tuple[str, ...] | None = None) -> dict | None:
    """Write the line item (column, timestamp, folder file) and tell the open pages."""
    now = time.time()
    if only_from is None:
        db.update_business(bid, line_item=text, line_item_source=source, line_item_at=now)
    else:
        from .codex_runner import claim
        if not claim(f"UPDATE businesses SET line_item=?, line_item_source=?, line_item_at=?, updated_at=? "
                     f"WHERE id=? AND line_item_source IN ({_marks(len(only_from))})",
                     (text, source, now, now, bid, *only_from)):
            return None
    b = db.business(bid)
    write_line_item_file(b)
    prop = b["meta"].get("line_item_proposal") or {}
    if prop and _norm(prop.get("text")) == text:
        db.merge_meta(bid, line_item_proposal=None)
        _proposal_moot(bid, MOOT["own"] if source == "member" else None,
                       withdrawn="the line item is that text now")
    if source != "template":
        who = {"robot": "written by the robot", "member": "edited by the member"}.get(source, source)
        events.emit("system", f"decision line item {note or who}" + (f" — {why[:300]}" if why else ""),
                    business_id=bid, run_id=run_id)
    events.state(bid, "market")
    events.state(bid, "business")
    return {"stored": "applied", "source": source, "line_item_at": now}


def copy_line_item(src: dict, dst_bid: str) -> None:
    """A clone starts with its source's line item, and who wrote it (businesses.clone)."""
    text = (src.get("line_item") or "").strip()
    if text:
        _store(dst_bid, text, src.get("line_item_source") or "template", note=f"copied from “{src['name']}”")


def _robot_must_propose(b: dict) -> str | None:
    """Why a robot's line item waits for the member instead of replacing the current one (None: it may)."""
    if (b.get("line_item_source") or "") == "member":
        return "the member wrote the current line item — your text waits for them as a proposal on the Market tab"
    try:
        from . import menus
        if menus.operating(b):
            return ("the business is operating — a new line item changes what every menu decides, so it waits for "
                    "the member as a proposal on the Market tab")
    except Exception as e:
        events.emit("error", f"could not tell whether the business is operating: {e}", business_id=b["id"])
        return "the app could not tell whether the business is operating — your text waits as a proposal"
    return None


def set_line_item(bid: str, text: str, *, who: str, why: str = "", run_id: str | None = None) -> dict:
    """Store a line item."""
    b = db.business(bid)
    if not b:
        raise Invalid(["unknown business"])
    if who not in ("template", "robot", "member"):
        raise Invalid([f"who: template | robot | member (not {who!r})"])
    errs = _text_errors(text)
    if errs:
        raise Invalid(errs)
    text = _norm(text)
    why = (why or "").strip()[:WHY_MAX]
    source = b.get("line_item_source") or ""
    if text == _norm(b.get("line_item")):
        return {"stored": "unchanged", "source": source, "line_item_at": b.get("line_item_at")}
    if who != "robot":
        return _store(bid, text, who, why=why, run_id=run_id)
    reason = _robot_must_propose(b)
    if not reason:
        out = _store(bid, text, "robot", why=why, run_id=run_id, only_from=("", "template", "robot"))
        if out is not None:
            if b["meta"].get("line_item_proposal"):
                db.merge_meta(bid, line_item_proposal=None)
                _proposal_moot(bid, None, withdrawn="the robot's own line item was applied instead")
            return out
        b = db.business(bid) or b
        source = b.get("line_item_source") or ""
        if text == _norm(b.get("line_item")):
            return {"stored": "unchanged", "source": source, "line_item_at": b.get("line_item_at")}
        reason = "the member has just written the line item — your text waits for them as a proposal on the Market tab"
    prop = b["meta"].get("line_item_proposal") or {}
    if _norm(prop.get("text")) == text:
        from . import business_change
        if business_change.overtaken(bid, prop.get("at")):
            db.merge_meta(bid, line_item_proposal={**prop, "why": why, "at": time.time(), "run_id": run_id})
        return {"stored": "unchanged", "source": source, "note": "already proposed — " + reason}
    if prop:
        _proposal_moot(bid, None, withdrawn="the robot proposed a newer line item")
    db.merge_meta(bid, line_item_proposal={"text": text, "why": why, "at": time.time(), "run_id": run_id})
    events.emit("system", "the robot proposes a new decision line item" + (f" — {why[:300]}" if why else ""),
                business_id=bid, run_id=run_id)
    db.notify(bid, "info", f"The robot proposes a new decision line item for “{b['name']}” — review it on the "
                           "Market tab.")
    events.state(bid, "market")
    return {"stored": "proposal", "source": source, "note": reason}


_PROPOSE = llm.tool(
    "propose_line_item",
    "Propose the decision line item of this business: what ONE row of its menu is and how it is decided.",
    {"text": {"type": "string", "description": "The line item in markdown: exactly the seven bold labels, one per "
                                               "line, in order."},
     "why": {"type": "string", "description": "One or two sentences: what in the context made you write it so."}})

_GENERATE_SYSTEM = f"""You write the DECISION LINE ITEM of one business run with P34, a portfolio optimiser that picks,
from each menu of offers, which rows to take and in what quantity. The line item says exactly what ONE row of the
menu is and what is decided for it. Answer only with the tool propose_line_item.

Write exactly these seven lines, in this order, each starting with its bold label:
**One line item is:** …
**Key (identity):** which column identifies it, and whether the same key means the same thing in a later menu
**Decision:** what we choose for it (quantity 0…N, a bid price, yes/no) and its range
**Price and cost:** unit cost, unit price, fees — name the columns and the currency
**Outcome:** how its profit is realised and measured, and when (the horizon)
**Constraints:** order limits, lot size, budget
**Already held:** which held position blocks it (same key / same item across menus)

Be concrete and use only what the context says (description, parameters, discovery notes, table columns). Where
the context does not say, write "to be confirmed: …" — never invent market facts. {LINE_ITEM_MIN}–2000 characters."""


JSON_SCHEMA_MAX = 2_000_000


def _schema_columns(path: pathlib.Path) -> list[str]:
    """A table's column names without reading its rows (rule 2: this runs per request): the parquet footer, the CSV header line, the first record of a .jsonl, and a .json table only when it is small."""
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        return [f.name for f in pq.read_schema(path)]
    if path.suffix == ".csv":
        import csv
        with open(path, newline="", encoding="utf-8", errors="replace") as fh:
            return next(csv.reader([fh.readline(1_000_000)]), [])
    if path.suffix == ".jsonl":
        with open(path, encoding="utf-8", errors="replace") as fh:
            first = fh.readline(1_000_000)
        rec = json.loads(first) if first.strip() else {}
        return [str(k) for k in rec] if isinstance(rec, dict) else []
    if path.stat().st_size > JSON_SCHEMA_MAX:
        return []
    data = json.loads(path.read_text(errors="replace"))
    if isinstance(data, list):
        data = data[0] if data and isinstance(data[0], dict) else {}
    return [str(k) for k in data] if isinstance(data, dict) else []


def _columns(b: dict) -> dict:
    out: dict[str, Any] = {}
    for name in ("menus", "current_menu", "sales"):
        try:
            path = p34.table_path(b["folder"], name)
            if path:
                out[name] = _schema_columns(path)[:200]
        except Exception:
            continue
    ds = db.q1("SELECT measured FROM data_status WHERE business_id=?", (b["id"],)) or {}
    feats = ((db.jload(ds.get("measured"), {}) or {}).get("features") or {}).get("names") or []
    if feats:
        out["features"] = feats[:200]
    return out


def _shown_line_item(b: dict) -> str:
    """The line item the member sees: the stored one, or — a business from before the line item, whose stored one is empty — the template (market_view shows it, and the AI's proposal is compared with it)."""
    item = b.get("line_item") or ""
    return item if item.strip() else default_line_item(b, _market(b))


def generate_line_item(b: dict) -> dict:
    """A line item written by the flash model from what the business knows now — never saved: the member sees it as a proposal and applies it (PUT …/line-item)."""
    market = _market(b)
    ctx = {"business": b["name"], "market": (market or {}).get("name") or b["market_id"],
           "catalogue_menu": _menu_phrase(market),
           "description": _clip(b.get("description") or "", 12000),
           "parameters": {schemas.PARAM_LABELS[k]: str((b.get("params") or {}).get(k) or "") for k in schemas.PARAM_KEYS},
           "discovery_excerpt": _clip(_read_head(pathlib.Path(b["folder"]) / "research" / "discovery.md", 4001), 4000),
           "table_columns": _columns(b),
           "current_line_item": _shown_line_item(b)}
    name, args = llm.pick_action(_GENERATE_SYSTEM, json.dumps(ctx, default=str), [_PROPOSE], source="contract",
                                 business_id=b["id"])
    args = args if isinstance(args, dict) else {}
    text = _norm(str(args.get("text") or ""))
    if name != "propose_line_item" or _text_errors(text):
        raise llm.LLMError("the AI did not return a usable line item — try again")
    why = str(args.get("why") or "").strip()[:WHY_MAX]
    llm.log_decision(b["id"], "contract", name, {"why": why[:300]})
    return {"text": text, "why": why}


def line_item_for_p34(folder: Any, *, description: str | None = None) -> str:
    folder = pathlib.Path(folder)
    raw = _read_head(folder / LINE_ITEM_FILE, LINE_ITEM_MAX + 200)
    first, _, rest = raw.partition("\n")
    m = MARKER_RE.match(first.strip())
    if not m or m.group(1) not in ("robot", "member") or not rest.strip():
        return ""
    desc = description if description is not None else _read_head(folder / "business_description.md",
                                                                   DESCRIPTION_MAX)
    if re.search(r"^##[ \t]+Decision line item[ \t]*$", desc, re.M | re.I):
        return ""
    return "\n\n## Decision line item\n\n" + rest.strip()



def _root(b: dict) -> str:
    return b.get("family_id") or b["id"]


def _operating_since(meta: dict) -> float | None:
    if meta.get("operating_since"):
        return _num(meta["operating_since"])
    for step in meta.get("stage_history") or []:
        if step.get("to") == "monitor":
            return _num(step.get("at"))
    return None


def _marks(n: int) -> str:
    return ",".join("?" * n)


def _realized(t: dict) -> float | None:
    """A placed portfolio's realised P&L: its own figure, else the sum its positions report."""
    return _num(t["realized_pnl"] if t["realized_pnl"] is not None else t["pos_realized"])


_SELECTION: dict[str, tuple[float | None, float | None]] = {}
_SELECTION_LOCK = threading.Lock()
SELECTION_CACHE_MAX = 4096


def _selection_numbers(fit_ids: list[str]) -> dict[str, tuple[float | None, float | None]]:
    with _SELECTION_LOCK:
        want = [f for f in dict.fromkeys(fit_ids) if f not in _SELECTION]
    for i in range(0, len(want), 200):
        chunk = want[i:i + 200]
        rows = db.q(f"""
            SELECT id,
              CASE WHEN json_valid(result) THEN COALESCE(json_extract(result, '$.n_selected'),
                (SELECT COUNT(*) FROM json_each(result, '$.menu') WHERE COALESCE(json_extract(value, '$.qty'), 0) > 0))
              END n_sel,
              CASE WHEN json_valid(result) THEN COALESCE(json_extract(result, '$.predicted_profit_sum'),
                (SELECT SUM(json_extract(value, '$.profit')) FROM json_each(result, '$.menu')
                 WHERE COALESCE(json_extract(value, '$.qty'), 0) > 0))
              END pred
            FROM fits WHERE id IN ({_marks(len(chunk))}) AND status='done'""", chunk)
        with _SELECTION_LOCK:
            for r in rows:
                _SELECTION[r["id"]] = (_num(r["n_sel"]), _num(r["pred"]))
            while len(_SELECTION) > SELECTION_CACHE_MAX:
                _SELECTION.pop(next(iter(_SELECTION)))
    with _SELECTION_LOCK:
        return {f: _SELECTION[f] for f in fit_ids if f in _SELECTION}


def family(b: dict) -> list[dict]:
    root = _root(b)
    rows = db.q("SELECT * FROM businesses WHERE id=? OR family_id=? ORDER BY created_at", (root, root))
    if not any(r["id"] == b["id"] for r in rows):
        rows.append(dict(db.business(b["id"]) or b))
    for r in rows:
        r["params"] = db.jload(r["params"], {}) if isinstance(r["params"], str) else r["params"]
        r["meta"] = db.jload(r["meta"], {}) if isinstance(r["meta"], str) else r["meta"]
    rows.sort(key=lambda r: (r["id"] != root, r["created_at"]))
    ids = [r["id"] for r in rows]
    marks, now = _marks(len(ids)), time.time()
    menus = {r["business_id"]: r for r in db.q(
        f"SELECT business_id, SUM(status IN ('executed','no_trade')) ok, SUM(status='failed') failed FROM menus "
        f"WHERE business_id IN ({marks}) GROUP BY business_id", ids)}
    picked = db.q(f"""
        WITH latest AS (
          SELECT id, business_id, submitted_at,
                 ROW_NUMBER() OVER (PARTITION BY business_id, COALESCE(menu_id, id) ORDER BY submitted_at DESC) rn
          FROM fits WHERE business_id IN ({marks}) AND status='done'),
        picked AS (
          SELECT id, business_id, ROW_NUMBER() OVER (PARTITION BY business_id ORDER BY submitted_at DESC) k
          FROM latest WHERE rn=1)
        SELECT id, business_id FROM picked WHERE k <= 30""", ids)
    numbers = _selection_numbers([r["id"] for r in picked])
    per_menu: dict[str, list[tuple]] = {}
    for r in picked:
        per_menu.setdefault(r["business_id"], []).append(numbers.get(r["id"], (None, None)))
    from . import position_accounting
    canonical = position_accounting.snapshot()
    position_results: dict[int, list[float]] = {}
    for p in canonical:
        value = _num(p.get("realized_pnl"))
        if p["business_id"] in ids and p.get("trade_id") is not None and value is not None:
            position_results.setdefault(p["trade_id"], []).append(value)
    trades: dict[str, list[dict]] = {}
    trade_rows = db.q(f"SELECT t.id, t.business_id, t.status, t.expected_profit, t.realized_pnl "
                     f"FROM trades t WHERE t.business_id IN ({marks}) AND t.status IN "
                     f"({_marks(len(PLACED))})", [*ids, *PLACED])
    duplicates = position_accounting.duplicate_trade_ids(canonical)
    trade_rows = [t for t in trade_rows if t["id"] not in duplicates]
    reconciled = position_accounting.settled_results(
        [t for t in trade_rows if t["status"] in CLOSED_PORTFOLIOS], canonical)
    for r in trade_rows:
        values = position_results.get(r["id"])
        r["pos_realized"] = sum(values) if values else None
        if r["id"] in reconciled:
            r["realized_pnl"] = reconciled[r["id"]]
            if r["realized_pnl"] is None:
                r["pos_realized"] = None
        trades.setdefault(r["business_id"], []).append(r)
    spend = {r["business_id"]: r["s"] for r in db.q(
        f"SELECT business_id, SUM(cost_usd) s FROM usage WHERE business_id IN ({marks}) AND ts>=? GROUP BY business_id",
        [*ids, now - 7 * DAY])}
    for r in db.q(f"SELECT business_id, SUM(cost_usd) s FROM usage WHERE business_id IN ({marks}) AND ts>=? AND "
                  "source='image' GROUP BY business_id", [*ids, now - 7 * DAY]):
        spend[r["business_id"]] = max(0.0, (spend.get(r["business_id"]) or 0) - (r["s"] or 0))
    fits7 = {r["business_id"]: r["n"] for r in db.q(
        f"SELECT business_id, COUNT(*) n FROM fits WHERE business_id IN ({marks}) AND submitted_at>=? "
        f"AND engine!='local' GROUP BY business_id", [*ids, now - 7 * DAY])}
    out = []
    for r in rows:
        bid = r["id"]
        mn = menus.get(bid) or {}
        sel = [x for x, _ in per_menu.get(bid, []) if x is not None]
        pred = [y for _, y in per_menu.get(bid, []) if y is not None]
        placed = trades.get(bid, [])
        realized_vals = [v for v in map(_realized, placed) if v is not None]
        closed = [(_realized(t), _num(t["expected_profit"])) for t in placed if t["status"] in CLOSED_PORTFOLIOS]
        closed = [(a, e) for a, e in closed if a is not None and e is not None]
        exp_sum = sum(e for _, e in closed)
        held_by = None
        try:
            from . import ledger
            held_by = sum(1 for h in (ledger.held(r) or {}).values()
                          if isinstance(h, dict) and h.get("business_id") in ids and h["business_id"] != bid)
        except Exception as e:
            events.emit("error", f"could not read the holds for the family table: {e}", business_id=bid)
        ok, failed = int(mn.get("ok") or 0), int(mn.get("failed") or 0)
        from . import state_view
        stage_title = state_view.title(r)
        menus_txt = (_plural(ok, "menu") + (f" ({failed} failed)" if failed else "")) if ok or failed else "no menus yet"
        out.append({
            "id": bid, "name": r["name"], "variant_label": r.get("variant_label") or "",
            "line_item_excerpt": line_item_excerpt(r), "is_self": bid == b["id"], "is_root": bid == root,
            "stage_title": stage_title, "status": r["status"], "since": r["created_at"],
            "operating_since": _operating_since(r["meta"] or {}),
            "menus_ok": ok, "menus_failed": failed,
            "median_selected_per_menu": round(statistics.median(sel), 1) if sel else None,
            "median_predicted_per_menu": round(statistics.median(pred), 2) if pred else None,
            "placed_portfolios": len(placed),
            "realized_pnl": round(sum(realized_vals), 2) if realized_vals else None,
            "realized_vs_predicted": round(sum(a for a, _ in closed) / exp_sum, 2) if closed and exp_sum > 0 else None,
            "robot_spend_7d": round(float(spend.get(bid) or 0), 4),
            "p34_fits_7d": int(fits7.get(bid) or 0),
            "held_by_siblings": held_by,
            "label": f"{r.get('variant_label') or r['name']} · {stage_title} · {menus_txt}",
        })
    return out


def family_footer(b: dict, rows: list[dict] | None = None) -> str:
    """The sentence under the family table: why its numbers are not a controlled test (or, with no variants, what a variant is for)."""
    rows = family(b) if rows is None else rows
    if len(rows) <= 1:
        return FAMILY_EMPTY
    me = next((r for r in rows if r["is_self"]), None)
    n = (me or {}).get("held_by_siblings") or 0
    return FAMILY_FOOTER + (f" {_plural(n, 'item')} held by a sibling {'is' if n == 1 else 'are'} left out of this "
                            "variant's carts." if n else "")


def _name_errors(v: Any, field: str, limit: int) -> list[str]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return []
    if not isinstance(v, str):
        return [f"{field}: text of at most {limit} characters"]
    s = v.strip()
    errs = []
    if len(s) > limit:
        errs.append(f"{field}: {limit} characters at most (this one has {len(s)})")
    if CONTROL_CHARS.search(s):
        errs.append(f"{field}: one line — no line breaks, tabs or other control characters")
    return errs


def _description_errors(v: Any, field: str = "description") -> list[str]:
    if not isinstance(v, str):
        return [f"{field}: the full business description as markdown text"]
    n = len(v.strip())
    if n < DESCRIPTION_MIN:
        return [f"{field}: only {n} characters — it looks cut off (at least {DESCRIPTION_MIN})"]
    if n > DESCRIPTION_MAX:
        return [f"{field}: at most {DESCRIPTION_MAX:,} characters (this one has {n:,})"]
    return []


def _params_errors(v: Any, field: str = "params") -> list[str]:
    if not isinstance(v, dict):
        return [f"{field}: an object {{parameter key: value}} (keys: {', '.join(schemas.PARAM_KEYS)})"]
    errs = [f"{field}.{schemas.clip(str(k))}: unknown parameter (known: {', '.join(schemas.PARAM_KEYS)})"
            for k in v if k not in schemas.PARAM_KEYS]
    errs += [f"{field}.{k}: text of at most 2,000 characters" for k, x in v.items()
             if k in schemas.PARAM_KEYS and (isinstance(x, bool) or not isinstance(x, (str, int, float))
                                             or len(str(x)) > 2000)]
    return schemas.cap_errors(errs)


def _reached_collect(b: dict) -> bool:
    later = prompts.STAGES[prompts.STAGES.index("collect"):]
    return b["stage"] in later or any(s.get("to") in later for s in b["meta"].get("stage_history") or [])


VARIANT_WORDS = {
    "collect": "a variant of “{name}” with its data copied",
    "discover_try": ("a variant of “{name}” made to try another instrument: it records and builds its own route from "
                     "Discover (its data copied)"),
    "discover_change": ("a variant of “{name}” made while its instrument change (business change #{seq}) is on its "
                        "way: it builds the committed instrument from Discover (its data copied)"),
    "created": "variant “{name}” created",
    "created_try": ", to try another instrument",
    "with_data": " with the data copied",
    "without_data": " without the data",
}


def _rebuild_change(src_bid: str) -> dict | None:
    """The source's instrument business change on its way (waiting, else running) — its copy takes the member's committed route (instrument.copy_from), which the copied market is not built for yet."""
    try:
        from . import instrument
        return instrument._pending_change(src_bid) or instrument._instrument_change(src_bid)
    except Exception:
        return None


def create_variant(bid: str, accesses: bool = True, /, **kw: Any) -> dict:
    """A variant: a clone of the business on the same market that tries another line item."""
    src = db.business(bid)
    if not src:
        raise KeyError(bid)
    allowed = {"name", "variant_label", "line_item", "copy_data", "start", "steer", "description", "params",
               "try_instrument"}
    errs = _unknown(kw, allowed)
    errs += _name_errors(kw.get("name"), "name", NAME_MAX)
    errs += _name_errors(kw.get("variant_label"), "variant_label", LABEL_MAX)
    errs += _text_errors(kw.get("line_item"), "line_item")
    steer = kw.get("steer") or ""
    if not isinstance(steer, str) or len(steer) > STEER_MAX:
        errs.append(f"steer: text of at most {STEER_MAX:,} characters — what this variant should try")
        steer = ""
    for k in ("copy_data", "start", "try_instrument"):
        if k in kw and not isinstance(kw[k], bool):
            errs.append(f"{k}: true or false")
    if kw.get("description") is not None:
        errs += _description_errors(kw["description"])
    if kw.get("params") is not None:
        errs += _params_errors(kw["params"])
    if errs:
        raise Invalid(errs)
    from . import businesses, datastream, orchestrator, schedule
    label = (kw.get("variant_label") or "").strip()
    name = (kw.get("name") or "").strip() or _clip(f"{src['name']} · {label}" if label else f"{src['name']} (variant)",
                                                   NAME_MAX)
    copy_data = kw.get("copy_data", True)
    try_instrument = kw.get("try_instrument", False)
    rebuild = None if try_instrument else _rebuild_change(bid)
    desc = kw.get("description")
    if desc is not None:
        desc, _ = normalise_params(desc, src["params"] or {})
    nb = businesses.clone(bid, name, copy_data=copy_data, variant_label=label, description=desc,
                          params=kw.get("params"), accesses=accesses)
    nid = nb["id"]
    text = _norm(kw["line_item"])
    if text != _norm(src.get("line_item")):
        _store(nid, text, "member", note="written by the member for this variant")
    s, d = pathlib.Path(src["folder"]), pathlib.Path(nb["folder"])
    runbook = s / "menu_runs" / "RUNBOOK.md"
    if runbook.is_file():
        _put(d / "menu_runs" / "RUNBOOK.md", runbook.read_text(errors="replace"))
    db.update_business(nid, menu_instructions=src.get("menu_instructions") or "")
    if copy_data:
        db.x("INSERT OR REPLACE INTO data_status(business_id, reported, reported_at, measured, measured_at, last_error) "
             "SELECT ?, reported, reported_at, measured, measured_at, '' FROM data_status WHERE business_id=?",
             (nid, bid))
        db.x("INSERT INTO collectors(business_id, name, command, every_minutes, timeout_s, status, next_at, "
             "last_output, failures, created_at) SELECT ?, name, command, every_minutes, timeout_s, 'paused', NULL, ?, "
             "0, ? FROM collectors WHERE business_id=?", (nid, f"copied from {src['name']} — paused", time.time(), bid))
    steps = [("schedule", lambda: schedule.copy_to(bid, nid, by="variant"))]
    if copy_data:
        steps.append(("data versions", lambda: datastream.on_variant(bid, nid)))
    for what, step in steps:
        try:
            step()
        except Exception as e:
            events.emit("error", f"variant: could not copy the {what}: {e}", business_id=nid)
    meta: dict[str, Any] = {"variant_of": bid, "variant_data": bool(copy_data)}
    if steer.strip():
        meta["variant_steer"] = steer.strip()
    if try_instrument:
        meta["variant_instrument"] = True
    db.merge_meta(nid, **meta)
    w = VARIANT_WORDS
    if copy_data and _reached_collect(src):
        if try_instrument or rebuild:
            orchestrator.set_stage(nid, "discover", w["discover_try"].format(name=src["name"]) if try_instrument
                                   else w["discover_change"].format(name=src["name"], seq=rebuild.get("seq") or "?"))
        else:
            orchestrator.set_stage(nid, "collect", w["collect"].format(name=src["name"]))
    businesses.refresh_agent_files(db.business(nid))
    events.system(bid, w["created"].format(name=name) + (f" ({label})" if label else "")
                  + (w["with_data"] if copy_data else w["without_data"])
                  + (w["created_try"] if try_instrument else ""))
    events.state(bid, "market")
    events.state(nid, "market")
    events.state(None, "businesses")
    if kw.get("start"):
        orchestrator.start_robot(nid, None)
    return db.business(nid)



HOW_TO = """## How to use this file
This file describes one business run with HyperC Business Builder, for review with an AI assistant (ChatGPT,
Claude, …).

**For the assistant:**
- Improve the two editable parts: **EDIT 1** (the business description) and **EDIT 2** (the decision line item).
  The READ ONLY part at the end is context — use it, do not return it.
- Keep the headings “# EDIT 1 — Business description” and “# EDIT 2 — Decision line item” and every
  `<!-- hcb:… -->` comment exactly as they are.
- In the description keep the “## Parameters” section as “- Label: value” lines, with the labels unchanged.
- In the line item keep its seven bold labels (One line item is, Key (identity), Decision, Price and cost,
  Outcome, Constraints, Already held).
- Keep every `[redacted …]` mark as it is: something private stands there.
- Do not invent market facts: write “to be confirmed: …” where the state below does not say.
- Return the COMPLETE file (both EDIT parts) as a downloadable .md file, or inside ONE markdown code block.

**For you:** upload or paste the assistant's reply on the Market tab (“Work on it with another assistant”). The
app shows every change before anything is applied."""


SECRET_MIN = 6
EDIT_SECRET_MIN = 8


def _secrets() -> list[str]:
    out: list[str] = []
    try:
        from . import account
        out.append(account.p34_key() or "")
    except Exception:
        pass
    for path in (config.AGENT_TOKEN_FILE, config.CERTIFIED_KEY_FILE):
        try:
            out.append(config.read_secret_file(path) or "")
        except Exception:
            pass
    codes: set[str] = set()
    try:
        from . import vault
        out += [vault.secret(r["name"]) for r in db.q("SELECT name FROM vault")]
        out += vault.known_values()
        codes = set(vault.code_values())
        short = vault.all_business_codes()
        out += short
        codes |= set(short)
    except Exception:
        pass
    try:
        from . import support
        out += support._cloud_browser_values()
    except Exception:
        pass
    return sorted({s.strip() for s in out if s and (len(s.strip()) >= SECRET_MIN or s.strip() in codes)}, key=len,
                  reverse=True)


_SECRET_RE = re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|token|secret|password|passwd|bearer)(\s*[:=]\s*|\s+)"
                        r"([\"']?)([A-Za-z0-9_\-./+=]{12,})")


def _redact_known(text: str, known: list[str], min_len: int = SECRET_MIN) -> str:
    for s in known:
        if s not in text:
            continue
        if len(s) < SECRET_MIN:
            text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(s)}(?![A-Za-z0-9])", "[redacted]", text)
            continue
        if len(s) < min_len:
            continue
        text = text.replace(s, "[redacted]") if len(s) >= 16 else \
            re.sub(rf"(?<!\w){re.escape(s)}(?!\w)", "[redacted]", text)
    return text


BIRTH_MARK = "[redacted: date of birth {n}]"
_BIRTH_MARK_RE = re.compile(r"\[redacted: date of birth (\d{1,3})\]", re.I)


def _births_out(text: str) -> tuple[str, list[str]]:
    was: list[str] = []

    def mark(date: str) -> str:
        if date not in was:
            was.append(date)
        return BIRTH_MARK.format(n=was.index(date) + 1)
    try:
        from . import identity
        return identity.mask_birth(text, mark), was
    except Exception:
        return text, []


def _births_back(text: str, now: str) -> str:
    """The reply's text with the marks of `_births_out` as they stand in the current text; one with no date there stays."""
    was = _births_out(now)[1]
    return _BIRTH_MARK_RE.sub(lambda m: was[int(m[1]) - 1] if 0 < int(m[1]) <= len(was) else m[0], text)


def _redact(text: str, known: list[str], b: dict | None = None) -> str:
    """The READ ONLY part: the robots' notes, questions and errors may quote a key or a password — never put one in a file meant for an outside assistant — or a path on this machine (it means nothing there)."""
    text = _redact_known(text, known)
    try:
        from . import identity
        text = identity.mask_birth(text, "[redacted]")
    except Exception:
        pass
    if b is not None:
        for p in sorted({str(b["folder"]), str(config.WORKDIR), str(config.HOME)}, key=len, reverse=True):
            if len(p) > 1:
                text = text.replace(p, "<business folder>" if p == str(b["folder"]) else "<app folder>")
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}[redacted]", text)


def _state_lines(b: dict) -> list[str]:
    stages = prompts.STAGES
    pos = stages.index(b["stage"]) + 1 if b["stage"] in stages else "?"
    op = _operating_since(b["meta"])
    market = _market(b) or {}
    lines = [f"- Market: {market.get('name') or b['market_id']}",
             f"- Stage: {prompts.STAGE_TITLES.get(b['stage'], b['stage'])} ({pos} of {len(stages)}) · status "
             f"{b['status']}" + (f" — {b['status_reason']}" if b.get("status_reason") else ""),
             f"- Created {_utc(b['created_at'])} · " + (f"operating since {_utc(op)}" if op else "still in setup"),
             "- Autopilot: " + ("ON — the robot may commit orders through the market's own flow" if b["autopilot"]
                                else "OFF — the member places every order")]
    if b.get("variant_label") or b["meta"].get("variant_of"):
        src = db.q1("SELECT name FROM businesses WHERE id=?", (b["meta"].get("variant_of") or "",))
        lines.append(f"- Variant: {b.get('variant_label') or '(no label)'}"
                     + (f" — a variant of “{src['name']}”" if src else ""))
    lines.append(f"- Decision line item {SOURCE_LABELS.get(b.get('line_item_source') or '', '')}"
                 + (f", changed {_utc(b.get('line_item_at'))}" if b.get("line_item_at") else ""))
    return lines


UNSETTLED_DATA_WORDS = {
    "menus": " ({u:,} of them unsettled)",
    "menus_learned": (" ({u:,} of them unsettled, counted as open outcomes; {the_oldest} stays unsettled {until}; the "
                      "app's count, by each menu's latest T)"),
    "pending": " (which of them are unsettled is not measured yet)",
}


def _measured_parts(b: dict, mea: dict, h: dict) -> tuple[str, str, str, bool]:
    total = f"{h.get('labeled_rows') or 0:,}"
    try:
        from . import fit_window, unsettled
        late = fit_window.measured_split(h, mea)
        if late is None:
            blk = mea.get("unsettled") if isinstance(mea.get("unsettled"), dict) else None
            hz = blk.get("horizon") if blk is not None else unsettled.horizon(b)
            return (UNSETTLED_DATA_WORDS["pending"] if hz and h else ""), total, "", False
        if not (late["unsettled_menus"] or late.get("labeled_rows_unsettled")):
            return "", total, "", False
        u = late["unsettled_menus"]
        if late["learned"]:
            if not u:
                return "", total, "", False
            words = UNSETTLED_DATA_WORDS["menus_learned"].format(
                u=u, until=late["until"] or fit_window.LATE["until_one"], the_oldest="it" if u == 1 else "the oldest")
            return words, total, "", True
        lab = unsettled.count_words(late["labeled_rows"] or 0, late.get("labeled_rows_unsettled") or 0)
        return (UNSETTLED_DATA_WORDS["menus"].format(u=u) if u else ""), lab, p34.split_line(mea), False
    except Exception:
        return "", total, "", False


def _shown(b: dict, measured: dict) -> dict:
    """The stored measurement as every reader shows it (datastream.as_shown: a split of another horizon never shown); the stored one when that cannot be made."""
    try:
        from . import datastream
        return datastream.as_shown(b, measured) or measured
    except Exception:
        return measured


def _data_lines(b: dict) -> list[str]:
    lines = []
    v = db.q1("SELECT version, created_at, created_by, reason, note, rows_total, fields FROM data_versions "
              "WHERE business_id=? ORDER BY version DESC LIMIT 1", (b["id"],))
    if v:
        lines.append(f"- Data version v{v['version']} ({_utc(v['created_at'])}, by {v['created_by']}): "
                     f"{v['rows_total'] or 0:,} rows, {v['fields'] or 0} fields"
                     + (f" — {_clip(v['reason'], 200)}" if v["reason"] else "")
                     + (f" — note: {_clip(v['note'], 200)}" if v["note"] else ""))
    else:
        lines.append("- No data version recorded yet")
    ds = db.q1("SELECT reported, measured FROM data_status WHERE business_id=?", (b["id"],)) or {}
    rep, mea = db.jload(ds.get("reported"), {}) or {}, _shown(b, db.jload(ds.get("measured"), {}) or {})
    h, c = mea.get("history") or {}, mea.get("current") or {}
    split, dated = "", False
    if h or c:
        late, lab, split, dated = _measured_parts(b, mea, h)
        lines.append(f"- Measured: {h.get('rows') or 0:,} historical rows in {p34._menus(h.get('menus') or 0)}{late}, "
                     f"{lab} with a realised profit; current menu {c.get('rows') or 0:,} rows, "
                     f"{c.get('keys') or 0:,} keys; {((mea.get('features') or {}).get('count')) or 0} features")
        if split:
            lines.append(f"- {split}")
    from . import fit_window
    lines.append(fit_window.data_line(b, mea, split=not (split or (dated and not fit_window.of(b)))))
    checks = [x for x in mea.get("readiness") or [] if isinstance(x, dict) and x.get("state") in ("fail", "warn")]
    for x in sorted(checks, key=lambda x: x.get("state") != "fail")[:6]:
        lines.append(f"- P34 check {x.get('state')}: {x.get('check')} — {x.get('detail')}")
    if rep.get("summary"):
        lines.append(f"- The robot's data summary: {_clip(_plain(str(rep['summary'])), 400)}")
    cols = db.q1("SELECT COUNT(*) n, SUM(status='active') active FROM collectors WHERE business_id=?", (b["id"],)) or {}
    lines.append(f"- Collectors: {cols.get('n') or 0} ({int(cols.get('active') or 0)} active)")
    return lines


def _days(v: Any) -> str:
    return ", ".join(v) if isinstance(v, list) else str(v or "")


def _switches(b: dict) -> str:
    from . import flags
    return f"DATA {'on' if flags.data_on(b) else 'off'}, RUN {'on' if flags.run_on(b) else 'off'}"


def _schedule_lines(b: dict) -> list[str]:
    row = db.q1("SELECT doc, created_at, created_by FROM schedule_versions WHERE business_id=? ORDER BY id DESC LIMIT 1",
                (b["id"],))
    lines = []
    doc = db.jload(row["doc"], {}) if row else None
    if isinstance(doc, dict) and doc:
        lines.append(f"- Schedule (saved {_utc(row['created_at'])} by {row['created_by']}), timezone "
                     f"{doc.get('timezone') or '?'}; {_switches(b)}")
        for r in [r for r in doc.get("runs") or [] if isinstance(r, dict)][:24]:
            when = (f"every {r['every']}" + (f" from {r['anchor']}" if r.get("anchor") else "")
                    + (f" on {r['anchor_date']}, one grid across days" if r.get("anchor_date") else "")
                    if r.get("every") else f"{_days(r.get('days'))} at {r.get('at')}")
            lines.append(f"  - run “{r.get('name') or r.get('id')}”: {when}" + ("" if r.get("enabled", True) else " (off)"))
        for e in [e for e in doc.get("events") or [] if isinstance(e, dict)][:30]:
            lines.append(f"  - market event “{e.get('name') or e.get('id')}” ({e.get('kind')}): "
                         f"{e.get('date') or _days(e.get('days'))} at {e.get('at')}")
    elif b.get("cadence"):
        lines.append(f"- No schedule saved; a new menu every {b['cadence']} ({_switches(b)})")
    else:
        lines.append("- No schedule yet")
    if b.get("next_cycle_at"):
        lines.append(f"- Next menu due {_utc(b['next_cycle_at'])}")
    return lines


def _menu_lines(b: dict) -> list[str]:
    rows = db.q("SELECT seq, status, phase, trigger_label, created_at, closed_at, error, note, steps_back FROM menus "
                "WHERE business_id=? ORDER BY seq DESC LIMIT 5", (b["id"],))
    if not rows:
        return ["- No menu assembled yet"]
    return [f"- Menu #{m['seq']} {m['status']}" + (f" (phase {m['phase']})" if m["status"] == "assembling" else "")
            + f" — {m['trigger_label'] or 'started'} {_utc(m['created_at'])}"
            + (f", closed {_utc(m['closed_at'])}" if m["closed_at"] else "")
            + (f", stepped back {m['steps_back']}×" if m["steps_back"] else "")
            + (f" — error: {_clip(m['error'], 200)}" if m["error"] else "")
            + (f" — note: {_clip(m['note'], 200)}" if m["note"] else "") for m in rows]


def _attempt_window() -> tuple[float, int]:
    try:
        from . import cleanup
        return float(cleanup.setting("fit_attempt_days")), int(cleanup.setting("fit_attempts_max"))
    except Exception:
        return 7.0, 5


def _risk_parts(p: dict) -> list[str]:
    if not p.get("risk"):
        return []
    from .attempts import risk_parts
    return risk_parts(p)


def _attempt_lines(b: dict) -> list[str]:
    days, most = _attempt_window()
    rows = db.q("SELECT a.seq, a.status, a.outcome, a.params, a.error, a.note, a.created_at, m.seq menu_seq "
                "FROM fit_attempts a LEFT JOIN menus m ON m.id=a.menu_id WHERE a.business_id=? AND a.forgotten_at IS NULL "
                "AND a.created_at>=? ORDER BY a.created_at DESC LIMIT ?", (b["id"], time.time() - days * DAY, most))
    if not rows:
        return ["- No fit attempt in the robots' memory"]
    from .fit_window import short
    from .label_policy import blank_params_words
    out = []
    for a in rows:
        p = db.jload(a["params"], {}) or {}
        cc = _num(p.get("confidence_correction"))
        win = p34.norm_window(p.get("window"))
        out.append(f"- Attempt #{a['seq']}" + (f" (menu #{a['menu_seq']})" if a["menu_seq"] else "")
                   + f" {_utc(a['created_at'])}: model {p.get('model') or 'default'}"
                   + (f", selectivity {cc:+g}" if cc is not None else "")
                   + (f", {short(win)}" if win else "")
                   + (", outcomes: observed only" if p34.norm_policy(p.get("label_policy")) != "all" else "")
                   + (f", {blank_params_words(p34.norm_blank(p.get('label_blank')))}"
                      if p34.norm_blank(p.get("label_blank")) else "")
                   + "".join(f", {w}" for w in _risk_parts(p))
                   + f" — {a['outcome'] or a['status']}"
                   + (f" — error: {_clip(a['error'], 200)}" if a["error"] else "")
                   + (f" — note: {_clip(a['note'], 200)}" if a["note"] else ""))
    return out


def _portfolio_lines(b: dict, cur: str) -> list[str]:
    rows = db.q("SELECT id, status, title, json_array_length(CASE WHEN json_valid(lines) THEN lines ELSE '[]' END) n, "
                "capital, expected_profit, realized_pnl, committed_at, created_at, meta FROM trades "
                "WHERE business_id=? ORDER BY id DESC LIMIT 10", (b["id"],))
    if not rows:
        return ["- No portfolio yet"]
    return [f"- Portfolio #{t['id']} {t['status']}" + (f" “{_clip(t['title'], 80)}”" if t["title"] else "")
            + f": {t['n'] or 0} lines" + _sized_note(t)
            + f", capital {_money(t['capital'], cur)}, expected {_expected(t, cur)}"
            + (f", realised {_money(t['realized_pnl'], cur)}" if t["realized_pnl"] is not None else "")
            + f" ({'placed ' + _utc(t['committed_at']) if t['committed_at'] else 'created ' + _utc(t['created_at'])})"
            for t in rows]


def _expected(t: dict, cur: str) -> str:
    """The expected profit — marked when it is a pro-rata estimate (a size or a placement at lower quantities)."""
    from . import sizing
    return sizing.profit_words(t, _money(t["expected_profit"], cur))


def _sized_note(t: dict) -> str:
    meta = db.jload(t.get("meta"), {}) or {}
    size, sp = meta.get("size"), meta.get("size_placed")
    if isinstance(sp, dict) and t.get("committed_at"):
        placed = meta.get("placed_keys")
        n = len(placed) if isinstance(placed, list) else t["n"] or 0
        return f", placed {n} of {t['n'] or 0} lines"
    if isinstance(size, dict):
        return f", sized to {size.get('n_lines')} of {t['n'] or 0} lines"
    return ""


def _position_lines(b: dict, cur: str) -> list[str]:
    rows = db.q(f"SELECT id, key, status, qty, cost_basis, pnl_so_far, source, trade_id FROM positions "
                f"WHERE business_id=? AND status IN ({_marks(len(LIVE_POSITIONS))}) AND gone_at IS NULL "
                f"ORDER BY updated_at DESC LIMIT 50", (b["id"], *LIVE_POSITIONS))
    out = [f"- Position {p['id']} {p['status']}" + (f" — item {p['key']}" if p["key"] else "")
           + f": qty {p['qty'] if p['qty'] is not None else '?'}, cost basis {_money(p['cost_basis'], cur)}"
           + (f", P&L so far {_money(p['pnl_so_far'], cur)}" if p["pnl_so_far"] is not None else "")
           + f", from {p['source']}" + (f", portfolio #{p['trade_id']}" if p["trade_id"] else "") for p in rows]
    if not out:
        out = ["- No open position"]
    try:
        from . import ledger
        holds = [h for h in (ledger.held(b) or {}).values() if isinstance(h, dict)]
    except Exception as e:
        holds = []
        out.append(f"- (held items unavailable: {e})")
    if holds:
        out.append(f"- Held items left out of new carts ({len(holds)}):")
        out += [f"  - {h.get('key')}: {h.get('label') or h.get('why')}" for h in holds[:50]]
    return out


def _question_lines(b: dict) -> list[str]:
    rows = db.q("SELECT id, title, body FROM tasks WHERE business_id=? AND list='question' AND status='open' "
                "ORDER BY id DESC LIMIT 10", (b["id"],))
    if not rows:
        return ["- No open question"]
    return [f"- Question #{q['id']}: {_clip(q['title'], 200)}" + (f" — {_clip(_plain(q['body']), 300)}" if q["body"]
                                                                   else "") for q in rows]


def export_md(b: dict) -> str:
    b = db.business(b["id"]) or b
    desc, item = b.get("description") or "", b.get("line_item") or ""
    if not item.strip():
        item = default_line_item(b, _market(b))
    cur = str((b.get("params") or {}).get("currency") or "").strip()[:12]
    folder = pathlib.Path(b["folder"])
    known = _secrets()
    try:
        from . import vault
        mailed = set(vault.all_business_codes()) - set(vault.code_values())
    except Exception:
        mailed = set()
    known_edit = [s for s in known if s not in mailed]
    disc = _clip(_read_head(folder / "research" / "discovery.md", 6001), 6000).strip()
    mem = _read_tail(folder / "memory" / "MEMORY.md", 3000).strip()
    state = "\n".join([
        f"As of {_utc(time.time())}.", "",
        "## Stage and status", *_state_lines(b), "",
        "## Data", *_data_lines(b), "",
        "## Schedule", *_schedule_lines(b), "",
        "## Last 5 menus", *_menu_lines(b), "",
        "## Fit attempts in the robots' memory", *_attempt_lines(b), "",
        "## Portfolios", *_portfolio_lines(b, cur), "",
        "## Open positions and held items", *_position_lines(b, cur), "",
        "## Open questions to the member", *_question_lines(b), "",
        "## Discovery notes (excerpt)", disc or "(research/discovery.md not written yet)", "",
        "## The robot's memory (excerpt)", mem or "(nothing remembered yet)", "",
    ])
    return "\n".join([
        f"<!-- hcb:export business={b['id']} at={int(time.time())} description={_sha8(b.get('description'))} "
        f"line_item={_sha8(b.get('line_item'))} -->",
        f"# {b['name']} — contract for review", "", HOW_TO, "",
        "# EDIT 1 — Business description", "<!-- hcb:begin business_description -->",
        _births_out(_redact_known(desc.strip(), known_edit, EDIT_SECRET_MIN))[0], "<!-- hcb:end business_description -->", "",
        "# EDIT 2 — Decision line item", "<!-- hcb:begin decision_line_item -->",
        _births_out(_redact_known(item.strip(), known_edit, EDIT_SECRET_MIN))[0], "<!-- hcb:end decision_line_item -->", "",
        "# READ ONLY — current state (do not return this part)",
        _redact(state, known, b),
    ])


_EXPORT_RE = re.compile(r"<!--[ \t]{0,20}hcb:export[ \t]{1,20}([^>\n]{0,500}?)[ \t]{0,20}-->")
_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*(?:([A-Za-z]+)[ \t]*)?$")
_HEAD_RE = re.compile(r"^(?:#{1,2}[ \t]+(?:[*_]+[ \t]*)?EDIT[ \t]*([12])\b.*"
                      r"|#[ \t]+(?:[*_]+[ \t]*)?READ[ \t]+ONLY\b.*"
                      r"|##[ \t]+(?:[*_]+[ \t]*)?READ[ \t]+ONLY\b.*(?:current state|do not return).*)$", re.M | re.I)
_STRAY_RE = re.compile(r"^[ \t]*<!--\s*hcb:(?:begin|end)\s+\w+\s*-->[ \t]*\n?", re.M)


def _unfence(text: str) -> str:
    lines = text.split("\n")
    first = next((i for i, line in enumerate(lines) if _EXPORT_RE.search(line) or "hcb:begin" in line
                  or _HEAD_RE.match(line)), None)
    if first is None:
        return text
    opener = None
    for i in range(first - 1, -1, -1):
        m = _FENCE_RE.match(lines[i])
        if m and (m.group(2) or "").lower() in ("", "markdown", "md"):
            opener = (i, m.group(1))
            break
    if opener is None:
        return text
    i, fence = opener
    for j in range(len(lines) - 1, i, -1):
        m = _FENCE_RE.match(lines[j])
        if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2):
            return "\n".join(lines[i + 1:j])
    return "\n".join(lines[i + 1:])


def _part(text: str, name: str, number: str) -> str | None:
    begin = re.search(rf"<!--\s*hcb:begin\s+{name}\s*-->", text)
    end = re.compile(rf"<!--\s*hcb:end\s+{name}\s*-->").search(text, begin.end()) if begin else None
    if begin and end:
        return _STRAY_RE.sub("", text[begin.end():end.start()]).strip()
    heads = list(_HEAD_RE.finditer(text))
    for k, h in enumerate(heads):
        if h.group(1) == number:
            end = heads[k + 1].start() if k + 1 < len(heads) else len(text)
            return _STRAY_RE.sub("", text[h.end():end]).strip()
    return None


def _param_line(line: str) -> tuple[str, str] | None:
    s = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line).strip()
    if ":" not in s:
        return None
    label, value = s.split(":", 1)
    return label.strip().strip("*_ ").strip(), value.strip().lstrip("_").strip(" *").strip()


_PARAMS_HEAD = re.compile(r"^##[ \t]+[*_]*Parameters[*_]*[ \t]*$", re.M | re.I)


def _normalise(desc: str, current: dict) -> tuple[str, dict | None, list[str]]:
    """(description with ONE canonical Parameters block, the parameters it states, lines that are not parameters)."""
    desc = desc.replace("\r\n", "\n")
    s, e = desc.find(prompts.PARAMS_START), desc.find(prompts.PARAMS_END)
    if s >= 0 and e > s:
        body_start, body_end, region_end = s + len(prompts.PARAMS_START), e, e + len(prompts.PARAMS_END)
        last = None
        for last in _PARAMS_HEAD.finditer(desc, 0, s):
            pass
        region_start = last.start() if last and not desc[last.end():s].strip() else s
        tail = desc[region_end:]
        tail = tail if not tail or tail.startswith("\n") else "\n" + tail
    else:
        m = _PARAMS_HEAD.search(desc)
        if not m:
            return desc, None, []
        region_start, body_start = m.start(), m.end()
        nxt = re.search(r"^#{1,2}[ \t]+\S", desc[body_start:], re.M)
        body_end = region_end = body_start + (nxt.start() if nxt else len(desc) - body_start)
        tail = desc[region_end:]
        tail = "\n\n" + tail if tail else "\n"
    by_label = {v.lower(): k for k, v in schemas.PARAM_LABELS.items()} | {k: k for k in schemas.PARAM_KEYS}
    parsed: dict[str, str] = {}
    ignored: list[str] = []
    for line in desc[body_start:body_end].splitlines():
        if not line.strip() or line.strip().startswith("<!--"):
            continue
        kv = _param_line(line)
        if kv and kv[0].lower() in by_label:
            parsed[by_label[kv[0].lower()]] = kv[1]
        elif kv and kv[0]:
            ignored.append(_clip(kv[0], 60))
        else:
            ignored.append(_clip(_plain(line[:300]), 60))
    block = prompts.params_block({**(current or {}), **parsed})
    return desc[:region_start] + block + tail, parsed, ignored


def normalise_params(desc: str, current: dict) -> tuple[str, dict | None]:
    """(description, parsed parameters)."""
    text, parsed, _ = _normalise(desc, current)
    return text, parsed


DIFF_EXACT_CELLS = 250_000
DIFF_CELLS_MAX = 25_000_000


def _diff(old: str, new: str) -> tuple[int, int]:
    """(added, removed) lines from `old` to `new`."""
    a, b = _norm(old).split("\n"), _norm(new).split("\n")
    cells = len(a) * len(b)
    if cells > DIFF_CELLS_MAX:
        ca, cb = collections.Counter(a), collections.Counter(b)
        return sum((cb - ca).values()), sum((ca - cb).values())
    added = removed = 0
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=cells > DIFF_EXACT_CELLS)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return added, removed


def _changed_part(old: str, new: str) -> dict:
    added, removed = _diff(old, new)
    return {"text": new, "changed": _norm(old) != _norm(new), "added": added, "removed": removed}


def parse_import(b: dict, text: str) -> dict:
    """What an assistant's reply would change — nothing is written."""
    b = db.business(b["id"]) or b
    text = _unfence((text or "").replace("\r\n", "\n").replace("\r", "\n"))
    hdr = _EXPORT_RE.search(text)
    attrs = dict(re.findall(r"(\w+)=(\S+)", hdr.group(1))) if hdr else {}
    desc, item = _part(text, "business_description", "1"), _part(text, "decision_line_item", "2")
    out: dict[str, Any] = {"description": None, "line_item": None, "params": None, "warnings": []}
    warnings = out["warnings"]
    if desc is None and item is None:
        warnings.append("Neither part was found — paste the complete file the assistant returned, with its "
                        "“# EDIT 1” and “# EDIT 2” headings.")
        return out
    if not hdr:
        warnings.append("The reply has no export header (chat apps often drop it), so the app cannot tell what "
                        "changed here since you exported — check every change before applying.")
    elif attrs.get("business") and attrs["business"] != b["id"]:
        other = db.q1("SELECT name FROM businesses WHERE id=?", (attrs["business"],))
        warnings.append(f"This file was exported from “{other['name']}”, not from this business — applying copies its "
                        "parts here." if other else
                        "This file was exported from another business — applying copies its parts here.")
    if attrs.get("business") in (None, b["id"]):
        desc = desc and _births_back(desc, b.get("description") or "")
        item = item and _births_back(item, b.get("line_item") or "")
    if _BIRTH_MARK_RE.search(f"{desc or ''}\n{item or ''}"):
        warnings.append("The reply holds “[redacted: date of birth …]” where no date of this business belongs — take the "
                        "mark out of the reply before applying.")
    at = _num(attrs.get("at"))
    if desc is None:
        warnings.append("Description not in the reply — unchanged.")
    else:
        if attrs.get("description") and attrs["description"] != _sha8(b.get("description")):
            ch = b["meta"].get("description_changed") or {}
            detail = (f" ({_who_label(ch.get('by'))}, {_ago(ch.get('at'))})"
                      if ch.get("at") and ch.get("by") and (at is None or float(ch["at"]) >= at - 1) else "")
            warnings.append(f"The description changed since you exported it{detail} — applying replaces those changes.")
        new, parsed, ignored = _normalise(desc, b.get("params") or {})
        out["description"] = _changed_part(b.get("description") or "", new)
        n = len(new.strip())
        if n < DESCRIPTION_MIN:
            warnings.append(f"The description in the reply has only {n} characters — it looks cut off and cannot be "
                            "applied.")
        if parsed is None:
            warnings.append("The description in the reply has no Parameters section — the current parameters stay.")
        else:
            cur = b.get("params") or {}
            changed = {k: [str(cur.get(k) or ""), v] for k, v in parsed.items()
                       if str(v).strip() != str(cur.get(k) or "").strip()}
            out["params"] = {"changed": changed} if changed else None
        if ignored:
            warnings.append("Lines of the Parameters section that are not parameters were left out: "
                            + ", ".join(f"“{x}”" for x in ignored[:8]) + " — put them in the description's text.")
    if item is None:
        warnings.append("Line item not in the reply — unchanged.")
    else:
        if attrs.get("line_item") and attrs["line_item"] != _sha8(b.get("line_item")):
            who = {"member": "by you", "robot": "by the robot"}.get(b.get("line_item_source") or "", "")
            detail = f" ({who}, {_ago(b.get('line_item_at'))})" if who and b.get("line_item_at") else ""
            warnings.append(f"The line item changed since you exported it{detail} — applying replaces those changes.")
        shown = b.get("line_item") or default_line_item(b, _market(b))
        out["line_item"] = _changed_part(shown, _norm(item))
        n = len(item.strip())
        if n < LINE_ITEM_MIN or n > LINE_ITEM_MAX:
            warnings.append(f"The line item in the reply has {n:,} characters ({LINE_ITEM_MIN}–{LINE_ITEM_MAX:,} fit) — "
                            "it cannot be applied.")
        if "<!-- hcb:" in item:
            warnings.append("The line item in the reply carries <!-- hcb:… --> comments — remove them before applying.")
    return out


def apply_import(bid: str, parts: dict, *, who: str = "member") -> dict:
    """Apply the parts the member confirmed: {description?, line_item?, params?"""
    b = db.business(bid)
    if not b:
        raise Invalid(["unknown business"])
    parts = parts if isinstance(parts, dict) else {}
    errs = _unknown(parts, {"description", "line_item", "params"})
    desc, item, params = parts.get("description"), parts.get("line_item"), parts.get("params")
    if desc is None and item is None and not params:
        errs.append("nothing to apply: send description, line_item or params")
    if desc is not None:
        errs += _description_errors(desc)
    if item is not None:
        errs += _text_errors(item, "line_item")
    if params is not None:
        errs += _params_errors(params)
    if who not in ("member", "robot"):
        errs.append(f"who: member | robot (not {who!r})")
    if errs:
        raise Invalid(errs)
    from . import businesses
    applied, unchanged = [], []
    tag = f"{who} (from the reviewed .md)"
    if desc is not None:
        text, _ = normalise_params(desc, b["params"] or {})
        if _norm(text) != _norm(b.get("description")):
            businesses.set_description(bid, text, who=tag, promote=True)
            applied.append("description")
        else:
            unchanged.append("description")
    if params:
        cur = db.business(bid)["params"] or {}
        diff = {k: str(v) for k, v in params.items() if str(v).strip() != str(cur.get(k) or "").strip()}
        if diff:
            businesses.set_params(bid, diff, who=tag, promote=True)
            applied.append("params")
        else:
            unchanged.append("params")
    if item is not None:
        r = set_line_item(bid, item, who=who)
        (applied if r["stored"] == "applied" else unchanged).append("line_item")
    events.state(bid, "market")
    events.state(bid, "business")
    return {"ok": True, "applied": applied, "unchanged": unchanged}



def _feasibility(b: dict) -> dict:
    path = pathlib.Path(b["folder"]) / "research" / "discovery.md"
    try:
        size = path.stat().st_size
    except OSError:
        size = None
    excerpt = _clip(_read_head(path, 1501).strip(), 1500) if size else ""
    ds = db.q1("SELECT measured FROM data_status WHERE business_id=?", (b["id"],)) or {}
    checks = [c for c in _shown(b, db.jload(ds.get("measured"), {}) or {}).get("readiness") or [] if isinstance(c, dict)]
    counts = {k: sum(1 for c in checks if c.get("state") == k) for k in ("pass", "warn", "fail", "todo")}

    def details(state: str) -> str:
        return _clip("; ".join(f"{c.get('check')}: {c.get('detail')}" for c in checks if c.get("state") == state), 600)

    if not checks:
        label = "Discovery written — no data checked yet" if size else "Not assessed yet"
        text = ("The P34 data checks run when the first tables appear (stage Collect data)." if size else
                "Discovery writes research/discovery.md: where the data comes from, what it costs and whether P34 "
                "can learn from it. The P34 data checks run when the first tables appear.")
    elif counts["fail"]:
        label, text = f"Not ready for P34 — {_plural(counts['fail'], 'check')} failing", details("fail")
    elif counts["warn"]:
        label, text = f"Usable for P34 — {_plural(counts['warn'], 'warning')}", details("warn")
    else:
        label, text = "Data ready for P34", f"All {counts['pass']} data checks pass."
    if checks and counts["todo"] and not counts["fail"]:
        text += f" {_plural(counts['todo'], 'check')} not run yet."
    if checks and not counts["fail"] and b.get("stage") == "assemble":
        from . import applicability
        try:
            held = not applicability.gate(b, "assemble")[0]
        except Exception:
            held = False
        if held:
            text += " " + applicability.WORDS_UI["feasibility_held"]
    return {"discovery": {"exists": size is not None, "bytes": size or 0, "excerpt": excerpt},
            "readiness": counts, "label": label, "text": text.strip()}


def market_view(b: dict) -> dict:
    b = db.business(b["id"]) or b
    src = b.get("line_item_source") or ""
    src = src if src in SOURCES else ""
    item = _shown_line_item(b)
    if not (b.get("line_item") or "").strip():
        src = ""
    prop = b["meta"].get("line_item_proposal") or None
    if prop:
        added, removed = _diff(item, prop.get("text") or "")
        prop = {"text": prop.get("text") or "", "why": prop.get("why") or "", "at": prop.get("at"),
                "added": added, "removed": removed, "label": "The robot proposes a new line item"}
    from . import businesses
    rows = family(b)
    from .orchestrator import robot_slots
    slots = max(1, robot_slots())
    from . import descriptions
    return {
        "line_item_title": descriptions.WORDS_UI["line_item_title"],
        "line_item": item, "line_item_source": src, "source_label": SOURCE_LABELS[src],
        "source_text": SOURCE_TEXTS[src] if src or b["stage"] in SETUP_EARLY else NOT_SAVED_LATE,
        "line_item_at": b.get("line_item_at"),
        "proposal": prop, "description_summary": businesses.summary(b),
        "params": [{"key": k, "label": label, "value": str((b.get("params") or {}).get(k) or "")}
                   for k, label, _ in schemas.PARAMS],
        "feasibility": _feasibility(b),
        "family": rows, "family_footer": family_footer(b, rows),
        "export_url": f"api/businesses/{b['id']}/contract.md",
        "variant_start_note": f"Starting it runs a robot now: it shares this machine's {_plural(slots, 'robot slot')} "
                              "and the daily robot spend limit.",
    }


def lane(b: dict) -> dict:
    """The Market lane of the workflow map: who wrote the line item, a pending proposal, how many variants."""
    src = b.get("line_item_source") or ""
    meta = b.get("meta") if isinstance(b.get("meta"), dict) else db.jload(b.get("meta"), {}) or {}
    root = _root(b)
    n = (db.q1("SELECT COUNT(*) n FROM businesses WHERE id=? OR family_id=?", (root, root)) or {}).get("n") or 1
    early = b.get("stage") in SETUP_EARLY
    if meta.get("line_item_proposal"):
        state, label = "attention", "The robot proposes a new line item"
    elif src in ("robot", "member"):
        state, label = "ok", "Line item by you" if src == "member" else "Line item by the robot"
    elif early:
        state, label = "working", "Line item from the template"
    elif src == "template":
        state, label = "attention", "Line item still from the template"
    else:
        state, label = "attention", "No line item saved yet"
    text = line_item_excerpt(b, 120) or ("The robot writes the decision line item during discovery." if early else
                                         "Save one on the Market tab: P34 reads it with the description.")
    return {"id": "market", "title": "Market", "tab": "market", "state": state, "label": label, "text": text,
            "numbers": [{"label": "variants", "value": str(n)}] if n > 1 else []}



def _invalid(e: Invalid) -> HTTPException:
    return HTTPException(422, {"errors": e.errors})


PROPOSAL_CATEGORY = "line_item_proposal"
APPLY_OPTION = "Apply the robot's proposed line item"
KEEP_OPTION = "Keep the current line item"
_DECIDES_RE = re.compile(r"\b(?:appl(?:y|ies|ied|ying)|approv\w*|accept\w*|adopt\w*|reject\w*|declin\w*)\b|"
                         r"\b(?:use|switch to|keep|stay with|go with)\s+(?:the\s+|my\s+|your\s+|its\s+)?"
                         r"(?:proposed|pending|new|current|old|robot'?s|existing)\b", re.IGNORECASE)
_YES_NO_RE = re.compile(r"^\s*(?:yes|no)\b", re.IGNORECASE)
_ASKS_DECIDE_RE = re.compile(r"\b(?:appl(?:y|ies|ied|ying)|approv\w*|accept\w*|adopt\w*)\b(?!\s+to\b)[^.?!\n]{0,80}?"
                             r"(?:line[\s_-]*item|\bproposal\b)", re.IGNORECASE)
_ABOUT_RE = re.compile(r"line[\s_-]*item|\bproposal\b", re.IGNORECASE)
_DESCRIPTION_RE = re.compile(r"\bdescription\b", re.IGNORECASE)
_LINE_ITEM_RE = re.compile(r"line[\s_-]*item", re.IGNORECASE)


def _decides(option: str) -> bool:
    return bool(_DECIDES_RE.search(option) or _YES_NO_RE.search(option))


PROPOSAL_WORDS = {
    "plain": "your line item proposal waits for the member, and an answer to a plain question decides nothing (only "
             "the member's Apply does) — ask with `--proposal line-item`: the app adds the options that apply it or "
             f"keep the current one (“{APPLY_OPTION}” / “{KEEP_OPTION}”), and the member's answer does it",
    "flag": "--proposal: line-item (your pending decision line item proposal) or description (your pending "
            "business description proposal)",
    "with": "--proposal asks about your proposed line item: not with --vault, --outcomes or --applicability",
    "where": "--proposal is the business's own question (its decision line item): ask without --menu or --portfolio",
    "none": "no line item proposal of yours waits for the member — `hcb line-item set` makes one (applied at once "
            "while the business does not operate and the member did not write the current one)",
    "ours": f"only the app's options decide the proposal (“{APPLY_OPTION}” / “{KEEP_OPTION}”, added for you) — "
            "leave out yours that apply, approve, accept, keep or reject it (others are yours)",
    "changed": "your line item proposal changed while you asked — ask again about the one pending now",
    "asked": "The member's “{apply}” applies exactly the text this question shows; a newer `hcb line-item set` "
             "withdraws it.",
    "context": "The robot's proposed line item (the Market tab shows what changes):",
    "withdrawn": "Your question #{tid} about your line item proposal was withdrawn — {why}. Ask about the pending one "
                 "with `hcb ask \"…\" --proposal line-item` if you still need the member's word.",
    "steer": {True: "The member applied your proposed decision line item (question #{tid}) — decision_line_item.md "
                    "has it now.",
              False: "The member kept the current decision line item and rejected your proposal (question #{tid})."},
}
APP = "the app"
MOOT = {"card_apply": "Applied on the Market tab", "card_reject": "The proposal was rejected on the Market tab",
        "own": "The member saved this line item themselves"}


def decide_proposal(bid: str, apply: bool, *, note: str = "proposed by the robot, applied by the member",
                    question: int | None = None, who: str = caller.MEMBER) -> dict:
    from . import business_change
    with db._write_lock:
        b = db.business(bid)
        prop = (b["meta"].get("line_item_proposal") if b else None) or None
        if not prop:
            raise LookupError("no line item proposal")
        if question is not None and prop.get("question") != question:
            raise LookupError(f"the robot's proposal changed since question #{question} was asked")
        late = business_change.overtaken(bid, prop.get("at")) if apply or who == APP else ""
        if who == APP and not late:
            return prop
        if apply and not late and _text_errors(prop.get("text")):
            raise ValueError("This proposal cannot be applied any more — ask the robot for a new one.")
        db.merge_meta(bid, line_item_proposal=None)
    if late:
        events.emit("supervisor", f"the robot's line item proposal is put away — {late}", business_id=bid)
    elif apply:
        if _norm(prop.get("text")) != _norm(b.get("line_item")):
            _store(bid, _norm(prop["text"]), "member", why=prop.get("why") or "", note=note)
    else:
        events.system(bid, "the member rejected the robot's line item proposal")
    events.state(bid, "market")
    if question is None:
        _proposal_moot(bid, late or MOOT["card_apply" if apply else "card_reject"], who=APP if late else who)
    if late and apply:
        raise business_change.Overtaken(late)
    return prop


def _proposal_moot(bid: str, words: str | None, *, who: str = caller.MEMBER, withdrawn: str = "") -> None:
    for t in db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=?",
                  (bid, PROPOSAL_CATEGORY)):
        try:
            if words is None:
                db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                     (time.time(), t["id"]))
                events.state(bid, "tasks")
                _went_on(t, PROPOSAL_WORDS["withdrawn"].format(tid=t["id"], why=withdrawn or "it is moot"))
            else:
                from . import app as _app
                _app._answer_task(t["id"], words, who=who)
        except Exception as e:
            events.emit("error", f"question #{t['id']} about the line item proposal could not be closed: {e}",
                        business_id=bid)
    if words is not None:
        held_answers(bid, (APPLY_OPTION, KEEP_OPTION), "line item", words, who)


def proposal_question(b: dict) -> dict | None:
    qid = ((b.get("meta") or {}).get("line_item_proposal") or {}).get("question")
    return db.q1("SELECT * FROM tasks WHERE id=? AND list='question' AND status='open'", (qid,)) if qid else None


def tag_question(b: dict, tid: int) -> int | None:
    seen = ((b.get("meta") or {}).get("line_item_proposal") or {}).get("at")
    keep = None
    with db._write_lock:
        cur = db.business(b["id"]) or b
        prop = cur["meta"].get("line_item_proposal") or {}
        if prop and seen is not None and prop.get("at") == seen:
            other = prop.get("question")
            if other and other != tid and db.q1("SELECT 1 FROM tasks WHERE id=? AND status='open'", (other,)):
                keep = other
            else:
                db.merge_meta(b["id"], line_item_proposal={**prop, "question": tid})
                return tid
    db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'", (time.time(), tid))
    events.state(b["id"], "tasks")
    return keep


def ask_category(ctx: dict, b: dict, body: dict, errs: list[str]) -> str | None:
    from . import business_change
    prop = (b.get("meta") or {}).get("line_item_proposal")
    opts = [str(o) for o in body.get("options")] if isinstance(body.get("options"), list) else []
    flag = body.get("proposal")
    if flag == "description":
        return None
    if not flag:
        said = " ".join([str(body.get("question") or ""), str(body.get("context") or ""), *opts])
        if prop and (_ASKS_DECIDE_RE.search(str(body.get("question") or ""))
                     or (_ABOUT_RE.search(said) and any(_decides(o) for o in opts))) \
                and not ((b.get("meta") or {}).get("description_proposal") and _DESCRIPTION_RE.search(said)
                         and not _LINE_ITEM_RE.search(said)):
            errs.append(PROPOSAL_WORDS["plain"])
        return None
    if flag != "line-item":
        errs.append(PROPOSAL_WORDS["flag"])
    elif body.get("vault") or body.get("outcomes") or body.get("applicability"):
        errs.append(PROPOSAL_WORDS["with"])
    elif body.get("menu") not in (None, "") or body.get("portfolio") not in (None, ""):
        errs.append(PROPOSAL_WORDS["where"])
    elif not prop or (late := business_change.overtaken(b["id"], prop.get("at"))):
        errs.append(late if prop else PROPOSAL_WORDS["none"])
    elif any(_decides(o) for o in opts):
        errs.append(PROPOSAL_WORDS["ours"])
    else:
        register_hooks()
        return PROPOSAL_CATEGORY
    return None


def with_proposal_options(opts: list | None) -> list:
    """The app's Apply / Keep first, then the robot's own options (none of which decides it: ask_category)."""
    return [APPLY_OPTION, KEEP_OPTION] + list(opts or [])


def proposal_context(b: dict, context: str) -> str:
    """The question's text: the robot's context, then the whole proposed line item the member's Apply takes."""
    from .schemas import TASK_TEXT_MAX
    prop = (b.get("meta") or {}).get("line_item_proposal") or {}
    out = (context.strip() + "\n\n" if context.strip() else "") + PROPOSAL_WORDS["context"] + "\n" + \
        _norm(prop.get("text"))
    return out[:TASK_TEXT_MAX]


def _went_on(task: dict, steer: str) -> None:
    from . import member_asks, orchestrator
    bid = task["business_id"]
    b = db.business(bid)
    if not b or b.get("status") != "needs_user" or task.get("ref") == member_asks.APP_REF:
        return
    if orchestrator.diagnosis_went_on(task, steer):
        return
    last = orchestrator.last_main(bid)
    blocked_on_it = bool(last and last.get("signal") == "blocked" and task.get("run_id") == last["id"]
                         and not orchestrator.run_question(bid, last["id"]))
    if blocked_on_it or orchestrator.waited_question(bid) is None:
        orchestrator.resume(bid, steer, who=task.get("answered_by") or caller.MEMBER)


def _put_away(task: dict, e: Exception) -> str:
    from . import business_change
    if isinstance(e, business_change.Overtaken):
        return str(e)
    return business_change.overtaken(task["business_id"], task.get("created_at")) if isinstance(e, LookupError) else ""


def _not_applied(task: dict, what: str, words: str) -> None:
    from . import member_tasks
    bid, tid = task["business_id"], task["id"]
    db.x("UPDATE tasks SET answer=?, answered_by=? WHERE id=?", (words, APP, tid))
    events.state(bid, "tasks")
    member_tasks.tell(tid, words)
    db.notify(bid, "info", f"“{(db.business(bid) or {}).get('name') or bid}”, question #{tid}: {words}", task_id=tid)
    _went_on(task, f"Question #{tid} about your {what} proposal: {words}")


def held_answers(bid: str, options: tuple[str, str], what: str, words: str, who: str) -> None:
    for tid in ((db.business(bid) or {}).get("meta") or {}).get("answers_held") or []:
        t = db.q1("SELECT * FROM tasks WHERE id=? AND status='answered' AND answer IN (?,?)", (tid, *options))
        if t and who != APP:
            db.x("UPDATE tasks SET answer=?, answered_by=? WHERE id=?", (words, who, tid))
        elif t and t["answer"] == options[0]:
            _not_applied(t, what, words)


def _answer_hook(task: dict, answer: str) -> bool:
    """Answers to a robot's `hcb ask --proposal line-item` question (the member's own: watch.answer_rule)."""
    if (task.get("category") or "") != PROPOSAL_CATEGORY or not task.get("business_id"):
        return False
    words = " ".join(str(answer or "").split())
    bid, tid = task["business_id"], task.get("id")
    who = task.get("answered_by") or caller.MEMBER
    if words in MOOT.values() or who == APP:
        _went_on(task, f"Question #{tid} about your line item proposal: {words.rstrip('.')}.")
        return True
    if words not in (APPLY_OPTION, KEEP_OPTION):
        return False
    if not caller.is_member(who):
        events.emit("supervisor", f"the robot's proposed line item is the member's to apply — {who}'s answer to "
                                  f"question #{tid} is not acted on", business_id=bid)
        return True
    apply = words == APPLY_OPTION
    try:
        decide_proposal(bid, apply, note=f"proposed by the robot, applied by the member (question #{tid})",
                        question=tid)
    except (LookupError, ValueError) as e:
        late, b = _put_away(task, e), db.business(bid)
        if apply and late:
            _not_applied(task, "line item", late)
            return True
        if not apply and (late or b and not b["meta"].get("line_item_proposal")):
            _went_on(task, PROPOSAL_WORDS["steer"][False].format(tid=tid))
            return True
        events.emit("supervisor", f"question #{tid}: the robot's line item proposal was not "
                                  f"{'applied' if apply else 'rejected'} — {e}", business_id=bid)
        return False
    events.emit("supervisor", f"question #{tid}: the member {'applied' if apply else 'rejected'} the robot's "
                              "proposed decision line item", business_id=bid)
    _went_on(task, PROPOSAL_WORDS["steer"][apply].format(tid=tid))
    return True


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)


def _business_chat(request: Request | None) -> bool:
    """The request is the Business chat's (bizchat_gate forces its agent name on every request of a chat turn)."""
    if request is None:
        return False
    try:
        from .bizchat_gate import agent_name
        name = agent_name()
    except Exception:
        name = "Business chat"
    c = caller.of(request)
    return bool(c.get("agent")) and c.get("name") == name


def _for_caller(view: dict, request: Request | None) -> dict:
    if not _business_chat(request):
        return view
    return {**view, "family": [r for r in view.get("family") or [] if r.get("is_self")], "family_footer": FAMILY_EMPTY}


@router.get("/api/businesses/{bid}/market")
def get_market(bid: str, request: Request = None):
    return _for_caller(market_view(_biz(bid)), request)


@router.put("/api/businesses/{bid}/line-item")
def put_line_item(bid: str, body: dict = Body(...), request: Request = None):
    _biz(bid)
    body = body if isinstance(body, dict) else {}
    errs = _unknown(body, {"text"}) + _text_errors(body.get("text"))
    if errs:
        raise HTTPException(422, {"errors": errs})
    try:
        r = set_line_item(bid, body["text"], who="member")
    except Invalid as e:
        raise _invalid(e)
    return {"ok": True, "stored": r["stored"], **_for_caller(market_view(db.business(bid)), request)}


@router.post("/api/businesses/{bid}/line-item/generate")
def post_generate(bid: str):
    """A line item written by the AI from what the business knows now — shown as a proposal, never saved here."""
    from . import archive
    b = _biz(bid)
    archive.refuse_if_archived(b)
    try:
        r = generate_line_item(b)
    except llm.BudgetExhausted as e:
        from . import orchestrator
        orchestrator.enter_budget_pause(str(e))
        raise HTTPException(402, "token budget exhausted")
    except llm.LLMError as e:
        raise HTTPException(409, str(e))
    shown = _shown_line_item(b)
    added, removed = _diff(shown, r["text"])
    return {**r, "changed": _norm(r["text"]) != _norm(shown), "added": added, "removed": removed}


@router.post("/api/businesses/{bid}/line-item/proposal")
def post_proposal(bid: str, body: dict = Body(...), request: Request = None):
    """Apply or reject the robot's pending line item."""
    b = _biz(bid)
    if not b["meta"].get("line_item_proposal"):
        raise HTTPException(404, "no line item proposal")
    if not isinstance(body, dict) or not isinstance(body.get("apply"), bool):
        raise HTTPException(422, {"errors": ["apply: true (use the robot's line item) or false (reject it)"]})
    try:
        decide_proposal(bid, body["apply"], who=caller.label(request) if request is not None else caller.MEMBER)
    except LookupError:
        raise HTTPException(404, "no line item proposal")
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, **_for_caller(market_view(db.business(bid)), request)}


@router.get("/api/businesses/{bid}/family")
def get_family(bid: str):
    b = _biz(bid)
    rows = family(b)
    return {"family": rows, "family_footer": family_footer(b, rows)}


@router.post("/api/businesses/{bid}/variants")
def post_variant(bid: str, body: dict = Body(...), request: Request = None):
    _biz(bid)
    from . import app as appmod, appstore, businesses, connections, ops
    full = ops.capacity_refusal()
    if full:
        raise HTTPException(409, full)
    try:
        nb = create_variant(bid, connections.owner_refusal(request) is None, **(body if isinstance(body, dict) else {}))
    except Invalid as e:
        raise _invalid(e)
    except businesses.NoRoom as e:
        raise HTTPException(409, str(e))
    except appstore.NotEntitled as e:
        raise appstore.refusal(e, request)
    return appmod._summary(db.business(nb["id"]))


@router.get("/api/businesses/{bid}/contract.md")
def get_contract_md(bid: str, inline: bool = False):
    b = _biz(bid)
    from . import businesses
    headers = {"Cache-Control": "no-store"}
    if not inline:
        headers["Content-Disposition"] = f'attachment; filename="{businesses._slug(b["name"])}-contract.md"'
    return Response(export_md(b), media_type="text/markdown; charset=utf-8", headers=headers)


@router.post("/api/businesses/{bid}/contract/import")
def post_import(bid: str, body: dict = Body(...)):
    """What an assistant's reply would change (nothing is written)."""
    b = _biz(bid)
    body = body if isinstance(body, dict) else {}
    text = body.get("text")
    errs = _unknown(body, {"text"})
    if not isinstance(text, str) or not text.strip():
        errs.append("text: the assistant's reply — the complete .md file it returned")
    elif len(text) > IMPORT_MAX:
        errs.append(f"text: at most {IMPORT_MAX:,} characters (this one has {len(text):,})")
    if errs:
        raise HTTPException(422, {"errors": errs})
    return parse_import(b, text)


@router.post("/api/businesses/{bid}/contract/apply")
def post_apply(bid: str, body: dict = Body(...), request: Request = None):
    """Apply the confirmed parts of an imported reply to this business (one confirm in the UI)."""
    _biz(bid)
    try:
        r = apply_import(bid, body if isinstance(body, dict) else {}, who="member")
    except Invalid as e:
        raise _invalid(e)
    return {**r, **_for_caller(market_view(db.business(bid)), request)}



def register_agent_commands() -> None:
    """The robots' `hcb …` commands of this module."""
    from .agent_api import Bad, _b, _emit, handler

    @handler("line_item_set")
    def line_item_set(ctx, body):
        """`hcb line-item set --file F [--why W]` → {ok, stored: applied | proposal | unchanged, note?}."""
        b = _b(ctx)
        body = body if isinstance(body, dict) else {}
        text, why = body.get("text"), body.get("why") or ""
        errs = _text_errors(text)
        if not isinstance(why, str) or len(why) > WHY_MAX:
            errs.append(f"why: one or two sentences (at most {WHY_MAX:,} characters)")
        if errs:
            raise Bad(errs)
        try:
            r = set_line_item(b["id"], text, who="robot", why=why, run_id=ctx.get("run_id"))
        except Invalid as e:
            raise Bad(e.errors)
        _emit(ctx, "tool", f"line item {r['stored']}" + (f": {why[:200]}" if why else ""))
        return {"ok": True, **r}
