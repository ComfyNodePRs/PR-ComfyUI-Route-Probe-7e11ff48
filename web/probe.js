import { api } from "../../scripts/api.js";
import { app } from "../../scripts/app.js";

function sendReply(sha256) {
    const receipt = crypto.randomUUID().replaceAll("-", "");
    if (api.socket?.readyState !== WebSocket.OPEN) {
        console.info("[Route Probe] Editor socket unavailable", sha256);
        return;
    }
    api.socket.send(JSON.stringify({ type: "route_probe.ui_reply", data: { sha256, receipt } }));
    console.info("[Route Probe] Editor sent", sha256, receipt);
}

app.registerExtension({
    name: "RouteProbe.WebSocket",
    setup() {
        api.addEventListener("route_probe.observed", ({ detail }) => {
            if (!/^[0-9a-f]{64}$/.test(detail?.sha256)) return;
            console.info("[Route Probe] Editor received", detail.sha256);
            sendReply(detail.sha256);
        });
        console.info("[Route Probe] Editor listener ready");
    },
    nodeCreated(node) {
        if (node.comfyClass !== "JKRouteProbe") return;
        const button = node.addWidget("button", "Send WS probe to host", null, async () => {
            const payload = node.widgets.find(widget => widget.name === "payload")?.value;
            if (typeof payload !== "string") return;
            const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(payload));
            const sha256 = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, "0")).join("");
            sendReply(sha256);
        });
        button.serialize = false;
        const echo = node.addWidget("button", "Test editor HTTP route", null, async () => {
            const payload = crypto.randomUUID();
            try {
                const response = await api.fetchApi("/route-probe/echo", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ payload }),
                });
                const data = response.ok ? await response.json() : null;
                console.info("[Route Probe] Editor HTTP", response.status, payload, data?.sha256 ?? "no digest");
            } catch (error) {
                console.info("[Route Probe] Editor HTTP failed", error.name);
            }
        });
        echo.serialize = false;
    },
});
