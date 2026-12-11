"""CI only: how the pages of one run were judged, grouped, from its pages-2.json. Prints one line per group so
a measurement log shows why pages were held, not only how many.

  python tools/gate_summary.py <pages-2.json> [--prefix SCALE-GATE] [--examples 2]

Lines: '<prefix> result=<pass|hold|missing> source=<...> pages=N' for every (result, source); then for held
and missing pages '<prefix> reason="<kind>" pages=N examples=p12,p40' where <kind> is the reason's text before
its first colon with every number written as N (so '두 엔진 숫자 불일치 3건' and '… 1건' fall together), and
'<prefix> check=<gate row> state=<fail|...> pages=N' for each gate row that was not pass on those pages.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict


def kind(reason: str) -> str:
    head = reason.split(":", 1)[0].strip()
    return re.sub(r"\d+(?:[.,]\d+)*", "N", head)


def summary(doc: dict, examples: int = 2) -> list[str]:
    by_result = Counter()
    reasons, checks = defaultdict(list), defaultdict(list)
    for p in doc.get("pages", []):
        g = p.get("gate") or {}
        res = g.get("result", "?")
        by_result[(res, p.get("source", "?"))] += 1
        if res == "pass":
            continue
        for k in sorted({kind(r) for r in g.get("reasons", [])}):
            reasons[k].append(p["page"])
        for row, state in (g.get("states") or {}).items():
            if state not in ("pass", "n/a"):
                checks[(row, state)].append(p["page"])
    out = [f"result={r} source={s} pages={n}" for (r, s), n in sorted(by_result.items())]
    for k, pages in sorted(reasons.items(), key=lambda kv: -len(kv[1])):
        ex = ",".join(f"p{x}" for x in pages[:examples])
        out.append(f'reason="{k}" pages={len(pages)} examples={ex}')
    for (row, state), pages in sorted(checks.items(), key=lambda kv: -len(kv[1])):
        out.append(f"check={row} state={state} pages={len(pages)}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("pages2")
    ap.add_argument("--prefix", default="SCALE-GATE")
    ap.add_argument("--examples", type=int, default=2)
    a = ap.parse_args(argv)
    with open(a.pages2, encoding="utf-8") as f:
        doc = json.load(f)
    for line in summary(doc, a.examples):
        print(f"{a.prefix} {line}")


if __name__ == "__main__":
    main()
