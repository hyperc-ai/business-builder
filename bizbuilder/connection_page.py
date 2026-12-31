from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import caller, connections, db, vault, vault_business
from . import connect_oauth as O
from . import registration_records as R
from .datastream import _ago

router = APIRouter()

WORDS: dict[str, str] = {
    "title": "Websites your robots have access to",
    "sub": "The app keeps these keys up to date by itself. Your programs read the key under its name.",
    "account": "Account",
    "may": "It may",
    "used": "Used by",
    "works": "Works",
    "renewed": "Works. Renewed {ago}",
    "until": "Works. This key ends on {day}",
    "slow": "Works. {site} gave no new key at the last try. The app asks again by itself",
    "down": "{site} does not answer, and the last key has run out. The app asks again by itself",
    "broken": "{site} does not take the key any more",
    "broken_lives": "{site} gives no new key any more. The key of now works until {when}",
    "ends": "{site} ends this access on {day}. It has to be allowed again before that",
    "job_run": "The agent is getting a new one",
    "job_you": "The agent needs you for the new one",
    "job_review": "{site} is looking at the agent's request for a new one",
    "job_none_yet": "No agent works on it",
    "job_none": "No agent works on it. Programs wait until there is a new one",
    "signs": "Programs read the secret of the app at {site} too: the site wants it with every request",
    "a_test": "Test",
    "a_test_tip": "Asks {site} once whether it takes the key",
    "a_again": "Get it again",
    "a_again_tip": "The agent gets a new key at {site} for the same account. Another account? Disconnect this one first",
    "a_task": "Open the task",
    "a_task_tip": "How far it is, and what is yours to do",
    "a_off": "Disconnect",
    "a_off_tip": "Your robots lose the access to {site}",
    "c_again": "Get the access to {site} again?",
    "c_again_login": ("The agent signs in there with your login “{login}” and gets a new key. It accepts the site's terms for "
                      "programs and presses Allow for what the business needs. It never pays or signs for you."),
    "c_again_agent": ("The agent gets a new key there. It accepts the site's terms for programs and presses Allow for what the "
                      "business needs. It never pays or signs for you."),
    "c_again_member": "You did the steps at {site} yourself. A task shows them to you again, and no agent signs in there.",
    "c_again_keep": "Programs keep the key of now until the new one is there.",
    "c_off": "Disconnect {site}?",
    "c_off_who": "These lose the access to {site}: {who}. Their programs cannot read “{name}” any more.",
    "c_off_all": "All businesses lose the access to {site}. Their programs cannot read “{name}” any more.",
    "c_off_old": "What was saved as “{name}” before comes back.",
    "c_off_stays": "The agent does not get this access again until you ask for it.",
    "s_renews": "{site} gave a new key just now, so the access works",
    "s_again": "The agent gets a new key at {site}",
    "s_again_member": "The steps at {site} are on the task",
    "s_off": "{site} is disconnected",
    "s_off_old": "{site} is disconnected. “{name}” holds again what was saved before",
    "e_gone": "This access is not there any more",
    "e_down": "{site} does not answer now. Try again in a few minutes",
    "e_no_test": "{site} has no page to try this key on",
    "e_job": "The agent is getting a new key at {site} already",
    "e_business": "The business that got this access is gone",
}


def words(key: str, **kw: Any) -> str:
    return WORDS[key].format(**kw)


class No(Exception):
    pass



def for_vault(request: Any, entries: list[dict]) -> tuple[list[dict], dict | None]:
    if not connections.offered():
        return entries, None
    kept = {e["name"]: e.get("scope") for e in entries if e.get("kind") == "connection"}
    entries = [e for e in entries if e.get("kind") != "connection"]
    if connections.owner_refusal(request) is not None:
        return entries, None
    try:
        return entries, card(kept)
    except Exception as e:
        print(f"[connections] the list is not shown: {type(e).__name__}", flush=True)
        return entries, None


def card(scopes: dict[str, str | None] | None = None) -> dict:
    """The card."""
    if scopes is None:
        scopes = {e["name"]: e["scope"] for e in db.q("SELECT name, scope FROM vault WHERE kind='connection'")}
    shown = [r for r in connections.rows("state IN ('ok','broken')") if r["name"] in scopes]
    bs = vault_business._businesses() if shown else []
    return {"title": WORDS["title"], "sub": WORDS["sub"], "words": {k: WORDS[k] for k in ("account", "may", "used")},
            "rows": [_row(r, scopes[r["name"]], bs) for r in sorted(shown, key=lambda r: (r["state"] != "broken", r["site"], r["name"]))]}


