"""Bounded evidence for one historical line item, before its investigation robot starts."""
from __future__ import annotations

import datetime as dt
import math
import os
import pathlib
import re
import time
from typing import Any

from fastapi import HTTPException

from . import analyst, db, history_menus, p34, secretscan

FEATURES_MAX = 20
OPTIONS_MAX = 40
SAMPLES_MAX = 5
ATTRIBUTES_MAX = 10
VECTOR_PREVIEW = 16
TEXT_MAX = 800
ATTRIBUTE = re.compile(r"(^|_)(side|direction|instrument|sku|asin|item|product|title|name|family|category|"
                       r"source|url|href|link|description|embedding|vector)(_|$)", re.I)
UNSETTLED_WARNING = "This menu is unsettled: P34 leaves it out {until}; its outcomes are {as_sent}."


def _value(value: Any, depth: int = 0) -> Any:
    """A JSON-safe, small cell; missing values stay missing (never zero)."""
    if value is None:
        return None
    if hasattr(value, "as_py"):
        value = value.as_py()
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            value = value.item()
        except (ValueError, TypeError):
            pass
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value if not isinstance(value, float) or math.isfinite(value) else None
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, (list, tuple)) or hasattr(value, "tolist"):
        vals = value.tolist() if hasattr(value, "tolist") else value
        if depth >= 2:
            return {"dimensions": len(vals), "truncated": True}
        return {"preview": [_value(v, depth + 1) for v in vals[:VECTOR_PREVIEW]], "dimensions": len(vals),
                "truncated": len(vals) > VECTOR_PREVIEW}
    try:
        import pandas as pd
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return str(value)[:TEXT_MAX]


def _mask(value: Any, values: list[str]) -> Any:
    if isinstance(value, str):
        return analyst._mask(value, values)
    if isinstance(value, dict):
        return {str(k): _mask(v, values) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask(v, values) for v in value]
    return value


