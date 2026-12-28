from __future__ import annotations

import os
import pwd
import signal
import threading
import time
from typing import Any

from fastapi import HTTPException

from . import caller, config, db, events, resources

PROC = "/proc"
CPU_WINDOW_S = 0.4
CPU_STALE_S = 120.0
CACHE_S = 1.5
STOP_WAIT_S = 2.0
CMD_MAX = 2000
PF_KTHREAD = 0x00200000
TELL_MODES = ("note", "steer")
TELL_MAX = 4000
ENV_KEYS = (b"HCB_BUSINESS", b"HCB_RUN", b"HCB_SCRIPT")

try:
    CLK = os.sysconf("SC_CLK_TCK")
    PAGE = os.sysconf("SC_PAGE_SIZE")
except (AttributeError, ValueError, OSError):
    CLK, PAGE = 100, 4096

STATE_WORDS = {"R": "running", "S": "sleeping", "D": "waiting on disk", "Z": "ended (zombie)", "T": "stopped",
               "t": "being traced", "I": "idle", "X": "dead", "P": "parked", "W": "paging"}

OP_WORDS = {"collector": "Collector “{name}”", "monitor": "Monitor “{name}”", "robot": "Robot's command “{name}”",
            "p34": "P34 request", "p34_build": "P34 request assembly", "profile": "Data profile",
            "pack": "Data pack", "service": "Service “{name}”"}
WORDS = {
    "app": "This app",
    "app_detail": "The Business Builder app itself — everything else it runs is listed under it.",
    "helper": "This app (helper)",
    "helper_mod": "This app ({mod})",
    "helper_detail": "Started by the app for its own work.",
    "robot": "Robot · {run}",
    "robot_detail": "Started by the robot step “{run}”{of}, which is running now.",
    "robot_root_detail": "The robot itself, working on the step “{run}”{of}. Stopping it ends that step.",
    "left": "Left running · {run}",
    "left_detail": "Started by the robot step “{run}”{of}, which ended {ago} — it was left running.",
    "run_unknown": "a robot step",
    "chat": "Business chat",
    "chat_detail": "A turn of the Business chat{of}: stopping it ends the turn (the chat offers Retry).",
    "bot": "HyperC Bot",
    "bot_detail": "HyperC Bot's deep mode, working on your chat with it.",
    "bot_browser": "HyperC Bot's browser",
    "op_detail": "{what}{of}, running under the app's memory turns (Memory-heavy work below).",
    "script_detail": "{what}{of}, started by the app on its schedule.",
    "browser": "Browser",
    "browser_detail": "The browser of {biz}, on this machine.",
    "exit": "Exit service",
    "exit_detail": "The exit service of {biz}: it sells and reprices what the business holds.",
    "service_detail": "One of your own services ({name}).",
    "terminal": "Terminal · {what}",
    "terminal_detail": "A terminal the app opened ({what}).",
    "business": "Business work",
    "business_detail": "Started for {biz} (its environment names it), by no robot step the app knows.",
    "other": "Not started by the app",
    "other_detail": "Not started by the app or its robots — yours, or the system's — run by {user}.",
    "of": " of {biz}",
    "no_stop_app": "This is the app itself — restart the app instead.",
    "no_stop_ancestor": "The app runs under this process: stopping it would stop the app.",
    "no_stop_init": "The first process of this machine — never stopped from here.",
    "no_stop_user": "It runs as {user}, not as this app's user ({me}): not the app's to stop.",
    "no_stop_other": "Not started by the app or its robots — stop it where it was started (on a workspace: its "
                     "gateway, your link to this app, or the system's).",
    "no_stop_app_group": "Part of the app itself (it runs in the app's own process group: the browsers' driver, a "
                         "check of the app's) — restart the app instead.",
    "member_only": "The process list is the member's own (a chat's or HyperC Bot's words are in its command lines) "
                   "— {who} cannot read it.",
    "draft": "I stopped process {pid} `{cmd}` ({label}): it used {mem} of memory and {cpu} CPU after running for "
             "{age}. Find out why it ran like that and fix it so it does not happen again — and tell me what you "
             "changed.",
}

