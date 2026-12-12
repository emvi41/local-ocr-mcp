"""Ground truth for a real guideline from its own text layer (bench/real/truth.json).

    python tools/make_real_truth.py RESULT_JSON OUT_JSON [--n 40] [--seed 2026] [--exclude TRUTH_JSON ...]

Pages whose whole text comes from the PDF's text layer (plan and source text_layer, no picture) are drawn at
random, half from pages with a table or ten or more numbers and half from the rest. Their text-layer lines
(text and box) and text-layer tables (cells from the PDF's ruling lines) become the truth; picture-only
copies of those pages (ocrkit.truth.variant) are then read by OCR and scored against it. Headings are left
out: the text layer does not say which line is a heading.

--exclude leaves out the pages of another truth file: a held-out set (bench/real/holdout.json) whose pages were
never looked at while the OCR was tuned on bench/real/truth.json.

Limits: the truth is what the PDF says is printed. Text the layer holds but the page does not show (hidden or
white text) would count against OCR; the table grid is the one the package finds from the ruling lines.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path, PureWindowsPath

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ocrkit import gates  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("result")
    ap.add_argument("out")
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--exclude", nargs="*", default=[])
    a = ap.parse_args()
    skip = {p["page"] for f in a.exclude for p in json.loads(Path(f).read_text(encoding="utf-8"))["pages"]}
    r = json.loads(Path(a.result).read_text(encoding="utf-8"))
    ok = [p for p in r["pages"] if p.get("plan") == "text_layer" and p.get("source") == "text_layer"
          and all(s.get("source") == "text_layer" for s in p.get("spans", [])) and p.get("chars", 0) >= 200
          and p["page"] not in skip]
    rich = [p for p in ok if p.get("tables") or len(gates.numbers(p.get("text", ""))) >= 10]
    rest = [p for p in ok if p not in rich]
    rnd = random.Random(a.seed)
    pick = rnd.sample(rich, min(len(rich), a.n // 2))
    pick += rnd.sample(rest, min(len(rest), a.n - len(pick)))
    pages = []
    for p in sorted(pick, key=lambda p: p["page"]):
        lines = [{"text": s["text"], "bbox": s["bbox"]} for s in p["spans"] if s.get("text", "").strip()]
        tables = [{"bbox": t["bbox"], "rows": t["rows"], "cols": t["cols"],
                   "cells": [{k: c[k] for k in ("row", "col", "rowspan", "colspan", "text")} for c in t["cells"]]}
                  for t in p.get("tables", []) if t.get("cells")]
        pages.append({"page": p["page"], "lines": lines, "tables": tables, "headings": []})
    out = {"schema": "truth-1", "margin_not_in_truth": True, "note": f"text layer of {PureWindowsPath(r["source"].get("path", "guide")).name if isinstance(r.get('source'), dict) else 'guide'}; "
           f"{len(pages)} of {len(ok)} text-layer pages, seed {a.seed}"
           + (f", pages of {', '.join(Path(f).name for f in a.exclude)} left out" if a.exclude else ""), "doc_id": r.get("doc_id"), "pages": pages}
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"eligible": len(ok), "rich": len(rich), "pages": [p["page"] for p in pages],
                      "lines": sum(len(p["lines"]) for p in pages), "tables": sum(len(p["tables"]) for p in pages),
                      "numbers": sum(len(gates.numbers(l["text"])) for p in pages for l in p["lines"])}))


if __name__ == "__main__":
    main()
