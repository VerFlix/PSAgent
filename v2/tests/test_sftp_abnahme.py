"""Abnahme des SFTP-Ziels vom Server aus (#177).

Festlegung (Felix, 06.12.2026): Nach der Einrichtung auf Unraid und nach jeder Änderung dort prüft
`sftp-abnahme.sh` vom Server aus, was erlaubt und was verboten sein muss, und die Tailscale-Regel.
Gegen den echten Container läuft es in der CI (Sicherungsprobe). Hier mit nachgebildetem `sftp`
und `ssh`: Ohne bestätigten Host-Schlüssel fasst das Skript das Ziel nicht an, und ein zu
großzügiges Ziel fällt durch, statt still zu bestehen.
"""

import os
import socket
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests import deploy_sftp_target as target

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
SCRIPT = DEPLOY / "sftp-abnahme.sh"

# Ein Ziel, das alles erlaubt: sftp gelingt immer, ssh führt jeden Befehl aus.
FAKE_SFTP = """#!/bin/sh
echo "sftp $*" >>"$FAKE_LOG"
sed 's/^/  /' >>"$FAKE_LOG"
exit "${FAKE_RC:-0}"
"""
FAKE_SSH = """#!/bin/sh
echo "ssh $*" >>"$FAKE_LOG"
[ "${FAKE_RC:-0}" = 0 ] || exit "$FAKE_RC"
echo "uid=1004(psagent) gid=100(users)"
"""


@pytest.fixture
def server(tmp_path: Path) -> dict[str, str]:
    """psagent.env und Schlüssel wie auf dem Server, Unraid nachgebildet."""
    target.install(tmp_path)
    (tmp_path / "etc" / "sicherung").mkdir()
    key = tmp_path / "etc" / "sicherung" / "ssh_key"
    subprocess.run(  # noqa: S603
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],  # noqa: S607
        check=True,
    )
    key.chmod(0o640)  # wie auf dem Server (Gruppe postgres); ssh nähme ihn so nicht
    for name, body in {"sftp": FAKE_SFTP, "ssh": FAKE_SSH}.items():
        (tmp_path / "bin" / name).write_text(body)
        (tmp_path / "bin" / name).chmod(0o755)
    return {
        "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
        "PSAGENT_ETC": str(tmp_path / "etc"),
        "PSAGENT_ABNAHME_TEST": "1",
        "PSAGENT_ABNAHME_GESPERRT": "",
        "FAKE_LOG": str(tmp_path / "aufrufe"),
        "TMPDIR": str(tmp_path),
    }


def run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT)],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def calls(env: dict[str, str]) -> str:
    log = Path(env["FAKE_LOG"])
    return log.read_text() if log.exists() else ""


def set_env_value(env: dict[str, str], name: str, value: str | None) -> None:
    path = Path(env["PSAGENT_ETC"]) / "psagent.env"
    lines = [line for line in path.read_text().splitlines() if not line.startswith(f"{name}=")]
    if value is not None:
        lines.append(f"{name}={value}")
    path.write_text("\n".join(lines) + "\n")


def test_script_is_executable_bash() -> None:
    assert os.access(SCRIPT, os.X_OK)
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)  # noqa: S603, S607


def test_wrong_host_key_stops_before_any_contact(server: dict[str, str]) -> None:
    env = {**server, "FAKE_KEY": target.make_key(Path(server["TMPDIR"]), "fremd").public}

    result = run(env)

    assert result.returncode == 1
    assert "falscher Host-Schlüssel" in result.stderr
    assert "ABNAHME ABGEBROCHEN: Host-Schlüssel nicht bestätigt" in result.stderr
    assert calls(env) == ""


def test_unreachable_target_stops_before_any_contact(server: dict[str, str]) -> None:
    env = {**server, "FAKE_KEY": ""}

    result = run(env)

    assert result.returncode == 1
    assert "nicht erreichbar" in result.stderr
    assert calls(env) == ""


