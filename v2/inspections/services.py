"""Prüfungsrunde: beginnen, Ergebnisse erfassen und korrigieren, abschließen, signieren.

Ablauf (Parität 7):

1. `start_round` – nur mit gültiger Sachkunde und der Rolle PSA-Sachkundig.
2. `record_result` je Teil; `correct_result` legt bei Korrekturen ein neues Ergebnis mit Verweis
   auf das alte an. `add_photo` und `remove_photo` pflegen die Fotos zum Kommentar (#219).
   Gelten für das Teil Prüfpunkte (`checkpoints`, #235), gehört zu jedem Ergebnis je Punkt eine
   Antwort.
3. `close_round` friert den Inhalt samt Fotos ein, hält seine SHA-256-Prüfsumme fest und erzeugt
   das Prüfprotokoll als PDF (`protocol`, #38).
4. `sign_round` nimmt das mit dem YubiKey signierte Protokoll an (`signature`: Prüfung gegen
   Zertifikatsliste und Sachkunde, Zeitstempel) und wirkt auf die Teile, alles in einer
   Transaktion. Altbestand übernimmt `adopt_legacy_round` statt einer Signatur.

`cancel_round` bricht eine noch nicht signierte Runde ab; sie wirkt dann nie, ihre Fotos werden
gelöscht. `erase_photo` löscht die Bilddatei eines Befundfotos mit Grund, z. B. wenn eine Person
zu sehen ist; Eintrag und Prüfsumme bleiben.
`next_inspection_due` liefert „nächste Prüfung“ eines Teils aus der letzten wirksamen Prüfung,
`next_inspections_due` dasselbe für viele Teile auf einmal (#228); anders lässt sie sich nicht
setzen (Parität 3).
"""

import calendar
import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime

from django.db import transaction
from django.db.models import F, OuterRef, QuerySet, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import User
from accounts.rights import Right, require
from core import chain, images, photo_files
from core.photo_files import MAX_PHOTOS, FileState
from inspections import checkpoints, photos, protocol, signature
from inspections.checkpoints import Answer, CheckPointError
from inspections.models import (
    EFFECTIVE_KINDS,
    OUTCOMES_WITH_COMMENT,
    InspectionResult,
    InspectionRound,
    Outcome,
    ResultCheck,
    ResultPhoto,
    ResultPhotoErasure,
    RoundEvent,
    RoundEventKind,
    RoundPart,
    RoundPhoto,
    RoundProtocol,
    RoundState,
    SignatureRejection,
    SignedProtocol,
    SkippedEffect,
)
from inspections.signature import SignatureError
from inventory.models import Component, EventKind, Part, normalize_ei
from inventory.services import record_event


class InspectionError(ValueError):
    """Ein Prüfvorgang verstößt gegen eine Fachregel."""


# --- Hilfen ---


def add_months(day: date, months: int) -> date:
    """Datum plus Monate; am Monatsende auf den letzten Tag gekürzt (wie im Altsystem)."""
    index = day.month - 1 + months
    year, month = day.year + index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def suggest_next_due(months: int = 12, *, start: date | None = None) -> date:
    """Vorschlag für „nächste Prüfung“: Schnellwahl +6 Monate oder +1 Jahr (Parität 3)."""
    return add_months(start or timezone.localdate(), months)


def _lock(round_: InspectionRound) -> InspectionRound:
    """Sperrt die Zeile der Runde, damit Vorgänge an ihr nacheinander geprüft werden."""
    return InspectionRound.objects.select_for_update().get(pk=round_.pk)


def _require_inspector(round_: InspectionRound, actor: User | None) -> None:
    """Nur die sachkundige Person der Runde handelt in ihr, und nur mit gültiger Sachkunde."""
    if round_.inspector_id is None:
        if actor is not None:
            raise InspectionError(f"{round_} ist eine Übernahme aus dem Altsystem.")
        return
    if actor is None or actor.pk != round_.inspector_id:
        raise InspectionError(f"In {round_} handelt nur {round_.inspector_display}.")
    require(actor, Right.INSPECT)


def _require_state(round_: InspectionRound, *allowed: RoundState) -> None:
    state = round_.state()
    if state not in allowed:
        raise InspectionError(f"{round_} ist {state.label}.")


