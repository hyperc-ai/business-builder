"""The disk the app measures and guards: a member container's OWN storage, else the filesystem (statvfs)."""
from __future__ import annotations

import collections
import datetime
import os
import pathlib
import shutil
import time
from typing import Any, Callable

from . import config, host_info

MIB = 1024 * 1024
GIB = 1024 * MIB
FRESH_S = 600.0
FUTURE_SLACK_S = 120.0
CONTAINER, FILESYSTEM = "container", "filesystem"

Usage = collections.namedtuple("Usage", "total used free source")

WORDS = {
    "label": "Storage",
    "plan": "your plan's {plan}",
    "of_plan": "of your plan's {plan}",
    "of_limit": "of {total} (your plan: {plan})",
    "used": "{used} used {of}",
    "free": "{free} free {of}",
    "short": "storage {free} free {of}",
    "used_free": "{used} used {of} ({free} free)",
    "plan_line": "{plan} ({free} free)",
    "scope": "your workspace's own storage: the system, the app and its files",
    "scope_data_in": ", your business data included",
    "scope_data_apart": "; your business data is apart (its own meter: Data)",
    "lines": "Warning under {warn} free, the robots stop under {stop} free",
    "robot": ("Your workspace's own storage: {used} used {of}, {free} free{level}. In this container `df` shows the "
              "shared host's volume, not this."),
    "robot_fs": "The disk: {free} free of {total}{level} (`df -h \"$HCB_HOME\"` shows the same).",
    "robot_warn": " — LOW: free space before you write more",
    "robot_critical": " — FULL: the robots are stopped",
}


def fmt(n: float | None) -> str:
    if n is None:
        return "—"
    n = max(0.0, float(n))
    for unit, size in (("TB", 1024 * GIB), ("GB", GIB)):
        if n >= size:
            v = n / size
            return (f"{v:.1f}".rstrip("0").rstrip(".") if v < 100 else f"{v:.0f}") + f" {unit}"
    return f"{n / MIB:.0f} MB"


def _epoch(stamp: Any) -> float | None:
    if not isinstance(stamp, str) or not stamp.strip():
        return None
    s = stamp.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        t = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t.timestamp()


def own(now: float | None = None) -> dict | None:
    try:
        s = host_info.storage()
    except Exception:
        return None
    if not s:
        return None
    d = s.get("disk") or {}
    limit, used = d.get("limit_mb"), d.get("used_mb")
    at = _epoch(s.get("updated_at"))
    if not limit or used is None or at is None:
        return None
    age = (now if now is not None else time.time()) - at
    if age > FRESH_S or age < -FUTURE_SLACK_S:
        return None
    total, used_b = int(limit) * MIB, int(float(used) * MIB)
    plan = d.get("plan_mb")
    data = s.get("data") or {}
    return {"total": total, "used": used_b, "free": max(0, total - used_b),
            "plan": int(plan) * MIB if plan else None, "limit_mb": int(limit), "plan_mb": plan, "used_mb": used,
            "data_separate": data.get("state") == "enforced", "data_path": data.get("path"),
            "updated_at": s.get("updated_at"), "age_s": round(max(0.0, age), 1)}


def _existing(path: Any) -> pathlib.Path:
    p = pathlib.Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return p


def _dev(path: Any) -> int | None:
    try:
        return os.stat(_existing(path)).st_dev
    except OSError:
        return None


def _within(path: Any, root: Any) -> bool:
    try:
        return pathlib.Path(os.path.realpath(path)).is_relative_to(os.path.realpath(root))
    except (OSError, ValueError):
        return False


def in_data_tree(path: Any, o: dict | None = None) -> bool:
    """`path` is inside the business data tree the host keeps apart from the container's storage (data enforced)."""
    o = o if o is not None else own()
    if not o or not o["data_separate"]:
        return False
    roots = [config.WORKDIR] + ([o["data_path"]] if o.get("data_path") else [])
    return any(_within(path, r) for r in roots)


def on_own(path: Any, o: dict | None = None) -> bool:
    o = o if o is not None else own()
    if not o:
        return False
    home = _dev(config.HOME)
    return home is not None and _dev(path) == home and not in_data_tree(path, o)


def usage(dest: Any, measure: Callable | None = None) -> Usage:
    o = own()
    if o and on_own(dest, o):
        return Usage(o["total"], o["used"], o["free"], CONTAINER)
    from . import data_quota
    du = (measure or shutil.disk_usage)(data_quota.machine_disk_path(dest))
    return Usage(du.total, du.used, du.free, FILESYSTEM)


def apply(rows: list[dict]) -> list[dict]:
    """resources.disks' statvfs rows with the container's own figures in the row that holds the app's home (the container's rootfs); the shared volume's own figures kept beside them (`host_fs`, for support)."""
    o = own()
    if not o:
        return rows
    home = _dev(config.HOME)
    out = []
    for r in rows:
        if home is None or not any(_dev(p) == home for p in r.get("paths") or []):
            out.append(r)
            continue
        total, free = o["total"], o["free"]
        row = {"paths": r["paths"], "total": total, "free": free, "used": o["used"],
               "pct_free": 100.0 * free / total if total else 0.0,
               "pct_used": 100.0 * (1 - free / total) if total else 0.0,
               "source": CONTAINER, "plan": o["plan"], "data_separate": o["data_separate"],
               "updated_at": o["updated_at"], "host_fs": {"total": r.get("total"), "free": r.get("free")}}
        row["words"] = words(row)
        out.append(row)
    return out


def is_container(row: dict | None) -> bool:
    return bool(row) and row.get("source") == CONTAINER


def words(row: dict, lines: tuple[float, float] | None = None) -> dict:
    total, plan = row.get("total"), row.get("plan")
    if not plan or abs(int(plan) - int(total or 0)) < MIB:
        of = WORDS["of_plan"].format(plan=fmt(total))
        plan_w = WORDS["plan"].format(plan=fmt(total))
    else:
        of = WORDS["of_limit"].format(total=fmt(total), plan=fmt(plan))
        plan_w = WORDS["plan"].format(plan=fmt(plan))
    kv = {"used": fmt(row.get("used")), "free": fmt(row.get("free")), "of": of}
    out = {"label": WORDS["label"], "of": of, "used": WORDS["used"].format(**kv), "free": WORDS["free"].format(**kv),
           "short": WORDS["short"].format(**kv), "used_free": WORDS["used_free"].format(**kv),
           "plan_line": WORDS["plan_line"].format(plan=plan_w, free=kv["free"]),
           "scope": WORDS["scope"] + (WORDS["scope_data_apart"] if row.get("data_separate") else
                                      WORDS["scope_data_in"])}
    if lines:
        out["lines"] = WORDS["lines"].format(warn=fmt(lines[0]), stop=fmt(lines[1]))
    return out


def free_words(u: Usage) -> str:
    o = own() or {}
    return words({"total": u.total, "used": u.used, "free": u.free, "plan": o.get("plan"),
                  "data_separate": o.get("data_separate")})["free"]
