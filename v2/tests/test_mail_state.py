"""Zustand des Mailversands für die Startseite des Admins (#237): Was hätte gestern rausmüssen?"""

from datetime import date, datetime, time, timedelta
from typing import Any

import pytest
from django.core import mail
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from inventory import lock_digest
from inventory.models import EventKind, Part
from inventory.services import create_product, link_document, record_event
from lending import digest, reminders
from lending.models import Booking, Reminder
from lending.services import create_borrower, lend, return_loans
from mailer.digests import DigestError
from tests.helpers import adopt_inspection, make_inspector

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
FAILING = {"default": {"BACKEND": "tests.lending.test_receipts.FailingBackend"}}
SIGNED: dict[str, Any] = {
    "quick_check": True,
    "signature": [[[1, 1], [5, 5]]],
    "signer_name": "Kim Beispiel",
}


@pytest.fixture
def today() -> date:
    return timezone.localdate()


@pytest.fixture
def staff() -> User:
    return make_inspector(role=Role.LENDER, qualified=False)


@pytest.fixture
def part(today: date) -> Part:
    part = create_product({"designation": "Klettergurt", "ei": "TST-M1"})
    part.documents.add(link_document("https://example.org/gal.pdf", title="GAL"))
    adopt_inspection([part], next_due=today + 300 * DAY)
    return part


@pytest.fixture
def booking(part: Part, staff: User, today: date) -> Booking:
    """Heute erfasst, morgen zurück: Die erste Erinnerung ist übermorgen fällig."""
    kim = create_borrower("Kim Beispiel", address="Teststraße 1", email="kim@example.org")
    return lend(kim, [part], today, today + DAY, actor=staff, gal_provided=True, **SIGNED)


# --- Erinnerungen ---


def test_reminder_counts_once_a_run_should_have_sent_it(booking: Booking, today: date) -> None:
    assert [reminders.unsent(today + days * DAY) for days in range(5)] == [0, 0, 0, 1, 1]


def test_sent_reminder_is_fine_and_failed_one_counts(booking: Booking, today: date) -> None:
    first = today + 2 * DAY
    with override_settings(MAILERS=FAILING):
        reminders.run(first)
    assert reminders.unsent(first + DAY) == 1

    reminders.run(first)

    assert len(mail.outbox) == 1
    assert reminders.unsent(first + DAY) == 0
    assert reminders.unsent(today + 11 * DAY) == 1  # die zweite, am 8. Tag fällig


def test_catching_up_after_an_outage_is_no_failure(booking: Booking, today: date) -> None:
    """Der Lauf sendet je Vorgang eine Mail; die nächste kommt erst beim folgenden Lauf."""
    day = today + 20 * DAY
    noon = timezone.make_aware(datetime.combine(day - DAY, time(9)))
    Reminder.objects.create(loan=booking.loans.get(), number=1, sent_at=noon)

    assert reminders.unsent(day) == 0
    assert reminders.unsent(day + DAY) == 1


def test_only_what_the_run_had_to_send_counts(booking: Booking, staff: User, today: date) -> None:
    day = today + 9 * DAY
    assert reminders.unsent(day) == 1

    reminders.set_booking_enabled(booking, False, actor=staff)
    assert reminders.unsent(day) == 0
    reminders.set_booking_enabled(booking, True, actor=staff)
    assert reminders.unsent(day) == 1

    contact = booking.borrower.contact
    contact.email = " "
    contact.save()
    assert reminders.unsent(day) == 0
    contact.email = "kim@example.org"
    contact.save()

    reminders.set_enabled(False, actor=None)
    assert reminders.unsent(day) == 0
    reminders.set_enabled(True, actor=None)
    return_loans(list(booking.loans.all()), actor=staff, **SIGNED)
    assert reminders.unsent(day) == 0


def test_loan_entered_today_was_unknown_to_yesterdays_run(
    part: Part, staff: User, today: date, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nach dem Notbetrieb erfasste Ausleihen sind schon überfällig, aber kein Versandfehler."""
    kim = create_borrower("Kim Beispiel", address="Teststraße 1", email="kim@example.org")
    monkeypatch.setattr("lending.services.today", lambda: today - 9 * DAY)
    lend(kim, [part], today - 9 * DAY, today - 5 * DAY, actor=staff, gal_provided=True, **SIGNED)
    digest.configure(True, ["material@example.org"], actor=None)

    assert len(reminders.due(today - DAY)) == 1
    assert reminders.unsent(today) == 0 and not digest.unsent(today)
    assert reminders.unsent(today + 2 * DAY) == 1 and digest.unsent(today + 2 * DAY)


# --- Sammelmails ---


def test_overdue_digest(booking: Booking, today: date) -> None:
    late = today + 3 * DAY
    assert not digest.unsent(late)  # nicht eingerichtet
    digest.configure(True, ["material@example.org"], actor=None)

    assert [digest.unsent(today + days * DAY) for days in range(5)] == [
        False, False, False, True, True,
    ]  # fmt: skip
    with override_settings(MAILERS=FAILING), pytest.raises(DigestError):
        digest.run(late - DAY)
    assert digest.unsent(late)
    digest.run(late - DAY)
    assert not digest.unsent(late)
    assert digest.unsent(late + DAY)
    digest.run(late + DAY)  # der Lauf von heute holt es nach
    assert not digest.unsent(late + DAY)


def test_lock_digest(part: Part, today: date) -> None:
    record_event(part, EventKind.LOCKED, actor=None, comment="vor dem Einschalten")
    lock_digest.configure(True, ["pruefung@example.org"], actor=None)
    assert not lock_digest.unsent(today + 5 * DAY)

    record_event(part, EventKind.UNLOCKED, actor=None, comment="Testgrund")
    record_event(part, EventKind.LOCKED, actor=None, comment="Naht offen")

    # Heute nach dem Lauf gesperrt: Erst der Lauf von morgen muss es melden.
    assert [lock_digest.unsent(today + days * DAY) for days in range(4)] == [
        False, False, True, True,
    ]  # fmt: skip
    lock_digest.run(today + DAY)
    assert not lock_digest.unsent(today + 2 * DAY)
    assert not lock_digest.unsent(today + 9 * DAY)


def test_switched_off_digests_are_fine(booking: Booking, part: Part, today: date) -> None:
    for module in (digest, lock_digest):
        module.configure(True, ["material@example.org"], actor=None)
        module.configure(False, ["material@example.org"], actor=None)
    record_event(part, EventKind.LOCKED, actor=None, comment="Naht offen")

    assert not digest.unsent(today + 9 * DAY) and not lock_digest.unsent(today + 9 * DAY)


# --- Startseite ---


@pytest.mark.parametrize(("role", "shown"), [(Role.PPE_EXPERT, False), (Role.ADMIN, True)])
def test_start_page_tells_only_the_admin(
    role: Role,
    shown: bool,
    client: Client,
    booking: Booking,
    part: Part,
    today: date,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    digest.configure(True, ["material@example.org"], actor=None)
    lock_digest.configure(True, ["pruefung@example.org"], actor=None)
    record_event(part, EventKind.LOCKED, actor=None, comment="Naht offen")
    monkeypatch.setattr("lending.services.today", lambda: today + 3 * DAY)
    client.force_login(make_inspector(role=role))

    page = client.get(reverse("home")).content.decode()

    text = (
        "1 Erinnerung an Entleiher, Sammelmail zu überfälligen Ausleihen, "
        "Sammelmail zu neuen Sperren: fällig seit gestern oder länger"
    )
    assert (text in page) is shown
    assert ("Fällige E-Mails sind nicht rausgegangen" in page) is shown
