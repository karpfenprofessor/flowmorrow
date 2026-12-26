// Offline tests for the browser asset, with deterministic timers and requests.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

const source = readFileSync(
    join(__dirname, "../src/flowmorrow/app/assets/activity.js"), "utf8");

function setup() {
    const indicator = { dataset: { active: "false", busy: "false" }, title: "Idle" };
    const label = { textContent: "Idle" };
    const timers = new Map();
    const requests = [];
    let observe;
    let nextTimer = 0;
    const window = {
        fetch: () => new Promise((resolve, reject) => requests.push({
            resolve: () => resolve({ clone: () => ({ text: async () => "{}" }) }),
            reject,
        })),
    };
    runInNewContext(source, {
        window,
        document: {
            readyState: "complete",
            body: {},
            getElementById: (id) => id === "global-activity" ? indicator : label,
        },
        MutationObserver: class {
            constructor(callback) { observe = callback; }
            observe() {}
        },
        setTimeout: (callback) => {
            timers.set(++nextTimer, callback);
            return nextTimer;
        },
        clearTimeout: (id) => timers.delete(id),
    });
    return {
        indicator, label, requests,
        fetch: (changed = ["chart-dates.start_date"]) => window.fetch(
            "/_dash-update-component", { body: JSON.stringify({ changedPropIds: changed }) }),
        tick: () => {
            const callbacks = [...timers.values()];
            timers.clear();
            callbacks.forEach((callback) => callback());
        },
        busy: (value, kind = "busy") => {
            indicator.dataset[kind] = String(value);
            observe();
        },
    };
}

test("overlapping callbacks stay active until the last response", async () => {
    const app = setup();
    const first = app.fetch();
    const second = app.fetch();
    app.tick();
    assert.equal(app.indicator.dataset.active, "true");
    assert.equal(app.label.textContent, "Loading");
    app.requests[0].resolve();
    await first;
    app.tick();
    assert.equal(app.indicator.dataset.active, "true");
    app.requests[1].resolve();
    await second;
    app.tick();
    assert.equal(app.indicator.dataset.active, "false");
    assert.equal(app.label.textContent, "Idle");
});

test("fast requests never flash and failed requests release activity", async () => {
    const app = setup();
    const fast = app.fetch();
    app.requests[0].resolve();
    await fast;
    app.tick();
    assert.equal(app.indicator.dataset.active, "false");

    const failed = app.fetch();
    app.tick();
    assert.equal(app.indicator.dataset.active, "true");
    app.requests[1].reject(new Error("offline"));
    await assert.rejects(failed, /offline/);
    app.tick();
    assert.equal(app.indicator.dataset.active, "false");
});

test("idle polling is ignored, but initial and mixed-trigger calls are tracked", async () => {
    const app = setup();
    for (const id of ["discovery-poll", "preparation-poll", "training-poll", "lamah-import-poll"]) {
        const poll = app.fetch([`${id}.n_intervals`]);
        app.tick();
        assert.equal(app.indicator.dataset.active, "false");
        app.requests.at(-1).resolve();
        await poll;
    }

    for (const changed of [[], ["preparation-poll.n_intervals", "river-selector.value"]]) {
        const request = app.fetch(changed);
        app.tick();
        assert.equal(app.indicator.dataset.active, "true");
        app.requests.at(-1).resolve();
        await request;
        app.tick();
        assert.equal(app.indicator.dataset.active, "false");
    }
});

test("preparation completion clears activity unless another worker is active", () => {
    const app = setup();
    app.busy(true, "preparing");
    app.tick();
    assert.equal(app.indicator.dataset.active, "true");
    app.busy(false, "preparing");
    app.tick();
    assert.equal(app.indicator.dataset.active, "false");
    app.busy(true, "preparing");
    app.busy(true, "importing");
    app.tick();
    app.busy(false, "preparing");
    app.tick();
    assert.equal(app.indicator.dataset.active, "true");
    app.busy(false, "importing");
    app.tick();
    assert.equal(app.indicator.dataset.active, "false");
});

test("background work keeps the indicator active across callback completion", async () => {
    const app = setup();
    const request = app.fetch();
    app.tick();
    app.busy(true);
    app.requests[0].resolve();
    await request;
    app.tick();
    assert.equal(app.indicator.dataset.active, "true");
    app.busy(false);
    app.tick();
    assert.equal(app.indicator.dataset.active, "false");
});