def _validate(
    part: Part,
    outcome: str,
    comment: str,
    next_due: date | None,
    *,
    actor: User | None,
    performed_on: date | None = None,
) -> Outcome:
    try:
        result = Outcome(outcome)
    except ValueError as error:
        raise InspectionError(f"Unbekanntes Ergebnis: {outcome!r}") from error
    if part.is_retired():
        raise InspectionError(f"{part} ist ausgesondert.")
    if result in OUTCOMES_WITH_COMMENT and not comment.strip():
        raise InspectionError(f"„{result.label}“ braucht einen Kommentar.")
    # Fachregel (#165, Felix, 20.12.2026): Wer ein gesperrtes Teil für in Ordnung erklärt, sagt
    # warum. Nicht bei Übernahmen aus dem Altsystem (ohne Konto) und Papierprotokollen (#80).
    regular = actor is not None and performed_on is None
    if result == Outcome.PASSED and regular and not comment.strip() and part.is_locked():
        raise InspectionError(
            f"{part} ist gesperrt. Bitte im Kommentar angeben, warum das Teil wieder benutzt "
            "werden darf."
        )
    if result == Outcome.PASSED and next_due is None:
        raise InspectionError("„in Ordnung“ braucht das Datum der nächsten Prüfung.")
    if result == Outcome.RETIRE and next_due is not None:
        raise InspectionError("Ein ausgesondertes Teil hat keine nächste Prüfung.")
    # Bei der Übernahme aus dem Altsystem darf die nächste Prüfung schon verstrichen sein.
    if next_due is not None and actor is not None:
        # Nacherfasst (#80): Maßstab ist das Prüfdatum vom Papier, nicht heute.
        if performed_on is not None and next_due <= performed_on:
            raise InspectionError("Die nächste Prüfung muss nach dem Prüfdatum liegen.")
        if performed_on is None and next_due <= timezone.localdate():
            raise InspectionError("Die nächste Prüfung muss in der Zukunft liegen.")
    return result


def _lock_part(part: Part) -> None:
    """Sperrt die Zeile des Teils, bevor ein Ergebnis geprüft wird (#165).

    Eine gleichzeitige Sperre liegt dann vor oder nach der Prüfung, nie dazwischen.
    Reihenfolge wie beim Signieren: erst die Runde, dann das Teil.
    """
    Part.objects.select_for_update().get(pk=part.pk)


def _performed_on(round_: InspectionRound) -> date | None:
    return timezone.localtime(round_.performed_at).date() if round_.performed_at else None


# --- Runde und Ergebnisse ---


def start_round(
    *,
    actor: User | None,
    inspector_name: str = "",
    legacy_report_id: int | None = None,
    at: datetime | None = None,
) -> InspectionRound:
    """Beginnt eine Prüfungsrunde. Ohne `actor` nur zur Übernahme aus dem Altsystem."""
    if actor is None:
        if not inspector_name.strip():
            raise InspectionError("Bei der Übernahme fehlt der Name der sachkundigen Person.")
        return InspectionRound.objects.create(
            inspector_name=inspector_name.strip(),
            legacy_report_id=legacy_report_id,
            started_at=at or timezone.now(),
        )
    require(actor, Right.INSPECT)
    if legacy_report_id is not None:
        raise InspectionError("Ein Prüfbericht des Altsystems wird nur übernommen.")
    with transaction.atomic():
        # Je Sachkundigem eine offene Runde; die Sperre reiht gleichzeitige Starts ein.
        User.objects.select_for_update().filter(pk=actor.pk).first()
        if open_round(actor) is not None:
            raise InspectionError(
                "Es gibt bereits eine offene Prüfungsrunde; bitte abschließen oder abbrechen."
            )
        return InspectionRound.objects.create(inspector=actor, started_at=at or timezone.now())


def start_backfill_round(*, actor: User, performed_at: datetime) -> InspectionRound:
    """Runde für ein nacherfasstes Prüfprotokoll aus dem Notbetrieb (#80).

    Wer nacherfasst, handelt in der Runde und signiert sie; sie wirkt ab `performed_at`, dem Tag
    vom Papier. Sie wird in derselben Transaktion gefüllt und abgeschlossen
    (`emergency.backfill.capture_inspection_form`), daher ohne die Regel „eine offene Runde“.
    """
    require(actor, Right.INSPECT)
    return InspectionRound.objects.create(inspector=actor, performed_at=performed_at)


def open_round(actor: User) -> InspectionRound | None:
    """Die offene Runde der sachkundigen Person (ohne Abschluss, Signatur oder Abbruch)."""
    return (
        InspectionRound.objects.filter(inspector=actor, events__isnull=True)
        .order_by("-started_at", "-id")
        .first()
    )


def unsigned_rounds(actor: User) -> QuerySet[InspectionRound]:
    """Eigene abgeschlossene Runden, die noch auf die Signatur warten; neueste zuerst."""
    return (
        InspectionRound.objects.filter(inspector=actor, events__kind=RoundEventKind.CLOSED)
        .exclude(events__kind__in=[RoundEventKind.SIGNED, RoundEventKind.CANCELLED])
        .order_by("-started_at")
    )


# --- Prüfmodus: Teile sammeln (Parität 7) ---


def find_part(ei: str) -> Part:
    """Teil zur EI (ohne Groß-/Kleinschreibung und Leerzeichen); wie das Ziel des QR-Codes."""
    component = Component.objects.select_related("part").filter(ei_key=normalize_ei(ei)).first()
    if component is None:
        raise InspectionError(f"EI „{ei.strip()}“ ist unbekannt.")
    if component.part.is_retired():
        raise InspectionError(f"{component.part} ist ausgesondert.")
    return component.part


