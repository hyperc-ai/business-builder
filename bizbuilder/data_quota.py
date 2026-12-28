from __future__ import annotations

import errno
import os
import shutil
import stat
import threading
import time
import pathlib
from typing import Any

from . import config, db, events, host_info

MIB = 1024 * 1024
MEASURE_CACHE_S = 30.0
LEVELS = ("none", "ok", "warn", "full")
STATE = "data_quota_state"

DEFAULTS: dict[str, float] = {
    "data_warn_pct": 80, "data_stop_pct": 100, "data_restart_pct": 95,
    "data_pass_cooldown_s": 21600, "data_full_pass_cooldown_s": 3600,
    "data_walk_every_s": 300, "data_walk_budget_s": 20,
}

WORDS = {
    "label": "Data",
    "right": "{used} of {limit}",
    "right_unknown": "of {limit}",
    "sub": "{pct} % of your plan's business data storage",
    "sub_warn": "{pct} % — near your plan's limit: the app is clearing leftovers",
    "sub_full": "full — data collection is stopped until it is under {restart} %",
    "sub_unknown": "being measured",
    "tip": ("Your businesses' data on this workspace — collected raw data, tables, fit requests, scripts and research — "
            "against your plan's {limit}. The app itself, its robots' logs and browser profiles don't count."),
    "warn_notice": ("Business data is at {pct} % of your plan's {limit}: the app is clearing leftovers now (old "
                    "scratch, old fit requests, CSV copies of Parquet tables, backups, old menu folders). Your money "
                    "records, the P34 tables and the newest raw data are never touched."),
    "full_notice": ("Business data is full ({used} of {limit}): data collection is stopped, and new businesses and "
                    "data packs wait until it is under {restart} %. Robots keep running to clean up. Delete a market "
                    "you no longer need (its folder goes to the trash, outside this limit — archiving keeps it and "
                    "frees nothing), or move to a bigger plan."),
    "back_notice": "Business data is back under {restart} % ({used} of {limit}): data collection runs again.",
    "full_collect": "business data storage is full",
    "collects_again": "business data is back under the storage limit",
    "full_new": ("Business data is full ({used} of {limit}) — free space first (delete a market you no longer need, "
                 "or let the clean-up finish), or move to a bigger plan."),
    "room_copy": ("Copying the data collected so far needs about {need}, and only {free} is left of your plan's "
                  "{limit} of business data storage. Make it without the data (it collects its own), or free space "
                  "first."),
    "pack_room": ("The data pack of “{name}” v{version} needs about {need} of business data storage; {free} is left "
                  "of your plan's {limit}. It is installed once there is room."),
    "build_room": ("Building the data pack needs about {need} of business data storage; {free} is left of your "
                   "plan's {limit}. Free space first (delete a market you no longer need, or let the clean-up "
                   "finish)."),
    "collector_full": ("business data storage is full ({used} of {limit}) — the collector was not run. Clean what is "
                       "yours first: `hcb data storage` lists it, `hcb cleanup delete PATH --why …` deletes it."),
    "write_full": "a write failed because business data storage is full ({why})",
    "robot": ("Business data: {used} of your plan's {limit} ({pct} %{state}; this business uses {mine}). `hcb data "
              "storage` lists what is yours."),
    "robot_unknown": ("Business data: your plan allows {limit} for all businesses together (being measured). `hcb data "
                      "storage` lists what is yours."),
    "state_warn": " — near the limit: the app is clearing leftovers",
    "state_full": (" — FULL: data collection is stopped; clean your own leftovers with `hcb cleanup delete` and say in "
                   "`hcb done` what else could go"),
    "robot_none": "not limited",
    "mine_unknown": "not measured yet",
}

_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "m": None}
_walk: dict[str, Any] = {"at": 0.0, "bytes": None, "partial": False, "running": False, "thread": None}
_statvfs = os.statvfs


