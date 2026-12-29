"""Explain this question: a detailed, simple explanation of a question or checklist item, written by an AI agent and kept on the card."""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from . import caller, db, events

router = APIRouter()

db.ensure_column("tasks", "explanation", "TEXT")

SOURCE = "explain"
TEXT_MAX = 20_000
INPUT_MAX = 6_000
SLOTS = 2
READS_MAX = 6
_live: set[int] = set()
_lock = threading.Lock()
_slots = threading.BoundedSemaphore(SLOTS)

WORDS = {
    "button": {"question": "Explain this question", "": "Explain this item"},
    "button_tip": "An AI agent writes a detailed, simple explanation of this {what} — what it asks, what each choice "
                  "means, and where to read more. It is kept on this card. Uses a little of your robot allowance.",
    "show": "Explanation", "show_tip": "Show the explanation written for this {what}",
    "running_button": "Explaining…",
    "running": "An AI agent is writing a simple explanation of this {what}… It appears here when it is ready (usually "
               "within a minute or two) — you can leave this page and come back.",
    "running_again": "Writing a new explanation… the one below stays until it is ready.",
    "head": "Explanation", "written": "Written {by}",
    "by": {"member": "for you", "agent": "for {who}", "guest": "for @{name} (a guest of this app)",
           "guest_unnamed": "for a guest of this app"},
    "again": "Explain again", "again_tip": "Write a new explanation of this {what} (the one shown stays until it is "
                                          "ready)",
    "hide": "Hide", "hide_tip": "Fold the explanation (it stays on this card)",
    "failed": "The explanation could not be written: {why}",
    "interrupted": "the app restarted while it was being written — ask again",
    "retry": "Try again",
    "started": "An AI agent is writing the explanation — it appears on this card when it is ready.",
    "already": "An explanation of this {what} is being written already.",
    "said_already": "No agent explains this task. The app wrote it itself, and everything it knows is on the card.",
    "what": {"question": "question", "checklist": "checklist item", "todo": "to-do", "": "item"},
}
FOOTER = {"text": "If still unclear, you can discuss this with your external agent. Connect your external agent in "
                  "the ", "link": "“Your Agent” tab", "after": ".",
          "href": "#/b/{bid}/connect", "href_machine": "#/settings?s=agents",
          "link_machine": "“Agents” section of Settings"}

INSTRUCTIONS = """You explain ONE item that the HyperC Business Builder app shows its member: a question a robot asked \
them, or a checklist item / to-do they should do. Business Builder runs small online trading businesses for its member \
with AI robots ("robots"); P34 is HyperC's prediction engine that picks which trades to make; a "menu" is one round of \
offers the robots collect and P34 turns into a proposed "portfolio" (a set of trades) for the member to place.

WHO READS IT: a non-professional — not a trader, not a programmer. Write in plain, friendly words and short sentences. \
Use as few technical terms as possible; when a term cannot be avoided (including the app's own words like "fit", \
"menu", "portfolio", "outcome", "label"), explain it in simple words the first time it appears. Give a small everyday \
example where it helps.

WRITE (Markdown, "###" headings, bullet lists where they help; about 400–900 words):
### What this is about
What the item asks or says, in plain words, and why it matters for the business.
### Words you may need
Only if the item uses terms a beginner would not know: a short bullet glossary ("**term** — meaning").
{options_part}
{freeform_part}
{answered_part}
### Further reading
2–5 links to reputable public pages that explain the main ideas for beginners, as Markdown links \
[title](https://…), each with one line on what the reader will learn there.

RULES:
- Use only the facts given about this business; do not invent numbers, dates or what the robot will do beyond what the \
item and its notes say. You may say which option the app highlights, but the choice is the member's.
- Never ask for, or suggest typing, passwords, keys or card numbers into an answer (the app's Vault holds those).
- {links_rule}
- Do not add a closing line about asking someone else for help — the app adds its own.
- Reply with the Markdown explanation only: no preamble, no code fences around it."""

