#!/usr/bin/env bash
# Wartet kurz nach dem Hochfahren, bis PSAgent bereit ist (#195). Läuft als `ExecStartPre=-` vor
# psagent-sicherung.service, psagent-zustand.service und psagent-befehl@.service. Mit
# Persistent=true holt systemd verpasste Läufe gleich nach dem Start nach, während die Container
# noch starten und Tailscale noch nicht verbunden ist. Ohne Warten gäbe das Fehlalarme (die nicht
# einmal ankommen), eine Sicherung erst in der nächsten Nacht und keinen Zeitstempel für den Tag.
#
#   - Gewartet wird nur, solange das System kürzer als 10 Minuten läuft. Im Betrieb geht es sofort
#     weiter, damit z. B. eine gestoppte App sofort gemeldet wird (monitoring.md, Abschnitt 4).
#   - Bereit ist PSAgent, wenn app und db gesund sind und sich der Host aus WALG_SSH_PREFIX auf dem
#     Server auflösen lässt. Dann ist Tailscale verbunden, und melden.sh erreicht Uptime Kuma.
#   - Höchstens 5 Minuten; danach läuft der Dienst trotzdem und meldet selbst, was fehlt.
#
# Endet immer mit 0. Einstellbar über `sudo systemctl edit <dienst>` (Standard in Klammern):
# PSAGENT_WARTEN_LAUFZEIT (600 s), PSAGENT_WARTEN_FRIST (300 s), PSAGENT_WARTEN_TAKT (5 s).
set -uo pipefail

etc="${PSAGENT_ETC:-/etc/psagent}"
uptime_file="${PSAGENT_UPTIME:-/proc/uptime}"
window="${PSAGENT_WARTEN_LAUFZEIT:-600}"
deadline="${PSAGENT_WARTEN_FRIST:-300}"
interval="${PSAGENT_WARTEN_TAKT:-5}"

uptime=""
[[ -r "$uptime_file" ]] && read -r uptime _ <"$uptime_file"
uptime="${uptime%%.*}"
# Unbekannte Laufzeit wie im Betrieb: lieber sofort melden als grundlos warten.
if [[ ! "$uptime" =~ ^[0-9]+$ ]] || ((uptime >= window)); then
    exit 0
fi

wert() { # wie sicherungsziel.sh: nur den einen Wert lesen, die Datei nie ausführen
    grep -E "^$1=" "$etc/psagent.env" 2>/dev/null | tail -n 1 | cut -d= -f2- \
        | sed -E "s/^\"(.*)\"$/\\1/; s/^'(.*)'$/\\1/" || true
}
unraid="$(wert WALG_SSH_PREFIX)"
unraid="${unraid#ssh://}"
unraid="${unraid%%/*}"

missing=()
ready() {
    missing=()
    local service health
    for service in app db; do
        health="$(docker inspect --format '{{.State.Health.Status}}' "psagent-$service-1" 2>/dev/null)" \
            || health="läuft nicht"
        [[ "$health" == healthy ]] || missing+=("$service: ${health:-läuft nicht}")
    done
    if [[ -n "$unraid" ]] && ! timeout 10 getent ahosts "$unraid" >/dev/null 2>&1; then
        missing+=("$unraid nicht auflösbar")
    fi
    ((${#missing[@]} == 0))
}

reasons() { printf '%s, ' "${missing[@]}" | sed 's/, $//'; }

if ready; then
    exit 0
fi
echo "warten.sh: Server läuft erst seit $uptime s, warte bis zu $deadline s ($(reasons))."
until ready; do
    if ((SECONDS >= deadline)); then
        echo "warten.sh: nach $SECONDS s nicht bereit ($(reasons)); der Dienst läuft trotzdem." >&2
        exit 0
    fi
    sleep "$interval"
done
echo "warten.sh: nach $SECONDS s bereit."
exit 0
