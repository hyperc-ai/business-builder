"""The mended grouping tool: it works on a table without rows, and is the app's own in everything else (kits.py)."""
import importlib.util
import json
import pathlib
import re
import types

import pandas as pd
import pytest

from hcb_community import isolation, kits, seams, shared

APP = pathlib.Path(__file__).resolve().parents[2] / "bizbuilder/data/grouping_kit/hcb_grouping.py"


FIXED = kits.mend(APP.read_text(encoding="utf-8")) == APP.read_text(encoding="utf-8")
faulty = pytest.mark.skipif(FIXED, reason="the app has the fix: once every version we take has it, kits.py, its seam and this file can go")


def load(path):
    spec = importlib.util.spec_from_file_location("kit_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def mended(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "_home", tmp_path)
    path = kits.grouping(APP)
    assert path == (APP if FIXED else tmp_path / "kits" / "hcb_grouping.py")
    return path


def empty(kind):
    return pd.Series([], dtype="string"), pd.Series([], dtype=kind)


@pytest.mark.parametrize("kind", ["int64", "float64", "object", "string"])
def test_no_rows_give_no_keys(mended, kind):
    assert load(mended)._keys(*empty(kind)).tolist() == []


def test_an_empty_task_menu_is_recorded(mended, tmp_path):
    """The whole way: the robot's own build with nothing in the task menu, where the app's copy ends with an error."""
    items = pd.DataFrame({"menu": [1, 1], "asset_id": ["a", "b"], "title": ["Lens", "Lens"], "unit_cost": [5.0, 6.0], "unit_price": [9.0, 9.0]})
    rule = {"version": 1, "grouping": {"method": "product_id", "within": [], "id": {"level": 1, "levels": [
        {"name": "asset id", "kind": "venue_item_id", "menu_column": "asset_id", "sales_column": "asset_id"},
        {"name": "title", "kind": "title", "menu_column": "title", "sales_column": "title"}]},
        "aggregate": {"rule": "cheapest_first", "price": "median", "max_options": None}, "why": "demand is per title"},
        "bundling": {"mode": "none"}, "identifiable": "yes", "venues": [
            {"venue": "Shop", "side": "buy", "id_column": "asset_id", "item_id": "asset id", "maps": "one unit", "order": "cheapest_first"},
            {"venue": "Fair", "side": "sell", "id_column": "title", "item_id": "item name", "maps": "the title"}]}
    from bizbuilder import line_items
    section, said = line_items.clean(rule)
    assert said["errors"] == []
    cfg = line_items.kit_config(section, 1)

    def record(kit, folder, some):
        folder.mkdir()
        some = some.copy()
        some["li_line"] = kit.line_of(some, cfg, None)
        rows, members = kit.collapse(some, cfg, anchors=None)
        return kit.record("current_menu", rows, members, cfg, folder)["rows"]
    G = load(mended)
    assert record(G, tmp_path / "two", items) == 2 and record(G, tmp_path / "none", items.iloc[:0]) == 0


@faulty
def test_the_app_still_has_the_fault():
    with pytest.raises(TypeError, match="add"):
        load(APP)._keys(*empty("int64"))


@faulty
def test_only_the_joined_texts_differ(mended):
    a, b = APP.read_text(encoding="utf-8").splitlines(), mended.read_text(encoding="utf-8").splitlines()
    changed = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    assert len(changed) == 6 and all(re.sub(r"(text\)|parts\[\d\])\.astype\(str\)", r"\1", y) == x for x, y in changed)
    lines, menus = pd.Series(["a", "b", "c"]), pd.Series([5, 5.0, 7.25])
    assert load(mended)._keys(lines, menus).tolist() == load(APP)._keys(lines, menus).tolist() == ["a@5", "b@5", "c@7.25"]


@faulty
def test_the_copy_is_written_once_and_again_when_it_is_not_ours(mended):
    first = mended.stat().st_mtime_ns
    assert kits.grouping(APP).stat().st_mtime_ns == first
    mended.write_text("something else")
    assert kits.grouping(APP).read_bytes() == kits.mend(APP.read_text(encoding="utf-8")).encode()
    assert [p.name for p in mended.parent.iterdir()] == [mended.name]


def test_a_mended_app_keeps_its_own_file(mended):
    assert kits.grouping(mended) == mended


def test_without_a_place_to_write_the_app_goes_on(tmp_path, monkeypatch):
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(shared, "_home", tmp_path / "file")
    assert kits.grouping(APP) == APP


def test_a_robot_may_read_it():
    assert kits.FOLDER in isolation.HOME_RO
    assert next(s for s in seams.SEAMS if s.where == "line_items.KIT_SRC").problem() is None


def made(where):
    """What a seam puts in place, on the app as it is."""
    s = next(s for s in seams.SEAMS if s.where == where)
    assert s.problem() is None
    owner, attr = s.find()
    return s.make(getattr(owner, attr))


def test_who_only_looks_is_not_told_about_publishing(monkeypatch):
    from bizbuilder import ugs
    words = made("ugs.WORDS")
    assert {k: v for k, v in words.items() if ugs.WORDS[k] != v} == {"no_key": seams.NO_ACCOUNT} and "ublish" not in seams.NO_ACCOUNT
    monkeypatch.setattr(ugs, "WORDS", words)
    monkeypatch.setattr(ugs.hub_store, "key", lambda: "")
    with pytest.raises(ugs.Refused) as e:
        ugs._hub("GET", "/v1/ugs")
    assert seams.NO_ACCOUNT in json.dumps(e.value.__dict__, default=str) + str(e.value)


@pytest.mark.parametrize("alone", [True, False])
def test_signed_out_no_model_is_called_gone(monkeypatch, alone):
    from bizbuilder import db, robot_models
    said = []
    monkeypatch.setattr(seams, "_without_account", lambda: alone)
    monkeypatch.setattr(db, "get_setting", lambda name, default=None: "deepseek-flash")
    monkeypatch.setattr(robot_models, "is_offered", lambda model, kind="main", **k: False)
    monkeypatch.setattr(robot_models, "status", lambda model, kind="main": "absent")
    monkeypatch.setattr(robot_models, "default_model", lambda kind="main": "own/x/model")
    monkeypatch.setattr(robot_models, "_told", set())
    monkeypatch.setattr(robot_models, "events", types.SimpleNamespace(emit=lambda kind, text, **k: said.append(text)))
    assert made("robot_models.search_model")() == "own/x/model"
    assert len(said) == (0 if alone else 1)
