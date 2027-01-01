"""Ende-zu-Ende: neuer Vorgang mit Material links und dem Vorgang fest rechts (#290).

Am Laptop bleiben Zeitraum, Anzahl der gewählten Teile und beide Knöpfe immer zu sehen. Auf Handy
und Tablet steht der Vorgang unter dem Material; dorthin führt eine Leiste am unteren Rand.
"""

from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import Page, expect
from pytest_playwright import CreateContextCallback

from accounts.models import Role
from inventory.models import Part
from inventory.services import create_product, link_document
from lending.models import Loan
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.helpers import adopt_inspection

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

LAPTOP = {"width": 1366, "height": 768}


def stock(count: int) -> list[Part]:
    """`count` verleihbare Gurte „Gurt 01“, „Gurt 02“ … mit den EIs TST-B1, TST-B2 …"""
    parts = [
        create_product({"designation": f"Gurt {number:02}", "ei": f"TST-B{number}", "size": "M"})
        for number in range(1, count + 1)
    ]
    gal = link_document("https://example.org/gal/gurt.pdf", title="GAL Gurt")
    for part in parts:
        part.documents.add(gal)
    adopt_inspection(parts, next_due=timezone.localdate() + timedelta(days=365))
    return parts


def always_visible(page: Page, count: str) -> None:
    side = page.get_by_role("region", name="Vorgang")
    for item in (
        side.get_by_label("von"),
        side.get_by_label("bis einschließlich"),
        side.get_by_text(count, exact=True),
        side.get_by_role("button", name="Reservieren"),
        side.get_by_role("button", name="Weiter zur Ausgabe (ab heute)"),
    ):
        expect(item).to_be_in_viewport(ratio=1)


def scroll_to(page: Page, share: float) -> None:
    page.evaluate(
        "share => scrollTo(0, share * (document.documentElement.scrollHeight - innerHeight))", share
    )


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_booking_stays_visible_on_a_laptop(page: Page, site: str) -> None:
    sign_in(page, site, Role.LENDER)
    stock(37)

    page.goto(f"{site}/verleih/neu/")
    assert page.evaluate("document.documentElement.scrollHeight") > 2 * LAPTOP["height"]
    for share in (0, 0.5, 1):
        scroll_to(page, share)
        always_visible(page, "0 Teile gewählt")

    # Auch mit vielen Teilen und ausgefüllten Angaben; die Mitte des Vorgangs scrollt in sich.
    for number in range(1, 13):
        page.get_by_label(f"Gurt {number:02} wählen").check()
    page.get_by_label("Name", exact=True).fill("Noa Probe")
    page.get_by_label("Telefon").fill("000 000")
    for share in (0, 0.5, 1):
        scroll_to(page, share)
        always_visible(page, "12 Teile gewählt")
    assert_fits_width(page)
    expect(page.get_by_role("link", name="Zum Vorgang")).to_be_hidden()

    # Nach einer Meldung ebenso; sie steht über dem Material.
    page.get_by_label("Name", exact=True).fill("")
    page.get_by_role("button", name="Reservieren").click()
    expect(page.get_by_text("Bitte einen Entleiher wählen")).to_be_in_viewport(ratio=1)
    always_visible(page, "12 Teile gewählt")


def test_list_follows_the_checkboxes(page: Page, site: str) -> None:
    sign_in(page, site, Role.LENDER)
    stock(3)
    page.goto(f"{site}/verleih/neu/")
    side = page.get_by_role("region", name="Vorgang")
    items = side.get_by_role("list", name="Gewählte Teile").get_by_role("listitem")
    expect(side.get_by_text("Noch kein Teil gewählt")).to_be_visible()

    page.get_by_label("Gurt 03 wählen").check()
    page.get_by_label("Gurt 01 wählen").check()

    expect(items).to_have_count(2)
    expect(items.first).to_contain_text("Gurt 01")
    expect(items.first).to_contain_text("TST-B1 · Größe M")
    expect(side.get_by_text("2 Teile gewählt", exact=True)).to_be_visible()
    expect(side.get_by_text("Noch kein Teil gewählt")).to_be_hidden()

    # „×“ nimmt das Häkchen weg, ohne die Seite neu zu laden; der Fokus geht nicht verloren.
    page.evaluate("window.stays = true")
    page.get_by_role("button", name="Gurt 01, TST-B1 entfernen").press("Enter")
    expect(items).to_have_count(1)
    expect(page.get_by_label("Gurt 01 wählen")).not_to_be_checked()
    expect(page.get_by_role("button", name="Gurt 03, TST-B3 entfernen")).to_be_focused()
    page.get_by_label("Gurt 03 wählen").uncheck()
    expect(items).to_have_count(0)
    expect(side.get_by_text("0 Teile gewählt", exact=True)).to_be_visible()
    assert page.evaluate("window.stays") is True


