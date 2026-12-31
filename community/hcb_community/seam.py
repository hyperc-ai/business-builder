"""One seam: a place of the hosted app that this edition changes, what it was written against, and what goes there instead."""
from __future__ import annotations

import importlib
import inspect
import re
import types
from dataclasses import dataclass
from typing import Any, Callable


class SeamError(Exception):
    """The app is not the one this edition was written against. `names`: the seams that do not fit."""

    def __init__(self, problems: list[str]):
        super().__init__("This version of the community edition does not fit this version of Business Builder: "
                         + "; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Seam:
    where: str                                        # "module.attribute" or "module.Class.method" under bizbuilder
                                                      # (Playwright: the full name);
                                                      # "module.table[key].attribute" for an entry of a table
    like: Any                                         # a function's parameters "a, b, *, c", or a type, or a check
    make: Callable[[Any], Any]                        # the original -> what takes its place
    why: str

    def find(self) -> tuple[Any, str]:
        mod, _, attr = self.where.rpartition(".")
        if mod.startswith("playwright."):
            m, _, cls = mod.rpartition(".")
            return getattr(importlib.import_module(m), cls), attr
        entry = re.fullmatch(r"(.+)\.(\w+)\[(\w+)\]", mod)
        if entry:
            return getattr(importlib.import_module(f"bizbuilder.{entry[1]}"), entry[2])[entry[3]], attr
        m, _, cls = mod.rpartition(".")
        if cls[:1].isupper():
            return getattr(importlib.import_module(f"bizbuilder.{m}"), cls), attr
        return importlib.import_module(f"bizbuilder.{mod}"), attr

    def problem(self) -> str | None:
        try:
            owner, attr = self.find()
            now = getattr(owner, attr)
        except Exception as e:  # noqa: BLE001 - whatever keeps it from being found is the answer
            return f"{self.where} is not there ({type(e).__name__}: {e})"
        if isinstance(self.like, str):
            got = parameters(now)
            return None if got == self.like else f"{self.where} takes ({got}), not ({self.like})"
        if isinstance(self.like, type):
            return None if isinstance(now, self.like) else f"{self.where} is a {type(now).__name__}"
        said = self.like(now)
        return f"{self.where} {said}" if said else None


def parameters(fn: Any) -> str:
    """A function's parameters by name and kind, without types and defaults ("run, launch", "op, args, *, shell")."""
    if not callable(fn):
        return f"not a function: {type(fn).__name__}"
    out, star = [], False
    for p in inspect.signature(fn).parameters.values():
        if p.kind is p.VAR_POSITIONAL:
            star = True
            out.append("*" + p.name)
        elif p.kind is p.VAR_KEYWORD:
            out.append("**" + p.name)
        else:
            if p.kind is p.KEYWORD_ONLY and not star:
                star = True
                out.append("*")
            out.append(p.name)
    return ", ".join(out)


class Instead(types.SimpleNamespace):
    """A module as one other module sees it: a few names of ours, everything else the module's own."""

    def __init__(self, module: Any, **mine: Any):
        super().__init__(**mine)
        self.__dict__["_module"] = module

    def __getattr__(self, name: str) -> Any:
        return getattr(self.__dict__["_module"], name)


def keep(now: Any) -> Any:
    """For a name that is only looked at: a seam calls or reads it."""
    return now
