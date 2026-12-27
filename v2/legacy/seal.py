"""Import-Siegel (#223): der Altbestand direkt nach dem Import, festgehalten und signiert.

Festlegungen (Felix, 23.12.2026):

- Der Import hält den Stand in seiner eigenen Transaktion fest (`create_seal`). Signiert wird
  danach in der Oberfläche; bis dahin gibt es nur Hinweise, gesperrt wird nichts.
- Der Wortlaut (`STATEMENT`) sagt, was das Siegel belegt und was nicht.

Was im PDF steht und damit signiert wird: Zeitpunkt, Prüfsummen der Quellen, Anzahlen je Tabelle
des Altsystems, je Tabelle in PSAgent die Zahl der Zeilen und eine Prüfsumme, Kettenkopf.

Wie die Prüfsumme je Tabelle entsteht:

- Tabellen, die nur angehängt werden (`AppendOnlyModel`): über ihre Kettenglieder bis zum
  Kettenkopf im Siegel. Die Zeilen selbst prüft die Hash-Kette.
- Änderbare Tabellen (`MUTABLE`): über den Stand jeder Zeile, der in `ImportSeal.snapshot`
  liegt. So kann das Prüfwerkzeug später sagen, welche Zeile sich geändert hat und ob ein
  Vorgang das erklärt (`legacy.seal_check`).
- Kontaktdaten: je Entleiher ein gesalzener Prüfwert. Der Salt (`SealSalt`) wird mit den
  Kontaktdaten gelöscht, wie bei Unterschriften (#63).

Signiert wird wie ein Prüfprotokoll (`inspections.signature`): dieselbe Prüfung, derselbe
Zeitstempel. Alles Kryptografische übernehmen pyHanko, `cryptography` und `hashlib` (CLAUDE.md,
Regel 6).
"""

import hashlib
import json
import re
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import typst
from django.conf import settings
from django.db import IntegrityError, models, transaction
from django.db.backends.postgresql.psycopg_any import DateRange
from django.utils import timezone

from accounts.models import User
from accounts.rights import Right, require
from core import chain
from core.append_only import AppendOnlyModel
from core.models import ChainLink
from inspections import protocol, signature
from inspections.models import InspectionResult, InspectionRound, RoundEvent, RoundPart
from inspections.signature import SignatureError
from inventory.models import Component, ComponentRecord, Document, Part, PartEvent, PartRecord
from legacy.models import (
    ImportSeal,
    LegacyReport,
    LegacyReportItem,
    SealRejection,
    SealSalt,
    SignedImportSeal,
)
from lending.models import Booking, Borrower, BorrowerContact, Loan, LoanEvent, Signature

TEMPLATE = Path(settings.BASE_DIR) / "templates" / "typst" / "import_siegel.typ"
# Aufbau von `content` und `snapshot`. Bei jeder Änderung hochzählen.
FORMAT = 1

# Wortlaut: Felix, 23.12.2026.
STATEMENT = (
    "Mit meiner Signatur bestätige ich, dass dieses Siegel den Altbestand so festhält, wie "
    "PSAgent ihn am genannten Tag aus den genannten Quellen übernommen hat. Ob die Altdaten "
    "vorher verändert wurden, lässt sich damit nicht belegen."
)

# Alle Tabellen, die der Import füllt; ein Test vergleicht das mit einem echten Lauf. Der
# Modellkatalog (#224) fehlt mit Absicht: Er entsteht aus den Bauteilen und darf sich ändern.
SEALED: tuple[type[models.Model], ...] = (
    Part,
    PartRecord,
    PartEvent,
    Component,
    ComponentRecord,
    Document,
    InspectionRound,
    RoundPart,
    InspectionResult,
    RoundEvent,
    Borrower,
    BorrowerContact,
    Booking,
    Loan,
    LoanEvent,
    Signature,
    LegacyReport,
    LegacyReportItem,
)
CHAINED = tuple(model for model in SEALED if issubclass(model, AppendOnlyModel))
MUTABLE = tuple(model for model in SEALED if model not in CHAINED and model is not BorrowerContact)
CONTACT_FIELDS = ("name", "address", "email", "phone")
# Kein Feld, sondern die Zuordnung der GAL zum Teil (Nummern der Dokumente).
DOCUMENTS = "documents"
NOT_SEALED_FIELDS = frozenset({"equipment_model_id"})

