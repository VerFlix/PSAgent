"""Import-Siegel des Altbestands (#223): was der Import festhält. Nur künstliche Daten.

Jeder Test hier importiert selbst, in eine leere Datenbank. Prüfen und Signieren eines fertigen
Siegels: `test_seal_check.py`.
"""

import re
import sqlite3
from contextlib import closing
from io import BytesIO

import pytest
from django.apps import apps
from django.utils import timezone
from pypdf import PdfReader

from inspections.reports import CheckResult, Verdict
from inventory.services import create_product
from legacy import seal_check
from legacy.importer import run_import
from legacy.models import ImportSeal, SealSalt
from legacy.schema import VARIANTS
from legacy.testdata import GeneratedLegacyData
from tests.legacy.conftest import Generate
from tests.signing import signing_environment

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("media_root")]

NOT_SEALED = {
    # Das Siegel selbst, die Kette und der löschbare Teil der Unterschriften (gesalzener Hash in
    # `Signature`, von der Prüfung mit abgedeckt).
    "core.ChainLink",
    "legacy.ImportSeal",
    "legacy.SealSalt",
    "lending.SignatureContent",
    # Der Modellkatalog (#224) entsteht aus den Bauteilen; deren Angaben sind versiegelt.
    "inventory.EquipmentModel",
}


def imported(generated_sources: Generate, variant: str = "s7") -> ImportSeal:
    """Künstlicher Altbestand mit Stichtag heute, damit laufende Ausleihen wirklich laufen."""
    source = generated_sources(variant, reference_date=timezone.localdate())
    run_import(source.main_db.parent, dry_run=False)
    return ImportSeal.objects.get()


def check() -> CheckResult:
    with signing_environment():
        return seal_check.check()


def pdf_text(pdf: bytes) -> str:
    return re.sub(r"\s+", "", "".join(p.extract_text() for p in PdfReader(BytesIO(pdf)).pages))


def test_import_creates_the_seal_with_all_details(generated_sources: Generate) -> None:
    source = generated_sources("s7").main_db.parent

    report = run_import(source, dry_run=False)

    entry = ImportSeal.objects.get()
    text = pdf_text(bytes(entry.pdf))
    assert [(s["name"], s["sha256"]) for s in entry.content["sources"]] == report.sources
    assert all(digest in text for _, digest in report.sources)
    for table, counts in report.counts.items():
        assert entry.content["counts"][table] == vars(counts)
        assert table in text
    for label, table in entry.content["tables"].items():
        model = apps.get_model(label)
        assert table["rows"] == model._base_manager.count(), label
        assert table["sha256"] in text
    assert entry.chain_hash in text
    assert entry.sha256 in report.render()


def test_every_imported_table_is_sealed(generated_sources: Generate) -> None:
    """Schreibt der Import einmal eine weitere Tabelle, muss sie ins Siegel."""

    def filled() -> dict[str, int]:
        return {
            model._meta.label: model._base_manager.count()
            for model in apps.get_models()
            if model._base_manager.exists()
        }

    before = filled()
    entry = imported(generated_sources)
    after = filled()

    changed = {label for label, count in after.items() if before.get(label) != count}
    assert changed - NOT_SEALED == {
        label for label, table in entry.content["tables"].items() if table["rows"]
    }


def test_dry_run_leaves_no_seal(generated_sources: Generate) -> None:
    report = run_import(generated_sources().main_db.parent, dry_run=True)

    assert not ImportSeal.objects.exists() and not SealSalt.objects.exists()
    assert "Import-Siegel" not in report.render()


def _personal(source: GeneratedLegacyData) -> set[str]:
    """Namen, Adressen, E-Mail und Telefon aus den künstlichen Altdaten."""
    columns = (
        "entleiher, entleiher_adresse, entleiher_email, entleiher_telefon, "
        "ausgebende_person, ruecknehmende_person"
    )
    with closing(sqlite3.connect(source.main_db)) as conn:
        rows = conn.execute(f"SELECT {columns} FROM verleih_planung").fetchall()  # noqa: S608
    return {str(value) for row in rows for value in row if value and len(str(value)) > 3}


def test_seal_contains_no_personal_data(generated_sources: Generate) -> None:
    entry = imported(generated_sources)
    personal = _personal(generated_sources("s7", reference_date=timezone.localdate()))

    assert len(personal) > 10
    text = pdf_text(bytes(entry.pdf))
    stored = f"{entry.content} {entry.snapshot}"
    for value in personal:
        assert re.sub(r"\s+", "", value) not in text
        assert value not in stored


@pytest.mark.parametrize("variant", list(VARIANTS))
def test_fresh_import_has_no_findings(variant: str, generated_sources: Generate) -> None:
    imported(generated_sources, variant)

    result = check()

    assert result.findings == []
    assert result.unchecked == ["Noch nicht signiert; der Stand beim Import ist nicht belegt."]


def test_without_import_there_is_nothing_to_check() -> None:
    assert check() == CheckResult()


def test_old_import_without_seal_is_only_a_note() -> None:
    create_product({"ei": "TST-ALT"}, legacy_kind="product", legacy_id=1)

    result = check()

    assert result.verdict == Verdict.UNCHANGED
    assert result.notes == ["Altbestand ohne Import-Siegel (Import vor #223)."]
