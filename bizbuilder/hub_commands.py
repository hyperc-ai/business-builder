from __future__ import annotations

import os
import re
import threading
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException

from . import caller, config, db, events, hub_store, licensing

router = APIRouter()

db.register_schema("""
CREATE TABLE IF NOT EXISTS hub_commands (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL DEFAULT '',
  agent_name TEXT,
  agent_key_id TEXT,
  body TEXT NOT NULL DEFAULT '{}',
  permissions TEXT,
  status TEXT NOT NULL DEFAULT 'taking',
  business_id TEXT,
  intent_id TEXT,
  result TEXT NOT NULL DEFAULT '{}',
  message TEXT,
  reported TEXT,
  reported_at REAL,
  report_note TEXT,
  hub_created_at TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS hub_commands_status ON hub_commands(status, updated_at);
CREATE INDEX IF NOT EXISTS hub_commands_business ON hub_commands(business_id, created_at);
""")

FEATURE = "app_commands"
SETTING = "hub_commands"
EVERY_S = 60
POLL_MAX_S = 3600
STUCK_S = 3600
FOLLOW_GRACE_S = 1800
TAKING_EXPIRE_S = 7 * 86400
OLD_HUB_HOLD_S = 6 * 3600
MAX_PER_PASS = 10
MESSAGE_MAX = 600
STATE = "hub_commands_state"
ENDED = ("done", "failed", "refused")
REPORTED = ("running", *ENDED)
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
_KEY_ID = re.compile(r"[A-Za-z0-9]{1,40}")
NAME_MAX = 120
STEER_MAX = 4000
ANNOUNCE = ("license_check", "version_notes")

WORDS = {
    "label": "Commands from the Market Store",
    "tip": "Robots you attached in the HyperC Market Store — each with the permissions you chose for it there — may "
           "ask this app, through HyperC's hub, to add a store market as a new business (paused unless you allowed "
           "that robot to start what it adds) and to publish one of your businesses. Off: every such command is "
           "refused and the robot is told why. Your agents may switch it off, never on. License checks — HyperC "
           "asking which of your businesses use a license you are listing or giving away — are answered whatever "
           "this says.",
    "hint": "Robots you attached in the HyperC Market Store may add markets (paused unless you allowed starting) and "
            "publish your businesses. Each one is shown here and in your notifications. License checks — HyperC "
            "asking which of your businesses use a license you are listing or giving away — are answered whatever "
            "this says.",
    "hint_no_hub": " HyperC's hub does not send commands yet — the switch applies once it does.",
    "list_title": "The last commands from the Market Store",
    "list_empty": "None yet.",
    "open": "open",
    "open_tip": "Open the business this command added or publishes",
    "agent_on": "Only the member switches commands from the Market Store on (Settings): {who} may switch them off, "
                "never on.",
    "kind_deploy": "Add a market",
    "kind_publish": "Publish a business",
    "kind_other": "“{kind}” (unknown to this app)",
    "st_taking": "Being taken",
    "st_taken": "Being carried out",
    "st_running": "Running",
    "st_done": "Done",
    "st_failed": "Failed",
    "st_refused": "Refused",
    "robot": "your robot “{name}”",
    "robot_unnamed": "your robot without a name",
    "line": "{kind} — {robot} — {status}",
    "line_business": " — “{name}”",
    "off": "The member switched off commands from the Market Store in Settings.",
    "unknown_kind": "This app does not know the command “{kind}” — update Business Builder.",
    "no_permission": "The member has not given this robot the “{permission}” permission in the Market Store.",
    "bad_body": "The command is not valid: {errors}.",
    "bad_market": "market_id must be a market's id from the Market Store",
    "bad_version": "version must be a market version number (1, 2, …)",
    "bad_k": "k must be an unlisted market's link key",
    "bad_name": f"name must be text of at most {NAME_MAX} characters",
    "bad_steer": f"steer must be text of at most {STEER_MAX:,} characters",
    "bad_start": "start must be true or false",
    "bad_business": "business_id must name one of this app's businesses",
    "deployed": "Added “{name}” paused — the member presses Start when they are ready.",
    "deployed_started": "Added “{name}” and started its robot (DATA and RUN on).",
    "no_business": "This app has no business “{bid}”.",
    "not_started": "“{name}” was never started — its publish robot runs only for a business the member started.",
    "paused": "“{name}” is paused (DATA off) — its publish robot can't run until the member resumes it.",
    "terms_hint": "(A robot accepts the publisher terms for the member with terms_version “{version}”.)",
    "notes_hint_robot": "(A robot sends the version's description as `notes`: at least {min} characters about what it "
                        "does or changes.)",
    "publishing": "Publishing “{name}” ({what}) — the app's publish robot packages it now.",
    "published": "Published “{name}” in the HyperC Market Store as v{version}.",
    "submitted": "Submitted “{name}” to HyperC for review — the member follows it on My markets.",
    "submitted_held": "Submitted “{name}” to HyperC — {why}",
    "submitted_changes": "Submitted “{name}” — HyperC asks for changes: {note}",
    "rejected": "HyperC did not publish “{name}”.",
    "rejected_note": "HyperC did not publish “{name}” — its note: {note}",
    "expired": "The publish request for “{name}” expired: the publish robot did not send it within 24 hours.",
    "robot_ended": "The publish robot ended without sending “{name}” to the store ({why}) — ask again.",
    "robot_never": "no publish robot ran",
    "replaced": "The member published “{name}” again themselves — this request was replaced.",
    "gone": "The business was deleted before it was published.",
    "lost": "The app stopped while carrying it out and nothing was added — ask again.",
    "lost_publish": "The app stopped before the publish request was recorded — nothing was sent; ask again.",
    "error": "The app could not carry it out (an error on its side) — ask again later.",
    "robot_ref": "“{name}”",
    "robot_ref_unnamed": "without a name",
    "tell_deployed": "Your robot {robot} (attached in the Market Store) added “{name}” from the Market Store — paused. "
                     "Press Start when you are ready.",
    "tell_deployed_started": "Your robot {robot} (attached in the Market Store) added “{name}” from the Market Store "
                             "and started it — you allowed it to start what it adds.",
    "tell_failed": "Your robot {robot} (attached in the Market Store) asked to {what} — not done: {why}",
    "tell_publishing": "Your robot {robot} (attached in the Market Store) asked to publish “{name}” to the Market Store "
                       "({what}) — the publish robot packages it now.",
    "tell_refused_off": "Your robot {robot} (attached in the Market Store) asked to {what} — refused: commands from the "
                        "Market Store are switched off in Settings.",
    "tell_refused": "Your robot {robot} (attached in the Market Store) asked to {what} — refused: {why}",
    "what_deploy": "add “{name}”",
    "what_publish": "publish “{name}”",
    "what_other": "run the command “{kind}”",
    "stuck_problem": "A command from the Market Store was taken but never finished",
    "stuck_evidence": "{kind} {id} from {robot} was taken {when} and is still “{status}”",
    "stuck_fix": "Found what it did and recorded it: {status} — {message}",
    "stuck_fix_report": "The app finds what it did and reports it to HyperC (never carried out again).",
    "unreported_problem": "HyperC has not taken a command's outcome",
    "unreported_evidence": "{kind} {id} ended “{status}” {when}; HyperC last took “{reported}”{note}",
    "unreported_fix": "Reported to HyperC again now.",
    "unreported_fix_failed": "Reported again now — HyperC did not take it yet; the pass keeps trying every minute.",
    "unreported_fix_report": "The pass reports it to HyperC again every minute.",
    "follow_problem": "A publish asked from the Market Store is followed past its request's life",
    "follow_evidence": "{id} for “{name}” has been running since {when}",
    "follow_fix": "Followed now: {status}.",
    "follow_fix_report": "The pass follows it at its next minute.",
}


