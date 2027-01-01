"""Übungskonten je Rolle (#226), mit erfundenen Namen.

Es gelten dieselben Regeln wie im Echtbetrieb, ohne Ausnahme: Admin und PSA-Sachkundig melden sich
nur mit bescheinigtem und freigegebenem YubiKey an (#96) und bekommen deshalb einen
Einrichtungslink. Die übrigen Konten bekommen ein zufälliges Passwort. Passwörter und Links
entstehen bei jedem Zurücksetzen neu, stehen nur in der Ausgabe des Befehls und nie im Repo.
"""

import secrets
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from accounts import services
from accounts.models import Role
from mailer.digests import absolute_link
from training import state

# Benutzername, erfundener Name, Rolle
ACCOUNTS = (
    ("uebung-admin", "Ada", "Übungsadmin", Role.ADMIN),
    ("uebung-psa", "Pit", "Übungsprüfer", Role.PPE_EXPERT),
    ("uebung-trainer", "Tilo", "Übungstrainer", Role.TRAINER),
    ("uebung-verleiher", "Vera", "Übungsverleih", Role.LENDER),
    ("uebung-viewer", "Viola", "Übungsgast", Role.VIEWER),
)
QUALIFIED = Role.PPE_EXPERT
# Ohne Zeichen, die sich beim Abtippen verwechseln lassen; 4 Blöcke zu 4 Zeichen, rund 79 Bit.
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


@dataclass(frozen=True)
class Access:
    username: str
    role: str
    password: str = ""
    link: str = ""


def _password() -> str:
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(4))


@transaction.atomic
def create() -> list[Access]:
    """Legt die Konten an, dazu eine erfundene Sachkunde für das PSA-Konto."""
    state.require()
    result = []
    for username, first, last, role in ACCOUNTS:
        user, token = services.create_account(
            username, first_name=first, last_name=last, role=role, actor=None
        )
        if user.requires_yubikey:
            link = absolute_link("accounts:enroll", token)
            result.append(Access(username, role.label, link=link))
        else:
            password = _password()
            user.set_password(password)
            user.save(update_fields=["password"])
            result.append(Access(username, role.label, password=password))
        if role == QUALIFIED:
            today = timezone.localdate()
            services.grant_qualification(
                user,
                valid_from=today - timedelta(days=30),
                valid_until=today + timedelta(days=365),
                evidence="Erfundener Lehrgang (Übung)",
                actor=None,
            )
    return result
