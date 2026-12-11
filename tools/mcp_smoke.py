"""Start the MCP server the way Qwen Code does (a command with arguments, JSON-RPC over stdin/stdout, one
message per line) and call initialize, tools/list and one tool. Prints each answer; exit 1 on any error.

    python tools/mcp_smoke.py <python.exe> <ocr.py> <work dir> [tool] [json args]
"""
from __future__ import annotations

import json
import subprocess
import sys


def main(argv) -> int:
    py, ocr, work = argv[:3]
    tool = argv[3] if len(argv) > 3 else "ocr_engines"
    args = json.loads(argv[4]) if len(argv) > 4 else {}
    p = subprocess.Popen([py, "-X", "utf8", ocr, "--work", work, "mcp"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, encoding="utf-8")
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "smoke", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": tool, "arguments": args}}]
    bad = 0
    for m in msgs:
        p.stdin.write(json.dumps(m) + "\n")
        p.stdin.flush()
        if "id" not in m:
            continue
        ans = json.loads(p.stdout.readline())
        if "error" in ans or (ans.get("result") or {}).get("isError"):
            bad += 1
        if m["method"] == "tools/list":
            print("tools:", [t["name"] for t in ans["result"]["tools"]])
        else:
            print(json.dumps(ans, ensure_ascii=False)[:4000])
    p.stdin.close()
    p.wait(timeout=60)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