def _bg_on() -> bool:
    return os.environ.get("HCB_HUB_COMMANDS", "on").strip().lower() not in ("off", "0", "false", "no")


def on() -> bool:
    """The member's switch: Settings → Commands from the Market Store (on by default)."""
    return bool(db.get_setting(SETTING, True))


def every_s() -> float:
    try:
        v = float(db.get_setting("hub_commands_every_s", EVERY_S))
    except (TypeError, ValueError):
        return float(EVERY_S)
    return v if v > 0 else float(EVERY_S)


def available(ask: bool = True) -> bool:
    """Whether the hub sends commands (`/health.features.app_commands`); `ask=False`: the cached answer only."""
    if ask:
        return hub_store.has(FEATURE)
    v = hub_store.features(ask=False).get(FEATURE)
    return v.strip().lower() not in ("", "off", "0", "false", "no", "none") if isinstance(v, str) else bool(v)


def _state() -> dict:
    st = db.get_setting(STATE, {}) or {}
    return dict(st) if isinstance(st, dict) else {}


_state_lock = threading.Lock()


def _save(**kv: Any) -> dict:
    with _state_lock:
        st = {**_state(), **kv}
        db.set_setting(STATE, st)
        return st


def _install() -> str:
    from . import robot_models
    return robot_models.install()


def check_setting(value: Any, who: dict) -> Any:
    """POST /api/settings for SETTING: the member's consent — an agent (caller.of) may switch it off, never on."""
    if value is True and who["agent"] and not on():
        raise HTTPException(403, WORDS["agent_on"].format(who=who["label"]))
    return value



def _row(cid: str) -> dict | None:
    return db.q1("SELECT * FROM hub_commands WHERE id=?", (cid,))


