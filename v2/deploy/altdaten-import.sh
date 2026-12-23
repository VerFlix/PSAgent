#!/usr/bin/env bash
# Altdaten auf dem Server übernehmen (#29, #223); erst Probelauf, dann Import:
#
#     sudo ./altdaten-import.sh <ordner> --probelauf
#     sudo ./altdaten-import.sh <ordner> --import
#
# <ordner> enthält nur Kopien von psa.db, ggf. psa_archiv.db und GAL/. Der Bericht landet neben dem
# Ordner und nennt keine Personen. Echte Altdaten übernimmt nur Felix, ohne Claude (CLAUDE.md).
#
# Warum nicht manage.sh: Das arbeitet im laufenden Container, und der sieht den Ordner nicht. Hier
# startet ein eigener Container, der den Ordner nur lesen kann und danach verschwindet. Damit der
# App-Benutzer (Gruppe 10001) die Kopien lesen darf, bekommt der Ordner diese Gruppe; für alle
# anderen ist er gesperrt.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
etc="${PSAGENT_ETC:-/etc/psagent}"
compose=(docker compose --project-directory "$here" --env-file "$etc/image.env")

die() {
    echo "altdaten-import.sh: $1" >&2
    exit "${2:-1}"
}

if [[ $# -ne 2 || ! "$2" =~ ^--(probelauf|import)$ ]]; then
    sed -n '4,5p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,4\}//' >&2
    exit 2
fi
[[ -d "$1" ]] || die "$1 ist kein Ordner."
folder="$(cd "$1" && pwd -P)"
mode="$2"

# Der Ordner bekommt gleich eine andere Gruppe. Liegt etwas anderes darin, ist es der falsche.
[[ -f "$folder/psa.db" ]] || die "In $folder fehlt psa.db."
while IFS= read -r -d '' path; do
    case "$(basename "$path")" in
        psa.db | psa_archiv.db | GAL) ;;
        *-journal | *-wal | *-shm)
            die "$path: Das Altsystem war beim Kopieren offen. Bitte schließen und neu kopieren."
            ;;
        *) die "$path gehört nicht hierher. Erlaubt sind nur psa.db, psa_archiv.db und GAL/." ;;
    esac
done < <(find "$folder" -mindepth 1 -maxdepth 1 -print0)
[[ -z "$(find "$folder" -type l -print -quit)" ]] || die "$folder enthält Verknüpfungen (Symlinks)."

umask 077
report="$folder-${mode#--}-$(date +%Y-%m-%d-%H%M%S).md"
[[ ! -e "$report" ]] || die "$report gibt es schon."

chgrp -R 10001 "$folder"
chmod -R u+rwX,g=rX,o= "$folder"

arguments=(legacy_import /altdaten)
if [[ "$mode" == --probelauf ]]; then
    arguments+=(--probelauf)
fi
if ! "${compose[@]}" run --rm -T -v "$folder:/altdaten:ro" app \
    python manage.py "${arguments[@]}" </dev/null >"$report"; then
    rm -f "$report"
    die "Nichts übernommen, die Datenbank ist unverändert. Der Grund steht oben."
fi
if [[ -n "${SUDO_UID:-}" ]]; then
    chown "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "$report"
fi
echo "Bericht: $report"
if [[ "$mode" == --probelauf ]]; then
    echo "Probelauf: nichts geschrieben. Bericht durchgehen, dann mit --import wiederholen."
    exit 0
fi
cat <<EOF
Die Altdaten sind übernommen. Jetzt, vor der ersten Buchung:
  1. Bericht durchgehen; das Import-Siegel auf der Startseite von PSAgent herunterladen, mit dem
     YubiKey signieren und wieder hochladen. Bis dahin endet kette_pruefen mit 2 (nicht prüfbar).
  2. Prüfen:  sudo $here/manage.sh kette_pruefen
  3. Sichern: sudo $here/sicherung.sh
  4. Kopien löschen, sie enthalten Personendaten: sudo rm -r '$folder'
EOF
