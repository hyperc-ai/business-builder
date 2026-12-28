from __future__ import annotations

import ast
import hashlib
import json
import os
import posixpath
import re
import shlex
import stat
import threading
import time
import warnings
from typing import Any

from . import db

V = 1
SCRIPTS_MAX = 60
FILE_MAX = 2_000_000
DEPTH_MAX = 3
CACHE_S = 10.0
NAMES_MAX = 3
FILES_CACHED = 4000
LABELS_FILE = "research/LABELS.md"
SUFFIXES = (".py", ".sh", ".bash", ".sql", ".js", ".mjs", ".cjs", ".ts", ".r", ".jl", ".rb", ".pl", ".awk",
            ".yaml", ".yml", ".toml", ".cfg", ".ini", ".md")
SKIP_DIRS = ("data", "skills", "menu_runs", "ledger", "memory", "research/reviews")
SKIP_FILES = ("AGENTS.md", "CLAUDE.md", "CONNECT_AGENT.md",
              "business_description.md",
              "research/HANDOFF.md",
              "research/APPLICABILITY.md",
              "research/OUTCOME_AUDIT.md",
              "research/SCHEME.md",
              "research/INSTRUMENT.md",
              "research/COST_STRUCTURE.md",
              "research/RISK.md",
              LABELS_FILE,
              "POSITIONS.md",
              "SCHEDULE.md",
              "FIT_ATTEMPTS.md",
              "HYPERC_ANSWERS.md", "research/hyperc-answers-archive.md",
              "research/SENIOR_REVIEW.md",
              "research/SENIOR_REVIEW_RESPONSE.md",
              "research/SENIOR_FIX.md",
              "research/INVESTIGATION.md", "research/INVESTIGATIONS.md",
              "research/P34_DESCRIPTION.md",
              "decision_line_item.md")
SKIP_KIT_FILES = ("tools/hcb_grouping.py",)
SKIP_PARTS = ("__pycache__", "node_modules", "vendor", "site-packages")
GLOB_SEEN = 5000

WORDS = {
    "methods": "methods {names}",
    "more": "and {n} more",
    "cross_check": "cross-check table {path}",
    "cross_check_none": "none",
}

_TOKEN = re.compile(r"[^\s()\[\]{}<>,;\"'`|]+")

_lock = threading.Lock()
_files: dict[tuple[str, bool], tuple[tuple, str, tuple]] = {}
_recent: dict[str, tuple[float, tuple, dict, dict]] = {}



def _suffix(path: str) -> str:
    return posixpath.splitext(posixpath.basename(path))[1].lower()


def _skipped(rel: str) -> bool:
    """A path (relative, normalised) that is never a labelling script: the app's own files, data, hidden parts."""
    parts = rel.split("/")
    if not parts or rel in SKIP_FILES or rel in SKIP_KIT_FILES \
            or any(rel == d or rel.startswith(d + "/") for d in SKIP_DIRS):
        return True
    return any(p.startswith(".") or p in SKIP_PARTS for p in parts)


def _is_glob(token: str) -> bool:
    return "*" in token or "?" in token


def _tokens(entry: str) -> list[str]:
    out: list[str] = []
    for t in _TOKEN.findall(str(entry or "")):
        if "://" in t or t.lower().startswith(("mailto:", "http:", "https:")):
            break
        head, sep, last = t.split("#", 1)[0].rpartition("/")
        t = head + sep + last.split(":", 1)[0].rstrip(".!?")
        if t and ("/" in t or _suffix(t) in SUFFIXES) and t not in out:
            out.append(t)
    return out


def _rel(folders: tuple[str, ...], token: str) -> str | None:
    if not token or token.startswith("~"):
        return None
    t = token.replace("\\", "/")
    if t.endswith("/"):
        return None
    if t.startswith("/"):
        t = posixpath.normpath(t)
        for f in folders:
            f = f.rstrip("/")
            if t.startswith(f + "/"):
                t = t[len(f) + 1:]
                break
        else:
            return None
    rel = posixpath.normpath(t)
    if rel in (".", "") or rel == ".." or rel.startswith("../") or rel.startswith("/"):
        return None
    return None if _skipped(rel) else rel


