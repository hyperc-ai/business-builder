from __future__ import annotations

import re
from typing import Any

from . import answer_router, bizproc_tasks, browser_link, browser_session, db, explain, member_tasks, vault

MACHINE_LABEL = "All businesses · this machine"
MACHINE_HREF = "#/tasks?ops=resources"

ANSWERED = {"member": "Answered by you", "agent": "Answered by {who}", "unnamed": "Answered by an agent that did not "
            "name itself", "unknown": "Answered", "app": "Closed by the app", "dismissed": "Dismissed", "done": "Done"}
ANSWER_HEAD = {"member": "Your answer:", "agent": "Your agent's answer:", "unnamed": "The agent's answer:",
               "unknown": "Answer:", "app": "The app's note:"}
WORDS_UI = {
    "number": {"question": "Question #{id}", "checklist": "Checklist #{id}", "todo": "To-do #{id}", "": "Task #{id}"},
    "number_tip": "Its number — the robots, the console and your notifications cite it by this number",
    "filters": [{"status": "open", "label": "Open", "tip": "What still waits for you"},
                {"status": "closed", "label": "Answered", "tip": "Answered, done or dismissed — newest first"},
                {"status": "all", "label": "All", "tip": "Every task, open or closed — newest first"}],
    "search_placeholder": "Search: a number (258) or words",
    "search_tip": "A number opens that question wherever it is — answered, another business, an archived one; "
                  "words search the titles, the texts and the answers",
    "search_label": "Search the tasks", "search_button": "Search",
    "clear": "Clear the search", "clear_tip": "Show the list without the search",
    "business_all": "All businesses", "business_tip": "Only the tasks of one business",
    "business_archived": "{name} (archived)",
    "business_gone": "That business no longer exists — the list shows every business.",
    "older": "Show older ({n} more)", "older_tip": "Load the next older tasks",
    "closed_head": "Answered and closed", "closed_tip": "The questions answered or put away — newest first",
    "empty": {"open": "Nothing waits for you.", "closed": "Nothing answered or closed yet.", "all": "No tasks yet."},
    "no_match": "No task matches “{q}”.",
    "found": "{label} — opened below.",
    "elsewhere": "{label} belongs to “{name}”.",
    "elsewhere_machine": "{label} is about this whole machine.",
    "elsewhere_link": "Open it on the Tasks page",
    "gone": "{label} no longer exists — its business was deleted.",
    "never": "There is no {label} on this machine.",
    "too_long": "The search is at most {n} characters.",
    "open_question": "Open the question",
}
SEARCH_MAX = 200
SEARCH_WORDS = 8
PAGE = 50
PAGE_MAX = 200
CLOSED = ("answered", "done", "dismissed")
_NUMBER = re.compile(r"^\s*(?:(questions?|q|checklist(?:\s+item)?|to-?do|tasks?)\.?\s*)?#?\s*(\d{1,12})\s*$", re.I)


def number_label(t: dict) -> str:
    w = WORDS_UI["number"]
    return (w.get(t.get("list") or "") or w[""]).format(id=int(t["id"]))


def question_href(tid: int) -> str:
    """The one deep link to a task: the global Tasks page finds it whatever its list, status or business."""
    return f"#/tasks?q={int(tid)}"


def parse_number(q: str | None) -> int | None:
    m = _NUMBER.match(str(q or ""))
    return int(m.group(2)) if m else None


def _kind(q: str) -> str:
    m = _NUMBER.match(q or "")
    w = (m.group(1) or "").lower() if m else ""
    return "checklist" if w.startswith("checklist") else "todo" if w.startswith("to") else "question"


def clip_words(text: str, most: int) -> str:
    text = str(text or "")
    if len(text) <= most:
        return text
    cut = text[:most - 1]
    sp = len(cut) if text[most - 1].isspace() else cut.rfind(" ")
    if sp <= most * 0.5:
        return cut.rstrip(" ,;:—-") + "…"
    cut = _drop_function_word(cut[:sp].rstrip(" ,;:—-"), most)
    last = cut[cut.rfind(" ") + 1:]
    opened = {"(": ")", "[": "]", "“": "”", "‘": "’"}
    if last[:1] in opened and cut.count(last[0]) > cut.count(opened[last[0]]) or \
            last[:1] == '"' and cut.count('"') % 2:
        sp = cut.rfind(" ")
        if sp > most * 0.5:
            cut = _drop_function_word(cut[:sp].rstrip(" ,;:—-"), most)
    ends = [m.end() for m in _SENTENCE_END.finditer(cut)]
    if ends and ends[-1] > most * 0.5 and len(cut[ends[-1]:].split()) <= 2:
        head = cut[:ends[-1]].rstrip()
        bare = _FULL_STOP.sub("", head)
        return (head if bare[-1:].isdigit() else bare) + "…"
    return cut + "…"


