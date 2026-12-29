from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, content_rights as rights, db, image_make, images

router = APIRouter()

STEP_KEYS = ("account", "key", "limit", "rights", "venues", "make")
OWN = STEP_KEYS[:3]

WORDS: dict[str, Any] = {
    "title": "Pictures",
    "intro": "The pictures and texts of your listings, and who allowed you to use them.",
    "parts": {"review": "Listings", "pictures": "Pictures", "permissions": "Permissions", "setup": "Set-up"},
    "parts_aria": "Parts of this page",
    "guest": "You are a guest here. Only the owner of this app can change something on this page.",
    "agent": "Only the owner of this app decides what is on this page, on their own screen.",
    "archived": "This business is archived. Unarchive it if you want to change something here.",
    "failed": "This part did not load.", "again": "Try again", "loading": "Loading …",
    "cancel": "Cancel", "close": "Close", "save": "Save", "nothing": "Nothing was changed.",
    "all": "All", "prev": "Previous page", "next": "Next page", "page": "{a} to {b} of {n}",
    "tick_all": "Tick all on this page", "ticked": "{n} ticked", "elsewhere": "{n} of them on other pages",
    "untick": "Untick all", "no_file": "This picture cannot be shown.",
    "missing": "Please fill in: {what}.",
    "asked_why": "You want to use their photos and texts in your listings.",
    "asked": "The letter is ready. Read it, then send it or copy it.",
    "not_there": "This is not on the page any more. It was changed or removed meanwhile.",
    "start": {
        "title": "Good pictures and texts sell your goods",
        "text": "The robots can prepare the pictures and the text of every listing. You see all of them here, the ones that need your look first, "
                "and nothing of somebody else is used without their written permission.",
        "guest": "There is nothing here yet.",
        "photos": "Give the robots photos to work with",
        "photos_text": "Add your own photos of what you sell. If a supplier has photos you want to use, you need their "
                       "written permission first.",
        "photos_go": "Add your own photos", "rights_go": "Use a supplier’s photos",
        "key": "If you like: let an image model make more pictures",
        "key_text": "It cuts your product out on a white background or shows it in use. That needs a key from OpenRouter. "
                    "About 1,000 pictures cost $10.",
        "key_go": "Show me how", "key_done": "The key is there.",
        "have_pictures": ("1 picture is here.", "{n} pictures are here."),
        "have_permissions": ("1 permission is here.", "{n} permissions are here."),
        "asked": ("1 permission is asked for, and not confirmed yet.", "{n} permissions are asked for, and not confirmed yet."),
        "asked_go": "Look at it",
        "make": "Let the robots make the listings’ pictures and texts",
        "make_text": "The button appears here as soon as this business has goods to list.",
    },
    "review": {
        "states": {"": "All", "look": "Waits for your look", "draft": "Not ready yet", "ready": "Ready to list",
                   "refused": "Cannot be listed yet", "used": "Online"},
        "state": "Show", "venue": "Marketplace", "search": "Search by title or item",
        "none": "No listing matches this.",
        "none_look": "Nothing waits for you. Choose “All” to see every listing.",
        "guest_has": ("1 listing is here. Only the owner of this app sees its text and pictures.",
                      "{n} listings are here. Only the owner of this app sees their texts and pictures."),
        "empty": "No listing has pictures or a text yet.",
        "tick": "Tick “{title}”",
        "approve": "Approve the ticked", "approve_n": "Approve the ticked ({n})",
        "approve_tip": "You looked at the pictures and the text of each ticked listing, and they are right",
        "back": "Send back with a note", "back_n": "Send back with a note ({n})",
        "back_title": ("Send this listing back", "Send {n} listings back"),
        "back_label": "What should be changed?",
        "back_hint": "The robot that writes the listings reads this.",
        "back_need": "Write in a few words what should be changed.", "back_go": "Send back",
        "looked": "I looked at their pictures ({n})",
        "looked_tip": "The pictures that were changed by AI show your product as it is",
        "none_ticked": "Tick a listing first.", "none_approve": "None of the ticked listings waits for your yes.",
        "edit": "Change it", "title": "Title", "text": "Text", "count": "{n} of {max} characters",
        "count_free": "{n} characters", "first": "Put first", "out": "Take out", "first_one": "First picture",
        "more": "Add a picture", "more_title": "Add pictures to this listing",
        "more_text": "Tick the ones that show this item. They come after the pictures it has.",
        "more_go": ("Put it in the listing", "Put {n} in the listing"), "more_none": "Tick a picture first.",
        "more_empty": "No other picture can be used now.", "more_new": "Add new photos",
        "saved_over": "This listing was changed while you were writing. What you wrote is still here. If you save it now, "
                      "it replaces the new version below.",
        "now": "The new version", "too_long": "The title is too long for {venue}: at most {max} characters.",
        "whole": "Show the whole text ({n} more characters)", "less": "Show less",
        "no_text": "No text yet.", "no_title": "No title yet", "no_pictures": "No pictures yet.",
        "hidden": "Only the owner of this app sees the text and the pictures.",
        "problems": "Why it cannot be listed yet", "waits": "What it waits for", "warnings": "Good to know",
        "details": "Details", "category": "Category", "condition": "Condition", "item": "Item",
        "unit": "This is one single item: {unit}",
        "approved": "You approved it on {day}.", "approved_plain": "You approved it.",
        "listed": "It is on {venue} now.", "changed": "It is on {venue} with an older version of this.",
        "was_changed": "It was changed after you ticked it. Look at it again.",
        "updated": "Last changed on {day}",
    },
    "make": {
        "button": ("Make pictures for 1 listing", "Make pictures for {n} listings"),
        "button_free": ("Make the title and text for 1 listing", "Make titles and texts for {n} listings"),
        "tip": "Shows first what it costs. Nothing is made before you say so",
        "title": "Make pictures for your listings",
        "n": "For how many listings", "n_hint": "At most {n}. Start with a few and look at them.",
        "kinds": "Pictures for each listing", "model": "Model", "price": "{name}, {usd} for 1,000",
        "wait": "Asking for the price …", "go": "Make them for about {usd}", "go_free": "Start",
        "blocked": "Before this can start:", "notes": "Good to know:",
        "asked": "A robot has started. It changes your selling system, and tests it first.",
        "bad_n": "Choose a number from 1 to {n}.", "bad_kind": "Choose a whole number of pictures for each kind.",
        "changed": "The price changed while you were looking. This is the price now.",
    },
    "pics": {
        "filters": {"": "All pictures", "unknown": "Nobody said yet where they are from",
                    "unlooked": "Changed by AI, nobody looked yet", "upload": "Added as files", "web": "From websites",
                    "made": "Made with AI or cut out", "listing": "Prepared for a marketplace", "held": "On hold",
                    "rejected": "Rejected"},
        "show": "Show", "site": "From", "any_site": "Any website", "unlooked": "Nobody compared it yet",
        "none": "No picture matches this.",
        "empty": "No pictures yet. Add your own photos, or a permission for a supplier’s.",
        "empty_guest": "No pictures yet.", "big": "The picture, large",
        "guest_has": ("1 picture is here. Only the owner of this app sees it.",
                      "{n} pictures are here. Only the owner of this app sees them."),
        "shows": "Which item do they show?", "shows_none": "Not one item in particular",
        "shows_hint": "Type a few letters of its name and choose it. Do they show several items? Then leave this empty and name "
                      "each file like its item, or add the photos item by item. Otherwise a robot has to guess.",
        "shows_unknown": "Choose an item from the list, or leave the field empty.",
        "shows_go": "Say which item they show", "shows_title": "Which item do these pictures show?",
        "shows_text": "It counts for all the pictures you ticked. Leave the field empty when they show no item in particular.",
        "working": "{n} pictures are being fetched or made now.", "working_one": "1 picture is being fetched or made now.",
        "tick": "Tick picture {id}", "open": "Look at picture {id}: {badge}",
        "tick_unknown": "Tick pictures to say where they are from.",
        "nobody_said": "Nobody has said yet where it is from.",
        "own": "These are my own photos",
        "own_tip": "You took them yourself or they were made for you. You say so for every ticked picture.",
        "this_item": "They show the very item I sell",
        "this_item_tip": "Tick this only when the photos show exactly the piece the buyer gets, not one like it. Used goods "
                         "and listings on Etsy need such photos.",
        "covered": "A permission covers them …", "covered_title": "Which permission covers them?",
        "covered_label": "Permission", "covered_go": "Save",
        "covered_text": "Choose the permission of the company the pictures come from. If it is not in the list, add it "
                        "under Permissions first.",
        "sure_title": "Please look again",
        "sure_own": ("Yes, it is my own photo", "Yes, these are my own photos"),
        "sure_grant": ("Yes, it is covered", "Yes, they are covered"),
        "looked": "They show my product as it is",
        "looked_tip": "You looked at the ticked pictures that were changed by AI, and the product is the same",
        "reject": "Reject", "reject_title": ("Reject this picture", "Reject {n} pictures"),
        "reject_text": "It is not used any more, and nothing that was made from it either. You can take that back.",
        "reject_label": "Why? (you may leave this empty)", "restore": "Take back",
        "add": "Add photos", "add_text": "PNG, JPEG, WebP or GIF, at most {mb} MB each.", "choose": "Choose photos",
        "drop": "Drop your photos here", "drop_hint": "You can also drop photos anywhere on this page.",
        "drop_one": "Leave out {name}", "and_more": "and {n} more",
        "whose": "Where are they from?", "mine": "These are my own photos", "theirs": "A permission covers them",
        "own_hint": "You took them yourself, or they were made for you.",
        "need_permission": "Photos of a supplier need their written permission first. Add it under Permissions.",
        "send": ("Add 1 photo", "Add {n} photos"), "send_none": "Add photos", "sending": "Adding {i} of {n} …",
        "sent": "{n} added.", "left": "These were not added, or are on hold:", "none_chosen": "Choose at least one photo.",
        "too_big": "{name} is larger than {mb} MB.", "not_picture": "{name} is not a picture this page takes.",
        "size": "{w} × {h} px", "added": "Added on {day}", "added_by": "Added on {day} by {who}",
        "unit": "For the item {unit}", "check": {"not_checked": "Nobody has compared it with the original yet.",
                                                 "ok": "It was compared with the original: the product is the same."},
        "whole": "Open it alone", "older": "Next picture", "newer": "Previous picture",
    },
    "rights": {
        "text": "A supplier’s photos, texts and logos belong to the supplier. The robots use them only as far as a "
                "permission you confirmed here allows it.",
        "add": "Add a permission", "add_title": "Add a permission", "empty": "No permissions yet.",
        "add_have": "I have it in writing already",
        "add_have_hint": "You add the letter or the contract, and tick what it allows.",
        "add_ask": "I still have to ask for it",
        "add_ask_hint": "A letter with all the questions is prepared. You read it, then send or copy it.",
        "add_go": "Go on", "saved": "Saved.",
        "until": "until {day}", "follows": "This continues permission {id}.",
        "why": "The robot says what it needs it for: {why}", "note": "Note", "end_why": "Why it ended: {why}",
        "ended": "Ended on {day}", "confirmed": "You confirmed it on {day}.",
        "letter": "The letter that asks for it", "letter_to": "To (e-mail)", "letter_subject": "Subject",
        "letter_body": "Text", "letter_text": "Change what you like. Nothing is sent before you press the button.",
        "letter_none": "Do you still have to ask for it? A letter with a question for everything can be prepared.",
        "letter_read": "Read the letter",
        "letter_make": "Prepare a letter", "letter_make_tip": "A letter with a question for everything you may need. You "
                                                              "read it before it is sent",
        "letter_sign_gap": "Put your name and company at the end of the letter first.",
        "letter_copy": "Copy the letter", "letter_copy_tip": "To send it from your own mail program",
        "letter_copy_self": "The browser did not allow copying. The text is selected: press Ctrl+C.",
        "letter_copied": "Copied. Paste it into a new mail.",
        "letter_send": "Send it from my mailbox", "letter_send_tip": "Sends exactly this text from {address}",
        "letter_ask": "Send this letter?", "letter_ask_text": "It goes to {to}, from your mailbox {address}.",
        "letter_ask_go": "Send it",
        "letter_marked": "I sent it myself", "letter_marked_tip": "The app then waits for the answer",
        "letter_save": "Save the letter", "letter_on": "Sent on {day}.",
        "letter_unsure": "Nobody knows whether this letter arrived. Look in the Sent folder of your mailbox.",
        "letter_found": "It is in my Sent folder", "letter_failed": "It was not sent: {why}",
        "letter_sending": "It is being sent now.",
        "proofs": "The answer or the contract", "proofs_text": "Add what they wrote to you: the mail as a file, a PDF, a "
                                                               "picture of the letter, or the text itself.",
        "proofs_none": "Nothing was added yet.", "proof_open": "Download", "proof_drop": "Remove",
        "proof_drop_ask": "Remove “{name}” from this permission?",
        "proof_file": "Choose a file", "proof_file_hint": "Or drop it here: a saved mail (.eml), PDF, PNG or JPEG, at most "
                                                          "10 MB.",
        "proof_paste": "Paste the text instead", "proof_text": "The text of the letter", "proof_sender": "Who wrote it "
                                                                                                         "(e-mail address)",
        "proof_date": "The day it was written", "proof_add": "Add this text", "proof_from": "from {sender}",
        "proof_day": "written on {day}",
        "table": "What it allows", "table_hint": "Whatever nobody wrote down is not allowed.",
        "table_none": "Nothing yet. When you have their answer, tick here what it allows.",
        "read_from": "The letter says: “{quote}”",
        "edit": "Change what it allows", "edit_first": "Tick what it allows",
        "edit_hint": "Tick only what the letter says. What you do not tick is not allowed.",
        "names": "Which ones", "names_hint": "Separate the names with commas.", "every": "All of them",
        "other_names": "Others", "choose": "Please choose",
        "warnings": "Look at this again before you confirm",
        "lacks": "Before you can confirm it:", "confirm_title": "Confirm it", "confirm": "Confirm this permission",
        "confirm_text": "From then on the robots may use what is allowed above, and nothing else.",
        "refuse": "They said no", "refuse_title": "They said no", "refuse_text": "The robots then use other photos and "
                                                                                 "texts, and do not ask again for now.",
        "refuse_label": "What did they say? (you may leave this empty)",
        "withdraw": "Withdraw it", "withdraw_title": "Withdraw this permission",
        "withdraw_text": "All pictures and texts that need it are put on hold at once. This cannot be undone: you would "
                         "need a new permission.",
        "withdraw_label": "Why? (you may leave this empty)", "withdraw_after": "Listings that use them",
        "again": "Ask for it again", "again_tip": "Prepares a new permission with the same questions, for example because "
                                                  "this one ends soon",
        "host": "Does {host} belong to {who} too?",
        "host_text": "{site} shows pictures that are kept at this address. They are not used until you say yes.",
        "host_seen": "Seen on: {page}", "host_yes": "Yes, it belongs to them", "host_no": "No",
        "changed": "This permission was changed meanwhile. Read it again, then decide.",
    },
    "setup": {
        "title": "Set-up", "text": "You need the first three steps only if an image model should make pictures for you.",
        "settings": "Open Settings",
        "spend": "Spent on pictures", "spend_left": "That leaves room for about {pictures} pictures, or {listings} listings "
                                                    "with {per} pictures each, today.",
        "spend_none": "Today’s limit is reached. Pictures that wait go on by themselves tomorrow, or when you raise it.",
        "spend_change": "Change the limit",
        "venues": "Marketplaces", "venues_text": "What each marketplace needs before the robots can put pictures there.",
        "venue_steps": "What to do", "venue_rules": "What {venue} asks of pictures and texts",
        "venue_source": "Read there on {day}", "venue_link": "Open the page", "venue_task": "Open the task",
        "venue_states": {"ready": "Ready", "missing": "Not set up", "manual": "By hand", "later": "Not yet"},
        "consent": "May the app put these titles, texts and pictures on your listings?",
        "consent_text": {"plain": "The automatic listing is on. Until you say yes, it lists your goods without what is on "
                                  "this page.",
                         "held": "The automatic listing is on. New listings wait until you say yes."},
        "consent_yes": "Yes, allow it",
        "consent_where": "Whether the app puts these titles, texts and pictures on your listings by itself is set under "
                         "Execute.",
        "to_execute": "Open Execute",
        "shops": "Where your shops sell",
        "shops_text": "A supplier can allow their photos and texts for some countries only. Then they may be shown only in a "
                      "shop that sells nowhere else.",
        "shop_yes": "Yes, only there", "shop_no": "No, it sells elsewhere too",
        "shop_open": "Nothing with these photos and texts is listed there until you answer.",
        "s_rights_text": "Under Permissions you add a supplier’s written permission, under Pictures your own photos.",
        "s_rights_none": "Nothing yet.",
        "s_venues_text": "The list below says how each one stands.",
        "s_key": "Create an API key with a credit limit and paste it under Settings",
        "s_make": "Let the robots make pictures and texts for your listings",
        "to_rights": "Open Permissions", "to_pictures": "Open Pictures",
    },
}

