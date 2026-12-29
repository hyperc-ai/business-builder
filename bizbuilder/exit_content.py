from __future__ import annotations

import json
import pathlib
import time
from typing import Any

from fastapi import HTTPException

from . import caller, db, events, execution as X

READY = ("ready", "used")
FIRST = ("list", "reprice")
SCOPE = "content"
KEYS = ("content_id", "content_sha", "content_venue", "content_account", "content_items")
ITEM_REF = "exit-content:"
CONSENT_REF = "exit-content-consent"
MIN_H_SETTING, MIN_H = "content_revise_min_h", 24.0
REVISES_A_LOOK = 100
HELD_S = 86400.0
SHOWN = 5
PIC_FAILED = "a picture could not be uploaded"
FULL_MAX = 200
REVIEW_MAX = 500

WORDS = {
    "plan_required": "content.required: true or false",
    "plan_venue": "content.venue: one of {venues}",
    "plan_account": "content.account: the name of the Vault entry of the shop's account (at most 120 characters)",
    "d_plan": ("decisions[{i}]: revise needs the plan's field `content` (exit/plan.json: {{\"required\": …, \"venue\": …, "
               "\"account\": …}})"),
    "d_price": "decisions[{i}]: revise carries no price and no qty (a new price is a reprice)",
    "d_none": "decisions[{i}]: revise changes a listing that is up, and nothing of {pid} is on the venue",
    "d_old": ("decisions[{i}]: the app does not know which content the listing of {pid} went up with, so it is never "
              "revised by itself: take it down and list it again to give it one"),
    "d_unready": "decisions[{i}]: the listing content of {pid} is not ready ({why})",
    "rec_sha": "content_sha: the sha of the position's ready content (positions[].content.sha of the exit state)",
    "rec_kind": "content_sha goes with a listing that is made (list) or with a change of its content (revise)",
    "unsaid": ("act() answered without content_sha, so the app does not know that the title, text and pictures are on the "
               "listing: act() puts decision[\"content\"] on it and answers with content_sha: decision[\"content\"][\"sha\"] "
               "(skills/listing-images.md)"),
    "gate_unsaid": ("exit/plan.json has `content`, and nothing in exit/ uses it: act() puts decision[\"content\"] on the "
                    "listing and answers with content_sha: decision[\"content\"][\"sha\"], and decide() asks prepare(state) of "
                    "exit/hcb_images.py for the pictures (skills/listing-images.md)"),
    "hold": "waits for its listing content: {why}",
    "why": {"none": "no title, text and pictures are written for {venue} yet",
            "draft": "it is not finished yet",
            "refused": "it may not be used as it is",
            "items": "{n} of its {of} items are not ready ({why})",
            "unread": "it could not be read just now",
            "consent": "you have not said yet that the app may put titles, texts and pictures on your listings"},
    "moved": "its content was changed a moment ago: decided again at the next look",
    "waits_consent": ("the member has not said yet that the app may put titles, texts and pictures on their listings "
                      "(their open question)"),
    "waits_gap": "its content was changed {ago} ago: a listing's content changes at most once in {every}",
    "waits_turn": "a look changes the content of at most {most} listings: its turn comes at one of the next looks",
    "waits_first": "act() failed for this content: sent again in {wait}",
    "waits_down": "its listing is taken down in this look",
    "lost": "no answer came before the exit service ended: the same content is sent again",
    "no": {"consent": "the member's OK for titles, texts and pictures is no longer there",
           "plan": "its plan no longer puts titles, texts and pictures on listings",
           "moved": "its content was changed since it was decided",
           "down": "the listing is no longer up, so there is nothing to change",
           "unusable": "its content may not be used any more: {why}"},
    "item_list": ("The title, the text and the pictures for this listing are below. Copy them from there. They follow "
                  "every change until you press Done."),
    "item_revise": ("The title, the text or the pictures of this listing changed. Put them on {venue} as shown below, "
                    "then press Done. Dismiss leaves the listing as it is."),
    "put_away": {"closed": "Put away by the app: the position is no longer open.",
                 "auto": "Put away by the app: automatic execution changes this listing itself now.",
                 "same": "Put away by the app: the listing has this title, text and pictures already.",
                 "plan": "Put away by the app: the exit plan no longer puts titles, texts and pictures on listings.",
                 "unready": "Put away by the app: the new content is not ready ({because})."},
    "read_again": ("The title, the text or the pictures changed since you opened this item. Look at them again, change "
                   "the listing, then press Done."),
    "not_current": "the listing or its content changed before it was done: nothing recorded",
    "gone": {"cancel": "taken down", "check": "the venue check shows the listing gone", "closed": "the position is closed"},
    "ask_title": "May the app put titles, texts and pictures on the listings of “{name}”?",
    "ask_body": ("Automatic execution is on. It lists what you hold and changes the prices. The titles, texts and "
                 "pictures shown under Pictures are new: the app puts them on your listings only when you say so. Yes "
                 "also covers later changes of them. Each listing's content can be seen under Pictures first. Until you "
                 "say yes, {then}. You can take your yes back on the Execute tab."),
    "ask_then": {"held": "new listings wait",
                 "plain": "new listings go up without them, and those listings stay without them"},
    "opt_yes": "Yes, put them on my listings",
    "answer_how": "Press “{yes}”, or dismiss the question: nothing of it goes on your listings then.",
    "about": ("whether the app may put the prepared titles, texts and pictures on the business's own marketplace "
              "listings, and update them"),
    "settled": {"yes": "settled: you said yes on the Execute tab", "no": "settled: you said no on the Execute tab",
                "off": "settled: automatic execution is off",
                "plan": "settled: the exit plan puts no titles, texts and pictures on listings"},
    "said_yes": ("Saved. The app puts the titles, texts and pictures shown under Pictures on your listings, and updates "
                 "them."),
    "said_no": "Saved. The app puts no titles, texts and pictures on your listings. What is there already stays there.",
    "event_yes": "Automatic execution may put titles, texts and pictures on the listings (by {who})",
    "event_no": "Automatic execution may no longer put titles, texts and pictures on the listings (by {who})",
    "err": {"on": "on: true or false",
            "off": ("Automatic execution is off, so nothing goes on your listings by itself. Its own switch asks for "
                    "this too."),
            "guest": "Titles, texts and pictures are shown to the owner of this app only.",
            "item": "This item is no longer open.",
            "unusable": ("The title, text and pictures of this item may not be used any more: {why} Do not put them on a "
                         "listing. If they are on it already, take them off."),
            "none": "This item has no title, text and pictures.",
            "positions": "positions: a list of at most {most} position ids",
            "plan": "the exit plan has no field `content`"},
    "dry_note": "{n} of {of} positions have no ready content",
    "review": {"items": ("{n} items about listing content that no longer apply", "put away"),
               "question": ("the question about titles, texts and pictures no longer applies", "put away"),
               "ask": ("listing content waits for a consent nobody asked for", "the member is asked"),
               "closed": ("{n} closed positions whose pictures still count as listed", "marked as taken down"),
               "used": ("{n} listings whose content was not marked as used", "marked"),
               "held": ("{n} positions wait for their listing content, and nobody makes it", "the member is told"),
               "pictures": ("{n} listings wait for a picture the marketplace does not take", "the member is told"),
               "key": ("listings wait for the marketplace's key, and nobody asked for it", "the member is asked"),
               "lost": ("{n} content changes with no answer", "marked failed: the same content is sent again")},
}
WORDS_UI = {
    "title": "Titles, texts and pictures",
    "line": {"ready": "The exit system puts the titles, texts and pictures shown under Pictures on your {venue} listings.",
             "by_hand": ("Each listing item shows the title, the text and the pictures to put on {venue}. You put them "
                         "there."),
             "plain": "New {venue} listings go up without the titles, texts and pictures under Pictures until you say yes.",
             "held": "New {venue} listings wait until you say yes."},
    "waiting": {"one": "1 position waits for its title, text and pictures.",
                "many": "{n} positions wait for their titles, texts and pictures."},
    "held": {"head": {"one": "1 of {of} positions is not listed yet", "many": "{n} of {of} positions are not listed yet"},
             "task": "Open the task", "set_up": "Open the set-up",
             "line": {"make": "Their titles, texts and pictures are missing. Start a robot for them on the Pictures page.",
                      "work": "Their titles, texts and pictures are being made. The selling system lists them when they are ready.",
                      "look": "Their titles, texts and pictures wait for your look on the Pictures page.",
                      "refused": "{venue} did not take a picture of these listings. The task says which one and why.",
                      "consent": "They wait until you say that the app may put titles, texts and pictures on your listings."}},
    "open": "Open Pictures",
    "consent": {"text": "May the app put them on your listings, and update them?", "yes": "Yes, put them on my listings",
                "no": "Stop putting them on my listings",
                "no_tip": "New listings then go up without them. What is on your listings already stays there."},
    "items": {"one": "1 listing to update", "many": "{n} listings to update"},
    "item": {"show": "Show title, text and pictures", "title": "Title", "text": "Text", "condition": "Condition",
             "category": "Category", "aspects": "Details", "pictures": "Pictures, in this order", "copy": "Copy",
             "copied": "Copied", "download": "Download", "done": "Done", "done_tip": "I put this on the listing",
             "skip": "Not now", "skip_tip": "Leave the listing as it is", "of": "Item {id}",
             "none": "No pictures.", "ai": "Made with AI: keep the mark in the file."},
}

