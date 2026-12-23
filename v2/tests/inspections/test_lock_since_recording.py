"""Schadenssperre beim Signieren (#165): Die Unterschrift stellt ein Teil nie lockerer.

Fachregel (Felix, 20.12.2026): Eine Unterschrift darf ein Teil nie lockerer stellen als das, was
seit der Erfassung geschehen ist; strenger stellen darf sie es. Maßgeblich ist `recorded_at` des
Ergebnisses, bei einer Korrektur der Zeitpunkt der Korrektur. Ohne Wirkung heißt: kein
„entsperrt“, kein „freigegeben“, kein neues `next_inspection_due()`; das Ergebnis bekommt einen
`SkippedEffect` und steht auf der Klärungsliste. Die übrigen Teile der Runde wirken normal.

Nachgestellt wie im Issue: Das Teil war freigegeben, nächste Prüfung in 100 Tagen; die neue Runde
nennt 365 Tage.
"""

import re
from collections.abc import Callable, Sequence

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils.html import escape

from accounts.models import User
from emergency import backfill
from inspections.models import InspectionRound, Outcome, RoundState, SkippedEffect
from inspections.services import (
    adopt_legacy_round,
    close_round,
    correct_result,
    next_inspection_due,
    record_result,
    start_round,
)
from inventory.models import EventKind, Part, PartStatus
from inventory.services import InventoryError, record_event
from inventory.timeline import timeline
from tests.helpers import signed_inspection
from tests.inspections.conftest import MakePart, in_days
from tests.signing import sign, signed_protocol, signing_environment

OLD_DUE, NEW_DUE = 100, 365
BEFORE_CLOSE, AFTER_CLOSE = "vor dem Abschluss", "nach dem Abschluss"
WHEN = pytest.mark.parametrize("when", [BEFORE_CLOSE, AFTER_CLOSE])

Happening = Callable[[Part, User], object]


def released(make_part: MakePart, inspector: User) -> Part:
    """Freigegebenes Teil, nächste Prüfung in 100 Tagen."""
    part = make_part()
    signed_inspection(inspector, [part], next_due=in_days(OLD_DUE))
    return part


def lock(part: Part, actor: User, comment: str = "Sturz belastet: Seil hing über Kante") -> None:
    record_event(part, EventKind.LOCKED, actor=actor, comment=comment)


def unlock(part: Part, actor: User) -> None:
    record_event(part, EventKind.UNLOCKED, actor=actor, comment="Rückfrage: doch kein Sturz")


def retire(part: Part, actor: User) -> None:
    record_event(part, EventKind.RETIRED, actor=actor, comment="Ablegereife festgestellt")


def closed_with(
    inspector: User,
    part: Part,
    outcome: Outcome,
    *,
    then: Sequence[Happening],
    when: str,
    comment: str = "",
) -> InspectionRound:
    """Ergebnis erfassen; `then` geschieht vor oder nach dem Abschluss. Noch nicht signiert."""
    due = None if outcome == Outcome.RETIRE else in_days(NEW_DUE)
    if not comment and outcome != Outcome.PASSED:
        comment = "Befund laut Prüfung"
    round_ = start_round(actor=inspector)
    record_result(round_, part, outcome, actor=inspector, comment=comment, next_due=due)
    if when == BEFORE_CLOSE:
        for happening in then:
            happening(part, inspector)
    close_round(round_, actor=inspector)
    if when == AFTER_CLOSE:
        for happening in then:
            happening(part, inspector)
    return round_


def effects_of(round_: InspectionRound, part: Part) -> list[EventKind]:
    """Vorgänge am Teil, die aus Ergebnissen dieser Runde entstanden sind."""
    events = part.events.filter(inspection_result__round=round_).order_by("at", "id")
    return [EventKind(event.kind) for event in events]


# --- Fachregel 1, Zeile für Zeile ---


@WHEN
@pytest.mark.parametrize(
    "then", [[lock], [lock, unlock]], ids=["gesperrt", "gesperrt und wieder entsperrt"]
)
def test_passed_has_no_effect_after_lock_since_recording(
    then: list[Happening], when: str, make_part: MakePart, inspector: User
) -> None:
    part = released(make_part, inspector)
    round_ = closed_with(inspector, part, Outcome.PASSED, then=then, when=when)
    status = part.status()

    sign(round_, actor=inspector)

    assert round_.state() == RoundState.SIGNED
    assert part.status() == status
    assert effects_of(round_, part) == []
    assert next_inspection_due(part) == in_days(OLD_DUE)
    skipped = SkippedEffect.objects.get()
    assert skipped.result.round == round_
    assert "gesperrt" in skipped.reason and "Sturz belastet" in skipped.reason


