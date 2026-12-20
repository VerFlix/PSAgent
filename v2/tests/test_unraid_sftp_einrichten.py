"""Einrichtung des SFTP-Ziels auf Unraid (#177): Vorlage, Ordner, Schlüssel, tailscale serve.

Festlegungen (Felix, 06.12.2026): Vorlage mit `:stable`; Port 822 nur auf 127.0.0.1, im Tailnet
ebenfalls 822; das Skript richtet `tailscale serve` selbst ein, prüft aber vorher und lässt andere
Einträge unberührt. Die Tailscale-Regel bleibt Handarbeit. `tailscale`, `docker` und `ss` sind hier
nachgebildet; PHP (auf Unraid immer vorhanden) wertet das JSON von `tailscale serve` aus.
"""

import datetime
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import threading
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "unraid" / "sftp-einrichten.sh"
SERVER_KEY = "ssh-ed25519 " + "A" * 68 + " psagent-sicherung"
PROBE_KEY = "ssh-ed25519 " + "B" * 68 + " psagent-probe"
START_SH = SCRIPT.parent / "sftp" / "start.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("php") is None or shutil.which("ssh-keygen") is None,
    reason="php oder ssh-keygen fehlt",
)

FAKE_TAILSCALE = """#!/usr/bin/env bash
echo "$*" >>"$FAKE_LOG"
case "$1 $2" in
    "status --json") printf '{"BackendState":"%s"}\\n' "${FAKE_BACKEND:-Running}" ;;
    "serve status") cat "$FAKE_SERVE" ;;
    "ip ") printf '%s\n' 100.101.102.103 fd7a:115c:a1e0::6565:6666 ;;
    "serve --bg")
        php -r '$f = getenv("FAKE_SERVE"); $c = json_decode(file_get_contents($f), true) ?: [];
                $c["TCP"][$argv[1]] = ["TCPForward" => substr($argv[2], 6)];
                file_put_contents($f, json_encode($c));' "$4" "$5" ;;
esac
"""


