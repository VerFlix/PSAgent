"""Ende-zu-Ende: ein Teil je Bildschirm (#287): Platz am Laptop, Handscanner, Tasten, Kamera.

Ein Handscanner ist für den Browser eine Tastatur: Er tippt die EI ohne Pause und drückt Enter.
Statt der Kamera liefert ein Bild mit QR-Code den Videostrom.
"""

import re
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import segno
from django.test import override_settings
from django.utils import timezone
from playwright.sync_api import Browser, Locator, Page, Route, expect

from inspections import services
from inspections.models import (
    InspectionResult,
    InspectionRound,
    Outcome,
    RoundPhoto,
    RoundState,
)
from inventory import damage_photos
from inventory.models import EventKind, Part
from inventory.photos import save_photo
from inventory.services import create_product, record_event
from tests.e2e.conftest import assert_fits_width
from tests.e2e.test_photos_e2e import assert_loaded
from tests.e2e.test_result_photos_e2e import box, thumbs
from tests.e2e.test_round_e2e import COMMENT, FIELD, QR, open_part, start_with, title
from tests.helpers import make_photo

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

FIRST, SECOND = "DAV-HL-G-12", "DAV-HL-G-32"


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


def scan(page: Page, code: str) -> None:
    """Wie ein Handscanner: alle Zeichen samt Enter ohne Pause (in einem Aufruf, sonst kann der Test
    selbst vor dem Enter stocken)."""
    page.keyboard.type(f"{code}\n")


def outcome(page: Page, name: str) -> Locator:
    return page.get_by_role("radio", name=name)


def expect_no_choice(page: Page) -> None:
    for name in ("in Ordnung", "Mangel, sperren", "aussondern"):
        expect(outcome(page, name)).not_to_be_checked()


def part_of(ei: str) -> Part:
    return Part.objects.get(components__ei=ei)


# --- Platz ---


# Von 768 px bleiben mit Tabs, Adresszeile und Taskleiste gut 600 übrig (wie in #286).
@pytest.mark.parametrize("height", [768, 625])
def test_locked_part_with_photos_fits_a_laptop(page: Page, site: str, height: int) -> None:
    page.set_viewport_size({"width": 1366, "height": height})
    expert = start_with(page, site, FIRST, SECOND)
    part = part_of(FIRST)
    save_photo(part, make_photo("green"), "e.jpg", actor=None)
    for color in ("red", "blue"):
        damage_photos.add_draft(part, make_photo(color), "f.jpg", actor=expert)
    record_event(
        part,
        EventKind.LOCKED,
        actor=expert,
        comment="Naht am Anseilring aufgescheuert, vermutlich an einer Felskante; bitte prüfen",
    )
    assert damage_photos.attach(part, actor=expert) == ""

    page.reload()

    assert_loaded(page.get_by_role("link", name="Schadensfoto zu").first.get_by_role("img"))
    visible = [
        page.get_by_role("button", name="Speichern und weiter"),
        *(page.locator(".choice").nth(index) for index in range(3)),
    ]
    if height == 768:
        visible += [page.get_by_label(COMMENT), page.get_by_text("Foto auswählen")]
    for element in visible:
        expect(element).to_be_in_viewport(ratio=1)
    assert page.evaluate("window.scrollY") == 0
    # Nichts davon liegt unter der Leiste mit „Speichern und weiter“.
    bar = page.locator(".save-bar").bounding_box()
    assert bar is not None
    for element in visible[1:]:
        place = element.bounding_box()
        assert place is not None and place["y"] + place["height"] <= bar["y"]


def test_one_part_on_devices(device_page: Page, site: str, tmp_path: Path) -> None:
    """Immer genau ein Teil, mit Vorgeschichte und Befundfoto; „Speichern“ ohne Scrollen."""
    page = device_page
    expert = start_with(page, site, FIRST, SECOND)
    record_event(part_of(FIRST), EventKind.LOCKED, actor=expert, comment="Schnalle klemmt")
    record_event(part_of(FIRST), EventKind.UNLOCKED, actor=expert, comment="Schnalle geölt")
    page.reload()

    expect(page.locator("form.result-form")).to_have_count(1)
    expect(page.get_by_role("button", name="Speichern und weiter")).to_be_in_viewport(ratio=1)
    page.get_by_text("Vorgeschichte (").click()
    expect(page.get_by_text("Schnalle klemmt")).to_be_visible()
    assert_fits_width(page)

    (tmp_path / "befund.jpg").write_bytes(make_photo("red", (900, 1200)))
    outcome(page, "Mangel, sperren").check()
    page.get_by_label(COMMENT).fill("Schnalle klemmt wieder")
    box(page).get_by_label("Foto auswählen").set_input_files(tmp_path / "befund.jpg")
    expect(thumbs(page)).to_have_count(1)
    assert_fits_width(page)
    page.get_by_role("button", name="Speichern und weiter").click()

    expect(title(page)).to_contain_text(SECOND)
    expect(title(page)).to_be_in_viewport()
    expect(title(page)).to_be_focused()  # Vorleseprogramme nennen das neue Teil
    expect(thumbs(page)).to_have_count(0)
    page.get_by_role("link", name="Alle Teile").click()
    expect(page.get_by_text("· 1 Foto", exact=True)).to_be_visible()
    assert_fits_width(page)


