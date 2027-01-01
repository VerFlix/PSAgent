// Neuer Vorgang (#290): Die Liste „Gewählte Teile“, die Anzahl und „n frei“ bei „Nach Menge wählen“
// folgen den Häkchen, „×“ nimmt eines weg. Ohne JavaScript macht das der Server: „×“, Schnellwahl und
// „Verfügbarkeit anzeigen“ sind gewöhnliche Knöpfe des Formulars. Gebucht wird hier nichts.
(function () {
  "use strict";

  var form = document.querySelector("form.booking");
  if (!form) return;

  // Die Liste links gilt für den Zeitraum, mit dem die Seite kam. Steht im Formular ein anderer, sagt
  // das der Hinweis, und keine Schnellwahl gilt mehr als gewählt.
  var note = form.querySelector("[data-period-changed]");
  var dates = [form.elements.start, form.elements.end];
  // Samstag bis Sonntag ist „1 Tag“ und „Wochenende“ zugleich.
  var applied = form.querySelectorAll('[name="dauer"][aria-pressed="true"]');

  function compare() {
    var same = dates.every(function (field) { return field.value === field.defaultValue; });
    note.hidden = same;
    applied.forEach(function (button) { button.setAttribute("aria-pressed", String(same)); });
  }

  var boxes = Array.from(form.querySelectorAll('input[type="checkbox"][name="teil"]'));
  var list = form.querySelector("[data-chosen-list]");
  var none = form.querySelector("[data-chosen-none]");
  var blank = form.querySelector("[data-chosen-template]").content.firstElementChild;

  // „n frei“ vom Server gilt für die Häkchen, mit denen die Seite kam.
  var free = Array.from(form.querySelectorAll("[data-free]"), function (note) {
    return {
      note: note,
      count: parseInt(note.textContent, 10),
      boxes: boxes.filter(function (box) {
        return (box.dataset.amounts || "").split(" ").includes(note.dataset.free);
      }),
    };
  });

  function entry(box) {
    var item = blank.cloneNode(true);
    var button = item.querySelector("button");
    var size = box.dataset.size;
    item.querySelector("[data-name]").textContent = box.dataset.name;
    item.querySelector("[data-info]").textContent = box.dataset.ei + (size ? " · Größe " + size : "");
    button.value = box.value;
    button.setAttribute("aria-label", box.dataset.name + ", " + box.dataset.ei + " entfernen");
    return item;
  }

  function show() {
    var chosen = boxes.filter(function (box) { return box.checked; });
    list.replaceChildren.apply(list, chosen.map(entry));
    none.hidden = chosen.length > 0;
    var text = chosen.length === 1 ? "1 Teil gewählt" : chosen.length + " Teile gewählt";
    form.querySelectorAll("[data-chosen-count]").forEach(function (count) { count.textContent = text; });
    free.forEach(function (one) {
      var count = one.boxes.reduce(function (sum, box) {
        return sum + Number(box.defaultChecked) - Number(box.checked);
      }, one.count);
      one.note.textContent = count + " frei";
    });
  }

  form.addEventListener("input", compare);
  // Nach „Zurück“ und nach dem Neuladen setzt der Browser Häkchen und Daten selbst wieder.
  window.addEventListener("pageshow", compare);
  compare();

  // Stimmt der Zeitraum nicht, gibt es links keine Häkchen; dann bleibt die Liste vom Server.
  if (!boxes.length) return;

  form.addEventListener("change", function (event) {
    if (event.target.name === "teil") show();
  });

  list.addEventListener("click", function (event) {
    var button = event.target.closest('button[name="weg"]');
    if (!button) return;
    event.preventDefault();
    var place = Array.from(list.children).indexOf(button.closest("li"));
    var box = boxes.find(function (one) { return one.value === button.value; });
    box.checked = false;
    show();
    // Mit der Tastatur geht es beim nächsten Teil weiter, nach dem letzten bei seinem Häkchen links.
    var next = list.children[Math.min(place, list.children.length - 1)];
    if (next) next.querySelector("button").focus();
    else box.focus({ preventScroll: true });
  });

  window.addEventListener("pageshow", show);
  show();
})();
