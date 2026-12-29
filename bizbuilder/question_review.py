from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import re
import threading
import time
import traceback
from typing import Any

from . import db, events

SOURCE = "question_review"
WHO = "the question review"
ENV = "HCB_QUESTION_REVIEW"
SETTING = "question_review_daily"
LAST_KEY = "question_review_last_at"
META = "question_review"
EFFORT = "max"
DAY_S = 86400
QUIET_MAX_S = 3 * 86400
RETRY_S = 3600
HISTORY_S = 14 * 86400
CONCURRENCY = 3
DECIDE_MAX = 25
QUESTIONS_SHOWN = 40
BODY_MAX = 1500
DOSSIER_MAX = 60_000
SNAPSHOT_MAX = 20_000
MAX_OUTPUT_TOKENS = 32_000
TIMEOUT_S = 600
FENCE = "hcb-question-review"
WHYS = ("overtaken", "moot", "duplicate", "mistaken")
CLOSABLE_BY = ("agent", "reconcile", "supervisor")
RESUMABLE_BY = ("agent", "reconcile")
PLAIN_CATEGORIES = ("", "robot_stuck")
ROBOT_CATEGORIES = ("outcomes",)
HISTORY_KINDS = ("supervisor", "system", "user", "message", "error")
SYNC = False

WORDS = {
    "why": {"overtaken": "overtaken by what happened since", "moot": "it no longer applies",
            "duplicate": "a duplicate", "mistaken": "asked by mistake"},
    "answer": "{reason} ({why})",
    "closed": "Put away question #{id} “{title}”",
    "resumed": "Put away question #{id} “{title}” — the business waited on it: {went}",
    "now_waits": "Put away question #{id} “{title}” — the business now waits on question #{next}",
    "kept": "Kept question #{id} “{title}”",
    "refused": "Proposed to put away question #{id} “{title}” — not done: {rule}",
    "undecided": "the model did not decide it — kept",
    "event": "question review: put away question #{id} “{title}” ({why}) — {reason}",
    "notify": "“{name}”: the question review put away {n} question{s} that no longer appl{y}: {items}",
    "note": ("The app's question review put away your open question{s} {items}. Do not ask {it} again unless something "
             "new needs the member's decision."),
    "steer": ("The app's question review put away your question{s} {items}. Go on without {its} answer; ask the "
              "member again only if something new needs their decision."),
    "skip_none": "no open question it may put away",
    "skip_rules": "{n} open question{s}, each the member's or the app's own",
    "skip_quiet": "nothing happened since its last question review {ago}",
    "skip_not_started": "not started — nothing to review",
    "skip_cap": "this business reached its daily robot spend limit",
    "not_reviewed": "not reviewed: {why}",
    "no_block": "the model's answer had no ```hcb-question-review``` block",
    "bad_json": "the model's review block is not valid JSON: {err}",
    "bad_shape": "the model's review block has no list of questions",
    "off": "switched off for this app (HCB_QUESTION_REVIEW=off)",
    "busy": "another question review is still running",
    "reopen": "Reopen",
    "reopen_tip": "Open this question again — the question review never puts it away again",
    "reopened": "Question #{id} opened again — the question review leaves it to you from now on.",
    "not_put_away": "Question #{id} is not put away by the question review any more (it is {status} now) — nothing to "
                    "reopen",
    "answered_label": "Put away by the question review",
    "answer_head": "Why:",
}

RULES = {
    "not_open": "it is no longer an open question of this business",
    "reopened": "you opened it again after the question review put it away — it stays until you answer or dismiss it",
    "by": "{who} asked it — the review puts away only the robot's, the supervisor's and the state review's questions",
    "ref": "it belongs to {what}: its own flow puts it away when that ends",
    "registration": "the agent that opens an account on a website for you asked it, or answers it when the account is open",
    "credential": "a credential request: it is met when the entry is saved (Passwords & Keys)",
    "category": "the app's own {cat} question: its flow checks it again by itself",
    "trade": "it holds up {what}: the decision is yours (your money)",
    "waited_supervisor": ("the business waits on it and the supervisor asked it: how the robot goes on (Retry, "
                          "Simplify, Rework, Pause) is your call"),
    "parked_supervisor": ("the business waits for you and the supervisor asked it: how the robot goes on (Retry, "
                          "Simplify, Rework, Pause) is your call — once question #{waited} goes, the business waits on "
                          "this one"),
    "waited_member": "the business waits on it and only you may answer it ({why})",
    "waited_blocked": "the business waits on it and the robot cannot go on now ({why}): it stays until it can",
}
BY_WORDS = {"agent": "the robot", "supervisor": "the app's supervisor", "reconcile": "the state review",
            "member": "you", "user": "you"}

_lock = threading.Lock()



def enabled() -> bool:
    return os.environ.get(ENV, "on").strip().lower() not in ("off", "0", "no", "false")


def daily_on() -> bool:
    v = db.get_setting(SETTING, True)
    return v not in (False, 0, "0", "off", "false", "False")


