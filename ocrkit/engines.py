"""OCR engine adapters. Each turns one image file into words with pixel boxes and, where the engine gives
one, a confidence from 0 to 1.

  tesseract  external tesseract(.exe), TSV output (word confidence)
  rapidocr   external RapidOCR-json(.exe) speaking JSON lines on stdin/stdout (line confidence)
  winocr     Windows.Media.Ocr through Windows PowerShell 5.1 (no confidence values)

Programs are started directly (no shell) with fixed arguments. Nothing is downloaded.
"""
from __future__ import annotations

import base64
import json
import os
import queue
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import config, images

PS1 = Path(__file__).with_name("winrt.ps1")


class EngineError(RuntimeError):
    pass


def _words_to_lines(words: list[dict]) -> list[dict]:
    lines: dict = {}
    for i, w in enumerate(words):
        lines.setdefault(w["line"], []).append(i)
    out = []
    for key, idx in lines.items():
        ws = [words[i] for i in idx]
        confs = [w["conf"] for w in ws if w.get("conf") is not None]
        out.append({"line": key, "text": " ".join(w["text"] for w in ws),
                    "bbox": [min(w["bbox"][0] for w in ws), min(w["bbox"][1] for w in ws),
                             max(w["bbox"][2] for w in ws), max(w["bbox"][3] for w in ws)],
                    "conf": round(sum(confs) / len(confs), 4) if confs else None, "words": idx})
    return out


# ---------------------------------------------------------------- Tesseract

class Tesseract:
    name = "tesseract"

    def __init__(self, cfg: dict, settings: dict):
        self.cfg = cfg
        self.settings = settings
        self.exe = config.which(cfg.get("exe") or "tesseract")
        self._version = None

    def available(self) -> dict:
        if not self.exe:
            return {"available": False, "reason": "tesseract 실행 파일 없음(설정 engines.tesseract.exe)"}
        try:
            out = subprocess.run([self.exe, "--version"], capture_output=True, timeout=30)
            first = (out.stdout or out.stderr).decode("utf-8", "replace").splitlines()[0]
            self._version = first.strip()
            args = [self.exe, "--list-langs"]
            if self.cfg.get("tessdata_dir"):
                args[1:1] = ["--tessdata-dir", self.cfg["tessdata_dir"]]
            langs = subprocess.run(args, capture_output=True, timeout=30).stdout.decode("utf-8", "replace").split()
            need = [x for x in str(self.cfg.get("langs", "kor+eng")).split("+") if x]
            missing = [x for x in need if x not in langs]
            if missing:
                return {"available": False, "version": self._version, "reason": f"언어 모델 없음: {missing}"}
            return {"available": True, "version": self._version, "langs": need}
        except (OSError, subprocess.SubprocessError, IndexError) as e:
            return {"available": False, "reason": f"{type(e).__name__}: {e}"}

    def version(self) -> str:
        if self._version is None:
            self.available()
        return self._version or "tesseract"

    def recognize(self, image_path: str, dpi: int) -> dict:
        args = [self.exe, str(image_path), "stdout"]
        if self.cfg.get("tessdata_dir"):
            args += ["--tessdata-dir", self.cfg["tessdata_dir"]]
        args += ["-l", self.cfg.get("langs", "kor+eng"), "--oem", str(self.cfg.get("oem", 1)),
                 "--psm", str(self.cfg.get("psm", 6)), "--dpi", str(int(dpi)), "tsv"]
        t = time.time()
        env = dict(os.environ, OMP_THREAD_LIMIT=str(self.cfg.get("threads", 1)))
        try:
            out = subprocess.run(args, capture_output=True, timeout=self.settings["limits"]["timeout_s"], env=env)
        except subprocess.TimeoutExpired as e:
            raise EngineError(f"tesseract 시간 초과({e.timeout}s)") from e
        if out.returncode != 0:
            raise EngineError(f"tesseract 종료 코드 {out.returncode}: {out.stderr.decode('utf-8', 'replace')[-300:]}")
        words = parse_tesseract_tsv(out.stdout.decode("utf-8", "replace"))
        return {"engine": self.name, "version": self.version(), "words": words, "lines": _words_to_lines(words),
                "seconds": round(time.time() - t, 2)}


