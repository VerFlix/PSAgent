"""Ende-zu-Ende: Fotos am Teil hochladen, ersetzen und löschen (#216). Künstliche Farbflächen."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from django.test import override_settings
from playwright.sync_api import Locator, Page, expect

from accounts.models import Role
from inventory.models import Part, Photo
from inventory.photos import save_photo
from inventory.services import create_product
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.helpers import make_photo

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]
MODEL = {
    "designation": "Klettergurt",
    "manufacturer": "Beispiel Bergsport",
    "model_name": "Kestrel",
}


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


def photo_file(folder: Path, color: str) -> str:
    path = folder / f"{color}.jpg"
    path.write_bytes(make_photo(color, (1200, 900)))
    return str(path)


def card_image(page: Page) -> Locator:
    return page.locator("#foto").get_by_role("img", name="Foto von")


def assert_loaded(image: Locator) -> None:
    """Das Bild ist da und nicht nur sein Rahmen (Adresse, Recht und CSP stimmen)."""
    expect(image).to_be_visible()
    expect(image).to_have_js_property("complete", True)
    assert image.evaluate("image => image.naturalWidth") > 0


def test_model_photo_then_own_photo(page: Page, site: str, tmp_path: Path) -> None:
    sign_in(page, site, Role.TRAINER)
    parts = [create_product({**MODEL, "ei": f"TST-F{i}"}) for i in (1, 2)]
    urls = [f"{site}/teile/{part.pk}/" for part in parts]

    page.goto(urls[0])
    expect(page.get_by_text("Noch kein Foto.")).to_be_visible()
    page.get_by_text("Foto aufnehmen oder ersetzen").click()
    expect(page.get_by_label("das Modell Beispiel Bergsport Kestrel: 2 Teile")).to_be_checked()
    page.get_by_label("Foto auswählen (JPEG, PNG)").set_input_files(photo_file(tmp_path, "blue"))
    page.get_by_role("button", name="Foto speichern").click()

    expect(page.get_by_text("Foto gespeichert.")).to_be_visible()
    assert_loaded(card_image(page))
    page.goto(urls[1])
    assert_loaded(card_image(page))
    expect(page.get_by_text("Modellfoto Beispiel Bergsport Kestrel", exact=True)).to_be_visible()

    page.get_by_text("Foto aufnehmen oder ersetzen").click()
    expect(page.get_by_label("nur dieses Teil")).to_be_checked()
    page.get_by_label("oder mit der Kamera aufnehmen").set_input_files(photo_file(tmp_path, "red"))
    page.get_by_role("button", name="Foto speichern").click()

    expect(page.get_by_text("Eigenes Foto", exact=True)).to_be_visible()
    assert_loaded(card_image(page))
    page.goto(urls[0])
    expect(page.get_by_text("Modellfoto Beispiel Bergsport Kestrel", exact=True)).to_be_visible()

    page.goto(urls[1])
    page.get_by_text("Foto löschen", exact=True).click()
    page.get_by_role("button", name="Eigenes Foto löschen").click()
    expect(page.get_by_text("Foto gelöscht.")).to_be_visible()
    expect(page.get_by_text("Modellfoto Beispiel Bergsport Kestrel", exact=True)).to_be_visible()


def test_photo_opens_large(page: Page, site: str) -> None:
    sign_in(page, site, Role.VIEWER)
    part = create_product({**MODEL, "ei": "TST-F3"})
    save_photo(part, make_photo(size=(1200, 900)), "f.jpg", actor=None)

    page.goto(f"{site}/teile/{part.pk}/")
    expect(page.get_by_text("Foto aufnehmen oder ersetzen")).to_have_count(0)
    with page.context.expect_page() as opened:
        card_image(page).click()

    large = opened.value.locator("img")
    expect(large).to_have_js_property("naturalWidth", 1200)


@pytest.mark.parametrize("device_page", ["Handy", "Tablet"], indirect=True)
def test_card_fits_on_mobile(device_page: Page, site: str) -> None:
    """Auch ein langes Wort ohne Trennstelle bricht um, in Überschrift, Text und Knöpfen."""
    sign_in(device_page, site, Role.TRAINER)
    long = {**MODEL, "model_name": "Klettersteigsetausführung" * 5}
    part: Part = create_product({**long, "ei": "TST-F4"})
    component = part.components.get()
    save_photo(part, make_photo(size=(300, 1200)), "f.jpg", component=component, actor=None)
    assert Photo.objects.count() == 1

    device_page.goto(f"{site}/teile/{part.pk}/")
    device_page.get_by_text("Foto aufnehmen oder ersetzen").click()
    device_page.get_by_text("Foto löschen", exact=True).click()

    assert_loaded(card_image(device_page))
    assert_fits_width(device_page)
