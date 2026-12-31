from __future__ import annotations

import contextlib
import hashlib
import json
import math
import re
import threading
import time
import uuid
from typing import Any, Callable, Iterable

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, content_rights as rights, db, events, image_make, images, member_tasks, websearch, workflow_schema
from .content_rights import Invalid, Refused

router = APIRouter()

SIGNAL = rights.SIGNAL
CATEGORY, REF = "listing_review", "listings"
SHOP_CATEGORY, SHOP_REF = "listing_shop", "listing-shop:"
HELD_CATEGORY, HELD_REF = "listing_missing", "listings-missing"
PIC_CATEGORY, PIC_REF = "listing_picture", "listings-pictures"
ROLE = "listings"
STATES = ("draft", "ready", "refused", "used")
OTHER = "other"
AI_LINE = "AI-generated image"
RUN_WORDS, GRAM, SHARE, SHARE_MIN = 12, 5, 0.30, 5
LONG = 20
PAGES_MAX = 3
PAGES_KEPT, PAGE_TTL_S = 60, 3600
INLINE_ROWS, INLINE_PAGES, INLINE_CHARS = 50, 3, 3_000_000
LOOK_ROWS, LOOK_PAGES = 1000, 30
LOOK_TRIES, LOOK_AGAIN_S = 5, 600
SET_MAX = 1000
ACT_MAX = 200
LIST_MAX, PAGE_MAX = 1000, 100
TITLE_MAX, TEXT_MAX, IMAGES_MAX, ASPECTS_MAX = 500, 50_000, 100, 100
WAS_MAX = 5
KINDS = {"cutout": 1, "scene": 2, "size_view": 1, "background": 0}
KIND_MAX = 8
OVER = 1.25
SAYS_S = 600
BACK_TRIES = 3
READ = "2026-12-27"

db.register_schema("""
CREATE TABLE IF NOT EXISTS listing_content (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  item_key TEXT NOT NULL,
  unit_ref TEXT NOT NULL DEFAULT '',
  venue TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  text_source TEXT NOT NULL DEFAULT '{}',
  aspects TEXT NOT NULL DEFAULT '{}',
  category TEXT NOT NULL DEFAULT '',
  condition TEXT NOT NULL DEFAULT '',
  images TEXT NOT NULL DEFAULT '[]',
  sha TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'draft',
  waits TEXT NOT NULL DEFAULT '',

  problems TEXT NOT NULL DEFAULT '[]',
  warnings TEXT NOT NULL DEFAULT '[]',
  checked_at REAL,
  approved_by TEXT NOT NULL DEFAULT '', approved_at REAL,
  approved_sha TEXT NOT NULL DEFAULT '',
  look INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '', note_at REAL,
  seen TEXT NOT NULL DEFAULT '{}',
  seen_after REAL NOT NULL DEFAULT 0,
  was TEXT NOT NULL DEFAULT '{}',
  created_by TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE (business_id, venue, item_key, unit_ref)
);
CREATE INDEX IF NOT EXISTS listing_content_state ON listing_content(business_id, state, id);
CREATE INDEX IF NOT EXISTS listing_content_waits ON listing_content(waits, seen_after) WHERE waits='app';
CREATE TABLE IF NOT EXISTS content_uses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  image_id INTEGER,
  page_url TEXT NOT NULL DEFAULT '',
  grant_id INTEGER,
  content_id INTEGER NOT NULL,
  sha TEXT NOT NULL DEFAULT '',
  position_id TEXT NOT NULL DEFAULT '',
  venue TEXT NOT NULL DEFAULT '',
  venue_ref TEXT NOT NULL DEFAULT '',
  event_id INTEGER,
  listed_at REAL NOT NULL,
  removed_at REAL,
  why TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS content_uses_open ON content_uses(business_id, content_id) WHERE removed_at IS NULL;
CREATE INDEX IF NOT EXISTS content_uses_position ON content_uses(position_id) WHERE removed_at IS NULL;
CREATE INDEX IF NOT EXISTS content_uses_event ON content_uses(event_id);
CREATE TABLE IF NOT EXISTS listing_shops (
  business_id TEXT NOT NULL,
  venue TEXT NOT NULL,
  territory TEXT NOT NULL,
  only INTEGER NOT NULL,

  said_by TEXT NOT NULL DEFAULT '', said_at REAL NOT NULL,
  PRIMARY KEY (business_id, venue, territory)
);
CREATE TABLE IF NOT EXISTS listing_orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  venue TEXT NOT NULL,
  n INTEGER NOT NULL,
  kinds TEXT NOT NULL DEFAULT '{}',
  model TEXT NOT NULL DEFAULT '',
  pictures INTEGER NOT NULL DEFAULT 0, usd REAL NOT NULL DEFAULT 0,
  most_pictures INTEGER NOT NULL DEFAULT 0, most_usd REAL NOT NULL DEFAULT 0,
  back INTEGER NOT NULL DEFAULT 0,
  ordered_by TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS listing_orders_business ON listing_orders(business_id, id);
""")
db.ensure_column("listing_orders", "follows", "INTEGER")
db.ensure_column("listing_orders", "told", "TEXT NOT NULL DEFAULT '[]'")
db.register_post_schema("CREATE INDEX IF NOT EXISTS image_jobs_image ON image_jobs(image_id) WHERE image_id IS NOT NULL")
TABLES = ("listing_content", "content_uses", "listing_shops", "listing_orders")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))

SHOWN = ("venue", "item_key", "unit_ref", "title", "description", "aspects", "category", "condition", "images")
_JSON: dict[str, Any] = {"text_source": {}, "aspects": {}, "images": [], "problems": [], "warnings": [], "seen": {}, "was": {}}



def _rule(key: str, words: str, source: str = "") -> dict:
    return {"key": key, "words": words, "source": source, "read_on": READ if source else ""}


_EBAY = "https://www.ebay.com/help/policies/listing-policies/picture-policy?id=4370"
VENUES: dict[str, dict[str, Any]] = {
    "ebay": {"name": "eBay", "title_max": 80, "pictures": (1, 24), "min_px": 500, "rules": [
        _rule("pictures", "1 to 24 pictures.",
              "https://www.ebay.com/help/selling/listings/adding-pictures-listings?id=4148"),
        _rule("px", "Pictures have at least 500 pixels on the longer side.", _EBAY),
        _rule("clean", "No added text, no border and no watermark on a picture.", _EBAY),
        _rule("used", "A used item is shown with photos of that very item, not with stock photos.", _EBAY),
        _rule("rights", "Photos and texts of others need their written permission.",
              "https://www.ebay.com/help/policies/listing-policies/images-videos-text-policy?id=4240"),
        _rule("address", "Pictures are sent to eBay itself or have an https address.",
              "https://developer.ebay.com/api-docs/sell/static/inventory/managing-image-media.html"),
        _rule("title", "A title has at most 80 characters. The app’s eBay service takes no longer one."),
    ]},
    "etsy": {"name": "Etsy", "title_max": None, "pictures": (1, 20), "min_px": 635, "first_px": True, "rules": [
        _rule("own_photo", "At least one photo of the real item that no tool has changed.",
              "https://community.etsy.com/forum/announcements-290/topic/updated-nov-6-important-updates-to-ai-on-etsy-190573/"),
        _rule("resale", "Reselling mass-produced goods is not allowed on Etsy.",
              "https://help.etsy.com/hc/en-us/articles/360024112614"),
        _rule("pictures", "1 to 20 pictures.", "https://help.etsy.com/hc/en-us/articles/115015628707"),
        _rule("px", "The first photo has at least 635 pixels. See-through parts turn black.",
              "https://help.etsy.com/hc/en-us/articles/115015663347"),
    ]},
    "amazon": {"name": "Amazon", "title_max": None, "pictures": (1, 9), "min_px": 1000, "white": True, "rules": [
        _rule("white", "The first picture is on pure white.",
              "https://sellercentral.amazon.com/seller-forums/discussions/t/0149bdb3-2056-42ce-b0bb-9eef94e3d2b8"),
        _rule("photo", "The first picture is a real photo.",
              "https://sellercentral.amazon.com/seller-forums/discussions/t/7d307048-c966-4194-815a-e8f5c2a50552"),
        _rule("people", "A picture with people made by AI carries the mark “contains-synthetic-performer”.",
              "https://sellercentral.amazon.com/seller-forums/discussions/t/aa0aee06-aff4-497a-a4b6-9b2ebe06f715"),
        _rule("pictures", "One first picture and at most 8 others.",
              "https://developer-docs.amazon/sp-api/docs/submit-media"),
        _rule("address", "Amazon fetches pictures from a public address. This app gives none yet.",
              "https://developer-docs.amazon/sp-api/docs/submit-media"),
        _rule("px", "Pictures have at least 1,000 pixels on the longer side, so that buyers can zoom in.",
              "https://sell.amazon.com/blog/product-photos"),
    ]},
    "bricklink": {"name": "BrickLink", "title_max": None, "pictures": (0, 1), "min_px": 0, "box": (800, 600),
                  "text": False, "rules": [
        _rule("box", "A picture is at most 800 × 600 pixels.", "https://www.bricklink.com/help.asp?helpID=26"),
        _rule("address", "Pictures are uploaded to BrickLink. Pictures from other sites are not shown.",
              "https://www.bricklink.com/help.asp?helpID=26"),
        _rule("pictures", "One picture of your own. Without one, BrickLink shows its catalogue picture."),
    ]},
    "shopify": {"name": "Shopify", "title_max": None, "pictures": (1, 250), "min_px": 0, "box": (4472, 4472), "rules": [
        _rule("box", "A picture is at most 4,472 × 4,472 pixels and 20 MB.",
              "https://shopify.dev/docs/apps/build/online-store/product-media"),
        _rule("ai_mark", "Pictures made with AI keep the mark in their file that says so.",
              "https://support.google.com/merchants/answer/14743464?hl=en"),
        _rule("pictures", "A product without a picture is hard to sell."),
    ]},
    OTHER: {"name": "Another marketplace", "title_max": None, "pictures": (0, 100), "min_px": 0, "rules": [
        _rule("unknown", "The app does not know this marketplace’s rules. Read them before you list there."),
    ]},
}
ALWAYS: tuple[dict, ...] = (
    _rule("first", "The first picture is a real photo, or a real photo cut out on white."),
    _rule("checked", "A picture changed with AI is compared with the real photo, by a robot or by you."),
    _rule("alone", "A picture made by AI shows the product in use or its size, never the product alone."),
    _rule("this_item", "A used item is shown with photos of that very item."),
    _rule("terms", "What a permission asks for is kept: the credit, the countries, no logos."),
    _rule("ai_label", f"The text says “{AI_LINE}” when a picture shows the product made, not photographed.",
          "https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=OJ%3AC_202606005"),
)

WORDS: dict[str, Any] = {
    "state": {"draft": "Waits for your look", "ready": "Ready to list", "refused": "Cannot be listed yet", "used": "Online"},
    "waits": {"look": "Waits for your look", "robot": "Sent back", "app": "Being checked", "answer": "Needs your answer"},
    "changed": "Changed since it was listed",
    "problem": {
        "title": "It has no title.", "title_long": "The title has {n} characters. {venue} takes at most {most}.",
        "text": "It has no text.",
        "few": "It has no picture.", "many": "It has {n} pictures. {venue} takes at most {most}.",
        "usable": "{pics} cannot be used: {why}",
        "text_gone": "Its text cannot be used: {why}",
        "copied": "The text is copied from {site}: “{passage}”. No permission covers the texts of that site. Write it in "
                  "your own words.",
        "copied_share": "Much of the text is the same as on {site}, for example “{passage}”. No permission covers the texts "
                        "of that site. Write it in your own words.",
        "copied_told": "The text is the wording of {site} in another language: “{passage}”. No permission covers a translation "
                       "of it. Write it in your own words.",
        "markup": "“{what}” cannot be in a listing here. Write plain words.",
        "first": "{pic} comes first and is no real photo. Put a real photo first, or one cut out on white.",
        "first_robot": "{pic} comes first, and only a robot says that it is a photo of the real item. Say so yourself on the "
                       "Pictures page, or put another photo first.",
        "alone": "The product was drawn, not photographed: {pics}. That is only allowed in a picture of it in use, or of its size.",
        "ai_label": "The text has to say “{line}”, because the product was made with AI there: {pics}.",
        "logo": "{pics} shows the logo of {site}, and the permission does not allow logos.",
        "credit": "The permission of {who} asks for this line in the text: “{credit}”.",
        "place": "The permission of {who} is only for {place}. Say whether your {venue} shop sells only there: there is a "
                 "task for it.",
        "place_no": "The permission of {who} is only for {place}, and you said that your {venue} shop sells elsewhere too.",
        "unit": "It is not new, so it needs its own listing for the one piece you have.",
        "this_item": "No photo of this very item: {pics}. A used item needs photos of the piece you sell.",
        "other_item": "In the listing of another piece too: {pics}. Take a photo of this one, or say on the Pictures page which "
                      "piece it shows.",
        "used": "Your records say that this item is “{condition}”, and the listing says it is new.",
        "px": "{pic} is {w} × {h} pixels. {venue} needs at least {min} on the longer side.",
        "box": "{pic} is {w} × {h} pixels. {venue} takes at most {bw} × {bh}.",
        "type": "{pic} is a {ext} file, which {venue} does not take.",
        "another_item": "{pics} shows another item: “{item}”. Take it out of this listing, or say on the Pictures page which "
                        "item it shows.",
        "own_photo": "Etsy needs at least one photo of the real item that no tool has changed, and you have to say that it is "
                     "yours. Press “Change it” and add one.",
        "white": "{pic} comes first and is not on pure white. Amazon needs that: have the product cut out.",
        "ai_mark": "{pic} was made with AI and its file does not say so any more. Have it made again.",
    },
    "look": {
        "yes": "{venue} wants a person to look at each listing. Look at it and approve it.",
        "eyes": "Made with AI, and not compared with the real photo yet: {pics}. Look whether the product is the same.",
        "copy": "Looks like a photo that is here already, and is not the same file: {pics}. Look whether the product is the "
                "same.",
        "unread": "The app could not read {site}, so nobody has compared the text with that page. Look whether the text is in "
                  "your own words.",
        "again": "You sent an earlier version back. Look at this one.",
    },
    "wait": {
        "note": "You sent it back: “{note}” A robot writes it again.",
        "text": "The app still compares its text with the source’s page.",
        "white": "The app still looks at its first picture.",
    },
    "warn": {
        "resale": "Etsy does not allow the resale of mass-produced goods. List this only when you made it, or when it is "
                  "vintage or a craft supply.",
        "clean": "{venue} takes no added text, border or watermark on pictures. Look at the ones made with AI.",
        "address": "Amazon needs pictures at a public address. This app cannot list there by itself yet.",
        "people": "Amazon wants a mark on pictures with people made by AI. Look for people there: {pics}.",
        "links": "The text has a web address, an e-mail address or a phone number. Most marketplaces do not allow that.",
        "unread": "The app could not read {site} to compare the text with it.",
        "white": "The app could not see whether the first picture is on pure white.",
        "few": "It has no picture.", "many": "It has {n} pictures. That may be more than {venue} takes.",
        "unknown": "The app does not know this marketplace’s rules.",
    },
    "pic": "Picture {n} (#{id})", "pics": "Pictures {n}",
    "missing": {
        "none": "It has no listing content yet.", "back": "You sent it back: “{note}”", "draft": "It waits for your look.",
        "app": "It is still being checked.", "refused": "{why}",
        "items": "{n} of its {total} items have no ready listing content.", "one": "This item has no listing content yet.",
    },
    "robot_waits": {"look": "it waits for the member’s look.", "app": "the app still checks it.",
                    "back": "the member sent it back: “{note}”.", "refused": "it breaks a rule."},
    "err": {
        "key": "KEY: the item’s key (`hcb listing list --missing` names them)",
        "venue": "--venue: one of {known}, or the address of the site you list on (example.com)", "title": "--title: what the item is, in one line",
        "title_max": "the title is longer than {n} characters",
        "text": "the text: --text-file FILE (or \"text\" in a line of --file)", "text_max": "the text is longer than {n:,} "
                                                                                          "characters",
        "source": "say where the text is from: --text-from ID (a page saved with `hcb source text`) or --own-text (your own "
                  "words)",
        "both": "--text-from or --own-text, not both", "text_from": "--text-from {id}: this business has no such saved text",
        "images": "--images: the pictures’ numbers, the first one first", "images_max": "at most {n} pictures",
        "image": "picture #{id}: this business has no such picture",
        "aspects": "--aspects: a JSON object of names and values, {n} at most", "line": "{name}: at most {n} characters",
        "active": "“{what}” cannot be in it. The text is plain words and may be set with <p>, <br>, <b>, <i>, <u>, <ul>, <ol>, "
                  "<li>, <h1> to <h6> and nothing else in these; everything else of a listing is plain words",
        "not_own": "--own-text: these are the words of {site} (saved text #{id}), or the same in another language. Write the "
                   "text anew, or say --text-from {id}",
        "secret": "the text has a password, a key or a code of this business in it",
        "none": "no listing: a KEY, or --file with one JSON object a line", "many": "at most {n} listings at once",
        "twice": "{key} is in it twice", "row": "line {n}: {why}",
        "gone": "This listing is not there any more. Reload the page.",
        "find": "no listing content for {key}. `hcb listing list` shows what is there",
        "state": "--state: one of {known}",
        "changed": "It has changed since you opened it. Look at it as it is now.",
        "all_changed": "Nothing was approved: all of it has changed since you opened the page. Look at it again.",
        "note": "Say in a few words what is wrong, so that the robot can do it better.",
        "items": "Tick at least one listing.", "items_max": "At most {n} listings at once.",
        "edit": "Nothing to change was sent.", "shop": "Say yes or no.",
        "n": "How many listings: a number from 1 to {n}.", "kinds": "How many pictures of each kind: 0 to {n}.",
    },
    "said": {
        "approved": "{n} approved.", "approved_wait": "{n} approved. {left} still being checked.",
        "changed": "{n} changed since you opened the page. Look at them again.",
        "refused": "{n} cannot be listed yet. The reason stands beside each.",
        "back": "{n} sent back.", "back_run": "A robot writes them again now. It may make new pictures for up to {usd}.",
        "back_free": "A robot writes them again now.", "back_later": "A robot gets your note as soon as it can: {why}",
        "back_working": "The robot that works on the listings now gets your note.",
        "online": "{n} of them are online already. They stay as they are until the new version is ready.",
        "saved": "Saved.", "saved_look": "Saved. Look at it and approve it.", "saved_no": "Saved. It cannot be listed yet: {why}",
        "shop_yes": "Saved. The listings that needed this answer are checked again.",
        "shop_no": "Saved. Nothing of this permission is listed there.",
        "make": "A robot has started. You find its work here as it goes on.",
        "listings": ("listing", "listings"), "of_them": ("listing is", "listings are"),
    },
    "task": {
        "title": "{n} for your look", "listings": ("listing waits", "listings wait"),
        "body": "The robots prepared listings, and these need a look from you before they go online.\n\nOpen the "
                "Pictures page. Look at the pictures and the text of each, tick what is right and click “Approve the "
                "ticked”. What is wrong you send back with a note.",
        "open": "Look at the listings", "done": "This is done on the Pictures page: open it.",
        "over": "No listing waits for your look.", "bell": "{n} for your look.",
        "held": "{n} not listed yet: the titles, texts and pictures are not ready", "items": ("item is", "items are"),
        "held_body": "The selling system lists these goods as soon as their titles, texts and pictures are ready. Nobody makes "
                     "them now.\n\nOpen the Pictures page and press the blue button at the top. You see what it costs before "
                     "anything starts.",
        "held_back": "You sent back {n}, and the robots ended without a new version. Open it on the Pictures page. Change it "
                     "yourself with “Change it”, or send it back again with a note that says exactly what to do.",
        "held_bell": "{n} not listed yet: the titles, texts and pictures are not ready.",
        "held_done": "This is done on the Pictures page: open it and start the robot there.",
        "held_over": "Nothing waits for its title, text and pictures any more.", "held_open": "Open Pictures",
        "pics": "{venue} did not take a picture of {n}",
        "pics_body": "These listings are ready. They are not online, because {venue} has refused a picture of them for more than a "
                     "day. The app tries again by itself.",
        "pics_one": "“{title}”: {why}",
        "pics_do": "Open the Pictures page and find the listing. Press “Change it”, take that picture out or choose another one, "
                   "and save.",
        "pics_done": "This is over by itself when the pictures are there. Change them on the Pictures page.",
        "pics_over": "No listing waits for a picture any more.",
        "shop": "Does your {venue} shop sell only in {place}?",
        "shop_body": "The permission of {who} for the photos and texts of {site} is only for {place}. A listing with them may "
                     "be online only in a shop that sells nowhere else.\n\nUntil you answer, nothing with them is listed on "
                     "{venue}.",
        "shop_bell": "Some listings need to know where your {venue} shop sells.",
        "shop_keep": "This needs a yes or a no. Until then nothing with these photos and texts is listed there.",
        "shop_yes": "Yes, only there", "shop_no": "No, it sells elsewhere too", "shop_over": "No listing needs this answer.",
    },
    "upload": "Picture {n}, put there on {day}: {page}",
    "make": {
        "title": "Make pictures and texts for your listings",
        "intro": "A robot writes the title and the text of each listing and has its pictures made. The first picture is always "
                 "a real photo.",
        "then": {
            "auto": "A listing that is ready then goes online by itself, because you allowed that. You are asked first only "
                    "about the ones that need your look.",
            "consent": "Nothing goes online by this until you allow it on the Execute page.",
            "none": "Nothing goes online by this.",
        },
        "unused": "The selling plan of this business does not use titles, texts and pictures yet. What is made now stays here "
                  "until it does.",
        "unused_b": "Have a robot add them to the plan",
        "unused_steer": "The member wants the listings to show the titles, texts and pictures of the Pictures page. Add the "
                        "field `content` to exit/plan.json, and have the repricer send what it gets with the kit "
                        "exit/hcb_images.py (skills/listing-images.md). Keep everything else as it is.",
        "title_free": "Make titles and texts for your listings",
        "photo": "There is no photo to start from yet, so no pictures can be made. Add your own photos, or a supplier’s "
                 "permission for theirs. The robot can write the texts, and ask your suppliers.", "photo_b": "Open Pictures",
        "locked": "No new pictures can be made: the permissions you have do not allow it for the suppliers’ photos, and there "
                  "is no photo of your own. The photos are used as they are.",
        "no_cut": "No photo can be cut out on white: the suppliers’ permissions do not allow it for the company that does it. "
                  "It does not say whether it trains its AI on the photos, so a permission has to allow that too.",
        "no_new": "No new pictures can be made from the suppliers’ photos: their permissions do not allow it for this model.",
        "part_b": "See the permissions",
        "free": "The robot can still write the titles and the texts, and use the photos that are there.",
        "goes_on": "{done} of {all} ordered pictures are made. A robot puts the rest on their listings when they are made.",
        "coming": "{done} of {all} pictures you ordered before are made. A robot puts the rest on their listings by itself. What you "
                  "order here comes on top of them.",
        "line_none": "Every item has its listing.", "line": "{n} without a finished listing.", "items": ("item", "items"),
        "estimate": "About {n} for {usd}, never more than {most}.", "estimate_free": "No pictures are made, only texts.",
        "days": "At your daily limit that takes {days} days.",
        "kinds": {
            "cutout": ("On white", "The real photo, cut out on white. The best first picture."),
            "scene": ("In use", "The product in a setting where it is used."),
            "size_view": ("Its size", "The product beside something everybody knows."),
            "background": ("New background", "The product as it is, on a calm background."),
        },
        "venue": "Nobody has said yet where this business sells. The plan for selling on the Execute page says it.",
        "venue_b": "Open Execute",
        "key": "Pictures need your key for OpenRouter.", "key_b": "Set it up",
        "stopped": "OpenRouter does not make pictures for your key at the moment.", "stopped_b": "See why",
        "zero": "Your daily limit for pictures is 0.", "zero_b": "Change the limit",
        "price": "The price of a picture is not known at the moment. Try again in a few minutes.",
        "library": "This computer has no picture library (Pillow), so no pictures can be made here.",
        "working": "A robot works on your listings now.",
        "asks": "The robot for your listings has a question for you.", "asks_b": "Answer it",
        "robots": "No robot can start now: {why}",
        "moved": "The price is {usd} now. Look at it again and start.",
        "changed": "It has changed since you opened this. Look at it again and start.",
        "back": "A robot reads your note and writes them again. It may have new pictures made, for up to {usd} a listing.",
        "back_free": "A robot reads your note and writes them again.",
        "run": "Make listings for {n}", "run_back": "Write listings again: {n}", "run_add": "Add the finished pictures: {n}",
    },
    "refuse": {
        "other": "the listings robot writes listing content and orders pictures: `hcb {cmd}` is not its work. It lists nothing, "
                 "buys nothing and writes to nobody. Needs the member: `hcb ask`; cannot go on: `hcb blocked`",
        "browser": "the listings robot only looks at pages: `hcb browser {cmd}` is not its work",
        "no_order": "no order for pictures stands behind this run",
        "model": "--model {id}: the member chose {chosen}. Leave --model out, or take one of {known} when the permission needs "
                 "a company that does not train on pictures",
        "count": "the member agreed to {most} pictures at most and {had} are ordered: {left} more are possible. Write the "
                 "remaining listings with the pictures you have",
        "usd": "the member agreed to {most} at most and {had} are ordered: this would cost about {usd} more. Write the "
               "remaining listings with the pictures you have",
        "free": "the member ordered texts only: no pictures are made in this run",
        "dearer": "the member agreed to {most} at most for this order, and this picture costs about {usd} now. It was not made",
    },
    "note": {
        "later": "{n} are still compared with their source pages: `hcb listing check KEY` tells how it ended.",
        "unit": "{key} is a line of {n} different items: each needs its own content (--unit with its item id). `hcb listing list "
                "--missing` names them.",
        "unknown": "{key}: no open position has this key.",
        "same": "{key}: nothing in it changed, so what the member wrote about it still stands: “{note}”. Change what they name. Are "
                "you sure that it is right as it is? Then ask them: `hcb ask`.",
    },
    "event": {"set": "{n} written, {ok} ready", "approved": "{n} approved by {by}", "back": "{n} sent back by {by}",
              "make": "“{title}” is queued, asked by {by}"},
    "gone": {"replaced": "a newer version was listed", "closed": "the position is closed"},
    "page": {"title": "Listings", "none": "No listings yet.", "approve": "Approve the ticked", "back": "Send back with a note",
             "note": "What is wrong?", "edit": "Edit", "save": "Save", "cancel": "Cancel", "all": "All", "tick": "Tick",
             "problems": "Why it cannot be listed", "warnings": "Good to know", "make": "Make pictures and texts",
             "start": "Start", "rules": "The rules of {venue}", "source": "read on {day}", "approved": "Approved on {day}",
             "listed": "Online", "pictures": "Pictures a listing", "count": "How many listings", "model": "Made with",
             "guest": "Only the owner of this app sees the listings’ texts and pictures."},
}



