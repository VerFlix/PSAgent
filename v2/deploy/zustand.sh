#!/usr/bin/env bash
# Stündlicher Zustand des Servers für das Monitoring (#24), gestartet von psagent-zustand.timer:
#
#   - App und Datenbank melden sich gesund (Healthcheck in compose.yaml)
#   - das WAL-Archiv nach Unraid läuft: letzter Versuch nicht gescheitert, kein Rückstau
#   - auf /var/lib/psagent ist genug Platz frei
#   - die SSD meldet sich gesund (SMART-Gesamturteil, keine neu zugewiesenen oder schwebenden
#     Sektoren); viele SSDs melden ihre Abnutzung nicht, darum zählen diese Werte
#   - db und app lösen den Namen von Unraid auf (#194): ohne Nameserver im Container scheitert das
#     WAL-Archiv, obwohl beide gesund sind
#   - das SFTP-Ziel auf Unraid ist erreichbar und hat den erwarteten Host-Schlüssel
#     (sicherungsziel.sh); die WAL-Abschnitte gehen laufend raus, ohne diese Prüfung
#
#     sudo ./zustand.sh
#
# Endet mit 1, wenn etwas nicht stimmt; die Gründe stehen im Journal. Die Meldung an Uptime Kuma
# macht melden.sh (ExecStopPost im Timer-Dienst).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
etc="${PSAGENT_ETC:-/etc/psagent}"
var="${PSAGENT_VAR:-/var/lib/psagent}"
min_free="${PSAGENT_MIN_FREI_PROZENT:-15}"
max_waiting="${PSAGENT_MAX_WAL_WARTEND:-10}"
compose=(docker compose --project-directory "$here" --env-file "$etc/image.env")

wert() { # wie sicherungsziel.sh: nur den einen Wert lesen, die Datei nie ausführen
    grep -E "^$1=" "$etc/psagent.env" 2>/dev/null | tail -n 1 | cut -d= -f2- \
        | sed -E "s/^\"(.*)\"$/\\1/; s/^'(.*)'$/\\1/" || true
}

problems=()
healthy=()

for service in app db; do
    health="$(docker inspect --format '{{.State.Health.Status}}' "psagent-$service-1" 2>/dev/null)" \
        || health="läuft nicht"
    if [[ "$health" == healthy ]]; then
        healthy+=("$service")
    else
        problems+=("$service: $health")
    fi
done

if [[ ! " ${problems[*]} " =~ " db: " ]]; then
    # Gescheitert ist das Archiv, wenn der letzte Fehlversuch nach dem letzten Erfolg liegt.
    archive="$("${compose[@]}" exec -T -u postgres db psql -Atc "
        select coalesce(last_failed_time > coalesce(last_archived_time, 'epoch'), false),
               (select count(*) from pg_ls_archive_statusdir() where name like '%.ready')
        from pg_stat_archiver" </dev/null)" || archive=""
    if [[ "$archive" =~ ^([tf])\|([0-9]+)$ ]]; then
        [[ "${BASH_REMATCH[1]}" == t ]] && problems+=("WAL-Archiv: letzter Versuch gescheitert")
        ((BASH_REMATCH[2] <= max_waiting)) \
            || problems+=("WAL-Archiv: ${BASH_REMATCH[2]} Abschnitte warten auf Unraid")
    else
        problems+=("WAL-Archiv: Zustand nicht lesbar")
    fi
fi

# DNS in den Containern (#194). getent ahosts statt hosts: hosts fragte bei einer IP-Adresse
# rückwärts und scheiterte ohne Eintrag; ahosts nimmt eine IP-Adresse ohne DNS an.
unraid="$(wert WALG_SSH_PREFIX)"
unraid="${unraid#ssh://}"
unraid="${unraid%%/*}"
if [[ -n "$unraid" ]]; then
    for service in "${healthy[@]}"; do
        timeout 30 "${compose[@]}" exec -T "$service" getent ahosts "$unraid" </dev/null >/dev/null 2>&1 \
            || problems+=("$service: kann $unraid nicht auflösen (DNS im Container; monitoring.md, Abschnitt 5)")
    done
fi

used="$(df --output=pcent "$var" 2>/dev/null | tail -n 1 | tr -dc '0-9')" || used=""
if [[ -z "$used" ]]; then
    problems+=("Platte: Belegung von $var nicht lesbar")
elif ((100 - used < min_free)); then
    problems+=("Platte: nur noch $((100 - used)) % frei auf $var")
fi

if ! command -v smartctl >/dev/null; then
    problems+=("SMART: smartctl fehlt (apt install smartmontools)")
else
    disks="$(smartctl --scan 2>/dev/null)" || disks=""
    [[ -n "$disks" ]] || problems+=("SMART: kein Laufwerk gefunden")
    while read -r disk _ type _; do
        [[ -n "$disk" ]] || continue
        # Der Rückgabewert von smartctl setzt Bits schon für alte Einträge im Fehlerprotokoll;
        # es zählt nur das ausgegebene Gesamturteil.
        verdict="$({ smartctl -H -d "$type" "$disk" 2>/dev/null || true; } \
            | grep -E 'overall-health|Health Status')" || verdict=""
        [[ "$verdict" =~ PASSED|OK ]] || problems+=("SMART $disk: ${verdict:-kein Gesamturteil}")
        while read -r name raw; do
            [[ "$raw" == 0 ]] || problems+=("SMART $disk: $name $raw")
        done < <(smartctl -A -d "$type" "$disk" 2>/dev/null | awk '
            $2 ~ /^(Reallocated_Sector_Ct|Current_Pending_Sector|Offline_Uncorrectable)$/ { print $2, $10 }')
    done <<<"$disks"
fi

ziel="$("$here/sicherungsziel.sh" 2>&1 >/dev/null)" || problems+=("${ziel:-SFTP-Ziel: Prüfung gescheitert}")

if ((${#problems[@]})); then
    printf 'Zustand: %s\n' "${problems[@]}" >&2
    exit 1
fi
echo "Zustand: alles in Ordnung."
