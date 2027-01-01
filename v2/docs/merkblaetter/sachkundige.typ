#import "vorlage.typ": *
#show: merkblatt.with(
  nummer: 2,
  titel: "PSA prüfen und signieren",
  groesse: 10.5pt,
  untertitel: "Für PSA-Sachkundige mit gültiger Sachkunde. Jeder Kasten ist ein Knopf auf dem Bildschirm.",
)

#wichtig[
  *Dein YubiKey hat zwei PINs:* eine zum *Anmelden* und eine zum *Signieren*. \
  Nach drei falschen Versuchen ist die PIN zum Signieren gesperrt. Dann nicht weiter probieren, sondern
  Hilfe holen.
]
#abschnitt[1. Anmelden][
  + YubiKey einstecken.
  + #knopf[Mit Passkey anmelden]
  + PIN zum Anmelden eintippen. YubiKey berühren.
]
#abschnitt[2. Prüfen][
  + Liegen noch Papierformulare aus dem Notbetrieb im Fach? Zuerst durchsehen. Eine Sperre auf Papier gilt.
  + Im Menü #knopf[Prüfmodus], dann #knopf[Prüfungsrunde beginnen]
  + EI eintippen, dann #knopf[Öffnen]. Oder #knopf[Kamera starten] und das QR-Etikett scannen.
  + EI auf dem Teil mit dem Bildschirm vergleichen. Teil prüfen.
  + Stehen dort #feld[Prüfpunkte]? Jeden beantworten. Nur wenn es stimmt: #knopf[Alle in Ordnung] \
    Bei #feld[auffällig] und #feld[nicht geprüft] einen Kommentar dazuschreiben.
  + Ergebnis wählen: #knopf[in Ordnung] oder #knopf[Mangel, sperren] oder #knopf[aussondern] (endgültig!)
  + Kommentar schreiben, ohne Namen. Pflicht bei Mangel, beim Aussondern und wenn das Teil gesperrt ist.
  + Mangel? Das Teil sofort ins Sperrlager legen. PSAgent sperrt es erst nach dem Signieren.
  + Nächste Prüfung: #knopf[+6 Monate] oder #knopf[+1 Jahr]. Beim Aussondern entfällt das.
  + #knopf[Speichern und weiter]. Für jedes Teil ab Schritt 3 wiederholen.
  + Alle Teile fertig? #knopf[Runde abschließen]. Danach lässt sich nichts mehr ändern.
]
#abschnitt[3. Signieren am PC mit dem Signier-Tool][
  *Erst mit der Signatur wirkt die Prüfung.* Bis dahin ändert sich in PSAgent nichts am Teil.
  + #knopf[Prüfprotokoll zum Signieren (PDF)] anklicken. Die Datei landet im Ordner „Downloads“.
  + Nur *einen* YubiKey einstecken.
  + Das Programm „PowerShell“ öffnen. Diese Zeile eintippen, mit deiner Nummer statt 12, dann Enter: \
    #box(stroke: 0.6pt, inset: 5pt, raw("signieren \"$HOME\\Downloads\\Pruefprotokoll_Runde_12.pdf\""))
  + Das PDF öffnet sich. Ansehen: Stimmt alles?
  + Bei #feld[Jetzt signieren? (j/n)] ein *j* eintippen, dann Enter.
  + PIN zum Signieren eintippen, dann Enter. Beim Tippen siehst du nichts, das ist richtig so.
  + Der YubiKey blinkt: berühren.
  + Zurück in den Prüfmodus. Bei #feld[Signiertes Prüfprotokoll hochladen] die Datei mit *\_signiert* am
    Ende wählen.
  + #knopf[Signatur prüfen und Runde wirksam machen]
]
#abschnitt[4. Danach][
  + Meldung lesen. Steht dort #feld[Nicht übernommen], das genannte Teil ansehen und neu prüfen.
  + Nach einer halben Stunde: im Menü #knopf[Notbetrieb], dann
    #knopf[Neueste Notfallmappe herunterladen (PDF)]. \
    Ausdrucken, ins Fach legen und die alte Mappe vernichten. Ausgefüllte Formulare behalten!
]
#abschnitt[5. Hat jemand an der Theke „Unsicher“ gewählt?][
  + Startseite: Bei #feld[zu entscheiden] auf #knopf[Ansehen] klicken. Das Teil im Sperrlager selbst ansehen.
  + Kommentar schreiben, dann #knopf[Entsperren]. Oder ohne Kommentar #knopf[Zur Prüfung vormerken].
]
