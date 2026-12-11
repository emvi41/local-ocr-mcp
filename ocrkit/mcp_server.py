"""MCP server over stdio (newline-delimited JSON-RPC 2.0), standard library only, no network.

Register in Qwen Code settings.json:
  "mcpServers": {"local-ocr": {"command": "py", "args": ["-3.14", "C:\\\\...\\\\local-ocr-mcp\\\\ocr.py",
                 "--work", "C:\\\\...\\\\ocr-work", "mcp"], "timeout": 600000}}
Every tool returns the JSON the command line prints. ocr_run and ocr_bench run in the background by default
(a document takes longer than one MCP call may last); poll ocr_job_status.
"""
from __future__ import annotations

import json
import sys
import traceback

from . import __version__, cli, config, engines, jobs, pipeline, store

PROTOCOL = "2025-06-18"
S = {"type": "string"}
I = {"type": "integer"}
B = {"type": "boolean"}


def _tool(name, desc, props, required=(), fn=None, cli_args=None):
    return {"name": name, "description": desc,
            "inputSchema": {"type": "object", "properties": props, "required": list(required)},
            "_fn": fn, "_cli": cli_args}


def _opt(flag, v):
    return [flag, str(v)] if v not in (None, "", False) else []


def _engines_check(w, a):
    st = engines.check_all(config.load(w))
    try:
        chosen = engines.choose(config.load(w), st)
    except engines.EngineError as e:
        chosen = {"error": str(e)}
    return {"engines": st, "would_use": chosen}


TOOLS = [
    _tool("ocr_engines", "쓸 수 있는 OCR 엔진·쪽 렌더러와 각 파일의 해시 확인 상태. 먼저 호출해 무엇이 동작하는지 본다.",
          {}, [], _engines_check),
    _tool("ocr_doctor", "무설치 묶음 자체 점검: 파일 해시, 묶음 파이썬, 라이브러리 로드, DLL 의존성(정적), 모델 해시, 엔진, "
          "그리고 quick=false면 벤치 쪽 실제 OCR. 처음 연결했을 때 한 번 호출한다.",
          {"quick": B}, [], lambda w, a: __import__("ocrkit.doctor", fromlist=["run"]).run(w, a.get("quick", True))),
    _tool("ocr_scan", "PDF 쪽마다 글자층이 있는지, 내용 그림이 있는지 판정(OCR 없이, 빠름). plan: text_layer|mixed|ocr|empty.",
          {"pdf": S, "pages": S}, ["pdf"], lambda w, a: pipeline.scan_pdf(w, a["pdf"], pipeline.parse_pages(a.get("pages")))),
    _tool("ocr_run", "PDF 추출: 글자층은 그대로, 글자층이 없거나 그림 속 글자는 OCR. 결과는 pages.json(지침 장부 입력), "
          "result.json, 쪽별 md. 기본 background(작업 ID 반환). pages 예: '1-20,77'. 읽은 쪽은 저장돼 다시 시작하면 건너뜀.",
          {"pdf": S, "pages": S, "engines": S, "dpi": I, "force_ocr": B, "background": B}, ["pdf"],
          lambda w, a: pipeline.run(w, a["pdf"], a.get("pages"), a.get("engines"), a.get("dpi"), a.get("force_ocr", False)),
          lambda a: ["run", "--pdf", a["pdf"]] + _opt("--pages", a.get("pages")) + _opt("--engines", a.get("engines"))
          + _opt("--dpi", a.get("dpi")) + (["--force-ocr"] if a.get("force_ocr") else [])),
    _tool("ocr_job_status", "background 작업 상태. wait초(100 이하)까지 기다린다.", {"id": S, "wait": {"type": "number"}},
          ["id"], lambda w, a: jobs.status(w, a["id"], a.get("wait", 0))),
    _tool("ocr_page", "한 쪽의 결과(본문·출처별 구간과 좌표·품질 관문·보류 사유). words=true면 엔진별 단어와 신뢰도까지.",
          {"doc": S, "page": I, "words": B}, ["doc", "page"],
          lambda w, a: pipeline.page(w, a["doc"], a["page"], a.get("words", False))),
    _tool("ocr_image", "그림 파일 하나를 OCR(엔진별 글자·좌표·신뢰도, 관문).", {"image": S, "engines": S, "dpi": I}, ["image"],
          lambda w, a: pipeline.ocr_image(w, a["image"], a.get("engines"), a.get("dpi", 300))),
    _tool("ocr_gate", "설정의 관문 값(gates.*)을 바꾼 뒤 저장된 OCR 결과로 모든 쪽의 관문을 다시 계산.", {"doc": S}, ["doc"],
          lambda w, a: pipeline.regate(w, a["doc"])),
    _tool("ocr_numbers", "두 글의 숫자 비교(쉼표 무시). 지침 원문과 OCR 결과, 두 엔진 결과 대조용.", {"a": S, "b": S}, ["a", "b"],
          lambda w, a: cli.compare_numbers(a["a"], a["b"])),
    _tool("ocr_table_check", "한 쪽의 표 검산: 합계·계·소계 행이 위 행들의 합과 같은지, 1인·2인… 행의 값이 한 번만 줄어드는지.",
          {"doc": S, "page": I}, ["doc", "page"], lambda w, a: cli.table_check_page(w, a["doc"], a["page"])),
    _tool("ocr_toc", "목차 대조: 목차 항목 [{title, page}](인쇄 쪽 + offset = PDF 쪽)이 그 쪽 본문에 있는지. "
          "entries 대신 file(JSON 또는 '제목<TAB>쪽' 줄)도 된다.",
          {"doc": S, "entries": {"type": "array", "items": {"type": "object"}}, "file": S, "offset": I}, ["doc"],
          lambda w, a: pipeline.toc(w, a["doc"], a.get("entries") or cli.load_entries(a["file"]), a.get("offset", 0))),
    _tool("ocr_bench", "엔진 정확도: 글자층이 있는 쪽은 글자층과, 정답 파일(gt 폴더의 p0001.txt)이 있는 쪽은 줄마다 비교"
          "(문자 오류율 CER, 숫자 재현율). degrade로 낮은 스캔 품질을 흉내 낸다. 엔진 비교용. 기본 background.",
          {"pdf": S, "pages": S, "engines": S, "dpi": I, "limit": I, "gt": S, "degrade": S, "background": B}, ["pdf"],
          lambda w, a: pipeline.bench(w, a["pdf"], a.get("pages"), a.get("engines"), a.get("dpi"), a.get("limit", 5),
                                      None, a.get("gt"), a.get("degrade")),
          lambda a: ["bench", "--pdf", a["pdf"]] + _opt("--pages", a.get("pages")) + _opt("--engines", a.get("engines"))
          + _opt("--dpi", a.get("dpi")) + _opt("--limit", a.get("limit")) + _opt("--gt", a.get("gt"))
          + _opt("--degrade", a.get("degrade"))),
]
BY_NAME = {t["name"]: t for t in TOOLS}
BACKGROUND_DEFAULT = {"ocr_run", "ocr_bench"}


