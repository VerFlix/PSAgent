"""Ende-zu-Ende: Fotos der Teile an der Theke, Tablet 1280 x 800 mit Touch (#217).

Ausgabe, EI-Vorschläge, Unterschrift und Rückgabe zeigen das richtige Foto; die Großansicht lässt
sich per Finger und Tastatur bedienen, ohne den Vorgang zu stören. Künstliche Farbflächen.
"""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import Locator, Page, expect

from accounts.models import Role
from inventory.models import Part, Photo
from inventory.photos import save_photo
from inventory.services import update_component
from lending.models import Loan, LoanStatus
from lending.services import reserve
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_photos_e2e import assert_loaded
from tests.e2e.test_theke_e2e import (
    TABLET,
    choose_period,
    finish_signature,
    follow,
    known_borrower,
    ready_part,
    sign,
    use_theke_device,
)
from tests.e2e.test_theke_return_e2e import finish_return, lent_since
from tests.helpers import make_photo

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.django_db(transaction=True),
    pytest.mark.browser_context_args(viewport=TABLET, has_touch=True),
]
HINT = "Modellfoto: Die Farbe kann abweichen. Es zählt die EI auf dem Etikett."


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


@pytest.fixture
def theke(page: Page, site: str) -> Page:
    """Angemeldet am Vereinsgerät der Art „Theke“."""
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    return page


def set_model(part: Part) -> None:
    values = {"manufacturer": "Beispiel Bergsport", "model_name": "Modell"}
    update_component(part.components.get(), actor=None, **values)


def model_photo(part: Part) -> Photo:
    set_model(part)
    content = make_photo("orange", (1200, 900))
    return save_photo(part, content, "a.jpg", component=part.components.get(), actor=None)


def own_photo(part: Part) -> Photo:
    return save_photo(part, make_photo("green", (900, 1200)), "b.jpg", actor=None)


def line(page: Page, ei: str) -> Locator:
    return page.locator(".line").filter(has_text=ei)


def opener(page: Page, ei: str) -> Locator:
    return line(page, ei).get_by_role("button", name=f"Foto von {ei}")


def assert_photo(place: Locator, photo: Photo) -> None:
    image = place.locator(".thumb img")
    expect(image).to_have_attribute("src", reverse("inventory:photo_small", args=[photo.pk]))
    assert_loaded(image)


def assert_placeholder(place: Locator) -> None:
    expect(place.locator(".thumb svg")).to_be_visible()
    expect(place.locator("img")).to_have_count(0)


def assert_same_size(places: Locator) -> None:
    """Foto und Platzhalter sind gleich groß und mindestens 48 px (Knopf zum Antippen)."""
    sizes = places.locator(".thumb").evaluate_all(
        "all => all.map(e => e.getBoundingClientRect()).map(r => [r.width, r.height])"
    )
    assert len(sizes) > 1 and all(size == sizes[0] for size in sizes), sizes
    assert min(sizes[0]) >= 48


def assert_readable(page: Page) -> None:
    """Der Text jeder Zeile hat mindestens 10rem Platz."""
    widths = page.locator(".line .what").evaluate_all(
        "all => all.map(e => e.getBoundingClientRect().width)"
    )
    assert widths and min(widths) >= 160, widths


def test_photos_from_the_choice_to_the_signature(theke: Page, site: str) -> None:
    """Modellfoto, eigenes Foto und Platzhalter stehen in jedem Schritt beim richtigen Teil."""
    parts = [ready_part(f"DAV-HL-S-2{i}", "Einfachseil 50 m") for i in (1, 2, 3)]
    model = model_photo(parts[0])
    set_model(parts[1])
    own = own_photo(parts[1])
    known_borrower()

    theke.goto(f"{site}/theke/")
    theke.get_by_role("button", name="Ausgabe").click()
    choose_period(theke, "1 Woche")
    theke.locator("#ei-eingabe").fill("DAV-HL-S-2")
    hits = theke.locator(".suggestion")
    expect(hits).to_have_count(3)
    assert_photo(hits.nth(0), model)
    assert_photo(hits.nth(1), own)
    assert_placeholder(hits.nth(2))
    assert_same_size(hits)
    assert_fits_width(theke)
    hits.nth(0).locator("img").tap()  # Das Foto gehört zum Vorschlag: Antippen wählt das Teil.
    expect(line(theke, "DAV-HL-S-21")).to_be_visible()
    for ei in ("DAV-HL-S-22", "DAV-HL-S-23"):
        theke.locator("#ei-eingabe").fill(ei)
        theke.get_by_role("button", name="Hinzufügen", exact=True).click()
        expect(line(theke, ei)).to_be_visible()

    def check_lines() -> None:
        assert_photo(line(theke, "DAV-HL-S-21"), model)
        assert_photo(line(theke, "DAV-HL-S-22"), own)
        assert_placeholder(line(theke, "DAV-HL-S-23"))
        assert_same_size(theke.locator(".line"))
        assert_fits_width(theke)

    check_lines()
    follow(theke, "Weiter: Entleiher")
    theke.get_by_label("Name suchen (ab 3 Zeichen) oder Mitgliedsausweis scannen").fill("Kim")
    theke.get_by_role("button", name="Kim Beispiel").click()
    theke.get_by_role("button", name="unverändert (nachgefragt)").click()
    follow(theke, "Weiter: Unterschrift")
    check_lines()
    finish_signature(theke)

    expect(theke.get_by_text("Ausgegeben: 3 Teile")).to_be_visible()


