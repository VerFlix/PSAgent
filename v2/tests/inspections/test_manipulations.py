"""Manipulations-Katalog (#19, #20, Abnahme Phase 3): jede gezielte Manipulation wird erkannt.

Der Katalog steht in `docs/manipulationen.md`; jede Zeile nennt den Test, der sie abdeckt. Hier
stehen die Fälle, die das Prüfwerkzeug `kette_pruefen` als Ganzes finden muss, vor allem die
eines Angreifers mit vollem Datenbankzugang, der Spalten und Kette passend neu berechnet. Für die
zwei Fälle, die nur der Zeuge aufdeckt, prüft je ein Test auch die Grenze ohne Zeugen-Datei.
"""

import hashlib
import json
import re
from collections.abc import Iterator
from io import BytesIO, StringIO
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from django.db import connection, models
from django.test import override_settings
from pyhanko.pdf_utils import generic
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter

from accounts.models import AccountEvent, AccountEventKind, Role, User
from core import chain, timestamp, witness
from core.models import ChainLink, WitnessHead
from inspections import services
from inspections.models import (
    InspectionResult,
    InspectionRound,
    Outcome,
    ResultPhoto,
    RoundEvent,
    RoundEventKind,
    RoundProtocol,
    SignatureRejection,
    SignedProtocol,
)
from inspections.signature import SignatureError, stamp
from inventory import damage_photos
from inventory.models import Component, DamagePhoto, EventKind
from inventory.services import (
    InventoryError,
    attach_document,
    create_product,
    link_document,
    record_event,
    update_component,
)
from legacy import seal
from legacy.models import ImportSeal
from lending.models import Borrower
from lending.services import create_borrower
from tests.helpers import make_inspector, make_photo, tamper
from tests.inspections.conftest import MakePart, in_days
from tests.signing import sign, sign_pdf, signed_protocol, signing_environment, yubikey_of

pytestmark = pytest.mark.django_db


def check(*args: str) -> tuple[int, str]:
    """Rückgabewert und alle Meldungen von `kette_pruefen`."""
    out, err = StringIO(), StringIO()
    with signing_environment():
        try:
            call_command("kette_pruefen", *args, stdout=out, stderr=err)
        except CommandError as error:
            return error.returncode, out.getvalue() + err.getvalue()
    return 0, out.getvalue() + err.getvalue()


def signed_round(inspector: User, make_part: MakePart, ei: str = "TST-M1") -> InspectionRound:
    round_ = services.start_round(actor=inspector)
    services.record_result(
        round_, make_part(ei=ei), Outcome.PASSED, actor=inspector, next_due=in_days(365)
    )
    services.close_round(round_, actor=inspector)
    sign(round_, actor=inspector)
    return round_


def events(count: int) -> list[AccountEvent]:
    user = User.objects.create_user(username="katalog", first_name="Testperson", role=Role.VIEWER)
    return [
        AccountEvent.objects.create(user=user, kind=AccountEventKind.STAMP_CHANGED, detail=f"{n}")
        for n in range(count)
    ]


def board_file(path: Path) -> Path:
    """Zeugen-Datei für den aktuellen Kopf, die nur beim Vorstand liegt (nicht in der Datenbank)."""
    current = chain.head()
    assert current is not None
    with signing_environment():
        token = timestamp.request(bytes.fromhex(current.hash))
        stamped_at = timestamp.check(token, bytes.fromhex(current.hash))
    path.write_text(
        witness.report(
            WitnessHead(seq=current.seq, head_hash=current.hash, token=token, stamped_at=stamped_at)
        )
    )
    return path


