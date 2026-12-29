from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import pathlib
import re
import sys
import threading
import time
import traceback
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, cleanup_clock, codex_runner, config, db, events, history_cleanup, llm, prompts, safety

router = APIRouter()

DAY = 86400
ROLE_JOB = "maint_job"
USAGE_SOURCE = "maintenance"
PASSES_KEEP = 50
PROPOSALS_MAX = 40
OPEN_EXPIRE_DAYS = 30
WAITING_EXPIRE_DAYS = 7
DECIDED_SHOWN = 20
RESEARCH_STEPS = 12
CALLS_PER_STEP = 4
TOOL_RESULT_MAX = 8000
STARTUP_GRACE_S = 15 * 60
TICK_EVERY_S = 60
DISK_COOLDOWN_S = 12 * 3600
PRESSURE_CLEANUP_EVERY_S = 6 * 3600
DISK_REARM_POINTS = 5
DISK_RISE_POINTS = 3
APP_SHARE_MIN = 0.20
APP_GROWTH_RESEARCH = 5e9
PASS_STUCK_S = 3 * 3600
JOB_HOLD_MAX_S = 2 * 3600
MENU_CLOSING_S = 3600
JOB_ADVICE_MAX = 1500
OLD_EVENTS_DAYS = 180
OLD_PROMPTS_DAYS = 90
ARCHIVED_DELETE_DAYS = 30
VACUUM_MAX_BYTES = 2e9
VACUUM_RATE = 50e6
OTHER_WALK_S = 5.0
WALK_S = 3.0
TABLE_CHILD_S = 60
TRASH_META = ".hcb-trash.json"
MAINT_DIR = config.HOME / "maintenance"
MANUAL = MAINT_DIR / "MAINTENANCE.md"
THRESHOLDS = {"trash_all": 100e6, "db_vacuum": 64e6, "db_old_rows": 10e6, "archived_menu_runs": 100e6,
              "archived_delete": 1e9, history_cleanup.OP: 100e6}
PER_BUSINESS = ("archived_delete", history_cleanup.OP)
HOME_PRIVATE = {"codex", "agents", "browser", "vault.key", "agent.token", "install.id", "app.lock",
                "group_vault.key", "ugs-agents",
                "identity", "registrations"}
NEVER = {"trades", "ledger", ".p34_api_key", ".p34_certified_identifier_key", "session-cookies.json"}
TABLE_EXT = (".parquet", ".csv", ".csv.gz", ".jsonl", ".json", ".tsv")

KINDS = ("app_op", "business_job", "note")
OPEN_STATES = ("open", "waiting", "running")
TRIGGERS = ("weekly", "disk", "manual", "data", "pressure")

db.register_schema("""
CREATE TABLE IF NOT EXISTS maintenance_passes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trigger TEXT NOT NULL,
  started_at REAL NOT NULL,
  ended_at REAL,
  status TEXT NOT NULL,
  by TEXT NOT NULL DEFAULT '',
  disk_before TEXT NOT NULL DEFAULT '[]',
  disk_after TEXT NOT NULL DEFAULT '[]',
  freed_bytes INTEGER NOT NULL DEFAULT 0,
  auto TEXT NOT NULL DEFAULT '{}',
  research TEXT NOT NULL DEFAULT '{}',
  cost_usd REAL NOT NULL DEFAULT 0,
  summary TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS maintenance_proposals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pass_id INTEGER,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  kind TEXT NOT NULL,
  op TEXT NOT NULL DEFAULT '',
  business_id TEXT,
  title TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '',
  bytes_estimate INTEGER NOT NULL DEFAULT 0,
  detail TEXT NOT NULL DEFAULT '{}',
  by TEXT NOT NULL DEFAULT 'app',
  status TEXT NOT NULL,
  wait_reason TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  decided_at REAL,
  decided_by TEXT NOT NULL DEFAULT '',
  result TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS maintenance_proposals_status ON maintenance_proposals(status, created_at);
""")

WORDS = {
    "agent": ("Only the member runs maintenance and decides what is deleted or compacted (the Maintenance page, "
              "Settings → Maintenance): {who} may read it (GET maintenance), never run, apply, dismiss, delete or change "
              "anything there."),
    "title": "Maintenance",
    "note": ("Safe clean-up repeats every 6 hours of disk pressure without paid research. Trash follows your "
             "retention and any space policy you enable; other data changes wait for your approval. The maintenance "
             "robot researches the weekly, manual and new disk-alert passes."),
    "run_now": "Run maintenance now",
    "run_now_tip": ("A pass now: the safe clean-up at once, the app's proposals, then the maintenance robot's research "
                    "(it spends at most your per-pass cap)"),
    "running": "Maintenance is running now",
    "already": "A maintenance pass is already running — its results appear here when it ends.",
    "started": "Maintenance started — the safe clean-up first, then the research. Results appear here.",
    "never": "No maintenance pass yet.",
    "off": "Scheduled maintenance is off (Settings below).",
    "next": "Next weekly pass",
    "next_due": "The weekly pass is due — it starts within minutes",
    "trigger": {"weekly": "weekly", "disk": "disk filling up", "manual": "you pressed Run now",
                "data": "business data near your plan's limit", "pressure": "safe clean-up / retry"},
    "status": {"running": "running", "done": "done", "failed": "failed"},
    "pstatus": {"open": "waiting for you", "waiting": "waiting to start", "running": "its robot works on it",
                "applied": "applied", "dismissed": "dismissed", "failed": "failed", "expired": "expired"},
    "kind": {"app_op": "App clean-up", "business_job": "Compaction by the market's robot", "note": "Advice"},
    "apply": "Apply", "dismiss": "Dismiss", "noted": "Noted", "again": "Apply again",
    "again_tip": "The job is never resumed by itself: its robot starts it again from the folder as it is now",
    "noted_tip": "Advice only — close it as read (nothing is changed)",
    "apply_tip": "Do it now — the app works out its own plan again first",
    "dismiss_tip": "Close this proposal without doing anything",
    "dismissed": "Proposal dismissed — nothing was changed.",
    "gone": "This proposal is no longer open — refresh to see what happened to it.",
    "unknown": "unknown proposal",
    "trash_title": "Trash",
    "trash_note": "Deleted markets and past menus are {keep}, then deleted for good. Items here can still use disk space.",
    "trash_empty": "Empty the trash",
    "trash_empty_tip": "Delete every folder in the trash now — cannot be undone",
    "trash_empty_confirm": "Delete everything in the trash ({bytes}, {n} item{s}) for good? Deleted markets and past menus cannot be restored.",
    "trash_delete": "Delete now",
    "trash_delete_tip": "Delete this folder for good now — cannot be undone",
    "trash_delete_confirm": "Delete “{label}” ({bytes}) from the trash for good? It cannot be restored.",
    "trash_none": "The trash is empty.",
    "trash_due": "goes {when}",
    "trash_was": "was {name}",
    "trash_done": "Deleted from the trash: {n} item{s}, {bytes} freed.",
    "trash_missing": "no such entry in the trash",
    "trash_stuck": ("Could not delete {n} item{s} from the trash — {names} ({bytes}): something inside {it} is not the "
                    "app's to remove (no permission, or in use). {stays} in the trash and the app tries again at each "
                    "clean-up."),
    "trash_stuck_tell": "If {which} not go, tell HyperC (Support).",
    "trash_stuck_short": "{n} trash item{s} could not be deleted",
    "trash_unmeasured": ("{n} item{s} in the trash could not be fully measured — the space policy leaves {it} to the "
                         "normal expiry"),
    "disk_title": "Disk",
    "disk_note": ("The disk is the whole machine's: the app can only free what is its own. The rest — other programs, "
                  "your own files — maintenance never touches."),
    "disk_note_ws": ("This is your workspace's own storage ({plan}, its plan's quota): the app can only free what is "
                     "its own. The rest — the system, your own files and programs — maintenance never touches."),
    "disk_note_ws_data": " Your business data is apart, with its own meter (Data, below).",
    "disk_note_host": ("Your workspace's own storage figure is not available from its host right now: this is the "
                       "shared host's disk as the system reports it. The app can only free what is its own; the rest "
                       "maintenance never touches."),
    "disk_row": "{pct:.0f}% used — the app's data {app}, the rest {other}, {free} free",
    "disk_row_ws": "{used} ({pct:.0f}%) — the app's data {app}, the rest {other}, {free} free",
    "disk_unknown": "the app's share is being measured",
    "tmp": "Files in /tmp — memory on this machine — are reported only; the app never deletes any but its own "
           "unfinished sorts: {words}.",
    "proposals_title": "Proposals",
    "proposals_none": "Nothing waits for you.",
    "decided_title": "Decided lately",
    "passes_title": "Passes",
    "passes_none": "No pass yet.",
    "settings_title": "Settings",
    "settings_saved": "Maintenance settings saved.",
    "manual_title": "The maintenance robot's manual (MAINTENANCE.md)",
    "manual_tip": "What the research agent is told every pass — the app's rules, then your own instructions",
    "estimate_robot": "the robot's estimate: {bytes}",
    "app_estimate": "the app's plan: {bytes}",
    "robot_says": "The maintenance robot says: “{title}” — {why} (its estimate: {bytes})",
    "robot_says_untitled": "The maintenance robot says: {why} (its estimate: {bytes})",
    "busy": "This proposal is being applied right now — its result appears here when it ends.",
    "apply_busy": "Another maintenance step is being applied right now — try again when it ends.",
    "plan_changed": ("What this would change is not what you confirmed any more — the card shows the app's plan as it is "
                     "now: check it and apply again."),
    "nothing_left": "Nothing is left to do for this proposal — it is closed.",
    "job_confirm": ("Ask “{name}”'s own robot to do this now: “{title}”? It is a robot run of that market (it spends "
                    "like any of its runs); meanwhile the market's collectors, its main robot and its P34 fits wait — at "
                    "most 2 hours, then the app ends the job."),
    "job_overtime": "the maintenance job ran past its 2 hours — ended by the app (its market works as usual again)",
    "disk_other_label": "Largest items on this disk that are not the app's:",
    "research_off": "the maintenance robot is switched off (the Maintenance page's settings)",
    "data_no_research": ("a business data pass clears leftovers only — the research runs on the weekly pass or when "
                         "you press Run now"),
    "research_robots_off": "robots are switched off for this install",
    "research_paused": "robots are paused — machine resources ran out",
    "research_budget": "the token budget is exhausted",
    "research_limit": "{why}",
    "research_low": "less than three times the per-pass cap ({cap}) is left of today's robot spend limit",
    "research_none_started": "no market is started yet",
    "research_no_key": "no LLM credential (log in with a P34 key or set a DeepSeek key in Settings)",
    "research_not_app": "the app holds {app} of the {used} used — the rest is not the app's",
    "research_cap": "it reached the per-pass cap ({cap})",
    "research_steps": "it used its {n} steps",
    "research_llm": "the AI model is unavailable: {why}",
    "research_paced": "it waits for the robot allowance's pace: {why}",
    "research_failed": "the research failed: {why}",
    "skipped": "research skipped: {why}",
    "stopped": "research stopped: {why}",
    "researched": "research: {n} step{s}, {cost}",
    "freed": "freed {bytes}",
    "nothing_freed": "nothing to free",
    "proposed": "{n} proposal{s} ({bytes}) wait for you",
    "notify": "Maintenance: {what} — open Settings → Maintenance.",
    "notify_disk": ("Disk {pct:.0f}% used: the app's data is {app}; {other} is not the app's{largest} — maintenance cannot "
                    "free that. Maintenance freed {freed}{more}."),
    "notify_disk_ws": ("Your workspace's storage is {pct:.0f}% used ({used}): the app's data is {app}; {other} is not "
                       "the app's{largest} — maintenance cannot free that. Maintenance freed {freed}{more}."),
    "notify_more": "; {n} proposal{s} ({bytes}) wait for you (Settings → Maintenance)",
    "restart": "interrupted by an app restart",
    "job_no_ask": ("a maintenance job never asks the member: no answer can reach it (a job is never continued — the "
                   "member applies it again). Do what the proposal says and end with `hcb done --summary \"bytes before "
                   "→ after; what changed\"`, or change nothing and end with `hcb blocked --reason cant --explain "
                   "\"…\"` — the member reads why, then applies it again or dismisses it."),
    "job_no_browser": ("a maintenance job never drives the browser: it works on this business's data files only "
                       "(the browser holds the member's logins and the app's pay robot's checkout). End with `hcb "
                       "done --summary \"…\"`, or `hcb blocked --reason cant --explain \"…\"` if the proposal "
                       "needs a page."),
    "summary_line": "Last pass: {what}",
    "link": "Open Maintenance",
    "job_title": "Maintenance · {title}",
    "job_archived": "“{name}” is archived — its robot cannot run. Unarchive it to apply this, or delete the archived market.",
    "job_paused": "“{name}” is paused — resume it to apply this.",
    "job_held": "“{name}” waits on an install-wide pause ({status}) — this starts when it ends.",
    "job_gone": "the market no longer exists",
    "wait_main": "its main robot is working",
    "wait_main_queued": "its main robot is about to work",
    "wait_fit": "a P34 fit is in flight",
    "wait_menu": "its menu closes within the hour",
    "wait_job": "another maintenance job of this market runs",
    "wait_merge": "a market merge works on this market's data",
    "wait_said": "Waiting to start — {why}. It starts by itself when that ends (at most {days} days).",
    "job_queued": ("Queued for “{name}”'s robot — its collectors, its main robot and its P34 fits wait while it works "
                   "(at most 2 hours)."),
    "job_done": "“{name}”'s maintenance job ended: its folder {before} → {after}.",
    "job_done_partial": ("“{name}”'s maintenance job ended: its folder {before} → {after} — a folder walk was cut short "
                         "(it stops after 5 s or 250,000 entries), so this is not a measured saving."),
    "job_failed": "“{name}”'s maintenance job {how}{why}",
    "job_how": {"blocked": "was refused by its robot", "failed": "ended with an error", "stopped": "was stopped",
                "interrupted": "was interrupted by an app restart"},
    "job_how_else": "did not finish",
    "not_measured": "not measured",
    "size_unknown": "size not measured yet",
    "job_expired": "it waited {days} days without being able to start",
    "expired_open": "not applied within {days} days",
    "expired_small": "nothing left to do",
    "expired_gone": "the market it was for no longer exists",
    "applied": "Done — {bytes} freed.",
    "applied_rows": "Done — {count} row(s) cleared inside the database ({bytes}); the file shrinks with the database compaction.",
}

_STARTED = time.time()
_lock = threading.RLock()
_apply_lock = threading.Lock()
_busy: set[int] = set()
_bg: dict[str, Any] = {"thread": None, "pass_id": None, "last_tick": 0.0, "recovered": False}
DISMISS_QUIET_DAYS = 30



HOST_MEMORY_JSON = pathlib.Path("/var/lib/p34-host/memory.json")


def _statvfs_usage(path: Any) -> Any:
    """(total, used, free) of a filesystem from os.statvfs — the VACUUM check's own measure, as it always was."""
    from . import disk_space
    v = os.statvfs(path)
    total, free = v.f_blocks * v.f_frsize, v.f_bavail * v.f_frsize
    return disk_space.Usage(total, max(0, total - v.f_bfree * v.f_frsize), free, disk_space.FILESYSTEM)


def disk_note(dv: dict) -> str:
    w = dv.get("worst") or {}
    if w.get("source") == "container":
        from . import disk_space
        plan = disk_space.fmt(w.get("plan") or w.get("total"))
        return WORDS["disk_note_ws"].format(plan=plan) + (WORDS["disk_note_ws_data"] if w.get("data_separate") else "")
    return WORDS["disk_note_host" if in_container() else "disk_note"]


def in_container() -> bool:
    """A member container on the shared host (the host writes memory.json in each)."""
    try:
        return HOST_MEMORY_JSON.exists()
    except OSError:
        return False

def enabled() -> bool:
    """HCB_MAINTENANCE=off: no scheduled or disk-triggered pass (the tests call the passes themselves)."""
    return os.environ.get("HCB_MAINTENANCE", "on").strip().lower() not in ("off", "0", "false", "no")


def fmt(n: float | None) -> str:
    from . import resources
    return resources.fmt_bytes(n)


def _s(n: int) -> str:
    return "" if n == 1 else "s"


def _cost(v: float) -> str:
    return safety.fmt_cost(v)



