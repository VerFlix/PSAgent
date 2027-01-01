"""Ende-zu-Ende: „Unsicher“ bei Ausgabe und Rückgabe an der Theke, dann „Zu entscheiden“ (#234)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from django.test import override_settings
from playwright.sync_api import Locator, Page, expect

from accounts.models import Role
from inventory.lock_reasons import FixedReason, lock_text
from inventory.models import DamagePhoto, EventKind, PartEvent
from inventory.services import record_event
from lending.models import Loan, LoanStatus
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_damage_photos_e2e import add
from tests.e2e.test_round_e2e import qualify
from tests.e2e.test_theke_e2e import (
    TABLET,
    choose_period,
    finish_signature,
    follow,
    known_borrower,
    ready_part,
    use_theke_device,
)
from tests.e2e.test_theke_photos_e2e import line
from tests.e2e.test_theke_return_e2e import finish_return, lent_since
from tests.helpers import make_photo

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]
SENTENCE = "Was ist unklar?"


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


@pytest.fixture
def picture(tmp_path: Path) -> Path:
    path = tmp_path / "rot.jpg"
    path.write_bytes(make_photo("red", (900, 1200)))
    return path


def test_return_locks_only_the_chosen_part(page: Page, site: str, picture: Path) -> None:
    page.set_viewport_size(TABLET)
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    helmet, belt = lent_since(2, 0, ("DAV-HL-H-31", "Kletterhelm"), ("DAV-HL-G-1", "Gurt"))

    page.goto(f"{site}/theke/rueckgabe/{helmet.booking_id}/")
    expect(page.get_by_label(SENTENCE)).to_have_count(2)
    expect(page.locator(".unsure:visible, .photo-box:visible")).to_have_count(0)
    page.get_by_role("button", name="Alle zurück").click()
    page.wait_for_load_state("load")
    page.get_by_label("Unsicher bei DAV-HL-H-31").check()
    expect(page.locator(".unsure:visible")).to_have_count(1)
    add(line(page, "DAV-HL-H-31"), picture)
    expect(page.get_by_text("Foto dazu")).to_have_count(2)  # auch nach dem Hochladen
    assert_fits_width(page)
    finish_return(page)  # ohne Satz: Rückfrage, nichts ist verloren
    expect(page.get_by_text("Bitte bei „Unsicher“ in einem Satz schreiben")).to_be_visible()

    page.locator(".unsure:visible").get_by_label(SENTENCE).fill("Schale klingt dumpf")
    page.get_by_role("button", name="Zurücknehmen").click()

    expect(page.get_by_text("Zurückgenommen: 2 Teile, davon 1 gesperrt.")).to_be_visible()
    lock = PartEvent.objects.get(kind=EventKind.LOCKED)
    assert (lock.part, lock.comment) == (
        helmet.part,
        "unsicher, bitte ansehen: Schale klingt dumpf",
    )
    assert DamagePhoto.objects.get().event == lock and not belt.part.is_locked()
    assert {loan.status for loan in Loan.objects.all()} == {LoanStatus.RETURNED}


def test_checkout_goes_on_without_the_part(page: Page, site: str, picture: Path) -> None:
    page.set_viewport_size(TABLET)
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    helmet, other = ready_part("DAV-HL-H-31", "Helm"), ready_part("DAV-HL-H-32", "Helm")
    known_borrower()
    page.goto(f"{site}/theke/")
    page.get_by_role("button", name="Ausgabe").click()
    choose_period(page, "1 Woche")
    for count in (1, 2):
        page.get_by_role("button", name="Helm eins mehr").click()
        expect(page.locator(".line")).to_have_count(count)
    follow(page, "Weiter: Entleiher")
    page.get_by_label("Name suchen (ab 3 Zeichen) oder Mitgliedsausweis scannen").fill("Kim")
    page.get_by_role("button", name="Kim Beispiel").click()
    page.get_by_role("button", name="unverändert (nachgefragt)").click()
    follow(page, "Weiter: Unterschrift")
    assert_fits_width(page)

    follow(page, "Unsicher bei DAV-HL-H-31")
    add(page, picture)
    page.get_by_label(SENTENCE).fill("Riemen ausgefranst?")
    assert_fits_width(page)
    page.get_by_role("button", name="Sperren und ohne dieses Teil weiter").click()
    page.wait_for_url("**/theke/ausgabe/unterschrift/")
    expect(page.locator(".line")).to_have_count(1)
    finish_signature(page)

    expect(page.get_by_text("Ausgegeben: 1 Teil")).to_be_visible()
    assert helmet.is_locked() and Loan.objects.get().part == other


@pytest.mark.parametrize("device_page", ["Handy"], indirect=True)
def test_return_fits_on_a_phone(device_page: Page, site: str) -> None:
    sign_in(device_page, site, Role.LENDER)
    (loan,) = lent_since(2, 0, ("DAV-HL-H-31", "Klettersteigsetausführung" * 3))
    device_page.goto(f"{site}/theke/rueckgabe/{loan.booking_id}/")
    device_page.get_by_label("Unsicher bei DAV-HL-H-31").check()
    assert_fits_width(device_page)


@pytest.mark.parametrize("device_page", ["Desktop", "Handy", "Tablet"], indirect=True)
def test_expert_decides(device_page: Page, site: str) -> None:
    page = device_page
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    parts = [ready_part(f"DAV-HL-H-{number}", f"Helm {number}") for number in (1, 2, 3)]
    for part in parts:
        text = lock_text(FixedReason.UNSURE, "Riemen ausgefranst?")
        record_event(part, EventKind.LOCKED, actor=expert, comment=text)
    page.goto(f"{site}/teile/zu-entscheiden/")
    assert_fits_width(page)

    def card(number: int) -> Locator:
        return page.get_by_role("region", name=f"Helm {number}")

    card(1).get_by_label("Kommentar").fill("Riemen ist in Ordnung")
    card(1).get_by_role("button", name="Entsperren").click()
    expect(page.get_by_text("Helm 1 entsperrt.")).to_be_visible()
    card(2).get_by_role("button", name="Zur Prüfung vormerken").click()
    expect(card(2).get_by_text("liegt in der Prüfungsrunde")).to_be_visible()
    card(3).get_by_label("Kommentar").fill("Riemen gerissen")
    card(3).get_by_text("Aussondern", exact=True).first.click()
    card(3).get_by_label("Endgültig aussondern").check()
    assert_fits_width(page)
    card(3).get_by_role("button", name="Aussondern").click()
    expect(page.get_by_text("Helm 3 ausgesondert.")).to_be_visible()

    assert [part.status() for part in parts] == ["released", "locked", "retired"]
    expect(page.get_by_role("main").get_by_role("region")).to_have_count(1)
