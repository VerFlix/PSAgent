"""Geführte Kurzkontrolle bei der Rückgabe (#230): Theke, PC und Dienst. Nur künstliche Punkte."""

import json
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import User
from inventory.models import EventKind, Part, PartEvent
from inventory.services import record_event
from lending.models import (
    Booking,
    Borrower,
    Loan,
    LoanEvent,
    LoanEventKind,
    LoanQuickCheck,
    LoanStatus,
    QuickCheckAnswer,
)
from lending.services import LendingError, lend, return_loans
from tests.counter.conftest import DAY, STROKES, TODAY, MakePart
from tests.helpers import check_answers, release_check

pytestmark = pytest.mark.django_db

SIGNED: dict[str, Any] = {"signer_name": "Kim Beispiel", "signature": json.dumps(STROKES)}


def lent(actor: User, borrower: Borrower, *parts: Part) -> Booking:
    """Ausgegeben, bevor es Punkte gab: Die Rückgabe gilt nach dem Stand von heute."""
    return lend(
        borrower,
        parts,
        TODAY,
        TODAY + DAY,
        actor=actor,
        quick_check=True,
        gal_provided=True,
        signature=STROKES,
        signer_name="Kim Beispiel",
    )


def give_back(actor: User, loans: list[Loan], **extra: Any) -> None:
    values: dict[str, Any] = {
        "actor": actor,
        "quick_check": False,
        "signature": STROKES,
        "signer_name": "Kim Beispiel",
        **extra,
    }
    return_loans(loans, **values)


def counter_url(booking: Booking) -> str:
    return reverse("counter:return_booking", args=[booking.pk])


def pc_url(booking: Booking) -> str:
    return reverse("lending:booking_return", args=[booking.pk])


def returned() -> LoanEvent:
    return LoanEvent.objects.get(kind=LoanEventKind.RETURNED)


# --- Regel im Dienst ---


