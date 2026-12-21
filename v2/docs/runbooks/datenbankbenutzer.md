# Runbook: Datenbankbenutzer der App

Gilt ab #169. **Umstieg und Prüfung auf dem Server lokal mit Felix.** In der Cloud geprüft: die
Rechte gegen PostgreSQL 17 (`tests/core/test_datenbankrechte.py`, dort auch alle Befehle von
`manage.sh` als App-Benutzer), die Skripte mit falschem `docker` (`tests/test_datenbankbenutzer.py`,
`tests/test_deploy.py`, `tests/test_wiederherstellen.py`) und alles zusammen im CI-Job
„Sicherung und Wiederherstellung (Probe)“ (`deploy/probe/sicherungsprobe.sh`).

## Überblick

Die App verbindet sich nicht als Besitzer der Tabellen. Übernimmt jemand die App, kann er die
Hash-Kette nicht leeren und die Trigger nicht abschalten, die Einträge vor Änderungen schützen.

| Benutzer | Passwort in | Darf |
| --- | --- | --- |
| `psagent` (Besitzer, Superuser) | `/etc/psagent/db.env`, nur root; lesen nur die Dienste `db` und `migrate` | alles |
| `psagent_app` (App) | `/etc/psagent/psagent.env` | lesen und schreiben; kein TRUNCATE, keine Trigger, auf Tabellen, die nur angehängt werden, kein UPDATE und DELETE |

Ausnahme: Auf Tabellen, die nur angehängt werden, darf `psagent_app` die Spalte `id` ändern.
`SELECT … FOR UPDATE` braucht dieses Recht; so sperrt die App Prüfungsrunden, Sachkunden und
Signaturzertifikate. Ein echtes UPDATE hält der Trigger auf, und den kann `psagent_app` weder
abschalten noch löschen.

Wer die Datenbank mit welchem Benutzer fragt:

| Dienst | Abfragen | Benutzer |
| --- | --- | --- |
| App (Gunicorn), Healthcheck `/healthz` | alles in der App, `SELECT 1` | `psagent_app` |
| `psagent-befehl@…` (`manage.sh`): `kettenkopf`, `kette_pruefen`, `loeschfristen`, `erinnerungen`, `notfallmappe`; von Hand `createsuperuser`, `passkey_einrichtung`, `yubikey_freigeben`, `axes_reset` | über Django | `psagent_app` |
| `update.sh`, `wiederherstellen.sh`: Migrationen | `docker compose run --rm migrate` | `psagent` |
| `psagent-sicherung` (`sicherung.sh`) | WAL-G `backup-push` im Container `db`, über den Socket | `psagent` |
| `psagent-zustand` (`zustand.sh`) | `pg_stat_archiver` im Container `db`, über den Socket | `psagent` |
| Healthcheck `db`, `warten.sh`, `melden.sh`, `sicherungsziel.sh` | keine Abfrage | – |

Die Skripte auf dem Server lesen aus `psagent.env` nur die Werte für Unraid
(`WALG_SSH_PREFIX`, `SSH_PORT`, `PSAGENT_SFTP_FINGERABDRUCK`); die bleiben dort.

- `deploy/datenbankbenutzer.sh` legt `psagent_app` an, setzt das Passwort aus `psagent.env` und
  vergibt die Rechte (`deploy/datenbankbenutzer.sql`). `update.sh` und `wiederherstellen.sh`
  rufen es nach jeder Migration auf, so bekommen neue Tabellen ihre Rechte. Das Passwort
  verschlüsselt psql vor dem Senden (`\password`); es steht nie auf einer Befehlszeile und nie
  im Protokoll der Datenbank.
- `datenbankbenutzer.sh --pruefen` ändert nichts. Es prüft, dass die App sich als `psagent_app`
  mit dem Passwort aus `psagent.env` verbindet und das des Besitzers nicht sieht. Dazu läuft
  `manage.py datenbankrechte_pruefen` in der App: kein Superuser, TRUNCATE und Trigger
  verweigert, alle Tabellen lesbar und beschreibbar. `update.sh` prüft das am Ende jedes Updates.

## Einmaliger Umstieg auf einem bestehenden Server

Für einen Server, der noch mit dem bisherigen Aufbau läuft: ein Datenbankbenutzer, das Passwort
in `psagent.env`. Neue Server richtet `server-einrichten.md` gleich richtig ein. Die App ist
dabei so kurz weg wie bei jedem Update.

**Reihenfolge einhalten:** `db.env` muss es geben, bevor der Klon auf den neuen Stand geht. Sonst
findet `docker compose` die Datei nicht, und `update.sh` bricht ab.

1. **Vorher sichern:** `sudo /opt/psagent/v2/deploy/sicherung.sh`.
2. **Env-Datei aufteilen.** Das bisherige Passwort gehört dem Besitzer und zieht nach `db.env` um.
   Es steckt in der Datenbank und bleibt gleich:

   ```bash
   cd /etc/psagent
   sudo install -m 600 /dev/null db.env
   sudo sh -c 'grep "^POSTGRES_PASSWORD=" psagent.env > db.env'
   sudo grep -c '^POSTGRES_PASSWORD=.' db.env     # muss 1 ausgeben
   ```

   Dann ein neues Passwort für die App erzeugen (Felix, nicht Claude). In `psagent.env` damit den
   Wert in der Zeile `POSTGRES_PASSWORD=` ersetzen und es wie die anderen Werte in den Tresor
   legen. Den Eintrag für `db.env` im Tresor ebenfalls benennen: Besitzer.

   ```bash
   openssl rand -base64 32
   sudo nano /etc/psagent/psagent.env
   ```

   Die laufenden Container merken davon nichts; Docker liest die Dateien nur beim Erstellen.