def enabled() -> bool:
    return os.environ.get("HCB_DATA_QUOTA", "on").strip().lower() not in ("off", "0", "false", "no")


def _cloud() -> bool:
    return config.EDITION == "cloud"


def applies() -> bool:
    """Business data is limited only on a HyperC workspace, and not with HCB_DATA_QUOTA=off."""
    return enabled() and _cloud()


def setting(key: str) -> float:
    try:
        return float(db.get_setting(key, DEFAULTS[key]))
    except (TypeError, ValueError):
        return float(DEFAULTS[key])


def fmt(n: float | None) -> str:
    if n is None:
        return "—"
    mb = max(0.0, float(n)) / MIB
    if mb >= 1024:
        return f"{mb / 1024:.1f}".rstrip("0").rstrip(".") + " GB"
    return f"{mb:.0f} MB" if mb >= 10 else f"{mb:.1f}".rstrip("0").rstrip(".") + " MB"



def _vfs(path: pathlib.Path) -> tuple[int, int] | None:
    try:
        v = _statvfs(path)
    except OSError:
        return None
    return v.f_blocks * v.f_frsize, v.f_bavail * v.f_frsize


def project() -> dict | None:
    """The host's nested project on WORKDIR: statvfs of WORKDIR and of HOME — on one filesystem — report different totals (XFS reports a project's limit as the size)."""
    try:
        if os.stat(config.WORKDIR).st_dev != os.stat(config.HOME).st_dev:
            return None
    except OSError:
        return None
    w, h = _vfs(config.WORKDIR), _vfs(config.HOME)
    if not w or not h or w[0] == h[0] or w[0] <= 0:
        return None
    return {"total": w[0], "free": w[1], "used": max(0, w[0] - w[1])}


def _tier_limit_mb() -> int | None:
    from . import tier
    try:
        mb = tier.view()["limits"].get("data_quota_mb")
    except Exception:
        return None
    return int(mb) if isinstance(mb, int) and mb > 0 else None