def test_service_refuses_a_return_without_answers(
    lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    loans = list(lent(lender, borrower, make_part("DAV-HL-G-1")).loans.all())
    version = release_check("G", "Testpunkt eins", "Testpunkt zwei")

    with pytest.raises(LendingError, match="offen: Testpunkt eins; Testpunkt zwei"):
        give_back(lender, loans, quick_check=True)
    with pytest.raises(LendingError, match=r"offen: Testpunkt zwei\)"):
        give_back(lender, loans, answers={version.pk: {0: "ok"}})
    assert Loan.objects.get().status == LoanStatus.LENT
    give_back(lender, loans, answers={version.pk: {0: "ok", 1: "ok"}})

    check = LoanQuickCheck.objects.get()
    assert check.event == returned() and check.version == version
    assert check.answer == QuickCheckAnswer.OK


def test_service_needs_the_tick_for_parts_without_points(
    lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    loans = list(lent(lender, borrower, make_part("DAV-HL-G-1")).loans.all())

    with pytest.raises(LendingError, match="Bitte die Kurzprüfung bestätigen"):
        give_back(lender, loans)


def test_damaged_needs_a_locked_part_of_that_kind(
    lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    good, bad = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    set_ = make_part("DAV-HL-KS-1", designation="Klettersteigset")
    booking = lent(lender, borrower, good, bad, set_)
    loans = {loan.part_id: loan for loan in booking.loans.all()}
    belts, sets = release_check("G", "Testpunkt Gurt"), release_check("KS", "Testpunkt Set")
    values: dict[str, Any] = {"answers": {belts.pk: {0: "damaged"}, sets.pk: {0: "ok"}}}

    with pytest.raises(LendingError, match="Klettergurt: als beschädigt beantwortet, aber kein"):
        give_back(lender, list(loans.values()), **values)
    with pytest.raises(LendingError, match="Klettergurt: als beschädigt beantwortet, aber kein"):
        locks = {loans[set_.pk].pk: "Test"}
        give_back(lender, list(loans.values()), locks=locks, **values)
    assert not PartEvent.objects.filter(kind=EventKind.LOCKED).exists()
    locks = {loans[bad.pk].pk: "Test"}
    give_back(lender, list(loans.values()), locks=locks, **values)

    assert [part.is_locked() for part in (good, bad, set_)] == [False, True, False]
    answers = dict(LoanQuickCheck.objects.values_list("event__loan__part", "answer"))
    assert answers == {good.pk: "ok", bad.pk: "damaged", set_.pk: "ok"}


# --- Theke ---


def test_counter_return_shows_points_and_refuses_open_ones(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    booking = lent(lender, borrower, make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2"))
    version = release_check("G", "Testpunkt")
    url = counter_url(booking)
    data = {**SIGNED, "zurueck": [loan.pk for loan in booking.loans.all()], "zuruecknehmen": "1"}

    page = client_lender.get(url).content.decode()
    assert page.count("<strong>Testpunkt</strong>") == 1 and 'name="quick_check"' not in page
    response = client_lender.post(url, {**data, "quick_check": "on"})
    assert response.status_code == 400 and "offen: Testpunkt" in response.content.decode()
    client_lender.post(url, {**data, **check_answers(version)})

    assert set(booking.loans.values_list("status", flat=True)) == {LoanStatus.RETURNED}


def test_answers_stay_while_marking_parts(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    booking = lent(lender, borrower, make_part("DAV-HL-G-1"))
    version = release_check("G", "Testpunkt")

    page = client_lender.post(counter_url(booking), {"alle": "1", **check_answers(version)})

    assert f'name="kontrolle-{version.pk}-0" value="ok" checked' in page.content.decode()


def test_partial_return_needs_only_the_kinds_coming_back(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    """Der Gurt bleibt draußen: weder seine Punkte noch das Häkchen für den Karabiner sind nötig."""
    belt, set_ = make_part("DAV-HL-G-1"), make_part("DAV-HL-KS-1", designation="Klettersteigset")
    booking = lent(lender, borrower, belt, set_, make_part("ALT-17", designation="Karabiner"))
    release_check("G", "Testpunkt Gurt")
    sets = release_check("KS", "Testpunkt Set")
    loan = booking.loans.get(part=set_)

    client_lender.post(
        counter_url(booking),
        {**SIGNED, "zurueck": [loan.pk], "zuruecknehmen": "1", **check_answers(sets)},
    )

    assert returned().loan == loan
    assert LoanQuickCheck.objects.get().version == sets


def test_damage_at_the_counter_return(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    good, bad = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    booking = lent(lender, borrower, good, bad)
    version = release_check("G", "Testpunkt")
    data = {
        **SIGNED,
        **check_answers(version, answer="damaged"),
        "zurueck": [loan.pk for loan in booking.loans.all()],
        "zuruecknehmen": "1",
    }

    response = client_lender.post(counter_url(booking), data)
    assert response.status_code == 400
    assert "als beschädigt beantwortet" in response.content.decode()
    data |= {"schaden": [booking.loans.get(part=bad).pk], "schaden-reason": "Sichtbarer Schaden"}
    client_lender.post(counter_url(booking), data)

    assert bad.is_locked() and not good.is_locked()
    page = client_lender.get(reverse("lending:booking_detail", args=[booking.pk]))
    assert page.content.decode().count("Klettergurt, Fassung 1") == 2


# --- PC ---


def test_pc_return_follows_the_same_rule(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    belt, other = make_part("DAV-HL-G-1"), make_part("ALT-17", designation="Karabiner")
    booking = lent(lender, borrower, belt, other)
    version = release_check("G", "Testpunkt")
    url = pc_url(booking)
    loan = booking.loans.get(part=belt)
    data = {**SIGNED, "ausleihe": [loan.pk]}

    assert "<strong>Testpunkt</strong>" in client_lender.get(url).content.decode()
    response = client_lender.post(url, {**data, "quick_check": "on"})
    assert response.status_code == 400 and "offen: Testpunkt" in response.content.decode()
    damaged = check_answers(version, answer="damaged")
    response = client_lender.post(url, {**data, **damaged})
    assert response.status_code == 400 and not belt.is_locked()
    client_lender.post(url, {**data, **damaged, "sperren": [loan.pk], "lock_reason": "Riss"})

    assert belt.is_locked() and returned().loan == loan
    assert LoanQuickCheck.objects.get().answer == QuickCheckAnswer.DAMAGED


def test_pc_return_without_points_needs_the_tick(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    booking = lent(lender, borrower, make_part("DAV-HL-G-1"))
    data = {**SIGNED, "ausleihe": [loan.pk for loan in booking.loans.all()]}

    response = client_lender.post(pc_url(booking), data)
    assert "Bitte die Kurzprüfung bestätigen." in response.content.decode()
    client_lender.post(pc_url(booking), {**data, "quick_check": "on"})

    assert returned().quick_check and not LoanQuickCheck.objects.exists()


# --- Unsicher (#234) ---


def test_unsure_at_the_counter_return(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    good, doubtful = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    booking = lent(lender, borrower, good, doubtful)
    version = release_check("G", "Testpunkt")
    data = {
        **SIGNED,
        **check_answers(version, answer="unsure"),
        "zurueck": [loan.pk for loan in booking.loans.all()],
        "zuruecknehmen": "1",
    }

    response = client_lender.post(counter_url(booking), data)
    assert response.status_code == 400
    assert "als unsicher beantwortet, aber kein" in response.content.decode()
    pk = booking.loans.get(part=doubtful).pk
    data |= {"unsicher": [pk], f"unsicher-{pk}-comment": "Naht anders"}
    client_lender.post(counter_url(booking), data)

    assert PartEvent.objects.get(kind=EventKind.LOCKED).part == doubtful
    answers = dict(LoanQuickCheck.objects.values_list("event__loan__part", "answer"))
    assert answers == {good.pk: QuickCheckAnswer.OK, doubtful.pk: QuickCheckAnswer.UNSURE}


def test_both_findings_are_kept_apart(
    client_lender: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    bad, doubtful = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    booking = lent(lender, borrower, bad, doubtful)
    version = release_check("G", "Testpunkt eins", "Testpunkt zwei")
    loans = {loan.part_id: loan.pk for loan in booking.loans.all()}

    client_lender.post(
        counter_url(booking),
        {
            **SIGNED,
            f"kontrolle-{version.pk}-0": "damaged",
            f"kontrolle-{version.pk}-1": "unsure",
            "schaden": [loans[bad.pk]],
            "schaden-reason": "Sturz belastet",
            "unsicher": [loans[doubtful.pk]],
            f"unsicher-{loans[doubtful.pk]}-comment": "Naht anders",
            "zuruecknehmen": "1",
        },
    )

    answers = dict(LoanQuickCheck.objects.values_list("event__loan__part", "answer"))
    assert answers == {bad.pk: QuickCheckAnswer.DAMAGED, doubtful.pk: QuickCheckAnswer.UNSURE}


def test_part_locked_before_the_return_needs_no_second_lock(
    lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    belt = make_part("DAV-HL-G-1")
    loans = list(lent(lender, borrower, belt).loans.all())
    record_event(belt, EventKind.LOCKED, actor=lender, comment="Rückruf (Test)")
    version = release_check("G", "Testpunkt")

    give_back(lender, loans, answers={version.pk: {0: "unsure"}})

    assert PartEvent.objects.filter(kind=EventKind.LOCKED).count() == 1
    assert LoanQuickCheck.objects.get().answer == QuickCheckAnswer.UNSURE


def test_pc_return_uses_the_fixed_reason_for_unsure(
    client_lender: Client,
    lender: User,
    borrower: Borrower,
    make_part: MakePart,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told: list[PartEvent] = []
    monkeypatch.setattr("inventory.unsure_mail._send", told.extend)
    monkeypatch.setattr("inventory.unsure_mail.enabled", lambda: True)
    belt, other = make_part("DAV-HL-G-1"), make_part("ALT-17", designation="Karabiner")
    booking = lent(lender, borrower, belt, other)
    version = release_check("G", "Testpunkt")
    loans = [loan.pk for loan in booking.loans.all()]

    client_lender.post(
        pc_url(booking),
        {
            **SIGNED,
            **check_answers(version, answer="unsure"),
            "ausleihe": loans,
            "sperren": loans,
            "lock_reason": "Naht anders",
            "quick_check": "on",
        },
    )

    comments = dict(PartEvent.objects.filter(kind=EventKind.LOCKED).values_list("part", "comment"))
    assert comments == {
        belt.pk: "unsicher, bitte ansehen: Naht anders",
        other.pk: "Naht anders",
    }
    assert [event.part for event in told] == [belt]