_said: dict[str, float] = {}



def _lc():
    """listing_content.py, or None where it is not there: no position has content then."""
    try:
        from . import listing_content
        return listing_content
    except ImportError:
        return None


def _trouble(bid: str, what: str, e: Exception) -> None:
    now = time.time()
    if now - _said.get(bid, 0.0) < 600.0:
        return
    if len(_said) > 500:
        _said.clear()
    _said[bid] = now
    events.emit("error", f"exit: {what}: {type(e).__name__}: {str(e)[:300]}", business_id=bid)


def venues() -> tuple[str, ...]:
    keys: tuple = ()
    if (lc := _lc()) is not None:
        keys = tuple(getattr(lc, "VENUES", None) or ())
    if not keys:
        from . import content_rights
        keys = tuple(content_rights.WORDS["venues"])
    return tuple(dict.fromkeys((*keys, "other")))


def check_plan(sec: dict, errs: list[str]) -> dict:
    """The plan's section `content` as it is kept: {required, venue, account}."""
    from . import content_rights
    out = {"required": bool(sec.get("required") or False), "venue": "", "account": ""}
    if sec.get("required") not in (None, True, False):
        errs.append(WORDS["plan_required"])
    known = venues()
    v = sec.get("venue")
    out["venue"] = content_rights.venue(v) if isinstance(v, str) else ""
    if out["venue"] not in known:
        errs.append(WORDS["plan_venue"].format(venues=", ".join(known)))
    a = sec.get("account")
    if a is not None and not (isinstance(a, str) and len(a.strip()) <= 120 and "\n" not in a.strip()):
        errs.append(WORDS["plan_account"])
    else:
        out["account"] = (a or "").strip()
    return out


def plan_of(plan: dict | None) -> dict | None:
    """The plan's `content` field: {required, venue, account}."""
    c = ((plan or {}).get("plan") or {}).get("content")
    if not isinstance(c, dict) or not c.get("venue"):
        return None
    return {"required": bool(c.get("required")), "venue": str(c["venue"]), "account": str(c.get("account") or "")}


def venue_name(c: dict | None) -> str:
    from . import content_rights
    key = (c or {}).get("venue") or ""
    return X.WORDS["task_venue_default"] if key in ("", "other") else content_rights.venue_name(key)


def _brief(br: dict) -> dict:
    probs = br.get("problems") if isinstance(br.get("problems"), (list, tuple)) else []
    return {"id": br.get("id"), "sha": br.get("sha"), "state": str(br.get("state") or "none"),
            "problems": [str(x)[:300] for x in probs[:5]], "pictures": int(br.get("pictures") or 0),
            "hosted": bool(br.get("hosted"))}


def listed(bid: str, pids: list) -> dict[str, dict]:
    """{position id: {id, sha, venue, venue_ref, event, ts}}: the content each listing went up with or was changed to last, as the record knows it."""
    rows = X._latest(bid, pids, "(x.content_sha IS NOT NULL AND x.status IN ('confirmed','mismatch')) OR "
                                "(x.kind='cancel' AND x.status='confirmed')")
    out = {}
    for pid, r in rows.items():
        d = r.get("data") or {}
        if r["kind"] != "cancel" and d.get("content_sha"):
            out[pid] = {"id": d.get("content_id"), "sha": d["content_sha"], "venue": d.get("content_venue") or "",
                        "venue_ref": d.get("venue_ref"), "event": r["id"], "ts": r["ts"],
                        "items": d.get("content_items") or []}
    if out:
        made = X._latest(bid, list(out), "x.kind IN ('list','reprice') AND x.content_sha IS NOT NULL AND x.status IN "
                                         "('confirmed','mismatch')")
        named = X._latest(bid, list(out), "x.kind IN ('list','reprice','revise','verify') AND x.status IN ('confirmed',"
                                          "'mismatch') AND json_extract(x.data,'$.venue_ref') IS NOT NULL")
        for pid, x in out.items():
            r = named.get(pid)
            if r and r["id"] >= (made.get(pid) or {"id": 0})["id"]:
                x["venue_ref"] = r["data"]["venue_ref"]
    return out


def _full(b: dict, cid: Any, sha: Any, look: Any = None) -> dict | None:
    lc = _lc()
    if lc is None or not cid or not sha:
        return None
    try:
        out = lc.full(b, cid, sha)
    except Exception as e:
        if look is not None:
            look.unread = True
        _trouble(b["id"], "a listing's content could not be read", e)
        return None
    return out if isinstance(out, dict) else None


class Look:
    """The listing content of one look: what each position has now, what its listing has, and whether it may be sent."""

    def __init__(self, b: dict, plan: dict, positions: list[dict], mode: str, seen: dict | None = None,
                 saw: dict | None = None):
        self.b, self.plan, self.mode = b, plan, mode
        self.saw = saw if isinstance(saw, dict) else None
        self.c = plan_of(plan) or {"required": False, "venue": "other", "account": ""}
        self.by = {str(p["id"]): p for p in positions}
        real = [pid for pid, p in self.by.items() if not p.get("sample")]
        if seen is None:
            seen = {pid: x.get("seen") for pid, x in X._prices(b["id"], real).items()}
        self.seen = seen
        self.up = listed(b["id"], real) if real else {}
        self.allowed = mode != "auto" or consented(b)
        self.unread = False
        self.states = self._states(positions)

    def _states(self, positions: list[dict]) -> dict[str, dict]:
        lc, got = _lc(), {}
        if lc is not None and positions and plan_of(self.plan):
            try:
                got = lc.for_positions(self.b, self.c["venue"], positions, account=self.c["account"]) or {}
            except Exception as e:
                self.unread = True
                _trouble(self.b["id"], "the listing content could not be read", e)
        out = {}
        for pid in self.by:
            br = got.get(pid) or {}
            st = _brief(br)
            up = self.up.get(pid) if self.seen.get(pid) is not None else None
            if up and up["venue"] != self.c["venue"]:
                up = None
            st["listed_sha"] = (up or {}).get("sha")
            st["changed"] = bool(up and st["state"] in READY and st["sha"] and st["sha"] != up["sha"])
            st["parts"] = [{"venue_item_id": str(i.get("venue_item_id") or ""), **_brief(i)}
                           for i in br.get("items") or [] if isinstance(i, dict)]
            out[pid] = st
        return out

    def put(self, positions: list[dict]) -> None:
        """Each position's `content` in the state, and each venue item's of a grouped line (items[].content)."""
        for p in positions:
            st = self.states[str(p["id"])]
            p["content"] = {k: st[k] for k in ("id", "sha", "state", "problems", "listed_sha", "changed", "pictures",
                                               "hosted")}
            if p.get("items"):
                parts = {x["venue_item_id"]: {k: v for k, v in x.items() if k != "venue_item_id"} for x in st["parts"]}
                p["items"] = [{**i, "content": parts.get(str(i.get("venue_item_id") or "")) or _brief({})}
                              if isinstance(i, dict) else i for i in p["items"]]

    def head(self) -> dict:
        """The state's own `content`: the plan's field, and whether anything of it may be sent now (`allowed`)."""
        return {**self.c, "allowed": self.allowed}

    def first(self, d: dict) -> bool:
        return d["action"] in FIRST and self.seen.get(d["position"]) is None

    def ready(self, pid: str) -> bool:
        st = self.states.get(pid) or {}
        return st.get("state") in READY and bool(st.get("id") and st.get("sha"))

    def why(self, pid: str) -> str:
        W, st = WORDS["why"], self.states.get(pid) or {}
        if not self.ready(pid):
            bad = [x for x in st.get("parts") or [] if x["state"] not in READY]
            if bad:
                return W["items"].format(n=len(bad), of=len(st["parts"]), why=self._why(bad[0]))
            return self._why(st)
        return W["consent"] if not self.allowed else ""

    def _why(self, st: dict) -> str:
        W = WORDS["why"]
        if st.get("problems"):
            return " ".join(st["problems"][:2])[:300]
        if self.unread:
            return W["unread"]
        return W[st["state"]] if st.get("state") in ("draft", "refused") else W["none"].format(venue=venue_name(self.c))

    def hold(self, d: dict) -> dict:
        """A decision that would make the listing while its content is not ready, under `required`: a hold with the reason (execution.record_decisions does the same while the data is too old)."""
        if not self.c["required"] or not self.first(d) or (self.by.get(d["position"]) or {}).get("sample"):
            return d
        why = self.why(d["position"])
        return self._held(d, why) if why else d

    def _held(self, d: dict, why: str) -> dict:
        return {**d, "action": "hold", "price": None, "qty": None, "qty_given": False,
                "reason": WORDS["hold"].format(why=why)[:500],
                "data": {**(d.get("data") or {}), "held": {"action": d["action"], "price": d["price"], "qty": d["qty"]}}}

    def attach(self, d: dict, *, read: bool) -> tuple[dict | None, dict | None, str]:
        if not self.first(d):
            return None, None, ""
        st = self.states.get(d["position"]) or {}
        if not self.ready(d["position"]) or not self.allowed:
            return {}, None, ""
        keys = self.keys(d["position"])
        if not read:
            return keys, None, ""
        if self.newer(d["position"]):
            return {}, None, WORDS["moved"]
        full = _full(self.b, st["id"], st["sha"], self)
        if full is None:
            wait = self.c["required"] or not self.unread
            return {}, None, self.moved() if wait else ""
        return keys, full, ""

    def newer(self, pid: str) -> bool:
        st = self.states.get(pid) or {}
        return self.saw is not None and self.saw.get(pid) != st.get("sha") and not st.get("hosted")

    def moved(self) -> str:
        return WORDS["hold"].format(why=WORDS["why"]["unread"]) if self.unread else WORDS["moved"]

    def keys(self, pid: str) -> dict:
        """What an event records of the content it carries (its column content_sha beside)."""
        st = self.states[pid]
        return {"content_id": st["id"], "content_sha": st["sha"], "content_venue": self.c["venue"],
                "content_account": self.c["account"],
                **({"content_items": [{k: x[k] for k in ("venue_item_id", "id", "sha")} for x in st["parts"]]}
                   if st["parts"] else {})}

    def act(self, pid: str, full: dict) -> dict:
        """What the act carries beside its decision: the content, each venue item's of a grouped line, and the venue's own id of the listing that is up (`listed_ref`)."""
        out: dict[str, Any] = {"content": full}
        p = self.by.get(pid) or {}
        if p.get("items"):
            parts = {str(x.get("venue_item_id") or ""): x for x in full.get("items") or [] if isinstance(x, dict)}
            out["items"] = [{**i, "content": parts.get(str(i.get("venue_item_id") or ""))}
                            for i in p["items"] if isinstance(i, dict)]
        return {**out, **self.ref(pid)}

    def ref(self, pid: str) -> dict:
        up = self.up.get(pid) if self.seen.get(pid) is not None else None
        return {"listed_ref": up["venue_ref"] if up["venue_ref"] != "" else None} if up else {}

    def held(self) -> list[str]:
        """The positions a plan that requires content does not list, because theirs is not ready."""
        return [pid for pid, p in self.by.items() if self.c["required"] and not p.get("sample") and
                self.seen.get(pid) is None and not self.ready(pid)]



