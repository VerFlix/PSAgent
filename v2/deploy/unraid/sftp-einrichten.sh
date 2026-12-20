#!/bin/bash
# Einrichtung des SFTP-Ziels auf Unraid (#177). Läuft im Unraid-Terminal als root:
#
#   bash /boot/config/psagent/sftp-einrichten.sh einrichten 'ssh-ed25519 AAAA… psagent-sicherung'
#   bash /boot/config/psagent/sftp-einrichten.sh status
#   bash /boot/config/psagent/sftp-einrichten.sh vorlage     # Unraid-Vorlage ausgeben
#   bash /boot/config/psagent/sftp-einrichten.sh probe 'ssh-ed25519 AAAA… psagent-probe' [TAGE]
#   bash /boot/config/psagent/sftp-einrichten.sh probe-ende
#
# einrichten ist wiederholbar (auch nach „Erase“ im Tailscale-Plugin oder nach Wiederherstellen des
# USB-Sticks) und ändert nur, was fehlt oder falsch ist:
#   1. Ordner psagent im Share psagent-sicherung (uid 1004, gid 100, Modus 700). Den Share selbst
#      legt Felix in der Oberfläche an (Export: No); fehlt er, ist das Array vielleicht gestoppt.
#   2. Host-Schlüssel auf dem Stick, nur wenn er fehlt; authorized_keys mit dem Schlüssel des Servers.
#   3. Unraid-Vorlage „psagent-sftp“ (danach: Docker → Add Container → psagent-sftp → Apply).
#   4. tailscale serve für Port 822 auf 127.0.0.1:822. Andere serve-Einträge bleiben unberührt; ist
#      822 schon anders belegt, bricht es ab.
# Die Tailscale-Regel (Grants) setzt Felix im Admin-Bereich; dafür bräuchte ein Skript einen
# Schlüssel, der das ganze Tailnet ändern darf.
#
# status prüft: Container läuft; auf Port 822 lauschen nur Docker auf 127.0.0.1 und tailscaled auf
# den eigenen Tailscale-Adressen (das ist tailscale serve selbst); SSH antwortet; serve stimmt.
#
# probe trägt den Schlüssel des Ersatzgeräts für die Wiederherstellungsprobe befristet ein (Standard
# 7 Tage, sicherung.md, Abschnitt 5): restrict,expiry-time="JJJJMMTT". Ein früherer Probeschlüssel
# wird ersetzt; probe-ende trägt ihn vorzeitig aus. Beide starten den Container neu, denn er liest
# authorized_keys nur beim Start. einrichten mit einem Schlüssel ersetzt die ganze Datei (auch den
# Probeschlüssel) und startet einen laufenden Container neu, wenn sich die Datei dadurch ändert.
#
# Für Tests: PSAGENT_SFTP_STICK, PSAGENT_SFTP_SHARE, PSAGENT_SFTP_VORLAGEN, PSAGENT_UNRAID_IDENT,
# PSAGENT_SFTP_UID, PSAGENT_SFTP_GID, PSAGENT_SFTP_PORT, PSAGENT_SFTP_TEST=1 (ohne root).
set -euo pipefail

stick="${PSAGENT_SFTP_STICK:-/boot/config/psagent/sftp}"
share="${PSAGENT_SFTP_SHARE:-/mnt/user/psagent-sicherung}"
vorlagen="${PSAGENT_SFTP_VORLAGEN:-/boot/config/plugins/dockerMan/templates-user}"
ident="${PSAGENT_UNRAID_IDENT:-/boot/config/ident.cfg}"
uid="${PSAGENT_SFTP_UID:-1004}"
gid="${PSAGENT_SFTP_GID:-100}"
port="${PSAGENT_SFTP_PORT:-822}"
name=psagent-sftp
ziel="127.0.0.1:$port"

fehler() {
    echo "FEHLER: $1" >&2
    exit 1
}

