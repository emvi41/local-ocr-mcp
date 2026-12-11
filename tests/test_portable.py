"""Tests for the no-install package pieces that run anywhere: the build script (with made-up wheels, Python
and models), the SHA256SUMS check, the PP-OCR worker's word joining, the engine command line, path settings,
the bench line scoring and the degrade step.

Run: python -X utf8 -m unittest discover -s tests -v
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from ocrkit import config, engines, package, pipeline, ppocr_worker  # noqa: E402
import build_portable  # noqa: E402


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _wheel(dirpath: Path, name: str, version: str, tag: str, files: dict) -> Path:
    p = dirpath / f"{name}-{version}-{tag}.whl"
    with zipfile.ZipFile(p, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
        z.writestr(f"{name}-{version}.dist-info/METADATA", f"Name: {name}\nLicense-Expression: MIT\n")
        z.writestr(f"{name}-{version}.dist-info/licenses/LICENSE", "MIT text")
    return p


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        d = self.d = Path(self.td.name)
        (d / "wheels").mkdir()
        (d / "models").mkdir()
        (d / "vcrt").mkdir()
        _wheel(d / "wheels", "alpha", "1.0", "py3-none-any", {"alpha/__init__.py": "X = 1\n"})
        _wheel(d / "wheels", "beta_lib", "2.0", "cp314-cp314-win_amd64",
               {"beta_lib/__init__.py": "", "cv2/opencv_videoio_ffmpeg510_64.dll": "big",
                "rapidocr/models/x.onnx": "unused"})
        lines = [f"{n}=={v} --hash=sha256:{_sha(d / 'wheels' / f)}" for n, v, f in
                 (("alpha", "1.0", "alpha-1.0-py3-none-any.whl"),
                  ("beta-lib", "2.0", "beta_lib-2.0-cp314-cp314-win_amd64.whl"))]
        (d / "lock.txt").write_text("# test\n" + "\n".join(lines) + "\n")
        for n in ("det.onnx", "rec.onnx"):
            (d / "models" / n).write_bytes(n.encode() * 50)
        (d / "models.json").write_text(json.dumps({"models": [
            {"name": n, "kind": n[:3], "url": "https://example.invalid/" + n, "sha256": _sha(d / "models" / n)}
            for n in ("det.onnx", "rec.onnx")]}))
        with zipfile.ZipFile(d / "python-3.14.9-embed-amd64.zip", "w") as z:
            z.writestr("python.exe", "exe")
            z.writestr("python314._pth", "python314.zip\n.\n")
            z.writestr("python314.zip", "std")
            z.writestr("LICENSE.txt", "PSF")
            z.writestr("vcruntime140.dll", "shipped")
        (d / "vcrt" / "msvcp140.dll").write_text("msvcp")
        (d / "vcrt" / "vcruntime140.dll").write_text("other copy")

    def tearDown(self):
        self.td.cleanup()

    def args(self, **kw):
        d = self.d
        a = ["--python-zip", str(d / "python-3.14.9-embed-amd64.zip"), "--wheels", str(d / "wheels"),
             "--models", str(d / "models"), "--out", str(d / "out"), "--vcrt", str(d / "vcrt"),
             "--lock", str(d / "lock.txt"), "--models-spec", str(d / "models.json"), "--version", "9.9", "--zip"]
        return a

    def build(self):
        ap_ns = build_portable.argparse.Namespace(
            python_zip=str(self.d / "python-3.14.9-embed-amd64.zip"), wheels=str(self.d / "wheels"),
            models=str(self.d / "models"), out=str(self.d / "out"), vcrt=str(self.d / "vcrt"),
            lock=str(self.d / "lock.txt"), models_spec=str(self.d / "models.json"), version="9.9", zip=True)
        return build_portable.build(ap_ns)

    def test_layout_manifest_and_sums(self):
        res = self.build()
        root = Path(res["root"])
        pth = (root / "python" / "python314._pth").read_text()
        self.assertIn("Lib\\site-packages", pth)
        self.assertIn("..\\app", pth)
        self.assertIn("import site", pth)
        site = root / "python" / "Lib" / "site-packages"
        self.assertTrue((site / "alpha" / "__init__.py").is_file())
        self.assertFalse((site / "cv2" / "opencv_videoio_ffmpeg510_64.dll").exists())
        self.assertFalse((site / "rapidocr" / "models" / "x.onnx").exists())
        self.assertIn("opencv_videoio_ffmpeg", (site / "LOCAL-OCR-DROPPED.txt").read_text())
        # the runtime DLLs come as one set: msvcp140 added, Python's vcruntime140 replaced by the same set's
        self.assertEqual((root / "python" / "msvcp140.dll").read_text(), "msvcp")
        self.assertEqual((root / "python" / "vcruntime140.dll").read_text(), "other copy")
        rt = {r["file"]: r for r in json.loads((root / "MANIFEST.json").read_text())["msvc_runtime"]}
        self.assertIsNotNone(rt["vcruntime140.dll"]["replaced_sha256"])
        self.assertTrue((root / "LICENSES" / "msvc-runtime-NOTICE.txt").is_file())
        self.assertTrue((root / "app" / "ocr.py").is_file())
        self.assertTrue((root / "app" / "ocrkit" / "ppocr_worker.py").is_file())
        lock = json.loads((root / "models" / "models.lock.json").read_text())
        self.assertEqual(set(lock["files"]), {"det.onnx", "rec.onnx"})
        man = json.loads((root / "MANIFEST.json").read_text())
        self.assertEqual(man["python"]["version"], "3.14.9")
        self.assertEqual([w["file"] for w in man["wheels"]],
                         ["alpha-1.0-py3-none-any.whl", "beta_lib-2.0-cp314-cp314-win_amd64.whl"])
        self.assertTrue((root / "LICENSES" / "alpha-1.0" / "licenses" / "LICENSE").is_file())
        self.assertIn("Apache", (root / "LICENSES" / "models-NOTICE.txt").read_text())
        self.assertIn("python\\python.exe", (root / "ocr.cmd").read_text())
        self.assertTrue(Path(res["zip"]["path"]).is_file())
        # every file is listed and checks out; a changed or added file is caught
        v = package.verify(root)
        self.assertTrue(v["ok"], v)
        self.assertEqual(v["listed"], res["files"])
        (root / "app" / "ocr.py").write_text("tampered")
        (root / "app" / "extra.txt").write_text("new")
        v = package.verify(root)
        self.assertFalse(v["ok"])
        self.assertEqual(v["changed"], ["app/ocr.py"])
        self.assertEqual(v["extra"], ["app/extra.txt"])

    def test_refuses_changed_wheel(self):
        w = self.d / "wheels" / "alpha-1.0-py3-none-any.whl"
        with zipfile.ZipFile(w, "a") as z:
            z.writestr("alpha/evil.py", "")
        with self.assertRaisesRegex(build_portable.BuildError, "해시"):
            self.build()

    def test_refuses_unlisted_or_wrong_platform_wheel(self):
        _wheel(self.d / "wheels", "gamma", "1.0", "py3-none-any", {"g.py": ""})
        with self.assertRaisesRegex(build_portable.BuildError, "잠금 목록에 없는"):
            self.build()
        (self.d / "wheels" / "gamma-1.0-py3-none-any.whl").unlink()
        _wheel(self.d / "wheels", "delta", "1.0", "cp314-cp314-manylinux_2_28_x86_64", {"d.py": ""})
        with self.assertRaisesRegex(build_portable.BuildError, "윈도우"):
            self.build()

    def test_refuses_changed_model(self):
        (self.d / "models" / "rec.onnx").write_bytes(b"other")
        with self.assertRaisesRegex(build_portable.BuildError, "모델 해시"):
            self.build()

    def test_refuses_non_embeddable_python(self):
        with zipfile.ZipFile(self.d / "python-3.14.9-embed-amd64.zip", "w") as z:
            z.writestr("python.exe", "exe")
        with self.assertRaisesRegex(build_portable.BuildError, "임베디드"):
            self.build()

    def test_requirements_lock_is_pinned(self):
        lock = build_portable.read_lock(ROOT / "portable" / "requirements-win64.txt")
        self.assertIn("rapidocr", lock)
        self.assertIn("onnxruntime", lock)
        spec = json.loads((ROOT / "portable" / "models.json").read_text(encoding="utf-8"))
        names = {m["name"] for m in spec["models"]}
        self.assertIn(config.DEFAULT["engines"]["ppocr"]["rec"], names)
        self.assertIn(config.DEFAULT["engines"]["ppocr"]["det"], names)
        self.assertIn(config.DEFAULT["engines"]["ppocr_num"]["rec"], names)
        for m in spec["models"]:
            self.assertRegex(m["sha256"], r"^[0-9a-f]{64}$")


class WorkerTests(unittest.TestCase):
    def box(self, x0, x1):
        return [[x0, 0], [x1, 0], [x1, 10], [x0, 10]]

    def test_regroup_joins_characters_into_words(self):
        parts = [{"text": c, "score": s, "box": self.box(i * 10, i * 10 + 9)}
                 for i, (c, s) in enumerate(zip("월1,000원", [0.9, 0.99, 0.8, 0.99, 0.99, 0.99, 0.95]))]
        out = ppocr_worker.regroup("월 1,000원", parts)
        self.assertEqual([w["text"] for w in out], ["월", "1,000원"])
        self.assertEqual(out[1]["score"], 0.8)
        self.assertEqual(out[1]["box"][0], [10, 0])
        self.assertEqual(out[1]["box"][2], [69, 10])

    def test_regroup_leaves_mismatch_alone(self):
        parts = [{"text": "ab", "score": 1, "box": self.box(0, 9)}]
        self.assertIs(ppocr_worker.regroup("x y", parts), parts)

    def test_worker_refuses_missing_models(self):
        with self.assertRaises(SystemExit):
            ppocr_worker.build({"det": "/nonexistent/det.onnx", "rec": "/nonexistent/rec.onnx"})
        with self.assertRaises(SystemExit):
            ppocr_worker.build({})

    def test_parse_uses_word_boxes(self):
        ans = {"code": 100, "data": [{"box": self.box(0, 100), "score": 0.9, "text": "a b",
                                      "words": [{"text": "a", "score": 0.9, "box": self.box(0, 10)},
                                                {"text": "b", "score": 0.7, "box": self.box(50, 60)}]}]}
        words = engines.parse_rapidocr(ans)
        self.assertEqual([(w["text"], w["bbox"][0], w["line"]) for w in words], [("a", 0, 0), ("b", 50, 0)])


class PpocrEngineTests(unittest.TestCase):
    def test_argv_uses_models_dir_and_package_python(self):
        cfg = dict(config.DEFAULT["engines"]["ppocr"], models_dir="{root}/models", threads=4)
        e = engines.Ppocr(cfg, config.DEFAULT)
        argv = e._argv()
        self.assertEqual(argv[0], config.python_exe())
        self.assertTrue(argv[3].endswith("ppocr_worker.py"))
        self.assertIn(f"--det={Path(str(config.ROOT)) / 'models' / 'ch_PP-OCRv5_det_mobile.onnx'}", argv)
        self.assertIn(f"--rec={Path(str(config.ROOT)) / 'models' / 'korean_PP-OCRv5_rec_mobile.onnx'}", argv)
        self.assertIn("--threads=4", argv)
        self.assertNotIn("--keys=", " ".join(argv))

    def test_expand(self):
        self.assertEqual(config.expand("{root}/m"), f"{config.ROOT}/m")
        self.assertEqual(config.expand("{app}"), str(config.APP))
        self.assertEqual(config.expand(""), "")

    def test_model_pins_from_lock(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "models.lock.json").write_text(json.dumps(
                {"files": {"a.onnx": {"sha256": "1" * 64}, "b.onnx": "2" * 64}}))
            self.assertEqual(config._model_pins(td), {"a.onnx": "1" * 64, "b.onnx": "2" * 64})


class BenchScoreTests(unittest.TestCase):
    def test_substring_distance(self):
        self.assertEqual(pipeline._substr_distance("기준중위소득", "가구원수기준중위소득30%"), 0)
        self.assertEqual(pipeline._substr_distance("기준중위소득", "기준증위소득"), 1)

    def test_score_lines_counts_missing_and_merged(self):
        words = [{"text": "생계급여 기준", "bbox": [0, 0, 10, 10], "line": 0},
                 {"text": "주거급여", "bbox": [20, 0, 30, 10], "line": 0}]  # two printed lines OCR'd as one
        r = pipeline.score_lines(["생계급여 기준", "주거급여", "교육급여"], words)
        self.assertEqual(r["chars"], 6 + 4 + 4)
        self.assertEqual(r["errors"], 4)  # 교육급여 missing entirely
        self.assertEqual(r["worst"][0]["line"], "교육급여")

    def test_norm_unifies_quotes_and_spaces(self):
        self.assertEqual(pipeline._norm("“가” – ‘나’ ·"), pipeline._norm('"가" - \'나\' ·'))


@unittest.skipUnless(importlib.util.find_spec("numpy") and importlib.util.find_spec("PIL"), "numpy·Pillow 없음")
class DegradeTests(unittest.TestCase):
    def test_degrade_is_deterministic_and_changes_the_image(self):
        from PIL import Image
        from ocrkit import images
        with tempfile.TemporaryDirectory() as td:
            a, b = Path(td, "a.png"), Path(td, "b.png")
            im = Image.new("L", (200, 80), 255)
            for x in range(20, 180):
                for y in range(30, 50):
                    if (x // 10) % 2:
                        im.putpixel((x, y), 0)
            im.save(a)
            im.save(b)
            orig = a.read_bytes()
            images.degrade(a, "all")
            images.degrade(b, "all")
            self.assertEqual(a.read_bytes(), b.read_bytes())
            self.assertNotEqual(a.read_bytes(), orig)
            with self.assertRaises(ValueError):
                images.degrade(a, "sepia")


if __name__ == "__main__":
    unittest.main()


def make_pe(path: Path, dlls: list[str], machine: int = 0x8664) -> None:
    """A minimal PE32+ with one section holding an import directory that names the given DLLs."""
    import struct
    sec_va, sec_raw = 0x1000, 0x200
    descs = b""
    names = b""
    name_base = sec_va + 20 * (len(dlls) + 1)
    for d in dlls:
        descs += struct.pack("<IIIII", 0, 0, 0, name_base + len(names), 0)
        names += d.encode() + b"\0"
    body = descs + b"\0" * 20 + names
    dos = b"MZ" + b"\0" * 58 + struct.pack("<I", 0x40)
    coff = struct.pack("<HHIIIHH", machine, 1, 0, 0, 0, 240, 0x22)
    opt = bytearray(240)
    struct.pack_into("<H", opt, 0, 0x20B)
    struct.pack_into("<I", opt, 108, 16)
    struct.pack_into("<II", opt, 112 + 8, sec_va, len(descs) + 20)
    sec = b".idata\0\0" + struct.pack("<IIII", len(body), sec_va, len(body), sec_raw) + b"\0" * 16
    head = dos + b"PE\0\0" + coff + bytes(opt) + sec
    path.write_bytes(head + b"\0" * (sec_raw - len(head)) + body)


class PeCheckTests(unittest.TestCase):
    def test_imports_resolve_in_package_or_system(self):
        from ocrkit import pecheck
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            caps = root / "python" / "Lib" / "site-packages" / "mod"
            caps.mkdir(parents=True)
            make_pe(caps / "core.dll", ["KERNEL32.dll", "MSVCP140.dll", "api-ms-win-crt-heap-l1-1-0.dll",
                                        "helper.dll"])
            make_pe(caps / "helper.dll", ["KERNEL32.dll"])
            self.assertEqual(pecheck.imports(caps / "core.dll")["imports"][1], "MSVCP140.dll")
            r = pecheck.check(root)
            self.assertFalse(r["ok"])
            self.assertEqual([u["needs"] for u in r["unresolved"]], ["MSVCP140.dll"])
            make_pe(root / "python" / "msvcp140.dll", ["KERNEL32.dll"])  # app-local runtime next to python.exe
            r = pecheck.check(root)
            self.assertTrue(r["ok"], r)
            make_pe(caps / "x86.dll", ["KERNEL32.dll"], machine=0x14C)
            self.assertEqual(pecheck.check(root)["non_x64"], ["python/Lib/site-packages/mod/x86.dll"])


class NoNetworkWorkerTests(unittest.TestCase):
    def test_worker_switches_off_socket(self):
        import subprocess
        code = ("import sys, socket; sys.path.insert(0, %r); from ocrkit import ppocr_worker; "
                "ppocr_worker._no_network()\n"
                "try:\n socket.create_connection(('127.0.0.1', 9))\nexcept OSError as e:\n print('blocked', e)\n"
                "s = socket.socket()\ntry:\n s.connect(('127.0.0.1', 9))\nexcept OSError as e:\n print('blocked2')\n"
                % str(ROOT))
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60).stdout
        self.assertIn("blocked", out)
        self.assertIn("blocked2", out)


class DoctorTests(unittest.TestCase):
    def test_quick_doctor_outside_package(self):
        from ocrkit import doctor
        with tempfile.TemporaryDirectory() as td:
            r = doctor.run(td, quick=True)
        checks = {c["check"]: c for c in r["checks"]}
        want = {"files", "python", "libs", "dlls", "models", "engines"}
        if sys.platform == "win32":
            want.add("vc_runtime")  # only Windows can list the DLLs a process loaded
            self.assertNotIn("error", checks["vc_runtime"]["detail"]["loaded"])
        self.assertEqual(set(checks), want)
        self.assertIsNone(checks["files"]["ok"])  # dev folder: no SHA256SUMS.txt