def refusal(b: dict, plan: dict, positions: list[dict], look: Look | None, i: int, d: dict) -> list[str]:
    """Why a revise is no decision at all (execution.check_decisions), or []."""
    pid = str(d.get("position"))
    if plan_of(plan) is None:
        return [WORDS["d_plan"].format(i=i)]
    look = look or Look(b, plan, [p for p in positions if str(p["id"]) == pid], "dry")
    errs = [WORDS["d_price"].format(i=i)] if d.get("price") is not None or d.get("qty") is not None else []
    st = look.states.get(pid) or {}
    if look.seen.get(pid) is None:
        errs.append(WORDS["d_none"].format(i=i, pid=pid))
    elif not st.get("listed_sha"):
        errs.append(WORDS["d_old"].format(i=i, pid=pid))
    elif not look.ready(pid):
        errs.append(WORDS["d_unready"].format(i=i, pid=pid, why=look._why(st)))
    return errs


def own_data(data: Any) -> dict:
    """A decision's `data` without the keys only the app writes."""
    return {k: v for k, v in (data or {}).items() if k not in KEYS} if isinstance(data, dict) else {}


def min_gap_s() -> float:
    v = X._num(db.get_setting(MIN_H_SETTING, None))
    return 3600.0 * (MIN_H if v is None or v < 0 else min(v, 24.0 * 365))


def _backoff(b: dict, plan: dict, pid: str, last: dict | None, sha: str, now: float) -> float:
    """The seconds until a revise that failed, or whose answer was lost, is sent again with the same content: cadence x 2^(n-1) after the n-th in a row, an hour at most (execution._backoff_wait's clock)."""
    if not last or last["status"] not in ("failed", "unknown") or (last.get("data") or {}).get("content_sha") != sha:
        return 0.0
    n = 0
    for r in db.q("SELECT status, content_sha FROM exit_prices WHERE business_id=? AND position_id=? AND kind='revise' "
                  "AND mode='auto' ORDER BY id DESC LIMIT 10", (b["id"], pid)):
        if r["status"] == "skipped":
            continue
        if r["status"] not in ("failed", "unknown") or r["content_sha"] != sha:
            break
        n += 1
    cad = float(plan.get("cadence_s") or X.CADENCE_DEFAULT_S)
    return max(0.0, float(last["ts"]) + min(cad * 2 ** max(0, n - 1), X.FAIL_BACKOFF_MAX_S) - now)


def revises(look: Look, decs: list[dict], *, cycle: int, token: str, lim: dict, sim: bool, held: dict, down: set) \
        -> tuple[list[dict], list[dict]]:
    """The look's revise decisions: (what was accepted, the acts)."""
    b, plan, mode, now = look.b, look.plan, look.mode, time.time()
    accepted: list[dict] = []
    acts: list[dict] = []
    if not decs:
        return accepted, acts
    pids, dry = [d["position"] for d in decs], mode == "dry"
    last = {} if dry else X._latest(b["id"], pids, "x.kind='revise' AND x.mode='auto'")
    done = {} if dry else X._latest(b["id"], pids, "x.kind='revise' AND x.status IN ('sent','confirmed')")
    gap = min_gap_s()
    for d in decs:
        own, pid = d.pop("own", None) or {}, d["position"]
        st, p, r = look.states[pid], look.by[pid], last.get(pid) or {}
        same = (r.get("data") or {}).get("content_sha") == st["sha"]

        def wait(why: str = "", eid: Any = None, d: dict = d) -> None:
            accepted.append({"event": eid, "unchanged": True, **d, **({"waits": why} if why else {})})
        if st["sha"] == st["listed_sha"]:
            wait(eid=(look.up.get(pid) or {}).get("event"))
            continue
        if mode == "checklist":
            wait()
            continue
        if not dry:
            if held.get(pid):
                wait(X.WORDS["unknown_waits"].format(id=held[pid]["id"]), held[pid]["id"])
                continue
            if pid in down:
                wait(WORDS["waits_down"])
                continue
            if not look.allowed:
                wait(WORDS["waits_consent"])
                continue
            if same and (r["status"] == "sent" or r["status"] == "skipped" and sim and
                         r["data"].get("why_skipped") == X.WORDS["simulated"]):
                wait(eid=r["id"])
                continue
            if left := _backoff(b, plan, pid, r, st["sha"], now):
                wait(WORDS["waits_first"].format(wait=X.every_words(max(1, round(left)))), r["id"])
                continue
            q = done.get(pid)
            if q and now - float(q["ts"]) < gap:
                wait(WORDS["waits_gap"].format(ago=X._ago(now - float(q["ts"])), every=X.every_words(gap)), q["id"])
                continue
            if not sim and look.newer(pid):
                wait(WORDS["moved"])
                continue
            if len(acts) >= REVISES_A_LOOK:
                wait(WORDS["waits_turn"].format(most=REVISES_A_LOOK))
                continue
        full = None if dry or sim else _full(b, st["id"], st["sha"], look)
        if full is None and not dry and not sim:
            wait(look.moved())
            continue
        idem = (r["data"].get("idem") or r["id"]) if same and (
            r["status"] == "unknown" or r["status"] == "failed" and r["data"].get("no_answer")) else None
        data = {**own_data(d.get("data")), "cycle": cycle, **({"test_token": token} if token else {}),
                **({"why_skipped": X.WORDS["simulated"]} if sim and not dry else {}),
                **({"idem": idem} if idem else {}), **look.keys(pid)}
        eid = _insert(look, pid, "planned" if dry else "skipped" if sim else "sent", mode, data, lim, venue=d["venue"],
                      reason=d["reason"], now=now)
        accepted.append({"event": eid, **d})
        if full is not None:
            acts.append({**own, "event": eid, "idem": idem or eid, **d, **look.act(pid, full),
                         "position_row": {k: p.get(k) for k in ("id", "key", "title", "qty", "market_ref", "url",
                                                                "detail", "trade_id")}})
    return accepted, acts


