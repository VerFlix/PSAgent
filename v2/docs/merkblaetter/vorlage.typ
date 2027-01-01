// Gemeinsames Aussehen der Merkblätter (#164). Nur Schwarz und Weiß, eine Seite A4.
//
// knopf[…]  Knopf oder Link, den man antippt: genau die Wörter vom Bildschirm
// feld[…]   Feld, Häkchen, Überschrift oder Formular: ebenfalls genau die Wörter
// Beides prüft tests/test_merkblaetter.py gegen die App. Darum darin nur reinen Text schreiben.

#let knopf(t) = {
  box(stroke: 0.8pt, radius: 2.5pt, inset: (x: 3pt), outset: (y: 2.6pt), text(weight: "bold", t))
  h(1.5pt) // sonst verdeckt der Rahmen ein Komma oder einen Punkt dahinter
}
#let feld(t) = [„#text(weight: "bold", t)“]

// Ein Abschnitt: schwarzer Balken, darunter die Schritte. Jeder Schritt ist eine eigene Zeile „+ …“.
#let abschnitt(titel, inhalt) = block(width: 100%, below: 10pt)[
  #block(fill: black, width: 100%, inset: (x: 6pt, y: 4.5pt), below: 7pt, text(
    fill: white,
    weight: "bold",
    size: 1.1em,
    titel,
  ))
  #inhalt
]

#let wichtig(inhalt) = block(stroke: 1.5pt, width: 100%, inset: 7pt, below: 10pt, inhalt)

#let leerzeile = box(width: 1fr, line(length: 100%, stroke: 0.6pt))
#let hilfe = block(stroke: 0.8pt, width: 100%, inset: (x: 7pt, y: 9pt))[
  #grid(
    columns: (auto, 1.4fr, 1fr),
    column-gutter: 8pt,
    row-gutter: 15pt,
    [*Hilfe:*], [Name #leerzeile], [Telefon #leerzeile],
    [*Vertretung:*], [Name #leerzeile], [Telefon #leerzeile],
  )
]

#let merkblatt(nummer: 0, titel: "", untertitel: "", groesse: 11pt, inhalt) = {
  // Ohne Datum in den Metadaten: Gleiche Quelle ergibt die gleiche Datei.
  set document(title: "Merkblatt: " + titel, date: none)
  set page(paper: "a4", margin: (x: 1.5cm, top: 1.3cm, bottom: 1.5cm), footer: text(size: 8pt)[
    PSAgent · Merkblatt #nummer von 3 · Stand 01.01.2027 #h(1fr) Ausgefüllt nur im Verein aushängen
  ])
  set text(lang: "de", size: groesse, hyphenate: false)
  set par(leading: 0.62em)
  set enum(numbering: n => text(weight: "bold", [#n.]), spacing: 0.85em)
  set list(spacing: 0.75em)
  block(below: 9pt)[
    #text(size: 21pt, weight: "bold", titel) \
    #text(size: 11pt, untertitel)
  ]
  inhalt
  v(1fr)
  hilfe
}
