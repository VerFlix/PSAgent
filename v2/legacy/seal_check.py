"""Import-Siegel prüfen (#223): Steht der Altbestand noch so da, wie er übernommen wurde?

`check()` gehört zum Prüfwerkzeug (`core.audit`) und beantwortet je Zeile des Altbestands:

- unverändert, oder
- geändert, und ein späterer Vorgang in der Hash-Kette nennt genau diese Änderung (Rückgabe,
  Verlängerung, bearbeitetes Teil, Löschung nach der Löschfrist): kein Befund, oder
- geändert ohne passenden Vorgang, also an PSAgent vorbei: Befund.

„Später“ heißt: Das Kettenglied des Vorgangs hat eine höhere Nummer als der Kettenkopf im
Siegel. Ob die Vorgänge selbst unverändert sind, prüft die Hash-Kette (`chain.verify`), ob der
heutige Stand zum letzten Vorgang passt, prüfen `part_problems` und `component_problems`.

Grenze: Kontaktdaten ändert die App ohne Vorgang in der Kette, weil sie gelöscht werden müssen.
Trägt die Zeile einen Änderungszeitpunkt nach dem Import, ist das ein Hinweis, kein Befund
(`docs/manipulationen.md`, „Grenzen“).

Die Meldungen nennen Tabellen, Nummern und Felder, keine Inhalte.
"""

from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from django.core.exceptions import FieldDoesNotExist
from django.db import models

from core import chain
from core.models import ChainLink
from inspections import signature
from inspections.reports import CheckResult, check_signature
from inventory.models import Component, ComponentRecord, Part, PartRecord
from legacy import seal
from legacy.models import ImportSeal, LegacyReport, SealSalt, SignedImportSeal
from lending.models import (
    BorrowerContact,
    Loan,
    LoanEvent,
    LoanEventKind,
    LoanExtension,
    LoanStatus,
    Signature,
)
from privacy.models import Erasure

# Der letzte Schritt einer Ausleihe bestimmt ihren Status; zurückgegeben sticht ausgegeben.
STATUS_AFTER = (
    (LoanEventKind.RETURNED, LoanStatus.RETURNED),
    (LoanEventKind.CANCELLED, LoanStatus.CANCELLED),
    (LoanEventKind.CHECKED_OUT, LoanStatus.LENT),
)
# Von der Datenbank aus einem anderen Feld berechnet; erklärt ist, was dieses Feld erklärt.
DERIVED = {"ei_key": "ei"}


def heads() -> list[chain.Head]:
    """Der Kettenkopf aus dem PDF des Siegels; er muss noch in der Kette stehen."""
    entry = seal.current()
    anchor = seal.read_anchor(bytes(entry.pdf)) if entry is not None else None
    return [anchor.head] if anchor is not None else []


def _later(model: type[models.Model], after: int) -> list[int]:
    """Nummern der Vorgänge, die nach dem Siegel in die Kette kamen."""
    links = ChainLink.objects.filter(table=model._meta.label, seq__gt=after)
    return [int(pk) for pk in links.values_list("row_pk", flat=True)]


def _label(model: type[models.Model], name: str) -> str:
    try:
        return str(getattr(model._meta.get_field(name), "verbose_name", name))
    except FieldDoesNotExist:
        return name


def _where(model: type[models.Model], pk: str | int) -> str:
    return f"{model._meta.verbose_name} #{pk}"


def _changed_fields(
    records: Iterable[tuple[int, list[str]]],
) -> dict[str, set[str]]:
    changed: dict[str, set[str]] = {}
    for pk, names in records:
        changed.setdefault(str(pk), set()).update(names)
    return changed