def _line(v: Any, cap: int = 0) -> str:
    return rights._line(v, cap)


def _count(n: int, words: tuple[str, str] = WORDS["said"]["listings"]) -> str:
    return images.count(n, words)


def _marks(xs: Iterable[Any]) -> str:
    return ",".join("?" * len(list(xs)))


def _row(r: dict | None) -> dict | None:
    return {**r, **{k: db.jload(r[k], v) or v for k, v in _JSON.items() if k in r}} if r else None


def _sha(r: dict) -> str:
    return hashlib.sha256(json.dumps([r[k] for k in SHOWN], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _wording(r: dict) -> str:
    """What is compared with the sources: the text, and any title or detail so long that it is one."""
    more = [r["title"], *(x for v in r["aspects"].values() for x in (v if isinstance(v, list) else [v]))]
    return "\n".join([r["description"], *(x for x in map(str, more) if len(x.split()) > LONG)]).strip()


def _text_sha(r: dict) -> str:
    """Of what was compared, and with which source it is allowed to agree."""
    return hashlib.sha256(db.jdump([_wording(r), r["text_source"].get("id") or 0]).encode()).hexdigest()[:16]


def _fold(s: Any) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", str(s or "").casefold()).split())


def _place(territory: Any) -> str:
    s = _fold(territory)
    return "" if s in ("worldwide", "world wide", "world", "everywhere", "global", "globally", "all countries", "any") else s


_NEW = re.compile(r"(brand |factory )?(new|sealed|nib|nwt)( (in|with|without) (original |sealed )?(box|tags|packaging))?"
                  r"( other)?")


def is_new(condition: Any) -> bool:
    """Is it sold as new?"""
    s = _fold(condition)
    return not s or bool(_NEW.fullmatch(s))


def venue_at(v: Any) -> str:
    key = rights.venue(v)
    if key in VENUES:
        return key
    from . import market_access
    host = rights.host_of(_line(v, 300)) or ""
    if "." not in host or not (site := market_access.site_of(host)):
        return ""
    key = market_access.venue_of(host)
    return key if key in VENUES else site


def venue_key(v: Any) -> str:
    """… — Invalid with the ones there are."""
    if key := venue_at(v):
        return key
    raise Invalid(WORDS["err"]["venue"].format(known=", ".join(VENUES)))


def rules_of(venue: str) -> dict[str, Any]:
    """What is known of a marketplace."""
    return VENUES.get(venue) or {**VENUES[OTHER], "name": venue or VENUES[OTHER]["name"]}


def _refuses(venue: str, key: str) -> bool:
    """Does the marketplace's rule keep a listing back?"""
    return any(x["key"] == key and x["source"] for x in rules_of(venue)["rules"])


def _same_page(a: str, b: str) -> bool:
    def bare(u: str) -> tuple[str, str]:
        host = rights.host_of(u).removeprefix("www.")
        rest = re.sub(r"^https?://[^/?#]*", "", str(u or "").strip(), flags=re.I).split("#", 1)[0]
        path, _, query = rest.partition("?")
        kept = "&".join(sorted(x for x in query.split("&") if x and not re.match(r"(utm_|gclid|fbclid|ref=|_trk)", x, re.I)))
        return host, f"{path.rstrip('/')}?{kept}"
    return bool(a and b) and bool(bare(a)[0]) and bare(a) == bare(b)



def stock(b: dict, key: str | None = None) -> list[dict]:
    from . import execution
    bid = b["id"]
    rows_ = db.q(f"SELECT id, key, trade_id, qty, market_ref, detail FROM positions WHERE business_id=? AND status IN "
                 f"({_marks(execution.OPEN_POS)}) AND gone_at IS NULL{'' if key is None else ' AND key=?'} ORDER BY opened_at, "
                 "id", (bid, *execution.OPEN_POS, *(() if key is None else (key,))))
    tids = {r["trade_id"] for r in rows_ if r["trade_id"]}
    lines: dict[tuple, dict] = {}
    for tid, t in execution._lines_of(sorted(tids)).items():
        for ln in t["lines"]:
            if isinstance(ln, dict):
                lines.setdefault((tid, str(ln.get("key") or "")), ln)
    placed, out = execution._placed_items(bid, tids), []
    for r in rows_:
        key, detail = str(r["key"] or ""), db.jload(r["detail"], {})
        detail = detail if isinstance(detail, dict) else {}
        ln = lines.get((r["trade_id"], key)) or {}
        got = placed.get((r["trade_id"], key)) or {}
        out.append({"id": r["id"], "key": key, "qty": r["qty"] or 0, "detail": detail, "market_ref": r["market_ref"],
                    "title": _line(ln.get("title") or detail.get("title") or key or r["id"], 200),
                    "url": str(ln.get("url") or detail.get("url") or ""),
                    "condition": _line(ln.get("condition") or detail.get("condition"), 80),
                    **({"items": got["items"]} if got.get("items") else {})})
    return out


def _condition_of(p: dict) -> str:
    detail = p.get("detail") if isinstance(p.get("detail"), dict) else {}
    return _line(p.get("condition") or detail.get("condition"), 80)


def _known(positions: list[dict]) -> list[dict]:
    """The positions with the condition their trade's line names, where their own record says none."""
    from . import execution
    need = [p for p in positions if not _condition_of(p) and p.get("trade_id") and "condition" not in p]
    lines = {(tid, str(ln.get("key") or "")): ln.get("condition") for tid, t in execution._lines_of(
        sorted({p["trade_id"] for p in need})).items() for ln in t["lines"] if isinstance(ln, dict)} if need else {}
    return [{**p, "condition": _line(c, 80)} if (c := lines.get((p.get("trade_id"), str(p.get("key") or "")))) and
            not _condition_of(p) else p for p in positions] if lines else positions


def _units(p: dict) -> list[dict]:
    """The listings one position needs: one for each item of a grouped line, one for a used piece, else the item's."""
    key = str(p.get("key") or "")
    if p.get("items"):
        return [{"key": key, "unit": str(i.get("venue_item_id") or ""), "title": _line(i.get("title") or p.get("title"), 200),
                 "url": str(i.get("url") or ""), "condition": _line(i.get("condition") or _condition_of(p), 80),
                 "qty": i.get("units") or 0} for i in p["items"] if isinstance(i, dict) and i.get("venue_item_id")]
    used = not is_new(_condition_of(p))
    return [{"key": key, "unit": str(p["id"]) if used else "", "title": _line(p.get("title"), 200),
             "url": str(p.get("url") or ""), "condition": _condition_of(p), "qty": p.get("qty") or 0}]


def _refs(p: dict) -> list[str]:
    """The names by which a content can be for one position alone: its id, the marketplace's item id, its market."""
    detail = p.get("detail") if isinstance(p.get("detail"), dict) else {}
    return [x for x in dict.fromkeys((str(p.get("id") or ""), str(detail.get("venue_item_id") or ""),
                                      str(p.get("market_ref") or ""))) if x]


def _for_piece(r: dict | None, condition: str) -> dict | None:
    if not r or is_new(condition) or not is_new(r["condition"]):
        return r
    return {**r, "state": "refused", "waits": "robot" if r["note"] else "", "problems": list(dict.fromkeys(
        [WORDS["problem"]["used"].format(condition=condition), *(r["problems"] if r["state"] == "refused" else [])]))}


def _pick(index: dict[tuple[str, str], dict], p: dict, u: dict) -> dict | None:
    """The content of one listing `u` of position `p`: the piece's own first, then the item's — but never the item's for a used piece or for one of several items of a line, which show and say something else."""
    key, vid = u["key"], u["unit"]
    if p.get("items"):
        return _for_piece(index.get((key, vid)) or index.get((vid, "")), u["condition"])
    for ref in _refs(p):
        if r := index.get((key, ref)):
            return _for_piece(r, u["condition"])
    return None if vid else index.get((key, ""))


_AT = f"(venue=? OR ?='{OTHER}' AND instr(venue, '.')>0)"


def _index(bid: str, venue: str) -> dict[tuple[str, str], dict]:
    """Every content of a marketplace by (item, piece), without the texts."""
    return {(r["item_key"], r["unit_ref"]): r for r in map(_row, db.q(
        "SELECT id, item_key, unit_ref, venue, sha, state, waits, problems, note, images, title, condition FROM listing_content WHERE "
        f"business_id=? AND {_AT} ORDER BY venue=?, id DESC", (bid, venue, venue, venue)))}



class Desk:
    """All that the check of a listing reads — the pictures and permissions, the member's answers, what the business holds — read once for many of them."""

    def __init__(self, b: Any, whole: bool = False):
        self.bid = rights._bid(b)
        self.b = b if isinstance(b, dict) else db.business(self.bid)
        self.book = images.Book(self.bid, whole=whole)
        self.grants = {g["id"]: g for g in self.book.grants}
        self.shops = {(r["venue"], r["territory"]): bool(r["only"]) for r in db.q(
            "SELECT venue, territory, only FROM listing_shops WHERE business_id=? AND only>=0", (self.bid,))}
        self.online: dict[int, set[str]] = {}
        for r in db.q("SELECT DISTINCT content_id, sha FROM content_uses WHERE business_id=? AND removed_at IS NULL",
                      (self.bid,)):
            self.online.setdefault(r["content_id"], set()).add(r["sha"])
        self.whole = whole
        self._stock: dict[tuple[str, str], dict] = {}
        self._stocked: set[str | None] = set()
        self._shows: dict[int, set[str]] | None = None
        self._template: dict[int, str] = {}
        self._texts: dict[int, dict | None] = {}
        self._chains: dict[int, list[dict]] = {}
        self._pieces: list[tuple[str, set[str], str]] | None = None

    def item(self, key: str, unit: str) -> dict:
        """What the records say about it: {title, url, condition, known, lines}."""
        for read in (None,) if self.whole else (key, None):
            if read in self._stocked or None in self._stocked or read is None and not self.whole and any(
                    k == key for k, _u in self._stock):
                continue
            self._stocked.add(read)
            for p in sorted(stock(self.b, read), key=lambda p: not is_new(_condition_of(p))):
                units = _units(p)
                for u in units:
                    self._stock.setdefault((u["key"], u["unit"]), {**u, "known": True})
                if p.get("items"):
                    self._stock.setdefault((p["key"], ""), {"title": p["title"], "url": "", "known": True,
                                                            "lines": len(units)})
                    for u in units:
                        self._stock.setdefault((u["unit"], ""), {**u, "unit": "", "known": True})
                    continue
                for ref in _refs(p):
                    self._stock.setdefault((p["key"], ref), {**units[0], "unit": ref, "known": True})
                if units[0]["unit"]:
                    self._stock.setdefault((p["key"], ""), {**units[0], "unit": ""})
        return self._stock.get((key, unit)) or {}

    def text(self, tid: Any) -> dict | None:
        if tid not in self._texts:
            self._texts[tid] = db.q1("SELECT id, page_url FROM source_texts WHERE id=? AND business_id=?", (tid, self.bid))
        return self._texts[tid]

    def chain(self, iid: int) -> list[dict]:
        """The picture and all it was made from, itself first."""
        if iid not in self._chains:
            ids = [iid]
            for i in ids:
                ids += [x["parent_id"] for x in self.book.links(i) if x["parent_id"] and x["parent_id"] not in ids]
            self._chains[iid] = [r for r in map(self.book.row, ids) if r]
        return self._chains[iid]

    def template(self, iid: int) -> str:
        if iid not in self._template:
            one = "" if self.whole else " AND image_id=?"
            for j in db.q("SELECT image_id, json_extract(args,'$.template') t FROM image_jobs WHERE business_id=? AND op IN "
                          f"('create','edit') AND image_id IS NOT NULL{one} ORDER BY id", (self.bid, *([iid] if one else []))):
                self._template[j["image_id"]] = str(j["t"] or "free")
            self._template.setdefault(iid, "free")
        return self._template[iid]

    def drawn(self, iid: int) -> list[dict]:
        """The pictures of its chain that an AI tool made (a cut-out has the photo's own pixels: it is none)."""
        return [r for r in self.chain(iid) if r["kind"] == "made" and r["how"] != "cutout" or
                r["ai"] and r["kind"] not in ("made", "listing")]

    def made(self, iid: int) -> bool:
        """Does it show the product made, not photographed?"""
        return any(r["kind"] != "made" or self.template(r["id"]) != "background" for r in self.drawn(iid))

    def pieces(self) -> list[tuple[str, set[str], str]]:
        if self._pieces is None:
            self._pieces = [(u["key"], {u["unit"]} if p.get("items") else set(_refs(p)), u["title"])
                            for p in stock(self.b) for u in _units(p)]
        return self._pieces

    def says(self, iid: int) -> str:
        return next((x["unit"] for x in self.chain(iid) if x["unit"]), "")

    def shows(self, said: str, key: str, unit: str) -> tuple[bool, str]:
        if said == (unit or key):
            return True, ""
        for k, refs, _title in self.pieces():
            if (unit in refs if unit else key == k or key in refs) and (said in refs or not unit and said == k):
                return True, ""
        if said == key:
            return False, ""
        return False, next((t or k for k, refs, t in self.pieces() if said == k or said in refs), "")

    def shown_for(self, iid: int) -> set[str]:
        """The pieces whose listings show this photo (whatever was made from it)."""
        if self._shows is None:
            self._shows = {}
            for r in db.q("SELECT item_key, unit_ref, images FROM listing_content WHERE business_id=? AND unit_ref<>''",
                          (self.bid,)):
                for i in db.jload(r["images"], []):
                    for x in self.chain(i):
                        self._shows.setdefault(x["id"], set()).add(f"{r['item_key']}\n{r['unit_ref']}")
        return self._shows.get(iid) or set()


def _named(r: dict, ids: Iterable[int]) -> str:
    at = [(r["images"].index(i) + 1, i) for i in dict.fromkeys(ids)]
    if len(at) == 1:
        return WORDS["pic"].format(n=at[0][0], id=at[0][1])
    return WORDS["pics"].format(n=rights._and(f"{n} (#{i})" for n, i in at))


def _judge(d: Desk, r: dict) -> dict:
    v, V, P, L, W = r["venue"], rules_of(r["venue"]), WORDS["problem"], WORDS["look"], WORDS["warn"]
    name, out = V["name"], {"no": [], "look": [], "wait": [], "warn": [], "eyes": [], "shops": [], "asks": []}
    no, warn = out["no"].append, out["warn"].append
    ask, ids, low = {"use": v}, r["images"], r["description"].casefold()

    def rule(key: str, words: str) -> None:
        (no if _refuses(v, key) else warn)(words)

    if not r["title"]:
        no(P["title"])
    if V["title_max"] and len(r["title"]) > V["title_max"]:
        rule("title", P["title_long"].format(n=len(r["title"]), venue=name, most=V["title_max"]))
    if not r["description"] and V.get("text", True):
        no(P["text"])
    if what := _markup(r):
        no(P["markup"].format(what=what))
    needs: list[list[int]] = []
    seen = r["seen"] if r["seen"].get("text") == _text_sha(r) else None
    if _uncompared(d, r):
        out["wait"].append(WORDS["wait"]["text"])
    for m in (seen or {}).get("match") or []:
        ok, _why, ids_ = rights.allows(d.bid, page_url=m["page"], kind="texts", use=v, grants=d.book.grants, edit=(
            "translate",) if m.get("told") else ())
        if ok:
            needs.append(ids_)
            continue
        no(P["copied_told" if m.get("told") else "copied" if m["why"] == "run" else "copied_share"].format(
            site=_site(m["page"]), passage=m["words"]))
        break
    blind = list(dict.fromkeys(_site(x) for x in (seen or {}).get("unread") or [] if not rights.allows(
        d.bid, page_url=x, kind="texts", use=v, grants=d.book.grants)[0]))
    if r["approved_sha"] == r["sha"]:
        out["warn"] += [W["unread"].format(site=x) for x in blind]
    else:
        out["look"] += [L["unread"].format(site=x) for x in blind]
    if r["text_source"].get("kind") == "source":
        t = d.text(r["text_source"].get("id"))
        ok, why, ids_ = rights.allows(d.bid, page_url=t["page_url"], kind="texts", use=v, grants=d.book.grants, edit=(
            "translate",) if r["text_source"].get("translated") else ()) if t else (False, images.WORDS["why"]["text"], [])
        if ok:
            needs.append(ids_)
        else:
            no(P["text_gone"].format(why=why))
    if _CONTACT.search(r["description"]) or _CONTACT.search(r["title"]):
        warn(W["links"])

    least, most = V["pictures"]
    if len(ids) < least:
        (no if _refuses(v, "pictures") else warn)(P["few"] if _refuses(v, "pictures") else W["few"])
    if len(ids) > most:
        (no if _refuses(v, "pictures") else warn)((P if _refuses(v, "pictures") else W)["many"].format(
            n=len(ids), venue=name, most=most))
    bad: dict[str, list[int]] = {}
    good = []
    for i in ids:
        ok, why, stand = d.book.usable(i, ask)
        if not ok:
            bad.setdefault(why, []).append(i)
            continue
        good.append(i)
        for x in d.book.bottom(i):
            x = d.book.row(x)
            if x and x["origin"] != "member" and x["kind"] not in ("made", "listing"):
                got = [g for g in d.book.usable(x["id"], ask)[2] if g in stand]
                needs.append(got or list(stand))
    for why, which in bad.items():
        no(P["usable"].format(pics=_named(r, which), why=why))
    if good and good[0] == ids[0]:
        first = d.book.row(ids[0])
        if d.drawn(ids[0]):
            no(P["first"].format(pic=_named(r, ids[:1])))
        elif first["real"] == "robot":
            no(P["first_robot"].format(pic=_named(r, ids[:1])))
        if V.get("white") and not d.drawn(ids[0]):
            white = True if any(x["how"] == "cutout" for x in d.chain(ids[0])) else dict(
                [r["seen"]["white"]] if r["seen"].get("white") else []).get(ids[0], "")
            if white == "":
                out["wait"].append(WORDS["wait"]["white"])
            elif white is None:
                warn(W["white"])
            elif not white:
                rule("white", P["white"].format(pic=_named(r, ids[:1])))
    alone = [i for i in good if any(x["kind"] == "made" and d.template(x["id"]) not in ("scene", "size_view", "background")
                                    for x in d.drawn(i))]
    if alone:
        no(P["alone"].format(pics=_named(r, alone)))
    made = [i for i in good if i not in alone and d.made(i)]
    if made and AI_LINE.casefold() not in low:
        no(P["ai_label"].format(line=AI_LINE, pics=_named(r, made)))
    for i in good:
        if any((x.get("logo") or "") == "yes" for x in d.chain(i)) and not d.book.usable(i, {**ask, "kind": "logos"})[0]:
            no(P["logo"].format(pics=_named(r, [i]), site=rights._and(images.sites_under(i)) or name))
    unseen = [i for i in good if any(x["kind"] == "made" and x["check_state"] != "ok" and d.book.links(x["id"])
                                     for x in d.chain(i))]
    copies = [i for i in good if any(x["kind"] == "upload" and x["check_state"] == "not_checked" for x in d.chain(i))]
    out["eyes"] = list(dict.fromkeys(x["id"] for i in (*unseen, *copies) for x in d.chain(i)
                                     if x["kind"] == "made" and x["check_state"] != "ok" or x["check_state"] == "not_checked"))
    if unseen:
        out["look"].append(L["eyes"].format(pics=_named(r, unseen)))
    if copies:
        out["look"].append(L["copy"].format(pics=_named(r, copies)))

    others: dict[str, list[int]] = {}
    for i in good:
        if of := d.says(i):
            mine, what = d.shows(of, r["item_key"], r["unit_ref"])
            if not mine and what:
                others.setdefault(what, []).append(i)
    for what, which in others.items():
        no(P["another_item"].format(pics=_named(r, which), item=_line(what, 100)))

    record = d.item(r["item_key"], r["unit_ref"])
    if not is_new(r["condition"]):
        if not r["unit_ref"]:
            no(P["unit"])
        else:
            wrong, shared, told = [], [], {i for which in others.values() for i in which}
            for i in good:
                if i in told:
                    continue
                x, me, of = d.book.row(i), f"{r['item_key']}\n{r['unit_ref']}", d.says(i)
                if not d.drawn(i) and x["real"] == "member" and (not of or d.shows(of, r["item_key"], r["unit_ref"])[0]):
                    if not of and any(d.shown_for(y["id"]) - {me} for y in d.chain(i)):
                        shared.append(i)
                elif d.drawn(i) or not all(any(_same_page(k["page_url"], record.get("url") or "") for k in d.book.links(y))
                                           for y in d.book.bottom(i)):
                    wrong.append(i)
            if wrong:
                no(P["this_item"].format(pics=_named(r, wrong)))
            if shared:
                no(P["other_item"].format(pics=_named(r, shared)))
    elif record.get("condition") and not is_new(record["condition"]):
        no(P["used"].format(condition=record["condition"]))

    said: set[str] = set()
    for gids in needs:
        found = [_terms(d, d.grants[g], v, low) for g in gids if g in d.grants]
        if not found or any(not x["words"] for x in found):
            continue
        worst = min(found, key=lambda x: len(x["words"]))
        for w in worst["words"]:
            if w not in said:
                said.add(w)
                no(w)
        out["shops"] += worst["shops"]
        out["asks"] += worst["words"][:len(worst["shops"])]

    for i in good:
        x = d.book.row(i)
        pic, side = _named(r, [i]), max(x["width"], x["height"])
        if side < V["min_px"] and (i == ids[0] or not V.get("first_px")):
            rule("px", P["px"].format(pic=pic, w=x["width"], h=x["height"], venue=name, min=f"{V['min_px']:,}"))
        if V.get("box") and (x["width"] > V["box"][0] or x["height"] > V["box"][1]):
            rule("box", P["box"].format(pic=pic, w=x["width"], h=x["height"], venue=name, bw=V["box"][0], bh=V["box"][1]))
        if v in VENUES and v != OTHER and x["mime"] not in ("image/jpeg", "image/png", *(("image/webp",) if v == "shopify" else ())):
            no(P["type"].format(pic=pic, ext=x["path"].rsplit(".", 1)[-1].upper(), venue=name))
        if v == "shopify" and d.drawn(i) and not x["ai"]:
            rule("ai_mark", P["ai_mark"].format(pic=pic))
    drawn = [i for i in good if d.drawn(i)]
    if v == "etsy":
        warn(W["resale"])
        if ids and not any((x := d.book.row(i))["real"] == "member" and not x["edited"] for i in good):
            rule("own_photo", P["own_photo"])
    if v == "ebay" and drawn and r["approved_sha"] != r["sha"]:
        warn(W["clean"].format(venue=name))
    if v == "amazon":
        warn(W["address"])
        if made:
            warn(W["people"].format(pics=_named(r, made)))
    if v == OTHER or v not in VENUES:
        warn(W["unknown"])

    if r["approved_sha"] != r["sha"]:
        if V.get("yes"):
            out["look"].insert(0, L["yes"].format(venue=name))
        elif r["look"]:
            out["look"].insert(0, L["again"])
    return out


_CONTACT = re.compile(r"https?://|www\.[a-z0-9-]+\.|[\w.+-]+@[\w-]+\.[a-z]{2,}|\+\d[\d ()./-]{7,}\d", re.I)
_BARE = r"/?(?:p|br|hr|b|strong|i|em|u|ul|ol|li|h[1-6])\s*/?>"
_OTHER_TAG = re.compile(rf"<(?!{_BARE})[a-z/!?][^\s<>]{{0,40}}|javascript\s*:", re.I)
_ANY_TAG = re.compile(r"<[a-z/!?][^\s<>]{0,40}>?", re.I)


def _markup(r: dict) -> str:
    """The first thing in a content that is no plain word: in the text other than what sets it (_BARE), elsewhere any tag."""
    if m := _OTHER_TAG.search(r["description"]):
        return m[0]
    more = [r["title"], r["category"], r["condition"], *r["aspects"], *(
        x for v in r["aspects"].values() for x in (v if isinstance(v, list) else [v]))]
    return next((m[0] for x in more if (m := _ANY_TAG.search(str(x)))), "")


def _site(url: str) -> str:
    return rights.host_of(url).removeprefix("www.")


def _shop_name(venue: str) -> str:
    """A marketplace as the member reads it; of a site this app has no rules for, its address (`upload_terms`)."""
    return VENUES[venue]["name"] if venue in VENUES else venue


def _terms(d: Desk, g: dict, venue: str, text: str) -> dict:
    """What a permission asks for and this listing does not do: {words, shops}."""
    P, words, shops, who, place = WORDS["problem"], [], [], rights.who(g), _place(g["territory"])
    if place:
        only = d.shops.get((venue, place))
        if not only:
            words.append(P["place_no" if only is False else "place"].format(
                who=who, place=_line(g["territory"], 100), venue=_shop_name(venue)))
            if only is None:
                shops.append((venue, place, g["id"]))
    credit = " ".join(str(g["credit_line"] or "").split())
    if credit and credit.casefold() not in " ".join(text.split()):
        words.append(P["credit"].format(who=who, credit=credit))
    return {"words": words, "shops": shops}


def _verdict(d: Desk, r: dict) -> dict:
    """The columns `check` answers with."""
    j = _judge(d, r)
    problems, waits, state = [*j["no"], *j["look"], *j["wait"]], "", "refused"
    if not j["no"]:
        waits = "app" if j["wait"] else "look" if j["look"] else ""
        state = "draft" if waits else "used" if r["sha"] in d.online.get(r["id"], ()) else "ready"
    elif j["wait"]:
        waits = "app"
    elif set(j["no"]) <= set(j["asks"]):
        waits = "answer"
    if r["note"]:
        problems, waits = [WORDS["wait"]["note"].format(note=r["note"]), *j["no"]], "robot"
        state = "refused" if j["no"] else "draft"
    return {"state": state, "waits": waits, "problems": list(dict.fromkeys(problems)),
            "warnings": list(dict.fromkeys(j["warn"])), "shops": j["shops"], "eyes": j["eyes"], "no": j["no"]}


def check(b: Any, row: dict, desk: Desk | None = None) -> tuple[str, list[str]]:
    """How this content stands now, and what is against it: (draft | ready | refused | used, [words])."""
    got = _verdict(desk or Desk(b), row)
    return got["state"], got["problems"]


def _rows(bid: str, ids: Iterable[int] | None = None) -> list[dict]:
    if ids is None:
        return [_row(r) for r in db.q("SELECT * FROM listing_content WHERE business_id=? ORDER BY id", (bid,))]
    ids, out = list(dict.fromkeys(ids)), []
    for n in range(0, len(ids), 500):
        part = ids[n:n + 500]
        out += [_row(r) for r in db.q(f"SELECT * FROM listing_content WHERE business_id=? AND id IN ({_marks(part)}) ORDER BY "
                                      "id", (bid, *part))]
    return out


def recheck(b: dict, ids: Iterable[int] | None = None) -> int:
    """`check()`'s answer written down, for these contents or for all of the business — after a content, a permission or a picture changed."""
    bid, now = b["id"], time.time()
    rows_, shops = _rows(bid, ids), _shops_asked(bid) if ids is None else []
    if not rows_:
        if ids is None and (shops or db.q1("SELECT 1 FROM tasks WHERE business_id=? AND category=? AND status='open' LIMIT 1",
                                           (bid, SHOP_CATEGORY))):
            sync_tasks(b, shops, whole=True)
        return 0
    d, changed = Desk(b, whole=len(rows_) > 20), []
    for r in rows_:
        got = _verdict(d, r)
        shops += got["shops"]
        new = (got["state"], got["waits"], db.jdump(got["problems"]), db.jdump(got["warnings"]))
        if new != (r["state"], r["waits"], db.jdump(r["problems"]), db.jdump(r["warnings"])) or not r["checked_at"]:
            changed.append((*new, now, r["id"], r["sha"], r["note"]))
    if changed:
        with db._write_lock:
            conn = db.connect()
            conn.executemany("UPDATE listing_content SET state=?, waits=?, problems=?, warnings=?, checked_at=? WHERE id=? AND "
                             "sha=? AND note=?", changed)
            conn.commit()
    sync_tasks(b, shops, whole=ids is None)
    if changed:
        events.state(bid, SIGNAL)
        kick()
        from . import exit_content
        exit_content.follow(b)
    return len(changed)


def _pictures_changed(b: dict, image_ids: Iterable[int] | None) -> None:
    """images.on_change: what stands about these pictures (None: about any, or a permission) is another now."""
    if image_ids is None:
        if db.q1("SELECT 1 FROM listing_content WHERE business_id=? UNION ALL SELECT 1 FROM listing_shops WHERE business_id=? LIMIT 1",
                 (b["id"], b["id"])):
            recheck(b)
        return
    ids, hit = list(dict.fromkeys(image_ids)), []
    for n in range(0, len(ids), 500):
        part = ids[n:n + 500]
        hit += [r["id"] for r in db.q("SELECT id FROM listing_content WHERE business_id=? AND EXISTS (SELECT 1 FROM "
                                      f"json_each(images) WHERE value IN ({_marks(part)}))", (b["id"], *part))]
    if hit:
        recheck(b, hit)


images.on_change(_pictures_changed)



_TOKEN = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
_SPEC = re.compile(r"\s*(?:[-*•·]\s*)?[^\n:]{1,40}:\s*(?P<value>[^\n]*)")
_UNITS = frozenset("""mm cm m km in inch inches ft feet foot yd yard yards g kg mg lb lbs oz ounce ounces gram grams pound
pounds ml cl l liter liters litre litres gal gallon gallons v volt volts w watt watts kw a amp amps mah ah hz khz mhz ghz mb
gb tb rpm psi bar nm x pcs pc pieces piece pack count ct eu uk us""".split())


def _tokens(text: str, own: bool = False) -> list[tuple[str, int, int]]:
    """The words that count, with their places."""
    out: list[tuple[str, int, int]] = []
    at = 0
    if own:
        text = _ANY_TAG.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)
    for line in text.splitlines(keepends=True):
        m = _SPEC.fullmatch(line.rstrip("\r\n")) if own else None
        if m and len(m["value"].split()) <= 8:
            out.append(("", at, at))
        else:
            for w in _TOKEN.finditer(line):
                s = w[0].casefold()
                if s not in _UNITS and not any(c.isdigit() for c in s):
                    out.append((s, at + w.start(), at + w.end()))
        at += len(line)
    return out


def _grams(words: list[str]) -> list[tuple[str, ...]]:
    return [tuple(words[i:i + GRAM]) for i in range(len(words) - GRAM + 1)]


def _copies(texts: dict[int, str], pages: Iterable[tuple[str, list[str]]], own: dict[int, set] | None = None
            ) -> dict[int, list[dict]]:
    """Which of these texts share too much with one of the pages: {id: [{page, why: run | share, words}]}."""
    mine = {i: _tokens(t, own=True) for i, t in texts.items()}
    by: dict[tuple[str, ...], set[int]] = {}
    for i, toks in mine.items():
        for g in _grams([w for w, _a, _b in toks]):
            if "" not in g and g not in (own or {}).get(i, ()):
                by.setdefault(g, set()).add(i)
    out: dict[int, list[dict]] = {}
    for page, words in pages:
        hit: dict[int, set] = {}
        for g in set(_grams(words)):
            for i in by.get(g, ()):
                hit.setdefault(i, set()).add(g)
        whole = f" {' '.join(words)} " if hit else ""
        for i, shared in hit.items():
            toks = mine[i]
            grams = _grams([w for w, _a, _b in toks])
            flags = [g in shared for g in grams]
            best = start = n = 0
            run = 0
            for k, f in enumerate([*flags, False]):
                if f:
                    n += 1
                    if n > best:
                        best, start = n, k - n + 1
                else:
                    n = 0
            if best:
                run = best + GRAM - 1
                if run >= RUN_WORDS and f" {' '.join(w for w, _a, _b in toks[start:start + run])} " not in whole:
                    run = RUN_WORDS - 1
            total = sum("" not in g for g in grams)
            why = "run" if run >= RUN_WORDS else "share" if sum(flags) >= SHARE_MIN and sum(flags) > SHARE * total else ""
            if why:
                passage = texts[i][toks[start][1]:toks[min(start + max(run, GRAM), len(toks)) - 1][2]]
                out.setdefault(i, []).append({"page": page, "why": why, "words": _line(passage, 160)})
    return out


_pages: dict[tuple[str, str], tuple[float, list[str], str]] = {}


def _page_words(b: dict, url: str) -> tuple[list[str], str]:
    known = _pages.get((b["id"], url))
    if known and time.time() - known[0] < PAGE_TTL_S:
        return known[1], known[2]
    words, why = [], ""
    try:
        images._pace(url)
        body, _at = images._page(b, url)
        text = websearch.html_to_text(body, images.TEXT_MAX)[0] if "<" in body[:2000] else body[:images.TEXT_MAX]
        words = [w for w, _a, _b in _tokens(text)]
        if websearch.js_rendered(body, text):
            why = "script"
    except (Invalid, Refused) as e:
        why = str(e)
    images._keep(_pages, (b["id"], url), (time.time(), words, why), PAGES_KEPT)
    return words, why


def _source_pages(d: Desk, r: dict) -> list[str]:
    """The pages this item is known from: where it was bought, and where its photos are from."""
    urls = [d.item(r["item_key"], r["unit_ref"]).get("url") or d.item(r["item_key"], "").get("url") or ""]
    for i in r["images"]:
        urls += [x["page_url"] for y in d.book.bottom(i) for x in d.book.links(y)]
    return [u for u in dict.fromkeys(urls) if images._web(u)][:PAGES_MAX]


def _new_pages(d: Desk, r: dict) -> list[str]:
    """The pages of the item this very text was not compared with yet (all of them, when it is another text)."""
    had = r["seen"].get("pages") or [] if r["seen"].get("text") == _text_sha(r) else []
    return [u for u in _source_pages(d, r) if u not in had]


def _uncompared(d: Desk, r: dict) -> bool:
    """Its words are still to be compared: it is another text than the one that was, or the item is known from a page now that nobody knew then."""
    return bool(_wording(r)) and (r["seen"].get("text") != _text_sha(r) or bool(_new_pages(d, r)))


def _to_look(d: Desk, r: dict) -> tuple[bool, bool]:
    """(its text is to be compared, its first picture to be looked at)."""
    text = _uncompared(d, r)
    white = bool(rules_of(r["venue"]).get("white") and r["images"]) and (r["seen"].get("white") or [None])[0] != r["images"][0] \
        and not any(x["how"] == "cutout" for x in d.chain(r["images"][0]))
    return text, white


def _on_white(d: Desk, iid: int) -> bool | None:
    """Is the picture's edge pure white?"""
    r = d.book.row(iid)
    src = images.file_of(r) if r else None
    if src is None or not images.library():
        return None
    out = src.with_name(f".white-{uuid.uuid4().hex[:12]}.part")
    try:
        return bool(images.child({"op": "prepare", "path": str(src), "out": str(out), "side": 1600})["white"])
    except (Invalid, Refused):
        return None
    finally:
        with contextlib.suppress(OSError):
            out.unlink()


def look_over(b: dict, ids: Iterable[int]) -> list[int]:
    """Compare the texts of these contents with the sources, and look at the first pictures that have to be on white."""
    d = Desk(b)
    todo = {r["id"]: r for r in _rows(b["id"], ids)}
    need = {i: _to_look(d, r) for i, r in todo.items()}
    texts = {i: _wording(todo[i]) for i, (t, _w) in need.items() if t}
    unread: dict[int, list[str]] = {}
    later: set[int] = set()
    of_page: dict[str, list[int]] = {}
    pages = {i: _source_pages(d, todo[i]) for i in texts}
    for i in texts:
        for u in _new_pages(d, todo[i]):
            of_page.setdefault(u, []).append(i)
    found: dict[int, list[dict]] = {}
    last = _last_text(b["id"])

    def saved(t: dict) -> list[str]:
        try:
            return [w for w, _a, _b in _tokens(images.read_inside(b, t["path"], images.TEXT_MAX * 4).decode(errors="replace"))]
        except (Invalid, Refused, OSError):
            return []

    def sources() -> Iterable[tuple[str, list[str]]]:
        for t in db.q("SELECT id, page_url, path FROM source_texts WHERE business_id=? ORDER BY id DESC", (b["id"],)):
            yield t["page_url"], saved(t)
        for u, mine in of_page.items():
            try:
                words, why = _page_words(b, u)
            except HTTPException:
                later.update(mine)
                continue
            if why:
                for i in mine:
                    unread.setdefault(i, []).append(u)
            yield u, words

    if texts:
        own, runs, told = {}, {}, _told(b["id"])
        for i in texts:
            if tid := todo[i]["text_source"].get("id"):
                if tid not in runs:
                    t = db.q1("SELECT path FROM source_texts WHERE id=? AND business_id=?", (tid, b["id"]))
                    runs[tid] = set(_grams(saved(t))) if t else set()
                    for x, _page, words in told:
                        runs[tid] |= set(_grams(words)) if x == tid else set()
                own[i] = runs[tid]
        found = _copies(texts, sources(), own)
        for i, got in _copies(texts, ((page, words) for _x, page, words in told), own).items():
            found[i] = [*(found.get(i) or []), *({**m, "told": True} for m in got)]
    done, now = [], time.time()
    for i, r in todo.items():
        text, white = need[i]
        if not text and not white:
            done.append(i)
            continue
        seen = dict(r["seen"])
        tries = int(seen.get("tries") or 0) + 1
        if i in later and tries < LOOK_TRIES:
            db.x("UPDATE listing_content SET seen=?, seen_after=? WHERE id=? AND sha=?", (
                db.jdump({**seen, "tries": tries}), now + LOOK_AGAIN_S * tries, i, r["sha"]))
            continue
        seen.pop("tries", None)
        if text:
            shut = [u for u in of_page if i in of_page[u]] if i in later else []
            had = seen if seen.get("text") == _text_sha(r) else {}
            seen.update(text=_text_sha(r), match=_first([*(found.get(i) or []), *(had.get("match") or [])]),
                        unread=list(dict.fromkeys([*unread.get(i, []), *shut, *(had.get("unread") or [])]))[:3],
                        pages=list(dict.fromkeys([*pages[i], *(had.get("pages") or [])]))[:20], saved=last)
        if white:
            seen["white"] = [r["images"][0], _on_white(d, r["images"][0])]
        db.x("UPDATE listing_content SET seen=?, seen_after=0 WHERE id=? AND sha=?", (db.jdump(seen), i, r["sha"]))
        done.append(i)
    return done


def _first(match: list[dict]) -> list[dict]:
    """The first three pages a text is a copy of, each once."""
    return list({(m["page"], bool(m.get("told"))): m for m in reversed(match)}.values())[::-1][:3]


def _last_text(bid: str) -> int:
    return db.q1("SELECT MAX(id) m FROM source_texts WHERE business_id=?", (bid,))["m"] or 0


def _told(bid: str) -> list[tuple[int, str, list[str]]]:
    """A source's wording in another language is written down only in the listings that say so: [(saved text, its page, the words)], of the versions they had before too."""
    out, page = [], {r["id"]: r["page_url"] for r in db.q("SELECT id, page_url FROM source_texts WHERE business_id=?", (bid,))}
    for r in map(_row, db.q("SELECT description, text_source, was FROM listing_content WHERE business_id=? AND (json_extract("
                            "text_source,'$.translated') IS NOT NULL OR was LIKE '%\"translated\"%') ORDER BY id", (bid,))):
        for v in ({**r, "text": r["description"]}, *r["was"].values()):
            tid = v["text_source"].get("id")
            if v["text_source"].get("translated") and v.get("text") and tid in page:
                out.append((tid, page[tid], [w for w, _a, _b in _tokens(v["text"], own=True)]))
    return out


def saved_text(b: dict, text_id: int) -> None:
    """images.on_text: a page's words are saved now, and may be what a listing that was compared before is copied from."""
    t = db.q1("SELECT * FROM source_texts WHERE id=? AND business_id=?", (text_id, b["id"]))
    rows_ = [r for r in _rows(b["id"]) if _wording(r) and r["seen"].get("text") == _text_sha(r)] if t else []
    if not rows_:
        return
    try:
        words = [w for w, _a, _b in _tokens(images.read_inside(b, t["path"], images.TEXT_MAX * 4).decode(errors="replace"))]
    except (Invalid, Refused, OSError):
        words = []
    mine = {r["id"]: r for r in rows_ if r["text_source"].get("id") != t["id"]}
    got = _copies({i: _wording(r) for i, r in mine.items()}, [(t["page_url"], words)]) if mine else {}
    with db._write_lock:
        for i, match in got.items():
            r = mine[i]
            db.x("UPDATE listing_content SET seen=? WHERE id=? AND sha=? AND json_extract(seen,'$.text')=?", (
                db.jdump({**r["seen"], "match": _first([*match, *(r["seen"].get("match") or [])])}), i, r["sha"],
                r["seen"]["text"]))
        db.x("UPDATE listing_content SET seen=json_set(seen,'$.saved',?) WHERE business_id=? AND json_extract(seen,'$.text') IS "
             "NOT NULL AND COALESCE(json_extract(seen,'$.saved'),0)<?", (t["id"], b["id"], t["id"]))
    if got:
        recheck(b, list(got))


images.on_text(saved_text)


def _looked_now(b: dict, ids: list[int]) -> bool:
    """Little enough to do it while the robot waits?"""
    if not ids or len(ids) > INLINE_ROWS:
        return not ids
    d = Desk(b)
    rows_ = [r for r in _rows(b["id"], ids) if any(_to_look(d, r))]
    pages = {u for r in rows_ for u in _new_pages(d, r) if (b["id"], u) not in _pages}
    chars = db.q1("SELECT COALESCE(SUM(chars), 0) n FROM source_texts WHERE business_id=?", (b["id"],))["n"]
    whites = sum(_to_look(d, r)[1] for r in rows_)
    if len(pages) > INLINE_PAGES or whites > INLINE_PAGES or chars > INLINE_CHARS:
        return False
    if rows_:
        look_over(b, [r["id"] for r in rows_])
    return True


def _few_pages(b: dict, ids: list[int]) -> list[int]:
    """The first of these that need LOOK_PAGES pages of the web or fewer (each page is waited for)."""
    d, pages, out = Desk(b, whole=len(ids) > 20), set(), []
    for r in _rows(b["id"], ids):
        pages |= {u for u in _new_pages(d, r) if (b["id"], u) not in _pages} if _to_look(d, r)[0] else set()
        if out and len(pages) > LOOK_PAGES:
            break
        out.append(r["id"])
    return out


_bg: dict[str, Any] = {"thread": None}
_bg_lock = threading.Lock()


def look_due(now: float | None = None, most: int = 100_000) -> int:
    """Every content the app still has to look over: some of one business, then some of the next."""
    from . import codex_runner
    n, turns = 0, {}
    while n < most and not codex_runner.SHUTTING_DOWN.is_set():
        at = time.time() if now is None else now
        due = [r["bid"] for r in db.q("SELECT c.business_id bid FROM listing_content c JOIN businesses b ON b.id=c.business_id "
                                      "WHERE c.waits='app' AND c.seen_after<=? AND b.status<>'archived' GROUP BY 1 ORDER BY "
                                      "MIN(c.updated_at)", (at,))]
        b = db.business(min(due, key=lambda x: turns.get(x, 0))) if due else None
        if not b:
            return n
        turns[b["id"]] = turns.get(b["id"], 0) + 1
        ids = [x["id"] for x in db.q("SELECT id FROM listing_content WHERE business_id=? AND waits='app' AND seen_after<=? "
                                     "ORDER BY updated_at, id LIMIT ?", (b["id"], at, LOOK_ROWS))]
        try:
            ids = _few_pages(b, ids)
            look_over(b, ids)
        except Exception as e:
            events.emit("error", f"listing texts could not be compared: {type(e).__name__}: {str(e)[:200]}",
                        business_id=b["id"])
            db.x(f"UPDATE listing_content SET seen_after=? WHERE id IN ({_marks(ids)})", (at + LOOK_AGAIN_S, *ids))
        recheck(b, ids)
        n += len(ids)
    return n


def kick() -> None:
    """The thread starts when there is something to look over."""
    if not images.enabled() or not db.q1("SELECT 1 FROM listing_content WHERE waits='app' AND seen_after<=? LIMIT 1",
                                         (time.time(),)):
        return
    with _bg_lock:
        if _bg["thread"] is None or not _bg["thread"].is_alive():
            _bg["thread"] = threading.Thread(target=look_due, daemon=True, name="listing-content")
            _bg["thread"].start()


def tick() -> None:
    """The app's clock (ops.tick): what was to be looked over when the app stopped, or waited for a site."""
    kick()



def _yes(v: Any) -> bool:
    return v is True or v == 1 or str(v).lower() in ("true", "yes")


def _image_ids(v: Any, errs: list[str]) -> list[int]:
    E = WORDS["err"]
    if isinstance(v, str):
        v = [x for x in re.split(r"[\s,]+", v) if x]
    if not isinstance(v, (list, tuple)) or not all(isinstance(x, int) and not isinstance(x, bool) or isinstance(x, str) and
                                                   x.lstrip("#").isdigit() for x in v):
        errs.append(E["images"])
        return []
    out = list(dict.fromkeys(int(str(x).lstrip("#")) for x in v))
    if len(out) > IMAGES_MAX:
        errs.append(E["images_max"].format(n=IMAGES_MAX))
    return out


def _aspects(v: Any, errs: list[str]) -> dict:
    E = WORDS["err"]
    if isinstance(v, str):
        v = db.jload(v, None)
    bad = E["aspects"].format(n=ASPECTS_MAX)
    if not isinstance(v, dict) or len(v) > ASPECTS_MAX:
        errs.append(bad)
        return {}
    out = {}
    for k, x in v.items():
        many = x if isinstance(x, list) else [x]
        if not all(isinstance(y, (str, int, float)) for y in many) or not _line(k):
            errs.append(bad)
            return {}
        vals = [_line(y, 300) for y in many if _line(y)]
        if vals:
            out[_line(k, 100)] = vals if len(vals) > 1 else vals[0]
    return out


def _clean(doc: dict, old: dict | None, d: Desk) -> dict:
    """The columns of a content as it is sent, over what is there — Invalid with every reason at once."""
    E, errs, had = WORDS["err"], [], old or {}
    new = {k: had.get(k, v) for k, v in (("title", ""), ("description", ""), ("text_source", {}), ("aspects", {}),
                                         ("category", ""), ("condition", ""), ("images", []))}
    given = {k: v for k, v in doc.items() if v is not None}
    if "title" in given:
        new["title"] = _line(given["title"])
        if len(new["title"]) > TITLE_MAX:
            errs.append(E["title_max"].format(n=TITLE_MAX))
    if not new["title"]:
        errs.append(E["title"])
    text = given.get("text", given.get("description"))
    if text is not None:
        text = re.sub(r"[^\S\n]+\n", "\n", re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(text).replace("\r\n", "\n"))).strip()
        if len(text) > TEXT_MAX:
            errs.append(E["text_max"].format(n=TEXT_MAX))
        new["description"] = text
    src, own = given.get("text_from"), _yes(given.get("own_text"))
    if src not in (None, "") and own:
        errs.append(E["both"])
    elif src not in (None, ""):
        t = d.text(int(src)) if str(src).isdigit() else None
        if t:
            new["text_source"] = {"kind": "source", "id": t["id"], **({"translated": True} if _yes(given.get("translated"))
                                                                     else {})}
        else:
            errs.append(E["text_from"].format(id=_line(src, 20)))
    elif own:
        new["text_source"] = {"kind": "own"}
        for v in ({**had, "text": had["description"]}, *had["was"].values()) if old else ():
            t = d.text(v["text_source"].get("id")) if v["text_source"].get("kind") == "source" and v.get("text") else None
            if t and (_fold(new["description"]) == _fold(v["text"]) or v["text_source"].get("translated") and _copies(
                    {0: _wording(new)}, [(t["page_url"], [w for w, _a, _b in _tokens(v["text"], own=True)])])):
                errs.append(E["not_own"].format(site=_site(t["page_url"]), id=t["id"]))
                break
    elif new["description"] and (not new["text_source"] or new["description"] != had.get("description")):
        errs.append(E["source"])
    if new["text_source"].get("kind") == "source" and not new["description"]:
        errs.append(E["text"])
    if not old and text is None and rules_of(venue_key(doc.get("venue"))).get("text", True):
        errs.append(E["text"])
    if "images" in given:
        new["images"] = _image_ids(given["images"], errs)
        errs += [E["image"].format(id=i) for i in new["images"][:IMAGES_MAX] if not d.book.row(i)][:20]
    if "aspects" in given:
        new["aspects"] = _aspects(given["aspects"], errs)
    for k, most in (("category", 200), ("condition", 80)):
        if k in given:
            new[k] = _line(given[k])
            if len(new[k]) > most:
                errs.append(E["line"].format(name=k, n=most))
    if what := _markup(new):
        errs.append(E["active"].format(what=what))
    if errs:
        raise Invalid(errs)
    return new


