"""Ergebnis einer Inventur (#227): was da ist, was fehlt und was nicht zum System passt.

Gerechnet wird mit dem Stand von jetzt. Jedes Teil steht in genau einer Gruppe:

- Ausgesonderte Teile gehören nicht zum Bestand. Liegt eines im Regal, ist das eine eigene Gruppe.
- Ausgeliehene Teile sind nicht „nicht gefunden“. Liegt eines laut Scan im Regal, fehlt vermutlich
  die Rückgabe.
- Wurde ein Teil seit Beginn zurückgenommen, war es in der Hand: Es gilt als gefunden, auch wenn
  das Regal schon gescannt war.
- Seit Beginn angelegte Teile fehlen nicht, sie konnten beim Scannen noch nicht dastehen.

Bei einem System genügt ein Bauteil, damit es gefunden ist; die übrigen nennt die Zeile.
Entleiher nennt das Ergebnis nie.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from django.db.models import Prefetch, Q

from counter import kinds
from inspections.models import EFFECTIVE_KINDS, InspectionResult, RoundEvent
from inventory.models import Component, Part, normalize_ei
from lending.models import Loan, LoanEvent, LoanEventKind, LoanStatus
from stocktake.models import Stocktake, StocktakeScan


class Group(StrEnum):
    MISSING = "missing"
    UNKNOWN = "unknown"
    LENT_BUT_HERE = "lent_but_here"
    RETIRED_BUT_HERE = "retired_but_here"
    LENT = "lent"
    NEW = "new"
    FOUND = "found"


@dataclass(frozen=True)
class Last:
    """Der letzte Vorgang zu einem Teil, ohne Personen und Kommentare."""

    at: datetime
    title: str


@dataclass(frozen=True)
class Row:
    part: Part
    scan: StocktakeScan | None = None
    last: Last | None = None
    locked: bool = False
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Result:
    rows: dict[Group, list[Row]] = field(default_factory=dict)
    unknown: list[StocktakeScan] = field(default_factory=list)

    # Kein `__getitem__`: Vorlagen schlügen darüber auch `result.expected` nach.
    def of(self, group: Group) -> list[Row]:
        return self.rows.get(group, [])

    @property
    def expected(self) -> int:
        """Teile, die im Regal liegen müssten."""
        return len(self.of(Group.FOUND)) + len(self.of(Group.MISSING))


def _scope(stocktake: Stocktake) -> Q:
    if not stocktake.kind_code:
        return Q()
    start = normalize_ei(f"{kinds.ei_prefix()}{stocktake.kind_code}-")
    return Q(components__ei_key__startswith=start)


def _scans(stocktake: Stocktake) -> tuple[dict[int, list[StocktakeScan]], list[StocktakeScan]]:
    """Scans je Teil und die unbekannten. Ein inzwischen angelegtes Teil zählt als gefunden."""
    scans = list(stocktake.scans.select_related("component", "actor"))
    open_keys = [scan.ei_key for scan in scans if scan.component is None]
    later = dict(Component.objects.filter(ei_key__in=open_keys).values_list("ei_key", "part_id"))
    by_part: dict[int, list[StocktakeScan]] = {}
    unknown = []
    for scan in scans:
        part_id = scan.component.part_id if scan.component else later.get(scan.ei_key)
        if part_id is None:
            unknown.append(scan)
        else:
            by_part.setdefault(part_id, []).append(scan)
    return by_part, unknown


def last_events(parts: Sequence[Part]) -> dict[int, Last]:
    """Je Teil der letzte Vorgang, ob am Teil, im Verleih oder aus einer wirksamen Prüfung."""
    found: dict[int, Last] = {}

    def offer(part_id: int, at: datetime, title: str) -> None:
        if part_id not in found or at > found[part_id].at:
            found[part_id] = Last(at, title)

    for part in parts:
        for event in part.events.all():
            offer(part.pk, event.at, event.get_kind_display())
    loans = LoanEvent.objects.filter(loan__part__in=parts).order_by("loan__part_id", "-at", "-id")
    for loan_event in loans.distinct("loan__part_id").select_related("loan"):
        title = f"Verleih: {loan_event.get_kind_display()}"
        offer(loan_event.loan.part_id, loan_event.at, title)
    effective = RoundEvent.objects.filter(kind__in=EFFECTIVE_KINDS).values("round_id")
    results = InspectionResult.objects.filter(part__in=parts, round_id__in=effective)
    for result in results.order_by("part_id", "-recorded_at", "-id").distinct("part_id"):
        title = f"PSA-Prüfung: {result.get_outcome_display()}"
        offer(result.part_id, result.recorded_at, title)
    return found


def _times(stocktake: Stocktake) -> tuple[dict[int, datetime], set[int]]:
    """Ausgeliehene Teile mit dem Zeitpunkt der Ausgabe; seit Beginn zurückgenommene Teile."""
    lent = dict.fromkeys(
        Loan.objects.filter(status=LoanStatus.LENT).values_list("part_id", flat=True),
        datetime.min.replace(tzinfo=stocktake.started_at.tzinfo),
    )
    issued = LoanEvent.objects.filter(
        loan__status=LoanStatus.LENT, kind=LoanEventKind.CHECKED_OUT
    ).values_list("loan__part_id", "at")
    lent.update(issued)
    returned = LoanEvent.objects.filter(
        kind=LoanEventKind.RETURNED, at__gte=stocktake.started_at
    ).values_list("loan__part_id", flat=True)
    return lent, set(returned)


def _not_scanned(part: Part, scans: Iterable[StocktakeScan]) -> list[str]:
    seen = {scan.component_id for scan in scans} | {scan.ei_key for scan in scans}
    return [c.ei for c in part.components.all() if c.pk not in seen and c.ei_key not in seen]


def build(stocktake: Stocktake) -> Result:
    """Ordnet jedes Teil im Umfang der Inventur und jedes gescannte Teil einer Gruppe zu."""
    by_part, unknown = _scans(stocktake)
    in_scope = set(Part.objects.filter(_scope(stocktake)).values_list("pk", flat=True))
    parts = list(
        Part.objects.filter(pk__in=in_scope | set(by_part))
        .prefetch_related(
            Prefetch("components", queryset=Component.objects.order_by("position")), "events"
        )
        .order_by("name", "pk")
    )
    lent, returned = _times(stocktake)
    grouped: dict[Group, list[tuple[Part, list[str]]]] = {}
    for part in parts:
        scans = by_part.get(part.pk, [])
        notes: list[str] = []
        if part.is_retired():
            if not scans:
                continue
            group = Group.RETIRED_BUT_HERE
        elif part.pk in lent:
            if not scans:
                group = Group.LENT
            elif max(scan.scanned_at for scan in scans) < lent[part.pk]:
                group = Group.FOUND
                notes.append("nach dem Scan ausgegeben")
            else:
                group = Group.LENT_BUT_HERE
        elif scans:
            group = Group.FOUND
        elif part.pk in returned:
            group = Group.FOUND
            notes.append("seit Beginn zurückgenommen, nicht gescannt")
        elif part.created_at >= stocktake.started_at:
            group = Group.NEW
        else:
            group = Group.MISSING
        if scans and (absent := _not_scanned(part, scans)):
            notes.append(f"nicht gescannt: {', '.join(absent)}")
        if scans and part.pk not in in_scope:
            notes.append("gehört nicht zur gewählten Art")
        grouped.setdefault(group, []).append((part, notes))
    last = last_events([part for part, _ in grouped.get(Group.MISSING, [])])
    rows = {
        group: [
            Row(
                part=part,
                scan=by_part[part.pk][0] if part.pk in by_part else None,
                last=last.get(part.pk),
                locked=part.is_locked(),
                notes=tuple(notes),
            )
            for part, notes in entries
        ]
        for group, entries in grouped.items()
    }
    return Result(rows, unknown)