@pytest.fixture
def unraid(tmp_path: Path) -> dict[str, str]:
    """Pfade wie auf Unraid, nachgebildete Programme, Ausführung ohne root."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {
        "tailscale": FAKE_TAILSCALE,
        "docker": 'echo "docker $*" >>"$FAKE_LOG"\necho "${FAKE_DOCKER:-true}"\n',
        "ss": 'printf "%b" "${FAKE_SS:-}"\n',
    }.items():
        (bin_dir / name).write_text(
            body if body.startswith("#!") else "#!/usr/bin/env bash\n" + body
        )
        (bin_dir / name).chmod(0o755)
    (tmp_path / "share").mkdir()
    (tmp_path / "ident.cfg").write_text('PORT="80"\nPORTSSL="443"\n')
    serve = tmp_path / "serve.json"
    serve.write_text(json.dumps({"Web": {"tower.example.ts.net:8443": {"Handlers": {}}}}))
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "PSAGENT_SFTP_TEST": "1",
        "PSAGENT_SFTP_STICK": str(tmp_path / "boot" / "config" / "psagent" / "sftp"),
        "PSAGENT_SFTP_SHARE": str(tmp_path / "share"),
        "PSAGENT_SFTP_VORLAGEN": str(tmp_path / "templates-user"),
        "PSAGENT_UNRAID_IDENT": str(tmp_path / "ident.cfg"),
        "PSAGENT_SFTP_UID": str(os.getuid()),
        "PSAGENT_SFTP_GID": str(os.getgid()),
        "FAKE_SERVE": str(serve),
        "FAKE_LOG": str(tmp_path / "tailscale.log"),
    }


def run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT), *args],  # noqa: S607
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )


def calls(env: dict[str, str]) -> list[str]:
    log = Path(env["FAKE_LOG"])
    return log.read_text().splitlines() if log.exists() else []


def serve_config(env: dict[str, str]) -> dict[str, object]:
    data = json.loads(Path(env["FAKE_SERVE"]).read_text())
    assert isinstance(data, dict)
    return data


# --- Vorlage ---


def template() -> ET.Element:
    result = run({}, "vorlage")
    assert result.returncode == 0, result.stderr
    return ET.fromstring(result.stdout)  # noqa: S314 (eigene Ausgabe)


def extra_params() -> list[str]:
    return shlex.split(template().findtext("ExtraParams") or "")


def test_template_uses_the_stable_image_in_a_bridge_network() -> None:
    root = template()

    assert root.findtext("Repository") == "ghcr.io/verflix/psagent-sftp:stable"
    assert root.findtext("Network") == "bridge"
    assert root.findtext("Privileged") == "false"


def test_template_publishes_only_on_localhost_822() -> None:
    params = extra_params()

    ports = [params[i + 1] for i, p in enumerate(params) if p == "-p"]
    assert ports == ["127.0.0.1:822:2222"]
    assert not any(p.startswith(("--publish", "--network", "--net")) for p in params)


def test_template_hardens_the_container() -> None:
    params = extra_params()

    for flag in ["--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges"]:
        assert flag in params
    caps = sorted(p.split("=", 1)[1] for p in params if p.startswith("--cap-add="))
    assert caps == ["AUDIT_WRITE", "KILL", "SETGID", "SETUID", "SYS_CHROOT"]
    assert "--privileged" not in params


def test_template_flags_are_written_so_that_unraid_keeps_them() -> None:
    """Unraid erkennt `--pids-limit` nur mit Leerzeichen; `--restart` umginge dessen Pfadprüfung."""
    text = template().findtext("ExtraParams") or ""

    assert "--pids-limit 64" in text
    assert "--restart" not in text


def test_template_mounts_only_the_keys_and_the_backup_folder() -> None:
    paths = {
        c.get("Target"): (c.get("Mode"), c.text)
        for c in template().findall("Config")
        if c.get("Type") == "Path"
    }

    assert paths == {
        "/config": ("ro", "/boot/config/psagent/sftp"),
        "/srv/sftp/psagent": ("rw", "/mnt/user/psagent-sicherung/psagent"),
    }
    assert not any("versionen" in (text or "") for _, text in paths.values())


# --- einrichten ---


def fingerprint_line(stick: Path) -> str:
    """Zeile für psagent.env auf dem Server, wie sie deploy/sicherungsziel.sh erwartet."""
    output = subprocess.run(  # noqa: S603
        ["ssh-keygen", "-l", "-f", str(stick / "ssh_host_ed25519_key.pub")],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return f"PSAGENT_SFTP_FINGERABDRUCK={output.split()[1]}"


def test_first_run_prepares_everything(unraid: dict[str, str]) -> None:
    result = run(unraid, "einrichten", SERVER_KEY)

    assert result.returncode == 0, result.stderr
    stick = Path(unraid["PSAGENT_SFTP_STICK"])
    ordner = Path(unraid["PSAGENT_SFTP_SHARE"]) / "psagent"
    assert ordner.stat().st_mode & 0o777 == 0o700
    assert (stick / "ssh_host_ed25519_key").exists()
    assert (stick / "authorized_keys").read_text() == SERVER_KEY + "\n"
    assert (stick / "authorized_keys").stat().st_mode & 0o777 == 0o600
    vorlage = Path(unraid["PSAGENT_SFTP_VORLAGEN"]) / "my-psagent-sftp.xml"
    assert vorlage.read_text() == run({}, "vorlage").stdout
    assert "serve --bg --tcp 822 tcp://127.0.0.1:822" in calls(unraid)
    assert fingerprint_line(stick) in result.stdout.splitlines()
    assert "Add Container" in result.stdout


def test_other_serve_entries_stay(unraid: dict[str, str]) -> None:
    run(unraid, "einrichten", SERVER_KEY)

    config = serve_config(unraid)
    assert "tower.example.ts.net:8443" in config["Web"]  # type: ignore[operator]
    assert config["TCP"] == {"822": {"TCPForward": "127.0.0.1:822"}}


def test_second_run_changes_nothing(unraid: dict[str, str]) -> None:
    run(unraid, "einrichten", SERVER_KEY)
    key = Path(unraid["PSAGENT_SFTP_STICK"]) / "ssh_host_ed25519_key"
    before = key.read_bytes()

    result = run(unraid, "einrichten")

    assert result.returncode == 0, result.stderr
    assert key.read_bytes() == before
    assert "war schon eingerichtet" in result.stdout
    assert [c for c in calls(unraid) if c.startswith("serve --bg")] == [
        "serve --bg --tcp 822 tcp://127.0.0.1:822"
    ]
    assert not list(Path(unraid["PSAGENT_SFTP_VORLAGEN"]).glob("*.vorher"))


def test_port_822_forwarded_elsewhere_is_not_overwritten(unraid: dict[str, str]) -> None:
    """`tailscale serve --tcp` überschriebe eine andere Weiterleitung auf 822 ohne Meldung."""
    Path(unraid["FAKE_SERVE"]).write_text(
        json.dumps({"TCP": {"822": {"TCPForward": "127.0.0.1:22"}}})
    )

    result = run(unraid, "einrichten", SERVER_KEY)

    assert result.returncode == 1
    assert "anders belegt" in result.stderr
    assert not [c for c in calls(unraid) if c.startswith("serve --bg")]


def test_web_ui_on_port_822_is_refused(unraid: dict[str, str]) -> None:
    Path(unraid["PSAGENT_UNRAID_IDENT"]).write_text('PORT="822"\nPORTSSL="443"\n')

    result = run(unraid, "einrichten", SERVER_KEY)

    assert result.returncode == 1
    assert "Weboberfläche" in result.stderr


def test_tailscale_must_be_connected(unraid: dict[str, str]) -> None:
    result = run({**unraid, "FAKE_BACKEND": "NeedsLogin"}, "einrichten", SERVER_KEY)

    assert result.returncode == 1
    assert "nicht verbunden" in result.stderr


def test_only_an_ed25519_key_is_accepted(unraid: dict[str, str]) -> None:
    result = run(unraid, "einrichten", "ssh-rsa AAAAB3NzaC1yc2E server")

    assert result.returncode == 1
    assert not Path(unraid["PSAGENT_SFTP_STICK"]).exists()


def test_missing_share_stops_before_anything_is_created(unraid: dict[str, str]) -> None:
    Path(unraid["PSAGENT_SFTP_SHARE"]).rmdir()

    result = run(unraid, "einrichten", SERVER_KEY)

    assert result.returncode == 1
    assert "Share" in result.stderr
    assert not Path(unraid["PSAGENT_SFTP_SHARE"]).exists()
    assert not Path(unraid["PSAGENT_SFTP_STICK"]).exists()


def test_wrong_mode_of_the_backup_folder_is_fixed(unraid: dict[str, str]) -> None:
    """„New Permissions“ in Unraid setzt Ordner auf 777; der Container startet dann nicht."""
    ordner = Path(unraid["PSAGENT_SFTP_SHARE"]) / "psagent"
    ordner.mkdir(mode=0o777)
    ordner.chmod(0o777)

    result = run(unraid, "einrichten", SERVER_KEY)

    assert result.returncode == 0, result.stderr
    assert ordner.stat().st_mode & 0o777 == 0o700
    assert "korrigiert" in result.stdout


def test_a_symlinked_backup_folder_is_refused(unraid: dict[str, str], tmp_path: Path) -> None:
    (tmp_path / "anderswo").mkdir()
    (Path(unraid["PSAGENT_SFTP_SHARE"]) / "psagent").symlink_to(tmp_path / "anderswo")

    result = run(unraid, "einrichten", SERVER_KEY)

    assert result.returncode == 1
    assert "Link" in result.stderr


def test_new_server_key_keeps_the_old_file(unraid: dict[str, str]) -> None:
    run(unraid, "einrichten", SERVER_KEY)
    neu = "ssh-ed25519 " + "B" * 68 + " neuer-server"

    run(unraid, "einrichten", neu)

    stick = Path(unraid["PSAGENT_SFTP_STICK"])
    assert (stick / "authorized_keys").read_text() == neu + "\n"
    assert (stick / "authorized_keys.vorher").read_text() == SERVER_KEY + "\n"


# --- status ---


@pytest.fixture
def ssh_banner() -> Iterator[int]:
    """Ein Port, der wie sshd antwortet."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    stop = threading.Event()

    def serve() -> None:
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            conn.sendall(b"SSH-2.0-OpenSSH_10.0p1 Debian\r\n")
            conn.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield server.getsockname()[1]
    stop.set()
    thread.join()
    server.close()


