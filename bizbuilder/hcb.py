"""`hcb` — the robot's command-line interface to HyperC Business Builder."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shlex
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request


def _home() -> pathlib.Path:
    return pathlib.Path(os.environ.get("HCB_HOME") or (
        "/workspace/.business-builder" if os.path.exists("/workspace/.business-builder") else
        os.path.expanduser("~/.hyperc-business")))


class Deferred(Exception):

    def __init__(self, detail: dict):
        super().__init__(str(detail.get("why") or "it waits for memory"))
        self.detail = detail


def _token() -> str:
    """HCB_AGENT_TOKEN — a scoped robot's own token (the service builder, a registration's robot: neither ever reads agent.token) — else the install's agent token from HCB_HOME/agent.token."""
    tok = (os.environ.get("HCB_AGENT_TOKEN") or "").strip()
    if os.environ.get("HCB_UGS_LOCAL") or os.environ.get("HCB_REGISTRATION"):
        return tok or os.environ.get("HCB_UGS_SCOPE", "").strip()
    return tok or (_home() / "agent.token").read_text().strip()


def call(cmd: str, body: dict | None = None) -> dict:
    url = os.environ.get("HCB_URL", "http://127.0.0.1:8800").rstrip("/") + f"/api/agent/{cmd}"
    tok = _token()
    req = urllib.request.Request(url, data=json.dumps(body or {}).encode(), method="POST", headers={
        "Content-Type": "application/json", "X-HCB-Token": tok,
        "X-HCB-Business": os.environ.get("HCB_BUSINESS", ""), "X-HCB-Run": os.environ.get("HCB_RUN", ""),
        "X-HCB-Script": os.environ.get("HCB_SCRIPT", "")})
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            return json.loads(r.read() or b"{}")
    except TimeoutError:
        step = str((body or {}).get("step") or "") if cmd == "process_test" else ""
        look = (f"look at `hcb process show --step {step}` in a few minutes (code.running, then code.test)" if step else
                "look at what it changed before you decide")
        print(f"hcb: no answer to {cmd} within 15 minutes. The app is still working on it: {look}. Do not start it "
              "again meanwhile (exit 75).", file=sys.stderr)
        sys.exit(EX_TEMPFAIL)
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            detail = json.loads(raw).get("detail")
        except ValueError:
            detail = raw
        if e.code == 503 and isinstance(detail, dict) and detail.get("deferred"):
            raise Deferred(detail) from None
        errs = detail.get("errors") if isinstance(detail, dict) else None
        temporary = e.code == 503 and isinstance(detail, dict) and bool(detail.get("temporary"))
        code = detail.get("code") if isinstance(detail, dict) else None
        print(json.dumps({"ok": False, "http": e.code, "errors": errs or [detail],
                          **({"temporary": True} if temporary else {}),
                          **({"retry_at": detail["retry_at"]} if isinstance(detail, dict) and detail.get("retry_at")
                             else {}),
                          **({"code": code} if isinstance(code, str) and code else {})}, indent=1), file=sys.stderr)
        if isinstance(code, str) and code in LINK_CODES:
            print(f"\nhcb: {code} — {LINK_CODES[code]}", file=sys.stderr)
        if temporary:
            print("\nhcb: temporary — nothing to fix in your command (exit 75): check where you are, run it again "
                  "later if it is still needed, never in a loop.", file=sys.stderr)
            sys.exit(EX_TEMPFAIL)
        if isinstance(detail, dict) and detail.get("unavailable"):
            print("\nhcb: no key for the moment (exit 4): nothing is wrong with your program. Try again in a minute, then "
                  "skip this round (skills/connections.md)." if detail.get("error") == "connection_unavailable" else
                  "\nhcb: unavailable — nothing to fix in your command (exit 4): use keywords, or run it again once "
                  "what is said above changes.", file=sys.stderr)
            sys.exit(4)
        if e.code == 423:
            print("\nNot an error in your command: do NOT retry it in a loop. Do other work, check later, or end "
                  "the run with `hcb blocked --reason need_user`.", file=sys.stderr)
            sys.exit(4)
        if errs and str(code) not in LINK_CODES:
            print("\nFix ALL of the above and run the command again.", file=sys.stderr)
        sys.exit(2)
    except urllib.error.URLError as e:
        print(f"hcb: cannot reach the app at {url}: {e}", file=sys.stderr)
        sys.exit(3)


P34_WAIT_S = 15 * 60
P34_RETRY_MIN_S, P34_RETRY_MAX_S = 10.0, 60.0
EX_TEMPFAIL = 75
LINK_CODES = {
    "member_offline": "the member's computer is off or not connected: try next round (a collector: skip this pass); "
                      "never a paid route or another network instead",
    "link_pending": "the member has not allowed this site on their computer yet: run it again after they answer there",
    "link_busy": "the member's computer serves as many businesses as it may: run it again in a few minutes",
    "link_paused": "the member paused Browser Link on their computer: try next round",
    "member_front": "a tab of the member's own is in front on their computer, and only they can let you past it: do what "
                    "needs no painted page (`open`, `text`, `elements`), never this command in a loop",
    "link_failed": "the member's computer said yes but did not finish opening the session: run it again once; if it "
                   "repeats, try next round",
    "link_denied": "the member refused this site on their computer: do not try it there again — ask them if it is "
                   "needed (`hcb ask --access SITE`)",
    "link_not_entitled": "the HyperC account's plan does not include Browser Link: running it again will not help — "
                         "tell the member, and work without their computer",
    "link_bad_note": "the member's computer refused this app's request (its clock, its pairing, or the business is "
                     "another Business Builder's there): running it again will not help — tell the member",
    "upload_ask": "the member was asked on their computer whether these files may go there: go on with other work, and run "
                  "it again after they answer there, never in a loop",
    "upload_off": "the member lets robots upload no files there: another file will not help — ask them if it is needed",
    "upload_old": "the member's Browser Link is too old for this: they update it, or add the file themselves",
}


def p34_wait(cmd: str, body: dict | None = None, what: str = "the P34 request") -> dict:
    try:
        limit = float(os.environ.get("HCB_P34_WAIT_S") or P34_WAIT_S)
    except ValueError:
        limit = float(P34_WAIT_S)
    t0 = time.time()
    while True:
        try:
            return call(cmd, body)
        except Deferred as d:
            det = d.detail
        busy = det.get("error") == "p34_busy"
        other = str(det.get("wait") or "") if det.get("cause") not in (None, "memory") else ""
        try:
            wait = float(det.get("retry_after_s") or 30)
        except (TypeError, ValueError):
            wait = 30.0
        wait = min(max(wait, P34_RETRY_MIN_S), P34_RETRY_MAX_S)
        try:
            until = float(det.get("until") or 0) or None
        except (TypeError, ValueError):
            until = None
        by_menu = until is not None and until < t0 + limit
        waited = int(time.time() - t0)
        if time.time() + wait > (until if by_menu else t0 + limit):
            print(json.dumps({"ok": False, "http": 503, "deferred": True, "error": det.get("error") or "memory_busy",
                              "errors": det.get("errors") or [det.get("why")]}, indent=1, ensure_ascii=False),
                  file=sys.stderr)
            print(f"\nhcb: {what} " + (f"{other}: still not sent" if other else "still waits "
                  + ("its turn at P34 (busy with other large requests)" if busy else "for memory on the shared host"))
                  + f" after {waited} s" + (" (its menu expires before the next try)" if by_menu else "")
                  + (" — a temporary wait, not a P34 outage and not your tables" if busy
                     else " — a temporary wait, not a P34 outage" if other
                     else " — a temporary memory wait, not a P34 outage")
                  + " (exit 75: try again later). "
                  + str(det.get("advice") or "Never block the business or call P34 unavailable over it."),
                  file=sys.stderr)
            sys.exit(EX_TEMPFAIL)
        print(f"hcb: {what} "
              + ("waits its turn at P34 (busy with other large requests; it took nothing)" if busy
                 else f"{other} (not a P34 outage; nothing was sent)" if other
                 else "waits for memory on the shared host (not a P34 outage; nothing was sent)")
              + f" — {det.get('why') or 'no room for its build yet'}; next try in {wait:.0f} s "
              f"(waited {waited} s so far)", file=sys.stderr, flush=True)
        time.sleep(wait)


BROWSER_WAIT_S = 20 * 60
BROWSER_SAY_S = 30


def browser_wait(body: dict, cmd: str = "browser", keep: tuple[str, ...] = ()) -> dict:
    try:
        limit = float(os.environ.get("HCB_BROWSER_WAIT_S") or BROWSER_WAIT_S)
    except ValueError:
        limit = float(BROWSER_WAIT_S)
    t0, said, last = time.time(), 0.0, None
    while True:
        try:
            return call(cmd, body)
        except Deferred as d:
            det = d.detail
        for k in keep:
            if det.get(k) is not None:
                body = {**body, k: det[k]}
        try:
            wait = min(max(float(det.get("retry_after_s") or 3), 1.0), 30.0)
        except (TypeError, ValueError):
            wait = 3.0
        if time.time() + wait > t0 + limit:
            print(json.dumps({"ok": False, "http": 503, "deferred": True, "error": det.get("error"),
                              "errors": det.get("errors")}, indent=1, ensure_ascii=False), file=sys.stderr)
            what = {"mail": "no mail", "text": "no text", "images": "no result of the pictures",
                    "verify": "no result of the test",
                    "run": "no result of the sign-in", "member": "no answer from the member", "browser": "no free browser",
                    "code": "no code from the member", "consent": "not ready"}.get(det.get("waiting"), "no cloud browser")
            print(f"\nhcb: still {what} after {int(time.time() - t0)} s — nothing to fix in your command "
                  "(exit 75): run it again later if it is still needed, never in a loop.", file=sys.stderr)
            sys.exit(EX_TEMPFAIL)
        pos = det.get("position")
        if pos != last or time.time() - said >= BROWSER_SAY_S:
            print(f"hcb: {(det.get('errors') or ['waiting for a cloud browser'])[0]} (waited {int(time.time() - t0)} s)",
                  file=sys.stderr, flush=True)
            said, last = time.time(), pos
        time.sleep(wait)


RIGHTS_YES = ("photos", "texts", "logos", "crop", "background", "translate", "ai_edit", "ai_training", "auto_download",
              "own_site", "ads")


def _rights_who(s) -> None:
    s.add_argument("--grantor", dest="grantor_name", help="the person who gives it")
    s.add_argument("--role", dest="grantor_role"); s.add_argument("--company", dest="grantor_org")
    s.add_argument("--contact", dest="grantor_contact", help="their e-mail address")
    s.add_argument("--asset-host", dest="asset_hosts", action="append", metavar="HOST",
                   help="another address that keeps the site's files (cdn.supplier.com)")
    s.add_argument("--partner", dest="partner_id", type=int, help="the partner of the execution process it is")


def _rights_fields(a) -> dict:
    """The fields of a permission that were given."""
    out = {k: getattr(a, k, None) for k in ("grantor_name", "grantor_role", "grantor_org", "grantor_contact", "asset_hosts",
                                            "partner_id", "basis", *RIGHTS_YES, "marketplaces", "ai_providers",
                                            "credit_line", "territory", "valid_from", "valid_until", "after_end",
                                            "scope_note")}
    out = {k: v for k, v in out.items() if v is not None}
    return {**out, **({"sites": a.site} if a.site else {}), **{f.replace("-", "_"): 0 for f in getattr(a, "no", [])}}


def _image_list(path: str) -> list[dict]:
    """`hcb image fetch --file`: an address a line, and its page after a space."""
    try:
        lines = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as e:
        print(f"hcb: {path} could not be read ({type(e).__name__})", file=sys.stderr)
        sys.exit(2)
    parts = [x.split() for x in lines if x.strip() and not x.lstrip().startswith("#")]
    return [{"url": p[0], **({"page": p[1]} if len(p) > 1 else {})} for p in parts]


def _image_orders(path: str) -> list[dict]:
    """`hcb image create --file`: one picture's order a line, as JSON."""
    out = []
    try:
        for n, x in enumerate(pathlib.Path(path).read_text(encoding="utf-8").splitlines(), 1):
            if x.strip():
                v = json.loads(x)
                if not isinstance(v, dict):
                    raise ValueError(f"line {n} is no JSON object")
                out.append(v)
    except (OSError, ValueError) as e:
        print(f"hcb: {path} could not be read ({e})", file=sys.stderr)
        sys.exit(2)
    return out


LISTINGS_A_CALL = 500


def _listing_set(a) -> dict:
    """`hcb listing set`: one listing by its flags, or all of a file, part by part — with one answer about all of them."""
    def text_of(path: str) -> str:
        try:
            return pathlib.Path(path).read_text(encoding="utf-8")
        except (OSError, ValueError) as e:
            print(f"hcb: {path} could not be read ({e})", file=sys.stderr)
            sys.exit(2)
    one = {k: v for k in ("venue", "unit", "title", "text_from", "translated", "own_text", "images", "aspects", "category",
                          "condition") if (v := getattr(a, k)) is not None}
    if a.text_file:
        one["text"] = text_of(a.text_file)
    if not a.file:
        return call("listing_set", {"key": a.key, **one})
    whose = {k: v for k, v in one.items() if k not in ("own_text", "text_from", "translated")}
    rows = [{**(whose if x.keys() & {"own_text", "text_from"} else one), **x} for x in _image_orders(a.file)]
    for x in rows:
        if x.get("text_file") and x.get("text") is None:
            x["text"] = text_of(str(x["text_file"]))
        x.pop("text_file", None)
    if len(rows) <= LISTINGS_A_CALL:
        return call("listing_set", {"rows": rows})
    out: dict = {"saved": 0, "failed": 0, "states": {}, "listings": [], "errors": []}
    for at in range(0, len(rows), LISTINGS_A_CALL):
        got = call("listing_set", {"rows": rows[at:at + LISTINGS_A_CALL], "at": at, "part": True})
        out["saved"] += got["saved"]; out["failed"] += got.get("failed") or 0
        for k, n in got["states"].items():
            out["states"][k] = out["states"].get(k, 0) + n
        out["listings"] += got["listings"]; out["errors"] += got.get("errors") or []
        out.update({"note": got["note"]} if got.get("note") else {})
    if not out["saved"]:
        print(json.dumps({"ok": False, "http": 422, "errors": out["errors"][:100]}, indent=1, ensure_ascii=False),
              file=sys.stderr)
        sys.exit(1)
    more = len(out["listings"]) - 50
    return {**out, "listings": out["listings"][:50], "errors": out["errors"][:100],
            **({"more": f"{more} more need work: hcb listing list --state refused"} if more > 0 else {})}


def _mail_flags(s, flag: str, what: str) -> None:
    s.add_argument(flag, metavar="NAME", help=what)
    s.add_argument("--from", dest="from_", metavar="SITE", default=None,
                   help=f"with {flag}: the site that sends the mail when it is not the page's own (only through a "
                        "sign-in step the member saved)")
    s.add_argument("--wait", type=float, default=None, metavar="S",
                   help=f"with {flag}: how long the app waits for the mail (default 120 s, at most 600)")
    if flag == "--mailcode":
        s.add_argument("--like", metavar="SHAPE", default=None,
                       help="with --mailcode, when the app found no code: what the page says the code looks like — A a letter, "
                            "9 a digit, X either (AAAA-9999, 999)")
    s.add_argument("--recipe", metavar="R", default=None,
                   help=f"with {flag}: the sign-in steps (`hcb login show`) whose e-mail step this is — its site, "
                        "sender and recipient")
    s.add_argument("--step", type=int, metavar="N", default=None,
                   help="with --recipe: the number of that e-mail step (the step's `do` line has it)")


def _detail_flags(s) -> None:
    """`--fact KEY` and `--answer N` (type, keys, select): the app enters it, the robot never sees it."""
    s.add_argument("--fact", metavar="KEY", default=None,
                   help="a registration's robot: the member's detail KEY, or `password` (`hcb register show` names them)")
    s.add_argument("--answer", metavar="N", type=int, default=None,
                   help="a registration's robot: the member's answer to question N")


class _AskPart(argparse.Action):

    def __call__(self, parser, ns, values, option_string=None):
        ns.parts = [*(getattr(ns, "parts", None) or []), (self.dest, values)]


def _questions(parts: list) -> list[dict]:
    out: list[dict] = []
    loose: list = []
    for what, v in parts or []:
        if what in ("question", "also"):
            out.append({"text": v, "options": [], "required": False})
            for w, x in loose:
                out[-1].update({w: x})
            loose = []
        elif not out:
            loose.append(("options", list(v)) if what == "option" else ("required", True))
        elif what == "option":
            out[-1]["options"] = [*out[-1]["options"], *v]
        else:
            out[-1]["required"] = True
    return out


def _register_parsers(rg) -> None:
    rg.add_parser("show", help="the registration: site, address, state, what you may name — the first command of a run")
    rg.add_parser("form", help="what the page's form asks for: every field, button and file field with its selector")
    s = rg.add_parser("needs", help="before anything is typed: may the details KEY … be entered here, and are they there?")
    s.add_argument("keys", nargs="*", metavar="KEY")
    s.add_argument("--doc", nargs="+", action="extend", default=[], metavar="KIND", help="a document the form asks for")
    s.add_argument("--phone", action="store_true", help="the site texts a code or calls")
    s.add_argument("--note", default="", metavar="TEXT", help="the site's own words about what it asks for")
    s.add_argument("--standard", action="store_true", help="the usual set of a sign-up at once")
    s = rg.add_parser("ask", help="the site's own question the member answers: its exact words")
    s.add_argument("question", action=_AskPart, metavar="QUESTION")
    s.add_argument("--also", action=_AskPart, metavar="QUESTION", help="one more question of the form")
    s.add_argument("--option", nargs="+", action=_AskPart, metavar="TEXT", help="the choices the site gives")
    s.add_argument("--required", nargs=0, action=_AskPart, help="the form is not sent without it")
    s = rg.add_parser("password", help="make the new account's password by the site's rule (you never see it)")
    s.add_argument("--max", type=int, default=None, metavar="N", help="the most characters the site takes")
    s.add_argument("--min", type=int, default=None, metavar="N", help="the fewest")
    s.add_argument("--no-symbols", dest="no_symbols", action="store_true", help="letters and digits only")
    for name, text in (("accept", "tick the box, or press the button, that agrees to the site's terms or privacy policy"),
                       ("submit", "press the button that sends the form, once")):
        s = rg.add_parser(name, help=text)
        s.add_argument("selector")
        s.add_argument("--looked", default=None, metavar="TEXT",
                       help="the form may have been sent before: what you saw when you looked for the account")
    s = rg.add_parser("exists", help="the site says an account is there already")
    s.add_argument("--evidence", required=True, metavar="TEXT", help="the site's words")
    s = rg.add_parser("code", help="a code the member reads: their card asks for it and the app types it into SELECTOR")
    s.add_argument("selector", nargs="?", default=None)
    s.add_argument("--by", required=True, choices=["text", "mail"])
    s = rg.add_parser("member", help="a step only the member can do: the page is handed to them")
    s.add_argument("--kind", required=True, choices=["captcha", "selfie", "contract", "payment", "approve", "other"])
    s.add_argument("--why", required=True, metavar="TEXT", help="one sentence the member reads")
    s = rg.add_parser("savekey", help="put the key the page shows at SELECTOR into the Vault (you never see it)")
    s.add_argument("selector")
    s.add_argument("--name", default="", help="the entry's name")
    m = rg.add_parser("mail", help="the registration's mailbox").add_subparsers(dest="what", required=True)
    m.add_parser("read", help="the letters of the site that belong to this registration")
    s = m.add_parser("send", help="a letter to the site; the app fills in the details and documents you name")
    s.add_argument("--to", required=True)
    s.add_argument("--subject", required=True)
    s.add_argument("--body", required=True)
    s.add_argument("--doc", nargs="+", action="extend", default=[], metavar="KIND")
    s.add_argument("--fact", nargs="+", action="extend", default=[], metavar="KEY")
    s = rg.add_parser("review", help="the site checks the application: the app comes back in N days")
    s.add_argument("--days", type=int, required=True, metavar="N")
    s.add_argument("--evidence", required=True, metavar="TEXT", help="the site's words")
    s = rg.add_parser("finish", help="the account is open: the app tests it and saves the login")
    s.add_argument("--evidence", required=True, metavar="TEXT", help="what shows it")
    s.add_argument("--username", default="", help="the user name when the site gave one")
    s.add_argument("--left", nargs="+", action="extend", default=[], metavar="TEXT", help="what the member still has to do there (never listings or ads: the "
                                                                                                "business's own robot does those)")
    s = rg.add_parser("fail", help="it cannot be done")
    s.add_argument("--why", required=True, metavar="TEXT", help="one sentence the member reads")
    s = rg.add_parser("request", help="any other robot: an account on SITE is needed; the member's Tasks get a card with "
                                      "“Let the agent do this for me”")
    s.add_argument("site")
    s.add_argument("--url", required=True, help="the sign-up page")
    s.add_argument("--why", required=True, metavar="TEXT", help="what it is for, and what the member said about it: the shop's name, "
                                                               "the currency, payouts, what can wait (the sign-up robot reads it)")
    s.add_argument("--vault", default="", metavar="NAME", help="the Vault entry that waits for this account")
    s.add_argument("--title", default="")


