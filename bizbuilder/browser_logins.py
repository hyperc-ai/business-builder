from __future__ import annotations

import re
import threading
import urllib.parse
import time
from typing import Any

from . import browser, db, vault
from . import workflow_schema

db.ensure_column("tasks", "login_name", "TEXT NOT NULL DEFAULT ''")
db.register_schema("CREATE INDEX IF NOT EXISTS vault_audit_name ON vault_audit(name, ts);")

KINDS = ("login", "totp")
TYPED_TTL_S = 1800
NAME_MAX = 120
LABEL_MIN = 3
SHOWN_MAX = 12

_LOGIN_HOST = re.compile(r"(?i)^(?:login|logon|signin|sign-in|auth|account|accounts|sso|id|idp|passport|secure|"
                         r"identity|myaccount)\.")
_LOGIN_PATH = re.compile(
    r"(?i)(?:^|[/._-])(?:log[-_]?in|log[-_]?on|sign[-_]?in|sign[-_]?on|sso|saml|oauth2?|openid|auth|authorize|"
    r"authenticate|authentication|session[s]?/new|signin|ap/signin|identifier|challenge|2fa|mfa|otp|two[-_]?factor|"
    r"verify|verification)(?:$|[/._?#&=-])")

WORDS = {
    "button": "Logins",
    "button_tip": "Your saved logins for this site (from Passwords & Keys) — the username and password to type here",
    "title": "Log in to {site}",
    "title_none": "Saved logins",
    "drag_tip": "Drag to move this card off the page's fields",
    "minimize": "Minimize",
    "minimize_tip": "Fold the card to its title (drag it anywhere)",
    "expand_tip": "Show the saved logins again",
    "close": "Close",
    "close_tip": "Hide this card — the toolbar's “Logins” button shows it again",
    "why_handoff": "The robot handed you this login — it named the saved login below.",
    "why_request": "You are logging in for the robot's request — the saved login it asked for:",
    "why_typed": "The robot logs in here with this saved login:",
    "why_guess": "No login was named for this page — the saved logins that match {site}:",
    "why_guess_none": "No login was named for this page.",
    "how": "Copy a value, click the field on the page, then paste (Ctrl+V / ⌘V) — the paste is typed into the page.",
    "username": "Username",
    "password": "Password",
    "code": "2FA code",
    "no_username": "(no username saved)",
    "no_password": "(no password saved)",
    "reveal": "Reveal",
    "reveal_tip": "Show the saved password on screen (the read is logged in Passwords & Keys)",
    "hide": "Hide",
    "hide_tip": "Hide the password again",
    "copy": "Copy",
    "copy_user_tip": "Copy the username — then click the field on the page and paste",
    "copy_pass_tip": "Copy the password without showing it (the read is logged in Passwords & Keys) — then click the "
                     "field on the page and paste",
    "code_get": "Get code",
    "code_tip": "Generate the current authenticator code (the read is logged in Passwords & Keys)",
    "code_copy_tip": "Copy the current authenticator code — then click the field on the page and paste",
    "code_left": "{s} s left",
    "code_expired": "Expired — get a new code",
    "copied": "Copied — click the field on the page and paste (Ctrl+V / ⌘V).",
    "badge_exact": "named by the robot",
    "badge_request": "asked for",
    "badge_typed": "used by the robot here",
    "badge_url": "saved for {site}",
    "badge_name": "name mentions “{label}”",
    "shared": "Shared with you by {who} — the password is never shown on screen; the robot types it for you.",
    "missing": "The robot named the login “{name}”, but it is not saved for this business in Passwords & Keys.",
    "missing_add": "Add it",
    "missing_tip": "Open Passwords & Keys with “{name}” filled in — the robot logs in with it next time",
    "more": "Other saved logins for {site}",
    "open_vault": "Passwords & Keys",
    "open_vault_tip": "Open the saved logins (Passwords & Keys) — to change one, or add a login for this site",
    "empty": "No saved login matches {site}. Log in with your own details — or save the login in Passwords & Keys "
             "so the robot can log in by itself next time.",
    "robot_named": "The member's Browser tab shows the saved login “{name}” beside the page (username, and the "
                   "password on Reveal).",
    "robot_named_missing": "“{name}” is not in the vault for this business (`hcb vault list`): the member sees the "
                           "site's saved logins instead, if any.",
    "robot_named_other": "“{name}” is a {kind}, not a login: the member sees the site's saved logins instead, if any "
                         "— name the site's login with --vault.",
    "not_login": "The robot named “{name}”, which is saved as a {kind}, not a login — the saved logins for this site "
                 "are below.",
    "robot_bad_name": "--vault: a vault entry's name (`hcb vault list`) — not one of the app's own (__…), at most "
                      f"{NAME_MAX} characters",
    "robot_named_signin": "The member's Browser tab shows the logins of the sign-in steps “{name}” beside the page "
                          "(each one's values only on its own step's site).",
    "why_signin": "The robot handed you the sign-in steps “{name}” — the saved logins of its steps:",
    "badge_step": "step {n} of “{recipe}”",
    "other_site": "for {site} — not this page",
    "rec_notice": "Whatever you type goes straight to the page and is not logged. While you sign in, the app notes "
                  "which sites and kinds of fields you go through (never what you type), so it can offer to save the "
                  "steps for the robot.",
    "rec_off": "Don't note this sign-in",
    "rec_on_again": "Note this sign-in again",
    "rec_noted": "the app noted how the member signed in to {site} (sites and kinds of fields, never what was typed) "
                 "— checklist item #{task} saves the steps for the robot",
    "rec_title": "Save how you signed in to {site}?",
    "rec_summary": "You {steps}.",
    "rec_then": ", then ",
    "rec_step_credentials": "typed a username and password on {host}",
    "rec_step_identifier": "typed a username or e-mail on {host}",
    "rec_step_password": "typed a password on {host}",
    "rec_step_sso": "signed in through {provider}",
    "rec_step_sso_session": "chose your {provider} account (already signed in)",
    "rec_step_code": "typed a {n}-digit code",
    "rec_step_code_any": "typed a code",
    "rec_step_member": "{why}",
    "rec_step_lead": "the robot typed the username and password on {host} before it handed the page to you — the "
                     "login it signs in with first",
    "rec_step_lead_sso": "the robot's proposed steps sign in through {provider} first, before the code — the account "
                         "it signs in with",
    "rec_step_lead_member": "{why} (from the robot's proposed steps, before the code)",
    "rec_intro": "Pick the saved entry for each step — the robot then signs in like this by itself.",
    "rec_step_n": "Step {n}",
    "rec_choose": "Choose…",
    "rec_other_sites": "── other sites ──",
    "rec_new": "+ New entry",
    "rec_new_tip": "Save a new {kind} in a form below the browser — the steps stay as they are here",
    "rec_new_mailbox": "+ New mailbox",
    "rec_new_totp": "+ New authenticator",
    "rec_new_missing": "No {kind} is saved for this step yet — “+ New entry” saves one.",
    "rec_code_q": "Where did the code come from?",
    "rec_code_email": "From e-mail",
    "rec_code_totp": "From an authenticator app",
    "rec_code_sms": "By SMS / on my phone",
    "rec_code_sms_note": "The robot hands this step to you each time.",
    "rec_mailbox": "Mailbox",
    "rec_from": "Sent from",
    "rec_totp": "Authenticator",
    "rec_code_need": "Step {n}: say where the code came from.",
    "rec_entry_need": "Step {n}: choose its saved entry (or “+ New entry”).",
    "rec_name": "Save as",
    "rec_update": "Update the steps of “{name}” (usable by {scope})",
    "rec_usable": "Usable by",
    "rec_usable_tip": "The businesses whose robots may sign in with these steps — at first every business that may "
                      "use all the entries chosen above",
    "rec_all": "All businesses",
    "rec_usable_n": "{n} businesses",
    "rec_edit": "Edit all steps…",
    "rec_edit_tip": "Open the steps in Passwords & Keys — to remove, reorder or add steps and set the fields",
    "rec_save": "Save as sign-in steps",
    "rec_save_tip": "Save these steps in Passwords & Keys — no password is in them, each step uses a saved entry",
    "rec_saved": "Saved “{name}” — the robot signs in to {site} with these steps from now on.",
    "rec_test_intro": "Test it: the steps run once in a fresh browser.",
    "rec_not_now": "Not now",
    "rec_not_now_tip": "Put this away — nothing is saved; the next time you sign in, the app asks again",
    "rec_dismissed": "Put away — nothing was saved. The next time you sign in here, the app asks again.",
    "rec_dismissed_item": "(put away by the member on the Browser tab: “Not now”)",
    "rec_dismissed_kept": "Put away — nothing was saved. The robot's own proposal of sign-in steps for {site} stays on "
                          "the checklist.",
    "rec_taken": "“{name}” is another kind of entry in Passwords & Keys — save the steps as “{offer}”?",
    "rec_other_site": "“{name}” is the sign-in steps for {rsite}, not {site} — choose another name.",
    "rec_bad_name": "The name: 1-80 letters, digits, spaces and . _ : - (never starting with __).",
    "rec_gone": "These sign-in notes were saved or put away already.",
    "rec_lead_none": "These steps start at a code — the sign-in before it (the site's username and password) is "
                     "missing: add it with “Edit all steps…”.",
    "rec_steps_changed": "The robot's proposed steps for this site changed since this card was shown — nothing was "
                         "saved: close the card and open it again, or use “Edit all steps…”.",
}
REC_KEYS = tuple(k for k in WORDS if k.startswith("rec_") and k not in ("rec_noted", "rec_notice", "rec_off",
                                                                         "rec_on_again", "rec_dismissed_item",
                                                                         "rec_dismissed_kept"))

