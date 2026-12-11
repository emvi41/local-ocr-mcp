"""Image clean-up before OCR, with the transform needed to put the words back where they are on the page.

  skew     a scanned page is often turned by a degree or two. The angle is found from the page itself
           (the angle at which the rows of ink line up best: horizontal projection profile, coarse then
           fine search) and the picture is turned back before OCR. Word boxes found in the turned picture
           are mapped back through the inverse turn, so coordinates stay those of the page as it is.
  low      a page scanned at low resolution (an embedded picture of 75 to 200 dpi) is enlarged to the
           working resolution by cubic interpolation (settings: interpolation, sharpen), rather than left to
           the renderer's bilinear enlargement. The page carries a warning with the source resolution.

Needs numpy and OpenCV (both in the portable package). Every step is optional (settings "preprocess").
"""
from __future__ import annotations

import math
from pathlib import Path

DEFAULTS = {
    "deskew": True,
    "deskew_max_deg": 8.0,      # search range; scans turned further than this are left alone
    "deskew_min_deg": 0.15,     # smaller angles are not corrected (no measurable effect, extra resampling)
    "deskew_min_gain": 1.15,    # best profile sharpness must beat the unturned one by this factor
    "lowres_dpi": 200,          # source pictures below this resolution are enlarged here instead of by the renderer
    "target_dpi": 300,
    # how a low-resolution picture is enlarged: lanczos | cubic | linear, then an unsharp mask of this amount
    # (0: none). Measured on the synthetic guideline (PP-OCRv5, CI 2026-12-11, docs/measurements.md 6.6):
    # numbers wrong at 75/100 dpi, of 152 each: cubic without sharpening 9/3, lanczos with 0.6 17/2, renderer 10/3
    "interpolation": "cubic",
    "sharpen": 0.0,
}

INTERPOLATION = {"lanczos": "INTER_LANCZOS4", "cubic": "INTER_CUBIC", "linear": "INTER_LINEAR"}


def settings_of(settings: dict) -> dict:
    return dict(DEFAULTS, **(settings.get("preprocess") or {}))


def _load_gray(path):
    import cv2
    import numpy as np
    data = np.fromfile(str(path), dtype=np.uint8)        # non-ASCII paths on Windows
    im = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    if im is None:
        raise ValueError(f"그림을 읽지 못함: {path}")
    return im


def _save(path, im) -> None:
    import cv2
    ok, buf = cv2.imencode(".png", im)
    if not ok:
        raise ValueError("PNG 저장 실패")
    buf.tofile(str(path))