def _version(r: dict) -> dict:
    return {"title": r["title"], "images": r["images"], "text_source": r["text_source"],
            **({"text": r["description"]} if r["text_source"].get("translated") else {})}


def _put(bid: str, old: dict | None, key: tuple[str, str, str], new: dict, by: str, run_id: str | None) -> int:
    """One content written (under the write lock); its id."""
    now, venue, item, unit = time.time(), *key
    row = {"venue": venue, "item_key": item, "unit_ref": unit, **new}
    sha = _sha(row)
    cols = {k: db.jdump(new[k]) if k in _JSON else new[k] for k in new}
    if not old:
        return db.insert("listing_content", {**cols, "business_id": bid, "venue": venue, "item_key": item, "unit_ref": unit,
                                             "sha": sha, "created_by": by, "run_id": run_id, "created_at": now,
                                             "updated_at": now})
    if sha == old["sha"]:
        if new["text_source"] != old["text_source"]:
            db.update("listing_content", "id", old["id"], {"text_source": cols["text_source"], "checked_at": None,
                                                           "approved_by": "", "approved_at": None, "approved_sha": ""})
        return old["id"]
    was = {k: v for k, v in [*old["was"].items(), (old["sha"], _version(old))][-WAS_MAX:]}
    db.update("listing_content", "id", old["id"], {**cols, "sha": sha, "was": db.jdump(was), "approved_by": "",
                                                   "approved_at": None, "approved_sha": "", "note": "", "note_at": None,
                                                   "seen_after": 0, "checked_at": None, "run_id": run_id,
                                                   "updated_at": now})
    return old["id"]


