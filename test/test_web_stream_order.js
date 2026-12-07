"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const html = fs.readFileSync(
    path.resolve(__dirname, "../src/med_agent/templates/index.html"), "utf8");
const start = html.indexOf("socket.on('new_message'");
const end = html.indexOf("socket.on('sources'", start);
assert(start >= 0 && end > start, "stream handlers missing from Web UI");
const handlersSource = html.slice(start, end);

function render(events, inspectTyping = false) {
    const handlers = {};
    const messages = [];
    let typingShown = 0;
    const conversation = {
        appendChild(message) { messages.push(message); },
        scrollHeight: 0,
        scrollTop: 0,
    };
    const context = {
        socket: { on(name, callback) { handlers[name] = callback; } },
        conversation,
        document: {
            createElement() { return { className: "", textContent: "" }; },
            getElementById() { return { disabled: false }; },
        },
        setProgress() {},
        awaitingPlayback: false,
        displayedMessages: new Set(),
        hideTypingIndicator() {},
        showTypingIndicator() { typingShown += 1; },
        generateId(type, text) { return `${type}:${text}`; },
        addMessage(type, text) {
            conversation.appendChild({ className: `message ${type}`, textContent: text });
        },
    };
    vm.runInNewContext(
        `let currentStreamMessage = null;
         let finishedStreamMessage = null;
         let skipStreamUntilEnd = false;
         ${handlersSource}`,
        context,
    );
    for (const [event, data] of events) handlers[event](data);
    const rendered = messages.map(message => [message.className, message.textContent]);
    return inspectTyping ? { rendered, typingShown } : rendered;
}

const final = ["new_message", { type: "assistant", text: "最终回复。" }];
const chunk = ["stream_chunk", { text: "第一句。" }];
const endEvent = ["stream_end", {}];
const expected = [["message assistant", "最终回复。"]];

assert.deepEqual(render([final, chunk, endEvent]), expected);
assert.deepEqual(render([chunk, endEvent, final]), expected);
assert.deepEqual(render([chunk, final, endEvent]), expected);
assert.deepEqual(render([
    final, chunk, endEvent,
    ["new_message", { type: "user", text: "下一问" }], chunk, endEvent, final,
]), [...expected, ["message user", "下一问"], ...expected]);

const voiceTurn = render([["new_message", { type: "user", text: "voice question" }]], true);
assert.equal(voiceTurn.typingShown, 1);
assert.deepEqual(voiceTurn.rendered, [["message user", "voice question"]]);

console.log("Web UI stream ordering and voice feedback: 5/5 passed");
