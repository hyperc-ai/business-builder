from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Request

from . import autopay, browser, connections, db, events, vault

router = APIRouter()

PAGE_WORDS = {
    "label": "Usable by",
    "tip": "Which businesses' robots may read this entry — tick several, or All businesses",
    "all": "All businesses",
    "all_hint": "including businesses you add later",
    "none": vault.SCOPE_WORDS["none"],
    "archived": "archived",
    "deleted": "a deleted business",
    "answers_label": "Robots may also ask for it as",
    "answers_ph": "e.g. ebay-api",
    "answers_hint": ("Other names its robots may use for it, comma-separated. A robot of a business ticked under "
                     "“Usable by” that asks for one of these names gets this entry — so each business can have its "
                     "own “ebay-api”."),
    "also": "also asked for as",
}
NAMES_SHOWN = 3
CHANGES_SHOWN = 3

CARD_WORDS = {
    "title": "Passwords & Keys",
    "sub": ("Which Vault entries this business's robots may use — the same “Usable by” as on the Passwords & Keys "
            "page, seen from this business. With several accounts (eBay accounts, business entities), switch on only "
            "this business's own."),
    "cols": ["May use", "Entry", "Kind", "Account", "Site"],
    "switch_tip": "Whether this business's robots may read “{e}” (its “Usable by” on the Passwords & Keys page)",
    "all_note": "all businesses",
    "all_tip": ("Usable by all businesses — switching it off here lists the other businesses by name instead (a "
                "business you add later won't get it until you tick it)"),
    "shared_note": "shared with you",
    "reads": "Its robots asking for “{a}” get “{e}”",
    "hidden": "Not read here: its robots get “{e}” when they ask for “{n}”",
    "twins": ("May use {n} {kind}s for {site}: {names} — the robots could take either (the automatic ones take the one "
              "saved with the market's own address, else “{first}”, the first by name). Switch off the one this business "
              "should not use."),
    "ambiguous": ("“{a}”: {names} both answer to it for this business, so its robots read neither — switch off one of "
                  "them."),
    "empty": "No entries in the Vault yet — robots add a checklist item when they need one.",
    "link": "Open Passwords & Keys",
    "only": ("“{biz}” is the only business that may use “{e}” — tick another one on the Passwords & Keys page first, "
             "or delete the entry there."),
    "only_all": ("“{e}” is usable by all businesses and “{biz}” is your only one — keep it, or delete the entry on the "
                 "Passwords & Keys page."),
    "on": "“{biz}” may use “{e}” now.",
    "off": "“{biz}” no longer uses “{e}”.",
    "short": " Its request stays open: “{e}” has not the right it asks for ({r}).",
    "same": "Nothing changed: “{biz}” {may} use “{e}”.",
    "frozen": (" It was usable by all businesses: it now lists the other {n} by name — a business you add later won't "
               "get it until you tick it."),
    "browser": (" {who}'s browser may still be signed in to {site} with the account it used before — sign out on its "
                "Browser tab if so; the robots log in with the entry it uses now."),
    "missing": "No Vault entry “{e}”.",
    "usable": "“{biz}” may use “{e}” now",
    "answers": ", and it answers to “{a}”",
}
CHANGE_WORDS = {
    "to": "{biz}'s robots asking for “{a}” now get “{now}”" + " (before: {before})",
    "gone": "{biz}'s robots asking for “{a}” now get nothing (before: {before}) — they will ask you for it",
    "before_none": "nothing",
    "more": "and {n} more",
}
DELETE_WORDS = {
    "itself": "“{a}” itself",
    "nothing": "nothing until you save one (they will ask you for it)",
    "line": "Robots of {biz} ask for “{a}” and get this entry; once it is deleted they get {after}.",
    "recipes": "The sign-in steps {names} use this entry — they stop working until you choose another entry there.",
}
SIGNIN_WORDS = {
    "card_warn": "Sign-in steps “{name}”: step {n} — {why}",
    "off_breaks": " The sign-in steps {names} can no longer use it for “{biz}”.",
}
WARNS_SHOWN = 3



