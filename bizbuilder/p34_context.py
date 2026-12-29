from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, p34
from . import workflow_schema

STATUSES = ("building", "ready", "failed", "expired", "dropped", "superseded")
LIVE = ("building", "ready")
ENDED = ("failed", "expired", "dropped", "superseded")
MODES = ("", "fresh", "reuse")
ID_RE = re.compile(r"ctx_[0-9a-f]{24}")
EXPIRY_MARGIN_S = 6 * 3600
TTL_S, MAX_AGE_S = 3 * 86400, 7 * 86400
K_SHARE = 0.10
PLAN_LEAD_FACTOR, PLAN_EXTRA_S = 1.2, 600
PLAN_EVERY_S = 60
PLAN_RETRY_S = 3600
PLAN_BACKOFF_MAX_S = 24 * 3600
CC_DEFAULT = -0.1
POLL_EVERY_S = 60
READY_POLL_S = 3600
SWEEP_EVERY_S = 3600
KEEP_ROWS = 20
UNKNOWN_GRACE_S = 1800
AHEAD_MAX_S = 2 * 3600
SETTLED = ("registered", "rejected", "not_sent", "lost")
JOURNAL_RE = re.compile(r"[0-9a-f]{32}")
ROBOT_REFRESH_EVERY_S = 12 * 3600
STUCK_FACTOR = 3
ALL_FULL_MENUS = 3
WAIT_MIN_S, WAIT_MAX_S = 30, 300
CATEGORY = "p34_context_mode"
SUGGEST_QUIET_S = 24 * 3600

REASONS = {
    "no_context": "no context was kept yet",
    "fresh": "nothing changed since it was built",
    "mode_reuse": "the member chose to reuse it until a hard reason",
    "stale": ("{n} menu{s} came since its history was cut: it grew by a tenth after the menu it was built for (a "
              "refresh is due from {r})"),
    "description": "the description P34 reads changed (the text, the decision line item or the fit data note)",
    "schema": "the data's columns changed",
    "window": "the fit data amount changed",
    "policy": "the outcome policy changed",
    "blank": "the methods whose outcomes are left blank changed",
    "risk": "the risk settings changed (which reconstructed outcomes and reference sets P34 is sent)",
    "horizon": "the write-off horizon P34 is told changed (which historical menus are still selling)",
    "model": "another P34 model was chosen",
    "rebuilt": "the history was rebuilt since it was built",
    "setup": ("the business is being set up — its first context is built by a warm-up fit (kept running past the "
              "menu's expiry until a model can score menus)"),
    "mode_fresh": "the member chose full fits for every menu (“Always send full fits”)",
    "expired": "P34 dropped it (unused for 3 days, or past its maximum age)",
    "expiring": "P34 drops it within 6 hours",
    "failed": "its build failed",
    "dropped": "it was dropped",
    "no_servable": "none of its models scores a menu (each refused or abstained on its history)",
    "data_refused": ("P34's models refused this history ({words}) and nothing they were built from changed since — no "
                     "new build until the data grows by a tenth or changes"),
    "data_too_large": ("P34's models found this history too large ({words}) and nothing they were built from changed "
                       "since — no new build until that changes: " + p34.TOO_LARGE_REMEDY),
    "data_settling": "{words}",
    "data_quantity": ("P34's models refused this history ({words}) and nothing they were built from changed since — "
                      "no new build until the way the outcomes are worked out (the labels report's methods, "
                      "research/LABELS.md or a labelling script), the columns or the fit data amount change: more of "
                      "the same history will not change it, nor will outcomes worked out again from a data or settings "
                      "file alone"),
    "refresh": "{by} asked for a fresh context",
    "refused": "P34 refused to reuse it ({code})",
    "building": "the context being built will be ready in time (P34 waits for it)",
    "building_wait": "the context being built is still grounding — the fit goes once it can reuse it",
    "build_in_flight": "another context is being built and will not be ready in time — a full fit, no second build",
    "ahead_wait": "a context built ahead is being sent to P34 and will be ready in time — the fit goes once P34 has it",
    "absent": "P34's v3 API is not available — v2",
    "v1": "{words}",
    "planned": "built ahead of the next menu (a full fit would answer too late on this market)",
    "preload": ("built ahead at once: the menu's fit had to build a context and could not answer before its expiry — "
                "the next menu reuses it"),
    "fallback": "P34 could not ground the menu against the kept context and rebuilt it ({reason})",
}
WORDS = {
    "card_title": "P34 context cache",
    "status": {"building": "being built", "ready": "ready", "failed": "failed", "expired": "expired",
               "dropped": "dropped", "superseded": "replaced by a newer one"},
    "mode": {"": "Auto", "fresh": "Always send full fits", "reuse": "Reuse until invalid"},
    "mode_help": {"": ("reuse while nothing changed until the history would grow by a tenth (then a refresh); built "
                       "ahead on fast markets"),
                  "fresh": ("every menu's fit sends the whole history and P34 rebuilds the context (slower, billed as "
                            "a full fit each time)"),
                  "reuse": "reuse until a hard reason (description, columns, data amount, policy, the methods left "
                           "blank, model, a rebuilt history, P34's expiry) — never refreshed for new data alone"},
    "decision": {"reuse": "reused the kept context", "create": "built a fresh context",
                 "full": "a full fit (no context kept)", "wait": "waits for the context being built",
                 "v2": "v2 (no context cache)",
                 "v1": "no context built or reused, the fit went to P34's v1"},
    "line_none": "no context kept — the next fit sends the whole history and P34 keeps it",
    "line_ready": ("context {id} — built {built} from {menus} menus{split}, reused {uses}×, {behind}, P34 keeps it "
                   "until {exp}"),
    "line_split": ": {split}",
    "history_split": "{n} menus: {split}",
    "line_building": "context {id} being built since {since}{eta}",
    "next_rule": ("refreshed at {r} menus behind ({n} so far) — its history grown by a tenth after the menu it was "
                  "built for — or at once when a hard reason comes (description, columns, data amount, policy, the "
                  "methods left blank, model, a rebuilt history)"),
    "next_rule_fresh": "every menu sends a full fit and builds a fresh context (the member's “Always send full fits”)",
    "next_rule_reuse": "reused until a hard reason (the member's mode)",
    "next_rule_setup": ("while the business is being set up a fit that builds a context is a warm-up (it runs past "
                        "the menu's expiry until a model can score menus; a late answer is discarded and a fresh menu "
                        "reuses the context) — then refreshed as below"),
    "refresh_refused_building": "a context is being built already (since {since}) — it serves the next menu",
    "refresh_refused_rate": "a robot may ask for a refresh once in 12 hours (the last one: {at})",
    "refresh_refused_v3": "P34's context cache (v3) is not used by this business",
    "unreachable": "P34's context cache cannot be reached right now — try again later",
    "refresh_refused_fresh": "every menu's fit builds a fresh context already (the member's “Always send full fits”)",
    "refresh_building": "a fresh context is being built now — the next menu reuses it",
    "refresh_next": "the next menu's fit builds a fresh context (a plan that counts its fits never builds one ahead)",
    "refresh_idle": "the next menu's fit builds a fresh context, once the business runs and opens one",
    "refresh_after_menu": ("menu #{seq} goes as decided; the menus after it get a fresh context — built with the next "
                           "menu's fit, or ahead of it where a full fit would answer too late"),
    "drop_none": "no context is kept",
    "heal_wait": ("P34 calls context {id} failed while fit {fit} heals it — kept and asked again until the heal ends "
                  "({m} min at most)"),
    "heal_ok": "P34's heal of context {id} is over: it is {st} again — kept",
    "heal_ended": "P34 still calls context {id} {st} after the heal it was kept through — it ends here",
    "dropped": "context {id} dropped — the next fit sends the whole history",
    "churn": ("every change of the P34 description, the decision line item, the fit data amount or the data's columns "
              "drops P34's cached context: the next fit uploads the whole history and P34 fits it again — slower and "
              "dearer"),
    "agents": ("P34 context cache (v3): P34 keeps this business's grounded history and models as a context and later "
               "fits send only the menu (fast, cheap). Never change the P34 description, decision_line_item.md or the "
               "data's columns (data/menus, data/current_menu, the sales tape data/sales) casually: each change P34 "
               "is sent drops the context (a change waiting in business_description.md drops it when it goes). After "
               "a big backfill or relabelling run `hcb p34 context refresh --why …` right away, hours before a menu — "
               "never at `hcb menu ready`. Now: {line}."),
    "agents_setup": ("P34 context cache (v3): while the business is being set up its first fit — and the first after "
                     "each change of the P34 description, decision_line_item.md or the data's columns — builds P34's "
                     "context as a warm-up: the app sends it whatever time is left and keeps it running past the "
                     "menu's expiry until a model can score menus; a late answer is recorded, never traded, and the "
                     "app assembles a fresh menu at once whose fit reuses the context (minutes). You need not time "
                     "anything — change the description and the columns as the setup needs. Now: {line}."),
    "agents_fresh": ("P34 context cache (v3): the member chose “Always send full fits” — each menu's fit sends the "
                     "whole history and P34 rebuilds the context: slower and billed as a full fit each time. It is "
                     "the member's switch: never change it; when cached fits would serve this business, suggest "
                     "switching back once with `hcb p34 context suggest-auto --why \"…\"` (the member answers). Now: "
                     "{line}."),
    "robot_script": "only a robot run asks P34 for a fresh context or drops one (a script cannot)",
    "robot_why": "--why: say what changed — a backfill, relabelled outcomes, a wrong context (at least 10 characters)",
    "drop_refused_building": ("a context is being built (since {since}) — it serves the next menu; a robot never "
                              "drops it (when it is wrong, tell the member with `hcb ask`)"),
    "drop_refused_rate": "a robot may drop the context once in 12 hours (the last one: {at})",
    "mode_member_only": ("the P34 context mode (“Always send full fits”, Auto, “Reuse until invalid”) is the member's "
                         "own choice — an agent or a robot never sets or clears it"),
    "mode_member_suggest": (". To suggest switching full fits off, ask the member: POST "
                            "businesses/{bid}/p34-context/suggest-auto {{\"why\": \"…\"}} (a robot: `hcb p34 context "
                            "suggest-auto --why \"…\"`) — the member answers the question"),
    "mode_member_tell": (" (now: {mode}). The member sets it with the switch on the Menus tab's card — when another "
                         "mode would serve this business, tell them why (a robot asks with `hcb ask … --holds "
                         "nothing`)"),
    "full_fits_robot": ("The member chose “Always send full fits”: every menu's fit sends the whole history and P34 "
                        "rebuilds the context — slower ({full} to a first answer here; a reuse {reuse}) and billed as "
                        "a full fit each time. It is the member's switch: never change it yourself. When cached fits "
                        "would serve this business (fits that come late or cost too much, data that change little "
                        "between menus), suggest switching back once: `hcb p34 context suggest-auto --why \"…\"` — "
                        "one question; the member answers."),
    "full_fits_robot_fast": (" On this market a full fit takes {full} to its first answer, longer than a menu stays "
                             "valid ({valid}) less the reserve: with full fits on, menus expire before their fit "
                             "can answer — no fit, no trades. Say so in the suggestion."),
    "suggest_off": ("full fits are not on (the mode is {mode}): there is nothing to suggest — the mode is the "
                    "member's own choice"),
    "suggest_open": "Question #{tid} already suggests it (still open) — the member answers it",
    "suggest_quiet": ("the member chose to keep full fits {at} — suggest again after {next}, and only with a new "
                      "reason"),
    "suggest_quiet_away": "the member put the last suggestion away {at} — suggest again after {next}",
    "suggest_quiet_on": ("the member switched full fits on themselves {at} — suggest again after {next}, and only "
                         "with a new reason"),
    "suggest_member": "it is your own switch: turn “Always send full fits” off on the Menus tab's card",
    "suggest_why": "--why: say why cached fits would serve this business (at least 10 characters)",
    "suggest_script": "only a robot run suggests switching full fits off (a script cannot)",
    "suggest_title": "Switch P34 back to cached fits (Auto)?",
    "suggest_body": ("{who} suggests switching “Always send full fits” off: {why}\n\nNow every menu's fit sends the "
                     "whole history and P34 rebuilds the context — {full} to a first answer here, billed as a full "
                     "fit each time. With Auto a menu's fit reuses the kept context (only the menu goes: {reuse}, "
                     "billed much cheaper) until its history has grown by a tenth after the menu it was built for, "
                     "or a hard reason comes (the description, the columns, the fit data amount, the outcome policy, "
                     "the methods left blank, the model, a rebuilt history). Only you change it — here, or with "
                     "the switch on the Menus tab's card."),
    "suggest_body_setup": ("{who} suggests switching “Always send full fits” off: {why}\n\nWith full fits on every "
                           "menu's fit sends the whole history and P34 rebuilds the context — {full} to a first "
                           "answer here, billed as a full fit each time — and while the business is being set up a "
                           "fit that cannot answer before its menu's expiry is lost. With Auto the setup's first fit "
                           "builds the context as a warm-up (kept running past the expiry until a model can score "
                           "menus; a late answer is discarded and a fresh menu assembled at once), and later menus "
                           "reuse it (only the menu goes: {reuse}, billed much cheaper) until its history has grown "
                           "by a tenth after the menu it was built for or a hard reason comes. Only you change it — "
                           "here, or with the switch on the Menus tab's card."),
    "suggest_body_fast": ("\n\nOn this market a full fit takes {full} to its first answer, longer than a menu stays "
                          "valid ({valid}) less the reserve: with full fits on, menus expire before their fit can "
                          "answer — no fit, no trades."),
    "suggest_auto": "Switch back to cached fits (Auto)",
    "suggest_keep": "Keep full fits",
    "suggest_asked": "Question #{tid} asks the member whether to switch full fits off — never change it yourself",
    "suggest_said_auto": ("{who} switched “Always send full fits” off (Question #{tid}): menus reuse the kept context "
                          "again"),
    "suggest_said_keep": ("{who} kept “Always send full fits” (Question #{tid}): no new suggestion before {next}"),
    "suggest_said_moot": "Question #{tid} answered — full fits were already off (the mode is {mode})",
    "suggest_said_moot_later": ("Question #{tid} answered {at} — the member set the mode since ({mode}, {set_at}): "
                                "their later choice stands"),
    "suggest_said_unclear": ("{who}'s answer to Question #{tid} (“{answer}”) chose neither option — “Always send full "
                             "fits” stays on and nothing is recorded (no quiet period); the switch on the Menus "
                             "tab's card changes it"),
    "suggest_unclear_notice": ("“{name}”: your answer to Question #{tid} did not choose — “Always send full fits” "
                               "stays on. Turn it off with the switch on the Menus tab's card, or keep it."),
    "suggest_moot": "full fits were switched off on the card — the suggestion is moot",
    "prompt": ("P34 context cache (v3): {decision}. A change of the P34 description that is sent, of "
               "decision_line_item.md or of the data's columns (menus, current menu, sales tape) now drops the kept "
               "context (the next fit uploads the whole history: slower and dearer) — never at `hcb menu ready`; a "
               "reuse's `hcb p34 validate` checks only the T=0 rows."),
    "prompt_plain": "P34 context cache (v3): {decision}.",
    "fit_reuse": "context reused",
    "fit_reuse_long": ("P34 was sent only this menu and scored it with the models of context {id} — the history and "
                       "sales as of its build ({built})"),
    "fit_reuse_long_rebuilt": ("P34 was sent only this menu and scored it with the models of context {id} — which P34 "
                               "rebuilt from the history it kept in context {old}: the history and sales as of {asof}"),
    "fit_build": "context built",
    "fit_refresh": "context refreshed",
    "fit_build_long": "P34 grounded and fitted the whole history and keeps it as context {id}",
    "fit_fallback": "context rebuilt by P34",
    "fit_fallback_long": ("P34 could not ground the menu against context {old} ({reason}) and rebuilt it{new} from the "
                          "history it kept{asof} and this menu — timed as a full fit"),
    "rebuilt_from": "P34 rebuilt it from the history kept in context {old} — its data as of {asof}",
    "fit_refused": "P34 could not reuse the kept context ({code}) — the menu's fit goes again in full",
    "fit_refused_long": ("P34 could not ground the menu against context {id} ({code}) and did not rebuild it; the "
                         "menu's fit goes again with the whole history while its time allows (not a failure)"),
    "fit_full": "full fit, no context kept",
    "fit_full_long": "P34 grounded and fitted the whole history and keeps no context of it",
    "notice_expired_unused": ("“{name}”: P34 dropped its kept context {id} (built {built}) before any menu reused it — "
                              "its build was paid for nothing. The next menu's fit builds a fresh one."),
    "expired_unused_fit": ("P34 dropped context {id}, kept from {what} (built {built}); no later menu came in time to "
                           "reuse it — the next menu's fit builds a fresh one"),
    "notice_refresh_failed": ("“{name}”: {what} could not be built — {error}. The next menu's fit sends the whole "
                              "history and builds one."),
    "notice_history_held": ("“{name}”: {what} was not built — the app's check of the outcomes P34 is sent holds "
                            "the history (the Data tab's “Ready for P34?” card says why). No menu goes to P34 until "
                            "it passes."),
    "notice_too_late": ("“{name}”: menu #{seq} could not use the fresh P34 context being built (ready in about "
                        "{eta}, after the menu needed its answer) — {what}. Refresh earlier: hours before a menu."),
    "notice_too_late_reuse": "it reused the older context {id} ({behind})",
    "notice_too_late_full": "its fit sent the whole history without keeping a context",
    "stage_fallback": "analysis step {stage} could not be scored on the kept context ({reason}) and was {action}",
    "stage_fallback_action": {"heal": "fitted again (timed as a full fit)", "skip": "skipped"},
    "fit_healed": "{n} step{s} fitted again",
    "cc_heal": (" — but its confidence correction ({now}) differs from the context's ({built}): P34 fits the "
                "analysis steps that honour it again, at a full fit's price"),
}

WORDS_UI = {
    "tip": ("P34 keeps this business's grounded history and fitted models as a context: a menu's fit that reuses it "
            "sends only the menu — minutes instead of hours, billed much cheaper. A reuse scores the menu against "
            "the history and sales as of the context's build: new data reaches P34 with a refresh."),
    "rows": {"id": "Context", "built": "Built", "history": "History", "uses": "Reused", "behind": "Behind",
             "expires": "P34 keeps it until", "models": "Models", "building": "Being built", "rule": "Next refresh",
             "decision": "Menu #{seq}"},
    "history": "{n} menus",
    "uses": "{n}×",
    "behind": "{label} (refreshed at {r} behind)",
    "models": "{ready} ready · {instant} instant · {failed} failed",
    "models_building": " · {building} building",
    "models_tip": ("ready: they score menus · instant: refused or abstained on the history — they answer every menu "
                   "with nothing · failed or skipped: no use"),
    "building": "{id} since {since}{eta}",
    "grounded": " — its history is grounded",
    "mode": "Mode",
    "refresh": {"label": "Refresh before next menu",
                "tip": "Build a fresh context from the latest data, so the next menu reuses it",
                "confirm_title": "Build a fresh P34 context?",
                "confirm": ("P34 grounds and fits the whole history again (billed as a full fit) and keeps it as a "
                            "fresh context — now, or with the next menu's fit where a build ahead is not used. Best "
                            "right after a big backfill or relabelling, hours before a menu.")},
    "drop": {"label": "Drop",
             "tip": "P34 forgets the kept context: the next menu's fit sends the whole history",
             "confirm_title": "Drop P34's kept context?",
             "confirm": ("P34 forgets the kept context (and one being built): the next menu's fit sends the whole "
                         "history and builds a fresh one — slower and dearer. Drop it when it is wrong; to bring new "
                         "data in, refresh it.")},
    "why_placeholder": "Why? (optional — the console and the robot read it)",
    "mode_said": "P34 context mode: {label} — {help}",
    "full_fits": {"label": "Always send full fits (rebuild the cache at every menu)",
                  "on": ("On — every menu's fit sends the whole history and P34 rebuilds the context: slower, billed "
                         "as a full fit each time. Your robot or agent may suggest switching it off; only you change "
                         "it."),
                  "off": ("Off — a menu's fit reuses the kept context (only the menu goes: minutes, much cheaper) "
                          "until its history has grown by a tenth after the menu it was built for, or at once on a "
                          "hard reason."),
                  "off_reuse": ("Off — a menu's fit reuses the kept context (only the menu goes: minutes, much "
                                "cheaper) until a hard reason — never refreshed for new data alone (“Reuse until "
                                "invalid”, below)."),
                  "off_setup": ("Off — while the business is being set up its first fit builds the context as a "
                                "warm-up (kept running past the menu's expiry until a model can score menus; a late "
                                "answer is discarded and a fresh menu assembled at once); then a menu's fit reuses "
                                "the kept context until its history has grown by a tenth after the menu it was built "
                                "for, or at once on a hard reason."),
                  "fast": ("On this market a full fit takes {full} to its first answer — longer than a menu stays "
                           "valid ({valid}) less the reserve: with full fits on, every menu expires before its fit "
                           "can answer — no fit, no trades. {auto}"),
                  "fast_auto": ("With Auto a menu's fit reuses the kept context (only the menu goes), and when "
                                "the next scheduled menu needs a fresh one — its history grown by a tenth, or a hard "
                                "reason — it is built ahead of that menu."),
                  "fast_auto_limited": ("With Auto a menu's fit reuses the kept context (only the menu goes); your "
                                        "plan counts its fits, so no context is built ahead — a menu whose fit must "
                                        "build a fresh one (its history grown by a tenth, or a hard reason) can "
                                        "expire before it answers, as with full fits."),
                  "confirm_title": "Always send full fits?",
                  "confirm": ("Every menu's fit then sends the whole history and P34 grounds and fits it again, "
                              "building a fresh context each time — slower ({full} to a first answer here, against "
                              "{reuse} for a reuse) and billed as a full fit at every menu. Switch it off any time; "
                              "your robot may suggest that, but never changes it."),
                  "ok": "Send full fits",
                  "suggested": ("Question #{tid} suggests switching full fits off — answer it there, or use this "
                                "switch")},
    "mode_cached": "When fits reuse the cache",
    "mode_cached_off": "Full fits are on: every menu rebuilds the context — switch them off to choose how it is reused",
}

