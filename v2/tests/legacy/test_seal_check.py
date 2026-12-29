"""Import-Siegel des Altbestands prüfen und signieren (#223). Nur künstliche Daten.

Festlegungen (Felix, 23.12.2026): Der Stand wird beim Import festgehalten; bis zur Signatur gibt
es nur Hinweise, gesperrt wird nichts. Umbenennen und GAL anhängen werden protokolliert.

Importiert wird einmal für die ganze Datei (`sealed`); jeder Test ändert danach nur in seinem
eigenen Savepoint.
"""

import json
import re
from collections.abc import Iterator
from datetime import timedelta
from io import BytesIO
from typing import Any
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.models import Model
from django.test import override_settings
from django.utils import timezone
from pypdf import PdfReader
from pytest_django import DjangoDbBlocker

from accounts.models import Role, User
from core import chain
from core.append_only import AppendOnlyError
from core.models import ChainLink
from inspections.reports import CheckResult, Verdict
from inspections.signature import SignatureError
from inventory import catalog
from inventory.models import Document, EquipmentModel, EventKind, Part
from inventory.services import (
    attach_document,
    create_product,
    link_document,
    record_event,
    rename_part,
    update_component,
)
from legacy import seal, seal_check
from legacy.importer import run_import
from legacy.models import ImportSeal, SealRejection, SealSalt, SignedImportSeal
from lending.extensions import extend
from lending.models import (
    BorrowerContact,
    Loan,
    LoanStatus,
    SignatureContent,
)
from lending.services import cancel, create_borrower, reserve, return_loans, update_contact
from privacy.services import erase_borrower
from tests.helpers import make_inspector, tamper
from tests.legacy.conftest import Generate
from tests.signing import sign_pdf, signing_environment, yubikey_of

pytestmark = pytest.mark.django_db

STROKES = [[[1, 1], [2, 2]]]