def _register_args(sc: str, a) -> dict:
    """The body's args of `hcb register SC`."""
    if sc == "ask":
        return {"questions": _questions(getattr(a, "parts", None))}
    names = {"needs": ("keys", "phone", "note", "standard"), "password": ("max", "min", "no_symbols"),
             "accept": ("selector", "looked"), "submit": ("selector", "looked"), "exists": ("evidence",),
             "code": ("by", "selector"), "member": ("kind", "why"), "savekey": ("selector", "name"),
             "mail": ("what", "to", "subject", "body"), "review": ("days", "evidence"),
             "finish": ("evidence", "username", "left"), "fail": ("why",),
             "request": ("site", "url", "why", "vault", "title")}.get(sc, ())
    out = {k: getattr(a, k) for k in names if getattr(a, k, None) is not None}
    if hasattr(a, "doc"):
        out["docs"] = a.doc
    if sc == "mail" and hasattr(a, "fact"):
        out["facts"] = a.fact
    return out


def _connections() -> bool:
    """Whether the app gets and renews websites' keys here: it says so in the environment of what it starts."""
    return os.environ.get("HCB_CONNECTIONS", "").strip().lower() == "on"


def _connect_parsers(cn) -> None:
    cn.add_parser("show", help="the site, what is known, what is done and the next step: the first command of a run")
    s = cn.add_parser("describe", help="say how the site gives access")
    s.add_argument("--file", metavar="F", help="the description, one JSON object")
    s.add_argument("--adapter", metavar="F", help="a small program for a site whose requests no description fits")
    s.add_argument("--discover", nargs="?", const="", metavar="URL", help="look whether the site publishes it")
    s = cn.add_parser("signin", help="sign in with the saved login: the saved steps run, or you hear which field takes what")
    s.add_argument("--refused", action="store_true", help="the site does not take the login: the member is asked for the right one")
    s.add_argument("--why", metavar="TEXT", help="with --refused: the site's words")
    cn.add_parser("form", help="what the page's form asks for, with selectors and the command that fills each field")
    s = cn.add_parser("accept", help="tick the box, or press the button, that agrees to the site's terms for programs")
    s.add_argument("selector")
    s = cn.add_parser("secret", help="save a value the page shows (you never see it)")
    s.add_argument("selector", nargs="?", default=None)
    s.add_argument("--as", dest="as_", required=True, metavar="WHAT", help="client_id | client_secret | key | a short name")
    s.add_argument("--value", type=int, metavar="N", help="the number in `[value N: …]`")
    s.add_argument("--download", metavar="SELECTOR", help="the button that gives it as a file")
    s = cn.add_parser("app", help="the site lets a program register its own app: no form is needed")
    s.add_argument("--self", dest="self_", action="store_true", required=True)
    s = cn.add_parser("approve", help="open the site's approval page; with SELECTOR press its yes")
    s.add_argument("selector", nargs="?", default=None)
    cn.add_parser("test", help="ask the site one small question with the new key")
    s = cn.add_parser("member", help="a step only the member can do: the page is handed to them")
    s.add_argument("--kind", required=True, choices=["captcha", "selfie", "contract", "payment", "approve", "other"])
    s.add_argument("--why", required=True, metavar="TEXT", help="one sentence the member reads")
    s = cn.add_parser("review", help="the site looks at the app first: the app comes back every day, for N days")
    s.add_argument("--days", type=int, required=True, metavar="N")
    s.add_argument("--evidence", required=True, metavar="TEXT", help="the site's words")
    s = cn.add_parser("finish", help="it works: the app proves it and gives the key to the programs that wait")
    s.add_argument("--evidence", required=True, metavar="TEXT", help="what shows it")
    s = cn.add_parser("fail", help="it cannot be done")
    s.add_argument("--why", required=True, metavar="TEXT", help="one sentence the member reads")
    s = cn.add_parser("request", help="any other robot: your program needs the access to SITE")
    s.add_argument("site")
    s.add_argument("--why", required=True, metavar="TEXT", help="what your program does there, one sentence the member reads")
    s.add_argument("--vault", default="", metavar="NAME", help="the Vault entry your program reads")
    s.add_argument("--needs", default="", metavar="TEXT", help="what the key must be able to do")
    s.add_argument("--url", default="", help="the page where the site's developers get their keys")
    cn.add_parser("list", help="the accesses your programs may read, and those an agent is getting")
    s = cn.add_parser("refused", help="the site refuses the key of NAME: the app gets a new one, or repairs the access")
    s.add_argument("name")
    s.add_argument("--why", default="", metavar="TEXT", help="the site's answer")


def _connect_args(sc: str, a) -> dict:
    """The body's args of `hcb connect SC`: what was given."""
    out = {k.rstrip("_"): v for k, v in vars(a).items() if k not in ("cmd", "sub") and v is not None and v is not False}
    for flag, key in (("file", "card"), ("adapter", "adapter")):
        if sc == "describe" and out.get(flag):
            try:
                out[key] = pathlib.Path(out.pop(flag)).read_text(encoding="utf-8")
            except (OSError, ValueError) as e:
                print(f"hcb: --{flag}: {e}", file=sys.stderr)
                sys.exit(2)
    return out


def _soft(cmd: str, body: dict | None = None) -> dict | None:
    """call() that never ends hcb: None when the app refused, could not be reached or dropped the connection (a command already running must still be waited for — and hcb must not die under it)."""
    try:
        return call(cmd, body)
    except (SystemExit, Exception):
        return None


def _seconds(v: str) -> float:
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*$", str(v).lower())
    if not m:
        raise ValueError(f"cannot read {v!r} as a duration; write e.g. 90s, 15m, 1h")
    return float(m.group(1)) * {"s": 1, "m": 60, "": 60, "h": 3600}[m.group(2)]


def _die_with_parent():
    """For the command's child process: it ends when hcb ends (Linux PR_SET_PDEATHSIG), whoever kills hcb."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        import ctypes
        prctl = ctypes.CDLL(None, use_errno=True).prctl
    except Exception:
        return None
    return lambda: prctl(1, signal.SIGTERM)


def _wait4(proc: subprocess.Popen) -> tuple[int, int]:
    """(exit code, its largest RSS in bytes) — the peak a command shorter than the watchdog's check had."""
    while True:
        try:
            pid, status, ru = os.wait4(proc.pid, 0)
        except ChildProcessError:
            return (proc.returncode if proc.returncode is not None else -1), 0
        if pid:
            proc.returncode = os.waitstatus_to_exitcode(status)
            return proc.returncode, ru.ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def _in_memory_tmp(d: str | None) -> bool:
    if not d:
        return True
    p = os.path.realpath(d)
    return any(p == r or p.startswith(r + "/") for r in ("/tmp", "/dev/shm"))


def _child_setup(oom_adj):
    die = _die_with_parent()
    data = str(int(oom_adj)).encode() if isinstance(oom_adj, int) and 0 <= oom_adj <= 1000 else None
    if die is None and data is None:
        return None

    def setup():
        if die is not None:
            die()
        if data is not None:
            try:
                fd = os.open(OOM_SELF, os.O_WRONLY)
                try:
                    os.write(fd, data)
                finally:
                    os.close(fd)
            except OSError:
                pass
    return setup


OOM_SELF = "/proc/self/oom_score_adj"


def ram_run(a: argparse.Namespace) -> int:
    cmd = list(a.command or [])
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("hcb ram run: give the command after --, e.g. hcb ram run --name build_tables -- python build.py",
              file=sys.stderr)
        return 2
    shell = len(cmd) == 1
    text = cmd[0] if shell else " ".join(shlex.quote(c) for c in cmd)
    try:
        max_wait = _seconds(a.max_wait)
    except ValueError as e:
        print(f"hcb ram run: --max-wait: {e}", file=sys.stderr)
        return 2
    retries = max(0, int(getattr(a, "retry", 0) or 0))
    body = {"name": a.name, "expect": a.expect, "max": a.max_size, "min": a.min_size, "note": a.note, "cmd": text,
            "parent": os.environ.get("HCB_RAM_LEASE") or None}
    attempt = 1
    while True:
        out = _ram_wait(a.name, body, max_wait)
        if isinstance(out, int):
            return out
        code, rel = _ram_once(a.name, out, cmd, text, shell, attempt)
        if rel is None or rel.get("outcome") != "yielded":
            return code
        if attempt > retries:
            print(f"hcb ram: {a.name} gave its memory back to the shared host and was not run again"
                  + (f" (--retry {retries} used up)" if retries else " — `--retry N` runs it again after the host's "
                     "wait; make it resumable (skills/ram.md)") + ".", file=sys.stderr)
            return 75
        wait = float(rel.get("retry_after") or 10)
        attempt += 1
        print(f"hcb ram: {a.name} gave its memory back to the shared host; try {attempt} of {retries + 1} in "
              f"{wait:.0f} s (HCB_RAM_ATTEMPT={attempt})", file=sys.stderr, flush=True)
        time.sleep(wait)