def test_list_is_right_after_going_back(page: Page, site: str) -> None:
    """Nach „Zurück“ setzt der Browser die Häkchen selbst wieder; Liste und Anzahl passen dazu."""
    sign_in(page, site, Role.LENDER)
    stock(2)
    page.goto(f"{site}/verleih/neu/")
    page.get_by_label("Gurt 02 wählen").check()
    page.goto(f"{site}/verleih/")

    page.go_back()

    boxes = page.locator('input[name="teil"]:checked').count()
    side = page.get_by_role("region", name="Vorgang")
    items = side.get_by_role("list", name="Gewählte Teile").get_by_role("listitem")
    expect(items).to_have_count(boxes)


def test_quick_period_keeps_everything(device_page: Page, site: str) -> None:
    page = device_page
    sign_in(page, site, Role.LENDER)
    stock(3)
    start = timezone.localdate() + timedelta(days=10)
    end = start + timedelta(days=7)

    page.goto(f"{site}/verleih/neu/")
    expect(page.get_by_role("button", name="1 Tag")).to_have_attribute("aria-pressed", "true")
    page.get_by_label("Gurt 02 wählen").check()
    page.get_by_label("Name", exact=True).fill("Noa Probe")
    page.get_by_label("von").fill(start.isoformat())
    page.get_by_role("button", name="1 Woche").click()

    expect(page.get_by_label("bis einschließlich")).to_have_value(end.isoformat())
    expect(page.get_by_role("button", name="1 Woche")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("heading", name=f"Teile {start:%d.%m.%Y}")).to_be_visible()
    expect(page.get_by_label("Gurt 02 wählen")).to_be_checked()
    expect(page.get_by_label("Name", exact=True)).to_have_value("Noa Probe")
    assert_fits_width(page)
    page.get_by_role("button", name="Reservieren").click()
    expect(page.get_by_text("Reserviert: 1 Teil(e)")).to_be_visible()
    loan = Loan.objects.get()
    assert (loan.start, loan.end) == (start, end)


def test_changed_dates_point_to_the_check(page: Page, site: str) -> None:
    """Die Liste gilt noch für den alten Zeitraum, bis man sie neu anzeigt."""
    sign_in(page, site, Role.LENDER)
    stock(1)
    page.goto(f"{site}/verleih/neu/")
    note = page.get_by_text("Zeitraum geändert")
    one_day = page.get_by_role("button", name="1 Tag")
    expect(note).to_be_hidden()
    expect(one_day).to_have_attribute("aria-pressed", "true")

    end = timezone.localdate() + timedelta(days=5)
    page.get_by_label("bis einschließlich").fill(end.isoformat())
    expect(note).to_be_visible()
    expect(one_day).to_have_attribute("aria-pressed", "false")

    page.get_by_role("button", name="Verfügbarkeit anzeigen").click()
    expect(page.get_by_label("bis einschließlich")).to_have_value(end.isoformat())
    expect(note).to_be_hidden()


