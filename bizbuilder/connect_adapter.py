from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Iterable

RUN_S = 5.0
MEMORY = 256 * 1024 * 1024
OUT_MAX = 64 * 1024
IN_MAX = 2 * 1024 * 1024
CODE_MAX = 16_000
RUNS_MAX = 10
KEY_MIN = 8
PARTS_MAX = 60
TEXT_MAX = 300
STEPS = {"code": ("exchange", "renew"), "client": ("machine",)}

WORDS: dict[str, str] = {
    "jail": "this computer cannot run it closed off",
    "time": f"it was not done after {RUN_S:.0f} seconds",
    "memory": f"it needed more than {MEMORY >> 20} MB",
    "error": "it stopped with an error",
    "size": f"it said more than {OUT_MAX >> 10} KB",
    "input": "there is too much to give it",
    "request": "what it returned is no request: {method: GET or POST, headers, query, form or json}",
    "parts": "headers, query and form are names with short values",
    "body": "a GET carries no form and no json",
    "header": "it sets a header that is not its to set, or one with a value in its name",
    "answer": "what it returned is no answer: {access_token, refresh_token, expires_in, scope}",
    "literal": "a key it returned does not stand in the site's answer",
    "runs": f"it has run {RUNS_MAX} times in this job already",
    "long": f"the program is longer than {CODE_MAX} characters",
    "secret": "the program holds a key or a secret. It gets them as values[\"client_secret\"] and so on: take it out",
    "tried": "{step}, with made-up values: {why}",
    "said": "{why} ({text})",
}
KEEPS_ITS_CHANCE = ("jail", "time")


class Failed(Exception):
    """One of the app's own words about a program that did not work: never the program's text."""

    def __init__(self, why: str) -> None:
        super().__init__(WORDS[why])
        self.why, self.later = why, why in KEEPS_ITS_CHANCE



_DRIVER = """
import resource as r, sys, os
for k, n in ((r.RLIMIT_AS, %d), (r.RLIMIT_CPU, %d), (r.RLIMIT_FSIZE, %d), (r.RLIMIT_NPROC, 0), (r.RLIMIT_NOFILE, 16), (r.RLIMIT_CORE, 0)):
    r.setrlimit(k, (n, n))
os.write(1, b"+")
import json
class Quiet:
    def write(self, s): return len(s)
    def flush(self): pass
sys.stdout = sys.stderr = Quiet()
job = json.loads(sys.stdin.buffer.read())
v = job["values"]
try:
    space = {"__name__": "adapter"}
    exec(compile(job["code"], "adapter", "exec"), space)
    if not callable(space.get("shape")):
        raise NameError("it defines no function shape(step, values)")
    if job["step"] == "answer" and job["sample"] and "SAMPLE" in space:
        v["body"] = space["SAMPLE"]
    out = json.dumps({"ok": space["shape"](job["step"], v), **({"body": v["body"]} if "body" in v and job["sample"] else {})})
except MemoryError:
    out = '{"why": "memory"}'
except BaseException as e:
    at, line = e.__traceback__, getattr(e, "lineno", None) if isinstance(e, SyntaxError) else None
    while at:
        line = at.tb_lineno if at.tb_frame.f_code.co_filename == "adapter" else line
        at = at.tb_next
    out = json.dumps({"why": "error", "text": type(e).__name__ + ": " + str(e)[:1000] + (", line " + str(line) if line else "")})
os.write(1, out.encode())
os._exit(0)
""" % (MEMORY, int(RUN_S) + 1, OUT_MAX + 2)
_LOOK = """
import sys, json, resource, os, base64, binascii, datetime, decimal, hashlib, hmac, math, random, re, secrets, string, struct, time
import urllib.parse, uuid, zlib
hashlib.new("md5"), hashlib.new("sha256")
libs = {line.split(None, 5)[5].strip() for line in open("/proc/self/maps") if ".so" in line}
print(json.dumps([[p for p in sys.path if os.path.isdir(p)], sorted(p for p in libs if os.path.isfile(p))]))
"""

_python: dict[str, list[str]] = {"files": []}


