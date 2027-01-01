# Merkblätter für den Vereinsalltag (#164)

Drei Blätter zum Ausdrucken, je eine Seite A4 in Schwarz-Weiß, für die Schulung (#28) und zum
Aushängen:

| Blatt | Für wen |
| --- | --- |
| [`theke.pdf`](theke.pdf) | Verleiher an der Theke |
| [`sachkundige.pdf`](sachkundige.pdf) | PSA-Sachkundige: Prüfmodus und Signieren |
| [`notbetrieb.pdf`](notbetrieb.pdf) | alle ab Verleiher: PSAgent ist nicht erreichbar |

**Erst nach #230, #234 und #235 drucken.** Sie ändern Schritte, die hier stehen. Wenige
Bildschirmfotos kommen ebenfalls erst danach dazu (Felix, 01.01.2027), nur mit künstlichen Daten.

**Hilfe und Vertretung** nach dem Drucken von Hand eintragen. Namen und Nummern gehören nicht ins
Repo. Das Notbetrieb-Blatt zur Notfallmappe ins Fach legen und neben der Theke aushängen.

## Ändern

Jeder Schritt ist eine eigene Zeile „+ …“ in der `.typ`-Datei, das Aussehen steht in
`vorlage.typ`. Danach in `v2/` die PDFs neu erzeugen, das Ergebnis ansehen und mit einchecken:

```bash
uv run python docs/merkblaetter/erzeugen.py
```

In `#knopf[…]` und `#feld[…]` stehen genau die Wörter vom Bildschirm oder Formular.
`tests/test_merkblaetter.py` schlägt an, wenn es eine Beschriftung in der App nicht mehr gibt, ein
Blatt nicht auf eine Seite passt oder eine PDF nicht zur Quelle passt. Ob die Reihenfolge der
Schritte noch stimmt, merkt der Test nicht. Beim Ändern auch das Datum „Stand“ in `vorlage.typ`
anpassen.
