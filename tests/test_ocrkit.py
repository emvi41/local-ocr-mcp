"""Unit tests that need no OCR engine: parsers, image writer, PDF scan, gates, page assembly, settings and
hash checks, jobs, MCP protocol, no-network rule.

Run: python -X utf8 -m unittest discover -s tests -v
"""
from __future__ import annotations

import ast
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ocrkit import config, engines, gates, images, jobs, mcp_server, pdfscan, pipeline, raster, store  # noqa: E402
from pdfgen import make_pdf, stripes  # noqa: E402


def W(text, x0, y0, x1, y1, conf=0.95, line=0):
    return {"text": text, "bbox": [x0, y0, x1, y1], "conf": conf, "line": line}


class FakeEngine:
    """Returns words in pixel coordinates of the region image; used through engines.CLASSES."""
    name = "fake"
    words: list = []
    calls: list = []

    def __init__(self, cfg, settings):
        self.cfg = cfg

    def available(self):
        return {"available": True, "version": "fake-1"}

    def version(self):
        return "fake-1"

    def recognize(self, image_path, dpi):
        FakeEngine.calls.append(image_path)
        return {"engine": "fake", "version": "fake-1", "words": [dict(w) for w in self.words], "lines": []}


class FakeEngine2(FakeEngine):
    name = "fake2"
    words: list = []

    def recognize(self, image_path, dpi):
        return {"engine": "fake2", "version": "fake-1", "words": [dict(w) for w in self.words], "lines": []}


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()


# ---------------------------------------------------------------- engine output parsers

class ParserTests(unittest.TestCase):
    def test_tesseract_tsv(self):
        tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
               "1\t1\t0\t0\t0\t0\t0\t0\t100\t50\t-1\t\n"
               "5\t1\t1\t1\t1\t1\t10\t20\t30\t12\t96.5\t기준\n"
               "5\t1\t1\t1\t1\t2\t45\t20\t40\t12\t71\t3,044,848\n"
               "5\t1\t1\t1\t2\t1\t10\t40\t30\t12\t-1\t \n")
        ws = engines.parse_tesseract_tsv(tsv)
        self.assertEqual([w["text"] for w in ws], ["기준", "3,044,848"])
        self.assertEqual(ws[0]["bbox"], [10, 20, 40, 32])
        self.assertAlmostEqual(ws[1]["conf"], 0.71)
        self.assertEqual(ws[0]["line"], "1.1.1")

    def test_rapidocr(self):
        ans = {"code": 100, "data": [{"box": [[10, 5], [60, 5], [60, 20], [10, 20]], "score": 0.98, "text": "합계 30"}]}
        ws = engines.parse_rapidocr(ans)
        self.assertEqual(ws[0]["bbox"], [10, 5, 60, 20])
        self.assertEqual(ws[0]["conf"], 0.98)
        self.assertEqual(engines.parse_rapidocr({"code": 101, "data": "No text"}), [])
        with self.assertRaises(engines.EngineError):
            engines.parse_rapidocr({"code": 203, "data": "image decode failed"})

    def test_winocr(self):
        info = {"ok": True, "lines": [{"text": "기준 중위소득", "words": [{"text": "기준", "x": 1, "y": 2, "w": 10, "h": 5},
                                                                    {"text": "중위소득", "x": 12, "y": 2, "w": 20, "h": 5}]},
                                      {"text": "32%", "words": {"text": "32%", "x": 1, "y": 9, "w": 8, "h": 5}}]}
        ws = engines.parse_winocr(info)
        self.assertEqual(len(ws), 3)
        self.assertIsNone(ws[0]["conf"])
        self.assertEqual(ws[2]["bbox"], [1.0, 9.0, 9.0, 14.0])
        self.assertEqual(ws[2]["line"], 1)

    def test_ps_command_quotes(self):
        cmd = engines.ps_command({"Mode": "ocr", "Image": "C:\\a'b\\p.png", "Dpi": 300, "Flag": True})
        self.assertTrue(cmd.startswith("$P = @{ Mode = 'ocr'; Image = 'C:\\a''b\\p.png'; Dpi = 300; Flag = $true }"))
        self.assertIn("Windows.Media.Ocr", cmd)


# ---------------------------------------------------------------- images

def _png_rows(path):
    data = Path(path).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, ihdr = 8, b"", None
    while pos < len(data):
        n = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + n]
        crc = struct.unpack(">I", data[pos + 8 + n:pos + 12 + n])[0]
        assert zlib.crc32(kind + body) & 0xFFFFFFFF == crc
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        if kind == b"IDAT":
            idat += body
        pos += 12 + n
    return ihdr, zlib.decompress(idat)


class ImageTests(TmpCase):
    def test_png_gray_rgb_palette(self):
        p = images.write_png(self.dir / "g.png", 3, 2, bytes([0, 128, 255, 1, 2, 3]), 0, 8)
        ihdr, raw = _png_rows(p)
        self.assertEqual(ihdr[:4], (3, 2, 8, 0))
        self.assertEqual(raw, b"\x00\x00\x80\xff\x00\x01\x02\x03")
        self.assertEqual(images.image_size(p), (3, 2))
        p = images.write_png(self.dir / "c.png", 1, 1, bytes([1, 2, 3]), 2, 8)
        self.assertEqual(_png_rows(p)[0][3], 2)
        p = images.write_png(self.dir / "i.png", 9, 1, bytes([0xFF, 0x80]), 3, 1, b"\x00\x00\x00\xff\xff\xff")
        ihdr, raw = _png_rows(p)
        self.assertEqual((ihdr[2], ihdr[3]), (1, 3))
        self.assertEqual(raw, b"\x00\xff\x80")

    def test_jpeg_size(self):
        # SOI, APP0 stub, SOF0 with 40x30
        jpg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08\x00\x1e\x00\x28\x03" + b"\x00" * 9 + b"\xff\xd9"
        (self.dir / "a.jpg").write_bytes(jpg)
        self.assertEqual(images.image_size(self.dir / "a.jpg"), (40, 30))