_lock = threading.Lock()
_prev: dict[tuple[int, int], tuple[int, float]] = {}
_prev_at = [0.0]
_cache: dict[str, Any] = {"at": 0.0, "rows": None, "meta": None}
_cmd_cache: dict[tuple[int, int], str] = {}
_users: dict[int, str] = {}



def _read(path: str) -> bytes | None:
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def stat_of(proc: str, pid: int) -> dict | None:
    """The fields of /proc/<pid>/stat the manager uses; None when the process is gone."""
    raw = _read(f"{proc}/{pid}/stat")
    if not raw:
        return None
    s = raw.decode("utf-8", "replace")
    r = s.rfind(")")
    if r < 0:
        return None
    f = s[r + 2:].split()
    try:
        return {"comm": s[s.find("(") + 1:r], "state": f[0], "ppid": int(f[1]), "pgid": int(f[2]),
                "flags": int(f[6]), "ticks": int(f[11]) + int(f[12]), "threads": int(f[17]),
                "start": int(f[19]), "rss_pages": int(f[21])}
    except (IndexError, ValueError):
        return None


def status_of(proc: str, pid: int) -> dict:
    """uid, VmRSS and VmSwap (bytes) from /proc/<pid>/status ({} when it is gone)."""
    out: dict[str, int] = {}
    for line in (_read(f"{proc}/{pid}/status") or b"").decode("utf-8", "replace").splitlines():
        k, _, rest = line.partition(":")
        f = rest.split()
        if not f:
            continue
        try:
            if k == "Uid":
                out["uid"] = int(f[0])
            elif k in ("VmRSS", "VmSwap"):
                out[k] = int(f[0]) * 1024
        except ValueError:
            pass
    return out


def cmdline_of(proc: str, pid: int) -> list[str]:
    return [a for a in (_read(f"{proc}/{pid}/cmdline") or b"").decode("utf-8", "replace").split("\0") if a]


def env_of(proc: str, pid: int) -> dict[str, str]:
    """HCB_BUSINESS / HCB_RUN / HCB_SCRIPT of a process's environment — never anything else of it ({} when it cannot be read: another user's process)."""
    out: dict[str, str] = {}
    for item in (_read(f"{proc}/{pid}/environ") or b"").split(b"\0"):
        k, eq, v = item.partition(b"=")
        if eq and k in ENV_KEYS:
            out[k.decode()] = v.decode("utf-8", "replace")[:200]
    return out


def boot_time(proc: str) -> float:
    for line in (_read(f"{proc}/stat") or b"").decode().splitlines():
        if line.startswith("btime "):
            try:
                return float(line.split()[1])
            except (IndexError, ValueError):
                break
    return time.time() - time.monotonic()


def user_name(uid: int | None) -> str:
    if uid is None:
        return "?"
    if uid not in _users:
        try:
            _users[uid] = pwd.getpwuid(uid).pw_name
        except (KeyError, OSError):
            _users[uid] = str(uid)
    return _users[uid]


def _pids(proc: str) -> list[int]:
    try:
        return [int(n) for n in os.listdir(proc) if n.isdigit()]
    except OSError:
        return []


def _ticks_all(proc: str) -> dict[tuple[int, int], int]:
    out = {}
    for pid in _pids(proc):
        st = stat_of(proc, pid)
        if st:
            out[(pid, st["start"])] = st["ticks"]
    return out


def _kids(table: dict[int, dict]) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    for pid, r in table.items():
        out.setdefault(r["ppid"], []).append(pid)
    return out


def _tree(kids: dict[int, list[int]], root: int) -> set[int]:
    """`root` and every descendant of it."""
    out, stack = {root}, [root]
    while stack:
        for c in kids.get(stack.pop(), ()):
            if c not in out:
                out.add(c)
                stack.append(c)
    return out


def _ancestors(table: dict[int, dict], pid: int) -> set[int]:
    out: set[int] = set()
    p = (table.get(pid) or {}).get("ppid")
    while p and p not in out:
        out.add(p)
        p = (table.get(p) or {}).get("ppid")
    return out


def _scrubbed(key: tuple[int, int], argv: list[str]) -> str:
    hit = _cmd_cache.get(key)
    if hit is not None:
        return hit
    from . import vault
    text = " ".join(argv)[:CMD_MAX]
    try:
        text = vault.scrub(text)
    except Exception:
        text = "(hidden: the app could not check it for secrets)"
    if len(_cmd_cache) > 5000:
        _cmd_cache.clear()
    _cmd_cache[key] = text
    return text



