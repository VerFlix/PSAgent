"""Verwaltungsbefehl: eine leere Datenbank als Übung markieren (#226)."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from training import state


class Command(BaseCommand):
    help = (
        "Markiert die Datenbank als Übung. Geht nur mit PSAGENT_TRAINING=1, nur solange sie leer "
        "ist, und nur als Besitzer der Datenbank."
    )
    # Läuft auch vor der ersten Migration.
    requires_migrations_checks = False

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            if state.enabled() and state.marked():
                self.stdout.write("Die Datenbank ist schon als Übung markiert.")
                return
            state.mark()
        except state.TrainingError as error:
            raise CommandError(str(error)) from error
        except DatabaseError as error:
            raise CommandError(f"Nicht markiert: {error}") from error
        self.stdout.write("Die Datenbank ist jetzt als Übung markiert.")
