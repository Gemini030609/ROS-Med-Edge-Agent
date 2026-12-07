"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const html = fs.readFileSync(
    path.resolve(__dirname, "../src/med_agent/templates/index.html"), "utf8");

function section(start, end) {
    const from = html.indexOf(start);
    const to = html.indexOf(end, from);
    assert(from >= 0 && to > from, `missing browser section: ${start}`);
    return html.slice(from, to);
}

class Element {
    constructor(tag) {
        this.tag = tag;
        this.children = [];
        this.textContent = "";
        this.className = "";
        this.classList = { add() {}, remove() {} };
    }
    appendChild(child) { this.children.push(child); }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    set innerHTML(_) { throw new Error("dynamic HTML write"); }
}

const elements = new Map();
const handlers = {};
const context = {
    document: {
        createElement(tag) { return new Element(tag); },
        getElementById(id) {
            if (!elements.has(id)) elements.set(id, new Element("div"));
            return elements.get(id);
        },
    },
    socket: { on(event, handler) { handlers[event] = handler; } },
    setBadge() {},
    setProgress() {},
    sourcesList: new Element("div"),
    sourcesPanel: new Element("div"),
    confidenceIndicator: new Element("div"),
    retrievalStatus: new Element("span"),
    cameraFrame: new Element("div"),
    analysisContainer: new Element("div"),
    routeLog: [],
};
const code = [
    section("function renderTelemetry(", "socket.on('control_result'"),
    section("function updateRouteUI(", "function updateStatusUI("),
    section("socket.on('sources'", "socket.on('analysis_result'"),
    section("function displayAnalysis(", "function clearHistory("),
].join("\n");
vm.runInNewContext(code, context);

const hostile = '<img src=x onerror="alert(1)">';
vm.runInNewContext("renderTelemetry([{reason: hostile}]);", { ...context, hostile });
assert.match(elements.get("tele-log").children[0].textContent, /<img src=x/);

vm.runInNewContext("updateRouteUI({reason: hostile});", { ...context, hostile });
assert.match(elements.get("route-log").children[0].textContent, /<img/);

handlers.sources({ sources: [{ type: "vector", content: hostile }] });
assert.equal(context.sourcesList.children[0].children[1].textContent, hostile);
assert.equal(context.sourcesList.children[0].children.length, 2);
handlers.sources({ phase: "retrieved", sources: [{ type: "vector", content: hostile }] });
assert.equal(context.retrievalStatus.textContent, "检索完成，正在组织回答…");
handlers.sources({ phase: "complete", sources: [{ type: "vector", content: hostile }] });
assert.equal(context.retrievalStatus.textContent, "回答已生成");

vm.runInNewContext("displayAnalysis({description: hostile, risk_flags: [hostile]});",
    { ...context, hostile });
assert.equal(context.analysisContainer.children[0].children[1].textContent, hostile);
assert.equal(context.analysisContainer.children[1].children[1].textContent, hostile);

handlers.camera_frame({ image: hostile });
assert.equal(context.cameraFrame.children[0].className, "placeholder");
handlers.camera_frame({ image: "AQID" });
assert.equal(context.cameraFrame.children[0].tag, "img");
assert.equal(context.cameraFrame.children[0].src, "data:image/jpeg;base64,AQID");

console.log("Web UI untrusted DOM text and retrieval feedback: 8/8 passed");
