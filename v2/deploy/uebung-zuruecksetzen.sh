#!/usr/bin/env bash
# Übungsinstanz zurücksetzen (#226): löscht ALLE Daten und füllt sie neu mit erfundenen.
#
#     sudo ./uebung-zuruecksetzen.sh               zurücksetzen
#     sudo ./uebung-zuruecksetzen.sh --einrichten  beim ersten Mal: leere Datenbank markieren, füllen
#
# Auf der echten Instanz bricht es ab, bevor es etwas ändert. Verlangt werden zwei Merkmale:
# PSAGENT_TRAINING=1 in psagent.env und eine als Übung markierte Datenbank. Die Marke gibt es nur
# für eine leere Datenbank. Beides prüft manage.py uebung_zuruecksetzen noch einmal selbst, in
# derselben Transaktion, in der es löscht.
#
# Ablauf: prüfen, App anhalten, leeren und migrieren (als Besitzer, Dienst migrate), Rechte der App
# setzen, künstliche Altdaten erzeugen, mit altdaten-import.sh übernehmen (Probelauf und Import wie
# bei den echten, #29), Übungskonten anlegen, App starten. Die Zugänge stehen nur in der Ausgabe.
# Bricht ein Schritt ab, den Aufruf wiederholen: Die Marke bleibt erhalten.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
etc="${PSAGENT_ETC:-/etc/psagent}"
var="${PSAGENT_VAR:-/var/lib/psagent}"
work="$var/uebung"
compose=(docker compose --project-directory "$here" --env-file "$etc/image.env")
owner=("${compose[@]}" run --rm -T)

die() {
    echo "uebung-zuruecksetzen.sh: $1" >&2
    exit 1
}

mode="${1:-}"
if [[ $# -gt 1 || ! "$mode" =~ ^(|--einrichten)$ ]]; then
    sed -n '4,5p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,4\}//' >&2
    exit 2
fi
"$here/uebung.sh" || die "Abgebrochen, nichts geändert: PSAGENT_TRAINING=1 fehlt in $etc/psagent.env."

"${compose[@]}" up -d --wait db
if [[ "$mode" == --einrichten ]]; then
    "${owner[@]}" migrate python manage.py uebung_markieren </dev/null \
        || die "Abgebrochen, nichts geändert."
fi
"${owner[@]}" migrate python manage.py uebung_zuruecksetzen --pruefen </dev/null \
    || die "Abgebrochen, nichts geändert."

echo "1/5 App anhalten und alle Übungsdaten löschen"
trap 'echo "Nicht fertig; die App steht. Ursache beheben und den Aufruf wiederholen." >&2' ERR
"${compose[@]}" stop app
"${owner[@]}" -v "$var/media:/var/lib/psagent/media" -e PSAGENT_MEDIA_ROOT=/var/lib/psagent/media \
    migrate python manage.py uebung_zuruecksetzen </dev/null
"$here/datenbankbenutzer.sh"

echo "2/5 Künstliche Altdaten erzeugen"
# Nur der eigene Arbeitsordner; darin liegen Testdaten und Berichte des vorigen Laufs.
rm -rf -- "$work"
install -d -m 700 "$work"
install -d -m 700 -o 10001 -g 10001 "$work/altdaten"
"${compose[@]}" run --rm -T -v "$work/altdaten:/altdaten" app \
    python manage.py legacy_testdb --uebung --stichtag "$(date +%F)" --out /altdaten </dev/null

echo "3/5 Altdaten übernehmen: Probelauf, dann Import (wie bei den echten, #29)"
chown -R "$(id -u):$(id -g)" "$work/altdaten"
"$here/altdaten-import.sh" "$work/altdaten" --probelauf
"$here/altdaten-import.sh" "$work/altdaten" --import >/dev/null
rm -rf -- "$work/altdaten"
echo "Import fertig. Berichte: $work"

echo "4/5 Übungskonten"
"${compose[@]}" run --rm -T app python manage.py uebung_konten </dev/null

echo "5/5 App starten"
"${compose[@]}" up -d --wait app
trap - ERR
echo "Die Übungsinstanz ist bereit."
