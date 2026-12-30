"""Ende-zu-Ende: Hauptmenü, Breite und Verwaltung (#286).

Je Rolle genau die erlaubten Punkte, jeder führt zu einer Seite ohne Fehler; Bedienung mit der
Tastatur und am Handy ohne JavaScript; Listen nutzen die Breite des Bildschirms.
"""

from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import Browser, ConsoleMessage, Locator, Page, expect
from pytest_playwright import CreateContextCallback

from accounts.models import Role
from inventory.services import create_product
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_round_e2e import qualify
from tests.helpers import adopt_inspection
from tests.test_menu import EXPECTED

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def menu(page: Page) -> Locator:
    return page.get_by_role("navigation", name="Hauptmenü")


def names(page: Page) -> list[str]:
    return [text.strip() for text in menu(page).locator("a .long").all_inner_texts()]


def overdue_part() -> None:
    part = create_product({"designation": "Klettergurt", "ei": "TST-MENU-1"})
    adopt_inspection([part], next_due=timezone.localdate() - timedelta(days=3))


@pytest.mark.parametrize("role", list(Role))
def test_every_entry_opens_its_page(page: Page, site: str, role: Role) -> None:
    sign_in(page, site, role)
    problems: list[str] = []

    def note(message: ConsoleMessage) -> None:
        # Ein Symbol für den Browser-Tab gibt es noch nicht.
        if message.type == "error" and not message.location["url"].endswith("/favicon.ico"):
            problems.append(message.text)

    page.on("console", note)
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.goto(f"{site}/")

    shown = names(page)

    assert sorted(shown) == sorted(EXPECTED[role, False])
    for name in shown:
        entry = menu(page).get_by_role("link", name=name)
        with page.expect_response(lambda response: response.request.is_navigation_request()) as got:
            entry.click()
        assert got.value.status == 200, name
        expect(menu(page).get_by_role("link", name=name)).to_have_attribute("aria-current", "page")
        expect(page.get_by_role("main").get_by_role("heading", level=1)).to_be_visible()
    assert problems == []


@pytest.mark.parametrize(("width", "height", "columns"), [(1366, 768, 1200), (1920, 1080, 1580)])
def test_lists_use_the_width_of_the_screen(
    page: Page, site: str, width: int, height: int, columns: int
) -> None:
    page.set_viewport_size({"width": width, "height": height})
    sign_in(page, site, Role.ADMIN)
    overdue_part()

    page.goto(f"{site}/teile/")

    table = page.get_by_role("table").bounding_box()
    assert table is not None and table["width"] >= columns
    assert_fits_width(page)
    # Ein Formular bleibt schmal genug zum Lesen.
    page.goto(f"{site}/teile/neu/produkt/")
    main = page.get_by_role("main").bounding_box()
    assert main is not None and main["width"] <= 900


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1366, 768),
        (1366, 681),  # knapp über der engsten Stufe
        # Laptop mit 1366 x 768: Tabs, Adresszeile und Taskleiste lassen der Seite so wenig Höhe.
        (1366, 650),
        (1366, 625),
        (1366, 600),
        (1536, 695),
        (1920, 681),
        (1920, 650),
        (1920, 625),
        (1920, 1080),
    ],
)
def test_whole_menu_is_visible_without_scrolling(
    page: Page, site: str, width: int, height: int
) -> None:
    """Mit Sachkunde stehen alle Punkte im Menü; keiner darf unten herausfallen."""
    page.set_viewport_size({"width": width, "height": height})
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)

    page.goto(f"{site}/")

    assert sorted(names(page)) == sorted(EXPECTED[Role.PPE_EXPERT, True])
    for link in menu(page).get_by_role("link").all():
        expect(link).to_be_in_viewport(ratio=1)
    expect(page.get_by_role("link", name="Konto: ")).to_be_in_viewport(ratio=1)
    expect(page.get_by_role("button", name="Abmelden")).to_be_in_viewport(ratio=1)


def test_tablet_rows_stay_large_enough_to_tap(
    new_context: CreateContextCallback, site: str
) -> None:
    """Quer gehaltenes Tablet mit wenig Höhe: lieber scrollen als zu kleine Zeilen."""
    page = new_context(
        viewport={"width": 1024, "height": 650}, has_touch=True, is_mobile=True
    ).new_page()
    sign_in(page, site, Role.ADMIN)
    page.goto(f"{site}/")

    boxes = [link.bounding_box() for link in menu(page).get_by_role("link").all()]

    assert min(box["height"] for box in boxes if box) >= 40