def _offpeak_wait(now: float) -> bool:
    from . import llm, offpeak, robot_models
    try:
        if not offpeak.enabled() or not llm.is_peak(now):
            return False
        model = robot_models.small_model()
        e = robot_models.entry(model)
        peak = e.get("peak") if e else robot_models.BUILTIN.get(model, {}).get("peak")
        return peak == "deepseek"
    except Exception:
        return False


def due(now: float | None = None) -> bool:
    """The daily pass is due: switched on, robots enabled, its last start a day ago, outside DeepSeek's peak."""
    from . import safety
    now = time.time() if now is None else now
    if not enabled() or not daily_on() or not safety.setting("robots_enabled"):
        return False
    if now - float(db.get_setting(LAST_KEY, 0) or 0) < DAY_S:
        return False
    return not _offpeak_wait(now)


def section(trigger: str, on: bool) -> dict:
    """The report's `questions` part as a run starts (reconcile.run): off, or running."""
    s = {"status": "running" if on else "off", "reason": "", "trigger": trigger, "model": "", "effort": "",
         "calls": 0, "cost_usd": 0.0, "total": 0, "done": 0, "reviewed": 0, "closed": 0, "kept": 0, "rejected": 0,
         "started_at": None, "finished_at": None,
         "words": {k: WORDS[k] for k in ("reopen", "reopen_tip", "reopened")}}
    if not on and not enabled():
        s["reason"] = WORDS["off"]
    return s


def reserve() -> bool:
    """Take the one question review slot (False: another one runs) — release() gives it back."""
    return _lock.acquire(blocking=False)


def release() -> None:
    try:
        _lock.release()
    except RuntimeError:
        pass


def busy() -> bool:
    """Another question review holds the slot (the button's): the daily one is not started beside it."""
    return _lock.locked()



def _meta(b: dict) -> dict:
    m = (b.get("meta") or {}).get(META)
    return m if isinstance(m, dict) else {}


def reopened_ids(b: dict) -> set[int]:
    out = set()
    for k in (_meta(b).get("reopened") or {}):
        try:
            out.add(int(k))
        except (TypeError, ValueError):
            pass
    return out


def robots_may_run(b: dict) -> tuple[bool, str]:
    from . import flags, resources, safety
    ok, why = safety.allow("run", b)
    if ok and (resources.paused() or b.get("status") == "resources"):
        ok, why = False, "machine resources are exhausted"
    if ok and not flags.run_on(b):
        ok, why = False, "RUN is off"
    return ok, why


HELD = ("resources", "budget")


def parked(b: dict) -> bool:
    """The business waits on the member: needs_user, or held by an install-wide pause that found it at needs_user (the pause gives needs_user back when it ends — its question must still be there)."""
    st = b.get("status")
    if st == "needs_user":
        return True
    return st in HELD and (b.get("meta") or {}).get(f"status_before_{st}") == "needs_user"


def facts(b: dict, rows: list[dict]) -> dict:
    """What the rules read once per business: what each open question holds up (orchestrator.question_waits), the question the business waits on, the questions the member opened again."""
    from . import orchestrator
    try:
        waits = orchestrator.question_waits(b, rows)
    except Exception:
        waits = {}
    w = orchestrator.waited_question(b["id"]) if parked(b) else None
    return {"waits": waits, "waited": w["id"] if w else None, "waited_by": (w.get("created_by") or "") if w else None,
            "reopened": reopened_ids(b)}


def refusal(b: dict, t: dict, fx: dict) -> str | None:
    """Why the review may not put question `t` of business `b` away (RULES' words), None when it may."""
    if t.get("list") != "question" or t.get("status") != "open" or t.get("business_id") != b["id"]:
        return RULES["not_open"]
    if int(t["id"]) in fx.get("reopened", set()):
        return RULES["reopened"]
    by = t.get("created_by") or ""
    if by not in CLOSABLE_BY:
        return RULES["by"].format(who=BY_WORDS.get(by, by or "someone"))
    from . import registration
    if registration.members(t):
        return RULES["registration"]
    ref = str(t.get("ref") or "")
    if ref:
        kind = ref.split(":", 1)[0]
        what = {"menu": "its menu", "portfolio": f"portfolio #{ref.split(':', 1)[-1]}"}.get(kind, f"its {kind}")
        return RULES["ref"].format(what=what)
    cat = t.get("category") or ""
    if t.get("vault_name") or cat == "vault":
        return RULES["credential"]
    if cat not in PLAIN_CATEGORIES and not (cat in ROBOT_CATEGORIES and by == "agent"):
        return RULES["category"].format(cat=cat)
    w = (fx.get("waits") or {}).get(t["id"]) or {}
    if w.get("wait") in ("portfolio", "menu"):
        return RULES["trade"].format(what=w.get("what") or ("a portfolio" if w.get("wait") == "portfolio"
                                                             else "its menu's trade"))
    if by == "supervisor" and fx.get("waited") and fx.get("waited_by") in RESUMABLE_BY:
        return RULES["parked_supervisor"].format(waited=fx["waited"])
    if fx.get("waited") == t["id"]:
        if by not in RESUMABLE_BY:
            return RULES["waited_supervisor"]
        from . import watch
        rule = watch.answer_rule(t)
        if rule["who"] == "member":
            return RULES["waited_member"].format(why=rule["trigger"] or rule["why"])
        ok, why = robots_may_run(b)
        if not ok:
            return RULES["waited_blocked"].format(why=why)
    return None