def parse_tesseract_tsv(tsv: str) -> list[dict]:
    words = []
    rows = tsv.splitlines()
    if not rows:
        return words
    head = rows[0].split("\t")
    col = {k: i for i, k in enumerate(head)}
    for r in rows[1:]:
        f = r.split("\t")
        if len(f) < len(head) or f[col["level"]] != "5":
            continue
        text = f[col["text"]].strip()
        if not text:
            continue
        conf = float(f[col["conf"]])
        x, y, w, h = (int(f[col[k]]) for k in ("left", "top", "width", "height"))
        line = f"{f[col['block_num']]}.{f[col['par_num']]}.{f[col['line_num']]}"
        words.append({"text": text, "bbox": [x, y, x + w, y + h], "conf": round(conf / 100.0, 4) if conf >= 0 else None,
                      "line": line})
    return words


# ---------------------------------------------------------------- RapidOCR-json

class RapidOcrJson:
    """RapidOCR-json protocol: start once, print 'OCR init completed.', then one JSON request per line
    {"image_path": "..."} and one JSON answer per line {"code": 100, "data": [{"box", "score", "text"}]}."""
    name = "rapidocr"

    def __init__(self, cfg: dict, settings: dict):
        self.cfg = cfg
        self.settings = settings
        self.proc = None
        self.q: queue.Queue = queue.Queue()

    def _argv(self) -> list[str]:
        cmd = list(self.cfg.get("command") or [])
        if not cmd:
            raise EngineError("rapidocr 명령 없음(설정 engines.rapidocr.command)")
        exe = config.which(cmd[0])
        if not exe:
            raise EngineError(f"rapidocr 실행 파일 없음: {cmd[0]}")
        cmd[0] = exe
        for key in ("models_dir", "det", "cls", "rec", "keys"):
            if self.cfg.get(key):
                flag = "models" if key == "models_dir" else key
                cmd.append(f"--{flag}={self.cfg[key]}")
        return cmd + list(self.cfg.get("extra_args") or [])

    def _start(self):
        if self.proc and self.proc.poll() is None:
            return
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        self.proc = subprocess.Popen(self._argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, **kw)

        def reader(stream, q):
            for raw in iter(stream.readline, b""):
                q.put(raw.decode("utf-8", "replace").strip())
            q.put(None)

        threading.Thread(target=reader, args=(self.proc.stdout, self.q), daemon=True).start()
        deadline = time.time() + self.settings["limits"]["timeout_s"]
        while True:
            line = self._get(deadline)
            if line is None:
                raise EngineError("rapidocr가 시작 중 끝남")
            if "init completed" in line.lower():
                return

    def _get(self, deadline):
        try:
            return self.q.get(timeout=max(0.1, deadline - time.time()))
        except queue.Empty as e:
            self.close()
            raise EngineError("rapidocr 응답 시간 초과") from e

    def available(self) -> dict:
        try:
            self._start()
            return {"available": True, "version": self.version()}
        except EngineError as e:
            return {"available": False, "reason": str(e)}

    def version(self) -> str:
        rec = self.cfg.get("rec") or "default"
        return f"RapidOCR-json rec={rec}"

    def recognize(self, image_path: str, dpi: int) -> dict:
        self._start()
        t = time.time()
        req = json.dumps({"image_path": str(Path(image_path).resolve())}, ensure_ascii=True) + "\n"
        self.proc.stdin.write(req.encode("ascii"))
        self.proc.stdin.flush()
        deadline = time.time() + self.settings["limits"]["timeout_s"]
        while True:
            line = self._get(deadline)
            if line is None:
                raise EngineError("rapidocr가 처리 중 끝남")
            if line.startswith("{"):
                break
        ans = json.loads(line)
        words = parse_rapidocr(ans)
        return {"engine": self.name, "version": self.version(), "words": words, "lines": _words_to_lines(words),
                "seconds": round(time.time() - t, 2)}

    def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                self.proc.kill()
        self.proc = None


def parse_rapidocr(ans: dict) -> list[dict]:
    code = ans.get("code")
    if code == 101:
        return []
    if code != 100:
        raise EngineError(f"rapidocr 오류 {code}: {ans.get('data')}")
    words = []
    for i, item in enumerate(ans.get("data") or []):
        parts = item.get("words") or [item]  # word boxes when the worker gives them, else the whole line
        for w in parts:
            xs = [p[0] for p in w["box"]]
            ys = [p[1] for p in w["box"]]
            words.append({"text": w.get("text", ""), "bbox": [min(xs), min(ys), max(xs), max(ys)],
                          "conf": round(float(w.get("score", 0.0)), 4), "line": i})
    return words