@transaction.atomic
def collect(round_: InspectionRound, part: Part, *, actor: User | None) -> RoundPart:
    """Setzt ein Teil auf die Liste der offenen Runde; doppelt gescannt bleibt es einmal."""
    round_ = _lock(round_)
    _require_inspector(round_, actor)
    _require_state(round_, RoundState.OPEN)
    if part.is_retired():
        raise InspectionError(f"{part} ist ausgesondert.")
    entry, _ = RoundPart.objects.get_or_create(round=round_, part=part)
    return entry


@transaction.atomic
def collect_all(parts: Iterable[Part], *, actor: User) -> int:
    """Legt mehrere Teile in die offene Runde der Person, alle oder keins; sonst beginnt eine neue.

    Gibt zurück, wie viele neu dazukamen.
    """
    round_ = open_round(actor) or start_round(actor=actor)
    before = round_.collected.count()
    for part in parts:
        collect(round_, part, actor=actor)
    return round_.collected.count() - before


def collect_by_ei(round_: InspectionRound, ei: str, *, actor: User | None) -> Part:
    part = find_part(ei)
    collect(round_, part, actor=actor)
    return part


@transaction.atomic
def drop(round_: InspectionRound, part: Part, *, actor: User | None) -> None:
    """Nimmt ein falsch gescanntes Teil wieder von der Liste, solange es kein Ergebnis hat."""
    round_ = _lock(round_)
    _require_inspector(round_, actor)
    _require_state(round_, RoundState.OPEN)
    if round_.results.filter(part=part).exists():
        raise InspectionError(f"{part} hat schon ein Ergebnis; bitte das Ergebnis ändern.")
    photo_files.discard(RoundPhoto.objects.filter(entry__round=round_, entry__part=part))
    RoundPart.objects.filter(round=round_, part=part).delete()


def pending_parts(round_: InspectionRound) -> list[Part]:
    """Teile auf der Liste, die noch kein Ergebnis haben, in der Reihenfolge des Scans."""
    done = round_.results.values("part_id")
    return [
        entry.part for entry in round_.collected.exclude(part_id__in=done).select_related("part")
    ]


def collected(round_: InspectionRound) -> list[tuple[Part, InspectionResult | None]]:
    """Alle Teile der Runde in der Reihenfolge des Scans, je mit ihrem geltenden Ergebnis (#287)."""
    results = {result.part_id: result for result in round_.current_results()}
    entries = round_.collected.select_related("part").prefetch_related(
        "part__components", "part__events"
    )
    return [(entry.part, results.get(entry.part_id)) for entry in entries]


# --- Fotos zum Kommentar (#219) ---


@transaction.atomic
def add_photo(
    round_: InspectionRound, part: Part, content: bytes, filename: str, *, actor: User | None
) -> RoundPhoto:
    """Foto zum Kommentar eines Teils, freiwillig und nur in der offenen Runde.

    Den Kommentar ersetzt es nie (`_validate`). `filename` dient nur der Fehlermeldung.
    """
    round_ = _lock(round_)
    _require_inspector(round_, actor)
    _require_state(round_, RoundState.OPEN)
    entry = RoundPart.objects.filter(round=round_, part=part).first()
    if entry is None:
        raise InspectionError(f"{part} steht nicht auf der Liste der Runde.")
    try:
        prepared = images.prepare(content, filename)
    except images.ImageError as error:
        raise InspectionError(str(error)) from error
    if (photo := photos.known(entry, prepared)) is not None:
        return photo
    if entry.photos.count() >= MAX_PHOTOS:
        raise InspectionError(f"{part}: höchstens {MAX_PHOTOS} Fotos je Teil.")
    return photos.store(entry, prepared)


@transaction.atomic
def remove_photo(round_: InspectionRound, photo: RoundPhoto, *, actor: User | None) -> None:
    """Entfernt ein Foto samt Datei, solange die Runde offen ist."""
    round_ = _lock(round_)
    _require_inspector(round_, actor)
    _require_state(round_, RoundState.OPEN)
    if photo.entry.round_id != round_.pk:
        raise InspectionError(f"Das Foto gehört nicht zu {round_}.")
    photo_files.discard([photo])


@transaction.atomic
def erase_photo(photo: ResultPhoto, reason: str, *, actor: User | None) -> ResultPhotoErasure:
    """Löscht die Bilddatei eines festgehaltenen Befundfotos (#219, Felix, 27.12.2026).

    Für Admin und PSA-Sachkundige, etwa wenn eine Person zu sehen ist. Eintrag und Prüfsummen
    bleiben, die Signatur gilt weiter; der Prüfknopf nennt die Löschung mit Grund.
    """
    require(actor, Right.ERASE_PHOTO_FILE)
    if not reason.strip():
        raise InspectionError("Das Löschen eines Befundfotos braucht einen Grund.")
    photo = ResultPhoto.objects.select_for_update().get(pk=photo.pk)
    if photos.erasure_of(photo) is not None:
        raise InspectionError("Das Befundfoto ist schon gelöscht.")
    return photos.erase(photo, reason.strip(), actor=actor)


