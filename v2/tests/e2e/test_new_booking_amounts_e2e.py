"""Ende-zu-Ende: Material nach Art, Größe und Anzahl wählen (#290), am Laptop, Handy und Tablet."""

from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import Locator, Page, expect
from pytest_playwright import CreateContextCallback

from accounts.models import Role
from inventory.models import Part
from inventory.services import create_product, link_document
from lending.models import Loan
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_new_booking_layout_e2e import LAPTOP, always_visible
from tests.helpers import adopt_inspection

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def stock() -> list[Part]:
    """Gurte G-1 und G-2 in M, G-3 in M–XL, G-4 in S; Klettersteigsets KS-1 bis KS-3; ein Seil."""
    sizes = {"G-1": "M", "G-2": "M", "G-3": "M-XL", "G-4": "S"}
    names = {"G": "Klettergurt", "KS": "Klettersteigset", "S": "Seil"}
    parts = [
        create_product(
            {
                "designation": names[number.split("-")[0]],
                "ei": f"DAV-HL-{number}",
                "size": sizes.get(number, ""),
            }
        )
        for number in (*sizes, "KS-1", "KS-2", "KS-3", "S-1")
    ]
    gal = link_document("https://example.org/gal/material.pdf", title="GAL")
    for part in parts:
        part.documents.add(gal)
    adopt_inspection(parts, next_due=timezone.localdate() + timedelta(days=365))
    return parts


def amount(page: Page, name: str) -> Locator:
    return page.get_by_role("spinbutton", name=name, exact=True)


def chosen(page: Page) -> Locator:
    side = page.get_by_role("region", name="Vorgang")
    return side.get_by_role("list", name="Gewählte Teile").get_by_role("listitem")


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_choose_by_amount_and_reserve(page: Page, site: str) -> None:
    sign_in(page, site, Role.LENDER)
    stock()
    page.goto(f"{site}/verleih/neu/")
    belts = amount(page, "Klettergurt Größe M")
    expect(belts).to_have_accessible_description("3 frei")

    belts.fill("2")
    amount(page, "Klettergurt Größe S").fill("2")
    amount(page, "Klettersteigset").fill("2")
    amount(page, "Klettersteigset").press("Enter")  # wählt, bucht aber nichts

    expect(page.get_by_text("Es fehlt: 1 × Klettergurt (Größe S).")).to_be_in_viewport(ratio=1)
    expect(chosen(page)).to_contain_text(["G-1", "G-2", "G-4", "KS-1", "KS-2"])
    always_visible(page, "5 Teile gewählt")
    expect(belts).to_have_value("")
    expect(belts).to_have_accessible_description("1 frei")
    assert not Loan.objects.exists()

    # Tauschen: eines weg, dafür ein anderes aus der Liste. „n frei“ zählt mit.
    page.get_by_role("button", name="Klettergurt, DAV-HL-G-2 entfernen").click()
    expect(belts).to_have_accessible_description("2 frei")
    page.get_by_role("row", name="DAV-HL-G-3").get_by_role("checkbox").check()
    expect(belts).to_have_accessible_description("1 frei")
    expect(amount(page, "Klettergurt Größe XL")).to_have_accessible_description("0 frei")

    page.get_by_label("Name", exact=True).fill("Noa Probe")
    page.get_by_role("button", name="Reservieren").click()
    expect(page.get_by_text("Reserviert: 5 Teil(e)")).to_be_visible()
    booked = Loan.objects.values_list("part__components__ei", flat=True)
    assert set(booked) == {f"DAV-HL-{ei}" for ei in ("G-1", "G-3", "G-4", "KS-1", "KS-2")}


def test_choose_by_amount_on_phone_and_tablet(device_page: Page, site: str) -> None:
    page = device_page
    sign_in(page, site, Role.LENDER)
    stock()
    page.goto(f"{site}/verleih/neu/")

    assert_fits_width(page)
    amount(page, "Klettergurt Größe Kindergurt 1").fill("1")
    amount(page, "Klettersteigset").fill("3")
    page.get_by_role("button", name="Freie Teile wählen").click()

    # Ergebnis und Fehlendes stehen oben, nicht erst im Vorgang weit unten.
    expect(page.get_by_text("Dazu gewählt: 3 × Klettersteigset.")).to_be_in_viewport(ratio=1)
    missing = page.get_by_text("Es fehlt: 1 × Klettergurt (Größe Kindergurt 1).")
    expect(missing).to_be_in_viewport(ratio=1)
    expect(chosen(page)).to_have_count(3)
    assert_fits_width(page)


def test_amounts_without_javascript(new_context: CreateContextCallback, site: str) -> None:
    page = new_context(java_script_enabled=False).new_page()
    sign_in(page, site, Role.LENDER)
    stock()
    page.goto(f"{site}/verleih/neu/")

    amount(page, "Klettersteigset").fill("2")
    page.get_by_label("Name", exact=True).fill("Noa Probe")
    page.get_by_role("button", name="Reservieren").click()
    expect(page.get_by_text("Noch nichts gebucht")).to_be_visible()
    expect(chosen(page)).to_contain_text(["KS-1", "KS-2"])
    page.get_by_role("button", name="Reservieren").click()

    expect(page.get_by_text("Reserviert: 2 Teil(e)")).to_be_visible()
