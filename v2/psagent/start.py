"""Startseite je Rolle (#237): Aufgaben nach Dringlichkeit, Prüfungen je Woche, Zeitstrahl.

Alle Zahlen kommen aus den Listen, auf die sie führen: „Ausleihen“ (`lending.board`) und die
Teileliste (`inventory.listing`). So stimmen beide immer überein.

Wer was sieht, folgt aus den Rechten der Listen dahinter: Aufgaben im Verleih ab Verleiher,
Aufgaben am Bestand und Prüfungen je Woche ab Trainer/Materialwart (Felix, 30.12.2026), die eigenen
Runden nur mit gültiger Sachkunde. Viewer sehen freie Teile und den Zeitstrahl ohne Namen.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from django.db.models import Count
from django.urls import reverse

from accounts.models import User
from accounts.rights import Right, has_right
from core.axis import DAY, WEEK, monday
from inspections import services as inspections
from inventory import decisions, listing
from inventory.listing import Row
from inventory.models import PartStatus
from lending import board as loans
from lending import services as lending
from lending.board import Board, Trip
from psagent import mail_status, timeline
from psagent.timeline import parts_text

# So viele gleiche Aufgaben haben je eine eigene Zeile; mehr stehen zusammen in einer.
SINGLE = 2
NAMED = 3  # so viele nennt eine gemeinsame Zeile beim Namen
AHEAD = timedelta(days=30)


@dataclass(frozen=True)
class Name:
    """Ein Vorgang oder Teil, den eine gemeinsame Zeile nennt, mit dem Weg dorthin."""

    text: str
    url: str
    note: str = ""


@dataclass(frozen=True)
class Task:
    """Eine Zeile der Aufgabenliste. `tone` färbt nur das Symbol; der Titel sagt alles.

    Mit `names` steht `detail` davor, und `more` zählt die übrigen.
    """

    icon: str
    tone: str
    title: str
    detail: str
    url: str
    button: str
    primary: bool = False
    post: bool = False  # Der Knopf ändert etwas und schickt deshalb ein Formular.
    names: tuple[Name, ...] = ()
    more: int = 0


def _shared(names: Sequence[Name]) -> dict[str, Any]:
    """Für eine gemeinsame Zeile: „A, B, C und 2 weitere“, jeder Name mit Link."""
    return {"names": tuple(names[:NAMED]), "more": max(len(names) - NAMED, 0)}


def _days(count: int) -> str:
    return f"{count} Tag{'en' if count > 1 else ''}"


def _name(trip: Trip) -> str:
    return trip.booking.borrower.display_name


# --- Verleih ---


def _overdue(trip: Trip) -> Task:
    phase = trip.phases[0]
    return Task(
        "clock",
        "late",
        f"{_name(trip)}: Rückgabe seit {_days(phase.days_late)} überfällig",
        f"{trip.content}; fällig war der {phase.end:%d.%m.%Y}",
        reverse("lending:booking_detail", args=[trip.booking.pk]),
        "Vorgang öffnen",
    )


def _pickup(trip: Trip) -> Task:
    phases = trip.waiting
    start, end = min(phase.start for phase in phases), max(phase.end for phase in phases)
    parts = parts_text(sum(phase.parts for phase in phases))
    pk, today = trip.booking.pk, phases[0].today
    if end < today:
        return Task(
            "bag",
            "soon",
            f"{_name(trip)} hat {parts} nicht abgeholt",
            f"Reserviert vom {start:%d.%m.%Y} bis {end:%d.%m.%Y}; bitte klären oder stornieren",
            reverse("lending:booking_detail", args=[pk]),
            "Vorgang öffnen",
        )
    title = f"{_name(trip)} holt heute {parts} ab"
    if start < today:
        title = f"{_name(trip)} hat {parts} noch nicht abgeholt"
    return Task(
        "bag",
        "pickup",
        title,
        f"{trip.content}; {f'reserviert ab {start:%d.%m.%Y}, ' if start < today else ''}"
        f"zurück am {end:%d.%m.%Y}",
        reverse("lending:booking_checkout", args=[pk]),
        "Ausgeben",
        primary=True,
    )


def _return(trip: Trip) -> Task:
    parts = parts_text(sum(phase.parts for phase in trip.due_today))
    return Task(
        "return",
        "return",
        f"{_name(trip)} bringt heute {parts} zurück",
        trip.content,
        reverse("lending:booking_return", args=[trip.booking.pk]),
        "Zurücknehmen",
    )


def _bookings(
    trips: list[Trip], single: Callable[[Trip], Task], title: str, only: str
) -> list[Task]:
    """Je Vorgang eine Zeile oder, bei mehr als zwei, eine für alle mit dem Weg zur Liste."""
    if len(trips) <= SINGLE:
        return [single(trip) for trip in trips]
    names = [
        Name(
            _name(trip),
            reverse("lending:booking_detail", args=[trip.booking.pk]),
            f"seit {_days(late)}" if (late := trip.phases[0].days_late) else "",
        )
        for trip in trips
    ]
    sample = single(trips[0])
    url = f"{reverse('lending:overview')}?nur={only}"
    heading = f"{len(trips)} {title}"
    return [Task(sample.icon, sample.tone, heading, "", url, "Liste öffnen", **_shared(names))]


# --- Bestand ---


def _eis(row: Row) -> str:
    return ", ".join(component.ei for component in row.part.components.all())


def _single_part(row: Row, status: str) -> tuple[str, str]:
    name = f"{row.part.name} ({_eis(row)})"
    if status == "due":
        state = "überfällig" if row.next_due else "fehlt"
        return f"{name}: Prüfung {state}", "Bis zur Prüfung nicht verleihbar"
    if status == "locked":
        lock = row.part.current_lock()
        return f"{name} ist gesperrt", f"Seit {lock.at:%d.%m.%Y}: {lock.comment}" if lock else ""
    return f"{name} ist neu und noch nicht freigegeben", "Verleihbar erst nach der ersten Prüfung"


# Wert des Filters in der Teileliste, Symbol, Farbe, Titel und Zusatz für mehrere Teile
PART_TASKS = {
    "due": ("shield", "soon", "Teile ohne gültige Prüfung", "Bis zur Prüfung nicht verleihbar:"),
    "locked": ("lock", "late", "Teile sind gesperrt", ""),
    "new": ("box", "soon", "neue Teile sind noch nicht freigegeben", ""),
}


def _parts(rows: list[Row], status: str, *, to_round: bool = False) -> list[Task]:
    """Höchstens eine Zeile; sie zählt mit demselben Filter wie die Teileliste.

    `to_round`: Ein einzelnes Teil geht mit einem Klick in die eigene Prüfungsrunde, außer es ist
    gesperrt; dann zuerst nachsehen, warum.
    """
    test = next(test for value, _, test in listing.STATUS_FILTERS if value == status)
    found = [row for row in rows if test(row)]
    if not found:
        return []
    icon, tone, title, detail = PART_TASKS[status]
    if len(found) == 1:
        text = _single_part(found[0], status)
        if to_round and found[0].status != PartStatus.LOCKED:
            url = reverse("inspections:part_to_round", args=[found[0].part.pk])
            return [Task(icon, tone, *text, url, "In Runde legen", post=True)]
        url = reverse("inventory:part_detail", args=[found[0].part.pk])
        return [Task(icon, tone, *text, url, "Teil öffnen")]
    names = [Name(_eis(row), reverse("inventory:part_detail", args=[row.part.pk])) for row in found]
    url = f"{reverse('inventory:part_list')}?status={status}"
    heading = f"{len(found)} {title}"
    return [Task(icon, tone, heading, detail, url, "Liste öffnen", **_shared(names))]


# --- Prüfungsrunden ---


def _unsigned(user: User) -> list[Task]:
    url = f"{reverse('inspections:round_mode')}?ansicht=signatur"
    rounds = list(inspections.unsigned_rounds(user).annotate(found=Count("results", distinct=True)))
    if len(rounds) > SINGLE:
        title = f"{len(rounds)} Prüfungsrunden warten auf deine Signatur"
        detail = "Die Ergebnisse wirken erst mit der Signatur"
        return [Task("key", "soon", title, detail, url, "Signieren", primary=True)]
    return [
        Task(
            "key",
            "soon",
            f"Prüfungsrunde #{round_.pk} wartet auf deine Signatur",
            f"{round_.found} Ergebnis{'se wirken' if round_.found != 1 else ' wirkt'} erst mit der "
            "Signatur",
            url,
            "Signieren",
            primary=True,
        )
        for round_ in rounds
    ]


def _doubts() -> list[Task]:
    """Teile, bei denen jemand an der Theke „Unsicher“ gewählt hat (#234)."""
    found = decisions.count()
    if not found:
        return []
    title = f"{parts_text(found)} zu entscheiden"
    detail = "An der Theke war jemand unsicher; bis zur Entscheidung gesperrt"
    url = reverse("inventory:decisions")
    return [Task("warning", "soon", title, detail, url, "Ansehen", primary=True)]


def _open_round(user: User) -> list[Task]:
    round_ = inspections.open_round(user)
    if round_ is None:
        return []
    results = [result for _, result in inspections.collected(round_)]
    done = sum(result is not None for result in results)
    return [
        Task(
            "shield",
            "return",
            f"Prüfungsrunde #{round_.pk} ist noch offen",
            f"{done} von {parts_text(len(results)).replace('Teile', 'Teilen')} erfasst"
            if results
            else "Noch keine Teile",
            reverse("inspections:round_mode"),
            "Weiter prüfen",
        )
    ]


def tasks(user: User, board: Board, rows: list[Row]) -> list[Task]:
    """Was jetzt zu tun ist, das Dringendste zuerst; nur, wofür die Person das Recht hat."""
    lend = has_right(user, Right.LEND)
    stock = has_right(user, Right.MANAGE_PARTS)
    inspect = has_right(user, Right.INSPECT)
    late = _bookings(board.overdue, _overdue, "Rückgaben sind überfällig", "ueberfaellig")
    pickups = _bookings(board.pickups, _pickup, "Abholungen stehen an", "abholen")
    returns = _bookings(board.returns, _return, "Rückgaben heute", "zurueck")
    return [
        *(late if lend else []),
        *(_doubts() if inspect else []),
        *(_unsigned(user) if inspect else []),
        *(_parts(rows, "due", to_round=inspect) if stock else []),
        *([*pickups, *returns] if lend else []),
        *(_open_round(user) if inspect else []),
        *(_parts(rows, "locked") if stock else []),
        *(_parts(rows, "new", to_round=inspect) if stock else []),
    ]


# --- Prüfungen je Woche ---


@dataclass(frozen=True)
class Bar:
    label: str
    count: int
    width: str  # als Text: Django schriebe Zahlen in der Vorlage sonst mit Komma
    url: str = ""  # genau diese Teile unter „Nächste Prüfungen“
    late: bool = False


@dataclass(frozen=True)
class Inspections:
    until: date
    bars: list[Bar]
    url: str

    @property
    def total(self) -> int:
        return sum(bar.count for bar in self.bars)


def _span(first: date, last: date) -> str:
    start = f"{first:%d.}" if first.month == last.month else f"{first:%d.%m.}"
    return f"{start}–{last:%d.%m.}"


def due_per_week(rows: Iterable[Row], today: date) -> Inspections:
    """Was „Nächste Prüfungen“ für die nächsten 30 Tage zeigt, je Kalenderwoche gezählt."""
    until = today + AHEAD
    days = [row.next_due for row in rows if row.next_due is None or row.next_due <= until]
    dated = [day for day in days if day is not None]
    counts = [("überfällig", sum(day < today for day in dated), "schnell=ueberfaellig")]
    if len(days) > len(dated):  # Dafür kennt die Liste keinen Filter, also ohne Link.
        counts.insert(0, ("erste Prüfung offen", len(days) - len(dated), ""))
    first, label = today, "diese Woche"
    while first <= until:
        last = min(monday(first) + WEEK - DAY, until)
        count = sum(first <= day <= last for day in dated)
        counts.append((label or _span(first, last), count, f"von={first}&bis={last}"))
        first, label = last + DAY, ""
    highest = max(count for _, count, _ in counts) or 1
    listing_url = reverse("inspections:next_due")
    bars = [
        Bar(
            name,
            count,
            f"{100 * count / highest:.1f}%",
            f"{listing_url}?{query}" if count and query else "",
            late=name == "überfällig",
        )
        for name, count, query in counts
    ]
    return Inspections(until, bars, f"{listing_url}?schnell=30")


# --- Seite ---


def context(user: User, params: Mapping[str, str]) -> dict[str, Any]:
    """Alles für die Vorlage; gleich viele Abfragen bei wenigen und vielen Teilen und Vorgängen."""
    today = lending.today()
    axis = timeline.axis_for(params.get("datum", ""), today)
    board = loans.build(axis, extend=False)
    rows = listing.load()
    inspected = [row for row in rows if not row.retired and not row.no_ppe]
    stock = has_right(user, Right.MANAGE_PARTS)
    mail = mail_status.lines(today) if has_right(user, Right.REMINDERS) else []
    return {
        "today": today,
        "free": sum(row.free for row in rows),
        "tasks": tasks(user, board, rows),
        "inspections": due_per_week(inspected, today) if stock else None,
        "timeline": timeline.build(axis, board, inspected, names=has_right(user, Right.LEND)),
        "mail": mail,
        "mail_stuck": any(line.stuck for line in mail),
    }
