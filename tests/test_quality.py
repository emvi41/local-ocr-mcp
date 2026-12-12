"""Tests for the accuracy bench (truth scoring, scan-like variants), page clean-up (deskew, low resolution)
and table structure. No OCR engine needed. numpy, OpenCV and pypdfium2 are in the portable package; tests that
need them are skipped where they are missing.

Run: python -X utf8 -m unittest discover -s tests -v
"""
from __future__ import annotations

import importlib.util
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ocrkit import gates, pdfscan, pipeline, prep, store, structure, tables, truth  # noqa: E402

HAVE_CV = all(importlib.util.find_spec(m) for m in ("cv2", "numpy"))
HAVE_PDFIUM = importlib.util.find_spec("pypdfium2") is not None
SYNTH = ROOT / "bench" / "synth"


class TruthScoring(unittest.TestCase):
    def test_edit_distance(self):
        self.assertEqual(truth.edit_distance("기준중위소득", "기준중위소득"), 0)
        self.assertEqual(truth.edit_distance("1,234,567", "1,234,561"), 1)
        self.assertEqual(truth.edit_distance("", "abc"), 3)

    def test_score_counts_wrong_numbers_on_pass_pages(self):
        tp = {"page": 1, "lines": [{"text": "생계급여 1,234,567원", "bbox": [10, 10, 200, 20]},
                                   {"text": "주거급여 30%", "bbox": [10, 30, 200, 40]}], "tables": []}
        out = {"pages": [{"page": 1, "quality": {"gate": "pass"}, "source": "ocr",
                          "spans": [{"text": "생계급여 1,234,561원", "bbox": [10, 10, 200, 20]},
                                    {"text": "주거급여 30%", "bbox": [10, 30, 200, 40]}]}]}
        sc = truth.score(out, {"pages": [tp]})["total"]
        self.assertEqual(sc["numbers"], 2)
        self.assertEqual(sc["numbers_missed"], 1)
        self.assertEqual(sc["wrong_numbers_on_pass_pages"], 1)
        self.assertGreater(sc["cer"], 0)

    def test_table_scoring(self):
        cells = [{"row": 0, "col": 0, "rowspan": 1, "colspan": 2, "text": "구분", "bbox": [0, 0, 100, 10]},
                 {"row": 1, "col": 0, "rowspan": 1, "colspan": 1, "text": "1인", "bbox": [0, 10, 50, 20]},
                 {"row": 1, "col": 1, "rowspan": 1, "colspan": 1, "text": "765,444", "bbox": [50, 10, 100, 20]}]
        t = [{"bbox": [0, 0, 100, 20], "cells": cells}]
        same = truth.score_tables(t, [{"bbox": [0, 0, 100, 20], "cells": [dict(c) for c in cells]}])
        self.assertEqual(same["cells_structure_ok"], 3)
        self.assertEqual(same["cells_text_ok"], 3)
        bad = [dict(c) for c in cells]
        bad[0]["colspan"] = 1
        bad[2]["text"] = "765,441"
        res = truth.score_tables(t, [{"bbox": [0, 0, 100, 20], "cells": bad}])
        self.assertEqual(res["cells_structure_ok"], 2)
        self.assertEqual(res["cells_text_ok"], 1)

    @unittest.skipUnless((SYNTH / "synth.pdf").exists(), "합성 문서 없음")
    def test_synth_text_layer_scores_perfect(self):
        """The synthetic guideline's own text layer read through the pipeline matches its truth exactly: the
        scorer and the text-layer path agree, so any error on the picture variants is OCR's."""
        with tempfile.TemporaryDirectory() as w:
            res = truth.bench(w, str(SYNTH / "synth.pdf"), str(SYNTH / "truth.json"), "pdf", None, "1-3")
        tot = res["runs"]["pdf"]["total"]
        self.assertEqual(tot["cer"], 0.0)
        self.assertEqual(tot["numbers_missed"], 0)
        self.assertEqual(tot["numbers_extra"], 0)
        self.assertEqual(tot["pass_pages"], tot["pages"])

    @unittest.skipUnless(HAVE_PDFIUM and HAVE_CV and (SYNTH / "synth.pdf").exists(), "pypdfium2/OpenCV 없음")
    def test_variant_has_no_text_layer(self):
        with tempfile.TemporaryDirectory() as w:
            out = Path(w) / "skew3.pdf"
            truth.variant(str(SYNTH / "synth.pdf"), str(out), "skew3", {1})
            sc = pdfscan.scan(str(out))
            self.assertEqual(len(sc["pages"]), 1)
            p = sc["pages"][0]
            self.assertEqual(len(p["lines"]), 0)
            src = pdfscan.scan(str(SYNTH / "synth.pdf"))["pages"][0]
            self.assertAlmostEqual(p["width"], src["width"], delta=1.0)
            self.assertAlmostEqual(prep.source_dpi(p), 300, delta=3)


@unittest.skipUnless(HAVE_CV, "OpenCV 없음")
class Deskew(unittest.TestCase):
    def _page(self, angle):
        import cv2
        import numpy as np
        im = np.full((1400, 1000), 255, np.uint8)
        rng = np.random.default_rng(7)
        for y in range(120, 1300, 42):
            x = 80
            while x < 900:
                w = int(rng.integers(8, 30))
                cv2.rectangle(im, (x, y), (x + w, y + 18), 0, -1)
                x += w + int(rng.integers(5, 14))
        if angle:
            m = cv2.getRotationMatrix2D((500, 700), angle, 1.0)
            im = cv2.warpAffine(im, m, (1000, 1400), flags=cv2.INTER_CUBIC, borderValue=255)
        return im

    def test_estimates_the_turn(self):
        for a in (2.0, -3.5, 0.7):
            sk = prep.estimate_skew(self._page(a))
            self.assertAlmostEqual(sk["angle"], -a, delta=0.15, msg=f"{a}: {sk}")
            self.assertGreater(sk["gain"], 1.15)

    def test_straight_page_left_alone(self):
        sk = prep.estimate_skew(self._page(0.0))
        self.assertLess(abs(sk["angle"]), 0.15)

    def test_words_map_back_to_page(self):
        """A word found in the straightened (and enlarged) picture lands where it is on the original."""
        import cv2
        import numpy as np
        a, s = 3.0, 2.0
        h, w = 1400, 1000
        # a point on the original picture, where it ends up after enlarging by s and turning by a
        px, py = 300.0, 400.0
        m = cv2.getRotationMatrix2D((w * s / 2, h * s / 2), a, 1.0)
        tx = m[0][0] * px * s + m[0][1] * py * s + m[0][2]
        ty = m[1][0] * px * s + m[1][1] * py * s + m[1][2]
        inv = np.asarray(cv2.invertAffineTransform(m)).tolist()
        got = prep.map_words([{"text": "x", "bbox": [tx - 1, ty - 1, tx + 1, ty + 1]}],
                             {"scale": s, "inverse": inv})[0]["bbox"]
        self.assertAlmostEqual((got[0] + got[2]) / 2, px, delta=0.6)
        self.assertAlmostEqual((got[1] + got[3]) / 2, py, delta=0.6)

    def test_prepare_turns_and_enlarges(self):
        import cv2
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "region.png"
            small = cv2.resize(self._page(2.0), (500, 700), interpolation=cv2.INTER_AREA)
            cv2.imencode(".png", small)[1].tofile(str(p))
            res = prep.prepare(p, prep.DEFAULTS, source_dpi=100, render_dpi=100)
            self.assertIsNotNone(res["transform"])
            self.assertEqual(res["transform"]["scale"], 3.0)
            self.assertIsNotNone(res["transform"]["inverse"])
            self.assertEqual(len(res["notes"]), 2)
            big = prep._load_gray(res["path"])
            # enlarged 3x to 2100x1500, then turned onto a canvas that holds the whole turned picture
            a = math.radians(abs(res["skew"]["angle"]))
            want = (math.ceil(1500 * math.sin(a) + 2100 * math.cos(a)), math.ceil(1500 * math.cos(a) + 2100 * math.sin(a)))
            self.assertEqual(big.shape, want)

    def test_prepare_off(self):
        import cv2
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "region.png"
            cv2.imencode(".png", self._page(2.0))[1].tofile(str(p))
            res = prep.prepare(p, dict(prep.DEFAULTS, deskew=False), source_dpi=300, render_dpi=300)
            self.assertIsNone(res["transform"])
            self.assertEqual(res["path"], str(p))


