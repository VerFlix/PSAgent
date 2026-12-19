"""Veröffentlichung des SFTP-Images für Unraid (#177).

Festlegungen (Felix, 06.12.2026): In der Unraid-Vorlage steht `:stable`, nicht ein fester Digest.
Den Hinweis auf ein neues Image gibt ein GitHub-Issue. Gebaut wird wöchentlich, nach Merges mit
Änderungen am Image und von Hand; veröffentlicht nur, wenn sich Pakete oder Konfiguration geändert
haben, und nur das Image, das die Probe geprüft hat.
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

V2 = Path(__file__).resolve().parents[1]
REPO = V2.parent
SCRIPT = V2 / "deploy" / "unraid" / "sftp-image.sh"
WORKFLOW = REPO / ".github" / "workflows" / "sftp-image.yml"


def run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT), *args],  # noqa: S607
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


def liste(tmp_path: Path, name: str, *zeilen: str) -> Path:
    path = tmp_path / name
    path.write_text("".join(f"{z}\n" for z in zeilen))
    return path


ALT = ("stand abc", "libc6 2.41-12", "openssh-server 1:10.0p1-7+deb13u3", "tzdata 2026a-1")


# --- Skript ---


def test_script_is_valid_bash_and_executable() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)  # noqa: S603, S607
    assert os.access(SCRIPT, os.X_OK)


def test_package_list_reads_label_and_sorted_packages(tmp_path: Path) -> None:
    fake = tmp_path / "docker"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == image ]]; then echo baum123; exit 0; fi\n'
        "printf 'zlib1g 1\\nlibc6 2\\n'\n"
    )
    fake.chmod(0o755)

    result = run("pakete", "bild", env={"PATH": f"{tmp_path}:{os.environ['PATH']}"})

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["stand baum123", "libc6 2", "zlib1g 1"]


def test_same_lists_mean_nothing_to_publish(tmp_path: Path) -> None:
    result = run("vergleich", str(liste(tmp_path, "alt", *ALT)), str(liste(tmp_path, "neu", *ALT)))

    assert result.returncode == 0
    assert result.stdout == ""


def test_changed_package_is_reported(tmp_path: Path) -> None:
    neu = liste(tmp_path, "neu", *ALT[:3], "tzdata 2026b-1")

    result = run("vergleich", str(liste(tmp_path, "alt", *ALT)), str(neu))

    assert result.returncode == 1
    assert result.stdout.splitlines() == ["- tzdata 2026a-1", "+ tzdata 2026b-1"]


def hinweis(tmp_path: Path, *neu: str, alt: tuple[str, ...] = ALT) -> str:
    result = run(
        "hinweis",
        str(liste(tmp_path, "alt", *alt)),
        str(liste(tmp_path, "neu", *neu)),
        "20261207-abc1234-5",
        "ghcr.io/verflix/psagent-sftp@sha256:" + "a" * 64,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.parametrize(
    "paket",
    ["openssh-server 1:10.0p1-7+deb13u4", "libc6 2.41-13", "libssl3t64 3.5.1-1+deb13u2"],
)
def test_security_relevant_packages_make_the_hint_urgent(tmp_path: Path, paket: str) -> None:
    name = paket.split()[0]
    neu = [z for z in ALT if not z.startswith(name + " ")] + [paket]

    text = hinweis(tmp_path, *neu)

    assert "**Dringend:**" in text
    assert name in text
    assert "48 Stunden" in text


def test_other_packages_are_not_urgent(tmp_path: Path) -> None:
    text = hinweis(tmp_path, *ALT[:3], "tzdata 2026b-1")

    assert "Dringend" not in text
    assert "zwei Wochen" in text


def test_hint_names_tag_digest_update_and_way_back(tmp_path: Path) -> None:
    text = hinweis(tmp_path, *ALT[:3], "tzdata 2026b-1")

    assert "`20261207-abc1234-5`" in text
    assert "@sha256:" + "a" * 64 in text
    assert "„Update“" in text
    assert "sftp-abnahme.sh" in text
    assert "Zurück" in text
    assert "+ tzdata 2026b-1" in text


def test_first_image_asks_to_make_the_package_public(tmp_path: Path) -> None:
    text = hinweis(tmp_path, *ALT, alt=())

    assert "erste" in text
    assert "Public" in text


def test_changed_configuration_is_mentioned(tmp_path: Path) -> None:
    text = hinweis(tmp_path, "stand def", *ALT[1:])

    assert "Konfiguration" in text


# --- Workflow ---


def workflow() -> dict[Any, Any]:
    data = yaml.safe_load(WORKFLOW.read_text())
    assert isinstance(data, dict)
    return data


def triggers() -> dict[str, Any]:
    # PyYAML liest den Schlüssel `on` als True.
    data = workflow()
    value = data.get("on", data.get(True))
    assert isinstance(value, dict)
    return value


def steps() -> list[dict[str, Any]]:
    jobs = workflow()["jobs"]
    assert len(jobs) == 1
    job_steps = next(iter(jobs.values()))["steps"]
    assert isinstance(job_steps, list)
    return job_steps


def step(name_part: str) -> tuple[int, dict[str, Any]]:
    found = [(i, s) for i, s in enumerate(steps()) if name_part in s.get("name", "")]
    assert len(found) == 1, name_part
    return found[0]


def test_weekly_after_merges_and_by_hand() -> None:
    on = triggers()

    cron = on["schedule"][0]["cron"]
    assert re.fullmatch(r"\d+ \d+ \* \* \d", cron)
    assert cron.split()[0] != "0", "Zur vollen Stunde verzögern sich Zeitpläne bei GitHub."
    assert on["push"]["branches"] == ["v2"]
    assert "v2/deploy/unraid/sftp/**" in on["push"]["paths"]
    assert "workflow_dispatch" in on


def test_runs_are_never_cancelled_halfway() -> None:
    """Ein abgebrochener Lauf könnte den Datums-Tag schon gepusht haben, `:stable` aber nicht."""
    concurrency = workflow()["concurrency"]

    assert concurrency["group"] == "sftp-image"
    assert concurrency["cancel-in-progress"] is False


def test_only_the_job_may_write_packages_and_issues() -> None:
    data = workflow()
    job = next(iter(data["jobs"].values()))

    assert data["permissions"] == {"contents": "read"}
    assert job["permissions"] == {"contents": "read", "packages": "write", "issues": "write"}


def test_probe_runs_before_anything_is_published() -> None:
    probe, probe_step = step("Probe")
    vergleich, vergleich_step = step("Vergleich")
    push, push_step = step("Veröffentlichen")
    issue, issue_step = step("Hinweis")

    assert "PSAGENT_SFTP_IMAGE=psagent-sftp:kandidat" in probe_step["run"]
    assert probe < vergleich < push < issue
    assert "refs/heads/v2" in vergleich_step["if"]
    assert push_step["if"] == issue_step["if"] == "steps.vergleich.outputs.neu == 'ja'"


def test_build_uses_a_fresh_base_and_records_the_configuration() -> None:
    _, build = step("Bauen")

    assert "--pull" in build["run"]
    assert "--no-cache" in build["run"]
    assert "org.psagent.sftp.stand" in build["run"]


def test_stable_points_to_the_tested_image() -> None:
    """`:stable` wird erst nach dem Datums-Tag gesetzt und danach gegen dessen Digest geprüft."""
    _, push = step("Veröffentlichen")
    run_text = push["run"]

    assert run_text.index(':$tag"') < run_text.index(':stable"')
    assert "imagetools inspect" in run_text
    assert '[[ "$stable" == "$digest" ]]' in run_text


# --- Dockerfile ---


def test_image_takes_current_security_updates() -> None:
    """Ohne upgrade blieben Basis-Pakete wie glibc bis zu einem Monat auf altem Stand."""
    dockerfile = (V2 / "deploy" / "unraid" / "sftp" / "Dockerfile").read_text()

    assert "apt-get upgrade -y" in dockerfile