def _live_context() -> dict:
    """What the app records about the processes it runs, read under each module's own lock (the tests give their own dict to `attribute`)."""
    from . import codex_runner, execution, ram, terminal, ugs
    with ram._lock:
        ops = [{"pgid": o.pgid, "kind": o.kind, "name": o.name, "business_id": o.business_id, "run_id": o.run_id}
               for o in ram._ops.values() if o.pgid]
    with codex_runner._lock:
        robots = {rid: p.pid for rid, p in codex_runner._procs.items() if p.poll() is None}
    exits = {bid: p["proc"].pid for bid, p in list(execution._procs.items()) if p.get("proc")}
    services = {local: p["proc"].pid for local, p in list(ugs._procs.items()) if p.get("proc")}
    terms = {}
    for s in list(terminal._sessions.values()):
        proc = getattr(s, "proc", None)
        if proc is not None and getattr(s, "alive", False):
            terms[proc.pid] = " ".join(x for x in (getattr(s, "runtime", ""), getattr(s, "purpose", "")) if x) \
                or "terminal"
    return {"app": os.getpid(), "ops": ops, "robots": robots, "exits": exits, "services": services,
            "terminals": terms, "browser_root": str(config.HOME / "browser")}


def _runs(ids: set[str]) -> dict[str, dict]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    return {r["id"]: r for r in db.q(f"SELECT id, business_id, title, kind, status, ended_at, role, "
                                     f"json_extract(CASE WHEN json_valid(meta) THEN meta END, '$.chat.business_id') "
                                     f"AS chat_business FROM runs WHERE id IN ({marks})", list(ids))}


def _names() -> dict[str, dict]:
    return {b["id"]: b for b in db.businesses()}


def attribute(table: dict[int, dict], ctx: dict, *, env=None, argv=None, runs=None, businesses=None,
              now: float | None = None) -> dict[int, dict]:
    now = time.time() if now is None else now
    kids = _kids(table)
    owner: dict[int, dict] = {}
    pending_runs: set[str] = set(ctx.get("robots") or ()) | {o.get("run_id") for o in ctx.get("ops") or ()}
    envs: dict[int, dict] = {}
    app = ctx.get("app")
    app_tree = _tree(kids, app) if app in table else set()

    def claim(pids, o):
        for p in pids:
            if p in table and p not in owner:
                owner[p] = o

    def group(pgid):
        members = {p for p, r in table.items() if r["pgid"] == pgid} | ({pgid} if pgid in table else set())
        out: set[int] = set()
        for m in members:
            out |= _tree(kids, m)
        return out

    if app in table:
        owner[app] = {"kind": "app"}
    for bid, pid in (ctx.get("exits") or {}).items():
        claim(_tree(kids, pid), {"kind": "exit", "business_id": bid})
    for local, pid in (ctx.get("services") or {}).items():
        claim(_tree(kids, pid), {"kind": "op", "op": "service", "name": local, "business_id": None})
    for o in ctx.get("ops") or ():
        claim(group(o["pgid"]), {"kind": "op", "op": o["kind"], "name": o["name"], "business_id": o["business_id"],
                                 "run_id": o.get("run_id")})
    for pid, what in (ctx.get("terminals") or {}).items():
        claim(_tree(kids, pid), {"kind": "terminal", "what": what})
    if argv is not None and ctx.get("browser_root"):
        on_profile = resources.browser_profile_re(ctx["browser_root"])
        for pid in sorted(app_tree):
            if pid in owner:
                continue
            m = on_profile.search(" ".join(argv(pid)))
            if m:
                claim(_tree(kids, pid), {"kind": "browser", "business_id": m.group(1)})
    for rid, pid in (ctx.get("robots") or {}).items():
        if pid in table:
            claim({pid}, {"kind": "robot", "run_id": rid, "root": True})
            claim(group(pid), {"kind": "robot", "run_id": rid})
    if env is not None:
        for pid in table:
            if pid in owner or pid == app:
                continue
            e = env(pid)
            if e:
                envs[pid] = e
                if e.get("HCB_RUN"):
                    pending_runs.add(e["HCB_RUN"])
    rows = runs(pending_runs) if runs is not None else {}
    for pid, e in envs.items():
        script, rid, bid = e.get("HCB_SCRIPT") or "", e.get("HCB_RUN") or "", e.get("HCB_BUSINESS") or ""
        table_, _, name = script.partition(":")
        if table_ in ("collectors", "monitors") and name:
            owner[pid] = {"kind": "script", "op": table_[:-1], "name": name, "business_id": bid or None}
        elif table_ == "exit":
            owner[pid] = {"kind": "exit", "business_id": name or bid or None}
        elif rid and rid in rows and rows[rid]["kind"] != "scheduler":
            run = rows[rid]
            owner[pid] = {"kind": "robot", "run_id": rid, "business_id": run["business_id"] or bid or None,
                          "via_env": True}
        elif bid:
            owner[pid] = {"kind": "business", "business_id": bid}
    for pid in app_tree:
        owner.setdefault(pid, {"kind": "helper"})
    for pid in table:
        owner.setdefault(pid, {"kind": "other"})
    biz = businesses if businesses is not None else {}
    out = {}
    for pid, o in owner.items():
        out[pid] = _words(o, rows, biz, pid, table[pid], argv, now)
    return out


