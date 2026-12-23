"""Management-Befehl `legacy_import` (#10)."""

import errno
import os
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command

from inventory.models import Part
from tests.legacy.conftest import Generate

pytestmark = pytest.mark.django_db


def run(*args: str) -> str:
    out = StringIO()
    call_command("legacy_import", *args, stdout=out)
    return out.getvalue()


def test_dry_run_prints_report_and_writes_nothing(
    generated_sources: Generate, media_root: Path
) -> None:
    output = run(str(generated_sources().main_db.parent), "--probelauf")

    assert output.startswith("# Importbericht (Probelauf)")
    assert "## Anzahl je Tabelle" in output
    assert not Part.objects.exists()


def test_import_writes_report_file(
    generated_sources: Generate, media_root: Path, tmp_path: Path
) -> None:
    report = tmp_path / "bericht.md"

    run(str(generated_sources().main_db.parent), "--bericht", str(report))

    assert report.read_text(encoding="utf-8").startswith("# Importbericht (Import)")
    assert Part.objects.exists()


def test_existing_report_file_is_not_overwritten(
    generated_sources: Generate, tmp_path: Path
) -> None:
    report = tmp_path / "bericht.md"
    report.write_text("alt", encoding="utf-8")

    with pytest.raises(CommandError, match="überschreibt nichts"):
        run(str(generated_sources().main_db.parent), "--probelauf", "--bericht", str(report))

    assert report.read_text(encoding="utf-8") == "alt"


def full_disk(*_: object) -> None:
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


def test_without_report_nothing_is_imported(
    generated_sources: Generate, media_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Der Bericht nennt, was zu klären ist; ein zweiter Import ginge nicht mehr."""
    source, report = str(generated_sources().main_db.parent), tmp_path / "bericht.md"

    with pytest.raises(CommandError, match="Nichts übernommen"):
        run(source, "--bericht", str(tmp_path / "fehlt" / "bericht.md"))
    assert not Part.objects.exists()

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", full_disk)
        with pytest.raises(CommandError, match="Nichts übernommen"):
            run(source, "--bericht", str(report))
    assert not Part.objects.exists() and not report.exists()

    run(source, "--bericht", str(report))  # danach geht es ohne Aufräumen weiter
    assert Part.objects.exists() and report.exists()


def test_failed_output_does_not_hide_the_import(
    generated_sources: Generate, media_root: Path, tmp_path: Path
) -> None:
    """Die Ausgabe kommt nach dem Abschluss; scheitert sie, sagt der Befehl das auch so."""

    class Full(StringIO):
        def write(self, text: str) -> int:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    report = tmp_path / "bericht.md"
    source = str(generated_sources().main_db.parent)

    with pytest.raises(CommandError, match="sind übernommen") as caught:
        call_command("legacy_import", source, "--bericht", str(report), stdout=Full())

    assert caught.value.returncode == 3 and str(report) in str(caught.value)
    assert Part.objects.exists() and "## Import-Siegel" in report.read_text(encoding="utf-8")


def test_errors_become_command_errors(tmp_path: Path) -> None:
    with pytest.raises(CommandError, match="fehlt"):
        run(str(tmp_path), "--probelauf")