def recompute_chain() -> None:
    """Wie ein Angreifer mit Datenbankzugang: alle Glieder passend zu den Zeilen neu berechnen."""
    models = {model._meta.label: model for model in chain.chained_models()}
    prev = chain.GENESIS
    for entry in ChainLink.objects.order_by("seq"):
        fields = list(entry.fields)
        row = models[entry.table]._base_manager.filter(pk=entry.row_pk).values(*fields).first()
        assert row is not None
        payload = chain.payload_digest(entry.table, entry.row_pk, row)
        digest = chain.link_digest(
            seq=entry.seq,
            prev=prev,
            table=entry.table,
            pk=entry.row_pk,
            fields=fields,
            payload=payload,
            at=entry.at,
        )
        tamper(
            "core_chainlink",
            "UPDATE core_chainlink SET prev_hash = %s, payload_sha256 = %s, hash = %s"
            " WHERE seq = %s",
            [prev, payload, digest, entry.seq],
        )
        prev = digest
    assert chain.verify() == []  # die Kette allein passt wieder


# --- M1–M3: Datenbank an der App vorbei geändert ---


def test_m1_changed_field_is_found(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part)
    result = round_.results.get()

    tamper(
        "inspections_inspectionresult",
        "UPDATE inspections_inspectionresult SET next_due = next_due + 365 WHERE id = %s",
        [result.pk],
    )

    code, text = check()
    assert code == 1
    assert f"(inspections.InspectionResult #{result.pk}): Vorgang wurde geändert." in text
    assert "Die Ergebnisse der Runde passen nicht mehr zum Abschluss." in text


def test_m2_deleted_entry_is_found() -> None:
    _, gone, _ = events(3)

    tamper("accounts_accountevent", "DELETE FROM accounts_accountevent WHERE id = %s", [gone.pk])

    code, text = check()
    assert code == 1
    assert f"(accounts.AccountEvent #{gone.pk}): Vorgang wurde gelöscht." in text


def test_m3_inserted_entry_is_found() -> None:
    [first] = events(1)
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO accounts_accountevent"
            " (user_id, kind, old_role, new_role, reason, detail, at)"
            " VALUES (%s, 'stamp_changed', '', '', '', 'untergeschoben', now()) RETURNING id",
            [first.user_id],
        )
        row = cursor.fetchone()
    assert row is not None

    code, text = check()
    assert code == 1
    assert f"accounts.AccountEvent #{row[0]}: Vorgang ohne Kettenglied" in text


# --- M4–M6: Angreifer berechnet die Kette passend neu ---


def test_m4_result_changed_and_everything_recomputed(inspector: User, make_part: MakePart) -> None:
    """Ergebnis geändert, Prüfsummen und Kette neu berechnet: Das Signierte widerspricht."""
    round_ = signed_round(inspector, make_part)
    result = round_.results.get()
    tamper(
        "inspections_inspectionresult",
        "UPDATE inspections_inspectionresult SET comment = %s WHERE id = %s",
        ["nachträglich geschönt", result.pk],
    )
    digest = services.content_sha256(round_)
    closed = RoundEvent.objects.get(round=round_, kind=RoundEventKind.CLOSED)
    tamper(
        "inspections_roundevent",
        "UPDATE inspections_roundevent SET content_sha256 = %s WHERE id = %s",
        [digest, closed.pk],
    )
    protocol = RoundProtocol.objects.get(round=round_)
    tamper(
        "inspections_roundprotocol",
        "UPDATE inspections_roundprotocol SET content_sha256 = %s WHERE id = %s",
        [digest, protocol.pk],
    )
    recompute_chain()
    new_head = ChainLink.objects.get(seq=protocol.chain_seq).hash
    tamper(
        "inspections_roundprotocol",
        "UPDATE inspections_roundprotocol SET chain_hash = %s WHERE id = %s",
        [new_head, protocol.pk],
    )
    recompute_chain()

    code, text = check()
    assert code == 1
    assert "Die gespeicherten Werte des Protokolls weichen vom signierten ab." in text
    assert "Die Ergebnisse der Runde passen nicht mehr zum Abschluss." in text
    assert f"Kettenkopf {protocol.chain_seq} weicht ab: Die Kette wurde neu berechnet." in text


