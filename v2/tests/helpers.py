"""Hilfen, die mehrere Testbereiche brauchen. Nur künstliche Testdaten."""

import itertools
from collections.abc import Sequence
from datetime import date, timedelta
from io import BytesIO
from typing import Any

from django.db import connection
from django.utils import timezone
from PIL import Image

from accounts.models import Qualification, Role, User
from inspections.models import InspectionRound, Outcome
from inspections.services import (
    adopt_legacy_round,
    close_round,
    record_result,
    start_round,
)
from inventory.models import Part
from lending import quick_checks
from lending.models import ImageOrigin, QuickCheckList
from tests.signing import sign

_numbers = itertools.count(1)


def make_inspector(*, qualified: bool = True, role: Role = Role.PPE_EXPERT, **fields: Any) -> User:
    """Konto mit Rolle PSA-Sachkundig und (Standard) heute gültiger Sachkunde."""
    number = next(_numbers)
    user = User.objects.create_user(
        username=f"pruefer{number}",
        first_name="Testperson",
        last_name=f"Prüfer {number}",
        role=role,
        **fields,
    )
    if qualified:
        today = timezone.localdate()
        Qualification.objects.create(
            user=user,
            valid_from=today - timedelta(days=365),
            valid_until=today + timedelta(days=365),
            evidence="Lehrgang PSA-Sachkunde (Testdaten)",
        )
    return user


def tamper(table: str, sql: str, params: list[Any] | None = None) -> None:
    """Ändert eine Tabelle an Trigger und App vorbei, wie ein Angreifer mit Datenbankzugang."""
    with connection.cursor() as cursor:
        # Im Test läuft alles in einer Transaktion; ausstehende Prüfungen erst abschließen.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(f'ALTER TABLE "{table}" DISABLE TRIGGER "{table}_append_only"')
        cursor.execute(sql, params or [])
        cursor.execute(f'ALTER TABLE "{table}" ENABLE TRIGGER "{table}_append_only"')


def adopt_inspection(
    parts: Sequence[Part], *, next_due: date, outcome: Outcome = Outcome.PASSED, comment: str = ""
) -> InspectionRound:
    """Übernimmt eine Prüfung wie aus dem Altsystem (ohne Konto, ohne Signatur)."""
    round_ = start_round(actor=None, inspector_name="Testperson Altprüfer")
    for part in parts:
        record_result(round_, part, outcome, actor=None, comment=comment, next_due=next_due)
    close_round(round_, actor=None)
    adopt_legacy_round(round_)
    return round_


def signed_inspection(
    inspector: User,
    parts: Sequence[Part],
    *,
    outcome: Outcome = Outcome.PASSED,
    next_due: date | None = None,
    comment: str = "",
) -> InspectionRound:
    """Prüfungsrunde eines Sachkundigen: erfassen, abschließen, signieren."""
    if next_due is None and outcome != Outcome.RETIRE:
        next_due = timezone.localdate() + timedelta(days=365)
    round_ = start_round(actor=inspector)
    for part in parts:
        record_result(round_, part, outcome, actor=inspector, comment=comment, next_due=next_due)
    close_round(round_, actor=inspector)
    sign(round_, actor=inspector)
    return round_


def make_photo(
    color: str = "steelblue",
    size: tuple[int, int] = (400, 300),
    *,
    kind: str = "JPEG",
    mode: str = "RGB",
    **options: Any,
) -> bytes:
    """Künstliches Foto: eine Farbfläche, ohne echte Aufnahme."""
    buffer = BytesIO()
    Image.new(mode, size, color).save(buffer, kind, **options)
    return buffer.getvalue()


def release_check(kind: str, *texts: str, pictures: bool = False) -> QuickCheckList:
    """Gibt künstliche Kontrollpunkte für eine Art frei (#230); mit `pictures` je zwei Bilder."""

    def picture(color: str) -> quick_checks.Upload | None:
        return quick_checks.Upload(make_photo(color), f"{color}.jpg") if pictures else None

    def token() -> str:
        found = quick_checks.state(kind)
        assert found is not None
        return found.token

    rows = [
        quick_checks.Row(text, good=picture("seagreen"), bad=picture("firebrick")) for text in texts
    ]
    quick_checks.save_draft(kind, rows, token=token(), origin=ImageOrigin.OWN, actor=None)
    return quick_checks.release(kind, token=token(), actor=None)


def check_answers(*versions: QuickCheckList, answer: str = "ok") -> dict[str, str]:
    """Die Felder der Seite, mit denen jeder Punkt dieser Fassungen beantwortet ist."""
    return {
        f"kontrolle-{version.pk}-{index}": answer
        for version in versions
        for index in range(len(version.points))
    }
