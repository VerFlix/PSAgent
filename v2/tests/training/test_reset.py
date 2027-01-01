"""Zurücksetzen (#226): löscht nur, wenn beide Merkmale da sind. Sonst bleibt alles, wie es ist."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from io import StringIO
from pathlib import Path
from typing import Any

import psycopg
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import override_settings

from accounts.models import Role, User
from training import reset, state
from training.accounts import ACCOUNTS

V2 = Path(__file__).resolve().parents[2]
SETTING_MISSING = "PSAGENT_TRAINING=1 fehlt"
MARK_MISSING = "nicht als Übung markiert"


def run(*args: str) -> str:
    out = StringIO()
    call_command(*args, stdout=out)
    return out.getvalue()


@pytest.fixture
def no_wipe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Falls die Prüfung versagt: Der Test scheitert, statt die Testdatenbank zu leeren."""

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Die Datenbank wäre gelöscht worden.")

    monkeypatch.setattr("training.reset.call_command", refuse)
    monkeypatch.setattr("training.reset._clear", refuse)


CASES = [
    (False, False, [SETTING_MISSING, MARK_MISSING]),
    (False, True, [SETTING_MISSING]),
    (True, False, [MARK_MISSING]),
]


@pytest.fixture(params=CASES, ids=["nichts", "nur-Marke", "nur-Einstellung"])
def incomplete(request: pytest.FixtureRequest, db: None) -> Iterator[list[str]]:
    setting, mark, messages = request.param
    if mark:
        request.getfixturevalue("marked")
    with override_settings(PSAGENT_TRAINING=setting):
        yield messages


@pytest.mark.parametrize("args", [(), ("--pruefen",)])
def test_command_refuses_when_one_sign_is_missing(
    incomplete: list[str], no_wipe: None, tmp_path: Path, args: tuple[str, ...]
) -> None:
    User.objects.create_user(username="bleibt", role=Role.VIEWER)
    (tmp_path / "foto.jpg").touch()

    with override_settings(MEDIA_ROOT=tmp_path), pytest.raises(CommandError) as error:
        run("uebung_zuruecksetzen", *args)

    for message in incomplete:
        assert message in str(error.value)
    assert "nichts gelöscht" in str(error.value)
    assert User.objects.filter(username="bleibt").exists()
    assert (tmp_path / "foto.jpg").exists()


def test_deleting_itself_checks_again(incomplete: list[str], no_wipe: None) -> None:
    """Auch ohne den Befehl davor löscht `wipe` nie ohne beide Merkmale."""
    User.objects.create_user(username="bleibt", role=Role.VIEWER)

    with pytest.raises(state.TrainingError):
        reset.wipe()

    assert User.objects.filter(username="bleibt").exists()


def test_accounts_are_refused_as_well(incomplete: list[str]) -> None:
    with pytest.raises(CommandError, match="keine Übungsinstanz"):
        run("uebung_konten")

    assert not User.objects.exists()


def test_checking_with_both_signs_deletes_nothing(
    marked: None, training: None, no_wipe: None
) -> None:
    User.objects.create_user(username="bleibt", role=Role.VIEWER)

    assert "Einstellung und Marke sind da" in run("uebung_zuruecksetzen", "--pruefen")
    assert User.objects.filter(username="bleibt").exists()


# --- Marke ---


def test_only_an_empty_database_gets_the_mark(training: None, db: None) -> None:
    User.objects.create_user(username="echt", role=Role.VIEWER)

    with pytest.raises(CommandError, match="enthält schon Daten"):
        run("uebung_markieren")

    assert not state.marked()


def test_no_mark_without_the_setting(db: None) -> None:
    with pytest.raises(CommandError, match="PSAGENT_TRAINING=1 fehlt"):
        run("uebung_markieren")

    assert not state.marked()


def test_marking_twice_is_harmless(training: None, db: None) -> None:
    run("uebung_markieren")
    User.objects.create_user(username="uebung", role=Role.VIEWER)

    assert "schon" in run("uebung_markieren")
    assert state.marked()


def test_another_comment_is_no_mark(training: None, db: None) -> None:
    with connection.cursor() as cursor:
        name = connection.ops.quote_name(connection.settings_dict["NAME"])
        cursor.execute(f"COMMENT ON DATABASE {name} IS 'Übungsinstanz'")

    assert not state.marked()


