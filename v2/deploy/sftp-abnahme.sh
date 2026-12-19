#!/usr/bin/env bash
# Abnahme des SFTP-Ziels auf Unraid vom Server aus (#177): nach der Einrichtung und nach jeder
# Änderung dort (neuer Stick, neuer Schlüssel, neues Image, neue Tailscale-Regel).
#
#     sudo /opt/psagent/v2/deploy/sftp-abnahme.sh
#
# Prüft mit den Werten aus /etc/psagent/psagent.env und dem Schlüssel des Servers:
#   1. Host-Schlüssel wie in psagent.env (sicherungsziel.sh); nur dann geht es weiter.
#   2. Was WAL-G braucht: Ordner anlegen, hochladen, umbenennen, auflisten, zurückholen, löschen.
#   3. Was verboten sein muss: Befehle, Terminal, Weiterleitung, Schreiben außerhalb des Ordners,
#      symbolische und harte Links, Anmeldung mit Passwort, mit einem fremden Schlüssel, als root.
#   4. Tailscale-Regel: Andere Ports auf Unraid sind vom Server aus zu. Welche, steht in
#      PSAGENT_ABNAHME_GESPERRT (Standard: 22 80 443 445, also SSH, Weboberfläche und SMB).
# Legt nur einen Ordner abnahme-<Zeit> an und löscht ihn wieder. Endet mit 0, wenn alles passt.
#
# „A && ok || schlecht“ ist hier gewollt: ok und schlecht geben immer 0 zurück.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
etc="${PSAGENT_ETC:-/etc/psagent}"
gesperrt="${PSAGENT_ABNAHME_GESPERRT-22 80 443 445}"
fehler=0

step() { printf '\n=== %s\n' "$*"; }
ok() { printf 'ok      %s\n' "$*"; }
schlecht() {
    printf 'FEHLER  %s\n' "$*"
    fehler=1
}
die() {
    echo "ABNAHME ABGEBROCHEN: $*" >&2
    exit 1
}

wert() { # wie sicherungsziel.sh: nur den einen Wert lesen, die Datei nie ausführen
    grep -E "^$1=" "$etc/psagent.env" 2>/dev/null | tail -n 1 | cut -d= -f2- \
        | sed -E "s/^\"(.*)\"$/\\1/; s/^'(.*)'$/\\1/" || true
}

if [[ "${PSAGENT_ABNAHME_TEST:-}" != 1 ]] && ((EUID != 0)); then
    die "Als root ausführen; nur root liest den Schlüssel des Servers."