# --- Ergebnisse mit Prüfpunkten (#235) ---


def _checks(
    round_: InspectionRound, part: Part, answers: Mapping[str, Answer]
) -> list[ResultCheck]:
    """Die geprüften Antworten zu den Prüfpunkten; leer, wenn für das Teil keine gelten.

    Übernahmen aus dem Altsystem und Papierprotokolle (#80) haben keine Prüfpunkte. Das
    Gesamtergebnis bleibt davon unberührt; es setzt immer der Mensch.
    """
    if round_.inspector_id is None or round_.performed_at is not None:
        return []
    try:
        return checkpoints.resolve(part, answers)
    except CheckPointError as error:
        raise InspectionError(str(error)) from error


def _store_checks(result: InspectionResult, checks: list[ResultCheck]) -> None:
    for check in checks:
        check.result = result
        check.save()


@transaction.atomic
def set_result(
    round_: InspectionRound,
    part: Part,
    outcome: str,
    *,
    actor: User | None,
    comment: str = "",
    next_due: date | None = None,
    answers: Mapping[str, Answer] | None = None,
) -> InspectionResult:
    """Ergebnis im Prüfmodus: erstmals erfassen oder, falls schon vorhanden, korrigieren."""
    current = round_.current_results().filter(part=part).first()
    if current is None:
        return record_result(
            round_,
            part,
            outcome,
            actor=actor,
            comment=comment,
            next_due=next_due,
            answers=answers,
        )
    return correct_result(
        current, outcome, actor=actor, comment=comment, next_due=next_due, answers=answers
    )


@transaction.atomic
def record_result(
    round_: InspectionRound,
    part: Part,
    outcome: str,
    *,
    actor: User | None,
    comment: str = "",
    next_due: date | None = None,
    answers: Mapping[str, Answer] | None = None,
) -> InspectionResult:
    """Erfasst das Ergebnis für ein Teil. Ein Teil steht höchstens einmal in einer Runde."""
    round_ = _lock(round_)
    _require_inspector(round_, actor)
    _require_state(round_, RoundState.OPEN)
    if round_.results.filter(part=part).exists():
        raise InspectionError(
            f"{part} ist in {round_} bereits erfasst; Änderungen sind Korrekturen."
        )
    _lock_part(part)
    checked = _validate(
        part, outcome, comment, next_due, actor=actor, performed_on=_performed_on(round_)
    )
    checks = _checks(round_, part, answers or {})
    RoundPart.objects.get_or_create(round=round_, part=part)
    result = InspectionResult.objects.create(
        round=round_,
        part=part,
        outcome=checked,
        comment=comment.strip(),
        next_due=next_due,
        recorded_by=actor,
    )
    _store_checks(result, checks)
    return result


@transaction.atomic
def correct_result(
    previous: InspectionResult,
    outcome: str,
    *,
    actor: User | None,
    comment: str = "",
    next_due: date | None = None,
    round_: InspectionRound | None = None,
    answers: Mapping[str, Answer] | None = None,
) -> InspectionResult:
    """Korrigiert ein Ergebnis durch ein neues mit Verweis auf das alte.

    Ist die Runde noch offen, kommt die Korrektur in dieselbe Runde. Ist sie signiert oder
    übernommen, gehört die Korrektur in eine neue, offene Runde (`round_`) und wirkt erst mit
    deren Signatur. Abgeschlossene, noch nicht signierte Runden werden nicht korrigiert, sondern
    abgebrochen und neu erfasst.
    """
    if InspectionResult.objects.filter(corrects=previous).exists():
        raise InspectionError("Dieses Ergebnis ist bereits korrigiert; bitte die Korrektur ändern.")
    original_state = previous.round.state()
    if original_state == RoundState.OPEN:
        if round_ is not None and round_.pk != previous.round_id:
            raise InspectionError("Ergebnisse einer offenen Runde werden in ihr korrigiert.")
        target = previous.round
    elif original_state in (RoundState.SIGNED, RoundState.LEGACY):
        if round_ is None:
            raise InspectionError("Die Korrektur einer signierten Prüfung braucht eine neue Runde.")
        target = round_
    else:
        raise InspectionError(f"{previous.round} ist {original_state.label}.")

    target = _lock(target)
    _require_inspector(target, actor)
    _require_state(target, RoundState.OPEN)
    if target.pk != previous.round_id and target.results.filter(part=previous.part).exists():
        raise InspectionError(f"{previous.part} ist in {target} bereits erfasst.")
    _lock_part(previous.part)
    checked = _validate(
        previous.part, outcome, comment, next_due, actor=actor, performed_on=_performed_on(target)
    )
    checks = _checks(target, previous.part, answers or {})
    RoundPart.objects.get_or_create(round=target, part=previous.part)
    result = InspectionResult.objects.create(
        round=target,
        part=previous.part,
        outcome=checked,
        comment=comment.strip(),
        next_due=next_due,
        corrects=previous,
        recorded_by=actor,
    )
    _store_checks(result, checks)
    return result


