from __future__ import annotations

import argparse
import contextlib
import csv
import datetime as _dt
import hashlib
import json
import math
import numbers
import os
import pathlib
import re
import signal
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterable, Iterator

KIT_VERSION = 1
DEFAULT_MODEL = "qwen/qwen3-embedding-0.6b"
DEFAULT_DIMENSIONS = 64
MAX_CHARS = 8000
BATCH = 256
BATCH_CHARS = 400_000
FLUSH_VECTORS = 20_000
FLUSH_S = 120.0
READ_BATCH = 50_000
RETRIES = 6
DRIFT_MIN_COS = 0.995
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
SUFFIXES = (".parquet", ".csv", ".tsv", ".jsonl", ".ndjson", ".json", ".txt")
EXIT_BAD, EXIT_UNAVAILABLE, EXIT_TEMPORARY = 2, 4, 75

ANCHORS = (
    "Prices for collectible trading cards rose sharply this week.",
    "The central bank left interest rates unchanged.",
    "The retailer reported weaker holiday sales than expected.",
    "New graphics cards sold out within minutes of launch.",
    "Los precios de la vivienda bajaron en marzo.",
    "Die Nachfrage nach Elektroautos steigt weiter.",
    "this token is going to zero lol",
    "A quiet day with little news.",
)

BUILTIN = {"updown": (
    ("Gold prices climb to a three-month high", "Gold prices sink to a three-month low"),
    ("Demand for used iPhones surges ahead of the holidays", "Demand for used iPhones collapses ahead of the holidays"),
    ("Sneaker resale prices are soaring this week", "Sneaker resale prices are tanking this week"),
    ("Oil rallies as OPEC announces output cuts", "Oil slumps as OPEC announces output increases"),
    ("Shipping costs from China rise sharply", "Shipping costs from China drop sharply"),
    ("Ethereum gas fees skyrocket amid an NFT mint frenzy", "Ethereum gas fees plunge as NFT activity dries up"),
    ("Retailer beats earnings expectations, shares jump", "Retailer misses earnings expectations, shares fall"),
    ("Vintage watch auction smashes its estimates", "Vintage watch auction fails to reach its estimates"),
    ("Concert ticket resale prices explode after the tour announcement",
     "Concert ticket resale prices crater after the tour announcement"),
    ("Housing starts beat forecasts", "Housing starts disappoint forecasts"),
    ("Graphics card prices rise as miners return", "Graphics card prices fall as miners exit"),
    ("Collectors rush to buy the new Funko release", "Collectors ignore the new Funko release"),
    ("Copper hits a record high on supply fears", "Copper hits a multi-year low on demand fears"),
    ("Airline bookings boom for the summer season", "Airline bookings slump for the summer season"),
    ("Steam sale drives record game sales", "Steam sale fails to lift game sales"),
    ("Wheat futures soar after drought warnings", "Wheat futures slide after a bumper harvest forecast"),
    ("Amazon seller sales up 40% on Prime Day", "Amazon seller sales down 40% on Prime Day"),
    ("Prices for PSA 10 cards are rising fast", "Prices for PSA 10 cards are falling fast"),
    ("Las ventas de juguetes se disparan en Navidad", "Las ventas de juguetes se desploman en Navidad"),
    ("Die Preise für Grafikkarten steigen stark", "Die Preise für Grafikkarten fallen stark"),
    ("this coin is mooning rn 🚀🚀", "this coin is dumping hard rn 📉"),
    ("Rental GPU supply tightens and hourly prices go up", "Rental GPU supply loosens and hourly prices go down"),
    ("Consumer confidence jumps unexpectedly", "Consumer confidence drops unexpectedly"),
    ("LEGO set values spike after the retirement news", "LEGO set values sag after the re-release news"),
)}


class KitError(Exception):
    pass


class AppError(Exception):
    """The app refused or could not be reached."""

    def __init__(self, status: int, errors: list, *, temporary: bool = False, unavailable: bool = False):
        super().__init__("; ".join(str(e) for e in errors))
        self.status, self.errors, self.temporary, self.unavailable = status, errors, temporary, unavailable


def _log(msg: str) -> None:
    print(f"[hcb_text {time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")



def _home() -> pathlib.Path:
    h = os.environ.get("HCB_HOME")
    if h:
        return pathlib.Path(h)
    if os.path.exists("/workspace/.business-builder"):
        return pathlib.Path("/workspace/.business-builder")
    return pathlib.Path(os.path.expanduser("~/.hyperc-business"))


def call(cmd: str, body: dict | None = None, *, timeout: float = 600.0) -> dict:
    """POST /api/agent/<cmd> as the robot (HCB_URL, HCB_AGENT_TOKEN or HCB_HOME/agent.token, HCB_BUSINESS, HCB_RUN, HCB_SCRIPT) → the app's JSON; AppError with its words."""
    url = os.environ.get("HCB_URL", "http://127.0.0.1:8800").rstrip("/") + f"/api/agent/{cmd}"
    tok = (os.environ.get("HCB_AGENT_TOKEN") or "").strip()
    if not tok:
        try:
            tok = (_home() / "agent.token").read_text().strip()
        except OSError:
            raise KitError("no agent token (HCB_HOME/agent.token): run it inside the business, as `hcb` runs") from None
    req = urllib.request.Request(url, data=json.dumps(body or {}).encode(), method="POST", headers={
        "Content-Type": "application/json", "X-HCB-Token": tok, "X-HCB-Business": os.environ.get("HCB_BUSINESS", ""),
        "X-HCB-Run": os.environ.get("HCB_RUN", ""), "X-HCB-Script": os.environ.get("HCB_SCRIPT", "")})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            detail = json.loads(raw).get("detail")
        except (ValueError, AttributeError):
            detail = raw
        d = detail if isinstance(detail, dict) else {}
        raise AppError(e.code, d.get("errors") or [detail], temporary=e.code == 503 and bool(d.get("temporary")),
                       unavailable=bool(d.get("unavailable"))) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise AppError(0, [f"the app could not be reached ({type(e).__name__})"], temporary=True) from None


def embed_batch(texts: list[str], *, model: str, dimensions: int, provider: str | None, purpose: str) -> dict:
    """One `text_embed` call (≤ BATCH texts), a temporary refusal retried with growing waits."""
    body = {"texts": texts, "model": model, "dimensions": int(dimensions), "purpose": purpose[:80]}
    if provider:
        body["provider"] = provider
    for attempt in range(RETRIES):
        try:
            return call("text_embed", body)
        except AppError as e:
            if e.temporary and attempt + 1 < RETRIES:
                wait = min(60.0, 3.0 * 2 ** attempt)
                _log(f"the gateway is busy ({e}) — again in {wait:.0f} s")
                time.sleep(wait)
                continue
            raise
    raise AssertionError("unreachable")



def _missing(v: Any) -> bool:
    return v is None or type(v).__name__ in ("NAType", "NaTType") or (isinstance(v, float) and math.isnan(v))


