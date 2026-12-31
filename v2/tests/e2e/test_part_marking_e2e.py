"""E2E: Belegung, „frei von bis“ und Leiste für markierte Teile (#289, Parität 7, 11, 20)."""

import re
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest
from django.test import override_settings
from django.utils import timezone
from playwright.sync_api import Browser, ConsoleMessage, Locator, Page, expect

from accounts.models import Qualification, Role, User
from inspections import services as inspections
from inventory.models import EventKind, Part
from inventory.services import create_system, record_event
from lending.services import lend, reserve
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_part_list_e2e import LAPTOP, inside, menu, rows
from tests.e2e.test_part_panel_e2e import panel, status_cell
from tests.e2e.test_theke_e2e import TABLET, known_borrower, ready_part, use_theke_device
from tests.helpers import make_inspector
from tests.lending.conftest import checkout_kwargs

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

DAY = timedelta(days=1)


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


@pytest.fixture
def stock(transactional_db: None) -> list[Part]:
    """Zwanzig Gurte: 1 unterwegs, 2 ab übermorgen reserviert, 3 gesperrt, die übrigen frei."""
    parts = [ready_part(f"DAV-HL-G-{number}", "Klettergurt", "M") for number in range(1, 21)]
    today, person, staff = timezone.localdate(), known_borrower(), make_inspector(role=Role.LENDER)
    lend(person, [parts[0]], today, today + 3 * DAY, **checkout_kwargs(staff))
    reserve(person, [parts[1]], today + 2 * DAY, today + 4 * DAY, actor=staff)
    record_event(parts[2], EventKind.LOCKED, actor=None, comment="Naht offen")
    return parts


def sign_in_expert(page: Page, site: str) -> User:
    """Konto mit gültiger Sachkunde; nur damit gibt es die Prüfungsrunde."""
    expert = sign_in(page, site, Role.PPE_EXPERT)
    today = timezone.localdate()
    Qualification.objects.create(user=expert, valid_from=today, valid_until=today + 90 * DAY)
    return expert


def bar(page: Page) -> Locator:
    """Leiste zu den markierten Teilen."""
    return page.get_by_role("group", name="Markierte Teile")


def mark(page: Page, *numbers: int) -> None:
    for number in numbers:
        row = rows(page).filter(has_text=re.compile(rf"DAV-HL-G-{number}(?!\d)"))
        row.get_by_role("checkbox").check()


def edge(locator: Locator) -> tuple[float, float]:
    box = locator.bounding_box()
    assert box is not None
    return box["x"], box["x"] + box["width"]


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_bookings_beside_the_status(page: Page, site: str, stock: list[Part]) -> None:
    """Balken je Tag, als Text für Vorleseprogramme; ohne Verstoß gegen die CSP."""
    refused: list[str] = []

    def note(message: ConsoleMessage) -> None:
        if "Content Security Policy" in message.text:
            refused.append(message.text)

    page.on("console", note)
    sign_in(page, site, Role.VIEWER)
    page.goto(f"{site}/teile/")

    today = timezone.localdate()
    lane = rows(page).nth(0).locator(".part-lane")
    expect(lane).to_be_visible()
    expect(lane).to_have_attribute("title", f"unterwegs {today:%d.%m.}–{today + 3 * DAY:%d.%m.}")
    # Der Balken beginnt am heutigen Tag und reicht über vier von 28 Tagen.
    left, right = edge(lane.locator("svg"))
    start, end = edge(lane.locator(".bar"))
    day = (right - left) / 28
    assert start == pytest.approx(left + today.weekday() * day, abs=2)
    assert end - start == pytest.approx(4 * day, abs=2)
    expect(rows(page).nth(1).locator(".bar-reserved")).to_have_count(1)
    expect(rows(page).nth(5).locator(".bar")).to_have_count(0)
    assert_fits_width(page)
    # Kopf und Zeilen stehen genau untereinander.
    assert edge(page.locator(".axis-head")) == pytest.approx((left, right), abs=1)
    for index in range(12):
        expect(rows(page).nth(index)).to_be_in_viewport(ratio=1)

    # Neben den Einzelheiten ist am Laptop kein Platz dafür.
    status_cell(page, 0).click()
    expect(panel(page)).to_be_visible()
    expect(lane).to_be_hidden()
    page.keyboard.press("Escape")
    expect(lane).to_be_visible()
    assert refused == []