# --- Handscanner ---


@pytest.mark.parametrize("focus", ["Überschrift", "Ergebnis", "Speichern", "Kommentar", "Datum"])
def test_scan_outside_the_field_opens_the_part(page: Page, site: str, focus: str) -> None:
    """Ziffern der EI wählen nichts, Enter speichert nichts, Eingaben bleiben (#269)."""
    start_with(page, site, FIRST, SECOND)
    if focus != "Überschrift":
        outcome(page, "Mangel, sperren").check()
        page.get_by_label(COMMENT).fill("Naht offen")
    due = page.get_by_label("Nächste Prüfung").input_value()
    if focus == "Speichern":
        page.get_by_role("button", name="Speichern und weiter").focus()
    elif focus == "Kommentar":
        page.get_by_label(COMMENT).focus()
    elif focus == "Datum":
        page.get_by_label("Nächste Prüfung").focus()
    elif focus == "Ergebnis":
        outcome(page, "Mangel, sperren").focus()

    scan(page, SECOND)

    expect(title(page)).to_contain_text(SECOND)
    expect_no_choice(page)
    expect(page.get_by_text("0 von 2 erfasst")).to_be_visible()
    scan(page, f"{QR}{FIRST}")
    expect(title(page)).to_contain_text(FIRST)
    expect(page.get_by_label("Nächste Prüfung")).to_have_value(due)
    if focus == "Überschrift":
        expect_no_choice(page)
        expect(page.get_by_label(COMMENT)).to_have_value("")
    else:
        expect(outcome(page, "Mangel, sperren")).to_be_checked()
        expect(page.get_by_label(COMMENT)).to_have_value("Naht offen")
    assert not InspectionResult.objects.exists()


def test_scan_adds_an_unlisted_part_and_reports_an_unknown_one(page: Page, site: str) -> None:
    start_with(page, site, FIRST)
    create_product({"designation": "Teil im Regal", "ei": SECOND})

    scan(page, SECOND)
    expect(title(page)).to_contain_text(SECOND)
    expect(page.get_by_text("Teil 2 von 2 · 0 von 2 erfasst")).to_be_visible()

    page.get_by_label(COMMENT).fill("Etikett neu")
    scan(page, "TST-GIBTS-NICHT-123")
    expect(page.get_by_text("EI „TST-GIBTS-NICHT-123“ ist unbekannt.")).to_be_visible()
    expect(title(page)).to_contain_text(SECOND)
    expect(page.get_by_label(COMMENT)).to_have_value("Etikett neu")
    expect(page.get_by_label(FIELD)).to_have_value("")
    expect_no_choice(page)

    # Von Hand getippt und vertan: Der nächste Scan überschreibt die falsche EI.
    page.get_by_label(FIELD).focus()
    page.keyboard.type("DAV-HL-G-99", delay=70)
    page.keyboard.press("Enter")
    expect(page.get_by_text("EI „DAV-HL-G-99“ ist unbekannt.")).to_be_visible()
    expect(page.get_by_label(FIELD)).to_be_focused()
    scan(page, FIRST)
    expect(title(page)).to_contain_text(FIRST)


@pytest.mark.parametrize("focus", ["Überschrift", "Ergebnis", "Kommentar"])
def test_halting_scan_still_opens_the_part(page: Page, site: str, focus: str) -> None:
    """Der Scanner stockt mitten in der EI und vor dem Enter (Funk, ausgelasteter PC)."""
    start_with(page, site, FIRST, SECOND)
    outcome(page, "Mangel, sperren").check()
    page.get_by_label(COMMENT).fill("Naht offen")
    if focus == "Überschrift":
        title(page).focus()
    elif focus == "Ergebnis":
        outcome(page, "Mangel, sperren").focus()

    for text in ("DAV-HL-G-3", "2", "\n"):
        page.keyboard.type(text)
        page.wait_for_timeout(250)

    expect(title(page)).to_contain_text(SECOND)
    assert not InspectionResult.objects.exists()
    scan(page, FIRST)
    expect(outcome(page, "Mangel, sperren")).to_be_checked()
    expect(page.get_by_label(COMMENT)).to_have_value("Naht offen")