OPTIONS_PART = """### Your choices
For EACH suggested answer below (use its exact words as a bold bullet): what it means in plain words, what happens \
after choosing it, and when it is a good choice."""
FREEFORM_PART = """### Writing your own answer
What a free-form answer could include instead of (or besides) the choices — the details the robot would find useful — \
with one or two short example answers."""
CHECKLIST_PART = """### How to do it
Simple steps to complete this item, what to look for, and how to mark it done in the app (the round checkbox on the \
card) once it is done."""
ANSWERED_PART = """### What was decided
This item is already {status}. Explain in plain words what the answer below means and what it leads to."""

WEB_CALLS = 8
LINKS_WEB = ("Use web search to find the further-reading pages; link only pages you actually opened. Search ONLY for "
             "general public topics (e.g. \"what is a limit order\"), never for names, addresses, links, amounts or "
             f"anything private from the item. You have at most {WEB_CALLS} tool calls: every search and every page "
             "you open counts as one.")
LINKS_NO_WEB = ("You cannot browse the web: link only well-known pages whose exact address you are sure of (for "
                "example Wikipedia or Investopedia articles); fewer links are better than a wrong one.")


def _load(t: dict) -> dict:
    raw = t.get("explanation")
    if isinstance(raw, dict):
        return raw
    v = db.jload(raw, None) if raw else None
    return v if isinstance(v, dict) else {}


def _save(tid: int, e: dict) -> None:
    db.x("UPDATE tasks SET explanation=? WHERE id=?", (json.dumps(e, ensure_ascii=False), int(tid)))


def _signal(t: dict) -> None:
    events.state(t.get("business_id"), "tasks")
    events.state(t.get("business_id"), "checklist")


def _state(t: dict, e: dict) -> str:
    """The stored state, a `running` one this process is not writing read as `interrupted`."""
    st = e.get("state") or ""
    if st == "running" and int(t["id"]) not in _live:
        return "interrupted"
    return st


def _who(by: str | None, guest: Any = None) -> str:
    if guest:
        return (WORDS["by"]["guest"].format(name=guest) if isinstance(guest, str)
                else WORDS["by"]["guest_unnamed"])
    if not by or caller.is_member(by):
        return WORDS["by"]["member"]
    return WORDS["by"]["agent"].format(who=by)


def view(t: dict) -> dict:
    lst = t.get("list") or ""
    what = WORDS["what"].get(lst) or WORDS["what"][""]
    e = _load(t)
    st = _state(t, e)
    out: dict[str, Any] = {"state": "failed" if st in ("failed", "interrupted") else st,
                           "button": WORDS["button"].get(lst) or WORDS["button"][""],
                           "button_tip": WORDS["button_tip"].format(what=what)}
    if st == "running":
        out["button"] = WORDS["running_button"]
        out["status"] = WORDS["running_again"] if e.get("text") else WORDS["running"].format(what=what)
        out["started_at"] = e.get("started_at")
    elif st in ("failed", "interrupted"):
        why = WORDS["interrupted"] if st == "interrupted" else (e.get("error") or "unknown error")
        out["error"] = WORDS["failed"].format(why=why)
        out["retry"] = WORDS["retry"]
    if e.get("text"):
        if st == "done":
            out["button"], out["button_tip"] = WORDS["show"], WORDS["show_tip"].format(what=what)
        bid = t.get("business_id")
        out.update(text=e["text"], at=e.get("at"), head=WORDS["head"],
                   written=WORDS["written"].format(by=_who(e.get("by"), e.get("guest"))),
                   again=WORDS["again"], again_tip=WORDS["again_tip"].format(what=what),
                   hide=WORDS["hide"], hide_tip=WORDS["hide_tip"],
                   footer={"text": FOOTER["text"], "after": FOOTER["after"],
                           "link": FOOTER["link"] if bid else FOOTER["link_machine"],
                           "href": FOOTER["href"].format(bid=bid) if bid else FOOTER["href_machine"]})
    return out


def footer_text(t: dict) -> str:
    """The closing line as plain text (the stored explanation's last line, for readers without the page)."""
    link = FOOTER["link"] if t.get("business_id") else FOOTER["link_machine"]
    return FOOTER["text"] + link + FOOTER["after"]


