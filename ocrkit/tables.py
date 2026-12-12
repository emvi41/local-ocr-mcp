"""Ruled tables: cell grid (rows, columns, merged cells) from the lines a table is drawn with.

Two sources of lines, one grid builder:
  vector   the PDF's own line and rectangle drawing operators (pdfscan collects them): exact
  raster   lines found in the page picture (OpenCV: long thin runs of ink, horizontal and vertical),
           for scanned pages and pictures of tables

Grid: horizontal and vertical segments that cross each other form a table. The distinct x of the vertical
lines and y of the horizontal lines cut it into base cells; two neighbouring base cells belong to one merged
cell when no line separates them (the separating edge is less than half covered). Each merged cell gets its
top-left base position (row, col) and spans (rowspan, colspan).

Text goes into the cell that holds the centre of each glyph (text layer) or word (OCR). Tables drawn without
lines (only white space between columns) are not detected: no guess is made about their columns.
"""
from __future__ import annotations

import re

from .gates import mend_digit_groups

TOL = 2.0          # points: two lines closer than this are one line
MIN_LEN = 6.0      # points: shorter strokes are not table lines
MIN_CELL = 3.5     # points: grid lines closer than this (double rules) are merged


# ---------------------------------------------------------------- segments

def _cluster(vals: list[float], tol: float) -> list[float]:
    vals = sorted(vals)
    out: list[list[float]] = []
    for v in vals:
        if out and v - out[-1][-1] <= tol:
            out[-1].append(v)
        else:
            out.append([v])
    return [sum(g) / len(g) for g in out]


def _merge_runs(segs: list[tuple[float, float, float]], tol: float) -> list[tuple[float, float, float]]:
    """(pos, a, b) collinear runs: same pos within tol, overlapping or touching a..b -> one run."""
    out = []
    for pos in _cluster([s[0] for s in segs], tol):
        runs = sorted((a, b) for p, a, b in segs if abs(p - pos) <= tol)
        cur = None
        for a, b in runs:
            if cur and a <= cur[1] + tol:
                cur[1] = max(cur[1], b)
            else:
                if cur:
                    out.append((pos, cur[0], cur[1]))
                cur = [a, b]
        if cur:
            out.append((pos, cur[0], cur[1]))
    return out


def split_segments(segs: list[list[float]], tol: float = TOL, min_len: float = MIN_LEN):
    """Raw segments [x0, y0, x1, y1] -> (horizontal [(y, x0, x1)], vertical [(x, y0, y1)])."""
    h, v = [], []
    for x0, y0, x1, y1 in segs:
        w, ht = abs(x1 - x0), abs(y1 - y0)
        if ht <= tol and w >= min_len:
            h.append(((y0 + y1) / 2, min(x0, x1), max(x0, x1)))
        elif w <= tol and ht >= min_len:
            v.append(((x0 + x1) / 2, min(y0, y1), max(y0, y1)))
    return _merge_runs(h, tol), _merge_runs(v, tol)


# ---------------------------------------------------------------- grid

def _components(h, v, tol):
    """Groups of lines connected by crossings (each group is one table)."""
    n = len(h) + len(v)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, (y, x0, x1) in enumerate(h):
        for j, (x, y0, y1) in enumerate(v):
            if x0 - tol <= x <= x1 + tol and y0 - tol <= y <= y1 + tol:
                a, b = find(i), find(len(h) + j)
                if a != b:
                    parent[a] = b
    groups: dict = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    out = []
    for idx in groups.values():
        hs = [h[i] for i in idx if i < len(h)]
        vs = [v[i - len(h)] for i in idx if i >= len(h)]
        if len(hs) >= 2 and len(vs) >= 2:
            out.append((hs, vs))
    return out


def _covered(runs, lo, hi, tol) -> float:
    """Share of [lo, hi] covered by runs [(a, b)]."""
    if hi <= lo:
        return 1.0
    tot, cur = 0.0, lo
    for a, b in sorted(runs):
        a, b = max(a - tol, cur), min(b + tol, hi)
        if b > a:
            tot += b - a
            cur = b
    return tot / (hi - lo)