@pytest.mark.parametrize("label", [COMMENT, "Nächste Prüfung"])
def test_unrecognised_scan_never_saves(page: Page, site: str, label: str) -> None:
    """Sehr langsame Scanner sehen aus wie getippt. Ihr Enter speichert trotzdem nie."""
    start_with(page, site, FIRST, SECOND)
    outcome(page, "in Ordnung").check()
    page.get_by_label(label).focus()

    page.keyboard.type(f"{SECOND}\n", delay=80)
    page.wait_for_timeout(200)

    expect(title(page)).to_contain_text(FIRST)
    expect(page.get_by_role("button", name="Speichern und weiter")).to_be_focused()
    assert not InspectionResult.objects.exists()


def test_unrecognised_scan_never_cancels_the_round(page: Page, site: str) -> None:
    start_with(page, site, FIRST)
    page.goto(f"{site}/pruefung/runde/?ansicht=liste")
    page.get_by_text("Runde abbrechen").click()
    page.get_by_label("Grund").focus()

    page.keyboard.type(f"{SECOND}\n", delay=80)

    expect(page.get_by_role("button", name="Abbrechen")).to_be_focused()
    assert InspectionRound.objects.get().state() == RoundState.OPEN


@pytest.mark.parametrize("focus", ["Überschrift", "Speichern", "Kommentar", "langsam"])
def test_scanner_with_two_enters_saves_nothing(page: Page, site: str, focus: str) -> None:
    """Manche Handscanner schicken CR und LF. Das zweite Enter speichert nicht das alte Teil."""
    start_with(page, site, FIRST, SECOND)
    outcome(page, "in Ordnung").check()
    if focus == "Überschrift":
        title(page).focus()
    elif focus == "Speichern":
        page.get_by_role("button", name="Speichern und weiter").focus()
    else:
        page.get_by_label(COMMENT).focus()

    page.keyboard.type(f"{SECOND}\n\n", delay=60 if focus == "langsam" else 0)
    page.wait_for_timeout(300)

    expect(title(page)).to_contain_text(FIRST if focus == "langsam" else SECOND)
    assert not InspectionResult.objects.exists()


def test_scan_right_after_saving_wins(page: Page, site: str) -> None:
    """Der Scan kommt, bevor die Antwort auf „Speichern“ da ist: Er zeigt danach sein Teil."""
    start_with(page, site, FIRST, "DAV-HL-G-20", SECOND)
    held: list[Route] = []
    page.route("**/ergebnis/", lambda route: held.append(route))
    outcome(page, "in Ordnung").check()
    page.get_by_role("button", name="Speichern und weiter").click()
    scan(page, SECOND)
    page.wait_for_timeout(200)

    [saving] = held
    saving.continue_()

    expect(title(page)).to_contain_text(SECOND)
    expect(page.get_by_text("1 von 3 erfasst")).to_be_visible()
    assert InspectionResult.objects.get().part == part_of(FIRST)


THIRD, FOURTH = "DAV-HL-G-40", "DAV-HL-G-50"


def answer_one_by_one(page: Page, held: list[Route], count: int) -> None:
    """Lässt genau `count` angehaltene Anfragen nacheinander durch. Die nächste schickt die Seite
    erst nach der Antwort auf die vorige; darauf wartet die Funktion, statt Pausen zu zählen."""
    for number in range(1, count + 1):
        deadline = time.monotonic() + 15
        while not held:
            assert time.monotonic() < deadline, f"Anfrage {number} von {count} kam nicht"
            page.wait_for_timeout(20)
        held.pop(0).continue_()


@pytest.mark.parametrize("focus", ["Überschrift", "Scanfeld", "Kommentar"])
def test_last_of_several_scans_wins(page: Page, site: str, focus: str) -> None:
    """Weitere Scans kommen, bevor der erste beantwortet ist (langsames Netz): Keiner geht verloren,
    und zu sehen ist das Teil, das zuletzt in der Hand war."""
    start_with(page, site, FIRST)
    for ei in (SECOND, THIRD, FOURTH):
        create_product({"designation": f"Teil {ei}", "ei": ei})
    held: list[Route] = []
    page.route("**/scan/", lambda route: held.append(route))
    if focus != "Überschrift":
        page.get_by_label(FIELD if focus == "Scanfeld" else COMMENT).focus()

    for ei in (SECOND, THIRD, SECOND, FOURTH):
        scan(page, ei)
        page.wait_for_timeout(200)
    answer_one_by_one(page, held, 4)

    expect(title(page)).to_contain_text(FOURTH)
    expect(page.get_by_text("Teil 4 von 4 · 0 von 4 erfasst")).to_be_visible()
    expect(page.get_by_label(FIELD)).to_have_value("")
    expect_no_choice(page)