def clean(t: Any) -> str:
    if _missing(t):
        return ""
    if isinstance(t, bytes):
        t = t.decode("utf-8", "replace")
    return str(t).encode("utf-8", "replace").decode("utf-8").strip()[:MAX_CHARS]


def hash64(text: str) -> int:
    """The store's key of a (clean) text."""
    return int.from_bytes(hashlib.blake2b(text.encode("utf-8"), digest_size=8).digest(), "little")


def key_text(v: Any) -> str | None:
    if _missing(v):
        return None
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, numbers.Integral):
        return str(int(v))
    if isinstance(v, numbers.Real):
        f = float(v)
        return str(int(f)) if f.is_integer() else repr(f)
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    s = str(v).strip()
    if re.fullmatch(r"-?\d+\.0+", s):
        s = s.split(".")[0]
    return s or None


def _deps():
    try:
        import numpy as np
        import pandas as pd
        import pyarrow as pa
    except ImportError as e:
        raise KitError(f"this command needs numpy, pandas and pyarrow ({e.name} is missing): "
                       "pip install numpy pandas pyarrow") from None
    return np, pd, pa


def to_epoch(values: Any):
    np, pd, _ = _deps()
    s = values if isinstance(values, pd.Series) else pd.Series(list(values), dtype=object)
    epoch = pd.Timestamp("1970-01-01", tz="UTC")
    if pd.api.types.is_datetime64_any_dtype(s):
        t = pd.to_datetime(s, utc=True)
        return (t - epoch).dt.total_seconds()
    num = pd.to_numeric(s, errors="coerce")
    present = s.map(lambda v: not _missing(v) and str(v).strip() != "")
    if present.any() and num[present].notna().all():
        x = num.astype(float)
        a = x.abs()
        ymd = x.dropna()
        if len(ymd) and ((ymd >= 19000101) & (ymd <= 21001231) & (ymd % 1 == 0)).all():
            t = pd.to_datetime(x.astype("Int64").astype(str), format="%Y%m%d", utc=True, errors="coerce")
            return (t - epoch).dt.total_seconds()
        return pd.Series(np.where(a > 1e17, x / 1e9, np.where(a > 1e14, x / 1e6, np.where(a > 1e11, x / 1e3, x))),
                         index=s.index, dtype=float)
    txt = s.map(lambda v: None if _missing(v) else (v.isoformat() if hasattr(v, "isoformat") else str(v)))
    try:
        t = pd.to_datetime(txt, utc=True, errors="coerce", format="mixed")
    except (TypeError, ValueError):
        t = pd.to_datetime(txt, utc=True, errors="coerce")
    return (t - epoch).dt.total_seconds()


def _path(p: Any) -> pathlib.Path:
    path = pathlib.Path(p)
    if not path.is_file():
        raise KitError(f"{p}: no such file")
    if path.suffix.lower() not in SUFFIXES:
        raise KitError(f"{p}: a table is .parquet, .csv, .tsv, .jsonl or .json (texts alone: .txt, one per line)")
    return path


def columns_of(path: Any) -> list[str]:
    p = _path(path)
    suf = p.suffix.lower()
    if suf == ".txt":
        return ["text"]
    if suf == ".parquet":
        import pyarrow.parquet as pq
        return list(pq.read_schema(p).names)
    if suf in (".csv", ".tsv"):
        with p.open(encoding="utf-8", errors="replace", newline="") as fh:
            return next(csv.reader(fh, delimiter="\t" if suf == ".tsv" else ","), [])
    if suf in (".jsonl", ".ndjson"):
        seen: dict = {}
        with p.open(encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= 200:
                    break
                with contextlib.suppress(ValueError):
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        seen.update(dict.fromkeys(obj))
        return list(seen)
    _, pd, _ = _deps()
    return list(pd.read_json(p).columns)


def _need(path: Any, columns: Iterable[str]) -> list[str]:
    cols = list(dict.fromkeys(c for c in columns if c))
    have = columns_of(path)
    miss = [c for c in cols if c not in have]
    if miss:
        raise KitError(f"{path}: no column {', '.join(repr(c) for c in miss)} (it has: {', '.join(have[:40])}"
                       f"{' …' if len(have) > 40 else ''})")
    return cols


def iter_rows(path: Any, columns: Iterable[str], *, batch: int = READ_BATCH) -> Iterator[dict]:
    """The columns of a table, READ_BATCH rows at a time ({column: [values]}), in the file's order — never the whole file in memory (a .json array excepted)."""
    p = _path(path)
    suf = p.suffix.lower()
    cols = _need(p, columns)
    if suf == ".txt":
        buf: list = []
        with p.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                buf.append(line.rstrip("\r\n"))
                if len(buf) >= batch:
                    yield {"text": buf}
                    buf = []
        if buf:
            yield {"text": buf}
        return
    if suf == ".parquet":
        import pyarrow.parquet as pq
        for rb in pq.ParquetFile(p).iter_batches(columns=cols, batch_size=batch):
            yield {c: rb.column(rb.schema.get_field_index(c)).to_pylist() for c in cols}
        return
    if suf in (".csv", ".tsv"):
        import pyarrow as pa
        import pyarrow.csv as pacsv
        rdr = pacsv.open_csv(p, read_options=pacsv.ReadOptions(block_size=1 << 24),
                             parse_options=pacsv.ParseOptions(delimiter="\t" if suf == ".tsv" else ",",
                                                              newlines_in_values=True),
                             convert_options=pacsv.ConvertOptions(include_columns=cols,
                                                                  column_types={c: pa.string() for c in cols}))
        for rb in rdr:
            yield {c: rb.column(rb.schema.get_field_index(c)).to_pylist() for c in cols}
        return
    if suf in (".jsonl", ".ndjson"):
        out: dict = {c: [] for c in cols}
        n = 0
        with p.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                for c in cols:
                    out[c].append(obj.get(c))
                n += 1
                if n >= batch:
                    yield out
                    out, n = {c: [] for c in cols}, 0
        if n:
            yield out
        return
    _, pd, _ = _deps()
    df = pd.read_json(p)
    for i in range(0, len(df), batch):
        part = df.iloc[i:i + batch]
        yield {c: part[c].tolist() for c in cols}


def read_table(path: Any, columns: Iterable[str]):
    """A few columns of a table as a pandas DataFrame (parquet: those columns only; CSV values as text)."""
    _, pd, _ = _deps()
    cols = _need(path, columns)
    p = _path(path)
    if p.suffix.lower() == ".parquet":
        return pd.read_parquet(p, columns=cols)
    frames = [pd.DataFrame(b) for b in iter_rows(p, cols)]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=cols)


def write_table(df, path: Any) -> None:
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp")
    suf = p.suffix.lower()
    if suf == ".parquet":
        df.to_parquet(tmp, index=False)
    elif suf == ".csv":
        df.to_csv(tmp, index=False)
    else:
        raise KitError(f"{path}: write the features to a .parquet or .csv file")
    os.replace(tmp, p)



def default_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent / "stores"


def _write_json(path: pathlib.Path, obj: Any) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False))
    os.replace(tmp, path)


