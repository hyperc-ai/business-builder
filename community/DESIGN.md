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
| `community/hcb_community/web/` | the page's additions: `community.js`, `models.js`, `setup.js`, `welcome.js`, `effects.js`, `community.css` |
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
| `HCB_CONNECTIONS` | `off`: the app gets and renews access to websites by itself. A site sends its answer to an address on the web, which this app does not have. The app keeps it off in the community edition anyway: this is the second lock |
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
| `p34._post_tables`, `p34._call`, `p34_columns._call`, `goods_check._call`, `hub_store.call`, `ugs.gateway_call` | the app sends these also without an account, with tables or a robot's own request in them. Signed out they are refused before anything leaves; only `/health` may be asked |
| `improvements.deliver` | a robot's idea that waited to be sent when the switch was turned off becomes a draft for the member |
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
| `identity.closed_space` | the "Company details & documents" card says it when robots on this computer can read what the member's account can (no jail) |
| `browser.local_installed` | an account registration waits, and says why, until the robots' browser was downloaded |
| `app.SETTINGS_TIPS` | the telemetry tip: HyperC asks about a market's license with a command, and this edition takes none, so it says that |
| `resources.read_meminfo`, `resources.memory` | the memory counts what the system can take back from idle programs as available, on Windows and Linux (`memory.py` says how much, and where the hosted app's rule stays). The hosted app counts it as used, and a personal computer is nearly always full of it: robots stopped at 97 % although nothing was short |
| `robot_models.search_model` | signed out, the console does not say that HyperC took the web search's model away |
| `ugs.WORDS` | who has no account and only looks at other members' services is told to sign in, not that publishing needs an account |
| `line_items.KIT_SRC` | the grouping tool of a business works on a table without rows: a mended copy in `<home>/kits` (`kits.py`), until the app has the fix itself |
| `sizing.cart_view`, `sizing.next_step`, `sizing.after_change`, `sizing.op_size_cart`, `sizing._browser_cart_text`, `placing.browser_action`, `placing.block`, `orchestrator.queue_subtask` | a portfolio's button is "Prepare the cart", and its words say that a robot takes the market's API where it has one and the website otherwise (`cart_words.py`). Next to "Ask the robot to build the cart" it keeps its old name. Until the app has the fix itself |
| `signin._gate_for`, `signin.WORDS` | the app takes for granted that Google refuses a browser on a hosted machine, and leaves "Sign in with Google" out of a sign-in there. Here the step is tried, and Google's own page says when it refuses. The words no longer say that the browser runs on a server |
| `resources.OPTIONS` | no offer of a bigger plan when the disk or the memory is full: it gives this computer neither (the page's part is in `web/fixes.js`) |
| `browser.LAUNCH_ARGS`, `browser.DESKTOP_UA_FORM`, Playwright's `launch_persistent_context` and `launch` (the browser that tests a sign-in's steps) | Chromium's sandbox stays on; the user agent names the real system; a business's browser is the installed one where the member wants that (`system_browser.py`, section 8) |
| Playwright's `Page.click`, `Page.wait_for_selector`, `ElementHandle.click`, `Page.set_viewport_size`, `browser_forms.Forms.rule_click` | in the installed browser only: files into a page, no file dialog left on the member's screen, and a real window keeps its size. A robot's click finds its element, asks `rule_click` about it and presses it |
| `agent_api._handoff` | a page handed over there, also by a sign-in's step or a sign-up, is a window on the member's screen; where Google refuses the driven browser it opens again without the robot |
| `prompts.agents_md`, `registration_run.manual`, `browser.PAYMENT_HOSTS`, `autopay.WORDS`, `autopay.SWITCH`, `cloud_browser.WORDS`, `safety.attestation` | CAPTCHAs, sign-ups without a yes, identity checks, contracts and payments outside autopilot stay the member's, as the README says (`members_own.py`). The hosted app lets its robots try some of them |
| `agent_api.HANDLERS` (`browser`), `prompts.agents_md` | robots of such a business may upload, hand a sign-in over without themselves, and are told how |
| `browser.note_launched`, `._member_present`, `.give_back`, `.forget`, `.shutdown` | the installed browser says nothing about the robots' own one; the member's window without a robot ends with the hand-off, the business and the app |
| `archive._close_browser`, `browser_session.later`, `app._answer_task`, `browser_link.task_closed` | the other ways a hand-off or a business ends |
| `reconcile.GLOBAL_FIRST` (`check_browser`) | the state review takes no browser from a member who works in its window |
| `browser.call`, `browser.take`, `cloud_browser.start` | a window the member closed opens again; file dialogs are the member's while they have it; a sign-in goes along to a cloud browser |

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
  chose a search provider in Settings. The Business chat and HyperC Bot's deep
  engine use the model chosen for the robots (`chat_model.py`). When the robots work in an agent of the member's own (Claude Code, for one), the
  chat cannot use it and says that it needs a second model; HyperC's is used then only after the member allowed it (`state.json`:
  `chat_on_hyperc`). A turn keeps the model it began with, and another model starts a new conversation.
