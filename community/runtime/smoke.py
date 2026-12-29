"""Start a built bundle and use every part of it once. On the bundle's own system; needs only a Python 3.12 or newer.

    python3 community/runtime/smoke.py DIR [--tests REPO --pytest DIR]

On Linux, where bubblewrap may do it, everything runs without a network, from a read-only view of the folder under another
name with spaces and letters outside ASCII, and with the place it was built in hidden. Elsewhere a real copy is made under
such a name, its folders are made read-only, and the network stays. Homes are scratch folders. No service of HyperC and
no model is asked.

--tests runs the repository's own tests of the real DSH and Codex, and three modules of the app, on the bundle's Python
and its copy of the app. --pytest names a folder made with `python -m pip install --target DIR pytest` for that Python."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

MOVED = "HyperC Büilder (тест) ü"
REAL_TESTS = ["test_dsh_real.py", "test_bot_codex_real.py", "test_dsh_runner.py", "test_dsh_events.py", "test_memory.py"]
IMPORTS = """
import sys, os
import bizbuilder, hcb_community
import ctypes, sqlite3, ssl, lzma, bz2, zlib, multiprocessing, venv, ensurepip
import numpy, pandas, pyarrow, pyarrow.parquet, pyarrow.dataset, pyarrow.flight, lxml.etree, PIL.Image, docx, pptx
import cryptography.hazmat.primitives.ciphers.aead, fastapi, uvicorn, httpx, websockets, yaml, certifi
import playwright.sync_api
root = os.path.realpath(sys.argv[1])
assert os.path.realpath(sys.prefix).startswith(root), sys.prefix
for m in (bizbuilder, hcb_community, pandas): assert os.path.realpath(m.__file__).startswith(root), m.__file__
assert [p for p in sys.path if p and not os.path.realpath(p).startswith(root)] == [], sys.path
print(f"pandas {pandas.__version__}, pyarrow {pyarrow.__version__}, sqlite {sqlite3.sqlite_version}, {ssl.OPENSSL_VERSION}")
"""
CERTIFICATES = """
import ssl, certifi, os
c = ssl.create_default_context(cafile=certifi.where())
n = len(c.get_ca_certs())
assert n > 100, n
print(f"{n} roots from certifi; the system's own: {ssl.get_default_verify_paths().openssl_cafile}")
if os.name == "nt":                                                    # (Windows adds a root only when it first needs it)
    assert len(ssl.create_default_context().get_ca_certs()) > 100, "Python has only the roots Windows used already"
"""
SQLITE = """
import sqlite3, sys, os
d = sqlite3.connect(os.path.join(sys.argv[1], "t.db"))
assert d.execute("pragma journal_mode=wal").fetchone() == ("wal",)
d.execute("create virtual table f using fts5(x)"); d.execute("insert into f values ('one two')")
assert d.execute("select count(*) from f where f match 'two'").fetchone() == (1,)
assert d.execute("select json_extract('{\\"a\\":[1,2]}', '$.a[1]')").fetchone() == (2,)
d.commit(); d.close(); print("WAL, FTS5 and JSON work")
"""
LIBRARIES = """
import numpy as np, scipy, scipy.optimize, sklearn
from sklearn.ensemble import HistGradientBoostingRegressor
x = np.random.default_rng(1).random((200, 4)); y = x[:, 0] * 3
off = float(abs(HistGradientBoostingRegressor(max_iter=60).fit(x, y).predict(x) - y).mean())
assert off < 0.3, off
print(f"scikit-learn {sklearn.__version__} fits (mean error {off:.3f}), scipy {scipy.__version__}")
"""

# A made-up market in the folders that kintsugi.run_folder reads: `known` offers have a profit, up to the size that was bought.
MARKET = """
import json, pathlib
import numpy as np, pandas as pd