def start(tid: int, who: str = caller.MEMBER, guest: Any = None) -> dict:
    """Mark the task's explanation as being written and write it in the background."""
    from . import registration
    with _lock:
        t = db.q1("SELECT * FROM tasks WHERE id=?", (int(tid),))
        if not t:
            raise LookupError(tid)
        if (t.get("category") or "") in registration.PART_CATEGORIES:
            raise ValueError(WORDS["said_already"])
        what = WORDS["what"].get(t.get("list") or "") or WORDS["what"][""]
        if int(tid) in _live:
            return {"ok": True, "said": WORDS["already"].format(what=what), "explanation": view(t)}
        _live.add(int(tid))
        e = _load(t)
        e.update(state="running", started_at=time.time(), by=who, guest=guest or None, error=None)
        _save(tid, e)
    _signal(t)
    _spawn(int(tid))
    t = db.q1("SELECT * FROM tasks WHERE id=?", (int(tid),)) or t
    return {"ok": True, "said": WORDS["started"], "explanation": view(t)}


def _spawn(tid: int) -> None:
    threading.Thread(target=run, args=(tid,), name=f"explain-{tid}", daemon=True).start()


def run(tid: int) -> None:
    """Write the explanation of task `tid` (the background thread's work): store it as done, or the failure's reason."""
    try:
        with _slots:
            t = db.q1("SELECT * FROM tasks WHERE id=?", (int(tid),))
            if not t:
                return
            e = _load(t)
            try:
                text, meta = write(t)
                e.update(state="done", text=text, at=time.time(), error=None, **meta)
            except Exception as err:
                e.update(state="failed", error=_reason(err), failed_at=time.time())
            _save(tid, e)
            _signal(t)
    finally:
        with _lock:
            _live.discard(int(tid))


def _reason(err: Exception) -> str:
    from . import llm
    msg = str(err).strip() or type(err).__name__
    if isinstance(err, llm.BudgetExhausted):
        return "your robot budget for today is used up — try again later"
    if isinstance(err, llm.Paced):
        return msg
    return msg[:300]


def _context(t: dict) -> str:
    """What the agent reads about the item: its own words (secrets masked), its choices with the app's tips, the answer given, and the business it belongs to."""
    from . import markets, secretscan, task_views
    row = dict(t)
    row.pop("explanation", None)
    try:
        d = task_views.decorate([row])[0]
    except Exception:
        d = row
        for k in ("links", "options"):
            d[k] = db.jload(d.get(k), []) if isinstance(d.get(k), str) else (d.get(k) or [])
    m = secretscan.mask
    lines = [f"KIND: {t.get('list')} ({task_views.number_label(t)})", f"STATUS: {t.get('status')}",
             f"TITLE: {m(t.get('title') or '')}"]
    if t.get("category"):
        lines.append(f"CATEGORY: {t['category']}")
    body = m(t.get("body") or "")
    if body:
        lines.append("TEXT:\n" + (body if len(body) <= INPUT_MAX else body[:INPUT_MAX] + " …"))
    opts = d.get("options") or []
    tips = d.get("option_tips") or []
    if opts:
        lines.append("SUGGESTED ANSWERS (the app's note on each in brackets):")
        for i, o in enumerate(opts):
            tip = tips[i] if i < len(tips) and tips[i] else ""
            mark = " (highlighted by the app)" if i == d.get("option_main") else ""
            lines.append(f"- {m(o)}{mark}" + (f" [{m(tip)}]" if tip else ""))
    if d.get("answer_tip"):
        lines.append(f"ABOUT A TYPED ANSWER: {m(d['answer_tip'])}")
    if d.get("wait_label"):
        lines.append(f"WHAT IT HOLDS UP: {m(d['wait_label'])}")
    links = [l for l in (d.get("links") or []) if isinstance(l, dict) and str(l.get("url", "")).startswith("http")]
    if links:
        lines.append("LINKS ON THE CARD: " + "; ".join(f"{m(l.get('title') or '')} {m(l['url'])}" for l in links[:8]))
    if t.get("answer"):
        lines.append(f"ANSWER GIVEN: {m(t['answer'])}")
    if d.get("routed_label"):
        lines.append(f"WHAT HAPPENED AFTER: {m(d['routed_label'])}")
    b = db.business(t["business_id"]) if t.get("business_id") else None
    if b:
        mk = (markets.get(b["market_id"]) or {}) if b.get("market_id") else {}
        lines.append(f"BUSINESS: {m(b.get('name') or '')} — market {m(mk.get('name') or b.get('market_id') or '')}")
        desc = m(b.get("description") or "").strip()
        if desc:
            lines.append("BUSINESS DESCRIPTION (short): " + (desc if len(desc) <= 1500 else desc[:1500] + " …"))
    else:
        lines.append("BUSINESS: none — this item is about the whole app on this machine")
    return "\n".join(lines)