def box(x0, y0, x1, y1):
    """Rectangle as four segments."""
    return [[x0, y0, x1, y0], [x0, y1, x1, y1], [x0, y0, x0, y1], [x1, y0, x1, y1]]


class TableGrid(unittest.TestCase):
    def test_simple_grid(self):
        segs = box(0, 0, 300, 60) + [[0, 20, 300, 20], [0, 40, 300, 40], [100, 0, 100, 60], [200, 0, 200, 60]]
        ts = tables.find_tables(segs)
        self.assertEqual(len(ts), 1)
        t = ts[0]
        self.assertEqual((t["rows"], t["cols"]), (3, 3))
        self.assertEqual(len(t["cells"]), 9)
        self.assertTrue(all(c["rowspan"] == 1 and c["colspan"] == 1 for c in t["cells"]))

    def test_merged_cells(self):
        # header: "구분" spans 2 rows, "금액" spans 2 columns over "월"/"연"; total row spans 2 columns
        segs = box(0, 0, 300, 80)
        segs += [[100, 20, 300, 20]]                 # line under "금액" only (구분 continues down)
        segs += [[0, 40, 300, 40], [0, 60, 300, 60]]
        segs += [[100, 0, 100, 60]]                  # 구분 | rest, stops above the total row
        segs += [[200, 20, 200, 80]]                 # 월 | 연, from row 1 down
        ts = tables.find_tables(segs)
        self.assertEqual(len(ts), 1)
        cells = {(c["row"], c["col"]): c for c in ts[0]["cells"]}
        self.assertEqual((cells[(0, 0)]["rowspan"], cells[(0, 0)]["colspan"]), (2, 1))
        self.assertEqual((cells[(0, 1)]["rowspan"], cells[(0, 1)]["colspan"]), (1, 2))
        self.assertEqual((cells[(3, 0)]["rowspan"], cells[(3, 0)]["colspan"]), (1, 2))
        self.assertEqual(cells[(3, 2)]["colspan"], 1)
        self.assertEqual(len(ts[0]["cells"]), 9)

    def test_double_rule_is_one_line(self):
        segs = box(0, 0, 200, 40) + [[0, 20, 200, 20], [0, 21.5, 200, 21.5], [100, 0, 100, 40]]
        t = tables.find_tables(segs)[0]
        self.assertEqual((t["rows"], t["cols"]), (2, 2))

    def test_lone_box_is_not_a_table(self):
        self.assertEqual(tables.find_tables(box(10, 10, 200, 100)), [])

    def test_fill_and_header(self):
        segs = box(0, 0, 200, 60) + [[0, 20, 200, 20], [0, 40, 200, 40], [100, 0, 100, 60]]
        t = tables.find_tables(segs)[0]
        glyphs = []
        for text, x, y in (("가구원수", 10, 5), ("금액", 110, 5), ("1인", 10, 25), ("765,444", 110, 25),
                           ("2인", 10, 45), ("1,258,451", 110, 45)):
            for i, ch in enumerate(text):
                glyphs.append({"text": ch, "bbox": [x + i * 6, y, x + i * 6 + 5.5, y + 9], "glyph": True})
        tables.fill(t, glyphs, "text_layer")
        cells = {(c["row"], c["col"]): c["text"] for c in t["cells"]}
        self.assertEqual(cells[(1, 1)], "765,444")
        self.assertEqual(cells[(2, 0)], "2인")
        self.assertEqual(t["header_rows"], 1)
        self.assertTrue(all(c["header"] == (c["row"] == 0) for c in t["cells"]))


class TablesInPdf(unittest.TestCase):
    @unittest.skipUnless((SYNTH / "synth.pdf").exists(), "합성 문서 없음")
    def test_synth_vector_tables_exact(self):
        """Every drawn table of the synthetic guideline: same rows, columns, spans, header rows and text."""
        sc = pdfscan.scan(str(SYNTH / "synth.pdf"))
        tr = truth.load_truth(SYNTH / "truth.json")
        cells = ok = 0
        for p, tp in zip(sc["pages"], tr["pages"]):
            r = truth.score_tables(tp["tables"], p["tables"])
            cells += r["cells"]
            ok += r["cells_text_ok"]
            self.assertEqual(r["cells_structure_ok"], r["cells"], f"p{p['page']}")
            self.assertEqual([t["header_rows"] for t in p["tables"]], [t["header_rows"] for t in tp["tables"]])
        self.assertEqual(ok, cells)
        self.assertGreater(cells, 300)

    def test_cell_reread_must_not_lose_numbers(self):
        # holdout p486: the page reading had '1)' '2)' in a form cell; both readings of the cell lost them
        cells = [{"row": 0, "col": 0, "source": "ocr", "text": "가 나", "check_text": "가 나", "reread": True},
                 {"row": 0, "col": 1, "source": "ocr", "text": "3", "check_text": "3", "reread": True}]
        pipeline.mark_lost(cells, ["1) 가 2) 나", "3"])
        self.assertEqual(cells[0]["numbers_lost"], ["1", "2"])
        self.assertNotIn("numbers_lost", cells[1])
        self.assertEqual(gates.cell_numbers([{"cells": cells}], {}, True)["state"], "fail")
        # a figure moved to the next cell by the cell reading is not lost
        moved = [{"row": 0, "col": 0, "source": "ocr", "text": "", "reread": True},
                 {"row": 0, "col": 1, "source": "ocr", "text": "12", "check_text": "12", "reread": True}]
        pipeline.mark_lost(moved, ["12", ""])
        self.assertFalse(any("numbers_lost" in c for c in moved))

    def test_cell_number_gate(self):
        from ocrkit import gates
        t = {"cells": [{"row": 1, "col": 1, "source": "ocr", "text": "1,234,567", "check_text": "1,234,567"},
                       {"row": 2, "col": 1, "source": "ocr", "text": "765,444", "check_text": "765,414"},
                       {"row": 3, "col": 1, "source": "text_layer", "text": "999"}]}
        r = gates.cell_numbers([t], {"number_min_conf": 0.9}, True)
        self.assertEqual(r["state"], "fail")
        self.assertEqual(r["agree"], 1)
        self.assertEqual(len(r["disagree"]), 1)
        t["cells"][1]["check_text"] = "765,444"
        self.assertEqual(gates.cell_numbers([t], {}, True)["state"], "pass")
        one = {"cells": [{"row": 0, "col": 0, "source": "ocr", "text": "30%", "conf": 0.99}]}
        self.assertEqual(gates.cell_numbers([one], {"require_two_engines": True}, False)["state"], "unverified")
        one["cells"][0]["conf"] = 0.5
        self.assertEqual(gates.cell_numbers([one], {}, False)["state"], "fail")