# ---------------------------------------------------------------- PDF scan

def sample_pdf(path: Path) -> Path:
    pages = [
        {"text": [(30, 40, 12, "Rule one: income below 1,500,000 won"), (30, 70, 12, "Second line of text here")]},
        {"image": (50, 50, 200, 100, 100, 50, stripes(100, 50))},
        {},
        {"text": [(30, 20, 12, "Header text of the mixed page is long")],
         "image": (50, 100, 200, 100, 100, 50, stripes(100, 50))},
    ]
    path.write_bytes(make_pdf(pages))
    return path


class ScanTests(TmpCase):
    def test_plans_and_glyph_count(self):
        pdf = sample_pdf(self.dir / "s.pdf")
        sc = pdfscan.scan(pdf)
        plans = [p["plan"] for p in sc["pages"]]
        self.assertEqual(plans, ["text_layer", "ocr", "empty", "mixed"])
        p1 = sc["pages"][0]
        expect = sum(1 for ch in "Rule one: income below 1,500,000 wonSecond line of text here" if not ch.isspace())
        self.assertEqual(p1["measured_chars"], expect)
        self.assertEqual(p1["assembled_chars"], expect)
        img = sc["pages"][1]["images"][0]
        self.assertEqual(img["role"], "content")
        self.assertEqual(img["pixels"], [100, 50])
        self.assertAlmostEqual(img["bbox"][0], 50, delta=0.5)
        self.assertAlmostEqual(img["bbox"][1], 50, delta=0.5)  # top-left origin
        s = pdfscan.summary(sc)
        self.assertEqual(s["plan"], {"text_layer": 1, "ocr": 1, "empty": 1, "mixed": 1})
        json.dumps(pdfscan.public(sc))  # serializable

    def test_embedded_image_export(self):
        pdf = sample_pdf(self.dir / "s.pdf")
        sc = pdfscan.scan(pdf)
        regions, skipped = raster.embedded(sc["pages"][1], self.dir / "img")
        self.assertEqual(skipped, [])
        self.assertEqual(regions[0]["pixels"], [100, 50])
        ihdr, raw = _png_rows(regions[0]["path"])
        self.assertEqual(ihdr[:2], (100, 50))
        self.assertEqual(raw[1:101], stripes(100, 50)[:100])

    def test_points_mapping(self):
        reg = {"bbox": [50, 50, 250, 150], "pixels": [100, 50]}
        out = raster.to_points([W("x", 10, 5, 20, 10)], reg)
        self.assertEqual(out[0]["bbox"], [70.0, 60.0, 90.0, 70.0])


# ---------------------------------------------------------------- gates

G = dict(config.DEFAULT["gates"])