def _insert(look: Look, pid: str, status: str, mode: str, data: dict, lim: dict, *, venue: str = "", reason: str = "",
            now: float | None = None) -> int:
    p, plan = look.by[pid], look.plan
    return db.insert("exit_prices", {
        "business_id": look.b["id"], "plan_id": plan["id"], "position_id": pid, "key": p.get("key") or "",
        "venue": venue or (plan.get("plan") or {}).get("venue") or "", "ts": time.time() if now is None else now,
        "kind": "revise", "floor": lim["floor"], "cap": lim["cap"], "reason": reason, "policy_revision": lim["revision"],
        "mode": mode, "status": status, "content_sha": data.get("content_sha"), "data": db.jdump(data)})


def may_not(b: dict, plan: dict, r: dict) -> str:
    W, d = WORDS["no"], db.jload(r.get("data"), {}) or {}
    if plan_of(plan) is None:
        return W["plan"]
    if r["kind"] == "revise":
        p = db.q1("SELECT status, gone_at FROM positions WHERE id=? AND business_id=?", (r["position_id"], b["id"]))
        if not p or p["status"] not in X.OPEN_POS or p["gone_at"] is not None:
            return X.WORDS["may_act_no"]["closed"]
        if (X._prices(b["id"], [r["position_id"]]).get(r["position_id"]) or {}).get("seen") is None:
            return W["down"]
    if not consented(db.business(b["id"]) or b):
        return W["consent"]
    lc = _lc()
    if lc is None:
        return W["unusable"].format(why=WORDS["why"]["unread"])
    try:
        ok, why = lc.still_ok(b, d.get("content_id"), r.get("content_sha"))
    except Exception as e:
        _trouble(b["id"], "whether a listing's content may still be used could not be read", e)
        return W["unusable"].format(why=WORDS["why"]["unread"])
    return "" if ok else W["unusable"].format(why=str(why or "")[:300]) if why else W["moved"]



def settled(b: dict, r: dict, eid: Any = None) -> None:
    """An act became confirmed (or shows another price: the listing is up all the same): its content is in use from now, a take-down ends that."""
    try:
        if r["kind"] == "cancel":
            gone(b, [r["position_id"]], WORDS["gone"]["cancel"])
        elif r.get("content_sha"):
            used(b, eid or r["id"])
            events.state(b["id"], "pictures")
    except Exception as e:
        _trouble(b["id"], "a listing's content was not marked as used", e)


def used(b: dict, eid: Any, back: bool = False) -> bool:
    lc = _lc()
    if lc is None:
        return False
    try:
        if lc.used(eid, back=back) is False:
            return False
    except Exception as e:
        _trouble(b["id"], "a listing's content was not marked as used", e)
        return False
    _stamp(eid, content_used=time.time())
    return True


def unsaid(r: dict, data: dict, said: Any) -> bool:
    """execution.record_result: an act that went through and carried content, whose answer does not say that this content is on the listing now (`content_sha`)."""
    if not r.get("content_sha") or said == r["content_sha"]:
        return False
    sent = {k: data.pop(k) for k in KEYS if k in data}
    data.update(content_sent=sent, content_note=WORDS["unsaid"])
    return True


def keys_of(e: dict) -> dict:
    """The content an event recorded (its data's KEYS), for the member's own event of it."""
    d = db.jload(e.get("data"), {}) if isinstance(e.get("data"), str) else e.get("data")
    return {k: d[k] for k in KEYS if k in (d or {})}


def checked(b: dict, went: list, back: list) -> None:
    """A venue check (execution.record_verify): the listings it shows gone, and those it shows again after one that did not see them."""
    if went:
        gone(b, went, WORDS["gone"]["check"])
    try:
        for up in listed(b["id"], back).values() if back else ():
            used(b, up["event"], back=True)
    except Exception as e:
        _trouble(b["id"], "a listing shown again was not marked", e)


def recorded(b: dict, plan: dict | None, p: dict, kind: str, status: str, sha: Any) -> dict | None:
    if kind not in (*FIRST, "revise"):
        if sha:
            raise X.Invalid([WORDS["rec_kind"]])
        return None
    if plan_of(plan) is None:
        raise X.Invalid([WORDS["err"]["plan"]])
    look = Look(b, plan, [p], "auto" if b.get("autopilot_exit") else "checklist")
    st, first = look.states[p["id"]], look.seen.get(p["id"]) is None
    if not sha and kind != "revise":
        return {} if first and status in X.ON_VENUE else None
    if kind == "revise" and first:
        raise X.Invalid([WORDS["no"]["down"]])
    if kind != "revise" and not first:
        raise X.Invalid([WORDS["rec_kind"]])
    if not look.ready(p["id"]) or sha != st["sha"]:
        raise X.Invalid([WORDS["rec_sha"]])
    if not look.allowed:
        raise X.Invalid([WORDS["waits_consent"]])
    return look.keys(p["id"])


def _stamp(eid: Any, **kv: Any) -> None:
    with db._write_lock:
        r = db.q1("SELECT data FROM exit_prices WHERE id=?", (eid,))
        if r:
            db.update("exit_prices", "id", eid, {"data": db.jdump({**(db.jload(r.get("data"), {}) or {}), **kv})})


def gone(b: dict, pids: list, why: str) -> bool:
    """The listings of these positions are no longer up: the pictures on them count as taken down."""
    pids = [str(p) for p in dict.fromkeys(pids) if p]
    try:
        had = [r["position_id"] for r in db.q(
            "SELECT DISTINCT position_id FROM exit_prices WHERE business_id=? AND content_sha IS NOT NULL AND "
            "content_sha!='' AND position_id IN (SELECT value FROM json_each(?))", (b["id"], json.dumps(pids)))] \
            if pids else []
        lc = _lc()
        if not had or lc is None:
            return False
        lc.gone(had, why=why)
        events.state(b["id"], "pictures")
        return True
    except Exception as e:
        _trouble(b["id"], "a listing taken down was not marked", e)
        return False


def _not_ended(bid: str) -> list[dict]:
    """The newest content event of each position that is no longer open, whose pictures were not marked taken down."""
    marks = ",".join("?" * len(X.OPEN_POS))
    return db.q("SELECT e.id, e.position_id FROM exit_prices e LEFT JOIN positions p ON p.id=e.position_id AND "
                "p.business_id=e.business_id WHERE e.business_id=? AND e.content_sha IS NOT NULL AND e.content_sha!='' "
                f"AND e.mode!='dry' AND e.status IN ('confirmed','mismatch') AND (p.id IS NULL OR p.status NOT IN ({marks}) "
                "OR p.gone_at IS NOT NULL) AND e.id=(SELECT MAX(x.id) FROM exit_prices x WHERE "
                "x.business_id=e.business_id AND x.position_id=e.position_id AND x.content_sha IS NOT NULL AND "
                "x.content_sha!='' AND x.mode!='dry' AND x.status IN ('confirmed','mismatch')) AND "
                "json_extract(e.data,'$.content_gone') IS NULL LIMIT ?", (bid, *X.OPEN_POS, REVIEW_MAX))


def closed(b: dict) -> int:
    """Positions that closed (execution.withdraw_closed): the pictures on their listings count as taken down, their items are put away."""
    rows = _not_ended(b["id"])
    if rows and gone(b, [r["position_id"] for r in rows], WORDS["gone"]["closed"]):
        for r in rows:
            _stamp(r["id"], content_gone=time.time())
    open_ids = {p["id"] for p in db.q(
        f"SELECT id FROM positions WHERE business_id=? AND status IN ({','.join('?' * len(X.OPEN_POS))}) AND gone_at IS "
        "NULL", (b["id"], *X.OPEN_POS))}
    n = sum(_put_away(b, t["id"], "closed") for t in _items(b["id"]) if t["pid"] not in open_ids)
    if n:
        X._items_moved(b["id"])
    return len(rows)



def _items(bid: str) -> list[dict]:
    """The open content items, each with its newest event: {id, pid, event, sha}."""
    out = []
    for t in db.q("SELECT t.id, t.ref, (SELECT MAX(e.id) FROM exit_prices e WHERE e.task_id=t.id AND e.status='task') eid "
                  "FROM tasks t WHERE t.business_id=? AND t.list='checklist' AND t.status='open' AND t.ref LIKE "
                  "'exit-content:%'", (bid,)):
        r = db.q1("SELECT content_sha FROM exit_prices WHERE id=?", (t["eid"],)) if t["eid"] else None
        out.append({"id": t["id"], "pid": str(t["ref"])[len(ITEM_REF):], "event": t["eid"],
                    "sha": (r or {}).get("content_sha")})
    return out