@pytest.mark.parametrize("click", ["Doppelklick", "Speichern", "Alle Teile"])
def test_scan_wins_over_a_click_while_waiting(page: Page, site: str, click: str) -> None:
    """Ein Klick, während die Antwort noch aussteht, hält den Scan dahinter nicht auf: Sein Knopf
    ist nach der Antwort nicht mehr auf der Seite, und htmx bliebe an ihm hängen."""
    start_with(page, site, FIRST, SECOND, THIRD, FOURTH)
    save = page.get_by_role("button", name="Speichern und weiter")
    held: list[Route] = []
    page.route(re.compile(r"/(ergebnis|scan)/$|ansicht=liste"), lambda route: held.append(route))
    outcome(page, "in Ordnung").check()
    page.get_by_label("Kommentar").fill("Etikett neu")
    if click == "Doppelklick":
        save.dblclick()
    else:
        scan(page, SECOND)
        page.wait_for_timeout(200)
        (save if click == "Speichern" else page.get_by_role("link", name=click)).click()
    scan(page, THIRD)
    answer_one_by_one(page, held, 2)  # Der zweite Klick oder der Klick nach dem Scan zählt nicht.
    expect(title(page)).to_contain_text(THIRD)

    page.unroute_all()
    scan(page, FOURTH)
    expect(title(page)).to_contain_text(FOURTH)
    scan(page, FIRST)
    expect(title(page)).to_contain_text(FIRST)
    if click == "Doppelklick":
        expect(page.get_by_text("Schon erfasst")).to_be_visible()
        assert InspectionResult.objects.get().part == part_of(FIRST)
    else:
        # Nicht gespeichert, aber auch nicht verloren.
        expect(page.get_by_text("Eingaben von vorhin, noch nicht gespeichert.")).to_be_visible()
        expect(page.get_by_label("Kommentar")).to_have_value("Etikett neu")
        assert not InspectionResult.objects.exists()


def test_lost_connection_is_reported(page: Page, site: str) -> None:
    """Ohne Antwort bleibt das vorige Teil stehen. Das muss zu sehen sein, wenn man schon das
    nächste in der Hand hat."""
    start_with(page, site, FIRST, SECOND)
    page.route("**/scan/", lambda route: route.abort())
    alert = page.get_by_text("Zu sehen ist noch das Teil von vorher.")
    expect(alert).to_be_hidden()

    scan(page, SECOND)
    expect(alert).to_be_visible()
    expect(alert).to_be_in_viewport()
    expect(title(page)).to_contain_text(FIRST)

    page.unroute_all()
    page.route("**/scan/", lambda route: route.fulfill(status=500))
    scan(page, SECOND)
    page.wait_for_timeout(200)
    expect(alert).to_be_visible()

    page.unroute_all()
    scan(page, SECOND)
    expect(title(page)).to_contain_text(SECOND)
    expect(alert).to_be_hidden()


def test_saving_works_again_after_a_lost_connection(page: Page, site: str) -> None:
    start_with(page, site, FIRST, SECOND)
    page.route("**/ergebnis/", lambda route: route.abort())
    outcome(page, "in Ordnung").check()
    save = page.get_by_role("button", name="Speichern und weiter")
    with page.expect_event("requestfailed"):
        save.click()
    page.wait_for_timeout(200)
    expect(title(page)).to_contain_text(FIRST)

    page.unroute_all()
    save.click()

    expect(title(page)).to_contain_text(SECOND)
    assert InspectionResult.objects.get().part == part_of(FIRST)


def test_answer_leaves_a_half_typed_ei_alone(page: Page, site: str) -> None:
    """Die Antwort auf den ersten Scan kommt, während die nächste EI von Hand getippt wird."""
    start_with(page, site, FIRST, SECOND, THIRD)
    held: list[Route] = []
    page.route("**/scan/", lambda route: held.append(route))
    page.get_by_label(FIELD).focus()
    scan(page, SECOND)
    page.keyboard.type("DAV-HL", delay=60)
    [first] = held
    first.continue_()
    expect(title(page)).to_contain_text(SECOND)

    page.keyboard.type("-G-40", delay=60)
    page.unroute_all()
    page.keyboard.press("Enter")

    expect(title(page)).to_contain_text(THIRD)