def test_m5_recomputed_chain_needs_the_witness(tmp_path: Path) -> None:
    changed, *_ = events(3)
    mail = board_file(tmp_path / "zeuge.txt")
    tamper(
        "accounts_accountevent",
        "UPDATE accounts_accountevent SET detail = 'geändert' WHERE id = %s",
        [changed.pk],
    )
    recompute_chain()

    assert check()[0] == 0  # Grenze: ohne Zeugen sieht die Datenbank stimmig aus
    code, text = check(f"--zeugen={mail}")
    assert code == 1
    assert "weicht ab: Die Kette wurde neu berechnet." in text


def test_m6_restored_older_backup_needs_the_witness(tmp_path: Path) -> None:
    """Datenbank auf einen älteren Stand zurückgesetzt (Sicherung von gestern eingespielt)."""
    *_, last = events(3)
    mail = board_file(tmp_path / "zeuge.txt")
    head = chain.head()
    assert head is not None
    tamper("core_chainlink", "DELETE FROM core_chainlink WHERE seq = %s", [head.seq])
    tamper("accounts_accountevent", "DELETE FROM accounts_accountevent WHERE id = %s", [last.pk])

    assert check()[0] == 0  # Grenze: ohne Zeugen sieht die Datenbank stimmig aus
    code, text = check(f"--zeugen={mail}")
    assert code == 1
    assert f"Kettenkopf {head.seq} fehlt: Die Kette wurde gekürzt." in text


# --- M7–M8: Prüfberichte ---


SWAP = {
    SignedProtocol: "UPDATE inspections_signedprotocol SET pdf = %s, sha256 = %s WHERE id = %s",
    RoundProtocol: "UPDATE inspections_roundprotocol SET pdf = %s, sha256 = %s WHERE id = %s",
}


def swap(model: type[SignedProtocol | RoundProtocol], first: int, second: int) -> None:
    """Tauscht `pdf` und `sha256` zweier Zeilen (eindeutige Prüfsumme: über einen Platzhalter)."""
    rows = {
        pk: (bytes(pdf), sha) for pk, pdf, sha in model.objects.values_list("pk", "pdf", "sha256")
    }
    table, update = model._meta.db_table, SWAP[model]
    tamper(table, update, [b"", "0" * 64, second])
    tamper(table, update, [*rows[second], first])
    tamper(table, update, [*rows[first], second])


def test_m7_swapped_reports_are_found(inspector: User, make_part: MakePart) -> None:
    """Signierte Protokolle zweier Runden samt Original vertauscht."""
    first = signed_round(inspector, make_part, "TST-M7A")
    second = signed_round(inspector, make_part, "TST-M7B")
    a, b = SignedProtocol.objects.get(round=first), SignedProtocol.objects.get(round=second)
    swap(SignedProtocol, a.pk, b.pk)
    swap(RoundProtocol, a.protocol_id, b.protocol_id)

    code, text = check()
    assert code == 1
    assert f"Prüfbericht {first}: Das signierte Protokoll gehört zu Runde {second.pk}." in text
    assert f"Prüfbericht {second}: Das signierte Protokoll gehört zu Runde {first.pk}." in text


def test_m8_unsigned_change_after_signing_is_found(inspector: User, make_part: MakePart) -> None:
    """Nachtrag im signierten PDF (z. B. eine Seite), Prüfsumme in der Datenbank angepasst."""
    round_ = signed_round(inspector, make_part)
    entry = SignedProtocol.objects.get(round=round_)
    pdf = bytes(entry.pdf) + b"\n% Nachtrag\n"
    tamper(
        "inspections_signedprotocol",
        "UPDATE inspections_signedprotocol SET pdf = %s, sha256 = %s WHERE id = %s",
        [pdf, hashlib.sha256(pdf).hexdigest(), entry.pk],
    )

    code, text = check()
    assert code == 1
    assert f"(inspections.SignedProtocol #{entry.pk}): Vorgang wurde geändert." in text