EVERY_CHOICES = (0, 1, 3, 7, 14, 30)
DISK_CHOICES = (0, 70, 75, 80, 85, 90, 95)
NOTES_MAX = 2000
SETTINGS: dict[str, dict] = {
    "maintenance_every_days": {"default": 7, "choices": EVERY_CHOICES},
    "maintenance_disk_pct": {"default": 90, "choices": DISK_CHOICES},
    "maintenance_robot": {"default": True, "bool": True},
    "trash_keep_days": {"default": 14, "min": 1, "max": 90, "whole": True},
    "trash_max_mb": {"default": 0, "min": 0, "max": 1048576, "whole": True},
    "trash_pressure_purge": {"default": False, "bool": True},
    "trash_min_keep_hours": {"default": 24, "min": 24, "max": 2160, "whole": True},
    "maintenance_cap_credits": {"default": 0.30, "min": 0.05, "max": 5.0},
    "maintenance_notes": {"default": "", "text": NOTES_MAX},
}
FIELDS = [
    {"key": "maintenance_every_days", "kind": "choice", "label": "Scheduled maintenance",
     "tip": "How often a pass runs by itself: the safe clean-up, the app's proposals and the research",
     "choices": [{"value": v, "label": "off" if v == 0 else "every day" if v == 1 else f"every {v} days"}
                 for v in EVERY_CHOICES]},
    {"key": "maintenance_disk_pct", "kind": "choice", "label": "Also when the disk is this full",
     "tip": ("A pass at once when the disk reaches this share used (or the app's low-disk warning) — at most every 12 "
             "hours; safe clean-up repeats every 6 hours while it stays full, without paid research"),
     "choices": [{"value": v, "label": "off" if v == 0 else f"{v}% used"} for v in DISK_CHOICES]},
    {"key": "maintenance_robot", "kind": "bool", "label": "Maintenance robot researches full passes",
     "tip": "Research on weekly, manual and new disk alerts; repeated safe clean-up and retries never spend credits"},
    {"key": "maintenance_cap_credits", "kind": "number", "label": "Most the research may spend per pass",
     "tip": "In credits (your own dollars with your own DeepSeek key); it stops there and keeps what it proposed",
     "min": 0.05, "max": 5, "step": 0.05},
    {"key": "trash_keep_days", "kind": "number", "label": "Keep deleted markets in the trash (days)",
     "tip": "Then their folders are deleted for good; the optional space policies below may delete them earlier",
     "min": 1, "max": 90, "step": 1},
    {"key": "trash_max_mb", "kind": "number", "label": "Maximum trash size (MiB; 0 = no cap)",
     "tip": "Opt in: permanently delete the oldest eligible folders to stay below this cap, after the minimum recovery time",
     "min": 0, "max": 1048576, "step": 1},
    {"key": "trash_pressure_purge", "kind": "bool", "label": "Purge older trash when the disk is full",
     "tip": "Opt in: permanently delete the oldest eligible folders towards 5 percentage points below the disk trigger, after the minimum recovery time (never while that trigger is off)"},
    {"key": "trash_min_keep_hours", "kind": "number", "label": "Minimum recovery time for space policies (hours)",
     "tip": "The cap and disk-pressure policy never delete newer entries; normal expiry still follows the days above",
     "min": 24, "max": 2160, "step": 1},
    {"key": "maintenance_notes", "kind": "text", "label": "Your instructions for the maintenance robot",
     "tip": "Added to its manual every pass — e.g. “never propose anything for the card shop's raw data”", "max": NOTES_MAX,
     "placeholder": "e.g. Keep the raw archive of every market whole."},
]


def setting(key: str) -> Any:
    spec = SETTINGS[key]
    v = db.get_setting(key, None)
    if v is None:
        return spec["default"]
    if spec.get("bool"):
        return v is True
    if "text" in spec:
        return v if isinstance(v, str) else spec["default"]
    try:
        f = float(v)
    except (TypeError, ValueError):
        return spec["default"]
    if "choices" in spec:
        return int(f) if int(f) in spec["choices"] else spec["default"]
    f = min(max(f, spec["min"]), spec["max"])
    return int(round(f)) if spec.get("whole") else round(f, 2)


def settings() -> dict:
    return {k: setting(k) for k in SETTINGS}


def validate_settings(body: Any) -> dict:
    """The cleaned values, or ValueError with every problem (nothing is half-saved)."""
    if not isinstance(body, dict):
        raise ValueError(["expected an object of settings"])
    clean, errs = {}, []
    for k, v in body.items():
        spec = SETTINGS.get(k)
        if spec is None:
            errs.append(f"unknown setting {k}; allowed {sorted(SETTINGS)}")
            continue
        if spec.get("bool"):
            if not isinstance(v, bool):
                errs.append(f"{k} must be true or false")
            else:
                clean[k] = v
            continue
        if "text" in spec:
            if not isinstance(v, str):
                errs.append(f"{k} must be text")
            elif len(v) > spec["text"]:
                errs.append(f"{k}: at most {spec['text']} characters ({len(v)} given)")
            else:
                clean[k] = v.strip()
            continue
        try:
            if isinstance(v, bool) or v is None:
                raise TypeError
            f = float(v)
        except (TypeError, ValueError):
            errs.append(f"{k} must be a number")
            continue
        if "choices" in spec:
            if f != int(f) or int(f) not in spec["choices"]:
                errs.append(f"{k} must be one of {', '.join(str(c) for c in spec['choices'])}")
            else:
                clean[k] = int(f)
            continue
        if not spec["min"] <= f <= spec["max"]:
            errs.append(f"{k} must be between {spec['min']:g} and {spec['max']:g}")
        elif spec.get("whole") and f != int(f):
            errs.append(f"{k} must be a whole number")
        else:
            clean[k] = int(f) if spec.get("whole") else round(f, 2)
    if errs:
        raise ValueError(errs)
    return clean


def trash_keep_days() -> int:
    """How long a deleted market's folder stays in the trash (setting `trash_keep_days`): the one rule — the daily housekeeping, the auto op and every word about it read it here."""
    return int(setting("trash_keep_days"))


def trash_space_policy() -> bool:
    return bool(setting("trash_max_mb")) or (bool(setting("trash_pressure_purge"))
                                             and int(setting("maintenance_disk_pct")) > 0)


def trash_keep_words() -> str:
    n = trash_keep_days()
    if trash_space_policy():
        return f"kept up to {n} day{_s(n)}; the enabled space policy may purge older entries sooner"
    return f"kept {n} day{_s(n)}"



_TS = re.compile(r"-(\d{9,11})$")


def _trash_meta(p: pathlib.Path) -> dict:
    """What businesses.delete wrote into the entry (TRASH_META), {} for an older entry or anything odd."""
    f = p / TRASH_META
    try:
        if p.is_symlink() or not p.is_dir() or f.is_symlink() or not f.is_file() or f.stat().st_size > 4096:
            return {}
        out = json.loads(f.read_text())
        return out if isinstance(out, dict) else {}
    except (OSError, ValueError):
        return {}


def _deleted_at(p: pathlib.Path, st: os.stat_result, meta: dict | None = None) -> float:
    """businesses.delete names the entry <folder>-<unix time of deletion>; a moved folder keeps its old mtime, so the name is the clock (else what it recorded, else the entry's own newest change)."""
    m = _TS.search(p.name)
    if m:
        return float(m.group(1))
    try:
        return float((meta or {}).get("deleted_at"))
    except (TypeError, ValueError):
        return max(st.st_mtime, st.st_ctime)


def trash_label(p: pathlib.Path, meta: dict | None = None) -> str:
    """The name the member knows an entry by: the market's (TRASH_META), else the folder's without its time."""
    meta = _trash_meta(p) if meta is None else meta
    return (str(meta.get("name") or "") or _TS.sub("", p.name) or p.name)[:120]


def stuck_entry(p: pathlib.Path, meta: dict | None = None) -> dict:
    """An entry the app could not remove, for the words: what is left of it (a removal stops at the first file it may not delete — what went before is gone)."""
    from . import orchestrator
    return {"name": p.name, "label": trash_label(p, meta), "bytes": orchestrator._du(p)}


def stuck_words(stuck: list[dict]) -> str:
    """What the member reads about trash entries the app could not remove (Free disk space, Clean up now, the trash's Delete, the notification): which ones, and that they stay."""
    n = len(stuck)
    return WORDS["trash_stuck"].format(n=n, s=_s(n), names=_names(stuck), bytes=fmt(sum(e["bytes"] for e in stuck)),
                                       it="it" if n == 1 else "them", stays="It stays" if n == 1 else "They stay")


def stuck_error(stuck: list[dict]) -> str:
    return WORDS["trash_stuck_short"].format(n=len(stuck), s=_s(len(stuck)))


def _tell_stuck(stuck: list[dict]) -> None:
    said = db.get_setting("trash_stuck", {}) or {}
    said = said if isinstance(said, dict) else {}
    keep = {k: v for k, v in said.items() if os.path.lexists(config.TRASH_DIR / str(k))}
    new = [e for e in stuck if e["name"] not in keep]
    keep.update({e["name"]: time.time() for e in new})
    if keep != said:
        db.set_setting("trash_stuck", keep)
    if new:
        words = stuck_words(new)
        tell = WORDS["trash_stuck_tell"].format(which="it does" if len(new) == 1 else "they do")
        db.notify(None, "warn", f"{words} {tell}")
        events.emit("error", f"the trash: {words} ({', '.join(e['name'] for e in new)[:400]} in {config.TRASH_DIR})")


def purge_trash(now: float, dry: bool, gone) -> list[dict]:
    """The trash past `trash_keep_days` (the daily housekeeping and the auto op `trash_old`)."""
    from . import orchestrator
    cut = now - trash_keep_days() * DAY
    root = config.TRASH_DIR
    if root.is_symlink() or not root.is_dir():
        return []
    stuck = []
    for p in list(root.iterdir()):
        try:
            st = p.lstat()
        except OSError:
            continue
        meta = _trash_meta(p)
        if _deleted_at(p, st, meta) < cut:
            n = _entry_bytes(p, st, time.monotonic() + 30)[0]
            if dry or orchestrator._remove(p):
                gone("trash", n)
            else:
                stuck.append(stuck_entry(p, meta))
    if not dry:
        _tell_stuck(stuck)
    return stuck


_trash_sizes: dict[str, tuple] = {}
_trash_slow: set[str] = set()


def _entry_bytes(p: pathlib.Path, st: os.stat_result, deadline: float) -> tuple[int, bool]:
    from . import resources
    key = (st.st_ino, st.st_ctime)
    seen = _trash_sizes.get(p.name)
    if seen and seen[:2] == key:
        return seen[2], False
    began = time.monotonic() < deadline
    n, _files, partial = resources.du(p, deadline)
    if len(_trash_slow) > 2000:
        _trash_slow.clear()
    if partial:
        if began:
            _trash_slow.add(p.name)
    else:
        _trash_slow.discard(p.name)
        if len(_trash_sizes) > 2000:
            _trash_sizes.clear()
        _trash_sizes[p.name] = (*key, n)
    return n, partial


def trash_entries(now: float | None = None, budget_s: float = 5.0) -> list[dict]:
    """The trash, newest first: {name, label, business_id, market_id, deleted_at, due_at, bytes, partial} — each entry walked once (stat-only, at most `budget_s` for all the new ones)."""
    now = now or time.time()
    keep = trash_keep_days() * DAY
    root = config.TRASH_DIR
    if root.is_symlink() or not root.is_dir():
        return []
    deadline = time.monotonic() + budget_s
    out = []
    for p in sorted(root.iterdir(), key=lambda p: p.name in _trash_slow):
        try:
            st = p.lstat()
        except OSError:
            continue
        meta = _trash_meta(p)
        at = _deleted_at(p, st, meta)
        n, partial = _entry_bytes(p, st, deadline)
        out.append({"name": p.name, "label": trash_label(p, meta), "business_id": meta.get("business_id"),
                    "market_id": meta.get("market_id"), "kind": meta.get("kind"),
                    "deleted_at": at, "due_at": at + keep, "bytes": n,
                    "partial": partial, "link": p.is_symlink(),
                    "identity": (st.st_dev, st.st_ino, st.st_ctime_ns)})
    out.sort(key=lambda e: -e["deleted_at"])
    return out


def _trash_pressure_bytes(*, active: bool = False, already_freed: int = 0, freeing: int = 0) -> int:
    if not setting("trash_pressure_purge"):
        return 0
    pct = int(setting("maintenance_disk_pct"))
    if pct <= 0:
        return 0
    from . import disk_space, resources
    rows = resources.measure_disks([config.TRASH_DIR])
    if not rows or not rows[0]["total"]:
        return 0
    row = rows[0]
    free, used_pct = int(row["free"]), float(row["pct_used"])
    given = max(0, int(freeing)) + (max(0, int(already_freed)) if disk_space.is_container(row) else 0)
    if given:
        free = min(int(row["total"]), free + given)
        used_pct = 100.0 * (1 - free / row["total"])
    if used_pct < (pct - DISK_REARM_POINTS if active else pct):
        return 0
    target_free = int(row["total"] * (100 - pct + DISK_REARM_POINTS) / 100)
    return max(0, target_free - free)


def trash_space_plan(now: float | None = None, *, pressure_active: bool = False, budget_s: float = 5.0,
                     already_freed: int = 0, freeing: int = 0) -> dict:
    """Oldest-first early purge, explicitly opted into by a cap or pressure setting."""
    now = time.time() if now is None else now
    cap = int(setting("trash_max_mb")) * 1024 * 1024
    pressure = _trash_pressure_bytes(active=pressure_active, already_freed=already_freed, freeing=freeing)
    out = {"entries": [], "bytes": 0, "count": 0, "needed": 0, "pressure": bool(pressure), "unmeasured": 0}
    if not cap and not pressure:
        return out
    es = trash_entries(now, budget_s)
    expired = sum(e["bytes"] for e in es if e["due_at"] < now)
    if pressure and expired:
        pressure = _trash_pressure_bytes(active=pressure_active, already_freed=already_freed, freeing=freeing + expired)
        out["pressure"] = bool(pressure)
    kept = [e for e in es if e["due_at"] >= now and not e["partial"]]
    out["unmeasured"] = n = sum(1 for e in es if e["due_at"] >= now and e["partial"])
    if n:
        out["said"] = WORDS["trash_unmeasured"].format(n=n, s=_s(n), it="it" if n == 1 else "them")
    total = sum(e["bytes"] for e in kept)
    needed = max(max(0, total - cap) if cap else 0, pressure)
    out["needed"] = needed
    floor = float(setting("trash_min_keep_hours")) * 3600
    for e in sorted(kept, key=lambda e: (e["deleted_at"], e["name"])):
        if out["bytes"] >= needed:
            break
        if now - e["deleted_at"] < floor:
            continue
        out["entries"].append(e)
        out["bytes"] += e["bytes"]
        out["count"] += 1
    return out


def purge_trash_space(now: float, dry: bool, gone, already_freed: int = 0) -> list[dict]:
    """Apply the enabled space policy under the caller's housekeeping lock."""
    from . import orchestrator
    stuck = []
    removed = 0

    def before() -> dict:
        return {"freeing": already_freed} if dry else {"already_freed": already_freed + removed}

    plan = trash_space_plan(now, **before())
    for e in plan["entries"]:
        current = trash_space_plan(now, pressure_active=plan["pressure"], budget_s=0.5, **before())
        if e["name"] not in {x["name"] for x in current["entries"]}:
            continue
        if config.TRASH_DIR.is_symlink():
            break
        p = config.TRASH_DIR / e["name"]
        try:
            st = p.lstat()
        except FileNotFoundError:
            continue
        if (st.st_dev, st.st_ino, st.st_ctime_ns) != e["identity"]:
            continue
        if now - _deleted_at(p, st, _trash_meta(p)) < float(setting("trash_min_keep_hours")) * 3600:
            continue
        if dry or orchestrator._remove(p):
            gone("trash", e["bytes"])
            removed += 0 if dry else e["bytes"]
        else:
            stuck.append(stuck_entry(p))
    if not dry:
        _tell_stuck(stuck)
    return stuck


def _trash_child(name: str) -> pathlib.Path:
    if not name or "/" in name or "\\" in name or name in (".", "..") or "\0" in name:
        raise HTTPException(404, WORDS["trash_missing"])
    p = config.TRASH_DIR / name
    try:
        p.lstat()
    except OSError:
        raise HTTPException(404, WORDS["trash_missing"]) from None
    if p.parent != config.TRASH_DIR:
        raise HTTPException(404, WORDS["trash_missing"])
    return p


def delete_trash(names: list[str] | None = None, *, missing_ok: bool = False) -> dict:
    from . import orchestrator, resources
    out = {"count": 0, "bytes": 0, "failed": 0, "kept": 0}
    with orchestrator._housekeep_lock:
        root = config.TRASH_DIR
        if root.is_symlink() or not root.is_dir():
            return out
        if names is None:
            targets = list(root.iterdir())
        else:
            targets = []
            for n in dict.fromkeys(str(x) for x in names):
                try:
                    targets.append(_trash_child(n))
                except HTTPException:
                    if not missing_ok:
                        raise
            named = {p.name for p in targets}
            out["kept"] = sum(1 for p in root.iterdir() if p.name not in named)
        stuck = []
        for p in targets:
            n = orchestrator._du(p)
            if orchestrator._remove(p):
                out["count"] += 1
                out["bytes"] += n
            else:
                out["failed"] += 1
                stuck.append(stuck_entry(p))
    if stuck:
        out["stuck"] = stuck
        out["stuck_words"] = stuck_words(stuck)
    resources.invalidate_sizes()
    return out



def _db_files() -> int:
    total = 0
    for suffix in ("", "-wal"):
        try:
            total += os.path.getsize(str(config.DB_PATH) + suffix)
        except OSError:
            pass
    return total


def db_facts() -> dict:
    """{bytes (db + wal), page_size, pages, free_pages, reclaimable, auto_vacuum}."""
    c = db.connect()
    ps = int(c.execute("PRAGMA page_size").fetchone()[0])
    pages = int(c.execute("PRAGMA page_count").fetchone()[0])
    free = int(c.execute("PRAGMA freelist_count").fetchone()[0])
    av = int(c.execute("PRAGMA auto_vacuum").fetchone()[0])
    return {"bytes": _db_files(), "page_size": ps, "pages": pages, "free_pages": free, "reclaimable": free * ps,
            "auto_vacuum": {0: "none", 1: "full", 2: "incremental"}.get(av, str(av))}


