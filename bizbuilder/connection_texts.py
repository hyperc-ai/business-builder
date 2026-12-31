from __future__ import annotations

import functools
from typing import Callable

PAIRS: tuple[tuple[str, str], ...] = (
    ("""   `hcb vault list`. Missing one → ONE request per credential, never a second checklist item for it:
   `hcb vault request NAME --kind api_key|login --why "what it is for, where on the site to create it" --url
   SIGNUP` when you can work on meanwhile (the member's item opens Passwords & Keys with NAME filled in and closes
   itself when saved), or `hcb ask "…" --vault NAME --kind … --url SIGNUP` and then `hcb blocked --reason
   need_user` when nothing useful can go on without it (you are resumed when the member saves it). A stored one
   that is refused or expired → the same command with `--replace` (never retry it in a loop).
""", """   `hcb vault list`. Missing one → ONE request, never a second checklist item for it. A website's key for programs:
   `hcb connect request SITE --why "…"`: the app gets it and renews it, never the member by hand
   (`skills/connections.md`). A login: `hcb vault request NAME --kind login --why "what it is for" --url SITE` when
   you can work on meanwhile, or `hcb ask "…" --vault NAME --kind login --url SITE` and then `hcb blocked --reason
   need_user` when nothing useful can go on without it (you are resumed when it is saved). A stored one that is
   refused or expired → the same with `--replace`; kind `connection`: `hcb connect refused NAME --why "…"`.
"""),
    ("""read a key with `hcb vault
   get NAME --field secret` only inside the process that needs it.""", """a program reads its key with
   `hcb vault get NAME` before every use, for it changes."""),
    ("""hcb vault list | get NAME [--field username|secret|url|notes]
""", """hcb vault list | get NAME [--field username|secret|url|notes|headers] [--refused SHA16]
"""),
    ("""never vault get
hcb vault request NAME --kind api_key|login|note|totp|mailbox|phone --why "what for, where to create it" [--url SIGNUP] [--replace]
                                         ONE checklist item per credential: its button opens the app's Passwords & Keys page (the vault),
                                         where the member enters it (Username / login, Password / key / secret); it
                                         closes itself when saved. Already stored → nothing is added (--replace: it
                                         is refused or expired — asks for a new value)
""", """never vault get
  kind connection: the app renews its key, so read it before every use
hcb connect request SITE --why "what for" [--needs T] [--vault NAME] [--url U] | list | refused NAME --why T
  a website's key for programs: the app gets it and renews it (skills/connections.md)
hcb vault request NAME --kind login|api_key|note|totp|mailbox|phone --why "what for" [--url SITE] [--replace]
  ONE checklist item per credential: its button opens the app's Passwords & Keys page (the vault), where the
  member enters it; it closes itself when saved. Already stored → nothing is added (--replace: it is refused
  or expired — asks for a new value)
"""),
    ("""7. Every key or login the plan needs that `hcb vault list` does not show → ONE `hcb vault request NAME --kind
   api_key|login --why "what it is for, where on the site to create it" --url SIGNUP` each: that IS the member's
   checklist item (sign-up link + a button to the Passwords & Keys page) — add no other item for it. A login with
""", """7. Every website's key for programs that the plan needs and `hcb vault list` does not show → ONE `hcb connect request
   SITE --why "what it is for"` each: the app gets it and renews it (skills/connections.md). Every login → ONE `hcb
   vault request NAME --kind login --why "what it is for" --url SITE` each: that IS the member's checklist item (a
   button to the Passwords & Keys page) — add no other item for it. A login with
"""),
    ("""5. If a source needs credentials you do not have, mark it needs_credentials, `hcb vault request` them (rule 5:
   one request per credential, no other checklist item), and collect from the others meanwhile.""",
     """5. If a source needs credentials you do not have, mark it needs_credentials, ask once (rule 5: a key with `hcb connect
   request`, a login with `hcb vault request`, no other checklist item), and collect from the others meanwhile. A
   collector reads its key at every run and keeps it nowhere (skills/connections.md)."""),
    ("""access (public, API, an account — a login or key only through
   `hcb ask --vault`)""", """access (public, API, an account — a login only through
   `hcb ask --vault`, a key only through `hcb connect request`)"""),
    ("""Ask the member only for a concrete login, API key, account or
   identity detail the robots cannot complete themselves""", """Ask for a key for programs with `hcb connect request SITE --vault
   NAME --why "…"`: the app gets it. Ask the member only for a concrete login, account or identity detail the robots
   cannot complete themselves"""),
    ("""the robots cannot supply, not merely for terms or licensing;""", """the robots cannot supply, not merely for terms or licensing
   (a key with `hcb connect request SITE --vault NAME --why "…"`, a login with `hcb ask "…" --vault NAME --kind login`);"""),
    ("""`hcb vault request` asks for it, step code reads the Vault.""", """`hcb connect request` gets a website's
  key, `hcb vault request` asks for a login, step code reads the Vault at every run."""),
    ("""An expired credential is the member's: `hcb vault request NAME --kind … --why "…"`.""",
     """An expired credential: of kind `connection`, `hcb connect refused NAME --why "…"` (the app
   repairs it); any other is the member's: `hcb vault request NAME --kind … --why "…"`."""),
    ("""The Vault (passwords and keys) is the member's alone — when a key is needed, tell the member to add it on the Vault page.""",
     """The Vault (passwords and keys) is the member's alone. A website's key for programs: a robot of the business asks for it once \
(`hcb connect request SITE`), the member says yes on that task, and the app gets it. Any other secret the member adds on the Vault \
page: tell them."""),
    ("""Credentials go into the app's Passwords & Keys page (the vault): `hcb ask""", """A website's key for programs: `hcb connect \
request SITE --why "…"`, the app gets it (skills/connections.md). Other credentials go into the app's Passwords & Keys page (the \
vault): `hcb ask"""),
)

WORDS = {
    "no_entry": ("no vault entry {name!r} for this business (`hcb vault list`). A website's key for programs: `hcb connect request SITE "
                 "--vault {name} --why \"…\"`, the app gets it; a login: `hcb vault request {name} --kind login --why \"…\"` asks the "
                 "member to enter it on the Passwords & Keys page"),
}


def told(text: str) -> str:
    """A robot's text as it is now: the new way's words while the app gets the keys, else the text itself."""
    from . import connections
    if not connections.offered():
        return text
    for old, new in PAIRS:
        text = text.replace(old, new)
    return text


def tells(fn: Callable[..., str]) -> Callable[..., str]:
    @functools.wraps(fn)
    def wrapped(*args, **kw) -> str:
        return told(fn(*args, **kw))
    return wrapped


def no_entry(name: str) -> str:
    from . import connections
    return WORDS["no_entry"].format(name=name) if connections.offered() else ""


def asks(access: str, name: str) -> str:
    """The command that asks for what a venue of a business change takes: its key for programs, or its login."""
    from . import connections
    if access == "api_key" and connections.offered():
        return f"`hcb connect request SITE --vault {name} --why \"…\"`"
    return f"`hcb ask \"…\" --vault {name} --kind {access} --url <its sign-up page>`"
