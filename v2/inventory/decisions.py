"""Liste „Zu entscheiden“ (#234): Teile, die jemand mit „Unsicher“ gesperrt hat.

Auf der Liste steht ein Teil, solange seine geltende Sperre den festen Grund „unsicher“ trägt. Es
verschwindet mit dem Entsperren oder Aussondern, gleich auf welchem Weg, auch durch eine signierte
Prüfung. Eine eigene Tabelle gibt es nicht: Was entschieden wurde, steht als Vorgang am Teil, nur
angehängt und in der Hash-Kette.

Entscheiden darf nur, wer eine gültige Sachkunde hat, auch als Admin (`Right.INSPECT`).
„Zur Prüfung vormerken“ legt das Teil in die eigene Prüfungsrunde; es bleibt gesperrt und auf der
Liste, bis das Ergebnis wirkt.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from django.db import transaction

from accounts.models import User
from accounts.rights import Right, require
from inspections.models import InspectionRound, RoundEventKind, RoundPart
from inspections.services import collect_all
from inventory import damage_photos
from inventory.lock_reasons import FixedReason, has_reason
from inventory.models import DamagePhoto, EventKind, Part, PartEvent
from inventory.services import InventoryError, record_event
from inventory.timeline import Entry, actor_name, timeline


class Choice(StrEnum):
    UNLOCK = "entsperren"
    INSPECT = "pruefung"
    RETIRE = "aussondern"


EVENTS = {Choice.UNLOCK: EventKind.UNLOCKED, Choice.RETIRE: EventKind.RETIRED}


@dataclass(frozen=True)
class Doubt:
    """Ein Teil auf der Liste mit der Sperre, über die entschieden wird."""

    part: Part
    lock: PartEvent
    locked_by: str
    inspectors: list[str]  # in wessen noch nicht signierter Runde das Teil liegt
    photos: Sequence[DamagePhoto] = ()
    history: list[Entry] = field(default_factory=list)


def _open_locks() -> list[tuple[Part, PartEvent]]:
    parts = (
        Part.objects.filter(
            events__kind=EventKind.LOCKED, events__comment__startswith=f"{FixedReason.UNSURE}: "
        )
        .distinct()
        .prefetch_related("components", "events__actor")
    )
    found = [
        (part, lock)
        for part in parts
        if not part.is_retired()
        and (lock := part.current_lock()) is not None
        and has_reason(lock, FixedReason.UNSURE)
    ]
    return sorted(found, key=lambda row: (row[1].at, row[1].pk))


def _noted(parts: Sequence[Part]) -> dict[int, list[str]]:
    """Wer das Teil in einer Runde hat, die noch wirken kann."""
    finished = (RoundEventKind.SIGNED, RoundEventKind.CANCELLED, RoundEventKind.LEGACY)
    rounds = InspectionRound.objects.exclude(events__kind__in=finished)
    found: dict[int, list[str]] = {}
    entries = RoundPart.objects.filter(part__in=parts, round__in=rounds)
    for entry in entries.select_related("round__inspector").order_by("pk"):
        found.setdefault(entry.part_id, []).append(actor_name(entry.round.inspector))
    return found


def doubts() -> list[Doubt]:
    """Alle offenen Zweifel, der älteste zuerst."""
    rows = _open_locks()
    photos = damage_photos.for_events(lock for _, lock in rows)
    noted = _noted([part for part, _ in rows])
    return [
        Doubt(
            part=part,
            lock=lock,
            locked_by=actor_name(lock.actor),
            inspectors=noted.get(part.pk, []),
            photos=photos.get(lock.pk, []),
            history=timeline(part, with_names=True),
        )
        for part, lock in rows
    ]


def count() -> int:
    """Wie viele Teile auf der Liste stehen (Startseite)."""
    return len(_open_locks())


@transaction.atomic
def decide(part: Part, lock_pk: int, choice: Choice, comment: str, *, actor: User) -> None:
    """Entscheidet über genau die Sperre, die auf der Seite stand.

    Gilt inzwischen eine andere, etwa wegen eines Schadens, ändert sich nichts: Über die hat die
    Person noch nicht nachgedacht.
    """
    require(actor, Right.INSPECT)
    Part.objects.select_for_update().get(pk=part.pk)
    lock = part.current_lock()
    if part.is_retired() or lock is None or lock.pk != lock_pk:
        raise InventoryError(f"{part}: Der Stand hat sich geändert. Bitte noch einmal ansehen.")
    if not has_reason(lock, FixedReason.UNSURE):
        raise InventoryError(f"{part} steht nicht auf der Liste „Zu entscheiden“.")
    if choice == Choice.INSPECT:
        collect_all([part], actor=actor)
    else:
        record_event(part, EVENTS[choice], actor=actor, comment=comment)
