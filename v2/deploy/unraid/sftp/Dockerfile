# syntax=docker/dockerfile:1
# SFTP-Ziel für die Sicherung auf Unraid (#177): nur SFTP, nur ein Benutzer, nur mit Schlüssel, im
# Chroot, nur über Tailscale erreichbar. OpenSSH kommt aus Debian; die Konfiguration liegt hier
# im Repo und wird in der CI geprüft (deploy/probe/sftpprobe.sh).
#
# Im Image liegen keine Schlüssel: Host-Schlüssel und authorized_keys kommen zur Laufzeit aus
# /config (nur lesbar, auf Unraid /boot/config/psagent/sftp), der Ordner der Sicherung nach
# /srv/sftp/psagent. Benutzer psagent hat dieselbe uid/gid wie der Unraid-Benutzer (1004:100).

FROM debian:trixie-slim
ARG DEBIAN_FRONTEND=noninteractive

# upgrade: Sicherheitsupdates auch für Basis-Pakete wie glibc, nicht erst mit dem nächsten
# Basis-Image (Debian baut es etwa monatlich neu). Der Workflow sftp-image.yml baut wöchentlich.
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends openssh-server \
    && rm -rf /var/lib/apt/lists/* \
    # Die Paketinstallation erzeugt Host-Schlüssel; das Image ist öffentlich.
    && rm -f /etc/ssh/ssh_host_* \
    && useradd --uid 1004 --gid 100 --no-create-home --home-dir /psagent \
        --shell /usr/sbin/nologin psagent \
    # Kein Passwort, aber nicht gesperrt: sshd ohne PAM lehnt gesperrte Konten („!“) ab.
    && usermod -p '*' psagent \
    && install -d -o root -g root -m 755 /srv/sftp /srv/sftp/psagent

COPY sshd_config /etc/ssh/sshd_config
COPY --chmod=755 start.sh /usr/local/bin/psagent-sftp-start

EXPOSE 2222
ENTRYPOINT ["/usr/local/bin/psagent-sftp-start"]
