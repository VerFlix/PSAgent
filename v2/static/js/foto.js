// Großansicht eines Fotos (#217): Antippen öffnet das `dialog` hinter dem Foto. Es liegt schon in
// der Seite, der Vorgang (Häkchen, Unterschrift, Eingaben) bleibt also unberührt. Schließen mit dem
// Knopf, mit Esc bzw. der Zurück-Taste (macht der Browser) oder durch Tippen neben die Ansicht.
(function () {
  "use strict";

  // Läuft am Foto-Kasten (#219, #220) eine Anfrage, tauscht htmx ihn gleich aus. Eine jetzt geöffnete
  // Auswahl hinge an einem Feld, das es dann nicht mehr gibt: Ihr Foto wäre still verloren. Maus und
  // Finger sperrt schon das CSS, das hier gilt für Tastatur und Vorlesehilfen.
  document.addEventListener("click", function (event) {
    var box = event.target.matches('input[type="file"]') && event.target.closest(".photo-box");
    if (box && (box.matches(".htmx-request") || box.querySelector(".htmx-request"))) {
      event.preventDefault();
    }
  });

  document.addEventListener("click", function (event) {
    var open = event.target.closest("[data-photo-open]");
    if (open) {
      open.nextElementSibling.showModal();
      return;
    }
    var dialog = event.target.closest("dialog.photo-dialog");
    // Der Inhalt füllt das `dialog` ganz aus: Trifft der Klick das `dialog` selbst, lag er daneben.
    if (dialog && (event.target === dialog || event.target.closest("[data-photo-close]"))) {
      dialog.close();
    }
  });

  // „Tauschen“ an der Theke (#218): Die Auswahl kommt per htmx in die Seite und öffnet sich dann.
  document.addEventListener("htmx:afterSwap", function (event) {
    var dialog = event.target.querySelector("dialog[data-photo-auto]");
    if (dialog && !dialog.open) dialog.showModal();
  });
})();
