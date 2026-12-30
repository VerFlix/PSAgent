"""Verpasste Timer nach dem Hochfahren (#195): warten.sh vor den Timer-Diensten.

Beim ersten Neustart-Test startete psagent-zustand.service (Persistent=true) direkt nach Docker,
bevor app und db gesund waren und Tailscale verbunden war: Fehlalarm, der nicht einmal ankam.
Im Betrieb darf nichts warten (monitoring.md, Abschnitt 4: gestoppte App sofort rot).
"""

import configparser
import os
import shutil
import subprocess
from pathlib import Path

import pytest

V2 = Path(__file__).resolve().parents[1]
DEPLOY = V2 / "deploy"
SYSTEMD = DEPLOY / "systemd"
SCRIPT = DEPLOY / "warten.sh"
BASH = shutil.which("bash") or "/bin/bash"
PRE = "-/opt/psagent/v2/deploy/warten.sh"
HOST = "unraid.example.ts.net"

# Gibt für einen Container „starting“ zurück, bis er FAKE_BEREIT_NACH-mal gefragt wurde.
FAKE_DOCKER = """#!/bin/sh
echo "docker $*" >>"$FAKE_LOG"
for name; do :; done
[ "$name" = "${FAKE_FEHLT:-}" ] && exit 1
if [ "$(grep -c " $name\\$" "$FAKE_LOG")" -ge "${FAKE_BEREIT_NACH:-1}" ]; then
    echo healthy
else
    echo starting
fi
"""
# Löst erst beim FAKE_DNS_NACH-ten Aufruf auf.
FAKE_GETENT = """#!/bin/sh
echo "getent $*" >>"$FAKE_LOG"
[ "$(grep -c '^getent ' "$FAKE_LOG")" -ge "${FAKE_DNS_NACH:-1}" ]
"""
# Simulierte Uhr: Nur sleep stellt SECONDS weiter (nach unset zählt Bash nicht mehr selbst mit).
# Mit der echten Uhr hinge die Zahl der Runden vom Rechner und vom Startzeitpunkt ab: SECONDS
# zählt volle Uhrsekunden, eine Frist von 1 s dauert also irgendetwas zwischen 0 und 1 s.
FAKE_CLOCK = """unset SECONDS
SECONDS=0
sleep() { SECONDS=$((SECONDS + $1)); }
"""


