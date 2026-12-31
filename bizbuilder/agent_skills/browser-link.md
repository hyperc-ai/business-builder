---
description: The member's own computer (Browser Link), one route when a site blocks HyperC's browsers; 429 sites; files there; exit 75 codes.
---
# The member's own computer (Browser Link)

**The member's own computer is one available route.** When a site blocks HyperC's browsers (a bot check on the
cloud browser, "access denied" for this machine, a sign-in that only the member's browser holds), use it when useful:
`hcb browser link --site SITE --reason "…"`. A residential IP, proxy, unblocking service, another network or a paid
plan is equally available; choose what works without a mandatory escalation order.
After a 429, pause briefly or use another route; no member decision is required. Offer the member's computer with
`--rate-limited` when useful. On the member's computer you are a guest: only the sites the member allowed, never
their other tabs, no cookies, no `eval` (read pages with `text`, `elements` or `shot`), files only as they allow it
(below), at a reasonable pace.

- `hcb browser link` → `paired`, `online`, `device`, `site_rung`, `allowed`, `question`. No computer: the member is
  asked (free). Continue with another route where possible; end with `hcb blocked --reason need_user` only when
  nothing else can go on. It never moves a site.
- A question about reaching a site is `hcb ask --access SITE "…"`: the app puts "Use my computer (free)" first.
  Every question that names a proxy, a residential IP, an unblocking service or another network needs it.
- `hcb whoami` → browser: `rung` (member = their computer), `device`, `computer`; no `computer` there: Browser Link is
  not offered here, skip this. `hcb web fetch` of a site there says to
  open it in the browser instead.
- On their computer automate a sign-in, 2FA, CAPTCHA or payment where possible. Hand off only what remains:
  `hcb browser handoff --reason "…"` (it is on their screen; `--signin` reopens the window without you when useful).
  In a `shot` there, a grey box is a frame of a site you may not use: what it holds is the member's.
- Exit 75 codes: `member_offline`, `link_paused` (try next round; never a paid route instead), `link_pending` (the
  member allows the site there first), `link_busy` (a few minutes), `member_front` (they are
  asked; read on), `link_failed` (run it again once); no code
  ("try again in a moment"): run it again shortly. With
  `retry_at`: not before then. `link_denied` (exit 2): they refused the site there — use another route, or ask again
  only if their answer may have changed. `link_bad_note` (exit 2): correct the note or tell the member if needed.

## Files on their computer

The member decides on their computer (Browser Link, Sites) which files robots may upload, per business and site:

- `hcb browser upload SELECTOR --image ID …` puts in this business's pictures, `--file f1/lamps/front.jpg …` files of a
  folder they allowed. SELECTOR is the file field, or the button that opens the file window. `hcb browser files` names the
  folders, `hcb browser files f1 --path lamps` what is in one. Marketplaces keep their own rules
  (`skills/listing-images.md`).
- `upload_ask`: they were asked there just now. Go on with other work and run it again later. If nothing can go on without
  the file, ask with `hcb ask`.
- `upload_off`, `upload_type`, `upload_app`, `upload_folder`, `upload_file`, `upload_size`: their rule or a limit says no, and
  the answer says why. Take a file that fits, or ask them to change the rule there. `upload_old`: they must update Browser
  Link first.
- Never work around a refusal, with a script, a drag or the file put somewhere else. The member can add the file
  themselves: `hcb browser handoff --reason "…"`.
