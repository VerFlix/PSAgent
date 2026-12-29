"""Ende-zu-Ende: Serie anlegen (#224) mit Handscanner, auf PC, Handy und Tablet."""

import pytest
from playwright.sync_api import Page, expect

from accounts.models import Role
from inventory.models import Component, Part
from inventory.services import create_product
from tests.e2e.conftest import assert_fits_width, sign_in

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def scan(page: Page, code: str) -> None:
    """Ein Handscanner tippt ins aktive Feld und schickt danach Enter."""
    page.keyboard.type(code)
    page.keyboard.press("Enter")


def make_harness() -> Part:
    return create_product(
        {
            "designation": "Klettergurt",
            "manufacturer": "Beispiel Bergsport",
            "model_name": "Kestrel",
            "standard": "EN 12277",
            "ei": "DAV-HL-G-143",
        }
    )


def test_series_with_a_scanner(device_page: Page, site: str) -> None:
    page = device_page
    sign_in(page, site, Role.TRAINER)
    make_harness()

    page.goto(f"{site}/teile/modelle/")
    page.get_by_role("link", name="Beispiel Bergsport Kestrel").click()
    page.get_by_role("link", name="Teile in Serie anlegen").click()
    expect(page.get_by_label("Art")).to_have_value("G")
    page.get_by_label("Anzahl").fill("3")
    assert_fits_width(page)
    page.get_by_role("button", name="Weiter").click()

    expect(page.get_by_label("EI, Teil 1")).to_have_value("DAV-HL-G-144")
    assert_fits_width(page)
    page.get_by_label("Herstellungsjahr").fill("2026")
    page.get_by_label("Herstellungsjahr").press("Enter")  # legt nichts an
    page.locator("#id_size").select_option("M")
    page.get_by_label("Größe, Teil 2").select_option("XL")

    page.get_by_label("Seriennummer, Teil 1").focus()
    for code in ("SN-A", "SN-B", "SN-C"):
        scan(page, code)
    expect(page.locator("#series-end")).to_be_focused()
    scan(page, "SN-ZUVIEL")  # ein Scan zu viel ändert nichts
    expect(page.get_by_label("Seriennummer, Teil 3")).to_have_value("SN-C")
    page.get_by_label("Seriennummer, Teil 2").focus()
    page.get_by_label("Seriennummer, Teil 1").press("Enter")  # markiert Zeile 2 zum Überschreiben
    page.keyboard.type("SN-B2")
    assert Component.objects.count() == 1

    page.get_by_role("button", name="Alle anlegen").click()
    expect(page.get_by_role("heading", name="3 Teile angelegt")).to_be_visible()
    assert_fits_width(page)
    fields = ("ei", "serial_number", "size", "year_of_manufacture")
    assert list(Component.objects.order_by("pk").values_list(*fields)[1:]) == [
        ("DAV-HL-G-144", "SN-A", "M", 2026),
        ("DAV-HL-G-145", "SN-B2", "XL", 2026),
        ("DAV-HL-G-146", "SN-C", "M", 2026),
    ]

    page.get_by_label("Erstes freies Etikett auf dem Bogen").fill("5")
    with page.expect_download() as download:
        page.get_by_role("button", name="QR-Etiketten (PDF)").click()
    assert download.value.suggested_filename.startswith("qr-etiketten-")


def test_enter_creates_nothing_before_the_script_is_loaded(page: Page, site: str) -> None:
    """Angelegte Teile lassen sich nicht löschen; ein früher Scan darf die Serie nicht anlegen."""
    page.route("**/serie*.js*", lambda route: route.abort())
    sign_in(page, site, Role.TRAINER)
    model = make_harness().components.get().equipment_model_id

    page.goto(f"{site}/teile/neu/serie/?modell={model}&art=G&anzahl=2&ab=")
    page.get_by_label("Seriennummer, Teil 1").focus()
    scan(page, "SN-A")
    scan(page, "SN-B")

    expect(page.get_by_label("Seriennummer, Teil 1")).to_have_value("SN-ASN-B")
    assert Component.objects.count() == 1
    page.get_by_role("button", name="Alle anlegen").click()
    expect(page.get_by_role("heading", name="2 Teile angelegt")).to_be_visible()


def test_a_second_click_does_not_send_the_series_twice(page: Page, site: str) -> None:
    """Sonst legt der erste Klick alles an, und die Seite zeigt den Fehler des zweiten."""
    sign_in(page, site, Role.TRAINER)
    model = make_harness().components.get().equipment_model_id
    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.url) if r.method == "POST" else None)

    page.goto(f"{site}/teile/neu/serie/?modell={model}&art=G&anzahl=12&ab=")
    page.get_by_role("button", name="Alle anlegen").evaluate(
        "button => { button.click(); setTimeout(() => button.click(), 100); }"
    )

    expect(page.get_by_role("heading", name="12 Teile angelegt")).to_be_visible()
    assert len(sent) == 1
    page.go_back()
    expect(page.get_by_role("button", name="Alle anlegen")).to_be_enabled()
