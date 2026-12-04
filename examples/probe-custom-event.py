"""Run a nonce through Route Probe and watch for its exact custom WebSocket event."""
import argparse
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

import requests
from websockets.sync.client import connect


def watch_editor_job(ws, expected):
    print("Watching an editor-submitted job. Expected digest:", expected, flush=True)
    receipts = set()
    worker_receipt = None
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            frame = ws.recv(timeout=1)
        except TimeoutError:
            continue
        if not isinstance(frame, str):
            continue
        event = json.loads(frame)
        kind, data = event.get("type", ""), event.get("data")
        if not isinstance(data, dict):
            continue
        if kind.startswith("route_probe.") and data.get("sha256") == expected:
            print(kind, {k: data[k] for k in ("receipt", "instance", "waiting", "prompt_id") if k in data}, flush=True)
            if kind in ("route_probe.ui_reply_received", "route_probe.http_receipt_seen"):
                receipts.add(data.get("receipt"))
        if kind == "executed":
            for result in (data.get("output") or {}).get("route_probe_result", []):
                if result.get("sha256") == expected:
                    worker_receipt = result["receipt"]
                    print("Executing worker:", result, flush=True)
                    deadline = min(deadline, time.monotonic() + 5)
        if worker_receipt and worker_receipt != "timeout" and worker_receipt in receipts:
            return True
    print("No matching worker receipt and WebSocket acknowledgement", flush=True)
    return False


def run(deployment_id=None, token=None, *, local_port=8188, oauth=False, ui_reply=False, manual_payload=None,
        in_flight=False, http_reply=False, watch_editor_payload=None):
    client_id = str(uuid.uuid4())
    nonce = manual_payload if manual_payload is not None else uuid.uuid4().hex
    expected = hashlib.sha256(nonce.encode()).hexdigest()
    graph = json.loads(Path(__file__).with_name("job.json").read_text())["workflow"]
    if http_reply:
        operation = "await_editor_http_receipt"
    else:
        operation = "await_editor_receipt" if in_flight else "websocket_event"
    graph["1"]["inputs"].update(operation=operation, payload=nonce)
    graph["2"]["inputs"]["filename_prefix"] = "route_probe_" + nonce
    headers = {}
    ws_headers = {}
    query = {"clientId": client_id}
    if deployment_id:
        dep = uuid.UUID(deployment_id.removeprefix("dep-"))
        base = f"https://dep-{dep}.run.comfy.app"
        socket = "wss://cloud.comfy.org/ws"
        if not token:
            raise ValueError("Set COMFY_API_KEY")
        headers["Authorization"] = "Bearer " + token
        if oauth:
            ws_headers.update(headers)
        else:
            query["token"] = token
    else:
        base = f"http://127.0.0.1:{local_port}"
        socket = f"ws://127.0.0.1:{local_port}/ws"

    with connect(socket + "?" + urlencode(query), additional_headers=ws_headers,
                 open_timeout=10, close_timeout=2) as ws:
        ws.send(json.dumps({"type": "feature_flags", "data": {}}))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            frame = ws.recv(timeout=max(0.01, deadline - time.monotonic()))
            if isinstance(frame, str) and json.loads(frame).get("type") == "feature_flags":
                break
        else:
            raise TimeoutError("Missing WebSocket feature_flags reply")

        if watch_editor_payload is not None:
            return watch_editor_job(ws, hashlib.sha256(watch_editor_payload.encode()).hexdigest())

        def editor_receipt(event):
            data = event.get("data")
            kind = "route_probe.http_receipt_seen" if http_reply else "route_probe.ui_reply_received"
            if (event.get("type") == kind and isinstance(data, dict)
                    and data.get("sha256") == expected and isinstance(data.get("receipt"), str)
                    and re.fullmatch("[0-9a-f]{32}", data["receipt"])):
                print("Host received editor receipt:", data["receipt"], "digest:", expected, flush=True)
                return not http_reply or data.get("waiting") is True
            return False

        if manual_payload is not None:
            print("Listening for the editor button. Expected digest:", expected, flush=True)
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                try:
                    frame = ws.recv(timeout=1)
                except TimeoutError:
                    continue
                if isinstance(frame, str) and editor_receipt(json.loads(frame)):
                    return True
            return False

        route = "/api/v2/jobs" if deployment_id else "/prompt"
        body = {"workflow": graph} if deployment_id else {"prompt": graph, "client_id": client_id}
        response = requests.post(base + route, headers=headers, json=body, timeout=30, allow_redirects=False)
        response.raise_for_status()
        job_id = response.json()["id" if deployment_id else "prompt_id"]
        print("Job", job_id, "expected event digest", expected, flush=True)
        deadline = time.monotonic() + 240
        matched = finished = receipt = False
        next_poll = 0
        while time.monotonic() < deadline:
            try:
                frame = ws.recv(timeout=1)
            except TimeoutError:
                frame = None
            if isinstance(frame, str):
                event = json.loads(frame)
                receipt = editor_receipt(event) or receipt
                data = event.get("data")
                challenge = "route_probe.http_challenge" if http_reply else "route_probe.observed"
                if event.get("type") == challenge and isinstance(data, dict) and data.get("sha256") == expected:
                    matched = True
            if not finished and time.monotonic() >= next_poll:
                path = "/api/v2/jobs/" if deployment_id else "/history/"
                reply = requests.get(base + path + job_id, headers=headers, timeout=15, allow_redirects=False)
                reply.raise_for_status()
                result = reply.json()
                if deployment_id:
                    state = result["status"]
                else:
                    state = result.get(job_id, {}).get("status", {}).get("status_str")
                if state in ("success", "succeeded"):
                    finished = True
                    if (in_flight or http_reply) and not deployment_id:
                        worker = result[job_id]["outputs"]["1"]["route_probe_result"][0]
                        print("Worker result:", worker, flush=True)
                        if worker.get("sha256") != expected or worker.get("receipt") == "timeout":
                            return False
                    deadline = min(deadline, time.monotonic() + 10)
                elif state in ("error", "failed", "expired", "canceled"):
                    raise RuntimeError(f"Job {job_id}: {state}")
                next_poll = time.monotonic() + 2
            if finished and (receipt if ui_reply or in_flight or http_reply else matched):
                break
        print("Job succeeded:", finished, "worker event at host:", matched, "editor receipt at host:", receipt)
        return finished and (receipt if ui_reply or in_flight or http_reply else matched)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--deployment-id")
    target.add_argument("--local-port", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--ui-reply", action="store_true", help="Require a receipt from an open probe editor")
    mode.add_argument("--in-flight", action="store_true", help="Keep the worker listening for the editor reply for up to 15 seconds")
    mode.add_argument("--http-reply", action="store_true", help="Send the editor reply to a fixed plugin HTTP route during the job")
    mode.add_argument("--manual-payload", help="Listen for the editor button with this unique node payload, without submitting a job")
    mode.add_argument("--watch-editor-payload", help="Watch a timed editor-submitted job with this payload, without submitting a job")
    args = parser.parse_args()
    raise SystemExit(0 if run(args.deployment_id, os.environ.get("COMFY_API_KEY"), local_port=args.local_port,
                             ui_reply=args.ui_reply, manual_payload=args.manual_payload, in_flight=args.in_flight,
                             http_reply=args.http_reply, watch_editor_payload=args.watch_editor_payload) else 1)