class GateTests(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(gates.numbers("3,044,848원과 32% 그리고 2.5배"), ["3044848", "32", "2.5"])
        self.assertEqual(gates.numbers("1,500,000"), ["1500000"])

    def test_confidence(self):
        ws = [W("기준", 0, 0, 10, 10, 0.95), W("1,000", 12, 0, 30, 10, 0.85)]
        r = gates.confidence_gate(ws, G)
        self.assertEqual(r["state"], "fail")
        self.assertEqual(r["low_numbers"][0]["text"], "1,000")
        self.assertEqual(gates.confidence_gate([W("기준", 0, 0, 1, 1, None)], G)["state"], "unmeasured")

    def test_two_engine_numbers(self):
        a = [W("3,044,848", 0, 0, 50, 10)]
        self.assertEqual(gates.number_agreement(a, [W("3044848", 1, 1, 49, 9)])["state"], "pass")
        r = gates.number_agreement(a, [W("3,014,848", 1, 1, 49, 9)])
        self.assertEqual(r["state"], "fail")
        self.assertEqual(r["disagree"][0]["secondary_saw"], ["3014848"])
        self.assertEqual(gates.number_agreement(a, None)["state"], "unverified")

    def test_layer_agreement(self):
        lines = [{"text": "기준 1,500,000원", "bbox": [0, 0, 100, 10]}]
        self.assertEqual(gates.layer_agreement([W("1,500,000원", 40, 0, 90, 10)], lines)["state"], "pass")
        self.assertEqual(gates.layer_agreement([W("1,800,000원", 40, 0, 90, 10)], lines)["state"], "fail")

    def test_layer_agreement_ignores_low_conf_digits_over_numberless_text(self):
        # real case (2026 사업안내 p.33): a diagram label '(공적자료 요청 시' read as "28" (Tesseract conf 0.7749)
        lines = [{"text": "(공적자료 요청 시", "bbox": [0, 0, 100, 10]}]
        r = gates.layer_agreement([W("28", 30, 0, 45, 10, conf=0.7749)], lines)
        self.assertEqual(r["state"], "n/a")
        self.assertEqual(r["ocr_only_low_conf"][0]["value"], "28")
        # a confident visible number where the layer has none still counts
        self.assertEqual(gates.layer_agreement([W("300,000원", 30, 0, 90, 10, conf=0.97)], lines)["state"], "fail")

    def test_table_total(self):
        rows = [("1인", 100, 10), ("2인", 200, 20), ("3인", 300, 30), ("합계", 600, 60)]
        ws = []
        for i, (lab, a, b) in enumerate(rows):
            y = i * 20
            ws += [W(lab, 0, y, 20, y + 10), W(str(a), 40, y, 60, y + 10), W(str(b), 80, y, 100, y + 10)]
        self.assertEqual(gates.table_check(ws)["state"], "pass")
        ws[-2] = W("650", 40, 60, 60, 70)  # misread total
        r = gates.table_check(ws)
        self.assertEqual(r["state"], "fail")
        self.assertEqual(r["findings"][0]["kind"], "total")

    def test_table_monotonic(self):
        vals = [100, 200, 300, 250, 500]  # 4인 misread
        ws = []
        for i, v in enumerate(vals):
            ws += [W(f"{i + 1}인", 0, i * 20, 20, i * 20 + 10), W(f"{v:,}", 40, i * 20, 80, i * 20 + 10)]
        r = gates.table_check(ws)
        self.assertEqual(r["state"], "fail")
        self.assertEqual(r["findings"][0]["at"], 4)

    def test_toc(self):
        pages = {5: "제2편 신청 및 선정기준\n1. 급여신청 주체", 9: "다른 내용"}
        r = gates.toc_check([{"title": "1. 급여신청 주체", "page": 5}, {"title": "3. 신청 구비서류", "page": 9}], pages)
        self.assertEqual((r["found"], len(r["missing"])), (1, 1))

    def test_verdict(self):
        page = {"gates": {"confidence": {"state": "pass"}, "numbers": {"state": "unverified", "numbers": 2}}}
        self.assertEqual(gates.verdict(page, G)["gate"], "hold")
        self.assertEqual(gates.verdict(page, dict(G, require_two_engines=False))["gate"], "pass")
        page = {"gates": {"confidence": {"state": "unmeasured"}, "numbers": {"state": "n/a"}}}
        self.assertEqual(gates.verdict(page, G)["gate"], "pass")


# ---------------------------------------------------------------- page assembly

def _row(plan, lines, measured=None, usable=True):
    m = measured if measured is not None else sum(1 for ln in lines for c in ln["text"] if not c.isspace())
    return {"page": 1, "plan": plan, "lines": lines, "text_layer_usable": usable, "measured_chars": m,
            "assembled_chars": m, "reasons": []}


class AssembleTests(unittest.TestCase):
    S = config.DEFAULT

    def test_mixed_keeps_only_image_text(self):
        lines = [{"text": "제1조 소득 기준", "bbox": [50, 50, 200, 62]}, {"text": "다음 문단", "bbox": [50, 300, 150, 312]}]
        ocr = {"a": [W("제1조", 50, 50, 80, 62, line=1), W("소득", 82, 50, 110, 62, line=1), W("기준", 112, 50, 140, 62, line=1),
                     W("표", 50, 150, 70, 162, line=2), W("1,000원", 80, 150, 130, 162, line=2)],
               "b": [W("표", 50, 150, 70, 162), W("1,000원", 80, 150, 130, 162)]}
        p = pipeline.assemble(_row("mixed", lines), ocr, self.S, ["a", "b"])
        self.assertEqual(p["text"].splitlines(), ["제1조 소득 기준", "표 1,000원", "다음 문단"])
        self.assertEqual(p["source"], "mixed")
        self.assertEqual(p["ocr_chars"], 7)
        self.assertEqual(p["chars"], p["measured_chars"] + p["ocr_chars"])
        self.assertEqual(p["quality"]["gate"], "pass")
        self.assertEqual(p["gates"]["layer"]["state"], "pass")

    def test_shifted_text_layer_is_registered(self):
        texts = ["국민기초생활보장 급여종류별 안내", "생계급여 보건복지상담센터(129)", "주거급여 콜센터(1599-0001)",
                 "교육급여 콜센터(02-6222-6060)"]
        lines = [{"text": t, "bbox": [86, 560 + 12 * i, 300, 570 + 12 * i]} for i, t in enumerate(texts)]
        ocr_words = []
        for i, t in enumerate(texts):  # visible text 23pt lower and 6pt left of the layer
            x = 80
            for tok in t.split():
                ocr_words.append(W(tok, x, 583 + 12 * i, x + 10 * len(tok), 593 + 12 * i, line=i))
                x += 10 * len(tok) + 4
        p = pipeline.assemble(_row("mixed", lines), {"a": ocr_words, "b": ocr_words}, self.S, ["a", "b"])
        self.assertTrue(p["registration"]["applied"])
        self.assertEqual(p["ocr_chars"], 0)  # nothing duplicated
        self.assertTrue(any("어긋남" in w for w in p["warnings"]))

    def test_no_engine_is_missing(self):
        p = pipeline.assemble(_row("ocr", [], 0, False), None, self.S, [])
        self.assertEqual(p["quality"]["gate"], "missing")
        self.assertEqual(p["source"], "missing")
        self.assertEqual(p["text"], "")

    def test_cid_glyphs_counted_once(self):
        lines = [{"text": "기준(cid:12)액", "bbox": [0, 0, 100, 10]}]
        p = pipeline.assemble(_row("text_layer", lines, measured=3), None, self.S, [])
        self.assertEqual(p["text"], "기준\ufffd액")
        self.assertEqual(p["chars"], 4)

    def test_running_heads_do_not_hold(self):
        words = {pg: [W("2026", 20, 10, 50, 20, 0.5, line=0)] for pg in (1, 2, 3, 4)}
        bands = pipeline.running_bands(words)
        ocr = {"a": words[1]}
        p = pipeline.assemble(_row("ocr", [], 0, False), ocr, self.S, ["a"], bands=bands)
        self.assertEqual(p["quality"]["gate"], "pass")
        self.assertTrue(p["spans"][0]["running"])

    def test_grid_lower_than_a_line_is_not_a_table(self):
        # guideline p142: a pink banner '이자소득 산정 예시' drawn with a rounded box gave a 'table' 10 pt high with
        # five cells cut through its letters, and the stroke of 시 alone in a cell was read '1:'. A grid lower than
        # the words holds no row of text; its words stay a page line. Tables of one or two text rows stay.
        from ocrkit import tables as tb

        def grid(xs, ys):
            return tb.grid([(y, xs[0], xs[-1]) for y in ys], [(x, ys[0], ys[-1]) for x in xs])
        thin = grid([104, 113, 124, 140, 146, 166], [107, 113, 117])
        real = grid([100, 200, 300], [200, 215, 230])
        one = grid([100, 200, 300], [300, 314])
        row = dict(_row("ocr", [], 0, False), tables=[thin, real, one])
        ocr = {"a": [W("이자소득 산정 예시", 100, 104, 170, 118, line=0),
                     W("구분", 105, 202, 150, 213, line=1), W("금액", 205, 202, 250, 213, line=1),
                     W("이자", 105, 217, 150, 228, line=2), W("1,000", 205, 217, 250, 228, line=2),
                     W("합계", 105, 302, 150, 313, line=3), W("2,000", 205, 302, 250, 313, line=3)]}
        p = pipeline.assemble(row, ocr, self.S, ["a"])
        self.assertEqual([t["bbox"][1] for t in p["tables"]], [200, 300])
        self.assertIn("이자소득 산정 예시", p["text"])

    def test_grid_inside_one_word_is_not_a_table(self):
        # guideline p497 cover '제10편': the title's big letters cut into a 22 pt 'table'; the cell over '0' read
        # '-' and the page's 10 was lost. A grid within one word's box is that word's strokes; a real table of
        # two rows next to it stays
        from ocrkit import tables as tb

        def grid(xs, ys):
            return tb.grid([(y, xs[0], xs[-1]) for y in ys], [(x, ys[0], ys[-1]) for x in xs])
        title = grid([298, 314, 327, 340, 352], [168, 185, 190])
        real = grid([100, 200, 300], [300, 315, 330])
        row = dict(_row("ocr", [], 0, False), tables=[title, real])
        ocr = {"a": [W("제10편", 296, 166, 354, 191, line=0),
                     W("구분", 105, 302, 150, 313, line=1), W("금액", 205, 302, 250, 313, line=1),
                     W("이자", 105, 317, 150, 328, line=2), W("1,000", 205, 317, 250, 328, line=2)]}
        p = pipeline.assemble(row, ocr, self.S, ["a"])
        self.assertEqual([t["bbox"][1] for t in p["tables"]], [300])
        self.assertIn("제10편", p["text"])

    def test_page_number_below_the_body_is_not_a_margin_tab(self):
        # guideline p81 at 200 dpi: the page number '55' read 8 pt wide and 13 pt high beyond the column's right
        # edge looked upright and was left out of the checks; it lies below the body, in the page's bottom tenth
        lines = [{"text": f"본문 줄 {i}", "bbox": [90, 100 + 80 * i, 480, 112 + 80 * i]} for i in range(7)]
        row = dict(_row("mixed", lines), height=765, width=567)
        tab = W("4", 530, 300, 541, 330, 0.11, line=7)
        num = W("55", 483, 704, 491, 717, line=8)
        p = pipeline.assemble(row, {"a": [tab, num], "b": [W("후", 530, 300, 541, 330, line=7),
                                                          W("55", 483, 704, 491, 717, line=8)]}, self.S, ["a", "b"])
        sp = {s_["text"]: s_ for s_ in p["spans"] if s_["source"] == "ocr"}
        self.assertTrue(sp["4"].get("margin"))
        self.assertFalse(sp["55"].get("margin"))

    def test_margin_tab_does_not_hold_but_body_does(self):
        lines = [{"text": f"본문 줄 {i}", "bbox": [90, 100 + 20 * i, 500, 112 + 20 * i]} for i in range(6)]
        tab = W("4", 530, 300, 541, 330, 0.11, line=7)  # upright, right of the body column
        p = pipeline.assemble(_row("mixed", lines), {"a": [tab], "b": [W("후", 530, 300, 541, 330, line=7)]},
                              self.S, ["a", "b"])
        self.assertEqual(p["quality"]["gate"], "pass")
        self.assertTrue(p["spans"][-1].get("margin") or any(s.get("margin") for s in p["spans"]))
        self.assertIn("4", p["text"])
        inside = W("4", 300, 300, 311, 330, 0.11, line=7)  # same mark inside the body column is judged
        p = pipeline.assemble(_row("mixed", lines), {"a": [inside], "b": [W("후", 300, 300, 311, 330, line=7)]},
                              self.S, ["a", "b"])
        self.assertEqual(p["quality"]["gate"], "hold")
        off = dict(self.S, gates=dict(self.S["gates"], margin_vertical_ratio=0))
        p = pipeline.assemble(_row("mixed", lines), {"a": [tab], "b": [W("후", 530, 300, 541, 330, line=7)]},
                              off, ["a", "b"])
        self.assertEqual(p["quality"]["gate"], "hold")
        wide = W("2026", 530, 300, 580, 312, 0.11, line=7)  # lying text in the margin is still judged
        p = pipeline.assemble(_row("mixed", lines), {"a": [wide], "b": [W("2026", 530, 300, 580, 312, line=7)]},
                              self.S, ["a", "b"])
        self.assertEqual(p["quality"]["gate"], "hold")


# ---------------------------------------------------------------- settings and hashes

class ConfigTests(TmpCase):
    def test_verify_and_pin(self):
        exe = self.dir / "fake-ocr.exe"
        exe.write_bytes(b"program v1")
        files = {"exe": str(exe)}
        self.assertEqual(config.verify(files, {}, False)["state"], "unverified")
        self.assertFalse(config.verify(files, {}, False)["usable"])
        self.assertTrue(config.verify(files, {}, True)["usable"])
        work = self.dir / "w"
        config.set_value(work, "render.command.argv", [str(exe), "{pdf}"])
        pinned = config.pin(work, "command")["pinned"]["exe"]
        self.assertEqual(pinned, store.sha256_file(exe))
        cfg = config.load(work)
        self.assertEqual(config.verify(files, cfg["render"]["command"]["files"], False)["state"], "verified")
        exe.write_bytes(b"program v2 (changed)")
        r = config.verify(files, cfg["render"]["command"]["files"], True)
        self.assertEqual(r["state"], "mismatch")
        self.assertFalse(r["usable"])  # a changed file is never used, even with allow_unverified
        self.assertEqual(config.verify({"exe": str(self.dir / "none.exe")}, {}, True)["state"], "missing")

    def test_choose(self):
        st = {"rapidocr": {"usable": False}, "tesseract": {"usable": True}, "winocr": {"usable": True}}
        s = config.DEFAULT
        self.assertEqual(engines.choose(s, st), ["tesseract", "winocr"])
        with self.assertRaises(engines.EngineError):
            engines.choose(s, st, "rapidocr")
        s2 = json.loads(json.dumps(s))
        s2["engines"]["secondary"] = "none"
        self.assertEqual(engines.choose(s2, st), ["tesseract"])


# ---------------------------------------------------------------- whole pipeline with fake engines

class PipelineTests(TmpCase):
    def setUp(self):
        super().setUp()
        engines.CLASSES["fake"] = FakeEngine
        engines.CLASSES["fake2"] = FakeEngine2
        self.work = self.dir / "w"
        config.init(self.work, {"engines": {"order": ["fake", "fake2"]}, "render": {"order": ["embedded"]}})
        # 100x50 px picture drawn at 200x100 pt: 1 px = 2 pt
        FakeEngine.words = [W("기준액", 2, 2, 30, 10, 0.97, line=0), W("1,500,000원", 35, 2, 90, 10, 0.96, line=0)]
        FakeEngine2.words = [W("기준액", 2, 2, 30, 10, 0.9, line=0), W("1500000원", 35, 2, 90, 10, 0.9, line=0)]
        FakeEngine.calls = []

    def tearDown(self):
        engines.CLASSES.pop("fake", None)
        engines.CLASSES.pop("fake2", None)
        super().tearDown()

    def test_run_outputs_contract(self):
        pdf = sample_pdf(self.dir / "s.pdf")
        r = pipeline.run(self.work, str(pdf))
        self.assertEqual(r["engines"], ["fake", "fake2"])
        pages = store.read_json(r["outputs"]["pages_json"])
        self.assertEqual(pages["schema"], "local-ocr/pages-1")
        by = {p["page"]: p for p in pages["pages"]}
        self.assertEqual([by[i]["source"] for i in (1, 2, 3, 4)], ["text_layer", "ocr", "empty", "mixed"])
        self.assertIn("1,500,000원", by[2]["text"])
        self.assertEqual(by[2]["quality"]["gate"], "pass")
        self.assertEqual(by[4]["chars"], by[4]["measured_chars"] + by[4]["ocr_chars"])
        span = [s for s in by[2]["spans"] if s["source"] == "ocr"][0]
        self.assertEqual(span["bbox"], [54.0, 54.0, 230.0, 70.0])  # pixel box -> page points
        for p in pages["pages"]:  # what welfare-rule-audit's load_pages reads
            self.assertTrue({"page", "text", "source"} <= set(p))
        self.assertTrue((Path(r["doc_dir"]) / "pages" / "p0002.md").exists())
        calls = len(FakeEngine.calls)
        pipeline.run(self.work, str(pdf))  # second run: cache, no OCR call
        self.assertEqual(len(FakeEngine.calls), calls)

    def test_disagreeing_engines_hold(self):
        FakeEngine2.words = [W("기준액", 2, 2, 30, 10, 0.9, line=0), W("1,800,000원", 35, 2, 90, 10, 0.9, line=0)]
        r = pipeline.run(self.work, str(sample_pdf(self.dir / "s.pdf")), pages="2")
        self.assertEqual(r["hold_pages"], [2])
        p = pipeline.page(self.work, r["doc_id"], 2)
        self.assertTrue(any("두 엔진 숫자 불일치" in x for x in p["quality"]["reasons"]))
        # one engine only, two-engine rule relaxed by settings: pass after regate
        config.set_value(self.work, "gates.require_two_engines", False)
        FakeEngine2.words = FakeEngine.words
        self.assertEqual(pipeline.regate(self.work, r["doc_id"])["hold_pages"], [2])  # cache still disagrees

    def test_no_engines_marks_missing(self):
        config.set_value(self.work, "engines.order", [])
        r = pipeline.run(self.work, str(sample_pdf(self.dir / "s.pdf")))
        self.assertEqual(r["missing_pages"], [2, 4])
        self.assertIn("choose_error", r)

    def test_bench_identical(self):
        FakeEngine.words = []
        r = pipeline._edit_distance("기준중위소득", "기준중위소득")
        self.assertEqual(r, 0)
        self.assertEqual(pipeline._edit_distance("kitten", "sitting"), 3)


# ---------------------------------------------------------------- jobs, MCP, CLI

class JobAndMcpTests(TmpCase):
    def test_job_runs_and_is_not_overwritten(self):
        st = jobs.start(self.dir, ["numbers", "--a", "1,000", "--b", "1000"])
        out = jobs.status(self.dir, st["id"], wait=60)
        self.assertEqual(out["state"], "done", out)
        self.assertTrue(out["result"]["same"])
        self.assertEqual(jobs.status(self.dir, st["id"])["state"], "done")
        self.assertEqual(jobs.status(self.dir, "nope")["state"], "unknown")

    def test_mcp_roundtrip(self):
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "ocr_numbers", "arguments": {"a": "3,044,848원", "b": "3044848"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 5, "method": "nope"}]
        inp = "\n".join(json.dumps(m) for m in msgs) + "\n"
        proc = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "ocr.py"), "--work", str(self.dir), "mcp"],
                              input=inp.encode(), capture_output=True, timeout=60)
        out = [json.loads(x) for x in proc.stdout.decode("utf-8").splitlines()]
        self.assertEqual([o["id"] for o in out], [1, 2, 3, 4, 5])
        names = {t["name"] for t in out[1]["result"]["tools"]}
        self.assertTrue({"ocr_engines", "ocr_run", "ocr_job_status", "ocr_toc", "ocr_table_check"} <= names)
        self.assertTrue(json.loads(out[2]["result"]["content"][0]["text"])["same"])
        self.assertTrue(out[3]["result"]["isError"])
        self.assertEqual(out[4]["error"]["code"], -32601)

    def test_cli_ascii(self):
        proc = subprocess.run([sys.executable, str(ROOT / "ocr.py"), "--work", str(self.dir), "--ascii", "numbers",
                               "--a", "기준 10", "--b", "10"], capture_output=True, timeout=60)
        text = proc.stdout.decode("ascii")  # must be plain ASCII
        self.assertTrue(json.loads(text)["same"])


