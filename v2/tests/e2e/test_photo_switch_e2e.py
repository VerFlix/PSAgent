"""Ende-zu-Ende: „Fotos anzeigen“ in Prüfmodus, Teileliste und Teileseite (#221).

Künstliche Farbflächen als Fotos. Prüfmodus und Teileliste laufen auf PC, Handy und Tablet.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from django.test import override_settings
from playwright.sync_api import Locator, Page, expect

from accounts.models import Role, User
from inspections import services
from inventory.models import Part
from inventory.photos import save_photo
from inventory.services import create_product
from tests.e2e.conftest import add_yubikey, assert_fits_width, sign_in
from tests.e2e.test_login_e2e import logout, passkey_login
from tests.e2e.test_photos_e2e import assert_loaded
from tests.e2e.test_round_e2e import qualify
from tests.helpers import make_photo

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


def stock_with_photos() -> list[Part]:
    """Mit Modellfoto, mit eigenem Foto, ohne Foto; lange Namen für schmale Bildschirme."""
    model = {"manufacturer": "Beispiel Bergsport", "model_name": "Kestrel"}
    first, own = (
        create_product({"designation": "Klettergurt Kestrel", "ei": f"DAV-HL-G-{i}", **model})
        for i in (101, 102)
    )
    none = create_product({"designation": "Klettersteigset ohne Foto", "ei": "DAV-HL-KS-7"})
    save_photo(first, make_photo(), "m.jpg", component=first.components.get(), actor=None)
    save_photo(own, make_photo("red", (300, 400)), "e.jpg", actor=None)
    return [first, own, none]


def start_round(expert: User, parts: list[Part]) -> None:
    round_ = services.start_round(actor=expert)
    for part in parts:
        services.collect(round_, part, actor=expert)


def switch(page: Page) -> Locator:
    return page.get_by_role("switch", name="Fotos anzeigen")


def photos(page: Page) -> Locator:
    return page.get_by_role("img", name="Foto von")


def test_switched_off_everywhere_and_after_signing_in_again(page: Page, site: str) -> None:
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    parts = stock_with_photos()
    start_round(expert, parts)
    pages = {
        f"{site}/pruefung/runde/": 1,
        f"{site}/teile/{parts[0].pk}/": 1,
        f"{site}/teile/": 2,
    }
    loaded: list[str] = []
    page.on("request", lambda request: loaded.append(request.url))

    for url, count in pages.items():
        page.goto(url)
        expect(switch(page)).to_be_checked()
        expect(photos(page)).to_have_count(count)
        assert_loaded(photos(page).first)

    page.goto(f"{site}/teile/?q=Kestrel")
    switch(page).click()
    expect(switch(page)).not_to_be_checked()
    expect(page).to_have_url(f"{site}/teile/?q=Kestrel")
    expect(page.locator(".part-name", has_text="Klettergurt Kestrel")).to_have_count(2)

    add_yubikey(page, expert)
    logout(page)
    passkey_login(page, site)
    loaded.clear()
    for url in pages:
        page.goto(url)
        expect(switch(page)).not_to_be_checked()
        expect(page.locator("main img")).to_have_count(0)
    assert not [url for url in loaded if "/foto/" in url]

    page.goto(f"{site}/teile/{parts[0].pk}/")
    expect(page.get_by_text("Foto aufnehmen oder ersetzen")).to_have_count(0)
    switch(page).focus()
    page.keyboard.press("Enter")
    expect(switch(page)).to_be_checked()
    expect(page).to_have_url(f"{site}/teile/{parts[0].pk}/#foto")
    assert_loaded(photos(page))


def test_round_on_devices(device_page: Page, site: str) -> None:
    page = device_page
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    start_round(expert, stock_with_photos())

    page.goto(f"{site}/pruefung/runde/")

    shown = page.locator("article.round-part")
    assert_loaded(shown.get_by_role("img", name="Foto von"))
    expect(shown.locator(".round-photo")).to_contain_text("Modellfoto: Die Farbe kann abweichen.")
    assert_fits_width(page)
    shown.get_by_role("button", name="groß ansehen").click()
    dialog = page.get_by_role("dialog")
    assert_loaded(dialog.get_by_role("img", name="Foto von"))
    assert_fits_width(page)
    dialog.get_by_role("button", name="Schließen").click()
    expect(dialog).to_have_count(0)

    # Nach dem Speichern lädt htmx das nächste Teil mit seinem Foto.
    page.get_by_role("radio", name="in Ordnung").check()
    page.get_by_role("button", name="Speichern und weiter").click()
    expect(shown.locator(".round-photo")).to_contain_text("Eigenes Foto")
    assert_loaded(shown.get_by_role("img", name="Foto von"))

    # Der Schalter bleibt bei dem Teil, das zu sehen ist.
    page.get_by_role("radio", name="in Ordnung").check()
    page.get_by_role("button", name="Speichern und weiter").click()
    expect(shown).to_contain_text("DAV-HL-KS-7")
    expect(shown.get_by_role("img")).to_have_count(0)
    page.get_by_role("link", name="Alle Teile").click()
    page.get_by_role("row").filter(has_text="DAV-HL-G-102").get_by_role("link").click()
    expect(shown).to_contain_text("DAV-HL-G-102")
    switch(page).click()
    expect(switch(page)).not_to_be_checked()
    expect(shown).to_contain_text("DAV-HL-G-102")
    expect(page.locator("main img")).to_have_count(0)
    assert_fits_width(page)


def test_list_and_part_page_on_devices(device_page: Page, site: str) -> None:
    page = device_page
    sign_in(page, site, Role.TRAINER)
    parts = stock_with_photos()

    for path in ("/teile/", f"/teile/{parts[0].pk}/"):
        for shown in (True, False):
            page.goto(f"{site}{path}")
            expect(switch(page)).to_be_checked(checked=shown)
            expect(photos(page).first).to_be_visible(visible=shown)
            assert_fits_width(page)
            switch(page).click()
            expect(switch(page)).to_be_checked(checked=not shown)
