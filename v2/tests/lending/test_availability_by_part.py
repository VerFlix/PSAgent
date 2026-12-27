"""Verfügbarkeit für viele Teile auf einmal (#228): dieselbe Regel wie für ein Teil (Parität 13)."""

from collections.abc import Callable

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from accounts.models import User
from inspections.models import InspectionResult, Outcome
from inspections.services import (
    adopt_legacy_round,
    close_round,
    correct_result,
    effective_result,
    effective_results,
    next_inspection_due,
    next_inspections_due,
    start_round,
)
from inventory.models import EventKind, Part
from inventory.services import record_event
from lending.models import Borrower
from lending.services import (
    LendingError,
    lend,
    reserve,
    return_loans,
    unavailability_by_part,
    unavailability_reasons,
)
from tests.helpers import adopt_inspection
from tests.lending.conftest import DAY, TODAY, MakePart, checkout_kwargs, return_kwargs

START, END = TODAY + 2 * DAY, TODAY + 6 * DAY
TAKEN = "ist im Zeitraum bereits vergeben"
OVERDUE = "ist noch nicht zurückgegeben (überfällig)"
NEW = "ist neu und noch nicht freigegeben"

Stock = dict[str, tuple[Part, list[str]]]


@pytest.fixture
def stock(
    make_part: MakePart,
    borrower: Borrower,
    lender: User,
    inspector: User,
    monkeypatch: pytest.MonkeyPatch,
) -> Stock:
    """Je Fall ein Teil und die Gründe, die es im Zeitraum START bis END haben muss."""

    def event(part: Part, kind: EventKind) -> Part:
        record_event(part, kind, actor=inspector, comment="Testgrund")
        return part

    def lent(part: Part, days: int) -> Part:
        lend(borrower, [part], TODAY, TODAY + days * DAY, **checkout_kwargs(lender))
        return part

    def reserved(part: Part, first: int, last: int) -> Part:
        reserve(borrower, [part], TODAY + first * DAY, TODAY + last * DAY, actor=lender)
        return part

    returned = make_part()
    booking = lend(borrower, [returned], TODAY, TODAY + 9 * DAY, **checkout_kwargs(lender))
    return_loans(list(booking.loans.all()), **return_kwargs(lender))

    with monkeypatch.context() as earlier:  # vor zehn Tagen ausgeliehen, seit fünf Tagen fällig
        earlier.setattr("lending.services.today", lambda: TODAY - 10 * DAY)
        overdue, overdue_locked = make_part(), make_part()
        for part in (overdue, overdue_locked):
            lend(
                borrower,
                [part],
                TODAY - 10 * DAY,
                TODAY - 5 * DAY,
                **checkout_kwargs(lender),
            )

    unlocked = event(event(make_part(), EventKind.LOCKED), EventKind.UNLOCKED)
    no_ppe_cleared = make_part(released=False)
    event(event(no_ppe_cleared, EventKind.NO_PPE_SET), EventKind.NO_PPE_CLEARED)
    defect = make_part()
    adopt_inspection([defect], outcome=Outcome.DEFECT, next_due=END, comment="Naht offen")
    never_inspected = make_part(released=False)
    record_event(never_inspected, EventKind.RELEASED, actor=None)
    overdue_text = f"ist seit {TODAY - DAY:%d.%m.%Y} zur PSA-Prüfung fällig"
    before_text = f"muss vor der nächsten PSA-Prüfung am {END - DAY:%d.%m.%Y} zurück sein"

    return {
        "frei": (make_part(), []),
        "gesperrt": (event(make_part(), EventKind.LOCKED), ["ist gesperrt"]),
        "wieder entsperrt": (unlocked, []),
        "bei der Prüfung gesperrt": (defect, ["ist gesperrt"]),
        "ausgesondert": (event(make_part(), EventKind.RETIRED), ["ist ausgesondert"]),
        "neu": (make_part(released=False), [NEW]),
        "neu und gesperrt": (
            event(make_part(released=False), EventKind.LOCKED),
            ["ist gesperrt", NEW],
        ),
        "keine PSA": (event(make_part(released=False), EventKind.NO_PPE_SET), []),
        "keine PSA zurückgenommen": (no_ppe_cleared, ["hat keine gültige PSA-Prüfung"]),
        "nie geprüft": (never_inspected, ["hat keine gültige PSA-Prüfung"]),
        "fällig": (make_part(next_due=TODAY - DAY), [overdue_text]),
        "Rückgabe am Prüfungstag": (make_part(next_due=END), []),
        "Rückgabe nach der Prüfung": (make_part(next_due=END - DAY), [before_text]),
        "überschneidend verliehen": (lent(make_part(), 2), [TAKEN]),
        "überschneidend reserviert": (reserved(make_part(), 6, 8), [TAKEN]),
        "davor und danach vergeben": (reserved(lent(make_part(), 1), 7, 9), []),
        "zurückgegeben": (returned, []),
        "überfällig": (overdue, [OVERDUE]),
        "überfällig und gesperrt": (
            event(overdue_locked, EventKind.LOCKED),
            ["ist gesperrt", OVERDUE],
        ),
    }


