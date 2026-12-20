"""Feste Versionen und Prüfsummen für das Signier-Tool auf dem PC (#105).

`signiertool/requirements.txt` kommt aus `uv.lock` und muss dazu passen: Was CI und Tests prüfen,
landet so auch auf dem Signier-PC. Das Installationsskript installiert mit `--require-hashes`;
ein ausgetauschtes Paket gleicher Version fiele damit auf. Ändert sich `uv.lock` (etwa durch
Dependabot), schlägt der erste Test fehl, bis die Liste neu erzeugt ist (Befehl siehe EXPORT).
"""

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

V2 = Path(__file__).resolve().parents[2]
REQUIREMENTS = V2 / "signiertool" / "requirements.txt"
SCRIPT = V2 / "signiertool" / "installieren.ps1"
WORKFLOW = V2.parent / ".github" / "workflows" / "v2-ci.yml"
EXPORT = [
    "uv",
    "export",
    "--frozen",
    "--package",
    "psagent-signieren",
    "--no-dev",
    "--no-emit-workspace",
    "--format",
    "requirements-txt",
    "-o",
    "signiertool/requirements.txt",
]


def test_requirements_match_the_lock() -> None:
    uv = shutil.which("uv")
    assert uv is not None, "uv fehlt; die Tests laufen mit `uv run pytest`."

    exported = subprocess.run(  # noqa: S603 – fester Befehl ohne Eingaben
        [uv, *EXPORT[1:-2], "--no-header"],
        cwd=V2,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    stored = REQUIREMENTS.read_text()
    body = "\n".join(line for line in stored.splitlines() if not line.startswith("#")) + "\n"

    assert body.strip() == exported.strip(), (
        "signiertool/requirements.txt passt nicht zu uv.lock. Neu erzeugen mit: " + " ".join(EXPORT)
    )


def test_every_package_is_pinned_with_a_hash() -> None:
    entries = re.split(r"\n(?=\S)", REQUIREMENTS.read_text())
    packages = [entry for entry in entries if entry and not entry.startswith("#")]

    assert len(packages) >= 10
    for entry in packages:
        assert re.match(r"^[a-z0-9._-]+==[^\s]+", entry), entry.splitlines()[0]
        assert "--hash=sha256:" in entry, entry.splitlines()[0]
    names = {entry.split("==")[0] for entry in packages}
    assert {"pyhanko", "python-pkcs11", "pypdf", "cryptography"} <= names


def test_install_script_requires_hashes() -> None:
    """Das Skript läuft unter Windows (erprobt lokal); hier nur, dass es die Liste erzwingt."""
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    script = "\n".join(line for line in lines if not line.lstrip().startswith("#"))

    installs = [line for line in script.splitlines() if '"pip", "install"' in line]
    assert installs and all('"--require-hashes"' in line for line in installs), installs
    assert "requirements.txt" in script
    assert "uv tool install" not in script  # prüft keine Prüfsummen (#105)
    # Das Tool selbst wird kopiert, nicht gebaut: kein Build-Werkzeug ohne Prüfsumme.
    assert not any("$Source" in line for line in installs), installs
    # Isoliert starten: kein Code aus dem aktuellen Ordner (z. B. Downloads mit dem PDF).
    starts = [line for line in script.splitlines() if "psagent_signieren.cli" in line]
    assert starts and all("-I -m psagent_signieren.cli" in line for line in starts), starts


# --- Windows PowerShell 5.1 (#198) ---


def code_lines() -> list[str]:
    """Die ausgeführten Zeilen des Skripts, ohne Kommentare und Leerzeilen."""
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line.strip() and not line.lstrip().startswith("#")]


def test_install_script_has_no_umlauts_in_what_runs() -> None:
    """Windows PowerShell 5.1 liest das Skript (UTF-8 ohne BOM) als ANSI; Umlaute in Texten kämen
    verstümmelt an. In Kommentaren stören sie nicht."""
    assert SCRIPT.read_bytes()[:3] != b"\xef\xbb\xbf"
    assert [line for line in code_lines() if not line.isascii()] == []


def test_install_script_never_redirects_error_output_in_powershell() -> None:
    """Mit `$ErrorActionPreference = "Stop"` macht Windows PowerShell 5.1 aus umgeleiteter
    Fehlerausgabe eines Programms (`2>$null`, `2>&1`) einen abbrechenden Fehler. So brach jede
    Erstinstallation ab, weil `uv tool uninstall` meldet, dass nichts installiert ist."""
    redirected = [line for line in code_lines() if re.search(r"2>\s*(\$null|&1)", line)]

    assert redirected == []
    assert '$ErrorActionPreference = "Stop"' in code_lines()  # echte Fehler brechen weiter ab
    uninstall = [line for line in code_lines() if "uv tool uninstall" in line]
    assert uninstall == ['& cmd /c "uv tool uninstall psagent-signieren >nul 2>nul"']


def workflow_jobs() -> dict[str, Any]:
    data = yaml.safe_load(WORKFLOW.read_text())
    assert isinstance(data, dict)
    jobs = data["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def test_ci_installs_the_tool_twice_with_windows_powershell() -> None:
    """Der Job führt das Skript wirklich aus, wie auf dem Signier-PC: mit `powershell` (5.1, nicht
    `pwsh`), als Erstinstallation und als Aktualisierung, danach startet `signieren`."""
    job = workflow_jobs()["signiertool-windows"]
    assert job["runs-on"].startswith("windows-")
    runs = [str(step.get("run", "")) for step in job["steps"]]
    installs = [run for run in runs if "installieren.ps1" in run and "kaputt" not in run]
    assert len(installs) == 2, installs
    windows_powershell = re.compile(
        r"(^|\n)powershell(\.exe)? -NoProfile -ExecutionPolicy Bypass -File "
    )
    for run in installs:
        assert windows_powershell.search(run), run
        assert "pwsh" not in run
    assert any(re.search(r"(^|\n)(call )?signieren --help", run) for run in runs), runs
    # Echte Fehler brechen ab: eine falsche Prüfsumme muss die Installation scheitern lassen.
    assert any("kaputt" in run and "installieren.ps1" in run for run in runs), runs


def test_ci_actions_are_pinned_and_publish_waits_for_windows() -> None:
    jobs = workflow_jobs()
    for name, job in jobs.items():
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), (name, step)
    assert "signiertool-windows" in jobs["publish"]["needs"]