@WHEN
def test_passed_does_not_release_new_part_locked_since_recording(
    when: str, make_part: MakePart, inspector: User
) -> None:
    part = make_part()
    round_ = closed_with(inspector, part, Outcome.PASSED, then=[lock], when=when)

    sign(round_, actor=inspector)

    assert part.status() == PartStatus.LOCKED
    assert not part.events.filter(kind=EventKind.RELEASED).exists()
    assert next_inspection_due(part) is None
    assert SkippedEffect.objects.get().result.part == part


@WHEN
def test_defect_keeps_the_single_lock_since_recording(
    when: str, make_part: MakePart, inspector: User
) -> None:
    part = released(make_part, inspector)
    round_ = closed_with(inspector, part, Outcome.DEFECT, then=[lock], when=when)

    sign(round_, actor=inspector)

    assert part.status() == PartStatus.LOCKED
    assert part.events.filter(kind=EventKind.LOCKED).count() == 1
    assert next_inspection_due(part) == in_days(NEW_DUE)
    assert not SkippedEffect.objects.exists()


@WHEN
def test_defect_locks_again_after_lock_and_unlock_since_recording(
    when: str, make_part: MakePart, inspector: User
) -> None:
    part = released(make_part, inspector)
    round_ = closed_with(inspector, part, Outcome.DEFECT, then=[lock, unlock], when=when)

    sign(round_, actor=inspector)

    assert part.status() == PartStatus.LOCKED
    assert effects_of(round_, part) == [EventKind.LOCKED]
    assert next_inspection_due(part) == in_days(NEW_DUE)
    assert not SkippedEffect.objects.exists()


@WHEN
def test_retire_retires_part_locked_since_recording(
    when: str, make_part: MakePart, inspector: User
) -> None:
    part = released(make_part, inspector)
    round_ = closed_with(inspector, part, Outcome.RETIRE, then=[lock], when=when)

    sign(round_, actor=inspector)

    assert part.status() == PartStatus.RETIRED
    assert effects_of(round_, part) == [EventKind.RETIRED]
    assert not SkippedEffect.objects.exists()


@WHEN
@pytest.mark.parametrize("outcome", list(Outcome))
def test_part_retired_since_recording_is_skipped_without_aborting(
    outcome: Outcome, when: str, make_part: MakePart, inspector: User
) -> None:
    part = released(make_part, inspector)
    round_ = closed_with(inspector, part, outcome, then=[retire], when=when)

    sign(round_, actor=inspector)

    assert round_.state() == RoundState.SIGNED
    assert part.status() == PartStatus.RETIRED
    assert effects_of(round_, part) == []
    assert part.events.filter(kind=EventKind.RETIRED).count() == 1
    assert next_inspection_due(part) == in_days(OLD_DUE)
    assert "ausgesondert" in SkippedEffect.objects.get().reason


def test_only_the_affected_part_is_skipped(make_part: MakePart, inspector: User) -> None:
    calm, hit = make_part(), released(make_part, inspector)
    round_ = start_round(actor=inspector)
    for part in (calm, hit):
        record_result(round_, part, Outcome.PASSED, actor=inspector, next_due=in_days(NEW_DUE))
    close_round(round_, actor=inspector)
    lock(hit, inspector)

    sign(round_, actor=inspector)

    assert (calm.status(), next_inspection_due(calm)) == (PartStatus.RELEASED, in_days(NEW_DUE))
    assert (hit.status(), next_inspection_due(hit)) == (PartStatus.LOCKED, in_days(OLD_DUE))
    assert [skip.result.part for skip in SkippedEffect.objects.all()] == [hit]


def test_legacy_round_unlocks_as_before(make_part: MakePart) -> None:
    """Übernahmen aus dem Altsystem bleiben, wie sie waren."""
    part = make_part()
    round_ = start_round(actor=None, inspector_name="Testperson Altprüfer", legacy_report_id=9)
    record_result(round_, part, Outcome.PASSED, actor=None, next_due=in_days(NEW_DUE))
    close_round(round_, actor=None)
    record_event(part, EventKind.LOCKED, actor=None, comment="Sperre aus dem Altsystem")

    adopt_legacy_round(round_, comment="Import aus dem Altsystem")

    assert part.status() == PartStatus.RELEASED
    assert next_inspection_due(part) == in_days(NEW_DUE)
    assert not SkippedEffect.objects.exists()


