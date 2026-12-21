// The header and tab labels can wrap independently on narrow screens.
(() => {
    const attach = () => {
        const header = document.querySelector(".app-header");
        const tabs = document.getElementById("main-tabs");
        if (!header || !tabs) return;
        mounted.disconnect();
        const resize = new ResizeObserver(() => {
            const style = document.documentElement.style;
            style.setProperty("--header-height", `${header.getBoundingClientRect().height}px`);
            style.setProperty("--main-tabs-height", `${tabs.getBoundingClientRect().height}px`);
        });
        resize.observe(header);
        resize.observe(tabs);
    };
    const mounted = new MutationObserver(attach);
    mounted.observe(document.documentElement, {childList: true, subtree: true});
    attach();
})();
