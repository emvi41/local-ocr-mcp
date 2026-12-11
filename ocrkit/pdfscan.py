"""Read a PDF's text layer and images page by page, and decide which pages need OCR.

Coordinates in every output are PDF points with the origin at the top-left of the page's CropBox
(x right, y down), the same frame for text-layer lines, image boxes and OCR words.

Per page:
  measured_chars  number of glyphs the text layer draws (every LTChar, whitespace excluded). It is counted
                  from the glyph stream, separately from the text that is assembled into lines, so a later
                  step that drops or duplicates text shows up as a mismatch.
  cid_chars       glyphs without a Unicode mapping, printed by pdfminer as (cid:n)
  plan            text_layer | mixed | ocr | empty
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from . import store

CID_RE = re.compile(r"\(cid:\d+\)")

DEFAULTS = {
    "min_text_chars": 20,       # fewer glyphs than this: the page has no usable text layer
    "max_cid_ratio": 0.10,      # more unmapped glyphs than this share: text layer unusable
    "min_image_area": 0.005,    # images smaller than this share of the page are ignored
    "blank_density": 0.002,     # stored bytes per pixel below this: treated as a flat fill
    "background_pages": 3,      # same image bytes at the same place on this many pages: background
}


def _open(path):
    from pdfminer.pdfdocument import PDFDocument
    from pdfminer.pdfpage import PDFPage
    from pdfminer.pdfparser import PDFParser
    f = open(path, "rb")
    parser = PDFParser(f)
    doc = PDFDocument(parser)
    pages = list(PDFPage.create_pages(doc))
    return f, doc, pages


def _box(b):
    return [float(v) for v in b] if b else None


def outlines(doc, pages) -> list[dict]:
    """PDF bookmarks with their target page (1-based) when it can be resolved."""
    from pdfminer.pdfdocument import PDFNoOutlines
    from pdfminer.pdftypes import resolve1
    index = {p.pageid: i + 1 for i, p in enumerate(pages)}
    out = []
    try:
        items = list(doc.get_outlines())
    except PDFNoOutlines:
        return []
    except Exception as e:  # noqa: BLE001 - broken outline trees are common
        return [{"error": f"{type(e).__name__}: {e}"}]
    for level, title, dest, action, _se in items:
        page = None
        try:
            d = resolve1(dest) if dest is not None else None
            if d is None and action is not None:
                a = resolve1(action)
                d = resolve1(a.get("D")) if isinstance(a, dict) else None
            if isinstance(d, (bytes, str)):
                names = d
                d = resolve1(doc.get_dest(names))
            if isinstance(d, dict):
                d = resolve1(d.get("D"))
            if isinstance(d, list) and d:
                ref = d[0]
                objid = getattr(ref, "objid", None)
                page = index.get(objid)
                if page is None and isinstance(ref, int):
                    page = ref + 1
        except Exception:  # noqa: BLE001
            page = None
        out.append({"level": int(level), "title": str(title), "page": page})
    return out


def _frame(page):
    media = _box(page.mediabox)
    crop = _box(getattr(page, "cropbox", None)) or media
    return media, crop, int(getattr(page, "rotate", 0) or 0) % 360


def _to_top_left(bbox, media, crop, rotate, layout_h):
    """pdfminer bbox (x0, y0, x1, y1, origin bottom-left of the laid-out page) -> top-left CropBox frame."""
    x0, y0, x1, y1 = bbox
    if rotate == 0:
        dx = crop[0] - media[0]
        top = crop[3] - media[1]
        return [round(x0 - dx, 2), round(top - y1, 2), round(x1 - dx, 2), round(top - y0, 2)]
    # rotated pages: pdfminer already rotated the layout; use the layout height
    return [round(x0, 2), round(layout_h - y1, 2), round(x1, 2), round(layout_h - y0, 2)]


def scan(pdf_path, pages_wanted=None, options=None) -> dict:
    """Read every wanted page's text layer and image list. Fast: no rendering, no OCR."""
    from pdfminer.converter import PDFPageAggregator
    from pdfminer.layout import LAParams, LTChar, LTCurve, LTFigure, LTImage, LTTextLine
    from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager

    opt = dict(DEFAULTS, **(options or {}))
    pdf_path = Path(pdf_path)
    sha = store.sha256_file(pdf_path)
    f, doc, pages = _open(pdf_path)
    try:
        rsrc = PDFResourceManager(caching=True)
        dev = PDFPageAggregator(rsrc, laparams=LAParams(all_texts=True))
        interp = PDFPageInterpreter(rsrc, dev)
        wanted = set(pages_wanted) if pages_wanted else None
        rows = []
        for no, page in enumerate(pages, start=1):
            if wanted and no not in wanted:
                continue
            media, crop, rotate = _frame(page)
            row = {"page": no, "mediabox": media, "cropbox": crop, "rotate": rotate,
                   "width": round(crop[2] - crop[0], 2) if rotate in (0, 180) else round(crop[3] - crop[1], 2),
                   "height": round(crop[3] - crop[1], 2) if rotate in (0, 180) else round(crop[2] - crop[0], 2)}
            try:
                interp.process_page(page)
                layout = dev.get_result()
            except Exception as e:  # noqa: BLE001
                row.update(error=f"{type(e).__name__}: {e}", plan="ocr", lines=[], images=[], measured_chars=0,
                           cid_chars=0, vector_objects=0)
                rows.append(row)
                continue
            lh = layout.bbox[3] - layout.bbox[1]
            lines, images = [], []
            counts = {"glyphs": 0, "cid": 0, "vector": 0}

            def walk(obj, in_line=False):
                for child in getattr(obj, "_objs", []):
                    if isinstance(child, LTTextLine):
                        text = child.get_text().rstrip("\n")
                        if text.strip():
                            lines.append({"text": text,
                                          "bbox": _to_top_left(child.bbox, media, crop, rotate, lh)})
                        walk(child, True)
                    elif isinstance(child, LTChar):
                        t = child.get_text()
                        if CID_RE.fullmatch(t):
                            counts["cid"] += 1
                            counts["glyphs"] += 1
                        else:
                            counts["glyphs"] += sum(1 for ch in t if not ch.isspace())
                    elif isinstance(child, LTImage):
                        images.append(_image_row(child, media, crop, rotate, lh, row))
                    elif isinstance(child, LTFigure):
                        walk(child, in_line)
                    elif isinstance(child, LTCurve):
                        counts["vector"] += 1
                    else:
                        walk(child, in_line)

            walk(layout)
            assembled = sum(1 for ln in lines for ch in CID_RE.sub("#", ln["text"]) if not ch.isspace())
            row.update(measured_chars=counts["glyphs"], cid_chars=counts["cid"], vector_objects=counts["vector"],
                       assembled_chars=assembled, lines=lines, images=images)
            rows.append(row)
        result = {"schema": "ocrkit-scan/1", "source": {"path": str(pdf_path), "name": pdf_path.name, "sha256": sha,
                                                        "pages": len(pages)},
                  "doc_id": sha[:12], "options": opt, "outlines": outlines(doc, pages), "pages": rows}
    finally:
        f.close()
    _classify(result, opt)
    return result


