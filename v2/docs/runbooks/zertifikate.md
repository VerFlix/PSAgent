# Runbook: Signaturzertifikate der YubiKeys aufnehmen und widerrufen

Gilt ab #18. **Schlüssel erzeugen und PIN setzen: nur Felix. Erproben mit echtem YubiKey:
lokal (#21).** In der Cloud gibt es nur künstliche Test-YubiKeys.

## Wozu

Die Zertifikatsliste bestimmt, wessen Signatur der Server unter Prüfprotokollen annimmt (#38).
Sie enthält nur öffentliche Schlüssel, darf sich aber nicht unbemerkt ändern. Darum:

- Aufgenommen wird nur ein Zertifikat mit **Herstellerbescheinigung (Attestation) von Yubico**:
  Schlüssel im YubiKey erzeugt, Slot 9c, zugelassene Seriennummer, „PIN und Berührung bei jeder
  Signatur“.
- Aufnahme und Widerruf werden **nur angehängt** und stehen in der **Hash-Kette**. Die tägliche
  Zeugen-Mail an den Vorstand nennt die Fingerabdrücke aller Zertifikate.
- Beim Prüfen einer Signatur gleicht der Server die Liste mit ihren Kettengliedern ab und prüft
  die Herstellerbescheinigung erneut. Wurde die Liste an der App vorbei geändert, nimmt er keine
  Signatur an.

## 1. Einstellungen (einmalig)

1. Die Zertifikate der Yubico-Bescheinigung laden.
   - Die Seite `developers.yubico.com/PKI/` war zuletzt nicht erreichbar. Maßgeblich ist die Liste.
   - Yubico führt alle Wurzelzertifikate in der Liste
     `https://developers.yubico.com/PKI/yubico-ca-certs.txt`. Die Liste ist mit OpenPGP signiert;
     die Signatur liegt daneben als `.sig`, Schlüssel und Anleitung stehen unter
     `https://developers.yubico.com/Software_Projects/Software_Signing.html`.
   - Die Zwischenzertifikate stehen in `yubico-intermediate.pem`.
   - Die PIV-Bescheinigung endet je nach Firmware an einer anderen Wurzel: bis 5.7.3 an
     „Yubico PIV Root CA Serial 263751“, ab 5.7.4 an „Yubico Attestation Root 1“, über
     Zwischenzertifikate. Die Firmware zeigt `ykman info`.

   Auf dem Server laden und die Fingerabdrücke anzeigen:

   ```bash
   mkdir -p /tmp/yubico && cd /tmp/yubico
   for f in yubico-piv-ca-1.pem yubico-ca-1.pem yubico-fido-ca-1.pem yubico-fido-ca-2.pem \
            yubico-intermediate.pem; do
     curl -fsSLO "https://developers.yubico.com/PKI/$f"
   done
   for f in yubico-piv-ca-1.pem yubico-ca-1.pem yubico-fido-ca-1.pem yubico-fido-ca-2.pem; do
     openssl x509 -in "$f" -noout -subject -fingerprint -sha256
   done
   ```

   Die Fingerabdrücke müssen mit den Zertifikaten in der Liste übereinstimmen (Stand der Liste
   03.02.2025):

   | Datei | Name | SHA-256 |
   | --- | --- | --- |
   | `yubico-piv-ca-1.pem` | Yubico PIV Root CA Serial 263751 | `63:EC:E9:14:E5:4D:D8:79:15:F3:40:33:C8:5A:F4:C0:69:6B:A1:51:2F:8A:DD:66:CE:D7:38:33:12:07:B5:46` |
   | `yubico-ca-1.pem` | Yubico Attestation Root 1 | `62:76:0C:6A:6E:F9:16:79:F4:54:C8:90:2B:80:FD:00:98:25:B3:F2:5D:A9:0F:1F:BA:CE:2E:C6:58:6C:D5:A8` |
   | `yubico-fido-ca-1.pem` | Yubico U2F Root CA Serial 457200631 | `0F:A1:38:6F:80:EB:87:13:26:3A:E5:C1:D8:4D:EB:45:5B:DF:08:AE:A5:0A:B0:55:03:CE:FE:E8:2B:09:2D:42` |
   | `yubico-fido-ca-2.pem` | Yubico FIDO Root CA Serial 450203556 | `35:F1:A5:4B:35:3B:FB:71:1E:6D:42:AD:BE:B7:6C:0E:9D:EA:D0:95:01:8E:6A:94:78:3B:A2:19:2F:D6:FA:AD` |

   Dann beide PIV-Wurzeln und die Zwischenzertifikate in eine Datei legen. PSAgent liest alle
   Zertifikate aus der Datei; die Zwischenzertifikate gelten dort wie Wurzeln, das ist gewollt:

   ```bash
   cat yubico-piv-ca-1.pem yubico-ca-1.pem yubico-intermediate.pem > yubico-piv-ca.pem
   sudo install -m 644 yubico-piv-ca.pem /etc/psagent/certs/yubico-piv-ca.pem
   ```

   Pfad in `PSAGENT_YUBICO_CA_PATH` eintragen. Den Ordner `/tmp/yubico` erst nach Abschnitt 3
   löschen, dort werden dieselben Dateien gebraucht.
2. Die Seriennummern der zugelassenen YubiKeys (`ykman list --serials`) durch Komma getrennt in
   `PSAGENT_YUBIKEY_SERIALS` eintragen. Ein YubiKey, der hier fehlt, signiert nicht mehr, auch
   wenn sein Zertifikat in der Liste steht. Läuft die App schon, danach die Container neu
   erstellen (`server-einrichten.md`, Schritt 5.2).

Beides liegt außerhalb der Datenbank. Wer nur die Datenbank ändern kann, bringt so keinen
fremden Schlüssel unter.

## 2. Schlüssel und Zertifikat auf dem YubiKey (nur Felix)

Für jeden der beiden YubiKeys (Haupt- und Reserveschlüssel), jeweils in einem eigenen Ordner:
Beide erzeugen Dateien mit denselben Namen.

1. **PIN, PUK und Management-Key ändern** (#200), bevor der Schlüssel entsteht. Ab Werk gelten
   öffentlich bekannte Werte (PIN `123456`, PUK `12345678`, Standard-Management-Key). Ohne diesen
   Schritt muss ein Finder des YubiKeys keine PIN erraten, und „PIN und Berührung bei jeder
   Signatur“ schützt nicht.

   ```powershell
   ykman piv access change-pin
   ykman piv access change-puk
   ykman piv access change-management-key --generate --protect
   ykman piv info
   ```

   - `--protect` legt den neuen Management-Key im YubiKey ab, geschützt durch die PIN. Es gibt
     also kein weiteres Geheimnis aufzubewahren; `ykman` fragt danach die PIN statt des
     Management-Keys.
   - `ykman piv info` darf danach keine Warnung „Using default …“ mehr zeigen.
   - Diese PIN (PIV, zum Signieren) ist eine andere als die PIN für die Anmeldung mit Passkey
     (FIDO2, Abschnitt 3).
   - PIN und PUK gehören in den Passwort-Manager, nie ins Repo.

2. **Schlüssel und Zertifikat erzeugen.** `ykman piv keys generate` ersetzt einen vorhandenen
   Schlüssel in Slot 9c: nur einmal je YubiKey ausführen.

   ```bash
   ykman piv keys generate --algorithm ECCP256 --pin-policy ALWAYS --touch-policy ALWAYS 9c pub.pem
   ykman piv certificates generate --subject "CN=<Name des Sachkundigen>" --valid-days 1825 9c pub.pem
   ykman piv certificates export 9c zertifikat.pem
   ykman piv keys attest 9c bescheinigung-9c.pem
   ykman piv certificates export f9 zwischenzertifikat-f9.pem
   ```

   Die drei `.pem`-Dateien enthalten nur Öffentliches. Den SHA-256-Fingerabdruck notieren:

   ```bash
   openssl x509 -in zertifikat.pem -noout -fingerprint -sha256
   ```

## 3. YubiKey zum Anmelden: Admin und PSA-Sachkundige (#95, #96)

Admin und PSA-Sachkundige melden sich **nur mit einem YubiKey** an; ein Passkey auf dem Handy
reicht nicht. Mit demselben YubiKey bestätigt der Admin jede Änderung in der Nutzerverwaltung.
Der YubiKey zählt erst, wenn beides stimmt:

- **bescheinigt:** Die Herstellerbescheinigung (FIDO-Attestation) stammt von Yubico. Das prüft
  der Server beim Einrichten.
- **freigegeben:** den ersten YubiKey eines Kontos auf dem Server, jeden weiteren mit einem schon
  freigegebenen. So kann niemand mit einer übernommenen Sitzung einen eigenen unterschieben.

Maßgeblich ist die Rolle, nicht die gültige Sachkunde. Alle anderen Rollen nutzen weiter jeden
Passkey oder ihr Passwort.

### 3.1 Wurzelzertifikate eintragen (einmalig)

Die Wurzeln der FIDO-Bescheinigung aus den in Abschnitt 1 geladenen und geprüften Dateien
zusammenstellen. Welche Wurzel ein YubiKey braucht, hängt von der Firmware ab. Laut Yubico
kann man alle eintragen. Dazu kommen die Zwischenzertifikate:

```bash
cd /tmp/yubico
cat yubico-fido-ca-1.pem yubico-fido-ca-2.pem yubico-ca-1.pem yubico-intermediate.pem \
    > yubico-fido-ca.pem
sudo install -m 644 yubico-fido-ca.pem /etc/psagent/certs/yubico-fido-ca.pem
```

Pfad in `PSAGENT_YUBICO_FIDO_CA_PATH` eintragen, danach die Container neu erstellen
(`server-einrichten.md`, Schritt 5.2). Fehlt die Einstellung, lässt sich für Admin und
PSA-Sachkundige kein YubiKey einrichten. Schon freigegebene YubiKeys melden weiter an.

### 3.2 Ersten YubiKey einrichten und freigeben

1. Einrichtungslink ausstellen: Nutzerverwaltung → Person → „Neuen Einrichtungslink ausstellen“,
   oder auf dem Server:

   ```bash
   sudo /opt/psagent/v2/deploy/manage.sh passkey_einrichtung <Benutzername>
   ```

2. Die Person öffnet den Link und richtet ihren YubiKey ein. Fragt der Browser, ob die Website
   Marke und Modell des Schlüssels sehen darf: zulassen. Kommt keine Bescheinigung an, lehnt der
   Server ab, und der Link bleibt gültig.
3. Auf dem Server freigeben. Vorher ist keine Anmeldung möglich:

   ```bash
   sudo /opt/psagent/v2/deploy/manage.sh yubikey_freigeben <Benutzername>   # zeigt die Kandidaten
   sudo /opt/psagent/v2/deploy/manage.sh yubikey_freigeben <Benutzername> --passkey <Nummer>
   ```

   Nur freigeben, was die Person eben selbst eingerichtet hat: Bezeichnung und Uhrzeit mit ihr
   abgleichen.

Nach einem **Rollenwechsel** zu Admin oder PSA-Sachkundig gilt dasselbe: Die Sitzungen der Person
enden, ihre bisherigen Passkeys zählen nicht mehr. War es derselbe YubiKey, richtet sie ihn über
den Link noch einmal ein. Der alte Eintrag lässt sich danach unter „Konto“ widerrufen.

### 3.3 Zweiten YubiKey als Reserve anmelden

Jedes dieser Konten braucht zwei YubiKeys. Mit dem ersten anmelden, dann „Konto“ → Bezeichnung
(z. B. „YubiKey 2, Reserve“) → „Passkey hinzufügen“. Der Browser fragt zuerst den schon
freigegebenen YubiKey, dann den neuen; der neue ist gleich freigegeben. Einmal mit der Reserve
anmelden und sie getrennt vom ersten aufbewahren.

Den letzten freigegebenen YubiKey kann man im eigenen Konto nicht widerrufen.

### 3.4 YubiKey verloren

- **Reserve vorhanden:** mit ihr anmelden, den verlorenen unter „Konto“ widerrufen, einen neuen
  als Reserve einrichten (3.3).
- **Keine Reserve, ein anderer Admin ist da:** Er widerruft den verlorenen YubiKey in der
  Nutzerverwaltung (bei anderen Personen geht das auch mit dem letzten), dann 3.2.
- **Keine Reserve, kein anderer Admin:** 3.2 mit den Befehlen auf dem Server, danach den
  verlorenen unter „Konto“ widerrufen. Nötig ist nur der Zugang zum Server per SSH.

Das Signaturzertifikat auf dem verlorenen YubiKey extra widerrufen (Abschnitt 5).

### 3.5 Vor dem Einspielen von #96 (einmalig)

Mit dem Einspielen enden die laufenden Sitzungen aller Admins und PSA-Sachkundigen. Danach zählt
nur noch ein freigegebener YubiKey. Vorher:

1. SSH-Zugang zum Server prüfen; er ist der Notweg, falls ein YubiKey fehlt.
2. 3.1 erledigen. Diese Ausgabe darf nicht leer sein und muss die Zertifikate zeigen:

   ```bash
   cd /opt/psagent/v2/deploy
   sudo docker compose --env-file /etc/psagent/image.env exec app \
       sh -c 'head -n 2 "$PSAGENT_YUBICO_FIDO_CA_PATH"'
   ```

3. Für jedes aktive Konto mit Rolle Admin oder PSA-Sachkundig: Steht in der Nutzerverwaltung bei
   einem Passkey „(YubiKey, bescheinigt)“? Wenn ja, `yubikey_freigeben <Benutzername>` aufrufen
   und noch nicht freigegebene freigeben. „Keine bescheinigten YubiKeys ohne Freigabe“ heißt
   dann: schon freigegeben.
4. Hat ein Konto keinen bescheinigten YubiKey, nach dem Einspielen 3.2 ausführen. Vorher geht es
   mit einem schon als Passkey eingetragenen YubiKey nicht: Die alte Version lässt denselben
   Schlüssel nicht ein zweites Mal zu.

Danach: anmelden und unter „Nutzer verwalten“ nachsehen, bei wem „kein freigegebener YubiKey“
steht. Die Version bringt keine Migration mit; zurück geht es wie in `server-einrichten.md`,
Abschnitt 8.

## 4. Aufnehmen (Admin)

Nutzerverwaltung → Person (Rolle PSA-Sachkundig oder Admin) → „Signaturzertifikate“ →
Bezeichnung (z. B. „YubiKey 1“), dann die drei Dateien hochladen und mit dem YubiKey bestätigen. Der Server zeigt den
Fingerabdruck; er muss mit dem notierten übereinstimmen. Den Fingerabdruck auf Papier dem
Vorstand geben; die Zeugen-Mail am nächsten Tag muss ihn ebenfalls nennen.

Ein Zertifikat gilt nur zusammen mit gültiger Sachkunde der Person (Abschnitt „Sachkunde“).

## 5. Widerrufen

YubiKey verloren oder Person scheidet aus: Nutzerverwaltung → Person → „Widerrufen“, mit
Begründung. „widerrufen ab“ darf zurückliegen (seit wann verloren), nicht in der Zukunft.
Signaturen davor bleiben gültig, Signaturen ab dann nicht. Danach die Seriennummer aus
`PSAGENT_YUBIKEY_SERIALS` streichen und die Container neu erstellen (`server-einrichten.md`,
Schritt 5.2); sonst gilt die Seriennummer in der laufenden App weiter.
Ein widerrufener Schlüssel lässt sich nicht wieder aufnehmen, auch nicht mit neuem Zertifikat.

## 6. Abgleichen

- Täglich: Die Zeugen-Mail nennt alle Fingerabdrücke. Der Vorstand vergleicht mit der
  Papierliste; ein unbekannter Fingerabdruck ist ein Sicherheitsvorfall (`vorfall-kette.md`).
- Jederzeit: `sudo /opt/psagent/v2/deploy/manage.sh kette_pruefen` meldet Zeilen der Liste, die
  an der App vorbei geändert, gelöscht oder eingefügt wurden. Mit `--fingerabdruecke <Datei>`
  vergleicht er die Liste in PSAgent mit der abgetippten Papierliste
  (`docs/runbooks/pruefwerkzeug.md`).
