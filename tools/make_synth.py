"""Build the synthetic ground-truth bench: a PDF laid out like a Korean welfare guideline (numbered headings,
paragraphs full of amounts and dates, footnotes, ruled tables with merged cells) and a JSON file that records
exactly what was drawn: every text line with its box, every table cell with its row, column and spans.

    python tools/make_synth.py --out bench/synth            (needs reportlab and a Korean TTF; dev PC only)

The text is made up (it is not a real guideline: amounts and rules are invented) and the generator is
deterministic, so the PDF and the JSON in the repository are the ground truth for every OCR measurement.
Picture-only versions (scanned, skewed, low resolution) are made from this PDF by `ocrkit.synth`.
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

FONT_DIRS = ["/usr/share/fonts/truetype/nanum", "C:/Windows/Fonts"]
FONTS = {"body": "NanumMyeongjo.ttf", "bold": "NanumGothicBold.ttf", "gothic": "NanumGothic.ttf"}

PAGE_W, PAGE_H = 595.28, 841.89
MARGIN_L, MARGIN_R, MARGIN_T, MARGIN_B = 62.0, 62.0, 64.0, 60.0

PROGRAMS = ["생계급여", "의료급여", "주거급여", "교육급여", "해산급여", "장제급여", "자활급여"]
GROUPS = ["수급자", "차상위계층", "한부모가족", "장애인가구", "노인가구", "아동양육가구", "시설수급자"]
OFFICES = ["읍·면·동", "시·군·구", "시·도", "보장기관"]

SENTENCES = [
    "{prog}은 소득인정액이 기준 중위소득의 {pct}% 이하인 가구에 지급한다.",
    "{n}인 가구의 선정기준액은 월 {amt}원이며, 매년 {month}월 {day}일 고시하는 금액을 따른다.",
    "다만, {grp}에 해당하는 경우에는 {months}개월 이내에서 지급을 유예할 수 있다.",
    "{office}은 신청일로부터 {days}일 이내에 조사를 마치고 결과를 통지하여야 한다.",
    "재산의 소득환산율은 일반재산 월 {r1}%, 금융재산 월 {r2}%, 자동차 월 {r3}%를 적용한다.",
    "기본재산액은 대도시 {amt}원, 중소도시 {amt2}원, 농어촌 {amt3}원으로 한다.",
    "부양의무자의 소득이 {amt}원 미만인 경우 부양능력이 없는 것으로 본다.",
    "급여는 매월 {day}일에 지급하며, 지급일이 공휴일이면 그 전날 지급한다.",
    "{grp}은 근로소득의 {pct}%를 공제한 후 소득인정액을 산정한다.",
    "연간 지원 한도는 1인당 {amt}원이고, 초과분은 본인이 부담한다.",
    "{year}년 {month}월 {day}일부터 시행하며, 시행 전 신청한 건에도 적용한다.",
    "확인조사는 연 {k}회 실시하되, 변동이 잦은 가구는 {k2}회까지 늘릴 수 있다.",
    "※ 금융재산 중 {amt}원 이하는 생활준비금으로 보아 재산에서 제외한다.",
    "의료급여 1종 수급자의 본인부담금은 외래 1회당 {won}원, 약국 {won2}원이다.",
    "{prog} 신청 시 제출서류는 신청서, 소득·재산 신고서, 금융정보 제공 동의서 등 {k}종이다.",
    "중위소득 {pct}% 초과 {pct2}% 이하 구간은 급여액의 {pct3}%를 감액하여 지급한다.",
    "주거급여 임차가구의 기준임대료는 1급지 {amt}원, 4급지 {amt2}원이다.",
    "보장기관은 지급 결정 후 {days}일 이내에 수급자 계좌로 입금하여야 한다.",
]

HEADINGS_1 = ["Ⅰ. 사업 개요", "Ⅱ. 선정기준", "Ⅲ. 급여의 종류와 수준", "Ⅳ. 신청 및 조사", "Ⅴ. 사후관리",
              "Ⅵ. 급여 지급"]
HEADINGS_2 = ["1. 소득인정액 산정", "2. 재산의 범위", "3. 부양의무자 기준", "4. 급여 지급 절차",
              "5. 확인조사", "6. 지급 중지와 환수"]
HEADINGS_3 = ["가. 기본 원칙", "나. 공제 대상", "다. 특례", "라. 예외 사항"]


def money(rng: random.Random, lo: int, hi: int, step: int = 10) -> str:
    return f"{rng.randrange(lo, hi, step):,}"


def fill(tpl: str, rng: random.Random) -> str:
    vals = {
        "prog": rng.choice(PROGRAMS), "grp": rng.choice(GROUPS), "office": rng.choice(OFFICES),
        "pct": rng.choice([30, 32, 40, 46, 48, 50, 60, 75]), "pct2": rng.choice([50, 60, 75, 100]),
        "pct3": rng.choice([10, 20, 30, 50]), "n": rng.randint(1, 7), "amt": money(rng, 300_000, 9_000_000),
        "amt2": money(rng, 200_000, 6_000_000), "amt3": money(rng, 100_000, 4_000_000),
        "month": rng.randint(1, 12), "day": rng.randint(1, 28), "months": rng.choice([3, 6, 12]),
        "days": rng.choice([14, 30, 60]), "r1": rng.choice(["4.17", "1.04", "6.26"]),
        "r2": rng.choice(["6.26", "2.08"]), "r3": rng.choice(["100", "4.17"]), "year": rng.choice([2025, 2026]),
        "k": rng.randint(2, 6), "k2": rng.randint(4, 12), "won": f"{rng.choice([1000, 1500, 2000]):,}",
        "won2": rng.choice(["500", "1,000"]),
    }
    return tpl.format(**vals)


def table_income(rng: random.Random) -> dict:
    """가구원수 x 기준: header of two rows, the first header cell spanning two rows, a group header spanning
    columns. Amounts are made up."""
    sizes = ["1인", "2인", "3인", "4인", "5인", "6인"]
    base = [rng.randrange(2_300_000, 2_500_000) // 10 * 10]
    for i in range(1, 6):
        base.append(base[-1] + rng.randrange(900_000, 1_300_000) // 10 * 10)
    rows = [[{"text": "구 분", "rs": 2}, {"text": "기준 중위소득 대비 선정기준", "cs": 3}, None, None, {"text": "비고", "rs": 2}],
            [None, {"text": "생계(32%)"}, {"text": "주거(48%)"}, {"text": "교육(50%)"}, None]]
    for i, s in enumerate(sizes):
        b = base[i]
        rows.append([{"text": s}, {"text": f"{b * 32 // 100:,}"}, {"text": f"{b * 48 // 100:,}"},
                     {"text": f"{b // 2:,}"}, {"text": "" if i else "단독가구"}])
    return {"rows": rows, "widths": [70, 100, 100, 100, 90], "header_rows": 2}


def table_rates(rng: random.Random) -> dict:
    rows = [[{"text": "재산 종류"}, {"text": "환산율(월)"}, {"text": "공제액"}, {"text": "적용 대상"}]]
    kinds = ["일반재산", "금융재산", "자동차", "주거용재산"]
    for k in kinds:
        rows.append([{"text": k}, {"text": f"{rng.choice(['4.17', '6.26', '1.04', '100'])}%"},
                     {"text": f"{money(rng, 1_000_000, 99_000_000, 10_000)}원"},
                     {"text": rng.choice(["전 가구", "수급자", "차상위", "-"])}])
    rows.append([{"text": "합 계", "cs": 2}, None, {"text": ""}, {"text": "-"}])
    return {"rows": rows, "widths": [110, 90, 140, 120], "header_rows": 1}


def table_schedule(rng: random.Random) -> dict:
    rows = [[{"text": "단계"}, {"text": "처리 기관"}, {"text": "기한"}, {"text": "근거"}]]
    for i, (st, off) in enumerate([("신청 접수", "읍·면·동"), ("소득·재산 조사", "시·군·구"),
                                   ("보장 결정", "시·군·구"), ("급여 지급", "보장기관")], 1):
        rows.append([{"text": f"{i}단계 {st}"}, {"text": off}, {"text": f"{rng.choice([7, 14, 30])}일 이내"},
                     {"text": f"제{rng.randint(5, 40)}조"}])
    rows[2][3] = {"text": f"제{rng.randint(5, 40)}조", "rs": 2}
    rows[3][3] = None
    return {"rows": rows, "widths": [130, 100, 90, 100], "header_rows": 1}


class Doc:
    def __init__(self, out_pdf: Path, fonts: dict):
        from reportlab.pdfgen import canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        for key, path in fonts.items():
            pdfmetrics.registerFont(TTFont(key, str(path)))
        self.metrics = pdfmetrics
        self.c = canvas.Canvas(str(out_pdf), pagesize=(PAGE_W, PAGE_H))
        self.c.setTitle("합성 시험 문서(실제 지침 아님)")
        self.pages: list[dict] = []
        self.bookmarks: list[dict] = []
        self.new_page()

    def new_page(self):
        if self.pages:
            self._furniture()
            self.c.showPage()
        self.pages.append({"page": len(self.pages) + 1, "lines": [], "tables": [], "headings": []})
        self.y = MARGIN_T

    def _furniture(self):
        p = self.pages[-1]
        txt = f"- {p['page']} -"
        self.text(txt, (PAGE_W - self.width(txt, "gothic", 9)) / 2, PAGE_H - 36, "gothic", 9, kind="page_number")

    def width(self, s, font, size):
        return self.metrics.stringWidth(s, font, size)

    def text(self, s, x, y_top, font, size, kind="body"):
        """Draw s with its top at y_top (top-left page frame); record the line."""
        asc = size * 0.80
        self.c.setFont(font, size)
        self.c.drawString(x, PAGE_H - (y_top + asc), s)
        w = self.width(s, font, size)
        self.pages[-1]["lines"].append({"text": s, "bbox": [round(x, 2), round(y_top, 2), round(x + w, 2),
                                                            round(y_top + size, 2)], "size": size, "kind": kind})

    def ensure(self, h):
        if self.y + h > PAGE_H - MARGIN_B:
            self.new_page()

    def heading(self, s, level):
        size = {1: 15, 2: 12.5, 3: 11}[level]
        self.y += {1: 10, 2: 8, 3: 5}[level]
        self.ensure(size * 1.6)
        self.text(s, MARGIN_L + (level - 1) * 8, self.y, "bold", size, kind=f"heading{level}")
        self.pages[-1]["headings"].append({"text": s, "level": level})
        self.c.bookmarkPage(f"h{len(self.bookmarks)}")
        self.c.addOutlineEntry(s, f"h{len(self.bookmarks)}", level=level - 1)
        self.bookmarks.append({"title": s, "page": self.pages[-1]["page"], "level": level})
        self.y += size * 1.6

    def paragraph(self, s, size=10.5, indent=0.0, mark="", font="body"):
        lead = size * 1.62
        x0 = MARGIN_L + 16 + indent
        maxw = PAGE_W - MARGIN_R - x0
        words = (mark + " " + s).split() if mark else s.split()
        line = ""
        first = True
        for w in words:
            cand = (line + " " + w) if line else w
            if self.width(cand, font, size) > maxw - (0 if first else 10) and line:
                self.ensure(lead)
                self.text(line, x0 + (0 if first else 10), self.y, font, size)
                self.y += lead
                line, first = w, False
            else:
                line = cand
        if line:
            self.ensure(lead)
            self.text(line, x0 + (0 if first else 10), self.y, font, size)
            self.y += lead

    def table(self, spec: dict, size=9.5):
        widths = spec["widths"]
        rows = spec["rows"]
        rh = size * 2.3
        total_w = sum(widths)
        x_start = (PAGE_W - total_w) / 2
        self.y += 4
        self.ensure(rh * len(rows) + 6)
        top = self.y
        xs = [x_start]
        for w in widths:
            xs.append(xs[-1] + w)
        ys = [top + i * rh for i in range(len(rows) + 1)]
        c = self.c
        cells = []
        # header shading first, then text, then borders
        for r, row in enumerate(rows):
            for col, cell in enumerate(row):
                if cell is None:
                    continue
                rs, cs = cell.get("rs", 1), cell.get("cs", 1)
                x0, x1, y0, y1 = xs[col], xs[col + cs], ys[r], ys[r + rs]
                head = r < spec["header_rows"]
                if head:
                    c.setFillGray(0.88)
                    c.rect(x0, PAGE_H - y1, x1 - x0, y1 - y0, stroke=0, fill=1)
                    c.setFillGray(0)
                cells.append({"row": r, "col": col, "rowspan": rs, "colspan": cs, "text": cell["text"],
                              "header": head, "bbox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]})
        for cell in cells:
            t = cell["text"]
            if not t:
                continue
            font = "bold" if cell["header"] else "gothic"
            x0, y0, x1, y1 = cell["bbox"]
            w = self.width(t, font, size)
            self.text(t, (x0 + x1 - w) / 2, (y0 + y1 - size) / 2, font, size, kind="table")
        c.setLineWidth(0.6)
        c.setStrokeGray(0)
        # each cell's own four edges, as HWP and Word exports draw them
        for cell in cells:
            x0, y0, x1, y1 = cell["bbox"]
            c.rect(x0, PAGE_H - y1, x1 - x0, y1 - y0, stroke=1, fill=0)
        self.pages[-1]["tables"].append({"bbox": [round(xs[0], 2), round(top, 2), round(xs[-1], 2),
                                                  round(ys[-1], 2)],
                                         "rows": len(rows), "cols": len(widths), "header_rows": spec["header_rows"],
                                         "cells": cells})
        self.y = ys[-1] + 12

    def save(self):
        self._furniture()
        self.c.save()


def build(out_dir: Path, seed: int = 20261211, pages: int = 6) -> dict:
    fonts = {}
    for key, name in FONTS.items():
        for d in FONT_DIRS:
            if (Path(d) / name).exists():
                fonts[key] = Path(d) / name
                break
        else:
            raise SystemExit(f"글꼴 없음: {name} ({', '.join(FONT_DIRS)})")
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf = out_dir / "synth.pdf"
    d = Doc(pdf, fonts)
    tables = [table_income, table_rates, table_schedule]
    h1 = iter(HEADINGS_1)
    k = 0
    while len(d.pages) <= pages:
        d.heading(next(h1, "Ⅶ. 기타"), 1)
        for h2 in rng.sample(HEADINGS_2, 2):
            d.heading(h2, 2)
            for h3 in rng.sample(HEADINGS_3, 2):
                d.heading(h3, 3)
                for _ in range(rng.randint(2, 3)):
                    d.paragraph(fill(rng.choice(SENTENCES), rng), mark=rng.choice(["○", "-", ""]))
                if rng.random() < 0.5:
                    d.paragraph(fill(rng.choice(SENTENCES), rng).lstrip("※ "), size=8.5, mark="※", font="gothic")
            d.table(tables[k % len(tables)](rng))
            k += 1
            if len(d.pages) > pages:
                break
    d.save()
    truth = {"schema": "local-ocr/synth-truth-1", "note": "합성 시험 문서. 지침 원문이 아니며 금액·규칙은 지어낸 것이다.",
             "seed": seed, "fonts": {k: v.name for k, v in fonts.items()}, "page_size": [PAGE_W, PAGE_H],
             "bookmarks": d.bookmarks, "pages": d.pages}
    (out_dir / "truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"pdf": str(pdf), "pages": len(d.pages), "tables": sum(len(p["tables"]) for p in d.pages),
            "cells": sum(len(t["cells"]) for p in d.pages for t in p["tables"]),
            "lines": sum(len(p["lines"]) for p in d.pages)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="bench/synth")
    ap.add_argument("--seed", type=int, default=20261211)
    ap.add_argument("--pages", type=int, default=6)
    a = ap.parse_args()
    print(json.dumps(build(Path(a.out), a.seed, a.pages), ensure_ascii=False))


if __name__ == "__main__":
    main()
