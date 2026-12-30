// Einzelheiten neben der Teileliste (#289): Ein Klick auf eine Zeile oder Enter auf ihrem Pfeil holt
// sie von der Teileseite. Der Name führt weiter zur ganzen Seite. Ohne JavaScript oder ohne Platz
// daneben (Handy, Theke) führt alles dorthin. Welches Teil offen ist, steht in der Adresse
// (`teil`): Nach „Zurück“ und nach dem Neuladen ist es wieder da.
(function () {
  "use strict";

  var list = document.querySelector(".parts");
  var panel = document.getElementById("einzelheiten");
  if (!list || !panel) return;
  document.documentElement.classList.add("js");

  var current = null; // Zeile, deren Einzelheiten offen sind oder gerade geladen werden
  var focus = false; // Danach in die Einzelheiten springen, nur nicht beim Laden der Seite

  function arrow(row) {
    return row.querySelector(".part-more a");
  }

  function beside(row) {
    return arrow(row).getClientRects().length > 0;
  }

  // Neben den Einzelheiten ist die Tabelle schmaler, Zeilen werden höher. Die angeklickte Zeile
  // bleibt trotzdem unter dem Mauszeiger.
  function steady(row, change) {
    var before = row.getBoundingClientRect().top;
    change();
    window.scrollBy(0, row.getBoundingClientRect().top - before);
  }

  function mark(row) {
    if (current) current.removeAttribute("aria-current");
    current = row;
    if (row) row.setAttribute("aria-current", "true");
    var url = new URL(location.href);
    url.searchParams.delete("teil");
    if (row) url.searchParams.set("teil", row.querySelector('input[name="teil"]').value);
    history.replaceState(history.state, "", url);
    // „Fotos anzeigen“ lädt die Seite neu und führt hierher zurück.
    var next = document.querySelector('.switch-form input[name="next"]');
    if (next) next.value = url.pathname + url.search;
  }

  function open(row, jump) {
    focus = jump;
    mark(row);
    htmx.ajax("GET", arrow(row).href, { source: panel, target: panel, swap: "innerHTML" });
  }

  function close() {
    var row = current;
    htmx.trigger(panel, "htmx:abort");
    steady(row, function () {
      panel.hidden = true;
      mark(null);
    });
    panel.replaceChildren();
    arrow(row).focus({ preventScroll: true });
  }

  panel.addEventListener("htmx:afterSwap", function (event) {
    if (event.target !== panel || !current) return;
    steady(current, function () { panel.hidden = false; });
    panel.scrollTop = 0;
    if (focus) panel.querySelector("h2").focus({ preventScroll: true });
  });

  // Keine Antwort oder abgewiesen: Die Teileseite sagt, woran es liegt. Das Teil kommt vorher aus der
  // Adresse, sonst führte „Zurück“ gleich wieder dorthin statt in die Liste.
  ["htmx:responseError", "htmx:sendError"].forEach(function (name) {
    panel.addEventListener(name, function () {
      if (!current) return;
      var page = arrow(current).href;
      mark(null);
      location.href = page;
    });
  });

  list.addEventListener("click", function (event) {
    if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    var row = event.target.closest("tbody tr");
    if (!row || !beside(row)) return;
    var link = event.target.closest("a");
    // Knapp neben dem Häkchen soll nichts aufgehen, ebenso beim Markieren von Text.
    if (link ? link !== arrow(row) : event.target.closest(".part-check") || String(getSelection())) return;
    event.preventDefault();
    if (row !== current) open(row, true);
    else if (link) close();
  });

  panel.addEventListener("click", function (event) {
    if (event.target.closest("[data-panel-close]")) close();
  });

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape" || event.defaultPrevented || panel.hidden) return;
    // Esc schließt zuerst die Großansicht des Fotos und leert das Suchfeld.
    if (document.querySelector("dialog[open]") || event.target.matches('input[type="search"]')) return;
    close();
  });

  var check = document.getElementById("teil-" + new URLSearchParams(location.search).get("teil"));
  var wanted = check && check.closest("tr");
  if (wanted && beside(wanted)) {
    open(wanted, false);
    wanted.scrollIntoView({ block: "nearest" });
  }
})();
