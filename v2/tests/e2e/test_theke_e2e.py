"""Ende-zu-Ende: Ausgabe an der Theke im Tablet-Format 1280 x 800 (#127, PR 1).

Abläufe aus dem Prototyp: Ausgabe mit Gurtgrößen, Teil per EI-Tastatur, Person anlegen,
Reservierung abholen. Die Unterschrift wird mit der Maus gezeichnet, wie mit Finger oder Stift.
"""

import re
from datetime import timedelta

import pytest
from django.conf import settings
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import Locator, Page, Route, ViewportSize, expect

from accounts.devices import register_device
from accounts.models import Role
from inventory.models import Part
from inventory.services import create_product, link_document
from lending.models import Borrower, Loan, LoanStatus
from lending.services import create_borrower, reserve
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.helpers import adopt_inspection, make_inspector

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]
TABLET: ViewportSize = {"width": 1280, "height": 800}

# Wie weit der Text eines Knopfs über dessen Rand ragt, in px (0 = alles innerhalb). `scrollWidth`
# reicht nicht: Der Text ist zentriert und läuft auch nach links über.
TEXT_OVERFLOW = """button => {
  const range = document.createRange();
  range.selectNodeContents(button);
  const text = range.getBoundingClientRect(), box = button.getBoundingClientRect();
  return Math.max(0, box.left - text.left, text.right - box.right,
                  box.top - text.top, text.bottom - box.bottom);
}"""

# Aussehen von Kacheln und Listenzeilen: Überschrift (Textknoten) mit Beschreibung (`span`).
# `gap` ist der Abstand dazwischen, negativ, wenn beide in einer Zeile stehen; `indent` der
# Abstand der beiden zum linken Rand.
HEADED = """element => {
  const style = getComputedStyle(element), box = element.getBoundingClientRect();
  const range = document.createRange();
  range.selectNodeContents(element.firstChild);
  const heading = range.getBoundingClientRect();
  const details = element.querySelector("span").getBoundingClientRect();
  return {
    width: box.width, height: box.height, top: box.top,
    font: [style.fontSize, style.lineHeight, style.fontFamily].join(" / "),
    gap: details.top - heading.bottom,
    indent: [heading.left - box.left, details.left - box.left].map(Math.round),
  };
}"""


def use_theke_device(page: Page, site: str) -> None:
    """Macht den Browser zum Vereinsgerät der Art „Theke“ (Klasse `touch`, größere Schrift)."""
    response = HttpResponse()
    admin = make_inspector(role=Role.ADMIN)
    register_device("Tablet Ausgabe", actor=admin, response=response, counter=True)
    name = settings.PSAGENT_CLUB_DEVICE_COOKIE
    page.context.add_cookies([{"name": name, "value": response.cookies[name].value, "url": site}])


def width_of(page: Page, selector: str) -> float:
    box = page.locator(selector).bounding_box()
    assert box is not None
    return box["width"]


def ready_part(ei: str, designation: str, size: str = "") -> Part:
    part = create_product({"designation": designation, "ei": ei, "size": size})
    part.documents.add(link_document(f"https://example.org/gal/{ei}.pdf", title=f"GAL {ei}"))
    adopt_inspection([part], next_due=timezone.localdate() + timedelta(days=365))
    return part


def known_borrower() -> Borrower:
    return create_borrower(
        "Kim Beispiel", address="Teststraße 1, 00000 Beispielstadt", email="kim@example.org"
    )


def sign(page: Page) -> None:
    canvas = page.locator("canvas.signature")
    canvas.scroll_into_view_if_needed()
    box = canvas.bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + 20, box["y"] + 30)
    page.mouse.down()
    for step in range(1, 12):
        page.mouse.move(box["x"] + 20 + step * 15, box["y"] + 30 + (step % 3) * 10)
    page.mouse.up()


def choose_period(page: Page, label: str) -> None:
    """Leihdauer antippen und warten, bis Schritt „Teile“ samt Skripten geladen ist.

    `theke.js` kommt mit `defer`: Ein Klick auf eine Art-Taste, bevor das Skript läuft, geht
    verloren (in der CI einmal passiert, EI „DAV-HL-21“ statt „DAV-HL-S-21“).
    """
    page.get_by_role("button", name=label).click()
    page.wait_for_url("**/theke/ausgabe/teile/")