def _row(row: dict, scope: str | None, bs: list[dict]) -> dict:
    job, task = _job(row), _task(row)
    tone, line = _line(row, job)
    rights = (O.cards().get(row["site"]) or {}).get("rights") or {}
    return {"id": str(row["id"]), "name": row["name"], "site": row["site"], "account": row["account"], "tone": tone, "line": line,
            "rights": [rights.get(x, x) for x in row["card"].get("scopes") or []],
            "used_by": vault_business.scope_label(scope, bs),
            "notes": [words("signs", site=row["site"])] if row["card"].get("signs") else [],
            "actions": _actions(row, scope, bs, job, task)}


def _task(row: dict) -> dict | None:
    """The app's own open task about this access (connection_ask makes it: one per connection)."""
    return db.q1("SELECT * FROM tasks WHERE ref=? AND status='open' ORDER BY id DESC LIMIT 1", (f"connection:{row['id']}",))


def _job(row: dict) -> dict | None:
    """The open job that gets this access again (not the last seconds of one whose key is here already)."""
    from . import connection_ask
    reg = connection_ask._heals(row)
    return None if not reg or reg["state"] == "finishing" and row["state"] == "ok" else reg


def _line(row: dict, job: dict | None) -> tuple[str, str]:
    """(tone, the state in plain words)."""
    now, site = time.time(), row["site"]
    lives = row["expires_at"] is None or row["expires_at"] > now
    soon = row["state"] == "broken" and row["expires_at"] and row["expires_at"] - connections.SOON_S > now
    if soon:
        tone, said = "bad", [words("broken_lives", site=site, when=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(row["expires_at"])))]
    elif row["state"] == "broken":
        tone, said = "bad", [words("broken", site=site)]
    elif row["fails"]:
        tone, said = "wait", [words("slow" if lives else "down", site=site)]
    elif row["renew_at"] and row["renewed_at"]:
        tone, said = "ok", [words("renewed", ago=_ago(row["renewed_at"], now))]
    else:
        tone, said = "ok", [words("until", day=_day(row["expires_at"])) if row["expires_at"] and not row["fixed"] else WORDS["works"]]
    if row["state"] == "ok" and row["fixed"] and row["ends_at"]:
        said.append(words("ends", site=site, day=_day(row["ends_at"])))
    if job:
        turn = {"waiting": "you", "member": "you", "review": "review"}.get(job["state"], "run")
        tone = {"you": "you", "review": "wait", "run": "run"}[turn]
        said.append(words(f"job_{turn}", site=site))
    elif row["state"] == "broken":
        said.append(WORDS["job_none_yet" if soon else "job_none"])
    return tone, ". ".join(said)


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _renews(row: dict) -> bool:
    """Whether the app could still ask the site for a new key with what it has."""
    try:
        k = connections.keys_of(row)
    except Exception:
        return False
    return bool(k) and O.renewable(row["card"], k)


def _actions(row: dict, scope: str | None, bs: list[dict], job: dict | None, task: dict | None) -> list[dict]:
    """The row's buttons (taskact.js)."""
    site, name, broken = row["site"], row["name"], row["state"] == "broken"

    def act(op: str, label: str, **more: Any) -> dict:
        return {"op": op, "label": WORDS[label], "tip": words(f"{label}_tip", site=site), "path": f"connections/{row['id']}/{op}",
                "body": {}, **more}
    out = []
    tid = (job or {}).get("task_id") or (task or {}).get("id")
    if tid:
        out.append({"op": "task", "label": WORDS["a_task"], "tip": WORDS["a_task_tip"], "main": bool(job), "href": _href(row, tid)})
    if _renews(row) if broken else row["card"].get("test") or row["renew_at"]:
        out.append(act("test", "a_test"))
    if not job:
        from . import connection_ask
        how = words("c_again_member", site=site) if connection_ask._by_hand(row) else \
            (words("c_again_login", login=row["login"]) if row["login"] else WORDS["c_again_agent"]) + connection_ask._stake(site)
        out.append(act("again", "a_again", main=broken, confirm={"title": words("c_again", site=site), "ok": WORDS["a_again"],
                                                                 "text": how if broken else f"{how} {WORDS['c_again_keep']}"}))
    off = [words("c_off_all" if vault.is_all(scope) else "c_off_who", site=site, name=name, who=vault_business.scope_label(scope, bs)),
           *([words("c_off_old", name=name)] if row["old"] else []), WORDS["c_off_stays"]]
    out.append(act("disconnect", "a_off", quiet=True, redraws=bool(row["old"]), confirm={
        "title": words("c_off", site=site), "text": " ".join(off), "ok": WORDS["a_off"], "danger": True}))
    return out


