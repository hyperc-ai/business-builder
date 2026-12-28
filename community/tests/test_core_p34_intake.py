"""What the tables must be, and what becomes of them before the model reads them (DESIGN.md section 11)."""
import json

import pandas as pd
import pytest

import test_core_p34_support as sup

from hcb_community.p34_local import intake


def read(past, now, sales, **more):
    return intake.read(sup.request(past, now, sales, **more))


def refused(*made, **more) -> list[str]:
    with pytest.raises(intake.Refused) as e:
        read(*made, **more)
    assert all(f["severity"] == "error" and f["detail"].endswith(".") for f in e.value.findings)
    # words that would make the app send the same tables to another address, or stop at the wallet
    assert not any(w in str(e.value) for w in ("unknown model", "/v1/fit", "not available on this server", "insufficient balance"))
    return [f["code"] for f in e.value.findings]


def test_the_folders_hold_what_was_sent(tmp_path):
    past, now, sales = sup.tables()
    past["profit_source"] = "own"
    past.loc[5, "profit"] = None
    past.loc[7, "size"] = None
    got = read(past, now, sales)
    intake.write(got, tmp_path)
    d = tmp_path / "data"

    def table(name):
        return pd.read_parquet(d / f"{name}.parquet")
    x, y = table("X_labeled"), table("y_labeled")
    assert list(x.columns) == ["qty", "lcogs", "price", "size"] == list(table("eval/X_unlabeled").columns) and len(x) == len(y) == 119
    assert (table("x_labeled_dates")["date"].min(), table("x_labeled_dates")["date"].max()) == (1.0, 3.0)
    assert set(table("eval/x_unlabeled_dates")["date"]) == {4.0} and json.loads((d / "metadata/metadata.json").read_text()) == {"t_base": -40.0}
    assert list(table("x_unlabeled_keys")["key"]) == ["k5"] and "profit_source" not in table("metadata/unlabeled_meta")
    meta = table("metadata/labeled_meta")
    assert set(meta["profit_source"]) == {"observed"} and x["size"].isna().sum() == 1
    # one usual size for each key and date: the business's own, or the smallest where it bought none
    assert meta["is_business_chosen_qty"].sum() + table("metadata/unlabeled_meta")["is_business_chosen_qty"].sum() == 120
    assert (got["report"]["historically_chosen_rows"], got["report"]["choices_added"]) == (30, 90)
    assert not got["warnings"]


def test_the_usual_size_is_one_that_was_for_sale_and_whose_outcome_is_known_first():
    def row(qty, profit, there=1, chosen=0):
        return {"key": "a", "menu": 1, "T": -5, "qty": qty, "unit_cost": 1, "unit_price": 2, "profit": profit, "historically_available": there,
                "historically_chosen": chosen}
    more = [{**row(1, 1), "key": "b"}]
    now = pd.DataFrame([{**row(1, None), "menu": 0, "T": 0}])
    sales = sup.tables()[2]

    def usual(*rows):
        h = read(pd.DataFrame([*rows, *more]), now, sales)["history"]
        return h[(h["key"] == "a") & h["chosen"]]["qty"].tolist()
    assert usual(row(1, None), row(2, 5), row(3, 5)) == [2.0]                 # the smallest with an outcome
    assert usual(row(1, 5, there=0), row(2, None), row(3, None)) == [2.0]     # not one nobody offered
    assert usual(row(1, 5), row(3, None, chosen=1)) == [3.0]                  # the business's own word counts


def test_menus_that_are_not_settled_go_as_a_whole():
    past, now, sales = sup.tables()
    past.loc[0, "T"] = -3.0                                                   # one offer of menu 1 may still be sold
    market = {"market_type": {"parameters": {"inventory_holding_weeks_before_writeoff": 8}}}
    got = read(past, now, sales, **market)
    assert (got["report"]["menus_dropped_unsettled"], got["report"]["menus_rows_dropped_unsettled"]) == (1, 40)
    assert got["counts"]["history_rows"] == 80 and "menus_dropped_unsettled" not in read(past, now, sales)["report"]
    past["T"] += 35
    assert refused(past, now, sales, **market) == ["labels.none"]


def change(where, **kv):
    past, now, sales = sup.tables()
    t = {"past": past, "now": now}[where]
    for k, v in kv.items():
        if k in t:
            t[k] = t[k].astype(object)
        t.loc[t.index[0], k] = v
    return past, now, sales


@pytest.mark.parametrize("made, code", [
    (lambda: change("past", menu=0), "menus.menu_zero"),
    (lambda: change("now", menu=5), "menus.menu_zero"),
    (lambda: change("now", profit=3.0), "menus.profit_at_zero"),
    (lambda: change("past", T=4.0), "menus.future"),
    (lambda: change("past", colour="red"), "feature.not_numeric"),
    (lambda: change("past", price=3.0), "feature.name"),
    (lambda: change("past", key="k4", historically_chosen=1), "menus.duplicate"),
    (lambda: change("past", key="k4", historically_chosen=1), "menus.chosen_twice"),
    (lambda: change("past", historically_available=0), "menus.not_available"),
    (lambda: change("past", unit_cost=float("inf")), "menus.cost"),
])
def test_tables_that_cannot_be_used(made, code):
    assert code in refused(*made())


def test_nothing_to_learn_or_nothing_to_choose():
    past, now, sales = sup.tables()
    assert refused(past.assign(profit=None), now, sales) == ["labels.none"]
    assert refused(past.assign(profit=1.0), now, sales) == ["labels.one_sided"]
    assert refused(past, now.assign(qty=0), sales) == ["menus.no_menu"]
    assert refused(past.drop(columns="unit_cost"), now.drop(columns="unit_cost"), sales.drop(columns="T")) == ["menus.unit_cost", "sales.T"]
    few = read(past.head(11), now, sales)["warnings"]
    assert [w["code"] for w in few] == ["labels.few"]


def test_rows_without_the_least_are_left_out_and_counted():
    past, now, sales = sup.tables()
    past.loc[[0, 1], "unit_cost"] = None
    past["key"] = past["key"].astype(object)
    past.loc[2, "key"] = " "
    got = read(past, now, sales)
    assert got["report"]["menus_rows_dropped_incomplete"] == 3 and got["counts"]["history_rows"] == 117


@pytest.mark.parametrize("more, code", [({"confidence_correction": 2}, "confidence_correction"), ({"max_updates": 0}, "max_updates"),
                                        ({"model": "rc012.3"}, "model"), ({"menus": "%%"}, "menus.unreadable"), ({"sales": None}, "sales.missing")])
def test_the_fields_beside_the_tables(more, code):
    with pytest.raises(intake.Refused) as e:
        intake.read({**sup.request(*sup.tables()), **more})
    assert [f["code"] for f in e.value.findings] == [code]


@pytest.mark.parametrize("keys, want", [(["7", "8"], [7, 8]), (["07", "8"], ["07", "8"]), ([7.0, 8.0], [7, 8]), (["a", 8], ["a", "8"]),
                                        ([1.5, 2.0], ["1.5", "2.0"])])
def test_one_type_of_key(keys, want):
    assert intake._names(pd.Series(keys)).tolist() == want