def follow(page: Page, link: str) -> None:
    """Link antippen und warten, bis die neue Seite samt htmx geladen ist."""
    page.get_by_role("link", name=link).click()
    page.wait_for_load_state("load")


def finish_signature(page: Page) -> None:
    page.get_by_label("Kurzkontrolle durchgeführt").check()
    page.get_by_label("GAL bereitgestellt").check()
    sign(page)
    page.get_by_role("button", name="Ausgeben").click()


def test_checkout_with_belt_sizes(page: Page, site: str) -> None:
    """Dauer → Gurt nach Größe und Helm → bekannte Person bestätigen → Unterschrift."""
    page.set_viewport_size(TABLET)
    sign_in(page, site, Role.LENDER)
    ready_part("DAV-HL-G-1", "Klettergurt", size="M-XL")
    exact = ready_part("DAV-HL-G-2", "Klettergurt", size="M")
    helmet = ready_part("DAV-HL-H-31", "Kletterhelm")
    known_borrower()

    page.goto(f"{site}/theke/")
    assert_fits_width(page)
    page.get_by_role("button", name="Ausgabe").click()
    choose_period(page, "1 Woche")

    page.get_by_role("button", name="Klettergurt Größe M hinzufügen, 2 frei").click()
    expect(page.get_by_text("DAV-HL-G-2")).to_be_visible()
    expect(page.get_by_text("Größe M · Vorschlag, passt genau")).to_be_visible()
    page.get_by_role("button", name="Helm eins mehr").click()
    expect(page.get_by_text("DAV-HL-H-31")).to_be_visible()
    assert_fits_width(page)
    follow(page, "Weiter: Entleiher")

    page.get_by_label("Name suchen (ab 3 Zeichen) oder Mitgliedsausweis scannen").fill("Kim")
    page.get_by_role("button", name="Kim Beispiel").click()
    page.get_by_role("button", name="unverändert (nachgefragt)").click()
    expect(page.get_by_text("Kontaktdaten bestätigt.")).to_be_visible()
    follow(page, "Weiter: Unterschrift")

    assert_fits_width(page)
    finish_signature(page)

    expect(page.get_by_text("Ausgegeben: 2 Teile")).to_be_visible()
    for part in (exact, helmet):
        assert Loan.objects.get(part=part).status == LoanStatus.LENT


def open_parts(page: Page, site: str) -> None:
    """Am Theke-Gerät bis Schritt „Teile“; frei sind drei Helme und Gurte in M und L."""
    page.set_viewport_size(TABLET)
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    for number in (1, 2, 3):
        ready_part(f"DAV-HL-H-{number}", "Kletterhelm")
    ready_part("DAV-HL-G-1", "Klettergurt", size="M")
    ready_part("DAV-HL-G-2", "Klettergurt", size="L")
    page.goto(f"{site}/theke/")
    page.get_by_role("button", name="Ausgabe").click()
    choose_period(page, "1 Woche")
    page.wait_for_load_state("load")


def button_starting(page: Page, name: str) -> Locator:
    """Knopf nach dem Anfang seines Namens; „Hinzufügen“ meint so nicht „Größe M hinzufügen“."""
    return page.get_by_role("button", name=re.compile(f"^{re.escape(name)}"))


def tap_before_the_answer(page: Page, *buttons: str) -> None:
    """Tippt alle Knöpfe an, bevor die Antwort auf den ersten da ist."""
    held: list[Route] = []

    def hold_first(route: Route) -> None:
        if held:
            route.continue_()
        else:
            held.append(route)

    page.route("**/theke/ausgabe/teile/", hold_first)
    shown = page.locator(".line").count()
    first, *others = buttons
    with page.expect_request("**/theke/ausgabe/teile/"):
        button_starting(page, first).click()
    for button in others:
        button_starting(page, button).click()
    expect(page.locator(".line")).to_have_count(shown)
    held[0].continue_()


HELMET = "Helm eins mehr"
BELT_M, BELT_L = (f"Klettergurt Größe {size} hinzufügen" for size in "ML")


