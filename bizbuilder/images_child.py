"""What needs a picture decoded (images.py), in a process of its own: a file from somewhere else never meets the app's own memory, and a decoder that fails on it takes only this process with it."""
from __future__ import annotations

import io
import json
import os
import sys
from typing import Any

PIXELS_MAX = 50_000_000
MEMORY_MAX = 1536 * 1024 * 1024
FORMATS = {"PNG": ("png", "image/png"), "JPEG": ("jpg", "image/jpeg"), "MPO": ("jpg", "image/jpeg"),
           "WEBP": ("webp", "image/webp"), "GIF": ("gif", "image/gif"), "AVIF": ("avif", "image/avif"),
           "HEIF": ("heic", "image/heic")}
WHITE_MIN = 250
QUALITY = 92


class Bad(Exception):
    def __init__(self, kind: str, words: str):
        self.kind = kind
        super().__init__(words)


def limit_memory() -> None:
    """A ceiling on what a decoder may take."""
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_MAX, MEMORY_MAX))
    except (ImportError, ValueError, OSError, AttributeError):
        pass


def _open(path: str) -> Any:
    try:
        from PIL import Image
    except ImportError:
        raise Bad("library", "the picture library (Pillow) is not installed here") from None
    Image.MAX_IMAGE_PIXELS = PIXELS_MAX
    Image.init()
    try:
        im = Image.open(path, formats=[f for f in FORMATS if f in Image.OPEN])
    except Exception as e:
        raise Bad("type", f"this is not a picture that can be opened ({type(e).__name__})") from None
    if im.format not in FORMATS:
        raise Bad("type", f"{im.format or 'this kind of file'} is not taken")
    if im.width * im.height > PIXELS_MAX:
        raise Bad("big", f"the picture has more than {PIXELS_MAX // 1_000_000} megapixels")
    if getattr(im, "is_animated", False) and im.format != "MPO":
        raise Bad("moving", "a moving picture is not taken")
    return im


def _seen(im: Any) -> Any:
    """The picture as a person sees it: turned as the camera noted, in RGB or RGBA."""
    from PIL import ImageOps
    im.load()
    try:
        im = ImageOps.exif_transpose(im)
    except Exception:
        pass
    if im.mode in ("RGBA", "LA", "PA") or im.mode == "P" and "transparency" in im.info:
        return im.convert("RGBA")
    if im.mode.startswith("I;16") or im.mode in ("I", "F"):
        im = im.convert("F").point(lambda v: v / 256).convert("L")
    return im.convert("RGB")


def _on_white(im: Any) -> Any:
    from PIL import Image
    if im.mode != "RGBA":
        return im
    out = Image.new("RGB", im.size, (255, 255, 255))
    out.paste(im, mask=im.getchannel("A"))
    return out


def _dhash(im: Any) -> str:
    from PIL import Image
    small = _on_white(im).convert("L").resize((9, 8), Image.Resampling.BOX)
    px = list(small.tobytes())
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = bits << 1 | (px[y * 9 + x] > px[y * 9 + x + 1])
    return f"{bits:016x}"


def look(job: dict) -> dict:
    im = _open(job["path"])
    ext, mime = FORMATS[im.format]
    fmt = im.format
    seen = _seen(im)
    alpha = seen.mode == "RGBA" and seen.getchannel("A").getextrema()[0] < 255
    return {"ok": True, "format": fmt, "ext": ext, "mime": mime, "w": seen.width, "h": seen.height, "alpha": alpha,
            "dhash": _dhash(seen)}


def _write(im: Any, out: str, fmt: str, **kw: Any) -> None:
    im.info = {}
    buf = io.BytesIO()
    im.save(buf, fmt, **kw)
    try:
        with open(out, "wb") as fh:
            fh.write(buf.getvalue())
    except OSError as e:
        raise Bad("write", f"no room to store it: {type(e).__name__}") from None


def thumb(job: dict) -> dict:
    from PIL import Image
    im = _open(job["path"])
    side = int(job.get("side") or 320)
    if im.format == "JPEG":
        im.draft("RGB", (side * 2, side * 2))
    im = _on_white(_seen(im))
    im.thumbnail((side, side), Image.Resampling.LANCZOS)
    _write(im, job["out"], "JPEG", quality=82, optimize=True)
    return {"ok": True, "w": im.width, "h": im.height}


def _white_border(im: Any) -> bool:
    """Every pixel along the edge is white."""
    w, h = im.size
    for box in ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h)):
        if min(lo for lo, _hi in im.crop(box).getextrema()) < WHITE_MIN:
            return False
    return True


def _content(im: Any) -> Any:
    """The box around what is not white (None: nothing is)."""
    from PIL import Image, ImageChops
    diff = ImageChops.difference(im, Image.new("RGB", im.size, (255, 255, 255)))
    return diff.convert("L").point(lambda v: 255 if v > 255 - WHITE_MIN else 0).getbbox()


