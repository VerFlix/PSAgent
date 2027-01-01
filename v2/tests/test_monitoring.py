"""Monitoring (#24): Herzschlag je Timer an Uptime Kuma und stündlicher Zustand.

Festlegungen (Felix, 24.10.2026): Uptime Kuma auf Unraid, Herzschlag je Prüfung, Meldung per
ntfy aufs Handy, Zustand stündlich. Erreichbarkeit und HTTPS-Zertifikat prüft Uptime Kuma selbst
(`/healthz`). Erprobt wird auf Server und Unraid (lokal); hier wird geprüft, was ohne beide geht.
"""

import configparser
import json
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tests import deploy_sftp_target as target

V2 = Path(__file__).resolve().parents[1]
DEPLOY = V2 / "deploy"
SYSTEMD = DEPLOY / "systemd"
FAKE_DOCKER = Path(__file__).with_name("deploy_fake_docker.py")
BASH = shutil.which("bash") or "/bin/bash"  # fester Pfad: ein Test läuft mit knappem PATH
URL = "http://unraid.probe.ts.net:3001/api/push/nur-fuer-den-test"


def unit(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    parser.read(path)
    return parser


def example_names() -> set[str]:
    lines = (DEPLOY / "monitoring.env.example").read_text().splitlines()
    return {line.split("=", 1)[0] for line in lines if line and not line.startswith("#")}


# --- Jeder Timer meldet ---


def heartbeat_of(service: Path) -> str:
    """Name, unter dem der Dienst seinen Herzschlag meldet (ExecStopPost)."""
    post = unit(service)["Service"]["ExecStopPost"]
    prefix = "/opt/psagent/v2/deploy/melden.sh "
    assert post.startswith(prefix), service.name
    name, unit_name = post.removeprefix(prefix).split()
    assert unit_name == "%n", service.name
    return name


def test_every_timer_reports_a_heartbeat_with_a_configured_address() -> None:
    timers = sorted(SYSTEMD.glob("psagent-*.timer"))
    assert len(timers) == 7
    names = set()
    for timer in timers:
        target = unit(timer)["Timer"]["Unit"]
        if target.startswith("psagent-befehl@"):
            assert heartbeat_of(SYSTEMD / "psagent-befehl@.service") == "%i"
            name = target.removeprefix("psagent-befehl@").removesuffix(".service")
        else:
            name = heartbeat_of(SYSTEMD / target)
        names.add(f"PSAGENT_PUSH_{name.upper()}")

    assert names | {"PSAGENT_NTFY_URL"} == example_names()  # Ausweichweg (#178)


def test_status_check_runs_hourly() -> None:
    timer = unit(SYSTEMD / "psagent-zustand.timer")["Timer"]
    service = unit(SYSTEMD / "psagent-zustand.service")["Service"]

    assert timer["OnCalendar"] == "*-*-* *:17:00"
    assert service["ExecStart"] == "/opt/psagent/v2/deploy/zustand.sh"


def test_example_holds_no_push_tokens() -> None:
    for line in (DEPLOY / "monitoring.env.example").read_text().splitlines():
        if line.startswith("PSAGENT_NTFY_URL="):
            assert line.endswith("/<thema>"), line
        elif line and not line.startswith("#"):
            assert line.endswith("/api/push/<token>"), line


@pytest.mark.parametrize("script", ["melden.sh", "zustand.sh"])
def test_scripts_are_valid_bash_and_executable(script: str) -> None:
    subprocess.run(["bash", "-n", str(DEPLOY / script)], check=True)  # noqa: S603, S607
    assert (DEPLOY / script).stat().st_mode & 0o111


# --- melden.sh ---


@pytest.fixture
def curl(tmp_path: Path) -> Path:
    """Falsches `curl`, das seine Argumente nach `tmp_path/curl.txt` schreibt."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "curl"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CURL_LOG"\n[ -z "$CURL_FAIL" ] || exit 7\n')
    fake.chmod(0o755)
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "monitoring.env").write_text(
        f"# Kommentar\nPSAGENT_PUSH_SICHERUNG={URL}\nPSAGENT_PUSH_KETTE_PRUEFEN={URL}-kette\n"
    )
    return tmp_path


def report(
    base: Path, *args: str, **env: str
) -> tuple[subprocess.CompletedProcess[str], dict[str, list[str]] | None]:
    log = base / "curl.txt"
    result = subprocess.run(  # noqa: S603
        ["bash", str(DEPLOY / "melden.sh"), *args],  # noqa: S607
        env={
            "PATH": f"{base / 'bin'}:/usr/bin:/bin",
            "PSAGENT_ETC": str(base / "etc"),
            "CURL_LOG": str(log),
            "CURL_FAIL": "",
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    if not log.exists():
        return result, None
    args_sent = log.read_text().splitlines()
    # Uptime Kuma erwartet `status` und `msg` als Abfrageparameter (`-G`), nicht im Rumpf.
    assert "-G" in args_sent
    sent: dict[str, list[str]] = {"url": [args_sent[-1]]}
    for i, arg in enumerate(args_sent):
        if arg == "--data-urlencode":
            key, value = args_sent[i + 1].split("=", 1)
            sent[key] = [value]
    log.unlink()
    return result, sent


def test_success_reports_up(curl: Path) -> None:
    result, sent = report(curl, "sicherung", "psagent-sicherung.service", SERVICE_RESULT="success")

    assert result.returncode == 0
    assert sent == {"url": [URL], "status": ["up"], "msg": ["ok"]}


def test_failure_reports_down_at_once_without_details(curl: Path) -> None:
    """Sofort melden, nicht erst den ausbleibenden Herzschlag abwarten; nur Name und Ergebnis."""
    result, sent = report(
        curl,
        "kette_pruefen",
        "psagent-befehl@kette_pruefen.service",
        SERVICE_RESULT="exit-code",
        EXIT_STATUS="1",
    )

    assert result.returncode == 0
    assert sent is not None
    assert sent["url"] == [f"{URL}-kette"]
    assert sent["status"] == ["down"]
    assert sent["msg"] == [
        "Fehler (exit-code, Rückgabe 1); journalctl -u psagent-befehl@kette_pruefen.service"
    ]


def test_missing_address_reports_nothing(curl: Path) -> None:
    result, sent = report(curl, "zustand", SERVICE_RESULT="success")

    assert result.returncode == 0
    assert sent is None
    assert "PSAGENT_PUSH_ZUSTAND" in result.stderr


@pytest.mark.parametrize("name", ["../sicherung", "Sicherung", "", "sicherung;id"])
def test_unexpected_names_report_nothing(curl: Path, name: str) -> None:
    result, sent = report(curl, name)

    assert result.returncode == 0
    assert sent is None


def test_failed_report_does_not_fail_the_service(curl: Path) -> None:
    result, _ = report(curl, "sicherung", SERVICE_RESULT="success", CURL_FAIL="1")

    assert result.returncode == 0
    assert "fehlgeschlagen" in result.stderr


# --- melden.sh: Ausweichmeldung an ntfy (#178) ---

NTFY = "https://ntfy.probe.example/psagent-geheimes-thema"
DOWN = "Uptime Kuma nicht erreichbar"
NOON = 1_800_000_000  # die Uhr stellt der Test: falsches `date`, kein Warten

# Falsches `curl`: Aufrufe mit `--config` gehen an ntfy, alle anderen an Uptime Kuma. Wie das echte
# nennt es bei einem Fehler die Adresse. Mit $NTFY_WAIT bleibt der Aufruf an ntfy so lange hängen,
# bis der Test diese Datei anlegt.
FAKE_CURL = """#!/bin/sh
case " $* " in
*" --config "*)
    cat > "$FAKE_DIR/ntfy-config.txt"
    printf '%s\\n' "$@" > "$FAKE_DIR/ntfy-args.txt"
    for last; do :; done
    printf '%s\\n' "$last" >> "$FAKE_DIR/ntfy.txt"
    while [ -n "$NTFY_WAIT" ] && [ ! -e "$NTFY_WAIT" ]; do sleep 0.05; done
    [ -z "$NTFY_FAIL" ] || { cat "$FAKE_DIR/ntfy-config.txt" >&2; exit 6; }
    ;;
