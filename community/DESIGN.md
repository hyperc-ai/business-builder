# Business Builder, community edition: design

This file is the contract between the parts. Change it before you change a contract.

## 1. Rules

1. **The hosted app does not change.** Nothing under `bizbuilder/` and nothing in the root `pyproject.toml` is edited for this edition.
   Everything lives in `community/`.
2. **Nothing of it ships to hosted members.**
3. **Hosted code never imports community code.** Community code wraps the app from outside, at the seams listed in
   `hcb_community/seams.py`. Each seam names what it expects to find. If the app moved, the start fails with that name. It never runs
   half patched.
4. **No HyperC service is reached in a way that is free or anonymous by accident.** Every call carries the member's own key.
5. **Private by default.** Telemetry, improvement proposals and automatic escalation start off. The first screen asks.

## 2. Parts

```
Electron (community/desktop)
  │ starts, watches and stops one child; shows http://127.0.0.1:<port>/ ; opens other sites in the system browser
  ▼
python -m hcb_community                     one process
  ├─ host.py       environment → seams → the app's own `serve`
  ├─ the app       bizbuilder.app:app, unchanged, on 127.0.0.1:<port>
  ├─ routes.py     /community/* and /api/community/* put in front of the app's routes; "/" gets our script and stylesheet
  └─ gateway.py    a second loopback listener on its own thread, 127.0.0.1:<gateway port>
        ├─ /llm/v1/*                model router: HyperC's models and the member's own, in one list; asks for a bearer
        └─ /<secret>/datagw/v1/*    data gateway bridge: adds the member's key, forwards allowed paths to HyperC's hub
```

