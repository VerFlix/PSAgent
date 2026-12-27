# Runbook: Löschfristen für Entleiherdaten und Anmeldeprotokolle

Gilt ab #63. Die Löschfrist legt der Vorstand fest. Vorschlag (Felix, 17.10.2026): **3 Jahre
nach Ende des Jahres der letzten Ausleihe**. Beispiel: Die letzte Rückgabe war im Mai 2026, dann
wird am 1.1.2030 gelöscht.

Grundlage ist die regelmäßige Verjährung nach §§ 195, 199 Abs. 1 BGB. Ersatzansprüche wegen
Beschädigung einer geliehenen Sache verjähren schon nach 6 Monaten (§ 606 BGB). Die 30 Jahre
bei Körperschäden (§ 199 Abs. 2 BGB) rechtfertigen keine Speicherung aller Entleiher. Für einen
Unfall reichen Prüfprotokolle und Ausleihen ohne Namen; im konkreten Fall gibt es die
Löschsperre. Das ist keine Rechtsberatung.

## Was die App löscht

Der Befehl `loeschfristen` löscht je fälligem Entleiher:

- Kontaktdaten (Name, Adresse, E-Mail, Telefon)
- Name und Strichliste aller Unterschriften zu seinen Ausleihen
- die Scans seiner Ausleihformulare aus dem Notbetrieb. Ein Scan, auf dem noch andere Entleiher
  stehen, bleibt, bis auch diese gelöscht sind.

Es bleibt:

- die Ausleihhistorie mit Teil, Zeitraum, Kurzkontrolle und Prüfsummen; der Entleiher erscheint
  dann als „Entleiher #Nummer“
- ein Eintrag im Löschprotokoll mit Nummer, Datum und Anlass, ohne Namen

Nie gelöscht wird bei:

- offener Ausleihe oder Reservierung
- einem offenen Fall auf der Klärungsliste
- einer Löschsperre

## Einrichten (lokal mit Felix, auf dem Server)

1. Wert setzen: `PSAGENT_RETENTION_YEARS` (Standard 3). Der Wert muss zum Beschluss des
   Vorstands passen. Läuft die App schon, danach die Container neu erstellen
   (`server-einrichten.md`, Schritt 5.2).
2. Nach einer Änderung eine neue Notfallmappe erzeugen; der Datenschutzhinweis steht auf jedem
   Ausleihformular.
3. Den ersten Lauf als Probelauf starten:
   `sudo /opt/psagent/v2/deploy/manage.sh loeschfristen --probelauf`. Die Ausgabe nennt nur
   Nummern.
4. Täglich um 3 Uhr startet der Timer `psagent-loeschfristen.timer` den Befehl `loeschfristen`
   (`server-einrichten.md`, Schritt 7). Die Ausgabe landet im Journal und enthält keine Namen.

## Befund- und Schadensfotos (#219, #220)

Fotos zu Prüfergebnissen und Sperren haben keine Löschfrist: Sie zeigen Ausrüstung und gehören
zum Prüfprotokoll bzw. zur Sperre. Ist doch eine Person zu sehen, löscht ein Admin oder PSA-Sachkundige*r die
Bilddatei: Teileseite oder Prüfbericht → Foto antippen → „Bilddatei löschen“ mit Grund. Eintrag
und Prüfsumme bleiben, die Signatur gilt weiter.

- In den Sicherungen bleibt die Datei, bis diese ablaufen (`sicherung.md`).
- Bringt eine eingespielte Sicherung ein gelöschtes Foto zurück, löscht `loeschfristen` es beim
  nächsten Lauf wieder und nennt die Anzahl.
- Bricht jemand eine Prüfungsrunde ab, löscht PSAgent ihre Fotos gleich mit.
- Ein Foto vom Schaden, dessen Sperre nie abgeschickt wurde, gilt eine Stunde. Danach löscht es
  PSAgent, spätestens beim nächsten Lauf von `loeschfristen` („… nicht abgeschickte
  Schadensfotos“).

## Anmeldeprotokolle (#171)

Derselbe Lauf löscht Einträge, die älter als **90 Tage** sind. Die Frist ist ein Vorschlag aus
#171 und noch nicht festgelegt. Gelöscht werden:

- Anmeldungen, falsche PINs und PIN-Sperren an der Theke,
- Anmeldungen mit Passwort und Fehlversuche (django-axes).

Eine laufende Sperre nach Fehlversuchen (15 Minuten) bleibt. Die Ausgabe nennt nur Anzahlen.
`--probelauf` und `--stichtag` gelten auch hier, `--entleiher` nicht.

Bis #171 standen Anmeldungen und Fehlversuche an der Theke in der Hash-Kette. Diese alten
Einträge bleiben dort unverändert und lassen sich nicht löschen; neue kommen nicht mehr dazu.

## Löschen auf Antrag (Art. 17 DSGVO)

`sudo /opt/psagent/v2/deploy/manage.sh loeschfristen --entleiher <Nummer>` löscht sofort, außer
bei offener Ausleihe, offenem Klärungsfall oder Löschsperre. Die Nummer steht in der
Detailansicht des Ausleihvorgangs.

## Löschsperre (Art. 17 Abs. 3 lit. e, Art. 18 DSGVO)

Nur für einen konkreten Schadensfall oder Rechtsstreit, z. B. einen Unfall mit Anfrage der
Versicherung.

- **Setzen:** in der Detailansicht des Ausleihvorgangs, mit Pflichtgrund.
- **Aufheben:** unter „Datenschutz und Löschfristen“, sobald der Fall erledigt ist.
- **Wer:** Admin und PSA-Sachkundige.
- Setzen und Aufheben werden nur angehängt.

## Was der Verein selbst löschen muss

- **Papier der Notfallmappe:** Ausgefüllte Formulare aufbewahren, bis die Frist für alle
  Entleiher darauf abgelaufen ist. Danach mit dem Aktenvernichter vernichten.
- **Sicherungen:** Gelöschte Daten stehen weiter in älteren Sicherungen, bis diese rotiert sind.
  - Rotationsdauer festlegen und hier eintragen: ______
  - Nach einer **Wiederherstellung** sofort `loeschfristen` laufen lassen.
  - Entleiher, die seit dem Stand der Sicherung auf Antrag gelöscht wurden, mit
    `--entleiher` erneut löschen. Die Liste steht unter „Datenschutz und Löschfristen“, „Zuletzt
    gelöscht“; vor der Wiederherstellung notieren.
- **E-Mail (#72):** Quittungen und Erinnerungen werden ohne Kopie in „Gesendete Elemente“
  verschickt. Einmal im Jahr prüfen, dass das Postfach keine Kopien sammelt.
- **Freitext:** Kommentare bleiben dauerhaft, weil sie PSA-relevant sein können. Die Formulare
  bitten, keine Namen einzutragen. Steht doch ein Name darin, lässt er sich nicht entfernen,
  weil die Tabelle nur angehängt wird (Regel 3); dann mit Felix klären.