def parse_check(ans: dict) -> list[dict]:
    """The check model's line readings, aligned with the first reading's lines (same index, same box)."""
    if ans.get("code") != 100:
        return []
    out = []
    for i, (item, chk) in enumerate(zip(ans.get("data") or [], ans.get("check") or [])):
        xs = [p[0] for p in item["box"]]
        ys = [p[1] for p in item["box"]]
        out.append({"text": chk.get("text", ""), "bbox": [min(xs), min(ys), max(xs), max(ys)],
                    "conf": round(float(chk.get("score", 0.0)), 4), "line": i, "same_box": True})
    return out


class Ppocr(RapidOcrJson):
    """PP-OCR models (ONNX) run by this package's own Python through ppocr_worker.py: the portable package's
    engine. Same protocol as RapidOCR-json; the model files are hash-checked like any engine file."""
    name = "ppocr"

    def __init__(self, cfg: dict, settings: dict, name: str = "ppocr", check: bool = False, threads: int = 0):
        super().__init__(cfg, settings)
        self.name = name
        self.check = bool(check and cfg.get("check_rec"))
        self.threads = threads

    def _argv(self) -> list[str]:
        md = config.expand(self.cfg.get("models_dir") or "")
        if not self.cfg.get("det") or not self.cfg.get("rec"):
            raise EngineError(f"{self.name}: 설정에 det·rec 모델 이름이 없음")
        argv = [config.python_exe(), "-X", "utf8", str(Path(__file__).with_name("ppocr_worker.py"))]
        for key, flag in (("det", "det"), ("rec", "rec"), ("keys", "keys"), ("check_rec", "rec2"),
                          ("check_keys", "keys2")):
            if self.cfg.get(key) and (key not in ("check_rec", "check_keys") or self.check):
                argv.append(f"--{flag}={Path(md) / self.cfg[key]}")
        threads = self.cfg.get("threads")
        if self.threads:
            threads = self.threads
        for key, flag, val in (("threads", "threads", threads), ("max_side", "maxSide", self.cfg.get("max_side")),
                               ("box_thresh", "boxThresh", self.cfg.get("box_thresh")),
                               ("unclip_ratio", "unclip", self.cfg.get("unclip_ratio")),
                               ("det_side", "detSide", self.cfg.get("det_side"))):
            if val not in (None, "", 0) or (key == "threads" and val not in (None, "")):
                argv.append(f"--{flag}={val}")
        return argv

    def recognize(self, image_path: str, dpi: int, check: bool = False) -> dict:
        """One page image. check=True (worker started with the check model): every line is read a second
        time by the check model from the same crop; those readings come back under 'check' as one word per
        line with the line's box, so the number gate compares line with line."""
        self._start()
        t = time.time()
        req = {"image_path": str(Path(image_path).resolve())}
        if check:
            req["check"] = True
        self.proc.stdin.write((json.dumps(req, ensure_ascii=True) + "\n").encode("ascii"))
        self.proc.stdin.flush()
        deadline = time.time() + self.settings["limits"]["timeout_s"]
        while True:
            line = self._get(deadline)
            if line is None:
                raise EngineError(f"{self.name}가 처리 중 끝남")
            if line.startswith("{"):
                break
        ans = json.loads(line)
        words = parse_rapidocr(ans)
        out = {"engine": self.name, "version": self.version(), "words": words, "lines": _words_to_lines(words),
               "seconds": round(time.time() - t, 2)}
        if check:
            out["check"] = parse_check(ans)
        return out

    def available(self) -> dict:
        try:
            import importlib.util
            if importlib.util.find_spec("rapidocr") is None or importlib.util.find_spec("onnxruntime") is None:
                return {"available": False, "reason": "이 파이썬에 rapidocr·onnxruntime 없음(무설치 묶음의 python.exe로 실행해야 함)"}
        except (ImportError, ValueError):
            return {"available": False, "reason": "rapidocr·onnxruntime 확인 실패"}
        return super().available()

    def version(self) -> str:
        v = f"PP-OCR det={self.cfg.get('det')} rec={self.cfg.get('rec')}"
        if self.cfg.get("det_side"):
            v += f" det_side={self.cfg['det_side']}"
        return v

    def check_version(self) -> str:
        return f"PP-OCR rec={self.cfg.get('check_rec')} (첫 판독의 줄 상자를 다시 읽음)"