def _file(root: str, rel: str, *, skip: bool = True) -> tuple[str, os.stat_result | None] | None:
    real = os.path.realpath(os.path.join(root, rel))
    if not real.startswith(root + os.sep):
        return None
    if skip and _skipped(os.path.relpath(real, root).replace(os.sep, "/")):
        return None
    try:
        st = os.stat(real)
    except OSError:
        return real, None
    return (real, st) if stat.S_ISREG(st.st_mode) else None


def _named(root: str | None, folders: tuple[str, ...], token: str | None, *, exists: bool = False) -> \
        tuple[str, str | None, os.stat_result | None] | None:
    rel = _rel(folders, token) if token else None
    if not rel:
        return None
    suf = _suffix(rel)
    if suf and suf not in SUFFIXES:
        return None
    if root is None:
        return rel, None, None
    hit = _file(root, rel)
    if hit is None:
        return None
    real, st = hit
    if st is None and (exists or not suf):
        return None
    return rel, real, st


def _roots(folder: Any) -> tuple[str, tuple[str, ...]]:
    f = os.path.abspath(str(folder))
    root = os.path.realpath(f)
    return root, tuple(dict.fromkeys((root, f)))


def _glob_re(pattern: str) -> re.Pattern:
    """A glob inside the folder as a regular expression over relative paths: `*` and `?` within one name, `**` a whole part = any number of folders (none too)."""
    out = ""
    parts = pattern.split("/")
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part == "**":
            out += ".*" if last else "(?:[^/]+/)*"
            continue
        out += "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in part)
        out += "" if last else "/"
    return re.compile(out + r"\Z")


def _glob(root: str, folders: tuple[str, ...], token: str) -> tuple[list[tuple[str, str, os.stat_result]], bool]:
    pat = _rel(folders, token)
    if not pat:
        return [], False
    parts = pat.split("/")
    fixed = 0
    while fixed < len(parts) - 1 and not _is_glob(parts[fixed]):
        fixed += 1
    base = "/".join(parts[:fixed])
    rx = _glob_re(pat)
    deep = "**" in parts
    depth_max = len(parts) - fixed - 1
    start = os.path.join(root, base) if base else root
    hits: list[tuple[str, str, os.stat_result]] = []
    seen = 0
    for d, dirs, files in os.walk(start):
        rel_d = os.path.relpath(d, root).replace(os.sep, "/")
        rel_d = "" if rel_d == "." else rel_d
        level = 0 if d == start else rel_d[len(base):].strip("/").count("/") + 1
        dirs.sort()
        dirs[:] = [x for x in dirs if not _skipped(f"{rel_d}/{x}" if rel_d else x)
                   and (deep or level < depth_max)]
        seen += len(dirs) + len(files)
        if seen > GLOB_SEEN:
            return sorted(hits, key=lambda h: h[0]), True
        for name in sorted(files):
            rel = f"{rel_d}/{name}" if rel_d else name
            if rx.match(rel):
                hit = _named(root, folders, rel, exists=True)
                if hit:
                    hits.append(hit)
    return sorted(hits, key=lambda h: h[0]), False


def _entry(root: str | None, folders: tuple[str, ...], entry: str) -> \
        tuple[list[tuple[str, str | None, os.stat_result | None]], bool]:
    toks = _tokens(entry)
    cut_any = False
    if root is not None:
        for t in toks:
            if _is_glob(t):
                hits, cut = _glob(root, folders, t)
                cut_any = cut_any or cut
                if hits:
                    return list(hits), cut_any
                continue
            hit = _named(root, folders, t, exists=True)
            if hit:
                return [hit], cut_any
    for t in toks:
        if "/" not in t:
            continue
        if _is_glob(t):
            rel = _rel(folders, t) if root is None else None
            if rel and _suffix(rel) in (*SUFFIXES, ""):
                return [(rel, None, None)], cut_any
            continue
        if _suffix(t) not in SUFFIXES:
            continue
        hit = _named(root, folders, t)
        if hit:
            return [hit], cut_any
    return [], cut_any


