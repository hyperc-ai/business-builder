from __future__ import annotations

import csv
import hashlib
import json
import os
import pathlib
import re
import struct
import threading
import time
import uuid
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, config, db, events, hub_store

router = APIRouter()

TERMS_VERSION = "hcb-publisher-2026-11"
TERMS_PREVIOUS = "hcb-publisher-2026-10"
INTENT_TTL_S = 86400
PACK_WAIT_S = 540
PRICE_MIN, PRICE_MAX = 1, 1_000_000
NOTES_MAX = 2_000
NOTES_MIN = 20
NOTES_ACCESS = ("public", "unlisted")
NOTES_RULE = 1
SUPPORTS = {"X-HCB-Supports": "version_notes"}
FORK_ROYALTY_PCT = 5
SHORT_MAX, LONG_MAX = 200, 20_000
IMAGE_MAX = 2 * 1024 * 1024
IMAGE_PX_MAX = 4096
IMAGE_KEEP = 3
IMAGE_DIR = config.HOME / "publish-images"
REVIEW_LATE_S = 7 * 86400
PASS_S = 1800
STUCK_PASS_S = 300
HEALTH_TTL_S = hub_store.HEALTH_TTL_S
OUTCOMES_PAGE = 500
OUTCOMES_PAGES_MAX = 4_000
STORE_FEE_PCT = 30
APP_KEYS = ("price", "price_cents", "default_model", "listing", "card_id", "pack_id", "terms_version", "notes",
            "image", "drop_pack")
_SHA = re.compile(r"[0-9a-f]{64}")
_CARD = re.compile(r"community-[a-z0-9][a-z0-9-]{0,118}")
ACCESS = ("public", "unlisted", "private")
MAX_CATEGORIES = 3
_CAT = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
CATS_TTL_S = 600
_PRICE = re.compile(r"\$?\s*(\d{1,3}(?:,\d{3})+|\d{1,7})(?:\.(\d{1,2}))?")
MODES = ("dynamic", "manual")
PRICE_MIN_V2 = 10
GROUPS_MAX = 20
PRICING_TTL_S = 600
GP_SYNC_S = 60
_GID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
_CNF = re.compile(r"cnf_[A-Za-z0-9]{4,40}")

WORDS = {
    "title": "Save or publish this market",
    "intro": "Other HyperC members can claim (or buy) this market and run it. A robot packages the kit — the generic "
             "description, the scheme, skills, collectors and data dictionary, never your credentials. A private "
             "draft is saved without review or approval. Asking to publish publicly or with link access starts "
             "publication review; the card or new version becomes available after approval. You choose the price, the card's text, its image, whether a data "
             "pack goes with it and the default robot model.",
    "open": "Save or publish this market…",
    "open_tip": "Open the publish dialog: price, the store card's text, image, data pack, robot model",
    "never": "Not published yet.",
    "st_submitted": "Submitted to HyperC — in review",
    "st_changes_requested": "HyperC asks for changes",
    "st_approved": "Published",
    "st_saved": "Saved as a private draft",
    "st_approved_unlisted": "Published with link access",
    "st_rejected": "HyperC did not publish it",
    "st_other": "Submitted to HyperC ({status})",
    "as_card": "as “{card}” v{version}",
    "as_deleted": " — you deleted the card since",
    "as_update": "an update of “{card}”",
    "as_new": "a new market",
    "review_note": "HyperC's note: {note}",
    "robot": "The publish robot is packaging the market",
    "intent": "Your publish request waits for the publish robot",
    "intent_unsent": "Your publish request was not sent: no publish robot is working on it — open the dialog to "
                     "publish again.",
    "intent_unsure": "Your publish request may have reached HyperC (its hub did not answer in time) — My markets lists "
                     "what it received; publish again from the dialog only if it is not there.",
    "intent_used": "Your last publish request was sent",
    "dialog_title": "Save or publish “{name}”",
    "target_label": "Where it goes",
    "target_update": "v{v} → v{n}: update the card “{name}”",
    "target_new": "Publish as a new market",
    "target_deleted": "The card {name} was deleted — this publishes a new market.",
    "price_label": "Price (USD)",
    "price_hint": "0 = free; otherwise $0.01–$10,000, whole cents. Buyers pay once and get every later version.",
    "price_update_hint": "The card's price now; a new price applies once the update is sent (buyers keep what they "
                         "bought).",
    "sales_closed": "You can set a price now; sales open once HyperC opens them.",
    "terms_label": "I accept HyperC's publisher terms ({version}): HyperC keeps {pct} % of each sale (its card fees "
                   "included), you get {seller} %; payouts are not live yet — what you are owed is recorded from the "
                   "first sale.",
    "listing_label": "The store card's text — your market summary",
    "listing_hint": "Written on the Market tab; buyers read it before they claim or buy.",
    "listing_link": "Edit it on the Market tab",
    "listing_replace": "Replace the card's text with this market summary — the card now reads: “{short}”",
    "listing_replace_hint": "Unticked, the card keeps the text you gave it on My markets; this summary goes to "
                            "HyperC's reviewers only.",
    "draft": "The market summary is still a draft — write it on the Market tab first (the store card shows it).",
    "image_label": "Image (optional)",
    "image_hint": "PNG, JPEG or WebP, at most 2 MB and 4096 px a side — shown on the store card.",
    "image_current": "The card keeps its current image unless you choose a new one.",
    "image_store": "An image needs HyperC's Market Store.",
    "pack_label": "Include a data pack",
    "pack_hint": "Your history tables, sanitized, so buyers start with data: {estimate}. {removed}",
    "pack_keep": "Keep the data pack of v{v} (no new one)",
    "pack_keep_hint": "Unticked, the new version has no data pack.",
    "pack_none": "This business has no history tables yet — no data pack.",
    "model_label": "Default robot model for buyers",
    "model_hint": "Pre-selected: the robot model this business runs on ({label}). A buyer's claim starts on it when "
                  "HyperC offers it to them.",
    "model_plan": "{label} needs a paid HyperC plan — buyers without one start on their Settings default instead.",
    "notes_label": "What this version changes — required for public and unlisted markets (buyers see it with the "
                   "update)",
    "notes_label_new": "About this first version — required for public and unlisted markets (buyers see it with v1)",
    "notes_placeholder": "e.g. a second data source, the collector handles rate limits, labels revised",
    "notes_hint": "At least {min} characters: what it does or changes, for buyers choosing a version. Checked for "
                  "secrets. A private market may leave it empty.",
    "notes_required": "Describe this version: at least {min} characters about what it does or changes (now {n}).",
    "notes_count": "{n} / {min}",
    "steer_label": "Anything the robot should emphasise or leave out of the kit",
    "access_label": "Who can see it",
    "access_public": "Public — listed after publication review",
    "access_unlisted": "Link access — anyone with the link after publication review",
    "access_private": "Private draft — saved without review or approval",
    "access_hint": "Change it later, and share it with people and groups, on its page in the HyperC Market Store "
                   "(Manage sharing ↗).",
    "cats_label": f"Categories (up to {MAX_CATEGORIES})",
    "cats_hint": "Where the store lists it. None chosen: the categories of the market it was claimed from.",
    "bad_access": "Choose who can see it: public, unlisted or private.",
    "bad_cats": f"Choose at most {MAX_CATEGORIES} of the store's categories.",
    "permalink": "Its page in the HyperC Market Store ↗",
    "permalink_tip": "Open the market's page in the HyperC Market Store (a new tab)",
    "manage": "Manage sharing ↗",
    "manage_tip": "Who can see it, people and groups to share it with, its link — on its page in the HyperC Market "
                  "Store (a new tab)",
    "access_line": {"public": "Public — listed in the store", "unlisted": "Unlisted — anyone with the link",
                    "private": "Private — only who you share it with"},
    "groups_label": "Also share it with your groups",
    "groups_hint": "Members of the groups you tick see it whatever its access — HyperC grants it when it is published. "
                   "Sharing never makes a priced market free: they still buy it.",
    "bad_groups": f"Choose groups you are a member of (at most {GROUPS_MAX}).",
    "group_prices_label": "Price in each group",
    "group_prices_hint": "What members of a group you tick pay: the public price, free, or your own price for that "
                         "group (they pay the lower of it and the public price while the market is listed).",
    "group_price_options": {"public": "Public price", "free": "Free in this group", "custom": "Custom price"},
    "group_price_custom": "Price in “{group}” (USD)",
    "groups_hint_prices": "Members of the groups you tick see it whatever its access — HyperC grants it when it is "
                          "published, at the price you choose for each group below.",
    "bad_group_price": "Price in “{group}”: from $0 to {max}, e.g. 0, 5 or 4.50.",
    "bad_group_prices": "Group prices: choose one of the groups you tick.",
    "group_prices_derivative": "It is built on another market: its price in a group is set by that market's "
                               "publisher — no group prices from here.",
    "group_prices_off": "Group prices aren't available from HyperC's hub yet — leave them at the public price.",
    "gp_wait": "Your group prices wait for you on HyperC — until you confirm one, that group's members pay the public "
               "price.",
    "gp_title": "Group prices waiting for you",
    "gp_item": "“{group}”: {price}",
    "gp_item_market": "“{market}” in “{group}”: {price}",
    "gp_free": "free",
    "gp_by": "confirm by",
    "gp_open": "Confirm on HyperC",
    "gp_open_all": "Confirm all {n} on HyperC",
    "gp_tip": "Opens HyperC's confirmation page in a new tab — signed in to HyperC, you confirm the price there.",
    "gp_blocked": "Your browser blocked {n} of these tabs — open each with its own “Confirm on HyperC” link.",
    "notify_gp": "Group prices for “{name}” wait for you on HyperC: confirm them from its Save or publish card "
                 "(Settings tab) or My markets.",
    "robot_gp": " Its group prices wait for the member's confirmation on HyperC (the publish card shows them) — never "
                "open those pages yourself.",
    "mode_label": "Price",
    "mode_dynamic": "Dynamic (recommended) — HyperC's assessment sets it",
    "mode_manual": "Set my own price",
    "mode_hint": "Every buyer pays the price, in credits or dollars, once — and gets every later version.",
    "manual_label": "Your price (USD)",
    "bounds": "From {min} to {max}, paid once.",
    "bad_mode": "Choose the price: dynamic or your own.",
    "bad_price_v2": "Price: from {min} to {max}, e.g. 0.50 or 49.",
    "terms_v2": "I accept HyperC's publisher terms ({version}): every sale of this market — and of every market built "
                "on it — books {seller} % of the price to me as earned credits and {pct} % to HyperC; earned credits "
                "are a record, not paid out.",
    "terms_needed": "Tick the publisher terms to publish it with a price.",
    "price_derivative": "No price of its own: it is built on “{root}”, so it sells at that market's price — {price} "
                        "now, set by {owner}. Every sale is booked to that market's publisher.",
    "price_derivative_free": "free",
    "root_owner": "its publisher",
    "root_hyperc": "HyperC",
    "price_inherited": "“{name}” is built on another market: its price is that market's, set by its publisher.",
    "assessed": "HyperC's assessment: {price}",
    "spark_label": "The price over the last months — now {price}",
    "earned_market": "Earned credits: {credits} — {sales} sales of this market, {family} of markets built on it "
                     "(70 % of each sale, a record: not paid out).",
    "earned_none": "Earned credits: none yet (70 % of each sale is booked to you — a record, not paid out).",
    "earned_total": "Earned credits (70 % of your markets' sales): {credits}. Not paid out.",
    "earned_by_type": "Of which resales of copies you held: {resale}; fork royalties: {fork_royalty}.",
    "family_line": "Family: {size} markets · {holders} holders",
    "submit": "Publish",
    "submit_tip": "Package the market and request publication review for public or link access",
    "submit_private": "Save private draft",
    "submit_private_tip": "Package and save this private card without review or approval",
    "cancel": "Cancel",
    "store_missing": "HyperC's hub does not have the Market Store yet: the market is published free, without a data "
                     "pack or an image.",
    "store_down": "HyperC's hub can't be reached right now, so a price, an image and a data pack can't be chosen — "
                  "try again in a few minutes, or publish the kit free now.",
    "said": "Publishing started — the robot packages the market; the data pack is built and uploaded meanwhile.",
    "said_nopack": "Publishing started — the robot packages the market.",
    "said_private": "Private draft preparation started — the robot packages the market; no publication review or approval is needed.",
    "agent": "Publishing a market, its price, its card and the robot that reconciles buyers' trades are the member's — "
             "ask them (Settings tab of the business, or My markets).",
    "no_key": "Publishing needs a registered account — log in with your P34 key.",
    "archived": "This business is archived — unarchive it to publish its market.",
    "resale": "“{name}” is another member's paid market — a market bought from another member can't be published "
              "again.",
    "busy": "The publish robot is already working on this market — wait for it to finish.",
    "bad_target": "Choose where it goes: the card offered, or a new market.",
    "bad_price": "Price: 0 (free) or $0.01–$10,000 in whole cents, e.g. 49 or 49.50.",
    "terms": "Tick the publisher terms to sell it at a price.",
    "bad_model": "Choose a robot model HyperC offers.",
    "bad_notes": f"What changed: text of at most {NOTES_MAX:,} characters.",
    "bad_image": "The image was not found — choose it again.",
    "no_pack": "There are no history tables to pack — untick “Include a data pack”.",
    "store_needed": "HyperC's hub does not have the Market Store yet — {what} can't go with it.",
    "store_needed_down": "HyperC's hub can't be reached right now — {what} can't go with it; try again in a few "
                         "minutes.",
    "dialog_first": "Open the publish dialog (the business's Settings tab → Publish this market…) — the member chooses "
                    "the price, the card's text and the data pack there.",
    "robot_run": "Only the publish robot publishes: `hcb market publish` works in a run the member started from the "
                 "publish dialog.",
    "robot_intent": "There is no publish request of the member's from the last 24 hours (or it was used) — the member "
                    "opens the publish dialog on the Settings tab first. Do not retry; end with `hcb done`.",
    "robot_model": "The robot model the member chose ({model}) is not offered by HyperC any more — ask the member to "
                   "publish again with another one.",
    "robot_pack_wait": "The data pack is still being prepared ({line}) — run `hcb market publish` again in a few "
                       "minutes; nothing was sent.",
    "robot_pack_failed": "The data pack failed ({line}) — nothing was sent. Tell the member: they can publish again "
                         "without the data pack, or fix the tables first.",
    "robot_hub": "HyperC's hub refused the submission: {words}",
    "robot_hub_down": "HyperC's hub can't be reached — nothing was sent. Run `hcb market publish` again in a few "
                      "minutes.",
    "robot_hub_unsure": "HyperC's hub did not answer in time — the submission may have arrived. Run `hcb market "
                        "publish` again in a few minutes: the app first asks the hub whether it did (it never sends "
                        "it twice).",
    "robot_sending": "This publish request is being sent right now (another `hcb market publish`) — wait for its "
                     "answer; do not run it again.",
    "robot_scheme": ("The business has a scheme (research/scheme.json) and the bundle has none — copy it to "
                     "publish/scheme.json, true for any buyer (no `vault` names): the store shows it and level 2 "
                     "(Sourced) counts it."),
    "bundle_scheme_vault": "{file}: steps[{i}].vault names one of your Vault entries — leave it out of the kit",
    "bundle_app_skill": ("{file} is a copy of the app's own skill (every buyer's app has its own) — leave it out: the "
                         "kit's skills are this market's"),
    "robot_done": "Submitted for review — HyperC reviews the bundle; the member sees it on My markets.",
    "robot_held": "Submitted — {why} The member sees it on My markets.",
    "robot_published": "Published publicly as v{version}; the card is listed in the Market Store.",
    "robot_saved": "Saved as a private draft, v{version}. No publication review or approval was requested.",
    "robot_unlisted": "Published with link access as v{version}; it is not listed publicly in the Market Store.",
    "notify_saved": "“{name}” was saved as a private draft, v{version}. No publication review or approval was requested.",
    "notify_published": "“{name}” is published in the HyperC Market Store as v{version} ({what}).",
    "notify_unlisted": "“{name}” was published with link access as v{version}; it is not listed publicly in the Market Store.",
    "image_failed": "The image could not be attached ({words}) — the member can add it on My markets.",
    "price_failed": "The new price was not applied ({words}) — the member can set it on My markets.",
    "notify": "“{name}” was submitted to HyperC for review ({what}).",
    "img_type": "The image must be a PNG, JPEG or WebP picture.",
    "img_big": "The image is over 2 MB.",
    "img_px": "The image is larger than 4096 px on a side.",
    "mine_title": "Create & Earn",
    "mine_sub": "Manage your private drafts and published markets. Private drafts are saved without review or approval. "
                "Request publication when you want public or link access; HyperC reviews that request first. Your markets: their store "
                "card, price, versions, sales and buyers' results. Changes to "
                "the card (text, price, image, listing) apply at once; publish a new version of the content from the "
                "business's Settings tab.",
    "mine_no_key": "Create & Earn needs a registered account — log in with your P34 key.",
    "mine_no_store": "HyperC's hub does not have the Market Store yet — your submissions and royalty points are below.",
    "mine_down": "HyperC's Market Store can't be reached right now — try again in a few minutes.",
    "mine_none": "No market of yours is in the store yet. Publish one from a business's Settings tab.",
    "as_user": "Published as @{username}",
    "totals": "Sales {count} · gross {gross} · HyperC's {pct} % {fee} · yours {seller} · owed to you {owed}",
    "payouts": "Payouts are not live yet — what you are owed is recorded from the first sale.",
    "sales_closed_mine": "Sales are not open yet: buyers can't pay for a priced market until HyperC opens them.",
    "listed": "Listed",
    "unlisted": "Unlisted — only you and its buyers see it",
    "deleted": "Deleted — no new sales or versions; its buyers keep it",
    "held": "Held by HyperC — write to support@hyperc.com",
    "free": "Free",
    "version_line": "v{v}",
    "versions": "Versions and what changed in each",
    "version_item": "v{v} · approved {day}",
    "version_saved": "v{v} · saved {day}",
    "version_model": "robot model: {label}",
    "version_pack": "data pack {size}",
    "version_pack_gone": "data pack no longer kept",
    "in_review": "In review since {day}",
    "changes": "Changes requested: {note}",
    "sales": "{count} sold · gross {gross} · HyperC's fee {fee} · yours {seller}",
    "sales_none": "No sales yet",
    "rating": "★{avg} ({count} ratings)",
    "rating_none": "No ratings yet",
    "installs": "{n} accounts run it",
    "outcomes": "Buyers' realized results: {trades} trades from {buyers} buyers · realized {realized} vs predicted "
                "{predicted}",
    "outcomes_practice": " ({n} on practice fits)",
    "outcomes_none": "No buyer has shared a trade yet.",
    "outcomes_version": "v{v}: {trades} trades · realized {realized} vs predicted {predicted}",
    "outcomes_version_unknown": "version unknown: {trades} trades · realized {realized} vs predicted {predicted}",
    "reconcile": "Ask the robot to reconcile buyers' trades",
    "reconcile_tip": "The app downloads every shared trade into the business's research/ folder; a robot compares "
                     "them with its own history and P34's predictions and writes research/BUYER_OUTCOMES.md (a paid "
                     "robot run; it never publishes by itself)",
    "reconcile_no_business": "No business of yours published this market on this app — reconcile it where you "
                             "published it.",
    "reconcile_none": "No buyer has shared a trade yet — nothing to reconcile.",
    "reconcile_busy": "The reconcile robot is already working on this market.",
    "reconcile_said": "{rows} buyers' trades downloaded to research/buyer_outcomes.csv — the robot studies them now.",
    "reconcile_title": "Reconcile buyers' trades",
    "use_summary": "Use my current market summary",
    "use_summary_tip": "Fill the card's text with the market summary of {name} (the Market tab)",
    "short_label": "Card line (at most 200 characters)",
    "long_label": "Card text",
    "save_text": "Save the card's text",
    "edit_card": "Edit the card: its text, price and image (they change at once)",
    "save_price": "Save the price",
    "image_upload": "Upload a new image",
    "image_remove": "Remove the image",
    "act_unlist": "Unlist",
    "act_unlist_tip": "Take it out of the store: no new buyers; its buyers keep it",
    "act_relist": "List again",
    "act_relist_tip": "Show it in the store again",
    "act_delete": "Delete",
    "act_delete_tip": "No new sales or versions, ever; its buyers keep it",
    "confirm_unlist": "Unlist “{name}”? New members can't find or buy it; its buyers keep it.",
    "confirm_delete": "Delete “{name}” for good? No new sales, no new versions — this can't be undone. Its buyers keep "
                      "it.",
    "confirm_relist": "List “{name}” again?",
    "saved": "Saved — the store card shows it now.",
    "listing_done": {"unlist": "Unlisted.", "relist": "Listed again.", "delete": "Deleted."},
    "image_saved": "Image saved — the store card shows it now.",
    "image_removed": "Image removed.",
    "reviews": "Reviews",
    "reviews_none": "No reviews yet.",
    "review_by": "by {by}",
    "review_anon": "a buyer",
    "subs_title": "Your drafts and publishing requests",
    "subs_none": "No saved drafts or publishing requests yet.",
    "subs_head": ["Saved or requested", "Market", "Status", "Version", "Details"],
    "roy_title": "Royalty points of free markets",
    "roy_none": "No royalty points yet.",
    "roy_total": "{points} points",
    "roy_head": ["When", "Market", "Event", "Points"],
    "byom_title": "Your own markets (BYOM)",
    "byom_none": "None yet — “+ Build a business” → Bring your own market.",
    "byom_head": ["Market", "Created", "Submission", ""],
    "byom_claim": "New business",
    "byom_claim_tip": "Start another business on this market of yours — a separate business with its own robot",
    "not_submitted": "not submitted",
    "sub_status": {"saved": "saved as a private draft", "submitted": "publication review pending", "approved": "published", "rejected": "publication declined",
                   "changes_requested": "changes requested"},
    "intent_problem": "A publish request was never sent",
    "intent_evidence": "the member asked to publish {when}; no submission followed within 24 hours",
    "intent_fix": "The request expired; the member publishes again from the Settings tab.",
    "intent_fix_report": "The member publishes again from the Settings tab.",
    "pack_problem": "The data pack stopped half-way",
    "pack_evidence": "the data pack has been {status} since {when} with nobody working on it",
    "pack_fix": "The app resumes it now.",
    "pack_fix_report": "The publishing pass resumes it.",
    "packfail_problem": "The data pack failed",
    "packfail_evidence": "{error}",
    "packfail_fix": "The member publishes again without the data pack, or after fixing the tables.",
    "review_problem": "A submission waits for HyperC's review for over a week",
    "review_evidence": "submission {id} was sent {when} and is still {status}",
    "review_fix": "Nothing to do here — HyperC reviews it; the member can write to support@hyperc.com.",
}