def save(b: dict, docs: list[dict], *, by: str, run_id: str | None = None) -> dict:
    """Write many contents at once: {ids, errors: [(place in the list, words)], notes}."""
    from . import vault
    E, N, bid = WORDS["err"], WORDS["note"], b["id"]
    if not docs:
        raise Invalid(E["none"])
    if len(docs) > SET_MAX:
        raise Invalid(E["many"].format(n=SET_MAX))
    words = [f"{x.get('title') or ''}\n{x.get('text') or ''}\n{db.jdump(x.get('aspects'))}" if isinstance(x, dict) else ""
             for x in docs]
    secret = vault.contains_known("\n".join(words)) or vault.contains_business_code("\n".join(words), bid)
    d, ids, errs, notes, seen = Desk(b, whole=len(docs) > 20), [], [], [], set()
    with db._write_lock:
        have = {(r["venue"], r["item_key"], r["unit_ref"]): r for r in (
            _rows(bid) if len(docs) > 20 else [_row(r) for x in docs if isinstance(x, dict) for r in db.q(
                "SELECT * FROM listing_content WHERE business_id=? AND item_key=?", (bid, _line(x.get("key"))))])}
        for n, x in enumerate(docs):
            try:
                if not isinstance(x, dict) or not _line(x.get("key")) or len(_line(x.get("key"))) > 300:
                    raise Invalid(E["key"])
                key = (venue_key(x.get("venue")), _line(x["key"]), _line(x.get("unit"), 200))
                if key in seen:
                    raise Invalid(E["twice"].format(key=_line(" ".join(key[1:]), 120)))
                if secret and (vault.contains_known(words[n]) or vault.contains_business_code(words[n], bid)):
                    raise Invalid(E["secret"])
                old, new = have.get(key), _clean(x, have.get(key), d)
                ids.append(_put(bid, old, key, new, by, run_id))
                seen.add(key)
                if old and old["note"] and _sha({"venue": key[0], "item_key": key[1], "unit_ref": key[2], **new}) == old["sha"]:
                    notes.append(N["same"].format(key=_line(" ".join(filter(None, key[1:])), 120), note=old["note"][:200]))
            except Invalid as e:
                errs.append((n, e.errors))
    if ids:
        for _v, item, unit in sorted(seen)[:200]:
            known = d.item(item, unit)
            if known.get("lines") and not unit:
                notes.append(N["unit"].format(key=item, n=known["lines"]))
            elif not known:
                notes.append(N["unknown"].format(key=" ".join(filter(None, (item, unit)))))
        now_ = _looked_now(b, ids)
        recheck(b, ids)
        left = 0 if now_ else db.q1("SELECT COUNT(*) n FROM listing_content WHERE business_id=? AND waits='app'", (bid,))["n"]
        if left:
            notes.append(N["later"].format(n=_count(left)))
        events.state(bid, SIGNAL)
    return {"ids": ids, "errors": errs, "notes": notes[:20]}


