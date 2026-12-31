"""Zeitstrahl der Startseite (#237): zwei Wochen mit Abholungen, Rückgaben und Prüfungen.

Quelle sind die Zeilen von „Ausleihen“ (`lending.board`) und der Teileliste (`inventory.listing`).
Gezeigt wird nur, was noch offen ist: Was vor heute steht und nicht erledigt ist, „fehlt“. Ohne
Verleih-Recht stehen dort Anzahlen statt Namen.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlencode

from django.urls import reverse

from core.axis import DAY, WEEK, Axis, parse_day
from inventory.listing import Row
from lending.board import Board

WEEKS = 2
# Mehr Einträge je Feld klappen ein; mehr Prüfungen am selben Tag stehen als Anzahl da.
CHIPS, INSPECTIONS = 3, 2


@dataclass(frozen=True)
class Chip:
    label: str
    text: str = ""
    url: str = ""
    late: bool = False


@dataclass(frozen=True)
class Cell:
    name: str
    icon: str
    chips: list[Chip]
    more: list[Chip] = field(default_factory=list)


@dataclass(frozen=True)
class Day:
    date: date
    today: bool
    cells: list[Cell]

    @property
    def weekend(self) -> bool:
        return self.date.weekday() >= 5

    @property
    def empty(self) -> bool:
        return not any(cell.chips for cell in self.cells)


@dataclass(frozen=True)
class Timeline:
    axis: Axis
    days: list[Day]

    @property
    def previous(self) -> date:
        return self.axis.first - WEEK

    @property
    def next(self) -> date:
        return self.axis.first + WEEK

    @property
    def current(self) -> bool:
        """Beginnt der Ausschnitt mit dieser Woche?"""
        return self.axis.first == Axis.around(self.axis.today, WEEKS, self.axis.today).first

    @property
    def empty(self) -> bool:
        return all(day.empty for day in self.days)


@dataclass
class _Move:
    """Teile eines Vorgangs, die am selben Tag abgeholt oder zurückgebracht werden."""

    name: str
    url: str
    parts: int = 0


Moves = Mapping[date, Mapping[int, _Move]]


def parts_text(count: int) -> str:
    return "1 Teil" if count == 1 else f"{count} Teile"


def axis_for(value: str, today: date) -> Axis:
    """Ausschnitt ab der Woche des Datums aus der Adresse, sonst ab dieser Woche."""
    return Axis.around(today, WEEKS, parse_day(value) or today)


def _moves(board: Board, today: date) -> tuple[Moves, Moves]:
    pickups: dict[date, dict[int, _Move]] = defaultdict(dict)
    returns: dict[date, dict[int, _Move]] = defaultdict(dict)
    for trip in board.trips:
        booking = trip.booking
        name = booking.borrower.display_name
        url = reverse("lending:booking_detail", args=[booking.pk])
        for phase in trip.phases:
            days = [] if phase.lent else [pickups[phase.start]]
            if phase.lent or phase.end >= today:  # vorbei und nie abgeholt: kommt nicht zurück
                days.append(returns[phase.end])
            for day in days:
                day.setdefault(booking.pk, _Move(name, url)).parts += phase.parts
    return pickups, returns


def _trips(moves: Iterable[_Move], *, late: bool, names: bool) -> list[Chip]:
    if names:
        return [
            Chip(move.name, "fehlt" if late else parts_text(move.parts), move.url, late)
            for move in moves
        ]
    count = sum(move.parts for move in moves)
    if not count:
        return []
    return [
        Chip(parts_text(count), ("fehlt" if count == 1 else "fehlen") if late else "", "", late)
    ]


def _inspections(rows: list[Row], day: date, today: date) -> list[Chip]:
    late = day < today
    text = "überfällig" if late else "fällig"
    if len(rows) > INSPECTIONS:
        query = urlencode({"von": day.isoformat(), "bis": day.isoformat()})
        url = f"{reverse('inspections:next_due')}?{query}"
        return [Chip(parts_text(len(rows)), text, url, late)]
    return [
        Chip(
            row.part.components.all()[0].ei,
            text,
            reverse("inventory:part_detail", args=[row.part.pk]),
            late,
        )
        for row in rows
    ]


def _cell(name: str, icon: str, chips: list[Chip]) -> Cell:
    if len(chips) <= CHIPS:
        return Cell(name, icon, chips)
    return Cell(name, icon, chips[: CHIPS - 1], chips[CHIPS - 1 :])


def build(axis: Axis, board: Board, rows: Iterable[Row], *, names: bool) -> Timeline:
    """`rows`: Teile, die eine Prüfung brauchen, also ohne ausgesonderte und „keine PSA“."""
    today = axis.today
    pickups, returns = _moves(board, today)
    due: dict[date, list[Row]] = defaultdict(list)
    for row in rows:
        if row.next_due is not None:
            due[row.next_due].append(row)
    days = []
    for number in range(7 * WEEKS):
        day = axis.first + number * DAY
        late = day < today
        cells = [
            _cell(name, icon, _trips(moves.get(day, {}).values(), late=late, names=names))
            for name, icon, moves in (("Abholung", "bag", pickups), ("Rückgabe", "return", returns))
        ]
        cells.append(_cell("Prüfung", "shield", _inspections(due.get(day, []), day, today)))
        days.append(Day(day, day == today, cells))
    return Timeline(axis, days)