@pytest.mark.parametrize(
    ("name", "value", "reason"),
    [
        ("WALG_SSH_PREFIX", None, "WALG_SSH_PREFIX"),
        ("WALG_SSH_PREFIX", f"ssh://{target.HOST}", "keinen Pfad"),
        ("WALG_SSH_PREFIX", f"ssh://{target.HOST}/", "keinen Pfad"),
        ("SSH_USERNAME", None, "SSH_USERNAME fehlt"),
    ],
)
def test_incomplete_settings_stop_before_any_contact(
    server: dict[str, str], name: str, value: str | None, reason: str
) -> None:
    set_env_value(server, name, value)

    result = run(server)

    assert result.returncode == 1
    assert reason in result.stderr
    assert calls(server) == ""


def test_missing_server_key_stops_before_any_contact(server: dict[str, str]) -> None:
    (Path(server["PSAGENT_ETC"]) / "sicherung" / "ssh_key").unlink()

    result = run(server)

    assert result.returncode == 1
    assert "ssh_key fehlt" in result.stderr
    assert calls(server) == ""


@pytest.mark.skipif(os.geteuid() == 0, reason="läuft als root")
def test_needs_root(server: dict[str, str]) -> None:
    env = {key: value for key, value in server.items() if key != "PSAGENT_ABNAHME_TEST"}

    result = run(env)

    assert result.returncode == 1
    assert "Als root" in result.stderr
    assert calls(env) == ""


def test_a_permissive_target_fails_every_forbidden_check(server: dict[str, str]) -> None:
    result = run(server)

    assert result.returncode == 1, result.stdout
    assert "ABNAHME BESTANDEN" not in result.stdout
    assert "mindestens eine Prüfung ist gescheitert" in result.stderr
    for check in [
        "Die zurückgeholte Datei weicht ab.",
        "Schreiben in / ging durch",
        "Wechsel nach /etc ging durch",
        "Symlink ging durch",
        "Hardlink ging durch",
        "Befehl id lief",
        "Terminal nicht abgewiesen",
        "Weiterleitung nicht abgewiesen",
        "Passwort nicht abgewiesen",
        "fremder Schlüssel nicht abgewiesen",
        "root nicht abgewiesen",
    ]:
        assert f"FEHLER  {check}" in result.stdout, check


def test_ssh_only_trusts_the_confirmed_host_key_and_a_private_copy_of_the_key(
    server: dict[str, str],
) -> None:
    run(server)

    log = calls(server)
    sftp = next(line for line in log.splitlines() if line.startswith("sftp "))
    assert "-F /dev/null" in sftp
    assert "StrictHostKeyChecking=yes" in sftp
    assert "GlobalKnownHostsFile=/dev/null" in sftp
    assert "-P 822" in sftp
    assert sftp.endswith(f"psagent@{target.HOST}")
    key = sftp.split(" -i ")[1].split()[0]
    assert key.endswith("/server_key")
    assert key != str(Path(server["PSAGENT_ETC"]) / "sicherung" / "ssh_key")
    # Arbeitsordner mit der Kopie des Schlüssels ist nach dem Lauf weg.
    assert not Path(key).parent.exists()


def test_uses_only_its_own_folder_and_cleans_it_up(server: dict[str, str]) -> None:
    run(server)

    log = calls(server)
    folders = {word for word in log.split() if word.startswith("/psagent/abnahme-")}
    folder = min(folders, key=len)
    assert folder.count("/") == 2
    assert all(path == folder or path.startswith(f"{folder}/") for path in folders)
    assert f"mkdir {folder}" in log
    assert log.rstrip().endswith(f"-rmdir {folder}")


@pytest.fixture
def open_port() -> Iterator[int]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        yield listener.getsockname()[1]


def test_open_ports_on_unraid_count_as_failure(server: dict[str, str], open_port: int) -> None:
    set_env_value(server, "WALG_SSH_PREFIX", "ssh://127.0.0.1/psagent")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = probe.getsockname()[1]  # gebunden, aber ohne listen: Verbindung abgewiesen
        env = {**server, "PSAGENT_ABNAHME_GESPERRT": f"{open_port} {closed}"}

        result = run(env)

    assert f"FEHLER  Port {open_port} ist vom Server aus erreichbar" in result.stdout
    assert f"ok      Port {closed} zu" in result.stdout


def test_backup_probe_runs_the_acceptance_against_the_real_container() -> None:
    probe = (DEPLOY / "probe" / "sicherungsprobe.sh").read_text()
    assert '"$deploy/sftp-abnahme.sh" || die' in probe
