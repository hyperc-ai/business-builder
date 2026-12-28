from __future__ import annotations

import decimal
import json
import math
import pathlib
import re
import threading
from typing import Any

DIR = pathlib.Path(__file__).resolve().parent / "data" / "instrument"
FILE = DIR / "exit_policy.json"
VERSION = 1
SELECTORS = ("reference", "update", "execution")
TEXT_MAX = 2000
MEMBER_KEYS = ("profile", "reference", "update", "execution", "terminal", "residual")
DATA_KEYS = ("source", "max_age_min", "missing_reference", "fallback_source", "lookback_days")
APP_KEYS = ("policy_revision",)
REVISION = "policy_revision"
REVISION_HELP = ("Numbered by the app (r1, r2, …) each time the exit policy changes — never set it: a value you send "
                 "is ignored. It is stored with every scored deal and every price decision, so a replay knows which "
                 "rule priced it.")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

WORDS = {
    "object": "exit_policy: a JSON object {version: 1, profile, reference, update, execution, settings}",
    "version": "exit_policy.version: {v!r} is not a supported exit policy schema version (this app reads version 1)",
    "profile": "exit_policy.profile: {v!r} is not a profile ({ids})",
    "choice": "exit_policy.{k}: {v!r} is not one of the {profile} profile's choices ({ids})",
    "settings": "exit_policy.settings: a JSON object of the active settings",
    "unknown": "exit_policy.settings.{k}: not a setting of the exit policy (`hcb instrument define {k}` lists none)",
    "number": "exit_policy.settings.{k}: a finite number",
    "integer": "exit_policy.settings.{k}: a whole number",
    "min": "exit_policy.settings.{k}: at least {lo}",
    "positive": "exit_policy.settings.{k}: more than 0",
    "max": "exit_policy.settings.{k}: at most {hi}",
    "enum": "exit_policy.settings.{k}: {v!r} is not one of {ids}",
    "text": "exit_policy.settings.{k}: text of at most {n} characters without control characters",
    "floor_cap": "exit_policy.settings: the floor ({floor}) is above the cap ({cap})",
    "pulse_cycle": "exit_policy.settings: the time under ({pulse} min) must be shorter than the cycle ({cycle} min)",
    "required": "{title} ({family}) sells only under an exit policy: choose an Exit pricing profile (the robot "
                "sets its details)",
    "short": "a short cover cannot carry an exit policy (it buys back what it sold; nothing is sold under a policy)",
    "sell": "the policy needs {need} (sell role {role}, mechanism {prices}); the route sells by {sell}",
    "timing": "the family {family} closes by its own rule ({rule}): it cannot carry {need}",
    "family_sell": "the family {family}'s sell filter ({req}) excludes {need}",
}



_lock = threading.Lock()
_cache: dict[str, Any] = {"key": None, "doc": None}


def overlay() -> dict:
    """The whole file: {about, catalog_version, original_counts, append{families, buy_bundles, sell_bundles}, close_rules, operations, exit_policy}."""
    try:
        key = FILE.stat().st_mtime_ns
    except OSError:
        return {}
    with _lock:
        if _cache["key"] != key:
            _cache["doc"] = json.loads(FILE.read_text(encoding="utf-8"))
            _cache["key"] = key
        return _cache["doc"]


def registry() -> dict:
    """{version, profiles[], reference[], update[], execution[], fields[], enum_defaults{}, arrangement[]}."""
    return overlay().get("exit_policy") or {}


def _by_id(items: list[dict]) -> dict[str, dict]:
    return {x["id"]: x for x in items or []}


def profiles() -> dict[str, dict]:
    return _by_id(registry().get("profiles"))


def fields() -> list[dict]:
    return list(registry().get("fields") or [])


def label(k: str) -> str:
    """A setting's label — the editor's, the cards' and the member's notices' name for it; its id when it has none (the robots' lines name it by its id: the one they write back)."""
    return next((f.get("label") or k for f in fields() if f.get("id") == k), k)


def option(kind: str, oid: str) -> dict | None:
    """A reference / update / execution choice by id."""
    return _by_id(registry().get(kind)).get(oid)


