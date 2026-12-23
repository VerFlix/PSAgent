// Import-Siegel des Altbestands (#223). Alle Werte kommen als JSON und werden nur als Text
// gesetzt, nie als Typst-Code ausgewertet. Signaturfeld wie im Prüfprotokoll: pyHanko legt es
// genau über den Rahmen unten auf der letzten Seite (Lage aus `data.field`, in cm).
#let data = json(bytes(sys.inputs.data))
#let feld = data.field

#set document(title: data.title, keywords: data.keywords)
#set text(lang: "de", size: 9pt)
#set page(
  paper: "a4",
  margin: (x: 1.5cm, top: 1.5cm, bottom: (29.7 - feld.top + 0.6) * 1cm),
  background: context {
    let letzte = counter(page).final().first()
    if here().page() == letzte {
      place(top + left, dx: feld.left * 1cm, dy: (feld.top - 0.45) * 1cm,
        text(size: 8pt, weight: "bold")[Signatur PSA-Sachkundige\*r])
      place(top + left, dx: feld.left * 1cm, dy: feld.top * 1cm,
        rect(width: feld.width * 1cm, height: feld.height * 1cm, stroke: 0.6pt + gray))
    }
    place(top + left, dx: 1.5cm, dy: 28.6cm, box(width: 18cm, text(size: 7pt)[
      PSAgent · #data.title · Import am #data.imported #h(1fr) Seite #here().page() von #letzte
    ]))
  },
)
#show raw: set text(size: 7pt)
#let kopf(..zellen) = table.header(..zellen.pos().map(z => strong(z)))

#text(size: 14pt, weight: "bold")[#data.title]

#table(
  columns: (auto, 1fr),
  stroke: none,
  inset: 2pt,
  [Verein:], [#data.club],
  [Import am:], [#data.imported],
)

#v(4pt)
#text(size: 11pt, weight: "bold")[Quellen]
#table(
  columns: (auto, 1fr),
  stroke: 0.4pt + gray,
  inset: 3pt,
  kopf([Quelle], [SHA-256]),
  ..data.sources.map(((name, summe)) => ([#name], raw(summe))).flatten(),
)

#v(4pt)
#text(size: 11pt, weight: "bold")[Datensätze aus dem Altsystem]
#table(
  columns: (1fr, auto, auto, auto, auto),
  align: (left, right, right, right, right),
  stroke: 0.4pt + gray,
  inset: 3pt,
  kopf([Tabelle], [gelesen], [übernommen], [abgelehnt], [übersprungen]),
  ..data.counts.flatten().map(v => [#v]),
)

#v(4pt)
#text(size: 11pt, weight: "bold")[Stand in PSAgent direkt nach dem Import]
#table(
  columns: (1fr, auto, auto),
  align: (left, right, left),
  stroke: 0.4pt + gray,
  inset: 3pt,
  kopf([Tabelle], [Zeilen], [SHA-256]),
  ..data.tables.map(((name, zeilen, summe)) => ([#name], [#zeilen], raw(summe))).flatten(),
)

#v(6pt)
#block(stroke: 0.8pt, inset: 6pt, width: 100%, breakable: false)[
  #data.statement

  #set text(size: 7.5pt)
  #table(
    columns: (auto, 1fr),
    stroke: none,
    inset: 2pt,
    [Inhalt des Siegels (SHA-256):], [#raw(data.content_sha256)],
    [Kettenkopf Nummer:], [#data.chain_seq],
    [Kettenkopf Hash (SHA-256):], [#raw(data.chain_hash)],
  )
]