def _files() -> list[str]:
    """The interpreter, its library and the shared libraries both need, by the names they are looked for."""
    had = _python["files"]
    if had and all(os.path.exists(p) for p in had):
        return had
    exe = os.path.realpath(getattr(sys, "_base_executable", "") or sys.executable)
    got = subprocess.run([exe, "-I", "-S", "-c", _LOOK], capture_output=True, text=True, timeout=30, cwd="/")
    dirs, libs = json.loads(got.stdout)
    out = [exe, *dirs]
    for lib in libs:
        if not any(lib.startswith(d + "/") for d in dirs):
            names = glob.glob(lib.partition(".so")[0] + ".so*")
            out += [n for n in names if os.path.realpath(n) == os.path.realpath(lib)]
    out += glob.glob("/lib*/ld-*.so*")
    _python["files"] = list(dict.fromkeys(out))
    return _python["files"]


def _jail() -> list[str]:
    """The bwrap line in front of the interpreter: an empty root, read-only, with only Python in it."""
    from . import ugs
    bwrap = ugs.bwrap_binary()
    if not bwrap:
        raise Failed("jail")
    argv = [bwrap, "--unshare-all", "--die-with-parent", "--clearenv", "--cap-drop", "ALL", "--hostname", "adapter"]
    for p in _files():
        argv += ["--ro-bind", p, p]
    return [*argv, "--remount-ro", "/", "--chdir", "/", "--", _python["files"][0], "-I", "-S", "-B", "-X", "utf8", "-c", _DRIVER]


def _call(code: str, step: str, values: dict, sample: bool = False) -> dict:
    job = json.dumps({"code": code, "step": step, "values": values, "sample": sample}).encode()
    if len(job) > IN_MAX:
        return {"why": "input"}
    into, out = os.memfd_create("in"), os.memfd_create("out")
    try:
        with open(into, "wb", closefd=False) as f:
            f.write(job)
        os.lseek(into, 0, os.SEEK_SET)
        proc = subprocess.Popen(_jail(), stdin=into, stdout=out, stderr=subprocess.DEVNULL, env={}, cwd="/", start_new_session=True)
        try:
            proc.wait(RUN_S)
        except subprocess.TimeoutExpired:
            return {"why": "time"}
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        raw = os.pread(out, OUT_MAX + 2, 0)
    except (Failed, OSError, subprocess.SubprocessError, ValueError):
        return {"why": "jail"}
    finally:
        os.close(into)
        os.close(out)
    if not raw:
        return {"why": "jail"}
    if len(raw) > OUT_MAX:
        return {"why": "size"}
    try:
        got = json.loads(raw[1:], parse_constant=_no_number)
        json.dumps(got, ensure_ascii=False).encode()
    except (ValueError, RecursionError):
        return {"why": "error"}
    return got if isinstance(got, dict) and ("ok" in got or got.get("why") in ("memory", "error")) else {"why": "error"}


def _no_number(name: str) -> None:
    raise ValueError(name)



def _flat(d: Any) -> dict[str, str]:
    """Names with short values, or Failed."""
    if not isinstance(d, dict) or len(d) > PARTS_MAX or not all(isinstance(v, (str, int, float)) for v in d.values()):
        raise Failed("parts")
    return {k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in d.items()}


def _request(got: Any, values: dict) -> dict:
    from . import connect_oauth as O
    if not isinstance(got, dict) or set(got) - {"method", "headers", "query", "form", "json"}:
        raise Failed("request")
    method, form, data = got.get("method", "POST"), got.get("form"), got.get("json")
    if method not in ("GET", "POST") or form and data is not None:
        raise Failed("request")
    if method == "GET" and (form or data is not None):
        raise Failed("body")
    out: dict[str, Any] = {"method": method, "headers": _flat(got.get("headers") or {}), "query": _flat(got.get("query") or {})}
    given = [str(values.get(k) or "") for k in ("client_secret", "code", "refresh_token", "code_verifier", "token")]
    for k, v in out["headers"].items():
        if O.bad_header(k) or O.holds(k, given) or not re.fullmatch(r"[\x20-\x7e]{0,4000}", v):
            raise Failed("header")
    if form:
        out["form"] = _flat(form)
    if data is not None:
        out["json"] = data
    return out


