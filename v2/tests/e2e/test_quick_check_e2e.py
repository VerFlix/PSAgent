"""Ende-zu-Ende: geführte Kurzkontrolle (#230). Nur künstliche Punkte und einfarbige Bilder."""

from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import Locator, Page, expect

from accounts.models import Role
from inventory.models import EventKind, Part, PartEvent
from lending.models import Booking, Loan, LoanQuickCheck, LoanStatus
from lending.services import lend
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_theke_e2e import (
    TABLET,
    choose_period,
    follow,
    known_borrower,
    ready_part,
    sign,
    use_theke_device,
)
from tests.helpers import release_check

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def block(page: Page, label: str) -> Locator:
    """Der Kasten einer Art."""
    return page.locator("fieldset.quick-check", has_text=f"Kurzkontrolle {label}")


def answer(box: Locator, point: str, choice: str) -> None:
    box.get_by_role("group", name=point).get_by_label(choice).check()


def test_counter_checkout_with_belts_and_set(page: Page, site: str) -> None:
    """Gurte und Klettersteigset: je Art eine Kontrolle; der beschädigte Gurt bleibt hier."""
    page.set_viewport_size(TABLET)
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    release_check("G", "Testpunkt Nähte", "Testpunkt Schnalle", pictures=True)
    release_check("KS", "Testpunkt Dämpfer")
    good = ready_part("DAV-HL-G-1", "Klettergurt", size="M")
    bad = ready_part("DAV-HL-G-2", "Klettergurt", size="L")
    lanyard = ready_part("DAV-HL-KS-1", "Klettersteigset")
    known_borrower()

    page.goto(f"{site}/theke/")
    page.get_by_role("button", name="Ausgabe").click()
    choose_period(page, "1 Woche")
    page.wait_for_load_state("load")
    for name in ("Klettergurt Größe M hinzufügen", "Klettergurt Größe L hinzufügen"):
        page.get_by_role("button", name=name).click()
    page.get_by_role("button", name="Klettersteigset eins mehr").click()
    expect(page.locator(".line")).to_have_count(3)
    follow(page, "Weiter: Entleiher")
    page.get_by_label("Name suchen (ab 3 Zeichen) oder Mitgliedsausweis scannen").fill("Kim")
    page.get_by_role("button", name="Kim Beispiel").click()
    page.get_by_role("button", name="unverändert (nachgefragt)").click()
    follow(page, "Weiter: Unterschrift")

    expect(page.locator("fieldset.quick-check")).to_have_count(2)
    expect(page.get_by_text("Testpunkt Nähte")).to_have_count(1)
    expect(page.get_by_label("Kurzkontrolle durchgeführt")).to_have_count(0)
    assert_fits_width(page)
    belts, sets = block(page, "Klettergurt"), block(page, "Klettersteigset")
    locks = belts.get_by_role("button", name="DAV-HL-G-2 sperren")
    expect(locks).to_be_hidden()
    sets.get_by_role("button", name="Alle Punkte in Ordnung").click()
    answer(belts, "Testpunkt Nähte", "beschädigt")
    belts.get_by_role("button", name="Alle Punkte bei allen Teilen in Ordnung").click()
    expect(belts.get_by_role("group", name="Testpunkt Nähte").get_by_label("besch")).to_be_checked()
    assert_fits_width(page)
    locks.click()

    page.get_by_label("Sichtbarer Schaden").check()
    assert_fits_width(page)
    page.get_by_role("button", name="Sperren").click()
    expect(page.get_by_text("Gesperrte Teile kommen ins Sperrlager")).to_be_visible()
    lock = PartEvent.objects.get(part=bad, kind=EventKind.LOCKED)
    assert lock.comment == "Sichtbarer Schaden: Kurzkontrolle: Testpunkt Nähte"

    # Ohne den offenen Punkt geht nichts raus; die übrigen Antworten sind noch da.
    page.get_by_label("GAL bereitgestellt").check()
    sign(page)
    page.get_by_role("button", name="Ausgeben").click()
    expect(page.get_by_text("offen: Testpunkt Nähte")).to_be_visible()
    block(page, "Klettergurt").get_by_role("button", name="Alle Punkte in Ordnung").click()
    page.get_by_role("button", name="Ausgeben").click()

    expect(page.get_by_text("Ausgegeben: 2 Teile")).to_be_visible()
    lent = set(Loan.objects.filter(status=LoanStatus.LENT).values_list("part", flat=True))
    assert lent == {good.pk, lanyard.pk}
    assert LoanQuickCheck.objects.count() == 2


