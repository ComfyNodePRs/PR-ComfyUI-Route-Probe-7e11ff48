from contextvars import ContextVar
from hashlib import sha256
import json
import re
from threading import Condition
from .delivery_probe import INSTANCE, install_hooks, paired_step, trace, trace_rows

import numpy as np
import torch
from aiohttp import ClientError, ClientSession, ClientTimeout, web
from PIL import Image, ImageDraw
from server import PromptServer

NODE_ID = "JKRouteProbe"
HEADER = "X-Comfy-Route-Probe"
_observed = ContextVar("route_probe_header", default="prompt hook only")
_reply = ContextVar("route_probe_reply", default=None)
ECHO_PATH = "/route-probe/echo"
WEB_DIRECTORY = "./web"
_receipt_changed = Condition()
_pending = {}
_instance = INSTANCE


def await_editor_receipt(payload, http=False):
    key = digest(payload)
    with _receipt_changed:
        if key in _pending:
            raise ValueError("Use a unique payload for each concurrent receipt test")
        _pending[key] = None
        try:
            event = "route_probe.http_challenge" if http else "route_probe.observed"
            trace("challenge_enqueued", key, event=event)
            server.send_sync(event, {"sha256": key, "instance": _instance} if http else {"sha256": key})
            _receipt_changed.wait_for(lambda: _pending[key] is not None, timeout=15)
            trace("wait_finished", key, matched=_pending[key] is not None)
            return _pending[key] or "timeout"
        finally:
            del _pending[key]


def record_receipt(key, receipt):
    with _receipt_changed:
        waiting = key in _pending
        if waiting:
            _pending[key] = receipt
            _receipt_changed.notify_all()
        return waiting


def valid_receipt(reply):
    return (isinstance(reply, dict)
            and isinstance(reply.get("sha256"), str) and re.fullmatch("[0-9a-f]{64}", reply["sha256"])
            and isinstance(reply.get("receipt"), str) and re.fullmatch("[0-9a-f]{32}", reply["receipt"]))


async def editor_http_reply(request):
    try:
        reply = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="Expected JSON")
    if not valid_receipt(reply):
        raise web.HTTPBadRequest(text="Expected a probe digest and receipt")
    key, receipt = reply["sha256"], reply["receipt"]
    result = {"sha256": key, "receipt": receipt, "instance": _instance, "waiting": record_receipt(key, receipt)}
    trace("http_received", key, matched=result["waiting"])
    server.send_sync("route_probe.http_receipt_seen", result)
    return web.json_response(result)


def receive_editor_reply(reply):
    if valid_receipt(reply):
        key = reply["sha256"]
        matched = record_receipt(key, reply["receipt"])
        trace("native_receive", key, matched=matched)
        server.send_sync("route_probe.ui_reply_received", {"sha256": key, "receipt": reply["receipt"]})


def digest(payload):
    return sha256(payload.encode("utf-8")).hexdigest()


def header_status(request):
    return "marker received" if request.headers.get(HEADER) == "probe" else "no marker"


@web.middleware
async def observe_prompt(request, handler):
    if request.method != "POST" or request.path not in ("/prompt", "/api/prompt"):
        return await handler(request)
    token = _observed.set(header_status(request))
    reply_token = _reply.set(await dispatch_echo(request))
    try:
        return await handler(request)
    finally:
        _observed.reset(token)
        _reply.reset(reply_token)


async def dispatch_echo(request):
    try:
        body = await request.json()
    except ValueError:
        return None
    graph = body.get("prompt") if isinstance(body, dict) else None
    if not isinstance(graph, dict):
        return None
    for node_id, node in graph.items():
        if not isinstance(node, dict) or node.get("class_type") != NODE_ID:
            continue
        args = node.get("inputs")
        if not isinstance(args, dict) or args.get("operation") != "echo" or not isinstance(args.get("payload"), str):
            continue
        address = request.transport.get_extra_info("sockname") if request.transport else None
        if not isinstance(address, tuple) or request.secure:
            return node_id, "Plain TCP listener unavailable"
        # Use the worker's bound port. The job cannot choose a URL, port or path.
        url = f"http://127.0.0.1:{address[1]}{ECHO_PATH}"
        try:
            async with ClientSession(timeout=ClientTimeout(total=3)) as client:
                async with client.post(url, json={"payload": args["payload"]}, allow_redirects=False) as response:
                    if response.status != 200:
                        return node_id, f"HTTP {response.status}"
                    result = await response.json()
                    if isinstance(result, dict) and result.get("sha256") == digest(args["payload"]):
                        return node_id, "HTTP 200 " + result["sha256"]
                    return node_id, "Unexpected echo response"
        except (ClientError, TimeoutError, ValueError) as exc:
            return node_id, type(exc).__name__
    return None


