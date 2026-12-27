// Unterschrift mit Finger, Stift oder Maus (Parität 14, 17). Die Striche landen als JSON
// ([[[x, y], …], …], ganzzahlig in Canvas-Koordinaten) im versteckten Feld des Formulars.
// Kommt das Formular mit einem Fehler zurück, stehen sie dort noch und werden wieder gezeichnet:
// Zu sehen ist immer genau die Unterschrift, die mitgeschickt wird (#273).
(function () {
  "use strict";

  function setup(canvas) {
    var input = document.getElementById(canvas.dataset.signatureFor);
    var context = canvas.getContext("2d");
    var strokes = stored();
    var current = null;
    context.lineWidth = 2;
    context.lineCap = "round";
    context.strokeStyle = "#111";

    function stored() {
      try {
        var value = JSON.parse(input.value || "[]");
        return Array.isArray(value) ? value : [];
      } catch (error) {
        return [];
      }
    }

    function line(from, to) {
      context.beginPath();
      context.moveTo(from[0], from[1]);
      context.lineTo(to[0], to[1]);
      context.stroke();
    }

    function point(event) {
      var box = canvas.getBoundingClientRect();
      return [
        Math.round(((event.clientX - box.left) * canvas.width) / box.width),
        Math.round(((event.clientY - box.top) * canvas.height) / box.height),
      ];
    }

    function save() {
      input.value = strokes.length ? JSON.stringify(strokes) : "";
    }

    strokes.forEach(function (stroke) {
      for (var i = 1; i < stroke.length; i += 1) line(stroke[i - 1], stroke[i]);
    });

    canvas.addEventListener("pointerdown", function (event) {
      event.preventDefault();
      canvas.setPointerCapture(event.pointerId);
      current = [point(event)];
      strokes.push(current);
    });
    canvas.addEventListener("pointermove", function (event) {
      if (!current) {
        return;
      }
      var next = point(event);
      line(current[current.length - 1], next);
      current.push(next);
    });
    ["pointerup", "pointercancel"].forEach(function (name) {
      canvas.addEventListener(name, function () {
        current = null;
        save();
      });
    });

    var clear = document.querySelector('[data-signature-clear="' + input.id + '"]');
    if (clear) {
      clear.addEventListener("click", function () {
        strokes = [];
        context.clearRect(0, 0, canvas.width, canvas.height);
        save();
      });
    }
  }

  document.querySelectorAll("canvas[data-signature-for]").forEach(setup);
})();