def _href(row: dict, tid: int) -> str:
    return f"#/b/{row['business_id']}/tasks?q={tid}"



def _test(row: dict) -> dict:
    """Whether the site takes the key, found out as a program would meet it: one that has run out is renewed first, one that the site refuses is renewed once."""
    cid, site = row["id"], row["site"]

    def renewed(force: bool = False) -> None:
        got = connections.renew(cid, force=force)
        if not got["ok"]:
            raise No(words({"broken": "broken", "off": "e_gone"}.get(got["state"], "e_down"), site=site))
    renewed(force=row["state"] == "broken" or not connections._lives(row, connections.SOON_S))
    got = connections.test(cid)
    if got["status"] in (401, 403):
        again = connections.refused(row["name"])
        if not again["ok"]:
            raise No(words("broken" if connections.get(cid)["state"] == "broken" else "e_down", site=site))
        got = connections.test(cid)
    if got["ok"] is None:
        row = connections.get(cid)
        if not row["renew_at"]:
            raise No(words("e_no_test", site=site))
        renewed(force=time.time() - float(row["renewed_at"] or 0) > connections.REFUSED_AGAIN_S)
        return {"said": words("s_renews", site=site)}
    if not got["ok"]:
        raise No(got["words"])
    return {"said": got["words"]}


def _again(row: dict) -> dict:
    """The member lets the agent get the access again: their yes for this site, a fresh start for the repairs, and the job, on the connection's own task."""
    from . import connection_ask
    site, b = row["site"], db.business(row["business_id"])
    if not b:
        raise No(WORDS["e_business"])
    if _job(row):
        raise No(words("e_job", site=site))
    mine = connection_ask._by_hand(row)
    try:
        connection_ask.get_again(row, caller.MEMBER, steps="member" if mine else "robot")
    except R.Refused as e:
        raise No(str(e)) from None
    return {"said": words("s_again_member" if mine else "s_again", site=site),
            "link": {"label": WORDS["a_task"], "href": _href(row, (_task(row) or {}).get("id"))}}


def _disconnect(row: dict) -> dict:
    if not connections.disconnect(row["id"]):
        raise No(WORDS["e_gone"])
    return {"said": words("s_off_old" if row["old"] else "s_off", site=row["site"], name=row["name"])}


OPS = {"test": _test, "again": _again, "disconnect": _disconnect}


def _owner(request: Request) -> None:
    """Not offered here: as if these addresses did not exist."""
    if not connections.offered():
        raise HTTPException(404)
    if (why := connections.owner_refusal(request)) is not None:
        raise HTTPException(403, why)


def _answer(out: dict) -> JSONResponse:
    return JSONResponse({**out, "connections": card()}, headers={"Cache-Control": "no-store"})


@router.get("/api/connections", include_in_schema=False)
def connection_list(request: Request):
    _owner(request)
    return _answer({})


@router.get("/api/connections/{cid:int}/{op}", include_in_schema=False)
def connection_op_read(cid: int, op: str):
    """A click only: read, it is an address nobody has."""
    raise HTTPException(404)


@router.post("/api/connections/{cid:int}/{op}", include_in_schema=False)
def connection_op(cid: int, op: str, request: Request):
    """Every button of a row."""
    _owner(request)
    if op not in OPS:
        raise HTTPException(404)
    row = connections.get(cid)
    try:
        if not row or row["state"] not in ("ok", "broken"):
            raise No(WORDS["e_gone"])
        got = OPS[op](row)
    except No as e:
        raise HTTPException(409, {"said": str(e)}) from None
    return _answer({"ok": True, **got})
