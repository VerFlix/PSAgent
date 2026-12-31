"""Startseite (#237): was heute ansteht, je Rolle.

Drei Teile (Festlegung Felix, 23.12.2026):

- **Aufgaben** nach Dringlichkeit, ab Verleiher. Eine Zeile je Aufgabe mit direktem Knopf; mehr als
  `SINGLE` gleiche stehen in einer Zeile mit Anzahl, die zur gefilterten Liste führt.
- **Prüfungen der nächsten 30 Tage** je Woche, nur mit gültiger Sachkunde.
- **Zwei Wochen** ab Montag mit Abholungen, Rückgaben und Prüfungen, für alle. Wer nicht verleihen
  darf, sieht nur, wie viele Teile es sind, keine Person und keinen Vorgang.

Keine eigene Zählung: Jede Zahl entsteht mit derselben Regel wie die Liste, zu der sie führt
(`lending.board.FILTERS`, `inventory.listing.STATUS_FILTERS`). Gleich viele Abfragen bei wenigen und
vielen Teilen und Vorgängen.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import urlencode

from django.urls import reverse

from accounts.models import User
from accounts.rights import Right, has_right
from core.axis import DAY, Axis, monday
from inspections import services as inspections
from inventory import listing, lock_digest
from inventory.listing import STATUS_FILTERS, Row
from lending import board, digest, reminders
from lending import services as lending
from lending.board import Phase, Trip

# So viele gleiche Aufgaben stehen einzeln da, jede mit eigenem Knopf.
SINGLE = 2
# So viele Namen nennt eine gemeinsame Zeile, so viele Einträge zeigt ein Tag; der Rest als Zahl.
NAMED = 3
DUE_DAYS = 30


def _link(view: str, *args: object, **params: object) -> str:
    query = f"?{urlencode(params)}" if params else ""
    return reverse(view, args=args) + query


def _parts(count: int) -> str:
    return "1 Teil" if count == 1 else f"{count} Teile"


# --- Aufgaben ---


@dataclass(frozen=True)
class Named:
    """Ein Vorgang oder Teil in einer gemeinsamen Zeile."""

    text: str
    url: str
    note: str = ""


@dataclass(frozen=True)
class Task:
    title: str
    icon: str
    tone: str  # Farbe des Symbols (CSS-Klasse); der Titel sagt dasselbe
    button: str
    url: str
    context: str = ""  # wozu der Knopf gehört, für Vorleseprogramme
    detail: str = ""
    named: tuple[Named, ...] = ()
    more: int = 0  # so viele weitere, die nicht genannt sind
    primary: bool = False
    post: bool = False  # Der Knopf ändert etwas und schickt deshalb ein Formular.


def _together(
    title: str, icon: str, tone: str, url: str, named: list[Named], detail: str = ""
) -> Task:
    """Viele gleiche Aufgaben in einer Zeile."""
    return Task(
        title=title,
        icon=icon,
        tone=tone,
        button="Liste öffnen",
        url=url,
        context=title,
        detail=detail,
        named=tuple(named[:NAMED]),
        more=max(len(named) - NAMED, 0),
    )


@dataclass(frozen=True)
class Matter:
    """Was an einem Vorgang ansteht: nur die Phasen, auf die der Filter zutrifft."""

    trip: Trip
    phases: list[Phase]

    @property
    def name(self) -> str:
        return self.trip.booking.borrower.display_name

    @property
    def count(self) -> int:
        return sum(phase.parts for phase in self.phases)

    @property
    def names(self) -> str:
        return ", ".join(phase.names for phase in self.phases)

    def url(self, view: str) -> str:
        return reverse(f"lending:{view}", args=[self.trip.booking.pk])


def _matters(trips: Iterable[Trip], chosen: str) -> list[Matter]:
    _, test = board.FILTERS[chosen]
    found = (Matter(trip, [phase for phase in trip.phases if test(phase)]) for trip in trips)
    return [matter for matter in found if matter.phases]


def _overdue(trips: Iterable[Trip]) -> list[Task]:
    found = _matters(trips, "ueberfaellig")
    if len(found) > SINGLE:
        named = [Named(m.name, m.url("booking_detail"), m.phases[0].late) for m in found]
        url = _link("lending:overview", nur="ueberfaellig")
        return [_together(f"{len(found)} Rückgaben überfällig", "clock", "danger", url, named)]
    return [
        Task(
            title=f"{matter.name}: Rückgabe {matter.phases[0].late} überfällig",
            icon="clock",
            tone="danger",
            button="Vorgang öffnen",
            url=matter.url("booking_detail"),
            context=f"von {matter.name}",
            detail=f"{matter.names}, fällig war der {matter.phases[0].end:%d.%m.%Y}",
        )
        for matter in found
    ]


def _pickups(trips: Iterable[Trip]) -> list[Task]:
    found = _matters(trips, "abholen")
    if len(found) > SINGLE:
        named = [Named(m.name, m.url("booking_detail"), _parts(m.count)) for m in found]
        url = _link("lending:overview", nur="abholen")
        return [_together(f"{len(found)} Abholungen stehen an", "out", "ok", url, named)]
    tasks = []
    for matter in found:
        first = min(matter.phases, key=lambda phase: phase.start)
        back = f"zurück am {first.end:%d.%m.%Y}"
        if first.start < first.today:
            title = f"{matter.name} hat {_parts(matter.count)} noch nicht abgeholt"
            back = f"reserviert ab {first.start:%d.%m.}, {back}"
        else:
            title = f"{matter.name} holt heute {_parts(matter.count)} ab"
        tasks.append(
            Task(
                title=title,
                icon="out",
                tone="ok",
                button="Ausgeben",
                url=matter.url("booking_checkout"),
                context=f"an {matter.name}",
                detail=f"{matter.names}, {back}",
                primary=True,
            )
        )
    return tasks


def _returns(trips: Iterable[Trip]) -> list[Task]:
    found = _matters(trips, "zurueck")
    if len(found) > SINGLE:
        named = [Named(m.name, m.url("booking_detail"), _parts(m.count)) for m in found]
        url = _link("lending:overview", nur="zurueck")
        return [_together(f"{len(found)} Rückgaben heute", "back", "info", url, named)]
    return [
        Task(
            title=f"{matter.name} bringt heute {_parts(matter.count)} zurück",
            icon="back",
            tone="info",
            button="Zurücknehmen",
            url=matter.url("booking_return"),
            context=f"von {matter.name}",
            detail=matter.names,
        )
        for matter in found
    ]


def _ei(row: Row) -> str:
    components = row.part.components.all()
    return components[0].ei if components else ""


def _in_status(rows: Iterable[Row], chosen: str) -> list[Row]:
    test = next(test for value, _, test in STATUS_FILTERS if value == chosen)
    return [row for row in rows if test(row)]


def _part_task(
    found: list[Row], chosen: str, one: str, many: str, icon: str, detail: str, *, inspect: bool
) -> list[Task]:
    """Teile mit gleichem Stand in einer Zeile. `inspect`: Ein einzelnes geht in die Runde."""
    if len(found) > 1:
        named = [Named(_ei(row), _link("inventory:part_detail", row.part.pk)) for row in found]
        url = _link("inventory:part_list", status=chosen)
        return [_together(f"{len(found)} {many}", icon, "warn", url, named, detail)]
    return [
        Task(
            title=f"{row.part.name} {_ei(row)} {one}",
            icon=icon,
            tone="warn",
            button="In Runde legen" if inspect else "Teil öffnen",
            url=_link(
                "inspections:part_to_round" if inspect else "inventory:part_detail", row.part.pk
            ),
            context=f"{row.part.name} {_ei(row)}",
            detail=detail,
            post=inspect,
        )
        for row in found
    ]


def _due_parts(rows: Iterable[Row]) -> list[Task]:
    found = sorted(_in_status(rows, "due"), key=lambda row: row.next_due or date.min)
    return _part_task(
        found,
        "due",
        "ohne gültige Prüfung",
        "Teile ohne gültige Prüfung",
        "shield",
        "bis zur Prüfung nicht verleihbar",
        inspect=True,
    )


def _new_parts(rows: Iterable[Row], *, inspect: bool) -> list[Task]:
    return _part_task(
        _in_status(rows, "new"),
        "new",
        "ist neu und nicht freigegeben",
        "neue Teile ohne Freigabe",
        "box",
        "vor der ersten Prüfung nicht verleihbar",
        inspect=inspect,
    )


def _locked_parts(rows: Iterable[Row]) -> list[Task]:
    locks = [(lock, row) for row in _in_status(rows, "locked") if (lock := row.part.current_lock())]
    locks.sort(key=lambda pair: (pair[0].at, pair[0].pk), reverse=True)
    detail = f"seit {locks[0][0].at:%d.%m.%Y}: {locks[0][0].comment}" if len(locks) == 1 else ""
    return _part_task(
        [row for _, row in locks],
        "locked",
        "ist gesperrt",
        "Teile gesperrt",
        "lock",
        detail,
        inspect=False,
    )


def _unsigned(user: User) -> list[Task]:
    rounds = list(inspections.unsigned_rounds(user))
    if not rounds:
        return []
    one = len(rounds) == 1
    results = rounds[0].current_results().count() if one else 0
    effect = "Die Ergebnisse wirken erst mit der Signatur."
    return [
        Task(
            title=f"{rounds[0]} wartet auf deine Signatur"
            if one
            else f"{len(rounds)} Prüfungsrunden warten auf deine Signatur",
            icon="key",
            tone="warn",
            button="Signieren",
            url=_link("inspections:round_mode", ansicht="signieren"),
            detail=f"{results} Ergebnis{'' if results == 1 else 'se'}. {effect}" if one else effect,
            primary=True,
        )
    ]


def _running(user: User) -> list[Task]:
    round_ = inspections.open_round(user)
    total = round_.collected.count() if round_ else 0
    if round_ is None or not total:
        return []
    done = total - len(inspections.pending_parts(round_))
    return [
        Task(
            title=f"{round_} läuft",
            icon="shield",
            tone="info",
            button="Weiter prüfen",
            url=_link("inspections:round_mode"),
            detail=f"{done} von {total} Teil{'' if total == 1 else 'en'} mit Ergebnis"
            + (", noch nicht abgeschlossen" if done == total else ""),
        )
    ]


def _mail(today: date) -> list[Task]:
    """Fällige Mails, die der tägliche Lauf nicht gesendet hat (`docs/runbooks/mail-m365.md`)."""
    waiting = []
    if count := reminders.unsent(today):
        waiting.append(f"{count} Erinnerung{'' if count == 1 else 'en'} an Entleiher")
    if digest.unsent(today):
        waiting.append("Sammelmail zu überfälligen Ausleihen")
    if lock_digest.unsent(today):
        waiting.append("Sammelmail zu neuen Sperren")
    if not waiting:
        return []
    return [
        Task(
            title="Fällige E-Mails sind nicht rausgegangen",
            icon="mail",
            tone="warn",
            button="Verwaltung öffnen",
            url=_link("administration"),
            detail=f"{', '.join(waiting)}: fällig seit gestern oder länger",
        )
    ]


def _tasks(user: User, today: date, trips: list[Trip], rows: list[Row]) -> list[Task]:
    """Nach Dringlichkeit: versäumt, wartet auf jemanden, heute dran, danach der Rest."""
    inspect = has_right(user, Right.INSPECT)
    return [
        *_overdue(trips),
        *(_unsigned(user) if inspect else []),
        *(_due_parts(rows) if inspect else []),
        *(_mail(today) if has_right(user, Right.REMINDERS) else []),
        *_pickups(trips),
        *_returns(trips),
        *(_running(user) if inspect else []),
        *(
            [*_new_parts(rows, inspect=inspect), *_locked_parts(rows)]
            if has_right(user, Right.MANAGE_PARTS)
            else []
        ),
    ]


# --- Prüfungen je Woche ---


@dataclass(frozen=True)
class DueWeek:
    label: str
    count: int
    width: str  # Balken in Prozent des größten; als Text, denn Django schriebe sonst ein Komma
    url: str = ""
    late: bool = False


@dataclass(frozen=True)
class DueWeeks:
    until: date
    total: int
    weeks: list[DueWeek]
    url: str


def _needs_inspection(rows: Iterable[Row]) -> list[Row]:
    """Wie die Liste „Nächste Prüfungen“: auch gesperrte Teile, aber keine mit „keine PSA“."""
    return [row for row in rows if not row.retired and not row.no_ppe]


def _due_weeks(rows: Iterable[Row], today: date) -> DueWeeks:
    until = today + timedelta(days=DUE_DAYS)
    dates = [row.next_due for row in _needs_inspection(rows)]
    entries = [
        (
            "überfällig",
            sum(day is not None and day < today for day in dates),
            {"schnell": "ueberfaellig"},
        )
    ]
    if missing := dates.count(None):
        entries.append(("ohne Termin", missing, {}))
    start = today
    while start <= until:
        end = min(monday(start) + 6 * DAY, until)
        label = "diese Woche" if start == today else f"{start:%d.%m.}–{end:%d.%m.}"
        count = sum(day is not None and start <= day <= end for day in dates)
        entries.append((label, count, {"von": start.isoformat(), "bis": end.isoformat()}))
        start = end + DAY
    largest = max(count for _, count, _ in entries) or 1
    return DueWeeks(
        until=until,
        total=sum(count for _, count, _ in entries),
        weeks=[
            DueWeek(
                label=label,
                count=count,
                width=f"{100 * count / largest:.1f}%",
                url=_link("inspections:next_due", **params) if count and params else "",
                late="schnell" in params,
            )
            for label, count, params in entries
        ],
        url=_link("inspections:next_due", schnell="30"),
    )


# --- Zwei Wochen ---


@dataclass(frozen=True)
class Entry:
    """Ein Eintrag an einem Tag. Ohne Namen (Viewer) steht nur die Zahl der Teile da."""

    title: str
    note: str = ""
    url: str = ""
    late: bool = False


@dataclass(frozen=True)
class Day:
    date: date
    today: bool
    entries: list[Entry]
    more: list[Entry]

    @property
    def weekend(self) -> bool:
        return self.date.weekday() > 4


@dataclass(frozen=True)
class Line:
    label: str
    icon: str
    days: list[Day]


def _loan_entries(
    trips: Iterable[Trip], axis: Axis, *, back: bool, names: bool
) -> dict[date, list[Entry]]:
    """Abholungen oder Rückgaben je Tag. Zurück kommt auch, was erst noch abgeholt wird.

    Was an einem vergangenen Tag steht, ist versäumt: Sonst stünde es nicht mehr da.
    """
    matters: dict[date, list[tuple[Trip, int]]] = defaultdict(list)
    for trip in trips:
        for phase in trip.phases:
            day = phase.end if back else phase.start
            # Nicht abgeholt und schon vorbei: Da kommt nichts mehr zurück.
            wanted = (phase.lent or day >= axis.today) if back else not phase.lent
            if wanted and axis.contains(day):
                matters[day].append((trip, phase.parts))
    found = {}
    for day, on_day in matters.items():
        late = day < axis.today
        missing = ("fehlt" if back else "offen") if late else ""
        if names:
            found[day] = [
                Entry(
                    title=trip.booking.borrower.display_name,
                    note=", ".join(filter(None, [_parts(count), missing])),
                    url=_link("lending:booking_detail", trip.booking.pk),
                    late=late,
                )
                for trip, count in on_day
            ]
        else:
            total = sum(count for _, count in on_day)
            found[day] = [Entry(title=_parts(total), note=missing, late=late)]
    return found


def _due_entries(rows: Iterable[Row], axis: Axis) -> dict[date, list[Entry]]:
    """Fällige Prüfungen: ein Teil mit EI, mehrere am selben Tag als Zahl."""
    by_day: dict[date, list[Row]] = defaultdict(list)
    for row in _needs_inspection(rows):
        if row.next_due and axis.contains(row.next_due):
            by_day[row.next_due].append(row)
    found = {}
    for day, due in by_day.items():
        late = day < axis.today
        note = "überfällig" if late else "fällig"
        if len(due) == 1:
            url = _link("inventory:part_detail", due[0].part.pk)
            entry = Entry(_ei(due[0]), note, url, late)
        else:
            url = _link("inspections:next_due", von=day.isoformat(), bis=day.isoformat())
            entry = Entry(_parts(len(due)), note, url, late)
        found[day] = [entry]
    return found


def _line(label: str, icon: str, entries: dict[date, list[Entry]], axis: Axis) -> Line:
    return Line(
        label,
        icon,
        [
            Day(day, day == axis.today, found[:NAMED], found[NAMED:])
            for day in axis.days
            for found in [entries.get(day, [])]
        ],
    )


# --- Alles zusammen ---


@dataclass(frozen=True)
class Start:
    today: date
    free: int
    days: list[Day]  # Kopf der zwei Wochen
    lines: list[Line]
    tasks: list[Task] | None  # None: Diese Rolle hat keine Aufgaben.
    due: DueWeeks | None

    @property
    def empty(self) -> bool:
        return not any(day.entries for line in self.lines for day in line.days)


def build(user: User) -> Start:
    today = lending.today()
    axis = Axis.around(today, 2, today)
    rows = listing.load()
    trips = board.build(axis, extend=False).trips
    lends = has_right(user, Right.LEND)
    pickups = _loan_entries(trips, axis, back=False, names=lends)
    returns = _loan_entries(trips, axis, back=True, names=lends)
    lines = [
        _line("Abholung", "out", pickups, axis),
        _line("Rückgabe", "back", returns, axis),
        _line("Prüfung", "shield", _due_entries(rows, axis), axis),
    ]
    return Start(
        today=today,
        free=len(_in_status(rows, "free")),
        days=_line("", "", {}, axis).days,
        lines=lines,
        tasks=_tasks(user, today, trips, rows) if lends else None,
        due=_due_weeks(rows, today) if has_right(user, Right.INSPECT) else None,
    )
