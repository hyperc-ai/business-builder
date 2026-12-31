---
description: Multi-step sign-ins: e-mailed codes and links (--mailcode), sign-in steps, Google first, what still goes to the member
---
# Sign-in steps

A sign-in that asks for more than a username and a password: a code or a link the site e-mails, an authenticator
code, "Sign in with Google" first. Log in first as `skills/browser-and-vault.md` says (Logging in); this skill is the
step after it. The member saves a site's **sign-in steps** on Passwords & Keys (kind `signin`): each step names
another saved entry, and `hcb login show` tells you what to run for each.

## E-mailed codes and links
The app reads the site's mail for you from a **mailbox** the member saved on Passwords & Keys (kind `mailbox`): you
never see the mail, the code or the link.
- Only on a site this business has a saved login for (`hcb vault list`; a username-only login is enough for a
  passwordless site). None: `hcb vault request NAME --kind login --url https://SITE --why "…"`.
- On the site's sign-in page press its "send code" (or "e-mail me a link"), then run **once**:
  - `hcb browser type SEL --mailcode MAILBOX` types the code into the field SEL (`keys --mailcode MAILBOX`: the
    focused field);
  - `hcb browser open --maillink MAILBOX` opens the sign-in link instead.

  hcb waits for the mail by itself (the reply is deferred; `--wait S`, default 120 s, at most 600): never loop
  around it. `--from SITE` only when the mail comes from another site than the page's and a sign-in step the member
  saved says so. Following saved sign-in steps: add `--recipe NAME --step N` (the step's `do` line has both).
- The code is typed only on the page's own site, on its sign-in page, and shows as dots (split code boxes get one
  character each). You never have it: never type it as TEXT, and never read the field back (`eval`, `text`).
- Never read a mailbox in the browser, never `hcb vault get` a mailbox, and never ask for a code in `hcb ask`.
- An answer that says no code was found, or several: add the shape the page's field asks for, `--like 999999` or `--like
  AAAA-9999` (A: a letter, 9: a digit, X: either), once.
- A password-reset, e-mail-change, withdrawal, payout or payment mail is never used: codes are for signing in only.
- No code came: run the same command once more with `--wait 300` (a new code makes the one under way worthless). Still none:
  press the site's "resend" once and run the same command once more, then hand the step over (below). A code refused after a
  resend was the older one: the same command again, without pressing resend.
  No link came: run it once more **without** pressing resend (two different links are never opened), then hand over.
- Still two possible codes, no code, or a mail that is not a sign-in: hand the step over.
- The mailbox is missing (`hcb vault list`), or the reply says the member must fix it: `hcb vault request NAME
  --kind mailbox --why "the sign-in codes SITE e-mails"`, once (the reply says when the app already asked), then do
  other work or hand the step over — unless you propose sign-in steps for the site (`multi` true, below): the
  proposal's form adds the mailbox, so no separate request.

## Texted codes
A site that texts its code: kind `phone`, the member's number (you never see it).
- Press the site's "send code", then run **once** `hcb browser type SEL --textcode PHONE` (`keys --textcode PHONE`:
  the focused field). Its rules are a mailed code's: only on a site with a saved login, on its sign-in page, shown
  as dots, never read back; hcb waits by itself; `--recipe NAME --step N` for saved steps.
- When the reply says that the member reads that phone's texts, that the phone is not ready, or that the member must
  look at a text: hand the step over. Never ask for the code in `hcb ask` or a chat; never open a link from a text.
- No phone is saved: prefer the site's e-mailed code; else hand the step over.

## Authenticator codes
Kind `totp` (2FA & Authenticator). Request the setup with `hcb vault request example-2fa --kind totp --why
"Complete this site's login"` — unless you propose sign-in steps for the site (`multi` true, below): the proposal's
form adds the 2FA entry, so no separate request. The member saves the Base32 master / setup key, an
`otpauth://totp` link or a QR screenshot on Passwords & Keys — never ask for one in a question or chat.
`hcb vault get example-2fa --field secret` returns the current digits, never the master key (without `--field`:
also `expires_at`, `valid_for`, `period`, `digits`, `algorithm`). Retrieve right before use (about to expire: wait
for the next period; expired: fetch a new one, never a new seed); type it with `hcb browser type '#otp'
--vault example-2fa`.