_FORM: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("who", (("grantor_name", "text"), ("grantor_org", "text"), ("grantor_role", "text"), ("grantor_contact", "text"),
             ("basis", "choice"))),
    ("where", (("sites", "list"), ("asset_hosts", "list"))),
    ("what", (("photos", "yes"), ("texts", "yes"), ("logos", "yes"))),
    ("use", (("marketplaces", "venues"), ("own_site", "yes"), ("ads", "yes"))),
    ("change", (("crop", "yes"), ("background", "yes"), ("translate", "yes"), ("ai_edit", "yes"),
                ("ai_providers", "names"), ("ai_training", "yes"))),
    ("limits", (("auto_download", "yes"), ("territory", "text"), ("valid_from", "day"), ("valid_until", "day"),
                ("after_end", "choice"), ("credit_line", "text"), ("scope_note", "long"))),
)
FORM_WORDS: dict[str, Any] = {
    "groups": {"who": "Who gives it", "where": "For which websites", "what": "What you may use", "use": "Where you may show "
               "it", "change": "What may be done with it", "limits": "Limits"},
    "labels": {"grantor_name": "Name", "grantor_org": "Company", "grantor_role": "Position", "grantor_contact":
               "E-mail or phone", "basis": "Whose are the photos and texts?", "valid_from": "First day", "valid_until":
               "Last day", "after_end": "When it ends", "scope_note": "Note for yourself", "credit_line":
               "Text that must be shown with them", "territory": "Countries"},
    "hints": {
        "sites": "Like supplier.com. Separate several with a space.",
        "asset_hosts": "Only if the pictures are kept at another address than the website. You are asked when the robots "
                       "find one.",
        "logos": "Without this, pictures with the supplier’s own logo on them are not used.",
        "ai_edit": "This is needed for pictures in a new setting.",
        "background": "This is needed to cut a product out on white.",
        "ai_providers": "The companies that make pictures or look at them get a copy.",
        "auto_download": "Without this, the robots keep to what the website allows software to fetch.",
        "territory": "Leave it empty when the letter names no countries.",
        "valid_from": "Leave it empty when the letter names no day.",
        "valid_until": "Leave it empty when it has no end.",
        "credit_line": "Leave it empty when they do not ask for one.",
    },
    "basis": {"owns": "They belong to the one who gives the permission",
              "may_sublicense": "The one who gives it may pass on the right to use them"},
}


