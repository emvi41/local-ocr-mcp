"""Page structure for the pages-2 contract: number tokens with their reading check, heading candidates with an
estimated level, bookmarks.

numbers   every numeric token of the page text (gates.NUM_RE, the same rule the gates use): the value
          ('1,234,567' -> '1234567'), the token as written with its unit or sign around it (raw), a box, the
          reading's confidence and whether a second reading agrees:
            check 'text_layer'      the PDF's own text: exact, nothing to agree with (agree null)
            check 'second_reading'  OCR read twice (check model on the same box, or a second engine at the same
                                    place, or the cell's own second reading): agree true/false
            check 'none'            OCR read once: agree null
          bbox_basis says how the box was found: 'word' (the OCR word), 'cell' (the table cell), 'line_share'
          (the line's box cut in proportion to the characters before the token: an estimate)
headings  lines that look like headings. Basis, strongest first: 'bookmark' (the PDF's own bookmark has this
          title; level = bookmark level), 'numbering' (Ⅰ. / 1. / 가. / 1) / 가) / ① ...; the level is the rank
          of that numbering style among the styles the document uses, in the usual nesting order (CANON), or
          the level bookmarked headings of the same style have), 'font' (larger or bold text than the body). A heading's level is an estimate unless the basis is 'bookmark'.
"""
from __future__ import annotations

import re
from collections import Counter

from . import gates

UNIT_RE = re.compile(r"^\s?(원|천원|만원|억원|%|퍼센트|명|인|세|개월|개|년|월|일|시간|회|㎡|평|배|분의|가구|호|조|항|단계|급|등급|점|만|천|억)")
SIGN_RE = re.compile(r"[-+±△▲▽]$")

# numbering styles that open headings (and list items); the rank is decided per document
STYLES = [
    ("roman", re.compile(r"^\s*([ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ]+|[IVX]{1,4})\s*[.．]\s*\S")),
    ("chapter", re.compile(r"^\s*제\s*\d+\s*[장편부]\b")),
    ("section", re.compile(r"^\s*제\s*\d+\s*절\b")),
    ("article", re.compile(r"^\s*제\s*\d+\s*조(의\s*\d+)?\s*[(（]")),
    ("arabic", re.compile(r"^\s*\d{1,2}\s*[.．]\s*(?!\d)\S")),
    ("hangul", re.compile(r"^\s*[가나다라마바사아자차카타파하]\s*[.．]\s*\S")),
    ("arabic_paren", re.compile(r"^\s*\d{1,2}\s*\)\s*\S")),
    ("hangul_paren", re.compile(r"^\s*[가나다라마바사아자차카타파하]\s*\)\s*\S")),
    ("paren_arabic", re.compile(r"^\s*[(（]\s*\d{1,2}\s*[)）]\s*\S")),
    ("circled", re.compile(r"^\s*[①-⑳]\s*\S")),
]
# usual nesting order in Korean guidelines and official documents (outermost first); a document's levels are
# the dense rank of the styles it uses in this order, so a page read alone gets the same levels
CANON = ["chapter", "roman", "section", "arabic", "hangul", "arabic_paren", "hangul_paren", "paren_arabic",
         "circled", "article"]
SENTENCE_END = re.compile(r"(다|음|함|임|것|됨|있음|없음)\s*[.。]?\s*$")


def _norm(t: str) -> str:
    return re.sub(r"[\s·.．:：\-–—]", "", t or "")


# ---------------------------------------------------------------- numbers

def tokens(text: str) -> list[dict]:
    """Numeric tokens: value, raw (with sign before and unit after), character offsets."""
    out = []
    for m in gates.NUM_RE.finditer(text or ""):
        whole = m.group(1).replace(",", "")
        value = whole + ("." + m.group(2) if m.group(2) else "")
        s, e = m.start(), m.end()
        before = text[max(0, s - 1):s]
        if SIGN_RE.search(before):
            s -= 1
        u = UNIT_RE.match(text[e:])
        if u:
            e += u.end()
        out.append({"value": value, "raw": text[s:e].strip(), "start": m.start(), "end": m.end()})
    return out


def _share_box(bbox, text: str, start: int, end: int) -> list[float]:
    n = max(1, len(text))
    x0, y0, x1, y1 = bbox
    w = x1 - x0
    return [round(x0 + w * start / n, 2), y0, round(x0 + w * end / n, 2), y1]


def line_numbers(text: str, bbox, source: str, conf=None, check: str = "none", agree=None) -> list[dict]:
    return [{"value": t["value"], "raw": t["raw"], "bbox": _share_box(bbox, text, t["start"], t["end"]),
             "bbox_basis": "line_share", "conf": conf, "source": source, "check": check, "agree": agree}
            for t in tokens(text)]


