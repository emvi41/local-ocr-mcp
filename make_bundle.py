r"""Make dist/local-ocr-bundle.txt: the whole kit as one text file for a PC that accepts only .md/.txt.

The bundle is itself a Python program (standard library only). On the closed PC:
    py -3.14 local-ocr-bundle.txt install C:\SSISFrameStudio\workspace\local-ocr-mcp
It writes every file listed in it, checks each file's sha256, and never deletes anything already there
(a work folder or edited settings stay as they are). Only source text is embedded, line by line.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
INCLUDE = ["ocr.py", "README.md", "make_bundle.py", ".gitignore", "ocrkit/*.py", "ocrkit/*.ps1", "schema/*.json",
           "skills/**/*.md", "tests/*.py", "vendor/py/**/*.py", "vendor/py/**/*.json", "vendor/py/**/*.typed",
           "vendor/py/**/*.txt", "vendor/*.md", "docs/*.md",
           "tools/*.py", "portable/*.txt", "portable/*.json", ".github/workflows/*.yml"]

HEADER = r'''# local-ocr bundle: run with  py -3.14 <this file> install <target folder>
import hashlib, sys
from pathlib import Path


def _files(text):
    cur, buf, out = None, [], []
    for line in text.split("\n"):
        if line.startswith("#!FILE "):
            if cur:
                out.append((cur, buf))
            cur, buf = line[7:].rsplit(" ", 1), []
        elif line == "#!END":
            if cur:
                out.append((cur, buf))
            cur = None
        elif cur is not None and line.startswith("#|"):
            buf.append(line[2:])
    return out


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("install", "check"):
        print("usage: py -3.14 local-ocr-bundle.txt install|check <target folder>")
        return 2
    me = Path(__file__).read_text(encoding="utf-8")
    target = Path(sys.argv[2])
    bad, missing, differ, files = 0, [], [], 0
    for (rel, digest), lines in _files(me):
        files += 1
        data = ("\n".join(lines) + "\n").encode("utf-8")
        if hashlib.sha256(data).hexdigest() != digest:
            print("BAD", rel)
            bad += 1
            continue
        p = target / rel
        if sys.argv[1] == "install":
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.exists() or p.read_bytes() != data:
                p.write_bytes(data)
        elif not p.exists():
            missing.append(rel)
        elif p.read_bytes() != data:
            differ.append(rel)
    if sys.argv[1] == "install":
        print("installed %d files to %s" % (files, target) if not bad else "bad files: %d" % bad)
        return 1 if bad else 0
    # check: the bundle itself, then the installed folder against it
    print("bundle: %d files, %s" % (files, "ok" if not bad else "bad %d" % bad))
    print("target %s: missing %d, different %d" % (target, len(missing), len(differ)))
    for rel in (missing + differ)[:30]:
        print(("  missing " if rel in missing else "  differs ") + rel)
    return 1 if bad or missing or differ else 0


if __name__ == "__main__":
    sys.exit(main())
'''


def build(out: Path) -> dict:
    files = sorted({p for pat in INCLUDE for p in HERE.glob(pat) if p.is_file() and "__pycache__" not in p.parts})
    parts = [HEADER]
    for p in files:
        text = p.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
        if text.endswith("\n"):
            text = text[:-1]
        lines = text.split("\n")
        if any(l.endswith((" ", "\t", "\r")) for l in lines):
            lines = [l.rstrip(" \t\r") for l in lines]
        data = ("\n".join(lines) + "\n").encode("utf-8")
        rel = p.relative_to(HERE).as_posix()
        parts.append(f"#!FILE {rel} {hashlib.sha256(data).hexdigest()}")
        parts += ["#|" + l for l in lines]
    parts.append("#!END")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(parts) + "\n", encoding="utf-8", newline="\n")
    return {"bundle": str(out), "files": len(files), "bytes": out.stat().st_size}


if __name__ == "__main__":
    print(build(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "dist" / "local-ocr-bundle.txt"))