class Store:
    """text/stores/<name>/: vectors pinned to one model, width and provider (see the module's docstring)."""

    def __init__(self, name: str, root: Any = None):
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise KitError("a store name: letters, digits, '-' and '_' (at most 64 characters), e.g. news")
        self.name = name
        self.dir = (pathlib.Path(root) if root else default_root()) / name
        self._m: dict | None = None
        self._h = None
        self._hv = None

    @property
    def manifest_path(self) -> pathlib.Path:
        return self.dir / "manifest.json"

    def exists(self) -> bool:
        return self.manifest_path.is_file()

    def manifest(self) -> dict:
        if self._m is None:
            if not self.exists():
                raise KitError(f"no store {self.name!r} yet ({self.dir}): `embed --store {self.name}` creates it")
            self._m = json.loads(self.manifest_path.read_text())
        return self._m

    @property
    def model(self) -> str:
        return self.manifest()["model"]

    @property
    def dims(self) -> int:
        return int(self.manifest()["dimensions"])

    @property
    def provider(self) -> str | None:
        return self.manifest().get("provider")

    def axes(self) -> dict:
        p = self.dir / "axes.json"
        return json.loads(p.read_text()) if p.is_file() else {}

    @contextlib.contextmanager
    def locked(self):
        """The store's write lock (one writer at a time; readers never wait: parts and files are replaced whole)."""
        import fcntl
        self.dir.mkdir(parents=True, exist_ok=True)
        fh = open(self.dir / "store.lock", "a+")
        try:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise KitError(f"another run is writing the store {self.name!r} now: wait for it to end") from None
            self._m = self._h = self._hv = None
            yield self
        finally:
            fh.close()

    def create(self, model: str, dims: int, *, purpose: str) -> dict:
        """The store's first call: the anchors — its answer pins the provider (and the gateway's own model id)."""
        if not 32 <= int(dims) <= 4096:
            raise KitError("--dims: a whole number from 32 to 4096")
        got = embed_batch(list(ANCHORS), model=model, dimensions=int(dims), provider=None, purpose=purpose)
        vecs = got.get("vectors") or []
        if len(vecs) != len(ANCHORS) or any(len(v) != int(dims) for v in vecs):
            raise KitError(f"the gateway answered {len(vecs)} vectors of width "
                           f"{len(vecs[0]) if vecs else 0} for {len(ANCHORS)} texts at {dims}: nothing was stored")
        provider = str(got.get("provider") or "") or None
        if provider and "," in provider:
            raise KitError(f"the anchors came from several providers ({provider}): ask HyperC — a store needs one")
        self.dir.mkdir(parents=True, exist_ok=True)
        served = str(got.get("model") or model)
        _write_json(self.dir / "anchors.json", {"model": served, "dimensions": int(dims), "provider": provider,
                                                "at": _now(), "texts": list(ANCHORS),
                                                "vectors": [[round(float(x), 7) for x in v] for v in vecs]})
        m = {"kit_version": KIT_VERSION, "name": self.name, "model": served, "dimensions": int(dims),
             "provider": provider, "dtype": "float16", "created_at": _now(), "updated_at": _now(), "vectors": 0,
             "parts": [], "next_part": 1, "tokens": int(got.get("tokens") or 0),
             "cost": round(float(got.get("cost") or 0.0), 8)}
        _write_json(self.manifest_path, m)
        self._m = m
        return m

    def tidy(self) -> int:
        listed = {p["file"] for p in self.manifest()["parts"]}
        gone = 0
        for f in list(self.dir.glob("part-*.parquet")) + list(self.dir.glob(".part-*.tmp")):
            if f.name not in listed:
                f.unlink()
                gone += 1
        return gone

    def check_answer(self, got: dict, n: int) -> None:
        """An answer is the store's: as many vectors as texts, its width, its model, its provider — else nothing of it is stored."""
        vecs = got.get("vectors") or []
        if len(vecs) != n:
            raise KitError(f"the app answered {len(vecs)} vectors for {n} texts: nothing of it was stored")
        if any(len(v) != self.dims for v in vecs):
            raise KitError(f"the app answered vectors of another width than the store's {self.dims}: none stored")
        if got.get("model") and got["model"] != self.model:
            raise KitError(f"the gateway served {got['model']} for a store pinned to {self.model}: none stored")
        prov = got.get("provider")
        if self.provider and prov and prov != self.provider:
            raise KitError(f"vectors from {prov} for a store pinned to {self.provider} (the gateway's cache keeps "
                           "another host's): none stored — ask HyperC")

    def write_part(self, hashes, vectors, *, tokens: int, cost: float) -> None:
        np, _, pa = _deps()
        import pyarrow.parquet as pq
        m = self.manifest()
        n, d = len(hashes), self.dims
        f16 = np.ascontiguousarray(np.asarray(vectors, dtype=np.float32).astype("<f2"))
        if f16.shape != (n, d):
            raise KitError(f"internal: {f16.shape} vectors for {n} texts of width {d}")
        varr = pa.FixedSizeBinaryArray.from_buffers(pa.binary(2 * d), n, [None, pa.py_buffer(f16.tobytes())])
        table = pa.table({"h": pa.array(np.asarray(hashes, dtype=np.uint64), type=pa.uint64()), "v": varr})
        name = f"part-{int(m['next_part']):06d}.parquet"
        tmp = self.dir / f".{name}.tmp"
        pq.write_table(table, tmp, compression="zstd")
        os.replace(tmp, self.dir / name)
        m["parts"].append({"file": name, "vectors": n, "at": _now()})
        m["next_part"] = int(m["next_part"]) + 1
        m["vectors"] = int(m["vectors"]) + n
        m["tokens"] = int(m["tokens"]) + int(tokens)
        m["cost"] = round(float(m["cost"]) + float(cost), 8)
        m["updated_at"] = _now()
        _write_json(self.manifest_path, m)
        self._h = self._hv = None

    def _parts(self, with_vectors: bool):
        np, _, _ = _deps()
        import pyarrow.parquet as pq
        d = self.dims
        for part in self.manifest()["parts"]:
            t = pq.read_table(self.dir / part["file"], columns=["h", "v"] if with_vectors else ["h"])
            h = np.asarray(t.column("h").to_numpy(), dtype=np.uint64)
            if not with_vectors:
                yield h, None
                continue
            col = t.column("v").combine_chunks()
            raw = np.frombuffer(col.buffers()[1], dtype=np.uint8)
            raw = raw[col.offset * 2 * d:(col.offset + len(col)) * 2 * d]
            yield h, raw.view("<f2").reshape(len(col), d)

    def hashes(self):
        """The store's hashes, sorted (embed's question: which texts are new)."""
        if self._h is None:
            np, _, _ = _deps()
            hs = [h for h, _ in self._parts(False)]
            self._h = np.unique(np.concatenate(hs)) if hs else np.zeros(0, np.uint64)
        return self._h

    def load(self):
        if self._hv is None:
            np, _, _ = _deps()
            hs, vs = [], []
            for h, v in self._parts(True):
                hs.append(h)
                vs.append(v)
            if hs:
                h = np.concatenate(hs)
                v = np.concatenate(vs)
                order = np.argsort(h, kind="stable")
                h, v = h[order], v[order]
                keep = np.ones(len(h), bool)
                keep[1:] = h[1:] != h[:-1]
                self._hv = (h[keep], v[keep])
            else:
                self._hv = (np.zeros(0, np.uint64), np.zeros((0, self.dims), "<f2"))
        return self._hv

    def index_of(self, hashes, *, vectors: bool = True):
        """(position in the sorted store, found) for each hash."""
        np, _, _ = _deps()
        H = self.load()[0] if vectors else self.hashes()
        q = np.asarray(hashes, dtype=np.uint64)
        if not len(H):
            return np.zeros(len(q), np.int64), np.zeros(len(q), bool)
        pos = np.minimum(np.searchsorted(H, q), len(H) - 1)
        return pos, H[pos] == q

    def unit_vectors(self, pos):
        np, _, _ = _deps()
        v = self.load()[1][pos].astype(np.float32)
        n = np.linalg.norm(v, axis=1, keepdims=True)
        n[n == 0] = 1.0
        return v / n

    def vectors(self, hashes, *, unit: bool = True):
        np, _, _ = _deps()
        import pyarrow.parquet as pq
        d = self.dims
        q = np.asarray(hashes, dtype=np.uint64).reshape(-1)
        if not len(q):
            return np.zeros((0, d), np.float32), np.zeros(0, bool)
        want, inv = np.unique(q, return_inverse=True)
        vec = np.zeros((len(want), d), np.float32)
        got = np.zeros(len(want), bool)
        for part in self.manifest()["parts"]:
            if got.all():
                break
            path = self.dir / part["file"]
            h = np.asarray(pq.read_table(path, columns=["h"]).column("h").to_numpy(), dtype=np.uint64)
            k = np.minimum(np.searchsorted(want, h), len(want) - 1)
            rows = np.flatnonzero((want[k] == h) & ~got[k])
            if not len(rows):
                continue
            k, first = np.unique(k[rows], return_index=True)
            rows = rows[first]
            col = pq.read_table(path, columns=["v"]).column("v").combine_chunks()
            raw = np.frombuffer(col.buffers()[1], dtype=np.uint8)
            raw = raw[col.offset * 2 * d:(col.offset + len(col)) * 2 * d]
            vec[k] = raw.view("<f2").reshape(len(col), d)[rows].astype(np.float32)
            got[k] = True
        if unit:
            n = np.linalg.norm(vec, axis=1, keepdims=True)
            n[n == 0] = 1.0
            vec = vec / n
        return vec[inv.reshape(-1)], got[inv.reshape(-1)]