@unittest.skipUnless(HAVE_CV, "OpenCV 없음")
class RasterTable(unittest.TestCase):
    def test_cell_sheet_round_trip(self):
        import numpy as np
        gray = np.full((400, 600), 255, np.uint8)
        gray[50:60, 100:180] = 0       # ink in the first cell
        cells = [[90, 40, 300, 80], [300, 40, 560, 80], [90, 80, 300, 200]]
        with tempfile.TemporaryDirectory() as d:
            bands = tables.cell_sheet(gray, cells, 300 / 72, Path(d) / "s.png")
            self.assertEqual(len(bands), 3)
            self.assertTrue(all(b["y1"] < nb["y0"] for b, nb in zip(bands, bands[1:])))
            words = [{"text": "가구", "bbox": [30, bands[0]["y0"] + 2, 60, bands[0]["y0"] + 8], "conf": 0.9},
                     {"text": "1,234", "bbox": [30, bands[2]["y0"] + 5, 80, bands[2]["y0"] + 15], "conf": 0.7}]
            got = tables.read_sheet(bands, words)
        self.assertEqual(got, [("가구", 0.9), ("", None), ("1,234", 0.7)])
        self.assertTrue(tables.ink(gray, cells[0]))
        self.assertFalse(tables.ink(gray, cells[1]))

    def test_lines_from_picture(self):
        import cv2
        import numpy as np
        scale = 300 / 72
        im = np.full((int(120 * scale), int(320 * scale)), 255, np.uint8)

        def line(x0, y0, x1, y1):
            cv2.line(im, (int(x0 * scale), int(y0 * scale)), (int(x1 * scale), int(y1 * scale)), 0, 2)
        for s in box(10, 10, 310, 90) + [[10, 30, 310, 30], [10, 60, 310, 60], [110, 10, 110, 90],
                                           [210, 30, 210, 90]]:
            line(*s)
        cv2.putText(im, "1,234", (int(120 * scale), int(50 * scale)), cv2.FONT_HERSHEY_SIMPLEX, 2, 0, 3)
        segs = [[v / scale for v in s] for s in tables.raster_segments(im, scale)]
        ts = tables.find_tables(segs, tol=2.5)
        self.assertEqual(len(ts), 1)
        t = ts[0]
        self.assertEqual((t["rows"], t["cols"]), (3, 3))
        cells = {(c["row"], c["col"]): c for c in t["cells"]}
        self.assertEqual(cells[(0, 1)]["colspan"], 2)
        self.assertEqual(len(t["cells"]), 8)


class TiltedTableOutline(unittest.TestCase):
    """A table found in a straightened picture keeps its four true corners: the upright hull of a 5-degree
    tilted table reaches over the line just above it, and that line must not be taken as table text."""

    def test_line_above_tilted_table_stays_text(self):
        import cv2
        import numpy as np
        k = 300 / 72
        w_pt, h_pt = 520, 400
        im = np.full((int(h_pt * k), int(w_pt * k)), 255, np.uint8)
        for x0, y0, x1, y1 in box(60, 150, 480, 330) + [[60, 210, 480, 210], [60, 270, 480, 270],
                                                        [200, 150, 200, 330], [340, 150, 340, 330]]:
            cv2.line(im, (int(x0 * k), int(y0 * k)), (int(x1 * k), int(y1 * k)), 0, 3)
        a = math.radians(5.0)
        cx, cy = im.shape[1] / 2, im.shape[0] / 2
        inv = [[math.cos(a), -math.sin(a), cx - math.cos(a) * cx + math.sin(a) * cy],
               [math.sin(a), math.cos(a), cy - math.sin(a) * cx - math.cos(a) * cy]]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "p.png"
            cv2.imwrite(str(path), im)
            pr = {"path": str(path), "transform": {"scale": 1.0, "inverse": inv}}
            reg = {"bbox": [0, 0, w_pt, h_pt], "pixels": [im.shape[1], im.shape[0]], "dpi": 300}
            settings = {"gates": {}, "tables": {"reread": "none"}}
            got = pipeline.raster_tables(pr, reg, {"words": []}, settings)
        self.assertEqual(len(got), 1)
        t = got[0]
        self.assertEqual(len(t["outline"]), 4)
        # a text line 12 pt (centre) above the table's top edge, in the straightened picture, taken back to the page
        line = prep.map_words([{"text": "", "bbox": [100 * k, 133 * k, 440 * k, 143 * k]}], pr["transform"])[0]
        b = [v / k for v in line["bbox"]]
        hull = t["bbox"]
        mid = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        self.assertTrue(hull[1] <= mid[1] <= hull[3], "the upright hull reaches over the line (the old test)")
        self.assertFalse(pipeline.in_tables(b, [t]))
        inside = prep.map_words([{"text": "", "bbox": [210 * k, 230 * k, 330 * k, 250 * k]}], pr["transform"])[0]
        self.assertTrue(pipeline.in_tables([v / k for v in inside["bbox"]], [t]))
        self.assertTrue(pipeline.in_tables(b, [{"bbox": hull}]))  # without the outline, the box decides


