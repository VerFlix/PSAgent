"""Betriebsskripte auf der Übungsinstanz (#226), mit falschem Docker.

Echt spielt es die CI durch (`deploy/probe/sicherungsprobe.sh`).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests import deploy_sftp_target as target

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
FAKE = DEPLOY.parent / "tests" / "deploy_fake_docker.py"
RESET = "uebung-zuruecksetzen.sh"
MARK = "manage.py uebung_markieren"
CHECK = "manage.py uebung_zuruecksetzen --pruefen"
WIPE = "manage.py uebung_zuruecksetzen"


@pytest.fixture
def host(tmp_path: Path) -> Path:
    """Gerät mit falschem `docker`; Besitzer und Gruppen ändert hier niemand."""
    target.install(tmp_path)
    (tmp_path / "etc" / "image.env").write_text("PSAGENT_IMAGE_TAG=sha-" + "c" * 40 + "\n")
    tools = {
        "docker": f'exec "{sys.executable}" "{FAKE}" "$@"',
        "chgrp": "true",
        "chown": "true",
        "install": 'for last; do :; done; mkdir -p "$last"',
        "curl": 'echo "$@" >> "$FAKE_CURL"',
    }
    for name, body in tools.items():
        (tmp_path / "bin" / name).write_text(f"#!/bin/sh\n{body}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    return tmp_path


def switch(host: Path, line: str) -> None:
    with (host / "etc" / "psagent.env").open("a") as file:
        file.write(line + "\n")


def run(
    host: Path, script: str, *args: str, **env: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    log = host / "aufrufe.jsonl"
    log.touch()
    result = subprocess.run(  # noqa: S603
        ["bash", str(DEPLOY / script), *args],  # noqa: S607
        env={
            "PATH": f"{host / 'bin'}:/usr/bin:/bin",
            "FAKE_LOG": str(log),
            "FAKE_CURL": str(host / "curl.log"),
            "FAKE_IMPORT": "# Importbericht\n",
            "PSAGENT_ETC": str(host / "etc"),
            "PSAGENT_VAR": str(host / "var"),
            **env,
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return result, [" ".join(json.loads(line)["args"]) for line in log.read_text().splitlines()]


@pytest.mark.parametrize("script", ["uebung.sh", RESET])
def test_scripts_are_valid_bash_and_executable(script: str) -> None:
    subprocess.run(["bash", "-n", str(DEPLOY / script)], check=True)  # noqa: S603, S607
    assert os.access(DEPLOY / script, os.X_OK)


@pytest.mark.parametrize(
    ("line", "on"),
    [
        ("PSAGENT_TRAINING=1", True),
        ("PSAGENT_TRAINING=1  ", True),
        ("PSAGENT_TRAINING=1 # Ersatzgerät", True),
        ('PSAGENT_TRAINING="1"', True),
        ("PSAGENT_TRAINING='1' # Ersatzgerät", True),
        ("PSAGENT_TRAINING=1\r", True),
        ("PSAGENT_TRAINING = 1", True),
        ("export PSAGENT_TRAINING=1", True),
        ("PSAGENT_TRAINING: 1", True),
        ("PSAGENT_TRAINING=1#x", False),
        ("PSAGENT_TRAINING=1\nPSAGENT_TRAINING=", False),
        ("PSAGENT_TRAINING=10", False),
        ("PSAGENT_TRAINING= # 1", False),
        ("XPSAGENT_TRAINING=1", False),
    ],
)
def test_scripts_read_the_switch_like_docker_compose(host: Path, line: str, on: bool) -> None:
    switch(host, line)

    result, _ = run(host, "uebung.sh")

    assert (result.returncode == 0) is on


@pytest.mark.parametrize(
    "line", ["", "PSAGENT_TRAINING=", "PSAGENT_TRAINING=0", "#PSAGENT_TRAINING=1"]
)
@pytest.mark.parametrize("args", [(), ("--einrichten",)])
def test_reset_touches_nothing_without_the_setting(
    host: Path, line: str, args: tuple[str, ...]
) -> None:
    switch(host, line)

    result, calls = run(host, RESET, *args)

    assert result.returncode == 1
    assert "nichts geändert" in result.stderr and "PSAGENT_TRAINING=1" in result.stderr
    assert calls == []


def test_reset_touches_nothing_without_the_mark(host: Path) -> None:
    """Der Befehl in der Datenbank sagt Nein: Die App läuft weiter, nichts ist gelöscht."""
    switch(host, "PSAGENT_TRAINING=1")
    (host / "var" / "uebung").mkdir(parents=True)

    result, calls = run(host, RESET, FAKE_FAIL=CHECK)

    assert result.returncode == 1 and "nichts geändert" in result.stderr
    assert [call for call in calls if " stop " in call or call.endswith(WIPE)] == []
    assert calls[-1].endswith(CHECK)
    assert (host / "var" / "uebung").exists()


def test_first_time_needs_an_empty_database(host: Path) -> None:
    switch(host, "PSAGENT_TRAINING=1")

    result, calls = run(host, RESET, "--einrichten", FAKE_FAIL=MARK)

    assert result.returncode == 1 and "nichts geändert" in result.stderr
    assert calls[-1].endswith(MARK)


def order(calls: list[str], *parts: str) -> list[int]:
    return [next(i for i, call in enumerate(calls) if part in call) for part in parts]


@pytest.mark.parametrize("args", [(), ("--einrichten",)])
def test_reset_runs_all_steps_in_order(host: Path, args: tuple[str, ...]) -> None:
    switch(host, "PSAGENT_TRAINING=1")

    result, calls = run(host, RESET, *args)

    assert result.returncode == 0, result.stderr
    wipe = next(i for i, call in enumerate(calls) if call.endswith(WIPE))
    steps = order(calls, CHECK, " stop app")
    later = order(calls, "psagent_app", "legacy_testdb --uebung", "--probelauf")
    accounts, start = order(calls, "uebung_konten", "up -d --wait app")
    imported = next(i for i, c in enumerate(calls) if c.endswith("/bericht/bericht.md"))
    sequence = [*steps, wipe, *later, imported, accounts, start]
    assert sequence == sorted(sequence), calls
    assert any(MARK in call for call in calls) is bool(args)
    # Geleert wird als Besitzer, und nur der eigene Medienordner ist eingehängt.
    assert " migrate python" in calls[wipe]
    assert f"-v {host}/var/media:/var/lib/psagent/media" in calls[wipe]
    assert not (host / "var" / "uebung" / "altdaten").exists()
    assert len(list((host / "var" / "uebung").glob("altdaten-*.md"))) == 2


def test_failed_step_is_named_and_the_app_stays_down(host: Path) -> None:
    switch(host, "PSAGENT_TRAINING=1")

    result, calls = run(host, RESET, FAKE_FAIL="legacy_testdb")

    assert result.returncode != 0
    assert "Aufruf wiederholen" in result.stderr
    assert not any("up -d --wait app" in call for call in calls)


def test_unknown_option_is_rejected(host: Path) -> None:
    switch(host, "PSAGENT_TRAINING=1")

    result, calls = run(host, RESET, "--echt")

    assert result.returncode == 2 and "--einrichten" in result.stderr
    assert calls == []


def test_no_backup_from_the_training_instance(host: Path) -> None:
    switch(host, "PSAGENT_TRAINING=1")

    result, calls = run(host, "sicherung.sh")

    assert result.returncode == 0 and "keine Sicherung" in result.stderr
    assert calls == []


@pytest.mark.parametrize("training", [True, False])
def test_no_message_from_the_training_instance(host: Path, training: bool) -> None:
    """Gegenprobe ohne die Einstellung: Dann meldet dasselbe Gerät."""
    (host / "etc" / "monitoring.env").write_text(
        "PSAGENT_PUSH_SICHERUNG=https://kuma.example.org/api/push/abc\n"
    )
    switch(host, f"PSAGENT_TRAINING={int(training)}")

    result, _ = run(
        host, "melden.sh", "sicherung", "psagent-sicherung.service", SERVICE_RESULT="success"
    )

    assert result.returncode == 0
    assert (host / "curl.log").exists() is not training


def test_real_data_never_comes_to_the_training_instance(host: Path) -> None:
    switch(host, "PSAGENT_TRAINING=1")
    (host / "etc" / "sicherung").mkdir(exist_ok=True)
    (host / "etc" / "sicherung" / "public.asc").touch()
    (host / "privat.asc").touch()

    result, calls = run(host, "wiederherstellen.sh", "--probe", str(host / "privat.asc"))

    assert result.returncode != 0 and "nie echte Daten" in result.stderr
    assert calls == []


@pytest.mark.parametrize(("value", "sent"), [("1", False), ("0", True), ("", True), (None, True)])
def test_database_log_leaves_only_the_real_instance(
    host: Path, value: str | None, sent: bool
) -> None:
    """PostgreSQL führt `archive_command` mit `sh` und der Umgebung des Containers aus."""
    command = yaml.safe_load((DEPLOY / "compose.yaml").read_text())["services"]["db"]["command"]
    [line] = [part for part in command if part.startswith("archive_command=")]
    shell = line.removeprefix("archive_command=").replace("$$", "$").replace("%p", "pg_wal/1")
    (host / "bin" / "wal-g").write_text('#!/bin/sh\necho "$@" > "$FAKE_CURL"\n')
    (host / "bin" / "wal-g").chmod(0o755)
    env = {"PATH": f"{host / 'bin'}:/usr/bin:/bin", "FAKE_CURL": str(host / "walg.log")}
    if value is not None:
        env["PSAGENT_TRAINING"] = value

    result = subprocess.run(["sh", "-c", shell], env=env, check=False)  # noqa: S603, S607

    assert result.returncode == 0
    assert (host / "walg.log").exists() is sent