def grid(hs, vs, tol: float = TOL, min_cell: float = MIN_CELL) -> dict | None:
    ys = _cluster([y for y, _, _ in hs], min_cell)
    xs = _cluster([x for x, _, _ in vs], min_cell)
    if len(xs) < 2 or len(ys) < 2:
        return None
    nr, nc = len(ys) - 1, len(xs) - 1

    def hline(y):   # runs of the horizontal line at y
        return [(a, b) for yy, a, b in hs if abs(yy - y) <= min_cell]

    def vline(x):
        return [(a, b) for xx, a, b in vs if abs(xx - x) <= min_cell]

    parent = {(r, c): (r, c) for r in range(nr) for c in range(nc)}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    # a base cell with no line on any side and no text is still part of the grid; spans come from missing lines
    for r in range(nr):
        for c in range(nc - 1):
            if _covered(vline(xs[c + 1]), ys[r], ys[r + 1], tol) < 0.5:
                parent[find((r, c + 1))] = find((r, c))
    for r in range(nr - 1):
        for c in range(nc):
            if _covered(hline(ys[r + 1]), xs[c], xs[c + 1], tol) < 0.5:
                parent[find((r + 1, c))] = find((r, c))
    groups: dict = {}
    for k in parent:
        groups.setdefault(find(k), []).append(k)
    cells, irregular = [], 0
    for ks in groups.values():
        r0, r1 = min(k[0] for k in ks), max(k[0] for k in ks)
        c0, c1 = min(k[1] for k in ks), max(k[1] for k in ks)
        if len(ks) != (r1 - r0 + 1) * (c1 - c0 + 1):
            irregular += 1
        cells.append({"row": r0, "col": c0, "rowspan": r1 - r0 + 1, "colspan": c1 - c0 + 1,
                      "bbox": [round(xs[c0], 2), round(ys[r0], 2), round(xs[c1 + 1], 2), round(ys[r1 + 1], 2)]})
    # cells must not overlap: an irregular (L-shaped) group's rectangle can cover another group. Keep the
    # grid honest by dropping the table rather than reporting overlapping cells.
    cells.sort(key=lambda c: (c["row"], c["col"]))
    if irregular and _overlapping(cells):
        return None
    outer = [xs[0], ys[0], xs[-1], ys[-1]]
    return {"bbox": [round(v, 2) for v in outer], "rows": nr, "cols": nc, "cells": cells,
            "xs": [round(x, 2) for x in xs], "ys": [round(y, 2) for y in ys], "irregular": irregular}


def _overlapping(cells) -> bool:
    seen = set()
    for c in cells:
        for r in range(c["row"], c["row"] + c["rowspan"]):
            for k in range(c["col"], c["col"] + c["colspan"]):
                if (r, k) in seen:
                    return True
                seen.add((r, k))
    return False


def find_tables(segs: list[list[float]], tol: float = TOL, min_len: float = MIN_LEN,
                min_cell: float = MIN_CELL) -> list[dict]:
    h, v = split_segments(segs, tol, min_len)
    out = []
    for hs, vs in _components(h, v, tol):
        g = grid(hs, vs, tol, min_cell)
        # one box (a frame around a paragraph or a picture) is not a table
        if g and (g["rows"] * g["cols"] >= 2):
            out.append(g)
    out.sort(key=lambda t: (t["bbox"][1], t["bbox"][0]))
    return out


# ---------------------------------------------------------------- raster lines

def raster_segments(gray, px_per_pt: float, opts: dict | None = None) -> list[list[float]]:
    """Long thin ink runs in a page picture -> segments in pixels. Kernels are lengths on the page (points),
    so the same settings work at any resolution: a horizontal kernel longer than any letter stroke and a
    vertical one longer than a letter's height but shorter than a table row."""
    import cv2
    import numpy as np
    o = {"h_kernel_pt": 18.0, "v_kernel_pt": 11.0, "max_thick_pt": 2.5, **(opts or {})}
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV,
                               max(15, int(px_per_pt * 12) | 1), 15)
    out = []
    for horiz in (True, False):
        k = max(5, int(round((o["h_kernel_pt"] if horiz else o["v_kernel_pt"]) * px_per_pt)))
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1) if horiz else (1, k))
        m = cv2.morphologyEx(bw, cv2.MORPH_OPEN, kernel)
        # close small breaks in scanned rules
        gap = max(3, int(round(1.5 * px_per_pt)))
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(
            cv2.MORPH_RECT, (gap, 1) if horiz else (1, gap)))
        n, _, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        thick_max = o["max_thick_pt"] * px_per_pt + 2
        for i in range(1, n):
            x, y, w, h, _a = stats[i]
            if horiz and h <= thick_max:
                out.append([float(x), y + h / 2.0, float(x + w), y + h / 2.0])
            elif not horiz and w <= thick_max:
                out.append([x + w / 2.0, float(y), x + w / 2.0, float(y + h)])
    return out