def test_large_view_by_finger(theke: Page, site: str) -> None:
    """Antippen öffnet groß mit EI und Bezeichnung; schließen mit dem Knopf oder daneben tippen."""
    helmet, belt = ready_part("DAV-HL-H-31", "Kletterhelm"), ready_part("DAV-HL-G-1", "Klettergurt")
    model = model_photo(helmet)
    own_photo(belt)

    theke.goto(f"{site}/theke/")
    theke.get_by_role("button", name="Ausgabe").click()
    choose_period(theke, "1 Woche")
    # Die Zeile kommt per htmx in die Seite; die Großansicht muss auch dort gehen.
    theke.get_by_role("button", name="Helm eins mehr").tap()
    opener(theke, "DAV-HL-H-31").tap()
    dialog = theke.get_by_role("dialog", name="DAV-HL-H-31")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text("Kletterhelm", exact=True)).to_be_visible()
    expect(dialog.get_by_text(HINT)).to_be_visible()
    image = dialog.get_by_role("img", name="Foto von Kletterhelm")
    expect(image).to_have_attribute("src", reverse("inventory:photo_large", args=[model.pk]))
    assert_loaded(image)
    close = dialog.get_by_role("button", name="Schließen")
    box = close.bounding_box()
    assert box is not None and min(box["width"], box["height"]) >= 48
    expect(close).to_be_in_viewport(ratio=1)
    close.tap()
    expect(dialog).to_be_hidden()

    theke.locator("#ei-eingabe").fill("DAV-HL-G-1")
    theke.get_by_role("button", name="Hinzufügen", exact=True).tap()
    opener(theke, "DAV-HL-G-1").tap()
    dialog = theke.get_by_role("dialog", name="DAV-HL-G-1")
    expect(dialog.get_by_text("Klettergurt", exact=True)).to_be_visible()
    expect(dialog.get_by_text("Modellfoto")).to_have_count(0)
    dialog.locator("dl").tap()  # Tippen in die Ansicht schließt nicht …
    expect(dialog).to_be_visible()
    theke.touchscreen.tap(20, 400)  # … daneben schon.
    expect(dialog).to_be_hidden()

    expect(theke.locator(".line")).to_have_count(2)  # Die Auswahl ist noch da.


def test_large_view_by_keyboard_keeps_the_signature(theke: Page, site: str) -> None:
    helmet = ready_part("DAV-HL-H-31", "Kletterhelm")
    model_photo(helmet)
    today = timezone.localdate()
    reserve(known_borrower(), [helmet], today, today + timedelta(days=2), actor=None)
    theke.goto(f"{site}/theke/ausgabe/reservierungen/")
    theke.get_by_role("button", name="Kim Beispiel").click()
    theke.get_by_role("button", name="unverändert (nachgefragt)").click()
    follow(theke, "Weiter: Unterschrift")
    theke.get_by_label("Kurzkontrolle durchgeführt").check()
    theke.get_by_label("GAL bereitgestellt").check()
    sign(theke)
    signature = theke.locator("#id_signature").input_value()
    assert signature

    button, dialog = opener(theke, "DAV-HL-H-31"), theke.get_by_role("dialog")
    button.focus()
    for close_key in ("Escape", "Enter"):  # Enter trifft „Schließen“, das den Fokus bekommt.
        theke.keyboard.press("Enter")
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role("button", name="Schließen")).to_be_focused()
        theke.keyboard.press(close_key)
        expect(dialog).to_be_hidden()
        expect(button).to_be_focused()

    assert theke.locator("#id_signature").input_value() == signature
    expect(theke.get_by_label("DAV-HL-H-31 Kletterhelm")).to_be_checked()
    theke.get_by_role("button", name="Ausgeben").click()
    expect(theke.get_by_text("Ausgegeben: 1 Teil")).to_be_visible()
    assert Loan.objects.get(part=helmet).status == LoanStatus.LENT


