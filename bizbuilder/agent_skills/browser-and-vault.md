---
description: Driving the browser (JavaScript pages, logins, the member's live view) and asking for and using stored credentials safely.
---
# Browser and vault

## Browser or fetch?
`hcb web fetch URL` downloads the HTML and turns it into text — it runs **no JavaScript** (a blocked page is tried
again through HyperC's unblocking service by itself). Use it first for static pages, documentation and JSON APIs.
Use the browser (`hcb browser …`, a real Chromium that runs the page's
scripts) when:
- the fetch result says `js_rendered: true` (the page's scripts build its content);
- numbers you expect are blank, `0`, "loading…", `{{price}}` placeholders or missing, or the page says
  "enable JavaScript";
- the data appears only after a click, a form, a login, or a moment's wait;
- the value sits in an input field (calculators, quote forms): `text` does not show field values.

The first time you rely on a page, check one value in the browser against fetch; the page's own JSON request
(`performance.getEntriesByType('resource')`) called with plain HTTP is lighter for a collector.

Recipe for a JavaScript page:
1. `hcb browser open URL` (waits for the page and its first requests).
2. `hcb browser wait "#total"` (or `--text "Total"`, `--timeout 20`, at most 30 s) for a value filled in later
   (`open` returns before a timer or a late request): it says what did not appear.
3. `hcb browser text` (visible text) and `hcb browser eval "document.querySelector('#total').value"` for an
   input's value.

## Browser commands
A persistent profile per business (logins and cookies survive restarts).
`open URL` → `text` (page text) / `shot` (screenshot the member sees in the Browser tab and the console) →
`click SELECTOR` (waits for the page it opens) / `type SELECTOR TEXT` / `press Enter` / `wait SELECTOR` /
`eval JS`. Screenshot each meaningful step on a site the member cares about, so they can follow.

Where it runs: this machine's Chromium first; a site showing a bot check moves by itself to Browser Use's cloud
(stealth Chromium, a residential IP of the member's chosen country when needed) — `open` says `rung`, `hcb whoami`
→ browser says which. In the cloud each command is a network round trip and page traffic is billed per GB: read
pages, not media. A private or local address (127.0.0.1, 10.x) is refused there: use your shell. When every cloud
browser is busy, `hcb browser` waits its turn itself. Stealth means fewer CAPTCHAs, not none: one that shows is
still the member's (hand-off, below). Never ask for or change the proxy country to get round a site's geo or access
restriction. Exit 75 = briefly unavailable (no cloud browser free, or a new session on the same page): nothing to
fix — run it again later if still needed, never in a loop. A site that blocks HyperC's browsers: the member's own
computer comes before anything paid — `skills/browser-link.md`.

When selectors fail (canvas apps, shadow DOM, odd widgets) drive by coordinates:
- `shot` returns the viewport size, the scroll offset and a JPEG in the business folder (`browser/shot-N.jpg`,
  the last 20 kept): open it when your model sees images (AGENTS.md, Capabilities, says whether yours does).
- A text-only model uses `hcb browser elements` instead: the visible clickable elements with their centre
  coordinates (never field values).
- Then `click-xy X Y` (viewport CSS pixels, origin top-left; for a `--full` shot subtract the scroll offset),
  `keys "text"` types into the focused field, `key Enter`, `scroll 600`, `back`.
- Your new tabs and popups become the current page; `tabs` / `tab N` switch.

## Logging in
1. `hcb vault list` — is the login there (name, kind, username, url; never the password)? If not, ask for it
   (below), also when the member logs in for you now (a hand-off): `hcb vault request NAME --kind login --url
   https://SITE`, so next time you log in yourself.
2. `hcb browser open LOGIN_URL`, then
   `hcb browser type "#email" --vault NAME --field username`,
   `hcb browser type "#password" --vault NAME`,
   `hcb browser click "button[type=submit]"` (it waits for the next page), then `hcb browser text` — are you
   in (the account name, "Log out")?
   - `--vault` types the value straight from the vault: it never appears in your command, its output, an
     error or the console. It is typed only on the site of the entry's URL (login.x.com counts for x.com;
     shop.myshopify.com is not other.myshopify.com), checked on the field itself — a field in an embedded frame
     of another site, or a page that redirects meanwhile, is refused. Check where you are.
   - The field must be visible and enabled (`type` waits up to 15 s): on a two-step login `click` "Next" and
     `hcb browser wait "#password"` first.
   - Never `hcb vault get NAME --field secret` and then type or `eval` the value: a stored value in `type`,
     `keys` or `eval` is refused, and one the page shows back (`eval` of the field, `text`) reads `••••`.
3. "Wrong password" / "invalid credentials" / an expired key: do not retry in a loop. Ask the member for a new
   value: `hcb ask "The market login was refused — please check it" --vault NAME --replace`, then `hcb blocked
   --reason need_user` (you are resumed when they save it again).
4. A 2FA code, a CAPTCHA, "approve this sign-in", a "Sign in with Google/Apple" consent, or a site the member
   must log in to themselves → hand it over (next section).
5. The session stays in this business's profile: next time open the page and check whether you are still
   logged in before typing anything.

## Collectors on logged-in or JavaScript pages
- A collector script may drive the same browser (`hcb browser open/wait/text/eval` print JSON), with the
  logins you or the member made in this business's browser.
- `hcb browser` exits 4 while the member drives the browser (75: briefly unavailable): skip this round
  quietly (exit 0 with a note in the output) and try next time — never loop.
- The page shows the login form again (logged out) → the collector reports it (that source
  `needs_credentials` in the status); log in again (Logging in) or hand off. Never put a password in a script.
- One browser serves every business (in the cloud each command is also a network round trip): keep a
  collector's browser work short (a few pages), never a tight loop. If the page's own JSON request answers
  plain HTTP, call that instead.
- Monitors (positions, the estimator) may log in the same way, read only, when the market has no API.

## The member can drive the same browser
The member drives this page in the Browser tab. While they hold control **every browser command except
`control`, `tabs` and `handoff` is refused with HTTP 423** — even a read or a screenshot. Never retry a 423 in a loop: do other work, or check `hcb browser control` later. Control comes back when they give it back or after 10 idle minutes.

Hand over to the member when you meet: a captcha, 2FA, a login with credentials not in the vault, a payment
form, a KYC/identity check, terms that need the member's acceptance, or anything that would spend money
without autopilot. Never try to solve or bypass these. (A cart robot preparing a cart in the browser — the
member's "Prepare the cart in the browser" — never hands over: it stops at the cart or checkout page, reports
`hcb trade cart … --in-browser` and the member pays it in the Browser tab; what only the member can do goes into
`hcb blocked`.) Two robots submit a payment form: an Execute run on its tested way
(execution.md "Autopilot"; never on the member's computer), and the app's pay robot (`cart_pay:<id>`: autopilot, their consent) — the member's checkout code from the Vault on the market's pay form, after `hcb trade
pay-check`; no robot types card data or opens a payment processor's page (the app refuses both), and on a market
whose checkout the app knows (t5market) a robot's payment, terms, grant or account form never goes out — the reply's
`guard` says so: never retry around it, tell the member (`hcb blocked --reason need_user`).
1. Run `hcb browser handoff --reason "log in to X and approve 2FA"`, then end the run: `hcb blocked --reason
   need_user --explain "waiting for the member in the browser: …"`. `"handed": true`: the member has the page.
   `"deferred": true`: they are away and get a task to start the session later; the browser closes.
2. Deferred: you are resumed when they press "Start the browser session". Bring the page back to the step (a login
   saved meanwhile: log in yourself; an expiring code only now), then hand off what is left.
3. When the member gives the browser back you are resumed: continue in the same browser (the logins stay).

## Asking for credentials
The member enters keys, logins and passwords ONLY on the app's **Passwords & Keys** page (the vault: main menu →
Passwords & Keys; fields
Name, Kind, Usable by, Username / login, Password / key / secret, URL, Notes). Never ask for a secret in a
question, an answer or a note: answers are stored as plain text — `hcb ask` refuses such a question.
- First `hcb vault list`. Then ONE request per credential (asking again for the same NAME returns the open
  request; never add a second checklist item for it):
  - `hcb vault request NAME --kind api_key|login|totp --why "what it is for; where on the site to create it
    (Account → API → New key)" --url SIGNUP` when you can work on meanwhile. The member's checklist item opens
    Passwords & Keys with it filled in; it closes itself when they save it.
  - `hcb ask "To place orders I need your market's trading API key." --vault MARKET_API_KEY --kind api_key --url
    https://market.example/account/api`, then `hcb blocked --reason need_user`, when nothing useful can go on
    without it. Saving the entry answers and resumes you; the member may also answer "I don't have one —
    continue without it".
- Name it for what it is (`ebay-api`, `market-login`) and use exactly that NAME with `--vault` / `vault get`.
- Kinds: `login` = Username / login + Password / key / secret; `api_key` = one key in Password / key / secret;
  `note` = anything else (an account id). A key pair (public + secret) is ONE entry — say in `--why` that the
  public key goes into Username / login.
- Already in `hcb vault list` → no request: use it (asking for it creates nothing). Refused or expired → ask
  for a new value with `--replace` (`hcb ask "…" --vault NAME --replace`, or `hcb vault request NAME --replace
  --why "…"`): met only when the member saves it again. Only this business's entries are listed (one of
  another business: request it anyway). A `uses` row: that NAME reads another entry here.
- A `--vault` question is answered only by saving the entry (or its options): never expect a typed value.
- A `note` the member wrote under Notes for the robot: `hcb vault get NAME --field notes`.

## Vault (`hcb vault …`)
`hcb vault list` shows names; `hcb vault get NAME --field secret` prints one value (every read is logged and
shown to the member). Use a secret only inside the process that needs it (environment variable or stdin),
never in a file, a command line you echo, a log, a published bundle or a message. The console masks every
stored value, a file does not.
Group-shared entries are READ-ONLY `<group>.<name>`; one missing: `hcb vault get` says why; never ask for
or request it.

## 2FA & Authenticator (kind `totp`)
Request the setup with `hcb vault request example-2fa --kind totp --why "Complete this site's login"`: the member
saves the Base32 master / setup key, an `otpauth://totp` link or a QR screenshot on Passwords & Keys — never ask
for one in a question or chat.
`hcb vault get example-2fa --field secret` returns the current digits, never the master key (without `--field`:
also `expires_at`, `valid_for`, `period`, `digits`, `algorithm`). Retrieve right before use (about to expire: wait
for the next period; expired: fetch a new one, never a new seed); type it with `hcb browser type '#otp'
--vault example-2fa`.
