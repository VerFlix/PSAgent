#!/usr/bin/env bash
# Herzschlag an Uptime Kuma auf Unraid (#24). Die Timer rufen es nach jedem Lauf auf:
#
#     ExecStopPost=/opt/psagent/v2/deploy/melden.sh <name> %n
#
# systemd übergibt das Ergebnis in $SERVICE_RESULT: „success“ meldet status=up, alles andere
# sofort status=down. Bleibt der Herzschlag ganz aus (Server oder Timer aus), schlägt Uptime Kuma
# nach dem eingestellten Abstand Alarm. Von Hand zum Ausprobieren:
#
#     sudo ./melden.sh sicherung                          # meldet „ok“
#     sudo SERVICE_RESULT=exit-code ./melden.sh sicherung # meldet einen Fehler
#
# Die Push-Adressen stehen in /etc/psagent/monitoring.env (Vorlage monitoring.env.example); fehlt
# eine, passiert nichts. Die Meldung nennt nur Name und Ergebnis, nie Personendaten: Sie geht über
# Uptime Kuma an ntfy. Scheitert die Meldung, steht das im Journal; der Lauf selbst zählt trotzdem.
#
# Ausweichweg (#178): Nimmt Uptime Kuma die Meldung nicht an und steht PSAGENT_NTFY_URL in
# monitoring.env, geht eine kurze Meldung direkt an ntfy, höchstens eine je Stunde über alle Timer.
# Fehler, die in diese Sperre fallen, nennt die nächste Meldung („Vorher gescheitert: …“).
set -uo pipefail

name="${1:-}"
unit="${2:-psagent-$name}"
if [[ ! "$name" =~ ^[a-z_]+$ ]]; then
    echo "melden.sh: unbekannter Name „$name“; keine Meldung." >&2
    exit 0
fi
if "$(dirname "${BASH_SOURCE[0]}")/uebung.sh"; then
    echo "melden.sh: Übungsinstanz (#226); keine Meldung." >&2
    exit 0
fi
variable="PSAGENT_PUSH_${name^^}"
config="${PSAGENT_ETC:-/etc/psagent}/monitoring.env"
wert() { # nur den einen Wert lesen, die Datei nie ausführen
    grep -E "^$1=" "$config" 2>/dev/null | tail -n 1 | cut -d= -f2-
}
url="$(wert "$variable")"
if [[ -z "$url" ]]; then
    echo "melden.sh: $variable fehlt in $config; keine Meldung." >&2
    exit 0
fi

result="${SERVICE_RESULT:-success}"
if [[ "$result" == success ]]; then
    status=up
    message="ok"
else
    status=down
    message="Fehler ($result, Rückgabe ${EXIT_STATUS:-?}); journalctl -u $unit"
fi

# Marke der Sperre und offene Fehler. /run gehört root und liegt im Arbeitsspeicher: Es geht auch
# bei voller Platte; nach einem Neustart beginnt die Stunde neu.
run="${PSAGENT_RUN:-/run/psagent}"
ntfy="$(wert PSAGENT_NTFY_URL)"

ausweichen() { # läuft in einer eigenen Shell mit der Sperrdatei auf Deskriptor 9
    local now last failed=() file text
    # Meldet gerade ein anderer Timer, nicht warten. Die Sperre endet mit dem Prozess.
    flock -n 9 || return 0
    now="$(date +%s)"
    last="$(cat "$run/ntfy-zuletzt" 2>/dev/null)"
    # Unlesbar oder in der Zukunft (Uhr gestellt) zählt nicht: lieber melden als schweigen.
    if [[ "$last" =~ ^[0-9]{1,12}$ ]] && ((10#$last <= now && now - 10#$last < 3600)); then
        [[ "$status" == up ]] || echo "melden.sh: Fehler steht in der nächsten Meldung an ntfy." >&2
        return 0
    fi
    for file in "$run"/ntfy-offen-*; do
        [[ -e "$file" && "$file" != "$run/ntfy-offen-$name" ]] && failed+=("${file##*/ntfy-offen-}")
    done
    text="$name: $message. Uptime Kuma nicht erreichbar."
    if ((${#failed[@]})); then
        text+=" Vorher gescheitert: $(printf '%s, ' "${failed[@]}")"
        text="${text%, }."
    fi
    # Die Adresse ist geheim: über stdin statt als Argument (Prozessliste), und Fehlertexte von
    # curl bleiben weg (Journal). Mit dem Versuch an Uptime Kuma zusammen unter einer Minute;
    # systemd bricht ExecStopPost nach 90 Sekunden ab, und der Dienst gälte als gescheitert.
    if printf 'url = "%s"\n' "$ntfy" \
        | curl -fsS --max-time 10 --retry 1 --retry-max-time 20 -o /dev/null --config - \
        -H "Title: PSAgent" -H "Priority: high" --data-raw "$text" 2>/dev/null; then
        echo "$now" >"$run/ntfy-zuletzt"
        rm -f "$run/ntfy-offen-$name" "${failed[@]/#/$run/ntfy-offen-}"
    else
        echo "melden.sh: Ausweichmeldung an ntfy fehlgeschlagen; nächster Versuch beim nächsten Timer." >&2
    fi
}

if curl -fsS --max-time 10 --retry 2 -o /dev/null -G \
    --data-urlencode "status=$status" --data-urlencode "msg=$message" "$url"; then
    # Uptime Kuma kennt jetzt den Stand dieses Timers; ein alter Fehler ist damit erledigt.
    [[ -z "$ntfy" ]] || rm -f "$run/ntfy-offen-$name"
    exit 0
fi
echo "melden.sh: Meldung an Uptime Kuma fehlgeschlagen ($variable)." >&2

[[ -n "$ntfy" ]] || exit 0
if [[ ! "$ntfy" =~ ^https?://[^[:space:]\"\\\<\>]+$ ]]; then
    echo "melden.sh: PSAGENT_NTFY_URL ist keine gültige Adresse; keine Ausweichmeldung." >&2
    exit 0
fi
if ! mkdir -p -m 700 "$run" 2>/dev/null || ! : 2>/dev/null >>"$run/ntfy-sperre"; then
    echo "melden.sh: $run nicht beschreibbar; keine Ausweichmeldung." >&2
    exit 0
fi
# Vor der Sperre merken: Auch wer nicht zum Zug kommt, soll in der nächsten Meldung stehen.
[[ "$status" == up ]] || : >"$run/ntfy-offen-$name"
(ausweichen) 9>>"$run/ntfy-sperre"
exit 0
