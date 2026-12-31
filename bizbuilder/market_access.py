from __future__ import annotations

import contextlib
import re
import threading
import time
import uuid
from typing import Any, Callable, Iterable

from fastapi import APIRouter, HTTPException, Request

from . import caller, content_rights as rights, db, events, member_tasks, psl, workflow_schema
from .content_rights import Invalid, Refused

router = APIRouter()

CATEGORY = "listing_site"
REF = "listing-site:"
READ_ON = "2026-12-27"
FILES_MAX = 24
SIDE_MAX = 4000
EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif", "image/avif": "avif",
       "image/heic": "heic"}

VENUES: dict[str, dict[str, Any]] = {
    "ebay": {"entry": "ebay-seller", "parts": 2, "link": "https://developer.ebay.com/my/keys", "browser": True,
             "source": "https://developer.ebay.com/api-docs/sell/static/inventory/managing-image-media.html",
             "closed": "https://www.ebay.com/help/policies/member-behaviour-policies/user-agreement?id=4259"},
    "etsy": {"entry": "etsy-seller", "parts": 2, "link": "https://www.etsy.com/developers/register", "browser": True,
             "source": "https://developer.etsy.com/documentation/tutorials/listings/",
             "closed": "https://community.etsy.com/forum/announcements-290/topic/"
                       "updated-nov-6-important-updates-to-ai-on-etsy-190573/"},
    "shopify": {"entry": "shopify-seller", "parts": 1, "link": "https://admin.shopify.com", "browser": True,
                "source": "https://shopify.dev/docs/api/admin-graphql/latest/mutations/fileCreate"},
    "amazon": {"entry": "", "link": "", "browser": True,
               "source": "https://developer-docs.amazon/sp-api/docs/submit-media",
               "closed": "https://developer-docs.amazon/sp-api/docs/submit-media"},
    "bricklink": {"entry": "", "link": "", "browser": True, "site": "bricklink.com",
                  "source": "https://www.bricklink.com/help.asp?helpID=26"},
}

