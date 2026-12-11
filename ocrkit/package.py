"""The portable package's file list: write SHA256SUMS.txt at build time, check it on the closed PC.

Standard library only, so the security team can run the same check with any Python 3:
    python\\python.exe app\\ocr.py --work <W> package verify
"""
from __future__ import annotations

import hashlib
from pathlib import Path

SUMS = "SHA256SUMS.txt"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def files(root: Path) -> list[Path]:
    return sorted((p for p in root.rglob("*") if p.is_file() and p.name != SUMS and "__pycache__" not in p.parts),
                  key=lambda p: p.relative_to(root).as_posix())


def write_sums(root: Path) -> int:
    lines = [f"{sha256(p)}  {p.relative_to(root).as_posix()}" for p in files(root)]
    (root / SUMS).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return len(lines)


def verify(root: Path) -> dict:
    """Every listed file must exist with its hash; a file not listed is reported as extra (it is not part of
    what was approved). __pycache__ (made by Python itself on first run) is ignored."""
    root = Path(root)
    sums = root / SUMS
    if not sums.is_file():
        return {"ok": False, "error": f"{SUMS} 없음: {sums}"}
    listed, bad, missing = {}, [], []
    for line in sums.read_text(encoding="utf-8").splitlines():
        if line.strip():
            h, rel = line.split("  ", 1)
            listed[rel] = h
    for rel, h in listed.items():
        p = root / rel
        if not p.is_file():
            missing.append(rel)
        elif sha256(p) != h:
            bad.append(rel)
    extra = [p.relative_to(root).as_posix() for p in files(root) if p.relative_to(root).as_posix() not in listed]
    return {"ok": not bad and not missing, "root": str(root), "listed": len(listed), "changed": bad,
            "missing": missing, "extra": extra}
