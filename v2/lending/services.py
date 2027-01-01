"""Reservieren, ausgeben, zurücknehmen, stornieren; Entleiher anlegen und pflegen.

`unavailability_by_part()` ist die eine Stelle für die Verfügbarkeitsregel (Parität 13): nicht
ausgesondert, nicht gesperrt, freigegeben, PSA-Prüfung aktuell (oder „keine PSA“), Rückgabe
spätestens am Tag der nächsten Prüfung, keine Überschneidung, nicht noch überfällig draußen.
Listen fragen damit alle Teile gemeinsam ab (#228); `unavailability_reasons()` ist dieselbe Regel
für ein Teil. Die Überschneidung prüft zusätzlich die Datenbank.

Rechte (Rechtetabelle, `accounts.rights`): Verleihvorgänge ab Verleiher; Reservierungen anderer
stornieren erst ab Trainer/Materialwart. Kontaktdaten ändern darf, wer verleihen darf und die
Kontaktdaten dieses Entleihers sehen darf; löschen nur ein Admin oder ein Verwaltungsbefehl.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any

from django.db import IntegrityError, transaction
from django.db.backends.postgresql.psycopg_any import DateRange
from django.utils import timezone

from accounts.models import User
from accounts.rights import Right, require
from inspections.services import next_inspections_due
from inventory.lock_reasons import locked_ids
from inventory.models import EventKind, Part, PartEvent
from inventory.services import record_event
from lending import guided_check
from lending.models import (
    ACTIVE_STATUSES,
    Booking,
    Borrower,
    BorrowerContact,
    Loan,
    LoanEvent,
    LoanEventKind,
    LoanStatus,
    Signature,
    SignatureContent,
)

CONTACT_FIELDS = ("name", "address", "email", "phone")


class LendingError(ValueError):
    """Ein Verleihvorgang verstößt gegen eine Fachregel."""


def today() -> date:
    """Heutiges Datum nach deutscher Zeit (in Tests ersetzbar)."""
    return timezone.localdate()


def period_problem(start: date, end: date) -> str:
    """Warum [start, end] kein Zeitraum zum Suchen oder Reservieren ist; leer = in Ordnung.

    Für Vergangenes sagt `unavailability_by_part` nichts Brauchbares: Ein Teil, das erst danach
    ausgegeben wurde, wäre „frei“, obwohl es unterwegs ist.
    """
    if end < start:
        return "„bis“ liegt vor „von“."
    if start < today():
        return "Der Zeitraum beginnt in der Vergangenheit."
    return ""


def overdue_bookings(on: date) -> int:
    """Zahl der Vorgänge mit ausgeliehenen Teilen, deren letzter Tag vor `on` lag (Zähler im Menü).

    PostgreSQL speichert den Zeitraum als [von, bis+1); „bis < on“ heißt daher „Ende <= on“.
    """
    late = Loan.objects.filter(status=LoanStatus.LENT, period__endswith__lte=on)
    return late.values("booking").distinct().count()


# --- Entleiher ---


@transaction.atomic
def create_borrower(
    name: str,
    *,
    address: str = "",
    email: str = "",
    phone: str = "",
    member_number: str = "",
    user: User | None = None,
    actor: User | None = None,
) -> Borrower:
    """Legt einen Entleiher mit Kontaktdaten an, auch ohne Ausleihe (#125). Kontaktdaten dürfen
    unvollständig sein; eine Mitgliedsnummer verbindet gleich den Ausweis."""
    from lending import members  # vermeidet einen Kreisimport

    require(actor, Right.CREATE_BORROWER)
    with transaction.atomic():
        borrower = Borrower.objects.create(user=user, created_by=actor)
        BorrowerContact.objects.create(
            borrower=borrower, name=name, address=address, email=email, phone=phone
        )
        if member_number.strip():
            members.link(borrower, member_number, actor=actor)
    return borrower


def update_contact(borrower: Borrower, *, actor: User | None, **fields: str) -> BorrowerContact:
    """Ändert oder ergänzt Kontaktdaten (Parität 16)."""
    require(actor, Right.LEND)
    require(actor, Right.VIEW_CONTACTS, borrower)
    unknown = set(fields) - set(CONTACT_FIELDS)
    if unknown:
        raise LendingError(f"Unbekannte Kontaktfelder: {', '.join(sorted(unknown))}")
    contact = BorrowerContact.objects.get(borrower=borrower)
    for key, value in fields.items():
        setattr(contact, key, value)
    contact.updated_at = timezone.now()
    contact.save()
    return contact


def overwrite_contact(borrower: Borrower, *, actor: User | None, **fields: str) -> BorrowerContact:
    """Kontaktdaten bei Reservierung und Ausgabe eingeben oder überschreiben (Parität 14, 16).

    Für Verleiher, die die bisherigen Werte nicht sehen dürfen: Nur ausgefüllte Felder ersetzen
    die gespeicherten, leere bleiben unverändert. Die Daten gelten danach als bestätigt.
    """
    require(actor, Right.LEND)
    unknown = set(fields) - set(CONTACT_FIELDS)
    if unknown:
        raise LendingError(f"Unbekannte Kontaktfelder: {', '.join(sorted(unknown))}")
    given = {key: value.strip() for key, value in fields.items() if value and value.strip()}
    contact = BorrowerContact.objects.select_for_update().get(borrower=borrower)
    if given:
        for key, value in given.items():
            setattr(contact, key, value)
        contact.updated_at = timezone.now()
    contact.confirmed_at = timezone.now()
    contact.save()
    return contact


def confirm_contact(borrower: Borrower, *, actor: User | None) -> BorrowerContact:
    """Nachgefragt: Kontaktdaten unverändert seit `checked_at` (Häkchen bei der Ausgabe)."""
    return overwrite_contact(borrower, actor=actor)


SEARCH_MIN_LENGTH = 3
SEARCH_LIMIT = 10


def search_borrowers(query: str, *, actor: User | None) -> list[Borrower]:
    """Entleiher nach Namen, ab 3 Zeichen, höchstens 10 Treffer (für die Ausgabe).

    Liefert nur Entleiher mit Kontaktdaten; die Oberfläche zeigt Verleihern nur den Namen.
    """
    require(actor, Right.LEND)
    query = query.strip()
    if len(query) < SEARCH_MIN_LENGTH:
        return []
    return list(
        Borrower.objects.filter(contact__name__icontains=query)
        .select_related("contact")
        .order_by("contact__name", "pk")[:SEARCH_LIMIT]
    )


def erase_personal_data(borrower: Borrower, *, actor: User | None) -> None:
    """Löscht Kontaktdaten sowie Name und Strichliste aller Unterschriften zu seinen Ausleihen.

    Trennt auch die Verknüpfung mit seinem Nutzerkonto (#170); das Konto selbst bleibt. Die
    Ausleihhistorie mit den Prüfsummen der Unterschriften bleibt. Aufruf über
    `privacy.services.erase_borrower`, das auch die Scans und Mappen aus dem Notbetrieb löscht.
    """
    require(actor, Right.MANAGE_USERS)
    BorrowerContact.objects.filter(borrower=borrower).delete()
    SignatureContent.objects.filter(signature__events__loan__booking__borrower=borrower).delete()
    Borrower.objects.filter(pk=borrower.pk).update(user=None)
    borrower.user = None


# --- Verfügbarkeit ---


def _period(start: date, end: date) -> DateRange:
    if end < start:
        raise LendingError("Der Zeitraum endet vor seinem Beginn.")
    return DateRange(start, end, bounds="[]")


def unavailability_by_part(
    parts: Iterable[Part], start: date, end: date, *, ignore: Loan | None = None
) -> dict[int, list[str]]:
    """Je Teil (Schlüssel: Teil-ID) die Gründe, warum es im Zeitraum [start, end] nicht verliehen
    werden kann; leere Liste = frei.

    Gleich viele Abfragen für ein Teil und für hunderte (#228). Der Zustand der Teile wird immer
    neu gelesen: Vorgeladene Vorgänge der übergebenen Teile könnten veraltet sein, und beim Buchen
    zählt der Stand unter der Sperre. Die übergebenen Teile bleiben deshalb auch unverändert.
    """
    fresh = Part.objects.prefetch_related("events").in_bulk([part.pk for part in parts])
    if not fresh:
        return {}
    due = next_inspections_due(fresh.values())
    loans = Loan.objects.filter(part__in=list(fresh))
    if ignore is not None:
        loans = loans.exclude(pk=ignore.pk)
    taken = loans.filter(status__in=ACTIVE_STATUSES, period__overlap=_period(start, end))
    overdue = loans.filter(status=LoanStatus.LENT, period__endswith__lte=today())
    taken_ids = set(taken.values_list("part_id", flat=True))
    overdue_ids = set(overdue.values_list("part_id", flat=True))
    return {
        pk: _reasons(part, end, due[pk], taken=pk in taken_ids, overdue=pk in overdue_ids)
        for pk, part in fresh.items()
    }


def unavailability_reasons(
    part: Part, start: date, end: date, *, ignore: Loan | None = None
) -> list[str]:
    """Gründe, warum `part` im Zeitraum [start, end] nicht verliehen werden kann; leer = frei."""
    return unavailability_by_part([part], start, end, ignore=ignore)[part.pk]


def _reasons(part: Part, end: date, due: date | None, *, taken: bool, overdue: bool) -> list[str]:
    """Die Regel selbst, aus fertig geladenen Angaben zu einem Teil."""
    reasons: list[str] = []
    if part.is_retired():
        reasons.append("ist ausgesondert")
    elif part.is_locked():
        reasons.append("ist gesperrt")
    if not part.is_released():
        reasons.append("ist neu und noch nicht freigegeben")
    elif not part.has_no_ppe():
        # Wie im Altsystem: Prüfung gilt noch heute, Rückgabe bis einschließlich Prüfungstag.
        if due is None:
            reasons.append("hat keine gültige PSA-Prüfung")
        elif due < today():
            reasons.append(f"ist seit {due:%d.%m.%Y} zur PSA-Prüfung fällig")
        elif end > due:
            reasons.append(f"muss vor der nächsten PSA-Prüfung am {due:%d.%m.%Y} zurück sein")
    if taken:
        reasons.append("ist im Zeitraum bereits vergeben")
    if overdue:
        reasons.append("ist noch nicht zurückgegeben (überfällig)")
    return reasons


def _check_available(items: Sequence[tuple[Part, Loan | None]], start: date, end: date) -> None:
    errors = [
        f"{part} {', '.join(reasons)}"
        for part, loan in items
        if (reasons := unavailability_reasons(part, start, end, ignore=loan))
    ]
    if errors:
        raise LendingError("; ".join(errors) + ".")


def _lock_parts(parts: Sequence[Part]) -> None:
    """Sperrt die Zeilen der Teile, damit gleichzeitige Buchungen nacheinander prüfen."""
    list(Part.objects.select_for_update().filter(pk__in=[p.pk for p in parts]).order_by("pk"))


# --- Ausgabe und Rückgabe: Pflichtangaben ---


# Grenzen der Unterschrift (Striche aus dem Unterschriftsfeld); schützt vor riesigen Anfragen.
SIGNATURE_MAX_STROKES = 100
SIGNATURE_MAX_POINTS = 5000
SIGNATURE_MAX_COORDINATE = 10000


def _point_ok(point: Any) -> bool:
    return (
        isinstance(point, list | tuple)
        and len(point) == 2
        and all(
            isinstance(v, int | float)
            and not isinstance(v, bool)
            and 0 <= v <= SIGNATURE_MAX_COORDINATE
            for v in point
        )
    )


def _signature(strokes: Any, signer_name: str) -> Signature:
    if not signer_name.strip():
        raise LendingError("Name der unterschreibenden Person fehlt.")
    valid = (
        isinstance(strokes, list)
        and 0 < len(strokes) <= SIGNATURE_MAX_STROKES
        and all(isinstance(stroke, list) and stroke for stroke in strokes)
        and sum(len(stroke) for stroke in strokes) <= SIGNATURE_MAX_POINTS
        and all(_point_ok(point) for stroke in strokes for point in stroke)
    )
    if not valid:
        raise LendingError("Unterschrift fehlt oder ist ungültig.")
    return Signature.record(strokes, signer_name.strip())


def _check_quick_check(
    parts: Sequence[Part], quick_check: bool, answers: guided_check.Answers | None
) -> guided_check.Check:
    """Kurzkontrolle vor der Ausgabe: jeder Punkt in Ordnung (#230), sonst das Häkchen."""
    check = guided_check.for_parts(parts, answers)
    if check.unguided and not quick_check:
        raise LendingError("Bitte die Kurzkontrolle bestätigen.")
    for block in check.blocks:
        if block.findings:
            raise LendingError(
                f"Kurzkontrolle {block.version.label}: als {block.findings} beantwortet. Bitte das "
                "Teil sperren; die übrigen gehen danach ohne es raus."
            )
    if problem := check.problem():
        raise LendingError(problem)
    return check


def _check_checkout(
    borrower: Borrower,
    parts: Sequence[Part],
    *,
    quick_check: bool,
    answers: guided_check.Answers | None,
    gal_provided: bool,
) -> guided_check.Check:
    """Pflichtangaben der Ausgabe wie im Altsystem; gibt die Kurzkontrolle zum Festhalten zurück."""
    check = _check_quick_check(parts, quick_check, answers)
    if not gal_provided:
        raise LendingError("Bitte „GAL bereitgestellt“ bestätigen.")
    contact = BorrowerContact.objects.filter(borrower=borrower).first()
    if contact is None:
        raise LendingError("Für die Ausgabe fehlen die Kontaktdaten des Entleihers.")
    if not contact.address.strip():
        raise LendingError("Für die Ausgabe ist die Adresse des Entleihers nötig.")
    if not (contact.email.strip() or contact.phone.strip()):
        raise LendingError("Für die Ausgabe ist E-Mail oder Telefon des Entleihers nötig.")
    missing = [str(part) for part in parts if not part.documents.exists()]
    if missing:
        raise LendingError(f"Für {', '.join(missing)} ist keine GAL hinterlegt.")
    return check


def _transition(loan: Loan, old: LoanStatus, new: LoanStatus) -> None:
    """Wechselt den Status nur, wenn er noch `old` ist (sicher bei gleichzeitigen Zugriffen)."""
    if Loan.objects.filter(pk=loan.pk, status=old).update(status=new) != 1:
        raise LendingError(f"{loan} ist nicht mehr „{old.label}“.")
    loan.status = new


def _require_status(loans: Sequence[Loan], status: LoanStatus) -> None:
    if not loans:
        raise LendingError("Keine Ausleihe ausgewählt.")
    wrong = [str(loan) for loan in loans if loan.status != status]
    if wrong:
        raise LendingError(f"Nicht „{status.label}“: {', '.join(wrong)}.")


# --- Vorgänge ---


def _book(
    borrower: Borrower,
    parts: Sequence[Part],
    start: date,
    end: date,
    *,
    actor: User | None,
    status: LoanStatus,
) -> Booking:
    period = _period(start, end)
    if not parts:
        raise LendingError("Keine Teile ausgewählt.")
    if len({part.pk for part in parts}) != len(parts):
        raise LendingError("Ein Teil ist mehrfach im selben Vorgang.")
    _lock_parts(parts)
    _check_available([(part, None) for part in parts], start, end)
    booking = Booking.objects.create(borrower=borrower, created_by=actor)
    for part in parts:
        try:
            with transaction.atomic():
                Loan.objects.create(booking=booking, part=part, period=period, status=status)
        except IntegrityError as error:
            raise LendingError(f"{part} ist im Zeitraum bereits vergeben.") from error
    return booking


@transaction.atomic
def reserve(
    borrower: Borrower, parts: Sequence[Part], start: date, end: date, *, actor: User | None
) -> Booking:
    """Reserviert Teile für [start, end] (Parität 12)."""
    require(actor, Right.LEND)
    return _book(borrower, parts, start, end, actor=actor, status=LoanStatus.RESERVED)


def _checked_out_events(
    loans: Sequence[Loan],
    borrower: Borrower,
    *,
    actor: User | None,
    check: guided_check.Check,
    gal_provided: bool,
    signature: Any,
    signer_name: str,
) -> None:
    signed = _signature(signature, signer_name)
    self_issued = actor is not None and borrower.user_id == actor.pk
    for loan in loans:
        event = LoanEvent.objects.create(
            loan=loan,
            kind=LoanEventKind.CHECKED_OUT,
            actor=actor,
            quick_check=True,  # geprüft in `_check_quick_check`, mit Häkchen oder Punkten
            gal_provided=gal_provided,
            self_issued=self_issued,
            signature=signed,
        )
        guided_check.record(event, check)


@transaction.atomic
def lend(
    borrower: Borrower,
    parts: Sequence[Part],
    start: date,
    end: date,
    *,
    actor: User | None,
    quick_check: bool,
    gal_provided: bool,
    signature: Any,
    signer_name: str,
    answers: guided_check.Answers | None = None,
) -> Booking:
    """Gibt Teile direkt aus, ohne vorherige Reservierung (Parität 12, 14).

    `answers` sind die Antworten der geführten Kurzkontrolle (#230). Gibt es für ein Teil Punkte,
    reicht `quick_check` nicht.
    """
    require(actor, Right.LEND)
    check = _check_checkout(
        borrower, parts, quick_check=quick_check, answers=answers, gal_provided=gal_provided
    )
    booking = _book(borrower, parts, start, end, actor=actor, status=LoanStatus.LENT)
    _checked_out_events(
        list(booking.loans.all()),
        borrower,
        actor=actor,
        check=check,
        gal_provided=gal_provided,
        signature=signature,
        signer_name=signer_name,
    )
    return booking


@transaction.atomic
def check_out(
    loans: Sequence[Loan],
    *,
    actor: User | None,
    quick_check: bool,
    gal_provided: bool,
    signature: Any,
    signer_name: str,
    answers: guided_check.Answers | None = None,
) -> None:
    """Wandelt Reservierungen in Ausleihen um, mit denselben Prüfungen (Parität 15)."""
    require(actor, Right.LEND)
    _require_status(loans, LoanStatus.RESERVED)
    borrowers = {loan.booking.borrower_id for loan in loans}
    if len(borrowers) != 1:
        raise LendingError("Eine Ausgabe gilt immer für genau einen Entleiher.")
    borrower = loans[0].booking.borrower
    parts = [loan.part for loan in loans]
    check = _check_checkout(
        borrower, parts, quick_check=quick_check, answers=answers, gal_provided=gal_provided
    )
    _lock_parts(parts)
    for loan in loans:
        _check_available([(loan.part, loan)], loan.start, loan.end)
    for loan in loans:
        _transition(loan, LoanStatus.RESERVED, LoanStatus.LENT)
    _checked_out_events(
        loans,
        borrower,
        actor=actor,
        check=check,
        gal_provided=gal_provided,
        signature=signature,
        signer_name=signer_name,
    )


def _check_return(
    parts: Sequence[Part],
    quick_check: bool,
    answers: guided_check.Answers | None,
    held: Mapping[int, str],
) -> guided_check.Check:
    """Kurzkontrolle bei der Rückgabe (#230): „beschädigt“ und „unsicher“ nur mit gesperrtem Teil.

    Sonst ginge der Befund still verloren, und das Teil bliebe verleihbar. `held`: gesperrte Teile
    mit dem Kommentar der neuen Sperre.
    """
    check = guided_check.for_parts(parts, answers)
    if check.unguided and not quick_check:
        raise LendingError("Bitte die Kurzprüfung bestätigen.")
    if problem := check.problem():
        raise LendingError(problem)
    for block in check.blocks:
        if block.findings and not any(part.pk in held for part in block.parts):
            raise LendingError(
                f"Kurzkontrolle {block.version.label}: als {block.findings} beantwortet, aber kein "
                "zurückgegebenes Teil dieser Art wird gesperrt. Bitte das Teil ankreuzen und "
                "dazuschreiben, was ist."
            )
    return check


@transaction.atomic
def return_loans(
    loans: Sequence[Loan],
    *,
    actor: User | None,
    quick_check: bool,
    signature: Any,
    signer_name: str,
    comment: str = "",
    lock_comment: str | None = None,
    locks: Mapping[int, str] | None = None,
    answers: guided_check.Answers | None = None,
) -> list[PartEvent]:
    """Nimmt Teile zurück; mit `lock_comment` wird das Teil zugleich gesperrt (Parität 17).

    `lock_comment` sperrt alle Teile mit demselben Kommentar. `locks` sperrt nur die genannten
    Ausleihen (Schlüssel: Ausleihe), jede mit ihrem eigenen. Gibt die neuen Sperren zurück; ein
    schon gesperrtes Teil behält seine. `answers` sind die Antworten der geführten Kurzkontrolle
    (#230), nötig für die Arten der zurückgegebenen Teile.
    """
    require(actor, Right.LEND)
    if lock_comment is not None:
        locks = {loan.pk: lock_comment for loan in loans}
    locks = locks or {}
    if locks:
        require(actor, Right.LOCK)
        if not all(text.strip() for text in locks.values()):
            raise LendingError("Bitte den Grund der Sperre angeben.")
    _require_status(loans, LoanStatus.LENT)
    # Schon gesperrte Teile sind nicht verleihbar: Ihr Befund geht nicht verloren.
    held = dict.fromkeys(locked_ids(loan.part for loan in loans), "")
    held |= {loan.part_id: locks[loan.pk] for loan in loans if loan.pk in locks}
    check = _check_return([loan.part for loan in loans], quick_check, answers, held)
    signed = _signature(signature, signer_name)
    locked = []
    for loan in loans:
        _transition(loan, LoanStatus.LENT, LoanStatus.RETURNED)
        event = LoanEvent.objects.create(
            loan=loan,
            kind=LoanEventKind.RETURNED,
            actor=actor,
            quick_check=True,  # geprüft in `_check_return`, mit Häkchen oder Punkten
            comment=comment,
            signature=signed,
        )
        guided_check.record(event, check, held=held)
        if loan.pk in locks and not loan.part.is_locked():
            locked.append(
                record_event(loan.part, EventKind.LOCKED, actor=actor, comment=locks[loan.pk])
            )
    return locked


@transaction.atomic
def cancel(loans: Sequence[Loan], *, actor: User | None, comment: str = "") -> None:
    """Storniert Reservierungen; der Zeitraum wird wieder frei.

    Verleiher stornieren nur selbst angelegte Reservierungen, ab Trainer/Materialwart alle.
    """
    require(actor, Right.LEND)
    for loan in loans:
        require(actor, Right.CHANGE_OTHERS_RESERVATIONS, loan.booking)
    _require_status(loans, LoanStatus.RESERVED)
    for loan in loans:
        _transition(loan, LoanStatus.RESERVED, LoanStatus.CANCELLED)
        LoanEvent.objects.create(
            loan=loan, kind=LoanEventKind.CANCELLED, actor=actor, comment=comment
        )