TERMS_TEXT = {
    TERMS_PREVIOUS: WORDS["terms_v2"],
    TERMS_VERSION: "I accept HyperC's publisher terms ({version}): each new license of this market — and of every "
                   "market built on it — books {seller} % of its price to me as spendable credits and {pct} % to "
                   "HyperC; when a buyer picks a version from another author's fork, {royalty} % of the price goes to "
                   "that fork's author out of my share. Members may resell the copies they bought, also below my "
                   "price; resales pay the reseller, not me. No cash payout; refunds and disputes reverse credits, and "
                   "credits already spent may become debt (Terms of Use §§5.6–5.7).",
}
TERMS_WORDS = {
    TERMS_VERSION: {
        "terms_label": "I accept HyperC's publisher terms ({version}): HyperC keeps {pct} % of each new license sold "
                       "(its card fees included) and you get {seller} %; copies resold by members pay you nothing. "
                       "Your share arrives as spendable credits; there is no cash payout (Terms of Use §§5.6–5.7).",
        "earned_market": "Earned credits: {credits} — {sales} new licenses of this market, {family} of markets built "
                         "on it ({seller} % of each new license; resales of copies pay you nothing).",
        "earned_none": "Earned credits: none yet ({seller} % of each new license is credited to you).",
        "earned_total": "Earned credits ({seller} % of your markets' new licenses): {credits}.",
    },
}


class Refused(Exception):

    def __init__(self, status: int, words: str):
        super().__init__(words)
        self.status, self.words = status, words


