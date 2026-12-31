from __future__ import annotations

import contextlib
import re
import threading
import time
import urllib.parse
from typing import Any

from fastapi import HTTPException

from . import browser, db, events, signin, vault, workflow_schema

SETTLE_S = 10
TABLE = "signin_runs"
db.register_schema("""
CREATE TABLE IF NOT EXISTS signin_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  recipe TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT 'verify',
  run_id TEXT,
  actor TEXT NOT NULL DEFAULT 'member',
  browser TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'running',
  steps TEXT NOT NULL DEFAULT '[]',
  words TEXT NOT NULL DEFAULT '',
  fp TEXT NOT NULL DEFAULT '',
  counted INTEGER NOT NULL DEFAULT 1,
  started_at REAL NOT NULL,
  ended_at REAL
);
CREATE INDEX IF NOT EXISTS signin_runs_recipe ON signin_runs(business_id, recipe, started_at);
CREATE INDEX IF NOT EXISTS signin_runs_status ON signin_runs(status);
""")
db.ensure_column(TABLE, "handoff", "TEXT NOT NULL DEFAULT ''")
db.ensure_column(TABLE, "note", "TEXT NOT NULL DEFAULT ''")
db.ensure_column(TABLE, "settles", "INTEGER NOT NULL DEFAULT 0")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in (TABLE,) if t not in workflow_schema.BUSINESS_TABLES))

TARGETS = ("verify", "own")
STATUSES = ("running", "ok", "failed", "member", "untested", "blocked", "new_step", "lost")
STEP_STATES = ("ok", "failed", "member", "untested", "blocked", "new_step")
POLL_S = 1.0
STEP_WAIT_S = 30.0
STUCK_POLLS = 2
STUCK_SEEN_S = 3.0
MAIL_POLL_S = 10.0
MAIL_WAIT_S = 120.0
LOST_S = 600
CALL_S = 75
RUN_TRIES = 2
RUN_MEMBER_TRIES = 3
LINK_RETRY_S = 30.0
NEAR_S = 60.0
QUEUE_WAIT_S = 20 * 60
TWO_STEP_PATH = re.compile(r"(?i)/(challenge|two-factor|sas|mfa|verify)(/|$)")
SSO_PICKS = 2

WORDS = {
    "verify_button": "Test in a fresh browser",
    "verify_button_cloud": "Test in a fresh cloud browser (about a minute of browser time)",
    "verify_fresh_note": "Testing signs in for real from a new browser — the site may e-mail you about a new sign-in.",
    "verify_for": "Test for",
    "verify_running": "Testing in a fresh browser…",
    "verify_test_link": "Test",
    "verify_test_tip": "Try these sign-in steps for real in a fresh browser — never the business's own",
    "verify_none_ready": "No business in its “Usable by” can use every step now — fix the steps first, then test them",
    "verify_saved_only": "The test uses the steps as saved — save your changes first",
    "progress_step": "Step {n} “{entry}”: {what}",
    "progress_ok": "works",
    "progress_running": "Step {n} …",
    "verify_ok": "Tested in a fresh browser (not the business's): signed in ({n} steps)",
    "verify_ok_one": "Tested in a fresh browser (not the business's): signed in (1 step)",
    "verify_failed": "Tested in a fresh browser (not the business's): step {n} “{entry}” — {why}",
    "verify_gate": "Google refused the test browser — this step cannot be tested here; it is tried when the robot "
                   "signs in",
    "verify_session": "uses this business's own {provider} session — it cannot be tested in a fresh browser; it is "
                      "tried when the robot signs in",
    "verify_sso": "a {provider} sign-in is never typed in a test browser — it is tried when the robot signs in",
    "verify_blocked": "{site} refused the test browser itself (bot protection) — this says nothing about your steps",
    "verify_member": "Steps 1–{n} work; step {m} is yours ({why}) — the robot hands it to you each time",
    "verify_member_first": "Step 1 is yours ({why}) — the robot hands it to you each time",
    "verify_consent": "allow the site on the provider's consent screen",
    "verify_new_step": "{site} asked for a step these steps lack ({found}) — add it in Passwords & Keys",
    "verify_cloud_off": "The fresh cloud browser could not open ({why}) — the steps were not tested",
    "verify_on_member": "{site} opens on your own computer (Browser Link) and refuses HyperC's browsers — these steps "
                        "cannot be tested from here; they are tried when the robot signs in there",
    "verify_step_on_member": "A step signs in at {site}, which opens on your own computer (Browser Link), never in a "
                             "cloud browser — these steps cannot be tested from here; they are tried when the robot "
                             "signs in there",
    "verify_ram": "Not tested now: {why} — test again in a few minutes",
    "verify_lost": "The test stopped before it ended (the app restarted) — test again",
    "verify_archived": "The business was archived or deleted during the test, so the test stopped",
    "verify_error": "the test browser failed ({why})",
    "verify_not_ready": "it cannot be used by “{biz}” now: {why}",
    "verify_creds": "the site did not accept the username and password of “{entry}” — check them in Passwords & Keys",
    "verify_no_field": "the page has no {field} field to type into",
    "verify_no_pw_or_next": "after its button the page asked neither for a password nor for {next} — the site may "
                            "not have accepted the username of “{entry}”: check it in Passwords & Keys",
    "next_wanted": {"email_code": "the next step's mailed code", "sms_code": "the next step's texted code",
                    "totp": "the next step's authenticator code",
                    "email_link": "the next step's “check your e-mail” page"},
    "verify_no_submit": "no sign-in button was found on the page — add the step's button (Advanced)",
    "verify_check": "the page did not show what “done when” says ({what}) within {s} s",
    "verify_still_login": "the site still shows its sign-in page after the last step",
    "verify_timeout": "the next page did not come within {s} s",
    "verify_wrong_site": "the page is on {host}, not {site}",
    "verify_link_off_site": "the mailed link is not on {site} — it was not opened",
    "verify_not_mailbox": "“{entry}” is no mailbox this business may use",
    "verify_not_phone": "“{entry}” is no phone number this business may use",
    "verify_mail_none": "no mail from {site} with a sign-in code arrived in {s} s",
    "verify_gone": "the sign-in steps were deleted or are no longer usable by this business",
    "step_new": "another step",
    "fields": {"identifier": "username", "password": "password", "code": "code"},
    "found": {"code": "a code", "sso": "a “Sign in with …” button", "passkey": "a passkey", "password": "a password",
              "captcha": "a CAPTCHA", "sms": "a text-message code", "wallet": "a wallet"},
    "found_and": " and ",
    "verify_once": "These sign-in steps were tested once since their entries last changed — a robot tests them again "
                   "only after the member changes one of them in Passwords & Keys (`hcb login show` lists the steps)",
    "verify_busy": "A test of sign-in steps for “{biz}” is running already — wait for its result",
    "verify_unusable": "“{name}” is no sign-in steps “{biz}” may use",
    "verify_bot": "HyperC Bot's browser has no sign-in steps to test",
    "verify_not_ready_start": "Not tested: step {n} “{entry}” cannot be used by “{biz}” now: {why} — fix it in "
                              "Passwords & Keys",
    "verify_who": "Only this business's main robot tests its sign-in steps (`hcb login verify NAME`) — never a side "
                  "robot (a diagnosis, a review) or a script",
    "verify_no_name": "`hcb login verify NAME`: NAME is the sign-in steps' name (`hcb login show` lists them)",
    "verify_no_run": "No test of sign-in steps #{run} for this business — run `hcb login verify NAME` again",
    "verify_waiting": "The test of “{name}” runs in a fresh browser ({done} of {n} steps so far) — hcb asks again by "
                      "itself",
    "label_running": "Testing…",
    "label_ok": "Tested: works",
    "label_failed": "Tested: step {n} failed",
    "label_failed_after": "Tested: failed after step {n}",
    "label_untested": "Partly tested (a step cannot be tried in a test browser)",
    "label_blocked": "Not tested: the site refused the test browser",
    "label_member": "Tested up to your step",
    "label_new_step": "Tested: the site asked for another step",
    "label_lost": "Test stopped",
    "label_not_run": "Not tested (the test did not start)",
    "event_ok": "signin: verify of “{name}” — signed in ({n} steps)",
    "event_step": "signin: verify of “{name}” — step {n} {state} ({why})",
    "event_end": "signin: verify of “{name}” — {state} ({why})",
    "review_lost": "A test of sign-in steps was still marked running with no test going on",
    "review_lost_fix": "marked lost (the member tests again)",
    "run_ok": "Signed in with “{name}” in this business's browser ({n} steps)",
    "run_ok_one": "Signed in with “{name}” in this business's browser (1 step)",
    "run_failed": "Signing in with the steps: step {n} “{entry}” — {why}",
    "run_member": "Signing in with the steps: steps 1–{n} done; step {m} is yours ({why}) — handed over",
    "run_member_first": "Signing in with the steps: step 1 is yours ({why}) — handed over",
    "run_new_step": "{site} asked for a step these steps lack ({found}) — the robot proposes it; add it in Passwords & "
                    "Keys",
    "run_blocked": "{site} refused this business's browser (bot protection) — the robot could not sign in",
    "run_error": "the business's browser failed ({why})",
    "run_lost": "The sign-in stopped before it ended (the app restarted)",
    "run_locked": "You took over the browser, so the robot stopped signing in — sign in there yourself",
    "run_consent_reason": "allow {site} on the provider's consent screen — only if that screen names {site}",
    "run_gate": "Google refused this browser — the robot cannot use “Sign in with Google” here",
    "run_no_sso": "the page has no “{provider}” button",
    "run_sso_timeout": "{provider}'s sign-in did not come back to {site} within {s} s",
    "run_sso_wrong_site": "the “{provider}” button is on {host}, not on {site} — it was not clicked",
    "run_sso_not_offered": "{provider}'s account chooser does not offer the account of “{entry}” — it was not clicked",
    "run_sso_choose": "{provider} offers several accounts — choose the one this business signs in with",
    "run_already": "Already signed in to {site} in this business's browser — nothing typed",
    "run_caller_gone": "The robot's run that asked for this sign-in ended, so the sign-in stopped",
    "run_archived": "The business was archived or deleted while it signed in, so the sign-in stopped",
    "run_queue_long": "no browser was free for {s} s",
    "run_totp_no_site": "“{name}” has no site to type its code on — add the site's URL to the entry in Passwords & "
                        "Keys",
    "sso_signed_out": "Google signed this browser out — sign in to Google here once.",
    "sso_signed_out_any": "{provider} signed this browser out — sign in to {provider} here once.",
    "sso_two_step": "{provider} asks for its 2-step check (a code, or a tap on your phone) — do it here once",
    "sso_page_stuck": "{provider} shows a page the sign-in steps cannot answer — finish it here once",
    "run_closed": "it closed, or its cloud session ended",
    "run_who": "Only this business's main robot, or its collector or monitor script, signs in with sign-in steps "
               "(`hcb login run NAME`) — never a side robot (a diagnosis, a review)",
    "run_no_name": "`hcb login run NAME|SITE`: NAME is the sign-in steps' name, SITE a site they are ready for "
                   "(`hcb login show` lists them)",
    "run_none": "No sign-in steps this business may use are ready for “{what}” (`hcb login show` lists them)",
    "run_two": "More than one set of sign-in steps is ready for {site}: {names} — `hcb login run NAME`",
    "run_no_run": "No sign-in run #{run} for this business — run `hcb login run NAME` again",
    "run_busy": "A sign-in with the steps runs already in this business's browser — wait for its result",
    "run_not_ready_start": "Not signed in: step {n} “{entry}” cannot be used by “{biz}” now: {why} — stop and say "
                           "which step it is (the member fixes it in Passwords & Keys)",
    "run_tries": "“{name}” did not get through {n} times in the last 6 hours for this business — the robot tries "
                 "again only after 6 hours or after the member changes one of its entries in Passwords & Keys; hand the sign-in "
                 "over (`hcb browser handoff --reason \"sign in to {site}\" --vault {name}`)",
    "run_tries_member": "“{name}” got to the member's own step {n} times in the last 6 hours for this business (each "
                        "run typed the password and made the site send its code or prompt again) — the robot runs it "
                        "again only after 6 hours or after the member changes one of its entries in Passwords & Keys; "
                        "hand the sign-in over (`hcb browser handoff --reason \"sign in to {site}\" --vault {name}`)",
    "run_robot_busy": "Another robot used this business's browser in the last {m} minutes — `hcb login run` starts "
                      "only when the browser is free (retry_at)",
    "run_waiting": "Signing in with “{name}” in this business's browser ({done} of {n} steps so far) — hcb asks again "
                   "by itself",
    "run_note_ok": "Signed in ({n} steps): go on in the browser (`hcb browser text`).",
    "run_note_failed": "Step {n} failed: {why} — do not run it again in a loop; fix what it says (steps that are wrong: "
                       "`hcb login propose SITE --update NAME --whole --steps …`), or hand the sign-in "
                       "over (`hcb browser handoff --reason \"sign in to {site}\" --vault {name}`)",
    "run_note_member": "The step is the member's and the page is handed over (handoff): end with `hcb blocked --reason "
                       "need_user`.",
    "run_note_locked": "The member drives the browser now: do other work, or end with `hcb blocked --reason need_user`.",
    "run_note_gate": "Google refuses this browser — do not hand a Google sign-in over (the member is refused too); use "
                     "the site's password or e-mailed-code route, else hcb blocked --reason need_user",
    "run_gate_reason": "sign in to Google for {site} (Google refuses a window the robot controls)",
    "run_computer": "Signing in waits for your computer: {why}",
    "computer_why": {
        "member_offline": "it is off or offline",
        "link_paused": "Browser Link is paused there",
        "link_pending": "it asks you whether robots may open the site",
        "link_busy": "it is busy with other businesses",
        "member_front": "a tab of yours is in front of the robot's there",
        "": "it did not connect",
    },
    "run_note_computer": "The sign-in waits for the member's computer, no attempt was used: {why}. Do other work, then "
                         "run `hcb login run` again later — never a paid route instead.",
    "run_note_new_step": "the site asks for a step the recipe lacks — `hcb login probe` (its `suggest`), then `hcb "
                         "login propose {site} --update {name} --steps '<the new step>'`, then hand over",
    "run_note_end": "The sign-in ended “{status}”: {why}",
    "run_note_already": "Already signed in (the sign-in page led to the signed-in site): go on in the browser "
                        "(`hcb browser text`) — no attempt was used.",
    "settled": "Not needed any more: the browser is signed in to the site",
    "event_settled": "Question #{id} put away: the browser is signed in to {site}",
    "robot_settled": "Signed in to {site}: the member's step (Question #{id}) is done and put away. Do not wait for them: go on.",
    "settled_go_on": "The browser is signed in and the question “{title}” was put away: nobody has to do anything there. "
                     "Continue your task.",
    "run_browser_waits": "Your own `hcb login run` signs in in this browser now: the command waits until it is through, or it would "
                         "take the page away from under it",
    "run_unsure": "{site} asks for no sign-in here, and nothing on the page says that this browser is signed in — nothing typed",
    "run_note_unsure": "Nobody knows whether this browser is signed in: the page asks for nothing and shows no sign-out. Look at it "
                       "(`hcb browser text`, `hcb browser shot`). It shows the account: go on. It does not: open the site's sign-in "
                       "page and run `hcb login probe`, or hand it over. No attempt was used.",
    "run_note_caller_gone": "Your run ended while the sign-in ran: it stopped there (no attempt was used).",
    "run_note_archived": "The business was archived or deleted while the sign-in ran: it stopped there (no attempt "
                         "was used). End now.",
    "run_first": "“{recipe}” signs in to {site} without the member: `hcb login run {recipe}` first; hand over only a "
                 "step it reports as the member's",
    "run_first_two": "Sign-in steps {names} sign in to {site} without the member: `hcb login run NAME` with one of "
                     "them first; hand over only a step it reports as the member's",
    "event_run_ok": "signin: “{name}” signed in ({n} steps)",
    "event_run_step": "signin: run of “{name}” — step {n} {state} ({why})",
    "event_run_end": "signin: run of “{name}” — {state} ({why})",
    "event_run_already": "signin: “{name}” — already signed in (nothing typed)",
}


