// Serienanlage (#224): Enter springt in derselben Spalte zur nächsten Zeile. Ein Handscanner
// schickt nach jeder Seriennummer Enter. Dass Enter nichts anlegt, sichert schon das Formular
// (`series_form.html`), auch bevor dieses Skript geladen ist.
(function () {
  "use strict";
  const form = document.querySelector("form[data-series]");
  if (!form) return;
  const end = document.getElementById("series-end");

  form.addEventListener("keydown", function (event) {
    const input = event.target;
    if (event.key !== "Enter" || input.tagName !== "INPUT") return;
    event.preventDefault();
    const column = input.dataset.column;
    if (!column) return;
    const cells = Array.from(form.querySelectorAll('[data-column="' + column + '"]'));
    const next = cells[cells.indexOf(input) + 1];
    // Nach der letzten Zeile auf den Hinweis, nicht auf den Knopf: Ein weiterer Scan soll nichts
    // auslösen.
    if (!next) { end.focus(); return; }
    next.focus();
    next.select();
  });

  // Ein zweiter Klick während des Anlegens brächte die Antwort auf den ersten um: Alle Teile wären
  // angelegt, die Seite zeigte aber „EI ist schon vergeben“.
  const button = form.querySelector("button[data-busy]");
  const label = button.textContent;
  let sent = false;
  form.addEventListener("submit", function (event) {
    if (sent) { event.preventDefault(); return; }
    sent = true;
    button.textContent = button.dataset.busy;
  });
  // Mit „Zurück“ kommt die Seite so wieder, wie sie verlassen wurde.
  window.addEventListener("pageshow", function () {
    sent = false;
    button.textContent = label;
  });
})();