REASONS_PLAIN = {"stale": "enough menus came since the history was cut", "refresh": "a fresh context was asked for",
                 "refused": "P34 refused to reuse the one before", "fallback": "P34 rebuilt it"}

FIT_WHY = {"description": "description changed", "schema": "columns changed", "window": "fit data amount changed",
           "policy": "outcome policy changed", "blank": "methods left blank changed",
           "risk": "risk settings changed", "horizon": "write-off horizon changed", "model": "model changed",
           "rebuilt": "history rebuilt",
           "refresh": "a refresh was asked for", "mode_fresh": "always full fits", "stale": "{n} menu{s} behind",
           "expired": "the kept one expired", "expiring": "the kept one expires soon",
           "failed": "the last build failed", "dropped": "the kept one was dropped",
           "no_servable": "no kept model scores menus", "refused": "P34 refused the reuse", "no_context": "the first",
           "setup": "setup", "planned": "built ahead", "build_in_flight": "another context is being built",
           "preload": "built ahead"}
FIRST = ("no_context", "setup")
NOTICE_EVERY_S = 86400

_lock = threading.Lock()
_plan_locks: dict[str, threading.Lock] = {}
_plan_started: dict[str, float] = {}
_last: dict[str, float] = {}


def _every(key: str, seconds: float, now: float | None = None) -> bool:
    now = now or time.time()
    with _lock:
        if now - _last.get(key, 0) >= seconds:
            _last[key] = now
            return True
    return False


def _notice(b: dict, kind: str, text: str, level: str = "warn", now: float | None = None) -> bool:
    now = now or time.time()
    try:
        cur = db.business(b["id"]) or b
        seen = (cur.get("meta") or {}).get("p34_context_notices")
        seen = dict(seen) if isinstance(seen, dict) else {}
        if now - float(seen.get(kind) or 0) < NOTICE_EVERY_S:
            return False
        db.merge_meta(b["id"], p34_context_notices={**seen, kind: now})
        db.notify(b["id"], level, text)
        return True
    except Exception as e:
        events.emit("error", f"the P34 context notice failed: {e}", business_id=b.get("id"))
        return False


def _expired_unused(b: dict, row: dict) -> None:
    if int(row.get("uses") or 0) != 0 or row.get("status") != "ready":
        return
    if row.get("origin") == "plan":
        _notice(b, "expired_unused", WORDS["notice_expired_unused"].format(
            name=b.get("name") or b["id"], id=row["id"], built=_utc(row.get("created_at"))))
        return
    f = db.q1("SELECT m.seq FROM fits f JOIN menus m ON m.id=f.menu_id WHERE f.id=?", (row.get("fit_id"),)) \
        if row.get("fit_id") else None
    events.emit("system", WORDS["expired_unused_fit"].format(
        id=row["id"], built=_utc(row.get("created_at")),
        what=f"menu #{f['seq']}'s fit" if f else "a menu's fit"), business_id=b["id"])


def _plan_lock(bid: str) -> threading.Lock:
    """The planner's per-business lock — never orchestrator._fit_lock (a menu never waits for a build ahead)."""
    with _lock:
        return _plan_locks.setdefault(bid, threading.Lock())


def _utc(ts: Any) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else "?"


def _span(s: float) -> str:
    from .menus import _span as span
    return span(s)


def reason_label(row: dict) -> str:
    if row.get("why"):
        return str(row["why"])
    code = row.get("reason") or ""
    return REASONS_PLAIN.get(code) or reason_words(code) if code else ""


def reason_words(key: str | None, /, **kw: Any) -> str:
    text = REASONS.get(key or "", key or "")
    if "r" not in kw and isinstance(kw.get("k"), int):
        kw["r"] = refresh_at(kw["k"])
    try:
        return text.format(**{"n": "?", "s": "s", "k": "?", "r": "?", "by": "someone", "code": key, "reason": "?",
                              "words": "each refused it", **kw})
    except (KeyError, IndexError, ValueError):
        return text



def _dec(r: dict | None) -> dict | None:
    if not r:
        return None
    out = dict(r)
    for k, d in (("columns", None), ("p34", {}), ("meta", {})):
        out[k] = db.jload(out.get(k), d) if isinstance(out.get(k), str) else (out.get(k) if out.get(k) is not None
                                                                                else d)
    out["window"] = p34.norm_window(out.get("window") or "")
    return out


def get(cid: str | None) -> dict | None:
    return _dec(db.q1("SELECT * FROM p34_contexts WHERE id=?", (cid,))) if cid else None


def rows(bid: str, statuses: tuple | None = None, limit: int = 50) -> list[dict]:
    """The business's contexts, newest first (`statuses`: only those)."""
    if statuses:
        marks = ",".join("?" * len(statuses))
        rs = db.q(f"SELECT * FROM p34_contexts WHERE business_id=? AND status IN ({marks}) ORDER BY created_at DESC "
                  "LIMIT ?", (bid, *statuses, limit))
    else:
        rs = db.q("SELECT * FROM p34_contexts WHERE business_id=? ORDER BY created_at DESC LIMIT ?", (bid, limit))
    return [_dec(r) for r in rs]


def ready(bid: str) -> dict | None:
    """The newest ready context (the one a reuse names)."""
    rs = rows(bid, ("ready",), 1)
    return rs[0] if rs else None


def building(bid: str) -> dict | None:
    """The context being built (at most one per business: decide and plan never start a second)."""
    rs = rows(bid, ("building",), 1)
    return rs[0] if rs else None


def current(bid: str) -> dict | None:
    """The context the next menu would use or wait for: the newest ready one, else the one being built."""
    return ready(bid) or building(bid)


def ahead(b: dict, now: float | None = None) -> dict | None:
    now = now or time.time()
    if _plan_lock(b["id"]).locked():
        return {"since": float(_plan_started.get(b["id"]) or now)}
    try:
        pend = p34.pending_context(b)
    except Exception:
        return None
    try:
        since = float((pend or {}).get("created_at") or 0)
    except (TypeError, ValueError):
        since = 0.0
    return {"since": since, "state": pend.get("state")} if pend and since and now - since < AHEAD_MAX_S else None


def mode(b: dict | None) -> str:
    m = str((b or {}).get("p34_context_mode") or "").strip().lower()
    return m if m in MODES else ""


def set_mode(b: dict, value: str, *, who: str) -> dict:
    v = str(value or "").strip().lower()
    v = "" if v == "auto" else v
    if v not in MODES:
        raise ValueError("mode: auto | fresh | reuse")
    db.update_business(b["id"], p34_context_mode=v)
    db.merge_meta(b["id"], p34_context_mode_set={"at": time.time(), "by": who, "mode": v or "auto"})
    events.emit("system", f"{who} set the P34 context mode to {WORDS['mode'][v]} — {WORDS['mode_help'][v]}",
                business_id=b["id"])
    if v != "fresh":
        for t in open_suggestions(b["id"]):
            _put_away(t, WORDS["suggest_moot"])
    events.state(b["id"], "menus")
    return {"ok": True, "mode": v, "label": WORDS["mode"][v]}


def _insert(b: dict, cid: str, *, status: str = "building", origin: str, fit_id: str | None, token: str | None,
            facts: dict, anchor: int | None, history_menus: int | None, columns: list | None, reason: str,
            why: str, by: str, p34doc: dict | None = None, now: float | None = None,
            meta: dict | None = None) -> dict | None:
    now = now or time.time()
    rec = None if "measured" in (meta or {}) else _measured_rec(b)
    if rec:
        meta = {**(meta or {}), "measured": rec}
    with db._write_lock:
        if db.q1("SELECT 1 FROM p34_contexts WHERE id=?", (cid,)):
            return get(cid)
        db.insert("p34_contexts", {
            "id": cid, "business_id": b["id"], "status": status, "origin": origin, "fit_id": fit_id, "token": token,
            "anchor_seq": anchor, "history_menus": history_menus, "desc_sig": facts.get("desc_sig"),
            "schema_sig": facts.get("schema_sig"), "window": json.dumps(facts.get("window") or {}) if facts.get(
                "window") else "", "policy": facts.get("policy") or "all", "model": facts.get("model") or "",
            "blank": json.dumps(p34.norm_blank(facts.get("blank"))) if p34.norm_blank(facts.get("blank")) else "",
            "risk": _risk_text(facts.get("risk")), "horizon": int(facts.get("horizon") or 0),
            "columns": db.jdump(columns) if columns else None, "reason": reason or "", "why": (why or "")[:400],
            "by": by or "", "created_at": now, "p34": db.jdump(p34doc or {}), "meta": db.jdump(meta or {})})
    events.emit("system", f"P34 context {cid} is being built ({reason_label({'why': why, 'reason': reason})})",
                business_id=b["id"])
    events.state(b["id"], "menus")
    return get(cid)


def _set(cid: str, **fields: Any) -> None:
    for k in ("p34", "meta", "columns"):
        if k in fields and not isinstance(fields[k], str) and fields[k] is not None:
            fields[k] = db.jdump(fields[k])
    db.update("p34_contexts", "id", cid, fields)



def _risk(v: Any) -> dict:
    if not v:
        return {}
    from . import risk_cut
    return risk_cut.norm(v)


def _risk_text(v: Any) -> str:
    s = _risk(v)
    return json.dumps(s, sort_keys=True) if s else ""


def facts(b: dict, model: str | None = None) -> dict:
    import hashlib
    from . import descriptions
    window = p34.context_window(b["folder"], p34.window_of(b))
    cw = p34.capped(b["folder"], window, p34.horizon_of(b))
    if cw.get("cap"):
        window = cw
    try:
        base = descriptions.request_text(b)[0] if b.get("id") else None
        text = p34.description_text(b["folder"], window, base, p34.left_out(p34.policy_of(b), p34.blank_of(b)))
        desc = hashlib.sha256(text.encode()).hexdigest()[:24]
    except Exception:
        desc = None
    try:
        schema = descriptions.sent_schema(b["folder"])
    except Exception:
        schema = None
    out = {"desc_sig": desc, "schema_sig": schema, "window": window, "policy": p34.policy_of(b),
           "model": model or (latest_model(b) if b.get("id") else None) or p34.settings(b)["p34_model"]
           or p34.V2_MODEL}
    if p34.blank_of(b):
        out["blank"] = p34.blank_of(b)
    risk = p34.risk_of(b)
    if risk:
        out["risk"] = risk
    from .writeoff_horizon import weeks_of
    if weeks_of(b):
        out["horizon"] = weeks_of(b)
    return out


def _rebuilt_since(b: dict, since: float) -> str | None:
    """The history rebuilt (datastream: a step that is not collection — a resize, a backfill, a re-budget, rows that fell more than a slide explains) since `since`: its words, else None."""
    try:
        from . import datastream
        for r in datastream._rebuilds(b["id"], since):
            if r.get("table") == "window" and r.get("label"):
                return str(r["label"])
    except Exception:
        return None
    return None


def capabilities() -> dict:
    try:
        return p34.v3_capabilities() or {}
    except Exception:
        return {}


def _cap_seconds(doc: dict, *keys: str, default: float) -> float:
    for k in keys:
        cur: Any = doc
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        try:
            if cur is not None and float(cur) > 0:
                return float(cur)
        except (TypeError, ValueError):
            continue
    return float(default)


def expires_at(row: dict) -> float | None:
    if row.get("expires_at"):
        return float(row["expires_at"])
    cap = capabilities()
    ttl = _cap_seconds(cap, "context.ttl_seconds", "context_ttl_seconds", "ttl_seconds", default=TTL_S)
    age = _cap_seconds(cap, "context.max_age_seconds", "context_max_age_seconds", "max_age_seconds",
                       default=MAX_AGE_S)
    used = float(row.get("last_used_at") or row.get("ready_at") or row.get("created_at") or 0)
    if not used:
        return None
    out = used + ttl
    if row.get("ready_at"):
        out = min(out, float(row["ready_at"]) + age)
    return out


def cut_at(row: dict) -> float:
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
    try:
        return float(meta.get("data_as_of") or row.get("created_at") or 0)
    except (TypeError, ValueError):
        return float(row.get("created_at") or 0)


def rebuilt_words(row: dict | None) -> str:
    meta = (row or {}).get("meta") if isinstance((row or {}).get("meta"), dict) else {}
    if not meta.get("data_as_of"):
        return ""
    return WORDS["rebuilt_from"].format(old=meta.get("replaced") or "?", asof=_utc(meta["data_as_of"]))


def asked_refresh(b: dict, row: dict, m: dict | None = None) -> bool:
    ask = (b.get("meta") or {}).get("p34_context_refresh")
    if not isinstance(ask, dict) or float(ask.get("at") or 0) <= cut_at(row):
        return False
    after = ask.get("after_seq")
    return not (after is not None and m is not None and m.get("seq") is not None and int(m["seq"]) <= int(after))


def hard_reasons(b: dict, row: dict, now: float, now_facts: dict, m: dict | None = None) -> list[str]:
    out = []
    if mode(b) == "fresh":
        out.append("mode_fresh")
    if asked_refresh(b, row, m):
        out.append("refresh")
    else:
        try:
            from . import cost_structure
            if float(cost_structure.rebuilt_mark(b).get("at") or 0) > cut_at(row):
                out.append("refresh")
            elif b.get("risk_brief"):
                from . import risk_step
                if float(risk_step.rebuilt_mark(b).get("at") or 0) > cut_at(row):
                    out.append("refresh")
        except Exception:
            pass
    if p34.norm_window(row.get("window") or {}) != p34.norm_window(now_facts.get("window") or {}):
        out.append("window")
    if p34.norm_policy(row.get("policy")) != p34.norm_policy(now_facts.get("policy")):
        out.append("policy")
    if p34.norm_blank(row.get("blank")) != p34.norm_blank(now_facts.get("blank")):
        out.append("blank")
    if _risk(row.get("risk")) != _risk(now_facts.get("risk")):
        out.append("risk")
    if int(row.get("horizon") or 0) != int(now_facts.get("horizon") or 0):
        out.append("horizon")
    if (row.get("model") or p34.V2_MODEL) != (now_facts.get("model") or p34.V2_MODEL):
        out.append("model")
    for code, key in (("schema", "schema_sig"), ("description", "desc_sig")):
        if not row.get(key) or not now_facts.get(key) or row[key] != now_facts[key]:
            out.append(code)
    if _rebuilt_since(b, cut_at(row) or now):
        out.append("rebuilt")
    exp = expires_at(row)
    if row.get("status") == "ready" and exp is not None and exp <= now + EXPIRY_MARGIN_S:
        out.append("expiring")
    return out


def staleness(b: dict, row: dict, m: dict | None = None) -> int:
    if m is not None and m.get("seq") is not None:
        upto = int(m["seq"])
    else:
        top = db.q1("SELECT MAX(seq) s FROM menus WHERE business_id=?", (b["id"],)) or {}
        upto = int(top.get("s") or 0) + 1
    anchor = int(row.get("anchor_seq") or 0)
    r = db.q1("SELECT COUNT(*) n FROM menus WHERE business_id=? AND seq>? AND seq<?", (b["id"], anchor, upto))
    return int((r or {}).get("n") or 0)


def growth(b: dict, row: dict, m: dict | None = None) -> int:
    return max(0, staleness(b, row, m) - 1)


def refresh_at(k: int) -> int:
    """The staleness (menus behind) at which a refresh is due for K = `k`: K menus of growth after the menu the context was built for (growth)."""
    return int(k) + 1


def _validity(b: dict, m: dict | None) -> float | None:
    """How long menu `m` stays valid (ready → expiry), else the business's latest menu's, else its recent menus' (menus.validity_estimate); None without any."""
    from . import menus
    for x in (m, menus.latest(b["id"])):
        if x and x.get("expires_at"):
            start = x.get("ready_at") or x.get("created_at")
            if start and float(x["expires_at"]) > float(start):
                return float(x["expires_at"]) - float(start)
    est = menus.validity_estimate(b)
    return float(est[0]) if est else None


def full_first_answer_s(b: dict) -> float:
    from . import menus
    return float(menus.full_time(b)["need_s"])


def reuse_first_answer_s(b: dict) -> float:
    """How long a reuse of a kept context takes to its first answer (menus.typical_fit_s, role reuse: ≥ 2 min)."""
    from . import menus
    return float(menus.typical_fit_s(b["id"], role="reuse")[0])


def _reserve(b: dict, m: dict | None) -> float:
    from . import calc_budget, menus
    return float(calc_budget.reserve_s(m or menus.latest(b["id"])))


def fast(b: dict, m: dict | None = None) -> bool:
    """A FAST market: a full fit's first answer takes longer than a menu stays valid less the reserve — a create at the menu would answer too late, so contexts are built ahead (plan)."""
    valid = _validity(b, m)
    return valid is not None and full_first_answer_s(b) > valid - _reserve(b, m)


def k_for(b: dict, row: dict, m: dict | None = None) -> int:
    return max(1, int(math.ceil(K_SHARE * int(row.get("history_menus") or 0) - 1e-9)))


def block_of(doc: dict | None) -> dict:
    if not isinstance(doc, dict):
        return {}
    inner = doc.get("context")
    if isinstance(inner, dict):
        return inner
    return doc if ("id" in doc and "status" in doc) or "models" in doc else {}


STARTED_STATES = ("building", "ready", "stale")
UNSTARTED_ERRORS = ("not_cacheable", "not_run", "grounding_failed")
VERDICT_KEYS = ("kind", "kind_detail", "path", "settled_menus", "menus_with_outcomes", "unsettled_menus",
                "min_settled_menus", "more_menus_needed", "settled_menus_needed", "ready_when_T", "ready_by_T",
                "settled_max_T", "lag_T", "lag_menus")


def _verdict(v: Any) -> dict | None:
    """A verdict trimmed to VERDICT_KEYS, its values short strings, finite numbers or null — None when nothing is left (not a dict, or none of the keys)."""
    if not isinstance(v, dict):
        return None
    out: dict[str, Any] = {}
    for k in VERDICT_KEYS:
        x = v.get(k)
        if x is None and k in v:
            out[k] = None
        elif isinstance(x, str) and len(x) <= 64:
            out[k] = x
        elif isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x):
            out[k] = x
    return out or None


def _verdicts(models: dict, steps: Any = None) -> dict:
    out = {str(ver): v for ver, md in models.items()
           if isinstance(md, dict) and (v := _verdict(md.get("verdict"))) is not None}
    for s in p34._steps(steps):
        name = str(s.get("model") or "")
        if name and name not in out and str(s.get("state") or "") in ("failed", "skipped") \
                and (v := _verdict(s.get("verdict"))) is not None:
            out[name] = v
    return out


def _summary(doc: dict | None, steps: Any = None) -> dict:
    doc = block_of(doc)
    out: dict[str, Any] = {}
    for k in ("status", "uses", "build_session_id", "drop_reason", "superseded_by"):
        if doc.get(k) is not None:
            out[k] = doc[k]
    for k in ("expires_at", "ready_at", "last_used_at", "created_at", "dropped_at"):
        ts = p34._ts(doc.get(k))
        if ts:
            out[k] = ts
    models = doc.get("models") if isinstance(doc.get("models"), dict) else {}
    counts: dict[str, int] = {}
    scored, instant, errors = [], [], {}
    started = False
    for ver, mdoc in models.items():
        if not isinstance(mdoc, dict):
            continue
        st = str(mdoc.get("state") or "")
        err = str(mdoc.get("error") or "")
        counts[st] = counts.get(st, 0) + 1
        if st == "ready":
            (instant if mdoc.get("instant") else scored).append(str(ver))
        if err:
            errors[str(ver)] = err[:80]
        if st in STARTED_STATES or (st in ("failed", "skipped") and err and err not in UNSTARTED_ERRORS):
            started = True
    if models:
        out["models"] = counts
        out["states"] = {str(v): str(md.get("state") or "") for v, md in models.items() if isinstance(md, dict)}
        if not any(out["states"].get(v) in p34.BUILDING_STATES for v in out["states"]):
            out["built_at"] = time.time()
        out["instant"] = instant
        out["errors"] = errors
        out["failures"] = {str(v): str(md["failure"]) for v, md in models.items()
                           if isinstance(md, dict) and md.get("failure")}
        out["refused_on_data"] = p34.refused_on_data(models)
        out["unanswered_on_data"] = p34.unanswered_on_data(models)
        out["answers_expected"] = p34.expected_answers(models)
        if out["refused_on_data"] or out["unanswered_on_data"]:
            out["refusal"] = p34.refusal_words(models)[:300]
        out["verdicts"] = _verdicts(models, steps)
    servable = ([str(x) for x in doc["servable_models"]] if isinstance(doc.get("servable_models"), list)
                else list(scored))
    if models or isinstance(doc.get("servable_models"), list):
        out["scoring"] = list(servable)
        out["servable"] = servable + [str(v) for v, md in models.items() if isinstance(md, dict) and str(
            md.get("state") or "") in ("pending", "building") and str(v) not in servable]
    hist = doc.get("history") if isinstance(doc.get("history"), dict) else {}
    if hist.get("menus") is not None:
        out["history_menus"] = hist.get("menus")
    if hist.get("labeled_rows") is not None:
        out["history_labeled"] = hist.get("labeled_rows")
    if isinstance(hist.get("raw_schema"), list):
        out["raw_schema"] = hist["raw_schema"][:2000]
    ground = doc.get("grounding") if isinstance(doc.get("grounding"), dict) else {}
    if "retained" in ground:
        out["grounding_done"] = bool(ground["retained"]) or out.get("status") == "ready"
    else:
        out["grounding_done"] = bool(doc.get("grounding_done") or out.get("status") == "ready"
                                     or ground.get("menu_reusable") is not None
                                     or ground.get("menu_seconds") is not None or started)
    if ground.get("menu_reusable") is not None:
        out["menu_reusable"] = bool(ground["menu_reusable"])
    for k in ("eta_seconds", "retry_after", "age_seconds"):
        if doc.get(k) is not None:
            try:
                out[k] = float(doc[k])
            except (TypeError, ValueError):
                pass
    if isinstance(doc.get("fallback"), dict):
        out["fallback"] = doc["fallback"]
    return out


