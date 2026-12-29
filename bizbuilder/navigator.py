"""The constrained business LLM."""
from __future__ import annotations

import json
from typing import Any

from . import db, llm, markets, p34, prompts, schemas

T = llm.tool
S = {"type": "string"}

GLOBAL_TOOLS = [
    T("search_markets", "Find markets in the store matching what the member wants to operate.", {"query": S}),
    T("start_new_business", "Door A: start a new business on a market, using P34 arbitrage.", {"hint": S}),
    T("implement_in_existing_business", "Door B: put P34 into a business the member already runs.", {"business_summary": S}),
    T("bring_own_market", "The member describes a market that is not in the store (BYOM).",
      {"name": S, "description": S}),
    T("open_business", "Open one of the member's running businesses.", {"name": S}),
]

BUSINESS_TOOLS: dict[str, tuple[dict, str]] = {
    "instruct_robot": (T("instruct_robot", "Give the operating robot a concrete business instruction for this business.",
                         {"instruction": S}), "define"),
    "adjust_description": (T("adjust_description", "Change the business description (costs, horizon, write-off, scope).",
                             {"instructions": S}), "define"),
    "set_parameter": (T("set_parameter", "Set one structured parameter of the business description.",
                        {"name": {"type": "string", "enum": schemas.PARAM_KEYS}, "value": S}), "define"),
    "start_robot": (T("start_robot", "Start the robot for this business: DATA and RUN on.", {"comment": S}, []),
                    "define"),
    "switch_flags": (T("switch_flags", "Switch DATA (data collection, its health checks, watching placed orders) and/or "
                       "RUN (menus and P34 fits on the schedule) on or off. RUN needs DATA: RUN on switches DATA on, "
                       "DATA off switches RUN off.", {"data": {"type": "boolean"}, "run": {"type": "boolean"}}, []),
                     "define"),
    "add_data_sources": (T("add_data_sources", "Find and connect more data sources (history, outcomes, costs).",
                           {"hint": S}, []), "discover"),
    "add_deal_sources": (T("add_deal_sources", "Find more sources of deals for the menu.", {"hint": S}, []), "discover"),
    "prefilter_deals": (T("prefilter_deals", "Add hard-constraint pre-filters before scoring.", {"rule": S}, []), "collect"),
    "add_features": (T("add_features", "Collect more aligned features.", {"hint": S}, []), "collect"),
    "refresh_data_status": (T("refresh_data_status", "Update the data-collection status now.", {}), "collect"),
    "fit_now": (T("fit_now", "Submit the current menu to P34 now.", {}), "assemble"),
    "recompute": (T("recompute", "Run a new cycle: refresh the current menu and fit again.", {"hint": S}, []), "execute"),
    "research_execution": (T("research_execution", "Research how to actually execute trades on this market.",
                             {"hint": S}, []), "discover"),
    "update_scheme": (T("update_scheme", "Have the robot record the scheme again: who the business buys from, who it "
                        "sells to, the sites and the steps (the table at the top of the Market tab).",
                        {"hint": S}, []), "discover"),
    "set_autopilot": (T("set_autopilot", "Switch “Autopilot: purchase / enter” (the robot may commit trades through "
                        "the market's flow); automatic execution of the exit is its own switch, on the Execute tab.",
                        {"on": {"type": "boolean"}}), "define"),
    "set_cadence": (T("set_cadence", "Set how often a new menu is assembled (menus run while RUN is on).",
                      {"every": S}), "define"),
    "adjust_schedule": (T("adjust_schedule", "Change when menus are assembled, or the market events on the schedule "
                          "(opening hours, closes, catalogue updates, holidays) — opens the Schedule tab with the "
                          "request.", {"request": S}), "define"),
    "pause_business": (T("pause_business", "Switch the market off: DATA and RUN off, every robot stops.", {}),
                       "define"),
    "resume_business": (T("resume_business", "Switch the market back on (DATA and RUN on), or let a business that "
                          "waits continue.", {"comment": S}, []), "define"),
    "rework": (T("rework", "Restart the approach from discovery with a new direction.", {"hint": S}, []), "discover"),
    "simplify": (T("simplify", "Cut the approach down to the smallest thing that can trade.", {"hint": S}, []), "discover"),
    "clone_business": (T("clone_business", "Clone this business for another attempt.", {"hint": S}, []), "define"),
    "delete_business": (T("delete_business", "Delete this business and start from scratch.", {}), "define"),
    "publish_market": (T("publish_market", "Publish this market as a kit for other members (royalties).",
                         {"notes": S}, []), "collect"),
    "answer_question": (T("answer_question", "Answer one of the robot's open questions.",
                          {"question_id": {"type": "integer"}, "answer": S}), "define"),
    "add_credential": (T("add_credential", "Store a login or API key in the vault for the robot.",
                         {"name": S, "url": S}, ["name"]), "define"),
    "explain_status": (T("explain_status", "Explain something about THIS business's state, data, fits or trades.",
                         {"question": S}), "define"),
    "rename_business": (T("rename_business", "Rename this business (the name shown in the sidebar and on its page).",
                          {"name": S}, ["name"]), "define"),
    "open_tab": (T("open_tab", "Open a panel of this business (instrument = the business's instrument — the route "
                   "it trades by (operating policy, buy and sell arrangements), its deployment terms and capital freeze, "
                   "the explorer of every route, and a draft to configure, assess and commit; market = the business "
                   "description, its parameters "
                   "and the robot's proposals, the decision line item and variants; costs = the cost structure: every "
                   "cost of operating the business, one component per row (buying, venue fees, payment, shipping and "
                   "3PL, holding, returns, taxes, data, customer acquisition), edited by the member or changed by the "
                   "robot on their word; "
                   "risk = the risk strategy: which outcomes P34 learns from (recorded sales, strong and weak "
                   "reconstructions), how sure the model must be, how much is bought, and who may change it; "
                   "schedule = when menus run; menus = each menu, its offers and fit attempts; history_menus = the "
                   "history P34 learns from and the button to Advanced Analytics; portfolios = what to place "
                   "and what is placed; positions = what is held, with each position's price plot; execute = the "
                   "execution: how far the business runs by itself, the steps every bought portfolio passes and "
                   "where its units are, selling (the exit system: automatic execution, the repricer's schedule, its "
                   "gate, the exit service and the price table), the partners, their accounts and messages; exit = "
                   "the exit system, the selling part of execute; pictures = the pictures and texts of the listings, "
                   "and the permissions of suppliers to use theirs; history = the market's "
                   "history and order book; "
                   "connect = connect the member's own agent).",
                   {"tab": {"type": "string", "enum": ["overview", "instrument", "market", "costs", "schedule", "history_menus", "menus", "portfolios",
                                                       "positions", "execute", "exit", "pictures", "data", "risk", "catalog", "history",
                                                       "trades", "checklist", "tasks", "robots", "browser", "connect",
                                                       "settings"]}}),
                 "define"),
}
NO_ACTION = T("no_business_action", "The text does not correspond to any operation available here.",
              {"reason": S, "suggestions": {"type": "array", "items": S}})