def _businesses() -> list[dict]:
    """Every business, archived ones too — its id, name and status only (a page lists it for every save and view: never the whole rows, an install may have hundreds)."""
    try:
        return db.q("SELECT id, name, status FROM businesses ORDER BY created_at")
    except Exception:
        return []


def involves_aliases(names: list[str], rows: list[dict] | None = None) -> bool:
    """Whether a change of these entries can change what a name means for a business: one of them answers to other names, or another entry answers to one of them."""
    rows = db.q("SELECT name, answers_to FROM vault") if rows is None else rows
    want = {n for n in names if n}
    return any(vault.aliases_of(r) and (r["name"] in want or want & set(vault.aliases_of(r))) for r in rows)


def _names(bs: list[dict]) -> dict[str, str]:
    count: dict[str, int] = {}
    for b in bs:
        n = b.get("name") or b["id"]
        count[n] = count.get(n, 0) + 1
    return {b["id"]: (b.get("name") or b["id"]) + (f" (…{b['id'][-4:]})" if count[b.get("name") or b["id"]] > 1 else "")
            for b in bs}


def _is_archived(b: dict) -> bool:
    return str(b.get("status") or "") == "archived"


def scope_label(scope: str | None, bs: list[dict], nm: dict[str, str] | None = None) -> str:
    if vault.is_all(scope):
        return PAGE_WORDS["all"]
    by, nm = {b["id"]: b for b in bs}, (nm if nm is not None else _names(bs))
    names, gone = [], 0
    for x in vault.scope_ids(scope):
        b = by.get(x)
        if x == vault.BOT_SCOPE and not b:
            names.append(vault.BOT_LABEL)
            continue
        if not b:
            gone += 1
        else:
            names.append(nm[x] + (f" ({PAGE_WORDS['archived']})" if _is_archived(b) else ""))
    if gone:
        names.append(PAGE_WORDS["deleted"])
    if len(names) > NAMES_SHOWN + 1:
        return ", ".join(names[:NAMES_SHOWN]) + " " + CHANGE_WORDS["more"].format(n=len(names) - NAMES_SHOWN)
    return ", ".join(names)


def _live_ids(bs: list[dict]) -> list[str]:
    return [b["id"] for b in bs if not _is_archived(b)]


def snapshot(names: list[str], bs: list[dict] | None = None, rows: list[dict] | None = None) -> dict:
    bs = _businesses() if bs is None else bs
    rows = db.q("SELECT * FROM vault") if rows is None else rows
    out = {}
    for bid in _live_ids(bs):
        for n in dict.fromkeys(x for x in names if x and not x.startswith("__")):
            r = vault.resolve(n, bid, rows)
            out[(bid, n)] = r["row"]["name"] if r["row"] and vault._in_scope(r["row"], bid) else None
    return out


def changes(before: dict, after: dict, bs: list[dict] | None = None) -> list[str]:
    """The businesses whose robots now read another entry by a name another entry answers to (or did) — a change of account, in words."""
    bs = _businesses() if bs is None else bs
    nm = _names(bs)
    out = []
    for key in sorted(set(before) | set(after)):
        bid, a = key
        was, now = before.get(key), after.get(key)
        if was == now or (was in (None, a) and now in (None, a)):
            continue
        was_w = f"“{was}”" if was else CHANGE_WORDS["before_none"]
        biz = f"“{nm.get(bid, bid)}”"
        out.append(CHANGE_WORDS["to"].format(biz=biz, a=a, now=now, before=was_w) if now else
                   CHANGE_WORDS["gone"].format(biz=biz, a=a, before=was_w))
    if len(out) > CHANGES_SHOWN + 1:
        out = out[:CHANGES_SHOWN] + [CHANGE_WORDS["more"].format(n=len(out) - CHANGES_SHOWN)]
    return out


def said_changes(before: dict, after: dict, bs: list[dict] | None = None) -> str:
    c = changes(before, after, bs)
    return (" " + "; ".join(c) + ".") if c else ""


def _site(row: dict | None) -> str:
    return browser.site(browser.host_of((row or {}).get("url"))) if row and row.get("url") else ""


