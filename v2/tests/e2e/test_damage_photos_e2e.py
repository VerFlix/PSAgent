"""Ende-zu-Ende: Foto vom Schaden beim Sperren (#220), an der Theke und auf der Teileseite.

Künstliche Farbflächen als Fotos. Statt der Kamera bekommt das Feld eine Datei; so arbeitet auch
die Kamera-App am Handy.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import Locator, Page, expect

from accounts.models import Role
from inspections import services as inspections
from inventory import damage_photos
from inventory.models import DamagePhoto, DamagePhotoDraft, EventKind, Part
from inventory.services import record_event
from lending.models import Loan, LoanStatus
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_photos_e2e import assert_loaded
from tests.e2e.test_round_e2e import qualify
from tests.e2e.test_theke_e2e import TABLET, ready_part, use_theke_device
from tests.e2e.test_theke_photos_e2e import line, model_photo
from tests.e2e.test_theke_return_e2e import finish_return, lent_since
from tests.helpers import make_photo

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

SMALL_SCREENS = pytest.mark.parametrize("device_page", ["Handy", "Tablet"], indirect=True)


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


@pytest.fixture
def pictures(tmp_path: Path) -> list[Path]:
    files = []
    for color in ("red", "blue"):
        files.append(tmp_path / f"{color}.jpg")
        files[-1].write_bytes(make_photo(color, (900, 1200)))
    return files


def add(place: Locator | Page, picture: Path) -> None:
    """„Foto auswählen“ und warten, bis das Vorschaubild da ist."""
    box = place.locator(".photo-box")
    thumbs = box.get_by_role("button", name="groß ansehen")
    before = thumbs.count()
    box.get_by_label("Foto auswählen").set_input_files(picture)
    expect(thumbs).to_have_count(before + 1)
    assert_loaded(thumbs.last.get_by_role("img"))


def look_closely(page: Page) -> None:
    """Vorschaubild antippen, groß ansehen, schließen."""
    page.locator(".photo-box").get_by_role("button", name="groß ansehen").first.click()
    dialog = page.get_by_role("dialog", name="Foto 1")
    assert_loaded(dialog.get_by_role("img"))
    assert_fits_width(page)
    dialog.get_by_role("button", name="Schließen").click()
    expect(dialog).to_have_count(0)


def choose_part(page: Page, site: str, ei: str) -> None:
    page.goto(f"{site}/theke/schaden/")
    page.locator("#ei-eingabe").fill(ei)
    page.get_by_role("button", name="Teil wählen").click()
    expect(page.get_by_text("Ist es dieses Teil?")).to_be_visible()


def assert_on_part_page(page: Page, site: str, part: Part, count: int) -> None:
    page.goto(f"{site}/teile/{part.pk}/")
    photos = page.locator("#zeitleiste").get_by_role("link", name="Schadensfoto zu")
    expect(photos).to_have_count(count)
    photos.first.scroll_into_view_if_needed()
    assert_loaded(photos.first.get_by_role("img"))
    assert_fits_width(page)


@SMALL_SCREENS
def test_report_damage_with_photo(device_page: Page, site: str, pictures: list[Path]) -> None:
    page = device_page
    sign_in(page, site, Role.LENDER)
    helmet = ready_part("DAV-HL-H-31", "Kletterhelm")
    photo = model_photo(helmet)
    choose_part(page, site, "DAV-HL-H-31")
    shown = page.get_by_role("img", name="Foto von Kletterhelm")
    expect(shown).to_have_attribute("src", reverse("inventory:photo_large", args=[photo.pk]))
    assert_loaded(shown)
    assert_fits_width(page)

    too_wide = page.locator(".reason").evaluate_all(
        "all => all.filter(e => e.scrollWidth > e.clientWidth).map(e => e.textContent.trim())"
    )
    assert too_wide == [], "Der Text ragt aus der Kachel."
    page.get_by_label("Sichtbarer Schaden").check()
    page.get_by_label("Was ist beschädigt?").fill("Riss an der Schale")
    red, blue = pictures
    add(page, red)
    look_closely(page)
    add(page, blue)
    assert_fits_width(page)
    page.get_by_role("button", name="Entfernen: Foto 2").click()
    expect(page.locator(".photo-box").get_by_role("button", name="groß ansehen")).to_have_count(1)
    expect(page.get_by_label("Was ist beschädigt?")).to_have_value("Riss an der Schale")
    page.get_by_role("button", name="Sperren").click()

    expect(page.get_by_text("Gesperrt: Kletterhelm DAV-HL-H-31.")).to_be_visible()
    assert helmet.is_locked()
    assert_on_part_page(page, site, helmet, 1)
    page.get_by_role("link", name="Schadensfoto zu").click()
    expect(page.get_by_role("heading", name="Schadensfoto: Kletterhelm")).to_be_visible()
    assert_loaded(page.get_by_role("img", name="Schadensfoto zu"))
    expect(page.get_by_text("Riss an der Schale")).to_be_visible()
    assert_fits_width(page)


def test_broken_picture_does_not_stop_the_lock(page: Page, site: str, tmp_path: Path) -> None:
    page.set_viewport_size(TABLET)
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    helmet = ready_part("DAV-HL-H-31", "Kletterhelm")
    broken = tmp_path / "kaputt.jpg"
    broken.write_bytes(b"kein Bild")
    choose_part(page, site, "DAV-HL-H-31")
    page.get_by_label("Sichtbarer Schaden").check()
    page.get_by_label("Was ist beschädigt?").fill("Riss an der Schale")

    page.get_by_label("Foto auswählen").set_input_files(broken)
    expect(page.get_by_role("alert").get_by_text("kaputt.jpg ist kein Foto")).to_be_visible()
    page.get_by_role("button", name="Sperren").click()

    expect(page.get_by_text("Gesperrt: Kletterhelm DAV-HL-H-31.")).to_be_visible()
    expect(page.get_by_text("Abgemeldet.")).to_be_visible()
    assert helmet.is_locked() and not DamagePhoto.objects.exists()


def test_return_with_a_photo_for_each_damaged_part(
    page: Page, site: str, pictures: list[Path]
) -> None:
    """Der Kasten erscheint mit dem Häkchen „Schaden“; das Foto bleibt beim richtigen Teil."""
    page.set_viewport_size(TABLET)
    sign_in(page, site, Role.LENDER)
    loans = lent_since(
        2, 0, ("DAV-HL-H-31", "Kletterhelm"), ("DAV-HL-G-1", "Gurt"), ("DAV-HL-S-21", "Seil 50 m")
    )
    helmet, belt, rope = loans
    page.goto(f"{site}/theke/rueckgabe/{helmet.booking_id}/")
    expect(page.locator(".photo-box:visible")).to_have_count(0)

    for ei, picture in zip(("DAV-HL-H-31", "DAV-HL-G-1"), pictures, strict=True):
        page.get_by_label(f"Schaden an {ei}").check()
        add(line(page, ei), picture)
    expect(page.locator(".photo-box:visible")).to_have_count(2)
    assert_fits_width(page)
    page.get_by_role("button", name="Alle zurück").click()  # lädt die Seite neu, Fotos bleiben
    page.wait_for_load_state("load")
    expect(page.locator(".photo-box:visible").get_by_role("button", name="groß")).to_have_count(2)
    page.get_by_label("Schaden an DAV-HL-G-1").uncheck()
    expect(page.locator(".photo-box:visible")).to_have_count(1)
    page.get_by_label("Sturz belastet").check()
    finish_return(page)

    expect(page.get_by_text("Zurückgenommen: 3 Teile, davon 1 gesperrt.")).to_be_visible()
    assert {Loan.objects.get(pk=loan.pk).status for loan in loans} == {LoanStatus.RETURNED}
    assert helmet.part.is_locked() and not belt.part.is_locked() and not rope.part.is_locked()
    assert DamagePhoto.objects.get().event.part == helmet.part
    assert not DamagePhotoDraft.objects.exists()
    assert_on_part_page(page, site, helmet.part, 1)


@pytest.mark.parametrize("device_page", ["Handy"], indirect=True)
def test_return_fits_on_a_phone(device_page: Page, site: str, pictures: list[Path]) -> None:
    sign_in(device_page, site, Role.LENDER)
    (loan,) = lent_since(2, 0, ("DAV-HL-H-31", "Klettersteigsetausführung" * 3))
    device_page.goto(f"{site}/theke/rueckgabe/{loan.booking_id}/")
    device_page.get_by_label("Schaden an DAV-HL-H-31").check()
    add(line(device_page, "DAV-HL-H-31"), pictures[0])
    assert_fits_width(device_page)


def test_lock_with_photo_on_the_part_page(
    device_page: Page, site: str, pictures: list[Path]
) -> None:
    page = device_page
    sign_in(page, site, Role.TRAINER)
    belt = ready_part("DAV-HL-G-1", "Klettergurt")
    page.goto(f"{site}/teile/{belt.pk}/")
    assert_fits_width(page)
    add(page, pictures[0])
    assert_fits_width(page)
    look_closely(page)
    page.get_by_label("Grund der Sperre").fill("Naht aufgescheuert")
    page.get_by_role("button", name="Sperren").click()

    expect(page.get_by_text("Klettergurt gesperrt.")).to_be_visible()
    assert belt.is_locked()
    assert_on_part_page(page, site, belt, 1)


def test_enter_locks_instead_of_removing_the_photo(
    page: Page, site: str, pictures: list[Path]
) -> None:
    """#287: Enter löste sonst den ersten Knopf im Formular aus, und der hieß „Entfernen“."""
    sign_in(page, site, Role.TRAINER)
    belt = ready_part("DAV-HL-G-1", "Klettergurt")
    page.goto(f"{site}/teile/{belt.pk}/")
    add(page, pictures[0])

    page.get_by_label("Grund der Sperre").fill("Naht aufgescheuert")
    page.keyboard.press("Enter")

    expect(page.get_by_text("Klettergurt gesperrt.")).to_be_visible()
    assert_on_part_page(page, site, belt, 1)


@SMALL_SCREENS
def test_inspection_mode_shows_the_photo(device_page: Page, site: str) -> None:
    """Beim Hinweis „ist gesperrt seit …“ steht das Foto vom Schaden."""
    page = device_page
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    belt = ready_part("DAV-HL-G-1", "Klettergurt")
    damage_photos.add_draft(belt, make_photo("red"), "f.jpg", actor=expert)
    record_event(belt, EventKind.LOCKED, actor=expert, comment="Naht aufgescheuert")
    assert damage_photos.attach(belt, actor=expert) == ""
    inspections.collect(inspections.start_round(actor=expert), belt, actor=expert)

    page.goto(f"{site}/pruefung/runde/")

    expect(page.get_by_text("ist gesperrt seit")).to_be_visible()
    lock = page.locator(".round-lock")
    assert_loaded(lock.get_by_role("link", name="Schadensfoto zu Klettergurt").get_by_role("img"))
    assert_fits_width(page)