def test_checkout_at_the_pc_and_on_the_phone(device_page: Page, site: str) -> None:
    page = device_page
    sign_in(page, site, Role.LENDER)
    release_check("G", "Testpunkt Nähte", pictures=True)
    good, bad = ready_part("DAV-HL-G-1", "Klettergurt"), ready_part("DAV-HL-G-2", "Testgurt")

    page.goto(f"{site}/verleih/neu/")
    page.get_by_label("Klettergurt wählen").check()
    page.get_by_label("Testgurt wählen").check()
    page.get_by_label("Name", exact=True).fill("Robin Exempel")
    page.get_by_label("Adresse").fill("Beispielweg 4, 00000 Teststadt")
    page.get_by_label("E-Mail").fill("robin@example.org")
    page.get_by_role("button", name="Weiter zur Ausgabe (ab heute)").click()
    belts = block(page, "Klettergurt")
    assert_fits_width(page)
    belts.get_by_role("button", name="So nicht: Testpunkt Nähte").click()
    page.get_by_role("dialog").get_by_role("button", name="Schließen").click()
    page.get_by_label("GAL bereitgestellt").check()
    sign(page)
    answer(belts, "Testpunkt Nähte", "beschädigt")
    belts.get_by_label("Was ist beschädigt?").fill("Naht offen (Test)")
    assert_fits_width(page)
    belts.get_by_role("button", name="DAV-HL-G-2 sperren").click()

    expect(page.get_by_text("Gesperrt: Testgurt.")).to_be_visible()
    assert bad.is_locked()
    expect(page.get_by_label("GAL bereitgestellt")).to_be_checked()
    answer(block(page, "Klettergurt"), "Testpunkt Nähte", "in Ordnung")
    page.get_by_role("button", name="Ausgeben", exact=True).click()

    expect(page.get_by_text("Ausgegeben: 1 Teil(e).")).to_be_visible()
    expect(page.get_by_text("Klettergurt, Fassung 1")).to_be_visible()
    assert Loan.objects.get().part == good


def lent_parts() -> tuple[Booking, Part, Part]:
    """Gurt und Klettersteigset ausgegeben, danach kamen die Punkte."""
    belt = ready_part("DAV-HL-G-1", "Klettergurt")
    lanyard = ready_part("DAV-HL-KS-1", "Klettersteigset")
    today = timezone.localdate()
    booking = lend(
        known_borrower(),
        [belt, lanyard],
        today,
        today + timedelta(days=2),
        actor=None,
        quick_check=True,
        gal_provided=True,
        signature=[[[10, 10], [20, 20]]],
        signer_name="Kim Beispiel",
    )
    release_check("G", "Testpunkt Nähte", pictures=True)
    release_check("KS", "Testpunkt Dämpfer")
    return booking, belt, lanyard


def test_counter_return_with_damage(page: Page, site: str) -> None:
    page.set_viewport_size(TABLET)
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    booking, belt, lanyard = lent_parts()

    page.goto(f"{site}/theke/rueckgabe/{booking.pk}/")
    page.get_by_role("button", name="Alle zurück").click()
    answer(block(page, "Klettergurt"), "Testpunkt Nähte", "beschädigt")
    hint = block(page, "Klettergurt").get_by_text("Bitte oben beim Teil „Schaden“ ankreuzen")
    expect(hint).to_be_visible()
    block(page, "Klettersteigset").get_by_role("button", name="Alle Punkte in Ordnung").click()
    assert_fits_width(page)
    sign(page)
    page.get_by_role("button", name="Zurücknehmen").click()
    expect(page.get_by_text("als beschädigt beantwortet, aber kein")).to_be_visible()
    page.get_by_label("Schaden an DAV-HL-G-1").check()
    page.get_by_label("Sichtbarer Schaden").check()
    page.get_by_role("button", name="Zurücknehmen").click()

    expect(page.get_by_text("Zurückgenommen: 2 Teile, davon 1 gesperrt.")).to_be_visible()
    assert belt.is_locked() and not lanyard.is_locked()


