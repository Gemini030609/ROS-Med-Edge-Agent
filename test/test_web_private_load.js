"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const html = fs.readFileSync(
    path.resolve(__dirname, "../src/med_agent/templates/index.html"), "utf8");
const registerStart = html.indexOf("(function registerWebDevice()");
const registerEnd = html.indexOf("function generateId", registerStart);
const resetStart = html.indexOf("function resetConversation(");
const loadEnd = html.indexOf("fetch('/api/edge_state')", resetStart);
assert(registerStart >= 0 && registerEnd > registerStart);
assert(resetStart >= 0 && loadEnd > resetStart);
const source = html.slice(registerStart, registerEnd) + html.slice(resetStart, loadEnd);

async function runScene(scene) {
    const handlers = {};
    const calls = [];
    const device = { device_id: `device-${scene}`, binding_token: "test-token",
                     private_scene: "home", profile: { allow_input: true } };
    const socket = {
        connected: false,
        on(event, handler) { handlers[event] = handler; },
        emit(event, data) {
            if (event === "device_bind") {
                handlers.device_bound({ ok: true, device_id: data.device_id });
            }
        },
    };
    const context = {
        socket,
        URLSearchParams,
        location: { search: `?scene=${scene}` },
        localStorage: { getItem() { return null; }, setItem() {} },
        setInterval() {},
        fetch(url, options) {
            calls.push({ url, options });
            if (url === "/api/device/register") {
                return Promise.resolve({ json: () => Promise.resolve(device) });
            }
            return Promise.resolve({ ok: true, json: () => Promise.resolve(
                url === "/api/history" ? [] : {}) });
        },
        document: {
            getElementById() { return { disabled: false, placeholder: "" }; },
            createElement() { return { className: "", textContent: "" }; },
        },
        conversation: {
            children: [],
            replaceChildren(...children) { this.children = children; },
            appendChild(child) { this.children.push(child); },
        },
        addMessage() {},
        displayAnalysis() {},
    };
    vm.runInNewContext(source, context);
    handlers.connect();
    await new Promise(resolve => setImmediate(resolve));
    return calls;
}

(async () => {
    const home = await runScene("home");
    assert.deepEqual(home.map(call => call.url), [
        "/api/device/register", "/api/history", "/api/analysis",
    ]);
    for (const call of home.slice(1)) {
        assert.equal(call.options.headers["X-Device-ID"], "device-home");
        assert.equal(call.options.headers["X-Device-Token"], "test-token");
    }
    const clinic = await runScene("clinic_kiosk");
    assert.deepEqual(clinic.map(call => call.url), ["/api/device/register"]);
    console.log("Web UI private state load: 2/2 passed");
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
