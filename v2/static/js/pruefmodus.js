// Prüfmodus (Parität 7): QR-Codes mit der Kamera lesen und die EI ohne Seitenwechsel in die
// Runde geben. Erkennung mit dem eingebauten BarcodeDetector, sonst mit jsQR (lokal, ohne Netz).
// Der QR-Code enthält „…/q/<EI>“; der Server nimmt die EI daraus. Ohne Kamera bleibt das Feld.
(function () {
  "use strict";

  // Schnellwahl für „nächste Prüfung“: setzt das Datumsfeld im selben Formular.
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-set-date]");
    if (!button || !button.form) return;
    var input = button.form.querySelector('input[type="date"]');
    if (input) input.value = button.dataset.setDate;
  });

  // Scannen und Speichern tauschen die ganze Runde aus. Was in den Ergebnissen anderer Teile schon
  // eingetragen, aber nicht gespeichert ist, zieht mit um (#269): Sonst stünde bei „+6 Monate“
  // unbemerkt wieder der Vorschlag in einem Jahr. Alles andere kommt frisch vom Server. Dabei gilt:
  // - Ist das Teil inzwischen gesperrt, muss das Ergebnis neu gewählt werden; „in Ordnung“ höbe
  //   die Sperre sonst mit einem Kommentar auf, der nichts mit ihr zu tun hat.
  // - Hat ein anderes Gerät dasselbe Ergebnis geändert, gilt dessen Stand, nicht eine Mischung.
  var kept = [];
  var keptBoxes = [];
  var newer = []; // Foto-Kästen, die neuer sind als die Antwort, auf die die Runde noch wartet

  function warn(place, text) {
    var note = document.createElement("p");
    note.className = "message warning";
    note.setAttribute("role", "alert");
    note.textContent = text;
    place.prepend(note);
    return note;
  }

  function commentField(form) {
    return form.querySelector('input[name="comment"]');
  }

  function unsaved(form) {
    return Array.from(form.elements).filter(function (field) {
      if (field.type === "radio") return field.checked && !field.defaultChecked;
      return /^(date|text)$/.test(field.type) && field.value !== field.defaultValue;
    }).map(function (field) {
      return { name: field.name, value: field.value, radio: field.type === "radio" };
    });
  }

  function lockText(form) {
    var lock = form.querySelector("[data-lock]");
    return lock ? lock.textContent : "";
  }

  // Der gespeicherte Stand eines Ergebnisses unter „Ändern“; ohne Ergebnis gibt es keinen.
  function stored(form) {
    if (!form.closest("details")) return "";
    return JSON.stringify(Array.from(form.elements).filter(function (field) {
      return /^(radio|date|text)$/.test(field.type);
    }).map(function (field) {
      return field.type === "radio" ? field.defaultChecked : field.defaultValue;
    }));
  }

  function restore(entry) {
    // Die id nennt Teil und Formular („Ändern“ endet auf „-c“); fehlt sie, ist das Teil erledigt.
    var field = document.getElementById(entry.id);
    if (!field) return;
    var form = field.form;
    var details = form.closest("details");
    if (details) details.open = true;
    if (stored(form) !== entry.stored) {
      warn(form, "Dieses Ergebnis wurde inzwischen an anderer Stelle geändert. Hier steht der "
        + "neue Stand; nicht gespeicherte Eingaben bitte neu eintragen.");
      return;
    }
    var newLock = lockText(form) && lockText(form) !== entry.lock;
    entry.fields.forEach(function (old) {
      if (old.radio && newLock) return;
      var radio = '[value="' + old.value + '"]';
      var target = form.querySelector('[name="' + old.name + '"]' + (old.radio ? radio : ""));
      if (!target) return;
      if (old.radio) target.checked = true;
      else target.value = old.value;
    });
  }

  // Auch Fotos zum Kommentar (#219) ziehen mit um. Weiß ein Foto-Kasten mehr als die neue Runde,
  // bleibt er selbst stehen: Lädt er hoch oder entfernt er, gilt ihm die Antwort. Kam ein Foto nicht
  // an, nimmt „Speichern“ es mit; beim gerade gespeicherten Teil ist das schon geschehen.
  function ahead(box, sent) {
    if (box.matches(".htmx-request") || box.querySelector(".htmx-request")) return true;
    if (newer.includes(box.id)) return true;
    return box.closest("form") !== sent && Array.from(box.querySelectorAll('input[type="file"]'))
      .some(function (field) { return field.files.length; });
  }

  // Eine Auswahl, die beim Austausch offen war, meldet sich noch am alten Feld. Es steht nicht mehr
  // in der Seite, das Foto wäre ohne Hinweis verloren. Deshalb bekommt es das neue Feld des Teils.
  // Eine Sperre wie in foto.js reicht hier nicht: Die Kamera scannt auch bei offener Auswahl weiter.
  function handOver(event) {
    var old = event.target;
    if (old.type !== "file" || old.isConnected || !old.files.length) return;
    var field = document.getElementById(old.id);
    if (!field) {
      var box = document.getElementById(old.closest(".photo-box").id);
      var note = box
        ? warn(box, "Das Foto wurde nicht gespeichert: Das Teil hat schon so viele Fotos wie möglich.")
        : warn(document.getElementById("runde"), "Das Foto wurde nicht gespeichert: Das Teil steht "
          + "nicht mehr auf der Liste.");
      note.scrollIntoView({ block: "center" });
      return;
    }
    field.files = old.files;
    window.htmx.process(field); // Von selbst verdrahtet htmx es erst kurz nach dem Austausch.
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }

  document.addEventListener("htmx:beforeSwap", function (event) {
    kept = [];
    keptBoxes = [];
    var round = event.detail.target;
    if (round.matches(".photo-box") && document.querySelector("form.htmx-request")) {
      newer.push(round.id);
    }
    if (round.id !== "runde" || !event.detail.shouldSwap) return;
    var sent = event.detail.requestConfig.elt;
    round.addEventListener("change", handOver);
    keptBoxes = Array.from(round.querySelectorAll(".photo-box")).filter(function (box) {
      return ahead(box, sent);
    });
    newer = [];
    round.querySelectorAll("form.result-form").forEach(function (form) {
      var fields = unsaved(form);
      if (!fields.length) return;
      kept.push({
        id: commentField(form).id,
        fields: fields,
        sent: form === sent,
        lock: lockText(form),
        stored: stored(form),
      });
    });
  });

  document.addEventListener("htmx:afterSwap", function () {
    var entries = kept;
    var boxes = keptBoxes;
    kept = [];
    keptBoxes = [];
    boxes.forEach(function (box) {
      var fresh = document.getElementById(box.id);
      if (fresh) fresh.replaceWith(box);
    });
    if (!entries.length) return;
    var saved = document.querySelector("#runde .messages .success") !== null;
    entries.forEach(function (entry) {
      if (!(entry.sent && saved)) restore(entry);
    });
  });

  var form = document.getElementById("scan-form");
  if (!form) return;
  var input = form.querySelector('input[name="ei"]');
  var video = document.getElementById("camera");
  var start = document.getElementById("camera-start");
  var stop = document.getElementById("camera-stop");
  var status = document.getElementById("camera-status");
  var canvas = document.createElement("canvas");
  var context = canvas.getContext("2d", { willReadFrequently: true });
  var stream = null;
  var timer = null;
  var detector = null;
  var last = "";
  var lastAt = 0;

  // Nach jedem Hinzufügen: Feld leeren, bereit für das nächste Teil.
  form.addEventListener("htmx:afterRequest", function () {
    input.value = "";
    input.focus();
  });

  function found(value) {
    if (!value) return;
    var now = Date.now();
    if (value === last && now - lastAt < 3000) return; // derselbe Code noch im Bild
    last = value;
    lastAt = now;
    input.value = value;
    form.requestSubmit();
  }

  function scan() {
    if (!stream || video.readyState < 2) return;
    if (detector) {
      detector.detect(video).then(function (codes) {
        if (codes.length) found(codes[0].rawValue);
      }).catch(function () {});
      return;
    }
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    var image = context.getImageData(0, 0, canvas.width, canvas.height);
    var code = window.jsQR(image.data, image.width, image.height, { inversionAttempts: "dontInvert" });
    if (code) found(code.data);
  }

  function halt() {
    if (timer) window.clearInterval(timer);
    timer = null;
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
    stream = null;
    video.hidden = true;
    stop.hidden = true;
    start.hidden = false;
    status.textContent = "";
  }

  start.addEventListener("click", function () {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      status.textContent = "Kamera nicht verfügbar (nur über HTTPS). Bitte die EI eingeben.";
      return;
    }
    navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false })
      .then(function (media) {
        stream = media;
        video.srcObject = media;
        video.hidden = false;
        start.hidden = true;
        stop.hidden = false;
        status.textContent = "Kamera läuft: QR-Etikett ins Bild halten.";
        if ("BarcodeDetector" in window) {
          detector = new window.BarcodeDetector({ formats: ["qr_code"] });
        }
        return video.play();
      })
      .then(function () { timer = window.setInterval(scan, 250); })
      .catch(function () {
        halt();
        status.textContent = "Kamera nicht freigegeben. Bitte die EI eingeben.";
      });
  });
  stop.addEventListener("click", halt);
  window.addEventListener("pagehide", halt);
})();
