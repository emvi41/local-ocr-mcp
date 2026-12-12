"""Quality gates for OCR text (design 5.2/5.4): word confidence, two-engine number agreement,
visible-vs-text-layer number agreement, table total and monotonic checks, table-of-contents match.

A page whose OCR content fails any gate is 'hold': rules made from it must not get a verdict until a
person checks it. These are checks of consistency, not proof that the text is right.
"""
from __future__ import annotations

import re
import unicodedata

# a comma before a number is a thousands separator only after a digit: '징역,1천만원' (holdout p53, the space
# after the comma left out by the reading) still holds the number 1
NUM_RE = re.compile(r"(?<![\d.])(?<!\d,)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?![\d,]*\d)")
TOTAL_RE = re.compile(r"^(합\s*계|총\s*계|소\s*계|계)$")
ORDINAL_RE = re.compile(r"^(\d+)\s*(인|명|구간|단계|가구|급)")


# a grouped number the recogniser cut after a comma ("3,008, 132", or "3,008," and "132" as two boxes): the
# group after the comma has exactly three digits and the part before already holds a comma group, so a list
# such as "100, 200" is left alone
_SPLIT_GROUP = re.compile(r"(?<![\d,.])(\d{1,3}(?:,\d{3})+),\s+(\d{3})(?![\d,.])")


def mend_digit_groups(text: str) -> str:
    prev = None
    while prev != text:
        prev, text = text, _SPLIT_GROUP.sub(r"\1,\2", text)
    return text



def numbers(text: str) -> list[str]:
    """Normalized numeric values in text: '3,044,848' -> '3044848', '2.5' -> '2.5'."""
    out = []
    for m in NUM_RE.finditer(text or ""):
        whole = m.group(1).replace(",", "")
        out.append(whole + ("." + m.group(2) if m.group(2) else ""))
    return out


def digits_key(n: str) -> str:
    """A number's digits alone, without a decimal point or comma: '4.17' and '417' share a key."""
    return n.replace(".", "").replace(",", "")


# list bullets a check reading takes for a zero ('○ 2025년' read as '02025년'); letters o/O are left out on
# purpose, since a zero the first model read as a letter is exactly the misreading the check must catch
ZERO_LIKE = "○◯◦"


_LATIN_ROMAN = re.compile(r"^\s*([IVX]{1,4})\s*[.．]?\s*(?=$|[^A-Za-z.．])")
_ROMAN_VAL = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10,
              "XI": 11, "XII": 12}


def latin_roman(text: str) -> str | None:
    """The value of a Roman numeral written in Latin capitals that opens a line on its own ('IV 재산조사')."""
    m = _LATIN_ROMAN.match(text or "")
    v = _ROMAN_VAL.get(m.group(1)) if m else None
    return str(v) if v else None


_ROMAN_LATIN = {v: k for k, v in _ROMAN_VAL.items()}


def _roman_signs(text: str, latin: bool = False) -> list[tuple[str, str]]:
    """Each Roman numeral of text as (value, the digits a digit-only reader makes of it). A digit-only model
    reads the strokes I of a numeral as ones and has no V or X (guideline p105, p283: 'IV' in a pink disc, read
    'IV' by the first model and '1' by the check model), so Ⅳ is read '1', Ⅲ '111', Ⅴ nothing. A Latin numeral
    opening a line counts with latin (a run of them on the page), or alone when it holds a V or an X: a lone
    'I' may be the digit 1 misread, 'IV' is not."""
    out = []
    m = _LATIN_ROMAN.match(text or "")
    if m and m.group(1) in _ROMAN_VAL and (latin or set(m.group(1)) & {"V", "X"}):
        out.append((str(_ROMAN_VAL[m.group(1)]), "1" * m.group(1).count("I")))
    for ch in text or "":
        if 0x2160 <= ord(ch) <= 0x217B:
            v = unicodedata.numeric(ch, None)
            if v is not None and float(v).is_integer():
                out.append((str(int(v)), "1" * _ROMAN_LATIN.get(int(v), "").count("I")))
    return out


