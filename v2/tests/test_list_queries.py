"""Listen und Theke brauchen gleich viele Abfragen, egal wie viele Teile es gibt (#228)."""

from collections.abc import Callable
from datetime import timedelta
from functools import partial

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from emergency.binder import _parts as binder_parts
from inventory.export import parts_for_export, rows
from inventory.models import EquipmentModel, EventKind, Part, Photo
from inventory.services import create_product, link_document, record_event
from tests.helpers import adopt_inspection, make_inspector

pytestmark = pytest.mark.django_db

FEW, MANY = 10, 60
KINDS = (("G", "Klettergurt", "M"), ("H", "Helm", ""), ("KS", "Klettersteigset", ""))
DAY = timedelta(days=1)


def add_parts(first: int, last: int) -> None:
    """Künstliche Teile der Schnellzugriff-Arten: die meisten frei, dazu gesperrte, fällige, neue
    und solche mit „keine PSA“. Alle haben ein Modellfoto, einige ein eigenes (ohne Dateien)."""
    today = timezone.localdate()
    document = link_document(f"https://example.org/gal/{first}.pdf", title="GAL Testmodell")
    parts = []
    for number in range(first, last + 1):
        code, name, size = KINDS[number % len(KINDS)]
        part = create_product(
            {
                "designation": name,
                "ei": f"DAV-HL-{code}-{number}",
                "size": size,
                "manufacturer": "Beispiel Bergsport",
                "model_name": f"Modell {code}",
            }
        )
        part.documents.add(document)
        parts.append(part)
        if number % 5 == 0:
            Photo.objects.create(part=part, image="fotos/x.jpg", thumbnail="fotos/x-klein.jpg")
    for model in EquipmentModel.objects.all():
        Photo.objects.get_or_create(
            equipment_model=model,
            defaults={"image": "fotos/m.jpg", "thumbnail": "fotos/m-klein.jpg"},
        )
    *inspected, new, no_ppe = parts
    adopt_inspection(inspected, next_due=today + 200 * DAY)
    adopt_inspection(inspected[:1], next_due=today - DAY)
    record_event(inspected[1], EventKind.LOCKED, actor=None, comment="Testgrund")
    record_event(no_ppe, EventKind.NO_PPE_SET, actor=None)
    assert new.status() == "new"


@pytest.fixture
def staff(client: Client) -> Client:
    client.force_login(make_inspector(role=Role.ADMIN))
    return client


def queries(action: Callable[[], object]) -> int:
    with CaptureQueriesContext(connection) as captured:
        action()
    return len(captured)


def few_and_many(action: Callable[[], object]) -> tuple[int, int]:
    """Abfragen mit wenigen und, nach dem Auffüllen des Bestands, mit vielen Teilen."""
    few = queries(action)
    add_parts(FEW + 1, MANY)
    assert Part.objects.count() == MANY
    return few, queries(action)


@pytest.mark.parametrize(
    ("view", "with_period", "marker"),
    [
        ("home", False, "menu-count"),  # Zähler im Menü, auf jeder Seite (#286)
        ("counter:today", False, "Klettergurt"),
        ("lending:new_booking", False, "klein.jpg"),  # mit Fotos (#222)
        ("lending:calendar", True, "Klettergurt"),
        ("inspections:next_due", False, "DAV-HL-G-"),
        ("inventory:part_list", False, "klein.jpg"),  # mit Fotos (#221)
        ("inventory:part_list", True, "ist gesperrt"),  # „frei von bis“ mit Gründen (#289)
        ("inventory:model_list", False, "Modell G"),  # Katalog (#224)
    ],
)
def test_page_queries_do_not_grow_with_the_parts(
    staff: Client, view: str, with_period: bool, marker: str
) -> None:
    today = timezone.localdate()
    period = {"von": today.isoformat(), "bis": (today + 7 * DAY).isoformat()}
    add_parts(1, FEW)

    def load() -> None:
        response = staff.get(reverse(view), period if with_period else {})
        assert response.status_code == 200
        assert marker in response.content.decode()

    few, many = few_and_many(load)

    assert few == many


def test_panel_queries_do_not_grow_with_the_parts(staff: Client) -> None:
    """Einzelheiten neben der Teileliste (#289)."""
    add_parts(1, FEW)
    url = reverse("inventory:part_detail", args=[Part.objects.order_by("pk")[3].pk])

    few, many = few_and_many(lambda: staff.get(url, headers={"HX-Request": "true"}))

    assert few == many


def test_counter_queries_do_not_grow_with_the_parts(staff: Client) -> None:
    """Ausgabe an der Theke: Schritt „Teile“ und „Tauschen“."""
    add_parts(1, FEW)
    staff.post(reverse("counter:checkout_new"))
    staff.post(reverse("counter:checkout_period"), {"tage": 7})
    staff.post(reverse("counter:checkout_parts"), {"mehr": "H"})
    helmet = next(
        part
        for part in Part.objects.filter(components__ei__startswith="DAV-HL-H-").order_by("pk")
        if staff.get(reverse("counter:swap_options", args=[part.pk])).context.get("tiles")
    )
    pages = [
        reverse("counter:checkout_parts"),
        reverse("counter:swap_options", args=[helmet.pk]),
    ]

    def load() -> list[int]:
        return [queries(partial(staff.get, url)) for url in pages]

    few = load()
    add_parts(FEW + 1, MANY)

    assert load() == few


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(lambda: rows(parts_for_export(None, with_retired=True)), id="export"),
        pytest.param(binder_parts, id="notfallmappe"),
    ],
)
def test_export_and_binder_queries_do_not_grow(content: Callable[[], list[object]]) -> None:
    add_parts(1, FEW)

    few, many = few_and_many(content)

    assert few == many
    assert len(content()) == MANY
