#!/usr/bin/env bash
# Ist das hier die Übungsinstanz (#226)? Rückgabe 0 bei PSAGENT_TRAINING=1 in psagent.env, sonst 1.
# Aufgerufen von sicherung.sh, melden.sh, wiederherstellen.sh und uebung-zuruecksetzen.sh.
set -euo pipefail

etc="${PSAGENT_ETC:-/etc/psagent}"

# Nur den einen Wert lesen, die Datei nie ausführen. Schreibweisen wie Docker Compose (Leerzeichen,
# Kommentar, Anführungszeichen, export): Sonst liefe die App als Übung, und die Skripte hielten sie
# für echt.
name='^[[:space:]]*(export[[:space:]]+)?PSAGENT_TRAINING[[:space:]]*[=:]'
wert="$(grep -E "$name" "$etc/psagent.env" 2>/dev/null | tail -n 1 | sed -E \
    -e "s/$name//; s/[[:space:]]+#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//" \
    -e "s/^\"(.*)\"$/\1/; s/^'(.*)'$/\1/" || true)"

[[ "$wert" == 1 ]]
