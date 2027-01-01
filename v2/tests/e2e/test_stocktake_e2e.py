"""Ende-zu-Ende: Inventur mit dem Handy (#227), auch ohne Empfang und zu zweit."""

import pytest
from django.conf import settings
from playwright.sync_api import Page, Route, ViewportSize, expect
from pytest_playwright import CreateContextCallback

from accounts.models import Role
from inventory.labels import target_url
from inventory.services import create_product
from stocktake import services
from stocktake.models import Stocktake
from tests.e2e.conftest import assert_fits_width, open_from_menu, sign_in
from tests.e2e.test_counter_camera_e2e import BROKEN_DETECTOR, CAMERA, DETECTOR, NO_DETECTOR, show
from tests.helpers import make_inspector

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]
PHONE: ViewportSize = {"width": 390, "height": 844}
STATE = "#inventur-stand"


def stock(*eis: str, name: str = "Klettergurt Kestrel") -> None:
    for ei in eis:
        create_product({"designation": name, "ei": ei})


def begin() -> Stocktake:
    return services.start(actor=make_inspector(role=Role.TRAINER, qualified=False))


def type_ei(page: Page, ei: str) -> None:
    page.get_by_label("EI (tippen oder Handscanner)").fill(ei)
    page.keyboard.press("Enter")


def scanned(stocktake: Stocktake) -> list[str]:
    return sorted(stocktake.scans.values_list("ei", flat=True))


def lines(page: Page) -> list[str]:
    return page.locator("#inventur-liste li strong").all_inner_texts()


def test_from_start_to_result(device_page: Page, site: str) -> None:
    """Beginnen, scannen, Ergebnis: auf Handy, Tablet und PC."""
    page = device_page
    stock("DAV-HL-G-1", "DAV-HL-G-2")
    sign_in(page, site, Role.TRAINER)
    page.goto(site)
    open_from_menu(page, "Teile")
    page.get_by_role("link", name="Inventur").click()
    assert_fits_width(page)
    page.get_by_role("button", name="Inventur beginnen").click()

    type_ei(page, "dav-hl-g-1")
    expect(page.get_by_text("Gefunden.")).to_be_visible()
    type_ei(page, "DAV-HL-G-1")
    expect(page.get_by_text("Schon gescannt um")).to_be_visible()
    type_ei(page, "DAV-HL-G-77")
    expect(page.get_by_text("Nicht im System")).to_be_visible()
    expect(page.locator(STATE)).to_have_text("Alles übertragen.")
    assert_fits_width(page)

    page.get_by_role("link", name="Ergebnis").click()
    expect(page.get_by_text("1 von 2 Teilen gefunden")).to_be_visible()
    expect(page.locator("#missing")).to_contain_text("DAV-HL-G-2")
    expect(page.locator("#unknown")).to_contain_text("DAV-HL-G-77")
    assert_fits_width(page)


@pytest.mark.browser_context_args(viewport=PHONE, is_mobile=True, has_touch=True)
def test_scans_survive_lost_connection_and_reload(page: Page, site: str) -> None:
    """Ohne Empfang weiterscannen, die Seite neu laden: Danach ist alles genau einmal da."""
    stock("DAV-HL-G-1", "DAV-HL-G-2", "DAV-HL-G-3")
    stocktake = begin()
    sign_in(page, site)
    page.goto(f"{site}/inventur/{stocktake.pk}/")
    page.route("**/scan/", lambda route: route.abort())

    for ei in ("DAV-HL-G-1", "DAV-HL-G-2", "DAV-HL-G-3"):
        type_ei(page, ei)
    expect(page.locator(STATE)).to_contain_text("3 Scans warten auf die Übertragung")
    expect(page.locator(STATE)).to_contain_text("Keine Verbindung")
    assert lines(page) == ["DAV-HL-G-3", "DAV-HL-G-2", "DAV-HL-G-1"]
    assert_fits_width(page)
    assert scanned(stocktake) == []

    page.reload()
    expect(page.locator(STATE)).to_contain_text("3 Scans warten")
    page.unroute("**/scan/")
    page.evaluate("window.dispatchEvent(new Event('online'))")

    expect(page.locator(STATE)).to_have_text("Alles übertragen.")
    assert scanned(stocktake) == ["DAV-HL-G-1", "DAV-HL-G-2", "DAV-HL-G-3"]
    assert page.evaluate("localStorage.length") == 0


def test_lost_answer_does_not_count_twice(page: Page, site: str) -> None:
    """Der Server hat den Scan, die Antwort kommt nicht an: Das Handy schickt ihn noch einmal."""
    stock("DAV-HL-G-1")
    stocktake = begin()
    sign_in(page, site)
    page.goto(f"{site}/inventur/{stocktake.pk}/")
    sent: list[str] = []

    def swallow(route: Route) -> None:
        sent.append(route.request.url)
        if len(sent) == 1:
            route.fetch()  # kommt beim Server an …
            route.abort()  # … die Antwort aber nicht beim Handy
        else:
            route.continue_()

    page.route("**/scan/", swallow)
    type_ei(page, "DAV-HL-G-1")
    expect(page.locator(STATE)).to_contain_text("Keine Verbindung")
    page.evaluate("window.dispatchEvent(new Event('online'))")

    expect(page.locator("#inventur-liste")).to_contain_text("Gefunden.")
    expect(page.locator("#inventur-liste")).not_to_contain_text("Schon gescannt")
    assert len(sent) == 2
    assert scanned(stocktake) == ["DAV-HL-G-1"]