class GateSummary(unittest.TestCase):
    def test_reasons_grouped_with_numbers_as_n(self):
        spec = importlib.util.spec_from_file_location("gate_summary", Path(__file__).resolve().parents[1] / "tools" / "gate_summary.py")
        gs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gs)
        doc = {"pages": [
            {"page": 1, "source": "ocr", "gate": {"result": "hold", "states": {"numbers": "fail", "confidence": "fail"},
                                                  "reasons": ["두 엔진 숫자 불일치 3건: 1↔2", "신뢰도 낮은 숫자: 4.17(0.8)"]}},
            {"page": 2, "source": "ocr", "gate": {"result": "hold", "states": {"numbers": "fail"},
                                                  "reasons": ["두 엔진 숫자 불일치 1건: 4↔후"]}},
            {"page": 3, "source": "text_layer", "gate": {"result": "pass", "states": {}, "reasons": []}}]}
        got = gs.summary(doc)
        self.assertIn("result=hold source=ocr pages=2", got)
        self.assertIn('reason="두 엔진 숫자 불일치 N건" pages=2 examples=p1,p2', got)
        self.assertIn("check=numbers state=fail pages=2", got)


class FalseHoldGuards(unittest.TestCase):
    def test_one_row_grid_in_picture_is_not_a_table(self):
        import cv2
        import numpy as np
        k = 300 / 72
        im = np.full((int(200 * k), int(400 * k)), 255, np.uint8)

        def line(x0, y0, x1, y1):
            cv2.line(im, (int(x0 * k), int(y0 * k)), (int(x1 * k), int(y1 * k)), 0, 3)
        for sg in box(50, 40, 350, 60) + [[150, 40, 150, 60], [250, 40, 250, 60]]:   # 1 row, 3 cells
            line(*sg)
        for sg in box(50, 100, 350, 160) + [[50, 130, 350, 130], [200, 100, 200, 160]]:  # 2 rows, 2 cols
            line(*sg)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "p.png"
            cv2.imwrite(str(path), im)
            pr = {"path": str(path), "transform": {"scale": 1.0, "inverse": None}}
            reg = {"bbox": [0, 0, 400, 200], "pixels": [im.shape[1], im.shape[0]], "dpi": 300}
            got = pipeline.raster_tables(pr, reg, {"words": []}, {"gates": {}, "tables": {"reread": "none"}})
            self.assertEqual([(t["rows"], t["cols"]) for t in got], [(2, 2)])
            got1 = pipeline.raster_tables(pr, reg, {"words": []},
                                          {"gates": {}, "tables": {"reread": "none", "raster_min_rows": 1}})
            self.assertEqual(len(got1), 2)

    def test_stray_letter_in_margin_tab_column(self):
        frame = (70.0, 500.0)
        tabs = [[516, 130, 527, 155], [524, 134, 536, 150]]
        self.assertTrue(pipeline._in_tab_column({"bbox": [518, 382, 527, 391]}, frame, tabs))
        self.assertFalse(pipeline._in_tab_column({"bbox": [300, 382, 330, 391]}, frame, tabs))   # body text
        self.assertFalse(pipeline._in_tab_column({"bbox": [505, 382, 512, 391]}, frame, tabs))   # other column
        self.assertFalse(pipeline._in_tab_column({"bbox": [518, 382, 527, 391]}, frame, []))     # no tabs
        # a piece of the current part's wider tab starts just before the column (guideline p39: "4")
        tabs2 = [[525, 134, 535, 150], [526, 254, 535, 271], [526, 495, 535, 509]]
        self.assertTrue(pipeline._in_tab_column({"bbox": [518, 384, 525, 391]}, frame, tabs2))
        self.assertFalse(pipeline._in_tab_column({"bbox": [505, 384, 512, 391]}, frame, tabs2))

    def test_tab_column_keeps_body_frame_clear(self):
        # guideline p397 as a picture: one horizontal readings reach into the tab column (x 526.5), so the
        # frame from line ends alone reaches over three of the five tabs; the tab column pulls it back
        def L(x0, y0, x1, y1):
            return {"bbox": [x0, y0, x1, y1]}
        body = [L(90, 100 + 20 * i, 480, 112 + 20 * i) for i in range(20)] + [L(300, 560, 526.5, 570), L(300, 580, 527, 590)]
        tabs = [L(526, 134, 535, 150), L(526, 254, 535, 270), L(527, 374, 536, 390), L(524, 612, 536, 632)]
        frame = pipeline.body_frame([], body + tabs)
        self.assertGreater(frame[1], 526)
        fixed = pipeline.tab_column(body + tabs, frame, 1.5)
        self.assertLess(fixed[1], 524)
        self.assertTrue(all(pipeline._is_margin(t, fixed, 1.5) for t in tabs))
        self.assertEqual(pipeline.tab_column(body, frame, 1.5), frame)          # no tabs: frame unchanged

    def test_grouped_number_cut_after_comma_is_joined(self):
        from ocrkit import gates
        self.assertEqual(gates.mend_digit_groups("3,008, 132"), "3,008,132")
        self.assertEqual(gates.mend_digit_groups("100, 200"), "100, 200")
        self.assertEqual(gates.mend_digit_groups("3,008, 132, 5"), "3,008, 132, 5")
        ws = [{"text": "3,008,", "bbox": [0, 0, 20, 10], "conf": .9, "line": 1},
              {"text": "132", "bbox": [21, 0, 30, 10], "conf": .8, "line": 1},
              {"text": "100,", "bbox": [40, 0, 50, 10], "conf": .9, "line": 1},
              {"text": "200", "bbox": [51, 0, 60, 10], "conf": .9, "line": 1}]
        got = pipeline._mend_words(ws)
        self.assertEqual([w["text"] for w in got], ["3,008,132", "100,", "200"])
        self.assertEqual(got[0]["conf"], .8)

    def test_truth_reads_circled_marks_as_numbers(self):
        from ocrkit import gates
        self.assertEqual(gates.numbers(gates.marks_as_digits("② 과거 ❶ 주 ⑳")), ["2", "1", "20"])
        # guideline p197: the layer holds ①②③, OCR reads 1 2 3 over them; the same figures, no disagreement
        layer = [{"text": "① 수급(권)자와 부양의무자가", "bbox": [100, 100, 400, 112]},
                 {"text": "② 수급(권)자가 부양의무자의", "bbox": [100, 120, 400, 132]}]
        words = [{"text": "1", "bbox": [100, 100, 108, 112], "conf": .99},
                 {"text": "2", "bbox": [100, 120, 108, 132], "conf": .99}]
        self.assertEqual(gates.layer_agreement(words, layer)["state"], "pass")
        words[1]["text"] = "3"
        self.assertEqual(gates.layer_agreement(words, layer)["disagree"][0]["value"], "3")