def checkpoint(tries: int = 1) -> dict:
    """PRAGMA wal_checkpoint(TRUNCATE) under the app's write lock (in-process writers wait; readers may make it busy — accepted, retried `tries` times)."""
    before = _db_files()
    busy = 1
    with db._write_lock:
        c = db.connect()
        c.commit()
        c.execute("PRAGMA busy_timeout=5000")
        try:
            for i in range(max(1, tries)):
                busy = int(c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0])
                if not busy:
                    break
                time.sleep(0.5 * (i + 1))
        finally:
            c.execute("PRAGMA busy_timeout=30000")
    return {"busy": bool(busy), "bytes": max(0, before - _db_files())}


INCREMENTAL_PAGES = 4096
INCREMENTAL_SLICES = 256


def incremental_vacuum() -> int:
    if db_facts()["auto_vacuum"] != "incremental":
        return 0
    before = _db_files()
    for _ in range(INCREMENTAL_SLICES):
        with db._write_lock:
            c = db.connect()
            c.commit()
            c.execute(f"PRAGMA incremental_vacuum({INCREMENTAL_PAGES})").fetchall()
            c.commit()
            left = int(c.execute("PRAGMA freelist_count").fetchone()[0])
        if not left:
            break
    checkpoint(tries=2)
    return max(0, before - _db_files())


def vacuum_refusal(facts: dict | None = None) -> str | None:
    """Why the database cannot be compacted now (None = it can)."""
    from . import orchestrator, ram, resources
    f = facts or db_facts()
    if f["bytes"] > VACUUM_MAX_BYTES:
        return (f"the database is {fmt(f['bytes'])} — over {fmt(VACUUM_MAX_BYTES)} the app would stop for too long; ask "
                "HyperC support to compact it")
    if codex_runner.running() or db.q1("SELECT id FROM runs WHERE status='running' AND kind!='scheduler' LIMIT 1"):
        return "a robot is working — compact the database when no robot runs (it pauses the whole app)"
    with ram._lock:
        heavy = bool(ram._ops)
    if heavy:
        return "a memory-heavy operation runs (a collector, a P34 request or a data profile) — try again when it ends"
    if any(lk.locked() for lk in list(orchestrator._fit_locks.values())):
        return "a P34 fit is being sent — try again in a minute"
    from . import disk_space
    try:
        u = disk_space.usage(config.DB_PATH.parent, measure=_statvfs_usage)
        free = u.free
    except OSError:
        u, free = None, 0
    th = resources.thresholds()
    crit = (resources.disk_lines({"total": u.total, "source": u.source}, th)[1] if u is not None
            else th["disk_critical_gb"] * resources.GB)
    need = 2.5 * f["bytes"] + crit
    if free < need:
        return f"compacting needs {fmt(need)} free on the disk for a while ({fmt(free)} free) — free disk space first"
    return None


def vacuum() -> dict:
    """VACUUM (and from then on incremental auto-vacuum) under the app's write lock, then a TRUNCATE checkpoint; the bytes freed measured after it."""
    why = vacuum_refusal()
    if why:
        raise RuntimeError(why)
    before = _db_files()
    with db._write_lock:
        c = db.connect()
        c.commit()
        c.execute("PRAGMA auto_vacuum=INCREMENTAL")
        c.execute("VACUUM")
        c.commit()
    ck = checkpoint(tries=3)
    after = _db_files()
    return {"bytes": max(0, before - after), "count": 1, "busy": ck["busy"]}


def _old_rows_where(now: float) -> tuple[str, tuple, str, tuple]:
    from . import orchestrator
    ev = ("SELECT id FROM events WHERE ts<? AND kind IN ('error','escalation')", (now - OLD_EVENTS_DAYS * DAY,))
    keep = orchestrator._resumable_threads()
    marks = ",".join("?" * len(keep)) or "''"
    runs = (f"status NOT IN ('queued','running') AND kind!='scheduler' AND COALESCE(ended_at, created_at)<? "
            f"AND prompt!='' AND prompt NOT LIKE '(prompt removed by maintenance%' "
            f"AND COALESCE(meta,'') NOT LIKE '%\"limit_resume\": true%' "
            f"AND (thread_id IS NULL OR thread_id NOT IN ({marks})) "
            f"AND id NOT IN (SELECT r.id FROM runs r WHERE r.kind='main' AND r.created_at=(SELECT MAX(created_at) "
            f"FROM runs WHERE business_id=r.business_id AND kind='main'))")
    return ev[0], ev[1], runs, (now - OLD_PROMPTS_DAYS * DAY, *keep)


def old_rows_plan(now: float | None = None) -> dict:
    now = now or time.time()
    ev_sql, ev_args, runs_where, runs_args = _old_rows_where(now)
    e = db.q1(f"SELECT COUNT(*) n, COALESCE(SUM(LENGTH(text) + LENGTH(COALESCE(data,''))), 0) b FROM events WHERE id IN "
              f"({ev_sql})", ev_args) or {}
    r = db.q1(f"SELECT COUNT(*) n, COALESCE(SUM(LENGTH(prompt)), 0) b FROM runs WHERE {runs_where}", runs_args) or {}
    items = []
    if e.get("n"):
        items.append({"target": "events", "label": f"error and escalation lines older than {OLD_EVENTS_DAYS} days",
                      "bytes": int(e["b"]), "count": int(e["n"])})
    if r.get("n"):
        items.append({"target": "runs.prompt", "label": f"the prompts of robot runs that ended over {OLD_PROMPTS_DAYS} "
                                                        "days ago (the runs stay in History)",
                      "bytes": int(r["b"]), "count": int(r["n"])})
    return {"items": items, "bytes": sum(i["bytes"] for i in items), "count": sum(i["count"] for i in items)}


def old_rows_apply(now: float | None = None) -> dict:
    now = now or time.time()
    plan = old_rows_plan(now)
    ev_sql, ev_args, runs_where, runs_args = _old_rows_where(now)
    n = 0
    while True:
        k = db.connect().execute(f"SELECT COUNT(*) FROM ({ev_sql} LIMIT 5000)", ev_args).fetchone()[0]
        if not k:
            break
        db.x(f"DELETE FROM events WHERE id IN ({ev_sql} LIMIT 5000)", ev_args)
        n += k
    stamp = time.strftime("%Y-%m-%d", time.gmtime(now))
    db.x(f"UPDATE runs SET prompt=? WHERE {runs_where}", (f"(prompt removed by maintenance {stamp})", *runs_args))
    return {"bytes": plan["bytes"], "count": plan["count"]}



def _dev(path: Any) -> int | None:
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def app_usage() -> dict:
    from . import footprint, resources
    sz = resources.sizes()
    items = sz["items"]
    by_dev: dict[int, int] = {}
    data_by_dev: dict[int, int] = {}
    parts = []
    partial = False
    ready = bool(items) and sz["at"] >= _STARTED

    def add(path: Any, n: int, data: bool = False) -> None:
        d = _dev(path)
        if d is not None:
            by_dev[d] = by_dev.get(d, 0) + int(n or 0)
            if data:
                data_by_dev[d] = data_by_dev.get(d, 0) + int(n or 0)

    for key, (label, path) in resources.app_dirs().items():
        it = items.get(key)
        if not it or it.get("bytes") is None:
            ready = False
            continue
        partial = partial or bool(it.get("partial"))
        add(path if pathlib.Path(path).exists() else config.HOME, it["bytes"])
        parts.append({"key": key, "label": label, "bytes": int(it["bytes"])})
    stored = {r["business_id"]: footprint._disk_row(r) for r in db.q("SELECT * FROM business_disk")}
    for b in db.businesses(include_archived=True):
        d = footprint.known_disk(b["id"], stored=stored, walked=items)
        if not d:
            if b["status"] != "archived":
                ready = False
            continue
        n = (sum(int((d["parts"].get(k) or {}).get("bytes") or 0) for k in footprint.IN_FOLDER)
             if d.get("parts") else int(d["total"]))
        add(b["folder"] if os.path.exists(b["folder"]) else config.WORKDIR, n, data=True)
        parts.append({"key": f"b:{b['id']}", "label": b["name"], "bytes": n, "archived": b["status"] == "archived"})
    return {"by_dev": by_dev, "data_by_dev": data_by_dev, "total": sum(by_dev.values()), "ready": ready,
            "partial": partial, "parts": parts}


def _disks() -> list[dict]:
    from . import resources
    s = resources.sample() or {}
    keys = ("paths", "total", "free", "pct_used", "pct_free", "level")
    return [{k: d.get(k) for k in keys} | ({k: d.get(k) for k in ("source", "plan", "data_separate", "words")}
                                           if d.get("source") == "container" else {})
            for d in s.get("disks") or []]


_other: dict[str, Any] = {"at": 0.0, "items": [], "running": False}


def other_items(limit: int = 3, *, wait: bool = False) -> list[dict]:
    ws = pathlib.Path(getattr(config, "_WORKSPACE", "/workspace"))
    try:
        if not ws.is_dir() or not config.HOME.resolve().is_relative_to(ws.resolve()):
            return []
    except OSError:
        return []
    if time.time() - _other["at"] < 600:
        return _other["items"][:limit]
    if wait:
        _walk_other(ws)
    elif not _other["running"]:
        _other["running"] = True
        threading.Thread(target=_walk_other, args=(ws,), daemon=True, name="maintenance-other").start()
    return _other["items"][:limit]


def _walk_other(ws: pathlib.Path) -> None:
    from . import resources
    try:
        mine = {config.HOME.resolve(), config.WORKDIR.resolve()}
        deadline = time.monotonic() + OTHER_WALK_S
        out = []
        try:
            ents = list(ws.iterdir())
        except OSError:
            ents = []
        for p in ents:
            try:
                rp = p if p.is_symlink() else p.resolve()
            except OSError:
                continue
            if any(rp == m or m.is_relative_to(rp) for m in mine):
                continue
            n, _f, partial = resources.du(p, deadline)
            if n:
                out.append({"name": p.name + ("/" if p.is_dir() and not p.is_symlink() else ""), "bytes": n,
                            "partial": partial})
        out.sort(key=lambda x: -x["bytes"])
        _other.update(at=time.time(), items=out[:10])
    finally:
        _other["running"] = False


def disk_view(usage: dict | None = None, disks: list[dict] | None = None) -> dict:
    """The disk rows with the app's share: [{paths, total, free, used, pct_used, level, app, other, line}], the worst row, the app's total and the words."""
    usage = usage if usage is not None else app_usage()
    disks = disks if disks is not None else _disks()
    rows = []
    from . import disk_space
    for d in disks:
        dev = _dev((d.get("paths") or [config.HOME])[0])
        used = max(0, int(d.get("total") or 0) - int(d.get("free") or 0))
        mine = int(usage["by_dev"].get(dev, 0)) if dev is not None else 0
        if d.get("data_separate") and dev is not None:
            mine -= int((usage.get("data_by_dev") or {}).get(dev, 0))
        app = min(used, max(0, mine)) if dev is not None else 0
        pct = float(d.get("pct_used") or 0)
        if disk_space.is_container(d):
            f = disk_space.fmt
            used_w = (d.get("words") or disk_space.words(d))["used"]
            line = (WORDS["disk_row_ws"].format(used=used_w, pct=pct, app=f(app), other=f(used - app),
                                                free=f(d.get("free"))) if usage["ready"] else
                    f"{used_w} ({pct:.0f}%), {f(d.get('free'))} free — {WORDS['disk_unknown']}")
        else:
            line = (WORDS["disk_row"].format(pct=pct, app=fmt(app), other=fmt(used - app),
                                             free=fmt(d.get("free"))) if usage["ready"] else
                    f"{pct:.0f}% used, {fmt(d.get('free'))} free — {WORDS['disk_unknown']}")
        rows.append({"paths": d.get("paths") or [], "total": d.get("total"), "free": d.get("free"), "used": used,
                     "pct_used": d.get("pct_used"), "level": d.get("level") or "ok", "app": app, "other": used - app,
                     "line": line, "source": d.get("source") or "filesystem", "plan": d.get("plan"),
                     "data_separate": bool(d.get("data_separate"))})
    worst = max(rows, key=lambda r: (float(r["pct_used"] or 0)), default=None)
    return {"rows": rows, "worst": worst, "app": usage["total"], "ready": usage["ready"]}



def browser_cache_plan() -> dict:
    """The Chromium caches of the businesses' profiles (stat-only; browser.CACHE_DIRS)."""
    from . import browser, resources
    root = config.HOME / "browser"
    items = []
    if root.is_dir() and not root.is_symlink():
        deadline = time.monotonic() + 5
        for p in sorted(root.iterdir()):
            if p.name == "_global" or p.is_symlink() or not p.is_dir():
                continue
            n = 0
            for base in (p, p / "Default"):
                for c in browser.CACHE_DIRS:
                    d = base / c
                    if d.is_dir() and not d.is_symlink():
                        n += resources.du(d, deadline)[0]
            if n:
                items.append({"target": p.name, "label": p.name, "bytes": n, "count": 1})
    return {"items": items, "bytes": sum(i["bytes"] for i in items), "count": len(items)}


def browser_cache_apply() -> dict:
    from . import browser
    ids = [i["target"] for i in browser_cache_plan()["items"]]
    if not ids:
        return {"bytes": 0, "count": 0}
    out = browser.trim_cache(ids)
    return {"bytes": int(out.get("bytes") or 0), "count": int(out.get("count") or 0), "skipped": out.get("skipped") or []}


def _archived(min_days: float = 0) -> list[dict]:
    from . import archive
    now = time.time()
    out = []
    for b in db.q("SELECT id FROM businesses WHERE status='archived' ORDER BY created_at"):
        b = db.business(b["id"])
        if not b:
            continue
        at = float(archive.info(b).get("at") or b.get("updated_at") or now)
        if now - at >= min_days * DAY:
            out.append({**b, "archived_at": at})
    return out


def archived_menu_runs_plan() -> dict:
    from . import cleanup
    rows = cleanup.due_menu_runs(archived=True)
    names = {b["id"]: b["name"] for b in db.q("SELECT id, name FROM businesses")}
    by: dict[str, dict] = {}
    for r in rows:
        x = by.setdefault(r["business_id"], {"target": r["business_id"], "label": names.get(r["business_id"], "?"),
                                             "bytes": 0, "count": 0})
        x["bytes"] += r["bytes"]
        x["count"] += 1
    items = sorted(by.values(), key=lambda x: -x["bytes"])
    return {"items": items, "bytes": sum(i["bytes"] for i in items), "count": sum(i["count"] for i in items)}


def archived_menu_runs_apply() -> dict:
    from . import cleanup, footprint
    plan = archived_menu_runs_plan()
    sizes: dict = {}
    n = cleanup.trim_menu_runs(dry=False, sizes=sizes, archived=True)
    for i in plan["items"]:
        footprint.refresh(i["target"])
    return {"bytes": int(sizes.get("menu_runs") or plan["bytes"]), "count": n}


def archived_delete_plan(bid: str | None = None) -> dict:
    from . import footprint
    items = []
    for b in _archived(0 if bid else ARCHIVED_DELETE_DAYS):
        if bid and b["id"] != bid:
            continue
        d = footprint.known_disk(b["id"]) or {}
        n = int(d.get("total") or 0)
        if bid or n >= THRESHOLDS["archived_delete"]:
            items.append({"target": b["id"], "label": b["name"], "bytes": n, "count": 1,
                          "archived_at": b["archived_at"], "measured": bool(d)})
    return {"items": items, "bytes": sum(i["bytes"] for i in items), "count": len(items)}


def archived_delete_apply(bid: str) -> dict:
    """The same steps as DELETE /api/businesses/{id}, then its trash entry purged at once (deleting alone frees nothing for `trash_keep_days`)."""
    from . import browser, businesses, footprint, ledger, orchestrator, ram, watch
    b = db.business(bid)
    if not b:
        raise RuntimeError(WORDS["job_gone"])
    if b["status"] != "archived":
        raise RuntimeError(f"“{b['name']}” is not archived any more — delete it from its own page if you want to")
    held = ledger.delete_refusal(b)
    if held:
        raise RuntimeError(held)
    n = int((footprint.known_disk(bid) or {}).get("total") or 0)
    codex_runner.stop_business(bid, "deleted")
    ram.stop_business(bid, "the business was deleted")
    browser.forget(bid)
    entry = businesses.delete(bid)
    footprint.forget(bid)
    watch.forget(bid)
    freed = 0
    if entry is not None:
        with orchestrator._housekeep_lock:
            freed = orchestrator._du(entry)
            if not orchestrator._remove(entry):
                freed = 0
    return {"bytes": freed or n, "count": 1}



def _trash_old_plan(now: float | None = None) -> dict:
    from . import orchestrator
    now = now or time.time()
    found: list[int] = []
    with orchestrator._housekeep_lock:
        purge_trash(now, True, lambda kind, n=0: found.append(n))
    return {"items": [], "bytes": sum(found), "count": len(found)}


def _trash_apply(purge, **kw) -> dict:
    """An auto op over the trash: {bytes, count} and, when something failed, `error` (the pass's clean-up clock retries) — `stuck` when it was only entries the app cannot remove (the others went)."""
    from . import orchestrator, resources
    found: list[int] = []
    error, stuck = "", []
    with orchestrator._housekeep_lock:
        try:
            stuck = purge(time.time(), False, lambda kind, n=0: found.append(n), **kw)
        except OSError as e:
            error = str(e)
    if found:
        resources.invalidate_sizes()
    if stuck:
        error = stuck_error(stuck)
    return {"bytes": sum(found), "count": len(found), **({"error": error} if error else {}),
            **({"stuck": len(stuck)} if stuck else {})}