# --- M9–M18: weitere Fälle, je über das Werkzeug, das sie findet ---


def test_m9_changed_report_pdf_is_found(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part)
    entry = SignedProtocol.objects.get(round=round_)
    pdf = bytearray(bytes(entry.pdf))
    pdf[-50] ^= 0x01
    tamper(
        "inspections_signedprotocol",
        "UPDATE inspections_signedprotocol SET pdf = %s WHERE id = %s",
        [bytes(pdf), entry.pk],
    )

    code, text = check()
    assert code == 1
    assert "Das signierte PDF wurde in der Datenbank verändert." in text


def test_m10_deleted_link_is_found() -> None:
    events(3)
    middle = ChainLink.objects.order_by("seq")[1]
    tamper("core_chainlink", "DELETE FROM core_chainlink WHERE seq = %s", [middle.seq])

    code, text = check()
    assert code == 1
    assert f"Glied {middle.seq} fehlt" in text


def test_m11_truncated_chain_is_found_with_a_known_head() -> None:
    *_, last = events(3)
    head = chain.head()
    assert head is not None
    tamper("core_chainlink", "DELETE FROM core_chainlink WHERE seq = %s", [head.seq])
    tamper("accounts_accountevent", "DELETE FROM accounts_accountevent WHERE id = %s", [last.pk])

    assert check()[0] == 0  # ohne bekannten Kopf stimmig
    code, text = check(f"--kopf={head}")
    assert code == 1
    assert f"Kettenkopf {head.seq} fehlt: Die Kette wurde gekürzt." in text


def test_m12_changed_witness_head_is_found() -> None:
    events(2)
    with signing_environment():
        witness_head, _ = witness.capture()
    tamper(
        "core_witnesshead",
        "UPDATE core_witnesshead SET head_hash = %s WHERE id = %s",
        ["e" * 64, witness_head.pk],
    )

    code, text = check()
    assert code == 1
    assert f"Kettenkopf {witness_head.seq} weicht ab" in text


def test_m13_forged_witness_file_is_found(tmp_path: Path) -> None:
    events(2)
    mail = board_file(tmp_path / "zeuge.txt")
    head = chain.head()
    assert head is not None
    mail.write_text(mail.read_text().replace(head.hash, "d" * 64))

    code, text = check(f"--zeugen={mail}")
    assert code == 1
    assert f"Zeugen-Datei zeuge.txt (Kettenkopf {head.seq})" in text


def test_m14_changed_stamp_time_is_found(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part)
    entry = SignedProtocol.objects.get(round=round_)
    tamper(
        "inspections_signedprotocol",
        "UPDATE inspections_signedprotocol SET stamped_at = stamped_at - interval '30 days'"
        " WHERE id = %s",
        [entry.pk],
    )

    code, text = check()
    assert code == 1
    assert "Die gespeicherte Zeit weicht vom Zeitstempel ab." in text


def test_m15_certificate_missing_from_paper_list(
    inspector: User, make_part: MakePart, tmp_path: Path
) -> None:
    signed_round(inspector, make_part)
    listed = tmp_path / "liste.txt"
    listed.write_text("ab" * 32 + "\n")

    code, text = check(f"--fingerabdruecke={listed}")
    assert code == 1
    assert "steht nicht auf der Liste der Fingerabdrücke" in text


def test_m16_protocol_head_recomputed_is_found(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part)
    protocol = RoundProtocol.objects.get(round=round_)
    tamper(
        "core_chainlink",
        "UPDATE core_chainlink SET hash = %s WHERE seq = %s",
        ["e" * 64, protocol.chain_seq],
    )

    code, text = check()
    assert code == 1
    assert f"Kettenkopf {protocol.chain_seq} weicht ab" in text


