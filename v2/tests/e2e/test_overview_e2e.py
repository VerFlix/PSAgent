"""Ende-zu-Ende: Ausleihen mit Zeitachse und Kalender (Parität 18, 20; #288)."""

import re
from collections.abc import Callable
from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import ConsoleMessage, Locator, Page, expect

from accounts.models import Role, User
from inventory.models import Part
from lending import services
from lending.extensions import extend
from lending.models import Booking
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_lending_e2e import ready_part
from tests.e2e.test_theke_e2e import TABLET, use_theke_device

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

DAY = timedelta(days=1)
Lend = Callable[..., Booking]


@pytest.fixture
def lend(monkeypatch: pytest.MonkeyPatch) -> Lend:
    """Gibt Teile an eine neue Person aus, auch rückwirkend; Tage gerechnet ab heute."""
    today = timezone.localdate()

    def make(actor: User, name: str, parts: list[Part], first: int, last: int) -> Booking:
        person = services.create_borrower(name, address="Teststraße 1", email="kim@example.org")
        with monkeypatch.context() as patch:
            patch.setattr("lending.services.today", lambda: min(today, today + first * DAY))
            return services.lend(
                person,
                parts,
                today + first * DAY,
                today + last * DAY,
                actor=actor,
                quick_check=True,
                gal_provided=True,
                signature=[[[1, 1], [5, 5]]],
                signer_name=name,
            )

    return make


def row(page: Page, name: str) -> Locator:
    return page.get_by_role("listitem").filter(has=page.get_by_role("link", name=name, exact=True))


def test_overview_and_calendar_fit_on_devices(device_page: Page, site: str, lend: Lend) -> None:
    page = device_page
    lender = sign_in(page, site, Role.LENDER)
    part = ready_part("TST-K1", designation="Klettergurt mit langer Bezeichnung")
    today = timezone.localdate()
    lend(lender, "Kim Beispiel", [part], 0, 2)

    page.goto(f"{site}/verleih/")
    expect(page.get_by_role("heading", name="Unterwegs (1)")).to_be_visible()
    assert_fits_width(page)

    page.get_by_role("main").get_by_role("link", name="Kalender").first.click()
    expect(page.get_by_role("heading", name="Kalender", exact=True)).to_be_visible()
    assert_fits_width(page)
    page.get_by_label(f"{today:%d.%m.%Y}: 1 belegt").click()
    expect(page.get_by_text("Kim Beispiel")).to_be_visible()

    page.get_by_role("link", name="Wochenansicht").click()
    expect(
        page.get_by_text("Klettergurt mit langer Bezeichnung · Kim Beispiel").first
    ).to_be_visible()
    assert_fits_width(page)


@pytest.mark.browser_context_args(viewport={"width": 1366, "height": 768})
def test_ten_bookings_are_visible_on_a_laptop(page: Page, site: str, lend: Lend) -> None:
    """Je Vorgang eine Zeile, Überfällige zuerst; nichts verstößt gegen die CSP."""
    refused: list[str] = []

    def note(message: ConsoleMessage) -> None:
        if "Content Security Policy" in message.text:
            refused.append(message.text)

    page.on("console", note)
    lender = sign_in(page, site, Role.LENDER)
    parts = [ready_part(f"TST-L{number}") for number in range(14)]
    lend(lender, "Uli Überfällig", parts[:2], -6, -3)
    for number in range(2, 12):
        lend(lender, f"Person {number}", [parts[number]], -1, number)
    person = services.create_borrower("Lou Beispiel")
    today = timezone.localdate()
    services.reserve(person, parts[12:], today, today + 3 * DAY, actor=lender)

    page.goto(f"{site}/verleih/")

    rows = page.locator(".trips .trip")
    expect(rows).to_have_count(12)
    expect(rows.first).to_contain_text("überfällig seit 3 Tagen")
    for index in range(10):
        expect(rows.nth(index)).to_be_in_viewport(ratio=1)
    assert_fits_width(page)
    assert refused == []
    page.evaluate("document.body.setAttribute('style', 'color: red')")  # Gegenprobe
    page.wait_for_timeout(100)
    assert len(refused) == 1


def edges(bar: Locator) -> tuple[float, float]:
    box = bar.bounding_box()
    assert box is not None
    return box["x"], box["x"] + box["width"]


