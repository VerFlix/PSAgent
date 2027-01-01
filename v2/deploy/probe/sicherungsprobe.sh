#!/usr/bin/env bash
# Probe für Sicherung und Wiederherstellung (#23, #25) mit künstlichen Daten und
# Wegwerf-Schlüsseln. Läuft in der CI (Job „Sicherung und Wiederherstellung (Probe)“) als root
# auf einem frischen Rechner, auf dem die Images mit dem Tag schon gebaut sind, auch das SFTP-Ziel
# (PSAGENT_SFTP_IMAGE, sonst psagent-sftp:probe aus deploy/unraid/sftp):
#
#     sudo deploy/probe/sicherungsprobe.sh sha-<commit>
#
# Ablauf wie im Betrieb. Das Ziel ist der SFTP-Container von Unraid (#177) mit den Startparametern
# aus der Unraid-Vorlage; socat auf dem Gateway des Compose-Netzes spielt `tailscale serve`.
#   1. Ziel, Schlüssel und /etc/psagent anlegen, PSAgent starten; beide Container haben den
#      Nameserver aus compose.yaml, finden db und lösen das Ziel auf wie zustand.sh (#194); die App
#      liest die Zertifikate mit den Rechten aus dem Runbook (#190); die App ist psagent_app ohne
#      Superuser-Rechte und kann TRUNCATE und Trigger nicht (#169); Daten anlegen; jeder Befehl
#      der Timer läuft als App-Benutzer
#   2. sicherung.sh; erst mit falschem Fingerabdruck (sichert nichts), dann sftp-abnahme.sh, dann
#      richtig; prüfen: alles da, nur Kettenköpfe lesbar
#   3. weitere Daten nur im WAL, dann alles löschen
#   4. wiederherstellen.sh --probe; prüfen: Daten, Datei, Kette, nichts zurückgeschrieben
#   5. noch einmal löschen, wiederherstellen.sh --ernstfall; prüfen: neue Zeitlinie gesichert
#   6. Datenbank leeren und künstliche Altdaten übernehmen (#223): altdaten-import.sh mit Probelauf
#      und Import; prüfen: Bestand, GAL-Dateien, Import-Siegel, zweiter Import abgelehnt, bei
#      voller Platte nichts übernommen
#   7. Übungsinstanz (#226): Zurücksetzen bricht ab, solange Einstellung oder Marke fehlt; danach
#      einrichten und zurücksetzen; prüfen: keine Sicherung, kein WAL, kein Kettenkopf
#
# Nie auf dem Server ausführen: Das Skript legt /etc/psagent und /var/lib/psagent neu an. Es bricht
# ab, wenn es dort etwas findet, das nicht von einer früheren Probe stammt.
set -euo pipefail

tag="${1:?Image-Tag angeben, z. B. sha-<commit>}"
deploy="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work=/var/tmp/psagent-sicherungsprobe
target=/srv/psagent-sicherungsprobe # wie der Share psagent-sicherung auf Unraid
sftp_image="${PSAGENT_SFTP_IMAGE:-psagent-sftp:probe}"
sftp_name=psagent-sftp-sicherungsprobe
port=822
gateway=172.30.0.1 # Gateway des Compose-Netzes (compose.yaml); so erreicht WAL-G den Rechner
compose=(docker compose --project-directory "$deploy" --env-file /etc/psagent/image.env)
manage=("$deploy/manage.sh")

step() { printf '\n=== %s\n' "$*"; }
die() {
    echo "PROBE GESCHEITERT: $*" >&2
    exit 1
}
shell() { "${manage[@]}" shell -c "$1" </dev/null | tail -n 1; }

# --- 0. Nur auf einem frischen Rechner ---

for path in /etc/psagent /var/lib/psagent; do
    if [[ -e "$path" && ! -e "$work/marke" ]]; then
        die "$path gibt es schon und stammt nicht von einer Probe. Nie auf dem Server ausführen."
    fi
done
if [[ -e "$work/marke" ]]; then
    umount "$work/voll" 2>/dev/null || true
    "${compose[@]}" down --remove-orphans >/dev/null 2>&1 || true
    docker rm -f "$sftp_name" >/dev/null 2>&1 || true
    if [[ -f "$work/socat.pid" ]]; then kill "$(cat "$work/socat.pid")" 2>/dev/null || true; fi
    rm -rf /etc/psagent /var/lib/psagent "$target" "$work"