def test_partial_return_at_the_pc_and_on_the_phone(device_page: Page, site: str) -> None:
    page = device_page
    sign_in(page, site, Role.LENDER)
    booking, _, lanyard = lent_parts()

    page.goto(f"{site}/verleih/{booking.pk}/rueckgabe/")
    page.get_by_label("Klettergurt zurücknehmen").uncheck()
    expect(page.get_by_label("Kurzprüfung durchgeführt")).to_have_count(0)
    block(page, "Klettersteigset").get_by_role("button", name="Alle Punkte in Ordnung").click()
    assert_fits_width(page)
    sign(page)
    page.get_by_role("button", name="Zurücknehmen").click()

    expect(page.get_by_text("Zurückgenommen: 1 Teil(e).")).to_be_visible()
    expect(page.get_by_text("Klettersteigset, Fassung 1")).to_be_visible()
    assert Loan.objects.get(status=LoanStatus.RETURNED).part == lanyard


def test_unsure_and_enter_key_at_the_pc_and_on_the_phone(device_page: Page, site: str) -> None:
    """Enter im Textfeld sperrt nichts, auch nicht das erste Teil; erst der Knopf sperrt."""
    page = device_page
    sign_in(page, site, Role.LENDER)
    release_check("G", "Testpunkt Nähte")
    first, doubtful = ready_part("DAV-HL-G-1", "Klettergurt"), ready_part("DAV-HL-G-2", "Testgurt")

    page.goto(f"{site}/verleih/neu/")
    page.get_by_label("Klettergurt wählen").check()
    page.get_by_label("Testgurt wählen").check()
    page.get_by_label("Name", exact=True).fill("Robin Exempel")
    page.get_by_label("Adresse").fill("Beispielweg 4, 00000 Teststadt")
    page.get_by_label("E-Mail").fill("robin@example.org")
    page.get_by_role("button", name="Weiter zur Ausgabe (ab heute)").click()
    answer(block(page, "Klettergurt"), "Testpunkt Nähte", "unsicher")
    page.get_by_label("GAL bereitgestellt").check()
    sign(page)
    page.get_by_label("Was ist unklar?").fill("Naht sieht anders aus")
    assert_fits_width(page)
    page.get_by_label("Was ist unklar?").press("Enter")

    expect(page.get_by_text("als unsicher beantwortet")).to_be_visible()
    assert not first.is_locked() and not doubtful.is_locked()
    page.get_by_label("Was ist unklar?").fill("Naht sieht anders aus")
    unsure = page.locator(".check-unsure")
    unsure.get_by_role("button", name="DAV-HL-G-2 sperren").click()
    expect(page.get_by_text("Gesperrt: Testgurt.")).to_be_visible()

    assert doubtful.is_locked() and not first.is_locked()


def test_unsure_at_the_counter(page: Page, site: str) -> None:
    """Rückgabe mit „unsicher“: Hinweis führt zum Häkchen am Teil, dort steht der Satz."""
    page.set_viewport_size(TABLET)
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    booking, belt, lanyard = lent_parts()

    page.goto(f"{site}/theke/rueckgabe/{booking.pk}/")
    page.get_by_role("button", name="Alle zurück").click()
    page.wait_for_load_state("load")
    answer(block(page, "Klettergurt"), "Testpunkt Nähte", "unsicher")
    block(page, "Klettersteigset").get_by_role("button", name="Alle Punkte in Ordnung").click()
    hint = block(page, "Klettergurt").get_by_text("Bitte oben beim Teil „Unsicher“ ankreuzen")
    expect(hint).to_be_visible()
    page.get_by_label("Unsicher bei DAV-HL-G-1").check()
    page.locator(".unsure:visible").get_by_label("Was ist unklar?").fill("Naht anders (Test)")
    assert_fits_width(page)
    sign(page)
    page.get_by_role("button", name="Zurücknehmen").click()

    expect(page.get_by_text("Zurückgenommen: 2 Teile, davon 1 gesperrt.")).to_be_visible()
    assert belt.is_locked() and not lanyard.is_locked()