# In einem Zug gemessen, sonst kann sich die Seite zwischen zwei Fragen noch umstellen.
LAYOUT = """() => {
  const shown = (selector) => [...document.querySelectorAll(selector)]
    .filter((cell) => cell.getClientRects().length).length;
  const right = (selector) => document.querySelector(selector).getBoundingClientRect().right;
  const first = ".parts tbody tr:first-child td";
  return [right(".parts table"), right(".parts"), shown(".parts thead th"), shown(first),
    shown(first + ".part-lane"), shown(".axis-legend")];
}"""


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_table_never_leaves_its_frame(page: Page, site: str, stock: list[Part]) -> None:
    """Auch in schmaleren Fenstern, mit Zeitraum und neben den Einzelheiten, je mit langen Namen."""
    create_system(
        "Rettungssatz Beispielmodell", [{"ei": f"DAV-HL-RS-10{n}", "size": "K1"} for n in (1, 2)]
    )
    sign_in(page, site, Role.TRAINER)
    day = timezone.localdate() + 2 * DAY

    for address in ("", f"?von={day}&bis={day}"):
        page.goto(f"{site}/teile/{address}")
        expect(rows(page)).to_have_count(21)
        for width in (1366, 1280, 1240, 1210, 1180, 1100, 900, 700, 390, 1210, 1240, 1210, 1366):
            page.set_viewport_size({"width": width, "height": 768})
            page.wait_for_function("width => innerWidth === width", arg=width)
            for beside in (False, True):
                if beside and not rows(page).first.locator(".part-more").is_visible():
                    continue  # kein Platz für die Einzelheiten
                if beside:
                    status_cell(page, 0).click()
                    expect(panel(page)).to_be_visible()
                table, frame, heads, cells, lanes, legend = page.evaluate(LAYOUT)
                assert table <= frame + 1, (address, width, beside)
                assert lanes == legend, (address, width, beside)
                assert heads == cells or width <= 900, (address, width, beside)
                assert_fits_width(page)
                if beside:
                    page.keyboard.press("Escape")
                    expect(panel(page)).to_have_count(0)


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_free_from_to(page: Page, site: str, stock: list[Part]) -> None:
    sign_in(page, site, Role.VIEWER)
    page.goto(f"{site}/teile/?groesse=M")
    first, last = timezone.localdate() + 4 * DAY, timezone.localdate() + 5 * DAY

    menu(page, "Zeitraum").locator("summary").click()
    page.get_by_label("Frei von").fill(first.isoformat())
    page.get_by_label("bis", exact=True).fill(last.isoformat())
    page.get_by_role("button", name="Freie Teile zeigen").click()

    # Teil 1 ist dann zurück, 2 noch vergeben, 3 gesperrt.
    span = f"von={first}&bis={last}"
    expect(page).to_have_url(f"{site}/teile/?groesse=M&status=free&{span}")
    expect(rows(page)).to_have_count(18)
    expect(rows(page).first).to_contain_text("DAV-HL-G-1")
    expect(page.locator(".axis-wanted")).to_have_count(1)

    page.get_by_role("link", name="Im Bestand 20").click()
    expect(rows(page)).to_have_count(20)
    expect(rows(page).nth(1)).to_contain_text("nicht frei ist im Zeitraum bereits vergeben")
    expect(rows(page).nth(2)).to_contain_text("nicht frei ist gesperrt")
    assert_fits_width(page)

    page.locator("summary", has_text=f"{last:%d.%m.%Y}").click()
    page.get_by_role("link", name="Zurück auf heute").click()
    expect(page).to_have_url(f"{site}/teile/?groesse=M")
    expect(page.get_by_role("columnheader", name="Status heute")).to_be_visible()


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_bar_appears_with_the_first_mark(page: Page, site: str, stock: list[Part]) -> None:
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/")
    everything = page.get_by_role("checkbox", name="Alle Teile der Liste markieren")
    expect(bar(page)).to_have_count(0)

    mark(page, 4)
    expect(bar(page)).to_contain_text("1 Teil markiert")
    expect(bar(page)).to_be_in_viewport(ratio=1)
    expect(everything).to_have_js_property("indeterminate", True)
    expect(panel(page)).to_have_count(0)  # ein Häkchen öffnet keine Einzelheiten
    mark(page, 6)
    expect(page.get_by_role("status").filter(has_text="2 Teile markiert")).to_have_count(1)

    # Der Name im Download: nur die markierten, und kein Schlüssel in der Adresse.
    with (
        page.expect_request(re.compile(r"/teile/export/")) as sent,
        page.expect_download(),
    ):
        bar(page).get_by_role("button", name="Als CSV").click()
    assert re.findall(r"teil=(\d+)", sent.value.url) == [str(stock[3].pk), str(stock[5].pk)]
    assert "csrf" not in sent.value.url

    bar(page).get_by_role("button", name="Markierung aufheben").click()
    expect(bar(page)).to_have_count(0)
    expect(page.locator(".part-check :checked")).to_have_count(0)
    expect(everything).to_have_js_property("indeterminate", False)

    everything.check()
    expect(bar(page)).to_contain_text("20 Teile markiert")
    expect(page.locator(".part-check :checked")).to_have_count(20)
    everything.uncheck()
    expect(bar(page)).to_have_count(0)


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_keyboard_never_lands_under_the_bar(page: Page, site: str, stock: list[Part]) -> None:
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/teile/")
    mark(page, 1)

    for number in range(2, 21):
        for _ in range(3):  # Name, Pfeil, Häkchen der nächsten Zeile
            page.keyboard.press("Tab")
        box = page.locator(f"#teil-{stock[number - 1].pk}")
        expect(box).to_be_focused()
        focused, actions = box.bounding_box(), bar(page).bounding_box()
        assert focused is not None and actions is not None
        assert focused["y"] + focused["height"] <= actions["y"], number


