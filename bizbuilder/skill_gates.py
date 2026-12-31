from __future__ import annotations

import itertools
import re

GATES = ("v3", "access")
_BLOCK = re.compile(rb"^<!-- hcb:if (\w+) -->\n(.*?)^<!-- hcb:end \1 -->\n", re.S | re.M)


SWAPS: dict[str, tuple[tuple[str, str], ...]] = {"access": (
    ("""  - `hcb vault request NAME --kind api_key|login|totp --why "what it is for; where on the site to create it
    (Account → API → New key)" --url SIGNUP` when you can work on meanwhile. The member's checklist item opens
    Passwords & Keys with it filled in; it closes itself when they save it.
  - `hcb ask "To place orders I need your DMarket trading API key." --vault DMARKET_API_KEY --kind api_key --url
    https://dmarket.com/account/api`, then `hcb blocked --reason need_user`, when nothing useful can go on
    without it. Saving the entry answers and resumes you; the member may also answer "I don't have one —
    continue without it".
""", """  - A website's key for programs: `hcb connect request SITE --why "what you do there"`. The app gets and renews
    it (`skills/connections.md`); never send the member to a developer page.
  - A login or another secret, when you can work on meanwhile: `hcb vault request NAME --kind login|totp|api_key
    --why "what it is for" --url https://SITE`. The member's checklist item opens Passwords & Keys with it filled
    in; it closes itself when they save it.
  - `hcb ask "I need your DMarket login." --vault dmarket-login --kind login --url https://dmarket.com`, then `hcb
    blocked --reason need_user`, when nothing useful can go on without it. Saving the entry answers and resumes
    you; the member may also answer "I don't have one — continue without it".
"""),
    (""" A key pair (public + secret) is ONE entry — say in `--why` that the
  public key goes into Username / login.
- Already in `hcb vault list` → no request: use it (asking for it creates nothing). Refused or expired → ask
  for a new value with `--replace` (`hcb ask "…" --vault NAME --replace`, or `hcb vault request NAME --replace
  --why "…"`): met only when the member saves it again. Only this business's entries are listed (one of
  another business: request it anyway).""", """
- Already in `hcb vault list` → no request: use it (asking for it creates nothing). Refused or expired: kind
  `connection` → `hcb connect refused NAME --why "…"`; any other → ask for a new value with `--replace` (`hcb ask
  "…" --vault NAME --replace`, or `hcb vault request NAME --replace --why "…"`), met only when it is saved again.
  Only this business's entries are listed (one of another business: request it anyway)."""),
    ("""- **a login or an API key**: `hcb ask "…" --vault NAME --kind login|api_key --url <its sign-up page>`. The member
  saves it on the Passwords & Keys page, and that answers you. Never ask for a password or a key in the question's
  text. An entry already saved and usable here needs no question (`hcb vault list`).
""", """- **a key for its interface**: `hcb connect request SITE --vault NAME --why "…"`. With the member's yes the app gets it
  and renews it (`skills/connections.md`).
- **a login**: `hcb ask "…" --vault NAME --kind login --url <its sign-in page>`. The member saves it on the Passwords &
  Keys page, and that answers you. Never ask for a password or a key in the question's text.
- An entry already saved and usable here needs neither (`hcb vault list`).
"""),
    ("""- Need an account or key → check `hcb vault list`, then ONE `hcb vault request NAME --kind api_key|login --why
  "what for; where on the site to create it" --url SIGNUP_URL` (that IS the member's checklist item: its button
  opens the app's Passwords & Keys page, where they enter it; add no other item for it). Never ask for a key or a password
  in `hcb ask` text or a note. Use `hcb vault get NAME` / `hcb browser type … --vault NAME` once it exists; a
  stored key the source refuses (401, expired) → `hcb vault request NAME --replace --why "…"` (a new value), and
  mark that source needs_credentials meanwhile.""", """- Need a source's key → check `hcb vault list`, then ONE `hcb connect request SITE --why "what you read there"`: the
  app gets it and renews it (`skills/connections.md`). Need a login → ONE `hcb vault request NAME --kind login --why
  "what for" --url https://SITE` (that IS the member's checklist item: its button opens the app's Passwords & Keys page;
  add no other item for it). Never ask for a key or a password in `hcb ask` text or a note. A collector reads the key at
  every run (`hcb vault get NAME`), for it changes; a page: `hcb browser type … --vault NAME`. One the source refuses
  (401, expired) → kind `connection`: `hcb connect refused NAME --why "…"`, any other: `hcb vault request NAME --replace
  --why "…"` (a new value); mark that source needs_credentials meanwhile."""),
    ("""A key or a login the member must give you is never a checklist item:
`hcb vault request NAME --kind …` is that item (its button opens the Passwords & Keys page; `skills/browser-and-vault.md`).
""", """A login the member must give you is never a checklist item:
`hcb vault request NAME --kind login` is that item (its button opens the Passwords & Keys page; `skills/browser-and-vault.md`).
A key for a site's interface is no task of theirs: `hcb connect request SITE --why "…"` (`skills/connections.md`).
"""),
    ("""positions/orders API (credentials via `hcb vault get` or the workspace identity file) and reports EVERY position
""", """positions/orders API (credentials via `hcb vault get` at every run, or the workspace identity file) and reports EVERY position
"""),
    ("""(`hcb_exit.vault(NAME)` — a venue's key, never printed)""",
     """(`hcb_exit.vault(NAME)` — a venue's key, never printed; read it in every act(), never once at the start: a key the
app keeps changes, `skills/connections.md`)"""),
    ("""- Missing entry: `hcb vault request ebay-seller --why "…"` once. The app adds the steps.
""", """- Missing entry, eBay or Etsy: `hcb connect request ebay.com --vault ebay-seller --why "…"` once (Etsy: `etsy.com`,
  `etsy-seller`). The app gets the access and renews it; the entry then holds no refresh token (`skills/connections.md`).
  Shopify: `hcb vault request shopify-seller --why "…"` once. The app adds the steps.
"""),
    ("""`ebay_token(ACCOUNT)` is the access token for your own calls too. For Etsy get it
  yourself and give `token=`, `api_key=` and `listing=`.
""", """`ebay_token(ACCOUNT)` is the access token for your own calls too. For Etsy give
  `listing=`; also `token=` and `api_key=` when the app does not keep the access (the entry's kind is not `connection`).
"""),
    ("""- Logins come from the Vault, never from the file: `from hcb_process import Step, vault`, then `vault("name")`. Let its
  error through, or the script reports the wrong cause.
""", """- Logins and keys: `from hcb_process import Step, vault`, then `vault("name")` at every run (keys change), never in the
  file. Let its error through, or the script reports the wrong cause.
"""),
    ("""2. ALWAYS weigh two more ways: the member gets their own account or API key from the provider and saves it in
   Passwords & Keys (`--own-key "Provider — what to get — https://signup" --own-key-vault NAME [--kind api_key|login]`;
   the app files that request only if they choose it — never `hcb vault request` it first), and building or
""", """2. ALWAYS weigh two more ways: the business's own account or key at the provider, which the app gets when the member
   chooses it (`--own-key "Provider — what to get — https://signup" --own-key-vault NAME [--kind api_key|login]`;
   never `hcb connect request` or `hcb vault request` it first), and building or
"""),
)}


def render(data: bytes, on=()) -> bytes:
    """The skill as a business's copy carries it: the blocks of the gates in `on` kept (without their markers), the others left out; then the words of those gates in place of what they replace."""
    on = set(on)
    out = _BLOCK.sub(lambda m: m.group(2) if m.group(1).decode() in on else b"", data)
    for gate in SWAPS.keys() & on:
        for old, new in SWAPS[gate]:
            out = out.replace(old.encode(), new.encode(), 1)
    return out


def variants(data: bytes, gates=GATES) -> list[bytes]:
    """Every rendering of a skill — each gate on or off — without repeats (a skill with no block and no such words: one)."""
    out = [render(data, {g for g, use in zip(gates, flags) if use})
           for flags in itertools.product((False, True), repeat=len(gates))]
    return list(dict.fromkeys(out))
