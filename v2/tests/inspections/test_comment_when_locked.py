"""Kommentar beim Entsperren durch eine Prüfung (#165, Fachregel 2).

Festlegung Felix, 20.12.2026: Ist das Teil beim Erfassen oder Korrigieren gesperrt, braucht
auch „in Ordnung“ einen Kommentar, z. B. was repariert wurde. Geprüft wird im Dienst
(`_validate()`), nicht nur im Formular. Nicht gesperrt bleibt der Kommentar freiwillig. Die
Regel gilt nicht für Übernahmen aus dem Altsystem und nicht für nacherfasste Papierprotokolle.
Runden, deren Ergebnisse vor dem Update ohne Kommentar erfasst wurden, lassen sich weiter
signieren.
"""

from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from accounts.models import User
from inspections.models import InspectionResult, Outcome, RoundPart
from inspections.services import (
    InspectionError,
    adopt_legacy_round,
    close_round,
    correct_result,
    next_inspection_due,
    record_result,
    set_result,
    start_backfill_round,
    start_round,
)
from inventory.models import EventKind, Part, PartStatus
from inventory.services import record_event
from tests.helpers import signed_inspection
from tests.inspections.conftest import MakePart, in_days
from tests.signing import sign

MESSAGE = "ist gesperrt. Bitte im Kommentar angeben, warum das Teil wieder benutzt werden darf."
LOCK_REASON = "Sturz belastet: Seil hing über Kante"


def locked(make_part: MakePart, inspector: User) -> Part:
    part = make_part()
    signed_inspection(inspector, [part], next_due=in_days(100))
    record_event(part, EventKind.LOCKED, actor=inspector, comment=LOCK_REASON)
    return part


@pytest.mark.parametrize("comment", ["", "   "])
def test_passed_on_locked_part_needs_a_comment(
    comment: str, make_part: MakePart, inspector: User
) -> None:
    part = locked(make_part, inspector)
    round_ = start_round(actor=inspector)

    with pytest.raises(InspectionError, match=MESSAGE):
        record_result(
            round_, part, Outcome.PASSED, actor=inspector, comment=comment, next_due=in_days(365)
        )

    assert not round_.results.exists()


def test_passed_on_locked_part_with_comment_is_accepted(
    make_part: MakePart, inspector: User
) -> None:
    part = locked(make_part, inspector)
    round_ = start_round(actor=inspector)

    result = record_result(
        round_,
        part,
        Outcome.PASSED,
        actor=inspector,
        comment="Seil gekürzt, Rest ohne Befund",
        next_due=in_days(365),
    )

    assert result.comment == "Seil gekürzt, Rest ohne Befund"


def test_passed_on_unlocked_part_needs_no_comment(make_part: MakePart, inspector: User) -> None:
    part = make_part()
    round_ = start_round(actor=inspector)

    result = record_result(round_, part, Outcome.PASSED, actor=inspector, next_due=in_days(365))

    assert result.comment == ""


def test_correction_after_lock_needs_a_comment(make_part: MakePart, inspector: User) -> None:
    part = make_part()
    round_ = start_round(actor=inspector)
    first = record_result(round_, part, Outcome.PASSED, actor=inspector, next_due=in_days(365))
    record_event(part, EventKind.LOCKED, actor=inspector, comment=LOCK_REASON)

    with pytest.raises(InspectionError, match=MESSAGE):
        correct_result(first, Outcome.PASSED, actor=inspector, next_due=in_days(365))
    with pytest.raises(InspectionError, match=MESSAGE):
        set_result(round_, part, Outcome.PASSED, actor=inspector, next_due=in_days(365))

    correct_result(
        first,
        Outcome.PASSED,
        actor=inspector,
        comment="Nach dem Sturz erneut geprüft",
        next_due=in_days(365),
    )
    assert round_.current_results().get().comment == "Nach dem Sturz erneut geprüft"


def test_correction_of_signed_result_in_new_round_needs_a_comment(
    make_part: MakePart, inspector: User
) -> None:
    part = make_part()
    signed = signed_inspection(inspector, [part], next_due=in_days(100))
    record_event(part, EventKind.LOCKED, actor=inspector, comment=LOCK_REASON)
    previous = signed.results.get()
    round_ = start_round(actor=inspector)

    with pytest.raises(InspectionError, match=MESSAGE):
        correct_result(
            previous, Outcome.PASSED, actor=inspector, next_due=in_days(365), round_=round_
        )


@pytest.mark.parametrize(("outcome", "due"), [(Outcome.DEFECT, 30), (Outcome.RETIRE, None)])
def test_defect_and_retire_need_a_comment_as_before(
    outcome: Outcome, due: int | None, make_part: MakePart, inspector: User
) -> None:
    part = locked(make_part, inspector)
    round_ = start_round(actor=inspector)
    next_due = in_days(due) if due is not None else None

    with pytest.raises(InspectionError, match="braucht einen Kommentar"):
        record_result(round_, part, outcome, actor=inspector, next_due=next_due)


def test_legacy_import_needs_no_comment(make_part: MakePart) -> None:
    part = make_part()
    record_event(part, EventKind.LOCKED, actor=None, comment="Sperre aus dem Altsystem")
    round_ = start_round(actor=None, inspector_name="Testperson Altprüfer", legacy_report_id=11)

    record_result(round_, part, Outcome.PASSED, actor=None, next_due=in_days(-5))
    close_round(round_, actor=None)
    adopt_legacy_round(round_, comment="Import aus dem Altsystem")

    assert part.status() == PartStatus.RELEASED


def test_paper_protocol_needs_no_comment(make_part: MakePart, inspector: User) -> None:
    part = locked(make_part, inspector)
    round_ = start_backfill_round(actor=inspector, performed_at=timezone.now() - timedelta(days=5))

    result = record_result(round_, part, Outcome.PASSED, actor=inspector, next_due=in_days(300))

    assert result.comment == ""


def test_round_recorded_before_the_update_can_still_be_signed(
    make_part: MakePart, inspector: User
) -> None:
    """Vor dem Update ohne Kommentar erfasst: Die Regel greift erst beim Erfassen."""
    part = locked(make_part, inspector)
    round_ = start_round(actor=inspector)
    RoundPart.objects.create(round=round_, part=part)
    InspectionResult.objects.create(
        round=round_,
        part=part,
        outcome=Outcome.PASSED,
        next_due=in_days(365),
        recorded_by=inspector,
    )
    close_round(round_, actor=inspector)

    sign(round_, actor=inspector)

    assert part.status() == PartStatus.RELEASED
    assert part.events.get(kind=EventKind.UNLOCKED).comment.startswith("PSA-Prüfung in Ordnung")
    assert next_inspection_due(part) == in_days(365)


# --- Prüfmodus im Browser ---


def test_result_form_shows_lock_and_refuses_passed_without_comment(
    client: Client, make_part: MakePart, inspector: User
) -> None:
    part = locked(make_part, inspector)
    round_ = start_round(actor=inspector)
    RoundPart.objects.create(round=round_, part=part)
    client.force_login(inspector)

    page = client.get(reverse("inspections:round_mode")).content.decode()

    assert "Pflicht bei Mangel und Aussondern" in page
    assert "gesperrt" in page and escape(LOCK_REASON) in page

    response = client.post(
        reverse("inspections:round_result", args=[round_.pk, part.pk]),
        {"outcome": Outcome.PASSED, "next_due": in_days(365).isoformat(), "comment": ""},
        follow=True,
    )

    assert escape(MESSAGE) in response.content.decode()
    assert not round_.results.exists()