@pytest.mark.browser_context_args(viewport=LAPTOP)
def test_marked_parts_into_the_round_and_back(page: Page, site: str, stock: list[Part]) -> None:
    expert = sign_in_expert(page, site)
    page.goto(f"{site}/teile/")
    mark(page, 9, 3)

    bar(page).get_by_role("button", name="In Prüfungsrunde legen").click()

    expect(page.get_by_text("2 Teile in die Prüfungsrunde gelegt.")).to_be_visible()
    expect(page).to_have_url(f"{site}/pruefung/runde/?ansicht=liste")
    round_ = inspections.open_round(expert)
    assert round_ is not None
    assert inspections.pending_parts(round_) == [stock[2], stock[8]]  # wie in der Liste
    assert not round_.results.exists()

    # „Zurück“: Häkchen und Zahl passen zusammen.
    page.go_back()
    expect(bar(page)).to_contain_text("2 Teile markiert")
    expect(page.locator(".part-check :checked")).to_have_count(2)


def test_without_javascript(browser: Browser, site: str, stock: list[Part]) -> None:
    """Leiste, Zeitraum und Runde gehen ohne Skript; nur „alle markieren“ gibt es dann nicht."""
    context = browser.new_context(
        java_script_enabled=False, viewport={"width": 1366, "height": 768}
    )
    page = context.new_page()
    expert = sign_in_expert(page, site)
    page.goto(f"{site}/teile/")
    expect(page.get_by_role("checkbox", name="Alle Teile der Liste markieren")).to_have_count(0)
    expect(bar(page)).to_have_count(0)

    mark(page, 5, 7)
    expect(bar(page)).to_be_in_viewport(ratio=1)
    bar(page).get_by_role("button", name="Markierung aufheben").click()
    expect(bar(page)).to_have_count(0)
    mark(page, 5)
    bar(page).get_by_role("button", name="In Prüfungsrunde legen").click()
    expect(page.get_by_text("1 Teil in die Prüfungsrunde gelegt.")).to_be_visible()
    round_ = inspections.open_round(expert)
    assert round_ is not None and inspections.pending_parts(round_) == [stock[4]]

    page.goto(f"{site}/teile/")
    menu(page, "Zeitraum").locator("summary").click()
    later = date.today() + 30 * DAY
    page.get_by_label("Frei von").fill(later.isoformat())
    page.get_by_label("bis", exact=True).fill(later.isoformat())
    page.get_by_role("button", name="Freie Teile zeigen").click()
    expect(rows(page)).to_have_count(19)
    context.close()


def test_on_devices(device_page: Page, site: str, stock: list[Part]) -> None:
    """Die Leiste passt aufs Handy und lässt noch Platz für die Liste."""
    page = device_page
    sign_in_expert(page, site)
    page.goto(f"{site}/teile/")
    mark(page, 4)

    assert_fits_width(page)
    expect(bar(page)).to_be_in_viewport(ratio=1)
    box, height = bar(page).bounding_box(), page.evaluate("innerHeight")
    assert box is not None and box["height"] <= height / 3
    for button in bar(page).get_by_role("button").all():
        inside(page, button)
    menu(page, "QR-Etiketten").locator("summary").click()
    inside(page, menu(page, "QR-Etiketten").locator(".drop-box"))
    expect(page.get_by_role("button", name="Etiketten als PDF")).to_be_in_viewport(ratio=1)


@pytest.mark.browser_context_args(viewport=TABLET, has_touch=True)
def test_at_the_counter_device(page: Page, site: str, stock: list[Part]) -> None:
    """Auch dort zu sehen, was frei ist; mit Rechten eines Verleihers bleibt der Export."""
    sign_in(page, site, Role.TRAINER)
    use_theke_device(page, site)
    page.goto(f"{site}/teile/")

    mark(page, 4)

    assert_fits_width(page)
    expect(bar(page).get_by_role("button", name="Als PDF")).to_be_visible()
    expect(bar(page).get_by_role("button", name="GAL anhängen")).to_have_count(0)