def no_stop(text: Any) -> str:
    t = " ".join(str(text or "").split())
    if t.endswith("..."):
        return t.rstrip(".") + "…"
    while t.endswith((".", ";", ",", ":")):
        t = t[:-1].rstrip()
    return t


def end_stop(text: Any) -> str:
    t = no_stop(text)
    return t if not t or t.endswith(("…", "?", "!")) else t + "."


def _drop_function_word(cut: str, most: int) -> str:
    sp = cut.rfind(" ")
    if sp > most * 0.5 and cut[sp + 1:] in _FUNCTION_WORDS and not cut[:sp].rstrip(" ,;:—-")[-1:].isdigit():
        return cut[:sp].rstrip(" ,;:—-")
    return cut


_SENTENCE_END = re.compile(r"[.!?][”’\")\]]*\s+(?=\S)")
_FULL_STOP = re.compile(r"\.(?=[”’\")\]]*$)")
_FUNCTION_WORDS = frozenset(("a", "an", "the", "and", "or", "but", "of", "on", "from", "to", "in", "into", "by",
                             "with", "for", "at", "as", "than", "that", "its"))


def answered(t: dict) -> dict:
    from . import caller
    st = t.get("status") or "open"
    if st == "open":
        return {"answered_label": "", "answered_at": None, "answer_head": ""}
    who = t.get("answered_by")
    note = ""
    from . import question_review
    if st == "dismissed" and who == question_review.WHO:
        return {"answered_label": question_review.WORDS["answered_label"], "answered_at": t.get("updated_at"),
                "answer_head": question_review.WORDS["answer_head"]}
    if st == "answered":
        kind = ("unknown" if not who else "member" if who == caller.MEMBER else "unnamed" if who == caller.UNNAMED
                else "app" if who == "the app" else "agent")
    elif st == "dismissed":
        if not (t.get("answer") or "").strip() and t.get("category") == "outcome_choice":
            try:
                from . import outcome_choice
                note = outcome_choice.closed_note(t)
            except Exception:
                note = ""
        kind = "app" if (t.get("answer") or "").strip() or note else "dismissed"
    else:
        kind = "done"
    return {"answered_label": ANSWERED[kind].format(who=who or ""), "answered_at": t.get("updated_at"),
            "answer_head": ANSWER_HEAD.get(kind, ""), **({"answer": note} if note else {})}


def _like(word: str) -> str:
    return "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search_sql(q: str | None, alias: str = "t") -> tuple[str, list]:
    q = (q or "").strip()
    if not q:
        return "", []
    n = parse_number(q)
    if n is not None:
        return f" AND {alias}.id=?", [n]
    parts, args = [], []
    for w in q.split()[:SEARCH_WORDS]:
        parts.append(f"({alias}.title LIKE ? ESCAPE '\\' OR COALESCE({alias}.body,'') LIKE ? ESCAPE '\\' OR "
                     f"COALESCE({alias}.answer,'') LIKE ? ESCAPE '\\')")
        args += [_like(w)] * 3
    return " AND " + " AND ".join(parts), args