# --- Abschluss, Signatur, Abbruch ---


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


# Format der Prüfsumme ohne Befundfotos (#166); steht als `psagent-format` im Prüfprotokoll.
CONTENT_FORMAT = protocol.CONTENT_FORMAT


def _photo_content(result: InspectionResult) -> list[dict[str, object]]:
    return [
        {
            "id": photo.pk,
            "sha256": photo.sha256,
            "thumbnail_sha256": photo.thumbnail_sha256,
            "uploaded_at": _utc(photo.uploaded_at),
        }
        for photo in result.photos.all()
    ]


def _check_content(result: InspectionResult) -> list[dict[str, object]]:
    return [
        {
            "id": check.pk,
            "source": check.source_id,
            "position": check.position,
            "text": check.text,
            "state": check.state,
            "comment": check.comment,
        }
        for check in result.checks.all()
    ]


def round_content(round_: InspectionRound) -> bytes:
    """Kanonischer Inhalt der Runde als JSON (UTF-8, Schlüssel sortiert, ohne Leerraum).

    Grundlage der Prüfsumme beim Abschluss, im signierten Protokoll und für den Prüfknopf.
    Format 2 (#166): nur Spalten von Runde und Ergebnissen, die nur angehängt und nie geändert
    werden. Teilname, EI und Name des Prüfers stehen im Text des signierten Protokolls; im
    Bestand ändern sie sich (Umbenennen, EI-Korrektur), deshalb gehören sie nicht hierher.
    Format 3 (#219): dazu je Ergebnis die Prüfsummen der Befundfotos. Es gilt nur für Runden mit
    Fotos; ohne Fotos bleibt der Inhalt Byte für Byte bei Format 2, damit ältere Berichte weiter
    nachrechenbar sind.
    Format 4 (#235): dazu je Ergebnis die Antworten zu den Prüfpunkten mit ihrem Wortlaut, Fotos wie
    bei Format 3, auch wenn es keine gibt. Es gilt nur für Runden mit Antworten; ohne sie bleibt es
    bei Format 2 oder 3. Weitere Änderungen brauchen ein neues Format (`protocol`).
    """
    content_format = protocol.content_format(round_)
    with_checks = content_format == protocol.CHECK_CONTENT_FORMAT
    with_photos = with_checks or content_format == protocol.PHOTO_CONTENT_FORMAT
    results = [
        {
            "id": result.pk,
            "part": result.part_id,
            "outcome": result.outcome,
            "comment": result.comment,
            "next_due": result.next_due.isoformat() if result.next_due else None,
            "corrects": result.corrects_id,
            "recorded_at": _utc(result.recorded_at),
            "recorded_by": result.recorded_by_id,
            **({"photos": _photo_content(result)} if with_photos else {}),
            **({"checks": _check_content(result)} if with_checks else {}),
        }
        for result in round_.current_results().prefetch_related("photos", "checks")
    ]
    content = {
        "format": content_format,
        "round": round_.pk,
        "inspector": round_.inspector_id,
        # Nur bei Übernahmen aus dem Altsystem gesetzt (ohne Konto); die Spalte ändert sich nie.
        "inspector_name": round_.inspector_name,
        "started_at": _utc(round_.started_at),
        "performed_at": _utc(round_.performed_at) if round_.performed_at else None,
        "legacy_report_id": round_.legacy_report_id,
        "results": results,
    }
    return json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def content_sha256(round_: InspectionRound) -> str:
    return hashlib.sha256(round_content(round_)).hexdigest()


@transaction.atomic
def close_round(round_: InspectionRound, *, actor: User | None, note: str = "") -> RoundEvent:
    """Schließt die Runde ab: danach keine Ergebnisse oder Korrekturen mehr in ihr."""
    round_ = _lock(round_)
    _require_inspector(round_, actor)
    _require_state(round_, RoundState.OPEN)
    if not round_.results.exists():
        raise InspectionError(f"{round_} enthält keine Ergebnisse.")
    if pending := pending_parts(round_):
        raise InspectionError(
            f"{len(pending)} Teil(e) ohne Ergebnis: bitte erfassen oder von der Liste nehmen."
        )
    photos.freeze(round_)
    digest = content_sha256(round_)
    event = RoundEvent.objects.create(
        round=round_, kind=RoundEventKind.CLOSED, actor=actor, content_sha256=digest
    )
    if round_.inspector_id is not None:
        _create_protocol(round_, closed_at=event.at, content_sha256=digest, note=note)
    return event