def open_questions(bid: str) -> list[dict]:
    return db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' ORDER BY id", (bid,))



def fingerprint(b: dict, rows: list[dict]) -> str:
    """What the review read, as a short hash: the business's status, stage and line, its open questions, its tasks' newest change, its history's newest entry, its newest run, fit and portfolio."""
    bid = b["id"]
    one = lambda sql: db.q1(sql, (bid,)) or {}
    parts = [b.get("status"), b.get("stage"), b.get("status_reason") or "", bool(b.get("started")),
             sorted((int(r["id"]), round(float(r["updated_at"] or 0), 3)) for r in rows),
             one("SELECT MAX(updated_at) m FROM tasks WHERE business_id=?").get("m"),
             one("SELECT MAX(id) m FROM events WHERE business_id=? AND kind IN ('supervisor','system','user','message',"
                 "'error')").get("m"),
             one("SELECT id, status, ended_at FROM runs WHERE business_id=? ORDER BY created_at DESC LIMIT 1"),
             one("SELECT id, status, updated_at FROM fits WHERE business_id=? ORDER BY submitted_at DESC LIMIT 1"),
             one("SELECT id, status, updated_at FROM trades WHERE business_id=? ORDER BY id DESC LIMIT 1")]
    return hashlib.sha1(json.dumps(parts, default=str, sort_keys=True).encode()).hexdigest()[:20]


def _deadline_passed(rows: list[dict], since: float, now: float) -> bool:
    from . import orchestrator
    for t in rows:
        for text in (t.get("title"), (t.get("body") or "")[:BODY_MAX]):
            at = orchestrator.item_deadline(text, t.get("created_at"))
            if at and since < at <= now:
                return True
    return False


def quiet(b: dict, rows: list[dict], now: float) -> float | None:
    """When the business's last question review was, when nothing happened since (its fingerprint is the same, it is under QUIET_MAX_S old, no deadline a question names passed since) — None: review it."""
    m = _meta(b)
    at = float(m.get("at") or 0)
    if not at or now - at >= QUIET_MAX_S or m.get("fp") != fingerprint(b, rows):
        return None
    return None if _deadline_passed(rows, at, now) else at



def _utc(ts: Any) -> str:
    try:
        return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OverflowError, OSError):
        return "an unknown time"


def _ago(ts: Any, now: float | None = None) -> str:
    try:
        s = max(0.0, (now or time.time()) - float(ts))
    except (TypeError, ValueError):
        return "at an unknown time"
    if s < 5400:
        return f"{int(s // 60)} min ago"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h ago"
    return f"{s / 86400:.1f} days ago"


def _clip(text: Any, most: int) -> str:
    t = " ".join(str(text or "").split()) if most <= 400 else str(text or "").strip()
    return t if len(t) <= most else t[:most - 1].rstrip() + "…"


def _quote(text: str) -> str:
    return "\n".join("> " + ln for ln in (text or "").splitlines()) or "> (empty)"


