"""Measure OCR against a document whose content is known exactly (bench/synth: truth.json says every line
and every table cell that was drawn).

  variant(pdf, out, kind)  a picture-only copy of the PDF that looks like a scan: rendered at a scanner's
                           resolution, turned a little, with noise, blur and JPEG loss. No text layer, so the
                           whole page goes through OCR. Deterministic.
  score(result, truth)     per page and in total:
      CER          edit distance over the page's characters (spaces removed), both sides put in position
                   order (top to bottom, then left to right) so the score is about reading, not layout
      line CER     each truth line against its closest output line (lenient lower bound)
      numbers      multiset of numeric values: correct, missed, extra; 'extra on pass pages' are wrong
                   numbers on pages the quality gate let through (what the gate exists to stop)
      tables       truth cells found with the same row, column, rowspan and colspan, and of those the
                   share whose text is exactly right
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from . import gates

VARIANTS = {
    # name: dpi, angle (degrees, counter-clockwise), blur sigma, noise sigma, JPEG quality
    "img300": dict(dpi=300, angle=0.0, blur=0.0, noise=0.0, q=90),
    "scan200": dict(dpi=200, angle=0.0, blur=0.0, noise=6.0, q=75),
    "scan150": dict(dpi=150, angle=0.0, blur=0.0, noise=6.0, q=75),
    "low100": dict(dpi=100, angle=0.0, blur=0.0, noise=0.0, q=85),
    "low75": dict(dpi=75, angle=0.0, blur=0.0, noise=0.0, q=85),
    "skew1": dict(dpi=300, angle=1.2, blur=0.0, noise=0.0, q=85),
    "skew3": dict(dpi=300, angle=-3.0, blur=0.0, noise=4.0, q=80),
    "skew5": dict(dpi=200, angle=5.0, blur=0.0, noise=4.0, q=80),
    "dirty": dict(dpi=200, angle=1.8, blur=0.8, noise=10.0, q=45),
}


def variant(pdf: str, out: str, kind: str, pages=None) -> dict:
    """Write a picture-only PDF of the same page size. Needs pypdfium2, Pillow and numpy (in the package)."""
    import io
    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter
    v = VARIANTS[kind]
    doc = pdfium.PdfDocument(str(pdf))
    ims = []
    try:
        for i in range(len(doc)):
            if pages and (i + 1) not in pages:
                continue
            pg = doc[i]
            im = pg.render(scale=v["dpi"] / 72.0, grayscale=True).to_pil().convert("L")
            pg.close()
            if v["angle"]:
                im = im.rotate(v["angle"], resample=Image.BICUBIC, expand=False, fillcolor=255)
            if v["blur"]:
                im = im.filter(ImageFilter.GaussianBlur(v["blur"]))
            if v["noise"]:
                a = np.asarray(im, dtype=np.float32)
                a = a + np.random.default_rng(1000 + i).normal(0, v["noise"], a.shape)
                im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=v["q"])
            ims.append(Image.open(io.BytesIO(buf.getvalue())))
    finally:
        doc.close()
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    ims[0].save(out, "PDF", save_all=True, append_images=ims[1:], resolution=float(v["dpi"]))
    return {"pdf": str(out), "kind": kind, "pages": len(ims), **v}


# ---------------------------------------------------------------- scoring

_NORM = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-", "－": "-",
                       "ㆍ": "·", "∙": "·", "･": "·", "（": "(", "）": ")", "，": ",", "：": ":", "～": "~"})


def norm(s: str) -> str:
    return re.sub(r"\s+", "", (s or "").translate(_NORM))


def edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _substr_distance(ref: str, hyp: str) -> int:
    prev = [0] * (len(hyp) + 1)
    for i, ca in enumerate(ref, 1):
        cur = [i]
        for j, cb in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return min(prev)


def _ordered(lines: list[dict]) -> str:
    """Lines in position order: rows of about half a line height, then left to right."""
    rows = sorted(lines, key=lambda ln: ((ln["bbox"][1] + ln["bbox"][3]) / 2, ln["bbox"][0]))
    out, cur, cy = [], [], None
    for ln in rows:
        y = (ln["bbox"][1] + ln["bbox"][3]) / 2
        h = max(4.0, ln["bbox"][3] - ln["bbox"][1])
        if cy is not None and abs(y - cy) > h * 0.5:
            out += sorted(cur, key=lambda x: x["bbox"][0])
            cur = []
        cur.append(ln)
        cy = y if cy is None or not cur[:-1] else cy
    out += sorted(cur, key=lambda x: x["bbox"][0])
    return "".join(norm(ln["text"]) for ln in out)


def _out_lines(page: dict, skip_margin: bool = False) -> list[dict]:
    """Output lines with boxes for ordering. A deskewed page's boxes are where the text is printed on the turned
    scan; for reading order they are taken on the page as it was read (turned back), as the pipeline does."""
    rot = None
    if page.get("deskew"):
        rot = [page["deskew"]["angle"], *page["deskew"]["center"]]
    out = []
    for s in page.get("spans", []):
        if not s.get("text") or (skip_margin and s.get("margin")):
            continue
        b = s["bbox"]
        if rot:
            from .pipeline import upright
            x, y, h = upright(b, rot)
            w = (b[2] - b[0]) / 2
            b = [x - w, y - h / 2, x + w, y + h / 2]
        out.append({"text": s["text"], "bbox": b})
    return out


def _iou(a, b) -> float:
    x0, y0, x1, y1 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    u = gates.area(a) + gates.area(b) - inter
    return inter / u if u > 0 else 0.0


def score_tables(truth_tables: list[dict], out_tables: list[dict]) -> dict:
    cells = struct_ok = text_ok = tables_exact = 0
    cell_err = cell_chars = 0
    used = set()
    for t in truth_tables:
        best, bi = 0.0, None
        for i, o in enumerate(out_tables):
            if i in used:
                continue
            v = _iou(t["bbox"], o["bbox"])
            if v > best:
                best, bi = v, i
        o = out_tables[bi] if bi is not None and best >= 0.5 else None
        if bi is not None and o is not None:
            used.add(bi)
        have = {(c["row"], c["col"], c["rowspan"], c["colspan"]): c for c in (o["cells"] if o else [])}
        exact = o is not None and len(have) == len(t["cells"])
        for c in t["cells"]:
            cells += 1
            ref = norm(c["text"])
            cell_chars += max(1, len(ref))
            m = have.get((c["row"], c["col"], c["rowspan"], c["colspan"]))
            if m is None:
                exact = False
                cell_err += max(1, len(ref))
                continue
            struct_ok += 1
            got = norm(m.get("text", ""))
            if got == ref:
                text_ok += 1
            else:
                exact = False
            cell_err += edit_distance(ref, got) if ref or got else 0
        tables_exact += int(exact)
    return {"tables": len(truth_tables), "found": len(used), "tables_exact": tables_exact, "cells": cells,
            "cells_structure_ok": struct_ok, "cells_text_ok": text_ok,
            "structure_acc": round(struct_ok / max(1, cells), 4), "cell_text_acc": round(text_ok / max(1, cells), 4),
            "cell_cer": round(cell_err / max(1, cell_chars), 4), "extra_tables": len(out_tables) - len(used)}


def score_page(tp: dict, op: dict | None, skip_margin: bool = False) -> dict:
    ref_lines = tp["lines"]
    ref = _ordered(ref_lines)
    if op is None:
        return {"page": tp["page"], "missing": True, "ref_chars": len(ref), "errors": len(ref)}
    hyp_lines = _out_lines(op, skip_margin)
    hyp = _ordered(hyp_lines)
    errors = edit_distance(ref, hyp)
    # line CER: each truth line against the closest output line
    hyps = [norm(h["text"]) for h in hyp_lines]
    lerr = lchars = 0
    worst = []
    for ln in ref_lines:
        r = norm(ln["text"])
        if not r:
            continue
        cands = [(_substr_distance(r, h), h) for h in hyps if h]
        best, near = min(cands, default=(len(r), ""))
        e = len(r) if best * 2 >= len(r) else best
        lerr += e
        lchars += len(r)
        if e:
            worst.append((e, r, near))
    # a numbering mark printed as a circled digit (①, ❶) is the same number to a reader; OCR returns it as a
    # digit or as the mark itself, so a mark counts as that number on both sides (missed when OCR left it out,
    # as any number; before 2026-12-12 an output '①' was not counted, holdout p71 '①', '③' scored missed)
    ref_nums = Counter(n for ln in ref_lines for n in gates.numbers(gates.marks_as_digits(ln["text"])))
    hyp_nums = Counter(n for h in hyp_lines for n in gates.numbers(gates.marks_as_digits(h["text"])))
    correct = sum((ref_nums & hyp_nums).values())
    extra = sum((hyp_nums - ref_nums).values())
    row = {"page": tp["page"], "ref_chars": len(ref), "hyp_chars": len(hyp), "errors": errors,
           "cer": round(errors / max(1, len(ref)), 4), "line_errors": lerr, "line_chars": lchars,
           "numbers": sum(ref_nums.values()), "numbers_correct": correct,
           "numbers_missed": sum(ref_nums.values()) - correct, "numbers_extra": extra,
           "wrong_numbers": sorted((hyp_nums - ref_nums).elements())[:12],
           "missed_numbers": sorted((ref_nums - hyp_nums).elements())[:12],
           "gate": op.get("quality", {}).get("gate"), "reasons": op.get("quality", {}).get("reasons", [])[:6],
           "source": op.get("source"),
           # the truth lines read worst, each with the closest output line: where the errors are
           "worst_lines": [{"errors": e, "truth": r[:60], "closest": h[:60]}
                           for e, r, h in sorted(worst, key=lambda x: -x[0])[:4]],
           # OCR spans of the page (box in points, height, text) and lines dropped as noise, to see where a
           # line went when one is missing
           "ocr_spans": [{"bbox": [round(v) for v in sp["bbox"]], "text": sp.get("text", "")[:40]}
                         | ({"margin": True} if sp.get("margin") else {}) | ({"table": sp["table"]} if "table" in sp else {})
                         for sp in op.get("spans", []) if sp.get("source") == "ocr"],
           "noise": [{"bbox": [round(v) for v in n["bbox"]], "text": n.get("text", "")[:40], "conf": n.get("conf")}
                     for n in op.get("noise", [])],
           # unread ink the picture check found (page points), to see why a page with a number left out passed
           "uncovered": [{"bbox": [round(v) for v in u["bbox"]], "kind": u.get("kind", "")}
                         for u in (op.get("gates", {}).get("coverage", {}).get("uncovered")
                                   or op.get("uncovered", []))][:20]}
    row["tables"] = score_tables(tp.get("tables", []), op.get("tables", []))
    th = {norm(h["text"]): h["level"] for h in tp.get("headings", [])}
    oh = {norm(h["text"]): h.get("level") for h in op.get("headings", [])}
    row["headings"] = {"truth": len(th), "found": len(oh), "correct": len(set(th) & set(oh)),
                       "level_ok": sum(1 for k in set(th) & set(oh) if th[k] == oh[k])}
    return row


def score(result: dict, truth: dict) -> dict:
    by = {p["page"]: p for p in result.get("pages", [])}
    # a truth taken from a text layer lacks the margin tabs drawn as pictures (tools/make_real_truth.py): the
    # output's margin lines (kept in the text, left out of the page verdict) are then left out of the score too
    skip = bool(truth.get("margin_not_in_truth"))
    rows = [score_page(tp, by.get(tp["page"]), skip) for tp in truth["pages"]
            if not result.get("pages") or tp["page"] in by]
    tot = Counter()
    for r in rows:
        for k in ("ref_chars", "errors", "line_errors", "line_chars", "numbers", "numbers_correct", "numbers_missed",
                  "numbers_extra"):
            tot[k] += r.get(k, 0)
        if r.get("gate") == "pass":
            tot["extra_on_pass"] += r.get("numbers_extra", 0)
            tot["missed_on_pass"] += r.get("numbers_missed", 0)
            tot["pass_pages"] += 1
        for k in ("tables", "found", "tables_exact", "cells", "cells_structure_ok", "cells_text_ok"):
            tot["t_" + k] += r.get("tables", {}).get(k, 0)
        for k in ("truth", "found", "correct", "level_ok"):
            tot["h_" + k] += r.get("headings", {}).get(k, 0)
    total = {
        "pages": len(rows), "pass_pages": tot["pass_pages"], "chars": tot["ref_chars"],
        "cer": round(tot["errors"] / max(1, tot["ref_chars"]), 4),
        "line_cer": round(tot["line_errors"] / max(1, tot["line_chars"]), 4),
        "numbers": tot["numbers"], "number_error_rate": round(tot["numbers_missed"] / max(1, tot["numbers"]), 4),
        "numbers_missed": tot["numbers_missed"], "numbers_extra": tot["numbers_extra"],
        "wrong_numbers_on_pass_pages": tot["extra_on_pass"], "missed_numbers_on_pass_pages": tot["missed_on_pass"],
        "tables": tot["t_tables"], "tables_found": tot["t_found"], "tables_exact": tot["t_tables_exact"],
        "cells": tot["t_cells"], "cell_structure_acc": round(tot["t_cells_structure_ok"] / max(1, tot["t_cells"]), 4),
        "cell_text_acc": round(tot["t_cells_text_ok"] / max(1, tot["t_cells"]), 4),
        "heading_recall": round(tot["h_correct"] / max(1, tot["h_truth"]), 4),
        "heading_precision": round(tot["h_correct"] / max(1, tot["h_found"]), 4),
        "heading_level_acc": round(tot["h_level_ok"] / max(1, tot["h_correct"]), 4),
    }
    return {"total": total, "pages": rows}


def load_truth(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def bench(work, pdf: str, truth_path: str, variants: str | None = None, engine_names: str | None = None,
          pages=None, progress=None) -> dict:
    """Run the whole pipeline on the PDF itself ('pdf') and on each picture-only variant, and score each."""
    import time
    from . import pipeline, store
    truth = load_truth(truth_path)
    want = pipeline.parse_pages(pages)
    if want:
        truth = dict(truth, pages=[p for p in truth["pages"] if p["page"] in want])
    kinds = [k.strip() for k in (variants or "pdf").split(",") if k.strip()]
    out = {"pdf": str(pdf), "truth": str(truth_path), "engines": engine_names, "runs": {}}
    vdir = Path(work) / "truth-variants"
    for kind in kinds:
        if kind == "pdf":
            src = str(pdf)
        else:
            src = str(vdir / f"{Path(pdf).stem}-{kind}.pdf")
            if not Path(src).exists():
                variant(pdf, src, kind, want)
        t0 = time.time()
        summ = pipeline.run(work, src, pages if kind == "pdf" else None, engine_names)
        result = store.read_json(Path(summ["outputs"]["result_json"]))
        sc = score(result, truth if kind == "pdf" or not want else
                   dict(truth, pages=[dict(p, page=i + 1) for i, p in enumerate(truth["pages"])]))
        sc["total"]["seconds_per_page"] = round((time.time() - t0) / max(1, len(result["pages"])), 1)
        # a pass page with a number left out: the page's raw readings and the ink no word covered, from the
        # page cache, to see where the number went without running the OCR again
        for row in sc["pages"]:
            if row.get("gate") == "pass" and row.get("missed_numbers"):
                rec = store.read_json(store.doc_dir(work, result["doc_id"]) / "ocr" / f"p{row['page']:04d}.json") or {}
                first = next(iter(rec.get("words", {}).values()), [])
                row["raw_words"] = [{"bbox": [round(v) for v in w["bbox"]], "text": (w.get("text") or "")[:20],
                                     "conf": w.get("conf")} for w in first][:200]
                row["raw_uncovered"] = [{"bbox": [round(v) for v in u["bbox"]], "kind": u.get("kind", ""),
                                         "fill": u.get("fill")} for u in rec.get("uncovered", [])][:40]
        sc["total"]["quality"] = summ["quality"]
        out["runs"][kind] = sc
        if progress:
            progress(f"{kind}: {json.dumps(sc['total'], ensure_ascii=False)}")
    out["summary"] = {k: {kk: v["total"].get(kk) for kk in (
        "cer", "line_cer", "number_error_rate", "numbers_extra", "wrong_numbers_on_pass_pages",
        "missed_numbers_on_pass_pages",
        "cell_structure_acc", "cell_text_acc", "heading_recall", "heading_precision", "heading_level_acc",
        "pass_pages", "pages", "seconds_per_page")}
        for k, v in out["runs"].items()}
    store.write_json(Path(work) / f"truth-bench-{Path(pdf).stem}.json", out)
    return out