def _ram_wait(name: str, body: dict, max_wait: float) -> dict | int:
    t0, ticket = time.time(), None

    class Stopped(Exception):
        pass

    def stop_waiting(sig, _frame):
        raise Stopped(sig)
    before = {sig: signal.signal(sig, stop_waiting) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        while True:
            out = call("ram_acquire", {**body, "ticket": ticket})
            _tell(out)
            if out.get("granted"):
                return out
            if out.get("too_big"):
                print(f"hcb ram: {name} cannot run here — {out.get('why')}", file=sys.stderr)
                return 75
            if out.get("gave_up"):
                print(f"hcb ram: {out.get('why')}", file=sys.stderr)
                return 75
            ticket = out.get("ticket")
            wait = float(out.get("retry_after") or 15)
            if time.time() - t0 + wait > max_wait:
                _notices(_soft("ram_cancel", {"ticket": ticket}))
                print(f"hcb ram: gave up after {int(time.time() - t0)} s waiting for memory — {out.get('why')}. Try "
                      "again later, or make it need less (a lower --expect; --min to accept a smaller budget: "
                      "smaller chunks — a sample only for analysis, never the P34 tables).", file=sys.stderr)
                return 75
            print(f"hcb ram: {name} waits for memory (#{out.get('position')} in line) — {out.get('why')}; next try "
                  f"in {wait:.0f} s", file=sys.stderr, flush=True)
            time.sleep(wait)
    except Stopped as e:
        if ticket:
            _notices(_soft("ram_cancel", {"ticket": ticket}))
        return 128 + int(e.args[0])
    finally:
        for sig, h in before.items():
            signal.signal(sig, h)


def _ram_once(name: str, out: dict, cmd: list, text: str, shell: bool, attempt: int) -> tuple[int, dict | None]:
    """Run the command once on the memory given (`out`): its exit code and the app's reply to the release."""
    lease = out["lease"]
    print(f"hcb ram: {name} {out.get('said')}", file=sys.stderr, flush=True)
    env = dict(os.environ, HCB_RAM_LEASE=lease["id"], HCB_RAM_ATTEMPT=str(attempt),
               HCB_RAM_YIELD_GRACE_S=str(int(lease.get("yield_grace_s") or 5)))
    if lease.get("tmpdir") and _in_memory_tmp(env.get("TMPDIR")):
        env.update(TMPDIR=lease["tmpdir"], TMP=lease["tmpdir"], TEMP=lease["tmpdir"])
    if lease.get("grant_mb"):
        env["HCB_RAM_MB"] = str(lease["grant_mb"])
    if lease.get("cap_mb"):
        env["HCB_RAM_CAP_MB"] = str(lease["cap_mb"])
    try:
        args = text if shell else cmd
        if lease.get("cgroup_path"):
            from . import ram_cgroup
            args, shell = ram_cgroup.wrap(args, shell, lease["cgroup_path"]), False
        proc = subprocess.Popen(args, shell=shell, env=env, start_new_session=True,
                                preexec_fn=_child_setup(lease.get("oom_adj")))
    except OSError as e:
        print(f"hcb ram: cannot start the command: {e}", file=sys.stderr)
        _soft("ram_release", {"lease": lease["id"], "exit": 127})
        return 127, None

    def forward(sig, _frame):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
    before = {sig: signal.signal(sig, forward) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        att = _soft("ram_attach", {"lease": lease["id"], "pid": proc.pid, "wrapper_pid": os.getpid()})
        _notices(att)
        if att and att.get("stop"):
            print(f"hcb ram: the app stops it — {att['stop']}", file=sys.stderr)
            forward(signal.SIGTERM, None)
        code, maxrss = _wait4(proc)
    finally:
        for sig, h in before.items():
            signal.signal(sig, h)
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    rel = _soft("ram_release", {"lease": lease["id"], "exit": code, "maxrss": maxrss})
    if rel:
        print(f"hcb ram: {rel.get('said')}", file=sys.stderr)
        if rel.get("advice"):
            print(rel["advice"], file=sys.stderr)
        _tell(rel)
    return (code if code >= 0 else 128 - code), rel


def collector_run(a: argparse.Namespace, *, monitor=False) -> dict:
    """Run a collector or verify a monitor repair."""
    command = "monitor verify" if monitor else "collector run"
    try:
        t0, limit = time.time(), _seconds(a.max_wait)
    except ValueError as e:
        print(f"hcb {command}: --max-wait: {e}", file=sys.stderr)
        sys.exit(2)
    body = {"name": a.name}
    while True:
        out = call("monitor_verify" if monitor else "collector_run", body)
        if not out.get("waiting"):
            return out
        _notices(out)
        if out.get("asked_at"):
            body["asked_at"] = out["asked_at"]
        wait = float(out.get("retry_after") or 30)
        what = "that run to end" if out.get("running") else "memory"
        if time.time() - t0 + wait > limit:
            return {**{k: v for k, v in out.items() if not k.endswith("_notice") and k != "asked_at"},
                    "gave_up": f"waited {int(time.time() - t0)} s for {what}"}
        print(f"hcb: {command} {a.name} waits for {what} — {out.get('why')}; next try in {wait:.0f} s",
              file=sys.stderr, flush=True)
        time.sleep(wait)


def _read(file: str) -> str:
    """A file the robot named — `-` is stdin — its text, or one plain line and exit 2 (never a traceback)."""
    if file == "-":
        return sys.stdin.read()
    try:
        return pathlib.Path(file).read_text()
    except (OSError, UnicodeDecodeError) as e:
        print(f"hcb: cannot read {file}: {e}", file=sys.stderr)
        sys.exit(2)


def _text(value: str | None, file: str | None, what: str, *, required: bool = False, most: int = 0) -> str:
    if file is not None and value not in (None, ""):
        print(f"hcb: give the {what} inline or with its file option, not both", file=sys.stderr)
        sys.exit(2)
    if file is not None:
        value = _read(file).strip()
        if required and not value:
            print(f"hcb: the {what} file is empty ({'stdin' if file == '-' else file})", file=sys.stderr)
            sys.exit(2)
    elif required and not value:
        print(f"hcb: the {what} is required (inline, or its file option: a path, or - for stdin)", file=sys.stderr)
        sys.exit(2)
    value = value or ""
    if most and len(value) > most:
        print(f"hcb: the {what} has {len(value):,} characters, at most {most:,} — "
              + ("put the details in the longer text (--context-file / --body-file)" if most < 10_000 else
                 "point to a file in the business folder instead"), file=sys.stderr)
        sys.exit(2)
    return value


def _loads(text: str, where: str, hint: str = "") -> object:
    try:
        return json.loads(text)
    except ValueError as e:
        print(f"hcb: {where} is not valid JSON: {e}{hint and '. ' + hint}", file=sys.stderr)
        sys.exit(2)


def _json_arg(s: str | None, file: str | None, hint: str = "") -> object:
    if file:
        return _loads(_read(file), file, hint)
    if s:
        return _loads(s, "--json", hint)
    if not sys.stdin.isatty():
        data = sys.stdin.read()
        if data.strip():
            return _loads(data, "stdin", hint)
    print("give --file PATH or --json '…'", file=sys.stderr)
    sys.exit(2)


def _number_or_text(v: str) -> object:
    s = v.strip()
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    try:
        f = float(s)
    except ValueError:
        return s
    return f if f == f and f not in (float("inf"), float("-inf")) else s


def _pairs(items: list[str], flag: str) -> dict:
    out: dict[str, object] = {}
    bad = []
    for it in items or []:
        k, sep, v = str(it).partition("=")
        if not sep or not k.strip():
            bad.append(it)
            continue
        out[k.strip()] = _number_or_text(v)
    if bad:
        print(f"hcb: {flag} takes KEY=VALUE — got " + ", ".join(repr(x) for x in bad), file=sys.stderr)
        sys.exit(2)
    return out


def _instrument_body(a) -> dict:
    body: dict = {"route": a.route}
    for k in ("shortname", "paragraph", "why"):
        if getattr(a, k, None):
            body[k] = getattr(a, k)
    if getattr(a, "preset", None) is not None:
        body["preset"] = a.preset
    params, obs = _pairs(a.param, "--param"), _pairs(a.obs, "--obs")
    if params:
        body["params"] = params
    if obs:
        body["observations"] = obs
    pol = _exit_policy_arg(a)
    if pol is not None:
        body["exit_policy"] = pol
    li = _line_items_arg(getattr(a, "line_items", None), "--line-items")
    if li is not None:
        body["line_items"] = li
    return body


def _line_items_arg(text: object, src: str) -> object:
    if text is None:
        return None
    text = str(text)
    if text.startswith("@"):
        text = _read(text[1:] or "-")
    li = _loads(text, src)
    if not isinstance(li, dict):
        print(f"hcb: {src} takes a JSON object (the line items: version, grouping, bundling, venues, identifiable — "
              "`hcb instrument lines` shows the choices) or @FILE", file=sys.stderr)
        sys.exit(2)
    return li


def _exit_policy_arg(a) -> object:
    text, src = getattr(a, "exit_policy", None), "--exit-policy"
    path = getattr(a, "exit_policy_file", None)
    if path:
        src = "--exit-policy-file"
        text = _read(path)
    if text is None:
        return None
    pol = _loads(text, src)
    if not isinstance(pol, dict):
        print(f"hcb: {src} takes a JSON object (the exit policy: version, profile, reference, update, execution, "
              "settings)", file=sys.stderr)
        sys.exit(2)
    return pol


def instrument_call(a) -> dict:
    if a.sub == "show":
        return call("instrument_show")
    if a.sub == "exit":
        return call("instrument_exit")
    if a.sub == "lines":
        if not a.action:
            if a.doc is not None or a.why:
                print("hcb: `hcb instrument lines` takes no argument — `lines check JSON|@file` or `lines set "
                      "JSON|@file --why \"…\"`", file=sys.stderr)
                sys.exit(2)
            return call("instrument_lines")
        if a.doc is None:
            print(f"hcb: `hcb instrument lines {a.action}` takes the line items: a JSON object or @FILE (@-: stdin)",
                  file=sys.stderr)
            sys.exit(2)
        li = _line_items_arg(a.doc, f"instrument lines {a.action}")
        if a.action == "check":
            return call("instrument_lines_check", {"line_items": li})
        if not a.why:
            print("hcb: `hcb instrument lines set` takes --why \"…\" (the evidence for this grouping, 10–1,000 "
                  "chars)", file=sys.stderr)
            sys.exit(2)
        return call("instrument_lines_set", {"line_items": li, "why": a.why})
    if a.sub == "competition":
        if not a.action:
            return call("instrument_competition")
        if a.doc is None:
            print(f"hcb: `hcb instrument competition {a.action}` takes your part: a JSON object or @FILE (@-: stdin)",
                  file=sys.stderr)
            sys.exit(2)
        text = str(a.doc)
        doc = _loads(_read(text[1:] or "-") if text.startswith("@") else text, f"instrument competition {a.action}")
        if not isinstance(doc, dict):
            print("hcb: the competition section is a JSON object (`hcb instrument competition` shows the fields)",
                  file=sys.stderr)
            sys.exit(2)
        if a.action == "check":
            return call("instrument_competition_check", {"section": doc})
        if not a.why:
            print("hcb: `hcb instrument competition set` takes --why \"…\" (what you based it on, 10–1,000 chars)",
                  file=sys.stderr)
            sys.exit(2)
        return call("instrument_competition_set", {"section": doc, "why": a.why})
    if a.sub == "bounds":
        if not a.action:
            return call("instrument_bounds")
        if a.doc is None:
            print(f"hcb: `hcb instrument bounds {a.action}` takes the bounds: a JSON object or @FILE (@-: stdin) — "
                  "'{}' declares none", file=sys.stderr)
            sys.exit(2)
        text = str(a.doc)
        doc = _loads(_read(text[1:] or "-") if text.startswith("@") else text, f"instrument bounds {a.action}")
        if not isinstance(doc, dict):
            print("hcb: the outcome bounds are a JSON object (max_unit_proceeds, sell_fee_rate, sell_fee_per_unit, "
                  "outcome_tail — `hcb instrument bounds` shows them)", file=sys.stderr)
            sys.exit(2)
        if a.action == "check":
            return call("instrument_bounds_check", {"bounds": doc})
        if not a.why:
            print("hcb: `hcb instrument bounds set` takes --why \"…\" (why this business is an exception to the "
                  "bounds its instrument gives — 10–1,000 chars)", file=sys.stderr)
            sys.exit(2)
        return call("instrument_bounds_set", {"bounds": doc, "why": a.why})
    if a.sub == "regroup":
        if not a.why:
            print("hcb: `hcb instrument regroup none` takes --why \"…\" (what you compared and what it gave, 10–600 "
                  "chars)", file=sys.stderr)
            sys.exit(2)
        return call("instrument_regroup_none", {"why": a.why})
    if a.sub == "proposal":
        if not a.why:
            print("hcb: `hcb instrument proposal withdraw` takes --why \"…\" (what was wrong with the proposal, for "
                  "the member, 10–1,000 chars)", file=sys.stderr)
            sys.exit(2)
        return call("instrument_proposal_withdraw", {"why": a.why})
    if a.sub == "guide":
        out = call("instrument_guide")
        if isinstance(out, dict) and out.get("guide"):
            print(out["guide"])
            return {"ok": True, "authoring": out.get("authoring"), "glossary": out.get("glossary"),
                    "guide": "printed above"}
        return out
    if a.sub == "discrepancy":
        if a.action == "withdraw":
            if not a.why:
                print("hcb: `hcb instrument discrepancy withdraw` takes --why \"…\" (what you changed so that the "
                      "business does what the recorded instrument says, for the member, 10–1,000 chars)",
                      file=sys.stderr)
                sys.exit(2)
            return call("instrument_discrepancy_withdraw", {"why": a.why})
        if not a.about or not a.what:
            print("hcb: `hcb instrument discrepancy` takes --about route|terms and --what \"…\" (what the business "
                  "does that the instrument does not say)", file=sys.stderr)
            sys.exit(2)
        return call("instrument_discrepancy", {"about": a.about, "what": a.what})
    if a.sub == "routes":
        return call("instrument_routes", {k: v for k, v in (("base", a.base), ("family", a.family), ("buy", a.buy),
                                                            ("sell", a.sell), ("preset", a.preset),
                                                            ("presets", a.presets), ("page", a.page)) if v})
    if a.sub == "define":
        return call("instrument_define", {"term": " ".join(a.term)})
    if a.sub == "check":
        return call("instrument_check", _instrument_body(a))
    return call("instrument_set", {**_instrument_body(a), "why": a.why})


def exit_call(a) -> dict:
    """`hcb exit show | plan | test | discover | retro | gate | record | state | decisions | result | heartbeat` → the agent commands exit_* (execution.py)."""
    if a.sub == "show":
        return call("exit_show")
    if a.sub in ("plan", "retro"):
        return call(f"exit_{a.sub}", {"doc": _json_arg(a.json, a.file)})
    if a.sub in ("test", "gate"):
        return call(f"exit_{a.sub}")
    if a.sub == "discover":
        return call("exit_discover", {"table": a.table, "keywords": a.keywords, "field": a.field,
                                      "price_field": a.price_field, "method": a.method, "sample": a.sample,
                                      **{k: v for k, v in (("time_field", a.time_field), ("min_comps", a.min_comps),
                                                           ("min_score", a.min_score)) if v not in (None, "")}})
    if a.sub == "record":
        return call("exit_record", {"position": a.position, "price": a.price, "kind": a.kind, "status": a.status,
                                    "qty": a.qty, "note": a.note,
                                    **({"content_sha": a.content_sha} if a.content_sha else {})})
    if a.sub == "state":
        return call("exit_state", {"plan": a.plan} if a.plan else {})
    if a.sub == "decisions":
        return call("exit_decisions", {"plan": a.plan, "decisions": _json_arg(None, a.file)})
    if a.sub == "result":
        return call("exit_result", _json_arg(a.json, None))
    return call("exit_heartbeat", {"plan": a.plan})


def costs_call(a) -> dict:
    if a.sub == "show":
        return call("costs_show")
    if a.sub == "schema":
        return call("costs_schema")
    if a.sub == "set":
        return call("costs_set", {"doc": _json_arg(a.json, a.file), "why": a.why})
    if a.sub == "discrepancy":
        return call("costs_discrepancy", {"what": a.what})
    if a.sub == "rebuilt":
        return call("costs_rebuilt", {"note": a.note})
    return call("costs_checked", {"note": a.note})


def process_call(a) -> dict:
    sub, given = a.sub, lambda **kw: {k: v for k, v in kw.items() if v is not None}
    if sub == "show":
        return call("process_show", given(step=a.step))
    if sub == "schema":
        return call("process_schema")
    if sub in ("set", "reviewed", "variant"):
        return call(f"process_{sub}", given(doc=_json_arg(a.json, a.file), why=getattr(a, "why", None)))
    if sub == "channel":
        return call("process_channel", given(step=a.step, mode=a.mode, engine=a.engine, partner=a.partner,
                                             script=a.script, every=a.every, timeout=a.timeout, mem=a.mem, why=a.why,
                                             evidence=a.evidence, also_on=a.also_on,
                                             tried=_json_arg(a.tried, None) if a.tried else None))
    if sub == "design":
        return call("process_design", {"step": a.step, "text": _read(a.file)})
    if sub == "verdict":
        return call("process_verdict", given(step=a.step, code=a.code, why=a.why, clear=a.clear or None,
                                             for_good=a.for_good, also_on=a.also_on, tried=_json_arg(a.tried, None) if a.tried else None))
    if sub == "way":
        return call("process_way", given(step=a.step, how=a.how, evidence=a.evidence, why=a.why, clear=a.clear or None))
    if sub == "tried":
        return call("process_tried", given(step=a.step, how=a.how, evidence=a.evidence, needs=a.needs, waits=a.waits,
                                           task=a.task, again=a.again, ok=not a.failed))
    if sub == "done":
        return call("process_done", {"step": a.step, "why": a.why})
    if sub == "partner":
        body = given(op=a.op, id=a.id)
        if a.op == "add":
            body["doc"] = _json_arg(a.json, a.file)
        elif a.op == "facts":
            body.update(facts=_json_arg(a.json, a.file), **given(source=a.source))
        elif a.op == "reject":
            body.update(given(why=a.why))
        elif a.op == "confirm":
            body.update(given(evidence=a.evidence), ok=not a.failed)
        elif a.op == "brief":
            body["brief"] = _read(a.file or "-")
        return call("process_partner", body)
    if sub in ("rank", "test", "work"):
        return call(f"process_{sub}", {"step": a.step})
    if sub == "choose":
        return call("process_choose", given(step=a.step, partner=a.partner, why=a.why))
    if sub in ("report", "ask"):
        doc = _json_arg(a.json, a.file)
        return call(f"process_{sub}", {**(doc if isinstance(doc, dict) else {"doc": doc}), "step": a.step})
    if sub == "result":
        return call("process_result", given(step=a.step, ref=a.ref, status=a.status, why=a.why,
                                            result=_loads(a.json, "--json") if a.json else None))
    if sub == "adjust":
        return call("process_adjust", {**given(flow=a.flow, line=a.line, to=a.to, qty=a.qty, ref=a.ref, why=a.why),
                                       "from": a.frm})
    evidence = _loads(a.evidence, "--evidence") if getattr(a, "evidence", None) else None
    if sub == "entry":
        if a.dispute is not None:
            return call("process_entry", given(op="dispute", id=a.dispute, why=a.why))
        return call("process_entry", given(op="post", partner=a.partner, kind=a.kind, amount=a.amount, ref=a.ref,
                                           status=a.status, currency=a.currency, flow=a.flow, step=a.step, due=a.due,
                                           at=a.at, why=a.why, evidence=evidence))
    if sub == "statement":
        if a.looked is not None:
            return call("process_statement", given(op="looked", id=a.looked, found=a.found))
        return call("process_statement", {**given(op="post", partner=a.partner, ref=a.ref, stated=a.stated,
                                                  currency=a.currency, to=a.to, evidence=evidence),
                                          **({"from": a.frm} if a.frm else {})})
    if sub == "mail":
        body = given(op=a.op, id=a.id)
        if a.op == "draft":
            body.update(given(partner=a.partner, template=a.template, subject=a.subject, step=a.step, flow=a.flow,
                              reply_to=a.reply_to, fields=_loads(a.fields, "--fields") if a.fields else None,
                              body=_read(a.body_file) if a.body_file else None))
        elif a.op == "outcome":
            body.update(given(note=a.note))
        elif a.op == "template" and a.file:
            body["doc"] = _json_arg(None, a.file)
        return call("process_mail", body)
    if sub == "issue":
        return call("process_issue", given(op=a.op, id=a.id, title=a.title, body=a.body, key=a.key, step=a.step,
                                           partner=a.partner, flow=a.flow, why=a.why))
    return call("process_judged", {"code": a.code, "why": a.why})


def recon_call(a) -> dict:
    """`hcb recon schema | score` → the agent commands recon_* (recon.py): the strength and the item match of the reconstructed outcomes, written to data/label_scores.parquet."""
    if a.sub == "schema":
        return call("recon_schema")
    return call("recon_score", {"src": os.path.abspath(a.src), "out": os.path.abspath(a.out) if a.out else None,
                                "sample": bool(a.sample), **({"replace": True} if a.replace else {})})


def risk_call(a) -> dict:
    if a.sub in ("show", "schema"):
        return call(f"risk_{a.sub}")
    if a.sub in ("paths", "propose"):
        return call(f"risk_{a.sub}", {"doc": _json_arg(a.json, a.file)})
    if a.sub == "rebuilt":
        return call("risk_rebuilt", {"note": a.note})
    if a.action == "search":
        return call("risk_reference", {"action": "search", "query": a.query})
    return call("risk_reference", {"action": "check", "set_id": a.set_id, "version": a.version})



BOT_SUGAR: dict[str, dict[str | None, tuple[str, tuple[str, ...]]]] = {
    "say": {None: ("say", ("text",))},
    "status": {None: ("status", ())},
    "email": {"send": ("email_send", ())},
    "crm": {"add": ("crm_add", ()), "update": ("crm_update", ("id",)), "find": ("crm_find", ("q",)),
            "list": ("crm_list", ()), "log": ("crm_log", ("contact", "kind", "summary"))},
    "memory": {"remember": ("remember", ("text",)), "forget": ("forget", ("id",)), "recall": ("recall", ("q",))},
    "schedule": {"add": ("schedule", ()), "list": ("list_schedule", ()), "cancel": ("cancel_schedule", ("id",))},
    "subbot": {"create": ("create_bot", ("name",)), "message": ("message_bot", ("bot", "text")),
               "list": ("list_bots", ()), "archive": ("archive_bot", ("bot",))},
    "bb": {"overview": ("bb_overview", ()), "business": ("bb_business", ("id",)), "markets": ("bb_markets", ("q",)),
           "create": ("bb_create_business", ("market_id",)), "tell": ("bb_tell", ("business_id", "text")),
           "answer": ("bb_answer", ("question_id", "answer"))},
    "browser": {"open": ("browser_open", ("url",)), "read": ("browser_read", ()),
                "elements": ("browser_elements", ()), "click": ("browser_click", ("target",)),
                "type": ("browser_type", ("target", "text")), "key": ("browser_key", ("key",)),
                "back": ("browser_back", ()), "wait": ("browser_wait", ("text",)), "login": ("ask_login", ("url",)),
                "credentials": ("ask_credentials", ("url",)), "tabs": ("browser_tabs", ("action", "index")),
                "screenshot": ("computer", ())},
    "web": {"search": ("web_search", ("q",)), "read": ("web_read", ("url",))},
    "task": {"start": ("start_task", ("title", "brief")), "status": ("task_status", ("id",)),
             "finish": ("finish_task", ("status", "summary")), "cancel": ("cancel_task", ("id",))},
}
BOT_FLAGS = frozenset({"start", "pin", "submit", "deep"})
BOT_COMMANDS = {"inbox": "bot_inbox", "whoami": "whoami"}
BOT_USAGE = """usage: hcb bot TOOL [--json ARGS] [--KEY VALUE ...]     one of your tools (hcb bot whoami lists them)
       hcb bot inbox                                   messages that reached the chat while you work
       hcb bot whoami                                  your chat, your turn and your tools
short forms (positional words fill the first arguments; --KEY VALUE any argument):
  say TEXT · status
  email send --to A,B --subject S --body-file - [--cc C]
  crm add --name N --email E [--company C …] | update ID --status S | find Q | list [--status S] | log CONTACT KIND
  memory remember TEXT [--scope chat|global] | forget ID | recall Q
  schedule add --title T --prompt P --every 1d | list | cancel ID
  subbot create NAME --purpose P | message BOT TEXT | list | archive BOT
  bb overview | business ID | markets Q | create MARKET_ID --name N [--start] | tell BUSINESS_ID TEXT
     | answer QUESTION_ID ANSWER
  browser open URL | read | elements | click TARGET | type TARGET TEXT (or --vault NAME --field secret|username)
     | key KEY | back | wait TEXT [--seconds S] | login URL --why W | credentials URL --why W | tabs [select N]
     | screenshot
  web search Q [--n 5] | read URL
  task start TITLE BRIEF | status [ID] | finish STATUS SUMMARY [--follow-up-in S] | cancel ID"""


class BotUsage(ValueError):
    pass


def _bot_value(key: str, raw: str) -> object:
    if key.endswith("_file"):
        return key[:-5], _read(raw)
    return key, raw


def bot_request(argv: list[str]) -> tuple[str, dict]:
    """(agent command, body) of `hcb bot ARGV` — BotUsage with the words for anything it cannot read."""
    if not argv or argv[0] in ("-h", "--help", "help"):
        raise BotUsage(BOT_USAGE)
    head = argv[0]
    if head in BOT_COMMANDS:
        if len(argv) > 1:
            raise BotUsage(f"hcb bot {head} takes no arguments")
        return BOT_COMMANDS[head], {}
    group = BOT_SUGAR.get(head)
    rest = argv[1:]
    if group and rest and rest[0] in group:
        tool, names = group[rest[0]]
        rest = rest[1:]
    elif group and None in group:
        tool, names = group[None]
    elif group and (not rest or not rest[0].startswith("-")):
        raise BotUsage(f"hcb bot {head} " + "|".join(v for v in group if v) + " …  (hcb bot --help)")
    else:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", head):
            raise BotUsage(f"not a tool name: {head!r} (hcb bot --help)")
        tool, names = head, ()
    args: dict = {}
    words: list[str] = []
    i = 0
    while i < len(rest):
        w = rest[i]
        if w == "--":
            words += rest[i + 1:]
            break
        if w.startswith("--") and len(w) > 2:
            key, eq, val = w[2:].partition("=")
            key = key.replace("-", "_")
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key):
                raise BotUsage(f"not an argument name: {w}")
            if not eq:
                if key in BOT_FLAGS:
                    args[key] = True
                    i += 1
                    continue
                if i + 1 >= len(rest):
                    raise BotUsage(f"{w} needs a value")
                val = rest[i + 1]
                i += 1
            if key == "json":
                doc = _loads(_read(val[1:]) if val.startswith("@") else (_read("-") if val == "-" else val), "--json")
                if not isinstance(doc, dict):
                    raise BotUsage("--json is a JSON object of the tool's arguments")
                args.update(doc)
            elif key in BOT_FLAGS and eq:
                args[key] = val.strip().lower() in ("1", "true", "yes", "on")
            else:
                k, v = _bot_value(key, val)
                args[k] = v
            i += 1
            continue
        words.append(w)
        i += 1
    if words:
        if not names:
            raise BotUsage(f"{tool} takes no positional words — use --KEY VALUE or --json (got {words[0]!r})")
        for n, w in zip(names, words):
            args.setdefault(n, w)
        if len(words) > len(names):
            args[names[-1]] = " ".join([str(args.get(names[-1]) or ""), *words[len(names):]]).strip()
    if tool == "computer" and head == "browser":
        args = {"action": {"type": "screenshot"}}
    if tool == "browser_tabs" and "index" in args and "action" not in args:
        args["action"] = "select"
    return "bot_tool", {"tool": tool, "args": args}


def _bot_shot(img: dict) -> str:
    """A screenshot result's image saved where the robot can open it (its TMPDIR, else the folder): the path."""
    import base64
    d = pathlib.Path(os.environ.get("TMPDIR") or ".") / "hcb-shots"
    d.mkdir(parents=True, exist_ok=True)
    ext = "png" if "png" in str(img.get("mime") or "") else "jpg"
    p = d / f"shot-{int(time.time() * 1000)}.{ext}"
    p.write_bytes(base64.b64decode(str(img.get("data") or "")))
    return str(p)


def bot_main(argv: list[str]) -> int:
    """`hcb bot …`: one call, its answer on stdout, what the app adds (new messages waiting) on stderr."""
    try:
        cmd, body = bot_request(argv)
    except BotUsage as e:
        print(str(e), file=sys.stderr)
        return 2
    out = call(cmd, body)
    if cmd != "bot_tool":
        print(json.dumps(out, indent=1, default=str, ensure_ascii=False))
        _tell(out)
        return 0
    res = out.get("result") if isinstance(out, dict) else out
    res = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, default=str)
    doc = None
    if res.lstrip().startswith("{"):
        try:
            doc = json.loads(res)
        except ValueError:
            doc = None
    if isinstance(doc, dict):
        if isinstance(doc.get("image"), dict) and doc["image"].get("data"):
            img = doc.pop("image")
            doc["image_file"] = _bot_shot(img)
            doc["image_size"] = [img.get("width"), img.get("height")]
        print(json.dumps(doc, indent=1, ensure_ascii=False, default=str))
    else:
        print(res)
    if isinstance(out, dict) and isinstance(out.get("inbox_note"), str):
        print(f"\nInbox: {out['inbox_note']}", file=sys.stderr)
    failed = res.lstrip().lower().startswith(("error:", "refused:")) or (isinstance(doc, dict)
                                                                         and bool(doc.get("error")))
    return 1 if failed else 0


