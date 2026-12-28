"""An amount bash took out of an hcb command, put back exactly as it was typed."""
from __future__ import annotations

import re
import sys

LIMIT = 60000
SHELLS = ("bash", "/bin/bash", "/usr/bin/bash")
MARK = "\0"

PARAM = re.compile(r"\$(?:([0-9])|\{([0-9]+)\})")
MARKED = re.compile(MARK + PARAM.pattern)
AMOUNT = re.compile(MARK + r"(\$(?:[0-9]|\{[0-9]+\})(?:[0-9.,]*[0-9])?)")
HCB = re.compile(r"(?:^|[/.])hcb(?:\.py)?$")
NAME = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|[@*#?$!_-])")
BACKTICKS = re.compile(r"`[^`\\]*(?:\\.[^`\\]*)*`", re.S)
ANSI = re.compile(r"\$'[^'\\]*(?:\\.[^'\\]*)*'", re.S)
INSIDE = re.compile(r'[^"\\$`]+')
PLAIN = re.compile(r"[^ \t\n;&|<>()'\"\\$`]+")
MANY = re.compile(r"[*?\[{~]")
ARRAY = re.compile(r"\$@|\$\{@|\[@\]|@\}")
REDIRECT = re.compile(r"<<<|<<-?|<>|<&|<|>>|>&|>\||>")
FUNCTION = re.compile(r"\([ \t]*\)")
LEADS = {"{", "!", "if", "then", "elif", "else", "while", "until", "do", "time", "command", "builtin", "eval"}
ASSIGNED = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")


class _Text:
    """The commands of a shell text, each a list of words."""

    def __init__(self, text: str):
        self.s, self.commands = text, []
        self.read(0, "")

    def read(self, i: int, end: str) -> int:
        s, cmd, word, many, target, bodies = self.s, [], None, False, None, []
        while True:
            c, two = s[i:i + 1], s[i:i + 2]
            if two == "\\\n":
                i += 2
                continue
            process = two in ("<(", ">(")
            if c in " \t\n;&|<>()" and not process:
                if word is not None:
                    text = "".join([p for p in word if p])
                    if target is not None:
                        if target.startswith("<<") and target != "<<<":
                            bodies.append((text, target == "<<-"))
                        target = None
                    elif not (c and c in "<>" and text.isdigit()):
                        cmd.append((word, many, text))
                    word, many = None, False
                if c and c in " \t" or two == "&>":
                    i += 1
                    continue
                if c and c in "<>":
                    target = REDIRECT.match(s, i).group()
                    i += len(target)
                    continue
                if c == "(" and cmd and not s.startswith("=", i - 1) and FUNCTION.match(s, i):
                    raise ValueError("a function: its $1 has a value")
                self.command(cmd)
                cmd = []
                i += 1
                if c == "\n":
                    i, bodies = self.after(i, bodies), []
                if c == end:
                    return i
                if not c:
                    raise ValueError("not closed")
                if c == "(":
                    i = self.read(i, ")")
                continue
            if word is None:
                if c == "#":
                    i = s.find("\n", i)
                    i = len(s) if i < 0 else i
                    continue
                word = []
            if process:
                i = self.read(i + 2, ")")
                word.append(None)
            elif c == "'":
                j = s.index("'", i + 1)
                word.append(s[i + 1:j])
                i = j + 1
            elif c == '"' or two == '$"':
                at, i = i, self.quoted(i + 1 + (c == "$"), word)
                many = many or bool(ARRAY.search(s, at, i))
            elif c == "\\":
                word.append(s[i + 1])
                i += 2
            elif two == "$'":
                i = ANSI.match(s, i).end()
                word.append(None)
            elif c in "$`":
                i, piece = self.expansion(i)
                word.append(piece if piece == "$" else None)
                many = many or piece != "$"
            else:
                m = PLAIN.match(s, i)
                word.append(m.group())
                many = many or bool(MANY.search(m.group()))
                i = m.end()

    def after(self, i: int, bodies: list) -> int:
        """The index after the heredocs' bodies that start at i."""
        for delimiter, tabs in bodies:
            line = None
            while line != delimiter and i < len(self.s):
                j = self.s.find("\n", i)
                j = len(self.s) if j < 0 else j
                line = self.s[i:j].lstrip("\t") if tabs else self.s[i:j]
                i = j + 1
        return i

    def quoted(self, i: int, word: list) -> int:
        s, seg, text, amount = self.s, [], False, False
        while s[i] != '"':
            m = INSIDE.match(s, i)
            if m:
                piece, i = m.group(), m.end()
            elif s[i] == "\\":
                piece = "" if s[i + 1] == "\n" else s[i + 1] if s[i + 1] in '$`"\\' else s[i:i + 2]
                i += 2
            else:
                amount = amount or s[i] == "$" and s[i + 1] in "0123456789"
                i, piece = self.expansion(i)
            seg.append(piece)
            text = text or bool(piece) and piece[0] != MARK
        if not (text and amount):
            seg = [None if p and MARKED.match(p) else p for p in seg]
        word.extend(seg)
        return i + 1

    def expansion(self, i: int) -> tuple:
        s = self.s
        m = PARAM.match(s, i)
        if m:
            return m.end(), MARK + m.group()
        m = NAME.match(s, i)
        if m:
            return m.end(), None
        if s[i] == "`":
            return BACKTICKS.match(s, i).end(), None
        if s.startswith("$((", i):
            depth = 0
            for m in re.compile(r"[()]").finditer(s, i):
                depth += 1 if m.group() == "(" else -1
                if not depth:
                    return m.end(), None
            raise ValueError("not closed")
        if s.startswith("$(", i):
            return self.read(i + 2, ")"), None
        if s.startswith("${", i):
            i += 2
            while s[i] != "}":
                if s[i] in "$`":
                    i = self.expansion(i)[0]
                elif s[i] == '"':
                    i = self.quoted(i + 1, [])
                else:
                    i += 2 if s[i] == "\\" else 1
            return i + 1, None
        return i + 1, "$"

    def command(self, cmd: list) -> None:
        k = 0
        while k < len(cmd) and (cmd[k][2] in LEADS or ASSIGNED.match(cmd[k][2])):
            k += 1
        cmd = cmd[k:]
        first = cmd[0][2] if cmd else ""
        if first == "function" or first == "set" and _gives_parameters([w[2] for w in cmd[1:]]):
            raise ValueError("$1 has a value")
        self.commands.append(cmd)


def _gives_parameters(words: list) -> bool:
    while words:
        if words[0] in ("-", "--"):
            return len(words) > 1
        if words[0][:1] not in ("-", "+"):
            return True
        words = words[2:] if words[0].endswith("o") else words[1:]
    return False


def _fit(pieces: list, arg: str, shell: str) -> str | None:
    """`arg` with the parameters its word was typed with, MARKs kept; None when bash makes something else of it."""
    typed = [[]]
    for p in pieces:
        if p is None:
            typed.append([])
        else:
            typed[-1].append(p)
    typed = ["".join(t) for t in typed]
    came = [MARKED.sub(lambda m: "" if int(m.group(1) or m.group(2)) else shell, t) for t in typed]
    if len(came) == 1:
        return typed[0] if arg == came[0] else None
    start, stop = len(came[0]), len(arg) - len(came[-1])
    if start > stop or not arg.startswith(came[0]) or not arg.endswith(came[-1]):
        return None
    first, at = [], start
    for t in came[1:-1]:
        at = arg.find(t, at, stop)
        if at < 0:
            return None
        first.append(at)
        at += len(t)
    last, at = [], stop
    for t in reversed(came[1:-1]):
        at = arg.rfind(t, start, at)
        last.append(at)
    out, at = [typed[0]], start
    for t, c, f, z in zip(typed[1:-1], came[1:-1], first, reversed(last)):
        out += [arg[at:f], t if f == z else c]
        at = f + len(c)
    return "".join(out + [arg[at:stop], typed[-1]])


def _line(words: list, args: list, shell: str, most: int) -> list | None:
    """`args` as `words` typed them; None when bash makes something else of the words."""
    n, extra = len(words), len(args) - len(words)
    loose = [k for k, w in enumerate(words) if w[1]]
    lo, hi = (loose[0], loose[-1]) if loose else (n, n - 1)
    if extra and not loose or hi + extra < lo - 1:
        return None
    out, between = list(args), range(lo, hi + extra + 1)
    for k, (pieces, many, _) in enumerate(words):
        if many:
            continue
        places = (k if k < lo else k + extra,)
        if lo < k < hi:
            places = between
            if (hi - lo) * len(between) > most:
                continue
        fits = [(j, x) for j in places if (x := _fit(pieces, args[j], shell)) is not None]
        if not fits:
            return None
        if len(fits) == 1:
            j, out[j] = fits[0]
    return out


def put_back(args: list, text: str) -> list:
    """`args` (of `hcb`) with the amounts the shell took out of them, `text` its command as typed."""
    if len(text) >= LIMIT or not PARAM.search(text):
        return args
    found, shells = [], SHELLS if re.search(r"\$\{?0", text) else SHELLS[:1]
    commands = _Text(text).commands
    most = 20000 // len(commands)
    for cmd in commands:
        starts = [k for k, w in enumerate(cmd) if "hcb" in w[2] and HCB.search(w[2])]
        if not starts and cmd and None in cmd[0][0]:
            starts = [0]
        for k in starts[:8]:
            lines = [x for x in (_line(cmd[k + 1:], args, shell, most) for shell in shells) if x is not None]
            for x in lines:
                if x not in found:
                    found.append(x)
            if lines:
                break
    if len(found) != 1:
        return args
    cut = len(args)
    if args[:2] == ["ram", "run"]:
        cut = args.index("--") if "--" in args else 0
    line = found[0][:cut] + args[cut:]
    amounts = list(dict.fromkeys(a for arg in line for a in AMOUNT.findall(arg)))
    if amounts and sys.stderr is not None:
        said = ", ".join(f'"{a}"' for a in amounts[:3]) + (", …" if amounts[3:] else "")
        print(f"hcb: put back amounts the shell had removed ({said}): use 'single quotes' for text with $",
              file=sys.stderr)
    return [a.replace(MARK, "") for a in line]
