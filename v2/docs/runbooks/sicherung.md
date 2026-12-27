# Runbook: Sicherung nach Unraid und Wiederherstellung

Gilt ab #23 und #25. **Einrichten und proben lokal mit Felix.** In der Cloud ist der ganze Ablauf
mit künstlichen Daten und Wegwerf-Schlüsseln geprüft: Der CI-Job „Sicherung und Wiederherstellung
(Probe)“ (`deploy/probe/sicherungsprobe.sh`) sichert über SFTP, löscht alles, stellt wieder her und
prüft Daten, Dateien und Hash-Kette.

## Überblick

| Was | Wann | Wie | Auf Unraid |
| --- | --- | --- | --- |
| Datenbank, laufend | jede Änderung, spätestens nach 60 Sekunden | WAL-G `wal-push`, verschlüsselt | `wal_005/` |
| Datenbank, voll | nachts 02:00 | WAL-G `backup-push`, verschlüsselt | `basebackups_005/` |
| Dateien (GAL, Fotos, Scans, Notfallmappen) | nachts 02:00 | ein tar-Archiv, verschlüsselt | `dateien/` |
| Kettenköpfe | nachts 02:00 | unverschlüsselt, nur Prüfsummen | `kettenkopf/` |

- In der Datenbank stecken alle Vorgänge, signierten Prüfprotokolle, Zeitstempel und Konten.
- **Verschlüsselt** wird mit dem öffentlichen PGP-Schlüssel. Den privaten hat der Server nicht; ein
  gehackter Server kann alte Sicherungen also nicht lesen. Lesbar liegen auf Unraid nur die
  Kettenköpfe und die Verwaltungsangaben von WAL-G (Zeitpunkte, Größen, Dateinamen der Datenbank,
  keine Inhalte).
- **Aufbewahrung:** Der Server behält die letzten 30 Vollsicherungen (etwa 30 Tage) samt WAL und die
  letzten 30 Datei-Archive und löscht ältere. Die Monatsstände (12 Monate) halten die
  Versionsstände auf Unraid (Abschnitt 2), die der Server nicht löschen kann.
- **Datenverlust im Ernstfall:** Datenbank höchstens die letzte Minute; Dateien, die seit der
  letzten Nacht hochgeladen wurden (GAL, Fotos, Scans), fehlen und müssen neu hochgeladen werden.
  Befund- und Schadensfotos lassen sich nicht neu hochladen (Abschnitt 5, „Befund- und
  Schadensfotos“).
