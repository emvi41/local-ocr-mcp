"""CI only (never shipped, never run on the closed PC): download the models in portable/models.json and
refuse any file whose SHA256 is not the pinned one.

    python tools/fetch_models.py <out dir> [spec json, default portable/models.json]
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


def main(out: str, spec_path: str | None = None) -> int:
    spec = json.loads(Path(spec_path or HERE / "portable" / "models.json").read_text(encoding="utf-8"))
    dest = Path(out)
    dest.mkdir(parents=True, exist_ok=True)
    for m in spec["models"]:
        p = dest / m["name"]
        for attempt in range(4):
            try:
                with urllib.request.urlopen(m["url"], timeout=300) as r, open(p, "wb") as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                break
            except OSError as e:
                print(f"retry {m['name']}: {e}", flush=True)
                time.sleep(5 * (attempt + 1))
        else:
            print(f"FAILED {m['name']}")
            return 1
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        ok = h == m["sha256"]
        print(f"{'OK ' if ok else 'BAD'} {m['name']} {p.stat().st_size} {h}", flush=True)
        if not ok:
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