def test_m17_changed_protocol_is_refused_at_upload(inspector: User, make_part: MakePart) -> None:
    round_ = services.start_round(actor=inspector)
    services.record_result(
        round_, make_part(), Outcome.PASSED, actor=inspector, next_due=in_days(365)
    )
    services.close_round(round_, actor=inspector)
    with signing_environment():
        writer = IncrementalPdfFileWriter(BytesIO(signed_protocol(round_)))
    writer.root["/Lang"] = generic.TextStringObject("en")
    writer.update_root()  # type: ignore[no-untyped-call]
    out = BytesIO()
    writer.write(out)  # type: ignore[no-untyped-call]

    with signing_environment(), pytest.raises(SignatureError):
        services.sign_round(round_, actor=inspector, signed_pdf=out.getvalue())

    assert not SignedProtocol.objects.filter(round=round_).exists()
    assert SignatureRejection.objects.filter(round=round_).count() == 1
    assert check()[0] == 0  # abgelehnt und protokolliert, nichts verändert


def test_m18_timestamp_before_signature_is_found(inspector: User, make_part: MakePart) -> None:
    round_ = signed_round(inspector, make_part)
    entry = SignedProtocol.objects.get(round=round_)
    with signing_environment():
        stamped, stamped_at = stamp(bytes(entry.protocol.pdf))
        pdf = sign_pdf(stamped, yubikey_of(inspector))
    tamper(
        "inspections_signedprotocol",
        "UPDATE inspections_signedprotocol SET pdf = %s, sha256 = %s, stamped_at = %s"
        " WHERE id = %s",
        [pdf, hashlib.sha256(pdf).hexdigest(), stamped_at, entry.pk],
    )

    code, text = check()
    assert code == 1
    assert "Der Zeitstempel liegt vor der Signatur und deckt sie nicht ab." in text


# --- M19–M22: „nächste Prüfung“ und Stammdaten (#20) ---


def test_m19_next_due_slipped_in_without_inspection(inspector: User, make_part: MakePart) -> None:
    """Eine „Korrektur“ mit späterer nächster Prüfung, an der App vorbei eingefügt."""
    round_ = signed_round(inspector, make_part)
    original = round_.results.get()
    forged = InspectionResult(
        round=round_,
        part=original.part,
        outcome=Outcome.PASSED,
        next_due=in_days(3650),
        corrects=original,
        recorded_by=inspector,
    )
    models.Model.save(forged, force_insert=True)  # ohne Kettenglied, wie per SQL

    code, text = check()
    assert code == 1
    assert f"inspections.InspectionResult #{forged.pk}: Vorgang ohne Kettenglied" in text
    assert "Die Ergebnisse der Runde passen nicht mehr zum Abschluss." in text


def test_m20_ppe_field_changed_in_database_is_found(make_part: MakePart) -> None:
    """Herstellungsjahr „verjüngt“, an der App vorbei."""
    component = make_part(year_of_manufacture=2015).components.get()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE inventory_component SET year_of_manufacture = 2024 WHERE id = %s",
            [component.pk],
        )

    code, text = check()
    assert code == 1
    assert (
        f"Stammdaten: Bauteil #{component.pk} (Teil #{component.part_id}): Herstellungsjahr "
        "weicht vom festgehaltenen Stand ab" in text
    )


def test_m21_component_inserted_in_database_is_found(make_part: MakePart) -> None:
    part = make_part()
    Component.objects.bulk_create([Component(part=part, position=2, ei="TST-M21")])
    inserted = Component.objects.get(ei="TST-M21")

    code, text = check()
    assert code == 1
    assert f"Bauteil #{inserted.pk} (Teil #{part.pk}): kein festgehaltener Stand" in text


