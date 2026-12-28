"""The model that runs on this computer: its files, its answers against the ones it gave where it was made, and what it says no to."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys

import numpy as np
import pytest

COMMUNITY = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMMUNITY / "runtime"))

import smoke  # noqa: E402
from hcb_community import kintsugi  # noqa: E402
from hcb_community.kintsugi import kept, networks  # noqa: E402

made: dict = {}
exec(smoke.MARKET, made)     # the made-up market that also tries a finished bundle
market = made["market"]
PACKAGE = COMMUNITY / "hcb_community" / "kintsugi"

# market: (how it is made, rows of history, rows used, spend, {correction: (quantities, profits)}), as the original gave them
GOLDEN = {
    'plain': ({}, 960, 960, 91.11, {
        -30: ([2, 1, 4, 0, 2, 1, 4, 2, 2, 0, 4, 1],
              [1.51, 0.14, 1.67, 0.0, 3.47, 0.52, 1.47, 2.31, 1.67, 0.0, 2.73, 0.09]),
        -10: ([2, 1, 4, 0, 2, 1, 2, 2, 2, 0, 4, 1],
              [1.51, 0.14, 1.67, 0.0, 3.47, 0.52, 1.46, 2.31, 1.67, 0.0, 2.73, 0.09]),
        30: ([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
              [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
    }),
    'all_told': ({'known': 1.0, 'sizes': 1, 'seed': 2, 'menus': 30}, 360, 360, 46.32, {
        -30: ([1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
              [1.21, 0.53, 0.82, 1.65, 0.91, 0.67, 2.99, 0.0, 2.93, 3.97, 0.29, 0.54]),
        -10: ([1, 1, 1, 1, 1, 1, 1, 0, 1, 1, 1, 1],
              [1.21, 0.53, 0.82, 1.65, 0.91, 0.67, 2.99, 0.0, 2.93, 3.97, 0.29, 0.54]),
        30: ([1, 1, 1, 1, 1, 1, 1, 0, 1, 1, 1, 1],
              [1.21, 0.53, 0.82, 1.65, 0.91, 0.67, 2.99, 0.0, 2.93, 3.97, 0.29, 0.54]),
    }),
    'returning': ({'keys': 30, 'words': True, 'seed': 3, 'wait': 20, 'offers': 20}, 1600, 1600, 162.71, {
        -30: ([4, 2, 2, 2, 4, 1, 1, 2, 0, 1, 2, 1, 2, 2, 1, 1, 4],
              [1.49, 3.76, 3.27, 1.38, 4.99, 0.28, 0.02, 2.58, 0.0, 0.27, 2.39, 1.2, 0.78, 1.53, 0.01, 0.19, 6.84]),
        -10: ([4, 2, 2, 2, 4, 1, 0, 2, 0, 1, 2, 1, 2, 2, 0, 1, 4],
              [1.49, 3.76, 3.27, 1.38, 4.99, 0.28, 0.0, 2.58, 0.0, 0.27, 2.39, 1.2, 0.78, 1.53, 0.0, 0.19, 6.84]),
        30: ([1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 1],
              [0.56, 2.15, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.52, 0.0, 0.0, 0.0, 2.45]),
    }),
    'twelve': ({'known': 12, 'seed': 4}, 960, 960, 5.53, {
        -30: ([0, 0, 1, 1, 1, 0, 0, 1, 0, 1, 0, 0],
              [0.0, 0.0, 0.29, 0.06, 0.61, 0.0, 0.0, 0.49, 0.0, 0.03, 0.0, 0.0]),
        -10: ([0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0],
              [0.0, 0.0, 0.0, 0.0, 0.61, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
        30: ([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
              [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
    }),
    'wide': ({'features': 80, 'seed': 5, 'sizes': 6}, 1440, 1440, 100.1, {
        -30: ([1, 1, 4, 1, 1, 4, 2, 4, 1, 4, 4, 2],
              [0.0, 0.67, 1.65, 0.21, 0.09, 1.6, 3.13, 9.69, 0.38, 5.29, 0.49, 0.75]),
        -10: ([0, 1, 4, 1, 1, 2, 2, 4, 1, 2, 2, 1],
              [0.0, 0.67, 1.65, 0.21, 0.09, 1.31, 3.13, 9.69, 0.38, 4.99, 0.48, 0.61]),
        30: ([0, 0, 1, 0, 0, 1, 0, 1, 0, 0, 1, 0],
              [0.0, 0.0, 0.68, 0.0, 0.0, 0.73, 0.0, 3.1, 0.0, 0.0, 0.27, 0.0]),
    }),
    'thin': ({'menus': 120, 'offers': 20, 'seed': 6}, 9600, 3404, 334.9, {
        -30: ([4, 4, 2, 4, 4, 4, 2, 1, 1, 2, 2, 1, 2, 4, 4, 4, 4, 4, 4, 4],
              [2.52, 1.88, 0.48, 9.67, 10.25, 1.28, 0.78, 0.47, 0.29, 3.43, 1.04, 0.69, 1.38, 7.32, 4.0, 0.68, 6.79, 10.47, 3.15, 13.78]),
        -10: ([4, 4, 2, 4, 4, 2, 2, 1, 1, 2, 2, 1, 2, 4, 4, 4, 4, 4, 4, 4],
              [2.52, 1.88, 0.48, 9.67, 10.25, 1.15, 0.78, 0.47, 0.29, 3.43, 1.04, 0.69, 1.38, 7.32, 4.0, 0.68, 6.79, 10.47, 3.15, 13.78]),
        30: ([2, 2, 0, 4, 2, 0, 2, 1, 1, 2, 0, 0, 1, 2, 4, 0, 4, 2, 2, 4],
              [2.08, 1.18, 0.0, 9.67, 7.31, 0.0, 0.78, 0.47, 0.29, 3.43, 0.0, 0.0, 0.9, 4.46, 4.0, 0.0, 6.79, 7.49, 1.91, 13.78]),
    }),
}


# ---- its files

def test_the_networks_are_the_locked_files_and_plain_numbers():
    c = networks.config()
    assert sorted(c["sha256"]) == sorted(p.name for p in (PACKAGE / "weights").glob("*.safetensors")) and len(c["sha256"]) == 2
    for name, digest in c["sha256"].items():
        raw = (PACKAGE / "weights" / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest and len(raw) < 20 << 20
        arrays = networks.tensors(raw)
        assert sum(a.size for a in arrays.values()) == 4_888_645 and all(np.isfinite(a).all() for a in arrays.values())


def test_a_changed_network_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(networks, "HERE", tmp_path)
    good = b"numbers"
    (tmp_path / "config.json").write_text(json.dumps({"sha256": {"a.safetensors": hashlib.sha256(good).hexdigest()}}))
    assert "FileNotFoundError" in kintsugi.check()
    (tmp_path / "a.safetensors").write_bytes(good + b"!")
    with pytest.raises(ValueError, match="a.safetensors is not the file"):
        networks.load()
    assert "a.safetensors is not the file" in kintsugi.check()
    (tmp_path / "a.safetensors").write_bytes(good)
    assert kintsugi.check() in (None, "torch is not installed")


def test_the_reader_of_safetensors():
    a, b = np.arange(6, dtype="<f4").reshape(2, 3), np.array([1.5, -2], "<f2")
    head = json.dumps({"__metadata__": {"by": "hand"}, "a": {"dtype": "F32", "shape": [2, 3], "data_offsets": [0, 24]},
                       "b": {"dtype": "F16", "shape": [2], "data_offsets": [24, 28]}}).encode()
    got = networks.tensors(len(head).to_bytes(8, "little") + head + a.tobytes() + b.tobytes())
    assert list(got) == ["a", "b"] and (got["a"] == a).all() and (got["b"] == b).all()


def test_nothing_in_it_unpickles_uses_a_graphics_card_or_the_network():
    for p in PACKAGE.rglob("*.py"):
        assert not re.search(r"pickle|torch\.load|numba|cuda|urllib|requests|socket|https?://", p.read_text(encoding="utf-8")), p.name


def test_nothing_of_its_training_is_shipped():
    """Two frozen networks and what asks them. The trees and the ridge are fitted anew on each request's own table."""
    text = "\n".join(f.read_text(encoding="utf-8") for f in PACKAGE.glob("*.py"))
    assert not re.search(r"torch\.optim|\.backward\(|autograd|requires_grad|GradScaler|autocast|DataLoader|\.train\(|torch\.save|"
                         r"[Dd]ropout|\.detach\(|\b(AdamW?|SGD|Muon)\b", text)
    held = sorted(f.relative_to(PACKAGE).as_posix() for f in PACKAGE.rglob("*") if f.is_file() and "__pycache__" not in f.parts)
    assert held == sorted(["__init__.py", "answer.py", "batch.py", "decide.py", "frame.py", "kept.py", "linear.py", "model.py", "networks.py",
                           "serve.py", "sheet.py", "trees.py", "weights/config.json", "weights/v40.safetensors", "weights/v41.safetensors"])
    for f in (PACKAGE / "weights").glob("*.safetensors"):
        raw = f.read_bytes()
        names = json.loads(raw[8: 8 + int.from_bytes(raw[:8], "little")])
        assert not [n for n in names if re.search(r"exp_avg|momentum|step|ema|optim|__metadata__", n)]


