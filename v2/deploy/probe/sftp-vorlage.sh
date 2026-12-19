# Startparameter des SFTP-Ziels aus der Unraid-Vorlage (deploy/unraid/sftp-einrichten.sh vorlage),
# so wie Unraid sie an docker run übergibt: ExtraParams und die beiden Pfade. So prüfen die Proben
# (sftpprobe.sh, sicherungsprobe.sh) genau das, was auf Unraid läuft. Warum welche Capability nötig
# ist, steht in sftp-einrichten.sh.
#
# Zum Einbinden mit `source`, nachdem $deploy gesetzt ist. Setzt die Felder haertung (Argumente
# für docker run) und pfade (je Zeile „Ziel Modus“).
# shellcheck shell=bash disable=SC2034

vorlage="$(bash "${deploy:?}/unraid/sftp-einrichten.sh" vorlage)"
mapfile -t haertung < <(python3 -I -c '
import shlex, sys, xml.etree.ElementTree as ET
print("\n".join(shlex.split(ET.fromstring(sys.stdin.read()).findtext("ExtraParams"))))' <<<"$vorlage")
mapfile -t pfade < <(python3 -I -c '
import sys, xml.etree.ElementTree as ET
for c in ET.fromstring(sys.stdin.read()).findall("Config"):
    if c.get("Type") == "Path":
        print(c.get("Target"), c.get("Mode"))' <<<"$vorlage")