def test_empty_scan_field_is_refused_in_the_browser(page: Page, site: str) -> None:
    start_with(page, site, FIRST)
    sent: list[str] = []
    page.on("request", lambda request: sent.append(request.url))

    page.get_by_role("button", name="Öffnen").click()

    expect(page.get_by_label(FIELD)).to_be_focused()
    assert not sent


# --- Tasten ---


def test_keys_choose_and_a_separate_enter_saves(page: Page, site: str) -> None:
    start_with(page, site, FIRST, SECOND, "DAV-HL-G-40")
    save = page.get_by_role("button", name="Speichern und weiter")

    page.keyboard.press("Enter")  # ohne Wahl
    page.keyboard.press("3")
    expect(outcome(page, "aussondern")).to_be_checked()
    page.keyboard.press("1")
    expect(outcome(page, "in Ordnung")).to_be_checked()
    assert not InspectionResult.objects.exists()
    page.keyboard.press("Enter")

    expect(title(page)).to_contain_text(SECOND)
    expect_no_choice(page)
    page.keyboard.press("2")
    expect(outcome(page, "Mangel, sperren")).to_be_checked()
    page.keyboard.press("Enter")  # Der Kommentar fehlt: Der Browser springt hin.
    expect(page.get_by_label(COMMENT)).to_be_focused()
    page.keyboard.type("Naht offen, 3 cm", delay=70)  # von Hand: Ziffern sind Text
    page.keyboard.press("Enter")  # aus dem Kommentar zum Knopf
    expect(save).to_be_focused()
    assert InspectionResult.objects.count() == 1
    page.wait_for_timeout(200)
    page.keyboard.press("Enter")
    expect(title(page)).to_contain_text("DAV-HL-G-40")

    page.keyboard.press("3")
    expect(outcome(page, "aussondern")).to_be_checked()
    page.keyboard.press("Enter")
    expect(page.get_by_label(COMMENT)).to_be_focused()
    page.keyboard.type("Zu alt", delay=70)
    page.keyboard.press("Enter")
    expect(save).to_be_focused()
    page.wait_for_timeout(200)
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="Alle Teile haben ein Ergebnis")).to_be_visible()

    results = {r.part.name: (r.outcome, r.comment) for r in InspectionResult.objects.all()}
    assert results == {
        f"Teil {FIRST}": (Outcome.PASSED, ""),
        f"Teil {SECOND}": (Outcome.DEFECT, "Naht offen, 3 cm"),
        "Teil DAV-HL-G-40": (Outcome.RETIRE, "Zu alt"),
    }


def test_enter_does_not_save_restored_entries(page: Page, site: str) -> None:
    """Wiederhergestellte Eingaben brauchen eine neue Wahl oder den Knopf, kein bloßes Enter."""
    start_with(page, site, FIRST, SECOND)
    page.keyboard.press("1")
    expect(outcome(page, "in Ordnung")).to_be_checked()
    open_part(page, SECOND)
    open_part(page, FIRST)
    expect(page.get_by_text("Eingaben von vorhin, noch nicht gespeichert.")).to_be_visible()

    page.keyboard.press("Enter")
    page.wait_for_timeout(300)

    expect(title(page)).to_contain_text(FIRST)
    assert not InspectionResult.objects.exists()
    page.get_by_role("button", name="Speichern und weiter").click()
    expect(title(page)).to_contain_text(SECOND)
    assert InspectionResult.objects.get().outcome == Outcome.PASSED


# --- Kamera ---

# Der Videostrom kommt aus einer Zeichenfläche; `show(…)` hält ein Etikett „vor die Kamera“.
CAMERA = """
(() => {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 400;
  const context = canvas.getContext("2d");
  let label = null;
  const draw = () => {
    context.fillStyle = "white";
    context.fillRect(0, 0, 400, 400);
    if (label) context.drawImage(label, 40, 40, 320, 320);
  };
  window.show = async (src) => {
    label = null;
    if (!src) return;
    const image = new Image();
    image.src = src;
    await image.decode();
    label = image;
  };
  navigator.mediaDevices.getUserMedia = async () => {
    window.setInterval(draw, 50);
    draw();
    return canvas.captureStream(20);
  };
})()
"""


def hold_up(page: Page, ei: str | None) -> None:
    code = segno.make(f"{QR}{ei}", error="m").png_data_uri(scale=6, border=2) if ei else None
    page.evaluate("(src) => window.show(src)", code)


