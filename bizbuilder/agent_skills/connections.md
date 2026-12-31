---
description: A website's key for programs - the app gets it and renews it; read it before every use; what "unavailable" and a 401 mean.
---
# A website's key for your programs

Many websites give programs a key: an API key, or an app that the account allows to work for it. You do not ask the member
for one, and you do not open the site's developer pages. The app gets the key with the member's yes, keeps it in the Vault
and renews it, for as long as the business needs it.

## Ask once
```
hcb connect request SITE --why "what the business does there" [--needs "…"] [--vault NAME] [--url DEVELOPER_PAGE]
```
- First `hcb vault list`: an entry of that site that is there already → use it.
- One request a site. `--why` is read by the member: one plain sentence ("read our orders every hour").
- `--needs`: what your programs must be able to do, no more than that. For some sites these are fixed names with commas
  between (Etsy: `shops_r,listings_r,listings_w,transactions_r`, eBay: `sell.inventory,sell.fulfillment`); a wrong name is
  refused, and the answer lists the right ones.
- `--vault NAME`: only when a program already reads a name (listing pictures: `ebay-seller`, `etsy-seller`). An
  access that is there already answers to that name too from then on.
- The answer says what it waits for: the agent gets it now, or the member has something to do first. They have their task.
  Ask nothing more, add no checklist item, and go on with other work. Only when nothing useful is left: `hcb blocked --reason
  need_user --explain "waiting for the access to SITE"`. You are resumed when it is there.
- `hcb connect list`: every access this business has, and how it stands.
- Not for this: a login that is typed on a page, a code, a key that no website gives (`hcb vault request`,
  `skills/browser-and-vault.md`), or an account that does not exist yet (`hcb register request`).

## Read it before every use
The entry has the kind `connection`. Its key changes by itself, some sites change it every hour. So a program reads it each
time it starts to work, and again after an hour of work:

- `hcb vault get NAME --field headers`: the headers to send with every request, as JSON. Use this one: some sites want more
  than the key.
- `hcb vault get NAME --field secret`: the key alone. Without `--field` you get both, with `expires_at` and `valid_for`.
- **Never store the key**: not in a file, a config, a table, a log or a message. Tomorrow it is wrong. Store the entry's NAME.
- Never renew it yourself, and never ask for a refresh token: the app holds that, and two that renew end each other's key.
  Its end is no task of the member either, also no upcoming one.
- A site that gives a plain key without an end: the entry has the kind `api_key`. Read it the same way: `--field headers` gives
  what to send for it too. Its notes say how the site wants it.

## No key now: `unavailable` (exit code 4, HTTP 503)
The app cannot give a key that works at this moment: the site does not answer, or the access is being set up again. Nothing
is wrong with your program or with the entry.
- Try again two or three times within a minute. Then skip this round: say so in the output and end with exit code 0. The
  next run tries again.
- Never ask the member for a key, and never file `hcb vault request`. When something is theirs to do, they have the task.
- Never delete or empty a table because a source gave nothing today. Keep the last data and its date.
- The business goes on with its other sources and its other work.

## The site answers 401
Read the entry again and say which key was refused (the first 16 hex digits of the key's SHA-256, never the key). The app gets
a new one, and you try once more:
```
hcb vault get NAME --refused SHA16
```
Refused again: `hcb connect refused NAME --why "what the site answered"`, and end the round. The app looks at it and has it
repaired. Never loop.

A plain key (kind `api_key`) is not renewed: `--refused` gives the same key again, and `hcb connect refused` does not know it. Ask
for a new one, once: `hcb vault request NAME --replace --why "what the site answered"`. The agent gets it, or the member. The new
key comes under the same name.

## The site answers 403
The key is right, and a right is missing. Ask for it: `hcb connect request SITE --needs "the right, as the site names it" --why "…"`.
- `filed`, or `open`: the agent gets it, or the member has the task for it. Your program goes on with the entry it reads now; what
  it may not do yet waits. `name` in the answer is the entry to read for it once it is there. Beside a plain key that is a second
  key, and the first one stays as it is.
- `exists`: the access has that right already. Read the site's answer again: the account itself may not be allowed to do this.
- `tried`: the agent asked the site for this before. Go on without it, or name the missing right exactly.

## Python
```python
import hashlib, json, subprocess, sys, time, urllib.error, urllib.request

def access(name, refused=""):
    """The Vault entry as it is now: {"secret": …, "headers": {…}, …}."""
    cmd = ["hcb", "vault", "get", name]
    if refused:
        cmd += ["--refused", hashlib.sha256(refused.encode()).hexdigest()[:16]]
    for wait in (5, 20, 0):
        got = subprocess.run(cmd, capture_output=True, text=True)
        if got.returncode == 0:
            return json.loads(got.stdout)
        if got.returncode != 4:
            sys.exit(got.stderr)                 # a mistake: the words say which
        time.sleep(wait)
    print("no key for the site now: this round is skipped")
    sys.exit(0)

def get(url, name):
    a = access(name)
    for last in (False, True):
        send = a.get("headers") or {"Authorization": f"Bearer {a['secret']}"}      # (none given: the usual form)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=send), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code != 401 or last:
                raise
            a = access(name, refused=a["secret"])
```

## Shell
```sh
KEY=$(hcb vault get shop-example --field secret); rc=$?
[ $rc -eq 4 ] && { echo "no key now: skipped"; exit 0; }
[ $rc -eq 0 ] || exit $rc
printf 'Authorization: Bearer %s\n' "$KEY" | curl -sS --fail -H @- https://api.shop.example/v1/orders
```
Only exit code 4 means “no key now”. Every other one is a mistake: end with it, so that somebody sees it.
The header goes in by `-H @-`, never on the command line: other programs can read a command line.

In `exit/` and `process/` the kits do all of this: `vault(NAME, "headers")`, and `vault(NAME, refused=OLD_KEY)` after a 401.