def failure_words(doc: dict | None) -> str:
    doc = block_of(doc)
    ground = doc.get("grounding") if isinstance(doc.get("grounding"), dict) else {}
    if ground.get("menu_reusable") is False:
        return "its grounding cannot ground a new menu"
    errs = _summary(doc).get("errors") or {}
    return ", ".join(f"{v}: {e}" for v, e in errs.items())[:300]


def context_columns(row: dict | None) -> list:
    row = row or {}
    raw = (row.get("p34") or {}).get("raw_schema")
    return raw if isinstance(raw, list) and raw else (row.get("columns") or [])


def servable(row: dict) -> bool:
    s = (row.get("p34") or {}).get("servable")
    return True if s is None else bool(s)


def eta_s(b: dict, row: dict, now: float) -> float:
    doc = row.get("p34") or {}
    if doc.get("eta_seconds") is not None:
        polled = float(row.get("polled_at") or now)
        return max(0.0, float(doc["eta_seconds"]) - (now - polled))
    return max(0.0, float(row.get("created_at") or now) + full_first_answer_s(b) - now)


def grounding_done(row: dict) -> bool:
    return bool((row.get("p34") or {}).get("grounding_done"))


def built_cc(row: dict | None) -> tuple[bool, float | None]:
    meta = (row or {}).get("meta") or {}
    if not isinstance(meta, dict) or "cc" not in meta:
        return False, None
    try:
        return True, (float(meta["cc"]) if meta["cc"] is not None else None)
    except (TypeError, ValueError):
        return False, None


def cc_differs(row: dict | None, cc: Any) -> bool:
    known, built = built_cc(row)
    if cc is None:
        return False
    if not known:
        return True
    try:
        return abs(float(cc) - (CC_DEFAULT if built is None else built)) > 1e-9
    except (TypeError, ValueError):
        return False


def latest_cc(b: dict) -> float:
    """A context built ahead uses exactly the same setting as a menu fit."""
    from . import risk
    return risk.active_confidence(b)["cc"]


def latest_model(b: dict) -> str | None:
    try:
        from . import menus
        fp = ((menus.latest(b["id"]) or {}).get("meta") or {}).get("fit_params")
        model = fp.get("model") if isinstance(fp, dict) else None
        if not model:
            f = db.q1("SELECT params, request, model FROM fits WHERE business_id=? AND engine='p34' ORDER BY "
                      "submitted_at DESC LIMIT 1", (b["id"],))
            model = p34.fit_settings(f)[0] if f else None
        return str(model) if model else None
    except Exception:
        return None


def facts_sig(nf: dict) -> str:
    """What a context would be built from (facts) as one fingerprint — a build ahead's failures back off while it stays the same (_plan_backoff)."""
    import hashlib
    keep = {k: nf.get(k) for k in ("desc_sig", "schema_sig", "policy", "model")}
    keep["window"] = p34.norm_window(nf.get("window") or {})
    if p34.norm_blank(nf.get("blank")):
        keep["blank"] = p34.norm_blank(nf.get("blank"))
    if _risk(nf.get("risk")):
        keep["risk"] = _risk(nf.get("risk"))
    if nf.get("horizon"):
        keep["horizon"] = int(nf["horizon"])
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()[:16]



def _out(action: str, key: str, /, *, row: dict | None = None, now: float, **kw: Any) -> dict:
    role = {"reuse": "reuse", "wait": "reuse", "create": "build", "full": "full"}.get(action, "full")
    out = {"action": action, "role": role, "code": key, "context_id": (row or {}).get("id"),
           "why": reason_words(key, **{k: v for k, v in kw.items() if k in ("n", "s", "k", "r", "by", "code",
                                                                              "reason", "words")}),
           "at": now}
    out.update({k: v for k, v in kw.items() if k in ("staleness", "growth", "k", "eta_s", "retry_after", "hard")})
    return out


REFUSAL_GROWTH = 0.10


def refused_hold(b: dict, now: float, nf: dict, m: dict | None = None) -> dict | None:
    from . import menus
    if not menus.operating(b) or mode(b) == "fresh":
        return None
    last = rows(b["id"], None, 1)
    row = last[0] if last else None
    if not row or row.get("status") not in ("ready", "failed"):
        return None
    doc = row.get("p34") or {}
    if not doc.get("refused_on_data"):
        return None
    if [c for c in hard_reasons(b, row, now, nf, m) if c != "expiring"]:
        return None
    if p34.only_too_large(doc.get("failures")):
        return row
    if _labelling_changed(b, row):
        return None
    if p34.no_growth_help(doc.get("failures")):
        return row
    eta = settlement_eta(row)
    if eta is not None:
        return None if eta_due(b, eta, now) else row
    menus_n, labeled = _sent_now(b)
    left = _left(row)
    for was, now_v, more in ((row.get("history_menus") or doc.get("history_menus"), menus_n, left["menus"]),
                             (doc.get("history_labeled"), labeled, left["labeled"])):
        try:
            was_i, now_i = int(was) + more, int(now_v)
        except (TypeError, ValueError):
            continue
        if now_i - was_i >= max(1, int(math.ceil(REFUSAL_GROWTH * was_i - 1e-9))):
            return None
    return row


def _left_out(sent: Any) -> dict | None:
    try:
        if not isinstance(sent, dict):
            return None
        bl = sent.get("blanked") if isinstance(sent.get("blanked"), dict) else {}
        risk = sent.get("risk") if isinstance(sent.get("risk"), dict) else {}
        labeled = int(bl.get("risk") or 0) + int(risk.get("ref_outcomes") or 0)
        out = {k: v for k, v in (("labeled", labeled), ("menus", int(risk.get("ref_menus") or 0))) if v > 0}
        return out or None
    except Exception:
        return None


def _left(row: dict | None) -> dict:
    """{menus, labeled} a context row's build left out by the member's choices (its meta.left_out) — 0 where it keeps none (the default; a row from before the record)."""
    meta = (row or {}).get("meta")
    rec = meta.get("left_out") if isinstance(meta, dict) else None
    out = {"menus": 0, "labeled": 0}
    if isinstance(rec, dict):
        for k in out:
            out[k] = max(0, _int_or_none(rec.get(k)) or 0)
    return out


def hold_code(failures: Any) -> str:
    return ("data_too_large" if p34.only_too_large(failures) else
            "data_quantity" if p34.no_growth_help(failures) else "data_refused")


NO_GROWTH_HOLDS = ("data_too_large", "data_quantity")

SETTLE_LONG_STOP_S = 14 * 86400
NO_SETTLEMENT_KINDS = ("no_observed_actionable",)
NO_SETTLEMENT_DETAILS = ("beyond_search_limit", "not_reachable_by_settling_menus")
SETTLE_NEEDED_MAX = 100_000


def _settled_needed(v: Any) -> int | None:
    """A verdict's usable `settled_menus_needed` (a whole number, 1…SETTLE_NEEDED_MAX), else None — also for a verdict that names no settlement (NO_SETTLEMENT_KINDS, NO_SETTLEMENT_DETAILS)."""
    if not isinstance(v, dict) or v.get("kind") in NO_SETTLEMENT_KINDS or v.get("kind_detail") in NO_SETTLEMENT_DETAILS:
        return None
    n = v.get("settled_menus_needed")
    if isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) or n != int(n):
        return None
    return int(n) if 1 <= n <= SETTLE_NEEDED_MAX else None


def _int_or_none(v: Any) -> int | None:
    try:
        return int(v) if v is not None and not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None


def settlement_eta(row: dict | None, steps: Any = None) -> dict | None:
    try:
        if not row:
            return None
        doc = row.get("p34") or {}
        fails = doc.get("failures") if isinstance(doc.get("failures"), dict) else {}
        data = {str(k) for k, c in fails.items() if str(c) in p34.MODEL_DATA_FAILURES}
        data |= {p34._step_name(s) for s in p34._steps(steps) if p34._step_refused(s)}
        if not data:
            return None
        known = doc.get("verdicts") if isinstance(doc.get("verdicts"), dict) else {}
        more = _verdicts({}, steps)
        if row.get("fit_id") and not data <= {*known, *more}:
            r = db.q1("SELECT CASE WHEN json_valid(result) THEN json_extract(result, '$.steps') END s FROM fits "
                      "WHERE id=?", (row["fit_id"],))
            more = {**_verdicts({}, (r or {}).get("s")), **more}
        need: dict[str, tuple[int, dict]] = {}
        for name in sorted(data):
            v = known.get(name) or more.get(name)
            n = _settled_needed(v)
            if n is None:
                return None
            need[name] = (n, v)
        top = max(need, key=lambda k: need[k][0])
        meas = (row.get("meta") or {}).get("measured") if isinstance(row.get("meta"), dict) else None
        meas = meas if isinstance(meas, dict) else {}
        base, basis, measure = _int_or_none(meas.get("labeled_menus_settled")), "app", "settled"
        if base is None:
            base, measure = _int_or_none(meas.get("labeled_menus")), "all"
        if base is None:
            base, basis, measure = _int_or_none(need[top][1].get("menus_with_outcomes")), "p34", "settled"
        if base is None:
            return None
        menus_then = _int_or_none(meas.get("menus"))
        if menus_then is None:
            menus_then = _int_or_none(row.get("history_menus") or doc.get("history_menus"))
        return {"target": need[top][0], "base": base, "basis": basis, "measure": measure, "menus": menus_then,
                "at": float(row.get("created_at") or time.time()), "models": {k: v[0] for k, v in need.items()}}
    except Exception:
        return None


def _eta_settled(eta: dict) -> bool:
    """Whether settlement wait `eta`'s base counts the SETTLED menus with an outcome (its `measure`, settlement_eta)."""
    m = eta.get("measure")
    return m == "settled" if m else eta.get("basis") == "p34"


def _eta_count(cur: dict, eta: dict) -> int | None:
    if _eta_settled(eta) and "labeled_menus_settled" in cur:
        return cur["labeled_menus_settled"]
    return cur["labeled_menus"]


def eta_due(b: dict, eta: dict, now: float | None = None) -> str | None:
    now = now or time.time()
    cur = _measured_stored(b)
    target = int(eta.get("target") or 1)
    have = _eta_count(cur, eta)
    if have is not None and eta.get("base") is not None and have - int(eta["base"]) >= target:
        return "settled"
    if cur["menus"] is not None and eta.get("menus") is not None and cur["menus"] - int(eta["menus"]) >= 2 * target + 2:
        return "grown"
    if now - float(eta.get("at") or now) >= SETTLE_LONG_STOP_S:
        return "long_stop"
    return None


ETA_WORDS = {
    "wait": ("P34 can fit this history once {n} more menu{s} have their outcomes ({refusal}) — {have} of {goal} menus "
             "with an outcome now{late}, counted from {basis}; no new build until then, {until} at the latest"),
    "late_all": " ({u} of them in unsettled menus, which P34 leaves out — counted as the base was)",
    "basis_app": "the app's count when the refused context was built ({base})",
    "basis_p34": "P34's count at the build ({base} — the app kept no count of its own)",
    "have_none": "not counted yet",
    "settled": ("the menus with an outcome grew from {base} to {now} since the refused build — the {n} more P34 said "
                "it needs"),
    "grown": "the history grew by {grown} menus since the refused build — more than the {n} P34 said it needs",
    "long_stop": "{days} days passed since the refused build",
}


def eta_words(b: dict, eta: dict, refusal: str = "") -> str:
    cur = _measured_stored(b)
    n, base = int(eta.get("target") or 1), int(eta.get("base") or 0)
    have = _eta_count(cur, eta)
    late = ""
    try:
        lmu = int(cur.get("labeled_menus_unsettled") or 0)
        if have is not None and lmu and not cur.get("learned"):
            if _eta_settled(eta) and "labeled_menus_settled" in cur:
                from . import unsettled as us
                late = us.apart(lmu)
            else:
                late = ETA_WORDS["late_all"].format(u=f"{lmu:,}")
    except (TypeError, ValueError):
        late = ""
    return ETA_WORDS["wait"].format(
        n=n, s="" if n == 1 else "s", refusal=refusal or "each refused it", goal=base + n, late=late,
        have=have if have is not None else ETA_WORDS["have_none"],
        basis=ETA_WORDS["basis_app" if eta.get("basis") == "app" else "basis_p34"].format(base=base),
        until=_utc(float(eta.get("at") or time.time()) + SETTLE_LONG_STOP_S))


def eta_due_words(b: dict, eta: dict, due: str) -> str:
    cur = _measured_stored(b)
    n = int(eta.get("target") or 1)
    return ETA_WORDS[due].format(n=n, base=eta.get("base"), now=_eta_count(cur, eta),
                                 grown=(cur["menus"] or 0) - int(eta.get("menus") or 0),
                                 days=round(SETTLE_LONG_STOP_S / 86400))


def labelling_now(b: dict) -> str | None:
    try:
        from . import deep_step
        return (deep_step.history(b) or {}).get("labelling") or None
    except Exception:
        return None


def _labelling_changed(b: dict, row: dict) -> bool:
    try:
        from . import deep_step
        was = deep_step.context_history(row.get("id"))
        if not was or not was.get("labelling"):
            return False
        now = labelling_now(b)
        return bool(now and now != was["labelling"])
    except Exception:
        return False


def _setting(window: Any) -> dict:
    w = p34.norm_window(window)
    if "share" in w:
        return {"share": w["share"]}
    if "from" in w:
        return {"from": w["from"]}
    return w


def _measured(b: dict) -> dict:
    row = db.q1("SELECT measured FROM data_status WHERE business_id=?", (b["id"],)) or {}
    meas = db.jload(row.get("measured"), {}) or {}
    win = p34.window_of(b)
    w = meas.get("window") or {}
    h = (w.get("history") if win and _setting(w.get("spec")) == _setting(win) else None) or meas.get("history") or {}

    def num(v: Any) -> int | None:
        try:
            return int(v) if v is not None and not isinstance(v, bool) else None
        except (TypeError, ValueError):
            return None
    blk = meas.get("unsettled") if isinstance(meas.get("unsettled"), dict) else {}
    learned = bool(blk.get("learned"))
    lm, lmu = num(h.get("labeled_menus")), num(h.get("labeled_menus_unsettled"))
    out = {"menus": num(h.get("menus")), "labeled": num(h.get("labeled_rows")), "labeled_menus": lm}
    split = {"menus_unsettled": num(h.get("menus_unsettled")), "labeled_menus_unsettled": lmu,
             "labeled_unsettled": num(h.get("labeled_rows_unsettled"))}
    try:
        hz, now_hz = p34._pos_int(blk.get("horizon")), p34._pos_int(p34.horizon_of(b))
    except Exception:
        hz = now_hz = None
    if now_hz and hz == now_hz and any(v is not None for v in split.values()):
        out.update(labeled_menus_settled=lm if learned else None if lm is None or lmu is None else max(0, lm - lmu),
                   **split)
        if learned:
            out["learned"] = True
    elif now_hz and learned:
        out.update(labeled_menus_settled=lm, learned=True)
    elif now_hz:
        out.update(labeled_menus_settled=None, split_pending=True)
    return out


def _sent_now(b: dict) -> tuple[int | None, int | None]:
    h = _measured(b)
    return h["menus"], h["labeled"]


def _measured_stored(b: dict) -> dict:
    try:
        stored = db.business(b["id"])
    except Exception:
        stored = None
    return _measured(stored or b)


def _measured_rec(b: dict) -> dict | None:
    try:
        h = _measured_stored(b)
    except Exception:
        return None
    if h.get("split_pending"):
        h = {k: v for k, v in h.items() if k not in ("split_pending", "labeled_menus_settled")}
    return {**h, "at": time.time()} if any(v is not None for v in h.values()) else None


def history_now(b: dict) -> dict:
    h = _measured(b)
    out = {"menus": h["menus"], "labeled": h["labeled"]}
    mu, lu = h.get("menus_unsettled"), h.get("labeled_unsettled")
    if h.get("learned") or mu is None or h["menus"] is None:
        return out
    out["menus"], out["menus_unsettled"] = max(0, h["menus"] - mu), mu
    if lu is not None and h["labeled"] is not None:
        out["labeled"], out["labeled_unsettled"] = max(0, h["labeled"] - lu), lu
    return out


def _split_count(h: Any) -> bool:
    """Whether counts {menus, labeled, …} (history_now's, or a base stored from it) are split: settled, with the unsettled part beside them."""
    return isinstance(h, dict) and ("menus_unsettled" in h or "labeled_unsettled" in h)


def _sent_counts(h: Any) -> dict:
    """Split counts (history_now) back to what is sent — settled + unsettled; unsplit ones as they are."""
    h = h if isinstance(h, dict) else {}
    if not _split_count(h):
        return h
    out = {}
    for key in ("menus", "labeled"):
        v, u = h.get(key), h.get(f"{key}_unsettled")
        try:
            out[key] = None if v is None else int(v) + int(u or 0)
        except (TypeError, ValueError):
            out[key] = None
    return out


def _one_measure(base: Any, now_v: dict) -> tuple[Any, dict]:
    if _split_count(base) == _split_count(now_v):
        return base, now_v
    return _sent_counts(base), _sent_counts(now_v)


def growth_goal(base: Any) -> dict:
    """What `base` ({menus, labeled}: history_now) must reach to have grown by REFUSAL_GROWTH — {menus, labeled}, each None where the base has no count."""
    out: dict[str, int | None] = {}
    for key in ("menus", "labeled"):
        try:
            was = int((base or {}).get(key))
        except (TypeError, ValueError, AttributeError):
            out[key] = None
            continue
        out[key] = was + max(1, int(math.ceil(REFUSAL_GROWTH * was - 1e-9)))
    return out


def grew(b: dict, base: Any) -> bool:
    base, now_v = _one_measure(base, history_now(b))
    goal = growth_goal(base)
    return any(goal[k] is not None and now_v.get(k) is not None and now_v[k] >= goal[k] for k in ("menus", "labeled"))


def decide(b: dict, m: dict | None = None, *, model: str | None = None, now: float | None = None,
           record: bool = False, preview: bool = False, cc: float | None = None, hold: bool = True) -> dict:
    from . import menus
    now = now or time.time()
    if m is None:
        m = menus.current(b["id"])
    nf = facts(b, model)
    if hold and (held := refused_hold(b, now, nf, m)) is not None:
        code = hold_code((held.get("p34") or {}).get("failures"))
        refusal = (held.get("p34") or {}).get("refusal") or "each refused it"
        eta = settlement_eta(held) if code == "data_refused" else None
        dec = _out("hold", "data_settling" if eta else code, row=held, now=now,
                   words=eta_words(b, eta, refusal) if eta else refusal)
        if eta:
            dec["settle"] = {k: eta[k] for k in ("target", "base", "basis", "menus", "at")}
        dec["model"] = nf["model"]
        if record and not preview and m:
            _record(b, m, dec)
        return dec
    rd, bd = ready(b["id"]), building(b["id"])
    flight = None if bd else ahead(b, now)
    dec = None
    hard_rd: list[str] = []
    if rd:
        hard_rd = hard_reasons(b, rd, now, nf, m)
        if not hard_rd:
            n, k = staleness(b, rd, m), k_for(b, rd, m)
            g = max(0, n - 1)
            if not servable(rd):
                hard_rd = ["no_servable"]
            elif mode(b) == "reuse":
                dec = _out("reuse", "mode_reuse", row=rd, now=now, staleness=n, k=k, growth=g)
            elif g < k:
                dec = _out("reuse", "fresh", row=rd, now=now, staleness=n, k=k, growth=g)
            else:
                hard_rd = ["stale"]
                soft = {"n": n, "s": "" if n == 1 else "s", "k": k, "r": refresh_at(k), "staleness": n, "growth": g}
    if dec is None and bd:
        hard_bd = [c for c in hard_reasons(b, bd, now, nf, m) if c not in ("expiring",)]
        if hard_bd:
            if record and not preview:
                drop(b, bd, f"no longer serves: {reason_words(hard_bd[0])}", by="supervisor")
        else:
            left = float(m["expires_at"]) - now if m and m.get("expires_at") else None
            need = reuse_first_answer_s(b) + _reserve(b, m)
            eta = eta_s(b, bd, now)
            if left is None or eta <= left - need:
                if grounding_done(bd):
                    dec = _out("reuse", "building", row=bd, now=now, eta_s=eta)
                else:
                    wait = min(max(WAIT_MIN_S, eta / 4), WAIT_MAX_S)
                    dec = _out("wait", "building_wait", row=bd, now=now, eta_s=eta, retry_after=wait)
            else:
                dec = _out("full", "build_in_flight", row=bd, now=now, eta_s=eta)
    if dec is None and flight:
        left = float(m["expires_at"]) - now if m and m.get("expires_at") else None
        eta = max(0.0, float(flight["since"]) + full_first_answer_s(b) - now)
        if left is None or eta <= left - reuse_first_answer_s(b) - _reserve(b, m):
            dec = _out("wait", "ahead_wait", now=now, eta_s=eta, retry_after=min(max(WAIT_MIN_S, eta / 4), WAIT_MAX_S))
        else:
            dec = _out("full", "build_in_flight", now=now, eta_s=eta)
    if dec is None:
        if rd and hard_rd:
            code = hard_rd[0]
            if code == "stale":
                dec = _out("create", "stale", row=rd, now=now, k=soft["k"], **{x: soft[x] for x in ("n", "s", "r",
                                                                                                    "staleness",
                                                                                                    "growth")})
            else:
                ask = (b.get("meta") or {}).get("p34_context_refresh") or {}
                dec = _out("create", code, row=rd, now=now, hard=hard_rd, by=ask.get("by") or "someone")
        else:
            last = rows(b["id"], None, 1)
            code = "no_context"
            if last and last[0]["status"] in ENDED and last[0]["status"] != "superseded":
                code = {"failed": "failed", "dropped": "dropped"}.get(last[0]["status"], "expired")
            if not menus.operating(b):
                code = "setup"
            elif mode(b) == "fresh":
                code = "mode_fresh"
            dec = _out("create", code, now=now)
        dec["context_id"] = None if dec["action"] == "create" else dec.get("context_id")
    if dec["action"] == "reuse":
        if cc is None:
            cc = latest_cc(b)
        row = rd if rd and dec.get("context_id") == rd["id"] else bd
        if cc_differs(row, cc):
            built = built_cc(row)[1]
            dec["cc_heal"] = {"built": built, "now": float(cc)}
            dec["why"] += WORDS["cc_heal"].format(now=f"{float(cc):g}",
                                                  built=f"{built:g}" if built is not None else
                                                  ("P34's default" if built_cc(row)[0] else "unknown"))
    dec["model"] = nf["model"]
    if record and not preview and m:
        _record(b, m, dec)
    return dec