def word_numbers(words: list[dict], secondary: list[dict] | None, g: dict | None = None) -> list[dict]:
    """Numbers of OCR words with the second reading's verdict per token. Same-box check readings (one per line,
    same line id) are compared per line as multisets: a value counts as agreeing as many times as the check
    reading has it. A separate engine agrees when a word of its own at the same place holds the value."""
    out = []
    if not words:
        return out
    same_box = bool(secondary) and all(o.get("same_box") for o in secondary)
    if same_box:
        # per line, the same pairing as the number gate (gates.match_numbers): exact values first, then a bullet's
        # zero, then values that differ only in a point or comma (agree, with digits_only marked)
        texts = {o["line"]: o["text"] for o in secondary}
        exact_ok, digit_ok = {}, {}
        lines: dict = {}
        for w in words:
            lines.setdefault(w.get("line"), []).append(w)
        for ln, ws in lines.items():
            mine = Counter(t["value"] for w in ws for t in tokens(w["text"]))
            ex, pairs, _, _ = gates.match_numbers(mine, Counter(gates.numbers(texts.get(ln, ""))), g,
                                                  " ".join(w["text"] for w in ws), texts.get(ln))
            exact_ok[ln] = ex
            digit_ok[ln] = Counter(a for a, _ in pairs)
    else:
        other = [(o, set(gates.numbers(o["text"]))) for o in (secondary or [])]
    for w in words:
        for t in tokens(w["text"]):
            by_digits = False
            if secondary is None:
                agree, chk = None, "none"
            elif same_box:
                ln, v = w.get("line"), t["value"]
                chk, agree = "second_reading", False
                if exact_ok.get(ln, {}).get(v, 0) > 0:
                    exact_ok[ln][v] -= 1
                    agree = True
                elif digit_ok.get(ln, {}).get(v, 0) > 0:
                    digit_ok[ln][v] -= 1
                    agree, by_digits = True, True
            else:
                agree = any(t["value"] in vals for o, vals in other if gates._overlap(w["bbox"], o["bbox"]))
                chk = "second_reading"
            out.append({"value": t["value"], "raw": t["raw"], "bbox": [round(v, 2) for v in w["bbox"]],
                        "bbox_basis": "word", "conf": w.get("conf"), "source": "ocr", "check": chk, "agree": agree})
            if by_digits:
                out[-1]["digits_only"] = True
    return out


def cell_numbers(tables: list[dict]) -> list[dict]:
    out = []
    for ti, t in enumerate(tables):
        for c in t["cells"]:
            src = c.get("source")
            for tk in tokens(c.get("text", "")):
                extra = {}
                if src == "text_layer":
                    chk, agree = "text_layer", None
                elif "check_text" in c:
                    chk, agree = "second_reading", bool(c.get("numbers_agree"))
                    if agree and c.get("numbers_digits_only"):
                        extra = {"digits_only": True}
                else:
                    chk, agree = "none", None
                out.append({"value": tk["value"], "raw": tk["raw"], "bbox": c["bbox"], "bbox_basis": "cell",
                            "conf": c.get("conf"), "source": "text_layer" if src == "text_layer" else "ocr",
                            "check": chk, "agree": agree, "table": ti, "cell": [c["row"], c["col"]], **extra})
    return out


# ---------------------------------------------------------------- headings

def style_of(text: str) -> str | None:
    for name, rx in STYLES:
        if rx.match(text or ""):
            return name
    return None


# OCR reads a Roman numeral heading's 'Ⅰ' as '|' or 'l', and 'Ⅱ.' as 'Il,' (Tesseract on the synthetic guideline,
# 2026-12-11). On OCR lines only, a short line that starts with such a reading, a full stop (or the comma it was
# misread as) and Hangul is taken as a Roman numeral
# heading; the heading's text gets the numeral back and keeps what was read in 'raw'.
LOOKALIKE = re.compile(r"^\s*([|lIVX]{1,4})\s*([.．,])\s*(?=[가-힣])")
ROMAN = {"I": "Ⅰ", "II": "Ⅱ", "III": "Ⅲ", "IV": "Ⅳ", "V": "Ⅴ", "VI": "Ⅵ", "VII": "Ⅶ", "VIII": "Ⅷ", "IX": "Ⅸ",
         "X": "Ⅹ"}