- `llm_provider: byok` (the app's older switch) is refused without a saved DeepSeek key, and the key cannot be removed while it is in use.

Roles: `robot` (setting `exec_model`), `small` (setting `flash_model`), `embed`. Search and the senior robot stay as the app has them.

**ChatGPT.** The member allows this app on OpenAI's page (OpenAI's sign-in for open-source, locally hosted apps). The app registers itself, checks the
answer, and keeps the tokens in one vault entry, `__chatgpt_plan`. `chatgpt.json` holds only the host id, the client id, the account's id and address.
Tokens are never in logs, addresses, diagnostics or a robot's environment. Signing out revokes them at OpenAI. Kind `chatgpt` is not in the list of
providers to add: the sign-in creates it. It has no key, price or daily limit. Calls always stream.

**Claude Code.** The member signs in to Anthropic's unmodified program with `claude auth login`, in the app's terminal. The program alone keeps the
sign-in. The app never offers a Claude sign-in of its own, never reads, copies or stores the token, and never sends a plan's credential through the
router. The robot that builds a service gets a private copy of its program's folder from the app; on a Claude plan it works in Claude Code's one
folder instead, and may write there. Copies an earlier build made are removed at start and at sign-out. `agents.claude.via` says `plan` or `key`. A token kept by an earlier version is deleted. It installs 2.1.358 and needs 2.1.354 for its default model, `sonnet`. A key of the Claude
Console is the other way. `agents_own.source_of(run)` says whose model wrote a run: hyperc, local, openai, anthropic or other.

For tests: `HCB_CHATGPT_AUTH_URL` and `HCB_CHATGPT_API_URL` (only `http://127.0.0.1` is accepted), `HCB_CLAUDE_INSTALLER_URL`, and
`HCB_CLAUDE_WINDOWS=1`, which shows Claude Code on Windows before it was tried there.

## 7. HTTP API for the page

Same rules as the app's API: JSON, `X-HCB-UI: 1` on anything that is not GET, loopback Host. Errors: `{"detail":"words for the member"}`; 507
when the disk is full.

