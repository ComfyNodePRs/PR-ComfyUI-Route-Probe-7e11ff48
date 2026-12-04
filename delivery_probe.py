from collections import deque
from hashlib import sha256
import json
import logging
import re
from threading import RLock
from time import monotonic, time
from uuid import uuid4

from aiohttp import WSMsgType, web


INSTANCE = uuid4().hex
_lock = RLock()
_events = deque(maxlen=256)
_pairs = {}
_log = logging.getLogger("route_probe")


def trace(stage, digest, **fields):
    row = dict(stage=stage, sha256=digest, instance=INSTANCE, time=round(time(), 3), **fields)
    with _lock:
        _events.append(row)
    _log.info("[Route Probe] %s", json.dumps(row))


def trace_rows(key):
    with _lock:
        return [row.copy() for row in _events if row["sha256"] == key]


def install_hooks(server, on_reply):
    original_response = web.WebSocketResponse
    original_send = server.send

    class ProbeSocket(original_response):
        async def receive(self, timeout=None):
            msg = await super().receive(timeout=timeout)
            if (msg.type == WSMsgType.TEXT and len(msg.data) <= 512 and "route_probe.ui_reply" in msg.data
                    and self in server.sockets.values()):
                try:
                    frame = json.loads(msg.data)
                except ValueError:
                    return msg
                if isinstance(frame, dict) and frame.get("type") == "route_probe.ui_reply":
                    on_reply(frame.get("data"))
            return msg

    async def send(event, data, sid=None):
        if isinstance(event, str) and event.startswith("route_probe.") and isinstance(data, dict):
            key = data.get("sha256")
            trace("send_enter", key, event=event, targeted=sid is not None, sockets=len(server.sockets))
            await original_send(event, data, None)
            trace("send_return", key, event=event)
        else:
            await original_send(event, data, sid)

    async def read_trace(request):
        body = await request.json()
        key = body.get("sha256") if isinstance(body, dict) else None
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
            raise web.HTTPBadRequest(text="Expected a probe digest")
        return web.json_response({"instance": INSTANCE, "class_hook": web.WebSocketResponse is ProbeSocket,
                                  "send_hook": server.send is send, "sockets": len(server.sockets), "steps": trace_rows(key)})

    web.WebSocketResponse = ProbeSocket
    server.send = send
    server.routes.post("/route-probe/trace")(read_trace)
    _log.info("[Route Probe] Installed receive and send hooks instance=%s", INSTANCE)


def paired_step(operation, pair, proof):
    if not re.fullmatch("[0-9a-f]{32}", pair):
        raise ValueError("Use a fresh 32-hex pairing code")
    key = sha256(pair.encode()).hexdigest()
    now = monotonic()
    with _lock:
        for expired in [k for k, row in _pairs.items() if row["expires"] <= now]:
            del _pairs[expired]
        row = _pairs.get(key)
        if operation == "pair_offer":
            if not re.fullmatch("[0-9a-f]{32}", proof):
                raise ValueError("Expected a fresh 32-hex challenge")
            if row and row["challenge"] != proof:
                raise ValueError("Pairing code already has another challenge")
            if not row:
                if len(_pairs) >= 128:
                    raise ValueError("Pairing table full")
                row = _pairs[key] = {"challenge": proof, "receipt": "", "expires": now + 300}
        if not row:
            trace("pair_missing", key, operation=operation)
            raise ValueError(f"No live offer in worker {INSTANCE}")
        if operation == "pair_reply":
            challenge, _, receipt = proof.partition(".")
            if challenge != row["challenge"] or not re.fullmatch("[0-9a-f]{32}", receipt):
                raise ValueError("Invalid challenge or receipt")
            if row["receipt"] and row["receipt"] != receipt:
                raise ValueError("Offer already answered")
            row["receipt"] = receipt
        result = {"sha256": key, "challenge": row["challenge"], "receipt": row["receipt"], "instance": INSTANCE}
        trace(operation, key, answered=bool(row["receipt"]))
        return result
