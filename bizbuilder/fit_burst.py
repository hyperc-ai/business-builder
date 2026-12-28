from __future__ import annotations

import datetime as dt
import json
import time
from typing import Any

from . import db, events

CODE = "fit_window"
KINDS = ("naive", "minimal", "full")
FRESH_S = 120
NO_RESET_WAIT_S = 6 * 3600
RETRY_PAD_S = 30

WORDS = {
    "status_reason": ("P34 fit not submitted — your plan's {label} are used until {resets} UTC; the app sends the "
                      "fit then by itself"),
    "status_reason_none": "P34 fit not submitted — your plan does not include {label}; the app asks P34 again later",
    "notice": "“{name}”: {message} The app sends the fit at {resets} UTC by itself.",
    "notice_app": ("“{name}”: your plan's {label} for this window are used — the app sends the fit at {resets} UTC "
                   "by itself; nothing was sent or charged."),
    "event": ("the P34 fit waits for the plan's fit window: {label} used until {resets} UTC — nothing sent, no retry "
              "counted"),
    "robot_refused": ("Your plan's P34 fits ({label}) are used until {resets} UTC — do not retry and do not trim the "
                      "tables for it: the app sends the next fit then by itself. End this step with `hcb done`."),
    "robot_refused_later": ("Your plan's P34 fits ({label}) are used until {resets} UTC — do not retry before then and "
                            "do not trim the tables for it. End this step with `hcb done`."),
    "robot_deeper": ("Your plan's {label} are used until {resets} UTC, but quick fits are left: send the fit again "
                     "WITHOUT --model (P34's default fit starts with a quick fit), or with a model whose kind is left "
                     "(`hcb whoami` → plan). Do not trim the tables for it."),
    "manual_reason": "P34 fit not submitted — your plan's {label} are used until {resets} UTC; fit again after then",
    "manual_reason_none": "P34 fit not submitted — your plan does not include {label}",
    "manual_deeper": ("P34 fit not submitted — your plan's {label} are used until {resets} UTC; a fit with P34's "
                      "default model (it starts with a quick fit) can go now"),
    "event_unsent": ("the P34 fit was not sent: the plan's {label} are used until {resets} UTC — nothing sent or "
                     "charged"),
    "default_instead": ("the plan's {label} are used until {resets} UTC: the fit goes as P34's default instead of "
                        "{model} (it starts with a quick fit; quick fits are left)"),
    "final": "P34 stopped after update {n}: {detail}",
    "final_app": ("P34 stopped after update {n}: your plan's {label} for this window are used — the portfolio so far is "
                  "kept; deeper updates come again from {resets} UTC"),
    "max_updates": "stopped after update {n} — its calculation budget (P34 calculated no deeper update)",
    "experiment_skipped": "Skipped: your plan counts deeper P34 updates, and the experiment would spend them.",
    "label": "P34 fits",
    "part": "{label} {left} of {limit}",
    "short_part": "{left}/{limit}",
    "tip": ("Your plan's P34 fits for the whole account — every Business Builder and direct API fit counts, practice "
            "fits don't."),
    "robot_view": ("P34 fits for the whole account (every Business Builder and API fit; practice fits never count): "
                   "{summary} — a fit refused for them is sent again by the app at the reset: never retry it, never "
                   "trim the tables for it."),
    "robot_view_none": "not limited",
}


def _ts(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        t = dt.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)).timestamp()


def _utc(ts: float | None) -> str:
    if ts is None:
        return "—"
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%a %d %b %H:%M")



def window() -> dict | None:
    from . import tier
    try:
        return tier.view().get("fit_window")
    except Exception:
        return None


def limited() -> bool:
    fw = window()
    return bool(fw and fw.get("limited") is True)


def kind(k: str, fw: dict | None = None) -> dict | None:
    fw = window() if fw is None else fw
    return ((fw or {}).get("kinds") or {}).get(k)


def left(k: str) -> int | None:
    e = kind(k)
    return None if e is None else e.get("left")


def resets_at(fw: dict | None = None) -> float | None:
    fw = window() if fw is None else fw
    return _ts((fw or {}).get("resets_at"))


def label(k: str, fw: dict | None = None) -> str:
    e = kind(k, fw) or {}
    return e.get("label") or k