def listen(address: str, port: int, process: str) -> str:
    """Eine Zeile wie von `ss -ltnpH` auf Unraid (#191)."""
    peer = "[::]:*" if address.startswith("[") else "0.0.0.0:*"
    return f'LISTEN 0 4096 {address}:{port} {peer} users:(("{process}",pid=4711,fd=7))\\n'


# Eigene Tailscale-Adressen, wie sie das nachgebildete `tailscale ip` ausgibt.
OWN_V4 = "100.101.102.103%tailscale1"
OWN_V6 = "[fd7a:115c:a1e0::6565:6666]%tailscale1"
ANY_V4 = "0.0.0.0"  # noqa: S104 (nur Text einer ss-Zeile, nichts lauscht)


def eingerichtet(unraid: dict[str, str], port: int) -> dict[str, str]:
    """Wie auf Unraid: Docker auf 127.0.0.1, tailscale serve auf den Tailscale-Adressen."""
    env = {**unraid, "PSAGENT_SFTP_PORT": str(port)}
    assert run(env, "einrichten", SERVER_KEY).returncode == 0
    lines = [
        listen("127.0.0.1", port, "docker-proxy"),
        listen(OWN_V4, port, "tailscaled"),
        listen(OWN_V6, port, "tailscaled"),
    ]
    return {**env, "FAKE_SS": "".join(lines)}


