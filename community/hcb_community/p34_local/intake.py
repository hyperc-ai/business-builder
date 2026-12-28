"""What the app sends to a P34, read and put into the folders the model reads (kintsugi/__init__.py says what those hold).

Every outcome the app calculated counts, also of the sizes the business did not buy. Nothing is made up here: an outcome that is not in
the tables is not known. Only the child process (child.py) runs this."""
from __future__ import annotations

import base64
import binascii
import io
import json
import math
import pathlib

import numpy as np
import pandas as pd

from .service import MODELS

NEED = ("key", "menu", "T", "qty", "unit_cost", "unit_price")
OURS = frozenset((*NEED, "T_lead", "historically_available", "historically_chosen", "profit", "profit_source"))
TAKEN = ("price", "lcogs")                            # (what the model calls unit_price and unit_cost)
FEW = 12                                              # with fewer known offers the model refuses
SURE = 30                                             # this many outcomes and not one loss: it would call everything good


class Refused(Exception):
    """The request cannot be used. `findings`: [{code, severity, detail}], words that a robot can act on."""

    def __init__(self, *findings: tuple[str, str]):
        super().__init__(" ".join(words for _code, words in findings))
        self.findings = [{"code": code, "severity": "error", "detail": words} for code, words in findings]


def table(doc: dict, name: str) -> pd.DataFrame:
    import pyarrow.parquet as pq
    said = doc.pop(name, None)                        # (each text is given back as soon as it is read)
    if not isinstance(said, str) or not said:
        raise Refused((f"{name}.missing", f"{name} is missing: send the table as a parquet file in base64."))
    try:
        raw = base64.b64decode(said, validate=True)
        del said
        return pq.read_table(io.BytesIO(raw)).to_pandas()
    except (binascii.Error, ValueError, OSError):     # (pyarrow's own errors are ValueErrors and OSErrors)
        raise Refused((f"{name}.unreadable", f"{name} is not a parquet file in base64.")) from None


def options(doc: dict) -> dict:
    """The fields beside the tables, checked: {correction, model, mock, horizon}."""
    c, cap, model = doc.get("confidence_correction"), doc.get("max_updates"), doc.get("model")
    wrong = []
    if c is None:
        c = -0.1
    elif isinstance(c, bool) or not isinstance(c, (int, float)) or not -1 <= c <= 1:
        wrong.append(("confidence_correction", "confidence_correction must be a number from -1 to 1."))
    if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap < 1):
        wrong.append(("max_updates", "max_updates must be a whole number of 1 or more."))
    if model not in (None, "", *MODELS):
        wrong.append(("model", f"The model {str(model)[:80]!r} is not offered on this computer. Use \"default\"."))
    if wrong:
        raise Refused(*wrong)
    market = doc.get("market_type")
    weeks = ((market if isinstance(market, dict) else {}).get("parameters") or {}).get("inventory_holding_weeks_before_writeoff")
    ok = isinstance(weeks, (int, float)) and not isinstance(weeks, bool) and math.isfinite(weeks) and weeks > 0
    return {"correction": float(c), "model": MODELS[1], "mock": doc.get("mock") is True, "horizon": float(weeks) if ok else None}


def _number(raw: pd.Series) -> pd.Series:
    return pd.to_numeric(raw, errors="coerce").astype("float64")


def _flag(df: pd.DataFrame, name: str, absent: bool) -> np.ndarray:
    return (_number(df[name]) > 0).to_numpy() if name in df else np.full(len(df), absent)


def _names(raw: pd.Series) -> pd.Series:
    """Keys or menus in one type: whole numbers when all are, else text. A blank stays one."""
    n = _number(raw)
    there = raw.notna() & (raw.astype(str).str.strip() != "")
    if (n.notna() | ~there).all() and not pd.api.types.is_bool_dtype(raw):
        whole = n[there]
        if ((whole == whole.round()) & (whole.abs() < 2 ** 53)).all() and not _leading_zeros(raw[there]):
            return n.where(there).astype("Int64")
    return raw.astype(str).where(there)


def _leading_zeros(raw: pd.Series) -> bool:           # ("007" is a name, not a number)
    if pd.api.types.is_numeric_dtype(raw):
        return False
    return bool((raw.astype(str) != _number(raw).astype("Int64").astype(str)).any())


def _is_zero(menu: pd.Series) -> np.ndarray:
    return (_number(menu) == 0).to_numpy()


def _features(df: pd.DataFrame) -> pd.DataFrame:
    """Every column that is not one of the table's own, as numbers."""
    out, wrong = {}, []
    for name in df.columns:
        if name in OURS or str(name).startswith("_"):
            continue
        if name in TAKEN:
            wrong.append(("feature.name", f"The column {name} has a name the model uses itself. Give the feature another name."))
            continue
        raw = df[name]
        n = _number(raw)
        lost = raw.notna() & n.isna() & (raw.astype(str).str.strip() != "")
        if lost.any():
            wrong.append(("feature.not_numeric", f"The feature column {name} must hold numbers, but {int(lost.sum())} rows do not, for "
                                                 f"example {str(raw[lost].iloc[0])[:80]!r}. Turn it into numbers or leave the column out."))
        out[str(name)] = n.where(np.isfinite(n))
    if wrong:
        raise Refused(*wrong)
    return pd.DataFrame(out, index=df.index)


