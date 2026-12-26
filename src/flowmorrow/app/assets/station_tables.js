// Water stations need a LamaH ID before they can be selected.
(() => {
    const tableId = "catchment-area-water-stations-table";
    let scheduled = false;

    const decorate = () => {
        const table = document.getElementById(tableId);
        if (!table) return;
        table.querySelectorAll("tr").forEach((row) => {
            const idCell = row.querySelector('td[data-dash-column="lamah_id"]');
            if (!idCell) return;
            const unmatched = idCell.textContent.trim() === "";
            row.classList.toggle("station-row--unmatched", unmatched);
            const checkbox = row.querySelector('td.dash-select-cell input[type="checkbox"]');
            if (!checkbox) return;
            checkbox.disabled = unmatched;
            if (unmatched) {
                checkbox.title = "A LamaH ID is required to select this station";
            } else {
                checkbox.removeAttribute("title");
            }
        });
    };

    const schedule = () => {
        if (scheduled) return;
        scheduled = true;
        requestAnimationFrame(() => {
            scheduled = false;
            decorate();
        });
    };

    const start = () => {
        new MutationObserver(schedule).observe(document.body, {
            childList: true,
            subtree: true,
            characterData: true,
            attributes: true,
            attributeFilter: ["class", "data-dash-row", "disabled"],
        });
        decorate();
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start, {once: true});
    } else {
        start();
    }
})();
