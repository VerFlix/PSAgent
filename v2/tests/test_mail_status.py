"""Startseite, Statuszeile zum Mailversand für den Admin (#237, Entscheidung Felix, 30.12.2026)."""

import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import Role, User
from inventory import lock_digest
from inventory.models import EventKind, LockDigestSetting
from inventory.services import create_product, link_document, record_event
from lending import digest, reminders
from lending.models import Booking, BorrowerContact, DigestSetting, Reminder, ReminderSwitch
from lending.services import create_borrower, lend, return_loans
from psagent import mail_status
from tests.helpers import adopt_inspection, make_inspector

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
Late = Callable[..., Booking]


def day(offset: int) -> date:
    return timezone.localdate() + offset * DAY


@pytest.fixture
def staff() -> User:
    return make_inspector(role=Role.ADMIN, qualified=False)


@pytest.fixture
def signature() -> dict[str, Any]:
    return {"quick_check": True, "signature": [[[1, 1], [2, 2]]], "signer_name": "Kim Beispiel"}


@pytest.fixture
def late(staff: User, signature: dict[str, Any]) -> Late:
    """Heute erfasste Ausleihe mit nur einem Tag, sonst heute: überfällig ab morgen."""

    def make(number: int = 1, email: str = "kim@example.org", on: int = 0) -> Booking:
        part = create_product({"designation": "Klettergurt", "ei": f"TST-M-{number}"})
        part.documents.add(link_document(f"https://example.org/{number}.pdf", title="GAL"))
        adopt_inspection([part], next_due=day(300))
        person = create_borrower(f"Kim Beispiel {number}", address="Teststraße 1", email=email)
        return lend(person, [part], day(on), day(on), actor=staff, gal_provided=True, **signature)

    return make


def switch_on(staff: User) -> None:
    digest.configure(True, ["verleih@example.org"], actor=staff)
    lock_digest.configure(True, ["psa@example.org"], actor=staff)


def stuck(on: date) -> dict[str, bool]:
    return {line.label: line.stuck for line in mail_status.lines(on)}


REMINDERS, OVERDUE, LOCKS = (
    "Erinnerungen an Entleiher",
    "Sammelmail zu überfälligen Ausleihen",
    "Sammelmail zu neuen Sperren",
)


def test_states_and_last_mail(staff: User, late: Late, mailoutbox: list[Any]) -> None:
    before = {line.label: (line.on, line.last) for line in mail_status.lines(day(0))}
    assert before == {REMINDERS: (True, None), OVERDUE: (False, None), LOCKS: (False, None)}

    switch_on(staff)
    booking = late()
    record_event(booking.loans.get().part, EventKind.LOCKED, actor=staff, comment="Testgrund")
    reminders.run(day(1))
    digest.run(day(1))
    lock_digest.run(day(1))

    assert len(mailoutbox) == 3
    for line in mail_status.lines(day(1)):
        assert line.on and line.last is not None and not line.stuck


def test_a_mail_from_yesterday_that_was_not_sent_is_stuck(staff: User, late: Late) -> None:
    """Fällig morgen; übermorgen ist der Lauf von gestern ausgeblieben."""
    switch_on(staff)
    late()

    assert not any(stuck(day(1)).values())
    assert stuck(day(2)) == {REMINDERS: True, OVERDUE: True, LOCKS: False}


def test_address_added_after_the_run_is_not_stuck(staff: User, late: Late) -> None:
    switch_on(staff)
    late()
    BorrowerContact.objects.update(updated_at=timezone.now() + DAY)

    assert stuck(day(2)) == {REMINDERS: False, OVERDUE: True, LOCKS: False}
    assert stuck(day(3))[REMINDERS]