class HeadingLevels(unittest.TestCase):
    """Heading levels without bookmarks come from the numbering styles a document uses; an OCR misreading of
    the outermost numeral ('Ⅰ' read as '|') must not push every other level up by one."""

    @staticmethod
    def _page(n, lines):
        return {"page": n, "lines": [{"text": t, "bbox": [0, 10 * i, 100, 10 * i + h], "source": src, "size": h,
                                      "conf": None if src == "text_layer" else 0.9}
                                     for i, (t, src, h) in enumerate(lines)]}

    def test_misread_roman_numeral_on_ocr_line(self):
        pages = [self._page(1, [("| . 사업 개요", "ocr", 15), ("1. 급여 지급 절차", "ocr", 12),
                                ("가. 기본 원칙", "ocr", 11), ("본문은 이렇게 길게 이어지는 문장으로 끝난다.", "ocr", 10)])]
        hs = structure.headings(pages, [])[1]
        by = {h["text"]: h for h in hs}
        self.assertEqual(by["Ⅰ. 사업 개요"]["level"], 1)
        self.assertEqual(by["Ⅰ. 사업 개요"]["raw"], "| . 사업 개요")
        self.assertIn("numbering:roman(misread_numeral)", by["Ⅰ. 사업 개요"]["basis"])
        self.assertEqual(by["1. 급여 지급 절차"]["level"], 2)
        self.assertEqual(by["가. 기본 원칙"]["level"], 3)

    def test_text_layer_bar_is_not_a_numeral(self):
        # the same characters in a text layer are what the PDF says, not a misreading
        pages = [self._page(1, [("| . 사업 개요", "text_layer", 12), ("1. 급여 지급 절차", "text_layer", 12)])]
        hs = structure.headings(pages, [])[1]
        self.assertNotIn("Ⅰ. 사업 개요", [h["text"] for h in hs])
        self.assertEqual(structure.roman_lookalike("lI. 선정기준"), "Ⅱ. 선정기준")
        self.assertIsNone(structure.roman_lookalike("IV. 급여"))   # already a Roman numeral the regex knows
        self.assertIsNone(structure.roman_lookalike("l. word"))      # no Hangul after it


class UprightOrder(unittest.TestCase):
    def test_cells_of_a_turned_row_share_a_row_when_turned_back(self):
        # two cells on one row of the upright page, 400pt apart, printed on a scan turned by -3 degrees
        cx, cy, a = 300.0, 400.0, 3.0
        t = math.radians(-a)

        def turned(x, y):   # upright -> printed: the inverse of what deskew applies
            return (math.cos(t) * (x - cx) + math.sin(t) * (y - cy) + cx,
                    -math.sin(t) * (x - cx) + math.cos(t) * (y - cy) + cy)
        boxes = []
        for x in (100.0, 500.0):
            px, py = turned(x, 200.0)
            boxes.append([px - 20, py - 6, px + 20, py + 6])
        self.assertGreater(abs(boxes[0][1] - boxes[1][1]), 15)          # far apart as printed
        ys = [pipeline.upright(b, [a, cx, cy])[1] for b in boxes]
        self.assertAlmostEqual(ys[0], 200.0, delta=0.5)
        self.assertAlmostEqual(ys[1], 200.0, delta=0.5)
        page = {"deskew": {"angle": a, "center": [cx, cy]},
                "spans": [{"text": "오른쪽", "bbox": boxes[1]}, {"text": "왼쪽", "bbox": boxes[0]}]}
        self.assertEqual(truth._ordered(truth._out_lines(page)), "왼쪽오른쪽")


@unittest.skipUnless(HAVE_CV, "OpenCV 없음")
class RotateKeepsCorners(unittest.TestCase):
    def test_corner_ink_survives_and_maps_back(self):
        import numpy as np
        g = np.full((300, 400), 255, np.uint8)
        g[4:24, 4:24] = 0                                   # ink in the top-left corner
        out, inv = prep.rotate(g, 5.0)
        self.assertGreater(out.shape[1], 400)
        self.assertGreater(out.shape[0], 300)
        self.assertGreater(int((out < 128).sum()), int(0.9 * 400))   # the 20x20 square is all still there
        ys, xs = np.where(out < 128)
        box = prep.map_box([float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max())], inv)
        self.assertLess(abs(box[0] - 4), 3)
        self.assertLess(abs(box[1] - 4), 3)


@unittest.skipUnless(HAVE_CV, "OpenCV 없음")
class EnlargeInterpolation(unittest.TestCase):
    def test_choices(self):
        import numpy as np
        g = np.full((20, 30), 255, np.uint8)
        g[5:15, 10:12] = 0
        for name in ("lanczos", "cubic", "linear"):
            self.assertEqual(prep.enlarge(g, 2.5, 0.0, name).shape, (50, 75))
        with self.assertRaises(ValueError):
            prep.enlarge(g, 2.0, 0.0, "nearest-ish")