def call(work, name, args) -> dict:
    t = BY_NAME.get(name)
    if t is None:
        raise KeyError(f"없는 도구: {name}")
    args = dict(args or {})
    bg = args.pop("background", name in BACKGROUND_DEFAULT)
    if bg and t["_cli"]:
        return jobs.start(work, t["_cli"](args))
    return t["_fn"](work, args)


def handle(work, msg) -> dict | None:
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None
    try:
        if method == "initialize":
            res = {"protocolVersion": params.get("protocolVersion", PROTOCOL),
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "local-ocr", "version": __version__},
                   "instructions": "PC 안에서만 도는 PDF 글자층 추출·OCR 도구. 보류(hold)·미확보(missing) 쪽의 내용은 "
                                   "사람이 그림을 보고 확인하기 전까지 판정 근거로 쓰지 않는다."}
        elif method == "ping":
            res = {}
        elif method == "tools/list":
            res = {"tools": [{k: v for k, v in t.items() if not k.startswith("_")} for t in TOOLS]}
        elif method == "tools/call":
            try:
                out = call(work, params.get("name"), params.get("arguments"))
                res = {"content": [{"type": "text", "text": store.dumps(out)}], "isError": False}
            except Exception as e:  # noqa: BLE001  tool errors go back to the model as results
                res = {"content": [{"type": "text", "text": store.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"})}],
                       "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": res}
    except Exception as e:  # noqa: BLE001
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e),
                                                       "data": traceback.format_exc()[-1500:]}}


def serve(work, stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for s in (stdin, stdout):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(e)}}) + "\n")
            stdout.flush()
            continue
        for m in (msg if isinstance(msg, list) else [msg]):
            out = handle(work, m)
            if out is not None:
                stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
                stdout.flush()
