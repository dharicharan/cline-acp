#!/usr/bin/env python3
"""Cline ACP bridge — mirror a live Cline ACP session into the mailbox bus.

Usage:
  python -m uvicorn server:app --port 8791   # terminal 1: the bus
  python cline_acp_bridge.py --prompt "Create hello.txt saying hi, then reply done"
"""
import argparse
import json
import sys
import urllib.request

from acp_smoke import AcpClient

BUS = "http://127.0.0.1:8791"


def bus(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BUS + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def post(text, kind="update"):
    try:
        bus("POST", "/messages", {"agent": "cline", "text": text, "kind": kind})
    except Exception as exc:
        print(f"[bridge] bus post failed: {exc}", file=sys.stderr)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Cline ACP -> mailbox bus bridge")
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--cwd", default=".")
    ap.add_argument("--timeout", type=float, default=180.0)
    args = ap.parse_args(argv)

    try:
        bus("POST", "/agents/register", {"name": "cline", "role": "worker"})
    except Exception:
        pass

    client = AcpClient("cmd /c cline --acp")
    try:
        init = client.request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {
                "fs": {"readTextFile": True, "writeTextFile": True},
                "terminal": True,
            },
            "clientInfo": {"name": "cline-acp-bridge", "version": "1.0"},
        }, timeout=60) or {}
        info = init.get("agentInfo") or {}
        post(f"Cline ACP session started v{info.get('version', '?')} task: {args.prompt[:120]}", "update")
        sess = client.request("session/new", {"cwd": args.cwd, "mcpServers": []}, timeout=60) or {}
        sid = sess.get("sessionId")
        if not sid:
            post("session/new returned no sessionId", "result")
            return 1
        before = len(client._events)
        result = client.request("session/prompt", {
            "sessionId": sid,
            "prompt": [{"type": "text", "text": args.prompt}],
        }, timeout=args.timeout) or {}
        post(f"finished stopReason={result.get('stopReason')}", "result")
        print(json.dumps({"agent": "cline", "sessionId": sid, "stopReason": result.get("stopReason")}))
        return 0 if result.get("stopReason") == "end_turn" else 1
    except Exception as exc:
        post(f"ACP session failed: {exc}", "result")
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
