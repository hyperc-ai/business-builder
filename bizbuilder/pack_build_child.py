from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import shutil
import sys
import zipfile

TABLES = ("menus", "sales", "catalog")
EXTS = (".parquet", ".csv", ".jsonl", ".json")
BATCH = 65_536
PART_ROWS = 250_000
SCAN_CHUNK = 1_000_000
SEEN_MAX = 100_000
MEMBERS_MAX = 2000
DROP_ANY = ("historically_chosen",)
STRUCTURAL = ("key", "menu", "T", "label_source", "label_method", "sale_source", "sale_method")
LINK_NAMES = ("url", "uri", "link", "href", "links", "urls")
ROW_RULES = {"menus": (("label_source", "eq", "ours"), ("label_method", "prefix", "pack:"),
                       ("label_method", "prefix", "ref:")),
             "sales": (("sale_source", "eq", "ours"), ("sale_method", "prefix", "pack:"),
                       ("sale_method", "prefix", "ref:")),
             "catalog": (("catalog_source", "prefix", "pack:"), ("catalog_source", "prefix", "ref:"))}
OWN_SOURCE = {"menus": "label_source", "sales": "sale_source"}
PACK_KEY_RE = r"^pk[0-9]+-"
REF_KEY_RE = r"^rf[0-9]+-"
REF_ROOT = ("data", "packs", "_ref")
REF_INFO = ".pack.json"


def ref_key_re(folder) -> str | None:
    slots = set()
    try:
        files = sorted(pathlib.Path(folder).joinpath(*REF_ROOT).glob(f"*/v*/{REF_INFO}"))
    except OSError:
        files = []
    for f in files:
        try:
            slot = json.loads(f.read_text()).get("slot")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(slot, int) and not isinstance(slot, bool) and slot > 0:
            slots.add(slot)
    return "^rf(" + "|".join(str(x) for x in sorted(slots)) + ")-" if slots else None


def _link_col(name: str) -> bool:
    """A link column by its name: url, uri, link, href (and their plurals), alone or as a part (`deal_link`, `product_url`, `link_to_cart`, `href2`…)."""
    n = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", str(name))
    parts = [p for p in re.split(r"[^a-z0-9]+|(?<=[a-z])(?=[0-9])", n.lower()) if p]
    return any(p in LINK_NAMES for p in parts)


_url_col = _link_col


def _link_value(v: str) -> bool:
    """A web address in a value: `scheme://` anywhere, or a value that starts with `www.`."""
    return "://" in v or v.lstrip()[:4].lower() == "www."


def table_file(folder: pathlib.Path, name: str) -> pathlib.Path | None:
    for ext in EXTS:
        p = folder / "data" / f"{name}{ext}"
        if p.is_file():
            return p
    return None


def _batches(path: pathlib.Path, columns: list[str] | None = None):
    """The table's rows as pyarrow tables of at most BATCH rows (a .json table: one)."""
    import pyarrow as pa
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        pf = pq.ParquetFile(path, pre_buffer=False)
        for rb in pf.iter_batches(batch_size=BATCH, columns=columns):
            yield pa.Table.from_batches([rb])
        return
    if path.suffix == ".csv":
        import pyarrow.csv as pacsv
        reader = pacsv.open_csv(path, read_options=pacsv.ReadOptions(block_size=16 * 1024 * 1024))
        for rb in reader:
            t = pa.Table.from_batches([rb])
            yield t.select(columns) if columns else t
        return
    import pandas as pd
    chunks = pd.read_json(path, lines=True, chunksize=BATCH) if path.suffix == ".jsonl" else [pd.read_json(path)]
    for df in chunks:
        t = pa.Table.from_pandas(df, preserve_index=False)
        yield t.select([c for c in columns if c in t.column_names]) if columns else t


def _schema(path: pathlib.Path):
    import pyarrow as pa
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        return pq.ParquetFile(path).schema_arrow
    for t in _batches(path):
        return t.schema
    return pa.schema([])


def _plain_text(t) -> bool:
    import pyarrow as pa
    return pa.types.is_string(t) or pa.types.is_large_string(t) or \
        (hasattr(pa.types, "is_string_view") and pa.types.is_string_view(t))


def _is_text(t) -> bool:
    """Text however it is stored: string, large_string, string_view, or dictionary-encoded text (what a pandas Categorical of strings reads back as)."""
    import pyarrow as pa
    return _plain_text(t) or (pa.types.is_dictionary(t) and _plain_text(t.value_type))


def _as_text(c):
    """A column as plain strings (a dictionary-encoded one decoded; any other type cast)."""
    import pyarrow as pa
    import pyarrow.compute as pc
    if pa.types.is_string(c.type) or pa.types.is_large_string(c.type):
        return c
    return pc.cast(c, pa.large_string(), safe=False)


