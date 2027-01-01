# Runbook: E-Mail über Microsoft 365 einrichten (#72)

**Lokal mit Felix.** Schlüssel erzeugt nur Felix; die Schlüsseldatei kommt nie ins Repo und nie
in eine Cloud-Sitzung. Im Text steht `<domain>` für die eigene Domain des Vereins.

## Warum Graph statt SMTP

Microsoft schaltet die Anmeldung mit Benutzername und Passwort für SMTP AUTH in Exchange Online
**Ende Dezember 2026** standardmäßig ab; das endgültige Aus folgt 2027. Ein SMTP-Relay über
einen Connector bräuchte eine feste IP-Adresse. PSAgent sendet deshalb über Microsoft Graph
(`sendMail`) mit einer App-Registrierung und einem Zertifikat. Das reicht mit der kostenlosen
Lizenz Business Basic für gemeinnützige Organisationen.

## 1. Freigegebenes Postfach

Im Exchange Admin Center unter Empfänger, Postfächer, ein freigegebenes Postfach hinzufügen.
Alternativ in Exchange Online PowerShell (`Connect-ExchangeOnline`):

```powershell
New-Mailbox -Shared -Name "PSAgent" -DisplayName "PSAgent" -PrimarySmtpAddress psagent@<domain>
```

Ein freigegebenes Postfach braucht keine Lizenz. Antworten der Entleiher gehen per Reply-To an
ein Funktionspostfach, z. B. `material@<domain>` (`PSAGENT_MAIL_REPLY_TO`).

## 2. Zertifikat erzeugen (nur Felix)

Auf dem eigenen Rechner oder direkt auf dem Server:

```bash
openssl req -x509 -newkey rsa:3072 -nodes -days 730 \
  -subj "/CN=PSAgent Mailversand" -keyout graph.pem -out graph.crt
openssl x509 -in graph.crt -noout -fingerprint -sha1 | cut -d= -f2 | tr -d :
```

Die zweite Zeile gibt den Fingerabdruck aus (`PSAGENT_GRAPH_CERT_THUMBPRINT`).

- `graph.pem` (privater Schlüssel) auf den Server nach `/etc/psagent/certs/graph.pem`, lesbar
  nur für root und die App im Container (Benutzer 10001), wie in `server-einrichten.md`,
  Schritt 5:
  `sudo chown root:10001 /etc/psagent/certs/graph.pem && sudo chmod 640 /etc/psagent/certs/graph.pem`.
- Nur `graph.crt` geht zu Microsoft.
- Ablauf nach 2 Jahren im Kalender eintragen; vorher ein neues Zertifikat hochladen.

## 3. App-Registrierung in Entra

1. Entra Admin Center, App-Registrierungen, „Neue Registrierung“: Name „PSAgent Mailversand“,
   nur dieses Verzeichnis, keine Umleitungs-URI.
2. Unter „Zertifikate & Geheimnisse“ `graph.crt` hochladen. Keinen geheimen Clientschlüssel
   anlegen.
3. Notieren: Anwendungs-ID (Client) und Verzeichnis-ID (Mandant).
4. **Keine** API-Berechtigung `Mail.Send` hinzufügen. In Entra gälte sie für alle Postfächer des
   Vereins.
5. Unter Unternehmensanwendungen, „PSAgent Mailversand“, die **Objekt-ID** notieren. Sie
   unterscheidet sich von der Objekt-ID auf der Seite der App-Registrierung.

## 4. Recht nur für das eine Postfach (RBAC for Applications)

In Exchange Online PowerShell:

```powershell
New-ServicePrincipal -AppId <Anwendungs-ID> -ObjectId <Objekt-ID der Unternehmensanwendung> `
  -DisplayName "PSAgent Mailversand"
New-ManagementScope -Name "PSAgent Postfach" `
  -RecipientRestrictionFilter "PrimarySmtpAddress -eq 'psagent@<domain>'"
New-ManagementRoleAssignment -App <Anwendungs-ID> -Role "Application Mail.Send" `
  -CustomResourceScope "PSAgent Postfach"
