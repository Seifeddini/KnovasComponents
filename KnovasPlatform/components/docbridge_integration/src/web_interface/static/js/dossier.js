/* The dossier's card "Kurz gesagt" (2026-11-30): asks the dossier's summary route once the page is there and puts its
   text in as text; without a summary (the assistant off, an error, nothing shown) the card goes away. */
(function () {
    "use strict";
    var card = document.querySelector("[data-bv-summary]");
    if (!card) { return; }
    var text = card.querySelector(".bv-summary-text");
    function drop() { card.parentNode && card.parentNode.removeChild(card); }
    fetch(card.getAttribute("data-bv-summary"), {credentials: "same-origin", headers: {"Accept": "application/json"}})
        .then(function (response) { return response.ok ? response.json() : {}; })
        .then(function (data) {
            var summary = data && typeof data.summary === "string" ? data.summary.trim() : "";
            if (!summary) { drop(); return; }
            text.textContent = summary;
        })
        .catch(drop);
}());