def _fit(im: Any, w: float, h: float) -> tuple[Any, bool]:
    from PIL import Image
    k = min(w / im.width, h / im.height)
    if k >= 1:
        return im, False
    return im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.Resampling.LANCZOS), True


def prepare(job: dict) -> dict:
    from PIL import Image
    im = _open(job["path"])
    icc = im.info.get("icc_profile") if im.mode in ("RGB", "RGBA", "P") else None
    im = _seen(im)
    alpha = im.mode == "RGBA" and im.getchannel("A").getextrema()[0] < 255
    keep = bool(alpha and job.get("alpha"))
    if not keep:
        im = _on_white(im)
    white = alpha or (im.mode == "RGB" and _white_border(im))
    if job.get("canvas"):
        side, fill = int(job["canvas"]), float(job.get("fill") or 1)
        if job.get("trim") and white and (box := _content(im)):
            im = im.crop(box)
        im, shrunk = _fit(im, side * fill, side * fill)
        square = min(side, max(1, round(max(im.size) / fill)))
        out = Image.new("RGB", (square, square), (255, 255, 255))
        out.paste(im, ((square - im.width) // 2, (square - im.height) // 2))
        im = out
    else:
        w, h = job.get("box") or [job["side"]] * 2
        im, shrunk = _fit(im, w, h)
    kw: dict[str, Any] = {"icc_profile": icc} if icc else {}
    if keep:
        _write(im, job["out"], "PNG", optimize=True, **kw)
    else:
        q, most = int(job.get("quality") or QUALITY), float(job.get("max_mb") or 0) * 1_000_000
        _write(im, job["out"], "JPEG", quality=q, optimize=True, **kw)
        for q in (85, 75, 65) if most else ():
            if os.path.getsize(job["out"]) <= most:
                break
            _write(im, job["out"], "JPEG", quality=q, optimize=True, **kw)
    return {"ok": True, "w": im.width, "h": im.height, "ext": "png" if keep else "jpg", "white": bool(white),
            "shrunk": shrunk, "alpha": bool(alpha)}


def cutout(job: dict) -> dict:
    from PIL import Image, ImageChops, ImageFilter
    im, cut = _open(job["path"]), _seen(_open(job["mask"]))
    icc = im.info.get("icc_profile") if im.mode in ("RGB", "RGBA", "P") else None
    im = _on_white(_seen(im)).convert("RGB")
    if cut.mode != "RGBA" or cut.getchannel("A").getextrema()[0] == 255:
        return {"ok": True, "why": "alpha"}
    if abs(cut.width * im.height - cut.height * im.width) > 0.02 * cut.width * im.height:
        return {"ok": True, "why": "shape"}
    side, fill = int(job.get("side") or 2000), float(job.get("fill") or 0.85)
    im, _shrunk = _fit(im, side, side)
    mask = cut.getchannel("A")
    del cut
    if mask.size != im.size:
        mask = mask.resize(im.size, Image.Resampling.LANCZOS)
    solid = mask.point(lambda v: 255 if v >= 128 else 0)
    box = mask.point(lambda v: 255 if v >= 8 else 0).getbbox()
    if box is None or solid.histogram()[255] < 0.002 * im.width * im.height:
        return {"ok": True, "why": "empty"}
    im, mask = im.crop(box), mask.crop(box)
    square = max(1, min(side, round(max(im.size) / fill)))
    if max(im.size) > square * fill + 1:
        im, _shrunk = _fit(im, square * fill, square * fill)
        mask = mask.resize(im.size, Image.Resampling.LANCZOS)
    x, y = (square - im.width) // 2, (square - im.height) // 2
    out = Image.new("RGB", (square, square), (255, 255, 255))
    if job.get("shadow"):
        low = Image.new("L", (square, square), 0)
        low.paste(mask, (x, min(square - im.height, y + max(1, round(square * 0.012)))))
        low = low.filter(ImageFilter.GaussianBlur(max(1, square * 0.012))).point(lambda v: round(v * 0.3))
        out = ImageChops.subtract(out, Image.merge("RGB", (low, low, low)))
    out.paste(im, (x, y), mask)
    _write(out, job["out"], "JPEG", quality=95, optimize=True, **({"icc_profile": icc} if icc else {}))
    return {"ok": True, "why": "", "w": out.width, "h": out.height}


OPS = {"look": look, "thumb": thumb, "prepare": prepare, "cutout": cutout}


def run(job: dict) -> dict:
    try:
        return OPS[job["op"]](job)
    except Bad as e:
        return {"error": str(e), "kind": e.kind}
    except MemoryError:
        return {"error": "the picture needs more memory than it may take", "kind": "big"}
    except Exception as e:
        return {"error": f"the picture could not be read ({type(e).__name__})", "kind": "read"}


def main() -> None:
    job = json.loads(sys.stdin.read())
    if job.get("lib") and job["lib"] not in sys.path:
        sys.path.append(job["lib"])
    limit_memory()
    out = run(job)
    sys.stdout.write("\n" + json.dumps(out) + "\n")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