def test_m22_component_and_its_record_changed_together(make_part: MakePart) -> None:
    component = make_part(year_of_manufacture=2015).components.get()
    record = component.records.get()
    tamper(
        "inventory_componentrecord",
        "UPDATE inventory_componentrecord SET values = %s WHERE id = %s",
        [json.dumps({**record.values, "year_of_manufacture": "2024"}), record.pk],
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE inventory_component SET year_of_manufacture = 2024 WHERE id = %s",
            [component.pk],
        )

    code, text = check()
    assert code == 1
    assert f"(inventory.ComponentRecord #{record.pk}): Vorgang wurde geändert." in text


def test_m23_tampering_is_not_laundered_by_a_later_edit(make_part: MakePart) -> None:
    """Manipulation, danach eine erlaubte Änderung: Die App lehnt ab, der Befund bleibt."""
    component = make_part(year_of_manufacture=2015).components.get()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE inventory_component SET year_of_manufacture = 2024 WHERE id = %s",
            [component.pk],
        )

    with pytest.raises(InventoryError, match="passt nicht zum festgehaltenen Stand"):
        update_component(component, actor=make_inspector(), serial_number="SN-NEU")

    code, text = check()
    assert code == 1
    assert "Herstellungsjahr weicht vom festgehaltenen Stand ab" in text


def execute(sql: str, *params: int | str) -> None:
    """Ändert eine Tabelle ohne Trigger, wie ein Angreifer mit Datenbankzugang."""
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


def test_m24_part_renamed_in_database_is_found(make_part: MakePart) -> None:
    part = make_part()
    execute("UPDATE inventory_part SET name = 'Anderes Seil' WHERE id = %s", part.pk)

    code, text = check()
    assert code == 1
    assert f"Teil #{part.pk}: Bezeichnung weicht vom festgehaltenen Stand ab" in text
    assert "Anderes Seil" not in text


def test_m25_swapped_document_is_found(make_part: MakePart) -> None:
    """GAL am Teil gegen eine andere getauscht, dazu eine GAL auf eine andere Adresse gelenkt."""
    first, second = make_part(), make_part()
    right = link_document("https://example.org/richtig.pdf", title="GAL")
    wrong = link_document("https://example.org/falsch.pdf", title="GAL")
    attach_document([first], right, actor=None)
    attach_document([second], wrong, actor=None)
    execute(
        "UPDATE inventory_part_documents SET document_id = %s WHERE part_id = %s",
        wrong.pk,
        first.pk,
    )
    execute("UPDATE inventory_document SET url = %s WHERE id = %s", right.url + "x", wrong.pk)

    code, text = check()
    assert code == 1
    for part in (first, second):
        assert f"Teil #{part.pk}: GAL weicht vom festgehaltenen Stand ab" in text


def sealed_import(expert: User) -> tuple[ImportSeal, Borrower]:
    """Kleiner Altbestand mit signiertem Import-Siegel (#223)."""
    create_product({"ei": "TST-SIEGEL"}, legacy_kind="product", legacy_id=1)
    borrower = create_borrower("Kim Beispiel")
    entry = seal.create_seal(sources=[("psa.db", "a" * 64)], counts={})
    assert entry is not None
    with signing_environment():
        pdf = sign_pdf(bytes(entry.pdf), yubikey_of(expert))
        seal.sign_seal(entry, actor=expert, signed_pdf=pdf)
    assert check()[0] == 0
    return entry, borrower


def test_m26_imported_row_changed_in_database_is_found(inspector: User) -> None:
    """Zeilen außerhalb der Kette (hier: Entleiher) schützt erst das Import-Siegel."""
    _, borrower = sealed_import(inspector)
    execute("UPDATE lending_borrower SET created_at = now() WHERE id = %s", borrower.pk)

    code, text = check()
    assert code == 1
    assert f"Import-Siegel: Entleiher #{borrower.pk}: „angelegt am“ geändert" in text


