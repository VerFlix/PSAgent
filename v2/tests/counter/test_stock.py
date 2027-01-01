"""Freie Teile nach Art, Größe und Anzahl (#290): dieselbe Regel für Theke und PC."""

from collections.abc import Callable
from itertools import combinations_with_replacement, permutations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from counter import kinds, stock
from counter.kinds import Kind
from counter.stock import Wish
from inventory.models import EventKind, Part
from inventory.services import create_system, record_event
from inventory.sizes import SIZES, covers
from lending.models import Borrower
from lending.services import reserve
from tests.counter.conftest import DAY, NEXT_DUE, TODAY, MakePart
from tests.helpers import adopt_inspection, make_inspector

pytestmark = pytest.mark.django_db


def kind(code: str) -> Kind:
    found = kinds.by_code(code)
    assert found is not None
    return found


def eis(offers: list[stock.Offer]) -> list[str]:
    return [offer.ei.removeprefix("DAV-HL-") for offer in offers]


def pick(*wishes: Wish, taken: tuple[Part, ...] = ()) -> list[list[str]]:
    free = stock.offers_by_kind(kinds.all_kinds(), TODAY + DAY)
    return [eis(found) for found in stock.pick(wishes, free, {part.pk for part in taken})]


Belt = Callable[[int, str], Part]


@pytest.fixture
def belt(make_part: MakePart) -> Belt:
    return lambda number, size: make_part(f"DAV-HL-G-{number}", size=size)


# --- Frei im ganzen Zeitraum ---


def test_offers_count_from_the_start_of_the_period(make_part: MakePart, borrower: Borrower) -> None:
    first, _second = make_part("DAV-HL-KS-1"), make_part("DAV-HL-KS-2")
    reserve(borrower, [first], TODAY + 3 * DAY, TODAY + 5 * DAY, actor=None)
    sets = kind("KS")

    # Die Theke gibt ab heute aus: Bis morgen ist das Set frei, über die Reservierung hinweg nicht.
    assert eis(stock.offers(sets, TODAY + DAY)) == ["KS-1", "KS-2"]
    assert eis(stock.offers(sets, TODAY + 7 * DAY)) == ["KS-2"]
    # Am PC beginnt der Zeitraum später.
    assert eis(stock.offers(sets, TODAY + 4 * DAY, start=TODAY + 4 * DAY)) == ["KS-2"]
    assert eis(stock.offers(sets, TODAY + 7 * DAY, start=TODAY + 6 * DAY)) == ["KS-1", "KS-2"]


def test_offers_of_all_kinds_match_each_kind(make_part: MakePart) -> None:
    make_part("DAV-HL-G-10", size="M")
    make_part("DAV-HL-G-9", size="M-XL")
    make_part("DAV-HL-H-1")
    make_part("DAV-HL-S-1", next_due=TODAY - DAY)
    make_part("TST-1")
    end = TODAY + DAY

    found = stock.offers_by_kind(kinds.all_kinds(), end)

    assert {code: eis(offers) for code, offers in found.items()} == {
        "G": ["G-9", "G-10"],
        "H": ["H-1"],
        "S": [],  # Bestand, aber nichts frei
    }
    for code, offers in found.items():
        assert offers == stock.offers(kind(code), end)
    assert stock.offers(kind("LVS"), end) == []


def test_kind_with_only_retired_parts_is_gone(make_part: MakePart) -> None:
    """Ausgesondertes ist kein Bestand; Gesperrtes schon, davon ist nur gerade nichts frei."""
    inspector = make_inspector()
    record_event(make_part("DAV-HL-KS-1"), EventKind.RETIRED, actor=inspector, comment="Riss")
    record_event(make_part("DAV-HL-H-1"), EventKind.LOCKED, actor=inspector, comment="Kratzer")

    assert stock.offers_by_kind(kinds.all_kinds(), TODAY + DAY) == {"H": []}


def test_offers_of_no_kind(make_part: MakePart) -> None:
    make_part("DAV-HL-G-1")

    assert stock.offers_by_kind([], TODAY + DAY) == {}