def words(word: str, /, **kw: Any) -> str:
    """WORDS[word] with its {fields} filled in (a word without them as it is)."""
    w = WORDS.get(word, word)
    try:
        return w.format(**kw) if kw and isinstance(w, str) else w
    except (KeyError, IndexError, ValueError):
        return w


class Refused(ValueError):
    pass


class _End(Exception):
    """The run ends here: (status, words) — the steps so far are in the record."""

    def __init__(self, status: str, said: str, *, handoff: bool = True, reason: str = "", note: str = "",
                 counted: bool = True):
        super().__init__(said)
        self.status = status
        self.said = said
        self.handoff = handoff
        self.reason = reason
        self.note = note
        self.counted = counted


_lock = threading.Lock()
_live: dict[int, threading.Thread] = {}


def live(sid: int) -> bool:
    t = _live.get(int(sid))
    return t is not None and t.is_alive()


def _clean(text: Any, bid: str) -> str:
    """A text as a step record, an event or the database may hold it: every stored value, mailed code and link masked (vault.redact, browser._masked — a business's own short codes too)."""
    s = str(text if text is not None else "")
    s = s.split("Call log:", 1)[0].strip()
    return browser._masked(vault.redact(s), bid)[:400]


def _biz(bid: str) -> str:
    return (db.business(bid) or {}).get("name") or bid


def _recipe(bid: str, name: str) -> dict | None:
    rows = signin._rows()
    r = vault.resolve(name, bid, rows)
    row = r.get("row")
    if r.get("via") == "ambiguous" or not row or row.get("kind") != "signin" or signin._bot_only(row):
        return None
    return row if any(x["name"] == row["name"] for x in signin._usable(bid, rows)) else None



def _stopping() -> bool:
    """The app is stopping (codex_runner.SHUTTING_DOWN, set at the stop's signal): no worker call starts a browser worker again after browser.shutdown (bot/web_tools._stopping's rule)."""
    try:
        from . import codex_runner
        return codex_runner.SHUTTING_DOWN.is_set()
    except Exception:
        return False


def _not_stopping(tgt: "Target | None" = None) -> None:
    if _stopping():
        raise _End("lost", WORDS[tgt.word("verify_lost") if tgt is not None else "verify_lost"])


def _not_parked(bid: str) -> None:
    if business_parked(bid):
        raise _End("untested", WORDS["verify_archived"], handoff=False, counted=False)


class Target:
    """Where a run's steps happen."""
    browser = "local"
    own = False

    def __init__(self, bid: str):
        self.bid = bid
        self.opened = False
        self.asked = False

    def open(self) -> None:
        raise NotImplementedError

    def do(self, op: str, **a: Any) -> dict:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def word(self, key: str) -> str:
        return key

    def read(self, entry: str, run_id: str | None) -> dict:
        """The entry a step types from (a verify reads its values in the runner thread, audited `signin verify`)."""
        return vault.get(entry, business_id=self.bid, run_id=run_id, action="signin verify") or {}

    def type_entry(self, sel: str, v: dict, entry: str, field: str, kind: str, host: str | None,
                   guard: dict) -> None:
        text = str(v.get("username") if field == "username" else v.get("secret") or "")
        self.do("fill", selector=sel, text=text, vault_name=v.get("name") or entry, vault_kind=kind,
                expect_host=host, **({"vault_field": field} if kind == "login" else {}), **guard)


class VerifyLocal(Target):
    """A local business's verify: the worker's throwaway headless Chromium (browser.probes[bid])."""
    browser = "local"

    def open(self) -> None:
        _not_stopping()
        _not_parked(self.bid)
        self.asked = True
        browser.call("verify_open", business_id=self.bid, kind="local", timeout=CALL_S)
        self.opened = True

    def do(self, op: str, **a: Any) -> dict:
        _not_stopping()
        _not_parked(self.bid)
        return browser.call("signin_do", business_id=self.bid, op=op, timeout=CALL_S, **a) or {}

    def close(self) -> None:
        if not self.asked or _stopping():
            return
        try:
            browser.call("verify_close", business_id=self.bid, timeout=30)
        except Exception:
            pass


class VerifyCloud(Target):
    browser = "cloud"

    def __init__(self, bid: str, rung: str = "cloud", initiator: str = "member"):
        super().__init__(bid)
        self.rung = rung
        self.initiator = initiator
        self.sid = ""

    def open(self) -> None:
        from . import cloud_browser
        _not_stopping()
        _not_parked(self.bid)
        try:
            sess = cloud_browser.verify_session(self.bid, rung=self.rung, initiator=self.initiator)
        except cloud_browser.CloudUnavailable as e:
            raise _End("untested", words("verify_cloud_off", why=cloud_browser.why_words(e.code))) from None
        self.sid = sess["id"]
        try:
            _not_stopping()
            self.asked = True
            browser.call("verify_open", business_id=self.bid, kind="cloud", sid=sess["id"], cdp_url=sess["cdp_url"],
                         timeout=CALL_S)
        except _End:
            raise
        except Exception as e:
            cloud_browser.verify_stop(self.sid, wait=True)
            raise _End("untested", words("verify_cloud_off", why=cloud_browser.redact(str(e) or type(e).__name__,
                                                                                    sess["cdp_url"]))) from None
        self.opened = True

    def do(self, op: str, **a: Any) -> dict:
        _not_stopping()
        _not_parked(self.bid)
        return browser.call("signin_do", business_id=self.bid, op=op, timeout=CALL_S, **a) or {}

    def close(self) -> None:
        from . import cloud_browser
        if not self.sid:
            return
        if self.asked and not _stopping():
            try:
                browser.call("verify_close", business_id=self.bid, timeout=30)
            except Exception:
                pass
        cloud_browser.verify_stop(self.sid, wait=True)


class VerifyMember(Target):
    browser = "member"

    def __init__(self, bid: str, url: str = ""):
        super().__init__(bid)
        self.url = url

    def open(self) -> None:
        raise _on_member(self.url)


def _on_member(url: str) -> _End:
    return _End("untested", words("verify_on_member", site=browser.site(browser.host_of(url)) or "the site"))


def _http_words(e: HTTPException) -> str:
    """An agent answer's words (its `errors`, else its detail) — what a refused or failed command says."""
    det = e.detail
    if isinstance(det, dict):
        errs = det.get("errors")
        if isinstance(errs, list) and errs:
            return " ".join(str(x) for x in errs)
        return str(det.get("note") or det.get("error") or e.status_code)
    return str(det or e.status_code)


def caller_gone(ctx: dict) -> bool:
    """`hcb login run`'s caller's robot run is no longer queued or running (stopped by the member, its turn ended)."""
    if ctx.get("script") or not ctx.get("run_id"):
        return False
    r = db.q1("SELECT status, kind FROM runs WHERE id=?", (ctx["run_id"],))
    return bool(r) and r.get("kind") != "scheduler" and r.get("status") not in ("queued", "running")


def business_parked(bid: str) -> bool:
    """Business `bid` was deleted or archived (archive.archived): `hcb login run` stops — nothing typed, opened or handed over in its browser (a script's run included: caller_gone never ends one)."""
    from . import archive
    try:
        b = db.business(bid)
    except Exception:
        return False
    return not b or archive.archived(b)