def browser_note(rows: list[dict | None], who: str) -> str:
    """For a login (with its site) whose use changed for a business: its browser may still be signed in as before."""
    sites = list(dict.fromkeys(_site(r) for r in rows if r and r.get("kind") == "login" and _site(r)))
    return CARD_WORDS["browser"].format(who=who, site=", ".join(sites)) if sites else ""


def delete_note(row: dict, bs: list[dict], rows: list[dict]) -> str:
    recipes = _recipes_using(row, rows)
    tail = DELETE_WORDS["recipes"].format(names=", ".join(f"“{r}”" for r in recipes)) if recipes else ""
    names = vault.aliases_of(row)
    if not names:
        return tail
    before = snapshot(names, bs, rows)
    after = snapshot(names, bs, [r for r in rows if r["name"] != row["name"]])
    nm = _names(bs)
    lines = []
    for (bid, a), was in before.items():
        if was != row["name"]:
            continue
        now = after.get((bid, a))
        lines.append(DELETE_WORDS["line"].format(
            biz=f"“{nm.get(bid, bid)}”", a=a,
            after=(DELETE_WORDS["itself"].format(a=a) if now == a else f"“{now}”") if now else DELETE_WORDS["nothing"]))
    if len(lines) > CHANGES_SHOWN + 1:
        lines = lines[:CHANGES_SHOWN] + [CHANGE_WORDS["more"].format(n=len(lines) - CHANGES_SHOWN)]
    return " ".join([*lines, *([tail] if tail else [])])



def _recipes_using(row: dict, rows: list[dict]) -> list[str]:
    """The sign-in steps whose steps name this entry — by its name or a name it answers to."""
    from . import signin
    names = {row["name"], *vault.aliases_of(row)}
    return sorted(r["name"] for r in rows if r.get("kind") == "signin" and r["name"] != row["name"]
                  and any(signin.uses_entry(r, n) for n in names))


def _scope_bids(scope: str | None, bs: list[dict]) -> list[str]:
    live = _live_ids(bs)
    return live if vault.is_all(scope) else [x for x in vault.scope_ids(scope) if x in set(live)]


def _bad_steps(row: dict, bids: list[str], rows: list[dict], ok: tuple = ()) -> list[tuple[str, dict]]:
    """[(business id, step)] of each step not in `ok` (default: ok/session) for each business."""
    from . import signin
    ok = ok or signin.OK_STATES
    out = []
    for bid in bids:
        for s in signin.steps_for(row, bid, rows)["steps"]:
            if s["state"] not in ok:
                out.append((bid, s))
    return out


def _signin_changed() -> None:
    """Sign-in steps' attempts (signin.vault_changed): beside each autopay.vault_changed."""
    try:
        from . import signin
        signin.vault_changed()
    except Exception:
        pass


def check_signin_scope(name: str, spec: dict | None, scope: str, url: str = "") -> None:
    from . import browser_logins, signin
    bs = _businesses()
    rows = [r for r in db.q("SELECT * FROM vault") if r["name"] != name]
    row = {"name": name, "kind": "signin", "url": url, "spec": spec or {}, "scope": scope}
    nm = _names(bs)
    for bid, s in _bad_steps(row, _scope_bids(scope, bs), rows, signin.SCOPE_OK_STATES):
        biz = nm.get(bid, bid)
        label = browser_logins.label_of(signin.recipe_site(url)) or name
        if s["state"] == "bot only":
            raise ValueError(signin.words("scope_bot_only", label=label[:1].upper() + label[1:], n=s["n"],
                                          entry=s["entry"] or signin.step_name(s), biz=biz))
        why ="" if s["state"] == "other scope" else f" ({signin.state_words(s, biz)})"
        raise ValueError(signin.words("scope_refused", label=label[:1].upper() + label[1:], n=s["n"],
                                      entry=s["entry"] or signin.step_name(s), biz=biz, why=why))