def approve(b: dict, items: Any, by: str) -> dict:
    """The member's yes to what they saw, each named with its sha: {done, changed, refused, waiting}."""
    E, bid = WORDS["err"], b["id"]
    if not caller.is_member(by):
        raise Refused(rights.WORDS["err"]["agent"])
    want = {int(x["id"]): str(x.get("sha") or "") for x in (items if isinstance(items, list) else [])
            if isinstance(x, dict) and str(x.get("id") or "").isdigit()}
    if not want:
        raise Invalid(E["items"])
    if len(want) > ACT_MAX:
        raise Invalid(E["items_max"].format(n=ACT_MAX))
    have = {r["id"]: r for r in _rows(bid, want)}
    d, done, changed, refused, eyes = Desk(b), [], [], [], []
    for i, sha in want.items():
        r = have.get(i)
        if not r:
            refused.append({"id": i, "why": E["gone"]})
        elif r["sha"] != sha:
            changed.append(i)
        elif (got := _verdict(d, {**r, "note": ""}))["no"]:
            refused.append({"id": i, "why": " ".join(got["no"])})
        else:
            with db._write_lock:
                if (db.q1("SELECT sha FROM listing_content WHERE id=?", (i,)) or {}).get("sha") != sha:
                    changed.append(i)
                    continue
                db.update("listing_content", "id", i, {"approved_by": by, "approved_at": time.time(), "approved_sha": sha,
                                                       "note": "", "note_at": None})
            done.append(i)
            eyes += got["eyes"]
    eyes = list(dict.fromkeys(eyes))
    for n in range(0, len(eyes), images.BATCH_MAX):
        image_make.looked(b, eyes[n:n + images.BATCH_MAX], by)
    if done:
        recheck(b, done)
        events.emit("supervisor", WORDS["event"]["approved"].format(n=_count(len(done)), by=by), business_id=bid)
        events.state(bid, SIGNAL)
    return {"done": done, "changed": changed, "refused": refused,
            "waiting": [r["id"] for r in _rows(bid, done) if r["waits"] == "app"]}


def send_back(b: dict, ids: Any, note: Any, by: str) -> dict:
    """The member's no, with what is wrong: {done, online}."""
    E, bid, note = WORDS["err"], b["id"], _line(note, 1000)
    if not caller.is_member(by):
        raise Refused(rights.WORDS["err"]["agent"])
    ids = [int(x) for x in (ids if isinstance(ids, list) else []) if str(x).isdigit()]
    if not ids:
        raise Invalid(E["items"])
    if len(ids) > ACT_MAX:
        raise Invalid(E["items_max"].format(n=ACT_MAX))
    if not note:
        raise Invalid(E["note"])
    done = [r["id"] for r in _rows(bid, ids)]
    if not done:
        raise Refused(E["gone"])
    now = time.time()
    db.x(f"UPDATE listing_content SET note=?, note_at=?, look=1, approved_by='', approved_at=NULL, approved_sha='' WHERE "
         f"business_id=? AND id IN ({_marks(done)})", (note, now, bid, *done))
    recheck(b, done)
    events.emit("supervisor", WORDS["event"]["back"].format(n=_count(len(done)), by=by), business_id=bid)
    online = db.q1(f"SELECT COUNT(DISTINCT content_id) n FROM content_uses WHERE removed_at IS NULL AND content_id IN "
                   f"({_marks(done)})", done)["n"]
    return {"done": done, "online": online}


def edit(b: dict, content_id: Any, body: Any, by: str) -> tuple[dict, bool]:
    """The member's own change of title, text or pictures: (the row as it is now, was it done — no when it had changed)."""
    E = WORDS["err"]
    if not caller.is_member(by):
        raise Refused(rights.WORDS["err"]["agent"])
    fields = {k: body[k] for k in ("title", "description", "images") if isinstance(body, dict) and body.get(k) is not None}
    if not fields:
        raise Invalid(E["edit"])
    with db._write_lock:
        r = next(iter(_rows(b["id"], [int(content_id)])), None)
        if not r:
            raise Refused(E["gone"])
        if r["sha"] != str(body.get("sha") or ""):
            return r, False
        own = r["text_source"].get("kind") != "source"
        new = _clean({"venue": r["venue"], **fields, **({"own_text": True} if own else {
            "text_from": r["text_source"].get("id"), "translated": r["text_source"].get("translated")})}, r, Desk(b))
        _put(b["id"], r, (r["venue"], r["item_key"], r["unit_ref"]), new, by, None)
        db.x("UPDATE listing_content SET note='', note_at=NULL, look=0 WHERE id=?", (r["id"],))
    _looked_now(b, [r["id"]])
    recheck(b, [r["id"]])
    events.state(b["id"], SIGNAL)
    return _rows(b["id"], [r["id"]])[0], True



def _line_id(rows_: list[dict]) -> tuple[str, str]:
    return "g" + "+".join(str(r["id"]) for r in rows_), "+".join(r["sha"][:16] for r in rows_)


def _split(content_id: Any, sha: str = "") -> tuple[list[int], list[str]]:
    s = str(content_id or "")
    ids = [int(x) for x in s.removeprefix("g").split("+") if x.isdigit()]
    return ids, str(sha or "").split("+") if s.startswith("g") else [str(sha or "")]


def _as_named(b: Any, content_id: Any, sha: str) -> list[dict] | None:
    """The rows of a content's id, in its order; None when one is gone or has another sha now."""
    ids, shas = _split(content_id, sha)
    rows_ = {r["id"]: r for r in _rows(rights._bid(b), ids)}
    if not ids or len(ids) != len(shas) or any(
            i not in rows_ or len(s) < 16 or not rows_[i]["sha"].startswith(s) for i, s in zip(ids, shas)):
        return None
    return [rows_[i] for i in ids]


def find(bid: str, venue: str, *, position: Any = None, unit: str = "", item: str = "") -> dict | None:
    """The content for a position (its id, or the dict of execution.open_positions), a piece or an item: the piece's own row first, then the item's."""
    venue = venue_at(venue)
    if isinstance(position, str):
        r = db.q1("SELECT id, key, trade_id, market_ref, detail FROM positions WHERE id=? AND business_id=?", (position, bid))
        position = {**r, "detail": db.jload(r["detail"], {})} if r else {"id": position}
    p = _known([position])[0] if isinstance(position, dict) else {}
    key = str(item or p.get("key") or "")
    refs = [str(x) for x in (p.get("id"), unit, (p.get("detail") or {}).get("venue_item_id"), p.get("market_ref")) if x]
    rows_ = {(r["item_key"], r["unit_ref"]): r for r in map(_row, db.q(
        f"SELECT * FROM listing_content WHERE business_id=? AND {_AT} AND item_key IN ({_marks([key, *refs])}) ORDER BY venue=?, id DESC",
        (bid, venue, venue, key, *refs, venue)))}
    if p.get("items") and not unit:
        return None
    for ref in refs:
        if r := rows_.get((key, ref)):
            return r
    if unit and (r := rows_.get((unit, ""))):
        return r
    return None if p.get("items") or not is_new(_condition_of(p)) else rows_.get((key, ""))


def _brief(r: dict, hosted: dict[int, bool]) -> dict:
    return {"id": r["id"], "sha": r["sha"], "state": "ready" if r["state"] == "used" else r["state"],
            "problems": r["problems"], "pictures": len(r["images"]), "hosted": all(hosted.get(i) for i in r["images"])}


def for_positions(b: dict, venue: str, positions: list[dict], account: str = "") -> dict[str, dict]:
    """{position id: {id, sha, state, problems, pictures, hosted[, items]}} for the exit engine's state, with the same few queries for one position and for thousands."""
    venue, M = venue_at(venue), WORDS["missing"]
    if not venue or not positions:
        return {}
    index = _index(b["id"], venue)
    if not index:
        return {}
    if b.get("status") != "archived" and rights.end_over(b):
        index = _index(b["id"], venue)
    got = {str(p["id"]): (p, [(u, _pick(index, p, u)) for u in _units(p)]) for p in _known(positions)}
    ids = list(dict.fromkeys(i for _p, xs in got.values() for _u, r in xs if r for i in r["images"]))
    hosted: dict[int, bool] = {}
    if ids:
        from . import listing_hosting
        hosted = listing_hosting.all_hosted(b, venue, account, ids)
    out = {}
    for pid, (p, xs) in got.items():
        rows_ = [r for _u, r in xs if r]
        if not rows_:
            continue
        if not p.get("items"):
            out[pid] = _brief(rows_[0], hosted)
            continue
        items = [{"venue_item_id": u["unit"], **(_brief(r, hosted) if r else {
            "id": None, "sha": "", "state": "missing", "problems": [M["one"]], "pictures": 0, "hosted": False})} for u, r in xs]
        states = {x["state"] for x in items}
        left = sum(x["state"] != "ready" for x in items)
        cid, sha = _line_id(rows_)
        out[pid] = {"id": cid, "sha": sha, "state": "refused" if "refused" in states else "draft" if left else "ready",
                    "problems": ([M["items"].format(n=left, total=len(items))] if left else []) + list(dict.fromkeys(
                        w for x in items if x["state"] == "refused" for w in x["problems"]))[:5],
                    "pictures": sum(x["pictures"] for x in items), "hosted": all(x["hosted"] for x in items),
                    "items": items}
    return out


def full(b: Any, content_id: Any, sha: str) -> dict | None:
    """The content itself, as the exit system's act gets it — None when it is another version now."""
    b = b if isinstance(b, dict) else db.business(b)
    rows_ = _as_named(b, content_id, sha)
    if not rows_:
        return None

    def one(r: dict) -> dict:
        pics = []
        for i in r["images"]:
            x = images.row(i, b)
            if x:
                pics.append({"id": i, "path": x["path"], "sha256": x["sha256"], "w": x["width"], "h": x["height"],
                             "alt": x["alt"] or r["title"], "ai": images.card(x, "")["ai"] or bool(x["ai"]), "mime": x["mime"],
                             "camera": x["kind"] not in ("listing", "made")})
        return {**{k: r[k] for k in ("id", "sha", *SHOWN)}, "images": pics,
                "aspects": {k: v if isinstance(v, list) else [v] for k, v in r["aspects"].items()}}
    if not str(content_id).startswith("g"):
        return {**one(rows_[0]), "items": []}
    items = [{"venue_item_id": r["unit_ref"] or r["item_key"], **one(r)} for r in rows_]
    return {"id": content_id, "sha": sha, "venue": rows_[0]["venue"], "item_key": rows_[0]["item_key"], "unit_ref": "",
            "title": "", "description": "", "aspects": {}, "category": "", "condition": "", "images": [], "items": items}


def still_ok(b: Any, content_id: Any, sha: str) -> tuple[bool, str]:
    """May it go online in this very moment?"""
    rows_ = _as_named(b, content_id, sha)
    if not rows_:
        return False, ""
    d = Desk(b)
    for r in rows_:
        got = _verdict(d, r)
        if got["state"] not in ("ready", "used"):
            if r["state"] in ("ready", "used"):
                recheck(d.b, [r["id"]])
            return False, " ".join(got["problems"][:3])
    return True, ""


def used(event_id: Any, back: bool = False) -> bool:
    """An act that carried content was confirmed, or the marketplace shows it with another price (exit_prices: confirmed, mismatch): what is online now, and under which permission."""
    try:
        return _used(event_id, back)
    except Exception as e:
        events.emit("error", f"what a listing shows could not be written down: {type(e).__name__}: {str(e)[:200]}")
        return False


CARRY = ("list", "reprice", "revise")


def _under(d: Desk, venue: str, v: dict, seen: dict) -> list[tuple[int | None, str, int | None]]:
    out: list[tuple[int | None, str, int | None]] = []
    for i in v["images"]:
        under = d.book.usable(i, {"use": venue})[2] or sorted({x["grant_id"] for y in d.chain(i) for x in d.book.links(y["id"])
                                                               if x["grant_id"]})
        out += [(i, "", g) for g in under] or [(i, "", None)]
    t = d.text(v["text_source"].get("id")) if v["text_source"].get("kind") == "source" else None
    for page in dict.fromkeys([*([t["page_url"]] if t else []), *(m["page"] for m in seen.get("match") or [])]):
        under = rights.allows(d.bid, page_url=page, kind="texts", use=venue, grants=d.book.grants)[2] or [
            g["id"] for g in rights.rows(d.bid) if g["texts"] and any(rights.covers(s, rights.host_of(page)) for s in g["sites"])]
        out += [(None, page, g) for g in under]
    return out or [(None, "", None)]


def _used(event_id: Any, back: bool) -> bool:
    e = db.q1("SELECT * FROM exit_prices WHERE id=?", (event_id,))
    data = db.jload((e or {}).get("data"), {}) or {}
    if not e or e["kind"] not in CARRY or e["status"] not in ("confirmed", "mismatch") or not data.get("content_id"):
        return False
    bid, now, pid = e["business_id"], time.time(), e["position_id"]
    ids, shas = _split(data["content_id"], data.get("content_sha"))
    rows_ = {r["id"]: r for r in _rows(bid, ids)}
    d, venue = Desk(bid), rights.venue(e["venue"])
    p = db.q1("SELECT id, market_ref, detail FROM positions WHERE id=? AND business_id=?", (pid, bid)) or {"id": pid}
    names = _refs({**p, "detail": db.jload(p.get("detail"), {})})
    with db._write_lock:
        had = db.q("SELECT removed_at FROM content_uses WHERE event_id=?", (e["id"],))
        if had and not (back and all(x["removed_at"] for x in had)):
            return True
        if had:
            db.x("UPDATE content_uses SET removed_at=NULL, why='' WHERE event_id=?", (e["id"],))
        for n, i in enumerate(ids if not had else ()):
            r = rows_.get(i)
            if not r:
                continue
            s = shas[n] if n < len(shas) and shas[n] else r["sha"]
            sha = next((x for x in (r["sha"], *r["was"]) if x.startswith(s)), r["sha"])
            v = _version(r) if sha == r["sha"] else r["was"][sha]
            whole = r["unit_ref"] in names or not r["unit_ref"] and r["item_key"] == e["key"]
            mine = "" if whole and not str(data["content_id"]).startswith("g") else " AND content_id=?"
            db.x("UPDATE content_uses SET removed_at=?, why=? WHERE business_id=? AND position_id=? AND venue=? AND removed_at IS "
                 f"NULL{mine}", (now, WORDS["gone"]["replaced"], bid, pid, r["venue"], *((i,) if mine else ())))
            for img, page, g in _under(d, r["venue"], v, r["seen"] if sha == r["sha"] else {}):
                db.insert("content_uses", {"business_id": bid, "image_id": img, "page_url": page, "grant_id": g,
                                           "content_id": i, "sha": sha,
                                           "position_id": pid, "venue": r["venue"] or venue,
                                           "venue_ref": _line(data.get("venue_ref"), 300), "event_id": e["id"],
                                           "listed_at": e["ts"] or now})
        left: list[dict] = []
        if not had and str(data["content_id"]).startswith("g") and all(i in rows_ for i in ids):
            w = f"business_id=? AND position_id=? AND venue=? AND removed_at IS NULL AND content_id<>0 AND content_id NOT IN ({_marks(ids)})"
            a = (bid, pid, rows_[ids[0]]["venue"], *ids)
            left = db.q(f"SELECT DISTINCT content_id FROM content_uses WHERE {w}", a)
            db.x(f"UPDATE content_uses SET removed_at=?, why=? WHERE {w}", (now, WORDS["gone"]["replaced"], *a))
    if rows_:
        recheck(db.business(bid), [*rows_, *(x["content_id"] for x in left)])
        events.state(bid, SIGNAL)
    return True


def uploaded(b: dict, ids: Iterable[int], *, venue: str, page: str, position: str = "") -> None:
    """Pictures a robot put on a page with `hcb browser upload` (market_access.py): written down with the permissions they stand on, so that the end of one names the page."""
    try:
        d, now, page = Desk(b), time.time(), _line(page, 300)
        with db._write_lock:
            for i in dict.fromkeys(ids):
                r = d.book.row(i)
                pid = position or (r or {}).get("unit") or ""
                if not r or db.q1("SELECT 1 FROM content_uses WHERE business_id=? AND content_id=0 AND image_id=? AND venue=? AND "
                                  "venue_ref=? AND removed_at IS NULL LIMIT 1", (b["id"], i, venue, page)):
                    continue
                if pid and not db.q1("SELECT 1 FROM positions WHERE id=? AND business_id=?", (pid, b["id"])):
                    pid = ""
                for g in d.book.usable(i, {"use": venue})[2] or (None,):
                    db.insert("content_uses", {"business_id": b["id"], "image_id": i, "grant_id": g, "content_id": 0,
                                               "position_id": pid, "venue": venue, "venue_ref": page, "listed_at": now})
    except Exception as e:
        events.emit("error", f"pictures put on a site could not be written down: {type(e).__name__}: {str(e)[:200]}",
                    business_id=b["id"])


def gone(position_ids: Any, venue: str = "", why: str = "") -> None:
    """These positions' listings are not online any more (a confirmed cancel, a venue check that shows them gone, a closed position); `venue`: at that marketplace only."""
    try:
        ids = [str(x) for x in ([position_ids] if isinstance(position_ids, str) else position_ids or [])]
        hit: list[dict] = []
        for n in range(0, len(ids), 500):
            part = ids[n:n + 500]
            w, a = f"removed_at IS NULL AND position_id IN ({_marks(part)})", [*part]
            if venue:
                w, a = w + " AND venue=?", [*a, rights.venue(venue)]
            with db._write_lock:
                hit += db.q(f"SELECT DISTINCT business_id, content_id, grant_id FROM content_uses WHERE {w}", a)
                db.x(f"UPDATE content_uses SET removed_at=?, why=? WHERE {w}", (time.time(), _line(why, 200), *a))
        for bid in {x["business_id"] for x in hit}:
            b = db.business(bid)
            if b:
                recheck(b, {x["content_id"] for x in hit if x["business_id"] == bid})
                events.state(bid, SIGNAL)
                over = {g["id"] for g in rights.rows(bid) if g["status"] not in ("active", "draft", "waiting")}
                if over & {x["grant_id"] for x in hit}:
                    rights.sync_tasks(b)
    except Exception as e:
        events.emit("error", f"a listing's end could not be written down: {type(e).__name__}: {str(e)[:200]}")


def pieces(b: dict) -> list[dict]:
    out: dict[str, dict] = {}
    for p in stock(b):
        refs = _refs(p)
        for u in _units(p):
            pid = u["unit"] or u["key"]
            if pid:
                out.setdefault(pid, {"id": pid, "name": u["title"] or pid, "used": not is_new(u["condition"]),
                                     "ref": u["unit"] if p.get("items") else (refs[1] if len(refs) > 1 else refs[0])})
    names: dict[str, int] = {}
    for x in out.values():
        names[x["name"]] = names.get(x["name"], 0) + 1
    return sorted(({"id": x["id"], "used": x["used"], "name": x["name"] if names[x["name"]] == 1 else f"{x['name']} ({x['ref']})"}
                   for x in out.values()), key=lambda x: x["name"].casefold())


def missing(b: dict, positions: list[dict], venue: str) -> list[dict]:
    """The positions without ready content at this marketplace: [{key, position, why}]."""
    M, index = WORDS["missing"], _index(b["id"], venue_at(venue))
    out = []
    for p in _known(positions):
        xs = [_pick(index, p, u) for u in _units(p)]
        left = [r for r in xs if not r or r["state"] not in ("ready", "used")]
        if not left:
            continue
        why = M["items"].format(n=len(left), total=len(xs)) if p.get("items") else _why_missing(left[0])
        out.append({"key": str(p.get("key") or ""), "position": p["id"], "why": why})
    return out


def waits_for(r: dict) -> str:
    """What a listing that is not ready waits for, for a robot at a marketplace's page (market_access.py)."""
    W = WORDS["robot_waits"]
    if r["note"]:
        return W["back"].format(note=r["note"])
    return W["app" if r["waits"] == "app" else "refused" if r["state"] == "refused" else "look"]


def _why_missing(r: dict | None) -> str:
    M = WORDS["missing"]
    if not r:
        return M["none"]
    if r["note"]:
        return M["back"].format(note=r["note"])
    if r["state"] == "refused":
        return M["refused"].format(why=(r["problems"] or [WORDS["state"]["refused"]])[0])
    return M["app" if r["waits"] == "app" else "draft"]


def wanted(b: dict, venue: str) -> list[dict]:
    index, out = _index(b["id"], venue), {}
    for p in stock(b):
        for u in _units(p):
            r = _pick(index, p, u)
            if r and (r["waits"] == "answer" or r["waits"] != "robot" and r["state"] != "refused"):
                continue
            k = (u["key"], r["unit_ref"] if r else u["unit"])
            if k in out:
                out[k]["qty"] += u["qty"]
                continue
            out[k] = {**u, "unit": k[1], "why": _why_missing(r), "note": r["note"] if r else "",
                      "content": r["id"] if r else None}
    return list(out.values())



def _ended(g: dict) -> bool:
    return g["status"] in rights.ENDED


def _last(grants: Iterable[dict]) -> int | None:
    """The one of these permissions that ended last: what its letter says about the end counts."""
    return max(((g["ended_at"] or 0, g["id"]) for g in grants), default=(0, None))[1]


