"""Ältere Formate der Prüfsumme bleiben gültig (#235, Tests vor dem neuen Format).

`frozen_content` ist eine Abschrift von `services.round_content` vom 01.01.2027 (Formate 2 und 3).
Sie steht für Runden, die vor dem Update abgeschlossen wurden, und wird nie an den neuen Code
angepasst: Weicht der ab, ließen sich alte Berichte nicht mehr nachrechnen.

Format 1 (vor #166) rechnet PSAgent schon seit #166 nicht mehr nach; das prüft
`test_content_format.py`.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from accounts.models import User
from inspections import protocol, reports, services
from inspections.models import (
    InspectionRound,
    Outcome,
    RoundEventKind,
    RoundProtocol,
    RoundState,
    SignedProtocol,
)
from tests.helpers import make_photo
from tests.inspections.conftest import MakePart, in_days
from tests.signing import sign, signing_environment

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def frozen_content(round_: InspectionRound, content_format: int) -> bytes:
    results = []
    for result in round_.current_results():
        entry: dict[str, Any] = {
            "id": result.pk,
            "part": result.part_id,
            "outcome": result.outcome,
            "comment": result.comment,
            "next_due": result.next_due.isoformat() if result.next_due else None,
            "corrects": result.corrects_id,
            "recorded_at": _utc(result.recorded_at),
            "recorded_by": result.recorded_by_id,
        }
        if content_format == 3:
            entry["photos"] = [
                {
                    "id": photo.pk,
                    "sha256": photo.sha256,
                    "thumbnail_sha256": photo.thumbnail_sha256,
                    "uploaded_at": _utc(photo.uploaded_at),
                }
                for photo in result.photos.all()
            ]
        results.append(entry)
    content = {
        "format": content_format,
        "round": round_.pk,
        "inspector": round_.inspector_id,
        "inspector_name": round_.inspector_name,
        "started_at": _utc(round_.started_at),
        "performed_at": _utc(round_.performed_at) if round_.performed_at else None,
        "legacy_report_id": round_.legacy_report_id,
        "results": results,
    }
    return json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def closed_before_update(
    content_format: int, inspector: User, make_part: MakePart, monkeypatch: pytest.MonkeyPatch
) -> InspectionRound:
    """Abgeschlossen mit dem Code von damals: ein Teil in Ordnung, eins mit Mangel und Korrektur."""
    fine, torn = make_part(), make_part()
    round_ = services.start_round(actor=inspector)
    services.collect(round_, torn, actor=inspector)
    if content_format == 3:
        services.add_photo(round_, torn, make_photo(), "f.jpg", actor=inspector)
    services.set_result(round_, fine, Outcome.PASSED, actor=inspector, next_due=in_days(365))
    services.set_result(round_, torn, Outcome.PASSED, actor=inspector, next_due=in_days(365))
    services.set_result(round_, torn, Outcome.DEFECT, actor=inspector, comment="Prüfnaht „offen“")
    with monkeypatch.context() as patch:
        patch.setattr(services, "round_content", lambda r: frozen_content(r, content_format))
        patch.setattr(protocol, "content_format", lambda r: content_format)
        services.close_round(round_, actor=inspector)
    return round_


@pytest.mark.parametrize("content_format", [2, 3])
def test_content_is_unchanged_byte_for_byte(
    content_format: int,
    inspector: User,
    make_part: MakePart,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    round_ = closed_before_update(content_format, inspector, make_part, monkeypatch)

    assert services.round_content(round_) == frozen_content(round_, content_format)


@pytest.mark.parametrize("content_format", [2, 3])
def test_round_closed_before_the_update_can_be_signed_and_checked(
    content_format: int,
    inspector: User,
    make_part: MakePart,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    round_ = closed_before_update(content_format, inspector, make_part, monkeypatch)
    anchor = protocol.read_anchor(bytes(RoundProtocol.objects.get(round=round_).pdf))

    sign(round_, actor=inspector)

    with signing_environment():
        result = reports.check(SignedProtocol.objects.get(round=round_))
    assert round_.state() == RoundState.SIGNED
    assert anchor is not None and anchor.content_format == content_format
    assert anchor.content_sha256 == round_.events.get(kind=RoundEventKind.CLOSED).content_sha256
    assert (result.verdict, result.findings, result.unchecked) == (
        reports.Verdict.UNCHANGED,
        [],
        [],
    )
    assert "Ergebnisse der Runde wie beim Abschluss" in result.confirmed