## Is it a multi-step sign-in?
- `hcb login show` first: the sign-in steps this business may use for the page's site. None saved: `hcb login probe
  URL` opens the site's sign-in page and reads what it asks for (`found`, `suggest`, `multi`, `next`).
- **Probe again after each submit** (`hcb login probe`): a code or a new-device step often appears only after the
  password or the e-mail address. The code page's probe already starts with the login you typed: propose that one.
  A page of the provider behind "Continue with …" is no step of its own: the site's one `sso` step covers it.
- `other_ways`: buttons the probe saw and could not name ("Send me a key"). One of them may be the code or link by e-mail: press
  it, then probe again.
- Identifier first (Next, then the password) alone is NOT multi-step: a saved login is enough.
- When a site offers both, prefer its e-mailed code over "Continue with Google".
- The member wants "Continue with …" for a site that has a password too: `or_with` in the probe's answer is that step, ready to
  propose (`'[{"type": "sso", "provider": "google", "entry": "VAULT_NAME"}]'`: the entry is the provider's login, no site in the step).
- `multi_blocked: google_gate` means this browser was refused on a Google sign-in page. Retry, try another browser, or
  use the site's password or e-mailed-code route. Hand the page over only on the member's
  own computer (`hcb browser handoff --signin --reason "…"`); elsewhere, when those routes are not available,
  `hcb blocked --reason need_user`.

## Proposing the steps
- `multi` true: propose **once**, `hcb login propose SITE --steps '<the suggest JSON>'` (`--name NAME`; default
  like `ebay-signin`). The member gets ONE checklist item and saves the steps on Passwords & Keys, adding each missing
  entry there: no `hcb vault request` per entry, no other item.
- A later proposal for the same site adds to the open one. Saved steps that miss a step: `hcb login propose SITE
  --update NAME --steps …`. Steps that are wrong (the site dropped one, or signs in another way now): the same with
  `--whole`, and all the steps in their order.
- Go on with other work; end with `hcb blocked --reason need_user` only when nothing else can go on.

## Following the steps
- `hcb login run NAME` signs in without you typing. Read its `steps`. `member: true` means it already handed the
  step over: end `hcb blocked --reason need_user` (no `handoff` in it: do what its `note` says — the member drives, or
  their computer cannot open the page now). `new_step: true`: `hcb login probe` (its `suggest`), then `hcb
  login propose SITE --update NAME --steps '<the new step>'`, then hand over. Scripts: `hcb login run` once when signed out, never in a loop.
- Run `hcb login show` (or `hcb login show NAME`), then each step's `do` in order, checking `hcb browser text` after
  each.
- A step that is not `ok` (or `session`): stop and say which step it is — the member fixes it on Passwords & Keys.
- "unsure" from `login run`: the page shows neither a sign-in nor a sign-out. Look at it (`hcb browser text`): signed in, go on.
  Not signed in: open the site's sign-in page and run it once more. A check on the last step (`hcb login propose … --update`)
  ends the doubt.
- `hcb login verify NAME` tests the steps in a fresh browser, once per change of the entries; it never touches
  this business's own browser. `untested` or `blocked` is not a failure.
- A "Sign in with …" step's login is typed only on the provider's own sign-in page (anywhere else it is refused); a
  `session` step types nothing — pick the account on the provider's chooser.
- A provider's consent screen: complete it through the browser when you can. Hand over only what remains:
  `hcb browser handoff --reason "allow SITE" --vault NAME`. A step whose `do` hands it over is one the recipe
  could not finish.

## Still the member's
Handle a CAPTCHA, a phone push, a text message's code (when no saved phone reads it), a provider's consent screen
("Sign in with Google/Apple" → Allow), a WalletConnect QR, or a step the vault cannot answer through the browser
when you can. Hand over only what remains: `hcb browser handoff --reason "…" --vault LOGIN` (the site's saved login,
never the mailbox), then `hcb blocked --reason need_user` only when nothing else can go on.
- When the member gives the browser back after signing in, they may have a checklist item to save the steps: `hcb
  login show` next time.
- A passkey or a wallet extension cannot be done in this browser, not even by the member: say so with `hcb blocked
  --reason need_user --explain "…"`.
- Google showing "This browser or app may not be secure" is a page to retry or to leave by another route (the site's
  password or an e-mailed code). On the member's own computer (`hcb whoami` → browser `rung` member), `hcb browser
  handoff --signin --reason "…"` reopens the window without you when that helps.

## Never
- Read mail, or open a webmail or a provider's account page (mail, files, calendar, settings). A link that lands on
  one is refused: `hcb browser back`, or ask the member (`hcb blocked --reason need_user`) — never retry the read.
- Write a code or a link into a file, a note, a message or the console.
- Retry a refused or failed step in a loop.
