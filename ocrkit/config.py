"""Settings in <work>/ocr-config.json, and the hash check of every external program and model.

An engine or renderer that names program or model files is used only when each file's SHA-256 matches
the value pinned in the settings. `engines pin` records the current hashes; that is the step a person
takes after the security team has approved the files placed on the PC. Files with no pinned hash are
'unverified' and are not used unless allow_unverified is true (meant for a development PC).
"""
from __future__ import annotations

import copy
import os
import shutil
import sys
from pathlib import Path

from . import store

APP = Path(__file__).resolve().parents[1]           # folder of ocr.py (app\ in the portable package)
ROOT = APP.parent if APP.name == "app" else APP      # package root: python\, models\, app\
MODELS_LOCK = "models.lock.json"                     # written by the package build: file -> sha256


def expand(s: str) -> str:
    """{root} and {app} in a path setting: the package can sit in any folder."""
    return str(s).replace("{root}", str(ROOT)).replace("{app}", str(APP)) if s else s


def python_exe() -> str:
    """The Python running this program (the package's python.exe); pythonw is not used for workers."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        exe = exe.with_name("python.exe")
    return str(exe)


def _model_pins(models_dir: str) -> dict:
    r"""Hashes the package build recorded for its model files (models\models.lock.json). They are the files
    the security team approved with the package's SHA256SUMS.txt; a changed file fails the check."""
    lock = store.read_json(Path(expand(models_dir)) / MODELS_LOCK, {}) or {}
    return {k: v["sha256"] if isinstance(v, dict) else v for k, v in (lock.get("files") or lock).items()
            if isinstance(v, (str, dict))}

DEFAULT = {
    "allow_unverified": False,
    "lang": "kor+eng",
    "dpi": 300,
    "engines": {
        "primary": "auto",            # auto: first available of the order below
        "secondary": "auto",          # auto: next available one, used for the two-engine number check
        "order": ["ppocr", "tesseract", "winocr", "ppocr_num", "rapidocr"],
        # PP-OCRv5 Korean (ONNX) in the portable package; models_dir may use {root}
        # check_rec: the second reader of the number check, run on the lines the first reading found (no
        # second detection: both readers used the same detector anyway). Used only while ppocr_num is usable
        # with the same models folder and the same rec file, so the file is the hash-checked one.
        # det_side > 0 detects on the page scaled to that longer side; lines are still read from the
        # full-resolution image
        "ppocr": {"models_dir": "{root}/models", "det": "ch_PP-OCRv5_det_mobile.onnx",
                  "rec": "korean_PP-OCRv5_rec_mobile.onnx", "keys": "", "threads": 0, "max_side": 4000,
                  "check_rec": "korean_PP-OCRv4_rec_mobile.onnx", "check_keys": "", "det_side": 0,
                  "files": {}},
        # second reader for the two-engine number check: another Korean model (PP-OCRv4, trained separately)
        # reads the same page. The Chinese server model that was here read 29-60% of the numbers on Korean pages
        # (CI bench 2026-12-11), so its disagreements said nothing about the page
        "ppocr_num": {"models_dir": "{root}/models", "det": "ch_PP-OCRv5_det_mobile.onnx",
                      "rec": "korean_PP-OCRv4_rec_mobile.onnx", "keys": "", "threads": 0, "max_side": 4000,
                      "files": {}},
        "tesseract": {"exe": "", "tessdata_dir": "", "langs": "kor+eng", "oem": 1, "psm": 6,
                      "files": {}},  # {"exe": sha256, "kor.traineddata": sha256, ...}
        "rapidocr": {"command": [], "models_dir": "", "det": "", "cls": "", "rec": "", "keys": "",
                     "extra_args": ["--ensureAscii=1", "--doAngle=0"], "files": {}},
        "winocr": {"powershell": "", "lang": "ko"},
    },
    "render": {
        "order": ["pdfium", "winpdf", "command", "embedded"],
        "command": {"argv": [], "files": {}},  # e.g. ["C:\\ocr\\mutool.exe","draw","-r","{dpi}","-o","{out}","{pdf}","{page}"]
    },
    "limits": {"max_pixels": 40_000_000, "timeout_s": 180},
    # pages read at the same time, each by its own engine process: "auto" = half the logical processors,
    # at most 4; ONNX threads per process are then split between them
    "parallel": {"workers": "auto"},
    "gates": {
        "word_low_conf": 0.80,          # a word below this confidence is a low-confidence word
        "max_low_share": 0.15,          # page fails when more than this share of its OCR words is low
        "number_min_conf": 0.90,        # every number below this confidence fails the page
        "require_two_engines": True,    # numbers count only when two engines read the same value
        "separator_from_primary": True, # same digits, only a point/comma/leading zero differs: the check model
                                        # confirms the digits, the point rests on the first reading
        "zero_bullet_ok": True,         # a '0' only the check model read where a bullet (○) stands is ignored
        "confirmed_low_conf_ok": True,  # a low-confidence number both models read the same does not fail
        "check_coverage": True,         # dark marks shaped like text that no word box covers fail the page
        "check_tables": True,
        "check_toc": True,
        "margin_vertical_ratio": 1.5,   # upright text (height >= this x width) outside the body column is
                                        # margin furniture: kept, but not judged (0 turns this off)
    },
}