def _create_protocol(
    round_: InspectionRound, *, closed_at: datetime, content_sha256: str, note: str = ""
) -> RoundProtocol:
    """Prüfprotokoll zum Signieren, mit dem Kettenkopf nach dem Abschluss (#38).

    Übernahmen aus dem Altsystem (ohne Konto) werden nie signiert und bekommen keins.
    """
    head = chain.head()
    assert head is not None  # noqa: S101 – der Abschluss eben ist selbst ein Glied
    pdf = protocol.render(
        round_, head=head, closed_at=closed_at, content_sha256=content_sha256, note=note
    )
    return RoundProtocol.objects.create(
        round=round_,
        pdf=pdf,
        sha256=protocol.sha256(pdf),
        content_sha256=content_sha256,
        chain_seq=head.seq,
        chain_hash=head.hash,
    )


def _verify_photos(round_: InspectionRound) -> None:
    """Signiert wird nur, wenn die Bilddateien noch die vom Abschluss sind (#219)."""
    for photo in photos.of_round(round_):
        state = photo_files.file_state(photo)
        if state != FileState.INTACT and photos.erasure_of(photo) is None:
            raise InspectionError(
                f"{photo} von {round_}: Bilddatei {state.label}. Bitte abbrechen und neu erfassen."
            )


def _verify_unchanged(round_: InspectionRound) -> None:
    closed = round_.events.get(kind=RoundEventKind.CLOSED)
    if content_sha256(round_) == closed.content_sha256:
        _verify_photos(round_)
        return
    entry = RoundProtocol.objects.filter(round=round_).first()
    anchor = protocol.read_anchor(bytes(entry.pdf)) if entry is not None else None
    if anchor is not None and anchor.content_format not in protocol.KNOWN_FORMATS:
        raise InspectionError(
            f"{round_} wurde vor dem Update abgeschlossen; ihre Prüfsumme hat ein altes Format "
            "(#166). Bitte abbrechen und neu erfassen."
        )
    raise InspectionError(
        f"Der Inhalt von {round_} hat sich seit dem Abschluss geändert; bitte abbrechen "
        "und neu erfassen."
    )


# Vorgänge, deren Reihenfolge über Sperr- und Prüfstatus entscheidet (wie bei Sperrungen, #52).
STATUS_EVENTS = (EventKind.LOCKED, EventKind.UNLOCKED, EventKind.RETIRED)


def _effective_at() -> Coalesce:
    """Ab wann ein Ergebnis wirkt: Datum vom Papier (#80), sonst Signatur bzw. Übernahme."""
    effective = RoundEvent.objects.filter(kind__in=EFFECTIVE_KINDS, round_id=OuterRef("round_id"))
    return Coalesce(F("round__performed_at"), Subquery(effective.values("at")[:1]))


def _later_activity(part: Part, since: datetime, round_: InspectionRound) -> str:
    """Warum ein nacherfasstes Ergebnis nicht mehr wirken darf; leer, wenn nichts dagegen spricht.

    Später heißt: Sperr-, Entsperr- oder Aussonderungsvorgänge oder eine wirksame Prüfung ab dem
    Tag vom Papier. Sonst stimmte danach die Reihenfolge am Teil nicht mehr.
    """
    if part.events.filter(kind__in=STATUS_EVENTS, at__gte=since).exists():
        return "Am Teil gibt es spätere Sperr-, Entsperr- oder Aussonderungsvorgänge."
    effective = RoundEvent.objects.filter(kind__in=EFFECTIVE_KINDS).values("round_id")
    later = (
        InspectionResult.objects.filter(part=part, round_id__in=effective, skipped__isnull=True)
        .exclude(round=round_)
        .annotate(effective_at=_effective_at())
        .filter(effective_at__gte=since)
    )
    if later.exists():
        return "Das Teil wurde nach dem Datum vom Formular schon geprüft."
    return ""


