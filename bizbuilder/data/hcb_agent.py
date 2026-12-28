#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

APP_VERSION = "dev"
TIMEOUT = 180.0
STATE = os.path.join(os.path.expanduser("~"), ".hcb-agent", "state.json")
ENV_FILE = os.path.join(os.path.expanduser("~"), ".config", "hcb-agent", "env")
ENV_KEYS = ("HCB_APP", "HCB_AGENT")
POSIX = os.name == "posix"
_KNOWN = {"app": ""}
OPENER = urllib.request.build_opener()
TOKEN_RE = re.compile(r"/s/[A-Za-z0-9_-]{16,128}")
AGENT = "hcb-agent"
GATEWAY = (502, 503, 504)
NOT_JSON = "not the app's JSON — check HCB_APP (the app's address, or the workspace link with app/ added)"


class Usage(Exception):
    """A usage error: exit 2."""


class Unreachable(Exception):
    """The app did not answer: exit 3."""


class NotTheApp(Exception):
    """An answer that is not the app's (a portal page, a proxy's page): exit 1."""


def app_address(raw: str | None) -> str:
    a = (raw or "").strip()
    if not a:
        raise Usage("set HCB_APP (or --app, or ~/.config/hcb-agent/env) to the app's address: "
                    "http://127.0.0.1:8800 on the app's computer, or the member's workspace link with app/ added")
    if not re.match(r"^https?://", a, re.I):
        raise Usage("the app's address starts with http:// or https://")
    if re.search(r"[\s\x00-\x1f\x7f]", a):
        raise Usage("the app's address holds a space or a control character — check HCB_APP")
    a = a.split("#", 1)[0].rstrip("/")
    if re.search(r"/s/[A-Za-z0-9_-]{16,128}$", a):
        a += "/app"
    return a + "/"


def agent_name(raw: str | None) -> str:
    return " ".join(re.sub(r"[^\w .@()+-]", "", raw or "", flags=re.ASCII).split())[:40].strip() or AGENT


def _token(app: str) -> str:
    m = TOKEN_RE.search(app or "")
    return m.group(0)[3:] if m else ""


def mask(text: str, app: str) -> str:
    for v, rep in ((app, "$HCB_APP/"), (app.rstrip("/"), "$HCB_APP")):
        if v:
            text = text.replace(v, rep)
    text = TOKEN_RE.sub("/s/<workspace-token>", text)
    tok = _token(app)
    return text.replace(tok, "<workspace-token>") if tok else text


def mask_any(text: str) -> str:
    """mask() before the address is known (a usage error): HCB_APP as given (the environment's, or the env file's), and any workspace token."""
    for env in {(os.environ.get("HCB_APP") or "").strip(), _KNOWN["app"]} - {""}:
        for v in sorted({env, env.rstrip("/")} - {""}, key=len, reverse=True):
            text = text.replace(v, "$HCB_APP")
        tok = _token(env)
        if tok:
            text = text.replace(tok, "<workspace-token>")
    return TOKEN_RE.sub("/s/<workspace-token>", text)


def read_env_file(path: str | None = None) -> dict:
    """HCB_APP and HCB_AGENT from the one private env file (lines `export HCB_APP='…'`; ENV_FILE) — {} when it is missing."""
    path = path or ENV_FILE
    try:
        st = os.stat(path)
    except OSError:
        return {}
    if POSIX and st.st_mode & 0o077:
        raise Usage(f"{path.replace(os.path.expanduser('~'), '~', 1)} may be read by others — it holds the workspace "
                    "link: chmod 600 it (and 700 its folder)")
    out = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r"^\s*(?:export\s+)?(HCB_APP|HCB_AGENT)=(.*?)\s*$", line)
                if not m:
                    continue
                v = m.group(2)
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                out[m.group(1)] = v
    except (OSError, UnicodeDecodeError) as e:
        raise Usage(f"cannot read the env file: {getattr(e, 'strerror', None) or e}") from None
    _KNOWN["app"] = out.get("HCB_APP", "").strip()
    return out


class Parser(argparse.ArgumentParser):

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {mask_any(message)}\n")


class Client:
    def __init__(self, app: str, agent: str = "", timeout: float = TIMEOUT):
        self.app, self.agent, self.timeout = app, agent_name(agent), timeout

    def call(self, method: str, path: str, body=None, query: dict | None = None, expect: type = dict):
        """(status, decoded answer) of one call."""
        url = self.app + path.lstrip("/")
        q = {k: v for k, v in (query or {}).items() if v not in (None, "")}
        if q:
            url += "?" + urllib.parse.urlencode(q)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"X-HCB-UI": "1", "X-HCB-Agent": self.agent, "Accept": "application/json",
                   "User-Agent": "hcb-agent/" + APP_VERSION}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with OPENER.open(req, timeout=self.timeout) as r:
                status, answer = r.status, _decode(r.read())
        except urllib.error.HTTPError as e:
            status, answer = e.code, _decode(e.read())
        except (urllib.error.URLError, OSError) as e:
            raise Unreachable(str(getattr(e, "reason", None) or e)) from None
        if status in GATEWAY:
            raise Unreachable(f"HTTP {status} from the gateway — the app may be restarting; try again in a minute")
        if status == 200 and not isinstance(answer, expect):
            raise NotTheApp(NOT_JSON)
        return status, answer


def _decode(raw: bytes):
    text = (raw or b"").decode("utf-8", errors="replace")
    try:
        return json.loads(text) if text.strip() else None
    except ValueError:
        return text


class Out:
    """Everything printed goes through here: masked, and as JSON with --json."""

    def __init__(self, app: str, as_json: bool):
        self.app, self.json = app, as_json

    def line(self, text: str = "", err: bool = False) -> None:
        print(mask(str(text), self.app), file=sys.stderr if err else sys.stdout)

    def data(self, value) -> None:
        self.line(json.dumps(value, indent=2, ensure_ascii=False))

    def items(self, head: str, rows) -> None:
        rows = [r for r in rows or [] if r not in (None, "")]
        if rows:
            self.line(head)
            for r in rows:
                self.line("- " + _text(r))

    def refused(self, status: int, answer) -> int:
        """Every error of a refusal; exit 1."""
        detail = answer.get("detail", answer) if isinstance(answer, dict) else answer
        errs = detail.get("errors") if isinstance(detail, dict) else None
        if isinstance(errs, list) and errs:
            lines = [str(e) for e in errs]
        elif isinstance(detail, dict) and isinstance(detail.get("message"), str):
            lines = [detail["message"]]
        elif isinstance(detail, dict) and isinstance(detail.get("detail"), str):
            lines = [detail["detail"] + (f" ({detail['code']})" if detail.get("code") else "")]
        elif isinstance(detail, str) and detail.lstrip().startswith("<"):
            lines = [NOT_JSON + " — the answer was a web page"]
        else:
            lines = [detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)]
        if self.json:
            self.data({"ok": False, "status": status, "errors": lines})
        else:
            self.line(f"Refused (HTTP {status}):" if status != 200 else "Refused:", err=True)
            for e in lines:
                self.line("- " + e, err=True)
        return 1