def test_one_failing_scan_does_not_block_the_others(page: Page, site: str) -> None:
    stock("DAV-HL-G-1", "DAV-HL-G-2")
    stocktake = begin()
    sign_in(page, site)
    page.goto(f"{site}/inventur/{stocktake.pk}/")

    def broken(route: Route) -> None:
        if "DAV-HL-G-1" in (route.request.post_data or ""):
            route.fulfill(status=500, body="")
        else:
            route.continue_()

    page.route("**/scan/", broken)
    type_ei(page, "DAV-HL-G-1")
    expect(page.locator(STATE)).to_contain_text("Der Server meldet einen Fehler")
    type_ei(page, "DAV-HL-G-2")

    expect(page.get_by_text("Gefunden.")).to_be_visible()
    expect(page.locator(STATE)).to_contain_text("1 Scan wartet")
    assert scanned(stocktake) == ["DAV-HL-G-2"]


def test_logged_out_keeps_the_scans(page: Page, site: str) -> None:
    stocktake = begin()
    user = sign_in(page, site)
    page.goto(f"{site}/inventur/{stocktake.pk}/")
    page.context.clear_cookies(name=settings.SESSION_COOKIE_NAME)

    type_ei(page, "DAV-HL-G-1")

    expect(page.locator(STATE)).to_contain_text("Du bist abgemeldet")
    assert page.evaluate("localStorage.length") == 1
    assert scanned(stocktake) == []

    other = sign_in(page, site, username="andere-person")
    assert other != user
    page.goto(f"{site}/inventur/{stocktake.pk}/")
    expect(page.get_by_text("1 Scans einer anderen Person")).to_be_visible()
    assert scanned(stocktake) == []


def test_scan_after_the_end_stays_visible_until_read(page: Page, site: str) -> None:
    """Ohne Empfang gescannt und inzwischen beendet: Das darf nicht still verschwinden."""
    stocktake = begin()
    sign_in(page, site)
    page.goto(f"{site}/inventur/{stocktake.pk}/")
    page.route("**/scan/", lambda route: route.abort())
    type_ei(page, "DAV-HL-G-1")
    expect(page.locator(STATE)).to_contain_text("1 Scan wartet")
    services.cancel(stocktake, "nur ein Versuch", actor=stocktake.actor)
    page.unroute("**/scan/")

    page.reload()
    expect(page.locator("#inventur-liste")).to_contain_text("zählt nicht mehr")
    page.reload()
    expect(page.locator("#inventur-liste")).to_contain_text("DAV-HL-G-1")
    page.get_by_role("button", name="Verstanden, entfernen").click()

    page.reload()
    expect(page.locator(STATE)).to_have_text("Alles übertragen.")
    assert lines(page) == []


def test_scans_of_an_older_stocktake_are_pointed_out(page: Page, site: str) -> None:
    old = begin()
    sign_in(page, site)
    page.goto(f"{site}/inventur/{old.pk}/")
    page.route("**/scan/", lambda route: route.abort())
    type_ei(page, "DAV-HL-G-1")
    expect(page.locator(STATE)).to_contain_text("1 Scan wartet")
    services.cancel(old, "nur ein Versuch", actor=old.actor)
    page.unroute("**/scan/")
    new = services.start(actor=old.actor)

    page.goto(f"{site}/inventur/{new.pk}/")
    page.get_by_role("link", name="Dort ansehen").click()

    expect(page).to_have_url(f"{site}/inventur/{old.pk}/")
    expect(page.locator("#inventur-liste")).to_contain_text("zählt nicht mehr")


def test_two_phones_at_the_same_time(new_context: CreateContextCallback, site: str) -> None:
    eis = [f"DAV-HL-G-{number}" for number in range(1, 9)]
    stock(*eis)
    stocktake = begin()
    pages = []
    for number in (1, 2):
        page = new_context(viewport=PHONE).new_page()
        sign_in(page, site, username=f"handy-{number}")
        page.goto(f"{site}/inventur/{stocktake.pk}/")
        pages.append(page)

    for ei, back in zip(eis, reversed(eis), strict=True):  # von beiden Enden des Regals
        type_ei(pages[0], ei)
        type_ei(pages[1], back)

    for page in pages:
        expect(page.locator(STATE)).to_have_text("Alles übertragen.")
        expect(page.locator("#inventur-liste li")).to_have_count(8)
    assert scanned(stocktake) == eis


