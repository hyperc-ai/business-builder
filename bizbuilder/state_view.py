"""Where a business stands, as every list shows it: the mark in the sidebar, the line under its name, Home's card and the steps on its page — one answer (view), made here and only drawn by the page."""
from __future__ import annotations

from typing import Any

from . import flags, prompts

FIRST = "first"
STEPS = ("define", "discover", "collect", FIRST)
OPERATING = "operating"
STEP_OF = {"define": "define", "discover": "discover", "collect": "collect",
           **{s: FIRST for s in flags.RUN_STAGES}}
TITLES = {"define": prompts.STAGE_TITLES["define"], "discover": prompts.STAGE_TITLES["discover"],
          "collect": prompts.STAGE_TITLES["collect"], FIRST: "First portfolio", OPERATING: "Operating"}
GOALS = {"define": prompts.STAGE_GOALS["define"], "discover": prompts.STAGE_GOALS["discover"],
         "collect": prompts.STAGE_GOALS["collect"],
         FIRST: "The first menu is assembled, P34 fits it and the robot prepares the first portfolio — assembled again "
                "from fresh data until P34 selects a trade.",
         OPERATING: prompts.STAGE_GOALS["monitor"]}
STATUS_WORDS = {"running": "Running", "paused": "Off", "needs_user": "Needs you", "waiting_data": "Waiting for data",
                "budget": "Out of budget", "escalated": "Escalated to HyperC", "limited": "Limit reached",
                "archived": "Archived", "resources": "Stopped — machine resources"}
NOT_STARTED = "Not started"
CYCLE_WORDS = {"assemble": "Assembling menu", "fit": "P34 fit", "execute": "Preparing portfolio"}
CYCLE_PLACES = {"assemble": "menu assembly", "fit": "P34 fit", "execute": "portfolio preparation"}
FITTING = "P34 fitting"
BETWEEN = "Between menus"
BACK_IN = "back in {title}"
STREAK_MIN = 2
RETRY_PREFIX, RETRY_DONE = "retry in ", "retry due"


def steps() -> list[dict]:
    """The track every list draws, for the page's bootstrap: setup's four steps, then Operating."""
    return [{"id": k, "title": TITLES[k], "goal": GOALS[k]} for k in (*STEPS, OPERATING)]


def operating(b: dict) -> bool:
    meta = b.get("meta") or {}
    if meta.get("operating_since") or b.get("stage") == "monitor":
        return True
    return any(isinstance(s, dict) and s.get("to") == "monitor" for s in meta.get("stage_history") or [])


def step_of(b: dict) -> tuple[int | None, bool]:
    """(the setup step the business is at — an index into STEPS, None while it operates and is at no setup step —, whether it operates)."""
    op = operating(b)
    stage = b.get("stage") or "define"
    if op and stage not in flags.SETUP_STAGES:
        return None, True
    return STEPS.index(STEP_OF.get(stage, "define")), op


def title(b: dict) -> str:
    i, op = step_of(b)
    return TITLES[OPERATING] if op else TITLES[STEPS[i]]


def head(b: dict) -> str:
    i, op = step_of(b)
    if i is None:
        return "operating"
    title = TITLES[STEPS[i]]
    return f"operating — {BACK_IN.format(title=title)}" if op else f"setup step {i + 1} of {len(STEPS)}: {title}"


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _detail(b: dict, op: bool, menu: dict | None, next_retry: dict | None,
            link_wait: dict | None = None) -> list[dict]:
    """The line under the status: facts the app holds, never a sentence cut short — each {text}, or {at, prefix, done} for a time the page counts down to."""
    meta = b.get("meta") or {}
    out: list[dict] = []
    if link_wait and link_wait.get("text"):
        out.append({"text": str(link_wait["text"])})
    if op and menu and menu.get("seq") is not None:
        out.append({"text": f"Menu #{menu['seq']}"})
    n = _int(meta.get("no_selection_streak")) if op else _int(meta.get("first_menu_empty"))
    if n >= STREAK_MIN:
        out.append({"text": f"{n} menus without a trade" if op else f"{n} fits selected nothing"})
    thin = _int(meta.get("thin_streak")) if op else 0
    if thin >= STREAK_MIN:
        out.append({"text": f"{thin} menus with too little history for P34's deeper analysis"})
    if b.get("status") == "waiting_data":
        from . import orchestrator
        need = orchestrator.missing_need(meta.get("waiting_first") or b.get("status_reason"))
        if need:
            out.append({"text": f"needs {_plural(need[0], 'more ' + need[1])}"})
        again = _int(meta.get("waiting_repeats"))
        if again:
            out.append({"text": f"same wait {again + 1}×"})
        if next_retry and next_retry.get("timed") and next_retry.get("at"):
            out.append({"at": float(next_retry["at"]), "prefix": RETRY_PREFIX, "done": RETRY_DONE})
    return out


def view(b: dict, *, live_fit: bool = False, menu: dict | None = None, between: Any = None,
         badge: dict | None = None, stage_pct: float | None = None, next_retry: dict | None = None,
         link_wait: dict | None = None) -> dict:
    """The business as the lists show it."""
    stage, status = b.get("stage") or "define", b.get("status") or "running"
    i, op = step_of(b)
    rework = op and i is not None
    where = title(b)
    if not b.get("started"):
        now = NOT_STARTED
    elif status != "running":
        now = STATUS_WORDS.get(status, status)
    elif stage in flags.RUN_STAGES:
        now = FITTING if live_fit else CYCLE_WORDS[stage]
    elif stage == "monitor" and isinstance(between, dict):
        now = BETWEEN
    else:
        now = STATUS_WORDS["running"]
    if rework:
        back = BACK_IN.format(title=TITLES[STEPS[i]])
        now = back if now == STATUS_WORDS["running"] else f"{back} · {now}"
    if op:
        arc = 1.0
    else:
        own = min(100.0, max(0.0, float(stage_pct or 0))) / 100 if STEPS[i] != FIRST else 0.0
        arc = (i + own) / len(STEPS)
    if i is not None:
        centre = str(i + 1)
    elif status == "waiting_data":
        centre = "hourglass"
    elif (badge or {}).get("centre") == "clock":
        centre = "clock"
    else:
        centre = "play"
    return {"operating": op, "step": len(STEPS) if i is None else i, "rework": rework, "arc": round(arc, 4),
            "centre": centre, "title": where, "now": now, "line": f"{where} · {now}", "head": head(b),
            "stage_value": TITLES[OPERATING] if i is None else f"{i + 1} / {len(STEPS)}",
            "stage_sub": now if i is None else TITLES[STEPS[i]],
            "detail": _detail(b, op, menu, next_retry, link_wait)}