WORDS: dict[str, Any] = {
    "title": "Marketplaces",
    "intro": "What the robots need to put pictures on each marketplace. You only need the ones you sell on.",
    "states": {"ready": "Ready", "missing": "Not set up", "manual": "By hand", "later": "Not in this version"},
    "waits": "The task for it is waiting on your Tasks page.",
    "button": {"set_up": "Set up", "again": "Enter it again", "allow": "Let the robot do it", "change": "Change my answer"},
    "venue": {
        "ebay": {
            "why": "eBay takes pictures from programs only through its own interface. With this key the robots put your "
                   "pictures and listings there. Without it the robot can fill in the listings in its "
                   "browser once you allow it, or you add them on eBay yourself.",
            "put": "**Username / login**: the App ID. **Password / key / secret**: the Cert ID, one space, then the "
                   "refresh token.",
            "steps": ["Open eBay’s developer page and sign in. If you have no developer account, create one: eBay checks it "
                      "first.",
                      "Under “Application Keys” create the keys for Production. You need the App ID and the Cert ID.",
                      "Under “User Tokens” sign in as your seller account and get a token. Allow it to manage your "
                      "inventory. You need the refresh token: it lasts about 18 months.",
                      "Save all three here."],
        },
        "etsy": {
            "why": "Etsy takes pictures from programs only through its own interface. With this key the robots put your "
                   "pictures and listings there. Without it the robot can fill in the listings in its "
                   "browser once you allow it, or you add them on Etsy yourself.",
            "put": "**Username / login**: the keystring. **Password / key / secret**: the shared secret, one space, then "
                   "the refresh token.",
            "steps": ["Open Etsy’s developer page, sign in as your shop, and create an app for your own shop.",
                      "Etsy checks the app. Then it shows a keystring and a shared secret.",
                      "Give the app access to your shop, with the rights “listings_r” and “listings_w”. You need the "
                      "refresh token. Etsy has no button for this: its page “Authentication” explains it, and it takes "
                      "some technical knowledge.",
                      "Save all three here."],
        },
        "shopify": {
            "why": "With this key the robots put your pictures and products into your own Shopify shop. Without it you add "
                   "them there yourself.",
            "put": "**Username / login**: your shop’s address, like your-shop.myshopify.com. **Password / key / secret**: "
                   "the access token.",
            "steps": ["Open your Shopify admin and go to Settings, then Apps. Create an app for your own shop.",
                      "Allow it to write files and products (“write_files” and “write_products”), then install it.",
                      "Copy its Admin API access token. Shopify shows it only once.",
                      "Save it here, with your shop’s address."],
        },
        "amazon": {
            "why": "Amazon takes no picture files from programs. It wants public web addresses of the pictures, and this "
                   "version does not make them. The robot can fill in the listings in its browser once you allow it, or you "
                   "add the pictures in Seller Central yourself.",
        },
        "bricklink": {
            "why": "We found no way for programs to add pictures to BrickLink.",
        },
    },
    "site": {
        "new": "You add the pictures there yourself, or you let the robot fill in the listings in its browser.",
        "yes": "The robot may fill in listings on {site} in its browser. That is for a few listings, not for thousands.",
        "no": "You said that the robot does not fill in listings on {site}. You add the pictures there yourself.",
        "away": "You put the question about {site} away. Until you answer it, you add the pictures there yourself.",
    },
    "ready": "The key is saved (“{entry}”). The first upload shows whether it works.",
    "partly": "Something is missing in the entry “{entry}”. {put}",
    "refused": "The saved key (“{entry}”) does not work any more: {why}. Get a new one from {venue} and save it here.",
    "kept": {"ready": "The app keeps this access and renews it (“{entry}”).",
             "waits": "{venue} does not accept the access “{entry}” at the moment. The app gets it again.",
             "trouble": "Your listings cannot go to {venue} at the moment: it does not accept the access. The app gets it again.",
             "task": "There is something for you to do: open the task."},
    "trouble": {"missing": "Your listings cannot go to {venue} yet: the access is not set up.",
                "partly": "Your listings cannot go to {venue} yet: something is missing in the saved key.",
                "refused": "Your listings cannot go to {venue}: it did not accept the saved key any more."},
    "task": {
        "vault_robot": "The robot adds: {why}",
        "site": "May the robot fill in listings on {site} in its browser?",
        "site_body": "A robot of “{name}” can put listings on {site} for you. It opens the pages in its browser, fills in "
                     "the texts and adds your pictures, on your account there.\n\nThis is for a few listings, not for "
                     "thousands.\n\nA listing that waits for your look on the Pictures page waits here too. Every other one "
                     "goes online there without asking you again.\n\n* **{yes}**: from now on it may do so on {site}.\n* **{no}**: it prepares the pictures "
                     "and texts, and you add them there.\n\nYou can change your answer later: open the business, then Pictures, then the set-up.",
        "yes": "Yes, the robot may", "no": "No, I add them myself",
        "bell": "May the robot fill in listings on {site}?",
        "over": "This question is settled.",
        "need_bell": "“{name}”: listings wait because the access to {venue} is missing or no longer works.",
    },
    "said": {
        "yes": "Saved. The robot may fill in listings on {site}.",
        "no": "Saved. The robot does not fill in listings on {site}.",
        "request": "The task is on your Tasks page, with the steps and a button to the place where you save the key.",
        "ask": "The question is on your Tasks page.",
    },
    "note": {
        "yes": "The member allows it: a robot may fill in listings on {site} in the browser, and `hcb browser upload SELECTOR "
               "--image ID` works there now. For a few listings, never for thousands.",
        "no": "The member said no: no robot fills in listings on {site}. Prepare the pictures and texts, and tell the "
              "member where they are. They add them themselves.",
    },
    "event": {"asked": "asked whether a robot may fill in listings on {site}",
              "yes": "{by} allowed listings on {site} in the robot’s browser",
              "no": "{by} did not allow listings on {site} in the robot’s browser"},
    "err": {
        "venue": "{venue}: no marketplace of this list, and no website’s address",
        "ready": "The key for {venue} is saved already.",
        "later": "There is nothing to set up for {venue} in this version.",
        "archived": "This business is archived. Unarchive it first.",
    },
    "robot": {
        "selector": "browser upload: name the file field on the page, or the button that opens its file window (a CSS "
                    "selector)",
        "ids": "browser upload: --image ID, the numbers of this business’s pictures (`hcb image list`)",
        "many": "browser upload: at most {n} pictures at once",
        "pay": "refused: this robot only pays. It uploads nothing.",
        "one": "browser upload: either --image ID… (this business’s pictures) or --file FOLDER/PATH… (files of the member’s "
               "own computer), not both",
        "files_where": "browser {cmd}: these are files of the member’s own computer, and this business’s browser does not run "
                       "there now. `hcb browser link` says where a site opens. This business’s pictures go up with --image",
        "files_many": "browser upload: at most {n} files at once",
        "files_none": "The member let robots take no folder of their computer here. This business’s pictures go up with "
                      "--image, if Business Builder’s files are allowed (`app`).",
        "files_how": "Upload one with `hcb browser upload SELECTOR --file FOLDER/PATH`: the folder’s id, then the path in it.",
        "no_page": "browser upload: no page is open. Open the form first (`hcb browser open URL`)",
        "payment": "refused: this is a payment company’s page ({host}). Nothing is uploaded there.",
        "ebay": "refused: eBay allows no robots on its pages ({source}, read {day}). Pictures go there through eBay’s own "
                "interface. The access is the member’s Vault entry “{entry}”: `{asks}` asks for it. "
                "Without it the member adds the pictures themselves. How: skills/listing-images.md",
        "etsy": "refused: Etsy prohibits listings made by bots ({source}, read {day}). Pictures go there through Etsy’s own "
                "interface, and the member approves every listing. The access is the member’s Vault entry “{entry}”: `{asks}` "
                "asks for it. Without it the member adds the pictures themselves. How: "
                "skills/listing-images.md",
        "amazon": "refused: pictures go to Amazon through its own interface, as public web addresses ({source}, read "
                  "{day}). This version does not make those. The member adds the pictures in Seller Central. How: "
                  "skills/listing-images.md",
        "no_site": "refused: {host} is not one website, so the member cannot be asked about it",
        "new": "refused for now: the member has not said yet whether a robot may fill in listings on {site}.",
        "asked": "refused for now: the member is asked once whether a robot may fill in listings on {site} (task #{id}). Go "
                 "on with other work: a note tells you the answer.",
        "away": "refused: the member put the question about {site} away. They can answer it in the business’s Pictures tab, "
                "in the set-up. Until then they add the pictures themselves.",
        "no": "refused: the member said that no robot fills in listings on {site}. Prepare the pictures and texts, and tell "
              "them where they are.",
        "picture": "picture #{id}: {why}",
        "unchecked": "picture #{id}: an AI tool changed it, and nobody has compared it with the real product yet. The "
                     "member looks at it on the Pictures tab.",
        "copy": "picture #{id}: it looks like another photo here that is not the member’s, and nobody has looked at both yet. "
                "The member looks at it on the Pictures tab.",
        "shop": "The member has the question (a task). Go on with other work.",
        "credit": "The permission asks for this line in the listing’s text. Write it there before you send the listing: {lines}.",
        "logo": "picture #{id}: it shows the supplier’s logo, and {why}",
        "listing": "picture #{id}: it belongs to the listing “{title}” ({key}), and that one is not ready: {why} Put it on "
                   "the page when `hcb listing check {key}` calls it ready.",
        "big": "browser upload: together the pictures are larger than {mb} MB. Upload fewer at once, or make them ready for the "
               "marketplace first (`hcb image prepare`)",
        "library": "picture #{id}: a photo goes out only without what the camera wrote into it, and that needs the picture "
                   "library (Pillow), which is not installed here",
        "done": "Look at the page: the pictures may still be loading (`hcb browser wait`, `hcb browser shot`). Nothing is "
                "sent or published yet. Once the listing is online: `hcb listing online --url ADDRESS`, so that somebody looks after it.",
        "emit": "hcb browser upload: {n} into {site}",
        "files_done": "Look at the page: the files may still be loading (`hcb browser wait`, `hcb browser shot`). Nothing is "
                      "sent or published yet. If they are a listing’s pictures: once it is online, `hcb listing online --url "
                      "ADDRESS`, so that somebody looks after it.",
        "files_emit": "hcb browser upload: {n} from the member’s computer into {site}",
        "account": "“{entry}” keeps the key of the marketplace’s interface, never the account’s password. So this task is only "
                   "about the account. Ask for the key too: `{asks} --why \"…\"`.",
        "savekey": "refused: “{entry}” needs more than one value, and the member enters them. Save this key under another "
                   "name, and say with `--left` that the access “{entry}” is still to be set up.",
    },
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS content_sites (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  site TEXT NOT NULL,
  allowed INTEGER NOT NULL DEFAULT 0,
  answered_by TEXT NOT NULL DEFAULT '',
  answered_at REAL NOT NULL,
  UNIQUE (business_id, site)
);
CREATE TABLE IF NOT EXISTS market_refusals (
  business_id TEXT NOT NULL,
  entry TEXT NOT NULL,
  why TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL,
  PRIMARY KEY (business_id, entry)
);
""")
TABLES = ("content_sites", "market_refusals")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))

_asking = threading.Lock()



def site_of(host: Any) -> str:
    return psl.etld1(rights.host_of(host) or "")


def venue_of(host: Any) -> str:
    h = rights.host_of(host) or ""
    if rights.covers("myshopify.com", h):
        return "shopify"
    labels = h.split(".") if psl.error() else site_of(h).split(".")[:1]
    return next((k for k in VENUES if k in labels), "") or rights.venue(site_of(h))


def _name(site: str) -> str:
    v = venue_of(site)
    return rights.venue_name(v) if v in VENUES else site


def _answer_of(bid: str, site: str) -> dict | None:
    return db.q1("SELECT * FROM content_sites WHERE business_id=? AND site=?", (bid, site))


def _put_away(bid: str, site: str) -> bool:
    return bool(db.q1("SELECT 1 FROM tasks WHERE business_id=? AND category=? AND ref=? AND created_by=? AND "
                      "status='dismissed' AND about!=''", (bid, CATEGORY, REF + site, member_tasks.BY)))


def browser_upload(b: dict, host: str) -> tuple[bool, str]:
    """May a robot put pictures into the pages of `host` in its browser?"""
    W, v, site = WORDS["robot"], venue_of(host), site_of(host)
    if v in VENUES and not VENUES[v]["browser"]:
        return False, W[v].format(source=VENUES[v]["closed"], day=rights._day_words(READ_ON), entry=VENUES[v]["entry"],
                                  asks=_asks(VENUES[v]["entry"] or ""))
    if not site or psl.is_public_suffix(site) and "." in site:
        return False, W["no_site"].format(host=rights.host_of(host) or "this page")
    said, name = _answer_of(b["id"], site), _name(site)
    if said:
        return (True, "") if said["allowed"] else (False, W["no"].format(site=name))
    if t := member_tasks.find(CATEGORY, REF + site, b["id"]):
        return False, W["asked"].format(site=name, id=t["id"])
    return False, W["away" if _put_away(b["id"], site) else "new"].format(site=name)



def ask_site(b: dict, host: str, *, again: bool = False, run_id: str | None = None) -> int | None:
    """The member's one question about a site: its task, or None when they decided already or put it away."""
    T, site, bid = WORDS["task"], site_of(host), b["id"]
    ref, name = REF + site, _name(site)
    if open_ := member_tasks.find(CATEGORY, ref, bid):
        return open_["id"]
    if not again and _answer_of(bid, site):
        return None
    if again or not _put_away(bid, site):
        member_tasks.close(CATEGORY, ref, bid)
    tid = member_tasks.put(CATEGORY, ref, T["site"].format(site=name),
                           T["site_body"].format(site=name, name=rights._line(b["name"], 80), yes=T["yes"], no=T["no"]),
                           bid=bid, options=[T["yes"], T["no"]], about="ask", bell="" if again else T["bell"].format(site=name),
                           still=lambda: again or not _answer_of(bid, site))
    if tid:
        if not again:
            events.emit("tool", WORDS["event"]["asked"].format(site=site), business_id=bid, run_id=run_id)
        events.state(bid, rights.SIGNAL)
    return tid


def _site_refuse(t: dict, op: str, answer: str) -> str | None:
    """A click on the question: settled when the site is one no robot's browser is let on."""
    if VENUES.get(venue_of(t["ref"].removeprefix(REF)), {}).get("browser") is False:
        member_tasks.close(CATEGORY, t["ref"], t["business_id"], WORDS["task"]["over"])
        return member_tasks.WORDS["over"]
    return None


def _site_answer(t: dict, answer: str) -> str:
    from . import watch
    b, site = db.business(t["business_id"]), t["ref"].removeprefix(REF)
    key, by = "yes" if member_tasks.pick(t, answer) == WORDS["task"]["yes"] else "no", t.get("answered_by") or caller.MEMBER
    with db._write_lock:
        db.x("INSERT INTO content_sites (business_id, site, allowed, answered_by, answered_at) VALUES (?,?,?,?,?) ON "
             "CONFLICT (business_id, site) DO UPDATE SET allowed=excluded.allowed, answered_by=excluded.answered_by, "
             "answered_at=excluded.answered_at", (b["id"], site, int(key == "yes"), by, time.time()))
    events.emit("tool", WORDS["event"][key].format(by=by, site=site), business_id=b["id"])
    text = WORDS["note"][key].format(site=_name(site))
    if not member_tasks.answered_for(b["id"], CATEGORY, t["ref"], site, "list lists listing listings upload uploads picture pictures photo photos "
                                     "publish put file files fill market marketplace", text):
        with contextlib.suppress(HTTPException):
            watch.add_note(b, {"text": text}, rights.APP)
    events.state(b["id"], rights.SIGNAL)
    return WORDS["said"][key].format(site=_name(site))


member_tasks.register(CATEGORY, refuse=_site_refuse, answer=_site_answer)



def _named(b: dict | None) -> dict[str, str]:
    """{marketplace: the Vault entry the exit plan names for it}: it goes before the table's."""
    if b:
        from . import execution, exit_content
        with contextlib.suppress(Exception):
            plan = exit_content.plan_of(execution.active_plan(b["id"]) or execution.draft_plan(b["id"])) or {}
            if account := str(plan.get("account") or "").strip():
                return {rights.venue(plan.get("venue")): account}
    return {}


def holds_key(name: Any, bid: Any = None) -> bool:
    """Whether this Vault entry holds the access of a marketplace's interface: one of the table's, or the one the selling plan names for such a marketplace."""
    from . import vault
    name = str(name or "").strip()
    return name in vault.LISTING_ENTRIES or bool(name and bid) and any(
        a == name and VENUES.get(v, {}).get("entry") for v, a in _named(db.business(str(bid))).items())


def _asks(entry: str, b: dict | None = None) -> str:
    """The robot's command for the access of the marketplace that uses this entry: the app gets it by itself where it knows the site (connect_oauth.cards)."""
    from . import connect_oauth, connections
    sites = [f"{v}.com" for v, name in [*_named(b).items(), *((v, x["entry"]) for v, x in VENUES.items())] if name == entry]
    if connections.offered() and sites and sites[0] in connect_oauth.cards():
        return f"hcb connect request {sites[0]} --vault {entry}"
    return f"hcb vault request {entry}"


def _held(b: dict | None, v: str, named: dict[str, str]) -> tuple[str, str]:
    from . import vault
    entry = named.get(v) or VENUES[v]["entry"]
    if vault.kept(entry, b["id"] if b else None):
        return "ready" if vault.met(entry, b["id"] if b else None) else "waits", entry
    row = vault.met(entry, b["id"] if b else None)
    if not row:
        return "missing", entry
    if b and (no := _refusal(b["id"], entry)) and no["at"] > vault.saved_at(row):
        return "refused", entry
    if entry != VENUES[v]["entry"]:
        return "ready", entry
    user = str(row.get("username") or "").strip()
    whole = user and len(vault.secret(row["name"]).split()) >= VENUES[v]["parts"]
    if v == "shopify" and ("@" in user or "." not in user):
        whole = False
    return "ready" if whole else "partly", entry


def _refusal(bid: str, entry: str) -> dict | None:
    return db.q1("SELECT * FROM market_refusals WHERE business_id=? AND entry=?", (bid, entry))


def _kept_task(bid: str | None, entry: str) -> dict | None:
    """The one task about an access the app keeps and the marketplace refuses (connections.py makes it), when it is open."""
    from . import connections, vault
    conn = connections.of_name((vault.kept(entry, bid) or {}).get("name") or "")
    return db.q1("SELECT * FROM tasks WHERE ref=? AND status='open' ORDER BY id DESC LIMIT 1", (f"connection:{conn['id']}",)) \
        if conn else None


def refused(b: dict, entry: Any, why: Any) -> None:
    """The marketplace did not take the key of this entry (the kit's prepare(), through the command `image_hosted`)."""
    from . import connections, vault
    entry = str(entry or "").strip()[:120]
    if (kept := vault.kept(entry, b["id"])):
        connections.refused(kept["name"], rights._line(why, 200))
        events.state(b["id"], rights.SIGNAL)
        return
    row = vault.met(entry, b["id"]) if entry else None
    had = _refusal(b["id"], entry)
    if not row or had and had["at"] > vault.saved_at(row):
        return
    db.x("INSERT INTO market_refusals (business_id, entry, why, at) VALUES (?,?,?,?) ON CONFLICT (business_id, entry) DO UPDATE "
         "SET why=excluded.why, at=excluded.at", (b["id"], entry, rights._line(why, 200), time.time()))
    events.state(b["id"], rights.SIGNAL)


def works(bid: str, entry: Any) -> None:
    """A picture went up with this entry: what was refused is over."""
    if _refusal(bid, str(entry or "").strip()):
        db.x("DELETE FROM market_refusals WHERE business_id=? AND entry=?", (bid, str(entry).strip()))
        events.state(bid, rights.SIGNAL)


def need(b: dict, venue: str, write: bool = True) -> int | None:
    from . import vault
    v = rights.venue(venue)
    if not VENUES.get(v, {}).get("entry"):
        return None
    state, entry = _held(b, v, _named(b))
    if state in ("ready", "waits"):
        return None
    last = db.q1("SELECT id, status, created_at FROM tasks WHERE business_id=? AND vault_name=? ORDER BY (status='open') DESC, id DESC "
                 "LIMIT 1", (b["id"], entry))
    row = vault.met(entry, b["id"])
    since = (_refusal(b["id"], entry) or {}).get("at") if state == "refused" else vault.saved_at(row) if row else 0
    if last and last["status"] == "open":
        return None
    if last and last["created_at"] >= (since or 0) and (state != "missing" or last["status"] == "dismissed"):
        return None
    if not write:
        return 1
    try:
        tid = request(b, v, rights.APP)
    except (Refused, Invalid):
        return None
    db.notify(b["id"], "warn", WORDS["task"]["need_bell"].format(name=rights._line(b["name"], 80), venue=rights.venue_name(v)),
              task_id=tid)
    return tid


def trouble(b: dict, venue: str) -> dict | None:
    """Why the listings cannot go to this marketplace, for the pages: {text, button, href, venue} — None when its key is there, or it needs none."""
    v = rights.venue(venue)
    if not VENUES.get(v, {}).get("entry"):
        return None
    state, entry = _held(b, v, _named(b))
    if state == "ready":
        return None
    if state == "waits":
        t = _kept_task(b["id"], entry)
        text = WORDS["kept"]["trouble"].format(venue=rights.venue_name(v))
        return {"venue": v, "text": f"{text} {WORDS['kept']['task']}" if t else text, "button": "",
                "href": _task_href(t["business_id"], t) if t else ""}
    t = _request_of(b["id"], entry)
    text = WORDS["trouble"][state].format(venue=rights.venue_name(v))
    return {"venue": v, "text": f"{text} {WORDS['waits']}" if t else text, "href": _task_href(b["id"], t),
            "button": "" if t else WORDS["button"]["set_up" if state == "missing" else "again"]}


def _request_of(bid: str, entry: str) -> dict | None:
    return db.q1("SELECT * FROM tasks WHERE business_id=? AND status='open' AND vault_name=? ORDER BY id DESC LIMIT 1",
                 (bid, entry))


def _why(v: str, more: str = "") -> str:
    """A Vault request's text: what it is for and where each value goes (the Vault page shows the first lines), then the steps, then what a robot added."""
    W = WORDS["venue"][v]
    steps = "\n".join(f"{n}. {s}" for n, s in enumerate(W["steps"], 1))
    return "\n\n".join(x for x in (W["why"], W["put"], steps,
                                   WORDS["task"]["vault_robot"].format(why=more) if more.strip() else "") if x)


def fill(name: str, kind: str, why: str, url: str) -> tuple[str, str, str]:
    """(kind, why, url) of a robot's `hcb vault request NAME`: for one of this table's entries the marketplace's steps and page; any other name as it came."""
    v = next((k for k, x in VENUES.items() if x["entry"] and x["entry"] == name), "")
    return ("api_key", _why(v, why), VENUES[v]["link"]) if v and kind in ("", "api_key", "login") else (kind, why, url)


def registering(ctx: dict, body: dict) -> tuple[dict, str]:
    """`hcb register …` before it runs: a new account's password, or a key alone, never goes into the entry that holds a marketplace's access."""
    from . import agent_api
    a, W = body.get("args") if isinstance(body.get("args"), dict) else {}, WORDS["robot"]
    bid = ctx.get("business_id")
    if body.get("op") == "savekey" and holds_key(a.get("name"), bid):
        raise agent_api.Bad(W["savekey"].format(entry=str(a["name"]).strip()))
    name = str(a.get("vault") or "").strip()
    if body.get("op") != "request" or not name:
        return body, ""
    if not holds_key(name, bid):
        return body, ""
    return {**body, "args": {k: v for k, v in a.items() if k != "vault"}}, W["account"].format(
        entry=name, asks=_asks(name, db.business(str(bid or ""))))


def request(b: dict, venue: str, by: str) -> int:
    from . import agent_api, vault
    err, v = WORDS["err"], rights.venue(venue)
    if b["status"] == "archived":
        raise Refused(err["archived"])
    web = "." in str(venue) and VENUES.get(v, {}).get("browser") is not False
    if web or v not in VENUES or not VENUES[v]["entry"]:
        site = site_of(venue) if web or v not in VENUES else VENUES[v].get("site")
        if v in VENUES and not VENUES[v]["browser"]:
            raise Refused(err["later"].format(venue=rights.venue_name(v)))
        if v in VENUES and not site:
            raise Refused(err["later"].format(venue=rights.venue_name(v)))
        if not site or "." not in site or psl.is_public_suffix(site) or not re.fullmatch(r"[a-z0-9.:-]{3,253}", site):
            raise Invalid(err["venue"].format(venue=rights._line(venue, 60)))
        return ask_site(b, site, again=True)
    with _asking:
        state, entry = _held(b, v, _named(b))
        if same := _request_of(b["id"], entry):
            return same["id"]
        if state == "waits":
            if same := _kept_task(b["id"], entry):
                return same["id"]
            raise Refused(WORDS["kept"]["waits"].format(venue=rights.venue_name(v), entry=entry))
        if state == "ready":
            raise Refused(err["ready"].format(venue=rights.venue_name(v)))
        again, link, now = state != "missing", VENUES[v]["link"], time.time()
        who = "member" if caller.is_member(by) else by
        tid = db.insert("tasks", {"business_id": b["id"], "list": "checklist",
                                  "title": vault.request_title(entry, "api_key", again),
                                  "body": vault.request_body(entry, "api_key", _why(v), link), "links": "[]",
                                  "owner": "user", "category": "registration", "status": "open", "created_by": who,
                                  "vault_name": entry, "created_at": now, "updated_at": now})
        agent_api._vault_link_task(tid, entry, "api_key", b["id"], link, replace=again)
    for s in ("checklist", "tasks", rights.SIGNAL):
        events.state(b["id"], s)
    return tid


def _asked_sites(bid: str) -> list[str]:
    own = {x.get("site") for x in VENUES.values()}
    seen = [r["s"] for r in db.q(
        "SELECT site s FROM content_sites WHERE business_id=? UNION SELECT substr(ref, ?) s FROM tasks WHERE business_id=? "
        "AND category=? AND created_by=? AND (status='open' OR about!='') ORDER BY s",
        (bid, len(REF) + 1, bid, CATEGORY, member_tasks.BY))]
    return [s for s in seen if s not in own and VENUES.get(venue_of(s), {}).get("browser") is not False]


def _task_href(bid: str, t: dict | None) -> str:
    return f"#/b/{bid}/tasks?q={t['id']}" if t else ""


def _site_row(b: dict | None, site: str) -> dict:
    """How the robot's browser stands on a site: {state, words, href, button, task}."""
    S, B, name = WORDS["site"], WORDS["button"], _name(site)
    said = _answer_of(b["id"], site) if b else None
    t = member_tasks.find(CATEGORY, REF + site, b["id"]) if b else None
    how = ("yes" if said["allowed"] else "no") if said else "away" if b and not t and _put_away(b["id"], site) else "new"
    return {"state": "ready" if how == "yes" else "manual",
            "words": S[how].format(site=name) + (f" {WORDS['waits']}" if t else ""), "task": t["id"] if t else None,
            "href": _task_href(b["id"], t) if b else "", "button": "" if t or not b else B["change" if said else "allow"]}


def view(b: dict | None = None) -> list[dict]:
    """Every marketplace and what it needs, for a business (without one: whether an entry of the table's name is saved): [{venue, name, state, words, steps, href, button, task, source, read_on}]."""
    out, B, named = [], WORDS["button"], _named(b)
    for v, x in VENUES.items():
        W = WORDS["venue"][v]
        r = {"venue": v, "name": rights.venue_name(v), "state": "later", "words": W["why"], "steps": [], "href": "",
             "button": "", "task": None, "source": x["source"], "read_on": READ_ON}
        if x["entry"]:
            state, entry = _held(b, v, named)
            t = _request_of(b["id"], entry) if b and state != "ready" else None
            from . import vault
            if vault.kept(entry, b["id"] if b else None):
                t, words = _kept_task(b["id"] if b else None, entry), WORDS["kept"][state].format(venue=r["name"], entry=entry)
                r.update(state="ready" if state == "ready" else "missing", words=f"{words} {WORDS['kept']['task']}" if t else words,
                         task=t["id"] if t else None, href=_task_href(t["business_id"], t) if t else "")
            elif state == "ready":
                r.update(state="ready", words=WORDS["ready"].format(entry=entry))
            else:
                words = W["why"] if state == "missing" else WORDS["partly"].format(entry=entry, put=_plain(W["put"])) if \
                    state == "partly" else WORDS["refused"].format(venue=rights.venue_name(v), entry=entry,
                                                                   why=(_refusal(b["id"], entry) or {}).get("why") or "?")
                r.update(state="missing", words=f"{words} {WORDS['waits']}" if t else words,
                         steps=[*W["steps"], _plain(W["put"])], task=t["id"] if t else None,
                         href=_task_href(b["id"], t) if t else x["link"],
                         button="" if t or not b else B["set_up" if state == "missing" else "again"])
        elif x.get("site"):
            row = _site_row(b, x["site"])
            r.update({**row, "words": f"{W['why']} {row['words']}"})
        out.append(r)
    for site in _asked_sites(b["id"]) if b else ():
        out.append({"venue": site, "name": site, "steps": [], "source": "", "read_on": "", **_site_row(b, site)})
    return out


def _plain(s: str) -> str:
    return s.replace("**", "")



def _chain(book: Any, iid: int) -> list[dict]:
    """A picture and all it was made from."""
    ids, out = [iid], []
    for i in ids:
        if r := book.row(i):
            out.append(r)
        ids += [x["parent_id"] for x in book.links(i) if x["parent_id"] and x["parent_id"] not in ids]
    return out


def _held_back(b: dict, up: dict[int, list[dict]], venue: str, site: str = "") -> dict[int, dict]:
    from . import listing_content
    known = venue in listing_content.VENUES and venue != listing_content.OTHER
    places = (venue,) if known else (site, listing_content.OTHER)
    rows_ = [{**r, "pics": set(db.jload(r["images"], []))} for r in db.q(
        "SELECT * FROM listing_content WHERE business_id=? AND images!='[]' ORDER BY id", (b["id"],))]
    out = {}
    for i, chain in up.items():
        mine = {x["id"] for x in chain}
        its = [r for r in rows_ if r["pics"] & mine] or [r for r in rows_ if r["pics"] & {x["id"] for x in db.q(
            f"WITH RECURSIVE m(id) AS (SELECT value FROM json_each(?) UNION SELECT l.image_id FROM image_links l JOIN m ON "
            "l.parent_id=m.id) SELECT id FROM m", (db.jdump(sorted(mine)),))}] if rows_ else []
        its = next((x for p in places if (x := [r for r in its if r["venue"] == p])), None) or [r for r in its if r["state"] != "refused" or r["note"]]
        if its and not any(r["state"] in ("ready", "used") for r in its):
            out[i] = its[0]
    return out


def _faults(b: dict, ids: Iterable[int], venue: str, site: str) -> tuple[list[str], list[str]]:
    from . import images, listing_content
    W, book, out = WORDS["robot"], images.Book(b["id"]), []
    chains = {i: _chain(book, i) for i in ids}
    held = _held_back(b, chains, venue, site)
    for i, up in chains.items():
        ok, why = images.usable(i, use=venue)
        if not ok:
            out.append(W["picture"].format(id=i, why=why))
        elif any(r["check_state"] == "not_checked" for r in up):
            out.append(W["copy" if all(r["kind"] == "upload" for r in up if r["check_state"] == "not_checked") else
                         "unchecked"].format(id=i))
        elif any(r["logo"] == "yes" for r in up):
            ok, why = images.usable(i, use=venue, kind="logos")
            if not ok:
                out.append(W["logo"].format(id=i, why=why[:1].lower() + why[1:]))
        if ok and (r := held.get(i)):
            out.append(W["listing"].format(id=i, title=rights._line(r["title"], 80), key=r["item_key"],
                                           why=listing_content.waits_for(r)))
    if out:
        return out, []
    stop, lines, ask = listing_content.upload_terms(b, ids, venue, site)
    if ask:
        listing_content.ask_shops(b, ask)
    return [W["picture"].format(id=i, why=" ".join([*dict.fromkeys(why), *([W["shop"]] if ask else [])]))
            for i, why in stop.items()], lines


def _file(b: dict, r: dict, n: int) -> dict:
    """The picture as a file for the page: a name that says nothing, and nothing a camera wrote into it (where and when the photo was taken)."""
    from . import images
    raw, mime = images.content(r), r["mime"]
    if r["kind"] not in ("listing", "made"):
        if not images.library():
            raise Refused(WORDS["robot"]["library"].format(id=r["id"]))
        d = images.folder_of(b, images.SUBDIRS["listing"])
        out = d / f".prepare-{uuid.uuid4().hex[:12]}.part"
        try:
            got = images.child({"op": "prepare", "path": str(images.file_of(r)), "out": str(out), "trim": False,
                                "side": SIDE_MAX, "alpha": True})
            raw, mime = out.read_bytes(), "image/png" if got["ext"] == "png" else "image/jpeg"
        finally:
            with contextlib.suppress(OSError):
                out.unlink()
        if r["ai"]:
            raw = images.with_ai_mark(raw, r["ai"])
    return {"name": f"picture-{n}.{EXT.get(mime, 'jpg')}", "mimeType": mime, "buffer": raw}


def _may(ctx: dict, cmd: str) -> dict:
    """The business of a robot that may put files into its browser's page now (anyone else is refused)."""
    from . import agent_api, autopay, browser, registration_run
    b = agent_api._b(ctx)
    bid = b["id"]
    if autopay.pay_robot_of(ctx) is not None:
        raise agent_api.Bad(WORDS["robot"]["pay"])
    if why := agent_api.role_refusal("image_fetch", {}, ctx):
        raise agent_api.Bad(why)
    ok, why = browser.robot_may(cmd, bid)
    lock = "" if not ok else autopay.browser_lock(bid, ctx.get("run_id")) or \
        registration_run.browser_lock(bid, ctx.get("run_id"))
    if not ok or lock:
        raise agent_api.Locked(why if not ok else lock, browser.control(bid))
    return b


def _page(ctx: dict, bid: str, cmd: str) -> tuple[str, str]:
    """(address, host) of the page as the browser has it now, never what the robot says of it."""
    from . import agent_api, browser, cloud_browser
    agent_api._browser_link(ctx, bid, "upload", None)
    agent_api._browser_lease(ctx, bid, "upload", None, False)
    cls = cloud_browser.lease_class(bid, "robot", pay=False, script=bool(ctx.get("script")))
    try:
        url = str((browser.call("page_url", business_id=bid, run_id=ctx.get("run_id"), actor="robot", _robot_cmd=cmd,
                                _lease_class=cls, timeout=30) or {}).get("url") or "")
    except browser.HumanInControl as e:
        raise agent_api.Locked(agent_api._browser_words(e), browser.control(bid)) from None
    except browser.Temporary as e:
        raise agent_api.BrowserTemporary(agent_api._browser_words(e)) from None
    except Exception as e:
        raise agent_api.Bad(f"browser {cmd} failed: {agent_api._browser_words(str(e) or type(e).__name__)}") from None
    host = browser.host_of(url) if re.match(r"(?i)https?://", url) else ""
    if not host:
        raise agent_api.Bad(WORDS["robot"]["no_page"].replace("browser upload", f"browser {cmd}", 1))
    if browser.payment_host(host):
        raise agent_api.Bad(WORDS["robot"]["payment"].format(host=host))
    return url, host


def files_of_browser(ctx: dict, args: dict) -> dict:
    from . import agent_api, browser, browser_link
    b, W = _may(ctx, "files"), WORDS["robot"]
    bid, folder, path = b["id"], rights._line(args.get("folder"), 60), str(args.get("path") or "").strip().strip("/")
    if path:
        try:
            path = browser_link.folder_path(path)
        except ValueError as e:
            raise agent_api.Bad(str(e)) from None
    if not (browser.on_member(bid) or browser.link_needed(bid, "upload", None)):
        raise agent_api.Bad(W["files_where"].format(cmd="files"))
    _, host = _page(ctx, bid, "files")
    if VENUES.get(venue_of(host), {}).get("browser") is False:
        raise agent_api.Bad(browser_upload(b, host)[1])
    site = browser_link._site_name(host)
    if folder:
        got = agent_api.link_call(bid, lambda: browser_link.list_uploads(bid, site, folder, path))
        return {"ok": True, "site": site, **got, "note": W["files_how"]}
    got = agent_api.link_call(bid, lambda: browser_link.list_uploads(bid, site))
    rules = agent_api.link_call(bid, lambda: browser_link.upload_rules(bid))
    rule = rules["sites"].get(site) or rules["rule"]
    return {"ok": True, "site": site, "allowed": {k: rule[k] for k in ("mode", "types", "ext", "app")}, **got,
            "note": W["files_how"] if got["folders"] else W["files_none"]}


def upload_from_browser(ctx: dict, args: dict) -> dict:
    from . import agent_api, browser, browser_forms, browser_link, images, listing_content, live_watch
    from .agent_api import Bad
    W, sel = WORDS["robot"], rights._line(args.get("selector"), 500)
    ids, paths = args.get("image"), args.get("file")
    if not sel:
        raise Bad(W["selector"])
    if ids and paths:
        raise Bad(W["one"])
    if not isinstance(paths or ids, list) or not (paths or ids):
        raise Bad(W["ids"])
    b = _may(ctx, "upload")
    bid = b["id"]
    if paths:
        try:
            files = [browser_link.folder_file(p) for p in dict.fromkeys(map(str, paths))]
        except ValueError as e:
            raise Bad(str(e)) from None
        if not (browser.on_member(bid) or browser.link_needed(bid, "upload", None)):
            raise Bad(W["files_where"].format(cmd="upload --file"))
    else:
        files, ids = [], rights.robot_say(lambda: images._ids(b, ids))
    if len(files or ids) > FILES_MAX:
        raise Bad(W["files_many" if files else "many"].format(n=FILES_MAX))
    url, host = _page(ctx, bid, "upload")
    v, credit = venue_of(host), []
    ok, why = browser_upload(b, host)
    if VENUES.get(v, {}).get("browser") is False:
        raise Bad(why)
    if not files:
        faults, credit = _faults(b, ids, v, site_of(host))
        if faults:
            raise Bad(faults)
    if not ok:
        if ask_site(b, host, run_id=ctx.get("run_id")):
            why = browser_upload(b, host)[1] or why
        raise Bad(why)
    size = 0
    for n, i in enumerate(() if files else ids, 1):
        files.append(rights.robot_say(lambda i=i, n=n: _file(b, images.row(i, b), n)))
        size += len(files[-1]["buffer"])
        if size > browser_forms.UPLOAD_MAX:
            raise Bad(W["big"].format(mb=browser_forms.UPLOAD_MAX // 1048576))

    def put(**where: str) -> dict:
        return agent_api.browser_worker(ctx, "upload", files=files, private=False, expect_host=host, **where)
    try:
        got = put(selector=sel)
    except agent_api.FormRefused as e:
        if e.code != "not_file":
            raise
        got = put(via=sel)
    guard = {"guard": got["guard"]} if got.get("guard") else {}
    said = got.get("note") or ""
    if paths:
        n = "1 file" if len(files) == 1 else f"{len(files)} files"
        agent_api._emit(ctx, "tool", W["files_emit"].format(n=n, site=site_of(host)))
        return {"ok": True, "files": [f"{f['folder']}/{f['path']}" for f in files], "site": site_of(host),
                "note": f"{W['files_done']} {said}".strip(), **guard}
    agent_api._emit(ctx, "tool", W["emit"].format(n=images.count(len(files)), site=site_of(host)))
    live_watch.pictures_put(bid, time.time())
    listing_content.uploaded(b, ids, venue=v, page=url.split("#", 1)[0].split("?", 1)[0])
    note = " ".join([*([W["credit"].format(lines=rights._and(f"“{x}”" for x in credit))] if credit else []), W["done"]])
    return {"ok": True, "images": ids, "files": [f["name"] for f in files], "site": site_of(host),
            "note": f"{note} {said}".strip(), **guard}



def review(b: dict, now: float, apply: bool) -> list[dict]:
    """What a restore, an update of the table or a stop at the wrong moment left: [{check, problem, evidence, fix, applied}]."""
    out: list[dict] = []

    def found(check: str, problem: str, evidence: str, fix: str, do: Callable[[], Any]) -> None:
        if apply:
            do()
        out.append({"check": check, "problem": problem, "evidence": evidence, "fix": fix, "applied": apply})

    def shut(site: str) -> bool:
        return VENUES.get(venue_of(site), {}).get("browser") is False
    for r in db.q("SELECT * FROM market_refusals WHERE business_id=?", (b["id"],)):
        from . import vault
        row = vault.met(r["entry"], b["id"])
        if not row or vault.saved_at(row) >= r["at"]:
            found("market_refusals", f"the refused key “{r['entry']}” was saved again or is gone", f"at {round(r['at'])}",
                  "forget the refusal", lambda e=r["entry"]: works(b["id"], e))
    for r in db.q("SELECT * FROM content_sites WHERE business_id=?", (b["id"],)):
        if r["allowed"] and shut(r["site"]):
            found("listing_sites", f"{r['site']} is on the list of allowed sites, but no robot's browser is let on it",
                  f"content_sites {r['id']}", "delete the answer",
                  lambda i=r["id"]: db.x("DELETE FROM content_sites WHERE id=?", (i,)))
    for t in db.q("SELECT * FROM tasks WHERE business_id=? AND category=? AND created_by=? AND status='open'",
                  (b["id"], CATEGORY, member_tasks.BY)):
        site = t["ref"].removeprefix(REF)
        said = _answer_of(b["id"], site)
        if shut(site) or said and said["answered_at"] > t["created_at"]:
            found("listing_sites", f"the question about {site} is open though it is settled", f"task #{t['id']}",
                  "close it", lambda ref=t["ref"]: member_tasks.close(CATEGORY, ref, b["id"], WORDS["task"]["over"]))
    return out



@router.get("/api/businesses/{bid}/access")
def get_access(bid: str, req: Request):
    b, open_ = rights.business_of(bid), not rights.guest(req)
    member = open_ and caller.is_member(caller.label(req))
    rows_ = view(b)
    if not member:
        rows_ = [{**r, "href": "", "button": "", "task": None, **({} if open_ else {"steps": []})} for r in rows_]
    return {"rows": rows_, "member": member,
            "words": {k: WORDS[k] for k in ("title", "intro", "states")}}


@router.post("/api/businesses/{bid}/access/{venue}")
def post_access(bid: str, venue: str, req: Request):
    by, b = rights.member_of(req), rights.business_of(bid, write=True)
    tid = rights.say(lambda: request(b, venue, by))
    asked = db.q1("SELECT vault_name FROM tasks WHERE id=?", (tid,)) or {}
    return {"ok": True, "task": tid, "said": WORDS["said"]["request" if asked.get("vault_name") else "ask"]}