class _Stop:

    def __init__(self):
        self.flag: str | None = None
        self._prev: dict = {}

    def __enter__(self):
        for s in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(ValueError):
                self._prev[s] = signal.signal(s, self._on)
        return self

    def _on(self, signum, frame):
        self.flag = signal.Signals(signum).name

    def __exit__(self, *exc):
        for s, h in self._prev.items():
            with contextlib.suppress(ValueError):
                signal.signal(s, h)


def drift(store: Store, *, purpose: str) -> dict:
    """The anchors embedded again, compared with their first vectors (cosine)."""
    np, _, _ = _deps()
    a = json.loads((store.dir / "anchors.json").read_text())
    got = embed_batch(a["texts"], model=store.model, dimensions=store.dims, provider=store.provider, purpose=purpose)
    store.check_answer(got, len(a["texts"]))
    old = np.asarray(a["vectors"], float)
    new = np.asarray(got["vectors"], float)
    old /= np.linalg.norm(old, axis=1, keepdims=True)
    new /= np.linalg.norm(new, axis=1, keepdims=True)
    cos = (old * new).sum(1)
    ok = bool(cos.min() >= DRIFT_MIN_COS)
    return {"ok": ok, "store": store.name, "min_cos": round(float(cos.min()), 6),
            "mean_cos": round(float(cos.mean()), 6), "threshold": DRIFT_MIN_COS,
            "note": ("the provider answers the store's anchors as when it was created" if ok else
                     "the provider's model changed since the store was created: vectors embedded now would not match "
                     "the stored ones — start a new store (another --store) and embed everything again"),
            "cache_note": ("HyperC's data gateway answers a text it embedded in the last 30 days from its own cache: a "
                           "provider's change shows here at most a month after it")}


