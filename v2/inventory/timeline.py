"""Zeitleiste je Teil (Parität 6): Vorgänge am Teil, wirksame Prüfungen und Verleih.

Namen stehen nur drin, wenn die Person verleihen darf (`with_names`), sonst nur der Vorgang:
Entleiher und, wer einen Vorgang erfasst hat (Felix, 24.10.2026). Den Namen der prüfenden Person
zeigen die Prüfberichte trotzdem jeder Rolle (bewusste Ausnahme, docs/rechte.md).
"""

from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

from django.db.models import Prefetch

from inventory.models import Part

if TYPE_CHECKING:
    from inspections.models import ResultPhoto


@dataclass(frozen=True)
class Entry:
    at: datetime
    kind: str
    title: str
    detail: str
    actor: str
    booking_id: int | None = None
    photos: tuple["ResultPhoto", ...] = ()  # Befundfotos der Prüfung (#219)


def actor_name(user: object, fallback: str = "") -> str:
    """Anzeigename der Person, die einen Vorgang erfasst hat; sonst `fallback`."""
    if user is None:
        return fallback
    full = getattr(user, "get_full_name", lambda: "")()
    return str(full or getattr(user, "username", fallback))


def timeline(part: Part, *, with_names: bool) -> list[Entry]:
    """Alle Einträge zum Teil, neueste zuerst."""
    from inspections.models import EFFECTIVE_KINDS, InspectionResult, ResultPhoto, RoundEvent
    from lending.models import LoanEvent

    entries = [
        Entry(
            event.at,
            "teil",
            event.get_kind_display(),
            event.comment,
            actor_name(event.actor, "Altsystem"),
        )
        for event in part.events.select_related("actor")
    ]

    effective = RoundEvent.objects.filter(kind__in=EFFECTIVE_KINDS).values("round_id")
    results = (
        InspectionResult.objects.filter(part=part, round_id__in=effective)
        .exclude(correction__round_id__in=effective)
        .select_related("round__inspector", "skipped")
        .prefetch_related(
            Prefetch("photos", queryset=ResultPhoto.objects.select_related("erasure"))
        )
    )
    for result in results:
        details = [f"nächste Prüfung {result.next_due:%d.%m.%Y}"] if result.next_due else []
        if result.comment:
            details.append(result.comment)
        title = f"PSA-Prüfung: {result.get_outcome_display()}"
        # Ohne Wirkung auf das Teil (#80, #165): sichtbar, aber gekennzeichnet.
        skipped = getattr(result, "skipped", None)
        if skipped is not None:
            title += " (nicht übernommen)"
            details.append(skipped.reason)
        entries.append(
            Entry(
                result.recorded_at,
                "pruefung",
                title,
                " · ".join(details),
                result.round.inspector_display,
                photos=tuple(result.photos.all()),
            )
        )

    loan_events = LoanEvent.objects.filter(loan__part=part).select_related(
        "actor", "loan__booking__borrower__contact"
    )
    for event in loan_events:
        loan = event.loan
        detail = f"{loan.start:%d.%m.%Y} – {loan.end:%d.%m.%Y}"
        if with_names:
            detail += f" · {loan.booking.borrower.display_name}"
        if event.comment:
            detail += f" · {event.comment}"
        entries.append(
            Entry(
                event.at,
                "verleih",
                f"Verleih: {event.get_kind_display()}",
                detail,
                actor_name(event.actor, event.actor_name or "Altsystem"),
                loan.booking_id if with_names else None,
            )
        )
    if not with_names:
        entries = [replace(entry, actor="") for entry in entries]
    entries.sort(key=lambda entry: entry.at, reverse=True)
    return entries