def _roman_values(text: str, latin: bool = False) -> list[str]:
    """Values of the Unicode Roman numeral signs in text (Ⅰ U+2160 .. ⅻ U+217B): '1' for Ⅰ, '2' for Ⅱ. With
    latin, also a Latin-capital numeral opening the line (the caller decides the page has a run of them)."""
    out = [latin_roman(text)] if latin and latin_roman(text) else []
    for ch in text or "":
        if 0x2160 <= ord(ch) <= 0x217B:
            v = unicodedata.numeric(ch, None)
            if v is not None and float(v).is_integer():
                out.append(str(int(v)))
    return out


def digit_sequence(text: str) -> str:
    """The digits of every number of text, in order, with points and commas left out."""
    return "".join(digits_key(n) for n in numbers(text))


def match_numbers(mine, theirs, g: dict | None = None, text: str = "", check_text: str | None = None):
    """Pair the numbers of one reading (mine, a Counter) with those of its check reading (theirs).

    Exact values pair first. Then, with gates.zero_bullet_ok on (default), a zero of the check reading is
    taken for a list bullet: a leading zero ('02025' for '2025') or a lone '0', when the first reading's text
    holds a bullet (ZERO_LIKE) for it or, failing that, when the check reading's line starts with that zero
    and the first reading's starts with neither a zero nor a letter (the first model often leaves the bullet out). A number 1 to 12 only the
    check reading has pairs with a Roman numeral sign of the same value in the first reading (Ⅰ read as 1).
    With gates.separator_from_primary on (default), values with the same digits that differ only in a point
    or comma pair next: the check model drops small points (CI 2026-12-11: '4.17%' read as '417%'), so it
    confirms the digits and the point rests on the first reading alone. Last, when both texts are given and
    the digits of all their numbers, in order, are the same, what is left pairs too: the check reading split a
    number with a space ('24230 000원' for '24,230,000원'). Returns (exact, by_digits, left_mine, left_theirs):
    exact is a Counter of the values of mine that paired exactly (a bullet's zero or a Roman numeral
    included), by_digits lists (mine, theirs) pairs, the left_* are Counters of what found no partner."""
    from collections import Counter
    g = g or {}
    mine, theirs = Counter(mine), Counter(theirs)
    exact = Counter()

    def take(n, t, pairs=None):
        mine[n] -= 1
        theirs[t] -= 1
        if pairs is not None:
            pairs.append((n, t))
        else:
            exact[n] += 1

    for n in list(mine):
        while mine[n] and theirs[n] > 0:
            take(n, n)
    mine, theirs = +mine, +theirs
    pairs = []
    if g.get("zero_bullet_ok", True):
        bullets = sum(text.count(c) for c in ZERO_LIKE)
        if not bullets and check_text is not None:
            c0, m0 = check_text.lstrip()[:1], text.lstrip()[:1]
            # not when the first reading starts with a letter: an O or o there may be the zero itself misread
            bullets = 1 if c0 == "0" and m0 != "0" and m0 != "ㅇ" and not (m0.isascii() and m0.isalpha()) else 0
        for n in list(mine):
            for t in list(theirs):
                while bullets and mine[n] and theirs[t] and t.startswith("0") and t[1:] == n:
                    take(n, t)
                    bullets -= 1
        while bullets and theirs.get("0", 0) > 0:
            theirs["0"] -= 1
            bullets -= 1
        mine, theirs = +mine, +theirs
    if theirs:
        for v, ones in _roman_signs(text, bool(g.get("_latin_roman"))):
            if theirs.get(v, 0) > 0:
                theirs[v] -= 1
            elif ones and theirs.get(ones, 0) > 0:
                theirs[ones] -= 1
        # a rule '│' kept by its shape (glyphs.bar_rule) at a word's end is the bar the check model reads '1'
        rules = sum(1 for wd in text.split() if wd[:1] == "│" or wd[-1:] == "│")
        if rules and theirs.get("1", 0) > 0:
            theirs["1"] -= min(rules, theirs["1"])
        theirs = +theirs
    if g.get("separator_from_primary", True):
        for n in list(mine):
            for t in list(theirs):
                while mine[n] and theirs[t] and n != t and digits_key(n) == digits_key(t):
                    take(n, t, pairs)
        mine, theirs = +mine, +theirs
        if (mine or theirs) and check_text is not None and digit_sequence(text) == digit_sequence(check_text):
            rest = list(theirs.elements())
            for n in list(mine.elements()):
                pairs.append((n, "+".join(rest) if rest else ""))
            mine, theirs = Counter(), Counter()
    return exact, pairs, mine, theirs