def scan_columns(path: pathlib.Path, values: list[str]) -> dict[str, str]:
    from bizbuilder import secretscan
    schema = _schema(path)
    text = [f.name for f in schema if _is_text(f.type) and f.name not in DROP_ANY and not _link_col(f.name)]
    if not text:
        return {}
    seen: dict[str, set] = {c: set() for c in text}
    flagged: dict[str, str] = {}

    def scan(c: str, vals: list[str]) -> None:
        buf, size = [], 0
        for v in vals + [None]:
            if v is not None:
                buf.append(v)
                size += len(v) + 2
            if buf and (v is None or size >= SCAN_CHUNK):
                if c not in STRUCTURAL and any(_link_value(x) for x in buf):
                    flagged[c] = "LINK"
                    return
                joined = "\n\n".join(buf)
                hits = secretscan.find(joined, values=values)
                if hits:
                    flagged[c] = "a secret scan flagged it: " + secretscan.KINDS.get(hits[0]["kind"], hits[0]["kind"])
                    return
                buf, size = [], 0

    for t in _batches(path, text):
        for c in text:
            if c in flagged or c not in t.column_names:
                continue
            new = []
            for v in _as_text(t.column(c)).unique().to_pylist():
                if v is None or v == "" or v in seen[c]:
                    continue
                new.append(v)
                if len(seen[c]) < SEEN_MAX:
                    seen[c].add(v)
            if new:
                scan(c, new)
        if all(c in flagged for c in text):
            break
    return flagged


def _drop_mask(t, table: str, ref_keys: str | None = None):
    """A boolean array: the rows to drop (None: none)."""
    import pyarrow as pa
    import pyarrow.compute as pc
    mask = None
    rules = [*ROW_RULES.get(table, ()), ("key", "regex", PACK_KEY_RE)]
    if ref_keys:
        rules.append(("key", "regex", ref_keys))
    for col, how, val in rules:
        if col not in t.column_names:
            continue
        c = _norm(t.column(col))
        m = pc.equal(c, val) if how == "eq" else pc.starts_with(c, pattern=val) if how == "prefix" else \
            pc.match_substring_regex(c, pattern=val)
        m = pc.fill_null(m, False)
        mask = m if mask is None else pc.or_(mask, m)
    return mask


def _norm(c):
    import pyarrow.compute as pc
    return pc.utf8_lower(pc.utf8_trim_whitespace(_as_text(c)))


def _count(t, col: str, into: dict) -> None:
    if col not in t.column_names:
        return
    import pyarrow.compute as pc
    for row in pc.value_counts(_norm(t.column(col))).to_pylist():
        k = row["values"]
        if k is not None:
            into[str(k)] = into.get(str(k), 0) + int(row["counts"])


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def build_table(name: str, path: pathlib.Path, build: pathlib.Path, values: list[str], part_rows: int,
                ref_keys: str | None = None) -> dict:
    """Write one table's sanitized parts; its manifest entry."""
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    flagged = scan_columns(path, values)
    schema = _schema(path)
    drop = [f.name for f in schema if f.name in DROP_ANY or _link_col(f.name) or f.name in flagged]
    keep = [f.name for f in schema if f.name not in drop]
    removed = {"ours": 0, "pack": 0}
    labels: dict[str, int] = {}
    files: list[str] = []
    rows, part, writer, in_part = 0, 0, None, 0
    out_schema = None
    (build / name).mkdir(parents=True, exist_ok=True)

    def new_part(schema_):
        nonlocal writer, part, in_part
        if writer is not None:
            writer.close()
        rel = f"{name}/part-{part:05d}.parquet"
        part += 1
        in_part = 0
        files.append(rel)
        writer = pq.ParquetWriter(build / rel, schema_, compression="zstd")
        return writer

    try:
        for t in _batches(path):
            mask = _drop_mask(t, name, ref_keys)
            if mask is not None:
                n_before, ours = t.num_rows, 0
                src_col = OWN_SOURCE.get(name)
                if src_col and src_col in t.column_names:
                    ours = int(pc.sum(pc.fill_null(pc.equal(_norm(t.column(src_col)), "ours"), False)).as_py() or 0)
                t = t.filter(pc.invert(mask))
                removed["ours"] += ours
                removed["pack"] += n_before - t.num_rows - ours
            t = t.select([c for c in keep if c in t.column_names])
            if name == "menus":
                _count(t, "label_source", labels)
            if t.num_rows == 0 and writer is not None:
                continue
            if out_schema is None:
                out_schema = t.schema
            done = 0
            while done < t.num_rows or (t.num_rows == 0 and writer is None):
                if writer is None or in_part >= part_rows:
                    new_part(out_schema)
                piece = t.slice(done, max(1, part_rows - in_part)) if t.num_rows else t
                if not piece.schema.equals(writer.schema):
                    try:
                        piece = piece.cast(writer.schema)
                    except Exception:
                        new_part(piece.schema)
                writer.write_table(piece)
                rows += piece.num_rows
                in_part += piece.num_rows
                done += piece.num_rows
                if t.num_rows == 0:
                    break
        if writer is None:
            import pyarrow as pa
            new_part(pa.schema([f for f in schema if f.name in keep]))
    finally:
        if writer is not None:
            writer.close()
    return {"rows": rows, "columns": keep, "files": files, "removed_rows": removed,
            "dropped_columns": [{"column": c, "why": "P34's past choices (the publisher's own)" if c in DROP_ANY else
                                 "a link" if _link_col(c) or flagged.get(c) == "LINK" else flagged[c]}
                                for c in drop], "labels": labels, "types": {f.name: str(f.type) for f in schema
                                                                             if f.name in keep}}


