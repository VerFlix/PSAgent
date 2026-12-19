"""SFTP-Ziel auf Unraid als eigener Container (#177).

Festlegung (Felix, 27.11.2026): Weg B, ein eigenes Image mit OpenSSH aus Debian. Was erlaubt und
was verboten sein muss, prüft der CI-Job „SFTP-Ziel (Probe)“ am gebauten Image mit denselben
Startparametern wie auf Unraid (`deploy/probe/sftpprobe.sh`). Hier stehen nur schnelle Prüfungen,
die auch ohne Docker laufen.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
SFTP = DEPLOY / "unraid" / "sftp"


def config_lines() -> list[str]:
    return [
        line.strip()
        for line in (SFTP / "sshd_config").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


PROBES = [DEPLOY / "probe" / "sftpprobe.sh", DEPLOY / "probe" / "sicherungsprobe.sh"]


@pytest.mark.parametrize("script", [SFTP / "start.sh", *PROBES])
def test_scripts_are_valid_bash_and_executable(script: Path) -> None:
    subprocess.run(["bash", "-n", str(script)], check=True)  # noqa: S603, S607
    assert os.access(script, os.X_OK)


def test_only_sftp_in_the_chroot_without_links() -> None:
    """`-P` vergleicht mit den Kurznamen aus sftp-server.c; „hardlink@openssh.com“ sperrt nichts."""
    lines = config_lines()

    assert "ChrootDirectory /srv/sftp" in lines
    assert "ForceCommand internal-sftp -u 077 -P symlink,hardlink" in lines
    assert "Subsystem sftp internal-sftp -u 077 -P symlink,hardlink" in lines
    assert not any("@openssh.com" in line for line in lines)


def test_keys_live_outside_the_chroot() -> None:
    """Liegen Schlüssel im Chroot, könnte der Benutzer sie ändern."""
    paths = [
        line.split()[1]
        for line in config_lines()
        if line.startswith(("HostKey ", "AuthorizedKeysFile "))
    ]

    assert paths
    assert all(path.startswith("/run/psagent-sftp/") for path in paths)


def test_no_match_blocks() -> None:
    """Ein Match-Block gälte nur für Teile; alles hier gilt für jede Verbindung."""
    assert not any(line.startswith("Match ") for line in config_lines())


def test_image_user_matches_the_check_in_start_script() -> None:
    dockerfile = (SFTP / "Dockerfile").read_text()
    start = (SFTP / "start.sh").read_text()

    image_uid = re.search(r"--uid (\d+) --gid (\d+)", dockerfile)
    assert image_uid is not None
    assert f"uid={image_uid.group(1)}\n" in start
    assert image_uid.group(2) == "100"


def test_image_ships_no_host_keys() -> None:
    """Das Image ist öffentlich; Host-Schlüssel kommen zur Laufzeit aus /config."""
    dockerfile = (SFTP / "Dockerfile").read_text()

    assert "rm -f /etc/ssh/ssh_host_*" in dockerfile
    assert not re.search(r"^(COPY|ADD) .*ssh_host", dockerfile, re.MULTILINE)


def test_probes_start_the_container_with_the_unraid_template() -> None:
    """Beide Proben lesen die Startparameter aus der Unraid-Vorlage (sftp-vorlage.sh)."""
    script = (
        f'deploy="{DEPLOY}"; source "$deploy/probe/sftp-vorlage.sh"; '
        'printf "%s\\n" "${haertung[@]}" -- "${pfade[@]}"'
    )
    output = subprocess.run(  # noqa: S603
        ["bash", "-c", script],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    haertung, pfade = output.split("--\n")

    assert "-p\n127.0.0.1:822:2222\n" in haertung
    assert "--cap-drop=ALL\n" in haertung
    assert pfade.splitlines() == ["/config ro", "/srv/sftp/psagent rw"]
    for probe in PROBES:
        assert 'source "$deploy/probe/sftp-vorlage.sh"\n' in probe.read_text(), probe.name