3. **Klon auf den neuen Stand** (ein Commit mit #169 oder später), wie
   `server-einrichten.md`, Schritt 6.3:

   ```bash
   cd /opt/psagent
   sudo git fetch origin && sudo git checkout <commit>
   ```

4. **Rolle anlegen und Rechte vergeben.** Die App verbindet sich bis zum Update weiter als
   Besitzer; das stört nicht.

   ```bash
   sudo /opt/psagent/v2/deploy/datenbankbenutzer.sh
   ```

   Ausgabe: „Datenbankbenutzer psagent_app eingerichtet.“
5. **Update einspielen:** `sudo /opt/psagent/v2/deploy/update.sh sha-<commit>`. Es erstellt
   `db` und `app` neu, die App jetzt als `psagent_app`. Es migriert als Besitzer, vergibt die
   Rechte erneut und prüft am Ende. Die letzten Zeilen: „Rechte in Ordnung.“,
   „Datenbankbenutzer in Ordnung.“, „PSAgent sha-… läuft.“
6. **Prüfen:**

   ```bash
   sudo /opt/psagent/v2/deploy/datenbankbenutzer.sh --pruefen
   ```

   Jede Zeile beginnt mit „ok“. Darunter stehen „TRUNCATE auf core_chainlink verweigert“,
   „Trigger abschalten auf core_chainlink verweigert“ und „Trigger löschen auf core_chainlink
   verweigert“. Dann die Dienste der Timer so, wie sie nachts laufen; Löschfristen und
   Erinnerungen nur als Probelauf:

   ```bash
   sudo /opt/psagent/v2/deploy/manage.sh kette_pruefen
   sudo /opt/psagent/v2/deploy/manage.sh loeschfristen --probelauf
   sudo /opt/psagent/v2/deploy/manage.sh erinnerungen --probelauf
   sudo systemctl start psagent-zustand.service psagent-sicherung.service
   systemctl list-units --failed 'psagent-*'     # muss „0 loaded units listed“ zeigen
   ```

   `kettenkopf` (23:50) und `notfallmappe` (montags) nicht von Hand starten. Sie verschicken eine
   Zeugen-Mail bzw. legen eine neue Notfallmappe an. Am Morgen danach darf
   `journalctl -u 'psagent-befehl@*' --since yesterday` kein „permission denied“ enthalten, und
   Uptime Kuma muss grün sein.

**Zurück auf eine Version vor #169** (nur ohne Migration dazwischen, `server-einrichten.md`,
Schritt 8): Die ältere Version verbindet sich als Besitzer mit dem Passwort aus `psagent.env`.
Darum vorher in `psagent.env` den Wert von `POSTGRES_PASSWORD=` wieder auf den aus `db.env`
setzen. Dann wie dort `git checkout` und `update.sh` mit der vorigen Version. Die Rolle
`psagent_app` stört die ältere Version nicht.

## Passwort der App ändern

1. Neues Passwort mit `openssl rand -base64 32` erzeugen, in `psagent.env` eintragen, Tresor.
2. `sudo /opt/psagent/v2/deploy/datenbankbenutzer.sh` setzt es in der Datenbank. Ab hier scheitern
   neue Verbindungen der laufenden App, bis Schritt 3 durch ist.
3. App neu erstellen:

   ```bash
   cd /opt/psagent/v2/deploy
   sudo docker compose --env-file /etc/psagent/image.env up -d --force-recreate app
   sudo ./datenbankbenutzer.sh --pruefen
   ```

Das Passwort des Besitzers in `db.env` nicht ändern: Es steckt in der Datenbank und in jeder
Sicherung (`server-einrichten.md`, Schritt 5.2).

## Wiederherstellung

`wiederherstellen.sh` braucht `db.env` mit dem Passwort des Besitzers vom alten Server; es steckt
in der gesicherten Datenbank. Rolle und Rechte der App kommen mit der Sicherung zurück. Das
Skript vergibt sie danach erneut und setzt das Passwort aus `psagent.env`; auf dem Ersatzgerät
darf es also ein anderes sein. Zum Schluss prüft es wie `--pruefen`.

## Wenn etwas nicht stimmt

| Meldung | Abhilfe |
| --- | --- |
| `db.env fehlt` | Umstieg, Schritt 2 |
| `psagent.env enthält noch das Passwort des Besitzers` | Umstieg, Schritt 2, zweiter Teil |
| `Die App verbindet sich als psagent statt als psagent_app` | App läuft noch im alten Container: `update.sh` oder App neu erstellen („Passwort der App ändern“, Schritt 3) |
| `Die App hat ein anderes Passwort als psagent.env` | `psagent.env` geändert, App nicht neu erstellt: „Passwort der App ändern“, Schritte 2 und 3 |
| `Die App sieht das Passwort des Besitzers` | `db.env` steht bei der App in `compose.yaml` oder in `psagent.env`; nicht ändern, als Issue melden |
| `FEHLER …` aus `datenbankrechte_pruefen` | `sudo ./datenbankbenutzer.sh`, dann noch einmal prüfen; bleibt es, als Issue melden |
| App nach dem Update ungesund, im Protokoll `password authentication failed for user "psagent_app"` | Passwort in der Datenbank und in `psagent.env` verschieden: `sudo ./datenbankbenutzer.sh`, dann App neu erstellen |