def _set(cid: str, **fields: Any) -> None:
    for k in ("result", "body"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = db.jdump(fields[k] or {})
    fields["updated_at"] = time.time()
    db.update("hub_commands", "id", cid, fields)


def _body(r: dict) -> dict:
    b = db.jload(r.get("body"), {})
    return b if isinstance(b, dict) else {}


def _perms(r: dict) -> list[str] | None:
    p = db.jload(r.get("permissions"), None) if r.get("permissions") else None
    return [str(x) for x in p] if isinstance(p, list) else None


def _who(r: dict) -> str:
    return caller.hub_robot(r.get("agent_name"))


def _robot_ref(r: dict) -> str:
    return WORDS["robot_ref"].format(name=r["agent_name"]) if r.get("agent_name") else WORDS["robot_ref_unnamed"]


def _clip(s: Any, n: int = MESSAGE_MAX) -> str:
    return " ".join(str(s or "").split())[:n]


def _record(c: dict, now: float) -> dict | None:
    """The command `c` (as the hub lists it) recorded as `taking` — None when it cannot be (no usable id) or a row is there already (never carried out twice)."""
    cid = c.get("id")
    if not isinstance(cid, str) or not _ID.fullmatch(cid):
        return None
    agent = c.get("agent") if isinstance(c.get("agent"), dict) else {}
    key_id = agent.get("key_id") if isinstance(agent.get("key_id"), str) and _KEY_ID.fullmatch(agent["key_id"]) \
        else None
    perms = c.get("permissions")
    row = {"id": cid, "kind": _clip(c.get("kind"), 40), "agent_name": caller.clean_name(agent.get("name")),
           "agent_key_id": key_id, "body": db.jdump(c.get("body") if isinstance(c.get("body"), dict) else {}),
           "permissions": db.jdump([str(p)[:40] for p in perms][:40]) if isinstance(perms, list) else None,
           "status": "taking", "hub_created_at": _clip(c.get("created_at"), 40) or None, "created_at": now,
           "updated_at": now}
    with db._write_lock:
        if _row(cid):
            return None
        db.insert("hub_commands", row)
    return _row(cid)



_AGAIN = (401, 403, 408, 429)


def _headers() -> dict:
    return {"X-HCB-Install": _install(), "X-HCB-Version": config.app_version()}


def _take(r: dict) -> str:
    try:
        hub_store.call("POST", f"/v1/app/commands/{quote(r['id'], safe='')}/take", json={"install_id": _install()},
                       timeout=20, headers=_headers())
    except hub_store.HubDown:
        return "down"
    except hub_store.HubError as e:
        if e.status in _AGAIN or e.status >= 500:
            return "down"
        db.x("DELETE FROM hub_commands WHERE id=? AND status='taking'", (r["id"],))
        return "elsewhere"
    _set(r["id"], status="taken")
    return "ok"


def _report(r: dict | None) -> bool:
    """POST …/status with the row's outcome; True when the hub took it (or will never take it: a 4xx — its code is kept, the review says so)."""
    if not r or r["status"] not in REPORTED or r.get("reported") == r["status"] or not hub_store.key():
        return bool(r) and r.get("reported") == r["status"]
    if r["kind"] == "license_check" and r["status"] == "done":
        with licensing.report_lock(r):
            r = _row(r["id"]) or r
            if r.get("reported") == r["status"]:
                return True
            return _post_status(licensing.fresh_for_report(r))
    return _post_status(r)


def _post_status(r: dict) -> bool:
    body = {"status": r["status"], "message": r.get("message") or "", "result": db.jload(r.get("result"), {}) or {}}
    try:
        hub_store.call("POST", f"/v1/app/commands/{quote(r['id'], safe='')}/status", json=body, timeout=20,
                       headers=_headers())
    except hub_store.HubDown:
        return False
    except hub_store.HubError as e:
        if e.status in _AGAIN or e.status >= 500:
            return False
        _set(r["id"], reported=r["status"], reported_at=time.time(), report_note=(e.code or f"hub_{e.status}")[:40])
        return True
    _set(r["id"], reported=r["status"], reported_at=time.time(), report_note=None)
    return True


def _read() -> tuple[list[dict] | None, str | None]:
    """GET /v1/app/commands — (the commands, None) or (None, why it could not be read)."""
    try:
        d = hub_store.json_of(hub_store.call("GET", "/v1/app/commands",
                                             params={"install_id": _install(), "features": ",".join(ANNOUNCE)},
                                             timeout=20, headers=_headers()))
    except hub_store.HubDown as e:
        return None, "hub_old" if e.missing else "hub_down"
    except hub_store.HubError as e:
        return None, e.code or f"hub_{e.status}"
    poll = d.get("poll_seconds")
    if isinstance(poll, (int, float)) and not isinstance(poll, bool) and poll > 0:
        _save(poll_seconds=min(float(poll), POLL_MAX_S))
    cmds = d.get("commands")
    return ([c for c in cmds if isinstance(c, dict)] if isinstance(cmds, list) else []), None



def _finish(cid: str, status: str, message: str, result: dict | None = None, **fields: Any) -> dict:
    _set(cid, status=status, message=_clip(message), result=result or {}, **fields)
    events.state(None, "hub_commands")
    return _row(cid) or {}


def _tell(r: dict, key: str, *, business_id: str | None = None, level: str = "info", **kw: Any) -> None:
    db.notify(business_id or r.get("business_id"), level, WORDS[key].format(robot=_robot_ref(r), **kw))


def _what(r: dict, name: str | None = None) -> str:
    body = _body(r)
    if r["kind"] == "deploy":
        return WORDS["what_deploy"].format(name=name or _clip(body.get("name"), NAME_MAX) or
                                           _clip(body.get("market_id"), 120) or "?")
    if r["kind"] == "publish":
        b = db.business(str(body.get("business_id") or "")) if isinstance(body.get("business_id"), str) else None
        return WORDS["what_publish"].format(name=name or (b or {}).get("name") or _clip(body.get("business_id"), 80)
                                            or "?")
    if r["kind"] == "license_check":
        root = body.get("root_market_id")
        return licensing.WORDS["what"].format(family=licensing.family_name(root) if isinstance(root, str) and root
                                              else "?")
    return WORDS["what_other"].format(kind=_clip(r["kind"], 40) or "?")


def _refuse(r: dict, why: str, *, off: bool = False) -> dict:
    out = _finish(r["id"], "refused", why)
    if off:
        _tell(out, "tell_refused_off", what=_what(r))
    else:
        _tell(out, "tell_refused", what=_what(r), why=why)
    return out


def _fail(r: dict, why: str, result: dict | None = None, *, name: str | None = None) -> dict:
    out = _finish(r["id"], "failed", why, result)
    _tell(out, "tell_failed", level="warn", what=_what(r, name), why=why)
    return out


def _missing(r: dict, permission: str) -> bool:
    perms = _perms(r)
    return perms is not None and permission not in perms


def _deploy_problems(body: dict) -> list[str]:
    from . import appstore
    errs = []
    mid = body.get("market_id")
    if not isinstance(mid, str) or not appstore._CARD_ID.fullmatch(mid):
        errs.append(WORDS["bad_market"])
    v = body.get("version")
    if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 1):
        errs.append(WORDS["bad_version"])
    k = body.get("k")
    if k is not None and not (isinstance(k, str) and appstore.LINK_KEY.fullmatch(k)):
        errs.append(WORDS["bad_k"])
    n = body.get("name")
    if n is not None and (not isinstance(n, str) or len(n.strip()) > NAME_MAX):
        errs.append(WORDS["bad_name"])
    s = body.get("steer")
    if s is not None and (not isinstance(s, str) or len(s) > STEER_MAX):
        errs.append(WORDS["bad_steer"])
    if body.get("start") is not None and not isinstance(body.get("start"), bool):
        errs.append(WORDS["bad_start"])
    return errs