def define(term: str) -> str:
    reg = registry()
    for f in reg.get("fields") or []:
        if f["id"] == term:
            return f"{f['label']}: {f['help']}"
    for kind in ("profiles", *SELECTORS):
        for x in reg.get(kind) or []:
            if x["id"] == term:
                return f"{x['label']} ({'profile' if kind == 'profiles' else kind}): {x['help']}"
    ov = overlay()
    for k, d in {**(ov.get("close_rules") or {}), **(ov.get("operations") or {})}.items():
        if k == term:
            return d
    if term == "exit_policy":
        return ("The exit policy: how the instrument's sale is priced and executed — a profile with its reference "
                "(which observations establish a price), update (when the ask changes or a quote is reassessed) "
                "and execution (when orders are submitted or accepted and what size can fill), and the settings "
                "those choices make active. Part of the instrument; its revision is stored with every decision.")
    return ""



def _holds(clause: dict, choices: dict, active: dict[str, Any]) -> bool:
    for k, vals in clause.items():
        if k in ("profile", *SELECTORS):
            if choices.get(k) not in vals:
                return False
        elif k not in active or active[k] not in vals:
            return False
    return True


def active_fields(choices: dict, settings: dict) -> list[dict]:
    """The settings the choices make active, in declaration order — a condition on another field reads it only when that field is itself active (and set)."""
    out, seen = [], {}
    for f in fields():
        if all(_holds(c, choices, seen) for c in f.get("when") or []):
            out.append(f)
            if f["id"] in settings:
                seen[f["id"]] = settings[f["id"]]
    return out


def with_defaults(pol: dict) -> dict:
    pol = {**pol, "settings": dict(pol.get("settings") or {})}
    defaults = registry().get("enum_defaults") or {}
    for _ in range(len(fields()) + 1):
        add = {f["id"]: defaults[f["id"]] for f in active_fields(pol, pol["settings"])
               if f["type"] == "enum" and f["id"] in defaults and f["id"] not in pol["settings"]}
        if not add:
            break
        pol["settings"].update(add)
    order = [f["id"] for f in fields()]
    pol["settings"] = {k: pol["settings"][k] for k in order if k in pol["settings"]}
    return pol


def preset(profile_id: str) -> dict:
    """A profile's starting policy: its default choices and the enum defaults of its active settings (amounts, feeds and thresholds stay unbound)."""
    p = profiles().get(profile_id)
    if not p:
        raise KeyError(profile_id)
    return with_defaults({"version": VERSION, "profile": profile_id, **p["defaults"], "settings": {}})


def clean_draft(raw: Any) -> dict | None:
    if not isinstance(raw, dict) or not raw:
        return None
    v = raw.get("version", VERSION)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != VERSION:
        return None
    prof = profiles().get(raw.get("profile")) if isinstance(raw.get("profile"), str) else None
    if not prof:
        return None
    pol: dict[str, Any] = {"version": VERSION, "profile": prof["id"]}
    for k in SELECTORS:
        pol[k] = raw.get(k) if isinstance(raw.get(k), str) and raw.get(k) in prof[k] else prof["defaults"][k]
    got = raw.get("settings") if isinstance(raw.get("settings"), dict) else {}
    settings: dict[str, Any] = {}
    for f in fields():
        if not all(_holds(c, pol, settings) for c in f.get("when") or []):
            continue
        k, val, t = f["id"], got.get(f["id"]), f["type"]
        if t in ("number", "integer"):
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                continue
            settings[k] = _plain(float(val))
        elif t == "enum":
            if isinstance(val, str) and val in [o["id"] for o in f["options"]]:
                settings[k] = val
        elif isinstance(val, str) and val and len(val) <= TEXT_MAX and not CONTROL_RE.search(val):
            settings[k] = val
    pol["settings"] = settings
    return pol


def same(a: dict | None, b: dict | None) -> bool:
    """Whether two policies are the same terms (key order aside; None and {} are no policy)."""
    return json.dumps(a or {}, sort_keys=True, ensure_ascii=False) == json.dumps(b or {}, sort_keys=True,
                                                                               ensure_ascii=False)


