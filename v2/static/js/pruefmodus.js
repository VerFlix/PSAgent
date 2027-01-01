// Prüfmodus (Parität 7, ein Teil je Bildschirm: #287). Ohne dieses Skript geht alles über
// Formulare und Links; hier kommen dazu:
// 1. Eingaben und Fotos behalten, wenn ein Scan ein anderes Teil öffnet (#269),
// 2. Handscanner und die Tasten 1, 2, 3 und Enter unterscheiden,
// 3. QR-Codes mit der Kamera lesen: mit dem eingebauten BarcodeDetector, sonst mit jsQR (lokal,
//    ohne Netz). Der QR-Code enthält „…/q/<EI>“; der Server nimmt die EI daraus.
(function () {
  "use strict";

  var mode = document.getElementById("pruefmodus");
  if (!mode) return;
  var scanForm = document.getElementById("scan-form");
  var scanInput = document.getElementById("scan-ei");

  function round() { return document.getElementById("runde"); }
  function resultForm() { return document.querySelector("#runde form.result-form"); }

  // Schnellwahl für „nächste Prüfung“: setzt das Datumsfeld im selben Formular.
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-set-date]");
    if (!button || !button.form) return;
    button.form.querySelector('input[type="date"]').value = button.dataset.setDate;
  });

  // „Alle in Ordnung“ beantwortet die offenen Prüfpunkte (#235); was schon gewählt ist, bleibt. Der
  // Fokus geht zum Ergebnis, damit danach die Tasten 1, 2, 3 und Enter gelten und nicht der Knopf.
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-checks-ok]");
    if (!button) return;
    button.form.querySelectorAll(".check-row").forEach(function (row) {
      if (!row.querySelector("input:checked")) row.querySelector('input[value="ok"]').checked = true;
    });
    button.form.querySelector('input[name="outcome"]').focus();
  });

  // --- 1. Eingaben behalten ---
  // Auf dem Bildschirm steht nur ein Teil. Was dort eingetragen, aber nicht gespeichert ist,
  // bleibt hier im Speicher der Seite, bis das Teil wieder zu sehen ist. Dabei gilt:
  // - Ist das Teil inzwischen gesperrt, muss das Ergebnis neu gewählt werden; „in Ordnung“ höbe
  //   die Sperre sonst mit einem Kommentar auf, der nichts mit ihr zu tun hat.
  // - Hat ein anderes Gerät ein Ergebnis gespeichert, gilt dessen Stand, nicht eine Mischung.
  var drafts = {};
  var picked = false; // Ergebnis auf diesem Bildschirm von Hand gewählt, nicht wiederhergestellt
  var swap = null; // was vor dem laufenden Austausch zu sehen war
  var run = null; // schnelle Zeichenfolge (Teil 2)
  var timer = null;
  var seen = null; // zuletzt gelesener QR-Code und sein Teil (Teil 3)

  function unsaved(form) {
    return Array.from(form.elements).filter(function (field) {
      if (field.type === "radio") return field.checked && !field.defaultChecked;
      return /^(date|text)$/.test(field.type) && field.value !== field.defaultValue;
    }).map(function (field) {
      return { name: field.name, value: field.value, radio: field.type === "radio" };
    });
  }

  function keep(form) {
    var fields = unsaved(form);
    delete drafts[form.dataset.part];
    if (fields.length) {
      drafts[form.dataset.part] = {
        fields: fields, lock: form.dataset.lock, result: form.dataset.result,
      };
    }
  }

  function note(form, text, role) {
    var line = document.createElement("p");
    line.className = "message warning";
    line.setAttribute("role", role);
    line.textContent = text;
    form.prepend(line);
  }

  function restore(form, returning) {
    var draft = drafts[form.dataset.part];
    if (!draft) return;
    delete drafts[form.dataset.part];
    if (draft.result !== form.dataset.result) {
      note(form, "Dieses Ergebnis wurde inzwischen an anderer Stelle geändert. Hier steht der neue "
        + "Stand; nicht gespeicherte Eingaben bitte neu eintragen.", "alert");
      return;
    }
    var newLock = form.dataset.lock && form.dataset.lock !== draft.lock;
    draft.fields.forEach(function (old) {
      if (old.name === "outcome" && newLock) return;
      var radio = old.radio ? '[value="' + old.value + '"]' : "";
      var field = form.querySelector('[name="' + old.name + '"]' + radio);
      if (!field) return; // den Prüfpunkt gibt es in der neuen Fassung nicht mehr
      if (old.radio) field.checked = true;
      else field.value = old.value;
    });
    if (returning) note(form, "Eingaben von vorhin, noch nicht gespeichert.", "status");
  }

  // Mangel und Aussondern brauchen einen Kommentar, ein gesperrtes Teil immer; der Browser hält
  // dann schon vor dem Abschicken an. Maßgeblich prüft der Server. Prüfpunkte haben ihr eigenes Feld.
  function requireComment(form) {
    var choice = form.querySelector('input[name="outcome"]:checked');
    form.querySelector('input[name="comment"]').required =
      Boolean(form.dataset.lock || (choice && "needsComment" in choice.dataset));
    form.querySelectorAll(".check-row").forEach(function (row) {
      row.querySelector('input[type="text"]').required =
        Boolean(row.querySelector("[data-needs-comment]:checked"));
    });
  }

  document.addEventListener("change", function (event) {
    if (event.target.name === "outcome") picked = true;
    else if (!event.target.closest(".check-row")) return;
    requireComment(event.target.form);
  });

  function markDrafts() {
    Object.keys(drafts).forEach(function (part) {
      var row = round().querySelector('[data-row="' + part + '"]');
      if (!row) {
        delete drafts[part]; // von der Liste genommen
        return;
      }
      var mark = document.createElement("span");
      mark.className = "status status-new";
      mark.textContent = "Eingaben nicht gespeichert";
      if (row.cells) row.cells[1].append(" ", mark);
      else row.querySelector("a").after(mark);
    });
  }

  // Adresse, Scanfeld und Schalter „Fotos anzeigen“ zeigen auf das Teil, das zu sehen ist.
  function follow() {
    var section = round();
    window.history.replaceState(window.history.state, "", section.dataset.url);
    scanForm.elements.teil.value = section.dataset.part;
    var back = mode.querySelector('.switch-form input[name="next"]');
    if (back) back.value = section.dataset.url;
  }

  // Fotos gehören zu dem Teil, bei dem sie gewählt wurden, auch wenn inzwischen ein anderes zu sehen
  // ist. Dann gehen sie ohne den Fotokasten an den Server, und eine Zeile oben sagt, was daraus
  // wurde. Drei Fälle: Die Auswahl war beim Wechsel noch offen, das Hochladen lief noch, oder es
  // war gescheitert und das Foto stand noch im Feld.
  var photoStatus = document.getElementById("photo-status");
  var owners = new WeakMap(); // Dateifeld → Teil, gemerkt beim Öffnen der Auswahl
  var chooser = null; // hält das Feld fest, solange die Auswahl offen ist
  var uploads = new WeakMap(); // Dateifeld → laufende Anfrage
  var carried = []; // Fotos, die „Speichern“ selbst mitgenommen hat

  function files(form) {
    return Array.from(form.querySelectorAll('input[type="file"]')).flatMap(function (field) {
      return Array.from(field.files);
    });
  }

  function ownerOf(field) {
    return {
      part: field.form.dataset.part,
      name: round().querySelector("[data-focus]").textContent.trim().replace(/\s+/g, " "),
      url: field.getAttribute("hx-post"),
    };
  }

  function photoLines(state) {
    return Array.from(photoStatus.querySelectorAll('[data-state="' + state + '"]'));
  }

  function tell(owner, state, text) {
    var line = photoStatus.querySelector('[data-part="' + owner.part + '"]');
    if (!line) {
      line = document.createElement("p");
      line.dataset.part = owner.part;
      photoStatus.append(line);
    }
    line.dataset.state = state;
    line.className = state === "error" ? "message error" : "message";
    line.textContent = "Foto zu " + owner.name + " " + text;
  }

  // Erfolge verschwinden mit dem nächsten Teil, Fehler erst, wenn ihr Teil wieder zu sehen ist.
  function clearPhotoStatus(part) {
    photoLines("done").concat(photoLines("error").filter(function (line) {
      return line.dataset.part === part;
    })).forEach(function (line) { line.remove(); });
  }

  function watch(request, owner) {
    tell(owner, "busy", "wird gespeichert …");
    request.addEventListener("loadend", function () {
      var answer = new DOMParser().parseFromString(request.responseText, "text/html");
      var box = answer.querySelector(".photo-box"); // fehlt etwa nach dem Abmelden
      if (!box) {
        tell(owner, "error", "nicht gespeichert. Bitte dort noch einmal auswählen.");
        return;
      }
      var errors = Array.from(box.querySelectorAll(".message.error")).map(function (error) {
        return error.textContent;
      });
      if (errors.length) tell(owner, "error", "nicht gespeichert: " + errors.join(" "));
      else tell(owner, "done", "gespeichert.");
      // Ist das Teil schon wieder zu sehen, erscheint das Foto auch im Kasten.
      var shown = document.getElementById(box.id);
      if (!shown || shown.matches(".htmx-request") || shown.querySelector(".htmx-request")) return;
      window.htmx.swap(shown, box.outerHTML, { swapStyle: "outerHTML" });
    });
  }

  function deliver(owner, photos) {
    var data = new FormData();
    data.append("csrfmiddlewaretoken", scanForm.elements.csrfmiddlewaretoken.value);
    photos.forEach(function (photo) { data.append("foto", photo); });
    var request = new XMLHttpRequest();
    request.open("POST", owner.url);
    request.setRequestHeader("HX-Request", "true");
    watch(request, owner);
    request.send(data);
  }

  // Vor dem Austausch: was in den Dateifeldern steht und noch nicht beim Server ist.
  function rescue(form) {
    form.querySelectorAll('input[type="file"]').forEach(function (field) {
      var request = uploads.get(field);
      var left = Array.from(field.files).filter(function (file) { return !carried.includes(file); });
      if (request && request.readyState !== 4) watch(request, ownerOf(field));
      else if (left.length) deliver(ownerOf(field), left);
    });
  }

  function chosenLate(event) {
    var field = event.target;
    if (field.isConnected || !field.files.length) return; // sonst lädt htmx das Foto hoch
    deliver(owners.get(field), Array.from(field.files));
  }

  document.addEventListener("click", function (event) {
    var field = event.target;
    if (event.defaultPrevented || !field.matches('#runde input[type="file"]')) return;
    chooser = field;
    owners.set(chooser, ownerOf(chooser));
    chooser.addEventListener("change", chosenLate);
  });

  document.addEventListener("htmx:beforeSend", function (event) {
    var source = event.detail.elt;
    if (source === resultForm()) carried = files(source);
    if (!source.matches('#runde input[type="file"]')) return;
    uploads.set(source, event.detail.xhr);
    clearPhotoStatus(source.form.dataset.part);
  });

  window.addEventListener("beforeunload", function (event) {
    if (photoLines("busy").length) event.preventDefault();
  });

  // Bei langsamem Netz warten mehrere Scans auf ihre Antwort (`hx-sync`). htmx läse das Scanfeld
  // erst, wenn der Scan an der Reihe ist, und dann steht dort schon etwas anderes. Deshalb gilt die
  // EI vom Abschicken. Das leere Feld prüft aus demselben Grund das Skript statt htmx.
  var codes = new WeakMap(); // `submit`-Ereignis → EI

  scanForm.noValidate = true;
  document.addEventListener("submit", function (event) {
    if (event.target !== scanForm) return;
    if (!scanForm.reportValidity()) {
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    codes.set(event, scanInput.value);
    if (document.activeElement === scanInput) scanInput.select(); // der nächste Scan überschreibt
  }, true);

  document.addEventListener("htmx:configRequest", function (event) {
    if (event.detail.elt !== scanForm) return;
    event.detail.parameters.ei = codes.get(event.detail.triggeringEvent);
  });

  // Solange eine Antwort für `#runde` aussteht, reihen sich nur Scans ein. Knöpfe und Links aus
  // `#runde` gibt es danach nicht mehr; käme so ein Klick an die Reihe, bliebe htmx an ihm hängen
  // und der Scan dahinter mit. Eingaben gehen dabei nicht verloren (`drafts`).
  var waiting = false;
  var failure = document.getElementById("round-error");

  document.addEventListener("htmx:confirm", function (event) {
    if (waiting && event.detail.target === round() && event.detail.elt !== scanForm) {
      event.preventDefault();
    }
  });

  document.addEventListener("htmx:beforeSend", function (event) {
    if (event.detail.target === round()) waiting = true;
  });

  document.addEventListener("htmx:afterRequest", function (event) {
    if (event.detail.target.id !== "runde") return;
    waiting = false;
    // Ohne Antwort bleibt das vorige Teil stehen; das darf niemand übersehen.
    var status = event.detail.xhr.status;
    failure.hidden = status > 0 && status < 400;
    if (!failure.hidden) failure.scrollIntoView({ block: "nearest" });
  });

  document.addEventListener("htmx:beforeSwap", function (event) {
    if (event.detail.target.id !== "runde" || !event.detail.shouldSwap) return;
    var form = resultForm();
    if (form) {
      keep(form);
      rescue(form);
    }
    window.clearTimeout(timer); // eine Ziffer gilt nicht mehr für das nächste Teil
    swap = {
      part: round().dataset.part,
      code: event.detail.requestConfig.elt === scanForm && event.detail.requestConfig.parameters.ei,
      typing: document.activeElement === scanInput,
    };
  });

  document.addEventListener("htmx:afterSwap", function () {
    if (!swap) return; // etwa nur der Fotokasten
    var before = swap;
    swap = null;
    var section = round();
    var changed = section.dataset.part !== before.part;
    if (changed) picked = false;
    delete drafts[section.dataset.saved];
    if (changed) clearPhotoStatus(section.dataset.part);
    follow();
    var form = resultForm();
    if (form) {
      restore(form, changed);
      requireComment(form);
    } else {
      markDrafts();
    }
    if (before.code) {
      if (seen && seen.code === before.code) seen.part = section.dataset.part;
      if (scanInput.value === before.code) {
        if (before.typing && section.querySelector(".message.error")) {
          scanInput.select(); // vertippt: verbessern oder überschreiben
          return;
        }
        scanInput.value = "";
      } else if (before.typing) {
        return; // im Feld steht schon die nächste EI
      }
    }
    // Der Fokus geht auf die Überschrift: Vorleseprogramme nennen das Teil, und die Tasten gelten.
    if (changed || !section.contains(document.activeElement)) {
      section.querySelector("[data-focus]").focus({ preventScroll: true });
    }
    var top = section.getBoundingClientRect().top;
    if (top < 0 || top > window.innerHeight / 2) section.scrollIntoView();
  });

  follow();
  if (resultForm()) {
    requireComment(resultForm());
    round().querySelector("[data-focus]").focus({ preventScroll: true });
  }

  // --- 2. Handscanner und Tasten ---
  // Ein Handscanner tippt die EI wie eine Tastatur, sehr schnell und mit Enter am Ende. Steht der
  // Cursor nicht im Scanfeld, dürfen Ziffern der EI kein Ergebnis wählen und Enter nichts speichern.
  // Deshalb zählt eine schnelle Folge von Zeichen mit Enter immer als Scan. Eine einzelne 1, 2 oder
  // 3 wählt erst, wenn kein weiteres Zeichen folgt; gespeichert wird mit einem eigenen Enter danach.
  // Das Tempo allein ist nicht sicher genug: Ein langsamer Scanner sieht aus wie getippt. Deshalb
  // schickt Enter in einem Textfeld nie etwas ab, es führt nur zum Knopf. Ein Scanner drückt es nur
  // einmal, oder zweimal ohne Pause (CR und LF).
  var GAP = 150; // ms bis zum nächsten Zeichen derselben Folge
  var TYPED = 50; // ms je Zeichen: Schneller schreibt niemand von Hand.
  var HALT = 500; // ms, die ein Scanner mitten in der EI stocken darf
  var enterAt = -Infinity; // letztes Enter, wenn seitdem kein Zeichen kam

  mode.classList.add("with-keys");

  function textField(target) {
    var field = target.closest("input, select, textarea");
    return field && !/^(radio|checkbox|file)$/.test(field.type) ? field : null;
  }

  // Die Pause vor dem Enter zählt nicht mit: Dort stocken Scanner am ehesten.
  function isScan(typed) {
    var count = typed.text.length;
    if (!typed.field) return count >= 2;
    return count >= 4 && (typed.lastAt - typed.startedAt) / (count - 1) < TYPED;
  }

  // Gehört, was nach dieser Pause kommt, noch zur selben Folge? Eine einzelne Ziffer ist nach `GAP`
  // eine Auswahl, Getipptes im Textfeld ist kein Scan; alles andere darf stocken.
  function goesOn(typed, pause) {
    var patient = typed.field ? isScan(typed) : !typed.digit;
    return pause < (patient ? HALT : GAP);
  }

  function choose(digit) {
    var form = resultForm();
    var radio = form && form.querySelectorAll('input[name="outcome"]')[digit - 1];
    if (!radio) return;
    radio.checked = true;
    radio.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function openPart(code) {
    scanInput.value = code;
    scanForm.requestSubmit();
  }

  function stop(event) {
    event.preventDefault();
    event.stopPropagation();
  }

  function onEnter(event) {
    var typed = run;
    var pause = typed ? event.timeStamp - typed.lastAt : Infinity;
    var again = event.repeat || event.timeStamp - enterAt < GAP;
    run = null;
    enterAt = event.timeStamp;
    window.clearTimeout(timer);
    if (again) {
      stop(event);
      return;
    }
    if (event.target === scanInput) return;
    if (typed && goesOn(typed, pause)) {
      if (isScan(typed)) {
        stop(event);
        if (typed.field) typed.field.value = typed.before; // sonst stünde die EI im Kommentar
        openPart(typed.text);
        return;
      }
      if (!typed.field && (!typed.digit || pause < TYPED)) {
        stop(event);
        return;
      }
      if (typed.digit) choose(typed.digit);
    }
    // Auf Knöpfen und Links macht Enter, was es dort immer macht.
    if (event.target.closest('a, button, summary, input[type="file"]')) return;
    var field = textField(event.target);
    var form = field ? field.form : resultForm();
    var save = form && (form.querySelector("[data-after-photos]")
      || form.querySelector('button[type="submit"]'));
    if (!save) return;
    stop(event);
    if (field) save.focus();
    // Gespeichert wird nur ein Ergebnis, das auf diesem Bildschirm gewählt wurde.
    else if (picked && !save.disabled) form.requestSubmit(save);
  }

  function onCharacter(event) {
    var field = textField(event.target);
    var pause = run ? event.timeStamp - run.lastAt : Infinity;
    window.clearTimeout(timer);
    if (run && run.field === field && goesOn(run, pause)) {
      run.text += event.key;
      run.digit = 0;
    } else {
      // Die Leertaste allein bedient Knöpfe und blättert; nur in einer Folge gehört sie zur EI.
      if (event.key === " " && !field) return;
      var choice = !field && /^[1-3]$/.test(event.key);
      run = {
        text: event.key, digit: choice ? Number(event.key) : 0, field: field,
        before: field && field.value, startedAt: event.timeStamp,
      };
    }
    run.lastAt = event.timeStamp;
    if (field) return;
    event.preventDefault();
    if (run.digit) timer = window.setTimeout(choose, GAP, run.digit);
  }

  document.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && !event.isComposing) {
      onEnter(event);
      return;
    }
    enterAt = -Infinity;
    if (!event.key || event.isComposing || event.target === scanInput) {
      run = null;
    } else if (event.key.length === 1 && !event.repeat && (event.getModifierState("AltGraph")
      || !(event.ctrlKey || event.metaKey || event.altKey))) {
      onCharacter(event);
    }
  }, true);

  // --- 3. Kamera ---
  var video = document.getElementById("camera");
  var start = document.getElementById("camera-start");
  var end = document.getElementById("camera-stop");
  var status = document.getElementById("camera-status");
  var canvas = document.createElement("canvas");
  var context = canvas.getContext("2d", { willReadFrequently: true });
  var stream = null;
  var ticker = null;
  var detector = null;

  function found(value) {
    if (!value) return;
    var now = Date.now();
    // Derselbe Code ist noch im Bild, oder sein Teil steht noch auf dem Bildschirm: nicht neu
    // öffnen. Sonst spränge die Ansicht nach „Speichern und weiter“ zurück.
    if (seen && value === seen.code
      && (now - seen.at < 3000 || round().dataset.part === seen.part)) {
      if (waiting || seen.part !== null) seen.at = now; // kam keine Antwort: nach 3 s noch einmal
      return;
    }
    seen = { code: value, at: now, part: null };
    openPart(value);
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
    if (ticker) window.clearInterval(ticker);
    ticker = null;
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
    stream = null;
    video.hidden = true;
    end.hidden = true;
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
        end.hidden = false;
        status.textContent = "Kamera läuft: QR-Etikett ins Bild halten.";
        if ("BarcodeDetector" in window) {
          detector = new window.BarcodeDetector({ formats: ["qr_code"] });
        }
        return video.play();
      })
      .then(function () { ticker = window.setInterval(scan, 250); })
      .catch(function () {
        halt();
        status.textContent = "Kamera nicht freigegeben. Bitte die EI eingeben.";
      });
  });
  end.addEventListener("click", halt);
  window.addEventListener("pagehide", halt);
})();
