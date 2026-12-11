"""Tiny PDF writer for tests: pages with Helvetica text, a grayscale image, or nothing."""
from __future__ import annotations

import zlib


def _obj(n, body: bytes) -> bytes:
    return f"{n} 0 obj\n".encode() + body + b"\nendobj\n"


def make_pdf(pages: list[dict], size=(300, 400)) -> bytes:
    """pages: [{"text": [(x, y_from_top, size, "string"), ...], "image": (x, y_top, w, h, px_w, px_h, bytes_gray)}]"""
    W, H = size
    objs: dict[int, bytes] = {}
    font_id = 3
    objs[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    kids = []
    nid = 4
    for pg in pages:
        ops = []
        res_x = b""
        for (x, y, sz, s) in pg.get("text", []):
            esc = s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"BT /F1 {sz} Tf {x} {H - y - sz} Td ({esc}) Tj ET")
        if pg.get("image"):
            x, y, w, h, pw, ph, data = pg["image"]
            img_id = nid
            nid += 1
            comp = zlib.compress(data)
            objs[img_id] = (f"<< /Type /XObject /Subtype /Image /Width {pw} /Height {ph} /ColorSpace /DeviceGray "
                            f"/BitsPerComponent 8 /Filter /FlateDecode /Length {len(comp)} >>\nstream\n").encode() \
                + comp + b"\nendstream"
            res_x = f"/XObject << /Im1 {img_id} 0 R >>".encode()
            ops.append(f"q {w} 0 0 {h} {x} {H - y - h} cm /Im1 Do Q")
        content = "\n".join(ops).encode()
        cid = nid
        nid += 1
        objs[cid] = f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream"
        pid = nid
        nid += 1
        objs[pid] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W} {H}] /Contents {cid} 0 R "
                     f"/Resources << /Font << /F1 {font_id} 0 R >> ").encode() + res_x + b" >> >>"
        kids.append(pid)
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[2] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = {}
    for n in sorted(objs):
        offsets[n] = len(out)
        out += _obj(n, objs[n])
    xref = len(out)
    size_n = max(objs) + 1
    out += f"xref\n0 {size_n}\n0000000000 65535 f \n".encode()
    for n in range(1, size_n):
        out += f"{offsets.get(n, 0):010d} 00000 n \n".encode() if n in offsets else b"0000000000 65535 f \n"
    out += f"trailer\n<< /Size {size_n} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def stripes(pw: int, ph: int) -> bytes:
    """A grayscale picture with structure (not flat), so it counts as content."""
    return bytes(((x // 4 + y // 3) % 2) * 255 for y in range(ph) for x in range(pw))