def _overlap(a, b, pad=1.5) -> bool:
    return not (a[2] + pad < b[0] or b[2] + pad < a[0] or a[3] + pad < b[1] or b[3] + pad < a[1])


def area(b) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def cover_share(b, boxes) -> float:
    """Share of box b covered by any of boxes (max single overlap, enough for line boxes)."""
    best = 0.0
    a = area(b) or 1e-9
    for o in boxes:
        x0, y0, x1, y1 = max(b[0], o[0]), max(b[1], o[1]), min(b[2], o[2]), min(b[3], o[3])
        if x1 > x0 and y1 > y0:
            best = max(best, (x1 - x0) * (y1 - y0) / a)
    return best


# ---------------------------------------------------------------- confidence

def confidence_gate(words: list[dict], g: dict, confirmed_lines=None) -> dict:
    """confirmed_lines: lines whose every number the check reading read with the same digits. A low-confidence
    number on such a line does not fail the page when gates.confirmed_low_conf_ok is on (default): the engine's
    confidence is one figure for the whole line, and a long Korean line scores low for its words, not its
    digits (CI 2026-12-11: '읍·면·동은신청일로부터14일이내에' 0.84 with 14 read the same by both models)."""
    confirmed_lines = set(confirmed_lines or ()) if g.get("confirmed_low_conf_ok", True) else set()
    confs = [w["conf"] for w in words if w.get("conf") is not None]
    if not words:
        return {"state": "n/a", "words": 0}
    if not confs:
        return {"state": "unmeasured", "words": len(words), "reason": "엔진이 신뢰도를 주지 않음"}
    low = [w for w in words if w.get("conf") is not None and w["conf"] < g["word_low_conf"]]
    low_nums = [w for w in words if numbers(w["text"]) and w.get("conf") is not None and w["conf"] < g["number_min_conf"]
                and w.get("line") not in confirmed_lines]
    share = len(low) / len(confs)
    fail = share > g["max_low_share"] or bool(low_nums)
    reasons = []
    if share > g["max_low_share"]:
        reasons.append(f"낮은 신뢰도 단어 {len(low)}/{len(confs)}({share:.0%})")
    if low_nums:
        reasons.append("신뢰도 낮은 숫자: " + ", ".join(f"{w['text']}({w['conf']:.2f})" for w in low_nums[:8]))
    return {"state": "fail" if fail else "pass", "words": len(words), "mean_conf": round(sum(confs) / len(confs), 4),
            "low_share": round(share, 4), "low_numbers": [{"text": w["text"], "conf": w["conf"], "bbox": w["bbox"]}
                                                          for w in low_nums], "reasons": reasons}


# ---------------------------------------------------------------- two engines