def dossier_md(b: dict, rows: list[dict], fx: dict, rules: dict[int, str | None], decide_ids: list[int]) -> str:
    from . import flags, prompts, reconcile, vault
    now = time.time()
    bid = b["id"]
    p: list[str] = [f"# The open questions of “{b['name']}” — the app's facts at {_utc(now)}\n\n"]
    p.append("## 1. The business\n")
    p.append(f"Market {b.get('market_id')} · stage {prompts.STAGE_TITLES.get(b['stage'], b['stage'])} · status "
             f"{reconcile.STATUS_WORDS.get(b['status'], b['status'])}"
             + (f" — “{_clip(b.get('status_reason'), 300)}”" if b.get("status_reason") else "")
             + f" · {'started' if b.get('started') else 'never started'} · RUN {'on' if flags.run_on(b) else 'off'}"
             + f" · autopilot {'on' if b.get('autopilot') else 'off'}\n")
    desc = str(b.get("description") or "").strip()
    if desc:
        p.append("\nThe business description (its start):\n\n" + _quote(desc[:1500]) + "\n")
    order = {qid: i for i, qid in enumerate(decide_ids)}
    shown = sorted(rows, key=lambda t: (t["id"] not in order, order.get(t["id"], 0), t["id"]))[:QUESTIONS_SHOWN]
    shown.sort(key=lambda t: t["id"])
    run_ids = [t["run_id"] for t in shown if t.get("run_id")]
    runs = {r["id"]: r for r in db.q(f"SELECT id, title, kind, status, signal, ended_at FROM runs WHERE id IN "
                                     f"({','.join('?' * len(run_ids))})", run_ids)} if run_ids else {}
    p.append(f"\n## 2. The open questions ({len(rows)}; {len(decide_ids)} to decide now)\n")
    for t in shown:
        rule = rules.get(t["id"])
        w = (fx.get("waits") or {}).get(t["id"]) or {}
        r = runs.get(t.get("run_id")) if t.get("run_id") else None
        p.append(f"\n### Question #{t['id']} — "
                 + ("DECIDE: may be put away" if t["id"] in order else
                    f"context only — {'not decided today' if not rule else 'may not be put away: ' + rule}") + "\n")
        p.append(f"- Asked {_utc(t['created_at'])} ({_ago(t['created_at'], now)}) by "
                 f"{BY_WORDS.get(t.get('created_by') or '', t.get('created_by') or 'someone')}"
                 + (f", in the run “{r['title']}” ({r['kind']}, {r['status']}"
                    + (f", ended {r['signal']}" if r.get("signal") else "")
                    + (f" {_ago(r['ended_at'], now)}" if r.get("ended_at") else "") + ")" if r else "")
                 + f" · category {t.get('category') or 'plain'}\n")
        opts = [o for o in (db.jload(t.get("options"), []) or []) if isinstance(o, str)]
        if opts:
            p.append("- Options: " + " | ".join(_clip(o, 160) for o in opts[:8]) + "\n")
        if w.get("wait_label"):
            p.append(f"- What it holds up, as its card says: {w['wait_label']}\n")
        if fx.get("waited") == t["id"]:
            kept = RULES["parked_supervisor"].format(waited=t["id"])
            sup = [q["id"] for q in rows if q["id"] != t["id"] and rules.get(q["id"]) == kept]
            p.append("- The business waits on it (“needs you”)"
                     + ("" if rule else
                        f": putting it away leaves the business waiting on the supervisor's question #{sup[-1]}" if sup
                        else ": putting it away resumes the robot with your reason") + "\n")
        p.append(f"- Title: {_clip(t['title'], 400)}\n")
        if (t.get("body") or "").strip():
            p.append("- Text:\n" + _quote(_clip(t["body"], BODY_MAX)) + "\n")
    if len(rows) > len(shown):
        p.append(f"\n({len(rows) - len(shown)} more open questions not shown — none to decide now.)\n")
    closed = db.q("SELECT id, title, status, answer, answered_by, updated_at FROM tasks WHERE business_id=? AND "
                  "list='question' AND status IN ('answered','dismissed','done') AND updated_at>=? ORDER BY "
                  "updated_at DESC LIMIT 20", (bid, now - HISTORY_S))
    p.append("\n## 3. Questions answered or put away in the last 14 days (newest first)\n")
    for t in closed:
        who = t.get("answered_by") or "the member"
        verb = "answered" if t["status"] == "answered" else "put away"
        p.append(f"- #{t['id']} “{_clip(t['title'], 200)}” — {verb} {_ago(t['updated_at'], now)} by {who}"
                 + (f": “{_clip(t['answer'], 300)}”" if (t.get("answer") or "").strip() else "") + "\n")
    if not closed:
        p.append("- none\n")
    ck = db.q("SELECT id, title, category, created_by, created_at FROM tasks WHERE business_id=? AND list='checklist' "
              "AND status='open' ORDER BY id DESC LIMIT 20", (bid,))
    p.append("\n## 4. The member's open checklist (newest first)\n")
    for t in ck:
        p.append(f"- #{t['id']} “{_clip(t['title'], 200)}” ({t.get('category') or 'plain'}, by "
                 f"{BY_WORDS.get(t.get('created_by') or '', t.get('created_by') or 'someone')}, "
                 f"{_ago(t['created_at'], now)})\n")
    if not ck:
        p.append("- none\n")
    p.append("\n## 5. The robot's runs (newest first)\n")
    rr = db.q("SELECT id, kind, title, status, signal, signal_reason, summary, error, created_at, ended_at FROM runs "
              "WHERE business_id=? AND kind IN ('main','subtask','publish') ORDER BY created_at DESC LIMIT 8", (bid,))
    for r in rr:
        p.append(f"- {_utc(r['created_at'])} “{_clip(r['title'], 120)}” ({r['kind']}) — {r['status']}"
                 + (f", ended {r['signal']}" + (f": {_clip(r['signal_reason'], 200)}" if r.get("signal_reason") else "")
                    if r.get("signal") else "")
                 + (f" · {_clip(r['summary'], 400)}" if (r.get("summary") or "").strip() else "")
                 + (f" · error: {_clip(r['error'], 200)}" if (r.get("error") or "").strip() else "") + "\n")
    if not rr:
        p.append("- none\n")
    p.append("\n## 6. What happened (the business's history, newest first)\n")
    evs = db.q(f"SELECT kind, text, ts FROM events WHERE business_id=? AND kind IN ({','.join('?' * len(HISTORY_KINDS))})"
               " ORDER BY id DESC LIMIT 40", (bid, *HISTORY_KINDS))
    for e in evs:
        p.append(f"- {_utc(e['ts'])} [{e['kind']}] {_clip(e['text'], 300)}\n")
    if not evs:
        p.append("- nothing recorded\n")
    try:
        snap = json.dumps(reconcile.snapshot(b, []), default=str)
    except Exception as e:
        snap = json.dumps({"unavailable": f"{type(e).__name__}: {str(e)[:200]}"})
    if len(snap) > SNAPSHOT_MAX:
        snap = snap[:SNAPSHOT_MAX] + " …(cut)"
    p.append("\n## 7. The state the app records (the state review's snapshot: the facts beside what the member reads)\n"
             "```json\n" + snap + "\n```\n")
    text = "".join(p)
    if len(text) > DOSSIER_MAX:
        text = text[:DOSSIER_MAX] + "\n…(the dossier was cut here)\n"
    return vault.redact(text)