def test_camera_opens_the_part_and_keeps_running(device_page: Page, site: str) -> None:
    page = device_page
    page.add_init_script(CAMERA)
    start_with(page, site, FIRST, SECOND, "DAV-HL-G-40")

    page.get_by_role("button", name="Kamera starten").click()
    expect(page.get_by_text("Kamera läuft")).to_be_visible()
    hold_up(page, SECOND)
    expect(title(page)).to_contain_text(SECOND)
    expect(title(page)).to_be_in_viewport()
    expect(page.locator("#camera")).to_be_in_viewport()  # zum Zielen auf das nächste Teil
    expect(page.get_by_role("button", name="Speichern und weiter")).to_be_in_viewport(ratio=1)
    assert_fits_width(page)

    # Das Etikett bleibt im Bild: Beim Tippen kommt das Teil nicht neu, und nach dem Speichern
    # springt die Ansicht nicht zurück.
    outcome(page, "in Ordnung").check()
    page.get_by_label(COMMENT).fill("Etikett")
    page.wait_for_timeout(3500)
    expect(page.get_by_label(COMMENT)).to_be_focused()
    page.get_by_role("button", name="Speichern und weiter").click()
    expect(title(page)).to_contain_text("DAV-HL-G-40")
    page.wait_for_timeout(1000)
    expect(title(page)).to_contain_text("DAV-HL-G-40")

    hold_up(page, FIRST)
    expect(title(page)).to_contain_text(FIRST)
    page.get_by_role("button", name="Kamera beenden").click()
    expect(page.locator("#camera")).to_be_hidden()


@pytest.mark.parametrize("device_page", ["Handy"], indirect=True)
def test_camera_tries_again_after_a_lost_connection(device_page: Page, site: str) -> None:
    """Das Etikett bleibt im Bild, bis die Verbindung wieder da ist."""
    page = device_page
    page.add_init_script(CAMERA)
    start_with(page, site, FIRST, SECOND)
    page.route("**/scan/", lambda route: route.abort())
    page.get_by_role("button", name="Kamera starten").click()
    expect(page.get_by_text("Kamera läuft")).to_be_visible()
    hold_up(page, SECOND)
    expect(page.get_by_text("Zu sehen ist noch das Teil von vorher.")).to_be_visible()
    assert_fits_width(page)

    page.unroute_all()

    expect(title(page)).to_contain_text(SECOND)


@pytest.mark.parametrize("device_page", ["Handy"], indirect=True)
def test_camera_reads_the_next_label_before_the_answer(device_page: Page, site: str) -> None:
    """Zwei Etiketten kurz nacheinander: Das zweite gilt und lässt sich auch später wieder lesen."""
    page = device_page
    page.add_init_script(CAMERA)
    start_with(page, site, FIRST, SECOND, THIRD)
    held: list[Route] = []
    page.route("**/scan/", lambda route: held.append(route))
    page.get_by_role("button", name="Kamera starten").click()
    expect(page.get_by_text("Kamera läuft")).to_be_visible()

    for ei in (SECOND, THIRD):
        hold_up(page, ei)
        expect(page.get_by_label(FIELD)).to_have_value(f"{QR}{ei}")
    hold_up(page, None)
    answer_one_by_one(page, held, 2)
    expect(title(page)).to_contain_text(THIRD)

    page.unroute_all()
    hold_up(page, SECOND)
    expect(title(page)).to_contain_text(SECOND)
    hold_up(page, THIRD)
    expect(title(page)).to_contain_text(THIRD)


# --- Befundfotos beim Wechsel des Teils ---
# Wechselt das Teil, während die Fotoauswahl offen ist oder ein Foto noch hochlädt, gehört das Foto
# weiter zu seinem Teil. Es darf nie still verschwinden.

SAVED = f"Foto zu Teil {FIRST} EI {FIRST} gespeichert."


@pytest.fixture
def finding(tmp_path: Path) -> Path:
    path = tmp_path / "befund.jpg"
    path.write_bytes(make_photo("red", (900, 1200)))
    return path


def photo_status(page: Page) -> Locator:
    return page.locator("#photo-status")


def photo_parts() -> list[str]:
    return [photo.entry.part.name for photo in RoundPhoto.objects.select_related("entry__part")]