@pytest.mark.browser_context_args(viewport={"width": 1366, "height": 768})
def test_overdue_bar_reaches_over_the_line_of_today(page: Page, site: str, lend: Lend) -> None:
    lender = sign_in(page, site, Role.LENDER)
    lend(lender, "Uli Beispiel", [ready_part("TST-B1")], -5, -2)
    lend(lender, "Kim Beispiel", [ready_part("TST-B2")], -5, 5)

    page.goto(f"{site}/verleih/")

    late, agreed = (row(page, "Uli Beispiel").locator(f".bar-{kind}") for kind in ("late", "lent"))
    running = row(page, "Kim Beispiel").locator(".bar-lent")
    lane = running.locator("xpath=..").bounding_box()
    assert lane is not None
    day = lane["width"] / 35
    left, right = edges(running)
    now = left + 5.5 * day
    assert right - left == pytest.approx(11 * day, abs=2)
    assert edges(late) == pytest.approx((left, now + day / 2), abs=2)
    assert edges(agreed) == pytest.approx((left, left + 4 * day), abs=2)
    # Muster und Heute-Linie sind wirklich da, nicht nur ihre Verweise.
    assert late.evaluate("bar => getComputedStyle(bar).fill").startswith('url("#axis-hatch")')
    line = page.locator("#axis-now line")
    expect(line).to_have_count(1)
    assert line.evaluate("line => getComputedStyle(line).strokeWidth") == "2px"


# Freier Platz in px: Knöpfe in ihrer Spalte, Zeitraum neben dem Balken, Daten unter der Woche.
SPARE = """() => {
  const text = element => {
    const range = document.createRange();
    range.selectNodeContents(element);
    return range.getBoundingClientRect().width;
  };
  const width = element => element.getBoundingClientRect().width;
  const all = (selector, spare) => Math.min(...[...document.querySelectorAll(selector)].map(spare));
  return {
    buttons: all(".trip-actions", box => {
      const gap = parseFloat(getComputedStyle(box).columnGap);
      return width(box) + gap - [...box.children].reduce((sum, item) => sum + width(item) + gap, 0);
    }),
    period: all(".phase p", box => width(box) - text(box)),
    weeks: all(".axis-days", box => width(box) - text(box)),
  };
}"""


def test_rows_leave_room_for_other_font_rendering(page: Page, site: str, lend: Lend) -> None:
    """Je nach Schriftglättung ist derselbe Text einige Pixel breiter, wie zuerst in der CI."""
    lender = sign_in(page, site, Role.LENDER)
    today = timezone.localdate()
    booking = lend(lender, "Kim Beispiel", [ready_part(f"TST-F{n}") for n in range(11)], -5, 2)
    extend(list(booking.loans.all())[1:], today + 6 * DAY, actor=lender, reason="phone")

    for width in (1220, 1280, 1366, 1920):
        page.set_viewport_size({"width": width, "height": 768})
        page.goto(f"{site}/verleih/")
        page.evaluate("document.fonts.ready")
        expect(row(page, "Kim Beispiel")).to_contain_text("10 Teile")

        spare = page.evaluate(SPARE)

        assert min(spare.values()) >= 8, (width, spare)


@pytest.mark.browser_context_args(viewport={"width": 1366, "height": 768})
def test_calendar_and_links_move_the_axis(page: Page, site: str, lend: Lend) -> None:
    lender = sign_in(page, site, Role.LENDER)
    lend(lender, "Kim Beispiel", [ready_part("TST-S1")], 0, 3)
    today = timezone.localdate()
    page.goto(f"{site}/verleih/")
    bar = row(page, "Kim Beispiel").locator(".bar-lent")
    expect(bar).to_have_count(1)

    page.get_by_text("Tag wählen").click()
    page.get_by_role("link", name="Nächster Monat").click()
    page.get_by_role("link", name="Nächster Monat").click()
    later = (today.replace(day=1) + 70 * DAY).replace(day=15)  # übernächster Monat
    page.get_by_role("link", name=re.compile(f", {later:%d.%m.%Y}$")).click()

    expect(page.get_by_text(f"KW {later.isocalendar().week}", exact=True)).to_be_visible()
    expect(bar).to_have_count(0)
    expect(page.locator(".month")).not_to_have_attribute("open", re.compile(".*"))

    row(page, "Kim Beispiel").get_by_role("link", name=f"ab {today:%d.%m.%Y}").click()
    expect(bar).to_have_count(1)

    page.get_by_role("link", name="Zwei Wochen zurück").click()
    page.get_by_role("link", name="Heute", exact=True).click()
    expect(page).to_have_url(f"{site}/verleih/")