def embed_texts(store: Store, source: Callable[[], Iterable[list]], *, model: str | None = None,
                dims: int | None = None, max_texts: int | None = None, max_seconds: float | None = None,
                purpose: str | None = None, drift_check: bool = True, log: Callable[[str], None] = _log) -> dict:
    """Embed the texts `source()` yields (lists of raw texts; called twice — it must give the same texts both times) that the store lacks, in app calls of ≤ BATCH texts, storing parts as they land."""
    np, _, _ = _deps()
    purpose = (purpose or f"text features: {store.name}")[:80]
    t0 = time.monotonic()
    with store.locked(), _Stop() as stop:
        rows = empty = 0
        chunks = []
        for texts in source():
            hs = []
            for t in texts:
                c = clean(t)
                if c:
                    hs.append(hash64(c))
                else:
                    empty += 1
            rows += len(texts)
            if hs:
                chunks.append(np.unique(np.asarray(hs, dtype=np.uint64)))
        uniq = np.unique(np.concatenate(chunks)) if chunks else np.zeros(0, np.uint64)
        created = False
        if not store.exists():
            if not len(uniq):
                return {"ok": True, "store": store.name, "rows": rows, "empty": empty, "texts": 0, "embedded": 0,
                        "remaining": 0, "done": True, "note": "no text to embed: the store was not created"}
            store.create(model or DEFAULT_MODEL, int(dims or DEFAULT_DIMENSIONS), purpose=purpose)
            created = True
            log(f"store {store.name}: created — {store.model} at {store.dims} dimensions, provider {store.provider}")
        else:
            if model and model != store.model:
                raise KitError(f"the store {store.name!r} is pinned to {store.model}: a store never mixes models — "
                               f"embed {model} into another store")
            if dims and int(dims) != store.dims:
                raise KitError(f"the store {store.name!r} is {store.dims} dimensions wide: a store never mixes widths "
                               f"— use another store for {dims}")
            gone = store.tidy()
            if gone:
                log(f"store {store.name}: {gone} unlisted part(s) of a killed run removed (their texts are asked "
                    "again)")
            if drift_check and (store.dir / "anchors.json").is_file():
                d = drift(store, purpose=purpose)
                if not d["ok"]:
                    raise KitError(f"{d['note']} (anchors' least cosine {d['min_cos']} < {DRIFT_MIN_COS}; "
                                   "--no-drift-check adds to it anyway — not advised)")
        _, have = store.index_of(uniq, vectors=False)
        missing = uniq[~have]
        target = len(missing) if max_texts is None else min(len(missing), max(0, int(max_texts)))
        log(f"store {store.name}: {len(uniq):,} distinct texts in {rows:,} rows — {int(have.sum()):,} stored already, "
            f"{len(missing):,} to embed{f' (this run: {target:,})' if target < len(missing) else ''}")
        sent = np.zeros(len(missing), bool)
        buf_h: list = []
        buf_v: list = []
        q_t: list = []
        q_h: list = []
        q_chars = 0
        stats = {"embedded": 0, "tokens": 0, "cost": 0.0, "parts": 0}
        pending = {"tokens": 0, "cost": 0.0}
        last = {"flush": time.monotonic(), "log": time.monotonic()}
        reason: str | None = None

        def send() -> None:
            nonlocal q_chars
            got = embed_batch(list(q_t), model=store.model, dimensions=store.dims, provider=store.provider,
                              purpose=purpose)
            store.check_answer(got, len(q_t))
            buf_h.extend(q_h)
            buf_v.extend(got["vectors"])
            tok, cost = int(got.get("tokens") or 0), float(got.get("cost") or 0.0)
            stats["tokens"] += tok
            stats["cost"] += cost
            pending["tokens"] += tok
            pending["cost"] += cost
            stats["embedded"] += len(q_t)
            q_t.clear()
            q_h.clear()
            q_chars = 0

        def flush(force: bool = False) -> None:
            nonlocal buf_h, buf_v
            if buf_h and (force or len(buf_h) >= FLUSH_VECTORS or time.monotonic() - last["flush"] >= FLUSH_S):
                store.write_part(np.asarray(buf_h, np.uint64), np.asarray(buf_v, np.float32),
                                 tokens=pending["tokens"], cost=pending["cost"])
                stats["parts"] += 1
                buf_h, buf_v = [], []
                pending["tokens"], pending["cost"] = 0, 0.0
                last["flush"] = time.monotonic()
            if time.monotonic() - last["log"] >= 30:
                el = time.monotonic() - t0
                log(f"store {store.name}: {stats['embedded']:,}/{target:,} embedded "
                    f"({stats['embedded'] / max(el, 1e-9):,.0f}/s), {stats['tokens']:,} tokens")
                last["log"] = time.monotonic()

        def stopped() -> str | None:
            if stop.flag:
                return f"stopped by {stop.flag}"
            if max_seconds is not None and time.monotonic() - t0 >= max_seconds:
                return f"--max-seconds {max_seconds:g} reached"
            return None

        try:
            if target and len(missing):
                full = False
                for texts in source():
                    cl = [clean(t) for t in texts]
                    hs = np.asarray([hash64(c) if c else 0 for c in cl], dtype=np.uint64)
                    idx = np.minimum(np.searchsorted(missing, hs), len(missing) - 1)
                    want = np.flatnonzero((missing[idx] == hs) & np.asarray([bool(c) for c in cl]))
                    for j in want:
                        k = idx[j]
                        if sent[k]:
                            continue
                        if stats["embedded"] + len(q_t) >= target:
                            full = True
                            break
                        c = cl[j]
                        if q_t and (len(q_t) >= BATCH or q_chars + len(c) > BATCH_CHARS):
                            send()
                            flush()
                            reason = stopped()
                            if reason:
                                break
                        sent[k] = True
                        q_t.append(c)
                        q_h.append(int(hs[j]))
                        q_chars += len(c)
                    if full or reason:
                        break
                if q_t and not reason:
                    send()
        finally:
            flush(force=True)
        stored = stats["embedded"]
        remaining = int(len(missing) - stored)
        if stop.flag:
            reason = f"stopped by {stop.flag}"
        elif remaining == 0:
            reason = None
        elif not reason:
            reason = stopped() or (f"--max-texts {max_texts} reached" if max_texts is not None else None)
        m = store.manifest()
        return {"ok": True, "store": store.name, "created": created, "model": m["model"], "dimensions": m["dimensions"],
                "provider": m["provider"], "rows": rows, "empty": empty, "texts": int(len(uniq)),
                "already": int(have.sum()), "embedded": stored, "remaining": remaining, "done": remaining == 0,
                "stopped": reason, "tokens": stats["tokens"], "cost": round(stats["cost"], 8),
                "parts_written": stats["parts"], "vectors_in_store": m["vectors"],
                "seconds": round(time.monotonic() - t0, 1),
                **({"next": "run the same command again: it continues with the texts not stored yet"}
                   if remaining else {})}


def _source(path: Any, col: str) -> Callable[[], Iterator[list]]:
    _need(path, [col])

    def gen() -> Iterator[list]:
        for b in iter_rows(path, [col]):
            yield b[col]
    return gen



def read_pairs(path: Any) -> list[tuple[str, str]]:
    out = []
    for i, line in enumerate(pathlib.Path(path).read_text(encoding="utf-8", errors="replace").splitlines()):
        s = line.strip()
        if not s:
            continue
        try:
            v = json.loads(s)
        except ValueError:
            raise KitError(f"{path} line {i + 1}: not JSON — each line {{\"pos\": \"…\", \"neg\": \"…\"}}") from None
        if isinstance(v, dict) and "pos" in v and "neg" in v:
            out.append((v["pos"], v["neg"]))
        elif isinstance(v, list) and len(v) == 2:
            out.append((v[0], v[1]))
        else:
            raise KitError(f"{path} line {i + 1}: each line {{\"pos\": \"…\", \"neg\": \"…\"}}")
    return out


def learn_axis(store: Store, name: str, pairs: list, *, source: str, log: Callable[[str], None] = _log,
               model: str | None = None, dims: int | None = None) -> dict:
    np, _, _ = _deps()
    if not isinstance(name, str) or not NAME_RE.fullmatch(name) or name == "n" or re.fullmatch(r"d\d+", name):
        raise KitError("an axis name: letters, digits, '-' and '_' (not 'n' nor d<number>: those are column names)")
    clean_pairs = [(clean(p), clean(n)) for p, n in pairs]
    clean_pairs = [(p, n) for p, n in clean_pairs if p and n and p != n]
    if len(clean_pairs) < 8:
        raise KitError(f"an axis needs at least 8 pairs (got {len(clean_pairs)}): each a pos and a neg text that "
                       "differ only in the one way the axis measures")
    texts = [t for pr in clean_pairs for t in pr]
    got = embed_texts(store, lambda: [texts], model=model, dims=dims,
                      purpose=f"text features: {store.name} axis {name}", log=log)
    if not got.get("done"):
        raise KitError(f"the pairs' texts were not all embedded ({got.get('stopped')}): run it again")
    pos, found = store.index_of([hash64(t) for t in texts])
    if not found.all():
        raise KitError("some pair texts have no vector: run it again")
    v = store.unit_vectors(pos)
    P, N = v[0::2], v[1::2]
    Dl = P - N
    S = Dl.sum(0)
    n = len(clean_pairs)
    paired = unpaired = 0
    for i in range(n):
        a = (S - Dl[i]) / (n - 1)
        a = a / (np.linalg.norm(a) or 1.0)
        rest = np.r_[0:i, i + 1:n]
        mid = float(((P[rest] @ a) + (N[rest] @ a)).mean() / 2)
        pu, pn = float(P[i] @ a), float(N[i] @ a)
        paired += pu > pn
        unpaired += int(pu > mid) + int(pn < mid)
    axis = S / n
    axis = axis / (np.linalg.norm(axis) or 1.0)
    center = float(((P @ axis) + (N @ axis)).mean() / 2)
    spread = float((P @ axis - N @ axis).mean())
    rec = {"kind": "pairs", "source": source, "pairs": n, "model": store.model, "dimensions": store.dims,
           "provider": store.provider, "at": _now(), "center": round(center, 7), "spread": round(spread, 7),
           "paired": f"{paired}/{n}", "unpaired": f"{unpaired}/{2 * n}",
           "paired_share": round(paired / n, 4), "unpaired_share": round(unpaired / (2 * n), 4),
           "vector": [round(float(x), 7) for x in axis]}
    with store.locked():
        axes = store.axes()
        axes[name] = rec
        _write_json(store.dir / "axes.json", axes)
    verdict = ("separates its own held-out pairs" if paired / n >= 0.9 and unpaired / (2 * n) >= 0.75 else
               "WEAK: it does not separate its own held-out pairs well — write clearer pairs (each differing in the "
               "one way only), or more of them")
    return {"ok": True, "store": store.name, "axis": name, **{k: rec[k] for k in (
        "source", "pairs", "paired", "unpaired", "center", "spread")}, "verdict": verdict,
            "embedded": got.get("embedded"), "cost": got.get("cost")}