def signin_words(row: dict, bs: list[dict], rows: list[dict]) -> dict:
    from . import signin
    nm = _names(bs)
    warns: list[str] = []
    gate = False
    for bid, s in _bad_steps(row, _scope_bids(row.get("scope"), bs), rows):
        if s["state"] == "gate":
            gate = True
            continue
        w = signin.words("steps_warn", n=s["n"], entry=s["entry"] or signin.step_name(s), biz=nm.get(bid, bid),
                         why=signin.state_words(s, nm.get(bid, bid)))
        if w not in warns:
            warns.append(w)
    if len(warns) > WARNS_SHOWN + 1:
        warns = warns[:WARNS_SHOWN] + [signin.words("steps_warn_more", n=len(warns) - WARNS_SHOWN)]
    if gate:
        warns.append(signin.WORDS["google_gate"])
    return {"steps_label": signin.steps_label(row), "steps_warn": " ".join(warns)}


def page_words(entries: list[dict]) -> dict:
    bs = _businesses()
    listed = {x for e in entries for x in vault.scope_ids(e.get("scope"))}
    nm = _names(bs)
    options = [{"id": b["id"], "label": nm[b["id"]], "archived": _is_archived(b),
                "note": PAGE_WORDS["archived"] if _is_archived(b) else ""}
               for b in bs if not _is_archived(b) or b["id"] in listed]
    if vault.BOT_SCOPE in listed and not any(o["id"] == vault.BOT_SCOPE for o in options):
        options.append({"id": vault.BOT_SCOPE, "label": vault.BOT_LABEL, "archived": False, "note": "", "bot": True})
    try:
        rows = db.q("SELECT * FROM vault")
    except Exception:
        rows = []
    by = {r["name"]: r for r in rows}
    for e in entries:
        e["usable_by"] = scope_label(e.get("scope"), bs, nm)
        e["scope_ids"] = vault.scope_ids(e.get("scope"))
        e["answers_label"] = (f"{PAGE_WORDS['also']} " + ", ".join(f"“{a}”" for a in e.get("answers_to") or [])
                              if e.get("answers_to") else "")
        e["delete_note"] = delete_note(by[e["name"]], bs, rows) if e["name"] in by else ""
        h = browser.host_of(e.get("url")) if e.get("url") else ""
        e["site"] = browser.site(h) if h else ""
        if e.get("kind") == "signin" and e["name"] in by:
            try:
                e.update(signin_words(by[e["name"]], bs, rows))
            except Exception:
                e.update(steps_label="", steps_warn="")
    return {**PAGE_WORDS, "options": options}


def check_new_ids(name: str, scope: str) -> None:
    if vault.is_all(scope):
        return
    old = db.q1("SELECT scope FROM vault WHERE name=?", (name,))
    had = set(vault.scope_ids(old["scope"])) if old else set()
    ids = vault.scope_ids(scope)
    known = {x for x in ids if x == vault.BOT_SCOPE or db.business(x)}
    if any(x not in known and x not in had for x in ids):
        raise ValueError(vault.SCOPE_WORDS["bad"])
    if not known:
        raise ValueError(f"Tick who may use “{name}” — the businesses it was saved for no longer exist.")



