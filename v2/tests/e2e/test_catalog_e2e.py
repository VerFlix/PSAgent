"""Ende-zu-Ende: Modellkatalog (#224): für alle Teile ändern, ähnliche zusammenführen, GAL."""

from pathlib import Path
from typing import Any

import pytest
from django.test import override_settings
from playwright.sync_api import Page, expect

from accounts.models import Role
from inventory.models import EquipmentModel, Part
from inventory.photos import save_photo
from inventory.services import attach_document, create_product, link_document
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.helpers import make_photo

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Any:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


def harness(number: int, model_name: str, **fields: Any) -> Part:
    values = {
        "designation": "Klettergurt",
        "manufacturer": "Beispiel Bergsport",
        "model_name": model_name,
        "standard": "EN 12277",
        "ei": f"TST-G{number}",
    }
    return create_product(values | fields)


def names() -> list[str]:
    parts = Part.objects.order_by("pk")
    return [part.components.get().model_name for part in parts]


def test_merge_suggestion_then_edit_all(page: Page, site: str) -> None:
    sign_in(page, site, Role.TRAINER)
    for number, name in enumerate(("Kestrel", "Kestrel", "Kestral")):
        part = harness(number, name)
        if number:
            component = part.components.get()
            save_photo(part, make_photo(), "f.jpg", component=component, actor=None)

    page.goto(f"{site}/teile/")
    page.get_by_role("main").get_by_role("link", name="Modelle").click()
    page.get_by_role("link", name="Vergleichen und zusammenführen").click()
    page.get_by_role("radio", name="Beispiel Bergsport Kestrel").check()
    page.get_by_role("button", name="Weiter zur Bestätigung").click()
    expect(page.get_by_text("1 Teil im Bestand wird geändert.")).to_be_visible()
    expect(page.get_by_role("img", name="Modellfoto, das gelöscht wird")).to_be_visible()
    assert names() == ["Kestrel", "Kestrel", "Kestral"]
    page.get_by_role("button", name="Zusammenführen").click()
    expect(page.get_by_text("Zusammengeführt. Geänderte Teile: 1.")).to_be_visible()

    page.get_by_role("link", name="Bearbeiten").click()
    page.get_by_label("Produktname").fill("Kestrel 2")
    page.get_by_role("button", name="Weiter zur Bestätigung").click()
    expect(page.get_by_text("3 Teile im Bestand werden geändert.")).to_be_visible()
    page.get_by_role("button", name="Speichern").click()
    expect(page.get_by_role("heading", name="Beispiel Bergsport Kestrel 2")).to_be_visible()
    assert names() == ["Kestrel 2"] * 3


def test_marked_models_align_and_gal(page: Page, site: str) -> None:
    sign_in(page, site, Role.TRAINER)
    harness(1, "Kestrel")
    harness(2, "Kestrel", standard="EN 1")
    harness(3, "Falco")

    page.goto(f"{site}/teile/modelle/")
    for name in ("Kestrel", "Falco"):
        page.get_by_role("checkbox", name=f"Beispiel Bergsport {name} markieren").check()
    page.get_by_role("button", name="Markierte zusammenführen").click()
    expect(page.get_by_role("radio")).to_have_count(2)

    page.goto(f"{site}/teile/modelle/")
    page.get_by_role("link", name="Beispiel Bergsport Kestrel").click()
    page.get_by_role("button", name="Teile an das Modell angleichen …").click()
    page.get_by_role("button", name="Speichern").click()
    expect(page.get_by_text("Teile mit anderen Angaben")).to_have_count(0)
    page.get_by_text("GAL hinzufügen").click()
    page.get_by_label("oder GAL als Link").fill("https://example.org/kestrel.pdf")
    page.get_by_role("button", name="GAL für das Modell speichern").click()
    expect(page.get_by_text("Teile, die sie neu haben: 2.")).to_be_visible()

    page.goto(f"{site}/teile/neu/produkt/")
    page.get_by_label("Hersteller", exact=True).fill("beispiel bergsport")
    page.get_by_label("Produktname").fill("Kestrel")
    page.get_by_label("Einzelidentifikation (EI) *").fill("TST-G4")
    page.get_by_role("button", name="Anlegen").click()
    expect(page.get_by_role("link", name="GAL Beispiel Bergsport Kestrel")).to_be_visible()


@pytest.mark.parametrize("device_page", ["Handy", "Tablet"], indirect=True)
def test_pages_fit_on_mobile(device_page: Page, site: str) -> None:
    """Auch lange Namen ohne Trennstelle schieben keine Seite auf."""
    sign_in(device_page, site, Role.TRAINER)
    long = "Klettersteigsetausführung" * 5
    harness(1, long)
    harness(2, long, standard="EN 1")
    harness(3, long[:-1])
    first, second = (model.pk for model in EquipmentModel.objects.all())

    for path in (
        "",
        f"{first}/",
        f"{second}/",
        f"{first}/bearbeiten/",
        f"zusammenfuehren/?modell={first}&modell={second}",
    ):
        device_page.goto(f"{site}/teile/modelle/{path}")
        assert_fits_width(device_page)
    gal = link_document("https://example.org/gal.pdf", title=f"GAL {long}")
    attach_document([Part.objects.latest("pk")], gal, actor=None)
    device_page.goto(f"{site}/teile/modelle/{first}/")  # nur Teil 3
    device_page.get_by_role("button", name="Für das ganze Modell übernehmen …").click()
    expect(device_page.get_by_text("alle Teile im Bestand haben sie schon")).to_be_visible()
    device_page.wait_for_load_state()
    assert_fits_width(device_page)
    device_page.get_by_role("button", name="Für alle Teile übernehmen").click()
    expect(device_page.get_by_text("Teile, die sie neu haben: 0.")).to_be_visible()
    device_page.goto(f"{site}/teile/modelle/zusammenfuehren/?modell={first}&modell={second}")
    device_page.get_by_role("radio").first.check()
    device_page.get_by_role("button", name="Weiter zur Bestätigung").click()
    expect(device_page.get_by_text("im Bestand werden geändert")).to_be_visible()
    device_page.wait_for_load_state()  # Erst mit dem Stylesheet zählt die Breite.
    assert_fits_width(device_page)