fi
mkdir -p "$work" && touch "$work/marke"

step "1. SFTP-Ziel wie auf Unraid ($sftp_image, Port $port)"
# shellcheck source-path=SCRIPTDIR source=sftp-vorlage.sh
source "$deploy/probe/sftp-vorlage.sh"
[[ "${pfade[*]}" == "/config ro /srv/sftp/psagent rw" ]] || die "Vorlage: unerwartete Pfade: ${pfade[*]}"
install -d -m 700 /etc/psagent /etc/psagent/sicherung "$work/sftp-config"
install -d -m 755 "$target"
install -d -o 1004 -g 100 -m 700 "$target/psagent" # Benutzer psagent im Container und auf Unraid
ssh-keygen -q -t ed25519 -N '' -C psagent-probe -f /etc/psagent/sicherung/ssh_key
ssh-keygen -q -t ed25519 -N '' -C probe-host -f "$work/sftp-config/ssh_host_ed25519_key"
install -m 600 /etc/psagent/sicherung/ssh_key.pub "$work/sftp-config/authorized_keys"
docker run -d --name "$sftp_name" "${haertung[@]}" -v "$work/sftp-config:/config:ro" \
    -v "$target/psagent:/srv/sftp/psagent:rw" "$sftp_image" >/dev/null
for ((i = 0; ; i++)); do
    ssh-keyscan -T 2 -t ed25519 -p "$port" 127.0.0.1 >/dev/null 2>&1 && break
    ((i < 30)) || { docker logs "$sftp_name" >&2 || true; die "Das SFTP-Ziel antwortet nicht."; }
    sleep 1
done
# Auf Unraid leitet `tailscale serve` Port 822 im Tailnet an 127.0.0.1:822. Hier tut das socat auf
# dem Gateway des Compose-Netzes; das Netz entsteht erst mit `compose up` und verschwindet bei
# `compose down`, darum darf socat die Adresse vorher belegen (ip_nonlocal_bind).
command -v socat >/dev/null || { apt-get update -qq && apt-get install -y -qq socat >/dev/null; }
sysctl -qw net.ipv4.ip_nonlocal_bind=1
socat "TCP-LISTEN:$port,bind=$gateway,fork,reuseaddr" "TCP:127.0.0.1:$port" </dev/null \
    >"$work/socat.log" 2>&1 &
echo "$!" >"$work/socat.pid"
fingerprint="$(ssh-keygen -l -f "$work/sftp-config/ssh_host_ed25519_key.pub" | awk '{ print $2 }')"

step "1. Schlüssel (Wegwerf, nur für die Probe) und Einstellungen"
passphrase="$(openssl rand -hex 16)"
docker run --rm -e PASSPHRASE="$passphrase" -v "$work:/aus" "ghcr.io/verflix/psagent-db:$tag" bash -c '
    set -e
    export GNUPGHOME="$(mktemp -d)"
    gpg --batch --quiet --pinentry-mode loopback --passphrase-fd 3 \
        --quick-gen-key "PSAgent Sicherungsprobe <probe@example.org>" default default never 3<<<"$PASSPHRASE"
    gpg --batch --armor --export > /aus/public.asc
    gpg --batch --pinentry-mode loopback --passphrase-fd 3 --armor --export-secret-keys \
        > /aus/privat.asc 3<<<"$PASSPHRASE"'
install -m 644 "$work/public.asc" /etc/psagent/sicherung/public.asc
chgrp 999 /etc/psagent/sicherung/ssh_key && chmod 640 /etc/psagent/sicherung/ssh_key
chmod 755 /etc/psagent /etc/psagent/sicherung
install -d -m 750 -g 10001 /etc/psagent/certs
install -d -m 700 /var/lib/psagent/postgres
install -d -o 10001 -g 10001 -m 750 /var/lib/psagent/media /var/lib/psagent/kettenkopf
printf 'PSAGENT_IMAGE_TAG=%s\n' "$tag" >/etc/psagent/image.env
host=psagent.probe.ts.net
# Zwei Datenbankbenutzer wie im Betrieb (#169): Besitzer in db.env, App in psagent.env.
install -m 600 /dev/null /etc/psagent/db.env
printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -base64 32)" >/etc/psagent/db.env
cat >/etc/psagent/psagent.env <<EOF
POSTGRES_PASSWORD=$(openssl rand -base64 32)
DJANGO_SECRET_KEY=$(openssl rand -hex 32)
DJANGO_ALLOWED_HOSTS=$host
DJANGO_CSRF_TRUSTED_ORIGINS=https://$host
PSAGENT_WEBAUTHN_RP_ID=$host
PSAGENT_WEBAUTHN_ORIGINS=https://$host
PSAGENT_BASE_URL=https://$host
PSAGENT_CLUB_NAME=Beispielverein Sektion Probe
PSAGENT_MAIL_BACKEND=django.core.mail.backends.console.EmailBackend
WALG_SSH_PREFIX=ssh://$gateway/psagent
SSH_USERNAME=psagent
SSH_PORT=$port
PSAGENT_SFTP_FINGERABDRUCK=$fingerprint
EOF
chmod 600 /etc/psagent/psagent.env

