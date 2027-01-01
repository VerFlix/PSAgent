# Runbook: Prüfprotokolle am PC mit dem YubiKey signieren

Gilt ab #38 (Schritt 3). **Mit echtem YubiKey erprobt: lokal (#21).** Android: #101 (später).

**Stand der Erprobung (20.12.2026, #21, abgenommen):** Windows 11, YubiKey 5C NFC, Yubico PIV
Tool 2.7.3 (x64), lokale Testinstanz mit künstlichen Daten. Schlüssel, Zertifikat und
Herstellerbescheinigung entstanden nach geänderter PIN, PUK und geändertem Management-Key
(`zertifikate.md`, Abschnitt 2). Mit den Korrekturen aus #198 und #199:

- Das Signier-Tool wurde frisch mit `installieren.ps1` installiert; Erstinstallation und zweiter
  Lauf enden fehlerfrei (#198).
- Der Ordner des Yubico PIV Tool stand nicht im Suchpfad; das Tool hat den YubiKey trotzdem
  erkannt (#199).
- Eine Testrunde wurde mit PIN und Berührung signiert und angenommen. `kette_pruefen` meldete
  danach alle Prüfberichte unverändert.

Der Reserve-YubiKey ist ebenfalls eingerichtet. Auf dem Server fehlt noch das Einrichten
(Zertifikate beider YubiKeys aufnehmen, Sachkunde eintragen); das gehört zur Inbetriebnahme.

## Wozu

Eine Prüfungsrunde wirkt erst, wenn der Prüfer ihr Prüfprotokoll mit seinem YubiKey signiert und
in PSAgent hochgeladen hat. Das Signier-Tool `signieren` macht das am PC:

1. Es zeigt das Protokoll an (Runde, Anzahl der Teile, Kettenkopf) und öffnet das PDF.
2. Nach „j“ fragt es die PIN; der YubiKey blinkt und will berührt werden.
3. Es signiert in das vorbereitete Feld „Sachkundiger“ und legt
   `<name>_signiert.pdf` neben das Original. Das Feld zeigt die hinterlegte Unterschrift als
   Bild, Name, Datum und „Gültig ist die digitale Signatur“.

Das Tool braucht keine Zugangsdaten zu PSAgent. Hochgeladen wird im Browser.

## 1. Einrichten (einmalig, Windows)

1. **Yubico PIV Tool** installieren (developers.yubico.com, „Yubico PIV Tool“, Windows-Installer).
   Es bringt `libykcs11.dll` mit, standardmäßig unter
   `C:\Program Files\Yubico\Yubico PIV Tool\bin\`.
2. **uv** installieren: `winget install astral-sh.uv`
3. Das Repo holen (`git clone …`) und im Repo-Ordner das Tool installieren:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\v2\signiertool\installieren.ps1
   ```

   Danach gibt es den Befehl `signieren` in jeder neuen Eingabeaufforderung. Das Skript
   installiert genau die Versionen aus `v2/signiertool/requirements.txt` (erzeugt aus
   `v2/uv.lock`, in CI mit geprüft) und prüft dabei jede Prüfsumme (#105). Das Tool selbst
   kopiert es als Python-Code, ohne Build; so läuft kein ungeprüftes Build-Werkzeug. `uv tool
   install` nicht mehr verwenden: Es nähme die Versionen, prüfte die Prüfsummen aber nicht.
4. **Schlüssel und Zertifikat** im YubiKey (Slot 9c) wie im Runbook `zertifikate.md`,
   Abschnitt 2 erzeugen, am besten mit `--algorithm ECCP256`. **Vorher PIN, PUK und
   Management-Key ändern** (dort Schritt 1); ab Werk gelten öffentlich bekannte Werte. Das
   Zertifikat in PSAgent aufnehmen lassen (Admin).
5. **Unterschrift als Bild** einmal hinterlegen, z. B. ein Scan der Unterschrift auf weißem
   Papier, zugeschnitten (PNG oder JPG):

   ```powershell
   signieren unterschrift C:\Pfad\unterschrift.png
   ```

   Das Bild liegt danach unter `%APPDATA%\PSAgent\unterschrift.png`, nicht im Repo. Ohne Bild
   zeigt das Feld nur den Text.

Liegt `libykcs11.dll` woanders: `--modul <Pfad>` beim Signieren angeben oder die
Umgebungsvariable `PSAGENT_PKCS11_MODUL` setzen, jeweils mit dem Ordner. Die Hilfs-DLLs aus
demselben Ordner (`libykpiv.dll`, `libcrypto-3-x64.dll` u. a.) lädt das Tool selbst mit; der
Suchpfad muss dafür nicht geändert werden (#199).

## 2. Je Prüfungsrunde

Vor dem Prüfen (#206): Gesperrte Teile liegen im Sperrlager. Liegen noch Papierformulare aus
dem Notbetrieb („Sperrung“, „Ausgabe und Rückgabe“), die nicht nacherfasst sind, diese zum Teil
durchsehen. Eine Sperre auf Papier zählt wie eine Sperre in PSAgent; das Teil nur dann „in
Ordnung“ setzen, wenn der Grund der Sperre geprüft und behoben ist.

1. In PSAgent im Prüfmodus die Runde abschließen und **„Prüfprotokoll zum Signieren (PDF)“**
   herunterladen.
2. YubiKey anstecken (nur einen) und signieren:

   ```powershell
   signieren "$HOME\Downloads\Pruefprotokoll_Runde_12.pdf"
   ```

3. Angaben prüfen, das geöffnete PDF ansehen, mit `j` bestätigen, PIN eingeben, YubiKey
   berühren.
4. Im Prüfmodus bei derselben Runde **`Pruefprotokoll_Runde_12_signiert.pdf`** hochladen
   („Signatur prüfen und Runde wirksam machen“).

Der Server lehnt ab, wenn das PDF nicht genau das heruntergeladene ist, nach dem Signieren
verändert wurde, das Zertifikat nicht hinterlegt oder widerrufen ist oder die Sachkunde beim
Hochladen nicht gilt. Der Grund steht in der Meldung.

Wurde ein Teil nach der Erfassung gesperrt oder ausgesondert, wird die Runde trotzdem signiert,
aber dieses Ergebnis wirkt nicht (#165). Die Meldung nennt Teil und Grund als Warnung, der Fall
steht auf der Klärungsliste. Ein gesperrtes Teil in einer neuen Prüfungsrunde prüfen (oder mit
Sachkunde auf der Teileseite entsperren); ein ausgesondertes bleibt ausgesondert.

Sperrt die Runde ein Teil mit „Mangel“, weist die Meldung aufs Sperrlager hin: Das Teil kommt
dorthin, bis es mit Sachkunde entsperrt oder ausgesondert wird (#206).

### Import-Siegel des Altbestands (einmalig, #223)

Nach dem Import der Altdaten wird das Import-Siegel genauso signiert: herunterladen, `signieren`,
hochladen, aber auf der Seite „Import-Siegel“ (Hinweis auf der Startseite) statt im Prüfmodus. Das
Tool zeigt „Import-Siegel des Altbestands“ statt der Runde. Ablauf: `docs/altsystem-import.md`.
**Mit echtem YubiKey und echtem Zeitstempeldienst noch nicht erprobt** (lokal).

### Prüfpunkte einmal mit dem YubiKey erproben (#235)

**Noch nicht erprobt** (lokal). Nur an der lokalen Testinstanz und mit künstlichen Teilen. Das
Signier-Tool hat sich nicht geändert und muss nicht neu installiert werden.

1. Vor dem Update eine Runde mit einem Teil abschließen, aber noch nicht signieren.
2. Den neuen Stand holen, `uv sync` und `uv run python manage.py migrate` ausführen, neu starten.
3. Die Runde aus Schritt 1 wie in Abschnitt 2 signieren und hochladen. Sie wird angenommen.
4. Unter „Verwaltung“, „Prüfpunkte“ für eine Art zwei Testpunkte speichern.
5. In einer neuen Runde ein Teil dieser Art prüfen (EI mit passendem Kürzel, z. B. `DAV-HL-G-901`):
   „Alle in Ordnung“, dann einen Punkt auf „auffällig“ mit Kommentar, Ergebnis wählen, speichern.
6. Abschließen, das PDF ansehen (beide Punkte mit Antwort und Kommentar), signieren, hochladen.
7. Die Liste der Prüfpunkte ändern. Danach an beiden Prüfberichten „Unverändert?“ drücken und
   `uv run python manage.py kette_pruefen` ausführen: keine Veränderung.

## 3. Wenn etwas nicht klappt

| Meldung | Abhilfe |
| --- | --- |
| PKCS#11-Modul nicht gefunden | Yubico PIV Tool installieren oder `--modul` angeben |
| PKCS#11-Modul lässt sich nicht laden | Yubico PIV Tool (64 Bit) neu installieren: Neben `libykcs11.dll` fehlt eine Hilfs-DLL aus ihrem Ordner |
| Kein YubiKey gefunden | YubiKey anstecken; ggf. ab- und wieder anstecken |
| Mehrere YubiKeys gefunden | Nur einen YubiKey anstecken |
| YubiKey nicht erreichbar oder PIN falsch | PIN prüfen. Nach drei falschen Versuchen ist die PIN gesperrt; entsperren mit der PUK (`ykman piv access unblock-pin`) |
| Das PDF ist bereits signiert | Das Original nehmen, nicht die `_signiert`-Datei |
| `…_signiert.pdf` gibt es schon | Alte Datei umbenennen oder löschen |

## 4. Aktualisieren

Nach einem `git pull` dasselbe Skript noch einmal ausführen; es ersetzt die alte Installation:

```powershell
powershell -ExecutionPolicy Bypass -File .\v2\signiertool\installieren.ps1
```

## Signierte Berichte prüfen

`signieren pruefen <Bericht.pdf>` prüft einen signierten Prüfbericht ohne Server und ohne
YubiKey (#19): `docs/runbooks/pruefwerkzeug.md`, Abschnitt 5.

## Alternative: Adobe Acrobat Reader

Laut Konzept geht auch Acrobat Reader unter Windows (YubiKey über den Yubico Minidriver). Es muss
in das vorhandene Feld „Sachkundiger“ signiert werden und darf sonst nichts ändern, sonst lehnt
der Server ab. **Noch nicht erprobt** (#21).
