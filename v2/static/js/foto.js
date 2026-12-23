// Großansicht eines Fotos (#217): Antippen öffnet das `dialog` hinter dem Foto. Es liegt schon in
// der Seite, der Vorgang (Häkchen, Unterschrift, Eingaben) bleibt also unberührt. Schließen mit dem
// Knopf, mit Esc bzw. der Zurück-Taste (macht der Browser) oder durch Tippen neben die Ansicht.
(function () {
  "use strict";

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