def _several(groups: list, picked: np.ndarray) -> int:
    n = pd.Series(picked).groupby([np.asarray(g) for g in groups]).sum()
    return int((n > 1).sum())


def _default_choice(key: pd.Series, date: np.ndarray, qty: np.ndarray, known: np.ndarray, offered: np.ndarray, chosen: np.ndarray):
    """The model must know which size was the usual one. Where the table does not say, it is the smallest that could be bought,
    one with a known outcome first. (the choices with these added, how many were added)"""
    order = pd.DataFrame({"key": pd.factorize(key)[0], "date": date, "rank": 2 * ~offered + 1 * ~known, "qty": qty, "at": np.arange(len(qty))})
    order["has"] = pd.Series(chosen).groupby([order["key"], order["date"]]).transform("any").to_numpy()
    add = order[~order["has"]].sort_values(["rank", "qty", "at"]).drop_duplicates(["key", "date"])["at"].to_numpy()
    out = chosen.copy()
    out[add] = True
    return out, len(add)


def read(doc: dict) -> dict:
    """{options, counts, report, warnings, history, menu, features}. `history` and `menu` are tables of our own columns (key, date, qty,
    cost, price, profit, chosen, source), `features` the rest of theirs by the same index. Raises Refused."""
    said = options(doc)
    menus, sales = table(doc, "menus"), table(doc, "sales")
    missing = [(f"menus.{c}", f"menus has no column {c}.") for c in NEED if c not in menus]
    missing += [(f"sales.{c}", f"sales has no column {c}.") for c in ("key", "T", "qty") if c not in sales]
    if missing:
        raise Refused(*missing)
    if not len(menus):
        raise Refused(("menus.empty", "menus has no rows."))
    report: dict = {"menus_rows": len(menus)}
    sales_n = {"sales_rows": len(sales), "sales_keys": int(sales["key"].nunique())}
    del sales                                         # (its rows count for nothing here, and the member is told so)

    d = pd.DataFrame({"key": _names(menus["key"]), "menu": _names(menus["menu"]), "T": _number(menus["T"]), "qty": _number(menus["qty"]),
                      "cost": _number(menus["unit_cost"]), "price": _number(menus["unit_price"])})
    wild = [n for n in ("qty", "cost", "price") if np.isinf(d[n]).any()]
    if wild:
        raise Refused(*((f"menus.{n}", f"menus holds an endless number in {n}.") for n in wild))
    d["profit"] = _number(menus["profit"]) if "profit" in menus else np.nan
    d["source"] = menus["profit_source"].astype(object).where(menus["profit_source"].notna(), None) if "profit_source" in menus else None
    d["chosen"], d["offered"] = _flag(menus, "historically_chosen", False), _flag(menus, "historically_available", True)
    whole = d["key"].notna() & d["menu"].notna() & np.isfinite(d["T"]) & d["qty"].notna() & (d["qty"] > 0) & d["cost"].notna()
    report["menus_rows_dropped_incomplete"] = int((~whole).sum())
    now, zero = (d["T"] == 0).to_numpy(), _is_zero(menus["menu"])
    if (whole & now).sum() == 0:
        raise Refused(("menus.no_menu", "There is no offer to choose from: the rows of today's menu have T = 0 and menu = 0, a key, a qty "
                                        "above 0 and a unit_cost."))
    wrong = []
    if (whole & now & ~zero).any() or (whole & ~now & zero).any():
        wrong.append(("menus.menu_zero", "menu = 0 and T = 0 belong together: they mark today's menu, and only its rows."))
    if (whole & now & np.isfinite(d["profit"])).any():
        wrong.append(("menus.profit_at_zero", "Rows of today's menu carry a profit. Their outcome is not known yet: leave it blank."))
    if (d["chosen"] & ~d["offered"] & whole).any():
        wrong.append(("menus.not_available", "Rows have historically_chosen = 1 and historically_available = 0. Nobody can take an offer that "
                                             "was not there."))
    if wrong:
        raise Refused(*wrong)

    drop = np.zeros(len(d), dtype=bool)
    if said["horizon"] is not None:                   # what may still be sold is no outcome yet: the menu goes as a whole
        open_ = whole & ~now & (d["T"] + said["horizon"] > 0)
        ids = d["menu"][open_].dropna().unique()
        drop = (whole & ~now & (open_ | d["menu"].isin(ids))).to_numpy()
        report.update(menus_dropped_unsettled=len(ids), menus_rows_dropped_unsettled=int(drop.sum()), sales_rows_not_counted_unsettled=0)
    keep = whole.to_numpy() & ~drop
    if (keep & (d["T"] > 0).to_numpy()).any():
        raise Refused(("menus.future", "Rows have a T above 0. T counts the weeks from today: history is below 0, today's menu is 0."))
    past, menu = d[keep & ~now], d[keep & now]
    known = np.isfinite(past["profit"]).to_numpy()
    if not known.any():
        raise Refused(("labels.none", "No row of the history has a profit" + (" once the menus that are not settled yet are left out"
                                                                            if drop.any() else "") + ". The model learns from known outcomes."))
    same = [past["menu"].astype(str), past["key"].astype(str), past["T"]]
    if past[past["offered"]].groupby(["menu", "key", "T", "qty"], dropna=False).size().gt(1).any():
        wrong.append(("menus.duplicate", "The history has the same offer twice: one row for each menu, key, T and qty."))
    if menu.groupby(["key", "qty"]).size().gt(1).any():
        wrong.append(("menus.duplicate", "Today's menu has the same offer twice: one row for each key and qty."))
    twice = max(_several(same[:2], past["chosen"].to_numpy()), _several(same[1:], past["chosen"].to_numpy()))
    if twice:
        wrong.append(("menus.chosen_twice", f"{twice} groups have more than one row with historically_chosen = 1. A business takes at most one "
                                            "size of a key from a menu, and at one T."))
    features = _features(menus[keep])
    if wrong:
        raise Refused(*wrong)

    profits, warnings = past["profit"].to_numpy()[known], []
    report.update(historically_chosen_rows=int(past["chosen"].sum()), feature_columns=len(features.columns), labelled_rows=int(known.sum()))
    if known.sum() >= SURE and not (profits < 0).any():
        raise Refused(("labels.one_sided", f"None of the {int(known.sum())} known outcomes is a loss. A model that never saw a loss calls every "
                                           "offer good. Add the outcomes of offers that lost money, unsold ones too."))
    offers = int(past[known].groupby(["key", "T"]).ngroups)
    if offers < FEW:
        warnings.append({"code": "labels.few", "severity": "warning", "detail": f"Only {offers} past offers have a known outcome. The model "
                                                                                f"needs {FEW} or more, or the fit fails."})
    if not past["chosen"].any():
        warnings.append({"code": "choices.none", "severity": "warning", "detail": "No row says which size the business bought "
                         "(historically_chosen). The smallest size counts as the usual one."})
    first = float(past["T"].min())
    past = past.assign(date=past["T"] - first + 1)
    past["chosen"], report["choices_added"] = _default_choice(past["key"], past["date"].to_numpy(), past["qty"].to_numpy(), known,
                                                              past["offered"].to_numpy(), past["chosen"].to_numpy())
    menu = menu.assign(date=float(past["date"].max()) + 1)
    counts = {"menus_rows": len(d), "menus_keys": int(d["key"].nunique()), "t0_rows": len(menu), "history_rows": len(past),
              "menus": int(past["menu"].nunique()), "labeled_rows": int(known.sum()), "unlabeled_rows": int((~known).sum()), **sales_n}
    return {"options": said, "counts": counts, "report": report, "warnings": warnings, "history": past, "menu": menu, "features": features,
            "t_base": first}


