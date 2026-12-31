"""Business lifecycle: claim a market, set up its folder, keep the description and its parameters in sync, clone / rework / delete."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import shutil
import tempfile
import time

from . import account, config, db, events, markets, prompts, schemas, skill_gates

SKILLS_DIR = pathlib.Path(__file__).parent / "agent_skills"
KIT_SHIPPED = pathlib.Path(__file__).parent / "data" / "kit_shipped.json"
SKILL_SHIPPED = pathlib.Path(__file__).parent / "data" / "skill_hashes.json"
OWN_MANUALS = frozenset({"registration.md", "connection-robot.md"})
GATED_SKILLS = {"connections.md": "access"}
SKILL_ROOTS = (".claude/skills", ".agents/skills")
LARGE_SKILL = 12_000
SUMMARY_CHARS = 600
_UMASK = os.umask(0o022)
os.umask(_UMASK)


def _cadence_or_blank(v) -> str:
    """Only a machine-readable period becomes the business cadence (the market's descriptive cadence stays in the description; the robot recommends the real one with `hcb cadence recommend`)."""
    from .scheduler_scripts import parse_every
    return str(v) if v and parse_every(v) else ""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:32] or "business"


def skill_index(folder: pathlib.Path) -> list[tuple[str, str]]:
    out = []
    for p in sorted((folder / "skills").rglob("*.md")):
        first = ""
        try:
            for line in p.read_text().splitlines():
                s = line.strip().lstrip("#").strip()
                if s.lower().startswith("description:"):
                    first = s.split(":", 1)[1].strip()
                    break
                if s and not s.startswith("---") and not first:
                    first = s
        except OSError:
            pass
        out.append((str(p.relative_to(folder)), first[:140]))
    return out


KIT_SUFFIXES = (".md", ".txt", ".json", ".py")


def _folder_kit(kd: pathlib.Path, recorded: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    if not kd.is_dir() or kd.is_symlink():
        return out
    for rel, h in sorted((recorded or {}).items()):
        p = _kit_dest(kd, rel) if isinstance(rel, str) else None
        if p is None or not p.is_file() or p.is_symlink() or p.suffix not in KIT_SUFFIXES:
            continue
        try:
            if p.stat().st_size >= 2_000_000:
                continue
            text = p.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        if _sha(text) == h:
            out[rel] = text
    return out


def install_skills(b: dict, market: dict | None, *, version: int | None = None,
                   kit_from: dict | None = None, link_key: str | None = None) -> dict:
    """The generic skills and the market's kit (`skills/market/`; `version`: that market version's kit — a clone keeps its source's)."""
    folder = pathlib.Path(b["folder"])
    sk = folder / "skills"
    sk.mkdir(parents=True, exist_ok=True)
    refresh_skills(b)
    got = markets.kit(b["market_id"], version, link_key) if market else {"files": {}, "version": None, "source": "none"}
    kit = got["files"]
    if got["source"] == "unreachable":
        from . import appstore
        got = {**got, "version": version}
        if not kit and market and kit_from and appstore.is_community(market):
            kit = _folder_kit(pathlib.Path(kit_from["folder"]) / "skills" / "market",
                              (kit_from.get("meta") or {}).get("kit_hashes") or {})
    written: dict[str, str] = {}
    if kit:
        kd = sk / "market"
        kd.mkdir(exist_ok=True)
        for rel, text in kit.items():
            dest = _kit_dest(kd, rel)
            if dest is None:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text)
            written[rel] = _sha(text)
    elif market:
        kd = sk / "market"
        kd.mkdir(exist_ok=True)
        text = (f"# {market.get('name')}\n\nNo published kit for this market yet (level {market.get('level', 0)}).\n\n"
                f"{market.get('long') or market.get('short') or ''}\n\nMenu: {market.get('menu', '')}\n\n"
                f"Data sources known: {market.get('data_sources', '')}\n" + _market_extras(market))
        (kd / "README.md").write_text(text)
        written["README.md"] = _sha(text)
    if written and b.get("id"):
        db.merge_meta(b["id"], kit_hashes=written)
    return {"version": got["version"], "source": got["source"]}


def _market_extras(market: dict) -> str:
    lines = []
    if market.get("outcomes"):
        lines.append(f"How outcomes can be learned: {market['outcomes']}")
    if market.get("cadence"):
        lines.append(f"Cadence: {market['cadence']}")
    ex = market.get("execution") if isinstance(market.get("execution"), dict) else {}
    if ex.get("kind") or ex.get("how"):
        lines.append("Execution: " + " — ".join(str(x) for x in (ex.get("kind"), ex.get("how")) if x)
                     + (f" ({ex['url']})" if ex.get("url") else ""))
    links = [l for l in market.get("links") or [] if isinstance(l, dict) and l.get("url")]
    if links:
        lines.append("Links:\n" + "\n".join(f"- {l.get('title') or l['url']}: {l['url']}" for l in links))
    return "".join(f"\n{x}\n" for x in lines)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _kit_dest(kd: pathlib.Path, rel: str) -> pathlib.Path | None:
    dest = (kd / rel).resolve()
    return dest if kd.resolve() in dest.parents else None