def form() -> list[dict]:
    """The permission form: [{key, title, fields: [{key, type, label, hint, max, options?}]}]."""
    F, R = FORM_WORDS, rights.WORDS["rows"]
    options = {"basis": F["basis"], "after_end": rights.WORDS["after_end"]}
    return [{"key": group, "title": F["groups"][group], "fields": [
        {"key": k, "type": how, "label": F["labels"].get(k) or R[k], "hint": F["hints"].get(k, ""),
         "max": rights.TEXTS.get(k, 0),
         **({"options": [{"key": o, "label": words} for o, words in options[k].items()]} if k in options else {})}
        for k, how in fields]} for group, fields in _FORM]


def steps(b: dict, now: float | None = None) -> list[dict]:
    C, S, bid = image_make.WORDS["card"], WORDS["setup"], b["id"]
    out = [{**x, "key": k} for k, x in zip(STEP_KEYS, image_make._steps(time.time() if now is None else now))]
    grants = len(rights.rows(b, ("active",)))
    own = db.q1("SELECT COUNT(*) n FROM image_files WHERE business_id=? AND origin='member' AND state<>'rejected'",
                (bid,))["n"]
    made = db.q1(f"SELECT COUNT(*) n FROM image_jobs WHERE business_id=? AND status='done' AND op IN "
                 f"({image_make._marks(image_make.OPS)})", (bid, *image_make.OPS))["n"]
    mine = {
        "rights": (bool(grants or own), " ".join(x for x in (
            C["s_rights_done"].format(n=images.count(grants, C["permissions"])) if grants else "",
            C["s_rights_own"].format(n=own) if own else "") if x) or S["s_rights_text"]),
        "make": (bool(made), C["s_make_done"].format(n=images.count(made)) if made else C["s_make_text"]),
    }
    for x in out:
        x["title"] = S.get(f"s_{x['key']}", x["title"])
        if x["key"] in mine:
            done, x["text"] = mine[x["key"]]
            x["state"] = "done" if done else "todo"
            x["state_label"], x["links"] = C["states"][x["state"]], []
        elif x["key"] == "venues":
            x["text"], x["links"] = S["s_venues_text"], []
    return out


