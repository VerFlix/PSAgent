"""Verwaltungsbefehl: Übungsinstanz leeren (#226). Auf der echten Instanz bricht er ab.

Im Betrieb ruft ihn `deploy/uebung-zuruecksetzen.sh` auf, das die Übung danach neu füllt.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DatabaseError

from training import reset, state


class Command(BaseCommand):
    help = (
        "Löscht ALLE Daten der Übungsinstanz und legt leere Tabellen an. Bricht ab, wenn "
        "PSAGENT_TRAINING=1 fehlt oder die Datenbank nicht als Übung markiert ist."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--pruefen", action="store_true", help="nur die Merkmale prüfen, nichts löschen"
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            state.require()
            if options["pruefen"]:
                self.stdout.write("Übungsinstanz: Einstellung und Marke sind da.")
                return
            reset.wipe()
        except state.TrainingError as error:
            raise CommandError(f"Abgebrochen, nichts gelöscht. {error}") from error
        except DatabaseError as error:
            raise CommandError(f"Leeren gescheitert: {error}") from error
        self.stdout.write("Die Übungsinstanz ist leer.")
