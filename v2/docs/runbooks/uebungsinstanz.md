# Runbook: Übungsinstanz einrichten und zurücksetzen

Gilt ab #226. Eine zweite, eigene PSAgent-Instanz mit erfundenen Daten: für die Schulung der
Verleiher und Sachkundigen und als Generalprobe für den Import (#29). **Einrichten lokal mit
Felix**; was hier steht, ist noch nicht auf dem Gerät erprobt.

## Überblick

- **Gerät:** das Ersatzgerät (Raspberry Pi 5), nicht der echte Server. Die Übung bekommt eine eigene
  Datenbank, einen eigenen Medienordner und eine eigene Adresse:
  `https://psagent-uebung.<tailnet>.ts.net`.
- **Erkennbar:** Oben auf jeder Seite, auf der Notfallmappe, auf Etiketten und Protokollen steht „Übung, alle
  Personen und Teile sind erfunden“, dazu andere Farben. Alle EIs beginnen mit `UEB-` oder `TST`.
- **Nichts geht nach außen:** Mails landen nur unter „Übungsmails“. Sicherung, Meldungen an
  Uptime Kuma und der Kettenkopf an den Vorstand sind aus, auch wenn jemand den Befehl von Hand
  aufruft. Ausnahme: Beim Signieren geht wie im Betrieb eine Prüfsumme an den Zeitstempeldienst,
  ohne Inhalte.
- **Anmeldung:** Trainer, Verleiher und Viewer bekommen zufällige Passwörter. Admin und
  PSA-Sachkundig brauchen auch hier einen YubiKey; eine Ausnahme gibt es im Programm nicht.

### Zwei Merkmale, beide nötig

| Merkmal | Wo | Wer setzt es |
| --- | --- | --- |
| Einstellung `PSAGENT_TRAINING=1` | `/etc/psagent/psagent.env` | Felix beim Einrichten |
| Marke an der Datenbank | Kommentar der Datenbank, nicht in einer Tabelle | `uebung-zuruecksetzen.sh --einrichten`, nur solange die Datenbank leer ist |

Fehlt eines, bricht das Zurücksetzen ab, bevor es etwas ändert. Passen beide nicht zusammen,
antwortet `/healthz` mit Fehler 503, und `update.sh` meldet die Version als nicht gesund.

**Auf dem echten Server bleibt `PSAGENT_TRAINING` leer.**

## 1. Gerät vorbereiten

War das Gerät vorher für eine Wiederherstellungsprobe in Gebrauch, liegen dort **echte Daten**. Dann
das Betriebssystem neu aufspielen, bevor es zur Übung wird.

Dann wie in `server-einrichten.md` (Anhang „Raspberry Pi 5“, Schritte 1 bis 5.1), mit diesen
Abweichungen:

1. Hostname `psagent-uebung`.
2. Tailscale mit eigenem Tag:

   ```bash
   sudo tailscale up --hostname=psagent-uebung --advertise-tags=tag:psagent-uebung
   ```

   Vorher in der Tailscale-Richtlinie (`server-einrichten.md`, Abschnitt 2.1) ergänzen. Das Gerät
   selbst darf nirgendwohin, auch nicht nach Unraid:

   ```jsonc
   // tagOwners
   "tag:psagent-uebung": ["group:admins"],
   // grants
   {"src": ["tag:theke", "autogroup:shared"], "dst": ["tag:psagent-uebung"], "ip": ["tcp:443"]},
   // tests
   {"src": "tag:psagent-uebung",
    "deny": ["tag:unraid:822", "tag:unraid:3001", "tag:psagent:443"]},
   ```

3. Keinen Sicherungsschlüssel und keinen SSH-Schlüssel für Unraid anlegen (Schritt 5.4 entfällt).

## 2. Einstellungen

Dateien aus den Vorlagen anlegen (`server-einrichten.md`, Schritt 5.2) und **nichts vom echten
Server kopieren**. Passwörter und `DJANGO_SECRET_KEY` neu erzeugen (Felix, nicht Claude).

| Einstellung in `psagent.env` | Wert auf der Übungsinstanz |
| --- | --- |
| `PSAGENT_TRAINING` | `1` |
| `DJANGO_ALLOWED_HOSTS`, `PSAGENT_WEBAUTHN_RP_ID` | `psagent-uebung.<tailnet>.ts.net` |
| `DJANGO_CSRF_TRUSTED_ORIGINS`, `PSAGENT_WEBAUTHN_ORIGINS`, `PSAGENT_BASE_URL` | `https://psagent-uebung.<tailnet>.ts.net` |
| `PSAGENT_EI_PREFIX` | `UEB-` |
| `PSAGENT_MAIL_FROM`, `PSAGENT_MAIL_REPLY_TO` | `psagent@example.org` |
| `PSAGENT_GRAPH_…`, `PSAGENT_WITNESS_TO` | leer |
| `WALG_SSH_PREFIX`, `SSH_USERNAME`, `SSH_PORT`, `PSAGENT_SFTP_FINGERABDRUCK` | leer |
| `PSAGENT_TSA_…`, `PSAGENT_YUBICO_…` | wie auf dem echten Server; die Zertifikate dazu sind öffentlich |

`/etc/psagent/monitoring.env` nicht anlegen.

## 3. Starten und füllen

```bash
cd /opt/psagent
sudo git fetch origin && sudo git checkout <commit>
sudo v2/deploy/update.sh sha-<commit>
sudo tailscale serve --bg --https=443 http://127.0.0.1:8000
sudo v2/deploy/uebung-zuruecksetzen.sh --einrichten
```

`--einrichten` markiert die leere Datenbank und füllt sie. Dabei laufen Probelauf und Import mit
demselben Skript wie später bei den echten Altdaten (`altdaten-import.sh`), nur mit künstlichen. Die
Berichte liegen danach in `/var/lib/psagent/uebung/`.

**Die Zugänge stehen nur in der Ausgabe.** Passwörter notieren; sie gelten bis zum nächsten
Zurücksetzen. Für Admin und PSA-Sachkundig steht dort je ein Link, der einmal und befristet gilt.

Erst danach die beiden Timer einschalten, die in der Übung gebraucht werden:

```bash
sudo cp /opt/psagent/v2/deploy/systemd/psagent-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now psagent-notfallmappe.timer psagent-erinnerungen.timer
```

Die übrigen Timer bleiben aus.

## 4. YubiKeys für Admin und PSA-Sachkundig

Nach **jedem** Zurücksetzen neu, denn es löscht auch die Passkeys:

1. Einrichtungslink aus der Ausgabe öffnen und den YubiKey einrichten.
2. Freigeben (`zertifikate.md`, Abschnitt 3.2):

   ```bash
   sudo /opt/psagent/v2/deploy/manage.sh yubikey_freigeben uebung-admin
   sudo /opt/psagent/v2/deploy/manage.sh yubikey_freigeben uebung-admin --passkey <Nummer>
   ```

   Ebenso für `uebung-psa`.
3. Soll auch signiert werden: als `uebung-admin` das Signaturzertifikat für `uebung-psa` aufnehmen
   (`zertifikate.md`, Abschnitt 4). Steht im Zertifikat ein echter Name, steht er auch in den
   signierten Übungsprotokollen; das muss die Person vorher wissen.

Der Passkey der Übung gehört zu einer anderen Adresse und berührt den des echten Servers nicht. Auf
dem YubiKey belegt jedes Einrichten einen Speicherplatz; alte Einträge von `psagent-uebung` mit dem
Yubico Authenticator entfernen.

## 5. Zurücksetzen

Am Tag der Schulung, kurz vorher: Die Übungsdaten beziehen sich auf „heute“ (überfällig, heute
zurück, heute abzuholen).

```bash
sudo /opt/psagent/v2/deploy/uebung-zuruecksetzen.sh
```

Das löscht **alle** Übungsdaten samt Konten, Fotos und Mails und füllt neu. Danach Abschnitt 4.

| Meldung | Bedeutung |
| --- | --- |
| „PSAGENT_TRAINING=1 fehlt“ | Das ist nicht die Übungsinstanz, oder die Einstellung fehlt. Nichts geändert. |
| „nicht als Übung markiert“ | Neue Datenbank: einmal mit `--einrichten`. Auf dem echten Server: **aufhören**. |
| „enthält schon Daten“ | Die Marke gibt es nur für eine leere Datenbank. Ist das sicher das Übungsgerät, den Ordner `/var/lib/psagent/postgres` bei gestoppter Datenbank leeren und ab Abschnitt 3 neu beginnen. |
| „Nicht fertig; die App steht“ | Ursache beheben und denselben Aufruf wiederholen. |

## 6. Schulung

- Nach der Anmeldung führt „Aufgaben“ im Band zu den Übungsaufgaben der eigenen Rolle und der Rollen
  darunter.
  Prüfaufgaben sieht nur, wer gültige Sachkunde hat: `uebung-psa`, nicht `uebung-admin`.
- Reihenfolge: Erst antwortet jemand als Verleiher bei einer Rückgabe „Unsicher“, dann gibt es für
  `uebung-psa` unter „Zu entscheiden“ etwas zu tun.
- **Inventur nur der Seile.** Wird der ganze Bestand gewählt und abgeschlossen, sind alle nicht
  gescannten Teile gesperrt und fehlen für die übrigen Aufgaben; dann zurücksetzen.
- Theke üben: Ein Tablet an der Übungsadresse als Theke-Gerät festlegen (`../theke.md`). Auch das gilt
  nur bis zum nächsten Zurücksetzen. Das Tablet im DAV danach wieder auf die echte Adresse stellen.
- Keine echten Namen, Adressen, Ausweise oder Fotos eintragen.
- Ausgedruckte Übungsetiketten, Karten und Notfallmappen nach der Schulung wegwerfen, Etiketten nie auf echtes
  Material kleben.

## 7. Abbauen

Wird das Gerät als Ersatz gebraucht (Probe oder Ernstfall, `sicherung.md`, Abschnitt 5), geht das
nicht neben der Übung: `wiederherstellen.sh` bricht ab, solange `PSAGENT_TRAINING=1` gesetzt ist.
Betriebssystem neu aufspielen oder Container stoppen, `/var/lib/psagent` und `/etc/psagent` leeren und
nach `server-einrichten.md` neu beginnen, mit dem dort genannten Namen und Tag.

Auf dem **Futro**, dem echten Server, gilt diese Anleitung nie.

## Prüfliste `[Lokal]`

Von Felix am Gerät durchzuspielen; aus der Cloud nicht möglich.

- [ ] Eingerichtet nach Abschnitt 1 bis 3, `/healthz` zeigt `ok`
- [ ] Band auf Anmeldung, Startseite, Theke-Tablet, Notfallmappe und Etikett zu sehen
- [ ] Quittung gesendet: erscheint unter „Übungsmails“, in „Gesendete Elemente“ bei Microsoft 365
      nichts
- [ ] `sudo /opt/psagent/v2/deploy/sicherung.sh` meldet „Übungsinstanz (#226): keine Sicherung.“
- [ ] `uebung-admin` und `uebung-psa` mit YubiKey angemeldet, eine Runde signiert
- [ ] Zurückgesetzt: Die eigenen Eingaben sind weg, die Aufgaben passen wieder
- [ ] Auf dem **echten** Server steht `PSAGENT_TRAINING=` leer in `psagent.env`