@pytest.mark.parametrize("trigger", ["Speichern", "Scan", "Kamera"])
def test_photo_chosen_after_the_part_changed(
    device_page: Page, site: str, finding: Path, trigger: str
) -> None:
    """Die Auswahl ist offen, das Teil wechselt, dann erst kommt das Foto."""
    page = device_page
    page.add_init_script(CAMERA)
    start_with(page, site, FIRST, SECOND)
    held: list[Route] = []
    if trigger == "Kamera":
        page.get_by_role("button", name="Kamera starten").click()
        expect(page.get_by_text("Kamera läuft")).to_be_visible()
    else:
        page.route(re.compile("/(ergebnis|scan)/$"), lambda route: held.append(route))
    if trigger == "Speichern":
        outcome(page, "in Ordnung").check()
        page.get_by_role("button", name="Speichern und weiter").click()
    elif trigger == "Scan":
        scan(page, SECOND)
    with page.expect_file_chooser() as chooser:
        box(page).get_by_text("Foto auswählen").click()
    if trigger == "Kamera":
        hold_up(page, SECOND)
    else:
        page.wait_for_timeout(200)
        held.pop().continue_()
        page.unroute_all()
    expect(title(page)).to_contain_text(SECOND)

    chooser.value.set_files(finding)

    expect(photo_status(page)).to_have_text(SAVED)
    expect(thumbs(page)).to_have_count(0)
    assert_fits_width(page)
    assert photo_parts() == [f"Teil {FIRST}"]
    open_part(page, FIRST)
    expect(thumbs(page)).to_have_count(1)
    expect(photo_status(page)).to_be_empty()


def test_scan_during_an_upload_keeps_the_photo(page: Page, site: str, finding: Path) -> None:
    """Das laufende Hochladen geht weiter, ohne ein zweites Mal zu senden."""
    start_with(page, site, FIRST, SECOND)
    held: list[Route] = []
    page.route("**/teil/*/foto/", lambda route: held.append(route))
    box(page).get_by_label("Foto auswählen").set_input_files(finding)
    expect(page.get_by_text("Foto wird hochgeladen …")).to_be_visible()

    scan(page, SECOND)
    expect(title(page)).to_contain_text(SECOND)
    expect(photo_status(page)).to_have_text(f"Foto zu Teil {FIRST} EI {FIRST} wird gespeichert …")
    # Zurück beim Teil, bevor die Antwort da ist: Das Foto erscheint dann im Kasten.
    scan(page, FIRST)
    expect(title(page)).to_contain_text(FIRST)
    expect(thumbs(page)).to_have_count(0)
    held.pop().continue_()

    expect(photo_status(page)).to_have_text(SAVED)
    expect(thumbs(page)).to_have_count(1)
    assert photo_parts() == [f"Teil {FIRST}"] and not held
    box(page).get_by_role("button", name="Entfernen: Foto 1").click()  # htmx kennt den Kasten
    expect(thumbs(page)).to_have_count(0)


def test_failed_upload_is_sent_again_or_reported(page: Page, site: str, finding: Path) -> None:
    start_with(page, site, FIRST, SECOND, "DAV-HL-G-40")
    held: list[Route] = []
    page.route("**/teil/*/foto/", lambda route: held.append(route))

    def upload() -> None:
        box(page).get_by_label("Foto auswählen").set_input_files(finding)
        expect(page.get_by_text("Foto wird hochgeladen …")).to_be_visible()

    # Abgebrochen, während das nächste Teil schon zu sehen ist: Die Meldung bleibt, auch beim
    # übernächsten Teil, bis das Teil wieder offen ist.
    upload()
    scan(page, SECOND)
    expect(title(page)).to_contain_text(SECOND)
    held.pop().abort()
    failed = f"Foto zu Teil {FIRST} EI {FIRST} nicht gespeichert. Bitte dort noch einmal auswählen."
    expect(photo_status(page)).to_have_text(failed)
    scan(page, "DAV-HL-G-40")
    expect(title(page)).to_contain_text("DAV-HL-G-40")
    expect(photo_status(page)).to_have_text(failed)
    scan(page, FIRST)
    expect(title(page)).to_contain_text(FIRST)
    expect(photo_status(page)).to_be_empty()

    # Vor dem Scan gescheitert: Das Foto steht noch im Feld und geht beim Wechsel noch einmal los.
    upload()
    held.pop().abort()
    expect(page.get_by_text("Foto wird hochgeladen …")).to_be_hidden()
    scan(page, SECOND)
    expect(title(page)).to_contain_text(SECOND)
    page.wait_for_timeout(200)
    held.pop().continue_()
    expect(photo_status(page)).to_have_text(SAVED)
    assert photo_parts() == [f"Teil {FIRST}"]


