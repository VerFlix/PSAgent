"""Ende-zu-Ende: Prüfpunkte je Materialart pflegen und im Prüfmodus beantworten (#235).

Nur künstliche Punkte.
"""

import pytest
from playwright.sync_api import Locator, Page, expect

from accounts.models import Role
from inspections import checkpoints
from inspections.models import CheckPointList, InspectionResult, Outcome
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_round_e2e import qualify, start_with, title

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_expert_maintains_points_in_versions(page: Page, site: str) -> None:
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    page.goto(f"{site}/verwaltung/")
    page.get_by_role("link", name="Prüfpunkte").click()
    page.get_by_role("link", name="Klettergurt (G)").click()
    points = page.get_by_label("Ein Punkt je Zeile")
    save = page.get_by_role("button", name="Als neue Fassung speichern")

    points.fill("Testpunkt Nähte\nTestpunkt Schnallen")
    save.click()

    expect(page.get_by_text("Prüfpunkte Klettergurt, Fassung 1 gespeichert.")).to_be_visible()
    page.get_by_role("link", name="Klettergurt (G)").click()
    points.fill("Testpunkt Nähte")
    save.click()
    page.get_by_role("link", name="Klettergurt (G)").click()
    expect(page.get_by_text("Fassung 1 vom")).to_be_visible()
    assert [entry.points for entry in CheckPointList.objects.order_by("number")] == [
        ["Testpunkt Nähte", "Testpunkt Schnallen"],
        ["Testpunkt Nähte"],
    ]


def test_pages_fit_every_device(device_page: Page, site: str) -> None:
    qualify(sign_in(device_page, site, Role.PPE_EXPERT))

    for path in ("pruefpunkte/", "pruefpunkte/art/KS/"):
        device_page.goto(f"{site}/pruefung/{path}")
        expect(device_page.get_by_role("heading", level=1)).to_contain_text("Prüfpunkte")
        assert_fits_width(device_page)


# --- Prüfmodus ---

FIRST, SECOND = "DAV-HL-G-12", "DAV-HL-G-32"


def point(page: Page, name: str) -> Locator:
    return page.get_by_role("group", name=name)


def start_with_points(page: Page, site: str) -> None:
    target = checkpoints.for_kind("G")
    assert target is not None
    checkpoints.save(target, ["Testpunkt Nähte", "Testpunkt Schnallen"], based_on=0, actor=None)
    start_with(page, site, FIRST, SECOND)


def test_all_in_order_with_one_tap_then_one_change(device_page: Page, site: str) -> None:
    page = device_page
    start_with_points(page, site)
    assert_fits_width(page)

    page.get_by_role("button", name="Alle in Ordnung").click()
    expect(
        page.get_by_role("group", name="Ergebnis für").get_by_role("radio").first
    ).to_be_focused()
    expect(outcome(page)).not_to_be_checked()  # das Gesamtergebnis wählt der Mensch
    point(page, "Testpunkt Schnallen").get_by_role("radio", name="auffällig").check()
    comment = point(page, "Testpunkt Schnallen").get_by_label("Kommentar zum Prüfpunkt")
    outcome(page).check()
    page.get_by_role("button", name="Speichern und weiter").click()
    expect(title(page)).to_contain_text(FIRST)  # ohne Kommentar hält der Browser an
    comment.fill("Faden steht ab")
    assert_fits_width(page)
    page.get_by_role("button", name="Speichern und weiter").click()

    expect(title(page)).to_contain_text(SECOND)
    result = InspectionResult.objects.get()
    assert result.outcome == Outcome.PASSED
    assert [(c.state, c.comment) for c in result.checks.all()] == [
        ("ok", ""),
        ("conspicuous", "Faden steht ab"),
    ]


def outcome(page: Page) -> Locator:
    group = page.get_by_role("group", name="Ergebnis für")
    return group.get_by_role("radio", name="in Ordnung")


def test_all_in_order_keeps_what_is_already_chosen(page: Page, site: str) -> None:
    start_with_points(page, site)
    marked = point(page, "Testpunkt Nähte").get_by_role("radio", name="nicht anwendbar")
    marked.check()

    page.get_by_role("button", name="Alle in Ordnung").click()

    expect(marked).to_be_checked()
    expect(
        point(page, "Testpunkt Schnallen").get_by_role("radio", name="in Ordnung")
    ).to_be_checked()


def test_keys_still_choose_and_save(page: Page, site: str) -> None:
    start_with_points(page, site)

    page.keyboard.press("1")
    expect(outcome(page)).to_be_checked()
    page.keyboard.press("Enter")  # Punkte fehlen: Der Browser hält an
    expect(title(page)).to_contain_text(FIRST)
    assert not InspectionResult.objects.exists()
    page.get_by_role("button", name="Alle in Ordnung").click()
    page.wait_for_timeout(300)
    page.keyboard.press("Enter")

    expect(title(page)).to_contain_text(SECOND)
    assert InspectionResult.objects.get().checks.count() == 2


def test_scan_keeps_unsaved_answers(page: Page, site: str) -> None:
    """Ein Handscanner im Kommentar eines Punkts öffnet das Teil; Eingaben bleiben."""
    start_with_points(page, site)
    seams = point(page, "Testpunkt Nähte")
    seams.get_by_role("radio", name="auffällig").check()
    comment = seams.get_by_label("Kommentar zum Prüfpunkt")
    comment.fill("Faden steht ab")

    page.keyboard.type(f"{SECOND}\n")
    expect(title(page)).to_contain_text(SECOND)
    expect(seams.get_by_role("radio", name="auffällig")).not_to_be_checked()
    page.wait_for_timeout(600)
    page.keyboard.type(f"{FIRST}\n")

    expect(title(page)).to_contain_text(FIRST)
    expect(seams.get_by_role("radio", name="auffällig")).to_be_checked()
    expect(comment).to_have_value("Faden steht ab")