_SHA256 = re.compile(r"^[0-9a-f]{64}$")

RowState = dict[str, Any]


class SealError(ValueError):
    """Das Siegel lässt sich so nicht signieren; der Text ist für die Oberfläche."""


# --- Prüfsummen ---


def _digest(data: Any) -> str:
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def content_digest(content: Mapping[str, Any]) -> str:
    return _digest(content)


def rows_digest(rows: Mapping[str, Any]) -> str:
    return _digest(rows)


def chained_digest(label: str, head_seq: int) -> tuple[int, str]:
    """Zahl und Prüfsumme der Zeilen einer Tabelle in der Kette bis zum Kettenkopf."""
    links = ChainLink.objects.filter(table=label, seq__lte=head_seq).order_by("seq")
    rows = [list(row) for row in links.values_list("seq", "row_pk", "payload_sha256")]
    return len(rows), _digest(rows)


def contact_fields(contact: BorrowerContact) -> dict[str, str]:
    return {name: getattr(contact, name) for name in CONTACT_FIELDS}


def contact_digest(salt: str, fields: Mapping[str, str]) -> str:
    return _digest({"salt": salt, "fields": dict(fields)})


# --- Stand der änderbaren Zeilen ---


def _value(value: Any) -> Any:
    """Spaltenwert als JSON-Wert; unbekannte Typen sind ein Fehler, damit nichts verloren geht."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, DateRange):
        return [_value(value.lower), _value(value.upper)]
    raise TypeError(f"Spaltentyp {type(value).__name__} ist für das Siegel nicht festgelegt.")


def fields_of(model: type[models.Model]) -> list[str]:
    """Was das Siegel je Zeile festhält.

    Ohne die Zuordnung zum Modell (#224): Sie ergibt sich aus Hersteller und Produktname, die das
    Siegel enthält, und ändert sich beim Zusammenführen, ohne dass am Bauteil etwas anders wird.
    Ob beides zusammenpasst, prüft `inventory.services.component_problems`.
    """
    fields = [name for name in chain.fields_of(model) if name not in NOT_SEALED_FIELDS]
    return [*fields, DOCUMENTS] if model is Part else fields


def current_rows(model: type[models.Model], fields: Iterable[str]) -> dict[str, RowState]:
    """Alle Zeilen, wie sie jetzt in der Datenbank stehen, nach Nummer."""
    columns = [name for name in fields if name != DOCUMENTS]
    rows = {
        str(row["pk"]): {name: _value(row[name]) for name in columns}
        for row in model._base_manager.order_by("pk").values("pk", *columns)
    }
    if model is Part:
        for row in rows.values():
            row[DOCUMENTS] = []
        links = Part.documents.through._base_manager.order_by("document_id")
        for part_id, document_id in links.values_list("part_id", "document_id"):
            rows[str(part_id)][DOCUMENTS].append(document_id)
    return rows


def _snapshot() -> dict[str, dict[str, Any]]:
    """Stand je Tabelle, nur Zeilen: Allein für sie steht eine Prüfsumme im signierten Siegel."""
    tables: dict[str, dict[str, Any]] = {}
    for model in MUTABLE:
        tables[model._meta.label] = {"rows": current_rows(model, fields_of(model))}
    contacts: dict[str, str] = {}
    for contact in BorrowerContact.objects.order_by("borrower_id"):
        entry = SealSalt.objects.create(borrower_id=contact.borrower_id, salt=secrets.token_hex(16))
        contacts[str(contact.borrower_id)] = contact_digest(entry.salt, contact_fields(contact))
    tables[BorrowerContact._meta.label] = {"rows": contacts}
    return tables


# --- PDF ---


@dataclass(frozen=True)
class SealAnchor:
    """Die mitsignierten Werte eines Siegels, aus den Schlüsselwörtern des PDFs."""

    format: int
    content_sha256: str
    head: chain.Head


def _keywords(content_sha256: str, head: chain.Head) -> list[str]:
    return [
        f"psagent-siegel:{FORMAT}",
        f"psagent-inhalt:{content_sha256}",
        f"psagent-kettenkopf:{head}",
    ]


def read_anchor(pdf: bytes) -> SealAnchor | None:
    """Liest die mitsignierten Werte; `None`, wenn sie fehlen oder unlesbar sind."""
    try:
        values = protocol.read_keywords(pdf)
        anchor = SealAnchor(
            int(values["psagent-siegel"]),
            values["psagent-inhalt"],
            chain.Head.parse(values["psagent-kettenkopf"]),
        )
    except Exception:
        return None
    valid = _SHA256.match(anchor.content_sha256) and _SHA256.match(anchor.head.hash)
    return anchor if valid else None


def _render(
    content: dict[str, Any], *, at: datetime, content_sha256: str, head: chain.Head
) -> bytes:
    data = {
        "title": "Import-Siegel des Altbestands",
        "club": settings.PSAGENT_CLUB_NAME or "–",
        "imported": f"{timezone.localtime(at):%d.%m.%Y %H:%M}",
        "sources": [[source["name"], source["sha256"]] for source in content["sources"]],
        "counts": [
            [name, *(str(counts[key]) for key in ("read", "imported", "rejected", "skipped"))]
            for name, counts in content["counts"].items()
        ],
        "tables": [
            [
                str(model._meta.verbose_name_plural),
                str(content["tables"][model._meta.label]["rows"]),
                content["tables"][model._meta.label]["sha256"],
            ]
            for model in SEALED
        ],
        "content_sha256": content_sha256,
        "chain_seq": str(head.seq),
        "chain_hash": head.hash,
        "keywords": _keywords(content_sha256, head),
        "statement": STATEMENT,
        "field": protocol.FIELD_CM,
    }
    pdf = typst.compile(TEMPLATE, format="pdf", sys_inputs={"data": json.dumps(data)})
    assert isinstance(pdf, bytes)  # noqa: S101 – ein Dokument, eine Datei
    return protocol.with_signature_field(pdf)


# --- Anlegen ---


@transaction.atomic
def create_seal(
    *, sources: Iterable[tuple[str, str]], counts: Mapping[str, Mapping[str, int]]
) -> ImportSeal | None:
    """Hält den Stand nach dem Import fest; `None`, wenn es nichts festzuhalten gibt.

    Gehört ans Ende der Import-Transaktion: Der Import hält seit seinem ersten Vorgang die Sperre
    der Hash-Kette, deshalb liegt kein fremder Vorgang zwischen Import und Kettenkopf.
    """
    head = chain.head()
    if head is None:
        return None
    moment = timezone.now()
    snapshot = _snapshot()
    tables: dict[str, dict[str, Any]] = {}
    for model in SEALED:
        label = model._meta.label
        if model in CHAINED:
            rows, digest = chained_digest(label, head.seq)
        else:
            rows, digest = len(snapshot[label]["rows"]), rows_digest(snapshot[label]["rows"])
        tables[label] = {"rows": rows, "sha256": digest}
    content = {
        "format": FORMAT,
        "imported_at": moment.isoformat(),
        "sources": [{"name": name, "sha256": digest} for name, digest in sources],
        "counts": {table: dict(values) for table, values in counts.items()},
        "tables": tables,
    }
    digest = content_digest(content)
    pdf = _render(content, at=moment, content_sha256=digest, head=head)
    return ImportSeal.objects.create(
        created_at=moment,
        content=content,
        content_sha256=digest,
        snapshot=snapshot,
        pdf=pdf,
        sha256=signature.sha256(pdf),
        chain_seq=head.seq,
        chain_hash=head.hash,
    )


# --- Signieren ---


def current() -> ImportSeal | None:
    """Das Siegel des Imports; importiert wird nur einmal, in eine leere Datenbank."""
    return ImportSeal.objects.order_by("pk").first()


def awaiting_signature() -> bool:
    return ImportSeal.objects.filter(signed__isnull=True).exists()


def own_problems(entry: ImportSeal) -> list[str]:
    """Passt das Siegel in sich zusammen? Inhalt, PDF und die Werte im PDF; leer = ja."""
    problems = []
    pdf = bytes(entry.pdf)
    if signature.sha256(pdf) != entry.sha256:
        problems.append("Das PDF des Siegels wurde in der Datenbank verändert.")
    anchor = read_anchor(pdf)
    if anchor is None:
        problems.append("Das PDF des Siegels enthält keine Prüfwerte.")
        return problems
    if content_digest(entry.content) != anchor.content_sha256:
        problems.append("Der Inhalt passt nicht zum signierten Siegel.")
    if (anchor.content_sha256, anchor.head) != (
        entry.content_sha256,
        chain.Head(entry.chain_seq, entry.chain_hash),
    ):
        problems.append("Die gespeicherten Werte des Siegels weichen vom PDF ab.")
    if entry.created_at.isoformat() != entry.content.get("imported_at"):
        problems.append("Der gespeicherte Zeitpunkt des Imports weicht vom Siegel ab.")
    return problems


def sign_seal(entry: ImportSeal, *, actor: User, signed_pdf: bytes) -> SignedImportSeal:
    """Nimmt das signierte Siegel an, hängt den Zeitstempel an und speichert es.

    Ohne gültige Signatur der hochladenden Person oder ohne Zeitstempel wird nichts gespeichert;
    der Versuch steht dann als `SealRejection` mit Grund beim Siegel.
    """
    require(actor, Right.IMPORT_SEAL)
    try:
        return _sign(entry, actor=actor, signed_pdf=signed_pdf)
    except SignatureError as error:
        SealRejection.objects.create(
            seal=entry,
            actor=actor,
            reason=str(error),
            uploaded_sha256=signature.sha256(signed_pdf),
        )
        raise


def _sign(entry: ImportSeal, *, actor: User, signed_pdf: bytes) -> SignedImportSeal:
    entry = ImportSeal.objects.get(pk=entry.pk)  # so, wie es in der Datenbank steht
    if entry.is_complete:
        raise SealError("Das Import-Siegel ist bereits signiert.")
    if own_problems(entry) or chain.verify_rows(ImportSeal, [entry.pk]):
        raise SealError(
            "Das Import-Siegel wurde nach dem Import verändert und wird nicht signiert. Bitte das "
            "Prüfwerkzeug ausführen (kette_pruefen) und den Admin informieren."
        )
    moment = timezone.now()
    subject = signature.Subject(
        pdf=bytes(entry.pdf),
        signer_id=actor.pk,
        title="Import-Siegel",
        kind="Import-Siegel",
        wrong_signer="Das Zertifikat gehört nicht zu deinem Konto.",
    )
    checked = signature.verify_and_stamp(subject, signed_pdf, at=moment)
    try:
        with transaction.atomic():
            return SignedImportSeal.objects.create(
                seal=entry,
                pdf=checked.stamped_pdf,
                sha256=signature.sha256(checked.stamped_pdf),
                uploaded_sha256=signature.sha256(signed_pdf),
                certificate=checked.certificate,
                actor=actor,
                signed_at=moment,
                stamped_at=checked.stamped_at,
            )
    except IntegrityError as error:  # zwei Personen gleichzeitig: Es gilt die erste Signatur
        raise SealError("Das Import-Siegel ist bereits signiert.") from error
