from __future__ import annotations

import json
import pathlib
import time
from typing import Any

from . import db

FILE = "research/RISK.md"
MARKER = "<!-- hcb:risk (written by the app from the business's risk strategy and its journal — never edit) -->"
VERDICTS = ("helped", "did_not_help", "undone", "superseded", "declined", "refused")
FAILED = ("did_not_help", "undone", "declined", "refused")
DIRECTIONS = ("looser", "tighter", "other")
COSTS = ("none", "reselect", "full_fit", "rebuild")
FILE_ROWS = 40
TEXT_MAX = 600
SEEN_MAX = 20


def _bid(b: Any) -> str:
    return str(b.get("id") if isinstance(b, dict) else b or "")


def _dump(v: Any) -> str:
    try:
        return json.dumps(v, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return json.dumps(str(v))


def _load(v: Any, default: Any = None) -> Any:
    if not isinstance(v, str) or not v.strip():
        return default
    try:
        return json.loads(v)
    except (ValueError, RecursionError):
        return default


def _dec(r: dict) -> dict:
    """A row as its readers take it: `frm` / `to` decoded, `preview`, `validate`, `followed` as dicts."""
    out = dict(r)
    out["frm"] = _load(r.get("frm"))
    out["to"] = _load(r.get("dst"))
    for k in ("preview", "validate", "followed"):
        v = _load(r.get(k), {})
        out[k] = v if isinstance(v, dict) else {}
    out["hold_first"] = bool(r.get("hold_first"))
    out.pop("dst", None)
    return out


def add(b: Any, *, version_id: int | None, prev_version_id: int | None, who_kind: str, who: str, lever: str,
        frm: Any, to: Any, direction: str, cause: str, evidence: str = "", cost: str = "none",
        preview: dict | None = None, validate: dict | None = None, hold_first: bool = False,
        undo_of: int | None = None, verdict: str = "") -> int:
    """One journal row → its id."""
    bid = _bid(b)
    now = time.time()
    verdict = verdict if verdict in VERDICTS else ""
    with db._write_lock:
        if not verdict:
            db.x("UPDATE risk_journal SET verdict='superseded', verdict_at=? WHERE business_id=? AND lever=? AND "
                 "verdict=''", (now, bid, str(lever)))
        return db.insert("risk_journal", {
            "business_id": bid, "at": now, "version_id": version_id, "prev_version_id": prev_version_id,
            "who_kind": str(who_kind or "app"), "who": str(who or "")[:120], "lever": str(lever)[:140],
            "frm": _dump(frm), "dst": _dump(to), "direction": direction if direction in DIRECTIONS else "other",
            "cause": str(cause or "manual")[:80], "evidence": str(evidence or "")[:TEXT_MAX],
            "cost": cost if cost in COSTS else "none", "preview": _dump(preview or {}),
            "validate": _dump(validate or {}), "followed": "{}", "verdict": verdict,
            "verdict_at": now if verdict else None, "undo_of": undo_of, "hold_first": 1 if hold_first else 0})


def get(journal_id: Any) -> dict | None:
    try:
        r = db.q1("SELECT * FROM risk_journal WHERE id=?", (int(journal_id),))
    except (TypeError, ValueError):
        return None
    return _dec(r) if r else None


def rows(bid: str, *, limit: int = 40, before: int | None = None) -> list[dict]:
    limit = max(1, min(200, int(limit or 40)))
    if before:
        rs = db.q("SELECT * FROM risk_journal WHERE business_id=? AND id<? ORDER BY id DESC LIMIT ?",
                  (str(bid), int(before), limit))
    else:
        rs = db.q("SELECT * FROM risk_journal WHERE business_id=? ORDER BY id DESC LIMIT ?", (str(bid), limit))
    return [_dec(r) for r in rs]


def open_rows(bid: str, *, cause_like: str | None = None, limit: int = 20) -> list[dict]:
    """The rows still followed (no verdict), newest first; `cause_like`: an SQL LIKE pattern on the cause."""
    limit = max(1, min(200, int(limit or 20)))
    if cause_like:
        rs = db.q("SELECT * FROM risk_journal WHERE business_id=? AND verdict='' AND cause LIKE ? ORDER BY id DESC "
                  "LIMIT ?", (str(bid), cause_like, limit))
    else:
        rs = db.q("SELECT * FROM risk_journal WHERE business_id=? AND verdict='' ORDER BY id DESC LIMIT ?",
                  (str(bid), limit))
    return [_dec(r) for r in rs]


def _trial_menus() -> int:
    try:
        from . import risk
        return max(1, int(risk.CALIBRATION["ladder_trial_menus"]))
    except Exception:
        return 3


def follow(bid: str, *, menu_id: Any = None, empty: bool | None = None, picks: int = 0,
           at: float | None = None, lever: str | None = None) -> None:
    trial = _trial_menus()
    now = time.time()
    picks = max(0, int(picks or 0))
    for r in open_rows(str(bid), limit=200):
        if lever is not None and r.get("lever") != lever:
            continue
        if at is not None and float(at) < float(r.get("at") or 0):
            continue
        f = dict(r["followed"])
        seen = [list(x) for x in f.get("seen") or [] if isinstance(x, list) and len(x) == 2]
        mid = None if menu_id is None else str(menu_id)
        had = next((x for x in seen if x[0] == mid), None) if mid is not None else None
        if had is not None:
            more = picks - int(had[1] or 0)
            if more <= 0:
                continue
            if not int(had[1] or 0):
                f["empty"] = max(0, int(f.get("empty") or 0) - 1)
            f["picks"] = int(f.get("picks") or 0) + more
            had[1] = picks
        else:
            f["menus"] = int(f.get("menus") or 0) + 1
            f["empty"] = int(f.get("empty") or 0) + (1 if empty else 0)
            f["picks"] = int(f.get("picks") or 0) + picks
            if mid is not None:
                seen.append([mid, picks])
        if mid is not None:
            f["last_menu"] = mid
            f["seen"] = seen[-SEEN_MAX:]
        verdict = ""
        if r.get("direction") == "looser":
            if picks > 0 and not empty:
                verdict = "helped"
            elif f["empty"] >= trial and not f["picks"]:
                verdict = "did_not_help"
        db.x("UPDATE risk_journal SET followed=?, verdict=?, verdict_at=? WHERE id=? AND verdict=''",
             (_dump(f), verdict, now if verdict else None, r["id"]))


def follow_trades(bid: str) -> None:
    """The trades settled since each open row was written: how many, what they realised and what was predicted for them (sums) — recounted whole each time, so a trade is never counted twice."""
    for r in open_rows(str(bid), limit=200):
        t = db.q1("SELECT COUNT(*) n, COALESCE(SUM(realized_pnl), 0) realised, COALESCE(SUM(expected_profit), 0) "
                  "predicted FROM trades WHERE business_id=? AND status='settled' AND COALESCE(settled_at, "
                  "updated_at)>=?", (str(bid), float(r.get("at") or 0))) or {}
        f = dict(r["followed"])
        new = {**f, "settled": int(t.get("n") or 0), "realised": round(float(t.get("realised") or 0), 2),
               "predicted": round(float(t.get("predicted") or 0), 2)}
        if new != f and (new["settled"] or f.get("settled")):
            db.x("UPDATE risk_journal SET followed=? WHERE id=? AND verdict=''", (_dump(new), r["id"]))


def close(journal_id: int, verdict: str) -> None:
    if verdict not in VERDICTS:
        return
    if verdict == "undone":
        db.x("UPDATE risk_journal SET verdict=?, verdict_at=? WHERE id=? AND verdict IN ('', 'helped', "
             "'did_not_help', 'superseded')", (verdict, time.time(), int(journal_id)))
    else:
        db.x("UPDATE risk_journal SET verdict=?, verdict_at=? WHERE id=? AND verdict=''",
             (verdict, time.time(), int(journal_id)))


def set_validate(journal_ids: list[int], result: dict) -> None:
    for jid in journal_ids or []:
        db.x("UPDATE risk_journal SET validate=? WHERE id=?", (_dump(result or {}), int(jid)))


def failed(bid: str) -> list[dict]:
    """The steps that failed — did not help, were undone, declined or refused: [{lever, to, cause, verdict}], newest first."""
    marks = ",".join("?" for _ in FAILED)
    return [{"lever": r["lever"], "to": _load(r["dst"]), "cause": r["cause"], "verdict": r["verdict"]}
            for r in db.q(f"SELECT lever, dst, cause, verdict FROM risk_journal WHERE business_id=? AND verdict IN "
                          f"({marks}) AND lever!='assessment' ORDER BY id DESC LIMIT 200", (str(bid), *FAILED))]


def _has_version(bid: str) -> bool:
    return bool(db.q1("SELECT 1 FROM risk_versions WHERE business_id=? LIMIT 1", (str(bid),)))


def _line(r: dict) -> str:
    from . import risk
    parts = [risk.day_words(r.get("at")), risk.who_words(r.get("who_kind"), r.get("who")),
             risk.lever_label(r["lever"]) if r["lever"] == "assessment" else
             f"{risk.lever_label(r['lever'])} {risk.value_words(r['lever'], r.get('frm'))} → "
             f"{risk.value_words(r['lever'], r.get('to'))}"]
    if r.get("evidence"):
        parts.append(" ".join(str(r["evidence"]).split())[:200])
    parts.append(risk.WORDS_UI["cost." + (r.get("cost") or "none")])
    said = risk.followed_words(r.get("followed") or {})
    if said:
        parts.append(said)
    parts.append(risk.WORDS_UI["verdict." + (r.get("verdict") or "open")])
    return " · ".join(p for p in parts if p)


def tail(bid: str, n: int = 8) -> list[str]:
    """The newest rows as lines for a prompt — [] while the business has no version (its prompts stay as they were)."""
    try:
        if not _has_version(str(bid)):
            return []
        return [_line(r) for r in rows(str(bid), limit=max(1, int(n or 8)))]
    except Exception:
        return []


def file_text(b: dict) -> str:
    from . import risk
    bid = _bid(b)
    if not _has_version(bid):
        return ""
    out = [MARKER, "", "# Risk strategy", "", risk.strategy_words(b), "", "## What was tried", ""]
    rs = rows(bid, limit=FILE_ROWS)
    out += [f"- {_line(r)}" for r in rs] or [risk.WORDS_UI["journal_none"]]
    out += ["", risk.WORDS["never_again"], ""]
    return "\n".join(out)


def write_file(b: dict) -> None:
    try:
        folder = pathlib.Path(str(b.get("folder") or ""))
        if not b.get("folder") or not folder.is_dir():
            return
        text = file_text(b)
        if not text:
            return
        path = folder / FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.read_text(encoding="utf-8", errors="replace") == text:
            return
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except Exception as e:
        try:
            from . import events
            events.emit("error", f"could not write {FILE}: {type(e).__name__}: {e}"[:300], business_id=_bid(b))
        except Exception:
            pass


def view(bid: str, *, before: int | None = None) -> dict:
    from . import risk
    rs = rows(str(bid), limit=FILE_ROWS + 1, before=before)
    more = len(rs) > FILE_ROWS
    out = []
    for r in rs[:FILE_ROWS]:
        out.append({"id": r["id"], "when": risk.day_words(r.get("at")),
                    "who": risk.who_words(r.get("who_kind"), r.get("who")), "lever": risk.lever_label(r["lever"]),
                    "lever_id": r["lever"], "from": risk.value_words(r["lever"], r.get("frm")),
                    "to": risk.value_words(r["lever"], r.get("to")), "direction": r.get("direction") or "other",
                    "direction_words": risk.WORDS_UI["direction." + (r.get("direction") or "other")],
                    "cause": r.get("cause") or "", "evidence": r.get("evidence") or "",
                    "cost": risk.WORDS_UI["cost." + (r.get("cost") or "none")],
                    "followed": risk.followed_words(r.get("followed") or {}), "verdict": r.get("verdict") or "",
                    "verdict_words": risk.WORDS_UI["verdict." + (r.get("verdict") or "open")], "undo": None,
                    "_to": r.get("to"), "_version": r.get("version_id")})
    return {"rows": out, "more": more}