def without_revision(pol: Any) -> dict:
    """A policy without its revision (the app numbers it: two policies that differ only there are the same terms); {} for none."""
    if not isinstance(pol, dict) or not pol:
        return {}
    s = pol.get("settings") if isinstance(pol.get("settings"), dict) else None
    if s is None or REVISION not in s:
        return pol
    return {**pol, "settings": {k: v for k, v in s.items() if k != REVISION}}


def same_terms(a: dict | None, b: dict | None) -> bool:
    """`same`, the revision aside."""
    return same(without_revision(a), without_revision(b))


def owner_of(key: Any) -> str:
    k = str(key or "")
    if k in MEMBER_KEYS:
        return "member"
    if k in DATA_KEYS:
        return "data"
    if k in APP_KEYS:
        return "app"
    return "agent"


def owners() -> dict[str, str]:
    out = {k: owner_of(k) for k in ("profile", *SELECTORS)}
    out.update({f["id"]: owner_of(f["id"]) for f in fields()})
    return out


def missing_by_owner(pol: Any) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"member": [], "data": [], "agent": []}
    try:
        if not isinstance(pol, dict) or not pol:
            return out
        for k in clean(pol)[1].get("missing_bindings") or []:
            who = owner_of(k)
            if who in out:
                out[who].append(k)
    except Exception:
        pass
    return out


def carry(draft: Any, cur: Any, *, data: Any = None) -> dict | None:
    try:
        if not isinstance(draft, dict) or not draft:
            return None
        ds = draft.get("settings") if isinstance(draft.get("settings"), dict) else {}

        def settings_of(p: Any) -> dict:
            return (p.get("settings") if isinstance(p, dict) and isinstance(p.get("settings"), dict) else None) or {}
        cs, dt = settings_of(cur), settings_of(cur if data is None else data)
        out = {k: draft[k] for k in ("version", "profile", *SELECTORS) if k in draft}
        settings = {k: v for k, v in cs.items() if owner_of(k) == "agent"}
        same_ref = reference_of(draft) == reference_of(cur if data is None else data)
        settings.update({k: v for k, v in dt.items() if owner_of(k) == "app" or (same_ref and owner_of(k) == "data")})
        settings.update({k: ds[k] for k in ds if owner_of(k) == "member"})
        order = [f["id"] for f in fields()]
        out["settings"] = {**{k: settings[k] for k in order if k in settings},
                           **{k: v for k, v in settings.items() if k not in order}}
        return out
    except Exception:
        return draft if isinstance(draft, dict) else None


def reference_of(pol: Any) -> str:
    try:
        if not isinstance(pol, dict) or not pol:
            return ""
        if pol.get("reference"):
            return str(pol["reference"])
        prof = profiles().get(pol.get("profile")) or {}
        return str((prof.get("defaults") or {}).get("reference") or "")
    except Exception:
        return ""


def number(pol: Any, revision: str) -> dict:
    if not isinstance(pol, dict) or not pol:
        return pol
    s = {k: v for k, v in (pol.get("settings") or {}).items() if k != REVISION}
    if revision:
        s[REVISION] = revision
    order = [f["id"] for f in fields()]
    return {**pol, "settings": {**{k: s[k] for k in order if k in s}, **{k: v for k, v in s.items() if k not in order}}}


def summary(pol: dict | None) -> str:
    if not pol:
        return "none"
    rev = (pol.get("settings") or {}).get("policy_revision")
    return "/".join(str(pol.get(k)) for k in ("profile", *SELECTORS)) + (f" (revision {rev})" if rev else "")


def when_words(f: dict) -> str:
    return " and ".join(" or ".join(f"{k} is {' or '.join(v)}" for k, v in c.items()) for c in f.get("when") or [])


EXIT_HOW = ("an exit policy is {version: 1, profile, reference, update, execution, settings}: choose the profile "
            "whose market the sale meets, then its reference, update and execution (only the profile's own), then "
            "the settings those choices make active (`active_when`; a condition on another setting reads it only "
            "while that one is active). Leave out what the evidence does not give — amounts, feeds, thresholds: the "
            "policy is then a DRAFT (binding_status draft, missing_bindings) and the executor does not start on it. "
            "The route's sell arrangement must be the one the behaviour needs (`arrangement`): `hcb instrument check "
            "--exit-policy …` says when it is not and names the compatible route. Percentages in percent (2 = 2%); "
            "amounts in the quote currency per unit. Record it with `hcb instrument set … --exit-policy JSON` (or "
            "--exit-policy-file PATH).")