@pytest.mark.parametrize(
    ("before", "taps", "chosen"),
    [
        ([], [HELMET, BELT_M], ["DAV-HL-H-1", "DAV-HL-G-1"]),
        ([], [HELMET, HELMET, HELMET], ["DAV-HL-H-1", "DAV-HL-H-2", "DAV-HL-H-3"]),
        ([], [BELT_M, BELT_L], ["DAV-HL-G-1", "DAV-HL-G-2"]),
        (
            [HELMET, BELT_M, BELT_L],
            ["DAV-HL-H-1 entfernen", "DAV-HL-G-1 entfernen"],
            ["DAV-HL-G-2"],
        ),
        ([HELMET, BELT_M], ["DAV-HL-H-1 entfernen", "DAV-HL-H-1 entfernen"], ["DAV-HL-G-1"]),
    ],
    ids=["Helm-Gurt", "dreimal-Helm", "Gurt-M-L", "zwei-entfernen", "doppelt-entfernen"],
)
def test_quick_taps_all_count(
    page: Page, site: str, before: list[str], taps: list[str], chosen: list[str]
) -> None:
    """Wer nicht auf die Antwort wartet, verliert keinen Klick, und die Seite zeigt, was
    gespeichert ist."""
    open_parts(page, site)
    for number, button in enumerate(before, start=1):
        page.get_by_role("button", name=button).click()
        expect(page.locator(".line")).to_have_count(number)

    tap_before_the_answer(page, *taps)

    expect(page.locator(".line strong")).to_have_text(chosen)
    expect(page.locator(".notice")).to_have_count(0)
    page.reload()
    expect(page.locator(".line strong")).to_have_text(chosen)


def test_ei_entered_before_the_answer_counts_too(page: Page, site: str) -> None:
    open_parts(page, site)
    page.locator("#ei-eingabe").fill("DAV-HL-G-2")

    tap_before_the_answer(page, HELMET, "Hinzufügen")

    chosen = ["DAV-HL-H-1", "DAV-HL-G-2"]
    expect(page.locator(".line strong")).to_have_text(chosen)
    expect(page.locator("#ei-eingabe")).to_have_value("DAV-HL-")
    page.reload()
    expect(page.locator(".line strong")).to_have_text(chosen)


def test_other_part_by_keypad_and_new_person(page: Page, site: str) -> None:
    """EI über Art-Taste und Ziffernblock, Vorschlag; danach eine neue Person anlegen."""
    page.set_viewport_size(TABLET)
    sign_in(page, site, Role.LENDER)
    rope = ready_part("DAV-HL-S-21", "Einfachseil 50 m")

    page.goto(f"{site}/theke/")
    page.get_by_role("button", name="Ausgabe").click()
    choose_period(page, "3 Tage")
    page.get_by_role("button", name="Art Seil").click()
    page.get_by_role("button", name="Ziffer 2").click()
    page.get_by_role("button", name="Ziffer 1").click()
    expect(page.locator("#ei-eingabe")).to_have_value("DAV-HL-S-21")
    expect(page.locator("#ei-vorschlaege").get_by_text("Einfachseil 50 m")).to_be_visible()
    page.get_by_role("button", name="Hinzufügen", exact=True).click()
    expect(page.locator("#schritt").get_by_text("DAV-HL-S-21")).to_be_visible()
    expect(page.locator("#ei-eingabe")).to_have_value("DAV-HL-")
    follow(page, "Weiter: Entleiher")

    page.locator("#id_name").fill("Mara Muster")
    page.get_by_label("Adresse").fill("Teststraße 2, 00000 Beispielstadt")
    page.get_by_label("Telefon").fill("0000 000000")
    page.get_by_role("button", name="Anlegen").click()
    expect(page.get_by_text("Kontaktdaten bestätigt.")).to_be_visible()
    follow(page, "Weiter: Unterschrift")
    finish_signature(page)

    expect(page.get_by_text("Ausgegeben: 1 Teil")).to_be_visible()
    loan = Loan.objects.get(part=rope)
    assert loan.booking.borrower.display_name == "Mara Muster"


def test_unknown_ei_keeps_the_entry(page: Page, site: str) -> None:
    page.set_viewport_size(TABLET)
    sign_in(page, site, Role.LENDER)

    page.goto(f"{site}/theke/")
    page.get_by_role("button", name="Ausgabe").click()
    choose_period(page, "1 Woche")
    page.locator("#ei-eingabe").fill("DAV-HL-H-999")
    page.get_by_role("button", name="Hinzufügen", exact=True).click()

    expect(page.get_by_role("alert")).to_contain_text("DAV-HL-H-999 gibt es nicht")
    expect(page.locator("#ei-eingabe")).to_have_value("DAV-HL-H-999")


