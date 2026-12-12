"""Glyph shape checks on the picture, for readings the models confuse in a way no second reading can catch.

A Roman numeral heading 'Ⅰ. 사업 개요' is read '1. 사업 개요' by PP-OCRv5, and the digit-only check reading
of the same box reads '1' too, so the number gate agrees on a 1 the page does not print (measured, CI
2026-12-12: the synthetic guideline's first heading on the 150-dpi scan and the 5-degree copy, on pages that
passed every gate). The two marks differ in shape in every Korean body font measured (NanumGothic regular and
bold, NanumMyeongjo): the digit 1 has a flag at its top left, so its box is two to three stems wide and its top
is lopsided; the numeral Ⅰ is a plain bar one stem wide (gothic) or a bar with equal, centred serifs at top and
bottom (myeongjo). Only the leading '1' of a line that reads '1.' is looked at, and it is changed only when the
mark is plainly bar-shaped; anything unclear stays as read.

Measured (2026-12-12): on guideline 2c9a698db1db rendered at 300 dpi, 200 dpi and 150 dpi enlarged twice, the
first mark of every text-layer line that opens with '1.' (89) or 'Ⅰ.' (28): no 1 taken for Ⅰ, every Ⅰ found but
one at 200 dpi. On six Nanum fonts at 14 to 64 px with blur up to sigma 1.8: no 1 taken for Ⅰ; Ⅰ found from
about 28 px type.

Needs numpy and OpenCV (both in the portable package).
"""
from __future__ import annotations

import re

_LEAD_ONE = re.compile(r"^(\s*)1(\s*[.．](?!\s*\d))")
_LEAD_ZERO = re.compile(r"^(\s*)0\s*(?=\d)")


def leading_mark(gray, bbox):
    """The first tall mark of a word box (picture pixels): a boolean numpy array cut to the mark, or None."""
    import cv2
    import numpy as np
    h_img, w_img = gray.shape[:2]
    x0, y0, x1, y1 = (int(round(v)) for v in bbox)
    x0, y0 = max(0, x0 - 2), max(0, y0 - 2)
    x1, y1 = min(w_img, x1 + 2), min(h_img, y1 + 2)
    if x1 - x0 < 4 or y1 - y0 < 6:
        return None
    crop = gray[y0:y1, x0:x1]
    thr, _ = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    ink = (crop <= thr).astype(np.uint8)                  # Otsu: above the threshold is paper
    n, lab, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    tall = [i for i in range(1, n) if stats[i, cv2.CC_STAT_HEIGHT] >= 0.5 * (y1 - y0)
            and stats[i, cv2.CC_STAT_HEIGHT] < 0.98 * (y1 - y0) + 4]
    if not tall:
        return None
    i = min(tall, key=lambda k: stats[k, cv2.CC_STAT_LEFT])
    l, t, w, h = (int(stats[i, k]) for k in (cv2.CC_STAT_LEFT, cv2.CC_STAT_TOP, cv2.CC_STAT_WIDTH,
                                             cv2.CC_STAT_HEIGHT))
    return lab[t:t + h, l:l + w] == i


def bar_shaped(mark, min_h: int = 16) -> bool:
    """The mark is a Roman numeral one: a plain upright bar, or a bar with equal serifs centred on it at top
    and bottom. The digit 1 (a flag at the top left, a base or none) is not."""
    import numpy as np
    if mark is None:
        return False
    h, w = mark.shape
    if h < min_h or h < 1.2 * w:           # too small to tell a blurred 1 from Ⅰ
        return False
    rows = mark.sum(axis=1)
    mid = rows[int(h * 0.3):max(int(h * 0.7), int(h * 0.3) + 1)]
    stem = float(np.median(mid)) if len(mid) else 0.0
    if stem <= 0:
        return False
    k = max(1, int(round(h * 0.15)))
    top, bot = mark[:k], mark[-k:]
    tw, bw = int(top.sum(axis=1).max()), int(bot.sum(axis=1).max())
    if w <= 1.3 * stem and tw <= 1.3 * stem and h >= 3 * w and abs(tw - bw) <= 0.25 * max(tw, bw):
        return True                                         # plain bar (gothic)
    if tw < 2 * stem or bw < 2 * stem or abs(tw - bw) > 0.25 * max(tw, bw):
        return False

    def centre(part):
        cols = np.nonzero(part.any(axis=0))[0]
        return (cols[0] + cols[-1]) / 2.0
    cm = np.nonzero(mark[int(h * 0.3):max(int(h * 0.7), int(h * 0.3) + 1)].any(axis=0))[0]
    stem_c = (cm[0] + cm[-1]) / 2.0
    tol = 0.15 * w
    return abs(centre(top) - centre(bot)) <= tol and abs(centre(top) - stem_c) <= tol \
        and abs(centre(bot) - stem_c) <= tol                # serifs equal and centred (myeongjo)


def ring_bullet(mark, min_h: int = 10) -> bool:
    """The mark is a round hollow bullet (○): about as wide as tall with a large hole. The digit 0 is narrow
    (width 0.53 to 0.61 of its height on guideline 2c9a698db1db), and a 0 touching the next digit ('02.') is
    wide but mostly ink (hole 0.21 to 0.25 of its box against 0.6 for the bullet)."""
    import cv2
    import numpy as np
    if mark is None:
        return False
    h, w = mark.shape
    if h < min_h or not 0.8 <= w / h <= 1.25:
        return False
    m = mark.astype(np.uint8)
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    full = np.zeros_like(m)
    cv2.drawContours(full, cnts, -1, 1, -1)
    return (int(full.sum()) - int(m.sum())) / float(h * w) >= 0.45


def roman_one(words: list[dict], gray) -> int:
    """Words (picture pixels) whose text opens with '1.' and whose first mark is bar-shaped are read 'Ⅰ.'.
    Changes the words in place; returns how many."""
    n = 0
    for w in words:
        m = _LEAD_ONE.match(w.get("text") or "")
        if not m:
            continue
        try:
            ok = bar_shaped(leading_mark(gray, w["bbox"]))
        except Exception:  # noqa: BLE001  (a shape check only; the reading stands without it)
            ok = False
        if ok:
            w["text"] = _LEAD_ONE.sub(lambda g: g.group(1) + "Ⅰ" + g.group(2), w["text"], count=1)
            w["glyph"] = "roman_one"
            n += 1
    return n


def ring_zero(words: list[dict], gray) -> int:
    """Words whose text opens with a 0 and a digit ('03개월') and whose first mark is a round hollow bullet
    are read '○ 3개월': the bullet ○ taken for a zero gives the line a number the page does not print, and
    the digit-only check reading of the same box reads the same zero. Changes the words in place."""
    n = 0
    for w in words:
        if not _LEAD_ZERO.match(w.get("text") or ""):
            continue
        try:
            ok = ring_bullet(leading_mark(gray, w["bbox"]))
        except Exception:  # noqa: BLE001  (a shape check only; the reading stands without it)
            ok = False
        if ok:
            w["text"] = _LEAD_ZERO.sub(lambda g: g.group(1) + "○ ", w["text"], count=1)
            w["glyph"] = "ring_bullet"
            n += 1
    return n
