"""„Tauschen“ an der Theke als Auswahl mit Bildern (#218).

Angeboten werden dieselben freien Teile wie im Schnellzugriff, bei Gurten nur passende Größen. Der
Server nimmt nur an, was in dieser Auswahl steht, auch wenn die Anfrage von Hand gebaut ist.
"""

import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import Role, User
from inventory.models import EventKind, Part
from inventory.services import record_event, update_component
from lending.models import Borrower
from lending.services import reserve
from tests.counter.conftest import DAY, TODAY, MakePart
from tests.counter.test_checkout import PARTS, chosen_eis, start
from tests.counter.test_photos import HINT, MODEL, about_photos, model_photo, own_photo, small
from tests.counter.test_returns import lent_out
from tests.helpers import make_inspector

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path):
        yield


def options_url(part: Part) -> str:
    return reverse("counter:swap_options", args=[part.pk])


def options(client: Client, part: Part) -> str:
    """Die Auswahl für die Zeile mit diesem Teil, wie htmx sie lädt."""
    response = client.get(options_url(part), HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    return response.content.decode()


def tiles(page: str) -> list[str]:
    return re.findall(r"<li>.*?</li>", page, re.DOTALL)


def offered(page: str) -> list[str]:
    """Die angebotenen EIs in der Reihenfolge der Kacheln."""
    return [match[1] for tile in tiles(page) if (match := re.search(r"<strong>(.*?)</str", tile))]


def swap(client: Client, old: Part, new: Part | int | str) -> str:
    value = new.pk if isinstance(new, Part) else new
    data = {"tauschen": old.pk, "teil": value}
    return client.post(PARTS, data, follow=True).content.decode()


@pytest.fixture
def helmets(client_lender: Client, make_part: MakePart) -> list[Part]:
    """Drei freie Helme; H-1 ist gewählt."""
    parts = [make_part(f"DAV-HL-H-{i}", designation=f"Helm {i}", **MODEL) for i in (1, 2, 3)]
    start(client_lender)
    client_lender.post(PARTS, {"mehr": "H"})
    assert chosen_eis(client_lender) == ["DAV-HL-H-1"]
    return parts


# --- Auswahl ---


def test_options_show_all_free_parts_and_mark_the_current(
    client_lender: Client, helmets: list[Part]
) -> None:
    model, own = model_photo(helmets[0]), own_photo(helmets[1])
    update_component(helmets[2].components.get(), actor=None, model_name="Anderes Modell")

    page = options(client_lender, helmets[0])

    assert offered(page) == ["DAV-HL-H-1", "DAV-HL-H-2", "DAV-HL-H-3"]
    current, second, third = tiles(page)
    assert "jetzt gewählt" in current and 'aria-current="true"' in current
    assert "jetzt gewählt" not in second + third and "aria-current" not in second + third
    assert small(model) in current and small(own) in second and "Helm 2" in second
    assert "<img" not in third and "<svg" in third  # Platzhalter
    assert "Helm tauschen" in page and "15.10.2026" not in page and "22.10.2026" in page


def test_opening_the_options_changes_nothing(client_lender: Client, helmets: list[Part]) -> None:
    options(client_lender, helmets[0])

    assert chosen_eis(client_lender) == ["DAV-HL-H-1"]


def test_hint_about_model_photos_only_when_one_is_shown(
    client_lender: Client, helmets: list[Part]
) -> None:
    own_photo(helmets[1])
    without = options(client_lender, helmets[0])
    model_photo(helmets[0])
    with_model = options(client_lender, helmets[0])

    assert HINT not in without
    assert with_model.count(HINT) == 1


def test_belts_offer_the_same_sizes_as_before(client_lender: Client, make_part: MakePart) -> None:
    """Genau passende zuerst, dann die engsten Bereiche (#124); andere Größen fehlen."""
    wide = make_part("DAV-HL-G-1", size="M-XL")
    exact = make_part("DAV-HL-G-2", size="M")
    make_part("DAV-HL-G-3", size="L")
    make_part("DAV-HL-G-4", size="M-L")
    make_part("DAV-HL-G-5")
    start(client_lender)
    client_lender.post(PARTS, {"groesse": "G:M"})
    assert chosen_eis(client_lender) == ["DAV-HL-G-2"]

    page = options(client_lender, exact)

    assert offered(page) == ["DAV-HL-G-2", "DAV-HL-G-4", "DAV-HL-G-1"]
    first, second, _ = tiles(page)
    assert "Größe M · passt genau" in first and "verstellbar M–L" in second
    assert "passt genau" not in second

    swap(client_lender, exact, wide)
    assert chosen_eis(client_lender) == ["DAV-HL-G-1"]
    line = client_lender.get(PARTS).content.decode()
    assert "Größe M · Vorschlag, verstellbar M–XL" in line  # Die gewünschte Größe bleibt.
    assert offered(options(client_lender, wide)) == ["DAV-HL-G-2", "DAV-HL-G-4", "DAV-HL-G-1"]


def test_belts_without_a_size_stay_among_themselves(
    client_lender: Client, make_part: MakePart
) -> None:
    first = make_part("DAV-HL-G-1")
    make_part("DAV-HL-G-2")
    make_part("DAV-HL-G-3", size="M")
    start(client_lender)
    client_lender.post(PARTS, {"groesse": "G:"})

    page = options(client_lender, first)

    assert offered(page) == ["DAV-HL-G-1", "DAV-HL-G-2"]
    assert "ohne Größenangabe" in page and "passt genau" not in page


def test_parts_of_other_lines_are_missing(client_lender: Client, helmets: list[Part]) -> None:
    client_lender.post(PARTS, {"mehr": "H"})
    assert chosen_eis(client_lender) == ["DAV-HL-H-1", "DAV-HL-H-2"]

    assert offered(options(client_lender, helmets[0])) == ["DAV-HL-H-1", "DAV-HL-H-3"]
    assert offered(options(client_lender, helmets[1])) == ["DAV-HL-H-2", "DAV-HL-H-3"]


def test_current_part_that_is_no_longer_free_is_not_offered(
    client_lender: Client, helmets: list[Part], lender: User
) -> None:
    record_event(helmets[0], EventKind.LOCKED, actor=lender, comment="Riss")

    page = options(client_lender, helmets[0])

    assert offered(page) == ["DAV-HL-H-2", "DAV-HL-H-3"]
    assert "jetzt gewählt" not in page


def test_nothing_else_free_keeps_the_hint(client_lender: Client, make_part: MakePart) -> None:
    helmet = make_part("DAV-HL-H-1", designation="Helm")
    belt = make_part("DAV-HL-G-1", size="M")
    start(client_lender)
    client_lender.post(PARTS, {"mehr": "H"})
    client_lender.post(PARTS, {"groesse": "G:M"})

    for part, what in ((helmet, "Helm"), (belt, "Klettergurt (Größe M)")):
        page = options(client_lender, part)
        assert f"Kein anderes Teil frei: {what} bis 22.10.2026." in page
        assert "<dialog" not in page


def test_options_need_a_line_of_the_current_checkout(
    client_lender: Client, helmets: list[Part], make_part: MakePart
) -> None:
    by_hand = make_part("DAV-HL-S-21", designation="Einfachseil 50 m")
    client_lender.post(PARTS, {"ei": "DAV-HL-S-21"})

    foreign = options(client_lender, helmets[1])
    manual = options(client_lender, by_hand)
    client_lender.post(reverse("counter:checkout_new"))
    over = options(client_lender, helmets[0])

    assert "Diese Zeile gibt es nicht mehr." in foreign and "Diese Zeile" in over
    assert "Von Hand gewählte Teile" in manual
    assert "<dialog" not in foreign + manual + over


def test_photo_queries_do_not_grow(client_lender: Client, make_part: MakePart) -> None:
    """Die Fotos kommen in zwei Abfragen, egal wie viele Teile zur Wahl stehen."""
    first = make_part("DAV-HL-H-1", designation="Helm", **MODEL)
    model_photo(first)
    start(client_lender)
    client_lender.post(PARTS, {"mehr": "H"})
    counts = []
    for i in range(2, 9):
        make_part(f"DAV-HL-H-{i}", designation="Helm", **MODEL)
        if i in (2, 8):
            with CaptureQueriesContext(connection) as captured:
                assert len(tiles(options(client_lender, first))) == i
            counts.append(about_photos([query["sql"] for query in captured]))

    assert counts == [2, 2]


# --- Annehmen und abweisen ---


def test_chosen_part_replaces_the_line(client_lender: Client, helmets: list[Part]) -> None:
    client_lender.post(PARTS, {"mehr": "H"})

    swap(client_lender, helmets[0], helmets[2])

    assert chosen_eis(client_lender) == ["DAV-HL-H-3", "DAV-HL-H-2"]  # an derselben Stelle


def test_choosing_the_current_part_changes_nothing(
    client_lender: Client, helmets: list[Part]
) -> None:
    page = swap(client_lender, helmets[0], helmets[0])

    assert chosen_eis(client_lender) == ["DAV-HL-H-1"]
    assert 'class="notice' not in page


def test_second_tap_on_the_same_tile_is_harmless(
    client_lender: Client, helmets: list[Part]
) -> None:
    swap(client_lender, helmets[0], helmets[2])
    page = swap(client_lender, helmets[0], helmets[2])

    assert chosen_eis(client_lender) == ["DAV-HL-H-3"]
    assert 'class="notice' not in page


REJECTED = "Dieses Teil steht nicht zur Auswahl."


def test_unavailable_parts_are_rejected(
    client_lender: Client,
    helmets: list[Part],
    make_part: MakePart,
    borrower: Borrower,
    lender: User,
) -> None:
    """Gesperrt, verliehen, reserviert oder zu früh fällig: auch von Hand gebaut nicht tauschbar."""
    locked = make_part("DAV-HL-H-4", designation="Helm")
    record_event(locked, EventKind.LOCKED, actor=lender, comment="Riss")
    lent = make_part("DAV-HL-H-5", designation="Helm")
    lent_out(borrower, [lent], 3)
    reserved = make_part("DAV-HL-H-6", designation="Helm")
    reserve(borrower, [reserved], TODAY + 2 * DAY, TODAY + 3 * DAY, actor=None)
    due = make_part("DAV-HL-H-7", designation="Helm", next_due=TODAY + timedelta(days=3))

    assert offered(options(client_lender, helmets[0])) == ["DAV-HL-H-1", "DAV-HL-H-2", "DAV-HL-H-3"]
    for part in (locked, lent, reserved, due):
        assert REJECTED in swap(client_lender, helmets[0], part)
        assert chosen_eis(client_lender) == ["DAV-HL-H-1"]


def test_parts_outside_the_choice_are_rejected(
    client_lender: Client, helmets: list[Part], make_part: MakePart
) -> None:
    """Frei, aber andere Art oder schon in einer anderen Zeile; erfundene Nummern."""
    set_ = make_part("DAV-HL-KS-1", designation="Klettersteigset")
    client_lender.post(PARTS, {"mehr": "H"})

    for value in (set_, helmets[1], 999999, "", "abc", "-1"):
        assert REJECTED in swap(client_lender, helmets[0], value)
    without_part = client_lender.post(PARTS, {"tauschen": helmets[0].pk}, follow=True)

    assert REJECTED in without_part.content.decode()
    assert chosen_eis(client_lender) == ["DAV-HL-H-1", "DAV-HL-H-2"]


def test_belt_of_another_size_is_rejected(client_lender: Client, make_part: MakePart) -> None:
    medium = make_part("DAV-HL-G-1", size="M")
    make_part("DAV-HL-G-2", size="M")
    large = make_part("DAV-HL-G-3", size="L")
    start(client_lender)
    client_lender.post(PARTS, {"groesse": "G:M"})

    assert REJECTED in swap(client_lender, medium, large)
    assert chosen_eis(client_lender) == ["DAV-HL-G-1"]


def test_unknown_line_is_rejected(client_lender: Client, helmets: list[Part]) -> None:
    page = swap(client_lender, helmets[1], helmets[2])

    assert "Diese Zeile gibt es nicht mehr." in page
    assert chosen_eis(client_lender) == ["DAV-HL-H-1"]


def test_options_need_the_lending_right(client: Client, make_part: MakePart) -> None:
    part = make_part("DAV-HL-H-1", designation="Helm")
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    assert client.get(options_url(part)).status_code == 403
