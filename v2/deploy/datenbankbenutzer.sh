#!/usr/bin/env bash
# Datenbankbenutzer der App (#169): Rolle psagent_app anlegen, Passwort setzen, Rechte vergeben.
#
#     sudo ./datenbankbenutzer.sh            einrichten; beliebig oft
#     sudo ./datenbankbenutzer.sh --pruefen  nur prüfen, ändert nichts
#
# Die App verbindet sich als psagent_app, nicht als Besitzer der Tabellen (psagent): kein
# TRUNCATE, keine Trigger, auf Tabellen, die nur angehängt werden, kein UPDATE und DELETE
# (datenbankbenutzer.sql). Ihr Passwort steht in psagent.env, das des Besitzers nur in db.env.
#
# Einrichten läuft in update.sh und wiederherstellen.sh nach jeder Migration: Neue Tabellen
# bekommen ihre Rechte, und das Passwort von psagent_app folgt psagent.env. psql verschlüsselt es
# selbst (`\password`, SCRAM) und bekommt es nur über die Standardeingabe; es steht nie auf einer
# Befehlszeile und nie im Protokoll der Datenbank. Braucht den laufenden Dienst db. Nach einer
# Änderung des Passworts die App neu erstellen (Runbook datenbankbenutzer.md).
#
# Prüfen: Dateien wie oben; die laufende App verbindet sich als psagent_app mit dem Passwort aus
# psagent.env und sieht das des Besitzers nicht; `manage.py datenbankrechte_pruefen` in der App.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
etc="${PSAGENT_ETC:-/etc/psagent}"
compose=(docker compose --project-directory "$here" --env-file "$etc/image.env")
psql=("${compose[@]}" exec -T -u postgres db psql -v ON_ERROR_STOP=1 -q)
runbook="docs/runbooks/datenbankbenutzer.md"

die() {
    echo "datenbankbenutzer.sh: $1" >&2
    exit 1
}

mode="${1:-}"
if [[ $# -gt 1 || ! "$mode" =~ ^(|--pruefen)$ ]]; then
    sed -n '4,5p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,4\}//' >&2
    exit 2
fi

wert() { # wie sicherungsziel.sh: nur den einen Wert lesen, die Datei nie ausführen
    grep -E "^$2=" "$etc/$1" 2>/dev/null | tail -n 1 | cut -d= -f2- \
        | sed -E "s/^\"(.*)\"$/\\1/; s/^'(.*)'$/\\1/" || true
}

[[ -r "$etc/db.env" ]] || die "$etc/db.env fehlt (Passwort des Besitzers; Umstieg: $runbook)."
app_password="$(wert psagent.env POSTGRES_PASSWORD)"
owner_password="$(wert db.env POSTGRES_PASSWORD)"
[[ -n "$app_password" ]] || die "POSTGRES_PASSWORD fehlt in psagent.env (App-Benutzer)."
[[ -n "$owner_password" ]] || die "POSTGRES_PASSWORD fehlt in db.env (Besitzer)."
if [[ "$app_password" == "$owner_password" ]]; then
    die "psagent.env enthält noch das Passwort des Besitzers; erst ein eigenes für die App ($runbook)."
fi

if [[ "$mode" == --pruefen ]]; then
    # Umgebung der laufenden App; die Passwörter gehen nur als Muster über eine Pipe an grep.
    app_env="$("${compose[@]}" exec -T app env </dev/null)" || die "Die App läuft nicht."
    user="$(sed -n 's/^POSTGRES_USER=//p' <<<"$app_env")"
    if [[ "$user" != psagent_app ]]; then
        die "Die App verbindet sich als ${user:-psagent} statt als psagent_app; App neu erstellen."
    fi
    if grep -qFf <(printf '%s\n' "$owner_password") <<<"$app_env"; then
        die "Die App sieht das Passwort des Besitzers. Ist db.env für die App eingetragen?"
    fi
    if ! grep -qxFf <(printf 'POSTGRES_PASSWORD=%s\n' "$app_password") <<<"$app_env"; then
        die "Die App hat ein anderes Passwort als psagent.env; App neu erstellen ($runbook)."
    fi
    "${compose[@]}" exec -T app python manage.py datenbankrechte_pruefen </dev/null \
        || die "Rechte nicht in Ordnung (Ausgabe oben)."
    echo "Datenbankbenutzer in Ordnung."
    exit 0
fi

"${psql[@]}" --single-transaction <"$here/datenbankbenutzer.sql" \
    || die "Rechte nicht vergeben (Läuft der Dienst db?)."
output="$(printf '%s\n%s\n' "$app_password" "$app_password" \
    | "${psql[@]}" -c '\password psagent_app' 2>&1)" \
    || die "Passwort von psagent_app nicht gesetzt: $output"
echo "Datenbankbenutzer psagent_app eingerichtet."
