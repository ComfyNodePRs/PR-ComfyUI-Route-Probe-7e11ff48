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
    setTimeout(async () => {
        try {
            const response = await api.fetchApi("/route-probe/trace", {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ sha256 }),
            });
            console.info("[Route Probe] Editor server trace", sha256, response.status, JSON.stringify(await response.json()));
        } catch (error) {
            console.info("[Route Probe] Editor server trace unavailable", error.name);
        }
    }, 1500);
}

app.registerExtension({
    name: "RouteProbe.WebSocket",
    setup() {
        api.addEventListener("route_probe.pair_pickup", async ({ detail }) => {
            if (!/^[0-9a-f]{32}$/.test(detail?.challenge)) return;
            for (const node of app.graph?._nodes ?? []) {
                if (node.comfyClass !== "JKRouteProbe") continue;
                const widget = name => node.widgets?.find(w => w.name === name);
                if (widget("operation")?.value !== "pair_pickup" || !widget("proof")) continue;
                const pair = widget("payload")?.value;
                if (!/^[0-9a-f]{32}$/.test(pair)) continue;
                const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(pair)));
                if (Array.from(hash, byte => byte.toString(16).padStart(2, "0")).join("") !== detail.sha256) continue;
                const receipt = crypto.randomUUID().replaceAll("-", "");
                widget("proof").value = detail.challenge + "." + receipt;
                widget("operation").value = "pair_reply";
                app.graph.setDirtyCanvas(true, true);
                console.info("[Route Probe] Staged reply job", detail.sha256, detail.challenge, receipt);
                break;
            }
        });
        api.addEventListener("route_probe.observed", ({ detail }) => {
            if (!/^[0-9a-f]{64}$/.test(detail?.sha256)) return;
            console.info("[Route Probe] Editor received", detail.sha256);
            sendReply(detail.sha256);
        });
        api.addEventListener("route_probe.http_challenge", async ({ detail }) => {
            if (!/^[0-9a-f]{64}$/.test(detail?.sha256)) return;
            const receipt = crypto.randomUUID().replaceAll("-", "");
            console.info("[Route Probe] HTTP challenge", detail.sha256, "worker", detail.instance);
            try {
                const response = await api.fetchApi("/route-probe/editor-receipt", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ sha256: detail.sha256, receipt }),
                });
                const result = await response.json();
                console.info("[Route Probe] HTTP receipt", response.status, receipt, "handler", result.instance, "waiting", result.waiting);
            } catch (error) {
                console.info("[Route Probe] HTTP receipt failed", error.name);
            }
        });
        api.addEventListener("route_probe.http_receipt_seen", ({ detail }) => {
            console.info("[Route Probe] HTTP handler event", detail.sha256, detail.receipt);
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