def _put_away(b: dict, tid: int, why: str, because: str = "") -> bool:
    return X._dismiss_item(tid, WORDS["put_away"][why].format(because=because))


def sync(look: Look, lim: dict) -> bool:
    """The member's items as the content stands now, one look of the exit service."""
    b, bid = look.b, look.b["id"]
    items = _items(bid)
    moved = False
    _tell(look)
    if look.mode == "auto":
        if look.allowed:
            for t in items:
                moved = _put_away(b, t["id"], "auto") or moved
        if moved:
            X._items_moved(bid)
        return moved
    open_by: dict[str, dict] = {}
    for t in items:
        st = look.states.get(t["pid"])
        if st is None:
            moved = _put_away(b, t["id"], "closed") or moved
        elif not st["changed"]:
            ready = look.ready(t["pid"])
            moved = _put_away(b, t["id"], "same" if ready else "unready", "" if ready else look.why(t["pid"])) or moved
        else:
            open_by[t["pid"]] = t
    want = [pid for pid, st in look.states.items() if st["changed"]]
    said = X._latest(bid, want, "x.kind='revise' AND x.mode='checklist' AND x.status='skipped'") if want else {}
    done = X._latest(bid, want, "x.kind='revise' AND x.status IN ('sent','confirmed')") if want else {}
    now, gap = time.time(), min_gap_s()
    for pid in want:
        sha, t = look.states[pid]["sha"], open_by.get(pid)
        if t and t["event"]:
            if t["sha"] != sha:
                _rewrite(t["event"], look.keys(pid))
                _touch(t["id"])
                moved = True
            continue
        no = said.get(pid)
        if no and (no["data"].get("content_sha") == sha and not no["data"].get("why_skipped")):
            continue
        if pid in done and now - float(done[pid]["ts"]) < gap:
            continue
        eid = _insert(look, pid, "task", "checklist", look.keys(pid), lim, now=now)
        tid = _item(look, pid)
        db.update("exit_prices", "id", eid, {"task_id": tid})
        moved = True
    moved = _sync_lists(look) or moved
    if moved:
        X._items_moved(bid)
    return moved


def _idle(look: Look) -> dict[str, float]:
    """The held positions nobody writes a listing for, with the time since when: there is none (0), or one that cannot be used, or one the member sent back whose robots all ended without a new version."""
    back, out = getattr(_lc(), "given_up", lambda b: {})(look.b), {}
    for pid in look.held():
        st = look.states[pid]
        ids = {str(x.get("id")) for x in (st, *st["parts"])}
        if at := [t for i, t in back.items() if str(i) in ids]:
            out[pid] = max(at)
        elif st["state"] not in ("draft", *READY):
            out[pid] = 0.0
    return out


def _refused(look: Look) -> dict[str, dict]:
    if look.mode != "auto" or not look.allowed:
        return {}
    pids = [pid for pid, st in look.states.items() if look.ready(pid) and not st["hosted"] and look.seen.get(pid) is None and
            not (look.by[pid] or {}).get("sample")]
    held = [pid for pid, r in X._latest(look.b["id"], pids, X.DECISION_SQL).items() if r["kind"] == "hold"] if pids else []
    said = (f"x.kind='hold' AND x.reason LIKE '%{PIC_FAILED}%' AND NOT EXISTS (SELECT 1 FROM exit_prices y WHERE y.business_id="
            "x.business_id AND y.position_id=x.position_id AND y.id>x.id AND y.mode NOT IN ('dry','member') AND y.kind IN "
            "('list','reprice','order','accept','cancel','closeout'))")
    last = X._latest(look.b["id"], held, said)
    first = X._latest(look.b["id"], list(last), said, first=True)
    return {pid: {"why": str(r["reason"]).split(PIC_FAILED, 1)[1].lstrip(": ")[:300], "since": float(first[pid]["ts"])}
            for pid, r in last.items()}


def _tell(look: Look, write: bool = True) -> list[str]:
    b, lc, new = look.b, _lc(), []
    say = getattr(lc, "say_held", None)
    if say is None or look.unread:
        return new
    try:
        born, old = float(look.plan.get("created_at") or 0), time.time() - HELD_S
        since = [t for pid, at in _idle(look).items() if (t := max(float(look.by[pid].get("opened_at") or 0), born, at)) < old]
        if (look.mode in ("auto", "checklist") or not since) and say(b, len(since), max(since, default=0.0), write):
            new.append("held")
        if look.mode == "auto" and look.allowed and any(
                look.ready(pid) and not st["hosted"] and (look.seen.get(pid) is None or st["changed"])
                for pid, st in look.states.items()):
            from . import market_access
            if market_access.need(b, look.c["venue"], write):
                new.append("key")
        if (pics := getattr(lc, "say_pictures", None)) and (look.mode != "off" or not b.get("autopilot_exit")):
            bad = {} if "key" in new else {pid: x for pid, x in _refused(look).items() if x["since"] < old}
            if pics(b, look.c["venue"], [{"title": look.by[pid].get("title") or pid, **x} for pid, x in bad.items()], write):
                new.append("pictures")
    except Exception as e:
        _trouble(b["id"], "the member could not be told what the listings wait for", e)
    return new


def follow(b: dict) -> None:
    """listing_content.recheck: contents stand differently now."""
    bid = b["id"]
    try:
        plan = X.active_plan(bid) if item_shas(bid) else None
        if plan_of(plan) is None:
            return
        pids = {r["position_id"] for r in db.q(
            "SELECT DISTINCT position_id FROM exit_prices WHERE business_id=? AND content_sha IS NOT NULL AND content_sha!='' "
            "AND mode='checklist' AND status='task'", (bid,))}
        look = Look(b, plan, [p for p in X.open_positions(b) if p["id"] in pids], "checklist")
        moved = _sync_lists(look)
        for t in _items(bid):
            if t["pid"] in look.states and not look.ready(t["pid"]):
                moved = _put_away(b, t["id"], "unready", look.why(t["pid"])) or moved
        if moved:
            X._items_moved(bid)
    except Exception as e:
        _trouble(bid, "the open listing items could not be brought up to date", e)


def _rewrite(eid: int, keys: dict) -> None:
    """An open item's event says the content it shows now."""
    with db._write_lock:
        r = db.q1("SELECT data FROM exit_prices WHERE id=? AND status='task'", (eid,))
        if r:
            data = {**own_data(db.jload(r.get("data"), {})), **keys}
            db.update("exit_prices", "id", eid, {"data": db.jdump(data), "content_sha": keys.get("content_sha") or ""})


def _touch(tid: int) -> None:
    db.x("UPDATE tasks SET updated_at=? WHERE id=? AND status='open'", (time.time(), tid))


def _item(look: Look, pid: str) -> int:
    """The one open item of a listing whose content changed (ref exit-content:<position>)."""
    b, p, now = look.b, look.by[pid], time.time()
    ref = f"{ITEM_REF}{pid}"
    links = [{"title": X.WORDS_UI["tab"], "url": X.tab_link(b["id"])}]
    if isinstance(p.get("url"), str) and p["url"].startswith(("https://", "http://")):
        links.append({"title": (p.get("title") or "the listing")[:120], "url": p["url"][:2000]})
    row = {"title": X._task_title({"action": "revise"}, p), "body": WORDS["item_revise"].format(venue=venue_name(look.c)),
           "links": db.jdump(links), "updated_at": now}
    with db._write_lock:
        t = db.q1("SELECT id FROM tasks WHERE business_id=? AND list='checklist' AND ref=? AND status='open' ORDER BY id "
                  "DESC LIMIT 1", (b["id"], ref))
        if t:
            db.update("tasks", "id", t["id"], row)
            return t["id"]
        return db.insert("tasks", {**row, "business_id": b["id"], "list": "checklist", "owner": "user", "status": "open",
                                   "created_by": "supervisor", "category": X.TASK_CATEGORY, "ref": ref, "created_at": now})