ALIASES = {"positions": "position", "portfolio": "trade"}


UGS_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")


def _ugs_test_args(args: list[str]) -> dict:
    """`hcb ugs test`'s positionals: [LOCAL] [METHOD] [PATH] — a first word that is a method means no LOCAL (the service builder's own service); GET /health when they are left out."""
    rest = list(args)
    local = rest.pop(0) if len(rest) == 3 or (rest and rest[0].upper() not in UGS_METHODS
                                             and not rest[0].startswith("/")) else ""
    method = rest.pop(0).upper() if rest and rest[0].upper() in UGS_METHODS and not rest[0].startswith("/") \
        else "GET"
    path = rest.pop(0) if rest else "/health"
    if rest or not path.startswith("/") or method not in UGS_METHODS:
        sys.exit("usage: hcb ugs test [LOCAL] [METHOD] [PATH] [--json BODY]")
    return {"local": local, "method": method, "path": path}


def _estimate_due(cursor: str | None, fetch_all: bool) -> dict:
    out = call("estimate_due", {"cursor": cursor} if cursor is not None else None)
    while fetch_all and out.get("more"):
        token = out.get("next_cursor")
        if not token:
            sys.exit("hcb: incomplete estimate list. Builder did not supply a continuation cursor.")
        page = call("estimate_due", {"cursor": token})
        out["items"].extend(page["items"])
        out.update(more=page["more"], next_cursor=page.get("next_cursor"))
    return out


def _site_numbers(s: argparse.ArgumentParser) -> None:
    """What a site takes, as the robot read it there (`hcb image check|prepare`): beside built-in numbers the stricter one counts."""
    s.add_argument("--side", type=int, metavar="PX", help="the longest side at most, as the site says")
    s.add_argument("--square", type=int, metavar="PX", help="a white square of this size")
    s.add_argument("--min", type=int, metavar="PX", help="the longest side at least")
    s.add_argument("--max-mb", dest="max_mb", type=float, metavar="MB", help="the largest file")


