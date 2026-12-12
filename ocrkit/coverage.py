"""Ink the OCR did not read (design 5.2: a page must not pass with text left out).

The number check reads again the line boxes the first model found, so a line the detector missed is missed by
both readings and no number gate can see it (measured, CI 2026-12-11: on a 5-degree 200-dpi copy of the
synthetic guideline whole lines with 14, 46, 100 were lost on pages that passed every gate). This check looks
at the picture itself: the dark marks left once the boxes of the words read are blanked out and ruling lines
removed, joined into line pieces, and kept when they are shaped like text of the page's own size.

Needs numpy and OpenCV (both in the portable package).
"""
from __future__ import annotations

DEFAULTS = {
    "min_width_lines": 2.0,     # a piece must be at least this many line heights wide (about two characters)
    "height_range": [0.5, 1.8], # piece height as a share of the median height of the words read
    "min_fill": 0.12,           # dark share of the piece's box (a scrap of noise or a thin frame is lower)
    "box_pad": 0.25,            # words read are blanked out with this share of their height around them
    "max_fill": 0.8,            # a piece darker than this is a filled box or band, not type (bold type is under 0.65)
    "min_glyphs": 2,            # a line of type is several separate marks of about a letter's size; one blob,
                                # one filled box or one drawing is not (guideline 2c9a698db1db p142·196·360·505)
}


def uncovered(gray, boxes: list, opts: dict | None = None) -> list[dict]:
    """Pieces of text-like ink in a grey picture (numpy uint8, dark ink on light paper) outside the given word
    boxes (picture pixels). Returns [{"bbox": [x0, y0, x1, y1], "fill": share}], largest first. Without word
    boxes there is no text size to judge by, and nothing is returned."""
    import cv2
    import numpy as np
    o = dict(DEFAULTS, **(opts or {}))
    hs = sorted(b[3] - b[1] for b in boxes if b[3] > b[1] and b[2] > b[0])
    if not hs:
        return []
    mh = float(hs[len(hs) // 2])
    if mh < 4:
        return []
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h, w = ink.shape
    # ruling lines (table borders, underlines) are not text: lines far longer than a word is tall
    long_ = int(max(3 * mh, 25))
    rules = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (long_, 1)))
    rules |= cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, long_)))
    ink = cv2.subtract(ink, cv2.dilate(rules, np.ones((3, 3), np.uint8)))
    for b in boxes:
        p = o["box_pad"] * max(1.0, b[3] - b[1])
        x0, y0 = max(0, int(b[0] - p)), max(0, int(b[1] - p))
        x1, y1 = min(w, int(b[2] + p) + 1), min(h, int(b[3] + p) + 1)
        if x1 > x0 and y1 > y0:
            ink[y0:y1, x0:x1] = 0
    # specks smaller than a dot of the page's type are noise
    ink = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    joined = cv2.morphologyEx(ink, cv2.MORPH_CLOSE,
                              cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, int(0.6 * mh)), max(1, int(0.15 * mh)))))
    n, _, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    lo, hi = o["height_range"]
    out = []
    for i in range(1, n):
        x, y, bw, bh, _ = stats[i]
        if not (lo * mh <= bh <= hi * mh) or bw < o["min_width_lines"] * mh:
            continue
        piece = ink[y:y + bh, x:x + bw]
        fill = float((piece > 0).mean())
        if fill < o["min_fill"] or fill > o["max_fill"]:
            continue
        if o["min_glyphs"] and _glyphs(piece, mh) < o["min_glyphs"]:
            continue
        out.append({"bbox": [float(x), float(y), float(x + bw), float(y + bh)], "fill": round(fill, 3)})
    out.sort(key=lambda r: -(r["bbox"][2] - r["bbox"][0]) * (r["bbox"][3] - r["bbox"][1]))
    return out


def _glyphs(piece, mh: float) -> int:
    """Separate marks in a piece that are sized like a letter or a digit (or a part of one): at least a third of
    the line height tall and at most one and a half line heights wide."""
    import cv2
    import numpy as np
    n, _, st, _ = cv2.connectedComponentsWithStats((piece > 0).astype(np.uint8), connectivity=8)
    return sum(1 for i in range(1, n) if st[i, 3] >= 0.33 * mh and st[i, 2] <= 1.5 * mh)


def gate(pieces: list[dict], g: dict) -> dict:
    """Page gate from the pieces left after the page's other readings (text layer, table cells) are taken off."""
    if not g.get("check_coverage", True):
        return {"state": "n/a", "pieces": 0}
    if not pieces:
        return {"state": "pass", "pieces": 0}
    return {"state": "fail", "pieces": len(pieces), "uncovered": pieces[:20],
            "reasons": [f"글자로 보이는데 읽지 못한 곳 {len(pieces)}곳(줄을 못 찾았을 수 있음): " + ", ".join(
                f"({p['bbox'][0]:.0f},{p['bbox'][1]:.0f})" for p in pieces[:5])]}