def _words(o: dict, rows: dict, biz: dict, pid: int, row: dict, argv, now: float) -> dict:
    kind = o["kind"]
    run = rows.get(o.get("run_id") or "") if o.get("run_id") else None
    private = kind == "robot" and (run or {}).get("role") in ("biz_chat", "bot_codex")
    bid = o.get("business_id") or (run or {}).get("business_id") or (run or {}).get("chat_business")
    if kind == "browser" and bid == "bot":
        bid = None
    b = biz.get(bid) if bid else None
    bname = (b or {}).get("name") or ("" if not bid else bid)
    of = WORDS["of"].format(biz=bname) if bname else ""
    title = (run or {}).get("title") or WORDS["run_unknown"]
    out: dict[str, Any] = {"kind": kind, "business_id": bid or None, "business": bname or None,
                           "run_id": o.get("run_id"), "left": False}
    if private:
        chat = run["role"] == "biz_chat"
        out.update(private=True, root=bool(o.get("root")), left=False,
                   label=WORDS["chat"] if chat else WORDS["bot"],
                   detail=WORDS["chat_detail"].format(of=of) if chat else WORDS["bot_detail"])
        out["can_tell"] = False
        return out
    if kind == "app":
        out.update(label=WORDS["app"], detail=WORDS["app_detail"])
    elif kind == "helper":
        mod = next((a.split(".", 1)[1] for a in (argv(pid) if argv else []) if a.startswith("bizbuilder.")), "")
        out.update(label=WORDS["helper_mod"].format(mod=mod.replace("_child", "")) if mod else WORDS["helper"],
                   detail=WORDS["helper_detail"])
    elif kind == "robot":
        ended = bool(o.get("via_env") and run) and run["status"] in ("done", "failed", "stopped", "interrupted")
        if ended:
            ago = _ago(now - (run.get("ended_at") or now))
            out.update(kind="left", left=True, label=WORDS["left"].format(run=title),
                       detail=WORDS["left_detail"].format(run=title, of=of, ago=ago))
        else:
            out.update(label=WORDS["robot"].format(run=title),
                       detail=WORDS["robot_root_detail" if o.get("root") else "robot_detail"].format(run=title, of=of))
        out["root"] = bool(o.get("root"))
    elif kind in ("op", "script"):
        what = OP_WORDS.get(o["op"], "{name}").format(name=o.get("name") or "")
        out.update(kind=o["op"] if o["op"] in ("collector", "monitor", "service", "robot") else "op", label=what,
                   detail=(WORDS["service_detail"].format(name=o.get("name")) if o["op"] == "service" else
                           WORDS["op_detail" if kind == "op" else "script_detail"].format(what=what, of=of)))
    elif kind == "browser":
        out.update(label=WORDS["browser"] if bid else WORDS["bot_browser"],
                   detail=WORDS["browser_detail"].format(biz=bname or "a business") if bid else WORDS["bot_browser"])
    elif kind == "exit":
        out.update(label=WORDS["exit"], detail=WORDS["exit_detail"].format(biz=bname or "a business"))
    elif kind == "terminal":
        out.update(label=WORDS["terminal"].format(what=o.get("what")),
                   detail=WORDS["terminal_detail"].format(what=o.get("what")))
    elif kind == "business":
        out.update(label=WORDS["business"], detail=WORDS["business_detail"].format(biz=bname or "a business"))
    else:
        out.update(label=WORDS["other"], detail=WORDS["other_detail"].format(user=user_name(row.get("uid"))))
    out["can_tell"] = bool(b) and b.get("status") != "archived"
    return out


