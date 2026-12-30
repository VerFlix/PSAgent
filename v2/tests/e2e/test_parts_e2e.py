"""Ende-zu-Ende: Stammdaten im Browser (#13: Teil anlegen, Sperren; Parität 1, 2)."""

from datetime import date
from pathlib import Path

import pytest
from django.test import override_settings
from playwright.sync_api import Page, expect

from accounts.models import Role
from inventory.models import EventKind, Part, PartKind
from inventory.services import create_product, create_system, record_event
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.helpers import adopt_inspection

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_trainer_creates_product(page: Page, site: str) -> None:
    sign_in(page, site, Role.TRAINER)

    page.goto(f"{site}/teile/")
    page.get_by_text("Anlegen", exact=True).click()
    page.get_by_role("link", name="Produkt anlegen").click()
    page.get_by_label("Produktbezeichnung").fill("Klettergurt")
    page.get_by_label("Produktname").fill("Testmodell A1")
    page.get_by_label("Einzelidentifikation (EI)").fill("TST-E2E-1")
    page.get_by_label("oder GAL als Link").fill("https://example.org/gal/a1.pdf")
    page.get_by_role("button", name="Anlegen").click()

    expect(page.get_by_role("heading", name="Klettergurt Testmodell A1")).to_be_visible()
    expect(page.get_by_text("neu, nicht freigegeben")).to_be_visible()
    assert Part.objects.get().components.get().ei == "TST-E2E-1"


def test_trainer_creates_system_with_extra_row(page: Page, site: str) -> None:
    """Parität 2: mehr als 3 Bauteile; die vierte Zeile kommt per htmx dazu."""
    sign_in(page, site, Role.TRAINER)

    page.goto(f"{site}/teile/neu/system/")
    page.get_by_label("Name des Systems").fill("Klettersteigset Test")
    page.get_by_role("button", name="Weiteres Bauteil").click()
    expect(page.locator("fieldset.component")).to_have_count(4)
    for index in range(4):
        page.locator(f"#id_bauteile-{index}-ei").fill(f"TST-SYS-{index + 1}")
    page.get_by_role("button", name="Anlegen").click()

    expect(page.get_by_role("heading", name="Klettersteigset Test")).to_be_visible()
    part = Part.objects.get()
    assert part.kind == PartKind.SYSTEM
    assert part.components.count() == 4


def test_lender_locks_on_phone(device_page: Page, site: str) -> None:
    sign_in(device_page, site, Role.LENDER)
    part = create_product({"designation": "Helm", "ei": "TST-HELM"})
    adopt_inspection([part], next_due=date(2030, 1, 1))

    device_page.goto(f"{site}/teile/{part.pk}/")
    device_page.get_by_label("Grund der Sperre").fill("Riss in der Schale")
    device_page.get_by_role("button", name="Sperren").click()

    expect(device_page.get_by_text("gesperrt", exact=True).first).to_be_visible()
    expect(device_page.get_by_text("Gesperrte Teile kommen ins Sperrlager")).to_be_visible()  # #206
    assert_fits_width(device_page)
    assert part.is_locked()


def test_parts_pages_fit_on_devices(device_page: Page, site: str) -> None:
    sign_in(device_page, site, Role.TRAINER)
    product = create_product(
        {
            "designation": "Klettergurt mit sehr langer Bezeichnung",
            "manufacturer": "Beispiel Bergsport",
            "ei": "TST-M1",
            "serial_number": "SN-0000000001",
        }
    )
    system = create_system("Klettersteigset", [{"ei": f"TST-M{i}"} for i in range(2, 6)])
    record_event(product, EventKind.LOCKED, actor=None, comment="Naht offen")

    pages = [
        ("/teile/", "Teile"),
        ("/teile/neu/produkt/", "Produkt anlegen"),
        ("/teile/neu/system/", "System anlegen"),
        (f"/teile/{product.pk}/", product.name),
        (f"/teile/{system.pk}/", system.name),
    ]
    for path, heading in pages:
        device_page.goto(f"{site}{path}")
        expect(device_page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
        assert_fits_width(device_page)


def test_gal_file_after_an_input_error(page: Page, site: str, tmp_path: Path) -> None:
    """#272: Der Browser leert die Dateiauswahl; die Seite sagt es und fragt nach."""
    sign_in(page, site, Role.TRAINER)
    create_product({"designation": "Alt", "ei": "TST-ALT"})
    pdf = tmp_path / "gal-helm.pdf"
    pdf.write_bytes(b"%PDF-1.4 kuenstliche GAL\n%%EOF\n")

    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        page.goto(f"{site}/teile/neu/produkt/")
        page.get_by_label("Produktbezeichnung").fill("Helm")
        page.get_by_label("Einzelidentifikation (EI)").fill("TST-ALT")
        page.get_by_label("GAL als PDF").set_input_files(str(pdf))
        page.get_by_role("button", name="Anlegen").click()
        expect(page.get_by_text("„gal-helm.pdf“ bitte erneut wählen")).to_be_visible()

        page.get_by_label("Einzelidentifikation (EI)").fill("TST-NEU")
        page.get_by_role("button", name="Anlegen").click()
        expect(page.get_by_text("„gal-helm.pdf“ bitte erneut wählen")).to_be_visible()
        assert Part.objects.count() == 1

        page.get_by_label("GAL als PDF").set_input_files(str(pdf))
        page.get_by_role("button", name="Anlegen").click()
        expect(page.get_by_role("heading", name="Helm")).to_be_visible()
        assert Part.objects.latest("pk").documents.count() == 1


def test_system_stops_at_30_components(page: Page, site: str) -> None:
    """#274: Keine Zeile mit den Feldnamen der 30., sondern ein Hinweis."""
    sign_in(page, site, Role.TRAINER)

    page.goto(f"{site}/teile/neu/system/")
    page.get_by_label("Name des Systems").fill("Großes System")
    rows = page.locator("fieldset.component")
    more = page.get_by_role("button", name="Weiteres Bauteil")
    for count in range(4, 31):
        more.click()
        expect(rows).to_have_count(count)
    more.click()
    expect(page.get_by_text("höchstens 30 Bauteile")).to_be_visible()
    more.click()
    expect(page.get_by_text("höchstens 30 Bauteile")).to_have_count(1)
    expect(rows).to_have_count(30)
    for index in range(30):
        page.locator(f"#id_bauteile-{index}-ei").fill(f"TST-SYS-{index + 1}")
    page.get_by_role("button", name="Anlegen").click()

    expect(page.get_by_role("heading", name="Großes System")).to_be_visible()
    assert Part.objects.get().components.count() == 30