# Startparameter des Containers (ExtraParams), geprüft von deploy/probe/sftpprobe.sh:
# - Port nur auf 127.0.0.1:822. Unter 1024 darf ihn nur root belegen, falls der Container steht;
#   WAL-G prüft den Host-Schlüssel nicht, ein untergeschobenes Ziel bekäme die (verschlüsselte)
#   Sicherung. Gegen root hilft nur die Prüfung des Fingerabdrucks vom Server aus.
# - Wurzel nur lesbar, /run im Speicher; keine Capabilities außer: SETUID, SETGID, SYS_CHROOT
#   (Rechtetrennung und Chroot von sshd), KILL (Signale an die Prozesse des Benutzers), AUDIT_WRITE
#   (Debians sshd ist mit Linux-Audit gebaut und bricht ohne sie die Anmeldung ab).
# - Keine neuen Rechte, Grenzen für Prozesse und Speicher, begrenztes Protokoll.
# - `--pids-limit 64` mit Leerzeichen, sonst hängt Unraid zusätzlich 2048 an. Kein `--restart`:
#   Das umginge Unraids Prüfung beim Autostart, ob die Pfade da sind.
vorlage() {
    cat <<EOF
<?xml version="1.0"?>
<Container version="2">
  <Name>$name</Name>
  <Repository>ghcr.io/verflix/psagent-sftp:stable</Repository>
  <Registry>https://github.com/VerFlix/PSAgent/pkgs/container/psagent-sftp</Registry>
  <Network>bridge</Network>
  <Shell>sh</Shell>
  <Privileged>false</Privileged>
  <Support>https://github.com/VerFlix/PSAgent/issues/177</Support>
  <Project>https://github.com/VerFlix/PSAgent</Project>
  <Overview>SFTP-Ziel für die verschlüsselte Sicherung von PSAgent: nur SFTP, nur Schlüssel, Chroot. Port nur auf 127.0.0.1, ins Tailnet per tailscale serve. Nicht von Hand ändern; Einrichtung und Prüfung mit sftp-einrichten.sh.</Overview>
  <Category>Backup:</Category>
  <ExtraParams>-p 127.0.0.1:$port:2222 --read-only --tmpfs /run:rw,noexec,nosuid,nodev,size=4m,mode=755 --cap-drop=ALL --cap-add=SETUID --cap-add=SETGID --cap-add=SYS_CHROOT --cap-add=KILL --cap-add=AUDIT_WRITE --security-opt=no-new-privileges --pids-limit 64 --memory 256m --log-opt max-size=10m --log-opt max-file=3</ExtraParams>
  <Config Name="Schlüssel" Target="/config" Default="/boot/config/psagent/sftp" Mode="ro" Description="Host-Schlüssel und authorized_keys auf dem USB-Stick (nur lesen)" Type="Path" Display="always" Required="true" Mask="false">/boot/config/psagent/sftp</Config>
  <Config Name="Sicherung" Target="/srv/sftp/psagent" Default="/mnt/user/psagent-sicherung/psagent" Mode="rw" Description="Ordner der Sicherung (uid 1004, Modus 700)" Type="Path" Display="always" Required="true" Mask="false">/mnt/user/psagent-sicherung/psagent</Config>
</Container>
EOF
}

# tailscale serve status --json auswerten (PHP gibt es auf Unraid immer, jq nicht sicher).
# Der PHP-Code steht in einfachen Anführungszeichen, damit bash nichts darin ersetzt.
# shellcheck disable=SC2016
#   belegung → frei | unser | anders: <Eintrag>
#   ohne822  → Konfiguration ohne Port 822, sortiert (zum Vergleich vorher/nachher)
serve_json() {
    PSAGENT_PORT="$port" PSAGENT_ZIEL="$ziel" php -r '
        $c = json_decode(stream_get_contents(STDIN), true) ?: [];
        $p = getenv("PSAGENT_PORT");
        if ($argv[1] === "belegung") {
            $web = array_filter(array_keys($c["Web"] ?? []), fn($k) => str_ends_with($k, ":" . $p));
            $tcp = $c["TCP"][$p] ?? null;
            if ($web) { echo "anders: Web " . implode(", ", $web); }
            elseif ($tcp === null) { echo "frei"; }
            elseif (($tcp["TCPForward"] ?? "") === getenv("PSAGENT_ZIEL") && count($tcp) === 1) { echo "unser"; }
            else { echo "anders: " . json_encode($tcp); }
        } else {
            unset($c["TCP"][$p]);
            if (empty($c["TCP"])) { unset($c["TCP"]); }
            $sort = function (&$a) use (&$sort) { if (is_array($a)) { ksort($a); foreach ($a as &$v) { $sort($v); } } };
            $sort($c);
            echo json_encode($c);
        }
    ' "$1"
}

