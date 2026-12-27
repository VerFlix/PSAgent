"""Reservieren am PC: Foto und Größe je Teil (#222).

Verfügbarkeit und Auswahl selbst prüfen `test_lending_views.py` und `test_overlap.py`, die Zahl
der Datenbankabfragen `tests/test_list_queries.py`.
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.test import Client, override_settings
from django.urls import reverse

from accounts.models import User
from inventory.models import EventKind, Part
from inventory.photos import save_photo
from inventory.services import create_system, record_event
from lending.models import Loan
from tests.helpers import make_photo
from tests.lending.conftest import DAY, TODAY, MakePart

pytestmark = pytest.mark.django_db

URL = reverse("lending:new_booking")
PERIOD = {"start": TODAY.isoformat(), "end": (TODAY + 3 * DAY).isoformat()}
MODEL = {"manufacturer": "Beispiel Bergsport", "model_name": "Kestrel"}


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


@pytest.fixture
def lender_client(client: Client, lender: User) -> Client:
    client.force_login(lender)
    return client


def rows(html: str) -> dict[str, str]:
    """Tabellenzeilen nach EI (in der Spalte EI)."""
    body = html[html.index("<tbody>") : html.index("</tbody>")]
    return {
        found[1]: row
        for row in re.split(r"<tr[^>]*>", body)
        if (found := re.search(r"<td>(TST-[^<]+)</td>", row))
    }


def load(client: Client, **params: str) -> str:
    response = client.get(URL, {**PERIOD, **params})
    assert response.status_code == 200
    return response.content.decode()


def small(photo: Any) -> str:
    return f'src="{reverse("inventory:photo_small", args=[photo.pk])}"'


def model_photo(part: Part) -> Any:
    return save_photo(part, make_photo(), "m.jpg", component=part.components.get(), actor=None)


def test_photo_and_size_stand_in_the_row_of_the_part(
    lender_client: Client, make_part: MakePart
) -> None:
    first = make_part(ei="TST-P1", size="S", **MODEL)
    make_part(ei="TST-P2", size="M-XL", **MODEL)
    own = make_part(ei="TST-P3", size="K1", **MODEL)
    of_model = model_photo(first)
    of_part = save_photo(own, make_photo("red"), "e.jpg", actor=None)

    found = rows(load(lender_client))

    for ei, photo, size in (
        ("TST-P1", of_model, "S"),
        ("TST-P2", of_model, "M–XL"),
        ("TST-P3", of_part, "Kindergurt 1"),
    ):
        assert found[ei].count(small(photo)) == 1
        assert f">Größe {size}</span>" in found[ei]
        assert f'alt="Foto von {ei} Klettergurt Kestrel, groß ansehen"' in found[ei]
    assert "Modellfoto: Die Farbe kann abweichen." in found["TST-P1"]
    assert "Modellfoto" not in found["TST-P3"]


def test_part_without_photo_and_size(lender_client: Client, make_part: MakePart) -> None:
    make_part(ei="TST-P1")

    row = rows(load(lender_client))["TST-P1"]

    assert "<svg" in row and "<img" not in row and "<dialog" not in row
    assert "Größe" not in row
    assert "<td>Klettergurt</td>" in row


def test_system_names_every_size_once(lender_client: Client) -> None:
    create_system(
        "Set",
        [
            {"designation": "Gurt", "ei": "TST-S1", "size": "M"},
            {"designation": "Brustgurt", "ei": "TST-S2", "size": "M"},
            {"designation": "Helm", "ei": "TST-S3", "size": "S-L"},
            {"designation": "Karabiner", "ei": "TST-S4"},
        ],
    )

    row = rows(load(lender_client))["TST-S1, TST-S2, TST-S3, TST-S4"]

    assert ">Größe M, S–L</span>" in row


def test_unavailable_part_keeps_photo_and_reason(
    lender_client: Client, make_part: MakePart
) -> None:
    free, locked = make_part(ei="TST-P1", **MODEL), make_part(ei="TST-P2", **MODEL)
    photo = model_photo(free)
    record_event(locked, EventKind.LOCKED, actor=None, comment="Naht offen")

    html = load(lender_client)

    row = rows(html)["TST-P2"]
    assert small(photo) in row and "ist gesperrt" in row and 'name="teil"' not in row
    assert html.count('<tr class="unavailable">') == 1
    assert html.index('<tr class="unavailable">') < html.index("<td>TST-P2</td>")
    assert f'name="teil" value="{free.pk}"' in rows(html)["TST-P1"]


def test_switch_of_the_account_does_not_apply_here(
    lender_client: Client, lender: User, make_part: MakePart
) -> None:
    """„Fotos anzeigen“ (#221) gilt für Prüfmodus, Teileliste und Teileseite."""
    photo = model_photo(make_part(**MODEL))
    User.objects.filter(pk=lender.pk).update(show_photos=False)

    html = load(lender_client)

    assert small(photo) in html and "Fotos anzeigen" not in html


def test_photos_and_choice_stay_after_an_error(lender_client: Client, make_part: MakePart) -> None:
    chosen, other = make_part(ei="TST-P1", **MODEL), make_part(ei="TST-P2", **MODEL)
    photo = model_photo(chosen)
    data = {**PERIOD, "q": "", "teil": [str(chosen.pk)], "action": "reserve"}

    response = lender_client.post(URL, data)

    html = response.content.decode()
    assert response.status_code == 400 and not Loan.objects.exists()
    found = rows(html)
    assert small(photo) in found["TST-P1"] and small(photo) in found["TST-P2"]
    assert re.search(rf'value="{chosen.pk}"[^>]* checked>', found["TST-P1"])
    assert f'value="{other.pk}"' in found["TST-P2"] and " checked" not in found["TST-P2"]


def test_small_photos_load_late_and_never_submit(
    lender_client: Client, make_part: MakePart
) -> None:
    """Lange Listen laden Fotos erst beim Blättern; ein Klick aufs Foto sendet nichts ab."""
    model_photo(make_part(ei="TST-P1", **MODEL))

    row = rows(load(lender_client))["TST-P1"]

    images = re.findall(r"<img[^>]*>", row)
    assert len(images) == 2 and all('loading="lazy"' in image for image in images)
    assert row.count("<button") == row.count('<button type="button"') == 2