def _deployed(r: dict, b: dict) -> tuple[str, dict]:
    """(the hub's words, the result) of a business a deploy added."""
    from . import appstore
    started = bool(b.get("started"))
    return (WORDS["deployed_started" if started else "deployed"].format(name=b["name"]),
            {"business_id": b["id"], "name": b["name"], "started": started,
             "version": appstore.installed_version(b["id"])})


def _deploy(r: dict) -> dict:
    from . import appstore, businesses, ops, orchestrator, secretscan
    body = _body(r)
    if _missing(r, "deploy"):
        return _refuse(r, WORDS["no_permission"].format(permission="deploy"))
    errs = _deploy_problems(body)
    if errs:
        return _fail(r, WORDS["bad_body"].format(errors="; ".join(errs)))
    mid = body["market_id"]
    if mid.startswith("byom-"):
        return _fail(r, appstore.LINK_WORDS["byom"])
    full = ops.capacity_refusal()
    if full:
        return _fail(r, full)
    steer = (body.get("steer") or "").strip()
    why = secretscan.refusal(steer, "steer", values=secretscan.own_values()) if steer else None
    if why:
        return _fail(r, why)
    start = body.get("start") is True and not _missing(r, "start")
    name = (body.get("name") or "").strip() or None
    bid = db.new_id("biz")
    _set(r["id"], business_id=bid)
    try:
        b = businesses.create(mid, name=name, door="new", version=body.get("version"), link_key=body.get("k"),
                              bid=bid)
    except appstore.NotEntitled as e:
        _set(r["id"], business_id=None)
        return _fail(r, e.words(), {"code": e.code, "market_id": e.market["id"], "price": e.market["price"]},
                     name=e.market["name"])
    except ValueError as e:
        _set(r["id"], business_id=None)
        return _fail(r, str(e), name=name)
    who = _who(r)
    db.merge_meta(bid, hub_command={"id": r["id"], "kind": "deploy", "by": who, "agent": r.get("agent_name"),
                                    "key_id": r.get("agent_key_id"), "at": time.time()})
    events.system(bid, f"added from the Market Store by {caller.third_person(who)} (command {r['id']})")
    if start:
        orchestrator.start_robot(bid, steer or None, who=who)
    elif steer:
        db.merge_meta(bid, claim_steer={"text": steer, "at": time.time(), "by": who})
    b = db.business(bid) or b
    words, result = _deployed(r, b)
    out = _finish(r["id"], "done", words, result)
    _tell(out, "tell_deployed_started" if result["started"] else "tell_deployed", business_id=bid,
          level="success", name=b["name"])
    return out