def market(folder, menus=20, offers=12, sizes=4, features=3, seed=1, known=0.4, keys=None, words=False, wait=0):
    folder, g, parts, n = pathlib.Path(folder), np.random.default_rng(seed), [], 0
    for day in range(1, menus + 2):
        f = np.round(g.random((offers, features)), 4)
        cost = np.round(1 + 9 * g.random(offers), 2)
        price = np.round(cost * (1.1 + 0.5 * f[:, 0]), 2)
        wanted = 1 + np.floor(14 * f[:, 1] * (0.4 + g.random(offers)))
        t = pd.DataFrame({"offer": np.repeat(np.arange(n, n + offers), sizes), "place": np.tile(np.arange(sizes), offers)})
        at, n = t.offer - n, n + offers
        t["qty"] = 2.0 ** t.place
        t["lcogs"], t["price"] = cost[at], price[at]
        for j in range(features):
            t[f"f{j}"] = f[at, j]
        if words:
            t["kind"] = np.array(["red", "green", "blue"])[g.integers(0, 3, offers)][at]
        t["key"] = (g.integers(0, keys, offers) if keys else np.arange(n - offers, n))[at]
        t["date"], t["profit"] = float(day), np.minimum(t.qty, wanted[at]) * t.price - t.qty * t.lcogs
        t["took"] = (t.place == g.integers(0, sizes, offers)[at]).astype(float)
        parts.append(t)
    history, menu = pd.concat(parts[:-1], ignore_index=True), parts[-1]
    told = (g.random(n) < known) if known <= 1 else np.isin(np.arange(n), g.choice(n - offers, known, replace=False))
    told = told[history.offer] & (history.place <= history.place.where(history.took > 0).groupby(history.offer).transform("max"))
    columns = [c for c in menu if c not in ("offer", "place", "key", "date", "profit", "took")]
    (folder / "metadata").mkdir(parents=True)
    (folder / "eval").mkdir()
    for to, part, t in ((folder, "labeled", history[told]), (folder, "unlabeled", history[~told]), (folder / "eval", "unlabeled", menu)):
        t = t.reset_index(drop=True)
        t[columns].to_parquet(to / f"X_{part}.parquet")
        t[["key"]].to_parquet(to / f"x_{part}_keys.parquet")
        t[["date"]].to_parquet(to / f"x_{part}_dates.parquet")
        if to == folder:
            t[["took"]].rename(columns={"took": "is_business_chosen_qty"}).to_parquet(to / f"metadata/{part}_meta.parquet")
    history[told][["profit"]].reset_index(drop=True).to_parquet(folder / "y_labeled.parquet")
    (folder / "metadata/metadata.json").write_text(json.dumps({"t_base": -menus - wait}))
"""
KINTSUGI = MARKET + """
import os, sys, time
from hcb_community import kintsugi
assert kintsugi.check() is None, kintsugi.check()
root = pathlib.Path(sys.argv[1])
market(root / "market")
began = time.monotonic()
rows, bag = kintsugi.run_folder(root / "market", root / "market/eval", root / "answer")
assert len(rows) == 12 and 0 < bag["n_selected"] <= 12 and bag["n_selected"] == sum(r["qty"] > 0 for r in rows), bag
assert os.listdir(root / "answer") == [], "it left files behind"
assert rows == kintsugi.run_folder(root / "market", root / "market/eval", root / "answer")[0], "the second answer is another one"
import torch
assert not torch.cuda.is_available()
print(f"{bag['model']} orders {bag['n_selected']} of 12 for {bag['predicted_profit_sum']:.2f}, twice in "
      f"{time.monotonic() - began:.1f} s; torch {torch.__version__}, {bag['threads']} threads")