class Invalid(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def _bg_on() -> bool:
    return os.environ.get("HCB_PUBLISHING", "on").strip().lower() != "off"



_health = hub_store._health
HEALTH_DOWN_TTL_S = hub_store.HEALTH_DOWN_TTL_S
HEALTH_GOOD_KEEP_S = hub_store.HEALTH_GOOD_KEEP_S


def health(force: bool = False) -> dict:
    """The hub's /health (store, store_sales, payments…) when it has the store, cached HEALTH_TTL_S; {} on an older hub."""
    return hub_store.health_state(force)["data"]


def store_on() -> bool:
    return bool(health().get("store"))


def store_unknown() -> bool:
    """HyperC's hub can't be reached and no recent answer says whether it has the store."""
    h = health()
    return bool(h.get("down")) and not h.get("store")


_cats: dict[str, Any] = {"at": 0.0, "value": None}


def categories(force: bool = False) -> list[dict] | None:
    now = time.time()
    ttl = CATS_TTL_S if _cats["value"] is not None else 60
    if not force and now - _cats["at"] < ttl:
        return _cats["value"]
    value = None
    if hub_store.key():
        try:
            data = hub_store.json_of(hub_store.call("GET", "/v1/lib/categories", timeout=10))
            rows = data.get("categories") if isinstance(data.get("categories"), list) else []
            value = [{"value": c["slug"], "label": str(c.get("name") or c["slug"])[:80]} for c in rows
                     if isinstance(c, dict) and isinstance(c.get("slug"), str) and _CAT.fullmatch(c["slug"])]
        except (hub_store.HubDown, hub_store.HubError):
            value = None
    _cats.update(at=now, value=value)
    return value


_groups: dict[str, Any] = {"at": 0.0, "value": None}
_pricing: dict[str, Any] = {"at": 0.0, "value": None, "missing": False}


def groups(force: bool = False) -> list[dict] | None:
    now = time.time()
    ttl = CATS_TTL_S if _groups["value"] is not None else 60
    if not force and now - _groups["at"] < ttl:
        return _groups["value"]
    value = None
    if hub_store.key() and hub_store.has("submission_groups"):
        try:
            data = hub_store.json_of(hub_store.call("GET", "/v1/lib/groups", timeout=10))
            rows = data.get("groups") if isinstance(data.get("groups"), list) else []
            value = [{"value": g["id"], "label": " ".join(str(g.get("name") or g["id"]).split())[:80]} for g in rows
                     if isinstance(g, dict) and isinstance(g.get("id"), str) and re.fullmatch(r"grp_[A-Za-z0-9]{1,40}",
                                                                                              g["id"])][:200]
        except (hub_store.HubDown, hub_store.HubError):
            value = None
    _groups.update(at=now, value=value)
    return value


GROUP_PRICE_MODES = ("public", "free", "custom")


def group_prices_field(pr: dict | None) -> dict | None:
    if pr is None or not hub_store.has("group_prices"):
        return None
    return {"label": WORDS["group_prices_label"], "hint": WORDS["group_prices_hint"], "value": "public",
            "options": [{"value": k, "label": WORDS["group_price_options"][k]} for k in GROUP_PRICE_MODES],
            "custom": WORDS["group_price_custom"], "bounds": f"From $0 to {_usd(pr['max_cents'])}.",
            "max_cents": pr["max_cents"], "derivative": WORDS["group_prices_derivative"]}


def parse_group_cents(v: Any, max_cents: int) -> int | None:
    if isinstance(v, bool) or v is None:
        return None
    m = _PRICE.fullmatch(str(v).strip())
    if not m:
        return None
    cents = int(m.group(1).replace(",", "")) * 100 + (int(m.group(2).ljust(2, "0")) if m.group(2) else 0)
    return cents if 0 <= cents <= max_cents else None


def parse_group_prices(raw: Any, picked: list[str], grp: list[dict] | None, pr: dict | None, choice: dict | None,
                       errs: list[str]) -> dict[str, int]:
    if raw in (None, {}, []):
        return {}
    if not isinstance(raw, dict) or len(raw) > GROUPS_MAX:
        errs.append(WORDS["bad_group_prices"])
        return {}
    wanted = {g: v for g, v in raw.items() if (v.get("mode") if isinstance(v, dict) else v) not in (None, "", "public")}
    if not wanted:
        return {}
    if pr is None or not hub_store.has("group_prices"):
        errs.append(WORDS["group_prices_off"])
        return {}
    if choice is not None and choice.get("kind") == "derivative":
        errs.append(WORDS["group_prices_derivative"])
        return {}
    names = {g["value"]: g["label"] for g in grp or []}
    out: dict[str, int] = {}
    for gid, v in wanted.items():
        mode = v.get("mode") if isinstance(v, dict) else v
        if gid not in picked or mode not in GROUP_PRICE_MODES:
            errs.append(WORDS["bad_group_prices"])
            continue
        if mode == "free":
            out[gid] = 0
            continue
        cents = parse_group_cents(v.get("price") if isinstance(v, dict) else None, pr["max_cents"])
        if cents is None:
            errs.append(WORDS["bad_group_price"].format(group=names.get(gid, gid), max=_usd(pr["max_cents"])))
        else:
            out[gid] = cents
    return out


_RULES = {"min_cents": PRICE_MIN_V2, "max_cents": PRICE_MAX, "live": False, "fee_pct": float(STORE_FEE_PCT),
          "words": {}}


def pricing(force: bool = False) -> dict | None:
    if not hub_store.key() or not hub_store.has("pricing"):
        return None
    now = time.time()
    if not force and now - _pricing["at"] < (PRICING_TTL_S if _pricing["value"] is not None else 60):
        return None if _pricing.get("missing") else (_pricing["value"] or dict(_RULES))
    value = None
    try:
        d = hub_store.json_of(hub_store.call("GET", "/v1/store/pricing", timeout=10))
        b = d.get("bounds") if isinstance(d.get("bounds"), dict) else {}
        lo, hi = _int(b.get("min_cents")), _int(b.get("max_cents"))
        lo = lo if lo and lo > 0 else PRICE_MIN_V2
        hi = hi if hi and hi >= lo else PRICE_MAX
        w = d.get("words") if isinstance(d.get("words"), dict) else {}
        fee = d.get("fee_pct") if isinstance(d.get("fee_pct"), (int, float)) and not isinstance(d.get("fee_pct"), bool) \
            and 0 <= d["fee_pct"] <= 100 else STORE_FEE_PCT
        roy = _pct_of(d.get("fork_royalty_pct"))
        value = {"min_cents": lo, "max_cents": hi, "live": d.get("live") is True, "fee_pct": float(fee),
                 "words": {k: " ".join(v.split())[:400] for k, v in w.items() if isinstance(k, str) and
                           isinstance(v, str) and v.strip()},
                 **({"fork_royalty_pct": roy} if roy is not None else {})}
    except hub_store.HubDown as e:
        if e.missing:
            _pricing.update(at=now, value=None, missing=True)
            return None
        value = None
    except hub_store.HubError:
        value = None
    _pricing.update(at=now, value=value, missing=False)
    return value or dict(_RULES)


def parse_price_v2(v: Any, pr: dict) -> int | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        cents = v * 100
    elif isinstance(v, float):
        cents = round(v * 100)
        if abs(v * 100 - cents) > 1e-6:
            return None
    else:
        m = _PRICE.fullmatch(str(v).strip())
        if not m:
            return None
        cents = int(m.group(1).replace(",", "")) * 100 + (int(m.group(2).ljust(2, "0")) if m.group(2) else 0)
    return cents if pr["min_cents"] <= cents <= pr["max_cents"] else None



_TERMS_LABEL = re.compile(r"hcb-publisher-\d{4}-\d{2}")


def _pct_of(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 100 else None


def notes_min() -> int:
    v = _int(hub_store.feature("version_notes_min"))
    return NOTES_MIN if v is None else max(1, min(NOTES_MAX, v))


def notes_problem(notes: str, access: str | None) -> str | None:
    lo, n = notes_min(), len(" ".join(notes.split()))
    return WORDS["notes_required"].format(min=lo, n=n) if (access or "public") in NOTES_ACCESS and n < lo else None


def terms_version() -> str:
    v = hub_store.feature("publisher_terms")
    v = v.strip() if isinstance(v, str) else ""
    if v in TERMS_TEXT:
        return v
    return TERMS_VERSION if _TERMS_LABEL.fullmatch(v) and v > TERMS_VERSION else TERMS_PREVIOUS


def words() -> dict:
    """WORDS with the words of the publisher terms shown (TERMS_WORDS[terms_version()]) over them."""
    over = TERMS_WORDS.get(terms_version())
    return {**WORDS, **over} if over else WORDS


def royalty_pct(pr: dict | None = None) -> float:
    """The fork royalty the terms state: the hub's price rules' `fork_royalty_pct`, else its `/health.features.fork_royalty_pct`, else FORK_ROYALTY_PCT."""
    for v in ((pr or {}).get("fork_royalty_pct"), hub_store.feature("fork_royalty_pct")):
        if _pct_of(v) is not None:
            return float(v)
    return float(FORK_ROYALTY_PCT)


def terms_label(pr: dict | None = None, *, pct: Any = None) -> str:
    v = terms_version()
    if pr is not None:
        fee = float(pr["fee_pct"])
        return TERMS_TEXT[v].format(version=v, pct=f"{fee:g}", seller=f"{100 - fee:g}", royalty=f"{royalty_pct(pr):g}")
    if v == TERMS_PREVIOUS:
        p = int(pct if pct is not None else STORE_FEE_PCT)
        return WORDS["terms_label"].format(version=v, pct=p, seller=100 - p)
    fee = _pct_of(hub_store.feature("grant_fee_pct"))
    fee = fee if fee is not None else float(pct if pct is not None else STORE_FEE_PCT)
    return words()["terms_label"].format(version=v, pct=f"{fee:g}", seller=f"{100 - fee:g}")


def _seller_pct(pr: dict | None) -> str:
    fee = float(pr["fee_pct"]) if pr is not None else _pct_of(hub_store.feature("grant_fee_pct"))
    return f"{100 - (STORE_FEE_PCT if fee is None else fee):g}"


def _family(m: dict | None) -> tuple[str | None, bool]:
    """(root id, derivative?) of a catalogue entry as the hub says it (the price block's `root_market_id`/`inherited`, the card's `family`)."""
    m = m or {}
    price = m.get("price") if isinstance(m.get("price"), dict) else {}
    fam = m.get("family") if isinstance(m.get("family"), dict) else {}
    root = price.get("root_market_id") if isinstance(price.get("root_market_id"), str) else None
    root = root or (fam.get("root_id") if isinstance(fam.get("root_id"), str) else None) or \
        ((fam.get("root") or {}).get("id") if isinstance(fam.get("root"), dict) else None)
    mid = m.get("id")
    derivative = price.get("inherited") is True or fam.get("is_root") is False or bool(root and mid and root != mid)
    return (root or mid), derivative


def _derivative_line(root: str | None) -> str:
    from . import appstore
    r = _entry(root) if root else None
    name = (r or {}).get("name") or root or "?"
    price = appstore.price_of(r) if r else None
    owner = WORDS["root_hyperc"] if r and appstore.is_registry(r) else \
        (f"@{str(r['publisher']['username'])}" if r and isinstance(r.get("publisher"), dict) and isinstance(
            r["publisher"].get("username"), str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", r["publisher"]["username"])
         else WORDS["root_owner"])
    return WORDS["price_derivative"].format(root=name, price=_usd(price["cents"]) if price
                                            else WORDS["price_derivative_free"], owner=owner)


def price_choice(b: dict, card: dict | None) -> dict:
    from . import appstore
    if card is not None:
        m = _entry(card["value"])
        root, derivative = _family(m)
        if not derivative:
            price = (m or {}).get("price") if isinstance((m or {}).get("price"), dict) else {}
            cents = card.get("price_cents") or 0
            mode = price.get("mode") if price.get("mode") in MODES and price.get("source") != "legacy" else \
                ("manual" if cents else "dynamic")
            return {"kind": "root", "root": card["value"], "mode": mode,
                    "price": _price_text(cents) if mode == "manual" and cents else "", "line": None}
        return {"kind": "derivative", "root": root, "mode": None, "price": "", "line": _derivative_line(root)}
    origin = (b.get("meta") or {}).get("origin")
    mid = origin["market_id"] if isinstance(origin, dict) and isinstance(origin.get("market_id"), str) \
        else b.get("market_id")
    m = _entry(mid)
    if not mid or str(mid).startswith("byom-") or (m is not None and appstore._is_byom(m)):
        return {"kind": "root", "root": None, "mode": "dynamic", "price": "", "line": None}
    root, _ = _family(m) if m else (mid, True)
    return {"kind": "derivative", "root": root or mid, "mode": None, "price": "", "line": _derivative_line(root or mid)}


def hub_page(card: str | None, permalink: Any = None) -> str | None:
    if isinstance(permalink, str) and re.fullmatch(r"https://[A-Za-z0-9.-]+(?::\d+)?/[^\s\"<>\\]{1,300}", permalink) \
            and (not config.HUB_PUBLIC_URL or permalink.startswith(config.HUB_PUBLIC_URL + "/")):
        return permalink
    return f"{config.HUB_PUBLIC_URL}/m/{card}" if config.HUB_PUBLIC_URL and card and _CARD.fullmatch(card) else None


def _links(card: str | None, permalink: Any = None) -> dict:
    url = hub_page(card, permalink)
    return {"permalink": {"label": WORDS["permalink"], "tip": WORDS["permalink_tip"], "url": url} if url else None,
            "manage": {"label": WORDS["manage"], "tip": WORDS["manage_tip"], "url": config.hub_signin(url)}
            if url else None}


def _usd(cents: Any) -> str:
    c = int(cents or 0)
    return f"${c / 100:,.2f}" if c % 100 else f"${c // 100:,}"


def _money(v: Any) -> str:
    try:
        x = float(v or 0)
    except (TypeError, ValueError):
        x = 0.0
    return f"{'-' if x < 0 else ''}${abs(x):,.2f}"


def parse_price(v: Any) -> int | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        cents = v * 100
    elif isinstance(v, float):
        cents = round(v * 100)
        if abs(v * 100 - cents) > 1e-6:
            return None
    else:
        m = _PRICE.fullmatch(str(v).strip() or "0")
        if not m:
            return None
        cents = int(m.group(1).replace(",", "")) * 100 + (int(m.group(2).ljust(2, "0")) if m.group(2) else 0)
    if cents == 0 or PRICE_MIN <= cents <= PRICE_MAX:
        return cents
    return None


def _price_text(cents: Any) -> str:
    c = int(cents or 0)
    return "0" if not c else (f"{c // 100}" if c % 100 == 0 else f"{c / 100:.2f}")


def _member_only(request: Request | None) -> str:
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, WORDS["agent"])
    return c["label"]


def _entry(mid: str | None) -> dict | None:
    if not mid:
        return None
    from . import markets
    try:
        return markets.get(mid)
    except Exception:
        return None


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _card_ids(b: dict) -> list[str]:
    meta = b.get("meta") or {}
    cards = meta.get("published_cards") if isinstance(meta.get("published_cards"), dict) else {}
    out = [c for c, _ in sorted(((c, v) for c, v in cards.items() if isinstance(c, str) and _CARD.fullmatch(c)),
                                key=lambda cv: -float((cv[1] or {}).get("at") or 0) if isinstance(cv[1], dict) else 0)]
    pub = meta.get("publication") if isinstance(meta.get("publication"), dict) else {}
    c = pub.get("card_id")
    if isinstance(c, str) and _CARD.fullmatch(c) and c not in out:
        out.insert(0, c)
    return out


def _card_view(card: str, m: dict | None) -> dict:
    from . import appstore
    m = m or {}
    price = appstore.price_of(m)
    return {"id": card, "name": m.get("name") or card, "version": _int(m.get("version")) or 1,
            "deleted": m.get("listing") == "deleted", "price_cents": price["cents"] if price else 0,
            "pack": m.get("pack") if isinstance(m.get("pack"), dict) else None, "known": bool(m),
            "short": str(m.get("short") or ""), "long": str(m.get("long") or ""),
            "access": m.get("access") if m.get("access") in ACCESS else None,
            "categories": [c for c in (m.get("categories") or []) if isinstance(c, str) and _CAT.fullmatch(c)]
            [:MAX_CATEGORIES] if isinstance(m.get("categories"), list) else []}


def own_cards(b: dict) -> list[dict]:
    """The cards this business may update when it publishes again (_card_ids; a deleted card included, marked) — [{id, name, version, deleted, price_cents, pack, known, short, long}], newest first."""
    from . import appstore
    out = [_card_view(c, _entry(c)) for c in _card_ids(b)]
    if not out:
        own = _entry(b.get("market_id"))
        if own and appstore.is_community(own) and ((own.get("viewer") or {}).get("owner")):
            out.append(_card_view(own["id"], own))
    return out


def own_card(b: dict) -> dict | None:
    """The card this business updates by default when it publishes again (own_cards' first; None: a new market)."""
    cards = own_cards(b)
    live = [c for c in cards if not c["deleted"]]
    return (live or cards or [None])[0]


def remember_card(bid: str, card: str, **info: Any) -> None:
    """Keep `card` among the cards business `bid` published (meta.published_cards)."""
    if not isinstance(card, str) or not _CARD.fullmatch(card):
        return
    with db._write_lock:
        b = db.business(bid)
        if not b:
            return
        cards = dict((b.get("meta") or {}).get("published_cards") or {})
        cards[card] = {**(cards.get(card) or {}), "at": time.time(), **{k: v for k, v in info.items() if v is not None}}
        db.merge_meta(bid, published_cards=cards)


def resale_refusal(b: dict) -> str | None:
    from . import appstore
    if hub_store.has("lineage"):
        return None
    m = _entry(b.get("market_id"))
    if not m or not appstore.is_community(m) or (m.get("viewer") or {}).get("owner"):
        return None
    if appstore.price_of(m):
        return WORDS["resale"].format(name=m.get("name") or m["id"])
    return None


def active_publish(bid: str) -> dict | None:
    from . import orchestrator
    return next((r for r in orchestrator.active_runs(bid, ("publish",))), None)


def fresh_intent(b: dict, now: float | None = None) -> dict | None:
    """The member's publish request when it is still good (≤ INTENT_TTL_S, not used, not expired)."""
    it = (b.get("meta") or {}).get("publish_intent")
    now = now or time.time()
    if not isinstance(it, dict) or it.get("used_at") or it.get("expired_at"):
        return None
    if now - float(it.get("at") or 0) > INTENT_TTL_S:
        return None
    return it



def image_kind(raw: bytes) -> tuple[str, int, int] | None:
    """(extension, width, height) of a PNG, JPEG or WebP picture by its bytes — None for anything else."""
    try:
        if raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR":
            w, h = struct.unpack(">II", raw[16:24])
            return "png", w, h
        if raw[:3] == b"\xff\xd8\xff":
            i = 2
            while i + 9 < len(raw):
                if raw[i] != 0xFF:
                    i += 1
                    continue
                marker = raw[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                seg = struct.unpack(">H", raw[i + 2:i + 4])[0]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", raw[i + 5:i + 9])
                    return "jpg", w, h
                i += 2 + seg
            return None
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            chunk = raw[12:16]
            if chunk == b"VP8 ":
                w, h = struct.unpack("<HH", raw[26:30])
                return "webp", w & 0x3FFF, h & 0x3FFF
            if chunk == b"VP8L":
                bits = int.from_bytes(raw[21:25], "little")
                return "webp", (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if chunk == b"VP8X":
                w = int.from_bytes(raw[24:27], "little") + 1
                h = int.from_bytes(raw[27:30], "little") + 1
                return "webp", w, h
    except (struct.error, IndexError):
        return None
    return None


IMAGE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


def check_image(raw: bytes) -> tuple[str, str]:
    """(extension, content type) of an acceptable image — raises Invalid with the words."""
    if len(raw) > IMAGE_MAX:
        raise Invalid([WORDS["img_big"]])
    k = image_kind(raw)
    if not k or k[1] <= 0 or k[2] <= 0:
        raise Invalid([WORDS["img_type"]])
    if k[1] > IMAGE_PX_MAX or k[2] > IMAGE_PX_MAX:
        raise Invalid([WORDS["img_px"]])
    return k[0], IMAGE_TYPES[k[0]]


def save_image(b: dict, raw: bytes) -> dict:
    """Keep the dialog's image for the publish (HOME/publish-images/<bid>/<sha>.<ext>, the newest IMAGE_KEEP)."""
    ext, ctype = check_image(raw)
    sha = hashlib.sha256(raw).hexdigest()
    d = IMAGE_DIR / b["id"]
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{sha}.{ext}"
    if not p.exists():
        tmp = p.with_suffix(".part")
        tmp.write_bytes(raw)
        os.replace(tmp, p)
    os.utime(p)
    for old in sorted(d.glob("*.*"), key=lambda x: x.stat().st_mtime, reverse=True)[IMAGE_KEEP:]:
        old.unlink(missing_ok=True)
    return {"sha": sha, "bytes": len(raw), "type": ctype}


def image_file(bid: str, sha: str | None) -> pathlib.Path | None:
    if not sha or not _SHA.fullmatch(str(sha)):
        return None
    for ext in IMAGE_TYPES:
        p = IMAGE_DIR / bid / f"{sha}.{ext}"
        if p.is_file():
            return p
    return None



def _gp_asked(raw: Any) -> list[dict] | None:
    if not isinstance(raw, list):
        return None
    out = []
    for x in raw[:GROUPS_MAX]:
        if not isinstance(x, dict) or not isinstance(x.get("group_id"), str) or not _GID.fullmatch(x["group_id"]):
            continue
        cents = x.get("cents")
        if not isinstance(cents, int) or isinstance(cents, bool) or cents < 0:
            continue
        st = x.get("status")
        url = x.get("confirm_url")
        out.append({"group_id": x["group_id"], "cents": cents,
                    "id": x["id"] if isinstance(x.get("id"), str) and _CNF.fullmatch(x["id"]) else None,
                    "confirm_url": url if isinstance(url, str) and len(url) <= 600 else None,
                    "expires_at": _ts_of(x.get("expires_at")),
                    "status": st if isinstance(st, str) and re.fullmatch(r"[a-z_]{1,20}", st) else "open"})
    return out


def _gp_open(asked: Any, now: float | None = None) -> list[dict]:
    """The group prices still waiting for the member: open and not expired."""
    now = time.time() if now is None else now
    return [x for x in asked if isinstance(x, dict) and x.get("status") == "open"
            and not (isinstance(x.get("expires_at"), (int, float)) and x["expires_at"] <= now)] \
        if isinstance(asked, list) else []


def _gp_waiting(asked: Any, now: float | None = None) -> list[dict]:
    from . import group_vault
    out = []
    for x in _gp_open(asked, now):
        url = group_vault.confirm_link(x.get("confirm_url"))
        if url:
            out.append({**x, "url": url})
    return out


def _gp_names() -> dict[str, str]:
    """The member's groups by id (groups(): cached) — {} when the hub does not say them."""
    return {g["value"]: g["label"] for g in groups() or [] if isinstance(g, dict) and isinstance(g.get("value"), str)}


def _gp_view(items: list[tuple[str | None, dict]], title: str | None = None) -> dict | None:
    """The group prices waiting for the member ((market name or None, _gp_waiting item)) as the publish card and My markets draw them (mymarkets.js gpWaiting) — None when none waits."""
    if not items:
        return None
    names = _gp_names()
    rows = []
    for market, x in items:
        g = names.get(x["group_id"]) or x["group_id"]
        price = WORDS["gp_free"] if not x["cents"] else _usd(x["cents"])
        rows.append({"id": x["id"], "group_id": x["group_id"], "url": x["url"], "expires_at": x.get("expires_at"),
                     "line": WORDS["gp_item_market"].format(market=market, group=g, price=price) if market else
                     WORDS["gp_item"].format(group=g, price=price)})
    return {"title": title, "line": WORDS["gp_wait"], "items": rows, "by": WORDS["gp_by"], "open": WORDS["gp_open"],
            "open_all": WORDS["gp_open_all"].format(n=len(rows)) if len(rows) > 1 else WORDS["gp_open"],
            "tip": WORDS["gp_tip"], "blocked": WORDS["gp_blocked"]}


_gp_sync: dict[str, float] = {"at": 0.0}


def _gp_refresh(b: dict) -> dict:
    pub = (b.get("meta") or {}).get("publication")
    if not isinstance(pub, dict) or not _gp_open(pub.get("group_price_confirmations")) or not hub_store.key():
        return b
    now = time.time()
    if now - _gp_sync["at"] < GP_SYNC_S:
        return b
    _gp_sync["at"] = now
    rows = _submissions(timeout=8)
    if rows is not None and sync_submissions(rows):
        return db.business(b["id"]) or b
    return b


def _publication_view(b: dict) -> dict | None:
    pub = (b.get("meta") or {}).get("publication")
    if not isinstance(pub, dict) or not pub.get("id"):
        return None
    st = str(pub.get("status") or "submitted")
    line = WORDS.get(f"st_{st}") or WORDS["st_other"].format(status=st)
    card = pub.get("card_id") if isinstance(pub.get("card_id"), str) else None
    m = _entry(card) if card else None
    if st == "saved" or (st == "approved" and (pub.get("access") or (m or {}).get("access")) == "private"):
        st, line = "saved", WORDS["st_saved"]
    elif st == "approved" and (pub.get("access") or (m or {}).get("access")) == "unlisted":
        line = WORDS["st_approved_unlisted"]
    name = (m or {}).get("name") or card
    if st in ("approved", "saved") and card:
        line += " " + WORDS["as_card"].format(card=name, version=pub.get("version") or (m or {}).get("version") or 1)
        if (m or {}).get("listing") == "deleted":
            line += WORDS["as_deleted"]
    elif pub.get("kind") == "update" and card:
        line += f" ({WORDS['as_update'].format(card=name)})"
    elif st in ("submitted", "changes_requested"):
        line += f" ({WORDS['as_new']})"
    return {"line": line, "at": pub.get("at"), "status": st, "id": pub.get("id"), "card_id": card,
            "note": None if st == "saved" else WORDS["review_note"].format(note=str(pub["review_note"])[:600]) if pub.get("review_note") else
            str(pub["held"])[:300] if st == "submitted" and pub.get("held") else None,
            "warnings": [str(w)[:300] for w in (pub.get("warnings") or [])][:5],
            "group_prices": _gp_view([(None, x) for x in _gp_waiting(pub.get("group_price_confirmations"))])
            if st in ("approved", "saved") else None,
            **(_links(card, pub.get("permalink")) if card and st in ("approved", "saved") else {"permalink": None, "manage": None})}


def _model_field(b: dict) -> dict:
    from . import robot_models
    value = robot_models.business_model(b)
    opts = robot_models.choices("main")
    if not any(o["value"] == value for o in opts):
        opts = [{"value": value, "label": robot_models.label(value), "disabled": False}] + opts
    e = robot_models.entry(value) or {}
    warn = WORDS["model_plan"].format(label=robot_models.label(value)) if e.get("plan") == "paid" else None
    return {"label": WORDS["model_label"], "value": value, "options": [
        {k: o.get(k) for k in ("value", "label", "disabled", "why")} for o in opts],
        "hint": WORDS["model_hint"].format(label=robot_models.label(value)), "warn": warn,
        "plan_words": {o["value"]: WORDS["model_plan"].format(label=robot_models.label(o["value"]))
                       for o in opts if (robot_models.entry(o["value"]) or {}).get("plan") == "paid"}}


def _text_differs(card: dict, summary: dict) -> bool:
    norm = lambda x: " ".join(str(x or "").split())
    return bool(card.get("known")) and (norm(card.get("short")) != norm(summary.get("short")) or
                                        norm(card.get("long")) != norm(summary.get("long")))


def _targets(b: dict, summary: dict, store: bool) -> tuple[list[dict], list[dict]]:
    cards = own_cards(b)
    opts = []
    for c in cards:
        if c["deleted"]:
            continue
        opts.append({"value": c["id"], "label": WORDS["target_update"].format(name=c["name"], v=c["version"],
                                                                            n=c["version"] + 1),
                     "price": _price_text(c["price_cents"]), "price_cents": c["price_cents"], "version": c["version"],
                     "has_pack": bool(c.get("pack")), "access": c.get("access"), "categories": c.get("categories"),
                     "keep": WORDS["pack_keep"].format(v=c["version"]) if c.get("pack") else None,
                     "replace": {"label": WORDS["listing_replace"].format(short=c["short"][:200]),
                                 "hint": WORDS["listing_replace_hint"]} if _text_differs(c, summary) else None})
    if opts:
        opts.append({"value": "new", "label": WORDS["target_new"], "price": "0", "price_cents": 0, "version": 0,
                     "has_pack": False, "keep": None, "replace": None, "access": None, "categories": []})
    return opts, cards


def _pack_line(b: dict, intent: dict | None) -> dict | None:
    """The publish card's data-pack line: the open request's pack, or the pack the last submission took — never an older request's half-built or failed one."""
    from . import pack_build
    pk = pack_build.view(b["id"])
    if not pk:
        return None
    if intent:
        return pk if pk.get("intent_id") == intent.get("id") else None
    last = (b.get("meta") or {}).get("publish_intent")
    if isinstance(last, dict) and last.get("used_at") and last.get("pack") and pk.get("intent_id") == last.get("id") \
            and pk["status"] == "ready":
        return {**pk, "line": pack_build.WORDS["sent"].format(sid=last.get("submission") or "—", size=pk.get("size"),
                                                              rows=f"{int(pk.get('rows') or 0):,}"), "pct": None}
    return None


def view(b: dict, request: Request | None = None) -> dict:
    from . import businesses, pack_build
    b = _gp_refresh(db.business(b["id"]) or b)
    agent = caller.of(request)["agent"] if request is not None else False
    store = store_on()
    down = store_unknown()
    h = health()
    summary = businesses.market_summary(b)
    est = pack_build.estimate(b)
    run = active_publish(b["id"])
    intent = fresh_intent(b)
    refusal = (WORDS["agent"] if agent else WORDS["archived"] if b["status"] == "archived" else
               WORDS["no_key"] if not hub_store.key() else resale_refusal(b) or
               (WORDS["busy"] if run else None))
    pct = int(h.get("store_fee_pct") or STORE_FEE_PCT)
    tv, lo_notes = terms_version(), notes_min()
    targets, cards = _targets(b, summary, store)
    first = targets[0] if targets else None
    gone = next((c for c in cards if c["deleted"]), None) if not targets else None
    can_pack = bool(est["tables"]) and store
    dialog = {
        "title": WORDS["dialog_title"].format(name=b["name"]),
        "store": store, "store_missing": None if store else WORDS["store_down"] if down else WORDS["store_missing"],
        "target": {"label": WORDS["target_label"], "options": targets, "value": first["value"] if first else "new",
                   "note": WORDS["target_deleted"].format(name=gone["name"]) if gone else None},
        "price": {"label": WORDS["price_label"], "hint": WORDS["price_hint"], "update_hint": WORDS["price_update_hint"],
                  "value": first["price"] if first else "0", "card_value": first["price"] if first else None,
                  "sales": WORDS["sales_closed"] if store and not h.get("store_sales") else None,
                  "disabled": not store},
        "terms": {"label": terms_label(None, pct=pct), "version": tv} if store else None,
        "listing": {"label": WORDS["listing_label"], "hint": WORDS["listing_hint"], "short": summary["short"],
                    "long": summary["long"], "draft": bool(summary["draft"]),
                    "refusal": WORDS["draft"] if summary["draft"] else None,
                    "link": f"#/b/{b['id']}/market", "link_label": WORDS["listing_link"]},
        "image": {"label": WORDS["image_label"], "hint": WORDS["image_hint"], "max_bytes": IMAGE_MAX,
                  "accept": "image/png,image/jpeg,image/webp", "disabled": not store,
                  "disabled_hint": WORDS["image_store"], "current": WORDS["image_current"] if targets else None},
        "pack": {"label": WORDS["pack_label"], "available": can_pack,
                 "hint": WORDS["pack_hint"].format(estimate=est["words"], removed=est["removed"]) if est["tables"]
                 else WORDS["pack_none"], "value": bool(can_pack and first and first["has_pack"]),
                 "bytes": est["bytes"], "keep_hint": WORDS["pack_keep_hint"],
                 "keep": {"label": first["keep"], "hint": WORDS["pack_keep_hint"]} if first and first["keep"] else None},
        "model": _model_field(b),
        "notes": {"label": WORDS["notes_label"], "label_new": WORDS["notes_label_new"],
                  "placeholder": WORDS["notes_placeholder"], "max": NOTES_MAX, "min": lo_notes,
                  "required_access": list(NOTES_ACCESS), "hint": WORDS["notes_hint"].format(min=lo_notes),
                  "required": WORDS["notes_required"], "count": WORDS["notes_count"]},
        "steer": {"label": WORDS["steer_label"]},
        "submit": {"label": WORDS["submit"], "tip": WORDS["submit_tip"],
                   "private_label": WORDS["submit_private"], "private_tip": WORDS["submit_private_tip"]},
        "cancel": WORDS["cancel"],
    }
    pr = pricing() if store else None
    if pr is not None:
        new_choice = price_choice(b, None)
        for o in targets:
            o["pricing"] = new_choice if o["value"] == "new" else price_choice(b, o)
        lo, hi = _usd(pr["min_cents"]), _usd(pr["max_cents"])
        pw = pr["words"]
        cur = first["pricing"] if first else new_choice
        dialog["price"].update(
            modes={"label": WORDS["mode_label"], "hint": pw.get("earned") or WORDS["mode_hint"],
                   "options": [{"value": "dynamic", "label": pw.get("dynamic") or WORDS["mode_dynamic"]},
                               {"value": "manual", "label": pw.get("manual") or WORDS["mode_manual"]}]},
            manual_label=WORDS["manual_label"], bounds=pw.get("bounds") or WORDS["bounds"].format(min=lo, max=hi),
            min_cents=pr["min_cents"], max_cents=pr["max_cents"], new=new_choice, choice=cur,
            value=cur["price"], formal=pw.get("formal"))
        dialog["terms"] = {"label": terms_label(pr), "version": tv}
    grp = groups() if store else None
    if grp:
        dialog["groups"] = {"label": WORDS["groups_label"], "hint": WORDS["groups_hint"], "options": grp, "value": [],
                            "max": GROUPS_MAX}
        gp = group_prices_field(pr)
        if gp:
            dialog["groups"].update(prices=gp, hint=WORDS["groups_hint_prices"])
    cats = categories()
    if cats is not None:
        dialog["access"] = {"label": WORDS["access_label"], "hint": WORDS["access_hint"],
                            "value": (first or {}).get("access") or "public",
                            "options": [{"value": a, "label": WORDS[f"access_{a}"]} for a in ACCESS]}
        dialog["categories"] = {"label": WORDS["cats_label"], "hint": WORDS["cats_hint"], "max": MAX_CATEGORIES,
                                "options": cats, "value": list((first or {}).get("categories") or [])} if cats else None
    return {"title": WORDS["title"], "intro": WORDS["intro"], "open": WORDS["open"], "open_tip": WORDS["open_tip"],
            "refusal": refusal, "publication": _publication_view(b), "never": WORDS["never"],
            "running": {"run_id": run["id"], "label": WORDS["robot"]} if run else None,
            "intent": {"at": intent["at"], "line": WORDS["intent_unsure"] if intent.get("unsure_at") else
                       WORDS["intent_unsent"]} if intent and not run else None,
            "pack": _pack_line(b, intent), "dialog": dialog}



def record_intent(b: dict, body: dict, who: str, requested_by: dict | None = None) -> dict:
    """Validate the dialog's choices (every problem at once: Invalid) and record `meta.publish_intent`."""
    from . import descriptions, robot_models, secretscan
    if b["status"] == "archived":
        raise Refused(409, WORDS["archived"])
    if not hub_store.key():
        raise Refused(409, WORDS["no_key"])
    why = resale_refusal(b)
    if why:
        raise Refused(403, why)
    if active_publish(b["id"]):
        raise Refused(409, WORDS["busy"])
    try:
        listing = descriptions.listing(b)
    except descriptions.Invalid as e:
        raise Refused(409, " ".join([WORDS["draft"]] if any(descriptions.WORDS.get("listing_draft") == x
                                                            for x in e.errors) else e.errors)) from None
    values = secretscan.own_values()
    w = secretscan.refusal(listing["short"] + "\n\n" + listing["long"], "the market summary", values=values)
    if w:
        raise Refused(422, w)
    from . import businesses
    store = store_on()
    needed = WORDS["store_needed_down"] if store_unknown() else WORDS["store_needed"]
    options, _ = _targets(b, businesses.market_summary(b), store)
    errs: list[str] = []
    target = str(body.get("target") or "new")
    card_id, card = None, None
    if target != "new":
        card = next((o for o in options if o["value"] == target and o["value"] != "new"), None)
        if not card:
            errs.append(WORDS["bad_target"])
        else:
            card_id = card["value"]
    old_cents = card["price_cents"] if card else None
    pr = pricing() if store else None
    choice, mode, old_mode, terms_needed = None, None, None, False
    if pr is not None:
        choice = price_choice(b, card)
        if choice["kind"] == "derivative":
            cents = 0
        else:
            old_mode = choice["mode"] if card else None
            mode = body.get("price_mode") or "dynamic"
            cents = 0
            if mode not in MODES:
                errs.append(WORDS["bad_mode"])
                mode = None
            elif mode == "manual":
                cents = parse_price_v2(body.get("price"), pr)
                if cents is None:
                    errs.append(WORDS["bad_price_v2"].format(min=_usd(pr["min_cents"]), max=_usd(pr["max_cents"])))
                    cents = 0
            changed = card is None or mode != old_mode or (mode == "manual" and cents != (old_cents or 0))
            terms_needed = card is None or (mode == "manual" and changed)
            if terms_needed and body.get("terms") is not True:
                errs.append(WORDS["terms_needed"])
    else:
        cents = parse_price(body.get("price", "0"))
        if cents is None:
            errs.append(WORDS["bad_price"])
            cents = 0
        if not store and cents and cents != old_cents:
            errs.append(needed.format(what="a price"))
        priced = cents > 0 and (card_id is None or cents != old_cents)
        if priced and body.get("terms") is not True:
            errs.append(WORDS["terms"])
    picked: list[str] = []
    grp = groups() if store and body.get("groups") is not None else None
    if body.get("groups") is not None:
        raw = body.get("groups")
        known_groups = {g["value"] for g in grp or []}
        if not isinstance(raw, list) or len(raw) > GROUPS_MAX or any(g not in known_groups for g in raw):
            errs.append(WORDS["bad_groups"])
        else:
            picked = list(dict.fromkeys(raw))
    gprices = parse_group_prices(body.get("group_prices"), picked, grp, pr, choice, errs)
    model = str(body.get("model") or robot_models.business_model(b))
    if not robot_models.is_offered(model):
        errs.append(WORDS["bad_model"])
    notes = body.get("notes") or ""
    notes_bad = not isinstance(notes, str) or len(notes) > NOTES_MAX
    if notes_bad:
        errs.append(WORDS["bad_notes"])
        notes = ""
    else:
        w = secretscan.refusal(notes, "the version's description", values=values)
        if w:
            errs.append(w)
    steer = body.get("steer") or ""
    if isinstance(steer, str) and steer.strip():
        w = secretscan.refusal(steer, "the comment for the robot", values=values)
        if w:
            errs.append(w)
    pack = body.get("pack") is True
    if pack:
        from . import pack_build
        if not store:
            errs.append(needed.format(what="a data pack"))
        elif not pack_build.estimate(b)["tables"]:
            errs.append(WORDS["no_pack"])
    drop_pack = bool(card and card.get("has_pack") and not pack and body.get("keep_pack") is False)
    image = body.get("image") or None
    if image:
        if not store:
            errs.append(needed.format(what="an image"))
        elif not image_file(b["id"], str(image)):
            errs.append(WORDS["bad_image"])
    access, cats = None, []
    known = categories()
    if known is not None:
        access = body.get("access") or "public"
        if access not in ACCESS:
            errs.append(WORDS["bad_access"])
            access = None
        raw = body.get("categories") or []
        slugs = {c["value"] for c in known}
        if not isinstance(raw, list) or len(raw) > MAX_CATEGORIES or any(c not in slugs for c in raw):
            errs.append(WORDS["bad_cats"])
        else:
            cats = list(dict.fromkeys(raw))
    w = None if notes_bad else notes_problem(notes, access)
    if w:
        errs.append(w)
    replace = True if not card or not card.get("replace") else body.get("replace_listing") is True
    if errs:
        raise Invalid(errs)
    tv = terms_version()
    intent = {"id": uuid.uuid4().hex[:12], "price_cents": cents, "old_price_cents": old_cents,
              "listing": listing, "listing_replace": replace, "model": model, "notes": notes.strip(),
              "notes_rule": NOTES_RULE, "card_id": card_id, "new": card_id is None,
              "pack": pack, "drop_pack": drop_pack, "image": str(image) if image else None,
              "terms_version": tv if cents and cents != old_cents else None, "at": time.time(), "by": who,
              "steer": steer.strip()[:2000] if isinstance(steer, str) else "",
              **({"access": access, "categories": cats} if access else {}),
              **({"groups": picked} if picked else {}),
              **({"group_prices": gprices} if gprices else {}),
              **({"requested_by": requested_by} if requested_by else {})}
    if choice is not None:
        intent.update(pricing=True, derivative=choice["kind"] == "derivative", root_market_id=choice["root"],
                      price_mode=mode, old_price_mode=old_mode, terms_version=tv if terms_needed else None)
    db.merge_meta(b["id"], publish_intent=intent)
    events.system(b["id"], f"publish requested by {who}: " + prompt_summary(intent))
    return intent


def _price_summary(it: dict) -> str:
    if it.get("pricing"):
        if it.get("derivative"):
            return f"the price of {it.get('root_market_id') or 'its original'} (built on it)"
        if it.get("price_mode") == "manual":
            return f"price {_usd(it['price_cents'])} (its own)"
        return "a dynamic price (HyperC's assessment)"
    return f"price {_usd(it['price_cents'])}" if it.get("price_cents") else "free"


def prompt_summary(it: dict) -> str:
    from . import robot_models
    parts = [f"update of {it['card_id']}" if it.get("card_id") else "a new market", _price_summary(it),
             f"robot model {robot_models.label(it.get('model'))}",
             "with a data pack" if it.get("pack") else ("without its data pack" if it.get("drop_pack") else
                                                        "no new data pack")]
    if it.get("access"):
        parts.append(it["access"] + (f" ({', '.join(it['categories'])})" if it.get("categories") else ""))
    if it.get("groups"):
        parts.append(f"shared with {len(it['groups'])} group{'s' if len(it['groups']) != 1 else ''}")
    if it.get("group_prices"):
        gp = it["group_prices"]
        parts.append("group prices: " + ", ".join(f"{g} {'free' if not c else _usd(c)}" for g, c in gp.items()))
    return ", ".join(parts)


def prompt_words(it: dict | None) -> str:
    """The publish robot's prompt line about the member's choices (orchestrator.run_action publish_market) — or the choices of the Market Store robot the member let publish (`requested_by`, hub_commands.py)."""
    if not it:
        return ""
    rb = it.get("requested_by") if isinstance(it.get("requested_by"), dict) else None
    lead = ("The member chose in the publish dialog: " if not rb else
            f"The member's robot “{rb.get('name') or 'without a name'}”, attached in the HyperC Market Store with the "
            "member's permission to publish, asked for: ")
    return (lead + prompt_summary(it) + "."
            + (f" What changed (their notes): {it['notes'][:600]}" if it.get("notes") else "")
            + " The APP sends the price, the store card's text (the market summary), the robot model, the notes, the "
              "image and the data pack with your bundle — never put them in market.json or data in publish/. Build "
              "the text bundle only.")


def start_publish(b: dict, body: dict, request: Request | None) -> dict:
    """POST /api/businesses/{bid}/publish: the member's choices recorded, the data pack started, the robot queued."""
    who = _member_only(request)
    try:
        intent = record_intent(b, body, who)
    except Refused as e:
        raise HTTPException(e.status, e.words) from None
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    out = _launch(b, intent, who)
    return {**out, "said": WORDS["said_private"] if intent.get("access") == "private" else
            WORDS["said"] if intent["pack"] else WORDS["said_nopack"],
            **view(db.business(b["id"]) or b, request)}


def _launch(b: dict, intent: dict, who: str) -> dict:
    """A recorded request's data pack started (or an older one's cancelled) and the publish robot queued — {ok, run_id, detail}; the run is kept in the request (`run_id`)."""
    from . import orchestrator, pack_build
    if intent["pack"]:
        pack_build.start(db.business(b["id"]) or b, intent)
    else:
        pack_build.cancel(b["id"])
    out = orchestrator.run_action(b["id"], "publish_market", intent.get("steer") or None, who=who)
    if out.get("run_id"):
        it = {**intent, "run_id": out["run_id"]}
        db.merge_meta(b["id"], publish_intent=it)
    events.state(b["id"], "publishing")
    return {"ok": bool(out.get("ok")), "run_id": out.get("run_id"), "detail": out.get("detail")}


def publish_for(b: dict, body: dict, who: str, requested_by: dict) -> dict:
    intent = record_intent(b, body, who, requested_by)
    out = _launch(b, intent, who)
    kept = ((db.business(b["id"]) or {}).get("meta") or {}).get("publish_intent")
    return {**out, "intent": kept if isinstance(kept, dict) and kept.get("id") == intent["id"] else intent}


def command_body(b: dict, c: dict) -> dict:
    from . import businesses
    store = store_on()
    targets, _ = _targets(b, businesses.market_summary(b), store)
    first = targets[0] if targets else None
    target = c.get("target") if c.get("target") is not None else (first["value"] if first else "new")
    card = next((o for o in targets if o["value"] == target and target != "new"), None)
    cents = c.get("price_cents")
    price = None if cents is None else (_price_text(cents) if isinstance(cents, int) and not isinstance(cents, bool)
                                        and cents >= 0 else str(cents))
    out: dict[str, Any] = {"target": target, "terms": c.get("terms_version") == terms_version(),
                           "pack": c.get("pack") is True,
                           "notes": "" if c.get("notes") is None else c.get("notes"),
                           "steer": "" if c.get("steer") is None else c.get("steer")}
    pr = pricing() if store else None
    if pr is not None:
        choice = price_choice(b, card)
        out["price_mode"] = c.get("price_mode") or (("manual" if cents else "dynamic") if cents is not None
                                                    else choice["mode"] or "dynamic")
        out["price"] = price if price is not None else choice["price"]
    else:
        out["price"] = price if price is not None else (card["price"] if card else "0")
    access = c.get("access") if c.get("access") is not None else (card or {}).get("access")
    if access is not None:
        out["access"] = access
    cats = c.get("categories") if c.get("categories") is not None else (card or {}).get("categories")
    if cats is not None:
        out["categories"] = cats
    return out



TEXT_SUFFIXES = (".md", ".py", ".json", ".txt", ".yaml", ".yml", ".csv", ".sh")
BUNDLE_MAX_BYTES = 5_000_000
_BUNDLE_SECRET = re.compile(r"(sk-[A-Za-z0-9]{16,}|test-[A-Za-z0-9_-]{24,}|profit-[A-Za-z0-9_-]{24,}|"
                            r"password\s*[:=]\s*\S+)", re.I)


def _in_pack(root: pathlib.Path, p: pathlib.Path) -> bool:
    try:
        rel = p.relative_to(root)
    except ValueError:
        return False
    return bool(rel.parts) and rel.parts[0] == "pack"


def bundle(b: dict, d: str) -> tuple[pathlib.Path, list[str]]:
    """The robot's bundle under the business folder (`publish/` by default) and its problems — publish/pack/ (the app's data pack) is never part of it."""
    from . import schemas
    folder = pathlib.Path(b["folder"]).resolve()
    root = (folder / (d or "publish")).resolve()
    if folder not in root.parents and root != folder:
        return root, ["the bundle must be inside the business folder"]
    errs = []
    for f in schemas.BUNDLE_REQUIRED:
        if not (root / f).exists():
            errs.append(f"missing {f}")
    files = bundle_files(root)
    total = sum(p.stat().st_size for p in files)
    if (root / "market.json").exists() and (root / "market.json").stat().st_size <= BUNDLE_MAX_BYTES:
        try:
            errs += schemas.validate_market_manifest(json.loads((root / "market.json").read_text()))
        except ValueError as e:
            errs.append(f"market.json is not JSON: {e}")
    from . import market_buy, scheme, secretscan
    for f in market_buy.SCHEME_FILES:
        if (root / f).is_file() and (root / f).stat().st_size <= BUNDLE_MAX_BYTES:
            try:
                doc = json.loads((root / f).read_text())
            except ValueError as e:
                errs.append(f"{f} is not JSON: {e}")
                continue
            errs += [f"{f}: {x}" for x in scheme.validate(doc)]
            steps = doc.get("steps") if isinstance(doc, dict) else None
            errs += [WORDS["bundle_scheme_vault"].format(file=f, i=i) for i, st in enumerate(steps or [])
                     if isinstance(st, dict) and "vault" in st]
    values = secretscan.own_values()
    app_skills = _app_skill_hashes()
    found = []
    for p in files if total <= BUNDLE_MAX_BYTES else ():
        if p.suffix not in TEXT_SUFFIXES:
            continue
        rel = str(p.relative_to(root))
        if p.suffix == ".md" and hashlib.sha256(p.read_bytes()).hexdigest() in app_skills:
            errs.append(WORDS["bundle_app_skill"].format(file=rel))
            continue
        text = p.read_text(errors="replace")
        hits = secretscan.find(text, values=values)
        if hits:
            errs.append(secretscan.words(hits[0], rel) + " — remove it (the bundle goes to HyperC and every buyer)")
        elif _BUNDLE_SECRET.search(text):
            found.append(rel)
    if found:
        errs.append("possible credentials in: " + ", ".join(found) + " — remove them")
    if total > BUNDLE_MAX_BYTES:
        errs.append(f"bundle is {total/1e6:.1f} MB; keep it under 5 MB (no data dumps, schemas only)")
    return root, errs


def _app_skill_hashes() -> set[str]:
    from . import businesses
    out: set[str] = set()
    try:
        out.update(h for v in json.loads(businesses.SKILL_SHIPPED.read_text()).values() for h in v)
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    from . import skill_gates
    for p in businesses.SKILLS_DIR.glob("*.md"):
        try:
            out.update(hashlib.sha256(v).hexdigest() for v in skill_gates.variants(p.read_bytes()))
        except OSError:
            continue
    return out


def bundle_files(root: pathlib.Path) -> list[pathlib.Path]:
    if not root.is_dir():
        return []
    return [p for p in root.rglob("*") if p.is_file() and not _in_pack(root, p) and not p.is_symlink()]


def _files(root: pathlib.Path) -> dict[str, str]:
    files = {str(p.relative_to(root)): p.read_text(errors="replace") for p in bundle_files(root)
             if p.suffix in TEXT_SUFFIXES}
    if "market.json" in files:
        try:
            mj = json.loads(files["market.json"])
        except ValueError:
            mj = None
        if isinstance(mj, dict):
            for k in APP_KEYS:
                mj.pop(k, None)
            files["market.json"] = json.dumps(mj, indent=1, ensure_ascii=False)
    return files


def robot_check(ctx: dict, body: dict) -> dict:
    """`hcb market check DIR`: the bundle's problems, and whether the member's publish request is there."""
    from .agent_api import _b
    b = _b(ctx)
    root, errs = bundle(b, body.get("dir") or "publish")
    warnings = []
    if not fresh_intent(b):
        warnings.append(WORDS["robot_intent"])
    from . import market_buy, scheme
    if scheme.latest(b["id"]) and not any((root / f).is_file() for f in market_buy.SCHEME_FILES):
        warnings.append(WORDS["robot_scheme"])
    return {"ok": not errs, "errors": errs, "warnings": warnings,
            "files": [str(p.relative_to(root)) for p in bundle_files(root)]}


def _bad(words: Any):
    from .agent_api import Bad
    return Bad(words)


def submission_body(b: dict, it: dict, files: dict, pack_id: str | None) -> dict:
    body: dict[str, Any] = {"files": files, "source_market_id": b["market_id"], "business_name": b["name"],
                            "default_model": it["model"]}
    if not it.get("card_id") or it.get("listing_replace", True):
        body["listing"] = it["listing"]
    if it.get("notes"):
        body["notes"] = it["notes"]
    if it.get("notes_rule"):
        body["app_features"] = ["version_notes"]
    if it.get("card_id"):
        body["card_id"] = it["card_id"]
        body["market_id"] = it["card_id"]
    elif it.get("pricing"):
        if not it.get("derivative") and it.get("price_mode") in MODES:
            body["price_mode"] = it["price_mode"]
            if it["price_mode"] == "manual" and it.get("price_cents"):
                body["price_cents"] = int(it["price_cents"])
            if it.get("terms_version"):
                body["terms_version"] = it["terms_version"]
    else:
        body["price_cents"] = int(it.get("price_cents") or 0)
        if it.get("price_cents"):
            body["terms_version"] = it.get("terms_version") or terms_version()
    if it.get("groups"):
        body["groups"] = [g for g in it["groups"] if isinstance(g, str)][:GROUPS_MAX]
        gp = it.get("group_prices") if isinstance(it.get("group_prices"), dict) else {}
        gp = {g: int(c) for g, c in gp.items() if g in body["groups"] and isinstance(c, int) and c >= 0}
        if gp:
            body["group_prices"] = gp
    if pack_id:
        body["pack_id"] = pack_id
    elif it.get("drop_pack") and it.get("card_id"):
        body["drop_pack"] = True
    if it.get("access") in ACCESS:
        body["access"] = it["access"]
        body["categories"] = [c for c in it.get("categories") or [] if isinstance(c, str)][:MAX_CATEGORIES]
    origin = (b.get("meta") or {}).get("origin")
    if isinstance(origin, dict) and isinstance(origin.get("market_id"), str):
        body["origin"] = {"market_id": origin["market_id"], "version": _int(origin.get("version"))}
    return body


def _wait_pack(b: dict, it: dict) -> str | None:
    from . import pack_build
    s = pack_build.state(b["id"])
    if not s or s.get("intent_id") != it.get("id"):
        pack_build.start(b, it)
    elif s["status"] in pack_build.LIVE and not pack_build.alive(b["id"]):
        pack_build.start(b, it, fresh=False)
    s = pack_build.wait_ready(b["id"], PACK_WAIT_S, intent_id=it.get("id"))
    v = pack_build.view(b["id"]) or {}
    mine = bool(s and s.get("intent_id") == it.get("id"))
    if mine and s["status"] == "ready" and s.get("pack_id"):
        return s["pack_id"]
    if mine and s["status"] == "failed":
        raise _bad(WORDS["robot_pack_failed"].format(line=v.get("line") or ""))
    raise _bad(WORDS["robot_pack_wait"].format(line=v.get("line") if mine else pack_build.WORDS["queued"]))


_send_lock = threading.Lock()
SENDING_S = 1800


def _claim(bid: str, it: dict, run_id: str | None) -> dict:
    with _send_lock:
        cur = fresh_intent(db.business(bid) or {})
        if not cur or cur.get("id") != it.get("id"):
            raise _bad(WORDS["robot_intent"])
        if cur.get("sending_at"):
            if time.time() - float(cur["sending_at"]) < SENDING_S:
                raise _bad(WORDS["robot_sending"])
            cur = {**cur, "unsure_at": cur.get("unsure_at") or cur["sending_at"]}
        cur = {**cur, "sending_at": time.time(), "sending_run": run_id}
        db.merge_meta(bid, publish_intent=cur)
        return cur


def _release(bid: str, it: dict, **extra: Any) -> None:
    """Nothing reached the hub: the request may be sent again."""
    with _send_lock:
        cur = (db.business(bid) or {}).get("meta", {}).get("publish_intent")
        if isinstance(cur, dict) and cur.get("id") == it.get("id") and not cur.get("used_at"):
            cur = {k: v for k, v in cur.items() if k not in ("sending_at", "sending_run")}
            db.merge_meta(bid, publish_intent={**cur, **extra})


def _sent_meanwhile(it: dict, files: dict) -> dict | None:
    try:
        raw = (json.loads(files.get("market.json") or "{}") or {}).get("id")
    except (ValueError, AttributeError):
        raw = None
    mid = re.sub(r"[^a-z0-9-]+", "-", str(raw or "market").lower()).strip("-")[:60] or "market"
    rows = _submissions()
    if rows is None:
        raise _bad(WORDS["robot_hub_down"])
    since = float(it.get("unsure_at") or it.get("sending_at") or 0) - 120
    for r in sorted((r for r in rows if isinstance(r, dict)), key=lambda r: -float(r.get("created_at") or 0)):
        if float(r.get("created_at") or 0) < since:
            continue
        if it.get("card_id") and r.get("card_id") == it["card_id"]:
            return r
        if not it.get("card_id") and (r.get("kind") or "new") == "new" and r.get("market_id") == mid:
            return r
    return None


def _patch_price(card: str, cents: int, terms: str | None) -> None:
    patch = {"price_cents": int(cents)}
    if cents and terms:
        patch["terms_version"] = terms
    hub_store.call("PATCH", f"/v1/markets/{quote(card, safe='')}", json=patch, timeout=30)


def _patch_mode(card: str, mode: str, cents: int, terms: str | None) -> None:
    """A root card's price from a hub with prices: `PATCH /v1/markets/{card}/price {mode, price_cents?, terms_version?}`."""
    patch: dict[str, Any] = {"mode": mode}
    if mode == "manual":
        patch["price_cents"] = int(cents)
    if terms:
        patch["terms_version"] = terms
    hub_store.call("PATCH", f"/v1/markets/{quote(card, safe='')}/price", json=patch, timeout=30)


def _price_changes(it: dict) -> bool:
    """An update's request changes its card's price (a derivative never has one of its own)."""
    if not it.get("card_id"):
        return False
    if it.get("pricing"):
        if it.get("derivative") or it.get("price_mode") not in MODES:
            return False
        return it["price_mode"] != it.get("old_price_mode") or (
            it["price_mode"] == "manual" and (it.get("price_cents") or 0) != (it.get("old_price_cents") or 0))
    return it.get("price_cents") != it.get("old_price_cents")


def _set_update_price(it: dict) -> None:
    if it.get("pricing"):
        _patch_mode(it["card_id"], it["price_mode"], it.get("price_cents") or 0, it.get("terms_version"))
    else:
        _patch_price(it["card_id"], it.get("price_cents") or 0, it.get("terms_version") or terms_version())


def _restore_price(it: dict) -> None:
    """The card's price as it was (an update's new price went first and the submission then failed)."""
    try:
        if it.get("pricing") and it.get("old_price_mode") in MODES:
            _patch_mode(it["card_id"], it["old_price_mode"], it.get("old_price_cents") or 0, None)
        else:
            _patch_price(it["card_id"], it.get("old_price_cents") or 0, it.get("terms_version") or terms_version())
    except (hub_store.HubError, hub_store.HubDown):
        pass


def robot_publish(ctx: dict, body: dict) -> dict:
    from . import appstore, markets, robot_models, secretscan
    from .agent_api import _b, _emit
    b = _b(ctx)
    run = db.q1("SELECT kind, role FROM runs WHERE id=?", (ctx.get("run_id"),)) if ctx.get("run_id") else None
    if not run or run.get("kind") != "publish":
        raise _bad(WORDS["robot_run"])
    it = fresh_intent(b)
    if not it:
        raise _bad(WORDS["robot_intent"])
    why = resale_refusal(b)
    if why:
        raise _bad(why)
    root, errs = bundle(b, body.get("dir") or "publish")
    if errs:
        raise _bad(errs)
    w = secretscan.refusal(it["listing"]["short"] + "\n\n" + it["listing"]["long"], "the market summary",
                           values=secretscan.own_values())
    if w:
        raise _bad(w)
    if not robot_models.is_offered(it["model"]):
        raise _bad(WORDS["robot_model"].format(model=robot_models.label(it["model"])))
    if not hub_store.key():
        raise _bad(WORDS["no_key"])
    files = _files(root)
    it = _claim(b["id"], it, ctx.get("run_id"))
    sub, warnings, patched = None, [], False
    try:
        if it.get("unsure_at"):
            sub = _sent_meanwhile(it, files)
        if sub is None:
            pack_id = _wait_pack(db.business(b["id"]) or b, it) if it.get("pack") else None
            req = submission_body(b, it, files, pack_id)
            if _price_changes(it):
                try:
                    _set_update_price(it)
                    patched = True
                except (hub_store.HubError, hub_store.HubDown) as e:
                    warnings.append(WORDS["price_failed"].format(words=appstore.hub_words(e)))
            try:
                sub = hub_store.json_of(hub_store.call("POST", "/v1/markets/submissions", json=req, timeout=90,
                                                       headers=SUPPORTS if req.get("app_features") else None))
            except hub_store.HubError as e:
                if patched:
                    _restore_price(it)
                d = (e.data or {}).get("detail") if isinstance(e.data, dict) else None
                errors = [str(x)[:400] for x in (d.get("errors") or [])][:20] if isinstance(d, dict) else []
                _release(b["id"], it)
                raise _bad([WORDS["robot_hub"].format(words=appstore.hub_words(e)), *errors]) from None
            except hub_store.HubDown as e:
                if e.maybe_received:
                    _release(b["id"], it, unsure_at=it.get("unsure_at") or it.get("sending_at"))
                    raise _bad(WORDS["robot_hub_unsure"]) from None
                if patched:
                    _restore_price(it)
                _release(b["id"], it)
                raise _bad(WORDS["robot_hub_down"]) from None
    except BaseException:
        cur = (db.business(b["id"]) or {}).get("meta", {}).get("publish_intent") or {}
        if cur.get("sending_at") and not cur.get("used_at"):
            _release(b["id"], it)
        raise
    sid = str(sub.get("id") or "")
    card = it.get("card_id") or (sub.get("card_id") if isinstance(sub.get("card_id"), str)
                                 and _CARD.fullmatch(sub["card_id"]) else None)
    status = str(sub.get("status") or "submitted")
    warnings += [str(x)[:300] for x in (sub.get("warnings") or [])][:10]
    if it.get("image") and sid:
        p = image_file(b["id"], it["image"])
        try:
            if p:
                raw = p.read_bytes()
                _, ctype = check_image(raw)
                image_path = (f"/v1/markets/{quote(card, safe='')}/image" if card and status in ("saved", "approved")
                              else f"/v1/markets/submissions/{quote(sid, safe='')}/image")
                hub_store.call("PUT", image_path, content=raw,
                               headers={"Content-Type": ctype}, timeout=60)
        except (hub_store.HubError, hub_store.HubDown, Invalid) as e:
            warnings.append(WORDS["image_failed"].format(words=appstore.hub_words(e) if not isinstance(e, Invalid)
                                                          else e.errors[0]))
    saved = status == "saved" or (status == "approved" and (sub.get("access") or it.get("access")) == "private")
    approved = status == "approved" and bool(card) and not saved
    complete = bool(card) and (approved or saved)
    note = sub.get("note")
    held = note.strip()[:300] if not complete and sub.get("held") and isinstance(note, str) else ""
    pub = {"at": time.time(), "id": sid, "status": status,
           "kind": "update" if it.get("card_id") else "new", "market_id": sub.get("market_id"),
           **({"card_id": card} if card else {}), "intent_id": it["id"],
           **({"access": sub.get("access") or it.get("access")} if sub.get("access") or it.get("access") else {}),
           **({"version": _int(sub.get("version"))} if complete and _int(sub.get("version")) else {}),
           **({"permalink": hub_page(card, sub.get("permalink"))} if complete and hub_page(card, sub.get("permalink"))
              else {}),
           **({"held": held} if held else {}), **({"warnings": warnings} if warnings else {})}
    gp = _gp_asked(sub.get("group_price_confirmations"))
    if gp:
        pub["group_price_confirmations"] = gp
    prev = (b.get("meta") or {}).get("publication")
    if isinstance(prev, dict) and prev.get("card_id"):
        remember_card(b["id"], prev["card_id"], submission=prev.get("id"), version=_int(prev.get("version")))
    if it.get("card_id"):
        c = _entry(it["card_id"]) or {}
        pub["version_from"] = _int(c.get("version")) or 1
        remember_card(b["id"], it["card_id"], submission=sid)
    if complete:
        remember_card(b["id"], card, submission=sid, version=pub.get("version"))
    used = {k: v for k, v in it.items() if k not in ("sending_at", "sending_run")}
    db.merge_meta(b["id"], publication=pub, publish_intent={**used, "used_at": time.time(), "submission": sid})
    if b["market_id"].startswith("byom-"):
        db.x("UPDATE byom_markets SET submission_id=?, submission_status=? WHERE id=?",
             (sid, pub["status"], b["market_id"]))
    if not saved:
        markets.telemetry(b["market_id"], "published", b["id"])
    _emit(ctx, "tool", f"market bundle {'saved as private draft' if saved else 'published' if approved else 'submitted for review'}: {sid} "
                       f"({prompt_summary(it)})")
    if complete:
        markets._cache.pop("catalog", None)
        notification = "notify_saved" if saved else "notify_unlisted" if pub.get("access") == "unlisted" else "notify_published"
        db.notify(b["id"], "success", WORDS[notification].format(name=b["name"], version=pub.get("version") or 1,
                                                                 what=prompt_summary(it)))
        if _gp_open(gp):
            db.notify(b["id"], "info", WORDS["notify_gp"].format(name=b["name"]))
    else:
        db.notify(b["id"], "success", WORDS["notify"].format(name=b["name"], what=prompt_summary(it)))
    events.state(b["id"], "business")
    events.state(b["id"], "publishing")
    note = (WORDS["robot_saved"].format(version=pub.get("version") or 1) if saved else
            WORDS["robot_unlisted" if pub.get("access") == "unlisted" else "robot_published"].format(version=pub.get("version") or 1) if approved else
            WORDS["robot_held"].format(why=held) if held else WORDS["robot_done"])
    if complete and _gp_open(gp):
        note += WORDS["robot_gp"]
    shown = {k: v for k, v in sub.items() if k != "group_price_confirmations"}
    if gp:
        shown["group_price_confirmations"] = [{k: v for k, v in x.items() if k != "confirm_url"} for x in gp]
    return {**shown, "note": note, **({"warnings": warnings} if warnings else {})}



def sync_submissions(rows: Any) -> int:
    from . import appstore
    if not isinstance(rows, list):
        return 0
    n = appstore.record_card_ids(rows)
    by_id = {r["id"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)}
    for b in db.businesses(include_archived=True):
        pub = (b["meta"] or {}).get("publication")
        r = by_id.get(pub.get("id")) if isinstance(pub, dict) else None
        if not r:
            continue
        new = dict(pub)
        if isinstance(r.get("status"), str):
            new["status"] = r["status"]
        if r.get("access") in ACCESS:
            new["access"] = r["access"]
        if new.get("status") == "saved":
            new.pop("review_note", None)
            new.pop("held", None)
        elif isinstance(r.get("review_note"), str) and r["review_note"].strip():
            new["review_note"] = r["review_note"][:2000]
        if _int(r.get("version")):
            new["version"] = r["version"]
        if isinstance(r.get("card_id"), str) and _CARD.fullmatch(r["card_id"]):
            new["card_id"] = r["card_id"]
        gp = _gp_asked(r.get("group_price_confirmations"))
        if gp is not None:
            new["group_price_confirmations"] = gp
        cards = (b["meta"] or {}).get("published_cards") or {}
        if new.get("status") in ("approved", "saved") and new.get("card_id") and new["card_id"] not in cards:
            remember_card(b["id"], new["card_id"], submission=new.get("id"), version=_int(new.get("version")))
            n += 1
        if new != pub:
            db.merge_meta(b["id"], publication=new)
            events.state(b["id"], "publishing")
            n += 1
    return n


def _submissions(timeout: float = 20) -> list[dict] | None:
    try:
        data = hub_store.json_of(hub_store.call("GET", "/v1/markets/submissions", timeout=timeout))
    except (hub_store.HubDown, hub_store.HubError):
        return None
    rows = data.get("submissions")
    return rows if isinstance(rows, list) else None


def _waits(pub: Any) -> bool:
    """Whether a publication waits for the hub: its review, its card id, or a group price the member has not confirmed yet."""
    return isinstance(pub, dict) and bool(pub.get("id")) and (
        pub.get("status") in ("submitted", "changes_requested")
        or (pub.get("status") in ("approved", "saved") and not pub.get("card_id"))
        or bool(_gp_open(pub.get("group_price_confirmations"))))


def _waiting_publications() -> bool:
    return any(_waits((b["meta"] or {}).get("publication")) for b in db.businesses(include_archived=True))


_bg: dict[str, Any] = {"thread": None, "subs": 0.0, "stuck": 0.0}


def run_pass(now: float | None = None) -> dict:
    """One publishing pass: the submissions' state while one waits (every PASS_S), stuck data packs resumed."""
    from . import pack_build
    now = now or time.time()
    out: dict[str, Any] = {}
    if now - _bg["stuck"] >= STUCK_PASS_S:
        _bg["stuck"] = now
        out["resumed"] = pack_build.resume_stuck(now)
    if now - _bg["subs"] >= PASS_S:
        _bg["subs"] = now
        if hub_store.key() and _waiting_publications():
            rows = _submissions()
            out["synced"] = sync_submissions(rows) if rows is not None else None
    return out


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        events.emit("error", f"publishing pass failed: {type(e).__name__}: {str(e)[:300]}")


def tick() -> None:
    """ops.tick: a publishing pass in a background thread (never on the supervisor's own thread: the hub may be slow)."""
    if not _bg_on():
        return
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    now = time.time()
    if now - _bg["stuck"] < STUCK_PASS_S and now - _bg["subs"] < PASS_S:
        return
    _bg["thread"] = threading.Thread(target=_pass_guarded, daemon=True, name="publishing-pass")
    _bg["thread"].start()



def _hub_get(path: str, **kw) -> tuple[dict | None, str | None]:
    from . import appstore
    try:
        return hub_store.json_of(hub_store.call("GET", path, timeout=20, **kw)), None
    except (hub_store.HubDown, hub_store.HubError) as e:
        return None, appstore.hub_words(e)


def _publisher_business(mid: str) -> dict | None:
    def at(b: dict) -> float:
        meta = b["meta"] or {}
        c = (meta.get("published_cards") or {}).get(mid)
        pub = meta.get("publication") or {}
        return float((c or {}).get("at") or (pub.get("at") if pub.get("card_id") == mid else 0) or
                     b.get("created_at") or 0)
    every = db.businesses(include_archived=True)
    hits = [b for b in every if mid in _card_ids(b)]
    if not hits:
        hits = [b for b in every if b.get("market_id") == mid]
    hits.sort(key=at)
    return hits[-1] if hits else None


def _listing_state(m: dict) -> str:
    if m.get("held_by_hyperc"):
        return WORDS["held"]
    return WORDS.get(str(m.get("listing") or "listed"), WORDS["listed"])


def _actions(m: dict) -> list[dict]:
    name = m.get("name") or m["id"]
    st = m.get("listing") or "listed"
    if st == "deleted":
        return []
    acts = []
    if st == "listed":
        acts.append({"op": "unlist", "label": WORDS["act_unlist"], "tip": WORDS["act_unlist_tip"],
                     "confirm": WORDS["confirm_unlist"].format(name=name)})
    else:
        acts.append({"op": "relist", "label": WORDS["act_relist"], "tip": WORDS["act_relist_tip"],
                     "confirm": WORDS["confirm_relist"].format(name=name),
                     **({"refusal": WORDS["held"]} if m.get("held_by_hyperc") else {})})
    acts.append({"op": "delete", "label": WORDS["act_delete"], "tip": WORDS["act_delete_tip"], "danger": True,
                 "confirm": WORDS["confirm_delete"].format(name=name)})
    return acts


def _outcomes_view(o: Any) -> dict:
    if not isinstance(o, dict) or not o.get("trades"):
        return {"line": WORDS["outcomes_none"], "by_version": [], "trades": 0}
    line = WORDS["outcomes"].format(trades=f"{int(o['trades']):,}", buyers=int(o.get("buyers") or 0),
                                    realized=_money(o.get("realized_usd")), predicted=_money(o.get("predicted_usd")))
    if o.get("practice"):
        line += WORDS["outcomes_practice"].format(n=int(o["practice"]))
    byv = []
    for k, v in sorted((o.get("by_version") or {}).items(), key=lambda kv: (kv[0] == "unknown", kv[0])):
        if not isinstance(v, dict):
            continue
        key = "outcomes_version_unknown" if k == "unknown" else "outcomes_version"
        byv.append(WORDS[key].format(v=k, trades=int(v.get("trades") or 0), realized=_money(v.get("realized_usd")),
                                     predicted=_money(v.get("predicted_usd"))))
    return {"line": line, "by_version": byv, "trades": int(o["trades"])}


def _versions_view(vs: Any, private: bool = False) -> list[dict]:
    from . import resources, robot_models
    out = []
    for v in vs if isinstance(vs, list) else []:
        if not isinstance(v, dict) or not _int(v.get("version")):
            continue
        private_version = private or v.get("access") == "private"
        parts = [WORDS["version_saved" if private_version else "version_item"].format(v=v["version"], day=v.get("approved_at") or "—")]
        if v.get("default_model"):
            parts.append(WORDS["version_model"].format(label=robot_models.label(v["default_model"])))
        p = v.get("pack")
        if isinstance(p, dict):
            parts.append(WORDS["version_pack"].format(size=resources.fmt_bytes(p.get("bytes")))
                         if p.get("available", True) else WORDS["version_pack_gone"])
        out.append({"version": v["version"], "line": " · ".join(parts), "notes": str(v.get("notes") or "")[:2000]})
    return out


def _review_rows(rows: Any) -> list[dict]:
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        day = time.strftime("%Y-%m-%d", time.gmtime(float(r.get("created_at") or 0))) if r.get("created_at") else "—"
        line = (WORDS["changes"].format(note=str(r.get("review_note") or "")[:600]) if r.get("status") ==
                "changes_requested" else WORDS["in_review"].format(day=day))
        out.append({"id": r.get("id"), "line": line, "notes": str(r.get("notes") or "")[:2000]})
    return out


DETAILS_MAX = 12


def _ts_of(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str) and v.strip():
        import datetime as _dt
        try:
            t = _dt.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return (t if t.tzinfo else t.replace(tzinfo=_dt.timezone.utc)).timestamp()
    return None


def _price_detail(mid: str) -> dict | None:
    """The hub's price detail of a card (`GET /v1/markets/{mid}/price`: its history, HyperC's assessment, the publisher's controls) — None when it can't be read."""
    d, _ = _hub_get(f"/v1/markets/{quote(mid, safe='')}/price")
    return d if isinstance(d, dict) else None


def _spark(m: dict, detail: dict | None) -> list[list[float]]:
    rows = (detail or {}).get("history") if isinstance((detail or {}).get("history"), list) else []
    pts = [[t, int(r["cents"]) / 100] for r in rows if isinstance(r, dict) and _int(r.get("cents")) is not None
           and (t := _ts_of(r.get("t"))) is not None]
    if len(pts) < 2:
        sp = m.get("price_spark") if isinstance(m.get("price_spark"), dict) else {}
        cents = [c for c in (sp.get("cents") or []) if _int(c) is not None] if isinstance(sp.get("cents"), list) else []
        pts = [[float(i), c / 100] for i, c in enumerate(cents)]
    return pts[-60:]


def _price_v2(m: dict, pr: dict, detail: dict | None) -> dict:
    """My markets' price block from a hub with prices: a root's mode select and manual price, HyperC's assessment, the price history; a derivative's line naming its original (no price of its own)."""
    price = m.get("price") if isinstance(m.get("price"), dict) else {}
    cents = _int(price.get("cents")) or 0
    fam = m.get("family") if isinstance(m.get("family"), dict) else {}
    derivative = m.get("price_inherited") is True or m.get("is_root") is False
    pw = pr["words"]
    ctl = (detail or {}).get("controls") if isinstance((detail or {}).get("controls"), dict) else {}
    cw = ctl.get("words") if isinstance(ctl.get("words"), dict) else {}
    out = {"kind": "derivative" if derivative else "root", "cents": cents,
           "label": _usd(cents) if cents else WORDS["free"]}
    if derivative:
        root = m.get("root_market_id") or fam.get("root_market_id") or fam.get("root_id")
        line = ctl.get("not_root") if isinstance(ctl.get("not_root"), str) else None
        if not line:
            name = fam.get("root_name") or (_entry(root) or {}).get("name") or root or "?"
            owner = fam.get("root_owner") if isinstance(fam.get("root_owner"), str) else WORDS["root_owner"]
            line = WORDS["price_derivative"].format(root=name, price=_usd(cents) if cents else
                                                    WORDS["price_derivative_free"], owner=owner)
        return {**out, "line": " ".join(str(line).split())[:600]}
    mode = m.get("price_mode") if m.get("price_mode") in MODES else ("manual" if m.get("manual_cents") else "dynamic")
    manual = _int(m.get("manual_cents"))
    a = m.get("assessed") if isinstance(m.get("assessed"), dict) else None
    assessed = (cw.get("assessed") if isinstance(cw.get("assessed"), str) else
                WORDS["assessed"].format(price=_usd(a["cents"]))) if a and _int(a.get("cents")) else None
    pts = _spark(m, detail)
    return {**out, "mode": mode, "manual": _price_text(manual) if manual else "",
            "modes": {"label": WORDS["mode_label"],
                      "options": [{"value": "dynamic", "label": cw.get("dynamic") or pw.get("dynamic") or
                                   WORDS["mode_dynamic"]},
                                  {"value": "manual", "label": cw.get("manual") or pw.get("manual") or
                                   WORDS["mode_manual"]}]},
            "manual_label": WORDS["manual_label"], "bounds": cw.get("bounds") or pw.get("bounds") or
            WORDS["bounds"].format(min=_usd(pr["min_cents"]), max=_usd(pr["max_cents"])),
            "note": cw.get("formal_note") or cw.get("legacy") or None, "assessed": assessed,
            "spark": {"series": pts, "label": WORDS["spark_label"].format(price=_usd(cents) if cents else
                                                                          WORDS["free"])} if len(pts) >= 2 else None,
            "save": cw.get("save") or pw.get("save") or WORDS["save_price"],
            "terms": {"label": terms_label(pr), "needed": not ctl.get("has_terms")}}


def _earned_line(m: dict, pr: dict | None = None) -> str | None:
    e = m.get("earned") if isinstance(m.get("earned"), dict) else None
    if e is None:
        return None
    credits = e.get("credits") if isinstance(e.get("credits"), (int, float)) and not isinstance(e.get("credits"),
                                                                                                bool) else 0
    sales, fam = int(_int(e.get("sales")) or 0), int(_int(e.get("family_sales")) or 0)
    w, seller = words(), _seller_pct(pr)
    if not credits and not sales and not fam:
        return w["earned_none"].format(seller=seller)
    return w["earned_market"].format(credits=f"{float(credits):,.2f}", sales=sales, family=fam, seller=seller)


def _earned_split(e: dict) -> str | None:
    bt = e.get("by_type") if isinstance(e.get("by_type"), dict) else None
    if bt is None:
        return None
    cr = lambda k: f"{(_int(bt.get(k)) or 0) / 100:,.2f}"
    return WORDS["earned_by_type"].format(resale=cr("resale"), fork_royalty=cr("fork_royalty"))


def _market_view(m: dict, sales_open: bool, pr: dict | None = None, detail: dict | None = None) -> dict:
    from . import businesses
    mid = m["id"]
    s = m.get("sales") or {}
    count = int(s.get("count") or 0)
    sales = WORDS["sales"].format(count=count, gross=_usd(s.get("gross_cents")), fee=_usd(s.get("fee_cents")),
                                  seller=_usd(s.get("seller_cents"))) if count else WORDS["sales_none"]
    r = m.get("rating") or {}
    rating = WORDS["rating"].format(avg=f"{float(r['avg']):.1f}", count=int(r.get("count") or 0)) \
        if isinstance(r, dict) and r.get("count") and isinstance(r.get("avg"), (int, float)) else WORDS["rating_none"]
    biz = _publisher_business(mid)
    summary = None
    if biz:
        try:
            ms = businesses.market_summary(biz)
            if not ms.get("draft"):
                summary = {"short": ms["short"], "long": ms["long"],
                           "label": WORDS["use_summary"], "tip": WORDS["use_summary_tip"].format(name=biz["name"])}
        except Exception:
            summary = None
    price = m.get("price") if isinstance(m.get("price"), dict) else None
    cents = int(price.get("cents") or 0) if price else 0
    img = m.get("image") if isinstance(m.get("image"), dict) else None
    sha = str((img or {}).get("sha") or "")
    deleted = m.get("listing") == "deleted"
    out_v = _outcomes_view(m.get("outcomes"))
    rec_refusal = (WORDS["reconcile_no_business"] if not biz else WORDS["reconcile_none"] if not out_v["trades"]
                   else None)
    return {"id": mid, "name": m.get("name") or mid, "listing": m.get("listing") or "listed",
            "listing_label": _listing_state(m), "deleted": deleted,
            "version": WORDS["version_line"].format(v=m.get("version") or 1),
            "price": {"text": _price_text(cents), "label": _usd(cents) if cents else WORDS["free"],
                      "field": WORDS["price_label"], "hint": WORDS["price_hint"], "save": WORDS["save_price"],
                      "sales": None if sales_open else WORDS["sales_closed"], "cents": cents},
            "text": {"short": m.get("short") or "", "long": m.get("long") or "", "short_label": WORDS["short_label"],
                     "long_label": WORDS["long_label"], "save": WORDS["save_text"], "summary": summary,
                     "edit": WORDS["edit_card"]},
            "image": {"url": f"api/markets/{quote(mid, safe='')}/image?v={sha[:12]}" if _SHA.fullmatch(sha) or
                      re.fullmatch(r"[0-9a-f]{12,64}", sha) else None, "upload": WORDS["image_upload"],
                      "remove": WORDS["image_remove"], "hint": WORDS["image_hint"], "accept":
                          "image/png,image/jpeg,image/webp", "max_bytes": IMAGE_MAX},
            "versions": _versions_view(m.get("versions"), m.get("access") == "private"), "versions_label": WORDS["versions"], "in_review": _review_rows(m.get("in_review")),
            "sales": sales, "rating": rating, "installs": WORDS["installs"].format(n=int(m.get("installs") or 0)),
            "outcomes": out_v,
            "reconcile": {"label": WORDS["reconcile"], "tip": WORDS["reconcile_tip"], "refusal": rec_refusal},
            "business": {"id": biz["id"], "name": biz["name"]} if biz else None,
            "actions": _actions(m), "terms": {"label": terms_label(None, pct=STORE_FEE_PCT)},
            "reviews_label": WORDS["reviews"], "editable": not deleted,
            "access_label": WORDS["access_line"].get(m.get("access")) if m.get("access") in ACCESS else None,
            **_links(mid, m.get("permalink")),
            **({"price_v2": _price_v2(m, pr, detail), "earned": _earned_line(m, pr),
                "family": WORDS["family_line"].format(size=int(_int((m.get("family") or {}).get("size")) or 1),
                                                      holders=int(_int((m.get("family") or {}).get("holders")) or 0))
                if isinstance(m.get("family"), dict) and ((_int(m["family"].get("size")) or 1) > 1 or
                                                          (_int(m["family"].get("holders")) or 0) > 0) else None}
               if pr is not None and ("price_mode" in m or "is_root" in m) else {})}


def _subs_view(rows: Any) -> list[dict]:
    out = []
    for s in rows if isinstance(rows, list) else []:
        if not isinstance(s, dict):
            continue
        st = str(s.get("status") or "")
        if st == "saved" or (st == "approved" and s.get("access") == "private"):
            st = "saved"
        out.append({"at": s.get("created_at"), "name": s.get("name") or s.get("market_id") or "",
                    "status": WORDS["sub_status"].get(st, st), "version": f"v{s['version']}" if _int(s.get("version"))
                    else "—", "note": "" if st == "saved" else str(s.get("review_note") or "")[:600],
                    "card_id": s.get("card_id"), **_links(s.get("card_id"), s.get("permalink"))})
    return out


def view_mine() -> dict:
    out: dict[str, Any] = {"title": WORDS["mine_title"], "sub": WORDS["mine_sub"], "available": True,
                           "detail": None, "markets": [], "none": WORDS["mine_none"]}
    byom = db.q("SELECT id, name, created_at, submission_status FROM byom_markets ORDER BY created_at DESC")
    out["byom"] = {"title": WORDS["byom_title"], "none": WORDS["byom_none"], "head": WORDS["byom_head"],
                   "claim": WORDS["byom_claim"], "claim_tip": WORDS["byom_claim_tip"],
                   "rows": [{"id": r["id"], "name": r["name"], "at": r["created_at"],
                             "submission": r["submission_status"] or WORDS["not_submitted"]} for r in byom]}
    if not hub_store.key():
        out.update(available=False, detail=WORDS["mine_no_key"])
        return out
    subs, why = _hub_get("/v1/markets/submissions")
    rows = (subs or {}).get("submissions") if isinstance(subs, dict) else None
    if isinstance(rows, list):
        sync_submissions(rows)
    out["submissions"] = {"title": WORDS["subs_title"], "none": WORDS["subs_none"] if subs else why or
                          WORDS["mine_down"], "head": WORDS["subs_head"], "rows": _subs_view(rows)}
    out["group_prices"] = _gp_view(
        [(str(r.get("name") or r.get("card_id") or r.get("market_id") or ""), x)
         for r in rows if isinstance(r, dict) and r.get("status") in ("approved", "saved")
         for x in _gp_waiting(_gp_asked(r.get("group_price_confirmations")))][:GROUPS_MAX * 5],
        WORDS["gp_title"]) if isinstance(rows, list) else None
    roy, _ = _hub_get("/v1/royalties")
    ev = (roy or {}).get("events") if isinstance(roy, dict) else None
    out["royalties"] = {"title": WORDS["roy_title"], "none": WORDS["roy_none"], "head": WORDS["roy_head"],
                        "total": WORDS["roy_total"].format(points=f"{float((roy or {}).get('total_points') or 0):,.2f}")
                        if ev else None,
                        "rows": [{"at": e.get("ts"), "market": e.get("market_id"), "event": e.get("kind"),
                                  "points": e.get("points")} for e in ev or [] if isinstance(e, dict)]}
    if not store_on():
        out["detail"] = WORDS["mine_no_store"]
        return out
    mine, why = _hub_get("/v1/markets/mine")
    if mine is None:
        out["detail"] = why or WORDS["mine_down"]
        return out
    sales_open = bool(mine.get("sales_open"))
    pct = mine.get("store_fee_pct") if isinstance(mine.get("store_fee_pct"), (int, float)) else STORE_FEE_PCT
    t = mine.get("totals") or {}
    gross, fee = int(t.get("gross_cents") or 0), int(t.get("fee_cents") or 0)
    out["username"] = WORDS["as_user"].format(username=mine["username"]) if isinstance(mine.get("username"), str) \
        and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", mine["username"]) else None
    out["totals"] = {"line": WORDS["totals"].format(count=int(t.get("count") or 0), gross=_usd(gross),
                                                     pct=f"{float(pct):g}", fee=_usd(fee),
                                                     seller=_usd(t.get("seller_cents") or gross - fee),
                                                     owed=_usd(t.get("owed_cents"))),
                     "payouts": WORDS["payouts"], "sales": None if sales_open else WORDS["sales_closed_mine"]}
    pr = pricing()
    rows = [m for m in mine.get("markets") or [] if isinstance(m, dict) and isinstance(m.get("id"), str)]
    details: dict[str, dict | None] = {}
    if pr is not None:
        for m in [x for x in rows if x.get("is_root") is True and x.get("listing") != "deleted"][:DETAILS_MAX]:
            details[m["id"]] = _price_detail(m["id"])
        e = mine.get("earned") if isinstance(mine.get("earned"), dict) else None
        if e is not None:
            hw = e.get("words") if isinstance(e.get("words"), str) and e["words"].strip() else None
            credits = e.get("credits") if isinstance(e.get("credits"), (int, float)) else 0
            out["totals"]["earned"] = " ".join(hw.split())[:400] if hw else \
                words()["earned_total"].format(credits=f"{float(credits):,.2f}", seller=_seller_pct(pr))
            split = _earned_split(e)
            if split:
                out["totals"]["earned_split"] = split
    out["markets"] = [_market_view(m, sales_open, pr, details.get(m["id"])) for m in rows]
    return out


def _hub_change(method: str, path: str, **kw) -> dict:
    """A My-markets change at the hub; HTTPException with the app's words when refused."""
    from . import appstore
    try:
        return hub_store.json_of(hub_store.call(method, path, timeout=30, **kw))
    except hub_store.HubError as e:
        d = (e.data or {}).get("detail") if isinstance(e.data, dict) else None
        extra = [str(x)[:300] for x in (d.get("errors") or [])][:10] if isinstance(d, dict) and e.code == "invalid" \
            else []
        raise HTTPException(409 if e.status == 401 else e.status if 400 <= e.status < 500 else 502,
                            {"errors": [appstore.hub_words(e), *extra], "code": e.code}) from None
    except hub_store.HubDown as e:
        raise HTTPException(503, {"errors": [appstore.hub_words(e)], "code": "hub_down"}) from None


def _refresh(mid: str) -> None:
    from . import appstore
    try:
        appstore.fresh_entry(mid)
    except Exception:
        pass


def patch_card(mid: str, body: dict) -> dict:
    """PATCH /api/mymarkets/{mid}: the card's text and/or price, at once."""
    from . import secretscan
    errs, req = [], {}
    if "short" in body:
        s = " ".join(str(body.get("short") or "").split())
        if not s or len(s) > SHORT_MAX:
            errs.append(f"The card line: 1 to {SHORT_MAX} characters.")
        req["short"] = s
    if "long" in body:
        lng = str(body.get("long") or "").strip()
        if len(lng) > LONG_MAX:
            errs.append(f"The card text: at most {LONG_MAX:,} characters.")
        req["long"] = lng
    values = None
    for k in ("short", "long"):
        if req.get(k):
            values = secretscan.own_values() if values is None else values
            w = secretscan.refusal(req[k], "the card's text", values=values)
            if w:
                errs.append(w)
    price_req = None
    pr = pricing() if "price_mode" in body else None
    if "price_mode" in body and pr is not None:
        m = _entry(mid)
        if _family(m)[1] if m else False:
            _hub_change("PATCH", f"/v1/markets/{quote(mid, safe='')}/price", json={"mode": "dynamic"})
            raise HTTPException(409, {"errors": [WORDS["price_inherited"].format(name=(m or {}).get("name") or mid)],
                                      "code": "price_inherited"})
        mode = body.get("price_mode")
        if mode not in MODES:
            errs.append(WORDS["bad_mode"])
        else:
            price_req = {"mode": mode}
            if mode == "manual":
                cents = parse_price_v2(body.get("price"), pr)
                if cents is None:
                    errs.append(WORDS["bad_price_v2"].format(min=_usd(pr["min_cents"]), max=_usd(pr["max_cents"])))
                else:
                    price_req["price_cents"] = cents
                if body.get("terms") is True:
                    price_req["terms_version"] = terms_version()
                elif body.get("terms_needed", True) is not False:
                    errs.append(WORDS["terms_needed"])
    elif "price" in body:
        cents = parse_price(body.get("price"))
        if cents is None:
            errs.append(WORDS["bad_price"])
        else:
            req["price_cents"] = cents
            if cents:
                if body.get("terms") is not True:
                    errs.append(WORDS["terms"])
                req["terms_version"] = terms_version()
    if errs:
        raise HTTPException(422, {"errors": errs})
    if not req and price_req is None:
        raise HTTPException(422, {"errors": ["Nothing to change."]})
    if req:
        _hub_change("PATCH", f"/v1/markets/{quote(mid, safe='')}", json=req)
    if price_req is not None:
        _hub_change("PATCH", f"/v1/markets/{quote(mid, safe='')}/price", json=price_req)
    _refresh(mid)
    return {"ok": True, "said": WORDS["saved"], **view_mine()}


def listing_action(mid: str, action: str) -> dict:
    if action not in ("unlist", "relist", "delete"):
        raise HTTPException(422, {"errors": ["action: unlist, relist or delete"]})
    result = _hub_change("POST", f"/v1/markets/{quote(mid, safe='')}/listing", json={"action": action})
    _refresh(mid)
    publication = result.get("publication")
    if isinstance(publication, dict):
        return {"ok": publication.get("status") == "approved", "publication": publication,
                "said": str(publication.get("note") or result.get("note") or WORDS["st_submitted"])[:2000],
                **view_mine()}
    return {"ok": True, "said": WORDS["listing_done"][action], **view_mine()}


def put_card_image(mid: str, raw: bytes) -> dict:
    try:
        _, ctype = check_image(raw)
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    _hub_change("PUT", f"/v1/markets/{quote(mid, safe='')}/image", content=raw, headers={"Content-Type": ctype})
    _refresh(mid)
    return {"ok": True, "said": WORDS["image_saved"], **view_mine()}


def delete_card_image(mid: str) -> dict:
    _hub_change("DELETE", f"/v1/markets/{quote(mid, safe='')}/image")
    _refresh(mid)
    return {"ok": True, "said": WORDS["image_removed"], **view_mine()}


def reviews(mid: str) -> dict:
    data, why = _hub_get(f"/v1/markets/{quote(mid, safe='')}/reviews", params={"limit": 50})
    rows = (data or {}).get("reviews") if isinstance(data, dict) else None
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or not _int(r.get("stars")):
            continue
        n = max(1, min(5, int(r["stars"])))
        by = r.get("by") if isinstance(r.get("by"), str) and re.fullmatch(r"@[a-z0-9][a-z0-9_-]{0,31}", r["by"]) \
            else None
        out.append({"stars": "★" * n + "☆" * (5 - n), "text": str(r.get("review") or "")[:1000],
                    "at": str(r.get("at") or ""), "by": WORDS["review_by"].format(by=by or WORDS["review_anon"])})
    return {"title": WORDS["reviews"], "reviews": out, "none": WORDS["reviews_none"] if data is not None else why}



TRADE_COLS = ("trade_ref", "version", "session_day", "status", "capital", "expected_profit", "realized_pnl", "model",
              "practice", "received_day", "lines")
LINE_COLS = ("trade_ref", "key", "qty", "unit_cost", "unit_price", "expected_profit", "realized_pnl")


_SAFE_KEY = re.compile(r"[A-Za-z0-9._:/@+#=-]{1,120}")
_SAFE_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _safe_ref(v: Any) -> str:
    return v if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{32}", v) else "-"


def _cell(col: str, v: Any) -> Any:
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v
    t = str(v)
    if col in ("session_day", "received_day"):
        return t if _SAFE_DAY.fullmatch(t) else ""
    if col == "status":
        return t if t in ("settled", "closed") else ""
    if _SAFE_KEY.fullmatch(t):
        return t
    return "h:" + hashlib.sha256(t.encode()).hexdigest()[:16]


def download_outcomes(b: dict, mid: str) -> dict:
    """Every buyers' row of card `mid` into the business's research/ (paged with the hub's cursor, written as it comes — never all in memory): {rows, lines, totals}."""
    research = pathlib.Path(b["folder"]) / "research"
    research.mkdir(parents=True, exist_ok=True)
    tpath, lpath, jpath = (research / "buyer_outcomes.csv", research / "buyer_outcome_lines.csv",
                           research / "buyer_outcomes.json")
    ttmp, ltmp = tpath.with_suffix(".csv.part"), lpath.with_suffix(".csv.part")
    rows = lines = 0
    totals: dict = {}
    after = ""
    with open(ttmp, "w", newline="") as tf, open(ltmp, "w", newline="") as lf:
        tw, lw = csv.writer(tf), csv.writer(lf)
        tw.writerow(TRADE_COLS)
        lw.writerow(LINE_COLS)
        for _ in range(OUTCOMES_PAGES_MAX):
            params = {"limit": OUTCOMES_PAGE, **({"after": after} if after else {})}
            page = hub_store.json_of(hub_store.call("GET", f"/v1/markets/{quote(mid, safe='')}/outcomes",
                                                    params=params, timeout=60))
            totals = page.get("totals") if isinstance(page.get("totals"), dict) else totals
            for r in page.get("rows") or []:
                if not isinstance(r, dict):
                    continue
                ln = r.get("lines") if isinstance(r.get("lines"), list) else []
                ref = _safe_ref(r.get("trade_ref"))
                tw.writerow([_cell(c, r.get(c)) if c not in ("lines", "trade_ref") else len(ln) if c == "lines"
                             else ref for c in TRADE_COLS])
                for x in ln:
                    if isinstance(x, dict):
                        lw.writerow([ref] + [_cell(c, x.get(c)) for c in LINE_COLS[1:]])
                        lines += 1
                rows += 1
            after = page.get("next") if isinstance(page.get("next"), str) else ""
            if not after:
                break
    os.replace(ttmp, tpath)
    os.replace(ltmp, lpath)
    jpath.write_text(json.dumps({"market_id": mid, "downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                 "rows": rows, "lines": lines, "totals": totals}, indent=1))
    return {"rows": rows, "lines": lines, "totals": totals}


def reconcile(mid: str, who: str) -> dict:
    """POST /api/mymarkets/{mid}/reconcile: the rows downloaded, then the reconcile robot queued."""
    from . import appstore, archive, orchestrator, prompts
    b = _publisher_business(mid)
    if not b:
        raise HTTPException(409, WORDS["reconcile_no_business"])
    archive.refuse_if_archived(b)
    if any(r["role"] == "outcomes_reconcile" for r in orchestrator.active_runs(b["id"], ("subtask",))):
        raise HTTPException(409, WORDS["reconcile_busy"])
    try:
        got = download_outcomes(b, mid)
    except (hub_store.HubError, hub_store.HubDown) as e:
        raise HTTPException(502 if isinstance(e, hub_store.HubDown) else 409, appstore.hub_words(e)) from None
    if not got["rows"]:
        raise HTTPException(409, WORDS["reconcile_none"])
    extra = (f"Market {mid}: {got['rows']:,} buyers' trades ({got['lines']:,} lines) are in "
             "research/buyer_outcomes.csv, research/buyer_outcome_lines.csv and research/buyer_outcomes.json "
             "(the hub's totals by version).")
    rid = orchestrator.queue_subtask(b, "outcomes_reconcile", WORDS["reconcile_title"],
                                     prompts.action_prompt("outcomes_reconcile", None, extra, by=caller.third_person(who)),
                                     member=caller.is_member(who))
    if not rid:
        raise HTTPException(409, WORDS["reconcile_busy"])
    events.system(b["id"], f"{who} asked the robot to reconcile buyers' trades of {mid} ({got['rows']} rows)")
    return {"ok": True, "run_id": rid, "business_id": b["id"],
            "said": WORDS["reconcile_said"].format(rows=f"{got['rows']:,}")}



def _when(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts)))
    except (TypeError, ValueError):
        return "—"


def review(b: dict, now: float, apply: bool) -> list[dict]:
    from . import pack_build
    out = []
    meta = b.get("meta") or {}
    it = meta.get("publish_intent")
    if isinstance(it, dict) and not it.get("used_at") and not it.get("expired_at") \
            and now - float(it.get("at") or 0) > INTENT_TTL_S and not active_publish(b["id"]):
        if apply:
            db.merge_meta(b["id"], publish_intent={**it, "expired_at": now})
        out.append({"check": "publish_intent_stale", "problem": WORDS["intent_problem"],
                    "evidence": WORDS["intent_evidence"].format(when=_when(it.get("at"))),
                    "fix": WORDS["intent_fix"] if apply else WORDS["intent_fix_report"], "applied": apply})
    s = pack_build.state(b["id"])
    open_ = fresh_intent(b, now)
    wants = bool(open_ and open_.get("pack") and s and s.get("intent_id") == open_.get("id"))
    if wants and s["status"] in pack_build.LIVE and not pack_build.alive(b["id"]) and \
            now - float(s.get("updated_at") or 0) > pack_build.STUCK_S:
        if apply and b["status"] != "archived":
            if s["status"] == "building":
                db.x("UPDATE market_packs SET status='queued' WHERE business_id=?", (b["id"],))
            pack_build.start(b, open_, fresh=False)
        out.append({"check": "data_pack_stuck", "problem": WORDS["pack_problem"],
                    "evidence": WORDS["pack_evidence"].format(status=s["status"], when=_when(s.get("updated_at"))),
                    "fix": WORDS["pack_fix"] if apply else WORDS["pack_fix_report"], "applied": apply})
    elif wants and s["status"] == "failed":
        out.append({"check": "data_pack_failed", "problem": WORDS["packfail_problem"],
                    "evidence": WORDS["packfail_evidence"].format(error=(s.get("error") or "")[:400]),
                    "fix": WORDS["packfail_fix"], "applied": False})
    pub = meta.get("publication")
    if isinstance(pub, dict) and pub.get("status") in ("submitted",) and now - float(pub.get("at") or now) > \
            REVIEW_LATE_S:
        out.append({"check": "submission_in_review", "problem": WORDS["review_problem"],
                    "evidence": WORDS["review_evidence"].format(id=pub.get("id"), when=_when(pub.get("at")),
                                                                status=pub.get("status")),
                    "fix": WORDS["review_fix"], "applied": False})
    return out


def screen(b: dict) -> dict:
    """screen.publishing: the publish card's words — the request, the data pack, the publication, the sharing."""
    from . import outcomes_share, pack_build
    it = (b.get("meta") or {}).get("publish_intent")
    pv = _publication_view(b)
    return {"intent": {"at": it.get("at"), "used": bool(it.get("used_at")), "expired": bool(it.get("expired_at")),
                       "summary": prompt_summary(it),
                       **({"requested_by": it["requested_by"]} if isinstance(it.get("requested_by"), dict) else {})}
            if isinstance(it, dict) else None,
            "pack": pack_build.view(b["id"]), "publication": pv,
            "running": bool(active_publish(b["id"])), "sharing": outcomes_share.screen(b)}



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _image_body(body: Any) -> bytes:
    import base64
    import binascii
    data = (body or {}).get("data") if isinstance(body, dict) else None
    if not isinstance(data, str) or not data:
        raise HTTPException(422, {"errors": [WORDS["img_type"]]})
    if len(data) > (IMAGE_MAX * 4) // 3 + 8:
        raise HTTPException(413, {"errors": [WORDS["img_big"]]})
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, {"errors": [WORDS["img_type"]]}) from None


@router.get("/api/businesses/{bid}/publish")
def get_publish(bid: str, request: Request):
    return view(_biz(bid), request)


@router.post("/api/businesses/{bid}/publish")
def post_publish(bid: str, body: dict = Body(default={}), request: Request = None):
    return start_publish(_biz(bid), body or {}, request)


@router.post("/api/businesses/{bid}/publish/image")
def post_publish_image(bid: str, body: dict = Body(default={}), request: Request = None):
    b = _biz(bid)
    _member_only(request)
    try:
        return save_image(b, _image_body(body))
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None


@router.get("/api/mymarkets")
def get_mine():
    return view_mine()


@router.patch("/api/mymarkets/{mid}")
def patch_mine(mid: str, body: dict = Body(default={}), request: Request = None):
    _member_only(request)
    return patch_card(mid, body or {})


@router.post("/api/mymarkets/{mid}/listing")
def post_listing(mid: str, body: dict = Body(default={}), request: Request = None):
    _member_only(request)
    return listing_action(mid, str((body or {}).get("action") or ""))


@router.put("/api/mymarkets/{mid}/image")
def put_mine_image(mid: str, body: dict = Body(default={}), request: Request = None):
    _member_only(request)
    return put_card_image(mid, _image_body(body))


@router.delete("/api/mymarkets/{mid}/image")
def delete_mine_image(mid: str, request: Request):
    _member_only(request)
    return delete_card_image(mid)


@router.get("/api/mymarkets/{mid}/reviews")
def get_reviews(mid: str):
    return reviews(mid)


@router.post("/api/mymarkets/{mid}/reconcile")
def post_reconcile(mid: str, request: Request):
    who = _member_only(request)
    return reconcile(mid, who)


def register_agent_commands() -> None:
    """No robot commands of its own: `hcb market check | publish` stay agent_api's handlers (they call robot_check / robot_publish)."""
