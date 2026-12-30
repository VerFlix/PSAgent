"""Verwaltungsbefehl: Notfallmappe erneuern (für den Timer, alle 10 Minuten, #246)."""

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from emergency import binder as service


class Command(BaseCommand):
    help = (
        "Erzeugt eine Notfallmappe mit neuen Formularnummern, wenn sich seit der letzten etwas "
        "geändert hat und seitdem Ruhe ist."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--sofort", action="store_true", help="In jedem Fall gleich eine neue Mappe erzeugen."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        binder = service.create_binder(actor=None) if options["sofort"] else service.refresh()
        if binder is None:
            latest = service.latest_binder()
            waiting = latest is not None and service.changes_since(latest) is not None
            self.stdout.write(
                "Änderungen seit der letzten Notfallmappe; sie folgt, sobald Ruhe ist."
                if waiting
                else "Keine neue Notfallmappe nötig."
            )
            return
        self.stdout.write(f"{binder} gespeichert: {service.path_of(binder)}")
        for title, numbers in service.ranges(binder):
            self.stdout.write(f"  {title}: {numbers}")
