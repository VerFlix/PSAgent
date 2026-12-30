// Markierte Teile der Teileliste (#289): zählt mit und markiert auf Wunsch alle gezeigten. Die Leiste
// mit den Aktionen erscheint ohne Skript (app.css), „Markierung aufheben“ ist ein Reset-Knopf.
(function () {
  "use strict";

  var all = document.querySelector("[data-check-all]");
  if (!all) return;
  var form = all.form;
  var boxes = Array.from(form.querySelectorAll('input[name="teil"]'));

  function show() {
    var count = boxes.filter(function (box) { return box.checked; }).length;
    var text = count === 1 ? "1 Teil markiert" : count + " Teile markiert";
    form.querySelector("[data-marked]").textContent = text;
    document.querySelector("[data-marked-status]").textContent = count ? text + ", Aktionen unter der Liste" : "";
    all.checked = count === boxes.length;
    all.indeterminate = count > 0 && count < boxes.length;
  }

  form.addEventListener("change", function (event) {
    if (event.target === all) boxes.forEach(function (box) { box.checked = all.checked; });
    show();
  });
  form.addEventListener("reset", function () { setTimeout(show); });
  // Nach „Zurück“ und nach dem Neuladen setzt der Browser die Häkchen selbst wieder.
  window.addEventListener("pageshow", show);

  all.hidden = false;
  show();
})();
