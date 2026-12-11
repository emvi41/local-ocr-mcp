"""CI only: prove that unzipping the package and adding its entry to Qwen Code's settings.json is all it takes.

Reads the MCP entry from a settings.json exactly as Qwen Code would (mcpServers.<name>: command, args, cwd, env,
timeout), starts that command with those arguments in that folder, and over stdio JSON-RPC calls initialize,
tools/list, ocr_run on a PDF (as a background job, the default), then ocr_job_status until the job ends. Checks
that the job wrote pages.json (local-ocr/pages-1) and pages-2.json (local-ocr/pages-2) with every page.
Exit 0 only when all of that holds.

    python tools/mcp_settings_check.py <settings.json> <server name> <pdf> [pages] [max minutes]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


class Client:
    def __init__(self, entry: dict):
        cmd = [entry["command"], *entry.get("args", [])]
        env = dict(os.environ, **(entry.get("env") or {}))
        self.p = subprocess.Popen(cmd, cwd=entry.get("cwd") or None, env=env, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.n = 0

    def send(self, method: str, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.n += 1
            msg["id"] = self.n
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        if notify:
            return None
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError(f"server closed the connection after {method}")
        ans = json.loads(line)
        if "error" in ans:
            raise RuntimeError(f"{method}: {ans['error']}")
        return ans["result"]

    def tool(self, name: str, args: dict) -> dict:
        res = self.send("tools/call", {"name": name, "arguments": args})
        out = json.loads(res["content"][0]["text"])
        if res.get("isError"):
            raise RuntimeError(f"{name}: {out}")
        return out

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=60)


def main(argv) -> int:
    settings, name, pdf = argv[:3]
    pages = argv[3] if len(argv) > 3 and argv[3] else None
    minutes = float(argv[4]) if len(argv) > 4 else 30
    entry = json.loads(Path(settings).read_text(encoding="utf-8"))["mcpServers"][name]
    print("entry:", json.dumps(entry, ensure_ascii=False))
    c = Client(entry)
    init = c.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "settings-check", "version": "0"}})
    print("server:", init.get("serverInfo"))
    c.send("notifications/initialized", notify=True)
    tools = [t["name"] for t in c.send("tools/list")["tools"]]
    print("tools:", tools)
    args = {"pdf": pdf}
    if pages:
        args["pages"] = pages
    t0 = time.time()
    job = c.tool("ocr_run", args)
    print("job:", job.get("id"), job.get("state"))
    st = job
    while st.get("state") == "running" and time.time() - t0 < minutes * 60:
        st = c.tool("ocr_job_status", {"id": job["id"], "wait": 60})
        print(f"  {round(time.time() - t0)}s {st.get('state')} {st.get('progress', '')}", flush=True)
    c.close()
    if st.get("state") != "done":
        print("FAILED job:", json.dumps(st, ensure_ascii=False)[:3000])
        return 1
    res = st["result"]
    outs = res["outputs"]
    p1 = json.loads(Path(outs["pages_json"]).read_text(encoding="utf-8"))
    p2 = json.loads(Path(outs["pages2_json"]).read_text(encoding="utf-8"))
    ok = (p1.get("schema") == "local-ocr/pages-1" and p2.get("schema") == "local-ocr/pages-2"
          and len(p2["pages"]) == len(p1["pages"]) > 0 and "ocr_run" in tools)
    gates = {}
    for p in p2["pages"]:
        gates[p["gate"]["result"]] = gates.get(p["gate"]["result"], 0) + 1
    print(f"SETTINGS-CHECK ok={ok} seconds={round(time.time() - t0)} pages={len(p2['pages'])} gates={gates} "
          f"quality={json.dumps(res.get('quality'), ensure_ascii=False)}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