class Own(Target):
    own = True
    WORD_MAP = {"verify_failed": "run_failed", "verify_ok": "run_ok", "verify_ok_one": "run_ok_one",
                "verify_member": "run_member", "verify_member_first": "run_member_first",
                "verify_new_step": "run_new_step", "verify_blocked": "run_blocked", "verify_error": "run_error",
                "verify_lost": "run_lost"}

    def __init__(self, bid: str, ctx: dict, where: str = "local"):
        super().__init__(bid)
        self.ctx = ctx
        self.browser = where
        self.acted = False

    def word(self, key: str) -> str:
        return self.WORD_MAP.get(key, key)

    def alive(self) -> None:
        if business_parked(self.bid):
            raise _End("failed", WORDS["run_archived"], handoff=False, note=WORDS["run_note_archived"],
                       counted=False)
        if caller_gone(self.ctx):
            raise _End("failed", WORDS["run_caller_gone"], handoff=False, note=WORDS["run_note_caller_gone"],
                       counted=False)

    def open(self) -> None:
        _not_stopping(self)
        self.alive()

    def _queued(self, e: Exception, waited: float, fail: type[Exception]) -> float:
        """A queued cloud browser (or a mail not there yet): sleep its retry_after_s here and return the time waited so far — `fail` (with the words) once that would pass QUEUE_WAIT_S in all."""
        det = getattr(e, "detail", None)
        det = det if isinstance(det, dict) else {}
        try:
            from . import cloud_browser
            s = min(max(float(det.get("retry_after_s") or cloud_browser.QUEUE_RETRY_S or 3), 0.05), 30.0)
        except (TypeError, ValueError):
            s = 3.0
        if waited + s > QUEUE_WAIT_S:
            raise fail(_http_words(e) if isinstance(e, HTTPException) and det.get("waiting") == "mail" else
                       words("run_queue_long", s=int(waited))) from None
        time.sleep(s)
        return waited + s

    def _later(self, e: HTTPException, waited: float, fail: type[Exception], again: bool = False) -> float:
        from . import browser_link
        det = e.detail if isinstance(e.detail, dict) else {}
        code = str(det.get("code") or "")
        at = browser_link._ts(det.get("retry_at"))
        ahead = at - time.time() if at else LINK_RETRY_S if code else browser.MEMBER_RETRY_S
        soon = (at if code == "link_failed" else not code and (again or at)) and ahead <= NEAR_S
        if code == "link_busy" or soon:
            s = min(max(ahead, POLL_S), NEAR_S)
            if waited + s <= (QUEUE_WAIT_S if code or at else NEAR_S):
                time.sleep(s)
                return waited + s
        if code or again:
            why = WORDS["computer_why"]
            raise _End("member", words("run_computer", why=why.get(code) or why[""]), handoff=False,
                       note=words("run_note_computer", why=_http_words(e).rstrip(". ")), counted=False) from None
        raise fail(_http_words(e)) from None

    def cmd(self, cmd: str, _with: dict | None = None, **args: Any) -> dict:
        from . import agent_api
        ctx = {**self.ctx, **(_with or {})}
        waited = 0.0
        while True:
            _not_stopping(self)
            self.alive()
            if cmd != "open":
                self.acted = True
            try:
                res = agent_api.browser_cmd(ctx, {"cmd": cmd, "args": args})
            except agent_api.Locked as e:
                det = e.detail if isinstance(e.detail, dict) else {}
                if (det.get("control") or {}).get("who") == "human":
                    raise _End("member", WORDS["run_locked"], handoff=False, note=WORDS["run_note_locked"],
                               counted=False) from None
                raise _StepFail(_http_words(e)) from None
            except (agent_api.BrowserQueued, agent_api.MailWaiting) as e:
                waited = self._queued(e, waited, _StepFail)
                continue
            except agent_api.BrowserTemporary as e:
                waited = self._later(e, waited, _StepFail)
                continue
            except HTTPException as e:
                raise _StepFail(_http_words(e)) from None
            self.opened = True
            return res if isinstance(res, dict) else {}

    def do(self, op: str, **a: Any) -> dict:
        if op == "page_state":
            return self.page_state(a.get("check"))
        if op == "open":
            return self.cmd("open", url=a["url"])
        if op == "click":
            return self.cmd("click", selector=a["selector"])
        raise ValueError(f"no `{op}` on the business's own browser")

    def page_state(self, check: dict | None) -> dict:
        from . import agent_api, cloud_browser
        waited = 0.0
        while True:
            _not_stopping(self)
            self.alive()
            try:
                agent_api._browser_read(self.ctx, self.bid, "signin_probe")
                agent_api._browser_lease(self.ctx, self.bid, "signin_probe", None, False)
                st = browser.call("signin_probe", business_id=self.bid, run_id=self.ctx.get("run_id"), actor="robot",
                                  _robot_cmd="signin_probe", state=True, check=check, signs_in=True, timeout=CALL_S,
                                  _lease_class=cloud_browser.lease_class(self.bid, "robot",
                                                                         script=bool(self.ctx.get("script"))))
            except (browser.HumanInControl, agent_api.Locked):
                raise _End("member", WORDS["run_locked"], handoff=False, note=WORDS["run_note_locked"],
                           counted=False) from None
            except (agent_api.BrowserQueued, cloud_browser.CloudQueued) as e:
                waited = self._queued(e, waited, RuntimeError)
                continue
            except (agent_api.BrowserTemporary, browser.Temporary) as e:
                e_ = e if isinstance(e, HTTPException) else agent_api._worker_wait(e, self.bid)
                waited = self._later(e_, waited, RuntimeError, again=browser.on_member(self.bid))
                continue
            except HTTPException as e:
                raise RuntimeError(_http_words(e)) from None
            st = st if isinstance(st, dict) else {}
            if st.get("open") is False:
                raise RuntimeError(WORDS["run_closed"])
            return st

    def read(self, entry: str, run_id: str | None) -> dict:
        """The entry's name, site, username and whether it has a password — never its value (browser_cmd reads and types that itself, audited `signin run`)."""
        r = vault.resolve(entry, self.bid)
        row = r.get("row")
        if not row or r.get("via") == "ambiguous" or not vault._in_scope(row, self.bid):
            return {}
        return {"name": row["name"], "kind": row.get("kind") or "", "url": row.get("url") or "",
                "username": row.get("username") or "", "has_secret": bool(row.get("secret"))}

    def type_entry(self, sel: str, v: dict, entry: str, field: str, kind: str, host: str | None,
                   guard: dict) -> None:
        self.cmd("type", _with={"_signin_site": host or ""} if kind == "totp" else None, selector=sel,
                 vault=v.get("name") or entry, field="username" if field == "username" else "secret")

    def handoff(self, reason: str, recipe: str) -> dict:
        """The page handed to the member through the hand-off's own helper (agent_api._handoff)."""
        from . import agent_api, browser_logins
        b = self.ctx.get("b") or db.business(self.bid) or {"id": self.bid}
        try:
            login = browser_logins.check_name(recipe)
        except ValueError:
            login = ""
        self.ctx.pop("_settles", None)
        return agent_api._handoff(self.ctx, b, reason, login)


def _cloud_target(bid: str, rung: str = "cloud", actor: str = "member") -> Target:
    """A cloud business's verify: its own profileless cloud session (VerifyCloud)."""
    return VerifyCloud(bid, rung=rung, initiator="robot" if actor == "robot" else "member")


def _theirs(bid: str, url: str | None) -> bool:
    """`url`'s site opens on the member's own computer (cloud_browser.member_place) — also while that computer cannot be reached: offline, or HyperC's relay away."""
    from . import cloud_browser
    place, why = cloud_browser.member_place(bid, url or None)
    return place == cloud_browser.MEMBER or bool(place) and (
        why == "offline" or why == "no_relay" and cloud_browser._link_paired(bid))


def verify_place(bid: str, url: str | None = None, wait: bool = False) -> tuple[str, str]:
    from . import cloud_browser
    try:
        if _theirs(bid, url):
            return ("member" if cloud_browser.walls_here(url) else "local"), "local"
        if cloud_browser.backend_for(bid, wait=wait, url=url or None)[0] != "cloud":
            return "local", "local"
        rung = cloud_browser.rung_for(bid, url or None)[0]
    except Exception:
        return "local", "local"
    return "cloud", (rung if rung in cloud_browser.RUNGS[1:] else "cloud")


def target_for(bid: str, target: str, url: str | None = None, actor: str = "member",
               ctx: dict | None = None) -> Target:
    from . import cloud_browser
    if target == "own":
        if ctx is None or ctx.get("_signin_run") is None:
            raise ValueError("an own run needs its ctx")
        cur = browser.backend_of(bid) or {}
        try:
            where = cur.get("kind") or cloud_browser.backend_for(bid, url=url or None)[0]
        except Exception:
            where = "local"
        return Own(bid, ctx, where if where in ("local", cloud_browser.MEMBER) else "cloud")
    if target != "verify":
        raise ValueError(f"no {target} target here")
    where, rung = verify_place(bid, url, wait=True)
    if where == cloud_browser.MEMBER:
        return VerifyMember(bid, url or "")
    return VerifyLocal(bid) if where == "local" else _cloud_target(bid, rung, actor)



def start(bid: str, recipe: str, *, actor: str = "member", run_id: str | None = None, target: str = "verify",
          ctx: dict | None = None) -> int:
    """Start a verify (or, target `own`, `hcb login run`'s run in the business's own browser — a robot's, with its ctx2) of recipe RECIPE for business `bid` in a daemon thread: its signin_runs id."""
    if target not in TARGETS or (target == "own" and (ctx is None or actor != "robot")):
        raise Refused(f"no {target} run here")
    if not bid or bid in (browser.BOT_BID, "_global"):
        raise Refused(WORDS["verify_bot"])
    biz = _biz(bid)
    row = _recipe(bid, recipe)
    if row is None:
        raise Refused(words("verify_unusable", name=recipe, biz=biz))
    got = signin.steps_for(row, bid)
    for s in got["steps"]:
        if s["state"] not in signin.SCOPE_OK_STATES:
            raise Refused(words("run_not_ready_start" if target == "own" else "verify_not_ready_start", n=s["n"],
                                entry=s["entry"] or signin.step_name(s), biz=biz, why=signin.state_words(s, biz)))
    with _lock:
        if any(live(k) and dict(db.q1(f"SELECT business_id, target FROM {TABLE} WHERE id=?", (k,)) or {}) ==
               {"business_id": bid, "target": target} for k in list(_live)):
            raise Refused(words("run_busy" if target == "own" else "verify_busy", biz=biz))
        t = signin.tries(bid, row["name"], fresh=True)
        if target == "own" and t["n"] >= RUN_TRIES:
            raise Refused(words("run_tries", name=row["name"], n=t["n"], site=signin.recipe_site(row.get("url"))))
        if target == "own" and t["member"] >= RUN_MEMBER_TRIES:
            raise Refused(words("run_tries_member", name=row["name"], n=t["member"],
                                site=signin.recipe_site(row.get("url"))))
        if target == "verify" and actor == "robot" and t["robot"] >= 1:
            raise Refused(WORDS["verify_once"])
        if target == "own":
            run_id = ctx.get("run_id")
        sid = db.insert(TABLE, {"business_id": bid, "recipe": row["name"], "target": target, "run_id": run_id,
                                "actor": "robot" if actor == "robot" else "member", "status": "running",
                                "steps": "[]", "fp": t["fp"], "started_at": time.time()})
        rctx = {**ctx, "_signin_run": sid, "actor": "robot"} if target == "own" else {"run_id": run_id, "actor": actor}
        th = threading.Thread(target=run, args=(bid, row["name"], target, sid, rctx),
                              daemon=True, name=f"signin-{target}-{sid}")
        _live[sid] = th
        th.start()
    return sid


def _save(sid: int, steps: list[dict], **fields: Any) -> None:
    db.update(TABLE, "id", sid, {"steps": db.jdump(steps), **fields})


def get(sid: Any) -> dict | None:
    """One run as the page polls it: {id, business_id, recipe, target, status, steps, words, label, running, started_at, ended_at} — names, states and words only."""
    try:
        r = db.q1(f"SELECT * FROM {TABLE} WHERE id=?", (int(sid),))
    except (TypeError, ValueError):
        return None
    if not r:
        return None
    r = _settle(r)
    return {"id": r["id"], "business_id": r["business_id"], "recipe": r["recipe"], "target": r["target"],
            "browser": r["browser"], "actor": r["actor"], "status": r["status"],
            "steps": db.jload(r["steps"], []) or [], "words": r["words"], "label": verify_label(r),
            "shown": shown_status(r), "running": r["status"] == "running", "started_at": r["started_at"],
            "ended_at": r["ended_at"], "run_id": r.get("run_id"),
            "note": r.get("note") or "", "handoff": db.jload(r.get("handoff"), None) if r.get("handoff") else None}


def _lose(sid: int, now: float) -> None:
    """A `running` row nobody runs: `lost` — and no attempt (`counted` 0: the robot may test again)."""
    db.x(f"UPDATE {TABLE} SET status='lost', words=CASE WHEN target='own' THEN ? ELSE ? END, counted=0, ended_at=? "
         "WHERE id=? AND status='running'", (WORDS["run_lost"], WORDS["verify_lost"], now, sid))


def _settle(r: dict) -> dict:
    if r.get("status") != "running":
        return r
    with _lock:
        if live(r["id"]):
            return r
        _lose(r["id"], time.time())
    return db.q1(f"SELECT * FROM {TABLE} WHERE id=?", (r["id"],)) or r


def shown_status(r: dict | None) -> str:
    st = (r or {}).get("status") or ""
    if st not in ("failed", "untested"):
        return st
    steps = r["steps"] if isinstance(r.get("steps"), list) else (db.jload(r.get("steps"), []) or [])
    return st if steps else "not_run"


def last_verify(recipe: str, bid: str | None = None) -> dict | None:
    """The newest verify of RECIPE (for business `bid`, else any): get()'s view, or None."""
    sql = f"SELECT id FROM {TABLE} WHERE recipe=? AND target='verify'" + (" AND business_id=?" if bid else "")
    r = db.q1(sql + " ORDER BY id DESC LIMIT 1", (recipe, bid) if bid else (recipe,))
    return get(r["id"]) if r else None


def verify_label(r: dict | None) -> str:
    """The Vault table's words for a run: `untested`/`blocked` as such, never as failed."""
    if not r:
        return ""
    st = shown_status(r)
    if st == "failed":
        steps = r["steps"] if isinstance(r.get("steps"), list) else (db.jload(r.get("steps"), []) or [])
        bad = next((s for s in steps if s.get("state") == "failed"), None)
        if bad:
            return words("label_failed", n=bad["n"])
        return words("label_failed_after", n=max((s.get("n") or 0) for s in steps)) if steps else \
            WORDS["label_not_run"]
    return WORDS.get(f"label_{st}", "")



