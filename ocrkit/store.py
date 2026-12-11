"""Work folder layout and small file helpers."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1)


def read_json(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8-sig"))


def write_text(path, text: str) -> None:
    """Write only when the content changes; write through a temp file so a reader never sees half a file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists() and p.read_text(encoding="utf-8", errors="replace") == text:
        return
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    for attempt in range(20):  # Windows refuses a replace while a reader holds the file open
        try:
            os.replace(tmp, p)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05 * (attempt + 1))


def write_json(path, obj) -> None:
    write_text(path, dumps(obj) + "\n")


def sha256_file(path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def doc_dir(work, doc_id: str) -> Path:
    return Path(work) / "docs" / doc_id


def jobs_dir(work) -> Path:
    p = Path(work) / "jobs"
    p.mkdir(parents=True, exist_ok=True)
    return p