def main(argv: list[str] | None = None) -> None:
    raw = list(sys.argv[1:] if argv is None else argv)
    typed = os.environ.pop("HCB_TYPED", "")
    if typed:
        try:
            from . import typed_amounts
            raw = typed_amounts.put_back(raw, typed)
        except Exception:
            pass
    if raw[:1] == ["bot"]:
        sys.exit(bot_main(raw[1:]))
    p = argparse.ArgumentParser(prog="hcb", description="HyperC Business Builder — robot interface")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("bot", help="HyperC Bot's harness: hcb bot TOOL --json ARGS (hcb bot --help)")
    sub.add_parser("whoami")
    sub.add_parser("context")
    s = sub.add_parser("note"); s.add_argument("text")
    s = sub.add_parser("progress"); s.add_argument("pct", type=float); s.add_argument("message")
    s.add_argument("--step", choices=("access", "items", "availability"), default=None,
                   help="a cart robot only: what it does now — shown on the portfolio's card")
    s.add_argument("--done", type=int, default=None, help="a cart robot only: how many items this step has done")
    s.add_argument("--of", type=int, default=None, help="a cart robot only: …of how many (with --done)")

    st = sub.add_parser("status").add_subparsers(dest="sub", required=True)
    st.add_parser("schema")
    s = st.add_parser("data"); s.add_argument("--file"); s.add_argument("--json")

    pr = sub.add_parser("projection").add_subparsers(dest="sub", required=True)
    pr.add_parser("inputs")
    pr.add_parser("schema")
    s = pr.add_parser("report"); s.add_argument("--file"); s.add_argument("--json")

    lb = sub.add_parser("labels").add_subparsers(dest="sub", required=True)
    lb.add_parser("schema")
    s = lb.add_parser("report"); s.add_argument("--file"); s.add_argument("--json")
    s = lb.add_parser("deeper"); s.add_argument("--why", required=True,
                                                help="what is hard about these outcomes, what a deeper pass should do")

    au = sub.add_parser("audit").add_subparsers(dest="sub", required=True)
    au.add_parser("show")
    s = au.add_parser("watch")
    s.add_argument("--measure", required=True, help="a measure of the audit (hcb audit show lists them)")
    s.add_argument("--scope", "--method", dest="scope", help="the method id or outcome class the measure is of")
    s.add_argument("--when", required=True, help="the condition: 500 or >=500, <=0.2, x2 (twice now), +500 (more)")
    s.add_argument("--do", required=True, choices=["review", "revision", "notice"])
    s.add_argument("--why", required=True, help="what should be looked at then")
    s.add_argument("--backstop", type=int, default=None, help="whole days after which it runs anyway (0: none; 30)")
    s = au.add_parser("unwatch"); s.add_argument("id", type=int)

    iv = sub.add_parser("investigate").add_subparsers(dest="sub", required=True)
    iv.add_parser("schema")
    s = iv.add_parser("report"); s.add_argument("--file"); s.add_argument("--json")

    ii = sub.add_parser("item-investigation").add_subparsers(dest="sub", required=True)
    ii.add_parser("context")
    s = ii.add_parser("report"); s.add_argument("--file"); s.add_argument("--json")

    ap = sub.add_parser("applicability").add_subparsers(dest="sub", required=True)
    ap.add_parser("schema")
    s = ap.add_parser("report"); s.add_argument("--check", required=True, choices=["design", "pipeline"],
                                                help="design: end of Discover (before data collection); pipeline: "
                                                     "First menu after `hcb p34 validate` passed (before the first fit)")
    s.add_argument("--file"); s.add_argument("--json")

    sm = sub.add_parser("scheme").add_subparsers(dest="sub", required=True)
    sm.add_parser("schema")
    s = sm.add_parser("report"); s.add_argument("--file"); s.add_argument("--json")
    s.add_argument("--why", default="", help="what changed, in a few words")

    im = sub.add_parser("instrument").add_subparsers(dest="sub", required=True)
    im.add_parser("show")
    im.add_parser("guide")
    s = im.add_parser("discrepancy")
    s.add_argument("action", nargs="?", choices=["withdraw"],
                   help="withdraw: your own work made the business do what the recorded instrument says again — the "
                        "open question closes and the member reads your --why (never when the record is what is wrong)")
    s.add_argument("--about", choices=["route", "terms"],
                   help="route: the opening, operations, payer, exit, close rule or cash return differ; terms: the "
                        "route fits, a deployment term differs or is missing")
    s.add_argument("--what",
                   help="what the business does that the instrument does not say, with the file or number that shows it")
    s.add_argument("--why", default=None, help="withdraw: what you changed, for the member (10–1,000 chars)")
    s = im.add_parser("routes")
    s.add_argument("--base", choices=["long.asset", "long.attempt", "long.account", "short.cover"],
                   help="the opening base: the families built on it")
    s.add_argument("--family", default="", help="one policy family F by its id: its routes (B × S its filters allow)")
    s.add_argument("--buy", default="", help="words of the buy arrangement's id (role-price-scope), e.g. dealer")
    s.add_argument("--sell", default="", help="words of the sell arrangement's id (role-price-scope), e.g. auction")
    s.add_argument("--presets", action="store_true", help="the named presets (base/variant) and their routes")
    s.add_argument("--preset", default="", help="named presets whose key holds these words")
    s.add_argument("--page", type=int, default=0, help="a family's routes come in pages of 60 (0 first)")
    s = im.add_parser("define")
    s.add_argument("term", nargs="+", help="a glossary term: an id, a filter, an operation, a value (e.g. at_h)")
    im.add_parser("exit")
    cs = sub.add_parser("costs").add_subparsers(dest="sub", required=True)
    cs.add_parser("show")
    cs.add_parser("schema")
    s = cs.add_parser("set")
    s.add_argument("--file", help="a JSON file {\"rows\": [{\"component\", \"value\", \"kind\", \"id\"?}]}")
    s.add_argument("--json", help="the same JSON inline")
    s.add_argument("--why", default="", help="what you based it on, in a few words")
    s = cs.add_parser("discrepancy")
    s.add_argument("--what", required=True,
                   help="the component, what the business actually pays and the file or number that shows it")
    s = cs.add_parser("checked")
    s.add_argument("--note", required=True, help="what you compared it with")
    s = cs.add_parser("rebuilt")
    s.add_argument("--note", required=True, help="what you recomputed (after `hcb labels report`)")
    rc = sub.add_parser("recon").add_subparsers(dest="sub", required=True)
    rc.add_parser("schema")
    s = rc.add_parser("score")
    s.add_argument("--in", dest="src", required=True,
                   help="your evidence file (.parquet, .csv, .jsonl): menu, key, qty, family and the family's fields")
    s.add_argument("--out", default=None,
                   help="data/label_scores.parquet (the default) or research/samples/NAME.parquet")
    s.add_argument("--sample", action="store_true", help="score and report, write nothing")
    s.add_argument("--replace", action="store_true",
                   help="write the table although outcomes the history still holds lose the score rows they have now")
    rk = sub.add_parser("risk").add_subparsers(dest="sub", required=True)
    rk.add_parser("show")
    rk.add_parser("schema")
    s = rk.add_parser("paths")
    s.add_argument("--file", help="a JSON file: the outcome paths document (`hcb risk schema`)")
    s.add_argument("--json", help="the same JSON inline")
    s = rk.add_parser("propose")
    s.add_argument("--file", help="a JSON file: the proposal (`hcb risk schema`)")
    s.add_argument("--json", help="the same JSON inline")
    s = rk.add_parser("rebuilt")
    s.add_argument("--note", required=True, help="what you recomputed (after `hcb labels report`)")
    rr = rk.add_parser("reference").add_subparsers(dest="action", required=True)
    s = rr.add_parser("search"); s.add_argument("--query", default="", help="words of the venue or the items")
    s = rr.add_parser("check")
    s.add_argument("--set", dest="set_id", required=True, help="a set's id from `hcb risk reference search`")
    s.add_argument("--version", type=int, default=None)

    def _config(s, *, required: bool) -> None:
        s.add_argument("--route", required=True, help="F.B.S by literal ids (or the instrument_shortname)")
        s.add_argument("--shortname", required=required, default=None,
                       help="the instrument_shortname you computed: family-buyrole-sellrole-n (the app checks it)")
        s.add_argument("--param", action="append", default=[], metavar="TERM=NUMBER",
                       help="a deployment term the route's family takes (quantity_increment, H_days, …; never q — P34 "
                            "decides the quantity at every menu); repeat")
        s.add_argument("--obs", action="append", default=[], metavar="FIELD=VALUE",
                       help="a market observation (lot_size, divisibility, sell_liquidity, order_book, "
                            "market_liquidity, market_impact, impact_pattern, impact_actor); repeat")
        s.add_argument("--preset", default=None,
                       help="a named preset (base/variant) on its own route: alone, it records the preset's exact "
                            "terms (`routes --presets` lists them); any other term drops it, and so does ''")
        s.add_argument("--paragraph", required=required, default=None,
                       help="the instrument in ONE paragraph in execution order (the guide's output)")
        s.add_argument("--why", required=required, default=None,
                       help="the evidence from the market brief for F, B and S (10–1,000 chars)"
                            + ("" if required else " — checked as `set` checks it"))
        x = s.add_mutually_exclusive_group()
        x.add_argument("--exit-policy", default=None, metavar="JSON",
                       help="how the sale is priced and executed (catalogue 2.1): {\"version\": 1, \"profile\": …, "
                            "\"reference\": …, \"update\": …, \"execution\": …, \"settings\": {…}} — "
                            "`hcb instrument exit` lists the profiles, choices and settings; what the evidence does not "
                            "give stays out (a draft policy); `set` on the recorded route takes only the settings you "
                            "bind (the recorded policy keeps the rest)")
        x.add_argument("--exit-policy-file", default=None, metavar="PATH",
                       help="the same exit policy as a JSON file (- reads stdin)")
        s.add_argument("--line-items", default=None, metavar="JSON|@FILE",
                       help="the line items: how units are grouped into lines and how bundling is handled — "
                            "{\"version\": 1, \"grouping\": {…}, \"bundling\": {…}, \"venues\": […], "
                            "\"identifiable\": …} inline or @FILE (@-: stdin); `hcb instrument lines` lists the "
                            "choices; left out, the recorded section stays")

    s = im.add_parser("lines")
    s.add_argument("action", nargs="?", choices=["set", "check"], default=None,
                   help="check: validate a section (its formula and rule id, nothing recorded); set: record the "
                        "section alone on the current instrument; none: the choices")
    s.add_argument("doc", nargs="?", default=None, metavar="JSON|@FILE",
                   help="the line items as a JSON object, or @FILE (@-: stdin)")
    s.add_argument("--why", default=None, help="set: the evidence for this grouping (10–1,000 chars)")
    s = im.add_parser("competition")
    s.add_argument("action", nargs="?", choices=["set", "check"], default=None,
                   help="check: validate your part (nothing recorded); set: record it; none: the section in force")
    s.add_argument("doc", nargs="?", default=None, metavar="JSON|@FILE",
                   help="your part as a JSON object (competitor_rule, allocation, allocation_source, period, table, "
                        "assessment, params, repricer, recommendation), or @FILE (@-: stdin)")
    s.add_argument("--why", default=None, help="set: what you based it on (10–1,000 chars)")
    s = im.add_parser("bounds")
    s.add_argument("action", nargs="?", choices=["set", "check"], default=None,
                   help="check: validate them and show the ceiling (nothing recorded); set: override the "
                        "instrument's for an exception; none: the bounds in force and P34's last findings")
    s.add_argument("doc", nargs="?", default=None, metavar="JSON|@FILE",
                   help="{\"max_unit_proceeds\": \"unit_price\" | a number, \"sell_fee_rate\": 0.02, "
                        "\"sell_fee_per_unit\": 0.02, \"outcome_tail\": \"bounded\" | \"heavy\"} (any of them; {} "
                        "declares none), or @FILE (@-: stdin)")
    s.add_argument("--why", default=None, help="set: why this business is an exception to its instrument's bounds "
                                               "(10–1,000 chars)")
    s = im.add_parser("regroup")
    s.add_argument("action", choices=["none"],
                   help="none: no grouping gives more than one unit per line — the rebuild ends, nothing is rebuilt")
    s.add_argument("--why", default=None, help="what you compared and what it gave (10–600 chars)")
    s = im.add_parser("proposal")
    s.add_argument("action", choices=["withdraw"],
                   help="withdraw: take back the robots' proposal (recorded by mistake, or shown wrong since) — its "
                        "question closes and the member reads your why; one they already answered stays theirs")
    s.add_argument("--why", default=None, help="what was wrong with it, for the member (10–1,000 chars)")
    s = im.add_parser("check")
    _config(s, required=False)
    s = im.add_parser("set")
    _config(s, required=True)

    ex = sub.add_parser("exit").add_subparsers(dest="sub", required=True)
    ex.add_parser("show")
    s = ex.add_parser("plan"); s.add_argument("--file", help="exit/plan.json"); s.add_argument("--json")
    ex.add_parser("test")
    s = ex.add_parser("discover")
    s.add_argument("--table", required=True, help="a CSV, JSONL or Parquet table of the collected data")
    s.add_argument("--keywords", default="{title}",
                   help="the words a match must hold: {title} = the item's own title words; -word excludes it")
    s.add_argument("--field", default="", help="the column the keywords are matched in (default: title / name)")
    s.add_argument("--price-field", dest="price_field", default="", help="the price column (default: price)")
    s.add_argument("--method", choices=["keywords", "embeddings"], default="keywords")
    s.add_argument("--sample", type=int, default=20, help="how many items to try (at most 50)")
    s.add_argument("--time-field", dest="time_field", default="",
                   help="the column with each sale's time (default: the plan's time_field, else ts / sold_at / …)")
    s.add_argument("--min-comps", dest="min_comps", type=int, default=None,
                   help="more comparables per item than the policy's min_comps (never fewer)")
    s.add_argument("--min-score", dest="min_score", type=float, default=None,
                   help="the least keyword share (keywords) or cosine (embeddings) a match needs")
    s = ex.add_parser("retro"); s.add_argument("--file", help="exit/retro.json"); s.add_argument("--json")
    ex.add_parser("gate")
    s = ex.add_parser("record")
    s.add_argument("--position", required=True); s.add_argument("--price", type=float, default=None)
    s.add_argument("--kind", required=True, help="list|reprice|order|accept|fill|cancel|hold|closeout|reference|…")
    s.add_argument("--status", default=None, help="confirmed (default) | planned | sent | failed | …")
    s.add_argument("--qty", type=float, default=None); s.add_argument("--note", default="")
    s.add_argument("--content-sha", dest="content_sha", default=None,
                   help="the listing content you put on it (positions[].content.sha of the state): with --kind list, or revise")
    s = ex.add_parser("state"); s.add_argument("--plan", type=int, default=None)
    s = ex.add_parser("decisions"); s.add_argument("--file", required=True); s.add_argument("--plan", type=int)
    s = ex.add_parser("result"); s.add_argument("--json", required=True)
    s = ex.add_parser("heartbeat"); s.add_argument("--plan", type=int, required=True)
    s = sub.add_parser("embed")
    s.add_argument("--in", dest="src", required=True, help="texts: one per line, or JSON lines {id, text}")
    s.add_argument("--out", required=True, help="JSON lines {i, id, vector}")
    s.add_argument("--model", default=None); s.add_argument("--dimensions", type=int, default=None)
    s.add_argument("--input-type", dest="input_type", choices=["search_query", "search_document"], default=None)

    pc = sub.add_parser("process").add_subparsers(dest="sub", required=True)
    s = pc.add_parser("show"); s.add_argument("--step")
    pc.add_parser("schema")
    s = pc.add_parser("set"); s.add_argument("--file"); s.add_argument("--json"); s.add_argument("--why", default="")
    s = pc.add_parser("channel"); s.add_argument("step")
    s.add_argument("--mode", required=True, choices=["app", "api", "code", "mail", "agent", "member"])
    s.add_argument("--engine", choices=["placing", "exit", "write_off"], help="the part of the app (--mode app)")
    s.add_argument("--partner", type=int, help="the partner that carries it out")
    s.add_argument("--script", action="store_true", default=None, help="register process/steps/<step>.py")
    s.add_argument("--every", help="how often the script runs, e.g. 2h"); s.add_argument("--timeout", type=int)
    s.add_argument("--mem", help="stopped above this much memory (e.g. 300M)"); s.add_argument("--why", required=True)
    also = "a person has to, also while the member's switch (automatic buying, automatic selling) is on"
    s.add_argument("--also-on", dest="also_on", action="store_true", default=None, help=also + " (--mode member)")
    ladder = "why no machine does it: JSON {robot, code, service}, a reason for each"
    s.add_argument("--evidence", help="what shows that it works (mode agent, api or code without a partner)")
    s.add_argument("--tried", help=ladder + " (--mode member)")
    s = pc.add_parser("design"); s.add_argument("step")
    s.add_argument("--file", required=True, help="the design as markdown (- = stdin)")
    s = pc.add_parser("verdict"); s.add_argument("step"); s.add_argument("--why")
    s.add_argument("--also-on", dest="also_on", action="store_true", default=None, help=also + " (--code manual)")
    s.add_argument("--tried", help=ladder + " (--code manual)")
    s.add_argument("--for-good", dest="for_good", help="who refuses it, in which words, and why nothing the member can do, "
                   "pay, pass or wait for changes it (--code access)")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--code", choices=["no_channel", "manual", "capacity", "time", "economics", "access"])
    g.add_argument("--clear", action="store_true", help="it can run by itself after all")
    s = pc.add_parser("way", help="how the step is done at this market with nobody's help")
    s.add_argument("step"); s.add_argument("--how")
    s.add_argument("--evidence", help="what shows it: pages, answers of the interface")
    s.add_argument("--clear", action="store_true", help="the way recorded before does not work after all (with --why)")
    s.add_argument("--why", help="--clear: what shows that it does not work")
    s = pc.add_parser("tried", help="the test of that way, up to the last click")
    s.add_argument("step"); s.add_argument("--how", required=True, help="what was gone through, by whom")
    s.add_argument("--evidence"); s.add_argument("--failed", action="store_true", help="it stopped before the end")
    s.add_argument("--needs", help="--failed: what is missing")
    s.add_argument("--waits", choices=["member", "event", "robot"],
                   help="who acts next; event: something has to happen at the market first (with --again)")
    s.add_argument("--again", help="--waits event: when a robot looks again, from 6h to 30d, e.g. 4d")
    s.add_argument("--task", type=int, help="--waits member: the checklist item or question that asks them")
    s = pc.add_parser("done", help="a step done once, without a partner")
    s.add_argument("step"); s.add_argument("--why", required=True, help="what shows it")
    s = pc.add_parser("partner"); s.add_argument("op", choices=["list", "add", "facts", "reject", "confirm", "brief"])
    s.add_argument("id", nargs="?", type=int); s.add_argument("--file"); s.add_argument("--json")
    s.add_argument("--source", choices=["stated", "documented", "measured"]); s.add_argument("--why")
    s.add_argument("--evidence"); s.add_argument("--failed", action="store_true", help="it does not work yet")
    s = pc.add_parser("rank"); s.add_argument("step")
    s = pc.add_parser("choose"); s.add_argument("step"); s.add_argument("--why", required=True)
    s.add_argument("--partner", type=int, help="without it: nobody carries the step")
    s = pc.add_parser("test"); s.add_argument("step")
    s = pc.add_parser("work"); s.add_argument("step")
    for name in ("report", "ask"):
        s = pc.add_parser(name); s.add_argument("step"); s.add_argument("--file"); s.add_argument("--json")
    s = pc.add_parser("result", help="how a request to a partner ended"); s.add_argument("step")
    s.add_argument("--ref", required=True); s.add_argument("--status", required=True); s.add_argument("--why")
    s.add_argument("--json", help="what the partner answered")
    s = pc.add_parser("adjust", help="correct where units are"); s.add_argument("--flow", type=int, required=True)
    s.add_argument("--line", required=True); s.add_argument("--from", dest="frm", required=True)
    s.add_argument("--to", required=True); s.add_argument("--qty", type=float, required=True); s.add_argument("--ref")
    s.add_argument("--why", required=True)
    s = pc.add_parser("entry", help="an amount on a partner's account: + it owes us, - we owe it")
    s.add_argument("--partner", type=int); s.add_argument("--kind"); s.add_argument("--amount", type=float)
    s.add_argument("--ref"); s.add_argument("--status"); s.add_argument("--currency"); s.add_argument("--step")
    s.add_argument("--flow", type=int); s.add_argument("--due", help="YYYY-MM-DD"); s.add_argument("--why")
    s.add_argument("--at", help="YYYY-MM-DD: the date the bill itself says, so that the app knows which statement has it")
    s.add_argument("--evidence", help="JSON, with the units it is for as qty")
    s.add_argument("--dispute", type=int, metavar="ENTRY", help="this entry is wrong (--why)")
    s = pc.add_parser("statement"); s.add_argument("--partner", type=int); s.add_argument("--ref")
    s.add_argument("--stated", type=float, help="its total without payments, signed as the entries")
    s.add_argument("--currency"); s.add_argument("--from", dest="frm", help="YYYY-MM-DD")
    s.add_argument("--to", help="YYYY-MM-DD"); s.add_argument("--evidence", help="JSON")
    s.add_argument("--looked", type=int, metavar="STATEMENT"); s.add_argument("--found")
    s = pc.add_parser("mail", help="messages to and from partners")
    s.add_argument("op", choices=["list", "draft", "thread", "outcome", "withdraw", "template"],
                   help="withdraw ID: take back a message of yours that still waits for the member's approval")
    s.add_argument("id", nargs="?", type=int); s.add_argument("--partner", type=int); s.add_argument("--template")
    s.add_argument("--fields", help="JSON, what fills the template"); s.add_argument("--subject")
    s.add_argument("--body-file", dest="body_file", help="a free text (- = stdin)"); s.add_argument("--step")
    s.add_argument("--flow", type=int); s.add_argument("--reply-to", dest="reply_to", type=int)
    s.add_argument("--note"); s.add_argument("--file", help="a template to save (JSON)")
    s = pc.add_parser("issue"); s.add_argument("op", choices=["open", "close"]); s.add_argument("id", nargs="?")
    s.add_argument("--title"); s.add_argument("--body"); s.add_argument("--key"); s.add_argument("--step")
    s.add_argument("--partner", type=int); s.add_argument("--flow", type=int); s.add_argument("--why")
    s = pc.add_parser("judged"); s.add_argument("code"); s.add_argument("--why", required=True)
    s = pc.add_parser("reviewed"); s.add_argument("--file"); s.add_argument("--json")
    s = pc.add_parser("variant", help="this business cannot run by itself: copies of it on another path, for the member")
    s.add_argument("--file"); s.add_argument("--json")
    tx = sub.add_parser("text").add_subparsers(dest="sub", required=True)
    tx.add_parser("kit", help="write the text kit (text/hcb_text.py) into the business folder: skills/text-features.md")

    ch = sub.add_parser("change").add_subparsers(dest="sub", required=True)
    ch.add_parser("show")
    s = ch.add_parser("report"); s.add_argument("--file"); s.add_argument("--json")
    s.add_argument("--stage", choices=["discover", "collect", "assemble", "execute"],
                   help="the stage you report (default: the business's stage now)")

    co = sub.add_parser("collector").add_subparsers(dest="sub", required=True)
    s = co.add_parser("add"); s.add_argument("--name", required=True)
    s.add_argument("--cmd", dest="command", required=True)
    s.add_argument("--every", required=True); s.add_argument("--timeout", type=int, default=900)
    s.add_argument("--mem", help="stopped above this much memory (e.g. 800M); default: what one operation may use")
    co.add_parser("list")
    s = co.add_parser("run"); s.add_argument("name"); s.add_argument("--max-wait", default="15m")
    s = co.add_parser("remove"); s.add_argument("name")

    ra = sub.add_parser("ram").add_subparsers(dest="sub", required=True)
    ra.add_parser("status")
    s = ra.add_parser("run"); s.add_argument("--name", required=True)
    s.add_argument("--expect", help="what it needs (e.g. 1.5G); default: what it used last time")
    s.add_argument("--min", dest="min_size", help="a smaller budget now is fine, down to this (fit in $HCB_RAM_MB: smaller chunks; a sample only "
                        "for analysis, never the P34 tables)")
    s.add_argument("--max", dest="max_size", help="stopped above this; default: what one operation may use here")
    s.add_argument("--note", default="", help="its conditions, recorded with its peak: rows, sample, columns…")
    s.add_argument("--max-wait", default="15m", help="give up waiting for memory after this long")
    s.add_argument("--retry", type=int, default=0, help="on a shared container host: run it again, up to N times, "
                        "when the host asks for its memory back (HCB_RAM_ATTEMPT says which try; make it resumable)")
    s.add_argument("command", nargs=argparse.REMAINDER)

    ch = sub.add_parser("checklist").add_subparsers(dest="sub", required=True)
    s = ch.add_parser("add"); s.add_argument("--title"); s.add_argument("--body", default="")
    s.add_argument("--title-file", help="the title from a file (- for stdin): keeps $ amounts as written")
    s.add_argument("--body-file", help="the body from a file (- for stdin)")
    s.add_argument("--link", action="append", default=[]); s.add_argument("--category", default="other")
    s.add_argument("--owner", default="user")
    s.add_argument("--upcoming", type=int, metavar="N", help="it is required now: it replaces Upcoming #N")
    s.add_argument("--menu", help="the open menu it belongs to (id or number): put away when that menu closes")
    s.add_argument("--portfolio", type=int, help="the portfolio it belongs to (waiting or placed): put away when "
                                                 "that portfolio ends")
    s = ch.add_parser("done"); s.add_argument("id", type=int)
    ch.add_parser("list")

    when_help = "ISO 8601 (no zone = UTC), unix seconds, now, or +90m / +3h / +2d"
    pl = sub.add_parser("plan").add_subparsers(dest="sub", required=True)
    s = pl.add_parser("add"); s.add_argument("--title", required=True); s.add_argument("--when", required=True,
                                                                                       help=when_help)
    s.add_argument("--duration", help="45m, 2h, 1d"); s.add_argument("--why", default="")
    s.add_argument("--state", choices=["planned", "running"]); s.add_argument("--menu"); s.add_argument("--portfolio")
    s = pl.add_parser("update"); s.add_argument("id"); s.add_argument("--title"); s.add_argument("--when", help=when_help)
    s.add_argument("--duration"); s.add_argument("--why")
    s.add_argument("--state", choices=["planned", "running", "done", "skipped"])
    s.add_argument("--menu"); s.add_argument("--portfolio")
    s = pl.add_parser("remove"); s.add_argument("id"); s.add_argument("--why", default="")
    pl.add_parser("list")
    tk = sub.add_parser("task").add_subparsers(dest="sub", required=True)
    up = tk.add_parser("upcoming").add_subparsers(dest="sub2", required=True)
    s = up.add_parser("add"); s.add_argument("--title", required=True); s.add_argument("--when", required=True,
                                                                                       help=when_help)
    s.add_argument("--why", required=True); s.add_argument("--menu"); s.add_argument("--portfolio")
    s = up.add_parser("update"); s.add_argument("id"); s.add_argument("--title"); s.add_argument("--when", help=when_help)
    s.add_argument("--why"); s.add_argument("--menu"); s.add_argument("--portfolio")
    s = up.add_parser("remove"); s.add_argument("id"); s.add_argument("--why", default="")
    up.add_parser("list")

    s = sub.add_parser("ask"); s.add_argument("question", nargs="?")
    s.add_argument("--option", action="append", default=[])
    s.add_argument("--text-file", help="the question from a file (- for stdin): keeps $ amounts as written")
    s.add_argument("--context", default="")
    s.add_argument("--context-file", help="the context from a file (- for stdin)")
    s.add_argument("--link", action="append", default=[])
    s.add_argument("--holds", choices=["trade", "robot", "nothing"],
                   help="what waits for the answer: trade (the menu's trade — it blinks for the member and is "
                        "theirs), robot (you cannot go on: end with `hcb blocked --reason need_user`), nothing")
    s.add_argument("--menu", help="the menu it is about (id or number; default: your run's open menu)")
    s.add_argument("--portfolio", type=int, help="the portfolio it is about (default: your run's portfolio)")
    s.add_argument("--vault", metavar="NAME", help="the answer is the member saving NAME on the app's Vault page "
                                                   "(a key, a login, a password: never ask for one in the text)")
    s.add_argument("--kind", choices=["api_key", "login", "note", "totp", "mailbox", "signin", "phone"], help="with --vault: what NAME holds")
    s.add_argument("--url", help="with --vault: where the member creates it (sign-up / API keys page)")
    s.add_argument("--replace", action="store_true",
                   help="with --vault: the stored one is refused or expired — ask the member for a new value")
    s.add_argument("--outcomes", action="store_true",
                   help="a question about where outcomes could come from (it holds nothing: you go on; the answer "
                        "reaches the next labelling pass) — skills/data-build.md")
    s.add_argument("--applicability", action="store_true",
                   help="a decision only the member can make about a failing applicability check (theirs to answer; "
                        "the app adds “Go ahead anyway — accept the failing check”): then `hcb blocked --reason "
                        "need_user` — skills/applicability.md")
    s.add_argument("--proposal", choices=["line-item", "description"],
                   help="about your pending line item (or description) proposal: the app adds “Apply the robot's "
                        "proposed line item” and “Keep the current line item” (“… description”) and links what it "
                        "changes — the member's answer applies it or keeps theirs (an answer to a plain or "
                        "--applicability question applies nothing)")
    s.add_argument("--upcoming", type=int, metavar="N", help="it is required now: it replaces Upcoming #N")
    s.add_argument("--access", metavar="SITE",
                   help="a question about reaching SITE, which blocks HyperC's browsers: the app puts “Use my computer "
                        "(free)” first (Browser Link) — required for any question that names a proxy, a residential "
                        "IP, an unblocking service or another network (skills/browser-link.md)")
    sub.add_parser("answers")
    hi = sub.add_parser("history").add_subparsers(dest="sub", required=True)
    hi.add_parser("rules")
    hi.add_parser("check")
    s = hi.add_parser("investigate")
    s.add_argument("--verdict", required=True, choices=("legitimate", "data_issue"),
                   help="legitimate: the outcomes are right and the market really pays on most deals (the menus "
                        "pass again; the member still sees the warning) — data_issue: the outcomes are wrong (rebuild "
                        "them; the menus stay held)")
    s.add_argument("--summary", required=True,
                   help="what you checked and what you found (40+ characters) — the member reads it beside the "
                        "warning")
    gr = sub.add_parser("groups").add_subparsers(dest="sub", required=True)
    gr.add_parser("show", help="the recorded key's flagged groups with sample titles and prices (writes "
                               "tools/hcb_grouping.py when missing)")
    s = gr.add_parser("review", help="decide each flagged group: split | exclude_unidentified | keep --why")
    s.add_argument("--key", action="append", default=[], help="a flagged key (repeat for one decision on several)")
    s.add_argument("--decision", choices=("split", "exclude_unidentified", "keep"), default=None)
    s.add_argument("--why", default=None, help="the reason (keep: why one price and one sales match fit every member, "
                                               "40+ characters — the senior review reads it)")
    s.add_argument("--file", default=None, help="a JSON list of {keys, decision, why} (- reads stdin)")
    s.add_argument("--json", default=None, help="the same list inline")
    go = sub.add_parser("goods").add_subparsers(dest="sub")
    s = go.add_parser("tables")
    s.add_argument("doc", help="a JSON object {\"sold\": {…}, \"outcomes\": {…}} or @FILE (@-: stdin); '{}': none — "
                               "`hcb goods` shows the fields")
    go.add_parser("check")
    s = go.add_parser("explain")
    s.add_argument("id", help="the finding's id, as `hcb goods` shows it (own, today, mix, or g… for a price group)")
    s.add_argument("--why", required=True, help="what you checked and why it is right here (20–600 characters) — the "
                                                "member reads it beside the finding")
    s = sub.add_parser("forecast")
    s.add_argument("file", help="a table of this business (.parquet, .csv, .jsonl), a path in its folder")
    s.add_argument("--target", required=True, help="the column to forecast: a number, or a text of 2 to 10 kinds")
    s.add_argument("--by", help="only from these columns, comma-separated (default: all but free text): none with "
                                 "people in it, none calculated from the target")
    s.add_argument("--ask", metavar="FILE", help="forecast the target of these rows (default: each half of the table from "
                                                 "the other, and which values are out of range)")
    s.add_argument("--where", action="append", default=[], metavar="COLUMN=VALUE", help="only these rows of the table")
    s.add_argument("--rows", type=int, help="a random sample of so many rows (default 6000)")
    s.add_argument("--out", help="write every forecast to this .csv")
    s = sub.add_parser("notes")
    s.add_argument("--recent", action="store_true", help="the notes read in the last 7 days — a look only")

    va = sub.add_parser("vault").add_subparsers(dest="sub", required=True)
    va.add_parser("list")
    s = va.add_parser("get"); s.add_argument("name"); s.add_argument("--field", help="username | secret (current digits for totp) | url | notes | expires_at | valid_for")
    if _connections():
        s.add_argument("--refused", metavar="SHA16", help="the site refused this key (the first 16 characters of its sha256)")
    s = va.add_parser("request"); s.add_argument("name"); s.add_argument("--why", default=""); s.add_argument("--url")
    s.add_argument("--kind", choices=["api_key", "login", "note", "totp", "mailbox", "signin", "phone"], help="what NAME holds (the Vault page's fields)")
    s.add_argument("--replace", action="store_true", help="the stored one is refused or expired: ask for a new value")

    we = sub.add_parser("web").add_subparsers(dest="sub", required=True)
    s = we.add_parser("search"); s.add_argument("q"); s.add_argument("--n", type=int, default=8)
    s = we.add_parser("fetch"); s.add_argument("url"); s.add_argument("--raw", action="store_true")

    ri = sub.add_parser("rights", help="the written permissions to use a source's photos and texts").add_subparsers(
        dest="sub", required=True)
    s = ri.add_parser("list", help="what each permission allows (--id: one whole, with the letter's text)")
    s.add_argument("site", nargs="?", default=None); s.add_argument("--id", type=int)
    s = ri.add_parser("request", help="ask for a source's permission: the member gets ONE task with a ready letter")
    s.add_argument("site", nargs="+", help="the source's site (supplier.com); more than one when they are the same company's")
    s.add_argument("--why", required=True, help="what the photos or texts are needed for, in a sentence the member reads")
    _rights_who(s)
    s.add_argument("--marketplaces", metavar="LIST", help="the marketplaces the letter names (ebay,etsy)")
    s.add_argument("--more", action="store_true", help="there is a permission already, and it does not allow enough")
    s = ri.add_parser("draft", help="write down what a permission allows, read from the letter or mail that gives it; the "
                                    "member compares and confirms it")
    s.add_argument("site", nargs="*"); s.add_argument("--id", type=int, help="the open request or draft it belongs to")
    _rights_who(s)
    s.add_argument("--basis", choices=["owns", "may_sublicense"], help="the grantor owns the rights, or may pass them on")
    for n in RIGHTS_YES:
        s.add_argument(f"--{n.replace('_', '-')}", dest=n, action="store_true", default=None)
    s.add_argument("--no", action="append", default=[], metavar="FIELD", help="take a yes back (photos, ai_edit, …)")
    s.add_argument("--marketplaces", metavar="LIST", help="ebay,etsy,… or any")
    s.add_argument("--ai-providers", dest="ai_providers", metavar="LIST", help="the AI companies named in it, or any")
    s.add_argument("--credit", dest="credit_line"); s.add_argument("--territory")
    s.add_argument("--from", dest="valid_from", metavar="YYYY-MM-DD")
    s.add_argument("--until", dest="valid_until", metavar="YYYY-MM-DD")
    s.add_argument("--after-end", dest="after_end", choices=["take_down", "sell_out"])
    s.add_argument("--note", dest="scope_note", help="what else the letter says about its limits")
    s.add_argument("--quote", action="append", default=[], metavar="FIELD=SENTENCE",
                   help="the letter's own sentence a field was read from: one for every yes")
    s.add_argument("--proof", metavar="PATH", help="the letter, mail (.eml) or contract, a file of this business's folder "
                                                   "(the member still has to add it themselves)")
    im = sub.add_parser("image", help="pictures for listings (images.py)").add_subparsers(dest="sub", required=True)
    s = im.add_parser("fetch", help="fetch a source's pictures, in the background; only under a permission")
    s.add_argument("url", nargs="*"); s.add_argument("--page", help="the page the pictures are on")
    s.add_argument("--file", metavar="LIST", help="a text file with one address a line (and its page after a space, when "
                                                  "they are not all on --page)")
    for n, what in (("status", "how these jobs stand"), ("wait", "wait until these jobs are finished")):
        s = im.add_parser(n, help=what); s.add_argument("id", nargs="+", type=int)
    s = im.add_parser("pictures", help="which pictures a page shows, and whether a permission covers them; no download")
    s.add_argument("url")
    s = im.add_parser("add", help="add picture files of this business's folder; on hold until the member says whose they are")
    s.add_argument("path", nargs="+")
    s.add_argument("--real", action="store_true", help="photos of this very item (the member's word counts, not this)")
    s.add_argument("--unit", help="the one item they show (a position's number, or the marketplace's own)")
    s.add_argument("--alt", help="what they show, in a few words")
    s = im.add_parser("list"); s.add_argument("--state", choices=["usable", "held", "rejected"])
    s.add_argument("--kind", choices=["source", "shot", "upload", "made", "listing"]); s.add_argument("--site")
    s.add_argument("--n", type=int); s.add_argument("--before", type=int, metavar="ID")
    s = im.add_parser("show"); s.add_argument("id", type=int)
    s = im.add_parser("check", help="whether pictures may be used, and what a marketplace has against them")
    s.add_argument("id", nargs="+", type=int); s.add_argument("--for", dest="venue", metavar="VENUE")
    _site_numbers(s)
    s = im.add_parser("reject", help="a picture that is wrong: it and what was made from it is not used")
    s.add_argument("id", nargs="+", type=int); s.add_argument("--why", required=True)
    s = im.add_parser("create", help="make a picture with the image model, from the product's own pictures (--ref) or from "
                                     "words alone; in the background")
    s.add_argument("prompt", nargs="?", help="the scene in a sentence: surroundings, light, angle")
    s.add_argument("--ref", type=int, action="append", metavar="ID", help="a picture of the product to keep as it is")
    s.add_argument("--file", metavar="JSONL", help="many at once: a JSON object a line with prompt, refs [ids], unit, alt, "
                                                   "template, size, aspect, model, brand; the flags fill what a line leaves "
                                                   "out")
    e = im.add_parser("edit", help="a new picture from each of these: the product stays, its surroundings change")
    e.add_argument("id", nargs="+", type=int); e.add_argument("prompt", help="the scene in a sentence")
    for x in (s, e):
        x.add_argument("--template", choices=["background", "scene", "size_view", "free"], help="how the scene is asked for "
                                                                                                 "(default: scene)")
        x.add_argument("--size", choices=["768", "1K", "1.5K", "2K", "4K"], help="default: the member's setting")
        x.add_argument("--aspect", metavar="W:H", help="the shape (default 1:1)")
        x.add_argument("--model", help="another image model of OpenRouter than the member's setting")
        x.add_argument("--brand", help="the product's own brand, when the scene names it")
        x.add_argument("--for", dest="venue", metavar="VENUE", help="the marketplace it is for (its best size)")
    k = im.add_parser("cutout", help="the product itself on plain white, its own pixels: the best first picture")
    k.add_argument("id", nargs="+", type=int)
    k.add_argument("--shadow", action="store_true", help="a soft shadow under it")
    for x in (s, e, k):
        x.add_argument("--unit", help="the one item they show (a position's number, or the marketplace's own)")
        x.add_argument("--alt", help="what they show, in a few words")
        x.add_argument("--again", action="store_true", help="make and pay for it once more, though it was made before")
        x.add_argument("--dry-run", dest="dry", action="store_true", help="only say what it would cost and how long it takes")
    s = im.add_parser("prepare", help="a copy as a marketplace takes it (size, background, JPEG); never enlarged")
    s.add_argument("id", nargs="+", type=int)
    s.add_argument("--for", dest="venue", metavar="VENUE", required=True, help="ebay, etsy, amazon, bricklink, shopify, or the "
                                                                                    "address of any other site")
    _site_numbers(s)
    li = sub.add_parser("listing", help="what a listing says and shows, for each item and marketplace (listing_content.py)"
                        ).add_subparsers(dest="sub", required=True)
    s = li.add_parser("set", help="write a listing's title, text, pictures and details, one or thousands (--file); what is "
                                  "left out stays as it is")
    s.add_argument("key", nargs="?", metavar="KEY", help="the item's key (hcb listing list --missing)")
    s.add_argument("--venue", help="ebay, etsy, amazon, bricklink, shopify, or the address of any other site")
    s.add_argument("--unit", metavar="REF", help="one single piece: the position's id for a used item, the marketplace's item "
                                                 "id for an item of a line of several")
    s.add_argument("--title"); s.add_argument("--text-file", dest="text_file", metavar="F")
    s.add_argument("--text-from", dest="text_from", type=int, metavar="ID", help="the text is a source's: the page saved with "
                                                                               "hcb source text")
    s.add_argument("--translated", action="store_true", default=None, help="… translated (the permission has to allow that)")
    s.add_argument("--own-text", dest="own_text", action="store_true", default=None, help="the text is in your own words (the "
                                                                                          "app compares it with the sources)")
    s.add_argument("--images", metavar="ID,ID", help="the pictures in their order, the first is the main one")
    s.add_argument("--aspects", metavar="JSON", help='details as names and values: {"Brand": "Acme", "Colour": "Blue"}')
    s.add_argument("--category"); s.add_argument("--condition", help="new when it is left out; anything else needs --unit")
    s.add_argument("--file", metavar="JSONL", help="many at once: a JSON object a line with key, venue, unit, title, text (or "
                                                   "text_file), own_text or text_from, images, aspects, category, condition")
    for n, what in (("check", "check it again, and say what is against it"), ("show", "all of it, with its text")):
        s = li.add_parser(n, help=what); s.add_argument("key", nargs="?", metavar="KEY")
        s.add_argument("--id", type=int, action="append", metavar="ID"); s.add_argument("--venue"); s.add_argument("--unit")
    s = li.add_parser("list", help="the listings, or (--missing) the items that still need one")
    s.add_argument("--missing", action="store_true"); s.add_argument("--state", choices=["draft", "ready", "refused", "used", "look"])
    s.add_argument("--venue"); s.add_argument("--q", metavar="TEXT"); s.add_argument("--n", type=int)
    s.add_argument("--before", type=int, metavar="ID"); s.add_argument("--skip", type=int, help="with --missing: leave out "
                                                                                                  "the first ones")
    s = li.add_parser("online", help="a listing or an ad campaign that is online on a website: its address, and what you saw there now")
    s.add_argument("--url", required=True, metavar="ADDRESS"); s.add_argument("--id", type=int, metavar="ID", help="the listing's number here")
    s.add_argument("--state", choices=["live", "paused", "stopped", "gone"],
                   help="stopped: the site itself paused or refused it; gone: sold, ended or taken down (default: live)")
    s.add_argument("--tell", metavar="TEXT", help="what the member should hear now, in a sentence: their bell rings")
    s.add_argument("--title"); s.add_argument("--say", metavar="TEXT", help="what you saw, in a sentence")
    s.add_argument("--campaign", metavar="NAME", help="an ad campaign, by its name on the site; --url: the page that shows it")
    s.add_argument("--spent", metavar="TEXT", help="with --campaign: what it cost so far, as the site says it (\"12.40 USD\")")
    s.add_argument("--ends", metavar="TEXT", help="with --campaign: its last day (\"2027-01-31\")")
    s = sub.add_parser("watch", help="listings and ads online through websites: when each was looked at, and how often a robot does")
    s.add_argument("--every", metavar="TIME", help="4h to 72h")
    so = sub.add_parser("source", help="a source's own wording").add_subparsers(dest="sub", required=True)
    s = so.add_parser("text", help="save a page's text to use its wording; only under a permission that covers texts")
    s.add_argument("url")

    s = sub.add_parser("datagw"); s.add_argument("method", choices=["GET"]); s.add_argument("path")
    s.add_argument("--param", action="append", default=[], help="k=v")

    br = sub.add_parser("browser").add_subparsers(dest="sub", required=True)
    s = br.add_parser("open"); s.add_argument("url", nargs="?", default=None)
    s.add_argument("--portfolio", type=int, help="open that portfolio's checkout link (the app resolves it)")
    _mail_flags(s, "--maillink", "open the sign-in link the page's site just e-mailed to mailbox NAME (the app reads "
                                 "the mail; you never see the link)")
    s = br.add_parser("shot"); s.add_argument("--full", action="store_true")
    br.add_parser("text")
    s = br.add_parser("click"); s.add_argument("selector")
    s = br.add_parser("save-image", help="keep the file of a picture the open page shows (for pages behind a login); only "
                                         "under a permission for the page's site")
    s.add_argument("selector")
    s = br.add_parser("type"); s.add_argument("selector"); s.add_argument("text", nargs="?", default=None)
    s.add_argument("--text", dest="words", default=None, help=argparse.SUPPRESS)
    s.add_argument("--vault", help="type a vault entry's value instead of TEXT (never printed)")
    s.add_argument("--field", choices=["secret", "username"], default=None)
    _mail_flags(s, "--mailcode", "type the code the page's site just e-mailed to mailbox NAME (the app reads the "
                                 "mail; you never see the code)")
    s.add_argument("--textcode", metavar="PHONE", help="type the code the page's site just texted to phone PHONE (the "
                                                       "app reads the forwarded text; you never see the code)")
    _detail_flags(s)
    if _connections():
        s.add_argument("--value-of", metavar="WHAT", choices=["app_name", "description", "homepage", "return_address", "contact"],
                       help="the robot that gets a website's access: the app types its own value")
    s = br.add_parser("select", help="pick in a drop-down list (a <select>)"); s.add_argument("selector")
    s.add_argument("--value", nargs="+", action="extend", metavar="TEXT",
                   help="the choice as the list shows it (or its value); several: spellings of the same choice, tried in "
                        "this order")
    _detail_flags(s)
    s = br.add_parser("upload", help="put pictures of this business (--image) into the page's file field, on a marketplace "
                                     "where the member lets a robot fill in listings; on the member's own computer also "
                                     "files of a folder they allowed (--file)")
    s.add_argument("selector", help="the file field, or the button that opens its file window")
    s.add_argument("--image", nargs="+", action="extend", metavar="ID", help="usable pictures (`hcb image list`)")
    s.add_argument("--file", nargs="+", action="extend", metavar="FOLDER/PATH",
                   help="files of the member's own computer (`hcb browser files` names them): f1/lamps/front.jpg")
    s.add_argument("--doc", metavar="KIND", help="a registration's own robot: the member's document (`hcb register show` "
                                                 "names them)")
    s = br.add_parser("files", help="the files of the member's own computer you may upload to the open page's site: the "
                                    "folders, or what is in FOLDER")
    s.add_argument("folder", nargs="?", default=None, metavar="FOLDER", help="a folder's id (f1)")
    s.add_argument("--path", metavar="SUB", help="a folder inside it: lamps/new")
    s = br.add_parser("press"); s.add_argument("key")
    s = br.add_parser("eval"); s.add_argument("js")
    s = br.add_parser("click-xy"); s.add_argument("x", type=float); s.add_argument("y", type=float)
    s.add_argument("--double", action="store_true"); s.add_argument("--right", action="store_true")
    s = br.add_parser("scroll"); s.add_argument("dy", type=float, nargs="?", default=600); s.add_argument("--dx", type=float, default=0)
    s = br.add_parser("keys"); s.add_argument("text", nargs="?", default=None)
    s.add_argument("--vault", help="type a vault entry's value (never printed)")
    s.add_argument("--field", choices=["secret", "username"], default=None)
    _mail_flags(s, "--mailcode", "type the code the page's site just e-mailed to mailbox NAME into the focused field")
    s.add_argument("--textcode", metavar="PHONE", help="type the code the page's site just texted to phone PHONE into the "
                                                       "focused field")
    _detail_flags(s)
    s = br.add_parser("key"); s.add_argument("key")
    s = br.add_parser("wait"); s.add_argument("selector", nargs="?", default=None)
    s.add_argument("--text", help="wait until this text shows instead of a selector")
    s.add_argument("--timeout", type=float, default=10, help="seconds, at most 30")
    for n in ("back", "forward", "reload", "tabs", "elements"):
        br.add_parser(n)
    br.add_parser("control", help="who drives the browser, and where it runs (`backend`: Browser Use's cloud or "
                                  "this machine)")
    s = br.add_parser("tab"); s.add_argument("i", type=int)
    s = br.add_parser("handoff"); s.add_argument("--reason", required=True)
    s.add_argument("--signin", action="store_true",
                   help="on the member's own computer (Browser Link): the window opens again without the robot, for a "
                        "sign-in that refuses a remotely controlled browser (Google's)")
    s.add_argument("--vault", help="the saved login this step is for (`hcb vault list`): the member's Browser tab shows "
                                   "its username and password beside the page")
    br.add_parser("close", help="close this business's browser (in the cloud: its billed session ends); the logins "
                                "stay")
    s = br.add_parser("link", help="the member's own computer (Browser Link): whether one is connected and where SITE "
                                   "opens; without one the member is offered it — before anything paid "
                                   "(skills/browser-link.md)")
    s.add_argument("--site", help="the site that blocks HyperC's browsers (booth.pm, or its address)")
    s.add_argument("--reason", help="why the robots need it, in a sentence the member reads")
    s.add_argument("--rate-limited", dest="rate_limited", action="store_true",
                   help="the site answered HTTP 429: the member is ASKED whether to use their computer for it (with "
                        "the site's warning) — never moved by you")

    _register_parsers(sub.add_parser("register").add_subparsers(dest="sub", required=True))
    if _connections():
        _connect_parsers(sub.add_parser("connect").add_subparsers(dest="sub", required=True))

    lg = sub.add_parser("login").add_subparsers(dest="sub", required=True)
    s = lg.add_parser("show", help="the sign-in steps this business may use for SITE (default: the open page's site), "
                                   "or the steps NAME — each step's state and its command line (`do`)")
    s.add_argument("site", nargs="?", default=None, metavar="SITE|NAME")
    s = lg.add_parser("probe", help="what the page's sign-in asks for (a password, Google, a code by e-mail …) and "
                                    "the steps to propose — opens URL first when given")
    s.add_argument("url", nargs="?", default=None)
    s = lg.add_parser("propose", help="propose the sign-in steps for SITE: ONE checklist item the member saves on "
                                      "Passwords & Keys (a later proposal for the site adds to it)")
    s.add_argument("site")
    s.add_argument("--steps", required=True, metavar="JSON", help="the steps, a JSON list (`hcb login probe` → suggest)")
    s.add_argument("--name", default=None, help="the sign-in steps' name (default: SITE's label-signin)")
    s.add_argument("--update", default=None, metavar="RECIPE",
                   help="change the member's saved steps RECIPE: these steps are added to its own (one of the same "
                        "type and entry replaced in place) — send only the step it misses")
    s.add_argument("--whole", action="store_true", help="with --update: --steps is the whole new list, in its order (the site "
                                                        "dropped a step, or signs in another way now)")
    s = lg.add_parser("verify", help="test the sign-in steps NAME in a fresh browser (never this business's own), "
                                     "once per change of their entries — `untested` or `blocked` is not a failure")
    s.add_argument("recipe", metavar="NAME")
    s = lg.add_parser("run", help="sign in with the sign-in steps NAME (or the ones ready for SITE) in this "
                                  "business's own browser, without the member — `member: true`: the step is handed "
                                  "over; `new_step: true`: `hcb login probe` (its `suggest`), then `hcb login "
                                  "propose SITE --update NAME --steps '<the new step>'`. Once, never in a loop")
    s.add_argument("recipe", metavar="NAME|SITE")

    pp = sub.add_parser("p34").add_subparsers(dest="sub", required=True)
    pp.add_parser("validate")
    s = pp.add_parser("fit"); s.add_argument("--model"); s.add_argument("--mock", action="store_true")
    s.add_argument("--confidence", type=float, help=argparse.SUPPRESS)
    s = pp.add_parser("status"); s.add_argument("session", nargs="?")
    s = pp.add_parser("result"); s.add_argument("session")
    pp.add_parser("credits")
    pp.add_parser("models")
    s = pp.add_parser("diagnose"); s.add_argument("session"); s.add_argument("--side", required=True, choices=["self", "p34"])
    s.add_argument("--explain", required=True)
    s = pp.add_parser("budget", help="P34's calculation budget: when a fit's portfolio is taken (v2)")
    s.add_argument("action", nargs="?", default="show", choices=["show", "set", "experiment"])
    s.add_argument("what", nargs="?", choices=["start", "skip"], help="experiment start | skip")
    s.add_argument("--updates", help="Take the portfolio at update 3 (default), 4, 5 or max (until exhausted)")
    s.add_argument("--minutes", type=float, help="stop the calculation this long after the fit is sent, whatever it has")
    s.add_argument("--why", default="")
    s.add_argument("--from-description", action="store_true",
                   help="the market's description states this budget as optimized (the experiment is skipped)")
    s = pp.add_parser("columns", help="what P34 says of your columns; test FILE: new ones, before you add them")
    s.add_argument("action", nargs="?", default="show", choices=["show", "test"])
    s.add_argument("file", nargs="?", help="test: a table of past lines with key, menu (qty when a value differs by "
                                           "quantity) and the new columns")
    s.add_argument("--columns", help="test: only these columns of the file, a,b,c (default: all of them)")
    shown = ",".join(pp.choices)
    s = pp.add_parser("context")
    s.add_argument("action", nargs="?", default="show", choices=["show", "refresh", "drop", "suggest-auto"])
    s.add_argument("--why", default="", help="refresh | drop: what changed (a backfill, relabelled outcomes …); "
                                             "suggest-auto: why cached fits would serve the business")
    s = pp.add_parser("refit-held")
    s.add_argument("--model", help="only the businesses this model refused")
    s.add_argument("--dry-run", action="store_true", help="say what it would ask, change nothing")
    pp.metavar = "{" + shown + "}"

    tr = sub.add_parser("trade", aliases=["portfolio"]).add_subparsers(dest="sub", required=True)
    s = tr.add_parser("propose"); s.add_argument("--fit"); s.add_argument("--file"); s.add_argument("--json")
    s.add_argument("--checkout-url"); s.add_argument("--cart-url"); s.add_argument("--note", default="")
    s.add_argument("--title")
    s.add_argument("--valid-until", help="when the market session this cart is for ends (ISO 8601 or unix seconds); "
                                         "the app marks the cart expired after it")
    s.add_argument("--test", action="store_true",
                   help="the ONE test trade the member said yes to (the app's note says so): one line of the current "
                        "menu, its cost with fees at most the member's cap, no --fit — the member places and pays it")
    s = tr.add_parser("commit"); s.add_argument("id", type=int)
    s.add_argument("--size", required=True,
                   help="the SIG you paid: the `sig` of the `hcb trade size --id ID` that said ready_to_pay before you paid")
    s.add_argument("--paid-in-browser", action="store_true",
                   help="(the app's pay robot) you paid it in the business's browser with the checkout code: the app "
                        "reads the confirmation itself")
    s = tr.add_parser("pay-check"); s.add_argument("id", type=int)
    s = tr.add_parser("size"); s.add_argument("--id", type=int)
    s = tr.add_parser("cart"); s.add_argument("--id", type=int)
    s.add_argument("--size", required=True, help="the SIG of the size the cart now holds (hcb trade size)")
    s.add_argument("--checkout-url"); s.add_argument("--cart-url")
    s.add_argument("--member-picks", action="store_true",
                   help="(any robot that does not pay this portfolio: `hcb trade size` → why) the member pays only "
                        "the size at checkout")
    s.add_argument("--note"); s.add_argument("--valid-until")
    s.add_argument("--in-browser", action="store_true",
                   help="you filled this cart in the business's browser (`hcb browser`): the member pays it there")
    s.add_argument("--held-out", action="store_true",
                   help="the cart leaves out every item `hcb trade size` lists under `held` (already held on this "
                        "market account)")
    s.add_argument("--availability", metavar="FILE",
                   help='what the market will sell of EVERY line of this cart now: JSON [{"key", "available_qty"}, …] '
                        "(- = stdin; 0 for a line it does not sell) — the app asks the member when that is not all")
    tr.add_parser("list")
    s = tr.add_parser("monitor"); s.add_argument("--id", type=int)
    s.add_argument("--mode", required=True, choices=["auto", "asking", "manual"])
    s.add_argument("--monitor"); s.add_argument("--question"); s.add_argument("--note")
    s = tr.add_parser("status"); s.add_argument("--id", type=int)
    s.add_argument("--status", required=True, choices=["cancelled", "closed", "committed", "open"])
    s.add_argument("--note"); s.add_argument("--realized-pnl", type=float)

    po = sub.add_parser("position", aliases=["positions"]).add_subparsers(dest="sub", required=True)
    s = po.add_parser("upsert"); s.add_argument("--file"); s.add_argument("--json")
    s.add_argument("--source", help="where these positions were read (a position source's name)")
    s.add_argument("--complete", action="store_true", help="the payload is the source's FULL list right now")
    s.add_argument("--allow-empty", action="store_true"); s.add_argument("--allow-mass-close", action="store_true")
    s.add_argument("--note")
    po.add_parser("list")
    ps = po.add_parser("source").add_subparsers(dest="sub2", required=True)
    s = ps.add_parser("add"); s.add_argument("--name", required=True)
    s.add_argument("--kind", required=True, choices=["app", "file", "table", "api", "page", "manual"])
    s.add_argument("--location", required=True); s.add_argument("--about", default="")

    mn = sub.add_parser("menu").add_subparsers(dest="sub", required=True)
    mn.add_parser("show")
    s = mn.add_parser("list"); s.add_argument("--n", type=int, default=20, help="how many, newest first (at most 100)")
    s = mn.add_parser("phase"); s.add_argument("phase", choices=["fetch", "match", "assemble"])
    s.add_argument("--rows", type=int); s.add_argument("--note")
    s = mn.add_parser("ready"); s.add_argument("--model")
    s.add_argument("--confidence", type=float, help=argparse.SUPPRESS)
    s.add_argument("--valid-until", help="when this menu's prices stop being valid (ISO 8601 or unix seconds)")
    s.add_argument("--why")
    for n in ("no-trade", "fail", "reassemble"):
        s = mn.add_parser(n); s.add_argument("--reason", required=True)
        if n == "fail":
            s.add_argument("--retry-at", dest="retry_at", default=None,
                           help="temporary, with a known end (a site's Retry-After; ISO 8601 or unix seconds, within "
                                "24 h): the first menu retries by itself then, an operating business's menus wait")

    li = sub.add_parser("line-item").add_subparsers(dest="sub", required=True)
    s = li.add_parser("set"); s.add_argument("--file", required=True); s.add_argument("--why", default="")

    sc_ = sub.add_parser("schedule").add_subparsers(dest="sub", required=True)
    sc_.add_parser("show")
    s = sc_.add_parser("set"); s.add_argument("--file"); s.add_argument("--json"); s.add_argument("--note", default="")

    da = sub.add_parser("data").add_subparsers(dest="sub", required=True)
    s = da.add_parser("version"); s.add_argument("--note", required=True)
    s = da.add_parser("versions"); s.add_argument("--n", type=int, default=10, help="how many, newest first (≤ 50)")
    da.add_parser("storage", help="business data against the plan's limit: what this business holds, the clean-up rules")
    cu = sub.add_parser("cleanup").add_subparsers(dest="sub", required=True)
    s = cu.add_parser("delete", help="delete your own leftovers (refused: money records, P34 tables, raw data…)")
    s.add_argument("paths", nargs="+"); s.add_argument("--why", required=True)

    mo = sub.add_parser("monitor").add_subparsers(dest="sub", required=True)
    s = mo.add_parser("add"); s.add_argument("--name", required=True); s.add_argument("--kind", default="custom")
    s.add_argument("--every", required=True); s.add_argument("--script"); s.add_argument("--prompt")
    mo.add_parser("list")
    s = mo.add_parser("verify"); s.add_argument("name"); s.add_argument("--max-wait", default="15m")
    s = mo.add_parser("remove"); s.add_argument("name")

    es = sub.add_parser("estimate").add_subparsers(dest="sub", required=True)
    page = es.add_parser("due").add_mutually_exclusive_group()
    page.add_argument("--cursor", help="next_cursor from the preceding page")
    page.add_argument("--all", action="store_true", help="fetch all pages of due deals")
    s = es.add_parser("report"); s.add_argument("--file"); s.add_argument("--json")
    s = es.add_parser("script"); s.add_argument("--path", required=True); s.add_argument("--every", default="6h")
    s = es.add_parser("engine"); s.add_argument("--record", required=True, metavar="ORIGIN")

    ca = sub.add_parser("cadence").add_subparsers(dest="sub", required=True)
    s = ca.add_parser("recommend"); s.add_argument("--every", required=True); s.add_argument("--why", default="")

    fu = sub.add_parser("funnel").add_subparsers(dest="sub", required=True)
    s = fu.add_parser("report")
    for k in ("universe", "prefiltered", "scored", "selected"):
        s.add_argument(f"--{k}", type=float)
    s.add_argument("--reasons", default="{}")

    de = sub.add_parser("description").add_subparsers(dest="sub", required=True)
    s = de.add_parser("propose"); s.add_argument("--file", required=True); s.add_argument("--why", default="")
    s = de.add_parser("send"); s.add_argument("--why", required=True)

    pa = sub.add_parser("param").add_subparsers(dest="sub", required=True)
    s = pa.add_parser("set"); s.add_argument("name"); s.add_argument("value"); s.add_argument("--why", default="")

    me = sub.add_parser("memory").add_subparsers(dest="sub", required=True)
    s = me.add_parser("add"); s.add_argument("text")
    me.add_parser("show")

    sk = sub.add_parser("skill").add_subparsers(dest="sub", required=True)
    s = sk.add_parser("write"); s.add_argument("name"); s.add_argument("--file", required=True)
    sk.add_parser("list")

    su = sub.add_parser("subtask").add_subparsers(dest="sub", required=True)
    s = su.add_parser("spawn"); s.add_argument("--role", default="research"); s.add_argument("--title", default="")
    s.add_argument("--prompt", required=True)

    s = sub.add_parser("escalate"); s.add_argument("--session", required=True); s.add_argument("--summary", default="")

    ug = sub.add_parser("ugs").add_subparsers(dest="sub", required=True)
    s = ug.add_parser("catalog"); s.add_argument("--q", default=""); s.add_argument("--group", default="")
    s.add_argument("--limit", type=int, default=None, help="how many (20 unless given, at most 200)")
    s = ug.add_parser("show"); s.add_argument("id")
    s = ug.add_parser("ask"); s.add_argument("--service", dest="services", action="append", default=[],
                                             help="a service id from `hcb ugs catalog` (repeat, at most 4)")
    s.add_argument("--recommend", default="", help="ID | own-key | none: the ONE option you recommend")
    s.add_argument("--opinion", dest="opinions", action="append", default=[], help='"ID: 4/5 why" (repeat)')
    s.add_argument("--own-key", dest="own_key", default="", help='"Provider — what to get — https://signup"')
    s.add_argument("--own-key-vault", dest="own_key_vault", default="", help="the Passwords & Keys name it would be")
    s.add_argument("--kind", default="", help="api_key | login (of --own-key-vault)")
    s.add_argument("--use", default="", help='"about N calls a day"')
    s.add_argument("--why", default="", help="what the business needs it for")
    s.add_argument("--omit", action="append", default=[], help='ID:"why" — a service you leave out (repeat)')
    s.add_argument("--replaces", action="append", default=[],
                   help="N: an open question or checklist item of this business the service would make unnecessary "
                        "(repeat) — the app closes it only if the member chooses a service")
    s = ug.add_parser("replaced"); s.add_argument("id", help="a service the member chose for this business")
    s.add_argument("items", nargs="+", help="N: an open question or checklist item of this business it makes "
                                            "unnecessary (several: N N …)")
    s = ug.add_parser("member"); s.add_argument("name", help="@NAME, a service owner")
    s = ug.add_parser("call"); s.add_argument("id"); s.add_argument("method", type=str.upper,
                                                                     choices=["GET", "POST", "PUT", "PATCH",
                                                                              "DELETE", "HEAD"])
    s.add_argument("path"); s.add_argument("--json", default=None, help="the JSON body")
    s.add_argument("--param", action="append", default=[], help="k=v, a query parameter (repeat)")
    s.add_argument("--max-charge", dest="max_charge", default=None,
                   help="credits: the call is refused (402) when its worst case is higher")
    s.add_argument("--idempotency-key", dest="idempotency_key", default=None,
                   help="once a call with it happened (answered below 500), the same key again within 24 h is "
                        "answered 409 duplicate_request, never charged twice; after a 5xx, a workspace's refusal or "
                        "the proxy's own 502/504 it goes through again; 409 request_in_progress = the first call "
                        "is still running: resend with the SAME key after retry_after. Other refusals: owner_stopped "
                        "(503, the owner's Builder is stopped and will not be woken: try much later), body_timeout "
                        "(408, nothing sent: resend)")
    ug.add_parser("spend")
    ug.add_parser("mine")
    for n in ("status", "start", "stop", "restart"):
        s = ug.add_parser(n); s.add_argument("local", nargs="?", default="")
    s = ug.add_parser("logs"); s.add_argument("local", nargs="?", default=""); s.add_argument("--n", type=int, default=200)
    s = ug.add_parser("test"); s.add_argument("args", nargs="*", metavar="[LOCAL] [METHOD] [PATH]")
    s.add_argument("--json", default=None, help="the JSON body")
    s.add_argument("--as-caller", dest="as_caller", action="store_true", help="signed as a test caller, not you")
    s = ug.add_parser("new"); s.add_argument("local"); s.add_argument("--template", default="blank")

    mk = sub.add_parser("market").add_subparsers(dest="sub", required=True)
    s = mk.add_parser("check"); s.add_argument("dir", nargs="?", default="publish")
    s = mk.add_parser("publish"); s.add_argument("dir", nargs="?", default="publish")
    s = mk.add_parser("summary"); s.add_argument("--file", required=True); s.add_argument("--why", default="")

    s = sub.add_parser("done"); s.add_argument("--summary", required=True); s.add_argument("--next", default="")
    s = sub.add_parser("blocked"); s.add_argument("--reason", required=True,
                                                  choices=["cant", "need_user", "waiting_data", "no_usable_data"])
    s.add_argument("--explain", required=True)
    s.add_argument("--retry-at", dest="retry_at", default=None,
                   help="waiting_data / no_usable_data: when enough data will be there (ISO 8601 or unix seconds) — "
                        "the business retries then")

    a = p.parse_args(raw)
    c, sc = ALIASES.get(a.cmd, a.cmd), getattr(a, "sub", None)

    if c in ("whoami", "context"):
        out = call(c)
    elif c == "note":
        out = call("note", {"text": a.text})
    elif c == "progress":
        out = call("progress", {"pct": a.pct, "message": a.message,
                                **{k: getattr(a, k) for k in ("step", "done", "of") if getattr(a, k) is not None}})
    elif c == "status":
        out = call("status_schema") if sc == "schema" else call("status_data", {"doc": _json_arg(
            a.json, a.file, "It takes the status document, not a text: `hcb status schema` shows it")})
    elif c == "projection":
        out = {"inputs": lambda: call("projection_inputs"), "schema": lambda: call("projection_schema"),
               "report": lambda: call("projection_report", {"doc": _json_arg(a.json, a.file)})}[sc]()
    elif c == "labels":
        out = {"schema": lambda: call("labels_schema"),
               "report": lambda: call("labels_report", {"doc": _json_arg(a.json, a.file)}),
               "deeper": lambda: call("labels_deeper", {"why": a.why})}[sc]()
    elif c == "audit":
        out = {"show": lambda: call("audit_show"),
               "watch": lambda: call("audit_watch", {"measure": a.measure, "scope": a.scope, "when": a.when,
                                                     "do": a.do, "why": a.why, "backstop": a.backstop}),
               "unwatch": lambda: call("audit_unwatch", {"id": a.id})}[sc]()
    elif c == "investigate":
        out = call("investigate_schema") if sc == "schema" else \
            call("investigate_report", {"doc": _json_arg(a.json, a.file)})
    elif c == "item-investigation":
        out = call("item_investigation_context") if sc == "context" else \
            call("item_investigation_report", {"doc": _json_arg(a.json, a.file)})
    elif c == "applicability":
        out = call("applicability_schema") if sc == "schema" else \
            call("applicability_report", {"check": a.check, "doc": _json_arg(a.json, a.file)})
    elif c == "scheme":
        out = call("scheme_schema") if sc == "schema" else \
            call("scheme_report", {"doc": _json_arg(a.json, a.file), "why": a.why})
    elif c == "instrument":
        out = instrument_call(a)
    elif c == "costs":
        out = costs_call(a)
    elif c == "recon":
        out = recon_call(a)
    elif c == "risk":
        out = risk_call(a)
    elif c == "exit":
        out = exit_call(a)
    elif c == "process":
        out = process_call(a)
    elif c == "embed":
        out = call("embed", {"in": os.path.abspath(a.src), "out": os.path.abspath(a.out), "model": a.model,
                             "input_type": a.input_type, "dimensions": a.dimensions})
    elif c == "text":
        out = call("text_kit")
    elif c == "change":
        out = call("change_show") if sc == "show" else \
            call("change_report", {"doc": _json_arg(a.json, a.file), "stage": a.stage})
    elif c == "collector":
        out = {"add": lambda: call("collector_add", {"name": a.name, "cmd": a.command, "every": a.every,
                                                     "timeout": a.timeout, "mem": a.mem}),
               "list": lambda: call("collector_list"), "run": lambda: collector_run(a),
               "remove": lambda: call("collector_remove", {"name": a.name})}[sc]()
    elif c == "ram":
        if sc == "run":
            sys.exit(ram_run(a))
        out = call("ram_status")
    elif c == "checklist":
        if sc == "add" and a.title_file == "-" and a.body_file == "-":
            print("hcb: only one of --title-file and --body-file can read stdin", file=sys.stderr)
            sys.exit(2)
        from .schemas import TASK_TEXT_MAX, TASK_TITLE_MAX
        out = {"add": lambda: call("checklist_add", {"title": _text(a.title, a.title_file, "title", required=True,
                                                                    most=TASK_TITLE_MAX),
                                                     "body": _text(a.body, a.body_file, "body", most=TASK_TEXT_MAX),
                                                     "links": a.link,
                                                     "category": a.category, "owner": a.owner,
                                                     **({"menu": a.menu} if a.menu else {}),
                                                     **({"portfolio": a.portfolio} if a.portfolio is not None else {}),
                                                     **({"upcoming": a.upcoming} if a.upcoming else {})}),
               "done": lambda: call("checklist_done", {"id": a.id}), "list": lambda: call("checklist_list")}[sc]()
    elif c == "ask":
        if a.text_file == "-" and a.context_file == "-":
            print("hcb: only one of --text-file and --context-file can read stdin", file=sys.stderr)
            sys.exit(2)
        from .schemas import TASK_TEXT_MAX, TASK_TITLE_MAX
        body = {"question": _text(a.question, a.text_file, "question", required=True, most=TASK_TITLE_MAX),
                "options": a.option, "context": _text(a.context, a.context_file, "context", most=TASK_TEXT_MAX),
                "links": a.link, "menu": a.menu,
                "portfolio": a.portfolio, **({"holds": a.holds} if a.holds else {}),
                **({"outcomes": True} if a.outcomes else {}),
                **({"applicability": True} if a.applicability else {}),
                **({"proposal": a.proposal} if a.proposal else {}),
                **({"upcoming": a.upcoming} if a.upcoming else {}),
                **({"access": a.access} if a.access else {})}
        if a.vault or a.kind or a.url or a.replace:
            body.update(vault=a.vault, kind=a.kind, url=a.url, **({"replace": True} if a.replace else {}))
        out = call("ask", body)
    elif c in ("plan", "task"):
        sc = sc if c == "plan" else a.sub2
        prefix = "plan" if c == "plan" else "upcoming"
        fields = {k: getattr(a, k) for k in ("id", "title", "when", "duration", "why", "state", "menu", "portfolio")
                  if getattr(a, k, None) not in (None, "")}
        out = call(f"{prefix}_{sc}", fields)
    elif c == "answers":
        out = call("answers")
    elif c == "history":
        if a.sub == "check":
            out = call("history_check")
        elif a.sub == "investigate":
            out = call("history_investigate", {"verdict": a.verdict, "summary": a.summary})
        else:
            out = call("history_rules")
    elif c == "groups":
        if sc == "show":
            out = call("groups_show")
        elif a.key or a.decision or a.why:
            if a.file or a.json or not (a.key and a.decision and a.why):
                print("hcb: `hcb groups review` takes --key K (repeatable) --decision D --why \"…\", or --file / "
                      "--json with a list of {keys, decision, why}", file=sys.stderr)
                sys.exit(2)
            out = call("groups_review", {"decisions": [{"keys": a.key, "decision": a.decision, "why": a.why}]})
        else:
            doc = _json_arg(a.json, a.file)
            out = call("groups_review", {"decisions": doc.get("decisions") if isinstance(doc, dict) else doc})
    elif c == "goods":
        if a.sub == "tables":
            doc = _loads(_read(a.doc[1:] or "-") if a.doc.startswith("@") else a.doc, "goods tables")
            out = call("goods_tables", {"tables": doc})
        elif a.sub == "explain":
            out = call("goods_explain", {"id": a.id, "why": a.why})
        else:
            out = call("goods_check" if a.sub == "check" else "goods")
    elif c == "forecast":
        out = call("forecast", {"file": a.file, "target": a.target, "ask": a.ask, "rows": a.rows,
                                "by": [v.strip() for v in (a.by or "").split(",") if v.strip()],
                                "where": dict(kv.split("=", 1) for kv in a.where if "=" in kv)})
        rows, cols = out.pop("rows", []), out.pop("columns", [])
        if a.out:
            import csv
            with open(a.out, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(cols)
                w.writerows(rows)
            out["written"] = a.out
        elif a.ask:
            out["rows"] = [dict(zip(cols, r)) for r in rows[:50]]
            if len(rows) > 50:
                out["more"] = f"{len(rows) - 50:,} more rows: --out FILE.csv writes them all"
    elif c == "notes":
        out = call("notes", {"recent": True}) if a.recent else call("notes")
    elif c == "vault":
        out = {"list": lambda: call("vault_list"), "get": lambda: call("vault_get", {"name": a.name, "field": a.field, **(
            {"refused": a.refused} if getattr(a, "refused", None) else {})}),
               "request": lambda: call("vault_request", {"name": a.name, "why": a.why, "url": a.url,
                                                         "kind": a.kind, **({"replace": True} if a.replace else {})})
               }[sc]()
        if sc == "get" and a.field:
            v = out.get("value", "")
            print(json.dumps(v) if a.field == "headers" and isinstance(v, dict) else v)
            _notices(out)
            return
    elif c == "web":
        out = call("web_search", {"q": a.q, "n": a.n}) if sc == "search" else call("web_fetch", {"url": a.url, "raw": a.raw})
    elif c == "rights":
        if sc == "list":
            out = call("rights_list", {"id": a.id, "site": a.site})
        elif sc == "request":
            out = call("rights_request", {"fields": _rights_fields(a), "why": a.why, "more": a.more})
        else:
            quotes = dict(q.split("=", 1) for q in a.quote if "=" in q)
            out = call("rights_draft", {"fields": _rights_fields(a), "id": a.id,
                                        "quotes": {k.strip().replace("-", "_"): v.strip() for k, v in quotes.items()},
                                        **({"proof": {"path": a.proof}} if a.proof else {})})
    elif c == "image":
        ids = getattr(a, "id", None)
        if sc == "fetch":
            items = [{"url": u} for u in a.url] + (_image_list(a.file) if a.file else [])
            out = call("image_fetch", {"urls": items, "page": a.page})
        elif sc == "wait":
            out = browser_wait({"ids": ids}, cmd="image_wait")
        elif sc in ("status", "check", "reject", "prepare"):
            out = call(f"image_{sc}", {"ids": ids, **({"why": a.why} if sc == "reject" else {}),
                                       **({k: v for k in ("venue", "side", "square", "min", "max_mb") if (v := getattr(a, k)) is not None}
                                          if sc in ("check", "prepare") else {})})
        elif sc in ("create", "edit", "cutout"):
            body = {k: v for k in ("prompt", "template", "size", "aspect", "model", "brand", "venue", "unit", "alt", "shadow",
                                   "again", "dry") if (v := getattr(a, k, None))}
            if sc == "create":
                body.update({k: v for k, v in (("refs", a.ref), ("items", _image_orders(a.file) if a.file else None)) if v})
            else:
                body["ids"] = ids
            out = call(f"image_{sc}", body)
        elif sc == "pictures":
            out = call("image_pictures", {"url": a.url})
        elif sc == "add":
            out = call("image_add", {"paths": a.path, "real": a.real, "unit": a.unit, "alt": a.alt})
        elif sc == "list":
            out = call("image_list", {"state": a.state, "kind": a.kind, "site": a.site, "n": a.n, "before": a.before})
        else:
            out = call("image_show", {"id": ids})
    elif c == "listing":
        if sc == "set":
            out = _listing_set(a)
        elif sc == "online":
            out = call("listing_online", {k: v for k in ("url", "id", "state", "title", "say", "tell", "campaign", "spent", "ends")
                                          if (v := getattr(a, k)) is not None})
        elif sc == "list":
            out = call("listing_list", {k: getattr(a, k) for k in ("missing", "state", "venue", "q", "n", "before", "skip")})
        else:
            out = call(f"listing_{sc}", {"key": a.key, "ids": a.id, "venue": a.venue, "unit": a.unit})
    elif c == "source":
        out = call("source_text", {"url": a.url})
    elif c == "datagw":
        params = dict(kv.split("=", 1) for kv in a.param if "=" in kv)
        out = call("datagw", {"path": a.path, "params": params})
    elif c == "browser":
        if sc == "open" and not a.url and a.portfolio is None and not getattr(a, "maillink", None):
            print("hcb: browser open needs a URL, --portfolio ID or --maillink NAME", file=sys.stderr)
            sys.exit(2)
        if getattr(a, "maillink", None) and (a.url or a.portfolio is not None):
            print("hcb: browser open --maillink NAME opens the link the app read: no URL and no --portfolio with it",
                  file=sys.stderr)
            sys.exit(2)
        if getattr(a, "words", None) is not None:
            a.text = a.words
        if getattr(a, "mailcode", None) and (a.text is not None or a.vault):
            print("hcb: --mailcode NAME types the code the app reads from the mailbox: no TEXT and no --vault with it",
                  file=sys.stderr)
            sys.exit(2)
        if getattr(a, "textcode", None) and (a.text is not None or a.vault or a.mailcode):
            print("hcb: --textcode PHONE types the code the app reads from the forwarded text: no TEXT, no --vault and no "
                  "--mailcode with it", file=sys.stderr)
            sys.exit(2)
        if getattr(a, "recipe", None) and not (getattr(a, "mailcode", None) or getattr(a, "maillink", None)
                                               or getattr(a, "textcode", None)):
            print("hcb: --recipe R goes with --mailcode NAME or --maillink NAME (its e-mail step), or with --textcode PHONE",
                  file=sys.stderr)
            sys.exit(2)
        if getattr(a, "step", None) is not None and not getattr(a, "recipe", None):
            print("hcb: --step N goes with --recipe R (the number of R's e-mail step)", file=sys.stderr)
            sys.exit(2)
        args = {k: getattr(a, k) for k in ("url", "full", "selector", "text", "key", "js", "x", "y", "double", "right",
                                           "dy", "dx", "i", "reason", "vault", "field", "timeout", "portfolio",
                                           "mailcode", "maillink", "wait", "recipe", "step", "value")
                if hasattr(a, k)}
        if sc == "upload":
            ids = [x for v in a.image or [] for x in v.split(",") if x]
            if [bool(ids), bool(a.doc), bool(a.file)].count(True) != 1 or not all(x.isdigit() for x in ids):
                p.error("browser upload: --image ID…, the numbers of pictures, or --file FOLDER/PATH… (a registration's own "
                        "robot: --doc KIND)")
            a.image = [int(x) for x in ids] or None
        for k in ("textcode", "like", "fact", "answer", "doc", "image", "file", "folder", "path", "value_of"):
            if getattr(a, k, None) is not None:
                args[k] = getattr(a, k)
        if getattr(a, "signin", False):
            args["signin"] = True
        if sc == "handoff" and args.get("vault") is None:
            args.pop("vault", None)
        if sc == "link":
            args = {"site": a.site or "", "reason": a.reason or "", **({"rate_limited": True} if a.rate_limited
                                                                        else {})}
        if hasattr(a, "from_"):
            args["from"] = a.from_
        if sc == "select" and not (a.value or a.fact or a.answer is not None):
            p.error("browser select: --value TEXT")
        out = browser_wait({"cmd": sc, "args": args})
    elif c == "register":
        out = browser_wait({"op": sc, "args": _register_args(sc, a)}, cmd="register")
    elif c == "connect":
        out = browser_wait({"op": sc, "args": _connect_args(sc, a)}, cmd="connect")
    elif c == "login":
        if sc == "show":
            out = call("login_show", {"site": a.site})
        elif sc == "probe":
            out = browser_wait({"url": a.url}, cmd="login_probe")
        elif sc == "verify":
            out = browser_wait({"recipe": a.recipe}, cmd="login_verify", keep=("run",))
        elif sc == "run":
            out = browser_wait({"recipe": a.recipe}, cmd="login_run", keep=("run",))
        else:
            try:
                steps = json.loads(a.steps)
            except ValueError as e:
                print(f"hcb: --steps is a JSON list of steps (`hcb login probe` → suggest): {e}", file=sys.stderr)
                sys.exit(2)
            out = call("login_propose", {"site": a.site, "steps": steps, "name": a.name, "update": a.update,
                                          **({"whole": True} if a.whole else {})})
    elif c == "p34" and sc == "refit-held":
        out = call("p34_refit_held", {"model": a.model, "dry_run": a.dry_run})
        print("\n".join(str(x) for x in out.get("lines") or []))
        return
    elif c == "p34":
        out = {"validate": lambda: p34_wait("p34_validate", None, "P34 /validate"),
               "fit": lambda: p34_wait("p34_fit", {"model": a.model, "mock": a.mock,
                                                   "confidence_correction": a.confidence}, "the P34 fit"),
               "status": lambda: call("p34_status", {"session": a.session}),
               "result": lambda: call("p34_result", {"session": a.session}),
               "credits": lambda: call("p34_credits"), "models": lambda: call("p34_models"),
               "diagnose": lambda: call("p34_diagnose", {"session": a.session, "side": a.side, "explain": a.explain}),
               "budget": lambda: call("p34_budget", {"action": a.action, "what": a.what, "updates": a.updates,
                                                      "minutes": a.minutes, "why": a.why,
                                                      "from_description": a.from_description}),
               "columns": lambda: call("p34_columns", {"action": a.action, "file": a.file, "columns": [
                   v.strip() for v in (a.columns or "").split(",") if v.strip()]}),
               "context": lambda: call("p34_context", {"action": a.action, "why": a.why})}[sc]()
    elif c == "trade":
        if sc == "propose":
            lines = _json_arg(a.json, a.file)
            doc = lines if isinstance(lines, dict) else {}
            if isinstance(lines, dict):
                lines = lines.get("lines", lines)
            body = {"fit": a.fit, "lines": lines, "checkout_url": a.checkout_url, "cart_url": a.cart_url,
                    "note": a.note, "title": a.title, "valid_until": a.valid_until or doc.get("valid_until")}
            if doc.get("excluded") is not None:
                body["excluded"] = doc["excluded"]
            if a.test:
                body["test"] = True
            out = call("trade_propose", body)
        elif sc == "commit":
            out = call("trade_commit", {"id": a.id, "size": a.size,
                                        **({"paid_in_browser": True} if a.paid_in_browser else {})})
        elif sc == "pay-check":
            out = call("trade_pay_check", {"id": a.id})
        elif sc == "size":
            out = call("trade_size", {"id": a.id})
        elif sc == "cart":
            out = call("trade_cart", {"id": a.id, "size": a.size, "checkout_url": a.checkout_url,
                                      "cart_url": a.cart_url, "member_picks": a.member_picks, "note": a.note,
                                      "valid_until": a.valid_until, **({"in_browser": True} if a.in_browser else {}),
                                      **({"held_out": True} if a.held_out else {}),
                                      **({"availability": _loads(_read(a.availability), a.availability)}
                                         if a.availability is not None else {})})
        elif sc == "monitor":
            out = call("portfolio_monitor", {"id": a.id, "mode": a.mode, "monitor": a.monitor, "question": a.question,
                                             "note": a.note})
        elif sc == "status":
            out = call("portfolio_status", {"id": a.id, "status": a.status, "note": a.note,
                                            "realized_pnl": a.realized_pnl})
        else:
            out = call("trade_list")
    elif c == "position":
        if sc == "upsert":
            doc = _json_arg(a.json, a.file)
            if isinstance(doc, dict) and isinstance(doc.get("positions"), list):
                doc = doc["positions"]
            out = call("position_upsert", {**({"positions": doc} if isinstance(doc, list) else {"position": doc}),
                                           "source": a.source, "complete": a.complete, "allow_empty": a.allow_empty,
                                           "allow_mass_close": a.allow_mass_close, "note": a.note})
        elif sc == "source":
            out = call("position_source_add", {"name": a.name, "kind": a.kind, "location": a.location,
                                               "about": a.about})
        else:
            out = call("position_list")
    elif c == "menu":
        if sc == "show":
            out = call("menu_show")
        elif sc == "list":
            out = call("menu_list", {"n": a.n})
        elif sc == "phase":
            out = call("menu_phase", {"phase": a.phase, "rows": a.rows, "note": a.note})
        elif sc == "ready":
            out = call("menu_ready", {"model": a.model, "confidence_correction": a.confidence,
                                      "valid_until": a.valid_until, "why": a.why})
        else:
            out = call({"no-trade": "menu_no_trade", "fail": "menu_fail", "reassemble": "menu_reassemble"}[sc],
                       {"reason": a.reason, **({"retry_at": a.retry_at} if getattr(a, "retry_at", None) else {})})
    elif c == "line-item":
        out = call("line_item_set", {"text": _read(a.file), "why": a.why})
    elif c == "schedule":
        out = call("schedule_show") if sc == "show" else \
            call("schedule_set", {"doc": _json_arg(a.json, a.file), "note": a.note})
    elif c == "data":
        out = call("data_versions", {"n": a.n}) if sc == "versions" else call("data_storage", {}) \
            if sc == "storage" else call("data_version", {"note": a.note})
    elif c == "cleanup":
        out = call("cleanup_delete", {"paths": a.paths, "why": a.why})
    elif c == "watch":
        out = call("watch", {"every": a.every} if a.every else {})
    elif c == "monitor":
        out = {"add": lambda: call("monitor_add", {"name": a.name, "kind": a.kind, "every": a.every,
                                                   "script": a.script, "prompt": a.prompt}),
               "verify": lambda: collector_run(a, monitor=True),
               "list": lambda: call("monitor_list"), "remove": lambda: call("monitor_remove", {"name": a.name})}[sc]()
    elif c == "estimate":
        out = {"due": lambda: _estimate_due(a.cursor, a.all),
               "report": lambda: call("estimate_report", {"report": _json_arg(a.json, a.file)}),
               "script": lambda: call("estimate_script", {"path": a.path, "every": a.every}),
               "engine": lambda: call("estimate_engine", {"record": a.record})}[sc]()
    elif c == "cadence":
        out = call("cadence_recommend", {"every": a.every, "why": a.why})
    elif c == "funnel":
        out = call("funnel_report", {"universe": a.universe, "prefiltered": a.prefiltered, "scored": a.scored,
                                     "selected": a.selected, "reasons": _loads(a.reasons, "--reasons")})
    elif c == "description":
        out = call("description_send", {"why": a.why}) if sc == "send" else \
            call("description_propose", {"text": _read(a.file), "why": a.why})
    elif c == "param":
        out = call("param_set", {"name": a.name, "value": a.value, "why": a.why})
    elif c == "memory":
        out = call("memory_add", {"text": a.text}) if sc == "add" else call("memory_show")
        if sc == "show":
            print(out.get("text", ""))
            _notices(out)
            return
    elif c == "skill":
        out = call("skill_write", {"name": a.name, "text": _read(a.file)}) if sc == "write" \
            else call("skill_list")
    elif c == "subtask":
        out = call("subtask_spawn", {"role": a.role, "title": a.title, "prompt": a.prompt})
    elif c == "escalate":
        out = call("escalate", {"session": a.session, "summary": a.summary})
    elif c == "ugs":
        if sc == "logs":
            out = call("ugs_logs", {"local": a.local, "n": a.n})
            print(out.get("text", ""))
            _notices(out)
            return
        out = {"catalog": lambda: call("ugs_catalog", {"q": a.q, "group": a.group,
                                                       **({"limit": a.limit} if a.limit else {})}),
               "show": lambda: call("ugs_show", {"id": a.id}),
               "ask": lambda: call("ugs_ask", {"services": a.services, "recommend": a.recommend,
                                               "opinions": a.opinions, "own_key": a.own_key,
                                               "own_key_vault": a.own_key_vault, "kind": a.kind, "use": a.use,
                                               "why": a.why, "omit": a.omit,
                                               **({"replaces": a.replaces} if a.replaces else {})}),
               "replaced": lambda: call("ugs_replaced", {"service": a.id, "items": a.items}),
               "member": lambda: call("ugs_member", {"name": a.name}),
               "call": lambda: call("ugs_call", {"id": a.id, "method": a.method, "path": a.path,
                                                 "json": _loads(a.json, "--json") if a.json else None,
                                                 "params": dict(kv.split("=", 1) for kv in a.param if "=" in kv),
                                                 "max_charge": a.max_charge, "idempotency_key": a.idempotency_key}),
               "spend": lambda: call("ugs_spend"), "mine": lambda: call("ugs_mine"),
               "status": lambda: call("ugs_status", {"local": a.local}),
               "start": lambda: call("ugs_start", {"local": a.local}),
               "stop": lambda: call("ugs_stop", {"local": a.local}),
               "restart": lambda: call("ugs_restart", {"local": a.local}),
               "test": lambda: call("ugs_test", {**_ugs_test_args(a.args),
                                                 "json": _loads(a.json, "--json") if a.json else None,
                                                 **({"as_owner": False} if a.as_caller else {})}),
               "new": lambda: call("ugs_new", {"local": a.local, "template": a.template})}[sc]()
    elif c == "market":
        out = call("market_summary", {"text": _read(a.file), "why": a.why}) if sc == "summary" else \
            call("market_check" if sc == "check" else "market_publish", {"dir": a.dir})
    elif c == "done":
        out = call("done", {"summary": a.summary, "next": a.next})
    elif c == "blocked":
        out = call("blocked", {"reason": a.reason, "explain": a.explain,
                               **({"retry_at": a.retry_at} if a.retry_at else {})})
    else:
        p.error("unknown command")
        return
    print(json.dumps(out, indent=1, default=str, ensure_ascii=False))
    _tell(out)
    if c == "collector" and sc == "run" and isinstance(out, dict) and out.get("gave_up"):
        print(f"\nhcb: collector {a.name} " + (
            f"is still running, started meanwhile ({out['gave_up']}) — how it ended: `hcb collector list`, later."
            if out.get("running") else f"never got its memory ({out['gave_up']}) — it did not run."), file=sys.stderr)
        sys.exit(75)


def _tell(out: object) -> None:
    """What the app asks the robot to do next (`note`) and what it could not link (`warnings`), once more in plain text after the JSON — on stderr, so stdout stays one JSON document a script can parse."""
    if not isinstance(out, dict):
        return
    if isinstance(out.get("note"), str) and out["note"].strip():
        print(f"\n{out['note'].strip()}", file=sys.stderr)
    _notices(out)
    warns = out.get("warnings") if isinstance(out.get("warnings"), list) else []
    warns = [w for w in warns if isinstance(w, str)]
    if warns:
        print("\nWarnings (the report is recorded; fix these in your script):\n" + "\n".join(f"- {w}" for w in warns),
              file=sys.stderr)


def _notices(out: object) -> None:
    if not isinstance(out, dict):
        return
    if isinstance(out.get("ram_notice"), str) and out["ram_notice"].strip():
        print(f"\nMemory (RAM): {out['ram_notice'].strip()}", file=sys.stderr)
    if isinstance(out.get("notes_notice"), str) and out["notes_notice"].strip():
        print(f"\nNotes: {out['notes_notice'].strip()}", file=sys.stderr)
    if isinstance(out.get("answers_notice"), str) and out["answers_notice"].strip():
        print(f"\nAnswers: {out['answers_notice'].strip()}", file=sys.stderr)
    if isinstance(out.get("change_notice"), str) and out["change_notice"].strip():
        print(f"\nBusiness change: {out['change_notice'].strip()}", file=sys.stderr)


if __name__ == "__main__":
    if not __package__:
        sys.path[0] = str(pathlib.Path(__file__).resolve().parents[1])
        __package__ = "bizbuilder"
    main()