def limit_mb() -> tuple[int | None, str]:
    s = host_info.storage()
    if s is not None and s.get("data") is not None:
        return s["data"]["limit_mb"], "host"
    mb = _tier_limit_mb()
    if mb:
        return mb, "plan"
    p = project()
    if p:
        return int(p["total"] // MIB), "project"
    return None, "none"


def _walk_due() -> bool:
    return not _walk["running"] and time.time() - float(_walk["at"] or 0) >= setting("data_walk_every_s")


def _walk_now() -> None:
    from . import resources
    try:
        n, _files, partial = resources.du(config.WORKDIR, time.monotonic() + setting("data_walk_budget_s"))
        _walk.update(at=time.time(), bytes=int(n), partial=bool(partial))
    except Exception:
        _walk["at"] = time.time()
    finally:
        _walk["running"] = False
        invalidate()


def start_walk(wait: float = 0.0) -> None:
    """The background walk of WORKDIR (no project to read): at most every `data_walk_every_s`; `wait` > 0 blocks up to that long for it (tests)."""
    with _lock:
        if not _walk_due():
            th = _walk.get("thread")
        else:
            _walk["running"] = True
            th = threading.Thread(target=_walk_now, daemon=True, name="data-walk")
            _walk["thread"] = th
            th.start()
    if wait > 0 and th is not None:
        th.join(wait)


def _used(proj: dict | None) -> tuple[int | None, str | None, bool]:
    s = host_info.storage()
    d = (s or {}).get("data") or {}
    host_used = int(d["used_mb"] * MIB) if d.get("used_mb") is not None else None
    if proj:
        return max(proj["used"], host_used or 0), "project", False
    if host_used is not None and d.get("state") == "enforced":
        return host_used, "host", False
    if _walk["bytes"] is None:
        return None, "walk", False
    return int(_walk["bytes"]), "walk", bool(_walk["partial"])


def _state() -> dict:
    st = db.get_setting(STATE, None)
    return dict(st) if isinstance(st, dict) else {}


def _level(pct: float, prev: str) -> str:
    warn, stop, restart = setting("data_warn_pct"), setting("data_stop_pct"), setting("data_restart_pct")
    if pct >= stop or (prev == "full" and pct >= restart):
        return "full"
    return "warn" if pct >= warn else "ok"


NONE = {"applies": False, "limit": None, "limit_mb": None, "used": None, "pct": None, "level": "none",
        "source": "none", "measured_by": None, "partial": False, "at": None}


def invalidate() -> None:
    with _lock:
        _cache.update(at=0.0, m=None)


def measure(force: bool = False) -> dict:
    if not applies():
        return dict(NONE)
    now = time.time()
    with _lock:
        if not force and _cache["m"] is not None and now - _cache["at"] < MEASURE_CACHE_S:
            return dict(_cache["m"])
    try:
        mb, source = limit_mb()
        if not mb:
            m = {**NONE, "applies": True, "source": source, "at": now}
        else:
            proj = project()
            used, how, partial = _used(proj)
            if how == "walk" and _walk_due():
                start_walk()
            st = _state()
            prev = st.get("level") if st.get("level") in LEVELS else "ok"
            limit = int(mb) * MIB
            if used is None:
                pct, level = None, prev if prev in ("ok", "warn", "full") else "ok"
            else:
                pct = round(100.0 * used / limit, 1)
                level = _level(pct, prev)
            m = {"applies": True, "limit": limit, "limit_mb": int(mb), "used": used, "pct": pct, "level": level,
                 "source": source, "measured_by": how, "partial": partial, "at": now}
        if m["level"] != (_state().get("level") or "none"):
            db.set_setting(STATE, {**_state(), "level": m["level"], "since": now})
    except Exception:
        m = {**NONE, "applies": True, "at": now}
    with _lock:
        _cache.update(at=now, m=m)
    return dict(m)



def full() -> bool:
    return measure()["level"] == "full"


def room() -> int | None:
    """Bytes left below the stop line (None: no quota, or not measured yet)."""
    m = measure()
    if not m["limit"] or m["used"] is None:
        return None
    return int(m["limit"] * setting("data_stop_pct") / 100) - int(m["used"])


def _fmt_kv(m: dict, **kv: Any) -> dict:
    return {"used": fmt(m["used"]), "limit": fmt(m["limit"]), "pct": _pct(m["pct"]),
            "restart": _pct(setting("data_restart_pct")), **kv}


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{v:.0f}"


def collectors_held() -> str:
    return WORDS["full_collect"] if full() else ""


def new_business_refusal() -> str | None:
    """ops.capacity_refusal: no new business (claim, clone, variant, demo, set-up) while business data is full."""
    m = measure()
    return WORDS["full_new"].format(**_fmt_kv(m)) if m["level"] == "full" else None


def _room_refusal(key: str, need: int, **kv: Any) -> str | None:
    m = measure()
    r = room()
    if r is None or (need <= r and m["level"] != "full"):
        return None
    return WORDS[key].format(**_fmt_kv(m, need=fmt(need), free=fmt(max(0, r))), **kv)


def copy_refusal(need: int) -> str | None:
    """A clone's copy of its source's data (businesses.clone) — None when it fits under the stop line."""
    return _room_refusal("room_copy", need)


def pack_refusal(need: int, name: str, version: int) -> str | None:
    """A data pack's download and unpacking (pack_install.download) — None when it fits."""
    return _room_refusal("pack_room", need, name=name, version=version)


def build_refusal(need: int) -> str | None:
    """A data pack's build in the business folder (pack_build) — None when it fits."""
    return _room_refusal("build_room", need)


def collector_refusal() -> str | None:
    """`hcb collector run` while business data is full: words with what to do."""
    m = measure()
    return WORDS["collector_full"].format(**_fmt_kv(m)) if m["level"] == "full" else None


QUOTA_ERRNOS = (errno.EDQUOT, errno.ENOSPC)
QUOTA_TEXT = ("disk quota exceeded", "no space left on device", "[errno 122]", "[errno 28]")


def is_quota_text(text: str | None) -> bool:
    """A collector's output (or an error) that says the data project refused a write (EDQUOT / ENOSPC)."""
    t = (text or "").lower()
    return any(x in t for x in QUOTA_TEXT)


def is_quota_error(e: BaseException) -> bool:
    return isinstance(e, OSError) and e.errno in QUOTA_ERRNOS


def refused_for_room(text: str | None) -> bool:
    """A failed write's words (a collector's output) say the PLAN's business data storage refused it: they name EDQUOT / ENOSPC and this workspace has a data limit (measured again now)."""
    if not applies() or not is_quota_text(text):
        return False
    invalidate()
    return bool(measure(force=True)["limit"])


def note_write_refused(business_id: str | None, why: str) -> None:
    invalidate()
    if applies() and measure(force=True)["limit"]:
        events.emit("system", WORDS["write_full"].format(why=(why or "").strip()[:200]), business_id=business_id)



def _not_data(folder: str, names: list[str]) -> list[str]:
    """copytree's `ignore`: what is no file, folder or link (a FIFO, a socket, a device — nothing a copy can carry) and what is gone already (a detached writer's file, removed after the folder was listed)."""
    out = []
    for n in names:
        try:
            mode = os.lstat(os.path.join(folder, n)).st_mode
        except FileNotFoundError:
            out.append(n)
            continue
        except OSError:
            continue
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            out.append(n)
    return out


def _copy_present(s: str, d: str, *, follow_symlinks: bool = True) -> str:
    """copy2 that skips a file removed after its folder was listed (a writer's temporary file)."""
    try:
        return shutil.copy2(s, d, follow_symlinks=follow_symlinks)
    except FileNotFoundError:
        if os.path.lexists(s):
            raise
        return d


def move_out(src: pathlib.Path, dst: pathlib.Path) -> None:
    src, dst = pathlib.Path(src), pathlib.Path(dst)
    if dst.exists() or dst.is_symlink():
        raise FileExistsError(errno.EEXIST, "the destination exists", str(dst))
    try:
        os.rename(src, dst)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    try:
        if src.is_dir() and not src.is_symlink():
            shutil.copytree(src, dst, symlinks=True, ignore=_not_data, copy_function=_copy_present)
        else:
            shutil.copy2(src, dst, follow_symlinks=False)
    except BaseException:
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst, ignore_errors=True)
        else:
            try:
                dst.unlink()
            except OSError:
                pass
        raise
    if src.is_dir() and not src.is_symlink():
        shutil.rmtree(src, ignore_errors=True)
    else:
        try:
            src.unlink()
        except OSError:
            pass