def _since_recording(result: InspectionResult) -> str:
    """Warum ein Ergebnis beim Signieren nicht wirken darf; leer, wenn nichts dagegen spricht.

    Fachregel (#165, Felix, 20.12.2026): Eine Unterschrift stellt ein Teil nie lockerer als das,
    was seit der Erfassung geschehen ist (`recorded_at`, bei einer Korrektur deren Zeitpunkt);
    strenger darf sie es stellen. „In Ordnung“ hebt also keine Sperre auf, die danach kam, auch
    wenn sie inzwischen wieder aufgehoben ist. Ein ausgesondertes Teil bleibt ausgesondert.

    Maßgeblich ist bewusst der Zeitpunkt der Sperre (`PartEvent.at`), bei nacherfassten Sperren
    also das Datum vom Papier, nicht der Zeitpunkt der Nacherfassung (#206, Felix, 20.12.2026).
    Eine Papiersperre von vor der Erfassung hält „in Ordnung“ deshalb nicht auf, auch wenn sie
    erst danach nacherfasst wird. Dafür sorgen das Sperrlager und der Blick in die
    Papierformulare vor der Prüfung.
    """
    part = result.part
    if part.is_retired():
        return "Das Teil wurde nach der Erfassung ausgesondert."
    if result.outcome == Outcome.PASSED:
        locks = part.events.filter(kind=EventKind.LOCKED, at__gt=result.recorded_at)
        if (lock := locks.order_by("at", "id").last()) is not None:
            return (
                f"Das Teil wurde nach der Erfassung gesperrt "
                f"({timezone.localtime(lock.at):%d.%m.%Y %H:%M}: {lock.comment}). "
                "Für die Freigabe braucht es eine neue Prüfung."
            )
    return ""


def _lock_parts_of(round_: InspectionRound) -> None:
    """Sperrt die Zeilen der Teile in fester Reihenfolge, bevor ihr Zustand geprüft wird.

    Eine gleichzeitige Sperre (`record_event`) wartet so auf das Signieren oder kommt vorher
    zum Zug; die Prüfung sieht sie dann. Gleiche Reihenfolge wie beim Verleih.
    """
    parts = round_.current_results().values("part_id")
    list(Part.objects.select_for_update().filter(pk__in=parts).order_by("pk"))


def _apply(round_: InspectionRound, *, actor: User | None, at: datetime) -> None:
    """Überträgt die Ergebnisse auf die Teile. Läuft in der Transaktion des Aufrufers.

    Nacherfasste Runden (#80) wirken mit dem Datum vom Papier, aber nur, wenn am Teil seitdem
    nichts geschah. Reguläre Runden wirken nur, soweit sie das Teil nicht lockerer stellen als
    das, was seit der Erfassung geschah (#165). Sonst bleibt das Ergebnis ohne Wirkung und kommt
    auf die Klärungsliste; die übrigen Teile wirken normal. Übernahmen aus dem Altsystem wirken
    wie bisher.
    """
    _lock_parts_of(round_)
    backfilled = round_.performed_at is not None
    regular = not backfilled and round_.inspector_id is not None
    effect_at = min(round_.performed_at, at) if round_.performed_at is not None else at
    for result in round_.current_results():
        part = result.part
        if backfilled:
            reason = _later_activity(part, effect_at, round_)
        else:
            reason = _since_recording(result) if regular else ""
        if reason:
            SkippedEffect.objects.create(result=result, reason=reason)
            continue

        def effect(kind: EventKind, comment: str, result: InspectionResult = result) -> None:
            record_event(
                result.part,
                kind,
                actor=actor,
                at=effect_at,
                comment=comment,
                inspection_result=result,
            )

        if result.outcome == Outcome.PASSED:
            if part.is_locked():
                note = f"PSA-Prüfung in Ordnung ({round_})"
                effect(EventKind.UNLOCKED, f"{note}: {result.comment}" if result.comment else note)
            if not part.events.filter(kind=EventKind.RELEASED).exists():
                effect(EventKind.RELEASED, result.comment)
        elif result.outcome == Outcome.DEFECT:
            if not part.is_locked():
                effect(EventKind.LOCKED, result.comment)
        else:
            effect(EventKind.RETIRED, result.comment)


def sign_round(round_: InspectionRound, *, actor: User, signed_pdf: bytes) -> RoundEvent:
    """Nimmt das signierte Prüfprotokoll an und überträgt die Ergebnisse auf die Teile (#38).

    Prüft Signatur, Zertifikat und Sachkunde gegen den Zeitpunkt des Hochladens, hängt den
    Zeitstempel an und speichert das PDF; alles in einer Transaktion. Wird das PDF abgelehnt,
    bleibt die Runde unverändert, und der Versuch steht mit Grund bei der Runde.
    """
    try:
        return _sign(round_, actor=actor, signed_pdf=signed_pdf)
    except SignatureError as error:
        SignatureRejection.objects.create(
            round=round_,
            actor=actor,
            reason=str(error),
            uploaded_sha256=signature.sha256(signed_pdf),
        )
        raise


@transaction.atomic
def _sign(round_: InspectionRound, *, actor: User, signed_pdf: bytes) -> RoundEvent:
    round_ = _lock(round_)
    if round_.inspector_id is None:
        raise InspectionError(f"{round_} ist eine Übernahme aus dem Altsystem.")
    _require_inspector(round_, actor)
    _require_state(round_, RoundState.CLOSED)
    _verify_unchanged(round_)
    entry = RoundProtocol.objects.filter(round=round_).first()
    if entry is None:
        raise InspectionError(f"Zu {round_} gibt es kein Prüfprotokoll.")
    moment = timezone.now()
    checked = signature.verify_and_stamp(signature.protocol_subject(entry), signed_pdf, at=moment)
    SignedProtocol.objects.create(
        round=round_,
        protocol=entry,
        pdf=checked.stamped_pdf,
        sha256=signature.sha256(checked.stamped_pdf),
        uploaded_sha256=signature.sha256(signed_pdf),
        certificate=checked.certificate,
        signed_at=moment,
        stamped_at=checked.stamped_at,
    )
    event = RoundEvent.objects.create(
        round=round_, kind=RoundEventKind.SIGNED, actor=actor, at=moment
    )
    _apply(round_, actor=actor, at=moment)
    return event