def test_pick_up_a_reservation(page: Page, site: str) -> None:
    page.set_viewport_size(TABLET)
    lender = sign_in(page, site, Role.LENDER)
    helmet = ready_part("DAV-HL-H-31", "Kletterhelm")
    today = timezone.localdate()
    reserve(known_borrower(), [helmet], today, today + timedelta(days=2), actor=lender)

    page.goto(f"{site}/theke/")
    page.get_by_role("button", name="Ausgabe").click()
    follow(page, "Reservierung abholen")
    page.get_by_role("button", name="Kim Beispiel").click()
    page.get_by_role("button", name="unverändert (nachgefragt)").click()
    follow(page, "Weiter: Unterschrift")
    expect(page.get_by_label("DAV-HL-H-31 Kletterhelm", exact=False)).to_be_checked()
    finish_signature(page)

    expect(page.get_by_text("Ausgegeben: 1 Teil")).to_be_visible()
    assert Loan.objects.get(part=helmet).status == LoanStatus.LENT


def test_theke_uses_the_tablet_width(page: Page, site: str) -> None:
    """Theke-Seiten nutzen die ganzen 1280 px (abzüglich Seitenrand), höchstens aber 80rem;
    alle anderen Seiten bleiben bei 52rem."""
    page.set_viewport_size(TABLET)
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)

    page.goto(f"{site}/theke/")
    assert width_of(page, ".theke") == 1280 - 2 * 16
    assert_fits_width(page)
    page.get_by_role("button", name="Ausgabe").click()
    choose_period(page, "1 Woche")
    assert width_of(page, ".theke") == 1280 - 2 * 16
    assert_fits_width(page)

    page.set_viewport_size({"width": 1920, "height": 1080})
    assert width_of(page, ".theke") == 80 * 16

    page.goto(f"{site}{reverse('inventory:part_list')}")
    assert width_of(page, "main") == 52 * 16


@pytest.mark.parametrize("width", [1280, 1024, 390])
def test_size_buttons_keep_their_text_inside(page: Page, site: str, width: int) -> None:
    """Kindergurte stehen kurz als „K1“/„K2“ auf dem Knopf, vorgelesen wird „Kindergurt 1“."""
    page.set_viewport_size({"width": width, "height": 800})
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    ready_part("DAV-HL-G-1", "Klettergurt", size="K1")

    page.goto(f"{site}/theke/")
    page.get_by_role("button", name="Ausgabe").click()
    choose_period(page, "1 Woche")

    buttons = page.locator(".sizes button")
    expect(buttons).to_have_count(8)
    overflow = {b.inner_text(): b.evaluate(TEXT_OVERFLOW) for b in buttons.all()}
    assert not {text: px for text, px in overflow.items() if px > 0}
    kids = page.get_by_role("button", name="Klettergurt Größe Kindergurt 1 hinzufügen, 1 frei")
    expect(kids).to_have_text("K11 frei")
    expect(
        page.get_by_role("button", name="Klettergurt Größe Kindergurt 2 hinzufügen, keiner frei")
    ).to_have_text("K2keiner")
    kids.click()
    expect(page.get_by_text("Größe Kindergurt 1 · Vorschlag, passt genau")).to_be_visible()


@pytest.mark.parametrize(("width", "rows"), [(1280, 1), (1024, 1), (390, 2)])
@pytest.mark.parametrize("theke_device", [True, False], ids=["theke-geraet", "normal"])
def test_home_tiles_look_alike(
    page: Page, site: str, theke_device: bool, width: int, rows: int
) -> None:
    """Alle vier Kacheln (ein Knopf, drei Links) gleich hoch, gleiche Schrift, Überschrift über
    der Beschreibung – auch am Vereinsgerät, wo app.css alle Links und Knöpfe vergrößert."""
    page.set_viewport_size({"width": width, "height": 800})
    if theke_device:
        use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)

    page.goto(f"{site}/theke/")
    tiles = page.locator(".tile")
    expect(tiles).to_have_count(4)
    measured = {t.inner_text().split("\n")[0]: t.evaluate(HEADED) for t in tiles.all()}

    looks = {(tile["width"], tile["height"], tile["font"]) for tile in measured.values()}
    assert len(looks) == 1, measured
    assert len({tile["top"] for tile in measured.values()}) == rows, measured
    for name, tile in measured.items():
        assert tile["height"] >= 16 * 16, name
        assert tile["gap"] >= 0, name
    assert not [t.inner_text() for t in tiles.all() if t.evaluate(TEXT_OVERFLOW) > 0]