def roman_lookalike(text: str) -> str | None:
    """'| . 사업 개요' -> 'Ⅰ. 사업 개요'; None when the start is not a Roman numeral misread."""
    m = LOOKALIKE.match(text or "")
    if not m or not set(m.group(1)) & set("|l"):
        return None
    num = ROMAN.get(m.group(1).replace("|", "I").replace("l", "I"))
    return f"{num}. {text[m.end():].strip()}" if num else None


def body_size(pages: list[dict], source: str = "text_layer") -> float | None:
    """Most common size (by characters) of the lines of one kind across the document: font size for text-layer
    lines, box height for OCR lines (the two are not comparable, so each kind has its own body size)."""
    c = Counter()
    for p in pages:
        for ln in p.get("lines", []):
            if ln.get("size") and ln.get("source") == source and "table" not in ln:
                c[round(ln["size"] * 2) / 2] += len(ln["text"])
    return c.most_common(1)[0][0] if c else None


def headings(pages: list[dict], bookmarks: list[dict], opts: dict | None = None) -> dict[int, list[dict]]:
    """Heading candidates per page. pages: pages-2 page rows with lines[] (text, bbox, source, size, bold,
    flags). Lines in tables, margins and running heads are not headings."""
    o = {"max_chars": 40, "font_ratio": 1.15, **(opts or {})}
    marks = {}
    for b in bookmarks or []:
        if b.get("title") and b.get("page"):
            marks.setdefault((b["page"], _norm(b["title"])), b.get("level"))
    marks_any = {_norm(b["title"]): b.get("level") for b in bookmarks or [] if b.get("title")}
    # font evidence only on text-layer lines: an OCR line's 'size' is its box height, which skew, low resolution and
    # lines the detector merged make 1.5-2.5x the body on ordinary sentences (synthetic guideline, Tesseract, low100)
    bases = {"text_layer": body_size(pages, "text_layer")}
    rank: dict[str, int] = {}
    found: dict[int, list[dict]] = {}
    for p in pages:
        rows = []
        for i, ln in enumerate(p.get("lines", [])):
            if "table" in ln or ln.get("margin") or ln.get("running"):
                continue
            text = (ln.get("text") or "").strip()
            if not text or len(text) > 120:
                continue
            basis, level = [], None
            raw = None
            if ln.get("source") == "ocr" and style_of(text) is None:
                fixed = roman_lookalike(text)
                if fixed:
                    raw, text = text, fixed
            key = _norm(text)
            bl = marks.get((p["page"], key))
            if bl is None and len(key) >= 4:
                bl = marks_any.get(key)
            if bl is not None:
                basis.append("bookmark")
                level = int(bl)
            st = style_of(text)
            short = len(text) <= o["max_chars"] and not SENTENCE_END.search(text)
            base = bases.get(ln.get("source"))
            big = bool(base and ln.get("size") and ln["size"] >= base * o["font_ratio"])
            bold = bool(ln.get("bold"))
            if st and (short or big or bold):
                basis.append("numbering:" + st)
            if big or (bold and short):
                basis.append("font:" + (f"{ln['size']:.1f}pt" if ln.get("size") else "") + (" bold" if bold else ""))
            if not basis:
                continue
            if st and ("bookmark" in basis or short or big or bold):
                rank[st] = 0
            if raw is not None and "numbering:" + str(st) in basis:
                basis[basis.index("numbering:" + st)] = "numbering:" + st + "(misread_numeral)"
            row = {"text": text, "line": i, "bbox": ln.get("bbox"), "style": st, "level": level,
                   "basis": basis, "size": ln.get("size")}
            if raw is not None:
                row["raw"] = raw
            rows.append(row)
        found[p["page"]] = rows
    rank = {st: i + 1 for i, st in enumerate(sorted(rank, key=CANON.index))}
    # a numbering style that bookmarked headings use has the bookmarks' level everywhere in the document
    seen = Counter((h["style"], h["level"]) for rows in found.values() for h in rows
                   if h["style"] and h["level"] is not None)
    by_style: dict[str, int] = {}
    for (st, lv), _n in seen.most_common():
        by_style.setdefault(st, lv)
    if by_style:
        nxt = max(by_style.values()) + 1
        for st in sorted(rank, key=rank.get):
            if st not in by_style:
                by_style[st] = nxt
                nxt += 1
        rank = by_style
    # levels without a bookmark: numbering rank, or for un-numbered large text one above the first style
    for rows in found.values():
        for h in rows:
            if h["level"] is None:
                if h["style"]:
                    h["level"] = rank.get(h["style"], len(rank) + 1)
                    h["level_basis"] = "numbering_rank"
                else:
                    h["level"] = 1
                    h["level_basis"] = "font"
            else:
                h["level_basis"] = "bookmark"
    return found