def _wname(w: float) -> str:
    w = float(w)
    if w.is_integer():
        return f"{int(w)}d"
    if (w * 24).is_integer():
        return f"{int(w * 24)}h"
    return f"{w:g}d".replace(".", "p")


def build_features(store: Store, *, texts: Any, text_col: str, time_col: str, key_col: str | None, rows: Any,
                   row_time_col: str, row_key_col: str | None, out: Any, carry: Iterable[str] = (),
                   lag_hours: float = 1.0, windows: Iterable[float] = (1, 7, 30), axes: list | None = None,
                   dims_k: int = 8, prefix: str | None = None, fill: str = "nan", allow_missing: bool = False,
                   log: Callable[[str], None] = _log) -> dict:
    np, pd, _ = _deps()
    m = store.manifest()
    windows = sorted({float(w) for w in windows})
    if not windows or any(w <= 0 for w in windows):
        raise KitError("--windows: one or more positive numbers of days, e.g. 1,7,30 (0.25 = 6 hours)")
    if lag_hours < 0:
        raise KitError("--lag-hours: 0 or more")
    if fill not in ("nan", "zero"):
        raise KitError("--fill: nan or zero")
    if key_col and not row_key_col:
        row_key_col = key_col
    if row_key_col and not key_col:
        raise KitError("--row-key needs --key: the texts' column holding the same key")
    all_axes = store.axes()
    names = list(all_axes) if axes is None else list(axes)
    for a in names:
        if a not in all_axes:
            raise KitError(f"no axis {a!r} in the store {store.name!r} (it has: {', '.join(all_axes) or 'none'}): "
                           f"`axis --store {store.name} --name {a} …` learns one")
    k_dims = max(0, min(int(dims_k), store.dims))
    pfx = prefix if prefix is not None else f"tx_{store.name}_"

    hs, ts, ks = [], [], []
    n_rows = bad_time = no_key = empty = 0
    cols = [text_col, time_col] + ([key_col] if key_col else [])
    for b in iter_rows(texts, cols):
        tt = to_epoch(pd.Series(b[time_col], dtype=object)).to_numpy(float)
        kk = [key_text(v) for v in b[key_col]] if key_col else None
        for i, raw in enumerate(b[text_col]):
            n_rows += 1
            c = clean(raw)
            if not c:
                empty += 1
                continue
            if not math.isfinite(tt[i]):
                bad_time += 1
                continue
            if key_col and kk[i] is None:
                no_key += 1
                continue
            hs.append(hash64(c))
            ts.append(tt[i])
            if key_col:
                ks.append(kk[i])
    h = np.asarray(hs, dtype=np.uint64)
    times = np.asarray(ts, dtype=float)
    pos, found = store.index_of(h)
    missing = int((~found).sum())
    if missing and not allow_missing:
        raise KitError(f"{missing:,} of the texts have no vector in the store {store.name!r}: run `embed --store "
                       f"{store.name} --in {texts} --text {text_col}` first (or --allow-missing to leave them out)")
    pos, times = pos[found], times[found]
    keys_t = np.asarray(ks, dtype=object)[found] if key_col else None

    W, centers, labels = [], [], []
    for a in names:
        W.append(np.asarray(all_axes[a]["vector"], np.float32))
        centers.append(float(all_axes[a]["center"]))
        labels.append(a)
    for k in range(k_dims):
        e = np.zeros(store.dims, np.float32)
        e[k] = 1.0
        W.append(e)
        centers.append(0.0)
        labels.append(f"d{k}")
    Wm = np.stack(W, 1) if W else np.zeros((store.dims, 0), np.float32)
    scores = np.zeros((len(pos), Wm.shape[1]))
    for i in range(0, len(pos), 200_000):
        scores[i:i + 200_000] = store.unit_vectors(pos[i:i + 200_000]) @ Wm
    scores -= np.asarray(centers, float)

    carry = [c for c in dict.fromkeys(carry) if c and c not in (row_time_col, row_key_col)]
    rcols = list(dict.fromkeys(carry + [row_time_col] + ([row_key_col] if row_key_col else [])))
    rw = read_table(rows, rcols).drop_duplicates(ignore_index=True)
    cut = to_epoch(rw[row_time_col]).to_numpy(float) - lag_hours * 3600.0
    bad_rows = int((~np.isfinite(cut)).sum())

    if key_col:
        codes, uniques = pd.factorize(pd.Series(keys_t, dtype=object))
        rk = rw[row_key_col].map(key_text)
        rcodes = pd.Index(uniques).get_indexer(pd.Series(rk, dtype=object))
    else:
        codes = np.zeros(len(times), np.int64)
        rcodes = np.zeros(len(rw), np.int64) if len(times) else np.full(len(rw), -1, np.int64)
    order = np.lexsort((times, codes))
    codes_s, times_s = np.asarray(codes)[order], times[order]
    CS = np.vstack([np.zeros((1, scores.shape[1])), np.cumsum(scores[order], axis=0)])
    counts = np.zeros((len(rw), len(windows)))
    means = np.full((len(rw), len(windows), scores.shape[1]), np.nan)
    ok_rows = np.flatnonzero((np.asarray(rcodes) >= 0) & np.isfinite(cut))
    by = ok_rows[np.argsort(np.asarray(rcodes)[ok_rows], kind="stable")]
    rc_sorted = np.asarray(rcodes)[by]
    for g in np.unique(rc_sorted):
        ridx = by[np.searchsorted(rc_sorted, g, "left"):np.searchsorted(rc_sorted, g, "right")]
        s, e = np.searchsorted(codes_s, g, "left"), np.searchsorted(codes_s, g, "right")
        tg = times_s[s:e]
        hi = s + np.searchsorted(tg, cut[ridx], "right")
        for wi, w in enumerate(windows):
            lo = s + np.searchsorted(tg, cut[ridx] - w * 86400.0, "right")
            cnt = hi - lo
            counts[ridx, wi] = cnt
            with np.errstate(invalid="ignore", divide="ignore"):
                mm = (CS[hi] - CS[lo]) / cnt[:, None]
            mm[cnt == 0] = np.nan
            means[ridx, wi, :] = mm
    counts[~np.isfinite(cut)] = np.nan

    outdf = rw[rcols].copy()
    desc: dict = {}
    who = f"of the row's key ({key_col})" if key_col else "(all of them)"
    for wi, w in enumerate(windows):
        wn = _wname(w)
        col = f"{pfx}n_{wn}"
        outdf[col] = counts[:, wi]
        desc[col] = (f"texts {who} published in the {wn} up to {lag_hours:g} h before the row's time "
                     f"({row_time_col}) — store {store.name}")
    for li, lab in enumerate(labels):
        for wi, w in enumerate(windows):
            wn = _wname(w)
            col = f"{pfx}{lab}_{wn}"
            vals = means[:, wi, li]
            if fill == "zero":
                vals = np.nan_to_num(vals, nan=0.0)
            outdf[col] = vals
            if lab.startswith("d") and lab[1:].isdigit() and lab not in all_axes:
                desc[col] = f"mean of dimension {lab[1:]} of those texts' vectors ({pfx}n_{wn} of them)"
            else:
                ax = all_axes[lab]
                desc[col] = (f"mean '{lab}' score of those texts ({pfx}n_{wn} of them): + toward the pairs' pos side, "
                             f"− toward neg, 0 between ({ax['source']}, {ax['pairs']} pairs; a typical pos text "
                             f"≈ +{ax['spread'] / 2:.3f})")
    write_table(outdf, out)
    info = {"kit_version": KIT_VERSION, "at": _now(), "store": store.name, "model": m["model"],
            "dimensions": m["dimensions"], "provider": m["provider"], "texts": str(texts), "rows": str(rows),
            "row_time": row_time_col, "row_key": row_key_col, "key": key_col, "lag_hours": lag_hours,
            "windows_days": windows, "fill": fill, "axes": {a: {k: all_axes[a][k] for k in (
                "source", "pairs", "paired", "unpaired", "center", "spread")} for a in names},
            "columns": desc}
    _write_json(pathlib.Path(f"{out}.json"), info)
    have_text = int((counts[:, -1] > 0).sum()) if len(windows) else 0
    return {"ok": True, "out": str(out), "describes": f"{out}.json", "rows": int(len(outdf)),
            "columns": list(desc), "texts_read": n_rows, "texts_used": int(len(pos)), "texts_missing": missing,
            "texts_empty": empty, "texts_bad_time": bad_time, "texts_without_key": no_key,
            "rows_bad_time": bad_rows, "rows_without_texts_in_longest_window": int(len(outdf) - have_text - bad_rows),
            "note": ("join it on " + ", ".join(rcols) + " into the build of data/menus.* (history and today's menu "
                     "alike), list each column in the Data dictionary of business_description.md (the .json says what "
                     "each is), then `test` before you keep any")}