def is_labelling_file(root: Any, rel: Any) -> bool:
    try:
        if root is None or not isinstance(rel, str) or not rel.strip():
            return False
        toks = _tokens(rel.strip())
        if len(toks) != 1 or _is_glob(toks[0]):
            return False
        r, folders = _roots(root)
        return _named(r, folders, toks[0], exists=True) is not None
    except Exception:
        return False


def where_scripts(folder: Any, where: Any) -> list[str] | None:
    """The scripts a method's `where` names (relative paths, in order, once each; a glob: what it matches) — by the files in `folder`, or by their spelling when `folder` is None."""
    out: list[str] = []
    try:
        root, folders = _roots(folder) if folder is not None else (None, ())
        for w in where if isinstance(where, list) else []:
            for rel, _real, _st in (_entry(root, folders, w)[0] if isinstance(w, str) else []):
                if rel not in out:
                    out.append(rel)
    except Exception:
        return None
    return out


def _command(cmd: str) -> list[str]:
    """The tokens of a monitor's command that may be scripts (`monitors/labels.py --since 7d` → monitors/labels.py)."""
    try:
        toks = shlex.split(cmd or "")
    except ValueError:
        toks = (cmd or "").split()
    return [t for t in toks if t and not t.startswith("-")]


def _candidates(rel: str, level: int, module: str, names: tuple[str, ...]) -> list[str]:
    d = posixpath.dirname(rel)
    if level:
        parts = d.split("/") if d else []
        if level - 1 > len(parts):
            return []
        bases = ["/".join(parts[:len(parts) - (level - 1)])]
    else:
        bases = [d, ""] if d else [""]
    mods = module.split(".") if module else []
    out: list[str] = []
    for base in bases:
        if level and base:
            out.append(posixpath.join(base, "__init__.py"))
        for i in range(1, len(mods)):
            out.append(posixpath.join(base, *mods[:i], "__init__.py"))
        stem = posixpath.join(base, *mods) if mods else base
        if mods:
            out += [stem + ".py", posixpath.join(stem, "__init__.py")]
        for n in names:
            sub = posixpath.join(stem, n) if stem else n
            out += [sub + ".py", posixpath.join(sub, "__init__.py")]
    return list(dict.fromkeys(out))


def _imports(data: bytes) -> tuple:
    """A Python script's imports: ((level, module, names), …) — () when it does not parse."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(data)
    except Exception:
        return ()
    out: list[tuple] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(0, a.name, ()) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            out.append((int(node.level or 0), node.module or "", tuple(a.name for a in node.names if a.name != "*")))
        if len(out) >= 500:
            break
    return tuple(out)



def _sig(st: os.stat_result) -> tuple:
    return st.st_mtime_ns, st.st_size, st.st_ino, st.st_dev


def _path_sig(path: str) -> tuple | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return _sig(st) if stat.S_ISREG(st.st_mode) else ("other",)


def _read(path: str, limit: int) -> bytes:
    """A file's bytes (at most `limit` + 1) — the one place a content is read (a test counts the calls)."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as fh:
        return fh.read(limit + 1)


def normalise(data: bytes) -> bytes:
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    blank = False
    for ln in text.split("\n"):
        ln = ln.rstrip()
        if not ln and blank:
            continue
        blank = not ln
        out.append(ln)
    return "\n".join(out).strip("\n").encode()


def _content(real: str, st: os.stat_result, *, norm: bool = False) -> tuple[str, tuple]:
    """(digest, imports) of one file — from `_files` while its signature is unchanged, else read once."""
    sig, key = _sig(st), (real, norm)
    with _lock:
        hit = _files.get(key)
    if hit and hit[0] == sig:
        return hit[1], hit[2]
    if st.st_size > FILE_MAX:
        out: tuple[str, tuple] = (f"large:{st.st_size}", ())
    else:
        data = _read(real, FILE_MAX)
        if len(data) > FILE_MAX:
            out = (f"large:{len(data)}", ())
        else:
            out = (hashlib.sha1(normalise(data) if norm else data).hexdigest()[:16],
                   _imports(data) if real.endswith(".py") and not norm else ())
    with _lock:
        if len(_files) >= FILES_CACHED:
            _files.clear()
        _files[key] = (sig, *out)
    return out