def _sync_lists(look: Look) -> bool:
    """The open price items that make a listing: what each says of the content is what is stored now."""
    bid, moved = look.b["id"], False
    rows = db.q("SELECT t.id, t.ref, t.body, e.id eid, e.kind, e.content_sha FROM tasks t JOIN exit_prices e ON e.id=("
                "SELECT MAX(x.id) FROM exit_prices x WHERE x.task_id=t.id AND x.status='task') WHERE t.business_id=? AND "
                "t.list='checklist' AND t.status='open' AND t.ref LIKE 'exit:%' AND e.kind IN ('list','reprice')", (bid,))
    for t in rows:
        pid = str(t["ref"])[len(X.TASK_REF):]
        st = look.states.get(pid)
        if st is None or look.seen.get(pid) is not None:
            continue
        ready = look.ready(pid)
        if (t["content_sha"] or "") == (st["sha"] if ready else ""):
            continue
        if not ready and look.c["required"]:
            moved = X._dismiss_item(t["id"], X.WORDS["withdrawn"]["hold"].format(
                reason=WORDS["hold"].format(why=look.why(pid)))) or moved
            continue
        _rewrite(t["eid"], look.keys(pid) if ready else {})
        db.x("UPDATE tasks SET body=?, updated_at=? WHERE id=? AND status='open'",
             (with_note(t["body"], ready), time.time(), t["id"]))
        moved = True
    return moved


def with_note(body: str, on: bool) -> str:
    """A price item's text with (or without) the line that says its content is below."""
    line = "\n\n" + WORDS["item_list"]
    body = str(body or "").replace(line, "")
    return body + line if on else body


def item_closed(t: dict, op: str, who: str) -> None:
    bid = t["business_id"]
    b = db.business(bid) or {"id": bid}
    e = db.q1("SELECT * FROM exit_prices WHERE business_id=? AND task_id=? AND status='task' ORDER BY id DESC LIMIT 1",
              (bid, t["id"]))
    if not e or op not in ("done", "dismiss"):
        return
    pid = e["position_id"]
    is_up = pid in {p["id"] for p in X.open_positions(b)} and \
        (X._prices(bid, [pid]).get(pid) or {}).get("seen") is not None
    if op == "done" and is_up:
        db.update("exit_prices", "id", e["id"], {"status": "confirmed"})
        data = db.jload(e.get("data"), {}) or {}
        eid = db.insert("exit_prices", {
            **{k: e[k] for k in ("business_id", "plan_id", "position_id", "key", "venue", "kind", "floor", "cap",
                                 "policy_revision", "content_sha")}, "ts": time.time(), "mode": "member",
            "status": "confirmed", "task_id": t["id"], "reason": X.WORDS["set_by"].format(who=caller.third_person(who)),
            "data": db.jdump({"by": who, "from_event": e["id"], **{k: data[k] for k in KEYS if k in data}})})
        settled(b, e, eid)
    else:
        data = {**(db.jload(e.get("data"), {}) or {}), **({"why_skipped": WORDS["not_current"]} if op == "done" else {})}
        db.update("exit_prices", "id", e["id"], {"status": "skipped", "data": db.jdump(data)})
    events.state(bid, "exit")


def item_shas(bid: str) -> dict[int, str]:
    """{the open items of a business that carry content: the sha of what they show now}."""
    return {r["task_id"]: r["content_sha"] for r in db.q(
        "SELECT task_id, content_sha FROM exit_prices WHERE business_id=? AND content_sha IS NOT NULL AND content_sha!='' "
        "AND mode='checklist' AND status='task' AND task_id IS NOT NULL ORDER BY id", (bid,))}


def card(bid: str, tid: int, sha: str) -> dict:
    """What an item shows behind one click: the words of its button, where its content is read, and `sha`, which goes with the member's Done (item_refusal)."""
    return {"path": f"businesses/{bid}/exit/content/{tid}", "label": WORDS_UI["item"]["show"], "sha": sha}


def buttons(tid: int, sha: str) -> list[dict]:
    """A content item's two buttons (taskact.js), as the Tasks page and the Execute tab draw them."""
    W = WORDS_UI["item"]
    return [{"op": "done", "label": W["done"], "tip": W["done_tip"], "main": True, "path": f"tasks/{tid}/done",
             "body": {"content": sha}},
            {"op": "dismiss", "label": W["skip"], "tip": W["skip_tip"], "quiet": True, "path": f"tasks/{tid}/dismiss",
             "body": {}}]


def decorate(rows: list[dict], member: bool) -> None:
    by: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("status") == "open" and r.get("list") == "checklist" and r.get("business_id") and \
                str(r.get("ref") or "").startswith((X.TASK_REF, ITEM_REF)):
            by.setdefault(r["business_id"], []).append(r)
    for bid, group in by.items():
        try:
            shas = item_shas(bid)
        except Exception as e:
            _trouble(bid, "the listing items could not be read", e)
            continue
        for r in group:
            mine = str(r["ref"]).startswith(ITEM_REF)
            if mine:
                r["own"] = True
            if member and r["id"] in shas:
                r["listing"] = card(bid, r["id"], shas[r["id"]])
                if mine:
                    r["actions"] = buttons(r["id"], shas[r["id"]])


def for_guest(v: dict) -> dict:
    for r in v.get("table") or []:
        r.pop("listing", None)
    if v.get("content"):
        v["content"] = {**v["content"], "consent": None, "items": [], "items_words": ""}
    return v


def item_refusal(t: dict, op: str, body: Any) -> str:
    sha = (body or {}).get("content") if isinstance(body, dict) else None
    if op != "done" or not t or not str(t.get("ref") or "").startswith((X.TASK_REF, ITEM_REF)):
        return ""
    now = item_shas(t["business_id"]).get(t["id"])
    if now or sha:
        e = db.q1("SELECT data, content_sha FROM exit_prices WHERE business_id=? AND task_id=? AND status IN ('task','skipped') "
                  "ORDER BY id DESC LIMIT 1", (t["business_id"], t["id"])) or {}
        if why := _unusable(db.business(t["business_id"]), db.jload(e.get("data"), {}) or {}, e.get("content_sha")):
            return why
    return WORDS["read_again"] if sha and now != sha else ""


def _unusable(b: dict | None, d: dict, sha: Any) -> str:
    lc = _lc()
    if not b or lc is None or not sha:
        return ""
    try:
        ok, why = lc.still_ok(b, d.get("content_id"), sha)
    except Exception as e:
        _trouble(b["id"], "whether a listing's content may still be used could not be read", e)
        ok, why = False, WORDS["why"]["unread"]
    return "" if ok or not why else WORDS["err"]["unusable"].format(why=str(why).rstrip(".")[:300] + ".")


def item_view(b: dict, tid: int) -> dict:
    bid = b["id"]
    t = db.q1("SELECT * FROM tasks WHERE id=? AND business_id=? AND list='checklist' AND status='open'", (tid, bid))
    e = db.q1("SELECT * FROM exit_prices WHERE business_id=? AND task_id=? AND status='task' ORDER BY id DESC LIMIT 1",
              (bid, tid)) if t else None
    if not e:
        raise HTTPException(404, WORDS["err"]["item"])
    d = db.jload(e.get("data"), {}) or {}
    full = _full(b, d.get("content_id"), e.get("content_sha"))
    plan = X.active_plan(bid)
    if full is None and e.get("content_sha") and plan_of(plan):
        p = [x for x in X.open_positions(b) if x["id"] == e["position_id"]]
        look = Look(b, plan, p, "checklist") if p else None
        if look and look.ready(e["position_id"]):
            full = _full(b, look.states[e["position_id"]]["id"], look.states[e["position_id"]]["sha"])
            if full is not None:
                _rewrite(e["id"], look.keys(e["position_id"]))
                X._items_moved(bid)
    if full is None:
        raise HTTPException(404, WORDS["err"]["none"])
    if why := _unusable(b, {"content_id": full.get("id")}, full.get("sha")):
        raise HTTPException(409, why)
    return {**_shown(full), "items": [{"head": WORDS_UI["item"]["of"].format(id=x.get("venue_item_id") or "?"), **_shown(x)}
                                      for x in full.get("items") or [] if isinstance(x, dict)],
            "words": WORDS_UI["item"]}


def _shown(full: dict) -> dict:
    W = WORDS_UI["item"]
    asp = full.get("aspects") if isinstance(full.get("aspects"), dict) else {}
    more = [(W["condition"], full.get("condition")), (W["category"], full.get("category")),
            *((str(k), ", ".join(map(str, v)) if isinstance(v, (list, tuple)) else v) for k, v in asp.items())]
    return {"title": str(full.get("title") or ""), "text": str(full.get("description") or ""),
            "more": [{"label": k, "value": str(v)} for k, v in more if v not in (None, "")],
            "pictures": [{"url": f"api/images/{int(i['id'])}?clean=1", "thumb": f"api/images/{int(i['id'])}?thumb=1", "name": f"{n}-{int(i['id'])}{_ext(i.get('path'))}",
                          "alt": str(i.get("alt") or ""), "ai": bool(i.get("ai"))}
                         for n, i in enumerate(full.get("images") or [], 1) if isinstance(i, dict) and i.get("id")]}