def _trash_old_apply() -> dict:
    return _trash_apply(purge_trash)


def _p34_requests_apply() -> dict:
    from . import disk_space, orchestrator, p34_request, resources
    with orchestrator._housekeep_lock:
        out = p34_request.prune()
    if out["deleted"]:
        resources.invalidate_sizes()
    dev = disk_space._dev(config.TRASH_DIR)
    same = bool(out["bytes"]) and dev is not None and disk_space._dev(p34_request.root()) == dev
    return {"bytes": int(out["bytes"]), "count": int(out["deleted"]), **({"trash_disk": True} if same else {})}


def _trash_space_apply(already_freed: int = 0) -> dict:
    """`already_freed`: what the auto op `trash_old` removed just before (_auto_ops — purge_trash_space)."""
    return _trash_apply(purge_trash_space, already_freed=already_freed)


def _trash_all_plan() -> dict:
    es = trash_entries(budget_s=5.0)
    return {"items": [{"target": e["name"], "label": e["label"], "bytes": e["bytes"], "count": 1} for e in es],
            "bytes": sum(e["bytes"] for e in es), "count": len(es)}


def _checkpoint_apply() -> dict:
    ck = checkpoint()
    freed = ck["bytes"] + incremental_vacuum()
    return {"bytes": freed, "count": 1}


def _data_leftovers_plan() -> dict:
    from . import data_clean
    p = data_clean.plan()
    return {k: p[k] for k in ("items", "bytes", "count")}


def _data_leftovers_apply() -> dict:
    from . import data_clean
    return data_clean.apply(_bg.get("pass_id"))


def _vacuum_plan() -> dict:
    f = db_facts()
    return {"items": [{"target": "state.db", "label": "the app's database", "bytes": f["reclaimable"], "count": 1}],
            "bytes": f["reclaimable"], "count": 1 if f["reclaimable"] else 0, "refusal": vacuum_refusal(f),
            "pause_s": max(1, round(f["bytes"] / VACUUM_RATE))}


OPS: dict[str, dict] = {
    "p34_requests": {"auto": True, "title": "Prepared P34 requests nothing uses any more",
                     "plan": lambda: {"items": [], "bytes": 0, "count": 0},
                     "apply": lambda target=None: _p34_requests_apply()},
    "trash_old": {"auto": True, "title": "Trash past its keeping time",
                  "plan": lambda: _trash_old_plan(), "apply": lambda target=None: _trash_old_apply()},
    "trash_space": {"auto": True, "title": "Trash allowed by your space policy",
                    "plan": lambda: trash_space_plan(),
                    "apply": lambda target=None, already_freed=0: _trash_space_apply(already_freed)},
    "db_checkpoint": {"auto": True, "title": "Database journal given back to the disk",
                      "plan": lambda: {"items": [], "bytes": 0, "count": 1},
                      "apply": lambda target=None: _checkpoint_apply()},
    "browser_cache": {"auto": True, "title": "Browser caches of markets with no open browser",
                      "plan": browser_cache_plan, "apply": lambda target=None: browser_cache_apply()},
    "data_leftovers": {"auto": True, "data": True,
                       "title": "Leftovers in the business folders (business data near your plan's limit)",
                       "plan": _data_leftovers_plan, "apply": lambda target=None: _data_leftovers_apply()},
    "trash_all": {"auto": False, "title": "Empty the trash",
                  "why": "Deleted markets and past menus ({n} item{s}: {names}) wait in the trash. Deleting them gives "
                         "the space back now. They cannot be restored afterwards.",
                  "confirm": "Delete {names} from the trash ({bytes}, {n} folder{s}) for good? Deleted items "
                             "cannot be restored. A market deleted after this proposal stays in the trash.",
                  "plan": _trash_all_plan, "apply": None},
    "db_vacuum": {"auto": False, "title": "Compact the app's database",
                  "why": "{bytes} of the database file is empty space left by deleted rows. Compacting rewrites the "
                         "file without it (the app pauses about {pause} s meanwhile) and keeps it compact from then on.",
                  "confirm": "Compact the database now? The app pauses about {pause} s while it rewrites the file.",
                  "plan": _vacuum_plan, "apply": lambda target=None: vacuum()},
    "db_old_rows": {"auto": False, "title": "Clear old error lines and old robot prompts",
                    "why": "Error and escalation lines older than {ev} days and the prompts of runs that ended over {pr} "
                           "days ago ({count} rows) take {bytes} in the database; the runs themselves stay in History.",
                    "confirm": "Clear these {count} old rows ({bytes})? The runs stay in History without their prompt.",
                    "plan": old_rows_plan, "apply": lambda target=None: old_rows_apply()},
    "archived_menu_runs": {"auto": False, "title": "Trim archived markets' old menu folders",
                           "why": "Archived markets keep every menu folder whole ({names}); like a live market, all but "
                                  "the newest keep only MENU.md and NOTES.md.",
                           "confirm": "Trim the old menu folders of {names} ({bytes})?",
                           "plan": archived_menu_runs_plan, "apply": lambda target=None: archived_menu_runs_apply()},
    history_cleanup.OP: {"auto": False, "title": "Move past menus to Trash", "plan": history_cleanup.propose,
                         "apply": None},
    "archived_delete": {"auto": False, "title": "Delete the archived market “{name}”",
                        "why": "Archived {days} days ago; on disk: {bytes}. Deleting it removes it from the app for "
                               "good — its folder is deleted at once, not kept in the trash.",
                        "confirm": "Delete the archived market “{name}” and its folder ({bytes}) for good? It cannot be "
                                   "restored: the folder is deleted at once, not kept in the trash.",
                        "plan": lambda target=None: archived_delete_plan(target),
                        "apply": lambda target=None: archived_delete_apply(target)},
}
CONFIRM_OPS = tuple(k for k, v in OPS.items() if not v["auto"])
AUTO_OPS = tuple(k for k, v in OPS.items() if v["auto"])


def _plan(op: str, target: str | None = None) -> dict:
    fn = OPS[op]["plan"]
    return fn(target) if op in PER_BUSINESS else fn()


def _names(items: list[dict], most: int = 4) -> str:
    shown = [f"“{i['label']}”" for i in items[:most]]
    more = len(items) - len(shown)
    if more > 0:
        return ", ".join(shown) + f" and {more} more"
    return ", ".join(shown[:-1]) + (" and " if len(shown) > 1 else "") + (shown[-1] if shown else "")


def _proposal_targets(plan: dict, item: dict | None) -> list[str]:
    if not item:
        return _targets(plan)
    return [item["target"], item["key"]] if "key" in item else [item["target"]]


def _targets(plan: dict) -> list[str]:
    """What an app op's plan touches, by name (trash entries, businesses, the database's parts) — kept with the proposal, so Apply does exactly what the member confirmed (apply_op)."""
    return [str(i["target"]) for i in plan.get("items") or [] if i.get("target")]


