"""`deploy/datenbankbenutzer.sh` (#169): App-Benutzer anlegen, Passwort setzen, Rechte vergeben,
prüfen. Hier mit falschem `docker`; die Rechte selbst prüft `tests/core/test_datenbankrechte.py`
gegen die Testdatenbank, alles zusammen der CI-Job „Sicherung und Wiederherstellung (Probe)“.
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests import deploy_sftp_target as target

V2 = Path(__file__).resolve().parents[1]
SCRIPT = V2 / "deploy" / "datenbankbenutzer.sh"
SQL = V2 / "deploy" / "datenbankbenutzer.sql"
FAKE = Path(__file__).with_name("deploy_fake_docker.py")
APP_PASSWORD = target.APP_PASSWORD
OWNER_PASSWORD = target.OWNER_PASSWORD
APP_ENV = f"POSTGRES_USER=psagent_app\nPOSTGRES_PASSWORD={APP_PASSWORD}\nPOSTGRES_HOST=db\n"


@pytest.fixture
def host(tmp_path: Path) -> Path:
    """Server mit /etc/psagent wie nach dem Umstieg (psagent.env und db.env)."""
    target.install(tmp_path)
    (tmp_path / "etc" / "image.env").write_text("PSAGENT_IMAGE_TAG=sha-" + "c" * 40 + "\n")
    wrapper = tmp_path / "bin" / "docker"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    wrapper.chmod(0o755)
    return tmp_path


def run(base: Path, *args: str, **env: str) -> tuple[subprocess.CompletedProcess[str], list[Any]]:
    log = base / "aufrufe.jsonl"
    log.touch()
    result = subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT), *args],  # noqa: S607
        env={
            "PATH": f"{base / 'bin'}:/usr/bin:/bin",
            "FAKE_LOG": str(log),
            "PSAGENT_ETC": str(base / "etc"),
            "FAKE_APP_ENV": APP_ENV,
            **env,
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    return result, calls


def assert_passwords_never_leave_stdin(
    result: subprocess.CompletedProcess[str], calls: Any
) -> None:
    for password in (APP_PASSWORD, OWNER_PASSWORD):
        assert password not in result.stdout + result.stderr
        for call in calls:
            assert password not in " ".join(call["args"])
    for call in calls:
        assert OWNER_PASSWORD not in call["stdin"]


# --- Einrichten ---


def test_creates_role_sets_password_and_grants_rights(host: Path) -> None:
    result, calls = run(host)

    assert result.returncode == 0, result.stderr
    psql = ["exec", "-T", "-u", "postgres", "db", "psql", "-v", "ON_ERROR_STOP=1"]
    rights = next(call for call in calls if call["stdin"] == SQL.read_text())
    assert " ".join(psql) in " ".join(rights["args"])
    password = next(call for call in calls if "\\password psagent_app" in call["args"])
    assert " ".join(psql) in " ".join(password["args"])
    # psql verschlüsselt das Passwort selbst (SCRAM); es kommt nur über die Standardeingabe.
    assert password["stdin"] == f"{APP_PASSWORD}\n{APP_PASSWORD}\n"
    assert calls.index(rights) < calls.index(password)
    assert_passwords_never_leave_stdin(result, calls)


def test_refuses_without_owner_file(host: Path) -> None:
    (host / "etc" / "db.env").unlink()

    result, calls = run(host)

    assert result.returncode == 1
    assert "db.env fehlt" in result.stderr
    assert calls == []


def test_refuses_while_the_app_still_has_the_owner_password(host: Path) -> None:
    """Vor dem Umstieg steht das Passwort des Besitzers in psagent.env; dann nichts tun."""
    (host / "etc" / "db.env").write_text(f"POSTGRES_PASSWORD={APP_PASSWORD}\n")

    result, calls = run(host)

    assert result.returncode == 1
    assert "Passwort des Besitzers" in result.stderr
    assert calls == []


@pytest.mark.parametrize("name", ["psagent.env", "db.env"])
def test_refuses_without_password(host: Path, name: str) -> None:
    path = host / "etc" / name
    path.write_text(
        "".join(
            line + "\n"
            for line in path.read_text().splitlines()
            if not line.startswith("POSTGRES_PASSWORD=")
        )
    )

    result, calls = run(host)

    assert result.returncode == 1
    assert f"POSTGRES_PASSWORD fehlt in {name}" in result.stderr
    assert calls == []


def test_unknown_option_is_rejected(host: Path) -> None:
    result, calls = run(host, "--alles")

    assert result.returncode == 2
    assert calls == []


# --- Prüfen ---


def test_check_passes_for_the_app_user(host: Path) -> None:
    result, calls = run(host, "--pruefen")

    assert result.returncode == 0, result.stderr
    assert "Datenbankbenutzer in Ordnung" in result.stdout
    commands = [" ".join(call["args"]) for call in calls]
    assert any(
        command.endswith("exec -T app python manage.py datenbankrechte_pruefen")
        for command in commands
    )
    assert not any("psql" in command for command in commands)  # prüft nur, ändert nichts
    assert_passwords_never_leave_stdin(result, calls)


@pytest.mark.parametrize(
    ("app_env", "message"),
    [
        (f"POSTGRES_USER=psagent\nPOSTGRES_PASSWORD={OWNER_PASSWORD}\n", "als psagent"),
        (
            f"POSTGRES_USER=psagent_app\nPOSTGRES_PASSWORD={OWNER_PASSWORD}\n",
            "Passwort des Besitzers",
        ),
        (
            f"POSTGRES_USER=psagent_app\nPOSTGRES_PASSWORD=alt\nX={OWNER_PASSWORD}\n",
            "Passwort des Besitzers",
        ),
        ("POSTGRES_USER=psagent_app\nPOSTGRES_PASSWORD=alt\n", "neu erstellen"),
    ],
)
def test_check_finds_a_wrong_app_container(host: Path, app_env: str, message: str) -> None:
    result, calls = run(host, "--pruefen", FAKE_APP_ENV=app_env)

    assert result.returncode == 1
    assert message in result.stderr
    assert_passwords_never_leave_stdin(result, calls)


def test_check_fails_when_the_rights_are_wrong(host: Path) -> None:
    result, _ = run(host, "--pruefen", FAKE_FAIL="datenbankrechte_pruefen")

    assert result.returncode == 1
    assert "Rechte" in result.stderr
