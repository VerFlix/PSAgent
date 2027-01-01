#import "vorlage.typ": *
#show: merkblatt.with(
  nummer: 3,
  titel: "Notbetrieb",
  untertitel: "PSAgent ist nicht erreichbar? Dann geht es mit der Notfallmappe auf Papier weiter.",
)

#abschnitt[1. Kurz prüfen][
  + Hat das Gerät Internet? Ist „Tailscale“ eingeschaltet?
  + Geht PSAgent an einem anderen Gerät?
  + Nach wenigen Minuten immer noch nicht? Hilfe anrufen (unten) und auf Papier weitermachen.
]
#abschnitt[2. Notfallmappe holen][
  + Die gedruckte Mappe liegt im festen Fach.
  + Am Theken-Tablet gibt es sie auch ohne Internet: Theke verlassen, *Chrome* öffnen, Lesezeichen der
    Notfallmappe antippen.
  + Vorn steht der Stand. Hast du beide, gilt die Liste mit dem neueren Stand.
]
#abschnitt[3. Ausgabe: Formular A, #feld[Ausgabe und Rückgabe]][
  + Teil in der Liste #feld[Teile] suchen. Ausgeben nur, wenn *alles* stimmt:
    - Es ist nicht gesperrt und nicht #feld[neu, nicht freigegeben].
    - Die nächste Prüfung ist *nach* dem Tag der Rückgabe. Bei #feld[keine PSA] ist das egal.
    - Es ist in #feld[Ausleihen und Reservierungen] für diese Zeit nicht vergeben.
    - Im Fach liegt kein ausgefülltes Formular, auf dem es gesperrt oder ausgegeben ist.
  + Teil ansehen. Gebrauchsanleitung (GAL) mitgeben oder zeigen. Beides ankreuzen.
  + Ausfüllen: Datum, Rückgabe geplant, EI, Name, Adresse und Telefon oder E-Mail.
  + Beide unterschreiben. Für jede Ausgabe ein neues Blatt.
]
#abschnitt[4. Rückgabe: unten auf demselben Formular A][
  + Schon vor dem Ausfall ausgeliehen? Neues Formular A nehmen. Nur EI und Rückgabe-Teil ausfüllen.
  + Teil ansehen. Datum eintragen, ankreuzen, beide unterschreiben.
  + Kaputt? #feld[Sperrung nötig] ankreuzen, EI und Grund dazuschreiben. Teil sofort ins Sperrlager.
]
#abschnitt[5. Schaden oder Zweifel: Formular S, #feld[Sperrung]][
  + EI, Grund, Datum und dein Name in eine Zeile. Unterschreiben.
  + Teil sofort ins Sperrlager legen. Sperren dürfen alle ab Verleiher.
]
#wichtig[
  - Ausgefüllte Formulare kommen ins Fach. *Kein Blatt wegwerfen.* Verschrieben? Durchstreichen und behalten.
  - Reservierungen nur vormerken, nicht zusagen. In Gründe und Kommentare keine Namen schreiben.
  - Prüfen, Entsperren, Aussondern: nur PSA-Sachkundige, auf Formular P #feld[Prüfprotokoll]. Vorher die
    Formulare S und A zum Teil ansehen.
]
#abschnitt[6. PSAgent geht wieder: nacherfassen, möglichst innerhalb von 7 Tagen][
  + Anmelden, dann #knopf[Notbetrieb]
  + In dieser Reihenfolge: #knopf[Sperrungen nacherfassen],
    #knopf[Ausgaben und Rückgaben nacherfassen], #knopf[Prüfprotokolle nacherfassen] \
    Verleiher erfassen ihre eigenen Ausgaben, PSA-Sachkundige ihre eigenen Prüfprotokolle.
  + Je Blatt: Formularnummer eintippen, Blatt fotografieren, Angaben *mit dem Datum vom Papier* eintragen.
  + #knopf[Nacherfassen]. Das Papier danach abheften.
]
