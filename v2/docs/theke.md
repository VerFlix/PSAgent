# Theke: jede Verleiher-Funktion erreichbar (#127)

An der Theke (Tablet, Vereinsgerät der Art „Theke“) gelten höchstens Verleiher-Rechte (#126).
Festlegung (Felix, 31.10.2026): „Den Verleihern fehlt keine Funktion.“ Diese Liste nennt zu
jeder Zeile der Rechtetabelle, die ein Verleiher hat, den Weg an der Theke. Der Test
`tests/counter/test_function_list.py` prüft, dass keine Zeile fehlt. Kommt ein neues Recht für
Verleiher dazu, gehört es hierher.

Eigene Touch-Seiten sind **fett** gesetzt. Alles andere öffnet die normale Ansicht; am
Theke-Gerät ist sie für Touch vergrößert (Knöpfe mindestens 48 px).

| Recht (Rechtetabelle) | Weg an der Theke |
| --- | --- |
| Eigenes Konto und Startseite | Startseite der Theke; „Mein Konto“ (normale Ansicht) |
| Verfügbarkeit und Kalender sehen (ohne Personendaten) | „Kalender“; in der Ausgabe nur freie Teile (**Ausgabe → Teile**) |
| Kontaktdaten der Entleiher sehen | nur laufende Ausleihen: „Vorgänge“ → Vorgang; an der Theke selbst nur Namen |
| Reservieren, ausgeben, zurücknehmen | **Ausgabe** (vier Schritte), **Reservierung abholen**, **Rückgabe**, **Heute**; „Reservieren“ (normale Ansicht) |
| Ausleihe verlängern (im Rahmen der Grenzen) | **Rückgabe → Verlängern statt zurückgeben**, **Heute → Verlängern**; am PC Vorgang → Verlängern |
| Reservierungen anderer ändern oder stornieren | nur eigene: „Vorgänge“ → Vorgang → stornieren |
| Entleiher anlegen, auch ohne Ausleihe | **Ausgabe → Entleiher → Neue Person anlegen**; „Person anlegen“ |
| Mitgliedsausweis mit Entleiher verbinden | **Ausgabe → Entleiher** (Ausweis scannen, neue Person); „Mitgliedsausweis verbinden“ |
| Sperren, jederzeit (mit Pflichtkommentar) | **Schaden melden**; **Rückgabe** mit Schaden |
| Ausleihen nacherfassen (Notbetrieb) | „Notbetrieb“ → nacherfassen (eigene) |
| Prüfberichte sehen, signiertes PDF laden, auf Unverändertheit prüfen | „Prüfberichte“ |
| An der Theke anmelden (QR-Code + PIN oder Passwort), dort höchstens Verleiher-Rechte | Anmeldeseite des Theke-Geräts: **QR-Karte per Kamera** (oder Handscanner) und PIN, oder Passwort |
| Eigene PIN setzen, eigenen QR-Code drucken (Theke) | nur am PC: „Mein Konto“ (nicht in einer Sitzung per PIN, #126) |

Weitere Wege an der Theke:

- **Quittung erneut senden** und **Erinnerungen für einen Vorgang abschalten**: „Vorgänge“ →
  Vorgang (gehört zu „Reservieren, ausgeben, zurücknehmen“).
- **Fotos der Teile** (#217): in „Teile“, bei den EI-Vorschlägen, vor der Unterschrift und bei der
  Rückgabe. Antippen zeigt das Foto groß (nicht bei den Vorschlägen, dort wählt es das Teil). Das
  Foto hilft nur beim Erkennen, es zählt die EI. Gepflegt wird es auf der Teileseite, ab
  Trainer/Materialwart (#216).
- **Foto vom Schaden** (#220, freiwillig): bei „Schaden melden“ und bei der Rückgabe je Teil, an dem
  „Schaden“ angekreuzt ist. „Schaden melden“ zeigt zuerst das Foto des Teils zum Vergleichen. Das
  Foto steht danach in der Zeitleiste der Teileseite und im Prüfmodus beim Hinweis „ist gesperrt“.
  Gesperrt wird immer, auch wenn ein Foto scheitert. Der Kommentar bleibt Pflicht wie bisher.
- **Tauschen** (#218): in „Teile“ zeigt der Knopf alle Teile, die für die Zeile frei sind, als
  Bilder; bei Gurten nur passende Größen, genau passende zuerst. Antippen übernimmt das Teil,
  „Abbrechen“ lässt die Zeile, wie sie ist. Der Server prüft das Teil dabei erneut. Von Hand
  eingegebene Teile tauscht man durch Entfernen und neu Eingeben.
- **Notfallmappe**: „Notbetrieb“; auf Vereinsgeräten auch offline (#52).
- **Theke-Einstellungen** (Art-Kürzel, Schnellzugriff, nach Größe, Vorauswahl der Dauer): nur
  Admin mit YubiKey, also am PC; die Theke zeigt den Link nur dem Admin.

## Theke-Gerät einrichten

Einmal je Gerät, in dieser Reihenfolge:

1. **Tailscale:** `runbooks/server-einrichten.md`, Abschnitt 2.1, „Theken-Tablet“.
2. **Browser: keine Passwörter speichern, nichts automatisch ausfüllen.** Das gilt für jeden
   Browser auf dem Gerät, den jemand für PSAgent nutzen könnte.
   - Das Anbieten zum Speichern von Passwörtern und Passkeys ausschalten.
   - Das automatische Anmelden und das automatische Ausfüllen (auch Adressen und
     Zahlungsmethoden) ausschalten.
   - Vorhandene Einträge für `psagent.<tailnet>.ts.net` löschen; ausgeschaltet wird nur das
     Speichern, alte Einträge füllt der Browser weiter aus. Ist im Browser ein Google-Konto
     angemeldet, können die Einträge auch dort liegen. Am Theke-Gerät kein privates Konto anmelden.
3. **Festlegen:** Ein Admin meldet sich am Gerät an und legt es unter „Konto“ als Vereinsgerät
   mit dem Häkchen „Theke“ fest.
4. **Prüfen:** Mit QR-Karte und PIN anmelden, danach ab- und mit Benutzername und Passwort
   anmelden. Beide Male darf der Browser nicht fragen, ob er etwas speichern soll, und nach dem
   Abmelden müssen alle Felder leer sein.

**Warum Schritt 2?** Browser bieten bei Passwortfeldern an, die Eingaben zu speichern, meist auch
bei `autocomplete="off"`. Tippt jemand am gemeinsamen Gerät auf „Speichern“, können andere sich
dort als diese Person anmelden. Die Felder für Kennung und PIN sind deshalb als Einmalcode
gekennzeichnet (`autocomplete="one-time-code"`); Chromium am PC fragt dann nicht mehr. Das ersetzt
Schritt 2 nicht: Für Benutzername und Passwort gilt es nicht, von Hand lässt sich weiter speichern,
und andere Browser können sich anders verhalten.

**Chrome für Android** (nach der
[Google-Hilfe](https://support.google.com/chrome/answer/6197437?hl=de&co=GENIE.Platform%3DAndroid),
Stand Dezember 2026; am Theken-Tablet noch nicht nachgestellt, Bezeichnungen können je nach
Version abweichen): Dreipunkt-Menü → „Einstellungen“ → „Google Passwortmanager“ (je nach Version
unter „Autofill und Passwörter“). Dort

- über das Zahnrad „Speichern von Passwörtern anbieten“ und „Automatisch anmelden“ ausschalten;
- einen gespeicherten Eintrag antippen und löschen. „Alle Daten löschen“ nur nehmen, wenn kein
  Google-Konto mit anderen Passwörtern oder Passkeys angemeldet ist.

**War schon etwas gespeichert?** Dann gilt es als bekannt: Die Person setzt am PC eine neue PIN
und druckt eine neue QR-Karte („Konto“; die alte Karte gilt danach nicht mehr). Bei einem
gespeicherten Passwort stellt der Admin einen neuen Einrichtungslink aus, über den sie ein neues setzt.
