# PSAgent 2.0

Web-App für Materialverleih und PSA-Prüfungen im Verein. Neubau des Altsystems im
Repo-Wurzelverzeichnis (`psa_gui.py`, `verleih_gui.py`), das bis zum Start von Stufe 1
weiterläuft.

- Konzept: „PSAgent 2.0 – Konzept“ (claude.ai-Dokument, Link im Claude-Projekt „PSAgent“)
- Regeln für die Arbeit am Code: [`../CLAUDE.md`](../CLAUDE.md)
- Abnahmekatalog: [`docs/paritaet.md`](docs/paritaet.md)
- Altsystem-Schema und Testdaten: [`docs/altsystem-testdaten.md`](docs/altsystem-testdaten.md)
- Import der Altdaten: [`docs/altsystem-import.md`](docs/altsystem-import.md)

## Lokal starten

Voraussetzungen: [uv](https://docs.astral.sh/uv/) und Docker.

```bash
cd v2
docker compose up -d db              # PostgreSQL auf 127.0.0.1:5432
uv sync                              # Python 3.13 und Abhängigkeiten
uv run python manage.py migrate
uv run python manage.py createsuperuser   # erstes Konto, bekommt die Rolle Admin
uv run python manage.py runserver    # http://127.0.0.1:8000/healthz
```

Ohne `.env` gelten die Standardwerte aus `psagent/settings/dev.py`. Eigene Werte kommen in
`.env` (Vorlage: `.env.example`) und werden mit `uv run --env-file .env …` geladen.

Als Admin oder PSA-Sachkundige*r meldet man sich auch lokal nur mit echtem YubiKey an (siehe
„Anmeldung“); nötig ist dafür `PSAGENT_YUBICO_FIDO_CA_PATH`.

## Prüfen

```bash
uv run pytest                        # Tests (braucht die Datenbank aus docker compose)
uv run ruff check . && uv run ruff format --check .
uv run mypy .
```

Einmalig im Repo-Wurzelverzeichnis: `uv run --project v2 pre-commit install`. Danach laufen
Formatierung, Linter und der Schutz gegen eingecheckte Schlüssel vor jedem Commit.

Dieselben Prüfungen laufen in GitHub Actions für jeden Pull Request nach `v2`, dazu ein
Secret-Scan mit gitleaks und ein Docker-Build für amd64 (Server) und arm64.

## Aufbau der Oberfläche

- Das Hauptmenü (`psagent/menu.py`, #286) steht auf jeder Seite links, unter 1.400 px nur mit
  Symbol und kurzem Wort, am Handy hinter „Menü“. Es zeigt nur, was die Person darf; Anmeldung,
  Theke und Theke-Geräte haben keines. Die Zahlen an „Ausleihen“ und „Nächste Prüfungen“ sind
  die überfälligen Einträge der Liste dahinter (bei „Ausleihen“ Vorgänge, nicht Teile).
- Startseite (`psagent/start.py`, #237): Aufgaben je Rolle, das Dringendste zuerst, daneben die
  Prüfungen der nächsten 30 Tage je Woche, darunter ein Zeitstrahl über zwei Wochen
  (`psagent/timeline.py`), beim Admin der Mailversand (`psagent/mail_status.py`). Die Zahlen kommen
  aus denselben Funktionen wie die Listen dahinter (`lending.board`, `inventory.listing`), nie aus
  einer eigenen Abfrage. Jede Zahl führt zu genau diesen Einträgen; nur „erste Prüfung offen“ hat
  keinen Link, weil „Nächste Prüfungen“ dafür keinen Filter kennt. Am Theke-Gerät bleibt die Theke
  die Startseite.
- Neue Seite: Sie bekommt das Menü von selbst. Gehört sie zu einem anderen Punkt als die übrigen
  Seiten ihres Bereichs, den Namen der Ansicht dort unter `section` eintragen. Listen setzen in der
  Vorlage `{% block width %}wide{% endblock %}`; alles andere bleibt in lesbarer Breite.
- Zeitachse (`core/axis.py`, `templates/axis/`, #288): Tage als Spalten, Balken von bis, Heute-Linie.
  Gezeichnet mit SVG und Prozentangaben, weil die Content-Security-Policy Inline-Stile verbietet.
  Sie ist nur ein Bild: Zeitraum und Status stehen immer auch als Text in der Zeile.
- Inventur (#227, App `stocktake`, `/inventur/`, Knopf in der Teileliste): Trainer/Materialwart beginnt
  sie für den ganzen Bestand oder eine Art, ab Verleiher scannen alle gleichzeitig. Jeder Scan liegt
  zuerst im Speicher des Handys (`static/js/inventur.js`) und wird dort erst gelöscht, wenn der
  Server ihn bestätigt hat; eine Kennung je Scan verhindert doppeltes Zählen. Das Ergebnis rechnet
  `stocktake/results.py` aus Scans und Stand der Teile aus. Nur eine Inventur läuft zur Zeit.
  Direkt am Scan trägt Trainer/Materialwart eine fehlende Größe nach und öffnet die Fotos; was übrig
  bleibt, steht unter `/inventur/ohne-groesse/` als Liste. Vorgemerkte Etiketten stehen auf der Seite
  der Inventur zum Drucken bereit (`stocktake/supplements.py`). Der Abschluss sperrt alles, was die
  Person auf der Seite als fehlend gesehen hat, als „vermisst“ und hält das Ergebnis im Protokoll
  fest (`stocktake/report.py`, nur angehängt, auch als PDF); Personen stehen darin nur als Nummer.
- Einstellungen für den ganzen Verein stehen unter „Verwaltung“ (`/verwaltung/`).
- Farben und Schrift: nur die Variablen oben in `static/css/app.css`; `tests/test_colors.py` prüft
  die Kontraste.

## Anmeldung

- Passkey (FIDO2/WebAuthn, z. B. YubiKey) für alle Rollen; Admin und PSA-Sachkundige melden
  sich **nur** mit einem YubiKey an, der von Yubico bescheinigt und auf dem Server freigegeben ist
  (#96, `docs/runbooks/zertifikate.md`, Abschnitt 3). Trainer/Materialwart, Verleiher und Viewer dürfen zusätzlich
  ein Passwort nutzen. Nach 5 Fehlversuchen ist die Kombination aus Benutzername und
  Adresse 15 Minuten gesperrt.
- Konten legt ein Admin unter „Nutzer verwalten“ an (`/verwaltung/nutzer/`): Rolle,
  Aktiv-Status, Sachkunde und Passkeys der anderen, jeweils mit Begründung und Protokoll.
  60 Tage vor Ablauf einer Sachkunde zeigt die Startseite der Person und dem Admin einen
  Hinweis (#26); Verlängern und Widerrufen: `docs/runbooks/sachkunde.md`.
  Zugang gibt es nur über einen Einmal-Link (72 Stunden gültig): Admin und PSA-Sachkundige
  richten damit einen YubiKey ein, die übrigen Rollen wahlweise einen Passkey oder ein eigenes
  Passwort. Ein neuer Link macht ältere ungültig.
- Notzugang auf dem Server (z. B. für das erste Admin-Konto nach `createsuperuser`), 24 Stunden
  gültig, ebenfalls protokolliert:

  ```bash
  sudo /opt/psagent/v2/deploy/manage.sh passkey_einrichtung <benutzername>
  sudo /opt/psagent/v2/deploy/manage.sh yubikey_freigeben <benutzername>   # danach, bei YubiKey
  ```

- Weitere Passkeys verwaltet jede Person unter „Konto“. Den letzten freigegebenen
  YubiKey eines Admins oder Sachkundigen kann man dort nicht widerrufen; darum einen zweiten als
  Reserve einrichten.
- Theke (#126): Ein Vereinsgerät der Art „Theke“ (Häkchen beim Festlegen) erlaubt die Anmeldung
  mit persönlichem QR-Code und 6-stelliger PIN (`/anmelden/theke/` bzw. auf der
  Anmeldeseite). Dort gelten höchstens Verleiher-Rechte; Admin, PSA-Sachkundige und Viewer werden
  abgewiesen. PIN und QR-Karte (PDF) richtet jede Person unter „Konto“ ein, nach Anmeldung mit
  Passwort oder Passkey; nach 5 falschen PINs ist die PIN gesperrt. Gespeichert sind nur Hashes.
  Die QR-Karte liest die Kamera des Geräts (#172, eingebauter `BarcodeDetector`, sonst jsQR lokal;
  braucht HTTPS) oder ein Handscanner; danach fehlt nur die PIN. Die Kennung bleibt im Feld verdeckt.
- Vereinsgerät (z. B. Tablet an der Ausgabe): Ein Admin legt es unter „Konto“ fest. Dort endet
  die Sitzung nach 3 Minuten ohne Eingabe und nach jedem abgeschlossenen Vorgang; sonst gilt
  sie 8 Stunden.
- Einstellungen: `PSAGENT_WEBAUTHN_RP_ID`, `PSAGENT_WEBAUTHN_ORIGINS`, im Betrieb hinter `tailscale serve`
  `PSAGENT_TRUSTED_PROXIES`, der Verein als Besitzer auf der Einsatzdokumentation
  `PSAGENT_CLUB_NAME` (siehe `.env.example`).
- Notbetrieb (`/notbetrieb/`, ab Verleiher): Notfallmappe als PDF mit allen Teilen, anstehenden
  Ausleihen (Entleiher nur mit Namen) und leeren Formularen mit fortlaufender Formularnummer.
  Im Betrieb erneuert sie der Timer `psagent-notfallmappe.timer` (#246): etwa eine Viertelstunde
  nach der letzten Änderung, bei dauerndem Betrieb nach gut einer Stunde, ohne Änderung nach
  6 Tagen (`docs/runbooks/server-einrichten.md`, Schritt 7). Gespeichert bleiben die letzten 5
  Mappen.
  Offline-Kopie: Auf Vereinsgeräten hält ein Service Worker die neueste Mappe bereit; ohne
  Verbindung öffnet sie sich unter `/notbetrieb/mappe/neueste.pdf` (Lesezeichen anlegen). Andere
  Geräte richten das auf der Seite „Notbetrieb“ von Hand ein. Service Worker brauchen HTTPS
  (oder `localhost`).
  Nach dem Ausfall: Formulare mit Nummer, Scan (PDF oder Fotos) und Originaldatum nacherfassen
  (Sperrungen sowie Ausgaben und Rückgaben; Prüfprotokolle als eigene Runde, die der Prüfer signiert
  und die mit dem Datum vom Papier wirkt, #80); fehlende Nummern, Doppelbuchungen und Ausgaben
  gegen die Regeln stehen auf der Klärungsliste für PSA-Sachkundige und Admin.
  Ablauf für den Ernstfall: `docs/runbooks/notbetrieb.md`.
- Teileliste (#289, `/teile/`, jede Rolle): eine flache Zeile je Teil mit Foto, EI, Größe, Status von
  heute und Prüfdatum; „Anlegen“ bündelt Produkt, System und Serie. Die Filter stehen in der Adresse
  (`?status=free|lent|locked|due|new|retired`, `art=<Art-Kürzel>`, `groesse=…`, `q=…`), andere Seiten
  können also darauf verlinken. Gerechnet wird in `inventory/listing.py`: Die Zahl am Filter zählt
  genau die Liste, die er öffnet, zusammen mit den übrigen Filtern. „Frei“ ist, was die Verleihregel
  für heute nicht beanstandet; ein gesperrtes Teil mit fälliger Prüfung steht unter beiden Filtern.
  Von einer Ausleihe zeigt die Liste nur die Tage, nie die Person.
  Die Spalte „Belegung“ zeigt die laufende Woche und die drei danach mit der Zeitachse der Ausleihen
  (`core/axis.py`), ab 1088 px Breite für die Liste. Mit `von=JJJJ-MM-TT&bis=JJJJ-MM-TT` (Filter
  „Zeitraum“) gelten „Frei“ und die Statusspalte für diesen Zeitraum, wie die Suche im Kalender:
  Nicht freie Teile nennen den Grund. Die übrigen Filter meinen weiter heute.
  Vergangene Zeiträume weisen beide ab, wie das Reservieren (`period_problem()` in
  `lending/services.py`).
  Sind Teile markiert, erscheint unten eine Leiste: Export als CSV oder PDF, ab Trainer/Materialwart
  GAL anhängen und QR-Etiketten, mit gültiger Sachkunde „In Prüfungsrunde legen“. Das setzt die
  Teile auf die Liste der offenen Runde (sonst beginnt eine), alle oder keins, noch ohne Ergebnis.
  Ein Klick auf eine Zeile oder Enter auf ihrem Pfeil öffnet rechts die Einzelheiten: Foto, Status,
  Angaben, GAL, Dokumente und die neuesten fünf Einträge der Zeitleiste. Der Name führt zur ganzen
  Teileseite, dort stehen auch alle Formulare. Das geht ab 1024 px Breite für die Liste, also am PC;
  auf Handy, Tablet und Theke-Gerät und ohne JavaScript bleibt es bei der Teileseite. `teil=<Nr.>`
  in der Adresse öffnet die Einzelheiten gleich. Technisch ist es dieselbe Adresse: Auf eine
  htmx-Anfrage antwortet `/teile/<Nr.>/` nur mit dem Ausschnitt.
- Archiv ausgesonderter Teile (Parität 10, `/teile/archiv/`, jede Rolle): ausgesonderte Teile,
  neueste zuerst, mit Datum, Grund und Suche; wer ausgesondert hat, sehen Rollen ab Verleiher.
  Historie und Haftungsausschluss stehen auf der Teileseite; gelöscht wird nichts.
- Größe am Bauteil (#124), z. B. für Gurte: XS–XL, Bereiche für verstellbare Gurte (M–XL) und
  Kindergurt 1/2; nicht Teil der EI. Pflegen ab Trainer/Materialwart; der Import lässt sie leer.
  Die Teileliste filtert nach „passt für“ (ein Bereich passt für jede enthaltene Größe); das
  QR-Etikett nennt die Größe.
- Modelle (#224, `/teile/modelle/`, ab Trainer): beschreiben gleiche Teile einmal mit Hersteller,
  Produktname, Norm und GAL. Ein Modell entsteht mit dem ersten Teil; Teile mit gleichem Hersteller und
  Produktnamen gehören von selbst dazu (Groß-/Kleinschreibung und Leerzeichen zählen nicht). Eine
  Änderung am Modell gilt für alle Teile im Bestand, vorher zeigt die Seite, für welche; je Bauteil
  bleibt der Stand in `ComponentRecord`. Die Bezeichnung eines Produkts („Klettergurt Kestrel“) folgt
  dem Produktnamen, solange ihr niemand eine eigene gegeben hat. Eine andere Norm am Teil
  (z. B. ältere Ausgabe) bleibt, bis jemand die Norm am Modell ändert oder die Teile ausdrücklich
  angleicht. Ähnliche Schreibweisen schlägt die Liste vor, zusammen führt sie nur, wer das
  bestätigt. Eine GAL am Modell gilt für alle vorhandenen und neuen Teile.
- Serie anlegen (#224, `/teile/neu/serie/`, ab Trainer): gleiche Teile eines Modells in einem Schritt,
  höchstens 50. Man wählt Modell, Art und Anzahl; die EIs schlägt PSAgent nach der höchsten
  vergebenen Nummer der Art vor (ausgesonderte zählen mit), jede ist änderbar. Je Teil kommen
  Seriennummer und bei Bedarf eine eigene Größe dazu; Enter springt zur nächsten Zeile, auch mit
  einem Handscanner. Es entstehen alle Teile oder keines, alle „neu, nicht freigegeben“; „keine PSA“
  gibt es nur am einzelnen Teil. Danach kommen alle QR-Etiketten in einem PDF.
- Reservieren und ausgeben am PC (#290, `/verleih/neu/`, ab Verleiher): links das Material, rechts fest
  der Vorgang mit Zeitraum, gewählten Teilen, Entleiher und den Knöpfen. Zeitraum, Anzahl und Knöpfe
  bleiben zu sehen, die Mitte scrollt in sich; das geht ab 1024 px Breite für beides und 544 px
  Fensterhöhe. Sonst (Handy, Tablet) steht der Vorgang unter dem Material, und eine Leiste am unteren
  Rand zeigt Anzahl und Zeitraum und führt dorthin. Nicht verfügbare Teile stehen mit Grund am Ende
  der Liste. Die Schnellwahl rechnet ab „von“: „1 Tag“ bis zum nächsten Tag, „1 Woche“ bis zum gleichen
  Wochentag (wie an der Theke), „Wochenende“ von Freitag bis Sonntag. Schnellwahl, „×“ an einem
  gewählten Teil, „Filtern“ und „Verfügbarkeit anzeigen“ sind Knöpfe desselben Formulars und gehen
  ohne JavaScript; gebucht wird erst mit „Reservieren“ oder nach „Weiter zur Ausgabe“.
- Nach Menge wählen (#290, auf derselben Seite): Anzahl je Art, bei Arten „nach Größe“ je Größe. PSAgent
  nimmt die nächsten freien Teile nach derselben Regel wie die Theke (`counter/stock.py`), aber für den
  gewählten Zeitraum, und nennt, was fehlt. Passt ein verstellbarer Gurt zu mehreren Größen, verteilt es
  die Gurte so, dass möglichst wenig fehlt. Die Anzahl kommt zur Auswahl dazu; „n frei“ zählt ohne die
  gewählten Teile. Jeder Knopf übernimmt eingetragene Anzahlen, „Reservieren“ und „Weiter zur Ausgabe“
  zeigen dann erst die Teile und buchen noch nichts. Arten, Namen und „nach Größe“ pflegt der Admin unter
  „Theke-Einstellungen“; Teile ohne erkanntes Kürzel wählt man einzeln in der Liste.
- Kurzkontrolle pflegen (#230, `/verleih/kurzkontrolle/`, Link auf der Seite „Modelle“): je Materialart (Kürzel in
  der EI) bis zu fünf Punkte mit Bildern „so ist es gut“ und „so nicht“. Ab Trainer entwerfen,
  freigeben nur mit gültiger Sachkunde; jede Freigabe ist eine neue Fassung. PSAgent bringt keine
  Inhalte mit. Freigegebene Punkte sind bei Ausgabe und Rückgabe Pflicht, je Art einmal (Knopf „Alle Punkte in
  Ordnung“); „beschädigt“ und „unsicher“ sperren nur das gewählte Teil. Der Vorgang nennt die Fassung.
- Mitgliedsausweis (#125): Der Strichcode des DAV-Ausweises findet bei Reservierung und Ausgabe
  die verbundene Person (Suchfeld, Handscanner oder Kamera des Tablets). Gespeichert ist nur die
  Mitgliedsnummer (Sektion/Ortsgruppe/Mitglied, 11 Ziffern), lokal am Entleiher. Der Strichcode
  enthält auch Kategorie, Eintrittsjahre und Geburtsdatum; das verwirft schon der Browser, der
  Server zusätzlich. „Person anlegen“ unter „Anstehende
  Ausleihen“ legt Entleiher auch ohne Ausleihe an. Verbinden ab Verleiher mit Namensabgleich,
  lösen oder ändern ab Trainer/Materialwart. Die Kamera liest Strichcodes nur mit dem
  eingebauten `BarcodeDetector` (Chrome auf Android); sonst Handscanner oder eintippen.
- Theke-Ansicht (#127, `/theke/`, ab Verleiher): Touch-Oberfläche für ein Tablet im Querformat
  (gebaut für 1280 x 800). Ein Theke-Gerät startet nach der Anmeldung dort. Vier Kacheln:
  Ausgabe, Rückgabe, Schaden melden, Heute; darunter die übrigen Bereiche in der normalen
  Ansicht. Die Ausgabe läuft in vier Schritten: Dauer → Teile → Entleiher → Unterschrift.
  Gurte wählt man nach Größe, Klettersteigset und Helm per Plus und Minus, andere Teile per EI
  (Art-Tasten und Ziffernblock, vorausgefüllt mit `PSAGENT_EI_PREFIX`) oder QR-Etikett. Auch
  „Reservierung abholen“ geht hier. Es gelten dieselben Regeln und Pflichten wie am PC;
  danach meldet das Vereinsgerät ab. Rückgabe: offene Ausleihen, überfällige zuerst; ein
  gescanntes Teil öffnet seine Ausleihe, Teilrückgabe ist möglich, ein Schaden sperrt das Teil
  (Grund antippen, bei „Sonstiges“ mit Kommentar). Schaden melden: Teil wählen, Grund und
  Kommentar, sperren. Der Grund steht im Sperrkommentar; ein Foto vom Schaden ist freiwillig (#220)
  und geht auch beim Sperren auf der Teileseite. „Unsicher“ (#234) bei Ausgabe und Rückgabe sperrt
  nur das gewählte Teil mit festem Grund und Pflichtsatz. Darüber entscheidet eine Person mit
  gültiger Sachkunde unter „Zu entscheiden“ (Aufgabe auf der Startseite, `/teile/zu-entscheiden/`, `inventory/decisions.py`). Heute: Abholungen, fällige und
  überfällige Rückgaben, Bestand im Schnellzugriff (je Größe heute frei, verliehen, gesperrt).
  Die übrigen Bereiche öffnen die normale Ansicht, am Theke-Gerät für Touch vergrößert;
  `docs/theke.md` listet den Weg zu jeder Verleiher-Funktion. Art-Kürzel, Schnellzugriff,
  „nach Größe“ und die Vorauswahl der Leihdauer stellt der Admin unter
  `/theke/einstellungen/` ein (mit YubiKey).
- Theke als App (#157): Am Theke-Gerät bietet Chrome „App installieren“ an; das Symbol öffnet die
  Theke im Vollbild, ohne Adress- und Tableiste. Das Manifest liegt unter `/manifest.webmanifest`
  (`counter/webapp.py`, öffentlich, ohne Daten), die Symbole unter `static/icons/` (PNG, daneben
  die SVG-Vorlagen). Andere Geräte bekommen den Verweis darauf nicht. Einrichten: `docs/theke.md`.
- QR-Etiketten (ab Trainer): auf der Teileseite oder für markierte bzw. alle Teile in der
  Teileliste, als PDF für A4-Bögen mit 65 Etiketten 38 x 21,2 mm (z. B. Avery Zweckform 3666).
  Der QR-Code enthält `PSAGENT_BASE_URL/q/<EI>`; die Kamera-App öffnet damit nach der Anmeldung
  die Teileseite. `PSAGENT_BASE_URL` muss die Adresse sein, unter der die App im Betrieb läuft.
- PDF-Dokumente je Teil (Teileseite, Kasten „Dokumente“): Einsatzdokumentation ab Trainer;
  PD und Haftungsausschluss nur mit gültiger Sachkunde, mit Name und Briefkopf/Stempel aus
  dem Konto der erzeugenden Person.
- Datenschutz (#63): Name, Kontaktdaten und Unterschrift eines Entleihers löscht der Befehl
  `loeschfristen` nach `PSAGENT_RETENTION_YEARS` Jahren (Standard 3) ab Ende des Jahres der
  letzten Ausleihe; im Betrieb täglich per Timer, zuerst mit `--probelauf`.
  Löschsperre für Schadensfälle in der Detailansicht des Ausleihvorgangs, Übersicht unter
  `/datenschutz/` (ab PSA-Sachkundig). Details: `docs/runbooks/loeschfristen.md`.
- E-Mail (#72): Quittung nach Ausgabe und Rückgabe auf Wunsch (Häkchen), erneut sendbar in der
  Detailansicht. Im Betrieb über Microsoft 365 (Graph, Zertifikat, nur ein Postfach, keine Kopie
  in „Gesendete Elemente“), sonst in die Konsole. Einrichtung: `docs/runbooks/mail-m365.md`.
  Erinnerung bei Überfälligkeit: Befehl `erinnerungen` täglich per Timer (am Tag nach der
  geplanten Rückgabe, dann nach 7 und 14 Tagen, höchstens 3); abschaltbar für alle
  (Admin, Seite „Verwaltung“) und je Vorgang (Detailansicht).
  Sammelmail (#128): Derselbe Befehl schickt täglich eine Liste aller überfälligen Vorgänge an
  Vereinsadressen (Name des Entleihers, Teile, Tage, Link; ohne Kontaktdaten), je Adresse eine
  Mail. Schalter, Empfänger und Testmail: Admin unter `/verleih/sammelmail/`, Änderungen mit
  YubiKey. Scheitert der Versand, endet der Befehl mit Fehler (Monitoring).
  Sammelmail zu neuen Sperren (#141): Derselbe Befehl schickt täglich alle Sperren seit der
  letzten Mail (PC, Theke, PSA-Prüfung) mit Teil, EI, wer, Kommentar, Stand jetzt und Link, ohne
  Entleiher, an eine eigene Empfängerliste (z. B. PSA-Sachkundige). Schalter, Empfänger und
  Testmail: Admin unter `/teile/sperr-sammelmail/`, Änderungen mit YubiKey.
  Sofort-Mail bei „Unsicher“ (#234): zusätzlich, an dieselben Empfänger, gleich nach der Sperre;
  eigener Schalter auf derselben Seite, anfangs aus (`inventory/unsure_mail.py`).
  Sammelmail zu fälligen Prüfungen (#244): Derselbe Befehl schickt montags überfällige, im Vorlauf
  (ohne Änderung 30 Tage) fällige und nie geprüfte Teile mit EI, Datum, „gesperrt“ und „verliehen
  bis“, höchstens 50 Zeilen, ohne Personen. Fällt der Lauf am Montag aus, holt ihn der nächste
  nach. Schalter, Empfänger, Vorlauf und Testmail: Admin unter `/pruefung/sammelmail/`, Änderungen
  mit YubiKey.
- Ausleihen (Parität 18, #288, `/verleih/`, ab Verleiher): eine Zeile je Vorgang, Überfällige zuerst,
  dann was unterwegs und was reserviert ist (`lending/board.py`). Wurden nur einzelne Teile verlängert,
  hat der Vorgang je Zeitraum einen eigenen Balken. „Verlängern“ steht nur da, solange die Grenzen es
  zulassen; „Ausgeben“ wie an der Theke ab dem ersten Tag der Reservierung. Am Handy ohne Balken.
- Ausleihe verlängern (#129, ab Verleiher): in der Detailansicht des Vorgangs („Verlängern“) und
  an der Theke bei „Rückgabe“ und „Heute“. Ohne Unterschrift, auch bei Überfälligkeit; Grund
  antippen (telefonisch, persönlich, per E-Mail), Bestätigung per Mail auf Wunsch. Für das neue
  Datum gelten die Regeln der Ausgabe. Grenzen (ohne Einstellung 1 Verlängerung, höchstens 14
  Tage) stellt der Admin unter `/verleih/verlaengerung/grenzen/` ein, mit YubiKey. Jede
  Verlängerung ist ein angehängter Eintrag in der Hash-Kette; die Datenbank lässt ein späteres
  Ende nur mit diesem Eintrag zu. Erinnerungen zählen ab dem neuen Datum neu.
- Hash-Kette (#15): Jede neue Zeile einer Tabelle, die nur angehängt wird, bekommt in derselben
  Transaktion ein Kettenglied mit ihrer Prüfsumme und dem Hash des Vorgängers (`core/chain.py`).
  Der Befehl `kette_pruefen` zeigt den Kettenkopf und meldet geänderte, gelöschte,
  eingefügte oder vertauschte Vorgänge; mit `--kopf <Nummer>:<Hash>` (mehrfach) zusätzlich, ob
  ein früher festgehaltener Kopf noch passt (Kürzen, Neuberechnen). Spalten dürfen zu solchen
  Tabellen hinzukommen; entfernen oder umbenennen bricht die Kette und braucht eine eigene
  Entscheidung.
- Zeuge (#16, #17): Der Befehl `kettenkopf` hält täglich den Kettenkopf mit
  Zeitstempel nach RFC 3161 fest, schreibt ihn als Datei für Unraid und mailt ihn an das
  Zeugen-Postfach des Vorstands; `kette_pruefen` prüft die festgehaltenen Köpfe und Stempel mit.
  Einrichtung: `docs/runbooks/kettenkopf.md`.
- Prüfwerkzeug (#19, #20): `kette_pruefen` prüft außerdem alle signierten Prüfberichte und jedes
  Bauteil gegen seinen festgehaltenen Stand (`ComponentRecord`: beim Anlegen und nach jeder
  Änderung, nur anhängbar, verkettet), mit
  `--zeugen` die Zeugen-Mails (`.eml`) bzw. Kopf-Dateien und mit `--fingerabdruecke` die
  Papierliste der Signaturzertifikate. Ergebnis unverändert (0), verändert (1) oder nicht prüfbar
  (2). Ablauf: `docs/runbooks/pruefwerkzeug.md`, bei einem Befund
  `docs/runbooks/vorfall-kette.md`; welche Manipulationen das findet:
  `docs/manipulationen.md`. Einen einzelnen signierten Bericht prüft das Signier-Tool auch ohne
  Server: `signieren pruefen <Bericht.pdf> --tsa-ca … --fingerabdruecke …`.
- Import-Siegel (#223, `/altbestand/siegel/`): Der Import hält den übernommenen Stand in seiner
  Transaktion fest (`legacy/seal.py`); eine Person mit gültiger Sachkunde signiert das PDF, der
  Server hängt den Zeitstempel an. `kette_pruefen` vergleicht danach jede übernommene Zeile
  (`legacy/seal_check.py`) und jedes Teil mit seiner festgehaltenen Bezeichnung und GAL
  (`PartRecord`). Ablauf: `docs/altsystem-import.md`.
- Prüfmodus (Parität 7, `/pruefung/runde/`, nur mit gültiger Sachkunde): Prüfungsrunde beginnen,
  Teile per QR-Kamera (eingebauter `BarcodeDetector`, sonst jsQR lokal), Handscanner oder EI-Feld
  öffnen, jedes Teil einzeln bewerten (ohne Sammelbestätigung, ohne vorausgewähltes Ergebnis),
  abschließen. Je Person eine offene Runde; die Teileseite bietet „Zur Prüfungsrunde
  hinzufügen“. Die Kamera braucht HTTPS. Auf die Teile wirkt eine Runde erst mit der Signatur
  (#38).
- Ein Teil je Bildschirm (#287): Ein Scan öffnet das gescannte Teil und setzt es auf die Liste;
  „Speichern und weiter“ führt zum nächsten Teil ohne Ergebnis, „Alle Teile“ zeigt die Liste mit
  Ändern und Abschließen. Am PC wählen die Tasten 1, 2 und 3 das Ergebnis, ein eigenes Enter
  speichert. Ein Handscanner tippt wie eine Tastatur: Schnelle Zeichenfolgen mit Enter am Ende
  gelten überall im Prüfmodus als Scan, nie als Auswahl (Schwellen in `static/js/pruefmodus.js`).
  Damit auch ein langsamer Scanner nichts speichert, führt Enter in einem Textfeld nur zum Knopf;
  erst ein zweites Enter löst ihn aus.
  Nicht gespeicherte Eingaben bleiben beim Teil, bis die Seite verlassen wird (#269).
  Ein Befundfoto geht immer an das Teil, bei dem es gewählt wurde, auch wenn inzwischen ein anderes
  zu sehen ist; eine Zeile oben meldet dann, ob es gespeichert ist.
- Prüfpunkte pflegen (#235, `/pruefung/pruefpunkte/`, unter „Verwaltung“, nur mit gültiger
  Sachkunde): was je Materialart (Kürzel in der EI) und zusätzlich je Modell anzusehen ist, ein Punkt
  je Zeile. Jede Änderung ist eine neue Fassung; PSAgent bringt keine Punkte mit.
- Prüfpunkte im Prüfmodus (#235): Jeder geltende Punkt braucht eine Antwort: in Ordnung, auffällig,
  nicht anwendbar oder nicht geprüft; „auffällig“ und „nicht geprüft“ mit Kommentar am Punkt. „Alle in
  Ordnung“ beantwortet die offenen Punkte mit einem Tippen, das Gesamtergebnis wählt immer der Mensch.
  Im System stehen die Punkte je Art einmal. Das Protokoll nennt sie im Wortlaut der Prüfung, sie
  gehören zur signierten Prüfsumme (Format 4). Ohne Punkte, bei Nacherfassung und Altbestand bleibt
  alles wie ohne sie.
- Signatur (Parität 8, #38): Beim Abschluss entsteht das Prüfprotokoll als PDF. Der Prüfer
  signiert es am PC mit dem YubiKey (Signier-Tool `signiertool/`, Befehl `signieren`) und lädt es
  im Prüfmodus hoch; der Server prüft Datei, Zertifikatsliste und Sachkunde, ergänzt den
  Zeitstempel, und erst dann wirkt die Runde. Einrichtung: `docs/runbooks/signieren.md`. Die Tests
  des Tools brauchen SoftHSM und OpenSC (`softhsm2`, `opensc`; in Cloud-Sitzungen und CI
  installiert). Das Tool ist Mitglied des uv-Workspace; seine festen Versionen mit Prüfsummen
  stehen in `signiertool/requirements.txt` (#105). Ändert sich `uv.lock`, die Liste neu erzeugen:
  `uv export --frozen --package psagent-signieren --no-dev --no-emit-workspace --format
  requirements-txt -o signiertool/requirements.txt` (ein Test prüft, dass sie passt).
- Prüfberichte (Parität 9, #39, `/pruefung/berichte/`, alle Rollen): Liste mit Filtern nach
  Zeitraum, sachkundiger Person und Teil/EI, Details, signiertes PDF und der Knopf
  „Unverändert?“. Er prüft Dateien, Ergebnisse der Runde, Hash-Kette samt Kettenkopf aus dem
  Protokoll, Signatur, Zertifikat zum Zeitpunkt des Hochladens und Zeitstempel. Altberichte
  stehen markiert als „Altbestand, ungesichert“ dabei. Alles auf einmal prüft `kette_pruefen` (#19).

Browser-Tests (Playwright, eigener CI-Job; bei Fehlern Screenshots und Traces als Artefakt):

```bash
uv run playwright install chromium   # einmalig lokal; in Cloud-Sitzungen vorinstalliert
uv run pytest -m e2e
```

Jeder Oberflächen-PR bringt seinen Browser-Test mit. Hilfen in `tests/e2e/conftest.py`:
`sign_in` meldet eine Person einer Rolle direkt an, `device_page` läuft als Desktop, Handy
(Pixel 7) und Tablet (iPad Mini), `assert_fits_width` prüft, dass nichts seitlich übersteht.

## Betrieb

Auf einem Mini-PC (Fujitsu Futro S740) im DAV, erreichbar nur über Tailscale unter
`https://psagent.<tailnet>.ts.net` (#22). HTTPS macht `tailscale serve`, statische Dateien liefert
die App selbst aus (WhiteNoise). Nach jedem Merge auf `v2` mit grünen Prüfungen legt die CI die
Images unter `ghcr.io/verflix/psagent:sha-<commit>` und `ghcr.io/verflix/psagent-db:sha-<commit>`
(PostgreSQL 17 mit WAL-G) ab, je für amd64 und arm64. Die Dateien für den Server liegen in `deploy/`:

- `compose.yaml`: App (nur auf `127.0.0.1:8000`) und PostgreSQL, Geheimnisse aus
  `/etc/psagent/psagent.env` (Vorlage `psagent.env.example`); das Passwort des
  Datenbank-Besitzers nur in `/etc/psagent/db.env`, die App sieht es nie (#169)
- `update.sh sha-<commit>`: Version holen, als Besitzer migrieren, Rechte vergeben, starten, auf
  `/healthz` warten, Datenbankbenutzer prüfen
- `datenbankbenutzer.sh [--pruefen]`: App-Benutzer `psagent_app` ohne Superuser-Rechte
  einrichten oder prüfen (#169)
- `manage.sh <befehl>`: Verwaltungsbefehl im laufenden Container
- `altdaten-import.sh <ordner> --probelauf|--import`: Altdaten in eine leere Datenbank übernehmen
  (#223), Ablauf: `docs/altsystem-import.md`
- `sicherung.sh`: nächtliche Sicherung nach Unraid (#23); WAL-Abschnitte gehen laufend raus,
  alles mit dem öffentlichen PGP-Schlüssel verschlüsselt, Kettenköpfe lesbar
- `wiederherstellen.sh --probe|--ernstfall <privater-schluessel>`: Wiederherstellung mit
  Prüfung der Hash-Kette (#25); überschreibt nichts
- `zustand.sh`: stündlich App, Datenbank, WAL-Archiv, Speicherplatz und SMART der SSD (#24)
- `melden.sh`: Herzschlag jedes Timers an Uptime Kuma auf Unraid, ein Fehler sofort; Adressen
  in `/etc/psagent/monitoring.env` (Vorlage `monitoring.env.example`); antwortet Uptime Kuma nicht,
  höchstens stündlich eine Meldung direkt an ntfy (#178)
- `systemd/`: Timer für `kettenkopf`, `kette_pruefen`, die Sicherung, `loeschfristen`,
  `erinnerungen`, `notfallmappe` und den Zustand

Einrichtung, Update und Prüfliste: `docs/runbooks/server-einrichten.md`. Datenbankbenutzer der
App: `docs/runbooks/datenbankbenutzer.md`. Sicherung, Probe und Ernstfall:
`docs/runbooks/sicherung.md`. Monitoring mit Uptime Kuma und ntfy: `docs/runbooks/monitoring.md`.
Den ganzen Ablauf spielt der CI-Job „Sicherung und Wiederherstellung (Probe)“ mit
Wegwerf-Schlüsseln einmal echt durch.

## Testdaten im Format des Altsystems

Echte Altdaten bleiben außen vor (CLAUDE.md, Regel 1). Künstliche Datenbanken in allen
Schema-Varianten des Altsystems erzeugt der Testdaten-Generator:

```bash
uv run python manage.py legacy_testdb --liste
uv run python manage.py legacy_testdb --variant s7 --seed 42 --out /tmp/altdaten
```

Details zu Varianten, Inhalt und Randfällen: [`docs/altsystem-testdaten.md`](docs/altsystem-testdaten.md).
Die Tests in `tests/legacy/` vergleichen jede Variante mit dem echten Altsystem-Code aus der
Git-Historie und brauchen deshalb einen Checkout mit voller Historie.

Import (nur in eine leere Datenbank; erst Probelauf, dann echt):

```bash
uv run python manage.py legacy_import /tmp/altdaten --probelauf --bericht /tmp/bericht.md
uv run python manage.py legacy_import /tmp/altdaten --bericht /tmp/bericht-import.md
```

Auf dem Server: `deploy/altdaten-import.sh` (`docs/altsystem-import.md`).

## Cloud-Sitzungen (Claude Code im Web)

In Cloud-Sitzungen richtet ein SessionStart-Hook die Umgebung beim Start und beim Fortsetzen
ein (`.claude/hooks/session_start.sh`, eingetragen in `.claude/settings.json`):

1. `uv sync --locked` in `v2/`
2. Fehlende Systempakete für die Tests installieren: `softhsm2`, `opensc`, `openssh-client`,
   `rsync`, `php-cli`
3. Docker-Daemon starten, falls er nicht läuft
4. `docker compose up -d --wait db` und warten, bis PostgreSQL 17 auf `127.0.0.1:5432` antwortet
5. Git-Historie nachladen, wenn der Klon flach ist (`tests/legacy` braucht alte Commits)

Danach laufen `uv run pytest`, `ruff` und `mypy` ohne weitere Schritte. Übersprungen wird nur
`test_sftp_abnahme.py::test_needs_root`, weil dort alles als root läuft. Der Hook greift nur
bei `CLAUDE_CODE_REMOTE=true`; lokal tut er nichts. Er braucht Netzzugriff auf PyPI,
Docker Hub, die Ubuntu-Paketquellen und GitHub. Protokolle liegen unter
`/tmp/psagent-session-start/`. Von Hand starten, im Repo-Wurzelverzeichnis:

```bash
CLAUDE_CODE_REMOTE=true bash .claude/hooks/session_start.sh
```

## Arbeitsweise

- Branch `v2` sammelt den Neubau. Gearbeitet wird in `feature/<Issue-Nr>-<Kurzname>`,
  zusammengeführt per Pull Request nach `v2`.
- `master` bleibt beim Altsystem, bis Stufe 1 live geht.
- Kleine Pull Requests, Tests zuerst, je Pull Request ein Issue.
