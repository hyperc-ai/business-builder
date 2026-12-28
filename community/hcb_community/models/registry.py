"""The member's providers and models: `<home>/community/models.json`, and the keys in the app's vault.

A key is never in the file: it is the vault entry `__own_model_<provider id>`, a name robots cannot list or read and
whose value the app masks in every console. Everything here checks what it is given and raises Invalid with words the
page shows as they are."""
from __future__ import annotations

import copy
import hashlib
import ipaddress
import math
import re
import shlex
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any

from .. import shared
from . import ledger, netguard, presets

FILE = "models.json"
PID = re.compile(r"^[a-z0-9-]{2,24}$")
ID_MAX = 80                             # the app's own limit for a model's name (robot_models.MODEL_RE)
SLUG_BAD = re.compile(r"[^A-Za-z0-9._:/\[\]-]+")
ROBOT_CONTEXT = 64_000                  # below it Codex's instructions, the task and one file fill the window
GOOD_CONTEXT = 128_000
SMALL_CONTEXT = 16_000                  # the supervisor's longest usual question
VAULT = "__own_model_"
NEEDS = {"robot": ("tool", "stream"), "small": ("answer", "tool")}      # the checks of a test (probe.py) a role stands on

_lock = threading.RLock()


class Invalid(ValueError):
    """The member's input cannot be used; `status` is the HTTP status that says it, `code` what the page acts on."""

    def __init__(self, words: str, status: int = 422, code: str = "") -> None:
        super().__init__(words)
        self.status, self.code = status, code


@dataclass(frozen=True)
class Target:
    """One own model as a call needs it."""
    provider: dict
    model: dict
    kind: presets.Kind

    @property
    def pid(self) -> str:
        return self.provider["id"]

    @property
    def name(self) -> str:                      # how an error names the provider
        return self.provider["label"]

    @property
    def key(self) -> str:
        from bizbuilder import vault
        if self.kind.plan:
            from .. import chatgpt
            return chatgpt.token()
        if self.provider.get("trial_key"):      # (discover.py: a new key that is not saved yet)
            return self.provider["trial_key"]
        return vault.secret(VAULT + self.pid)

    @property
    def quirks(self) -> set[str]:
        return set(self.model.get("quirks") or [])


# ---- the file

def _load() -> list[dict]:
    d = shared.read_json(FILE, {})
    ps = d.get("providers") if isinstance(d, dict) else None
    out = [p for p in ps or [] if isinstance(p, dict) and p.get("kind") in presets.KINDS and PID.match(str(p.get("id")))
           and isinstance(p.get("models"), list)]
    for p in out:
        if presets.KINDS[p["kind"]].plan:
            from .. import chatgpt
            p["base_url"], off = chatgpt.api(), chatgpt.why_off()
            for m in p["models"]:                     # (signed out: in the list, and in no role)
                m["off"] = off
    return out


def _save(ps: list[dict]) -> None:
    ps = [{**p, "models": [{k: v for k, v in m.items() if k != "off"} for m in p["models"]]} for p in ps]
    shared.write_json(FILE, {"v": 1, "providers": ps})


def providers() -> list[dict]:
    return _load()


def provider(pid: str) -> dict:
    for p in _load():
        if p["id"] == pid:
            return p
    raise Invalid("This provider is not in your list any more. Reload the page.", 404)


def _change(pid: str, fn) -> dict:
    """`fn(provider)` on the kept provider, then saved."""
    with _lock:
        ps = _load()
        p = next((x for x in ps if x["id"] == pid), None)
        if p is None:
            raise Invalid("This provider is not in your list any more. Reload the page.", 404)
        fn(p)
        _save(ps)
        return copy.deepcopy(p)


# ---- checks

def _label(v: Any, fallback: str) -> str:
    from bizbuilder import robot_models
    s = " ".join(robot_models.LABEL_BAD.sub("", str(v or "")).split())[:60]
    return s or fallback


def _key(v: Any) -> str:
    s = str(v or "").strip()
    if s and (len(s) > 4000 or not re.fullmatch(r"[\x21-\x7e]+", s)):
        raise Invalid("That key has spaces or characters a key cannot have. Copy it again from the provider's page.")
    return s


