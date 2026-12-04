"""Check the native ComfyUI WebSocket handshake from outside the worker."""
import argparse
import json
import os
import re
import time
import uuid
from urllib.parse import urlsplit

from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect


def probe(base_url, token=None):
    url = urlsplit(base_url)
    local = url.hostname in ("127.0.0.1", "localhost", "::1")
    hosted = re.fullmatch(r"dep-[a-z0-9-]+\.run\.comfy\.app", url.hostname or "")
    if url.username or url.password or url.path.rstrip("/") or url.query or url.fragment:
        raise ValueError("Supply the deployment or local server origin")
    if hosted and url.scheme == "https" and url.port in (None, 443):
        if not token:
            raise ValueError("Set COMFY_API_KEY for the deployment")
        scheme = "wss"
        headers = {"Authorization": f"Bearer {token}"}
    elif local and url.scheme in ("http", "https"):
        scheme = "ws" if url.scheme == "http" else "wss"
        headers = {}
    else:
        raise ValueError("Expected an HTTPS Comfy deployment or a loopback ComfyUI server")
    client_id = uuid.uuid4().hex
    target = f"{scheme}://{url.netloc}/ws?clientId={client_id}"
    try:
        with connect(target, additional_headers=headers, open_timeout=10, close_timeout=2) as ws:
            print("WebSocket upgrade: HTTP 101", flush=True)
            ws.send(json.dumps({"type": "feature_flags", "data": {}}))
            status = flags = False
            deadline = time.monotonic() + 10
            while not (status and flags):
                message = ws.recv(timeout=max(0, deadline - time.monotonic()))
                if isinstance(message, str):
                    event = json.loads(message)
                    data = event.get("data")
                    if isinstance(data, dict):
                        status |= event.get("type") == "status" and data.get("sid") == client_id
                        flags |= event.get("type") == "feature_flags"
            print("Received native status for this client and a feature_flags reply.")
            return 0
    except InvalidStatus as exc:
        print(f"WebSocket upgrade: HTTP {exc.response.status_code}")
    except (TimeoutError, ConnectionClosed) as exc:
        print(f"Handshake incomplete: {type(exc).__name__}")
    return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url")
    args = parser.parse_args()
    raise SystemExit(probe(args.base_url, os.environ.get("COMFY_API_KEY")))