@unittest.skipUnless(HAVE_CV, "OpenCV 없음")
class UnreadInk(unittest.TestCase):
    """coverage.uncovered on the synthetic guideline: the text layer's own line boxes cover every mark (nothing
    reported); with one line's box taken away, that line is reported."""

    def _page(self, n):
        import numpy as np
        import pypdfium2 as pdfium
        synth = Path(__file__).resolve().parents[1] / "bench" / "synth" / "synth.pdf"
        if not synth.exists():
            self.skipTest("합성 문서 없음")
        page = pdfium.PdfDocument(str(synth))[n]
        s = 300 / 72
        gray = np.array(page.render(scale=s).to_pil().convert("L"))
        tp, hgt = page.get_textpage(), page.get_height()
        boxes = []
        for i in range(tp.count_rects()):
            l, b, r, t = tp.get_rect(i)
            boxes.append([l * s, (hgt - t) * s, r * s, (hgt - b) * s])
        return gray, boxes

    def test_all_read_and_one_line_missed(self):
        from ocrkit import coverage
        for n in range(3):
            gray, boxes = self._page(n)
            self.assertEqual(coverage.uncovered(gray, boxes), [], f"page {n + 1}")
        gray, boxes = self._page(0)
        wide = max(boxes, key=lambda b: b[2] - b[0])
        left = [b for b in boxes if b is not wide]
        found = coverage.uncovered(gray, left)
        self.assertTrue(found)
        cy = (wide[1] + wide[3]) / 2
        self.assertTrue(any(f["bbox"][1] <= cy <= f["bbox"][3] for f in found))
        g = coverage.gate(found, {})
        self.assertEqual(g["state"], "fail")
        self.assertEqual(coverage.gate(found, {"check_coverage": False})["state"], "n/a")

    def test_solid_band_and_single_shape_are_not_text(self):
        # guideline p142/p196: a solid coloured band; p322/p413: one drawn icon; neither is unread text
        import numpy as np
        from ocrkit import coverage
        gray, boxes = self._page(0)
        h = int(np.median([b[3] - b[1] for b in boxes]))
        y = int(max(b[3] for b in boxes)) + 3 * h
        g = gray.copy()
        g[y:y + h, 100:100 + 12 * h] = 169                      # a pink band: full, no letters
        cx = 100 + 20 * h
        yy, xx = np.ogrid[:g.shape[0], :g.shape[1]]
        ring = (np.hypot(yy - (y + h), xx - cx) < 1.5 * h) & (np.hypot(yy - (y + h), xx - cx) > 1.1 * h)
        g[ring] = 0                                             # an icon: one shape
        self.assertEqual(coverage.uncovered(g, boxes), [])

    def test_roman_one_read_as_digit_one(self):
        """'Ⅰ. 사업 개요' read '1. 사업 개요' (both readings agree on a 1 the page does not print): the first mark
        is looked at, and a plain bar or a bar with equal centred serifs is the numeral; a 1 with a flag at its
        top left (with or without a base) stays a 1, and so does a mark too small to judge."""
        import numpy as np
        from ocrkit import glyphs

        def page(draw, h=40):
            g = np.full((80, 300), 255, np.uint8)
            draw(g, h)
            g[20 + h - 5:20 + h, 40:45] = 0                       # the full stop
            for k in range(4):                                     # the words after it
                g[20:20 + h, 70 + k * 50:70 + k * 50 + 30] = 0
            return g

        def bar(g, h):
            g[20:20 + h, 10:16] = 0

        def serif_bar(g, h):
            g[20:20 + h, 14:19] = 0
            g[20:24, 8:25] = 0
            g[16 + h:20 + h, 8:25] = 0

        def one(g, h):
            g[20:20 + h, 14:20] = 0
            for r in range(10):                                    # the flag, down to the left
                g[20 + r:22 + r, 14 - r:14] = 0

        def one_base(g, h):
            one(g, h)
            g[16 + h:20 + h, 6:28] = 0

        for draw, want in ((bar, "Ⅰ. 사업 개요"), (serif_bar, "Ⅰ. 사업 개요"), (one, "1. 사업 개요"),
                           (one_base, "1. 사업 개요")):
            w = [{"text": "1. 사업 개요", "bbox": [4, 16, 270, 64]}]
            glyphs.roman_one(w, page(draw))
            self.assertEqual(w[0]["text"], want, draw.__name__)
        small = [{"text": "1. 사업 개요", "bbox": [4, 16, 270, 36]}]
        glyphs.roman_one(small, page(bar, h=12))
        self.assertEqual(small[0]["text"], "1. 사업 개요")
        other = [{"text": "1.5배 이하", "bbox": [4, 16, 270, 64]}, {"text": "10. 사업", "bbox": [4, 16, 270, 64]}]
        glyphs.roman_one(other, page(bar))
        self.assertEqual([x["text"] for x in other], ["1.5배 이하", "10. 사업"])

    def test_rule_after_a_word_is_not_a_one(self):
        """'차례 | CONTENTS' (guideline p3): the first reading keeps the rule as '|', the digit-only check reading
        of the same box reads '1'. A plain bar at the word's end is the rule '│' and pairs with that 1; a 1 with
        a flag read as '|' stays '|' and the check's 1 stays a difference."""
        import numpy as np
        from ocrkit import gates, glyphs

        def page(last):
            g = np.full((80, 300), 255, np.uint8)
            for k in range(2):                                     # the word before the rule
                g[20:60, 20 + k * 50:20 + k * 50 + 30] = 0
            last(g)
            return g

        def bar(g):
            g[22:58, 140:144] = 0

        def one(g):
            g[20:60, 140:146] = 0
            for r in range(10):
                g[20 + r:22 + r, 140 - r:140] = 0

        for draw, want in ((bar, "차례│"), (one, "차례|")):
            w = [{"text": "차례|", "bbox": [16, 16, 150, 64], "line": 0}]
            glyphs.bar_rule(w, page(draw))
            self.assertEqual(w[0]["text"], want, draw.__name__)
            chk = [{"text": "1", "bbox": [16, 16, 150, 64], "line": 0, "same_box": True}]
            r = gates.number_agreement([dict(w[0], conf=.99)], chk, None, {})
            self.assertEqual(r["state"], "n/a" if draw is bar else "fail", draw.__name__)
        mid = [{"text": "가|나", "bbox": [16, 16, 150, 64], "line": 0}]
        glyphs.bar_rule(mid, page(bar))
        self.assertEqual(mid[0]["text"], "가|나")                  # only a word's first or last sign

    def test_round_bullet_read_as_zero(self):
        """'○ 3개월 이상' read '03개월 이상' by both readings (guideline p81 on a 200-dpi scan): a round hollow
        first mark is the bullet; a narrow 0, a 0 touching the next digit ('02.') and a filled dot stay."""
        import cv2
        import numpy as np
        from ocrkit import glyphs

        def page(draw):
            g = np.full((80, 300), 255, np.uint8)
            draw(g)
            for k in range(4):
                g[20:60, 70 + k * 50:70 + k * 50 + 30] = 0
            return g

        def ring(g):
            cv2.circle(g, (25, 42), 14, 0, 2)

        def zero(g):
            cv2.ellipse(g, (22, 40), (9, 18), 0, 0, 360, 0, 3)

        def zero_two(g):
            cv2.ellipse(g, (18, 40), (9, 18), 0, 0, 360, 0, 3)
            g[22:58, 27:50] = 0

        def dot(g):
            cv2.circle(g, (25, 42), 13, 0, -1)

        for draw, want in ((ring, "○ 3개월 이상"), (zero, "03개월 이상"), (zero_two, "03개월 이상"),
                           (dot, "03개월 이상")):
            w = [{"text": "03개월 이상", "bbox": [4, 16, 270, 64]}]
            glyphs.ring_zero(w, page(draw))
            self.assertEqual(w[0]["text"], want, draw.__name__)
        # the bullet half as high as the letters, in a box drawn loose around the line (p81 at 200 dpi)
        small = lambda g: cv2.circle(g, (25, 44), 12, 0, 1)                     # noqa: E731
        for draw, want in ((small, "○ 3개월 이상"), (zero, "03개월 이상")):
            w = [{"text": "03개월 이상", "bbox": [4, 8, 270, 72]}]
            glyphs.ring_zero(w, page(draw))
            self.assertEqual(w[0]["text"], want)
        # the bullet before a word (holdout p325 '○ 급여종류별' read '0급여종류별' on a 200-dpi scan)
        for draw, want in ((ring, "○ 급여종류별"), (zero, "0급여종류별")):
            w = [{"text": "0급여종류별", "bbox": [4, 16, 270, 64]}]
            glyphs.ring_zero(w, page(draw))
            self.assertEqual(w[0]["text"], want)
        other = [{"text": "0.5배", "bbox": [4, 16, 270, 64]}]
        glyphs.ring_zero(other, page(ring))
        self.assertEqual(other[0]["text"], "0.5배")

    def test_badge_figure_read_again(self):
        """A white figure in a black disc or a coloured square at a line's start, left out of the reading
        (guideline p50 ❷❸, p81 the section number in its pink square): found, read again in a strip, and put
        back only where both readings agree on digits; a Roman numeral bar in a disc is not taken for a 1."""
        import cv2
        import numpy as np
        from ocrkit import glyphs
        g = np.full((200, 600), 255, np.uint8)
        cv2.circle(g, (40, 50), 20, 0, -1)                                    # ❷: black disc, white 2
        cv2.putText(g, "2", (31, 61), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 255, 3)
        g[60:68, 80:400] = 0                                                   # the line read after it
        g[110:150, 20:60] = 169                                                # pink square, white bar (Ⅰ)
        g[116:144, 37:43] = 255
        g[160:168, 80:400] = 0
        words = [{"text": "주 소득자가 사망", "bbox": [70, 30, 400, 70], "conf": .95, "line": 0},
                 {"text": "조사의 개요", "bbox": [70, 110, 400, 150], "conf": .95, "line": 1}]
        check = [{"text": "", "bbox": [70, 30, 400, 70], "line": 0, "same_box": True},
                 {"text": "", "bbox": [70, 110, 400, 150], "line": 1, "same_box": True}]
        found = glyphs.find_badges(g, words)
        self.assertEqual([(b["word"], b["inside"]) for b in found], [(0, False), (1, False)])
        strip, rows = glyphs.badge_strip(found)
        self.assertEqual(len(rows), 2)
        self.assertTrue((strip < 128).any())

        def at(row, text, conf=.99):
            y = (rows[row][0] + rows[row][1]) / 2
            return {"text": text, "bbox": [40, y - 10, 70, y + 10], "conf": conf}
        w2, c2 = [dict(w) for w in words], [dict(c) for c in check]
        n = glyphs.apply_badges(w2, c2, found, [at(0, "2"), at(1, "1")], [at(0, "2"), at(1, "1")], rows)
        self.assertEqual(n, 1)                                  # the bar read '1' is left out
        self.assertEqual([w["text"] for w in w2], ["2", "주 소득자가 사망", "조사의 개요"])
        self.assertEqual(w2[0]["line"], 0)
        self.assertEqual(c2[0]["text"].split()[0], "2")
        w3, c3 = [dict(w) for w in words], [dict(c) for c in check]
        self.assertEqual(glyphs.apply_badges(w3, c3, found, [at(0, "2")], [at(0, "3")], rows), 0)  # disagree
        self.assertEqual(glyphs.apply_badges(w3, c3, found, [at(0, "2", .5)], [at(0, "2")], rows), 0)
        # a figure seen and not read back stays a question (guideline p50: ❷ ❼ left out); the bar of Ⅰ does not
        self.assertEqual([bool(b.get("unread")) for b in found], [True, False])
        read = [dict(words[0], text="2 주 소득자가 사망", bbox=[18, 30, 400, 70]), words[1]]
        self.assertEqual([b["word"] for b in glyphs.find_badges(g, read)], [1])   # already read: left alone
        # the figure read as a word of its own, the next word's box drawn over the badge (guideline p397:
        # '4' and '보장방안' whose box starts at the badge): left alone, not put in front a second time
        apart = [{"text": "2", "bbox": [28, 36, 52, 64], "conf": .9, "line": 0},
                 dict(words[0], bbox=[18, 30, 400, 70]), words[1]]
        self.assertEqual([b["word"] for b in glyphs.find_badges(g, apart)], [2])

    def test_section_one_by_its_shape(self):
        """The section number 1 in a pink square (guideline p47 and 21 other pages): the strip readings part
        ('1' against nothing), and the shape decides: a stroke with a flag at its top left is 1. A plain or
        serifed bar (Ⅰ) and a 7 are not, and a stroke no reading took for 1 stays a question."""
        import cv2
        import numpy as np
        from ocrkit import glyphs

        def badge(draw):
            g = np.full((120, 400), 255, np.uint8)
            g[30:90, 20:80] = 169
            draw(g)
            g[50:70, 110:380] = 0
            return g
        one = badge(lambda g: (cv2.rectangle(g, (46, 40), (56, 80), 255, -1),
                               cv2.fillPoly(g, [np.array([[46, 40], [56, 40], [36, 52], [36, 46]])], 255)))
        bar = badge(lambda g: cv2.rectangle(g, (45, 40), (55, 80), 255, -1))
        seven = badge(lambda g: (cv2.rectangle(g, (34, 40), (62, 47), 255, -1),
                                 cv2.fillPoly(g, [np.array([[54, 40], [62, 40], [48, 80], [40, 80]])], 255)))
        words = [{"text": "급여신청 주체", "bbox": [105, 45, 385, 75], "conf": .95, "line": 0}]
        check = [{"text": "", "bbox": [105, 45, 385, 75], "line": 0, "same_box": True}]
        res = {}
        for name, g in (("one", one), ("bar", bar), ("seven", seven)):
            found = glyphs.find_badges(g, words)
            self.assertEqual(len(found), 1, name)
            res[name] = glyphs.digit_one(found[0]["figure"])
            _, rows = glyphs.badge_strip(found)
            y = (rows[0][0] + rows[0][1]) / 2
            w2, c2 = [dict(w) for w in words], [dict(c) for c in check]
            n = glyphs.apply_badges(w2, c2, found, [{"text": "1", "bbox": [0, y - 9, 30, y + 9], "conf": .8}], [],
                                    rows)
            res[name + "_put"] = (n, w2[0]["text"], bool(found[0].get("unread")))
        self.assertEqual((res["one"], res["bar"], res["seven"]), (True, False, False))
        self.assertEqual(res["one_put"], (1, "1", False))
        self.assertEqual(res["bar_put"][:2], (0, "급여신청 주체"))
        found = glyphs.find_badges(one, words)
        _, rows = glyphs.badge_strip(found)
        self.assertEqual(glyphs.apply_badges([dict(words[0])], [dict(check[0])], found, [], [], rows), 0)
        self.assertTrue(found[0].get("unread"))                 # no reading took it for 1: still a question
        scrap = [dict(words[0], text="GW", conf=.6)]           # a mark before a scrap of a drawing: left alone
        found = glyphs.find_badges(one, scrap)
        _, rows = glyphs.badge_strip(found)
        glyphs.apply_badges(scrap, [dict(check[0])], found, [], [], rows)
        self.assertFalse(found[0].get("unread"))

    def test_page_number_in_a_grey_disc(self):
        """A page number printed white in a light grey disc with no word beside it (guideline p38 '12' on a
        200-dpi scan, left out by the reading): read again and put back as a line of its own in both readings,
        only where both agree; a disc already read is left alone."""
        import cv2
        import numpy as np
        from ocrkit import glyphs
        g = np.full((300, 600), 255, np.uint8)
        g[40:52, 60:500] = 0                                                   # body lines read
        g[80:92, 60:500] = 0
        cv2.circle(g, (60, 250), 22, 200, -1)                                  # the grey disc, white 12
        cv2.putText(g, "12", (44, 261), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 255, 2)
        words = [{"text": "본문 첫 줄", "bbox": [56, 36, 504, 56], "conf": .95, "line": 0},
                 {"text": "본문 둘째 줄", "bbox": [56, 76, 504, 96], "conf": .95, "line": 1}]
        check = [{"text": "", "bbox": [56, 36, 504, 56], "line": 0, "same_box": True},
                 {"text": "", "bbox": [56, 76, 504, 96], "line": 1, "same_box": True}]
        found = glyphs.find_badges(g, words)
        self.assertEqual([(b["word"], b["inside"]) for b in found], [(None, False)])
        strip, rows = glyphs.badge_strip(found)

        def at(text, conf=.99):
            y = (rows[0][0] + rows[0][1]) / 2
            return {"text": text, "bbox": [40, y - 10, 90, y + 10], "conf": conf}
        w2, c2 = [dict(w) for w in words], [dict(c) for c in check]
        self.assertEqual(glyphs.apply_badges(w2, c2, found, [at("12")], [at("12")], rows), 1)
        self.assertEqual([(w["text"], w["line"]) for w in w2][-1], ("12", 2))
        self.assertEqual([(c["text"], c["line"], c["same_box"]) for c in c2][-1], ("12", 2, True))
        w3, c3 = [dict(w) for w in words], [dict(c) for c in check]
        self.assertEqual(glyphs.apply_badges(w3, c3, found, [at("12")], [at("13")], rows), 0)   # disagree
        self.assertEqual(len(w3), 2)
        self.assertFalse(found[0].get("unread"))            # a mark alone may be an icon: no question on it
        read = words + [{"text": "12", "bbox": [44, 240, 76, 262], "conf": .9, "line": 2}]
        self.assertEqual(glyphs.find_badges(g, read), [])

    def test_item_numbers_lost_in_a_form_cell(self):
        """A form drawn as one big cell, read again without its item numbers ('1. 성명:' read '성명:', guideline
        p457): the digit-shaped marks found before the words stay unread unless the cell's reading has as many
        numbers; other ink in a cell with text is the cell's."""
        cell = {"bbox": [0, 0, 500, 500], "text": "성명: 세대주 성명(시설명): 주소(소재지):"}
        tables_ = [{"cells": [cell]}]
        marks = [{"bbox": [10, y, 16, y + 10], "fill": .4, "kind": "mark"} for y in (20, 60, 100)]
        blot = [{"bbox": [100, 200, 160, 210], "fill": .3}]
        self.assertEqual(len(pipeline._unread(marks + blot, [], tables_)), 3)
        # numbers inside the form's sentences are not its item numbers (p457 at 300 dpi passed with 1 to 5
        # left out: '제40조', '제2조제2호' in the same cell)
        cell["text"] = "성명:\n세대주 성명(시설명):\n주소(소재지):\n「시행규칙」 제40조에 따라 제2조제2호에 따른"
        self.assertEqual(len(pipeline._unread(marks + blot, [], tables_)), 3)
        cell["text"] = "1. 성명:\n2. 세대주 성명(시설명):\n3. 주소(소재지):\n「시행규칙」 제40조에 따라"
        self.assertEqual(pipeline._unread(marks + blot, [], tables_), [])

    def test_badge_whose_figure_is_in_the_text_layer(self):
        """A mixed page (guideline p47 and 21 more): the section number '1' of '1 급여신청 주체' is text in the
        layer, drawn on a pink square that starts left of the line. The badge the picture reading could not
        read back is the layer's figure, not a lost number; a badge before a line without a figure, or a line
        that starts elsewhere, is still a question."""
        badge = [{"bbox": [85, 191, 116, 219], "fill": 1.0, "kind": "badge"}]
        lines = [{"bbox": [95.7, 197.7, 212.7, 216.7], "text": "1 급여신청  주체"}]
        boxes = [ln["bbox"] for ln in lines]
        self.assertEqual(pipeline._unread(badge, boxes, [], lines), [])
        self.assertEqual(len(pipeline._unread(badge, boxes, [], [dict(lines[0], text="급여신청  주체")])), 1)
        self.assertEqual(len(pipeline._unread(badge, boxes, [], [dict(lines[0], bbox=[130, 197.7, 212.7, 216.7])])), 1)
        self.assertEqual(len(pipeline._unread(badge, boxes, [])), 1)
        blot = [{"bbox": [85, 191, 116, 219], "fill": .4}]            # only a badge is the layer's figure
        self.assertEqual(len(pipeline._unread(blot, boxes, [], lines)), 1)

    def test_figure_left_out_before_a_line_read(self):
        # guideline p457 as a picture: '1. 성명:' read as '성명:'; the figure before the line is a lost number,
        # a bullet or a bracket there is not
        import cv2
        import numpy as np
        from ocrkit import coverage

        def page(lead):
            g = np.full((120, 900), 255, np.uint8)
            cv2.putText(g, lead, (30, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.2, 0, 3, cv2.LINE_AA)
            cv2.putText(g, "name and address", (130, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.2, 0, 3, cv2.LINE_AA)
            return g, [[112, 44, 440, 72]]
        for lead in ("2.", "5.", "3"):
            g, boxes = page(lead)
            self.assertTrue(any(p.get("kind") == "mark" for p in coverage.uncovered(g, boxes)), lead)
        for lead in ("-", "(", "[", "o"):
            g, boxes = page(lead)
            self.assertFalse(any(p.get("kind") == "mark" for p in coverage.uncovered(g, boxes)), lead)
        g, boxes = page("2.")
        self.assertEqual(coverage.uncovered(g, boxes, {"lead_marks": False}), [])

    def test_row_number_left_out_in_a_ruled_column(self):
        # holdout p66 at 200 dpi: a form table's row number 2 never read; the next word of its row stood in the
        # next cell, beyond the reach of a figure before a word, with the column's rule between them; a thin
        # stroke of the figure also broke in the speck clean-up
        import cv2
        import numpy as np
        from ocrkit import coverage

        def page(rule):
            g = np.full((120, 600), 255, np.uint8)
            cv2.putText(g, "2", (100, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 0, 1, cv2.LINE_AA)
            if rule:
                cv2.line(g, (150, 0), (150, 119), 0, 2)
            cv2.putText(g, "word", (200, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 0, 2, cv2.LINE_AA)
            return g, [[198, 52, 262, 74], [300, 52, 400, 74], [420, 52, 500, 74]]
        g, boxes = page(True)
        self.assertTrue(any(p.get("kind") == "mark" for p in coverage.uncovered(g, boxes)))
        g, boxes = page(False)
        self.assertFalse(any(p.get("kind") == "mark" for p in coverage.uncovered(g, boxes)))


if __name__ == "__main__":
    unittest.main()
