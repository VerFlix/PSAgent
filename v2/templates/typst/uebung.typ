// Übungsinstanz (#226): Band oben auf jeder Seite. `core/typeset.py` setzt es um jede Vorlage.
#let uebung(text-band, body) = {
  set page(foreground: place(top + center, dy: 3mm, box(
    fill: rgb("#ffd24d"), stroke: 0.6pt + black, inset: (x: 6pt, y: 3pt),
    text(size: 8pt, weight: "bold", fill: black, text-band),
  )))
  body
}
