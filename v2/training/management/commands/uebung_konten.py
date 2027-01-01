"""Verwaltungsbefehl: Übungskonten je Rolle anlegen und die Zugänge einmal ausgeben (#226)."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from accounts.services import INVITATION_HOURS, AccountError
from training import accounts, state


class Command(BaseCommand):
    help = "Legt auf der Übungsinstanz je Rolle ein Konto an und zeigt die Zugänge einmal an."

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            created = accounts.create()
        except (state.TrainingError, AccountError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write("Übungskonten (Zugänge stehen nur hier):")
        for access in created:
            secret = f"Passwort {access.password}" if access.password else access.link
            self.stdout.write(f"  {access.role:21} {access.username:17} {secret}")
        self.stdout.write(
            f"Die Links gelten einmal und {INVITATION_HOURS} Stunden, nur mit YubiKey. Danach "
            "freigeben: manage.py yubikey_freigeben <benutzername>"
        )