def _move_on(b: dict, d: Desk) -> None:
    """What went online under a permission that is over stands on the one that covers it now — a renewed letter has its own rule for the end."""
    all_ = {g["id"]: g for g in rights.rows(b)}
    for u in db.q("SELECT * FROM content_uses WHERE business_id=? AND removed_at IS NULL AND grant_id IS NOT NULL", (b["id"],)):
        g = all_.get(u["grant_id"])
        if not g or not _ended(g):
            continue
        ask = {"use": u["venue"]}
        now = d.book.usable(u["image_id"], ask)[2] if u["image_id"] else rights.allows(
            d.bid, page_url=u["page_url"], kind="texts", grants=d.book.grants, **ask)[2]
        new = next((i for i in now if set(all_[i]["sites"]) & set(g["sites"])), now[0] if now else None)
        if not now:
            kind = "photos" if u["image_id"] else "texts"
            under = {x["grant_id"] for y in d.chain(u["image_id"]) for x in d.book.links(y["id"])} if u["image_id"] else set(all_)
            page = rights.host_of(u["page_url"]) if u["page_url"] else ""
            new = _last(x for x in all_.values() if x["id"] in under and _ended(x) and set(x["sites"]) & set(g["sites"]) and
                        not rights.judge({**x, "valid_from": "", "valid_until": ""}, page=page or x["sites"][0], asset="",
                                         kind=kind, use=u["venue"])[0])
        if new and new != g["id"] and (now or (all_[new]["ended_at"] or 0, new) > (g["ended_at"] or 0, g["id"])):
            db.x("UPDATE content_uses SET grant_id=? WHERE id=?", (new, u["id"]))


def _at_end(b: dict, g: dict) -> list[dict]:
    """rights.on_end: the listings that still show something of this permission, which no other one covers now: [{title, venue, maybe}]."""
    bid, out = b["id"], {}
    if not db.q1("SELECT 1 FROM listing_content WHERE business_id=? UNION ALL SELECT 1 FROM content_uses WHERE business_id=? "
                 "LIMIT 1", (bid, bid)):
        return []
    d, by_hand = Desk(b), {}
    _move_on(b, d)
    for u in db.q("SELECT u.*, c.title FROM content_uses u LEFT JOIN listing_content c ON c.id=u.content_id WHERE "
                  "u.business_id=? AND u.grant_id=? AND u.removed_at IS NULL ORDER BY u.id", (bid, g["id"])):
        if (d.book.usable(u["image_id"], {"use": u["venue"]}) if u["image_id"] else rights.allows(
                bid, page_url=u["page_url"], kind="texts", use=u["venue"], grants=d.book.grants))[0]:
            continue
        if u["content_id"]:
            out.setdefault((u["content_id"], u["position_id"]), {"title": u["title"] or "", "venue": u["venue"], "maybe": False})
        else:
            by_hand.setdefault((u["venue"], u["venue_ref"]), []).append(u)
    for (venue, page), us in by_hand.items():
        out[0, f"{venue} {page}"] = {"venue": venue, "maybe": True, "title": WORDS["upload"].format(
            n=rights._and(f"#{i}" for i in dict.fromkeys(u["image_id"] for u in us)), page=page,
            day=rights._day_words(rights.today(us[0]["listed_at"])))}
    from . import execution
    for e in db.q(f"SELECT position_id, data FROM exit_prices x WHERE business_id=? AND kind IN ({_marks(CARRY)}) AND (status IN "
                  "('sent','unknown') AND json_extract(data,'$.content_id') IS NOT NULL OR json_extract(data,"
                  "'$.content_sent.content_id') IS NOT NULL AND EXISTS (SELECT 1 FROM positions p WHERE p.business_id="
                  f"x.business_id AND p.id=x.position_id AND p.gone_at IS NULL AND p.status IN ({_marks(execution.OPEN_POS)})) AND "
                  "NOT EXISTS (SELECT 1 FROM exit_prices y WHERE y.business_id=x.business_id AND y.position_id=x.position_id "
                  "AND y.id>x.id AND y.status IN ('confirmed','mismatch') AND (y.kind='cancel' OR y.content_sha!='')))",
                  (bid, *CARRY, *execution.OPEN_POS)):
        data = db.jload(e["data"], {}) or {}
        data = data.get("content_sent") or data
        over = {x["id"]: x for x in rights.rows(b) if _ended(x)}
        for r in _rows(bid, _split(data["content_id"])[0]):
            t = d.text(r["text_source"].get("id")) if r["text_source"].get("kind") == "source" else None
            under = {_last(over[x["grant_id"]] for x in d.book.links(y) if x["grant_id"] in over)
                     for i in r["images"] for y in d.book.bottom(i)} | ({_last(
                         x for x in over.values() if any(rights.covers(s, rights.host_of(t["page_url"])) for s in x["sites"]))} if t else set())
            if g["id"] in under and _verdict(d, r)["no"]:
                out.setdefault((r["id"], e["position_id"]), {"title": r["title"], "venue": r["venue"], "maybe": True})
    stale = [r["id"] for r in db.q("SELECT id FROM listing_content WHERE business_id=? AND state IN ('ready','used')", (bid,))
             if r["id"] in {k[0] for k in out}]
    if stale:
        recheck(b, stale)
    return list(out.values())


rights.on_end(_at_end)



def waiting(bid: str) -> int:
    """How many listings wait for the member's look."""
    return db.q1("SELECT COUNT(*) n FROM listing_content WHERE business_id=? AND waits='look' AND state='draft'", (bid,))["n"]


def _shop_ref(venue: str, place: str) -> str:
    return f"{SHOP_REF}{venue}:{hashlib.sha256(place.encode()).hexdigest()[:12]}"


def _shops_asked(bid: str) -> list[tuple[str, str, int]]:
    """The answers about a shop that a robot's browser needs (`upload_terms`), while a permission in force asks for them."""
    active = {_place(g["territory"]): g["id"] for g in rights.rows(bid, ("active",)) if g["territory"]}
    return [(r["venue"], r["territory"], active[r["territory"]]) for r in db.q(
        "SELECT venue, territory FROM listing_shops WHERE business_id=? AND only<0", (bid,)) if r["territory"] in active] if \
        active else []


def upload_terms(b: dict, ids: Iterable[int], use: str, site: str) -> tuple[dict[int, list[str]], list[str], list[tuple]]:
    d, stop, lines, ask = Desk(b), {}, [], []
    key = use if use in VENUES and use != OTHER else site
    for i in dict.fromkeys(ids):
        for y in d.book.bottom(i):
            under = {x["grant_id"] for x in d.book.links(y)} & set(d.book.usable(i, {"use": use})[2]) & set(d.grants)
            found = []
            for g in sorted(under):
                place, credit = _place(d.grants[g]["territory"]), " ".join(str(d.grants[g]["credit_line"] or "").split())
                found.append((bool(place and not d.shops.get((key, place))), bool(credit), g, credit))
            if not found:
                continue
            shut, _has, g, credit = min(found)
            if shut:
                t = _terms(d, d.grants[g], key, credit)
                stop.setdefault(i, []).extend(t["words"])
                ask += t["shops"]
            elif credit:
                lines.append(credit)
    return stop, list(dict.fromkeys(lines)), ask


def ask_shops(b: dict, ask: Iterable[tuple[str, str, int]]) -> None:
    """The member's one question about each of these shops, for a robot's browser: kept until they answer it."""
    for venue, place, _g in ask:
        db.x("INSERT INTO listing_shops(business_id, venue, territory, only, said_by, said_at) VALUES(?,?,?,-1,'',?) ON CONFLICT"
             "(business_id, venue, territory) DO NOTHING", (b["id"], venue, place, time.time()))
    sync_tasks(b, ask)


def sync_tasks(b: dict, shops: Iterable[tuple[str, str, int]] = (), whole: bool = False) -> None:
    """The one row for the member's look, and one for each answer about a shop that a listing needs (`shops`; `whole`: these are all of them)."""
    T, bid = WORDS["task"], b["id"]
    if b.get("status") == "archived":
        return
    n = waiting(bid)
    if n:
        last = db.q1("SELECT MAX(updated_at) m FROM listing_content WHERE business_id=? AND waits='look' AND state='draft'",
                     (bid,))["m"]
        new = not member_tasks.find(CATEGORY, REF, bid)
        words = f"{n:,} {T['listings'][n != 1]}"
        member_tasks.put(CATEGORY, REF, T["title"].format(n=words), T["body"], bid=bid, checklist=True, about=f"to:{last}",
                         links=[{"title": T["open"], "url": f"#/b/{bid}/pictures?part=review"}],
                         bell=T["bell"].format(n=words) if new else "")
    else:
        member_tasks.close(CATEGORY, REF, bid, T["over"], done=True)
    want = {}
    for venue, place, gid in shops:
        g = rights.get(bid, gid)
        if g:
            w = {"venue": _shop_name(venue), "place": _line(g["territory"], 100), "who": rights.who(g),
                 "site": rights._sites(g)}
            want[_shop_ref(venue, place)] = {
                "title": T["shop"].format(**w), "body": T["shop_body"].format(**w), "about": f"{venue}\n{place}",
                "options": [T["shop_yes"], T["shop_no"]], "bell": T["shop_bell"].format(**w)}
    if whole:
        member_tasks.sync(SHOP_CATEGORY, bid, want, note=T["shop_over"], done=True)
    else:
        for ref, w in want.items():
            member_tasks.put(SHOP_CATEGORY, ref, w["title"], w["body"], bid=bid, options=w["options"], about=w["about"],
                             bell="" if member_tasks.find(SHOP_CATEGORY, ref, bid) else w["bell"])


def at_work(b: dict) -> bool:
    """Whether a robot makes listings now, or waits for the member's answer about them."""
    return bool(_working(b["id"]) or _asks(b["id"]))


def say_held(b: dict, n: int, since: float, write: bool = True) -> bool:
    """exit_content's look: `n` goods have waited for their listing for more than a day, the newest of them since `since` — the member's one row about it, over when none is left or a robot makes them."""
    T, bid = WORDS["task"], b["id"]
    had = member_tasks.find(HELD_CATEGORY, HELD_REF, bid)
    if not n or b.get("status") == "archived" or at_work(b):
        if had and write:
            member_tasks.close(HELD_CATEGORY, HELD_REF, bid, T["held_over"], done=not n)
        return False
    words, about, back = f"{n:,} {T['items'][n != 1]}", f"since:{since}", len(given_up(b))
    if not had and _away(bid, HELD_CATEGORY, HELD_REF, since):
        return False
    if not write:
        return not had
    return bool(member_tasks.put(
        HELD_CATEGORY, HELD_REF, T["held"].format(n=words), T["held_body"] + (
            "\n\n" + T["held_back"].format(n=_count(back)) if back else ""), bid=bid, checklist=True, about=about,
        links=[{"title": T["held_open"], "url": f"#/b/{bid}/pictures"}], bell=T["held_bell"].format(n=words))) and not had


def _away(bid: str, category: str, ref: str, since: float) -> bool:
    """They put this row away, and nothing has come since."""
    r = db.q1("SELECT about FROM tasks WHERE business_id=? AND category=? AND ref=? AND about LIKE 'since:%' ORDER BY id DESC "
              "LIMIT 1", (bid, category, ref))
    return bool(r) and since <= float(r["about"][6:])


def pictures_task(bid: str) -> dict | None:
    return member_tasks.find(PIC_CATEGORY, PIC_REF, bid)


def say_pictures(b: dict, venue: str, bad: list[dict], write: bool = True) -> bool:
    T, bid, had, n = WORDS["task"], b["id"], pictures_task(b["id"]), len(bad)
    if not n or b.get("status") == "archived":
        if had and write:
            member_tasks.close(PIC_CATEGORY, PIC_REF, bid, T["pics_over"], done=True)
        return False
    since, name = max(x["since"] for x in bad), _shop_name(venue)
    if not had and _away(bid, PIC_CATEGORY, PIC_REF, since):
        return False
    if not write:
        return not had
    title = T["pics"].format(venue=name, n=_count(n))
    shown = "\n".join(T["pics_one"].format(title=_line(x["title"], 120), why=_line(x["why"], 200)) for x in bad[:5])
    return bool(member_tasks.put(
        PIC_CATEGORY, PIC_REF, title, "\n\n".join(filter(None, (T["pics_body"].format(venue=name), shown, T["pics_do"]))), bid=bid,
        checklist=True, about=f"since:{since}", links=[{"title": T["held_open"], "url": f"#/b/{bid}/pictures"}],
        bell=f"{title}.")) and not had


def _held_refuse(t: dict, op: str, answer: str) -> str | None:
    return WORDS["task"]["held_done"] if op == "done" else None


def _task_refuse(t: dict, op: str, answer: str) -> str | None:
    b = db.business(t["business_id"])
    if b and waiting(b["id"]):
        return WORDS["task"]["done"] if op == "done" else None
    if b:
        sync_tasks(b)
    return None if op == "dismiss" else member_tasks.WORDS["over"]


def say_shop(b: dict, venue: Any, territory: Any, only: Any, by: str) -> str:
    """The member's: this shop sells only where the permission counts, or not."""
    if not caller.is_member(by):
        raise Refused(rights.WORDS["err"]["agent"])
    if not isinstance(only, bool) or not _place(territory):
        raise Invalid(WORDS["err"]["shop"])
    place = _place(territory)
    if not db.q1("SELECT 1 FROM listing_shops WHERE business_id=? AND venue=? AND territory=?", (b["id"], str(venue), place)):
        venue = venue_key(venue)
    db.x("INSERT INTO listing_shops(business_id, venue, territory, only, said_by, said_at) VALUES(?,?,?,?,?,?) ON "
         "CONFLICT(business_id, venue, territory) DO UPDATE SET only=excluded.only, said_by=excluded.said_by, "
         "said_at=excluded.said_at", (b["id"], venue, place, int(only), by, time.time()))
    recheck(b)
    return WORDS["said"]["shop_yes" if only else "shop_no"]


def shops(b: dict) -> list[dict]:
    said = {(r["venue"], r["territory"]): bool(r["only"]) for r in db.q(
        "SELECT * FROM listing_shops WHERE business_id=? AND only>=0", (b["id"],))}
    out: dict[tuple[str, str], dict] = {}
    for v in db.q("SELECT venue FROM listing_content WHERE business_id=? UNION SELECT venue FROM listing_shops WHERE business_id=? "
                  "ORDER BY venue", (b["id"], b["id"])):
        for g in rights.rows(b["id"], ("active",)):
            k = (v["venue"], _place(g["territory"]))
            page = f"https://{g['sites'][0]}/" if g["sites"] else ""
            use = k[0] if k[0] in VENUES else rights.venue(k[0])
            if k[1] and any(rights.allows(b["id"], page_url=page, kind=x, use=use, grants=[g])[0] for x in ("photos", "texts")):
                name, place = _shop_name(k[0]), _line(g["territory"], 100)
                out.setdefault(k, {"venue": k[0], "venue_name": name, "territory": place, "only": said.get(k),
                                   "question": WORDS["task"]["shop"].format(venue=name, place=place)})
    return list(out.values())


def _shop_answer(t: dict, answer: str) -> str:
    venue, _, place = str(t.get("about") or "").partition("\n")
    yes = member_tasks.pick(t, answer) == member_tasks.options(t)[0]
    return say_shop(db.business(t["business_id"]), venue, place, yes, "the member")


member_tasks.register(CATEGORY, refuse=_task_refuse, page=True, away=True)
member_tasks.register(HELD_CATEGORY, refuse=_held_refuse, page=True, away=True)
member_tasks.register(PIC_CATEGORY, refuse=lambda t, op, answer: WORDS["task"]["pics_done"] if op == "done" else None, page=True,
                      away=True)
member_tasks.register(SHOP_CATEGORY, answer=_shop_answer,
                      refuse=lambda t, op, answer: WORDS["task"]["shop_keep"] if op == "dismiss" else None)



ALLOWED = frozenset({
    "listing_set", "listing_check", "listing_show", "listing_list", "source_text", "rights_list", "rights_request",
    "image_fetch", "image_status", "image_wait", "image_pictures", "image_add", "image_list", "image_show", "image_check",
    "image_reject", "image_prepare", "image_create", "image_edit", "image_cutout",
    "browser", "web_fetch", "web_search", "position_list", "instrument_show", "exit_show", "trade_list", "collector_list",
    "data_storage", "text_kit", "whoami", "context", "answers", "notes", "note", "progress", "memory_show", "memory_add",
    "skill_list", "ask", "done", "blocked", "ram_acquire", "ram_attach", "ram_cancel", "ram_release", "ram_status"})
LOOKS = frozenset({"open", "shot", "text", "scroll", "wait", "control", "tab", "close", "save-image", "elements"})


def order_of(bid: str) -> dict | None:
    """What the member ordered last: the run at work is for it (one robot of this role at a time)."""
    r = db.q1("SELECT * FROM listing_orders WHERE business_id=? AND follows IS NULL ORDER BY id DESC LIMIT 1", (bid,))
    return {**r, "kinds": db.jload(r["kinds"], {}) or {}} if r else None


def _tries(o: dict, since: float) -> int:
    """How many robots of this order were queued after `since`."""
    return db.q1("SELECT COUNT(*) n FROM listing_orders WHERE business_id=? AND COALESCE(follows, id)=? AND created_at>?",
                 (o["business_id"], o["id"], since))["n"]


def _robots(bid: str) -> dict[str, dict]:
    rows_ = db.q("SELECT id, follows, run_id, created_at, told FROM listing_orders WHERE business_id=? ORDER BY id", (bid,))
    own, out = {o["run_id"]: o for o in rows_ if o["run_id"]}, {}
    for r in db.q("SELECT id, status, created_at, ended_at FROM runs WHERE business_id=? AND role=? ORDER BY created_at, id",
                  (bid, ROLE)):
        if o := own.get(r["id"]) or next((o for o in reversed(rows_) if o["created_at"] <= r["created_at"]), None):
            out[r["id"]] = {**r, "order": o["follows"] or o["id"], "told": db.jload(o["told"], []) or [],
                            "again": bool(o["follows"])}
    return out


def spent(order: dict) -> tuple[int, float]:
    """(pictures ordered, dollars) by the robots of the member's order: what it cost, or will."""
    mine = [rid for rid, r in _robots(order["business_id"]).items() if r["order"] == order["id"]]
    r = db.q1("SELECT SUM(ok) n, SUM(unsure + CASE WHEN ok THEN usd ELSE 0 END) s FROM (SELECT unsure, COALESCE(cost, est_cost, 0) usd, "
              "(status NOT IN ('failed','refused') OR paid_at IS NOT NULL) ok FROM image_jobs WHERE business_id=? AND run_id IN "
              f"({_marks(mine)}) AND op IN ({_marks(image_make.OPS)}) AND created_at>=?)",
              (order["business_id"], *mine, *image_make.OPS, order["created_at"]))
    return int(r["n"] or 0), float(r["s"] or 0)


def stands(b: dict) -> list[tuple[dict, dict]]:
    """[(an order of the member, how its pictures stand)], the oldest first, of the orders that have any: {all, made, wait, late, last: when its last robot ended, stopped}."""
    bid, robots = b["id"], _robots(b["id"])
    jobs: dict[int, list[dict]] = {}
    for j in db.q("SELECT j.run_id, j.status, j.image_id, j.unit, j.refs, j.args, j.op, j.created_at, j.ended_at, i.state FROM "
                  "image_jobs j JOIN runs r ON r.id=j.run_id LEFT JOIN image_files i ON i.id=j.image_id WHERE j.business_id=? AND "
                  f"r.role=? AND j.op IN ({_marks(image_make.OPS)}) AND j.status NOT IN ('failed','refused') ORDER BY j.id",
                  (bid, ROLE, *image_make.OPS)):
        if r := robots.get(j["run_id"]):
            jobs.setdefault(r["order"], []).append(j)
    out, shown, busy = [], None, any(r["status"] in ("queued", "running") for r in robots.values())
    for o in db.q("SELECT * FROM listing_orders WHERE business_id=? AND follows IS NULL ORDER BY id", (bid,)):
        some = [j for j in jobs.get(o["id"]) or [] if j["created_at"] >= o["created_at"]]
        if not some:
            continue
        mine = [r for r in robots.values() if r["order"] == o["id"]]
        done = [r for r in mine if r["status"] == "done"]
        s = {"all": len(some), "made": sum(j["status"] == "done" for j in some), "late": [],
             "last": max((r["ended_at"] or r["created_at"] for r in mine), default=0), "stopped": mine[-1]["status"] == "stopped"}
        s["wait"] = s["all"] - s["made"]
        out.append(({**o, "kinds": db.jload(o["kinds"], {}) or {}}, s))
        if busy or s["stopped"]:
            continue
        told = {i for r in done for i in r["told"]}
        seen = max((r["ended_at"] or 0 for r in done if not r["again"]), default=0)
        late = [j for j in some if j["status"] == "done" and j["state"] == "usable" and j["image_id"] not in told and
                (j["ended_at"] or 0) > max(seen, (r["ended_at"] or 0) if (r := robots[j["run_id"]])["status"] == "done" else 0)]
        if late and shown is None:
            d = Desk(b)
            shown = {y["id"] for r in _rows(bid) for i in r["images"] for y in d.chain(i)}
        s["late"] = [{"id": j["image_id"], "unit": j["unit"], "refs": db.jload(j["refs"], []) or [], "at": j["ended_at"],
                      "kind": (db.jload(j["args"], {}) or {}).get("template") or j["op"]} for j in late if j["image_id"] not in shown]
    return out