def test_narrow_menu_shows_short_words_but_keeps_the_full_names(page: Page, site: str) -> None:
    page.set_viewport_size({"width": 1366, "height": 768})
    sign_in(page, site, Role.VIEWER)
    overdue_part()
    page.goto(f"{site}/")

    # Vorleseprogramme bekommen den ganzen Namen und die Bedeutung der Zahl.
    entry = menu(page).get_by_role("link", name="Nächste Prüfungen 1 überfällig", exact=True)

    expect(entry.locator(".short")).to_have_text("Prüfungen")
    expect(entry.locator(".short")).to_be_visible()
    expect(entry.locator(".menu-count")).to_be_visible()


def test_phone_menu_opens_without_javascript(
    browser: Browser, new_context: CreateContextCallback, site: str
) -> None:
    context = new_context(viewport={"width": 390, "height": 844}, java_script_enabled=False)
    page = context.new_page()
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/")
    expect(menu(page)).to_have_count(0)

    page.locator("summary", has_text="Menü").click()

    expect(menu(page).get_by_role("link", name="Kalender")).to_be_visible()
    box = menu(page).bounding_box()
    assert box is not None and box["width"] >= 370
    menu(page).get_by_role("link", name="Kalender").click()
    expect(page.get_by_role("heading", name="Kalender", level=1)).to_be_visible()


@pytest.mark.parametrize("path", ["/", "/teile/", "/pruefung/naechste/", "/verwaltung/"])
def test_pages_fit_on_the_device(device_page: Page, site: str, path: str) -> None:
    sign_in(device_page, site, Role.ADMIN)
    overdue_part()

    device_page.goto(f"{site}{path}")

    expect(device_page.get_by_role("main").get_by_role("heading", level=1)).to_be_visible()
    assert_fits_width(device_page)


def test_menu_works_with_the_keyboard(page: Page, site: str) -> None:
    sign_in(page, site, Role.LENDER)
    page.goto(f"{site}/")

    page.keyboard.press("Tab")
    skip = page.get_by_role("link", name="Zum Inhalt springen")
    expect(skip).to_be_focused()
    expect(skip).to_be_in_viewport()
    page.keyboard.press("Enter")
    expect(page.get_by_role("main")).to_be_focused()

    page.goto(f"{site}/")
    for _ in range(3):  # „Zum Inhalt springen“, „PSAgent“, dann der erste Punkt
        page.keyboard.press("Tab")
    expect(menu(page).get_by_role("link", name="Start")).to_be_focused()
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    expect(menu(page).get_by_role("link", name="Ausleihen")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="Ausleihen", exact=True)).to_be_visible()


def test_login_and_counter_have_no_menu(page: Page, site: str) -> None:
    page.goto(f"{site}/anmelden/")
    expect(page.get_by_role("heading", name="Anmelden")).to_be_visible()
    expect(menu(page)).to_have_count(0)

    sign_in(page, site, Role.LENDER)
    page.goto(f"{site}/theke/")
    expect(page.get_by_role("link", name="Rückgabe").first).to_be_visible()
    expect(menu(page)).to_have_count(0)
    expect(page.locator("summary", has_text="Menü")).to_have_count(0)


def test_admin_switches_the_reminders(page: Page, site: str) -> None:
    sign_in(page, site, Role.ADMIN)
    page.goto(f"{site}/verwaltung/")

    page.get_by_role("button", name="Erinnerungen ausschalten").click()

    expect(page.get_by_text("E-Mail-Erinnerungen für alle aus.")).to_be_visible()
    expect(page.get_by_role("button", name="Erinnerungen einschalten")).to_be_visible()


def test_menu_is_not_printed(page: Page, site: str) -> None:
    sign_in(page, site, Role.VIEWER)
    page.goto(f"{site}/teile/")

    page.emulate_media(media="print")

    expect(menu(page)).to_have_count(0)
    expect(page.get_by_role("heading", name="Teile", level=1)).to_be_visible()