def number_agreement(primary: list[dict], secondary: list[dict] | None, primary_all: list[dict] | None = None,
                     g: dict | None = None) -> dict:
    """Every number the primary engine read must be read with the same value by the secondary engine at
    an overlapping place. When the secondary reading is the check model's reading of the same line boxes
    (same_box), the numbers of each line are compared as a whole, both ways: a number the check model read
    that the first reading did not have (a digit read as a letter, say) is a disagreement too."""
    mine = [(w, n) for w in primary for n in numbers(w["text"])]
    if secondary and all(o.get("same_box") for o in secondary):
        return _line_agreement(primary, secondary, primary_all, g or {})
    if not mine:
        return {"state": "n/a", "numbers": 0}
    if secondary is None:
        return {"state": "unverified", "numbers": len(mine), "reason": "두 번째 엔진 결과 없음"}
    other = [(w, set(numbers(w["text"]))) for w in secondary]
    agree, disagree = 0, []
    for w, n in mine:
        near = [vals for o, vals in other if _overlap(w["bbox"], o["bbox"])]
        if any(n in vals for vals in near):
            agree += 1
        else:
            seen = sorted({v for vals in near for v in vals})
            disagree.append({"value": n, "text": w["text"], "bbox": w["bbox"], "secondary_saw": seen})
    return {"state": "fail" if disagree else "pass", "numbers": len(mine), "agree": agree, "disagree": disagree,
            "reasons": [f"두 엔진 숫자 불일치 {len(disagree)}건: " + ", ".join(
                f"{d['value']}↔{'/'.join(d['secondary_saw']) or '없음'}" for d in disagree[:8])] if disagree else []}


def _line_agreement(primary: list[dict], secondary: list[dict], primary_all: list[dict] | None, g: dict) -> dict:
    from collections import Counter, defaultdict
    by_line = defaultdict(list)
    for w in primary:
        by_line[w["line"]].append(w)
    full = Counter(w["line"] for w in (primary_all or primary))
    check = {o["line"]: o for o in secondary}
    # Roman numerals in Latin capitals ('I', 'IV') are numbering, not numbers, when the page holds a run of
    # them opening lines (a contents list or a part's title page); the digit-only check model reads 'I' as '1'
    lines_all = defaultdict(list)
    for w in (primary_all or primary):
        lines_all[w["line"]].append(w["text"])
    if sum(1 for ts in lines_all.values() if latin_roman(" ".join(ts))) >= 2:
        g = dict(g, _latin_roman=True)
    total, agree, disagree, by_digits, confirmed = 0, 0, [], [], []
    for line, ws in by_line.items():
        mine = Counter(n for w in ws for n in numbers(w["text"]))
        o = check.get(line)
        theirs = Counter(numbers(o["text"])) if o else Counter()
        total += sum(mine.values())
        text = " ".join(w["text"] for w in ws)
        exact, pairs, left, extra = match_numbers(mine, theirs, g, text, o["text"] if o else None)
        agree += sum(exact.values()) + len(pairs)
        by_digits += [{"value": a, "check": b, "bbox": o["bbox"]} for a, b in pairs]
        before = len(disagree)
        for n, k in left.items():
            for _ in range(k):
                w = next((w for w in ws if n in numbers(w["text"])), ws[0])
                disagree.append({"value": n, "text": w["text"], "bbox": w["bbox"], "secondary_saw":
                                 sorted(set(extra)) or ([] if not o else [o["text"][:40]]),
                                 "kind": "check_differs"})
        # numbers only the check model saw: counted where the whole line is in this comparison (part of a line
        # covered by the text layer is compared with the layer instead)
        if o and len(ws) == full.get(line, len(ws)):
            for n, k in extra.items():
                for _ in range(k):
                    disagree.append({"value": n, "text": text[:60], "bbox": o["bbox"], "secondary_saw": [n],
                                     "kind": "only_check_read"})
        if mine and o and len(disagree) == before:
            confirmed.append(line)
    if not total and not disagree:
        return {"state": "n/a", "numbers": 0, "mode": "same_box"}
    out = {"state": "fail" if disagree else "pass", "numbers": total, "agree": agree, "disagree": disagree,
           "mode": "same_box", "confirmed_lines": confirmed,
           "reasons": [f"두 엔진 숫자 불일치 {len(disagree)}건: " + ", ".join(
               (f"{d['value']}↔{'/'.join(d['secondary_saw']) or '없음'}" if d["kind"] == "check_differs"
                else f"없음↔{d['value']}") for d in disagree[:8])] if disagree else []}
    if by_digits:
        out["digits_only"] = by_digits
    return out