def test_photo_on_return_leaves_the_checkboxes_alone(theke: Page, site: str) -> None:
    helmet, belt, rope = lent_since(
        2, 0, ("DAV-HL-H-31", "Kletterhelm"), ("DAV-HL-G-1", "Gurt"), ("DAV-HL-S-21", "Seil 50 m")
    )
    model, own = model_photo(helmet.part), own_photo(belt.part)
    theke.goto(f"{site}/theke/rueckgabe/{helmet.booking_id}/")
    assert_photo(line(theke, "DAV-HL-H-31"), model)
    assert_photo(line(theke, "DAV-HL-G-1"), own)
    assert_placeholder(line(theke, "DAV-HL-S-21"))
    assert_same_size(theke.locator(".line"))
    assert_fits_width(theke)

    boxes = {
        ei: line(theke, ei).locator("input[name=zurueck]") for ei in ("DAV-HL-H-31", "DAV-HL-G-1")
    }
    boxes["DAV-HL-G-1"].check()
    for ei in boxes:
        opener(theke, ei).tap()
        theke.get_by_role("dialog", name=ei).get_by_role("button", name="Schließen").tap()
    line(theke, "DAV-HL-S-21").locator(".thumb").tap()
    expect(boxes["DAV-HL-H-31"]).not_to_be_checked()
    expect(boxes["DAV-HL-G-1"]).to_be_checked()
    expect(theke.locator("input[name=zurueck]:checked, input[name=schaden]:checked")).to_have_count(
        1
    )
    finish_return(theke)

    expect(theke.get_by_text("Zurückgenommen: 1 Teil.")).to_be_visible()
    statuses = [Loan.objects.get(pk=loan.pk).status for loan in (helmet, belt, rope)]
    assert statuses == [LoanStatus.LENT, LoanStatus.RETURNED, LoanStatus.LENT]


@pytest.mark.parametrize("device_page", ["Handy", "Tablet"], indirect=True)
def test_photos_fit_on_mobile(device_page: Page, site: str) -> None:
    """Auch mit langen Namen bleibt alles in der Breite, der Text neben dem Foto lesbar (nicht
    Buchstabe für Buchstabe umbrochen) und „Schließen“ erreichbar."""
    sign_in(device_page, site, Role.LENDER)
    long = "Klettersteigsetausführung" * 4
    helmet, belt = lent_since(2, 0, ("DAV-HL-H-31", long), ("DAV-HL-G-1", "Klettergurt"))
    model_photo(helmet.part)
    own_photo(belt.part)
    ready_part("DAV-HL-H-32", long)

    device_page.goto(f"{site}/theke/rueckgabe/{helmet.booking_id}/")
    assert_fits_width(device_page)
    assert_readable(device_page)
    for ei in ("DAV-HL-H-31", "DAV-HL-G-1"):
        opener(device_page, ei).tap()
        dialog = device_page.get_by_role("dialog", name=ei)
        expect(dialog).to_be_visible()
        inside = dialog.evaluate("d => d.scrollWidth <= d.clientWidth")
        assert inside, "Die Großansicht ist breiter als der Bildschirm."
        dialog.get_by_role("button", name="Schließen").tap()
        expect(dialog).to_be_hidden()

    device_page.goto(f"{site}/theke/")
    device_page.get_by_role("button", name="Ausgabe").click()
    choose_period(device_page, "1 Woche")
    device_page.locator("#ei-eingabe").fill("DAV-HL-H-3")
    expect(device_page.locator(".suggestion")).to_have_count(2)
    assert_fits_width(device_page)
    device_page.get_by_role("button", name="Helm eins mehr").tap()
    expect(line(device_page, "DAV-HL-H-32")).to_be_visible()
    assert_fits_width(device_page)
    assert_readable(device_page)