serve_einrichten() {
    command -v tailscale >/dev/null || fehler "tailscale fehlt. Ist das Tailscale-Plugin installiert?"
    local zustand vorher belegung nachher webgui
    zustand="$(tailscale status --json | php -r 'echo json_decode(stream_get_contents(STDIN), true)["BackendState"] ?? "";')"
    [[ "$zustand" == Running ]] || fehler "Tailscale ist nicht verbunden (Zustand: ${zustand:-unbekannt})."
    for webgui in PORT PORTSSL; do
        if grep -qE "^$webgui=\"?$port\"?\$" "$ident" 2>/dev/null; then
            fehler "Unraids Weboberfläche nutzt Port $port ($webgui in $ident). Das Plugin würde serve auf $port entfernen."
        fi
    done
    vorher="$(tailscale serve status --json 2>/dev/null || true)"
    belegung="$(serve_json belegung <<<"$vorher")"
    case "$belegung" in
        unser)
            echo "ok      tailscale serve: Port $port → $ziel war schon eingerichtet."
            return 0
            ;;
        frei) ;;
        *) fehler "tailscale serve: Port $port ist schon anders belegt ($belegung). Nichts geändert." ;;
    esac
    echo "        tailscale serve --bg --tcp $port tcp://$ziel"
    tailscale serve --bg --tcp "$port" "tcp://$ziel" >/dev/null
    nachher="$(tailscale serve status --json 2>/dev/null || true)"
    [[ "$(serve_json belegung <<<"$nachher")" == unser ]] \
        || fehler "tailscale serve: Port $port ist danach nicht eingerichtet. Rückgängig: tailscale serve --tcp $port off"
    [[ "$(serve_json ohne822 <<<"$vorher")" == "$(serve_json ohne822 <<<"$nachher")" ]] \
        || fehler "tailscale serve: Andere Einträge haben sich geändert. Bitte tailscale serve status prüfen."
    echo "ok      tailscale serve: Port $port → $ziel eingerichtet (andere Einträge unverändert)."
}

