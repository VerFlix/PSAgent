"""Verwaltungsbefehl: Personendaten nach Ablauf der Löschfrist löschen (für den täglichen Timer).

Nennt Entleiher nur mit Nummer, damit im Protokoll des Timers keine Namen stehen. Löscht im
selben Lauf alte Anmeldeprotokolle (Theke und Passwort-Anmeldung, #171), Bilddateien gelöschter
Befund- und Schadensfotos sowie Notfallmappen mit gelöschten Entleihern, die eine eingespielte
Sicherung zurückgebracht hat (#219, #220, #170), und Schadensfotos, die nie abgeschickt wurden.
Nennt nur Anzahlen. `--entleiher` löscht nur diesen einen Entleiher.
"""

from collections.abc import Iterable
from datetime import date
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from core import photo_files
from core.photo_files import PhotoFiles
from emergency import binder
from inspections.models import ResultPhoto
from inventory import damage_photos
from inventory.models import DamagePhoto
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
        self._photos(dry_run=dry_run)
        self._binders(dry_run=dry_run)

    def _photos(self, *, dry_run: bool) -> None:
        """Gelöschte Bilddateien, die wieder da sind, und liegengebliebene Schadensfotos."""
        prefix, done = ("Probelauf: ", "würden gelöscht") if dry_run else ("", "gelöscht")
        erased: tuple[tuple[str, Iterable[PhotoFiles]], ...] = (
            ("Befundfoto", ResultPhoto.objects.filter(erasure__isnull=False)),
            ("Schadensfoto", DamagePhoto.objects.filter(erasure__isnull=False)),
        )
        for label, photos in erased:
            if left := photo_files.remove_again(photos, dry_run=dry_run):
                was = f"gelöschtes {label} war" if left == 1 else f"gelöschte {label}s waren"
                self.stdout.write(f"{prefix}{left} {was} wieder da; Dateien {done}.")
        if stale := damage_photos.discard_stale(dry_run=dry_run):
            what = "abgeschicktes Schadensfoto" if stale == 1 else "abgeschickte Schadensfotos"
            self.stdout.write(f"{prefix}{stale} nicht {what}: {done}.")

    def _binders(self, *, dry_run: bool) -> None:
        """Notfallmappen mit gelöschten Entleihern, die wieder da oder liegengeblieben sind."""
        if left := binder.remove_erased(dry_run=dry_run):
            prefix, done = "", "gelöscht"
            if dry_run:
                prefix, done = "Probelauf: ", f"{'würde' if left == 1 else 'würden'} gelöscht"
            what = f"Notfallmappe{'' if left == 1 else 'n'} mit gelöschten Entleihern"
            self.stdout.write(f"{prefix}{left} {what}: {done}.")

    def _erase_one(self, number: int) -> None:
        borrower = Borrower.objects.filter(pk=number).first()
        if borrower is None:
            raise CommandError(f"Entleiher #{number} gibt es nicht.")
        try:
            services.erase_borrower(borrower, actor=None)
        except services.PrivacyError as error:
            raise CommandError(f"Entleiher #{number}: {error}") from error
        self.stdout.write(f"Entleiher #{number} gelöscht.")
