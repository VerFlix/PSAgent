"""Altdaten auf dem Server übernehmen: `deploy/altdaten-import.sh` (#223), mit falschem Docker.

Echt durchgespielt wird der Ablauf in der CI (`deploy/probe/sicherungsprobe.sh`, Schritt 6).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
SCRIPT = DEPLOY / "altdaten-import.sh"


@pytest.fixture
def host(tmp_path: Path) -> Path:
    """Server mit falschem `docker` und `chgrp`; der Ordner `alt` enthält nur leere Dateien."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = Path(__file__).with_name("deploy_fake_docker.py")
    (bin_dir / "docker").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n')
    (bin_dir / "chgrp").write_text('#!/bin/sh\necho "$@" >> "$FAKE_CHGRP"\n')
    for tool in ("docker", "chgrp"):
        (bin_dir / tool).chmod(0o755)
    (tmp_path / "alt" / "GAL").mkdir(parents=True)
    for name in ("psa.db", "psa_archiv.db", "GAL/anleitung.pdf"):
        (tmp_path / "alt" / name).touch(mode=0o644)
    return tmp_path


def run(host: Path, *args: str, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    log = host / "aufrufe.jsonl"
    log.touch()
    result = subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT), *args],  # noqa: S607
        env={
            "PATH": f"{host / 'bin'}:/usr/bin:/bin",
            "FAKE_LOG": str(log),
            "FAKE_CHGRP": str(host / "chgrp.log"),
            "FAKE_IMPORT": "# Importbericht\n",
            **env,
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return result, [" ".join(json.loads(line)["args"]) for line in log.read_text().splitlines()]


def reports(host: Path) -> list[Path]:
    return sorted(host.glob("alt-*.md"))


def test_script_is_valid_bash_and_executable() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)  # noqa: S603, S607
    assert os.access(SCRIPT, os.X_OK)


@pytest.mark.parametrize("mode", ["--probelauf", "--import"])
def test_runs_in_its_own_container_with_read_only_folder(host: Path, mode: str) -> None:
    folder = host / "alt"

    result, [call] = run(host, str(folder), mode)

    assert result.returncode == 0, result.stderr
    assert call == (
        f"compose --project-directory {DEPLOY} --env-file /etc/psagent/image.env "
        f"run --rm -T -v {folder}:/altdaten:ro app python manage.py legacy_import /altdaten"
        + (" --probelauf" if mode == "--probelauf" else "")
    )
    [report] = reports(host)
    assert report.name.startswith(f"alt-{mode.removeprefix('--')}-")
    assert report.read_text() == "# Importbericht\n"
    assert report.stat().st_mode & 0o777 == 0o600
    assert ("Import-Siegel" in result.stdout) is (mode == "--import")


def test_only_the_app_group_may_read_the_copies(host: Path) -> None:
    folder = host / "alt"

    run(host, str(folder), "--probelauf")

    assert (host / "chgrp.log").read_text() == f"-R 10001 {folder}\n"
    assert (folder / "psa.db").stat().st_mode & 0o777 == 0o640
    assert (folder / "GAL").stat().st_mode & 0o777 == 0o750


@pytest.mark.parametrize("args", [[], ["alt"], ["alt", "--echt"], ["alt", "--import", "mehr"]])
def test_mode_must_be_named(host: Path, args: list[str]) -> None:
    """Ohne Angabe wird nie importiert; der Aufruf erklärt sich."""
    result, calls = run(host, *args)

    assert result.returncode == 2
    assert "--probelauf" in result.stderr and "--import" in result.stderr
    assert calls == []


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("steuer.xlsx", "gehört nicht hierher"),
        (".bashrc", "gehört nicht hierher"),
        ("psa.db-journal", "Altsystem war beim Kopieren offen"),
        ("psa.db-wal", "Altsystem war beim Kopieren offen"),
    ],
)
def test_wrong_folder_is_left_alone(host: Path, name: str, message: str) -> None:
    (host / "alt" / name).touch()

    result, calls = run(host, str(host / "alt"), "--import")

    assert result.returncode == 1 and message in result.stderr
    assert calls == [] and not (host / "chgrp.log").exists() and reports(host) == []


def test_folder_without_database_or_with_links_is_refused(host: Path) -> None:
    result, calls = run(host, str(host / "bin"), "--import")
    assert result.returncode == 1 and "fehlt psa.db" in result.stderr and calls == []

    (host / "alt" / "GAL" / "verweis.pdf").symlink_to("/etc/hostname")
    result, calls = run(host, str(host / "alt"), "--import")
    assert result.returncode == 1 and "Verknüpfungen" in result.stderr and calls == []


def test_failed_import_leaves_no_report(host: Path) -> None:
    result, _ = run(host, str(host / "alt"), "--import", FAKE_FAIL="legacy_import")

    assert result.returncode == 1
    assert "Datenbank ist unverändert" in result.stderr
    assert reports(host) == []


def test_ci_plays_the_import_through() -> None:
    probe = (DEPLOY / "probe" / "sicherungsprobe.sh").read_text()

    assert "legacy_testdb" in probe  # nur künstliche Altdaten (CLAUDE.md, Regel 1)
    for mode in ("--probelauf", "--import"):
        assert f'altdaten-import.sh" "$altdaten" {mode}' in probe