BAD_GROUP_RE = re.compile(r"(?<![\d.,])\d+(?:,\d+)+(?:\.\d+)?(?![\d,]*\d)")


def number_format(words: list[dict]) -> dict:
    """Numbers whose comma grouping is impossible (1,23,456 or 12,3456): a misread digit or a lost comma.
    Short lists like '1,2,3' are not numbers with grouping and are left alone."""
    bad = []
    for w in words:
        for m in BAD_GROUP_RE.finditer(w["text"] or ""):
            tok = m.group(0)
            whole = tok.split(".")[0]
            groups = whole.split(",")
            digits = sum(len(g) for g in groups)
            if digits >= 4 and (len(groups[0]) > 3 or any(len(g) != 3 for g in groups[1:])):
                bad.append({"text": tok, "word": w["text"], "bbox": w["bbox"], "conf": w.get("conf")})
    if not bad:
        return {"state": "pass" if words else "n/a", "bad": []}
    return {"state": "fail", "bad": bad[:30],
            "reasons": ["자릿수 쉼표가 맞지 않는 숫자: " + ", ".join(b["text"] for b in bad[:8])]}


def marks_as_digits(text: str) -> str:
    """Circled numbering marks (①, ❶, ⑳) written as their digits: a reader sees the same number, and OCR
    returns the mark as a digit."""
    out = []
    for ch in text or "":
        if unicodedata.category(ch) == "No" and "CIRCLED" in unicodedata.name(ch, ""):
            v = unicodedata.numeric(ch, None)
            if v is not None and float(v).is_integer():
                out.append(f" {int(v)} ")
                continue
        out.append(ch)
    return "".join(out)


def layer_agreement(covered_words: list[dict], text_lines: list[dict], min_conf: float = 0.90) -> dict:
    """Numbers OCR sees where the text layer also has text must match the text layer (a visible figure
    that differs from the hidden text layer is a known way PDFs mislead extraction).

    Where the text layer has text but no number, a number OCR reads with low confidence is a misread of small
    print (diagram labels read as digits), not a disagreement: it is kept in ocr_only_low_conf and not counted.
    The same reading with confidence at or above min_conf is counted."""
    checks, bad, weak = 0, [], []
    for w in covered_words:
        ns = numbers(w["text"])
        if not ns:
            continue
        layer_nums = set()
        for ln in text_lines:
            if _overlap(w["bbox"], ln["bbox"], pad=0.5):
                layer_nums.update(numbers(marks_as_digits(ln["text"])))
        for n in ns:
            if not layer_nums and (w.get("conf") is None or w["conf"] < min_conf):
                weak.append({"value": n, "ocr_text": w["text"], "bbox": w["bbox"], "conf": w.get("conf")})
                continue
            checks += 1
            if n not in layer_nums:
                bad.append({"value": n, "ocr_text": w["text"], "bbox": w["bbox"], "layer": sorted(layer_nums)[:10]})
    if not checks:
        return {"state": "n/a", "numbers": 0, "ocr_only_low_conf": weak[:30]}
    # OCR misreads of the text layer are expected; a page fails only when most numbers disagree
    share = len(bad) / checks
    return {"state": "fail" if share > 0.5 else "pass", "numbers": checks, "disagree": bad[:30],
            "disagree_share": round(share, 4), "ocr_only_low_conf": weak[:30],
            "reasons": [f"보이는 숫자와 글자층 숫자가 대부분 다름({len(bad)}/{checks})"] if share > 0.5 else []}


# ---------------------------------------------------------------- tables

