"""Prüfung des SFTP-Ziels der Sicherung vom Server aus (#177).

Festlegung (Felix, 06.12.2026): Der Server prüft vor jeder Sicherung und stündlich (Zustand) den
Fingerabdruck des Host-Schlüssels von Unraid. WAL-G prüft ihn nicht; belegt ein anderer Prozess auf
Unraid Port 822, während der Container steht, ginge die (verschlüsselte) Sicherung dorthin.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests import deploy_sftp_target as target

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "sicherungsziel.sh"


@pytest.fixture
def server(tmp_path: Path) -> dict[str, str]:
    """psagent.env wie auf dem Server und ein falsches ssh-keyscan, das Unraid spielt."""
    target.install(tmp_path)
    return {
        "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
        "PSAGENT_ETC": str(tmp_path / "etc"),
        "FAKE_KEYSCAN_ARGS": str(tmp_path / "keyscan-args"),
    }


def run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT)],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def settings(env: dict[str, str]) -> Path:
    return Path(env["PSAGENT_ETC"]) / "psagent.env"


def test_the_right_host_key_passes(server: dict[str, str]) -> None:
    result = run(server)

    assert result.returncode == 0, result.stderr
    assert "Host-Schlüssel passt" in result.stdout


def test_host_and_port_come_from_the_backup_settings(server: dict[str, str]) -> None:
    run(server)

    args = Path(server["FAKE_KEYSCAN_ARGS"]).read_text().split()
    assert args[-1] == target.HOST
    assert args[args.index("-p") + 1] == "822"
    assert args[args.index("-t") + 1] == "ed25519"


def test_another_host_key_is_reported(server: dict[str, str], tmp_path: Path) -> None:
    """Ein untergeschobenes Ziel hat einen anderen Schlüssel."""
    other = target.make_key(tmp_path, "fremd")

    result = run({**server, "FAKE_KEY": other.public})

    assert result.returncode == 1
    assert "falscher Host-Schlüssel" in result.stderr
    assert other.fingerprint in result.stderr
    assert "docs/runbooks/sicherung.md" in result.stderr


def test_an_unreachable_target_is_reported(server: dict[str, str]) -> None:
    result = run({**server, "FAKE_KEY": ""})

    assert result.returncode == 1
    assert f"nicht erreichbar ({target.HOST}:822)" in result.stderr


@pytest.mark.parametrize("name", ["PSAGENT_SFTP_FINGERABDRUCK", "WALG_SSH_PREFIX", "SSH_PORT"])
def test_missing_settings_are_reported(server: dict[str, str], name: str) -> None:
    lines = settings(server).read_text().splitlines()
    settings(server).write_text("".join(f"{line}\n" for line in lines if not line.startswith(name)))

    result = run(server)

    assert result.returncode == 1
    assert name in result.stderr


def test_the_last_value_counts_like_in_docker_compose(server: dict[str, str]) -> None:
    with settings(server).open("a") as file:
        file.write("PSAGENT_SFTP_FINGERABDRUCK=SHA256:veraltet\n")

    assert run(server).returncode == 1


@pytest.mark.parametrize("quote", ['"', "'"])
def test_quoted_values_are_read_like_in_docker_compose(server: dict[str, str], quote: str) -> None:
    lines = settings(server).read_text().splitlines()
    settings(server).write_text(
        "".join(f"{line.replace('=', '=' + quote, 1)}{quote}\n" for line in lines)
    )

    result = run(server)

    assert result.returncode == 0, result.stderr


def test_secrets_from_the_settings_are_never_printed(
    server: dict[str, str], tmp_path: Path
) -> None:
    """Das Skript liest nur seine drei Werte, statt die Datei mit Geheimnissen auszuführen."""
    other = target.make_key(tmp_path, "fremd")

    for env in (server, {**server, "FAKE_KEY": other.public}):
        result = run(env)
        assert "geheim" not in result.stdout + result.stderr


def test_every_value_it_reads_is_in_the_example() -> None:
    read = set(re.findall(r'"\$\(wert ([A-Z_]+)\)"', SCRIPT.read_text()))
    example = (SCRIPT.parent / "psagent.env.example").read_text()

    assert read == {"WALG_SSH_PREFIX", "SSH_PORT", "PSAGENT_SFTP_FINGERABDRUCK"}
    for name in read:
        assert re.search(rf"^{name}=", example, re.MULTILINE), name
    assert "PSAGENT_SFTP_FINGERABDRUCK=<SHA256:" in example
    assert "WALG_SSH_PREFIX=ssh://<unraid>.<tailnet>.ts.net/psagent\n" in example
    assert "SSH_PORT=822\n" in example


def test_script_is_valid_bash_and_executable() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)  # noqa: S603, S607
    assert os.access(SCRIPT, os.X_OK)
