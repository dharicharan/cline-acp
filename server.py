#!/usr/bin/env python3
"""Minimal real-time agent message bus (FastAPI + SSE).

Agents register, post messages (updates/questions/results), and create tasks.
Subscribers (e.g. the boss) tail the bus live via /stream (Server-Sent Events)
or poll /messages?since=<seq>. Every message is appended to messages.jsonl
so the whole conversation survives restarts and is human-auditable.

Run:  python -m uvicorn server:app --host 127.0.0.1 --port 8791
"""
import asyncio
import json
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

LOG = Path(__file__).with_name("messages.jsonl")
app = FastAPI(title="agent-bus")

_agents = {}          # name -> {role, registered_at}
_messages = []        # in-memory mirror of the JSONL log
_tasks = {}           # id -> task dict
_subscribers = set()  # asyncio.Queue per SSE client
_seq = 0


def _load():
    global _seq
    if LOG.exists():
        for line in LOG.read_text(encoding="utf-8").splitlines():
            if line.strip():
                m = json.loads(line)
                _messages.append(m)
                _seq = max(_seq, m["seq"])


_load()


class RegisterIn(BaseModel):
    name: str
    role: str = "worker"


class MessageIn(BaseModel):
    agent: str
    text: str
    kind: str = "update"  # update | question | result | reply


class TaskIn(BaseModel):
    title: str
    assignee: str = ""
    created_by: str = "boss"


def _append(kind, payload):
    global _seq
    _seq += 1
    entry = {"seq": _seq, "kind": kind, "ts": time.time(), **payload}
    _messages.append(entry)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    for q in list(_subscribers):
        q.put_nowait(entry)
    return entry


@app.get("/health")
def health():
    return {"ok": True, "agents": len(_agents), "messages": len(_messages), "tasks": len(_tasks)}


@app.post("/agents/register")
def register(body: RegisterIn):
    _agents[body.name] = {"role": body.role, "registered_at": time.time()}
    entry = _append("system", {"agent": body.name, "text": f"{body.name} joined as {body.role}", "mkind": "join"})
    return {"ok": True, "seq": entry["seq"]}


@app.get("/agents")
def agents():
    return {"agents": _agents}


@app.post("/messages")
def post_message(body: MessageIn):
    if body.agent not in _agents:
        return JSONResponse({"error": f"unknown agent {body.agent!r}; register first"}, status_code=400)
    entry = _append("message", {"agent": body.agent, "text": body.text, "mkind": body.kind})
    return {"ok": True, "seq": entry["seq"]}


@app.get("/messages")
def get_messages(since: int = 0, limit: int = 100):
    out = [m for m in _messages if m["seq"] > since][:limit]
    return {"messages": out, "next_since": out[-1]["seq"] if out else since}


@app.post("/tasks")
def create_task(body: TaskIn):
    tid = len(_tasks) + 1
    _tasks[tid] = {"id": tid, "title": body.title, "assignee": body.assignee,
                   "created_by": body.created_by, "status": "open"}
    entry = _append("task", {"agent": body.created_by, "text": f"task #{tid}: {body.title} -> {body.assignee or 'unassigned'}", "mkind": "task"})
    return {"ok": True, "id": tid, "seq": entry["seq"]}


@app.get("/tasks")
def list_tasks():
    return {"tasks": list(_tasks.values())}


@app.patch("/tasks/{tid}")
def update_task(tid: int, status: str):
    if tid not in _tasks:
        return JSONResponse({"error": "no such task"}, status_code=404)
    _tasks[tid]["status"] = status
    return {"ok": True, "task": _tasks[tid]}


@app.get("/stream")
async def stream(request: Request, since: int = 0):
    """SSE: replay backlog after `since`, then push new entries live."""
    queue: asyncio.Queue = asyncio.Queue()
    _subscribers.add(queue)

    async def gen():
        for m in _messages:
            if m["seq"] > since:
                yield f"data: {json.dumps(m)}\n\n"
        while True:
            if await request.is_disconnected():
                break
            try:
                entry = await asyncio.wait_for(queue.get(), timeout=15)
                yield f"data: {json.dumps(entry)}\n\n"
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"

    try:
        return StreamingResponse(gen(), media_type="text/event-stream")
    finally:
        _subscribers.discard(queue)