def source(t: dict, b: dict | None, *, market_name: str = "", seq: int | None = None) -> dict:
    """Where the task comes from."""
    from . import menus
    ref = t.get("ref") or ""
    if not t.get("business_id") and t.get("category") == "ugs_health":
        from . import ugs_health
        return ugs_health.source(t)
    if not t.get("business_id") and t.get("category") == "browser_link":
        from . import browser_link
        return browser_link.source(t)
    if not t.get("business_id") and (own := member_tasks.source(t)):
        return own
    if not t.get("business_id"):
        return {"business_id": None, "business_name": "", "market_name": "", "variant_label": "", "ref_label": "",
                "href": MACHINE_HREF, "label": MACHINE_LABEL,
                "tip": "A question about this whole machine — open its resources"}
    bid = t["business_id"]
    name = (b or {}).get("name") or t.get("business_name") or "A deleted business"
    variant = ((b or {}).get("variant_label") or "").strip()
    ref_label = menus.ref_label(ref, seq=seq)
    kind, _, oid = ref.partition(":")
    if kind == "menu" and oid:
        href = f"#/b/{bid}/menus?menu={oid}"
    elif kind == "portfolio" and oid:
        href = f"#/b/{bid}/portfolios?p={oid}"
    else:
        href = f"#/b/{bid}/{'checklist' if t.get('list') == 'checklist' else 'tasks'}"
    who = name
    short = market_name.split(" — ", 1)[0].strip()
    if short and short.casefold() not in name.casefold():
        who += f" ({short})"
    if variant and variant.casefold() not in name.casefold():
        who += f" — {variant}"
    label = " · ".join(x for x in (who, ref_label) if x)
    tab = "checklist" if t.get("list") == "checklist" else "questions"
    where = {"menu": "open the menu", "portfolio": "open the portfolio"}.get(kind, f"open the business's {tab}")
    tip = "".join((f"From “{name}”", f" on {market_name}" if market_name else "",
                   f", variant {variant}" if variant else "",
                   f", about {ref_label[0].lower() + ref_label[1:]}" if ref_label else "", f" — {where}"))
    return {"business_id": bid, "business_name": name, "market_name": market_name, "variant_label": variant,
            "ref_label": ref_label, "href": href if b else "#/tasks", "label": label, "tip": tip}


def decorate(rows: list[dict], *, businesses: dict[str, dict] | None = None, member: bool = False) -> list[dict]:
    """The rows as the lists send them: links and options decoded, `source`, `blocking`, `wait`, `wait_label` (open questions and checklist items; others never block)."""
    from . import markets, orchestrator
    known = dict(businesses or {})
    for bid in {r.get("business_id") for r in rows if r.get("business_id")} - set(known):
        known[bid] = db.business(bid)
    menu_ids = list({r["ref"].split(":", 1)[1] for r in rows if (r.get("ref") or "").startswith("menu:")})
    seqs: dict[str, Any] = {}
    if menu_ids:
        marks = ",".join("?" for _ in menu_ids)
        seqs = {m["id"]: m["seq"] for m in db.q(f"SELECT id, seq FROM menus WHERE id IN ({marks})", menu_ids)}
    waits: dict[int, dict] = {}
    by_biz: dict[Any, list[dict]] = {}
    for r in rows:
        by_biz.setdefault(r.get("business_id"), []).append(r)
    for bid, group in by_biz.items():
        b = known.get(bid) if bid else None
        if bid and not b:
            continue
        try:
            waits.update(orchestrator.question_waits(b, group))
        except Exception as e:
            from . import events
            events.emit("error", f"task waits failed: {type(e).__name__}: {e}", business_id=bid)
    names: dict[str, str] = {}
    for r in rows:
        for k in ("links", "options"):
            v = r.get(k)
            r[k] = db.jload(v, []) if v is None or isinstance(v, str) else v
        b = known.get(r.get("business_id")) if r.get("business_id") else None
        mid = b.get("market_id") if b else None
        if mid and mid not in names:
            names[mid] = (markets.get(mid) or {}).get("name") or mid
        ref = r.get("ref") or ""
        r["source"] = source(r, b, market_name=names.get(mid, "") if mid else "",
                             seq=seqs.get(ref.split(":", 1)[1]) if ref.startswith("menu:") else None)
        w = waits.get(r["id"]) or {"blocking": False, "wait": "", "wait_label": ""}
        r.update(blocking=w["blocking"], wait=w["wait"], wait_label=w["wait_label"], wait_what=w.get("what") or "")
        if r.get("vault_name") and r.get("status") == "open":
            r["action"] = vault.request_view(r)["action"]
        elif r.get("category") == browser_session.CATEGORY and r.get("status") == "open" and r.get("business_id"):
            r["action"] = browser_session.action(r)
            more = browser_link.instead_action()
            if more:
                r["action_more"] = more
        elif r.get("category") == browser_link.CATEGORY and r.get("status") == "open" and not r.get("business_id"):
            r["action"] = browser_link.action(r)
        elif r.get("category") == browser_link.ACCESS_CATEGORY and r.get("status") == "open":
            act = browser_link.access_action(r)
            if act:
                r["action"] = act
        if r.get("status") == "open" and bizproc_tasks.is_item(r):
            r["own"] = bizproc_tasks.members_ref(ref)
            if member:
                r["actions"] = bizproc_tasks.actions(b, r)
        r.update(member_tasks.card(r, member))
        answer_router.decorate(r)
        r["number_label"] = number_label(r)
        r["number_tip"] = WORDS_UI["number_tip"]
        r.update(answered(r))
        from . import question_review
        if (reopen := question_review.reopen_view(r)):
            r["reopen"] = reopen
        r["explanation"] = explain.view(r)
        if r.get("category") in ("risk", "investigation") and r.get("status") == "open":
            try:
                from . import risk
                tips = risk.option_help(r)
                if tips:
                    r["option_help"] = tips
            except Exception:
                pass
    from . import exit_content
    exit_content.decorate(rows, member)
    from . import registration
    registration.decorate(rows, known, member)
    from . import ugs_reask
    ugs_reask.lines(rows)
    return rows