```

Prüfen; der Test umgeht den Zwischenspeicher, im Betrieb kann eine Änderung 30 Minuten bis 2
Stunden dauern:

```powershell
Test-ServicePrincipalAuthorization -Identity <Anwendungs-ID> -Resource psagent@<domain>
Test-ServicePrincipalAuthorization -Identity <Anwendungs-ID> -Resource <anderes Postfach>
```

Beim ersten Postfach muss `Application Mail.Send` mit `InScope` = `True` erscheinen, beim
zweiten `False`.

## 5. DNS

- **SPF:** `v=spf1 include:spf.protection.outlook.com -all`; vorhandene Einträge ergänzen,
  nicht doppeln.
- **DKIM:** im Microsoft Defender Portal (E-Mail-Authentifizierung) für `<domain>` einschalten;
  die beiden CNAME-Einträge beim DNS-Anbieter anlegen.
- **DMARC:** zuerst `v=DMARC1; p=none; rua=mailto:dmarc@<domain>`, nach einigen Wochen ohne
  Fehler auf `p=quarantine`.

## 6. PSAgent konfigurieren

In `/etc/psagent/psagent.env` (Vorlage `deploy/psagent.env.example`):

```
PSAGENT_MAIL_BACKEND=mailer.graph.GraphEmailBackend
PSAGENT_MAIL_FROM=psagent@<domain>
PSAGENT_MAIL_REPLY_TO=material@<domain>
PSAGENT_GRAPH_TENANT_ID=<Verzeichnis-ID>
PSAGENT_GRAPH_CLIENT_ID=<Anwendungs-ID>
PSAGENT_GRAPH_CERT_PATH=/etc/psagent/certs/graph.pem
PSAGENT_GRAPH_CERT_THUMBPRINT=<Fingerabdruck>
```

Läuft die App schon, danach die Container neu erstellen (`server-einrichten.md`, Schritt 5.2).

Ausgehend braucht der Server nur HTTPS zu `login.microsoftonline.com` und `graph.microsoft.com`.

## 7. Testversand

```bash
sudo /opt/psagent/v2/deploy/manage.sh sendtestemail <eigene Adresse>
```

Danach prüfen:

- Die Mail ist angekommen, Absender `psagent@<domain>`, Antworten gehen an das Funktionspostfach.
- Im Kopf der Mail stehen `spf=pass`, `dkim=pass` und `dmarc=pass`.
- Unter „Gesendete Elemente“ von `psagent@<domain>` liegt **keine** Kopie; PSAgent sendet mit
  `saveToSentItems = false`.

## 8. Erinnerungen bei Überfälligkeit

Täglich um 9 Uhr startet der Timer `psagent-erinnerungen.timer` den Befehl `erinnerungen`
(`server-einrichten.md`, Schritt 7). Zuerst von Hand prüfen:
`sudo /opt/psagent/v2/deploy/manage.sh erinnerungen --probelauf`. Die Ausgabe nennt nur
Vorgangsnummern. Schlägt ein Versand fehl, versucht es der nächste Lauf erneut. Ausschalten für
alle: Admin auf der Seite „Verwaltung“.

**Sammelmail an Vereinsadressen (#128):** Derselbe Lauf schickt, wenn eingeschaltet, eine Liste
aller überfälligen Vorgänge an die eingetragenen Adressen (je Adresse eine eigene Mail).
Einrichten als Admin unter „Verwaltung“ → „Sammelmail zu überfälligen Ausleihen“:
Adressen eintragen, „Sammelmail senden“ anhaken, mit YubiKey speichern, dann „Testmail senden“.
Nur Postfächer des Vereins eintragen: Die Mail enthält Namen von Entleihern. Scheitert der
Versand, endet `erinnerungen` mit Fehler, und Uptime Kuma meldet das.

**Sammelmail zu neuen Sperren (#141):** Derselbe Lauf schickt, wenn eingeschaltet, alle Sperren
seit der letzten Mail an eine eigene Empfängerliste, z. B. das Postfach der PSA-Sachkundigen.
Einrichten als Admin unter „Verwaltung“ → „Sammelmail zu neuen Sperren“, wie oben. Die
Mail nennt keine Entleiher.

**Sofort-Mail bei „Unsicher“ (#234):** Auf derselben Seite, eigener Schalter, anfangs aus. Sie geht
im Moment der Antwort an der Theke an die Empfänger der Sammelmail zu neuen Sperren, nicht über
`erinnerungen`. Scheitert sie, erscheint an der Theke ein Hinweis und im Protokoll der App
„Sofort-Mail nicht gesendet“; das Teil ist gesperrt und steht unter „Zu entscheiden“. Ein neuer
Versuch folgt nicht, die nächste Sammelmail nennt die Sperre aber ohnehin, wenn sie an ist.

**Sammelmail zu fälligen Prüfungen (#244):** Derselbe Lauf schickt montags, wenn eingeschaltet,
die anstehenden PSA-Prüfungen an eine eigene Empfängerliste: überfällige, im Vorlauf fällige und
nie geprüfte Teile, höchstens 50 Zeilen, dazu die Gesamtzahl und ein Link zur Liste. Einrichten
als Admin unter „Verwaltung“ → „Sammelmail zu fälligen Prüfungen“, wie oben; dort steht auch der
Vorlauf (ohne Änderung 30 Tage). Nach dem Import kann die erste Mail viele Teile nennen, deshalb
zuerst die Anzahl für den nächsten Montag ansehen, hier für den 04.01.2027:

```bash
sudo /opt/psagent/v2/deploy/manage.sh erinnerungen --probelauf --stichtag=2027-01-04
```

Fällt der Lauf am Montag aus oder scheitert er, holt ihn der nächste Tag nach. Wer die Mail unter
der Woche einschaltet, bekommt sie ab dem nächsten Montag.

Scheitert eine der Sammelmails, laufen die anderen trotzdem; `erinnerungen` endet dann mit Fehler.

**Stand auf der Startseite (#237):** Admins sehen dort immer, ob Erinnerungen und Sammelmails an
sind und wann zuletzt eine Mail rausging. „hängt“ heißt: Der Lauf von gestern hätte etwas senden
müssen, es ging aber nichts raus. Bei der Sammelmail zu Prüfungen zählt die Woche: „hängt“
erscheint ab Dienstag, wenn die Mail vom Montag fehlt. Dann

1. den letzten Lauf ansehen: `systemctl status psagent-erinnerungen.timer` und
   `journalctl -u psagent-befehl@erinnerungen --since "2 days ago"`,
2. die Meldung unten nachschlagen,
3. steht dort kein Fehler beim Versand, die E-Mail-Adresse am genannten Vorgang prüfen.

Der Hinweis verschwindet, sobald die Mail rausgegangen ist.

## Fehlerbilder

| Meldung | Ursache |
| --- | --- |
| `Anmeldung bei Microsoft 365 fehlgeschlagen (invalid_client)` | Fingerabdruck oder Zertifikat passt nicht, oder es ist abgelaufen |
| `HTTP 403` | RBAC-Zuweisung fehlt, gilt noch nicht (Zwischenspeicher) oder der Absender ist ein anderes Postfach |
| `HTTP 404` | `PSAGENT_MAIL_FROM` gibt es nicht als Postfach |
| `… fehlt für den Versand über Microsoft 365` | Umgebungsvariable nicht gesetzt |
| `Microsoft 365 ist nicht erreichbar.` | Netz oder DNS auf dem Server |
