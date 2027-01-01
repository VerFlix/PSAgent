"""Der Bestand der Übung passt zu den Aufgaben, und jede Rolle darf ihre Seiten öffnen (#226)."""

from collections import Counter
from pathlib import Path

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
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
    for role in Role:
        user = make_inspector(role=role, qualified=role == Role.PPE_EXPERT)
        client.force_login(user)
        page = client.get(reverse("training:tasks")).content.decode()

        for other, tasks in TASKS.items():
            for task in tasks:
                assert (task.title in page) is user.has_role(other), (role, task.title)
                if user.has_role(other):
                    status = client.get(reverse(task.view)).status_code
                    assert status == 200, (role, task.title)


def test_every_role_has_tasks() -> None:
    assert set(TASKS) == set(Role) and all(TASKS.values())