def business_view(b: dict) -> dict:
    bid = b["id"]
    rows = [r for r in db.q("SELECT * FROM vault ORDER BY name") if not r["name"].startswith("__")]
    used = {e["name"] for e in vault.list_entries(business_id=bid)}
    kinds = {k["key"]: k["label"] for k in vault.KIND_CHOICES} | {k: vault.KIND_WORDS[k] for k in vault.APP_KINDS}
    entries = []
    for r in rows:
        r_public = vault._public(r)
        mine = vault._in_scope(r, bid)
        note = ""
        if mine and r["name"] not in used:
            got = vault.resolve(r["name"], bid, rows)
            if got["via"] == "alias":
                note = CARD_WORDS["hidden"].format(e=got["name"], n=r["name"])
        reads = [CARD_WORDS["reads"].format(a=a, e=r["name"]) for a in r_public["answers_to"]
                 if mine and r["name"] in used and vault.resolve(a, bid, rows)["name"] == r["name"]]
        entries.append({
            "name": r["name"], "kind": r["kind"], "kind_label": kinds.get(r["kind"], r["kind"]),
            "username": r.get("username") or "", "site": browser.host_of(r.get("url")),
            "may_use": mine, "used": r["name"] in used, "all": vault.is_all(r["scope"]),
            "shared": vault.is_shared(r), "note": note, "reads": reads,
            "tip": CARD_WORDS["switch_tip"].format(e=r["name"]) + (f" — {CARD_WORDS['all_tip']}"
                                                                    if vault.is_all(r["scope"]) else ""),
            "badge": CARD_WORDS["all_note"] if vault.is_all(r["scope"]) else
            CARD_WORDS["shared_note"] if vault.is_shared(r) else ""})
    entries.sort(key=lambda e: (not e["may_use"], _site({"url": e["site"]}) or "~", e["name"]))
    warnings = []
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        if r["name"] in used and r["kind"] in ("login", "code") and _site(r):
            groups.setdefault((_site(r), r["kind"]), []).append(r)
    for (site, kind), rs in sorted(groups.items()):
        if len(rs) > 1:
            names = sorted(x["name"] for x in rs)
            warnings.append(CARD_WORDS["twins"].format(n=len(rs), kind=kinds.get(kind, kind), site=site,
                                                       names=", ".join(f"“{x}”" for x in names), first=names[0]))
    seen = set()
    for r in rows:
        for a in vault.aliases_of(r):
            if a in seen or not vault._in_scope(r, bid):
                continue
            seen.add(a)
            got = vault.resolve(a, bid, rows)
            if got["via"] == "ambiguous":
                warnings.append(CARD_WORDS["ambiguous"].format(a=a, names=", ".join(f"“{c}”" for c in got["candidates"])))
    try:
        from . import signin
        for r in rows:
            if r.get("kind") == "signin" and r["name"] in used:
                for _, s in _bad_steps(r, [bid], rows):
                    warnings.append(SIGNIN_WORDS["card_warn"].format(name=r["name"], n=s["n"],
                                                                     why=signin.state_words(s, b.get("name") or bid)))
    except Exception:
        pass
    return {"title": CARD_WORDS["title"], "sub": CARD_WORDS["sub"], "cols": CARD_WORDS["cols"], "entries": entries,
            "warnings": warnings, "empty": CARD_WORDS["empty"] if not entries else "",
            "link": {"label": CARD_WORDS["link"], "url": "#/vault"}}


def set_may_use(b: dict, name: str, on: bool) -> dict:
    bid, biz = b["id"], b.get("name") or b["id"]
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,)) if name and not name.startswith("__") else None
    if not row:
        raise LookupError(CARD_WORDS["missing"].format(e=name))
    bs = _businesses()
    names = [name, *vault.aliases_of(row)]
    moves = involves_aliases(names)
    before = snapshot(names, bs) if moves else {}
    broken_before = _recipe_steps_ok(row, bid) if not on else set()
    scope, ids, frozen = row["scope"], vault.scope_ids(row["scope"]), 0
    if on and not vault._in_scope(row, bid):
        vault.set_scope(name, [*ids, bid])
    elif not on and vault.is_all(scope):
        others = [x["id"] for x in bs if x["id"] != bid]
        if not others:
            raise ValueError(CARD_WORDS["only_all"].format(e=name, biz=biz))
        vault.set_scope(name, [*others, vault.BOT_SCOPE])
        frozen = len(others)
    elif not on and bid in ids:
        rest = [x for x in ids if x != bid]
        if not rest:
            raise ValueError(CARD_WORDS["only"].format(e=name, biz=biz))
        vault.set_scope(name, rest)
    else:
        return {"said": CARD_WORDS["same"].format(biz=biz, e=name, may="may" if on else "does not"), "fulfilled": []}
    after = snapshot(names, bs) if moves else {}
    done = []
    if on:
        from . import app as _app
        done = vault.fulfil(name, business_id=bid, answer_fn=_app._answer_task)
    autopay.vault_changed()
    _signin_changed()
    events.state(bid, "portfolios")
    events.state(bid, "market")
    said = (CARD_WORDS["on" if on else "off"].format(biz=biz, e=name)
            + (CARD_WORDS["frozen"].format(n=frozen) if frozen else "")
            + said_changes(before, after, bs) + browser_note([row], f"“{biz}”"))
    if broken_before:
        broken = sorted(broken_before - _recipe_steps_ok(row, bid))
        if broken:
            said += SIGNIN_WORDS["off_breaks"].format(names=", ".join(f"“{n}”" for n in broken), biz=biz)
    said += _robot_words(done)
    return {"said": said, "fulfilled": [{"id": d["id"], "list": d["list"], "business_id": d["business_id"]}
                                        for d in done]}


