"""Ende-zu-Ende: Übungsinstanz (#226), das Band steht auf jeder Seite, auch an der Theke."""

from collections.abc import Iterator

import pytest
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import Page, expect

from accounts.models import Role
from psagent import menu
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_theke_e2e import TABLET, ready_part, use_theke_device
from training.state import BAND

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def practice() -> Iterator[None]:
    with override_settings(
        PSAGENT_TRAINING=True,
        MAILERS={"default": {"BACKEND": "training.mail.TrainingMailBackend"}},
    ):
        yield


def expect_band(page: Page) -> None:
    band = page.get_by_role("note").filter(has_text=BAND)
    expect(band).to_be_visible()
    box = band.bounding_box()
    assert box is not None and box["y"] < 5, f"Das Band steht nicht oben: {page.url}"
    color = band.evaluate("element => getComputedStyle(element).backgroundColor")
    assert color == "rgb(255, 210, 77)", f"uebung.css fehlt: {page.url}"
    assert_fits_width(page)


def test_band_on_every_menu_page(device_page: Page, site: str, practice: None) -> None:
    page = device_page
    page.goto(f"{site}/anmelden/")
    expect_band(page)

    sign_in(page, site, Role.ADMIN)
    ready_part("UEB-G-1", "Klettergurt")
    views = [entry.view for entry in menu.ENTRIES if entry.view != "inspections:round_mode"]
    extra = ("accounts:account", "stocktake:index")
    for view in (*views, *extra, "training:tasks", "training:mails"):
        response = page.goto(f"{site}{reverse(view)}")
        assert response is not None and response.ok, view
        expect_band(page)

    refused = [reverse(view) for view in ("inspections:round_mode", "inventory:decisions")]
    for path in (*refused, "/gibt-es-nicht/"):  # 403 ohne Sachkunde, 404
        response = page.goto(f"{site}{path}")
        assert response is not None and response.status in (403, 404), path
        expect_band(page)


def test_band_at_the_counter(page: Page, site: str, practice: None) -> None:
    page.set_viewport_size(TABLET)
    use_theke_device(page, site)
    page.goto(f"{site}/anmelden/")
    expect_band(page)

    sign_in(page, site, Role.LENDER)
    ready_part("UEB-G-1", "Klettergurt")
    page.goto(f"{site}/theke/")
    expect_band(page)
    for name in ("Ausgabe", "Rückgabe", "Schaden melden"):
        page.goto(f"{site}/theke/")
        page.get_by_role("button", name=name).or_(page.get_by_role("link", name=name)).first.click()
        expect_band(page)


def test_tasks_lead_to_their_pages(page: Page, site: str, practice: None) -> None:
    sign_in(page, site, Role.LENDER)
    page.goto(f"{site}/")
    page.get_by_role("note").get_by_role("link", name="Aufgaben").click()

    expect(page.get_by_text("Finde die überfällige Ausleihe")).to_be_visible()
    expect(page.get_by_text("Lege ein Konto für eine erfundene Person an")).to_have_count(0)
    page.get_by_role("note").get_by_role("link", name="Übungsmails").click()
    expect(page.get_by_role("heading", level=1, name="Übungsmails")).to_be_visible()


def test_no_band_on_the_real_instance(page: Page, site: str) -> None:
    page.goto(f"{site}/anmelden/")

    expect(page.get_by_role("button", name="Anmelden").first).to_be_visible()
    expect(page.get_by_role("note")).to_have_count(0)
