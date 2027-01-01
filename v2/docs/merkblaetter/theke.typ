#import "vorlage.typ": *
#show: merkblatt.with(
  nummer: 1,
  titel: "Verleih an der Theke",
  untertitel: "Für Verleiher. Jeder Kasten ist ein Knopf auf dem Bildschirm.",
)

#grid(
  columns: (1fr, 1fr),
  column-gutter: 14pt,
  [
    #abschnitt[Einmal vorab am PC: PIN und QR-Karte][
      + Anmelden. Unten links auf deinen Namen klicken.
      + Eine PIN mit 6 Ziffern zweimal eintippen.
      + #knopf[PIN setzen]
      + #knopf[QR-Code drucken]
      + Karte ausschneiden. Den Rest der Seite vernichten.
      Karte verloren? Sofort hier #knopf[Neuen QR-Code drucken]. Die alte Karte gilt dann nicht mehr.
    ]
    #abschnitt[Am Tablet anmelden][
      + #knopf[QR-Code per Kamera scannen]
      + QR-Karte vor die Kamera halten.
      + PIN eintippen.
      + #knopf[Anmelden]
      Nach jedem Vorgang meldet dich das Tablet ab. Ebenso nach 3 Minuten ohne Eingabe.
    ]
    #abschnitt[Rückgabe][
      + #knopf[Rückgabe]
      + Den Namen antippen.
      + Zurückgegebene Teile ankreuzen. Sind alle da: #knopf[Alle zurück]
      + Jedes Teil ansehen.
      + Etwas kaputt? Am Teil #feld[Schaden] ankreuzen. Darunter den Grund antippen.
      + Nicht sicher? Am Teil #feld[Unsicher] ankreuzen. In einem Satz schreiben, was unklar ist.
      + #feld[Kurzprüfung durchgeführt] ankreuzen.
      + Unterschreiben lassen.
      + #knopf[Zurücknehmen]
      + Kaputte und unsichere Teile sofort ins Sperrlager legen.
    ]
  ],
  [
    #abschnitt[Ausgabe][
      + #knopf[Ausgabe]
      + Dauer antippen, zum Beispiel #knopf[1 Woche]. \
        Reserviert? #knopf[Reservierung abholen], dann den Namen antippen und weiter bei Schritt 7.
      + Gurt: Größe antippen. Helm: #knopf[+] antippen. \
        Anderes Teil: #knopf[QR-Etikett mit der Kamera lesen]
      + EI auf dem Teil mit dem Bildschirm vergleichen. Nicht gleich? #knopf[Tauschen]
      + #knopf[Weiter: Entleiher]
      + Namen suchen und antippen. \
        Neue Person? Angaben eintragen, dann #knopf[Anlegen] und weiter bei Schritt 8.
      + Fragen: „Stimmen Adresse, Telefon und E-Mail noch?“ \
        Ja: #knopf[unverändert (nachgefragt)] \
        Nein: #knopf[Neue Angaben eintragen], danach #knopf[Neue Angaben speichern]
      + #knopf[Weiter: Unterschrift]
      + Jedes Teil ansehen. Nicht sicher? Am Teil #knopf[Unsicher], einen Satz schreiben, dann
        #knopf[Sperren und ohne dieses Teil weiter]
      + #feld[Kurzkontrolle durchgeführt] ankreuzen.
      + Gebrauchsanleitung (GAL) mitgeben oder zeigen. #feld[GAL bereitgestellt] ankreuzen.
      + Unterschreiben lassen.
      + #knopf[Ausgeben]
    ]
    #abschnitt[Schaden melden (ohne Rückgabe)][
      + #knopf[Schaden melden]
      + EI eintippen, dann #knopf[Teil wählen]. \
        Oder: #knopf[QR-Etikett mit der Kamera lesen]
      + EI vergleichen: Ist es dieses Teil?
      + Grund antippen.
      + #feld[Was ist beschädigt?] kurz ausfüllen. Keine Namen!
      + #knopf[Sperren]
      + Teil sofort ins Sperrlager legen.
    ]
  ],
)
#wichtig[
  *Im Zweifel nicht ausgeben, sondern sperren.* Das darfst du immer. Das Teil kommt sofort ins
  Sperrlager. Entsperren dürfen nur PSA-Sachkundige. \
  *PSAgent geht nicht?* Nimm das Merkblatt „Notbetrieb“.
]