def test_status_is_fine_when_everything_runs(unraid: dict[str, str], ssh_banner: int) -> None:
    """Auch mit tailscaled auf den eigenen Adressen (IPv4 und IPv6), das ist tailscale serve."""
    result = run(eingerichtet(unraid, ssh_banner), "status")

    assert result.returncode == 0, result.stdout
    assert "FEHLER" not in result.stdout
    assert f"ok      Port {ssh_banner}: Docker auf 127.0.0.1" in result.stdout
    assert fingerprint_line(Path(unraid["PSAGENT_SFTP_STICK"])) in result.stdout


def test_status_reports_another_process_on_the_port(
    unraid: dict[str, str], ssh_banner: int
) -> None:
    """Belegt ein anderer Prozess den Port, landete die Sicherung bei ihm."""
    env = eingerichtet(unraid, ssh_banner)
    env["FAKE_SS"] = (
        f'LISTEN 0 128 127.0.0.1:{ssh_banner} 0.0.0.0:* users:(("python3",pid=99,fd=3))\\n'
    )

    result = run(env, "status")

    assert result.returncode == 1
    assert "python3" in result.stdout


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        ([("127.0.0.1", "docker-proxy"), (OWN_V4, "python3")], "python3"),
        ([("127.0.0.1", "docker-proxy"), (ANY_V4, "docker-proxy")], ANY_V4),
        ([("127.0.0.1", "docker-proxy"), ("[::]", "docker-proxy")], "[::]"),
        ([("127.0.0.1", "docker-proxy"), (ANY_V4, "tailscaled")], ANY_V4),
        ([("127.0.0.1", "docker-proxy"), ("[::]", "tailscaled")], "[::]"),
        ([("127.0.0.1", "docker-proxy"), ("192.168.1.10", "tailscaled")], "192.168.1.10"),
        ([("192.168.1.10", "docker-proxy")], "192.168.1.10"),
        ([("127.0.0.1", "docker-proxy"), ("100.64.0.9%tailscale1", "tailscaled")], "100.64.0.9"),
        ([(OWN_V4, "tailscaled"), (OWN_V6, "tailscaled")], "Docker lauscht nicht"),
    ],
    ids=[
        "fremder-prozess-auf-tailscale-adresse",
        "docker-auf-0.0.0.0",
        "docker-auf-ipv6-wildcard",
        "tailscaled-auf-0.0.0.0",
        "tailscaled-auf-ipv6-wildcard",
        "tailscaled-im-lan",
        "docker-nur-im-lan",
        "tailscaled-auf-fremder-tailscale-adresse",
        "nur-tailscaled-ohne-docker",
    ],
)
def test_status_reports_unexpected_listeners_on_the_port(
    unraid: dict[str, str], ssh_banner: int, lines: list[tuple[str, str]], reason: str
) -> None:
    """Nur Docker auf 127.0.0.1 und tailscaled auf den eigenen Tailscale-Adressen sind erlaubt."""
    env = eingerichtet(unraid, ssh_banner)
    env["FAKE_SS"] = "".join(listen(address, ssh_banner, process) for address, process in lines)

    result = run(env, "status")

    assert result.returncode == 1
    port_line = next(line for line in result.stdout.splitlines() if f"Port {ssh_banner}" in line)
    assert port_line.startswith("FEHLER")
    assert reason in port_line


