"""Der Bestand der Übung passt zu den Aufgaben, und jede Rolle darf ihre Seiten öffnen (#226)."""

from collections import Counter
from pathlib import Path

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from accounts.models import Role
from counter.kinds import Kind, by_code, parts_of
from inventory.models import Component, Part, PartStatus
from legacy.testdata import TRAINING_EI_PREFIX, build_legacy_db
from lending.models import BorrowerContact, Loan, LoanStatus
from tests.helpers import make_inspector
from training.tasks import TASKS

pytestmark = pytest.mark.django_db


@pytest.fixture
def stock(training: None, tmp_path: Path) -> None:
    """Wie nach `uebung-zuruecksetzen.sh`: heute erzeugt, mit dem echten Import übernommen."""
    build_legacy_db(tmp_path / "alt", "s7", 7, reference_date=timezone.localdate(), training=True)
    call_command("legacy_import", str(tmp_path / "alt"), verbosity=0)


def kind_of(code: str) -> Kind:
    kind = by_code(code)
    assert kind is not None, code
    return kind


def kinds(loans: list[Loan]) -> set[str]:
    """Erstes Wort des Namens: „Klettergurt Testmodell B2“ ist ein Klettergurt."""
    return {loan.part.name.split()[0] for loan in loans}


def test_stock_fits_the_tasks(stock: None, client: Client) -> None:
    today = timezone.localdate()
    loans = list(Loan.objects.select_related("part"))
    lent = [loan for loan in loans if loan.status == LoanStatus.LENT]
    reserved = [loan for loan in loans if loan.status == LoanStatus.RESERVED]

    assert [loan for loan in lent if loan.end < today], "überfällige Ausleihe"
    assert "Klettersteigset" in kinds([loan for loan in lent if loan.end == today])
    assert {"Klettergurt", "Kletterhelm"} <= kinds(
        [loan for loan in reserved if loan.start == today]
    )
    status = Counter(part.status() for part in Part.objects.all())
    assert status[PartStatus.NEW] and status[PartStatus.LOCKED]
    spellings = set(Component.objects.values_list("manufacturer", flat=True))
    assert len([name for name in spellings if "alpin" in name.lower()]) > 1, spellings

    # Inventur nur der Seile und Prüfpunkte für Gurte: Die Arten kommen aus der EI.
    ropes, harnesses = kind_of("S"), kind_of("G")
    assert ropes.label == "Seil" and harnesses.label == "Klettergurt"
    free = [part for part in parts_of(ropes) if part.status() == PartStatus.RELEASED]
    assert len(free) >= 3, "Seile für die Inventur"
    assert parts_of(harnesses).exists()
    assert len(lent) >= 3, "überfällig, Schaden und „Unsicher“ brauchen je eine Ausleihe"

    client.force_login(make_inspector())
    page = client.get(reverse("inventory:part_list"), {"q": "Klettergurt"}).content.decode()
    assert TRAINING_EI_PREFIX in page


def test_every_ei_belongs_to_the_training_stock(stock: None) -> None:
    """Kein Etikett der Übung lässt sich mit einem Teil des Vereins verwechseln."""
    eis = [ei for ei in Component.objects.values_list("ei", flat=True) if ei]

    assert sum(ei.startswith(TRAINING_EI_PREFIX) for ei in eis) >= 40
    assert not [ei for ei in eis if ei.upper().startswith("DAV")]


def test_people_are_invented(stock: None) -> None:
    emails = [email for email in BorrowerContact.objects.values_list("email", flat=True) if email]

    assert emails and all(
        email.endswith((".example", "@example.org", "@example.com")) for email in emails
    )


def test_every_role_may_open_the_pages_of_its_tasks(stock: None, client: Client) -> None:
    """Ohne Sachkunde (Admin der Übung) fehlen die Prüfaufgaben, statt ins Leere zu führen."""
    accounts = [(role, role == Role.PPE_EXPERT) for role in Role] + [(Role.ADMIN, True)]
    for role, qualified in accounts:
        user = make_inspector(role=role, qualified=qualified)
        client.force_login(user)
        page = client.get(reverse("training:tasks")).content.decode()

        for other, tasks in TASKS.items():
            shown = user.has_role(other) and (qualified or other != Role.PPE_EXPERT)
            for task in tasks:
                assert (escape(task.title) in page) is shown, (role, task.title)
                if shown:
                    status = client.get(reverse(task.view)).status_code
                    assert status == 200, (role, task.title)


def test_every_role_has_tasks() -> None:
    assert set(TASKS) == set(Role) and all(TASKS.values())