def _words(op: str, plan: dict, item: dict | None = None) -> dict:
    """An app op's title, why and confirm words for a plan."""
    spec = OPS[op]
    if op == history_cleanup.OP and item:
        return {"title": spec["title"], "why": item["line"] + ". " + history_cleanup.WARNING,
                "confirm": f"Move to Trash? {item['line']}\n\n{history_cleanup.WARNING} "
                           "Disk space may stay in use until Trash is emptied."}
    names = _names(plan["items"])
    kv = {"n": plan["count"], "s": _s(plan["count"]),
          "bytes": fmt((item or plan)["bytes"]) if (item or {}).get("measured", True) else WORDS["size_unknown"],
          "count": plan["count"], "ev": OLD_EVENTS_DAYS, "pr": OLD_PROMPTS_DAYS, "names": names or "—",
          "pause": plan.get("pause_s", 1), "name": (item or {}).get("label", ""),
          "days": int((time.time() - float((item or {}).get("archived_at") or time.time())) // DAY)}
    return {"title": spec["title"].format(**kv), "why": spec.get("why", "").format(**kv),
            "confirm": spec.get("confirm", "").format(**kv)}



def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    r = dict(r)
    r["detail"] = db.jload(r.get("detail"), {}) or {}
    r["result"] = db.jload(r.get("result"), {}) or {}
    return r


def proposal(pid: int) -> dict | None:
    return _row(db.q1("SELECT * FROM maintenance_proposals WHERE id=?", (pid,)))


def proposals(statuses: tuple = OPEN_STATES, limit: int = 200) -> list[dict]:
    marks = ",".join("?" * len(statuses))
    return [_row(r) for r in db.q(f"SELECT * FROM maintenance_proposals WHERE status IN ({marks}) ORDER BY "
                                  f"created_at DESC, id DESC LIMIT ?", (*statuses, limit))]


def _set(pid: int, **fields: Any) -> None:
    for k in ("detail", "result"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = db.jdump(fields[k])
    fields["updated_at"] = time.time()
    db.update("maintenance_proposals", "id", pid, fields)


def _app_proposals(pass_id: int) -> list[int]:
    """Each confirm op over its threshold opens (or refreshes) one proposal of the app's; one under it expires."""
    now = time.time()
    touched = []
    for op in CONFIRM_OPS:
        try:
            plan = _plan(op)
        except Exception as e:
            events.emit("error", f"maintenance: planning {op} failed: {e}")
            continue
        items = plan["items"] if op in PER_BUSINESS else [None]
        with _lock:
            touched += _refresh_op(op, plan, items, pass_id, now)
    return touched


def dismissed_lately(kind: str, op: str, bid: str | None, title: str = "",
                     now: float | None = None) -> dict | None:
    now = now or time.time()
    rows = db.q("SELECT * FROM maintenance_proposals WHERE status='dismissed' AND kind=? AND op=? AND "
                "COALESCE(business_id,'')=? AND decided_at>? ORDER BY decided_at DESC LIMIT 20",
                (kind, op if kind == "app_op" else "", bid or "", now - DISMISS_QUIET_DAYS * DAY))
    for r in rows:
        if kind == "app_op" or (r["title"] or "").strip().lower() == (title or "").strip().lower():
            return _row(r)
    return None


def _quiet(d: dict | None, n: int) -> bool:
    """A dismissed proposal stays quiet while its bytes have not doubled."""
    return bool(d) and n < 2 * max(1, int(d.get("bytes_estimate") or 0))


def _refresh_op(op: str, plan: dict, items: list, pass_id: int, now: float) -> list[int]:
    """One confirm op's proposals opened, refreshed or expired by its plan (under _lock)."""
    touched = []
    mine = [p for p in proposals() if p["kind"] == "app_op" and p["op"] == op]
    live = {(p["business_id"] or ""): p for p in mine if p["status"] == "open" and p["id"] not in _busy}
    busy_targets = {(p["business_id"] or "") for p in mine if p["id"] in _busy}
    seen = set()
    for item in items:
        target = (item or {}).get("target") or ""
        n = int((item or plan)["bytes"])
        if n < THRESHOLDS[op] and (item or {}).get("scope") != "marked":
            continue
        seen.add(target)
        if target in busy_targets and target not in live:
            continue
        p = live.get(target)
        if not p and _quiet(dismissed_lately("app_op", op, target or None, now=now), n):
            continue
        w = _words(op, plan, item)
        detail = {**((p or {}).get("detail") or {}), "target": target or None, "confirm": w["confirm"],
                  "targets": _proposal_targets(plan, item)}
        if p:
            _set(p["id"], pass_id=pass_id, title=w["title"], why=w["why"], bytes_estimate=n, detail=detail,
                 by="app")
            touched.append(p["id"])
        else:
            touched.append(db.insert("maintenance_proposals", {
                "pass_id": pass_id, "created_at": now, "updated_at": now, "kind": "app_op", "op": op,
                "business_id": target or None, "title": w["title"], "why": w["why"], "bytes_estimate": n,
                "detail": db.jdump(detail), "by": "app", "status": "open"}))
    for target, p in live.items():
        if target not in seen and p["by"] == "app" and not (p["detail"] or {}).get("robot"):
            _set(p["id"], status="expired", decided_at=now, decided_by="the app",
                 result={"said": WORDS["expired_small"]})
    return touched


def validate_proposals(items: Any, *, already: int = 0) -> tuple[list[dict], list[str]]:
    """The research's proposals: (the clean ones, every problem)."""
    from . import secretscan
    errs: list[str] = []
    out: list[dict] = []
    if not isinstance(items, list):
        return [], ["proposals must be a list of objects"]
    if already + len(items) > PROPOSALS_MAX:
        errs.append(f"at most {PROPOSALS_MAX} proposals a pass ({already} made already, {len(items)} more given)")
        items = items[:max(0, PROPOSALS_MAX - already)]
    values = secretscan.own_values()
    for i, p in enumerate(items):
        where = f"proposals[{i}]"
        if not isinstance(p, dict):
            errs.append(f"{where}: must be an object")
            continue
        kind = p.get("kind")
        if kind not in KINDS:
            errs.append(f"{where}.kind: one of {', '.join(KINDS)}")
            continue
        title = str(p.get("title") or "").strip()
        why = str(p.get("why") or "").strip()
        if not title:
            errs.append(f"{where}.title: required")
        elif len(title) > 120:
            errs.append(f"{where}.title: at most 120 characters")
        if not why:
            errs.append(f"{where}.why: required — what, where, how many bytes, the risk")
        elif len(why) > JOB_ADVICE_MAX:
            errs.append(f"{where}.why: at most {JOB_ADVICE_MAX} characters")
        try:
            n = int(p.get("bytes_estimate") or 0)
            if n < 0:
                raise ValueError
        except (TypeError, ValueError):
            errs.append(f"{where}.bytes_estimate: a whole number of bytes, 0 or more")
            n = 0
        op, bid = str(p.get("op") or ""), p.get("business_id") or None
        if kind == "app_op" and op not in PER_BUSINESS:
            bid = None
        if kind == "app_op" and op not in CONFIRM_OPS:
            errs.append(f"{where}.op: one of {', '.join(CONFIRM_OPS)} (the auto ops run by themselves)")
        if kind == "app_op" and op in PER_BUSINESS and not bid:
            errs.append(f"{where}.business_id: required for {op}")
        if kind == "business_job" and not bid:
            errs.append(f"{where}.business_id: required for a business job")
        if bid is not None:
            b = db.business(str(bid))
            if not b:
                errs.append(f"{where}.business_id: no business {bid}")
            elif op == "archived_delete" and b["status"] != "archived":
                errs.append(f"{where}: {b['name']} is not archived")
        out.append({"kind": kind, "op": op if kind == "app_op" else "", "business_id": str(bid) if bid else None,
                    "title": secretscan.mask(title[:120], values=values),
                    "why": secretscan.mask(why[:JOB_ADVICE_MAX], values=values), "bytes_estimate": n,
                    "risk": secretscan.mask(str(p.get("risk") or "")[:300], values=values)})
    return ([] if errs else out), errs


def _store_robot(pass_id: int, clean: list[dict], skipped: list[str] | None = None) -> list[int]:
    """The research's proposals stored."""
    now = time.time()
    skipped = [] if skipped is None else skipped
    plans: dict[tuple, dict | None] = {}
    for p in clean:
        key = (p["op"], p["business_id"])
        if p["kind"] == "app_op" and key not in plans:
            try:
                plans[key] = _plan(p["op"], p["business_id"] if p["op"] in PER_BUSINESS else None)
            except Exception as e:
                plans[key] = None
                skipped.append(f"{p['op']}: the app could not plan it ({type(e).__name__})")
    ids = []
    with _lock:
        live = [p for p in proposals() if p["status"] == "open" and p["id"] not in _busy]
        for p in clean:
            robot = {"why": p["why"], "bytes": p["bytes_estimate"], "risk": p["risk"], "title": p["title"]}
            same = next((x for x in live if p["kind"] == "app_op" and x["kind"] == "app_op" and x["op"] == p["op"]
                         and (x["business_id"] or None) == (p["business_id"] or None)), None)
            if same:
                _set(same["id"], detail={**same["detail"], "robot": robot}, pass_id=pass_id)
                ids.append(same["id"])
                continue
            if p["kind"] != "app_op":
                d = dismissed_lately(p["kind"], "", p["business_id"], p["title"], now)
                if _quiet(d, p["bytes_estimate"]):
                    skipped.append(f"“{p['title']}”: the member dismissed it {int((now - d['decided_at']) // DAY)} "
                                   "day(s) ago")
                    continue
                detail: dict = {"risk": p["risk"]} if p["risk"] else {}
                ids.append(db.insert("maintenance_proposals", {
                    "pass_id": pass_id, "created_at": now, "updated_at": now, "kind": p["kind"], "op": "",
                    "business_id": p["business_id"], "title": p["title"], "why": p["why"],
                    "bytes_estimate": p["bytes_estimate"], "detail": db.jdump(detail), "by": "robot",
                    "status": "open"}))
                continue
            plan = plans.get((p["op"], p["business_id"]))
            if plan is None:
                continue
            item = next((i for i in plan["items"] if i["target"] == p["business_id"]), None) \
                if p["op"] in PER_BUSINESS else None
            n = int((item or plan)["bytes"]) if item or p["op"] not in PER_BUSINESS else 0
            nothing = (not item) if p["op"] in PER_BUSINESS else (not plan["items"] or n <= 0)
            if nothing:
                skipped.append(f"{p['op']}: the app's own plan finds nothing to do now")
                continue
            d = dismissed_lately("app_op", p["op"], p["business_id"], now=now)
            if _quiet(d, n):
                skipped.append(f"{p['op']}: the member dismissed it {int((now - d['decided_at']) // DAY)} day(s) ago")
                continue
            w = _words(p["op"], plan, item)
            detail = {"robot": robot, "confirm": w["confirm"], "target": p["business_id"],
                      "targets": _proposal_targets(plan, item)}
            if p["risk"]:
                detail["risk"] = p["risk"]
            ids.append(db.insert("maintenance_proposals", {
                "pass_id": pass_id, "created_at": now, "updated_at": now, "kind": "app_op", "op": p["op"],
                "business_id": p["business_id"], "title": w["title"], "why": w["why"], "bytes_estimate": n,
                "detail": db.jdump(detail), "by": "robot", "status": "open"}))
            live.append(proposal(ids[-1]))
    return ids


def expire_due(now: float | None = None) -> int:
    with _lock:
        return _expire_due(now or time.time())


def _expire_due(now: float) -> int:
    n = 0
    for p in proposals(("open", "waiting")):
        if p["id"] in _busy:
            continue
        days = WAITING_EXPIRE_DAYS if p["status"] == "waiting" else OPEN_EXPIRE_DAYS
        since = p["updated_at"] if p["status"] == "waiting" else p["created_at"]
        gone = p["business_id"] and p["kind"] == "business_job" and not db.business(p["business_id"])
        if gone or now - float(since or now) > days * DAY:
            why = WORDS["expired_gone"] if gone else (WORDS["job_expired"] if p["status"] == "waiting" else
                                                      WORDS["expired_open"]).format(days=days)
            _set(p["id"], status="expired", decided_at=now, decided_by="the app", result={"said": why})
            n += 1
    return n



def job_refusal(b: dict | None) -> str | None:
    """Why a business job can never start now (archived, paused, gone): the card says it; None otherwise."""
    if not b:
        return WORDS["job_gone"]
    if b["status"] == "archived":
        return WORDS["job_archived"].format(name=b["name"])
    if b["status"] == "paused":
        return WORDS["job_paused"].format(name=b["name"])
    return None


def job_wait(b: dict, *, run_id: str | None = None, queued_main: bool = True) -> str | None:
    from . import flags, menus, orchestrator, p34
    if b["status"] in ("budget", "resources"):
        return WORDS["job_held"].format(name=b["name"], status=b["status"])
    for r in db.q("SELECT status, stage FROM runs WHERE business_id=? AND kind='main' AND status IN ('queued','running')",
                  (b["id"],)):
        if r["status"] == "running":
            return WORDS["wait_main"]
        if queued_main and not (r["stage"] in flags.RUN_STAGES and not flags.run_on(b)):
            return WORDS["wait_main_queued"]
    f = orchestrator.latest_fit(b["id"])
    lk = orchestrator._fit_locks.get(b["id"])
    if (f and f["status"] in p34.LIVE) or (lk is not None and lk.locked()):
        return WORDS["wait_fit"]
    m = menus.current(b["id"])
    if m and m.get("expires_at") and 0 < float(m["expires_at"]) - time.time() < MENU_CLOSING_S:
        return WORDS["wait_menu"]
    side = orchestrator.active_runs(b["id"], ("subtask",))
    if any(r["role"] == "market_merge" for r in side):
        return WORDS["wait_merge"]
    if any(r["role"] == ROLE_JOB and r["id"] != run_id for r in side):
        return WORDS["wait_job"]
    return None


def _folder_bytes(d: dict | None) -> tuple[int | None, bool]:
    from . import footprint
    if not d:
        return None, True
    if d.get("parts"):
        cells = [d["parts"].get(k) or {} for k in footprint.IN_FOLDER]
        return sum(int(c.get("bytes") or 0) for c in cells), any(bool(c.get("partial")) for c in cells)
    return int(d.get("total") or 0), bool(d.get("partial"))


def _job_prompt(p: dict) -> str:
    advice = (f"THE PROPOSAL (advice from the maintenance research — check it against the folder before you act):\n"
              f"Title: {p['title']}\nWhy: {p['why'][:JOB_ADVICE_MAX]}"
              + (f"\nRisk it named: {p['detail'].get('risk')}" if (p.get("detail") or {}).get("risk") else "")
              + (f"\nIts estimate: {fmt(p['bytes_estimate'])}" if p.get("bytes_estimate") else ""))
    return prompts.action_prompt(ROLE_JOB, None, advice, by=caller.MEMBER)


def _start_job(p: dict, who: str) -> dict:
    """Queue the business's maintenance robot now, or record why it waits."""
    from . import footprint, orchestrator
    b = db.business(p["business_id"] or "")
    why = job_refusal(b)
    if why:
        raise RuntimeError(why)
    wait = job_wait(b)
    if wait:
        _set(p["id"], status="waiting", wait_reason=wait, decided_by=who, decided_at=p.get("decided_at") or time.time())
        return {"said": WORDS["wait_said"].format(why=wait, days=WAITING_EXPIRE_DAYS)}
    d = footprint.known_disk(b["id"])
    before, partial = _folder_bytes(d)
    rid = orchestrator.queue_subtask(b, ROLE_JOB, WORDS["job_title"].format(title=p["title"][:80]), _job_prompt(p),
                                     member=True, meta={"maint_proposal": p["id"]})
    if not rid:
        _set(p["id"], status="waiting", wait_reason=WORDS["wait_job"], decided_by=who, decided_at=time.time())
        return {"said": WORDS["wait_said"].format(why=WORDS["wait_job"], days=WAITING_EXPIRE_DAYS)}
    db.merge_meta(b["id"], maint_hold={"proposal": p["id"], "run": rid, "since": time.time()})
    _set(p["id"], status="running", run_id=rid, wait_reason="", decided_by=who, decided_at=time.time(),
         result={"before": before, "before_partial": partial, "before_at": (d or {}).get("measured_at")})
    events.emit("supervisor", f"maintenance: a job for “{b['name']}” queued — {p['title'][:120]} (its collectors, its "
                              "main robot and its P34 fits wait while it works)", business_id=b["id"], run_id=rid)
    events.state(b["id"], "runs")
    return {"said": WORDS["job_queued"].format(name=b["name"])}


def holds_collectors(b: dict) -> bool:
    """While a maintenance job's robot rewrites a business's data, its collectors do not start (at most JOB_HOLD_MAX_S from the run's start)."""
    h = (b.get("meta") or {}).get("maint_hold")
    if not isinstance(h, dict) or not h.get("run"):
        return False
    r = db.q1("SELECT status, started_at FROM runs WHERE id=?", (h["run"],))
    return bool(r and r["status"] == "running" and time.time() - float(r["started_at"] or time.time()) < JOB_HOLD_MAX_S)


def _leftovers(folder: str, limit: int = 20) -> list[str]:
    """`*.maint-tmp` files a job left (half-written rewrites), relative to the folder (a capped walk)."""
    out, seen = [], 0
    for here, dirs, files in os.walk(folder, followlinks=False):
        dirs[:] = [d for d in dirs if d not in NEVER and not os.path.islink(os.path.join(here, d))]
        for f in files:
            seen += 1
            if f.endswith(".maint-tmp"):
                out.append(os.path.relpath(os.path.join(here, f), folder))
                if len(out) >= limit:
                    return out
        if seen > 200_000:
            break
    return out


def _clear_hold(bid: str, rid: str | None = None) -> None:
    with db._write_lock:
        b = db.business(bid)
        h = (b or {}).get("meta", {}).get("maint_hold") if b else None
        if isinstance(h, dict) and (rid is None or h.get("run") == rid):
            db.merge_meta(bid, maint_hold=None)


def _side(n: int | None, partial: bool) -> str:
    return WORDS["not_measured"] if n is None else ("≥ " if partial else "") + fmt(n)


def _job_ended(p: dict, run: dict) -> None:
    """A business job's robot ended: the hold goes, the folder is measured again (outside every lock: the caller claimed the proposal — _busy), the proposal closed."""
    from . import footprint
    b = db.business(p["business_id"] or "")
    if b:
        _clear_hold(b["id"], run["id"])
    r0 = p["result"] or {}
    before = r0.get("before")
    before = int(before) if before is not None else None
    bpart = bool(r0.get("before_partial")) if "before_partial" in r0 else True
    after, apart, left = None, True, []
    if b:
        try:
            footprint.measure(b)
            after, apart = _folder_bytes(footprint.disk(b["id"]))
            left = _leftovers(b["folder"])
        except Exception:
            traceback.print_exc()
    measured = before is not None and after is not None and not bpart and not apart
    ok = run["status"] == "done" and run.get("signal") != "blocked"
    summary = (run.get("summary") or run.get("signal_reason") or "")[:600]
    res = {**r0, "after": after, "after_partial": apart, "measured": measured,
           "bytes": max(0, before - after) if measured else None, "leftovers": left, "run_status": run["status"],
           "summary": summary}
    name = (b or {}).get("name") or "the market"
    if ok:
        said = WORDS["job_done" if measured else "job_done_partial"].format(
            name=name, before=_side(before, bpart), after=_side(after, apart))
        status, level = "applied", "info"
    else:
        how = WORDS["job_how"].get("blocked" if run.get("signal") == "blocked" else run["status"], WORDS["job_how_else"])
        why = (summary or run.get("error") or "").strip()[:300]
        said = WORDS["job_failed"].format(name=name, how=how, why=f": {why}" if why else ".")
        status, level = "failed", "warn"
        res["error"] = (run.get("error") or "")[:300]
    if left:
        said += f" Half-written files it left: {', '.join(left[:5])}."
    with _lock:
        _set(p["id"], status=status, result={**res, "said": said})
    db.notify(p["business_id"] if b else None, level, said)
    events.emit("supervisor", f"maintenance: {said}", business_id=p["business_id"] if b else None, run_id=run["id"])
    events.state(None, "maintenance")


def _run_ended(run_id: str, *, background: bool = True) -> None:
    run = db.q1("SELECT role FROM runs WHERE id=?", (run_id,))
    if not run or run.get("role") != ROLE_JOB:
        return

    def go():
        p = None
        try:
            with _lock:
                p = _row(db.q1("SELECT * FROM maintenance_proposals WHERE run_id=? AND status='running'", (run_id,)))
                r = db.q1("SELECT * FROM runs WHERE id=?", (run_id,))
                if not p or not r or r["status"] in ("queued", "running") or p["id"] in _busy:
                    p = None
                    return
                _busy.add(p["id"])
            _job_ended(p, r)
        except Exception:
            events.emit("error", "maintenance: closing a job failed:\n" + traceback.format_exc()[-1500:])
        finally:
            if p:
                with _lock:
                    _busy.discard(p["id"])

    if background:
        threading.Thread(target=go, daemon=True, name=f"maintenance-job-{run_id}").start()
    else:
        go()


codex_runner.on_finish(_run_ended)


def jobs_tick(now: float | None = None) -> bool:
    now = now or time.time()
    if not _lock.acquire(blocking=False):
        return False
    try:
        for p in proposals(("running",)):
            if p["id"] in _busy:
                continue
            run = db.q1("SELECT * FROM runs WHERE id=?", (p["run_id"] or "",))
            if not run:
                _set(p["id"], status="failed", result={**p["result"], "said": "its robot run is gone"})
            elif run["status"] not in ("queued", "running"):
                _run_ended(run["id"])
        for p in proposals(("waiting",)):
            b = db.business(p["business_id"] or "")
            if not b or job_refusal(b) or p["id"] in _busy:
                continue
            if not job_wait(b):
                try:
                    _start_job(p, p.get("decided_by") or caller.MEMBER)
                except RuntimeError:
                    pass
        _expire_due(now)
    finally:
        _lock.release()
    for b in db.businesses(include_archived=True):
        h = (b.get("meta") or {}).get("maint_hold")
        if isinstance(h, dict) and h.get("run"):
            _hold_over(b, h, now, True)
    return True


def _hold_over(b: dict, h: dict, now: float, apply: bool) -> dict | None:
    r = db.q1("SELECT status, started_at FROM runs WHERE id=?", (h["run"],))
    overtime = bool(r) and r["status"] == "running" and now - float(r["started_at"] or now) > JOB_HOLD_MAX_S
    if r and r["status"] in ("queued", "running") and not overtime:
        return None
    if apply:
        if overtime:
            codex_runner.stop_if_active(h["run"], WORDS["job_overtime"])
        _clear_hold(b["id"], h["run"])
    return dict(r or {}, overtime=overtime)



def plan_key(p: dict) -> str:
    d = p.get("detail") or {}
    raw = json.dumps([p.get("title"), d.get("confirm"), d.get("targets")], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def apply(pid: int, who: str = caller.MEMBER, seen: str | None = None) -> dict:
    from . import resources
    with _lock:
        p = proposal(pid)
        if not p:
            raise KeyError(pid)
        if pid in _busy:
            raise ValueError(WORDS["busy"])
        again = p["kind"] == "business_job" and p["status"] == "failed"
        if p["status"] != "open" and not again:
            raise ValueError(WORDS["gone"])
        if (seen or p["op"] == history_cleanup.OP) and p["kind"] == "app_op" and seen != plan_key(p):
            events.state(None, "maintenance")
            raise RuntimeError(WORDS["plan_changed"])
        now = time.time()
        if p["kind"] == "note":
            _set(pid, status="applied", decided_at=now, decided_by=who, result={"said": "Noted."})
            return {"said": "Noted — advice only, nothing was changed."}
        if p["kind"] == "business_job":
            out = _start_job(p, who)
            events.state(None, "maintenance")
            return out
        if p["op"] not in CONFIRM_OPS:
            raise RuntimeError(f"unknown maintenance step {p['op']}")
        _busy.add(pid)
    try:
        if not _apply_lock.acquire(blocking=False):
            raise RuntimeError(WORDS["apply_busy"])
        try:
            res = apply_op(p, who)
        finally:
            _apply_lock.release()
        words = WORDS["applied_rows" if p["op"] == "db_old_rows" else "applied"]
        said = res.get("said") or words.format(count=res.get("count", 0), bytes=fmt(res.get("bytes")))
        if res.get("kept"):
            said += f" {res['kept']} newer item{_s(res['kept'])} stay in the trash."
        if res.get("stuck_words"):
            said += f" {res['stuck_words']}"
        with _lock:
            _set(pid, status="applied", decided_at=now, decided_by=who, result={**res, "said": said})
    except RuntimeError:
        raise
    except Exception as e:
        with _lock:
            _set(pid, status="failed", decided_at=now, decided_by=who, result={"error": str(e)[:300],
                                                                              "said": f"failed: {str(e)[:300]}"})
        events.state(None, "maintenance")
        raise RuntimeError(f"it failed: {str(e)[:300]}") from e
    finally:
        with _lock:
            _busy.discard(pid)
    events.emit("system", f"maintenance by {who}: {p['title']} — {said}")
    resources.invalidate_sizes()
    events.state(None, "maintenance")
    events.state(None, "resources")
    return {"said": said, **({"stuck_words": res["stuck_words"]} if res.get("stuck_words") else {})}


def apply_op(p: dict, who: str = caller.MEMBER) -> dict:
    """An app op's proposal applied: the app's own plan now — and only what the member confirmed."""
    op, d = p["op"], p["detail"] or {}
    target = p["business_id"] if op in PER_BUSINESS else None
    plan = _plan(op, target)
    if plan.get("refusal"):
        raise RuntimeError(plan["refusal"])
    if op == "archived_delete" and not plan["items"]:
        raise RuntimeError(WORDS["job_gone"])
    named = [str(t) for t in d.get("targets") or []]
    if op == history_cleanup.OP:
        item = next((i for i in plan["items"] if i["target"] == target), None)
        if not item or _proposal_targets(plan, item) != named:
            with _lock:
                _set(p["id"], status="expired", decided_at=time.time(), decided_by="the app",
                     result={"said": history_cleanup.CHANGED})
            events.state(None, "maintenance")
            raise RuntimeError(history_cleanup.CHANGED)
        return history_cleanup.execute([item], "trash", who)
    if op == "trash_all":
        if not named:
            _replan(p, plan)
            raise RuntimeError(WORDS["plan_changed"])
        return delete_trash(named, missing_ok=True)
    if op == "archived_menu_runs" and not {i["target"] for i in plan["items"]} <= set(named):
        _replan(p, plan)
        raise RuntimeError(WORDS["plan_changed"])
    return OPS[op]["apply"](target)


def _replan(p: dict, plan: dict) -> None:
    """The card follows the app's plan as it is now (its words, confirm and targets) — or closes when nothing is left."""
    op = p["op"]
    if not plan["items"] or int(plan["bytes"] or 0) <= 0:
        with _lock:
            _set(p["id"], status="expired", decided_at=time.time(), decided_by="the app",
                 result={"said": WORDS["nothing_left"]})
        events.state(None, "maintenance")
        raise RuntimeError(WORDS["nothing_left"])
    w = _words(op, plan)
    with _lock:
        _set(p["id"], title=w["title"], why=w["why"], bytes_estimate=int(plan["bytes"]),
             detail={**(p["detail"] or {}), "confirm": w["confirm"], "targets": _targets(plan)})
    events.state(None, "maintenance")


def dismiss(pid: int, who: str = caller.MEMBER) -> dict:
    """The member closes a proposal without doing anything — an open or waiting one, or a business job that failed (they do not want it again)."""
    with _lock:
        p = proposal(pid)
        if not p:
            raise KeyError(pid)
        failed_job = p["kind"] == "business_job" and p["status"] == "failed"
        if pid in _busy or (p["status"] not in ("open", "waiting") and not failed_job):
            raise ValueError(WORDS["busy"] if pid in _busy else WORDS["gone"])
        _set(pid, status="dismissed", decided_at=time.time(), decided_by=who, wait_reason="",
             result={**((p["result"] or {}) if failed_job else {}), "said": WORDS["dismissed"]})
    events.state(None, "maintenance")
    return {"said": WORDS["dismissed"]}



def manual_text() -> str:
    return prompts.maintenance_md(setting("maintenance_notes"), ops=CONFIRM_OPS, steps=RESEARCH_STEPS,
                                  most=PROPOSALS_MAX)


def write_manual() -> str:
    text = manual_text()
    try:
        MAINT_DIR.mkdir(parents=True, exist_ok=True)
        tmp = MANUAL.with_suffix(".md.tmp")
        tmp.write_text(text)
        os.replace(tmp, MANUAL)
    except OSError:
        pass
    return text


def _roots() -> dict[str, pathlib.Path]:
    return {"markets": config.WORKDIR, "home": config.HOME}


def resolve(path: Any) -> tuple[pathlib.Path, str]:
    s = str(path or "").strip().strip("/")
    parts = [x for x in s.split("/") if x not in ("", ".")]
    if not parts or parts[0] not in _roots():
        raise ValueError("a path starts with markets/ (the business folders) or home/ (the app's own folder)")
    if ".." in parts:
        raise ValueError("no .. in a path")
    root = _roots()[parts[0]]
    if parts[0] == "home" and len(parts) > 1 and parts[1] in HOME_PRIVATE:
        raise ValueError(f"home/{parts[1]} is private (logins, conversations, keys): not measured")
    if any(x in NEVER for x in parts[1:]):
        raise ValueError("money records and keys are never looked at")
    p = root
    for x in parts[1:]:
        p = p / x
        try:
            if p.is_symlink():
                raise ValueError(f"{'/'.join(parts)} goes through a symbolic link: not followed")
        except OSError:
            raise ValueError(f"{'/'.join(parts)}: not found") from None
    if not p.exists():
        raise ValueError(f"{'/'.join(parts)}: not found")
    return p, "/".join(parts)


def _label(p: pathlib.Path) -> str:
    for name, root in _roots().items():
        try:
            return name + ("/" + str(p.relative_to(root)) if p != root else "")
        except ValueError:
            continue
    return p.name


def _age_days(st: os.stat_result) -> float:
    return round((time.time() - max(st.st_mtime, st.st_ctime)) / DAY, 1)


def tool_folder_sizes(path: str, depth: int = 1) -> dict:
    from . import resources
    p, label = resolve(path)
    depth = 1 if not isinstance(depth, int) else min(max(depth, 1), 2)
    deadline = time.monotonic() + WALK_S
    if not p.is_dir():
        st = p.lstat()
        return {"path": label, "kind": "file", "bytes": getattr(st, "st_blocks", 0) * 512 or st.st_size,
                "age_days": _age_days(st)}

    def kids(d: pathlib.Path) -> list[dict]:
        out = []
        try:
            ents = list(d.iterdir())
        except OSError:
            return out
        for e in ents:
            if e.name in NEVER or (d == config.HOME and e.name in HOME_PRIVATE):
                continue
            try:
                st = e.lstat()
            except OSError:
                continue
            n, files, partial = resources.du(e, deadline)
            out.append({"path": _label(e), "kind": "link" if e.is_symlink() else "dir" if e.is_dir() else "file",
                        "bytes": n, "entries": files, "partial": partial, "age_days": _age_days(st)})
        out.sort(key=lambda x: -x["bytes"])
        return out[:40]

    rows = kids(p)
    if depth == 2:
        for r in rows[:10]:
            if r["kind"] == "dir":
                r["children"] = kids(resolve(r["path"])[0])[:15]
    return {"path": label, "children": rows, "partial": time.monotonic() > deadline}


def tool_list_files(path: str, glob: str = "*", limit: int = 200) -> dict:
    p, label = resolve(path)
    if not p.is_dir():
        raise ValueError(f"{label} is not a folder")
    glob = str(glob or "*")[:100]
    limit = min(max(int(limit or 200), 1), 200)
    deadline = time.monotonic() + WALK_S
    found, seen, total = [], 0, 0
    for here, dirs, files in os.walk(p, followlinks=False):
        dirs[:] = [d for d in dirs if d not in NEVER and not os.path.islink(os.path.join(here, d))
                   and not (pathlib.Path(here) == config.HOME and d in HOME_PRIVATE)]
        for f in files:
            seen += 1
            full = os.path.join(here, f)
            rel = os.path.relpath(full, p)
            if f in NEVER or (pathlib.Path(here) == config.HOME and f in HOME_PRIVATE) \
                    or not (fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(f, glob)):
                continue
            try:
                st = os.lstat(full)
            except OSError:
                continue
            n = getattr(st, "st_blocks", 0) * 512 or st.st_size
            total += n
            found.append({"path": f"{label}/{rel}", "bytes": n, "age_days": _age_days(st)})
        if time.monotonic() > deadline or seen > 100_000:
            break
    found.sort(key=lambda x: -x["bytes"])
    return {"path": label, "glob": glob, "matched": len(found), "bytes": total, "files": found[:limit],
            "partial": time.monotonic() > deadline or seen > 100_000}


def tool_table_info(path: str) -> dict:
    """A table's metadata (rows, row groups, codecs, columns, bytes) read in a child process under the RAM broker — pyarrow never enters the app process."""
    from . import ram
    p, label = resolve(path)
    if not label.startswith("markets/") or not p.is_file() or not p.name.lower().endswith(TABLE_EXT):
        raise ValueError("table_info reads a .parquet, .csv(.gz), .tsv, .json or .jsonl file inside a business folder")
    rel = p.relative_to(config.WORKDIR).parts
    r = db.q1("SELECT id FROM businesses WHERE folder=?", (str(config.WORKDIR / rel[0]),)) if len(rel) > 1 else None
    bid = r["id"] if r else None
    try:
        op = ram.wait_for(business_id=bid, kind="profile", name="maintenance-table", command="table info",
                          max_wait=TABLE_CHILD_S, deadline=time.time() + TABLE_CHILD_S)
    except (ram.Stopped, ram.PastDeadline, ram.HostRefused) as e:
        return {"path": label, "error": f"not read: {e}"}
    res: dict = {}
    try:
        res = ram.run_process(op, [sys.executable, "-m", "bizbuilder.maintenance_child"],
                              input_text=json.dumps({"path": str(p)}), timeout=TABLE_CHILD_S,
                              cwd=str(pathlib.Path(__file__).resolve().parent.parent), stderr_apart=True, keep=20000)
    finally:
        end = ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                         outcome="timeout" if res.get("timed_out") else None if res else "failed",
                         reason="" if res else "the table's metadata could not be read")
    if end.get("outcome") == "yielded":
        return {"path": label, "error": f"not read: {end.get('reason')} — try again later"}
    lines = [ln for ln in (res.get("out") or "").splitlines() if ln.strip()]
    try:
        out = json.loads(lines[-1]) if lines else None
    except ValueError:
        out = None
    if not isinstance(out, dict):
        return {"path": label, "error": f"not read (exit {res.get('code')})"}
    out.pop("path", None)
    return {"path": label, **out}


def disk_report() -> dict:
    from . import footprint, ram, resources
    usage = app_usage()
    dv = disk_view(usage)
    since = time.time() - 7 * DAY
    out: dict = {
        "disks": [{"pct_used": round(float(r["pct_used"] or 0), 1), "total": r["total"], "free": r["free"],
                   "app_bytes": r["app"], "not_app_bytes": r["other"], "level": r["level"]} for r in dv["rows"]],
        "app_folders": [{"path": _label(pathlib.Path(p)), "label": lb,
                         "bytes": next((x["bytes"] for x in usage["parts"] if x["key"] == k), None)}
                        for k, (lb, p) in resources.app_dirs().items()],
        "trash": [{"label": e["label"], "bytes": e["bytes"], "deleted_days_ago": round((time.time() - e["deleted_at"]) / DAY, 1)}
                  for e in trash_entries(budget_s=2.0)[:30]],
        "trash_keep_days": trash_keep_days(),
        "database": db_facts(),
        "tmp_files_in_memory_bytes": int(ram.tmp_files().get("total") or 0),
        "businesses": [],
        "open_proposals": [{"kind": p["kind"], "op": p["op"], "business_id": p["business_id"], "title": p["title"],
                            "bytes": p["bytes_estimate"], "status": p["status"]} for p in proposals()][:40],
    }
    for b in db.businesses(include_archived=True):
        d = footprint.known_disk(b["id"]) or {}
        rows = db.q("SELECT ts, raw_bytes FROM data_samples WHERE business_id=? AND ts>? AND raw_bytes IS NOT NULL "
                    "ORDER BY ts", (b["id"], since)) if _has_raw_bytes() else []
        growth = None
        if len(rows) >= 2 and rows[-1]["ts"] > rows[0]["ts"]:
            growth = int((rows[-1]["raw_bytes"] - rows[0]["raw_bytes"]) / ((rows[-1]["ts"] - rows[0]["ts"]) / DAY))
        tables = []
        data = pathlib.Path(b["folder"]) / "data"
        for f in sorted(footprint.TABLE_FILES):
            q = data / f
            try:
                if q.is_file() and not q.is_symlink():
                    tables.append({"path": _label(q), "bytes": q.stat().st_size})
            except OSError:
                pass
        out["businesses"].append({
            "id": b["id"], "name": b["name"], "status": b["status"], "stage": b["stage"],
            "folder": _label(pathlib.Path(b["folder"])), "bytes": d.get("total"), "partial": d.get("partial"),
            "parts": {k: v.get("bytes") for k, v in (d.get("parts") or {}).items()},
            "raw_growth_bytes_per_day": growth, "p34_tables": tables,
            "past_menus": history_cleanup.summary(b),
            "archived_days_ago": round((time.time() - float(((b.get("meta") or {}).get("archived") or {}).get("at")
                                                             or b["updated_at"])) / DAY, 1)
            if b["status"] == "archived" else None})
    return out


def _has_raw_bytes() -> bool:
    return any(r["name"] == "raw_bytes" for r in db.q("PRAGMA table_info(data_samples)"))


def _tools() -> list[dict]:
    t = llm.tool
    return [
        t("disk_report", "The app's disk report: its filesystems (the app's share), its folders, the trash, the "
                         "database, every business's parts, raw growth per day and P34 tables, the open proposals.", {}),
        t("folder_sizes", "Sizes of a folder's entries, biggest first (stat-only). Paths: markets/<folder>/… or home/….",
          {"path": {"type": "string"}, "depth": {"type": "integer", "description": "1 or 2"}}, ["path"]),
        t("list_files", "Files under a folder matching a glob (e.g. *.csv, data/raw/*), biggest first: names, sizes, "
                        "ages. Never their content.",
          {"path": {"type": "string"}, "glob": {"type": "string"}, "limit": {"type": "integer"}}, ["path"]),
        t("table_info", "A table's metadata: format, rows, row groups, compression codecs, columns, bytes.",
          {"path": {"type": "string"}}),
        t("propose", "Record proposals for the member (validated; all problems are returned at once).",
          {"proposals": {"type": "array", "items": {"type": "object", "properties": {
              "kind": {"type": "string", "enum": list(KINDS)}, "op": {"type": "string", "enum": list(CONFIRM_OPS)},
              "business_id": {"type": "string"}, "title": {"type": "string"}, "why": {"type": "string"},
              "bytes_estimate": {"type": "integer"}, "risk": {"type": "string"}},
              "required": ["kind", "title", "why", "bytes_estimate"]}}}),
        t("finish", "End the research with a short summary for the member.", {"summary": {"type": "string"}}),
    ]


def _run_tool(name: str, args: dict, state: dict) -> dict:
    try:
        if name == "disk_report":
            return disk_report()
        if name == "folder_sizes":
            return tool_folder_sizes(args.get("path"), args.get("depth") or 1)
        if name == "list_files":
            return tool_list_files(args.get("path"), args.get("glob") or "*", args.get("limit") or 200)
        if name == "table_info":
            return tool_table_info(args.get("path"))
        if name == "propose":
            clean, errs = validate_proposals(args.get("proposals"), already=state["proposed"])
            if errs:
                return {"ok": False, "errors": errs[:30], "note": "Nothing was recorded: fix ALL of them and call "
                                                                   "propose again."}
            ids = _store_robot(state["pass_id"], clean)
            state["proposed"] += len(clean)
            state["ids"] += ids
            return {"ok": True, "recorded": len(ids), "note": "Recorded. Propose more, or call finish."}
        if name == "finish":
            state["summary"] = str(args.get("summary") or "")[:600]
            state["finished"] = True
            return {"ok": True}
        return {"ok": False, "errors": [f"unknown tool {name}"]}
    except ValueError as e:
        return {"ok": False, "errors": [str(e)]}
    except Exception as e:
        return {"ok": False, "errors": [f"{type(e).__name__}: {str(e)[:200]}"]}


def _spent_since(t0: float) -> float:
    from . import robot_models
    r = db.q1("SELECT SUM(cost_usd) s FROM usage WHERE source=? AND ts>=? AND (unit IS NULL OR unit=?)",
              (USAGE_SOURCE, t0, robot_models.unit())) or {}
    return float(r.get("s") or 0.0)


def research_skip(trigger: str, usage: dict | None = None, disk: dict | None = None) -> str | None:
    """Why the research does not run this pass (None: it runs)."""
    from . import ops
    if trigger == "pressure":
        return "safe clean-up / retry only — no paid research"
    if trigger == "data":
        return WORDS["data_no_research"]
    if not setting("maintenance_robot"):
        return WORDS["research_off"]
    if not safety.setting("robots_enabled"):
        return WORDS["research_robots_off"]
    if not ops.work_allowed():
        return WORDS["research_paused"]
    if (db.get_setting("budget_state", {}) or {}).get("paused"):
        return WORDS["research_budget"]
    why = safety.spend_limit(None)
    if why:
        return WORDS["research_limit"].format(why=why)
    cap = float(setting("maintenance_cap_credits"))
    total = float(safety.setting("daily_llm_usd_total") or 0)
    if total > 0 and total - safety.spent_today() < 3 * cap:
        return WORDS["research_low"].format(cap=_cost(cap))
    if trigger != "manual" and not db.q1("SELECT id FROM businesses WHERE started=1 AND status!='archived' LIMIT 1"):
        return WORDS["research_none_started"]
    try:
        _base, key = llm.endpoint()
    except Exception:
        key = ""
    if not key:
        return WORDS["research_no_key"]
    if trigger == "disk" and disk and disk.get("worst"):
        w = disk["worst"]
        used = max(1, int(w["used"] or 0))
        base = db.get_setting("maintenance_research_app_bytes", None)
        grown = (usage or {}).get("total", 0) - float(base) if base is not None else 0.0
        if w["app"] < APP_SHARE_MIN * used and grown < APP_GROWTH_RESEARCH:
            return WORDS["research_not_app"].format(app=fmt(w["app"]), used=fmt(used))
    return None


def research(pass_id: int, trigger: str, t0: float) -> dict:
    """The maintenance research: a conversation with tools, at most RESEARCH_STEPS steps, stopped at the cap."""
    from . import orchestrator
    cap = float(setting("maintenance_cap_credits"))
    system = write_manual()
    first = json.dumps(disk_report(), default=str)
    messages: list[dict] = [
        {"role": "system", "content": system},
        {"role": "user", "content": "The app's disk report (the same as the disk_report tool):\n" + first[:20000]
                                    + "\n\nResearch what can be cleaned or compacted, propose it, then finish."}]
    state = {"pass_id": pass_id, "proposed": 0, "ids": [], "summary": "", "finished": False}
    tools = _tools()
    steps, stop = 0, None
    while steps < RESEARCH_STEPS and not state["finished"]:
        spent = _spent_since(t0)
        if spent >= cap:
            stop = WORDS["research_cap"].format(cap=_cost(cap))
            break
        try:
            data = llm.chat(messages, tools=tools, tool_choice="required", source=USAGE_SOURCE, max_tokens=1500,
                            timeout=90, tries=2)
        except llm.BudgetExhausted as e:
            orchestrator.enter_budget_pause(str(e))
            stop = WORDS["research_budget"]
            break
        except llm.Paced as e:
            stop = WORDS["research_paced"].format(why=str(e)[:200])
            break
        except llm.LLMError as e:
            stop = WORDS["research_llm"].format(why=str(e)[:200])
            break
        steps += 1
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        calls = msg.get("tool_calls") or []
        if not calls:
            stop = "the model answered without a tool"
            break
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for i, c in enumerate(calls):
            fn = c.get("function") or {}
            if i >= CALLS_PER_STEP:
                result: dict = {"ok": False, "errors": [f"at most {CALLS_PER_STEP} tools a step: call it again"]}
            else:
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                result = _run_tool(fn.get("name") or "", args if isinstance(args, dict) else {}, state)
            text = json.dumps(result, default=str)
            if len(text) > TOOL_RESULT_MAX:
                text = text[:TOOL_RESULT_MAX] + ' …(cut: ask for a narrower path)"'
            messages.append({"role": "tool", "tool_call_id": c.get("id") or f"call_{steps}_{i}", "content": text})
        if not state["finished"] and steps >= RESEARCH_STEPS:
            stop = WORDS["research_steps"].format(n=RESEARCH_STEPS)
    cost = _spent_since(t0)
    db.set_setting("maintenance_research_app_bytes", app_usage()["total"])
    return {"status": "done" if state["finished"] else "stopped", "reason": stop or "", "steps": steps,
            "cost_usd": round(cost, 4), "proposals": len(state["ids"]), "summary": state["summary"]}



def _pass_row(r: dict | None) -> dict | None:
    if not r:
        return None
    r = dict(r)
    for k in ("disk_before", "disk_after"):
        r[k] = db.jload(r.get(k), []) or []
    for k in ("auto", "research"):
        r[k] = db.jload(r.get(k), {}) or {}
    return r


def get_pass(pid: int) -> dict | None:
    return _pass_row(db.q1("SELECT * FROM maintenance_passes WHERE id=?", (pid,)))


def passes(limit: int = 20) -> list[dict]:
    return [_pass_row(r) for r in db.q("SELECT * FROM maintenance_passes ORDER BY id DESC LIMIT ?", (limit,))]


def running_pass() -> dict | None:
    if not _bg["recovered"]:
        _bg["recovered"] = True
        _recover()
    return _pass_row(db.q1("SELECT * FROM maintenance_passes WHERE status='running' ORDER BY id DESC LIMIT 1"))


def _auto_ops(trigger: str = "manual") -> dict:
    """The auto ops, each guarded: one failing never stops the others (or the pass)."""
    out = {}
    for op in AUTO_OPS:
        if OPS[op].get("data") and trigger != "data":
            continue
        if op == "trash_space" and out.get("trash_old", {}).get("error") and not out["trash_old"].get("stuck"):
            continue
        freed = int(out.get("trash_old", {}).get("bytes") or 0)
        if out.get("p34_requests", {}).get("trash_disk"):
            freed += int(out["p34_requests"]["bytes"])
        kw = {"already_freed": freed} if op == "trash_space" else {}
        try:
            out[op] = OPS[op]["apply"](None, **kw)
        except Exception as e:
            out[op] = {"bytes": 0, "count": 0, "error": f"{type(e).__name__}: {str(e)[:200]}"}
    return out


def _summary_words(auto: dict, freed: int, research_rec: dict, new_props: list[dict]) -> str:
    parts = [WORDS["freed"].format(bytes=fmt(freed)) if freed > 0 else WORDS["nothing_freed"]]
    if new_props:
        n = len(new_props)
        parts.append(WORDS["proposed"].format(n=n, s=_s(n), bytes=fmt(sum(p["bytes_estimate"] for p in new_props))))
    st = research_rec.get("status")
    if st in ("skipped", "off"):
        parts.append(WORDS["skipped"].format(why=research_rec.get("reason") or "—"))
    elif st == "stopped" and research_rec.get("reason"):
        parts.append(WORDS["stopped"].format(why=research_rec["reason"]))
    if research_rec.get("steps"):
        n = int(research_rec["steps"])
        parts.append(WORDS["researched"].format(n=n, s=_s(n), cost=_cost(float(research_rec.get("cost_usd") or 0))))
    return " · ".join(parts)


def _pass(pid: int, trigger: str) -> None:
    from . import resources
    t0 = time.time()
    cleanup_recorded = False
    try:
        auto = _auto_ops(trigger)
        cleanup_error = "; ".join(f"{k}: {v['error']}" for k, v in auto.items()
                                  if k != "data_leftovers" and v.get("error"))
        cleanup_clock.finish("maintenance_cleanup_clock", cleanup_error)
        cleanup_recorded = True
        db.update("maintenance_passes", "id", pid, {"auto": db.jdump(auto)})
        events.state(None, "maintenance")
        if trigger != "pressure":
            expire_due()
            _app_proposals(pid)
        usage = app_usage()
        disk = disk_view(usage)
        why = research_skip(trigger, usage, disk)
        if why:
            rec = {"status": "skipped", "reason": why, "steps": 0, "cost_usd": 0.0, "proposals": 0}
        else:
            try:
                rec = research(pid, trigger, t0)
            except Exception as e:
                traceback.print_exc()
                rec = {"status": "stopped", "reason": WORDS["research_failed"].format(why=f"{type(e).__name__}: "
                                                                                        f"{str(e)[:160]}"),
                       "steps": 0, "cost_usd": round(_spent_since(t0), 4), "proposals": 0}
        resources.invalidate_sizes()
        if trigger == "data":
            _after_data_pass()
        freed = sum(int((v or {}).get("bytes") or 0) for v in auto.values())
        new = [p for p in proposals(("open",)) if p["pass_id"] == pid]
        fresh = any(p["created_at"] >= t0 for p in new)
        summary = _summary_words(auto, freed, rec, new)
        if cleanup_error:
            summary += f" · safe clean-up will retry: {cleanup_error}"
        db.update("maintenance_passes", "id", pid, {
            "status": "failed" if cleanup_error else "done", "ended_at": time.time(),
            "disk_after": db.jdump(_disks()), "freed_bytes": int(freed), "error": cleanup_error,
            "research": db.jdump(rec), "cost_usd": float(rec.get("cost_usd") or 0), "summary": summary})
        events.emit("system", f"maintenance ({WORDS['trigger'].get(trigger, trigger)}): {summary}")
        _notify(trigger, freed, new, disk, fresh)
    except Exception as e:
        if not cleanup_recorded:
            cleanup_clock.finish("maintenance_cleanup_clock", f"{type(e).__name__}: {e}")
        events.emit("error", "maintenance pass failed:\n" + traceback.format_exc()[-1500:])
        db.update("maintenance_passes", "id", pid, {"status": "failed", "ended_at": time.time(),
                                                    "error": f"{type(e).__name__}: {str(e)[:300]}",
                                                    "summary": f"failed: {str(e)[:200]}"})
    finally:
        with _lock:
            if _bg.get("pass_id") == pid:
                _bg.update(thread=None, pass_id=None)
        _prune()
        events.state(None, "maintenance")


def _notify(trigger: str, freed: int, new: list[dict], disk: dict, fresh: bool) -> None:
    """After a disk pass always (the app's share and the rest); after another pass only when it opened a proposal."""
    n = len(new)
    more = WORDS["notify_more"].format(n=n, s=_s(n), bytes=fmt(sum(p["bytes_estimate"] for p in new))) if n else ""
    if trigger == "disk" and disk.get("worst"):
        w = disk["worst"]
        big = other_items(wait=True)
        largest = (" (largest: " + ", ".join(f"{x['name'].rstrip('/')} {fmt(x['bytes'])}" for x in big) + ")") if big else ""
        if w.get("source") == "container":
            from . import disk_space
            f = disk_space.fmt
            db.notify(None, "warn", WORDS["notify_disk_ws"].format(
                pct=float(w["pct_used"] or 0), used=disk_space.words(w)["used"], app=f(w["app"]), other=f(w["other"]),
                largest=largest, freed=fmt(freed), more=more))
        else:
            db.notify(None, "warn", WORDS["notify_disk"].format(pct=float(w["pct_used"] or 0), app=fmt(w["app"]),
                                                                other=fmt(w["other"]), largest=largest,
                                                                freed=fmt(freed), more=more))
    elif fresh:
        db.notify(None, "info", WORDS["notify"].format(what=WORDS["proposed"].format(
            n=n, s=_s(n), bytes=fmt(sum(p["bytes_estimate"] for p in new)))))


def _prune() -> None:
    db.x("DELETE FROM maintenance_passes WHERE id NOT IN (SELECT id FROM maintenance_passes ORDER BY id DESC LIMIT ?)",
         (PASSES_KEEP,))
    db.x("DELETE FROM maintenance_proposals WHERE status IN ('applied','dismissed','failed','expired') AND id NOT IN "
         "(SELECT id FROM maintenance_proposals WHERE status IN ('applied','dismissed','failed','expired') ORDER BY "
         "id DESC LIMIT 500)")


def run_pass(trigger: str = "manual", who: str = caller.MEMBER, *, background: bool = True) -> dict:
    """Start a pass (its own thread unless `background` is False)."""
    if trigger not in TRIGGERS:
        raise ValueError(trigger)
    with _lock:
        t = _bg.get("thread")
        if (t is not None and t.is_alive()) or running_pass():
            raise RuntimeError(WORDS["already"])
        now = time.time()
        pid = db.insert("maintenance_passes", {"trigger": trigger, "started_at": now, "status": "running",
                                               "by": who if trigger == "manual" else "the app",
                                               "disk_before": db.jdump(_disks())})
        cleanup_clock.start("maintenance_cleanup_clock", now)
        _bg.update(pass_id=pid)
        if background:
            th = threading.Thread(target=_pass, args=(pid, trigger), daemon=True, name="maintenance-pass")
            _bg["thread"] = th
            try:
                th.start()
            except Exception as e:
                error = f"could not start maintenance: {type(e).__name__}: {e}"
                _bg.update(thread=None, pass_id=None)
                cleanup_clock.finish("maintenance_cleanup_clock", error)
                db.update("maintenance_passes", "id", pid, {"status": "failed", "ended_at": time.time(),
                                                           "error": error, "summary": error})
                raise RuntimeError(error) from e
        if trigger in ("weekly", "manual"):
            db.set_setting("maintenance_last_at", now)
    events.state(None, "maintenance")
    if not background:
        _pass(pid, trigger)
    return get_pass(pid) or {"id": pid}


def run_data_pass(level: str, *, background: bool = True) -> dict:
    """The business data pass (data_quota.tick at warn or full): the auto ops with `data_leftovers`, no research, then the clean-up robots while business data stays near the limit."""
    return run_pass("data", "the app", background=background)


def _after_data_pass() -> None:
    """Business data still at warn or full after the leftovers went: a bounded clean-up robot for the businesses holding most of it (data_clean.queue_cleanup_robots — at most one a day each)."""
    try:
        from . import data_clean, data_quota
        data_quota.invalidate()
        m = data_quota.measure(force=True)
        if m["level"] in ("warn", "full"):
            data_clean.queue_cleanup_robots(m)
    except Exception:
        events.emit("error", "the business data clean-up robots could not be queued:\n" + traceback.format_exc()[-1200:])


def _recover() -> None:
    """A pass left `running` by a process that is gone: closed as failed."""
    for p in db.q("SELECT id FROM maintenance_passes WHERE status='running'"):
        if _bg.get("pass_id") == p["id"]:
            continue
        db.update("maintenance_passes", "id", p["id"], {"status": "failed", "ended_at": time.time(),
                                                        "error": WORDS["restart"], "summary": WORDS["restart"]})



def disk_due(now: float | None = None, disk: dict | None = None) -> tuple[bool, dict | None]:
    """Whether a full disk pass (including research) fires."""
    now = now or time.time()
    pct = int(setting("maintenance_disk_pct"))
    if pct <= 0:
        return False, None
    usage = app_usage()
    if not usage["ready"]:
        return False, None
    if db.get_setting("maintenance_research_app_bytes", None) is None:
        db.set_setting("maintenance_research_app_bytes", int(usage["total"]))
    disk = disk or disk_view(usage)
    w = disk.get("worst")
    if not w:
        return False, None
    used = float(w["pct_used"] or 0)
    hot = used >= pct or w["level"] in ("warn", "critical")
    if hot:
        if not db.get_setting("maintenance_disk_above_since", None):
            db.set_setting("maintenance_disk_above_since", now)
    else:
        if db.get_setting("maintenance_disk_above_since", None):
            db.set_setting("maintenance_disk_above_since", None)
        if used < pct - DISK_REARM_POINTS and w["level"] == "ok":
            db.set_setting("maintenance_disk_armed", True)
        return False, w
    fired = float(db.get_setting("maintenance_disk_fired_at", 0) or 0)
    if now - fired < DISK_COOLDOWN_S:
        return False, w
    armed = db.get_setting("maintenance_disk_armed", True) is not False
    rose = used >= float(db.get_setting("maintenance_disk_fired_pct", 0) or 0) + DISK_RISE_POINTS
    if not fired or armed or rose:
        return True, w
    return False, w


def pressure_due(now: float) -> bool:
    """Cheap retry after failure, or cleanup every six hours of pressure, even while folder sizes are unknown."""
    if cleanup_clock.waiting("maintenance_cleanup_clock", now):
        return False
    if cleanup_clock.retry_due("maintenance_cleanup_clock", now):
        return True
    pct = int(setting("maintenance_disk_pct"))
    if pct <= 0:
        return False
    hot = any(float(d.get("pct_used") or 0) >= pct or d.get("level") in ("warn", "critical") for d in _disks())
    if not hot:
        return False
    clock = cleanup_clock.state("maintenance_cleanup_clock")
    last = float(clock.get("last_success_at") or db.get_setting("maintenance_disk_fired_at", 0) or 0)
    return not last or now - last >= PRESSURE_CLEANUP_EVERY_S


def tick(now: float | None = None) -> str | None:
    """From ops.tick: closes what an old process left, keeps the jobs going, and starts the weekly or disk pass."""
    if not enabled():
        return None
    now = now or time.time()
    if now - _bg["last_tick"] < TICK_EVERY_S or now - _STARTED < STARTUP_GRACE_S:
        return None
    _bg["last_tick"] = now
    return _tick(now)


def _tick(now: float) -> str | None:
    try:
        jobs_tick(now)
    except Exception:
        events.emit("error", "maintenance jobs failed:\n" + traceback.format_exc()[-1500:])
    if running_pass():
        return None
    if db.get_setting("maintenance_last_at", None) is None:
        db.set_setting("maintenance_last_at", now)
    fire, w = disk_due(now)
    if fire:
        try:
            run_pass("disk")
        except RuntimeError:
            return None
        db.set_setting("maintenance_disk_fired_at", now)
        db.set_setting("maintenance_disk_fired_pct", float(w["pct_used"] or 0))
        db.set_setting("maintenance_disk_armed", False)
        return "disk"
    every = int(setting("maintenance_every_days"))
    last = float(db.get_setting("maintenance_last_at", now) or now)
    if every > 0 and now - last >= every * DAY:
        try:
            run_pass("weekly")
            return "weekly"
        except RuntimeError:
            return None
    if pressure_due(now):
        try:
            run_pass("pressure")
            return "pressure"
        except RuntimeError:
            return None
    return None


def next_at() -> float | None:
    every = int(setting("maintenance_every_days"))
    if every <= 0:
        return None
    last = db.get_setting("maintenance_last_at", None)
    return (float(last) if last is not None else time.time()) + every * DAY



def review(now: float | None = None, apply: bool = True) -> list[dict]:
    """[{business_id, check, problem, evidence, fix, applied}] — reconcile.check_maintenance copies them."""
    now = now or time.time()
    out = []
    p = running_pass()
    if p and now - float(p["started_at"]) > PASS_STUCK_S:
        t = _bg.get("thread")
        alive = t is not None and t.is_alive() and _bg.get("pass_id") == p["id"]
        if apply and not alive:
            db.update("maintenance_passes", "id", p["id"], {"status": "failed", "ended_at": now,
                                                            "error": "no thread works on it any more",
                                                            "summary": "failed: no thread works on it any more"})
        out.append({"business_id": None, "check": "maintenance_pass_stuck",
                    "problem": "A maintenance pass has been running for hours",
                    "evidence": f"pass #{p['id']} ({p['trigger']}) started {int((now - p['started_at']) // 3600)} h ago",
                    "fix": "closed as failed — its thread is gone" if apply and not alive else
                           "none — it is still working; the next tick closes it if its thread ends",
                    "applied": bool(apply and not alive)})
    every = int(setting("maintenance_every_days"))
    last = db.get_setting("maintenance_last_at", None)
    if enabled() and every > 0 and last is not None and now - float(last) > 2 * every * DAY \
            and now - _STARTED > STARTUP_GRACE_S:
        out.append({"business_id": None, "check": "maintenance_overdue", "problem": "Scheduled maintenance is overdue",
                    "evidence": f"every {every} day(s); the last pass started {int((now - float(last)) // DAY)} days ago",
                    "fix": "none — the next tick starts it; see Settings → Maintenance", "applied": False})
    since = db.get_setting("maintenance_disk_above_since", None)
    if since and now - float(since) > DAY:
        dv = disk_view()
        w = dv.get("worst")
        pct = int(setting("maintenance_disk_pct"))
        hot = bool(w) and pct > 0 and enabled() and (float(w["pct_used"] or 0) >= pct
                                                       or w["level"] in ("warn", "critical"))
        if not hot and dv["ready"] and apply:
            db.set_setting("maintenance_disk_above_since", None)
        done = db.q1("SELECT id FROM maintenance_passes WHERE status='done' AND started_at>=? LIMIT 1", (float(since),))
        if hot and dv["ready"] and w["used"] and w["app"] >= APP_SHARE_MIN * w["used"] and done \
                and not proposals(("open",)):
            out.append({"business_id": None, "check": "maintenance_disk_full",
                        "problem": "The disk stays above the maintenance trigger with nothing proposed",
                        "evidence": f"{float(w['pct_used'] or 0):.0f}% used for {int((now - float(since)) // 3600)} h; "
                                    f"the app's data {fmt(w['app'])} of {fmt(w['used'])}",
                        "fix": "none — archive or delete markets, or run maintenance now (Settings → Maintenance)",
                        "applied": False})
    for f in failed_jobs(now):
        b = db.business(f["business_id"] or "")
        out.append({"business_id": b["id"] if b else None, "check": "maintenance_job_failed",
                    "problem": "A maintenance job of a market's robot failed",
                    "evidence": f"proposal #{f['id']} “{f['title'][:80]}”: {(f['result'] or {}).get('said', '')[:200]}",
                    "fix": "none — the member applies it again or dismisses it (Settings → Maintenance)",
                    "applied": False})
    for b in db.businesses(include_archived=True):
        h = (b.get("meta") or {}).get("maint_hold")
        if not isinstance(h, dict) or not h.get("run"):
            continue
        r = _hold_over(b, h, now, apply)
        if r is not None:
            out.append({"business_id": b["id"], "check": "maintenance_hold_outlived",
                        "problem": "Collectors were held for a maintenance job that is over",
                        "evidence": f"hold for run {h['run']} ({r.get('status', 'gone')}"
                                    + (", past its 2 hours" if r.get("overtime") else "") + ")",
                        "fix": ("hold cleared — the collectors start again"
                                + (" (the job's run was ended)" if r.get("overtime") else "")) if apply
                        else "clear the hold", "applied": bool(apply)})
    return out


FAILED_SHOWN_DAYS = 7


def failed_jobs(now: float | None = None) -> list[dict]:
    """Business jobs that failed within FAILED_SHOWN_DAYS and wait for the member's Apply again or Dismiss."""
    now = now or time.time()
    return [_row(r) for r in db.q("SELECT * FROM maintenance_proposals WHERE kind='business_job' AND status='failed' "
                                  "AND updated_at>? ORDER BY updated_at DESC LIMIT 50", (now - FAILED_SHOWN_DAYS * DAY,))]


def screen(b: dict) -> dict | None:
    """The state review's per-business field `maint_job`: only for a business with a maintenance job (its proposal's title and status, whether its collectors are held) — None otherwise."""
    p = _row(db.q1("SELECT * FROM maintenance_proposals WHERE business_id=? AND kind='business_job' AND status IN "
                   "('waiting','running') ORDER BY id DESC LIMIT 1", (b["id"],)))
    hold = holds_collectors(b)
    if not p and not hold:
        return None
    return {"title": (p or {}).get("title"), "status": WORDS["pstatus"].get((p or {}).get("status"), ""),
            "wait": (p or {}).get("wait_reason") or None, "collectors_held": hold}



def _proposal_view(p: dict, names: dict[str, str]) -> dict:
    """One card: every word the server's."""
    d = p["detail"] or {}
    robot = d.get("robot") or {}
    job = p["kind"] == "business_job"
    b = db.business(p["business_id"]) if p["business_id"] and job else None
    name = (b or {}).get("name") or names.get(p["business_id"] or "") or "the market"
    refusal = (job_refusal(b) if job and p["status"] in ("open", "failed") else
               vacuum_refusal() if p["kind"] == "app_op" and p["op"] == "db_vacuum" and p["status"] == "open" else None)
    actions = []
    job_confirm = WORDS["job_confirm"].format(name=name, title=p["title"])
    if p["status"] == "failed" and job:
        actions.append({"op": "apply", "label": WORDS["again"], "tip": WORDS["again_tip"], "confirm": job_confirm,
                        "danger": False, "refusal": refusal})
    elif p["status"] == "open" and p["kind"] == "note":
        actions.append({"op": "apply", "label": WORDS["noted"], "tip": WORDS["noted_tip"], "confirm": "",
                        "danger": False, "refusal": None})
    elif p["status"] == "open":
        if p["kind"] == "app_op":
            confirm = d.get("confirm")
            if not confirm:
                try:
                    plan = _plan(p["op"], p["business_id"] if p["op"] in PER_BUSINESS else None)
                    confirm = _words(p["op"], plan, (plan["items"] or [None])[0]
                                     if p["op"] in PER_BUSINESS else None)["confirm"]
                except Exception:
                    confirm = WORDS["plan_changed"]
        else:
            confirm = job_confirm
        actions.append({"op": "apply", "label": WORDS["apply"], "tip": WORDS["apply_tip"], "confirm": confirm,
                        "danger": p["kind"] == "app_op" and p["op"] in ("trash_all", *PER_BUSINESS),
                        "refusal": refusal})
    if p["status"] in ("open", "waiting") or (p["status"] == "failed" and job):
        actions.append({"op": "dismiss", "label": WORDS["dismiss"], "tip": WORDS["dismiss_tip"]})
    bytes_words = None if p["kind"] == "note" and not p["bytes_estimate"] else (
        WORDS["app_estimate"] if p["kind"] == "app_op" else WORDS["estimate_robot"]).format(bytes=fmt(p["bytes_estimate"]))
    return {"id": p["id"], "kind": p["kind"], "kind_words": WORDS["kind"].get(p["kind"], p["kind"]), "op": p["op"],
            "business_id": p["business_id"], "business": names.get(p["business_id"] or ""), "title": p["title"],
            "why": p["why"], "risk": d.get("risk") or None, "bytes": p["bytes_estimate"], "bytes_words": bytes_words,
            "robot_words": (WORDS["robot_says" if robot.get("title") else "robot_says_untitled"].format(
                title=robot.get("title") or "", why=robot.get("why") or "—", bytes=fmt(robot.get("bytes")))
                            if robot and p["kind"] == "app_op" else None),
            "by": "the maintenance robot" if p["by"] == "robot" else "the app", "status": p["status"],
            "status_words": WORDS["pstatus"].get(p["status"], p["status"]),
            "wait": p["wait_reason"] or None, "said": (p["result"] or {}).get("said"), "created_at": p["created_at"],
            "decided_at": p["decided_at"], "decided_by": p["decided_by"] or None, "actions": actions,
            "refusal": refusal, "plan_key": plan_key(p) if p["kind"] == "app_op" else None}


def _pass_view(p: dict) -> dict:
    r = p["research"] or {}
    return {"id": p["id"], "trigger": p["trigger"], "trigger_words": WORDS["trigger"].get(p["trigger"], p["trigger"]),
            "started_at": p["started_at"], "ended_at": p["ended_at"], "status": p["status"],
            "status_words": WORDS["status"].get(p["status"], p["status"]),
            "freed_words": fmt(p["freed_bytes"]) if p["freed_bytes"] else "—", "summary": p["summary"] or "",
            "cost_words": _cost(float(p["cost_usd"] or 0)) if p["cost_usd"] else "—",
            "research_words": (r.get("summary") or "")[:600] or None, "by": p.get("by") or None}


def _data_meter() -> dict | None:
    try:
        from . import data_quota
        return data_quota.meter()
    except Exception:
        return None


def summary() -> dict:
    """One line for the Settings card and the Resources panel: the last pass, what waits, the next pass."""
    last = (passes(1) or [None])[0]
    open_ = proposals(("open",))
    nxt = next_at()
    if not last:
        line = WORDS["never"]
    elif last["status"] == "running":
        line = WORDS["running"] + "."
    else:
        line = WORDS["summary_line"].format(what=last["summary"] or WORDS["status"].get(last["status"], last["status"]))
    return {"title": WORDS["title"], "line": line, "last_at": last["started_at"] if last else None,
            "open": len(open_), "open_words": (WORDS["proposed"].format(n=len(open_), s=_s(len(open_)),
                                                                        bytes=fmt(sum(p["bytes_estimate"] for p in open_)))
                                               if open_ else WORDS["proposals_none"]),
            "next_at": nxt, "next_words": WORDS["next"] if nxt else WORDS["off"], "link_label": WORDS["link"],
            "url": "#/maintenance", "note": WORDS["note"]}


def view() -> dict:
    from . import ram
    usage = app_usage()
    dv = disk_view(usage)
    names = {b["id"]: b["name"] for b in db.q("SELECT id, name FROM businesses")}
    again = failed_jobs()
    live = [_proposal_view(p, names) for p in [*proposals(OPEN_STATES), *again]]
    shown = {p["id"] for p in again}
    decided = [_proposal_view(p, names) for p in proposals(("applied", "dismissed", "failed", "expired"),
                                                           limit=DECIDED_SHOWN + len(shown))
               if p["id"] not in shown][:DECIDED_SHOWN]
    es = trash_entries()
    run = running_pass()
    last = passes(1)
    nxt = next_at()
    tmp = ram.tmp_files()
    tmp_words = ram.tmp_files_words(tmp)
    other = [{"name": x["name"], "bytes_words": fmt(x["bytes"]) + ("+" if x["partial"] else "")} for x in other_items()]
    trash = [{"name": e["name"], "label": e["label"],
              "was": WORDS["trash_was"].format(name=names[e["business_id"]])
              if e.get("kind") != "menu_history" and names.get(e.get("business_id") or "")
              and names[e["business_id"]] != e["label"] else None,
              "deleted_at": e["deleted_at"], "due_at": e["due_at"], "bytes": e["bytes"],
              "bytes_words": fmt(e["bytes"]) + ("+" if e["partial"] else ""),
              "confirm": WORDS["trash_delete_confirm"].format(label=e["label"], bytes=fmt(e["bytes"])),
              "label_delete": WORDS["trash_delete"], "tip": WORDS["trash_delete_tip"]} for e in es]
    total = sum(e["bytes"] for e in es)
    st = settings()
    return {
        "title": WORDS["title"], "note": WORDS["note"],
        "run": {"label": WORDS["run_now"], "tip": WORDS["run_now_tip"], "running": bool(run),
                "running_words": WORDS["running"] if run else None},
        "status": {"last": _pass_view(last[0]) if last else None, "never": WORDS["never"], "last_label": "Last pass",
                   "next_at": nxt, "next_words": WORDS["next"] if nxt else WORDS["off"],
                   "next_due": WORDS["next_due"] if nxt and nxt <= time.time() else None},
        "disk": {"title": WORDS["disk_title"], "note": disk_note(dv), "rows": dv["rows"],
                 "app_words": fmt(usage["total"]) if usage["ready"] else WORDS["disk_unknown"],
                 "largest_other": other,
                 "largest_other_label": WORDS["disk_other_label"] if other else None,
                 "largest_other_words": " · ".join(f"{x['name']} {x['bytes_words']}" for x in other) or None,
                 "tmp": WORDS["tmp"].format(words=tmp_words) if tmp_words else None,
                 "business_data": _data_meter(),
                 "database": {**db_facts(), "words": f"the app's database {fmt(_db_files())}, "
                                                     f"{fmt(db_facts()['reclaimable'])} of it empty space"}},
        "past_menus": history_cleanup.inventory(),
        "trash": {"title": WORDS["trash_title"], "note": WORDS["trash_note"].format(keep=trash_keep_words()),
                  "entries": trash, "none": WORDS["trash_none"],
                  "total_words": f"{len(es)} item{_s(len(es))}, {fmt(total)}" if es else "",
                  "empty": {"label": WORDS["trash_empty"], "tip": WORDS["trash_empty_tip"],
                            "confirm": WORDS["trash_empty_confirm"].format(bytes=fmt(total), n=len(es), s=_s(len(es))),
                            "names": [e["name"] for e in es]}
                  if es else None, "due_words": "normal expiry" if trash_space_policy() else "goes"},
        "proposals": {"title": WORDS["proposals_title"], "none": WORDS["proposals_none"], "items": live},
        "decided": {"title": WORDS["decided_title"], "items": decided},
        "passes": {"title": WORDS["passes_title"], "none": WORDS["passes_none"],
                   "items": [_pass_view(p) for p in passes(20)]},
        "settings": {"title": WORDS["settings_title"], "values": st, "fields": FIELDS, "save": "Save",
                     "save_tip": "Save these maintenance settings"},
        "manual": {"title": WORDS["manual_title"], "tip": WORDS["manual_tip"], "text": manual_text()},
    }



def member_only(request: Request | None) -> str:
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, WORDS["agent"].format(who=c["label"]))
    return c["label"]


def register_agent_commands() -> None:
    """No robot commands of its own: the research is an in-app agent with its own tools, a business job uses the business robot's commands (all but JOB_REFUSED_COMMANDS: command_refusal)."""


JOB_REFUSED_COMMANDS = ("ask", "browser", "login_probe", "login_show", "login_propose", "login_verify", "login_run")
_JOB_REFUSED_WORDS = {"ask": "job_no_ask", "browser": "job_no_browser",
                      **{c: "job_no_browser" for c in JOB_REFUSED_COMMANDS if c.startswith("login_")}}


def command_refusal(cmd: str, body: Any, ctx: dict) -> str | None:
    """Why a maintenance job's robot (ROLE_JOB) may not run `cmd` (agent_api.agent_call's chain) — None for every other command and every other robot."""
    from . import market_updates
    if (cmd not in JOB_REFUSED_COMMANDS and cmd not in market_updates.SPEND_COMMANDS) or not ctx.get("run_id"):
        return None
    r = db.q1("SELECT role FROM runs WHERE id=?", (ctx["run_id"],))
    if not r or (r["role"] or "") != ROLE_JOB:
        return None
    if cmd in JOB_REFUSED_COMMANDS:
        return WORDS[_JOB_REFUSED_WORDS[cmd]]
    return market_updates.WORDS["no_spend"].format(who="maintenance job", cmd=cmd.replace("_", " "))


@router.get("/api/maintenance")
def get_view():
    return view()


@router.get("/api/maintenance/summary")
def get_summary():
    return summary()


@router.post("/api/maintenance/run")
def post_run(request: Request):
    who = member_only(request)
    try:
        p = run_pass("manual", who)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "said": WORDS["started"], "pass": _pass_view(p) if p.get("trigger") else None, **view()}


@router.post("/api/maintenance/proposals/{pid}/{op}")
def post_proposal(pid: int, op: str, request: Request, body: dict = Body(default={})):
    who = member_only(request)
    if op not in ("apply", "dismiss"):
        raise HTTPException(404, "unknown operation")
    seen = (body or {}).get("plan_key") if isinstance(body, dict) else None
    try:
        out = apply(pid, who, seen=str(seen) if seen else None) if op == "apply" else dismiss(pid, who)
    except KeyError:
        raise HTTPException(404, WORDS["unknown"]) from None
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from None
    return {"ok": True, **out, **view()}


@router.post("/api/maintenance/history/{bid}/mark")
def mark_history(bid: str, request: Request, body: dict = Body(...)):
    member_only(request)
    try:
        return history_cleanup.mark(bid, body.get("version"), body.get("action"), body.get("menu"))
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    except (RuntimeError, OSError) as e:
        raise HTTPException(409, str(e) if isinstance(e, RuntimeError) else history_cleanup.CHANGED) from None


@router.post("/api/maintenance/history/{action}")
def past_menus(action: str, request: Request, body: dict = Body(...)):
    who = member_only(request)
    if action not in ("preview", "apply"):
        raise HTTPException(404, "unknown operation")
    try:
        items, preview = history_cleanup.review(body)
        if action == "preview":
            return preview
        if body.get("plan_key") != preview["plan_key"]:
            raise RuntimeError(history_cleanup.CHANGED)
        if not _apply_lock.acquire(blocking=False):
            raise RuntimeError(WORDS["apply_busy"])
        try:
            result = history_cleanup.execute(items, body["mode"], who)
        finally:
            _apply_lock.release()
        return {**result, **view()}
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    except (RuntimeError, OSError) as e:
        raise HTTPException(409, str(e) if isinstance(e, RuntimeError) else history_cleanup.CHANGED) from None


@router.post("/api/maintenance/trash/empty")
def post_trash_empty(request: Request, body: dict = Body(default={})):
    who = member_only(request)
    names = (body or {}).get("names") if isinstance(body, dict) else None
    if names is not None and not (isinstance(names, list) and all(isinstance(n, str) for n in names)):
        raise HTTPException(422, "names: a list of the trash's entry names")
    out = delete_trash(names, missing_ok=True) if names is not None else delete_trash(None)
    said = WORDS["trash_done"].format(n=out["count"], s=_s(out["count"]), bytes=fmt(out["bytes"]))
    if out.get("kept"):
        said += f" {out['kept']} newer item{_s(out['kept'])} stay in the trash."
    if out.get("stuck_words"):
        said += f" {out['stuck_words']}"
    events.emit("system", f"maintenance by {who}: the trash emptied — {said}")
    events.state(None, "maintenance")
    events.state(None, "resources")
    return {"ok": True, "said": said, **out, **view()}


@router.post("/api/maintenance/trash/{name}/delete")
def post_trash_delete(name: str, request: Request):
    who = member_only(request)
    out = delete_trash([name])
    said = WORDS["trash_done"].format(n=out["count"], s=_s(out["count"]), bytes=fmt(out["bytes"]))
    if out.get("stuck_words"):
        said += f" {out['stuck_words']}"
    events.emit("system", f"maintenance by {who}: “{name}” deleted from the trash — {said}")
    events.state(None, "maintenance")
    events.state(None, "resources")
    return {"ok": True, "said": said, **out, **view()}


@router.get("/api/maintenance/settings")
def get_settings():
    return {"values": settings(), "fields": FIELDS}


@router.post("/api/maintenance/settings")
def post_settings(request: Request, body: dict = Body(...)):
    who = member_only(request)
    try:
        clean = validate_settings(body)
    except ValueError as e:
        raise HTTPException(422, {"errors": e.args[0] if e.args and isinstance(e.args[0], list) else [str(e)]})
    notes = clean.get("maintenance_notes")
    if notes:
        from . import secretscan
        why = secretscan.refusal(notes, "maintenance notes", values=secretscan.own_values())
        if why:
            raise HTTPException(422, why)
    for k, v in clean.items():
        db.set_setting(k, v)
    if clean:
        events.emit("system", f"maintenance settings changed by {who}: "
                    + ", ".join(f"{k}={'(text)' if k == 'maintenance_notes' else v}" for k, v in clean.items()))
    if "maintenance_notes" in clean:
        write_manual()
    events.state(None, "maintenance")
    return {"ok": True, "said": WORDS["settings_saved"], **view()}
