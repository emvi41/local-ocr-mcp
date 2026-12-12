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
_LEAD_ZERO = re.compile(r"^(\s*)0\s*(?=\d|[가-힣])")   # "03개월", "0급여종류별"


def leading_mark(gray, bbox, frac: float = 0.5, last: bool = False):
    """The first mark of a word box (picture pixels) at least frac of the box high (with last, the last one): a
    boolean numpy array cut to the mark, or None."""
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
    tall = [i for i in range(1, n) if stats[i, cv2.CC_STAT_HEIGHT] >= frac * (y1 - y0)
            and stats[i, cv2.CC_STAT_HEIGHT] < 0.98 * (y1 - y0) + 4]
    if not tall:
        return None
    i = max(tall, key=lambda k: stats[k, cv2.CC_STAT_LEFT] + stats[k, cv2.CC_STAT_WIDTH]) if last else \
        min(tall, key=lambda k: stats[k, cv2.CC_STAT_LEFT])
    l, t, w, h = (int(stats[i, k]) for k in (cv2.CC_STAT_LEFT, cv2.CC_STAT_TOP, cv2.CC_STAT_WIDTH,
                                             cv2.CC_STAT_HEIGHT))
    return lab[t:t + h, l:l + w] == i


def bar_shaped(mark, min_h: int = 16, serif: bool = True) -> bool:
    """The mark is a Roman numeral one: a plain upright bar, or (with serif) a bar with equal serifs centred on
    it at top and bottom. The digit 1 (a flag at the top left, a base or none) is not."""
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
    if not serif or tw < 2 * stem or bw < 2 * stem or abs(tw - bw) > 0.25 * max(tw, bw):
        return False

    def centre(part):
        cols = np.nonzero(part.any(axis=0))[0]
        return (cols[0] + cols[-1]) / 2.0
    cm = np.nonzero(mark[int(h * 0.3):max(int(h * 0.7), int(h * 0.3) + 1)].any(axis=0))[0]
    if cm[-1] - cm[0] + 1 > 1.8 * stem:
        return False                                        # the middle is not one upright stroke (a 2, a 7)
    stem_c = (cm[0] + cm[-1]) / 2.0
    tol = 0.15 * w
    if not (abs(centre(top) - centre(bot)) <= tol and abs(centre(top) - stem_c) <= tol
            and abs(centre(bot) - stem_c) <= tol):
        return False

    def even(part):                                         # a serif reaches out on both sides alike; the flag
        cols = np.nonzero(part.any(axis=0))[0]              # of a 1 (guideline p386 '1개월' at 150 dpi: 3 px
        a, b = cm[0] - cols[0], cols[-1] - cm[-1]           # left, 1 right) does not
        return min(a, b) >= 1 and min(a, b) >= 0.5 * max(a, b)
    return even(top) and even(bot)                          # serifs equal and centred (myeongjo)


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
            # the bullet is about half the height of the letters, and a reading box drawn loose around the
            # line (guideline p81 at 200 dpi: box 16 pt, ○ 7 pt) leaves it under half the box
            ok = ring_bullet(leading_mark(gray, w["bbox"], 0.3))
        except Exception:  # noqa: BLE001  (a shape check only; the reading stands without it)
            ok = False
        if ok:
            w["text"] = _LEAD_ZERO.sub(lambda g: g.group(1) + "○ ", w["text"], count=1)
            w["glyph"] = "ring_bullet"
            n += 1
    return n


def bar_rule(words: list[dict], gray) -> int:
    """Words that open or close with '|' whose mark there is a plain upright bar keep it as the rule '│' (U+2502):
    a separator ('차례 | CONTENTS', guideline p3) that the digit-only check reading of the same box reads '1'.
    The digit 1 of the page's type is not a plain bar (its flag; bar_shaped), so a 1 read as '|' stays '|'.
    Changes the words in place; returns how many."""
    n = 0
    for w in words:
        t = w.get("text") or ""
        for last in (False, True):
            s = t.rstrip() if last else t.lstrip()
            if not s or s[-1 if last else 0] != "|":
                continue
            try:
                ok = bar_shaped(leading_mark(gray, w["bbox"], 0.5, last), serif=False)
            except Exception:  # noqa: BLE001  (a shape check only; the reading stands without it)
                ok = False
            if ok:
                k = t.rfind("|") if last else t.find("|")
                t = t[:k] + "│" + t[k + 1:]
                w["text"] = t
                w["glyph"] = "bar_rule"
                n += 1
    return n


