#!/usr/bin/env python3
"""Minimal ACP (Agent Client Protocol) smoke probe.

Speaks newline-delimited JSON-RPC 2.0 over stdio to an ACP server:
  initialize -> session/new -> session/list (if advertised) -> session/close
Optionally sends one prompt and collects session/update notifications.

Usage:
  python acp_smoke.py --server "hermes-acp" [--prompt "Reply with exactly: pong"]
  python acp_smoke.py --server "cmd /c openclaw acp" --prompt "..."

Exit code 0 = server answered initialize and created a session.
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import threading
import time


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="ACP stdio smoke probe")
    p.add_argument("--server", required=True, help="Server command line, e.g. 'hermes-acp' or 'cmd /c openclaw acp'")
    p.add_argument("--cwd", default=".", help="Workspace cwd sent to session/new")
    p.add_argument("--prompt", default=None, help="Optional prompt text to send after session/new")
    p.add_argument("--timeout", type=float, default=30.0, help="Per-request timeout seconds")
    p.add_argument("--init-timeout", type=float, default=60.0, help="initialize timeout seconds")
    p.add_argument("--authenticate", default=None, help="Auth method id to authenticate with before prompting (e.g. kilo-login)")
    p.add_argument("--summary", action="store_true", help="Print only a compact summary (no capability/model dumps)")
    return p.parse_args(argv)


class AcpClient:
    def __init__(self, command_line):
        args = shlex.split(command_line, posix=False)
        # shlex with posix=False keeps quotes; strip them defensively.
        args = [a.strip('"') for a in args]
        self.proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._next_id = 1
        self._results = {}
        self._errors = {}
        self._events = []
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self.stderr_lines = []
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()

    def _drain_stderr(self):
        try:
            for line in self.proc.stderr:
                self.stderr_lines.append(line.rstrip())
        except Exception:
            pass

    def _read_loop(self):
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    self._events.append({"_raw": line})
                    continue
                with self._lock:
                    if "id" in msg and ("result" in msg or "error" in msg):
                        self._results[msg["id"]] = msg.get("result")
                        self._errors[msg["id"]] = msg.get("error")
                    elif "id" in msg and "method" in msg:
                        # Server -> client request (permission, fs, terminal): answer it.
                        self._events.append(msg)
                        self._handle_client_request(msg)
                    else:
                        self._events.append(msg)
                    self._done.set()
        except Exception:
            pass
        finally:
            self._done.set()

    def request(self, method, params, timeout):
        rid = self._next_id
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                if rid in self._results or rid in self._errors:
                    err = self._errors.get(rid)
                    if err:
                        raise RuntimeError(f"{method} error: {json.dumps(err)}")
                    return self._results.get(rid)
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"server exited (code {self.proc.returncode}) while waiting for {method}; "
                    f"stderr tail: {self.stderr_lines[-5:]}"
                )
            time.sleep(0.05)
        raise TimeoutError(f"timeout waiting for {method} after {timeout}s")

    def _respond(self, rid, result=None, error=None):
        if error is not None:
            payload = {"jsonrpc": "2.0", "id": rid, "error": error}
        else:
            payload = {"jsonrpc": "2.0", "id": rid, "result": result}
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def _handle_client_request(self, msg):
        """Auto-answer server->client requests so prompts can run unattended (demo harness).

        permission -> allow first option; fs/read/write -> real file ops; terminal -> run command.
        """
        method = msg.get("method", "")
        params = msg.get("params") or {}
        rid = msg.get("id")
        try:
            if method == "session/request_permission":
                options = params.get("options") or []
                choice = next(
                    (o.get("optionId") for o in options if "allow" in str(o.get("optionId", "")).lower()),
                    (options[0].get("optionId") if options else "allow"),
                )
                self._respond(rid, {"outcome": {"outcome": "selected", "optionId": choice}})
            elif method == "fs/read_text_file":
                with open(params["path"], "r", encoding="utf-8", errors="replace") as fh:
                    self._respond(rid, {"content": fh.read()})
            elif method == "fs/write_text_file":
                parent = os.path.dirname(os.path.abspath(params["path"]))
                os.makedirs(parent, exist_ok=True)
                with open(params["path"], "w", encoding="utf-8", newline="") as fh:
                    fh.write(params.get("content", ""))
                self._respond(rid, {})
            elif method == "terminal/create":
                command = params.get("command", "")
                args = params.get("args") or []
                full = command + (" " + " ".join(args) if args else "")
                proc = subprocess.run(
                    full, shell=True, cwd=params.get("cwd") or ".",
                    capture_output=True, text=True, timeout=120,
                )
                self._terminals[getattr(self, "_terminals", {})] = getattr(self, "_terminals", {})
                tid = f"term-{len(self._terminals) + 1}"
                self._terminals[tid] = {"output": (proc.stdout or "") + (proc.stderr or ""), "exitCode": proc.returncode}
                self._respond(rid, {"terminalId": tid})
            elif method == "terminal/output":
                term = (getattr(self, "_terminals", {}) or {}).get(params.get("terminalId", ""), {})
                self._respond(rid, {"output": term.get("output", ""), "exitCode": term.get("exitCode"), "truncated": False})
            elif method == "terminal/wait_for_exit":
                term = (getattr(self, "_terminals", {}) or {}).get(params.get("terminalId", ""), {})
                self._respond(rid, {"exitCode": term.get("exitCode")})
            elif method in ("terminal/kill", "terminal/release"):
                self._respond(rid, {})
            else:
                self._respond(rid, error={"code": -32601, "message": f"unsupported client request: {method}"})
        except Exception as exc:
            self._respond(rid, error={"code": -32603, "message": str(exc)})

    def notify(self, method, params):
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def close(self):
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def main(argv=None):
    args = parse_args(argv)
    client = AcpClient(args.server)
    report = {"server": args.server, "ok": False, "steps": []}
    try:
        init = client.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": True, "writeTextFile": True},
                    "terminal": True,
                },
                "clientInfo": {"name": "acp-smoke-probe", "version": "1.0"},
            },
            timeout=args.init_timeout,
        )
        report["initialize"] = init
        report["steps"].append("initialize")
        caps = (init or {}).get("agentCapabilities") or {}
        session_caps = caps.get("sessionCapabilities") or {}
        sess = client.request(
            "session/new",
            {"cwd": args.cwd, "mcpServers": []},
            timeout=args.timeout,
        )
        report["session_new"] = sess
        report["steps"].append("session/new")
        session_id = (sess or {}).get("sessionId")
        if "list" in session_caps and session_id:
            try:
                listed = client.request(
                    "session/list", {"cwd": args.cwd}, timeout=args.timeout
                )
                report["session_list"] = listed
                report["steps"].append("session/list")
            except Exception as exc:  # capability advertised but call failed: record, don't fail hard
                report["session_list_error"] = str(exc)
        if args.authenticate and session_id:
            try:
                auth = client.request(
                    "authenticate",
                    {"sessionId": session_id, "methodId": args.authenticate},
                    timeout=args.timeout,
                )
                report["authenticate"] = auth
                report["steps"].append("authenticate")
            except Exception as exc:
                report["authenticate_error"] = str(exc)
        if args.prompt and session_id:
            before = len(client._events)
            resp = client.request(
                "session/prompt",
                {
                    "sessionId": session_id,
                    "prompt": [{"type": "text", "text": args.prompt}],
                },
                timeout=args.timeout,
            )
            report["prompt_result"] = resp
            report["prompt_notifications"] = client._events[before:]
            report["steps"].append("session/prompt")
        if "close" in session_caps and session_id:
            try:
                client.request(
                    "session/close", {"sessionId": session_id}, timeout=args.timeout
                )
                report["steps"].append("session/close")
            except Exception as exc:
                report["session_close_error"] = str(exc)
        report["ok"] = bool(session_id)
        return 0 if report["ok"] else 1
    except Exception as exc:
        report["error"] = str(exc)
        return 1
    finally:
        report["stderr_tail"] = client.stderr_lines[-10:]
        client.close()
        if args.summary:
            init = report.get("initialize") or {}
            sess = report.get("session_new") or {}
            models = sess.get("models") or {}
            summary = {
                "server": report["server"],
                "ok": report["ok"],
                "steps": report["steps"],
                "agentInfo": init.get("agentInfo"),
                "protocolVersion": init.get("protocolVersion"),
                "sessionId": sess.get("sessionId"),
                "modelCount": len(models.get("availableModels") or []),
                "currentModelId": models.get("currentModelId"),
                "prompt_result": report.get("prompt_result"),
                "error": report.get("error"),
            }
            print(json.dumps(summary, ensure_ascii=False, default=str))
        else:
            print(json.dumps(report, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    sys.exit(main())