def test_m27_imported_row_seal_and_chain_recomputed(inspector: User) -> None:
    """Auch wer Zeile, Siegel in der Datenbank und Kette passend neu berechnet, fällt auf."""
    entry, borrower = sealed_import(inspector)
    execute("UPDATE lending_borrower SET created_at = now() WHERE id = %s", borrower.pk)
    snapshot, content = entry.snapshot, entry.content
    rows = seal.current_rows(Borrower, seal.fields_of(Borrower))
    snapshot["lending.Borrower"]["rows"] = rows
    content["tables"]["lending.Borrower"]["sha256"] = seal.rows_digest(rows)
    tamper(
        "legacy_importseal",
        "UPDATE legacy_importseal SET snapshot = %s, content = %s, content_sha256 = %s",
        [json.dumps(snapshot), json.dumps(content), seal.content_digest(content)],
    )
    recompute_chain()

    code, text = check()
    assert code == 1
    assert "Import-Siegel: Der Inhalt passt nicht zum signierten Siegel." in text


# --- M28–M30: Befundfotos (#219) ---


def round_with_photo(inspector: User, make_part: MakePart) -> tuple[InspectionRound, ResultPhoto]:
    round_, part = services.start_round(actor=inspector), make_part()
    services.collect(round_, part, actor=inspector)
    services.add_photo(round_, part, make_photo("red"), "f.jpg", actor=inspector)
    services.record_result(round_, part, Outcome.DEFECT, actor=inspector, comment="Naht offen")
    services.close_round(round_, actor=inspector)
    sign(round_, actor=inspector)
    return round_, ResultPhoto.objects.get()


@pytest.fixture
def media_root(tmp_path: Path) -> Iterator[None]:
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


@pytest.mark.usefixtures("media_root")
def test_m28_swapped_photo_file_is_found(inspector: User, make_part: MakePart) -> None:
    round_, photo = round_with_photo(inspector, make_part)
    Path(photo.image.path).write_bytes(make_photo("green"))

    code, text = check()
    assert code == 1 and f"Prüfbericht {round_}: {photo}: Bilddatei verändert." in text

    Path(photo.image.path).unlink()

    code, text = check()
    assert code == 1 and f"Prüfbericht {round_}: {photo}: Bilddatei fehlt." in text


@pytest.mark.usefixtures("media_root")
def test_m29_photo_checksum_and_chain_recomputed(inspector: User, make_part: MakePart) -> None:
    """Datei und Prüfsumme getauscht, Kette neu berechnet: Das signierte PDF widerspricht."""
    _, photo = round_with_photo(inspector, make_part)
    content = make_photo("green")
    Path(photo.image.path).write_bytes(content)
    tamper(
        "inspections_resultphoto",
        "UPDATE inspections_resultphoto SET sha256 = %s WHERE id = %s",
        [hashlib.sha256(content).hexdigest(), photo.pk],
    )
    recompute_chain()

    code, text = check()

    assert code == 1
    assert "Die Ergebnisse der Runde passen nicht mehr zum Abschluss." in text


@pytest.mark.usefixtures("media_root")
def test_m30_faked_erasure_is_found(inspector: User, make_part: MakePart) -> None:
    """Datei gelöscht und die Löschung an der App vorbei eingetragen, damit sie erlaubt aussieht."""
    _, photo = round_with_photo(inspector, make_part)
    for file in (photo.image, photo.thumbnail):
        Path(file.path).unlink()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO inspections_resultphotoerasure (photo_id, reason, found, at)"
            " VALUES (%s, 'Person im Bild', 'intact', now())",
            [photo.pk],
        )

    code, text = check()

    assert code == 1
    assert "Vorgang ohne Kettenglied" in text


# --- M31–M33: Schadensfotos (#220) ---


def damage_photo(inspector: User, make_part: MakePart) -> DamagePhoto:
    part = make_part()
    damage_photos.add_draft(part, make_photo("red"), "f.jpg", actor=inspector)
    record_event(part, EventKind.LOCKED, actor=inspector, comment="Naht offen")
    assert damage_photos.attach(part, actor=inspector) == ""
    return DamagePhoto.objects.get()