NONE_LABEL = "That doesn't correspond to an operation for this business."
ANSWER_LABEL = "Answer Question #{id} (“{title}”)"
ANSWER_ARGS = "Your answer: {answer}"
NOT_OPEN = "{q} is not an open question of “{name}”."


def _int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    t = str(v or "").strip().lstrip("#")
    return int(t) if t.isdigit() else None


def _short(title: str, most: int = 80) -> str:
    title = " ".join(str(title or "").split())
    return title if len(title) <= most else title[:most - 1].rsplit(" ", 1)[0] + "…"
CONFIRM_FREE = {"open_tab", "search_markets", "open_business", "explain_status", "start_new_business",
                "implement_in_existing_business", "adjust_schedule"}


def _has_schedule(b: dict) -> bool:
    from . import schedule
    try:
        return schedule.current(b["id"]) is not None
    except Exception:
        return False


def _business_tools(b: dict) -> list[dict]:
    order = prompts.STAGES
    si = order.index(b["stage"]) if b["stage"] in order else 0
    skip = {"set_cadence"} if _has_schedule(b) else set()
    return [tool for name, (tool, min_stage) in BUSINESS_TOOLS.items()
            if si >= order.index(min_stage) and name not in skip]


def navigate(text: str, business_id: str | None = None, page: str = "") -> dict:
    text = (text or "").strip()[:2000]
    if not text:
        return {"action": "no_business_action", "args": {"reason": "empty", "suggestions": []}}
    if business_id:
        b = db.business(business_id)
        tools = _business_tools(b) + [NO_ACTION]
        qs = db.q("SELECT id, title, list, category, ref, status, vault_name, created_at, created_by FROM tasks WHERE "
                  "business_id=? AND list='question' AND status='open'", (business_id,))
        from . import orchestrator
        waits = orchestrator.question_waits(b, qs) if b else {}
        qs = [{"id": q["id"], "title": q["title"], "wait": (waits.get(q["id"]) or {}).get("wait_label") or ""}
              for q in qs]
        ctx = {"business": b["name"], "market": b["market_id"], "stage": b["stage"], "status": b["status"],
               "open_questions": qs, "autopilot": bool(b["autopilot"]), "cadence": b["cadence"]}
    else:
        b = None
        tools = GLOBAL_TOOLS + [NO_ACTION]
        ctx = {"page": page, "businesses": [x["name"] for x in db.businesses()]}
    system = ("You are the command parser of HyperC Business Builder. You never chat and never answer general "
              "questions. Map the member's text to exactly ONE of the available tools, filling its arguments from the "
              "text. If the text is not an operation on this business (trivia, coding help, chit-chat, anything "
              "unrelated), call no_business_action with 2-4 short suggestions of operations that ARE available.")
    name, args = llm.pick_action(system, json.dumps({"context": ctx, "member_text": text}, default=str), tools,
                                 source="navigator", business_id=business_id)
    out: dict[str, Any] = {"action": name, "args": args, "needs_confirm": name not in CONFIRM_FREE}
    if name == "answer_question" and b:
        qid = _int(args.get("question_id"))
        q = next((x for x in ctx["open_questions"] if x["id"] == qid), None) if qid is not None else None
        if q is None:
            num = f"Question #{qid}" if qid is not None else "That question"
            out = {"action": "no_business_action", "needs_confirm": False,
                   "args": {"reason": NOT_OPEN.format(q=num, name=b["name"]), "suggestions": []}}
            name, args = out["action"], out["args"]
        else:
            args["question_id"] = qid
            out["label"] = ANSWER_LABEL.format(id=qid, title=_short(q["title"]))
            out["args_label"] = ANSWER_ARGS.format(answer=str(args.get("answer") or "").strip())
    if name == "no_business_action" and b:
        from . import answer_router
        out["none_label"] = NONE_LABEL
        if answer_router.enabled():
            out["route_offer"] = answer_router.offer("command")
    if name == "explain_status" and b:
        out["answer"] = explain(b, args.get("question") or text)
    if name == "search_markets":
        q = (args.get("query") or text).lower()
        out["matches"] = [m["id"] for m in markets.catalog()["markets"]
                          if q in (m["name"] + " " + (m.get("short") or "") + " " + (m.get("segment") or "")).lower()][:20]
    llm.log_decision(business_id, "navigator", name, args)
    return out