def history(status: str = "open", q: str = "", bid: str = "", list_: str = "", limit: int = PAGE,
            before: int | None = None) -> dict:
    """The history view's page (GET /api/tasks/history): {tasks, total, more, before, found, words}."""
    q = (q or "").strip()
    if len(q) > SEARCH_MAX:
        raise ValueError(WORDS_UI["too_long"].format(n=SEARCH_MAX))
    limit = max(1, min(PAGE_MAX, int(PAGE if limit is None else limit)))
    n = parse_number(q)
    where, args = " WHERE 1=1", []
    found = None
    from . import registration
    folded = registration.folded(bid or None) if n is not None or status != "closed" else {}
    if n is not None:
        n = folded.get(n, n)
    elif folded:
        where += f" AND t.id NOT IN ({','.join('?' * len(folded))})"
        args += list(folded)
    if n is not None:
        where += " AND t.id=?"
        args.append(n)
        row = db.q1("SELECT t.id, t.list, t.business_id, b.name business_name FROM tasks t LEFT JOIN businesses b "
                    "ON b.id=t.business_id WHERE t.id=?", (n,))
        label = number_label(row) if row else WORDS_UI["number"][_kind(q)].format(id=n)
        if not row:
            seq = (db.q1("SELECT seq FROM sqlite_sequence WHERE name='tasks'") or {}).get("seq") or 0
            found = {"id": n, "ok": False, "text": WORDS_UI["gone" if n <= seq else "never"].format(label=label)}
        elif bid and row["business_id"] != bid:
            text = (WORDS_UI["elsewhere"].format(label=label, name=row["business_name"] or "")
                    if row["business_id"] else WORDS_UI["elsewhere_machine"].format(label=label))
            found = {"id": n, "ok": False, "text": text,
                     "link": {"label": WORDS_UI["elsewhere_link"], "href": question_href(n)}}
            where += " AND 0"
        else:
            found = {"id": n, "ok": True, "text": WORDS_UI["found"].format(label=label)}
    else:
        if status == "open":
            where += " AND t.status='open'"
        elif status == "closed":
            where += f" AND t.status IN ({','.join('?' * len(CLOSED))})"
            args += list(CLOSED)
        if bid:
            where += " AND t.business_id=?"
            args.append(bid)
        else:
            where += " AND (t.status!='open' OR COALESCE(b.status, '')!='archived')"
        if list_:
            where += " AND t.list=?"
            args.append(list_)
        more_where, more_args = search_sql(q)
        where += more_where
        args += more_args
    base = "FROM tasks t LEFT JOIN businesses b ON b.id=t.business_id" + where
    total = db.q1(f"SELECT COUNT(*) n {base}", args)["n"]
    page_where, page_args = (" AND t.id<?", [int(before)]) if before else ("", [])
    rows = db.q(f"SELECT t.*, b.name business_name {base}{page_where} ORDER BY t.id DESC LIMIT ?",
                [*args, *page_args, limit])
    last = rows[-1]["id"] if rows else None
    more = db.q1(f"SELECT COUNT(*) n {base} AND t.id<?", [*args, last])["n"] if last is not None else 0
    words = {k: v for k, v in WORDS_UI.items() if k != "number"}
    words["businesses"] = [{"id": x["id"], "name": x["name"], "archived": x["status"] == "archived",
                            "label": (WORDS_UI["business_archived"].format(name=x["name"])
                                      if x["status"] == "archived" else x["name"])}
                           for x in db.q("SELECT id, name, status FROM businesses ORDER BY name COLLATE NOCASE")]
    return {"tasks": rows, "total": total, "more": more, "before": last if more else None, "found": found,
            "words": words}