def rows_from_words(words: list[dict]) -> list[list[dict]]:
    if not words:
        return []
    hs = sorted(w["bbox"][3] - w["bbox"][1] for w in words)
    tol = max(2.0, hs[len(hs) // 2] * 0.6)
    rows: list[list[dict]] = []
    for w in sorted(words, key=lambda w: ((w["bbox"][1] + w["bbox"][3]) / 2, w["bbox"][0])):
        cy = (w["bbox"][1] + w["bbox"][3]) / 2
        if rows and abs(cy - rows[-1][0]["_cy"]) <= tol:
            rows[-1].append(dict(w, _cy=rows[-1][0]["_cy"]))
        else:
            rows.append([dict(w, _cy=cy)])
    return [sorted(r, key=lambda w: w["bbox"][0]) for r in rows]


CELL_NUM = re.compile(r"^[(\[]?-?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?[)\]]?(원|%|천원|만원|명|개|건|배)?$")


def _row_parts(row):
    """(label, values): leading words are the label ('1인' and '합계' included), then numeric cells."""
    label, nums, i = [], [], 0
    if row and (ORDINAL_RE.match(row[0]["text"]) or TOTAL_RE.match(row[0]["text"])):
        label.append(row[0]["text"])
        i = 1
    while i < len(row) and not CELL_NUM.match(row[i]["text"]):
        label.append(row[i]["text"])
        i += 1
    for w in row[i:]:
        if CELL_NUM.match(w["text"]):
            nums.append(float(numbers(w["text"])[0]))
    return " ".join(label).strip(), nums


def table_check(words: list[dict]) -> dict:
    rows = [_row_parts(r) for r in rows_from_words(words)]
    findings, checked = [], 0
    # totals
    for i, (label, nums) in enumerate(rows):
        if not TOTAL_RE.match(label.replace(" ", "")) or not nums:
            continue
        body = []
        for lab, ns in reversed(rows[:i]):
            if TOTAL_RE.match(lab.replace(" ", "")) or len(ns) != len(nums):
                break
            body.append(ns)
        if len(body) < 2:
            continue
        for c in range(len(nums)):
            checked += 1
            s = sum(r[c] for r in body)
            if abs(s - nums[c]) > 1e-6 * max(1.0, abs(nums[c])):
                findings.append({"kind": "total", "row": label, "column": c + 1, "sum": s, "printed": nums[c]})
    # monotonic over ordinal labels (1인, 2인 ...): one decreasing step in an otherwise rising column
    run = [(int(m.group(1)), nums) for label, nums in rows if (m := ORDINAL_RE.match(label)) and nums]
    if len(run) >= 3 and all(b[0] == a[0] + 1 for a, b in zip(run, run[1:])):
        width = min(len(ns) for _, ns in run)
        for c in range(width):
            col = [ns[c] for _, ns in run]
            ups = sum(1 for a, b in zip(col, col[1:]) if b > a)
            downs = [(run[k + 1][0], col[k], col[k + 1]) for k in range(len(col) - 1) if col[k + 1] < col[k]]
            checked += 1
            if downs and ups >= len(col) - 1 - len(downs) and len(downs) == 1 and ups >= 2:
                findings.append({"kind": "monotonic", "column": c + 1, "at": downs[0][0], "before": downs[0][1],
                                 "value": downs[0][2]})
    if not checked:
        return {"state": "n/a"}
    return {"state": "fail" if findings else "pass", "checked": checked, "findings": findings,
            "reasons": [f"표 검산 불일치 {len(findings)}건"] if findings else []}


# ---------------------------------------------------------------- table of contents

_STRIP = re.compile(r"^(제\s*\d+\s*[편장절관]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+|\d+(\.\d+)*\.?|[가-하]\.|\(\d+\)|[①-⑳])\s*")


def norm_title(t: str) -> str:
    t = unicodedata.normalize("NFKC", t or "")
    t = re.sub(r"\[[^\]]*\]$", "", t.strip())
    t = _STRIP.sub("", t)
    return re.sub(r"[\s·･.,:：\-–—()\[\]「」『』<>]", "", t)


def toc_check(entries: list[dict], page_texts: dict[int, str]) -> dict:
    """entries [{title, page}] (PDF page numbers). A title is found when its normalized form appears in the
    normalized text of its page or the next one."""
    found, missing = [], []
    normed = {p: norm_title(t).replace("\n", "") for p, t in page_texts.items()}
    for e in entries:
        p = e.get("page")
        key = norm_title(e.get("title", ""))
        if not p or not key or (p not in normed and p + 1 not in normed):
            continue
        hit = any(key in normed.get(q, "") for q in (p, p + 1))
        (found if hit else missing).append({"title": e.get("title"), "page": p})
    return {"entries": len(found) + len(missing), "found": len(found), "missing": missing}


# ---------------------------------------------------------------- verdict

def cell_numbers(tables: list[dict], g: dict, have_second: bool) -> dict:
    """Figures in table cells read by OCR: each cell's numbers must match its second reading (check_text,
    same cell) exactly as a multiset; without a second reading a figure counts only above number_min_conf."""
    from collections import Counter
    min_conf = float(g.get("number_min_conf", 0.90))
    total, agree, bad, unchecked = 0, 0, [], 0
    for ti, t in enumerate(tables):
        for c in t["cells"]:
            if c.get("source") not in ("ocr", "mixed"):
                continue
            if c.get("numbers_lost"):                       # the cell's own reading lost the page's figures
                bad.append({"table": ti, "row": c["row"], "col": c["col"], "text": c.get("text", ""),
                            "check": "읽기 전 " + ",".join(c["numbers_lost"])})
            mine = Counter(numbers(c.get("text", "")))
            if not mine:
                continue
            n = sum(mine.values())
            total += n
            if "check_text" in c:
                exact, pairs, left, extra = match_numbers(mine, Counter(numbers(c["check_text"])), g, c["text"],
                                                          c["check_text"])
                if not left and not extra:
                    agree += n
                    c["numbers_agree"] = True
                    if pairs:
                        c["numbers_digits_only"] = True
                else:
                    c["numbers_agree"] = False
                    bad.append({"table": ti, "row": c["row"], "col": c["col"], "text": c["text"],
                                "check": c["check_text"]})
            elif c.get("conf") is not None and c["conf"] < min_conf:
                bad.append({"table": ti, "row": c["row"], "col": c["col"], "text": c["text"], "conf": c["conf"]})
            else:
                unchecked += n
    if not total and not bad:
        return {"state": "n/a", "numbers": 0}
    if bad:
        return {"state": "fail", "numbers": total, "agree": agree, "disagree": bad,
                "reasons": [f"표 칸 숫자 확인 실패 {len(bad)}칸: " + ", ".join(
                    f"{b['row']+1}행{b['col']+1}열 {b['text'][:20]}↔{b.get('check', b.get('conf'))}" for b in bad[:6])]}
    if unchecked and g.get("require_two_engines", True):
        return {"state": "unverified", "numbers": total, "agree": agree, "unchecked": unchecked}
    return {"state": "pass", "numbers": total, "agree": agree}


def verdict(page: dict, g: dict) -> dict:
    """Combine the gates of one OCR'd page."""
    reasons, states = [], {}
    for key in ("confidence", "numbers", "cells", "format", "coverage", "layer", "table", "toc"):
        r = page.get("gates", {}).get(key)
        if not r:
            continue
        states[key] = r["state"]
        if r["state"] == "fail":
            reasons += r.get("reasons", [f"{key} 실패"])
    num = states.get("numbers")
    if (num == "unverified" or states.get("cells") == "unverified") and g.get("require_two_engines", True):
        reasons.append("숫자를 두 번째 엔진으로 확인하지 못함")
    conf = states.get("confidence")
    if conf == "unmeasured" and num not in ("pass", "n/a"):
        reasons.append("신뢰도 없음(Windows OCR)·숫자 교차 확인 없음")
    return {"gate": "hold" if reasons else "pass", "states": states, "reasons": reasons}