def _files(b: dict) -> list[dict]:
    """Small, stat-only source listing; never follows a link or reads a code/raw file."""
    out = []
    for rel in ("scripts", "collectors", "research", "skills/market"):
        try:
            fd = analyst._open_dir(analyst._root(b), rel.split("/"))
        except OSError:
            continue
        try:
            with os.scandir(fd) as it:
                for seen, entry in enumerate(it):
                    if seen >= 128:
                        break
                    if len(out) >= 48:
                        return out
                    if not entry.name.startswith(".") and entry.is_file(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        out.append({"path": f"{rel}/{entry.name}", "bytes": st.st_size,
                                    "modified_at": st.st_mtime})
        finally:
            os.close(fd)
    return out


def _snapshot(b: dict, path: pathlib.Path, menu: str, key: str, columns: list[str]) -> dict:
    """Open the history through the Analyst's no-symlink dir_fd walk, hold that fd while reading."""
    rel = path.relative_to(pathlib.Path(analyst._root(b)))
    fd = analyst._open_file(analyst._root(b), list(rel.parts[:-1]), rel.name)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(source.fileno())
        result = history_menus.menu_rows(path, menu, key=key, most=SAMPLES_MAX + 1,
                                         columns=columns, source=source)
        after = os.fstat(source.fileno())
    result["modified_at"] = before.st_mtime
    result["changed_during_read"] = (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size)
    return result


def _unsettled_warning(deal: dict) -> str:
    try:
        mk = deal.get("mark") if isinstance(deal.get("mark"), dict) else {}
        if not mk.get("unsettled") or mk.get("counted"):
            return ""
        from . import unsettled
        until = mk.get("until") or unsettled.WORDS["until_one"]
        as_sent = deal.get("as_sent") if isinstance(deal.get("as_sent"), str) and deal.get("as_sent") \
            else unsettled.WORDS["as_sent"]
        return UNSETTLED_WARNING.format(until=until, as_sent=as_sent)
    except Exception:
        return ""


def build(b: dict, menu: str, key: str, T: Any = None) -> dict:
    """Return evidence and inspection routes."""
    menu, key = str(menu), str(key)
    if analyst._links(b):
        raise HTTPException(409, "A P34 data table is a symbolic link; the investigation cannot safely read it.")
    paths = analyst._paths(b)
    signatures = {name: p34.file_sig(path) for name, path in paths.items() if path is not None}
    deal = history_menus.deal(b, menu, key, T=T)
    horizon = bool((deal.get("unsettled") or {}).get("horizon"))
    warnings = [
        "This is one historical menu/key, not today's offer. A current menu may reuse the key for another deal.",
        "Sales rows are matched by key across the tape, not assigned to this menu; verify item identity and time.",
        "The business description, dictionary and source code are current; they may postdate this historical menu.",
        "Missing profit is unknown, never zero. Labelled outcomes may be calculated or speculated, not executions.",
        "Feature values are evidence samples; their definitions alone do not establish why this row has that value.",
    ]
    out: dict[str, Any] = {
        "as_of": time.time(), "business_id": b["id"], "market_id": b["market_id"],
        "business_name": b.get("name"), "menu": menu, "key": key,
        "description": str(b.get("description") or "")[:12_000],
        "description_truncated": len(str(b.get("description") or "")) > 12_000,
        "parameters": {str(k): _value(v) for k, v in list((b.get("params") or {}).items())[:40]},
        "deal": {k: deal.get(k) for k in ("title", "url", "unit", "note")},
        "options": [o if horizon else {k: v for k, v in o.items() if k != "as_sent"}
                    for o in deal["options"][:OPTIONS_MAX]], "option_rows_available": len(deal["options"]),
        "options_truncated": len(deal["options"]) > OPTIONS_MAX or bool(deal.get("note")),
        "sales": deal["sales"][:OPTIONS_MAX], "sale_rows_available": len(deal["sales"]),
        "sales_truncated": len(deal["sales"]) > OPTIONS_MAX or len(deal["sales"]) >= history_menus.DEAL_ROWS_MAX,
        "features": [], "attributes": [], "feature_limit": FEATURES_MAX, "warnings": warnings,
        "request": deal.get("rid"),
    }
    if horizon:
        out["mark"] = deal.get("mark") if isinstance(deal.get("mark"), dict) else None
        out["as_sent"] = deal.get("as_sent") if isinstance(deal.get("as_sent"), str) else None
    if deal.get("rid") is None and isinstance(deal.get("source_label"), str) and deal["source_label"]:
        warnings.insert(0, deal["source_label"] + ".")
    late = _unsettled_warning(deal)
    if late:
        warnings.insert(0, late)
    line = deal.get("line") if isinstance(deal.get("line"), dict) else None
    if line is not None:
        sales = deal.get("line_sales") if isinstance(deal.get("line_sales"), dict) else {}
        out["line"] = {"rule_id": (deal.get("lines") or {}).get("rule_id"), "line": line.get("line"),
                       "items_n": line.get("items_n"), "title": line.get("title"),
                       "items": (line.get("items") or [])[:OPTIONS_MAX],
                       "items_truncated": len(line.get("items") or []) > OPTIONS_MAX or bool(line.get("more")),
                       "counted_sales": (sales.get("rows") or [])[:OPTIONS_MAX],
                       "counted_sales_total": sales.get("total"), "note": line.get("note"),
                       "source": deal.get("line_source")}
        warnings.insert(0, f"This key is a LINE of {line.get('items_n') or 'unknown'} venue items grouped by rule "
                           f"{(deal.get('lines') or {}).get('rule_id') or '?'} (data/line_items.manifest.json): its "
                           "options buy its cheapest items first and its outcome comes from the line's own sales "
                           "tape. Investigate an item through `line.items` and `line.counted_sales`, never by "
                           "treating the key as one item.")
    try:
        schema = analyst._schemas(b) or {}
        meanings = analyst.meanings(b)
        meaning_sources = analyst.meaning_sources(b, meanings)
        out["meaning_sources"] = [{k: s[k] for k in ("id", "path", "found", "view_api")} for s in meaning_sources]
        sources = {s["id"]: s["path"] for s in meaning_sources}
        history = schema.get("menus") or {}
        features = analyst._features(schema)
        definitions = {name: analyst.meaning(meanings, name) for name in features}
        features.sort(key=lambda name: definitions[name]["kind"] != "defined")
        selected = features[:FEATURES_MAX]
        attributes = [name for name in history.get("columns", [])
                      if name not in features and name not in p34.NOT_FEATURES and ATTRIBUTE.search(name)][:ATTRIBUTES_MAX]
        out["feature_count"] = len(features)
        out["features_omitted"] = max(0, len(features) - len(selected))
        out["tables"] = [{"table": name, "path": f"data/{t['path'].name}", "rows": t.get("rows"),
                          "modified_at": t["path"].stat().st_mtime, "bytes": t.get("bytes"),
                          "columns": t.get("columns", [])[:100],
                          "columns_omitted": max(0, len(t.get("columns", [])) - 100)} for name, t in schema.items()]
        path = paths.get("menus")
        sample = None
        if path is not None and path.suffix in (".parquet", ".csv"):
            sample = _snapshot(b, path, menu, key, ["key", "qty", *selected, *attributes])
        frame = sample["frame"] if sample is not None else None
        out["feature_sample_rows"] = min(len(frame), SAMPLES_MAX) if frame is not None else 0
        out["feature_samples_truncated"] = len(frame) > SAMPLES_MAX if frame is not None else False
        if sample is not None:
            out["feature_values_modified_at"] = sample["modified_at"]
            if sample["changed_during_read"]:
                warnings.append("The history file changed while feature values were read; verify the snapshot before drawing conclusions.")
        if frame is None or not len(frame):
            warnings.append("Exact historical feature values could not be read; do not substitute values from today's menu.")
        rows = frame.iloc[:SAMPLES_MAX].to_dict("records") if frame is not None else []
        for name in selected:
            definition = definitions[name]
            out["features"].append({"name": name, "meaning": _value(definition["text"]),
                                    "meaning_kind": definition["kind"],
                                    "meaning_source": sources.get(definition["source"]),
                                    "samples": [{"qty": _value(r.get("qty")), "value": _value(r.get(name))} for r in rows],
                                    "value_source": f"data/{path.name}" if path else None,
                                    "value_reason": "Trace the collector or feature-building code and raw source; not established by this dossier."})
        for name in attributes:
            out["attributes"].append({"name": name, "samples": [_value(r.get(name)) for r in rows],
                                      "meaning": _value(analyst.meaning(meanings, name)["text"])})
    except (OSError, ValueError, TypeError, KeyError) as exc:
        warnings.append(f"Some feature/schema context was unavailable ({type(exc).__name__}); explain the gap and inspect the named sources.")
    out["files"] = _files(b)
    out["collectors"] = [{**c, "name": str(c["name"])[:200], "command": str(c["command"])[:2000]}
                         for c in db.q("SELECT name, command, status, last_at, last_exit FROM collectors "
                                       "WHERE business_id=? LIMIT 20", (b["id"],))]
    out["inspect"] = {
        "manuals": ["AGENTS.md", "business_description.md", "skills/p34-contract.md", "skills/data-build.md",
                    "skills/market/README.md", "research/features.md", "research/LABELS.md"],
        "item_api": f"api/businesses/{b['id']}/analyst/item?key=<URL-encoded key>",
        "line_api": f"api/businesses/{b['id']}/lines/one?table=menus&key=<URL-encoded key>&items=all",
        "dictionary_api": f"api/businesses/{b['id']}/analyst/dictionary.md",
        "raw_api": f"api/businesses/{b['id']}/analyst/raw",
        "directions": "Check comparable buy/bid and sell/ask instruments separately in the current order book and historical records. Do not infer direction from the P34 key or unit_cost/unit_price alone.",
        "limits": "At most 20 features in the final report, including embedding dimensions if described individually. A vector preview is truncated and does not decode its semantic meaning.",
    }
    if any(p34.file_sig(paths[name]) != sig for name, sig in signatures.items()):
        warnings.append("A data file changed while the dossier was assembled; verify timestamps and distinguish the snapshots.")
    out["data_signatures"] = {name: list(sig) if sig else None for name, sig in signatures.items()}
    return _mask(out, secretscan.own_values())
