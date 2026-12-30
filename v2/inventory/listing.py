"""Teileliste (#289): eine Zeile je Teil mit seinem Stand von heute und Filter mit Anzahl.

Keine eigene Fachregel: „frei“ ist, was `lending.services.unavailability_by_part` für heute nicht
beanstandet. Ein Filter fragt nach einer Eigenschaft, nicht nach dem Etikett in der Spalte: Ein
gesperrtes Teil mit fälliger Prüfung steht unter „Gesperrt“ und unter „Prüfung fällig“. Die Zahl an
einem Filter zählt immer die Liste, die er zusammen mit den übrigen Filtern öffnet.

Jede Rolle sieht die Liste. Zeilen kennen deshalb nur Status und Tage einer Ausleihe, nie die
Person.
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from django.db.models import Prefetch, Q

from counter import kinds
from inspections.services import next_inspections_due
from inventory.models import Component, Part, PartStatus
from inventory.services import search_parts
from inventory.sizes import SIZE_CHOICES, covers
from lending import services as lending
from lending.models import Loan, LoanStatus

OTHER_KIND = "sonstige"


@dataclass(frozen=True)
class Tag:
    """Etikett in der Spalte „Status“; `tone` ist die CSS-Klasse, der Text sagt dasselbe."""

    text: str
    tone: str


@dataclass(frozen=True)
class Row:
    part: Part
    status: PartStatus
    free: bool
    next_due: date | None
    no_ppe: bool
    kinds: frozenset[str]
    today: date
    lent_until: date | None = None
    reserved_until: date | None = None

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
        das Teil nach der Regel frei, aber schon unterwegs.
        """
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


def load(query: str = "") -> list[Row]:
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
    return rows_for(parts)


def rows_for(parts: list[Part]) -> list[Row]:
    """Stand von heute je Teil; auch für die Einzelheiten neben der Liste."""
    today = lending.today()
    known = [kind.code for kind in kinds.all_kinds()]
    due = next_inspections_due(parts)
    reasons = lending.unavailability_by_part(parts, today, today)
    current = (
        Loan.objects.filter(part__in=parts)
        .filter(Q(status=LoanStatus.LENT) | Q(status=LoanStatus.RESERVED, period__contains=today))
        .order_by("period", "id")
    )
    until: dict[tuple[int, str], date] = {}
    for loan in current:  # älteste zuerst: Sie muss als erste zurück
        until.setdefault((loan.part_id, loan.status), loan.end)
    return [
        Row(
            part=part,
            status=part.status(),
            free=not reasons[part.pk],
            next_due=due[part.pk],
            no_ppe=part.has_no_ppe(),
            kinds=_kinds(part, known),
            today=today,
            lent_until=until.get((part.pk, LoanStatus.LENT)),
            reserved_until=until.get((part.pk, LoanStatus.RESERVED)),
        )
        for part in parts
    ]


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
    values: dict[str, str]  # gewählte Filter, ohne die Suche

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


def build(params: Mapping[str, str]) -> Listing:
    """Liste und Filter zur Adresse. Unbekannte Werte gelten als nicht gewählt."""
    query = params.get("q", "").strip()
    tests: dict[str, dict[str, tuple[str, Test]]] = {
        "status": {value: (label, test) for value, label, test in STATUS_FILTERS},
        "art": _kind_tests(),
        "groesse": _size_tests(),
    }
    chosen = {
        name: params[name] for name in tests if params.get(name) and params[name] in tests[name]
    }
    rows = load(query)

    def matching(selection: Mapping[str, str]) -> list[Row]:
        active = [options[selection.get(name, "")][1] for name, options in tests.items()]
        return [row for row in rows if all(test(row) for test in active)]

    def option(name: str, value: str, label: str) -> Option:
        selection = {**chosen, name: value}
        given = {key: text for key, text in {"q": query, **selection}.items() if text}
        return Option(
            label=label,
            count=len(matching(selection)),
            url=f"?{urlencode(given)}" if given else "?",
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
        values=chosen,
    )
