# Rechtetabelle

Stand der Umsetzung von Konzept, Abschnitt 5 (#12). Die Tabelle steht im Code an einer Stelle,
`accounts/rights.py` (`RIGHTS`). Diese Datei gibt sie wieder; ein Test (`tests/accounts/test_rights.py`)
schlägt fehl, wenn beide auseinanderlaufen; erzeugt wird sie mit
`accounts.rights.table_markdown()`.

| Recht | Admin | PSA-Sachkundig | Trainer/Materialwart | Verleiher | Viewer |
| --- | --- | --- | --- | --- | --- |
| Eigenes Konto und Startseite | ✓ | ✓ | ✓ | ✓ | ✓ |
| Verfügbarkeit und Kalender sehen (ohne Personendaten) | ✓ | ✓ | ✓ | ✓ | ✓ |
| Kontaktdaten der Entleiher sehen | ✓ | ✓ | nur laufende Ausleihen | nur laufende Ausleihen | – |
| Reservieren, ausgeben, zurücknehmen | ✓ | ✓ | ✓ | ✓ | – |
| Reservierungen anderer ändern oder stornieren | ✓ | ✓ | ✓ | nur eigene | – |
| Ausleihe verlängern (im Rahmen der Grenzen) | ✓ | ✓ | ✓ | ✓ | – |
| Entleiher anlegen, auch ohne Ausleihe | ✓ | ✓ | ✓ | ✓ | – |
| Mitgliedsausweis mit Entleiher verbinden | ✓ | ✓ | ✓ | ✓ | – |
| Verbindung zum Mitgliedsausweis lösen oder ändern | ✓ | ✓ | ✓ | – | – |
| Sperren, jederzeit (mit Pflichtkommentar) | ✓ | ✓ | ✓ | ✓ | – |
| Inventur: Teile scannen, Ergebnis sehen | ✓ | ✓ | ✓ | ✓ | – |
| Inventur beginnen und beenden | ✓ | ✓ | ✓ | – | – |
| Ausleihen nacherfassen (Notbetrieb) | ✓ | ✓ | eigene | eigene | – |
| Prüfprotokolle nacherfassen (Notbetrieb) | ✓, nur mit Sachkunde | eigene, nur mit Sachkunde | – | – | – |
| Teile anlegen, Beschreibung, Fotos und GAL pflegen, Einsatzdokumentation erzeugen | ✓ | ✓ | ✓ | – | – |
| PSA-relevante Felder ändern, „keine PSA“ setzen, neues Teil freigeben | ✓, nur mit Sachkunde | ✓, nur mit Sachkunde | – | – | – |
| PD und Haftungsausschluss erzeugen (mit eigenem Namen und Stempel) | ✓, nur mit Sachkunde | ✓, nur mit Sachkunde | – | – | – |
| Export mit Personendaten | ✓ | ✓ | – | – | – |
| Prüfungsrunde, entsperren, aussondern, nächste Prüfung setzen | ✓, nur mit Sachkunde | ✓, nur mit Sachkunde | – | – | – |
| Kurzkontrolle: Punkte und Bilder je Materialart entwerfen | ✓ | ✓ | ✓ | – | – |
| Kurzkontrolle: Entwurf freigeben (neue Fassung) | ✓, nur mit Sachkunde | ✓, nur mit Sachkunde | – | – | – |
| Prüfpunkte der PSA-Prüfung je Materialart und Modell pflegen | ✓, nur mit Sachkunde | ✓, nur mit Sachkunde | – | – | – |
| Prüfberichte sehen, signiertes PDF laden, auf Unverändertheit prüfen | ✓ | ✓ | ✓ | ✓ | ✓ |
| Bilddatei eines Befund- oder Schadensfotos löschen (mit Pflichtgrund; Eintrag und Prüfsumme bleiben) | ✓ | ✓ | – | – | – |
| Import-Siegel des Altbestands signieren | ✓, nur mit Sachkunde | ✓, nur mit Sachkunde | – | – | – |
| Klärungsliste nach dem Notbetrieb bearbeiten | ✓ | ✓ | – | – | – |
| Löschsperre für Entleiherdaten setzen und aufheben (mit Pflichtgrund) | ✓ | ✓ | – | – | – |
| E-Mail-Erinnerungen bei Überfälligkeit für alle ein- und ausschalten | ✓ | – | – | – | – |
| Sammelmail zu überfälligen Ausleihen: schalten, Empfänger pflegen, Testmail | ✓ | – | – | – | – |
| Sammelmail zu neuen Sperren: schalten, Empfänger pflegen, Testmail | ✓ | – | – | – | – |
| Sammelmail zu fälligen Prüfungen: schalten, Empfänger und Vorlauf pflegen, Testmail | ✓ | – | – | – | – |
| Höchstzahl und Höchstdauer der Verlängerungen einstellen | ✓ | – | – | – | – |
| An der Theke anmelden (QR-Code + PIN oder Passwort), dort höchstens Verleiher-Rechte | – | – | ✓ | ✓ | – |
| Eigene PIN setzen, eigenen QR-Code drucken (Theke) | – | – | ✓ | ✓ | – |
| Theke einstellen: Art-Kürzel, Schnellzugriff, nach Größe, Vorauswahl der Leihdauer | ✓ | – | – | – | – |
| Seite „Verwaltung“ öffnen (zeigt nur, was man selbst darf) | ✓ | ✓ | – | – | – |
| Nutzer, Rollen, Sachkunde-Zertifikate verwalten | ✓ | – | – | – | – |
| Signierte Einträge ändern oder löschen | niemand | niemand | niemand | niemand | niemand |

## Lesart

- Rollen bauen aufeinander auf: Admin > PSA-Sachkundig > Trainer/Materialwart > Verleiher > Viewer.
- „nur mit Sachkunde“: zusätzlich eine zum Zeitpunkt gültige Sachkunde (Qualifikation mit
  Ablaufdatum, nicht die Rolle).
- „nur laufende Ausleihen“: Kontaktdaten nur von Entleihern, die gerade etwas ausgeliehen
  und noch nicht zurückgegeben haben. Eine Reservierung zählt nicht; sonst ließe sich jede
  Adresse durch eine Reservierung auf den Namen freischalten (Befund der Sicherheitsprüfung,
  16.10.2026).
- „nur eigene“ / „eigene“: nur Vorgänge, die die Person selbst angelegt oder erfasst hat.
- „Eigenes Konto und Startseite“ steht nicht im Konzept; es beschreibt, was jede angemeldete
  Person darf (Startseite, eigene Passkeys).

## Wo geprüft wird

- **Dienste** (`inventory`, `inspections`, `lending`): `require(actor, Right…, obj)` vor jeder
  Änderung. Eine abgewiesene Anfrage ändert nichts. `actor=None` steht für die Übernahme aus dem
  Altsystem und Verwaltungsbefehle.
- **Ansichten**: jede trägt `requires(Right…)` oder `public`. Ein Test schlägt fehl, wenn eine URL
  keines von beiden hat. htmx-Teilanfragen werden genauso geprüft; ohne Anmeldung antworten sie
  mit `401` und `HX-Redirect` zur Anmeldung.
- **Öffentlich** sind nur Anmeldung (Passwort, Passkey und an der Theke QR-Code mit PIN), Abmeldung, der Einrichtungslink
  (Passkey oder, außer für Admin und PSA-Sachkundige, eigenes Passwort; für diese beiden Rollen zählt nur
  ein bescheinigter und freigegebener YubiKey, #96), `/healthz`, das
  Skript des Service Workers für die Offline-Kopie der Notfallmappe (`/notbetrieb/sw.js`, ohne
  Daten) und das Manifest der Theke (`/manifest.webmanifest`, #157: Name, Farben, Symbole, keine
  Daten; Chrome lädt es ohne Cookies).

- **Menü** (`psagent/menu.py`, #286): Jeder Punkt fragt das Recht ab, das die Ansicht dahinter mit
  `requires(Right…)` verlangt. So kann das Menü nicht mehr zeigen, als der Server erlaubt.

- **Startseite** (`psagent/start.py`, #237): Jeder Teil fragt das Recht der Liste dahinter ab
  (`tests/test_start.py`, auch die verbotenen Fälle):

  | Teil der Startseite | Recht |
  | --- | --- |
  | freie Teile, Zeitstrahl mit Anzahlen statt Namen | Eigenes Konto und Startseite |
  | überfällige Rückgaben, Abholungen, Rückgaben heute, Namen im Zeitstrahl | Reservieren, ausgeben, zurücknehmen |
  | Teile ohne gültige Prüfung, gesperrte und neue Teile, Prüfungen je Woche | Teile anlegen, Beschreibung, Fotos und GAL pflegen |
  | Teile „Zu entscheiden“ (#234), Runden ohne Signatur, offene Runde, Knöpfe „Prüfmodus“ und „In Runde legen“ | Prüfungsrunde (nur mit Sachkunde) |
  | Stand des Mailversands | E-Mail-Erinnerungen für alle ein- und ausschalten |

## Festlegungen, die das Konzept offenlässt

- Prüfungen auf der Startseite (Felix, 30.12.2026): ab Trainer/Materialwart, auch ohne Sachkunde.
  Knöpfe zum Prüfen und Signieren erscheinen weiter nur mit gültiger Sachkunde.
- Kontaktdaten ändern (Felix, 16.10.2026): Bei Reservierung und Ausgabe dürfen Verleiher
  Kontaktdaten eingeben oder überschreiben, ohne die bisherigen Werte zu sehen. Leere Felder
  bleiben unverändert. Angezeigt wird nur, was für die Ausgabe fehlt, und seit wann die Daten
  unverändert sind. Bei bekannten Entleihern verlangt die Ausgabe das Häkchen „Kontaktdaten
  seit TT.MM.JJJJ unverändert (nachgefragt)“ oder neue Angaben. Wer die Werte sehen und frei
  bearbeiten darf, richtet sich weiter nach „Kontaktdaten der Entleiher sehen“.
- Entleihersuche: nur der Name, ab 3 Zeichen, höchstens 10 Treffer.
- Teileliste (#289): Jede Rolle sieht, ob und an welchen Tagen ein Teil frei, unterwegs oder
  reserviert ist, aber nie, wer es hat. Mehrere markierte Teile in die Prüfungsrunde legen
  (`/pruefung/runde/teile/`) braucht gültige Sachkunde, auch für Admin; es ist noch kein Ergebnis.
  Die Einzelheiten rechts neben der Liste sind ein Ausschnitt der Teileseite unter derselben
  Adresse und folgen denselben Regeln: Namen in der Zeitleiste und den Link zum Vorgang sehen erst
  Rollen ab Verleiher, Dokumente und Knöpfe wie dort.
- Export der Teileliste (CSV/PDF) enthält keine Personendaten und ist für jede Rolle erlaubt.
  Die vollständige Sicherung (ZIP mit allen Daten) nur für Admin (Felix, 16.10.2026), ohne
  Zugangsdaten (auch ohne PIN und QR-Code der Theke, #167); jeder Abruf wird protokolliert.
- Personendaten eines Entleihers nach Ablauf der Löschfrist löschen (Kontaktdaten, Name und
  Unterschrift, Scans seiner Ausleihformulare, #63; Notfallmappen mit seinem Namen und die
  Verknüpfung mit seinem Konto, #170): nur Admin (oder ein Verwaltungsbefehl).
  Nie bei offener Ausleihe, offenem Klärungsfall oder Löschsperre.
- E-Mail (#72, Felix, 17.10.2026): Quittungen sendet bei Ausgabe und Rückgabe, wer den Vorgang
  erfasst. Nachsenden darf, wer die Kontaktdaten des Vorgangs sehen darf, oder wer den Vorgang
  selbst erfasst hat, innerhalb von 24 Stunden. Erinnerungen für einen Vorgang schaltet ab
  Verleiher ab; für alle nur Admin.
- Sammelmail (#128, Felix, 01.11.2026): Schalter und Empfänger pflegt nur der Admin; jede Änderung
  bestätigt er mit dem YubiKey, weil eine neue Adresse Namen von Entleihern weiterleitet. Die
  Mail nennt Namen, aber keine Telefonnummer, E-Mail oder Adresse. Der Schalter „Erinnerungen
  für diesen Vorgang aus“ unterdrückt sie nicht. Die Testmail enthält keine Personendaten und
  braucht keine Bestätigung.
- Sammelmail zu neuen Sperren (#141, Felix, 04.11.2026): eigene Empfängerliste, getrennt von der
  Sammelmail zu überfälligen Ausleihen; Schalter und Empfänger pflegt nur der Admin, jede Änderung
  mit YubiKey. Jede Sperre zählt (PC, Theke, PSA-Prüfung). Die Mail nennt Teil, EI, wer gesperrt
  hat, Kommentar und Stand jetzt, aber keine Entleiher. Die Testmail braucht keine Bestätigung.
- Sammelmail zu fälligen Prüfungen (#244, Felix, 31.12.2026): eigene Empfängerliste; Schalter,
  Empfänger und Vorlauf (7 bis 365 Tage, ohne Änderung 30) pflegt nur der Admin, jede Änderung mit
  YubiKey. Die Mail nennt Teil, EI, Datum, „gesperrt“ und „verliehen bis“, aber weder Personen noch
  Kommentare. Gesperrte und nie geprüfte Teile stehen drin, ausgesonderte und „keine PSA“ nicht.
  Die Testmail braucht keine Bestätigung.
- Ausleihe verlängern (#129, Felix, 01.11. und 04.11.2026): ab Verleiher, wie die Ausgabe,
  auch vor der Fälligkeit und bei Überfälligkeit, ohne Unterschrift; Grund zum Antippen
  (telefonisch, persönlich, per E-Mail), Kommentar freiwillig, auf Wunsch Bestätigung per Mail.
  Für das neue Datum gelten die Regeln der Ausgabe. Grenzen (Höchstzahl je Ausleihe,
  Höchstdauer je Verlängerung; ohne Eintrag 1 und 14 Tage) stellt nur der Admin ein, jede
  Änderung mit dem YubiKey, nur angehängt (`ExtensionLimit`). Jede Verlängerung ist ein
  angehängter Eintrag in der Hash-Kette (`LoanExtension`); der Zeitraum der Ausleihe ändert sich
  nur so.
- Inventur (#227, Felix, 01.01.2027): Scannen und Ergebnis ab Verleiher, beginnen und beenden ab
  Trainer/Materialwart. Ein Scan ändert am Teil nichts; die Größe trägt weiter erst
  Trainer/Materialwart nach. Das Ergebnis nennt, wer gescannt hat, aber nie Entleiher.
  Der Abschluss sperrt, was fehlt, mit dem festen Grund „vermisst“ (`inventory/lock_reasons.py`);
  entsperren wie immer nur mit gültiger Sachkunde. Das Protokoll ist nur angehängt.
  Ein Etikett zum Drucken vormerken darf, wer scannt; gedruckt und abgehakt wird ab
  Trainer/Materialwart.
- Löschsperre (Felix, 17.10.2026): Admin und PSA-Sachkundige, für einen konkreten Schadensfall
  oder Rechtsstreit, mit Pflichtgrund; Setzen und Aufheben werden nur angehängt.
- Eine Reservierung ausgeben, die jemand anderes angelegt hat, ist Verleihen, kein Ändern.
- Teile übernommener Altdaten (ohne `angelegt von`) gelten für Verleiher nicht als eigene.
- Vereinsgeräte festlegen und widerrufen gehört zu „Nutzer verwalten“ (nur Admin).
- Theke (#126, Felix, 31.10. und 01.11.2026): Ein Vereinsgerät der Art „Theke“ legt der Admin
  beim Festlegen fest (mit YubiKey). Dort melden sich nur Verleiher und Trainer/Materialwart an,
  mit persönlichem QR-Code und PIN oder mit Passwort, und haben dort höchstens Verleiher-Rechte
  (Kontaktdaten wie ein Verleiher am PC). Admin, PSA-Sachkundige und Viewer werden dort
  abgewiesen; eine bestehende Sitzung endet. Nach 5 falschen PINs ist die PIN gesperrt. PIN und
  QR-Code richtet jede Person nur für sich ein, nicht in einer Sitzung per PIN. PIN löschen und
  QR-Code widerrufen gehört zu „Nutzer verwalten“ (Admin, mit YubiKey).
- Theke-Ansicht (#127, Felix, 31.10. und 03.11.2026): alle Seiten unter `/theke/` ab Verleiher
  (Recht „Reservieren, ausgeben, zurücknehmen“), keine eigenen Rechte und keine neue Fachlogik.
  Personen anlegen, Ausweis verbinden und Kontaktdaten überschreiben laufen über dieselben
  Services wie am PC, mit denselben Rechten. Die Ausgabe verlangt dieselben Pflichten wie am PC
  (Kurzkontrolle, GAL bereitgestellt, Unterschrift, bei bekannten Entleihern „unverändert
  (nachgefragt)“ oder neue Angaben). Der laufende Vorgang steht in der Sitzung nur mit
  Verweisen, ohne Personendaten.
- Theke-Einstellungen (#127, Felix, 03.11.2026): Art-Kürzel, Schnellzugriff, „nach Größe“ und
  die Vorauswahl der Leihdauer pflegt nur der Admin; jede Änderung bestätigt er mit dem YubiKey
  (wie die Sammelmail), gespeichert wird nur angehängt (`CounterSetting`). Personendaten stehen
  dort keine. Ohne Eintrag gelten die Startwerte (G, KS, H im Schnellzugriff, G nach Größe,
  1 Woche).
- Rückgabe und Schaden melden an der Theke (#127, Felix, 03.11.2026): Rückgabe ab Verleiher wie
  am PC (Kurzprüfung, Name, Unterschrift; Parität 17), auch teilweise. Ein Schaden bei der
  Rückgabe sperrt das Teil (Recht „Sperren“); dafür reicht der angetippte Grund, bei
  „Sonstiges“ braucht es einen Kommentar. „Schaden melden“ (ab Verleiher, Recht „Sperren“)
  verlangt Grund und Kommentar. Der Grund steht als Text im Sperrkommentar, z. B. „Sturz
  belastet: …“. Die PSA-Sachkundigen erfahren davon in der Sammelmail zu neuen Sperren (#141).
- „Unsicher“ an der Theke (#234): gehört zu „Sperren …“ (ab Verleiher), mit Pflichtsatz. Der feste
  Grund „unsicher, bitte ansehen“ steht vorn im Sperrkommentar (`inventory/lock_reasons.py`).
  Die Liste „Zu entscheiden“ gehört zu „Prüfungsrunde, entsperren, aussondern …“: ansehen und
  entscheiden nur mit gültiger Sachkunde, auch für Admin. Entschieden wird über die angezeigte
  Sperre; gilt inzwischen eine andere, weist der Server ab. Entsperren und aussondern brauchen einen
  Kommentar und stehen als Vorgang am Teil. „Zur Prüfung vormerken“ legt das Teil nur in die eigene
  Runde (Arbeitsliste, kein Vorgang); es bleibt gesperrt. Entschieden wird im Verein am Teil:
  Entsperren allein nach einem Foto ist nicht vorgesehen; die Seite weist darauf hin, prüfen kann
  der Server das nicht (Felix, 01.01.2027).
- Sofort-Mail bei „Unsicher“ (#234, Felix, 01.01.2027): zusätzlich zur Sammelmail zu neuen Sperren,
  an deren Empfänger, mit eigenem Schalter, anfangs aus. Ihn stellt nur der Admin, mit YubiKey
  (Recht wie die Sammelmail). Die Mail nennt Teil, EI, Zeitpunkt und Kommentar, aber kein Foto und
  nichts über den Entleiher, auch nicht im Betreff. Scheitert sie, bleibt das Teil gesperrt.
- Nutzer verwalten (#67): Ein Admin nimmt sich nicht selbst die Admin-Rolle und deaktiviert
  sich nicht selbst; das letzte aktive Admin-Konto bleibt erhalten. Rollenwechsel, Deaktivieren,
  Reaktivieren, Einrichtungslinks und vom Admin widerrufene Passkeys stehen im nur anhängbaren
  Protokoll `AccountEvent`.
- Briefkopf/Stempel (Felix, 16.10.2026): Den eigenen pflegt jede Person unter „Konto“, fremde
  nur der Admin in der Nutzerverwaltung. Jede Änderung steht mit dem neuen Text im Protokoll
  `AccountEvent`. Der Stempel erscheint auf PD und Haftungsausschluss (#35).
- PDF-Dokumente (Felix, 16.10.2026): PD und Haftungsausschluss tragen Name und Stempel der
  erzeugenden Person und sind darum an gültige Sachkunde gebunden. Die Einsatzdokumentation
  (Besitzer: Verein aus `PSAGENT_CLUB_NAME`) bleibt bei „Teile anlegen …“ ab Trainer.
- Notfallmappe (#52): Sie nennt Entleiher (nur mit Namen) und gehört darum zu „Reservieren,
  ausgeben, zurücknehmen“ (ab Verleiher). Erzeugen vergibt neue Formularnummern; der
  Verwaltungsbefehl `notfallmappe` (Timer) läuft ohne Konto.
- Offline-Kopie der Notfallmappe (#52): Auf Vereinsgeräten lädt der Service Worker die neueste
  Mappe, solange jemand ab Verleiher angemeldet ist, und zeigt sie ohne Verbindung auch ohne
  Anmeldung an (Konzept: offline auf Vereins-Tablet und -PC). Auf anderen Geräten richtet man
  die Kopie nur von Hand ein und entfernt sie dort auch wieder (#173).
- Offline-Kopie bei entzogenem Recht (#173, Felix, 30.12.2026): Öffnet jemand ohne das Recht die
  Mappe, antwortet der Server mit 403, und das Gerät löscht seine Kopie. Auf anderen Seiten
  bleibt sie liegen. Auf Vereinsgeräten bleibt sie immer, weil sie dort zum Gerät gehört. Eine
  abgelaufene Anmeldung löscht nie etwas.
- Prüfprotokolle nacherfassen (#80, Felix, 02.11.2026): Der PSA-Prüfer erfasst seine eigenen
  Protokolle, der Admin mit Sachkunde alle; wer nacherfasst, signiert die Übereinstimmung mit dem
  Papier. Die Sachkunde des Prüfers vom Papier muss am Prüfdatum gegolten haben, die der
  signierenden Person beim Signieren. Die Wirkung gilt ab dem Datum vom Papier, außer am Teil
  geschah danach schon etwas (dann Klärungsliste).
- Nacherfassung (#52): Sperrungen erfasst nach, wer sperren darf (ab Verleiher); der Vorgang
  trägt die erfassende Person und das Datum vom Formular. Die Klärungsliste („Klärungsliste
  nach dem Notbetrieb bearbeiten“) sehen und bearbeiten nur PSA-Sachkundige und Admin, laut
  Konzept „für PSA-Prüfer oder Admin“, ohne Sachkunde-Pflicht.
- Ausgaben und Rückgaben nacherfassen (#52): ab Verleiher, wie Verleihen. Die Unterschriften
  stehen auf dem Papier (Herkunft „auf dem Papierformular“, Scan am Formular). Eine
  Doppelbuchung übernimmt nur, wer die Klärungsliste bearbeiten darf; dabei werden die
  überschneidenden Reservierungen storniert (Recht „Reservierungen anderer ändern“).
  Einen bekannten Entleiher (gleicher Name) verknüpft die Nacherfassung nur für Personen, die
  Kontaktdaten ohnehin sehen dürfen; Verleiher legen immer einen neuen Entleiher an. Sonst gäbe
  eine erfundene Ausgabe Einblick in fremde Kontaktdaten (wie bei Reservierungen ausgeschlossen).
- Mitgliedsausweis (#125, Felix, 31.10.2026): Der DAV-Mitgliedsausweis dient als Ausleihausweis.
  Gespeichert wird nur die Mitgliedsnummer vom Strichcode, lokal in den Kontaktdaten (kein
  Zugriff auf die Mitgliederverwaltung), eindeutig und mit der Löschfrist gelöscht. Der
  Strichcode enthält „Sektion/Ortsgruppe/Mitglied*Kategorie*Eintritt DAV*Eintritt
  Sektion*Geburtsdatum“; übernommen werden nur die 11 Ziffern vorn (DAV-weit eindeutig), der Rest
  verlässt das Tablet nicht und wird auch vom Server verworfen (Felix, 03.11.2026). Verbinden
  darf ab Verleiher, nach Abgleich des Namens auf dem Ausweis; lösen oder ändern erst ab
  Trainer/Materialwart. Die Nummer sieht in der Oberfläche nur, wer Kontaktdaten sehen darf. Wer
  einen Ausweis scannt, sieht wie bei der Namenssuche nur den Namen. Das Protokoll
  `MemberCardEvent` nennt die Nummer nicht.
- Entleiher anlegen, auch ohne Ausleihe (#125): ab Verleiher, wie bisher bei der Ausgabe. Danach
  sieht der Verleiher die Kontaktdaten nur bei laufender Ausleihe.
- Größe am Bauteil (#124, Felix, 02.11.2026): gehört zu „Teile anlegen, Beschreibung,
  Fotos und GAL pflegen …“ (ab Trainer/Materialwart), ohne Sachkunde; sie ist kein PSA-relevantes Feld.
- Fotos am Teil (#216, Felix, 23.12.2026): hochladen, ersetzen und löschen gehört zu „Teile
  anlegen, Beschreibung, Fotos und GAL pflegen …“ (ab Trainer/Materialwart), ansehen darf jede
  angemeldete Rolle. Modellfotos und eigene Fotos sind keine protokollierten Daten. Bei
  ausgesonderten Teilen lassen sie sich nur noch löschen.
- Modelle (#224, Felix, 27.12.2026): ansehen, anlegen, ändern, zusammenführen, löschen und GAL am
  Modell gehören zu „Teile anlegen, Beschreibung, Fotos und GAL pflegen …“ (ab
  Trainer/Materialwart), ohne Sachkunde. Eine Änderung gilt für alle Teile des Modells im Bestand;
  eine andere Norm am Teil ändert sich nur mit der Norm am Modell oder durch „angleichen“.
  Am Modell stehen nur Hersteller, Produktname, Norm und GAL; EI, Herstellungsjahr und Datum 1.
  Einsatz bleiben am Bauteil und brauchen weiter gültige Sachkunde.
- Serie anlegen (#224, Felix, 29.12.2026): gehört zu „Teile anlegen …“ (ab Trainer/Materialwart),
  ohne Sachkunde wie beim einzelnen Teil. „keine PSA“ gibt es für eine Serie nicht, auch nicht mit
  gültiger Sachkunde; alle Teile sind „neu, nicht freigegeben“.
- Befundfotos (#219, Felix, 23.12. und 27.12.2026): Fotos zum Kommentar eines Prüfergebnisses
  nimmt nur die prüfende Person in ihrer offenen Runde auf (Recht „Prüfungsrunde …“, mit gültiger
  Sachkunde). Nach dem Abschluss lassen sie sich nicht mehr hinzufügen oder entfernen. Sobald die
  Runde signiert ist, sieht sie jede angemeldete Rolle, wie den Kommentar. Ist versehentlich eine
  Person zu sehen, löschen Admin oder PSA-Sachkundige die Bilddatei, auch ohne gültige Sachkunde
  (wie bei der Löschsperre), mit Pflichtgrund. Eintrag und Prüfsumme bleiben.
- Kurzkontrolle pflegen (#230, Felix, 01.01.2027): Entwerfen ab Trainer/Materialwart; ein Entwurf gilt
  nirgends. Erst die Freigabe mit gültiger Sachkunde, auch für den Admin, macht daraus eine neue
  Fassung in der Hash-Kette (`QuickCheckList`). Bilder sind selbst aufgenommen oder nennen, wer sie
  erlaubt hat. Verleiher sehen nur Bilder freigegebener Fassungen.
- Geführte Kurzkontrolle (#230, Felix, 01.01.2027): gehört zu „Reservieren, ausgeben, zurücknehmen“ und
  ist für alle Rollen Pflicht, am PC wie an der Theke. Der Server weist Ausgabe und Rückgabe ab, solange
  ein Punkt offen ist. „Beschädigt“ und „unsicher“ sperren das gewählte Teil (Recht „Sperren“),
  „unsicher“ mit dem festen Grund aus #234, auch am PC. Am Vorgang steht die Fassung,
  die galt (`LoanQuickCheck`). Ohne freigegebene Punkte bleibt das Häkchen.
- Prüfpunkte pflegen (#235): ansehen und ändern nur mit gültiger Sachkunde, auch für den Admin. Jede
  Änderung ist eine neue Fassung in der Hash-Kette (`CheckPointList`). Ein Modell mit eigenen Punkten
  lässt sich erst zusammenführen, wenn sie dort geleert sind. Beantworten gehört zur Prüfungsrunde
  (gültige Sachkunde, eigene offene Runde); sobald sie signiert ist, sieht jede angemeldete Rolle die
  Antworten im Prüfbericht.
- Fotos vom Schaden (#220, Felix, 27.12.2026): Aufnehmen gehört zu „Sperren …“ (ab Verleiher), an
  der Theke bei „Schaden melden“ und bei der Rückgabe mit Schaden, sonst auf der Teileseite. Bis
  zur Sperre sieht und entfernt jede Person nur ihre eigenen Fotos. Danach lässt sich nichts mehr
  hinzufügen oder entfernen; ansehen und Bilddatei löschen wie bei Befundfotos.
- Schalter „Fotos anzeigen“ (#221, Felix, 27.12.2026): gilt je Konto für Prüfmodus, Teileliste und
  Teileseite, bei Befund- und Schadensfotos (#219, #220) auch für den Prüfbericht; dort steht dann
  der Link „Foto ansehen“. Er gehört zu „Eigenes Konto und Startseite“, jede Rolle schaltet nur für sich. Aus
  heißt, der Server liefert auf diesen Seiten keine Fotos aus; an Rechten ändert er nichts. Die
  Theke und „Reservieren oder ausgeben“ (#222) zeigen Fotos immer.
- QR-Etiketten (#14): drucken gehört zu „Teile anlegen, Beschreibung, Fotos und GAL pflegen …“ (ab
  Trainer). Der QR-Code enthält nur den Link `/q/<EI>`, keine Personendaten; der Link führt nach
  der Anmeldung zur Teileseite und ist für jede Rolle mit „Verfügbarkeit sehen“ erreichbar.
- Signaturzertifikate (#18): aufnehmen und widerrufen gehört zu „Nutzer, Rollen,
  Sachkunde-Zertifikate verwalten“ (nur Admin, ohne Sachkunde-Pflicht). Zertifikate gibt es nur
  für Konten ab PSA-Sachkundig; Verleiher bekommen keine (Felix, 21.10.2026). Die Ausgabe belegen
  persönliche Anmeldung, Unterschrift des Entleihers und Hash-Kette; signiert wird nur am PC,
  ausgegeben am Tablet. Ob eine Signatur gilt, entscheidet nicht die Rolle allein:
  Zertifikat zum Signaturzeitpunkt hinterlegt und nicht widerrufen, Rolle ab PSA-Sachkundig und
  gültige Sachkunde zu diesem Zeitpunkt. Ein Widerruf darf zurückdatiert werden (verloren seit),
  nicht vorausdatiert.
- Nutzerverwaltung mit YubiKey (#95, Felix, 21.10.2026): Jede Änderung unter „Nutzer, Rollen,
  Sachkunde-Zertifikate verwalten“ bestätigt der Admin einzeln mit einem YubiKey. Dazu gehören
  Konten, Rollen, Einrichtungslinks, Passkeys, Sachkunde, Stempel, Signaturzertifikate und
  Vereinsgeräte. Es zählt nur ein Passkey mit geprüfter Herstellerbescheinigung von Yubico; die
  Bestätigung gilt einmal und nur für die eine Adresse. Ohne YubiKey bleiben nur die
  Verwaltungsbefehle auf dem Server. Lesen braucht keine Bestätigung; die vollständige Sicherung (ZIP) schon, bei jedem
  Abruf (Felix, 21.10.2026).
  Ein YubiKey bestätigt erst nach der Freigabe: den ersten eines Kontos gibt der Server frei
  (`manage.py yubikey_freigeben`), jeden weiteren ein schon freigegebener YubiKey. Wer eine
  fremde Sitzung übernimmt, kann so keinen eigenen YubiKey eintragen; einen weiteren Passkey
  richtet ein Konto mit freigegebenem YubiKey nur mit dessen Bestätigung ein.
- Prüfprotokoll (#38, Felix, 21.10.2026): Das Protokoll einer abgeschlossenen Runde herunterladen
  und das signierte hochladen darf nur der Prüfer der Runde (mit „Prüfen“, also gültiger
  Sachkunde). Zertifikat, Rolle und Sachkunde gelten zum Zeitpunkt des Hochladens; die Uhrzeit
  in der Signatur zählt nicht. Ohne Zeitstempel wird nichts gespeichert. Abgelehnte Versuche
  stehen mit Grund bei der Runde (`SignatureRejection`).
- Wirkung der Unterschrift (#165, Felix, 20.12.2026): **Eine Unterschrift darf ein Teil nie
  lockerer stellen als das, was seit der Erfassung geschehen ist. Strenger stellen darf sie es.**
  Maßgeblich ist der Zeitpunkt der Erfassung des Ergebnisses, bei einer Korrektur der Zeitpunkt
  der Korrektur. Wurde das Teil danach gesperrt, auch wenn es inzwischen wieder entsperrt ist,
  bleibt „in Ordnung“ ohne Wirkung: kein Entsperren, keine Freigabe, keine neue nächste
  Prüfung. „Mangel“ sperrt wie bisher (eine bestehende Sperre bleibt die einzige), „aussondern“
  sondert aus. Ist das Teil inzwischen ausgesondert, bleibt jedes Ergebnis ohne Wirkung. Die
  Runde wird trotzdem signiert, die übrigen Teile wirken normal. Ergebnisse ohne Wirkung
  nennt die Meldung nach dem Hochladen; Prüfbericht und Zeitleiste kennzeichnen sie, und sie
  stehen auf der Klärungsliste. Wieder frei wird ein solches Teil durch eine neue Prüfung oder
  wie bisher durch Entsperren auf der Teileseite (mit Sachkunde). Nacherfasste Papier-Runden
  (#80) und Übernahmen aus dem Altsystem behalten ihre eigenen Regeln.
- Kommentar beim Entsperren durch eine Prüfung (#165, Felix, 20.12.2026): **Ist das Teil beim
  Erfassen oder Korrigieren gesperrt, braucht auch „in Ordnung“ einen Kommentar**, z. B. was
  repariert wurde; er steht danach am Vorgang „entsperrt“. Geprüft wird im Dienst, nicht nur im
  Formular; der Prüfmodus zeigt Sperre und Grund beim Teil. Ist das Teil nicht gesperrt, bleibt
  der Kommentar bei „in Ordnung“ freiwillig. Die Regel gilt nicht für Übernahmen aus dem
  Altsystem und nicht für nacherfasste Papierprotokolle. Runden, deren Ergebnisse vor dieser
  Regel ohne Kommentar erfasst wurden, lassen sich weiter signieren.
- Nacherfasste Sperren und Sperrlager (#206, Felix, 20.12.2026): **Für die Wirkung der
  Unterschrift zählt der Zeitpunkt der Sperre, bei nacherfassten Sperren also das Datum vom
  Papier**, nicht der Zeitpunkt der Nacherfassung. Eine Papiersperre (Formular S oder A) von vor
  der Erfassung eines Ergebnisses hält „in Ordnung“ deshalb nicht auf, auch wenn sie erst danach
  nacherfasst wird. Dagegen helfen zwei feste Abläufe: **Gesperrte Teile kommen sofort ins
  Sperrlager**, bis eine Person mit gültiger Sachkunde sie entsperrt oder aussondert; und **vor
  einer Prüfung sieht die prüfende Person die noch nicht nacherfassten Papierformulare
  („Sperrung“, „Ausgabe und Rückgabe“) zum Teil an**. Eine Sperre auf Papier zählt wie eine
  Sperre in PSAgent. Die App weist nach jeder Sperre (Teileseite, Theke, Rückgabe, Signieren mit
  „Mangel“) und auf der Seite eines gesperrten Teils aufs Sperrlager hin, der Prüfmodus auf die
  Papierformulare; die Notfallmappe trägt beides auf Deckblatt und Formularen.
- Prüfberichte (Parität 9, #39, Felix, 21.10.2026): Liste, Details, signiertes PDF und der
  Prüfknopf „Unverändert?“ für alle Rollen. Altberichte stehen markiert („Altbestand,
  ungesichert“) in derselben Liste, ohne Prüfknopf. Die Berichte nennen die sachkundige
  Person; auch Viewer sehen sie (Felix, 22.10.2026). Das ist eine bewusste Ausnahme vom
  Grundsatz „Viewer sehen keine Personendaten“: Der Name der prüfenden Person gehört zum
  Prüfbericht, Entleiherdaten bleiben für Viewer gesperrt. Der Prüfknopf
  beurteilt das Zertifikat im Rückblick: Zählt, was beim Hochladen galt; eine später widerrufene
  Sachkunde, eine entzogene Rolle oder ein gestrichener YubiKey machen alte Berichte nicht
  ungültig, ein auf vorher zurückdatierter Widerruf schon.
- Archiv ausgesonderter Teile (Parität 10, #40, Felix, 22.10.2026): gehört zu „Verfügbarkeit und
  Kalender sehen“ (jede Rolle). Wer ausgesondert hat, zeigt das Archiv erst ab Verleiher, wie das
  Recht „Reservieren, ausgeben, zurücknehmen“. Die Historie auf der Teileseite hält es
  genauso (Felix, 24.10.2026): Viewer sehen dort weder Entleiher noch, wer einen Vorgang erfasst
  hat. Ausnahme bleiben die Prüfberichte mit dem Namen der prüfenden Person.
