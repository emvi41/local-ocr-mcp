"""PDF -> per-page text with sources, coordinates, confidence and quality gates.

Per page the scan decides the plan:
  text_layer  text layer only (no content image): text comes from the text layer, no OCR
  mixed       usable text layer plus content images: OCR the whole page, keep OCR lines the text layer
              does not cover, and use the covered words to cross-check visible numbers against the layer
  ocr         no usable text layer: text comes from OCR only
  empty       nothing on the page

Output in <work>/docs/<doc_id>/:
  result.json   full record (schema local-ocr/1)
  pages.json    the page contract welfare-rule-audit reads (schema local-ocr/pages-1)
  pages/p0001.md
  ocr/          per-page engine results (cache: a rerun skips pages already read with the same settings)
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path

from . import __version__, config, coverage, engines, gates, glyphs, pdfscan, prep, raster, store, structure

CID_RE = re.compile(r"\(cid:\d+\)")
UNKNOWN_GLYPH = "�"


def _nonspace(s: str) -> int:
    return sum(1 for ch in s if not ch.isspace())


def _covered(b, boxes) -> float:
    a = gates.area(b) or 1e-9
    tot = 0.0
    for o in boxes:
        x0, y0, x1, y1 = max(b[0], o[0]), max(b[1], o[1]), min(b[2], o[2]), min(b[3], o[3])
        if x1 > x0 and y1 > y0:
            tot += (x1 - x0) * (y1 - y0)
    return min(1.0, tot / a)


_ENDS_GROUPED = re.compile(r"(?<![\d,.])\d{1,3}(?:,\d{3})+,$")
_STARTS_GROUP = re.compile(r"^\d{3}(?![\d,.])")


def _mend_words(words: list[dict] | None) -> list[dict] | None:
    """Joins the two halves of a grouped number cut after a comma, inside one reading or across two boxes of
    one line that touch (gap under half the line height)."""
    if not words:
        return words
    out: list[dict] = []
    for w in words:
        t = w.get("text") or ""
        fixed = gates.mend_digit_groups(t)
        if fixed != t:
            w = dict(w, text=fixed)
        if out and out[-1].get("line") == w.get("line") and "line" in w:
            a = out[-1]
            h = max(a["bbox"][3] - a["bbox"][1], w["bbox"][3] - w["bbox"][1])
            gap = w["bbox"][0] - a["bbox"][2]
            if _ENDS_GROUPED.search(a["text"]) and _STARTS_GROUP.match(w["text"]) and -0.2 * h <= gap < 0.5 * h:
                confs = [c for c in (a.get("conf"), w.get("conf")) if c is not None]
                out[-1] = dict(a, text=a["text"] + w["text"],
                               bbox=[min(a["bbox"][0], w["bbox"][0]), min(a["bbox"][1], w["bbox"][1]),
                                     max(a["bbox"][2], w["bbox"][2]), max(a["bbox"][3], w["bbox"][3])],
                               conf=min(confs) if confs else None)
                continue
        out.append(w)
    return out


def _lines_of(words: list[dict]) -> list[dict]:
    groups: dict = {}
    order = []
    for w in words:
        k = w["line"]
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(w)
    out = []
    for k in order:
        ws = groups[k]
        confs = [w["conf"] for w in ws if w.get("conf") is not None]
        out.append({"text": " ".join(w["text"] for w in ws), "words": ws,
                    "bbox": [min(w["bbox"][0] for w in ws), min(w["bbox"][1] for w in ws),
                             max(w["bbox"][2] for w in ws), max(w["bbox"][3] for w in ws)],
                    "conf": round(sum(confs) / len(confs), 4) if confs else None})
    return out


# ---------------------------------------------------------------- registration

def _squash(t: str) -> str:
    return re.sub(r"[\s･·ㆍ.,()\[\]⦁•○◦·]", "", CID_RE.sub("", t or ""))


def register(ocr_lines: list[dict], layer_lines: list[dict]) -> dict:
    """Offset between what is visible (OCR) and the text layer. Some PDFs carry an invisible text layer
    placed away from the printed text, or a picture of the text over a shifted layer. OCR lines whose text
    matches one text-layer line give the translation; the median is used when the matches agree."""
    from difflib import SequenceMatcher
    lay = [(_squash(ln["text"]), ln) for ln in layer_lines]
    pairs = []
    for ol in ocr_lines:
        a = _squash(ol["text"])
        if len(a) < 4:
            continue
        best, bl = 0.0, None
        for b, ln in lay:
            if len(b) < 4 or abs(len(a) - len(b)) > max(len(a), len(b)) * 0.5:
                continue
            sm = SequenceMatcher(None, a, b, autojunk=False)
            if sm.quick_ratio() < 0.7:
                continue
            r = sm.ratio()
            if r > best:
                best, bl = r, ln
        if bl is not None and best >= 0.7:
            ob, lb = ol["bbox"], bl["bbox"]
            pairs.append((ob[0] - lb[0], (ob[1] + ob[3]) / 2 - (lb[1] + lb[3]) / 2))
    if len(pairs) < 3:
        return {"dx": 0.0, "dy": 0.0, "matches": len(pairs), "applied": False}
    dxs = sorted(p[0] for p in pairs)
    dys = sorted(p[1] for p in pairs)
    mdx, mdy = dxs[len(dxs) // 2], dys[len(dys) // 2]
    near = [p for p in pairs if abs(p[0] - mdx) <= 4 and abs(p[1] - mdy) <= 3]
    applied = len(near) >= max(3, len(pairs) // 2) and (abs(mdx) > 1.5 or abs(mdy) > 1.5)
    return {"dx": round(mdx, 2), "dy": round(mdy, 2), "matches": len(pairs), "agreeing": len(near),
            "applied": applied}


def _shift(lines: list[dict], dx: float, dy: float) -> list[dict]:
    return [dict(ln, bbox=[ln["bbox"][0] + dx, ln["bbox"][1] + dy, ln["bbox"][2] + dx, ln["bbox"][3] + dy])
            for ln in lines]


# ---------------------------------------------------------------- one page

def _band_key(b):
    return (round(((b[1] + b[3]) / 2) / 6), round(b[0] / 12))


def running_bands(ocr_by_page: dict[int, list[dict]], min_pages: int = 3) -> dict:
    """OCR lines printed at the same place on several pages (running heads, page numbers). They stay in
    the text but do not decide a page's quality, since a decorative heading read badly on every page would
    otherwise hold every page."""
    from collections import Counter, defaultdict
    groups = defaultdict(list)
    for page, words in ocr_by_page.items():
        for ln in _lines_of(words or []):
            groups[_band_key(ln["bbox"])].append((page, _squash(ln["text"])))
    bands = {}
    for key, rows in groups.items():
        pages = {p for p, _ in rows}
        if len(pages) < min_pages:
            continue
        rep = Counter(t for _, t in rows).most_common(1)[0][0]
        bands[key] = {"rep": rep, "pages": len(pages)}
    return bands


def _is_running(ln: dict, bands: dict) -> bool:
    if not bands:
        return False
    from difflib import SequenceMatcher
    k = _band_key(ln["bbox"])
    t = _squash(ln["text"])
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            b = bands.get((k[0] + dy, k[1] + dx))
            if not b:
                continue
            if t.isdigit() and len(t) <= 4:
                return True
            if t and b["rep"] and SequenceMatcher(None, t, b["rep"], autojunk=False).ratio() >= 0.5:
                return True
    return False


def body_frame(layer_lines: list[dict], ocr_lines: list[dict]) -> tuple[float, float] | None:
    """Left and right edges of the page's body column: from the text layer's lines when there are a few,
    otherwise from the OCR lines that run across the page. A twentieth of the lines at each edge is ignored,
    so one stray mark does not widen the column."""
    rows = [ln["bbox"] for ln in layer_lines] if len(layer_lines) >= 3 else \
        [ln["bbox"] for ln in ocr_lines if ln["bbox"][2] - ln["bbox"][0] > ln["bbox"][3] - ln["bbox"][1]]
    if len(rows) < 3:
        return None
    x0s, x1s = sorted(b[0] for b in rows), sorted(b[2] for b in rows)
    cut = len(rows) // 20
    return x0s[cut], x1s[len(x1s) - 1 - cut]


def tab_column(lines: list[dict], frame, ratio: float) -> tuple[float, float] | None:
    """The body frame kept clear of a column of upright margin tabs. Three or more upright pieces that share one
    narrow column beyond most of the body's line ends (or before most line starts) are section tabs; a stray
    horizontal reading inside that column (a piece of a tab) must not widen the body frame over them."""
    if not frame or not ratio:
        return frame
    up = [ln["bbox"] for ln in lines
          if (ln["bbox"][3] - ln["bbox"][1]) >= ratio * (ln["bbox"][2] - ln["bbox"][0]) > 0]
    rows = [ln["bbox"] for ln in lines if ln["bbox"][2] - ln["bbox"][0] > ln["bbox"][3] - ln["bbox"][1]]
    if len(up) < 3 or len(rows) < 3:
        return frame
    ends, starts = sorted(b[2] for b in rows), sorted(b[0] for b in rows)
    q_end, q_start = ends[(3 * len(ends)) // 4], starts[len(starts) // 4]
    x0, x1 = frame
    for side in ("right", "left"):
        col = [b for b in up if (b[0] >= q_end if side == "right" else b[2] <= q_start)]
        if len(col) < 3:
            continue
        lo, hi = min(b[0] for b in col), max(b[2] for b in col)
        if hi - lo > 3 * max(b[2] - b[0] for b in col):
            continue                                        # not one narrow column
        if side == "right" and x1 > lo:
            x1 = lo - 0.01
        if side == "left" and x0 < hi:
            x0 = hi + 0.01
    return (x0, x1)


def _is_margin(ln: dict, frame, ratio: float) -> bool:
    """Upright-standing text outside the body column: section tabs and marks printed in the outer margin.
    It stays in the page text; only the page verdict leaves it out (like running heads)."""
    if not frame or not ratio:
        return False
    x0, y0, x1, y1 = ln["bbox"]
    if (y1 - y0) < ratio * (x1 - x0):
        return False
    return x0 >= frame[1] or x1 <= frame[0]


def _in_tab_column(ln: dict, frame, tab_cols: list) -> bool:
    """A piece outside the body column that lies in the same column as the page's upright margin tabs (a
    stray letter of a tab, too short to look upright by itself) belongs to the tabs."""
    if not frame or not tab_cols:
        return False
    x0, _, x1, _ = ln["bbox"]
    if not (x0 >= frame[1] or x1 <= frame[0]):
        return False
    if any(min(x1, b[2]) - max(x0, b[0]) > 0.5 * (x1 - x0) for b in tab_cols):
        return True
    # the tab of the current part is often drawn wider (a coloured block reaching toward the body), so a
    # piece of it starts a little before the tabs' column: within three quarters of a tab width, same side
    right = [b for b in tab_cols if b[0] >= frame[1]]
    left = [b for b in tab_cols if b[2] <= frame[0]]
    if x0 >= frame[1] and right:
        return x0 >= min(b[0] for b in right) - 0.75 * max(b[2] - b[0] for b in right)
    if x1 <= frame[0] and left:
        return x1 <= max(b[2] for b in left) + 0.75 * max(b[2] - b[0] for b in left)
    return False


_MEANINGFUL = re.compile(r"[가-힣0-9A-Za-z]")


def _is_noise(ln: dict, secondary: list[dict] | None, korean: bool = True) -> bool:
    """A line that is probably part of a drawing: nothing but symbols, or read with low confidence by one
    engine while the other engine read nothing there."""
    t = _squash(ln["text"])
    if not _MEANINGFUL.search(t):
        return True
    # Korean documents: a short Latin-only token read with low confidence is almost always a drawing
    if korean and re.fullmatch(r"[A-Za-z'‘’|]{1,4}", t) and ln["conf"] is not None and ln["conf"] < 0.7:
        return True
    if secondary is None or ln["conf"] is None or ln["conf"] >= 0.6:
        return False
    return not any(gates._overlap(ln["bbox"], w["bbox"]) for w in secondary)


def assemble(page_row: dict, ocr: dict | None, settings: dict, engines_used: list[str], warnings=None,
             bands: dict | None = None) -> dict:
    """Combine the text layer and OCR of one page. ocr: {engine: [words in points]} (None: no OCR run)."""
    plan = page_row["plan"]
    g = settings["gates"]
    layer_lines = page_row.get("lines", []) if page_row.get("text_layer_usable") else []
    layer_boxes = [ln["bbox"] for ln in layer_lines]
    spans = [{"source": "text_layer", "bbox": ln["bbox"], "text": CID_RE.sub(UNKNOWN_GLYPH, ln["text"])}
             | {k: ln[k] for k in ("size", "bold") if k in ln} for ln in layer_lines]
    kept, covered_words = [], []
    out = {"page": page_row["page"], "plan": plan, "measured_chars": page_row.get("measured_chars", 0)
           if page_row.get("text_layer_usable") else 0, "warnings": list(warnings or [])}
    if page_row.get("measured_chars") and not page_row.get("text_layer_usable"):
        out["warnings"].append(f"글자층 글자 {page_row['measured_chars']}개를 쓰지 않음({'; '.join(page_row['reasons'])})")
    gate_rows = {}
    if plan in ("ocr", "mixed"):
        if not ocr or not engines_used:
            out.update(text="\n".join(s["text"] for s in spans), source="text_layer" if spans else "missing",
                       ocr_chars=0, spans=spans)
            out["chars"] = _nonspace(out["text"])
            reason = "OCR 엔진이 없어 그림 속 글자를 읽지 못함" if not engines_used else "OCR 결과 없음"
            out["quality"] = {"gate": "missing", "states": {}, "reasons": [reason]}
            out["tables"] = page_tables(page_row, bool(layer_lines), [], None)
            out["numbers"] = page_numbers(spans, out["tables"], None)
            return out
        primary = _mend_words(ocr.get(engines_used[0])) or []
        secondary = _mend_words(ocr.get(engines_used[1])) if len(engines_used) > 1 else None
        ocr_lines = _lines_of(primary)
        if layer_lines:
            reg = register(ocr_lines, layer_lines)
            out["registration"] = reg
            if reg["applied"]:
                out["warnings"].append(f"보이는 글자와 글자층의 위치가 어긋남(가로 {reg['dx']}pt, 세로 {reg['dy']}pt, "
                                       f"일치 줄 {reg['agreeing']}/{reg['matches']}): 글자층을 옮겨 대조함")
                layer_lines = _shift(layer_lines, reg["dx"], reg["dy"])
                layer_boxes = [ln["bbox"] for ln in layer_lines]
            elif reg["matches"] >= 3 and reg.get("agreeing", 0) < max(3, reg["matches"] // 2):
                out["warnings"].append("보이는 글자와 글자층의 위치 관계를 정하지 못함(일치 줄의 어긋남이 제각각)")
        for ln in ocr_lines:
            # word by word: a word the text layer already holds is not text again, only a cross-check
            run: list[dict] = []
            for w in ln["words"]:
                if layer_boxes and _covered(w["bbox"], layer_boxes) >= 0.5:
                    covered_words.append(w)
                    if run:
                        kept.append(_lines_of(run)[0])
                        run = []
                else:
                    run.append(w)
            if run:
                kept.append(_lines_of(run)[0])
        ocr_spans, gate_words, noise, margin = [], [], [], 0
        ratio = float(g.get("margin_vertical_ratio", 1.5) or 0)
        frame = tab_column(kept, body_frame(layer_lines, ocr_lines), ratio)
        # the side margin is beside the body's lines: a reading in the page's top or bottom tenth and beyond the
        # body's first or last line is a page number or a running line, judged with the page (guideline p38, p81
        # at 200 dpi: the page number '12' or '55', read 8 pt wide and 13 pt high, looked upright beside the
        # column and went unchecked). Section tabs run beside the body, inside those bands
        body = [ln["bbox"] for ln in layer_lines + kept if ln["bbox"][2] - ln["bbox"][0] > ln["bbox"][3] - ln["bbox"][1]
                and frame and ln["bbox"][0] < frame[1] and ln["bbox"][2] > frame[0]]
        ph = float(page_row.get("height") or 0)
        beside = kept
        if ph and len(body) >= 3:
            top, bottom = min(b[1] for b in body), max(b[3] for b in body)
            beside = [ln for ln in kept if not ((ln["bbox"][1] >= bottom and ln["bbox"][1] >= 0.9 * ph)
                                               or (ln["bbox"][3] <= top and ln["bbox"][3] <= 0.1 * ph))]
        tab_cols = [ln["bbox"] for ln in beside if _is_margin(ln, frame, ratio)]
        for ln in kept:
            span = {"source": "ocr", "engine": engines_used[0], "bbox": ln["bbox"], "text": ln["text"],
                    "conf": ln["conf"], "size": round(ln["bbox"][3] - ln["bbox"][1], 1), "words": ln["words"]}
            if _is_noise(ln, secondary, "kor" in str(settings.get("lang", ""))):
                noise.append({k: v for k, v in span.items() if k != "words"} | {"source": "ocr_noise"})
                continue
            at_margin = any(ln is b for b in beside) and (_is_margin(ln, frame, ratio)
                                                          or _in_tab_column(ln, frame, tab_cols))
            if _is_running(ln, bands or {}):
                # section tabs repeat at the same place on many pages, so they are also running marks; they
                # keep the margin flag too, so a reader can tell them from a running head in the body column
                span["running"] = True
                if at_margin:
                    span["margin"] = True
            elif at_margin:
                span["margin"] = True
                margin += 1
            else:
                gate_words += ln["words"]
            ocr_spans.append(span)
        # tables read by OCR: their cells replace the page reading inside the table (cell by cell, in row
        # order, with the cell's own second reading for the number check)
        free = [w for ln in kept for w in ln["words"]]
        chk = None
        if secondary:
            chk = [w for w in secondary if not (layer_boxes and _covered(w["bbox"], layer_boxes) >= 0.5)]
        out["tables"] = page_tables(page_row, bool(layer_lines), free, chk)
        if frame:
            # a grid wholly outside the body column is the strip of section tabs drawn as boxes, not a table:
            # its readings stay page lines, where the margin rule applies
            out["tables"] = [t for t in out["tables"] if not (
                any(c.get("source") in ("ocr", "mixed") for c in t["cells"])
                and (t["bbox"][0] >= frame[1] - 2 or t["bbox"][2] <= frame[0] + 2))]
        # a grid lower than the page's words holds no row of text: a banner drawn with a rounded box (guideline
        # p142 '이자소득 산정 예시', a 10 pt grid cut into five 'cells' through its letters, the stroke of 시 read
        # '1:'); its readings stay page lines. A one-row table is a line high and more, and stays
        hs = sorted(w["bbox"][3] - w["bbox"][1] for w in free if w["bbox"][3] > w["bbox"][1])
        if hs:
            mh = hs[len(hs) // 2]
            out["tables"] = [t for t in out["tables"] if not (
                any(c.get("source") in ("ocr", "mixed") for c in t["cells"])
                and t["bbox"][3] - t["bbox"][1] < mh)]
        word_boxes = [w["bbox"] for w in free + covered_words] + layer_boxes
        # a grid inside one word read on the page is that word's own strokes, not a table of rows: big title
        # letters cut into 'cells' (guideline p497 '제10편': the cell over '0' read '-', the page's 10 lost;
        # p142 '이자소득 산정 예시' at 10 pt, a line of the text layer). A real table of two rows or more never
        # sits within one word's or one line's box
        out["tables"] = [t for t in out["tables"] if not (
            any(c.get("source") in ("ocr", "mixed") for c in t["cells"]) and any(_within_word(t["bbox"], b)
                                                                               for b in word_boxes))]
        tboxes = [t["bbox"] for t in out["tables"] if any(c.get("source") in ("ocr", "mixed") for c in t["cells"])]
        if tboxes:
            ocr_tables = [t for t in out["tables"] if any(c.get("source") in ("ocr", "mixed") for c in t["cells"])]

            def in_table(b):
                return in_tables(b, ocr_tables)
            ocr_spans = [sp for sp in ocr_spans if not in_table(sp["bbox"])]
            gate_words = [w for w in gate_words if not in_table(w["bbox"])]
            for ti, t in enumerate(out["tables"]):
                for c in t["cells"]:
                    if c.get("source") in ("ocr", "mixed") and c.get("text"):
                        ocr_spans.append({"source": "ocr", "engine": engines_used[0], "bbox": c["bbox"],
                                          "text": c["text"].replace("\n", " "), "conf": c.get("conf"),
                                          "table": ti, "cell": [c["row"], c["col"]]})
            gate_rows["cells"] = gates.cell_numbers(out["tables"], g, secondary is not None)
        rot = next((w["rot"] for w in primary if w.get("rot")), None)
        if rot:
            out["deskew"] = {"angle": rot[0], "center": rot[1:]}
        if tboxes:
            # the engine's own line order is kept otherwise; turning boxes back for the order was measured
            # slightly worse on skewed copies (synthetic guideline skew3, Tesseract: emitted-text CER 0.0462 kept
            # vs 0.0497), so the rotation is only recorded (deskew) for scoring and for readers of result.json
            ocr_spans.sort(key=lambda sp: (round(sp["bbox"][1], 0), sp["bbox"][0]))
        gate_rows["numbers"] = gates.number_agreement(gate_words, secondary, primary, g)
        gate_rows["confidence"] = gates.confidence_gate(gate_words, g, gate_rows["numbers"].get("confirmed_lines"))
        gate_rows["format"] = gates.number_format(gate_words)
        if g.get("check_coverage", True):
            gate_rows["coverage"] = coverage.gate(_unread(page_row.get("uncovered", []), layer_boxes,
                                                          out["tables"], layer_lines), g)
        if covered_words:
            gate_rows["layer"] = gates.layer_agreement(covered_words, layer_lines, float(g.get("number_min_conf", 0.90)))
        if g.get("check_tables", True):
            gate_rows["table"] = gates.table_check(gate_words)
        spans = _merge_spans(spans, ocr_spans) if spans else ocr_spans
        if margin:
            out["warnings"].append(f"본문 밖 여백의 세로 글자 {margin}줄(편 표시 등)은 글자에 두고 쪽 판정에서 뺌")
        if noise:
            out["noise"] = noise
            out["warnings"].append(f"그림의 일부로 보고 뺀 OCR 줄 {len(noise)}개(글자 {sum(_nonspace(n['text']) for n in noise)})")
    if "tables" not in out:
        out["tables"] = page_tables(page_row, bool(layer_lines), [], None)
    out["numbers"] = page_numbers(spans, out["tables"], secondary if plan in ("ocr", "mixed") else None, g)
    for sp in spans:
        sp.pop("words", None)
    text = "\n".join(s["text"] for s in spans)
    ocr_chars = sum(_nonspace(s["text"]) for s in spans if s["source"] == "ocr")
    out.update(text=text, chars=_nonspace(text), ocr_chars=ocr_chars, spans=spans,
               source="ocr" if ocr_chars and not layer_lines else ("mixed" if ocr_chars else
                                                                    ("text_layer" if layer_lines else "empty")))
    out["gates"] = gate_rows
    out["quality"] = gates.verdict(out, g) if gate_rows else {"gate": "pass", "states": {}, "reasons": []}
    if page_row.get("assembled_chars") is not None and page_row.get("assembled_chars") != page_row.get("measured_chars"):
        out["quality"]["gate"] = "hold"
        out["quality"]["reasons"].append("글자층에서 줄로 모은 글자 수와 글리프 수가 다름")
    return out


def _rotation(pr: dict, reg: dict) -> list | None:
    """[angle, cx, cy]: the picture was turned by angle degrees about (cx, cy) page points before reading
    (deskew), or None. Boxes stay in page points as printed; this is only for reading order."""
    tr = pr.get("transform") or {}
    if not tr.get("inverse"):
        return None
    x0, y0, x1, y1 = reg["bbox"]
    return [float((pr.get("skew") or {}).get("angle", 0.0)), round((x0 + x1) / 2, 2), round((y0 + y1) / 2, 2)]


def upright(bbox, rot) -> tuple[float, float, float]:
    """(x, y, height) of a box's centre on the page as it was read: turned the way the picture was turned before
    reading (cv2.getRotationMatrix2D's sense, y down). Without a rotation, the box as it is."""
    x, y = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    if not rot:
        return x, y, bbox[3] - bbox[1]
    a, cx, cy = rot
    t = math.radians(a)
    c, s_ = math.cos(t), math.sin(t)
    ux = c * (x - cx) + s_ * (y - cy) + cx
    uy = -s_ * (x - cx) + c * (y - cy) + cy
    h = (bbox[3] - bbox[1]) - abs(s_) * (bbox[2] - bbox[0])   # the turned box is taller than the line
    return ux, uy, max(h, 0.3 * (bbox[3] - bbox[1]))


def _merge_spans(layer: list[dict], ocr: list[dict]) -> list[dict]:
    """Keep the text layer's reading order; put each OCR line before the first layer line below it."""
    out = list(layer)
    for s in sorted(ocr, key=lambda s: (s["bbox"][1], s["bbox"][0])):
        cy = (s["bbox"][1] + s["bbox"][3]) / 2
        idx = next((i for i, t in enumerate(out) if t["source"] == "text_layer" and t["bbox"][1] > cy), len(out))
        out.insert(idx, s)
    return out


# ---------------------------------------------------------------- OCR of one page with cache

TABLES_VERSION = 6
COVERAGE_VERSION = 7
GLYPHS_VERSION = 9


def page_numbers(spans: list[dict], tables_: list[dict], secondary, g: dict | None = None) -> list[dict]:
    """Every numeric token of the page (structure.py): text-layer lines, OCR words, table cells. A line that
    lies in a table gives its numbers through the table's cells, not twice."""
    tb = [t["bbox"] for t in tables_]

    def in_table(b):
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        return any(t[0] <= cx <= t[2] and t[1] <= cy <= t[3] for t in tb)
    out = []
    for i, sp in enumerate(spans):
        if "table" in sp or in_table(sp["bbox"]):
            continue
        if sp["source"] == "text_layer":
            rows = structure.line_numbers(sp["text"], sp["bbox"], "text_layer", None, "text_layer", None)
        else:
            rows = structure.word_numbers(sp.get("words") or [], secondary, g)
        for r in rows:
            r["line"] = i
            if sp.get("margin"):
                r["margin"] = True
            if sp.get("running"):
                r["running"] = True
        out += rows
    return out + structure.cell_numbers(tables_)


def page_tables(page_row: dict, usable: bool, ocr_words: list[dict], check_words: list[dict] | None) -> list[dict]:
    """Tables of one page. Vector-drawn tables (from the scan) keep their exact grid; their cells take the
    text layer's glyphs when the layer is usable, and OCR words where the layer has nothing (pictures of
    text inside a drawn table, or an unusable layer). Tables found only in the picture (scans) come from the
    OCR step; one that lies on a vector table is the same table and is dropped."""
    import copy
    from . import tables
    out = []
    glyphs = page_row.get("table_glyphs", []) if usable else []
    for vt in page_row.get("tables", []):
        t = copy.deepcopy(vt)
        if ocr_words or not usable:
            # the layer's glyphs where it has them; OCR only in cells the layer leaves empty
            tables.fill(t, glyphs, "text_layer" if usable else "ocr")
            o = tables.fill(copy.deepcopy(vt), [dict(w, src="ocr") for w in ocr_words], "ocr")
            c2 = tables.fill(copy.deepcopy(vt), [dict(w, src="ocr") for w in check_words], "ocr") \
                if check_words else None
            for i, (c, oc) in enumerate(zip(t["cells"], o["cells"])):
                if not c["text"] and oc["text"]:
                    c.update(text=oc["text"], source="ocr", conf=oc.get("conf"))
                    if c2 is not None:
                        c["check_text"] = c2["cells"][i]["text"]
            srcs = {c["source"] for c in t["cells"] if c["text"]}
            t["source"] = srcs.pop() if len(srcs) == 1 else ("mixed" if srcs else t["source"])
        out.append(t)
    for rt in page_row.get("raster_tables", []):
        if any(_iou(rt["bbox"], t["bbox"]) > 0.5 for t in out):
            continue
        out.append(rt)
    out.sort(key=lambda t: (t["bbox"][1], t["bbox"][0]))
    return [tables.public(t) for t in out]


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def _settings_key(settings: dict, names: list[str], status: dict, dpi: int) -> str:
    parts = {"dpi": dpi, "render": settings["render"], "prep": prep.settings_of(settings),
             "tables": [TABLES_VERSION, settings.get("tables")],
             "coverage": [COVERAGE_VERSION, settings.get("coverage"), settings["gates"].get("check_coverage", True)],
             "glyphs": [GLYPHS_VERSION, settings.get("glyphs")],
             "engines": {n: settings["engines"].get(n) for n in names},
             "versions": {n: status.get(n, {}).get("version") for n in names}, "kit": __version__}
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def in_tables(b, tables_: list[dict]) -> bool:
    """The box's centre lies inside one of the tables: inside its outline (four corners) when the table was
    found in a turned picture, else inside its box."""
    from .tables import _inside
    pt = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    return any(_inside(pt, t.get("outline") or t["bbox"]) for t in tables_)


_ITEM = re.compile(r"^\s*[\[(（]?\s*(\d{1,3}|[①-⑳❶-➓])\s*[.)．）]?")


def _item_numbers(text: str) -> int:
    """How many lines of a cell's reading open with a number (an item number '1.', '2)', '(3)', '①'): a mark
    left out before a word stands for one of these, not for a number inside a sentence ('제40조')."""
    return sum(1 for ln in text.splitlines() if _ITEM.match(ln))


def _layer_badge(b: list, layer_lines: list) -> bool:
    """A badge whose figure the text layer holds (guideline p47 and 21 more mixed pages: the section number
    '1' of '1 급여신청 주체' is text in the layer, drawn white on the pink square that starts left of it): a
    layer line opening with a figure that starts inside the badge and shares at least half its height."""
    bh = b[3] - b[1]
    for ln in layer_lines:
        lb = ln.get("bbox") or [0, 0, 0, 0]
        ov = min(b[3], lb[3]) - max(b[1], lb[1])
        if bh > 0 and ov >= 0.5 * min(bh, lb[3] - lb[1]) and b[0] <= lb[0] < b[2] \
                and re.match(r"\s*[0-9①-⑳❶-❿➀-➓]", ln.get("text") or ""):
            return True
    return False


def _unread(pieces: list[dict], layer_boxes: list, tables_: list[dict], layer_lines: list | None = None) -> list[dict]:
    """Pieces of unread ink (page points) that no other reading of the page holds: half or more under a text
    layer line, or inside a table cell that has text (a cell read again on its own), and they are read. A
    digit-shaped mark left out before a word (kind 'mark') inside a cell is held by the cell only when as many
    lines of the cell's reading open with a number as the cell has such marks (numbers inside sentences, such
    as '제40조' in the same form, do not count): a form drawn as one big cell
    ('1. 성명:' .. '5. 제출용도:', guideline p457) read again without its item numbers still loses them."""
    cells = [c for t in tables_ for c in t.get("cells", []) if (c.get("text") or "").strip()]

    def cell_of(b):
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        for k, c in enumerate(cells):
            cb = c["bbox"]
            if cb[0] <= cx <= cb[2] and cb[1] <= cy <= cb[3]:
                return k
        return None
    marks: dict = {}
    for p in pieces:
        if p.get("kind") == "mark":
            k = cell_of(p["bbox"])
            if k is not None:
                marks[k] = marks.get(k, 0) + 1
    out = []
    for p in pieces:
        b = p["bbox"]
        if layer_boxes and _covered(b, layer_boxes) >= 0.5:
            continue
        if p.get("kind") == "badge" and layer_lines and _layer_badge(b, layer_lines):
            continue
        k = cell_of(b)
        if k is not None:
            if p.get("kind") != "mark" or _item_numbers(cells[k].get("text") or "") >= marks[k]:
                continue
        out.append(p)
    return out


def check_pair(settings: dict, names: list[str]) -> bool:
    """True when the number check can reuse the first reading's lines: ppocr first, ppocr_num second, and
    ppocr's check model is ppocr_num's (hash-checked) recognizer in the same folder with the same detector."""
    if names[:2] != ["ppocr", "ppocr_num"]:
        return False
    a, b = settings["engines"].get("ppocr", {}), settings["engines"].get("ppocr_num", {})
    return bool(a.get("check_rec")) and a.get("check_rec") == b.get("rec") and \
        a.get("models_dir") == b.get("models_dir") and a.get("det") == b.get("det") and \
        settings.get("fast_check", True)


def _runner(runners: dict, settings: dict, name: str, check: bool, threads: int):
    key = (name, check)
    if key not in runners:
        runners[key] = (engines.Ppocr(settings["engines"].get(name, {}), settings, name, check=check, threads=threads)
                        if name == "ppocr" else engines.build(settings, name))
    return runners[key]


def ocr_page(work, doc_id: str, pdf: str, page_row: dict, settings: dict, status: dict, names: list[str],
             dpi: int, runners: dict, threads: int = 0, render_lock=None) -> tuple[dict, list[str]]:
    d = store.doc_dir(work, doc_id)
    pair = check_pair(settings, names)
    key = _settings_key(settings, names, status, dpi) + ("c" if pair else "")
    cache = d / "ocr" / f"p{page_row['page']:04d}.json"
    old = store.read_json(cache)
    if old and old.get("key") == key:
        return old["words"], old.get("warnings", []), old.get("tables", []), old.get("uncovered", [])
    popts = prep.settings_of(settings)
    src_dpi = prep.source_dpi(page_row)
    rdpi = dpi
    if src_dpi and src_dpi < float(popts["lowres_dpi"]):
        rdpi = max(72, min(dpi, int(round(src_dpi))))   # no renderer enlargement; prep enlarges with Lanczos
    if render_lock is not None:
        with render_lock:
            rendered = raster.render(settings, status, pdf, page_row, d / "img", rdpi)
    else:
        rendered = raster.render(settings, status, pdf, page_row, d / "img", rdpi)
    preps = []
    for reg in rendered["regions"]:
        pr = prep.prepare(reg["path"], popts, src_dpi if reg.get("renderer") != "embedded" else None, reg["dpi"])
        preps.append(pr)
        rendered["warnings"] += pr["notes"]
    words = {}
    seconds = {}
    found_tables: list[dict] = []
    uncovered: list[dict] = []
    check_cov = settings["gates"].get("check_coverage", True)
    roman_one = (settings.get("glyphs") or {}).get("roman_one", True)
    ring_zero = (settings.get("glyphs") or {}).get("ring_zero", True)
    badges = (settings.get("glyphs") or {}).get("badges", True)
    bar_rule = (settings.get("glyphs") or {}).get("bar_rule", True)
    todo = names[:1] if pair else names
    for n in todo:
        eng = _runner(runners, settings, n, pair and n == "ppocr", threads)
        allw, chk = [], []
        t0 = time.time()
        for i, (reg, pr) in enumerate(zip(rendered["regions"], preps)):
            dpi_eff = reg["dpi"] * (pr["transform"] or {}).get("scale", 1.0)
            res = eng.recognize(pr["path"], dpi_eff, check=True) if pair else eng.recognize(pr["path"], dpi_eff)
            gray = None
            if roman_one or ring_zero or badges or bar_rule or (n == todo[0] and check_cov):
                try:
                    gray = prep._load_gray(pr["path"])
                except Exception as e:  # noqa: BLE001  (the checks on the picture are extra)
                    rendered["warnings"].append(f"그림 다시 읽기 실패: {type(e).__name__}: {e}")
            if roman_one and gray is not None:
                glyphs.roman_one(res["words"], gray)          # 'Ⅰ.' read as '1.' (glyphs.py)
            if ring_zero and gray is not None:
                glyphs.ring_zero(res["words"], gray)          # '○ 3개월' read as '03개월' (glyphs.py)
            if bar_rule and gray is not None:
                glyphs.bar_rule(res["words"], gray)           # '차례 | CONTENTS': the rule read '1' by the check
            if badges and pair and gray is not None:
                _badges(eng, pr, res, gray, rendered["warnings"])  # ❶, a white figure in a pink square
            rot = _rotation(pr, reg)
            for w in raster.to_points(prep.map_words(res["words"], pr["transform"]), reg):
                w["line"] = f"r{i}.{w['line']}"
                if rot:
                    w["rot"] = rot
                allw.append(w)
            for w in raster.to_points(prep.map_words(res.get("check", []), pr["transform"]), reg):
                w["line"] = f"r{i}.{w['line']}"
                if rot:
                    w["rot"] = rot
                chk.append(w)
            if n == todo[0] and check_cov and gray is not None:
                # dark marks no word box covers: a line the detector missed (both readings use its boxes)
                try:
                    pieces = coverage.uncovered(gray, [w["bbox"] for w in res["words"]],
                                                settings.get("coverage")) + res.get("badges_unread", [])
                    for p in raster.to_points(prep.map_words(pieces, pr["transform"]), reg):
                        uncovered.append({"bbox": p["bbox"], "fill": p["fill"]} | ({"kind": p["kind"]} if p.get("kind") else {}))
                except Exception as e:  # noqa: BLE001  (an extra check; the reading stands without it)
                    rendered["warnings"].append(f"읽지 못한 글자 찾기 실패: {type(e).__name__}: {e}")
            if n == todo[0] and settings.get("tables", {}).get("raster", True):
                try:
                    found_tables += raster_tables(pr, reg, res, settings, eng, pair)
                except Exception as e:  # noqa: BLE001  (table finding is extra; the page text stands without it)
                    rendered["warnings"].append(f"그림 속 표 선 찾기 실패: {type(e).__name__}: {e}")
        words[n] = allw
        seconds[n] = round(time.time() - t0, 2)
        if pair:
            words["ppocr_num"] = chk
    rec = {"key": key, "page": page_row["page"], "renderer": rendered["renderer"], "tried": rendered["tried"],
           "regions": [{k: v for k, v in r.items() if k != "path"} | {"file": Path(r["path"]).name,
                        "prep": {"notes": pr["notes"], "skew": pr.get("skew"),
                                 "scale": (pr["transform"] or {}).get("scale", 1.0)}}
                       for r, pr in zip(rendered["regions"], preps)],
           "source_dpi": src_dpi,
           "check": "same_box" if pair else "separate", "seconds": seconds,
           "warnings": rendered["warnings"], "words": words, "tables": found_tables, "uncovered": uncovered,
           "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    store.write_json(cache, rec)
    return words, rendered["warnings"], found_tables, uncovered


def _badges(eng, pr: dict, res: dict, gray, warnings: list) -> int:
    """Figures printed light on a solid mark at a line's start (❶, a section number in a coloured square),
    which the reading left out: cut out, set dark on white in one strip, read again by both models, and put
    back only where both read the same one or two digits (glyphs.py)."""
    try:
        found = glyphs.find_badges(gray, res["words"])
        if not found:
            return 0
        strip, rows = glyphs.badge_strip(found)
        path = str(pr["path"]) + ".badges.png"
        prep._save(path, strip)
        again = eng.recognize(path, 300, check=True)
        n = glyphs.apply_badges(res["words"], res.setdefault("check", []), found, again["words"],
                                again.get("check", []), rows)
        res["badges_unread"] = [{"bbox": list(b["bbox"]), "fill": 1.0, "kind": "badge"} for b in found
                                if b.get("unread")]
        return n
    except Exception as e:  # noqa: BLE001  (an extra reading; the page stands without it)
        warnings.append(f"번호 표시 다시 읽기 실패: {type(e).__name__}: {e}")
        return 0


def _within_word(tb: list, wb: list) -> bool:
    """A table box that one word's box covers for at least seven tenths of its width and of its height."""
    w = min(tb[2], wb[2]) - max(tb[0], wb[0])
    h = min(tb[3], wb[3]) - max(tb[1], wb[1])
    return w > 0 and h > 0 and w >= 0.7 * (tb[2] - tb[0]) and h >= 0.7 * (tb[3] - tb[1])


def mark_lost(cells: list[dict], before: list[str]) -> None:
    """A number the page reading had in table cells and the cells' own reading lost (holdout p486: '1)', '2)'
    of a form's notes gone from both readings of the cell) stays a question: the cell gets numbers_lost and
    the cell check fails on it. Counted over the cells read again together, so a figure the page reading put
    in one cell and the cell reading in the next is not taken for a loss."""
    from collections import Counter
    had = [Counter(gates.numbers(t)) for t in before]
    lost = sum(had, Counter()) - sum((Counter(gates.numbers(c["text"])) for c in cells), Counter())
    for c, h in zip(cells, had):
        gone = h & lost
        if gone and c.get("reread"):
            c["numbers_lost"] = sorted(gone.elements())
            lost -= gone


def raster_tables(pr: dict, reg: dict, res: dict, settings: dict, eng=None, pair: bool = False) -> list[dict]:
    """Ruled tables in one OCR region: lines found in the prepared (straightened) picture, cells filled with
    the words read there, then every box taken back to page points. In the same-box two-reading mode each
    cell also gets the second reading's text (check_text), so a cell's figures can be compared.

    Cells the page reading handled badly are read again on their own (settings tables.reread): 'suspect'
    (default) = a cell with ink but no text, a word running over the cell's side, or a word below the low
    confidence mark; 'all'; 'none'. The cells' pictures (inside the ruling) are stacked into one picture with
    white space between them and read in one engine call, so ruling lines no longer touch the letters."""
    import copy
    from . import tables
    gray = prep._load_gray(pr["path"])
    tr = pr["transform"] or {}
    scale = float(tr.get("scale", 1.0))
    x0, _y0, x1, _y1 = reg["bbox"]
    k = reg["pixels"][0] * scale / max(1e-6, x1 - x0)          # prepared pixels per point
    topt = {**{"tol": 2.5}, **(settings.get("tables") or {})}
    segs = [[v / k for v in sg] for sg in tables.raster_segments(gray, k, topt)]
    found = tables.find_tables(segs, tol=float(topt["tol"]))
    if not found:
        return []

    def items(ws):
        return [{"text": w["text"], "bbox": [v / k for v in w["bbox"]], "conf": w.get("conf")} for w in ws]

    out = []
    low = float(settings["gates"].get("word_low_conf", 0.8))
    policy = str(topt.get("reread", "suspect"))
    # a grid of one row in a picture is almost always letter strokes, underlines or arrows that happen to
    # meet (real guideline 2c9a698db1db: 1-row "tables" 5 to 20 pt high made 14 pages fail the cell check);
    # its words stay in the page reading, where the number checks still see them
    min_rows = int(topt.get("raster_min_rows", 2))
    found = [t for t in found if t["rows"] >= min_rows]
    for ti, t in enumerate(found):
        tables.fill(t, items(res["words"]), "ocr")
        if res.get("check"):
            c2 = tables.fill(copy.deepcopy(t), items(res["check"]), "ocr")
            for c, cc in zip(t["cells"], c2["cells"]):
                c["check_text"] = cc["text"]
        if eng is not None and policy != "none":
            redo = [c for c in t["cells"] if policy == "all" or c.get("straddle")
                    or (c.get("conf") is not None and c["conf"] < low)
                    or (not c["text"] and tables.ink(gray, [v * k for v in c["bbox"]]))]
            if redo:
                sheet = Path(pr["path"]).with_name(Path(pr["path"]).stem + f"-t{ti}-cells.png")
                bands = tables.cell_sheet(gray, [[v * k for v in c["bbox"]] for c in redo], k, sheet)
                r2 = eng.recognize(str(sheet), reg["dpi"] * scale, check=True) if pair else \
                    eng.recognize(str(sheet), reg["dpi"] * scale)
                texts = tables.read_sheet(bands, r2["words"])
                checks = tables.read_sheet(bands, r2.get("check", [])) if pair else None
                before = [c["text"] for c in redo]
                for j, c in enumerate(redo):
                    txt, conf = texts[j]
                    if txt or not c["text"]:
                        c["text"], c["conf"] = txt, conf
                        c["reread"] = True
                        c.pop("straddle", None)
                        if checks is not None:
                            c["check_text"] = checks[j][0]
                mark_lost(redo, before)
        for c in t["cells"]:
            if tables.shaded(gray, [v * k for v in c["bbox"]]):
                c["shaded"] = True
        tables.mark_header(t)

        def back(b):
            w = prep.map_words([{"text": "", "bbox": [v * k for v in b]}], pr["transform"])
            return raster.to_points(w, reg)[0]["bbox"]
        for c in t["cells"]:
            c["bbox"] = back(c["bbox"])
        if tr.get("inverse"):
            # the picture was turned: the table's box taken back is the upright hull of a tilted table and
            # reaches over the lines just above and below it; keep the four true corners too
            tx0, ty0, tx1, ty1 = t["bbox"]
            t["outline"] = [back([x, y, x, y])[:2] for x, y in ((tx0, ty0), (tx1, ty0), (tx1, ty1), (tx0, ty1))]
        t["bbox"] = back(t["bbox"])
        t.pop("xs", None)
        t.pop("ys", None)
        out.append(t)
    return out


def workers_for(settings: dict, pages: int) -> tuple[int, int]:
    """(engine processes, ONNX threads each). 'auto': half the logical processors, 1 to 4."""
    import os
    cpus = os.cpu_count() or 1
    want = (settings.get("parallel") or {}).get("workers", "auto")
    n = max(1, min(4, cpus // 2)) if want in (None, "", "auto") else max(1, int(want))
    n = max(1, min(n, pages))
    threads = int(settings["engines"].get("ppocr", {}).get("threads") or 0)
    if n > 1 and threads <= 0:
        threads = max(1, cpus // n)
    return n, threads


# ---------------------------------------------------------------- document

def scan_pdf(work, pdf: str, pages=None) -> dict:
    sc = pdfscan.scan(pdf, pages)
    d = store.doc_dir(work, sc["doc_id"])
    store.write_json(d / "scan.json", pdfscan.public(sc))
    return {"doc_dir": str(d), **pdfscan.summary(sc)}


def parse_pages(spec) -> list[int] | None:
    if spec in (None, "", "all"):
        return None
    if isinstance(spec, list):
        return [int(x) for x in spec]
    out = []
    for part in str(spec).split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            out += list(range(int(a), int(b) + 1))
        elif part:
            out.append(int(part))
    return out


def run(work, pdf: str, pages=None, engine_names: str | None = None, dpi: int | None = None,
        force_ocr: bool = False, progress=None) -> dict:
    """Full extraction. pages: '1-10,77' or None for all. force_ocr: OCR text_layer pages too."""
    t0 = time.time()
    settings = config.load(work)
    dpi = int(dpi or settings.get("dpi", 300))
    status = engines.check_all(settings)
    try:
        names = engines.choose(settings, status, engine_names)
    except engines.EngineError as e:
        if engine_names:
            raise
        names, choose_error = [], str(e)
    else:
        choose_error = None
    sc = pdfscan.scan(pdf, None)
    doc_id = sc["doc_id"]
    d = store.doc_dir(work, doc_id)
    store.write_json(d / "scan.json", pdfscan.public(sc))
    wanted = set(parse_pages(pages) or [p["page"] for p in sc["pages"]])
    out_pages, errors = [], []
    todo = [p for p in sc["pages"] if p["page"] in wanted]
    read = {}
    need = [p for p in todo if names and (p["plan"] in ("ocr", "mixed") or (force_ocr and p["plan"] == "text_layer"))]
    nworkers, threads = workers_for(settings, len(need))
    import threading
    from concurrent.futures import ThreadPoolExecutor
    local = threading.local()
    all_runners: list[dict] = []
    lock = threading.Lock()
    render_lock = threading.Lock()
    done = [0]

    def one(prow):
        if force_ocr and prow["plan"] == "text_layer":
            prow = dict(prow, plan="mixed")
        ocr, warn = None, []
        if prow["plan"] in ("ocr", "mixed") and names:
            if not hasattr(local, "runners"):
                local.runners = {}
                with lock:
                    all_runners.append(local.runners)
            try:
                ocr, warn, rtab, unc = ocr_page(work, doc_id, pdf, prow, settings, status, names, dpi,
                                                local.runners, threads, render_lock)
                if rtab:
                    prow = dict(prow, raster_tables=rtab)
                if unc:
                    prow = dict(prow, uncovered=unc)
            except (raster.RenderError, engines.EngineError, OSError) as e:
                with lock:
                    errors.append({"page": prow["page"], "error": str(e)})
                warn = [f"OCR 실패: {e}"]
        with lock:
            done[0] += 1
            if progress and (done[0] % 5 == 0 or done[0] == len(todo)):
                progress(f"{done[0]}/{len(todo)}쪽 (p.{prow['page']})")
        return prow["page"], (prow, ocr, warn)

    try:
        if nworkers > 1:
            with ThreadPoolExecutor(max_workers=nworkers) as ex:
                for page_no, item in ex.map(one, todo):
                    read[page_no] = item
        else:
            for prow in todo:
                page_no, item = one(prow)
                read[page_no] = item
    finally:
        for rs in all_runners:
            for r in rs.values():
                if hasattr(r, "close"):
                    r.close()
    bands = running_bands(_cached_primary(work, doc_id, names))
    for prow, ocr, warn in read.values():
        out_pages.append(assemble(prow, ocr, settings, names if ocr else [], warn, bands))
    toc = None
    entries = [o for o in sc.get("outlines", []) if o.get("page") and o.get("title")]
    if entries and settings["gates"].get("check_toc", True):
        toc = gates.toc_check(entries, {p["page"]: p["text"] for p in out_pages})
    result = {
        "schema": "local-ocr/1", "kit": __version__, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": sc["source"], "doc_id": doc_id, "dpi": dpi,
        "engines": {"used": names, "choose_error": choose_error,
                    "status": {k: {kk: v.get(kk) for kk in ("usable", "version", "reason")} |
                               {"hash": (v.get("hash") or {}).get("state", v.get("state"))}
                               for k, v in status.items()}},
        "scan": pdfscan.summary(sc), "toc": toc, "errors": errors,
        "bookmarks": [{"title": o["title"], "page": o["page"], "level": o.get("level")}
                      for o in sc.get("outlines", []) if o.get("title")],
        "parallel": {"workers": nworkers, "threads_each": threads, "ocr_pages": len(need),
                     "check": "same_box" if check_pair(settings, names) else ("separate" if len(names) > 1 else "none")},
        "seconds": round(time.time() - t0, 1), "pages": out_pages,
    }
    write_outputs(work, result)
    return summarize(result, d)


def _cached_primary(work, doc_id: str, names: list[str]) -> dict[int, list[dict]]:
    """Primary-engine words of every page read so far (all runs), for running heads."""
    if not names:
        return {}
    out = {}
    for f in sorted((store.doc_dir(work, doc_id) / "ocr").glob("p*.json")):
        rec = store.read_json(f) or {}
        if names[0] in rec.get("words", {}):
            out[rec["page"]] = rec["words"][names[0]]
    return out


def write_outputs(work, result: dict) -> None:
    d = store.doc_dir(work, result["doc_id"])
    old = store.read_json(d / "result.json")
    if old and old.get("source", {}).get("sha256") == result["source"]["sha256"]:
        # a partial run (pages=...) updates only its pages
        keep = {p["page"]: p for p in old.get("pages", [])}
        for p in result["pages"]:
            keep[p["page"]] = p
        result = dict(result, pages=[keep[k] for k in sorted(keep)])
    lines = {p["page"]: page_lines(p) for p in result["pages"]}
    hd = structure.headings([{"page": k, "lines": v} for k, v in lines.items()], result.get("bookmarks", []),
                            (config.load(work).get("structure") or {}))
    for p in result["pages"]:
        p["headings"] = hd.get(p["page"], [])
    store.write_json(d / "result.json", result)
    store.write_json(d / "pages.json", export_pages(result))
    store.write_json(d / "pages-2.json", export_pages2(result, lines))
    for p in result["pages"]:
        store.write_text(d / "pages" / f"p{p['page']:04d}.md", page_markdown(p))
    store.write_text(d / "index.md", index_markdown(result))


def export_pages(result: dict) -> dict:
    """The page contract for welfare-rule-audit (rulekit guideline ingest)."""
    rows = []
    for p in result["pages"]:
        rows.append({"page": p["page"], "text": p["text"], "source": p["source"], "plan": p["plan"],
                     "chars": p["chars"], "measured_chars": p["measured_chars"], "ocr_chars": p["ocr_chars"],
                     "quality": {"gate": p["quality"]["gate"], "reasons": p["quality"]["reasons"]},
                     "warnings": p.get("warnings", []),
                     "spans": [{k: s.get(k) for k in ("source", "engine", "bbox", "conf") if s.get(k) is not None}
                               | {"chars": _nonspace(s["text"])} for s in p["spans"]]})
    return {"schema": "local-ocr/pages-1", "doc_id": result["doc_id"], "source": result["source"],
            "engines": result["engines"]["used"], "coordinates": "pt, 쪽 CropBox 왼쪽 위 원점",
            "pages": rows}


def page_lines(p: dict) -> list[dict]:
    """pages-2 lines[]: every text span of the page in reading order, with where it came from."""
    tb = [t["bbox"] for t in p.get("tables", [])]
    out = []
    for i, sp in enumerate(p.get("spans", [])):
        row = {"text": sp["text"], "bbox": sp["bbox"], "source": sp["source"], "conf": sp.get("conf")}
        if sp.get("engine"):
            row["engine"] = sp["engine"]
        for k in ("size", "bold", "margin", "running"):
            if sp.get(k):
                row[k] = sp[k]
        if sp.get("source") == "ocr" and sp.get("size"):
            row["size_basis"] = "box_height"
        if "table" in sp:
            row["table"], row["cell"] = sp["table"], sp["cell"]
        else:
            cx, cy = (sp["bbox"][0] + sp["bbox"][2]) / 2, (sp["bbox"][1] + sp["bbox"][3]) / 2
            ti = next((j for j, t in enumerate(tb) if t[0] <= cx <= t[2] and t[1] <= cy <= t[3]), None)
            if ti is not None:
                row["table"] = ti
        out.append(row)
    return out


PAGES2 = "local-ocr/pages-2"


def export_pages2(result: dict, lines: dict | None = None) -> dict:
    """The pages-2 contract (welfare-rule-audit design 8.1): everything pages-1 has, and per page lines[],
    numbers[], tables[], headings[] and gate; per document bookmarks[]. Schema: schema/pages-2.schema.json."""
    base = export_pages(result)
    by = {p["page"]: p for p in result["pages"]}
    rows = []
    for r in base["pages"]:
        p = by[r["page"]]
        q = p["quality"]
        rows.append(dict(r, lines=(lines or {}).get(r["page"]) or page_lines(p),
                         numbers=p.get("numbers", []),
                         tables=p.get("tables", []),
                         headings=[{k: h.get(k) for k in ("text", "level", "level_basis", "basis", "bbox", "line",
                                                          "style", "raw") if k != "raw" or "raw" in h}
                                   for h in p.get("headings", [])],
                         gate={"result": q["gate"], "reasons": q["reasons"], "states": q.get("states", {})}))
    return {"schema": PAGES2, "doc_id": base["doc_id"], "source": base["source"], "page_count": base["source"]["pages"],
            "engines": base["engines"], "coordinates": base["coordinates"], "kit": result.get("kit"),
            "bookmarks": result.get("bookmarks", []), "pages": rows}


def page_markdown(p: dict) -> str:
    q = p["quality"]
    head = [f"# p.{p['page']}", "",
            f"- 계획: {p['plan']} / 출처: {p['source']} / 품질: {q['gate']}",
            f"- 글자: 전체 {p['chars']} = 글자층 {p['chars'] - p['ocr_chars']} + OCR {p['ocr_chars']} "
            f"(PDF에서 잰 글자층 {p['measured_chars']})"]
    for r in q["reasons"]:
        head.append(f"- 보류 사유: {r}")
    for w in p.get("warnings", []):
        head.append(f"- 주의: {w}")
    body = []
    for s in p["spans"]:
        mark = "" if s["source"] == "text_layer" else f"  <!-- ocr {s.get('engine')} conf={s.get('conf')} -->"
        body.append(s["text"] + mark)
    return "\n".join(head + ["", "---", ""] + body) + "\n"


def index_markdown(result: dict) -> str:
    from collections import Counter
    pages = result["pages"]
    gates_c = Counter(p["quality"]["gate"] for p in pages)
    src_c = Counter(p["source"] for p in pages)
    lines = [f"# {result['source']['name']}", "",
             f"- sha256: {result['source']['sha256']}", f"- 쪽: {result['source']['pages']} (이번 결과 {len(pages)})",
             f"- 엔진: {', '.join(result['engines']['used']) or '없음'}",
             f"- 품질: " + ", ".join(f"{k} {v}" for k, v in sorted(gates_c.items())),
             f"- 출처: " + ", ".join(f"{k} {v}" for k, v in sorted(src_c.items())), "",
             "| 쪽 | 계획 | 출처 | 품질 | 사유 |", "|---|---|---|---|---|"]
    for p in pages:
        if p["quality"]["gate"] != "pass" or p["source"] in ("ocr", "mixed", "missing"):
            lines.append(f"| {p['page']} | {p['plan']} | {p['source']} | {p['quality']['gate']} | "
                         f"{'; '.join(p['quality']['reasons'])[:200]} |")
    return "\n".join(lines) + "\n"


def summarize(result: dict, d: Path) -> dict:
    from collections import Counter
    pages = result["pages"]
    return {"doc_id": result["doc_id"], "doc_dir": str(d), "pages": len(pages),
            "engines": result["engines"]["used"], "choose_error": result["engines"]["choose_error"],
            "quality": dict(Counter(p["quality"]["gate"] for p in pages)),
            "source": dict(Counter(p["source"] for p in pages)),
            "hold_pages": [p["page"] for p in pages if p["quality"]["gate"] == "hold"][:200],
            "missing_pages": [p["page"] for p in pages if p["quality"]["gate"] == "missing"][:200],
            "errors": result["errors"][:20], "seconds": result["seconds"],
            "outputs": {"pages_json": str(d / "pages.json"), "pages2_json": str(d / "pages-2.json"),
                        "result_json": str(d / "result.json"),
                        "index_md": str(d / "index.md")}}


# ---------------------------------------------------------------- single image, bench, toc

def ocr_image(work, image: str, engine_names: str | None = None, dpi: int = 300) -> dict:
    settings = config.load(work)
    status = engines.check_all(settings)
    names = engines.choose(settings, status, engine_names)
    res = {}
    pair = check_pair(settings, names)
    for n in (names[:1] if pair else names):
        runners: dict = {}
        eng = _runner(runners, settings, n, pair, 0)
        try:
            res[n] = eng.recognize(image, dpi, check=True) if pair else eng.recognize(image, dpi)
        finally:
            if hasattr(eng, "close"):
                eng.close()
    if pair:
        res["ppocr_num"] = {"words": res[names[0]].pop("check", [])}
    prim = res[names[0]]["words"] if names else []
    sec = res[names[1]]["words"] if len(names) > 1 else None
    g = settings["gates"]
    agreement = gates.number_agreement(prim, sec, None, g)
    gate_rows = {"confidence": gates.confidence_gate(prim, g, agreement.get("confirmed_lines")), "numbers": agreement,
                 "format": gates.number_format(prim), "table": gates.table_check(prim)}
    return {"image": image, "engines": names, "text": {n: "\n".join(l["text"] for l in _lines_of(r["words"]))
                                                       for n, r in res.items()},
            "words": {n: r["words"] for n, r in res.items()}, "gates": gate_rows,
            "quality": gates.verdict({"gates": gate_rows}, g)}


def _edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


_NORM = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-", "－": "-", "·": "·",
                       "ㆍ": "·", "∙": "·", "（": "(", "）": ")", "，": ",", "：": ":"})


def _norm(s: str) -> str:
    """Spaces removed, quote/dash/full-width forms unified: what the CER compares."""
    return re.sub(r"\s+", "", s.translate(_NORM))


def read_gt(path) -> list[str]:
    """A ground-truth file: one printed line per line; lines starting with # are notes."""
    return [ln.strip() for ln in Path(path).read_text(encoding="utf-8-sig").splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]


def _substr_distance(ref: str, hyp: str) -> int:
    """Fewest edits that turn ref into some stretch of hyp (an OCR line may hold two printed lines side by side)."""
    prev = [0] * (len(hyp) + 1)
    for i, ca in enumerate(ref, 1):
        cur = [i]
        for j, cb in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return min(prev)


def score_lines(gt_lines: list[str], words: list[dict]) -> dict:
    """Each ground-truth line against the OCR line closest to it (text the ground truth leaves out, such as
    logos or side tabs, is not counted against the engine). Missing lines count as all wrong.
    Lenient by design: one OCR line may serve two ground-truth lines, and order is not checked, so this CER is
    a lower bound on what a reader would see (reading order is checked separately by the page gates)."""
    lines: dict = {}
    for w in words:
        lines.setdefault(w["line"], []).append(w)
    hyp = [_norm("".join(x["text"] for x in sorted(ws, key=lambda x: x["bbox"][0]))) for ws in lines.values()]
    errs = chars = 0
    worst = []
    for g in gt_lines:
        ref = _norm(g)
        if not ref:
            continue
        best = min((_substr_distance(ref, h) for h in hyp if h), default=len(ref))
        # a stretch that needs half the line or more in edits is not this line: count it as missing, so a
        # missing line cannot score by matching a common word ("급여") inside another line
        best = len(ref) if best * 2 >= len(ref) else best
        errs += best
        chars += len(ref)
        if best:
            worst.append({"line": g, "errors": best})
    worst.sort(key=lambda x: -x["errors"] / max(1, len(_norm(x["line"]))))
    return {"chars": chars, "errors": errs, "cer": round(errs / max(1, chars), 4), "worst": worst[:5]}


def _number_hits(ref_text: str, hyp_text: str) -> tuple[int, int]:
    ref_nums = gates.numbers(ref_text)
    pool = list(gates.numbers(hyp_text))
    hit = 0
    for x in ref_nums:
        if x in pool:
            pool.remove(x)
            hit += 1
    return len(ref_nums), hit


def bench(work, pdf: str, pages=None, engine_names: str | None = None, dpi: int | None = None, limit: int = 5,
          progress=None, gt_dir: str | None = None, degrade: str | None = None) -> dict:
    """Engine accuracy on a document. Two kinds of page:
      text-layer pages  OCR of the rendered page against the PDF's own text layer (CER, spaces removed, and
                        the share of the layer's numbers OCR read);
      pages with a ground-truth file  gt_dir/p0001.txt (PDF page number), one printed line per line: each
                        line against the closest OCR line (picture pages, scans).
    degrade: scan150 | blur | noise | jpeg | all makes the rendering look like a poor scan first."""
    settings = config.load(work)
    dpi = int(dpi or settings.get("dpi", 300))
    status = engines.check_all(settings)
    names = engines.choose(settings, status, engine_names or ",".join(
        [n for n in settings["engines"]["order"] if status.get(n, {}).get("usable")]))
    sc = pdfscan.scan(pdf, None)
    want = parse_pages(pages)
    gts = {}
    if gt_dir:
        for f in sorted(Path(gt_dir).glob("p*.txt")):
            m = re.match(r"p0*(\d+)$", f.stem)
            if m:
                gts[int(m.group(1))] = read_gt(f)
    cands = [p for p in sc["pages"] if (p["plan"] == "text_layer" or p["page"] in gts)
             and (not want or p["page"] in want)]
    if not want and not gts:
        step = max(1, len(cands) // max(1, limit))
        cands = cands[::step][:limit]
    runners: dict = {}
    rows = []
    bench_settings = json.loads(json.dumps(settings))
    if degrade:
        bench_settings["render"]["degrade"] = degrade
    try:
        for i, prow in enumerate(cands, 1):
            t0 = time.time()
            words, _, _, _ = ocr_page(work, sc["doc_id"], pdf, dict(prow, plan="mixed"), bench_settings, status,
                                      names, dpi, runners)
            row = {"page": prow["page"], "seconds": round(time.time() - t0, 1)}
            if prow["page"] in gts:
                gt = gts[prow["page"]]
                row["kind"] = "ground_truth"
                row["ref_chars"] = sum(len(_norm(x)) for x in gt)
                for n in names:
                    sl = score_lines(gt, words[n])
                    nums, hit = _number_hits(" ".join(gt), " ".join(w["text"] for w in words[n]))
                    row[n] = {"cer": sl["cer"], "numbers": nums, "numbers_read": hit, "worst_lines": sl["worst"],
                              "mean_conf": _mean([w.get("conf") for w in words[n]])}
            else:
                ref_text = " ".join(CID_RE.sub(UNKNOWN_GLYPH, ln["text"]) for ln in prow["lines"])
                ref = _norm(ref_text)
                row["kind"] = "text_layer"
                row["ref_chars"] = len(ref)
                for n in names:
                    hyp = _norm("".join(w["text"] for w in words[n]))
                    nums, hit = _number_hits(ref_text, " ".join(w["text"] for w in words[n]))
                    row[n] = {"cer": round(_edit_distance(ref, hyp) / max(1, len(ref)), 4), "numbers": nums,
                              "numbers_read": hit, "mean_conf": _mean([w.get("conf") for w in words[n]])}
            rows.append(row)
            if progress:
                progress(f"{i}/{len(cands)}쪽 (p.{prow['page']})")
    finally:
        for r in runners.values():
            if hasattr(r, "close"):
                r.close()
    total = {}
    for kind in ("text_layer", "ground_truth"):
        part = [r for r in rows if r["kind"] == kind]
        if not part:
            continue
        chars = sum(r["ref_chars"] for r in part)
        total[kind] = {n: {"pages": len(part), "chars": chars,
                           "cer": round(sum(r[n]["cer"] * r["ref_chars"] for r in part) / max(1, chars), 4),
                           "numbers": sum(r[n]["numbers"] for r in part),
                           "number_recall": round(sum(r[n]["numbers_read"] for r in part) /
                                                  max(1, sum(r[n]["numbers"] for r in part)), 4),
                           "seconds_per_page": round(sum(r["seconds"] for r in part) / len(part), 1)}
                       for n in names}
    out = {"doc_id": sc["doc_id"], "dpi": dpi, "degrade": degrade or "none", "engines": names,
           "versions": {n: status.get(n, {}).get("version") for n in names}, "pages": rows, "total": total,
           "note": "text_layer: 글자층 쪽을 OCR로 읽어 글자층과 비교(같은 문서의 인쇄 품질). ground_truth: 정답 파일의 "
                   "줄마다 가장 가까운 OCR 줄과 비교(정답 파일에 없는 그림 속 글자는 세지 않음). 초 단위 시간은 이 컴퓨터 기준"}
    store.write_json(store.doc_dir(work, sc["doc_id"]) / f"bench-{degrade or 'none'}.json", out)
    return out


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 4) if xs else None


def load_result(work, doc_id: str) -> dict:
    r = store.read_json(store.doc_dir(work, doc_id) / "result.json")
    if r is None:
        raise FileNotFoundError(f"결과 없음: {doc_id} (먼저 run)")
    return r


def toc(work, doc_id: str, entries: list[dict], offset: int = 0) -> dict:
    """entries [{title, page}] with printed page numbers; offset = PDF page - printed page."""
    r = load_result(work, doc_id)
    fixed = [{"title": e["title"], "page": int(e["page"]) + offset} for e in entries if e.get("title") and e.get("page")]
    res = gates.toc_check(fixed, {p["page"]: p["text"] for p in r["pages"]})
    r["toc"] = res | {"offset": offset, "given": len(entries)}
    store.write_json(store.doc_dir(work, doc_id) / "result.json", r)
    return r["toc"]


def page(work, doc_id: str, no: int, words: bool = False) -> dict:
    r = load_result(work, doc_id)
    p = next((p for p in r["pages"] if p["page"] == int(no)), None)
    if p is None:
        raise KeyError(f"p.{no} 없음")
    if words:
        cache = store.read_json(store.doc_dir(work, doc_id) / "ocr" / f"p{int(no):04d}.json")
        p = dict(p, ocr_words=(cache or {}).get("words"))
    return p


def regate(work, doc_id: str) -> dict:
    """Recompute every page's gates with the current settings (after changing gates.*), from the cache."""
    settings = config.load(work)
    r = load_result(work, doc_id)
    sc = store.read_json(store.doc_dir(work, doc_id) / "scan.json")
    rows = {p["page"]: p for p in sc["pages"]}
    new = []
    bands = running_bands(_cached_primary(work, doc_id, r["engines"]["used"]))
    for old in r["pages"]:
        prow = rows[old["page"]]
        if old["plan"] != prow["plan"]:
            prow = dict(prow, plan=old["plan"])
        cache = store.read_json(store.doc_dir(work, doc_id) / "ocr" / f"p{old['page']:04d}.json")
        names = r["engines"]["used"] if cache else []
        new.append(assemble(prow, cache["words"] if cache else None, settings, names,
                            (cache or {}).get("warnings", []), bands))
    r["pages"] = new
    write_outputs(work, r)
    return summarize(r, store.doc_dir(work, doc_id))