def _spearman(x, y) -> float | None:
    if len(x) < 3 or x.nunique() < 2 or y.nunique() < 2:
        return None
    r = x.rank().corr(y.rank())
    return None if r != r else round(float(r), 4)


def _auc(x, positive) -> float | None:
    n_pos, n_neg = int(positive.sum()), int((~positive).sum())
    if not n_pos or not n_neg:
        return None
    r = x.rank()
    return round(float((r[positive].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg)), 4)


def separation(table: Any, label: str, time_col: str, *, prefix: str = "tx_", columns: list | None = None,
               holdout: float = 0.3, threshold: float = 0.0, min_rows: int = 30, min_rho: float = 0.05) -> dict:
    """Each feature against the outcome, on the earlier part of the history and on its later part (the last `holdout` share of its distinct times): Spearman's rho and the AUC of outcome > threshold."""
    np, pd, _ = _deps()
    have = columns_of(table)
    feats = list(columns) if columns else [c for c in have if c.startswith(prefix) and c not in (label, time_col)]
    if not feats:
        raise KitError(f"{table}: no column starts with {prefix!r} (--prefix, or --columns a,b)")
    if not 0 < holdout < 1:
        raise KitError("--holdout: a share between 0 and 1, e.g. 0.3")
    df = read_table(table, [label, time_col] + feats)
    y = pd.to_numeric(df[label], errors="coerce")
    tnum = pd.to_numeric(df[time_col], errors="coerce")
    t = tnum if tnum.notna().sum() >= df[time_col].notna().sum() else to_epoch(df[time_col])
    ok = y.notna() & t.notna()
    df, y, t = df[ok], y[ok].astype(float), t[ok].astype(float)
    distinct = np.unique(t.to_numpy())
    if len(distinct) < 4:
        raise KitError("fewer than 4 distinct times with a known outcome: too little history to test on")
    cut_i = min(max(int(math.ceil(len(distinct) * (1 - holdout))), 1), len(distinct) - 1)
    split_at = float(distinct[cut_i])
    train = (t < split_at).to_numpy()
    rows = []
    for c in feats:
        x = pd.to_numeric(df[c], errors="coerce").astype(float)
        r: dict = {"column": c, "coverage": round(float(x.notna().mean()), 4)}
        for part, mask in (("train", train), ("holdout", ~train)):
            mk = mask & x.notna().to_numpy()
            xs, ys = x[mk], y[mk]
            r[f"n_{part}"] = int(mk.sum())
            r[f"rho_{part}"] = _spearman(xs, ys)
            r[f"auc_{part}"] = _auc(xs, (ys > threshold).to_numpy())
        a, b = r["rho_train"], r["rho_holdout"]
        if r["n_train"] < min_rows or r["n_holdout"] < min_rows or a is None or b is None:
            r["verdict"] = "no data"
        elif a * b < 0 and abs(a) >= min_rho and abs(b) >= min_rho:
            r["verdict"] = "flips"
        elif a * b > 0 and abs(a) >= min_rho and abs(b) >= min_rho:
            r["verdict"] = "holds"
        else:
            r["verdict"] = "weak"
        rows.append(r)
    rows.sort(key=lambda r: (-abs(r["rho_holdout"] or 0.0), r["column"]))
    return {"ok": True, "table": str(table), "label": label, "positive": f"{label} > {threshold:g}",
            "rows": int(len(df)), "rows_train": int(train.sum()), "rows_holdout": int((~train).sum()),
            "split_at": split_at, "holds": [r["column"] for r in rows if r["verdict"] == "holds"],
            "flips": [r["column"] for r in rows if r["verdict"] == "flips"], "features": rows,
            "note": ("one column at a time: P34 combines them — keep what holds (a weak one only with a reason: every "
                     "column makes P34 compile the history anew), never one that flips")}