| Call | Body → answer |
|---|---|
| `GET /api/community/state` | → `{version, platform, signed_in, account:{username}|null, signin:{offered:bool, state:"idle|waiting|done|failed", words}, connection:{by:"page|key"|null, at, device}, welcome:{done:bool}, privacy:{telemetry, improvements_send, auto_escalate}, datagw:{state:"on|signed_out|plan|not_offered|unreachable", words}, isolation:{mode:"jail|none", words}, browser:{state:"ready|missing|installing|failed", percent, words}, own_models:int, hyperc_runs:int (robots at work on HyperC's models now), hidden:[feature]} (the features: `routes.py`)` |
| `POST /api/community/signin` | `{}` → `{url}`; the page opens it (`window.open`), the desktop sends it to the system browser |
| `POST /api/community/signin/cancel` | `{}` → `{}` |
| `GET /community/signed-in` | the redirect target; a plain page |
| `POST /api/community/welcome` | `{}` → state: the first page is done |
| `POST /api/community/browser/install` | `{}` → state |
| `GET /api/community/models` | → `{providers:[Provider], presets:[Preset], roles:{robot,small,embed}, waits:{"<role>":"why the chosen own model cannot be used"}, steps:{ask:bool, hyperc:bool}, choices:[{id,label,own:bool,main_worker:bool,small:bool}], spend:{today_usd, week_usd, by_business:{"<business id>":{today_usd,total_usd}}}, hub:{state:"ok|saved|unreachable|signed_out", words}}` |
| `POST /api/logout` (the app's) | `{}` or `{stop_robots:true}` → the app's answer and `{revoked, words}`; 409 `{detail, hyperc_runs}` while robots work on HyperC's models |
| `POST /api/community/open-folder` | `{business_id}` → `{}`: the folder opens in the computer's file manager; from the member's own page only |
| `POST /api/community/models/providers` | `{kind, label, base_url?, key?}` → Provider |
| `PATCH /api/community/models/providers/{pid}` | `{label?, base_url?, key?, daily_usd_limit?, max_parallel?}` → Provider |
| `DELETE /api/community/models/providers/{pid}` | → `{}`; refused (409, words) while a role or a business uses one of its models, unless `?force=1` |
| `POST /api/community/models/providers/{pid}/discover` | `{key?}` (a new key to try, which is not saved) → `{models:[{model,label,context_window|null}]}`; an error also has `code`: `wrong_key` when the provider refuses the key |
| `POST /api/community/models/providers/{pid}/models` | `{model, label?, context_window?, prices?:{hit,miss,out}, apply_patch?}` → Provider; an error also has `code`: `no_price` when the daily limit cannot count the model |
| `DELETE /api/community/models/providers/{pid}/models?model=…` | → Provider |
| `POST /api/community/models/test` | `{id}` → `{id, ok, checks:[{key:"answer|tool|stream|context", ok, words, ms, steps?:[{words, copy}]}], roles:{robot:bool, small:bool}}` |
| `GET /api/community/models/local` | → `{found:[{kind, label, models:int}]}`: Ollama and LM Studio that answer on this computer now and are not added yet |
| `POST /api/community/models/steps` | `{hyperc:bool}` → `{steps}` |
| `POST /api/skip`, `/api/settings`, `/api/settings/byok` (the app's) | the app's answers; 409 for a DeepSeek choice without a key, and for removing the key in use |
| `POST /api/community/engine` | `{choice:"local|hyperc"}` → state; `POST /api/community/engine/retry` `{}` → state. In the state: `engine:{choice, in_force, hyperc_available, local:{state:"missing|failed|working|ready", words, waiting, model}}` |
| `POST /api/community/unrestricted` | `{on, v}` → state; `POST /api/community/chat-model` `{hyperc}` → state. 403 for an agent; 409 for an old `v` or a computer with a jail. In the state: `unrestricted:{offered, on, prominent, v, at, model:{label, why, ask, hyperc}}` |
| `POST /api/community/system-browser` | `{on, which:""\|"chrome\|edge\|brave\|chromium", only:null\|[business ids]}` → state. 403 for an agent; 409 with words when it cannot work here. In the state: `system_browser:{on, which, only, found:[{id, name}], name, why, trouble, able, yours:{"<business id>": "the browser whose window is the member's now"}, fell:[ids], elsewhere:[ids]}` |
| `POST /api/community/system-browser/signin` | `{business_id}` → state: the page opens again in a window that no robot is connected to. The app's own `POST /api/businesses/{bid}/browser/control {who:"robot"}` ends it |
| `GET /api/community/share` | → `{switch:"on|off|part", left_out, kinds, on, version, offered:"yes|no|unknown", ask_again, forget, consent_at, share_id, waiting, sent, held:[{n, why}], never, excluded, businesses, words}` |
| `POST /api/community/share` | `{on, version}`: all of it or none → the same view. 409 for an older `version`, 403 when a robot turns it on |
| `GET /api/community/share/preview` | → `{items:[{kind, business_name, bytes, masked, body}], none:{kind: words}}`. Nothing is kept |
| `GET /api/community/share/items`, `GET, DELETE …/items/{id}` | the outbox; one item's exact bytes; remove it, also at HyperC. Only the member |
| `POST /api/community/share/exclude`, `…/forget` | `{business_id, excluded}`; `{}`. Only the member |
| `POST /api/community/models/roles` | `{robot?, small?, embed?}` → `{roles}` |

`Provider`: `{id, kind, label, base_url, key_set, wire, daily_usd_limit, max_parallel, spend:{today_usd}, models:[{id, model, label, context_window, prices|null, apply_patch, test:{at, ok, checks, roles}|null}]}`.
`Preset`: `{kind, label, base_url|null, key:"required|optional|none", key_url|null, note}`.

Page additions are served from `/community/web/`. The page imports the app's own `./static/js/core.js` (`h`, `api`, `toast`, `modal`, `busy`), so
it looks and behaves like the rest. Own pages: `#/welcome`, `#/setup`, `#/models`; the login page `#/login` is replaced.
`#/setup` (`setup.js`) leads to the member's own models: choose (ChatGPT plan, Claude plan, DeepSeek key, or another provider through the
dialogs of the Models page), connect, check (`POST /api/community/models/test`), ready. It has no routes of its own. The steps give a model
both roles only when it passes for both (without an account a new model is the choice at once, and robots wait when it fails); a key that DeepSeek refuses is removed again; a Claude Console key is never used without a press of its own.

## 8. Robots on a member's own computer

On a workspace a robot may do anything, since the container holds nothing else. Here it holds the member's life. So:

- **Environment**: robots get an allowlist of the app's environment plus what the app adds. No `SSH_AUTH_SOCK`, no cloud credentials, no tokens,
  not the data gateway's address.
- **Linux jail**: when bubblewrap works, robots run with `$HOME` replaced by `<home>/community/robot-home`, and only the app's home, the
  businesses' folder and the runtime bound back. `vault.key` is hidden. Every folder at the top of the system that is not Linux's own (`/srv`,
  `/data`, `/mnt`, a second disk) is hidden too, unless a business or a program the robots need lives there. Network and the rest of the system
  stay as they are. Of Codex only its own package is shown, never `~/.codex` or `~/.local`. A program that cannot start there says so in one
  sentence.
- **The agents' own programs** (version check, sign-in, test, terminal) run in the same jail. `agents/claude` is empty for every robot but those that
  run in Claude Code itself; these can read its sign-in and write where it is installed. Codex's folder is open to all.
  Outside stay the app's own two: the installer, which fetches Claude Code and tries it once, and the form for the xAI key, which writes to the
  vault.
- **macOS, Windows, or bubblewrap refused**: no jail. The welcome page and Settings say so in plain words.
- **Business chat and the bot's deep engine without a jail** (`unjailed.py`): off until the member accepts it once, in a dialog that says what it
  means. On Windows and macOS the first page and the chat's button ask; on a Linux without a jail it is in Settings only. Turning it off stops what
  runs, also when the choice cannot be saved (500 with words: it is off, and may be on again after a restart). A text that allows more gets a new version number and asks again.
- Such a chat gets an address of its own for each run, with a key in it. `Door` turns the key into the run, and the app's rules for the chat hold for
  what comes that way: one business, no money, no vault. The key ends with the run and is masked in everything the app shows or stores. This guides
  the chat. It does not contain it: a program that runs as the member can use the app's plain address too.
- When a run ends, what it started ends with it: by `/proc` on Linux, by `ps -E` on macOS, by a job on Windows.
- The browser keeps Chromium's own sandbox.
- **The installed browser** (`system_browser.py`): off until the member turns it on in Settings, for all businesses or for some. Then a robot's commands
  drive the member's Chrome, Edge, Brave or Chromium over Playwright's pipe (no debugging port), in a visible window with a profile of its own at
  `<home>/browser/<business>/window-<kind>`. The member's everyday profile is never opened. If the browser does not start, or a
  policy names another profile, Settings says why and the robots go on with their own. One that does not answer within 30 seconds is left alone for an hour.
  - A window the member closes is put away, and the next command that looks or opens a page gets a new one; one that types
    or clicks is told that it did not run (`browser.call`). No file dialog opens while a robot drives.
  - *Downloads* go to a folder in the profile, which the jail hides, and from there into the business's `downloads` as new files. The browser runs outside
    the jail and would follow a link that a robot put there.
  - *Uploads* from the business's folder and of its documents exist only there. (`hcb browser upload` puts pictures for a listing into a page of any
    browser, once the member allowed that site.) `hcb` has no command for them, so a robot types `upload:PATH` into the file field and the backend does the rest. It
    reads the file itself, inside the business's folder, through no link and nothing hidden, or takes a document of the business from the
    database. A text file with a value of the vault or something that looks like a key is refused. The console names each file and the site, taken
    before the page has the file. The app's
    guards of a click (who drives, account pages, the pay robot) hold, because it is one.
  - *A sign-in without the robot*: the driven browser closes and the same profile opens as a plain process. Robots get 423 until the member gives
    it back or closes the window. It is ended with SIGINT, or on Windows by closing its window: SIGTERM ends Chrome before it writes its cookies.
    "Leave site?" or a running download holds it open. Then it is ended once it wrote them, about 30 seconds later at most. The app's own end does not wait
    that long, so a sign-in of the last half minute can be lost there.
    A mark in the profile (`ahead`) says that its cookies are newer than
    the app's files: the window then opens without those, and before any other browser opens they are read from a copy of the profile, by the browser
    itself, unseen and without the network. The mark goes only when that worked. The question's
    answer, "Not now", the archive and the app's end close the window too, and the state review leaves it alone. On a Mac a closed window is not the end
    of the browser, so there it takes the button or quitting it. An address with anything but short plain words in it reaches the browser by
    a private file, not on its command line. `--restore-last-session` and the setting
    "continue where you left off" keep sign-ins that end with the browser. Brave drops those all the same.
  - Not covered: HyperC Bot, the Business chat's browser, a page in a cloud browser, and browsers from Snap or Flatpak.