step "1. PSAgent starten: migrieren als Besitzer, Rechte für psagent_app (#169)"
"${compose[@]}" up -d --wait db
"${compose[@]}" run --rm migrate >/dev/null
"$deploy/datenbankbenutzer.sh"
"$deploy/datenbankbenutzer.sh" # ein zweites Mal wie beim nächsten Update: ändert nichts
"${compose[@]}" up -d --wait app

step "1. DNS in den Containern wie im Betrieb (#194)"
# Docker schreibt den Nameserver aus compose.yaml als ExtServers in /etc/resolv.conf; ohne ihn
# stünde dort nach einem Neustart des Servers „NO EXTERNAL NAMESERVERS DEFINED“.
for service in db app; do
    "${compose[@]}" exec -T "$service" \
        grep -Eq '^(# ExtServers: \[100\.100\.100\.100\]|nameserver 100\.100\.100\.100)$' /etc/resolv.conf \
        || die "In $service fehlt der Nameserver 100.100.100.100 (compose.yaml, dns)."
done
"${compose[@]}" exec -T app getent ahosts db >/dev/null || die "Die App findet den Dienst db nicht."
# Den Host aus WALG_SSH_PREFIX (hier eine IP-Adresse) muss zustand.sh in beiden Containern auflösen;
# der übrige Zustand zählt hier nicht (auf dem Rechner der CI fehlt etwa SMART).
zustand="$("$deploy/zustand.sh" 2>&1)" || true
printf '%s\n' "$zustand"
grep -q '^Zustand: ' <<<"$zustand" || die "zustand.sh ist nicht bis zum Ende gelaufen."
if grep -F "nicht auflösen" <<<"$zustand"; then
    die "zustand.sh meldet fehlendes DNS in den Containern."
fi
# pg_stat_archiver und pg_ls_archive_statusdir() fragt zustand.sh als Besitzer psagent (#169).
if grep -F "WAL-Archiv: Zustand nicht lesbar" <<<"$zustand"; then
    die "zustand.sh kann den Zustand des WAL-Archivs nicht lesen (Benutzer psagent im Dienst db)."
fi
# Gegenprobe wie nach dem Neustart: Ohne Tailscale löst hier kein Container einen Namen außerhalb
# des Compose-Netzes auf; das muss zustand.sh für jeden Container melden.
ohne_dns="$work/etc-ohne-dns"
install -d -m 700 "$ohne_dns"
cp /etc/psagent/image.env "$ohne_dns/"
echo "WALG_SSH_PREFIX=ssh://ziel.invalid/psagent" >"$ohne_dns/psagent.env"
zustand="$(PSAGENT_ETC="$ohne_dns" "$deploy/zustand.sh" 2>&1)" || true
for service in db app; do
    grep -qF "$service: kann ziel.invalid nicht auflösen" <<<"$zustand" \
        || die "zustand.sh meldet fehlendes DNS in $service nicht."
done

step "1. Rechte wie im Betrieb: Zertifikate (root:10001) und Dateien eines älteren Images (#190)"
kennung="$("${compose[@]}" exec -T app id -u):$("${compose[@]}" exec -T app id -g)"
[[ "$kennung" == 10001:10001 ]] || die "Die App läuft als $kennung statt 10001:10001 (Dockerfile)."
# Wie zertifikate.md und mail-m365.md: Wurzeln 644, graph.pem root:10001 640; Ordner 750 (oben).
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 \
    -subj "/CN=PSAgent Sicherungsprobe CA" -keyout "$work/probe-ca.key" -out "$work/probe-ca.pem" 2>/dev/null
