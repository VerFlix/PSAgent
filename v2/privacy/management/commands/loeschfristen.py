"""Verwaltungsbefehl: Personendaten nach Ablauf der Löschfrist löschen (für den täglichen Timer).

Nennt Entleiher nur mit Nummer, damit im Protokoll des Timers keine Namen stehen. Löscht im
selben Lauf alte Anmeldeprotokolle (Theke und Passwort-Anmeldung, #171) und Bilddateien gelöschter
Befundfotos, die eine eingespielte Sicherung zurückgebracht hat (#219), und nennt nur Anzahlen.
`--entleiher` löscht nur diesen einen Entleiher.
"""

from datetime import date
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from inspections import photos
from lending.models import Borrower
from privacy import services


class Command(BaseCommand):
    help = (
        "Löscht Personendaten aller Entleiher, deren Löschfrist abgelaufen ist (#63), und alte "
        "Anmeldeprotokolle (#171)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--probelauf", action="store_true", help="Nur anzeigen, was gelöscht würde."
        )
        parser.add_argument(
            "--stichtag", type=date.fromisoformat, help="Datum statt heute (JJJJ-MM-TT)."
        )
        parser.add_argument(
            "--entleiher",
            type=int,
            metavar="NR",
            help="Nur diesen Entleiher sofort löschen, z. B. auf Antrag (Art. 17 DSGVO).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if options["entleiher"] is not None:
            self._erase_one(options["entleiher"])
            return
        dry_run = options["probelauf"]
        due = services.run_retention(options["stichtag"], dry_run=dry_run)
        for entry in due:
            self.stdout.write(
                f"  Entleiher #{entry.borrower.pk}, letzte Aktivität {entry.last_activity:%Y}"
            )
        if dry_run:
            self.stdout.write(f"Probelauf: {len(due)} Entleiher würden gelöscht.")
        else:
            self.stdout.write(f"{len(due)} Entleiher gelöscht.")
        logs = services.run_login_retention(options["stichtag"], dry_run=dry_run)
        self.stdout.write(
            f"{'Probelauf: ' if dry_run else ''}Anmeldeprotokolle vor dem {logs.before:%d.%m.%Y}: "
            f"{logs.counter} an der Theke, {logs.access_log} mit Passwort, {logs.failures} "
            f"Fehlversuche {'würden gelöscht' if dry_run else 'gelöscht'}."
        )
        if left := photos.remove_erased_files(dry_run=dry_run):
            self.stdout.write(
                f"{'Probelauf: ' if dry_run else ''}{left} "
                f"{'gelöschtes Befundfoto war' if left == 1 else 'gelöschte Befundfotos waren'} "
                f"wieder da; Dateien {'würden gelöscht' if dry_run else 'gelöscht'}."
            )

    def _erase_one(self, number: int) -> None:
        borrower = Borrower.objects.filter(pk=number).first()
        if borrower is None:
            raise CommandError(f"Entleiher #{number} gibt es nicht.")
        try:
            services.erase_borrower(borrower, actor=None)
        except services.PrivacyError as error:
            raise CommandError(f"Entleiher #{number}: {error}") from error
        self.stdout.write(f"Entleiher #{number} gelöscht.")