@pytest.mark.usefixtures("media_root")
def test_m31_swapped_damage_photo_is_found(inspector: User, make_part: MakePart) -> None:
    photo = damage_photo(inspector, make_part)
    assert check()[0] == 0
    Path(photo.thumbnail.path).write_bytes(make_photo("green"))

    code, text = check()
    assert code == 1 and f"{photo}: Bilddatei verändert." in text

    Path(photo.thumbnail.path).unlink()

    code, text = check()
    assert code == 1 and f"{photo}: Bilddatei fehlt." in text


@pytest.mark.usefixtures("media_root")
def test_m32_damage_photo_and_checksum_changed(inspector: User, make_part: MakePart) -> None:
    photo = damage_photo(inspector, make_part)
    content = make_photo("green")
    Path(photo.image.path).write_bytes(content)
    tamper(
        "inventory_damagephoto",
        "UPDATE inventory_damagephoto SET sha256 = %s WHERE id = %s",
        [hashlib.sha256(content).hexdigest(), photo.pk],
    )

    code, text = check()

    assert code == 1 and "inventory.DamagePhoto" in text and "Vorgang wurde geändert" in text
    assert "Bilddatei verändert" not in text  # nur die Kette deckt es auf


@pytest.mark.usefixtures("media_root")
def test_m33_faked_damage_photo_erasure_is_found(inspector: User, make_part: MakePart) -> None:
    photo = damage_photo(inspector, make_part)
    for file in (photo.image, photo.thumbnail):
        Path(file.path).unlink()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO inventory_damagephotoerasure (photo_id, reason, found, at)"
            " VALUES (%s, 'Person im Bild', 'intact', now())",
            [photo.pk],
        )

    code, text = check()

    assert code == 1 and "Vorgang ohne Kettenglied" in text


def test_m34_component_moved_to_another_model_is_found(make_part: MakePart) -> None:
    """Das Modell steht nicht in der Kette; es muss zum festgehaltenen Bauteil passen (#224)."""
    part = make_part(manufacturer="Beispiel Bergsport", model_name="Kestrel")
    other = make_part(manufacturer="Beispiel Bergsport", model_name="Falco").components.get()
    component = part.components.get()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE inventory_component SET equipment_model_id = %s WHERE id = %s",
            [other.equipment_model_id, component.pk],
        )

    code, text = check()

    assert code == 1
    assert (
        f"Stammdaten: Bauteil #{component.pk} (Teil #{part.pk}): Modell passt nicht zu Hersteller "
        "und Produktname." in text
    )


def test_every_catalog_entry_has_a_numbered_test() -> None:
    """#20: Je Katalogeintrag eine Testfunktion, die Katalognummer steht im Namen."""
    root = Path(__file__).resolve().parents[2]
    catalog = (root / "docs" / "manipulationen.md").read_text()
    numbers = {int(n) for n in re.findall(r"^\| M(\d+) \|", catalog, re.MULTILINE)}
    tests = {int(n) for n in re.findall(r"^def test_m(\d+)_", Path(__file__).read_text(), re.M)}

    assert numbers == set(range(1, max(numbers) + 1))
    assert numbers == tests, sorted(numbers ^ tests)


def test_catalog_names_existing_tests() -> None:
    """Jeder Test, den `docs/manipulationen.md` nennt, gibt es auch."""
    root = Path(__file__).resolve().parents[2]
    catalog = (root / "docs" / "manipulationen.md").read_text()
    named = set(re.findall(r"\b(test_\w+)`", catalog))
    defined = {
        name
        for path in (root / "tests").rglob("test_*.py")
        for name in re.findall(r"^def (test_\w+)", path.read_text(), re.MULTILINE)
    }

    assert len(named) >= 20
    assert named <= defined, sorted(named - defined)