def _skill_gates(b: dict) -> set[str]:
    from . import connections
    on = {"access"} if connections.offered() else set()
    try:
        from . import p34_context
        return on | {"v3"} if b.get("id") and p34_context.offered(b) else on
    except Exception:
        return on


def _drop_copy(dest: pathlib.Path, sha: str) -> bool:
    """A skill's copy goes, when it is still what the app wrote (`sha`)."""
    try:
        if dest.is_symlink() or hashlib.sha256(dest.read_bytes()).hexdigest() != sha:
            return False
        dest.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def refresh_skills(b: dict) -> list[str]:
    sk = pathlib.Path(b["folder"]) / "skills"
    if not sk.parent.is_dir():
        return []
    sk.mkdir(exist_ok=True)
    cur_b = db.business(b["id"]) if b.get("id") else None
    recorded = dict(((cur_b or b).get("meta") or {}).get("skill_hashes") or {})
    known, shipped, replaced = dict(recorded), None, []
    gates = _skill_gates(cur_b or b)
    for p in sorted(SKILLS_DIR.glob("*.md")):
        if p.name in OWN_MANUALS:
            continue
        if GATED_SKILLS.get(p.name, "") not in ("", *gates):
            if (sha := recorded.get(p.name)) and _drop_copy(sk / p.name, sha):
                known.pop(p.name)
            continue
        try:
            data = skill_gates.render(p.read_bytes(), gates)
        except OSError:
            continue
        new = hashlib.sha256(data).hexdigest()
        dest = sk / p.name
        if dest.exists() or dest.is_symlink():
            if not dest.is_file() or dest.is_symlink():
                continue
            try:
                cur = hashlib.sha256(dest.read_bytes()).hexdigest()
            except OSError:
                continue
            if cur == new:
                known[p.name] = new
                continue
            if recorded.get(p.name) != cur:
                if shipped is None:
                    try:
                        shipped = {k: set(v) for k, v in json.loads(SKILL_SHIPPED.read_text()).items()}
                    except (OSError, ValueError, AttributeError):
                        shipped = {}
                if cur not in shipped.get(p.name, ()):
                    continue
            replaced.append(p.name)
        fd, tmp = tempfile.mkstemp(dir=sk, prefix=f".{p.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.chmod(tmp, 0o666 & ~_UMASK)
            os.replace(tmp, dest)
        except BaseException:
            pathlib.Path(tmp).unlink(missing_ok=True)
            raise
        known[p.name] = new
    if known != recorded and b.get("id"):
        db.merge_meta(b["id"], skill_hashes=known)
    return replaced


def refresh_kit(b: dict) -> list[str]:
    """Bring the folder's copy of the market kit (`skills/market/`) up to the kit HyperC publishes now — a corrected kit reaches businesses claimed before the correction."""
    from . import appstore
    market = markets.get(b["market_id"])
    if not market:
        return []
    if not appstore.kit_refresh_silent(market):
        return install_awaited_kit(b, market)
    kd = pathlib.Path(b["folder"]) / "skills" / "market"
    if not kd.parent.is_dir():
        return []
    kit = markets.kit_files(b["market_id"])
    if not kit:
        return []
    return _apply_kit(b, kd, kit, shipped_ok=True)


def install_awaited_kit(b: dict, market: dict) -> list[str]:
    from . import appstore
    row = appstore.snapshot(b)
    if not appstore.kit_awaited(row, market):
        return []
    kd = pathlib.Path(b["folder"]) / "skills" / "market"
    if not kd.parent.is_dir():
        return []
    got = markets.kit(b["market_id"], appstore._int(row["version"]))
    if got["source"] == "refused":
        appstore.kit_installed(b, None, "refused")
        return []
    if got["source"] != "hub":
        return []
    kd.mkdir(exist_ok=True)
    cur_b = db.business(b["id"]) or b
    written = _apply_kit(cur_b, kd, got["files"], shipped_ok=False)
    appstore.kit_installed(b, got["version"], "hub")
    return written


def _apply_kit(b: dict, kd: pathlib.Path, kit: dict[str, str], *, shipped_ok: bool) -> list[str]:
    """Write `kit` into `kd` where a file is missing or still the copy the app wrote (its hash in meta.kit_hashes — or, `shipped_ok`, a version HyperC shipped: KIT_SHIPPED); record the hashes."""
    recorded = dict(b["meta"].get("kit_hashes") or {})
    known, shipped, written = dict(recorded), None, []
    for rel, text in kit.items():
        dest = _kit_dest(kd, rel)
        if dest is None:
            continue
        new = _sha(text)
        if dest.is_file():
            try:
                cur = _sha(dest.read_text())
            except (OSError, UnicodeDecodeError):
                continue
            if cur == new:
                known[rel] = new
                continue
            if recorded.get(rel) != cur:
                if not shipped_ok:
                    continue
                if shipped is None:
                    try:
                        shipped = set(json.loads(KIT_SHIPPED.read_text()))
                    except (OSError, ValueError):
                        shipped = set()
                if cur not in shipped:
                    continue
        elif dest.exists() or dest.is_symlink():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text)
        known[rel] = new
        written.append(rel)
    if known != recorded:
        db.merge_meta(b["id"], kit_hashes=known)
    return written