def _image_row(img, media, crop, rotate, lh, page_row) -> dict:
    s = img.stream
    raw = s.get_rawdata()
    if raw is None:
        raw = s.get_data()
    w, h = (int(v) for v in img.srcsize)
    bbox = _to_top_left(img.bbox, media, crop, rotate, lh)
    filters = [getattr(f, "name", str(f)) for f, _ in s.get_filters()]
    return {"name": img.name, "bbox": bbox, "pixels": [w, h], "bits": img.bits, "filters": filters,
            "imagemask": bool(img.imagemask), "bytes": len(raw or b""),
            "digest": hashlib.sha256(raw or b"").hexdigest()[:16],
            "density": round(len(raw or b"") / max(1, w * h), 6), "_obj": img}


def _classify(result: dict, opt: dict) -> None:
    from collections import Counter
    places = Counter()
    for p in result["pages"]:
        for im in p.get("images", []):
            places[(im["digest"], tuple(round(v) for v in im["bbox"]))] += 1
    for p in result["pages"]:
        area = max(1.0, p["width"] * p["height"])
        content = []
        for im in p.get("images", []):
            x0, y0, x1, y1 = im["bbox"]
            share = max(0.0, (x1 - x0) * (y1 - y0)) / area
            im["area_share"] = round(share, 4)
            if share < opt["min_image_area"]:
                im["role"] = "small"
            elif im["density"] < opt["blank_density"]:
                im["role"] = "flat"
            elif places[(im["digest"], tuple(round(v) for v in im["bbox"]))] >= opt["background_pages"] \
                    and p.get("measured_chars", 0) >= opt["min_text_chars"]:
                im["role"] = "repeated"
            else:
                im["role"] = "content"
                content.append(im)
            if im["role"] != "content":
                im.pop("_obj", None)  # keep decoded streams only where they may be OCR'd (memory)
        glyphs = p.get("measured_chars", 0)
        cid_ratio = (p.get("cid_chars", 0) / glyphs) if glyphs else 0.0
        p["cid_ratio"] = round(cid_ratio, 4)
        usable = glyphs >= opt["min_text_chars"] and cid_ratio <= opt["max_cid_ratio"]
        p["text_layer_usable"] = usable
        strips = [im for im in content if im["area_share"] > 0 and (im["bbox"][2] - im["bbox"][0]) >= 0.9 * p["width"]
                  and (im["bbox"][3] - im["bbox"][1]) < 0.2 * p["height"]]
        p["image_strips"] = len(strips)
        if p.get("error"):
            p["plan"] = "ocr"
        elif usable and not content:
            p["plan"] = "text_layer"
        elif usable:
            p["plan"] = "mixed"
        elif content or p.get("images") or p.get("vector_objects"):
            p["plan"] = "ocr"
        else:
            p["plan"] = "empty"
        p["reasons"] = _reasons(p, usable, content)


