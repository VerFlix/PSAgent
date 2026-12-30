// Aufgeklappte Auswahl (`details.drop`, #289) schließen: mit Esc, mit einem Klick daneben oder wenn
// der Fokus sie verlässt. Ohne JavaScript schließt sie ein zweiter Klick.
(function () {
  "use strict";

  function open() {
    return document.querySelectorAll("details.drop[open]");
  }

  function closeOutside(event) {
    open().forEach(function (drop) {
      if (!drop.contains(event.target)) drop.open = false;
    });
  }

  document.addEventListener("click", closeOutside);
  document.addEventListener("focusin", closeOutside);

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    open().forEach(function (drop) {
      drop.open = false;
      drop.querySelector("summary").focus();
    });
  });
})();
