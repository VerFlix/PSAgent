"""Management-Befehl: Altdaten nach PSAgent 2.0 übernehmen, mit Probelauf (#10)."""

import os
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from legacy.importer import ImportReport, LegacyImportError, run_import

# Die Altdaten sind übernommen, nur die Ausgabe danach ist gescheitert.
IMPORTED_WITHOUT_OUTPUT = 3


class Command(BaseCommand):
    help = (
        "Übernimmt psa.db, psa_archiv.db und GAL/ aus einem Ordner in eine leere Datenbank. "
        "Mit --probelauf wird nichts geschrieben; der Bericht ist derselbe. Die Quellen werden "
        "nur lesend geöffnet."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("quelle", help="Ordner mit psa.db, ggf. psa_archiv.db und GAL/")
        parser.add_argument(
            "--probelauf", action="store_true", help="nichts schreiben, nur den Bericht erzeugen"
        )
        parser.add_argument(
            "--bericht",
            help="Bericht zusätzlich in diese Datei schreiben; geht das nicht, wird nichts "
            "übernommen",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        report_path = Path(options["bericht"]) if options["bericht"] else None
        if report_path is not None and report_path.exists():
            raise CommandError(f"{report_path} gibt es schon; der Bericht überschreibt nichts.")

        def save(report: ImportReport) -> None:
            if report_path is not None:
                _write(report_path, report.render())

        dry_run = options["probelauf"]
        try:
            report = run_import(Path(options["quelle"]), dry_run=dry_run, before_commit=save)
        except LegacyImportError as error:
            raise CommandError(str(error)) from error

        try:
            self.stdout.write(report.render())
            self.stdout.flush()
        except OSError as error:
            if dry_run:
                raise CommandError(f"Der Bericht ließ sich nicht ausgeben ({error}).") from error
            where = f"er steht in {report_path}" if report_path else "er ist verloren"
            raise CommandError(
                "Die Altdaten sind übernommen, nur die Ausgabe des Berichts ist gescheitert "
                f"({error}); {where}. Nicht noch einmal importieren.",
                returncode=IMPORTED_WITHOUT_OUTPUT,
            ) from error


def _write(path: Path, text: str) -> None:
    """Schreibt den Bericht bis auf die Platte oder gar nicht."""
    try:
        with path.open("x", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
    except OSError as error:
        if not isinstance(error, FileExistsError):
            path.unlink(missing_ok=True)
        raise CommandError(
            f"Der Bericht ließ sich nicht schreiben ({error}). Nichts übernommen."
        ) from error