def write_agents_md(b: dict) -> None:
    folder = pathlib.Path(b["folder"])
    if not folder.is_dir():
        return
    market = markets.get(b["market_id"])
    replaced = refresh_skills(b)
    if replaced and b.get("id"):
        events.emit("supervisor", "HyperC updated the generic skills " + ", ".join(f"skills/{f}" for f in replaced)
                    + " — the robot reads the new version at its next step", business_id=b["id"])
    _put(folder / "AGENTS.md", prompts.agents_md(b, market, account.capabilities(), skill_index(folder)))
    write_agent_files(b, market)
    if (folder / "exit").is_dir() and b.get("id"):
        from . import execution
        execution.refresh_kit(b)
    if (folder / "process").is_dir() and b.get("id"):
        from . import bizproc_code
        bizproc_code.refresh_kit(b)
    if (folder / "text" / "hcb_text.py").is_file() and b.get("id"):
        from . import text_features
        text_features.refresh_kit(b)
    from . import contract
    try:
        contract.write_line_item_file(b)
    except Exception as e:
        events.emit("error", f"could not write decision_line_item.md: {e}", business_id=b.get("id"))


def refresh_agent_files(b: dict | None, *, agents_md: bool = True) -> None:
    """write_agents_md (or only the other agents' files) for hooks that must never fail because of it: after a robot run, a description edit, a page view."""
    if not b:
        return
    try:
        if agents_md:
            write_agents_md(b)
        else:
            write_agent_files(b)
    except Exception as e:
        events.emit("error", f"could not refresh the agent manuals in the folder: {e}", business_id=b["id"])


def _put(path: pathlib.Path, text: str) -> None:
    """Write when the content changed, atomically: an agent may be reading the file, and two runs ending at once may both refresh it."""
    try:
        if path.read_text() == text:
            return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.chmod(tmp, 0o666 & ~_UMASK)
        os.replace(tmp, path)
    except BaseException:
        pathlib.Path(tmp).unlink(missing_ok=True)
        raise


def _ours(path: pathlib.Path) -> bool:
    """Generated by this app (so it may be rewritten or removed), not written by the member or their agent."""
    try:
        with open(path, errors="replace") as fh:
            return prompts.GENERATED in fh.read(600)
    except OSError:
        return False


def write_agent_files(b: dict, market: dict | None = None) -> None:
    folder = pathlib.Path(b["folder"])
    if not folder.is_dir():
        return
    if market is None:
        market = markets.get(b["market_id"])
    claude = folder / "CLAUDE.md"
    if not claude.exists() or _ours(claude):
        _put(claude, prompts.claude_md())
    mirror_skills(folder)
    _put(folder / "CONNECT_AGENT.md", prompts.connect_agent_md(
        b, market, summary(b), app=None, port=config.PORT, public_base=config.PUBLIC_BASE_URL))


_FRONT = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)


def skill_name(rel: pathlib.PurePath) -> str:
    parts = list(rel.with_suffix("").parts)
    if parts[-1].lower() == "readme":
        parts[-1] = "guide"
    return re.sub(r"[^a-z0-9]+", "-", "-".join(parts).lower()).strip("-")[:64].strip("-") or "skill"


def _plain(md: str) -> str:
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", md)
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"(\*\*|__)(.+?)\1", r"\2", s)
    s = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"\1", s)
    s = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", s, flags=re.M)
    s = re.sub(r"^\s*>\s?", "", s, flags=re.M)
    return re.sub(r"\s+", " ", s).strip()