def _record(b: dict, m: dict, dec: dict) -> None:
    try:
        from . import menus
        rec = {k: dec.get(k) for k in ("action", "role", "code", "why", "context_id", "staleness", "growth", "k", "at")}
        old = (m.get("meta") or {}).get("context") if isinstance((m.get("meta") or {}).get("context"), dict) else {}
        menus._patch_meta(m["id"], {"context": rec})
        if [old.get(k) for k in ("action", "code", "context_id")] == [rec.get(k) for k in ("action", "code",
                                                                                         "context_id")]:
            return
        events.emit("supervisor", f"menu #{m['seq']}: P34 context — {decision_words(dec)}", business_id=b["id"])
        _too_late(b, m, dec)
    except Exception as e:
        events.emit("error", f"recording the P34 context decision failed: {e}", business_id=b.get("id"))


def on_v1(b: dict, menu_id: str | None, why: str) -> None:
    try:
        from . import menus
        m = menus.get(menu_id) if menu_id else None
        if m and isinstance((m.get("meta") or {}).get("context"), dict):
            _record(b, m, _out("v1", "v1", now=time.time(), words=why))
    except Exception as e:
        events.emit("error", f"correcting the P34 context record of a v1 fit failed: {e}", business_id=b.get("id"))


def _too_late(b: dict, m: dict, dec: dict) -> None:
    bd = building(b["id"])
    if not bd:
        return
    if dec.get("action") == "reuse" and dec.get("context_id") and dec["context_id"] != bd["id"]:
        n = int(dec.get("staleness") or 0)
        what = WORDS["notice_too_late_reuse"].format(id=dec["context_id"],
                                                     behind=f"{n} menu{'s' if n != 1 else ''} behind")
    elif dec.get("code") == "build_in_flight":
        what = WORDS["notice_too_late_full"]
    else:
        return
    _notice(b, "too_late", WORDS["notice_too_late"].format(name=b.get("name") or b["id"], seq=m.get("seq"),
                                                            eta=_span(eta_s(b, bd, time.time())), what=what))


def decision_words(dec: dict | None) -> str:
    if not dec:
        return ""
    head = WORDS["decision"].get(dec.get("action") or "", dec.get("action") or "")
    cid = dec.get("context_id")
    tail = ""
    if dec.get("action") == "reuse" and dec.get("staleness") is not None:
        n = int(dec["staleness"])
        tail = (f" ({n} menu{'s' if n != 1 else ''} behind"
                + (f"; refreshed at {refresh_at(dec['k'])} behind)" if dec.get("k") is not None else ")"))
    return f"{head}{f' {cid}' if cid else ''}{tail} — {dec.get('why') or ''}".rstrip(" —")


def fit_words(f: dict | None) -> tuple[str, str]:
    if not f or f.get("api") != p34.API_V3:
        return "", ""
    ctx = f.get("p34_context") if "p34_context" in f else None
    if ctx is None:
        req = f.get("request")
        req = db.jload(req, {}) if isinstance(req, str) else (req or {})
        ctx = req.get("context") if isinstance(req, dict) else None
    elif isinstance(ctx, str):
        ctx = db.jload(ctx, None)
    if not isinstance(ctx, dict) or not ctx.get("role"):
        return "", ""
    role, code = ctx.get("role"), ctx.get("code") or ""
    n = ctx.get("staleness")
    if ctx.get("fallback"):
        fb = ctx["fallback"] if isinstance(ctx["fallback"], dict) else {}
        reason = str(fb.get("reason") or "?")
        short = f"{WORDS['fit_fallback']} ({reason})"
        new = ctx.get("id") if ctx.get("id") != ctx.get("replaced") else None
        old = get(ctx.get("replaced")) or {}
        return short, WORDS["fit_fallback_long"].format(old=ctx.get("replaced") or "?", reason=reason,
                                                        new=f" as {new}" if new else "",
                                                        asof=f" (as of {_utc(cut_at(old))})" if old else "")
    if role == "reuse" and isinstance(ctx.get("refused"), dict):
        code = str(ctx["refused"].get("code") or "refused")
        return (WORDS["fit_refused"].format(code=code),
                WORDS["fit_refused_long"].format(id=ctx.get("id") or "?", code=code))
    if role == "reuse":
        row = get(ctx.get("id")) or {}
        parts = []
        if row.get("created_at") and f.get("submitted_at"):
            parts.append(f"{_span(max(0.0, float(f['submitted_at']) - float(row['created_at'])))} old")
        if n is not None:
            parts.append(f"{int(n)} menu{'s' if int(n) != 1 else ''} behind")
        healed = sum(1 for x in ctx.get("stage_fallbacks") or [] if isinstance(x, dict) and x.get("action") == "heal")
        if healed:
            parts.append(WORDS["fit_healed"].format(n=healed, s="" if healed == 1 else "s"))
        short = WORDS["fit_reuse"] + (f" ({', '.join(parts)})" if parts else "")
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        if meta.get("data_as_of"):
            return short, f"{short} — " + WORDS["fit_reuse_long_rebuilt"].format(
                id=ctx.get("id") or "?", old=meta.get("replaced") or "?", asof=_utc(meta["data_as_of"]))
        return short, f"{short} — " + WORDS["fit_reuse_long"].format(id=ctx.get("id") or "?",
                                                                       built=_utc(row.get("created_at")))
    if role == "build":
        why = FIT_WHY.get(code, reason_words(code) if code else "")
        if "{n}" in why:
            why = why.format(n=int(n), s="" if int(n) == 1 else "s") if n is not None else REASONS_PLAIN.get(code, "")
        head = WORDS["fit_build"] if code in FIRST or not code else WORDS["fit_refresh"]
        short = head + (f" ({why})" if why else "")
        return short, f"{short} — " + WORDS["fit_build_long"].format(id=ctx.get("id") or "(named when P34 answers)")
    why = (str(ctx.get("reason") or "") if ctx.get("created") is False else FIT_WHY.get(code, ""))
    short = WORDS["fit_full"] + (f" ({why})" if why else "")
    return short, f"{short} — " + WORDS["fit_full_long"]


def full_instead(b: dict, dec: dict | None, why: str) -> dict:
    now = time.time()
    bd = building(b["id"])
    if bd or ahead(b, now):
        out = _out("full", "build_in_flight", row=bd, now=now)
    else:
        out = _out("create", "refused", now=now, code=(dec or {}).get("refusal") or "refused")
        out["context_id"] = None
    out["why"] = why or out["why"]
    out["replaces"] = (dec or {}).get("action")
    out["model"] = (dec or {}).get("model")
    return out


def expected_role(b: dict, now: float | None = None) -> str:
    try:
        if not uses_v3(b):
            return "full"
        return "reuse" if decide(b, None, now=now, preview=True)["action"] in ("reuse", "wait") else "full"
    except Exception:
        return "full"


def uses_v3(b: dict, model: str | None = None) -> bool:
    if p34.settings(b)["p34_api_mode"] not in (p34.API_V3, p34.API_AUTO):
        return False
    try:
        from . import account
        if not account.capabilities()["p34"]:
            return False
    except Exception:
        return False
    return p34.api_for(False, model, b) == p34.API_V3


def offered(b: dict) -> bool:
    if uses_v3(b):
        return True
    try:
        if p34.settings(b)["p34_api_mode"] not in (p34.API_V3, p34.API_AUTO):
            return False
        if float(db.get_setting("p34_v3_absent_until", 0) or 0) > time.time():
            return False
        from . import account
        if not account.capabilities()["p34"]:
            return False
        return bool(db.q1("SELECT 1 FROM p34_contexts WHERE business_id=? AND created_at>? LIMIT 1",
                          (b["id"], time.time() - MAX_AGE_S)))
    except Exception:
        return False


def skip_precheck(dec: dict | None) -> bool:
    if not dec or dec.get("role") != "reuse":
        return False
    v = capabilities().get("reuse_counts_in_fit_window")
    return v is False or (isinstance(v, str) and v.strip().lower() in ("never", "none", "off", "false", "no"))



def request_for(b: dict, dec: dict, cc: float | None = None) -> dict:
    token = uuid.uuid4().hex
    action = dec.get("action")
    role = {"reuse": "reuse", "create": "build"}.get(action, "full")
    out: dict[str, Any] = {"role": role, "token": token, "cc": cc, "decision": {k: dec.get(k) for k in (
        "action", "code", "why", "staleness", "k", "replaces", "cc_heal") if dec.get(k) is not None}}
    if role == "reuse":
        row = get(dec.get("context_id")) or {}
        out.update(body={"id": dec["context_id"]}, context_id=dec["context_id"], columns=context_columns(row) or None)
    elif role == "build":
        out["body"] = {"create": True, "tag": b["id"], "idempotency_key": token}
    else:
        out["body"] = {"create": False}
    out["facts"] = facts(b, dec.get("model"))
    return out


def journal_record(v3: dict) -> dict:
    """What a fit's journal keeps of its v3 part (recover replays _record_fit with it): small — no columns."""
    return {k: v for k, v in v3.items() if k != "columns"}


def ctx_of(res: dict | None) -> tuple[str | None, dict]:
    block = (res or {}).get("context")
    block = block if isinstance(block, dict) else {}
    cid = block.get("id") or block.get("context_id") or (res or {}).get("context_id")
    return (cid if valid_id(cid) else None), block


def valid_id(cid: Any) -> bool:
    return isinstance(cid, str) and bool(ID_RE.fullmatch(cid))


def request_record(v3: dict, res: dict) -> dict:
    role = v3.get("role")
    cid, block = ctx_of(res)
    out: dict[str, Any] = {"role": role, **{k: v for k, v in (v3.get("decision") or {}).items()
                                           if k in ("code", "why", "staleness", "k", "action", "replaces")}}
    fb = block.get("fallback")
    if role == "reuse" and isinstance(fb, dict) and cid and cid != v3.get("context_id"):
        out.update(role="build", id=cid, created=True, replaced=v3.get("context_id"),
                   fallback={k: fb.get(k) for k in ("reason", "detail", "replaces")})
    elif role == "reuse":
        out["id"] = v3.get("context_id")
    elif role == "build":
        if block.get("created") is False:
            out.update(role="full", created=False, reason=block.get("reason") or "P34 keeps no context for it")
        elif cid:
            out.update(id=cid, created=True)
        else:
            out["created"] = None
    out["facts"] = v3.get("facts") or {}
    out["words"] = (WORDS["decision"]["reuse"] + f" {out.get('id')}" if out["role"] == "reuse" else
                    WORDS["decision"]["create"] + f" {out.get('id')}" if out["role"] == "build" else
                    WORDS["decision"]["full"])
    return out


def on_fit_recorded(b: dict, sid: str, res: dict, v3: dict, rec: dict, submitted_at: float,
                    sent: dict | None = None, recovered_for: str | None = None) -> None:
    from . import menus
    now = time.time()
    if rec.get("role") == "build" and rec.get("id") and rec.get("fallback"):
        old = rec.get("replaced")
        oldrow = get(old) or {}
        fb = rec["fallback"]
        _insert(b, rec["id"], origin="fallback", fit_id=sid, token=None, facts=v3.get("facts") or facts(b),
                anchor=oldrow.get("anchor_seq"), history_menus=oldrow.get("history_menus"),
                columns=oldrow.get("columns") or v3.get("columns"), reason="fallback",
                why=reason_words("fallback", reason=fb.get("reason") or "?"), by="fit",
                p34doc=_summary(ctx_of(res)[1]), now=submitted_at or now,
                meta=_rebuilt_meta(oldrow, old, v3))
        if oldrow and oldrow.get("status") in LIVE:
            _set(old, status="superseded", superseded_by=rec["id"], dropped_at=now,
                 error=str(fb.get("reason") or "")[:200])
        _supersede_building(b, keep=rec["id"])
        events.emit("supervisor", f"P34 fit {sid}: {reason_words('fallback', reason=fb.get('reason') or '?')}"
                    + (f" ({fb['detail']})" if fb.get("detail") else "") + f" — new context {rec['id']}",
                    business_id=b["id"])
    elif rec.get("role") == "build" and rec.get("id"):
        m = menus.get(recovered_for) if recovered_for else None if recovered_for is not None else menus.current(b["id"])
        if m:
            anchor = int(m["seq"]) - 1
        else:
            top = db.q1("SELECT MAX(seq) s FROM menus WHERE business_id=?" + (" AND created_at<=?" if recovered_for
                        is not None else ""), (b["id"], *((submitted_at,) if recovered_for is not None else ()))) or {}
            anchor = int(top.get("s") or 0)
        sent = sent if isinstance(sent, dict) else {}
        dec = v3.get("decision") or {}
        _insert(b, rec["id"], origin="fit", fit_id=sid, token=v3.get("token"), facts=v3.get("facts") or facts(b),
                anchor=anchor, history_menus=sent.get("history_menus"), columns=v3.get("columns"),
                reason=dec.get("code") or "no_context", why=dec.get("why") or "", by="fit",
                p34doc=_summary(ctx_of(res)[1]), now=submitted_at or now,
                meta=_built_meta(v3, sent))
        _supersede_building(b, keep=rec["id"], before=submitted_at if recovered_for is not None else None)
    elif rec.get("role") == "reuse" and rec.get("id"):
        db.x("UPDATE p34_contexts SET uses=uses+1, last_used_at=? WHERE id=?", (now, rec["id"]))
        events.state(b["id"], "menus")


def _built_meta(sub: dict, sent: dict | None) -> dict | None:
    out: dict[str, Any] = {"cc": sub.get("cc")} if "cc" in (sub or {}) else {}
    out.update(_request_ref(sent))
    try:
        rows = int((sent or {}).get("history_rows") or 0)
    except (TypeError, ValueError):
        rows = 0
    if rows > 0:
        out["history_rows"] = rows
    left = _left_out(sent)
    if left:
        out["left_out"] = left
    bal = (sent or {}).get("balance")
    if isinstance(bal, dict):
        out["balance"] = bal
    return out or None


def _request_ref(sent: dict | None) -> dict:
    req = (sent or {}).get("request")
    if not isinstance(req, dict) or not req.get("id"):
        return {}
    return {"request": {"id": req["id"], "sha": req.get("sha"), **({"anchor": req["anchor"]} if "anchor" in req
                                                                   else {})}}


def _planned_meta(sub: dict, sent: dict | None) -> dict | None:
    out = dict(_built_meta(sub, sent) or {})
    try:
        mt, hf = (sent or {}).get("menus_total"), (sent or {}).get("history_first")
        if isinstance(mt, (int, float)) and not isinstance(mt, bool) and mt > 0 and hf not in (None, ""):
            out.update(menus_total=int(mt), history_first=str(hf))
    except Exception:
        pass
    return out or None


def _rebuilt_meta(oldrow: dict, old: str | None, v3: dict) -> dict:
    out: dict[str, Any] = {"replaced": old}
    if oldrow:
        try:
            from . import deep_step
            om = oldrow.get("meta") or {}
            h = om.get("history") if om.get("replaced") else deep_step.context_history(old)
            if isinstance(h, dict) and h.get("fp"):
                out["history"] = h
        except Exception:
            pass
        out["data_as_of"] = cut_at(oldrow) or None
        if isinstance((oldrow.get("meta") or {}).get("measured"), dict):
            out["measured"] = oldrow["meta"]["measured"]
        if isinstance((oldrow.get("meta") or {}).get("left_out"), dict):
            out["left_out"] = oldrow["meta"]["left_out"]
        if isinstance((oldrow.get("meta") or {}).get("request"), dict):
            out["request"] = oldrow["meta"]["request"]
        if isinstance((oldrow.get("meta") or {}).get("balance"), dict):
            out["balance"] = oldrow["meta"]["balance"]
    if "cc" in (v3 or {}):
        out["cc"] = v3.get("cc")
        if v3.get("cc") is None and oldrow:
            om = oldrow.get("meta") or {}
            known, built = built_cc(oldrow)
            if built is not None:
                out["cc_applied"] = built
            elif isinstance(om, dict) and "cc_applied" in om:
                out["cc_applied"] = om["cc_applied"]
            elif known and isinstance(om, dict) and not om.get("replaced"):
                out["cc_applied"] = None
    return out


def _supersede_building(b: dict, keep: str, before: float | None = None) -> None:
    for r in rows(b["id"], ("building",)):
        if r["id"] != keep and (before is None or float(r.get("created_at") or 0) < before):
            _set(r["id"], status="superseded", superseded_by=keep)


def on_poll(f: dict, res: dict) -> None:
    b = db.business(f["business_id"])
    if not b:
        return
    cid, block = ctx_of(res)
    req = db.jload(f.get("request"), {}) if isinstance(f.get("request"), str) else (f.get("request") or {})
    ctx = req.get("context") if isinstance(req.get("context"), dict) else {}
    err = block.get("error") if isinstance(block.get("error"), dict) else {}
    if ctx.get("role") == "reuse" and not ctx.get("refused") and (
            err.get("code") == "context_mismatch" or str(res.get("error_code") or "") == "context_mismatch"):
        e = p34.ReuseRefused(p34.P34Error(int(err.get("status") or 409), {
            "code": "context_mismatch", **{k: err[k] for k in ("reason", "message") if err.get(k)}}))
        on_reuse_refused(b, {"context_id": ctx.get("id")}, e)
        ctx = {**ctx, "refused": {"code": "context_mismatch", "reason": err.get("reason")}}
        db.update("fits", "id", f["id"], {"request": db.jdump({**req, "context": ctx})})
        events.state(b["id"], "menus")
        return
    fb = block.get("fallback")
    if isinstance(fb, dict) and ctx.get("role") == "reuse" and not ctx.get("fallback"):
        old = ctx.get("id")
        ctx = {**ctx, "role": "build", "fallback": {k: fb.get(k) for k in ("reason", "detail", "replaces")},
               "replaced": old}
        if cid and cid != old:
            ctx["id"] = cid
            nf = ctx.get("facts") or facts(b)
            oldrow = get(old) or {}
            _insert(b, cid, origin="fallback", fit_id=f["id"], token=None, facts=nf,
                    anchor=oldrow.get("anchor_seq"), history_menus=oldrow.get("history_menus"),
                    columns=oldrow.get("columns"), reason="fallback",
                    why=reason_words("fallback", reason=fb.get("reason") or "?"), by="fit", p34doc=_summary(block),
                    meta=_rebuilt_meta(oldrow, old, {"cc": (req.get("confidence_correction"))}))
            if old:
                _set(old, status="superseded", superseded_by=cid, dropped_at=time.time(),
                     error=str(fb.get("reason") or "")[:200])
        db.update("fits", "id", f["id"], {"request": db.jdump({**req, "context": ctx}), "context_id": cid or old})
        events.emit("supervisor", f"P34 fit {f['id']}: {reason_words('fallback', reason=fb.get('reason') or '?')}"
                    + (f" — new context {cid}" if cid else ""), business_id=b["id"])
        events.state(b["id"], "menus")
        return
    if ctx.get("role") == "build" and cid and not ctx.get("id"):
        m = db.q1("SELECT seq FROM menus WHERE id=?", (f.get("menu_id"),)) if f.get("menu_id") else None
        sent = req.get("sent") if isinstance(req.get("sent"), dict) else {}
        left = _left_out(sent)
        meta = {**({"left_out": left} if left else {}), **_request_ref(sent),
                **({"balance": sent["balance"]} if isinstance(sent.get("balance"), dict) else {})}
        _insert(b, cid, origin="fit", fit_id=f["id"], token=None, facts=ctx.get("facts") or facts(b),
                anchor=int(m["seq"]) - 1 if m else None, history_menus=sent.get("history_menus"), columns=None,
                reason=ctx.get("code") or "no_context", why=ctx.get("why") or "", by="fit", p34doc=_summary(block),
                now=float(f.get("submitted_at") or time.time()), **({"meta": meta} if meta else {}))
        _supersede_building(b, keep=cid)
        db.update("fits", "id", f["id"], {"request": db.jdump({**req, "context": {**ctx, "id": cid, "created": True}}),
                                          "context_id": cid})
        ctx = {**ctx, "id": cid}
    sfb = block.get("stage_fallbacks")
    if ctx.get("role") == "reuse" and isinstance(sfb, list) and sfb != ctx.get("stage_fallbacks"):
        sfb = [x for x in sfb if isinstance(x, dict)][:20]
        heal = any(x.get("action") == "heal" for x in sfb)
        ctx = {**ctx, "stage_fallbacks": sfb, **({"timed_as": "full"} if heal else {})}
        db.update("fits", "id", f["id"], {"request": db.jdump({**req, "context": ctx})})
        events.emit("supervisor", f"P34 fit {f['id']}: " + "; ".join(
            WORDS["stage_fallback"].format(stage=x.get("stage") or "?", reason=x.get("reason") or "?",
                                           action=WORDS["stage_fallback_action"].get(x.get("action"), x.get("action")))
            for x in sfb), business_id=b["id"])
    if ctx.get("role") in ("build", "reuse") and cid:
        row = get(cid)
        if row and row["status"] in LIVE:
            summ = _summary(block, res.get("steps"))
            if block.get("status"):
                _set(cid, p34={**(row.get("p34") or {}), **summ})
            if ctx.get("role") == "build" or str(block.get("status") or "") in ENDED:
                _follow(b, row, block, summ, fit=f)
            elif str(block.get("status") or "") in LIVE:
                _heal_over(b, get(cid) or row, str(block["status"]))


