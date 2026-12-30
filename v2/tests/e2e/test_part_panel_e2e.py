"""Ende-zu-Ende: Einzelheiten neben der Teileliste (#289, Parität 6)."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from django.test import override_settings
from playwright.sync_api import Browser, ConsoleMessage, Locator, Page, expect

from accounts.models import Role
from inventory.models import EventKind, Part
from inventory.photos import save_photo
from inventory.services import record_event
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_part_list_e2e import LAPTOP, menu, rows
from tests.e2e.test_photos_e2e import assert_loaded
from tests.e2e.test_theke_e2e import TABLET, ready_part, use_theke_device
from tests.helpers import make_photo

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

NAME = "Klettergurt Beispielmodell verstellbar"


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


@pytest.fixture
def stock(transactional_db: None) -> list[Part]:
    """Zwanzig Gurte mit Foto, der dritte gesperrt."""
    parts = [ready_part(f"DAV-HL-G-{number}", NAME, "M-XL") for number in range(1, 21)]
    for part in parts:
        save_photo(part, make_photo(size=(300, 400)), "foto.jpg", actor=None)
    record_event(parts[2], EventKind.LOCKED, actor=None, comment="Naht offen")
    return parts


def panel(page: Page) -> Locator:
    return page.get_by_role("complementary", name="Einzelheiten zum Teil")


def arrow(page: Page, number: int) -> Locator:
    return page.get_by_role(
        "link", name=f"Einzelheiten zu {NAME}, EI DAV-HL-G-{number}", exact=True
    )


def status_cell(page: Page, index: int) -> Locator:
    """Eine Stelle der Zeile ohne Link und ohne Häkchen."""
    return rows(page).nth(index).locator(".part-status")


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_click_opens_details_beside_the_list(page: Page, site: str, stock: list[Part]) -> None:
    refused: list[str] = []

    def note(message: ConsoleMessage) -> None:
        if "Content Security Policy" in message.text:
            refused.append(message.text)

    page.on("console", note)
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/?status=locked")
    page.get_by_role("link", name="Im Bestand").click()
    expect(panel(page)).to_have_count(0)

    before = rows(page).nth(2).bounding_box()
    status_cell(page, 2).click()

    expect(panel(page)).to_contain_text("EI DAV-HL-G-3")
    for text in ("gesperrt", "Naht offen", "M–XL", "GAL DAV-HL-G-3", "Zeitleiste"):
        expect(panel(page)).to_contain_text(text)
    expect(panel(page)).to_be_in_viewport(ratio=1)
    assert_loaded(panel(page).get_by_role("img", name="Foto von").first)
    expect(rows(page).nth(2)).to_have_attribute("aria-current", "true")
    after = rows(page).nth(2).bounding_box()
    assert before is not None and after is not None
    assert abs(after["y"] - before["y"]) <= 1  # die Zeile bleibt unter dem Mauszeiger
    # Die Liste bleibt eine Tabelle, mindestens zwölf Teile sind weiter zu sehen.
    assert_fits_width(page)
    expect(page.get_by_role("columnheader", name="Prüfung bis")).to_be_visible()
    for index in range(12):
        expect(rows(page).nth(index)).to_be_in_viewport(ratio=1)

    status_cell(page, 4).click()
    expect(panel(page)).to_contain_text("EI DAV-HL-G-5")
    expect(panel(page)).not_to_contain_text("Naht offen")
    expect(page.locator(".parts [aria-current]")).to_have_count(1)

    panel(page).get_by_role("button", name="Einzelheiten schließen").click()
    expect(panel(page)).to_have_count(0)
    expect(page.locator(".parts [aria-current]")).to_have_count(0)
    expect(page).to_have_url(f"{site}/teile/")
    assert refused == []


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_with_the_keyboard(page: Page, site: str, stock: list[Part]) -> None:
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/")

    arrow(page, 2).focus()
    page.keyboard.press("Enter")
    expect(panel(page).get_by_role("heading", name=NAME).first).to_be_focused()
    page.keyboard.press("Tab")
    expect(panel(page).get_by_role("link", name=NAME)).to_be_focused()

    # Esc schließt erst die Großansicht des Fotos, dann die Einzelheiten.
    panel(page).get_by_role("button", name="Foto von").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(panel(page)).to_be_visible()
    page.keyboard.press("Escape")
    expect(panel(page)).to_have_count(0)
    expect(arrow(page, 2)).to_be_focused()

    # Ein offenes Menü und das Suchfeld verbrauchen Esc selbst.
    page.keyboard.press("Enter")
    expect(panel(page)).to_be_visible()
    menu(page, "Anlegen").locator("summary").click()
    page.keyboard.press("Escape")
    expect(menu(page, "Anlegen")).to_have_js_property("open", False)
    page.get_by_role("searchbox", name="Suche").press("Escape")
    expect(panel(page)).to_be_visible()
    # Enter auf dem Pfeil des offenen Teils schließt.
    arrow(page, 2).press("Enter")
    expect(panel(page)).to_have_count(0)


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_what_does_not_open_details(page: Page, site: str, stock: list[Part]) -> None:
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/")

    # Das Häkchen und die Stelle knapp daneben
    row = rows(page).nth(1)
    row.get_by_role("checkbox").check()
    row.locator(".part-check").click(position={"x": 2, "y": 2})
    # Text markieren, z. B. um die EI zu kopieren
    ei = row.locator(".part-ei").bounding_box()
    assert ei is not None
    middle = ei["y"] + ei["height"] / 2
    page.mouse.move(ei["x"] + 10, middle)
    page.mouse.down()
    page.mouse.move(ei["x"] + 80, middle, steps=4)
    page.mouse.up()
    assert page.evaluate("String(getSelection())")
    # Strg-Klick öffnet die Teileseite in einem neuen Tab.
    with page.context.expect_page() as opened:
        arrow(page, 2).click(modifiers=["ControlOrMeta"])
    expect(opened.value.get_by_role("heading", name=NAME, level=1)).to_be_visible()
    opened.value.close()
    expect(panel(page)).to_have_count(0)
    expect(page).to_have_url(f"{site}/teile/")

    # Der Name führt weiter zur Teileseite, auch der in den Einzelheiten.
    row.get_by_role("link", name=NAME, exact=True).click()
    expect(page).to_have_url(f"{site}/teile/{stock[1].pk}/")
    page.goto(f"{site}/teile/")
    status_cell(page, 1).click()
    panel(page).get_by_role("link", name=NAME, exact=True).click()
    expect(page).to_have_url(f"{site}/teile/{stock[1].pk}/")


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_open_part_survives_reload_and_back(page: Page, site: str, stock: list[Part]) -> None:
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/?art=G")
    status_cell(page, 3).click()
    expect(page).to_have_url(f"{site}/teile/?art=G&teil={stock[3].pk}")

    page.reload()
    expect(panel(page)).to_contain_text("EI DAV-HL-G-4")
    # Beim Laden bleibt der Fokus am Anfang der Seite.
    expect(page.locator("#einzelheiten :focus")).to_have_count(0)

    panel(page).get_by_role("link", name="Bearbeiten").click()
    expect(page.get_by_role("heading", name=re.compile("bearbeiten"))).to_be_visible()
    page.go_back()
    expect(panel(page)).to_contain_text("EI DAV-HL-G-4")

    status_cell(page, 5).click()
    expect(panel(page)).to_contain_text("EI DAV-HL-G-6")
    page.get_by_role("switch", name="Fotos anzeigen").click()
    expect(page.get_by_role("switch", name="Fotos anzeigen")).not_to_be_checked()
    expect(panel(page)).to_contain_text("EI DAV-HL-G-6")
    expect(panel(page).get_by_role("img", name="Foto von")).to_have_count(0)

    # Ein Filter beginnt ohne Einzelheiten; ein unbekanntes Teil stört nicht.
    page.get_by_role("link", name="Gesperrt 1").click()
    expect(page).to_have_url(f"{site}/teile/?art=G&status=locked")
    expect(panel(page)).to_have_count(0)
    page.goto(f"{site}/teile/?teil=999999")
    expect(rows(page)).to_have_count(20)
    expect(panel(page)).to_have_count(0)


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_last_click_wins(page: Page, site: str, stock: list[Part]) -> None:
    """Eine langsame Antwort überschreibt nicht, was danach angeklickt wurde."""
    sign_in(page, site, Role.VIEWER)
    page.goto(f"{site}/teile/")
    page.evaluate(
        """() => { window.seen = [];
        document.getElementById("einzelheiten").addEventListener("htmx:afterSwap", (event) => {
          if (event.target.id === "einzelheiten")
            window.seen.push(event.target.querySelector(".ei").textContent); }); }"""
    )

    # Beide Klicks, bevor eine Antwort da sein kann
    page.evaluate(
        """() => { const cells = document.querySelectorAll(".part-status");
        cells[0].click(); cells[1].click(); }"""
    )

    expect(panel(page)).to_contain_text("EI DAV-HL-G-2")
    page.wait_for_load_state("networkidle")
    assert page.evaluate("window.seen") == ["EI DAV-HL-G-2"]
    expect(page).to_have_url(f"{site}/teile/?teil={stock[1].pk}")


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_refused_answer_leads_to_the_page(page: Page, site: str, stock: list[Part]) -> None:
    """Gibt es keine Einzelheiten, sagt die Teileseite warum; abgemeldet zur Anmeldung."""
    sign_in(page, site, Role.VIEWER)
    page.goto(f"{site}/teile/")
    page.route(
        f"**/teile/{stock[0].pk}/",
        lambda route: (
            route.fulfill(status=500, body="")
            if route.request.headers.get("hx-request")
            else route.continue_()
        ),
    )
    status_cell(page, 0).click()
    expect(page).to_have_url(f"{site}/teile/{stock[0].pk}/")
    expect(page.get_by_role("heading", name=NAME, level=1)).to_be_visible()

    # „Zurück“ führt in die Liste und nicht gleich wieder zur Teileseite.
    page.go_back()
    expect(rows(page)).to_have_count(20)
    page.wait_for_load_state("networkidle")
    expect(page).to_have_url(f"{site}/teile/")
    page.context.clear_cookies()
    status_cell(page, 1).click()
    expect(page).to_have_url(re.compile(r"/anmelden/"))


def test_without_javascript(browser: Browser, site: str, stock: list[Part]) -> None:
    context = browser.new_context(
        java_script_enabled=False, viewport={"width": 1366, "height": 768}
    )
    page = context.new_page()
    sign_in(page, site, Role.VIEWER)

    page.goto(f"{site}/teile/")
    arrow(page, 2).click()

    expect(page).to_have_url(f"{site}/teile/{stock[1].pk}/")
    expect(page.get_by_role("heading", name="Zeitleiste")).to_be_visible()
    context.close()


@pytest.mark.parametrize("width", [1280, 1920])
def test_table_stays_readable_beside_the_panel(
    width: int, page: Page, site: str, stock: list[Part]
) -> None:
    """Auch schmal bricht kein Wort in der Mitte um: Die Zeilen bleiben niedrig."""
    page.set_viewport_size({"width": width, "height": 800})
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/?teil={stock[2].pk}")

    expect(panel(page)).to_contain_text("EI DAV-HL-G-3")
    assert_fits_width(page)
    for index in range(4):
        box = rows(page).nth(index).bounding_box()
        assert box is not None and box["height"] <= 75


@pytest.mark.browser_context_args(has_touch=True)
@pytest.mark.parametrize("width", [390, 768, 1024])
def test_devices_without_room_go_to_the_page(
    width: int, page: Page, site: str, stock: list[Part]
) -> None:
    """Handy und Tablet: kein Pfeil, keine Einzelheiten; der Name führt zur Teileseite."""
    page.set_viewport_size({"width": width, "height": 844})
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/?teil={stock[0].pk}")

    expect(rows(page)).to_have_count(20)
    expect(arrow(page, 1)).to_have_count(0)
    status_cell(page, 0).tap()
    page.wait_for_load_state("networkidle")
    expect(panel(page)).to_have_count(0)
    assert_fits_width(page)
    rows(page).first.get_by_role("link", name=NAME, exact=True).tap()
    expect(page).to_have_url(f"{site}/teile/{stock[0].pk}/")


@pytest.mark.browser_context_args(viewport=TABLET, has_touch=True)
def test_counter_device_goes_to_the_page(page: Page, site: str, stock: list[Part]) -> None:
    sign_in(page, site, Role.LENDER)
    use_theke_device(page, site)
    page.goto(f"{site}/teile/?teil={stock[0].pk}")

    expect(rows(page)).to_have_count(20)
    expect(arrow(page, 1)).to_have_count(0)
    expect(panel(page)).to_have_count(0)
