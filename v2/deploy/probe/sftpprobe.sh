#!/usr/bin/env bash
# Probe für das SFTP-Ziel auf Unraid (#177). Baut das Image aus deploy/unraid/sftp, startet es mit
# denselben Einstellungen wie auf Unraid und prüft, was erlaubt und was verboten sein muss. Läuft in
# der CI (Job „SFTP-Ziel (Probe)“) als root auf einem Rechner mit Docker und OpenSSH-Client:
#
#     sudo deploy/probe/sftpprobe.sh
#
# Mit PSAGENT_SFTP_IMAGE=<name> prüft sie ein fertiges Image, statt selbst zu bauen. Nur
# Wegwerf-Schlüssel und künstliche Dateien; nie auf dem Server oder auf Unraid ausführen.
#
# „A && ok || schlecht“ ist hier gewollt: ok und schlecht geben immer 0 zurück.
# shellcheck disable=SC2015
set -euo pipefail

deploy="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
image="${PSAGENT_SFTP_IMAGE:-psagent-sftp:probe}"
name=psagent-sftp-probe
port=822
uid=1004
gid=100
work="$(mktemp -d /var/tmp/psagent-sftpprobe.XXXXXX)"
fehler=0

# Startparameter aus der Unraid-Vorlage (deploy/unraid/sftp-einrichten.sh vorlage), so wie Unraid
# sie an docker run übergibt: ExtraParams und die beiden Pfade. So prüft die Probe genau das, was auf
# Unraid läuft. Warum welche Capability nötig ist, steht in sftp-einrichten.sh.
vorlage="$(bash "$deploy/unraid/sftp-einrichten.sh" vorlage)"
mapfile -t haertung < <(python3 -I -c '
import shlex, sys, xml.etree.ElementTree as ET
print("\n".join(shlex.split(ET.fromstring(sys.stdin.read()).findtext("ExtraParams"))))' <<<"$vorlage")
mapfile -t pfade < <(python3 -I -c '
import sys, xml.etree.ElementTree as ET
for c in ET.fromstring(sys.stdin.read()).findall("Config"):
    if c.get("Type") == "Path":
        print(c.get("Target"), c.get("Mode"))' <<<"$vorlage")

aufraeumen() {
    docker ps -aq --filter "name=^$name" | xargs -r docker rm -f >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap aufraeumen EXIT

step() { printf '\n=== %s\n' "$*"; }
ok() { printf 'ok      %s\n' "$*"; }
schlecht() {
    printf 'FEHLER  %s\n' "$*" >&2
    fehler=1
}
die() {
    echo "PROBE GESCHEITERT: $*" >&2
    exit 1
}

starten() { # name config share
    docker run -d --name "$1" "${haertung[@]}" \
        -v "$2:/config:ro" -v "$3:/srv/sftp/psagent:rw" "$image" >/dev/null
}

warten() {
    local i
    for ((i = 0; i < 30; i++)); do
        if ssh-keyscan -p "$port" -t ed25519 127.0.0.1 >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done
    docker logs "$name" >&2 || true
    die "Das SFTP-Ziel antwortet nicht."
}

optionen=(-o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=10
    -o UserKnownHostsFile="$work/client/known_hosts" -o StrictHostKeyChecking=yes)

sftp_mit() { # schlüssel benutzer; Befehle auf stdin
    sftp "${optionen[@]}" -i "$1" -P "$port" -b - "$2@127.0.0.1" 2>&1
}

ssh_mit() { # schlüssel benutzer [ssh-optionen...] [-- befehl...]
    local key="$1" user="$2"
    local -a zusatz=() befehl=()
    shift 2
    while (($#)); do
        if [[ "$1" == -- ]]; then
            shift
            befehl=("$@")
            break
        fi
        zusatz+=("$1")
        shift
    done
    timeout 20 ssh "${optionen[@]}" -i "$key" -p "$port" "${zusatz[@]}" "$user@127.0.0.1" "${befehl[@]}" \
        </dev/null 2>&1 || true
}

muss_scheitern() { # beschreibung; Befehle auf stdin
    if sftp_mit "$work/client/server" psagent >"$work/ausgabe"; then
        schlecht "$1 ging durch: $(tail -n 3 "$work/ausgabe")"
    else
        ok "$1 wird abgewiesen"
    fi
}

start_muss_scheitern() { # beschreibung erwartete-meldung config share
    local ausgabe status=0
    ausgabe="$(timeout 60 docker run --name "$name-start" "${haertung[@]}" \
        -v "$3:/config:ro" ${4:+-v "$4:/srv/sftp/psagent"} "$image" 2>&1)" || status=$?
    docker rm -f "$name-start" >/dev/null 2>&1 || true
    if ((status == 0 || status == 124)); then
        schlecht "$1: Der Container ist gestartet."
    elif ! grep -qF "$2" <<<"$ausgabe"; then
        schlecht "$1: Meldung fehlt: $2. Ausgabe: $ausgabe"
    else
        ok "$1: Start abgebrochen ($2)"
    fi
}

command -v docker >/dev/null || die "docker fehlt"
[[ "${pfade[*]}" == "/config ro /srv/sftp/psagent rw" ]] || die "Vorlage: unerwartete Pfade: ${pfade[*]}"
[[ " ${haertung[*]} " == *" -p 127.0.0.1:$port:2222 "* ]] || die "Vorlage: Port nicht 127.0.0.1:$port"
command -v sftp >/dev/null || die "OpenSSH-Client fehlt"
((EUID == 0)) || die "Als root ausführen (Besitzer der Testordner)."

step "1. Image"
if [[ -z "${PSAGENT_SFTP_IMAGE:-}" ]]; then
    docker build -q -t "$image" "$deploy/unraid/sftp" >/dev/null
fi
schluessel="$(docker run --rm --entrypoint sh "$image" -c 'ls /etc/ssh' | grep -c '^ssh_host_' || true)"
if [[ "$schluessel" == 0 ]]; then
    ok "keine Host-Schlüssel im Image"
else
    schlecht "Das Image enthält $schluessel Host-Schlüssel-Dateien (öffentliches Image)."
fi

step "2. Ordner und Wegwerf-Schlüssel wie auf Unraid"
install -d -m 700 "$work/config" "$work/client"
install -d -m 755 "$work/share"
install -d -o "$uid" -g "$gid" -m 700 "$work/share/psagent"
ssh-keygen -q -t ed25519 -N '' -C probe-host -f "$work/config/ssh_host_ed25519_key"
for key in server fremd probe abgelaufen; do
    ssh-keygen -q -t ed25519 -N '' -C "probe-$key" -f "$work/client/$key"
done
ssh-keygen -q -t rsa -b 3072 -N '' -C probe-rsa -f "$work/client/rsa"
# Zeilenenden wie aus einem Windows-Editor; der Probe-Schlüssel nur befristet.
{
    printf '%s\r\n' "$(cat "$work/client/server.pub")"
    printf '# Kommentarzeile\r\n\r\n'
    printf 'restrict,expiry-time="20991231" %s\r\n' "$(cat "$work/client/probe.pub")"
    printf 'restrict,expiry-time="20000101" %s\r\n' "$(cat "$work/client/abgelaufen.pub")"
} >"$work/config/authorized_keys"
chmod 600 "$work/config/"*
printf '[127.0.0.1]:%s %s\n' "$port" "$(cut -d' ' -f1,2 "$work/config/ssh_host_ed25519_key.pub")" \
    >"$work/client/known_hosts"
printf 'Probe, künstliche Datei\n' >"$work/datei"

step "3. Start und Netz"
starten "$name" "$work/config" "$work/share/psagent"
warten
ok "SFTP-Ziel antwortet, Host-Schlüssel wie abgelegt"
ports="$(docker port "$name")"
if [[ "$ports" == "2222/tcp -> 127.0.0.1:$port" ]]; then
    ok "Port nur auf 127.0.0.1:$port"
else
    schlecht "Port nicht nur auf 127.0.0.1: $ports"
fi
eigene_ip="$(hostname -I | awk '{ print $1 }')"
if [[ -n "$eigene_ip" ]] && timeout 5 bash -c "exec 3<>/dev/tcp/$eigene_ip/$port" 2>/dev/null; then
    schlecht "Port $port ist über $eigene_ip erreichbar."
else
    ok "über die eigene Adresse $eigene_ip nicht erreichbar"
fi

step "4. Wirksame Einstellungen (sshd -T)"
gateway="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}' "$name")"
wirksam="$(docker exec "$name" /usr/sbin/sshd -T -C "user=psagent,addr=$gateway,host=probe,laddr=127.0.0.1,lport=2222")"
for soll in "passwordauthentication no" "kbdinteractiveauthentication no" "permitrootlogin no" \
    "authenticationmethods publickey" "usepam no" "permittty no" "allowtcpforwarding no" \
    "allowagentforwarding no" "allowstreamlocalforwarding no" "x11forwarding no" "permittunnel no" \
    "permituserrc no" "chrootdirectory /srv/sftp" "forcecommand internal-sftp -u 077 -P symlink,hardlink" \
    "pubkeyacceptedalgorithms ssh-ed25519" "allowusers psagent@$gateway"; do
    if grep -qxF "$soll" <<<"$wirksam"; then
        ok "$soll"
    else
        schlecht "sshd -T zeigt nicht: $soll. Stattdessen: $(grep -i "^${soll%% *} " <<<"$wirksam" || echo fehlt)"
    fi
done

step "5. Erlaubt: SFTP mit dem Schlüssel des Servers"
if ausgabe="$(sftp_mit "$work/client/server" psagent <<EOF
pwd
mkdir wal_005
put $work/datei wal_005/abschnitt.tmp
rename wal_005/abschnitt.tmp wal_005/abschnitt
ls -1 wal_005
put $work/datei weg
rm weg
EOF
)"; then
    ok "hochladen, umbenennen, auflisten, löschen"
else
    schlecht "SFTP mit dem richtigen Schlüssel: $ausgabe"
fi
grep -q 'Remote working directory: /psagent$' <<<"$ausgabe" && ok "Start im Ordner /psagent" \
    || schlecht "Startordner nicht /psagent: $ausgabe"
datei="$work/share/psagent/wal_005/abschnitt"
if [[ "$(stat -c '%u:%g %a' "$datei" 2>/dev/null)" == "$uid:$gid 600" ]]; then
    ok "Datei auf dem Host: $uid:$gid, 600"
else
    schlecht "Datei auf dem Host: $(stat -c '%u:%g %a' "$datei" 2>&1)"
fi
if [[ "$(stat -c '%u:%g %a' "$work/share/psagent/wal_005")" == "$uid:$gid 700" ]]; then
    ok "Ordner auf dem Host: $uid:$gid, 700"
else
    schlecht "Ordner auf dem Host: $(stat -c '%u:%g %a' "$work/share/psagent/wal_005")"
fi
if sftp_mit "$work/client/probe" psagent <<<"pwd" >/dev/null; then
    ok "befristeter Probe-Schlüssel (expiry-time in der Zukunft) geht"
else
    schlecht "befristeter Probe-Schlüssel wird abgewiesen"
fi

step "6. Verboten: aus dem Ordner heraus, Links"
wurzel="$(sftp_mit "$work/client/server" psagent <<<"ls -1 /" | grep -v '^sftp>' | sed 's#^/##')"
if [[ "$wurzel" == psagent ]]; then
    ok "Chroot: unter / liegt nur psagent"
else
    schlecht "Chroot: unter / liegt: $wurzel"
fi
muss_scheitern "Wechsel nach /etc" <<<"cd /etc"
muss_scheitern "Schreiben in /" <<<"put $work/datei /neu"
muss_scheitern "Symlink" <<<"symlink wal_005/abschnitt verweis"
muss_scheitern "Hardlink" <<<"ln wal_005/abschnitt zweitname"

step "7. Verboten: Befehle, Terminal, Weiterleitung"
ausgabe="$(ssh_mit "$work/client/server" psagent -- id)"
grep -q 'uid=' <<<"$ausgabe" && schlecht "Befehl id lief: $ausgabe" || ok "kein Befehl"
ausgabe="$(ssh_mit "$work/client/server" psagent -tt)"
grep -q 'PTY allocation request failed' <<<"$ausgabe" && ok "kein Terminal" \
    || schlecht "Terminal nicht abgewiesen: $ausgabe"
ausgabe="$(ssh_mit "$work/client/server" psagent -W 127.0.0.1:2222)"
grep -qiE 'administratively prohibited|open failed' <<<"$ausgabe" && ok "keine Weiterleitung" \
    || schlecht "Weiterleitung nicht abgewiesen: $ausgabe"

step "8. Verboten: Anmeldung ohne den richtigen Schlüssel"
ausgabe="$(timeout 20 ssh "${optionen[@]}" -o PubkeyAuthentication=no \
    -o PreferredAuthentications=password,keyboard-interactive -p "$port" psagent@127.0.0.1 true \
    </dev/null 2>&1 || true)"
grep -q 'Permission denied (publickey)' <<<"$ausgabe" && ok "kein Passwort, keine Tastatureingabe" \
    || schlecht "Passwort nicht abgewiesen: $ausgabe"
for key in fremd abgelaufen rsa; do
    grep -q 'Permission denied' <<<"$(ssh_mit "$work/client/$key" psagent -- true)" \
        && ok "Schlüssel $key abgewiesen" || schlecht "Schlüssel $key nicht abgewiesen"
done
grep -q 'Permission denied' <<<"$(ssh_mit "$work/client/server" root -- true)" \
    && ok "root abgewiesen" || schlecht "root nicht abgewiesen"
ip="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$name")"
ausgabe="$(timeout 30 docker run --rm --entrypoint ssh -v "$work/client:/k:ro" "$image" \
    -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    -i /k/server -p 2222 "psagent@$ip" true 2>&1 || true)"
grep -q 'Permission denied' <<<"$ausgabe" && ok "anderer Container mit richtigem Schlüssel abgewiesen" \
    || schlecht "anderer Container nicht abgewiesen: $ausgabe"

step "9. Protokoll und Neustart"
# Erst einlesen: Mit pipefail meldete `docker logs | grep -q` einen Fehler, wenn grep früh endet.
protokoll="$(docker logs "$name" 2>&1)"
if grep -q 'Accepted publickey for psagent' <<<"$protokoll"; then
    ok "Anmeldung im Protokoll"
else
    schlecht "Im Protokoll fehlt: Accepted publickey for psagent. Letzte Zeilen: $(tail -n 15 <<<"$protokoll")"
fi
docker restart "$name" >/dev/null
warten
nachher="$(sftp_mit "$work/client/server" psagent <<<"ls -1 wal_005" || true)"
if grep -q abschnitt <<<"$nachher"; then
    ok "nach Neustart gleicher Host-Schlüssel, Daten noch da"
else
    schlecht "nach Neustart"
fi
docker rm -f "$name" >/dev/null

step "10. Start bricht ab, statt unsicher zu starten"
start_muss_scheitern "ohne Ordner der Sicherung" "nicht eingehängt" "$work/config" ""
install -d -m 700 "$work/root-eigen"
start_muss_scheitern "Ordner gehört root" "gehört" "$work/config" "$work/root-eigen"
install -d -o "$uid" -g "$gid" -m 770 "$work/gruppe"
start_muss_scheitern "Ordner für die Gruppe beschreibbar" "beschreibbar" "$work/config" "$work/gruppe"
falsch() { # name; Inhalt von authorized_keys auf stdin
    install -d -m 700 "$work/$1"
    cp "$work/config/ssh_host_ed25519_key" "$work/$1/"
    cat >"$work/$1/authorized_keys"
    chmod 600 "$work/$1/"*
}
falsch ohne-schluessel </dev/null
rm "$work/ohne-schluessel/authorized_keys"
start_muss_scheitern "ohne authorized_keys" "authorized_keys" "$work/ohne-schluessel" "$work/share/psagent"
falsch leer <<<"# nur ein Kommentar"
start_muss_scheitern "authorized_keys ohne Schlüssel" "keinen Schlüssel" "$work/leer" "$work/share/psagent"
falsch rsa <"$work/client/rsa.pub"
start_muss_scheitern "RSA-Schlüssel" "ssh-ed25519" "$work/rsa" "$work/share/psagent"
falsch befehl <<<"command=\"/bin/sh\" $(cat "$work/client/server.pub")"
start_muss_scheitern "Schlüssel mit eigenen Optionen" "ssh-ed25519" "$work/befehl" "$work/share/psagent"
install -d -m 700 "$work/ohne-host"
cp "$work/config/authorized_keys" "$work/ohne-host/"
start_muss_scheitern "ohne Host-Schlüssel" "Host-Schlüssel" "$work/ohne-host" "$work/share/psagent"

if ((fehler)); then
    die "mindestens eine Prüfung ist gescheitert (oben mit FEHLER)."
fi
printf '\nPROBE BESTANDEN\n'