def run(bid: str, recipe: str, target: str, sid: int, ctx: dict) -> None:
    """The runner thread's body (`start`): the steps, then the record and one console line."""
    steps: list[dict] = []
    status, said, counted = "failed", "", 1
    tgt: Target | None = None
    end: _End | None = None
    handed: dict = {}
    try:
        if target != "own":
            try:
                from . import ram
                kind, why = ram.robot_start_hold()
            except Exception:
                kind, why = "", ""
            if kind:
                counted = 0
                raise _End("failed", words("verify_ram", why=why or kind))
        r0 = _recipe(bid, recipe)
        tgt = target_for(bid, target, str((r0 or {}).get("url") or ""), str(ctx.get("actor") or "member"),
                         **({"ctx": ctx} if target == "own" else {}))
        _save(sid, steps, browser=tgt.browser)
        status, said = _steps(bid, recipe, tgt, sid, ctx, steps)
    except _End as e:
        status, said, end = e.status, e.said, e
    except Exception as e:
        status, said = "failed", words("run_error" if target == "own" else "verify_error",
                                       why=_clean(str(e) or type(e).__name__, bid))
    finally:
        if tgt is not None:
            try:
                tgt.close()
            except Exception:
                pass
        note = ""
        if tgt is not None and not isinstance(tgt, Own) and status != "ok" and business_parked(bid):
            status, said, end = "untested", WORDS["verify_archived"], \
                _End("untested", WORDS["verify_archived"], handoff=False, counted=False)
        if isinstance(tgt, Own):
            if status == "member" and (end is None or end.handoff) and business_parked(bid):
                status, said, end = "failed", WORDS["run_archived"], \
                    _End("failed", WORDS["run_archived"], handoff=False, note=WORDS["run_note_archived"],
                         counted=False)
            if status == "member" and (end is None or end.handoff) and caller_gone(ctx):
                status, said, end = "failed", WORDS["run_caller_gone"], \
                    _End("failed", WORDS["run_caller_gone"], handoff=False, note=WORDS["run_note_caller_gone"],
                         counted=False)
            if status == "member" and (end is None or end.handoff):
                try:
                    handed = tgt.handoff((end.reason if end is not None else "") or said, recipe)
                except Exception as e:
                    det = e.detail if isinstance(e, HTTPException) else None
                    note = _clean(_http_words(e) if det is not None else (str(e) or type(e).__name__), bid)
            note = note or _run_note(bid, recipe, status, said, steps, end)
        if tgt is None or not tgt.opened or status == "lost" or (end is not None and not end.counted) or \
                shown_status({"status": status, "steps": steps}) == "not_run":
            counted = 0
        if isinstance(tgt, Own) and status == "member" and not tgt.acted:
            counted = 0
        said = _clean(said, bid)
        extra = {"note": _clean(note, bid) if note else "",
                 "settles": int(tgt.ctx.get("_settles") or 0) if handed else 0,
                 "handoff": db.jdump({k: handed.get(k) for k in ("id", "handed", "deferred", "note")}) if handed
                 else ""} if isinstance(tgt, Own) else {}
        try:
            _save(sid, steps, status=status if status in STATUSES else "failed", words=said, counted=counted,
                  ended_at=time.time(), **extra)
        except Exception as e:
            print(f"[signin] {target} {sid} not recorded: {type(e).__name__}", flush=True)
        try:
            if db.business(bid):
                _event(bid, recipe, status, said, steps, ctx, own=target == "own")
        except Exception:
            pass
        with _lock:
            _live.pop(sid, None)


def _run_note(bid: str, recipe: str, status: str, said: str, steps: list[dict], end: _End | None) -> str:
    """`hcb login run`'s words for the robot at its end (the reply's `note`)."""
    if end is not None and end.note:
        return end.note
    site = signin.recipe_site((_recipe(bid, recipe) or {}).get("url")) or "the site"
    if status == "ok":
        return words("run_note_ok", n=len(steps))
    if status == "member":
        return WORDS["run_note_member"]
    if status == "new_step":
        return words("run_note_new_step", site=site, name=recipe)
    bad = next((s for s in steps if s.get("state") == "failed"), None)
    if status == "failed" and bad is not None:
        return words("run_note_failed", n=bad["n"], why=bad.get("error") or said, site=site, name=recipe)
    return words("run_note_end", status=status, why=said)


def _event(bid: str, recipe: str, status: str, said: str, steps: list[dict], ctx: dict, own: bool = False) -> None:
    bad = next((s for s in steps if s.get("state") not in ("ok",)), None)
    pre = "event_run" if own else "event"
    if status == "ok":
        text = words(f"{pre}_ok", name=recipe, n=len(steps))
    elif bad is not None:
        text = words(f"{pre}_step", name=recipe, n=bad["n"], state=bad.get("state"),
                     why=(bad.get("error") or bad.get("words") or "")[:160])
    else:
        text = words(f"{pre}_end", name=recipe, state=status, why=said[:160])
    if own and status == "ok" and not steps:
        text = words("event_run_already", name=recipe)
    events.emit("supervisor", vault.redact(text), business_id=bid, run_id=ctx.get("run_id"))
    events.state(bid, "vault")
    events.state(bid, "tasks")


CODE_TYPES = ("email_code", "sms_code", "totp")


def _found_new(st: dict, expect: str) -> list[str]:
    p = st.get("probe") or {}
    if p.get("password") or p.get("identifier"):
        return []
    out = []
    if p.get("code") and expect not in CODE_TYPES:
        out.append("code")
    if p.get("sso") and expect != "sso":
        out.append("sso")
    if p.get("passkey") and expect != "member_step":
        out.append("passkey")
    return out


def _found_words(found: list[str]) -> str:
    return WORDS["found_and"].join(WORDS["found"].get(k, k) for k in found)


def _fits(typ: str, st: dict) -> bool:
    """Whether the page is where step type `typ` begins."""
    p = st.get("probe") or {}
    if typ == "credentials":
        return bool(p.get("identifier") or p.get("password"))
    if typ in CODE_TYPES:
        return bool(p.get("code"))
    if typ == "sso":
        return bool(p.get("sso"))
    return True


def _check_ok(check: dict, st: dict) -> bool:
    (k, v), = check.items()
    if k == "host":
        return st.get("host") == v
    if k == "path":
        p, want = (st.get("path") or "/").rstrip("/") or "/", v.rstrip("/") or "/"
        return p == want or (want != "/" and p.startswith(want + "/"))
    return bool(st.get(k))


def _done(st: dict) -> bool:
    p = st.get("probe") or {}
    return not st.get("login_like") and not st.get("password") and not p.get("code")


def _signed_in(st: dict, rsite: str) -> bool:
    p = st.get("probe") or {}
    return bool(rsite) and browser.same_site(st.get("host"), rsite) and _done(st) and not st.get("consent") and \
        not st.get("gate") and not st.get("wall") and \
        not any(p.get(k) for k in ("identifier", "password", "code", "sso", "passkey"))


def _proves(st: dict) -> bool:
    return bool((st.get("probe") or {}).get("signouts"))


def _offers_signin(st: dict, url: str = "") -> bool:
    p = st.get("probe") or {}
    if p.get("offers"):
        return True
    if (p.get("loose") or p.get("links") or p.get("buttons")) and not p.get("signouts"):
        return True
    try:
        u = urllib.parse.urlsplit(str(url or ""))
        want = (u.path or "/").rstrip("/") or "/"
    except ValueError:
        return False
    host = browser.host_of(url)
    if not host or want == "/":
        return False
    for href in p.get("links") or []:
        try:
            h = urllib.parse.urlsplit(str(href or ""))
        except ValueError:
            continue
        if browser.same_site(browser.host_of(str(href)), host) and ((h.path or "/").rstrip("/") or "/") == want:
            return True
    return False


def _signin_link(st: dict, url: str = "") -> str:
    p = st.get("probe") or {}
    if p.get("signouts") or any(p.get(k) for k in ("identifier", "password", "code", "sso", "passkey")):
        return ""
    at = {re.sub(r"[?#].*$", "", x).rstrip("/"): x for x in p.get("offer_links") or [] if isinstance(x, str)}
    if len(at) != 1:
        return ""
    (page, href), = at.items()
    host = browser.host_of(href)
    here = str(st.get("host") or "")
    if not re.match(r"https?://" if re.match(r"http://", url, re.I) else r"https://", href, re.I) or not browser.same_site(host, here) or \
            (host, urllib.parse.urlsplit(page).path) == (here, str(st.get("path") or "/").rstrip("/")):
        return ""
    return href


def _left_signin(st: dict, url: str) -> bool:
    """The page is no longer at the recipe's sign-in address `url`: the site redirected away from its sign-in page — its PATH differs (the page state carries no query or fragment)."""
    want_host = browser.host_of(url)
    try:
        want_path = (urllib.parse.urlsplit(url).path or "/").rstrip("/") or "/"
    except ValueError:
        want_path = "/"
    path = (st.get("path") or "/").rstrip("/") or "/"
    return bool(want_host) and bool(st.get("host")) and path != want_path


def _cheap_check(check: dict | None, st: dict) -> bool:
    """A step's host or path check, passed by the page state as it is (a selector or a text check needs its own read)."""
    return bool(check) and next(iter(check)) in ("host", "path") and _check_ok(check, st)


def _check_says_more(check: dict | None, url: str) -> bool:
    if not check or next(iter(check)) not in ("host", "path"):
        return False
    (k, v), = check.items()
    if k == "host":
        return bool(v) and v != browser.host_of(url)
    try:
        sign_path = (urllib.parse.urlsplit(url).path or "/").rstrip("/") or "/"
    except ValueError:
        sign_path = "/"
    want = str(v or "/").rstrip("/") or "/"
    return want not in ("/", sign_path)


def _form_sig(st: dict) -> tuple:
    p = st.get("probe") or {}
    return (browser.site(st.get("host")), p.get("identifier") or "", p.get("password") or "")


def _refused_page(st: dict, site: str, tgt: Target | None = None) -> None:
    """The test browser itself refused (Google's gate, a bot wall): the run ends `blocked` (never `failed`)."""
    if tgt is not None and tgt.own and st.get("gate"):
        here = browser.on_member(tgt.bid)
        raise _End("member", signin.gate_words(tgt.bid), handoff=here, counted=here,
                   reason=words("run_gate_reason", site=site) if here else "",
                   note="" if here else WORDS["run_note_gate"])
    if st.get("gate") or st.get("wall"):
        raise _End("blocked", words(tgt.word("verify_blocked") if tgt is not None else "verify_blocked", site=site))


