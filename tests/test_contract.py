"""The pages-2 contract with welfare-rule-audit (its design 8.1 and 14): schema/pages-2.schema.json and two fixed
examples in schema/examples/, made by this package's own pipeline:

  pages-2-text-layer.json  bench/synth/synth.pdf pages 1-2 read from its text layer: bookmarks, headings with
                           levels, drawn tables with merged cells and header rows, numbers with their units
  pages-2-ocr.json         a small PDF read by two stand-in engines (tests/test_ocrkit.py): OCR lines with
                           confidence, numbers checked by a second reading (agreeing and not), gate results

The test rebuilds both, checks them against the schema and against the committed examples (volatile fields
aside), and checks what the examples promise: every number of a page's lines and cells is in numbers[], every
cell lies in its table, levels are whole numbers. Regenerate after an intended change:

    python -X utf8 tests/test_contract.py --write
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ocrkit import config, engines, gates, pipeline, store  # noqa: E402

SCHEMA = ROOT / "schema" / "pages-2.schema.json"
EX = ROOT / "schema" / "examples"
SYNTH = ROOT / "bench" / "synth" / "synth.pdf"
HAVE_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None
VOLATILE = ("kit",)
# doc_id and source.sha256 are the hash of the PDF's bytes. The OCR example's PDF is written by the test helper,
# whose zlib output differs between platforms (Windows CI got another hash), so that example is compared without them.
PLATFORM_BYTES = ("doc_id", "source.sha256")


def _clean(doc: dict) -> dict:
    d = copy.deepcopy(doc)
    for k in VOLATILE:
        d.pop(k, None)
    d["source"].pop("path", None)
    return d


def _drop(doc: dict, keys) -> dict:
    d = copy.deepcopy(doc)
    for k in keys:
        node, *rest = k.split(".")
        if rest:
            d.get(node, {}).pop(rest[0], None)
        else:
            d.pop(node, None)
    return d


def build_text_layer(work: Path) -> dict:
    config.init(work, {"engines": {"order": []}})
    r = pipeline.run(work, str(SYNTH), pages="1-2")
    return _clean(store.read_json(r["outputs"]["pages2_json"]))


def build_ocr(work: Path) -> dict:
    from test_ocrkit import W, FakeEngine, FakeEngine2, sample_pdf
    engines.CLASSES["fake"] = FakeEngine
    engines.CLASSES["fake2"] = FakeEngine2
    try:
        config.init(work, {"engines": {"order": ["fake", "fake2"]}, "render": {"order": ["embedded"]}})
        FakeEngine.words = [W("기준액", 2, 2, 30, 10, 0.97, line=0), W("1,500,000원", 35, 2, 90, 10, 0.96, line=0),
                            W("소득인정액", 2, 20, 40, 28, 0.93, line=1), W("30%", 45, 20, 60, 28, 0.91, line=1)]
        FakeEngine2.words = [W("기준액", 2, 2, 30, 10, 0.9, line=0), W("1500000원", 35, 2, 90, 10, 0.9, line=0),
                             W("소득인정액", 2, 20, 40, 28, 0.9, line=1), W("80%", 45, 20, 60, 28, 0.9, line=1)]
        pdf = sample_pdf(work / "s.pdf")
        r = pipeline.run(work, str(pdf))
        return _clean(store.read_json(r["outputs"]["pages2_json"]))
    finally:
        engines.CLASSES.pop("fake", None)
        engines.CLASSES.pop("fake2", None)


def promises(tc: unittest.TestCase, doc: dict) -> None:
    tc.assertEqual(doc["schema"], "local-ocr/pages-2")
    tc.assertEqual(doc["page_count"], doc["source"]["pages"])
    for p in doc["pages"]:
        tc.assertEqual(p["gate"]["result"], p["quality"]["gate"])
        # every numeric token of lines outside tables and of every cell is listed once
        want = sorted(n for i, ln in enumerate(p["lines"]) if "table" not in ln for n in gates.numbers(ln["text"]))
        want += [n for t in p["tables"] for c in t["cells"] for n in gates.numbers(c["text"])]
        tc.assertEqual(sorted(want), sorted(n["value"] for n in p["numbers"]), f"p{p['page']}")
        for n in p["numbers"]:
            if n["check"] != "second_reading":
                tc.assertIsNone(n["agree"])
        for t in p["tables"]:
            x0, y0, x1, y1 = t["bbox"]
            seen = set()
            for c in t["cells"]:
                b = c["bbox"]
                tc.assertTrue(x0 - 1 <= b[0] <= b[2] <= x1 + 1 and y0 - 1 <= b[1] <= b[3] <= y1 + 1)
                for r in range(c["row"], c["row"] + c["rowspan"]):
                    for k in range(c["col"], c["col"] + c["colspan"]):
                        tc.assertNotIn((r, k), seen)
                        seen.add((r, k))
            tc.assertEqual(len(seen), t["rows"] * t["cols"], "cells must tile the grid")
        for h in p["headings"]:
            tc.assertEqual(p["lines"][h["line"]]["text"].strip(), h["text"])


class Pages2Contract(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def _check(self, doc: dict, example: str, ignore=()):
        if HAVE_JSONSCHEMA:
            import jsonschema
            jsonschema.validate(doc, json.loads(SCHEMA.read_text(encoding="utf-8")))
        promises(self, doc)
        fixed = json.loads((EX / example).read_text(encoding="utf-8"))
        if HAVE_JSONSCHEMA:
            import jsonschema
            jsonschema.validate(fixed, json.loads(SCHEMA.read_text(encoding="utf-8")))
        self.assertEqual(_drop(json.loads(json.dumps(doc, ensure_ascii=False)), ignore), _drop(fixed, ignore),
                         f"{example} differs from what the pipeline writes now: regenerate if intended")

    @unittest.skipUnless(SYNTH.exists(), "합성 문서 없음")
    def test_text_layer_example(self):
        doc = build_text_layer(self.dir / "w")
        self.assertTrue(doc["bookmarks"])
        p1 = doc["pages"][0]
        self.assertTrue(p1["tables"] and p1["tables"][0]["header_rows"] >= 1)
        self.assertTrue(any(h["level_basis"] == "bookmark" for h in p1["headings"]))
        self.assertTrue(any(n["raw"].endswith("원") for n in p1["numbers"]))
        self._check(doc, "pages-2-text-layer.json")

    def test_ocr_example(self):
        doc = build_ocr(self.dir / "w")
        by = {p["page"]: p for p in doc["pages"]}
        nums = {n["value"]: n for n in by[2]["numbers"]}
        self.assertTrue(nums["1500000"]["agree"])
        self.assertFalse(nums["30"]["agree"])
        self.assertEqual(by[2]["gate"]["result"], "hold")
        self.assertEqual(nums["1500000"]["bbox_basis"], "word")
        self._check(doc, "pages-2-ocr.json", PLATFORM_BYTES)

    @unittest.skipUnless(HAVE_JSONSCHEMA, "jsonschema 없음")
    def test_schema_rejects_bad(self):
        import jsonschema
        fixed = json.loads((EX / "pages-2-ocr.json").read_text(encoding="utf-8"))
        bad = copy.deepcopy(fixed)
        bad["pages"][1]["numbers"][0]["value"] = "1,500,000"
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(bad, json.loads(SCHEMA.read_text(encoding="utf-8")))


if __name__ == "__main__":
    if "--write" in sys.argv:
        EX.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as d:
            for name, fn in (("pages-2-text-layer.json", build_text_layer), ("pages-2-ocr.json", build_ocr)):
                doc = fn(Path(d) / name)
                (EX / name).write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
                print("wrote", EX / name)
    else:
        unittest.main()
