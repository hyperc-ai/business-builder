"""What a program file says about itself: ELF, Mach-O and PE headers, read with the standard library.

The bundle is built on Linux for three systems, so `otool`, `lipo`, `dumpbin` and `ldd` are not there to ask. Only what
the build decides on is read: the processor, the libraries a file needs, the oldest system it runs on, and on macOS who
signed it and with which entitlements."""
from __future__ import annotations

import hashlib
import pathlib
import struct

X64, ARM64 = "x64", "arm64"
_ELF_CPU = {62: X64, 183: ARM64}
_PE_CPU = {0x8664: X64, 0xAA64: ARM64}
_MACHO_CPU = {0x01000007: X64, 0x0100000C: ARM64}
_FAT, _FAT64, _MACHO = 0xCAFEBABE, 0xCAFEBABF, 0xFEEDFACF


def read(path: pathlib.Path) -> dict | None:
    """The file's header facts with a `format` of elf, macho or pe; None for anything else."""
    with open(path, "rb") as f:
        head = f.read(4)
        if len(head) < 4:
            return None
        if head == b"\x7fELF":
            f.seek(0)
            return elf(f.read())
        if head[:2] == b"MZ":
            f.seek(0)
            return pe(f.read())
        big, little = struct.unpack(">I", head)[0], struct.unpack("<I", head)[0]
        if little == _MACHO:
            f.seek(0)
            return macho(f.read())
        if big in (_FAT, _FAT64):
            f.seek(0)
            data = f.read()
            slices = fat_slices(data)
            if slices is None:               # a Java class file starts with the same four bytes
                return None
            return {"format": "macho", "fat": True, "cpus": sorted(slices)}
    return None


def _cstr(data: bytes, at: int) -> str:
    return data[at:data.index(b"\0", at)].decode("utf-8", "replace")


# ---- ELF

def elf(data: bytes) -> dict:
    """{cpu, needed, runpath, soname, glibc}: `glibc` is the newest GLIBC_x.y version the file asks for."""
    out: dict = {"format": "elf", "cpu": None, "needed": [], "runpath": [], "soname": None, "glibc": None}
    if data[4] != 2 or data[5] != 1:         # 64-bit, little endian: the only kind the targets run
        return out
    out["cpu"] = _ELF_CPU.get(struct.unpack_from("<H", data, 18)[0])
    phoff, = struct.unpack_from("<Q", data, 32)
    phentsize, phnum = struct.unpack_from("<HH", data, 54)
    loads, dynamic = [], None
    for i in range(phnum):
        kind, _, off, vaddr, _, size = struct.unpack_from("<IIQQQQ", data, phoff + i * phentsize)
        if kind == 1:
            loads.append((vaddr, off, size))
        elif kind == 2:
            dynamic = (off, size)
    if dynamic is None:
        return out

    def at(vaddr: int) -> int:
        for start, off, size in loads:
            if start <= vaddr < start + size:
                return off + vaddr - start
        return vaddr

    tags: list[tuple[int, int]] = []
    for pos in range(dynamic[0], dynamic[0] + dynamic[1], 16):
        tag, value = struct.unpack_from("<QQ", data, pos)
        if tag == 0:
            break
        tags.append((tag, value))
    one = dict(tags)
    if 5 not in one:                         # DT_STRTAB
        return out
    text = at(one[5])
    out["needed"] = [_cstr(data, text + v) for t, v in tags if t == 1]
    out["runpath"] = [p for t, v in tags if t in (15, 29) for p in _cstr(data, text + v).split(":") if p]
    if 14 in one:
        out["soname"] = _cstr(data, text + one[14])
    newest: tuple[int, ...] = ()
    if 0x6FFFFFFE in one:                    # DT_VERNEED: the symbol versions the file asks for
        pos = at(one[0x6FFFFFFE])
        for _ in range(one.get(0x6FFFFFFF, 0)):
            _, count, _, aux, following = struct.unpack_from("<HHIII", data, pos)
            entry = pos + aux
            for _ in range(count):
                _, _, _, name, more = struct.unpack_from("<IHHII", data, entry)
                word = _cstr(data, text + name)
                if word.startswith("GLIBC_") and word[6:7].isdigit():
                    newest = max(newest, tuple(int(n) for n in word[6:].split(".")))
                entry += more
            pos += following
    out["glibc"] = ".".join(map(str, newest)) or None
    return out


# ---- PE

def pe(data: bytes) -> dict:
    """{cpu, needed}: `needed` holds the DLL names of the import and the delay-import table, in lower case."""
    out: dict = {"format": "pe", "cpu": None, "needed": []}
    start, = struct.unpack_from("<I", data, 60)
    if data[start:start + 4] != b"PE\0\0":
        return out
    machine, sections = struct.unpack_from("<HH", data, start + 4)
    out["cpu"] = _PE_CPU.get(machine)
    optional_size, = struct.unpack_from("<H", data, start + 20)
    opt = start + 24
    if struct.unpack_from("<H", data, opt)[0] != 0x20B:
        return out
    table = opt + optional_size
    parts = []
    for i in range(sections):
        size, vaddr, raw_size, raw = struct.unpack_from("<IIII", data, table + i * 40 + 8)
        parts.append((vaddr, max(size, raw_size), raw))

    def at(rva: int) -> int | None:
        for vaddr, size, raw in parts:
            if vaddr <= rva < vaddr + size:
                return raw + rva - vaddr
        return None

    names = []
    for index, step, name_at in ((1, 20, 12), (13, 32, 4)):
        rva, = struct.unpack_from("<I", data, opt + 112 + index * 8)
        pos = at(rva) if rva else None
        while pos is not None:
            name, = struct.unpack_from("<I", data, pos + name_at)
            where = at(name) if name else None
            if where is None:
                break
            names.append(_cstr(data, where).lower())
            pos += step
    out["needed"] = sorted(set(names))
    return out