def status(name: str | None = None, root: Any = None) -> dict:
    base = pathlib.Path(root) if root else default_root()
    names = [name] if name else sorted(p.name for p in base.iterdir() if (p / "manifest.json").is_file()) \
        if base.is_dir() else []
    out = []
    for n in names:
        s = Store(n, root)
        m = s.manifest()
        size = sum(f.stat().st_size for f in s.dir.glob("*") if f.is_file())
        out.append({"store": n, "model": m["model"], "dimensions": m["dimensions"], "provider": m["provider"],
                    "vectors": m["vectors"], "parts": len(m["parts"]), "bytes": size, "tokens": m["tokens"],
                    "cost": m["cost"], "created_at": m["created_at"], "updated_at": m["updated_at"],
                    "axes": {a: {"paired": r["paired"], "unpaired": r["unpaired"], "source": r["source"]}
                             for a, r in s.axes().items()}})
    return {"ok": True, "kit_version": KIT_VERSION, "root": str(base), "stores": out}


def _floats(s: str) -> list[float]:
    try:
        return [float(x) for x in s.split(",") if x.strip()]
    except ValueError:
        raise KitError(f"{s!r}: numbers separated by commas, e.g. 1,7,30") from None


def _names(s: str | None) -> list[str] | None:
    return None if s is None else [x.strip() for x in s.split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hcb_text", description="the text kit: texts → numeric columns for P34 "
                                 "(skills/text-features.md)")
    ap.add_argument("--root", help="the stores' folder (default: stores/ beside this file — text/stores)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("embed", help="embed a table's texts into a store (only the ones it lacks)")
    e.add_argument("--store", required=True)
    e.add_argument("--in", dest="src", required=True, help="a table: .parquet .csv .tsv .jsonl .json, or .txt")
    e.add_argument("--text", required=True, help="the column of texts (a .txt file: text)")
    e.add_argument("--model", help=f"a new store's model (default {DEFAULT_MODEL})")
    e.add_argument("--dims", type=int, help=f"a new store's width (default {DEFAULT_DIMENSIONS})")
    e.add_argument("--max-texts", type=int, help="embed at most this many texts this run")
    e.add_argument("--max-seconds", type=float, help="stop after about this long (what was embedded is kept)")
    e.add_argument("--no-drift-check", action="store_true", help="skip the anchors' check (not advised)")
    a = sub.add_parser("axis", help="learn a direction from pairs of texts")
    a.add_argument("--store", required=True)
    a.add_argument("--name", required=True)
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--builtin", choices=sorted(BUILTIN))
    g.add_argument("--pairs", help='JSON lines {"pos": "…", "neg": "…"}')
    a.add_argument("--model")
    a.add_argument("--dims", type=int)
    f = sub.add_parser("features", help="per-row windows of the texts before each row's time")
    f.add_argument("--store", required=True)
    f.add_argument("--texts", required=True)
    f.add_argument("--text", required=True)
    f.add_argument("--time", required=True, help="the texts' publication time")
    f.add_argument("--key", help="the texts' key column (absent: every text counts for every row)")
    f.add_argument("--rows", required=True, help="the rows to compute features for: history and today's menu")
    f.add_argument("--row-time", required=True, help="each row's ABSOLUTE decision time (never data/menus' T)")
    f.add_argument("--row-key", help="the rows' key column (default: --key)")
    f.add_argument("--carry", help="more columns of the rows to keep for the join, e.g. menu,key")
    f.add_argument("--out", required=True, help="a .parquet or .csv file")
    f.add_argument("--lag-hours", type=float, default=1.0)
    f.add_argument("--windows", default="1,7,30", help="days, e.g. 1,7,30 (0.25 = 6 hours)")
    f.add_argument("--axes", help="axes to score (default: all the store has)")
    f.add_argument("--dims-k", type=int, default=8, help="the first K dimensions' means (0: none)")
    f.add_argument("--prefix", help="the columns' prefix (default tx_<store>_)")
    f.add_argument("--fill", choices=["nan", "zero"], default="nan", help="a window without texts: NaN or 0")
    f.add_argument("--allow-missing", action="store_true", help="leave out texts the store lacks")
    t = sub.add_parser("test", help="does each feature separate the outcomes, early and late alike?")
    t.add_argument("--table", required=True)
    t.add_argument("--label", required=True, help="the outcome column (e.g. profit)")
    t.add_argument("--time", required=True, help="the rows' time (T is fine: only its order is used)")
    t.add_argument("--prefix", default="tx_")
    t.add_argument("--columns", help="these columns instead of --prefix")
    t.add_argument("--holdout", type=float, default=0.3)
    t.add_argument("--threshold", type=float, default=0.0, help="a positive outcome is label > this")
    d = sub.add_parser("drift", help="embed the anchors again and compare")
    d.add_argument("--store", required=True)
    s = sub.add_parser("status", help="the stores")
    s.add_argument("--store")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "embed":
            out = embed_texts(Store(args.store, args.root), _source(args.src, args.text), model=args.model,
                              dims=args.dims, max_texts=args.max_texts, max_seconds=args.max_seconds,
                              drift_check=not args.no_drift_check)
        elif args.cmd == "axis":
            pairs = list(BUILTIN[args.builtin]) if args.builtin else read_pairs(args.pairs)
            out = learn_axis(Store(args.store, args.root), args.name, pairs,
                             source=f"builtin:{args.builtin}" if args.builtin else f"pairs:{args.pairs}",
                             model=args.model, dims=args.dims)
        elif args.cmd == "features":
            out = build_features(Store(args.store, args.root), texts=args.texts, text_col=args.text,
                                 time_col=args.time, key_col=args.key, rows=args.rows, row_time_col=args.row_time,
                                 row_key_col=args.row_key, out=args.out, carry=_names(args.carry) or (),
                                 lag_hours=args.lag_hours, windows=_floats(args.windows), axes=_names(args.axes),
                                 dims_k=args.dims_k, prefix=args.prefix, fill=args.fill,
                                 allow_missing=args.allow_missing)
        elif args.cmd == "test":
            out = separation(args.table, args.label, args.time, prefix=args.prefix, columns=_names(args.columns),
                             holdout=args.holdout, threshold=args.threshold)
        elif args.cmd == "drift":
            st = Store(args.store, args.root)
            out = drift(st, purpose=f"text features: {st.name} drift")
        else:
            out = status(args.store, args.root)
    except KitError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return EXIT_BAD
    except AppError as e:
        print(json.dumps({"ok": False, "error": str(e), "status": e.status, "temporary": e.temporary,
                          "unavailable": e.unavailable,
                          "note": ("nothing to fix in the command: what was embedded is kept — run it again later"
                                   if e.temporary or e.unavailable else "the app refused the request")},
                         ensure_ascii=False))
        return EXIT_UNAVAILABLE if e.unavailable else EXIT_TEMPORARY if e.temporary else EXIT_BAD
    print(json.dumps(out, indent=1, ensure_ascii=False, default=str))
    if args.cmd == "embed" and out.get("stopped", "") and str(out["stopped"]).startswith("stopped by"):
        return EXIT_TEMPORARY
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