_lock = threading.Lock()
_typed: dict[str, dict] = {}
_typed_login: dict[str, dict] = {}



def check_name(name: Any) -> str:
    """The hand-off's `--vault NAME` cleaned, or '' for none — ValueError (its words) for a name no robot reads."""
    n = re.sub(r"\s+", " ", str(name or "")).strip()
    if not n:
        return ""
    if n.startswith("__") or len(n) > NAME_MAX:
        raise ValueError(WORDS["robot_bad_name"])
    return n


def name_task(tid: int | None, name: str) -> None:
    """Keep the login a hand-off (or the session request standing for it) is for on its question."""
    if tid and name:
        db.x("UPDATE tasks SET login_name=? WHERE id=?", (name, int(tid)))


def robot_note(bid: str, name: str) -> str:
    """What the hand-off's reply tells the robot about the login it named."""
    if not name:
        return ""
    r = vault.resolve(name, bid)
    row = r.get("row")
    ok = bool(row) and vault._in_scope(row, bid) and r.get("via") != "ambiguous"
    if ok and row.get("kind") == "signin":
        return WORDS["robot_named_signin"].format(name=name)
    if ok and row.get("kind") not in KINDS:
        return WORDS["robot_named_other"].format(name=name, kind=vault.KIND_WORDS.get(row.get("kind"), "entry"))
    return WORDS["robot_named" if ok else "robot_named_missing"].format(name=name)