# ---- Mach-O

def fat_slices(data: bytes) -> dict[str, tuple[int, int]] | None:
    """{cpu: (offset, size)} of a universal file; None when it is not one."""
    magic, count = struct.unpack_from(">II", data, 0)
    if magic not in (_FAT, _FAT64) or not 0 < count < 20:
        return None
    out = {}
    for i in range(count):
        if magic == _FAT:
            cpu, _, off, size, _ = struct.unpack_from(">IIIII", data, 8 + i * 20)
        else:
            cpu, _, off, size, _, _ = struct.unpack_from(">IIQQII", data, 8 + i * 32)
        out[_MACHO_CPU.get(cpu, hex(cpu))] = (off, size)
    return out


def thin(data: bytes, cpu: str) -> bytes | None:
    """The one processor's part of a universal file. Its signature stays good: each part carries its own."""
    slices = fat_slices(data)
    if not slices or cpu not in slices:
        return None
    off, size = slices[cpu]
    return data[off:off + size]


_FILETYPE = {2: "executable", 6: "library", 8: "bundle"}
_DYLIB_COMMANDS = {0xC: "load", 0x80000018: "weak", 0x8000001F: "reexport", 0x80000023: "upward", 0x20: "lazy"}


def macho(data: bytes) -> dict:
    """{cpu, type, id, needed, rpath, minos, signature}. `signature`: None, or what _signature() says of it."""
    _, cpu, _, filetype, count, _, _, _ = struct.unpack_from("<IIIIIIII", data, 0)
    out: dict = {"format": "macho", "fat": False, "cpu": _MACHO_CPU.get(cpu), "cpus": [_MACHO_CPU.get(cpu, hex(cpu))],
                 "type": _FILETYPE.get(filetype, str(filetype)), "id": None, "needed": [], "rpath": [],
                 "minos": None, "signature": None}
    pos = 32
    for _ in range(count):
        cmd, size = struct.unpack_from("<II", data, pos)
        body = data[pos:pos + size]
        if cmd in _DYLIB_COMMANDS or cmd == 0xD:
            name = _cstr(body + b"\0", struct.unpack_from("<I", body, 8)[0])
            if cmd == 0xD:
                out["id"] = name
            else:
                out["needed"].append(name)
        elif cmd == 0x8000001C:
            out["rpath"].append(_cstr(body + b"\0", struct.unpack_from("<I", body, 8)[0]))
        elif cmd == 0x32 or cmd == 0x24:     # LC_BUILD_VERSION, LC_VERSION_MIN_MACOSX
            version, = struct.unpack_from("<I", body, 12 if cmd == 0x32 else 8)
            out["minos"] = f"{version >> 16}.{version >> 8 & 0xFF}"
        elif cmd == 0x1D:                    # LC_CODE_SIGNATURE
            off, length = struct.unpack_from("<II", body, 8)
            out["signature"] = _signature(data[off:off + length], data)
        pos += size
    return out


def _signature(blob: bytes, data: bytes) -> dict | None:
    """{team, adhoc, runtime, entitlements, intact}. `intact`: the hashes in the signature are those of the file. Apple's
    processors kill a program whose are not. Who signed it is not proved here."""
    if len(blob) < 12 or struct.unpack_from(">I", blob, 0)[0] != 0xFADE0CC0:
        return None
    out = {"team": None, "adhoc": False, "runtime": False, "entitlements": None, "intact": False}
    for i in range(struct.unpack_from(">I", blob, 8)[0]):
        kind, off = struct.unpack_from(">II", blob, 12 + i * 8)
        magic, length = struct.unpack_from(">II", blob, off)
        part = blob[off:off + length]
        if kind == 0 and magic == 0xFADE0C02:
            version, flags = struct.unpack_from(">II", part, 8)
            out["adhoc"], out["runtime"] = bool(flags & 0x2), bool(flags & 0x10000)
            out["intact"] = _pages_match(part, version, data)
            if version >= 0x20200:
                team, = struct.unpack_from(">I", part, 48)
                if team:
                    out["team"] = _cstr(part, team)
        elif kind == 5 and magic == 0xFADE7171:
            out["entitlements"] = part[8:].decode("utf-8", "replace")
    return out


def _pages_match(directory: bytes, version: int, data: bytes) -> bool:
    """The code directory's hash of every page of the file, made again and compared."""
    at, _, _, pages, limit = struct.unpack_from(">IIIII", directory, 16)
    size, method, _, shift = struct.unpack_from(">BBBB", directory, 36)
    if version >= 0x20300:
        limit = struct.unpack_from(">Q", directory, 56)[0] or limit
    make = {1: hashlib.sha1, 2: hashlib.sha256}.get(method)
    if make is None or limit > len(data):
        return False
    step = 1 << shift if shift else limit
    if pages != (limit + step - 1) // step:
        return False
    view = memoryview(data)
    return all(make(view[n * step:min((n + 1) * step, limit)]).digest() == directory[at + n * size:at + (n + 1) * size]
               for n in range(pages))