def path(work) -> Path:
    return Path(work) / "ocr-config.json"


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(work) -> dict:
    cfg = _merge(DEFAULT, store.read_json(path(work), {}))
    for name in ("ppocr", "ppocr_num"):
        e = cfg["engines"].get(name) or {}
        if not e.get("files") and e.get("models_dir"):
            lock = _model_pins(e["models_dir"])
            e["files"] = {k: lock[e[k]] for k in ("det", "rec", "keys") if e.get(k) and e[k] in lock}
    return cfg


def init(work, overrides: dict | None = None) -> dict:
    """Create the settings file (keeps every value already there)."""
    current = store.read_json(path(work), {})
    merged = _merge(_merge(DEFAULT, current), overrides or {})
    store.write_json(path(work), merged)
    return {"path": str(path(work)), "settings": merged}


def set_value(work, dotted: str, value) -> dict:
    current = store.read_json(path(work), {}) or copy.deepcopy(DEFAULT)
    node = current
    keys = dotted.split(".")
    for k in keys[:-1]:
        node = node.setdefault(k, {})
    node[keys[-1]] = value
    store.write_json(path(work), current)
    return {"set": dotted, "value": value}


def engine_files(name: str, ecfg: dict) -> dict[str, str]:
    """Files an engine depends on: label -> path."""
    files = {}
    if name == "tesseract":
        if ecfg.get("exe"):
            files["exe"] = ecfg["exe"]
        td = ecfg.get("tessdata_dir")
        if td:
            for lang in str(ecfg.get("langs", "")).split("+"):
                if lang:
                    files[f"{lang}.traineddata"] = str(Path(td) / f"{lang}.traineddata")
            tsv = Path(td) / "configs" / "tsv"
            if tsv.exists():
                files["configs/tsv"] = str(tsv)
    elif name in ("ppocr", "ppocr_num"):
        md = expand(ecfg.get("models_dir") or "")
        for key in ("det", "rec", "keys"):
            if md and ecfg.get(key):
                files[key] = str(Path(md) / ecfg[key])
    elif name == "rapidocr":
        cmd = ecfg.get("command") or []
        if cmd:
            files["exe"] = cmd[0]
            for extra in cmd[1:]:
                if Path(extra).suffix.lower() in (".py", ".exe", ".dll") and Path(extra).exists():
                    files[Path(extra).name] = extra
        md = ecfg.get("models_dir")
        for key in ("det", "cls", "rec", "keys"):
            if md and ecfg.get(key):
                files[key] = str(Path(md) / ecfg[key])
    elif name == "command":
        argv = ecfg.get("argv") or []
        if argv:
            files["exe"] = argv[0]
    return files


def which(exe: str) -> str | None:
    if not exe:
        return None
    if os.path.sep in exe or (os.altsep and os.altsep in exe) or Path(exe).exists():
        return str(Path(exe)) if Path(exe).exists() else None
    return shutil.which(exe)


def verify(files: dict[str, str], pinned: dict[str, str], allow_unverified: bool) -> dict:
    """Check each file exists and matches its pinned SHA-256."""
    rows, state = [], "verified"
    for label, p in files.items():
        real = which(p) if label == "exe" else (p if Path(p).exists() else None)
        if not real:
            rows.append({"file": label, "path": p, "state": "missing"})
            state = "missing"
            continue
        digest = store.sha256_file(real)
        want = (pinned or {}).get(label)
        if want is None:
            st = "unverified"
            if state == "verified":
                state = "unverified"
        elif want.lower() == digest:
            st = "verified"
        else:
            st = "mismatch"
            state = "mismatch"
        rows.append({"file": label, "path": str(real), "sha256": digest, "pinned": want, "state": st})
    usable = state == "verified" or (state == "unverified" and allow_unverified)
    return {"state": state, "usable": usable and bool(files), "files": rows}


def pin(work, name: str) -> dict:
    """Record the current SHA-256 of an engine's (or the render command's) files as approved."""
    cfg = load(work)
    if name == "command":
        ecfg = cfg["render"]["command"]
    else:
        ecfg = cfg["engines"].get(name)
        if ecfg is None:
            raise ValueError(f"알 수 없는 엔진: {name}")
    files = engine_files(name, ecfg)
    if not files:
        raise ValueError(f"{name}: 설정에 파일 경로가 없습니다")
    pinned = {}
    for label, p in files.items():
        real = which(p) if label == "exe" else p
        if not real or not Path(real).exists():
            raise ValueError(f"{name}: 파일이 없습니다: {p}")
        pinned[label] = store.sha256_file(real)
    current = store.read_json(path(work), {}) or copy.deepcopy(DEFAULT)
    if name == "command":
        current.setdefault("render", {}).setdefault("command", {})["files"] = pinned
    else:
        current.setdefault("engines", {}).setdefault(name, {})["files"] = pinned
    store.write_json(path(work), current)
    return {"engine": name, "pinned": pinned}
