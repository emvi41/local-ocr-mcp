r"""Build the Windows x64 no-install package (a folder, and a zip of it) from files already downloaded.

Nothing is downloaded here: the CI workflow (.github/workflows/portable.yml) fetches the Python embeddable zip,
the wheels in portable/requirements-win64.txt (pip --require-hashes) and the models in portable/models.json,
then runs this script. Every wheel and model is checked against its pinned SHA256 before it is used.

    python tools/build_portable.py --python-zip python-3.14.x-embed-amd64.zip --wheels wheels/ \
        --models models/ [--vcrt C:\Windows\System32] --out build/ [--zip] [--version 0.2.0]

Layout of build/local-ocr/:
    python\        Python embeddable + Lib\site-packages (wheels unpacked; no pip, no installer)
    app\           ocr.py, ocrkit\, schema\, skills\, vendor\py\, docs\, README.md
    models\        ONNX models + models.lock.json (name -> sha256)
    LICENSES\      licence files of Python, every wheel, the models
    ocr.cmd        python\python.exe -X utf8 app\ocr.py %*
    MANIFEST.json  versions, sources and hashes of everything that went in
    SHA256SUMS.txt one line per file (checked by:  ocr.cmd --work W package verify)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from ocrkit import __version__, package  # noqa: E402

APP_FILES = ["ocr.py", "README.md", "ocrkit/*.py", "ocrkit/*.ps1", "schema/*.json", "schema/examples/*.json", "skills/**/*.md",
             "vendor/py/**/*", "vendor/*.md", "docs/*.md",
             "bench/*.pdf", "bench/**/*.pdf", "bench/**/*.txt", "bench/**/*.json"]
# Dropped from the wheels: not used by OCR, and the FFmpeg build is LGPL with its own obligations.
# rapidocr's own bundled models (PP-OCRv6 small, no Korean) are never used: the package's models\ are.
DROP = [re.compile(r"opencv_videoio_ffmpeg.*\.dll$", re.I), re.compile(r"^rapidocr/models/.*\.onnx$")]
VCRT = ["msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll",
        "vcruntime140.dll", "vcruntime140_1.dll",
        "concrt140.dll"]
LICENSE_NAME = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE|AUTHORS)(\..*)?$", re.I)


class BuildError(RuntimeError):
    pass


def read_lock(path: Path) -> dict[str, str]:
    """portable/requirements-win64.txt -> {normalised name: sha256}."""
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z0-9_.\-]+)==(\S+)\s+--hash=sha256:([0-9a-f]{64})", line.strip())
        if m:
            out[_norm(m.group(1))] = {"version": m.group(2), "sha256": m.group(3)}
    return out


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def check_wheels(wheels: Path, lock: dict) -> list[dict]:
    found = {}
    for w in sorted(wheels.glob("*.whl")):
        name, version = w.name.split("-")[:2]
        tags = w.name[:-4].split("-")[-1]
        if not (tags == "any" or tags.endswith("win_amd64")):
            raise BuildError(f"윈도우 x64용이 아닌 휠: {w.name}")
        key = _norm(name)
        if key not in lock:
            raise BuildError(f"잠금 목록에 없는 휠: {w.name}")
        h = package.sha256(w)
        if h != lock[key]["sha256"] or version != lock[key]["version"]:
            raise BuildError(f"휠 해시/버전 불일치: {w.name}")
        found[key] = {"file": w.name, "version": version, "sha256": h, "bytes": w.stat().st_size}
    missing = sorted(set(lock) - set(found))
    if missing:
        raise BuildError(f"잠금 목록의 휠이 없음: {missing}")
    return [found[k] for k in sorted(found)]


def check_models(models: Path, spec: dict) -> list[dict]:
    out = []
    for m in spec["models"]:
        p = models / m["name"]
        if not p.is_file():
            raise BuildError(f"모델 없음: {p}")
        h = package.sha256(p)
        if h != m["sha256"]:
            raise BuildError(f"모델 해시 불일치: {m['name']} {h}")
        out.append({"name": m["name"], "kind": m["kind"], "url": m["url"], "sha256": h,
                    "bytes": p.stat().st_size})
    return out


def unpack_python(zip_path: Path, dest: Path) -> dict:
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(dest)
    pth = sorted(dest.glob("python3*._pth"))
    if len(pth) != 1:
        raise BuildError(f"임베디드 파이썬이 아님(._pth {len(pth)}개): {zip_path.name}")
    stdzip = sorted(p.name for p in dest.glob("python3*.zip"))
    # ..\app lets "import ocrkit" work from any folder; import site turns on Lib\site-packages
    pth[0].write_text("\n".join([*stdzip, ".", r"Lib\site-packages", r"..\app", "import site", ""]),
                      encoding="ascii", newline="\r\n")
    m = re.search(r"python-(\d+\.\d+\.\d+)", zip_path.name)
    return {"file": zip_path.name, "version": m.group(1) if m else "", "sha256": package.sha256(zip_path),
            "pth": pth[0].name}


def unpack_wheels(wheels: Path, site: Path) -> list[str]:
    dropped = []
    site.mkdir(parents=True, exist_ok=True)
    for w in sorted(wheels.glob("*.whl")):
        with zipfile.ZipFile(w) as z:
            for info in z.infolist():
                name = info.filename
                if name.endswith("/") or ".." in Path(name).parts or name.startswith("/"):
                    continue
                if any(rx.search(name) for rx in DROP):
                    dropped.append(name)
                    continue
                target = site / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    # a wheel's RECORD lists files we dropped; say so next to it rather than leave a silent mismatch
    if dropped:
        (site / "LOCAL-OCR-DROPPED.txt").write_text(
            "Removed from the wheels by the local-ocr package build (not used by OCR):\n"
            + "\n".join(dropped) + "\n", encoding="utf-8", newline="\n")
    return dropped


def copy_vcrt(src: Path | None, pydir: Path) -> list[dict]:
    """onnxruntime.dll and pyclipper need msvcp140.dll / msvcp140_1.dll, which neither the embeddable Python
    nor Windows itself ships (they come from the Visual C++ Redistributable). Copy one coherent set from the
    Visual Studio redist folder next to python.exe (app-local deployment). The vcruntime140*.dll Python ships
    are replaced by the same set, so msvcp and vcruntime are of one version (newer runtimes run older code)."""
    out = []
    if not src:
        return out
    for n in VCRT:
        s = src / n
        if not s.is_file():
            continue
        t = pydir / n
        old = package.sha256(t) if t.exists() else None
        shutil.copy2(s, t)
        out.append({"file": n, "sha256": package.sha256(t), "replaced_sha256": old, "from": str(src)})
    return out


def copy_app(dest: Path) -> int:
    n = 0
    for pat in APP_FILES:
        for p in sorted(HERE.glob(pat)):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc",):
                t = dest / p.relative_to(HERE)
                t.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, t)
                n += 1
    return n


def collect_licenses(root: Path, site: Path, pydir: Path, models: list[dict]) -> list[str]:
    lic = root / "LICENSES"
    lic.mkdir(exist_ok=True)
    out = []
    if (pydir / "LICENSE.txt").is_file():
        shutil.copy2(pydir / "LICENSE.txt", lic / "python-LICENSE.txt")
        out.append("python")
    for info in sorted(site.glob("*.dist-info")):
        dist = info.name[: -len(".dist-info")]
        files = [p for p in info.rglob("*") if p.is_file() and (LICENSE_NAME.match(p.name)
                                                                  or "licenses" in p.parts)]
        meta = info / "METADATA"
        lic_line = ""
        if meta.is_file():
            for line in meta.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith(("License-Expression:", "License:")):
                    lic_line = line.split(":", 1)[1].strip()
                    break
        d = lic / dist
        d.mkdir(exist_ok=True)
        for f in files:
            t = d / f.relative_to(info)
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, t)
        (d / "LICENSE-SUMMARY.txt").write_text(f"{dist}\nMETADATA license: {lic_line or '(not stated)'}\n"
                                               f"licence files copied: {len(files)}\n", encoding="utf-8")
        out.append(dist)
    (lic / "models-NOTICE.txt").write_text(
        "PP-OCRv5 detection/recognition models: PaddlePaddle PaddleOCR, Apache License 2.0,\n"
        "converted to ONNX and published by RapidAI (RapidOCR). Files and SHA256:\n"
        + "".join(f"  {m['name']}  {m['sha256']}\n    from {m['url']}\n" for m in models)
        + "Apache License 2.0: https://www.apache.org/licenses/LICENSE-2.0\n", encoding="utf-8")
    if (pydir / "msvcp140.dll").exists():
        (lic / "msvc-runtime-NOTICE.txt").write_text(
            "python\\msvcp140*.dll, vcruntime140*.dll, concrt140.dll: Microsoft Visual C++ runtime, copied from the\n"
            "Visual Studio redist folder (VC\\Redist\\MSVC\\<version>\\x64\\Microsoft.VC14x.CRT) for app-local\n"
            "deployment, as the Visual Studio licence terms allow for Distributable Code. Hashes: MANIFEST.json\n"
            "msvc_runtime.\n", encoding="utf-8")
        out.append("msvc-runtime")
    vendored = HERE / "vendor" / "py" / "LICENSES"
    if vendored.is_dir():
        shutil.copytree(vendored, lic / "vendor-py", dirs_exist_ok=True)
    return out


def tree_size(root: Path) -> int:
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def build(ns) -> dict:
    out = Path(ns.out).resolve()
    root = out / "local-ocr"
    if root.exists() and any(root.iterdir()):
        raise BuildError(f"출력 폴더가 비어 있지 않음: {root}")
    lock = read_lock(Path(ns.lock))
    spec = json.loads(Path(ns.models_spec).read_text(encoding="utf-8"))
    wheels = check_wheels(Path(ns.wheels), lock)
    models = check_models(Path(ns.models), spec)

    pydir = root / "python"
    py = unpack_python(Path(ns.python_zip), pydir)
    site = pydir / "Lib" / "site-packages"
    dropped = unpack_wheels(Path(ns.wheels), site)
    vcrt = copy_vcrt(Path(ns.vcrt) if ns.vcrt else None, pydir)
    app_n = copy_app(root / "app")

    mdir = root / "models"
    mdir.mkdir(parents=True)
    for m in models:
        shutil.copy2(Path(ns.models) / m["name"], mdir / m["name"])
    (mdir / "models.lock.json").write_text(json.dumps(
        {"files": {m["name"]: {"sha256": m["sha256"], "kind": m["kind"], "url": m["url"]} for m in models}},
        ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    licenses = collect_licenses(root, site, pydir, models)

    (root / "ocr.cmd").write_text(
        '@echo off\r\nrem local-ocr: python\\python.exe -X utf8 app\\ocr.py <args>\r\n'
        '"%~dp0python\\python.exe" -X utf8 "%~dp0app\\ocr.py" %*\r\n', encoding="ascii", newline="")

    manifest = {
        "package": "local-ocr", "version": ns.version or __version__, "platform": "win_amd64",
        "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "python": py, "wheels": wheels, "dropped_from_wheels": dropped, "msvc_runtime": vcrt,
        "models": models, "app_files": app_n, "licenses": licenses,
        "network": "none: the package never downloads (models and dictionaries are read from models\\)",
    }
    (root / "MANIFEST.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n",
                                        encoding="utf-8")
    nfiles = package.write_sums(root)
    result = {"root": str(root), "files": nfiles, "bytes": tree_size(root), "manifest": manifest}
    if ns.zip:
        zp = out / f"local-ocr-{manifest['version']}-win-x64.zip"
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for p in sorted(root.rglob("*")):
                if p.is_file():
                    z.write(p, p.relative_to(out).as_posix())
        result["zip"] = {"path": str(zp), "bytes": zp.stat().st_size, "sha256": package.sha256(zp)}
        (out / (zp.name + ".sha256")).write_text(f"{result['zip']['sha256']}  {zp.name}\n", encoding="ascii")
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--python-zip", required=True)
    ap.add_argument("--wheels", required=True)
    ap.add_argument("--models", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--vcrt", default="", help="MSVC runtime DLL 폴더(빌드 PC의 System32)")
    ap.add_argument("--lock", default=str(HERE / "portable" / "requirements-win64.txt"))
    ap.add_argument("--models-spec", default=str(HERE / "portable" / "models.json"))
    ap.add_argument("--version", default="")
    ap.add_argument("--zip", action="store_true")
    ns = ap.parse_args(argv)
    try:
        res = build(ns)
    except BuildError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 2
    short = {k: v for k, v in res.items() if k != "manifest"}
    print(json.dumps({"ok": True, **short}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