def _expected_loans(rows: dict[str, seal.RowState], after: int) -> dict[str, seal.RowState]:
    """Die Ausleihen vom Import, fortgeschrieben mit den Vorgängen seitdem."""
    kinds: dict[str, set[str]] = {}
    events = LoanEvent.objects.filter(pk__in=_later(LoanEvent, after))
    for loan_id, kind in events.values_list("loan_id", "kind"):
        kinds.setdefault(str(loan_id), set()).add(kind)
    ends = {
        str(loan_id): new_end + timedelta(days=1)  # PostgreSQL speichert [von, bis+1)
        for loan_id, new_end in LoanExtension.objects.filter(pk__in=_later(LoanExtension, after))
        .order_by("id")
        .values_list("loan_id", "new_end")
    }
    expected = {}
    for pk, row in rows.items():
        row = dict(row)
        for kind, status in STATUS_AFTER:
            if kind in kinds.get(pk, ()):
                row["status"] = status.value
                break
        if pk in ends:
            row["period"] = [row["period"][0], ends[pk].isoformat()]
        expected[pk] = row
    return expected


def _check_rows(entry: ImportSeal, result: CheckResult) -> None:
    """Änderbare Tabellen: jede Zeile vom Import gegen heute."""
    after, total, explained = entry.chain_seq, 0, 0
    allowed: dict[type[models.Model], dict[str, set[str]]] = {
        Part: _changed_fields(
            PartRecord.objects.filter(pk__in=_later(PartRecord, after)).values_list(
                "part_id", "changed"
            )
        ),
        Component: _changed_fields(
            ComponentRecord.objects.filter(pk__in=_later(ComponentRecord, after)).values_list(
                "component_id", "changed"
            )
        ),
    }
    findings: list[str] = []
    for model in seal.MUTABLE:
        sealed: dict[str, seal.RowState] = entry.snapshot.get(model._meta.label, {}).get("rows", {})
        # Welche Felder verglichen werden, sagen die Zeilen selbst: Nur sie deckt die Prüfsumme ab.
        fields = {name for row in sealed.values() for name in row}
        # Felder, die eine spätere Version entfernt hat, lassen sich nicht mehr vergleichen.
        known = set(seal.fields_of(model))
        if gone := sorted(fields - known):
            result.unchecked.append(
                f"{model._meta.verbose_name}: Felder gibt es nicht mehr: {', '.join(gone)}."
            )
        current = seal.current_rows(model, sorted(fields & known))
        expected = _expected_loans(sealed, after) if model is Loan else sealed
        for pk, before in sealed.items():
            total += 1
            now = current.get(pk)
            if now is None:
                findings.append(f"{_where(model, pk)}: gelöscht.")
                continue
            names = allowed.get(model, {}).get(pk, set())
            compared = [name for name in before if name in known]
            for name in compared:
                if now[name] != expected[pk][name] and DERIVED.get(name, name) not in names:
                    findings.append(
                        f"{_where(model, pk)}: „{_label(model, name)}“ geändert, "
                        "ohne passenden Vorgang."
                    )
            explained += any(now[name] != before[name] for name in compared)
    result.findings.extend(findings)
    if not findings:
        result.confirmed.append(
            f"{total} Zeilen vom Import geprüft, {explained} seitdem mit Vorgang geändert"
        )


def _erased(after: int) -> set[int]:
    """Entleiher, deren Personendaten seit dem Siegel mit Vorgang gelöscht wurden."""
    return set(
        Erasure.objects.filter(pk__in=_later(Erasure, after)).values_list("borrower_id", flat=True)
    )


def _check_contacts(entry: ImportSeal, erased: set[int], result: CheckResult) -> None:
    sealed: dict[str, str] = entry.snapshot.get(BorrowerContact._meta.label, {}).get("rows", {})
    contacts = {str(contact.borrower_id): contact for contact in BorrowerContact.objects.all()}
    salts = {str(pk): salt for pk, salt in SealSalt.objects.values_list("pk", "salt")}
    changed = gone = 0
    for pk, digest in sealed.items():
        where = f"Kontaktdaten zu Entleiher #{pk}"
        contact = contacts.get(pk)
        if contact is None:
            if int(pk) in erased:
                gone += 1
            else:
                result.findings.append(f"{where}: ohne Löschvorgang gelöscht.")
        elif pk not in salts:
            result.findings.append(f"{where}: nicht mehr prüfbar, der Zufallswert fehlt.")
        elif seal.contact_digest(salts[pk], seal.contact_fields(contact)) != digest:
            if contact.updated_at > entry.created_at:
                changed += 1
            else:
                result.findings.append(f"{where}: geändert, ohne passenden Vorgang.")
    if changed:
        result.notes.append(
            f"Kontaktdaten: {changed} seit dem Import geändert (erlaubt, ohne Protokoll)."
        )
    if gone:
        result.notes.append(f"Kontaktdaten: {gone} mit Löschvorgang gelöscht.")


