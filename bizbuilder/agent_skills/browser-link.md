---
description: The member's own computer (Browser Link) before anything paid when a site blocks HyperC's browsers; 429 sites; exit 75 codes.
---
# The member's own computer (Browser Link)

**The member's own computer comes before anything paid.** When a site blocks HyperC's browsers (a bot check on the
cloud browser, "access denied" for this machine, a sign-in that only the member's browser holds), offer the member's
computer first: `hcb browser link --site SITE --reason "…"`. Do this before you propose a residential IP, a proxy or
unblocking service, another network, or a paid plan for that site.
A site that answered 429 is different: it told you to wait. Keep to its time; you may *ask* the member whether to use
their computer for it (`--rate-limited`), never move it yourself. On the member's computer you are a guest: only the
sites the member allowed, never their other tabs, no cookies, no files, no `eval` (read pages with `text`, `elements`
or `shot`), and a pace a person could keep.

- `hcb browser link` → `paired`, `online`, `device`, `site_rung`, `allowed`, `question`. No computer: the member is
  asked (free). If nothing can go on without the site, end with `hcb blocked --reason need_user`:
  you are resumed when they connect it. It never moves a site.
- A question about reaching a site is `hcb ask --access SITE "…"`: the app puts "Use my computer (free)" first.
  Every question that names a proxy, a residential IP, an unblocking service or another network needs it.
- `hcb whoami` → browser: `rung` (member = their computer), `device`, `computer`; no `computer` there: Browser Link is
  not offered here, skip this. `hcb web fetch` of a site there says to
  open it in the browser instead.
- On their computer a sign-in, 2FA, CAPTCHA or payment is theirs: `hcb browser handoff --reason "…"` (it is on
  their screen; `--signin` reopens the window without you, for a sign-in that refuses a remote-controlled browser).
  In a `shot` there, a grey box is a frame of a site you may not use: what it holds is the member's.
- Exit 75 codes: `member_offline`, `link_paused` (try next round; never a paid route instead), `link_pending` (the
  member allows the site there first), `link_busy` (a few minutes), `member_front` (they are
  asked; read on), `link_failed` (run it again once); no code
  ("try again in a moment"): run it again shortly. With
  `retry_at`: not before then. `link_denied` (exit 2): they refused the site there — do not
  try it there again; ask them if it is needed. `link_bad_note` (exit 2): running it
  again will not help — tell the member.
