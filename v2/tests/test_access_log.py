"""Protokoll von gunicorn ohne Namen und Ausweisnummern von Entleihern und ohne Einrichtungslinks.

Die Entleihersuche und das Feld „Entleiher (Name)“ im Kalender stehen als Query-String in der
Adresse, der Kalender danach auch im Referer. Einrichtungslinks tragen ihr Token im Pfad. Nichts
davon darf ins Container-Log (Protokoll von Django: test_setup_link_log.py). Geprüft wird das
echte Verhalten: gunicorn startet mit dem Startkommando aus dem Dockerfile, nur mit einer
kleinen Ersatz-Anwendung, und der Test liest alles, was es schreibt, auch das Fehlerprotokoll.
"""

import json
import re
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest
import yaml

V2 = Path(__file__).resolve().parents[1]

NAME = "Kunstname"
CARD = "999/00/004711"
TOKEN = "kuenstliches-Token_4711"  # wie secrets.token_urlsafe: Buchstaben, Ziffern, - und _

# Antwortet auf alles; unter /langsam/ erst nach Ablauf der Frist von gunicorn.
APPLICATION = """
import time


def application(environ, start_response):
    if environ["PATH_INFO"] == "/langsam/":
        time.sleep(30)
    start_response("200 OK", [("Content-Type", "text/plain"), ("Content-Length", "2")])
    return [b"ok"]
"""


def container_command() -> list[str]:
    """Startkommando des Images; ohne Shell, darum als JSON-Liste."""
    found = re.search(r"^CMD (\[.+\])$", (V2 / "Dockerfile").read_text(), re.MULTILINE)
    assert found is not None
    command = json.loads(found[1])
    assert isinstance(command, list)
    return command


def ask(path: Path, target: str, *headers: str) -> bytes:
    """Schickt eine Anfrage mit genau dieser Adresse; gibt die Antwort zurück."""
    lines = [f"GET {target} HTTP/1.1", "Host: psagent.example", "Connection: close", *headers]
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(20)
        client.connect(str(path))
        client.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        answer = b""
        while chunk := client.recv(4096):
            answer += chunk
    return answer


@pytest.fixture(scope="module")
def log(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Alles, was gunicorn zu den Anfragen unten schreibt (stdout und stderr wie `docker logs`)."""
    folder = tmp_path_factory.mktemp("gunicorn")
    (folder / "ersatz_app.py").write_text(APPLICATION)
    address, output = folder / "s", folder / "log"

    program, application, *options = container_command()
    assert (program, application) == ("gunicorn", "psagent.wsgi:application")
    options[options.index("--bind") + 1] = f"unix:{address}"
    command = [sys.executable, "-m", "gunicorn", "ersatz_app:application", *options]
    with output.open("w") as target:
        server = subprocess.Popen(  # noqa: S603
            [*command, "--pythonpath", str(folder), "--timeout", "2", "--no-control-socket"],
            cwd=V2,
            stdout=target,
            stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(100):
                if address.exists() or server.poll() is not None:
                    break
                time.sleep(0.1)
            assert address.exists(), output.read_text()

            calendar = f"/verleih/kalender/?ansicht=monat&name={NAME}"
            ask(address, f"/verleih/entleiher/suche/?suche={NAME}")
            ask(address, f"/theke/ausgabe/entleiher/suche/?suche={quote(CARD, safe='')}")
            ask(address, calendar)
            ask(
                address,
                "/verleih/",
                f"Referer: https://psagent.example{calendar}",
                f"HX-Current-URL: https://psagent.example{calendar}",
            )
            ask(address, f"/anmelden/?next={quote(calendar)}")
            ask(address, "/pfad%0Agefaelschte-zeile")
            ask(address, f"/einrichten/{TOKEN}/")
            ask(address, f"/einrichten/{TOKEN}/passwort/")
            ask(address, f"/einrichten/{TOKEN}")  # beim Kopieren abgeschnitten
            assert b" 400 " in ask(address, f"/einrichten/{TOKEN}/ü")
            # Kein Browser schickt Umlaute roh; gunicorn lehnt ab und meldet die Anfragezeile.
            assert b" 400 " in ask(address, f"/verleih/kalender/?name=Müller {NAME}")
            ask(address, f"/langsam/?suche={NAME}")
        finally:
            server.terminate()
            server.wait(timeout=30)
    yield output.read_text()


def test_requests_are_logged_with_their_path_only(log: str) -> None:
    """Das Zugriffsprotokoll bleibt brauchbar: Methode, Pfad und Status stehen weiter darin."""
    for path in ("/verleih/entleiher/suche/", "/theke/ausgabe/entleiher/suche/", "/verleih/"):
        assert f'"GET {path} HTTP/1.1" 200' in log


def test_neither_query_string_nor_referer_reach_the_log(log: str) -> None:
    assert NAME not in log
    assert "004711" not in log
    assert not re.search(r"suche=|name=|next=|ansicht=", log)
    assert "psagent.example" not in log  # Referer und HX-Current-URL


def test_errors_are_logged_without_the_query_string(log: str) -> None:
    """Bei einer Zeitüberschreitung und bei ungültigen Anfragen schreibt gunicorn die Adresse ins
    Fehlerprotokoll, unabhängig vom Format des Zugriffsprotokolls."""
    assert "WORKER TIMEOUT" in log
    assert "Error handling request GET /langsam/?…" in log
    assert "Invalid HTTP request line: 'GET /verleih/kalender/?…" in log
    assert "Müller" not in log


def test_setup_links_are_logged_without_their_token(log: str) -> None:
    """Der Link gilt wie ein Passwort; die Datenbank kennt darum nur die Prüfsumme des Tokens."""
    for path in ("/einrichten/…/", "/einrichten/…/passwort/", "/einrichten/…"):
        assert f'"GET {path} HTTP/1.1" 200' in log
    assert "Invalid HTTP request line: 'GET /einrichten/…/" in log
    assert TOKEN not in log


def test_a_path_cannot_forge_a_log_line(log: str) -> None:
    """Der Pfad steht so im Protokoll, wie er kam, nicht dekodiert mit echtem Zeilenumbruch."""
    assert '"GET /pfad%0Agefaelschte-zeile HTTP/1.1" 200' in log
    assert not any(line.startswith("gefaelschte-zeile") for line in log.splitlines())


def test_compose_keeps_the_start_command_of_the_image() -> None:
    """Sonst prüfte dieser Test ein Startkommando, das auf dem Server nicht läuft."""
    app = yaml.safe_load((V2 / "deploy" / "compose.yaml").read_text())["services"]["app"]

    assert "command" not in app and "entrypoint" not in app
    assert "GUNICORN_CMD_ARGS" not in app["environment"]
    assert "GUNICORN_CMD_ARGS" not in (V2 / "deploy" / "psagent.env.example").read_text()