Other users of the same computer: on Linux and Windows the gateway and the app refuse loopback connections from another user.

**Signs of another system** (`systems.py`). The app reads some of Linux's own signs. On a Mac a browser that hangs is found with `ps`. On Windows a
picture's name cannot lead out of the business's folder, and the review of files gives no alarm about Unix file modes, which Windows does not have.
Not solved: Windows does not say when a file's data was last written over, so a picture that was replaced by one of the same size and date is not noticed.

**Accounts on websites.** The app's own registration runs unchanged. When it ends, the working folder and the conversations of its robot go with it
(`agents_own.remove_conversations`),
also those that Claude Code keeps in the agent's one folder.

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

## 11. P34 on this computer

`engine.py` is the only place that knows which P34 is in force: the one here (`p34_local/`, the model in `kintsugi/`) or HyperC's. It decides the
address and the key together, once for each submission, and keeps every fit with the engine that took it (the ids of the fits made here begin with
`k7-`). `config.P34_API_URL` stays HyperC's: the sign-in and the balance use it. The bearer of the P34 here (`shared.gateway_secrets()["p34"]`) never
leaves this computer, and the member's HyperC key never goes to it. A context kept at HyperC is deleted there whatever engine is in force. A robot's
report about a fit of HyperC's is sent only with the switch `auto_escalate` on, or when it joins a case already open there. The default is the one here, also after a sign-in, until the member chooses
HyperC's. When it cannot run, the page says so; nothing falls back silently.