def mismatched(f: dict | None) -> bool:
    if not f or f.get("api") != p34.API_V3 or f.get("status") != "failed":
        return False
    if str(f.get("error_code") or "") != "context_mismatch":
        return False
    req = db.jload(f.get("request"), {}) if isinstance(f.get("request"), str) else (f.get("request") or {})
    ctx = req.get("context") if isinstance(req, dict) and isinstance(req.get("context"), dict) else {}
    return ctx.get("role") == "reuse"


def mark_ready(b: dict, row: dict, summ: dict | None = None) -> None:
    now = time.time()
    summ = summ or {}
    _set(row["id"], status="ready", ready_at=float(summ.get("ready_at") or now),
         last_used_at=float(summ.get("last_used_at") or summ.get("ready_at") or now),
         expires_at=summ.get("expires_at"), error="")
    for r in rows(b["id"], ("ready",)):
        if r["id"] != row["id"] and float(r["created_at"] or 0) <= float(row["created_at"] or 0):
            _set(r["id"], status="superseded", superseded_by=row["id"])
    if row.get("origin") == "plan":
        last = ((db.business(b["id"]) or b).get("meta") or {}).get("p34_context_plan")
        if isinstance(last, dict) and last.get("failures"):
            db.merge_meta(b["id"], p34_context_plan={**last, "failures": 0})
    events.emit("system", f"P34 context {row['id']} is ready — the next menus send only their menu",
                business_id=b["id"])
    _wake(b, row["id"])
    if row.get("origin") == "plan":
        from . import p34_columns
        p34_columns.context_ready(b["id"])
    events.state(b["id"], "menus")


def _ended(b: dict, row: dict, status: str, error: str = "") -> None:
    _set(row["id"], status=status, error=(error or "")[:300])
    if status == "failed":
        events.emit("system", f"P34 context {row['id']} failed to build{f': {error[:200]}' if error else ''} — the "
                    "next menu's fit builds a fresh one", business_id=b["id"])
        if row.get("origin") == "plan":
            _refresh_failed(b, row.get("by") or "", row.get("reason") or "", error or "P34 says it failed")
            _plan_backoff(b, f"P34's build of context {row['id']} failed" + (f": {error[:200]}" if error else ""),
                          sig=facts_sig(row))
    _wake(b, row["id"])
    events.state(b["id"], "menus")


def _wake(b: dict, cid: str | None) -> None:
    cur = db.business(b["id"]) or b
    w = (cur.get("meta") or {}).get("p34_context_wait")
    if isinstance(w, dict) and w.get("context_id") == cid:
        db.merge_meta(b["id"], p34_context_wait=None, fit_retry_at=None)


def not_ready_wait(e: Any) -> bool:
    d = getattr(e, "detail", None)
    return getattr(e, "code", None) == "context_not_ready" and not (isinstance(d, dict) and d.get("reason") == "failed")


def on_reuse_refused(b: dict, dec: dict | None, e: Any, *, full_refused: bool = False) -> None:
    cid = (dec or {}).get("context_id")
    code = getattr(e, "code", None)
    if isinstance(dec, dict):
        dec["refusal"] = code or f"HTTP {getattr(e, 'status', '?')}"
    instead = (" — the whole history is not sent instead: the P34 fit allowance binds (a full fit)" if full_refused
               else None)
    if getattr(e, "absent", False):
        events.emit("supervisor", "the P34 fit could not reuse its context: P34's v3 API is not available"
                    + (instead or " — the whole history goes to v2"), business_id=b["id"])
        return
    row = get(cid)
    wait = not_ready_wait(e)
    if row and not wait:
        d = getattr(e, "detail", None)
        reason = d.get("reason") if isinstance(d, dict) else None
        now = time.time()
        fields: dict[str, Any] = {"status": "expired"}
        if code == "context_not_found":
            fields = {"status": "dropped", "dropped_at": now, "drop_reason": "P34 does not know it"}
        elif code == "context_not_ready":
            fields = {"status": "failed"}
        elif code == "context_expired" and reason == "superseded":
            fields = {"status": "superseded", "dropped_at": now}
            if valid_id(d.get("superseded_by")) and d["superseded_by"] != cid:
                fields["superseded_by"] = d["superseded_by"]
        elif code == "context_expired" and reason == "dropped":
            fields = {"status": "dropped", "dropped_at": now, "drop_reason": "P34 dropped it"}
        _set(cid, error=refusal_words(e)[:300], **fields)
    events.emit("supervisor", f"P34 refused to reuse context {cid or '?'}: {refusal_words(e)}"
                + ("" if wait else instead or " — the fit sends the whole history instead (not a failure)"),
                business_id=b["id"])
    events.state(b["id"], "menus")


def refusal_words(e: Any) -> str:
    d = getattr(e, "detail", None)
    code = getattr(e, "code", None)
    reason = d.get("reason") if isinstance(d, dict) else None
    msg = d.get("message") if isinstance(d, dict) else (d if isinstance(d, str) else None)
    return reason_words("refused", code=(code or f"HTTP {getattr(e, 'status', '?')}")
                        + (f": {reason}" if reason else "") + (f" — {str(msg)[:160]}" if msg else ""))


def retry_after(e: Any) -> float:
    d = getattr(e, "detail", None)
    try:
        v = float(d.get("retry_after")) if isinstance(d, dict) and d.get("retry_after") is not None else WAIT_MIN_S
    except (TypeError, ValueError):
        v = WAIT_MIN_S
    return min(max(v, WAIT_MIN_S), WAIT_MAX_S)


OUTCOME_COLS = {"profit", "historically_chosen", "historically_available", "T_lead", p34.PROFIT_SOURCE}


def check_menu(b: dict, dec: dict | None) -> dict:
    from . import menus
    cid = (dec or {}).get("context_id")
    row = get(cid) or {}
    m = p34.measure(b["folder"], window=p34.window_of(b))
    cur = m.get("current") or {}
    errors: list[dict] = []
    if not cur.get("rows"):
        errors.append({"code": "no_current_menu", "detail": "the current menu has no T=0 rows (menu 0)"})
    if cur.get("profit_on_task_rows"):
        errors.append({"code": "profit_on_task_rows",
                       "detail": f"{cur['profit_on_task_rows']} T=0 rows carry a profit (a menu's outcome is unknown)"})
    if cur.get("qty_not_positive"):
        errors.append({"code": "menus.qty_not_positive",
                       "detail": f"{cur['qty_not_positive']:,} T=0 rows have a missing, zero or negative qty — "
                                 f"{p34.QTY_RULE}"})
    try:
        from . import grouping_check
        refused = grouping_check.menu_refusal(b, b["folder"], frames=m)
        if refused:
            errors.append(refused)
    except Exception:
        pass
    try:
        from . import competition_check
        refused = competition_check.menu_refusal(b, b["folder"], frames=m)
        if refused:
            errors.append(refused)
    except Exception:
        pass
    cols = context_columns(row)
    names = {str(c[0]) for c in cols if isinstance(c, (list, tuple)) and c} - OUTCOME_COLS - set(p34.LABEL_COLS)
    if names:
        path = p34.table_path(b["folder"], "current_menu") or p34.table_path(b["folder"], "menus")
        try:
            have = {n for n, _ in p34.table_columns(path)} if path else set()
        except Exception:
            have = set()
        missing = sorted(names - have)
    else:
        missing = list(cur.get("features_missing") or [])
    if missing:
        errors.append({"code": "features_missing", "detail": "missing on the T=0 rows (the kept context was sent "
                       "them): " + ", ".join(missing[:12]) + (" …" if len(missing) > 12 else "")})
    from . import label_balance
    errors.extend(label_balance.context_refusals(b, row if row.get("id") else None))
    ok = not errors
    now = time.time()
    from .senior import kept_validate_warnings
    kept = kept_validate_warnings(((db.business(b["id"]) or b).get("meta") or {}).get("last_validate"))
    db.merge_meta(b["id"], last_validate={"at": now, "ok": ok, "errors": errors, "warnings": kept, "local": True,
                                          "menu_only": True, "context_id": cid,
                                          "counts": {"current_rows": cur.get("rows") or 0}})
    try:
        menus.on_validate(b, ok)
    except Exception as e:
        events.emit("error", f"recording the menu-only check on the menu failed: {e}", business_id=b["id"])
    return {"ok": ok, "errors": errors, "warnings": [], "local": True, "menu_only": True, "context_id": cid,
            "counts": {"current_rows": cur.get("rows") or 0},
            "note": f"a menu-only check: this menu's fit reuses P34's kept context {cid} and sends only its T=0 rows"}



def _get_doc(cid: str) -> dict | None:
    if not valid_id(cid):
        return {"gone": "invalid_id"}
    try:
        with p34.using(p34.API_V3):
            return block_of(p34._call("GET", f"/context/{cid}", timeout=30))
    except p34.P34Error as e:
        if p34.v3_absent(e):
            p34.mark_v3_absent(f"GET /v3/context answered HTTP {e.status}")
            return None
        code = p34.context_code(e)
        if e.status in (404, 410) or code in ("context_not_found", "context_expired"):
            return {"gone": code or f"http_{e.status}", "detail": e.detail}
        return None
    except httpx.HTTPError:
        return None


def poll_row(row: dict, now: float | None = None) -> dict | None:
    now = now or time.time()
    b = db.business(row["business_id"])
    if not b:
        return row
    doc = _get_doc(row["id"])
    if doc is None:
        _set(row["id"], polled_at=now)
        return get(row["id"])
    if doc.get("gone"):
        d = doc.get("detail")
        reason = d.get("reason") if isinstance(d, dict) else None
        status = "expired" if doc["gone"] == "context_expired" else "dropped"
        _expired_unused(b, row)
        _set(row["id"], status=status, polled_at=now, error=str(reason or doc["gone"])[:200],
             **({"dropped_at": now, "drop_reason": "P34 does not know it"} if status == "dropped" else {}))
        _wake(b, row["id"])
        events.state(b["id"], "menus")
        return get(row["id"])
    summ = _summary(doc)
    merged = {**(row.get("p34") or {}), **summ}
    fields: dict[str, Any] = {"p34": merged, "polled_at": now}
    for k in ("expires_at", "last_used_at"):
        if summ.get(k):
            fields[k] = summ[k]
    if summ.get("uses") is not None:
        try:
            fields["uses"] = max(int(row.get("uses") or 0), int(summ["uses"]))
        except (TypeError, ValueError):
            pass
    if row.get("history_menus") is None and summ.get("history_menus") is not None:
        fields["history_menus"] = summ["history_menus"]
    _set(row["id"], **fields)
    _follow(b, row, doc, summ)
    return get(row["id"])


def _follow(b: dict, row: dict, doc: dict, summ: dict | None = None, *, fit: dict | None = None) -> None:
    summ = summ if summ is not None else _summary(doc)
    st = str(doc.get("status") or "")
    cur = get(row["id"]) or row
    if row["status"] == "ready" and st == "failed" and (hp := heal_in_flight(cur, doc, fit)):
        _heal_wait(b, cur, hp, before=row)
        from . import warmup
        warmup.on_context(db.business(b["id"]) or b, get(row["id"]) or cur)
        return
    if st in LIVE:
        _heal_over(b, cur, st)
    if st in ("expired", "dropped"):
        gone: dict[str, Any] = {"dropped_at": summ.get("dropped_at") or time.time()}
        if st == "dropped":
            gone["drop_reason"] = str(summ.get("drop_reason") or "P34 dropped it")[:200]
        if st == "dropped" and summ.get("drop_reason") == "superseded":
            st = "superseded"
            if valid_id(summ.get("superseded_by")):
                gone["superseded_by"] = summ["superseded_by"]
    else:
        gone = {}
    if row["status"] == "building":
        if st == "ready":
            mark_ready(b, cur, summ)
        elif st in ("failed", "expired", "dropped", "superseded"):
            if gone:
                _set(row["id"], **gone)
            _ended(b, cur, st, failure_words(doc) if st == "failed" else str(summ.get("drop_reason") or ""))
        elif summ.get("grounding_done") and not (row.get("p34") or {}).get("grounding_done"):
            _wake(b, row["id"])
    elif row["status"] == "ready" and st in ("expired", "dropped", "superseded", "failed"):
        healed = (cur.get("p34") or {}).get("heal_pending")
        if healed:
            events.emit("system", WORDS["heal_ended"].format(id=row["id"], st=st), business_id=b["id"])
        _set(row["id"], status=st, **gone,
             **({"error": failure_words(doc)[:300]} if st == "failed" else {}),
             **({"p34": {k: v for k, v in (cur.get("p34") or {}).items() if k != "heal_pending"}} if healed else {}))
        if st == "expired":
            _expired_unused(b, cur)
        _wake(b, row["id"])
        events.state(b["id"], "menus")
    from . import warmup
    warmup.on_context(db.business(b["id"]) or b, get(row["id"]) or cur)


def poll_due(now: float | None = None) -> int:
    now = now or time.time()
    n = 0
    from . import warmup
    waits = warmup.waiting_ids() + model_wait_ids() + heal_ids()
    marks = ",".join("?" for _ in waits) or "''"
    for r in db.q("SELECT * FROM p34_contexts WHERE (status='building' AND COALESCE(polled_at, 0)<?) OR "
                  "(status='ready' AND COALESCE(polled_at, 0)<?) OR "
                  f"(status='ready' AND id IN ({marks}) AND COALESCE(polled_at, 0)<?) ORDER BY created_at",
                  (now - POLL_EVERY_S, now - READY_POLL_S, *waits, now - POLL_EVERY_S)):
        try:
            poll_row(_dec(r), now)
            n += 1
        except Exception as e:
            events.emit("error", f"polling P34 context {r['id']}: {e}", business_id=r["business_id"])
    return n


HEAL_GRACE_S = 30 * 60
HEAL_STATES = ("stale", "pending", "building")
HEAL_FITS = 3
HEAL_KEEPS = ("status", "servable", "scoring")


def _heals(entries: Any) -> list[dict]:
    return [x for x in (entries if isinstance(entries, list) else []) if isinstance(x, dict)
            and x.get("action") == "heal"]


HEAL_REASONS = ("context_missing", "context_stale", "context_stale_env", "score_model_error")


def _skipped(entries: Any) -> bool:
    xs = [x for x in (entries if isinstance(entries, list) else []) if isinstance(x, dict)]
    return (any(x.get("action") == "skip" and str(x.get("reason") or "") in HEAL_REASONS for x in xs)
            and not any(x.get("action") == "heal" for x in xs))


def heal_in_flight(row: dict, doc: dict, fit: dict | None = None, now: float | None = None) -> dict | None:
    try:
        if str(doc.get("status") or "") != "failed":
            return None
        now = now or time.time()
        was = (row.get("p34") or {}).get("heal_pending")
        was = was if isinstance(was, dict) else {}
        sfb = doc.get("stage_fallbacks")
        heals = _heals(sfb)
        hf = fit if heals and fit else None
        cands = ([fit] if fit else []) + ([{"id": was["fit_id"]}] if was.get("fit_id") else []) + db.q(
            "SELECT id FROM fits WHERE context_id=? ORDER BY submitted_at DESC LIMIT ?", (row["id"], HEAL_FITS))
        for c in cands:
            if hf is not None:
                break
            hs = _heals(p34.stage_fallbacks(c))
            if hs:
                heals, hf = heals or hs, c
        models = doc.get("models") if isinstance(doc.get("models"), dict) else {}
        if not heals and (_skipped(sfb) or any(_skipped(p34.stage_fallbacks(c)) for c in (
                ([fit] if fit else []) + ([{"id": was["fit_id"]}] if was.get("fit_id") else [])))):
            return None
        if not heals and not was:
            if not any(isinstance(m, dict) and str(m.get("state") or "") == "stale" and not m.get("failure")
                       for m in models.values()):
                return None
            hf = db.q1("SELECT id FROM fits WHERE context_id=? AND status IN ({}) AND json_valid(request) AND "
                       "json_extract(request, '$.context.role')='reuse' ORDER BY submitted_at DESC LIMIT 1".format(
                           ",".join("?" for _ in p34.LIVE)), (row["id"], *p34.LIVE))
            if not hf:
                return None
            known = p34.stage_fallbacks(hf)
            heals = _heals(known)
            if not heals and _skipped(known):
                return None
        fid = (hf or {}).get("id") or was.get("fit_id")
        st = (db.q1("SELECT status FROM fits WHERE id=?", (fid,)) or {}).get("status") if fid else None
        healing = any(isinstance(m, dict) and str(m.get("state") or "") in HEAL_STATES for m in models.values())
        if st is not None and st not in p34.LIVE:
            return None
        if st is None and not healing:
            return None
        since = float(was.get("at") or now)
        if now - since >= HEAL_GRACE_S:
            return None
        stages = sorted({str(x.get("stage")) for x in heals}) or list(was.get("stages") or [])
        return {"fit_id": fid, "stages": stages, "at": since}
    except Exception:
        return None


def _heal_wait(b: dict, row: dict, hp: dict, before: dict | None = None) -> None:
    doc = row.get("p34") or {}
    was = (before or {}).get("p34") or {}
    first = not isinstance(doc.get("heal_pending"), dict)
    _set(row["id"], p34={**{k: v for k, v in doc.items() if k not in HEAL_KEEPS},
                         **{k: was[k] for k in HEAL_KEEPS if k in was}, "heal_pending": hp})
    if first:
        events.emit("system", WORDS["heal_wait"].format(id=row["id"], fit=(hp.get("fit_id") or "?")[:12],
                                                        m=round(HEAL_GRACE_S / 60)), business_id=b["id"])


def _heal_over(b: dict, row: dict, st: str) -> None:
    doc = row.get("p34") or {}
    if st == "ready" and isinstance(doc.get("heal_pending"), dict):
        _set(row["id"], p34={k: v for k, v in doc.items() if k != "heal_pending"})
        events.emit("system", WORDS["heal_ok"].format(id=row["id"], st=st), business_id=b["id"])


def heal_ids() -> list[str]:
    return [r["id"] for r in db.q("SELECT id FROM p34_contexts WHERE status='ready' AND json_valid(p34) AND "
                                  "json_extract(p34, '$.heal_pending') IS NOT NULL")]



def model_wait(b: dict | None) -> dict | None:
    w = ((b or {}).get("meta") or {}).get("p34_model_wait")
    return w if isinstance(w, dict) and w.get("context_id") else None


def model_wait_ids() -> list[str]:
    out = []
    for r in db.q("SELECT meta FROM businesses WHERE status='running' AND stage='fit' AND meta LIKE "
                  "'%p34_model_wait%'"):
        w = model_wait({"meta": db.jload(r.get("meta"), {}) or {}})
        if w:
            out.append(str(w["context_id"]))
    return out


def still_building(row: dict | None, names: list | None = None) -> list[str]:
    doc = (row or {}).get("p34") or {}
    want = None if names is None else {str(x) for x in names}
    states = doc.get("states")
    if isinstance(states, dict) and states:
        return sorted(k for k, v in states.items() if v in p34.BUILDING_STATES and (want is None or k in want))
    serv, scor = doc.get("servable"), {str(x) for x in doc.get("scoring") or []}
    return sorted(str(x) for x in serv or [] if str(x) not in scor and (want is None or str(x) in want)) \
        if isinstance(serv, list) else []


def _delete(cid: str) -> tuple[bool, str]:
    if not valid_id(cid):
        return True, ""
    try:
        with p34.using(p34.API_V3):
            p34._call("DELETE", f"/context/{cid}", timeout=30)
        return True, ""
    except p34.P34Error as e:
        if p34.v3_absent(e):
            return False, "P34's v3 API is not available"
        if e.status in (404, 410) or p34.context_code(e) in ("context_not_found", "context_expired"):
            return True, ""
        return False, f"HTTP {e.status}: {str(e.detail)[:160]}"
    except httpx.HTTPError as e:
        return False, f"{type(e).__name__}: {str(e)[:160]}"


def drop(b: dict, row: dict, why: str, *, by: str) -> dict:
    now = time.time()
    if row["status"] in ("dropped",) and row.get("dropped_at"):
        return {"ok": True, "said": WORDS["dropped"].format(id=row["id"])}
    told, err = _delete(row["id"])
    _set(row["id"], status="dropped", drop_reason=(why or "")[:200], **({"dropped_at": now} if told else {}),
         **({"error": err} if err else {}))
    events.emit("system", f"P34 context {row['id']} dropped by {by}: {why}"
                + ("" if told else f" (P34 is told later: {err})"), business_id=b["id"])
    _wake(b, row["id"])
    events.state(b["id"], "menus")
    return {"ok": True, "said": WORDS["dropped"].format(id=row["id"])}


def drop_all(b: dict, why: str, *, by: str) -> list[str]:
    out = []
    for r in db.q("SELECT * FROM p34_contexts WHERE business_id=? AND dropped_at IS NULL", (b["id"],)):
        row = _dec(r)
        if row["status"] in ("building", "ready") or row["status"] in ENDED:
            try:
                drop(b, row, why, by=by)
                out.append(row["id"])
            except Exception as e:
                events.emit("error", f"dropping P34 context {row['id']}: {e}", business_id=b["id"])
    return out


def forget_business(b: dict) -> None:
    ids = [r["id"] for r in db.q("SELECT id FROM p34_contexts WHERE business_id=? AND dropped_at IS NULL",
                                 (b["id"],))]
    if not ids:
        return

    def go() -> None:
        for cid in ids:
            _delete(cid)
    threading.Thread(target=go, daemon=True, name=f"ctx-drop-{b['id']}").start()