def test_the_app_user_cannot_set_the_mark(training: None, db: None) -> None:
    """Die laufende App ist nicht Besitzer der Datenbank (#169)."""
    with connection.cursor() as cursor:
        cursor.execute("CREATE ROLE uebung_fremd")
        cursor.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO uebung_fremd")
        cursor.execute("SET LOCAL ROLE uebung_fremd")

        with pytest.raises(CommandError, match="Nicht markiert"), connection.cursor():
            run("uebung_markieren")


# --- Konten ---


def test_accounts_for_every_role(training: None, marked: None) -> None:
    out = run("uebung_konten")

    assert {user.role for user in User.objects.all()} == set(Role)
    for username, _, _, role in ACCOUNTS:
        [line] = [line for line in out.splitlines() if f" {username} " in line]
        user = User.objects.get(username=username)
        if role in (Role.ADMIN, Role.PPE_EXPERT):
            # Keine Ausnahme von der YubiKey-Pflicht (#96), auch nicht in der Übung.
            assert "Passwort" not in line and "/einrichten/" in line
            assert user.requires_yubikey and not user.has_usable_password()
        else:
            password = line.rsplit(" ", 1)[1]
            assert len(password) == 19
            assert user.check_password(password)
    assert User.objects.get(username="uebung-psa").has_valid_qualification()


def test_passwords_are_random(training: None, marked: None) -> None:
    passwords = {
        line.rsplit(" ", 1)[1] for line in run("uebung_konten").splitlines() if "Passwort" in line
    }

    assert len(passwords) == 3


# --- Ganzer Ablauf mit eigener Wegwerf-Datenbank ---


@pytest.fixture
def own_database(tmp_path: Path) -> Iterator[dict[str, str]]:
    """Eine eigene Datenbank: Das Leeren lässt sich nicht in der Testdatenbank proben."""
    values = connection.settings_dict
    server = {
        "host": values["HOST"],
        "port": values["PORT"],
        "user": values["USER"],
        "password": values["PASSWORD"],
        "dbname": "postgres",
    }
    name = f"uebungstest_{os.getpid()}"
    with psycopg.connect(**server, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        yield {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "psagent.settings.dev",
            "POSTGRES_DB": name,
            "PSAGENT_TRAINING": "1",
            "PSAGENT_MEDIA_ROOT": str(tmp_path / "media"),
        }
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def manage(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "manage.py", *args],
        cwd=V2,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


COUNT = """
import json
from accounts.models import User
from core.models import ChainLink
from inventory.models import Part
from training import state
print(json.dumps([User.objects.count(), Part.objects.count(), ChainLink.objects.count(),
                  state.marked(), state.is_empty()]))
"""


def count(env: dict[str, str]) -> list[Any]:
    result = manage(env, "shell", "--no-imports", "-c", COUNT)
    assert result.returncode == 0, result.stderr
    counted: list[Any] = json.loads(result.stdout.splitlines()[-1])
    return counted


def test_whole_reset_twice(own_database: dict[str, str], tmp_path: Path) -> None:
    env = own_database
    media = tmp_path / "media"

    def ok(*args: str, **extra: str) -> str:
        result = manage({**env, **extra}, *args)
        assert result.returncode == 0, result.stderr
        return result.stdout

    ok("uebung_markieren")
    seen = []
    for run_number in range(2):
        ok("uebung_zuruecksetzen")
        assert count(env) == [0, 0, 0, True, True]  # `is_empty` sieht jede Tabelle
        assert not media.exists() or not any(media.iterdir())
        source = str(tmp_path / f"alt{run_number}")
        ok("legacy_testdb", "--uebung", "--out", source)
        ok("legacy_import", source)
        ok("uebung_konten")
        (media / "parts").mkdir(parents=True, exist_ok=True)
        (media / "parts" / "foto.jpg").touch()
        seen.append(count(env))

    assert seen[0] == seen[1]
    users, parts, links, *_ = seen[0]
    assert users >= len(ACCOUNTS) and parts >= 60 and links > 0

    # Ohne Einstellung bleibt alles da, obwohl die Datenbank markiert ist.
    refused = manage({**env, "PSAGENT_TRAINING": ""}, "uebung_zuruecksetzen")
    assert refused.returncode != 0 and "nichts gelöscht" in refused.stderr
    assert count(env) == seen[1]
    assert (media / "parts" / "foto.jpg").exists()