# --- Reparatur und Freigabe gehen weiter ---


def test_repaired_part_is_unlocked_with_the_comment(make_part: MakePart, inspector: User) -> None:
    part = released(make_part, inspector)
    lock(part, inspector)
    round_ = start_round(actor=inspector)
    record_result(
        round_,
        part,
        Outcome.PASSED,
        actor=inspector,
        comment="Karabiner getauscht, Seil ohne Befund",
        next_due=in_days(NEW_DUE),
    )
    close_round(round_, actor=inspector)

    sign(round_, actor=inspector)

    assert part.status() == PartStatus.RELEASED
    unlocked = part.events.get(kind=EventKind.UNLOCKED)
    assert "Karabiner getauscht, Seil ohne Befund" in unlocked.comment
    assert unlocked.inspection_result is not None
    assert unlocked.inspection_result.round == round_
    assert next_inspection_due(part) == in_days(NEW_DUE)


def test_correction_after_lock_in_open_round_unlocks(make_part: MakePart, inspector: User) -> None:
    part = released(make_part, inspector)
    round_ = start_round(actor=inspector)
    first = record_result(round_, part, Outcome.PASSED, actor=inspector, next_due=in_days(NEW_DUE))
    lock(part, inspector)
    correct_result(
        first,
        Outcome.PASSED,
        actor=inspector,
        comment="Nach dem Sturz erneut geprüft, ohne Befund",
        next_due=in_days(NEW_DUE),
    )
    close_round(round_, actor=inspector)

    sign(round_, actor=inspector)

    assert part.status() == PartStatus.RELEASED
    assert effects_of(round_, part) == [EventKind.UNLOCKED]
    assert next_inspection_due(part) == in_days(NEW_DUE)
    assert not SkippedEffect.objects.exists()


def test_new_round_after_skipped_result_unlocks(make_part: MakePart, inspector: User) -> None:
    part = released(make_part, inspector)
    sign(
        closed_with(inspector, part, Outcome.PASSED, then=[lock], when=AFTER_CLOSE),
        actor=inspector,
    )
    assert SkippedEffect.objects.count() == 1

    signed_inspection(
        inspector, [part], comment="Nachprüfung nach Sturz ohne Befund", next_due=in_days(200)
    )

    assert part.status() == PartStatus.RELEASED
    assert next_inspection_due(part) == in_days(200)
    assert SkippedEffect.objects.count() == 1


def test_unlocking_on_the_part_page_is_unchanged(
    client: Client, make_part: MakePart, inspector: User
) -> None:
    part = released(make_part, inspector)
    sign(
        closed_with(inspector, part, Outcome.PASSED, then=[lock], when=AFTER_CLOSE),
        actor=inspector,
    )
    client.force_login(inspector)

    client.post(reverse("inventory:part_unlock", args=[part.pk]), {"comment": "Sichtprüfung ok"})

    assert part.status() == PartStatus.RELEASED
    assert next_inspection_due(part) == in_days(OLD_DUE)


# --- Oberfläche: Warnung, Klärungsliste, Prüfbericht, Zeitleiste ---


def upload(client: Client, round_: InspectionRound) -> tuple[int, str]:
    """Signiertes Protokoll im Browser hochladen; Statuscode und Seite nach der Weiterleitung."""
    pdf = signed_protocol(round_)
    with signing_environment():
        response = client.post(
            reverse("inspections:round_sign", args=[round_.pk]),
            {"signed_pdf": SimpleUploadedFile("signiert.pdf", pdf)},
            follow=True,
        )
    return response.status_code, response.content.decode()


def ei(part: Part) -> str:
    return str(part.components.get().ei)


def messages_of(page: str, tag: str) -> list[str]:
    return re.findall(rf'<li class="message {tag}">(.*?)</li>', page, flags=re.DOTALL)