def is_refusal(e: Any) -> dict | None:
    if getattr(e, "status", None) != 429:
        return None
    d = getattr(e, "detail", None)
    if isinstance(d, dict) and d.get("code") == CODE:
        k = d.get("kind") if d.get("kind") in KINDS else "naive"
        ra = d.get("retry_after_seconds")
        return {"kind": k, "label": str(d.get("label") or label(k)), "message": d.get("message")
                if isinstance(d.get("message"), str) else None, "resets_at": _ts(d.get("resets_at")),
                "retry_after_s": int(ra) if isinstance(ra, (int, float)) and not isinstance(ra, bool) else None,
                "limit": d.get("limit"), "used": d.get("used")}
    text = d if isinstance(d, str) else json.dumps(d, default=str)
    if CODE in (text or "") and "balance" not in (text or "").lower():
        return {"kind": "naive", "label": label("naive"), "message": None, "resets_at": resets_at(),
                "retry_after_s": None, "limit": None, "used": None}
    return None


def precheck(b: dict, now: float | None = None) -> dict | None:
    now = time.time() if now is None else now
    fw = window()
    if not fw or fw.get("limited") is not True:
        return None
    from . import tier
    if now - float(tier.cached().get("wallet_at") or 0.0) > FRESH_S:
        tier.refresh(force=True)
        fw = window()
        if not fw or fw.get("limited") is not True:
            return None
    e = kind("naive", fw)
    if not e or e.get("left") is None or e["left"] > 0:
        return None
    resets = resets_at(fw) if e.get("limit") else None
    if resets is not None and resets <= now:
        return None
    return {"kind": "naive", "label": label("naive", fw), "message": None, "resets_at": resets,
            "retry_after_s": None, "limit": e.get("limit"), "used": e.get("used"), "precheck": True}


def status_words(info: dict) -> str:
    resets = info.get("resets_at")
    if resets is None:
        return WORDS["status_reason_none"].format(label=info.get("label") or label("naive"))
    return WORDS["status_reason"].format(label=info.get("label") or label("naive"), resets=_utc(resets))


def deeper_only(info: dict) -> bool:
    return info.get("kind") not in (None, "naive") and left("naive") != 0


AUTO_STAGES = ("assemble", "fit")


def auto(b: dict, manual: bool = False) -> bool:
    cur = db.business(b["id"]) or b
    return not manual and cur.get("stage") in AUTO_STAGES


def unsent(info: dict) -> str:
    """The words of a fit the app does not send by itself (auto false): when it can go again — nothing promised."""
    lbl = info.get("label") or label("naive")
    resets = info.get("resets_at")
    if deeper_only(info):
        return WORDS["manual_deeper"].format(label=lbl, resets=_utc(resets) if resets is not None else "the reset")
    if resets is None:
        return WORDS["manual_reason_none"].format(label=lbl)
    return WORDS["manual_reason"].format(label=lbl, resets=_utc(resets))


def wait(b: dict, info: dict, now: float | None = None, *, manual: bool = False) -> str:
    now = time.time() if now is None else now
    if not auto(b, manual):
        words = unsent(info)
        db.merge_meta(b["id"], fit_window_wait={"resets_at": info.get("resets_at"), "kind": info.get("kind"),
                                                "label": info.get("label"), "message": info.get("message"),
                                                "at": now, "words": words, "auto": False})
        events.emit("supervisor", WORDS["event_unsent"].format(
            label=info.get("label") or label("naive"),
            resets=_utc(info["resets_at"]) if info.get("resets_at") is not None else "the reset"), business_id=b["id"])
        events.state(b["id"], "business")
        return words
    resets = info.get("resets_at")
    if resets is not None and resets > now:
        retry = resets + RETRY_PAD_S
    else:
        retry = now + float(info.get("retry_after_s") or NO_RESET_WAIT_S)
    words = status_words(info)
    bid = b["id"]
    db.merge_meta(bid, fit_retry_at=retry, fit_error=words,
                  fit_window_wait={"resets_at": resets, "kind": info.get("kind"), "label": info.get("label"),
                                   "message": info.get("message"), "at": now, "words": words, "auto": True})
    cur = db.business(bid) or b
    if cur.get("status") == "running":
        from . import orchestrator
        orchestrator.set_status(bid, "running", words)
    told = round(resets or retry)
    if cur["meta"].get("fit_window_told") != told:
        db.merge_meta(bid, fit_window_told=told)
        at = _utc(resets if resets is not None else retry)
        text = (WORDS["notice"].format(name=cur["name"], message=info["message"].strip(), resets=at)
                if info.get("message") else
                WORDS["notice_app"].format(name=cur["name"], label=info.get("label") or label("naive"), resets=at))
        db.notify(bid, "info", text)
    events.emit("supervisor", WORDS["event"].format(label=info.get("label") or label("naive"),
                                                    resets=_utc(resets if resets is not None else retry)),
                business_id=bid)
    events.state(bid, "business")
    return words


