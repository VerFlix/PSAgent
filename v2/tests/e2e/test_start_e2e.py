"""Ende-zu-Ende: Startseite je Rolle (#237) am PC, Tablet und Handy."""

import os
import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone
from playwright.sync_api import ConsoleMessage, Page, expect

from accounts.models import Qualification, Role, User
from inspections.models import Outcome
from inspections.services import close_round, record_result, start_round
from inventory.models import EventKind, Part
from inventory.services import create_product, record_event
from lending.services import create_borrower, reserve
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_lending_e2e import ready_part
from tests.e2e.test_overview_e2e import Lend
from tests.e2e.test_overview_e2e import lend as lend  # Fixture
from tests.helpers import adopt_inspection, make_inspector

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

DAY = timedelta(days=1)
LAPTOP = pytest.mark.browser_context_args(viewport={"width": 1366, "height": 768})


def picture(page: Page, name: str) -> None:
    """Bildschirmfoto zum Ansehen, nur wenn ein Ordner genannt ist (nicht in der CI)."""
    if folder := os.environ.get("PSAGENT_START_BILDER"):
        page.screenshot(path=Path(folder) / f"{name}.png", full_page=True)


def due_part(ei: str, offset: int) -> Part:
    part = create_product({"designation": "Schlinge", "ei": ei})
    adopt_inspection([part], next_due=timezone.localdate() + offset * DAY)
    return part


def fill(lend: Lend, inspector: User) -> None:
    """Ein voller Tag: von jeder Aufgabe eine, dazu ein gut belegter Zeitstrahl."""
    today = timezone.localdate()
    helper = make_inspector(role=Role.LENDER, qualified=False)

    def later(name: str, count: int, first: int, last: int) -> None:
        parts = [ready_part(f"TST-{name[:3]}-{number}") for number in range(count)]
        reserve(create_borrower(name), parts, today + first * DAY, today + last * DAY, actor=helper)

    lend(helper, "Sascha Muster", [ready_part("TST-L1"), ready_part("TST-L2")], -20, -13)
    lend(helper, "Fritzi Muster", [ready_part("TST-L3", "Seil 60 m")], -5, 0)
    later("Lou Beispiel", 3, 0, 4)
    later("Ilo Exempel", 4, 2, 6)
    later("Bea Testmann", 1, 2, 3)
    later("Uli Probe", 2, 2, 5)
    later("Noa Beispiel mit langem Namen", 2, 2, 5)
    for number, offset in enumerate([-40, -3, -1, 0, 1, 3, 3, 3, 9, 12, 20, 21, 27]):
        due_part(f"TST-F{number}", offset)
    for number in range(2):
        locked = ready_part(f"TST-G{number}", "Karabiner")
        record_event(locked, EventKind.LOCKED, actor=None, comment="Schnapper klemmt")
        create_product({"designation": "Helm", "ei": f"TST-N{number}"})
    round_ = start_round(actor=inspector)
    for number in range(2):
        part = ready_part(f"TST-R{number}")
        record_result(
            round_, part, Outcome.PASSED, actor=inspector, next_due=today + 300 * DAY
        )  # fmt: skip
    close_round(round_, actor=inspector)


@LAPTOP
def test_all_tasks_are_visible_on_a_laptop(page: Page, site: str, lend: Lend) -> None:
    """Volle Liste am PC ohne Scrollen, das Dringendste zuerst; nichts verstößt gegen die CSP."""
    refused: list[str] = []

    def note(message: ConsoleMessage) -> None:
        if "Content Security Policy" in message.text:
            refused.append(message.text)

    page.on("console", note)
    inspector = sign_in(page, site, Role.PPE_EXPERT)
    Qualification.objects.create(
        user=inspector,
        valid_from=timezone.localdate(),
        valid_until=timezone.localdate() + 365 * DAY,
    )
    fill(lend, inspector)

    page.goto(f"{site}/")

    rows = page.locator(".task")
    expect(rows).to_have_count(7)
    assert "überfällig" in rows.first.inner_text()
    for number in range(7):
        expect(rows.nth(number)).to_be_in_viewport(ratio=1)
        expect(rows.nth(number).get_by_role("link")).to_be_in_viewport(ratio=1)
    expect(page.get_by_role("table")).to_be_in_viewport(ratio=1)
    assert_fits_width(page)
    picture(page, "laptop")
    assert refused == []


def test_start_page_fits_on_devices(device_page: Page, site: str, lend: Lend) -> None:
    page = device_page
    fill(lend, make_inspector())
    sign_in(page, site, Role.ADMIN)

    page.goto(f"{site}/")

    expect(page.get_by_role("heading", name="Jetzt dran")).to_be_visible()
    expect(page.get_by_role("heading", name="E-Mail-Versand")).to_be_visible()
    assert_fits_width(page)
    size = page.viewport_size
    assert size is not None
    picture(page, f"admin-{size['width']}")
    # Knöpfe zum Tippen sind groß genug.
    for button in page.locator(".task .button").all():
        box = button.bounding_box()
        assert box is not None and box["height"] >= (44 if size["width"] < 1200 else 36)

    page.locator(".entry", has_text="Lou Beispiel").first.click()
    expect(page.get_by_role("heading", name=re.compile("Ausleihvorgang"))).to_be_visible()


@pytest.mark.browser_context_args(viewport={"width": 390, "height": 844})
def test_viewer_on_a_phone_sees_no_names(page: Page, site: str, lend: Lend) -> None:
    fill(lend, make_inspector())
    sign_in(page, site, Role.VIEWER)

    page.goto(f"{site}/")

    expect(page.get_by_role("link", name=re.compile("Teile heute frei"))).to_be_visible()
    timeline = page.get_by_role("region", name="Diese und nächste Woche")
    expect(timeline).to_be_visible()
    assert_fits_width(page)
    assert "Muster" not in timeline.inner_text() and "Beispiel" not in timeline.inner_text()
    picture(page, "viewer-390")


@LAPTOP
def test_from_the_task_to_the_booking_and_through_the_weeks(
    page: Page, site: str, lend: Lend
) -> None:
    fill(lend, make_inspector())
    sign_in(page, site, Role.LENDER)
    page.goto(f"{site}/")

    crowded = page.locator(".cell-bag details")
    crowded.locator("summary").click()
    expect(crowded.get_by_role("link", name=re.compile("Noa Beispiel"))).to_be_visible()

    page.get_by_role("link", name="Eine Woche weiter").click()
    expect(page).to_have_url(re.compile(r"datum=\d{4}-\d\d-\d\d#zeitstrahl$"))
    expect(page.locator("#zeitstrahl")).to_be_in_viewport()
    page.get_by_role("navigation", name="Zeitstrahl").get_by_role("link", name="Heute").click()
    expect(page.locator(".day.today")).to_have_count(1)

    page.get_by_role("link", name=re.compile("^Zurücknehmen: Fritzi Muster")).click()
    expect(page).to_have_url(re.compile(r"/verleih/.*"))
    expect(page.get_by_text("Fritzi Muster").first).to_be_visible()
