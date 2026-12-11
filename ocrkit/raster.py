"""Turn a PDF page into images an OCR engine can read.

Every result is a list of regions: {"path", "bbox" (points, top-left origin of the page), "pixels" [w, h],
"renderer"}. A full-page render is one region covering the page. The 'embedded' fallback returns each
content image stream as its own region (no rendering needed, but text drawn as vectors over an image is
not seen, so it carries a warning).

Order (settings render.order): pdfium (pypdfium2 in the portable package), winpdf (Windows.Data.Pdf through PowerShell), command (a program the
settings name, hash-checked, e.g. mutool or pdftoppm), embedded.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from . import config, engines, images


class RenderError(RuntimeError):
    pass


def _dpi_for(page_row: dict, dpi: int, max_pixels: int) -> int:
    w_in, h_in = page_row["width"] / 72.0, page_row["height"] / 72.0
    while dpi > 72 and (w_in * dpi) * (h_in * dpi) > max_pixels:
        dpi -= 25
    return dpi


def _full(path: Path, page_row: dict, renderer: str, dpi: int) -> dict:
    w, h = images.image_size(path)
    return {"path": str(path), "bbox": [0.0, 0.0, page_row["width"], page_row["height"]], "pixels": [w, h],
            "renderer": renderer, "dpi": dpi}


def render_pdfium(pdf: str, page: int, dpi: int, out: Path) -> Path:
    """PDFium (pypdfium2, in the package): the page as it is drawn, text and vector shapes included, gray."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(pdf))
    try:
        pg = doc[page - 1]
        bitmap = pg.render(scale=dpi / 72.0, grayscale=True, may_draw_forms=True)
        bitmap.to_pil().save(out)
        pg.close()
    except Exception as e:  # noqa: BLE001
        raise RenderError(f"PDFium 렌더 실패: {type(e).__name__}: {e}") from e
    finally:
        doc.close()
    return out


def render_command(settings: dict, pdf: str, page: int, dpi: int, out: Path) -> Path:
    rc = settings["render"]["command"]
    argv = list(rc.get("argv") or [])
    if not argv:
        raise RenderError("render.command.argv 설정 없음")
    files = config.engine_files("command", rc)
    ver = config.verify(files, rc.get("files", {}), settings.get("allow_unverified", False))
    if not ver["usable"]:
        raise RenderError(f"렌더 프로그램 해시 확인 {ver['state']}")
    exe = config.which(argv[0])
    if not exe:
        raise RenderError(f"렌더 프로그램 없음: {argv[0]}")
    base = out.with_suffix("")
    vals = {"pdf": str(Path(pdf).resolve()), "page": str(page), "dpi": str(dpi), "out": str(out),
            "out_base": str(base)}
    args = [exe] + [a.format(**vals) for a in argv[1:]]
    try:
        proc = subprocess.run(args, capture_output=True, timeout=settings["limits"]["timeout_s"])
    except subprocess.TimeoutExpired as e:
        raise RenderError(f"렌더 시간 초과({e.timeout}s)") from e
    for cand in (out, base.with_suffix(".png"), Path(str(base) + f"-{page}.png")):
        if cand.exists():
            if cand != out:
                shutil.move(str(cand), out)
            return out
    raise RenderError(f"렌더 결과 없음(종료 코드 {proc.returncode}): {proc.stderr.decode('utf-8', 'replace')[-300:]}")


def embedded(page_row: dict, out_dir: Path) -> tuple[list[dict], list[dict]]:
    regions, skipped = [], []
    for i, im in enumerate(page_row.get("images", [])):
        if im.get("role") != "content" or "_obj" not in im:
            continue
        info = images.save_pdf_image(im["_obj"], out_dir / f"p{page_row['page']:04d}-img{i:02d}")
        if not info.get("path"):
            skipped.append({"image": im["name"], "reason": info.get("unsupported")})
            continue
        px = list(images.image_size(info["path"]))
        regions.append({"path": info["path"], "bbox": im["bbox"], "pixels": px, "renderer": "embedded",
                        "dpi": round(px[0] / max(1e-6, (im["bbox"][2] - im["bbox"][0]) / 72.0)),
                        "note": info.get("note")})
    return regions, skipped


def render(settings: dict, status: dict, pdf: str, page_row: dict, out_dir: Path, dpi: int | None = None) -> dict:
    """Regions for one page, the renderer used and any warnings."""
    out_dir.mkdir(parents=True, exist_ok=True)
    dpi = _dpi_for(page_row, int(dpi or settings.get("dpi", 300)), settings["limits"]["max_pixels"])
    out = out_dir / f"p{page_row['page']:04d}.png"
    tried = []
    for name in settings["render"]["order"]:
        try:
            if name == "pdfium":
                if not status.get("render_pdfium", {}).get("usable"):
                    tried.append({"renderer": name, "reason": status.get("render_pdfium", {}).get("reason", "없음")})
                    continue
                render_pdfium(pdf, page_row["page"], dpi, out)
                images.degrade(out, settings["render"].get("degrade"))
                return {"regions": [_full(out, page_row, name, dpi)], "renderer": name, "tried": tried, "warnings": []}
            if name == "winpdf":
                if not status.get("render_winpdf", {}).get("usable"):
                    tried.append({"renderer": name, "reason": status.get("render_winpdf", {}).get("reason", "없음")})
                    continue
                engines.render_winpdf(settings["engines"]["winocr"], pdf, page_row["page"], dpi, out,
                                      settings["limits"]["timeout_s"])
                images.degrade(out, settings["render"].get("degrade"))
                return {"regions": [_full(out, page_row, name, dpi)], "renderer": name, "tried": tried, "warnings": []}
            if name == "command":
                if not (settings["render"]["command"].get("argv")):
                    tried.append({"renderer": name, "reason": "설정 없음"})
                    continue
                render_command(settings, pdf, page_row["page"], dpi, out)
                images.degrade(out, settings["render"].get("degrade"))
                return {"regions": [_full(out, page_row, name, dpi)], "renderer": name, "tried": tried, "warnings": []}
            if name == "embedded":
                regions, skipped = embedded(page_row, out_dir)
                warn = ["쪽 전체를 그리지 못해 그림 원본만 OCR함: 그림 위에 그린 글자·도형은 빠질 수 있음"]
                if skipped:
                    warn.append(f"꺼내지 못한 그림 {len(skipped)}개: " +
                                ", ".join(f"{s['image']}({s['reason']})" for s in skipped[:5]))
                if not regions:
                    tried.append({"renderer": name, "reason": "OCR할 그림 없음" if not skipped else warn[-1]})
                    continue
                return {"regions": regions, "renderer": name, "tried": tried, "warnings": warn}
        except (RenderError, engines.EngineError, OSError) as e:
            tried.append({"renderer": name, "reason": str(e)})
    raise RenderError("쪽을 그릴 수 없음: " + "; ".join(f"{t['renderer']}: {t['reason']}" for t in tried))


def to_points(words: list[dict], region: dict) -> list[dict]:
    """Engine pixel boxes -> page points."""
    x0, y0, x1, y1 = region["bbox"]
    pw, ph = region["pixels"]
    sx, sy = (x1 - x0) / max(1, pw), (y1 - y0) / max(1, ph)
    out = []
    for w in words:
        b = w["bbox"]
        out.append(dict(w, bbox=[round(x0 + b[0] * sx, 2), round(y0 + b[1] * sy, 2), round(x0 + b[2] * sx, 2),
                                 round(y0 + b[3] * sy, 2)], px=b))
    return out