def shaded(gray, cell_px: list[float]) -> bool:
    """A cell whose inner background is clearly grey (header shading)."""
    import numpy as np
    x0, y0, x1, y1 = (int(round(v)) for v in cell_px)
    pad_x, pad_y = max(2, (x1 - x0) // 10), max(2, (y1 - y0) // 6)
    sub = gray[y0 + pad_y:y1 - pad_y, x0 + pad_x:x1 - pad_x]
    if sub.size < 20:
        return False
    bg = float(np.percentile(sub, 75))
    return 150 < bg < 238


def ink(gray, cell_px: list[float], min_share: float = 0.004) -> bool:
    """Dark pixels inside the cell (ruling excluded by an inset): something is written there."""
    import numpy as np
    sub = _inner(gray, cell_px)
    if sub is None:
        return False
    return float((sub < 128).mean()) >= min_share


def _inner(gray, cell_px):
    x0, y0, x1, y1 = (int(round(v)) for v in cell_px)
    inset = max(3, int(round(min(x1 - x0, y1 - y0) * 0.06)))
    sub = gray[max(0, y0 + inset):max(0, y1 - inset), max(0, x0 + inset):max(0, x1 - inset)]
    return sub if sub.size >= 20 else None


def cell_sheet(gray, cells_px: list[list[float]], px_per_pt: float, out_path) -> list[dict]:
    """Stack cell pictures (inside their ruling) one under another on white, with a gap of about one line
    between them; write the sheet; return each cell's band {y0, y1, x0, y0_src, x0_src} on the sheet."""
    import cv2
    import numpy as np
    pad = max(6, int(round(6 * px_per_pt)))
    crops, bands = [], []
    for b in cells_px:
        x0, y0, x1, y1 = (int(round(v)) for v in b)
        inset = max(3, int(round(min(x1 - x0, y1 - y0) * 0.06)))
        sx0, sy0 = max(0, x0 + inset), max(0, y0 + inset)
        sub = gray[sy0:max(sy0 + 1, y1 - inset), sx0:max(sx0 + 1, x1 - inset)]
        # thin remains of ruling at the crop edges would be read as 'l' or '|': whiten a 2px rim
        sub = sub.copy()
        sub[:2, :] = 255
        sub[-2:, :] = 255
        sub[:, :2] = 255
        sub[:, -2:] = 255
        crops.append((sub, sx0, sy0))
    width = max(c[0].shape[1] for c in crops) + 2 * pad
    y = pad
    for sub, sx0, sy0 in crops:
        bands.append({"y0": y, "y1": y + sub.shape[0], "x0": pad, "sx0": sx0, "sy0": sy0})
        y += sub.shape[0] + pad
    sheet = np.full((y, width), 255, np.uint8)
    for (sub, _, _), bd in zip(crops, bands):
        sheet[bd["y0"]:bd["y1"], bd["x0"]:bd["x0"] + sub.shape[1]] = sub
    ok, buf = cv2.imencode(".png", sheet)
    buf.tofile(str(out_path))
    return bands


def read_sheet(bands: list[dict], words: list[dict]) -> list[tuple[str, float | None]]:
    """Words read on a cell sheet -> (text, lowest confidence) per band, by the word's centre."""
    per: list[list[dict]] = [[] for _ in bands]
    for w in words:
        cy = (w["bbox"][1] + w["bbox"][3]) / 2
        for i, bd in enumerate(bands):
            if bd["y0"] - 2 <= cy <= bd["y1"] + 2:
                per[i].append(w)
                break
    out = []
    for ws in per:
        confs = [w["conf"] for w in ws if w.get("conf") is not None]
        out.append((_join([{"text": w["text"], "bbox": w["bbox"]} for w in ws]), round(min(confs), 4) if confs else None))
    return out


# ---------------------------------------------------------------- filling

def _center(b):
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _inside(pt, quad_or_box) -> bool:
    x, y = pt
    q = quad_or_box
    if len(q) == 4 and not isinstance(q[0], (list, tuple)):
        return q[0] <= x <= q[2] and q[1] <= y <= q[3]
    # convex quad, points in order
    sign = 0
    for i in range(4):
        (ax, ay), (bx, by) = q[i], q[(i + 1) % 4]
        cr = (bx - ax) * (y - ay) - (by - ay) * (x - ax)
        if cr != 0:
            s = 1 if cr > 0 else -1
            if sign and s != sign:
                return False
            sign = s
    return True


def _join(items: list[dict]) -> str:
    """Words or glyphs of one cell -> text: rows by vertical position, left to right; a space where the gap
    between neighbours is wide (glyphs) or between words."""
    if not items:
        return ""
    rows: list[list[dict]] = []
    for it in sorted(items, key=lambda i: (_center(i["bbox"])[1], i["bbox"][0])):
        cy = _center(it["bbox"])[1]
        h = max(1.0, it["bbox"][3] - it["bbox"][1])
        if rows and abs(_center(rows[-1][-1]["bbox"])[1] - cy) <= 0.5 * h:
            rows[-1].append(it)
        else:
            rows.append([it])
    lines = []
    for row in rows:
        row.sort(key=lambda i: i["bbox"][0])
        s = ""
        prev = None
        for it in row:
            if prev is not None:
                gap = it["bbox"][0] - prev["bbox"][2]
                size = max(1.0, prev["bbox"][3] - prev["bbox"][1])
                if it.get("glyph") and prev.get("glyph"):
                    s += " " if gap > 0.25 * size else ""
                else:
                    s += " "
            s += it["text"]
            prev = it
        lines.append(mend_digit_groups(s.strip()))
    return "\n".join(ln for ln in lines if ln)


def fill(table: dict, items: list[dict], source: str) -> dict:
    """Put each item (glyph or word, with bbox in the table's frame) into the cell holding its centre.
    Items outside every cell are left out of the table. Cells keep: text, source, conf (lowest word
    confidence, OCR only), straddle (a word whose box crosses into a neighbouring cell)."""
    buckets: dict = {i: [] for i in range(len(table["cells"]))}
    straddle = set()
    for it in items:
        pt = _center(it["bbox"])
        for i, c in enumerate(table["cells"]):
            if _inside(pt, c.get("quad") or c["bbox"]):
                buckets[i].append(it)
                b, cb = it["bbox"], c["bbox"]
                w = max(1e-6, b[2] - b[0])
                outside = max(0.0, cb[0] - b[0]) + max(0.0, b[2] - cb[2])
                if source == "ocr" and outside / w > 0.3:
                    straddle.add(i)
                break
    srcs_all = set()
    for i, c in enumerate(table["cells"]):
        its = buckets[i]
        c["text"] = _join(its)
        srcs = {it.get("src") or ("text_layer" if it.get("glyph") else source) for it in its}
        srcs_all |= srcs
        c["source"] = srcs.pop() if len(srcs) == 1 else ("mixed" if srcs else source)
        confs = [it["conf"] for it in its if it.get("conf") is not None]
        c["conf"] = round(min(confs), 4) if confs else None
        if i in straddle:
            c["straddle"] = True
    table["source"] = srcs_all.pop() if len(srcs_all) == 1 else ("mixed" if srcs_all else source)
    mark_header(table)
    return table


_DIGIT = re.compile(r"\d")


def mark_header(table: dict) -> None:
    """Header rows: leading rows made of shaded cells, or else leading rows whose cells are words rather than
    figures (fewer than half of a cell's non-space characters are digits) when a later row holds figures. A
    cell spanning down from a header row makes the rows it covers header rows too. Up to 3 rows."""
    cells = table["cells"]
    rows = table["rows"]
    by_row: dict = {}
    for c in cells:
        by_row.setdefault(c["row"], []).append(c)

    def numeric(c):
        t = re.sub(r"\s", "", c.get("text", ""))
        return bool(t) and len(_DIGIT.findall(t)) * 2 >= len(t)

    n = 0
    shaded_rows = [r for r in range(min(3, rows)) if by_row.get(r) and all(c.get("shaded") for c in by_row[r])]
    if shaded_rows and shaded_rows[0] == 0:
        while n in shaded_rows:
            n += 1
    else:
        later_numbers = any(numeric(c) for c in cells if c["row"] >= 1)
        if later_numbers:
            while n < min(3, rows - 1) and by_row.get(n) and not any(numeric(c) for c in by_row[n]):
                n += 1
    if n:
        n = max([n] + [c["row"] + c["rowspan"] for c in cells if c["row"] < n])
    n = min(n, rows - 1) if rows > 1 else 0
    table["header_rows"] = n
    for c in cells:
        c["header"] = c["row"] < n


def public(table: dict) -> dict:
    """Table as written to the outputs (no internal quads)."""
    cells = [{k: v for k, v in c.items() if k not in ("quad",)} for c in table["cells"]]
    return {k: v for k, v in table.items() if k not in ("cells", "xs", "ys")} | {"cells": cells}