def registry_view() -> dict:
    reg = registry()
    if not reg:
        return {"version": None, "profiles": [], "settings": [],
                "how": "this app carries no exit policy registry (catalogue 2.0)"}
    labels = {k: {x["id"]: x["label"] for x in reg.get(k) or []} for k in SELECTORS}
    settings = []
    for f in reg.get("fields") or []:
        s: dict[str, Any] = {"id": f["id"], "label": f["label"], "type": f["type"],
                             "help": REVISION_HELP if f["id"] in APP_KEYS else f["help"]}
        if f.get("options"):
            s["options"] = [o["id"] for o in f["options"]]
            if f["id"] in (reg.get("enum_defaults") or {}):
                s["default"] = reg["enum_defaults"][f["id"]]
        for k in ("min", "max"):
            if k in f:
                s[k] = _plain(float(f[k]))
        if f.get("optional"):
            s["optional"] = True
        if f.get("when"):
            s["when"] = f["when"]
            s["active_when"] = when_words(f)
        settings.append(s)
    return {"version": reg.get("version") or VERSION,
            "profiles": [{"id": p["id"], "label": p["label"], "help": p["help"],
                          **{k: [{"id": x, "label": labels[k].get(x, x)} for x in p[k]] for k in SELECTORS},
                          "defaults": p["defaults"]} for p in reg.get("profiles") or []],
            **{k: reg.get(k) or [] for k in SELECTORS},
            "settings": settings, "enum_defaults": reg.get("enum_defaults") or {},
            "arrangement": [{"when": a["when"], "sell_role": a["role"], "sell_price": a["price"],
                             "behaviour": a["words"]} for a in reg.get("arrangement") or []],
            "how": EXIT_HOW}


def _template_parts(t: str) -> list[str]:
    """A template split alternately into its literal parts and its fields: [literal, field, literal, …]."""
    out, last = [], 0
    for m in re.finditer(r"\{[^}]*\}", t):
        out += [t[last:m.start()], m.group(0)]
        last = m.end()
    return [*out, t[last:]]


def conflict_re() -> re.Pattern:
    """Matches the words of a route that cannot carry the policy, or of one that needs a policy (WORDS required, short, sell, timing, family_sell): market_setup paths them to business.instrument.exit_policy."""
    alts = ["".join(".+?" if i % 2 else re.escape(p) for i, p in enumerate(_template_parts(WORDS[k])))
            for k in ("required", "short", "sell", "timing", "family_sell")]
    return re.compile(r"^(?:" + "|".join(alts) + r")$", re.S)



def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        f = float(v)
    elif isinstance(v, str) and v.strip():
        try:
            f = float(v.strip())
        except ValueError:
            return None
    else:
        return None
    return f if math.isfinite(f) else None


def js_num(v: Any) -> str:
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return str(v)
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return str(v)
    if math.isnan(f):
        return "NaN"
    if math.isinf(f):
        return "Infinity" if f > 0 else "-Infinity"
    if f == 0:
        return "0"
    if f < 0:
        return "-" + js_num(-f)
    _, dig, ex = decimal.Decimal(repr(f)).normalize().as_tuple()
    digits = "".join(map(str, dig))
    k, n = len(digits), len(digits) + int(ex)
    if k <= n <= 21:
        return digits + "0" * (n - k)
    if 0 < n <= 21:
        return digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return "0." + "0" * (-n) + digits
    exp = n - 1
    sign = "+" if exp >= 0 else "-"
    return (digits if k == 1 else digits[0] + "." + digits[1:]) + "e" + sign + str(abs(exp))


def _plain(f: float) -> int | float:
    return int(f) if f.is_integer() and abs(f) < 2 ** 53 else f


def empty_report() -> dict:
    return {"binding_status": "", "missing_bindings": [], "validation_errors": [], "conflict": ""}