def _publish(r: dict) -> dict:
    from . import publishing
    body = _body(r)
    if _missing(r, "publish"):
        return _refuse(r, WORDS["no_permission"].format(permission="publish"))
    bid = body.get("business_id")
    if not isinstance(bid, str) or not bid:
        return _fail(r, WORDS["bad_body"].format(errors=WORDS["bad_business"]))
    b = db.business(bid)
    if not b:
        return _fail(r, WORDS["no_business"].format(bid=_clip(bid, 80)))
    _set(r["id"], business_id=bid)
    if not b["started"] and b["status"] != "archived":
        return _fail(r, WORDS["not_started"].format(name=b["name"]))
    if b["status"] == "paused":
        return _fail(r, WORDS["paused"].format(name=b["name"]))
    who = _who(r)
    requested_by = {"kind": "hub_robot", "name": r.get("agent_name"), "key_id": r.get("agent_key_id"),
                    "command_id": r["id"]}
    try:
        out = publishing.publish_for(b, publishing.command_body(b, body), who, requested_by)
    except publishing.Refused as e:
        return _fail(r, e.words, name=b["name"])
    except publishing.Invalid as e:
        errs = list(e.errors)
        if any(w in errs for w in (publishing.WORDS["terms"], publishing.WORDS["terms_needed"])):
            errs.append(WORDS["terms_hint"].format(version=_terms_version(publishing)))
        notes = str(publishing.WORDS.get("notes_required") or "").split("{", 1)[0]
        if notes and any(isinstance(w, str) and w.startswith(notes) for w in errs):
            errs.append(WORDS["notes_hint_robot"].format(min=_notes_min(publishing)))
        return _fail(r, " ".join(errs), name=b["name"])
    it = out["intent"]
    _set(r["id"], intent_id=it["id"])
    if not out.get("ok"):
        return _fail(r, out.get("detail") or publishing.WORDS["busy"], {"business_id": bid}, name=b["name"])
    what = publishing.prompt_summary(it)
    row = _finish(r["id"], "running", WORDS["publishing"].format(name=b["name"], what=what), {"business_id": bid})
    _tell(row, "tell_publishing", name=b["name"], what=what)
    return row


def _terms_version(publishing: Any) -> str:
    f = getattr(publishing, "terms_version", None)
    return str(f() if callable(f) else publishing.TERMS_VERSION)


def _notes_min(publishing: Any) -> int:
    f = getattr(publishing, "notes_min", None)
    try:
        return int(f() if callable(f) else getattr(publishing, "NOTES_MIN", 20))
    except (TypeError, ValueError):
        return 20


def _license_check(r: dict) -> dict:
    out = licensing.answer(_body(r), command_id=r["id"])
    return _finish(r["id"], out["status"], out["message"], out["result"])


def _execute(r: dict) -> dict:
    """Carry out a command this app has taken (`taken`) — its outcome recorded, never raised."""
    try:
        if r["kind"] == "license_check":
            return _license_check(r)
        if not on():
            return _refuse(r, WORDS["off"], off=True)
        if r["kind"] == "deploy":
            return _deploy(r)
        if r["kind"] == "publish":
            return _publish(r)
        return _refuse(r, WORDS["unknown_kind"].format(kind=_clip(r["kind"], 40) or "?"))
    except Exception as e:
        events.emit("error", f"a command from the Market Store ({r['kind']} {r['id']}) failed: {type(e).__name__}: "
                             f"{str(e)[:300]}")
        cur = _row(r["id"]) or r
        st, msg, res = _recovered(cur)
        return _settle(cur, st, WORDS["error"] if st == "failed" else msg, res)