def room_failure(e: BaseException) -> str | None:
    """Why a move was refused for ROOM (ENOSPC / EDQUOT — every error a copytree collected, when it collected several), in the system's words — None for any other failure."""
    if is_quota_error(e):
        return getattr(e, "strerror", None) or os.strerror(e.errno)
    if isinstance(e, shutil.Error):
        errs = e.args[0] if e.args and isinstance(e.args[0], list) else []
        whys = [str(x[-1]) for x in errs if isinstance(x, tuple) and x]
        if whys and all(is_quota_text(w) for w in whys):
            quota = any("quota" in w.lower() or "[errno 122]" in w.lower() for w in whys)
            return os.strerror(errno.EDQUOT if quota else errno.ENOSPC)
    return None


def machine_disk_path(default: pathlib.Path | str) -> pathlib.Path:
    try:
        d = (host_info.storage() or {}).get("data") or {}
        if project() is not None or d.get("state") == "enforced":
            return config.HOME
    except Exception:
        pass
    return pathlib.Path(default)



def business_bytes(b: dict) -> int | None:
    from . import resources
    it = (resources.sizes()["items"] or {}).get(f"b:{b['id']}")
    if it and it.get("bytes") is not None:
        return int(it["bytes"])
    try:
        from . import footprint
        d = footprint.known_disk(b["id"])
        if not d:
            return None
        if d.get("parts"):
            return sum(int((d["parts"].get(k) or {}).get("bytes") or 0) for k in footprint.IN_FOLDER)
        return int(d["total"]) if d.get("total") is not None else None
    except Exception:
        return None