def explain(b: dict, question: str) -> str:
    ds = db.q1("SELECT * FROM data_status WHERE business_id=?", (b["id"],)) or {}
    fits = db.q("SELECT id, engine, status, error_code, submitted_at FROM fits WHERE business_id=? "
                "ORDER BY submitted_at DESC LIMIT 5", (b["id"],))
    last_fit = db.q1("SELECT * FROM fits WHERE business_id=? AND status='done' ORDER BY submitted_at DESC LIMIT 1",
                     (b["id"],))
    trades = db.q("SELECT id, status, title, expected_profit, realized_pnl FROM trades WHERE business_id=? "
                  "ORDER BY id DESC LIMIT 5", (b["id"],))
    state = {"name": b["name"], "market": b["market_id"], "stage": b["stage"], "status": b["status"],
             "status_reason": b["status_reason"], "params": b["params"], "data_reported": db.jload(ds.get("reported")),
             "data_measured": db.jload(ds.get("measured")), "fits": fits, "trades": trades,
             "last_selection": {k: v for k, v in p34.selection(last_fit).items() if k != "selected"} if last_fit else None}
    sys = ("Answer the member's question using ONLY the business state given. Two to six sentences, plain English, "
           "numbers from the state. If the state does not contain the answer, say what is unknown and which button "
           "would find out. Never give general advice unrelated to this business.")
    data = llm.chat([{"role": "system", "content": sys},
                     {"role": "user", "content": json.dumps({"question": question, "state": state}, default=str)[:60000]}],
                    source="navigator", business_id=b["id"], max_tokens=600)
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


def compile_existing(text: str) -> dict:
    cat = markets.catalog()["markets"]
    listing = "\n".join(f"{m['id']}: {m['name']} — {(m.get('short') or '')[:140]}" for m in cat if m.get("level", 0) >= 0)
    props = {
        "name": {"type": "string", "description": "short business name"},
        "market_id": {"type": "string", "description": "best matching market id from the list, or 'byom' if none fits"},
        "market_reason": {"type": "string"},
        "byom_market_name": {"type": "string", "description": "only when market_id is byom"},
        "business_summary": {"type": "string", "description": "2-4 sentences: what is bought/decided, where, the edge"},
        "params": {"type": "object", "properties": {k: {"type": "string"} for k in schemas.PARAM_KEYS},
                   "description": "fill what the text states or implies; leave unknown ones empty"},
        "missing": {"type": "array", "items": {"type": "string"},
                    "description": "what P34 needs that the text does not give (history files, outcomes, costs)"},
        "first_data_steps": {"type": "array", "items": {"type": "string"}},
    }
    tool = llm.tool("propose_business", "Compile the member's business into a HyperC business object.", props,
                    ["name", "market_id", "market_reason", "business_summary", "params", "missing", "first_data_steps"])
    sys_ = ("You compile a member's description of a business they already run into a structured business for P34 "
            "(a model that chooses which deals to take, in what quantity, from a menu of offers, using historical "
            "menus, outcomes and costs). Pick the closest market from the list or 'byom'. Be concrete; do not invent "
            "numbers the member did not give.")
    name, args = llm.pick_action(sys_, f"MARKETS:\n{listing}\n\nMEMBER'S BUSINESS:\n{text}", [tool], source="navigator",
                                 max_tokens=3000)
    if args.get("market_id") not in {m["id"] for m in cat}:
        args["market_id"] = "byom"
    return args