def _recovered(r: dict) -> tuple[str, str, dict]:
    if r["kind"] == "license_check":
        out = licensing.answer(_body(r), command_id=r["id"])
        return out["status"], out["message"], out["result"]
    if r["kind"] == "deploy":
        b = db.business(r["business_id"]) if r.get("business_id") else None
        if b:
            words, result = _deployed(r, b)
            return "done", words, result
        return "failed", WORDS["lost"], {}
    if r["kind"] == "publish" and r.get("business_id"):
        b = db.business(r["business_id"])
        it = ((b or {}).get("meta") or {}).get("publish_intent")
        if isinstance(it, dict) and (it.get("requested_by") or {}).get("command_id") == r["id"]:
            _set(r["id"], intent_id=it["id"])
            from . import publishing
            return ("running", WORDS["publishing"].format(name=b["name"], what=publishing.prompt_summary(it)),
                    {"business_id": b["id"]})
        return "failed", WORDS["lost_publish"], {"business_id": r["business_id"]}
    return "failed", WORDS["lost"], {}


def _settle(r: dict, status: str, message: str, result: dict) -> dict:
    if r["kind"] == "license_check":
        return _finish(r["id"], status, message, result)
    if status == "failed":
        return _fail(r, message, result)
    out = _finish(r["id"], status, message, result)
    if r["kind"] == "deploy" and result.get("business_id"):
        _tell(out, "tell_deployed_started" if result.get("started") else "tell_deployed",
              business_id=result["business_id"], level="success", name=result.get("name"))
    return out



def _published(b: dict, pub: dict) -> tuple[str, str, dict]:
    """(status, words, result) of the publication a request ended in."""
    from . import publishing
    st = str(pub.get("status") or "submitted")
    res: dict[str, Any] = {"business_id": b["id"], "submission_id": pub.get("id")}
    for k in ("card_id", "version", "permalink"):
        if pub.get(k):
            res[k] = pub[k]
    if st == "rejected":
        note = _clip(pub.get("review_note"), 400)
        return "failed", (WORDS["rejected_note"].format(name=b["name"], note=note) if note else
                          WORDS["rejected"].format(name=b["name"])), res
    if st == "approved" and pub.get("card_id"):
        if not res.get("permalink"):
            url = publishing.hub_page(pub["card_id"])
            if url:
                res["permalink"] = url
        return "done", WORDS["published"].format(name=b["name"], version=pub.get("version") or 1), res
    if st == "changes_requested" and pub.get("review_note"):
        return "done", WORDS["submitted_changes"].format(name=b["name"], note=_clip(pub["review_note"], 400)), res
    if pub.get("held"):
        return "done", WORDS["submitted_held"].format(name=b["name"], why=_clip(pub["held"], 300)), res
    return "done", WORDS["submitted"].format(name=b["name"]), res


def follow(r: dict, now: float | None = None) -> dict:
    from . import publishing
    now = now or time.time()
    b = db.business(r["business_id"]) if r.get("business_id") else None
    if not b:
        return _fail(r, WORDS["gone"])
    meta = b.get("meta") or {}
    pub = meta.get("publication") if isinstance(meta.get("publication"), dict) else None
    it = meta.get("publish_intent") if isinstance(meta.get("publish_intent"), dict) else None
    iid = r.get("intent_id")
    if pub and iid and pub.get("intent_id") == iid and pub.get("id"):
        st, words, res = _published(b, pub)
        return _fail(r, words, res, name=b["name"]) if st == "failed" else _finish(r["id"], st, words, res)
    if not it or it.get("id") != iid:
        return _fail(r, WORDS["replaced"].format(name=b["name"]), {"business_id": b["id"]}, name=b["name"])
    if it.get("used_at"):
        return _finish(r["id"], "done", WORDS["submitted"].format(name=b["name"]),
                       {"business_id": b["id"], "submission_id": it.get("submission")})
    if it.get("expired_at") or now - float(it.get("at") or 0) > publishing.INTENT_TTL_S:
        return _fail(r, WORDS["expired"].format(name=b["name"]), {"business_id": b["id"]}, name=b["name"])
    if it.get("sending_at") or publishing.active_publish(b["id"]):
        return r
    last = db.q1("SELECT status, error, ended_at, created_at FROM runs WHERE business_id=? AND kind='publish' AND "
                 "created_at>=? ORDER BY created_at DESC LIMIT 1", (b["id"], float(it.get("at") or 0) - 5))
    ended = float((last or {}).get("ended_at") or (last or {}).get("created_at") or it.get("at") or now)
    if now - ended < FOLLOW_GRACE_S:
        return r
    why = (f"{last['status']}" + (f": {_clip(last['error'], 200)}" if last.get("error") else "")) if last else \
        WORDS["robot_never"]
    return _fail(r, WORDS["robot_ended"].format(name=b["name"], why=why), {"business_id": b["id"]}, name=b["name"])


def _follow_all(now: float) -> int:
    n = 0
    for r in db.q("SELECT * FROM hub_commands WHERE status='running' AND kind='publish' ORDER BY created_at LIMIT 50"):
        if follow(r, now).get("status") != "running":
            n += 1
    return n