def _check_signatures(entry: ImportSeal, erased: set[int], result: CheckResult) -> None:
    """Unterschriften vom Import: Name und Strichliste passen noch zur Prüfsumme in der Kette."""
    links = ChainLink.objects.filter(table=Signature._meta.label, seq__lte=entry.chain_seq)
    sealed = [int(pk) for pk in links.values_list("row_pk", flat=True)]
    with_erasure = set(
        LoanEvent.objects.filter(
            signature__in=sealed, loan__booking__borrower__in=erased
        ).values_list("signature_id", flat=True)
    )
    for item in Signature.objects.filter(pk__in=sealed).select_related("content").order_by("pk"):
        verdict = item.verify()
        if verdict is False:
            result.findings.append(f"{_where(Signature, item.pk)}: passt nicht zur Prüfsumme.")
        elif verdict is None and item.pk not in with_erasure:
            result.findings.append(f"{_where(Signature, item.pk)}: ohne Löschvorgang gelöscht.")


def _check_tables(entry: ImportSeal, result: CheckResult) -> None:
    """Prüfsummen je Tabelle: Der festgehaltene Stand ist der, der im Siegel steht."""
    tables: dict[str, dict[str, Any]] = entry.content.get("tables", {})
    for model in seal.SEALED:
        label = model._meta.label
        sealed = tables.get(label, {})
        if model in seal.CHAINED:
            count, digest = seal.chained_digest(label, entry.chain_seq)
            message = "Die Kettenglieder passen nicht zum Siegel."
        else:
            rows = entry.snapshot.get(label, {}).get("rows", {})
            count, digest = len(rows), seal.rows_digest(rows)
            message = "Der festgehaltene Stand passt nicht zum Siegel."
        if (sealed.get("rows"), sealed.get("sha256")) != (count, digest):
            result.findings.append(f"{model._meta.verbose_name}: {message}")


def _check_signed(entry: ImportSeal, result: CheckResult) -> None:
    signed = SignedImportSeal.objects.select_related("certificate").filter(seal=entry).first()
    if signed is None:
        result.unchecked.append("Noch nicht signiert; der Stand beim Import ist nicht belegt.")
        return
    pdf = bytes(signed.pdf)
    if signature.sha256(pdf) != signed.sha256:
        result.findings.append("Das signierte PDF wurde in der Datenbank verändert.")
    if not pdf.startswith(bytes(entry.pdf)):
        result.findings.append("Das signierte PDF gehört nicht zu diesem Siegel.")
        return
    check_signature(
        signed,
        pdf,
        result,
        signer_id=signed.actor_id,
        wrong_signer="Das Zertifikat gehört nicht zu der Person, die signiert hat.",
    )


def check() -> CheckResult:
    """Prüft das Siegel und den Altbestand dagegen; ohne Import gibt es nichts zu prüfen."""
    result = CheckResult()
    entry = seal.current()
    if entry is None:
        if Part.objects.filter(legacy_id__isnull=False).exists() or LegacyReport.objects.exists():
            result.notes.append("Altbestand ohne Import-Siegel (Import vor #223).")
        return result
    result.findings.extend(seal.own_problems(entry))
    _check_signed(entry, result)
    _check_tables(entry, result)
    _check_rows(entry, result)
    erased = _erased(entry.chain_seq)
    _check_contacts(entry, erased, result)
    _check_signatures(entry, erased, result)
    return result