def _ago(s: float) -> str:
    s = max(0, int(s))
    if s < 90:
        return f"{s} s ago"
    if s < 5400:
        return f"{round(s / 60)} min ago"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h ago"
    return f"{round(s / 86400)} days ago"


def _age(s: float) -> str:
    s = max(0, int(s))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60} min"
    return f"{s // 86400} d {s % 86400 // 3600} h"



def _refusal(pid: int, r: dict, table: dict, app: int, me: int, kind: str | None = None,
             app_pgid: int | None = None) -> str | None:
    if pid <= 1:
        return WORDS["no_stop_init"]
    if pid == app:
        return WORDS["no_stop_app"]
    if pid in _ancestors(table, app):
        return WORDS["no_stop_ancestor"]
    if me != 0 and r.get("uid") is not None and r["uid"] != me:
        return WORDS["no_stop_user"].format(user=user_name(r["uid"]), me=user_name(me))
    if kind == "other":
        return WORDS["no_stop_other"]
    if kind == "helper" and app_pgid and r.get("pgid") == app_pgid:
        return WORDS["no_stop_app_group"]
    return None


def listing(proc: str | None = None, ctx: dict | None = None, *, fresh: bool = False) -> tuple[list[dict], dict]:
    """(rows, meta) — every process but the kernel's threads, with who started it."""
    proc = proc or PROC
    with _lock:
        if not fresh and ctx is None and _cache["rows"] is not None and time.monotonic() - _cache["at"] < CACHE_S:
            return _cache["rows"], _cache["meta"]
        mono = time.monotonic()
        if not _prev or mono - _prev_at[0] > CPU_STALE_S:
            _prev.clear()
            _prev.update({k: (t, mono) for k, t in _ticks_all(proc).items()})
            time.sleep(CPU_WINDOW_S)
            mono = time.monotonic()
        table: dict[int, dict] = {}
        for pid in _pids(proc):
            st = stat_of(proc, pid)
            if not st or st["flags"] & PF_KTHREAD:
                continue
            st.update(status_of(proc, pid))
            st["pid"] = pid
            table[pid] = st
        argv_cache: dict[int, list[str]] = {}

        def argv(pid):
            if pid not in argv_cache:
                argv_cache[pid] = cmdline_of(proc, pid)
            return argv_cache[pid]

        live = ctx if ctx is not None else _live_context()
        owners = attribute(table, live, env=lambda p: env_of(proc, p), argv=argv, runs=_runs, businesses=_names())
        btime, now, me, app = boot_time(proc), time.time(), os.geteuid(), live.get("app") or os.getpid()
        kids = _kids(table)
        app_pgid = (table.get(app) or {}).get("pgid")
        nxt: dict[tuple[int, int], tuple[int, float]] = {}
        rows = []
        for pid, r in table.items():
            key = (pid, r["start"])
            prev = _prev.get(key)
            nxt[key] = (r["ticks"], mono)
            cpu = None
            if prev and mono - prev[1] >= 0.05:
                cpu = max(0.0, (r["ticks"] - prev[0]) / CLK / (mono - prev[1]) * 100.0)
            started = btime + r["start"] / CLK
            rss = r.get("VmRSS", r["rss_pages"] * PAGE)
            swap = r.get("VmSwap", 0)
            av = argv(pid)
            why = _refusal(pid, r, table, app, me, owners[pid]["kind"], app_pgid)
            rows.append({
                "pid": pid, "ppid": r["ppid"], "pgid": r["pgid"], "name": r["comm"],
                "cmd": _scrubbed(key, av) if av else f"[{r['comm']}]",
                "state": r["state"], "state_words": STATE_WORDS.get(r["state"], r["state"]),
                "threads": r["threads"], "cpu": None if cpu is None else round(cpu, 1),
                "cpu_time": round(r["ticks"] / CLK, 2), "rss": rss, "swap": swap, "mem": rss + swap,
                "started": round(started, 1), "age": max(0.0, now - started), "start_ticks": r["start"],
                "uid": r.get("uid"), "user": user_name(r.get("uid")), "owner": owners[pid],
                "children": len(kids.get(pid, ())), "descendants": len(_tree(kids, pid)) - 1,
                "can_stop": why is None, "stop_refusal": why})
        _prev.clear()
        _prev.update(nxt)
        _prev_at[0] = mono
        meta = {"sampled_at": now, "me": user_name(me), "app_pid": app,
                "cores": os.cpu_count(), "clk": CLK}
        if ctx is None:
            _cache.update(at=time.monotonic(), rows=rows, meta=meta)
        return rows, meta