def clean(raw: Any, *, family: dict | None = None, sell: dict | None = None) -> tuple[dict | None, dict]:
    """A posted exit policy → (the policy with only its active, typed settings — None when `raw` is empty —, the report {binding_status bound|draft, missing_bindings[], validation_errors[], conflict})."""
    rep = empty_report()
    if raw in (None, "", {}):
        if family and family.get("requires_exit_policy"):
            rep["validation_errors"].append(required_words(family))
        return None, rep
    errs = rep["validation_errors"]
    if not isinstance(raw, dict):
        errs.append(WORDS["object"])
        return None, rep
    v = raw.get("version", VERSION)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != VERSION:
        errs.append(WORDS["version"].format(v=v))
        return None, rep
    profs = profiles()
    pid = raw.get("profile")
    if pid not in profs:
        errs.append(WORDS["profile"].format(v=pid, ids=", ".join(profs)))
        return None, rep
    prof = profs[pid]
    pol: dict[str, Any] = {"version": VERSION, "profile": pid}
    for k in SELECTORS:
        val = raw.get(k) or prof["defaults"][k]
        if val not in prof[k]:
            errs.append(WORDS["choice"].format(k=k, v=val, profile=pid, ids=", ".join(prof[k])))
            val = prof["defaults"][k]
        pol[k] = val
    got = raw.get("settings") if raw.get("settings") is not None else {}
    if not isinstance(got, dict):
        errs.append(WORDS["settings"])
        got = {}
    known = {f["id"]: f for f in fields()}
    for k in got:
        if k not in known:
            errs.append(WORDS["unknown"].format(k=k))
    settings: dict[str, Any] = {}
    seen: dict[str, Any] = {}
    for f in fields():
        if not all(_holds(c, pol, seen) for c in f.get("when") or []):
            continue
        k = f["id"]
        val = got.get(k)
        if val is None or (isinstance(val, str) and not val.strip()):
            if not f.get("optional") and k not in APP_KEYS:
                rep["missing_bindings"].append(k)
            continue
        t = f["type"]
        if t in ("number", "integer"):
            n = _num(val)
            if n is None:
                errs.append(WORDS["number"].format(k=k))
                continue
            if t == "integer" and not n.is_integer():
                errs.append(WORDS["integer"].format(k=k))
                continue
            if "min" in f and n < f["min"]:
                errs.append(WORDS["positive"].format(k=k) if 0 < f["min"] < 1e-3 else
                            WORDS["min"].format(k=k, lo=_plain(float(f["min"]))))
                continue
            if "max" in f and n > f["max"]:
                errs.append(WORDS["max"].format(k=k, hi=_plain(float(f["max"]))))
                continue
            settings[k] = _plain(n)
        elif t == "enum":
            ids = [o["id"] for o in f["options"]]
            if val not in ids:
                errs.append(WORDS["enum"].format(k=k, v=val, ids=", ".join(ids)))
                continue
            settings[k] = val
        else:
            if not isinstance(val, (str, int, float)) or isinstance(val, bool):
                errs.append(WORDS["text"].format(k=k, n=TEXT_MAX))
                continue
            s = str(val).strip()
            if len(s) > TEXT_MAX or CONTROL_RE.search(s):
                errs.append(WORDS["text"].format(k=k, n=TEXT_MAX))
                continue
            settings[k] = s
        seen[k] = settings[k]
    if "floor" in settings and "cap" in settings and settings["floor"] > settings["cap"]:
        errs.append(WORDS["floor_cap"].format(floor=settings["floor"], cap=settings["cap"]))
    if "pulse_minutes" in settings and "cycle_minutes" in settings and \
            settings["pulse_minutes"] >= settings["cycle_minutes"]:
        errs.append(WORDS["pulse_cycle"].format(pulse=settings["pulse_minutes"], cycle=settings["cycle_minutes"]))
    pol["settings"] = settings
    if family is not None and sell is not None:
        rep["conflict"] = fits(family, sell, pol)
    rep["binding_status"] = "draft" if rep["missing_bindings"] else "bound"
    return pol, rep


