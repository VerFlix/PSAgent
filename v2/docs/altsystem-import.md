# Import der Altdaten

Das Importwerkzeug (`legacy/importer.py`, Befehl `legacy_import`) übernimmt `psa.db`,
`psa_archiv.db` und den Ordner `GAL/` des Altsystems nach PSAgent 2.0 (#10). Den echten Import
macht nur Felix (#29). Claude arbeitet ausschließlich mit künstlichen Daten aus dem
Testdaten-Generator (CLAUDE.md, Regel 1).

## Ablauf für den echten Import (auf dem Server)

Vorher muss der Server fertig eingerichtet sein (`docs/runbooks/server-einrichten.md`), und mindestens
eine Person braucht gültige Sachkunde und ein hinterlegtes Zertifikat
(`docs/runbooks/sachkunde.md`, `docs/runbooks/zertifikate.md`), sonst kann niemand das
Import-Siegel signieren.

1. **Altsystem schließen** und ab jetzt nicht mehr benutzen, bis der Import fertig ist.
2. **Kopien auf den Server bringen**, in einen eigenen Ordner, den nur root lesen kann, z. B.
   `/root/altdaten`. Darin liegen nur `psa.db`, `psa_archiv.db` (falls vorhanden) und `GAL/`. Bei
   allem anderen bricht das Skript ab.
3. **Probelauf:**

   ```bash
   sudo /opt/psagent/v2/deploy/altdaten-import.sh /root/altdaten --probelauf
   ```

   Das Skript startet dafür einen eigenen Container, der den Ordner nur lesen kann, und legt den
   Bericht daneben (`/root/altdaten-probelauf-<Zeit>.md`).
4. **Bericht durchgehen.** Abgelehnte Datensätze und Klärungspunkte im Altsystem bereinigen, neue
   Kopien ziehen, Probelauf wiederholen, bis der Bericht passt. Die Hinweise zur Datenqualität
   (unten) halten den Import nicht auf, lassen sich jetzt aber am leichtesten erledigen.
5. **Import** in die leere Datenbank:

   ```bash
   sudo /opt/psagent/v2/deploy/altdaten-import.sh /root/altdaten --import
   ```

   Alles läuft in einer Transaktion; bricht etwas ab, bleibt die Datenbank leer. Der Bericht wird
   geschrieben, bevor sie abschließt: Lässt er sich nicht speichern (z. B. Platte voll), ist nichts
   übernommen. Meldet das Skript „Abgebrochen …, als der Bericht schon fertig war“, den Aufruf
   wiederholen; ein zweiter Import wird abgelehnt und kann nichts verdoppeln.
6. **Import-Siegel signieren, vor der ersten Buchung** (nächster Abschnitt). Gesperrt ist bis
   dahin nichts; ohne Signatur ist der übernommene Stand aber nicht belegt.
7. **Prüfen und sichern:**

   ```bash
   sudo /opt/psagent/v2/deploy/manage.sh kette_pruefen
   ```

   ```bash
   sudo /opt/psagent/v2/deploy/sicherung.sh
   ```

8. **Kopien löschen:** `sudo rm -r /root/altdaten`. Sie enthalten Personendaten und fallen nicht
   unter die Löschfristen von PSAgent. Die Berichte bleiben; sie nennen keine Personen.

Der Import bricht ab, wenn die Zieldatenbank schon Teile, GAL-Dokumente, Entleiher,
Ausleihen, Prüfungsrunden oder Altberichte enthält. Benutzerkonten dürfen schon angelegt sein.

Vorher einmal am Gerät geprobt wird er auf der Übungsinstanz, mit künstlichen Altdaten
(`docs/runbooks/uebungsinstanz.md`, #226).

Den Ablauf spielt die CI mit künstlichen Altdaten durch (`deploy/probe/sicherungsprobe.sh`,
Schritt 6), ohne die Signatur mit einem echten YubiKey.

## Import-Siegel (#223)

Der Import hält in seiner Transaktion fest, wie er den Altbestand übernommen hat: Prüfsummen der
Quellen, Anzahlen aus dem Bericht, je Tabelle Zeilenzahl und Prüfsumme, dazu den Kettenkopf. Das
steht in einem PDF ohne Personendaten, das eine Person mit gültiger Sachkunde signiert.

1. Auf der Startseite „Import-Siegel signieren“ öffnen und **„Import-Siegel zum Signieren (PDF)“**
   herunterladen.
2. Die SHA-256-Werte der Quellen im PDF mit dem Bericht vom Import vergleichen; sie müssen gleich
   sein.
3. Am PC signieren, wie ein Prüfprotokoll (`docs/runbooks/signieren.md`).
4. Auf derselben Seite hochladen („Signatur prüfen und Siegel abschließen“). Der Server prüft
   Signatur, Zertifikat und Sachkunde und hängt den Zeitstempel an. Fehlt eines davon oder ist der
   Zeitstempeldienst nicht erreichbar, bleibt das Siegel offen und lässt sich erneut hochladen.

Mit der Signatur bestätigt man: „Mit meiner Signatur bestätige ich, dass dieses Siegel den
Altbestand so festhält, wie PSAgent ihn am genannten Tag aus den genannten Quellen übernommen hat.
Ob die Altdaten vorher verändert wurden, lässt sich damit nicht belegen.“

Danach vergleicht `kette_pruefen` jede übernommene Zeile mit dem Siegel. Rückgabe, Verlängerung,
bearbeitete Teile und Löschungen nach der Löschfrist sind kein Befund, weil ein Vorgang in der
Hash-Kette sie erklärt; eine Änderung ohne passenden Vorgang ist einer. Grenzen:
`docs/manipulationen.md`.

Beim Import entsteht je Hersteller und Produktname ein Modell (#224). Es steht nicht im Siegel, weil
es sich aus den Bauteilen ergibt. Ähnliche Schreibweisen lassen sich danach unter `/teile/modelle/`
zusammenführen; das Prüfwerkzeug wertet das als erklärte Änderung.

Bis zur Signatur endet `kette_pruefen` mit „nicht prüfbar“ (Rückgabewert 2). Der tägliche Lauf um
00:10 Uhr meldet das an Uptime Kuma; am besten am Tag des Imports signieren.

## Lokal mit künstlichen Daten

```bash
uv run python manage.py legacy_import <ordner> --probelauf --bericht probelauf.md
uv run python manage.py legacy_import <ordner> --bericht import.md
```

## Bericht

- SHA-256 von `psa.db`, `psa_archiv.db` und `GAL/` (über Name und Inhalt aller Dateien). Sie
  stehen auch im Import-Siegel.
- Je Tabelle: gelesen, übernommen, abgelehnt, übersprungen (leere Bauteile, nicht mehr gültige
  Sperren). Jede gelesene Zeile steht in genau einer Spalte.
- Abgelehnt, Warnungen, Klärungspunkte, jeweils mit Grund.
- Datensätze stehen nur mit Nummer im Altsystem und EI im Bericht (`Produkt #12 (EI TST-0012)`,
  `Ausleihe #34`), nie mit Namen, Kontaktdaten oder Unterschriften. Ein Test prüft das.
  Hersteller und Produktnamen stehen im Wortlaut im Bericht.
- Nach dem echten Import: SHA-256 des Import-Siegels und der nächste Schritt.

### Hinweise zur Datenqualität

`legacy/quality.py` (#224, #225). Aufgeführt sind Teile im Bestand, auch solche, die der Import
wegen ihrer EI ablehnt. Ausgesonderte Teile stehen hier nicht.

| Abschnitt | Was gemeldet wird | Was zu tun ist |
| --- | --- | --- |
| Fehlende Angaben | Bauteile ohne (gültiges) Herstellungsjahr oder Datum des 1. Einsatzes, außer bei „keine PSA“ | Im Altsystem nachtragen. In PSAgent darf das nur, wer gültige Sachkunde hat. |
| Ähnliche Schreibweisen | Hersteller und Produktnamen, die vermutlich dasselbe meinen: Groß-/Kleinschreibung, Leer- und Satzzeichen, Rechtsform, Hersteller im Produktnamen, einzelne Tippfehler, gekürzte Herstellernamen | Selbst entscheiden und im Altsystem angleichen, oder nach dem Import unter `/teile/modelle/` zusammenführen. |
| EI ohne Art für die Theke | Teile, deren Art die Theke nicht am Kürzel der EI erkennt (`counter/kinds.py`) | Die EI nur ändern, wenn sie am Teil selbst anders steht. Fehlt ein Kürzel, unter „Theke-Einstellungen“ ergänzen. |
| Hersteller und Produktnamen | Übersicht mit Anzahl | Auf Abkürzungen achten, die der Vergleich nicht erkennt. |

Der Vergleich ist vorsichtig: Ziffern und Wörter unter fünf Buchstaben müssen gleich sein, weil
„Modell A5“ und „Modell B5“ verschiedene Produkte sind. Produktnamen werden nur innerhalb eines
Herstellers verglichen.

## Was wohin geht

| Altsystem | PSAgent 2.0 |
| --- | --- |
| `products` | Teil (Produkt) mit einem Bauteil, `legacy_kind`/`legacy_id` = `product`/ID |
| `systems`, `system_parts` | Teil (System); Bauteile ohne jede Angabe fallen weg |
| Datumsfelder | `JJJJ-MM-TT` und `TT.MM.JJJJ` werden umgewandelt; Ungültiges wird leer (Warnung) |
| `herstellungsjahr` | Zahl 1900 bis 2200, sonst leer (Warnung) |
| `gal_datei` | GAL-Dokument (nur PDF, einmal gespeichert); fehlende Datei, absoluter Pfad: Klärungspunkt |
| `gal_link` | GAL-Link (nur http/https), sonst Klärungspunkt |
| `keine_psa = 1` | Vorgang „keine PSA“ gesetzt |
| `naechste_pruefung_am` | Übernahme-Runde „Altbestand übernommen“: Ergebnis „in Ordnung“ mit diesem Datum, auch wenn es verstrichen ist (dann fällig). Damit ist das Teil freigegeben. Ohne gültiges Datum und ohne „keine PSA“ bleibt es „neu, nicht freigegeben“ (Klärungspunkt). |
| `last_psa_*` | im Kommentar des Übernahme-Ergebnisses |
| `item_locks` | Vorgänge „gesperrt“ (und „entsperrt“) mit Zeitpunkt und Kommentar |
| `archived_items` + Teil aus `psa_archiv.db` | Teil mit Vorgang „ausgesondert“ (Zeitpunkt, Kommentar) |
| `verleih_planung` | je Zeile ein Ausleihvorgang mit einer Ausleihe, `legacy_id` = ID |
| `entleiher`, Kontaktfelder | Entleiher mit Kontaktdaten; gleicher Name und gleiche E-Mail oder Telefonnummer = derselbe Entleiher |
| `ausgebende_person`, `ruecknehmende_person` | „Person laut Altsystem“ am Vorgang |
| `signature_data`, `return_signature_data` | Unterschrift „Altbestand, ungesichert“ |
| leerer `status` | wie `ensure_verleih_schema`: mit Unterschrift „ausgeliehen“, sonst „reserviert“ (Warnung) |
| `psa_pruefungsberichte`, `…_items` | Altbericht, wörtlich, ohne Wirkung, mit Verweis auf das Teil |

Ausleihen und Prüfberichte stehen nach dem Archivieren in beiden Datenbanken. Gleiche IDs werden
nur einmal übernommen, die Hauptdatenbank gilt.

## Ablehnungen

| Fall | Folge |
| --- | --- |
| EI fehlt (auch bei einem Bauteil mit Angaben) | aktives Teil abgelehnt; ausgesondertes Teil bekommt Ersatz-EI `ALT-P<ID>-<Pos>` bzw. `ALT-S<ID>-<Pos>` |
| EI kollidiert nach Normalisierung (Groß-/Kleinschreibung, alle Leerzeichen) | alle beteiligten aktiven Teile abgelehnt; ausgesonderte bekommen eine Ersatz-EI |
| Feld länger als in PSAgent 2.0 erlaubt | Teil bzw. Ausleihe abgelehnt |
| Ausleihe zu einem abgelehnten oder unbekannten Teil | Ausleihe abgelehnt |
| Von- oder Rückgabedatum ungültig, Rückgabe vor Beginn | Ausleihe abgelehnt |
| Aktive Ausleihe überschneidet sich mit einer früheren aktiven desselben Teils | spätere Ausleihe abgelehnt |
| Aktive Ausleihe eines ausgesonderten Teils | Ausleihe abgelehnt |

## Abgleich alt gegen neu

`tests/legacy/test_import_comparison.py` importiert künstliche Datenbanken und fragt danach
Alt- und Neudaten mit denselben Fragen ab: Fälligkeitsliste (nächste Prüfung, Sperre),
Verfügbarkeit an fünf Stichtagen und Anzahl je Tabelle. Abweichungen sind nur dort erlaubt, wo
PSAgent 2.0 bewusst strenger ist (`docs/altsystem-verhalten.md`, #9):

- Rückgabe nach der nächsten Prüfung (im Altsystem nur in der Oberfläche geprüft)
- überfälliges Teil bleibt blockiert
- leerer Status blockiert im Altsystem nicht
- `TT.MM.JJJJ` vergleicht das Altsystem als Text
- eine abgelehnte, überschneidende Ausleihe