# ---------------------------------------------------------------- Windows built-in

def powershell_exe(cfg: dict) -> str | None:
    if cfg.get("powershell"):
        return config.which(cfg["powershell"])
    if os.name != "nt":
        return None
    root = os.environ.get("SystemRoot", r"C:\Windows")
    p = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(p) if p.exists() else config.which("powershell.exe")


def _ps_literal(v) -> str:
    if isinstance(v, bool):
        return "$true" if v else "$false"
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def ps_command(params: dict) -> str:
    """The text run by PowerShell: a parameter table, then winrt.ps1."""
    head = "$P = @{ " + "; ".join(f"{k} = {_ps_literal(v)}" for k, v in params.items()) + " }\n"
    return head + PS1.read_text(encoding="utf-8")


def run_ps(cfg: dict, params: dict, timeout: int) -> dict:
    exe = powershell_exe(cfg)
    if not exe:
        raise EngineError("Windows PowerShell 없음(Windows에서만 동작)")
    with tempfile.TemporaryDirectory(prefix="ocrkit-ps-") as td:
        out = Path(td) / "out.json"
        params = dict(params, Out=str(out))
        enc = base64.b64encode(ps_command(params).encode("utf-16-le")).decode("ascii")
        kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
        try:
            proc = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                                  capture_output=True, timeout=timeout, **kw)
        except subprocess.TimeoutExpired as e:
            raise EngineError(f"PowerShell 시간 초과({timeout}s)") from e
        if not out.exists():
            raise EngineError(f"PowerShell 결과 없음(종료 코드 {proc.returncode}): "
                              f"{proc.stderr.decode('utf-8', 'replace')[-400:]}")
        return json.loads(out.read_text(encoding="utf-8-sig"))


def _as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


class WinOcr:
    name = "winocr"

    def __init__(self, cfg: dict, settings: dict):
        self.cfg = cfg
        self.settings = settings
        self._info = None

    def available(self) -> dict:
        try:
            info = run_ps(self.cfg, {"Mode": "check"}, 120)
        except EngineError as e:
            return {"available": False, "reason": str(e)}
        self._info = info
        if not info.get("ok"):
            return {"available": False, "reason": info.get("error"), "language_mode": info.get("language_mode")}
        langs = _as_list(info.get("ocr_languages"))
        want = self.cfg.get("lang", "ko")
        ok = any(str(t).lower().startswith(want.lower()) for t in langs)
        return {"available": ok, "version": self.version(), "languages": langs,
                "max_image_dimension": info.get("max_image_dimension"), "pdf_renderer": info.get("pdf_renderer"),
                "language_mode": info.get("language_mode"),
                "reason": None if ok else f"OCR 언어 '{want}' 미설치(설정 > 시간 및 언어 > 언어에서 한국어 OCR 기능)"}

    def version(self) -> str:
        return f"Windows.Media.Ocr lang={self.cfg.get('lang', 'ko')}"

    def recognize(self, image_path: str, dpi: int) -> dict:
        t = time.time()
        info = run_ps(self.cfg, {"Mode": "ocr", "Image": str(Path(image_path).resolve()), "Lang": self.cfg.get("lang", "ko")},
                      self.settings["limits"]["timeout_s"])
        if not info.get("ok"):
            raise EngineError(f"Windows OCR 실패: {info.get('error')}")
        words = parse_winocr(info)
        return {"engine": self.name, "version": self.version(), "words": words, "lines": _words_to_lines(words),
                "seconds": round(time.time() - t, 2), "text_angle": info.get("text_angle")}


def parse_winocr(info: dict) -> list[dict]:
    words = []
    for li, ln in enumerate(_as_list(info.get("lines"))):
        for w in _as_list(ln.get("words")):
            x, y, ww, hh = (float(w[k]) for k in ("x", "y", "w", "h"))
            words.append({"text": w["text"], "bbox": [round(x, 1), round(y, 1), round(x + ww, 1), round(y + hh, 1)],
                          "conf": None, "line": li})
    return words