def test_return_and_extension_start_in_the_row(device_page: Page, site: str, lend: Lend) -> None:
    """Auf jedem Gerät dieselben Knöpfe; am Handy ohne Balken."""
    page = device_page
    lender = sign_in(page, site, Role.LENDER)
    lend(lender, "Kim Beispiel", [ready_part("TST-R1"), ready_part("TST-R2")], -1, 2)
    person = services.create_borrower("Noa Probe", address="Teststraße 2", email="n@example.org")
    today = timezone.localdate()
    services.reserve(person, [ready_part("TST-R3")], today, today + DAY, actor=lender)
    page.goto(f"{site}/verleih/")

    size = page.viewport_size
    assert size is not None
    lanes = page.locator(".trips .lane")
    if size["width"] < 600:
        expect(lanes.first).to_be_hidden()
        expect(page.get_by_text("Tag wählen")).to_be_hidden()
    else:
        expect(lanes.first).to_be_visible()
    expect(row(page, "Kim Beispiel")).to_contain_text(f"– {today + 2 * DAY:%d.%m.%Y}")
    expect(row(page, "Kim Beispiel")).to_contain_text("unterwegs")

    page.get_by_role("link", name="Ausgeben an Noa Probe").click()
    expect(page.get_by_text("TST-R3").or_(page.get_by_text("Noa Probe")).first).to_be_visible()
    page.go_back()
    page.get_by_role("link", name="Zurücknehmen von Kim Beispiel").click()
    expect(page).to_have_url(re.compile(r"/rueckgabe/$"))
    page.go_back()
    page.get_by_role("link", name="Verlängern für Kim Beispiel").click()
    page.get_by_text("telefonisch").click()
    page.get_by_role("button", name="Verlängern").click()
    expect(page.get_by_text("Verlängert: 2 Teile")).to_be_visible()

    page.goto(f"{site}/verleih/")
    expect(row(page, "Kim Beispiel").get_by_role("link", name="Zurücknehmen")).to_be_visible()
    expect(page.get_by_role("link", name="Verlängern für Kim Beispiel")).to_have_count(0)
    assert_fits_width(page)


@pytest.mark.browser_context_args(viewport=TABLET, has_touch=True)
def test_row_stays_flat_on_a_touch_screen(page: Page, site: str, lend: Lend) -> None:
    lender = sign_in(page, site, Role.LENDER)
    lend(lender, "Kim Beispiel", [ready_part("TST-T2")], -5, -2)

    page.goto(f"{site}/verleih/")

    box = page.locator(".trips .trip").bounding_box()
    assert box is not None and box["height"] < 50
    button = page.get_by_role("link", name="Zurücknehmen von Kim Beispiel").bounding_box()
    assert button is not None and button["height"] >= 40


@pytest.mark.browser_context_args(viewport=TABLET, has_touch=True)
def test_list_at_the_counter_device(page: Page, site: str, lend: Lend) -> None:
    """Am Theke-Gerät ohne Menü und mit großer Schrift: Knöpfe passen, Balken stehen darunter."""
    lender = sign_in(page, site, Role.LENDER)
    use_theke_device(page, site)
    lend(lender, "Kim Beispiel", [ready_part("TST-T1")], -5, -2)

    page.goto(f"{site}/verleih/")

    booking = row(page, "Kim Beispiel")
    actions = [
        booking.get_by_role("link", name=name).bounding_box()
        for name in ("Verlängern", "Zurücknehmen")
    ]
    bar = booking.locator(".bar-late").bounding_box()
    assert actions[0] is not None and actions[1] is not None and bar is not None
    assert actions[0]["y"] == actions[1]["y"]
    assert min(box["height"] for box in actions if box) >= 44
    assert bar["y"] >= actions[0]["y"] + actions[0]["height"]
    # Die Knöpfe der Zeitachse verdecken die Wochen nicht.
    today, week = page.get_by_role("link", name="Heute", exact=True), page.locator(".axis-head")
    head = today.bounding_box(), week.bounding_box()
    assert head[0] is not None and head[1] is not None
    assert head[0]["y"] + head[0]["height"] <= head[1]["y"]
    assert_fits_width(page)
