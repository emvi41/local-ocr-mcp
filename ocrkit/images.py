"""Image files without third-party libraries: PNG write, size probes, PDF image streams to files.

Only what OCR needs. A PDF image stream is written as the engine can read it:
  FlateDecode/LZW/RunLength/none -> PNG (gray, RGB or palette at the stream's own bit depth)
  CCITTFaxDecode (Group 4)       -> PNG 1-bit, decoded by pdfminer's pure-Python decoder
  DCTDecode                      -> .jpg, bytes as stored
  JPXDecode, JBIG2Decode         -> not written; reported as unsupported
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def write_png(path, width: int, height: int, rows: bytes, color_type: int = 0, bit_depth: int = 8,
              palette: bytes | None = None) -> Path:
    """rows: packed samples, each row padded to a whole byte (the PDF layout). color_type 0 gray, 2 RGB, 3 palette."""
    channels = {0: 1, 2: 3, 3: 1}[color_type]
    stride = (width * channels * bit_depth + 7) // 8
    if len(rows) < stride * height:
        rows = rows + b"\xff" * (stride * height - len(rows))
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw += rows[y * stride:(y + 1) * stride]
    out = PNG_SIG + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, 0))
    if color_type == 3:
        out += _chunk(b"PLTE", palette or b"")
    out += _chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + _chunk(b"IEND", b"")
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(out)
    return p


def image_size(path) -> tuple[int, int]:
    """(width, height) of a PNG, JPEG or TIFF file from its header."""
    with open(path, "rb") as f:
        head = f.read(32)
        if head.startswith(PNG_SIG):
            return struct.unpack(">II", head[16:24])
        if head[:2] == b"\xff\xd8":
            f.seek(2)
            while True:
                marker = f.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    break
                if marker[1] in (0xD8, 0x01) or 0xD0 <= marker[1] <= 0xD7:
                    continue
                (seglen,) = struct.unpack(">H", f.read(2))
                if marker[1] in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    _, h, w = struct.unpack(">BHH", f.read(5))
                    return w, h
                f.seek(seglen - 2, 1)
            raise ValueError(f"JPEG 크기를 읽지 못함: {path}")
        if head[:4] in (b"II*\x00", b"MM\x00*"):
            return _tiff_size(path)
    raise ValueError(f"알 수 없는 그림 형식: {path}")


def _tiff_size(path) -> tuple[int, int]:
    data = Path(path).read_bytes()
    e = "<" if data[:2] == b"II" else ">"
    (off,) = struct.unpack(e + "I", data[4:8])
    (n,) = struct.unpack(e + "H", data[off:off + 2])
    w = h = None
    for i in range(n):
        tag, typ, cnt, val = struct.unpack(e + "HHI4s", data[off + 2 + 12 * i: off + 14 + 12 * i])
        v = struct.unpack(e + ("H" if typ == 3 else "I"), val[:2] if typ == 3 else val)[0]
        if tag == 256:
            w = v
        elif tag == 257:
            h = v
    if w is None or h is None:
        raise ValueError("TIFF 크기 없음")
    return w, h


# ---------------------------------------------------------------- PDF image streams

def _name(x) -> str:
    return getattr(x, "name", str(x)).lstrip("/")


def _resolve(x):
    from pdfminer.pdftypes import resolve1
    return resolve1(x)


def _colorspace(cs):
    """Return (kind, info): kind gray|rgb|cmyk|indexed|sep|unknown."""
    cs = _resolve(cs)
    if isinstance(cs, list) and len(cs) == 1:
        cs = _resolve(cs[0])
    if cs is None:
        return "gray", None
    if not isinstance(cs, list):
        n = _name(cs)
        return {"DeviceGray": "gray", "CalGray": "gray", "G": "gray", "DeviceRGB": "rgb", "CalRGB": "rgb",
                "RGB": "rgb", "DeviceCMYK": "cmyk", "CMYK": "cmyk"}.get(n, "unknown"), n
    head = _name(_resolve(cs[0]))
    if head == "ICCBased":
        stream = _resolve(cs[1])
        n = _resolve(stream.attrs.get("N", 3)) if hasattr(stream, "attrs") else 3
        return {1: "gray", 3: "rgb", 4: "cmyk"}.get(int(n), "unknown"), f"ICCBased N={n}"
    if head in ("CalGray",):
        return "gray", head
    if head in ("CalRGB",):
        return "rgb", head
    if head in ("Indexed", "I"):
        base_kind, _ = _colorspace(cs[1])
        hival = int(_resolve(cs[2]))
        lookup = _resolve(cs[3])
        if hasattr(lookup, "get_data"):
            lookup = lookup.get_data()
        if isinstance(lookup, str):
            lookup = lookup.encode("latin-1")
        return "indexed", (base_kind, hival, bytes(lookup))
    if head in ("Separation", "DeviceN"):
        return "sep", head
    return "unknown", head


def _cmyk_to_rgb(data: bytes) -> bytes:
    out = bytearray(len(data) // 4 * 3)
    j = 0
    for i in range(0, len(data) - 3, 4):
        c, m, y, k = data[i], data[i + 1], data[i + 2], data[i + 3]
        out[j] = 255 - min(255, c + k)
        out[j + 1] = 255 - min(255, m + k)
        out[j + 2] = 255 - min(255, y + k)
        j += 3
    return bytes(out)


def _palette_rgb(base_kind: str, hival: int, lookup: bytes) -> bytes:
    n = hival + 1
    if base_kind == "rgb":
        pal = lookup[:3 * n]
    elif base_kind == "gray":
        pal = b"".join(bytes((v, v, v)) for v in lookup[:n])
    elif base_kind == "cmyk":
        pal = _cmyk_to_rgb(lookup[:4 * n])
    else:
        raise ValueError(f"지원하지 않는 Indexed 기반 색공간: {base_kind}")
    return pal.ljust(3 * n, b"\x00")


def save_pdf_image(ltimage, out_base) -> dict:
    """Write one pdfminer LTImage as a file the OCR engines can read. Returns {path, format} or {unsupported}."""
    stream = ltimage.stream
    filters = [_name(f) for f, _ in stream.get_filters()]
    w, h = (int(v) for v in ltimage.srcsize)
    bits = int(ltimage.bits or 8)
    out_base = Path(out_base)
    if any(f in ("JPXDecode", "JBIG2Decode") for f in filters):
        return {"unsupported": "+".join(filters)}
    if filters and filters[-1] in ("DCTDecode", "DCT"):
        data = stream.get_data()
        p = out_base.with_suffix(".jpg")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        kind, _ = _colorspace(stream.attrs.get("ColorSpace"))
        return {"path": str(p), "format": "jpeg", "note": "CMYK JPEG: 엔진에 따라 색이 뒤집힐 수 있음" if kind == "cmyk" else None}
    data = stream.get_data()
    decode = _resolve(stream.attrs.get("Decode") or stream.attrs.get("D"))
    invert = isinstance(decode, list) and len(decode) >= 2 and float(_resolve(decode[0])) > float(_resolve(decode[1]))
    if ltimage.imagemask or filters[-1:] in (["CCITTFaxDecode"], ["CCF"]):
        if invert:
            data = bytes(255 - b for b in data)
        if filters[-1:] in (["CCITTFaxDecode"], ["CCF"]):
            params = _resolve(stream.get_filters()[-1][1]) or {}
            if not params.get("BlackIs1") and ltimage.imagemask and not invert:
                pass  # decoder output: 0 = black, the painted sample of a default mask
        return {"path": str(write_png(out_base.with_suffix(".png"), w, h, data, 0, 1)), "format": "png"}
    kind, info = _colorspace(stream.attrs.get("ColorSpace") or stream.attrs.get("CS"))
    if kind == "gray":
        if invert:
            data = bytes(255 - b for b in data)
        return {"path": str(write_png(out_base.with_suffix(".png"), w, h, data, 0, bits)), "format": "png"}
    if kind == "rgb" and bits in (8, 16):
        return {"path": str(write_png(out_base.with_suffix(".png"), w, h, data, 2, bits)), "format": "png"}
    if kind == "cmyk" and bits == 8:
        return {"path": str(write_png(out_base.with_suffix(".png"), w, h, _cmyk_to_rgb(data), 2, 8)), "format": "png"}
    if kind == "indexed" and bits in (1, 2, 4, 8):
        base_kind, hival, lookup = info
        pal = _palette_rgb(base_kind, hival, lookup)
        return {"path": str(write_png(out_base.with_suffix(".png"), w, h, data, 3, bits, pal)), "format": "png"}
    if kind == "sep" and bits == 8:
        return {"path": str(write_png(out_base.with_suffix(".png"), w, h, bytes(255 - b for b in data), 0, 8)),
                "format": "png", "note": "별색(Separation) 농도를 회색으로 바꿈"}
    return {"unsupported": f"색공간 {kind}({info}) {bits}비트"}


DEGRADE_KINDS = ("scan150", "blur", "noise", "jpeg", "all")


def degrade(path, kind: str) -> None:
    """Make a clean rendering look like a poor scan, for measuring engines (bench --degrade). Deterministic:
    the same page gives the same picture every run. Needs Pillow and numpy (in the portable package)."""
    if not kind:
        return
    import io
    import numpy as np
    from PIL import Image, ImageFilter
    kinds = ["scan150", "blur", "noise", "jpeg"] if kind == "all" else [kind]
    im = Image.open(path).convert("L")
    w, h = im.size
    for k in kinds:
        if k == "scan150":          # a 150 dpi scan enlarged back to the page size
            im = im.resize((w // 2, h // 2), Image.BILINEAR).resize((w, h), Image.BILINEAR)
        elif k == "blur":
            im = im.filter(ImageFilter.GaussianBlur(1.2))
        elif k == "noise":
            a = np.asarray(im, dtype=np.float32) + np.random.default_rng(0).normal(0, 14, (h, w))
            im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
        elif k == "jpeg":
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=35)
            im = Image.open(io.BytesIO(buf.getvalue())).convert("L")
        else:
            raise ValueError(f"알 수 없는 열화 종류: {k} ({', '.join(DEGRADE_KINDS)})")
    im.save(path)
