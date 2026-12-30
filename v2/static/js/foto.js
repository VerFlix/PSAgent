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

  // Enter in einem Feld löst den ersten Absende-Knopf im Formular aus. Liegt schon ein Foto im
  // Fotokasten (#219, #220), kann das „Entfernen“ sein: Das Foto wäre weg und nichts gespeichert.
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" || event.defaultPrevented || event.isComposing) return;
    var form = event.target.form;
    if (!form || !event.target.matches('input:not([type="file"])')) return;
    var first = Array.from(form.elements).find(function (field) { return field.type === "submit"; });
    var send = form.querySelector("[data-after-photos]");
    if (!send || !first || !first.closest(".photo-box")) return;
    event.preventDefault();
    if (!send.disabled) form.requestSubmit(send);
  });

  // „Tauschen“ an der Theke (#218): Die Auswahl kommt per htmx in die Seite und öffnet sich dann.
  document.addEventListener("htmx:afterSwap", function (event) {
    var dialog = event.target.querySelector("dialog[data-photo-auto]");
    if (dialog && !dialog.open) dialog.showModal();
  });
})();
