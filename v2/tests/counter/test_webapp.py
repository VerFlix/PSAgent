"""Theke als Web-App (#157): Manifest, Symbole und wo Chrome die Installation anbietet.

Was nur am echten Tablet zu sehen ist (Vollbild ohne Leisten), steht als Prüfung in
`docs/theke.md`; ob Chrome das Manifest annimmt, prüft `tests/e2e/test_webapp_e2e.py`.
"""

import re
from math import hypot
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.staticfiles import finders
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse
from PIL import Image

from accounts.devices import register_device
from accounts.models import Role
from counter.urls import urlpatterns
from tests.helpers import make_inspector
from tests.test_colors import variables

pytestmark = pytest.mark.django_db

LINK = re.compile(r'<link rel="manifest" href="([^"]+)">')
# Seiten der Theke ohne Nummer in der Adresse; die Einstellungen gehören an den PC (nur Admin),
# die übrigen liefern nur Seitenteile oder leiten weiter.
PAGES = ["home", "checkout_period", "checkout_reservations", "returns", "damage_report", "today"]
NO_PAGE = {
    "checkout_unsure",  # braucht eine laufende Ausgabe
    "checkout_new",
    "part_suggestions",
    "swap_options",
    "borrower_search",
    "settings",
    # Brauchen eine angefangene Ausgabe oder eine Ausleihe; gleiche Grundvorlage.
    "checkout_parts",
    "checkout_borrower",
    "checkout_sign",
    "checkout_damaged",
    "return_booking",
    "extend",
}


def use_device(client: Client, *, counter: bool) -> None:
    """Macht den Test-Client zum Vereinsgerät, auf Wunsch der Art „Theke“."""
    response = HttpResponse()
    admin = make_inspector(role=Role.ADMIN)
    register_device("Tablet Ausgabe", actor=admin, response=response, counter=counter)
    client.cookies.update(response.cookies)


def manifest_link(client: Client, url: str) -> str | None:
    response = client.get(url)
    assert response.status_code == 200, url
    found = LINK.search(response.content.decode())
    return found[1] if found else None


def manifest(client: Client) -> dict[str, Any]:
    return client.get(reverse("manifest")).json()  # type: ignore[no-any-return]


def icons(client: Client) -> dict[tuple[str, str], Path]:
    """Die Bilddateien zu den Symbolen, nach Größe und Zweck."""
    found = {}
    for icon in manifest(client)["icons"]:
        path = finders.find(icon["src"].removeprefix(settings.STATIC_URL))
        assert path, icon["src"]
        found[icon["sizes"], icon["purpose"]] = Path(path)
    return found


def test_manifest_is_public_and_complete(client: Client) -> None:
    """Chrome lädt das Manifest ohne Cookies, also ohne Anmeldung."""
    response = client.get("/manifest.webmanifest")

    assert response.status_code == 200
    assert response["Content-Type"] == "application/manifest+json"
    assert not response.cookies
    data = response.json()
    assert data["name"] == "PSAgent Theke"
    assert data["short_name"] == "Theke"
    assert data["lang"] == "de"
    assert data["start_url"] == data["id"] == reverse("counter:home")
    assert data["display"] == "fullscreen"
    assert data["display_override"] == ["fullscreen", "standalone"]


def test_scope_covers_the_counter_login(client: Client) -> None:
    """Außerhalb des Bereichs zeigt Chrome wieder die Adressleiste."""
    scope = manifest(client)["scope"]

    for name in ("counter:home", "accounts:login", "accounts:counter_login", "emergency:index"):
        assert reverse(name).startswith(scope), name


def test_manifest_is_checked_for_changes(client: Client) -> None:
    """Die Adressen der Symbole ändern sich mit der Prüfsumme; alte Dateien gibt es nicht mehr."""
    assert client.get(reverse("manifest"))["Cache-Control"] == "no-cache"


def test_manifest_cannot_be_changed(client: Client) -> None:
    assert client.post(reverse("manifest")).status_code == 405


def test_manifest_uses_the_colors_of_the_app(client: Client) -> None:
    colors = variables()
    data = manifest(client)

    assert data["theme_color"] == colors["accent"]  # Kopfleiste (`.topbar`)
    assert data["background_color"] == colors["bg"]


def test_icons_exist_in_both_sizes(client: Client) -> None:
    found = icons(client)

    assert set(found) == {
        (size, purpose) for size in ("192x192", "512x512") for purpose in ("any", "maskable")
    }
    for (size, _), path in found.items():
        with Image.open(path) as image:
            assert image.format == "PNG"
            assert "x".join(map(str, image.size)) == size
    assert all(icon["type"] == "image/png" for icon in manifest(client)["icons"])


def test_maskable_icons_survive_a_round_mask(client: Client) -> None:
    """Android schneidet rund zu: Grund bis zum Rand, das Zeichen im Kreis von 80 %."""
    for (_, purpose), path in icons(client).items():
        with Image.open(path) as source:
            image = source.convert("RGBA")
        width = image.width
        pixels = image.tobytes()
        colors = [pixels[start : start + 4] for start in range(0, len(pixels), 4)]
        ground = colors[0]
        if purpose == "any":
            assert ground[3] == 0  # abgerundete Ecken
            continue
        middle = (width - 1) / 2
        drawn = [
            hypot(index % width - middle, index // width - middle)
            for index, color in enumerate(colors)
            if color != ground
        ]
        assert all(color[3] == 255 for color in colors)
        assert drawn and max(drawn) <= 0.4 * width


def test_every_counter_page_is_listed_here() -> None:
    assert {pattern.name for pattern in urlpatterns} == {*PAGES, *NO_PAGE}


def test_counter_pages_link_the_manifest_on_the_counter_device(client: Client) -> None:
    use_device(client, counter=True)
    client.force_login(make_inspector(role=Role.LENDER, qualified=False))

    for name in PAGES:
        assert manifest_link(client, reverse(f"counter:{name}")) == reverse("manifest"), name


def test_login_on_the_counter_device_links_the_manifest(client: Client) -> None:
    """Das Gerät meldet nach jedem Vorgang ab: Meist steht dort die Anmeldung."""
    use_device(client, counter=True)

    for name in ("accounts:login", "accounts:counter_login"):
        assert manifest_link(client, reverse(name)) == reverse("manifest"), name


def test_normal_pages_do_not_link_the_manifest(client: Client) -> None:
    use_device(client, counter=True)
    client.force_login(make_inspector(role=Role.LENDER, qualified=False))

    for name in ("inventory:part_list", "lending:calendar", "emergency:index", "accounts:account"):
        assert manifest_link(client, reverse(name)) is None, name


@pytest.mark.parametrize("club_device", [False, True], ids=["eigenes Gerät", "Vereins-PC"])
def test_other_devices_are_not_offered_an_installation(client: Client, club_device: bool) -> None:
    """Festlegung (Felix, 05.11.2026): keine Installation am PC, auch nicht auf `/theke/`."""
    if club_device:
        use_device(client, counter=False)
    assert manifest_link(client, reverse("accounts:login")) is None
    assert manifest_link(client, reverse("accounts:counter_login")) is None

    client.force_login(make_inspector(role=Role.LENDER, qualified=False))
    for name in PAGES:
        assert manifest_link(client, reverse(f"counter:{name}")) is None, name