@pytest.mark.parametrize(
    "detector", [NO_DETECTOR, DETECTOR, BROKEN_DETECTOR], ids=["jsQR", "eingebaut", "defekt"]
)
@pytest.mark.browser_context_args(viewport=PHONE)
def test_camera_keeps_running_between_labels(page: Page, site: str, detector: str) -> None:
    stock("DAV-HL-G-1", "DAV-HL-G-2")
    stocktake = begin()
    sign_in(page, site)
    page.add_init_script(detector + CAMERA)
    page.goto(f"{site}/inventur/{stocktake.pk}/")
    show(page, target_url("DAV-HL-G-1"))
    page.get_by_role("button", name="Kamera starten").click()
    expect(page.locator("#inventur-liste li")).to_have_count(1)

    show(page, target_url("DAV-HL-G-2"))
    expect(page.locator("#inventur-liste li")).to_have_count(2)
    expect(page.locator(STATE)).to_have_text("Alles übertragen.")
    page.wait_for_timeout(700)  # dasselbe Etikett bleibt im Bild: kein neuer Eintrag

    expect(page.locator("#inventur-liste li")).to_have_count(2)
    assert scanned(stocktake) == ["DAV-HL-G-1", "DAV-HL-G-2"]
    assert_fits_width(page)
    page.get_by_role("button", name="Kamera beenden").click()
    expect(page.locator("video")).to_be_hidden()


def test_login_card_never_reaches_the_memory(page: Page, site: str) -> None:
    stocktake = begin()
    sign_in(page, site)
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    page.goto(f"{site}/inventur/{stocktake.pk}/")

    for secret in ("PSAGENT-THEKE:geheim", "123/00/456789*1000*2001*2001*01011990"):
        type_ei(page, secret)

    expect(page.get_by_text("Nicht gezählt")).to_have_count(2)
    assert "geheim" not in page.locator("main").inner_text()
    assert page.evaluate("localStorage.length") == 0
    assert not [url for url in requests if url.endswith("/scan/")]


@pytest.mark.browser_context_args(viewport=PHONE, is_mobile=True, has_touch=True)
def test_trainer_adds_size_and_label_right_after_the_scan(page: Page, site: str) -> None:
    stock("DAV-HL-G-1", "DAV-HL-G-2")
    stocktake = begin()
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/inventur/{stocktake.pk}/")
    type_ei(page, "DAV-HL-G-1")
    size = page.get_by_label("Größe für DAV-HL-G-1")
    expect(size).to_be_visible()
    assert_fits_width(page)

    # Ohne Empfang sagt die Zeile, dass nichts gespeichert ist; danach geht es noch einmal.
    page.route("**/groesse/**", lambda route: route.abort())
    size.select_option("M-XL")
    expect(page.get_by_text("Nicht gespeichert")).to_be_visible()
    page.unroute("**/groesse/**")
    size.select_option("L")
    expect(page.get_by_text("Größe L gespeichert.")).to_be_visible()
    page.get_by_role("button", name="Etikett vormerken").click()
    expect(page.get_by_text("Etikett vorgemerkt.")).to_be_visible()

    page.goto(f"{site}/inventur/")
    expect(page.get_by_text("Etiketten zum Drucken vorgemerkt (1)")).to_be_visible()
    assert_fits_width(page)
    page.get_by_role("link", name="Größen nachtragen").click()
    assert_fits_width(page)
    page.get_by_label("DAV-HL-G-2").select_option("S")
    page.get_by_role("button", name="Größen speichern").click()
    expect(page.get_by_text("Alle haben eine Größe.")).to_be_visible()


def test_lender_sees_no_size_field(page: Page, site: str) -> None:
    stock("DAV-HL-G-1")
    stocktake = begin()
    sign_in(page, site)
    page.goto(f"{site}/inventur/{stocktake.pk}/")
    type_ei(page, "DAV-HL-G-1")

    expect(page.get_by_role("button", name="Etikett vormerken")).to_be_visible()
    expect(page.locator("#inventur-liste select")).to_have_count(0)


@pytest.mark.browser_context_args(viewport=PHONE, is_mobile=True, has_touch=True)
def test_close_locks_what_is_missing_and_offers_the_pdf(page: Page, site: str) -> None:
    stock("DAV-HL-G-1", "DAV-HL-G-2")
    stocktake = begin()
    sign_in(page, site, Role.TRAINER)
    page.goto(f"{site}/inventur/{stocktake.pk}/")
    type_ei(page, "DAV-HL-G-1")
    expect(page.locator(STATE)).to_have_text("Alles übertragen.")

    page.goto(f"{site}/inventur/{stocktake.pk}/ergebnis/")
    page.get_by_role("link", name="Inventur abschließen").click()
    expect(page.locator("#missing")).to_contain_text("1 Teil wird als vermisst gesperrt")
    assert_fits_width(page)
    page.get_by_label("Auf allen Handys steht").check()
    page.get_by_role("button", name="Inventur abschließen").click()

    expect(page.get_by_text("Das Protokoll steht fest.")).to_be_visible()
    expect(page.locator("#missing")).to_contain_text("als vermisst gesperrt")
    assert_fits_width(page)
    with page.expect_download() as download:
        page.get_by_role("link", name="Protokoll als PDF").click()
    assert download.value.suggested_filename.endswith(".pdf")