def _profile_score(binary, angle: float) -> float:
    import cv2
    import numpy as np
    h, w = binary.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    r = cv2.warpAffine(binary, m, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
    rows = r.sum(axis=1, dtype=np.float64)
    d = np.diff(rows)
    return float((d * d).sum())


def estimate_skew(gray, max_deg: float = 8.0) -> dict:
    """Angle (degrees, counter-clockwise positive as in cv2/PIL) that makes the text rows horizontal.
    Returns {"angle", "gain"} where gain is the profile sharpness at the angle over that at 0."""
    import cv2
    import numpy as np
    h, w = gray.shape
    scale = min(1.0, 1400.0 / max(h, w))
    small = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA) \
        if scale < 1 else gray
    _, binary = cv2.threshold(small, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ink = float(binary.mean())
    if ink < 0.003 or ink > 0.5:
        return {"angle": 0.0, "gain": 1.0, "ink": round(ink, 4), "reason": "글자 양이 판단에 부족하거나 과다"}
    # long ruling lines dominate the profile as much as text rows do; both are horizontal on the page
    base = _profile_score(binary, 0.0) or 1e-9
    best_a, best_s = 0.0, base
    step = 0.5
    a = -max_deg
    while a <= max_deg + 1e-9:
        s = _profile_score(binary, a)
        if s > best_s:
            best_a, best_s = a, s
        a += step
    for fine in (0.1, 0.02):
        lo, hi = best_a - step, best_a + step
        a = lo
        while a <= hi + 1e-9:
            s = _profile_score(binary, a)
            if s > best_s:
                best_a, best_s = a, s
            a += fine
        step = fine
    return {"angle": round(best_a, 2), "gain": round(best_s / base, 3), "ink": round(ink, 4)}


def rotate(gray, angle: float):
    """Turn by angle degrees about the centre onto a canvas large enough for the whole turned picture (a
    same-size canvas cuts the corners off: about 150 px at 5 degrees on an A4 page at 300 dpi), white fill.
    Returns (image, inverse 2x3 matrix: turned pixels -> original pixels)."""
    import math
    import cv2
    import numpy as np
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    c, s_ = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
    nw, nh = int(math.ceil(w * c + h * s_)), int(math.ceil(w * s_ + h * c))
    m[0, 2] += (nw - w) / 2
    m[1, 2] += (nh - h) / 2
    out = cv2.warpAffine(gray, m, (nw, nh), flags=cv2.INTER_CUBIC, borderValue=255)
    inv = cv2.invertAffineTransform(m)
    return out, np.asarray(inv).tolist()


def map_box(box, inv) -> list[float]:
    """Axis-aligned box in the turned picture -> box (axis-aligned hull) in the original picture."""
    x0, y0, x1, y1 = box
    xs, ys = [], []
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        xs.append(inv[0][0] * x + inv[0][1] * y + inv[0][2])
        ys.append(inv[1][0] * x + inv[1][1] * y + inv[1][2])
    return [min(xs), min(ys), max(xs), max(ys)]


def map_words(words: list[dict], transform: dict | None) -> list[dict]:
    """Words read from a prepared picture -> boxes in the region's original pixels."""
    if not transform:
        return words
    out = []
    s = float(transform.get("scale", 1.0))
    inv = transform.get("inverse")
    for w in words:
        b = list(w["bbox"])
        if inv:
            b = map_box(b, inv)
        if s != 1.0:
            b = [v / s for v in b]
        out.append(dict(w, bbox=[round(v, 1) for v in b]))
    return out


def enlarge(gray, factor: float, sharpen: float, interpolation: str = "lanczos"):
    import cv2
    h, w = gray.shape
    name = INTERPOLATION.get(str(interpolation).lower())
    if not name:
        raise ValueError(f"preprocess.interpolation은 {', '.join(INTERPOLATION)} 중 하나: {interpolation}")
    big = cv2.resize(gray, (int(round(w * factor)), int(round(h * factor))), interpolation=getattr(cv2, name))
    if sharpen > 0:
        blur = cv2.GaussianBlur(big, (0, 0), max(0.8, factor * 0.5))
        big = cv2.addWeighted(big, 1 + sharpen, blur, -sharpen, 0)
    return big


def prepare(path, opts: dict, source_dpi: float | None = None, render_dpi: float | None = None) -> dict:
    """Clean one region picture in place of a copy. Returns {"path", "transform", "notes"}; transform is None
    when nothing was changed. transform: {"scale": s, "inverse": 2x3 or None} maps prepared pixels to the
    pixels of the picture as it was given."""
    notes = []
    gray = None
    transform = {"scale": 1.0, "inverse": None}
    changed = False
    if source_dpi and render_dpi and source_dpi < float(opts["lowres_dpi"]) and render_dpi < float(opts["target_dpi"]):
        gray = _load_gray(path)
        factor = float(opts["target_dpi"]) / float(render_dpi)
        gray = enlarge(gray, factor, float(opts["sharpen"]), opts.get("interpolation", "lanczos"))
        transform["scale"] = factor
        changed = True
        notes.append(f"저해상도 원본(약 {source_dpi:.0f}dpi)을 {opts['target_dpi']}dpi로 확대해 읽음")
    if opts.get("deskew"):
        if gray is None:
            gray = _load_gray(path)
        sk = estimate_skew(gray, float(opts["deskew_max_deg"]))
        if abs(sk["angle"]) >= float(opts["deskew_min_deg"]) and sk["gain"] >= float(opts["deskew_min_gain"]):
            gray, inv = rotate(gray, sk["angle"])
            if transform["scale"] != 1.0:
                pass  # rotation is about the enlarged picture's centre: map_words undoes it before the scale
            transform["inverse"] = inv
            changed = True
            notes.append(f"기울기 {sk['angle']:+.2f}° 보정")
        transform["skew"] = sk
    if not changed:
        return {"path": str(path), "transform": None, "notes": notes, "skew": transform.get("skew")}
    out = Path(path).with_name(Path(path).stem + "-prep.png")
    _save(out, gray)
    return {"path": str(out), "transform": transform, "notes": notes, "skew": transform.get("skew")}


def source_dpi(page_row: dict) -> float | None:
    """Resolution of the content picture that covers most of the page (a scan), or None."""
    best = None
    area = max(1.0, page_row.get("width", 1) * page_row.get("height", 1))
    for im in page_row.get("images", []):
        if im.get("role") != "content":
            continue
        x0, y0, x1, y1 = im["bbox"]
        if (x1 - x0) * (y1 - y0) < 0.5 * area:
            continue
        dpi = min(im["pixels"][0] / max(1e-6, (x1 - x0) / 72.0), im["pixels"][1] / max(1e-6, (y1 - y0) / 72.0))
        best = dpi if best is None else max(best, dpi)
    return round(best, 1) if best else None


def angle_ok(a) -> bool:
    return isinstance(a, (int, float)) and math.isfinite(a)
