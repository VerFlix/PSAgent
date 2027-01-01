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
| Sperren, jederzeit (mit Pflichtkommentar) | **Schaden melden**; **Rückgabe** mit Schaden; **„Unsicher“** bei Ausgabe und Rückgabe; **Ausgabe → Unterschrift** („beschädigt“ oder „unsicher“ in der Kurzkontrolle) |
| Ausleihen nacherfassen (Notbetrieb) | „Notbetrieb“ → nacherfassen (eigene) |
| Inventur: Teile scannen, Ergebnis sehen | „Teile“ → **Inventur** (normale Ansicht, mit Kamera oder Handscanner), am Regal mit dem eigenen Handy |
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
- **Geführte Kurzkontrolle** (#230): Sind für eine Art Punkte freigegeben, stehen sie vor der
  Unterschrift mit Bildern, je Art einmal. Jeder Punkt braucht eine Antwort; ein Knopf setzt die offenen
  einer Art auf „in Ordnung“. „Beschädigt“ und „unsicher“ (#234) fragen nach dem Teil und sperren nur
  dieses, der Rest geht ohne es weiter. Für Teile ohne Punkte bleibt das Häkchen. Bei der
  **Rückgabe** ebenso, aber nur für die Arten, die zurückkommen; „beschädigt“ und „unsicher“ verlangen dort
  ein gesperrtes Teil dieser Art, also „Schaden“ mit Grund oder „Unsicher“ mit Satz.
- **Unsicher** (#234): vor der Unterschrift an jedem Teil und bei der Rückgabe je Teil neben „Schaden“.
  Wer zweifelt, schreibt einen Satz dazu (Pflicht), auf Wunsch mit Foto. Nur dieses Teil wird
  gesperrt, mit dem Grund „unsicher, bitte ansehen“; die übrigen gehen normal raus oder zurück. Bei
  einer Ausgabe läuft der Vorgang ohne das Teil weiter, eine Reservierung dafür bleibt stehen. Auf
  Wunsch geht sofort eine Mail an die Sachkundigen (Schalter beim Admin, anfangs aus); gesperrt ist
  das Teil auch, wenn sie scheitert.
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

## Theke-Tablet einrichten: Vollbild (#157)

Die Theke lässt sich in Chrome als App installieren. Ihr Symbol öffnet sie im Vollbild, ohne
Adress- und Tableiste. Es bleibt Chrome: Kamera-Scan, Vereinsgerät und Offline-Notfallmappe
laufen weiter. Ein Kiosk-Modus ist das nicht, man kann die App verlassen (Festlegung Felix,
05.11.2026).

Zuerst „Theke-Gerät einrichten“ (oben) ganz durchgehen, in Chrome. Danach am Tablet:

1. **Installieren:** In Chrome `https://psagent.<tailnet>.ts.net/theke/` öffnen, Dreipunkt-Menü →
   „App installieren“ (oder „Zum Startbildschirm hinzufügen“ → „Installieren“). Chrome bietet
   „PSAgent Theke“ nur an, wenn das Gerät als „Theke“ festgelegt ist. Anderswo lässt sich über das
   Chrome-Menü zwar jede Seite von Hand als App ablegen, aber ohne Symbol und Vollbild der Theke.
2. **Symbol „Theke“** auf den Startbildschirm oder ins Dock legen, andere Symbole dort wegräumen.
3. **Notfallmappe griffbereit halten:** Im Vollbild gibt es keine Adresszeile. Ist der Server
   nicht erreichbar, kommt man aus der Theke nicht zur Offline-Kopie. Darum in Chrome (nicht in der
   Theke) das Lesezeichen aus `runbooks/notbetrieb.md`, Abschnitt 1, anlegen und das Chrome-Symbol
   neben der Theke lassen.
4. **Größer stellen:** In den Android-Einstellungen unter „Display“ die „Anzeigegröße“ und die
   „Schriftgröße“ eine Stufe erhöhen. Die Theke passt ab 960 px Breite ohne seitliches Scrollen.
5. **Akku schonen:** Das Tablet hängt dauernd am Strom. In den Akku-Einstellungen den Akkuschutz
   einschalten (begrenzt das Laden, oft auf 80 %). Nicht jedes Tablet hat ihn.
6. **Freiwillig, App anheften:** Unter „Sicherheit“ einschalten und die Theke in der Übersicht der
   letzten Apps anheften. Dann verlässt sie niemand aus Versehen. Die Offline-Notfallmappe ist so
   lange nicht erreichbar; wer an der Theke steht, muss das Lösen kennen.

**Zurück** geht es im Vollbild mit der Zurück-Geste (vom Rand wischen) oder über „Start“ bzw.
„PSAgent“ oben links.

**Prüfen** (am Tablet noch nicht nachgestellt; Bezeichnungen können je nach Gerät abweichen):

- [ ] Chrome bietet die Installation an, das Symbol ist das weiße Schild auf Grün.
- [ ] Das Symbol öffnet die Theke ohne Adress- und Tableiste, auch nach dem Abmelden.
- [ ] Anmelden mit QR-Karte (Kamera) und PIN.
- [ ] Eine Ausgabe mit Kamera-Scan und Unterschrift, danach die Rückgabe.
- [ ] **Bildschirmtastatur:** Beim Anlegen einer Person auch das unterste Feld antippen. Es muss
      über der Tastatur zu sehen sein. Es gibt Berichte, dass sie im Vollbild Felder verdeckt. Dann
      in `counter/webapp.py` bei `display` und `display_override` auf `standalone` wechseln: auch
      ohne Adress- und Tableiste, nur die Statuszeile von Android bleibt sichtbar.
- [ ] Die GAL eines Teils öffnen und mit der Zurück-Geste wieder in die Theke kommen.
- [ ] Flugmodus: Das Lesezeichen in Chrome öffnet die Offline-Notfallmappe.

**Ändert sich Name, Symbol oder Anzeigeart,** übernimmt Chrome das nicht sofort. Schneller geht es,
die App zu entfernen und neu zu installieren. Dabei **nicht** die Website-Daten löschen: Daran
hängen das Festlegen als Vereinsgerät und die Offline-Kopie.