def test_upload_warns_about_parts_without_effect(
    client: Client, make_part: MakePart, inspector: User
) -> None:
    calm, hit = make_part(), released(make_part, inspector)
    round_ = start_round(actor=inspector)
    for part in (calm, hit):
        record_result(round_, part, Outcome.PASSED, actor=inspector, next_due=in_days(NEW_DUE))
    close_round(round_, actor=inspector)
    lock(hit, inspector, comment="Sturz belastet")
    client.force_login(inspector)

    status, page = upload(client, round_)

    assert status == 200
    assert round_.state() == RoundState.SIGNED
    [success] = messages_of(page, "success")
    assert "Die übrigen Ergebnisse wirken jetzt auf die Teile" in success
    [warning] = messages_of(page, "warning")
    assert escape(str(hit)) in warning and ei(hit) in warning
    assert "gesperrt" in warning and "Sturz belastet" in warning
    assert "Klärungsliste" in warning
    assert ei(calm) not in warning


def test_upload_without_skipped_parts_reports_full_effect(
    client: Client, make_part: MakePart, inspector: User
) -> None:
    part = make_part()
    round_ = closed_with(inspector, part, Outcome.PASSED, then=[], when=AFTER_CLOSE)
    client.force_login(inspector)

    _, page = upload(client, round_)

    assert "Die Ergebnisse wirken jetzt auf die Teile" in "".join(messages_of(page, "success"))
    assert messages_of(page, "warning") == []


def test_retired_part_gives_no_server_error(
    client: Client, make_part: MakePart, inspector: User
) -> None:
    calm, gone = make_part(), make_part()
    round_ = start_round(actor=inspector)
    for part in (calm, gone):
        record_result(round_, part, Outcome.PASSED, actor=inspector, next_due=in_days(NEW_DUE))
    close_round(round_, actor=inspector)
    retire(gone, inspector)
    client.force_login(inspector)

    status, page = upload(client, round_)

    assert status == 200
    assert round_.state() == RoundState.SIGNED
    assert calm.status() == PartStatus.RELEASED
    [warning] = messages_of(page, "warning")
    assert ei(gone) in warning and "ausgesondert" in warning


def test_inventory_error_is_reported_instead_of_server_error(
    client: Client, make_part: MakePart, inspector: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    round_ = closed_with(inspector, make_part(), Outcome.PASSED, then=[], when=AFTER_CLOSE)

    def failing(*args: object, **kwargs: object) -> None:
        raise InventoryError("Teil TST ist ausgesondert (simuliert).")

    monkeypatch.setattr("inspections.services.sign_round", failing)
    client.force_login(inspector)

    status, page = upload(client, round_)

    assert status == 200
    [error] = messages_of(page, "error")
    assert "simuliert" in error


def test_skipped_result_is_on_the_clarification_list(
    client: Client, make_part: MakePart, inspector: User
) -> None:
    part = released(make_part, inspector)
    round_ = closed_with(inspector, part, Outcome.PASSED, then=[lock], when=AFTER_CLOSE)
    sign(round_, actor=inspector)
    skipped = SkippedEffect.objects.get()

    [case] = [case for case in backfill.open_cases() if case.key.startswith("pruefung:")]

    assert case.key == f"pruefung:{skipped.pk}"
    assert str(round_) in case.title and str(part) in case.title and ei(part) in case.title
    assert case.form is None
    assert skipped.reason in case.detail
    assert "neuen Prüfungsrunde" in case.detail
    client.force_login(inspector)
    page = client.get(reverse("emergency:clarifications")).content.decode()
    assert escape(case.title) in page

    backfill.resolve(case.key, note="Teil neu geprüft", actor=inspector)
    assert not [case for case in backfill.open_cases() if case.key.startswith("pruefung:")]


def test_report_and_timeline_mark_result_without_effect(
    client: Client, make_part: MakePart, inspector: User
) -> None:
    part = released(make_part, inspector)
    round_ = closed_with(inspector, part, Outcome.PASSED, then=[lock], when=AFTER_CLOSE)
    sign(round_, actor=inspector)
    reason = SkippedEffect.objects.get().reason
    client.force_login(inspector)

    page = client.get(reverse("inspections:report_detail", args=[round_.pk])).content.decode()

    assert "nicht übernommen" in page and escape(reason) in page
    inspections = [entry for entry in timeline(part, with_names=True) if entry.kind == "pruefung"]
    assert [("nicht übernommen" in entry.title) for entry in inspections] == [True, False]
    assert reason in inspections[0].detail
