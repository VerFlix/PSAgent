"""Fotos der Teile an der Theke (#217): Ausgabe, Unterschrift, Rückgabe und EI-Vorschläge.

Das Foto hilft beim Erkennen, die EI bleibt maßgeblich; es kommt keine Fachlogik dazu.
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from inventory.models import Part, Photo
from inventory.photos import photos_for, save_photo
from inventory.services import create_system, link_document
from lending.models import Borrower
from lending.services import reserve
from tests.counter.conftest import DAY, NEXT_DUE, TODAY, MakePart
from tests.counter.test_checkout import BORROWER, PARTS, SIGN, start
from tests.counter.test_returns import lent_out, return_url
from tests.helpers import adopt_inspection, make_photo

pytestmark = pytest.mark.django_db

SUGGESTIONS = reverse("counter:part_suggestions")
MODEL = {"manufacturer": "Beispiel Bergsport", "model_name": "Dohle"}
HINT = "Modellfoto: Die Farbe kann abweichen. Es zählt die EI auf dem Etikett."


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path):
        yield


def model_photo(part: Part) -> Photo:
    component = part.components.all()[0]
    return save_photo(part, make_photo("orange"), "a.jpg", component=component, actor=None)


def own_photo(part: Part) -> Photo:
    return save_photo(part, make_photo("green"), "b.jpg", actor=None)


def small(photo: Photo) -> str:
    return reverse("inventory:photo_small", args=[photo.pk])


def large(photo: Photo) -> str:
    return reverse("inventory:photo_large", args=[photo.pk])


def lines(page: str) -> list[str]:
    """Die Teilezeilen der Seite, jede samt ihrer Großansicht."""
    return re.findall(r'<li class="line.*?</li>', page, re.DOTALL)


def choose(client: Client, *parts: Part) -> str:
    """Neue Ausgabe mit diesen Teilen (per EI); gibt die Seite „Teile“ zurück."""
    start(client)
    for part in parts:
        client.post(PARTS, {"ei": part.components.all()[0].ei})
    return client.get(PARTS).content.decode()


def to_signature(client: Client, borrower: Borrower) -> str:
    client.post(BORROWER, {"waehlen": borrower.pk})
    client.post(BORROWER, {"unveraendert": "1"})
    return client.get(SIGN).content.decode()


def assert_right_photos(rows: list[str], model: Photo, own: Photo) -> None:
    """Zeile 1 mit Modellfoto, Zeile 2 mit eigenem Foto, Zeile 3 mit Platzhalter."""
    with_model, with_own, without = rows
    assert small(model) in with_model and large(model) in with_model and HINT in with_model
    assert small(own) in with_own and large(own) in with_own and HINT not in with_own
    assert "<img" not in without and "<dialog" not in without
    assert '<span class="thumb" aria-hidden="true">' in without


@pytest.fixture
def helmets(make_part: MakePart) -> list[Part]:
    """Drei Helme: Modellfoto, gleiches Modell mit eigenem Foto, anderes Modell ohne Foto."""
    return [
        make_part("DAV-HL-H-1", designation="Helm A", **MODEL),
        make_part("DAV-HL-H-2", designation="Helm B", **MODEL),
        make_part("DAV-HL-H-3", designation="Helm C"),
    ]


def test_photos_in_the_chosen_lines(client_lender: Client, helmets: list[Part]) -> None:
    model, own = model_photo(helmets[0]), own_photo(helmets[1])

    page = choose(client_lender, *helmets)

    assert_right_photos(lines(page), model, own)


def test_photos_before_the_signature(
    client_lender: Client, helmets: list[Part], borrower: Borrower
) -> None:
    model, own = model_photo(helmets[0]), own_photo(helmets[1])
    choose(client_lender, *helmets)

    page = to_signature(client_lender, borrower)

    assert_right_photos(lines(page), model, own)


def test_photos_when_picking_up_a_reservation(
    client_lender: Client, helmets: list[Part], borrower: Borrower
) -> None:
    model, own = model_photo(helmets[0]), own_photo(helmets[1])
    booking = reserve(borrower, helmets, TODAY, TODAY + 2 * DAY, actor=None)
    client_lender.post(reverse("counter:checkout_reservations"), {"vorgang": booking.pk})
    client_lender.post(BORROWER, {"unveraendert": "1"})

    rows = lines(client_lender.get(SIGN).content.decode())

    assert_right_photos(rows, model, own)
    assert all('name="ausleihe"' in row for row in rows)


def test_photos_on_return(client_lender: Client, helmets: list[Part], borrower: Borrower) -> None:
    model, own = model_photo(helmets[0]), own_photo(helmets[1])
    booking = lent_out(borrower, helmets, 3)

    page = client_lender.get(return_url(booking)).content.decode()

    assert_right_photos(lines(page), model, own)


def test_photo_is_not_part_of_the_checkbox_label(
    client_lender: Client, helmets: list[Part], borrower: Borrower
) -> None:
    """Sonst setzt oder löscht das Antippen des Fotos das Häkchen „zurück“."""
    model_photo(helmets[0])
    booking = lent_out(borrower, helmets, 3)

    page = client_lender.get(return_url(booking)).content.decode()

    labels = re.findall(r"<label.*?</label>", page, re.DOTALL)
    assert labels and not any("thumb" in label or "<dialog" in label for label in labels)


@pytest.mark.parametrize("purpose", ["ausgabe", "rueckgabe", "schaden"])
def test_small_photos_in_the_suggestions(
    client_lender: Client, helmets: list[Part], borrower: Borrower, purpose: str
) -> None:
    model, own = model_photo(helmets[0]), own_photo(helmets[1])
    if purpose == "rueckgabe":
        lent_out(borrower, helmets, 3)
    start(client_lender)

    page = client_lender.get(SUGGESTIONS, {"ei": "DAV-HL-H-", "fuer": purpose}).content.decode()

    first, second, third = re.findall(r"<li>.*?</li>", page, re.DOTALL)
    assert small(model) in first and small(own) in second
    assert "<img" not in third and "thumb" in third
    assert "<dialog" not in page  # Antippen wählt das Teil; eine Großansicht gibt es hier nicht.


def test_large_view_names_the_part(client_lender: Client, make_part: MakePart) -> None:
    belt = make_part(
        "DAV-HL-G-1",
        size="M-XL",
        manufacturer="Beispiel Bergsport",
        model_name="Kestrel",
        year_of_manufacture=2024,
    )
    model_photo(belt)

    (row,) = lines(choose(client_lender, belt))

    dialog = re.search(r"<dialog.*?</dialog>", row, re.DOTALL)
    assert dialog is not None
    for text in ("DAV-HL-G-1", "Klettergurt Kestrel", "Beispiel Bergsport", "M–XL", "2024"):
        assert text in dialog[0]


def test_large_view_of_a_system_lists_all_eis(client_lender: Client, borrower: Borrower) -> None:
    components: list[dict[str, Any]] = [
        {"designation": "Gurt", "ei": "DAV-HL-G-7", "manufacturer": "Beispiel A"},
        {"designation": "Set", "ei": "DAV-HL-KS-7", "manufacturer": "Beispiel B"},
    ]
    system = create_system("Klettersteig-Paket", components)
    system.documents.add(link_document("https://example.org/gal/paket.pdf", title="GAL Paket"))
    adopt_inspection([system], next_due=NEXT_DUE)
    own_photo(system)
    booking = lent_out(borrower, [system], 3)

    (row,) = lines(client_lender.get(return_url(booking)).content.decode())

    dialog = re.search(r"<dialog.*?</dialog>", row, re.DOTALL)
    assert dialog is not None
    assert "DAV-HL-G-7, DAV-HL-KS-7" in dialog[0] and "Klettersteig-Paket" in dialog[0]
    assert "Beispiel A" not in dialog[0]  # Hersteller gilt nur für ein Bauteil, nicht fürs System


def test_every_photo_has_an_alternative_text(
    client_lender: Client, helmets: list[Part], borrower: Borrower
) -> None:
    model_photo(helmets[0])
    page = choose(client_lender, *helmets)
    pages = [
        page,
        client_lender.get(SUGGESTIONS, {"ei": "DAV-HL-H-", "fuer": "schaden"}).content.decode(),
        to_signature(client_lender, borrower),
        client_lender.get(return_url(lent_out(borrower, helmets, 3))).content.decode(),
    ]

    for text in pages:
        images = re.findall(r"<img[^>]*>", text)
        assert images and all(re.search(r'alt="Foto[^"]*"', image) for image in images)


# --- Abfragen ---


def queries(client: Client, url: str, **params: str) -> list[str]:
    with CaptureQueriesContext(connection) as captured:
        assert client.get(url, params).status_code == 200
    return [query["sql"] for query in captured]


def about_photos(found: list[str]) -> int:
    return sum('FROM "inventory_photo"' in sql for sql in found)


def test_queries_do_not_grow_with_the_parts(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    """Unterschrift und Rückgabe: gleich viele Abfragen für ein Teil und für sechs Teile."""
    parts = [make_part(f"DAV-HL-H-{i}", designation="Helm", **MODEL) for i in range(1, 8)]
    model_photo(parts[0])
    own_photo(parts[1])
    counts: dict[str, list[int]] = {"sign": [], "return": []}
    for chosen in (parts[:1], parts[1:]):
        choose(client_lender, *chosen)
        to_signature(client_lender, borrower)
        counts["sign"].append(len(queries(client_lender, SIGN)))
        booking = lent_out(borrower, chosen, 3)
        counts["return"].append(len(queries(client_lender, return_url(booking))))

    assert counts["sign"][0] == counts["sign"][1]
    assert counts["return"][0] == counts["return"][1]


def test_photo_queries_in_the_parts_step(client_lender: Client, make_part: MakePart) -> None:
    """Schritt „Teile“ prüft die Verfügbarkeit je Teil (#228); die Fotos kommen in zwei Abfragen."""
    parts = [make_part(f"DAV-HL-H-{i}", designation="Helm", **MODEL) for i in range(1, 8)]
    model_photo(parts[0])

    choose(client_lender, parts[0])
    one = about_photos(queries(client_lender, PARTS))
    choose(client_lender, *parts[1:])
    six = about_photos(queries(client_lender, PARTS))

    assert one == six == 2


def test_photos_for_loads_missing_components_at_once(make_part: MakePart) -> None:
    for i in range(1, 7):
        make_part(f"DAV-HL-H-{i}", designation="Helm", **MODEL)
    model_photo(Part.objects.earliest("pk"))

    with CaptureQueriesContext(connection) as captured:
        found = photos_for(Part.objects.all())

    assert len(found) == 6
    assert len(captured) == 4  # Teile, Bauteile, Modellfotos, eigene Fotos
