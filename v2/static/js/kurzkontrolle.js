// Geführte Kurzkontrolle (#230): Der Sammelknopf einer Art setzt die offenen Punkte auf
// „in Ordnung“. Ein schon angetipptes „beschädigt“ bleibt stehen.
(function () {
  "use strict";

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-check-all]");
    if (!button) return;
    button.closest("[data-quick-check]").querySelectorAll(".check-answers").forEach(function (answers) {
      if (!answers.querySelector("input:checked")) answers.querySelector('input[value="ok"]').checked = true;
    });
  });
})();