def _steps(bid: str, recipe: str, tgt: Target, sid: int, ctx: dict, out: list[dict]) -> tuple[str, str]:
    """The steps of recipe RECIPE on target `tgt`, each recorded in `out`: (status, words) — or _End."""
    from . import cloud_browser, mailbox
    biz = _biz(bid)

    def say(key: str, **kw: Any) -> str:
        return words(tgt.word(key), **kw)

    row = _recipe(bid, recipe)
    if row is None:
        raise _End("failed", WORDS["verify_gone"])
    url = str(row.get("url") or "")
    rsite = signin.recipe_site(url)
    raws = [s for s in vault.spec_of(row).get("steps") or [] if isinstance(s, dict)]
    own_sites = {x for x in (rsite, *(browser.site(signin.step_site(r, rsite)) for r in raws
                                      if r.get("type") != "sso")) if x}

    def on_own_site(host: Any) -> bool:
        return any(browser.same_site(host, x) for x in own_sites)
    at = [f"https://{signin.step_site(s, rsite)}/" for s in raws if s.get("type") != "sso"]
    if tgt.browser == "cloud" and not tgt.own:
        for u in at:
            if _theirs(bid, u):
                raise _End("untested", words("verify_step_on_member",
                                             site=browser.site(browser.host_of(u)) or "the site"))
    if tgt.browser == "local" and not tgt.own:
        for u in [url, *at]:
            if verify_place(bid, u)[0] == cloud_browser.MEMBER:
                raise _on_member(u)
            if cloud_browser.walls_here(u):
                raise _End("blocked", say("verify_blocked", site=browser.site(browser.host_of(u)) or rsite))
    tgt.open()
    got = tgt.do("open", url=url)
    if got.get("wall"):
        raise _End("blocked", say("verify_blocked", site=rsite))
    run_id = ctx.get("run_id")
    logins: list[dict] = []
    acted = time.time()
    prev: dict | None = None
    prev_check: dict | None = None
    prev_form: tuple | None = None
    cred_form: tuple | None = None
    prev_host = cred_host = ""
    n_steps = len(raws)

    def poll(until, wait_s: float = STEP_WAIT_S, expect: str = "", who: dict | None = None,
             before: bool = False) -> tuple[bool, dict]:
        end = time.time() + wait_s
        seen, first = 0, 0.0
        st: dict = {}
        while True:
            try:
                st = tgt.do("page_state", check=check_now[0])
            except _End:
                raise
            except Exception as e:
                if who is None:
                    raise
                if sso_now[0] and browser.account_refused(str(e)):
                    w = words("sso_page_stuck", provider=sso_now[0])
                    who.update(state="member", words=w)
                    recorded(who)
                    raise _End("member", w, reason=w) from None
                if before and isinstance(e, browser.Busy):
                    raise _End("failed", say("verify_error", why=_clean(str(e) or type(e).__name__, bid))) from None
                who.update(state="failed", error=say("verify_error", why=_clean(str(e) or type(e).__name__, bid)))
                who["words"] = say("verify_failed", n=who["n"], entry=who["entry"] or who["type"], why=who["error"])
                recorded(who)
                raise _End("failed", who["words"]) from None
            _refused_page(st, rsite, tgt)
            if until(st):
                return True, st
            if st.get("consent"):
                return False, st
            if expect and _found_new(st, expect):
                seen += 1
                first = first or time.time()
                if seen >= STUCK_POLLS and time.time() - first >= STUCK_SEEN_S:
                    return False, st
            else:
                seen, first = 0, 0.0
            if time.time() >= end:
                return False, st
            time.sleep(POLL_S)

    check_now: list = [None]
    sso_now: list = [""]

    def form_gone(x: dict) -> bool:
        p_ = x.get("probe") or {}
        return not (p_.get("password") or p_.get("identifier"))

    def cut_short(rec: dict | None, e: _End) -> None:
        if rec is not None and rec.get("state") == "ok":
            rec.update(state=e.status if e.status in ("blocked", "member") else "untested", words=e.said)

    def recorded(rec: dict) -> None:
        """`rec` in the record once, before any step after it (a step's own record is never lost to an _End raised from inside it)."""
        if not any(x is rec for x in out):
            k = next((j for j, x in enumerate(out) if (x.get("n") or 0) > rec["n"]), len(out))
            out.insert(k, rec)

    def stalled(st: dict, rec: dict | None, expect: str, n_next: int, check: dict | None = None) -> None:
        if st.get("consent"):
            out.append({"n": n_next, "type": "member_step", "entry": signin.WORDS["step_short"]["member_step"],
                        "state": "member", "error": "",
                        "words": say("verify_member", n=n_next - 1, m=n_next, why=WORDS["verify_consent"])
                        if n_next > 1 else say("verify_member_first", why=WORDS["verify_consent"])})
            raise _End("member", out[-1]["words"], reason=words("run_consent_reason", site=rsite))
        found = _found_new(st, expect)
        p = st.get("probe") or {}
        if rec is not None and rec["type"] == "credentials" and (p.get("password") or p.get("identifier")):
            rec.update(state="failed", error=words("verify_creds", entry=rec["entry"]),
                       edit=vault.link(rec["entry"], "login", bid, replace=True))
            rec["words"] = say("verify_failed", n=rec["n"], entry=rec["entry"], why=rec["error"])
            raise _End("failed", rec["words"])
        if found:
            out.append({"n": n_next, "type": "", "entry": WORDS["step_new"], "state": "new_step", "error": "",
                        "found": found,
                        "words": say("verify_new_step", site=rsite, found=_found_words(found))})
            raise _End("new_step", out[-1]["words"])
        if rec is not None:
            why = words("verify_check", what=_check_words(check), s=int(STEP_WAIT_S)) if check else \
                words("verify_timeout", s=int(STEP_WAIT_S))
            rec.update(state="failed", error=why,
                       words=say("verify_failed", n=rec["n"], entry=rec["entry"] or rec["type"], why=why))
            raise _End("failed", rec["words"])

    def sso_own(rec: dict, s: dict, f: dict, p: dict, st0: dict, entry: str, pname: str, nraw: dict) -> None:
        prov = s.get("provider") or ""
        nt = str(nraw.get("type") or "")

        def code_next_here(h: str) -> bool:
            """The next step types a code on the provider's host `h`: an authenticator or mailed-code step whose site (or, an authenticator, its entry's URL) is the provider's."""
            if nt not in CODE_TYPES:
                return False
            sites = [signin.step_site(nraw, rsite)]
            if nt == "totp" and nraw.get("entry"):
                sites.append(browser.host_of(tgt.read(str(nraw["entry"]), run_id).get("url")))
            return any(x and browser.same_site(h, x) for x in sites)

        def next_page(x: dict) -> bool:
            """A page of the site past the provider (straight through) that is not the start page: the next step's code field, a step the recipe lacks (a code field, a passkey), or the next step's own login form."""
            px, p0 = x.get("probe") or {}, st0.get("probe") or {}
            moved = x.get("path") != st0.get("path") or _form_sig(x) != _form_sig(st0)
            if px.get("code") and (not p0.get("code") or moved):
                return True
            if nt and px.get("passkey") and not p0.get("passkey") and not (px.get("identifier") or px.get("password")):
                return True
            return nt == "credentials" and _fits("credentials", x) and \
                (x.get("path") != st0.get("path") or _form_sig(x) != _form_sig(st0))

        def two_step(key: str = "sso_two_step") -> None:
            w = words(key, provider=pname)
            rec.update(state="member", words=w)
            recorded(rec)
            raise _End("member", w, reason=w)
        hosts = dict(vault.SSO_HOSTS.get(prov) or {})
        start = str(f.get("start") or (p.get("sso_start") or {}).get(prov) or "")
        if not start:
            raise _StepFail(words("run_no_sso", provider=pname))
        if not on_own_site(st0.get("host")):
            raise _StepFail(words("run_sso_wrong_site", provider=pname, host=st0.get("host") or "?", site=rsite))
        v: dict | None = tgt.read(entry, run_id) if entry else None
        want = str((v or {}).get("username") or "").strip()
        out_words = WORDS["sso_signed_out"] if prov == "google" else words("sso_signed_out_any", provider=pname)
        seen, picks, typed_user, typed_pw = False, 0, False, False
        quiet = 0.0
        end = time.time() + 2 * STEP_WAIT_S
        ck0 = check_now[0]
        check_now[0] = {"selector": start, **({"chooser_for": want} if want else {})}
        sso_now[0] = pname or prov or "the provider"
        try:
            tgt.do("click", selector=start)
            while True:
                _ok, st_ = poll(lambda x: True, wait_s=0, who=rec)
                if st_.get("consent"):
                    rec.update(state="member", words=say("verify_member", n=rec["n"] - 1, m=rec["n"],
                                                         why=WORDS["verify_consent"]) if rec["n"] > 1 else
                               say("verify_member_first", why=WORDS["verify_consent"]))
                    recorded(rec)
                    raise _End("member", rec["words"], reason=words("run_consent_reason", site=rsite))
                h = st_.get("host") or ""
                chooser = bool(st_.get("chooser") or st_.get("chooser_n"))
                pick = str(st_.get("chooser") or "") if (want or not entry) else ""
                pr = st_.get("probe") or {}
                if h in hosts:
                    seen = True
                    if pr.get("password") or pr.get("identifier"):
                        if not entry:
                            rec.update(state="member", words=out_words)
                            recorded(rec)
                            raise _End("member", out_words, reason=out_words)
                        if v is None:
                            v = tgt.read(entry, run_id)
                        if pr.get("password"):
                            if typed_pw:
                                raise _StepFail(words("verify_creds", entry=entry))
                            if pr.get("identifier") and not typed_user:
                                tgt.type_entry(pr["identifier"], v, entry, "username", "login", None, {})
                                typed_user = True
                            tgt.type_entry(pr["password"], v, entry, "secret", "login", None, {})
                            typed_pw = True
                        elif typed_user:
                            raise _StepFail(words("verify_creds", entry=entry))
                        else:
                            tgt.type_entry(pr["identifier"], v, entry, "username", "login", None, {})
                            typed_user = True
                        if not pr.get("submit"):
                            raise _StepFail(words("verify_no_submit"))
                        sig = _form_sig(st_)
                        tgt.do("click", selector=pr["submit"])
                        ok_, _st = poll(lambda x: x.get("host") not in hosts or form_gone(x) or _form_sig(x) != sig or
                                        bool(x.get("consent")), who=rec)
                        if not ok_:
                            raise _StepFail(words("verify_creds", entry=entry))
                        continue
                    if chooser and picks < SSO_PICKS:
                        if pick:
                            tgt.do("click", selector=pick)
                        elif entry and st_.get("chooser_other"):
                            tgt.do("click", selector=st_["chooser_other"])
                        elif entry:
                            raise _StepFail(words("run_sso_not_offered", provider=pname, entry=entry))
                        else:
                            w = words("run_sso_choose", provider=pname)
                            rec.update(state="member", words=w)
                            recorded(rec)
                            raise _End("member", w, reason=w)
                        picks += 1
                        poll(lambda x: x.get("host") not in hosts or not (x.get("chooser") or x.get("chooser_n")),
                             who=rec)
                        continue
                    if pr.get("code"):
                        if code_next_here(h):
                            return
                        two_step()
                    if time.time() >= end and re.match(hosts[h], st_.get("path") or "/"):
                        two_step("sso_two_step" if TWO_STEP_PATH.search(st_.get("path") or "") else "sso_page_stuck")
                elif on_own_site(h):
                    if seen:
                        return
                    still = bool(st_.get("selector")) or prov in (pr.get("sso") or [])
                    if not still and (_signed_in(st_, browser.site(h)) or next_page(st_)):
                        quiet = quiet or time.time()
                        if time.time() - quiet >= STUCK_SEEN_S:
                            return
                    else:
                        quiet = 0.0
                else:
                    quiet = 0.0
                if time.time() >= end:
                    raise _StepFail(words("run_sso_timeout", provider=pname, site=rsite, s=int(2 * STEP_WAIT_S)))
                time.sleep(POLL_S)
        except _StepFail as e:
            if browser.account_refused(e.why):
                two_step("sso_page_stuck")
            raise
        finally:
            check_now[0] = ck0
            sso_now[0] = ""

    for i in range(n_steps):
        n = i + 1
        row = _recipe(bid, recipe)
        if row is None:
            raise _End("failed", WORDS["verify_gone"])
        raws = [s for s in vault.spec_of(row).get("steps") or [] if isinstance(s, dict)]
        if len(raws) != n_steps:
            raise _End("failed", WORDS["verify_gone"])
        s = next((x for x in signin.steps_for(row, bid)["steps"] if x["n"] == n), None)
        raw = raws[i]
        if s is None:
            raise _End("failed", WORDS["verify_gone"])
        typ = s["type"]
        entry = s["entry"]
        rec = {"n": n, "type": typ, "entry": entry or signin.step_name(s), "state": "ok", "error": "", "words": ""}
        own_check = raw.get("check") if isinstance(raw.get("check"), dict) and raw.get("check") else None
        check_now[0] = own_check
        f = raw.get("fields") if isinstance(raw.get("fields"), dict) else {}
        prov = signin.PROVIDER_NAMES.get(s.get("provider") or "", s.get("provider") or "")
        if s["state"] not in signin.OK_STATES and s["state"] != "gate":
            rec.update(state="failed", error=words("verify_not_ready", biz=biz, why=signin.state_words(s, biz)))
            rec["words"] = say("verify_failed", n=n, entry=rec["entry"], why=rec["error"])
            out.append(rec)
            raise _End("failed", rec["words"])
        if prev is not None and prev["type"] == "credentials" and prev_check is None and \
                (s["state"] == "gate" or typ in ("sso", "member_step", "email_link", "credentials")):
            check_now[0] = None
            nsite = s.get("site") or rsite
            try:
                if typ == "credentials" and s["state"] != "gate" and prev_form and \
                        not browser.same_site(nsite, prev_form[0]):
                    ok, st = poll(lambda x: form_gone(x) or browser.same_site(x.get("host"), nsite), who=rec,
                                  before=True)
                elif typ == "credentials" and s["state"] != "gate":
                    own_host = str(raw.get("site") or "").strip().lower().rstrip(".")
                    own_host = own_host if own_host and own_host != prev_host else ""
                    ok, st = poll(lambda x: form_gone(x) or _form_sig(x) != prev_form or
                                  (bool(own_host) and str(x.get("host") or "").lower() == own_host),
                                  who=rec, before=True)
                else:
                    ok, st = poll(form_gone, who=rec, before=True)
            except _End as e:
                if not any(x is rec for x in out):
                    cut_short(prev, e)
                raise
            check_now[0] = own_check
            if not ok:
                stalled(st, prev, typ, n)
        if s["state"] == "gate":
            if tgt.own:
                rec.update(state="member", words=signin.WORDS["google_gate"])
                out.append(rec)
                raise _End("member", rec["words"], handoff=False, note=WORDS["run_note_gate"],
                           counted=False)
            rec.update(state="untested", words=WORDS["verify_gate"])
            out.append(rec)
            raise _End("untested", rec["words"])
        if typ == "sso" and not tgt.own:
            rec.update(state="untested",
                       words=WORDS["verify_gate"] if s.get("provider") == "google" else
                       words("verify_session", provider=prov) if not entry else words("verify_sso", provider=prov))
            out.append(rec)
            raise _End("untested", rec["words"])
        if typ == "member_step":
            why = s.get("why") or ""
            rec.update(state="member", words=say("verify_member", n=n - 1, m=n, why=why) if n > 1 else
                       say("verify_member_first", why=why))
            out.append(rec)
            raise _End("member", rec["words"], reason=why)
        own_sel = str((f.get("code") if typ in CODE_TYPES else
                       (f.get("identifier") or f.get("password")) if typ == "credentials" else
                       f.get("start") if typ == "sso" else "") or "")
        check_now[0] = {"selector": own_sel} if own_sel else None

        def fit(x: dict) -> bool:
            return (_fits(typ, x) or bool(own_sel and x.get("selector"))) and \
                (typ != "sso" or not tgt.own or on_own_site(x.get("host")))

        first_own = tgt.own and i == 0
        last_check = raws[-1].get("check") if isinstance(raws[-1].get("check"), dict) and raws[-1].get("check") \
            else None

        def already(x: dict) -> bool:
            return first_own and _signed_in(x, rsite) and \
                (((_left_signin(x, url) or _proves(x) and (not last_check or _cheap_check(last_check, x))) and
                  not _offers_signin(x, url)) or
                 (_check_says_more(last_check, url) and _cheap_check(last_check, x)))

        def through(x: dict) -> bool:
            return tgt.own and i > 0 and typ != "email_link" and not fit(x) and _signed_in(x, rsite) and _proves(x) and \
                (proven(x) if last_check else _left_signin(x, url))

        def proven(x: dict) -> bool:
            if not last_check or not on_own_site(x.get("host")):
                return False
            if next(iter(last_check)) in ("host", "path"):
                return _check_says_more(last_check, url) and _check_ok(last_check, x)
            ck0, check_now[0] = check_now[0], last_check
            try:
                _ok, x = poll(lambda _x: True, wait_s=0, who=rec, before=True)
            finally:
                check_now[0] = ck0
            return _check_ok(last_check, x)

        try:
            if typ == "credentials" and f.get("start"):
                ck0, check_now[0] = check_now[0], {"selector": str(f["start"])}
                try:
                    _ok, st = poll(lambda x: _fits(typ, x) or already(x) or bool(x.get("selector")), who=rec, before=True)
                finally:
                    check_now[0] = ck0
                if st.get("selector") and not _fits(typ, st) and not already(st):
                    with contextlib.suppress(_StepFail, RuntimeError, ValueError):
                        tgt.do("click", selector=str(f["start"]))
            ok, st = poll(lambda x: fit(x) or already(x) or through(x) or bool(i == 0 and _signin_link(x, url)), expect=typ, who=rec, before=True)
            if i == 0 and not fit(st) and not already(st) and (link := _signin_link(st, url)):
                if not proven(st):
                    url = link
                    if tgt.do("open", url=url).get("wall"):
                        raise _End("blocked", say("verify_blocked", site=rsite))
                ok, st = poll(lambda x: fit(x) or already(x), expect=typ, who=rec, before=True)
            if not first_own and through(st):
                time.sleep(STUCK_SEEN_S)
                _ok, st = poll(lambda x: True, wait_s=0, who=rec, before=True)
                if through(st):
                    return "ok", say("verify_ok_one" if len(out) == 1 else "verify_ok", n=len(out), name=recipe)
                ok, st = poll(fit, expect=typ, who=rec, before=True)
            if first_own and not fit(st) and _signed_in(st, rsite):
                sure = not ok and not _offers_signin(st, url)
                if ok:
                    time.sleep(STUCK_SEEN_S)
                    _ok, st = poll(lambda x: True, wait_s=0, who=rec, before=True)
                    sure = already(st) and not fit(st)
                if sure and last_check and next(iter(last_check)) in ("host", "path"):
                    sure = _check_ok(last_check, st)
                elif sure and last_check:
                    ck0, check_now[0] = check_now[0], last_check
                    try:
                        _ok, st_ck = poll(lambda x: True, wait_s=0, who=rec, before=True)
                    finally:
                        check_now[0] = ck0
                    sure = _signed_in(st_ck, rsite) and _check_ok(last_check, st_ck)
                if sure and not last_check and not _proves(st):
                    raise _End("failed", words("run_unsure", site=rsite), handoff=False,
                               note=WORDS["run_note_unsure"], counted=False)
                if sure:
                    raise _End("ok", words("run_already", site=rsite), handoff=False,
                               note=WORDS["run_note_already"], counted=False)
                if ok:
                    ok, st = poll(fit, expect=typ, who=rec, before=True)
        except _End as e:
            if not any(x is rec for x in out):
                cut_short(prev if prev_check is None else None, e)
            raise
        check_now[0] = own_check
        if not ok and typ == "sso" and tgt.own and not st.get("consent") and \
                (_fits(typ, st) or bool(own_sel and st.get("selector"))):
            rec.update(state="failed", error=words("run_sso_wrong_site", provider=prov, host=st.get("host") or "?",
                                                   site=rsite))
            rec["words"] = say("verify_failed", n=n, entry=rec["entry"], why=rec["error"])
            out.append(rec)
            raise _End("failed", rec["words"])
        if not ok:
            stalled(st, None if prev_check else prev, typ, n)
            rec.update(state="failed", error=words("run_no_sso", provider=prov) if typ == "sso" else
                       words("verify_no_field", field=WORDS["fields"].get(
                           "code" if typ in CODE_TYPES else "identifier", "")))
            rec["words"] = say("verify_failed", n=n, entry=rec["entry"], why=rec["error"])
            out.append(rec)
            raise _End("failed", rec["words"])
        if typ == "sms_code":
            from . import phonebox
            if phonebox.state(s.get("uses") or entry)["how"] == "manual":
                why = signin.WORDS["member_sms"]
                rec.update(state="member", words=say("verify_member", n=n - 1, m=n, why=why) if n > 1 else
                           say("verify_member_first", why=why))
                out.append(rec)
                raise _End("member", rec["words"], reason=why)
        p = st.get("probe") or {}
        step_site = s.get("site") or rsite
        nxt = raws[i + 1]["type"] if i + 1 < n_steps else ""
        try:
            if typ == "credentials":
                v = tgt.read(entry, run_id)
                logins.append(v)
                host = browser.host_of(v.get("url"))
                guard = {} if tgt.own else _exact(_login_provider(v, entry, bid))
                user, pw = str(v.get("username") or ""), bool(v.get("has_secret") if tgt.own else v.get("secret"))
                id_sel = f.get("identifier") or p.get("identifier")
                user_only = not pw
                typed_on = st
                if user and id_sel:
                    tgt.type_entry(id_sel, v, entry, "username", "login", host, guard)
                elif user_only:
                    raise _StepFail(words("verify_no_field", field=WORDS["fields"]["identifier"]))

                def shown(sel: str) -> bool:
                    """The step's own (Advanced) selector on THIS page (page_state's selector check)."""
                    if sel == own_sel:
                        return bool(st.get("selector"))
                    return bool(tgt.do("page_state", check={"selector": sel}).get("selector"))

                pw_sel = ""
                if not user_only:
                    if p.get("password"):
                        pw_sel = f.get("password") or p.get("password")
                    elif f.get("password") and shown(f["password"]):
                        pw_sel = f["password"]
                if not pw_sel:
                    sub = f.get("submit") or p.get("submit")
                    if f.get("password") and f.get("submit") and p.get("submit") and not user_only and \
                            not shown(f["submit"]):
                        sub = p.get("submit")
                    if not sub:
                        raise _StepFail(words("verify_no_submit"))
                    tgt.do("click", selector=sub)
                if not pw_sel and not user_only:
                    nraw = raws[i + 1] if i + 1 < n_steps else {}
                    nf = nraw.get("fields") if isinstance(nraw.get("fields"), dict) else {}
                    ncode = str(nf.get("code") or "") if nxt in CODE_TYPES else ""

                    def past(x: dict) -> bool:
                        if nxt in CODE_TYPES:
                            return bool((x.get("probe") or {}).get("code") or (ncode and x.get("selector")))
                        return bool(nxt) and form_gone(x) and _fits(nxt, x)

                    check_now[0] = {"selector": ncode} if ncode else None
                    ok, st2 = poll(lambda x: bool((x.get("probe") or {}).get("password")) or past(x),
                                   expect=nxt or "credentials")
                    check_now[0] = own_check
                    if not ok:
                        recorded(rec)
                        stalled(st2, None, nxt or "credentials", n + 1)
                        if nxt in WORDS["next_wanted"]:
                            rec["edit"] = vault.link(entry, "login", bid, replace=True)
                            raise _StepFail(words("verify_no_pw_or_next", next=WORDS["next_wanted"][nxt],
                                                  entry=rec["entry"]))
                        raise _StepFail(words("verify_no_field", field=WORDS["fields"]["password"]))
                    if (st2.get("probe") or {}).get("password"):
                        p = st2.get("probe") or {}
                        pw_sel = f.get("password") or p.get("password")
                        typed_on = st2
                if pw_sel:
                    tgt.type_entry(pw_sel, v, entry, "secret", "login", host, guard)
                    sub = f.get("submit") or p.get("submit")
                    if not sub:
                        raise _StepFail(words("verify_no_submit"))
                    tgt.do("click", selector=sub)
                cred_form = _form_sig(typed_on)
                cred_host = str(typed_on.get("host") or "").lower()
            elif typ == "totp":
                v = tgt.read(entry, run_id)
                host = browser.host_of(v.get("url")) or step_site
                if tgt.own and not browser.same_site(st.get("host"), host):
                    raise _StepFail(words("verify_wrong_site", host=st.get("host") or "?", site=browser.site(host)))
                sel = f.get("code") or p.get("code")
                turl = v.get("url") or (f"https://{host}/" if host else "")
                tgt.type_entry(sel, v, entry, "secret", "totp", host,
                               {} if tgt.own else
                               _exact(signin.sso_provider_of(turl) or signin.sso_provider_site(turl)))
                if f.get("submit") or p.get("submit"):
                    tgt.do("click", selector=f.get("submit") or p.get("submit"))
            elif typ == "sso":
                sso_own(rec, s, f, p, st, entry, prov, raws[i + 1] if i + 1 < n_steps else {})
            elif typ in ("email_code", "email_link", "sms_code") and tgt.own:
                if not browser.same_site(st.get("host"), step_site):
                    raise _StepFail(words("verify_wrong_site", host=st.get("host") or "?", site=step_site))
                if typ in ("email_code", "sms_code"):
                    tgt.cmd("type", _with={"_signin_step": n}, selector=f.get("code") or p.get("code"),
                            recipe=recipe, **{"textcode" if typ == "sms_code" else "mailcode": entry})
                    if f.get("submit") or p.get("submit"):
                        tgt.do("click", selector=f.get("submit") or p.get("submit"))
                else:
                    tgt.cmd("open", _with={"_signin_step": n}, maillink=entry, recipe=recipe)
            elif typ in ("email_code", "email_link", "sms_code"):
                want = {"email_code": "code", "sms_code": "text"}.get(typ, "link")
                if not browser.same_site(st.get("host"), step_site):
                    raise _StepFail(words("verify_wrong_site", host=st.get("host") or "?", site=step_site))
                value, mid, box, name, verified, sender = \
                    _text(bid, sid, n, run_id, acted, step_site, entry) if want == "text" else \
                    _mail(bid, s, logins, run_id, want, acted, step_site, entry)
                mrow = {"name": name, "bid": bid, "run": run_id, "want": want, "verified": verified,
                        "sender": sender, "page_host": st.get("host") or ""}
                if want in ("code", "text"):
                    sel = f.get("code") or p.get("code")
                    try:
                        tgt.do("fill", selector=sel, text=value, vault_name=name,
                               vault_kind="phone" if want == "text" else "mailbox", expect_host=step_site)
                    except Exception:
                        _mail_audit(mrow, "not_typed")
                        raise
                    mailbox.mark_used(box, mid)
                    _mail_audit(mrow, "typed")
                    if f.get("submit") or p.get("submit"):
                        tgt.do("click", selector=f.get("submit") or p.get("submit"))
                else:
                    if mailbox._link_ok(value, step_site) != value:
                        _mail_audit(mrow, "refused")
                        raise _StepFail(words("verify_link_off_site", site=step_site))
                    browser.mask_url(value)
                    try:
                        tgt.do("open", url=value)
                    except Exception:
                        _mail_audit(mrow, "not_opened")
                        raise
                    mailbox.mark_used(box, mid)
                    _mail_audit(mrow, "opened")
        except _StepFail as e:
            rec.update(state="failed", error=_clean(e.why, bid))
            rec["words"] = say("verify_failed", n=n, entry=rec["entry"], why=rec["error"])
            recorded(rec)
            raise _End("failed", rec["words"]) from None
        except _End as e:
            if not any(x is rec for x in out):
                rec.update(state=e.status if e.status in ("blocked", "member") else "untested", words=e.said)
            recorded(rec)
            raise
        except Exception as e:
            rec.update(state="failed", error=_clean(str(e) or type(e).__name__, bid))
            rec["words"] = say("verify_failed", n=n, entry=rec["entry"], why=rec["error"])
            recorded(rec)
            raise _End("failed", rec["words"]) from None
        acted = time.time()
        recorded(rec)
        _save(sid, out)
        if own_check:
            try:
                ok, st = poll(lambda x: _check_ok(own_check, x), who=rec)
            except _End as e:
                cut_short(rec, e)
                raise
            if not ok:
                stalled(st, rec, nxt, n + 1, own_check)
        prev, prev_check = rec, own_check
        prev_form = cred_form if typ == "credentials" else None
        prev_host = cred_host if typ == "credentials" else ""
    last = raws[-1] if raws else {}
    if not (isinstance(last.get("check"), dict) and last.get("check")):
        check_now[0] = None
        try:
            ok, st = poll(_done, expect="", who=prev)
        except _End as e:
            cut_short(prev, e)
            raise
        if not ok:
            found = _found_new(st, "")
            if found or st.get("consent"):
                stalled(st, None, "", n_steps + 1)
            if prev is not None and prev["type"] == "credentials" and st.get("password"):
                stalled(st, prev, "", n_steps + 1)
            if prev is not None:
                prev.update(state="failed", error=WORDS["verify_still_login"],
                            words=say("verify_failed", n=prev["n"], entry=prev["entry"],
                                        why=WORDS["verify_still_login"]))
                raise _End("failed", prev["words"])
            raise _End("failed", WORDS["verify_still_login"])
    return "ok", say("verify_ok_one" if len(out) == 1 else "verify_ok", n=len(out), name=recipe)