def test_importing_it_loads_nothing_heavy():
    code = "import sys; from hcb_community import kintsugi; kintsugi.check(); assert 'torch' not in sys.modules and 'pyarrow' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True, cwd=COMMUNITY)


def test_the_budget_follows_the_memory():
    gb = 1 << 30
    sizes = [kintsugi.default_budget(n * gb) for n in (2, 8, 12, 64)]
    assert sizes == [kintsugi.LEAST, 3 * gb // kintsugi.EACH, 5 * gb // kintsugi.EACH, kintsugi.MOST]
    assert kintsugi.default_budget(0) == kintsugi.default_budget(8 * gb)      # not known: as a small computer
    assert kintsugi.memory() > gb


# ---- its input

def test_the_menu_is_copied_and_must_have_one_date(tmp_path, monkeypatch):
    def refused(*a, **k):
        raise OSError("links are not allowed")
    for name in ("symlink", "link"):
        monkeypatch.setattr(os, name, refused)
    market(tmp_path / "m", menus=3)
    (tmp_path / "out").mkdir()
    kept.menu(tmp_path / "m/eval", tmp_path / "out")
    there = [p for p in (tmp_path / "out").rglob("*") if p.is_file()]
    assert there and not any(p.is_symlink() for p in there)
    import pandas as pd
    dates = tmp_path / "m/eval/x_unlabeled_dates.parquet"
    t = pd.read_parquet(dates)
    t.loc[0, "date"] += 1
    t.to_parquet(dates)
    (tmp_path / "again").mkdir()
    with pytest.raises(ValueError, match="one date"):
        kept.menu(tmp_path / "m/eval", tmp_path / "again")


@pytest.mark.parametrize("known, words", [(0, "at least 12"), (11, "Only 11 past offers have a known profit")])
def test_too_little_history_is_said_in_words(tmp_path, known, words):
    market(tmp_path / "m", known=known)
    (tmp_path / "out").mkdir()
    with pytest.raises(kintsugi.NotEnough, match=words):
        kept.pack(tmp_path / "m", tmp_path / "out", budget=kintsugi.LEAST)


# ---- its answers

@pytest.mark.parametrize("name", GOLDEN)
def test_it_answers_as_the_original(tmp_path, name):
    pytest.importorskip("torch")
    how, rows, used, spend, answers = GOLDEN[name]
    market(tmp_path / "m", **how)
    before = {p: p.read_bytes() for p in (tmp_path / "m").rglob("*") if p.is_file()}
    got, bag = kintsugi.run_folder(tmp_path / "m", tmp_path / "m/eval", tmp_path / "out", threads=4,
                                   **({"budget": 20_000} if used < rows else {}))
    assert (bag["fit"]["rows"], bag["fit"]["rows_kept"]) == (rows, used)
    assert bag["spend"] == pytest.approx(spend, abs=0.02)
    for correction, (quantities, profits) in answers.items():
        assert [r[f"qty{correction}"] for r in got] == quantities, correction
        assert [r[f"profit{correction}"] for r in got] == pytest.approx(profits, abs=0.02), correction
    assert sum(r["qty"] > 0 for r in got) == bag["n_selected"] and bag["weights"] == networks.config()["sha256"]
    assert list((tmp_path / "out").iterdir()) == []
    assert before == {p: p.read_bytes() for p in (tmp_path / "m").rglob("*") if p.is_file()}


def test_the_same_question_gets_the_same_answer_and_a_correction_moves_it(tmp_path):
    pytest.importorskip("torch")
    market(tmp_path / "m")
    ask = lambda c: kintsugi.run_folder(tmp_path / "m", tmp_path / "m/eval", tmp_path / "out", correction=c, threads=2)  # noqa: E731
    first, bag = ask(0.0)
    assert ask(0.0)[0] == first
    careful, less = ask(0.10)
    assert [r["qty"] for r in careful] == [r["qty10"] for r in first] and less["spend"] < bag["spend"]
    with pytest.raises(ValueError, match="between -1 and 1"):
        ask(1.5)


def test_too_little_memory_is_a_memory_error_and_leaves_nothing(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    from hcb_community.kintsugi import serve

    def fit(data, work, **k):
        (pathlib.Path(work) / "half.npy").write_bytes(b"x")
        raise RuntimeError("[enforce fail] DefaultCPUAllocator: not enough memory: you tried to allocate 9 bytes.\nmore")
    monkeypatch.setattr(serve, "fit", fit)
    with pytest.raises(MemoryError, match="not enough memory"):
        kintsugi.run_folder(tmp_path, tmp_path, tmp_path / "out")
    assert list((tmp_path / "out").iterdir()) == []
