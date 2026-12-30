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
- gespeicherte Notfallmappen, in denen er stehen kann (#170). War die neueste dabei, erzeugt
  PSAgent gleich eine neue mit neuen Formularnummern.
- die Verknüpfung mit seinem Nutzerkonto, falls es eine gibt (#170). Das Konto selbst bleibt.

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

## Zugriffsprotokoll der App

gunicorn schreibt je Anfrage eine Zeile ins Container-Log (`docker compose logs app`): Zeit,
Methode, Pfad, Status, Größe und Browser. **Query-String und Referer fehlen bewusst**, denn dort
stehen die Entleihersuche (Name oder Nummer vom Mitgliedsausweis, an PC und Theke) und das Feld
„Entleiher (Name)“ im Kalender. Das gilt auch für Fehlermeldungen von gunicorn: Sie enden am „?“
mit „?…“. Eingestellt ist das in `psagent/gunicorn_conf.py`; `tests/test_access_log.py` prüft es.
Nummern im Pfad (z. B. `/verleih/entleiher/12/`) bleiben.

**Einrichtungslinks** stehen nur als `/einrichten/…/` darin, auch in Meldungen von Django zu
abgelehnten Anfragen (`psagent/log_privacy.py`, `tests/test_setup_link_log.py`). Wer das Token
liest, könnte sich sonst mit einem noch gültigen Link den Zugang einrichten.

**Größe und Dauer:** `deploy/compose.yaml` begrenzt das Log jedes Containers auf 3 Dateien mit je
10 MB; Docker löscht die älteste Datei von selbst. Bei der App bleibt eine Zeile damit höchstens
gut zwei Monate, solange der Server läuft: Schon die Selbstprüfung alle 30 Sekunden füllt etwa
0,5 MB am Tag. Mit mehr Nutzung geht es schneller. Eine Frist in Tagen kennt Docker nicht.

`tailscale serve` schreibt keine Zeile je Anfrage (Quelltext von Version 1.106.8 geprüft); einen
weiteren Proxy gibt es nicht. In den Sicherungen steht das Container-Log nicht.

**Alte Protokolle leeren:** Ältere Images schrieben Namen, Ausweisnummern und Einrichtungslinks
mit. Das Log gehört zum Container; Docker löscht es, wenn der Container neu erstellt wird. Das
erledigt `update.sh` beim Einspielen der neuen Version (`server-einrichten.md`, Schritt 8). Danach
einmal prüfen:

```bash
cd /opt/psagent/v2/deploy
sudo docker info --format '{{.LoggingDriver}}'
sudo docker inspect --format '{{json .HostConfig.LogConfig}}' psagent-app-1
sudo docker compose --env-file /etc/psagent/image.env logs app |
    grep -cE '\?[a-z]+=|/einrichten/[A-Za-z0-9_-]+'
```

- Die erste Ausgabe muss `json-file` sein (Standard von Docker). Bei `journald` stehen die alten
  Zeilen noch im Journal des Servers und müssen dort gelöscht werden.
- Die zweite Ausgabe muss `"max-file":"3"` und `"max-size":"10m"` nennen. Sonst ist
  `deploy/compose.yaml` auf dem Server veraltet.
- Die dritte Ausgabe muss `0` sein. Sonst läuft noch ein altes Image, etwa nach einem Zurück auf
  die vorige Version.
- Von Hand gespeicherte Auszüge (`logs app > datei`) selbst löschen.

Ohne neue Version leert das Neuerstellen das Log ebenso (die App ist kurz weg, die Daten bleiben):

```bash
cd /opt/psagent/v2/deploy
sudo docker compose --env-file /etc/psagent/image.env up -d --force-recreate app
```

## Löschen auf Antrag (Art. 17 DSGVO)

`sudo /opt/psagent/v2/deploy/manage.sh loeschfristen --entleiher <Nummer>` löscht sofort, außer
bei offener Ausleihe, offenem Klärungsfall oder Löschsperre. Die Nummer steht in der
Detailansicht des Ausleihvorgangs.

Stand der Entleiher in einer Notfallmappe, bleibt danach von Hand zu tun:

1. Die ausgedruckte Mappe im Fach durch die neueste ersetzen und die alte vernichten.
2. Auf jedem Vereinsgerät PSAgent einmal angemeldet öffnen. Erst dann ersetzt es seine
   Offline-Kopie. Auf anderen Geräten „Offline-Kopie von diesem Gerät entfernen“ antippen, bei
   Bedarf neu bereithalten, und gespeicherte PDFs löschen.

Bricht der Befehl mit einem Fehler beim Erzeugen der neuen Mappe ab, ist der Entleiher trotzdem
gelöscht. Die alte Mappe bleibt dann liegen, bis der nächste tägliche Lauf sie ersetzt.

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
- **Ausgedruckte Notfallmappen:** Sie nennen die Entleiher laufender Ausleihen. Alte Ausdrucke
  vernichten (`notbetrieb.md`, Abschnitt 1).
- **Sicherungen:** Gelöschte Daten stehen weiter in älteren Sicherungen, bis diese rotiert sind.
  - Rotationsdauer festlegen und hier eintragen: ______
  - Nach einer **Wiederherstellung** sofort `loeschfristen` laufen lassen. Der Lauf löscht auch
    Notfallmappen mit gelöschten Entleihern, die aus der Sicherung zurückgekommen sind.
  - Entleiher, die seit dem Stand der Sicherung auf Antrag gelöscht wurden, mit
    `--entleiher` erneut löschen. Die Liste steht unter „Datenschutz und Löschfristen“, „Zuletzt
    gelöscht“; vor der Wiederherstellung notieren.
- **E-Mail (#72):** Quittungen und Erinnerungen werden ohne Kopie in „Gesendete Elemente“
  verschickt. Einmal im Jahr prüfen, dass das Postfach keine Kopien sammelt.
- **Freitext:** Kommentare bleiben dauerhaft, weil sie PSA-relevant sein können. Die Formulare
  bitten, keine Namen einzutragen. Steht doch ein Name darin, lässt er sich nicht entfernen,
  weil die Tabelle nur angehängt wird (Regel 3); dann mit Felix klären.