The routes stand below `/p34/v1` and `/p34/v2` of the gateway (section 3). v2 takes the fits. `/validate`, `/models` and `/health` answer on v1.
Everything else, v3 above all, answers 404 `{"detail":"Not Found"}`. A POST is read to its end before any answer, and 503 is the only failure that
means "nothing was taken".

In force is HyperC's engine when the member chose it and has an account (a free key is none); otherwise the one here when its files are there, or when
the app runs from a bundle; otherwise, in a source checkout without the model, everything is as the app has it. A submission keeps its engine from
the first check to the last byte (`engine.at`). `engine.guard` refuses any request whose address and bearer do not belong together. A fit lies in
`<home>/community/p34/k7-.../`: `state.json` is written before the app hears that the fit was taken, `answer.json` before the state says final. The
tables are deleted when the fit has ended, the answer after 30 days. Reading the tables and running the model happen in a child process
(`p34_local/child.py`) that ends when its stdin closes. One fit runs at a time; an unfinished one runs again at the next start, three times at most
after crashes. A damaged fits folder makes the engine `failed`, never the app's start. A model that cannot be started answers 503 to new fits until the member presses Try again. No outcome is worked out here, menus inside
the write-off time are left out whole, and 30 or more outcomes without a loss are refused.

**The model.** Kintsugi 7 is weights only: nothing is trained beyond the fit of one request. The two networks are safetensors files whose SHA-256
stands in `weights/config.json`; another digest is refused, and nothing is unpickled. It runs on the processor with up to 4 threads, uses no network
and writes only below its output folder. The history is used whole up to a budget taken from the computer's memory; beyond it whole past offers are
left out evenly over time, and the summary says how many rows were used. The same computer gives the same answer to the same question. Another
processor can decide near ties differently.