- **Löschfristen (#63):** Was `loeschfristen` löscht, verschwindet mit dem Ende der Aufbewahrung
  auch aus den Sicherungen. Nach einer Wiederherstellung `loeschfristen` einmal von Hand laufen
  lassen (Abschnitt 5).
- Die tägliche Prüfung der Sicherung ohne Schlüssel kommt erst mit Stufe 2 (Konzept).

### Sicherheitshinweis: SFTP ohne Prüfung des Host-Schlüssels

WAL-G (v3.0.9) prüft beim SFTP-Zugang den Host-Schlüssel des Servers **nicht**
(`pkg/storages/sh/storage.go`: `ssh.InsecureIgnoreHostKey()`). Darum:

- Unraid **nur über seinen Tailscale-Namen** ansprechen (`WALG_SSH_PREFIX=ssh://<unraid>.<tailnet>.ts.net/…`).
  WireGuard stellt dann sicher, dass die Gegenstelle wirklich Unraid ist.
- In der Tailscale-Richtlinie erreicht Port 822 auf Unraid (`tag:unraid`) nur der Server
  (`tag:psagent`), für die Probe das Ersatzgerät (`tag:psagent-probe`);
  `server-einrichten.md`, Abschnitt 2.1.
- Der Server prüft den Fingerabdruck selbst (`deploy/sicherungsziel.sh`, #177): vor jeder
  Sicherung (ohne Treffer keine Sicherung) und stündlich im Zustand. Die WAL-Abschnitte gehen
  dazwischen ungeprüft raus; ein falsches Ziel fällt also spätestens nach einer Stunde auf.
- Mitlesen kann auch ein falscher Server nichts (PGP). Eine untergeschobene Sicherung fällt bei
  der Wiederherstellung auf: `kette_pruefen` mit dem Kettenkopf aus der Zeugen-Mail.

## 1. Schlüssel erzeugen (Felix, nicht Claude)

Auf einem vertrauenswürdigen Rechner, nicht auf dem Server:

```bash
gpg --quick-gen-key "PSAgent Sicherung <sicherung@verein.example>" default default never
gpg --armor --export sicherung@verein.example > public.asc
gpg --armor --export-secret-keys sicherung@verein.example > privat.asc
gpg --fingerprint sicherung@verein.example
```

- Passphrase: kennt der Admin; eine versiegelte Kopie liegt beim Vorstand (Konzept).
- `privat.asc` in zwei Kopien an getrennten Stellen im DAV: USB-Stick im Tresor und Ausdruck beim
  Vorstand. **Nie auf den Server.** Danach vom Rechner löschen.
- Fingerabdruck auf dem Ausdruck notieren.

## 2. Unraid vorbereiten (lokal)

Der Server darf in seiner Sicherung löschen, denn er räumt alte Stände selbst auf. Ein gehackter
Server könnte also alles löschen oder überschreiben. Dagegen legt Unraid selbst jeden Tag einen
**Versionsstand** an, den der Server nicht erreicht: `deploy/unraid/versionen.sh`. Aufbewahrt
werden 30 Tage täglich und 12 Monate monatlich (je Monat der erste Stand). Dateien, die seit dem
Vortag gleich sind, legt das Skript als Hardlink an; sie kosten keinen weiteren Platz. Das geht
auf XFS-Platten, Snapshots braucht es nicht.

Festlegung (Felix, 21.11.2026): Unraid hat nur XFS-Platten, darum Versionsstände statt
Snapshots. Mit einem ZFS- oder btrfs-Pool gingen statt dessen Snapshots mit derselben
Aufbewahrung, die der SFTP-Benutzer weder sehen noch löschen darf.

1. **Zwei Shares**, beide ohne SMB- und NFS-Freigabe (Export: No):
   - `psagent-sicherung`: Hier schreibt der Server.
   - `psagent-versionen`: die Versionsstände. Unter „Included disk(s)“ genau **eine** Platte
     wählen, z. B. `disk1`; Hardlinks gehen nur innerhalb einer Platte.
2. **SFTP-Ziel für den Server:** nur SFTP, nur mit dem Schlüssel des Servers, sichtbar nur der
   eigene Ordner, erreichbar nur über Tailscale. Unraids eigener sshd taugt dafür nicht: Er
   erlaubt nur root, lauscht nur im LAN, und `ForceCommand internal-sftp` allein sperrt den
   Benutzer nicht in seinen Ordner. Festlegung (Felix, 27.11.2026): ein eigener SFTP-Container,
   umgesetzt mit #177; einrichten nach „SFTP-Ziel einrichten“ unten, sobald es den Schlüssel des
   Servers gibt (Abschnitt 3).
3. **Skripte auf den USB-Stick von Unraid**, im selben Stand wie der Klon auf dem Server. Auf dem
   Server den Commit und die Prüfsummen anzeigen:

   ```bash
   sudo git -C /opt/psagent rev-parse HEAD
   cd /opt/psagent/v2/deploy/unraid && sha256sum versionen.sh sftp-einrichten.sh
   ```

   Auf Unraid (Terminal, als root), `<commit>` von oben:

   ```bash
   mkdir -p /boot/config/psagent && cd /boot/config/psagent
   for f in versionen.sh sftp-einrichten.sh; do
       curl -fsSL "https://raw.githubusercontent.com/VerFlix/PSAgent/<commit>/v2/deploy/unraid/$f" -o "$f"
   done
   sha256sum versionen.sh sftp-einrichten.sh
   ```

   Die Prüfsummen müssen auf beiden Seiten gleich sein.
4. **Täglich um 05:00 starten**, nach der Sicherung um 02:00: Plugin „User Scripts“ (aus den
   Apps), neues Skript `psagent-versionen`, Zeitplan „Custom“ mit `0 5 * * *`, Inhalt:

   ```bash
   #!/bin/bash
   export PSAGENT_VERSIONEN_PUSH=http://127.0.0.1:3001/api/push/<Schlüssel>
   bash /boot/config/psagent/versionen.sh /mnt/user/psagent-sicherung /mnt/disk1/psagent-versionen
   ```

   `disk1` durch die Platte aus Punkt 1 ersetzen. Das Ziel muss unter `/mnt/diskN/` stehen, nicht
   unter `/mnt/user/`; sonst bricht das Skript ab. Die Push-Adresse stammt vom Monitor
   „Versionsstände“ in Uptime Kuma (`monitoring.md`, Abschnitt 2), mit `127.0.0.1:3001` als
   Host, weil Uptime Kuma auf Unraid selbst läuft. Ohne die Zeile meldet das Skript nur an Unraid.
5. **Meldungen:** Scheitert das Skript, meldet es das in Unraid (Glocke oben rechts) und an
   Uptime Kuma. Per Mail kommt die Unraid-Meldung nur, wenn Unraid unter „Settings → Notification
   Settings“ Mails für Warnungen und Alarme schickt. Das Protokoll zeigt „User Scripts“ unter
   „Show Log“.
6. **Probelauf** nach der ersten Sicherung (`server-einrichten.md`, Schritt 6.3): in „User
   Scripts“ auf „Run Script“. Die Ausgabe endet mit „Behalten: 1 Stand. Belegt: …“. Danach
   `ls -l /mnt/disk1/psagent-versionen/` zeigt einen Ordner mit dem heutigen Datum, und
   `ls -ld` zeigt `drwx------ root root`. Der Monitor „Versionsstände“ steht auf grün.
7. Unraid im Tailnet mit `tag:unraid`; Richtlinie nach `server-einrichten.md`, Abschnitt 2.1.

Ein zweiter Lauf am selben Tag ändert nichts. Bricht ein Lauf ab, bleibt nur der Ordner
`.unfertig` liegen; der nächste Lauf ersetzt ihn.

### Prüfung vor dem Aufräumen

Bevor das Skript alte Stände löscht, prüft es den neuen. Es gibt zwei Arten von Befunden.

**Befunde am Inhalt.** Sie bleiben offen, bis jemand sie bestätigt. Auffällig ist ein Stand, wenn

- er leer ist,
- eine Datei, die es gestern schon gab, heute anders ist. Datei-Archive, Kettenköpfe und die
  Objekte von WAL-G schreibt der Server nur einmal. Einzige harmlose Ausnahme: Ein
  WAL-Abschnitt wurde wiederholt hochgeladen, weil die erste Bestätigung verloren ging.
- eine Kettenkopf-Datei von gestern fehlt (die löscht der Server nie),
- Zeitstempel in der Zukunft liegen oder
- er kleiner als die Hälfte des letzten unauffälligen Stands ist.

**Veraltet.** Die neueste Datei ist älter als 26 Stunden, die Sicherung um 02:00 kam also nicht
an. Das erledigt sich mit der nächsten Sicherung von selbst.

Bei einem Befund legt das Skript den Stand trotzdem an, **löscht aber nichts**, meldet „Sicherung
auf Unraid auffällig“ (Unraid und Uptime Kuma) und endet mit Fehler. Befunde am Inhalt merkt sich
`psagent-versionen/.befund`. Bis jemand sie bestätigt, meldet das Skript jeden Tag „Offener
Befund vom …“ und löscht weiter nichts.

Grund: Ein gehackter Server könnte seine Sicherung löschen oder ersetzen und dazu seine eigenen
Meldungen abschalten. Ohne diese Prüfung wären nach 30 Tagen auch die täglichen Stände von vor dem
Angriff weg. Was die Prüfung erkennt, braucht keinen Schlüssel: Größe und Zeitstempel kann der
Server fälschen, eine geänderte Datei von gestern oder einen fehlenden Kettenkopf nicht verbergen.

Grenzen: Wer das Verfahren kennt, kann es umgehen, etwa indem er nur neue Dateien in passender
Größe hinzufügt. Die Monatsstände bleiben dann trotzdem 12 Monate erhalten. Ob der Inhalt stimmt,
zeigt nur die Wiederherstellungsprobe (Abschnitt 5).

Bei einer Meldung:

1. Auf dem Server nachsehen, ob die Sicherung läuft: `journalctl -u psagent-sicherung -n 50`.
   Läuft der Server gar nicht (Urlaub, Ausfall), ist „veraltet“ erklärt. Die Meldung verschwindet
   mit der nächsten Sicherung.
2. Befund am Inhalt ohne Erklärung: als möglichen Angriff behandeln (`vorfall-kette.md`) und
   nichts auf Unraid löschen. Ein Vergleich hilft, z. B.
   `diff -rq /mnt/disk1/psagent-versionen/<gestern> /mnt/disk1/psagent-versionen/<heute>`.
3. Ist der Befund erklärt, ihn einmal von Hand bestätigen. Das nimmt den heutigen Stand an und
   gibt das Aufräumen wieder frei. Beispiele: ein wiederholter WAL-Upload oder eine neue
   Datenbank-Zeitlinie im Ernstfall.

   ```bash
   PSAGENT_VERSIONEN_STAND_ANNEHMEN=1 bash /boot/config/psagent/versionen.sh \
       /mnt/user/psagent-sicherung /mnt/disk1/psagent-versionen
   ```

Den letzten unauffälligen Stand merkt sich `psagent-versionen/.referenz` (Datum und Größe).

### SFTP-Ziel einrichten

Der Container `psagent-sftp` (Image `ghcr.io/verflix/psagent-sftp:stable`, gebaut und geprüft
von der CI) bietet nur SFTP für den Benutzer `psagent`, nur mit Schlüssel, nur im Ordner
`psagent` des Shares `psagent-sicherung`. Er lauscht nur auf `127.0.0.1:822`; ins Tailnet bringt
ihn `tailscale serve`. Einrichten, sobald es den Schlüssel des Servers gibt (Abschnitt 3); auf
Unraid im Terminal als root:

1. `sftp-einrichten.sh` liegt nach Punkt 3 oben auf dem Stick. Einrichten mit dem Inhalt von
   `/etc/psagent/sicherung/ssh_key.pub` des Servers:

   ```bash
   bash /boot/config/psagent/sftp-einrichten.sh einrichten 'ssh-ed25519 AAAA… psagent-sicherung'
   ```

   Legt den Ordner `psagent` an (uid 1004, gid 100, Modus 700), den Host-Schlüssel und
   `authorized_keys` unter `/boot/config/psagent/sftp`, die Unraid-Vorlage `psagent-sftp` und
   `tailscale serve` für Port 822. Wiederholbar; ändert nur, was fehlt oder falsch ist.
2. Docker → „Add Container“ → Template `psagent-sftp` → „Apply“; Autostart einschalten.
3. `bash /boot/config/psagent/sftp-einrichten.sh status` zeigt nur „ok“. Die Zeile
   `PSAGENT_SFTP_FINGERABDRUCK=SHA256:…` gehört in `psagent.env` auf dem Server (Abschnitt 3).

   **Wer auf Port 822 lauschen darf:** Docker auf `127.0.0.1` (der Container) und `tailscaled`
   auf den eigenen Tailscale-Adressen von Unraid (`tailscale ip`), IPv4 und IPv6. Das zweite ist
   `tailscale serve` selbst; es nimmt die Verbindungen aus dem Tailnet an und gibt sie an
   `127.0.0.1:822` weiter. `status` meldet jeden anderen Eintrag als FEHLER: einen anderen
   Prozess, Docker oder `tailscaled` auf `0.0.0.0`, `[::]` oder einer LAN-Adresse, oder
   fehlendes Docker auf `127.0.0.1`.
4. Vom Server aus abnehmen (Abschnitt 3, `sftp-abnahme.sh`).

Hinweise:

- **Nicht** „Tools → New Permissions“ auf den Share `psagent-sicherung` anwenden: Danach gehört
  der Ordner nicht mehr uid 1004 mit Modus 700, und der Container startet nicht. Dann
  `einrichten` noch einmal laufen lassen (ohne Schlüssel genügt), Container starten.
- Neue Images meldet die CI im Issue „SFTP-Image auf Unraid aktualisieren“, mit Vorgehen und Weg
  zurück. Nach jedem Update und jeder Änderung an Stick, Schlüssel oder Richtlinie:
  `sftp-abnahme.sh` (Abschnitt 3).
- Der Container liest `authorized_keys` nur beim Start. `einrichten` mit einem neuen Schlüssel und
  `probe`/`probe-ende` (Abschnitt 5) starten ihn deshalb selbst neu. Ein Neustart unterbricht
  laufende Übertragungen; PostgreSQL schickt WAL-Abschnitte danach erneut. Nicht um 02:00.

## 3. Server einrichten

Vor dem ersten Start der Datenbank (`server-einrichten.md`, Schritt 5), sonst meldet PostgreSQL bis
dahin fehlgeschlagene Archivierungen.

```bash
sudo install -d -m 755 /etc/psagent/sicherung
sudo install -m 644 public.asc /etc/psagent/sicherung/public.asc
sudo ssh-keygen -t ed25519 -N '' -C psagent-sicherung -f /etc/psagent/sicherung/ssh_key
# 999 ist der Benutzer postgres im DB-Container; nur er und root lesen den Schlüssel.
sudo chgrp 999 /etc/psagent/sicherung/ssh_key && sudo chmod 640 /etc/psagent/sicherung/ssh_key
cat /etc/psagent/sicherung/ssh_key.pub   # für Unraid: Abschnitt 2, „SFTP-Ziel einrichten“
```

In `/etc/psagent/psagent.env` (Vorlage `deploy/psagent.env.example`):

```
WALG_SSH_PREFIX=ssh://<unraid>.<tailnet>.ts.net/psagent
SSH_USERNAME=psagent
SSH_PORT=822
PSAGENT_SFTP_FINGERABDRUCK=SHA256:…
```

Der Pfad `/psagent` gilt im SFTP-Container auf Unraid, nicht auf Unraid selbst. Die Zeile mit dem
Fingerabdruck gibt `sftp-einrichten.sh einrichten` (oder `status`) auf Unraid fertig aus; sie am
Bildschirm von Unraid ablesen, nicht über das Netz übernehmen, das geprüft werden soll.

Prüfen und erste Sicherung, erst wenn PSAgent läuft (`server-einrichten.md`, Schritt 6.3):

```bash
cd /opt/psagent/v2/deploy
sudo ./sicherungsziel.sh   # „Host-Schlüssel passt“
sudo ./sftp-abnahme.sh     # endet mit „ABNAHME BESTANDEN“
sudo docker compose --env-file /etc/psagent/image.env exec -u postgres db wal-g st ls
sudo ./sicherung.sh
sudo docker compose --env-file /etc/psagent/image.env exec -u postgres db wal-g backup-list
sudo docker compose --env-file /etc/psagent/image.env exec -u postgres db \
    psql -Atc 'select archived_count, failed_count, last_failed_wal from pg_stat_archiver'
```

`sftp-abnahme.sh` prüft mit dem Schlüssel des Servers, was WAL-G braucht (Ordner anlegen,
hochladen, umbenennen, zurückholen, löschen), und was verboten sein muss: Befehle, Terminal,
Weiterleitung, Schreiben außerhalb des Ordners, Links, Passwort, fremder Schlüssel, root; dazu,
dass die Ports 22, 80, 443 und 445 auf Unraid vom Server aus zu sind (Tailscale-Richtlinie). Es
legt nur einen Ordner `abnahme-<Zeit>` an und löscht ihn wieder. Jede Zeile mit „FEHLER“ nennt,
was nicht stimmt; dann nicht sichern, sondern erst die Einrichtung auf Unraid prüfen.

`failed_count` darf danach nicht mehr steigen. Timer einschalten (`server-einrichten.md`, Schritt 7):

```bash
sudo cp /opt/psagent/v2/deploy/systemd/psagent-sicherung.* /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now psagent-sicherung.timer
```

## 4. Im Betrieb

- Fehler stehen im Journal: `journalctl -u psagent-sicherung`. Das Skript endet dann mit 1, und
  Uptime Kuma meldet es sofort (`monitoring.md`). Ist die Vollsicherung gescheitert, wird nichts
  gelöscht. Ein hängendes WAL-Archiv meldet der stündliche Zustand.
- Ist Unraid nicht erreichbar, bleiben die WAL-Abschnitte auf dem Server, und PostgreSQL versucht es
  weiter. Bei langem Ausfall wächst `/var/lib/psagent/postgres/pg_wal`; Speicherplatz im Blick
  behalten.
- Vor jedem Update: `sudo ./sicherung.sh` (`server-einrichten.md`, Abschnitt 8).
- **„SFTP-Ziel … falscher Host-Schlüssel“** (Journal oder Zustand): Die nächtliche Sicherung läuft nicht mehr.
  Nichts in `psagent.env` ändern, bevor die Ursache klar ist.
  1. Auf Unraid (über WireGuard, nicht über das Tailnet): `bash /boot/config/psagent/sftp-einrichten.sh status`.
     Läuft der Container? Lauschen auf Port 822 nur Docker auf `127.0.0.1` und `tailscaled` auf
     den Tailscale-Adressen (Abschnitt 2, „SFTP-Ziel einrichten“, Punkt 3)? Jeder andere
     Eintrag kann der Prozess sein, der sich als Ziel ausgibt.
  2. Zeigt `status` denselben Fingerabdruck wie die Meldung, und gibt es einen bekannten Grund
     (z. B. Stick neu eingerichtet, Schlüssel neu erzeugt), die neue Zeile in `psagent.env`
     eintragen und `sudo ./sicherungsziel.sh` und `sudo ./sftp-abnahme.sh` laufen lassen.
  3. Sonst Felix informieren und auf Unraid klären, wer auf Port 822 antwortet. Mitlesen kann ein
     falsches Ziel nichts (PGP), aber bis zur Klärung entstehen keine brauchbaren Sicherungen.

## 5. Wiederherstellung

`deploy/wiederherstellen.sh` überschreibt nichts: Es bricht ab, wenn `postgres/` oder `media/`
unter `/var/lib/psagent` nicht leer sind oder PSAgent läuft. Es prüft zuerst Schlüssel und
Passphrase, holt die neueste Vollsicherung, spielt das WAL bis zum letzten Stand nach, holt das
neueste Datei-Archiv, migriert, startet und prüft die Hash-Kette. Am Ende steht die Dauer.

| Rückgabewert | Bedeutung |
| --- | --- |
| 0 | Wiederhergestellt, Kette unverändert |
| 1 | Kette verändert (Sicherheitsvorfall, `pruefwerkzeug.md`) oder ein Schritt ist gescheitert |
| 2 | Wiederhergestellt, aber etwas war nicht prüfbar (z. B. Zertifikat fehlt) |

### Älteren Stand von Unraid zurückholen

Nötig, wenn die Sicherung im Share `psagent-sicherung` gelöscht oder beschädigt ist, oder wenn
ein Stand vor einem bestimmten Tag gebraucht wird (`vorfall-kette.md`). Auf Unraid als root,
`<Datum>` ist ein Ordner unter `psagent-versionen`:

```bash
ls /mnt/disk1/psagent-versionen/
mv /mnt/user/psagent-sicherung/psagent /mnt/user/psagent-sicherung/psagent.beiseite-$(date +%F)
rsync -rt /mnt/disk1/psagent-versionen/<Datum>/ /mnt/user/psagent-sicherung/
chown -R 1004:100 /mnt/user/psagent-sicherung/psagent    # Benutzer psagent im SFTP-Container
chmod 700 /mnt/user/psagent-sicherung/psagent
```

- **Kopieren, nie verlinken** (kein `cp -l`, kein `--link-dest`): Sonst könnte der Server über
  die Sicherung auch die Versionsstände ändern.
- `psagent.beiseite-…` erst löschen, wenn die Wiederherstellung geklappt hat. Nach einem Angriff
  ist es ein Beweisstück.
- Danach wiederherstellen wie unten. Der Stand enthält alles bis zum Lauf um 05:00 des Tages.

### Probe auf dem Ersatzgerät

Einmal vor der Inbetriebnahme, ab Stufe 2 viermal im Jahr.

1. Ersatzgerät (z. B. ein Raspberry Pi 5, `server-einrichten.md`, Anhang) nach
   `server-einrichten.md`, Schritte 1–5, mit einem **anderen** Tailscale-Namen und eigenem Tag
   (`psagent-probe`, `tag:psagent-probe`). `psagent.env`, `db.env` und `public.asc` wie auf dem
   Server. Das `POSTGRES_PASSWORD` in `db.env` muss gleich sein; es steckt in der gesicherten
   Datenbank. Das der App in `psagent.env` setzt `wiederherstellen.sh` selbst
   (`datenbankbenutzer.md`).
2. Eigenen SSH-Schlüssel für das Probegerät erzeugen (wie Abschnitt 3, auf dem Probegerät) und
   auf Unraid befristet eintragen, nicht um 02:00 (der Container startet dabei neu):

   ```bash
   bash /boot/config/psagent/sftp-einrichten.sh probe '<Inhalt von ssh_key.pub des Probegeräts>'
   ```

   Der Schlüssel gilt 7 Tage; eine Zahl dahinter ändert das (1 bis 30). Den Schlüssel des
   Servers nimmt das Skript nicht an. Auf dem Probegerät dann `sudo ./sicherungsziel.sh` in
   `/opt/psagent/v2/deploy`: „Host-Schlüssel passt“.
3. USB-Stick mit `privat.asc` einstecken; den letzten Kettenkopf aus der Zeugen-Mail notieren
   (`<Nummer>:<Hash>`).
4. Wiederherstellen:

   ```bash
   cd /opt/psagent/v2/deploy
   sudo ./wiederherstellen.sh --probe /media/usb/privat.asc --kopf <Nummer>:<Hash>
   ```

   `--probe` legt `/etc/psagent/sicherung/probe` an. Solange es die Marke gibt, verwirft die
   Datenbank ihre WAL-Abschnitte, und `sicherung.sh` tut nichts; die Probe schreibt also nie in
   die echte Sicherung. Keine Timer einschalten.
5. Ergebnis und Dauer unten eintragen.
6. Aufräumen: `sudo docker compose --env-file /etc/psagent/image.env down`, dann
   `sudo find /var/lib/psagent/postgres /var/lib/psagent/media /var/lib/psagent/kettenkopf -mindepth 1 -delete`,
   den Probeschlüssel auf Unraid austragen
   (`bash /boot/config/psagent/sftp-einrichten.sh probe-ende`; sonst verfällt er nach der Frist),
   USB-Stick zurück in den Tresor. Das Probegerät in der Tailscale-Verwaltung entfernen oder
   ausschalten.

### Ernstfall

1. Alten Server ausschalten und in der Tailscale-Verwaltung **entfernen**. Sonst schreiben zwei
   Server in dieselbe Sicherung.
2. Neues Gerät nach `server-einrichten.md`, Schritte 1–5, mit dem Namen **`psagent`** und
   `tag:psagent` (Passkeys, QR-Etiketten und Links hängen am Namen; „Expiry disabled“ prüfen).
   `psagent.env` und `db.env` aus dem Tresor bzw. vom alten Server.
3. Neuer SSH-Schlüssel nach Abschnitt 3. Auf Unraid ersetzt er den alten, auch einen
   Probeschlüssel, und der Container startet neu:

   ```bash
   bash /boot/config/psagent/sftp-einrichten.sh einrichten 'ssh-ed25519 AAAA… psagent-sicherung'
   ```

   Den Fingerabdruck aus der Ausgabe mit `PSAGENT_SFTP_FINGERABDRUCK` in `psagent.env`
   vergleichen, dann auf dem neuen Gerät `sudo ./sicherungsziel.sh`: „Host-Schlüssel passt“.
4. Wiederherstellen:

   ```bash
   cd /opt/psagent/v2/deploy
   sudo ./wiederherstellen.sh --ernstfall /media/usb/privat.asc --kopf <Nummer>:<Hash>
   ```

   Danach sichert das Gerät die neue Zeitlinie der Datenbank und zieht sofort eine frische
   Vollsicherung.
5. `tailscale serve` und Timer einschalten (`server-einrichten.md`, Schritte 6.4 und 7), dann
   `sudo ./manage.sh loeschfristen --probelauf` und ohne `--probelauf`, falls es etwas löschen
   will.
6. Dateien, die am Tag des Ausfalls hochgeladen wurden, neu hochladen; fehlende Befund-
   und Schadensfotos wie unten beschrieben. USB-Stick zurück in den Tresor.

### Nach der Wiederherstellung: Befund- und Schadensfotos

Befundfotos (#219) und Schadensfotos (#220), die nach der letzten nächtlichen Sicherung dazukamen,
fehlen danach, ihre Prüfsummen stehen aber in der Datenbank. `kette_pruefen` meldet sie deshalb als
Befund „Befundfoto #…: Bilddatei fehlt“ bzw. „Schadensfoto #…: Bilddatei fehlt“ (Rückgabewert 1),
auch am Ende von `wiederherstellen.sh`.

1. Prüfen, ob das die einzigen Befunde sind und die Fotos wirklich aus der Zeit nach der letzten
   Sicherung stammen („Foto vom …“ auf der Seite des Fotos). Sonst gilt `vorfall-kette.md`.
2. Bei jedem fehlenden Foto auf „Bilddatei löschen“ gehen, Grund z. B. „Bei der Wiederherstellung
   am … verloren“. Danach ist es nur noch ein Hinweis. Neu hochladen geht nicht; braucht es das
   Bild als Nachweis, das Teil neu prüfen.
3. Eine abgeschlossene, noch nicht signierte Runde mit fehlendem Foto abbrechen und neu erfassen,
   oder das Foto wie in Schritt 2 behandeln und dann signieren.

## Ergebnisse der Proben

| Datum | Gerät | Dauer | Ergebnis | Bemerkung |
| --- | --- | --- | --- | --- |
| | | | | |
