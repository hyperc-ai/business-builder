"""The trained networks, as files of plain numbers (safetensors). Nothing in them can run, and only files with the digests that config.json
names are used."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent / "weights"
KINDS = {"F16": "<f2", "F32": "<f4"}


def config() -> dict:
    return json.loads((HERE / "config.json").read_text(encoding="utf-8"))


def data(name: str, digest: str) -> bytes:
    out = (HERE / name).read_bytes()
    if hashlib.sha256(out).hexdigest() != digest:
        raise ValueError(f"{name} is not the file this version was made with")
    return out


def tensors(raw: bytes) -> dict[str, np.ndarray]:
    """The arrays of a safetensors file: the length of a JSON header, the header, the numbers."""
    at = 8 + int.from_bytes(raw[:8], "little")
    out = {}
    for name, t in json.loads(raw[8:at]).items():
        if name != "__metadata__":
            lo, hi = t["data_offsets"]
            out[name] = np.frombuffer(raw[at + lo: at + hi], KINDS[t["dtype"]]).reshape(t["shape"])
    return out


def load() -> list:
    """The networks in their order. The model is their average."""
    c, out = config(), []
    raws = [data(name, digest) for name, digest in c["sha256"].items()]
    import torch

    from .model import Config, Kintsugi

    for raw in raws:
        with torch.device("meta"):                     # no memory and no time for numbers that are replaced at once
            m = Kintsugi(Config(**c["config"]))
        m.load_state_dict({k: torch.from_numpy(v.astype(np.float32)) for k, v in tensors(raw).items()}, assign=True)
        out.append(m.eval())
    return out