def _report(bid: str) -> tuple[int | None, dict]:
    from . import labels
    rep = labels.latest(bid)
    return (rep["id"], rep.get("doc") or {}) if rep else (None, {})


def _report_id(bid: str) -> int | None:
    r = db.q1("SELECT id FROM label_reports WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,))
    return r["id"] if r else None


def _monitors(bid: str) -> tuple[str, ...]:
    """The business's labels monitors' commands (any status: pausing one is no labelling change)."""
    return tuple(str(r["script"]) for r in db.q("SELECT script FROM monitors WHERE business_id=? AND kind='labels' AND "
                                                 "script IS NOT NULL AND script!='' ORDER BY id", (bid,)))


def _compute(b: dict, doc: dict | None) -> tuple[dict, tuple, dict] | None:
    folder = b.get("folder")
    if not folder or not os.path.isdir(str(folder)):
        return None
    root, folders = _roots(folder)
    rid = None
    if doc is None:
        rid, doc = _report(b["id"])
    methods: dict[str, Any] = {}
    seeds: list[tuple[str, str, os.stat_result | None]] = []
    partial = False
    for m in (doc or {}).get("methods") or []:
        if not isinstance(m, dict) or not isinstance(m.get("id"), str):
            continue
        methods[m["id"]] = m.get("class") if isinstance(m.get("class"), str) else None
        for w in m.get("where") if isinstance(m.get("where"), list) else []:
            hits, cut = _entry(root, folders, w) if isinstance(w, str) else ([], False)
            seeds += hits
            partial = partial or cut
    mons = _monitors(b["id"])
    for cmd in mons:
        for t in _command(cmd):
            hit = _named(root, folders, t, exists=True)
            if hit:
                seeds.append(hit)
    sigs: dict[str, tuple | None] = {}
    labels_md = "missing"
    lm = _file(root, LABELS_FILE, skip=False)
    if lm:
        real, st = lm
        sigs[real] = _sig(st) if st else None
        if st:
            labels_md = _content(real, st, norm=True)[0]
    scripts: dict[str, str] = {}
    queue: list[tuple[str, str, os.stat_result | None, int]] = [(r, p, s, 0) for r, p, s in seeds]
    queued = {r for r, _, _ in seeds}
    while queue:
        rel, real, st, depth = queue.pop(0)
        if rel in scripts:
            continue
        if len(scripts) >= SCRIPTS_MAX:
            partial = True
            break
        sigs[real] = _sig(st) if st else None
        if st is None:
            scripts[rel] = "missing"
            continue
        digest, imps = _content(real, st)
        scripts[rel] = digest
        for level, module, names in imps:
            for cand in _candidates(rel, level, module, names):
                if cand in queued or _skipped(cand) or not os.path.isfile(os.path.join(root, cand)):
                    continue
                hit = _named(root, folders, cand, exists=True)
                if not hit:
                    continue
                if depth + 1 > DEPTH_MAX:
                    partial = True
                    continue
                queued.add(hit[0])
                queue.append((*hit, depth + 1))
    bas = {"v": V, "methods": methods, "labels_md": labels_md, "scripts": scripts, "partial": partial}
    from .labels import cross_check_path
    cc = cross_check_path(doc)
    if cc:
        bas["cross_check"] = cc
    return bas, (str(folder), rid, mons), sigs


def basis(b: dict, doc: dict | None = None) -> dict | None:
    """What the business's outcomes are built from, now (the module's docstring) — `doc`: a labels report's document instead of the newest stored one."""
    try:
        got = _compute(b, doc)
    except Exception:
        return None
    if not got:
        return None
    bas, key, sigs = got
    if doc is None:
        with _lock:
            if len(_recent) > 2000:
                _recent.clear()
            _recent[b["id"]] = (time.monotonic(), key, bas, sigs)
    return bas


def cached(b: dict) -> dict | None:
    try:
        with _lock:
            hit = _recent.get(b["id"])
        if hit and time.monotonic() - hit[0] < CACHE_S \
                and hit[1] == (str(b.get("folder")), _report_id(b["id"]), _monitors(b["id"])) \
                and all(_path_sig(p) == s for p, s in hit[3].items()):
            return hit[2]
    except Exception:
        return None
    return basis(b)


def forget(bid: str | None = None) -> None:
    """Drop the cached basis (of one business) — the file hashes stay (they are keyed by each file's signature)."""
    with _lock:
        if bid is None:
            _recent.clear()
        else:
            _recent.pop(bid, None)


def fp(bas: dict | None) -> str | None:
    if not isinstance(bas, dict):
        return None
    canon = {k: v for k, v in bas.items() if k != "partial"}
    return hashlib.sha1(json.dumps(canon, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _few(names: list[str], sep: str) -> str:
    head = sep.join(names[:NAMES_MAX])
    return head + (" " + WORDS["more"].format(n=len(names) - NAMES_MAX) if len(names) > NAMES_MAX else "")


def changed(old: dict | None, new: dict | None) -> dict:
    """What differs between two bases: {added, removed, reclassed (method ids), labels_md (bool), files (relpaths whose hash differs, appeared or went)}."""
    old, new = old or {}, new or {}
    om = old.get("methods") if isinstance(old.get("methods"), dict) else {}
    nm = new.get("methods") if isinstance(new.get("methods"), dict) else {}
    osc = old.get("scripts") if isinstance(old.get("scripts"), dict) else {}
    nsc = new.get("scripts") if isinstance(new.get("scripts"), dict) else {}
    return {"added": sorted(set(nm) - set(om)), "removed": sorted(set(om) - set(nm)),
            "reclassed": sorted(k for k in set(om) & set(nm) if om[k] != nm[k]),
            "labels_md": old.get("labels_md") != new.get("labels_md"),
            "files": sorted(k for k in set(osc) | set(nsc) if osc.get(k) != nsc.get(k))}


def change_words(old: dict | None, new: dict | None) -> str:
    if not isinstance(old, dict) or not old or not isinstance(new, dict):
        return ""
    c = changed(old, new)
    om = old.get("methods") if isinstance(old.get("methods"), dict) else {}
    nm = new.get("methods") if isinstance(new.get("methods"), dict) else {}
    ms = ([f"+{k}" for k in c["added"]] + [f"−{k}" for k in c["removed"]]
          + [f"{k} {om[k]}→{nm[k]}" for k in c["reclassed"]])
    files = ([LABELS_FILE] if c["labels_md"] else []) + c["files"]
    parts = ([WORDS["methods"].format(names=_few(ms, " "))] if ms else []) + ([_few(files, "; ")] if files else [])
    if old.get("cross_check") != new.get("cross_check"):
        parts.append(WORDS["cross_check"].format(path=new.get("cross_check") or WORDS["cross_check_none"]))
    from .applicability import _clip
    return _clip("; ".join(parts), 300)


def changed_at(b: dict, old: dict | None, new: dict | None) -> float | None:
    try:
        c = changed(old, new)
        root = os.path.realpath(str(b.get("folder") or ""))
        times: list[float] = []
        for rel in ([LABELS_FILE] if c["labels_md"] else []) + c["files"]:
            try:
                times.append(os.stat(os.path.join(root, rel)).st_mtime)
            except OSError:
                pass
        if c["added"] or c["removed"] or c["reclassed"]:
            r = db.q1("SELECT at FROM label_reports WHERE business_id=? ORDER BY id DESC LIMIT 1", (b["id"],))
            if r and r.get("at"):
                times.append(float(r["at"]))
        return min(times) if times else None
    except Exception:
        return None