INSTRUCTIONS = """You review the OPEN QUESTIONS of ONE business in HyperC Business Builder, an app where AI robots run \
a business on a market for a member (a person). The business moves through the stages Define → Discover → Collect \
data → First menu → P34 fit → Execute → Operate. Its robot (`hcb ask`), the app's supervisor and the app's state review \
ask the member questions in the Tasks list. Nothing ever reads those questions again, so many stay open after they \
stopped mattering, and the member wades through them. Your job: find the questions that are IRRELEVANT now or were \
ASKED BY MISTAKE, so the app puts them away — and keep every other one.

Close a question (decision "close") only for one of these reasons ("why"):
- "overtaken": what it asks was decided, done or answered since — by the member's answer to another question, the \
member's instruction or setting, or the robot's or the app's later work — and the dossier shows it.
- "moot": what it is about no longer exists or no longer applies — a stage the business left, a menu, portfolio, \
source, plan or approach that ended or was given up, a deadline that passed with nothing left to decide.
- "duplicate": another OPEN question asks the same thing; keep the one that says it best (usually the newest) and \
name it in "duplicate_of" — it stays open.
- "mistaken": it rests on something the dossier's facts contradict — it asks for what already exists or was already \
given, it misreads the business's own state, numbers or rules — or it asks nothing the member must decide (a status \
report or an FYI phrased as a question).

Keep a question (decision "keep") when it still needs the member — a decision, money, a credential, an account, \
access, a choice between ways to go on — or when the facts do not clearly settle it. When in doubt, keep. Never close \
a question because it is old, because nobody answered it, because its answer seems obvious, or because you would \
answer it differently: answering is the member's.

Rules:
- Decide exactly the questions marked "DECIDE". The others are shown for context only; a question to decide may \
duplicate one of them (then name it in duplicate_of).
- "evidence" quotes the dossier's facts with their times — the event, run, answer, checklist item or state field that \
makes the question irrelevant or mistaken. Without such a fact, keep.
- "reason" is one short plain-English sentence the member reads on the put-away question: what changed or what was \
wrong. For a kept question, say what it still needs.
- A question the business waits on ("needs you") is put away together with a resume of the robot: close it only when \
the robot can clearly go on without the member's answer.

Write at most 200 words of Markdown, then end with exactly one fenced block:

```hcb-question-review
{"questions": [{"id": 123, "decision": "close | keep", "why": "overtaken | moot | duplicate | mistaken",
                "duplicate_of": null, "reason": "one sentence for the member", "evidence": "the dossier's facts"}],
 "summary": "one or two sentences"}
```"""


def _ask_model(b: dict, dossier: str, *, member: bool) -> dict:
    """One llm.responses call on the maximum effort: {model, effort, text, usage}."""
    from . import llm, robot_models
    from .websearch import _parse_ds
    model = robot_models.small_model()
    effort = robot_models.effort_for(model, EFFORT)
    body: dict[str, Any] = {"model": model, "instructions": INSTRUCTIONS, "input": dossier,
                            "max_output_tokens": MAX_OUTPUT_TOKENS}
    if effort:
        body["reasoning"] = {"effort": effort}
    data = llm.responses(body, source=SOURCE, business_id=b["id"], timeout=TIMEOUT_S, member=True if member else None)
    _q, _o, text = _parse_ds(data)
    u = data.get("usage") or {}
    return {"model": model, "effort": effort or "", "text": text or "",
            "usage": {"in": int(u.get("input_tokens") or 0), "out": int(u.get("output_tokens") or 0),
                      "cached": int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)}}


_BLOCK = re.compile(r"```\s*" + re.escape(FENCE) + r"\s*\n(.*?)\n\s*```", re.S)


def _int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    try:
        return int(str(v).strip().lstrip("#"))
    except (TypeError, ValueError):
        return None