def test_status_reports_a_stopped_container(unraid: dict[str, str], ssh_banner: int) -> None:
    result = run({**eingerichtet(unraid, ssh_banner), "FAKE_DOCKER": "false"}, "status")

    assert result.returncode == 1
    assert "läuft nicht" in result.stdout


def test_status_reports_missing_serve(unraid: dict[str, str], ssh_banner: int) -> None:
    env = eingerichtet(unraid, ssh_banner)
    Path(env["FAKE_SERVE"]).write_text("{}")

    result = run(env, "status")

    assert result.returncode == 1
    assert "tailscale serve" in result.stdout


def test_script_is_valid_bash_and_executable() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)  # noqa: S603, S607
    assert os.access(SCRIPT, os.X_OK)


# --- Probeschlüssel für das Ersatzgerät ---


def authorized_keys(env: dict[str, str]) -> list[str]:
    return (Path(env["PSAGENT_SFTP_STICK"]) / "authorized_keys").read_text().splitlines()


def accepted_by_start_sh(line: str) -> bool:
    """Prüft eine Zeile mit genau der Regel, mit der start.sh im Container Optionen annimmt."""
    text = START_SH.read_text()
    key = re.search(r"^schluessel=.*$", text, re.MULTILINE)
    rule = re.search(r'elif \[\[ ! "\$zeile" =~ (.*) \]\]; then', text)
    assert key and rule, "Regel in start.sh nicht gefunden"
    script = f'{key.group(0)}\n[[ "$1" =~ {rule.group(1)} ]]'
    result = subprocess.run(["bash", "-c", script, "_", line], check=False)  # noqa: S603, S607
    return result.returncode == 0


def expiry(days: int) -> str:
    return (datetime.datetime.now(datetime.UTC).date() + datetime.timedelta(days=days)).strftime(
        "%Y%m%d"
    )


@pytest.fixture
def eingerichtet_mit_server(unraid: dict[str, str]) -> dict[str, str]:
    """Wie bei der ersten Einrichtung: Schlüssel eingetragen, bevor der Container läuft."""
    assert run({**unraid, "FAKE_DOCKER": "false"}, "einrichten", SERVER_KEY).returncode == 0
    return unraid


def test_probe_key_is_added_with_restrict_and_a_seven_day_expiry(
    eingerichtet_mit_server: dict[str, str],
) -> None:
    env = eingerichtet_mit_server

    result = run(env, "probe", PROBE_KEY)

    assert result.returncode == 0, result.stderr
    probe_line = f'restrict,expiry-time="{expiry(7)}" {PROBE_KEY}'
    assert authorized_keys(env) == [SERVER_KEY, probe_line]
    assert accepted_by_start_sh(probe_line)
    assert not accepted_by_start_sh(f'restrict,expiry-time="morgen" {PROBE_KEY}')
    assert "docker restart psagent-sftp" in calls(env)
    assert (Path(env["PSAGENT_SFTP_STICK"]) / "authorized_keys.vorher").exists()


def test_a_new_probe_key_replaces_the_old_one(eingerichtet_mit_server: dict[str, str]) -> None:
    env = eingerichtet_mit_server
    other = "ssh-ed25519 " + "C" * 68 + " psagent-probe-2"

    run(env, "probe", PROBE_KEY)
    result = run(env, "probe", other, "3")

    assert result.returncode == 0, result.stderr
    assert authorized_keys(env) == [SERVER_KEY, f'restrict,expiry-time="{expiry(3)}" {other}']


