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
    "lead_marks": True,         # a digit-shaped mark just before a line read, left out of it ('1.' of '1. 성명',
                                # a white digit in a black disc): too narrow for a line piece, still a number lost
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
    upright = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, long_)))
    rules |= upright
    ink = cv2.subtract(ink, cv2.dilate(rules, np.ones((3, 3), np.uint8)))
    for b in boxes:
        p = o["box_pad"] * max(1.0, b[3] - b[1])
        x0, y0 = max(0, int(b[0] - p)), max(0, int(b[1] - p))
        x1, y1 = min(w, int(b[2] + p) + 1), min(h, int(b[3] + p) + 1)
        if x1 > x0 and y1 > y0:
            ink[y0:y1, x0:x1] = 0
    # a figure's thin stroke can break in the speck clean-up below (the diagonal of a 2 at 200 dpi, holdout page
    # 66), so single marks are looked for in the ink before it as well; their own size and shape rules keep
    # specks out
    marks_ink = ink.copy()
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
    if o["lead_marks"]:
        for src in (ink, marks_ink):
            out += _lead_marks(src, gray, boxes, mh, out, upright)
    out.sort(key=lambda r: -(r["bbox"][2] - r["bbox"][0]) * (r["bbox"][3] - r["bbox"][1]))
    return out


def _lead_marks(ink, gray, boxes: list, mh: float, found: list, upright=None) -> list[dict]:
    """Single digit-shaped marks left of a word read on the same row, within two and a half line heights: a
    narrow upright mark (a figure 1 to 9, with or without its point) or a filled disc with a light figure in
    it. A hollow square or circle (a bullet) and a small dot are not digit-shaped and are left alone, and so is a
    mark in a colour or a grey (the edge of a coloured box, a shaded arrow): figures are printed dark."""
    import cv2
    import numpy as np
    n, _, st, _ = cv2.connectedComponentsWithStats((ink > 0).astype(np.uint8), connectivity=8)
    out = []
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        if not (0.6 * mh <= bh <= 1.3 * mh):
            continue
        fill = area / float(bw * bh)
        # a figure is at least a third as wide as tall (a thin stroke is a rule or a border piece)
        narrow = 0.3 * bh <= bw <= 0.8 * bh and fill >= 0.3
        if narrow:
            # figures 2 to 9 have ink on the right below the top; an opening bracket (「, [) has none there
            piece = ink[y:y + bh, x:x + bw]
            narrow = float((piece[int(0.35 * bh):int(0.85 * bh), bw // 2:] > 0).mean()) >= 0.08
        if not narrow and bw < 0.3 * bh and fill >= 0.3:
            # a bare stroke is a figure 1 only with its point beside it ('1.'); alone it may be a border piece
            narrow = any(st[j, 3] <= 0.35 * bh and st[j, 2] <= 0.35 * bh and 0 <= st[j, 0] - (x + bw) <= 0.6 * mh
                         and y + 0.6 * bh <= st[j, 1] + st[j, 3] <= y + bh + 0.15 * bh for j in range(1, n) if j != i)
        disc = 0.8 <= bw / bh <= 1.25 and 0.68 <= fill <= 0.92 and _has_figure(ink[y:y + bh, x:x + bw])
        if not (narrow or disc):
            continue
        sel = ink[y:y + bh, x:x + bw] > 0
        if float(np.percentile(gray[y:y + bh, x:x + bw][sel], 20)) > 90:
            continue
        x1, y1 = x + bw, y + bh
        if any(f["bbox"][0] <= x and x1 <= f["bbox"][2] and f["bbox"][1] <= y and y1 <= f["bbox"][3] for f in found):
            continue
        if any(f.get("kind") == "mark" and f["bbox"][0] < x1 and x < f["bbox"][2] and f["bbox"][1] < y1
               and y < f["bbox"][3] for f in found + out):
            continue                                    # the same figure, found in the cleaned ink already
        for b in boxes:
            ov = min(y1, b[3]) - max(y, b[1])
            gap = b[0] - x1
            # a figure in a table's first column with its row's next word across the column's rule (holdout
            # page 66 at 200 dpi: the row number 2 of a form table never read, the word beside it 2.9 line
            # heights away in the next cell) is a figure before that word too
            ruled = upright is not None and 2.5 * mh < gap <= 4 * mh and \
                bool(upright[y + bh // 2, x1:int(b[0])].any())
            if ov >= 0.5 * bh and (0 <= gap <= 2.5 * mh or ruled):
                out.append({"bbox": [float(x), float(y), float(x1), float(y1)], "fill": round(fill, 3), "kind": "mark"})
                break
    return out


def _has_figure(piece) -> bool:
    """A light figure inside a dark disc: an enclosed light area at least a third of the disc's height."""
    import cv2
    import numpy as np
    light = (piece == 0).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(light, connectivity=4)
    h, w = piece.shape
    edge = set(lab[0, :]) | set(lab[-1, :]) | set(lab[:, 0]) | set(lab[:, -1])
    return any(i not in edge and st[i, 3] >= h / 3 for i in range(1, n))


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
