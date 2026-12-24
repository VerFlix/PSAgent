"""Ende-zu-Ende: „Tauschen“ als Auswahl mit Bildern, Tablet 1280 x 800 mit Touch (#218)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from django.test import override_settings
from playwright.sync_api import Locator, Page, expect

from accounts.models import Role
from inventory.models import EventKind, Part
from inventory.services import record_event
from lending.models import Loan
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_theke_e2e import (
    TABLET,
    choose_period,
    finish_signature,
    follow,
    known_borrower,
    ready_part,
    use_theke_device,
)
from tests.e2e.test_theke_photos_e2e import (
    HINT,
    assert_photo,
    assert_placeholder,
    assert_same_size,
    line,
    model_photo,
    own_photo,
    set_model,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
    pytest.mark.browser_context_args(viewport=TABLET, has_touch=True),
]


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


def to_parts(page: Page, site: str) -> None:
    page.goto(f"{site}/theke/")
    page.get_by_role("button", name="Ausgabe").click()
    choose_period(page, "1 Woche")


@pytest.fixture
def theke(page: Page, site: str) -> Page:
    """Angemeldet am Vereinsgerät der Art „Theke“."""
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    return page


def swap_button(page: Page, ei: str) -> Locator:
    return page.get_by_role("button", name=f"{ei} tauschen")


def choice(page: Page) -> Locator:
    return page.get_by_role("dialog")


def tile(page: Page, ei: str) -> Locator:
    return choice(page).get_by_role("listitem").filter(has_text=ei).get_by_role("button")


def helmets(count: int, name: str = "Kletterhelm") -> list[Part]:
    return [ready_part(f"DAV-HL-H-{30 + i}", f"{name} {i}") for i in range(1, count + 1)]


def test_swap_by_finger_up_to_the_loan(theke: Page, site: str) -> None:
    """Tauschen, Teil am Bild erkennen und antippen: Die Zeile zeigt die neue EI samt Foto."""
    first, second, third = helmets(3)
    model = model_photo(first)
    set_model(second)
    own = own_photo(second)
    known_borrower()
    to_parts(theke, site)
    theke.get_by_role("button", name="Helm eins mehr").tap()
    swap_button(theke, "DAV-HL-H-31").tap()

    dialog = choice(theke)
    expect(dialog.get_by_role("heading", name="Helm tauschen")).to_be_visible()
    expect(dialog.get_by_text(HINT)).to_be_visible()
    expect(dialog.get_by_role("listitem")).to_have_count(3)
    assert_photo(tile(theke, "DAV-HL-H-31"), model)
    assert_photo(tile(theke, "DAV-HL-H-32"), own)
    assert_placeholder(tile(theke, "DAV-HL-H-33"))
    assert_same_size(dialog.get_by_role("listitem"))
    expect(tile(theke, "DAV-HL-H-31")).to_have_attribute("aria-current", "true")
    expect(dialog.get_by_text("jetzt gewählt")).to_have_count(1)
    expect(dialog).to_be_in_viewport(ratio=1)
    assert_fits_width(theke)

    tile(theke, "DAV-HL-H-32").locator("img").tap()
    expect(dialog).to_have_count(0)
    expect(theke.locator(".line")).to_have_count(1)
    assert_photo(line(theke, "DAV-HL-H-32"), own)

    # Die Zeile kam per htmx in die Seite; das nächste Tauschen muss auch dort gehen.
    swap_button(theke, "DAV-HL-H-32").tap()
    expect(tile(theke, "DAV-HL-H-32")).to_have_attribute("aria-current", "true")
    tile(theke, "DAV-HL-H-33").tap()
    expect(line(theke, "DAV-HL-H-33")).to_be_visible()

    follow(theke, "Weiter: Entleiher")
    theke.get_by_label("Name suchen (ab 3 Zeichen) oder Mitgliedsausweis scannen").fill("Kim")
    theke.get_by_role("button", name="Kim Beispiel").click()
    theke.get_by_role("button", name="unverändert (nachgefragt)").click()
    follow(theke, "Weiter: Unterschrift")
    finish_signature(theke)
    expect(theke.get_by_text("Ausgegeben: 1 Teil")).to_be_visible()
    assert Loan.objects.get().part == third


def test_cancel_changes_nothing(theke: Page, site: str) -> None:
    """Abbrechen mit dem Knopf, mit Esc oder durch Tippen daneben; auch per Tastatur."""
    helmets(2)
    to_parts(theke, site)
    theke.get_by_role("button", name="Helm eins mehr").tap()
    button, dialog = swap_button(theke, "DAV-HL-H-31"), choice(theke)
    posts: list[str] = []
    theke.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)

    button.tap()
    cancel = dialog.get_by_role("button", name="Abbrechen")
    box = cancel.bounding_box()
    assert box is not None and min(box["width"], box["height"]) >= 48
    cancel.tap()
    expect(dialog).to_be_hidden()

    button.tap()
    expect(dialog).to_be_visible()
    theke.touchscreen.tap(20, 400)
    expect(dialog).to_be_hidden()

    button.focus()
    for close_key in ("Escape", "Enter"):  # Enter trifft „Abbrechen“, das den Fokus bekommt.
        theke.keyboard.press("Enter")
        expect(cancel).to_be_focused()
        theke.keyboard.press(close_key)
        expect(dialog).to_be_hidden()
        expect(button).to_be_focused()

    expect(line(theke, "DAV-HL-H-31")).to_be_visible()
    assert posts == []
    theke.reload()
    expect(theke.locator(".line strong")).to_have_text(["DAV-HL-H-31"])

    swap_button(theke, "DAV-HL-H-31").focus()  # Auswählen geht auch ganz ohne Finger.
    theke.keyboard.press("Enter")
    expect(cancel).to_be_focused()
    theke.keyboard.press("Tab")
    theke.keyboard.press("Tab")
    expect(tile(theke, "DAV-HL-H-32")).to_be_focused()
    theke.keyboard.press("Enter")
    expect(theke.locator(".line strong")).to_have_text(["DAV-HL-H-32"])


def test_double_tap_swaps_once(theke: Page, site: str) -> None:
    helmets(2)
    to_parts(theke, site)
    theke.get_by_role("button", name="Helm eins mehr").tap()
    swap_button(theke, "DAV-HL-H-31").tap()

    tile(theke, "DAV-HL-H-32").dblclick()

    expect(theke.locator(".line strong")).to_have_text(["DAV-HL-H-32"])
    theke.wait_for_load_state("networkidle")
    expect(theke.locator(".notice")).to_have_count(0)


def test_part_locked_while_choosing_is_refused(theke: Page, site: str) -> None:
    """Der Server prüft erneut; der Hinweis verschwindet beim nächsten „Tauschen“."""
    _, second, _ = helmets(3)
    to_parts(theke, site)
    theke.get_by_role("button", name="Helm eins mehr").tap()
    swap_button(theke, "DAV-HL-H-31").tap()
    expect(tile(theke, "DAV-HL-H-32")).to_be_visible()
    record_event(second, EventKind.LOCKED, actor=None, comment="Riss")

    tile(theke, "DAV-HL-H-32").tap()

    notice = theke.get_by_role("alert")
    expect(notice).to_contain_text("Dieses Teil steht nicht zur Auswahl.")
    expect(choice(theke)).to_have_count(0)
    expect(theke.locator(".line strong")).to_have_text(["DAV-HL-H-31"])
    swap_button(theke, "DAV-HL-H-31").tap()
    expect(tile(theke, "DAV-HL-H-33")).to_be_visible()
    expect(tile(theke, "DAV-HL-H-32")).to_have_count(0)
    expect(notice).to_have_count(0)


def test_nothing_else_free_shows_the_hint(theke: Page, site: str) -> None:
    ready_part("DAV-HL-G-1", "Klettergurt", size="M")
    to_parts(theke, site)
    theke.get_by_role("button", name="Klettergurt Größe M hinzufügen").tap()

    swap_button(theke, "DAV-HL-G-1").tap()

    expect(theke.get_by_role("status").filter(has_text="Kein anderes Teil frei")).to_be_visible()
    expect(choice(theke)).to_have_count(0)
    expect(line(theke, "DAV-HL-G-1")).to_be_visible()


@pytest.mark.parametrize("device_page", ["Handy", "Tablet"], indirect=True)
def test_many_parts_fit_on_mobile(device_page: Page, site: str) -> None:
    """Viele Teile mit langen Namen: Man blättert in der Auswahl, „Abbrechen“ bleibt sichtbar."""
    sign_in(device_page, site, Role.LENDER)
    parts = helmets(12, "Klettersteigsetausführung" * 3)
    model_photo(parts[0])
    to_parts(device_page, site)
    device_page.get_by_role("button", name="Helm eins mehr").tap()
    swap_button(device_page, "DAV-HL-H-31").tap()

    dialog = choice(device_page)
    expect(dialog.get_by_role("listitem")).to_have_count(12)
    assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth"), "Auswahl zu breit"
    assert_fits_width(device_page)
    widths = dialog.locator(".what").evaluate_all("all => all.map(e => e.clientWidth)")
    assert min(widths) >= 140, widths
    last = tile(device_page, "DAV-HL-H-42")
    last.scroll_into_view_if_needed()
    expect(dialog.get_by_role("button", name="Abbrechen")).to_be_in_viewport(ratio=1)
    last.tap()

    expect(device_page.locator(".line strong")).to_have_text(["DAV-HL-H-42"])
