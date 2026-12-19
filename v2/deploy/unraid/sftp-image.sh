#!/usr/bin/env bash
# Hilfen für die Veröffentlichung des SFTP-Images (#177), aufgerufen vom Workflow sftp-image.yml:
#
#   sftp-image.sh pakete IMAGE                  Stand der Konfiguration und Paketliste des Images
#   sftp-image.sh vergleich ALT NEU             Unterschiede zweier Listen; Rückgabe 0 gleich, 1 anders
#   sftp-image.sh hinweis ALT NEU TAG DIGEST    Text für das Issue an Felix (Markdown)
#
# Veröffentlicht wird nur, wenn sich Pakete oder Konfiguration geändert haben. Sonst sähe Unraid jede
# Woche ein „Update“ ohne neuen Inhalt, denn jeder Neubau erzeugt einen anderen Digest.
#
# Backticks in einfachen Anführungszeichen sind hier Markdown, keine Befehle.
# shellcheck disable=SC2016
set -euo pipefail

# Pakete, deren Änderung das Update dringend macht (Angriffsfläche vor der Anmeldung, Kryptografie,
# C-Bibliothek). Ziel: innerhalb von 48 Stunden auf Unraid.
dringend_muster='^(openssh-[a-z-]+|libssl[0-9a-z.-]*|openssl[a-z-]*|libc6|libc-bin|zlib1g|libcrypt1|libgssapi[a-z0-9-]*|libkrb5[a-z0-9-]*|libk5crypto[0-9a-z-]*|libaudit[0-9a-z-]*|libselinux1|libwrap0) '

pakete() {
    local image="$1" stand
    stand="$(docker image inspect -f '{{ index .Config.Labels "org.psagent.sftp.stand" }}' "$image")"
    printf 'stand %s\n' "${stand:-unbekannt}"
    docker run --rm --network none --entrypoint dpkg-query "$image" -W -f '${Package} ${Version}\n' \
        | LC_ALL=C sort
}

unterschiede() { # alt neu → Zeilen „- paket version“ und „+ paket version“
    LC_ALL=C comm -23 <(LC_ALL=C sort "$1") <(LC_ALL=C sort "$2") | sed 's/^/- /'
    LC_ALL=C comm -13 <(LC_ALL=C sort "$1") <(LC_ALL=C sort "$2") | sed 's/^/+ /'
}

vergleich() {
    local text
    text="$(unterschiede "$1" "$2")"
    if [[ -z "$text" ]]; then
        return 0
    fi
    printf '%s\n' "$text"
    return 1
}

hinweis() {
    local alt="$1" neu="$2" tag="$3" digest="$4" text dringend
    text="$(unterschiede "$alt" "$neu")"
    dringend="$(sed -E 's/^[-+] //' <<<"$text" | grep -E "$dringend_muster" | cut -d' ' -f1 | LC_ALL=C sort -u | paste -sd, - || true)"
    printf '## Neues SFTP-Image `%s`\n\n' "$tag"
    if [[ ! -s "$alt" ]]; then
        printf 'Das ist das **erste** veröffentlichte Image. Einmal das Paket öffentlich stellen: GitHub → '
        printf 'Packages → `psagent-sftp` → Package settings → Change visibility → Public. Sonst kann '
        printf 'Unraid es nicht holen.\n\n'
    elif [[ -n "$dringend" ]]; then
        printf '**Dringend:** Sicherheitsrelevante Pakete haben sich geändert (%s). ' "${dringend//,/, }"
        printf 'Bitte innerhalb von 48 Stunden auf Unraid aktualisieren.\n\n'
    else
        printf 'Kein sicherheitsrelevantes Paket betroffen. Aktualisieren, wenn es passt, spätestens in zwei Wochen.\n\n'
    fi
    if grep -q '^[-+] stand ' <<<"$text"; then
        printf 'Auch die Konfiguration im Repo hat sich geändert (`v2/deploy/unraid/sftp/`).\n\n'
    fi
    printf 'Digest: `%s`\n\n' "$digest"
    printf '**Auf Unraid:** Docker → `psagent-sftp` → „Update“ (bzw. „apply update“) und bestätigen. '
    printf 'Danach auf dem Server `sudo /opt/psagent/v2/deploy/sftp-abnahme.sh` (endet mit „ABNAHME '
    printf 'BESTANDEN“) und prüfen, dass die Sicherung weiterläuft (Monitor „Sicherung“ und „Zustand“).\n\n'
    printf '**Zurück:** Docker → `psagent-sftp` → Edit → im Feld Repository `:stable` durch den Tag aus '
    printf 'dem vorigen Hinweis ersetzen → Apply. Alle Tags stehen in diesem Issue.\n\n'
    printf '<details><summary>Geänderte Pakete</summary>\n\n```diff\n%s\n```\n\n</details>\n' "$text"
}

case "${1:-}" in
    pakete) pakete "$2" ;;
    vergleich) vergleich "$2" "$3" ;;
    hinweis) hinweis "$2" "$3" "$4" "$5" ;;
    *)
        echo "Aufruf: sftp-image.sh pakete IMAGE | vergleich ALT NEU | hinweis ALT NEU TAG DIGEST" >&2
        exit 2
        ;;
esac
