r"""Self-check of the no-install package on the PC where it was unzipped:

    python\python.exe -X utf8 app\ocr.py --work <W> doctor [--quick]

Answers the questions the security team and the operator ask, each as one row of a checklist:
  files      every file matches SHA256SUMS.txt (nothing changed, nothing missing)
  python     the package's own Python runs (no system Python, no PATH)
  libs       numpy, OpenCV, ONNX Runtime, PDFium, rapidocr ... import from python\Lib\site-packages
  vc_runtime (Windows) the msvcp140/vcruntime140 DLLs actually loaded are the package's own copies
  dlls       every DLL the binaries import is in the package or is a Windows system DLL (static PE check;
             the Visual C++ runtime is in python\)
  models     each ONNX model matches models\models.lock.json
  engines    which OCR engines are usable
  ocr        (not with --quick) a real run: bench page rendered by PDFium, read by PP-OCRv5 Korean, compared
             with its ground truth; the worker refuses any network access while it runs
"""
from __future__ import annotations

import importlib
import platform
import sys
import time
from pathlib import Path

from . import config, engines, package, pecheck

LIBS = ["numpy", "cv2", "onnxruntime", "pypdfium2", "rapidocr", "PIL", "shapely", "pyclipper", "yaml",
        "omegaconf"]


def _row(name: str, ok, detail) -> dict:
    return {"check": name, "ok": ok, "detail": detail}


def loaded_runtime() -> dict | None:
    """Windows only: where the Visual C++ runtime DLLs this process actually loaded came from (after the
    library imports). In the package they must be python\'s own copies, not a system install."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # Without explicit types ctypes passes the pseudo handle -1 as a 32-bit int and the call fails on x64.
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.argtypes = []
    enum = k32.K32EnumProcessModulesEx
    enum.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD,
                     ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
    enum.restype = wintypes.BOOL
    name_of = k32.K32GetModuleFileNameExW
    name_of.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    name_of.restype = wintypes.DWORD
    proc = k32.GetCurrentProcess()
    arr = (wintypes.HMODULE * 4096)()
    need = wintypes.DWORD()
    if not enum(proc, arr, ctypes.sizeof(arr), ctypes.byref(need), 3):
        return {"error": f"EnumProcessModulesEx 실패 (오류 {ctypes.get_last_error()})"}
    out = {}
    buf = ctypes.create_unicode_buffer(1024)
    for h in arr[: min(len(arr), need.value // ctypes.sizeof(wintypes.HMODULE))]:
        if h and name_of(proc, h, buf, 1024):
            name = Path(buf.value).name.lower()
            if name.startswith(("msvcp140", "vcruntime140", "concrt140", "vcomp140")):
                out[name] = buf.value
    return out


def run(work, quick: bool = False) -> dict:
    rows = []
    root = config.ROOT
    in_package = (root / "python").is_dir() and (root / "app").is_dir()

    if (root / package.SUMS).is_file():
        v = package.verify(root)
        rows.append(_row("files", v["ok"], {k: v[k] for k in ("listed", "changed", "missing", "extra")}))
    else:
        rows.append(_row("files", None, "SHA256SUMS.txt 없음(무설치 묶음이 아닌 개발 폴더)"))

    exe = Path(sys.executable).resolve()
    own = in_package and (root / "python") in exe.parents
    rows.append(_row("python", own if in_package else None,
                     {"executable": str(exe), "version": platform.python_version(),
                      "machine": platform.machine(), "package_python": own}))

    libs, bad = {}, []
    for name in LIBS:
        try:
            m = importlib.import_module(name)
            where = Path(getattr(m, "__file__", "") or "").resolve()
            libs[name] = {"version": getattr(m, "__version__", ""), "from": str(where.parent)}
            if in_package and (root / "python") not in where.parents:
                bad.append(f"{name}: 묶음 밖에서 읽힘")
        except Exception as e:  # noqa: BLE001 - a DLL load failure is the answer here
            bad.append(f"{name}: {type(e).__name__}: {e}")
    rows.append(_row("libs", not bad, {"loaded": libs, "problems": bad}))

    rt = loaded_runtime()
    if rt is not None:
        outside = {k: v for k, v in rt.items() if in_package and (root / "python") not in Path(v).parents}
        rows.append(_row("vc_runtime", not outside if in_package else None,
                         {"loaded": rt, "from_outside_package": outside}))

    if in_package:
        pe = pecheck.check(root)
        rows.append(_row("dlls", pe["ok"], {k: pe[k] for k in ("pe_files", "unresolved", "delay_load_missing",
                                                                  "non_x64", "errors")}))
    else:
        rows.append(_row("dlls", None, "묶음 폴더가 아님"))

    settings = config.load(work)
    mdir = Path(config.expand(settings["engines"]["ppocr"].get("models_dir") or ""))
    pins = config._model_pins(str(mdir))
    if pins:
        res = {n: (mdir / n).is_file() and package.sha256(mdir / n) == h for n, h in pins.items()}
        rows.append(_row("models", all(res.values()), res))
    else:
        rows.append(_row("models", None, f"models.lock.json 없음: {mdir}"))

    status = engines.check_all(settings)
    usable = [n for n in settings["engines"]["order"] if status.get(n, {}).get("usable")]
    rows.append(_row("engines", "ppocr" in usable if in_package else bool(usable),
                     {"usable": usable, "render_pdfium": status["render_pdfium"]["usable"]}))

    if not quick:
        pdf = config.APP / "bench" / "welfare-img2p.pdf"
        gt = config.APP / "bench" / "gt-img"
        if pdf.is_file() and "ppocr" in usable:
            from . import pipeline
            t0 = time.time()
            try:
                b = pipeline.bench(work, str(pdf), "1", "ppocr", None, 1, None, str(gt), None)
                t = b["total"]["ground_truth"]["ppocr"]
                rows.append(_row("ocr", t["cer"] < 0.2, {"page": "bench welfare-img2p p1 (사업안내 이미지 쪽)",
                                                        "cer": t["cer"], "number_recall": t["number_recall"],
                                                        "seconds": round(time.time() - t0, 1)}))
            except Exception as e:  # noqa: BLE001
                rows.append(_row("ocr", False, f"{type(e).__name__}: {e}"))
        else:
            rows.append(_row("ocr", None, "벤치 파일 또는 ppocr 엔진 없음"))

    failed = [r["check"] for r in rows if r["ok"] is False]
    return {"ok": not failed, "failed": failed, "package_root": str(root), "checks": rows}
