"""Arten an der Theke: Kürzel aus der EI, Präfix als Einstellung (#127)."""

import pytest
from django.test import override_settings

from counter import kinds
from inventory.models import EventKind
from inventory.services import record_event
from tests.counter.conftest import MakePart
from tests.helpers import make_inspector

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("ei", "code"),
    [
        ("DAV-HL-G-143", "G"),
        ("dav-hl-ks-8", "KS"),
        (" DAV-HL-H-31-B ", "H"),
        ("DAV-HL-LVS-4", "LVS"),
        ("DAV-HL-G-", ""),
        ("DAV-HL-ABCD-1", ""),
        ("TST-L0001", ""),
        ("DAV-XY-G-1", ""),
    ],
)
def test_code_comes_from_the_ei(ei: str, code: str) -> None:
    assert kinds.code_of(ei) == code


@override_settings(PSAGENT_EI_PREFIX="SEK-")
def test_prefix_is_a_setting() -> None:
    assert kinds.code_of("SEK-G-1") == "G"
    assert kinds.code_of("DAV-HL-G-1") == ""


def test_numbers_sort_as_numbers() -> None:
    eis = ["DAV-HL-G-10", "DAV-HL-G-9", "DAV-HL-G-143", "DAV-HL-G-9-B"]

    assert sorted(eis, key=kinds.sort_key) == [
        "DAV-HL-G-9",
        "DAV-HL-G-9-B",
        "DAV-HL-G-10",
        "DAV-HL-G-143",
    ]


def test_quick_access_is_belt_via_ferrata_set_and_helmet() -> None:
    """Festlegung (Felix, 03.11.2026): Schnellzugriff G, KS, H; Gurte nach Größe."""
    assert [kind.code for kind in kinds.quick_kinds()] == ["G", "KS", "H"]
    assert [kind.code for kind in kinds.all_kinds() if kind.sized] == ["G"]
    assert {kind.code for kind in kinds.all_kinds()} >= {"S", "EX", "LVS"}


def test_parts_of_a_kind(make_part: MakePart) -> None:
    belt = make_part("DAV-HL-G-1")
    make_part("DAV-HL-GX-1", designation="Sonstiges")
    make_part("DAV-HL-H-1", designation="Helm")

    belt_kind = kinds.by_code("G")
    assert belt_kind is not None
    assert list(kinds.parts_of(belt_kind)) == [belt]


def next_eis(code: str, count: int, **options: int) -> list[str]:
    kind = kinds.by_code(code)
    assert kind is not None
    return kinds.next_eis(kind, count, **options)


def test_next_eis_follow_the_highest_number(make_part: MakePart) -> None:
    """Serienanlage (#224): Lücken bleiben frei, andere Arten und Schreibweisen zählen nicht."""
    assert next_eis("G", 2) == ["DAV-HL-G-1", "DAV-HL-G-2"]
    for ei in ("DAV-HL-G-9", "dav-hl-g-0143", "DAV-HL-GX-900", "DAV-HL-G-alt-950"):
        make_part(ei, designation="Klettergurt")

    assert next_eis("G", 3) == ["DAV-HL-G-144", "DAV-HL-G-145", "DAV-HL-G-146"]


def test_next_eis_never_reuse_a_number(make_part: MakePart) -> None:
    """Auch ausgesonderte Teile behalten ihre EI; eine Nummer mit Zusatz gilt als vergeben."""
    retired = make_part("DAV-HL-H-12")
    record_event(retired, EventKind.RETIRED, actor=make_inspector(), comment="Test, Riss")
    make_part("DAV-HL-H-3-B")

    assert next_eis("H", 1) == ["DAV-HL-H-13"]
    assert next_eis("H", 3, start=2) == ["DAV-HL-H-2", "DAV-HL-H-4", "DAV-HL-H-5"]