def unsent_words(b: dict | None, within_s: float = 120) -> str | None:
    w = ((b or {}).get("meta") or {}).get("fit_window_wait")
    if isinstance(w, dict) and time.time() - float(w.get("at") or 0) <= within_s:
        return w.get("words") or (b or {}).get("meta", {}).get("fit_error") or status_words(w)
    return None


def robot_refused(info: dict, b: dict | None = None) -> str:
    resets = info.get("resets_at")
    at = _utc(resets) if resets is not None else "the reset"
    lbl = info.get("label") or label("naive")
    if deeper_only(info):
        return WORDS["robot_deeper"].format(label=lbl, resets=at)
    key = "robot_refused" if b is None or auto(b) else "robot_refused_later"
    return WORDS[key].format(label=lbl, resets=at)



def max_updates_for(b: dict) -> int | None:
    if not limited():
        return None
    from . import calc_budget, menus
    try:
        bud = calc_budget.get(db.business(b["id"]) or b)
    except Exception:
        return None
    if bud.get("mode") != "progress":
        return None
    u = int(bud.get("updates") or 0)
    if u < 1:
        return None
    try:
        if menus.business_keep_mode(b) == "full":
            return None
    except Exception:
        pass
    return u


def _doc(raw: Any) -> dict:
    d = db.jload(raw, {}) if isinstance(raw, str) else raw
    return d if isinstance(d, dict) else {}


def final_words(f: dict) -> str | None:
    from . import p34
    v = p34.v2_state(f)
    res = _doc(f.get("result"))
    if (v.get("final_reason") or res.get("final_reason")) != CODE:
        return None
    n = int(v.get("update") or res.get("update") or 0)
    detail = res.get("detail") or _doc(f.get("progress")).get("detail")
    if isinstance(detail, str) and detail.strip():
        return WORDS["final"].format(n=n, detail=detail.strip())
    blk = res.get("fit_window") or v.get("fit_window") or {}
    blk = blk if isinstance(blk, dict) else {}
    return WORDS["final_app"].format(n=n, label=blk.get("label") or "deeper fits",
                                     resets=_utc(_ts(blk.get("resets_at"))))



def meter() -> dict | None:
    fw = window()
    if not fw or fw.get("limited") is not True:
        return None
    kinds = []
    for k in KINDS:
        e = kind(k, fw)
        if e:
            kinds.append({"kind": k, "label": e.get("label") or k, "left": e.get("left"), "limit": e.get("limit"),
                          "used": e.get("used"), "pending": e.get("pending")})
    naive = next((x for x in kinds if x["kind"] == "naive"), None)
    empty = bool(naive and naive["left"] == 0)
    low = any(x["left"] == 0 for x in kinds if x["limit"]) or bool(naive and (naive["left"] or 0) <= 1)
    counted = [x for x in kinds if x["limit"] is not None and x["left"] is not None]
    parts = [WORDS["part"].format(label=x["label"], left=x["left"], limit=x["limit"]) for x in counted]
    short = " · ".join(WORDS["short_part"].format(left=x["left"], limit=x["limit"]) for x in counted)
    return {"kinds": kinds, "resets_at": fw.get("resets_at"), "window_open": bool(fw.get("window_open")),
            "state": "empty" if empty else "low" if low else "ok", "label": WORDS["label"],
            "right": " · ".join(parts), "short": short, "sub": fw.get("summary") or "",
            "tip": WORDS["tip"] + (" " + " · ".join(parts) if parts else "")}


def robot_view() -> str:
    """One line for `hcb whoami` and the per-run block."""
    fw = window()
    if not fw or fw.get("limited") is not True:
        return WORDS["robot_view_none"]
    return WORDS["robot_view"].format(summary=(fw.get("summary") or "").rstrip("."))