def decide(text: str, decide_ids: list[int], open_ids: set[int]) -> tuple[list[dict] | None, str, str]:
    """(the decisions, the model's summary, why not reviewed)."""
    mm = _BLOCK.findall(text or "")
    if not mm:
        return None, "", WORDS["no_block"]
    try:
        ans = json.loads(mm[-1])
    except ValueError as e:
        return None, "", WORDS["bad_json"].format(err=str(e)[:200])
    if not isinstance(ans, dict) or not isinstance(ans.get("questions"), list):
        return None, "", WORDS["bad_shape"]
    want = set(decide_ids)
    got: dict[int, dict] = {}
    for x in ans["questions"]:
        qid = _int(x.get("id")) if isinstance(x, dict) else None
        if qid is None or qid not in want or qid in got:
            continue
        d = str(x.get("decision") or "").strip().lower()
        why = str(x.get("why") or "").strip().lower()
        item = {"id": qid, "decision": "close" if d == "close" else "keep", "why": why if why in WHYS else "",
                "reason": _clip(x.get("reason"), 300), "evidence": _clip(x.get("evidence"), 600),
                "duplicate_of": _int(x.get("duplicate_of")), "refused": ""}
        if d not in ("close", "keep"):
            item["refused"] = f"the model's decision {str(x.get('decision'))[:40]!r} is neither close nor keep"
        elif d == "close":
            if why not in WHYS:
                item["refused"] = f"no reason the review knows ({', '.join(WHYS)})"
            elif len(item["reason"]) < 10:
                item["refused"] = "no sentence for you on why"
            elif len(item["evidence"]) < 10:
                item["refused"] = "no fact of the business's own that shows it"
            elif why == "duplicate" and (item["duplicate_of"] not in open_ids or item["duplicate_of"] == qid):
                item["refused"] = "it names no other open question it duplicates"
        got[qid] = item
    closing = {q for q, i in got.items() if i["decision"] == "close" and not i["refused"]}
    for i in got.values():
        if i["decision"] == "close" and not i["refused"] and i["why"] == "duplicate" and i["duplicate_of"] in closing:
            i["refused"] = f"question #{i['duplicate_of']} it duplicates would be put away too — one of them stays"
    out = [got.get(q) or {"id": q, "decision": "keep", "why": "", "reason": "", "evidence": "", "duplicate_of": None,
                          "refused": "", "undecided": True} for q in decide_ids]
    return out, _clip(ans.get("summary"), 600), ""



def _close(b: dict, item: dict, seen: dict) -> str | None:
    """Put the question away when it is still as the model read it and still allowed; None when done, else why not."""
    t = db.q1("SELECT * FROM tasks WHERE id=?", (item["id"],))
    if not t or t["status"] != "open" or float(t["updated_at"] or 0) != float(seen.get("updated_at") or 0):
        return "it changed while the review read it (answered, put away or edited meanwhile)"
    nb = db.business(b["id"]) or b
    rows = open_questions(b["id"])
    fx = facts(nb, rows)
    rule = refusal(nb, t, fx)
    if rule:
        return rule
    from . import codex_runner
    answer = WORDS["answer"].format(reason=item["reason"].rstrip("."), why=WORDS["why"][item["why"]])
    if not codex_runner.claim("UPDATE tasks SET status='dismissed', answer=?, answered_by=?, updated_at=? WHERE id=? "
                              "AND status='open' AND updated_at=?",
                              (answer, WHO, time.time(), t["id"], t["updated_at"])):
        return "it changed while the review read it (answered, put away or edited meanwhile)"
    item["waited"] = fx.get("waited") == t["id"]
    item["created_by"] = t.get("created_by") or ""
    events.emit("supervisor", WORDS["event"].format(id=t["id"], title=_clip(t["title"], 160),
                                                    why=WORDS["why"][item["why"]], reason=item["reason"]),
                business_id=b["id"], data={"question_review": True, "task_id": t["id"], "why": item["why"],
                                           "evidence": item["evidence"][:600]})
    return None


def _after(b: dict, done: list[dict]) -> None:
    from . import orchestrator, watch
    bid = b["id"]
    events.state(bid, "tasks")
    waited = [i for i in done if i.get("waited")]
    if waited:
        nb = db.business(bid) or b
        nxt = orchestrator.waited_question(bid) if nb["status"] == "needs_user" else None
        if nxt:
            orchestrator.set_status(bid, "needs_user", f"waiting for your answer: {nxt['title']}")
            for i in waited:
                i["label"] = WORDS["now_waits"].format(id=i["id"], title=_clip(i["title"], 120), next=nxt["id"])
        elif nb["status"] == "needs_user":
            items = "; ".join(f"#{i['id']} “{_clip(i['title'], 200)}” ({i['reason'].rstrip('.')})" for i in waited)
            many = len(waited) > 1
            orchestrator.resume(bid, WORDS["steer"].format(s="s" if many else "", items=items,
                                                           its="their" if many else "its"), who=WHO)
            went = (db.business(bid) or {}).get("status") or "running"
            for i in waited:
                i["label"] = WORDS["resumed"].format(id=i["id"], title=_clip(i["title"], 120),
                                                     went="the robot was resumed" if went == "running" else
                                                     f"the business is {went} now")
    mine = [i for i in done if i.get("created_by") == "agent" and not i.get("waited")]
    if mine:
        items = "; ".join(f"#{i['id']} “{_clip(i['title'], 120)}” ({WORDS['why'][i['why']]}: "
                          f"{i['reason'].rstrip('.')})" for i in mine)
        text = WORDS["note"].format(s="s" if len(mine) > 1 else "", items=items, it="them" if len(mine) > 1 else "it")
        try:
            watch.add_note(db.business(bid) or b, {"text": _clip(text, watch.NOTE_MAX)}, WHO)
        except Exception as e:
            events.emit("supervisor", f"question review: the robot could not be told in a note — "
                                      f"{getattr(e, 'detail', None) or e}"[:400], business_id=bid)



def _entry_items(entry: dict) -> list[dict]:
    return entry.setdefault("questions", [])