def write(got: dict, folder: pathlib.Path) -> None:
    """`folder`/data and `folder`/data/eval, as the model reads them."""
    data, there = folder / "data", folder / "data" / "eval"
    (data / "metadata").mkdir(parents=True)
    there.mkdir()
    past, features = got["history"], got["features"]
    known = np.isfinite(past["profit"]).to_numpy()
    for name, rows in (("labeled", past[known]), ("unlabeled", past[~known])):
        if not len(rows):
            continue
        _rows(rows, features, data, name)
        meta = {"is_business_chosen_qty": rows["chosen"].to_numpy().astype("int8")}
        if name == "labeled":
            pd.DataFrame({"profit": rows["profit"].to_numpy()}).to_parquet(data / "y_labeled.parquet", index=False)
            if rows["source"].notna().any():
                meta["profit_source"] = ["observed" if s == "own" else None if s is None else str(s) for s in rows["source"]]
        pd.DataFrame(meta).to_parquet(data / "metadata" / f"{name}_meta.parquet", index=False)
    (data / "metadata" / "metadata.json").write_text(json.dumps({"t_base": got["t_base"]}), encoding="utf-8")
    _rows(got["menu"], features, there, "unlabeled")


def _rows(rows: pd.DataFrame, features: pd.DataFrame, folder: pathlib.Path, name: str) -> None:
    x = pd.concat([rows[["qty", "cost", "price"]].rename(columns={"cost": "lcogs"}), features.loc[rows.index]], axis=1)
    x.to_parquet(folder / f"X_{name}.parquet", index=False)
    key = rows["key"]
    pd.DataFrame({"key": key.astype("int64") if pd.api.types.is_integer_dtype(key) else key.astype(str)}).to_parquet(
        folder / f"x_{name}_keys.parquet", index=False)
    pd.DataFrame({"date": rows["date"].to_numpy()}).to_parquet(folder / f"x_{name}_dates.parquet", index=False)
