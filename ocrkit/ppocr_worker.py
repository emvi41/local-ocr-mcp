"""PP-OCR worker for the portable package: the RapidOCR-json line protocol, run by the package's own Python.

  python ppocr_worker.py --det=<det.onnx> --rec=<rec.onnx> [--keys=<dict.txt>] [--threads=N]
                         [--maxSide=4000] [--wordBox=1] [--detSide=0] [--rec2=<rec.onnx> [--keys2=<dict.txt>]]

--detSide=N (N > 0) runs text detection on the page scaled so its longer side is N pixels; recognition still
reads each line from the full-resolution image. --rec2 loads a second recognizer: with {"check": true} in a
request it reads every line the detector found a second time, from the same crop (the two-engine number
check without a second detection).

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

    for p in (opts.get("rec2"), opts.get("keys2")):
        if p and not os.path.isfile(p):
            raise SystemExit(f"ppocr_worker: 모델 파일 없음: {p}")
    threads = int(opts.get("threads", "0") or 0)
    det_side = int(opts.get("detSide", "0") or 0)
    params = {
        "Global.use_cls": False,  # page images are upright; orientation is not guessed
        "Global.log_level": "error",
        # keep every line the recognizer read, however unsure: a dropped line is text that silently goes
        # missing, while a kept low-confidence line fails the confidence gate and is checked by a person
        "Global.text_score": 0.0,
        "Global.max_side_len": int(opts.get("maxSide", "4000")),
        "Global.return_word_box": opts.get("wordBox", "1") == "1",
        "Det.model_path": det,
        "Rec.model_path": rec,
        "Det.box_thresh": float(opts.get("boxThresh", "0.5")),
        "Det.unclip_ratio": float(opts.get("unclip", "1.6")),
    }
    if opts.get("keys"):
        params["Rec.rec_keys_path"] = opts["keys"]
    if det_side > 0:
        params["Det.limit_type"] = "max"
        params["Det.limit_side_len"] = det_side
    if threads > 0:
        params["EngineConfig.onnxruntime.intra_op_num_threads"] = threads
    engine = RapidOCR(params=params)
    engine.check_rec = None
    if opts.get("rec2"):
        engine.check_rec = _second_recognizer(engine, opts["rec2"], opts.get("keys2"))
    return engine


def _second_recognizer(engine, model_path: str, keys_path: str | None):
    import copy
    from rapidocr.ch_ppocr_rec import TextRecognizer
    engine._load_rec_model()  # fills in the engine settings the copy needs
    cfg = copy.deepcopy(engine.cfg.Rec)
    cfg.model_path = model_path
    cfg.rec_keys_path = keys_path or None
    return TextRecognizer(cfg)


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


def check_lines(engine, image, boxes) -> list[dict]:
    """The second recognizer's reading of each line, from the crop the first one read."""
    from rapidocr.ch_ppocr_rec import TextRecInput
    from rapidocr.utils.process_img import get_rotate_crop_image
    import numpy as np
    crops = [get_rotate_crop_image(image, np.array(b, dtype=np.float32)) for b in boxes]
    if not crops:
        return []
    res = engine.check_rec(TextRecInput(img=crops, return_word_box=False))
    return [{"text": t, "score": float(s)} for t, s in zip(res.txts or (), res.scores or ())]


def answer(engine, image_path: str, word_box: bool, check: bool = False) -> dict:
    r = engine(image_path, use_det=True, use_cls=False, use_rec=True)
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
    out = {"code": 100, "data": data}
    if check and getattr(engine, "check_rec", None) is not None:
        out["check"] = check_lines(engine, r.img, [d["box"] for d in data])
    return out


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
            req = json.loads(line)
            ans = answer(engine, req["image_path"], word_box, bool(req.get("check")))
        except Exception as e:  # noqa: BLE001 - one bad image is one error answer, not a dead worker
            ans = {"code": 299, "data": f"{type(e).__name__}: {e}"}
        print(json.dumps(ans, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
