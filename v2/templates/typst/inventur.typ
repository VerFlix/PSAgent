// Protokoll einer Inventur (#227). Alle Werte kommen als JSON und werden nur als Text gesetzt.
#let data = json(bytes(sys.inputs.data))
#set document(title: data.title)
#set text(lang: "de", size: 9pt)
#set page(paper: "a4", margin: 1.5cm, footer: context [
  #set text(size: 7pt)
  PSAgent · #data.title · abgeschlossen am #data.closed.when #h(1fr) Seite #counter(page).display() von #counter(page).final().first()
])
#let liste(..spalten, kopf, zeilen) = table(
  columns: spalten.pos(),
  stroke: 0.4pt + gray,
  inset: 3pt,
  table.header(..kopf.map(k => text(weight: "bold")[#k])),
  ..zeilen.flatten().map(z => [#z]),
)
#let kapitel(titel, zahl) = heading(level: 2)[#titel (#zahl)]
#show heading.where(level: 2): set block(above: 1.4em, below: 0.6em)

#text(size: 14pt, weight: "bold")[Protokoll: #data.title]

#table(
  columns: (auto, 1fr),
  stroke: none,
  inset: 2pt,
  [Verein:], [#data.club],
  [Umfang:], [#data.scope],
  [Begonnen:], [#data.begun.when von #data.begun.who],
  [Abgeschlossen:], [#data.closed.when von #data.closed.who],
  ..if data.comment != "" { ([Bemerkung:], [#data.comment]) },
  [Ergebnis:], [*#data.found von #data.expected* Teilen gefunden, die im Regal liegen müssten],
  [Gescannt haben:], [#data.people.map(p => p.who + " (" + str(p.scans) + ")").join(", ")],
)

#let bemerkung(z) = {
  let teile = z.notes
  if z.newly_locked { teile.insert(0, "als vermisst gesperrt") } else if z.locked { teile.insert(0, "war schon gesperrt") }
  teile.join("; ", default: "")
}
#for gruppe in data.groups {
  if gruppe.rows.len() > 0 or gruppe.key == "missing" {
    kapitel(gruppe.title, gruppe.rows.len())
    if gruppe.rows.len() == 0 [Alles da.] else if gruppe.key in ("missing", "lent", "new") {
      liste(1fr, 1.2fr, 1fr, 1fr, ("Teil", "EI", "Letzter Vorgang", "Bemerkung"), gruppe.rows.map(z => (
        z.name, z.eis, if z.last == none { "" } else { z.last.title + ", " + z.last.when }, bemerkung(z),
      )))
    } else {
      liste(1fr, 1.2fr, 1fr, 1fr, ("Teil", "EI", "Gescannt", "Bemerkung"), gruppe.rows.map(z => (
        z.name, z.eis, if z.scan == none { "" } else { z.scan.when + ", " + z.scan.who }, bemerkung(z),
      )))
    }
  }
}
#if data.unknown.len() > 0 {
  kapitel("Gescannt, aber nicht im System", data.unknown.len())
  liste(1fr, 1fr, ("EI", "Gescannt"), data.unknown.map(s => (s.ei, s.when + ", " + s.who)))
}
#if data.sizes.len() > 0 {
  kapitel("Größen nachgetragen", data.sizes.len())
  liste(1fr, auto, 1fr, ("EI", "Größe", "Eingetragen"), data.sizes.map(s => (s.ei, s.size, s.when + ", " + s.who)))
}