def unit(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    parser.read(path)
    return parser


def service_of(timer: Path) -> Path:
    target = unit(timer)["Timer"]["Unit"]
    if target.startswith("psagent-befehl@"):
        return SYSTEMD / "psagent-befehl@.service"
    return SYSTEMD / target


# --- Units ---


def test_every_timer_catches_up_and_its_service_waits_after_boot() -> None:
    timers = sorted(SYSTEMD.glob("psagent-*.timer"))
    assert len(timers) == 7

    for timer in timers:
        assert unit(timer)["Timer"]["Persistent"] == "true", timer.name
        assert unit(service_of(timer))["Service"]["ExecStartPre"] == PRE, timer.name


@pytest.mark.parametrize(
    "name", ["psagent-sicherung.service", "psagent-zustand.service", "psagent-befehl@.service"]
)
def test_service_runs_after_tailscale_without_depending_on_it(name: str) -> None:
    """Nur die Reihenfolge: Ohne Tailscale läuft der Dienst und meldet den Fehler."""
    parsed = unit(SYSTEMD / name)

    assert parsed["Unit"]["After"].split() == ["docker.service", "tailscaled.service"]
    assert parsed["Unit"]["Requires"] == "docker.service"
    for key in ("Requires", "Wants", "BindsTo", "Requisite", "PartOf"):
        assert "tailscale" not in parsed["Unit"].get(key, ""), key
    # oneshot hat keine Startfrist; das Warten (bis 5 Minuten) bricht den Dienst nicht ab
    assert parsed["Service"]["Type"] == "oneshot"
    assert "TimeoutStartSec" not in parsed["Service"]
    assert "TimeoutSec" not in parsed["Service"]


def test_docker_does_not_depend_on_tailscale() -> None:
    """Das Repo liefert keinen Zusatz für docker.service; die Container starten ohne Tailscale."""
    assert not list(SYSTEMD.glob("docker*"))
    for path in SYSTEMD.iterdir():
        assert "docker.service.d" not in path.read_text(), path.name


def test_script_is_valid_bash_and_executable() -> None:
    subprocess.run([BASH, "-n", str(SCRIPT)], check=True)  # noqa: S603
    assert os.access(SCRIPT, os.X_OK)


# --- warten.sh ---


@pytest.fixture
def host(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("docker", FAKE_DOCKER), ("getent", FAKE_GETENT)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "psagent.env").write_text(
        f"POSTGRES_PASSWORD=nur-fuer-den-test\nWALG_SSH_PREFIX='ssh://{HOST}/psagent'\n"
    )
    (tmp_path / "aufrufe.log").touch()
    return tmp_path


@pytest.fixture
def fake_clock(tmp_path: Path) -> dict[str, str]:
    """Umgebung für wait(): Bash lädt die simulierte Uhr vor warten.sh, Takt 5 s wie im Betrieb."""
    path = tmp_path / "uhr.bash"
    path.write_text(FAKE_CLOCK)
    return {"BASH_ENV": str(path), "PSAGENT_WARTEN_TAKT": "5"}


def wait(base: Path, uptime: str = "42.17 80.00", **env: str) -> subprocess.CompletedProcess[str]:
    (base / "uptime").write_text(uptime + "\n")
    return subprocess.run(  # noqa: S603
        [BASH, str(SCRIPT)],
        env={
            "PATH": f"{base / 'bin'}:/usr/bin:/bin",
            "FAKE_LOG": str(base / "aufrufe.log"),
            "PSAGENT_ETC": str(base / "etc"),
            "PSAGENT_UPTIME": str(base / "uptime"),
            "PSAGENT_WARTEN_TAKT": "0.05",
            **env,
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def calls(base: Path) -> list[str]:
    return (base / "aufrufe.log").read_text().splitlines()


def test_does_not_wait_at_long_uptime(host: Path) -> None:
    """Im Betrieb: gestoppte App sofort melden (monitoring.md, Abschnitt 4)."""
    result = wait(host, uptime="600.01 1000.00", FAKE_FEHLT="psagent-app-1")

    assert result.returncode == 0
    assert result.stdout == result.stderr == ""
    assert calls(host) == []


def test_unknown_uptime_counts_as_normal_operation(host: Path) -> None:
    result = wait(host, uptime="", FAKE_FEHLT="psagent-app-1")

    assert result.returncode == 0
    assert calls(host) == []


def test_goes_on_at_once_when_everything_is_ready_after_boot(host: Path) -> None:
    result = wait(host)

    assert result.returncode == 0, result.stderr
    assert result.stdout == result.stderr == ""
    assert calls(host) == [
        "docker inspect --format {{.State.Health.Status}} psagent-app-1",
        "docker inspect --format {{.State.Health.Status}} psagent-db-1",
        f"getent ahosts {HOST}",
    ]


def test_waits_after_boot_until_containers_and_dns_are_ready(
    host: Path, fake_clock: dict[str, str]
) -> None:
    result = wait(host, FAKE_BEREIT_NACH="3", FAKE_DNS_NACH="4", **fake_clock)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert "warte bis zu 300 s (app: starting, db: starting" in result.stdout
    assert "nach 10 s bereit." in result.stdout
    assert sum(line.startswith("getent ") for line in calls(host)) == 4  # vierte Runde


def test_gives_up_after_the_deadline_without_blocking_the_service(
    host: Path, fake_clock: dict[str, str]
) -> None:
    result = wait(
        host,
        PSAGENT_WARTEN_FRIST="20",
        FAKE_BEREIT_NACH="1000",
        FAKE_FEHLT="psagent-db-1",
        **fake_clock,
    )

    assert result.returncode == 0
    assert "nach 20 s nicht bereit" in result.stderr
    assert "der Dienst läuft trotzdem" in result.stderr
    assert "app: starting" in result.stderr
    assert "db: läuft nicht" in result.stderr
    assert f"{HOST} nicht auflösbar" not in result.stderr  # erster getent-Aufruf löst auf
    # erste Prüfung, dann nach 0, 5, 10, 15 und 20 s
    assert sum(line.endswith(" psagent-app-1") for line in calls(host)) == 6


def test_gives_up_when_the_backup_target_does_not_resolve(host: Path) -> None:
    """Tailscale nicht verbunden: Die Container sind gesund, Unraid bleibt unbekannt.

    Läuft bewusst mit der echten Uhr und echtem sleep, daher ohne Annahme über die Zahl der Runden.
    """
    result = wait(host, PSAGENT_WARTEN_FRIST="1", FAKE_DNS_NACH="1000")

    assert result.returncode == 0
    assert f"({HOST} nicht auflösbar); der Dienst läuft trotzdem" in result.stderr


def test_waits_for_the_containers_alone_without_backup_target(host: Path) -> None:
    (host / "etc" / "psagent.env").write_text("POSTGRES_PASSWORD=nur-fuer-den-test\n")

    result = wait(host, FAKE_BEREIT_NACH="2")

    assert result.returncode == 0, result.stderr
    assert not any(line.startswith("getent ") for line in calls(host))