def test_probe_end_removes_only_the_probe_key(eingerichtet_mit_server: dict[str, str]) -> None:
    env = eingerichtet_mit_server
    run(env, "probe", PROBE_KEY)

    result = run(env, "probe-ende")

    assert result.returncode == 0, result.stderr
    assert authorized_keys(env) == [SERVER_KEY]
    assert calls(env).count("docker restart psagent-sftp") == 2


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        ((SERVER_KEY,), "Schlüssel des Servers"),
        (("ssh-rsa AAAAB3NzaC1yc2E probe",), "ssh-ed25519"),
        ((PROBE_KEY, "0"), "zwischen 1 und 30"),
        ((PROBE_KEY, "31"), "zwischen 1 und 30"),
        ((PROBE_KEY, "08"), "zwischen 1 und 30"),
    ],
)
def test_probe_refuses_unsuitable_keys_and_durations(
    eingerichtet_mit_server: dict[str, str], args: tuple[str, ...], reason: str
) -> None:
    env = eingerichtet_mit_server

    result = run(env, "probe", *args)

    assert result.returncode == 1
    assert reason in result.stderr
    assert authorized_keys(env) == [SERVER_KEY]
    assert not any(call.startswith("docker restart") for call in calls(env))


def test_probe_needs_the_server_key_first(unraid: dict[str, str]) -> None:
    result = run(unraid, "probe", PROBE_KEY)

    assert result.returncode == 1
    assert "Zuerst" in result.stderr


def test_probe_without_running_container_only_points_to_the_next_start(
    eingerichtet_mit_server: dict[str, str],
) -> None:
    env = {**eingerichtet_mit_server, "FAKE_DOCKER": "false"}

    result = run(env, "probe", PROBE_KEY)

    assert result.returncode == 0, result.stderr
    assert "ab dem nächsten Start" in result.stdout
    assert not any(call.startswith("docker restart") for call in calls(env))


def test_a_new_server_key_restarts_the_running_container(unraid: dict[str, str]) -> None:
    """Ernstfall: neuer Server, neuer Schlüssel; der Container liest ihn nur beim Start."""
    run(unraid, "einrichten", SERVER_KEY)
    run(unraid, "probe", PROBE_KEY)
    restarts = calls(unraid).count("docker restart psagent-sftp")
    new_server = "ssh-ed25519 " + "D" * 68 + " psagent-sicherung-neu"

    unchanged = run(unraid, "einrichten")
    assert calls(unraid).count("docker restart psagent-sftp") == restarts
    result = run(unraid, "einrichten", new_server)

    assert unchanged.returncode == 0, unchanged.stderr
    assert result.returncode == 0, result.stderr
    assert authorized_keys(unraid) == [new_server]
    assert calls(unraid).count("docker restart psagent-sftp") == restarts + 1


def test_the_same_server_key_again_does_not_restart(unraid: dict[str, str]) -> None:
    run(unraid, "einrichten", SERVER_KEY)
    restarts = calls(unraid).count("docker restart psagent-sftp")

    result = run(unraid, "einrichten", SERVER_KEY)

    assert result.returncode == 0, result.stderr
    assert calls(unraid).count("docker restart psagent-sftp") == restarts


def test_first_setup_without_container_does_not_try_a_restart(unraid: dict[str, str]) -> None:
    env = {**unraid, "FAKE_DOCKER": "false"}

    result = run(env, "einrichten", SERVER_KEY)

    assert result.returncode == 0, result.stderr
    assert "HINWEIS Container" not in result.stdout
    assert not any(call.startswith("docker restart") for call in calls(env))


def test_status_points_to_a_leftover_probe_key(eingerichtet_mit_server: dict[str, str]) -> None:
    env = eingerichtet_mit_server
    run(env, "probe", PROBE_KEY, "3")
    shown = (datetime.datetime.now(datetime.UTC).date() + datetime.timedelta(days=3)).strftime(
        "%d.%m.%Y"
    )

    with_probe = run(env, "status").stdout
    run(env, "probe-ende")
    without_probe = run(env, "status").stdout

    assert f"Probeschlüssel eingetragen, gültig bis {shown}" in with_probe
    assert "probe-ende" in with_probe
    assert "Probeschlüssel" not in without_probe
