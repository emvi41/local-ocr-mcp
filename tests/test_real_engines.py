"""Runs real engines when they are present on this PC; skipped otherwise.

  tesseract on PATH (or OCRKIT_TESSERACT)  and  pdftoppm or mutool on PATH (or OCRKIT_RENDER = argv as JSON)
  OCRKIT_RAPIDOCR = command as JSON list, e.g. ["C:\\\\ocr\\\\RapidOCR-json.exe"]
  On Windows, Windows OCR (winocr) and the Windows PDF renderer are tried when PowerShell answers.

A pass here shows the adapter talks to the engine and the numbers of a clean printed page come back; it is
not a measure of accuracy on scanned guideline pages (use `bench` and a person's check for that).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ocrkit import config, engines, pipeline  # noqa: E402
from pdfgen import make_pdf  # noqa: E402

TESS = os.environ.get("OCRKIT_TESSERACT") or shutil.which("tesseract")
RENDER = json.loads(os.environ["OCRKIT_RENDER"]) if os.environ.get("OCRKIT_RENDER") else (
    ["pdftoppm", "-r", "{dpi}", "-f", "{page}", "-l", "{page}", "-png", "-singlefile", "{pdf}", "{out_base}"]
    if shutil.which("pdftoppm") else None)
RAPID = json.loads(os.environ["OCRKIT_RAPIDOCR"]) if os.environ.get("OCRKIT_RAPIDOCR") else None
TEXT = [(40, 60, 20, "TOTAL 12345"), (40, 110, 20, "LIMIT 678,900"), (40, 160, 20, "RATE 32 PERCENT")]


def _settings(work, order):
    over = {"allow_unverified": True, "engines": {"order": order, "tesseract": {"exe": TESS or "", "langs": "eng"}},
            "render": {"order": ["winpdf", "command"], "command": {"argv": RENDER or []}}}
    if RAPID:
        over["engines"]["rapidocr"] = {"command": RAPID, "extra_args": []}
    config.init(work, over)


class RealEngineTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)
        self.pdf = self.dir / "t.pdf"
        self.pdf.write_bytes(make_pdf([{"text": TEXT}], size=(400, 300)))

    def tearDown(self):
        self.td.cleanup()

    def _run(self, order):
        _settings(self.dir / "w", order)
        st = engines.check_all(config.load(self.dir / "w"))
        usable = [n for n in order if st[n]["usable"]]
        if not usable:
            self.skipTest(f"엔진 없음: {[(n, st[n].get('reason')) for n in order]}")
        if not (st["render_winpdf"]["usable"] or RENDER):
            self.skipTest("쪽 렌더러 없음")
        r = pipeline.run(self.dir / "w", str(self.pdf), force_ocr=True, engine_names=",".join(usable))
        p = pipeline.page(self.dir / "w", r["doc_id"], 1, words=True)
        return p, usable

    def _assert_numbers(self, words):
        text = " ".join(w["text"] for w in words)
        for n in ("12345", "678,900", "32"):
            self.assertIn(n, text)

    @unittest.skipUnless(TESS, "tesseract 없음")
    def test_tesseract(self):
        p, used = self._run(["tesseract"])
        self._assert_numbers(p["ocr_words"]["tesseract"])
        self.assertTrue(all(w["conf"] is not None for w in p["ocr_words"]["tesseract"]))

    @unittest.skipUnless(RAPID, "OCRKIT_RAPIDOCR 없음")
    def test_rapidocr(self):
        p, used = self._run(["rapidocr"])
        self._assert_numbers(p["ocr_words"]["rapidocr"])

    @unittest.skipUnless(os.name == "nt", "Windows 전용")
    def test_winocr(self):
        p, used = self._run(["winocr"])
        self._assert_numbers(p["ocr_words"]["winocr"])

    @unittest.skipUnless(TESS and RAPID, "두 엔진 필요")
    def test_two_engines_agree_on_clean_print(self):
        p, used = self._run(["tesseract", "rapidocr"])
        self.assertEqual(p["gates"]["layer"]["state"], "pass")


if __name__ == "__main__":
    unittest.main()
