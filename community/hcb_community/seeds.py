"""What a fresh install starts with: nothing is sent to HyperC until the member says so, and the harness that is there.

The defaults go into the app's own table of defaults (seams.py), so a setting nobody touched is private in every place
the app reads it. The three privacy settings are also written once, before the first start's orchestrator runs: from then
on they are the member's, and a later version with other defaults never changes them."""
from __future__ import annotations

import os
import shutil

PRIVACY = ("telemetry", "improvements_send", "auto_escalate")
STATE = "state.json"
GB = 10 ** 9
LOW_GB, STOP_GB = 15, 6                               # free space at which a large disk counts as low, and as full


def harness() -> str:
    """HyperC's robot runs in DSH or in Codex. The app's default is DSH; a bundle without it has Codex."""
    from bizbuilder import dsh_runner
    b = dsh_runner.binary()
    return "dsh" if os.path.isfile(b) and os.access(b, os.X_OK) else "codex"


def disk_lines(total: float) -> dict:
    """When the disk counts as low. The app's own lines are shares (8 % and 4 % free) of a small machine that is all
    its own. A member's disk is large and mostly theirs: 8 % of 1 TB is 80 GB, and with 70 GB free no business could be
    made. So on a large disk the lines are amounts, and the clean-up that a full disk starts begins later."""
    if total <= 0:
        return {}
    return {"disk_warn_pct": round(min(8.0, 100 * LOW_GB * GB / total), 3),
            "disk_critical_pct": round(min(4.0, 100 * STOP_GB * GB / total), 3),
            **({"maintenance_disk_pct": 95} if total > 200 * GB else {})}


def _smallest_disk() -> int:
    from bizbuilder import config
    sizes = []
    for p in (config.HOME, config.WORKDIR):
        try:
            sizes.append(shutil.disk_usage(p).total)
        except OSError:
            pass
    return min(sizes, default=0)


def defaults() -> dict:
    from . import agents_own
    # (one big step of a robot may take half of the memory, not the app's 75 %: the member works on this computer too)
    return {**{k: False for k in PRIVACY}, "cloud_browser_captchas": False, "hyperc_harness": harness(), "ram_op_max_pct": 50.0,
            **disk_lines(_smallest_disk()), **agents_own.defaults()}


def state() -> dict:
    from . import shared
    s = shared.read_json(STATE, {})
    return s if isinstance(s, dict) else {}


def remember(**kv) -> dict:
    from . import shared
    s = {**state(), **kv}
    shared.write_json(STATE, s)
    return s


def first_start() -> bool:
    """Write the privacy settings of a new home, once. A value that is there already (a home from another install) is
    the member's and stays. True when this was the first start."""
    from bizbuilder import db

    from . import VERSION
    if state().get("seeded"):
        return False
    for k in PRIVACY:
        if db.q1("SELECT 1 FROM settings WHERE key=?", (k,)) is None:
            db.set_setting(k, False)
    remember(seeded=VERSION)
    return True


def privacy() -> dict:
    from bizbuilder import db
    return {k: bool(db.get_setting(k, False)) for k in PRIVACY}


def agree(on: bool) -> None:
    """All three on or off: they belong to the one switch of share.py. As when the app saves them: with the market figures off, HyperC
    is asked to delete the totals it has."""
    from bizbuilder import db, earnings_report
    was = privacy()
    for k in PRIVACY:
        if was[k] != on:
            db.set_setting(k, on)
            if k == "telemetry":                       # (at once: if the next one fails, a second try finds nothing changed)
                earnings_report.sharing_changed(telemetry=on)