def mark_probe(data):
    reply = _reply.get()
    for node_id, node in (data.get("prompt") or {}).items():
        if isinstance(node, dict) and node.get("class_type") == NODE_ID and isinstance(node.get("inputs"), dict):
            node["inputs"]["observation"] = _observed.get()
            node["inputs"]["echo_result"] = reply[1] if reply and reply[0] == node_id else "No dispatch observed"
    return data


async def echo(request):
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="Expected a JSON object")
    if not isinstance(body, dict) or not isinstance(body.get("payload"), str):
        raise web.HTTPBadRequest(text="Expected a payload string")
    return web.json_response({"sha256": digest(body["payload"]), "header": header_status(request)})


class RouteProbe:
    @classmethod
    def IS_CHANGED(cls, operation="observe", **kwargs):
        return float("nan") if operation.startswith("pair_") else ""

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"payload": ("STRING", {"default": "hello"})},
                "optional": {"operation": (["observe", "echo", "websocket_event", "await_editor_receipt", "await_editor_http_receipt",
                                            "pair_offer", "pair_pickup", "pair_reply", "pair_check"],),
                             "proof": ("STRING", {"default": ""}),
                             "observation": ("STRING", {"default": "hook not observed"}),
                             "echo_result": ("STRING", {"default": "No dispatch observed"})}}

    RETURN_TYPES = ("IMAGE",)
    FUNCTION = "run"
    CATEGORY = "testing"

    def run(self, payload, operation="observe", observation="hook not observed", echo_result="No dispatch observed", proof=""):
        if operation.startswith("pair_"):
            result = paired_step(operation, payload, proof)
            if operation in ("pair_pickup", "pair_reply"):
                server.send_sync("route_probe." + operation, result)
            report = Image.new("RGB", (580, 110), "#18252c")
            draw = ImageDraw.Draw(report)
            for i, field in enumerate(("instance", "challenge", "receipt")):
                draw.text((10, 10 + i * 30), f"{field}: {result[field]}", fill="white")
            image = torch.from_numpy(np.asarray(report, dtype=np.float32) / 255).unsqueeze(0)
            return {"ui": {"route_probe_pair": [result]}, "result": (image,)}
        if operation == "websocket_event":
            server.send_sync("route_probe.observed", {"sha256": digest(payload)})
        receipt = None
        if operation in ("await_editor_receipt", "await_editor_http_receipt"):
            receipt = await_editor_receipt(payload, http=operation == "await_editor_http_receipt")
        report = Image.new("RGB", (650, 155 if receipt else 96), "#18252c")
        draw = ImageDraw.Draw(report)
        draw.text((10, 10), "SHA-256: " + digest(payload), fill="white")
        draw.text((10, 40), "Worker /prompt: " + observation, fill="white")
        detail = "Queued route_probe.observed" if operation == "websocket_event" else "Worker echo: " + echo_result
        draw.text((10, 68), f"Worker received editor receipt: {receipt}" if receipt else detail, fill="white")
        if receipt:
            draw.text((10, 94), f"Worker instance: {_instance}", fill="white")
            rows = trace_rows(digest(payload))
            summary = " ".join(f"{r['stage']}({r['sockets']})" if "sockets" in r else r["stage"] for r in rows)
            draw.text((10, 120), summary, fill="white")
        result = (torch.from_numpy(np.asarray(report, dtype=np.float32) / 255).unsqueeze(0),)
        if receipt:
            return {"ui": {"route_probe_result": [{"sha256": digest(payload), "receipt": receipt, "instance": _instance,
                                                    "trace": rows}]}, "result": result}
        return result


NODE_CLASS_MAPPINGS = {NODE_ID: RouteProbe}
NODE_DISPLAY_NAME_MAPPINGS = {NODE_ID: "Route Probe"}

server = getattr(PromptServer, "instance", None)
if server is not None:
    install_hooks(server, receive_editor_reply)
    server.routes.post(ECHO_PATH)(echo)
    server.routes.post("/route-probe/editor-receipt")(editor_http_reply)
    if not server.app.middlewares.frozen:
        server.app.middlewares.append(observe_prompt)
    server.add_on_prompt_handler(mark_probe)