def _when(v) -> str:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(v))
    return str(v or "")


def _quiet(s) -> str:
    """Seconds without a word from a robot, in words."""
    s = int(s or 0)
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{s // 60} min" if s >= 60 else f"{s} s"


def _text(r) -> str:
    if not isinstance(r, dict):
        return str(r)
    words = next((str(r[k]) for k in ("text", "title", "label", "summary", "headline", "name") if r.get(k)), None)
    if words is None:
        return json.dumps(r, ensure_ascii=False)
    head = [f"#{r['id']}"] if r.get("id") not in (None, "") else []
    if r.get("at") not in (None, ""):
        head.append(_when(r["at"]))
    if r.get("kind"):
        head.append(f"[{r['kind']}]")
    act = r.get("action")
    if isinstance(act, dict):
        act = act.get("label") or act.get("text") or act.get("url")
    return " ".join(head + [words] + ([f"→ {act}"] if act else []))



def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = None
    if not isinstance(d, dict) or not isinstance(d.get("cursors"), dict):
        return {"cursors": {}, "due": {}}
    return {"cursors": d["cursors"], "due": d["due"] if isinstance(d.get("due"), dict) else {}}


def save_state(path: str, state: dict) -> None:
    keep = {"cursors": {str(k): v for k, v in state.get("cursors", {}).items() if isinstance(v, (str, int, float))},
            "due": {str(k): v for k, v in state.get("due", {}).items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)}}
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(keep, fh, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise



def _definition(path: str):
    try:
        if path == "-":
            text = sys.stdin.read()
        else:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise Usage(f"cannot read {path}: {getattr(e, 'strerror', None) or e}") from None
    try:
        return json.loads(text, parse_constant=_no_constant)
    except ValueError:
        return text


def _no_constant(name: str):
    """NaN and Infinity are not JSON: the file is then sent as text (the app says what is wrong with it)."""
    raise ValueError(name)


def cmd_setup_info(c: Client, o: Out, a) -> int:
    st, d = c.call("GET", "api/setup")
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    cc = d.get("can_create") or {}
    lim = d.get("limits") or {}
    o.line(f"version: {d.get('version')} (app {d.get('app_version')})")
    o.line(f"can_create: {'yes' if cc.get('ok') else 'no'}" + (f" — {cc['why']}" if cc.get("why") else ""))
    o.line(f"daily: {lim.get('used_24h')} of {lim.get('daily')} in 24 h; definition: at most {lim.get('definition_kb')} KB")
    o.line(f"guide: {d.get('guide_url')}")
    o.items("params:", [f"{p.get('key')} — {p.get('label')}: {p.get('help')}" for p in d.get("params") or []
                        if isinstance(p, dict)])
    o.items("execution_kinds:", [f"{k} — {v}" for k, v in (d.get("execution_kinds_help") or {}).items()]
            or d.get("execution_kinds"))
    return 0


def cmd_setup_example(c: Client, o: Out, a) -> int:
    st, d = c.call("GET", "api/setup")
    if st != 200:
        return o.refused(st, d)
    o.data(d.get("schema") if a.setup_cmd == "schema" else d.get("example"))
    return 0


def _preview(o: Out, p: dict) -> None:
    o.line("Preview:")
    o.line(p.get("summary") or "")
    for ln in p.get("lines") or []:
        if isinstance(ln, dict):
            o.line(f"- {ln.get('label')}: {ln.get('text')}")


def cmd_setup_validate(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", "api/setup/validate", {"definition": _definition(a.file)})
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0 if d.get("ok") else 1
    o.line(f"ok: {'true' if d.get('ok') else 'false'}")
    o.items("Errors:", d.get("errors"))
    o.items("Warnings:", d.get("warnings"))
    if isinstance(d.get("preview"), dict):
        _preview(o, d["preview"])
    return 0 if d.get("ok") else 1


def cmd_setup_create(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", "api/setup/markets", {"definition": _definition(a.file)})
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    for k in ("created", "business_id", "market_id", "setup_key"):
        v = d.get(k)
        o.line(f"{k}: {json.dumps(v) if isinstance(v, bool) else v}")
    if d.get("said"):
        o.line(d["said"])
    o.items("Links:", [f"{k}: {v}" for k, v in (d.get("links") or {}).items()])
    o.items("Next:", d.get("next"))
    return 0


def cmd_setup_show(c: Client, o: Out, a) -> int:
    st, d = c.call("GET", f"api/businesses/{_seg(a.business)}/setup")
    if st != 200:
        return o.refused(st, d)
    if not o.json and d.get("notice"):
        o.line(d["notice"])
    o.data(d if o.json else {"setup": d.get("setup"), "definition": d.get("definition")})
    return 0


def _dig(d, *keys):
    """d[k1][k2]… — None where a level is missing or not an object."""
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return d


def _list(v) -> list:
    return v if isinstance(v, list) else []


LABEL_KEYS = ("observed", "calculated", "speculated", "ours", "unstated", "none")


def _step_line(s: dict) -> str:
    label, state, line = s.get("label"), s.get("state"), s.get("line")
    if not line:
        return f"{s.get('title')} ({state})" + (f": {label}" if label else "")
    head = label if label and label not in (state, "done") else state
    return f"{s.get('title')} ({head}): {line}"


def print_digest(o: Out, d: dict, bid: str) -> None:
    """The digest in the app's own words: what changed, what needs someone, how the robot and its data are doing, the member's instructions, the spend, and when to look again."""
    o.line(f"{d.get('name') or bid} — {d.get('headline') or ''}".rstrip(" —"))
    if d.get("since_note"):
        o.line(d["since_note"])
    st = d.get("state") if isinstance(d.get("state"), dict) else {}
    if st:
        o.line("State: " + "; ".join(str(x) for x in (
            st.get("stage_title"),
            st.get("status_label") and (st["status_label"] + (f" — {st['status_reason']}" if st.get("status_reason")
                                                              else "")),
            st.get("switches"), _dig(st, "progress", "message"),
            st.get("next_menu") and f"next menu: {st['next_menu']}", st.get("robot_idle"),
            _dig(st, "fit_left", "line")) if x))
    o.items("Attention:", [_text(x) + (" (the member's)" if x.get("who") == "member" else "")
                           for x in _list(d.get("attention")) if isinstance(x, dict)])
    o.items("Changes:", d.get("changes"))
    robots = []
    for r in _list(d.get("robots")):
        if not isinstance(r, dict):
            continue
        parts = [" ".join(x for x in (r.get("kind") and f"[{r['kind']}]", str(r.get("title") or r.get("run_id")),
                                      r.get("status") and f"— {r['status']}") if x)]
        if r.get("silent_s") is not None:
            parts.append(f"silent {_quiet(r['silent_s'])}")
        last = _dig(r, "last", "text")
        robots.append("; ".join(parts) + (f"\n    last: {last}" if last else ""))
    o.items("Robots:", robots)
    runs = []
    for r in _list(d.get("last_runs")):
        if not isinstance(r, dict):
            continue
        line = " ".join(x for x in (str(r.get("title") or r.get("run_id")), r.get("status") and f"— {r['status']}")
                        if x)
        for k in ("error", "signal_reason", "summary"):
            if r.get(k):
                line += f"\n    {k}: {r[k]}"
        runs.append(line)
    o.items("Last runs:", runs)
    qs = []
    for q in _list(d.get("questions")):
        if not isinstance(q, dict):
            continue
        line = f"#{q.get('id')} {q.get('title')}"
        if q.get("answer_by_label"):
            line += f"\n    answer by: {q['answer_by_label']}" + (f" ({q['answer_by_trigger']})"
                                                                  if q.get("answer_by_trigger") else "")
        if q.get("body"):
            line += f"\n    {q['body']}"
        if q.get("options"):
            line += "\n    options: " + " | ".join(str(x) for x in q["options"])
        if q.get("wait_label"):
            line += f"\n    {q['wait_label']}"
        qs.append(line)
    o.items("Questions:", qs)
    o.items("Checklist:", d.get("checklist"))
    if d.get("tasks_more"):
        o.line(str(d["tasks_more"]))
    data = d.get("data") if isinstance(d.get("data"), dict) else {}
    said = "; ".join(str(x) for x in (data.get("phase"), data.get("summary"), data.get("last_error")) if x)
    if said:
        o.line("Data: " + said)
        o.items("  sources:", [f"{s.get('name')} — {s.get('status')}" + (f", {s['rows']} rows" if s.get("rows") else "")
                               + (f" — {s['error']}" if s.get("error") else "")
                               for s in _list(data.get("sources")) if isinstance(s, dict)])
        o.items("  issues:", data.get("issues"))
        o.items("  next steps:", data.get("next_steps"))
        rows = data.get("rows") if isinstance(data.get("rows"), dict) else {}
        if any(v is not None for v in rows.values()):
            o.line("  rows: " + ", ".join(f"{k} {v}" for k, v in rows.items() if v is not None))
        o.items("  failing collectors:", [f"#{x.get('id')} {x.get('name')} — {x.get('failures')} failures, exit "
                                          f"{x.get('last_exit')}" for x in _list(_dig(data, "collectors", "failing"))
                                          if isinstance(x, dict)])
        o.items("  overdue collectors:", [f"#{x.get('id')} {x.get('name')} — {x.get('label')}"
                                          for x in _list(_dig(data, "collectors", "overdue")) if isinstance(x, dict)])
    lab = data.get("labels") if isinstance(data.get("labels"), dict) else {}
    counts = ", ".join(f"{k} {lab[k]}" for k in LABEL_KEYS if isinstance(lab.get(k), (int, float)))
    if lab.get("label") or counts:
        o.line("Outcomes: " + str(lab.get("label") or counts))
    o.items("Data steps:", [_step_line(s) for s in _list(data.get("steps")) if isinstance(s, dict)])
    ap = d.get("applicability") if isinstance(d.get("applicability"), dict) else {}
    checks = [str(_dig(ap, c, "line")) for c in ("design", "pipeline") if _dig(ap, c, "line")]
    if checks:
        o.line("Applicability: " + "; ".join(checks))
        if ap.get("required"):
            o.line(f"  required again: {ap['required']}")
        w = ap.get("waiting") if isinstance(ap.get("waiting"), dict) else {}
        if w.get("id"):
            o.line(f"  waits for the member: question #{w['id']}" + (f" {w['title']}" if w.get("title") else "")
                   + " — going ahead anyway, or what to change, is theirs alone")
    sc = d.get("scheme") if isinstance(d.get("scheme"), dict) else {}
    if sc.get("line"):
        o.line(f"Scheme: {sc['line']}" + (f" — out of date: {sc['stale']}" if sc.get("stale") else ""))
        for st in (sc.get("steps") or [])[:30]:
            if isinstance(st, dict):
                o.line(f"  {st.get('n')}. {st.get('party')} [{st.get('side')}]" + (f" {st['url']}" if st.get("url") else "")
                       + (f" — next: {st['next']}" if st.get("next") else ""))
        for w in sc.get("warnings") or []:
            o.line(f"  worth a look: {w}")
    ins = d.get("instrument") if isinstance(d.get("instrument"), dict) else {}
    if ins.get("line"):
        o.line(f"Instrument: {ins['line']}" + (" — a new version since your last check" if ins.get("changed") else ""))
        if ins.get("violation_line"):
            o.line(f"  {ins['violation_line']}")
        if ins.get("changed") and ins.get("paragraph"):
            o.line(f"  paragraph: {ins['paragraph']}")
        if isinstance(ins.get("cycle"), dict) and ins["cycle"].get("words"):
            o.line(f"  capital freeze control: {ins['cycle']['words']} ({ins['cycle'].get('source')})")
        for key in ("change", "proposal", "draft"):
            v = ins.get(key)
            if isinstance(v, dict) and (v.get("line") or v.get("text")):
                o.line(f"  {v.get('line') or v.get('text')}")
    disc = d.get("discovery") if isinstance(d.get("discovery"), dict) else {}
    files = []
    for f in disc.values():
        if not isinstance(f, dict):
            continue
        if not f.get("exists"):
            files.append(f"{f.get('path')}: {f.get('text') or 'missing'}")
            continue
        line = f"{f.get('path')}: " + ("changed since your last check" if f.get("changed") else "unchanged")
        if f.get("headings"):
            line += "\n    " + "\n    ".join(str(h) for h in f["headings"])
        files.append(line)
    o.items("Discovery:", files)
    instr = d.get("instructions") if isinstance(d.get("instructions"), dict) else {}
    o.items("Decisions:", instr.get("decisions"))
    o.items("Steers:", [f"{_when(s.get('at'))} {s.get('by')}: {s.get('text')}" for s in _list(instr.get("steers"))
                        if isinstance(s, dict)])
    notes = instr.get("notes") if isinstance(instr.get("notes"), dict) else {}
    o.items("Notes:", [f"#{n.get('id')} {n.get('line') or n.get('status')}"
                       + (f" — from {n['by']}" if n.get("by") else "") + f": {n.get('text')}"
                       for k in ("pending", "read") for n in _list(notes.get(k)) if isinstance(n, dict)])
    if notes.get("how"):
        o.line(f"  ({notes['how']})")
    spend = d.get("spend") if isinstance(d.get("spend"), dict) else {}
    if spend.get("label") or spend.get("cap_label"):
        o.line("Spend: " + "; ".join(str(x) for x in (spend.get("label"), spend.get("cap_label")) if x))
    o.items("Not read this time:", d.get("errors"))
    if d.get("next_check_s") is not None:
        o.line(f"next_check_s: {d['next_check_s']}" + (f" — {d['next_check_why']}" if d.get("next_check_why") else ""))


def cmd_digest(c: Client, o: Out, a) -> int:
    state = load_state(a.state_path)
    since = a.since if a.since is not None else (None if a.all else state["cursors"].get(a.business))
    st, d = c.call("GET", f"api/businesses/{_seg(a.business)}/digest", query={"since": since})
    if st != 200:
        return o.refused(st, d)
    if d.get("cursor") not in (None, ""):
        state["cursors"][a.business] = d["cursor"]
    if isinstance(d.get("next_check_s"), (int, float)) and not isinstance(d.get("next_check_s"), bool):
        state["due"][a.business] = round(time.time() + float(d["next_check_s"]))
    save_state(a.state_path, state)
    if o.json:
        o.data(d)
        return 0
    print_digest(o, d, a.business)
    return 0


def cmd_note(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", f"api/businesses/{_seg(a.business)}/notes", {"text": a.text})
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    note = d.get("note")
    o.line(d.get("said") or (_text(note) if isinstance(note, dict) else "ok: true"))
    return 0


def cmd_steer(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", f"api/businesses/{_seg(a.business)}/action", {"action": "steer", "steer": a.text})
    if st != 200:
        return o.refused(st, d)
    if d.get("ok") is False:
        return o.refused(st, d.get("detail") or d)
    if o.json:
        o.data(d)
    else:
        o.line(f"ok: true — run {d.get('run_id')}" if d.get("run_id") else "ok: true")
    return 0


def cmd_questions(c: Client, o: Out, a) -> int:
    st, d = c.call("GET", f"api/businesses/{_seg(a.business)}/tasks", query={"list": "question"}, expect=list)
    if st != 200:
        return o.refused(st, d)
    rows = [t for t in d if isinstance(t, dict) and t.get("status") == "open"]
    if o.json:
        o.data(rows)
        return 0
    for t in rows:
        o.line(f"{t.get('number_label') or '#' + str(t.get('id'))} {t.get('title')}")
        if t.get("answer_by_label"):
            o.line(f"  answer by: {t['answer_by_label']}"
                   + (f" ({t['answer_by_trigger']})" if t.get("answer_by_trigger") else ""))
        if t.get("body"):
            o.line("  " + str(t["body"]).replace("\n", "\n  "))
        if t.get("options"):
            o.line("  options: " + " | ".join(str(x) for x in t["options"]))
        if t.get("wait_label"):
            o.line("  " + str(t["wait_label"]))
        if isinstance(t.get("action"), dict) and t["action"].get("label"):
            o.line(f"  → {t['action']['label']}")
    return 0


def cmd_answer(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", f"api/tasks/{_seg(a.task)}/answer", {"answer": a.text})
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
    else:
        o.line("ok: true" + (f" — {d['said']}" if d.get("said") else ""))
    return 0


def cmd_improve(c: Client, o: Out, a) -> int:
    body = {"title": a.title, "problem": a.problem, "proposal": a.proposal}
    for k, v in (("evidence", a.evidence), ("area", a.area), ("business_id", a.business), ("impact", a.impact)):
        if v is not None:
            body[k] = v
    st, d = c.call("POST", "api/improvements", body)
    if st != 200:
        return o.refused(st, d)
    imp = d.get("improvement") if isinstance(d.get("improvement"), dict) else {}
    failed = imp.get("status") == "failed"
    if o.json:
        o.data(d)
        return 1 if failed else 0
    if imp:
        o.line(" ".join(str(x) for x in (f"#{imp.get('id')}", f"[{imp.get('status')}]", imp.get("title")) if x),
               err=failed)
    if d.get("said"):
        o.line(d["said"], err=failed)
    if not imp and not d.get("said"):
        o.data(d)
    return 1 if failed else 0


def _switched(o: Out, d: dict) -> None:
    """A pause's or a resume's answer (the business as the app reads it now): its status and why, in its words."""
    o.line(f"status: {d.get('status')}" + (f" — {d['status_reason']}" if d.get("status_reason") else ""))
    flags = d.get("flags") if isinstance(d.get("flags"), dict) else {}
    if flags.get("line"):
        o.line(str(flags["line"]))


def cmd_pause(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", f"api/businesses/{_seg(a.business)}/pause", {})
    if st != 200:
        return o.refused(st, d)
    o.data(d) if o.json else _switched(o, d)
    return 0


def cmd_resume(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", f"api/businesses/{_seg(a.business)}/resume", {"steer": a.text} if a.text else {})
    if st != 200:
        return o.refused(st, d)
    o.data(d) if o.json else _switched(o, d)
    return 0


def cmd_withdraw(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", f"api/notes/{_seg(a.note)}/withdraw", {})
    if st != 200:
        return o.refused(st, d)
    o.data(d) if o.json else o.line(d.get("said") or "ok: true")
    return 0


def cmd_comment(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", f"api/improvements/{_seg(a.improvement)}/comment", {"text": a.text})
    if st != 200:
        return o.refused(st, d)
    o.data(d) if o.json else o.line(d.get("said") or "ok: true")
    return 0


EVENT_CLIP = 1500


def cmd_events(c: Client, o: Out, a) -> int:
    st, d = c.call("GET", f"api/runs/{_seg(a.run)}/events", query={"tail": a.tail}, expect=list)
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    for e in d:
        if not isinstance(e, dict) or e.get("kind") in ("state", "usage"):
            continue
        text = str(e.get("text") or "")
        text = text if len(text) <= EVENT_CLIP else text[:EVENT_CLIP - 1] + "…"
        o.line(f"#{e.get('id')} {_when(e.get('ts'))} [{e.get('kind')}] {text}")
    return 0


def cmd_due(a, state_path: str) -> int:
    """Exit 0 when the business's next check is due (its last digest's next_check_s has passed, or it never had one), else 1 and when — a scheduled job runs the agent only then (the setup guide's check.sh)."""
    due = load_state(state_path)["due"].get(a.business)
    now = time.time()
    if not isinstance(due, (int, float)) or now >= due:
        print(f"due: the check of {a.business} is due now")
        return 0
    mins = max(1, round((due - now) / 60))
    print(f"not due: the next check of {a.business} is due at {_when(due)} (in {mins} min) — its digest's next_check_s")
    return 1


def _seg(v: str) -> str:
    """One path segment (an id), quoted."""
    return urllib.parse.quote(str(v), safe="")



LEVEL_WORDS = {"production": "supported", "testing": "in testing", "unsupported": "NOT SUPPORTED YET (gray)"}
GLOSSARY_SEP = " — "


def _number_or_text(v: str):
    s = v.strip()
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    try:
        f = float(s)
    except ValueError:
        return s
    return f if f == f and f not in (float("inf"), float("-inf")) else s


def _pairs(items, flag: str) -> dict:
    out = {}
    for it in items or []:
        k, sep, v = str(it).partition("=")
        if not sep or not k.strip():
            raise Usage(f"{flag} takes KEY=VALUE — got {it!r}")
        out[k.strip()] = _number_or_text(v)
    return out


def _config(a) -> dict:
    """The configuration `instrument check` and `instrument draft` give: only what was given (check's why too)."""
    body = {"route": a.route}
    for k in ("shortname", "preset", "paragraph", "why"):
        if getattr(a, k, None):
            body[k] = getattr(a, k)
    params, obs = _pairs(a.param, "--param"), _pairs(a.obs, "--obs")
    if params:
        body["params"] = params
    if obs:
        body["observations"] = obs
    return body


def _level(v) -> str:
    return LEVEL_WORDS.get(v, str(v or ""))


def cmd_instrument_guide(c: Client, o: Out, a) -> int:
    st, d = c.call("GET", "api/instruments/guide")
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    o.line(str(d.get("glossary" if a.glossary else "guide") or "").rstrip("\n"))
    return 0


def glossary_entries(text: str) -> list:
    """(section, term, definition) of every `term — definition` line of the glossary, in its order."""
    out, sec = [], ""
    for line in str(text or "").split("\n"):
        if GLOSSARY_SEP in line:
            term, _, d = line.partition(GLOSSARY_SEP)
            out.append((sec, term.strip(), d.strip()))
        elif line.strip():
            sec = line.strip()
    return out


def cmd_instrument_define(c: Client, o: Out, a) -> int:
    term = " ".join(a.term).strip()
    st, d = c.call("GET", "api/instruments/guide")
    if st != 200:
        return o.refused(st, d)
    rows = glossary_entries(d.get("glossary"))
    hits = [r for r in rows if r[1] == term] or [r for r in rows if term.lower() in r[1].lower()][:30]
    if o.json:
        o.data({"term": term, "definitions": [{"section": s, "term": t, "definition": x} for s, t, x in hits]})
        return 0 if hits else 1
    if not hits:
        o.line(f"{term!r} is not a term of the glossary — `instrument guide --glossary` prints it whole", err=True)
        return 1
    for s, t, x in hits:
        o.line(f"{t} — {x}" + (f"  ({s})" if s else ""))
    return 0


def cmd_instrument_routes(c: Client, o: Out, a) -> int:
    q = {"base": a.base, "family": a.family, "buy": a.buy, "sell": a.sell, "preset": a.preset,
         "presets": "true" if a.presets else None, "page": a.page or None}
    st, d = c.call("GET", "api/instruments/routes", query=q)
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    if "presets" in d:
        o.line(f"{d.get('count')} named presets")
        for p in _list(d.get("presets")):
            if isinstance(p, dict):
                o.line(f"- {p.get('preset')} — {p.get('title')}: {p.get('route')} ({p.get('shortname')}; "
                       f"{_level(p.get('support'))})" + (f" — NEVER ALLOWED: {p['never_allowed']}"
                                                          if p.get("never_allowed") else ""))
        return 0
    if "families" in d:
        o.line(f"{d.get('count')} policy families, {d.get('routes_total')} routes in all — {d.get('how') or ''}"
               .rstrip(" —"))
        for f in _list(d.get("families")):
            if isinstance(f, dict):
                o.line(f"- F{f.get('F')} {f.get('family')} [{f.get('base')}] — {f.get('title')}: "
                       f"{f.get('operations')}, {f.get('close_rule')}; {f.get('routes')} routes; "
                       f"{_level(f.get('support'))}")
        return 0
    f = d.get("family") if isinstance(d.get("family"), dict) else {}
    o.line(f"F{f.get('F')} {f.get('id')} — {f.get('title')} ({_level(f.get('support'))})")
    if f.get("policy"):
        o.line(str(f["policy"]))
    if f.get("support_note"):
        o.line(f"support: {f['support_note']}")
    if f.get("terms"):
        o.line("terms: " + ", ".join(str(t) for t in f["terms"]))
    page, pages = int(d.get("page") or 0), int(d.get("pages") or 0)
    o.line(f"{d.get('count')} routes" + (f" — page {page + 1} of {pages}" if pages > 1 else "")
           + (f" (the next: --page {page + 1})" if page + 1 < pages else ""))
    for r in _list(d.get("routes")):
        if isinstance(r, dict):
            o.line(f"- {r.get('route')} — {r.get('shortname')} ({_level(r.get('support'))})")
    return 0


def cmd_instrument_check(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", "api/instruments/check", _config(a))
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0 if d.get("ok") else 1
    if d.get("route"):
        o.line(f"{d.get('title')} — route {d.get('route')}, instrument_shortname {d.get('shortname')}; "
               f"{_level(d.get('support'))}" + (f": {d['support_note']}" if d.get("support_note") else ""))
        if d.get("unbound"):
            o.line("unbound: " + ", ".join(str(t) for t in d["unbound"]))
        for row in _list(d.get("brief")):
            if isinstance(row, list) and len(row) == 2:
                o.line(f"- {row[0]}: {row[1]}")
    if not d.get("ok"):
        return o.refused(200, {"errors": d.get("errors") or []})
    return 0


def cmd_instrument_show(c: Client, o: Out, a) -> int:
    st, d = c.call("GET", f"api/businesses/{_seg(a.business)}/instrument")
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    print_instrument(o, d)
    return 0


def _cfg_line(v: dict) -> str:
    return f"{v.get('title') or v.get('route')} — route {v.get('route')} ({v.get('shortname')})"


def print_instrument(o: Out, d: dict) -> None:
    """The Instrument tab's view (GET …/instrument, and every write's answer) in the app's own words."""
    cur = d.get("current") if isinstance(d.get("current"), dict) else None
    if cur:
        o.line(f"Instrument v{cur.get('version')}: {_cfg_line(cur)} — "
               f"{cur.get('support_label') or cur.get('support')}; {cur.get('by_label') or ''}".rstrip("; "))
        if cur.get("violation_line"):
            o.line(f"  {cur['violation_line']}")
        if cur.get("pending_line"):
            o.line(f"  {cur['pending_line']}")
        if cur.get("preset"):
            o.line(f"  preset: {cur['preset']}" + (f" — {cur['preset_title']}" if cur.get("preset_title") else ""))
        for k, v in (cur.get("params") or {}).items():
            o.line(f"  {k} = {v}")
        if cur.get("unbound"):
            o.line("  unbound: " + ", ".join(str(t) for t in cur["unbound"]))
        for k, v in (cur.get("observations") or {}).items():
            o.line(f"  observed {k}: {v}")
        if cur.get("paragraph"):
            o.line(f"  paragraph: {cur['paragraph']}")
        if cur.get("comment"):
            o.line(f"  comment: {cur['comment']}")
    else:
        o.line(str(d.get("none_line") or "No instrument recorded yet."))
    cyc = d.get("cycle") if isinstance(d.get("cycle"), dict) else {}
    if cyc.get("line"):
        o.line(f"Capital freeze control: {cyc['line']}" + (f" {cyc['write_off']}" if cyc.get("write_off") else ""))
    ch = d.get("change") if isinstance(d.get("change"), dict) else None
    if ch and ch.get("text"):
        o.line(f"Rebuilding: {ch['text']}" + (f" {ch['wait']}" if ch.get("wait") else ""))
    p = d.get("proposal") if isinstance(d.get("proposal"), dict) else None
    if p:
        o.line(f"The robot proposes: {_cfg_line(p)}" + (f" — {p['why']}" if p.get("why") else "")
               + " — the member applies it (their own click), opens it as a draft or dismisses it")
    dr = d.get("draft") if isinstance(d.get("draft"), dict) else None
    if dr:
        o.line(f"Draft: {_cfg_line(dr) if dr.get('route') else '(no single route yet)'} — "
               f"{dr.get('support_label') or ''}; {dr.get('by_label') or ''}".rstrip("; —"))
        o.items("  errors:", dr.get("errors"))
        if dr.get("comment"):
            o.line(f"  comment: {dr['comment']}")
        ass = dr.get("assessment") if isinstance(dr.get("assessment"), dict) else None
        if ass:
            o.line(f"  assessment: {ass.get('verdict_label')} — {ass.get('headline')}"
                   + (" (out of date: assess it again)" if ass.get("stale") else ""))
        if dr.get("plan_words"):
            o.line(f"  commit: {dr['plan_words']}")
        if dr.get("commit_why"):
            o.line(f"  not yet: {dr['commit_why']}")
    hist = _list(d.get("history"))
    if hist:
        o.line(f"Earlier versions: {len(hist)}")


def _commentary(c: Client, bid: str) -> str:
    """The member's commentary a new draft keeps when --comment is not given: the draft's (their work in progress), else the current instrument's — never lost to a draft that only changes the terms."""
    st, v = c.call("GET", f"api/businesses/{_seg(bid)}/instrument")
    if st != 200 or not isinstance(v, dict):
        return ""
    for part in ("draft", "current"):
        if isinstance(v.get(part), dict):
            return str(v[part].get("comment") or "")
    return ""


def cmd_instrument_draft(c: Client, o: Out, a) -> int:
    cfg = _config(a)
    st, chk = c.call("POST", "api/instruments/check", cfg)
    if st != 200:
        return o.refused(st, chk)
    if not chk.get("ok") or not chk.get("route"):
        return o.refused(200, {"errors": chk.get("errors") or ["route: not a route of the grammar"]})
    state = {"pins": {}, "steps": [], "context": cfg.get("observations") or {}, "params": cfg.get("params") or {},
             "id": chk["route"], "preset": cfg.get("preset") or ""}
    body = {"state": state, "route": chk["route"],
            "comment": a.comment if a.comment is not None else _commentary(c, a.business)}
    st, d = c.call("PUT", f"api/businesses/{_seg(a.business)}/instrument/draft", body)
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    o.line("Draft saved — nothing changes until it is assessed and committed.")
    print_instrument(o, d)
    return 0


def cmd_instrument_discard(c: Client, o: Out, a) -> int:
    st, d = c.call("DELETE", f"api/businesses/{_seg(a.business)}/instrument/draft")
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    o.line("Draft discarded — the current instrument stays as it is.")
    return 0


def cmd_instrument_assess(c: Client, o: Out, a) -> int:
    st, d = c.call("POST", f"api/businesses/{_seg(a.business)}/instrument/assess", {"again": True} if a.again else {})
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    x = d.get("assessment") if isinstance(d.get("assessment"), dict) else {}
    o.line(f"{x.get('verdict_label')}: {x.get('headline')}" + (" (an assessment made earlier)" if d.get("cached") else ""))
    if x.get("meaning"):
        o.line("\n" + str(x["meaning"]) + "\n")
    for k, head in (("fits", "Why it fits:"), ("risks", "Risks:"), ("changes", "What would change:"),
                    ("data_needed", "Data it needs:")):
        o.items(head, x.get(k))
    if x.get("p34"):
        o.line(f"P34: {x['p34']}")
    return 0


PLAN_WORDS = {"change": "the robots rebuild the market for it from Discover (a business change)",
              "terms": "the robots rebuild the line item, the labels and the menus for the new terms (a business "
                       "change from Assemble)",
              "covered": "the business change that already waits to rebuild the market carries it",
              "record": "the robots build the business for it",
              "note": "recorded at once; nothing is rebuilt",
              "revert": "back to the instrument the market is built for: the business change that waited to rebuild "
                        "it is cancelled; nothing is rebuilt"}


def cmd_instrument_commit(c: Client, o: Out, a) -> int:
    """Commit the draft."""
    path = f"api/businesses/{_seg(a.business)}/instrument"
    st, v = c.call("GET", path)
    dr = (v.get("draft") if st == 200 and isinstance(v, dict) else None) or {}
    st, d = c.call("POST", path + "/commit", {"override": True} if a.override else {})
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    plan = d.get("plan")
    words = (dr.get("plan_words") if isinstance(dr, dict) and dr.get("plan") == plan else "") or \
        PLAN_WORDS.get(plan, str(plan))
    o.line(f"Committed: version {d.get('version')} — {words}")
    return 0


def cmd_instrument_proposal(c: Client, o: Out, a) -> int:
    path = f"api/businesses/{_seg(a.business)}/instrument/proposal"
    st, d = c.call("POST", path + "/open") if a.action == "open" else c.call("DELETE", path)
    if st != 200:
        return o.refused(st, d)
    if o.json:
        o.data(d)
        return 0
    o.line("The robot's proposal is now the draft — assess it, then commit it or discard it." if a.action == "open"
           else "The robot's proposal was dismissed — the current instrument stays as it is.")
    if a.action == "open":
        print_instrument(o, d)
    return 0


COMMANDS = {("setup", "info"): cmd_setup_info, ("setup", "example"): cmd_setup_example,
            ("setup", "schema"): cmd_setup_example, ("setup", "validate"): cmd_setup_validate,
            ("setup", "create"): cmd_setup_create, ("setup", "show"): cmd_setup_show,
            ("digest", None): cmd_digest, ("note", None): cmd_note, ("steer", None): cmd_steer,
            ("questions", None): cmd_questions, ("answer", None): cmd_answer, ("improve", None): cmd_improve,
            ("pause", None): cmd_pause, ("resume", None): cmd_resume, ("withdraw", None): cmd_withdraw,
            ("comment", None): cmd_comment, ("events", None): cmd_events,
            ("instrument", "guide"): cmd_instrument_guide, ("instrument", "define"): cmd_instrument_define,
            ("instrument", "routes"): cmd_instrument_routes, ("instrument", "check"): cmd_instrument_check,
            ("instrument", "show"): cmd_instrument_show, ("instrument", "draft"): cmd_instrument_draft,
            ("instrument", "discard"): cmd_instrument_discard, ("instrument", "assess"): cmd_instrument_assess,
            ("instrument", "commit"): cmd_instrument_commit, ("instrument", "proposal"): cmd_instrument_proposal}


def parser() -> argparse.ArgumentParser:
    common = Parser(add_help=False)
    common.add_argument("--app", default=argparse.SUPPRESS, help="the app's address (default: $HCB_APP)")
    common.add_argument("--agent", default=argparse.SUPPRESS,
                        help=f"your name, sent as X-HCB-Agent (default: $HCB_AGENT, else {AGENT})")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="print the app's raw answer (the address masked)")
    common.add_argument("--state", dest="state_path", default=argparse.SUPPRESS,
                        help=f"the digest cursors' file (default: {STATE})")
    common.add_argument("--timeout", type=float, default=argparse.SUPPRESS, help=f"seconds (default {TIMEOUT:g})")
    p = Parser(prog="hcb-agent.py", parents=[common], allow_abbrev=False,
               description="Set up a market in HyperC Business Builder, watch its robot and help it (the setup guide: "
                           "$HCB_APP/setup.md).")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")
    sub.required = True
    s = sub.add_parser("setup", parents=[common], help="the market definition: info, example, schema, validate, "
                                                        "create, show")
    ss = s.add_subparsers(dest="setup_cmd", metavar="SETUP_COMMAND")
    ss.required = True
    ss.add_parser("info", parents=[common], help="the format, the limits, whether a market can be created now")
    ss.add_parser("example", parents=[common], help="print a complete example definition (JSON)")
    ss.add_parser("schema", parents=[common], help="print the definition's JSON Schema")
    for name, what in (("validate", "check a definition: every problem, the warnings, the preview"),
                       ("create", "create the market and its business from a definition")):
        x = ss.add_parser(name, parents=[common], help=what)
        x.add_argument("file", metavar="FILE", help="the definition (JSON); - reads it from stdin")
    x = ss.add_parser("show", parents=[common], help="how a business was set up, and its definition")
    x.add_argument("business", metavar="BID")
    x = sub.add_parser("digest", parents=[common], help="what changed since your last check")
    x.add_argument("business", metavar="BID")
    x.add_argument("--since", default=None, help="this cursor instead of the one kept in the state file")
    x.add_argument("--all", action="store_true", help="from the start, not since the last check")
    for name, what in (("note", "advice for the robot's next step (never interrupts)"),
                       ("steer", "the robot stops its step and acts on this now")):
        x = sub.add_parser(name, parents=[common], help=what)
        x.add_argument("business", metavar="BID")
        x.add_argument("text", metavar="TEXT")
    x = sub.add_parser("questions", parents=[common], help="the robot's open questions")
    x.add_argument("business", metavar="BID")
    x = sub.add_parser("answer", parents=[common], help="answer a question — only what the member already decided")
    x.add_argument("task", metavar="TASK_ID")
    x.add_argument("text", metavar="TEXT")
    x = sub.add_parser("withdraw", parents=[common], help="take a note back before the robot reads it")
    x.add_argument("note", metavar="NOTE_ID")
    for name, what in (("pause", "switch the business off (before editing its folder by hand)"),
                       ("resume", "switch it on again, with an optional comment for the robot")):
        x = sub.add_parser(name, parents=[common], help=what)
        x.add_argument("business", metavar="BID")
        if name == "resume":
            x.add_argument("text", metavar="TEXT", nargs="?", default=None)
    x = sub.add_parser("events", parents=[common], help="what a run did: its newest events")
    x.add_argument("run", metavar="RUN_ID")
    x.add_argument("--tail", type=int, default=50, help="how many of its newest events (default 50, at most 2000)")
    x = sub.add_parser("comment", parents=[common], help="add evidence to an improvement proposal")
    x.add_argument("improvement", metavar="IMP_ID")
    x.add_argument("text", metavar="TEXT")
    x = sub.add_parser("due", parents=[common], help="exit 0 when the business's next check is due (else 1, and when)")
    x.add_argument("business", metavar="BID")
    s = sub.add_parser("instrument", parents=[common], allow_abbrev=False,
                       help="the instrument: guide, define, routes, check, show, draft, discard, assess, commit, "
                            "proposal")
    ins = s.add_subparsers(dest="instrument_cmd", metavar="INSTRUMENT_COMMAND")
    ins.required = True
    x = ins.add_parser("guide", parents=[common], help="the authoring guide: one family F, one buy arrangement B, "
                                                       "one sell arrangement S (--glossary: the glossary)")
    x.add_argument("--glossary", action="store_true", help="print the glossary instead (one definition per term)")
    x = ins.add_parser("define", parents=[common], help="a term of the glossary (an id, a filter, an operation, "
                                                        "a value)")
    x.add_argument("term", nargs="+", metavar="TERM")
    x = ins.add_parser("routes", parents=[common], help="the policy families, one family's routes, or the named "
                                                        "presets — with HyperC's support")
    x.add_argument("--base", default=None, help="long.asset, long.attempt, long.account or short.cover")
    x.add_argument("--family", default=None, help="one policy family F by its id: its routes (B × S it allows)")
    x.add_argument("--buy", default=None, help="words of the buy arrangement's id (role-price-scope)")
    x.add_argument("--sell", default=None, help="words of the sell arrangement's id (role-price-scope)")
    x.add_argument("--presets", action="store_true", help="the named presets (base/variant) and their routes")
    x.add_argument("--preset", default=None, help="named presets whose key holds these words")
    x.add_argument("--page", type=int, default=0, help="a family's routes come in pages (0 first)")

    def config(x, *, draft: bool) -> None:
        x.add_argument("--route", required=True, help="F.B.S by literal ids, or the instrument_shortname")
        if not draft:
            x.add_argument("--shortname", default=None, help="the instrument_shortname you computed (checked)")
            x.add_argument("--paragraph", default=None, help="the instrument in one paragraph in execution order")
            x.add_argument("--why", default=None, help="why this route (10–1,000 chars) — checked as a robot's is")
        x.add_argument("--param", action="append", default=[], metavar="TERM=NUMBER",
                       help="a deployment term the route's family takes (quantity_increment, H_days, …; never q — "
                            "P34 decides the quantity at every menu); repeat")
        x.add_argument("--obs", action="append", default=[], metavar="FIELD=VALUE",
                       help="a market observation (lot_size, divisibility, sell_liquidity, order_book, "
                            "market_liquidity, market_impact, impact_pattern, impact_actor); repeat")
        x.add_argument("--preset", default=None,
                       help="a named preset (base/variant) on its own route: alone, the preset's exact terms; any "
                            "other term drops it")

    x = ins.add_parser("check", parents=[common], help="check a configuration: the route's shortname, support, "
                                                       "brief and unbound terms (nothing recorded)")
    config(x, draft=False)
    x = ins.add_parser("show", parents=[common], help="a business's instrument: current, draft, proposal, rebuild")
    x.add_argument("business", metavar="BID")
    x = ins.add_parser("draft", parents=[common], help="save the member's draft: a route and its terms (only what "
                                                       "the member decided)")
    x.add_argument("business", metavar="BID")
    config(x, draft=True)
    x.add_argument("--comment", default=None, help="the member's commentary: how the robots should implement it "
                                                   "(left out: the draft's, else the current one's, is kept; '' "
                                                   "clears it)")
    x = ins.add_parser("discard", parents=[common], help="discard the draft (the current instrument stays)")
    x.add_argument("business", metavar="BID")
    x = ins.add_parser("assess", parents=[common], help="assess the draft for this business (one DeepSeek call)")
    x.add_argument("business", metavar="BID")
    x.add_argument("--again", action="store_true", help="a new assessment even when a fresh one exists")
    x = ins.add_parser("commit", parents=[common], help="commit the assessed draft — the member's decision")
    x.add_argument("business", metavar="BID")
    x.add_argument("--override", action="store_true",
                   help="commit although the assessor judged it not viable — only when the member said so")
    x = ins.add_parser("proposal", parents=[common], help="the robot's proposal: open it as the draft, or dismiss "
                                                          "it (the member's decision)")
    x.add_argument("business", metavar="BID")
    x.add_argument("action", choices=["open", "dismiss"])
    x = sub.add_parser("improve", parents=[common], help="propose an improvement to HyperC")
    x.add_argument("--title", required=True)
    x.add_argument("--problem", required=True)
    x.add_argument("--proposal", required=True)
    x.add_argument("--evidence", default=None)
    x.add_argument("--area", default=None, help="setup, robots, agent_api, docs, p34, data, ui, market_kit, other")
    x.add_argument("--business", default=None, metavar="BID")
    x.add_argument("--impact", default=None, help="low, normal, high")
    return p


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="replace")
            sys.stderr.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    a = parser().parse_args(argv)
    as_json = bool(getattr(a, "json", False))
    a.state_path = getattr(a, "state_path", None) or STATE
    if a.cmd == "due":
        return cmd_due(a, a.state_path)
    raw_app = getattr(a, "app", None) or os.environ.get("HCB_APP", "")
    raw_agent = getattr(a, "agent", None) or os.environ.get("HCB_AGENT", "")
    try:
        if not raw_app.strip() or not raw_agent.strip():
            env = read_env_file()
            raw_app = raw_app if raw_app.strip() else env.get("HCB_APP", "")
            raw_agent = raw_agent if raw_agent.strip() else env.get("HCB_AGENT", "")
        app = app_address(raw_app)
    except Usage as e:
        print(f"hcb-agent: {mask_any(str(e))}", file=sys.stderr)
        return 2
    o = Out(app, as_json)
    try:
        c = Client(app, raw_agent, float(getattr(a, "timeout", None) or TIMEOUT))
        return COMMANDS[(a.cmd, getattr(a, "setup_cmd", None) or getattr(a, "instrument_cmd", None))](c, o, a)
    except Usage as e:
        o.line(f"hcb-agent: {e}", err=True)
        return 2
    except Unreachable as e:
        o.line(f"hcb-agent: cannot reach the app at $HCB_APP: {mask(str(e), app)}", err=True)
        return 3
    except NotTheApp as e:
        o.line(f"hcb-agent: {e}", err=True)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        o.line(f"hcb-agent: {type(e).__name__}: {mask_any(mask(str(e), app))}"[:2000], err=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