def _due_reports() -> list[dict]:
    return db.q("SELECT * FROM hub_commands WHERE status IN ('running','done','failed','refused') AND "
                "(reported IS NULL OR reported!=status) ORDER BY updated_at LIMIT 50")


_lock = threading.Lock()


def run_pass(now: float | None = None) -> dict:
    if not _lock.acquire(blocking=False):
        return {"did": "busy"}
    try:
        return _pass(now or time.time())
    finally:
        _lock.release()


def _pass(now: float) -> dict:
    _save(last_at=now)
    out: dict[str, Any] = {"followed": _follow_all(now)}
    db.x("DELETE FROM hub_commands WHERE status='taking' AND created_at<?", (now - TAKING_EXPIRE_S,))
    if not hub_store.key():
        return {"did": "idle", "why": "no_key", **out}
    st = _state()
    if float(st.get("held_until") or 0) > now:
        return {"did": "held", "why": st.get("why"), **out}
    if not available():
        return {"did": "idle", "why": "hub_without_commands", **out}
    out["reported"] = sum(1 for r in _due_reports() if _report(r))
    cmds, why = _read()
    if cmds is None:
        if why != "hub_down":
            _save(held_until=now + OLD_HUB_HOLD_S, why=why)
        return {"did": "held", "why": why, **out}
    _save(held_until=None, why=None, read_at=now)
    done = 0
    pending = db.q("SELECT * FROM hub_commands WHERE status='taking' ORDER BY created_at LIMIT ?", (MAX_PER_PASS,))
    for c in cmds:
        if len(pending) >= MAX_PER_PASS:
            break
        r = _record(c, now)
        if r is not None:
            pending.append(r)
    for r in pending:
        if _take(r) != "ok":
            continue
        r = _execute(_row(r["id"]) or r)
        _report(_row(r["id"]) if r.get("id") else None)
        done += 1
    _save(last={"listed": len(cmds), "carried_out": done})
    return {"did": "read", "listed": len(cmds), "carried_out": done, **out}


_bg: dict[str, Any] = {"thread": None, "last": 0.0}


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        events.emit("error", f"commands from the Market Store failed: {type(e).__name__}: {str(e)[:300]}")


def tick() -> None:
    """ops.tick: a pass every `hub_commands_every_s` (the hub's poll_seconds when longer) in a background thread."""
    if not _bg_on():
        return
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    now = time.time()
    poll = _state().get("poll_seconds")
    gap = max(every_s(), float(poll) if isinstance(poll, (int, float)) and not isinstance(poll, bool) else 0.0)
    if now - _bg["last"] < gap:
        return
    _bg["last"] = now
    _bg["thread"] = threading.Thread(target=_pass_guarded, daemon=True, name="hub-commands")
    _bg["thread"].start()



def _kind_label(r: dict) -> str:
    if r["kind"] == "license_check":
        return licensing.WORDS["kind"]
    return WORDS.get(f"kind_{r['kind']}") or WORDS["kind_other"].format(kind=_clip(r["kind"], 40) or "?")


def row_view(r: dict, names: dict | None = None) -> dict:
    names = names if names is not None else {}
    kind = _kind_label(r)
    if r["kind"] == "license_check":
        robot = licensing.WORDS["who"]
    else:
        robot = WORDS["robot"].format(name=r["agent_name"]) if r.get("agent_name") else WORDS["robot_unnamed"]
    status = WORDS.get(f"st_{r['status']}") or r["status"]
    bname = names.get(r.get("business_id")) if r.get("business_id") else None
    return {"id": r["id"], "kind": r["kind"], "kind_label": kind, "robot": robot,
            "agent": {"name": r.get("agent_name"), "key_id": r.get("agent_key_id")},
            "status": r["status"], "status_label": status, "message": r.get("message") or "",
            "business_id": r.get("business_id") if bname else None, "business": bname,
            "result": db.jload(r.get("result"), {}) or {}, "reported": r.get("reported") == r["status"],
            "created_at": r["created_at"], "at": r["updated_at"],
            "line": WORDS["line"].format(kind=kind, robot=robot, status=status)
                    + (WORDS["line_business"].format(name=bname) if bname else "")}


def recent(limit: int = 8, status: str | None = None) -> list[dict]:
    limit = max(1, min(int(limit or 8), 100))
    rows = db.q("SELECT * FROM hub_commands WHERE status!='taking'" + (" AND status=?" if status else "")
                + " ORDER BY created_at DESC LIMIT ?", ((status, limit) if status else (limit,)))
    ids = sorted({r["business_id"] for r in rows if r.get("business_id")})
    names = {x["id"]: x["name"] for x in db.q(f"SELECT id, name FROM businesses WHERE id IN "
                                              f"({','.join('?' * len(ids))})", ids)} if ids else {}
    return [row_view(r, names) for r in rows]