*)
    echo kuma >> "$FAKE_DIR/kuma.txt"
    [ -z "$KUMA_DOWN" ] || exit 7
    ;;
esac
"""


class Fallback:
    """Server mit eingetragener ntfy-Adresse; Uptime Kuma ist aus, solange nichts anderes gilt."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.now = NOON
        self.run_dir = base / "run" / "psagent"
        for name, text in {
            "curl": FAKE_CURL,
            "date": '#!/bin/sh\n[ "$*" = "+%s" ] || exit 1\necho "$FAKE_NOW"\n',
        }.items():
            (base / "bin").mkdir(exist_ok=True)
            (base / "bin" / name).write_text(text)
            (base / "bin" / name).chmod(0o755)
        (base / "etc").mkdir()
        self.configure(NTFY)

    def configure(self, ntfy: str | None) -> None:
        names = ("SICHERUNG", "NOTFALLMAPPE", "KETTE_PRUEFEN")
        lines = [f"PSAGENT_PUSH_{name}={URL}" for name in names]
        if ntfy is not None:
            lines.append(f"PSAGENT_NTFY_URL={ntfy}")
        (self.base / "etc" / "monitoring.env").write_text("\n".join(lines) + "\n")

    def start(self, name: str, result: str = "success", **env: str) -> subprocess.Popen[str]:
        return subprocess.Popen(  # noqa: S603
            [BASH, str(DEPLOY / "melden.sh"), name, f"psagent-{name}.service"],
            env={
                "PATH": f"{self.base / 'bin'}:/usr/bin:/bin",
                "PSAGENT_ETC": str(self.base / "etc"),
                "PSAGENT_RUN": str(self.run_dir),
                "FAKE_DIR": str(self.base),
                "FAKE_NOW": str(self.now),
                "SERVICE_RESULT": result,
                "EXIT_STATUS": "0" if result == "success" else "1",
                "KUMA_DOWN": "1",
                "NTFY_FAIL": "",
                "NTFY_WAIT": "",
                **env,
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def report(self, name: str, result: str = "success", **env: str) -> str:
        """Ein Lauf bis zum Ende; gibt zurück, was im Journal stünde. Nie scheitert der Dienst."""
        process = self.start(name, result, **env)
        out, err = process.communicate(timeout=60)
        assert process.returncode == 0
        return out + err

    def sent(self) -> list[str]:
        log = self.base / "ntfy.txt"
        return log.read_text().splitlines() if log.exists() else []


@pytest.fixture
def fallback(tmp_path: Path) -> Fallback:
    return Fallback(tmp_path)


def test_unreachable_kuma_is_reported_to_ntfy(fallback: Fallback) -> None:
    journal = fallback.report("sicherung")

    assert fallback.sent() == [f"sicherung: ok. {DOWN}."]
    assert "Meldung an Uptime Kuma fehlgeschlagen" in journal


def test_fallback_names_the_failure(fallback: Fallback) -> None:
    fallback.report("sicherung", "exit-code")

    assert fallback.sent() == [
        "sicherung: Fehler (exit-code, Rückgabe 1); journalctl -u psagent-sicherung.service. "
        f"{DOWN}."
    ]


def test_reachable_kuma_sends_nothing_to_ntfy(fallback: Fallback) -> None:
    fallback.report("sicherung", KUMA_DOWN="")
    fallback.report("sicherung", "exit-code", KUMA_DOWN="")

    assert (fallback.base / "kuma.txt").read_text().splitlines() == ["kuma", "kuma"]
    assert fallback.sent() == []


@pytest.mark.parametrize("address", [None, ""])
def test_without_ntfy_address_only_the_journal(fallback: Fallback, address: str | None) -> None:
    """Wie vor #178: ein Satz im Journal, sonst nichts, auch keine Dateien unter /run."""
    fallback.configure(address)

    journal = fallback.report("sicherung", "exit-code")

    assert journal == (
        "melden.sh: Meldung an Uptime Kuma fehlgeschlagen (PSAGENT_PUSH_SICHERUNG).\n"
    )
    assert fallback.sent() == []
    assert not fallback.run_dir.exists()


def test_at_most_one_message_per_hour(fallback: Fallback) -> None:
    fallback.report("notfallmappe")
    for name in ("notfallmappe", "sicherung", "kette_pruefen"):
        fallback.now = NOON + 3599
        fallback.report(name)
    assert len(fallback.sent()) == 1

    fallback.now = NOON + 3600
    fallback.report("notfallmappe")
    assert len(fallback.sent()) == 2


def test_simultaneous_timers_send_one_message(fallback: Fallback, tmp_path: Path) -> None:
    """Der zweite Timer meldet, während der Aufruf des ersten an ntfy noch läuft."""
    release = tmp_path / "weiter"
    first = fallback.start("notfallmappe", NTFY_WAIT=str(release))
    try:
        deadline = time.monotonic() + 60  # nur Notbremse; sonst entscheidet die Datei
        while not fallback.sent():
            assert time.monotonic() < deadline
            assert first.poll() is None
            time.sleep(0.01)

        fallback.report("sicherung", "exit-code")

        assert first.poll() is None
        assert len(fallback.sent()) == 1
    finally:
        release.touch()
        first.communicate(timeout=60)
    assert first.returncode == 0

    # Der Fehler des zweiten geht nicht verloren: Er steht in der nächsten Meldung.
    fallback.now = NOON + 3600
    fallback.report("notfallmappe")
    assert fallback.sent()[1:] == [f"notfallmappe: ok. {DOWN}. Vorher gescheitert: sicherung."]


def test_failure_behind_a_harmless_message_is_named_in_the_next(fallback: Fallback) -> None:
    """„notfallmappe“ läuft alle 10 Minuten und belegt die Stunde fast immer mit „ok“."""
    fallback.report("notfallmappe")
    fallback.now += 600
    journal = fallback.report("sicherung", "exit-code")
    fallback.report("kette_pruefen", "exit-code")
    assert len(fallback.sent()) == 1
    assert "nächsten Meldung" in journal

    fallback.now = NOON + 3600
    fallback.report("notfallmappe")
    fallback.now += 3600
    fallback.report("notfallmappe")

    assert fallback.sent()[1:] == [
        f"notfallmappe: ok. {DOWN}. Vorher gescheitert: kette_pruefen, sicherung.",
        f"notfallmappe: ok. {DOWN}.",
    ]


def test_failure_reported_to_kuma_later_is_not_repeated(fallback: Fallback) -> None:
    fallback.report("notfallmappe")
    fallback.report("sicherung", "exit-code")
    fallback.report("sicherung", KUMA_DOWN="")  # Kuma ist wieder da und kennt den Stand

    fallback.now += 3600
    fallback.report("notfallmappe")

    assert fallback.sent()[1:] == [f"notfallmappe: ok. {DOWN}."]


def test_failed_fallback_is_harmless_and_does_not_use_up_the_hour(fallback: Fallback) -> None:
    journal = fallback.report("sicherung", "exit-code", NTFY_FAIL="1")
    assert "Ausweichmeldung an ntfy fehlgeschlagen" in journal

    fallback.now += 600
    fallback.report("notfallmappe")

    assert fallback.sent()[1:] == [f"notfallmappe: ok. {DOWN}. Vorher gescheitert: sicherung."]


@pytest.mark.parametrize("marker", ["", "kaputt", str(NOON + 86400), "0999"])
def test_unusable_marker_does_not_silence_the_alarm(fallback: Fallback, marker: str) -> None:
    """Leer, unlesbar oder aus der Zukunft (Uhr wurde gestellt): lieber melden als schweigen."""
    fallback.run_dir.mkdir(parents=True)
    (fallback.run_dir / "ntfy-zuletzt").write_text(marker)

    fallback.report("sicherung")

    assert len(fallback.sent()) == 1


def test_without_a_place_for_the_marker_nothing_is_sent(fallback: Fallback) -> None:
    """Ohne Marke hielte die Sperre nicht; der Lauf zählt trotzdem."""
    (fallback.base / "run").write_text("keine Ablage")

    journal = fallback.report("sicherung", "exit-code")

    assert fallback.sent() == []
    assert "keine Ausweichmeldung" in journal


def test_ntfy_address_stays_secret(fallback: Fallback) -> None:
    """Nicht in der Prozessliste (Argumente) und nicht im Journal, auch nicht bei einem Fehler."""
    journal = fallback.report("sicherung", NTFY_FAIL="1")

    assert f'url = "{NTFY}"' in (fallback.base / "ntfy-config.txt").read_text()
    assert "geheimes-thema" not in (fallback.base / "ntfy-args.txt").read_text()
    assert "geheimes-thema" not in journal


@pytest.mark.parametrize(
    "address",
    ["https://ntfy.sh/<geheimes-thema>", "geheimes-thema", 'https://ntfy.sh/geheimes-thema"x'],
)
def test_unusable_ntfy_address_is_named_without_its_value(fallback: Fallback, address: str) -> None:
    """Auch die unveränderte Vorlage darf nichts verschicken."""
    fallback.configure(address)

    journal = fallback.report("sicherung")

    assert fallback.sent() == []
    assert "PSAGENT_NTFY_URL" in journal
    assert "geheimes-thema" not in journal


def test_real_curl_posts_the_message(fallback: Fallback) -> None:
    """Mit dem echten curl gegen einen Server auf diesem Rechner; Uptime Kuma: Port geschlossen."""
    received: list[tuple[str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            received.append((self.path, self.headers["Title"], body))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    curl_path = shutil.which("curl")
    assert curl_path
    (fallback.base / "bin" / "curl").unlink()
    (fallback.base / "bin" / "curl").symlink_to(curl_path)
    with socket.socket() as closed, HTTPServer(("127.0.0.1", 0), Handler) as server:
        closed.bind(("127.0.0.1", 0))  # belegt, nimmt aber nichts an
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            (fallback.base / "etc" / "monitoring.env").write_text(
                f"PSAGENT_PUSH_SICHERUNG=http://127.0.0.1:{closed.getsockname()[1]}/api/push/x\n"
                f"PSAGENT_NTFY_URL=http://127.0.0.1:{server.server_port}/thema\n"
            )
            journal = fallback.report("sicherung", "exit-code")
        finally:
            server.shutdown()
            thread.join()

    assert received == [
        (
            "/thema",
            "PSAgent",
            "sicherung: Fehler (exit-code, Rückgabe 1); "
            f"journalctl -u psagent-sicherung.service. {DOWN}.",
        )
    ], journal


# --- zustand.sh ---


# Falsches `smartctl` mit der Ausgabe einer SATA-SSD wie der im Futro S740.
SMARTCTL = """#!/bin/sh
case "$1" in
--scan) printf '%s\\n' "${FAKE_SMART_SCAN-/dev/sda -d sat # /dev/sda [SAT], ATA device}" ;;
-H)
    echo "SMART overall-health self-assessment test result: ${FAKE_SMART_URTEIL:-PASSED}"
    exit "${FAKE_SMART_RUECKGABE:-0}"
    ;;
-A)
    echo 'ID# ATTRIBUTE_NAME FLAG VALUE WORST THRESH TYPE UPDATED WHEN_FAILED RAW_VALUE'
    echo "  5 Reallocated_Sector_Ct 0x0032 100 100 000 Old_age Always - ${FAKE_SMART_NEU:-0}"
    echo '  9 Power_On_Hours 0x0032 100 100 000 Old_age Always - 25600'
    echo '197 Current_Pending_Sector 0x0032 100 100 000 Old_age Always - 0'
    ;;
esac
"""


@pytest.fixture
def host(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_DOCKER}" "$@"\n')
    docker.chmod(0o755)
    df = bin_dir / "df"
    df.write_text('#!/bin/sh\nprintf "Use%%\\n %s%%\\n" "$FAKE_DF"\n')
    df.chmod(0o755)
    smartctl = bin_dir / "smartctl"
    smartctl.write_text(SMARTCTL)
    smartctl.chmod(0o755)
    target.install(tmp_path)
    return tmp_path


def status(base: Path, **env: str) -> subprocess.CompletedProcess[str]:
    log = base / "aufrufe.jsonl"
    log.touch()
    return subprocess.run(  # noqa: S603
        [BASH, str(DEPLOY / "zustand.sh")],
        env={
            "PATH": f"{base / 'bin'}:/usr/bin:/bin",
            "FAKE_LOG": str(log),
            "PSAGENT_ETC": str(base / "etc"),
            "PSAGENT_VAR": str(base),
            "FAKE_DF": "40",
            **env,
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def test_status_is_fine_when_everything_is_healthy(host: Path) -> None:
    result = status(host)

    assert result.returncode == 0, result.stderr
    assert "alles in Ordnung" in result.stdout


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ({"FAKE_HEALTH": "psagent-app-1=unhealthy"}, "app: unhealthy"),
        ({"FAKE_HEALTH": "psagent-app-1="}, "app: läuft nicht"),
        ({"FAKE_HEALTH": "psagent-db-1=starting"}, "db: starting"),
        ({"FAKE_ARCHIV": "t|0"}, "WAL-Archiv: letzter Versuch gescheitert"),
        ({"FAKE_ARCHIV": "f|25"}, "WAL-Archiv: 25 Abschnitte warten auf Unraid"),
        ({"FAKE_ARCHIV": "Fehler"}, "WAL-Archiv: Zustand nicht lesbar"),
        ({"FAKE_DF": "90"}, "Platte: nur noch 10 % frei"),
        (
            {"FAKE_SMART_URTEIL": "FAILED!"},
            "SMART /dev/sda: SMART overall-health self-assessment test result: FAILED!",
        ),
        ({"FAKE_SMART_NEU": "8"}, "SMART /dev/sda: Reallocated_Sector_Ct 8"),
        ({"FAKE_SMART_SCAN": ""}, "SMART: kein Laufwerk gefunden"),
        ({"FAKE_KEY": ""}, f"SFTP-Ziel nicht erreichbar ({target.HOST}:822)"),
        ({"FAKE_KEIN_DNS": "db"}, f"db: kann {target.HOST} nicht auflösen"),
        ({"FAKE_KEIN_DNS": "app"}, f"app: kann {target.HOST} nicht auflösen"),
    ],
)
def test_status_names_what_is_wrong(host: Path, env: dict[str, str], reason: str) -> None:
    result = status(host, **env)

    assert result.returncode == 1
    assert reason in result.stderr


def test_status_reports_another_host_key_at_the_backup_target(host: Path) -> None:
    """WAL geht laufend raus; ein falsches Ziel fällt spätestens nach einer Stunde auf."""
    other = target.make_key(host, "fremd")

    result = status(host, FAKE_KEY=other.public)

    assert result.returncode == 1
    assert f"Zustand: SFTP-Ziel {target.HOST}:822: falscher Host-Schlüssel" in result.stderr


def test_status_skips_the_archive_while_the_database_is_down(host: Path) -> None:
    result = status(host, FAKE_HEALTH="psagent-db-1=")

    assert result.returncode == 1
    assert "WAL-Archiv" not in result.stderr
    assert "pg_stat_archiver" not in (host / "aufrufe.jsonl").read_text()


def lookups(base: Path) -> list[list[str]]:
    """Die getent-Aufrufe aus dem Protokoll des falschen docker."""
    calls = (json.loads(line)["args"] for line in (base / "aufrufe.jsonl").read_text().splitlines())
    return [args for args in calls if "getent" in args]


def test_status_resolves_the_backup_target_in_both_containers(host: Path) -> None:
    """#194: Nach einem Neustart waren beide Container gesund, lösten aber nichts auf."""
    result = status(host)

    assert result.returncode == 0, result.stderr
    assert [args[-6:] for args in lookups(host)] == [
        ["exec", "-T", "app", "getent", "ahosts", target.HOST],
        ["exec", "-T", "db", "getent", "ahosts", target.HOST],
    ]


def test_status_names_every_container_without_dns(host: Path) -> None:
    result = status(host, FAKE_KEIN_DNS="db app")

    assert result.returncode == 1
    assert f"Zustand: app: kann {target.HOST} nicht auflösen" in result.stderr
    assert f"Zustand: db: kann {target.HOST} nicht auflösen" in result.stderr


def test_status_resolves_an_ip_address_as_in_the_probe(host: Path) -> None:
    """In der Sicherungsprobe ist das Ziel das Gateway des Compose-Netzes. `getent hosts` fragte
    bei einer IP-Adresse rückwärts und scheiterte; `ahosts` nimmt sie ohne DNS an."""
    env = host / "etc" / "psagent.env"
    env.write_text(env.read_text() + "WALG_SSH_PREFIX='ssh://172.30.0.1/psagent'\n")

    status(host)

    assert {args[-1] for args in lookups(host)} == {"172.30.0.1"}
    assert {args[-2] for args in lookups(host)} == {"ahosts"}


def test_status_skips_dns_in_containers_that_are_down(host: Path) -> None:
    """Ein gestoppter Container ist schon gemeldet; exec ginge ins Leere."""
    result = status(host, FAKE_HEALTH="psagent-app-1=unhealthy psagent-db-1=")

    assert result.returncode == 1
    assert "nicht auflösen" not in result.stderr
    assert lookups(host) == []


def test_old_entries_in_the_error_log_are_no_alarm(host: Path) -> None:
    """smartctl setzt Bit 6 (Fehlerprotokoll) auch bei „PASSED“; das ist kein Ausfall."""
    result = status(host, FAKE_SMART_RUECKGABE="64")

    assert result.returncode == 0, result.stderr


def test_status_reports_a_missing_smartctl(host: Path) -> None:
    """Ohne smartmontools fiele eine sterbende SSD nicht auf; das meldet der Zustand selbst."""
    (host / "bin" / "smartctl").unlink()
    tools = host / "nur"
    tools.mkdir()
    for name in ("dirname", "grep", "awk", "tr", "tail"):
        found = shutil.which(name)
        assert found, name
        (tools / name).symlink_to(found)
    for name in ("docker", "df"):
        (tools / name).symlink_to(host / "bin" / name)

    result = status(host, PATH=str(tools))

    assert result.returncode == 1
    assert "SMART: smartctl fehlt" in result.stderr
