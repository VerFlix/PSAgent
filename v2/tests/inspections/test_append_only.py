"""Prüf- und Vorgangstabellen: kein UPDATE, kein DELETE, auch nicht per SQL (Abnahme #8)."""

from pathlib import Path
from typing import Any

import pytest
from django.db import IntegrityError, connection, transaction

from accounts.models import User
from inspections import services
from inspections.models import (
    InspectionResult,
    InspectionRound,
    Outcome,
    ResultPhoto,
    ResultPhotoErasure,
    RoundEvent,
)
from inventory.models import PartEvent
from tests.helpers import make_photo, signed_inspection
from tests.inspections.conftest import MakePart

TABLES = (
    "inspections_inspectionround",
    "inspections_inspectionresult",
    "inspections_roundevent",
    "inspections_resultphoto",
    "inspections_resultphotoerasure",
    "inventory_partevent",
)
UPDATES = {
    "inspections_inspectionround": "inspector_name = 'geändert'",
    "inspections_inspectionresult": "next_due = next_due + 3650",
    "inspections_roundevent": "comment = 'geändert'",
    "inspections_resultphoto": "sha256 = repeat('0', 64)",
    "inspections_resultphotoerasure": "reason = 'geändert'",
    "inventory_partevent": "comment = 'geändert'",
}


MODELS = [
    InspectionRound,
    InspectionResult,
    RoundEvent,
    ResultPhoto,
    ResultPhotoErasure,
    PartEvent,
]


@pytest.fixture
def signed(make_part: MakePart, inspector: User, settings: Any, tmp_path: Path) -> None:
    signed_inspection(inspector, [make_part(), make_part()])
    # Befundfoto (#219) mit gelöschter Bilddatei
    settings.MEDIA_ROOT = tmp_path
    part = make_part()
    round_ = services.start_round(actor=inspector)
    services.collect(round_, part, actor=inspector)
    services.add_photo(round_, part, make_photo(), "f.jpg", actor=inspector)
    services.record_result(round_, part, Outcome.DEFECT, actor=inspector, comment="Naht offen")
    services.close_round(round_, actor=inspector)
    services.erase_photo(ResultPhoto.objects.get(), "Person im Bild", actor=inspector)


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("statement", ["UPDATE {table} SET {update}", "DELETE FROM {table}"])
def test_sql_update_and_delete_fail(table: str, statement: str, signed: None) -> None:
    sql = statement.format(table=table, update=UPDATES[table])

    with (
        pytest.raises(IntegrityError, match="nur zum Anhängen"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(sql)


@pytest.mark.parametrize("model", MODELS)
def test_orm_update_and_delete_fail(model: type[InspectionRound], signed: None) -> None:
    entry = model.objects.first()
    assert entry is not None

    with pytest.raises(IntegrityError, match="nur zum Anhängen"):
        entry.save()
    with pytest.raises(IntegrityError, match="nur zum Anhängen"):
        entry.delete()
    with pytest.raises(IntegrityError, match="nur zum Anhängen"):
        model.objects.all().update()
    with pytest.raises(IntegrityError, match="nur zum Anhängen"):
        model.objects.all().delete()
    with pytest.raises(IntegrityError, match="nur zum Anhängen"), transaction.atomic():
        model.objects.filter(pk=entry.pk)._raw_delete(using="default")