# ------------------------------------------------------------------ numbers printed light on a solid mark

_NUMBERED = re.compile(r"^\s*(\d|[①-⑳❶-➓])")


def find_badges(gray, words: list[dict]) -> list[dict]:
    """Solid marks (a disc ❶, a coloured square with a white figure) at the start of a line read, whose
    figure the reading left out. PP-OCRv5 drops most such figures (guideline 2c9a698db1db p50: ❷❸❹❻❼❽ lost,
    p81 and p336: the section number in its pink square lost), and the check reading of the same box cannot
    see what the box leaves out. A mark counts when it is about a line high, mostly solid, holds an enclosed
    light figure, and sits at the left end of a word box (inside it, the word not opening with a figure) or
    just left of one, or alone with no word over it (word None). Returns [{"bbox", "word", "inside",
    "figure"}] in picture pixels."""
    import cv2
    import numpy as np
    hs = sorted(w["bbox"][3] - w["bbox"][1] for w in words if w["bbox"][3] > w["bbox"][1])
    if not hs:
        return []
    mh = float(hs[len(hs) // 2])
    bg = float(np.percentile(gray, 90))
    solid = (gray < bg - 40).astype(np.uint8)
    # a thin frame line joined to the mark (a badge drawn at the end of a framed band) is opened away first
    k = max(3, int(round(0.1 * mh)))
    core = cv2.morphologyEx(solid, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(core, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, bw, bh, area = (int(v) for v in st[i])
        if not (0.5 * mh <= bh <= 4 * mh and 0.6 * bh <= bw <= 2.2 * bh and area >= 0.45 * bw * bh):
            continue
        box = solid[y:y + bh, x:x + bw] > 0
        light = (~box).astype(np.uint8)
        m, flab, fst, _ = cv2.connectedComponentsWithStats(light, connectivity=4)
        edge = set(flab[0, :]) | set(flab[-1, :]) | set(flab[:, 0]) | set(flab[:, -1])
        inner = [j for j in range(1, m) if j not in edge]
        # a figure at least a third of the mark high; a page number's disc is larger around its digits (p38:
        # 9 pt digits in a 28 pt disc), so a quarter will do for a mark with no word beside it (checked below)
        if not inner or max(fst[j, 3] for j in inner) < 0.25 * bh \
                or sum(int(fst[j, 4]) for j in inner) < 0.04 * bw * bh:
            continue
        small_figure = max(fst[j, 3] for j in inner) < 0.35 * bh or sum(int(fst[j, 4]) for j in inner) < 0.06 * bw * bh
        figure = np.isin(flab, inner)
        b = [x, y, x + bw, y + bh]
        best = None
        for k, w in enumerate(words):
            wb = w["bbox"]
            wh = wb[3] - wb[1]
            ov = min(b[3], wb[3]) - max(b[1], wb[1])
            if wh <= 0 or ov < 0.5 * min(bh, wh) or not 0.7 * wh <= bh <= 2.2 * wh:
                continue
            inside = wb[0] - 0.2 * wh <= b[0] <= wb[0] + 0.6 * wh and b[2] <= wb[2]
            gap = wb[0] - b[2]
            if inside or 0 <= gap <= 2.5 * wh:
                if best is None or abs(wb[0] - b[0]) < abs(words[best[0]]["bbox"][0] - b[0]):
                    best = (k, inside)
        if best is not None and small_figure:
            continue
        if best is None:
            # a mark alone (a page number in a grey disc, guideline p38 '12' on a 200-dpi scan): read again
            # when no word covers it, and put back as a line of its own
            # and its figure stands clear of the mark's edge (p38 page numbers: a sixth of the disc or more)
            fy, fx = np.nonzero(figure)
            clear = min(fx.min(), fy.min(), bw - 1 - fx.max(), bh - 1 - fy.max()) >= 0.1 * min(bw, bh)
            if clear and not any(_overlap(b, w["bbox"]) >= 0.5 or _overlap(w["bbox"], b) >= 0.5 for w in words):
                out.append({"bbox": b, "word": None, "inside": False, "figure": figure})
            continue
        k, inside = best
        if inside and _NUMBERED.match(words[k].get("text") or ""):
            continue                                        # the figure was read
        if any(j != k and (_overlap(b, w["bbox"]) >= 0.5 or _overlap(w["bbox"], b) >= 0.5)
               for j, w in enumerate(words)):
            continue                                        # read as a word of its own (p50, p253, p397:
            #                                               the figure read apart, the heading box over it)
        out.append({"bbox": b, "word": k, "inside": inside, "figure": figure})
    return out


def _overlap(b, wb) -> float:
    ix = max(0.0, min(b[2], wb[2]) - max(b[0], wb[0]))
    iy = max(0.0, min(b[3], wb[3]) - max(b[1], wb[1]))
    return ix * iy / float(max(1, (b[2] - b[0]) * (b[3] - b[1])))


def badge_strip(badges: list[dict], height: int = 40, row: int = 96):
    """One picture holding each badge's figure, dark on white, one per row, for a second reading. Returns the
    picture (numpy uint8) and each row's [y0, y1]."""
    import cv2
    import numpy as np
    width = 48 + max(int(round(b["figure"].shape[1] * height / b["figure"].shape[0])) for b in badges) + 48
    canvas = np.full((row * len(badges) + row, max(width, 160)), 255, np.uint8)
    rows = []
    for k, b in enumerate(badges):
        f = b["figure"]
        ys, xs = np.nonzero(f)
        f = f[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        scale = height / float(f.shape[0])
        g = cv2.resize(np.where(f, 0, 255).astype(np.uint8),
                       (max(1, int(round(f.shape[1] * scale))), height), interpolation=cv2.INTER_AREA)
        y0 = row // 2 + k * row + (row - height) // 2
        canvas[y0:y0 + height, 48:48 + g.shape[1]] = g
        rows.append([row // 2 + k * row, row // 2 + (k + 1) * row])
    return canvas, rows


def roman_figure(figure, digits: str = "1") -> bool:
    """A badge figure that is a Roman numeral (Ⅰ to Ⅻ in a disc, the contents' part marks), which a reading of
    1, 11, 4 or 5 would turn into a number the page does not print: one of its marks is a plain or serifed
    bar, or, for a reading of ones only, its count of upright strokes or of marks differs from the ones read
    (Ⅱ and Ⅲ are one mark, their bars joined by the serifs)."""
    import cv2
    import numpy as np
    f = figure.astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(f, connectivity=8)
    if n <= 1:
        return False
    top = max(st[1:, 3])
    big = [i for i in range(1, n) if st[i, 3] >= 0.5 * top]
    for i in big:
        x, y, w, h = (int(v) for v in st[i][:4])
        if bar_shaped(lab[y:y + h, x:x + w] == i, min_h=10):
            return True
    if set(digits) == {"1"}:
        ys = np.nonzero(f.any(axis=1))[0]
        mid = f[ys[0] + int(0.35 * (ys[-1] - ys[0])):ys[0] + int(0.65 * (ys[-1] - ys[0])) + 1]
        cols = mid.any(axis=0).astype(np.int8)
        stems = int(((cols[1:] - cols[:-1]) == 1).sum() + cols[0])
        if stems != len(digits) or len(big) != len(digits):
            return True
    return False


_ONE_LIKE = {"", "1", "l", "|", "ㅣ", "!", "丨", "I"}


def digit_one(figure, min_h: int = 10) -> bool:
    """A badge figure that is the digit 1 by its shape: one upright stroke with a flag at the top left and
    nothing reaching right at the top (a 7) or out on both sides alike at the top (the serif of Ⅰ). The strip
    readings often fail on a lone bar (guideline 2c9a698db1db: the section number 1 in a pink square on 22
    pages, both readings not agreeing), and Ⅰ, which is never to be read as 1, has no flag."""
    import cv2
    import numpy as np
    f = figure.astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(f, connectivity=8)
    if n <= 1:
        return False
    i = 1 + int(np.argmax(st[1:, 4]))
    if any(st[j, 4] >= 0.1 * st[i, 4] for j in range(1, n) if j != i):
        return False                                        # one mark only
    x, y, w, h = (int(v) for v in st[i][:4])
    m = lab[y:y + h, x:x + w] == i
    if h < min_h or h < 1.5 * w:
        return False
    mid = m[int(0.4 * h):int(0.85 * h)]
    cols = [np.nonzero(r)[0] for r in mid if r.any()]
    if not cols:
        return False
    widths = [c[-1] - c[0] + 1 for c in cols]
    if max(widths) > 1.6 * float(np.median(widths)) or any(len(c) != c[-1] - c[0] + 1 for c in cols):
        return False                                        # the lower part is one solid stroke
    left = int(np.median([c[0] for c in cols]))
    right = int(np.median([c[-1] for c in cols]))
    stem = right - left + 1
    top = m[:max(1, int(0.3 * h))]
    tc = np.nonzero(top.any(axis=0))[0]
    if len(tc) == 0:
        return False
    flag, reach = left - tc[0], tc[-1] - right
    return flag >= max(2, 0.6 * stem) and reach <= max(1, 0.3 * stem)


def apply_badges(words: list[dict], check: list[dict], badges: list[dict], again: list[dict],
                 again_check: list[dict], rows: list, min_conf: float = 0.9) -> int:
    """Put back each badge's figure where both readings of the strip agree on one or two digits with enough
    confidence: into the word it opens (inside) or as a word of its own before it, on the same line, and into
    that line's check reading, so the number gate still compares both readings. Returns how many."""
    def read(ws, y0, y1):
        hit = [w for w in ws if y0 <= (w["bbox"][1] + w["bbox"][3]) / 2 < y1]
        text = "".join((w.get("text") or "").replace(" ", "") for w in hit)
        return text, min((w.get("conf") or 0.0) for w in hit) if hit else 0.0
    n = 0
    inserts = []
    for b, (y0, y1) in zip(badges, rows):
        t1, c1 = read(again, y0, y1)
        t2, c2 = read(again_check, y0, y1)
        alone = b["word"] is None
        agreed = t1 == t2 and min(c1, c2) >= min_conf
        shape_one = False
        if not alone and not agreed and "1" in (t1, t2) and {t1, t2} <= _ONE_LIKE \
                and digit_one(b["figure"]) and not roman_figure(b["figure"], "1"):
            # the strip readings part on a lone stroke ('1' against '', 'l' or '|', or '1' twice below the
            # confidence asked): the shape decides when it is the digit 1, a flag at its top left (guideline p47
            # and 21 other pages: the section number 1 in a pink square); Ⅰ, a serifed or plain bar, is never
            # taken, and neither is a stroke that no reading took for 1
            t1 = t2 = "1"
            c1 = c2 = min_conf
            shape_one = True
        # alone: a page or item number, never 0 or led by 0 (a letter C or O in a mark read '0')
        if not re.fullmatch(r"[1-9]\d{0,2}" if alone else r"\d{1,2}", t1) or t1 != t2 or min(c1, c2) < min_conf:
            roman = any(re.fullmatch(r"[IVXⅠ-Ⅻ]+", t) for t in (t1, t2)) or \
                roman_figure(b["figure"], t1 if re.fullmatch(r"\d+", t1) else "1")
            w = words[b["word"]] if not alone else {}
            text_line = (w.get("conf") or 0.0) >= 0.8 and \
                len(re.findall(r"[가-힣]", w.get("text") or "")) >= 2
            if not alone and not roman and text_line:
                # a figure seen opening a line and not read back: the number is still missing (guideline p50
                # at 300 dpi: ❷ and ❼ left out of their lines, the strip readings not agreeing), so the page
                # must not pass on it. A mark alone may be an icon and is left as it is, and so is a mark before
                # anything but a line of Korean text read with confidence (a face in a drawing on the part
                # pages p26, p246, p496, beside a scrap the drawing was read as)
                b["unread"] = True
            continue
        if roman_figure(b["figure"], t1):
            continue                                        # Ⅰ or Ⅱ in a disc (the contents' part marks)
        if alone:                                           # a line of its own, in both readings
            line = max([x.get("line", 0) for x in words] + [x.get("line", 0) for x in check] + [-1]) + 1
            words.append({"text": t1, "bbox": list(b["bbox"]), "conf": round(min(c1, c2), 4), "line": line,
                          "glyph": "badge"})
            check.append({"text": t2, "bbox": list(b["bbox"]), "conf": round(min(c1, c2), 4), "line": line,
                          "same_box": True})
            n += 1
            continue
        w = words[b["word"]]
        if b["inside"]:
            w["text"] = t1 + " " + (w.get("text") or "").lstrip()
        else:                                               # its own word, placed before the one it opens
            inserts.append((b["word"], {"text": t1, "bbox": list(b["bbox"]), "conf": round(min(c1, c2), 4),
                                        "line": w["line"], "glyph": "badge_one" if shape_one else "badge"}))
        for c in check:
            if c.get("line") == w["line"]:
                c["text"] = t2 + " " + (c.get("text") or "")
                break
        w.setdefault("glyph", "badge_one" if shape_one else "badge")
        n += 1
    for k, nw in sorted(inserts, key=lambda x: -x[0]):
        words.insert(k, nw)
    return n