def draft(row: dict) -> str:
    """The prefilled word to the robot about a process the member stops (they edit it)."""
    cmd = " ".join(row["cmd"].split())
    cmd = cmd if len(cmd) <= 160 else cmd[:157] + "…"
    return WORDS["draft"].format(pid=row["pid"], cmd=cmd, label=row["owner"]["label"],
                                 mem=resources.fmt_bytes(row["mem"]),
                                 cpu="—" if row["cpu"] is None else f"{row['cpu']:.0f}%", age=_age(row["age"]))


def member_only(request: Any) -> None:
    from . import app_access
    c = caller.of(request)
    if c["agent"] or app_access.viewer(request)["guest"]:
        raise HTTPException(403, WORDS["member_only"].format(who=c["label"] if c["agent"] else "a guest"))


def view(scope: str = "app", proc: str | None = None, ctx: dict | None = None) -> dict:
    """GET /api/ops/processes: `scope` app — what the app and its robots started (and the app's own processes); all — every process."""
    rows, meta = listing(proc, ctx)
    mine = [r for r in rows if r["owner"]["kind"] != "other"]
    shown = mine if scope != "all" else rows

    def tot(rs):
        return {"processes": len(rs), "threads": sum(r["threads"] for r in rs),
                "cpu": round(sum(r["cpu"] or 0 for r in rs), 1), "mem": sum(r["mem"] for r in rs)}
    out_rows = []
    for r in shown:
        x = dict(r)
        if x["owner"].get("can_tell"):
            x["tell_draft"] = draft(r)
        out_rows.append(x)
    return {**meta, "scope": "all" if scope == "all" else "app", "rows": out_rows,
            "totals": {"shown": tot(shown), "app": tot(mine), "all": tot(rows)}}



def _alive(proc: str, pid: int, start: int) -> bool:
    st = stat_of(proc, pid)
    return bool(st) and st["start"] == start and st["state"] not in ("Z", "X")


def _tell_check(row: dict, tell: dict | None) -> tuple[str, str] | None:
    if not tell:
        return None
    if not isinstance(tell, dict):
        raise HTTPException(422, "tell: {\"mode\": \"note\" | \"steer\", \"text\": \"…\"}")
    mode = tell.get("mode")
    if mode in (None, "", "none"):
        return None
    if mode not in TELL_MODES:
        raise HTTPException(422, "tell.mode: note (the robot reads it at its next step) or steer (it acts on it now)")
    text = str(tell.get("text") or "").strip()
    if not text:
        raise HTTPException(422, "tell.text: the words for the robot are empty")
    if len(text) > TELL_MAX:
        raise HTTPException(422, f"tell.text: at most {TELL_MAX:,} characters")
    if not row["owner"].get("can_tell"):
        raise HTTPException(409, "No business's robot started this process — there is no robot to tell.")
    from . import app as _app, archive
    b = db.business(row["owner"]["business_id"])
    if not b:
        raise HTTPException(409, "The business that started this process is gone.")
    archive.refuse_if_archived(b)
    _app._refuse_secret(text=text)
    return mode, text