def test_both_versions_give_the_same_reasons(stock: Stock) -> None:
    parts = [part for part, _ in stock.values()]

    together = unavailability_by_part(parts, START, END)

    expected = {case: reasons for case, (_, reasons) in stock.items()}
    assert {case: together[part.pk] for case, (part, _) in stock.items()} == expected
    single = {case: unavailability_reasons(part, START, END) for case, (part, _) in stock.items()}
    assert single == expected


def test_same_number_of_queries_for_one_and_for_many(stock: Stock) -> None:
    def queries(parts: list[Part]) -> int:
        with CaptureQueriesContext(connection) as captured:
            unavailability_by_part(parts, START, END)
        return len(captured)

    parts = [part for part, _ in stock.values()]
    assert queries(parts[:1]) == queries(parts)


@pytest.mark.parametrize("check", ["eins", "viele"])
def test_stale_events_of_the_given_part_do_not_count(
    check: str, make_part: MakePart, inspector: User
) -> None:
    """Beim Buchen zählt der Stand unter der Sperre, nicht was vorher geladen wurde."""
    pk = make_part().pk
    loaded = Part.objects.prefetch_related("events").get(pk=pk)
    assert not loaded.is_locked()
    record_event(Part.objects.get(pk=pk), EventKind.LOCKED, actor=inspector, comment="Riss")

    versions: dict[str, Callable[[], list[str]]] = {
        "eins": lambda: unavailability_reasons(loaded, START, END),
        "viele": lambda: unavailability_by_part([loaded], START, END)[pk],
    }
    assert versions[check]() == ["ist gesperrt"]


def test_given_parts_keep_reading_their_own_state(make_part: MakePart, inspector: User) -> None:
    """Die Prüfung lädt nichts in die übergebenen Teile vor; sie sehen spätere Vorgänge."""
    part = make_part()
    assert unavailability_by_part([part], START, END) == {part.pk: []}

    record_event(part, EventKind.LOCKED, actor=inspector, comment="Riss")

    assert part.is_locked()


def test_ignored_loan_belongs_to_one_part(
    make_part: MakePart, borrower: Borrower, lender: User
) -> None:
    """Beim Verlängern zählt die eigene Ausleihe nicht, die eines anderen Teils schon."""
    first, second = make_part(), make_part()
    booking = lend(borrower, [first, second], TODAY, END, **checkout_kwargs(lender))
    own = booking.loans.get(part=first)

    found = unavailability_by_part([first, second], START, END, ignore=own)

    assert found == {first.pk: [], second.pk: [TAKEN]}
    assert unavailability_reasons(first, START, END, ignore=own) == []


def test_no_parts_and_wrong_period(make_part: MakePart) -> None:
    assert unavailability_by_part([], END, START) == {}
    with pytest.raises(LendingError, match="endet vor seinem Beginn"):
        unavailability_by_part([make_part()], END, START)


# --- Letzte wirksame Prüfung ---


def test_effective_results_of_many_parts(make_part: MakePart) -> None:
    """Je Teil die letzte wirksame Prüfung; Korrekturen und offene Runden wie bei einem Teil."""
    once, twice, corrected, only_recorded = (make_part(next_due=END) for _ in range(4))
    new = make_part(released=False)
    adopt_inspection([twice], next_due=END + 5 * DAY)
    correction = start_round(actor=None, inspector_name="Testperson Altprüfer")
    correct_result(
        InspectionResult.objects.get(part=corrected),
        Outcome.PASSED,
        actor=None,
        next_due=END + 9 * DAY,
        round_=correction,
    )
    close_round(correction, actor=None)
    adopt_legacy_round(correction)
    pending = start_round(actor=None, inspector_name="Testperson Altprüfer")
    correct_result(
        InspectionResult.objects.get(part=only_recorded),
        Outcome.PASSED,
        actor=None,
        next_due=END + 30 * DAY,
        round_=pending,
    )
    parts = [once, twice, corrected, only_recorded, new]

    with CaptureQueriesContext(connection) as captured:
        results = effective_results(parts)
    due = next_inspections_due(parts)

    assert len(captured) == 1
    assert new.pk not in results
    assert due == {
        once.pk: END,
        twice.pk: END + 5 * DAY,
        corrected.pk: END + 9 * DAY,
        only_recorded.pk: END,
        new.pk: None,
    }
    for part in parts:
        assert effective_result(part) == results.get(part.pk)
        assert next_inspection_due(part) == due[part.pk]
