"""CI only: a long test PDF shaped like the real guideline (545 pages in the plan mix the real one scanned as:
369 text-layer pages, 151 mixed pages, 24 picture-only pages, 1 empty page), built from the synthetic guideline
so it needs nothing but pypdfium2 and Pillow (both in the package). Used to measure time and memory of a whole
document run; its text is made up.

  text-layer page  a page of bench/synth/synth.pdf, as it is
  mixed page       a page of synth.pdf with a scanned-looking picture of a table and text pasted over its
                   lower half (the picture holds text the text layer does not)
  picture page     a page of a scan-like copy (truth.variant 'scan200'): no text layer
  empty page       blank

    python tools/make_scale.py --synth bench/synth/synth.pdf --out scale.pdf [--text 369 --mixed 151 --ocr 24 --empty 1]
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def build(synth: str, out: str, n_text: int, n_mixed: int, n_ocr: int, n_empty: int) -> dict:
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    from PIL import Image

    from ocrkit import truth

    total = n_text + n_mixed + n_ocr + n_empty
    # spread the kinds evenly through the document (largest-remainder interleave)
    kinds, acc = [], {"t": 0.0, "m": 0.0, "o": 0.0, "e": 0.0}
    want = {"t": n_text, "m": n_mixed, "o": n_ocr, "e": n_empty}
    got = {k: 0 for k in want}
    for _ in range(total):
        for k in acc:
            acc[k] += want[k] / total
        k = max((k for k in acc if got[k] < want[k]), key=lambda k: acc[k])
        acc[k] -= 1
        got[k] += 1
        kinds.append(k)

    src = pdfium.PdfDocument(synth)
    n_src = len(src)
    with tempfile.TemporaryDirectory() as td:
        scan = Path(td) / "scan.pdf"
        truth.variant(synth, str(scan), "scan200")
        scan_doc = pdfium.PdfDocument(str(scan))
        # pictures to paste on mixed pages: part of a scan-like page, a different crop for every mixed page
        # (the same picture at the same place on 3 or more pages would be taken for a background)
        scans = []
        for i in range(len(scan_doc)):
            pg = scan_doc[i]
            scans.append(pg.render(scale=200 / 72, grayscale=True).to_pil().convert("L"))
            pg.close()

        def paste(n):
            im = scans[(n + 3) % len(scans)]
            w, h = im.size
            top = h // 3 + (n * 37) % (h // 4)
            crop = im.crop((0, top, w, min(h - h // 14, top + h // 2)))
            buf = io.BytesIO()
            crop.save(buf, "JPEG", quality=70 + n % 10)
            return buf.getvalue(), crop.size
        doc = pdfium.PdfDocument.new()
        counters = {"t": 0, "m": 0, "o": 0}
        for k in kinds:
            at = len(doc)
            if k == "t":
                doc.import_pages(src, [counters["t"] % n_src], at)
                counters["t"] += 1
            elif k == "o":
                doc.import_pages(scan_doc, [counters["o"] % len(scan_doc)], at)
                counters["o"] += 1
            elif k == "m":
                i = counters["m"] % n_src
                doc.import_pages(src, [i], at)
                page = doc[at]
                pw, ph = page.get_size()
                data, (iw, ih) = paste(counters["m"])
                img = pdfium.PdfImage.new(doc)
                img.load_jpeg(io.BytesIO(data), inline=False)
                ww = pw - 2 * 36
                hh = ww * ih / iw
                hh = min(hh, ph / 2 - 36)
                img.set_matrix(pdfium.PdfMatrix().scale(ww, hh).translate(36, 36))
                page.insert_obj(img)
                page.gen_content()
                page.close()
                counters["m"] += 1
            else:
                doc.new_page(595.0, 842.0).close()
        doc.save(out)
        doc.close()
        scan_doc.close()
    src.close()
    return {"pdf": out, "pages": total, "plan_wanted": {"text_layer": n_text, "mixed": n_mixed, "ocr": n_ocr,
                                                        "empty": n_empty}, "bytes": Path(out).stat().st_size}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--synth", default=str(HERE / "bench" / "synth" / "synth.pdf"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--text", type=int, default=369)
    ap.add_argument("--mixed", type=int, default=151)
    ap.add_argument("--ocr", type=int, default=24)
    ap.add_argument("--empty", type=int, default=1)
    a = ap.parse_args()
    print(json.dumps(build(a.synth, a.out, a.text, a.mixed, a.ocr, a.empty), ensure_ascii=False))


if __name__ == "__main__":
    main()