def _clip(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    cut = s[:n - 1]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end > n * 0.6:
        return cut[:end + 1]
    return cut[:cut.rfind(" ")].rstrip(" ,;:—-") + "…"


def _first_paragraph(lines: list[str]) -> str:
    """The first run of prose lines (no headings, tables, code) in `lines`."""
    para: list[str] = []
    code = False
    for line in lines:
        s = line.strip()
        if s.startswith("```"):
            code = not code
            if para:
                break
            continue
        if code or s.startswith("|") or re.match(r"#{1,6}\s", s) or not s:
            if para:
                break
            continue
        para.append(s)
    return _plain(" ".join(para))


def skill_description(text: str, fallback: str) -> str:
    """A skill's description from its own first lines: its `description:`, else its title and first paragraph."""
    fm = _FRONT.match(text)
    if fm:
        m = re.search(r"^description:\s*(.+)$", fm.group(1), re.M)
        if m and m.group(1).strip().strip("\"'"):
            return _clip(m.group(1).strip().strip("\"'"), 400)
    body = text[fm.end():] if fm else text
    title = next((m.group(1).strip() for m in re.finditer(r"^#{1,6}\s+(.+)$", body, re.M)), "")
    para = _first_paragraph(body.splitlines())
    desc = f"{title}. {para}" if title and para else (title or para)
    return _clip(_plain(desc), 400) or fallback


def mirror_skills(folder: pathlib.Path) -> list[str]:
    want: dict[str, str] = {}
    for p in sorted((folder / "skills").rglob("*.md")):
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        source = p.relative_to(folder).as_posix()
        name = base = skill_name(p.relative_to(folder / "skills"))
        n = 2
        while name in want:
            name, n = f"{base}-{n}", n + 1
        fm = _FRONT.match(text)
        body = text[fm.end():] if fm else text
        if len(text) > LARGE_SKILL:
            title = next((m.group(1).strip() for m in re.finditer(r"^#{1,6}\s+(.+)$", body, re.M)), name)
            body = prompts.skill_pointer(title, source, len(text))
        want[name] = prompts.skill_md(name, skill_description(text, f"How-to from {source}"), source, body)
    for rel in SKILL_ROOTS:
        root = folder / rel
        if root.is_dir():
            for d in root.iterdir():
                f = d / "SKILL.md"
                if d.is_dir() and d.name not in want and _ours(f):
                    f.unlink(missing_ok=True)
                    try:
                        d.rmdir()
                    except OSError:
                        pass
        for name, text in want.items():
            f = root / name / "SKILL.md"
            if f.exists() and not _ours(f):
                continue
            _put(f, text)
    return sorted(want)


def summary(b: dict, limit: int = SUMMARY_CHARS) -> str:
    """A short plain summary of the business for prompts: the first paragraph of the description's business section (else of any section but the parameters)."""
    text = re.sub(r"<!--.*?-->", "", b.get("description") or "", flags=re.S)
    lines = text.splitlines()
    heads = [(i, m.group(1)) for i, l in enumerate(lines) if (m := re.match(r"#{2,6}\s+(.+)$", l.strip()))]
    biz = [i for i, t in heads if "business" in t.lower()]
    other = [i for i, t in heads if "parameter" not in t.lower()]
    start = biz[0] if biz else other[0] if other else None if heads else -1
    para = _first_paragraph(lines[start + 1:]) if start is not None else ""
    if para and not para.lower().startswith("describe the business:"):
        return _clip(para, limit)
    m = markets.get(b["market_id"]) or {}
    return _clip(_plain(m.get("short") or ""), limit)


def folder_for(market_id: str, bid: str) -> pathlib.Path:
    """The folder `create` makes for business `bid` on `market_id`."""
    return config.WORKDIR / f"{_slug(market_id)}-{bid[-6:]}"


def create(market_id: str, *, name: str | None = None, door: str = "new", intro: str = "",
           params: dict | None = None, description: str | None = None, clone_of: str | None = None,
           bid: str | None = None, robot_model: str | None = None, version: int | None = None,
           link_key: str | None = None) -> dict:
    """A new business on `market_id`: its folder, row, line item, skills and manuals."""
    from . import appstore, hub_store, workflow_schema
    if link_key and not clone_of:
        try:
            market = appstore.fresh_entry(market_id, link_key)
        except hub_store.HubDown:
            raise ValueError(appstore.LINK_WORDS["down"]) from None
        if market is None:
            raise ValueError(appstore.LINK_WORDS["unknown"])
    else:
        market = markets.get(market_id, snapshot=bool(clone_of))
    if market is None:
        raise ValueError(f"unknown market {market_id!r}")
    latest = appstore._int(market.get("version"))
    if version is not None and not clone_of and (version < 1 or latest is None or version > latest):
        raise ValueError(appstore.LINK_WORDS["unknown_version"].format(name=market.get("name") or market_id,
                                                                       latest=latest or 1))
    market = appstore.check_claim(market_id, clone=bool(clone_of), market=market, link_key=link_key) or market
    bid = bid or db.new_id("biz")
    if db.business(bid):
        raise ValueError(f"business {bid} exists already")
    name = name or market["name"]
    folder = folder_for(market_id, bid)
    for sub in ("data/raw", "research", "collectors", "monitors", "fits", "trades", "memory", "skills", "images"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    p = dict(market.get("default_params") or {})
    p.update(params or {})
    b = {"id": bid, "name": name, "market_id": market_id, "door": door, "stage": "define", "status": "running",
         "folder": str(folder), "params": p, "autopilot": 0}
    desc = description or prompts.description_template(b, market, intro)
    (folder / "business_description.md").write_text(desc)
    mem = folder / "memory" / "MEMORY.md"
    if not mem.exists():
        mem.write_text(f"# Memory — {name}\n\n(The robot appends durable facts here with `hcb memory add`.)\n")
    t = time.time()
    db.insert("businesses", {"id": bid, "name": name, "market_id": market_id, "door": door, "stage": "define",
                             "status": "running", "folder": str(folder), "description": desc,
                             "params": db.jdump(sync_params_from_text(desc) or p), "created_at": t,
                             "updated_at": t, "cadence": _cadence_or_blank(p.get("cadence_every")),
                             "meta": db.jdump({**({"clone_of": clone_of} if clone_of else {}),
                                               **({"robot_model": robot_model} if robot_model else {})})})
    from . import contract
    b = db.business(bid)
    try:
        contract.set_line_item(bid, contract.default_line_item(b, market), who="template")
    except Exception as e:
        events.emit("error", f"could not store the template line item: {e}", business_id=bid)
    b = db.business(bid)
    got = install_skills(b, market, version=appstore.clone_version(clone_of, market) if clone_of else version,
                         kit_from=db.business(clone_of) if clone_of else None,
                         link_key=None if clone_of else link_key)
    appstore.record_install(b, market, got["version"], copy_from=clone_of, kit_source=got["source"],
                            link_key=None if clone_of else link_key)
    src_origin = ((db.business(clone_of) or {}).get("meta") or {}).get("origin") if clone_of else None
    origin = src_origin if isinstance(src_origin, dict) else appstore.origin_of(
        market, got["version"] if got["version"] is not None else version)
    if origin:
        db.merge_meta(bid, origin=origin)
    b = db.business(bid)
    try:
        from . import calc_budget
        if clone_of:
            src = calc_budget._stored(db.business(clone_of) or {})
            if src:
                exp = src.get("experiment") if isinstance(src.get("experiment"), dict) else {}
                exp = {k: exp[k] for k in ("state", "rec", "at", "why") if k in exp} \
                    if exp.get("state") in ("done", "skipped") else {}
                db.update_business(bid, calc_budget=db.jdump({**{k: v for k, v in src.items() if k != "experiment"},
                                                              **({"experiment": exp} if exp else {})}))
        else:
            calc_budget.apply_market(b)
        b = db.business(bid) or b
    except Exception as e:
        events.emit("error", f"the market's calculation budget was not applied: {e}", business_id=bid)
    write_agents_md(b)
    events.system(bid, f"Business created on market {market['name']} in {folder}")
    db.notify(bid, "info", f"“{name}” claimed. Read the business description and adjust it to your liking — "
                           "the robot works from it.")
    markets.telemetry(market_id, "claimed", bid, market_version=got["version"])
    from . import licensing
    try:
        licensing.changed(licensing.card_ids_of(bid), "created")
    except Exception as e:
        events.emit("error", f"license checks after a claim: {type(e).__name__}: {str(e)[:300]}", business_id=bid)
    events.state(bid, "businesses")
    return b



def sync_params_from_text(text: str) -> dict:
    m = re.search(re.escape(prompts.PARAMS_START) + r"(.*?)" + re.escape(prompts.PARAMS_END), text, re.S)
    if not m:
        return {}
    labels = {v.lower(): k for k, v in schemas.PARAM_LABELS.items()}
    out = {}
    for line in m.group(1).splitlines():
        mm = re.match(r"\s*-\s*([^:]+):\s*(.*)$", line)
        if mm and mm.group(1).strip().lower() in labels:
            out[labels[mm.group(1).strip().lower()]] = mm.group(2).strip()
    return out


def replace_params_block(text: str, params: dict) -> str:
    block = prompts.params_block(params)
    pat = re.compile(r"## Parameters\s*\n" + re.escape(prompts.PARAMS_START) + r".*?" + re.escape(prompts.PARAMS_END), re.S)
    if pat.search(text):
        return pat.sub(lambda _m: block, text, count=1)
    lines = text.split("\n", 1)
    if lines and lines[0].startswith("# "):
        return lines[0] + "\n\n" + block + "\n" + (lines[1] if len(lines) > 1 else "")
    return block + "\n\n" + text


def description_revision(b: dict, owner: str | None = None) -> str:
    """Identify the working text and its last edit, before any consecutive edits by this worker."""
    change = (b.get("meta") or {}).get("description_changed")
    text = hashlib.sha256((b.get("description") or "").encode()).hexdigest()
    if (owner and isinstance(change, dict) and change.get("by") == "robot" and change.get("run_id") == owner
            and change.get("text_sig") == text and change.get("before")):
        return change["before"]
    return hashlib.sha256(db.jdump([text, change]).encode()).hexdigest()


def _description_changed(bid: str, who: str, *, previous: dict | None = None,
                         run_id: str | None = None, text: str | None = None) -> None:
    change = {"at": time.time(), "by": who}
    if who == "robot" and run_id and previous and previous["id"] == bid and text is not None:
        change.update(run_id=run_id, before=description_revision(previous, run_id),
                      text_sig=hashlib.sha256(text.encode()).hexdigest())
    db.merge_meta(bid, description_changed=change)


def set_description(bid: str, text: str, who: str = "member", *, promote: bool = True) -> dict:
    from . import descriptions
    b = db.business(bid)
    descriptions.accepted(b)
    params = sync_params_from_text(text)
    merged = {**(b["params"] or {}), **params}
    if not params:
        text = replace_params_block(text, merged)
    pathlib.Path(b["folder"], "business_description.md").write_text(text)
    db.update_business(bid, description=text, params=merged)
    from . import outcome_audit
    outcome_audit.note_rule(bid, b["params"], merged, who, member=promote)
    _description_changed(bid, who)
    events.system(bid, f"business description updated by the {who}")
    if promote:
        db.merge_meta(bid, description_member_at=time.time())
        descriptions.promote(db.business(bid), text, by=who, reason="member")
    else:
        descriptions.on_working_changed(bid, by=who)
    events.state(bid, "description")
    refresh_agent_files(db.business(bid), agents_md=False)
    return db.business(bid)


def _accepted_after_params(acc_text: str, before: str, old: dict, merged: dict, clean: dict) -> str:
    work_p, acc_p = sync_params_from_text(before), sync_params_from_text(acc_text)
    robot_keys = {k for k in schemas.PARAM_KEYS if work_p.get(k) != acc_p.get(k)}
    changed = {k: v for k, v in clean.items() if v.strip() != str(old.get(k) or "").strip()}
    return replace_params_block(acc_text, {**merged, **{k: acc_p.get(k, "") for k in robot_keys}, **changed})


def set_params(bid: str, params: dict, who: str = "member", *, promote: bool = True, run: dict | None = None) -> dict:
    from . import descriptions
    b = db.business(bid)
    acc = descriptions.accepted(b)
    old = b["params"] or {}
    before = b["description"] or ""
    clean = {k: str(v) for k, v in params.items() if k in schemas.PARAM_KEYS}
    merged = {**old, **clean}
    text = replace_params_block(before, merged)
    pathlib.Path(b["folder"], "business_description.md").write_text(text)
    db.update_business(bid, description=text, params=merged)
    from . import outcome_audit
    outcome_audit.note_rule(bid, old, merged, descriptions._run_label(run) if run else who, member=promote,
                            keys=[k for k, v in clean.items() if v.strip() != str(old.get(k) or "").strip()])
    _description_changed(bid, who)
    events.system(bid, f"parameters updated by the {who}: " + ", ".join(schemas.PARAM_LABELS[k] for k in clean))
    if promote:
        db.merge_meta(bid, description_member_at=time.time())
        accepted = text if before == acc["text"] else _accepted_after_params(acc["text"], before, old, merged, clean)
        descriptions.promote(db.business(bid), accepted, by=who, reason="member")
        descriptions.on_working_changed(bid, by=(db.business(bid)["meta"].get("p34_pending") or {}).get("by")
                                        or "robot")
    else:
        descriptions.on_working_changed(bid, by=descriptions._run_label(run) if run else who, run=run)
    events.state(bid, "description")
    return db.business(bid)


def reload_description_from_disk(bid: str, run: dict | None = None) -> None:
    from . import descriptions
    b = db.business(bid)
    p = pathlib.Path(b["folder"], "business_description.md")
    try:
        text = p.read_text()
    except OSError:
        return
    if text != (b["description"] or ""):
        params = sync_params_from_text(text)
        db.update_business(bid, description=text, params={**(b["params"] or {}), **params})
        from . import outcome_audit
        outcome_audit.note_rule(bid, b["params"], {**(b["params"] or {}), **params}, descriptions._run_label(run),
                                member=False)
        _description_changed(bid, "robot", previous=b, run_id=(run or {}).get("id"), text=text)
        try:
            descriptions.on_working_changed(bid, by=descriptions._run_label(run), run=run)
        except Exception as e:
            events.emit("error", f"could not record the description's waiting change: {e}", business_id=bid)
        events.state(bid, "description")
    try:
        descriptions.check_summary_file(bid, run)
    except Exception as e:
        events.emit("error", f"could not check market_summary.md: {e}", business_id=bid)
    refresh_agent_files(db.business(bid))



def market_summary(b: dict) -> dict:
    from . import descriptions
    return descriptions.market_summary(b)


def set_market_summary(b: dict, text: str, who: str) -> dict:
    """Store the member's (or their agent's: `who` = caller.label) market summary — raises descriptions.Invalid with every problem."""
    from . import descriptions
    return descriptions.set_market_summary(b, text, who)



class NoRoom(Exception):
    pass


COPY_WALK_S = 5.0


def _copy_refusal(src: dict, subs: tuple) -> str | None:
    from . import data_quota, resources
    guard = resources.guard_on()
    if not guard and not data_quota.applies():
        return None
    folder = pathlib.Path(src["folder"])
    deadline = time.monotonic() + COPY_WALK_S
    need, partial = 0, False
    for sub in subs:
        if (folder / sub).exists():
            n, _, cut = resources.du(folder / sub, deadline)
            need, partial = need + n, partial or cut
    if partial:
        need = max(need, int((resources.sizes()["items"].get(f"b:{src['id']}") or {}).get("bytes") or 0))
    if guard:
        from . import disk_space
        try:
            disk = disk_space.usage(config.WORKDIR)
        except OSError:
            disk = None
        if disk and not resources.leaves_room(disk.free - need, disk):
            if disk.source == disk_space.CONTAINER:
                return (f"Copying the data collected so far needs about {resources.fmt_bytes(need)}"
                        f"{' or more' if partial else ''}, and your workspace's storage has "
                        f"{disk_space.free_words(disk)} — too little would be left for the app. Make it without the "
                        "data (it collects its own), or free space first.")
            return (f"Copying the data collected so far needs about {resources.fmt_bytes(need)}"
                    f"{' or more' if partial else ''}, and this machine has {resources.fmt_bytes(disk.free)} free — "
                    "too little would be left for the app. Make it without the data (it collects its own), or free "
                    "disk space first.")
    return data_quota.copy_refusal(need)


def _undo_clone(nb: dict) -> None:
    """A clone whose copy failed half-way: its folder is removed for real (the trash would keep the bytes of the partial copy) and its rows are deleted — no half-made business is left behind."""
    from . import workflow_schema
    shutil.rmtree(nb["folder"], ignore_errors=True)
    for t in ("tasks", "fits", "trades", "positions", "monitors", "collectors", "data_status", "notifications",
              *workflow_schema.BUSINESS_TABLES):
        db.x(f"DELETE FROM {t} WHERE business_id=?", (nb["id"],))
    from . import vault
    vault.forget_business(nb["id"])
    db.x("DELETE FROM businesses WHERE id=?", (nb["id"],))
    db.journal_record("status", nb["id"], nb.get("status") or "?", "deleted", business_id=nb["id"], why="a copy undone")
    events.state(None, "businesses")


def clone(bid: str, name: str | None = None, *, copy_data: bool = True, variant_label: str = "",
          description: str | None = None, params: dict | None = None, accesses: bool = True) -> dict:
    """A new business on the same market from this one, in the same market family (`family_id`: the source's family root, or the source itself — which then becomes the root)."""
    from . import contract
    src = db.business(bid)
    subs = ("data", "research", "collectors", "monitors", "memory") if copy_data else ("research", "memory")
    full = _copy_refusal(src, subs) if copy_data else None
    if full:
        raise NoRoom(full)
    desc = description or src["description"]
    given = {k: str(v) for k, v in (params or {}).items() if k in schemas.PARAM_KEYS}
    if given:
        desc = replace_params_block(desc, {**(src["params"] or {}), **sync_params_from_text(desc), **given})
    nb = create(src["market_id"], name=name or f"{src['name']} (attempt 2)", door=src["door"],
                description=desc, params={**(src["params"] or {}), **given}, clone_of=bid,
                robot_model=str((src.get("meta") or {}).get("robot_model") or "") or None)
    if not copy_data:
        from . import appstore
        appstore.forget_pack(nb["id"])
    db.x("UPDATE businesses SET family_id=id WHERE id=? AND family_id=''", (bid,))
    root = (db.q1("SELECT family_id FROM businesses WHERE id=?", (bid,)) or {}).get("family_id") or bid
    db.update_business(nb["id"], family_id=root, variant_label=(variant_label or "").strip())
    from . import sizing; sizing.copy_budget(src, nb["id"])
    from . import vault
    keys = vault.copy_scope(bid, nb["id"], accesses=accesses)
    contract.copy_line_item(src, nb["id"])
    s, d = pathlib.Path(src["folder"]), pathlib.Path(nb["folder"])
    from . import ram
    held = ram._sorts_lock.acquire(timeout=5)
    try:
        for sub in subs:
            if (s / sub).exists():
                shutil.copytree(s / sub, d / sub, dirs_exist_ok=True)
    except (OSError, shutil.Error) as e:
        _undo_clone(nb)
        raise NoRoom(f"Copying {src['name']}'s folder failed ({str(e)[:200]}) — nothing was created. Make it without "
                     "the data, or free disk space first.") from e
    finally:
        if held:
            ram._sorts_lock.release()
    from . import applicability
    applicability.forget_copied(db.business(nb["id"]) or nb)
    from . import outcome_audit
    outcome_audit.forget_copied(db.business(nb["id"]) or nb)
    from . import instrument
    instrument.copy_from(src["id"], db.business(nb["id"]) or nb)
    from . import cost_structure
    cost_structure.copy_from(src["id"], db.business(nb["id"]) or nb)
    from . import scheme
    scheme.copy_from(src, db.business(nb["id"]) or nb)
    from . import descriptions
    descriptions.copy_from(src, db.business(nb["id"]) or nb,
                           with_accepted=copy_data and description is None)
    from . import ugs_trust; ugs_trust.copy_from(src, db.business(nb["id"]) or nb)
    from . import risk
    risk.on_cloned(src["id"], nb["id"], copy_data=copy_data)
    from . import bizproc
    bizproc.copy_from(src["id"], db.business(nb["id"]) or nb)
    events.system(nb["id"], f"cloned from {src['name']} ({bid}) — {', '.join(subs[:-1])} and {subs[-1]} copied"
                  + (f"; it may use the Vault entries {src['name']} was ticked on ({', '.join(keys)})" if keys else ""))
    events.state(bid, "market")
    refresh_agent_files(db.business(nb["id"]))
    return db.business(nb["id"])


TRASH_WORDS = {
    "gone": ("“{name}” deleted; the trash had no room for its folder ({why}), so the folder was deleted at once — it "
             "cannot be restored."),
    "kept": ("“{name}” was not deleted: moving its folder to the trash failed ({why}). Nothing was removed — its "
             "robots are stopped; delete it again, or ask support if this repeats."),
}


class NotDeleted(Exception):
    pass


def _why(e: OSError) -> str:
    if isinstance(e, shutil.Error) and e.args and isinstance(e.args[0], list) and e.args[0]:
        first = e.args[0][0]
        return str(first[-1] if isinstance(first, tuple) else first)[:200]
    return (e.strerror or str(e) or type(e).__name__)[:200]


def to_trash(folder: pathlib.Path, dest: pathlib.Path, name: str | None = None) -> tuple[pathlib.Path | None, str]:
    from . import data_quota
    try:
        data_quota.move_out(folder, dest)
        return dest, ""
    except OSError as e:
        room = data_quota.room_failure(e)
        if room is None or not data_quota.measure(force=True)["limit"]:
            raise NotDeleted(TRASH_WORDS["kept"].format(name=name or folder.name, why=room or _why(e))) from e
    shutil.rmtree(folder, ignore_errors=True)
    return None, room


def delete(bid: str) -> pathlib.Path | None:
    from . import workflow_schema
    b = db.business(bid)
    if not b:
        return None
    folder = pathlib.Path(b["folder"])
    dest = None
    gone_for_good = ""
    if folder.exists():
        now = time.time()
        dest = config.TRASH_DIR / f"{folder.name}-{int(now)}"
        dest, gone_for_good = to_trash(folder, dest, b["name"])
        try:
            if dest is not None and dest.is_dir() and not dest.is_symlink():
                (dest / ".hcb-trash.json").write_text(json.dumps({"name": b["name"], "business_id": bid,
                                                                  "market_id": b["market_id"], "deleted_at": now}))
        except OSError:
            pass
    try:
        from . import p34_context
        p34_context.forget_business(b)
    except Exception as e:
        events.emit("error", f"dropping the business's P34 contexts failed: {e}")
    try:
        from . import registration
        registration.forget_business(b)
    except Exception as e:
        events.emit("error", f"ending the registrations of deleted business {bid} failed: {type(e).__name__}: {e}")
    from . import licensing
    try:
        cards = licensing.card_ids_of(b)
    except Exception:
        cards = set()
    try:
        from . import image_make
        image_make.business_gone(bid)
    except Exception as e:
        events.emit("error", f"keeping the picture spend of deleted business {bid} failed: {type(e).__name__}: {e}")
    for t in ("tasks", "fits", "trades", "positions", "monitors", "collectors", "data_status",
              *workflow_schema.BUSINESS_TABLES):
        db.x(f"DELETE FROM {t} WHERE business_id=?", (bid,))
    db.x("UPDATE runs SET closed=1 WHERE business_id=?", (bid,))
    db.x("DELETE FROM businesses WHERE id=?", (bid,))
    try:
        from . import identity
        identity.forget_business(bid)
    except Exception as e:
        events.emit("error", f"the company details still name deleted business {bid}: {type(e).__name__}: {e}")
    try:
        from . import codex_runner
        codex_runner.stop_business(bid, codex_runner.GONE)
    except Exception as e:
        events.emit("error", f"stopping the runs of deleted business {bid} failed: {type(e).__name__}: {e}")
    db.journal_record("status", bid, b["status"], "deleted", business_id=bid, refs={"stage": b["stage"]})
    _reroot_family(b)
    markets.telemetry(b["market_id"], "deleted", bid)
    licensing.changed(cards, "deleted")
    db.notify(None, "info", TRASH_WORDS["gone"].format(name=b["name"], why=gone_for_good) if gone_for_good else
              f"“{b['name']}” deleted; its folder was moved to {config.TRASH_DIR}.")
    events.state(None, "businesses")
    return dest


def _reroot_family(b: dict) -> None:
    """A deleted family root hands the family to its oldest remaining variant, so the sidebar still groups the variants under a business that exists."""
    if (b.get("family_id") or b["id"]) != b["id"]:
        return
    rest = db.q("SELECT id FROM businesses WHERE family_id=? ORDER BY created_at", (b["id"],))
    if rest:
        db.x("UPDATE businesses SET family_id=? WHERE family_id=?", (rest[0]["id"], b["id"]))
