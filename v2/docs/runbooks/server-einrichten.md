# Runbook: Server einrichten und PSAgent betreiben

Gilt ab #22. **Einrichten lokal mit Felix**, Schritt für Schritt am Gerät. Was hier steht, ist in
der Cloud nur gegen die Dateien in `deploy/` geprüft (`tests/test_deploy.py`), noch nicht auf dem
echten Gerät.

## Überblick

- Server ist ein Mini-PC **Fujitsu Futro S740** (Celeron J4105, 4 GB RAM, M.2-SATA-SSD, TPM 2.0)
  an einem abschließbaren Ort im DAV, mit **Debian 13** ohne Desktop. Die SSD ist mit LUKS
  verschlüsselt und wird beim Start über das TPM entsperrt (Festlegung Felix, 30.10.2026).
- Zugriff **nur über Tailscale** unter `https://psagent.<tailnet>.ts.net`. Kein Port ins
  Internet, keine Portfreigabe am Router.
- HTTPS macht `tailscale serve` auf dem Server, mit Zertifikat von Tailscale (Let's Encrypt).
  `tailscale serve` leitet an die App auf `127.0.0.1:8000` weiter. Einen eigenen Webserver gibt
  es nicht; CSS und JavaScript liefert die App selbst aus (WhiteNoise).
- App und PostgreSQL laufen in Docker (`deploy/compose.yaml`). Die Images baut die CI nach jedem
  Merge auf `v2` für amd64 und arm64 und legt sie unter `ghcr.io/verflix/psagent:sha-<commit>`
  und `ghcr.io/verflix/psagent-db:sha-<commit>` (PostgreSQL mit WAL-G) ab.
- Tägliche Befehle laufen als systemd-Timer (`deploy/systemd/`).
- Sicherung nach Unraid und Wiederherstellung: `docs/runbooks/sicherung.md` (#23, #25).
  Monitoring mit Uptime Kuma auf Unraid: `docs/runbooks/monitoring.md` (#24).
- Ein Raspberry Pi 5 kann als Ersatzgerät dienen (Anhang).

| Ort auf dem Server | Inhalt |
| --- | --- |
| `/opt/psagent` | Klon des Repos, Stand passend zum Image |
| `/etc/psagent/psagent.env` | Geheimnisse und Einstellungen (Vorlage `deploy/psagent.env.example`) |
| `/etc/psagent/db.env` | Passwort des Datenbank-Besitzers, nie für die App (Vorlage `deploy/db.env.example`, #169) |
| `/etc/psagent/image.env` | Laufende Version, schreibt `update.sh` |
| `/etc/psagent/certs/` | Zertifikate der Vertrauensstellen, Graph-Schlüssel |
| `/etc/psagent/sicherung/` | Öffentlicher Sicherungsschlüssel, SSH-Schlüssel für Unraid |
| `/var/lib/psagent/postgres` | Datenbank |
| `/var/lib/psagent/media` | Hochgeladene Dateien (GAL, Fotos, Scans, signierte PDFs) |
| `/var/lib/psagent/kettenkopf` | Tägliche Kopf-Dateien der Hash-Kette |

## 1. Gerät und Betriebssystem

### 1.1 Gerät prüfen

Das vorinstallierte System eines gebrauchten Geräts bekommt kein Netz; es wird ohnehin ersetzt.

- SSD: im vorinstallierten System mit „Laufwerke“ (gnome-disks) → ⋮ → „SMART-Werte und
  Selbsttests“: neu zugewiesene Sektoren müssen 0 sein. Viele SSDs melden ihre Abnutzung nicht;
  dann überwacht der stündliche Zustand die übrigen Werte (`monitoring.md`).
- Größe: Der Start mit 32 GB geht (Festlegung Felix). Später auf 128–256 GB tauschen: nur
  **M.2 SATA** (2242 oder 2280), kein NVMe. Der Tausch heißt neu installieren und aus der Sicherung
  wiederherstellen (`sicherung.md`, Ernstfall) und ist damit zugleich eine echte Probe.
- TPM: `ls /dev/tpm0` und `cat /sys/class/tpm/tpm0/tpm_version_major` (muss `2` sein).

### 1.2 BIOS (F2 beim Einschalten)

- **TPM löschen** („Clear“), damit nichts vom Vorbesitzer bleibt, danach TPM bzw. PTT
  **einschalten**.
- **Secure Boot ein**. Debian startet signiert über `shim`; das TPM-Entsperren hängt daran.
- **Nach Stromausfall einschalten** („Power on after AC loss“ oder ähnlich).
- Nur UEFI; Netzwerk-Boot (PXE) aus; USB-Boot nur für die Installation, danach aus.
- **Administrator Password** setzen (Tresor); es schützt die BIOS-Einstellungen. **Kein User
  Password** und kein Passwort beim Start („Password on boot“ aus): Sonst bleibt der Server nach
  jedem Stromausfall und Update-Neustart stehen.
- **Password Severity: Strong.** Das Administrator Password lässt sich dann nicht mehr über die
  Brücke „Password skip“ auf der Hauptplatine löschen, nur noch über den Fujitsu-Service; Fujitsu
  empfiehlt diese Stufe. „Standard“ ließe jeden, der das Gehäuse öffnet, das Passwort löschen,
  USB-Start erlauben und so womöglich an den TPM-Schlüssel kommen. „Stringent“ schließt auch den
  Service aus; geht das Passwort dann verloren, lässt sich das BIOS nie mehr ändern.
- Eine WLAN-Karte, falls vorhanden, abschalten oder ausbauen.

### 1.3 Debian 13 installieren

1. Auf dem eigenen Rechner das Abbild „netinst“ (amd64) von <https://www.debian.org/distrib/>
   laden, gegen `SHA512SUMS` samt Signatur prüfen und auf einen USB-Stick schreiben. Das Abbild
   ist kleiner als 1 GB.
   - **Kein Ventoy.** Mit Ventoy meldet das Gerät „Secure Boot Violation“. Das Abbild direkt auf
     den Stick schreiben, z. B. mit Rufus im Modus „DD-Abbild“ (Windows) oder `dd` (Linux).
   - Secure Boot nicht dauerhaft abschalten: Das Entsperren über das TPM hängt daran (1.4).
2. **Felix, nicht Claude:** eine lange LUKS-Passphrase erzeugen und in den Tresor legen. Sie ist
   der Rückfall, wenn das TPM einmal nicht entsperrt.
3. Installation:
   - **Mit LAN-Kabel installieren.** Nur dann richtet der Installer das Netz und die
     Paketquellen ein. Ohne Kabel bleibt die Schnittstelle nach dem Start aus, und `apt` findet
     keine Pakete, auch nicht `openssh-server` (Nachholen: Kasten unten).
   - Hostname `psagent`; kein Root-Passwort, ein eigener Benutzer mit `sudo`.
   - Partitionierung: **„Geführt – gesamte Platte mit verschlüsseltem LVM“**, alle Dateien auf
     eine Partition, die Passphrase aus Schritt 2.
   - Softwareauswahl: nur **„SSH-Server“** und **„Standard-Systemwerkzeuge“**, kein Desktop.
4. Nach dem ersten Start (fragt noch nach der Passphrase) den eigenen öffentlichen SSH-Schlüssel
   hinterlegen, solange noch Passwörter gehen; Schritt 3 schaltet sie ab. Die Adresse ist
   zunächst die LAN-Adresse des Servers (`ip -4 addr` am Gerät), ab Schritt 2 sein Name im
   Tailnet. Für SSH immer nur den Namen oder die Adresse, ohne `https://`.
   - **Linux/macOS:** `ssh-copy-id <benutzer>@<adresse>`
   - **Windows (PowerShell)**, dort gibt es kein `ssh-copy-id`:

     ```powershell
     ssh-keygen -t ed25519      # nur, wenn es noch keinen Schlüssel gibt
     type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh <benutzer>@<adresse> "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
     ```

   Tipp: Lange Befehle mit `|`, `>` oder `<<` lieber per SSH vom eigenen Rechner aus einfügen
   als am Gerät tippen. Fehlt an der Tastatur die Taste `<>|`, Dateien am Gerät mit `sudo nano`
   bearbeiten.

> **Nachholen, wenn ohne LAN-Kabel installiert wurde** (am Gerät, als root bzw. mit `sudo`):
>
> 1. Name der Schnittstelle mit `ip link` nachsehen (beim Futro S740 `eno1`) und in
>    `/etc/network/interfaces` ergänzen:
>
>    ```
>    allow-hotplug eno1
>    iface eno1 inet dhcp
>    ```
>
>    Danach `ifup eno1`.
> 2. In `/etc/apt/sources.list` die Zeile `deb cdrom:…` mit `#` auskommentieren und die
>    Paketquellen als `/etc/apt/sources.list.d/debian.sources` anlegen:
>
>    ```
>    Types: deb
>    URIs: http://deb.debian.org/debian
>    Suites: trixie trixie-updates
>    Components: main non-free-firmware
>    Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
>
>    Types: deb
>    URIs: http://security.debian.org/debian-security
>    Suites: trixie-security
>    Components: main non-free-firmware
>    Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
>    ```
>
> 3. `apt update && apt install -y openssh-server`

### 1.4 Entsperren über das TPM

Debians Standard-Initramfs (`initramfs-tools`) kann TPM-Token von `systemd-cryptenroll` nicht
nutzen; Clevis hängt sich dort ein. Gebunden wird an **PCR 7** (Secure-Boot-Zustand): Das übersteht
Kernel-Updates, sodass nächtliche Neustarts ohne Passphrase gehen.

```bash
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y tpm2-tools clevis clevis-luks clevis-tpm2 clevis-initramfs
mokutil --sb-state                     # muss „SecureBoot enabled“ zeigen
lsblk -f                               # Partition mit crypto_LUKS, meist /dev/sda3
sudo clevis luks bind -d /dev/sda3 tpm2 '{"pcr_bank":"sha256","pcr_ids":"7"}'
sudo update-initramfs -u -k all
sudo clevis luks list -d /dev/sda3     # zeigt die Bindung (Slot 1)
sudo reboot                            # startet jetzt ohne Passphrase
```

**Mit Bildschirm und Tastatur am Gerät erproben;** die Passphrase bleibt immer als Rückfall.

- Fragt das Gerät nach einem BIOS-Update oder einer Änderung an Secure Boot wieder nach der
  Passphrase: einmal eingeben, dann `sudo clevis luks regen -d /dev/sda3 -s 1`.
- **Schutzwirkung:** Geschützt sind eine ausgebaute SSD und ein ausgemustertes Gerät. Bei
  Diebstahl des ganzen Geräts schützt das nur eingeschränkt: Wer ein anderes signiertes System
  startet, kommt bei reinem PCR 7 womöglich an den Schlüssel. Administrator Password mit
  Severity „Strong“ und abgeschalteter USB-Boot erschweren das; das Siegel am Schrank zeigt, ob
  jemand am Gerät war. Im Betrieb ist die SSD offen; dagegen helfen Tailscale, SSH nur mit
  Schlüssel und die Anmeldung der App.

### 1.5 Zeitzone, Updates, SMART

```bash
sudo timedatectl set-timezone Europe/Berlin   # die Timer laufen in Ortszeit
sudo apt install -y unattended-upgrades smartmontools
sudo smartctl -a /dev/sda                     # Werte für die Akte
```

Sicherheitsupdates spielt `unattended-upgrades` automatisch ein, Debian und Docker. Braucht ein
Update einen Neustart (Kernel), startet der Server um 04:30 neu, nach Sicherung (02:00) und
Löschfristen (03:00); das TPM entsperrt dabei ohne Eingabe.

```bash
sudo tee /etc/apt/apt.conf.d/52psagent >/dev/null <<'EOF'
// PSAgent (#22): auch Docker automatisch, Neustart bei Bedarf nachts, alte Kernel weg (32-GB-SSD).
Unattended-Upgrade::Origins-Pattern { "origin=Docker,label=Docker CE"; };
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:30";
Unattended-Upgrade::Remove-Unused-Kernel-Packages "true";
Unattended-Upgrade::Remove-Unused-Dependencies "true";
EOF
# Updates um 04:00 statt irgendwann am Morgen; ein Docker-Update startet die Container neu.
sudo mkdir -p /etc/systemd/system/apt-daily-upgrade.timer.d
sudo tee /etc/systemd/system/apt-daily-upgrade.timer.d/psagent.conf >/dev/null <<'EOF'
[Timer]
OnCalendar=
OnCalendar=*-*-* 04:00
RandomizedDelaySec=0
EOF
sudo systemctl daemon-reload
sudo unattended-upgrade --dry-run --debug 2>&1 | grep -i "allowed origins"
```

Startet der Server nach einem Neustart nicht (z. B. Passphrase verlangt), meldet das Monitoring
„PSAgent erreichbar“ nach wenigen Minuten (`monitoring.md`).

## 2. Tailscale

1. Zuerst die Richtlinie mit den Tags anlegen (Abschnitt 2.1). Ohne `tag:psagent` in
   `tagOwners` lehnt Tailscale die Anmeldung mit dem Tag ab.
2. Tailscale nach der Anleitung für Debian installieren
   (<https://tailscale.com/download/linux>) und mit dem Tag anmelden:

   ```bash
   sudo tailscale up --hostname=psagent --advertise-tags=tag:psagent
   sudo tailscale set --auto-update
   ```

   Mit dem Tag gehört das Gerät keinem Benutzer mehr; was es darf, steht nur in der Richtlinie.
3. In der Tailscale-Verwaltung:
   - beim Gerät `psagent` muss „Expiry disabled“ stehen, sonst **„Disable key expiry“**; sonst
     fällt der Server nach 180 Tagen aus dem Tailnet;
   - unter DNS **MagicDNS** und **HTTPS Certificates** einschalten. Hinweis: Der Name
     `psagent.<tailnet>.ts.net` steht danach in den öffentlichen Certificate-Transparency-Logs;
     Inhalte der App nicht;
   - in der Richtlinie (Access controls) Funnel abschalten: einen Eintrag mit `"attr":
     ["funnel"]` unter `nodeAttrs` entfernen, falls vorhanden.
4. Der Name `psagent.<tailnet>.ts.net` darf sich danach **nicht mehr ändern**: Passkeys,
   QR-Etiketten und Links in Mails hängen daran.

**Welches Tailnet?** Wer sich mit einem Konto einer Organisation anmeldet, landet womöglich in
deren bestehendem Tailnet („User approval required“). Für ein eigenes Tailnet mit einem eigenen
Konto anmelden. **Tailnet oder Tailnet-Namen nur wechseln, bevor** Passkeys eingerichtet,
Etiketten gedruckt und Vereinsgeräte festgelegt sind; danach ändert sich mit dem Namen die
Adresse, und alle Passkeys müssen neu eingerichtet werden. Wechseln auf dem Server:

```bash
sudo tailscale logout
sudo tailscale up --hostname=psagent --advertise-tags=tag:psagent   # Konto des neuen Tailnets
```

Vorher die Richtlinie (Abschnitt 2.1) im neuen Tailnet anlegen. Danach die Punkte aus 3. im
neuen Tailnet wiederholen, in `/etc/psagent/psagent.env` alle
Zeilen mit `psagent.<tailnet>.ts.net` anpassen (`DJANGO_ALLOWED_HOSTS`,
`DJANGO_CSRF_TRUSTED_ORIGINS`, `PSAGENT_WEBAUTHN_RP_ID`, `PSAGENT_WEBAUTHN_ORIGINS`,
`PSAGENT_BASE_URL`) und alle Geräte (Unraid, PCs, Tablet) ebenfalls umziehen. Läuft die App
schon, danach die Container neu erstellen (Schritt 5.2).

**Name wird nicht gefunden** („Could not resolve hostname psagent.<tailnet>.ts.net“), auf dem
eigenen Rechner prüfen:

1. `tailscale status`: Steht der Rechner im richtigen Tailnet, und gibt es eine Zeile mit
   `psagent`? `tailscale status --json` zeigt unter `MagicDNSSuffix` das Tailnet. Unter Windows
   ggf. `& "C:\Program Files\Tailscale\tailscale.exe" status`.
2. `ssh <benutzer>@100.x.y.z` mit der Adresse aus `tailscale status`: Geht das, liegt es nur an
   der Namensauflösung.
3. `nslookup psagent.<tailnet>.ts.net 100.100.100.100`: Antwortet das, nutzt der Rechner die
   DNS-Einstellungen von Tailscale nicht. Im Tailscale-Menü „Use Tailscale DNS settings“
   einschalten (oder `tailscale set --accept-dns=true`), unter Windows danach
   `ipconfig /flushdns`. Antwortet es nicht, heißt das Gerät anders (Tailscale-Verwaltung,
   „Machines“).

### 2.1 Tailscale-Richtlinie mit Tags

Festlegungen (Felix, Dezember 2026): Im Tailnet gilt nicht mehr die Standardregel „alle dürfen
alles“, sondern je Gerät ein Tag mit genau den Ports, die es braucht. Das Theken-Tablet bekommt
ein eigenes Tag. Grund: Auf Unraid laufen weitere Dienste (Datenbanken, Weboberflächen,
Git-Server), die der Server nie erreichen soll; ein gehackter Server oder ein verlorenes Tablet
kommt so nicht weiter als bis zur App bzw. zur Sicherung.

| Wer | Tag | Darf |
| --- | --- | --- |
| Server | `tag:psagent` | Unraid: 822 (Sicherung, SFTP-Container), 3001 (Herzschlag an Uptime Kuma) |
| Ersatzgerät für die Probe | `tag:psagent-probe` | Unraid: 822 |
| Unraid | `tag:unraid` | Server: 443 (Uptime Kuma ruft `/healthz` auf) |
| Theken-Tablet | `tag:theke` | Server: 443 |
| Geräte, mit denen `psagent` geteilt ist | `autogroup:shared` | Server: 443 |
| Admin (Felix) | `group:admins` | alles |

Admin-Bereich von Tailscale → Access controls. `<login>` ist das Konto des Admins (wie unter
„Users“ angezeigt). Den Abschnitt `ssh`, falls vorhanden, unverändert lassen.

```jsonc
{
  "groups": {
    "group:admins": ["<login>"],
  },
  "tagOwners": {
    "tag:psagent":       ["group:admins"],
    "tag:psagent-probe": ["group:admins"],
    "tag:unraid":        ["group:admins"],
    "tag:theke":         ["group:admins"],
  },
  "grants": [
    // Admin: alles, auch die übrigen Dienste auf Unraid
    {"src": ["group:admins"], "dst": ["*"], "ip": ["*"]},
    // Server → Unraid: Sicherung und Herzschlag
    {"src": ["tag:psagent"], "dst": ["tag:unraid"], "ip": ["tcp:822", "tcp:3001"]},
    // Ersatzgerät → Unraid: nur die Sicherung (Wiederherstellungsprobe)
    {"src": ["tag:psagent-probe"], "dst": ["tag:unraid"], "ip": ["tcp:822"]},
    // Uptime Kuma auf Unraid → /healthz
    {"src": ["tag:unraid"], "dst": ["tag:psagent"], "ip": ["tcp:443"]},
    // Theken-Tablet und geteilte Geräte → nur die App
    {"src": ["tag:theke", "autogroup:shared"], "dst": ["tag:psagent"], "ip": ["tcp:443"]},
  ],
  // Prüft Tailscale bei jedem Speichern; scheitert ein Test, wird nicht gespeichert.
  "tests": [
    {"src": "tag:psagent", "accept": ["tag:unraid:822", "tag:unraid:3001"],
     "deny": ["tag:unraid:22", "tag:unraid:443", "tag:unraid:5432", "tag:unraid:8443"]},
    {"src": "tag:psagent-probe", "accept": ["tag:unraid:822"],
     "deny": ["tag:unraid:3001", "tag:psagent:443"]},
    {"src": "tag:unraid", "accept": ["tag:psagent:443"], "deny": ["tag:psagent:22"]},
    {"src": "tag:theke", "accept": ["tag:psagent:443"],
     "deny": ["tag:psagent:22", "tag:unraid:822", "tag:unraid:443"]},
    {"src": "<login>", "accept": ["tag:psagent:22", "tag:psagent:443", "tag:unraid:443"]},
  ],
}
```

**Einführen in einem bestehenden Tailnet** (in dieser Reihenfolge, jeweils speichern):

1. `groups`, `tagOwners` und `grants` **neben** die Standardregel
   `{"src": ["*"], "dst": ["*"], "ip": ["*"]}` setzen. Noch ändert sich nichts.
2. Geräte taggen: Machines → Gerät → „…“ → „Edit ACL tags…“: Unraid `tag:unraid`, Server
   `tag:psagent`, Theken-Tablet `tag:theke`. Danach bei jedem dieser Geräte „Disable key expiry“,
   falls dort nicht schon „Expiry disabled“ steht.
3. Die Standardregel löschen und `tests` einfügen.
4. Prüfen:
   - auf dem Server `sudo /opt/psagent/v2/deploy/sftp-abnahme.sh`: endet mit „ABNAHME
     BESTANDEN“; Schritt 4 zeigt, dass 22, 80, 443 und 445 auf Unraid zu sind;
   - auf dem Server
     `timeout 3 bash -c 'exec 3<>/dev/tcp/<unraid>.<tailnet>.ts.net/3001' && echo offen` zeigt
     „offen“, mit `5432` statt `3001` nichts;
   - in Uptime Kuma ist „PSAgent erreichbar“ grün, und „Zustand“ bleibt es auch nach seinem
     nächsten stündlichen Lauf (`monitoring.md`);
   - das Theken-Tablet öffnet `https://psagent.<tailnet>.ts.net`;
   - in Uptime Kuma nachsehen, ob Monitore andere Geräte im Tailnet ansprechen. Die gehen jetzt
     nicht mehr; für jeden eine eigene Regel `tag:unraid` → Gerät und Port ergänzen.
5. **Zurück**, falls etwas klemmt: die Standardregel wieder einfügen und `tests` entfernen (die
   Verbote darin scheitern sonst). Die Tags können bleiben.

**Theken-Tablet:** In der Tailscale-App anmelden, dann in der Verwaltung „Edit ACL tags…“ →
`tag:theke` und „Disable key expiry“. Damit erreicht das Tablet nur die App, auch wenn sich
jemand am Tablet an der Tailscale-App zu schaffen macht. Geht es verloren: in der Verwaltung
entfernen (Machines → „Remove“).
Danach den Browser einrichten (keine Passwörter speichern) und das Gerät festlegen:
`../theke.md`, „Theke-Gerät einrichten“, dann die Theke im Vollbild: „Theke-Tablet einrichten“.

**Weitere Personen:** Für einzelne Personen das Gerät `psagent` teilen (Machines → `psagent` →
„Share…“). Sie sehen dann nur dieses Gerät und erreichen nur Port 443 (`autogroup:shared`).
Werden es mehr, später eine Gruppe `group:psagent-nutzer` mit eigener Regel auf
`tag:psagent:443` anlegen. Der kostenlose Personal-Plan erlaubt bis zu 6 Benutzer und ist für
nicht kommerzielle Nutzung gedacht; vorher klären, ob er für den Verein passt.

**Auf Unraid nachsehen**, was im Tailnet lauscht (Terminal, als root). Für den Server ist das
durch die Richtlinie ohnehin zu; es betrifft die Geräte des Admins und spätere Regeln.

```bash
ss -Hltn | awk '{ print $4 }' | sort -u            # 0.0.0.0 und [::] heißt: auch im Tailnet
docker ps --format '{{.Names}}\t{{.Ports}}'        # veröffentlichte Ports der Container
tailscale serve status; tailscale funnel status    # kein Funnel
```

Wird die Weboberfläche von Unraid über WireGuard erreicht (Felix, 06.12.2026), im
Tailscale-Plugin die Einstellung abschalten, mit der Unraids eigene Dienste (Weboberfläche, SMB)
auch auf der Tailscale-Adresse lauschen.

## 3. Firewall und SSH

Nur HTTPS und SSH aus dem Tailnet, SSH nur mit Schlüssel. **Erst prüfen, dass SSH über
Tailscale geht** (`ssh <benutzer>@psagent.<tailnet>.ts.net`), dann sperren; Tastatur und
Bildschirm am Server bereithalten.

```bash
sudo tee /etc/ssh/sshd_config.d/psagent.conf >/dev/null <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
EOF
sudo systemctl reload ssh

sudo apt install -y ufw
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow in on tailscale0 to any port 22 proto tcp
sudo ufw allow in on tailscale0 to any port 443 proto tcp
sudo ufw enable
sudo ufw status verbose
```

Die App lauscht nur auf `127.0.0.1:8000`, die Datenbank hat keinen Port nach außen
(`deploy/compose.yaml`). Docker umgeht ufw nur für veröffentlichte Ports; an `127.0.0.1`
gebundene erreicht aus dem Netz niemand.

## 4. Docker

Docker Engine mit Compose-Plugin nach der offiziellen Anleitung für Debian installieren
(<https://docs.docker.com/engine/install/debian/>; amd64 auf dem Futro, arm64 auf dem Pi).
Danach:

```bash
docker compose version
```

## 5. Ordner, Einstellungen, Zertifikate

```bash
sudo install -d -m 700 /var/lib/psagent/postgres
sudo install -d -o 10001 -g 10001 -m 750 /var/lib/psagent/media /var/lib/psagent/kettenkopf
sudo install -d -m 755 /etc/psagent
sudo install -d -g 10001 -m 750 /etc/psagent/certs
```

Die App läuft im Container als Benutzer 10001 mit Gruppe 10001 (Images ab #190); darum gehören
`certs` und später `graph.pem` der Gruppe 10001. PostgreSQL richtet seinen Ordner selbst ein.

1. Repo klonen (öffentlich, ohne Zugangsdaten):

   ```bash
   sudo git clone https://github.com/VerFlix/PSAgent.git /opt/psagent
   ```

2. Einstellungen aus den Vorlagen anlegen und ausfüllen; die Dateien bleiben nur für root lesbar:

   ```bash
   sudo install -m 600 /opt/psagent/v2/deploy/psagent.env.example /etc/psagent/psagent.env
   sudo install -m 600 /opt/psagent/v2/deploy/db.env.example /etc/psagent/db.env
   sudo nano /etc/psagent/psagent.env
   sudo nano /etc/psagent/db.env
   ```

   Passwörter und Schlüssel mit `openssl rand -base64 32` bzw. `48` erzeugen (Felix, nicht
   Claude) und zusätzlich im Tresor ablegen. Zwei verschiedene Datenbank-Passwörter (#169):
   `db.env` für den Besitzer der Tabellen, `psagent.env` für die App
   (`docs/runbooks/datenbankbenutzer.md`). Ohne das Passwort in `db.env` lässt sich die
   Datenbank nicht wiederherstellen (#25).

   **Spätere Änderungen an `/etc/psagent/psagent.env`** wirken erst, wenn die Container neu
   erstellt sind: Docker übernimmt die Werte nur beim Erstellen. `manage.sh` und die Timer
   laufen im bestehenden Container und sehen bis dahin die alten Werte. Nach jeder Änderung:

   ```bash
   cd /opt/psagent/v2/deploy
   sudo docker compose --env-file /etc/psagent/image.env up -d --force-recreate app
   ```

   - Die Datenbank liest die WAL-G-Werte (`WALG_SSH_PREFIX`, `SSH_USERNAME`, `SSH_PORT`).
     Ändern sie sich, `db` mit nennen: `… up -d --force-recreate db app`. Nach einer Änderung an
     der Datei erstellt Compose `db` meist ohnehin mit neu, weil beide Dienste sie lesen (in der
     Cloud mit Compose 5.7 beobachtet); die Daten bleiben.
   - `POSTGRES_PASSWORD` in `db.env` wirkt nur beim allerersten Start der Datenbank und darf
     danach nicht geändert werden. Das Passwort der App in `psagent.env` ändern:
     `datenbankbenutzer.md`.
   - Nicht `update.sh` mit der laufenden Version nehmen: Es überschreibt
     `/etc/psagent/image.env.vorher`, und der Weg zurück auf die vorige Version (Schritt 8) fehlt.

   **Noch nicht am Gerät erprobt** (lokal mit Felix).
3. Zertifikate nach `/etc/psagent/certs/` (Pfade wie in der Vorlage): Zeitstempeldienst
   (`docs/runbooks/kettenkopf.md`), Yubico (`docs/runbooks/zertifikate.md`), Graph-Schlüssel
   (`docs/runbooks/mail-m365.md`). Der Graph-Schlüssel ist geheim:

   ```bash
   sudo chown root:10001 /etc/psagent/certs/graph.pem
   sudo chmod 640 /etc/psagent/certs/graph.pem
   ```

   **Microsoft 365 darf später kommen.** Die App startet ohne die `PSAGENT_GRAPH_*`-Werte und
   liest sie erst beim Senden. Bis dahin:
   - Eine Quittung per Mail scheitert mit Hinweis; die Ausgabe selbst klappt.
   - `kettenkopf` schreibt Kopf-Datei und Zeitstempel, die Zeugen-Mail fehlt. Der Befehl endet
     deshalb mit Fehler, und Uptime Kuma meldet das jede Nacht (ab Schritt 7).
   - Erinnerungen gehen nicht raus; das betrifft erst überfällige Ausleihen.

   Vor dem Parallelbetrieb (#28) muss der Versand laufen: Die Zeugen-Mail gehört zum Schutz
   gegen Manipulation.

   Die Zertifikate der Zeitstempeldienste und von Yubico sind öffentlich und gehen jederzeit.
   `PSAGENT_YUBIKEY_SERIALS` bleibt leer, bis die YubiKeys da sind (`zertifikate.md`).

4. Sicherung einrichten, **bevor** die Datenbank zum ersten Mal startet:
   `docs/runbooks/sicherung.md`, Abschnitte 1–3 (ohne den Timer, der kommt in Schritt 7). Die
   Prüfung und erste Sicherung aus Abschnitt 3 erst nach Schritt 6.3.

## 6. Image holen und starten

1. Version wählen: GitHub → Repository → Packages → `psagent`, oder in GitHub Actions der Lauf
   „v2-ci“ des gewünschten Merge-Commits mit grünem Job „Image veröffentlichen (GHCR)“. Das
   Tag heißt `sha-<voller Commit-Hash>`.
2. Beim **ersten** Image einmalig die Sichtbarkeit des Pakets prüfen (Package settings). Ist es
   privat, auf **Public** stellen: Das Image enthält nur den ohnehin öffentlichen Code, keine
   Geheimnisse und keine Daten.
3. Klon auf denselben Stand bringen und starten:

   ```bash
   cd /opt/psagent
   sudo git fetch origin && sudo git checkout <commit>
   sudo v2/deploy/update.sh sha-<commit>
   ```

   `update.sh` holt das Image, startet die Datenbank und migriert als Besitzer. Dann richtet es
   den Datenbankbenutzer der App ein (`datenbankbenutzer.sh`, #169), startet die App, wartet, bis
   `/healthz` antwortet, und prüft, dass die App ohne Superuser-Rechte läuft. Die vorige Version
   steht danach in `/etc/psagent/image.env.vorher`.
   Ältere Images löscht es; die laufende und die vorige Version bleiben für ein Zurück.

   Danach die Sicherung prüfen: `sicherung.md`, Abschnitt 3, „Prüfen und erste Sicherung“, ohne
   den Timer (der kommt in Schritt 7).
4. HTTPS im Tailnet einschalten (bleibt nach Neustarts bestehen):

   ```bash
   sudo tailscale serve --bg --https=443 http://127.0.0.1:8000
   tailscale serve status
   ```

   **Nie `tailscale funnel`.** Das stellte die App ins Internet.
5. Von einem anderen Gerät im Tailnet: `https://psagent.<tailnet>.ts.net/healthz` muss
   `{"status": "ok", …}` zeigen. `/healthz` sagt nichts über die Zertifikate; ob die App sie
   lesen kann, zeigt (`id` muss `uid=10001(psagent) gid=10001(psagent)` ausgeben, jede Datei
   „ok“):

   ```bash
   cd /opt/psagent/v2/deploy
   sudo docker compose --env-file /etc/psagent/image.env exec app id
   sudo docker compose --env-file /etc/psagent/image.env exec app sh -c 'cd /etc/psagent/certs &&
       for f in *; do [ -e "$f" ] || continue; [ -r "$f" ] && echo "ok      $f" || echo "FEHLER  $f"; done'
   ```

   Sonst endet z. B. die Einrichtung eines Passkeys mit Fehler 500 (#190).
6. Erstes Admin-Konto und YubiKey. Vorher muss `PSAGENT_YUBICO_FIDO_CA_PATH` gesetzt sein, und der
   YubiKey zählt erst nach der Freigabe (`zertifikate.md`, Abschnitt 3):

   ```bash
   sudo /opt/psagent/v2/deploy/manage.sh createsuperuser
   sudo /opt/psagent/v2/deploy/manage.sh passkey_einrichtung <benutzername>
   # Link öffnen, YubiKey einrichten, dann freigeben:
   sudo /opt/psagent/v2/deploy/manage.sh yubikey_freigeben <benutzername>
   sudo /opt/psagent/v2/deploy/manage.sh yubikey_freigeben <benutzername> --passkey <Nummer>
   ```

7. **Client-Adresse prüfen** (Sperre nach Fehlversuchen): von einem Gerät im Tailnet einmal
   mit falschem Passwort anmelden, dann

   ```bash
   sudo /opt/psagent/v2/deploy/manage.sh axes_list_attempts
   ```

   Vorn muss die Tailscale-Adresse des Geräts stehen (`100.x.y.z`), nicht `172.30.0.1`. Steht
   dort das Gateway, kommt `X-Forwarded-For` nicht an. Dann bitte melden und nicht weiter
   einrichten: Sonst sperren fünf Fehlversuche eines Geräts denselben Benutzernamen für alle.
   Danach den Fehlversuch löschen: `sudo /opt/psagent/v2/deploy/manage.sh axes_reset`.

## 7. Timer

| Timer | Befehl | Zeit |
| --- | --- | --- |
| `psagent-kettenkopf.timer` | `kettenkopf` | täglich 23:50 |
| `psagent-kette-pruefen.timer` | `kette_pruefen` | täglich 00:10 |
| `psagent-sicherung.timer` | `sicherung.sh` (Sicherung nach Unraid) | täglich 02:00 |
| `psagent-loeschfristen.timer` | `loeschfristen` | täglich 03:00 |
| `psagent-erinnerungen.timer` | `erinnerungen` | täglich 09:00 |
| `psagent-notfallmappe.timer` | `notfallmappe` (neue Mappe nur nach Änderungen, #246) | alle 10 Minuten, ab :05 |
| `psagent-zustand.timer` | `zustand.sh` (App, Datenbank, WAL-Archiv, DNS, Platz, SMART, SFTP-Ziel) | stündlich, :17 |

Verpasste Läufe (Server aus oder gerade im Neustart) holt systemd gleich nach dem Start nach
(`Persistent=true`). Damit sie nicht laufen, bevor PSAgent bereit ist, wartet jeder dieser Dienste
in den ersten 10 Minuten nach dem Start zuerst mit `deploy/warten.sh` (#195): bis App und
Datenbank gesund sind und sich Unraid über Tailscale auflösen lässt, höchstens 5 Minuten. Danach
läuft er trotzdem und meldet, was fehlt; im Journal steht dann „warten.sh: nach … s nicht bereit
(…)“. Im laufenden Betrieb wartet nichts. Die Dienste starten nach `tailscaled.service`, hängen
aber nicht davon ab, und Docker hängt nicht von Tailscale ab.

Vor dem Einschalten die Befehle unten einmal von Hand laufen lassen, Löschfristen und Erinnerungen als Probelauf
(`docs/runbooks/loeschfristen.md`, `docs/runbooks/mail-m365.md`):

```bash
sudo /opt/psagent/v2/deploy/manage.sh loeschfristen --probelauf
sudo /opt/psagent/v2/deploy/manage.sh erinnerungen --probelauf
sudo /opt/psagent/v2/deploy/manage.sh kettenkopf
sudo /opt/psagent/v2/deploy/manage.sh kette_pruefen

sudo cp /opt/psagent/v2/deploy/systemd/psagent-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now psagent-kettenkopf.timer psagent-kette-pruefen.timer \
    psagent-sicherung.timer psagent-loeschfristen.timer psagent-erinnerungen.timer \
    psagent-notfallmappe.timer psagent-zustand.timer
systemctl list-timers 'psagent-*'
```

Fehler stehen im Journal: `journalctl -u 'psagent-befehl@*'`, `journalctl -u psagent-sicherung`
und `journalctl -u psagent-zustand`. Jeder Timer meldet nach dem Lauf einen Herzschlag an Uptime
Kuma, ein Fehler sofort (`deploy/melden.sh`, `docs/runbooks/monitoring.md`).

## 8. Neue Version einspielen

1. Nach dem Merge auf `v2` den grünen Lauf von „v2-ci“ abwarten (Job „Image veröffentlichen“).
2. Vorher sichern: `sudo /opt/psagent/v2/deploy/sicherung.sh`.
3. Wie in Schritt 6.3: Klon auf den Commit, dann `sudo v2/deploy/update.sh sha-<commit>`.
4. Haben sich Dateien unter `deploy/systemd/` geändert, sie erneut kopieren und
   `sudo systemctl daemon-reload`.
5. Einmalig beim ersten Image mit #190 (Gruppe 10001): Wurde `/etc/psagent/certs` als Umgehung
   auf 755 gesetzt, wieder `sudo chmod 750 /etc/psagent/certs`, dann die Prüfung aus Schritt 6.5.
6. Einmalig beim ersten Image mit #169 (eigener Datenbankbenutzer der App): statt Punkt 3 der
   Umstieg in `datenbankbenutzer.md`. `update.sh` bricht ohne `/etc/psagent/db.env` ab, bevor
   es etwas ändert.
7. Einmalig beim ersten Image, dessen Log keine Namen, Ausweisnummern und Einrichtungslinks mehr
   enthält: prüfen, dass das alte Log weg ist (`loeschfristen.md`, „Zugriffsprotokoll der App“).
8. Einmalig beim ersten Image mit #246 (Notfallmappe kurz nach Änderungen): Bis dahin läuft der
   Timer weiter nur montags.

   ```bash
   sudo cp /opt/psagent/v2/deploy/systemd/psagent-notfallmappe.timer /etc/systemd/system/
   ```

   ```bash
   sudo systemctl daemon-reload && sudo systemctl restart psagent-notfallmappe.timer
   ```

   ```bash
   systemctl list-timers psagent-notfallmappe.timer     # nächster Lauf in höchstens 10 Minuten
   ```

   Danach in Uptime Kuma beim Monitor „Notfallmappe“ den Abstand auf 3900 s stellen.
9. Einmalig **vor** dem ersten Image mit #96 (Anmeldung nur mit YubiKey): `zertifikate.md`,
   Abschnitt 3.5. Sonst kommen Admin und PSA-Sachkundige danach nur über den Server wieder hinein.

### Wenn die neue Version Fehler hat

Festlegung (Felix, 04.11.2026): **Nur vorwärts reparieren.** Die Datenbank wird wegen eines
Fehlers nicht auf einen älteren Stand zurückgespielt; der Fehler wird mit einer neuen Version
behoben.

1. **Hat die neue Version eine Migration mitgebracht?**

   ```bash
   cd /opt/psagent && sudo git diff --stat <vorige Version>..<neue Version> -- 'v2/*/migrations/*'
   ```

   Die Versionen stehen in `/etc/psagent/image.env.vorher` und `/etc/psagent/image.env`
   (`sha-<commit>`; für `git diff` nur den Commit nehmen).
2. **Ohne Migration:** zurück auf die vorige Version, wie in Schritt 6.3:

   ```bash
   sudo cat /etc/psagent/image.env.vorher     # PSAGENT_IMAGE_TAG=sha-<commit>
   cd /opt/psagent
   sudo git checkout <commit>
   sudo v2/deploy/update.sh sha-<commit>
   ```

   Bei `git checkout` den Commit ohne `sha-` nehmen. Haben sich zwischen den Versionen Dateien
   unter `deploy/systemd/` geändert, sie wie in Punkt 4 oben erneut kopieren und
   `sudo systemctl daemon-reload`. Danach den Fehler als Issue melden.
3. **Mit Migration:** nicht zurück. Migrationen laufen nur vorwärts; die alte Version passt nicht
   zur neuen Datenbank.
   - Fehler als Issue melden (ohne Personendaten), Fix in der Cloud, nach dem Merge wie oben
     einspielen.
   - Lässt sich bis dahin nicht verleihen: Notbetrieb (`notbetrieb.md`).
   - Nur wenn **Daten beschädigt** sind (nicht bloß ein Fehler in der Oberfläche): Felix und
     Vorstand entscheiden über eine Wiederherstellung (`sicherung.md`, Ernstfall). Was nach dem
     Stand der Sicherung erfasst wurde, geht dabei verloren.

Darum vor jedem Update sichern (Schritt 2 oben): Die Sicherung belegt den Stand davor, auch wenn
man sie nur selten braucht.

## 9. Prüfliste nach der Einrichtung

- [ ] `https://psagent.<tailnet>.ts.net/healthz` aus dem Tailnet erreichbar, aus dem LAN ohne
      Tailscale **nicht** (`http://<LAN-IP-des-Servers>:8000` und `:443` scheitern)
- [ ] `tailscale serve status` zeigt nur `https://psagent.<tailnet>.ts.net` → `127.0.0.1:8000`,
      kein Funnel
- [ ] `sudo ufw status` zeigt nur 22 und 443 auf `tailscale0`
- [ ] Tailscale-Richtlinie mit Tags (Abschnitt 2.1): keine Standardregel mehr, `tests`
      gespeichert; Server `tag:psagent`, Unraid `tag:unraid`, Theken-Tablet `tag:theke`, alle mit
      „Expiry disabled“
- [ ] `sudo /opt/psagent/v2/deploy/sftp-abnahme.sh` endet mit „ABNAHME BESTANDEN“
- [ ] Theken-Tablet: Der Browser bietet nach der Anmeldung nicht an, Passwort oder PIN zu speichern
      (`../theke.md`, „Theke-Gerät einrichten“)
- [ ] Theken-Tablet: Das Symbol „Theke“ öffnet die Theke im Vollbild, Prüfliste in `../theke.md`,
      „Theke-Tablet einrichten“, abgehakt
- [ ] SSH mit Passwort wird abgewiesen
- [ ] Anmeldung des Admins mit beiden YubiKeys funktioniert (`zertifikate.md`, Abschnitt 3.3)
- [ ] Fehlversuch zeigt die Tailscale-Adresse des Geräts (Schritt 6.7)
- [ ] `stat -c '%a %u:%g' /etc/psagent/certs` zeigt `750 0:10001`, und die App liest jede Datei
      darin (Schritt 6.5). Mit Zahlen, weil es die Gruppe 10001 nur im Image gibt; `%U:%G` zeigt
      auf dem Server `root:UNKNOWN`
- [ ] `sudo /opt/psagent/v2/deploy/datenbankbenutzer.sh --pruefen` endet mit „Datenbankbenutzer in
      Ordnung.“ (#169)
- [ ] `systemctl list-timers 'psagent-*'` zeigt sieben Timer
- [ ] Monitoring abgenommen (`monitoring.md`, Abschnitt 4)
- [ ] Erste Sicherung vollständig (`sicherung.md`, Abschnitt 3), `failed_count` steigt nicht
- [ ] Am Morgen nach der ersten Sicherung liegt auf Unraid ein Versionsstand (`sicherung.md`,
      Abschnitt 2), es gibt keine Meldung von „User Scripts“, und der Monitor „Versionsstände“ ist grün
- [ ] Nach `sudo reboot` startet der Server **ohne Passphrase** (TPM), und App, Datenbank und
      `tailscale serve` laufen wieder. Einige Minuten danach meldet
      `sudo /opt/psagent/v2/deploy/zustand.sh` „Zustand: alles in Ordnung.“ `/healthz` allein reicht
      nicht: Es war auch grün, als die Container nach dem Neustart kein DNS hatten (#194)
- [ ] `sudo clevis luks list -d /dev/sda3` zeigt die TPM-Bindung; die Passphrase liegt im Tresor
- [ ] `systemctl list-timers apt-daily-upgrade.timer` zeigt 04:00; Docker steht in den
      „Allowed origins“ von `unattended-upgrade --dry-run --debug`

## Anhang: Raspberry Pi 5 als Ersatzgerät

Die Images gibt es auch für arm64. Statt Schritt 1:

1. Raspberry Pi OS Lite (64-bit) mit dem Raspberry Pi Imager **auf eine NVMe-SSD** schreiben,
   nicht auf die microSD-Karte. Im Imager: Hostname (z. B. `psagent-probe`), eigener Benutzer, SSH
   mit öffentlichem Schlüssel.
2. Bootreihenfolge auf NVMe stellen, falls er nicht von selbst davon startet:
   `sudo raspi-config` → Advanced Options → Boot Order.
3. Zeitzone und Updates wie in 1.5; die Docker-Zeile gilt genauso. Ohne TPM bleibt die SSD des Pi
   unverschlüsselt (Konzept, Stufe 1).

Als Übungsinstanz für Schulungen: `uebungsinstanz.md` (#226).

Ab Schritt 2 gilt alles wie oben. Als Probegerät in Schritt 2 mit
`--hostname=psagent-probe --advertise-tags=tag:psagent-probe` anmelden; nur im Ernstfall als
`psagent` mit `tag:psagent` (`sicherung.md`, Abschnitt 5).