install -m 644 "$work/probe-ca.pem" /etc/psagent/certs/yubico-fido-ca.pem
install -m 644 "$work/probe-ca.pem" /etc/psagent/certs/tsa-ca.pem
install -o root -g 10001 -m 640 "$work/probe-ca.key" /etc/psagent/certs/graph.pem
"${compose[@]}" exec -T -e PSAGENT_YUBICO_FIDO_CA_PATH=/etc/psagent/certs/yubico-fido-ca.pem app \
    python manage.py shell -c 'from accounts.webauthn import yubico_fido_roots; assert len(yubico_fido_roots()) == 1' \
    </dev/null >/dev/null || die "Die App kann yubico-fido-ca.pem nicht lesen (Gruppe 10001?)."
"${compose[@]}" exec -T app cat /etc/psagent/certs/tsa-ca.pem /etc/psagent/certs/graph.pem >/dev/null \
    || die "Die App kann tsa-ca.pem oder graph.pem (root:10001, 640) nicht lesen."
if "${compose[@]}" exec -T -u 12345:12345 app cat /etc/psagent/certs/graph.pem >/dev/null 2>&1; then
    die "graph.pem ist für einen fremden Benutzer lesbar."
fi
rm -f /etc/psagent/certs/yubico-fido-ca.pem /etc/psagent/certs/tsa-ca.pem /etc/psagent/certs/graph.pem
# Das Image vor #190 legte Dateien mit Gruppe 999 an; sie gehören aber uid 10001 und bleiben nutzbar.
for dir in /var/lib/psagent/media /var/lib/psagent/kettenkopf; do
    install -d -o 10001 -g 999 -m 750 "$dir/altes-image"
    install -o 10001 -g 999 -m 640 /dev/null "$dir/altes-image/datei"
    # shellcheck disable=SC2016 # läuft im Container, $1 und $d gelten dort
    "${compose[@]}" exec -T app sh -c 'd="$1/altes-image"; echo neu >>"$d/datei" && cat "$d/datei" >/dev/null &&
        echo neu >"$d/neu" && rm "$d/neu" "$d/datei" && rmdir "$d"' _ "$dir" \
        || die "Dateien des älteren Images in $dir sind nicht les- und schreibbar."
done

step "1. Datenbankbenutzer der App (#169)"
# Die App ist psagent_app, sieht das Passwort des Besitzers nicht, und TRUNCATE, Trigger
# abschalten und Trigger löschen scheitern mit InsufficientPrivilege (datenbankrechte_pruefen).
rechte="$("$deploy/datenbankbenutzer.sh" --pruefen 2>&1)" || { printf '%s\n' "$rechte" >&2; die "datenbankbenutzer.sh --pruefen gescheitert."; }
printf '%s\n' "$rechte"
for line in "TRUNCATE auf core_chainlink verweigert" "Trigger abschalten auf core_chainlink verweigert" \
    "Trigger löschen auf core_chainlink verweigert"; do
    grep -qxF "  ok      $line" <<<"$rechte" || die "Nicht nachgewiesen: $line"
