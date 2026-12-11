"""PP-OCR worker for the portable package: the RapidOCR-json line protocol, run by the package's own Python.

  python ppocr_worker.py --det=<det.onnx> --rec=<rec.onnx> [--keys=<dict.txt>] [--threads=N]
                         [--maxSide=4000] [--wordBox=1]

Starts once and prints 'OCR init completed.'; then reads one JSON request per line {"image_path": "..."} and
writes one JSON answer per line: {"code": 100, "data": [{"box", "score", "text", "words"?}]}, 101 when no
text, 299 on an error. Model files are only read from the paths given: nothing is downloaded (the rapidocr
library downloads only when no model path is set, and this worker refuses to start without one).
"""
from __future__ import annotations

import json
import os
import sys


def _args(argv):
    out = {}
    for a in argv:
        if a.startswith("--") and "=" in a:
            k, v = a[2:].split("=", 1)
            out[k] = v
    return out


def build(opts: dict):
    det, rec = opts.get("det"), opts.get("rec")
    if not det or not rec:
        raise SystemExit("ppocr_worker: --det와 --rec 모델 경로가 필요합니다")
    for p in (det, rec, opts.get("keys")):
        if p and not os.path.isfile(p):
            raise SystemExit(f"ppocr_worker: 모델 파일 없음: {p}")
    _no_network()
    from rapidocr import RapidOCR  # the package's site-packages

    threads = int(opts.get("threads", "0") or 0)
    params = {
        "Global.use_cls": False,  # page images are upright; orientation is not guessed
        "Global.log_level": "error",
        "Global.max_side_len": int(opts.get("maxSide", "4000")),
        "Global.return_word_box": opts.get("wordBox", "1") == "1",
        "Det.model_path": det,
        "Rec.model_path": rec,
        "Det.box_thresh": float(opts.get("boxThresh", "0.5")),
        "Det.unclip_ratio": float(opts.get("unclip", "1.6")),
    }
    if opts.get("keys"):
        params["Rec.rec_keys_path"] = opts["keys"]
    if threads > 0:
        params["EngineConfig.onnxruntime.intra_op_num_threads"] = threads
    return RapidOCR(params=params)


def _no_network():
    """The closed PC has no network, and a library that quietly tries to download (a dictionary missing from a
    model's metadata, say) would hang or fail late. Refuse every download up front, with a clear message, and
    make every socket connection in this process fail: the worker opens none, by construction."""
    import socket  # only to switch it off

    def no_connect(*_a, **_k):
        raise OSError("ppocr_worker: 네트워크 연결은 막혀 있습니다(무설치 묶음은 내려받기를 하지 않음)")

    socket.socket.connect = no_connect
    socket.socket.connect_ex = no_connect
    socket.create_connection = no_connect
    socket.getaddrinfo = no_connect
    try:
        from rapidocr.utils import download_file
    except Exception:  # noqa: BLE001 - older/newer layouts: the model-path checks above still hold
        return

    def refuse(*_a, **_k):
        raise RuntimeError("ppocr_worker: 내려받기가 필요한 설정입니다(모델·사전은 묶음 안 파일만 씁니다)")

    download_file.DownloadFile.run = staticmethod(refuse)


def regroup(text: str, parts: list[dict]) -> list[dict]:
    """The library gives one box per character for scripts it splits that way; join them back into the
    words of the line (split at spaces), so a number like 1,234,000 stays one word with one box."""
    if not parts or len(parts) == len(text.split()):
        return parts
    joined = "".join(p["text"] for p in parts)
    if joined != "".join(text.split()):
        return parts
    out, i = [], 0
    for tok in text.split():
        got, take = "", []
        while i < len(parts) and len(got) < len(tok):
            got += parts[i]["text"]
            take.append(parts[i])
            i += 1
        xs = [x for p in take for x, _ in p["box"]]
        ys = [y for p in take for _, y in p["box"]]
        out.append({"text": tok, "score": min(p["score"] for p in take),
                    "box": [[min(xs), min(ys)], [max(xs), min(ys)], [max(xs), max(ys)], [min(xs), max(ys)]]})
    return out


def answer(engine, image_path: str, word_box: bool) -> dict:
    r = engine(image_path)
    if r.boxes is None or len(r.boxes) == 0:
        return {"code": 101, "data": "No text found in image."}
    data = []
    words_all = getattr(r, "word_results", None) or ()
    for i, (b, s, t) in enumerate(zip(r.boxes.tolist(), r.scores, r.txts)):
        item = {"box": [[float(x), float(y)] for x, y in b], "score": float(s), "text": t}
        if word_box and i < len(words_all) and words_all[i]:
            ws = []
            for w in words_all[i]:
                if len(w) >= 3 and w[2] is not None:
                    pts = [[float(x), float(y)] for x, y in w[2]]
                    ws.append({"text": w[0], "score": float(w[1]), "box": pts})
            if ws:
                item["words"] = regroup(t, ws)
        data.append(item)
    return {"code": 100, "data": data}


def main(argv=None):
    opts = _args(sys.argv[1:] if argv is None else argv)
    engine = build(opts)
    word_box = opts.get("wordBox", "1") == "1"
    print("OCR init completed.", flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            ans = answer(engine, json.loads(line)["image_path"], word_box)
        except Exception as e:  # noqa: BLE001 - one bad image is one error answer, not a dead worker
            ans = {"code": 299, "data": f"{type(e).__name__}: {e}"}
        print(json.dumps(ans, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