def _tried(o: dict, s: dict) -> bool:
    """Whether enough robots were started for the late pictures of an order: no other one starts for them."""
    return _tries(o, max(x["at"] for x in s["late"])) >= BACK_TRIES


def _coming(b: dict) -> tuple[int, int]:
    """(made, ordered) of the orders some of whose pictures are still to get onto their listings."""
    some = [s for o, s in stands(b) if not s["stopped"] and (s["wait"] or s["late"] and not _tried(o, s))]
    return sum(s["made"] for s in some), sum(s["all"] for s in some)


def given_up(b: dict) -> dict[int, float]:
    """{content: when the member sent it back} of those no robot writes again: BACK_TRIES of them ended without it."""
    bid = b["id"]
    notes = {r["id"]: r["note_at"] or 0 for r in db.q("SELECT id, note_at FROM listing_content WHERE business_id=? AND note<>''", (bid,))}
    o = order_of(bid) if notes else None
    if not o or not o["back"] or o["created_at"] < max(notes.values()) or at_work(b) or _tries(o, max(notes.values())) < BACK_TRIES:
        return {}
    return notes


def _size(venue: str) -> str:
    return image_make.VENUE_SIZE.get(venue) or image_make.setting("image_size")


def command_refusal(cmd: str, body: Any, ctx: dict) -> str | None:
    """agent_api.role_refusal: a listings robot's command outside its work — None for every other robot."""
    rid = ctx.get("run_id")
    if not rid:
        return None
    run = db.q1("SELECT role FROM runs WHERE id=?", (rid,))
    if not run or run["role"] != ROLE:
        return None
    F, body = WORDS["refuse"], body if isinstance(body, dict) else {}
    if cmd not in ALLOWED:
        return F["other"].format(cmd=cmd.replace("_", " "))
    if cmd == "browser":
        what = str(body.get("cmd") or "")
        args = body.get("args") if isinstance(body.get("args"), dict) else {}
        if what not in LOOKS or args.get("maillink") or args.get("portfolio") is not None or args.get("member"):
            return F["browser"].format(cmd=_line(what, 40))
    return None


def order_refusal(b: dict, op: str, new: list[dict], run_id: str | None) -> str | None:
    run = db.q1("SELECT role FROM runs WHERE id=?", (run_id,)) if run_id else None
    if not run or run["role"] != ROLE:
        return None
    F, mine = WORDS["refuse"], (_robots(b["id"]).get(run_id) or {}).get("order")
    o = db.q1("SELECT * FROM listing_orders WHERE id=?", (mine,)) if mine else None
    if not o:
        return F["no_order"]
    if not o["most_pictures"]:
        return F["free"]
    chosen, known = (image_make.setting("image_cutout_model"), image_make.CUTTERS) if op == "cutout" else (
        o["model"], image_make.MODELS)
    for x in new:
        if x["model"] not in (chosen, *known):
            return F["model"].format(id=_line(x["model"], 80), chosen=chosen, known=", ".join(known))
    had, usd = spent(o)
    more = sum(x["est_cost"] or 0 for x in new)
    if had + len(new) > o["most_pictures"]:
        return F["count"].format(most=o["most_pictures"], had=had, left=max(0, o["most_pictures"] - had))
    if usd + more > o["most_usd"] + 1e-6:
        return F["usd"].format(most=image_make.usd(o["most_usd"]), had=image_make.usd(usd), usd=image_make.usd(more))
    return None


def pay_refusal(b: dict, job: dict, usd: float) -> str | None:
    """image_make.on_pay: a picture that is dearer now than when its robot ordered it (the model's price rose, or a call for it never got its answer), beyond the amount the member agreed to."""
    mine = (_robots(b["id"]).get(job.get("run_id")) or {}).get("order")
    o = db.q1("SELECT * FROM listing_orders WHERE id=?", (mine,)) if mine else None
    if not o or spent(o)[1] + usd - float(job.get("est_cost") or 0) <= o["most_usd"] + 1e-6:
        return None
    return WORDS["refuse"]["dearer"].format(most=image_make.usd(o["most_usd"]), usd=image_make.usd(usd))


image_make.on_order(order_refusal)
image_make.on_pay(pay_refusal)


def _engine(b: dict) -> dict:
    """What the exit engine says about content: {plan, consent, listed, waiting}."""
    from . import execution
    return execution.content_view(b)


def venue_of(b: dict, engine: dict | None = None) -> str:
    from . import execution
    plan = (engine or _engine(b)).get("plan") or {}
    if plan.get("venue") in VENUES:
        return plan["venue"]
    p = execution.active_plan(b["id"]) or execution.draft_plan(b["id"]) or {}
    doc = p.get("plan") if isinstance(p.get("plan"), dict) else {}
    named = rights.venue(doc.get("venue"))
    for key in VENUES:
        if key != OTHER and (named == key or re.search(rf"\b{key}\b", named)):
            return key
    r = db.q1("SELECT venue FROM listing_content WHERE business_id=? GROUP BY venue ORDER BY COUNT(*) DESC LIMIT 1", (b["id"],))
    return r["venue"] if r else ""


def _asks(bid: str) -> int | None:
    """The robot's own open question: its answer goes on with that work, so no second robot starts."""
    r = db.q1("SELECT t.id FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.business_id=? AND t.list='question' AND "
              "t.status='open' AND r.role=? ORDER BY t.id DESC LIMIT 1", (bid, ROLE))
    return int(r["id"]) if r else None


def _working(bid: str) -> dict | None:
    return db.q1("SELECT id, created_at FROM runs WHERE business_id=? AND role=? AND status IN ('queued','running') ORDER BY "
                 "created_at DESC LIMIT 1", (bid, ROLE))


def _kinds(v: Any) -> dict[str, int]:
    if v in (None, ""):
        return dict(KINDS)
    if isinstance(v, str):
        v = db.jload(v, None) if v.strip()[:1] in ("{", "[") else dict(
            (k.strip(), n.strip() or KINDS.get(k.strip(), 1) or 1) for k, _, n in (
                x.replace("=", ":").partition(":") for x in v.split(",") if x.strip()))
    if isinstance(v, list):
        v = {x.get("key"): x.get("count") for x in v if isinstance(x, dict)}
    ok = isinstance(v, dict) and all(k in KINDS and not isinstance(n, bool) and str(n).isdigit() and int(n) <= KIND_MAX
                                     for k, n in v.items())
    if not ok:
        raise Invalid(WORDS["err"]["kinds"].format(n=KIND_MAX))
    return {k: int(v.get(k) or 0) for k in KINDS}


def _one(model: str, venue: str, cut: bool = False, ask: bool = True) -> float | None:
    """What one picture costs, by the prices of the last day; they are read (`ask`) when there are none yet."""
    mid, size = (image_make.setting("image_cutout_model"), "1K") if cut else (model, _size(venue))
    got = image_make._per_picture(mid, size)
    if got is None and ask and image_make.key() and image_make.online():
        with contextlib.suppress(Invalid, Refused):
            image_make.endpoints(mid)
        got = image_make._per_picture(mid, size)
    return got


def _most(usd: float) -> float:
    """The dollars the robot may order for at most: what the dialog says, to the cent."""
    return math.ceil(usd * OVER * 100 - 1e-6) / 100


def _estimate(b: dict, n: int, kinds: dict[str, int], model: str, venue: str, ask: bool = True) -> dict:
    M, made = WORDS["make"], sum(v for k, v in kinds.items() if k != "cutout")
    cut = _one(model, venue, True, ask) if kinds["cutout"] else 0.0
    one = _one(model, venue, ask=ask) if made else 0.0
    pictures = n * sum(kinds.values())
    if cut is None or one is None:
        return {"pictures": pictures, "usd": None, "days": 1, "line": M["price"]}
    usd = n * (kinds["cutout"] * cut + made * one)
    usd = math.ceil(usd * 100 - 1e-6) / 100
    days = image_make._days(b["id"], usd + image_make.waiting(b["id"])[1], time.time()) if pictures else 1
    line = M["estimate"].format(n=images.count(pictures), usd=image_make.usd(usd), most=image_make.usd(_most(usd))) if \
        pictures else M["estimate_free"]
    return {"pictures": pictures, "usd": usd, "days": days, "line": " ".join([line, *([M["days"].format(days=days)] if days > 1
                                                                                      else [])])}


def _able(b: dict, model: str = "") -> tuple[bool, bool, bool]:
    """(can photos be cut out, can new pictures be made from them, is there any photo): by the member's own photos, else by what the suppliers' permissions allow for the models that would get them."""
    if db.q1("SELECT 1 FROM image_files WHERE business_id=? AND state='usable' AND origin='member' LIMIT 1", (b["id"],)):
        return True, True, True
    theirs = [g for g in rights.rows(b, ("active",)) if g["photos"]]
    cut, model = image_make.setting("image_cutout_model"), model or image_make.setting("image_model")
    return (any(image_make.may_send(g, "cutout", cut) for g in theirs), any(image_make.may_send(g, "edit", model) for g in theirs),
            bool(theirs))


def _allowed(kinds: dict[str, int], able: tuple[bool, bool, bool]) -> dict[str, int]:
    return {k: n if able[0 if k == "cutout" else 1] else 0 for k, n in kinds.items()}


def _no_pictures(b: dict, able: tuple[bool, bool, bool] | None = None) -> tuple[str, str, str]:
    """Why no picture can be made for this business now, as things are: (the words, where that is settled, its button)."""
    M, bid = WORDS["make"], b["id"]
    if not image_make.key():
        return M["key"], image_make.HREF, M["key_b"]
    if image_make.block().get("why"):
        return M["stopped"], image_make.HREF, M["stopped_b"]
    if min(image_make.limit(bid), image_make.limit("")) <= 0:
        return M["zero"], image_make.HREF, M["zero_b"]
    if not images.library():
        return M["library"], "", ""
    cut, new, photos = able or _able(b)
    if not cut and not new:
        return M["locked" if photos else "photo"], f"#/b/{bid}/pictures", M["photo_b"]
    return "", "", ""


def _then(b: dict, engine: dict) -> str:
    T, on = WORDS["make"]["then"], bool((db.business(b["id"]) or b).get("autopilot_exit")) and bool(engine.get("plan"))
    return T["auto" if on and engine.get("consent") else "consent" if on else "none"]


def unused(b: dict, engine: dict) -> dict | None:
    """The selling plan puts no content on listings, so nothing of it would ever be used: the words, and the click that has the exit robot add it."""
    M = WORDS["make"]
    return {"text": M["unused"], "href": "", "button": M["unused_b"], "path": f"businesses/{b['id']}/exit/build",
            "body": {"steer": M["unused_steer"]}} if engine.get("unused") else None


def make_view(b: dict, n: Any = None, kinds: Any = None, model: Any = "", venue: Any = "") -> dict:
    from . import safety
    M, bid, engine = WORDS["make"], b["id"], _engine(b)
    venue = venue_key(venue) if venue else venue_of(b, engine)
    left = len(wanted(b, venue)) if venue else 0
    if n in (None, ""):
        n = left
    if isinstance(n, bool) or not str(n).isdigit() or left and not 1 <= int(n) <= left:
        raise Invalid(WORDS["err"]["n"].format(n=f"{max(left, 1):,}"))
    n, model = int(n), str(model or "") or image_make.setting("image_model")
    if model not in image_make.MODELS and model != image_make.setting("image_model"):
        raise Invalid(image_make.WORDS["err"]["model_name"].format(id=_line(model, 60)))
    able, free = _able(b, model), kinds in (None, "")
    no = _no_pictures(b, able)
    kinds = dict.fromkeys(KINDS, 0) if free and no[0] else _allowed(_kinds(""), able) if free else _kinds(kinds)
    part = "" if no[0] or able[0] and able[1] else M["no_new" if able[0] else "no_cut"]
    est = _estimate(b, n, kinds, model, venue)
    blocked: list[dict] = []
    made, all_ = _coming(b)
    notes = [x for x in (unused(b, engine), {"text": M["coming"].format(done=f"{made:,}", all=f"{all_:,}"), "href": "", "button": ""}
                         if all_ else None, {"text": f"{no[0]} {M['free']}" if no[0] not in (M["photo"], M["locked"]) else no[0],
                                             "href": no[1], "button": no[2]} if free and no[0] else None,
                         {"text": part, "href": f"#/b/{bid}/pictures?part=permissions", "button": M["part_b"]} if free and part else None) if x]

    def stop(text: str, href: str = "", button: str = "") -> None:
        blocked.append({"text": text, "href": href, "button": button})
    if not venue:
        stop(M["venue"], f"#/b/{bid}/execute?show=selling", M["venue_b"])
    elif not left:
        stop(M["line_none"])
    if _working(bid):
        stop(M["working"])
    elif q := _asks(bid):
        stop(M["asks"], f"#/b/{bid}/tasks?q={q}", M["asks_b"])
    elif not (ok := safety.allow("run", b, member=True))[0]:
        stop(M["robots"].format(why=ok[1]))
    if est["pictures"]:
        if no[0]:
            stop(*no)
        elif _allowed(kinds, able) != kinds:
            stop(part, f"#/b/{bid}/pictures?part=permissions", M["part_b"])
        elif est["usd"] is None:
            stop(M["price"])
    models = []
    for mid in dict.fromkeys([image_make.setting("image_model"), *image_make.MODELS]):
        one = image_make._per_picture(mid, _size(venue))
        models.append({"id": mid, "name": image_make.about(mid)["label"], "usd_per_1000": None if one is None else round(
            one * 1000, 2)})
    return {"n": n, "n_missing": left, "venue": venue, "venue_name": rules_of(venue)["name"] if venue else "",
            "kinds": [{"key": k, "label": M["kinds"][k][0], "count": kinds[k], "hint": M["kinds"][k][1]} for k in KINDS],
            "models": models, "model": model, "estimate": est, "blocked": blocked, "ok": not blocked, "notes": notes,
            "title": M["title_free" if free and no[0] else "title"], "intro": f"{M['intro']} {_then(b, engine)}"}


class Moved(Exception):
    """What the member clicked on is not what they would get now: the new view, and the words."""

    def __init__(self, view: dict, words: str):
        self.view, self.words = view, words
        super().__init__(words)


def make(b: dict, body: Any, by: str) -> str:
    """The member's click: the robot starts with this order."""
    M, body = WORDS["make"], body if isinstance(body, dict) else {}
    if not caller.is_member(by):
        raise Refused(rights.WORDS["err"]["agent"])
    v = make_view(b, body.get("n"), body.get("kinds"), body.get("model"), body.get("venue"))
    if v["blocked"]:
        raise Moved(v, v["blocked"][0]["text"])
    try:
        seen = float(body.get("usd"))
    except (TypeError, ValueError):
        raise Moved(v, M["changed"]) from None
    if v["estimate"]["usd"] > seen + 0.005 or math.isnan(seen):
        raise Moved(v, M["moved"].format(usd=image_make.usd(v["estimate"]["usd"])))
    rid = _start(b, by, venue=v["venue"], n=v["n"], kinds={x["key"]: x["count"] for x in v["kinds"]}, model=v["model"],
                 pictures=v["estimate"]["pictures"], usd=v["estimate"]["usd"])
    if not rid:
        raise Moved(make_view(b, None, body.get("kinds"), body.get("model"), body.get("venue")), M["working"])
    return rid


def _start(b: dict, by: str, *, venue: str, n: int, kinds: dict, model: str, pictures: int, usd: float,
           back: bool = False, follows: dict | None = None, late: list[dict] | None = None) -> str | None:
    """The order written down and its robot queued; None when one works already."""
    from . import orchestrator, prompts
    bid, M = b["id"], WORDS["make"]
    if _working(bid) or _asks(bid):
        return None
    o = {"business_id": bid, "venue": venue, "n": n, "kinds": db.jdump(kinds), "model": model, "pictures": pictures, "usd": usd,
         "most_pictures": math.ceil(pictures * OVER - 1e-9), "most_usd": _most(usd), "back": int(back),
         "ordered_by": by, "created_at": time.time(), "told": db.jdump([x["id"] for x in late or []])}
    had = (0, 0.0)
    if follows:
        had = spent(follows)
        o.update(follows=follows["id"], most_pictures=follows["most_pictures"], most_usd=follows["most_usd"])
    o["id"] = db.insert("listing_orders", o)
    title, rid = M["run_add"].format(n=images.count(len(late))) if late else \
        M["run_back" if back else "run"].format(n=_count(n) if back else images.count(n, M["items"])), None
    try:
        prompt = prompts.listings_prompt(b, {**o, "kinds": kinds, "by": caller.third_person(by), "had": had, "late": late or []})
        rid = orchestrator.queue_subtask(b, ROLE, title, prompt, member=True, meta={"who": by, "listing_order": o["id"]})
    finally:
        if not rid:
            db.x("DELETE FROM listing_orders WHERE id=?", (o["id"],))
    if not rid:
        return None
    db.x("UPDATE listing_orders SET run_id=? WHERE id=?", (rid, o["id"]))
    member_tasks.close(HELD_CATEGORY, HELD_REF, bid, WORDS["task"]["held_over"], done=True)
    events.emit("supervisor", WORDS["event"]["make"].format(title=title, by=by), business_id=bid)
    events.state(bid, SIGNAL)
    return rid


def _go_on(b: dict, o: dict, late: list[dict] | None = None) -> str | None:
    """Another robot for an order the member gave: it has what is left of its amount, and no more."""
    return _start(b, o["ordered_by"], venue=o["venue"], n=o["n"], kinds=o["kinds"], model=o["model"], pictures=o["pictures"],
                  usd=o["usd"], back=bool(o["back"]), follows=o, late=late)


def _again_kinds(b: dict) -> dict[str, int]:
    """The pictures a listing that was sent back may have made: as many as a new one, of the kinds that can be made."""
    return _allowed(KINDS, _able(b)) if image_make.key() and images.library() else dict.fromkeys(KINDS, 0)


def back_line(b: dict, venue: str) -> str:
    M, kinds = WORDS["make"], _again_kinds(b)
    est = _estimate(b, 1, kinds, image_make.setting("image_model"), venue or OTHER, ask=False) if any(kinds.values()) else {}
    return M["back"].format(usd=image_make.usd(_most(est["usd"]))) if est.get("usd") else M["back_free"]


def write_again(b: dict, by: str) -> tuple[str | None, float, str]:
    """A robot for what the member sent back: (its run, what its pictures may cost, why none started)."""
    from . import safety
    paid = db.q1("SELECT MAX(created_at) t FROM listing_orders WHERE business_id=? AND back=1 AND follows IS NULL", (b["id"],))["t"]
    rows_ = db.q("SELECT venue, COUNT(*) n, SUM(COALESCE(note_at,0)>?) fresh FROM listing_content WHERE business_id=? AND note<>'' "
                 "GROUP BY venue ORDER BY n DESC", (paid or 0, b["id"]))
    ok, why = safety.allow("run", b, member=True)
    if not rows_ or not ok:
        return None, 0.0, why
    venue, n, model = rows_[0]["venue"], rows_[0]["n"], image_make.setting("image_model")
    kinds, new = _again_kinds(b), int(rows_[0]["fresh"] or 0)
    est = _estimate(b, new, kinds, model, venue)
    if est["usd"] is None or not new:
        kinds = dict.fromkeys(KINDS, 0)
        est = _estimate(b, new, kinds, model, venue)
    rid = _start(b, by, venue=venue, n=n, kinds=kinds, model=model, pictures=est["pictures"], usd=est["usd"], back=True)
    return rid, _most(est["usd"]), "" if rid else WORDS["make"]["asks" if _asks(b["id"]) else "working"]