def _reasons(p, usable, content) -> list[str]:
    r = []
    if p.get("error"):
        r.append("글자층을 읽지 못함")
    if not usable:
        if p.get("measured_chars", 0) == 0:
            r.append("글자층 없음")
        elif p.get("cid_ratio", 0) > 0:
            r.append(f"유니코드 대응 없는 글자 {p['cid_chars']}개")
        else:
            r.append(f"글자 {p['measured_chars']}개뿐")
    if content:
        r.append(f"내용 그림 {len(content)}개")
    if p.get("assembled_chars") is not None and p.get("measured_chars") is not None:
        if p["assembled_chars"] != p["measured_chars"]:
            r.append(f"줄로 모은 글자 {p['assembled_chars']} ≠ 글리프 {p['measured_chars']}")
    return r


def public(scan_result: dict) -> dict:
    """Scan result without live pdfminer objects (for JSON)."""
    out = dict(scan_result)
    out["pages"] = [dict(p, images=[{k: v for k, v in im.items() if k != "_obj"} for im in p.get("images", [])])
                    for p in scan_result["pages"]]
    return out


def summary(scan_result: dict) -> dict:
    from collections import Counter
    plans = Counter(p["plan"] for p in scan_result["pages"])
    return {"doc_id": scan_result["doc_id"], "pages": scan_result["source"]["pages"],
            "scanned": len(scan_result["pages"]), "plan": dict(plans),
            "measured_chars": sum(p.get("measured_chars", 0) for p in scan_result["pages"]),
            "assembly_mismatch_pages": [p["page"] for p in scan_result["pages"]
                                        if p.get("assembled_chars") != p.get("measured_chars")],
            "outline_entries": len([o for o in scan_result.get("outlines", []) if "title" in o]),
            "ocr_pages": [p["page"] for p in scan_result["pages"] if p["plan"] in ("ocr", "mixed")][:200]}