def _recipe_steps_ok(row: dict, bid: str) -> set[str]:
    """The sign-in steps business `bid` may use whose steps naming this entry (or a name it answers to) are all usable by it now — set_may_use compares before and after a switch-off."""
    from . import signin
    rows = db.q("SELECT * FROM vault")
    names = {row["name"], *vault.aliases_of(row)}
    out = set()
    for r in signin._usable(bid, rows):
        steps = [s for s in signin.steps_for(r, bid, rows)["steps"] if s["entry"] in names]
        if steps and all(s["state"] in signin.OK_STATES for s in steps):
            out.add(r["name"])
    return out


def _robot_words(done: list[dict]) -> str:
    w = vault.saved_words(done) if done else ""
    return (" " + w.split(" — ", 1)[1][:1].upper() + w.split(" — ", 1)[1][1:] + ".") if " — " in w else ""


def make_usable(name: str, bid: str, alias: str | None = None) -> dict:
    b = db.business(bid) if bid else None
    if not b:
        raise LookupError("No such business.")
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,)) if name and not name.startswith("__") else None
    if not row:
        raise LookupError(CARD_WORDS["missing"].format(e=name))
    bs = _businesses()
    names = [name, *vault.aliases_of(row), *([alias] if alias else [])]
    before = snapshot(names, bs)
    asked, short = (alias or "").strip() or name, ""
    if row["kind"] == "connection":
        from . import connection_ask
        short = connection_ask.short(name, bid, asked)
    alias = None if short else alias
    e = vault.extend(name, business_id=bid, alias=(alias or "").strip() or None)
    from . import app as _app
    done = vault.fulfil(name, business_id=bid, answer_fn=_app._answer_task,
                        chosen=asked)
    autopay.vault_changed()
    _signin_changed()
    events.state(bid, "portfolios")
    events.state(bid, "market")
    after = snapshot(names, bs)
    said = (CARD_WORDS["usable"].format(biz=b["name"], e=name) + (CARD_WORDS["answers"].format(a=alias) if alias else "")
            + "." + (CARD_WORDS["short"].format(e=name, r=short) if short else "") + _robot_words(done) + said_changes(before, after, bs) + browser_note([row], f"“{b['name']}”"))
    return {**(e or {}), "fulfilled": [{"id": d["id"], "list": d["list"], "business_id": d["business_id"]}
                                       for d in done], "said": said}



def _member(request: Request | None) -> None:
    from . import app as _app
    _app._refuse_agent_credentials(request)


@router.get("/api/vault-business/{bid}")
def get_business(bid: str, request: Request = None) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "No such business.")
    return business_view(b)


@router.post("/api/vault-business/{bid}")
def post_business(bid: str, body: dict = Body(...), request: Request = None) -> dict:
    _member(request)
    connections.owner_only(body.get("entry"), request)
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "No such business.")
    if not isinstance(body.get("on"), bool) or not isinstance(body.get("entry"), str):
        raise HTTPException(422, "entry: the entry's name; on: true | false")
    try:
        out = set_may_use(b, body["entry"], body["on"])
    except LookupError as e:
        raise HTTPException(404, str(e).strip("'\""))
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {**out, "view": business_view(db.business(bid) or b)}


@router.post("/api/vault/{name}/usable")
def post_usable(name: str, body: dict = Body(...), request: Request = None) -> dict:
    _member(request)
    connections.owner_only(name, request)
    alias = body.get("alias")
    if alias is not None and not isinstance(alias, str):
        raise HTTPException(422, "alias: the name the robot asked for")
    try:
        return make_usable(name, str(body.get("business_id") or ""), alias)
    except LookupError as e:
        raise HTTPException(404, str(e).strip("'\""))
    except ValueError as e:
        raise HTTPException(422, str(e))