def _names(b: dict, keys: Iterable[str]) -> dict[str, str]:
    """The items' names by their keys, sold ones too."""
    from . import execution
    keys = list(dict.fromkeys(keys))
    rows_ = db.q(f"SELECT key, trade_id, detail FROM positions WHERE business_id=? AND key IN ({_marks(keys)})", (b["id"], *keys))
    lines = {(tid, str(ln.get("key"))): ln for tid, t in execution._lines_of(sorted({r["trade_id"] for r in rows_
                                                                                     if r["trade_id"]})).items()
             for ln in t["lines"] if isinstance(ln, dict)}
    out = {}
    for r in rows_:
        d = db.jload(r["detail"], {})
        name = (lines.get((r["trade_id"], r["key"])) or {}).get("title") or (d.get("title") if isinstance(d, dict) else "")
        if name:
            out.setdefault(r["key"], _line(name, 200))
    return out


def cards(b: dict, rows_: list[dict], listed: dict | None = None) -> list[dict]:
    """Contents as the page shows them."""
    ids = list(dict.fromkeys(i for r in rows_ for i in r["images"]))
    pics = {r["id"]: r for n in range(0, len(ids), 500) for r in db.q(
        f"SELECT * FROM image_files WHERE business_id=? AND id IN ({_marks(ids[n:n + 500])})", (b["id"], *ids[n:n + 500]))}
    sites, names = images._sites(ids), _names(b, [r["item_key"] for r in rows_])
    shas: dict[int, set[str]] = {}
    for u in db.q(f"SELECT DISTINCT content_id, sha FROM content_uses WHERE removed_at IS NULL AND content_id IN "
                  f"({_marks(rows_)})", [r["id"] for r in rows_]):
        shas.setdefault(u["content_id"], set()).add(u["sha"])
    for cid, x in (listed or {}).items():
        if str(cid).isdigit() and isinstance(x, dict) and x.get("sha"):
            shas.setdefault(int(cid), set()).add(x["sha"])
    out = []
    for r in rows_:
        on = shas.get(r["id"]) or set()
        ok = r["approved_sha"] == r["sha"] and bool(r["approved_at"])
        out.append({
            "id": r["id"], "sha": r["sha"], "venue": r["venue"], "venue_name": rules_of(r["venue"])["name"],
            "item_key": r["item_key"], "unit_ref": r["unit_ref"], "item": names.get(r["item_key"]) or r["item_key"],
            "title": r["title"], "description": r["description"], "aspects": r["aspects"], "category": r["category"],
            "condition": r["condition"], "state": r["state"], "waits": r["waits"], "state_label": WORDS["waits"][r["waits"]] if
            r["waits"] and (r["state"] == "draft" or r["waits"] in ("robot", "answer")) else WORDS["state"][r["state"]], "problems": r["problems"],
            "warnings": r["warnings"], "note": r["note"], "images": [images.card(pics[i], sites.get(i, "")) for i in r["images"]
                                                                     if i in pics],
            "approved": ok, "approved_on": rights.today(r["approved_at"]) if ok else "", "listed": bool(on),
            "changed": bool(on) and r["sha"] not in on, "changed_label": WORDS["changed"] if on and r["sha"] not in on else "",
            "updated_on": rights.today(r["updated_at"]),
            "can": [*(["approve"] if r["state"] == "draft" and r["waits"] in ("look", "robot") else []), "back", "edit"]})
    return out


def listed(b: dict, *, state: str = "", venue: str = "", q: str = "", before: int = 0, n: int = 20) -> tuple[list[dict], int, int]:
    """(the newest contents that match, how many match in all, the id to ask `before` for the next ones, 0: that is all)."""
    where, args = ["business_id=?"], [b["id"]]
    if state == "look":
        where.append("waits='look' AND state='draft'")
    elif state:
        where.append("state=?")
        args.append(state)
    if venue:
        where.append("venue=?")
        args.append(venue_at(venue))
    if q:
        like = "%" + re.sub(r"([\\%_])", r"\\\1", _line(q, 200)) + "%"
        where.append("(title LIKE ? ESCAPE '\\' OR item_key LIKE ? ESCAPE '\\' OR unit_ref LIKE ? ESCAPE '\\')")
        args += [like] * 3
    total = db.q1(f"SELECT COUNT(*) n FROM listing_content WHERE {' AND '.join(where)}", args)["n"]
    if before:
        where.append("id<?")
        args.append(before)
    got = [_row(r) for r in db.q(f"SELECT * FROM listing_content WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?",
                                 (*args, n + 1))]
    return got[:n], total, got[n - 1]["id"] if len(got) > n else 0


def view(b: dict, *, member: bool = False, private: bool = True, state: str = "", venue: str = "", q: str = "", before: int = 0,
         n: int = 20) -> dict:
    """GET …/listings."""
    M, engine = WORDS["make"], _engine(b)
    own = [r["venue"] for r in db.q("SELECT DISTINCT venue FROM listing_content WHERE business_id=? AND instr(venue, '.')>0 "
                                    "ORDER BY venue", (b["id"],))]
    rows_, total, more = listed(b, state=state, venue=venue, q=q, before=before, n=max(1, min(n, PAGE_MAX))) if private else \
        ([], 0, 0)
    counts = {r["state"]: r["n"] for r in db.q("SELECT state, COUNT(*) n FROM listing_content WHERE business_id=? GROUP BY state",
                                               (b["id"],))}
    sells = venue_of(b, engine)
    left = len(wanted(b, sells)) if sells else 0
    done, all_ = _coming(b)
    no = _no_pictures(b)
    return {"rows": cards(b, rows_, engine.get("listed")), "total": total, "more": more,
            "counts": {**{s: counts.get(s, 0) for s in STATES}, "look": waiting(b["id"])},
            "venues": [{"key": k, "name": V["name"], "title_max": V["title_max"], "pictures": list(V["pictures"]),
                        "min_px": V["min_px"], "rules": [*V["rules"], *ALWAYS]} for k, V in ((k, rules_of(k)) for k in (*VENUES, *own))],
            "engine": engine if private else {**engine, "listed": {}}, "venue": sells, "shops": shops(b) if private else [],
            "make": {"n_missing": left, "line": M["line"].format(n=images.count(left, M["items"])) if left else
                     M["line_none"] if sells else M["venue"], "back": back_line(b, sells), "texts_only": bool(no[0]),
                     "goes_on": M["goes_on"].format(done=f"{done:,}", all=f"{all_:,}") if all_ and not _working(b["id"]) else "",
                     "unused": unused(b, engine) if private and any(counts.values()) else None},
            "words": {**WORDS["page"], "state": WORDS["state"], "waits": WORDS["waits"]}, "member": member}


def robot_view(r: dict, *, whole: bool = False) -> dict:
    out = {"id": r["id"], "key": r["item_key"], "unit": r["unit_ref"], "venue": r["venue"], "title": r["title"],
           "state": r["state"], "waits_for": {"look": "the member", "answer": "the member", "robot": "you", "app": "the app"}.get(r["waits"], ""),
           "problems": r["problems"], "warnings": r["warnings"], "note": r["note"], "images": r["images"],
           "approved": r["approved_sha"] == r["sha"]}
    if whole:
        out.update(text=r["description"], text_source=r["text_source"], aspects=r["aspects"], category=r["category"],
                   condition=r["condition"] or "new", sha=r["sha"], updated_on=rights.today(r["updated_at"]))
    return {k: v for k, v in out.items() if v not in ("", None, [], {}, False)}



def review(b: dict, now: float, apply: bool) -> list[dict]:
    """What a crash, a restore or a missed event left: [{check, problem, evidence, fix, applied}]."""
    from . import execution
    out: list[dict] = []
    bid = b["id"]

    def found(check_: str, problem: str, evidence: str, fix: str, do: Callable[[], Any] | None = None) -> None:
        if apply and do:
            do()
        out.append({"check": check_, "problem": problem, "evidence": evidence, "fix": fix, "applied": bool(apply and do)})

    over = [r["position_id"] for r in db.q(
        "SELECT DISTINCT u.position_id FROM content_uses u JOIN positions p ON p.id=u.position_id AND p.business_id=u.business_id "
        f"WHERE u.business_id=? AND u.removed_at IS NULL AND (p.status NOT IN ({_marks(execution.OPEN_POS)}) OR p.gone_at IS NOT "
        "NULL) AND p.updated_at<?", (bid, *execution.OPEN_POS, now - 3600))]
    if over:
        found("listing_uses", f"{len(over)} closed positions still count as listed", f"positions {over[:20]}",
              "write down that their listings are over", lambda: gone(over, why=WORDS["gone"]["closed"]))
    rows_, o = _rows(bid), order_of(bid)
    if not rows_ and not o:
        return out
    d = Desk(b, whole=True)
    off = [r["id"] for r in rows_ if (got := _verdict(d, r)) and (got["state"], got["waits"], got["problems"]) != (
        r["state"], r["waits"], r["problems"])]
    if off:
        found("listing_state", f"what is written down about {_count(len(off))} is not how they stand", f"ids {off[:20]}",
              "check them again", lambda: recheck(b, off))
    last = _last_text(bid)
    late = [r["id"] for r in rows_ if r["seen"].get("text") == _text_sha(r) and int(r["seen"].get("saved") or 0) < last]
    if late:
        since = min(int(r["seen"].get("saved") or 0) for r in rows_ if r["id"] in set(late))
        found("listing_texts", f"{_count(len(late))} were not compared with a text that was saved later", f"ids {late[:20]}",
              "compare them", lambda: [saved_text(b, t["id"]) for t in db.q(
                  "SELECT id FROM source_texts WHERE business_id=? AND id>? ORDER BY id", (bid, since))])
    stuck = [r["id"] for r in rows_ if r["waits"] == "app" and max(r["updated_at"], r["seen_after"]) < now - 3600]
    if stuck and not (_bg["thread"] and _bg["thread"].is_alive()):
        found("listing_look", f"{_count(len(stuck))} wait to be compared with their sources, and nothing compares them",
              f"ids {stuck[:20]}", "start the comparison", kick)
    if bool(waiting(bid)) != bool(member_tasks.find(CATEGORY, REF, bid)) and not (waiting(bid) and db.q1(
            "SELECT 1 FROM tasks WHERE business_id=? AND category=? AND ref=? AND status='dismissed'", (bid, CATEGORY, REF))):
        found("listing_task", "the member's task does not say which listings wait for their look", f"{waiting(bid)} wait",
              "write it again", lambda: sync_tasks(b))
    last = db.q1("SELECT MAX(COALESCE(ended_at, created_at)) t FROM runs WHERE business_id=? AND role=?", (bid, ROLE))["t"] or 0
    if last >= now - SAYS_S or b["status"] != "running" or _working(bid) or _asks(bid):
        return out
    back = [r["id"] for r in rows_ if r["note"] and (r["note_at"] or 0) < now - SAYS_S]
    if back:
        said = max(r["note_at"] or 0 for r in rows_ if r["note"])
        same = o if o and o["back"] and o["created_at"] >= said else None
        if not same or _tries(same, said) < BACK_TRIES:
            found("listing_back", f"{_count(len(back))} the member sent back have no robot", f"ids {back[:20]}",
                  "start the robot that writes them again", lambda: _go_on(b, same) if same else write_again(b, "the member"))
            return out
    for o, s in stands(b):
        if s["late"] and (not s["wait"] or s["last"] < now - 86400) and not _tried(o, s):
            found("listing_late", f"{images.count(len(s['late']))} were made after their robot had ended, and are on no listing",
                  f"pictures {[x['id'] for x in s['late'][:20]]}", "start the robot that puts them on their listings",
                  lambda: _go_on(b, o, s["late"]))
            break
    return out



def _state(state: str) -> str:
    if state and state not in (*STATES, "look"):
        raise Invalid(WORDS["err"]["state"].format(known=", ".join((*STATES, "look"))))
    return state


@router.get("/api/businesses/{bid}/listings")
def get_listings(bid: str, request: Request, state: str = "", venue: str = "", q: str = "", before: int = 0, n: int = 20):
    private = not rights.guest(request)
    b = rights.business_of(bid)
    return rights.say(lambda: view(b, private=private, member=private and caller.is_member(caller.label(request)),
                                   state=_state(state), venue=venue, q=q, before=before, n=n))


@router.get("/api/businesses/{bid}/listings/pieces")
def get_pieces(bid: str, request: Request):
    b = rights.business_of(bid)
    return {"pieces": [] if rights.guest(request) else pieces(b)}


@router.post("/api/businesses/{bid}/listings/approve")
def post_approve(bid: str, request: Request, body: dict = Body(default={})):
    by, b, S = rights.member_of(request), rights.business_of(bid, write=True), WORDS["said"]
    got = rights.say(lambda: approve(b, body.get("items"), by))
    out = {"done": got["done"], "changed": cards(b, _rows(bid, got["changed"])) if got["changed"] else [],
           "refused": got["refused"]}
    ok, left = len(got["done"]), len(got["waiting"])
    out["said"] = " ".join(x for x in (
        S["approved_wait"].format(n=_count(ok), left=_count(left, S["of_them"])) if left else
        S["approved"].format(n=_count(ok)) if ok else "",
        S["changed"].format(n=_count(len(got["changed"]))) if got["changed"] else "",
        S["refused"].format(n=_count(len(got["refused"]))) if got["refused"] else "") if x)
    if got["changed"] and not ok and not got["refused"]:
        raise HTTPException(409, {**out, "said": WORDS["err"]["all_changed"]})
    return out


@router.post("/api/businesses/{bid}/listings/back")
def post_back(bid: str, request: Request, body: dict = Body(default={})):
    by, b, S = rights.member_of(request), rights.business_of(bid, write=True), WORDS["said"]
    got = rights.say(lambda: send_back(b, body.get("ids"), body.get("note"), by))
    at_work = _working(bid)
    rid, usd, why = (None, 0.0, "") if at_work else write_again(b, by)
    said = [S["back"].format(n=_count(len(got["done"]))),
            S["back_working"] if at_work else S["back_run"].format(usd=image_make.usd(usd)) if rid and usd else
            S["back_free"] if rid else S["back_later"].format(why=why)]
    if got["online"]:
        said.append(S["online"].format(n=got["online"]))
    return {"done": got["done"], "run": rid or (at_work or {}).get("id"), "said": " ".join(said)}


@router.put("/api/businesses/{bid}/listings/{cid}")
def put_listing(bid: str, cid: int, request: Request, body: dict = Body(default={})):
    by, b, S = rights.member_of(request), rights.business_of(bid, write=True), WORDS["said"]
    r, done = rights.say(lambda: edit(b, cid, body, by))
    card = cards(b, [r])[0]
    if not done:
        raise HTTPException(409, {"row": card, "said": WORDS["err"]["changed"]})
    return {"row": card, "said": S["saved_no"].format(why=r["problems"][0]) if r["state"] == "refused" and r["problems"] else
            S["saved_look"] if r["waits"] == "look" else S["saved"]}


@router.get("/api/businesses/{bid}/listings/make")
def get_make(bid: str, n: str = "", kinds: str = "", model: str = "", venue: str = ""):
    b = rights.business_of(bid)
    return rights.say(lambda: make_view(b, n, kinds, model, venue))


@router.post("/api/businesses/{bid}/listings/make")
def post_make(bid: str, request: Request, body: dict = Body(default={})):
    by, b = rights.member_of(request), rights.business_of(bid, write=True)
    try:
        rid = rights.say(lambda: make(b, body, by))
    except Moved as e:
        raise HTTPException(409, {**e.view, "said": e.words}) from None
    return {"run": rid, "said": WORDS["said"]["make"]}


@router.post("/api/businesses/{bid}/listings/shop")
def post_shop(bid: str, request: Request, body: dict = Body(default={})):
    """The member changes an answer they gave in the task: does this shop sell only where the permission counts?"""
    by, b = rights.member_of(request), rights.business_of(bid, write=True)
    return {"said": rights.say(lambda: say_shop(b, body.get("venue"), body.get("territory"), body.get("only"), by))}



def _which(b: dict, body: dict) -> list[dict]:
    """The contents a command names: by ids, or by key (with its marketplace or its piece)."""
    E = WORDS["err"]
    ids = [int(x) for x in (body.get("ids") if isinstance(body.get("ids"), list) else []) if str(x).isdigit()]
    if ids:
        got = _rows(b["id"], ids[:SET_MAX])
    else:
        key = _line(body.get("key"))
        if not key:
            raise Invalid(E["key"])
        got = [_row(r) for r in db.q("SELECT * FROM listing_content WHERE business_id=? AND item_key=? ORDER BY id",
                                     (b["id"], key))]
        if body.get("venue"):
            got = [r for r in got if r["venue"] == venue_key(body["venue"])]
        if body.get("unit"):
            got = [r for r in got if r["unit_ref"] == _line(body["unit"], 200)]
    if not got:
        if not ids and str(body.get("key") or "").strip().isdigit():
            return _which(b, {**body, "ids": [int(str(body["key"]).strip())]})
        raise Refused(E["find"].format(key=_line(body.get("key"), 120) or ", ".join(map(str, ids[:10]))))
    return got


def register_agent_commands() -> None:
    """`hcb listing set | check | show | list`."""
    from .agent_api import Bad, _b, _emit, handler
    handler = rights.robots_words(handler)
    say = rights.robot_say

    @handler("listing_set")
    def listing_set(ctx, body):
        b, E = _b(ctx), WORDS["err"]
        many = isinstance(body.get("rows"), list)
        docs = body["rows"] if many else [body]
        got = say(lambda: save(b, docs, by=rights._robot(ctx), run_id=ctx.get("run_id")))
        at = body["at"] if isinstance(body.get("at"), int) else 0
        errs = [E["row"].format(n=at + n + 1, why="; ".join(why)) if many else w for n, why in got["errors"]
                for w in ([""] if many else why)]
        if not got["ids"] and body.get("part") is not True:
            raise Bad(errs[:50])
        rows_ = _rows(b["id"], got["ids"])
        states: dict[str, int] = {}
        for r in rows_:
            states[r["state"]] = states.get(r["state"], 0) + 1
        _emit(ctx, "tool", "hcb listing set: " + WORDS["event"]["set"].format(
            n=_count(len(rows_)), ok=states.get("ready", 0) + states.get("used", 0)))
        shown = [r for r in rows_ if r["state"] == "refused"] if len(rows_) > 20 else rows_
        return {"saved": len(rows_), "states": states, "listings": [robot_view(r) for r in shown[:50]],
                **({"errors": errs[:50], "failed": len(got["errors"])} if errs else {}),
                **({"note": " ".join(got["notes"])} if got["notes"] else {})}

    @handler("listing_check")
    def listing_check(ctx, body):
        b = _b(ctx)
        ids = [r["id"] for r in say(lambda: _which(b, body))]
        _looked_now(b, ids)
        recheck(b, ids)
        return {"listings": [robot_view(r) for r in _rows(b["id"], ids)[:LIST_MAX]]}

    @handler("listing_show")
    def listing_show(ctx, body):
        b = _b(ctx)
        return {"listings": [robot_view(r, whole=True) for r in say(lambda: _which(b, body))[:100]]}

    @handler("listing_list")
    def listing_list(ctx, body):
        b = _b(ctx)
        n, before, skip = (int(v) if str(v or "").isdigit() else 0 for v in (body.get("n"), body.get("before"),
                                                                             body.get("skip")))
        n = min(n or 200, LIST_MAX)
        venue = say(lambda: venue_key(body["venue"])) if body.get("venue") else ""
        if body.get("missing"):
            venue = venue or venue_of(b)
            if not venue:
                raise Bad(WORDS["err"]["venue"].format(known=", ".join(VENUES)))
            left = wanted(b, venue)
            return {"venue": venue, "missing": [{k: v for k, v in x.items() if v not in ("", None)} for x in left[skip:skip + n]],
                    "total": len(left)}
        rows_, total, more = listed(b, state=say(lambda: _state(str(body.get("state") or ""))), venue=venue,
                                    q=str(body.get("q") or ""), before=before, n=n)
        return {"listings": [robot_view(r) for r in rows_], "total": total, **({"before": more} if more else {})}
