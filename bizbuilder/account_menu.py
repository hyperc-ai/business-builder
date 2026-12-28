from __future__ import annotations

import os
import threading
import time
from typing import Any
from urllib.parse import quote, urlsplit

from . import account, app_access, appstore, config

WORDS = {
    "button_tip": "Your HyperC account — the API console, the Market Store, Settings and Sign out",
    "anonymous": "Account",
    "signed_in": "Signed in as {name}",
    "signed_in_unknown": "Signed in to HyperC",
    "local_key": "Signed in with this machine's P34 key",
    "local_testing": "Local testing — no HyperC account",
    "console": "API console",
    "console_tip": "Your HyperC account in a new tab: user name, e-mail, password, plan, credits and API keys",
    "credits": "Transfer and manage credits",
    "credits_tip": "Open your HyperC account in a new tab to transfer credits, manage balances and view the ledger",
    "store": "Market Store",
    "store_tip": "The HyperC Market Store in a new tab: markets to claim, buy or publish",
    "settings": "Settings",
    "settings_tip": "This app's own settings: who pays for the robots' tokens, robot models, agents, demo mode",
    "signout": "Sign out",
    "signout_tip": "Sign out of HyperC in this browser — the API console, the Market Store and every Business Builder "
                   "app; it asks once to confirm. Your robots keep working",
    "signout_fallback_tip": "Opens the API console — its Sign out button signs you out of HyperC in this browser",
    "signout_local_tip": "Forget the P34 key on this machine and go back to the login page — your businesses stay",
}

PROBE_EVERY_S = 3600
_probe: dict[str, Any] = {"at": 0.0, "ok": None}
_probe_lock = threading.Lock()


def _probe_on() -> bool:
    return (config.EDITION == "cloud" and bool(config.CONSOLE_URL)
            and os.environ.get("HCB_CONSOLE_PROBE", "on").strip().lower() not in ("0", "off", "false", "no"))


def _check() -> None:
    import httpx
    from . import outbound
    try:
        r = outbound.get(f"{config.CONSOLE_URL}/logout", timeout=8, follow_redirects=False,
                         headers={"User-Agent": config.USER_AGENT})
    except httpx.HTTPError:
        return
    _probe["ok"] = r.status_code not in (404, 405)


def console_signout_page() -> bool:
    """Whether the API console has its sign-out page; starts the hourly background check (never waits on it)."""
    if not _probe_on():
        return True
    now = time.time()
    with _probe_lock:
        due = now - _probe["at"] >= PROBE_EVERY_S
        if due:
            _probe["at"] = now
    if due:
        threading.Thread(target=_check, daemon=True, name="hcb-console-signout-probe").start()
    return _probe["ok"] is not False


def _signout(cloud: bool) -> dict:
    if not cloud:
        return {"label": WORDS["signout"], "tip": WORDS["signout_local_tip"], "local": True, "href": None}
    if console_signout_page():
        return {"label": WORDS["signout"], "tip": WORDS["signout_tip"], "local": False,
                "href": f"{config.CONSOLE_URL}/logout?next=builder"}
    return {"label": WORDS["signout"], "tip": WORDS["signout_fallback_tip"], "local": False, "fallback": True,
            "href": f"{config.CONSOLE_URL}/dashboard"}


def view(request: Any = None, caps: dict | None = None) -> dict:
    """The bootstrap's `account`: {name, line, button, button_tip, items: [{id, label, tip, href, ext}], signout}."""
    cloud = config.EDITION == "cloud"
    caps = caps if caps is not None else account.capabilities()
    who = app_access.viewer(request)
    if app_access.header_viewer(request):
        name = who.get("username") or (who.get("owner_username") if who.get("known") and not who.get("guest") else None)
    else:
        name = app_access.known_owner_name()
    at = f"@{name}" if name else None
    if at:
        line = WORDS["signed_in"].format(name=at)
    elif cloud:
        line = WORDS["signed_in_unknown"]
    elif caps.get("skipped"):
        line = WORDS["local_testing"]
    elif caps.get("p34"):
        line = WORDS["local_key"]
    else:
        line = None
    items = []
    if config.CONSOLE_URL:
        items.append({"id": "console", "label": WORDS["console"], "tip": WORDS["console_tip"],
                      "href": f"{config.CONSOLE_URL}/dashboard", "ext": True})
        destination = urlsplit(config.CONSOLE_URL).path.rstrip("/") + "/dashboard#wallet"
        items.append({"id": "credits", "label": WORDS["credits"], "tip": WORDS["credits_tip"],
                      "href": f"{config.CONSOLE_URL}/?next={quote(destination, safe='/')}", "ext": True})
    store = appstore.store_url()
    if store:
        items.append({"id": "store", "label": WORDS["store"], "tip": WORDS["store_tip"], "href": store, "ext": True})
    from . import ugs
    groups = ugs.groups_menu_item()
    if groups:
        items.append(groups)
    items.append({"id": "settings", "label": WORDS["settings"], "tip": WORDS["settings_tip"], "href": "#/settings",
                  "ext": False})
    can_out = cloud or bool(caps.get("p34") or caps.get("skipped"))
    return {"name": at, "line": line, "button": at or WORDS["anonymous"], "button_tip": WORDS["button_tip"],
            "items": items, "signout": _signout(cloud) if can_out else None}
