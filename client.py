#!/usr/bin/env python3
"""CLI client for agent-bus: agents post/read messages from any shell.

Usage:
  python client.py register <name> [role]
  python client.py post <agent> <text...> [--kind update|question|result|reply]
  python client.py read [--since N]          # boss tail (poll mode)
  python client.py tasks                     # list tasks
"""
import argparse
import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8791"


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def main(argv=None):
    ap = argparse.ArgumentParser(description="agent-bus client")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("register"); r.add_argument("name"); r.add_argument("role", nargs="?", default="worker")
    p = sub.add_parser("post"); p.add_argument("agent"); p.add_argument("text", nargs="+"); p.add_argument("--kind", default="update")
    rd = sub.add_parser("read"); rd.add_argument("--since", type=int, default=0)
    sub.add_parser("tasks")
    args = ap.parse_args(argv)

    if args.cmd == "register":
        print(call("POST", "/agents/register", {"name": args.name, "role": args.role}))
    elif args.cmd == "post":
        print(call("POST", "/messages", {"agent": args.agent, "text": " ".join(args.text), "kind": args.kind}))
    elif args.cmd == "read":
        out = call("GET", f"/messages?since={args.since}&limit=200")
        for m in out["messages"]:
            print(f"#{m['seq']} {m['agent']} ({m.get('mkind')}): {m['text']}")
        if not out["messages"]:
            print("(no new messages)")
    elif args.cmd == "tasks":
        print(json.dumps(call("GET", "/tasks"), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