def test_changed_dates_clear_every_quick_choice(page: Page, site: str) -> None:
    """Samstag bis Sonntag ist „1 Tag“ und „Wochenende“ zugleich; danach stimmt keines mehr."""
    sign_in(page, site, Role.LENDER)
    stock(1)
    today = timezone.localdate()
    saturday = today + timedelta(days=(5 - today.weekday()) % 7 + 7)
    sunday = saturday + timedelta(days=1)
    page.goto(f"{site}/verleih/neu/?start={saturday.isoformat()}&end={sunday.isoformat()}")
    both = [page.get_by_role("button", name=name) for name in ("1 Tag", "Wochenende")]
    for button in both:
        expect(button).to_have_attribute("aria-pressed", "true")

    page.get_by_label("bis einschließlich").fill((sunday + timedelta(days=9)).isoformat())
    for button in both:
        expect(button).to_have_attribute("aria-pressed", "false")

    page.get_by_label("bis einschließlich").fill(sunday.isoformat())
    for button in both:
        expect(button).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("button", name="1 Woche")).to_have_attribute("aria-pressed", "false")


def test_booking_below_the_material_on_phone_and_tablet(device_page: Page, site: str) -> None:
    page = device_page
    viewport = page.viewport_size
    assert viewport is not None
    if viewport["width"] >= 1024:
        pytest.skip("am PC stehen Material und Vorgang nebeneinander")
    sign_in(page, site, Role.LENDER)
    stock(30)

    page.goto(f"{site}/verleih/neu/")

    material = page.get_by_role("region", name="Teile").bounding_box()
    side = page.get_by_role("region", name="Vorgang")
    below = side.bounding_box()
    assert material is not None and below is not None
    assert below["y"] >= material["y"] + material["height"]
    assert_fits_width(page)

    # Anzahl und Zeitraum bleiben beim Blättern zu sehen, ein Tipp führt zum Vorgang.
    link = page.get_by_role("link", name="Zum Vorgang")
    bar = page.locator(".booking-bar")
    page.get_by_label("Gurt 04 wählen").check()
    for number in (1, 15, 30):
        page.get_by_label(f"Gurt {number:02} wählen").scroll_into_view_if_needed()
        expect(link).to_be_in_viewport(ratio=1)
        expect(bar.get_by_text("1 Teil gewählt", exact=True)).to_be_in_viewport(ratio=1)
        expect(bar.get_by_text(f"{timezone.localdate():%d.%m.} bis")).to_be_in_viewport(ratio=1)
    link.click()
    expect(side.get_by_label("von")).to_be_in_viewport(ratio=1)


def test_reason_is_readable_on_the_phone(new_context: CreateContextCallback, site: str) -> None:
    """Parität 13: Die Liste passt ohne seitliches Schieben, der Grund ist ganz zu sehen."""
    page = new_context(viewport={"width": 390, "height": 844}).new_page()
    sign_in(page, site, Role.LENDER)
    create_product({"designation": "Klettersteigset Kestrel", "ei": "DAV-HL-KS-007"})
    stock(2)

    page.goto(f"{site}/verleih/neu/")

    reason = page.get_by_role("row").filter(has_text="DAV-HL-KS-007").get_by_role("cell").last
    expect(reason).to_contain_text("ist neu und noch nicht freigegeben")
    reason.scroll_into_view_if_needed()
    expect(reason).to_be_in_viewport(ratio=1)
    assert page.locator(".table-scroll").evaluate("box => box.scrollWidth - box.clientWidth") <= 0


def test_works_without_javascript(new_context: CreateContextCallback, site: str) -> None:
    page = new_context(java_script_enabled=False).new_page()
    sign_in(page, site, Role.LENDER)
    stock(3)
    page.goto(f"{site}/verleih/neu/")
    side = page.get_by_role("region", name="Vorgang")
    items = side.get_by_role("list", name="Gewählte Teile").get_by_role("listitem")

    page.get_by_label("Gurt 01 wählen").check()
    page.get_by_label("Gurt 02 wählen").check()
    page.get_by_role("button", name="1 Woche").click()
    expect(items).to_have_count(2)
    page.get_by_role("button", name="Gurt 01, TST-B1 entfernen").click()
    expect(items).to_have_count(1)
    expect(page.get_by_label("Gurt 01 wählen")).not_to_be_checked()
    page.get_by_label("Name", exact=True).fill("Noa Probe")
    page.get_by_role("button", name="Reservieren").click()

    expect(page.get_by_text("Reserviert: 1 Teil(e)")).to_be_visible()
    assert Loan.objects.get().part.name == "Gurt 02"