def sweep(now: float | None = None) -> dict:
    now = now or time.time()
    out = {"expired": 0, "deleted": 0, "pruned": 0}
    for r in db.q("SELECT * FROM p34_contexts WHERE status IN ('ready','building')"):
        row = _dec(r)
        exp = expires_at(row) if row["status"] == "ready" else (float(row["expires_at"]) if row.get("expires_at")
                                                               else None)
        if exp is not None and exp < now:
            _set(row["id"], status="expired")
            out["expired"] += 1
            b = db.business(row["business_id"])
            if b:
                _expired_unused(b, row)
    live = ",".join("?" * len(p34.LIVE))
    for r in db.q("SELECT id, business_id FROM p34_contexts c WHERE status IN ('superseded','failed','expired',"
                  "'dropped') AND dropped_at IS NULL AND NOT EXISTS (SELECT 1 FROM fits f WHERE f.context_id=c.id AND "
                  f"f.status IN ({live}))", tuple(p34.LIVE)):
        told, err = _delete(r["id"])
        if told:
            _set(r["id"], dropped_at=now)
            out["deleted"] += 1
    for b in db.q("SELECT business_id, COUNT(*) n FROM p34_contexts GROUP BY business_id HAVING n>?", (KEEP_ROWS,)):
        keep = [x["id"] for x in db.q("SELECT id FROM p34_contexts WHERE business_id=? ORDER BY created_at DESC "
                                      "LIMIT ?", (b["business_id"], KEEP_ROWS))]
        marks = ",".join("?" * len(keep))
        gone = db.q(f"SELECT id, token FROM p34_contexts WHERE business_id=? AND id NOT IN ({marks}) AND status IN "
                    "('superseded','failed','expired','dropped') AND dropped_at IS NOT NULL",
                    (b["business_id"], *keep))
        biz = db.business(b["business_id"]) or {}
        for x in gone:
            db.x("DELETE FROM p34_contexts WHERE id=?", (x["id"],))
            _forget_journal(biz, x.get("token"))
            out["pruned"] += 1
    return out



def next_ready_at(b: dict, now: float | None = None) -> float | None:
    """When the next menu is expected ready: the next cycle (businesses.next_cycle_at) plus its queue, assembly and validate (schedule.estimates)."""
    nxt = b.get("next_cycle_at")
    if not nxt:
        return None
    try:
        from . import schedule
        est = schedule.estimates(b)
        extra = sum(float((est.get(p) or {}).get("seconds") or 0) for p in ("queue", "fetch", "match", "assemble",
                                                                             "validate"))
    except Exception:
        extra = 0.0
    return float(nxt) + extra


def plan_due(b: dict, now: float | None = None) -> dict | None:
    """Whether the planner builds a context for business `b` now: {why, at (when it is due), next_ready_at} — or None."""
    from . import fit_burst, flags, menus
    now = now or time.time()
    if not flags.run_on(b) or not menus.operating(b) or mode(b) == "fresh" or b.get("status") == "archived":
        return None
    if _backing_off(b, now):
        return None
    if menus.current(b["id"]) or building(b["id"]) or _plan_lock(b["id"]).locked() or p34.pending_context(b):
        return None
    if not uses_v3(b, latest_model(b)) or fit_burst.limited():
        return None
    dec = decide(b, None, now=now, preview=True)
    if dec["action"] != "create" or dec["code"] in ("setup",):
        return None
    if not fast(b):
        return None
    nra = next_ready_at(b, now)
    if nra is None or nra <= now:
        return None
    at = nra - PLAN_LEAD_FACTOR * full_first_answer_s(b) - PLAN_EXTRA_S
    if now < at:
        return None
    return {"why": dec["why"], "code": dec["code"], "at": at, "next_ready_at": nra}


def _backing_off(b: dict, now: float) -> bool:
    meta = b.get("meta") or {}
    last = meta.get("p34_context_plan") if isinstance(meta.get("p34_context_plan"), dict) else {}
    if not last.get("error") or (last.get("sig") and last["sig"] != facts_sig(facts(b))):
        return False
    if last.get("permanent"):
        return True
    nxt = last.get("next_at")
    return now < float(nxt if nxt is not None else float(last.get("at") or 0) + PLAN_RETRY_S)


def preload(b: dict, why: str, now: float | None = None) -> bool:
    from . import fit_burst, menus
    now = now or time.time()
    if not menus.operating(b) or mode(b) == "fresh" or b.get("status") == "archived" or not uses_v3(b):
        return False
    if fit_burst.limited() or building(b["id"]) or _plan_lock(b["id"]).locked() or p34.pending_context(b) \
            or _backing_off(b, now):
        return False
    dec = decide(b, None, now=now, preview=True)
    if dec["action"] != "create":
        return False
    went = start_build(b, reason=dec["code"], why=f"{reason_words('preload')} — {dec['why']}"[:300],
                       by="supervisor")
    if went:
        events.emit("supervisor", f"{why} — P34's context is built ahead now ({dec['why']}): the next menu reuses it",
                    business_id=b["id"])
    return went


def plan(b: dict, now: float | None = None) -> dict | None:
    """The planner's look at business `b` (tick, every PLAN_EVERY_S): when plan_due, a context is built ahead now — in the background, under the planner's own lock."""
    due = plan_due(b, now)
    if not due:
        return None
    start_build(b, reason=due["code"], why=f"{reason_words('planned')} — {due['why']}", by="planner")
    return due


def start_build(b: dict, *, reason: str, why: str, by: str, wait: bool = False) -> bool:
    lock = _plan_lock(b["id"])
    if not lock.acquire(blocking=False):
        return False
    _plan_started[b["id"]] = time.time()

    def go() -> None:
        try:
            build_ahead(b["id"], reason=reason, why=why, by=by)
        except Exception as e:
            events.emit("error", f"building a P34 context ahead failed: {type(e).__name__}: {e}", business_id=b["id"])
        finally:
            _plan_started.pop(b["id"], None)
            lock.release()
    if wait:
        go()
        return True
    try:
        threading.Thread(target=go, daemon=True, name=f"ctx-{b['id']}").start()
    except Exception:
        _plan_started.pop(b["id"], None)
        lock.release()
        return False
    return True


def build_ahead(bid: str, *, reason: str, why: str, by: str) -> dict | None:
    from . import descriptions, menus
    b = db.business(bid)
    if not b or building(bid) or p34.pending_context(b):
        return None
    now = time.time()
    nf = facts(b)
    window = p34.resolve_window(b["folder"], p34.window_of(b), p34.horizon_of(b))
    policy = p34.policy_of(b)
    blank = p34.blank_of(b)
    risk = p34.risk_of(b)
    base = descriptions.request_text(b)[0]
    token = uuid.uuid4().hex
    top = menus.latest(bid)
    anchor = int(top["seq"]) if top and top["status"] in menus.CLOSED else (int(top["seq"]) - 1 if top else 0)
    cc = latest_cc(b)
    sub = {"reason": reason, "why": why[:300], "by": by, "anchor_seq": anchor, "facts": nf, "token": token, "cc": cc,
           "began": now}
    sent: dict = {}
    info: dict = {}
    sig = facts_sig(nf)
    from . import deep_step
    prep = deep_step.prepare(b, nf["model"])
    hold = prep.get("hold")
    try:
        res = p34._post_tables("/context", b, api=p34.API_V3, model=nf["model"], timeout=600, window=window,
                               sent=sent, policy=policy, base=base, submission_context=sub, confidence_correction=cc,
                               blank=blank, step_cap=hold["cap"] if hold else None,
                               **({"risk": risk} if risk else {}),
                               v3ctx={"create": True, "tag": bid, "idempotency_key": token}, token=token, info=info)
    except p34.P34Error as e:
        if p34.v3_absent(e):
            p34.mark_v3_absent(f"POST /v3/context answered HTTP {e.status}", bid)
        p34.source_refused(e.detail)
        _plan_failed(b, p34_refusal_words(e), by=by, reason=reason, sig=sig, permanent=never_builds(e))
        return None
    except p34.SubmissionUnknown as e:
        _plan_failed(b, f"its outcome is unknown — reconciled by its idempotency key ({str(e)[:160]})", unknown=True,
                     sig=sig)
        return None
    except p34.BuildDeferred as e:
        _plan_failed(b, f"it {p34.deferred_words(e)}: {str(e)[:200]}", retry=True, sig=sig)
        return None
    except p34.HistoryRefused as e:
        _history_held(b, e, by=by, reason=reason, sig=sig)
        return None
    except (p34.TooLate, ValueError, httpx.HTTPError, OSError, p34.BuildFailed) as e:
        _plan_failed(b, f"{type(e).__name__}: {str(e)[:200]}", by=by, reason=reason, sig=sig)
        return None
    row = register_ack(b, res, sub, sent=sent, columns=info.get("columns"), now=now)
    if row and prep.get("history"):
        _set(row["id"], meta={**((get(row["id"]) or row).get("meta") or {}), "history": prep["history"]})
        row = get(row["id"]) or row
    return row


def never_builds(e: Any) -> bool:
    status = getattr(e, "status", None)
    return p34.context_code(e) == "context_not_supported" or bool(status in (403, 422) and p34.v1_only(e))


def p34_refusal_words(e: Any) -> str:
    d = getattr(e, "detail", None)
    code = d.get("code") if isinstance(d, dict) else None
    msg = (d.get("message") or d.get("detail")) if isinstance(d, dict) else (d if isinstance(d, str) else None)
    status = getattr(e, "status", None)
    if status == 429:
        head = "P34 refused it for the plan's limits"
    elif isinstance(code, str) and code.startswith("context_"):
        head = "P34 keeps no context of this business" if code == "context_not_supported" else "P34 refused it"
    elif status in (403, 422) and p34.v1_only(e):
        head = "P34 serves this business's fits on v1 only, where it keeps no context"
    elif isinstance(status, int) and status >= 500:
        head = "P34 could not take it right now"
    else:
        head = "P34 refused it"
    return head + (f": {str(msg)[:200]}" if msg else "")


def _plan_backoff(b: dict, why: str, *, sig: str | None, permanent: bool = False, retry: bool = False,
                  unknown: bool = False) -> dict:
    now = time.time()
    last = ((db.business(b["id"]) or b).get("meta") or {}).get("p34_context_plan")
    last = last if isinstance(last, dict) else {}
    n = int(last.get("failures") or 0) if last.get("sig") == sig else 0
    if not (retry or unknown):
        n += 1
    wait = 60 if retry else PLAN_RETRY_S if unknown else min(PLAN_RETRY_S * 2 ** max(0, n - 1), PLAN_BACKOFF_MAX_S)
    rec = {"at": now, "error": why[:300], "unknown": unknown, "failures": n, "sig": sig, "permanent": permanent,
           "next_at": None if permanent else now + wait}
    db.merge_meta(b["id"], p34_context_plan=rec)
    return rec


def _plan_failed(b: dict, why: str, *, unknown: bool = False, retry: bool = False, by: str = "",
                 reason: str = "", sig: str | None = None, permanent: bool = False) -> None:
    _plan_backoff(b, why, sig=sig if sig is not None else facts_sig(facts(b)), permanent=permanent, retry=retry,
                  unknown=unknown)
    events.emit("supervisor", f"building a P34 context ahead of the next menu did not go: {why}"
                + (" — not tried again while the business's facts stay" if permanent else ""), business_id=b["id"])
    if not unknown and not retry:
        _refresh_failed(b, by, reason, why)
    _wake(b, None)


def _history_held(b: dict, e: Any, *, by: str, reason: str, sig: str | None) -> None:
    codes = sorted({str(x.get("code")) for x in (getattr(e, "errors", None) or []) if isinstance(x, dict)})
    why = f"the app's check of the history's outcomes held it ({', '.join(codes) or 'labels'})"
    _plan_backoff(b, why, sig=sig if sig is not None else facts_sig(facts(b)))
    events.emit("supervisor", f"building a P34 context ahead of the next menu did not go: {why}", business_id=b["id"])
    if reason == "refresh" and by and by != "planner":
        _notice(b, "refresh_failed", WORDS["notice_history_held"].format(
            name=b.get("name") or b["id"], what=f"the fresh P34 context {by} asked for"))
    _wake(b, None)


def _refresh_failed(b: dict, by: str, reason: str, error: str) -> None:
    what = (f"the fresh P34 context {by} asked for" if reason == "refresh" and by and by != "planner" else
            "the P34 context built ahead of the next menu")
    _notice(b, "refresh_failed", WORDS["notice_refresh_failed"].format(name=b.get("name") or b["id"], what=what,
                                                                        error=str(error)[:200]))


def _recovered_began(b: dict, sub: dict, state: dict, at: float) -> float:
    v = sub.get("began")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        rid = (((state.get("sent") or {}).get("request")) or {}).get("id")
        from . import p34_confirm
        built = (p34_confirm._head(b["id"], rid) or {}).get("built_at") if rid else None
        if isinstance(built, (int, float)) and not isinstance(built, bool):
            return min(float(at), float(built))
    except Exception:
        pass
    return float(at)


def register_ack(b: dict, res: dict, sub: dict, *, sent: dict | None = None, columns: list | None = None,
                 now: float | None = None, recovered: bool = False, began: float | None = None) -> dict | None:
    cid = (res or {}).get("context_id")
    if not valid_id(cid):
        _settle(b, sub.get("token"), "lost")
        events.emit("error", f"P34's answer to a build ahead named no context: {json.dumps(res, default=str)[:300]}",
                    business_id=b["id"])
        _plan_failed(b, "P34's answer named no context", by=sub.get("by") or "", reason=sub.get("reason") or "")
        return None
    sent = sent if isinstance(sent, dict) else {}
    doc = block_of(res)
    summ = _summary(doc)
    row = _insert(b, cid, origin="plan", fit_id=_id(res.get("build_session_id")), token=sub.get("token"),
                  facts=sub.get("facts") or facts(b), anchor=sub.get("anchor_seq"),
                  history_menus=sent.get("history_menus") if sent.get("history_menus") is not None
                  else summ.get("history_menus"), columns=columns, reason=sub.get("reason") or "planned",
                  why=sub.get("why") or "", by=sub.get("by") or "planner", p34doc=summ, now=now,
                  meta=_planned_meta(sub, sent))
    if not recovered:
        last = ((db.business(b["id"]) or b).get("meta") or {}).get("p34_context_plan")
        last = last if isinstance(last, dict) else {}
        db.merge_meta(b["id"], p34_context_plan={**{k: last[k] for k in ("failures", "sig") if k in last},
                                                 "at": time.time(), "context_id": cid, "error": None})
    _settle(b, sub.get("token"), "registered", context_id=cid)
    if isinstance((res or {}).get("parse_report"), dict):
        p34._confirm(b, sent, res["parse_report"], "context",
                     began=now if began is None else began)
    if row:
        if not recovered:
            _supersede_building(b, keep=cid)
        if row["status"] == "building" and doc.get("status") not in (None, "building"):
            _follow(b, row, doc, summ)
            row = get(cid)
    _wake(b, None)
    return row


def _journal(b: dict, token: Any):
    import pathlib
    if not isinstance(token, str) or not JOURNAL_RE.fullmatch(token) or not b.get("folder"):
        return None
    return pathlib.Path(b["folder"]) / p34.CONTEXTS / token


def _settle(b: dict, token: Any, state: str, **fields: Any) -> None:
    """A build ahead's journal settled (SETTLED: registered — its row exists —, lost): never read again by recover or pending_context."""
    from .p34_upload import durable_json
    d = _journal(b, token)
    if d is None or not (d / "state.json").exists():
        return
    try:
        st = json.loads((d / "state.json").read_text())
        if not isinstance(st, dict) or st.get("state") == state:
            return
        st.update(state=state, updated_at=time.time(), **fields)
        durable_json(d / "state.json", st)
    except (OSError, ValueError) as e:
        events.emit("error", f"settling the P34 context journal {token}: {e}", business_id=b.get("id"))


def _forget_journal(b: dict, token: Any) -> None:
    """A build ahead's journal removed (its registry row was pruned, or it settled long ago)."""
    import shutil
    d = _journal(b, token)
    if d is not None and d.is_dir():
        shutil.rmtree(d, ignore_errors=True)


def _id(v: Any) -> str | None:
    return str(v)[:200] if isinstance(v, (str, int)) and str(v) else None


def recover(b: dict, now: float | None = None) -> int:
    import pathlib
    from .p34_upload import durable_json
    now = now or time.time()
    root = pathlib.Path(b["folder"]) / p34.CONTEXTS
    if not root.exists():
        return 0
    n = 0
    listed: list | None = None
    for path in sorted(root.glob("*/state.json")):
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(state, dict) or state.get("business_id") not in (None, b["id"]):
            continue
        st = state.get("state")
        if st == "unknown" and p34.release_unavailable(b, path):
            n += 1
            continue
        sub = state.get("context") if isinstance(state.get("context"), dict) else {}
        sub = {**sub, "token": path.parent.name}
        sent_at = float(state.get("created_at") or state.get("updated_at") or now)
        if st in SETTLED:
            if now - float(state.get("updated_at") or sent_at) > MAX_AGE_S:
                _forget_journal(b, path.parent.name)
            continue
        if st == "acknowledged":
            try:
                resp = json.loads((path.parent / "response.json").read_text())
            except (OSError, ValueError):
                resp = {}
            data = resp.get("data") if isinstance(resp, dict) else None
            cid = (data or {}).get("context_id") if isinstance(data, dict) else None
            if not valid_id(cid) or get(cid):
                _settle(b, sub["token"], "registered" if valid_id(cid) else "lost", context_id=cid)
            elif now - sent_at > MAX_AGE_S:
                _settle(b, sub["token"], "lost", context_id=cid)
            else:
                register_ack(b, data, sub, sent=state.get("sent"), now=sent_at, recovered=True,
                             began=_recovered_began(b, sub, state, sent_at))
                n += 1
            continue
        if st not in ("prepared", "sending", "unknown"):
            continue
        age = now - float(state.get("updated_at") or state.get("created_at") or now)
        if st in ("sending", "unknown"):
            if listed is None:
                listed = _list_tagged(b["id"])
            hit = next((c for c in listed or [] if isinstance(c, dict)
                        and c.get("idempotency_key") == state.get("token")), None)
            if hit and (hit.get("context_id") or hit.get("id")):
                data = {**hit, "context_id": hit.get("context_id") or hit.get("id")}
                state.update(state="acknowledged", context_id=data["context_id"], updated_at=now)
                durable_json(path, state)
                register_ack(b, data, sub, sent=state.get("sent"), now=sent_at, recovered=True,
                             began=_recovered_began(b, sub, state, sent_at))
                n += 1
                continue
        if age >= UNKNOWN_GRACE_S and listed is not None or (st == "prepared" and age >= UNKNOWN_GRACE_S):
            state.update(state="lost" if st != "prepared" else "not_sent", updated_at=now)
            durable_json(path, state)
            n += 1
    return n


FIT_LOOKUP_SLOW_S = 600
RECOVER_MIN_AGE_S = 300


def recover_fits(b: dict, now: float | None = None) -> int:
    import pathlib
    now = now or time.time()
    root = pathlib.Path(b["folder"]) / p34.SUBMISSIONS
    if not root.exists():
        return 0
    todo, fresh = [], False
    for path in sorted(root.glob("*/state.json")):
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if (not isinstance(state, dict) or state.get("state") not in ("sending", "unknown", p34.LAPSED)
                or (state["state"] == p34.LAPSED and now - float(state.get("created_at") or 0) > MAX_AGE_S)
                or state.get("business_id") not in (None, b["id"]) or not p34.keyed_build(state, path.parent.name)
                or p34.uploading(path.parent.name)):
            continue
        try:
            if p34.answered_unavailable(json.loads((path.parent / "response.json").read_text())):
                continue
        except (OSError, ValueError):
            pass
        todo.append(path)
        fresh = fresh or now - float(state.get("created_at") or 0) < UNKNOWN_GRACE_S
    if not todo or (not fresh and not _every(f"fit-lookup:{b['id']}", FIT_LOOKUP_SLOW_S, now)):
        return 0
    listed = _list_tagged(b["id"])
    if not listed:
        return 0
    n = 0
    for path in todo:
        hit = next((c for c in listed if isinstance(c, dict) and c.get("idempotency_key") == path.parent.name), None)
        cid = (hit or {}).get("context_id") or (hit or {}).get("id")
        sid = _id((hit or {}).get("build_session_id"))
        if not (hit and valid_id(cid) and sid):
            continue
        try:
            age = float(hit["age_seconds"]) if hit.get("age_seconds") is not None else now - float(
                p34._ts(hit.get("created_at")) or now)
        except (TypeError, ValueError):
            age = 0.0
        if age < RECOVER_MIN_AGE_S:
            continue
        if p34.recover_by_key(b, path, sid=sid, block={**hit, "id": cid}):
            n += 1
    return n


def _list_tagged(bid: str) -> list | None:
    try:
        with p34.using(p34.API_V3):
            doc = p34._call("GET", f"/contexts?tag={bid}", timeout=30)
    except (p34.P34Error, httpx.HTTPError):
        return None
    if isinstance(doc, dict):
        doc = doc.get("contexts") or doc.get("items") or []
    return doc if isinstance(doc, list) else None