def note_typed(bid: str | None, name: str | None, url: str | None, kind: str = "login") -> None:
    if kind == "identity":
        return
    try:
        site = browser.site(browser.host_of(url)) if url else ""
        if not bid or not name or not site:
            return
        now = time.time()
        with _lock:
            _typed[bid] = {"name": str(name), "site": site, "at": now}
            if kind == "login":
                _typed_login[bid] = dict(_typed[bid])
            for d in (_typed, _typed_login):
                for k in [k for k, v in d.items() if now - v["at"] > TYPED_TTL_S]:
                    d.pop(k, None)
    except Exception:
        pass


def typed_login(bid: str | None, site: str, within_s: float = TYPED_TTL_S) -> str:
    """The LOGIN the robot typed into a page of `site` lately (`note_typed`, TYPED_TTL_S) — '' for none: the account a mailed code is for (agent_api --mailcode binds the recipient to its address)."""
    with _lock:
        ty = dict(_typed_login.get(bid or "") or {})
    if ty and site and ty.get("site") == site and time.time() - ty["at"] <= within_s:
        return str(ty.get("name") or "")
    return ""


def forget(bid: str | None = None) -> None:
    """Tests: no login typed lately (one business's, or every one)."""
    with _lock:
        if bid:
            _typed.pop(bid, None)
            _typed_login.pop(bid, None)
        else:
            _typed.clear()
            _typed_login.clear()



def site_of(url: str | None) -> str:
    """The registrable site of an address — a vault entry's, written with or without its scheme ('' for none)."""
    h = browser.host_of(url)
    return browser.site(h) if h else ""


def page_host(url: str | None) -> str:
    u = str(url or "").strip()
    return browser.host_of(u) if re.match(r"^https?://", u, re.I) else ""


def page_path(url: str | None) -> str:
    try:
        return urllib.parse.urlsplit(str(url or "").strip()).path or "/"
    except ValueError:
        return "/"


def sso_page(hosts: dict, host: str, path: str) -> bool:
    rx = (hosts or {}).get(host)
    return rx is not None and bool(re.match(rx, path or "/"))


def label_of(site: str) -> str:
    """The site's own name — ebay of ebay.co.uk, mystore of mystore.myshopify.com ('' for an IP address)."""
    if not site or re.fullmatch(r"[\d.:]+", site):
        return ""
    return site.split(".", 1)[0].lower()


def login_like(url: str | None, *, path_only: bool = False) -> bool:
    """Whether the address reads like a sign-in page (its host or a path segment: login, signin, auth, 2fa …)."""
    u = str(url or "").strip()
    if not u or not re.match(r"^https?://", u, re.I):
        return False
    try:
        import urllib.parse
        p = urllib.parse.urlsplit(u)
    except ValueError:
        return False
    where = p.path if path_only else f"{p.path}?{p.query}#{p.fragment}"
    return bool(_LOGIN_HOST.match(p.hostname or "")) or bool(_LOGIN_PATH.search(where))


