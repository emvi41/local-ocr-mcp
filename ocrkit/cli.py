"""Command line. Every command prints one JSON object (UTF-8; --ascii prints \\u escapes for consoles that
cannot show Korean, such as a cp949 cmd window).

  ocr.py --work W engines check|pin <name>
  ocr.py --work W config init|show|set <key> <value>
  ocr.py --work W scan --pdf F [--pages 1-10]
  ocr.py --work W run --pdf F [--pages ..] [--engines a,b] [--dpi 300] [--force-ocr]
  ocr.py --work W image --image F [--engines a,b]
  ocr.py --work W page --doc ID --page N [--words]
  ocr.py --work W regate --doc ID
  ocr.py --work W toc --doc ID --entries F [--offset N]
  ocr.py --work W bench --pdf F [--pages ..] [--limit 5]
  ocr.py --work W numbers --a TEXT --b TEXT
  ocr.py --work W job start -- run --pdf F
  ocr.py --work W job status ID [--wait 100]
  ocr.py --work W doctor [--quick]
  ocr.py --work W package verify [--root R]
  ocr.py --work W mcp
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback

from . import __version__, config, engines, gates, jobs, pipeline, store


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="ocr.py", description=f"local-ocr {__version__}")
    ap.add_argument("--work", required=True, help="작업 폴더(설정·결과·작업 기록)")
    ap.add_argument("--ascii", action="store_true", help="한글을 \\u 이스케이프로 출력(cp949 콘솔용)")
    sub = ap.add_subparsers(dest="group", required=True)

    e = sub.add_parser("engines").add_subparsers(dest="cmd", required=True)
    e.add_parser("check")
    x = e.add_parser("pin")
    x.add_argument("name", choices=["ppocr", "ppocr_num", "tesseract", "rapidocr", "command"])

    c = sub.add_parser("config").add_subparsers(dest="cmd", required=True)
    c.add_parser("init")
    c.add_parser("show")
    x = c.add_parser("set")
    x.add_argument("key")
    x.add_argument("value", help="JSON 값(문자열은 그대로)")

    x = sub.add_parser("scan")
    x.add_argument("--pdf", required=True)
    x.add_argument("--pages")
    x = sub.add_parser("run")
    x.add_argument("--pdf", required=True)
    x.add_argument("--pages")
    x.add_argument("--engines")
    x.add_argument("--dpi", type=int)
    x.add_argument("--force-ocr", action="store_true")
    x = sub.add_parser("image")
    x.add_argument("--image", required=True)
    x.add_argument("--engines")
    x.add_argument("--dpi", type=int, default=300)
    x = sub.add_parser("page")
    x.add_argument("--doc", required=True)
    x.add_argument("--page", type=int, required=True)
    x.add_argument("--words", action="store_true")
    x = sub.add_parser("regate")
    x.add_argument("--doc", required=True)
    x = sub.add_parser("toc")
    x.add_argument("--doc", required=True)
    x.add_argument("--entries", required=True, help="JSON [{title,page}] 또는 '제목<TAB>쪽' 줄")
    x.add_argument("--offset", type=int, default=0, help="PDF 쪽 - 인쇄 쪽")
    x = sub.add_parser("bench")
    x.add_argument("--pdf", required=True)
    x.add_argument("--pages")
    x.add_argument("--engines")
    x.add_argument("--dpi", type=int)
    x.add_argument("--limit", type=int, default=5)
    x.add_argument("--gt", help="정답 파일 폴더(p0001.txt: PDF 쪽 번호, 한 줄에 인쇄된 한 줄)")
    x.add_argument("--degrade", choices=["scan150", "blur", "noise", "jpeg", "all"], help="스캔 품질 흉내")
    t = sub.add_parser("truth", help="정답지(truth.json)가 있는 문서로 글자·숫자·표 셀 정확도 측정").add_subparsers(
        dest="cmd", required=True)
    x = t.add_parser("bench")
    x.add_argument("--pdf", required=True)
    x.add_argument("--truth", required=True)
    x.add_argument("--variants", default="pdf", help="pdf,img300,scan200,scan150,low100,low75,skew1,skew3,skew5,dirty")
    x.add_argument("--engines")
    x.add_argument("--pages")
    x = t.add_parser("variant")
    x.add_argument("--pdf", required=True)
    x.add_argument("--out", required=True)
    x.add_argument("--kind", required=True)
    x.add_argument("--pages")
    x = sub.add_parser("numbers")
    x.add_argument("--a", required=True)
    x.add_argument("--b", required=True)
    x = sub.add_parser("table-check")
    x.add_argument("--doc", required=True)
    x.add_argument("--page", type=int, required=True)

    j = sub.add_parser("job").add_subparsers(dest="cmd", required=True)
    x = j.add_parser("start")
    x.add_argument("args", nargs=argparse.REMAINDER)
    x = j.add_parser("status")
    x.add_argument("id")
    x.add_argument("--wait", type=float, default=0)

    x = sub.add_parser("doctor", help="무설치 묶음 자체 점검(파일·파이썬·라이브러리·DLL·모델·엔진·실제 OCR)")
    x.add_argument("--quick", action="store_true", help="실제 OCR 한 쪽은 건너뜀")
    k = sub.add_parser("package").add_subparsers(dest="cmd", required=True)
    x = k.add_parser("verify", help="무설치 묶음의 모든 파일을 SHA256SUMS.txt와 대조")
    x.add_argument("--root", default="", help="묶음 폴더(기본: 이 app 폴더의 상위)")

    sub.add_parser("mcp")
    x = sub.add_parser("_runjob")
    x.add_argument("id")
    x.add_argument("args", nargs=argparse.REMAINDER)
    return ap


def load_entries(path: str) -> list[dict]:
    from pathlib import Path
    text = Path(path).read_text(encoding="utf-8-sig")
    try:
        data = json.loads(text)
        return data.get("entries", []) if isinstance(data, dict) else data
    except json.JSONDecodeError:
        out = []
        for line in text.splitlines():
            if "\t" in line:
                t, p = line.rsplit("\t", 1)
                if p.strip().isdigit():
                    out.append({"title": t.strip(), "page": int(p)})
        return out


def compare_numbers(a: str, b: str) -> dict:
    na, nb = gates.numbers(a), gates.numbers(b)
    pool = list(nb)
    only_a = []
    for x in na:
        if x in pool:
            pool.remove(x)
        else:
            only_a.append(x)
    return {"a": na, "b": nb, "only_a": only_a, "only_b": pool, "same": not only_a and not pool}


def table_check_page(work, doc: str, page: int) -> dict:
    p = pipeline.page(work, doc, page, words=True)
    out = {"page": page, "ocr": None, "text_layer": None}
    words = (p.get("ocr_words") or {})
    if words:
        name = next(iter(words))
        out["ocr"] = gates.table_check(words[name]) | {"engine": name}
    layer = [{"text": t, "bbox": s["bbox"]} for s in p["spans"] if s["source"] == "text_layer"
             for t in [s["text"]]]
    if layer:
        # text-layer lines split into words at spaces, boxes shared by the line
        ws = [{"text": tok, "bbox": ln["bbox"]} for ln in layer for tok in ln["text"].split()]
        out["text_layer"] = gates.table_check(ws)
    return out


def dispatch(ns) -> dict:
    w, g, c = ns.work, ns.group, getattr(ns, "cmd", None)
    if g == "engines":
        if c == "check":
            st = engines.check_all(config.load(w))
            try:
                chosen = engines.choose(config.load(w), st)
            except engines.EngineError as e:
                chosen = {"error": str(e)}
            return {"engines": st, "would_use": chosen}
        return config.pin(w, ns.name)
    if g == "config":
        if c == "init":
            return config.init(w)
        if c == "show":
            return config.load(w)
        try:
            val = json.loads(ns.value)
        except json.JSONDecodeError:
            val = ns.value
        return config.set_value(w, ns.key, val)
    if g == "scan":
        return pipeline.scan_pdf(w, ns.pdf, pipeline.parse_pages(ns.pages))
    if g == "run":
        prog = None
        if getattr(ns, "_job", None):
            prog = lambda m: jobs.progress(w, ns._job, m)  # noqa: E731
        return pipeline.run(w, ns.pdf, ns.pages, ns.engines, ns.dpi, ns.force_ocr, prog)
    if g == "image":
        return pipeline.ocr_image(w, ns.image, ns.engines, ns.dpi)
    if g == "page":
        return pipeline.page(w, ns.doc, ns.page, ns.words)
    if g == "regate":
        return pipeline.regate(w, ns.doc)
    if g == "toc":
        return pipeline.toc(w, ns.doc, load_entries(ns.entries), ns.offset)
    if g == "bench":
        prog = (lambda m: jobs.progress(w, ns._job, m)) if getattr(ns, "_job", None) else None  # noqa: E731
        return pipeline.bench(w, ns.pdf, ns.pages, ns.engines, ns.dpi, ns.limit, prog, ns.gt, ns.degrade)
    if g == "truth":
        from . import truth
        if c == "variant":
            return truth.variant(ns.pdf, ns.out, ns.kind, pipeline.parse_pages(ns.pages))
        prog = (lambda m: jobs.progress(w, ns._job, m)) if getattr(ns, "_job", None) else None  # noqa: E731
        return truth.bench(w, ns.pdf, ns.truth, ns.variants, ns.engines, ns.pages, prog)
    if g == "numbers":
        return compare_numbers(ns.a, ns.b)
    if g == "table-check":
        return table_check_page(w, ns.doc, ns.page)
    if g == "doctor":
        from . import doctor
        return doctor.run(w, ns.quick)
    if g == "package":
        from pathlib import Path
        from . import package
        res = package.verify(Path(ns.root) if ns.root else config.ROOT)
        if not res["ok"]:
            raise ValueError(json.dumps(res, ensure_ascii=False))
        return res
    if g == "job":
        if c == "start":
            args = ns.args[1:] if ns.args[:1] == ["--"] else ns.args
            if not args or args[0] in ("job", "mcp", "_runjob"):
                raise ValueError("job start -- <명령> 형식으로 실행할 명령을 주세요")
            return jobs.start(w, args)
        return jobs.status(w, ns.id, ns.wait)
    raise ValueError(f"알 수 없는 명령: {g} {c}")


def _print(obj, ascii_only: bool) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=ascii_only, indent=1) + "\n")
    sys.stdout.flush()


def run(argv=None) -> int:
    ap = build_parser()
    ns = ap.parse_args(argv)
    if ns.group == "mcp":
        from . import mcp_server
        mcp_server.serve(ns.work)
        return 0
    if ns.group == "_runjob":
        args = ns.args[1:] if ns.args[:1] == ["--"] else ns.args
        try:
            inner = ap.parse_args(["--work", ns.work, *args])
            inner._job = ns.id
            res = dispatch(inner)
            jobs.finish(ns.work, ns.id, True, res)
            _print(res, True)
            return 0
        except BaseException as e:  # every failure is recorded in the job file
            jobs.finish(ns.work, ns.id, False, {"error": f"{type(e).__name__}: {e}",
                                                "trace": traceback.format_exc()[-2000:]})
            raise
    try:
        res = dispatch(ns)
    except (FileNotFoundError, ValueError, KeyError, engines.EngineError) as e:
        _print({"ok": False, "error": f"{type(e).__name__}: {e}"}, ns.ascii)
        return 2
    except Exception as e:  # noqa: BLE001
        _print({"ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-2000:]}, ns.ascii)
        return 1
    _print(res, ns.ascii)
    return 0


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (ValueError, OSError):
            pass
    sys.exit(run())