def render_winpdf(cfg: dict, pdf: str, page: int, dpi: int, out_png: Path, timeout: int) -> dict:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    info = run_ps(cfg, {"Mode": "render", "Pdf": str(Path(pdf).resolve()), "Page": int(page), "Dpi": int(dpi),
                        "OutDir": str(out_png.parent.resolve()), "OutName": out_png.name}, timeout)
    if not info.get("ok"):
        raise EngineError(f"Windows PDF 렌더 실패: {info.get('error')}")
    return info


# ---------------------------------------------------------------- registry

CLASSES = {"ppocr": Ppocr, "ppocr_num": Ppocr, "tesseract": Tesseract, "rapidocr": RapidOcrJson, "winocr": WinOcr}


def build(settings: dict, name: str):
    if CLASSES[name] is Ppocr:
        return Ppocr(settings["engines"].get(name, {}), settings, name)
    return CLASSES[name](settings["engines"].get(name, {}), settings)


def check_all(settings: dict) -> dict:
    """Availability and hash state of every engine and of the render command."""
    out = {}
    allow = settings.get("allow_unverified", False)
    for name in CLASSES:
        ecfg = settings["engines"].get(name, {})
        files = config.engine_files(name, ecfg)
        if name == "tesseract" and not files.get("exe"):
            exe = config.which("tesseract")
            if exe:
                files["exe"] = exe
        ver = config.verify(files, ecfg.get("files", {}), allow) if files else {"state": "system", "usable": True,
                                                                                    "files": []}
        if name == "winocr":
            ver = {"state": "system", "usable": True, "files": [], "note": "Windows 구성 요소: 해시 고정 대상 아님"}
        if name == "tesseract" and not ecfg.get("tessdata_dir"):
            ver["note"] = "tessdata_dir를 정하지 않아 언어 모델 파일의 해시를 확인하지 못함"
        eng = build(settings, name)
        if not files and name in ("ppocr", "ppocr_num"):
            ver = {"state": "not_set", "usable": False, "files": []}
        avail = eng.available() if ver["usable"] else {"available": False, "reason": f"파일 확인 {ver['state']}"}
        if hasattr(eng, "close"):
            eng.close()
        out[name] = {"usable": bool(ver["usable"] and avail.get("available")), "hash": ver, **avail}
    rc = settings["render"]["command"]
    files = config.engine_files("command", rc)
    out["render_command"] = config.verify(files, rc.get("files", {}), allow) if files else {"state": "not_set",
                                                                                            "usable": False}
    try:
        import pypdfium2  # noqa: F401  (in the portable package's site-packages)
        out["render_pdfium"] = {"usable": True, "version": getattr(pypdfium2, "V_PYPDFIUM2", "")}
    except ImportError:
        out["render_pdfium"] = {"usable": False, "reason": "이 파이썬에 pypdfium2 없음"}
    out["render_winpdf"] = {"usable": bool(out["winocr"].get("pdf_renderer")),
                            "reason": None if out["winocr"].get("pdf_renderer") else "Windows PowerShell·Windows.Data.Pdf 없음"}
    return out


def choose(settings: dict, status: dict, wanted: str | None = None) -> list[str]:
    """Engines to run, primary first. wanted: 'a,b' or None for settings."""
    usable = [n for n in settings["engines"]["order"] if status.get(n, {}).get("usable")]
    if wanted:
        names = [x.strip() for x in wanted.split(",") if x.strip()]
        bad = [n for n in names if n not in usable]
        if bad:
            raise EngineError(f"쓸 수 없는 엔진: {bad} (사용 가능: {usable})")
        return names
    prim = settings["engines"]["primary"]
    sec = settings["engines"]["secondary"]
    chosen = []
    if prim != "auto":
        if prim not in usable:
            raise EngineError(f"주 엔진 {prim}을 쓸 수 없음 (사용 가능: {usable})")
        chosen.append(prim)
    for n in usable:
        if n not in chosen and (len(chosen) == 0 or (sec == "auto" and len(chosen) == 1)):
            chosen.append(n)
    if sec not in ("auto", "none", "") and sec in usable and sec not in chosen:
        chosen = chosen[:1] + [sec]
    if sec == "none":
        chosen = chosen[:1]
    return chosen[:2]


def image_pixels(path) -> tuple[int, int]:
    return images.image_size(path)
