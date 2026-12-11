"""Long steps run in the background: start returns a job ID at once, status is read separately.

Qwen Code on Windows cuts a foreground shell command at 2 minutes and an MCP call at 10 minutes. OCR of a
few hundred pages takes longer, so `job start -- <command>` runs it detached and `job status <id> --wait 100`
waits at most 100 seconds. Pages already read are cached, so a stopped job resumes when started again.

The status file is written by the job process only; the starter writes the process ID to its own file,
so a job that finishes quickly is never overwritten back to 'running'.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import store

ROOT = Path(__file__).resolve().parent.parent


def _dir(work) -> Path:
    p = store.jobs_dir(work)
    p.mkdir(parents=True, exist_ok=True)
    return p


def start(work, args: list[str]) -> dict:
    jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    d = _dir(work)
    st = {"id": jid, "args": args, "state": "running", "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    store.write_json(d / f"{jid}.json", st)
    log = open(d / f"{jid}.log", "w", encoding="utf-8")
    cmd = [sys.executable, "-X", "utf8", "-m", "ocrkit", "--work", str(work), "_runjob", jid, "--", *args]
    kw = {"stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL, "cwd": str(ROOT)}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED, NEW_PROCESS_GROUP, NO_WINDOW
    else:
        kw["start_new_session"] = True
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen(cmd, env=env, **kw)
    log.close()
    store.write_text(d / f"{jid}.pid", str(proc.pid))
    return dict(st, pid=proc.pid)


def progress(work, jid: str, message: str) -> None:
    store.write_text(_dir(work) / f"{jid}.progress", time.strftime("%H:%M:%S ") + message)


def finish(work, jid: str, ok: bool, result) -> None:
    p = _dir(work) / f"{jid}.json"
    st = store.read_json(p, {"id": jid})
    st.update(state="done" if ok else "failed", finished=time.strftime("%Y-%m-%d %H:%M:%S"), result=result)
    store.write_json(p, st)


def status(work, jid: str, wait: float = 0) -> dict:
    d = _dir(work)
    p = d / f"{jid}.json"
    deadline = time.time() + min(float(wait or 0), 100)
    while True:
        st = store.read_json(p)
        if st is None:
            return {"id": jid, "state": "unknown", "error": "없는 작업 ID"}
        if st["state"] != "running" or time.time() >= deadline:
            break
        time.sleep(1)
    pidf = d / f"{jid}.pid"
    if pidf.exists():
        st["pid"] = int(pidf.read_text(encoding="utf-8").strip() or 0)
    prog = d / f"{jid}.progress"
    if prog.exists():
        st["progress"] = prog.read_text(encoding="utf-8")
    log = d / f"{jid}.log"
    if log.exists():
        st["log_tail"] = log.read_text(encoding="utf-8", errors="replace").splitlines()[-10:]
    if st["state"] == "running" and st.get("pid") and not _alive(st["pid"]):
        st = store.read_json(p) or st  # it may have finished between the two reads
        if st["state"] == "running":
            st["state"] = "stopped"
            st["note"] = "프로세스가 결과를 남기지 않고 끝남. 같은 명령으로 다시 시작하면 읽은 쪽은 건너뜀"
    return st


def _alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in out.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split()[2] != "Z"
    except OSError:
        return True
