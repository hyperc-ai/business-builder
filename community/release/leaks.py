"""What must not reach the public repository or an installer, and how to find it in text and in binary files.

Four kinds:
- `name`: names that HyperC looks for before a release. That list is not in the public repository; a scan started there says
  that this part did not run.
- `place`: private addresses, home directories, internal work notes. General patterns, below.
- `secret`: strings shaped like a key or a token. General patterns, below.
- `note`: a sign of a story about one real business or day, in the texts and tables of the app. The export alone looks for
  these.

Each hit is reported as file, line, kind and rule. The found text is shown only with `show=True`: a report of a leak
must not become one.

    python community/release/leaks.py

looks through every file that git holds here. It is the check of the public repository, where the private list is missing."""
from __future__ import annotations

import dataclasses
import fnmatch
import pathlib
import re
import subprocess
import sys
import tomllib

PRIVATE = pathlib.Path(__file__).with_name("private") / "names.toml"

SECRETS = {
    "openai-like key": r"(?<![\w-])sk-(?!ecdsa-|ssh-|[\w-]*(?:fake|0{8}))(?:proj-|ant-|or-)?(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{24,}",
    "HyperC key": r"(?<![\w-])(?:test|profit|free)-(?=[A-Za-z]*\d)[A-Za-z0-9]{24,}(?![\w-])",
    "x.ai key": r"(?<![\w-])xai-[A-Za-z0-9_-]{24,}",
    "stripe key": r"(?<!\w)[sr]k_(?:live|test)_[A-Za-z0-9]{16,}",
    "stripe webhook secret": r"(?<!\w)whsec_[A-Za-z0-9]{20,}",
    "aws key id": r"(?<!\w)(?:AKIA|ASIA)[0-9A-Z]{16}(?!\w)",
    "github token": r"(?<!\w)(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,})",
    "slack token": r"(?<!\w)xox[baprs]-[A-Za-z0-9-]{10,}",
    "google key": r"(?<!\w)AIza[\w-]{35}(?![\w-])",
    "npm token": r"(?<!\w)npm_[A-Za-z0-9]{36}(?!\w)",
    "pypi token": r"(?<!\w)pypi-AgEI[\w-]{20,}",
    "signed token": r"(?<!\w)eyJ[\w-]{16,}\.eyJ[\w-]{16,}\.[\w-]{16,}",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:\\n|\s)+[A-Za-z0-9+/=]{40,}",
    "workspace link": r"/s/(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{24,}",
    "password in an address": r"\b[a-z][a-z0-9+.-]*://[^\s/:@'\"<>{}$%*]{1,64}:(?!pass|secret|token|xxx|\*)[^\s/@'\"<>{}$%*]{6,}"
                              r"@(?!example\.|localhost|127\.)[\w.-]+\.\w",
}
# By chance or as an example these stand in other people's libraries too: looked for in our own text only.
OURS_ONLY = ("workspace link", "password in an address")
PLACES = {
    "private address": r"(?<![\d.])(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}"
                       r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})(?![\d.])",
    "home directory": r"(?<![\w.])/(?:home|Users)/(?!(?:you|me|user|username|member|runner|builder|name|someone"
                      r"|alice|bob|test|x|u|m|a)\b)[a-z][\w.-]*",
    "HyperC person's address": r"\b(?!support@|security@|conduct@|builder@)[\w.+-]+@hyperc\.com\b",
    "internal work note": r"\blive\b[^.\n]{0,40}(?:\b20\d\d-\d\d-\d\d|\b1[0-2]-[0-3]\d\b|#\d+)",
}
# In a comment only: the day something was found or decided is a work diary, with or without its year. A quoted date or a
# time stamp is an example.
DIARY = (r"(?<![\"“'`\w])20(?:25|26|27)-\d\d-\d\d\b(?!T|[\"”'`])"
         r"|(?<![\"“'`\w.-])(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?![\w-]|[\"”'`])")
STORY = "a story of one business or day"
STORIES = re.compile(r"(?<![\"'`\w:/.-])20(?:25|26|27)-\d\d-\d\d\b(?![T\"'`])|\blive\b[^.\n]{0,40}\b20\d\d-|\bw\d{1,3}\b"
                     r"|\b(?:the )?owner(?:'s)? (?:decision|decided|asked|said|ask)|\b(?:settled|decided) (?:at testing )?by (?:the lead|a judge)"
                     r"|\bPR #?\d+", re.I)


@dataclasses.dataclass(frozen=True)
class Hit:
    file: str
    line: int                       # 0: a binary file
    kind: str
    rule: str
    text: str

    def words(self, show=False) -> str:
        at = f"{self.file}:{self.line}" if self.line else self.file
        return f"{at}: {self.kind} ({self.rule})" + (f": {self.text!r}" if show else "")


def private(path: pathlib.Path = PRIVATE) -> dict:
    """The private list, or empty lists when this is the public tree."""
    if not path.exists():
        return {"missing": True}
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _any(words, flags=re.I) -> re.Pattern | None:
    return re.compile(r"(?<![\w])(?:" + "|".join(words) + r")(?![\w])", flags) if words else None


