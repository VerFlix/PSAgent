// Theken-Anmeldung (#172): persönliche QR-Karte mit der Kamera lesen. Erkennung mit dem
// eingebauten BarcodeDetector, sonst mit jsQR (lokal, ohne Netz).
//
// Anders als bei den Teile-Etiketten schickt der Scan nichts ab: Die PIN fehlt noch. Die Kennung
// der Karte ist geheim. Sie kommt nur in das verdeckte Feld, nie in eine Meldung, die Adresse
// oder die Konsole. Ob sie gilt, prüft allein der Server (`accounts.counter`).
(function () {
  "use strict";

  var PREFIX = "PSAGENT-THEKE:"; // wie accounts.counter.QR_PREFIX
  var box = document.querySelector("[data-counter-scan]");
  var code = document.getElementById("id_code");
  var pin = document.getElementById("id_pin");
  if (!box || !code || !pin) return;
  var start = box.querySelector("[data-camera-start]");
  var stop = box.querySelector("[data-camera-stop]");
  var status = box.querySelector("[data-camera-status]");
  var video = box.querySelector("video");
  var canvas = document.createElement("canvas");
  var context = canvas.getContext("2d", { willReadFrequently: true });
  var stream = null;
  var timer = null;
  var detector = null;

  // Nur bei Änderung schreiben: Sonst liest ein Screenreader denselben Hinweis immer wieder vor.
  function tell(text) {
    if (status.textContent !== text) status.textContent = text;
  }

  function halt() {
    if (timer) window.clearInterval(timer);
    timer = null;
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
    stream = null;
    video.srcObject = null;
    video.hidden = true;
    stop.hidden = true;
    start.hidden = false;
    start.disabled = false;
  }

  function found(value) {
    if (!value || !stream) return;
    if (value.indexOf(PREFIX) !== 0) {
      // Die Kamera läuft weiter: einfach die richtige Karte davorhalten.
      tell("Das ist keine QR-Karte für die Theke (vielleicht ein Teile-Etikett). "
        + "Bitte die persönliche Karte ins Bild halten.");
      return;
    }
    halt();
    code.value = value;
    tell("QR-Code gelesen. Jetzt die PIN eingeben.");
    pin.focus();
  }

  function scan() {
    if (!stream || video.readyState < 2) return;
    if (detector) {
      detector.detect(video).then(function (codes) {
        if (codes.length) found(codes[0].rawValue);
      }).catch(function () { detector = null; }); // ab dem nächsten Bild mit jsQR
      return;
    }
    if (!window.jsQR) return;
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    var image = context.getImageData(0, 0, canvas.width, canvas.height);
    var result = window.jsQR(image.data, image.width, image.height, { inversionAttempts: "dontInvert" });
    if (result) found(result.data);
  }

  // Der eingebaute Detektor, wenn er QR-Codes kann; sonst null, dann liest jsQR.
  function builtIn() {
    if (!("BarcodeDetector" in window)) return Promise.resolve(null);
    return window.BarcodeDetector.getSupportedFormats()
      .then(function (formats) {
        if (formats.indexOf("qr_code") < 0) return null;
        return new window.BarcodeDetector({ formats: ["qr_code"] });
      })
      .catch(function () { return null; });
  }

  start.addEventListener("click", function () {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      tell("Kamera nicht verfügbar (nur über HTTPS). Bitte den Handscanner nutzen oder mit "
        + "Passwort anmelden.");
      return;
    }
    var opened = null;
    start.disabled = true; // ein Antippen genügt, auch solange der Browser nach der Freigabe fragt
    builtIn()
      .then(function (available) {
        detector = available;
        // Rückkamera bevorzugt, nicht erzwungen: Ohne sie nimmt der Browser die Frontkamera.
        return navigator.mediaDevices.getUserMedia({
          video: { facingMode: "environment" }, audio: false,
        });
      })
      .then(function (media) {
        opened = stream = media;
        video.srcObject = media;
        video.hidden = false;
        start.hidden = true;
        stop.hidden = false;
        tell("Kamera läuft: QR-Karte ins Bild halten.");
        return video.play();
      })
      .then(function () { if (stream === opened) timer = window.setInterval(scan, 250); })
      .catch(function () {
        // „Kamera beenden“ während des Starts bricht play() ab; das ist kein Fehler.
        if (opened && stream !== opened) return;
        halt();
        tell("Kamera nicht freigegeben. Bitte den Handscanner nutzen oder mit Passwort anmelden.");
      });
  });
  stop.addEventListener("click", function () {
    halt();
    tell("");
  });
  window.addEventListener("pagehide", halt);
})();
