"""Ausleihen als Liste mit einer Zeile je Vorgang (#288, Parität 18).

Ein Vorgang steht immer genau einmal da, in der dringendsten Gruppe: überfällig vor unterwegs vor
reserviert. Seine Teile werden nach Status und Zeitraum gebündelt; jede solche `Phase` bekommt eine
Textzeile und einen Balken. Mehrere Phasen entstehen, wenn nur einzelne Teile verlängert oder nur
einzelne Teile einer Reservierung ausgegeben wurden.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date

from core.axis import Axis, Lane
from lending import extensions
from lending.models import ACTIVE_STATUSES, Booking, Loan, LoanStatus


@dataclass(frozen=True)
class Phase:
    """Teile eines Vorgangs mit demselben Status und Zeitraum."""

    status: str
    start: date
    end: date
    parts: int
    today: date
    lane: Lane

    @property
    def lent(self) -> bool:
        return self.status == LoanStatus.LENT

    @property
    def days_late(self) -> int:
        """Tage seit dem letzten Tag der Ausleihe; 0, wenn sie nicht überfällig ist."""
        return max((self.today - self.end).days, 0) if self.lent else 0

    @property
    def note(self) -> str:
        """Der Status in Worten."""
        if self.days_late:
            return f"überfällig seit {self.days_late} Tag{'en' if self.days_late > 1 else ''}"
        if self.lent:
            return "heute zurück" if self.end == self.today else "unterwegs"
        if self.end < self.today:
            return "nicht abgeholt"
        if self.start < self.today:
            return "noch nicht abgeholt"
        return "heute abholen" if self.start == self.today else "reserviert"

    @property
    def tone(self) -> str:
        """Farbe des Hinweises (CSS-Klasse); der Text sagt dasselbe."""
        if self.days_late:
            return "status-locked"
        if self.lent:
            return "status-lent" if self.end == self.today else ""
        return "status-lent" if self.start < self.today else "status-reserved"


@dataclass(frozen=True)
class Trip:
    """Eine Zeile: ein Vorgang mit allem, was reserviert oder unterwegs ist."""

    booking: Booking
    content: str
    phases: list[Phase]
    may_extend: bool

    @property
    def lent(self) -> bool:
        return any(phase.lent for phase in self.phases)

    @property
    def may_check_out(self) -> bool:
        """Ausgeben steht wie an der Theke ab dem ersten Tag da; vorher geht es im Vorgang."""
        return any(
            not phase.lent and phase.start <= phase.today <= phase.end for phase in self.phases
        )

    @property
    def waiting(self) -> list[Phase]:
        """Reserviert, aber nicht abgeholt, obwohl der erste Tag da oder schon vorbei ist."""
        return [phase for phase in self.phases if not phase.lent and phase.start <= phase.today]

    @property
    def due_today(self) -> list[Phase]:
        return [phase for phase in self.phases if phase.lent and phase.end == phase.today]


@dataclass(frozen=True)
class Board:
    overdue: list[Trip]
    out: list[Trip]
    reserved: list[Trip]

    @property
    def trips(self) -> list[Trip]:
        return [*self.overdue, *self.out, *self.reserved]

    @property
    def pickups(self) -> list[Trip]:
        """Zum Abholen wie an der Theke unter „Heute“: ab dem ersten Tag, am längsten zuerst."""
        found = [trip for trip in self.trips if trip.waiting]
        return sorted(found, key=lambda trip: min(phase.start for phase in trip.waiting))

    @property
    def returns(self) -> list[Trip]:
        """Heute zurück; ein schon überfälliger Vorgang steht nur unter „Überfällig“."""
        return [trip for trip in self.out if trip.due_today]

    @property
    def trips_out(self) -> int:
        return len(self.overdue) + len(self.out)

    @property
    def parts_out(self) -> int:
        trips = [*self.overdue, *self.out]
        return sum(phase.parts for trip in trips for phase in trip.phases if phase.lent)


def _content(loans: list[Loan]) -> str:
    """„3 Teile: 2 × Klettergurt, Helm“; bei einem Teil nur sein Name."""
    names = Counter(loan.part.name for loan in loans)
    listed = ", ".join(
        f"{count} × {name}" if count > 1 else name for name, count in sorted(names.items())
    )
    return listed if len(loans) == 1 else f"{len(loans)} Teile: {listed}"


def spans(loan: Loan, today: date) -> list[tuple[str, date, date]]:
    """Balken einer Ausleihe auf der Zeitachse (#288), auch für die Teileliste (#289)."""
    bar = (loan.status, loan.start, loan.end)
    if loan.is_overdue(today):
        # Schraffiert bis heute, darüber der vereinbarte Zeitraum.
        return [("late", loan.start, today), bar]
    return [bar]


def _phase(loans: list[Loan], axis: Axis) -> Phase:
    first = loans[0]
    lane = axis.lane(*spans(first, axis.today))
    return Phase(first.status, first.start, first.end, len(loans), axis.today, lane)


def _trip(loans: list[Loan], axis: Axis, rules: extensions.Limits | None) -> Trip:
    bundles: dict[tuple[bool, date, date], list[Loan]] = defaultdict(list)
    for loan in loans:
        bundles[loan.status != LoanStatus.LENT, loan.end, loan.start].append(loan)
    return Trip(
        booking=loans[0].booking,
        content=_content(loans),
        phases=[_phase(bundles[key], axis) for key in sorted(bundles)],
        may_extend=rules is not None
        and any(extensions.within_limits(loan, rules, axis.today) for loan in loans),
    )


def _order(trip: Trip) -> tuple[date, str, int]:
    """Was zuerst ansteht: das früheste Ende, bei Reservierungen der früheste Beginn."""
    first = trip.phases[0]
    due = first.end if first.lent else min(phase.start for phase in trip.phases)
    return due, trip.booking.borrower.display_name.casefold(), trip.booking.pk


def build(axis: Axis, *, extend: bool) -> Board:
    """Alle laufenden Vorgänge. `extend`: Die Person darf verlängern.

    Gleich viele Abfragen bei wenigen und vielen Vorgängen.
    """
    loans = (
        Loan.objects.filter(status__in=ACTIVE_STATUSES)
        .select_related("part", "booking__borrower__contact")
        .prefetch_related("extensions")
    )
    rules = extensions.limits() if extend else None
    bookings: dict[int, list[Loan]] = defaultdict(list)
    for loan in loans:
        bookings[loan.booking_id].append(loan)
    trips = sorted((_trip(group, axis, rules) for group in bookings.values()), key=_order)
    return Board(
        overdue=[trip for trip in trips if trip.phases[0].days_late],
        out=[trip for trip in trips if trip.lent and not trip.phases[0].days_late],
        reserved=[trip for trip in trips if not trip.lent],
    )