class Rules:
    """The compiled patterns. `ours`: all of them, for text HyperC wrote. `foreign`: only what is distinctive enough to be
    looked for in other people's libraries, where a private address or a short name proves nothing."""

    def __init__(self, lists: dict | None = None):
        lists = private() if lists is None else lists
        self.complete = not lists.get("missing")
        names = lists.get("names", [])
        short = lists.get("short_names", [])
        self.name = _any(names)
        self.short = _any(short)
        # venues a member trades on: fine in the code and in an example, a story about that member in a comment
        told = lists.get("comment_names", [])
        self.told = re.compile("|".join([DIARY] + ([r"(?<![\w-])(?:" + "|".join(told) + r")(?![\w-])"] if told else [])))
        self.places = {k: re.compile(v, re.I if k == "internal work note" else 0) for k, v in PLACES.items()}
        self.secrets = {k: re.compile(v) for k, v in SECRETS.items()}
        self.allow = [(a["file"], a["text"], r) for a in lists.get("allow", []) for r in a["rules"]] + ALLOW
        self.foreign_bytes = [("name", "a private name", re.compile(self.name.pattern.encode(), re.I))] if self.name else []
        self.foreign_bytes += [("secret", k, re.compile(v.encode())) for k, v in SECRETS.items()
                               if k not in OURS_ONLY]

    def identity(self, text: str) -> bool:
        """Whether a piece of a comment names a member, a person, a machine or an internal event (redact.py)."""
        return bool(self.told.search(text)) or next(self._identity(text), None) is not None

    def _identity(self, text):
        for rule, rx in (("a private name", self.name), ("a short private name", self.short)):
            for m in rx.finditer(text) if rx else ():
                yield "name", rule, m
        for rule, rx in self.places.items():
            for m in rx.finditer(text):
                yield "place", rule, m

    def allowed(self, file: str, text: str, rule: str) -> bool:
        """`file` may lie anywhere: an installer holds the app's files under python/lib/…/site-packages."""
        return any(rule == r and text.startswith(t) and (fnmatch.fnmatch(file, f) or fnmatch.fnmatch(file, "*/" + f))
                   for f, t, r in self.allow)

    def scan_text(self, file: str, text: str) -> list[Hit]:
        """Every hit in a file of our own."""
        found = list(self._identity(text))
        found += [("secret", rule, m) for rule, rx in self.secrets.items() for m in rx.finditer(text)]
        return sorted({Hit(file, text.count("\n", 0, m.start()) + 1, kind, rule, m.group(0)[:80])
                       for kind, rule, m in found if not self.allowed(file, m.group(0), rule)},
                      key=lambda h: (h.line, h.rule))

    def scan_prose(self, file: str, text: str) -> list[Hit]:
        """Signs of a story about one real business or day, in the texts, tables and settings that go out as they are."""
        return [h for h in (Hit(file, text.count("\n", 0, m.start()) + 1, "note", STORY, m.group(0)[:80])
                            for m in STORIES.finditer(text)) if not self.allowed(file, h.text, STORY)]

    def scan_bytes(self, file: str, data: bytes) -> list[Hit]:
        """Hits in a binary or foreign file."""
        out = {}
        for kind, rule, rx in self.foreign_bytes:
            for m in rx.finditer(data):
                text = m.group(0)[:80].decode("latin-1")
                if not self.allowed(file, text, rule):
                    out.setdefault((rule, text), Hit(file, 0, kind, rule, text))
        return list(out.values())


# Known texts that only look like a leak: (where, how the found text begins, the rule).
ALLOW: list[tuple[str, str, str]] = [
    ("tests/*", "", "private address"),                                 # examples; HyperC's own are private names
    ("community/*tests/*", "", "private address"),
    ("community/tests/test_release_*.py", "", "internal work note"),
    ("bizbuilder/config.py", "10.11.0.", "private address"),            # defaults that a hosted workspace alone uses
    ("bizbuilder/group_vault.py", "10.11.0.", "private address"),
    ("bizbuilder/data/kits/t5market/t5market-reference.md", "2026-", STORY),   # HyperC's own market: the day of a fact
    ("bizbuilder/data/markets.public.json", "2026-", STORY),            # the same
    ("bizbuilder/agent_skills/process.md", "2026-12-01", STORY),        # an example
    ("bizbuilder/bizproc_money.py", "2026-12-31", STORY),               # examples, all of these
    ("bizbuilder/bot/jobs.py", "2026-12-31", STORY),
    ("bizbuilder/schedule.py", "2026-10-05", STORY),
    ("bizbuilder/schedule.py", "2026-11-26", STORY),
    ("bizbuilder/agent_skills/user-services.md", "2027-05-21", STORY),  # what members are told
    ("bizbuilder/static/bot/icon.svg", "", STORY),                      # coordinates
    ("bizbuilder/static/feedback/html2canvas*", "", STORY),             # other people's
]


def main() -> int:
    root = pathlib.Path(__file__).resolve().parents[2]
    held = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], check=True, capture_output=True, text=True).stdout
    rules, hits = Rules(), []
    names = [n for n in held.split("\0") if n and (root / n).is_file()]
    for name in names:
        data = (root / name).read_bytes()
        hits += rules.scan_bytes(name, data) if b"\0" in data[:8192] else rules.scan_text(name, data.decode("utf-8", "replace"))
    print("\n".join(h.words() for h in hits))
    print(f"{len(names)} files, {len(hits)} findings" + ("" if rules.complete else ". The private names are not looked for here"))
    return 1 if hits or not names else 0


if __name__ == "__main__":
    sys.exit(main())