def report(policy: dict | None, *, family: dict | None = None, sell: dict | None = None,
           stored: bool = False) -> dict:
    """The report of a stored (already clean) policy: binding status, missing bindings, errors, conflict."""
    rep = clean(policy, family=family, sell=sell)[1]
    if stored and isinstance(policy, dict) and policy and rep.get("binding_status") and \
            not str((policy.get("settings") or {}).get(REVISION) or "").strip():
        order = [f["id"] for f in fields()]
        miss = sorted({*rep["missing_bindings"], REVISION}, key=lambda k: order.index(k) if k in order else len(order))
        rep = {**rep, "missing_bindings": miss, "binding_status": "draft"}
    return rep


def export(policy: dict | None, rep: dict) -> dict | None:
    """The configuration's exit_policy object as the explorer exports it (None: a legacy route without one — the key is omitted)."""
    if not policy:
        return None
    return {**policy, "binding_status": rep.get("binding_status") or "draft",
            "missing_bindings": list(rep.get("missing_bindings") or []),
            "validation_errors": [*(rep.get("validation_errors") or []), *([rep["conflict"]] if rep.get("conflict")
                                                                            else [])]}



def _matches(when: dict, pol: dict) -> bool:
    return all(pol.get(k) in vals for k, vals in when.items())


def need(pol: dict) -> dict | None:
    """The sell arrangement the policy's behaviour needs: {role, price[] (preferred first), words} — None when no rule of the map matches (it cannot then be checked)."""
    for a in registry().get("arrangement") or []:
        if _matches(a["when"], pol):
            return a
    return None


def _family_accepts(family: dict, pol: dict) -> str:
    sc = family.get("structural_choices") or {}
    if sc.get("base") == "short.cover":
        return WORDS["short"]
    rule = sc.get("close_rule")
    nd = need(pol) or {}
    words = nd.get("words") or "this policy"
    if rule == "exit_policy_h":
        return ""
    if sc.get("base") != "long.asset":
        return WORDS["timing"].format(family=family["id"], rule=rule, need=words)
    if rule == "through_h" and sc.get("leg_sequence") == "acquire_exit" and pol["execution"] == "customer_orders":
        return ""
    if rule == "at_h" and pol["profile"] == "deep_book" and pol["execution"] == "at_horizon":
        return ""
    if rule == "immediate" and pol["profile"] == "deep_book" and pol["execution"] == "immediate":
        return ""
    return WORDS["timing"].format(family=family["id"], rule=rule, need=words)


def _sell_ok(family: dict, sell: dict) -> bool:
    req = family.get("sell_requires") or {}
    if not all(sell.get(k) in v for k, v in req.items()):
        return False
    alts = family.get("sell_any")
    return not alts or any(all(sell.get(k) in v for k, v in alt.items()) for alt in alts)


def required_words(family: dict) -> str:
    """Why a family that sells only under an exit policy cannot go without one — named by its title (and its id)."""
    return WORDS["required"].format(family=family.get("id") or "", title=family.get("title") or family.get("id") or "")


def fits(family: dict, sell: dict, pol: dict | None) -> str:
    if not pol:
        return required_words(family) if family.get("requires_exit_policy") else ""
    nd = need(pol)
    if nd and (sell.get("role") != nd["role"] or sell.get("price") not in nd["price"]):
        return WORDS["sell"].format(need=nd["words"], role=nd["role"], prices=" or ".join(nd["price"]),
                                    sell=sell.get("id"))
    return _family_accepts(family, pol)


SCOPES = ("different_from_buy", "same_as_buy", "multiple", "one_of_buy_venues")


def suggest(g: Any, row: dict | None, pol: dict) -> dict | None:
    nd = need(pol)
    if not nd:
        return None
    fams = []
    if row:
        fam = g.family(row["family"])
        if fam and not _family_accepts(fam, pol):
            fams.append(fam)
    cf = g.family("configured_exit")
    if cf and cf not in fams:
        fams.append(cf)
    buys = []
    if row and g.buys[g.bi[row["buy_bundle"]]].get("ordinary_purchase"):
        buys.append(row["buy_bundle"])
    if cf:
        buys.append(cf["representative_pair"][0])
    scope_pref = ([row["sell_venues"]] if row else []) + [s for s in SCOPES if not row or s != row["sell_venues"]]
    for fam in fams:
        for b in dict.fromkeys(buys):
            for price in nd["price"]:
                for scope in scope_pref:
                    sid = f"{nd['role']}-{price}-{scope}"
                    if sid not in g.si or b not in g.bi:
                        continue
                    fi, bi, si = g.fi[fam["id"]], g.bi[b], g.si[sid]
                    if not g.why_not(g.families[fi], g.buys[bi], g.sells[si]) and \
                            not fits(g.families[fi], g.sells[si], pol):
                        return g.row(fi, bi, si)
    return None


