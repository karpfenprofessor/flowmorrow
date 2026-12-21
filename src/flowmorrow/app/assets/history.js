// Dash can remount indexed children when a new run is prepended. Preserve native
// disclosure choices by stable run/item identity, rather than by list position.
(() => {
    const choices = new Map();
    const selector = "#sync-history details[data-history-key]";

    document.addEventListener("toggle", (event) => {
        const element = event.target;
        if (element instanceof HTMLDetailsElement &&
            element.isConnected && element.matches(selector)) {
            choices.set(element.dataset.historyKey, element.open);
        }
    }, true);

    const observer = new MutationObserver((mutations) => {
        if (!mutations.some(({ target }) =>
            target instanceof Element && target.closest("#sync-history"))) return;
        const current = new Set();
        document.querySelectorAll(selector).forEach((element) => {
            const key = element.dataset.historyKey;
            current.add(key);
            if (choices.has(key)) element.open = choices.get(key);
        });
        for (const key of choices.keys()) {
            if (!current.has(key)) choices.delete(key);
        }
    });

    const start = () => observer.observe(document.body, { childList: true, subtree: true });
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start, { once: true });
    } else {
        start();
    }
})();