@pytest.fixture(scope="module")
def sealed(
    generated_sources: Generate,
    django_db_setup: None,
    django_db_blocker: DjangoDbBlocker,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[ImportSeal]:
    """Künstlicher Altbestand mit Stichtag heute, damit laufende Ausleihen wirklich laufen."""
    source = generated_sources("s7", reference_date=timezone.localdate())
    with (
        django_db_blocker.unblock(),
        override_settings(MEDIA_ROOT=tmp_path_factory.mktemp("media")),
        transaction.atomic(),
    ):
        run_import(source.main_db.parent, dry_run=False)
        yield ImportSeal.objects.get()
        transaction.set_rollback(True)


@pytest.fixture
def expert() -> User:
    return make_inspector()


def signed_pdf(entry: ImportSeal, user: User) -> bytes:
    with signing_environment():
        key = yubikey_of(user)
    return sign_pdf(bytes(entry.pdf), key)


def sign(entry: ImportSeal, user: User, pdf: bytes | None = None) -> SignedImportSeal:
    pdf = signed_pdf(entry, user) if pdf is None else pdf
    with signing_environment():
        return seal.sign_seal(entry, actor=user, signed_pdf=pdf)


def check() -> CheckResult:
    with signing_environment():
        return seal_check.check()


def execute(table: str, sql: str, *params: int | str) -> None:
    """Wie ein Angreifer mit Besitzerrechten: an App und Triggern vorbei."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(f'ALTER TABLE "{table}" DISABLE TRIGGER USER')
        cursor.execute(sql, params)
        cursor.execute(f'ALTER TABLE "{table}" ENABLE TRIGGER USER')


def pdf_text(pdf: bytes) -> str:
    return re.sub(r"\s+", "", "".join(p.extract_text() for p in PdfReader(BytesIO(pdf)).pages))


# --- Inhalt ---


def test_seal_holds_the_chain_head_right_after_the_import(sealed: ImportSeal) -> None:
    own = ChainLink.objects.get(table="legacy.ImportSeal")
    before = ChainLink.objects.get(seq=own.seq - 1)

    assert (sealed.chain_seq, sealed.chain_hash) == (before.seq, before.hash)
    anchor = seal.read_anchor(bytes(sealed.pdf))
    assert anchor is not None
    assert anchor.head == chain.Head(before.seq, before.hash)
    assert anchor.content_sha256 == sealed.content_sha256 == seal.content_digest(sealed.content)


def test_statement_as_decided(sealed: ImportSeal) -> None:
    """Wortlaut: Felix, 23.12.2026."""
    assert seal.STATEMENT == (
        "Mit meiner Signatur bestätige ich, dass dieses Siegel den Altbestand so festhält, wie "
        "PSAgent ihn am genannten Tag aus den genannten Quellen übernommen hat. Ob die Altdaten "
        "vorher verändert wurden, lässt sich damit nicht belegen."
    )
    assert seal.STATEMENT.replace(" ", "") in pdf_text(bytes(sealed.pdf))


def test_seal_is_append_only(sealed: ImportSeal, expert: User) -> None:
    sign(sealed, expert)

    for model in (ImportSeal, SignedImportSeal):
        with pytest.raises(AppendOnlyError):
            model.objects.all().delete()
        with pytest.raises(AppendOnlyError):
            model.objects.update(sha256="0" * 64)


# --- Prüfen: unverändert ---


def test_signed_seal_is_unchanged(sealed: ImportSeal, expert: User) -> None:
    sign(sealed, expert)

    result = check()

    assert result.verdict == Verdict.UNCHANGED, result
    assert any("Zeitstempel gültig" in line for line in result.confirmed)


def loan(status: LoanStatus) -> Loan:
    found = Loan.objects.filter(status=status).order_by("-period", "pk").first()
    assert found is not None
    return found


def give_back(entry: Loan, actor: User) -> None:
    return_loans([entry], actor=actor, quick_check=True, signature=STROKES, signer_name="Kim")


def test_recorded_changes_are_no_findings(sealed: ImportSeal, expert: User) -> None:
    """Rückgabe, Verlängerung, Storno, Teilepflege und neue Einträge sind normal."""
    sign(sealed, expert)
    active = [p for p in Part.objects.order_by("pk") if not p.is_retired() and not p.is_locked()]
    lent = loan(LoanStatus.LENT)
    give_back(lent, expert)
    cancel([loan(LoanStatus.RESERVED)], actor=expert)
    rename_part(active[0], "Neuer Name", actor=expert)
    gal = link_document("https://example.org/neu.pdf", title="GAL neu")
    attach_document([active[1]], gal, actor=expert)
    component = active[2].components.first()
    assert component is not None
    update_component(component, actor=expert, manufacturer="Muster Alpin", year_of_manufacture=2020)
    record_event(active[3], EventKind.LOCKED, actor=expert, comment="Test")
    create_product({"ei": "TST-NEU", "designation": "Neu"}, actor=expert)
    contact = BorrowerContact.objects.order_by("pk")[0]
    update_contact(contact.borrower, actor=expert, address="Teststraße 99")

    result = check()

    assert result.verdict == Verdict.UNCHANGED, result
    assert "5 seitdem mit Vorgang geändert" in " ".join(result.confirmed)
    assert "Kontaktdaten: 1 seit dem Import geändert (erlaubt, ohne Protokoll)." in result.notes


def test_merged_models_are_no_finding(sealed: ImportSeal, expert: User) -> None:
    """Zusammenführen (#224) erklärt sich über die Stände der Bauteile; versiegelt sind nur sie."""
    sign(sealed, expert)
    rows = catalog.overview(EquipmentModel.objects.all())
    target, source = [row.model for row in sorted(rows, key=lambda row: -row.parts)[:2]]
    planned = catalog.merge_plan(target, [source])
    catalog.add_document(
        target, link_document("https://example.org/gal/modell.pdf", title="GAL"), actor=expert
    )
    catalog.apply(catalog.merge_plan(target, [source]), actor=expert)

    result = check()

    assert planned.parts > 0 and result.verdict == Verdict.UNCHANGED, result.findings


def test_extension_is_no_finding(sealed: ImportSeal, expert: User) -> None:
    entry = next(
        entry
        for entry in Loan.objects.filter(status=LoanStatus.LENT)
        if entry.end >= timezone.localdate()
    )
    later = entry.end + timedelta(days=1)
    with mock.patch("lending.extensions.problems", return_value=[]):
        extend([entry], later, actor=expert, reason="phone")

    assert check().findings == []


def erasable() -> BorrowerContact:
    """Entleiher aus dem Altbestand mit Unterschrift und ohne laufende Ausleihe."""
    for contact in BorrowerContact.objects.order_by("pk"):
        loans = Loan.objects.filter(booking__borrower=contact.borrower)
        done = not loans.exclude(status=LoanStatus.RETURNED).exists()
        if done and loans.filter(events__signature__isnull=False).exists():
            return contact
    raise AssertionError("keine passenden Testdaten")


def test_erasure_is_no_finding_and_removes_the_salt(sealed: ImportSeal, expert: User) -> None:
    sign(sealed, expert)
    borrower = erasable().borrower

    erase_borrower(borrower, actor=None, by_deadline=True)

    assert not SealSalt.objects.filter(borrower=borrower).exists()
    result = check()
    assert result.verdict == Verdict.UNCHANGED, result
    assert "Kontaktdaten: 1 mit Löschvorgang gelöscht." in result.notes


def test_digest_of_an_erased_person_cannot_be_guessed(sealed: ImportSeal) -> None:
    """Ohne den gelöschten Salt passt auch der richtig geratene Name zu keiner Prüfsumme."""
    contact = erasable()
    digest = sealed.snapshot["lending.BorrowerContact"]["rows"][str(contact.borrower_id)]
    fields = seal.contact_fields(contact)

    assert digest == seal.contact_digest(
        SealSalt.objects.get(borrower=contact.borrower).salt, fields
    )
    assert digest != seal.contact_digest("", fields)


# --- Prüfen: an PSAgent vorbei geändert ---


def test_every_sealed_table_notices_a_change(sealed: ImportSeal, expert: User) -> None:
    """Je änderbare Tabelle eine Zeile an PSAgent vorbei geändert: jede ist ein Befund."""
    sign(sealed, expert)
    changes: dict[str, tuple[str, int]] = {
        "Teil": ("UPDATE inventory_part SET name = 'X' WHERE id = %s", Part.objects.first().pk),  # type: ignore[union-attr]
        "Bauteil": (
            "UPDATE inventory_component SET year_of_manufacture = 2025 WHERE id = %s",
            Part.objects.first().components.first().pk,  # type: ignore[union-attr]
        ),
        "Dokument (GAL)": (
            "UPDATE inventory_document SET title = 'X' WHERE id = %s",
            Document.objects.first().pk,  # type: ignore[union-attr]
        ),
        "Entleiher": (
            "UPDATE lending_borrower SET created_at = now() WHERE id = %s",
            erasable().borrower_id,
        ),
        "Ausleihe": (
            "UPDATE lending_loan SET status = 'returned' WHERE id = %s",
            loan(LoanStatus.LENT).pk,
        ),
    }
    for sql, pk in changes.values():
        execute(sql.split()[1], sql, pk)

    findings = check().findings

    for name, (_, pk) in changes.items():
        assert [f for f in findings if f.startswith(f"{name} #{pk}: ")], (name, findings)
    assert len(findings) == len(changes)


def test_change_of_another_field_than_recorded_is_found(sealed: ImportSeal, expert: User) -> None:
    """Ein Vorgang erklärt nur die Felder, die er nennt."""
    part = Part.objects.order_by("pk")[0]
    rename_part(part, "Neuer Name", actor=expert)
    execute("inventory_part", "UPDATE inventory_part SET created_at = now() WHERE id = %s", part.pk)

    assert check().findings == [f"Teil #{part.pk}: „angelegt am“ geändert, ohne passenden Vorgang."]


def test_returned_loan_set_back_to_lent_is_found(sealed: ImportSeal, expert: User) -> None:
    entry = loan(LoanStatus.LENT)
    give_back(entry, expert)
    execute("lending_loan", "UPDATE lending_loan SET status = 'lent' WHERE id = %s", entry.pk)

    assert check().findings == [f"Ausleihe #{entry.pk}: „Status“ geändert, ohne passenden Vorgang."]


def test_longer_period_without_extension_is_found(sealed: ImportSeal) -> None:
    entry = loan(LoanStatus.RETURNED)
    execute(
        "lending_loan",
        "UPDATE lending_loan SET period = daterange(lower(period), upper(period) + 1) "
        "WHERE id = %s",
        entry.pk,
    )

    assert check().findings == [
        f"Ausleihe #{entry.pk}: „Zeitraum“ geändert, ohne passenden Vorgang."
    ]


def test_deleted_row_is_found(sealed: ImportSeal) -> None:
    document = Document.objects.order_by("pk")[0]
    execute(
        "inventory_part_documents",
        "DELETE FROM inventory_part_documents WHERE document_id = %s",
        document.pk,
    )
    execute("inventory_document", "DELETE FROM inventory_document WHERE id = %s", document.pk)

    assert f"Dokument (GAL) #{document.pk}: gelöscht." in check().findings


def test_contact_changed_in_database_is_found(sealed: ImportSeal) -> None:
    contact = BorrowerContact.objects.order_by("pk")[0]
    BorrowerContact.objects.filter(pk=contact.pk).update(name="Untergeschoben")

    result = check()

    assert result.findings == [
        f"Kontaktdaten zu Entleiher #{contact.borrower_id}: geändert, ohne passenden Vorgang."
    ]
    assert "Untergeschoben" not in str(result)


def test_contact_deleted_without_erasure_is_found(sealed: ImportSeal) -> None:
    contact = erasable()
    contact.delete()

    assert check().findings == [
        f"Kontaktdaten zu Entleiher #{contact.borrower_id}: ohne Löschvorgang gelöscht."
    ]


def test_changed_or_deleted_signature_is_found(sealed: ImportSeal) -> None:
    first, second = SignatureContent.objects.order_by("pk").values_list("pk", flat=True)[:2]
    SignatureContent.objects.filter(pk=first).update(signer_name="Untergeschoben")
    SignatureContent.objects.filter(pk=second).delete()

    findings = check().findings

    assert findings == [
        f"Unterschrift #{first}: passt nicht zur Prüfsumme.",
        f"Unterschrift #{second}: ohne Löschvorgang gelöscht.",
    ]


def test_changed_snapshot_is_found(sealed: ImportSeal, expert: User) -> None:
    """Zeile und festgehaltenen Stand gemeinsam ändern hilft nicht: Der PDF-Wert ist signiert."""
    sign(sealed, expert)
    tamper(
        "legacy_importseal",
        "UPDATE legacy_importseal SET snapshot = "
        "jsonb_set(snapshot, '{lending.Borrower,rows}', '{}') WHERE id = %s",
        [sealed.pk],
    )

    assert "Entleiher: Der festgehaltene Stand passt nicht zum Siegel." in check().findings


def test_fields_left_out_of_the_snapshot_are_found(sealed: ImportSeal, expert: User) -> None:
    """Welche Felder verglichen werden, steht nur in den Zeilen, und die deckt das Siegel ab."""
    assert {name for table in sealed.snapshot.values() for name in table} == {"rows"}
    sign(sealed, expert)
    part = Part.objects.earliest("pk")
    execute("inventory_part", "UPDATE inventory_part SET name = 'Anders' WHERE id = %s", part.pk)
    changed = f"Teil #{part.pk}: „Bezeichnung“ geändert, ohne passenden Vorgang."
    assert changed in check().findings

    # Eine Feldliste neben den Zeilen, wie sie ein Angreifer nachtragen könnte, zählt nicht.
    update = "UPDATE legacy_importseal SET snapshot = jsonb_set(snapshot, %s, %s) WHERE id = %s"
    execute("legacy_importseal", update, "{inventory.Part,fields}", "[]", sealed.pk)
    assert changed in check().findings

    # Das Feld aus den Zeilen zu nehmen, ändert ihre Prüfsumme.
    rows = {
        pk: {name: value for name, value in row.items() if name != "name"}
        for pk, row in sealed.snapshot["inventory.Part"]["rows"].items()
    }
    execute("legacy_importseal", update, "{inventory.Part,rows}", json.dumps(rows), sealed.pk)
    findings = check().findings
    assert changed not in findings
    assert "Teil: Der festgehaltene Stand passt nicht zum Siegel." in findings


def test_field_of_an_older_version_is_named(sealed: ImportSeal) -> None:
    """Entfernt eine spätere Version ein Feld, heißt es „nicht prüfbar“, nicht „unverändert“."""
    fields = seal.fields_of

    def without_name(model: type[Model]) -> list[str]:
        return [name for name in fields(model) if (model, name) != (Part, "name")]

    with mock.patch.object(seal, "fields_of", without_name):
        result = check()

    assert "Teil: Felder gibt es nicht mehr: name." in result.unchecked
    assert result.findings == []


def test_changed_import_time_is_found(sealed: ImportSeal, expert: User) -> None:
    """An diesem Zeitpunkt hängt, ob geänderte Kontaktdaten nur ein Hinweis sind."""
    sign(sealed, expert)
    execute(
        "legacy_importseal",
        "UPDATE legacy_importseal SET created_at = '2020-01-01T00:00:00Z' WHERE id = %s",
        sealed.pk,
    )

    assert "Der gespeicherte Zeitpunkt des Imports weicht vom Siegel ab." in check().findings


def test_changed_content_is_found(sealed: ImportSeal, expert: User) -> None:
    sign(sealed, expert)
    content: dict[str, Any] = {**sealed.content, "imported_at": "2020-01-01T00:00:00+00:00"}
    digest = seal.content_digest(content)
    tamper(
        "legacy_importseal",
        "UPDATE legacy_importseal SET content = jsonb_set(content, '{imported_at}', "
        "'\"2020-01-01T00:00:00+00:00\"'), content_sha256 = %s WHERE id = %s",
        [digest, sealed.pk],
    )

    assert "Der Inhalt passt nicht zum signierten Siegel." in check().findings


def test_swapped_pdf_is_found(sealed: ImportSeal, expert: User) -> None:
    signed = sign(sealed, expert)
    tamper(
        "legacy_signedimportseal",
        "UPDATE legacy_signedimportseal SET pdf = %s WHERE id = %s",
        [b"%PDF-1.4 anderes", signed.pk],
    )

    findings = check().findings

    assert "Das signierte PDF wurde in der Datenbank verändert." in findings
    assert "Das signierte PDF gehört nicht zu diesem Siegel." in findings


# --- Signieren ---


def test_signature_completes_the_seal(sealed: ImportSeal, expert: User) -> None:
    assert not sealed.is_complete
    pdf = signed_pdf(sealed, expert)

    signed = sign(sealed, expert, pdf)

    assert ImportSeal.objects.get().is_complete
    assert bytes(signed.pdf).startswith(pdf) and len(bytes(signed.pdf)) > len(pdf)
    assert signed.certificate.user == expert
    assert signed.stamped_at is not None
    assert not SealRejection.objects.exists()


def refused(entry: ImportSeal, user: User, pdf: bytes, message: str) -> None:
    with pytest.raises(SignatureError, match=message):
        sign(entry, user, pdf)
    assert not ImportSeal.objects.get().is_complete
    rejection = SealRejection.objects.latest("at")
    assert rejection.actor == user and rejection.reason


def test_unsigned_or_foreign_file_is_refused(sealed: ImportSeal, expert: User) -> None:
    refused(sealed, expert, bytes(sealed.pdf), "nicht das signierte Import-Siegel")
    refused(sealed, expert, b"%PDF-1.4 Unsinn", "nicht das signierte Import-Siegel")


def test_certificate_of_another_person_is_refused(sealed: ImportSeal, expert: User) -> None:
    other = make_inspector()

    refused(sealed, expert, signed_pdf(sealed, other), "gehört nicht zu deinem Konto")


def test_without_timestamp_the_seal_stays_open(sealed: ImportSeal, expert: User) -> None:
    pdf = signed_pdf(sealed, expert)

    with (
        signing_environment(),
        mock.patch("core.timestamp.stamper", side_effect=OSError),
        pytest.raises(SignatureError, match="Zeitstempeldienst"),
    ):
        seal.sign_seal(sealed, actor=expert, signed_pdf=pdf)

    assert not ImportSeal.objects.get().is_complete
    assert not SignedImportSeal.objects.exists()


@pytest.mark.parametrize(
    ("role", "qualified"),
    [(Role.ADMIN, False), (Role.PPE_EXPERT, False), (Role.TRAINER, True), (Role.LENDER, True)],
)
def test_only_with_valid_qualification(sealed: ImportSeal, role: Role, qualified: bool) -> None:
    """Verboten: Admin oder Sachkundige ohne gültige Sachkunde, Rollen darunter auch mit."""
    user = make_inspector(role=role, qualified=qualified)

    with pytest.raises(PermissionDenied):
        seal.sign_seal(sealed, actor=user, signed_pdf=bytes(sealed.pdf))

    assert not SignedImportSeal.objects.exists() and not SealRejection.objects.exists()


def test_seal_is_signed_only_once(sealed: ImportSeal, expert: User) -> None:
    sign(sealed, expert)

    with pytest.raises(seal.SealError, match="bereits signiert"):
        sign(sealed, expert)


def test_changed_seal_is_not_signed(sealed: ImportSeal, expert: User) -> None:
    pdf = signed_pdf(sealed, expert)
    tamper(
        "legacy_importseal",
        "UPDATE legacy_importseal SET content = '{}' WHERE id = %s",
        [sealed.pk],
    )

    with pytest.raises(seal.SealError, match="verändert"):
        sign(sealed, expert, pdf)


# --- Weiterer Betrieb ---


def test_nothing_is_locked_before_the_signature(sealed: ImportSeal, expert: User) -> None:
    """Festlegung Felix, 23.12.2026: nur Hinweis, keine Sperre."""
    part = create_product({"ei": "TST-OHNE"}, actor=expert)
    record_event(part, EventKind.NO_PPE_SET, actor=expert)
    today = timezone.localdate()

    booking = reserve(create_borrower("Kim Beispiel"), [part], today, today, actor=expert)

    assert booking.loans.count() == 1
