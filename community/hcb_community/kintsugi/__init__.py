"""Kintsugi 7, the model that chooses what to buy and how much: weights only, on this computer's processor.

It learns nothing into its weights here. A "fit" reads the history beside the menu, draws joint scenarios of what every size of every
offer would earn, and picks at most one size for each key. Nothing is sent anywhere."""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time

VERSION = "kintsugi 7"
MIN_KNOWN = 12                   # past offers with a known profit below which a request is refused
MOST = 150_000_000               # numbers of history: 1.2 million rows of 120 columns. The model was judged on no more
LEAST = 5_000_000
EACH, BASE = 50, 1 << 30         # memory in bytes that one number of history takes at the peak, and what is taken without any


class NotEnough(Exception):
    """The history cannot teach the model anything yet. The words are for the member."""


def run_folder(data_dir: pathlib.Path, eval_dir: pathlib.Path, out_dir: pathlib.Path, *, correction: float = -0.1,
               budget: int | None = None, threads: int | None = None) -> tuple[list[dict], dict]:
    """Fit on `data_dir` and choose from `eval_dir`: (one row for each key of the menu, what the summary says).

    THE HISTORY, `data_dir`. One row is one size of one offer; an offer is one key on one date. Every row stands in exactly one of two
    parts: "labeled" (its profit is known) or "unlabeled" (it is not). A part without rows may be left out. In each part the files
    have the same number of rows, in the same order:

        X_labeled.parquet, X_unlabeled.parquet     qty (above 0), lcogs (unit cost; negative where the deal starts with a sale),
                                                   price (unit price, may be blank), then the feature columns. Both files have the
                                                   same columns, also those that are blank throughout. Features are numbers, dates or
                                                   text; a blank is null or NaN. A column that only the menu has is not read.
        x_labeled_keys.parquet, x_unlabeled_...    key: whole numbers or text, one type in all files of both folders, never blank.
                                                   The same thing must have the same key in every menu: the model reads repeats.
        x_labeled_dates.parquet, x_unlabeled_...   date: a number, T - min(T) + 1
        y_labeled.parquet                          profit: of the whole row, not of one unit
        metadata/labeled_meta.parquet,             is_business_chosen_qty: 1 for the size the business took, else 0
        metadata/unlabeled_meta.parquet            profit_source (labeled only, may be left out): observed, calculated, estimated or
                                                   replayed; any other word says nothing. P34's word "own" must come as "observed".
        metadata/metadata.json                     {"t_base": min(T)}, the T of date 1 (zero or below). Without it the model takes the
                                                   menu to come one step after the last record and misjudges the wait.

    THE MENU, `eval_dir` (it may be `data_dir / "eval"`): X_unlabeled.parquet, x_unlabeled_keys.parquet and x_unlabeled_dates.parquet,
    as above. All rows have one date: the last date of the history + 1. No profit belongs here, and none is read.

    `correction`: -1 to 1, more is more careful. `budget`: how many numbers of history (rows times columns) are read; beyond it whole
    offers are left out, evenly over time, and the rest weigh more. The default comes from this computer's memory. `threads`: default 4,
    or fewer where there are fewer cores.

    RESULT. Each row: key (as given), qty and profit (0 and 0 = no order), and the same for the nine corrections: "qty-30", "profit-30",
    -20, -10, -5, 0, 5, 10, 20, "qty30", "profit30". The second value, plain JSON:
        n_keys, n_selected, predicted_profit_sum, spend (size times unit cost of the orders), usual_spend_per_date (or None)
        no_trade_reason            None | "gate_below_threshold" | "no_active_candidate" | "abstained" (too little known at that date)
        confidence_correction, confidence_sweep [{correction, applied, n_selected, n_keys_positive, total_predicted_profit, ...}],
        inputs                     {columns_missing_in_menu, columns_blank_in_menu, menu_without_price, offers_without_a_valid_size}
        fit                        {rows, rows_kept, offers, known_offers, known_rows, dates, columns, ...}; rows - rows_kept were left out
        model, weights, packages, budget, threads, seconds

    Raises NotEnough for fewer than 12 past offers with a known profit, MemoryError when this computer has too little of it, ValueError or
    FileNotFoundError for folders that are not as above.

    Run it in a process of its own: it takes 0.5 to 8 GB, and memory is given back only when the process ends. It writes only below
    `out_dir`, and what it writes there is gone when it returns."""
    from . import networks, serve
    import numpy
    import pyarrow
    import torch

    began = time.perf_counter()
    correction = float(correction)
    if not -1 <= correction <= 1:
        raise ValueError(f"the correction must lie between -1 and 1, not {correction}")
    budget = budget or default_budget()
    threads = threads or min(4, os.cpu_count() or 1)
    torch.set_num_threads(threads)
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="work-", dir=out_dir, ignore_cleanup_errors=True) as work:
        try:
            report = serve.fit(data_dir, work, budget=budget)
            columns, bag = serve.run(work, eval_dir, networks.load(), report, correction=correction)
        except RuntimeError as e:
            if "not enough memory" in str(e):          # torch's word for it, on every system
                raise MemoryError(str(e).splitlines()[0]) from None
            raise
    names = list(columns)
    rows = [dict(zip(names, r)) for r in zip(*(columns[n].tolist() for n in names))]
    return rows, bag | dict(fit=report, model=VERSION, weights=networks.config()["sha256"], budget=budget, threads=threads,
                            packages=dict(torch=torch.__version__, numpy=numpy.__version__, pyarrow=pyarrow.__version__),
                            seconds=round(time.perf_counter() - began, 2))


def check() -> str | None:
    """Why the model cannot be used here, or None. Reads the files of the networks and imports nothing heavy."""
    import importlib.util

    from . import networks
    try:
        for name, digest in networks.config()["sha256"].items():
            networks.data(name, digest)
    except (OSError, ValueError, KeyError) as e:
        return f"{type(e).__name__}: {e}"
    return None if importlib.util.find_spec("torch") else "torch is not installed"


def memory() -> int:
    """The memory of this computer in bytes; 0 = not known."""
    try:
        if sys.platform == "win32":
            import ctypes
            status = (ctypes.c_uint64 * 8)()           # MEMORYSTATUSEX: its size and a load first, then the whole memory
            ctypes.cast(status, ctypes.POINTER(ctypes.c_uint32))[0] = ctypes.sizeof(status)
            return int(status[1]) if ctypes.windll.kernel32.GlobalMemoryStatusEx(status) else 0
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, AttributeError):
        return 0


def default_budget(total: int | None = None) -> int:
    """Numbers of history that fit into half of this computer's memory. The same computer always gives the same number, so a fit can be
    repeated; how much is free at the moment is not looked at."""
    total = memory() if total is None else total
    return max(LEAST, min(MOST, ((total or 8 << 30) // 2 - BASE) // EACH))
