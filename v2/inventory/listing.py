"""Teileliste (#289): eine Zeile je Teil mit Stand, Belegung und Filter mit Anzahl.

Keine eigene Fachregel: „frei“ ist, was `lending.services.unavailability_by_part` für heute oder für
den gewählten Zeitraum (`von`, `bis`) nicht beanstandet; sonst steht der Grund dabei, wie bei der
Suche im Kalender. Ein Filter fragt nach einer Eigenschaft, nicht nach dem Etikett in der Spalte:
Ein gesperrtes Teil mit fälliger Prüfung steht unter „Gesperrt“ und unter „Prüfung fällig“. Nur
„Frei“ richtet sich nach dem Zeitraum, die übrigen Filter meinen heute. Die Zahl an einem Filter
zählt immer die Liste, die er zusammen mit den übrigen Filtern öffnet.

Jede Rolle sieht die Liste. Zeilen kennen deshalb nur Status und Tage einer Ausleihe, nie die
Person.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from urllib.parse import urlencode

from django.db.models import Prefetch

from core.axis import Axis, Lane, Strip, parse_day
from counter import kinds
from inspections.services import next_inspections_due
from inventory.models import Component, Part, PartStatus
from inventory.services import search_parts
from inventory.sizes import SIZE_CHOICES, covers
from lending import board
from lending import services as lending
from lending.models import ACTIVE_STATUSES, Loan, LoanStatus

OTHER_KIND = "sonstige"
# Belegung: die laufende Woche und die drei danach, mit Zeitraum ab dessen erster Woche.
AXIS_WEEKS = 4


@dataclass(frozen=True)
class Period:
    """Gewählter Zeitraum, beide Tage eingeschlossen."""

    start: date
    end: date

    def __str__(self) -> str:
        first = (
            f"{self.start:%d.%m.}" if self.start.year == self.end.year else f"{self.start:%d.%m.%Y}"
        )
        return f"{first}–{self.end:%d.%m.%Y}"


@dataclass(frozen=True)
class Tag:
    """Etikett in der Spalte „Status“; `tone` ist die CSS-Klasse, der Text sagt dasselbe."""

    text: str
    tone: str


@dataclass(frozen=True)
class Booked:
    """Eine Ausleihe im Ausschnitt: Status und Tage als Text und als Balken."""

    text: str
    strips: tuple[Strip, ...]


@dataclass(frozen=True)
class Row:
    part: Part
    status: PartStatus
    reasons: tuple[str, ...]  # gegen eine Ausgabe heute oder im Zeitraum; leer = frei
    next_due: date | None
    no_ppe: bool
    kinds: frozenset[str]
    today: date
    period: Period | None = None
    lent_until: date | None = None
    reserved_until: date | None = None
    bookings: tuple[Booked, ...] = ()

    @property
    def lane(self) -> Lane:
        return Lane(tuple(strip for booked in self.bookings for strip in booked.strips))

    @property
    def free(self) -> bool:
        return not self.reasons

    @property
    def retired(self) -> bool:
        return self.status == PartStatus.RETIRED

    @property
    def due(self) -> bool:
        """Ohne gültige Prüfung nicht verleihbar. Neue Teile haben dafür ihren eigenen Status."""
        if self.retired or self.no_ppe or not self.part.is_released():
            return False
        return self.next_due is None or self.next_due < self.today

    @property
    def sizes(self) -> list[str]:
        """Größen der Bauteile, jede einmal, zum Anzeigen."""
        found = (component.get_size_display() for component in self.part.components.all())
        return list(dict.fromkeys(size for size in found if size))

    def fits(self, size: str) -> bool:
        return any(covers(component.size, size) for component in self.part.components.all())

    @property
    def tags(self) -> list[Tag]:
        """„frei“ oder alles, was heute gegen eine Ausgabe spricht.

        Beides zugleich geht nur bei einer Ausgabe vor dem ersten Tag der Ausleihe: Bis dahin ist
        das Teil nach der Regel frei, aber schon unterwegs. Mit Zeitraum zählt nur dieser; warum
        ein Teil dann nicht frei ist, steht in `reasons`.
        """
        if self.period:
            return [
                Tag("frei", "status-released") if self.free else Tag("nicht frei", "status-locked")
            ]
        if self.retired:
            return [Tag("ausgesondert", "status-retired")]
        tags = [Tag("frei", "status-released")] if self.free else []
        if self.status == PartStatus.LOCKED:
            tags.append(Tag("gesperrt", "status-locked"))
        if not self.part.is_released():
            tags.append(Tag("neu, nicht freigegeben", "status-new"))
        if self.due:
            tags.append(Tag("Prüfung fällig", "status-lent"))
        if self.lent_until is not None and self.lent_until < self.today:
            tags.append(Tag(f"überfällig seit {self.lent_until:%d.%m.}", "status-locked"))
        elif self.lent_until is not None:
            tags.append(Tag(f"unterwegs bis {self.lent_until:%d.%m.}", "status-reserved"))
        elif self.reserved_until is not None:
            tags.append(Tag(f"reserviert bis {self.reserved_until:%d.%m.}", "status-reserved"))
        return tags


# Wert in der Adresse, Beschriftung, Eigenschaft. Ohne Wert: alles im Bestand. Ausgesonderte Teile
# zeigt nur ihr eigener Filter.
STATUS_FILTERS: tuple[tuple[str, str, Callable[[Row], bool]], ...] = (
    ("", "Im Bestand", lambda row: not row.retired),
    ("free", "Frei", lambda row: row.free),
    ("lent", "Unterwegs", lambda row: not row.retired and row.lent_until is not None),
    ("locked", "Gesperrt", lambda row: row.status == PartStatus.LOCKED),
    ("due", "Prüfung fällig", lambda row: row.due),
    ("new", "Neu", lambda row: not row.retired and not row.part.is_released()),
    ("retired", "Ausgesondert", lambda row: row.retired),
)


def _kinds(part: Part, known: Iterable[str]) -> frozenset[str]:
    """Art-Kürzel der Bauteile wie an der Theke; andere Schreibweisen zählen als „Sonstige“."""
    codes = (kinds.code_of(component.ei) for component in part.components.all())
    return frozenset(code if code in known else OTHER_KIND for code in codes)


def load(query: str = "", period: Period | None = None, axis: Axis | None = None) -> list[Row]:
    """Alle Teile zur Suche, auch ausgesonderte; gleich viele Abfragen bei wenigen und vielen."""
    parts = list(
        search_parts(
            Part.objects.prefetch_related(
                Prefetch("components", queryset=Component.objects.order_by("position")), "events"
            ),
            query,
        )
    )
    parts.sort(key=_order)
    return rows_for(parts, period, axis)


def rows_for(
    parts: list[Part], period: Period | None = None, axis: Axis | None = None
) -> list[Row]:
    """Stand je Teil, heute oder im Zeitraum; auch für die Einzelheiten neben der Liste."""
    today = lending.today()
    known = [kind.code for kind in kinds.all_kinds()]
    due = next_inspections_due(parts)
    wanted = period or Period(today, today)
    reasons = lending.unavailability_by_part(parts, wanted.start, wanted.end)
    loans: dict[int, list[Loan]] = defaultdict(list)
    for loan in Loan.objects.filter(part__in=parts, status__in=ACTIVE_STATUSES).order_by(
        "period", "id"
    ):
        loans[loan.part_id].append(loan)
    return [
        Row(
            part=part,
            status=part.status(),
            reasons=tuple(reasons[part.pk]),
            next_due=due[part.pk],
            no_ppe=part.has_no_ppe(),
            kinds=_kinds(part, known),
            today=today,
            period=period,
            lent_until=_until(loans[part.pk], LoanStatus.LENT, today),
            reserved_until=_until(loans[part.pk], LoanStatus.RESERVED, today),
            bookings=_bookings(loans[part.pk], axis) if axis else (),
        )
        for part in parts
    ]


def _until(loans: list[Loan], status: LoanStatus, today: date) -> date | None:
    """Letzter Tag der ältesten: Sie muss zuerst zurück. Reserviert nur, wenn es heute gilt."""
    for loan in loans:
        if loan.status == status and (status == LoanStatus.LENT or loan.start <= today <= loan.end):
            return loan.end
    return None


def _bookings(loans: list[Loan], axis: Axis) -> tuple[Booked, ...]:
    """Was vom Ausschnitt belegt ist, ohne Namen."""
    found = []
    for loan in loans:
        if strips := axis.strips(*board.spans(loan, axis.today)):
            if loan.is_overdue(axis.today):
                text = f"überfällig seit {loan.end:%d.%m.}"
            else:
                word = "unterwegs" if loan.status == LoanStatus.LENT else "reserviert"
                text = f"{word} {loan.start:%d.%m.}–{loan.end:%d.%m.}"
            found.append(Booked(text, strips))
    return tuple(found)


def _order(part: Part) -> tuple[str, tuple[str, int, str]]:
    """Nach Bezeichnung, gleiche nach EI (G-9 vor G-10)."""
    components = part.components.all()
    return part.name.casefold(), kinds.sort_key(components[0].ei if components else "")


# --- Filter ---


@dataclass(frozen=True)
class Option:
    label: str
    count: int
    url: str
    selected: bool


@dataclass(frozen=True)
class Filter:
    """Ein Filter mit seinen Werten; `chosen` ist die Beschriftung des gewählten Werts."""

    options: list[Option]

    @property
    def chosen(self) -> str:
        return next(option.label for option in self.options if option.selected)


@dataclass(frozen=True)
class Listing:
    rows: list[Row]
    status: Filter
    kind: Filter
    size: Filter
    query: str
    values: dict[str, str]  # gewählte Filter mit Zeitraum, ohne die Suche
    axis: Axis
    period: Period | None
    period_error: str
    today_url: str  # dieselben Filter ohne Zeitraum

    @property
    def filtered(self) -> bool:
        return bool(self.query or self.values)


Test = Callable[[Row], bool]


def _kind_tests() -> dict[str, tuple[str, Test]]:
    def test(code: str) -> Test:
        return lambda row: code in row.kinds

    named = {kind.code: (kind.label, test(kind.code)) for kind in kinds.all_kinds()}
    return {"": ("alle", _any), **named, OTHER_KIND: ("Sonstige", test(OTHER_KIND))}


def _size_tests() -> dict[str, tuple[str, Test]]:
    """„Passt für“: Ein Bereich wie M–XL passt für jede enthaltene Größe (#124)."""

    def test(size: str) -> Test:
        return lambda row: row.fits(size)

    single = {size: (label, test(size)) for size, label in SIZE_CHOICES if "-" not in size}
    return {"": ("alle", _any), **single}


def _any(row: Row) -> bool:
    return True


def _period(params: Mapping[str, str]) -> tuple[Period | None, str]:
    """Zeitraum aus `von` und `bis` oder warum es keinen gibt."""
    given = [params.get(name, "").strip() for name in ("von", "bis")]
    if not any(given):
        return None, ""
    start, end = (parse_day(value) for value in given)
    if start is None or end is None:
        return None, "Für einen Zeitraum bitte „von“ und „bis“ angeben."
    if problem := lending.period_problem(start, end):
        return None, problem
    return Period(start, end), ""


def _url(given: Mapping[str, str]) -> str:
    return f"?{urlencode({name: value for name, value in given.items() if value})}"


def build(params: Mapping[str, str]) -> Listing:
    """Liste und Filter zur Adresse. Unbekannte Werte gelten als nicht gewählt."""
    query = params.get("q", "").strip()
    period, error = _period(params)
    span = {"von": f"{period.start:%Y-%m-%d}", "bis": f"{period.end:%Y-%m-%d}"} if period else {}
    today = lending.today()
    axis = Axis.around(today, AXIS_WEEKS, period.start if period else today)
    if period:
        axis = replace(axis, chosen=(period.start, period.end))
    tests: dict[str, dict[str, tuple[str, Test]]] = {
        "status": {value: (label, test) for value, label, test in STATUS_FILTERS},
        "art": _kind_tests(),
        "groesse": _size_tests(),
    }
    chosen = {
        name: params[name] for name in tests if params.get(name) and params[name] in tests[name]
    }
    rows = load(query, period, axis)

    def matching(selection: Mapping[str, str]) -> list[Row]:
        active = [options[selection.get(name, "")][1] for name, options in tests.items()]
        return [row for row in rows if all(test(row) for test in active)]

    def option(name: str, value: str, label: str) -> Option:
        selection = {**chosen, name: value}
        return Option(
            label=label,
            count=len(matching(selection)),
            url=_url({"q": query, **selection, **span}),
            selected=chosen.get(name, "") == value,
        )

    def filter_(name: str, *, hide_empty: bool) -> Filter:
        options = [option(name, value, label) for value, (label, _) in tests[name].items()]
        if hide_empty:
            options = [entry for entry in options if entry.count or entry.selected]
        return Filter(options)

    return Listing(
        rows=matching(chosen),
        status=filter_("status", hide_empty=False),
        kind=filter_("art", hide_empty=True),
        size=filter_("groesse", hide_empty=True),
        query=query,
        values={**chosen, **span},
        axis=axis,
        period=period,
        period_error=error,
        today_url=_url({"q": query, **chosen}),
    )
