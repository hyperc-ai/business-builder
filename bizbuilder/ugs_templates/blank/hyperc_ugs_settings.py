from __future__ import annotations

import json
import os
import pathlib
import threading

HERE = pathlib.Path(__file__).resolve().parent
FILE = pathlib.Path(os.environ.get("HYPERC_UGS_SETTINGS") or HERE / ".ugs" / "settings.json")
_lock = threading.Lock()
_state: dict = {"seen": False, "sig": None, "values": {}, "declared": None}


def _declared() -> dict:
    """service.json's declared defaults ({key: default}) — read once."""
    if _state["declared"] is None:
        try:
            doc = json.loads((HERE / "service.json").read_text())
            fields = doc.get("settings") if isinstance(doc, dict) else None
            _state["declared"] = {f["key"]: f.get("default") for f in fields or []
                                  if isinstance(f, dict) and isinstance(f.get("key"), str)}
        except (OSError, ValueError, TypeError):
            _state["declared"] = {}
    return _state["declared"]


def values() -> dict:
    with _lock:
        try:
            st = FILE.stat()
            sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            sig = None
        if not _state["seen"] or sig != _state["sig"]:
            vals: dict = {}
            if sig is not None:
                try:
                    doc = json.loads(FILE.read_text())
                    vals = doc if isinstance(doc, dict) else {}
                except (OSError, ValueError):
                    vals = {}
            _state.update(seen=True, sig=sig, values=vals)
        return {**_declared(), **_state["values"]}


def get(key: str, default=None):
    v = values().get(key)
    return default if v is None else v