def refresh(b: dict, *, why: str, by: str, robot: bool = False, now: float | None = None,
            defer: bool = False) -> dict:
    from . import fit_burst, menus
    now = now or time.time()
    if not uses_v3(b):
        return {"ok": False, "error": WORDS["unreachable"] if offered(b) else WORDS["refresh_refused_v3"]}
    if mode(b) == "fresh":
        return {"ok": False, "error": WORDS["refresh_refused_fresh"]}
    bd = building(b["id"])
    if bd:
        return {"ok": False, "error": WORDS["refresh_refused_building"].format(since=_utc(bd["created_at"]))}
    flight = ahead(b, now)
    if flight:
        return {"ok": False, "error": WORDS["refresh_refused_building"].format(since=_utc(flight["since"]))}
    meta = b.get("meta") or {}
    if robot:
        last = float(meta.get("p34_context_refresh_robot_at") or 0)
        if now - last < ROBOT_REFRESH_EVERY_S:
            return {"ok": False, "error": WORDS["refresh_refused_rate"].format(at=_utc(last))}
    before = {"p34_context_refresh": meta.get("p34_context_refresh"),
              **({"p34_context_refresh_robot_at": meta.get("p34_context_refresh_robot_at")} if robot else {})}
    rec = {"at": now, "by": by, "why": (why or "")[:300]}
    cur = menus.current(b["id"])
    if cur:
        rec["after_seq"] = int(cur["seq"])
    db.merge_meta(b["id"], p34_context_refresh=rec,
                  **({"p34_context_refresh_robot_at": now} if robot else {}))
    b = db.business(b["id"]) or b
    if fit_burst.limited() or cur or defer:
        said = (WORDS["refresh_after_menu"].format(seq=cur["seq"]) if cur else WORDS["refresh_idle"] if defer
                else WORDS["refresh_next"])
        events.emit("system", f"{by} asked for a fresh P34 context: {why} — {said}", business_id=b["id"])
        events.state(b["id"], "menus")
        return {"ok": True, "action": "next_menu", "said": said}
    if not start_build(b, reason="refresh", why=reason_words("refresh", by=by) + (f": {why}" if why else ""), by=by):
        db.merge_meta(b["id"], **before)
        return {"ok": False, "error": WORDS["refresh_refused_building"].format(
            since=_utc(_plan_started.get(b["id"]) or now))}
    events.emit("system", f"{by} asked for a fresh P34 context: {why}", business_id=b["id"])
    events.state(b["id"], "menus")
    return {"ok": True, "action": "building", "said": WORDS["refresh_building"]}


REFIT_BY = "the operator"
REFIT_WHY = "P34 released a new model{model}: one fresh build of the history it refused"
REFIT_LINES = {"asked": "{who}: a fresh build asked — {said} (context {cid}, refused by {models})",
               "would_ask": "{who}: would ask a fresh build (dry run) — context {cid}, refused by {models}",
               "deferred": "{who}: a fresh build asked for its next fit — {said} (context {cid}, refused by {models})",
               "would_defer": ("{who}: would ask a fresh build for its next fit (dry run) — {said} (context {cid}, "
                               "refused by {models})"),
               "resumed": "{who}: tried again — {said} (context {cid}, refused by {models})",
               "would_resume": ("{who}: would try again (dry run) — its warm-up's NO SCORING question put away "
                                "(context {cid}, refused by {models})"),
               "pending": "{who}: nothing new — {said} (context {cid}, refused by {models})",
               "refused": "{who}: not asked — {said} (context {cid}, refused by {models})",
               "none": "no business's newest P34 context is held on a data refusal{by}"}
REFIT_SAID = {"idle": "nothing is built now: {why}",
              "run_off": "RUN is off", "status": "the business is {status}", "setup": "the business is being set up",
              "other_question": "another question waits on the member",
              "changing": "its change #{seq} is {status} — what it changes is built with it",
              "instrument": "its instrument holds every fit ({why})",
              "resumed": ("its warm-up's NO SCORING question is put away and the business resumes — its next fit "
                          "builds a fresh context"),
              "not_parked": ("it is not parked on its warm-up's NO SCORING question ({why}) — the member's “Try "
                             "again” builds afresh")}
REFIT_STATUS = {"needs_user": "waiting for the member", "waiting_data": "waiting for usable data",
                "limited": "held by a limit", "escalated": "waiting for the HyperC team"}


REFIT_LIFTED = ("mode_fresh", "window", "policy", "blank", "risk", "horizon", "model", "schema", "description",
                "rebuilt")


def held_on_data(b: dict, model: str | None = None) -> dict | None:
    last = rows(b["id"], None, 1)
    row = last[0] if last else None
    if not row or row.get("status") not in ("ready", "failed"):
        return None
    doc = row.get("p34") or {}
    if not doc.get("refused_on_data"):
        return None
    if model and str((doc.get("failures") or {}).get(model) or "") not in p34.MODEL_DATA_FAILURES:
        return None
    try:
        lifted = any(c in REFIT_LIFTED for c in hard_reasons(b, row, time.time(), facts(b))) \
            or _labelling_changed(b, row)
    except Exception:
        lifted = False
    return None if lifted else row


def _refit_idle(b: dict) -> str | None:
    from . import business_change, flags, menus
    if b.get("status") != "running":
        st = str(b.get("status") or "?")
        return REFIT_SAID["status"].format(status=REFIT_STATUS.get(st, st))
    if not flags.run_on(b):
        return REFIT_SAID["run_off"]
    if not menus.operating(b):
        return REFIT_SAID["setup"]
    try:
        ch = business_change.active(b["id"])
    except Exception:
        ch = None
    if ch:
        return REFIT_SAID["changing"].format(seq=ch.get("seq") or "?", status=ch.get("status") or "open")
    from . import orchestrator
    held = orchestrator.instrument_fit_hold(b)
    if held:
        return REFIT_SAID["instrument"].format(why=held)
    return None


def refit_held(model: str | None = None, *, dry_run: bool = False, by: str = REFIT_BY) -> list[dict]:
    from . import flags, menus, orchestrator, warmup
    out = []
    why = REFIT_WHY.format(model=f" ({model})" if model else "")
    for r in db.q("SELECT id FROM businesses WHERE status!='archived' ORDER BY created_at"):
        b = db.business(r["id"])
        row = held_on_data(b, model) if b else None
        if not row:
            continue
        fails = (row.get("p34") or {}).get("failures") or {}
        names = sorted(k for k, c in fails.items() if str(c) in p34.MODEL_DATA_FAILURES)
        rec = {"business_id": b["id"], "name": b.get("name") or "", "context_id": row["id"], "models": names}
        bd, flight = building(b["id"]), ahead(b)
        idle = _refit_idle(b)
        warm = ((warmup.record(b) or {}).get("state") == "no_scoring" and b.get("status") != "running"
                and not menus.operating(b))
        if asked_refresh(b, row) or bd or flight:
            ask = (b.get("meta") or {}).get("p34_context_refresh") or {}
            said = (WORDS["refresh_refused_building"].format(since=_utc((bd or {}).get("created_at")
                                                                        or (flight or {}).get("since")))
                    if bd or flight else f"a fresh build was asked at {_utc(ask.get('at'))} by {ask.get('by') or '?'}")
            rec.update(action="pending", said=said)
        elif warm:
            q = orchestrator.open_main_question(b["id"])
            why_not = (idle if b.get("status") != "needs_user"
                       else REFIT_SAID["run_off"] if not flags.run_on(b)
                       else None if q and q.get("title") == warmup.WORDS["no_scoring_title"]
                       else REFIT_SAID["other_question"])
            if why_not:
                rec.update(action="refused", said=REFIT_SAID["not_parked"].format(why=why_not))
            elif dry_run:
                rec.update(action="would_resume", said="")
            else:
                warmup._try_again(b, why)
                rec.update(action="resumed", said=REFIT_SAID["resumed"])
        elif dry_run:
            rec.update(action="would_defer" if idle else "would_ask",
                       said=REFIT_SAID["idle"].format(why=idle) if idle else "")
        else:
            try:
                res = refresh(b, why=why, by=by, defer=bool(idle))
            except Exception as e:
                res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            if res.get("ok"):
                rec.update(action="deferred" if idle else "asked",
                           said=REFIT_SAID["idle"].format(why=idle) + f"; {res.get('said')}" if idle
                           else res.get("said") or "")
            else:
                rec.update(action="refused", said=res.get("error") or "")
        rec["line"] = REFIT_LINES[rec["action"]].format(who=f"{b['id']} “{rec['name']}”", said=rec["said"],
                                                        cid=row["id"], models=", ".join(names) or "?")
        out.append(rec)
    return out


def drop_current(b: dict, *, why: str, by: str, robot: bool = False, now: float | None = None) -> dict:
    now = now or time.time()
    if robot:
        bd = building(b["id"])
        last = float((b.get("meta") or {}).get("p34_context_drop_robot_at") or 0)
        if bd:
            return {"ok": False, "error": WORDS["drop_refused_building"].format(since=_utc(bd["created_at"]))}
        if now - last < ROBOT_REFRESH_EVERY_S:
            return {"ok": False, "error": WORDS["drop_refused_rate"].format(at=_utc(last))}
        if ready(b["id"]):
            db.merge_meta(b["id"], p34_context_drop_robot_at=now)
    out = None
    for row in (ready(b["id"]), building(b["id"])):
        if row:
            out = drop(b, row, why, by=by)
    return out or {"ok": False, "error": WORDS["drop_none"]}



APP = "the app"


def open_suggestions(bid: str) -> list[dict]:
    """The business's open questions suggesting the member switch full fits off (category CATEGORY), oldest first."""
    return db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND category=? AND status='open' "
                "ORDER BY id", (bid, CATEGORY))


def _put_away(t: dict, why: str) -> bool:
    from . import codex_runner
    if not codex_runner.claim("UPDATE tasks SET status='dismissed', answer=?, answered_by=?, updated_at=? WHERE id=? "
                              "AND status='open'", (why, APP, time.time(), t["id"])):
        return False
    events.state(t["business_id"], "tasks")
    return True


def _quiet_until(b: dict) -> tuple[float, str] | None:
    meta = b.get("meta") or {}
    at, key = 0.0, ""
    kept = meta.get("p34_context_full_kept")
    if isinstance(kept, dict) and kept.get("at"):
        at, key = float(kept["at"]), "suggest_quiet"
    for t in db.q("SELECT answer, answered_by, updated_at FROM tasks WHERE business_id=? AND list='question' AND "
                  "category=? AND status='answered' AND updated_at>? ORDER BY updated_at DESC LIMIT 5",
                  (b["id"], CATEGORY, at)):
        if caller.is_member(t.get("answered_by")) and suggestion_choice(t.get("answer") or "") == "keep":
            at, key = float(t["updated_at"] or 0), "suggest_quiet"
            break
    ms = meta.get("p34_context_mode_set")
    if isinstance(ms, dict) and ms.get("mode") == "fresh" and caller.is_member(ms.get("by")) \
            and float(ms.get("at") or 0) > at:
        at, key = float(ms["at"]), "suggest_quiet_on"
    last = db.q1("SELECT updated_at FROM tasks WHERE business_id=? AND list='question' AND category=? AND "
                 "status IN ('dismissed','done') AND COALESCE(answered_by, ?)=? ORDER BY updated_at DESC LIMIT 1",
                 (b["id"], CATEGORY, caller.MEMBER, caller.MEMBER))
    if last and float(last["updated_at"] or 0) > at:
        at, key = float(last["updated_at"]), "suggest_quiet_away"
    return (at + SUGGEST_QUIET_S, key) if key else None


def mode_refusal(b: dict, value: Any = None) -> str:
    want = str(value or "").strip().lower() if value is not None else None
    want = "" if want == "auto" else want
    if mode(b) == "fresh" and want != "fresh":
        return WORDS["mode_member_only"] + WORDS["mode_member_suggest"].format(bid=b["id"])
    return WORDS["mode_member_only"] + WORDS["mode_member_tell"].format(mode=WORDS["mode"][mode(b)])


def suggest_state(b: dict, now: float | None = None) -> dict:
    now = now or time.time()
    if mode(b) != "fresh":
        return {"ok": False, "why": WORDS["suggest_off"].format(mode=WORDS["mode"][mode(b)]), "open": None}
    op = open_suggestions(b["id"])
    if op:
        return {"ok": False, "why": WORDS["suggest_open"].format(tid=op[0]["id"]), "open": op[0]["id"]}
    quiet = _quiet_until(b)
    if quiet and now < quiet[0]:
        return {"ok": False, "why": WORDS[quiet[1]].format(at=_utc(quiet[0] - SUGGEST_QUIET_S), next=_utc(quiet[0])),
                "open": None}
    return {"ok": True, "why": None, "open": None}


def _first_answers(b: dict) -> tuple[str, str]:
    return f"about {_span(full_first_answer_s(b))}", f"about {_span(reuse_first_answer_s(b))}"


def fast_words(b: dict) -> dict | None:
    try:
        from . import fit_burst
        valid = _validity(b, None)
        if valid is None or not fast(b):
            return None
        return {"full": f"about {_span(full_first_answer_s(b))}", "valid": _span(valid),
                "auto": WORDS_UI["full_fits"]["fast_auto_limited" if fit_burst.limited() else "fast_auto"]}
    except Exception:
        return None


def suggest_auto(b: dict, *, why: str, by: str, created_by: str, run_id: str | None = None,
                 now: float | None = None) -> dict:
    now = now or time.time()
    st = suggest_state(b, now)
    if not st["ok"]:
        return {"ok": False, "error": st["why"], "open": st["open"]}
    from . import menus
    full, reuse = _first_answers(b)
    body = WORDS["suggest_body" if menus.operating(b) else "suggest_body_setup"].format(
        who=by[:1].upper() + by[1:], why=(why or "").strip()[:600], full=full, reuse=reuse)
    fw = fast_words(b)
    if fw and menus.operating(b):
        body += WORDS["suggest_body_fast"].format(**fw)
    tid = db.insert("tasks", {"business_id": b["id"], "list": "question", "category": CATEGORY,
                              "title": WORDS["suggest_title"], "body": body,
                              "options": db.jdump([WORDS["suggest_auto"], WORDS["suggest_keep"]]),
                              "owner": "user", "status": "open", "created_by": created_by, "run_id": run_id,
                              "holds": "nothing", "ref": "",
                              "links": db.jdump([{"title": WORDS_UI["full_fits"]["label"],
                                                  "url": f"#/b/{b['id']}/menus"}]),
                              "created_at": now, "updated_at": now})
    first = (open_suggestions(b["id"]) or [{"id": tid}])[0]["id"]
    if first != tid:
        db.x("DELETE FROM tasks WHERE id=?", (tid,))
        return {"ok": False, "error": WORDS["suggest_open"].format(tid=first), "open": first}
    events.emit("system", f"{by} suggests switching “Always send full fits” off (Question #{tid}): {why[:300]}",
                business_id=b["id"])
    db.notify(b["id"], "info", f"“{b.get('name') or b['id']}”: {by} suggests switching P34's full fits off — "
                               f"Question #{tid}", task_id=tid)
    events.state(b["id"], "tasks")
    events.state(b["id"], "menus")
    return {"ok": True, "id": tid, "said": WORDS["suggest_asked"].format(tid=tid)}


_YES = ("yes", "yes please", "yeah", "yep", "sure", "ok", "okay", "go ahead", "do it", "please do")
_NO = ("no", "no thanks", "nope", "not now")
_AUTO_SAID = ("switch back", "switch back to auto", "switch back to cached fits", "switch to auto",
              "switch to cached fits", "go back to auto", "back to auto", "go auto", "use auto", "auto", "cached fits",
              "use cached fits", "switch full fits off", "switch off full fits", "turn full fits off",
              "turn off full fits", "switch them off", "turn them off")
_KEEP_SAID = ("keep", "keep them", "keep them on", "keep full fits on", "keep the full fits", "keep sending full fits",
              "leave them on", "leave full fits on", "stay with full fits")
_POLITE = re.compile(r"^(?:please )+|(?: (?:please|thanks|thank you))+$")


def _said(answer: Any) -> str:
    """An answer as plain words for suggestion_choice: casefolded, every run of punctuation or spacing one space."""
    return " ".join(re.sub(r"[\W_]+", " ", str(answer or "").casefold()).split())


_AUTO_WORDS = frozenset({_said(WORDS["suggest_auto"]), *_AUTO_SAID})
_KEEP_WORDS = frozenset({_said(WORDS["suggest_keep"]), *_KEEP_SAID})


def suggestion_choice(answer: str) -> str | None:
    if "?" in str(answer or ""):
        return None
    a = _POLITE.sub("", _said(answer)).strip()
    if a in _AUTO_WORDS or a in _YES:
        return "auto"
    if a in _KEEP_WORDS or a in _NO:
        return "keep"
    for lead, words, choice in ((_YES, _AUTO_WORDS, "auto"), (_NO, _KEEP_WORDS, "keep")):
        if any(a.startswith(f"{w} ") and _POLITE.sub("", a[len(w) + 1:]).strip() in words for w in lead):
            return choice
    return None


def _answer_hook(task: dict, answer: str) -> bool:
    if (task.get("category") or "") != CATEGORY or not task.get("business_id"):
        return False
    b = db.business(task["business_id"])
    if not b:
        return True
    who = task.get("answered_by") or caller.MEMBER
    Who = who[:1].upper() + who[1:]
    if not caller.is_member(who):
        events.emit("system", f"{who} answered Question #{task['id']}; only the member switches full fits off — "
                              "nothing changed", business_id=b["id"])
        return True
    choice = suggestion_choice(answer)
    now = time.time()
    row = db.q1("SELECT updated_at FROM tasks WHERE id=?", (task["id"],)) or {}
    answered_at = float(row.get("updated_at") or task.get("updated_at") or now)
    ms = (b.get("meta") or {}).get("p34_context_mode_set")
    set_at = float(ms.get("at") or 0) if isinstance(ms, dict) else 0.0
    if not choice:
        events.emit("system", WORDS["suggest_said_unclear"].format(who=Who, tid=task["id"],
                                                                   answer=" ".join(str(answer).split())[:120]),
                    business_id=b["id"])
        db.notify(b["id"], "info", WORDS["suggest_unclear_notice"].format(name=b.get("name") or b["id"],
                                                                          tid=task["id"]), task_id=task["id"])
        events.state(b["id"], "menus")
        return True
    if set_at > answered_at:
        said = WORDS["suggest_said_moot_later"].format(tid=task["id"], at=_utc(answered_at),
                                                       mode=WORDS["mode"][mode(b)], set_at=_utc(set_at))
    elif mode(b) != "fresh":
        said = WORDS["suggest_said_moot"].format(tid=task["id"], mode=WORDS["mode"][mode(b)])
    elif choice == "auto":
        set_mode(b, "auto", who=who)
        said = WORDS["suggest_said_auto"].format(who=Who, tid=task["id"])
    else:
        db.merge_meta(b["id"], p34_context_full_kept={"at": answered_at, "by": who, "task": task["id"]})
        said = WORDS["suggest_said_keep"].format(who=Who, tid=task["id"], next=_utc(answered_at + SUGGEST_QUIET_S))
    db.merge_meta(b["id"], p34_context_suggest_done={"task": task["id"], "choice": choice, "at": now})
    events.emit("system", said, business_id=b["id"])
    events.state(b["id"], "menus")
    return True


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)



def tick(now: float | None = None) -> None:
    """orchestrator.tick, every fit_poll_seconds: the context poll, the hourly sweep, the journals' reconciliation, the planner and the warm-up's tick (each business at most every PLAN_EVERY_S)."""
    now = now or time.time()
    try:
        poll_due(now)
    except Exception as e:
        events.emit("error", f"the P34 context poll failed: {e}")
    if _every("sweep", SWEEP_EVERY_S, now):
        try:
            sweep(now)
        except Exception as e:
            events.emit("error", f"the P34 context sweep failed: {e}")
    for b in db.businesses():
        if not _every(f"plan:{b['id']}", PLAN_EVERY_S, now):
            continue
        try:
            if p34.settings(b)["p34_api_mode"] not in (p34.API_V3, p34.API_AUTO):
                continue
            recover_fits(b, now)
            recover(b, now)
            plan(b, now)
            from . import warmup
            warmup.tick(b, now)
        except Exception as e:
            events.emit("error", f"the P34 context planner failed: {type(e).__name__}: {e}", business_id=b["id"])



def _row_view(b: dict, row: dict | None, now: float) -> dict | None:
    if not row:
        return None
    doc = row.get("p34") or {}
    models = doc.get("models") or {}
    out = {"id": row["id"], "status": row["status"], "status_label": WORDS["status"].get(row["status"], row["status"]),
           "origin": row.get("origin"), "built_at": row.get("created_at"), "built_label": _utc(row.get("created_at")),
           "ready_at": row.get("ready_at"), "history_menus": row.get("history_menus"),
           "uses": int(row.get("uses") or 0),
           "reason": row.get("reason"), "reason_label": rebuilt_words(row) or reason_label(row),
           "expires_at": expires_at(row), "expires_label": _utc(expires_at(row)),
           "models": {"ready": max(0, int(models.get("ready") or 0) - len(doc.get("instant") or [])),
                      "instant": len(doc.get("instant") or []),
                      "failed": int(models.get("failed") or 0) + int(models.get("skipped") or 0)
                      + int(models.get("stale") or 0),
                      "building": int(models.get("building") or 0) + int(models.get("pending") or 0)},
           "servable": doc.get("servable"), "error": row.get("error") or ""}
    if row["status"] == "ready":
        n, k = staleness(b, row), k_for(b, row)
        out.update(behind=n, growth=max(0, n - 1), k=k, refresh_at=refresh_at(k),
                   behind_label=f"{n} menu{'s' if n != 1 else ''} behind")
    if row["status"] == "building":
        out["eta_s"] = eta_s(b, row, now)
        out["grounding_done"] = grounding_done(row)
    out["rows"] = _card_rows(out)
    return out