def view(b: dict, *, member: bool = False, guest: bool = False) -> dict:
    """GET …/pictures: everything of the page that belongs to no other route."""
    bid, grants = b["id"], rights.rows(b)
    active = [g for g in grants if g["status"] == "active"]
    n = db.q1("SELECT COUNT(*) n, SUM(check_state='not_checked' AND state<>'rejected') look FROM image_files WHERE "
              "business_id=?", (bid,))
    closed = WORDS["archived"] if b["status"] == "archived" else ""
    return {"words": WORDS, "form": form(), "member": member, "guest": guest,
            "may": member and not closed, "note": closed or ("" if member else WORDS["guest" if guest else "agent"]),
            "sign": rights.WORDS["letter"]["sign"], "file_mb": images.SIZE_MAX >> 20, "per": image_make.PER_LISTING,
            "counts": {"permissions": len(grants), "active": len(active), "open": sum(g["status"] in rights.OPEN for g in grants),
                       "pictures": n["n"], "unknown": images.unknown(bid), "unlooked": n["look"] or 0},
            "sites": sorted({s for g in grants for s in g["sites"]}),
            "covers": [{"id": g["id"], "name": _covers_words(g)} for g in active] if member else [],
            "steps": [x for x in steps(b) if not guest or x["key"] not in OWN], "key": bool(image_make.key()) and not guest,
            "access": _access(b) if member else None}