def _dictionary(text: str, tables: dict) -> str:
    out = ["# Data dictionary", ""]
    if text.strip():
        out += [text.strip(), ""]
    out += ["## Columns in this pack", "", "| table | column | type |", "|---|---|---|"]
    for t, e in tables.items():
        for c in e["columns"]:
            out.append(f"| {t} | {c} | {e['types'].get(c, '')} |")
    return "\n".join(out) + "\n"


def main(job: dict) -> dict:
    folder = pathlib.Path(job["folder"])
    out = pathlib.Path(job["out"])
    values = [v for v in job.get("values") or [] if isinstance(v, str)]
    part_rows = int(job.get("part_rows") or PART_ROWS)
    max_bytes = int(job.get("max_bytes") or 0)
    build = out / ".build"
    shutil.rmtree(build, ignore_errors=True)
    build.mkdir(parents=True, exist_ok=True)
    tables: dict[str, dict] = {}
    zero_at = None
    ref_keys = ref_key_re(folder)
    for name in TABLES:
        p = table_file(folder, name)
        if not p:
            continue
        if name == "menus":
            zero_at = dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc).isoformat(timespec="seconds")
        try:
            tables[name] = build_table(name, p, build, values, part_rows, ref_keys)
        except Exception as e:
            shutil.rmtree(build, ignore_errors=True)
            return {"ok": False, "error": f"data/{p.name} could not be read for the data pack ({type(e).__name__})"}
    if not tables:
        shutil.rmtree(build, ignore_errors=True)
        return {"ok": False, "error": "the business has no menus, sales or catalog table to pack"}
    not_features = set(job.get("not_features") or [])
    m = tables.get("menus") or {}
    features = [c for c in m.get("columns", []) if c not in not_features
                and any(k in (m.get("types") or {}).get(c, "") for k in ("int", "float", "double", "decimal", "bool"))]
    docs = job.get("docs") or {}
    texts = {"LABELS.md": docs.get("LABELS.md") or "",
             "DATA_DICTIONARY.md": _dictionary(docs.get("DATA_DICTIONARY.md") or "", tables)}
    for n, text in texts.items():
        if text.strip():
            (build / n).write_text(text)
    members: dict[str, str] = {}
    for n in texts:
        if (build / n).exists():
            members[n] = _sha256(build / n)
    for e in tables.values():
        for rel in e["files"]:
            members[rel] = _sha256(build / rel)
    manifest = {**(job.get("manifest") or {}), "format": 1,
                "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "t": {**((job.get("manifest") or {}).get("t") or {}), "zero_at": zero_at,
                      "note": "T = 0 was the current menu when the tables were built (zero_at); history has T < 0"},
                "tables": {t: {k: e[k] for k in ("rows", "columns", "files", "removed_rows", "dropped_columns")}
                           for t, e in tables.items()},
                "features": features, "label_classes": m.get("labels") or {}, "members": members,
                "removed": job.get("removed") or []}
    (build / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    if len(members) + 1 > MEMBERS_MAX:
        shutil.rmtree(build, ignore_errors=True)
        return {"ok": False, "error": f"the data pack would hold {len(members) + 1:,} files — HyperC takes at most "
                                      f"{MEMBERS_MAX:,} (its tables' row groups changed type too often: rebuild "
                                      "them with one type per column)"}
    zpath, tmp = out / "pack.zip", out / "pack.zip.part"
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
        zf.write(build / "manifest.json", "manifest.json")
        for n in texts:
            if (build / n).exists():
                zf.write(build / n, n)
        for e in tables.values():
            for rel in e["files"]:
                zf.write(build / rel, rel)
    os.replace(tmp, zpath)
    shutil.copyfile(build / "manifest.json", out / "manifest.json")
    for n in texts:
        if (build / n).exists():
            shutil.copyfile(build / n, out / n)
    shutil.rmtree(build, ignore_errors=True)
    size = zpath.stat().st_size
    if max_bytes and size > max_bytes:
        zpath.unlink(missing_ok=True)
        return {"ok": False, "error": f"the data pack is {size / 1048576:,.0f} MB — HyperC takes at most "
                                      f"{max_bytes / 1048576:,.0f} MB", "bytes": size}
    return {"ok": True, "path": str(zpath), "bytes": size, "sha256": _sha256(zpath), "manifest": manifest}


if __name__ == "__main__":
    try:
        res = main(json.loads(sys.stdin.read() or "{}"))
    except Exception as e:
        res = {"ok": False, "error": f"the data pack could not be built ({type(e).__name__})"}
    print(json.dumps(res))
