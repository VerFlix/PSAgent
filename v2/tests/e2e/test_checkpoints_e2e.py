"""Ende-zu-Ende: Prüfpunkte je Materialart pflegen (#235). Nur künstliche Punkte."""

import pytest
from playwright.sync_api import Page, expect

from accounts.models import Role
from inspections.models import CheckPointList
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_round_e2e import qualify

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_expert_maintains_points_in_versions(page: Page, site: str) -> None:
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    page.goto(f"{site}/verwaltung/")
    page.get_by_role("link", name="Prüfpunkte").click()
    page.get_by_role("link", name="Klettergurt (G)").click()
    points = page.get_by_label("Ein Punkt je Zeile")
    save = page.get_by_role("button", name="Als neue Fassung speichern")

    points.fill("Testpunkt Nähte\nTestpunkt Schnallen")
    save.click()

    expect(page.get_by_text("Prüfpunkte Klettergurt, Fassung 1 gespeichert.")).to_be_visible()
    page.get_by_role("link", name="Klettergurt (G)").click()
    points.fill("Testpunkt Nähte")
    save.click()
    page.get_by_role("link", name="Klettergurt (G)").click()
    expect(page.get_by_text("Fassung 1 vom")).to_be_visible()
    assert [entry.points for entry in CheckPointList.objects.order_by("number")] == [
        ["Testpunkt Nähte", "Testpunkt Schnallen"],
        ["Testpunkt Nähte"],
    ]


def test_pages_fit_every_device(device_page: Page, site: str) -> None:
    qualify(sign_in(device_page, site, Role.PPE_EXPERT))

    for path in ("pruefpunkte/", "pruefpunkte/art/KS/"):
        device_page.goto(f"{site}/pruefung/{path}")
        expect(device_page.get_by_role("heading", level=1)).to_contain_text("Prüfpunkte")
        assert_fits_width(device_page)