def _ext(path: Any) -> str:
    s = str(path or "").rsplit("/", 1)[-1]
    e = "." + s.rsplit(".", 1)[1].lower() if "." in s else ""
    return e if e in (".jpg", ".jpeg", ".png", ".webp", ".gif") else ".jpg"



def consented(b: dict | None) -> bool:
    """Whether the recorded consent of automatic execution covers titles, texts and pictures."""
    return SCOPE in ((X.consent_record(b) or {}).get("scope") or [])


def wanted(b: dict) -> bool:
    """Whether a plan of the business (the one that runs, or the one on its way) puts content on listings: the dialog of automatic execution then lists it."""
    if not (b.get("meta") or {}).get(X.HAS_PLANS):
        return False
    return any(plan_of(p) for p in (X.active_plan(b["id"]), X.draft_plan(b["id"])))


def ask(b: dict, plan: dict | None) -> int | None:
    """The one question for the consent: automatic execution is on, the plan that runs has the field, and the recorded consent does not cover it."""
    c = plan_of(plan)
    b = db.business(b["id"]) or b
    if not c or not b.get("autopilot_exit") or consented(b):
        return None
    if ((X.consent_record(b) or {}).get("content") or {}).get("on") is False:
        return None
    old = db.q1("SELECT status, answer FROM tasks WHERE business_id=? AND list='question' AND ref=? ORDER BY id DESC LIMIT "
                "1", (b["id"], CONSENT_REF))
    if old and not (old["status"] == "dismissed" and old["answer"] in WORDS["settled"].values()):
        return None
    from . import orchestrator
    title = WORDS["ask_title"].format(name=b.get("name") or b["id"])
    tid = orchestrator.ask(b["id"], title, WORDS["ask_body"].format(
        then=WORDS["ask_then"]["held" if c["required"] else "plain"]), [WORDS["opt_yes"]],
        [{"title": WORDS_UI["open"], "url": f"#/b/{b['id']}/pictures?part=review"},
         {"title": X.WORDS_UI["tab"], "url": X.tab_link(b["id"])}], category=X.CATEGORY, ref=CONSENT_REF)
    db.notify(b["id"], "info", title, task_id=tid)
    return tid


def put_question_away(bid: str, why: str) -> bool:
    n = db.x("UPDATE tasks SET status='dismissed', answer=?, updated_at=? WHERE business_id=? AND list='question' AND "
             "status='open' AND ref=?", (WORDS["settled"][why], time.time(), bid, CONSENT_REF))
    if n:
        events.state(bid, "tasks")
    return bool(n)


def allow(b: dict, on: bool, who: str) -> str:
    """The member's yes (or no more) to titles, texts and pictures on their listings, the switch left as it is."""
    with db._write_lock:
        bb = db.business(b["id"]) or b
        if not bb.get("autopilot_exit"):
            if on:
                raise HTTPException(409, WORDS["err"]["off"])
            return WORDS["said_no"]
        rec = dict(X.consent_record(bb) or {"at": time.time(), "by": who, "scope": []})
        was = SCOPE in (rec.get("scope") or [])
        if was != on or not on and (rec.get("content") or {}).get("on") is not False:
            rec["scope"] = [x for x in rec.get("scope") or [] if x != SCOPE] + ([SCOPE] if on else [])
            rec.update({"version": X.EXIT_CONSENT_VERSION, "content": {"on": on, "at": time.time(), "by": who}})
            db.merge_meta(b["id"], **{X.CONSENT_KEY: rec})
    if was != on:
        events.emit("supervisor", WORDS["event_yes" if on else "event_no"].format(who=who), business_id=b["id"])
    put_question_away(b["id"], "yes" if on else "no")
    events.state(b["id"], "exit")
    events.state(b["id"], "pictures")
    return WORDS["said_yes" if on else "said_no"]


def answered(task: dict, answer: str) -> bool:
    """execution.answer_hook, for the consent question: the member's yes."""
    bid = task.get("business_id")
    who = task.get("answered_by") or caller.MEMBER
    b = db.business(bid) if bid else None
    if not caller.is_member(who):
        db.x("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, answer_seen=0, updated_at=? WHERE id=?",
             (time.time(), task.get("id")))
        events.state(bid, "tasks")
        return True
    if not b:
        return True
    a, why = X._typed_option(b, task, answer, [WORDS["opt_yes"]], WORDS["about"])
    if a != WORDS["opt_yes"]:
        X._ask_again(b, task, answer, why, WORDS["answer_how"].format(yes=WORDS["opt_yes"]))
        return True
    try:
        db.notify(bid, "info", allow(b, True, who), task_id=task.get("id"))
    except HTTPException as e:
        db.notify(bid, "info", str(e.detail), task_id=task.get("id"))
    return True



def view(b: dict) -> dict:
    """execution.content_view: {plan, consent, listed: {content id: {position, positions, venue, venue_ref, sha, changed}}, waiting, held, idle, upload, unused}."""
    bid = b["id"]
    bb = db.business(bid) or b
    out = {"plan": None, "consent": not bb.get("autopilot_exit") or consented(bb), "listed": {}, "waiting": 0,
           "held": 0, "idle": 0, "upload": 0, "unused": False}
    try:
        plan = X.active_plan(bid) or X.draft_plan(bid)
        c = plan_of(plan)
        out["plan"] = c
        out["unused"] = bool((plan or {}).get("plan")) and not c and not plan_of(X.draft_plan(bid)) and not X._building(bid)
        pos = X.open_positions(bb) if c or db.q1("SELECT 1 FROM exit_prices WHERE business_id=? AND content_sha IS NOT "
                                                 "NULL LIMIT 1", (bid,)) else []
        if not pos:
            return out
        look = Look(bb, plan or {}, pos, "auto" if bb.get("autopilot_exit") else "checklist")
        for pid, up in look.up.items():
            if look.seen.get(pid) is None:
                continue
            st = look.states.get(pid) or {}
            parts = {x["venue_item_id"]: x for x in st.get("parts") or []}
            if not c or up["venue"] != c["venue"]:
                st, parts = {}, {}
            for cid, sha, now in ((up["id"], up["sha"], st),
                                  *((x.get("id"), x.get("sha"), parts.get(str(x.get("venue_item_id"))) or {})
                                    for x in up["items"] if isinstance(x, dict))):
                if not cid:
                    continue
                row = out["listed"].setdefault(cid, {"position": pid, "positions": [], "venue": up["venue"],
                                                     "venue_ref": up["venue_ref"], "sha": sha, "changed": False})
                row["positions"].append(pid)
                row["changed"] = row["changed"] or bool(now.get("sha") and now.get("state") in READY and now["sha"] != sha)
        if c:
            out["upload"] = sum(1 for pid, st in look.states.items() if look.seen.get(pid) is None and look.ready(pid) and
                                not st["hosted"])
        if c and c["required"]:
            out["waiting"] = sum(1 for pid in look.states if look.seen.get(pid) is None and look.why(pid))
            out["held"], out["idle"] = len(look.held()), len(_idle(look))
    except Exception as e:
        _trouble(bid, "what of the listing content is listed could not be read", e)
    return out


def tab(b: dict, plan: dict | None, mode: str | None, table: list[dict]) -> dict | None:
    """The Execute tab's part about content (execution.view: `content`), and each open item's in its price table (`listing`)."""
    c = plan_of(plan)
    bid = b["id"]
    if not c:
        return None
    names = {r["position"]: r["item"] for r in table}
    shown = item_shas(bid)
    for r in table:
        if r.get("task_id") in shown:
            r["listing"] = card(bid, r["task_id"], shown[r["task_id"]])
    items = [{"task_id": t["id"], "position": t["pid"], "item": names.get(t["pid"]) or t["pid"],
              "listing": card(bid, t["id"], shown[t["id"]]) if t["id"] in shown else None,
              "actions": buttons(t["id"], shown.get(t["id"]) or "")} for t in _items(bid)]
    v, on = view(b), bool(b.get("autopilot_exit"))
    L, n = WORDS_UI["line"], v["waiting"]
    key = ("held" if c["required"] else "plain") if on and not v["consent"] else "ready" if mode == "auto" else "by_hand"
    return {"title": WORDS_UI["title"], "words": WORDS_UI["item"], "line": L[key].format(venue=venue_name(c)),
            "waiting": WORDS_UI["waiting"]["one" if n == 1 else "many"].format(n=n) if n else "",
            "held": _held_words(b, v, len(table)),
            "link": {"href": f"#/b/{bid}/pictures?part=review", "label": WORDS_UI["open"]},
            "consent": {"on": v["consent"], "path": f"businesses/{bid}/exit-content-consent", **WORDS_UI["consent"]}
            if on else None,
            "items_words": WORDS_UI["items"]["one" if len(items) == 1 else "many"].format(n=len(items)) if items else "",
            "items": items}