def test_loan_entered_after_the_run_is_not_stuck(
    late: Late, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Heute nacherfasst, seit fünf Tagen überfällig: Der nächste Lauf kommt erst noch."""
    DigestSetting.objects.create(enabled=True, recipients=["a@example.org"], at=_ago(20))
    with monkeypatch.context() as patch:
        patch.setattr("lending.services.today", lambda: day(-5))
        late(on=-5)
    BorrowerContact.objects.update(updated_at=_ago(20))

    assert not any(stuck(day(1)).values())
    assert stuck(day(2)) == {REMINDERS: True, OVERDUE: True, LOCKS: False}


def test_an_unsent_lock_is_stuck(staff: User) -> None:
    part = create_product({"designation": "Klettergurt", "ei": "TST-M-1"})
    # Nacherfasst mit einem Datum von letzter Woche: Es zählt, seit wann PSAgent die Sperre kennt.
    LockDigestSetting.objects.create(enabled=True, recipients=["a@example.org"], at=_ago(20))
    record_event(part, EventKind.LOCKED, actor=staff, comment="Testgrund", at=_ago(7))

    assert not stuck(day(1))[LOCKS]
    assert stuck(day(2))[LOCKS]


def _ago(days: int) -> Any:
    return timezone.now() - days * DAY


def test_sent_mail_is_not_stuck(staff: User, late: Late, mailoutbox: list[Any]) -> None:
    switch_on(staff)
    booking = late()
    record_event(booking.loans.get().part, EventKind.LOCKED, actor=staff, comment="Testgrund")
    reminders.run(day(1))
    digest.run(day(1))
    lock_digest.run(day(1))

    assert not any(stuck(day(2)).values())


def test_returned_in_time_or_without_address_is_not_stuck(
    staff: User, late: Late, signature: dict[str, Any]
) -> None:
    switch_on(staff)
    booking = late(1)
    return_loans(list(booking.loans.all()), actor=staff, **signature)
    assert not any(stuck(day(2)).values())

    late(2)
    BorrowerContact.objects.update(email="")
    assert stuck(day(2)) == {REMINDERS: False, OVERDUE: True, LOCKS: False}


def test_switched_off_is_not_stuck(staff: User, late: Late) -> None:
    booking = late()
    reminders.set_booking_enabled(booking, False, actor=staff)
    assert not any(stuck(day(2)).values())

    reminders.set_booking_enabled(booking, True, actor=staff)
    assert stuck(day(2))[REMINDERS]
    reminders.set_enabled(False, actor=staff)
    assert not any(stuck(day(2)).values())


def test_just_switched_on_is_not_stuck(staff: User, late: Late) -> None:
    """Der nächste Lauf kommt erst noch."""
    late()
    after = timezone.now() + 1 * DAY
    ReminderSwitch.objects.create(enabled=True, actor=staff, at=after)
    DigestSetting.objects.create(enabled=True, recipients=["a@example.org"], actor=staff, at=after)

    assert not any(stuck(day(2)).values())
    assert stuck(day(3)) == {REMINDERS: True, OVERDUE: True, LOCKS: False}


def test_backlog_after_an_outage_is_not_stuck(late: Late) -> None:
    """Je Lauf geht höchstens eine Erinnerung raus; die nächste folgt am Tag darauf."""
    loan = late().loans.get()
    Reminder.objects.create(loan=loan, number=1, sent_at=timezone.now() + 9 * DAY)

    assert reminders.due(day(9))  # die zweite ist auch schon fällig
    assert not stuck(day(10))[REMINDERS]
    assert stuck(day(11))[REMINDERS]


@pytest.mark.parametrize("role", [Role.VIEWER, Role.LENDER, Role.TRAINER, Role.PPE_EXPERT])
def test_only_the_admin_sees_the_mail_status(role: Role, client: Client) -> None:
    client.force_login(make_inspector(role=role))
    response = client.get("/")
    assert response.context["mail"] == [] and "E-Mail-Versand" not in response.content.decode()

    client.force_login(make_inspector(role=Role.ADMIN, qualified=False))
    page = client.get("/").content.decode()
    assert "E-Mail-Versand" in page
    assert re.search(rf"{REMINDERS}</a>\s*<span[^>]*>an</span>", page)


def test_start_page_warns_when_a_mail_is_stuck(
    late: Late, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    late()
    client.force_login(make_inspector(role=Role.ADMIN, qualified=False))

    def warned(on: date) -> bool:
        monkeypatch.setattr("lending.services.today", lambda: on)
        page = client.get("/").content.decode()
        assert ("hängt</span>" in page) == ("nicht rausgegangen" in page)
        return "hängt</span>" in page

    assert not warned(day(1))
    assert warned(day(2))


def test_queries_do_not_grow_with_the_loans(staff: User, late: Late) -> None:
    switch_on(staff)
    late(1)
    with CaptureQueriesContext(connection) as few:
        mail_status.lines(day(2))
    for number in range(2, 8):
        late(number)

    with CaptureQueriesContext(connection) as many:
        mail_status.lines(day(2))

    assert len(few) == len(many)