einrichten() {
    local schluessel="${1:-}" ordner="$share/psagent" besitzer modus datei schluessel_neu=0
    if [[ "${PSAGENT_SFTP_TEST:-}" != 1 ]] && ((EUID != 0)); then
        fehler "Als root ausführen."
    fi
    if [[ -n "$schluessel" && ! "$schluessel" =~ ^ssh-ed25519\ [A-Za-z0-9+/]+={0,2}(\ [^[:cntrl:]]*)?$ ]]; then
        fehler "Der Schlüssel des Servers muss eine Zeile der Form ssh-ed25519 AAAA… Kommentar sein (sudo cat /etc/psagent/sicherung/ssh_key.pub)."
    fi
    [[ -d "$share" ]] || fehler "Share $share fehlt. In Unraid anlegen (Shares → Add Share, Export: No) und Array starten."

    # 1. Ordner der Sicherung
    if [[ -L "$ordner" ]]; then
        fehler "$ordner ist ein symbolischer Link. Bitte entfernen und neu ausführen."
    elif [[ ! -e "$ordner" ]]; then
        install -d -o "$uid" -g "$gid" -m 700 "$ordner"
        echo "ok      Ordner $ordner angelegt ($uid:$gid, 700)."
    elif [[ ! -d "$ordner" ]]; then
        fehler "$ordner ist kein Ordner."
    else
        besitzer="$(stat -c %u:%g "$ordner")"
        modus="$(stat -c %a "$ordner")"
        if [[ "$besitzer" != "$uid:$gid" || "$modus" != 700 ]]; then
            chown "$uid:$gid" "$ordner"
            chmod 700 "$ordner"
            echo "ok      Ordner $ordner korrigiert (war $besitzer, $modus; jetzt $uid:$gid, 700)."
        else
            echo "ok      Ordner $ordner passt."
        fi
    fi

    # 2. Schlüssel auf dem Stick
    install -d -m 700 "$stick"
    if [[ -f "$stick/ssh_host_ed25519_key" ]]; then
        echo "ok      Host-Schlüssel vorhanden, unverändert."
    else
        ssh-keygen -q -t ed25519 -N '' -C psagent-sftp -f "$stick/ssh_host_ed25519_key"
        echo "ok      Host-Schlüssel erzeugt."
    fi
    if [[ -n "$schluessel" ]]; then
        [[ "$(cat "$stick/authorized_keys" 2>/dev/null)" == "$schluessel" ]] || schluessel_neu=1
        if [[ -f "$stick/authorized_keys" ]] && ! grep -qxF "$schluessel" "$stick/authorized_keys"; then
            cp -p "$stick/authorized_keys" "$stick/authorized_keys.vorher"
            echo "        Bisherige authorized_keys gesichert: $stick/authorized_keys.vorher"
        fi
        printf '%s\n' "$schluessel" >"$stick/authorized_keys"
        chmod 600 "$stick/authorized_keys"
        echo "ok      Schlüssel des Servers eingetragen."
    elif [[ ! -s "$stick/authorized_keys" ]]; then
        echo "HINWEIS Noch kein Schlüssel des Servers. Ohne ihn startet der Container nicht:"
        echo "        bash $0 einrichten 'ssh-ed25519 AAAA… psagent-sicherung'"
    fi

    # 3. Unraid-Vorlage
    install -d "$vorlagen"
    datei="$vorlagen/my-$name.xml"
    if [[ -f "$datei" ]] && ! cmp -s <(vorlage) "$datei"; then
        cp -p "$datei" "$datei.vorher"
        echo "        Bisherige Vorlage gesichert: $datei.vorher"
    fi
    vorlage >"$datei"
    echo "ok      Unraid-Vorlage $datei"

    # 4. tailscale serve
    serve_einrichten

    # Ein laufender Container kennt nur die authorized_keys von seinem Start (z. B. neuer Server).
    if ((schluessel_neu)) && [[ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null)" == true ]]; then
        neu_starten
    fi

    echo
    echo "Fingerabdruck des SFTP-Ziels; diese Zeile in /etc/psagent/psagent.env auf dem Server:"
    fingerabdruck
    echo
    echo "Weiter:"
    echo "  1. Docker → Add Container → Template $name → Apply; Autostart an."
    echo "     Danach: bash $0 status"
    echo "  2. Tailscale: Unraid mit tag:unraid, Richtlinie nach server-einrichten.md, Abschnitt 2.1."
    echo "  3. Vom Server aus: sudo /opt/psagent/v2/deploy/sftp-abnahme.sh (sicherung.md, Abschnitt 3)."
    echo "Rückgängig (nur Port $port): tailscale serve --tcp $port off"
}

fingerabdruck() { # Zeile für psagent.env auf dem Server (deploy/sicherungsziel.sh prüft sie)
    echo "PSAGENT_SFTP_FINGERABDRUCK=$(ssh-keygen -l -f "$stick/ssh_host_ed25519_key.pub" | awk '{ print $2 }')"
}

# authorized_keys ohne Probeschlüssel (Zeilen mit expiry-time), dazu optional eine neue Zeile.
probe_zeilen_ersetzen() { # [neue Zeile]
    local datei="$stick/authorized_keys"
    [[ -s "$datei" ]] || fehler "$datei fehlt. Zuerst: bash $0 einrichten 'ssh-ed25519 … psagent-sicherung'"
    cp -p "$datei" "$datei.vorher"
    { grep -v 'expiry-time=' "$datei" || true; [[ -z "${1:-}" ]] || printf '%s\n' "$1"; } >"$datei.neu"
    chmod 600 "$datei.neu"
    mv "$datei.neu" "$datei"
}

neu_starten() {
    if [[ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null)" == true ]]; then
        docker restart "$name" >/dev/null
        echo "ok      Container $name neu gestartet; er liest authorized_keys nur beim Start."
    else
        echo "HINWEIS Container $name läuft nicht; die Änderung gilt ab dem nächsten Start."
    fi
}

probe() {
    local schluessel="${1:-}" tage="${2:-7}" bis zeile
    if [[ "${PSAGENT_SFTP_TEST:-}" != 1 ]] && ((EUID != 0)); then
        fehler "Als root ausführen."
    fi
    [[ "$schluessel" =~ ^ssh-ed25519\ ([A-Za-z0-9+/]+={0,2})(\ [^[:cntrl:]]*)?$ ]] \
        || fehler "Der Schlüssel des Probegeräts muss eine Zeile der Form ssh-ed25519 AAAA… Kommentar sein."
    if grep -v 'expiry-time=' "$stick/authorized_keys" 2>/dev/null | grep -qF " ${BASH_REMATCH[1]}"; then
        fehler "Das ist der Schlüssel des Servers. Das Probegerät braucht einen eigenen (sicherung.md, Abschnitt 5)."
    fi
    if [[ ! "$tage" =~ ^[1-9][0-9]?$ ]] || ((tage > 30)); then
        fehler "TAGE muss zwischen 1 und 30 liegen."
    fi
    bis="$(date -u -d "+$tage days" +%Y%m%d)"
    zeile="restrict,expiry-time=\"$bis\" $schluessel"
    probe_zeilen_ersetzen "$zeile"
    echo "ok      Probeschlüssel eingetragen, gültig bis $(date -d "$bis" +%d.%m.%Y), 00:00 Uhr."
    neu_starten
    echo "Vorzeitig austragen: bash $0 probe-ende"
}

probe_ende() {
    if [[ "${PSAGENT_SFTP_TEST:-}" != 1 ]] && ((EUID != 0)); then
        fehler "Als root ausführen."
    fi
    probe_zeilen_ersetzen
    echo "ok      Probeschlüssel ausgetragen."
    neu_starten
}

status() {
    local probleme=0 laufend zeilen eigene docker_lokal=0 unerwartet="" lokal prozess adresse namen
    local banner probe_bis
    pruefe() { # ok-text fehler-text bedingung...
        local gut="$1" schlecht="$2"
        shift 2
        if "$@"; then
            echo "ok      $gut"
        else
            echo "FEHLER  $schlecht"
            probleme=1
        fi
    }
    laufend="$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null || echo fehlt)"
    pruefe "Container $name läuft." "Container $name läuft nicht ($laufend). Protokoll: docker logs $name" \
        test "$laufend" = true
    # Unter 1024 darf nur root lauschen. Erlaubt sind Docker auf 127.0.0.1 (der Container) und
    # tailscaled auf den eigenen Tailscale-Adressen: tailscale serve lauscht dort selbst und leitet
    # an 127.0.0.1 weiter. Jeder andere Eintrag könnte die Sicherung abfangen.
    zeilen="$(ss -ltnpH "sport = :$port" 2>/dev/null || true)"
    eigene=" $(tailscale ip 2>/dev/null | tr '\n' ' ')"
    while read -r _ _ _ lokal _ prozess; do
        [[ -n "$lokal" ]] || continue
        adresse="${lokal%:*}"     # ohne Port
        adresse="${adresse%%\%*}" # ohne Schnittstelle (z. B. %tailscale1)
        adresse="${adresse#\[}"
        adresse="${adresse%]}"
        namen="$(grep -oE '\("[^"]+"' <<<"$prozess" | tr -d '("' | LC_ALL=C sort -u | paste -sd, - || true)"
        if [[ "$adresse" == 127.0.0.1 && "$namen" =~ ^(docker-proxy|dockerd)(,(docker-proxy|dockerd))?$ ]]; then
            docker_lokal=1
        elif [[ "$namen" == tailscaled && "$eigene" == *" $adresse "* ]]; then
            :
        else
            unerwartet+="${unerwartet:+; }$lokal ${namen:-(Prozess unbekannt)}"
        fi
    done <<<"$zeilen"
    port_ok() { ((docker_lokal)) && [[ -z "$unerwartet" ]]; }
    pruefe "Port $port: Docker auf 127.0.0.1, sonst nur tailscaled (tailscale serve) auf den Tailscale-Adressen." \
        "Port $port: ${unerwartet:+unerwartet $unerwartet}$( ((docker_lokal)) || echo "${unerwartet:+; }Docker lauscht nicht auf 127.0.0.1:$port")" \
        port_ok
    banner="$(timeout 5 bash -c "exec 3<>/dev/tcp/127.0.0.1/$port && head -c 7 <&3" 2>/dev/null || true)"
    pruefe "SSH antwortet auf 127.0.0.1:$port." "Auf 127.0.0.1:$port antwortet kein SSH." test "$banner" = SSH-2.0
    pruefe "tailscale serve: Port $port → $ziel." \
        "tailscale serve für Port $port fehlt oder ist anders (einrichten erneut ausführen)." \
        test "$(tailscale serve status --json 2>/dev/null | serve_json belegung)" = unser
    pruefe "authorized_keys hat $(grep -c '^ssh-ed25519 ' "$stick/authorized_keys" 2>/dev/null || echo 0) Schlüssel." \
        "authorized_keys fehlt oder ist leer." test -s "$stick/authorized_keys"
    probe_bis="$(grep -o 'expiry-time="[0-9]*"' "$stick/authorized_keys" 2>/dev/null | head -n 1 | tr -dc 0-9 || true)"
    if [[ -n "$probe_bis" ]]; then
        echo "HINWEIS Probeschlüssel eingetragen, gültig bis $(date -d "${probe_bis:0:8}" +%d.%m.%Y); nach der Probe: bash $0 probe-ende"
    fi
    if [[ -f "$stick/ssh_host_ed25519_key.pub" ]]; then
        echo "        Fingerabdruck für psagent.env auf dem Server: $(fingerabdruck)"
    fi
    return "$probleme"
}

case "${1:-}" in
    einrichten) einrichten "${2:-}" ;;
    status) status ;;
    vorlage) vorlage ;;
    probe) probe "${2:-}" "${3:-}" ;;
    probe-ende) probe_ende ;;
    *)
        echo "Aufruf: sftp-einrichten.sh einrichten ['ssh-ed25519 …'] | status | vorlage | probe 'ssh-ed25519 …' [TAGE] | probe-ende" >&2
        exit 2
        ;;
esac