class _StepFail(Exception):
    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


def _check_words(check: dict | None) -> str:
    if not check:
        return ""
    (k, v), = check.items()
    return f"{signin.WORDS['form']['checks'].get(k, k)} “{v}”"


def _exact(prov: str) -> dict:
    """The fill's `expect_exact` for a provider's entry (vault_guard: its EXACT sign-in hosts and paths), or {}."""
    return {"expect_exact": {"provider": prov, "hosts": dict(vault.SSO_HOSTS.get(prov) or {})}} if prov else {}


def _login_provider(v: dict, entry: str, bid: str) -> str:
    from . import agent_api
    return agent_api._sso_provider({"kind": "login", "url": v.get("url"), "name": v.get("name") or entry}, bid)


_MAIL_OUTCOMES = ("no_mail", "not_signin", "ambiguous", "no_code")


def _mail_audit(m: dict, outcome: str) -> None:
    if m["want"] == "link":
        action = "mail link"
    elif m["want"] == "text":
        action = "text code"
    elif outcome == "typed" and not m.get("verified"):
        action = "mail code (unverified sender)"
    else:
        action = "mail code"
    vault.audit_row(m["name"], action, business_id=m["bid"], run_id=m.get("run") or None,
                    detail={"sender_site": m["sender"], "page_host": m.get("page_host") or "",
                            "verified": bool(m.get("verified")), "outcome": outcome, "via": "signin verify"})