done
[[ "$(shell 'from django.db import connection
with connection.cursor() as c:
    c.execute("select current_user, current_setting(%s)", ["is_superuser"])
    print(*c.fetchone())')" == "psagent_app off" ]] || die "Die App ist nicht psagent_app ohne Superuser-Rechte."
# Gegenprobe: Mit dem Passwort aus psagent.env kommt niemand als Besitzer in die Datenbank.
if "${compose[@]}" exec -T app python -c 'import os, psycopg
psycopg.connect(host="db", dbname="psagent", user="psagent", password=os.environ["POSTGRES_PASSWORD"]).close()' \
    </dev/null >/dev/null 2>&1; then
    die "Die App kommt mit ihrem Passwort als Besitzer psagent in die Datenbank."
fi

step "1. Daten anlegen"
shell 'from inventory import services
services.create_product({"ei": "PROBE-1", "designation": "Sicherungsprobe"})
doc = services.store_document_file(b"%PDF-1.4 Sicherungsprobe", "probe.pdf", title="GAL Probe")
print(doc.file.name)' >"$work/gal"
gal="$(cat "$work/gal")"

step "1. Befehle der Timer als App-Benutzer (#169)"
# Wie psagent-befehl@.service über manage.sh. kettenkopf endet hier mit Fehler (kein
# Zeitstempeldienst, keine Mail), schreibt aber Kopf und Datei.
for command in "kettenkopf" "kette_pruefen" "loeschfristen" "erinnerungen" "notfallmappe"; do
    code=0
    "${manage[@]}" "$command" </dev/null >"$work/$command.log" 2>&1 || code=$?
    if grep -qiE "permission denied|InsufficientPrivilege|must be owner" "$work/$command.log" \
        || { ((code != 0)) && [[ "$command" != kettenkopf ]]; }; then
        cat "$work/$command.log" >&2
        die "manage.sh $command scheitert als App-Benutzer (Rückgabe $code)."
    fi
done
heads=(/var/lib/psagent/kettenkopf/*.txt)
[[ -f "${heads[0]}" ]] || die "kettenkopf hat keine Datei geschrieben."

step "2. Sicherung"
store="$target/psagent"
cp /etc/psagent/psagent.env "$work/psagent.env"
sed -i 's/^PSAGENT_SFTP_FINGERABDRUCK=.*/PSAGENT_SFTP_FINGERABDRUCK=SHA256:falsch/' /etc/psagent/psagent.env
output="$("$deploy/sicherung.sh" 2>&1)" && die "sicherung.sh lief trotz falschem Fingerabdruck."
grep -q "falscher Host-Schlüssel" <<<"$output" || die "Falscher Fingerabdruck nicht erkannt: $output"
[[ ! -e "$store/basebackups_005" ]] || die "Trotz falschem Fingerabdruck gesichert."
cp "$work/psagent.env" /etc/psagent/psagent.env
# Abnahme wie nach der Einrichtung auf Unraid. Ohne Port 22: Auf dem Rechner der CI läuft sshd.
PSAGENT_ABNAHME_GESPERRT="80 443 445" "$deploy/sftp-abnahme.sh" || die "sftp-abnahme.sh gescheitert."
[[ -z "$(find "$store" -mindepth 1 -print -quit)" ]] || die "Die Abnahme hat etwas zurückgelassen."
"$deploy/sicherung.sh"
ls "$store"/basebackups_005/*_backup_stop_sentinel.json >/dev/null || die "Keine Vollsicherung."
ls "$store"/dateien/dateien-*.tar.zst >/dev/null || die "Kein Datei-Archiv."
cmp "${heads[0]}" "$store/kettenkopf/$(basename "${heads[0]}")" || die "Kettenkopf nicht lesbar abgelegt."
# Alles außer den Kettenköpfen ist für den Schlüssel der Probe verschlüsselt.
docker run --rm -v "$store:/s:ro" "ghcr.io/verflix/psagent-db:$tag" bash -c '
    set -e
    for file in /s/dateien/*.zst /s/wal_005/*.zst /s/basebackups_005/*/tar_partitions/*.zst; do
        gpg --batch --list-packets "$file" 2>&1 | grep -q "pubkey enc packet" \
            || { echo "unverschlüsselt: $file" >&2; exit 1; }
    done' || die "Unverschlüsselte Datei in der Sicherung."

step "3. Daten nur im WAL, dann alles löschen"
shell 'from inventory import services
services.create_product({"ei": "PROBE-2", "designation": "nur im WAL"})'
head="$(shell 'from core import chain; h = chain.head(); print(f"{h.seq}:{h.hash}")')"
segment="$("${compose[@]}" exec -T -u postgres db psql -Atc 'select pg_walfile_name(pg_switch_wal())')"
for ((i = 0; ; i++)); do
    archived="$("${compose[@]}" exec -T -u postgres db psql -Atc 'select last_archived_wal from pg_stat_archiver')"
    [[ "$archived" > "$segment" || "$archived" == "$segment" ]] && break
    ((i < 60)) || die "WAL-Abschnitt $segment nicht archiviert (zuletzt: $archived)."
    sleep 2
done
wipe() {
    "${compose[@]}" down
    find /var/lib/psagent/postgres /var/lib/psagent/media /var/lib/psagent/kettenkopf \
        -mindepth 1 -delete
}
wipe

check_restored() {
    local count
    count="$(shell 'from inventory.models import Component
print(Component.objects.filter(ei__in=["PROBE-1", "PROBE-2"]).count())')"
    [[ "$count" == 2 ]] || die "Teile nach der Wiederherstellung: $count statt 2."
    "${compose[@]}" exec -T app test -f "/var/lib/psagent/media/$gal" || die "GAL-Datei fehlt."
}

step "4. Wiederherstellungsprobe"
wal_before="$(find "$store/wal_005" -type f | wc -l)"
WALG_PGP_KEY_PASSPHRASE="$passphrase" "$deploy/wiederherstellen.sh" --probe "$work/privat.asc" \
    --kopf "$head" || die "wiederherstellen.sh --probe endete mit $?."
check_restored
"${compose[@]}" exec -T -u postgres db psql -Atc 'select pg_switch_wal()' >/dev/null
sleep 5
wal_after="$(find "$store/wal_005" -type f | wc -l)"
[[ "$wal_after" == "$wal_before" ]] || die "Die Probe hat in die Sicherung geschrieben."
output="$("$deploy/sicherung.sh" 2>&1)"
grep -q Probebetrieb <<<"$output" || die "sicherung.sh läuft auf dem Probegerät."

step "5. Ernstfall"
wipe
rm /etc/psagent/sicherung/probe
WALG_PGP_KEY_PASSPHRASE="$passphrase" "$deploy/wiederherstellen.sh" --ernstfall "$work/privat.asc" \
    --kopf "$head" || die "wiederherstellen.sh --ernstfall endete mit $?."
check_restored
ls "$store"/wal_005/00000002.history* >/dev/null || die "Neue Zeitlinie nicht gesichert."
backups="$(find "$store/basebackups_005" -name '*_backup_stop_sentinel.json' | wc -l)"
[[ "$backups" -ge 2 ]] || die "Keine frische Vollsicherung nach dem Ernstfall ($backups)."

step "6. Altdaten übernehmen: Probelauf, Import, Import-Siegel (#223)"
"${compose[@]}" stop app
"${compose[@]}" exec -T -u postgres db psql -v ON_ERROR_STOP=1 -q \
    -c 'drop schema public cascade' -c 'create schema public' </dev/null
find /var/lib/psagent/media -mindepth 1 -delete
"${compose[@]}" run --rm migrate >/dev/null
"$deploy/datenbankbenutzer.sh"
"${compose[@]}" up -d --wait app
# Nur künstliche Daten aus dem Generator; danach wie Kopien, die ein Mensch auf den Server legt.
install -d -o 10001 -g 10001 -m 700 "$work/generator"
"${compose[@]}" run --rm -T -v "$work/generator:/generator" app \
    python manage.py legacy_testdb --out /generator/altdaten </dev/null >/dev/null
altdaten="$work/altdaten"
mv "$work/generator/altdaten" "$altdaten"
chown -R root:root "$altdaten" && chmod -R go= "$altdaten"
bestand() {
    shell 'from inventory.models import Part
from legacy.models import ImportSeal
print(Part.objects.count(), ImportSeal.objects.count())'
}
"$deploy/altdaten-import.sh" "$altdaten" --probelauf || die "Der Probelauf ist gescheitert."
[[ "$(bestand)" == "0 0" ]] || die "Der Probelauf hat etwas geschrieben: $(bestand)"
# Platte voll: Ohne Bericht darf nichts übernommen sein. Der Ordner liegt dafür auf einem kleinen
# Dateisystem, das bis zum Rand gefüllt ist.
voll="$work/voll"
mkdir "$voll" && mount -t tmpfs -o size=16m tmpfs "$voll"
cp -r "$altdaten" "$voll/altdaten"
dd if=/dev/zero of="$voll/rest" bs=4k 2>/dev/null || true
if output="$("$deploy/altdaten-import.sh" "$voll/altdaten" --import 2>&1)"; then
    die "Trotz voller Platte meldet der Import Erfolg."
fi
printf '%s\n' "$output"
grep -q "Datenbank ist unverändert" <<<"$output" || die "Volle Platte: falsche Meldung."
[[ "$(bestand)" == "0 0" ]] || die "Trotz voller Platte übernommen: $(bestand)"
umount "$voll"
"$deploy/altdaten-import.sh" "$altdaten" --import || die "Der Import ist gescheitert."
read -r teile siegel <<<"$(bestand)"
((teile > 0 && siegel == 1)) || die "Nach dem Import: $teile Teile, $siegel Import-Siegel."
[[ -n "$(find /var/lib/psagent/media -type f -user 10001 -print -quit)" ]] || die "GAL-Dateien fehlen."
berichte=("$altdaten"-probelauf-*.md "$altdaten"-import-*.md)
[[ ${#berichte[@]} == 2 && -s "${berichte[0]}" && -s "${berichte[1]}" ]] || die "Berichte fehlen."
grep -q "## Import-Siegel" "${berichte[1]}" || die "Der Bericht nennt das Import-Siegel nicht."
# Unverändert, aber noch nicht signiert: „nicht prüfbar“ (2) und kein Befund.
code=0
output="$("${manage[@]}" kette_pruefen </dev/null 2>&1)" || code=$?
if ((code != 2)) || ! grep -q "Import-Siegel: Noch nicht signiert" <<<"$output"; then
    printf '%s\n' "$output" >&2
    die "kette_pruefen nach dem Import: $code statt 2."
fi
if "$deploy/altdaten-import.sh" "$altdaten" --import; then die "Ein zweiter Import lief durch."; fi
[[ "$(bestand)" == "$teile $siegel" ]] || die "Der zweite Import hat etwas geändert."

step "7. Übungsinstanz: abbrechen, einrichten, zurücksetzen (#226)"
uebung="$deploy/uebung-zuruecksetzen.sh"
vorher="$(bestand)"
if "$uebung"; then die "Zurücksetzen lief ohne PSAGENT_TRAINING=1."; fi
echo "PSAGENT_TRAINING=1" >>/etc/psagent/psagent.env
if "$uebung"; then die "Zurücksetzen lief auf einer nicht markierten Datenbank."; fi
if "$uebung" --einrichten; then die "Eine Datenbank mit Daten wurde als Übung markiert."; fi
[[ "$(bestand)" == "$vorher" ]] || die "Ein abgebrochenes Zurücksetzen hat etwas geändert."
# Nur mit der Marke, ohne die Einstellung, prüft der letzte Schritt unten.
"${compose[@]}" stop app
"${compose[@]}" exec -T -u postgres db psql -v ON_ERROR_STOP=1 -q \
    -c 'drop schema public cascade' -c 'create schema public' </dev/null
find /var/lib/psagent/media -mindepth 1 -delete
# Die Zugänge gelten nur für diese Wegwerf-Datenbank; trotzdem nicht ins Protokoll.
"$uebung" --einrichten >"$work/uebung.txt" || die "Die Übungsinstanz ließ sich nicht einrichten."
[[ "$(grep -c ' Passwort ' "$work/uebung.txt")" == 3 ]] || die "Zugänge der Übungskonten fehlen."
vorher="$(bestand)"
[[ "$vorher" == *" 1" && "$vorher" != "0 "* ]] || die "Die Übung hat keinen Bestand: $vorher"
"$uebung" >/dev/null || die "Das Zurücksetzen ist gescheitert."
[[ "$(bestand)" == "$vorher" ]] || die "Nach dem Zurücksetzen: $(bestand) statt $vorher."
# Nichts verlässt das Gerät: keine Sicherung, kein WAL, kein Kettenkopf.
wal_before="$(find "$store/wal_005" -type f | wc -l)"
"${compose[@]}" exec -T -u postgres db psql -Atc 'select pg_switch_wal()' </dev/null >/dev/null
sleep 5
[[ "$(find "$store/wal_005" -type f | wc -l)" == "$wal_before" ]] || die "Die Übung schreibt in die Sicherung."
output="$("$deploy/sicherung.sh" 2>&1)"
grep -q "Übungsinstanz" <<<"$output" || die "sicherung.sh läuft auf der Übungsinstanz."
output="$("${manage[@]}" kettenkopf </dev/null 2>&1)"
grep -q "keine Zeugen-Mail" <<<"$output" || die "kettenkopf läuft auf der Übungsinstanz."
sed -i '/^PSAGENT_TRAINING=/d' /etc/psagent/psagent.env
if "$uebung"; then die "Zurücksetzen lief mit Marke, aber ohne PSAGENT_TRAINING=1."; fi
[[ "$(bestand)" == "$vorher" ]] || die "Ein abgebrochenes Zurücksetzen hat etwas geändert."

step "Probe bestanden"
