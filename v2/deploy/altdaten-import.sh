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

# Den Bericht schreibt der Befehl selbst, bevor er den Import abschließt. Ohne Bericht (z. B. Platte
# voll) ist deshalb nichts übernommen, egal, welchen Rückgabewert Docker meldet. Der Ordner dafür
# liegt daneben, damit das Verschieben am Ende keinen Platz mehr braucht.
out="$(mktemp -d "$(dirname "$folder")/.altdaten-bericht.XXXXXX")"
trap 'rmdir "$out" 2>/dev/null || true' EXIT
chgrp 10001 "$out"
chmod 770 "$out"

arguments=(legacy_import /altdaten --bericht /bericht/bericht.md)
if [[ "$mode" == --probelauf ]]; then
    arguments+=(--probelauf)
fi
code=0
"${compose[@]}" run --rm -T -v "$folder:/altdaten:ro" -v "$out:/bericht" app \
    python manage.py "${arguments[@]}" </dev/null >/dev/null || code=$?
# Ab hier fasst root an, was der Container hinterlassen hat. Erst den Ordner zurücknehmen, dann nur
# eine normale Datei annehmen: Einer Verknüpfung würden chmod und chown zu ihrem Ziel folgen.
chown "$(id -u):$(id -g)" "$out"
chmod 700 "$out"
if [[ -L "$out/bericht.md" || (-e "$out/bericht.md" && ! -f "$out/bericht.md") ]]; then
    die "$out/bericht.md ist keine normale Datei. Nicht weitermachen und nicht öffnen, erst klären." 3
fi
if [[ ! -e "$out/bericht.md" ]]; then
    die "Nichts übernommen, die Datenbank ist unverändert. Der Grund steht oben."
fi
chmod 600 "$out/bericht.md"
chown -h "${SUDO_UID:-$(id -u)}:${SUDO_GID:-$(id -g)}" "$out/bericht.md"
mv "$out/bericht.md" "$report"
echo "Bericht: $report"
if ((code != 0)) && [[ "$mode" == --import ]]; then
    die "Abgebrochen (Rückgabe $code), als der Bericht schon fertig war. Vermutlich sind die Altdaten \
übernommen. Zur Sicherheit noch einmal mit --import aufrufen, das kann nichts verdoppeln: Meldet \
PSAgent, dass die Datenbank schon Daten enthält, ist der Import fertig und dieser Bericht gilt." 3
fi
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