def _mail(bid: str, s: dict, logins: list[dict], run_id: str | None, want: str, acted: float, site: str,
          entry: str) -> tuple[str, str, str, str, bool, str]:
    from . import agent_api, mailbox
    sender = str(s.get("from") or browser.site(site))
    to = [s["to"]] if s.get("to") else []
    if not to:
        to = list(dict.fromkeys(a for a in (agent_api._mail_address(v.get("username")) for v in logins) if a))
    from_login = bool(to)
    if not to:
        r = vault.resolve(entry, bid)["row"] or {}
        to = [a for a in (agent_api._mail_address(r.get("username")),) if a]
    if not to:
        raise _StepFail(mailbox.words("no_recipient", site=site))
    if browser.site(sender) in mailbox.SHARED_SENDERS and not from_login:
        raise _StepFail(mailbox.words("bad_sender", site=sender))
    started = acted
    since = started - mailbox.LOOKBACK_S
    deadline = time.time() + MAIL_WAIT_S
    read = ""
    while True:
        final = time.time() >= deadline
        try:
            _not_parked(bid)
        except _End:
            if read:
                _mail_audit({"name": read, "bid": bid, "run": run_id, "want": want, "sender": sender}, "no_mail")
            raise
        got = vault.mailbox_read(entry, business_id=bid, run_id=run_id, sender_site=sender, to=to, since=since,
                                 want=want, site=site, final=final, started=started)
        if got is None:
            raise _StepFail(words("verify_not_mailbox", entry=entry))
        value = str(got.get(want) or "")
        name = read = got.get("name") or entry
        if value:
            return value, str(got.get("message_id") or ""), str(got.get("box") or ""), name, \
                bool(got.get("verified")), sender
        err = str(got.get("error") or "no_mail")
        if err in ("no_mail", "no_code", "not_signin", "ambiguous") and not final:
            time.sleep(MAIL_POLL_S)
            continue
        _mail_audit({"name": name, "bid": bid, "run": run_id, "want": want, "sender": sender},
                    "ambiguous" if err == "two_mails" else err if err in _MAIL_OUTCOMES else "refused")
        said = mailbox.words("no_mail_link" if err == "no_mail" and want == "link" else
                             "ambiguous" if err == "two_mails" else err, site=sender) or err
        if err == "no_mail":
            extra = [mailbox.words(k, site=sender) for k, c in (("mail_other_sender", got.get("skipped_sender")),
                                                                ("mail_unverified", got.get("skipped_auth"))) if c]
            said = " ".join([words("verify_mail_none", site=sender, s=int(MAIL_WAIT_S)), *extra])
        raise _StepFail(said)


def _text(bid: str, sid: Any, n: int, run_id: str | None, acted: float, site: str,
          entry: str) -> tuple[str, str, str, str, bool, str]:
    from . import mailbox, phonebox
    row = vault.resolve(entry, bid)["row"] or {}
    if row.get("kind") != "phone":
        raise _StepFail(words("verify_not_phone", entry=entry))
    owner, number = f"verify:{sid}:{n}", row.get("username") or ""
    m = {"name": row["name"], "bid": bid, "run": run_id, "want": "text", "sender": site}
    deadline, read = time.time() + MAIL_WAIT_S, False
    try:
        while True:
            final = time.time() >= deadline
            try:
                _not_parked(bid)
            except _End:
                if read:
                    _mail_audit(m, "no_text")
                raise
            got = phonebox.fetch_text(row, site, since=acted - mailbox.LOOKBACK_S, business_id=bid, owner=owner)
            read = read or not got.get("busy")
            if got.get("code"):
                return got["code"], got["message_id"], got["box"], row["name"], bool(got["verified"]), site
            if not final and ("refused" not in got or got.get("go_on")):
                time.sleep(MAIL_POLL_S)
                continue
            _mail_audit(m, "refused" if got.get("refused") else "busy" if got.get("busy") else "no_text")
            raise _StepFail(got.get("refused") or (phonebox.WORDS["verify_asked"] if got.get("ask") else
                                                   phonebox.words("verify_busy" if got.get("busy") else "verify_none",
                                                                  site=site, s=int(MAIL_WAIT_S))))
    finally:
        phonebox.release_reader(number, owner)



PAGE_KEYS = ("verify_button", "verify_button_cloud", "verify_fresh_note", "verify_for", "verify_running",
             "verify_test_link", "verify_test_tip", "verify_none_ready", "verify_saved_only", "progress_step",
             "progress_ok", "progress_running")


def ready_businesses(row: dict, rows: list[dict] | None = None, bs: list[dict] | None = None) -> list[dict]:
    from . import vault_business as vb
    rows = signin._rows() if rows is None else rows
    bs = vb._businesses() if bs is None else bs
    nm = vb._names(bs)
    if row.get("kind") != "signin" or signin._bot_only(row):
        return []
    out = []
    for bid in vb._scope_bids(row.get("scope"), bs):
        try:
            r = vault.resolve(row["name"], bid, rows)
            if r.get("via") == "ambiguous" or (r.get("row") or {}).get("name") != row["name"] or \
                    not signin.steps_for(row, bid, rows)["ready"]:
                continue
        except Exception:
            continue
        out.append({"id": bid, "label": nm.get(bid, bid),
                    "cloud": verify_place(bid, str(row.get("url") or ""))[0] == "cloud"})
    return out


def vault_view(entries: list[dict]) -> dict:
    """GET /api/vault's test part."""
    sig = [e for e in entries if e.get("kind") == "signin"]
    if sig:
        from . import vault_business as vb
        rows, bs = signin._rows(), vb._businesses()
        by = {r["name"]: r for r in rows}
        for e in sig:
            row = by.get(e["name"])
            if row is None:
                continue
            try:
                ready = ready_businesses(row, rows, bs)
                last = last_verify(row["name"])
            except Exception:
                ready, last = [], None
            e["verify"] = {"ready": ready, "label": (last or {}).get("label") or "",
                           "status": (last or {}).get("shown") or "", "words": (last or {}).get("words") or "",
                           "business_id": (last or {}).get("business_id") or "",
                           "run": last["id"] if last and last["running"] else None}
    return {**{k: WORDS[k] for k in PAGE_KEYS}, "labels": {k[6:]: v for k, v in WORDS.items() if k.startswith("label_")}}


WAIT_RETRY_S = 3


class VerifyWaiting(HTTPException):

    def __init__(self, sid: int, note: str):
        super().__init__(status_code=503, headers={"Retry-After": str(WAIT_RETRY_S)}, detail={
            "error": "verify_running", "deferred": True, "retry_after_s": WAIT_RETRY_S, "waiting": "verify",
            "run": sid, "note": note, "errors": [note]})