class NoNetworkTests(unittest.TestCase):
    BANNED = {"socket", "urllib", "http", "requests", "ftplib", "smtplib", "ssl", "asyncio", "xmlrpc", "webbrowser"}

    def test_no_network_imports(self):
        for f in (ROOT / "ocrkit").glob("*.py"):
            tree = ast.parse(f.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                for n in names:
                    if f.name == "ppocr_worker.py" and n == "socket":
                        continue  # imported only to switch connections off (test_worker_switches_off_socket)
                    self.assertNotIn(n.split(".")[0], self.BANNED, f"{f.name}: {n}")

    def test_no_shell_true(self):
        for f in (ROOT / "ocrkit").glob("*.py"):
            self.assertNotIn("shell=True", f.read_text(encoding="utf-8"), f.name)

    def test_ps1_has_no_web_calls(self):
        text = (ROOT / "ocrkit" / "winrt.ps1").read_text(encoding="utf-8").lower()
        for bad in ("invoke-webrequest", "invoke-restmethod", "net.webclient", "downloadstring", "http://", "https://"):
            self.assertNotIn(bad, text)


class BundleTests(unittest.TestCase):
    def test_bundle_installs_every_file_byte_for_byte(self):
        # regression: a content line starting with END (pdfminer psparser.py: END_KEYWORD...) ended the file early
        import importlib.util
        spec = importlib.util.spec_from_file_location("make_bundle", ROOT / "make_bundle.py")
        mb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mb)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "b.txt"
            mb.build(out)
            target = Path(td) / "kit"
            r = subprocess.run([sys.executable, str(out), "install", str(target)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = subprocess.run([sys.executable, str(out), "check", str(target)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            src = (ROOT / "vendor/py/pdfminer/psparser.py").read_bytes()
            self.assertEqual((target / "vendor/py/pdfminer/psparser.py").read_bytes(), src)
            (target / "ocr.py").write_text("changed\n", encoding="utf-8")
            r = subprocess.run([sys.executable, str(out), "check", str(target)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertIn("differs ocr.py", r.stdout)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- second reading of the same line boxes
class CheckPathTests(unittest.TestCase):
    def test_parse_check_aligns_lines(self):
        ans = {"code": 100, "data": [{"box": [[0, 0], [50, 0], [50, 10], [0, 10]], "text": "금액 1,000원", "score": .9},
                                     {"box": [[0, 20], [40, 20], [40, 30], [0, 30]], "text": "2명", "score": .9}],
               "check": [{"text": "금액 1,000원", "score": .8}, {"text": "3명", "score": .7}]}
        out = engines.parse_check(ans)
        self.assertEqual([o["line"] for o in out], [0, 1])
        self.assertEqual(out[1]["bbox"], [0, 20, 40, 30])
        self.assertTrue(all(o["same_box"] for o in out))
        self.assertEqual(engines.parse_check({"code": 101}), [])

    def test_line_agreement_both_ways(self):
        prim = [W("금액", 0, 0, 20, 10, line=0), W("1,000원", 22, 0, 50, 10, line=0), W("2명", 0, 20, 40, 30, line=1),
                W("O0은행", 0, 40, 40, 50, line=2)]
        chk = [{"text": "금액 1,000원", "bbox": [0, 0, 50, 10], "conf": .8, "line": 0, "same_box": True},
               {"text": "3명", "bbox": [0, 20, 40, 30], "conf": .7, "line": 1, "same_box": True},
               {"text": "00은행", "bbox": [0, 40, 40, 50], "conf": .7, "line": 2, "same_box": True}]
        r = gates.number_agreement(prim, chk)
        self.assertEqual(r["state"], "fail")
        self.assertEqual(r["mode"], "same_box")
        kinds = sorted(d["kind"] for d in r["disagree"])
        # line 1: 2 vs 3; line 2: 0 vs 00 (the O read as a letter by the first model): each a difference both ways
        self.assertEqual(kinds, ["check_differs", "check_differs", "only_check_read", "only_check_read"])
        ok = gates.number_agreement(prim[:2], chk[:1])
        self.assertEqual((ok["state"], ok["agree"]), ("pass", 1))

    def test_latin_roman_run_is_numbering(self):
        # guideline p105: a part's title page lists I .. V in pink circles; the first model reads Latin 'I',
        # the digit-only check model reads '1'. A run of such lines is numbering, one 'I' alone is not
        def chk(t, line, y):
            return {"text": t, "bbox": [0, y, 60, y + 10], "conf": .8, "line": line, "same_box": True}
        prim = [W("I", 0, 0, 8, 10, line=0), W("조사의 개요", 12, 0, 60, 10, line=0),
                W("IV", 0, 20, 10, 30, line=1), W("재산조사", 12, 20, 60, 30, line=1)]
        r = gates.number_agreement(prim, [chk("1 조사의 개요", 0, 0), chk("IV 재산조사", 1, 20)], None, {})
        self.assertEqual((r["state"], r.get("disagree", [])), ("n/a", []))   # no number on the page, none missed
        alone = gates.number_agreement(prim[:2], [chk("1 조사의 개요", 0, 0)], None, {})
        self.assertEqual(alone["state"], "fail")
        # the check model reads the I of 'IV' as 1 and has no V; 'IV' alone (p283) is numbering, a 4 is not read
        ones = gates.number_agreement(prim, [chk("1 조사의 개요", 0, 0), chk("1 재산조사", 1, 20)], None, {})
        self.assertEqual((ones["state"], ones.get("disagree", [])), ("n/a", []))
        iv = gates.number_agreement(prim[2:], [chk("1 재산조사", 1, 20)], None, {})
        self.assertEqual((iv["state"], iv.get("disagree", [])), ("n/a", []))
        uni = gates.number_agreement([W("Ⅳ 재산조사", 0, 20, 60, 30, line=1)], [chk("1 재산조사", 1, 20)], None, {})
        self.assertEqual(uni.get("disagree", []), [])
        # what neither the value nor the strokes give stays a difference: 'IV' with a check 11 or 7, 'I' alone
        # with a check 1
        for t in ("11 재산조사", "7 재산조사"):
            self.assertEqual(gates.number_agreement(prim[2:], [chk(t, 1, 20)], None, {})["state"], "fail", t)
        self.assertEqual(gates.number_agreement(prim[:2], [chk("1 조사의 개요", 0, 0)], None, {})["state"], "fail")

    def test_check_reading_point_and_bullet(self):
        # the check model drops the point of 4.17% and reads the bullet ○ as a zero: the digits still agree,
        # and the pairing by digits is kept in the result for a person to see
        prim = [W("○ 2025년 소득환산율 4.17%", 0, 0, 90, 10, line=0)]
        chk = [{"text": "02025년 소득환산율 417%", "bbox": [0, 0, 90, 10], "conf": .8, "line": 0, "same_box": True}]
        r = gates.number_agreement(prim, chk, None, {})
        self.assertEqual(r["state"], "pass")
        self.assertEqual(r["digits_only"][0]["value"], "4.17")
        self.assertEqual(r["confirmed_lines"], [0])
        strict = gates.number_agreement(prim, chk, None, {"separator_from_primary": False, "zero_bullet_ok": False})
        self.assertEqual(strict["state"], "fail")
        # a different digit is still a disagreement, and a lone zero needs a bullet to be explained
        bad = [{"text": "02025년 소득환산율 4.71%", "bbox": [0, 0, 90, 10], "conf": .8, "line": 0, "same_box": True}]
        self.assertEqual(gates.number_agreement(prim, bad, None, {})["state"], "fail")
        nob = [W("2025년 시행", 0, 0, 90, 10, line=0)]
        chk0 = [{"text": "2025년 0 시행", "bbox": [0, 0, 90, 10], "conf": .8, "line": 0, "same_box": True}]
        self.assertEqual(gates.number_agreement(nob, chk0, None, {})["state"], "fail")
        self.assertEqual(gates.number_agreement([W("○ 2025년 시행", 0, 0, 90, 10, line=0)], chk0, None, {})["state"],
                         "pass")
        # the first model left the bullet out: the check line starts with the zero the bullet became
        lead = [{"text": "02025년 시행", "bbox": [0, 0, 90, 10], "conf": .8, "line": 0, "same_box": True}]
        self.assertEqual(gates.number_agreement(nob, lead, None, {})["state"], "pass")
        self.assertEqual(gates.number_agreement(nob, lead, None, {"zero_bullet_ok": False})["state"], "fail")

    def test_roman_numeral_and_split_number(self):
        prim = [W("Ⅰ. 사업 개요", 0, 0, 90, 10, line=0)]
        chk = [{"text": "1.사업개요", "bbox": [0, 0, 90, 10], "conf": .8, "line": 0, "same_box": True}]
        self.assertEqual(gates.number_agreement(prim, chk, None, {})["state"], "n/a")   # nothing left to check
        chk2 = [{"text": "2.사업개요", "bbox": [0, 0, 90, 10], "conf": .8, "line": 0, "same_box": True}]
        self.assertEqual(gates.number_agreement(prim, chk2, None, {})["state"], "fail")
        t = [{"cells": [{"row": 2, "col": 2, "source": "ocr", "text": "24,230,000원", "check_text": "24230 000원"}]}]
        self.assertEqual(gates.cell_numbers(t, {}, True)["state"], "pass")
        t[0]["cells"][0]["check_text"] = "24230 600원"
        self.assertEqual(gates.cell_numbers(t, {}, True)["state"], "fail")

    def test_word_numbers_digits_only(self):
        from ocrkit import structure
        ws = [W("환산율 4.17%", 0, 0, 60, 10, line=0), W("6.26%", 62, 0, 90, 10, line=0)]
        chk = [{"text": "환산율 417% 6.26%", "bbox": [0, 0, 90, 10], "conf": .8, "line": 0, "same_box": True}]
        rows = structure.word_numbers(ws, chk, {})
        self.assertEqual([(r["value"], r["agree"], r.get("digits_only", False)) for r in rows],
                         [("4.17", True, True), ("6.26", True, False)])
        rows = structure.word_numbers(ws, chk, {"separator_from_primary": False})
        self.assertEqual([r["agree"] for r in rows], [False, True])

    def test_low_confidence_confirmed_number(self):
        G = {"word_low_conf": 0.80, "max_low_share": 0.5, "number_min_conf": 0.90}
        ws = [W("읍·면·동은 신청일로부터 14일 이내에", 0, 0, 90, 10, conf=0.84, line=0)]
        self.assertEqual(gates.confidence_gate(ws, G)["state"], "fail")
        self.assertEqual(gates.confidence_gate(ws, G, [0])["state"], "pass")
        self.assertEqual(gates.confidence_gate(ws, dict(G, confirmed_low_conf_ok=False), [0])["state"], "fail")

    def test_cell_numbers_by_digits(self):
        t = [{"cells": [{"row": 1, "col": 1, "source": "ocr", "text": "4.17%", "check_text": "417%"}]}]
        r = gates.cell_numbers(t, {}, True)
        self.assertEqual(r["state"], "pass")
        self.assertTrue(t[0]["cells"][0]["numbers_digits_only"])
        t[0]["cells"][0]["check_text"] = "41.7%"
        self.assertEqual(gates.cell_numbers(t, {"separator_from_primary": False}, True)["state"], "fail")

    def test_check_only_numbers_ignored_on_partial_lines(self):
        # half the line is covered by the text layer: only the OCR part is compared, so a number the check model
        # read elsewhere on that line is not counted against it
        allw = [W("가구", 0, 0, 20, 10, line=0), W("4인", 22, 0, 40, 10, line=0)]
        chk = [{"text": "가구 4인 5", "bbox": [0, 0, 60, 10], "conf": .8, "line": 0, "same_box": True}]
        r = gates.number_agreement(allw[1:], chk, allw)
        self.assertEqual(r["state"], "pass")

    def test_number_format(self):
        bad = gates.number_format([W("1,23,456원", 0, 0, 9, 9), W("12,3456", 0, 0, 9, 9)])
        self.assertEqual(bad["state"], "fail")
        self.assertEqual([b["text"] for b in bad["bad"]], ["1,23,456", "12,3456"])
        for good in ("1,234,567원", "1,2,3호", "3.5%", "2026년", "1,000.50"):
            self.assertEqual(gates.number_format([W(good, 0, 0, 9, 9)])["state"], "pass", good)

    def test_check_pair_and_workers(self):
        s = json.loads(json.dumps(config.DEFAULT))
        self.assertTrue(pipeline.check_pair(s, ["ppocr", "ppocr_num", "winocr"]))
        self.assertFalse(pipeline.check_pair(s, ["ppocr_num", "ppocr"]))
        s2 = json.loads(json.dumps(s))
        s2["engines"]["ppocr"]["check_rec"] = "other.onnx"
        self.assertFalse(pipeline.check_pair(s2, ["ppocr", "ppocr_num"]))
        s2 = json.loads(json.dumps(s))
        s2["fast_check"] = False
        self.assertFalse(pipeline.check_pair(s2, ["ppocr", "ppocr_num"]))
        s["parallel"] = {"workers": 3}
        n, t = pipeline.workers_for(s, 2)
        self.assertEqual(n, 2)
        self.assertGreaterEqual(t, 1)
        self.assertEqual(pipeline.workers_for(s, 1)[0], 1)

    def test_worker_argv(self):
        s = json.loads(json.dumps(config.DEFAULT))
        cfg = dict(s["engines"]["ppocr"], models_dir="/m", det_side=1600)
        argv = engines.Ppocr(cfg, s, check=True, threads=2)._argv()
        self.assertIn("--rec2=" + str(Path("/m") / cfg["check_rec"]), argv)
        self.assertIn("--detSide=1600", argv)
        self.assertIn("--threads=2", argv)
        plain = engines.Ppocr(cfg, s)._argv()
        self.assertFalse(any(a.startswith("--rec2=") for a in plain))