def test_offers_need_the_same_queries_for_many_parts_and_kinds(make_part: MakePart) -> None:
    def queries() -> int:
        with CaptureQueriesContext(connection) as captured:
            stock.offers_by_kind(every, TODAY + DAY)
        return len(captured)

    every = kinds.all_kinds()
    make_part("DAV-HL-G-1", size="M")
    few = queries()
    for number in range(2, 12):
        make_part(f"DAV-HL-G-{number}", size="M")
        make_part(f"DAV-HL-KS-{number}")
        make_part(f"DAV-HL-H-{number}")

    assert queries() == few


# --- Nach Anzahl wählen ---


def test_pick_takes_the_next_free_parts_like_the_counter(belt: Belt, make_part: MakePart) -> None:
    belt(1, "M-XL")
    belt(2, "M")
    belt(3, "M")
    belt(4, "S")
    make_part("DAV-HL-KS-7")
    make_part("DAV-HL-KS-8")
    make_part("DAV-HL-KS-9")

    assert pick(Wish(kind("G"), "M", 2), Wish(kind("KS"), None, 2)) == [
        ["G-2", "G-3"],
        ["KS-7", "KS-8"],
    ]
    # Genau passende zuerst, dann verstellbare.
    assert pick(Wish(kind("G"), "M", 3)) == [["G-2", "G-3", "G-1"]]


def test_pick_fills_what_it_can(belt: Belt) -> None:
    belt(1, "S")
    belt(2, "M")

    assert pick(Wish(kind("G"), "S", 2), Wish(kind("G"), "M", 1)) == [["G-1"], ["G-2"]]


def test_pick_leaves_chosen_parts_alone(belt: Belt) -> None:
    chosen = belt(1, "M")
    belt(2, "M")

    assert pick(Wish(kind("G"), "M", 2), taken=(chosen,)) == [["G-2"]]


def test_pick_without_size(belt: Belt) -> None:
    belt(1, "")
    belt(2, "M")

    assert pick(Wish(kind("G"), stock.NO_SIZE, 2)) == [["G-1"]]


@pytest.mark.parametrize("order", [("M", "L"), ("L", "M")])
def test_adjustable_belt_goes_where_nothing_else_fits(belt: Belt, order: tuple[str, ...]) -> None:
    """Für M ist M–L der engere Gurt; dann bliebe für L keiner, obwohl beide zu versorgen sind."""
    belt(1, "M-L")
    belt(2, "XS-M")

    found = dict(zip(order, pick(*(Wish(kind("G"), size, 1) for size in order)), strict=True))

    assert found == {"M": ["G-2"], "L": ["G-1"]}


def test_nothing_is_missing_that_could_be_provided() -> None:
    """Alle Bestände aus drei Gurten: gewählt ist immer so viel, wie überhaupt möglich ist."""
    belts = kind("G")
    sizes = ("M", "S", "L")
    wishes = [Wish(belts, size, 1) for size in sizes]
    for stored in combinations_with_replacement(SIZES, 3):
        free = [stock.Offer(Part(pk=n), f"DAV-HL-G-{n}", size) for n, size in enumerate(stored, 1)]
        possible = max(
            sum(covers(size, wanted) for size, wanted in zip(order, sizes, strict=True))
            for order in permutations(stored)
        )

        found = stock.pick(wishes, {"G": free}, set())

        assert sum(len(offers) for offers in found) == possible, stored
        assert len({offer.part.pk for offers in found for offer in offers}) == possible
        for wanted, offers in zip(sizes, found, strict=True):
            assert all(covers(offer.size, wanted) for offer in offers)


def test_part_with_two_kinds_is_picked_once(make_part: MakePart) -> None:
    both = create_system(
        "Leihset",
        [
            {"designation": "Gurt", "ei": "DAV-HL-G-1", "size": "M"},
            {"designation": "Klettersteigset", "ei": "DAV-HL-KS-1"},
        ],
    )
    adopt_inspection([both], next_due=NEXT_DUE)

    assert pick(Wish(kind("G"), "M", 1), Wish(kind("KS"), None, 1)) == [["G-1"], []]
    make_part("DAV-HL-G-2", size="M")
    # Der Gurt kommt dann aus einem anderen Teil, das Set bleibt für das Klettersteigset.
    assert pick(Wish(kind("G"), "M", 1), Wish(kind("KS"), None, 1)) == [["G-2"], ["KS-1"]]