def _card_rows(v: dict) -> list[dict]:
    """The card's lines of one context ({key, label, value, tip?, copy?}) — the words WORDS_UI's: the JS draws them."""
    R = WORDS_UI["rows"]
    mo = v["models"]
    models = WORDS_UI["models"].format(**mo) + (WORDS_UI["models_building"].format(**mo) if mo["building"] else "")
    if v["status"] == "building":
        eta = v.get("eta_s") or 0
        return [{"key": "building", "label": R["building"], "copy": v["id"], "value": WORDS_UI["building"].format(
                    id=v["id"], since=v["built_label"], eta=f", ready in about {_span(eta)}" if eta > 0 else "")
                 + (WORDS_UI["grounded"] if v.get("grounding_done") else "")},
                {"key": "models", "label": R["models"], "value": models, "tip": WORDS_UI["models_tip"]}]
    hist = {"key": "history", "label": R["history"],
            "value": WORDS_UI["history"].format(n=v["history_menus"]) if v.get("history_menus") is not None else "—"}
    late = v.get("unsettled") if isinstance(v.get("unsettled"), dict) else None
    if late and late.get("unsettled") and v.get("history_menus") is not None:
        hist["value"] = WORDS["history_split"].format(n=late.get("menus") or v["history_menus"], split=late["split"])
        hist["unsettled"] = {k: late.get(k) for k in ("unsettled", "until", "settles_at", "past", "learned", "tip")}
    out = [{"key": "id", "label": R["id"], "value": v["id"], "copy": v["id"]},
           {"key": "built", "label": R["built"], "value": v["built_label"] + (f" — {v['reason_label']}"
                                                                              if v.get("reason_label") else "")},
           hist, {"key": "uses", "label": R["uses"], "value": WORDS_UI["uses"].format(n=v["uses"])}]
    if v.get("behind_label"):
        out.append({"key": "behind", "label": R["behind"],
                    "value": WORDS_UI["behind"].format(label=v["behind_label"], r=v.get("refresh_at"))})
    out += [{"key": "expires", "label": R["expires"], "value": v["expires_label"]},
            {"key": "models", "label": R["models"], "value": models, "tip": WORDS_UI["models_tip"]}]
    return out


def _history_split(b: dict, row: dict | None) -> dict | None:
    return _split_of(b, row)[0]


def _split_of(b: dict, row: dict | None) -> tuple[dict | None, Any]:
    """(_history_split's mark, the time its build request's T = 0 stands for — fit_window.past's `at`: the request's own anchor, else its kept folder's, else the build's; None without a request)."""
    try:
        if not row:
            return None, None
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        sent = {k: meta[k] for k in ("dates", "request") if isinstance(meta.get(k), dict)}
        if row.get("fit_id") and ("dates" not in sent or "request" not in sent):
            r = db.q1("SELECT CASE WHEN json_valid(request) THEN json_extract(request, '$.sent') END s FROM fits "
                      "WHERE id=?", (row["fit_id"],))
            got = db.jload((r or {}).get("s"), None)
            got = got if isinstance(got, dict) else {}
            sent = {**{k: got[k] for k in ("dates", "request") if isinstance(got.get(k), dict)}, **sent}
        if not sent:
            return None, None
        from .fit_window import past, request_marks
        sent["history_menus"] = row.get("history_menus")
        kw = past(b, sent, at=row.get("created_at"))
        mk = request_marks(sent, **kw)
        return (mk if mk and mk.get("unsettled") else None), kw.get("at")
    except Exception:
        return None, None


def view(b: dict, now: float | None = None, *, agent: bool = False) -> dict:
    from . import menus
    now = now or time.time()
    shown = offered(b)
    md = mode(b)
    rd, bd = ready(b["id"]), building(b["id"])
    ctx, bld = _row_view(b, rd, now), _row_view(b, bd, now)
    late, anchor = _split_of(b, rd) if ctx else (None, None)
    if late:
        ctx["unsettled"] = late
        ctx["rows"] = _card_rows(ctx)
    blk = _late_block(b, anchor if anchor is not None else (ctx or {}).get("built_at"))
    if not menus.operating(b):
        rule = WORDS["next_rule_setup"]
    elif md == "fresh":
        rule = WORDS["next_rule_fresh"]
    elif md == "reuse":
        rule = WORDS["next_rule_reuse"]
    elif rd:
        rule = WORDS["next_rule"].format(r=ctx["refresh_at"], n=ctx["behind"])
    else:
        rule = WORDS["line_none"]
    m = menus.current(b["id"]) or menus.latest(b["id"])
    rec = ((m or {}).get("meta") or {}).get("context") if m else None
    decision = ({**rec, "menu": m["seq"], "label": decision_words(rec)} if isinstance(rec, dict) else None)
    if decision:
        decision["head"] = WORDS_UI["rows"]["decision"].format(seq=m["seq"])
    refresh_why = None
    flight = None if bd or not shown else ahead(b, now)
    down = shown and not uses_v3(b)
    if not shown:
        refresh_why = WORDS["refresh_refused_v3"]
    elif down:
        refresh_why = WORDS["unreachable"]
    elif md == "fresh":
        refresh_why = WORDS["refresh_refused_fresh"]
    elif bd:
        refresh_why = WORDS["refresh_refused_building"].format(since=_utc(bd["created_at"]))
    elif flight:
        refresh_why = WORDS["refresh_refused_building"].format(since=_utc(flight["since"]))
    mode_ok = shown and not down
    mode_why = None if mode_ok else WORDS["unreachable"] if down else WORDS["refresh_refused_v3"]
    if agent and shown:
        mode_ok, mode_why = False, mode_refusal(b)
    sug = suggest_state(b, now) if shown else {"ok": False, "why": WORDS["refresh_refused_v3"]}
    if shown and not agent and sug["ok"]:
        sug = {"ok": False, "why": WORDS["suggest_member"]}
    UF = WORDS_UI["full_fits"]
    full, reuse = _first_answers(b)
    fw = fast_words(b) if shown and menus.operating(b) else None
    warn = UF["fast"].format(**fw) if fw else None
    help_key = ("on" if md == "fresh" else "off_setup" if not menus.operating(b) else "off_reuse" if md == "reuse"
                else "off")
    return {"shown": shown, "title": WORDS["card_title"], "mode": md or "auto", "mode_label": WORDS["mode"][md],
            "modes": [{"value": v or "auto", "label": WORDS["mode"][v], "help": WORDS["mode_help"][v]} for v in MODES],
            "full_fits": {"on": md == "fresh", "label": UF["label"], "help": UF[help_key],
                          "warn": warn if md == "fresh" else None,
                          "confirm": (f"{warn} " if warn else "") + UF["confirm"].format(full=full, reuse=reuse),
                          "suggestion": sug.get("open"),
                          "suggested": UF["suggested"].format(tid=sug["open"]) if sug.get("open") else None},
            "context": ctx, "building": bld, "next_rule": rule, "decision": decision, "line": line(b, now),
            "actions": {"refresh": {"ok": refresh_why is None, "why": refresh_why},
                        "drop": {"ok": bool(rd or bd), "why": None if (rd or bd) else WORDS["drop_none"]},
                        "mode": {"ok": mode_ok, "why": mode_why},
                        "suggest_auto": {"ok": bool(sug["ok"]), "why": sug["why"]}},
            "churn": WORDS["churn"], "ui": WORDS_UI, **({"unsettled": blk} if (blk or {}).get("horizon") else {})}


def _late_block(b: dict, anchor: Any) -> dict | None:
    try:
        from . import unsettled as us
        return us.info(b, anchor)
    except Exception:
        return None


def _churn_counts(b: dict) -> bool:
    from . import menus
    return menus.operating(b) and mode(b) != "fresh"


def cache_warning(b: dict) -> str | None:
    try:
        if not offered(b) or not _churn_counts(b):
            return None
        row = current(b["id"])
        if not row:
            return None
        uses = int(row.get("uses") or 0)
        what = (f"P34 keeps context {row['id']} of this business (built {_utc(row.get('created_at'))}"
                + (f", reused {uses}×" if row["status"] == "ready" else ", being built") + ")")
        return f"{what}: {WORDS['churn']}."
    except Exception:
        return None


def _line_split(late: dict) -> str:
    if not late.get("tally"):
        return late["split"]
    from . import fit_window
    return fit_window.app_count(late["split"], fit_window.APP_TALLY_WORDS)


def line(b: dict, now: float | None = None) -> str:
    now = now or time.time()
    rd, bd = ready(b["id"]), building(b["id"])
    parts = []
    if rd:
        n = staleness(b, rd)
        built = _utc(rd["created_at"]) + (f" (its data as of {_utc(cut_at(rd))})" if rebuilt_words(rd) else "")
        late = _history_split(b, rd) if rd.get("history_menus") else None
        parts.append(WORDS["line_ready"].format(id=rd["id"], built=built,
                                                split=WORDS["line_split"].format(split=_line_split(late))
                                                if late else "",
                                                menus=(late or {}).get("menus") or rd.get("history_menus") or "?",
                                                uses=int(rd.get("uses") or 0),
                                                behind=f"{n} menu{'s' if n != 1 else ''} behind",
                                                exp=_utc(expires_at(rd))))
    if bd:
        eta = eta_s(b, bd, now)
        parts.append(WORDS["line_building"].format(id=bd["id"], since=_utc(bd["created_at"]),
                                                   eta=f", ready in about {_span(eta)}" if eta > 0 else ""))
    return "; ".join(parts) if parts else WORDS["line_none"]


def robot_view(b: dict, now: float | None = None) -> dict:
    now = now or time.time()
    v = view(b, now, agent=True)
    try:
        prev = decide(b, None, now=now, preview=True) if v["shown"] and uses_v3(b) else None
    except Exception:
        prev = None
    rule = (WORDS["churn"] + ". After a big backfill or relabelling: `hcb p34 context refresh --why …` right away, hours "
            "before a menu — never at `hcb menu ready`." if _churn_counts(b) else v["next_rule"])
    full = None
    if mode(b) == "fresh":
        f, r = _first_answers(b)
        full = WORDS["full_fits_robot"].format(full=f, reuse=r)
        fw = fast_words(b)
        if fw:
            full += WORDS["full_fits_robot_fast"].format(**fw)
    return {"line": v["line"], "mode": v["mode_label"], "context": v["context"], "building": v["building"],
            "next_rule": v["next_rule"], "decision": v["decision"],
            "next_fit": decision_words(prev) if prev else None, "rule": rule, "shown": v["shown"],
            "full_fits": full, "suggest": v["actions"]["suggest_auto"]}


def agents_line(b: dict) -> str | None:
    from . import menus
    try:
        if not offered(b):
            return None
        key = "agents_setup" if not menus.operating(b) else "agents_fresh" if mode(b) == "fresh" else "agents"
        return WORDS[key].format(line=line(b))
    except Exception:
        return None


def prompt_line(b: dict, m: dict | None = None) -> str | None:
    try:
        if not offered(b):
            return None
        rec = ((m or {}).get("meta") or {}).get("context")
        dec = rec if isinstance(rec, dict) and rec.get("action") else decide(b, m, preview=True)
        return WORDS["prompt" if _churn_counts(b) else "prompt_plain"].format(decision=decision_words(dec))
    except Exception:
        return None


HARD = ("description", "schema", "window", "policy", "blank", "risk", "horizon", "model", "rebuilt", "refresh",
        "mode_fresh")


def invalidations(b: dict, since: float) -> dict:
    """How often the business's kept context was dropped for a hard reason since `since` — the menus whose decision built a fresh context for it (menus.meta.context.code), by reason: {code: n}."""
    out: dict[str, int] = {}
    for r in db.q("SELECT json_extract(meta, '$.context.code') code FROM menus WHERE business_id=? AND "
                  "json_valid(meta) AND json_extract(meta, '$.context.action')='create' AND created_at>=?",
                  (b["id"], since)):
        if r["code"] in HARD:
            out[r["code"]] = out.get(r["code"], 0) + 1
    return out


CAUSES = {"description": "the description", "schema": "the columns", "window": "the fit data amount",
          "policy": "the outcome policy", "blank": "the methods left blank", "risk": "the risk settings",
          "horizon": "the write-off horizon", "model": "the model",
          "rebuilt": "a rebuilt history",
          "refresh": "a refresh asked for", "mode_fresh": "the member's “Always send full fits”"}


def invalidation_words(inv: dict) -> str:
    return ", ".join(f"{CAUSES.get(k, k)} ×{n}" for k, n in sorted(inv.items(), key=lambda kv: (-kv[1], kv[0])))


def churn_rule(b: dict) -> str | None:
    try:
        return f"P34 keeps a context of this business (its v3 context cache): {WORDS['churn']}." if offered(b) \
            and _churn_counts(b) else None
    except Exception:
        return None


def screen(b: dict) -> dict | None:
    if not db.q1("SELECT 1 FROM p34_contexts WHERE business_id=? LIMIT 1", (b["id"],)):
        return None
    from . import menus
    m = menus.current(b["id"]) or menus.latest(b["id"])
    rec = ((m or {}).get("meta") or {}).get("context") if m else None
    return {"line": line(b), "mode": WORDS["mode"][mode(b)], "decision": decision_words(rec) if rec else None}


def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    if b.get("status") == "archived":
        return out
    out += _review_suggestions(b, now, apply)
    full = full_first_answer_s(b)
    for row in rows(b["id"], ("building",)):
        age = now - float(row["created_at"] or now)
        if age > STUCK_FACTOR * full:
            done = False
            if apply:
                cur = poll_row(row, now)
                done = bool(cur and cur["status"] != "building")
            out.append({"check": "p34_context_stuck", "problem": f"P34 context {row['id']} has been building for "
                        f"{_span(age)}", "evidence": f"over {STUCK_FACTOR} × this business's full fit time "
                        f"({_span(full)}); P34 last said: {json.dumps(row.get('p34') or {}, default=str)[:200]}",
                        "fix": "asked P34 for its state" + (" — it ended" if done else ""),
                        "applied": done})
    for f in db.q("SELECT id, request, context_id FROM fits WHERE business_id=? AND api='v3' AND submitted_at>? AND "
                  "context_id IS NOT NULL", (b["id"], now - 2 * 86400)):
        req = db.jload(f.get("request"), {}) or {}
        ctx = req.get("context") if isinstance(req.get("context"), dict) else {}
        if ctx.get("role") != "reuse":
            continue
        row = get(f["context_id"])
        if not row:
            continue
        ff = ctx.get("facts") or {}
        bad = [k for k in ("desc_sig", "schema_sig", "policy", "model")
               if ff.get(k) is not None and row.get(k) and ff.get(k) != row.get(k)]
        if ff.get("window") is not None and p34.norm_window(ff.get("window")) != p34.norm_window(row.get("window")):
            bad.append("window")
        if p34.norm_blank(ff.get("blank")) != p34.norm_blank(row.get("blank")):
            bad.append("blank")
        if _risk(ff.get("risk")) != _risk(row.get("risk")):
            bad.append("risk")
        if int(ff.get("horizon") or 0) != int(row.get("horizon") or 0):
            bad.append("horizon")
        if not bad:
            continue
        fixed = False
        if apply and row["status"] == "ready":
            _set(row["id"], status="expired", error=f"reused despite: {', '.join(bad)}")
            fixed = True
        out.append({"check": "p34_context_reuse_invalid", "problem": f"fit {f['id']} reused P34 context {row['id']} "
                    "although what it was built from had changed", "evidence": f"changed: {', '.join(bad)}",
                    "fix": "the context is no longer reused (marked expired)" if fixed else
                    "mark the context expired", "applied": fixed})
    md = mode(b)
    if md in ("", "fresh") and uses_v3(b):
        from . import fit_burst, menus
        if (md == "" and fit_burst.limited()) or not menus.operating(b) or not fast(b):
            return out
        ms = db.q("SELECT seq, meta FROM menus WHERE business_id=? AND json_valid(meta) AND "
                  "json_extract(meta, '$.context.action') IS NOT NULL AND json_extract(meta, '$.warmup') IS NULL "
                  "ORDER BY seq DESC LIMIT ?", (b["id"], ALL_FULL_MENUS))
        acts = [((db.jload(m["meta"], {}) or {}).get("context") or {}).get("action") for m in ms]
        if len(acts) >= ALL_FULL_MENUS and all(a in ("create", "full") for a in acts):
            seqs = ", ".join(f"#{m['seq']}" for m in ms)
            if md == "fresh":
                fw = fast_words(b) or {"full": f"about {_span(full)}", "valid": "?"}
                out.append({"check": "p34_context_full_fits_fast", "problem": "the member's “Always send full fits” is "
                            "on although this market's menus are shorter than a full fit — its menus expire before "
                            "their fit can answer", "evidence": f"menus {seqs} sent (or could not send) a full fit; a "
                            f"full fit takes {fw['full']} to its first answer, a menu stays valid {fw['valid']}",
                            "fix": "none — reported: the member's switch (a robot may suggest Auto: `hcb p34 context "
                                   "suggest-auto --why …`)", "applied": False})
            else:
                out.append({"check": "p34_context_all_full", "problem": f"the last {ALL_FULL_MENUS} menus sent their "
                            "whole history to P34 although this market's menus are shorter than a full fit",
                            "evidence": f"menus {seqs} — no reuse; a context built ahead should have served them (the "
                            "planner's lead may be too short)",
                            "fix": "none — reported (the planner's timing, a longer menu validity, or a refresh "
                                   "hours before a menu)", "applied": False})
    return out


SUGGEST_REVIEW_S = 7 * 86400


def _review_suggestions(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    opened = open_suggestions(b["id"])
    md = mode(b)
    moot = opened if md != "fresh" else opened[1:]
    if moot:
        done = [t["id"] for t in moot if apply and _put_away(t, WORDS["suggest_moot"] if md != "fresh" else
                                                             WORDS["suggest_open"].format(tid=opened[0]["id"]))]
        out.append({"check": "p34_context_suggestion_moot",
                    "problem": (f"{len(moot)} open question{'s' if len(moot) != 1 else ''} suggest switching full fits "
                                "off " + ("although they are off already" if md != "fresh" else
                                          f"beside Question #{opened[0]['id']}, which asks the same")),
                    "evidence": ", ".join(f"#{t['id']}" for t in moot) + f"; the mode: {WORDS['mode'][md]}",
                    "fix": f"put away: {', '.join(f'#{i}' for i in done)}" if done else "put them away",
                    "applied": bool(done)})
    meta = b.get("meta") or {}
    ms = meta.get("p34_context_mode_set")
    set_at = float(ms.get("at") or 0) if isinstance(ms, dict) else 0.0
    done_task = (meta.get("p34_context_suggest_done") or {}).get("task") \
        if isinstance(meta.get("p34_context_suggest_done"), dict) else None
    if md == "fresh":
        for t in db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND category=? AND "
                      "status='answered' AND updated_at>? ORDER BY updated_at DESC LIMIT 1",
                      (b["id"], CATEGORY, now - SUGGEST_REVIEW_S)):
            if t["id"] == done_task or not caller.is_member(t.get("answered_by")) \
                    or suggestion_choice(t.get("answer") or "") != "auto" or float(t["updated_at"] or 0) <= set_at:
                continue
            fixed = False
            if apply:
                set_mode(b, "auto", who=caller.MEMBER)
                db.merge_meta(b["id"], p34_context_suggest_done={"task": t["id"], "choice": "auto", "at": now,
                                                                 "by": "the state review"})
                events.emit("system", WORDS["suggest_said_auto"].format(who="The member", tid=t["id"]),
                            business_id=b["id"])
                fixed = True
            out.append({"check": "p34_context_switch_unapplied",
                        "problem": f"the member answered Question #{t['id']} “{WORDS['suggest_auto']}” but full fits "
                                   "are still on", "evidence": f"answered {_utc(t['updated_at'])}; the mode was last "
                                                               f"set {_utc(set_at) if set_at else 'never'}",
                        "fix": "the mode set to Auto, as the member answered" if fixed else "set the mode to Auto",
                        "applied": fixed})
    return out



router = APIRouter()


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _why(body: Any) -> str:
    why = body.get("why") if isinstance(body, dict) else None
    if why is not None and not isinstance(why, str):
        raise HTTPException(422, {"errors": ["why: text"]})
    return (why or "").strip()[:400]


@router.get("/api/businesses/{bid}/p34-context")
def get_card(bid: str, request: Request):
    return view(_biz(bid), agent=caller.of(request)["agent"])


@router.post("/api/businesses/{bid}/p34-context/refresh")
def post_refresh(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    out = refresh(b, why=_why(body), by=caller.label(request))
    if not out.get("ok"):
        raise HTTPException(409, out["error"])
    return {**out, **view(db.business(bid) or b, agent=caller.of(request)["agent"])}


@router.post("/api/businesses/{bid}/p34-context/drop")
def post_drop(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    who = caller.label(request)
    out = drop_current(b, why=_why(body) or f"{who}'s Drop", by=who)
    if not out.get("ok"):
        raise HTTPException(409, out["error"])
    return {**out, **view(db.business(bid) or b, agent=caller.of(request)["agent"])}


@router.api_route("/api/businesses/{bid}/p34-context/mode", methods=["POST", "PUT"])
def post_mode(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    value = body.get("mode") if isinstance(body, dict) else None
    if not uses_v3(b):
        raise HTTPException(409, WORDS["unreachable"] if offered(b) else WORDS["refresh_refused_v3"])
    if caller.of(request)["agent"]:
        raise HTTPException(403, mode_refusal(b, value if isinstance(value, str) else ""))
    try:
        out = set_mode(b, value if isinstance(value, str) else "", who=caller.label(request))
    except ValueError as e:
        raise HTTPException(422, {"errors": [str(e)]}) from None
    v = out["mode"]
    return {**out, "said": WORDS_UI["mode_said"].format(label=WORDS["mode"][v], help=WORDS["mode_help"][v]),
            **view(db.business(bid) or b)}


@router.post("/api/businesses/{bid}/p34-context/suggest-auto")
def post_suggest_auto(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    if not offered(b):
        raise HTTPException(409, WORDS["refresh_refused_v3"])
    c = caller.of(request)
    if not c["agent"]:
        raise HTTPException(409, WORDS["suggest_member"])
    why = _why(body)
    if len(why) < 10:
        raise HTTPException(422, {"errors": [WORDS["suggest_why"]]})
    out = suggest_auto(b, why=why, by=c["label"], created_by=c["label"])
    if not out.get("ok"):
        raise HTTPException(409, out["error"])
    return {**out, **view(db.business(bid) or b, agent=True)}