def switch_words() -> dict:
    """The Settings switch's words (app.SETTINGS_TIPS): label, tip, hint — the hint says when the hub sends none."""
    return {"label": WORDS["label"], "tip": WORDS["tip"],
            "hint": WORDS["hint"] + ("" if available(ask=False) else WORDS["hint_no_hub"])}


def recent_view() -> dict:
    """Settings' list of the last commands under the switch (GET /api/settings `hub_commands_recent`)."""
    return {"title": WORDS["list_title"], "empty": WORDS["list_empty"], "open": WORDS["open"],
            "open_tip": WORDS["open_tip"], "rows": recent(8)}


def _when(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts)))
    except (TypeError, ValueError):
        return "—"


def _review_kind(r: dict) -> str:
    return licensing.WORDS["kind"] if r["kind"] == "license_check" else WORDS.get(f"kind_{r['kind']}") or r["kind"]


def review(now: float, apply: bool) -> list[dict]:
    out = []
    for r in db.q("SELECT * FROM hub_commands WHERE status='taken' AND updated_at<? ORDER BY created_at LIMIT 50",
                  (now - STUCK_S,)):
        kind = _review_kind(r)
        who = licensing.WORDS["who"] if r["kind"] == "license_check" else _robot_ref(r)
        ev = WORDS["stuck_evidence"].format(kind=kind, id=r["id"], robot=who, when=_when(r["updated_at"]),
                                            status=r["status"])
        fix = WORDS["stuck_fix_report"]
        if apply:
            st, msg, res = _recovered(r)
            _report(_settle(r, st, msg, res))
            fix = WORDS["stuck_fix"].format(status=st, message=msg)
        out.append({"check": "hub_command_stuck", "problem": WORDS["stuck_problem"], "evidence": ev, "fix": fix,
                    "applied": apply})
    for r in _due_reports():
        if float(r["updated_at"] or 0) >= now - STUCK_S:
            continue
        kind = _review_kind(r)
        ev = WORDS["unreported_evidence"].format(kind=kind, id=r["id"], status=r["status"], when=_when(r["updated_at"]),
                                                 reported=r.get("reported") or "nothing",
                                                 note=f" ({r['report_note']})" if r.get("report_note") else "")
        applied, fix = False, WORDS["unreported_fix_report"]
        if apply:
            applied = _report(r)
            fix = WORDS["unreported_fix"] if applied else WORDS["unreported_fix_failed"]
        out.append({"check": "hub_command_unreported", "problem": WORDS["unreported_problem"], "evidence": ev,
                    "fix": fix, "applied": applied})
    from . import publishing
    for r in db.q("SELECT * FROM hub_commands WHERE status='running' AND kind='publish' AND created_at<? LIMIT 50",
                  (now - publishing.INTENT_TTL_S - STUCK_S,)):
        b = db.business(r["business_id"]) if r.get("business_id") else None
        ev = WORDS["follow_evidence"].format(id=r["id"], name=(b or {}).get("name") or r.get("business_id"),
                                             when=_when(r["created_at"]))
        fix = WORDS["follow_fix_report"]
        if apply:
            row = follow(r, now)
            _report(row)
            fix = WORDS["follow_fix"].format(status=row.get("status"))
        out.append({"check": "hub_command_followed_long", "problem": WORDS["follow_problem"], "evidence": ev,
                    "fix": fix, "applied": apply})
    return out


def screen(b: dict) -> dict | None:
    """screen.hub_commands: the business's commands from the Market Store, newest first (≤ 5) — None without any."""
    rows = db.q("SELECT * FROM hub_commands WHERE business_id=? ORDER BY created_at DESC LIMIT 5", (b["id"],))
    if not rows:
        return None
    now = time.time()
    return {"commands": [{"id": r["id"], "kind": r["kind"], "status": r["status"], "robot": r.get("agent_name"),
                          "age_s": int(now - float(r["created_at"])), "message": (r.get("message") or "")[:200],
                          "reported": r.get("reported") == r["status"]} for r in rows]}


def install_view() -> dict:
    """The snapshot's install.hub_commands: the member's switch, whether the hub sends commands, the open ones."""
    n = db.q1("SELECT SUM(status IN ('taking','taken')) taken, SUM(status='running') running FROM hub_commands") or {}
    return {"on": on(), "hub_sends": available(ask=False), "taken": int(n.get("taken") or 0),
            "running": int(n.get("running") or 0)}


@router.get("/api/hub-commands")
def get_hub_commands(limit: int = 20, status: str | None = None):
    """The last commands from the Market Store in the app's words (the member and agents: read only)."""
    if status is not None and status not in ("taken", "running", *ENDED):
        raise HTTPException(422, "status must be one of taken, running, done, failed, refused")
    return {"on": on(), "hub_sends": available(ask=False), "label": WORDS["label"], "hint": WORDS["hint"],
            "commands": recent(limit, status)}