"""


class Smoke:
    def __init__(self, root: pathlib.Path, scratch: pathlib.Path):
        self.root, self.scratch = root, scratch
        self.facts = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
        self.python = str(root / self.facts["python"])
        self.windows = self.facts["platform"] == "win-x64"
        self.results: list[dict] = []
        home = scratch / "home"
        home.mkdir()
        # What a program started from the desktop has, and nothing of the shell this runs in
        keep = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL",
                "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE")
        path = os.pathsep.join([*(str(root / p) for p in self.facts["path"]), os.environ.get("PATH", os.defpath)])
        self.env = {**{k: os.environ[k] for k in keep if k in os.environ}, "PATH": path, "HOME": str(home),
                    "USERPROFILE": str(home), "LOCALAPPDATA": str(home / "AppData/Local"), "APPDATA": str(home / "AppData/Roaming"),
                    "HCB_HOME": str(scratch / "state"), "HCB_WORKDIR": str(scratch / "markets"),
                    "HCB_WORKSPACE": str(scratch / "no-workspace"), "HCB_EDITION": "community", "PYTHONUTF8": "1",
                    "HCB_COMMUNITY_RUNTIME": str(root), "CODEX_HOME": str(scratch / "codex-home"),
                    "PLAYWRIGHT_BROWSERS_PATH": str(scratch / "browsers"),
                    # nothing listens there: a call that should not be made fails at once
                    "HCB_HUB_URL": "http://127.0.0.1:9", "P34_API_URL": "http://127.0.0.1:9"}
        if self.windows:
            self.env.update(HCB_HEAP="off", HCB_BASH=str(root / self.facts["bash"]))
        (scratch / "codex-home").mkdir()

    def run(self, argv: list[str], timeout: float = 120, **kw) -> str:
        r = subprocess.run([str(a) for a in argv], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env={**self.env, **kw.pop("env", {})}, cwd=self.scratch, timeout=timeout, **kw)
        if r.returncode:
            answer = [x for x in r.stdout.splitlines() if x.startswith("HCB_SMOKE ")]
            raise RuntimeError(f"exit {r.returncode}: {' '.join([*answer, (r.stderr or r.stdout).strip()[-1500:]])}")
        return r.stdout.strip()

    def step(self, name: str, does) -> None:
        t = time.monotonic()
        try:
            words, ok = str(does() or ""), True
        except Exception as e:  # noqa: BLE001 (every step is tried, and what failed is said)
            words, ok = f"{type(e).__name__}: {e}", False
        ms = round((time.monotonic() - t) * 1000)
        self.results.append({"step": name, "ok": ok, "ms": ms, "words": words})
        print(f"{'ok  ' if ok else 'FAIL'} {name} ({ms} ms): {words}", flush=True)

    # ---- the steps

    def version(self) -> str:
        said = self.run([self.python, "-I", "-c", "import platform; print(platform.python_version())"])
        assert said == self.facts["python_version"], said
        return said

    def members_packages(self) -> str:
        """Packages the member installed for a Python of their own: not one is taken, by python or by a venv of it."""
        base = self.scratch / "member's python"
        asked = "import site; print(site.getusersitepackages())"
        folder = pathlib.Path(self.run([self.python, "-c", asked], env={"PYTHONUSERBASE": str(base)}))
        assert folder.is_relative_to(base), folder
        (base / "more").mkdir(parents=True)
        folder.mkdir(parents=True)
        for p in (folder / "pandas.py", folder / "usercustomize.py", base / "more/numpy.py"):
            p.write_text("raise SystemExit('the member\\'s own package was taken')\n", encoding="utf-8")
        (folder / "more.pth").write_text(f"{base / 'more'}\n", encoding="utf-8")
        look = "import site, sys, numpy, pandas; assert not [p for p in sys.path if sys.argv[1] in p], sys.path; print('left out')"
        return self.run([self.python, "-c", look, base.name], env={"PYTHONUSERBASE": str(base)})

    def venv(self) -> str:
        to = self.scratch / "a venv"
        self.run([self.python, "-m", "venv", "--system-site-packages", to])
        own = to / ("Scripts/python.exe" if self.windows else "bin/python")
        said = self.run([own, "-c", "import pandas, sys; assert sys.prefix != sys.base_prefix; print('made, and sees pandas')"])
        # (without the computer's own pip settings: GitHub's Linux machines let pip into every Python)
        r = subprocess.run([self.python, "-m", "pip", "install", "--no-index", "nothing"], capture_output=True, text=True,
                           env={**self.env, "PIP_CONFIG_FILE": os.devnull}, cwd=self.scratch)
        assert r.returncode and "belongs to HyperC" in r.stderr, r.stderr[-400:]
        return said + "; pip leaves the bundle alone"

    def robot_path(self) -> str:
        """hcb, python3, rg and jq (Linux has its own) are found by name, from the bundle, and hcb starts."""
        for name in ("hcb", "python3", "rg", *(("jq",) if self.facts["platform"] != "linux-x64" else ())):
            found = shutil.which(name, path=self.env["PATH"])
            assert found and pathlib.Path(found).is_relative_to(self.root), f"{name}: {found}"
        assert "robot interface" in self.run([shutil.which("hcb", path=self.env["PATH"]), "--help"])
        return self.run([shutil.which("rg", path=self.env["PATH"]), "--version"]).splitlines()[0]

    def shell(self) -> str:
        """The tools collectors and robots use, from bash."""
        bash = str(self.root / self.facts["bash"]) if self.windows else "bash"
        script = ("set -e; cd \"$1\"; printf 'b 2\\na 1\\n' > t; sort t | awk '{print $2}' | tr '\\n' ' '; grep -c a t; "
                  "sed s/a/x/ t | tail -1; find . -name t | xargs wc -l; tar -czf t.tgz t; tar -tzf t.tgz; date +%Y >/dev/null; "
                  "printf x | sha256sum | cut -c1-8; timeout 1 sleep 5 || echo \"timeout $?\"; python3 -c 'print(7)'")
        said = self.run([bash, "-c", script, "smoke", str(self.scratch)])
        if self.facts["platform"] != "linux-x64":              # (jq.exe itself ends its lines with \r\n)
            lines = self.run([bash, "-c", "echo '[\"x\", \"y\"]' | jq -r '.[]' | od -An -c | tr -d ' '"])
            assert lines == "x\\ny\\n", lines
        assert "timeout 124" in said and said.endswith("7") and "2d711642" in said, said
        return "sort, awk, grep, sed, find, xargs, tar, sha256sum, timeout, python3"

    def codex(self) -> str:
        said = self.run([self.root / self.facts["codex"], "--version"])
        assert self.facts["codex_version"] in said, said
        if self.facts["bwrap"]:
            said += "; " + self.run([self.root / self.facts["bwrap"], "--version"])
        return said

    def dsh(self) -> str:
        r = subprocess.run([str(self.root / self.facts["dsh"]), "--version"], capture_output=True, text=True, env=self.env,
                           cwd=self.scratch, timeout=60)
        return f"starts (exit {r.returncode}): {(r.stdout or r.stderr).strip()[:120]}"

    def driver(self) -> str:
        """Playwright's own node and what it would download, without downloading."""
        said = self.run([self.python, "-m", "playwright", "install", "--dry-run", "--only-shell", "chromium"])
        assert "headless" in said.lower(), said
        return self.run([self.python, "-m", "playwright", "--version"])

    def app(self) -> str:
        """The community host's own smoke when it is there; else the app itself, asked for its health and its page."""
        if self.run([self.python, "-I", "-c", "import importlib.util as u; print(bool(u.find_spec('hcb_community.__main__')))"]) == "True":
            said = self.run([self.python, "-X", "utf8", "-m", "hcb_community", "--smoke"], timeout=180)
            line = next((x for x in said.splitlines() if x.startswith("HCB_SMOKE ")), "")
            assert line, said[-600:]
            return line[:400]
        return "(hcb_community has no __main__ yet) " + self.serve()

    def serve(self) -> str:
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        log = open(self.scratch / "app.log", "w", encoding="utf-8")
        t = time.monotonic()
        p = subprocess.Popen([self.python, "-X", "utf8", "-m", "bizbuilder", "serve", "--port", str(port)], stdout=log,
                             stderr=subprocess.STDOUT, env=self.env, cwd=self.scratch)
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            while True:
                try:
                    with direct.open(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                        health = json.load(r)
                    break
                except OSError:
                    if p.poll() is not None or time.monotonic() - t > 90:
                        raise RuntimeError((self.scratch / "app.log").read_text(encoding="utf-8")[-1500:]) from None
                    time.sleep(0.05)
            ready = time.monotonic() - t
            with direct.open(f"http://127.0.0.1:{port}/", timeout=10) as r:
                assert b"<html" in r.read().lower()
            assert health["ok"] and health["edition"] == "community", health
            return f"serves after {ready:.1f} s"
        finally:
            p.terminate()
            try:
                p.wait(20)
            except subprocess.TimeoutExpired:
                p.kill()
            log.close()

    def all(self) -> None:
        self.step("python", self.version)
        self.step("imports, python -I", lambda: self.run([self.python, "-I", "-c", IMPORTS, self.root]))
        self.step("certificates", lambda: self.run([self.python, "-I", "-c", CERTIFICATES]))
        self.step("sqlite", lambda: self.run([self.python, "-I", "-c", SQLITE, self.scratch]))
        if self.facts["local_model"]:
            self.step("libraries for robots' programs", lambda: self.run([self.python, "-c", LIBRARIES]))
            self.step("Kintsugi", lambda: self.run([self.python, "-c", KINTSUGI, self.scratch / "kintsugi"], timeout=300))
        self.step("the member's own packages", self.members_packages)
        self.step("venv and pip", self.venv)
        self.step("hcb, python3, rg", self.robot_path)
        self.step("shell tools", self.shell)
        self.step("codex", self.codex)
        self.step("dsh", self.dsh)
        self.step("playwright's driver", self.driver)
        self.step("the app", self.app)

    def tests(self, repo: pathlib.Path, pytest: pathlib.Path) -> None:
        """The repository's tests, on the bundle's Python and app: the tree they run in has no bizbuilder of its own."""
        tree = self.scratch / "repo"
        for name in ("tests", "docs", "deploy", "tools", "services"):
            if (repo / name).is_dir():
                shutil.copytree(repo / name, tree / name, ignore=shutil.ignore_patterns("__pycache__"))
        for p in repo.iterdir():
            if p.is_file():
                shutil.copy(p, tree / p.name)
        site = next(self.root.glob("python/lib/python3*/site-packages"), self.root / "python/Lib/site-packages")
        env = {"PYTHONPATH": os.pathsep.join([str(pytest), str(tree / "tests")]), "PYTHONDONTWRITEBYTECODE": "1",
               "HCB_TEST_REAL_DSH": str(self.root / self.facts["dsh"]),
               "HCB_TEST_REAL_CODEX": str(self.root / self.facts["codex"])}
        where = self.run([self.python, "-c", "import bizbuilder; print(bizbuilder.__file__)"], env=env)
        assert pathlib.Path(where).is_relative_to(site), where

        def one(name: str) -> str:
            r = subprocess.run([self.python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x", f"tests/{name}"], cwd=tree,
                               env={**self.env, **env}, capture_output=True, text=True, timeout=1500)
            tail = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
            if r.returncode:
                raise RuntimeError(r.stdout[-2500:] + r.stderr[-500:])
            return tail
        for name in REAL_TESTS:
            self.step(name, lambda name=name: one(name))


def jailed(root: pathlib.Path, scratch: pathlib.Path, argv: list[str]) -> list[str] | None:
    """This script again, with no network and the bundle read-only under another name. None where that is not allowed."""
    moved = scratch / MOVED / "resources" / "runtime"
    moved.mkdir(parents=True)
    hide = scratch / "nothing"
    hide.mkdir()
    jail = ["bwrap", "--dev-bind", "/", "/", "--ro-bind", str(root), str(moved), "--bind", str(hide), str(root),
            "--unshare-net", "--die-with-parent"]
    r = subprocess.run([*jail, "true"], capture_output=True, text=True)
    if r.returncode:                         # Ubuntu lets only programs with a profile of their own do this
        print(f"bubblewrap may not work here ({r.stderr.strip()[:200]}): a copy is used", flush=True)
        return None
    return [*jail, sys.executable, str(pathlib.Path(__file__).resolve()), str(moved), "--inside", str(scratch / "run"), *argv]


def copied(root: pathlib.Path, scratch: pathlib.Path, argv: list[str]) -> list[str]:
    """This script again, on a copy. No byte code can be written into it, as in a folder only root may change."""
    moved = scratch / MOVED / "copy" / "runtime"
    shutil.copytree(root, moved, symlinks=True)
    folders(moved, 0o555)
    return [sys.executable, str(pathlib.Path(__file__).resolve()), str(moved), "--inside", str(scratch / "run"), *argv]


def folders(root: pathlib.Path, mode: int) -> None:
    for folder, _, _ in os.walk(root):
        os.chmod(folder, mode)


def main() -> int:
    p = argparse.ArgumentParser(description="Use every part of a built bundle once (see the top of this file).")
    p.add_argument("bundle", type=pathlib.Path)
    p.add_argument("--tests", type=pathlib.Path, help="a checkout: run its tests of the real DSH and Codex too")
    p.add_argument("--pytest", type=pathlib.Path, help="the folder pytest was installed into with --target")
    p.add_argument("--here", action="store_true", help="use the folder where it is, with this machine's network")
    p.add_argument("--inside", type=pathlib.Path, help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.tests and not a.pytest:
        p.error("--tests needs --pytest")
    if a.inside or a.here:
        scratch = a.inside or pathlib.Path(tempfile.mkdtemp(prefix="hcb-smoke-"))
        scratch.mkdir(exist_ok=True)
        s = Smoke(a.bundle.resolve() if a.here else a.bundle, scratch)
        s.all()
        if a.tests:
            s.tests(a.tests.resolve(), a.pytest.resolve())
        bad = [r["step"] for r in s.results if not r["ok"]]
        print("SMOKE " + json.dumps({"ok": not bad, "platform": s.facts["platform"], "failed": bad, "steps": s.results}))
        return 1 if bad else 0
    scratch = pathlib.Path(tempfile.mkdtemp(prefix="hcb-smoke-"))
    rest = ["--tests", str(a.tests.resolve()), "--pytest", str(a.pytest.resolve())] if a.tests else []
    try:
        argv = None
        if sys.platform == "linux" and shutil.which("bwrap"):
            argv = jailed(a.bundle.resolve(), scratch, rest)
        return subprocess.run(argv or copied(a.bundle.resolve(), scratch, rest)).returncode
    finally:
        folders(scratch, 0o755)
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