def test_saving_brings_the_photo_only_once(page: Page, site: str, finding: Path) -> None:
    """Ein gescheitertes Foto geht mit „Speichern“ mit, danach nicht noch einmal."""
    start_with(page, site, FIRST, SECOND)
    sent: list[Route] = []

    def refuse(route: Route) -> None:
        sent.append(route)
        route.abort()

    page.route("**/teil/*/foto/", refuse)
    box(page).get_by_label("Foto auswählen").set_input_files(finding)
    expect(page.get_by_text("Foto wird hochgeladen …")).to_be_hidden()
    outcome(page, "in Ordnung").check()
    page.get_by_role("button", name="Speichern und weiter").click()

    expect(title(page)).to_contain_text(SECOND)
    page.wait_for_timeout(200)
    expect(photo_status(page)).to_be_empty()
    assert len(sent) == 1 and photo_parts() == [f"Teil {FIRST}"]


def test_refused_photo_is_explained(page: Page, site: str, tmp_path: Path) -> None:
    start_with(page, site, FIRST, SECOND)
    (tmp_path / "notiz.pdf").write_bytes(b"%PDF-1.7")
    with page.expect_file_chooser() as chooser:
        box(page).get_by_text("Foto auswählen").click()
    scan(page, SECOND)
    expect(title(page)).to_contain_text(SECOND)

    chooser.value.set_files(tmp_path / "notiz.pdf")

    expect(photo_status(page)).to_have_text(
        f"Foto zu Teil {FIRST} EI {FIRST} nicht gespeichert: notiz.pdf ist kein Foto (JPEG, PNG)."
    )
    assert photo_parts() == []


# --- Runde anderswo beendet ---


@pytest.mark.parametrize("link", ["Alle Teile", "Weiter prüfen", "Ändern"])
def test_round_closed_elsewhere_reloads_the_page(page: Page, site: str, link: str) -> None:
    """Inzwischen in einem anderen Tab beendet: ganze Seite neu, nicht Seite in Seite."""
    expert = start_with(page, site, FIRST, SECOND)
    round_ = InspectionRound.objects.get()
    services.record_result(round_, part_of(FIRST), Outcome.RETIRE, actor=expert, comment="Alt")
    if link != "Alle Teile":
        page.goto(f"{site}/pruefung/runde/?ansicht=liste")
    services.cancel_round(round_, actor=expert, comment="Doppelt begonnen")

    page.get_by_role("link", name=link).first.click()

    expect(page.get_by_text("Keine offene Prüfungsrunde.")).to_be_visible()
    expect(page.get_by_role("heading", name="Prüfmodus")).to_have_count(1)
    expect(page.get_by_role("banner")).to_have_count(1)


# --- Ohne JavaScript ---


def test_round_without_javascript(browser: Browser, site: str) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    expert = start_with(page, site, FIRST)
    create_product({"designation": "Teil im Regal", "ei": SECOND})

    page.get_by_label(FIELD).fill(SECOND)
    page.get_by_role("button", name="Öffnen").click()
    expect(title(page)).to_contain_text(SECOND)
    outcome(page, "in Ordnung").check()
    page.get_by_role("button", name="Speichern und weiter").click()
    expect(title(page)).to_contain_text(FIRST)
    page.get_by_role("link", name="Alle Teile").click()
    page.get_by_role("button", name=f"Von der Liste nehmen: Teil {FIRST}").click()
    expect(page.get_by_role("heading", name="Alle Teile haben ein Ergebnis")).to_be_visible()
    page.get_by_role("link", name="Ändern").click()
    outcome(page, "Mangel, sperren").check()
    page.get_by_label(COMMENT).fill("Doch ein Riss")
    page.get_by_role("button", name="Änderung speichern").click()
    expect(page.get_by_text("(geändert)")).to_be_visible()
    page.get_by_role("button", name="Runde abschließen").click()

    expect(page.get_by_text("sobald sie signiert ist")).to_be_visible()
    round_ = InspectionRound.objects.get(inspector=expert)
    assert round_.state() == RoundState.CLOSED
    assert [r.outcome for r in round_.current_results()] == [Outcome.DEFECT]


def test_last_inspection_is_shown(page: Page, site: str) -> None:
    """„Letzte Prüfung“ kommt aus der letzten wirksamen Prüfung, nicht aus der offenen Runde."""
    start_with(page, site, FIRST)
    today = timezone.localdate()
    legacy = services.start_round(actor=None, inspector_name="Mika Beispiel")
    services.record_result(
        legacy, part_of(FIRST), Outcome.PASSED, actor=None, next_due=today.replace(year=2020)
    )
    services.close_round(legacy, actor=None)
    services.adopt_legacy_round(legacy)

    page.reload()

    facts = page.locator(".round-facts")
    expect(facts).to_contain_text(f"Letzte Prüfung: {today:%d.%m.%Y}, in Ordnung")
    expect(facts).to_contain_text("überfällig seit")