def _record(b: dict, *, fp: str | None, rows: list[dict], now: float) -> None:
    """meta.question_review: when it was reviewed and what it read (`fp`, after the closes), the questions the member opened again — kept only while they are open."""
    open_ids = {int(r["id"]) for r in rows}
    with db._write_lock:
        cur = db.business(b["id"])
        if not cur:
            return
        m = dict(_meta(cur))
        m["reopened"] = {k: v for k, v in (m.get("reopened") or {}).items() if _int(k) in open_ids}
        if fp is not None:
            m.update(at=now, fp=fp)
        db.merge_meta(b["id"], **{META: m})


def review_business(entry: dict, *, member: bool, force: bool, lock: threading.Lock, report: dict) -> dict:
    """Review one business of the report (`entry`: reconcile's {id, name, …}): {status reviewed | skipped | quiet, model, effort, usage, closed, kept, rejected}."""
    from . import safety
    b = db.business(entry["id"])
    now = time.time()
    res = {"status": "skipped", "closed": 0, "kept": 0, "rejected": 0}

    def note(text: str, status: str = "skipped") -> dict:
        with lock:
            entry["questions_note"] = text
        res["status"] = status
        return res
    if not b or b["status"] == "archived":
        return note("")
    if not b["started"] and not db.q1("SELECT id FROM runs WHERE business_id=? LIMIT 1", (b["id"],)):
        return note(WORDS["skip_not_started"])
    rows = open_questions(b["id"])
    if not rows:
        _record(b, fp=None, rows=rows, now=now)
        return note("")
    fx = facts(b, rows)
    rules = {int(t["id"]): refusal(b, t, fx) for t in rows}
    closable = [t for t in rows if not rules[int(t["id"])]]
    if not closable:
        _record(b, fp=None, rows=rows, now=now)
        n = len(rows)
        return note(WORDS["skip_rules"].format(n=n, s="" if n == 1 else "s"))
    if not force:
        at = quiet(b, rows, now)
        if at:
            return note(WORDS["skip_quiet"].format(ago=_ago(at, now)), "quiet")
    cap = float(safety.setting("daily_llm_usd_per_business") or 0)
    if cap > 0 and safety.spent_today(b["id"]) >= cap:
        return note(WORDS["skip_cap"])
    decide_ids = [int(t["id"]) for t in closable[:DECIDE_MAX]]
    dossier = dossier_md(b, rows, fx, rules, decide_ids)
    out = _ask_model(b, dossier, member=member)
    res.update(model=out["model"], effort=out["effort"], usage=out["usage"], status="reviewed")
    decisions, summary, why = decide(out["text"], decide_ids, {int(t["id"]) for t in rows})
    titles = {int(t["id"]): t["title"] for t in rows}
    seen = {int(t["id"]): t for t in rows}
    if decisions is None:
        with lock:
            entry["questions_note"] = WORDS["not_reviewed"].format(why=why)
        _record(b, fp=None, rows=rows, now=now)
        return res
    items, done = [], []
    for d in decisions:
        title = titles.get(d["id"]) or ""
        item = {**d, "title": _clip(title, 200), "applied": False, "rejected": False, "note": ""}
        if d["decision"] == "close" and not d["refused"]:
            why_not = _close(b, item, seen.get(d["id"]) or {})
            if why_not:
                item.update(rejected=True, note=why_not,
                            label=WORDS["refused"].format(id=d["id"], title=_clip(title, 120), rule=why_not))
                res["rejected"] += 1
            else:
                item.update(applied=True, note=item["reason"],
                            label=WORDS["closed"].format(id=d["id"], title=_clip(title, 120)))
                done.append(item)
                res["closed"] += 1
        elif d["decision"] == "close":
            item.update(rejected=True, note=d["refused"],
                        label=WORDS["refused"].format(id=d["id"], title=_clip(title, 120), rule=d["refused"]))
            res["rejected"] += 1
        else:
            kept_why = WORDS["undecided"] if d.get("undecided") else (item["reason"] or WORDS["undecided"])
            item.update(note=kept_why, label=WORDS["kept"].format(id=d["id"], title=_clip(title, 120)))
            res["kept"] += 1
        items.append(item)
    if done:
        try:
            _after(b, done)
        except Exception as e:
            events.emit("error", f"question review: after putting questions away — {type(e).__name__}: {e}"[:400],
                        business_id=b["id"])
    _record(b, fp=fingerprint(db.business(b["id"]) or b, open_questions(b["id"])), rows=open_questions(b["id"]),
            now=now)
    with lock:
        _entry_items(entry).extend({k: v for k, v in i.items() if k != "undecided"} for i in items)
        entry["questions_note"] = summary
        nb = db.business(b["id"])
        if nb:
            entry.update(status=nb["status"], stage=nb["stage"])
    if done and report.get("trigger") != "button":
        n = len(done)
        db.notify(b["id"], "info", WORDS["notify"].format(
            name=b["name"], n=n, s="" if n == 1 else "s", y="ies" if n == 1 else "y",
            items="; ".join(f"“{_clip(i['title'], 80)}” ({i['reason'].rstrip('.')})" for i in done[:3])
            + (" …" if n > 3 else "")), task_id=done[0]["id"])
    return res



