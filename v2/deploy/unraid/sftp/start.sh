#!/bin/bash
# Start des SFTP-Ziels im Container (#177). Prüft zuerst und bricht ab, statt unsicher zu starten:
#
# - /srv/sftp/psagent muss eingehängt sein (sonst landete die Sicherung im Container), uid 1004
#   gehören und darf für Gruppe und andere nicht beschreibbar sein.
# - /config muss den ed25519-Host-Schlüssel und authorized_keys enthalten. Erlaubt sind nur
#   ed25519-Schlüssel, ohne Optionen oder mit „restrict“ und optional „expiry-time=…“ (Probe).
#   Jede Zeile bekommt „restrict“. Zeilenenden aus Windows (CR) werden entfernt.
# - Angemeldet werden darf nur vom Gateway des Docker-Netzes (veröffentlichter Port).
#
# Danach läuft sshd im Vordergrund und schreibt sein Protokoll nach stderr (docker logs).
set -euo pipefail

config=/config
ordner=/srv/sftp/psagent
lauf=/run/psagent-sftp
benutzer=psagent
uid=1004

fehler() {
    echo "psagent-sftp: $1" >&2
    exit 1
}

# 1. Ordner der Sicherung
if ! awk -v ziel="$ordner" '$5 == ziel { gefunden = 1 } END { exit !gefunden }' /proc/self/mountinfo; then
    fehler "$ordner ist nicht eingehängt. Ohne Mount landete die Sicherung im Container; Pfad in der Vorlage prüfen."
fi
besitzer="$(stat -c %u "$ordner")"
modus="$(stat -c %a "$ordner")"
if [[ "$besitzer" != "$uid" ]]; then
    fehler "$ordner gehört uid $besitzer, nicht $benutzer ($uid). Auf Unraid: chown $uid:100 und chmod 700."
fi
if ((8#$modus & 8#022)); then
    fehler "$ordner ist für Gruppe oder andere beschreibbar (Modus $modus). Auf Unraid: chmod 700."
fi

# 2. Schlüssel
install -d -m 755 "$lauf" /run/sshd
[[ -f "$config/ssh_host_ed25519_key" ]] \
    || fehler "Host-Schlüssel fehlt: $config/ssh_host_ed25519_key (Einrichtungsskript)."
install -m 600 "$config/ssh_host_ed25519_key" "$lauf/ssh_host_ed25519_key"
fingerabdruck="$(ssh-keygen -l -f "$lauf/ssh_host_ed25519_key" 2>/dev/null)" \
    || fehler "Host-Schlüssel ist nicht lesbar: $config/ssh_host_ed25519_key."
[[ "$fingerabdruck" == *"(ED25519)" ]] || fehler "Host-Schlüssel ist kein ed25519-Schlüssel."

[[ -f "$config/authorized_keys" ]] || fehler "$config/authorized_keys fehlt (Schlüssel des Servers)."
schluessel='ssh-ed25519 [A-Za-z0-9+/]+={0,2}( .*)?'
erlaubt=0
nummer=0
: >"$lauf/authorized_keys.neu"
while IFS= read -r zeile || [[ -n "$zeile" ]]; do
    nummer=$((nummer + 1))
    zeile="${zeile%$'\r'}"
    if [[ -z "${zeile//[[:space:]]/}" || "$zeile" == \#* ]]; then
        continue
    fi
    if [[ "$zeile" =~ ^$schluessel$ ]]; then
        zeile="restrict $zeile"
    elif [[ ! "$zeile" =~ ^restrict(,expiry-time=\"[0-9]{8}([0-9]{4}([0-9]{2})?)?\")?\ $schluessel$ ]]; then
        fehler "authorized_keys, Zeile $nummer: Erlaubt sind nur ssh-ed25519-Schlüssel, ohne Optionen oder mit restrict[,expiry-time=\"JJJJMMTT\"]."
    fi
    printf '%s\n' "$zeile" >>"$lauf/authorized_keys.neu"
    erlaubt=$((erlaubt + 1))
done <"$config/authorized_keys"
((erlaubt > 0)) || fehler "$config/authorized_keys enthält keinen Schlüssel."
ssh-keygen -l -f "$lauf/authorized_keys.neu" >/dev/null 2>&1 \
    || fehler "authorized_keys enthält einen ungültigen Schlüssel."
chmod 644 "$lauf/authorized_keys.neu"
mv "$lauf/authorized_keys.neu" "$lauf/authorized_keys"

# 3. Nur vom Gateway (Standardroute des Containers)
hex="$(awk '$2 == "00000000" { print $3; exit }' /proc/net/route)"
[[ "$hex" =~ ^[0-9A-Fa-f]{8}$ ]] || fehler "Keine Standardroute; der Container braucht ein Bridge-Netz."
gateway="$((16#${hex:6:2})).$((16#${hex:4:2})).$((16#${hex:2:2})).$((16#${hex:0:2}))"
printf 'AllowUsers %s@%s\n' "$benutzer" "$gateway" >"$lauf/zugang.conf"
chmod 644 "$lauf/zugang.conf"

# 4. Prüfen und starten
/usr/sbin/sshd -t -f /etc/ssh/sshd_config || fehler "sshd -t meldet einen Fehler in der Konfiguration."
echo "psagent-sftp: Host-Schlüssel $fingerabdruck"
echo "psagent-sftp: $erlaubt Schlüssel, Anmeldung nur von $gateway"
exec /usr/sbin/sshd -D -e -f /etc/ssh/sshd_config
