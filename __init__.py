from contextvars import ContextVar
from hashlib import sha256

import numpy as np
import torch
from aiohttp import web
from PIL import Image, ImageDraw
from server import PromptServer

NODE_ID = "JKRouteProbe"
HEADER = "X-Comfy-Route-Probe"
_observed = ContextVar("route_probe_header", default="prompt hook only")


def digest(payload):
    return sha256(payload.encode("utf-8")).hexdigest()


def header_status(request):
    return "marker received" if request.headers.get(HEADER) == "probe" else "no marker"


@web.middleware
async def observe_prompt(request, handler):
    if request.method != "POST" or request.path not in ("/prompt", "/api/prompt"):
        return await handler(request)
    token = _observed.set(header_status(request))
    try:
        return await handler(request)
    finally:
        _observed.reset(token)


def mark_probe(data):
    for node in (data.get("prompt") or {}).values():
        if isinstance(node, dict) and node.get("class_type") == NODE_ID and isinstance(node.get("inputs"), dict):
            node["inputs"]["observation"] = _observed.get()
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
    def INPUT_TYPES(cls):
        return {"required": {"payload": ("STRING", {"default": "hello"})},
                "optional": {"observation": ("STRING", {"default": "hook not observed"})}}

    RETURN_TYPES = ("IMAGE",)
    FUNCTION = "run"
    CATEGORY = "testing"

    def run(self, payload, observation="hook not observed"):
        report = Image.new("RGB", (580, 76), "#18252c")
        draw = ImageDraw.Draw(report)
        draw.text((10, 10), "SHA-256: " + digest(payload), fill="white")
        draw.text((10, 40), "Worker /prompt: " + observation, fill="white")
        return (torch.from_numpy(np.asarray(report, dtype=np.float32) / 255).unsqueeze(0),)


NODE_CLASS_MAPPINGS = {NODE_ID: RouteProbe}
NODE_DISPLAY_NAME_MAPPINGS = {NODE_ID: "Route Probe"}

server = getattr(PromptServer, "instance", None)
if server is not None:
    server.routes.post("/route-probe/echo")(echo)
    if not server.app.middlewares.frozen:
        server.app.middlewares.append(observe_prompt)
    server.add_on_prompt_handler(mark_probe)