def cmd_verify(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad
    bid = ctx.get("business_id")
    if not bid:
        raise Bad(signin.WORDS["login_no_business"])
    if ctx.get("script"):
        raise Bad(WORDS["verify_who"])
    who = db.q1("SELECT kind FROM runs WHERE id=? AND business_id=?", (ctx.get("run_id"), bid)) \
        if ctx.get("run_id") else None
    if not who or who["kind"] != "main":
        raise Bad(WORDS["verify_who"])
    name = str(body.get("recipe") or body.get("name") or "").strip()
    run = body.get("run")
    sid = None
    if run not in (None, ""):
        try:
            r = db.q1(f"SELECT id FROM {TABLE} WHERE id=? AND business_id=? AND actor='robot' AND target='verify'",
                      (int(run), bid))
        except (TypeError, ValueError):
            r = None
        if not r:
            raise Bad(words("verify_no_run", run=str(run)[:20]))
        sid = r["id"]
    else:
        if not name:
            raise Bad(WORDS["verify_no_name"])
        row = _recipe(bid, name)
        if row is not None and ctx.get("run_id"):
            r = db.q1(f"SELECT id FROM {TABLE} WHERE business_id=? AND recipe=? AND run_id=? AND actor='robot' AND "
                      "target='verify' AND status='running' ORDER BY id DESC LIMIT 1", (bid, row["name"], ctx["run_id"]))
            sid = r["id"] if r and live(r["id"]) else None
        if sid is None:
            try:
                sid = start(bid, name, actor="robot", run_id=ctx.get("run_id"))
            except Refused as e:
                raise Bad(str(e)) from None
    v = get(sid) or {}
    if v.get("running"):
        n = len([s for s in vault.spec_of(_recipe(bid, v["recipe"]) or {}).get("steps") or [] if isinstance(s, dict)])
        raise VerifyWaiting(sid, words("verify_waiting", name=v.get("recipe") or name, done=len(v.get("steps") or []),
                                       n=n or "?"))
    out = {"ok": v.get("status") == "ok", "status": v.get("status"), "recipe": v.get("recipe"),
           "browser": v.get("browser"), "steps": v.get("steps") or [], "words": v.get("words") or "", "run": sid}
    return vault.redact_business(vault.redact_deep(out), bid)



class RunWaiting(HTTPException):

    def __init__(self, sid: int, note: str):
        super().__init__(status_code=503, headers={"Retry-After": str(WAIT_RETRY_S)}, detail={
            "error": "run_running", "deferred": True, "retry_after_s": WAIT_RETRY_S, "waiting": "run",
            "run": sid, "note": note, "errors": [note]})


def own_running(bid: str) -> bool:
    """A run of sign-in steps goes on in business `bid`'s own browser (D8: no hand-off refusal then)."""
    with _lock:
        ids = [k for k in _live if live(k)]
    if not ids:
        return False
    marks = ",".join("?" for _ in ids)
    return bool(db.q1(f"SELECT 1 FROM {TABLE} WHERE id IN ({marks}) AND business_id=? AND target='own'",
                      (*ids, bid)))


def own_run(bid: str | None, run_id: str | None) -> int | None:
    """The run of sign-in steps that goes on in business `bid`'s own browser for robot run `run_id` itself: its other browser commands wait for that one (agent_api.browser_cmd)."""
    with _lock:
        ids = [k for k in _live if live(k)]
    if not ids or not bid or not run_id:
        return None
    marks = ",".join("?" for _ in ids)
    r = db.q1(f"SELECT id FROM {TABLE} WHERE id IN ({marks}) AND business_id=? AND run_id=? AND target='own' AND status='running'",
              (*ids, bid, run_id))
    return r["id"] if r else None


def owner(bid: str, task: int) -> str:
    r = db.q1(f"SELECT recipe FROM {TABLE} WHERE business_id=? AND settles=? ORDER BY id DESC LIMIT 1", (bid, int(task)))
    return r["recipe"] if r else ""


def disown(bid: str, task: int, to: int = 0) -> None:
    db.x(f"UPDATE {TABLE} SET settles=? WHERE business_id=? AND settles=?", (int(to), bid, int(task)))


def _same_robot(run_id: str | None, asked: str | None) -> bool:
    if not run_id or not asked:
        return False
    if run_id == asked:
        return True
    rows = {r["id"]: r for r in db.q("SELECT id, kind, role, status FROM runs WHERE id IN (?, ?)", (run_id, asked))}
    a, b = rows.get(run_id), rows.get(asked)
    return bool(a and b) and (a["kind"], a["role"]) == (b["kind"], b["role"]) and b["status"] not in ("queued", "running")


def settle_handoff(ctx: dict, bid: str | None, recipe: str = "") -> str:
    try:
        if not bid or ctx.get("_signin_run") or ctx.get("_registration") or browser.member_handoff(bid):
            return ""
        from . import browser_session, codex_runner
        said = ""
        for t in db.q("SELECT id, run_id, title, category FROM tasks WHERE business_id=? AND list='question' AND status='open' "
                      "AND category IN (?, ?) ORDER BY id DESC",
                      (bid, browser_session.HANDOFF_CATEGORY, browser_session.CATEGORY)):
            r = db.q1(f"SELECT recipe, steps FROM {TABLE} WHERE business_id=? AND settles=? ORDER BY id DESC LIMIT 1",
                      (bid, t["id"])) if _same_robot(ctx.get("run_id"), t["run_id"]) else None
            row = _recipe(bid, r["recipe"]) if r else None
            if not row or (recipe and r["recipe"] != recipe):
                continue
            url = str(row.get("url") or "")
            rsite = signin.recipe_site(url)
            steps = [x for x in vault.spec_of(row).get("steps") or [] if isinstance(x, dict)]
            n = int((db.jload(r["steps"], []) or [{}])[-1].get("n") or 0)
            if not steps or n < 1 or n <= len(steps) and steps[n - 1].get("type") == "member_step":
                continue
            if not recipe:
                st = browser.call("signin_peek", business_id=bid, tab_of=ctx.get("run_id"), timeout=SETTLE_S)
                check = steps[-1].get("check") if isinstance(steps[-1].get("check"), dict) else None
                if not isinstance(st, dict) or not _signed_in(st, rsite) or \
                        not (_proves(st) or _check_says_more(check, url) and _cheap_check(check, st)):
                    continue
            if not codex_runner.claim("UPDATE tasks SET status='dismissed', answer=?, answered_by=?, answer_seen=1, "
                                      "updated_at=? WHERE id=? AND status='open'",
                                      (WORDS["settled"], browser_session.WORDS["by_app"], time.time(), t["id"])):
                continue
            if t["category"] == browser_session.HANDOFF_CATEGORY:
                if other := browser_session.open_handoff(bid):
                    browser.handed_tab(bid, other["run_id"])
                else:
                    browser.handoff_pin(bid, on=False)
            events.emit("supervisor", words("event_settled", id=t["id"], site=rsite), business_id=bid,
                        run_id=ctx.get("run_id"))
            events.state(bid, "tasks")
            events.state(bid, "browser")
            said = words("robot_settled", id=t["id"], site=rsite)
            from . import orchestrator
            orchestrator.side_page_done(bid, t)
        return said
    except Exception as e:
        print(f"[signin] hand-off of {bid} not looked at: {type(e).__name__}", flush=True)
        return ""


def settled_meanwhile(bid: str, run: dict) -> str:
    t = db.q1("SELECT title FROM tasks WHERE business_id=? AND run_id=? AND list='question' AND status='dismissed' AND "
              "answer=? AND updated_at>=? ORDER BY id DESC LIMIT 1",
              (bid, run["id"], WORDS["settled"], run.get("started_at") or 0))
    return words("settled_go_on", title=t["title"]) if t else ""


def ran_lately(bid: str, recipe: str, run_id: str | None, within_s: float) -> bool:
    return bool(db.q1(f"SELECT 1 FROM {TABLE} WHERE business_id=? AND recipe=? AND target='own' AND "
                      "COALESCE(run_id,'')=? AND (status='running' OR COALESCE(ended_at, started_at)>?)",
                      (bid, recipe, str(run_id or ""), time.time() - within_s)))


def tries_left(bid: str, recipe: str) -> bool:
    """Recipe RECIPE may still be run for business `bid` now (RUN_TRIES per 6 h, signin.tries — shared with verify — and RUN_MEMBER_TRIES runs that ended at the member's step)."""
    try:
        t = signin.tries(bid, recipe)
        return t["n"] < RUN_TRIES and t["member"] < RUN_MEMBER_TRIES
    except Exception:
        return False


def _run_recipe(bid: str, what: str) -> dict:
    """The recipe `hcb login run NAME|SITE` means: NAME (one this business may use), else the ONE recipe ready for SITE (signin.ready_for) — Refused in the robot's words otherwise."""
    row = _recipe(bid, what)
    if row is not None:
        return row
    site = browser.site(browser.host_of(what) or what.strip().lower().split("/", 1)[0])
    ready = signin.ready_for(bid, site) if site and "." in site else []
    if len(ready) > 1:
        raise Refused(words("run_two", site=site, names=", ".join(f"“{r['name']}”" for r in ready)))
    row = _recipe(bid, ready[0]["name"]) if ready else None
    if row is None:
        raise Refused(words("run_none", what=what[:120]))
    return row


def _run_reply(v: dict, bid: str) -> dict:
    st = v.get("status")
    steps = v.get("steps") or []
    out: dict = {"ok": st == "ok", "status": st, "recipe": v.get("recipe"), "browser": v.get("browser"),
                 "steps": steps, "words": v.get("words") or "", "note": v.get("note") or "", "run": v.get("id")}
    if st == "member":
        out.update(member=True, handoff=v.get("handoff"))
    elif st == "new_step":
        new = next((s for s in reversed(steps) if s.get("state") == "new_step"), {})
        out.update(new_step=True, found=new.get("found") or [])
    elif st != "ok":
        bad = next((s for s in steps if s.get("state") == "failed"), None)
        out["failed_step"] = bad["n"] if bad else None
        if v.get("note") == WORDS["run_note_unsure"]:
            out["status"] = "unsure"
    return vault.redact_business(vault.redact_deep(out), bid)


def run_who(ctx: dict, bid: str | None) -> str | None:
    if not bid:
        return signin.WORDS["login_no_business"]
    if ctx.get("script"):
        return None
    who = db.q1("SELECT kind, role FROM runs WHERE id=? AND business_id=?", (ctx.get("run_id"), bid)) \
        if ctx.get("run_id") else None
    return None if who and (who["kind"] == "main" or who["kind"] == "subtask" and who["role"] == "live_watch") else WORDS["run_who"]


def may_run(ctx: dict, bid: str | None) -> bool:
    from . import agent_api
    if run_who(ctx, bid):
        return False
    try:
        return not agent_api.role_refusal("login_run", {}, ctx)
    except Exception:
        return False


def start_refused(ctx: dict, bid: str) -> bool:
    from . import autopay, registration_run, sizing
    try:
        if not browser.robot_may("login_run", bid)[0] or autopay.browser_lock(bid, ctx.get("run_id")) or \
                registration_run.browser_lock(bid, ctx.get("run_id")):
            return True
        mine = ctx.get("run_id")
        return bool(browser.robot_used_at(bid, sizing.BROWSER_BUSY_S, skip=lambda rid: rid == mine))
    except Exception:
        return True


def cmd_run(ctx: dict, body: dict) -> dict:
    from . import agent_api, autopay, registration_run, scheduler_scripts, sizing
    from .agent_api import Bad
    bid = ctx.get("business_id")
    if not bid:
        raise Bad(signin.WORDS["login_no_business"])
    ctx = {k: v for k, v in ctx.items() if k not in ("_signin_run", "_signin_site", "_signin_step")}
    why = run_who(ctx, bid)
    if why:
        raise Bad(why)
    if ctx.get("script") and not ctx.get("run_id"):
        ctx["run_id"] = scheduler_scripts.scheduler_run(bid)
    run = body.get("run")
    sid = None
    if run not in (None, ""):
        try:
            r = db.q1(f"SELECT id FROM {TABLE} WHERE id=? AND business_id=? AND target='own'", (int(run), bid))
        except (TypeError, ValueError):
            r = None
        if not r:
            raise Bad(words("run_no_run", run=str(run)[:20]))
        sid = r["id"]
    else:
        what = str(body.get("recipe") or body.get("name") or body.get("site") or "").strip()
        if not what:
            raise Bad(WORDS["run_no_name"])
        try:
            row = _run_recipe(bid, what)
        except Refused as e:
            raise Bad(str(e)) from None
        r = db.q1(f"SELECT id FROM {TABLE} WHERE business_id=? AND recipe=? AND run_id=? AND target='own' AND "
                  "status='running' ORDER BY id DESC LIMIT 1", (bid, row["name"], ctx["run_id"]))
        sid = r["id"] if r and live(r["id"]) else None
        if sid is None:
            ok, why = browser.robot_may("login_run", bid)
            if not ok:
                raise agent_api.Locked(why, browser.control(bid))
            lock = autopay.browser_lock(bid, ctx.get("run_id")) or registration_run.browser_lock(bid, ctx.get("run_id"))
            if lock:
                raise agent_api.Locked(lock, browser.control(bid))
            mine = ctx.get("run_id")
            at = browser.robot_used_at(bid, sizing.BROWSER_BUSY_S, skip=lambda rid: rid == mine)
            if at:
                from . import site_limits
                raise agent_api.Temporary(words("run_robot_busy", m=int(sizing.BROWSER_BUSY_S // 60)),
                                          retry_at=site_limits.iso(at + sizing.BROWSER_BUSY_S))
            try:
                sid = start(bid, row["name"], actor="robot", target="own", ctx=ctx)
            except Refused as e:
                raise Bad(str(e)) from None
    v = get(sid) or {}
    if v.get("running"):
        n = len([s for s in vault.spec_of(_recipe(bid, v["recipe"]) or {}).get("steps") or [] if isinstance(s, dict)])
        raise RunWaiting(sid, words("run_waiting", name=v.get("recipe") or "", done=len(v.get("steps") or []),
                                    n=n or "?"))
    out = _run_reply(v, bid)
    if out.get("ok") and (done := settle_handoff(ctx, bid, v.get("recipe") or "")):
        out["note"] = " ".join(x for x in (out.get("note"), done) if x)
    return out



def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    for r in db.q(f"SELECT id, recipe, target, started_at FROM {TABLE} WHERE business_id=? AND status='running'",
                  (b["id"],)):
        with _lock:
            if live(r["id"]):
                continue
            if apply:
                _lose(r["id"], now)
        out.append({"check": "signin_run_lost", "problem": WORDS["review_lost"],
                    "evidence": f"{r['target']} #{r['id']} of “{r['recipe']}” started "
                                f"{int((now - float(r['started_at'] or now)) // 60)} min ago, no runner thread",
                    "fix": WORDS["review_lost_fix"], "applied": apply})
    return out
