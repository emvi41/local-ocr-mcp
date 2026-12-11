"""Timing record for one run, and the comparison of several (CI job ab_time).

    python tools/ab_time.py WORK LABEL WALL_SECONDS OUT.json
    python tools/ab_time.py --compare A.json B.json ...

A record holds the run's wall time, the pipeline's own total, and per page the time spent reading the page
picture (engine reading, table finding and the coverage check, as the OCR cache stores it) together with the
page's verdict and a hash of its text, so the runs can be compared for speed and for identical output.
"""
from __future__ import annotations

import hashlib
import json
import statistics
import sys
from pathlib import Path


def record(work: str, label: str, wall: float, out: str) -> None:
    res = next(Path(work).glob("docs/*/result.json"))
    r = json.loads(res.read_text(encoding="utf-8"))
    pages = {}
    for p in r["pages"]:
        c = res.parent / "ocr" / f"p{p['page']:04d}.json"
        sec = 0.0
        if c.exists():
            sec = sum((json.loads(c.read_text(encoding="utf-8")).get("seconds") or {}).values())
        pages[p["page"]] = {"ocr_s": round(sec, 2), "gate": p["quality"]["gate"], "source": p.get("source"),
                            "text": hashlib.sha256(p["text"].encode("utf-8")).hexdigest()[:12]}
    rec = {"label": label, "wall": wall, "pipeline": r.get("seconds"), "ocr_sum": round(sum(v["ocr_s"] for v in pages.values()), 1),
           "pages": pages}
    Path(out).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    print(f"AB-RUN {label} wall={wall} pipeline={rec['pipeline']} ocr_sum={rec['ocr_sum']} pages={len(pages)} "
          f"hold={sum(v['gate'] == 'hold' for v in pages.values())}")


def compare(files: list[str]) -> None:
    runs = [json.loads(Path(f).read_text(encoding="utf-8")) for f in files]
    by = {}
    for r in runs:
        by.setdefault(r["label"], []).append(r)
    for lab, rs in by.items():
        print(f"AB-SUM {lab} wall={[r['wall'] for r in rs]} pipeline={[r['pipeline'] for r in rs]} "
              f"ocr_sum={[r['ocr_sum'] for r in rs]}")
        if len(rs) > 1:
            diff = [p for p in rs[0]["pages"] if rs[0]["pages"][p]["text"] != rs[1]["pages"][p]["text"]]
            print(f"AB-SAME {lab} runs give identical text on {len(rs[0]['pages']) - len(diff)}/{len(rs[0]['pages'])} pages {diff[:10]}")
    if {"new", "old"} <= by.keys():
        n, o = by["new"], by["old"]
        pages = sorted(n[0]["pages"], key=int)
        ratio, rows = [], []
        for p in pages:
            ns = statistics.mean(r["pages"][p]["ocr_s"] for r in n)
            os_ = statistics.mean(r["pages"][p]["ocr_s"] for r in o)
            if os_ > 0:
                ratio.append(ns / os_)
            rows.append((ns - os_, p, ns, os_))
        if ratio:
            print(f"AB-RATIO page ocr time new/old median={statistics.median(ratio):.3f} "
                  f"min={min(ratio):.3f} max={max(ratio):.3f} pages={len(ratio)}")
        for d, p, ns, os_ in sorted(rows, reverse=True)[:8]:
            print(f"AB-PAGE p{p} new={ns:.2f}s old={os_:.2f}s diff={d:+.2f}s")
        diff = [p for p in pages if n[0]["pages"][p]["text"] != o[0]["pages"][p]["text"]]
        gates = [p for p in pages if n[0]["pages"][p]["gate"] != o[0]["pages"][p]["gate"]]
        print(f"AB-OUTPUT text differs on {len(diff)} pages {diff}; verdict differs on {len(gates)} pages {gates}")


if __name__ == "__main__":
    if sys.argv[1] == "--compare":
        compare(sys.argv[2:])
    else:
        record(sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4])