def _cost_since(ts: float) -> float:
    r = db.q1("SELECT SUM(cost_usd) s FROM usage WHERE source=? AND ts>=?", (SOURCE, ts))
    return round(float((r or {}).get("s") or 0), 6)


def _stop_words(e: Exception) -> str | None:
    """The words that stop the whole pass for an llm error (None: only this business failed)."""
    from . import llm, orchestrator
    if isinstance(e, llm.BudgetExhausted):
        orchestrator.enter_budget_pause(str(e))
        return f"the token budget is exhausted ({str(e)[:160]})"
    if isinstance(e, llm.Paced):
        return f"the robots wait for the robot allowance's pace ({str(e)[:160]})"
    if isinstance(e, llm.PlanRequired):
        return "the account's plan does not cover the review's model"
    return None


def review(report: dict) -> None:
    """The question pass of a state review report (reconcile.run, after its bot): every business of the report, a few at once, the report saved after each so the page follows along."""
    from . import reconcile
    sec = report["questions"]
    t0 = sec["started_at"] = time.time() - 1
    trigger = report.get("trigger") or ""
    member, force = trigger == "button", trigger == "button"
    if trigger != "button":
        db.set_setting(LAST_KEY, time.time())
    entries = list(report["businesses"])
    lock = threading.Lock()
    state: dict[str, Any] = {"stop": None, "errors": 0}
    with lock:
        sec["total"] = len(entries)
        for e in entries:
            e.setdefault("questions", [])
            e.setdefault("questions_note", "")
        reconcile.save(report)

    def one(entry: dict) -> None:
        from . import safety
        if state["stop"]:
            return
        stop = reconcile._bot_block() or (None if safety.setting("robots_enabled") else
                                          "robots are switched off for this install (Settings)")
        if stop:
            state["stop"] = stop
            return
        try:
            res = review_business(entry, member=member, force=force, lock=lock, report=report)
            with lock:
                if res["status"] == "reviewed":
                    sec["calls"] += 1
                    sec["reviewed"] += 1
                    sec["model"], sec["effort"] = res.get("model") or sec["model"], res.get("effort") or sec["effort"]
                for k in ("closed", "kept", "rejected"):
                    sec[k] += res[k]
        except Exception as e:
            from . import llm
            stop = _stop_words(e)
            with lock:
                if stop:
                    state["stop"] = stop
                elif isinstance(e, llm.LLMError):
                    state["errors"] += 1
                    sec["calls"] += 1
                    entry["questions_note"] = WORDS["not_reviewed"].format(why=str(e)[:300])
                    if state["errors"] >= 2 or "credential" in str(e):
                        state["stop"] = f"the AI model is unavailable: {str(e)[:200]}"
                else:
                    traceback.print_exc()
                    entry["questions_note"] = WORDS["not_reviewed"].format(why=f"{type(e).__name__}: {str(e)[:200]}")
                    events.emit("error", f"question review of “{entry.get('name')}” failed: {type(e).__name__}: {e}"
                                [:400], business_id=entry.get("id"))
        finally:
            with lock:
                sec["done"] += 1
                sec["cost_usd"] = _cost_since(t0)
                reconcile.save(report)
    try:
        if SYNC or CONCURRENCY <= 1:
            for e in entries:
                one(e)
        else:
            with cf.ThreadPoolExecutor(CONCURRENCY, thread_name_prefix="question-review") as ex:
                list(ex.map(one, entries))
    finally:
        with lock:
            stop = state["stop"]
            sec.update(status=("skipped" if not sec["reviewed"] else "stopped") if stop else "done",
                       reason=stop or "", finished_at=time.time(), cost_usd=_cost_since(t0))
            if stop and not sec["reviewed"] and trigger != "button":
                db.set_setting(LAST_KEY, time.time() - DAY_S + RETRY_S)



def task_closed(t: dict, op: str, who: str) -> None:
    if op != "reopen" or (t.get("answered_by") or "") != WHO or t.get("list") != "question" or not t.get("business_id"):
        return
    db.x("UPDATE tasks SET answer=NULL, answered_by=NULL WHERE id=? AND status='open'", (t["id"],))
    with db._write_lock:
        b = db.business(t["business_id"])
        if not b:
            return
        m = dict(_meta(b))
        m["reopened"] = {**(m.get("reopened") or {}), str(t["id"]): time.time()}
        db.merge_meta(b["id"], **{META: m})
    events.emit("user", f"question #{t['id']} “{_clip(t['title'], 160)}” opened again by {who} after the question "
                        "review put it away — the review leaves it alone from now on", business_id=t["business_id"])


def reopen_refusal(t: dict) -> str | None:
    if t.get("list") == "question" and t.get("status") == "dismissed" and (t.get("answered_by") or "") == WHO:
        return None
    return WORDS["not_put_away"].format(id=t["id"], status=t.get("status") or "gone")


def reopen_view(t: dict) -> dict | None:
    """A closed question's Reopen (task_views.decorate): only for one the review put away."""
    if t.get("list") != "question" or t.get("status") != "dismissed" or (t.get("answered_by") or "") != WHO:
        return None
    return {"label": WORDS["reopen"], "tip": WORDS["reopen_tip"]}