def _texts(body: Any) -> Iterable[str]:
    """Every text in a site's answer."""
    todo = [body]
    while todo:
        x = todo.pop()
        if isinstance(x, str):
            yield x
        elif isinstance(x, (dict, list)):
            todo += x.values() if isinstance(x, dict) else x


def _answer(got: Any, body: Any) -> dict:
    if not isinstance(got, dict) or set(got) - {"access_token", "refresh_token", "expires_in", "scope"}:
        raise Failed("answer")
    out: dict[str, Any] = {}
    for k in ("access_token", "refresh_token"):
        v = got.get(k)
        if v in (None, ""):
            continue
        if not isinstance(v, str):
            raise Failed("answer")
        if len(v) < KEY_MIN or not any(v in t for t in _texts(body)):
            raise Failed("literal")
        out[k] = v
    life = got.get("expires_in")
    if life not in (None, ""):
        try:
            life = float(life)
            out["expires_in"] = int(life) if 0 <= life < 600 else int(life // 60 * 60)
        except (TypeError, ValueError, OverflowError):
            raise Failed("answer") from None
    scope = got.get("scope")
    if isinstance(scope, str) and any(scope in t for t in _texts(body)):
        out["scope"] = scope[:2000]
    return out


def run(code: str, step: str, values: dict) -> dict:
    """The parts of a request (`step` exchange, renew, machine, revoke), or the keys in a site's answer (`answer`)."""
    got = _call(code, step, values)
    if "ok" not in got:
        raise Failed(got["why"])
    return _answer(got["ok"], values.get("body")) if step == "answer" else _request(got["ok"], values)



def _made_up(step: str) -> dict:
    """What a step is given, with values nobody has."""
    fields = {"exchange": {"grant_type": "authorization_code", "code": "made-up-code-0123456789",
                           "redirect_uri": "https://example.com/connect/callback", "code_verifier": "made-up-verifier-" + "0" * 40},
              "renew": {"grant_type": "refresh_token", "refresh_token": "made-up-refresh-0123456789"},
              "machine": {"grant_type": "client_credentials", "scope": "read write"}}[step]
    return {**fields, "client_id": "made-up-id-0123456789", "client_secret": "made-up-secret-0123456789",
            "url": "https://example.com/token", "now": time.time(), "nonce": "0123456789abcdef0123456789abcdef"}


def check(code: str, *, way: str = "code") -> list[str]:
    """What is wrong with a program, tried with made-up values: []: nothing."""
    from . import secretscan
    if len(code) > CODE_MAX:
        return [WORDS["long"]]
    if any(h["kind"] != "password" for h in secretscan.find(code)):
        return [WORDS["secret"]]
    out = []
    for step in (*STEPS.get(way, STEPS["code"]), "answer"):
        values = _made_up(step) if step != "answer" else {"step": STEPS.get(way, STEPS["code"])[0], "status": 200, "body": {
            "access_token": "made-up-access-0123456789", "refresh_token": "made-up-refresh-0123456789", "expires_in": 3600, "scope": "read"}}
        got = _call(code, step, values, sample=True)
        try:
            if "ok" not in got:
                raise Failed(got["why"])
            if step != "answer":
                _request(got["ok"], values)
            elif not _answer(got["ok"], got.get("body")).get("access_token"):
                raise Failed("answer")
        except Failed as e:
            text = " ".join(str(got.get("text") or "").split())[:TEXT_MAX]
            out.append(WORDS["tried"].format(step=step, why=WORDS["said"].format(why=e, text=text) if text else e))
            if e.later:
                break
    return out



def sha(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def changed(had: str, code: str) -> bool:
    """`code` is a program that did not stand here when what is saved was saved: the secrets go before it runs (a robot that knows them saved could write the next program to carry them out)."""
    return bool(code) and sha(code) != sha(had or "")


def count(row: dict, step: str) -> None:
    """One more run with real values for the job at work on a connection; Failed when it has had them all."""
    from . import registration_records as R
    if row["state"] == "ok" and step != "exchange":
        return
    reg = R.get(row["reg_id"]) if row["reg_id"] else None
    if not reg:
        return
    n = int(reg["facts"].get("adapter_runs") or 0)
    if n >= RUNS_MAX:
        raise Failed("runs")
    R.note(reg["id"], "adapter_runs", n + 1)
