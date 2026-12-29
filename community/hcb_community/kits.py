"""The grouping tool that a business gets (its tools/hcb_grouping.py), without a fault of the app's own copy.

It puts a menu's number behind each line with `.map(...) + "text"`. On a table without rows pandas keeps the column's
number type there, and the tool ends with "operation 'add' not supported": a robot that groups a menu nothing fell into
could not go on. Here the text is made text first, for tables with rows it is the same. The app's file stays as it is, and
once the app has the fix itself nothing is changed any more: what `mend` looks for is gone."""
from __future__ import annotations

import logging
import os
import pathlib
import re
import tempfile

from . import shared

FOLDER = "kits"                                       # below the app's home; robots may read it (isolation.HOME_RO)
# a column turned into text that is joined to other text, before it or after it; `parts` are three such columns (_key_lines)
_JOINED = re.compile(r"""(?:(?<=\+ )\w+(?:\["\w+"\])?\.map\(_(?:menu_|num)text\)|\w+\["\w+"\]\.map\(_menu_text\)(?= \+ )"""
                     r"""|\bparts\[\d\](?= \+ "\\x1f"|\)\.tolist))(?!\.astype)""")


def mend(text: str) -> str:
    return _JOINED.sub(lambda m: m[0] + ".astype(str)", text)


def grouping(app: pathlib.Path) -> pathlib.Path:
    """The file the app hands out and runs itself: a mended copy, or the app's own when there is nothing to mend."""
    try:
        text = app.read_bytes().decode("utf-8")
        data = mend(text).encode("utf-8")
        if data == text.encode("utf-8"):
            return app
        to = shared.home() / FOLDER / app.name
        if to.is_symlink() or not to.is_file() or to.read_bytes() != data:       # (its date tells the app that it changed)
            to.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=to.parent, prefix=f".{to.name}.")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, to)
        return to
    except OSError as e:
        logging.getLogger(__name__).warning("the mended grouping tool could not be written, the app's own is used: %s", e)
        return app