def _tell(row: dict, mode: str, text: str, who: str) -> dict:
    from . import orchestrator, watch
    b = db.business(row["owner"]["business_id"])
    try:
        if mode == "note":
            out = watch.add_note(b, {"text": text}, who)
            return {"ok": True, "mode": mode, "said": out.get("said") or "Note saved for the robot."}
        out = orchestrator.run_action(b["id"], "steer", text, who=who)
        if not out.get("ok"):
            return {"ok": False, "mode": mode, "error": out.get("detail") or "the robot could not be started"}
        watch.mark_by(out.get("run_id"), who)
        return {"ok": True, "mode": mode, "run_id": out.get("run_id"),
                "said": "The robot works on your instruction now (its current step was replaced)."}
    except HTTPException as e:
        d = e.detail
        msg = "; ".join(d.get("errors") or []) if isinstance(d, dict) else str(d)
        return {"ok": False, "mode": mode, "error": msg}
    except Exception as e:
        return {"ok": False, "mode": mode, "error": f"{type(e).__name__}: {e}"[:300]}


def stop(pid: int, body: dict, request: Any = None, proc: str | None = None, ctx: dict | None = None) -> dict:
    """POST /api/ops/processes/{pid}/stop {start, force, tree, tell: {mode, text}} — the member's only."""
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, f"Stopping a process is the member's — {c['label']} cannot do it from here.")
    member_only(request)
    proc = proc or PROC
    body = body if isinstance(body, dict) else {}
    try:
        start = int(body.get("start"))
    except (TypeError, ValueError):
        raise HTTPException(422, "start: the process's start (start_ticks of the listing) is required")
    rows, _meta = listing(proc, ctx, fresh=True)
    row = next((r for r in rows if r["pid"] == pid), None)
    if row is None or row["start_ticks"] != start:
        raise HTTPException(409, f"Process {pid} has already ended" + (" (its number now names another process)"
                                                                       if row else "") + ".")
    if not row["can_stop"]:
        raise HTTPException(403, row["stop_refusal"])
    word = _tell_check(row, body.get("tell"))
    force = bool(body.get("force"))
    sig = signal.SIGKILL if force else signal.SIGTERM
    by_pid = {r["pid"]: r for r in rows}
    targets = [pid]
    if body.get("tree"):
        kids = _kids({r["pid"]: {"ppid": r["ppid"]} for r in rows})
        targets += sorted((_tree(kids, pid) - {pid}), reverse=True)
    sent = []
    for p in targets:
        r = by_pid.get(p)
        if not r or not r["can_stop"]:
            continue
        try:
            os.kill(p, sig)
            sent.append(p)
        except ProcessLookupError:
            pass
        except PermissionError:
            if p == pid:
                raise HTTPException(403, WORDS["no_stop_user"].format(user=r["user"], me=user_name(os.geteuid())))
    deadline = time.monotonic() + STOP_WAIT_S
    while time.monotonic() < deadline and _alive(proc, pid, start):
        time.sleep(0.1)
    ended = not _alive(proc, pid, start)
    with _lock:
        _cache["rows"] = None
    o = row["owner"]
    n = len(sent) - (1 if pid in sent else 0)
    what = f"“{row['name']}” (pid {pid})" + (f" and {n} process{'es' if n != 1 else ''} under it" if n else "")
    verb = "Force-stopped" if force else ("Stopped" if ended else "Asked to stop")
    events.emit("user", f"{verb} {what} — {o['label']}{(' of ' + o['business']) if o.get('business') else ''} — "
                        f"by {c['label']} in the process manager ({resources.fmt_bytes(row['mem'])} memory, "
                        f"{row['cpu'] or 0:.0f}% CPU, running {_age(row['age'])})"
                        + ("" if o.get("private") else f": {row['cmd'][:200]}"),
                business_id=o.get("business_id"), run_id=None if o.get("private") else o.get("run_id"),
                data={"process_stop": {"pid": pid, "force": force, "ended": ended, "sent": sent}})
    said = f"{verb} {what}." + ("" if ended or force else " It is still running — Force stop ends it at once.")
    out = {"ok": True, "pid": pid, "ended": ended, "force": force, "sent": sent, "said": said}
    if word:
        out["tell"] = _tell(row, word[0], word[1], c["label"])
    return out