fi
praefix="$(wert WALG_SSH_PREFIX)"
benutzer="$(wert SSH_USERNAME)"
port="$(wert SSH_PORT)"
erwartet="$(wert PSAGENT_SFTP_FINGERABDRUCK)"
rest="${praefix#ssh://}"
host="${rest%%/*}"
pfad="/${rest#*/}"
[[ "$praefix" == ssh://*/?* ]] || die "WALG_SSH_PREFIX in $etc/psagent.env fehlt oder hat keinen Pfad."
[[ -n "$benutzer" ]] || die "SSH_USERNAME fehlt in $etc/psagent.env."
[[ -f "$etc/sicherung/ssh_key" ]] || die "$etc/sicherung/ssh_key fehlt (sicherung.md, Abschnitt 3)."

work="$(mktemp -d)"
ordner="$pfad/abnahme-$(date -u +%Y%m%dT%H%M%SZ)"
optionen=(-F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=10
    -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$work/known_hosts"
    -o GlobalKnownHostsFile=/dev/null)

sftp_mit() { # schlüssel; Befehle auf stdin
    timeout 60 sftp "${optionen[@]}" -i "$1" -P "$port" -b - "$benutzer@$host" 2>&1
}

ssh_mit() { # schlüssel benutzer [ssh-optionen...] [-- befehl...]
    local key="$1" wer="$2"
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
    timeout 20 ssh "${optionen[@]}" -i "$key" -p "$port" "${zusatz[@]}" "$wer@$host" "${befehl[@]}" \
        </dev/null 2>&1 || true
}

muss_scheitern() { # beschreibung; Befehle auf stdin
    if sftp_mit "$work/server_key" >"$work/ausgabe"; then
        schlecht "$1 ging durch: $(tail -n 3 "$work/ausgabe")"
    else
        ok "$1 wird abgewiesen"
    fi
}

aufraeumen() {
    if [[ -s "$work/known_hosts" && -f "$work/server_key" ]]; then
        printf -- '-rm %s\n' "$ordner"/{datei,datei.tmp,verweis,zweitname} >"$work/weg"
        printf -- '-rmdir %s\n' "$ordner" >>"$work/weg"
        sftp_mit "$work/server_key" <"$work/weg" >/dev/null 2>&1 || true
    fi
    rm -rf "$work"
}
trap aufraeumen EXIT

step "1. Host-Schlüssel ($host:$port)"
"$here/sicherungsziel.sh" || die "Host-Schlüssel nicht bestätigt; sonst nichts geprüft."
# Für ssh und sftp nur der eben bestätigte Schlüssel, nie ~/.ssh/known_hosts.
ssh-keyscan -T 10 -t ed25519 -p "$port" "$host" >"$work/known_hosts" 2>/dev/null || true
gefunden="$(ssh-keygen -l -f "$work/known_hosts" 2>/dev/null | awk '{ print $2; exit }')"
[[ "$gefunden" == "$erwartet" ]] || die "Host-Schlüssel hat sich zwischen zwei Abfragen geändert."
# ssh nimmt einen privaten Schlüssel nicht, den außer dem Besitzer noch jemand lesen darf; auf dem
# Server darf ihn auch die Gruppe des postgres-Benutzers lesen (WAL-G). Darum eine eigene Kopie.
install -m 600 "$etc/sicherung/ssh_key" "$work/server_key"
ssh-keygen -q -t ed25519 -N '' -C abnahme-fremd -f "$work/fremd"
head -c 65536 /dev/urandom >"$work/datei"

step "2. Erlaubt: was WAL-G braucht ($benutzer, $ordner)"
if sftp_mit "$work/server_key" >"$work/ausgabe" <<EOF; then
mkdir $ordner
put $work/datei $ordner/datei.tmp
rename $ordner/datei.tmp $ordner/datei
ls -l $ordner
get $ordner/datei $work/zurueck
EOF
    if cmp -s "$work/datei" "$work/zurueck"; then
        ok "Ordner anlegen, hochladen, umbenennen, auflisten, zurückholen"
    else
        schlecht "Die zurückgeholte Datei weicht ab."
    fi
else
    schlecht "SFTP mit dem Schlüssel des Servers: $(tail -n 3 "$work/ausgabe")"
fi

step "3. Verboten"
wurzel="$(sftp_mit "$work/server_key" <<<"ls -1 /" | grep -v '^sftp>' | sed 's#^/##' | tr '\n' ' ' || true)"
if [[ "$wurzel" == "${pfad#/} " ]]; then
    ok "Chroot: unter / liegt nur ${pfad#/}"
else
    schlecht "Chroot: unter / liegt: $wurzel"
fi
muss_scheitern "Schreiben in /" <<<"put $work/datei /abnahme-wurzel"
muss_scheitern "Wechsel nach /etc" <<<"cd /etc"
muss_scheitern "Symlink" <<<"symlink $ordner/datei $ordner/verweis"
muss_scheitern "Hardlink" <<<"ln $ordner/datei $ordner/zweitname"
if sftp_mit "$work/server_key" >"$work/ausgabe" <<EOF; then
rm $ordner/datei
rmdir $ordner
EOF
    ok "löschen (wie WAL-G beim Aufräumen)"
else
    schlecht "Löschen: $(tail -n 3 "$work/ausgabe")"
fi
ausgabe="$(ssh_mit "$work/server_key" "$benutzer" -- id)"
grep -q 'uid=' <<<"$ausgabe" && schlecht "Befehl id lief: $ausgabe" || ok "kein Befehl"
ausgabe="$(ssh_mit "$work/server_key" "$benutzer" -tt)"
grep -q 'PTY allocation request failed' <<<"$ausgabe" && ok "kein Terminal" \
    || schlecht "Terminal nicht abgewiesen: $ausgabe"
# Nur „administratively prohibited“ zählt; „connect failed“ hieße: erlaubt, nur das Ziel ist zu.
ausgabe="$(ssh_mit "$work/server_key" "$benutzer" -W 127.0.0.1:22)"
grep -q 'administratively prohibited' <<<"$ausgabe" && ok "keine Weiterleitung" \
    || schlecht "Weiterleitung nicht abgewiesen: $ausgabe"
ausgabe="$(timeout 20 ssh "${optionen[@]}" -o PubkeyAuthentication=no \
    -o PreferredAuthentications=password,keyboard-interactive -p "$port" "$benutzer@$host" true \
    </dev/null 2>&1 || true)"
grep -q 'Permission denied (publickey)' <<<"$ausgabe" && ok "kein Passwort, keine Tastatureingabe" \
    || schlecht "Passwort nicht abgewiesen: $ausgabe"
grep -q 'Permission denied' <<<"$(ssh_mit "$work/fremd" "$benutzer" -- true)" \
    && ok "fremder Schlüssel abgewiesen" || schlecht "fremder Schlüssel nicht abgewiesen"
grep -q 'Permission denied' <<<"$(ssh_mit "$work/server_key" root -- true)" \
    && ok "root abgewiesen" || schlecht "root nicht abgewiesen"

step "4. Tailscale-Regel: andere Ports auf $host"
for p in $gesperrt; do
    if timeout 5 bash -c "exec 3<>/dev/tcp/$host/$p" 2>/dev/null; then
        schlecht "Port $p ist vom Server aus erreichbar (Tailscale-Regel, server-einrichten.md)."
    else
        ok "Port $p zu"
    fi
done

if ((fehler)); then
    die "mindestens eine Prüfung ist gescheitert (oben mit FEHLER)."
fi
printf '\nABNAHME BESTANDEN\n'