def _held_words(b: dict, v: dict, of: int) -> dict | None:
    """What the top of the Execute tab says while positions wait (execution.status_of): {tone, head, line, action}."""
    n, lc, W, bid = v["waiting"], _lc(), WORDS_UI["held"], b["id"]
    link = {"op": "link", "label": WORDS_UI["open"], "href": f"#/b/{bid}/pictures"}
    if n:
        at_work = getattr(lc, "at_work", lambda b: False)(b)
        look = getattr(lc, "waiting", lambda bid: 0)(bid)
        key = "consent" if not v["held"] else "work" if at_work else "make" if v["idle"] else "look" if look else "work"
        line, link = W["line"][key], link if key in ("make", "look") else None
    elif v["upload"] and b.get("autopilot_exit") and v["consent"]:
        from . import market_access
        no = market_access.trouble(b, v["plan"]["venue"])
        if not no and (task := getattr(lc, "pictures_task", lambda bid: None)(bid)):
            no = {"text": W["line"]["refused"].format(venue=venue_name(v["plan"])), "href": f"#/b/{bid}/tasks?q={task['id']}"}
        if not no:
            return None
        n, key, line = v["upload"], "key", no["text"]
        link = {**link, "label": WORDS_UI["held"]["task" if no["href"] else "set_up"],
                "href": no["href"] or f"#/b/{bid}/pictures?part=setup"}
    else:
        return None
    return {"tone": "app" if key == "work" else "member", "line": line, "action": link,
            "head": W["head"]["one" if n == 1 else "many"].format(n=n, of=max(n, of))}


def uses_content(b: dict, plan: dict) -> str:
    if plan_of(plan) is None:
        return ""
    folder = pathlib.Path(str(b.get("folder") or "")) / "exit"
    for f in sorted(folder.rglob("*.py"))[:200] if folder.is_dir() else ():
        if f.name in (X.KIT_FILE.rsplit("/", 1)[-1], X.IMAGES_KIT_FILE.rsplit("/", 1)[-1]):
            continue
        try:
            text = f.read_text(errors="replace")[:2_000_000]
        except OSError:
            continue
        if "content_sha" in text:
            return ""
    return WORDS["gate_unsaid"]


def dry_run(b: dict, plan: dict, positions: list[dict]) -> dict | None:
    if not plan_of(plan):
        return None
    look = Look(b, plan, positions, "dry")
    real = [pid for pid, p in look.by.items() if not p.get("sample")]
    miss = [pid for pid in real if not look.ready(pid)]
    out: dict[str, Any] = {"missing": len(miss), "of": len(real), "note": WORDS["dry_note"].format(
        n=len(miss), of=len(real)) if miss else "", "why": [{"position": pid, "item": look.by[pid].get("title") or pid,
                                                             "why": look.why(pid)} for pid in miss[:SHOWN]], "shows": []}
    for pid in [x for x in look.by if look.ready(x)][:SHOWN]:
        st = look.states[pid]
        if full := _full(b, st["id"], st["sha"]):
            out["shows"].append({"position": pid, "item": look.by[pid].get("title") or pid, "content": st["id"],
                                 "title": str(full.get("title") or ""), "text": str(full.get("description") or "")[:500],
                                 "pictures": [i.get("id") for i in full.get("images") or [] if isinstance(i, dict)]})
    return out


def pictures_state(b: dict) -> dict:
    plan = X.active_plan(b["id"])
    if not plan_of(plan):
        return {"mode": "", "content": None, "positions": []}
    mode = X.mode_of(b, plan)[0] or ""
    pos = X.open_positions(b)
    look = Look(b, plan, pos, mode or "checklist")
    look.put(pos)
    return {"mode": mode, "content": look.head(), "positions": [
        {"id": p["id"], "price": look.seen.get(p["id"]), "content": p["content"]} for p in pos]}


def full_for(b: dict, ids: Any) -> dict:
    """The command `listing_content`: {position id: its full content} of the caller's own open positions whose content is ready."""
    if not isinstance(ids, list) or not ids or len(ids) > FULL_MAX or not all(isinstance(x, (str, int)) for x in ids):
        raise X.Invalid([WORDS["err"]["positions"].format(most=FULL_MAX)])
    plan = X.active_plan(b["id"]) or X.draft_plan(b["id"])
    if not plan_of(plan):
        raise X.Invalid([WORDS["err"]["plan"]])
    want = {str(x) for x in ids}
    look = Look(b, plan, [p for p in X.open_positions(b) if p["id"] in want], "dry")
    out = {}
    for pid in look.by:
        st = look.states[pid]
        if look.ready(pid) and not _unusable(b, {"content_id": st["id"]}, st["sha"]) and (full := _full(b, st["id"], st["sha"])):
            out[pid] = full
    return out



def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    bid, R = b["id"], WORDS["review"]
    b = db.business(bid) or b

    def say(key: str, n: int, evidence: str) -> None:
        out.append({"check": f"exit_content_{key}", "problem": R[key][0].format(n=n), "evidence": evidence,
                    "fix": R[key][1], "applied": bool(apply)})
    plan = X.active_plan(bid)
    c = plan_of(plan)
    items = _items(bid)
    if items:
        pos = X.open_positions(b)
        look = Look(b, plan or {}, pos, "checklist") if c else None
        bad = [(t, "plan" if not look else "closed" if t["pid"] not in look.by else "same") for t in items
               if not look or t["pid"] not in look.by or
               (look.ready(t["pid"]) and not look.states[t["pid"]]["changed"])]
        if bad:
            if apply and any([_put_away(b, t["id"], why) for t, why in bad]):
                X._items_moved(bid)
            say("items", len(bad), ", ".join(f"#{t['id']}" for t, _ in bad[:5]))
    if c:
        look = Look(b, plan, X.open_positions(b), X.mode_of(b, plan)[0] or "off")
        for key in _tell(look, apply):
            say(key, len(ids := list(_refused(look) if key == "pictures" else _idle(look))), ", ".join(ids[:5]))
    elif apply and db.q1("SELECT 1 FROM tasks WHERE business_id=? AND status='open' AND category IN ('listing_missing',"
                         "'listing_picture')", (bid,)):
        _lc().say_held(b, 0, 0.0)
        _lc().say_pictures(b, "", [])
    q = db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND ref=?", (bid, CONSENT_REF))
    why = "plan" if not c else "off" if not b.get("autopilot_exit") else "yes" if consented(b) else \
        "no" if ((X.consent_record(b) or {}).get("content") or {}).get("on") is False else ""
    if q and why:
        if apply:
            put_question_away(bid, why)
        say("question", 1, f"#{q['id']}")
    elif not q and not why and X.mode_of(b, plan)[0] == "auto":
        tid = ask(b, plan) if apply else None
        if tid:
            say("ask", 1, f"#{tid}")
    rows = _not_ended(bid)
    if rows and _lc() is not None:
        if apply:
            closed(b)
        say("closed", len(rows), ", ".join(r["position_id"] for r in rows[:5]))
    late = db.q("SELECT id, kind, content_sha, position_id FROM exit_prices WHERE business_id=? AND content_sha IS NOT NULL AND "
                "content_sha!='' AND status IN ('confirmed','mismatch') AND mode IN ('auto','member') AND "
                "json_extract(data,'$.content_used') IS NULL ORDER BY id DESC LIMIT ?", (bid, REVIEW_MAX))
    if late and _lc() is not None:
        n = sum(used(b, r["id"]) for r in reversed(late)) if apply else len(late)
        if n and apply:
            pids = {r["position_id"] for r in late}
            px, live = X._prices(bid, list(pids)), {p["id"] for p in X.open_positions(b)}
            gone(b, [x for x in pids if x not in live or (px.get(x) or {}).get("seen") is None], WORDS["gone"]["check"])
        if n:
            say("used", n, ", ".join(f"#{r['id']}" for r in late[:5]))
    return out


def lost_finding(ids: list[int], apply: bool) -> dict:
    R = WORDS["review"]["lost"]
    return {"check": "exit_content_lost", "problem": R[0].format(n=len(ids)), "fix": R[1], "applied": bool(apply),
            "evidence": ", ".join(f"#{i}" for i in ids[:5])}


def lost(ids: list[int]) -> None:
    """Revises whose answer will never come: failed, sent again with the same content after the back-off."""
    for i in ids:
        r = db.q1("SELECT data FROM exit_prices WHERE id=? AND status='sent' AND kind='revise'", (i,))
        if r:
            d = db.jload(r.get("data"), {}) or {}
            db.x("UPDATE exit_prices SET status='failed', data=? WHERE id=? AND status='sent'",
                 (db.jdump({**d, "idem": d.get("idem") or i, "no_answer": True, "error": WORDS["lost"]}), i))
