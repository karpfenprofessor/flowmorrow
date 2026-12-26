// One application-wide indicator for overlapping callbacks and background work.
// Ignore the idle status poll itself, not user-triggered refreshes.
(() => {
    let pending = 0;
    let timer;
    const originalFetch = window.fetch;

    const update = () => {
        const indicator = document.getElementById("global-activity");
        if (!indicator) return;
        const active = pending > 0 || indicator.dataset.busy === "true"
            || indicator.dataset.preparing === "true" || indicator.dataset.training === "true"
            || indicator.dataset.importing === "true";
        clearTimeout(timer);
        if (active === (indicator.dataset.active === "true")) return;
        // Debounce both edges: fast calls never flash, chained calls stay lit.
        timer = setTimeout(() => {
            indicator.dataset.active = String(active);
            indicator.title = active ? "Loading" : "Idle";
            document.getElementById("activity-label").textContent = indicator.title;
        }, 150);
    };

    const tracked = (input, options) => {
        const url = typeof input === "string" ? input : input.url;
        if (!url || !url.split("?")[0].endsWith("/_dash-update-component")) return false;
        try {
            const body = JSON.parse(options?.body);
            const changed = body.changedPropIds || [];
            return !(changed.length === 1
                && ["discovery-poll.n_intervals", "preparation-poll.n_intervals",
                    "training-poll.n_intervals", "lamah-import-poll.n_intervals"].includes(changed[0]));
        } catch {
            return true;
        }
    };

    window.fetch = async function (input, options) {
        if (!tracked(input, options)) return originalFetch.call(this, input, options);
        pending += 1;
        update();
        try {
            const response = await originalFetch.call(this, input, options);
            // Headers alone do not mean the result has finished loading.
            await response.clone().text();
            return response;
        } finally {
            pending -= 1;
            update();
        }
    };

    const start = () => {
        new MutationObserver(update).observe(document.body, {
            childList: true, subtree: true, attributes: true,
            attributeFilter: ["data-busy", "data-preparing", "data-training", "data-importing"],
        });
        update();
    };
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start, { once: true });
    } else {
        start();
    }
})();
