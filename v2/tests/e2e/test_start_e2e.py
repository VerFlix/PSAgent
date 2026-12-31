"""Ende-zu-Ende: Startseite je Rolle (#237) am Handy und am Laptop."""

from collections.abc import Callable
from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import ConsoleMessage, Page, expect

from accounts.models import Role, User
from inspections import services as inspections
from inspections.models import Outcome
from inventory.models import EventKind
from inventory.services import create_product, record_event
from lending import services as lending
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_lending_e2e import ready_part
from tests.e2e.test_overview_e2e import lend  # noqa: F401 (Fixture)
from tests.helpers import adopt_inspection, make_inspector

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

DAY = timedelta(days=1)
LAPTOP = {"width": 1366, "height": 768}
PHONE = {"width": 390, "height": 844}


@pytest.fixture
def errors(page: Page) -> list[str]:
    """Fehler der Browser-Konsole; auch von der CSP blockierte Stile und Skripte stehen dort."""
    found: list[str] = []

    def note(message: ConsoleMessage) -> None:
        if message.type == "error" and not message.location["url"].endswith("/favicon.ico"):
            found.append(message.text)

    page.on("console", note)
    return found


def fill(lend: Callable[..., object], user: User) -> None:  # noqa: F811
    """Je Art eine Aufgabe, so viele es gibt: der Testfall aus #237."""
    today = timezone.localdate()
    lend(user, "Sascha Muster", [ready_part("TST-1")], -20, -13)
    lend(user, "Fritzi Muster", [ready_part("TST-2")], -3, 0)
    parts = [ready_part(f"TST-{number}") for number in (3, 4)]
    lou = lending.create_borrower("Lou Beispiel")
    lending.reserve(lou, parts, today, today + 4 * DAY, actor=user)

    due = create_product({"designation": "Kletterhelm", "ei": "TST-5"})
    adopt_inspection([due], next_due=today - DAY)
    create_product({"designation": "Bandschlinge", "ei": "TST-6"})
    record_event(ready_part("TST-7"), EventKind.LOCKED, actor=None, comment="Naht offen")

    round_ = inspections.start_round(actor=user)
    inspections.record_result(
        round_, ready_part("TST-8"), Outcome.PASSED, actor=user, next_due=today + 365 * DAY
    )
    inspections.close_round(round_, actor=user)
    inspections.collect_all([ready_part("TST-9")], actor=user)


def expert(page: Page, site: str) -> User:
    user = sign_in(page, site, Role.PPE_EXPERT)
    today = timezone.localdate()
    user.qualifications.create(
        valid_from=today - 30 * DAY, valid_until=today + 700 * DAY, evidence="Lehrgang (Testdaten)"
    )
    return user


def test_all_tasks_are_visible_on_a_laptop_without_scrolling(
    page: Page,
    site: str,
    lend: Callable[..., object],  # noqa: F811
    errors: list[str],
) -> None:
    page.set_viewport_size(LAPTOP)  # type: ignore[arg-type]
    fill(lend, expert(page, site))

    page.goto(f"{site}/")
    page.wait_for_load_state()

    tasks = page.locator(".tasks > li")
    expect(tasks).to_have_count(8)
    for index in range(8):
        expect(tasks.nth(index)).to_be_in_viewport(ratio=1)
    expect(tasks.first).to_contain_text("Sascha Muster: Rückgabe seit 13 Tagen überfällig")
    # Die Prüfungen stehen rechts daneben, nicht darunter.
    left, right = (
        page.locator(".task-card").bounding_box(),
        page.locator(".due-card").bounding_box(),
    )
    assert left and right and left["y"] == right["y"] and right["x"] > left["x"] + left["width"]
    assert_fits_width(page)
    assert errors == []


def test_start_page_on_the_phone(
    page: Page,
    site: str,
    lend: Callable[..., object],  # noqa: F811
    errors: list[str],
) -> None:
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    fill(lend, expert(page, site))

    page.goto(f"{site}/")
    page.wait_for_load_state()

    assert_fits_width(page)
    for button in page.locator(".tasks .button").all():
        box = button.bounding_box()
        assert box and box["height"] >= 40 and box["x"] >= 0 and box["x"] + box["width"] <= 390
    pickup = page.get_by_role("row").filter(has=page.get_by_text("Abholung", exact=True))
    expect(pickup.get_by_role("link", name="Lou Beispiel")).to_be_visible()
    assert errors == []

    page.get_by_role("link", name="Signieren").click()
    expect(page.get_by_text("Abgeschlossen, noch nicht signiert")).to_be_visible()
    assert_fits_width(page)


def test_single_part_goes_into_the_round_from_the_start_page(page: Page, site: str) -> None:
    expert(page, site)
    create_product({"designation": "Bandschlinge", "ei": "TST-6"})
    page.goto(f"{site}/")

    page.get_by_role("button", name="In Runde legen").click()

    expect(page.get_by_text("TST-6").first).to_be_visible()
    page.goto(f"{site}/")
    expect(page.locator(".tasks")).to_contain_text("0 von 1 Teil mit Ergebnis")


@pytest.mark.parametrize("size", [LAPTOP, PHONE], ids=["Laptop", "Handy"])
def test_viewer_sees_the_two_weeks_without_names(
    page: Page,
    site: str,
    lend: Callable[..., object],  # noqa: F811
    size: dict[str, int],
    errors: list[str],
) -> None:
    page.set_viewport_size(size)  # type: ignore[arg-type]
    lend(make_inspector(role=Role.LENDER), "Kim Beispiel", [ready_part("TST-1")], 0, 0)
    sign_in(page, site, Role.VIEWER)

    page.goto(f"{site}/")

    back = page.get_by_role("row").filter(has=page.get_by_text("Rückgabe", exact=True))
    expect(back.get_by_text("1 Teil", exact=True)).to_be_visible()
    expect(page.get_by_text("Kim Beispiel")).to_have_count(0)
    expect(page.get_by_text("Jetzt dran")).to_have_count(0)
    assert_fits_width(page)
    assert errors == []