| Directory | Holds |
|---|---|
| `community/hcb_community/` | the Python package (never a name starting with `bizbuilder`: the hosted wheel would pick it up) |
| `community/hcb_community/models/` | providers, wire adapters, router, tests of a model, spend ledger |
| `community/hcb_community/web/` | the page's additions: `community.js`, `models.js`, `welcome.js`, `community.css` |
| `community/winposix/` | the POSIX layer for Windows; its own package, installed in the bundled Python through a `.pth` |
| `community/runtime/` | builds one self-contained runtime per platform from a lock file |
| `community/desktop/` | the Electron app and its packaging |
| `community/release/` | the search for secrets, in the source and in an installer |
| `community/tests/` | tests with their own `conftest.py` (never the member's real `~/.hyperc-business`) |

## 3. Process contract (desktop ↔ backend)

Start: `<python> -X utf8 -m hcb_community [--port N] [--home DIR] [--work DIR]`

- `--port` missing or 0: the port of the last start if free, else any free one. Kept in `<home>/community/ports.json` with the gateway's.
  When another program takes it while the app loads, the next free one is used. A port that was asked for is never replaced: `port`.
- stdout carries exactly one line starting with `HCB_READY `, then JSON:
  `{"v":1,"port":N,"url":"http://127.0.0.1:N/","pid":N,"version":"…","home":"…"}`. It is printed once `/health` answers.
- A start that cannot go on prints one line starting with `HCB_FAILED `, then JSON `{"v":1,"code":"…","message":"…"}`, and exits 3. Codes:
  `already_running`, `port`, `seam`, `home`, `internal`.
- Everything else goes to stderr and to `<home>/logs/community.log`.
- With `HCB_STOP_ON_STDIN_EOF=1`, closing stdin is the stop signal on every system. The clean stop takes at most 25 s and exits 0.
  The desktop then ends the process group (POSIX) or the job (Windows).
- `--smoke`: start on a scratch home with no orchestrator, check `/health`, `/`, `/api/bootstrap` and `/api/community/state`, print
  `HCB_SMOKE {json}` and exit 0 or 1.
- Exit codes: 0 stopped, 3 could not start (`HCB_FAILED` says why), anything else is a crash.

`host.py` sets, before the first `bizbuilder` import (a value already in the environment wins only where marked *):

| Variable | Value |
|---|---|
| `HCB_EDITION` | `community` |
| `HCB_HOME`*, `HCB_WORKDIR`* | `--home`/`--work`, else the app's community defaults (`~/.hyperc-business`, `~/hyperc-business/markets`) |
| `HCB_WORKSPACE` | `<home>/community/no-workspace`, which must not exist |
| `HCB_BIND`, `HCB_PORT` | `127.0.0.1`, the chosen port |
| `HCB_BUILD_ID`* | the community version |
| `P34_WS_DATAGW_URL` | `http://127.0.0.1:<gateway port>/<secret>/datagw` |
| `HCB_HUB_COMMANDS`, `HCB_LLM_JOURNAL`, `HCB_ENGAGEMENT`, `HCB_ACHIEVEMENTS` | `off` |
| `HCB_BROWSER_LINK` | `off`: it opens sites on the member's own computer for an app hosted elsewhere, and this one runs there |
| `HCB_UGS_GATEWAY_PEERS` | empty |
| `HCB_CODEX_BIN`*, `HCB_DSH_BIN`*, `HCB_UGS_BWRAP`*, `HCB_BASH`* | from the runtime bundle when there is one |
| `PLAYWRIGHT_BROWSERS_PATH`* | `<home>/browsers` |
| `NO_PROXY`, `no_proxy` | existing value plus `127.0.0.1,localhost` |
| `PYTHONUTF8` | `1`; on Windows also `HCB_HEAP=off` |
| `SSL_CERT_FILE`* | only on Linux and Mac, and only when Python's own places hold no root certificates: the system's list, else certifi's |

Removed from the environment: `CLAUDECODE`, and every `ANTHROPIC_*`, `OPENAI_*`, `CODEX_*`, `DEEPSEEK_*` variable. A member's shell must not
redirect the robots.

The bundle is found through `HCB_COMMUNITY_RUNTIME` (set by the desktop) or by `runtime.json` two levels above `sys.executable`.

`<home>/community/` (0700): `ports.json`, `state.json` (first run done, choices), `models.json` (providers and models, never a key),
`ledger.sqlite` (own models' spend), `robot-home/`. A file that cannot be read for a moment is tried again, then an error: only one that holds no
JSON counts as damaged, and it is set aside, never overwritten.

**The gateway's two secrets** (the bridge's path, the router's bearer) are made at every start and kept in memory only. No robot outlives the app:
the stop ends them, the guard ends them after a kill, and the next start sweeps. So nobody ever needs yesterday's secrets. The app calls the data
gateway without a bearer, so the bridge's address itself is the key: robots do not get it (they use `hcb datagw`, where the app counts), and it is
cut out of errors, console lines and diagnostics. The router's address holds no secret, because Codex prints it in its errors.

Every page that either listener sends says `X-Frame-Options: DENY` and `frame-ancestors 'none'` (`peers.py`): another web page must not lay itself
over the app. Content types of `.js`, `.css` and the like are set by us, since Windows lets any program change them.

## 4. Seams (`seams.py`)

A seam is `(module, attribute, check, replacement)`. `check` compares the attribute's signature (functions) or type (constants) with what we
wrote against. All checks run before any replacement.

| Seam | Why |
|---|---|
| `config.DEFAULT_SETTINGS` | the three privacy defaults; `hyperc_harness` = `codex` when the bundle has no usable DSH; disk lines that fit a member's disk; `ram_op_max_pct` 50, not 75: one step of a robot may take half of the memory |
| `llm.endpoint`, `account.llm_provider`, `robot_models.TRANSPORT`, `robot_models.account` | every model call and the list of models go to the router; `hub` also without a HyperC key when the member has own models |
| `account.capabilities`, `tier.datagw_refusal` | what the bridge says about the data gateway; own models count as ready |
| `robot_models.hub_usage` | signed out, nothing is asked of HyperC |
| `robot_models.install_model`, `.small_model`, `.resolve` | a chosen own model stays the choice also while it cannot be used: robots wait, and nothing moves to HyperC's charged model (section 6). After a sign-out: no "HyperC removed this model", and no business moves by itself to a model the member pays elsewhere (section 5); without an account a business waits while no own model can run robots |
| `runtimes.hyperc_model`, `runtimes._prepare_hyperc`, `websearch.search`, `llm.responses` | the steps the app pins to HyperC's model and its charged web search follow the member's choice (section 6, special steps) |
| `runtimes._pays_hyperc`, `runtimes.signed_in` | Settings says who pays for own models |
| `orchestrator.outage_words`, `.upstream_backoff`, `.side_outage_backoff`, `._upstream_retry_due`, `codex_runner.outage_error`, `._finish` | trouble with an own provider (`outage.py`, section 6) |
| `codex_runner.run_env`, `scheduler_scripts._env` | robots and their scripts get a cleaned environment (section 8); `HCB_PYTHON` without a space |
| `codex_runner._launch_codex` | `allow_login_shell=false`: a login shell on Debian or a Mac makes a new `PATH`, and `hcb` is gone; `features.plugins=false`: Codex would fetch its plugin list from GitHub at every start |
| `codex_runner._stop` | without a jail a stop also ends what the robot left running (`isolation.end_run`) |
| `ram_cgroup.robots_wrap`, `ram.run_process`, `execution.subprocess`, `runtimes.subprocess`, `runtimes.terminal_command` | robots, their scripts, the exit service and the agents' own programs start inside the jail where there is one (section 8) |
| `ugs.jail_roots` | a jailed robot may use the robots' commands, never the member's routes |
| `events._no_cart_links`, `codex_runner.claim_run`, `cloud_browser.secret_values` | the gateway's address and keys are in no console line, error or diagnostics |
| `app.SETTINGS_TIPS` | the telemetry tip: HyperC asks about a market's license with a command, and this edition takes none, so it says that |
| `resources.OPTIONS` | no offer of a bigger plan when the disk or the memory is full: it gives this computer neither (the page's part is in `web/fixes.js`) |
| `browser.LAUNCH_ARGS`, `browser.DESKTOP_UA_FORM`, Playwright's `launch_persistent_context` | Chromium's sandbox stays on; the user agent names the real system |

The table in `seams.py` also lists what is only looked at (`_keep`): names the seams call or read.

The router's bearer: the gateway's own token, signed in or not. The router adds the member's key where HyperC needs it, so no robot holds it.

## 5. Signing in to HyperC

Authorization code with PKCE and a loopback redirect. Contract:

1. `GET https://api.hyperc.com/app/connect?response_type=code&client_id=business-builder-community&redirect_uri=http://127.0.0.1:<port>/community/signed-in&code_challenge=…&code_challenge_method=S256&state=…&device=…`
2. After Allow: 303 to the redirect with `code` and `state`; after Cancel: with `error=access_denied` and `state`.
3. `POST …/app/connect/token` (form: `grant_type=authorization_code`, `client_id`, `code`, `redirect_uri`, `code_verifier`, `install_id`)
   → `{"token_type":"bearer","access_token":"test-…","account":{"id":…,"username":…}}`.
4. `POST …/app/connect/revoke` with the key as Bearer → 200 for a key this flow made.

The key is of the new type `app`, so it never becomes the key of the member's hosted workspace. The app probes the connect page; while it
answers 404 the page offers the dashboard's key page and the paste field. Signing out revokes the key first and says so when it could not.
When P34 answers 401 for the key (ended on the dashboard, for example), the app forgets it, says why on the sign-in page and once in the
bell, and keeps the businesses waiting. The reason is kept (`state.json`: `ended`) until the member signs in, signs out or goes on without an
account. An open page reads the state every 30 seconds and when it comes back into view: it goes to the sign-in page, or, while the member is
typing or has a dialog open, shows a banner that leads there.

Settings starts with the card "HyperC connection" (`web/connection.js`): the account, how and since when it is connected, this computer's
name, and Sign in again, Use another account, Replace the key, Sign out. Signing in again is the same flow while signed in; the old key made
by this flow is revoked.

Signing out while robots work on HyperC's models stops them, so it asks first: `POST /api/logout` answers 409 with their number until the page
sends `{"stop_robots": true}`. They are then stopped as by the member's own Stop. Later, a business that was on a model of HyperC's does not
start on an own model by itself: it asks the member, because that model costs money at another company. (`state.json`: `left_hyperc`, until the
next sign-in.)

A business that stopped for want of a model goes on by itself after a sign-in, or when an own model is added, passes its test or is chosen
(`outage.model_here`).

## 6. Models

Identifiers: HyperC's keep their names; the member's own are `own/<provider id>/<model>` (`<provider id>`: `[a-z0-9-]{2,24}`).

Provider kinds (`models/presets.py`): `openai`, `anthropic`, `openrouter`, `deepseek`, `ollama`, `lmstudio`, `vllm`, `custom` (any
OpenAI-compatible address). Wires: `responses` passed through, `chat` (Chat Completions), `messages` (Anthropic). The app always speaks
Responses or Chat Completions to the router; the router translates.

Rules:
- The hub's list is passed on unchanged with own models after it. When the hub cannot be reached: its last list, else 503. Never a 200
  that lacks the hub's models while signed in, because the app reads that as "HyperC removed this model".
- Hub models: the request goes to the hub unchanged, byte for byte, streamed.
- Own models: the P34 key, `X-HCB-*` headers and the hub's own body fields never leave the computer. Answers say `X-Bizhub-Charge-Usd: 0`.
- Trouble with an own provider: `models.trouble(model)` → `None` or `{provider, kind: "limit|refused|quota|busy|unreachable", words, resume_at}`.
  `outage.py` puts the provider's name and these words where the app speaks of "HyperC's model provider". `busy` and `unreachable` wait as the
  app waits (2 to 30 minutes, a question after 4 hours). `limit`, `refused` and `quota` wait until `resume_at`, else an hour, are told once and
  become no question. A wait ends when the member chooses another model for the business, or with `outage.wake(<provider id>)`, which `models/`
  calls after a change of the limit, the key or the address, and after a test that passed.
- An own model never stands in for a robot's main work on a model of HyperC's: without an account that call is refused (400 `not_signed_in`).
- A provider's 401, 402, 403 or quota error becomes 503 `upstream_unavailable` naming the provider; 429 becomes 503 `upstream_busy`. The words
  "insufficient balance" are never passed on: the app would pause every business and ask HyperC's wallet.
- Signed out, `deepseek-flash` means the member's chosen small model, for the callers that name it in code.
- Forced tool calls are emulated where the provider refuses them: `auto`, one line of instruction, one retry, then a clear error.
- Provider thinking blocks travel in the Responses `reasoning` item's `encrypted_content` and come back on the next turn.
- Keys are vault entries `__own_model_<provider id>`: names with `__` are hidden from robots and masked in logs.
- A base URL is `https://`, or `http://` on loopback or a private address, and never the app's or the gateway's own port.

- A chosen own model that cannot be used now (a failed test, a context that is too short, removed) is never replaced by another one: the
  robots wait with the reason (`seams.UNFIT`), the router refuses the supervisor's calls (400 `model_unfit`), and the page says so. A choice of
  HyperC's model for one business stays as it is. Signed out, short calls go to the chosen small model; for somebody who left HyperC, else
  only to a model that costs nothing.
- Special steps: outcome paths, the risk strategy, investigations and web search are pinned by the app to HyperC's model. A business on an own
  model does them on its own model, and searches with the free search, unless the member allowed HyperC's (`state.json`: `hyperc_steps`) or
  chose a search provider in Settings. HyperC Bot and the Business chat always use HyperC's models.
- `llm_provider: byok` (the app's older switch) is refused without a saved DeepSeek key, and the key cannot be removed while it is in use.

Roles: `robot` (setting `exec_model`), `small` (setting `flash_model`), `embed`. Search and the senior robot stay as the app has them.

## 7. HTTP API for the page

Same rules as the app's API: JSON, `X-HCB-UI: 1` on anything that is not GET, loopback Host. Errors: `{"detail":"words for the member"}`; 507
when the disk is full.

| Call | Body → answer |
|---|---|
| `GET /api/community/state` | → `{version, platform, signed_in, account:{username}|null, signin:{offered:bool, state:"idle|waiting|done|failed", words}, connection:{by:"page|key"|null, at, device}, welcome:{done:bool}, privacy:{telemetry, improvements_send, auto_escalate}, datagw:{state:"on|signed_out|plan|not_offered|unreachable", words}, isolation:{mode:"jail|none", words}, browser:{state:"ready|missing|installing|failed", percent, words}, own_models:int, hyperc_runs:int (robots at work on HyperC's models now), hidden:[feature]} (the features: `routes.py`)` |
| `POST /api/community/signin` | `{}` → `{url}`; the page opens it (`window.open`), the desktop sends it to the system browser |
| `POST /api/community/signin/cancel` | `{}` → `{}` |
| `GET /community/signed-in` | the redirect target; a plain page |
| `POST /api/community/welcome` | `{telemetry, improvements_send, auto_escalate}` (bools) → state |
| `POST /api/community/browser/install` | `{}` → state |
| `GET /api/community/models` | → `{providers:[Provider], presets:[Preset], roles:{robot,small,embed}, waits:{"<role>":"why the chosen own model cannot be used"}, steps:{ask:bool, hyperc:bool}, choices:[{id,label,own:bool,main_worker:bool,small:bool}], spend:{today_usd, week_usd, by_business:{"<business id>":{today_usd,total_usd}}}, hub:{state:"ok|saved|unreachable|signed_out", words}}` |
| `POST /api/logout` (the app's) | `{}` or `{stop_robots:true}` → the app's answer and `{revoked, words}`; 409 `{detail, hyperc_runs}` while robots work on HyperC's models |
| `POST /api/community/open-folder` | `{business_id}` → `{}`: the folder opens in the computer's file manager; from the member's own page only |
| `POST /api/community/models/providers` | `{kind, label, base_url?, key?}` → Provider |
| `PATCH /api/community/models/providers/{pid}` | `{label?, base_url?, key?, daily_usd_limit?, max_parallel?}` → Provider |
| `DELETE /api/community/models/providers/{pid}` | → `{}`; refused (409, words) while a role or a business uses one of its models, unless `?force=1` |
| `POST /api/community/models/providers/{pid}/discover` | `{}` → `{models:[{model,label,context_window|null}]}`; an error also has `code`: `wrong_key` when the provider refuses the key |
| `POST /api/community/models/providers/{pid}/models` | `{model, label?, context_window?, prices?:{hit,miss,out}, apply_patch?}` → Provider |
| `DELETE /api/community/models/providers/{pid}/models?model=…` | → Provider |
| `POST /api/community/models/test` | `{id}` → `{id, ok, checks:[{key:"answer|tool|stream|context", ok, words, ms, steps?:[{words, copy}]}], roles:{robot:bool, small:bool}}` |
| `GET /api/community/models/local` | → `{found:[{kind, label, models:int}]}`: Ollama and LM Studio that answer on this computer now and are not added yet |
| `POST /api/community/models/steps` | `{hyperc:bool}` → `{steps}` |
| `POST /api/skip`, `/api/settings`, `/api/settings/byok` (the app's) | the app's answers; 409 for a DeepSeek choice without a key, and for removing the key in use |
| `POST /api/community/models/roles` | `{robot?, small?, embed?}` → `{roles}` |

`Provider`: `{id, kind, label, base_url, key_set, wire, daily_usd_limit, max_parallel, spend:{today_usd}, models:[{id, model, label, context_window, prices|null, apply_patch, test:{at, ok, checks, roles}|null}]}`.
`Preset`: `{kind, label, base_url|null, key:"required|optional|none", key_url|null, note}`.

Page additions are served from `/community/web/`. The page imports the app's own `./static/js/core.js` (`h`, `api`, `toast`, `modal`, `busy`), so
it looks and behaves like the rest. Own pages: `#/welcome`, `#/models`; the login page `#/login` is replaced.

## 8. Robots on a member's own computer

On a workspace a robot may do anything, since the container holds nothing else. Here it holds the member's life. So:

- **Environment**: robots get an allowlist of the app's environment plus what the app adds. No `SSH_AUTH_SOCK`, no cloud credentials, no tokens,
  not the data gateway's address.
- **Linux jail**: when bubblewrap works, robots run with `$HOME` replaced by `<home>/community/robot-home`, and only the app's home, the
  businesses' folder and the runtime bound back. `vault.key` is hidden. Every folder at the top of the system that is not Linux's own (`/srv`,
  `/data`, `/mnt`, a second disk) is hidden too, unless a business or a program the robots need lives there. Network and the rest of the system
  stay as they are. Of Codex only its own package is shown, never `~/.codex` or `~/.local`. A program that cannot start there says so in one
  sentence.
- **The agents' own programs** (version check, sign-in, test, terminal) run in the same jail: robots can write where Claude Code is installed.
  Outside stay the app's own two: the installer, which fetches Claude Code and tries it once, and the form for the xAI key, which writes to the
  vault.
- **macOS, Windows, or bubblewrap refused**: no jail. The welcome page and Settings say so in plain words.
- Features that need a jail (Business chat, the bot's deep engine) are hidden where there is none.
- The browser keeps Chromium's own sandbox.

Other users of the same computer: on Linux and Windows the gateway and the app refuse loopback connections from another user.

## 9. Data gateway

Every call is paid by the account behind the member's key: app → bridge → `https://api.hyperc.com/hub/v1/datagw/v1/…`. The hub checks
the key, the plan, the wallet, the rate and the path. The bridge forwards what `hcb_community/datagw.py` lists and refuses the rest.
While HyperC does not offer the service, the hub answers 404, and the app says so in words.

## 10. Runtime and packages

| Target | Python | Package |
|---|---|---|
| `linux-x64` | 3.14 (as hosted) | AppImage and .deb |
| `win-x64` | 3.12 (the Windows layer is proved on it) | NSIS, per user |
| `mac-arm64` | 3.14 | .dmg and .zip, macOS 14 or newer |

Runtime layout: `python/`, `codex/`, `dsh/`, `git/` (Windows), `licenses/`, `runtime.json` (`{"v":1,"platform","version","app_sha","python","codex","dsh","bwrap","bash"}`,
paths relative to the file). Built only from `runtime.lock.json` and hashed requirement files; every download is checked against its SHA-256.
Chromium is fetched on first use by Playwright into `<home>/browsers`.

The desktop app has product name `HyperC Business Builder`, app id `com.hyperc.businessbuilder.community`, version tag `v*`.
