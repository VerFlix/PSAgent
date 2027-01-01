// Inventur (#227): scannen mit dem Handy, auch ohne Empfang.
// Jeder Scan kommt zuerst in den Speicher des Geräts (localStorage) und geht dann einzeln an den
// Server. Gelöscht wird er hier erst, wenn der Server ihn bestätigt hat. Eine eigene Kennung je
// Scan sorgt dafür, dass ein doppelt geschickter nicht doppelt zählt. Lädt jemand die Seite neu oder
// schließt sie, geht es beim nächsten Öffnen weiter.
(function () {
  "use strict";

  var page = document.getElementById("inventur");
  if (!page) return;
  var form = document.getElementById("inventur-form");
  var field = document.getElementById("inventur-ei");
  var list = document.getElementById("inventur-liste");
  var state = document.getElementById("inventur-stand");
  var total = document.getElementById("inventur-zahl");
  var RETRY = 5000; // ms bis zum nächsten Versuch
  var PATIENCE = 15000; // ms, die eine Antwort dauern darf
  var SHOWN = 30; // so viele fertige Scans bleiben in der Liste
  var ROOT = "psagent-inventur:";
  var PREFIX = ROOT + page.dataset.user + ":" + page.dataset.stocktake + ":";

  // --- Speicher: ein Eintrag je Scan, damit sich zwei offene Seiten nicht überschreiben ---
  var memory = {}; // was sich nicht speichern ließ (Speicher voll oder gesperrt)

  function keys(prefix) {
    try {
      return Object.keys(window.localStorage).filter(function (key) {
        return key.startsWith(prefix);
      });
    } catch (error) {
      return [];
    }
  }

  function waiting() {
    var items = keys(PREFIX).map(function (key) {
      try {
        return JSON.parse(window.localStorage.getItem(key));
      } catch (error) {
        return null;
      }
    }).concat(Object.values(memory));
    return items.filter(Boolean).sort(function (a, b) { return a.at < b.at ? -1 : 1; });
  }

  function keep(item) {
    try {
      window.localStorage.setItem(PREFIX + item.token, JSON.stringify(item));
      delete memory[item.token];
    } catch (error) {
      memory[item.token] = item;
    }
  }

  function forget(item) {
    delete memory[item.token];
    try {
      window.localStorage.removeItem(PREFIX + item.token);
    } catch (error) { /* dort steht dann auch nichts */ }
  }

  function newToken() {
    if (window.crypto.randomUUID) return window.crypto.randomUUID();
    var bytes = window.crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, function (byte) {
      return byte.toString(16).padStart(2, "0");
    }).join("");
  }

  // --- Anzeige ---
  function show(item, title, text, tone) {
    var row = list.querySelector('[data-token="' + item.token + '"]');
    if (!row) {
      row = document.createElement("li");
      row.dataset.token = item.token;
      list.prepend(row);
    }
    var head = document.createElement("strong");
    head.textContent = title;
    row.className = "message " + tone;
    row.replaceChildren(head, text);
    var done = list.querySelectorAll("li:not([data-open])");
    for (var i = SHOWN; i < done.length; i += 1) done[i].remove();
    return row;
  }

  function showWaiting(item) {
    show(item, item.ei, "Wird übertragen …", "").dataset.open = "";
  }

  // Nach dem Ende der Inventur gescannt: bleibt stehen, bis jemand es gelesen hat.
  function showLate(item) {
    var row = show(item, item.ei, item.late + " ", "error");
    row.dataset.open = "";
    var button = document.createElement("button");
    button.type = "button";
    button.textContent = "Verstanden, entfernen";
    button.addEventListener("click", function () {
      forget(item);
      row.remove();
      report();
    });
    row.append(button);
  }

  // --- Ergänzen: Größe, Etikett, Foto. Anders als ein Scan wartet das nicht auf Empfang; die Zeile
  // sagt, ob es geklappt hat, und der Knopf bleibt für den nächsten Versuch stehen. ---
  function supplement(url, data, line, control, done) {
    control.disabled = true;
    line.textContent = "Wird gespeichert …";
    request(url, data).then(function (result) {
      if (result.answer) return result;
      throw new Error(result.status);
    }).then(function (result) {
      line.textContent = result.answer.text;
      if (result.status === 200) done();
      else control.disabled = false;
    }, function () {
      line.textContent = "Nicht gespeichert: keine Verbindung oder abgemeldet. Bitte noch einmal.";
      control.disabled = false;
    });
  }

  function offer(row, answer) {
    var box = document.createElement("div");
    var line = document.createElement("span");
    box.className = "scan-extra";
    line.setAttribute("role", "status");
    var choices = document.getElementById("inventur-groessen");
    if (answer.size_url && choices) {
      var select = document.createElement("select");
      select.setAttribute("aria-label", "Größe für " + answer.title);
      select.append(choices.content.cloneNode(true));
      select.addEventListener("change", function () {
        if (!select.value) return;
        supplement(answer.size_url, { groesse: select.value }, line, select, function () {});
      });
      box.append(select);
    }
    if (answer.label_url) {
      var label = document.createElement("button");
      label.type = "button";
      label.textContent = "Etikett vormerken";
      label.addEventListener("click", function () {
        supplement(answer.label_url, {}, line, label, function () { label.remove(); });
      });
      box.append(label);
    }
    if (answer.photo_url) {
      var photo = document.createElement("a");
      photo.href = answer.photo_url;
      photo.target = "_blank"; // die Scan-Seite bleibt offen
      photo.rel = "noopener";
      photo.textContent = "Foto fehlt";
      photo.className = "button";
      box.append(photo);
    }
    if (!box.childElementCount) return;
    box.append(line);
    row.append(box);
  }

  var trouble = ""; // warum gerade nichts übertragen wird

  function report() {
    var open = waiting().filter(function (item) { return !item.late; }).length;
    state.hidden = false;
    state.className = "message" + (open && trouble ? " warning" : "");
    if (!open) state.textContent = "Alles übertragen.";
    else {
      state.textContent = (open === 1 ? "1 Scan wartet" : open + " Scans warten")
        + " auf die Übertragung." + (trouble ? " " + trouble : "");
    }
    if (Object.keys(memory).length) {
      state.textContent += " Der Speicher dieses Geräts ist nicht nutzbar: Bitte die Seite offen lassen.";
    }
  }

  // --- Übertragen: immer nur einer zur Zeit, der älteste zuerst ---
  var busy = false;
  var tries = {}; // gescheiterte Versuche je Scan
  var timer = null;

  function later() {
    window.clearTimeout(timer);
    timer = window.setTimeout(send, RETRY);
  }

  function post(item) {
    return request(page.dataset.url, { ei: item.ei, client_id: item.token, at: item.at });
  }

  function request(url, values) {
    var data = new FormData();
    Object.keys(values).forEach(function (name) { data.append(name, values[name]); });
    var stop = new AbortController();
    var clock = window.setTimeout(function () { stop.abort(); }, PATIENCE);
    return window.fetch(url, {
      method: "POST",
      body: data,
      signal: stop.signal,
      headers: {
        Accept: "application/json",
        "HX-Request": "true", // abgemeldet: 401 statt der Anmeldeseite
        "X-CSRFToken": document.querySelector('meta[name="csrf-token"]').content,
      },
    }).then(function (response) {
      if (![200, 400, 409].includes(response.status)) return { status: response.status };
      return response.json().then(function (answer) {
        return { status: response.status, answer: answer };
      });
    }).finally(function () { window.clearTimeout(clock); });
  }

  // Ob es mit dem nächsten Scan gleich weitergeht.
  function settle(item, status, answer) {
    if (answer) {
      trouble = "";
      total.textContent = answer.count;
      if (status === 409) {
        item.late = answer.text;
        keep(item);
        showLate(item);
        return true;
      }
      forget(item);
      var row = show(item, answer.title, answer.text, answer.tone);
      delete row.dataset.open;
      offer(row, answer);
      if (answer.tone !== "success" && navigator.vibrate) navigator.vibrate([80, 60, 80]);
      return true;
    }
    if (status === 401) trouble = "Du bist abgemeldet. Bitte die Seite neu laden und anmelden.";
    else if (status === 403) trouble = "Der Server weist sie ab. Bitte die Seite neu laden.";
    else trouble = "Der Server meldet einen Fehler. Es wird weiter versucht.";
    return false;
  }

  function send() {
    window.clearTimeout(timer);
    if (busy) return;
    var open = waiting().filter(function (item) { return !item.late; });
    // Scheitert der Server an einem einzelnen Scan, sollen die übrigen trotzdem durchkommen.
    open.sort(function (a, b) { return (tries[a.token] || 0) - (tries[b.token] || 0); });
    var item = open[0];
    if (!item) {
      trouble = "";
      report();
      return;
    }
    busy = true;
    post(item).then(function (result) {
      return settle(item, result.status, result.answer);
    }, function () {
      trouble = "Keine Verbindung. Du kannst weiter scannen, es wird nachgeholt.";
      return false;
    }).then(function (next) {
      busy = false;
      if (next) send();
      else {
        tries[item.token] = (tries[item.token] || 0) + 1;
        later();
      }
      report();
    });
  }
  // --- Scannen ---
  // Was erkennbar kein Etikett ist, kommt gar nicht erst in den Speicher: die QR-Karte der Theke
  // (Zugangsdaten) und der Mitgliedsausweis (Geburtsdatum). Der Server prüft das noch einmal.
  function refused(text) {
    if (/^psagent-theke:/i.test(text)) return "Das ist eine QR-Karte für die Theke, kein Etikett.";
    if (text.includes("://") && !text.includes("/q/")) {
      return "Das ist ein Link, aber kein Etikett von PSAgent.";
    }
    if (text.includes("*")) return "Das ist ein Mitgliedsausweis, kein Etikett.";
    return "";
  }

  function readable(text) {
    var marker = text.lastIndexOf("/q/");
    if (marker < 0) return text;
    try {
      return decodeURIComponent(text.slice(marker + 3));
    } catch (error) {
      return text.slice(marker + 3);
    }
  }

  function count(raw) {
    var text = raw.trim();
    if (!text) return;
    var item = { token: newToken(), ei: readable(text), at: new Date().toISOString() };
    var problem = refused(text);
    if (problem) {
      show(item, "Nicht gezählt", problem, "error");
      return;
    }
    keep(item);
    showWaiting(item);
    report();
    send();
  }

  if (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      count(field.value);
      field.value = "";
    });
  }

  // --- Kamera: bleibt an, bis sie jemand beendet ---
  var video = document.getElementById("inventur-video");
  var start = document.getElementById("inventur-kamera");
  var end = document.getElementById("inventur-kamera-aus");
  var status = document.getElementById("inventur-kamera-stand");
  var canvas = document.createElement("canvas");
  var context = canvas.getContext("2d", { willReadFrequently: true });
  var stream = null;
  var ticker = null;
  var detector = null;
  var seen = { code: "", at: 0 };

  function found(value) {
    if (!value) return;
    var now = Date.now();
    var same = value === seen.code && now - seen.at < 3000;
    seen = { code: value, at: now }; // solange es im Bild bleibt, zählt es nicht neu
    if (same) return;
    if (navigator.vibrate) navigator.vibrate(60);
    count(value);
  }

  function read() {
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    var image = context.getImageData(0, 0, canvas.width, canvas.height);
    var code = window.jsQR(image.data, image.width, image.height, { inversionAttempts: "dontInvert" });
    if (code) found(code.data);
  }

  function look() {
    if (!stream || video.readyState < 2) return;
    if (!detector) {
      read();
      return;
    }
    detector.detect(video).then(function (codes) {
      if (codes.length && stream) found(codes[0].rawValue);
    }).catch(function () { detector = null; }); // kann das Gerät es doch nicht, übernimmt jsQR
  }

  function halt() {
    window.clearInterval(ticker);
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
    stream = null;
    video.hidden = true;
    end.hidden = true;
    start.hidden = false;
    status.textContent = "";
  }

  function pickDetector() {
    if (!("BarcodeDetector" in window)) return Promise.resolve(null);
    return window.BarcodeDetector.getSupportedFormats().then(function (formats) {
      return formats.includes("qr_code")
        ? new window.BarcodeDetector({ formats: ["qr_code"] }) : null;
    }).catch(function () { return null; });
  }

  function open() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      status.textContent = "Kamera nicht verfügbar (nur über HTTPS). Bitte die EI eingeben.";
      return;
    }
    start.hidden = true;
    Promise.all([
      navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false }),
      pickDetector(),
    ]).then(function (ready) {
      stream = ready[0];
      detector = ready[1];
      video.srcObject = stream;
      video.hidden = false;
      end.hidden = false;
      status.textContent = "Kamera läuft: ein Etikett nach dem anderen ins Bild halten.";
      return video.play();
    }).then(function () {
      ticker = window.setInterval(look, 200);
    }).catch(function () {
      halt();
      status.textContent = "Kamera nicht freigegeben. Bitte die EI eingeben.";
    });
  }

  if (start) {
    start.addEventListener("click", open);
    end.addEventListener("click", halt);
    window.addEventListener("pagehide", halt);
  }

  // --- Beginn ---
  waiting().forEach(function (item) { (item.late ? showLate : showWaiting)(item); });
  // Scans einer anderen Person oder Inventur auf diesem Gerät gehen nur mit deren Seite weiter.
  var others = keys(ROOT).filter(function (key) { return !key.startsWith(PREFIX); });
  var foreign = others.filter(function (key) {
    return !key.startsWith(ROOT + page.dataset.user + ":");
  }).length;
  var note = document.getElementById("inventur-fremd");
  note.hidden = !others.length;
  if (foreign) {
    note.textContent = "Auf diesem Gerät warten noch " + foreign + " Scans einer anderen Person. "
      + "Sie gehen erst weiter, wenn sie sich hier anmeldet und die Inventur öffnet.";
  } else if (others.length) {
    // Dort werden sie übertragen oder, wenn die Inventur beendet ist, als nicht gezählt gezeigt.
    var link = document.createElement("a");
    link.href = page.dataset.url.replace(/\d+\/scan\/$/, others[0].split(":")[2] + "/");
    link.textContent = "Dort ansehen";
    note.replaceChildren("Auf diesem Gerät liegen noch " + others.length
      + " Scans aus einer anderen Inventur, die nicht übertragen wurden. ", link);
  }
  window.addEventListener("online", send);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) send(); });
  window.addEventListener("beforeunload", function (event) {
    if (Object.keys(memory).length) event.preventDefault();
  });
  send();
})();