def _tokens(s: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", (s or "").lower()) if t]


def match(row: dict, site: str) -> dict | None:
    if not site:
        return None
    if row.get("url") and site_of(row["url"]) == site:
        return {"how": "url", "label": WORDS["badge_url"].format(site=site)}
    label = label_of(site)
    if len(label) < LABEL_MIN:
        return None
    for n in [row.get("name") or "", *vault.aliases_of(row)]:
        toks = _tokens(n)
        if label in toks or (len(label) >= 4 and label in "".join(toks)):
            return {"how": "name", "label": WORDS["badge_name"].format(label=label)}
    return None



def exact_names(bid: str, site: str) -> list[dict]:
    """The logins this page is known to be for, newest reason first: [{name, why: handoff | request | typed}]."""
    out: list[dict] = []
    seen: set[str] = set()

    def add(name: Any, why: str) -> None:
        n = str(name or "").strip()
        if n and not n.startswith("__") and n not in seen:
            seen.add(n)
            out.append({"name": n, "why": why})

    for t in db.q("SELECT login_name FROM tasks WHERE business_id=? AND list='question' AND status='open' AND "
                  "category IN ('browser_handoff', 'browser_session') AND login_name!='' ORDER BY id DESC", (bid,)):
        add(t["login_name"], "handoff")
    tid = browser.control(bid).get("task")
    if tid:
        t = db.q1("SELECT vault_name FROM tasks WHERE id=? AND business_id=? AND list='question' AND status='open' "
                  "AND vault_name!=''", (tid, bid))
        if t:
            add(t["vault_name"], "request")
    with _lock:
        ty = dict(_typed.get(bid) or {})
    if ty and time.time() - ty["at"] <= TYPED_TTL_S and site and ty["site"] == site:
        add(ty["name"], "typed")
    return out


def _entry(row: dict, *, exact: str = "", badge: str = "") -> dict:
    shared = vault.is_shared(row)
    who = ("@" + str(row.get("shared_by") or "").lstrip("@")) if row.get("shared_by") else "another member"
    return {"name": row["name"], "kind": row["kind"], "username": row.get("username") or "",
            "url": row.get("url") or "", "has_secret": bool(row.get("secret")), "exact": exact,
            "badge": badge or {"handoff": WORDS["badge_exact"], "request": WORDS["badge_request"],
                               "typed": WORDS["badge_typed"]}.get(exact, ""),
            "shared": shared, "shared_note": WORDS["shared"].format(who=who) if shared else ""}


def _away(row: dict, *, exact: str = "", badge: str = "", site: str = "") -> dict:
    """An entry drawn by its name only, with where it is typed (`other_site`) — no username, no Copy, no Reveal."""
    return {"name": row["name"], "kind": row["kind"], "username": "", "url": "", "has_secret": False,
            "exact": exact, "badge": badge, "shared": False, "shared_note": "",
            "other_site": WORDS["other_site"].format(site=site)}


def _sso_hosts(row: dict, bid: str) -> dict | None:
    """A provider's sign-in entry (agent_api._sso_provider: its URL on an exact SSO host, or a recipe's sso step names it): that provider's exact sign-in hosts — None for any other entry."""
    from . import agent_api, signin
    prov = agent_api._sso_provider(row, bid)
    return signin.typed_at(prov, row.get("url")) if prov else None


def _card_entry(row: dict, bid: str, host: str, path: str = "/", *, exact: str = "", badge: str = "") -> dict:
    hosts = _sso_hosts(row, bid)
    if hosts is not None and not sso_page(hosts, host, path):
        return _away(row, exact=exact, badge=badge, site=next(iter(hosts), ""))
    return _entry(row, exact=exact, badge=badge)


def _step_on_page(s: dict, host: str, path: str = "/") -> bool:
    if not host:
        return False
    if s.get("type") == "sso":
        return sso_page(vault.SSO_HOSTS.get(s.get("provider") or "") or {}, host, path)
    return bool(s.get("site")) and browser.same_site(host, s["site"])


def _signin_entries(row: dict, bid: str, host: str, rows: list[dict], usable: dict, why: str,
                    path: str = "/") -> list[dict]:
    from . import signin
    out: list[dict] = []
    try:
        steps = signin.steps_for(row, bid, rows)["steps"]
    except ValueError:
        return out
    for s in steps:
        if s["type"] not in ("credentials", "sso", "totp") or s["state"] != "ok":
            continue
        ename = s.get("uses") or s["entry"]
        erow = usable.get(ename)
        if not erow or erow.get("kind") not in KINDS:
            continue
        badge = WORDS["badge_step"].format(n=s["n"], recipe=row["name"])
        if _step_on_page(s, host, path):
            out.append({**_card_entry(erow, bid, host, path, exact=why, badge=badge), "step": s["n"]})
        else:
            out.append({**_away(erow, exact=why, badge=badge, site=s.get("site") or ""), "step": s["n"]})
    return out


def _used_at(names: list[str]) -> dict[str, float]:
    """Each entry's last use that was not a Reveal (vault_audit; vault.get's last_used_at counts a Reveal too)."""
    if not names:
        return {}
    marks = ",".join("?" for _ in names)
    skip = ",".join("?" for _ in vault.REVEAL_ACTIONS)
    try:
        rows = db.q(f"SELECT name, MAX(ts) AS t FROM vault_audit WHERE name IN ({marks}) AND action NOT IN ({skip}) "
                    "GROUP BY name", [*names, *vault.REVEAL_ACTIONS])
    except Exception:
        return {}
    return {r["name"]: float(r["t"] or 0) for r in rows}


def view(bid: str, url: str = "") -> dict:
    host = page_host(url)
    path = page_path(url)
    site = browser.site(host) if host else ""
    rows = db.q("SELECT * FROM vault ORDER BY name")
    usable = {r["name"]: r for r in rows if not r["name"].startswith("__") and vault._in_scope(r, bid)}
    hidden = vault._shadowed(bid, rows)

    exact: list[dict] = []
    missing: list[dict] = []
    taken: set[str] = set()
    names = exact_names(bid, site)
    origin = f"{'http' if str(url).lower().startswith('http://') else 'https'}://{host}" if host else ""
    signin_first = ""
    for x in names:
        r = vault.resolve(x["name"], bid, rows)
        row = r.get("row")
        if r.get("via") != "ambiguous" and row and row["name"] in usable and row.get("kind") == "signin":
            if not exact and not missing and not signin_first:
                signin_first = row["name"]
            for e in _signin_entries(row, bid, host, rows, usable, x["why"], path):
                if e["name"] not in taken:
                    taken.add(e["name"])
                    exact.append(e)
            continue
        if r.get("via") != "ambiguous" and row and row["name"] in usable and row.get("kind") not in KINDS:
            missing.append({"name": x["name"], "text": WORDS["not_login"].format(
                name=x["name"], kind=vault.KIND_WORDS.get(row.get("kind"), "entry"))})
            continue
        if r.get("via") == "ambiguous" or not row or row["name"] not in usable or row.get("kind") not in KINDS:
            missing.append({"name": x["name"], "text": WORDS["missing"].format(name=x["name"]),
                            "link": {"label": WORDS["missing_add"], "tip": WORDS["missing_tip"].format(name=x["name"]),
                                     "url": vault.link(x["name"], "login", bid, url=origin)}})
            continue
        if row["name"] in taken:
            continue
        taken.add(row["name"])
        exact.append(_card_entry(row, bid, host, path, exact=x["why"]))

    guessed: list[dict] = []
    for name, row in usable.items():
        if name in taken or name in hidden or row.get("kind") not in KINDS:
            continue
        m = match(row, site)
        if m:
            sso = _sso_hosts(row, bid)
            if sso is not None and not sso_page(sso, host, path):
                continue
            guessed.append({**_entry(row, badge=m["label"]), "_rank": 0 if m["how"] == "url" else 1})
    used = _used_at([e["name"] for e in guessed])
    for e in guessed:
        e["_used"] = used.get(e["name"], 0.0)
    guessed.sort(key=lambda e: (e["_rank"], e["kind"] != "login", -(e["_used"] or 0), e["name"]))
    for e in guessed:
        e.pop("_rank", None)
        e.pop("_used", None)
    guessed = guessed[:max(SHOWN_MAX - len(exact), 0)]

    handoff = bool(db.q1("SELECT 1 FROM tasks WHERE business_id=? AND list='question' AND status='open' AND "
                         "category='browser_handoff'", (bid,)))
    driving = browser.control(bid).get("who") == "human"
    due = handoff or driving or login_like(url)
    first = (names[0]["why"] if names else "")
    if signin_first and exact:
        why = WORDS["why_signin"].format(name=signin_first)
    elif exact:
        why = WORDS[{"handoff": "why_handoff", "request": "why_request", "typed": "why_typed"}[exact[0]["exact"]]]
    elif guessed:
        why = WORDS["why_guess"].format(site=site)
    else:
        why = WORDS["why_guess_none"] if missing else ""
    try:
        rec = recording_view(bid, rows)
    except Exception as e:
        print(f"[browser_logins] recording section not shown: {type(e).__name__}: {vault.redact(str(e))[:200]}",
              flush=True)
        rec = None
    return {
        "site": site, "host": host, "label": label_of(site),
        "recording": rec,
        "exact": exact, "guessed": guessed, "missing": missing,
        "count": len(exact) + len(guessed),
        "auto": bool(rec) or bool(exact or missing) or (bool(guessed) and due),
        "due": due, "source": first,
        "key": (f"rec:{rec['id']}|" + (f"{site}|{','.join(e['name'] for e in exact)}|"
                                       f"{','.join(m['name'] for m in missing)}" if exact or missing else "")) if rec else
               f"{site}|{','.join(e['name'] for e in exact)}|{','.join(m['name'] for m in missing)}",
        "title": rec["title"] if rec else (WORDS["title"].format(site=site) if site else WORDS["title_none"]),
        "why": why,
        "more": WORDS["more"].format(site=site or "this page"),
        "empty": WORDS["empty"].format(site=site) if site and not exact and not guessed and not missing else "",
        "vault": {"label": WORDS["open_vault"], "tip": WORDS["open_vault_tip"], "url": "#/vault"},
        "words": {k: WORDS[k] for k in (
            "button", "button_tip", "drag_tip", "minimize", "minimize_tip", "expand_tip", "close", "close_tip",
            "how", "username", "password", "code", "no_username", "no_password", "reveal", "reveal_tip", "hide",
            "hide_tip", "copy", "copy_user_tip", "copy_pass_tip", "code_get", "code_tip", "code_copy_tip",
            "code_left", "code_expired", "copied")},
    }



class NameTaken(ValueError):
    """The name the member saves the steps under is another kind of entry — `offer`: a free name for them."""

    def __init__(self, text: str, offer: str):
        super().__init__(text)
        self.offer = offer


def _step_sentence(s: dict) -> str:
    """One recorded step in the summary's words (structure only: kinds, hosts, a provider, a code's length)."""
    from . import signin
    t = s.get("type")
    if t == "credentials":
        ident, pw = bool(s.get("identifier")), bool(s.get("password"))
        key = "rec_step_identifier" if ident and not pw else "rec_step_password" if pw and not ident \
            else "rec_step_credentials"
        return WORDS[key].format(host=s.get("site") or "")
    if t == "sso":
        p = str(s.get("provider") or "")
        return WORDS["rec_step_sso_session" if s.get("session") else "rec_step_sso"].format(
            provider=signin.PROVIDER_NAMES.get(p, p))
    if t == "code":
        try:
            n = int(s.get("digits") or 0)
        except (TypeError, ValueError):
            n = 0
        return WORDS["rec_step_code"].format(n=n) if n else WORDS["rec_step_code_any"]
    if t == "member_step":
        return WORDS["rec_step_member"].format(why=str(s.get("why") or ""))
    return ""


def rec_summary(steps: list[dict]) -> str:
    from . import signin_record
    parts = [p for p in (_step_sentence(s) for s in signin_record.summary_parts(steps)) if p]
    return WORDS["rec_summary"].format(steps=WORDS["rec_then"].join(parts)) if parts else ""


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _offer(site: str, rows: list[dict]) -> str:
    taken = {r["name"] for r in rows}
    base = f"{label_of(site) or re.sub(r'[^a-z0-9]+', '-', site.lower()).strip('-') or 'site'}-signin"
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def _rec_row(rid: Any) -> dict | None:
    try:
        return db.q1("SELECT * FROM signin_recordings WHERE id=?", (int(rid),))
    except (TypeError, ValueError, OverflowError):
        return None


def _scope_out(scope: str | None) -> Any:
    return "*" if vault.is_all(scope) else vault.scope_ids(scope)


def _code_first(steps: Any) -> bool:
    """Steps (a recording's — `code` — or a recipe's — signin._code_step) that start at a code and hold no credentials or sso step: the robot typed the login, then handed the code page over."""
    from . import signin
    lst = [s for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []
    return bool(lst) and (lst[0].get("type") == "code" or signin._code_step(lst[0])) and \
        not any(s.get("type") in ("credentials", "sso") for s in lst)


def _draft_prefix(d: dict | None) -> list[dict]:
    """The draft's steps before its first code step (signin._code_step) — how its sign-in starts before the code the member typed; [] for no draft or a draft with no code step."""
    from . import signin
    ds = [s for s in (d or {}).get("steps") or [] if isinstance(s, dict)]
    fc = next((i for i, s in enumerate(ds) if signin._code_step(s)), 0)
    return [dict(s) for s in ds[:fc]]


def _shown_prefix(d: dict | None) -> list[dict]:
    pre = _draft_prefix(d)
    return pre if any(s.get("type") in ("credentials", "sso") for s in pre) else []


def rec_lead(bid: str, rec: dict, d: dict | None, rows: list[dict], m: dict | None = None, *,
             update: bool = False) -> dict | None:
    from . import signin
    pre = _draft_prefix(d)
    cs = next((s for s in pre if s.get("type") == "credentials"), None)
    if cs is None and (update or any(s.get("type") == "sso" for s in pre)):
        return None
    site = str(rec.get("site") or "")
    st = browser.site(browser.host_of(site) or site) or site
    login = str(rec.get("login_name") or "")
    if m is None:
        url = (d or {}).get("url") or f"https://{site}/"
        m = signin.prefer_login(signin.probe_matches(bid, st, browser.host_of(url) or site, rows), login, bid, rows)
    creds = list(m.get("credentials") or [])
    entry = signin.lead_login(bid, st, creds, login, rows, guess=False, only=False)
    if not entry and cs and (update or (d or {}).get("replaces") or (d or {}).get("source") == "recording"):
        entry = str(cs.get("entry") or "")
    if not entry and len(creds) == 1:
        entry = creds[0]
    fields = dict((cs or {}).get("fields") or {}) or dict((signin.signin_page(bid, st) or {}).get("fields") or {})
    return {"entry": entry, "fields": fields}


def recording_view(bid: str, rows: list[dict] | None = None) -> dict | None:
    from . import signin, signin_record
    from . import vault_business as vb
    rec = signin.recording_open(bid)
    if not rec:
        return None
    rows = db.q("SELECT * FROM vault ORDER BY name") if rows is None else rows
    site = str(rec.get("site") or "")
    d = signin.draft(rec["draft_id"]) if rec.get("draft_id") else None
    url = (d or {}).get("url") or f"https://{site}/"
    rsite = signin.recipe_site(url) or site
    host = browser.host_of(url) or site
    bs = vb._businesses()
    live = vb._scope_bids("*", bs)
    nm = vb._names(bs)
    pool = [r for r in rows if not r["name"].startswith("__") and vault._in_scope(r, bid) and not signin._bot_only(r)
            and not (str(r.get("origin") or "").startswith(vault.GROUP_ORIGIN) and not r.get("secret"))]
    caches: dict[str, dict] = {b: {} for b in live}

    def ok_for(st: dict) -> list[str]:
        return [b for b in live if signin._state(st, b, rows, rsite, caches[b])[0] in signin.SCOPE_OK_STATES]

    def label(r: dict) -> str:
        return " · ".join(x for x in (r["name"], r.get("username") or "", browser.host_of(r.get("url")) or "") if x)

    def opts(kind: str, base: dict, *, site_first: bool = False, keep=None) -> list[dict]:
        rs = [r for r in pool if r.get("kind") == kind and (keep is None or keep(r))]
        mine = [r for r in rs if browser.same_site(browser.host_of(r.get("url")), rsite)] if site_first else rs
        rest = [r for r in rs if r not in mine]
        out = [{"name": r["name"], "label": label(r), "ok_for": ok_for({**base, "entry": r["name"]})} for r in mine]
        if mine and rest:
            out.append({"divider": True, "label": WORDS["rec_other_sites"]})
        out += [{"name": r["name"], "label": label(r), "ok_for": ok_for({**base, "entry": r["name"]})} for r in rest]
        return out

    def names(o: list[dict]) -> set[str]:
        return {x["name"] for x in o if x.get("name")}

    def sso_view(p: str, proposed: str, session: bool) -> dict:
        pn = signin.PROVIDER_NAMES.get(p, p)
        o = opts("login", {"type": "sso", "provider": p}, keep=lambda r, p=p: signin.sso_host_ok(p, r.get("url")))
        return {"accepts": "login", "kind": vault.KIND_WORDS["login"], "provider": p, "provider_label": pn,
                "options": o, "session": signin.words("sso_session", provider=pn),
                "entry": proposed if proposed in names(o) else "",
                "new": {"kind": "login", "url": signin.sso_url(p),
                        "name": proposed if proposed and proposed not in taken else ""},
                "missing": bool(not session and not o)}

    def lead_view(lead: dict) -> dict:
        o = opts("login", {"type": "credentials"}, site_first=True)
        ent = str(lead.get("entry") or "")
        return {"type": "credentials", "lead": True, "says": _cap(WORDS["rec_step_lead"].format(host=host)),
                "fields": dict(lead.get("fields") or {}), "accepts": "login", "kind": vault.KIND_WORDS["login"],
                "options": o, "entry": ent if ent in names(o) else "", "new": {"kind": "login", "url": url, "name": ""}}

    m = signin.prefer_login(signin.probe_matches(bid, site, host, rows),
                            str(rec.get("login_name") or (d or {}).get("replaces") or ""), bid, rows)
    taken = {r["name"] for r in rows}
    steps: list[dict] = []
    for n, st in enumerate(rec.get("steps") or [], 1):
        if not isinstance(st, dict):
            continue
        rs = (signin_record.recipe_steps([st], credentials=m["credentials"], sso=m["sso"], taken=taken) or [{}])[0]
        t = st.get("type")
        v: dict[str, Any] = {"n": n, "type": t, "says": _cap(_step_sentence(st)), "fields": rs.get("fields") or {}}
        if t == "credentials":
            o = opts("login", {"type": "credentials"}, site_first=True)
            v.update(accepts="login", kind=vault.KIND_WORDS["login"], options=o,
                     entry=rs.get("entry") if rs.get("entry") in names(o) else "",
                     new={"kind": "login", "url": url, "name": ""})
        elif t == "sso":
            v.update(sso_view(str(st.get("provider") or ""), str(rs.get("entry") or ""), bool(st.get("session"))))
        elif t == "code":
            mo = opts("mailbox", {"type": "email_code"})
            to = opts("totp", {"type": "totp"}, site_first=True)
            mb = str(rs.get("entry") or "")
            v.update(source="email" if st.get("source") == "email" else "",
                     digits=int(st["digits"]) if str(st.get("digits") or "").isdigit() else 0,
                     mailbox={"options": mo, "entry": mb if mb in names(mo) else "",
                              "new": {"kind": "mailbox", "url": "", "name": ""}},
                     totp={"options": to,
                           "entry": next((x["name"] for x in to if x.get("name") and x["name"] in m["totp"]), ""),
                           "new": {"kind": "totp", "url": url, "name": ""}},
                     from_ph=rsite, sms_why=signin.WORDS["member_sms"])
        elif t == "member_step":
            v.update(why=str(st.get("why") or ""))
        else:
            continue
        steps.append(v)
    name = str((d or {}).get("name") or (d or {}).get("replaces") or f"{label_of(site) or site}-signin")
    held = next((r for r in rows if r["name"] == name), None)
    update = bool(held and held.get("kind") == "signin")
    code_first = _code_first(rec.get("steps"))
    lead = rec_lead(bid, rec, d, rows, m, update=update) if code_first else None
    pre = _shown_prefix(d) if code_first and not update else []
    front: list[dict] = []
    if steps and pre:
        first_cred = True
        for p in pre:
            t = p.get("type")
            if t == "credentials":
                lv = lead_view((lead or {}) if first_cred else {"entry": p.get("entry"), "fields": p.get("fields")})
                first_cred = False
                front.append(lv)
            elif t == "sso":
                pv = str(p.get("provider") or "")
                front.append({"type": "sso", "lead": True, "fields": dict(p.get("fields") or {}),
                              "says": _cap(WORDS["rec_step_lead_sso"].format(
                                  provider=signin.PROVIDER_NAMES.get(pv, pv))),
                              **sso_view(pv, str(p.get("entry") or ""), False)})
            else:
                front.append({"type": "member_step", "lead": True, "fields": {}, "why": str(p.get("why") or ""),
                              "says": _cap(WORDS["rec_step_lead_member"].format(why=str(p.get("why") or "")))})
    elif steps and lead is not None:
        front = [lead_view(lead)]
    if front:
        steps[:0] = front
        for n, v in enumerate(steps, 1):
            v["n"] = n
    if not steps and not rec.get("unsupported"):
        return None
    taken_words = ""
    if held and held.get("kind") != "signin":
        offer = _offer(site, rows)
        taken_words, name = WORDS["rec_taken"].format(name=name, offer=offer), offer
    signins = [{"name": r["name"], "scope": _scope_out(r.get("scope")),
                "update": WORDS["rec_update"].format(name=r["name"], scope=vb.scope_label(r.get("scope"), bs, nm))}
               for r in rows if r.get("kind") == "signin" and signin.recipe_site(r.get("url")) == rsite
               and not signin._bot_only(r)]
    edit = ""
    if d and d.get("status") == "open":
        edit = vault.link(d.get("name") or d.get("replaces") or name, "signin", bid, d.get("task_id"),
                          replace=bool(d.get("replaces")), url=signin._origin(url)) + f"&draft={int(d['id'])}"
    return {"id": rec["id"], "site": site, "business": bid, "url": url,
            "title": WORDS["rec_title"].format(site=site), "summary": rec_summary(rec.get("steps") or []),
            "steps": steps, "unsupported": signin.WORDS["unsupported"] if rec.get("unsupported") else "",
            "name": name, "taken": taken_words, "signins": signins, "edit": edit,
            "businesses": [{"id": b, "label": nm.get(b, b)} for b in live],
            "words": {k: WORDS[k] for k in REC_KEYS}}


def recording_save(rid: Any, body: Any) -> dict:
    from . import signin
    from . import vault_business as vb
    rec = _rec_row(rid)
    if not rec:
        raise LookupError("no such recording")
    if rec["status"] != "open":
        raise ValueError(WORDS["rec_gone"])
    body = body if isinstance(body, dict) else {}
    bid, site = rec["business_id"], str(rec.get("site") or "")
    d = signin.draft(rec["draft_id"]) if rec.get("draft_id") else None
    rows = db.q("SELECT * FROM vault")
    name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip() if isinstance(body.get("name"), str) else ""
    name = name or str((d or {}).get("name") or (d or {}).get("replaces") or f"{label_of(site) or site}-signin")
    if not signin.NAME_RE.match(name):
        raise ValueError(WORDS["rec_bad_name"])
    held = next((r for r in rows if r["name"] == name), None)
    durl = (d or {}).get("url") or f"https://{site}/"
    if held and held.get("kind") != "signin":
        offer = _offer(site, rows)
        raise NameTaken(WORDS["rec_taken"].format(name=name, offer=offer), offer)
    scope_in = body.get("scope")
    if held:
        rsite = signin.recipe_site(held.get("url"))
        if rsite != (signin.recipe_site(durl) or site):
            raise ValueError(WORDS["rec_other_site"].format(name=name, rsite=rsite or "?", site=site))
        url, notes = held.get("url") or durl, held.get("notes") or ""
        scope = held.get("scope") if scope_in is None else scope_in
    else:
        url, notes = durl, ""
        scope = [bid] if scope_in is None else scope_in
    if scope in ("", [], ()):
        raise ValueError(vault.SCOPE_WORDS["none"])
    scope = vault.normalize_scope(scope)
    vb.check_new_ids(name, scope)
    steps = body.get("steps")
    lead_in = None
    shown: list[dict] = []
    while isinstance(steps, list) and steps and isinstance(steps[0], dict) and steps[0].get("lead"):
        shown.append({k: v for k, v in steps[0].items() if k != "lead"})
        steps = steps[1:]
    lead_in = next((s for s in shown if s.get("type") == "credentials"), None)
    if isinstance(steps, list):
        steps = [{k: v for k, v in s.items() if k != "lead"} if isinstance(s, dict) else s for s in steps]
    shown_pre: list[dict] | None = None
    if held and isinstance(steps, list) and steps and _code_first(steps) and \
            (len(shown) > 1 or any(s.get("type") != "credentials" for s in shown)):
        pre = _shown_prefix(d)
        if not pre or len(shown) != len(pre) or any(a.get("type") != b.get("type") for a, b in zip(shown, pre)):
            raise ValueError(WORDS["rec_steps_changed"])
        shown_pre = []
        for p, s_ in zip(pre, shown):
            if p.get("type") == "credentials" and not str(s_.get("entry") or ""):
                raise ValueError(WORDS["rec_lead_none"])
            shown_pre.append({**p, "entry": str(s_.get("entry") or "")} if p.get("type") in ("credentials", "sso")
                             else p)
    if held and isinstance(steps, list) and steps:
        saved = [dict(x) for x in (vault.spec_of(held).get("steps") or []) if isinstance(x, dict)]
        steps = signin.merge_update(saved, steps)
        if shown_pre is not None:
            first_code = next((i for i, s in enumerate(steps) if signin._code_step(s)), len(steps))
            head, used = steps[:first_code], set()
            front = []
            for s_ in shown_pre:
                j = next((j for j, o in enumerate(head) if j not in used and o.get("type") == s_.get("type") and
                          (s_.get("type") != "sso" or o.get("provider") == s_.get("provider"))), None)
                if j is not None:
                    used.add(j)
                front.append(signin._merged_step(head[j], s_) if j is not None else s_)
            steps = [*front, *steps[first_code:]]
        elif lead_in and str(lead_in.get("entry") or ""):
            first_code = next((i for i, s in enumerate(steps) if signin._code_step(s)), len(steps))
            i = next((i for i, s in enumerate(steps[:first_code]) if s.get("type") == "credentials"), None)
            if i is not None:
                steps[i] = {**steps[i], "entry": str(lead_in["entry"])}
    elif isinstance(steps, list) and steps:
        pre = _draft_prefix(d) if _code_first(steps) else []
        ci = next((i for i, s in enumerate(pre) if s.get("type") == "credentials"), None)
        if pre and pre == _shown_prefix(d) and len(shown) == len(pre) and \
                all(a.get("type") == b.get("type") for a, b in zip(shown, pre)):
            kept = []
            for p, s_ in zip(pre, shown):
                if p.get("type") == "credentials" and not str(s_.get("entry") or ""):
                    raise ValueError(WORDS["rec_lead_none"])
                kept.append({**p, "entry": str(s_.get("entry") or "")} if p.get("type") in ("credentials", "sso")
                            else p)
            steps = [*kept, *steps]
        elif ci is None and any(s.get("type") == "sso" for s in pre):
            steps = [*pre, *steps]
        elif lead_in is not None or _code_first(steps):
            if lead_in is None:
                lead = rec_lead(bid, rec, d, rows) or {"entry": "", "fields": {}}
                if not lead["entry"]:
                    raise ValueError(WORDS["rec_lead_none"])
                lead_in = {"type": "credentials", "entry": lead["entry"],
                           **({"fields": lead["fields"]} if lead["fields"] else {})}
            if ci is not None:
                pre[ci] = {**pre[ci], "entry": str(lead_in.get("entry") or "")}
                steps = [*pre, *steps]
            else:
                steps = [lead_in, *steps]
    why, clean = signin.clean_recipe(name, {"steps": steps if isinstance(steps, list) else None}, url, rows)
    if why:
        raise ValueError(why)
    vb.check_signin_scope(name, clean, scope, url)
    e = vault.put(name, kind="signin", url=url, notes=notes, scope=scope, spec=clean)
    now = db.now()
    db.x("UPDATE signin_recordings SET status='saved', updated_at=? WHERE id=? AND status='open'", (now, rec["id"]))
    if d and d.get("status") == "open" and (d.get("source") == "recording" or signin._holds(clean["steps"], d["steps"])):
        db.update("signin_drafts", "id", d["id"], {"status": "saved", "name": name, "updated_at": now})
        db.x("UPDATE signin_recordings SET status='saved', updated_at=? WHERE draft_id=? AND status='open'",
             (now, d["id"]))
        if d.get("task_id"):
            db.x("UPDATE tasks SET vault_name=?, updated_at=? WHERE id=? AND status='open' AND list='checklist'",
                 (name, time.time(), d["task_id"]))
    return {"entry": e, "name": name, "business_id": bid, "site": site, "updated": bool(held),
            "said": WORDS["rec_saved"].format(name=name, site=site)}


def recording_dismiss(rid: Any) -> dict:
    from . import events, signin
    rec = _rec_row(rid)
    if not rec:
        raise LookupError("no such recording")
    if rec["status"] != "open":
        return {"ok": True, "status": rec["status"], "said": WORDS["rec_gone"]}
    now = db.now()
    bid = rec["business_id"]
    db.x("UPDATE signin_recordings SET status='dismissed', updated_at=? WHERE id=? AND status='open'", (now, rec["id"]))
    d = signin.draft(rec["draft_id"]) if rec.get("draft_id") else None
    if d and d.get("status") == "open" and d.get("source") == "recording":
        db.update("signin_drafts", "id", d["id"], {"status": "dismissed", "updated_at": now})
        db.x("UPDATE signin_recordings SET status='dismissed', updated_at=? WHERE draft_id=? AND status='open'",
             (now, d["id"]))
        if d.get("task_id"):
            db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
                 "status='open' AND list='checklist'", (WORDS["rec_dismissed_item"], time.time(), d["task_id"]))
            try:
                events.state(bid, "checklist")
                events.state(bid, "tasks")
            except Exception:
                pass
    if d and d.get("status") == "open" and d.get("source") != "recording":
        return {"ok": True, "status": "dismissed", "said": WORDS["rec_dismissed_kept"].format(site=d.get("site") or
                                                                                              rec.get("site") or "")}
    return {"ok": True, "status": "dismissed", "said": WORDS["rec_dismissed"]}