def _amount(v: Any, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= 1_000_000:
        raise Invalid(f"{what} must be a number, 0 or more.")
    return float(v)


def _count(v: Any, what: str, low: int, high: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
        raise Invalid(f"{what} must be a whole number from {low:,} to {high:,}.")
    return v


def _prices(v: Any) -> dict | None:
    if v is None:
        return None
    if not isinstance(v, dict) or not {"miss", "out"} <= set(v):
        raise Invalid("Prices need the input and the output price, in dollars per 1M tokens.")
    miss, out = _amount(v["miss"], "The input price"), _amount(v["out"], "The output price")
    hit = miss if v.get("hit") is None else _amount(v["hit"], "The cached input price")
    return {"hit": hit, "miss": miss, "out": out}


def _needs_prices(p: dict) -> None:
    """A daily limit in dollars counts nothing without prices: said, not accepted and then broken."""
    if p.get("daily_usd_limit") is None or presets.KINDS[p["kind"]].local:
        return
    bare = [m["label"] for m in p["models"] if not m.get("prices")]
    if bare:
        raise Invalid(f"A daily limit needs prices, and these have none: {', '.join(bare[:5])}. Enter their prices per "
                      "1M tokens (the provider's price page has them), or remove the limit.", code="no_price")


# ---- providers

def _new_id(ps: list[dict], kind: str, label: str) -> str:
    """An id nobody has, nor had today: a daily limit counts by it, and starts at 0 for a new provider."""
    base = kind if kind != "custom" else re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:20] or "custom"
    base = base if len(base) >= 2 else f"{base}-server"
    used, n, pid = {p["id"] for p in ps} | set(_spent_today()) | {PLAN_ID}, 1, base
    while pid in used:
        n += 1
        pid = f"{base[:20]}-{n}"
    return pid


PLAN_ID = "chatgpt"


def plan_provider() -> dict:
    """The member's ChatGPT plan as a provider; made at the first sign-in. (A server the member named "chatgpt" before keeps
    that id, and the plan gets another.)"""
    with _lock:
        ps = _load()
        had = next((p for p in ps if presets.KINDS[p["kind"]].plan), None)
        if had:
            return had
        k = presets.KINDS["chatgpt"]
        p = {"id": PLAN_ID if all(p["id"] != PLAN_ID for p in ps) else "chatgpt-plan", "kind": k.kind, "label": k.label,
             "base_url": k.base_url, "daily_usd_limit": None, "max_parallel": k.parallel, "created_at": time.time(), "models": []}
        _save([*ps, p])
        return provider(p["id"])                      # (with the address that is called: _load)


def _spent_today() -> dict[str, float]:
    try:
        return ledger.today()
    except (sqlite3.Error, OSError):
        return {}


def add_provider(kind: Any, label: Any = "", base_url: Any = None, key: Any = None) -> dict:
    from bizbuilder import vault
    k = presets.KINDS.get(str(kind))
    if not k:
        raise Invalid("Choose the kind of provider from the list.")
    if k.plan:
        raise Invalid("Press Continue with ChatGPT: a plan is signed in to, not added with a key.")
    key = _key(key)
    if k.key == "required" and not key:
        raise Invalid(f"{k.label} needs a key. You find it at {k.key_url}")
    url = str(base_url or "").strip() or k.base_url
    if not url:
        raise Invalid("Enter the server's address, for example https://example.com/v1")
    try:
        url = _with_version(k, netguard.clean_url(url))
    except netguard.Refused as e:
        raise Invalid(str(e)) from None
    with _lock:
        ps = _load()
        if len(ps) >= 30:
            raise Invalid("That is the 31st provider: remove one you do not use first.")
        name = _label(label, k.label)
        p = {"id": _new_id(ps, k.kind, name), "kind": k.kind, "label": name, "base_url": url,
             "daily_usd_limit": None, "max_parallel": k.parallel, "created_at": time.time(), "models": []}
        if key:
            _put_key(p, key)
        else:
            vault.delete(VAULT + p["id"])           # never an older provider's key under a reused id
        _save([*ps, p])
    return p


def _with_version(k: presets.Kind, url: str) -> str:
    """A local server's address without its /v1 gets it; Anthropic's loses it (the messages wire adds its own)."""
    if k.wire == "messages":
        return url[:-3] if url.endswith("/v1") else url
    return url + "/v1" if k.local and url.count("/") == 2 else url


def trial(pid: str, key: Any) -> dict:
    """The provider as it would be with another key. Nothing is saved."""
    p, key = provider(pid), _key(key)
    return {**p, "trial_key": key} if key and not presets.KINDS[p["kind"]].plan else p


def _put_key(p: dict, key: str) -> None:
    from bizbuilder import vault
    vault.put(VAULT + p["id"], kind="api_key", secret=key, notes=f"Key for {p['label']} (Models)")


def edit_provider(pid: str, patch: dict) -> dict:
    from bizbuilder import vault
    unknown = set(patch) - {"label", "base_url", "key", "daily_usd_limit", "max_parallel"}
    if unknown:
        raise Invalid(f"This cannot be changed here: {', '.join(sorted(unknown))}.")

    def go(p: dict) -> None:
        k = presets.KINDS[p["kind"]]
        if k.plan and set(patch) - {"label", "max_parallel"}:
            raise Invalid("A ChatGPT plan has no key, no address and no limit in dollars here. You manage its usage in ChatGPT.")
        if "label" in patch:
            p["label"] = _label(patch["label"], k.label)
        moved = False
        if patch.get("base_url"):
            try:
                url = _with_version(k, netguard.clean_url(patch["base_url"]))
            except netguard.Refused as e:
                raise Invalid(str(e)) from None
            moved = netguard.split(url)[1] != netguard.split(p["base_url"])[1]
            if moved and "key" not in patch and vault.secret(VAULT + pid):
                raise Invalid("Enter the key again: the address goes to another server, and your key is sent only "
                              "where you say so.")
            p["base_url"] = url
        if "daily_usd_limit" in patch:
            v = patch["daily_usd_limit"]
            p["daily_usd_limit"] = None if v in (None, "") else _amount(v, "The daily limit")
        if "max_parallel" in patch:
            p["max_parallel"] = _count(patch["max_parallel"], "Calls at once", 1, 64)
        _needs_prices(p)
        if "key" in patch:
            key = _key(patch["key"])
            if key:
                _put_key(p, key)
            elif k.key == "required":
                raise Invalid(f"{k.label} needs a key. Remove the provider if you do not want to use it any more.")
            else:
                vault.delete(VAULT + pid)
        for m in p["models"]:
            if "key" in patch or patch.get("base_url"):
                m["quirks"] = []                    # what it refused is asked for again
            if moved:
                m["test"] = None                    # (the other server's)
    return _change(pid, go)


def remove_provider(pid: str) -> None:
    from bizbuilder import vault
    with _lock:
        ps = _load()
        if not any(p["id"] == pid for p in ps):
            raise Invalid("This provider is not in your list any more. Reload the page.", 404)
        _save([p for p in ps if p["id"] != pid])
        vault.delete(VAULT + pid)


# ---- models

def model_id(pid: str, model: str, used: set[str] = frozenset()) -> str:
    """`own/<pid>/<model>` when the app can carry the name as it is, else with a short sure alias: the app takes 80
    characters of a plain alphabet and refuses the name of a model HyperC retired."""
    from bizbuilder import config, robot_models
    head = f"own/{pid}/"
    mid = head + model
    if SLUG_BAD.search(model) or len(mid) > ID_MAX or config.retired_gpt_model(mid) or mid in used \
            or not robot_models.MODEL_RE.match(mid):
        tag = hashlib.sha256(model.encode()).hexdigest()[:8]
        mid = f"{head}m-{re.sub('[^A-Za-z0-9._:]+', '-', model)[:ID_MAX - len(head) - 11]}-{tag}"
    return mid


def add_model(pid: str, body: dict, facts: dict | None = None) -> dict:
    """Add a model, or change the one of that name. `facts`: what the provider says about it (discover.py), used where
    the member gave nothing."""
    unknown = set(body) - {"model", "label", "context_window", "prices", "apply_patch"}
    if unknown:
        raise Invalid(f"A model has no field named {', '.join(sorted(unknown))}.")
    name = str(body.get("model") or "").strip()
    if not name or len(name) > 200 or re.search(r"[\s\x00-\x1f\x7f]", name):
        raise Invalid("Enter the model's name exactly as the provider writes it, without spaces.")
    facts = facts or {}

    def go(p: dict) -> None:
        k = presets.KINDS[p["kind"]]
        m = next((x for x in p["models"] if x["model"] == name), None)
        if m is None:
            if len(p["models"]) >= 100:
                raise Invalid("That is the 101st model of this provider: remove one you do not use first.")
            m = {"id": model_id(pid, name, {x["id"] for x in p["models"]}), "model": name, "label": name[:60],
                 "context_window": None, "prices": None, "apply_patch": k.apply_patch, "test": None, "quirks": []}
            p["models"].append(m)
        m["quirks"] = []                            # what it refused is asked for again
        if body.get("label") or facts.get("label") and m["label"] == name[:60]:
            m["label"] = _label(body.get("label") or facts["label"], name[:60])
        ctx = body.get("context_window")
        if ctx is not None:
            m["context_window"] = _count(ctx, "The context length", 1_000, 100_000_000)
        elif not m["context_window"]:
            m["context_window"] = facts.get("context_window") or k.contexts.get(name)
        if "prices" in body:
            m["prices"] = _prices(body["prices"])
        elif not m["prices"]:
            m["prices"] = facts.get("prices") or presets.price(k, name)
        if body.get("apply_patch") is not None:
            if not isinstance(body["apply_patch"], bool):
                raise Invalid("apply_patch must be true or false.")
            m["apply_patch"] = body["apply_patch"]
        for f in ("max_output", "images", "efforts", "adaptive"):
            if facts.get(f) is not None:
                m[f] = facts[f]
        _needs_prices(p)
    return _change(pid, go)


def remove_model(pid: str, model: str) -> dict:
    def go(p: dict) -> None:
        left = [m for m in p["models"] if model not in (m["model"], m["id"])]
        if len(left) == len(p["models"]):
            raise Invalid("This model is not in your list any more. Reload the page.", 404)
        p["models"] = left
    return _change(pid, go)


def note(mid: str, **fields: Any) -> None:
    """Keep something about a model that is not the member's input: a test's result, what it refused (quirks)."""
    t = find(mid)
    if not t:
        return

    def go(p: dict) -> None:
        for m in p["models"]:
            if m["id"] == mid:
                m.update(fields)
    _change(t.pid, go)


def learned(mid: str, quirks: set[str]) -> None:
    """What this model refused, and works without."""
    t = find(mid)
    if t and not quirks <= t.quirks:
        note(mid, quirks=sorted(t.quirks | quirks))


# ---- reading

def find(mid: str | None) -> Target | None:
    if not str(mid or "").startswith("own/"):
        return None
    for p in _load():
        for m in p["models"]:
            if m["id"] == mid:
                return Target(p, m, presets.KINDS[p["kind"]])
    return None


def length(kind: str, n: int | None) -> tuple[bool, str]:
    """Whether a context length is enough for a robot, in words."""
    if not n:
        return False, "Enter the model's context length (the provider's page for the model has it). Without it, the " \
                      "model cannot run robots."
    raise_it = {"ollama": " Give it a longer one, start Ollama again, then test again.",
                "lmstudio": " Load the model again with a longer context length in LM Studio, then test again."
                }.get(kind, "")
    if n < ROBOT_CONTEXT:
        return False, f"It has a context of {n:,} tokens. A robot needs {ROBOT_CONTEXT:,} or more, so it can only be used " \
                      f"for the supervisor.{raise_it}" if n >= SMALL_CONTEXT else \
            f"It has a context of {n:,} tokens. That is too short for every role here.{raise_it}"
    if n < GOOD_CONTEXT:
        return True, f"It has a context of {n:,} tokens. It works; {GOOD_CONTEXT:,} or more is better for long tasks."
    return True, f"It has a context of {n:,} tokens."


def longer(p: dict, m: dict) -> list[dict]:
    """How to give a local model a longer context: [{words, copy}], for the system the server runs on; [] when it is long
    enough or we do not know the server. (docs.ollama.com/context-length and /faq, lmstudio.ai/docs/cli, December 2026)"""
    if not m.get("context_window") or m["context_window"] >= ROBOT_CONTEXT:
        return []
    if p["kind"] == "lmstudio":
        return [{"words": "In LM Studio, load the model again with a context length of 64,000. Or run this in a terminal:",
                 "copy": f"lms load {shlex.quote(m['model'])} --context-length={ROBOT_CONTEXT}"}]
    if p["kind"] != "ollama":
        return []
    app = {"words": "Open the settings of the Ollama app and move the context length to 64,000 or more.", "copy": ""}
    linux = [{"words": "Ollama usually runs as a service on Linux. Open the service's own settings:",
              "copy": "sudo systemctl edit ollama.service"},
             {"words": "Add these two lines there and save:",
              "copy": f'[Service]\nEnvironment="OLLAMA_CONTEXT_LENGTH={ROBOT_CONTEXT}"'},
             {"words": "Start Ollama again:", "copy": "sudo systemctl daemon-reload && sudo systemctl restart ollama"},
             {"words": "If you start Ollama yourself in a terminal, stop it and start it like this instead:",
              "copy": f"OLLAMA_CONTEXT_LENGTH={ROBOT_CONTEXT} ollama serve"}]
    try:
        here = netguard.split(p["base_url"])[1] in ("127.0.0.1", "localhost", "::1", "[::1]")
    except netguard.Refused:
        here = False
    more = [{"words": "A longer context needs more memory. If the model becomes very slow, choose a smaller model.", "copy": ""}]
    if not here:
        return [{**app, "words": "On the computer where Ollama runs, on Windows or a Mac: open the settings of the Ollama app "
                                 "and move the context length to 64,000 or more."}, *linux, *more]
    return [*(linux if sys.platform.startswith("linux") else [app]), *more]


def long_enough(m: dict, role: str) -> bool:
    ctx = m.get("context_window")
    return bool(ctx and ctx >= ROBOT_CONTEXT) if role == "robot" else not ctx or ctx >= SMALL_CONTEXT


def passed(m: dict, role: str) -> bool | None:
    """What the kept test found about the model itself; None without one. The context length is not its matter: the
    member may enter or raise it later."""
    checks = {c["key"]: c["ok"] for c in (m.get("test") or {}).get("checks") or []}
    return all(checks.get(k, True) for k in NEEDS[role]) if checks else None


def fits(m: dict, role: str) -> bool:
    """Whether a model may take a role: "robot" (an execution robot) or "small" (the in-app robots). An untested model
    may be chosen."""
    return not m.get("off") and passed(m, role) is not False and long_enough(m, role)


def models() -> list[tuple[dict, dict]]:
    return [(p, m) for p in _load() for m in p["models"]]


def default(role: str) -> str | None:
    """The own model for a role: the one Settings names, else the first that was tested for it, else the first that
    fits."""
    from bizbuilder import db
    all_ = [m for _, m in models() if fits(m, role)]
    want = str(db.get_setting("exec_model" if role == "robot" else "flash_model", "") or "")
    for ok in (lambda m: m["id"] == want, lambda m: passed(m, role), lambda m: True):
        hit = next((m["id"] for m in all_ if ok(m)), None)
        if hit:
            return hit
    return None


def choice(role: str) -> str:
    """The own model the member chose for a role, usable now or not; "" when their choice is HyperC's or none."""
    from bizbuilder import db
    want = str(db.get_setting("exec_model" if role == "robot" else "flash_model", "") or "")
    return want if want.startswith("own/") else ""


def free(p: dict) -> bool:
    """Its calls cost nothing: a kind that runs on the member's own hardware, or a server at a private address."""
    if presets.KINDS[p["kind"]].local:
        return True
    try:
        host = netguard.split(p["base_url"])[1]
        return p["kind"] == "custom" and (host == "localhost" or netguard.is_private(ipaddress.ip_address(host.strip("[]"))))
    except (ValueError, netguard.Refused):
        return False


def stand_in(role: str = "small") -> str | None:
    """The own model that writes the app's short texts while nobody is signed in, and with "robot" the one behind the chat
    and the bot. A choice stays the choice, also when it cannot be used now. For somebody who left HyperC, one that costs money is never taken unasked."""
    from .. import seeds
    want = choice(role)
    if want:
        t = find(want)
        return want if t and fits(t.model, role) else None
    if seeds.state().get("left_hyperc"):
        return next((m["id"] for p, m in models() if free(p) and fits(m, role)), None)
    return default(role)


def why_not(mid: str, role: str) -> str:
    """Why this own model cannot take a role now, in words; "" when it can."""
    t = find(mid)
    if t is None:
        return "This model is not on the Models page any more."
    m = t.model
    if fits(m, role):
        return ""
    if m.get("off"):
        return str(m["off"])
    if passed(m, role) is False:
        bad = next((c["words"] for c in m["test"]["checks"] if c["key"] in NEEDS[role] and not c["ok"]), "")
        return f"{m['label']} did not pass its test for this role. {bad}".strip()
    if not m.get("context_window"):
        return f"Enter the context length of {m['label']} first: the provider's page for the model has it."
    least = ROBOT_CONTEXT if role == "robot" else SMALL_CONTEXT
    return f"{m['label']} has a context of {m['context_window']:,} tokens. This role needs {least:,} or more."


def entries(signed_in: bool = True) -> list[dict]:
    """The own models as entries of the hub's list (bizbuilder/robot_models._entry reads them). Their price is zero in
    the app: its unit is HyperC's credits, and these cost none (ledger.py counts the member's dollars)."""
    first = None if signed_in else default("robot") or default("small")
    out = []
    for p, m in models():
        k = presets.KINDS[p["kind"]]
        efforts = list(m.get("efforts") or k.efforts)
        out.append({
            "id": m["id"], "object": "model", "label": f"{m['label']} ({p['label']})", "owned_by": p["label"],
            "upstream_label": p["label"], "context_window": m.get("context_window"),
            "max_output_tokens": m.get("max_output"), "efforts": efforts,
            "default_effort": "high" if "high" in efforts else efforts[-1],
            "modalities": ["text"] if sees_no_images(m, k) else ["text", "image"], "wires": ["responses", "chat"],
            "main_worker": fits(m, "robot"), "small": fits(m, "small"), "thinking_param": False, "plan": "any",
            "default": m["id"] == first, "available": True, "ready": True, "reason": "", "why": "",
            "pricing_usd_per_mtok": {"hit": 0, "miss": 0, "out": 0}, "long_context": None, "service_tier": None,
            "peak": None, "reserve": None, "max_call_credits": 0,
            "codex": {"ok": True, "apply_patch": bool(m.get("apply_patch")), "multi_agent": False}})
    return out


def sees_no_images(m: dict, k: presets.Kind) -> bool:
    """Known not to see them: the provider said so, it refused one, or it is a server that says nothing about it."""
    if "no_images" in (m.get("quirks") or []):
        return True
    return m.get("images") is False or (m.get("images") is None and k.wire == "chat")


def view(p: dict, today_usd: float) -> dict:
    """A provider as the page gets it (DESIGN.md, section 7)."""
    from bizbuilder import vault
    return {"id": p["id"], "kind": p["kind"], "label": p["label"], "base_url": p["base_url"],
            "key_set": bool(vault.secret(VAULT + p["id"])), "wire": presets.KINDS[p["kind"]].wire,
            "plan": presets.KINDS[p["kind"]].plan,
            "daily_usd_limit": p.get("daily_usd_limit"), "max_parallel": p["max_parallel"],
            "spend": {"today_usd": today_usd},
            "models": [{"id": m["id"], "model": m["model"], "label": m["label"],
                        "context_window": m.get("context_window"), "prices": m.get("prices"),
                        "apply_patch": bool(m.get("apply_patch")), "test": test_now(p, m)} for m in p["models"]]}


def test_now(p: dict, m: dict) -> dict | None:
    """The kept test with the context length as it is now."""
    t = m.get("test")
    if not t:
        return None
    ok, words = length(p["kind"], m.get("context_window"))
    checks = [{**c, "ok": ok, "words": words, "steps": longer(p, m)} if c["key"] == "context" else c
              for c in t.get("checks") or []]
    return {**t, "checks": checks, "ok": all(c["ok"] for c in checks), "roles": {r: fits(m, r) for r in NEEDS}}