def _access(b: dict) -> dict | None:
    """What keeps this business's listings off its marketplace (market_access.trouble): the sentence above the listings."""
    from . import listing_content, market_access
    v = listing_content.venue_of(b) if db.q1("SELECT 1 FROM listing_content WHERE business_id=? LIMIT 1", (b["id"],)) else ""
    return market_access.trouble(b, v) if v else None


def _covers_words(g: dict) -> str:
    """A confirmed permission in the list of the ones that may cover a picture."""
    who, sites = rights.who(g), ", ".join(g["sites"])
    return sites if who == sites else f"{who} ({sites})"


@router.get("/api/businesses/{bid}/pictures")
def get_pictures_page(bid: str, request: Request):
    guest = rights.guest(request)
    return view(rights.business_of(bid), member=caller.is_member(caller.label(request)) and not guest, guest=guest)


@router.post("/api/businesses/{bid}/pictures/ask")
def post_ask(bid: str, request: Request, body: dict = Body(default={})):
    """The member asks for a permission: {fields} (content_rights.ASKS: whom, for which website), or {grant_id} for one that is written down already."""
    by, b = rights.member_of(request), rights.business_of(bid, write=True)
    fields = body.get("fields") if isinstance(body.get("fields"), dict) else {}
    if body.get("grant_id") not in (None, ""):
        g = rights.get(b, body["grant_id"])
        if not g:
            raise HTTPException(409, rights.WORDS["err"]["gone"])
        fields = {"sites": g["sites"]}
    got = rights.say(lambda: rights.request(b, {k: v for k, v in fields.items() if v}, why=WORDS["asked_why"], by=by))
    return rights._done(b, got["id"], WORDS["asked"], request)