@transaction.atomic
def adopt_legacy_round(round_: InspectionRound, *, comment: str = "") -> RoundEvent:
    """Übernimmt eine abgeschlossene Runde aus dem Altsystem ohne Signatur (nur Import, #10)."""
    round_ = _lock(round_)
    if round_.inspector_id is not None:
        raise InspectionError("Nur Runden aus dem Altsystem werden ohne Signatur übernommen.")
    _require_state(round_, RoundState.CLOSED)
    _verify_unchanged(round_)
    moment = timezone.now()
    event = RoundEvent.objects.create(
        round=round_, kind=RoundEventKind.LEGACY, at=moment, comment=comment
    )
    _apply(round_, actor=None, at=moment)
    return event


@transaction.atomic
def cancel_round(round_: InspectionRound, *, actor: User | None, comment: str) -> RoundEvent:
    """Bricht eine noch nicht signierte Runde ab. Ihre Ergebnisse wirken nie.

    Ihre Fotos sieht danach niemand mehr; die Dateien werden deshalb gelöscht (#219). War die
    Runde schon abgeschlossen, bleiben Eintrag und Prüfsummen.
    """
    round_ = _lock(round_)
    _require_inspector(round_, actor)
    _require_state(round_, RoundState.OPEN, RoundState.CLOSED)
    if not comment.strip():
        raise InspectionError("Ein Abbruch braucht einen Kommentar.")
    photo_files.discard(RoundPhoto.objects.filter(entry__round=round_))
    for photo in photos.of_round(round_):
        if photos.erasure_of(photo) is None:
            photos.erase(photo, "Prüfungsrunde abgebrochen", actor=actor)
    return RoundEvent.objects.create(
        round=round_, kind=RoundEventKind.CANCELLED, actor=actor, comment=comment.strip()
    )


# --- Abfragen ---


def _effective() -> QuerySet[InspectionResult]:
    """Das zuletzt wirksam gewordene, nicht korrigierte Prüfergebnis aller Teile."""
    rounds = RoundEvent.objects.filter(kind__in=EFFECTIVE_KINDS).values("round_id")
    return (
        InspectionResult.objects.filter(round_id__in=rounds, skipped__isnull=True)
        .exclude(correction__round_id__in=rounds)
        .annotate(effective_at=_effective_at())
        .order_by("part_id", "-effective_at", "-id")
        .distinct("part_id")
    )


def effective_results(parts: Iterable[Part]) -> dict[int, InspectionResult]:
    """Je Teil (Schlüssel: Teil-ID) das zuletzt wirksam gewordene, nicht korrigierte Prüfergebnis.

    Eine Abfrage für beliebig viele Teile (#228); Teile ohne wirksame Prüfung fehlen.
    """
    found = _effective().filter(part__in=[part.pk for part in parts])
    return {result.part_id: result for result in found}


def effective_result(part: Part) -> InspectionResult | None:
    """Das zuletzt wirksam gewordene, nicht korrigierte Prüfergebnis eines Teils."""
    return effective_results([part]).get(part.pk)


def next_inspections_due(parts: Iterable[Part]) -> dict[int, date | None]:
    """„Nächste Prüfung“ je Teil (Schlüssel: Teil-ID); None ohne wirksame Prüfung (#228)."""
    parts = list(parts)
    results = effective_results(parts)
    return {part.pk: results[part.pk].next_due if part.pk in results else None for part in parts}


def next_inspection_due(part: Part) -> date | None:
    """„Nächste Prüfung“ aus der letzten wirksamen Prüfung; None, wenn es keine gibt."""
    return next_inspections_due([part])[part.pk]


def overdue_inspections(on: date) -> int:
    """Wie viele Teile im Bestand ihre nächste Prüfung vor `on` hatten (Zähler im Menü, #286).

    Zählt wie die Liste „Nächste Prüfungen“: auch gesperrte Teile, aber keine ausgesonderten und
    keine mit „keine PSA“. Die Vorgänge lädt es nur für die überfälligen Teile.
    """
    due = _effective().values_list("part_id", "next_due")
    late = [part_id for part_id, day in due if day is not None and day < on]
    parts = Part.objects.filter(pk__in=late).prefetch_related("events")
    return sum(not part.is_retired() and not part.has_no_ppe() for part in parts)