def meter() -> dict | None:
    m = measure()
    if not m["limit"]:
        return None
    kv = _fmt_kv(m)
    if m["used"] is None:
        right, sub = WORDS["right_unknown"].format(**kv), WORDS["sub_unknown"]
    else:
        right = WORDS["right"].format(**kv)
        sub = WORDS["sub_full" if m["level"] == "full" else "sub_warn" if m["level"] == "warn" else "sub"].format(**kv)
    return {"used": m["used"], "limit": m["limit"], "pct": m["pct"], "level": m["level"], "label": WORDS["label"],
            "right": right, "sub": sub, "tip": WORDS["tip"].format(**kv),
            "cleaning": m["level"] in ("warn", "full"), "partial": m["partial"]}


def robot_view(b: dict | None = None) -> str:
    m = measure()
    if not m["limit"]:
        return WORDS["robot_none"]
    if m["used"] is None:
        return WORDS["robot_unknown"].format(limit=fmt(m["limit"]))
    mine = business_bytes(b) if b else None
    state = WORDS["state_full"] if m["level"] == "full" else WORDS["state_warn"] if m["level"] == "warn" else ""
    return WORDS["robot"].format(**_fmt_kv(m, state=state, mine=fmt(mine) if mine is not None else
                                           WORDS["mine_unknown"]))


def prompt_lines(b: dict | None = None) -> list[str]:
    line = robot_view(b)
    return [] if line == WORDS["robot_none"] else [line]


def view() -> dict:
    """What `hcb data storage` and GET /api/plan-limits say of the measurement."""
    m = measure()
    return {**{k: m[k] for k in ("limit", "limit_mb", "used", "pct", "level", "source", "measured_by", "partial")},
            "room": room(), "words": robot_view()}



def _notice(prev: str, level: str, m: dict) -> str | None:
    kv = _fmt_kv(m)
    if level == "full" and prev != "full":
        return WORDS["full_notice"].format(**kv)
    if level == "warn" and prev in ("none", "ok"):
        return WORDS["warn_notice"].format(**kv)
    if prev == "full" and level in ("ok", "warn"):
        return WORDS["back_notice"].format(**kv)
    return None


def pass_due(m: dict, now: float | None = None) -> bool:
    """A data pass is due: business data at warn or full, the last data pass past its cooldown (shorter at full)."""
    if m["level"] not in ("warn", "full") or m["used"] is None:
        return False
    now = now or time.time()
    cool = setting("data_full_pass_cooldown_s" if m["level"] == "full" else "data_pass_cooldown_s")
    return now - float(_state().get("pass_at") or 0) >= cool


def tick(now: float | None = None) -> str | None:
    if not applies():
        return None
    try:
        now = now or time.time()
        m = measure()
        st = _state()
        told = st.get("told") if st.get("told") in LEVELS else "none"
        level = m["level"]
        if m["used"] is not None and level != told:
            words = _notice(told, level, m)
            if words:
                db.notify(None, "warn" if level in ("warn", "full") else "info", words)
                events.emit("system", words)
            db.set_setting(STATE, {**_state(), "told": level})
            from . import member_asks
            member_asks._guard("the storage", member_asks.storage, now)
        if pass_due(m, now):
            from . import maintenance
            try:
                maintenance.run_data_pass(level)
                db.set_setting(STATE, {**_state(), "pass_at": now})
            except RuntimeError:
                pass
        return level
    except Exception:
        return None
