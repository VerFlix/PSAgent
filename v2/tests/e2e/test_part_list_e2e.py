"""Ende-zu-Ende: Teileliste als dichte Tabelle mit Filtern (#289, Parität 4, 11)."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from django.test import override_settings
from playwright.sync_api import Browser, ConsoleMessage, Locator, Page, expect

from accounts.models import Role
from inventory.models import EventKind, Part
from inventory.photos import save_photo
from inventory.services import create_system, record_event
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_photos_e2e import assert_loaded
from tests.e2e.test_theke_e2e import TABLET, ready_part, use_theke_device
from tests.helpers import make_photo

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

LAPTOP = {"width": 1366, "height": 768}


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


@pytest.fixture
def stock(transactional_db: None) -> list[Part]:
    """Gurte in Größen, davon einer gesperrt, ein Helm und ein System; lange Namen."""
    name = "Klettergurt Beispielmodell verstellbar"
    sizes = ["S", "M", "M-XL", "L", "K1"]
    parts = [ready_part(f"DAV-HL-G-{n}", name, size) for n, size in enumerate(sizes, 101)]
    parts.append(ready_part("DAV-HL-H-7", "Helm"))
    parts.append(create_system("Rettungssatz", [{"ei": f"DAV-HL-RS-{n}"} for n in range(1, 5)]))
    record_event(parts[3], EventKind.LOCKED, actor=None, comment="Naht offen")
    return parts


def rows(page: Page) -> Locator:
    return page.locator(".parts tbody tr")


def menu(page: Page, label: str) -> Locator:
    """Aufklappbares Feld: Filter („Zeitraum“, „Art“, „Größe“), „Anlegen“ oder „QR-Etiketten“."""
    return page.locator("details.drop").filter(has=page.locator("summary", has_text=label))


def inside(page: Page, box: Locator) -> None:
    """Das aufgeklappte Feld ragt an keiner Seite über den Bildschirm."""
    expect(box).to_be_visible()
    edges = box.bounding_box()
    width = page.evaluate("document.documentElement.clientWidth")
    assert edges is not None
    assert edges["x"] >= 0 and edges["x"] + edges["width"] <= width


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_twelve_parts_are_visible_on_a_laptop(page: Page, site: str) -> None:
    """Mit Fotos, ohne Scrollen und ohne Verstoß gegen die CSP."""
    refused: list[str] = []

    def note(message: ConsoleMessage) -> None:
        if "Content Security Policy" in message.text:
            refused.append(message.text)

    page.on("console", note)
    sign_in(page, site, Role.TRAINER)
    for number in range(20):
        part = ready_part(f"DAV-HL-G-{number}", "Klettergurt Beispielmodell verstellbar", "M-XL")
        save_photo(part, make_photo(size=(300, 400)), "foto.jpg", actor=None)
        if number % 4 == 0:
            record_event(part, EventKind.LOCKED, actor=None, comment="Naht offen")

    page.goto(f"{site}/teile/")

    expect(rows(page)).to_have_count(20)
    for index in range(12):
        expect(rows(page).nth(index)).to_be_in_viewport(ratio=1)
    photo = rows(page).first.get_by_role("img", name="Foto von")
    assert_loaded(photo)
    frame = rows(page).first.locator(".thumb").bounding_box()
    assert frame is not None and (frame["width"], frame["height"]) == (32, 32)
    assert_fits_width(page)
    # Beim Scrollen bleiben die Überschriften der Spalten stehen.
    rows(page).last.scroll_into_view_if_needed()
    page.mouse.wheel(0, 200)
    expect(page.get_by_role("columnheader", name="Status heute")).to_be_in_viewport(ratio=1)
    assert refused == []


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_filters_with_the_mouse(page: Page, site: str, stock: list[Part]) -> None:
    sign_in(page, site, Role.VIEWER)
    page.goto(f"{site}/teile/")

    page.get_by_role("link", name="Gesperrt 1").click()
    expect(page).to_have_url(f"{site}/teile/?status=locked")
    expect(rows(page)).to_have_count(1)
    expect(rows(page)).to_contain_text("gesperrt")
    expect(page.get_by_role("link", name="Gesperrt 1")).to_have_attribute("aria-current", "true")

    page.get_by_role("link", name="Im Bestand 7").click()
    menu(page, "Größe").locator("summary").click()
    page.get_by_role("link", name="L 2", exact=True).click()
    expect(rows(page)).to_have_count(2)
    expect(menu(page, "Größe").locator("summary")).to_have_text("Größe: L")

    page.get_by_role("searchbox", name="Suche").fill("dav-hl-g-103")
    page.get_by_role("button", name="Suchen").click()
    expect(page).to_have_url(re.compile(r"groesse=L&q=dav-hl-g-103$"))
    expect(rows(page)).to_have_count(1)
    expect(rows(page)).to_contain_text("M–XL")

    page.get_by_role("link", name="Filter aufheben").click()
    expect(rows(page)).to_have_count(7)
    expect(page.get_by_role("searchbox", name="Suche")).to_have_value("")


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_menus_close_again(page: Page, site: str, stock: list[Part]) -> None:
    """Esc, ein Klick daneben, das nächste Menü und Weitergehen schließen; Esc führt zurück."""
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/")
    kind, size, create = (menu(page, label) for label in ("Art", "Größe", "Anlegen"))

    kind.locator("summary").focus()
    page.keyboard.press("Enter")
    expect(kind.get_by_role("link", name="Klettergurt 5")).to_be_visible()
    page.keyboard.press("Tab")
    page.keyboard.press("Escape")
    expect(kind).to_have_js_property("open", False)
    expect(kind.locator("summary")).to_be_focused()

    size.locator("summary").click()
    create.locator("summary").click()
    expect(size).to_have_js_property("open", False)
    expect(create.get_by_role("link", name="Serie anlegen")).to_be_visible()
    page.locator("header.side").click(position={"x": 4, "y": 4})
    expect(create).to_have_js_property("open", False)

    size.locator("summary").click()
    expect(size).to_have_js_property("open", True)
    page.locator(".parts input").first.focus()  # Der Fokus geht weiter, die Zeilen sind frei.
    expect(size).to_have_js_property("open", False)

    # Per Tastatur bis zum Ziel: Der Fokus verlässt das Menü nicht vorzeitig.
    kind.locator("summary").focus()
    for key in ("Enter", "Tab", "Tab", "Tab", "Enter"):
        page.keyboard.press(key)
    expect(page).to_have_url(f"{site}/teile/?art=H")
    expect(rows(page)).to_have_count(1)


def test_without_javascript(browser: Browser, site: str, stock: list[Part]) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    sign_in(page, site, Role.TRAINER)

    page.goto(f"{site}/teile/")
    menu(page, "Art").locator("summary").click()
    page.get_by_role("link", name="Helm 1").click()
    expect(rows(page)).to_have_count(1)
    rows(page).get_by_role("link", name="Helm", exact=True).click()
    expect(page.get_by_role("heading", name="Helm")).to_be_visible()

    page.goto(f"{site}/teile/")
    menu(page, "Anlegen").locator("summary").click()
    page.get_by_role("link", name="System anlegen").click()
    expect(page.get_by_role("heading", name="System anlegen")).to_be_visible()
    context.close()


def test_list_on_devices(device_page: Page, site: str, stock: list[Part]) -> None:
    page = device_page
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/?art=G")

    expect(rows(page)).to_have_count(5)
    assert_fits_width(page)
    for label in ("Zeitraum", "Art", "Größe", "Anlegen"):
        menu(page, label).locator("summary").click()
        inside(page, menu(page, label).locator(".drop-box"))
        assert_fits_width(page)
    page.keyboard.press("Escape")
    inside(page, page.get_by_role("button", name="Suchen"))
    # Jede Zeile nennt alles, auch wo die Spaltenköpfe fehlen.
    locked = rows(page).filter(has_text="DAV-HL-G-104")
    for text in ("Klettergurt Beispielmodell", "gesperrt", str(stock[3].components.get().size)):
        expect(locked).to_contain_text(text)
    heads = page.locator(".parts thead").bounding_box()
    assert heads is not None
    expect(locked.locator(".part-label")).to_be_visible(visible=heads["height"] < 5)


def test_first_free_label_can_be_chosen(page: Page, site: str, stock: list[Part]) -> None:
    """Ein angebrochener Bogen: Das Feld war seit #286 unsichtbar."""
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/")

    page.get_by_label("Klettergurt Beispielmodell verstellbar markieren").first.check()
    menu(page, "QR-Etiketten").locator("summary").click()
    page.get_by_label("Erstes freies Etikett auf dem Bogen").fill("9")
    with (
        page.expect_request(re.compile(r"/teile/etiketten/")) as sent,
        page.expect_download() as download,
    ):
        page.get_by_role("button", name="Etiketten als PDF").click()

    assert "start=9" in sent.value.url
    assert download.value.suggested_filename.endswith(".pdf")


@pytest.mark.browser_context_args(viewport=TABLET, has_touch=True)
def test_list_at_the_counter_device(page: Page, site: str, stock: list[Part]) -> None:
    """Am Theke-Gerät ohne Menü links und mit großer Schrift."""
    sign_in(page, site, Role.TRAINER)
    use_theke_device(page, site)

    page.goto(f"{site}/teile/")

    assert_fits_width(page)
    chip = page.get_by_role("link", name="Gesperrt 1").bounding_box()
    assert chip is not None and chip["height"] >= 44
    expect(menu(page, "Anlegen")).to_have_count(0)  # dort höchstens Rechte eines Verleihers
    menu(page, "Größe").locator("summary").click()
    inside(page, menu(page, "Größe").locator(".drop-box"))
    page.get_by_role("link", name="Gesperrt 1").click()
    expect(rows(page)).to_have_count(1)
