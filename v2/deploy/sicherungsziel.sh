#!/usr/bin/env bash
# Prüft, ob das SFTP-Ziel der Sicherung wirklich der Container auf Unraid ist (#177):
# Fingerabdruck des Host-Schlüssels gegen PSAGENT_SFTP_FINGERABDRUCK in psagent.env.
#
#     sudo ./sicherungsziel.sh
#
# WAL-G prüft den Host-Schlüssel nicht. Belegt auf Unraid ein anderer Prozess Port 822, während der
# Container steht, ginge die Sicherung dorthin: verschlüsselt, also nicht lesbar, aber für die echte
# Sicherung verloren. sicherung.sh ruft das vor jeder Sicherung auf, zustand.sh stündlich.
# Endet mit 0, wenn der Schlüssel passt, sonst mit 1 und dem Grund auf stderr.
set -euo pipefail

etc="${PSAGENT_ETC:-/etc/psagent}"

wert() { # Nur den einen Wert lesen; die Datei enthält Geheimnisse und wird nie ausgeführt.
    # Wie Docker Compose: der letzte Eintrag gilt, Anführungszeichen außen fallen weg.
    grep -E "^$1=" "$etc/psagent.env" 2>/dev/null | tail -n 1 | cut -d= -f2- \
        | sed -E "s/^\"(.*)\"$/\\1/; s/^'(.*)'$/\\1/" || true
}

praefix="$(wert WALG_SSH_PREFIX)"
port="$(wert SSH_PORT)"
erwartet="$(wert PSAGENT_SFTP_FINGERABDRUCK)"
host="${praefix#ssh://}"
host="${host%%/*}"

if [[ -z "$erwartet" ]]; then
    echo "SFTP-Ziel: PSAGENT_SFTP_FINGERABDRUCK fehlt in $etc/psagent.env (Ausgabe von sftp-einrichten.sh)." >&2
    exit 1
fi
if [[ -z "$host" || ! "$port" =~ ^[0-9]+$ ]]; then
    echo "SFTP-Ziel: WALG_SSH_PREFIX oder SSH_PORT in $etc/psagent.env fehlt oder ist ungültig." >&2
    exit 1
fi

schluessel="$(ssh-keyscan -T 10 -t ed25519 -p "$port" "$host" 2>/dev/null || true)"
if [[ -z "$schluessel" ]]; then
    echo "SFTP-Ziel nicht erreichbar ($host:$port): Unraid, Container psagent-sftp oder tailscale serve prüfen." >&2
    exit 1
fi
gefunden="$(ssh-keygen -l -f - <<<"$schluessel" 2>/dev/null | awk '{ print $2; exit }')"
if [[ "$gefunden" != "$erwartet" ]]; then
    echo "SFTP-Ziel $host:$port: falscher Host-Schlüssel (${gefunden:-unlesbar} statt $erwartet)." \
        "Möglicherweise ein untergeschobenes Ziel; docs/runbooks/sicherung.md." >&2
    exit 1
fi
echo "SFTP-Ziel $host:$port: Host-Schlüssel passt ($erwartet)."