def setting_items(pol: dict | None) -> list[dict]:
    if not pol:
        return []
    fld = {f["id"]: f for f in fields()}
    out = []
    for k, v in (pol.get("settings") or {}).items():
        f = fld.get(k) or {}
        word = next((o.get("label") or "" for o in f.get("options") or [] if o.get("id") == v), "") \
            if f.get("type") == "enum" else ""
        val = js_num(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else f"{v}"
        out.append({"key": k, "label": f.get("label", k), "value": val, "word": word})
    return out


def describe(pol: dict | None) -> list[str]:
    if not pol:
        return []
    prof = profiles().get(pol.get("profile")) or {}
    lines = [f"Exit policy (v{pol.get('version')}, {prof.get('label', pol.get('profile'))}): "
             + "; ".join(f"{k} {(option(k, pol.get(k)) or {}).get('label', pol.get(k))}" for k in SELECTORS)]
    lines += [f"- {x['label']} (`{x['key']}`): " + "\n  ".join(x["value"].splitlines() or [""])
              for x in setting_items(pol)]
    return lines



def appended() -> dict:
    return overlay().get("append") or {}


def original_counts() -> tuple[int, int, int]:
    """(families, buys, sells) of the catalogue before the appended entries — the positional shortname keeps them."""
    oc = overlay().get("original_counts") or {}
    return int(oc.get("families") or 0), int(oc.get("buy") or 0), int(oc.get("sell") or 0)


GLOSSARY_SECTION = "Exit policy (catalogue 2.1)"


def glossary_entries(families: list[dict], buys: list[dict], sells: list[dict], orig: tuple[int, int, int],
                     ov: dict | None = None) -> list[tuple[str, str, str]]:
    ov = overlay() if ov is None else ov
    if not ov:
        return []
    sec = GLOSSARY_SECTION
    out: list[tuple[str, str, str]] = []
    of, ob, os_ = orig
    for i, f in enumerate(families[of:], start=of):
        out.append((sec, f"F{i} {f['id']}", f"{f['title']}. {f['policy']} {f.get('grouping_basis') or ''}".strip()))
    for i, b in enumerate(buys[ob:], start=ob):
        out.append((sec, f"B{i} {b['id']}", f"{b['terms']} {b['routing']}"))
    for i, x in enumerate(sells[os_:], start=os_):
        out.append((sec, f"S{i} {x['id']}", f"{x['terms']} {x['routing']}"))
    for k, d in {**(ov.get("operations") or {}), **(ov.get("close_rules") or {})}.items():
        out.append((sec, k, d))
    reg = ov.get("exit_policy") or {}
    out.append((sec, "exit_policy", define("exit_policy")))
    for kind in ("profiles", *SELECTORS):
        for x in reg.get(kind) or []:
            out.append((sec, x["id"], f"{x['label']} ({'exit profile' if kind == 'profiles' else 'exit ' + kind}): "
                                      f"{x['help']}"))
    for f in reg.get("fields") or []:
        opts = f" Values: {', '.join(o['id'] for o in f['options'])}." if f.get("options") else ""
        rng = "".join(f" {w} {f[k]}." for k, w in (("min", "At least"), ("max", "At most")) if k in f)
        when = ""
        if f.get("when"):
            when = " Active when " + " and ".join(
                " or ".join(f"{k} is {', '.join(v)}" for k, v in c.items()) for c in f["when"]) + "."
        out.append((sec, f["id"], f"{f['label']} (exit policy setting, {f['type']}"
                                  f"{', optional' if f.get('optional') else ''}): {f['help']}{opts}{rng}{when}"))
    return out