PyTorch comes from its own index (download.pytorch.org/whl/cpu), because the Linux build on PyPI brings Nvidia's libraries. `update_lock.py wheels
--keep` renews the locks without moving other versions. The Windows bundle carries three files of Microsoft's C++ library beside PyTorch: check their
signatures before locking a new version.

## 12. What the member agrees to send

One switch, "Help HyperC improve trading models", off until the member turns it on, stands for six things and the page lists them. Three are the
app's own settings (`telemetry`, `improvements_send`, `auto_escalate`; `seeds.agree` sets them, and `web/share.js` hides the app's switches for
them). Three are made by `share.py` (`/api/community/share`): descriptions, code and conversations. Earlier versions had a switch for each, and a
robot may turn a setting off: then the page says what is left out (`switch: "part"`) and offers all of it. An item of `share.py`
is masked, shown, and held back for a day; the member can read and remove it. It goes without the account, under a random number.

What a model of OpenAI or Anthropic made, or one whose maker is not known or whose terms nobody read (`agents_own.source_of`), is not built. The
description and the code of a business are held as soon as one such robot worked for it, because nobody knows which robot wrote a file. The businesses
it was copied or merged from count too, and so do the Business chat's runs about it. `community/authors.json` notes what the member made on their own
page: for that `share.router` stands in front of the app's calls that make a market, a business or a variant, or change a description, a summary or a
collector. A business without that note is held: one an agent made, one from an idea of the Market Store, one from before this version. A prompt that
quotes an agent is left out. The texts of the Business chat, of HyperC Bot, of a registration's robot and of businesses on another member's market are never read (`PRIVATE_ROLES`; a test compares them with the app's own list). `share_mask.py` takes out secrets, addresses and folder names, and fails
closed: when the Vault cannot be read, nothing is made. Each item is masked again just before it is sent. The state is `community/share.json`, the
outbox `community/share.sqlite`. HyperC says in `/health` (`features.community_data`) whether it takes the data; until then the choice is kept and
nothing is built. The page's text promises what the server does: one year (`BIZHUB_COMMUNITY_DATA_KEEP_DAYS`, 350, so that the storage server has two weeks to follow), a web server's log of two weeks, copies in
backups. Whoever changes one of them there changes the text too. A damaged outbox is replaced, no copy is kept, all
switches go off and HyperC is asked to delete. "Forget" drops the random number here and asks HyperC until it has deleted everything. A wider text raises `CONSENT_VERSION`, and
older yeses no longer count.

## 13. Who owns which table

`seams.py` holds the common table and the hooks several parts share. `seams_engine.py`, `seams_agents.py` and `seams_chat.py` hold the rows of one
part each. A name stands in one table only; `apply` refuses a second one.