def instructions(t: dict, *, web: bool) -> str:
    lst, closed = t.get("list") or "", (t.get("status") or "open") != "open"
    has_opts = bool(db.jload(t.get("options"), []) if isinstance(t.get("options"), str) else t.get("options"))
    return INSTRUCTIONS.format(
        options_part=OPTIONS_PART if lst == "question" and has_opts else "",
        freeform_part=FREEFORM_PART if lst == "question" else CHECKLIST_PART,
        answered_part=ANSWERED_PART.format(status=t.get("status")) if closed and t.get("answer") else "",
        links_rule=LINKS_WEB if web else LINKS_NO_WEB)


_FENCE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(.*?)\n\s*```\s*$", re.S | re.I)
_HTTP = re.compile(r"https?://", re.I)
_SKIP_READS = re.compile(r"^https?://(?:www\.)?(?:google|bing|duckduckgo|search\.yahoo|yandex)\.", re.I)


def tidy(text: str, reads: list[str] | None = None) -> str:
    text = (text or "").strip()
    if m := _FENCE.match(text):
        text = m.group(1).strip()
    text = re.sub(r"(?im)^[>*_\s]*If (?:it is |this is )?still unclear\b.*$\n?", "", text).strip()
    if not _HTTP.search(text) and reads:
        pages = [u for u in reads if not _SKIP_READS.match(u)][:READS_MAX]
        if pages:
            text += "\n\n### Further reading\n" + "\n".join(f"- {u}" for u in pages)
    return text[:TEXT_MAX]


def write(t: dict) -> tuple[str, dict]:
    """(Markdown, meta) for task `t`: the web-search model first (real pages), else the small model without the web."""
    from . import llm, robot_models, websearch
    ctx = _context(t)
    who = _load(t).get("by")
    member = not who or caller.is_member(who)
    bid = t.get("business_id")
    first: Exception | None = None
    try:
        model = robot_models.search_model()
        data = llm.responses({"model": model, "instructions": instructions(t, web=True), "input": ctx,
                              "tools": [websearch.HOSTED_TOOL], "reasoning": {"effort": "low"},
                              "max_tool_calls": WEB_CALLS},
                             source=SOURCE, business_id=bid, member=member)
        _queries, opened, text = websearch._parse_ds(data)
        reads = [p["url"] for p in opened if p.get("ok")]
        if text.strip():
            return tidy(text, reads), {"model": model, "web": True, "reads": reads[:20]}
        first = llm.LLMError("the agent returned no text")
    except (llm.Paced, llm.BudgetExhausted):
        raise
    except Exception as e:
        first = e
    if "switched off" in str(first):
        raise first
    data = llm.chat([{"role": "system", "content": instructions(t, web=False)}, {"role": "user", "content": ctx}],
                    max_tokens=2500, source=SOURCE, business_id=bid, member=member, timeout=180, tries=2)
    text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    if not text.strip():
        raise llm.LLMError(f"the agent returned no text ({first})")
    return tidy(text), {"model": data.get("model") or robot_models.small_model(), "web": False, "reads": []}


@router.post("/api/tasks/{tid}/explain")
def explain_route(tid: int, request: Request = None):
    """Start (or start again) the explanation of a question, checklist item or to-do — open or closed."""
    guest = None
    if request is not None:
        from . import app_access
        try:
            v = app_access.viewer(request)
            if v.get("guest"):
                guest = v.get("username") or True
        except Exception:
            guest = None
    try:
        return start(tid, caller.label(request), guest)
    except LookupError:
        raise HTTPException(404, "no such task")
    except ValueError as e:
        raise HTTPException(409, str(e))


@router.get("/api/tasks/{tid}/explanation")
def explanation_route(tid: int):
    """The card's explanation as the lists send it (view()) — for a page or an agent that wants only this."""
    t = db.q1("SELECT * FROM tasks WHERE id=?", (int(tid),))
    if not t:
        raise HTTPException(404, "no such task")
    return view(t)
