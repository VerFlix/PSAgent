"""Ende-zu-Ende: Befundfoto zum Kommentar (#219), auf PC, Handy und Tablet.

Künstliche Farbflächen als Fotos. Statt der Kamera bekommt das Feld eine Datei; so arbeitet auch
die Kamera-App am Handy.
"""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from django.test import override_settings
from playwright.sync_api import APIResponse, Browser, FileChooser, Locator, Page, Route, expect

from accounts.models import Role, User
from core.photo_files import MAX_PHOTOS
from inspections import services
from inspections.models import InspectionRound, Outcome, ResultPhoto, ResultPhotoErasure, RoundPhoto
from inventory.models import Part
from inventory.services import create_product
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_counter_camera_e2e import CAMERA, NO_DETECTOR, show
from tests.e2e.test_photos_e2e import assert_loaded
from tests.e2e.test_round_e2e import qualify
from tests.helpers import make_photo
from tests.signing import sign

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


@pytest.fixture
def photo_files(tmp_path: Path) -> list[Path]:
    files = []
    for color in ("red", "blue"):
        files.append(tmp_path / f"{color}.jpg")
        files[-1].write_bytes(make_photo(color, (900, 1200)))
    return files


def start(page: Page, site: str) -> tuple[User, Part, InspectionRound]:
    """Prüfmodus mit einem Teil auf der Liste."""
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    part = create_product({"designation": "Klettergurt Kestrel", "ei": "DAV-HL-G-104"})
    round_ = services.start_round(actor=expert)
    services.collect(round_, part, actor=expert)
    page.goto(f"{site}/pruefung/runde/")
    return expert, part, round_


def box(page: Page) -> Locator:
    """Der Fotokasten, sobald er bedienbar ist: htmx fügt den neuen erst ein und verdrahtet ihn
    20 ms später. Eine Datei, die der Test in dieser Lücke wählt, würde nie hochgeladen."""
    return page.locator(".photo-box:not(.htmx-added, .htmx-added *)")


def thumbs(page: Page) -> Locator:
    return box(page).get_by_role("button", name="groß ansehen")


def sign_outside(round_: InspectionRound, expert: User) -> None:
    # pyHanko signiert mit asyncio; im Testthread läuft schon die Schleife von Playwright.
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(sign, round_, actor=expert).result()


def test_photo_from_round_to_part_page(
    device_page: Page, site: str, photo_files: list[Path]
) -> None:
    page = device_page
    expert, part, round_ = start(page, site)
    red, blue = photo_files
    assert_fits_width(page)

    # Eingaben bleiben stehen, während die Fotos dazukommen und eins wieder verschwindet.
    page.get_by_label("Mangel, sperren").check()
    page.get_by_label("Kommentar (Pflicht").fill("Beinschlaufe links aufgescheuert")
    box(page).get_by_label("Foto auswählen").set_input_files(red)
    expect(thumbs(page)).to_have_count(1)
    box(page).get_by_label("Foto auswählen").set_input_files(blue)
    expect(thumbs(page)).to_have_count(2)
    assert_loaded(thumbs(page).first.get_by_role("img"))
    assert_fits_width(page)

    thumbs(page).first.click()
    dialog = page.get_by_role("dialog")
    assert_loaded(dialog.get_by_role("img"))
    assert_fits_width(page)
    dialog.get_by_role("button", name="Schließen").click()
    expect(dialog).to_have_count(0)

    box(page).get_by_role("button", name="Entfernen: Foto 2").click()
    expect(thumbs(page)).to_have_count(1)
    expect(page.get_by_label("Kommentar (Pflicht")).to_have_value(
        "Beinschlaufe links aufgescheuert"
    )
    expect(page.get_by_label("Mangel, sperren")).to_be_checked()

    page.get_by_role("button", name="Speichern").click()
    expect(page.get_by_role("heading", name="Erfasst (1)")).to_be_visible()
    expect(page.get_by_text("· 1 Foto", exact=True)).to_be_visible()

    # Bis zum Abschluss lassen sich Fotos auch am erfassten Ergebnis ändern.
    page.get_by_text("Ändern", exact=True).click()
    box(page).get_by_label("Foto auswählen").set_input_files(blue)
    expect(page.get_by_text("· 2 Fotos", exact=True)).to_be_visible()
    assert_fits_width(page)
    page.get_by_role("button", name="Runde abschließen").click()
    expect(page.get_by_text("sobald sie signiert ist")).to_be_visible()

    sign_outside(round_, expert)
    page.goto(f"{site}/teile/{part.pk}/")
    photos = page.locator("#zeitleiste").get_by_role("link", name="Befundfoto zu")
    expect(photos).to_have_count(2)
    photos.first.scroll_into_view_if_needed()
    assert_loaded(photos.first.get_by_role("img"))
    assert_fits_width(page)

    photos.first.click()
    expect(page.get_by_role("heading", name="Befundfoto: Klettergurt Kestrel")).to_be_visible()
    assert_loaded(page.get_by_role("img", name="Befundfoto zu"))
    expect(page.get_by_text("Beinschlaufe links aufgescheuert")).to_be_visible()
    assert_fits_width(page)
    page.get_by_role("link", name="Zum Prüfbericht").click()
    expect(page.get_by_role("link", name="Befundfoto zu")).to_have_count(2)
    assert_fits_width(page)


def test_defect_with_photo_still_needs_a_comment(
    page: Page, site: str, photo_files: list[Path]
) -> None:
    start(page, site)
    page.get_by_label("Mangel, sperren").check()
    box(page).get_by_label("Foto auswählen").set_input_files(photo_files[0])
    expect(thumbs(page)).to_have_count(1)

    page.get_by_role("button", name="Speichern").click()

    expect(page.get_by_text("braucht einen Kommentar")).to_be_visible()
    expect(page.get_by_role("heading", name="Erfasst (0)")).to_be_visible()
    expect(thumbs(page)).to_have_count(1)


def test_wrong_file_is_explained(page: Page, site: str, tmp_path: Path) -> None:
    start(page, site)
    (tmp_path / "notiz.pdf").write_bytes(b"%PDF-1.7")
    page.get_by_label("Kommentar (Pflicht").fill("bleibt stehen")

    box(page).get_by_label("Foto auswählen").set_input_files(tmp_path / "notiz.pdf")

    expect(box(page).get_by_role("alert")).to_have_text("notiz.pdf ist kein Foto (JPEG, PNG).")
    expect(page.get_by_label("Kommentar (Pflicht")).to_have_value("bleibt stehen")


def test_saving_waits_for_the_upload_and_brings_a_failed_one_along(
    page: Page, site: str, photo_files: list[Path]
) -> None:
    """Hängt das Hochladen, wartet „Speichern“; bricht es ab, nimmt „Speichern“ das Foto mit."""
    start(page, site)
    page.get_by_label("Mangel, sperren").check()
    page.get_by_label("Kommentar (Pflicht").fill("Naht offen")
    held: list[Route] = []
    page.route("**/teil/*/foto/", lambda route: held.append(route))
    save = page.get_by_role("button", name="Speichern")

    box(page).get_by_label("Foto auswählen").set_input_files(photo_files[0])
    expect(page.get_by_text("Foto wird hochgeladen …")).to_be_visible()
    expect(save).to_be_disabled()
    held[0].abort()
    expect(save).to_be_enabled()
    expect(page.get_by_text("Foto wird hochgeladen …")).to_be_hidden()
    save.click()

    expect(page.get_by_role("heading", name="Erfasst (1)")).to_be_visible()
    expect(page.get_by_text("· 1 Foto", exact=True)).to_be_visible()
    assert RoundPhoto.objects.count() == 1


def test_no_photo_gets_lost_while_the_box_is_busy(
    device_page: Page, site: str, photo_files: list[Path]
) -> None:
    """Läuft am Kasten eine Anfrage, öffnet sich keine Auswahl: Ihr Foto wäre mit ihm weg."""
    page = device_page
    start(page, site)
    red, blue = photo_files
    opened: list[FileChooser] = []
    page.on("filechooser", lambda chooser: opened.append(chooser))
    held: list[Route] = []
    for request in ("**/teil/*/foto/", "**/foto/*/entfernen/"):
        page.route(request, lambda route: held.append(route))
    field = box(page).get_by_label("Foto auswählen")

    def answer() -> None:
        """Lässt die angehaltene Anfrage durch, sobald sie da ist."""
        for _ in range(100):
            if held:
                break
            page.wait_for_timeout(50)
        held.pop().continue_()

    # Während des Hochladens, mit der Tastatur; die Maus sperrt das CSS schon.
    field.focus()
    field.set_input_files(red)
    expect(page.get_by_text("Foto wird hochgeladen …")).to_be_visible()
    page.keyboard.press("Enter")
    page.keyboard.press("Space")
    answer()
    expect(thumbs(page)).to_have_count(1)

    # Während des Entfernens, mit Maus und Tastatur.
    box(page).get_by_role("button", name="Entfernen: Foto 1").click()
    expect(page.locator(".photo-box .htmx-request")).to_have_count(1)
    place = field.bounding_box()
    assert place is not None
    page.mouse.click(place["x"] + place["width"] / 2, place["y"] + place["height"] / 2)
    field.focus()
    page.keyboard.press("Enter")
    answer()
    expect(thumbs(page)).to_have_count(0)
    assert opened == []

    # Danach geht es normal weiter.
    with page.expect_file_chooser() as chooser:
        field.click()
    chooser.value.set_files(blue)
    expect(page.get_by_text("Foto wird hochgeladen …")).to_be_visible()
    answer()
    expect(thumbs(page)).to_have_count(1)
    assert len(opened) == 1


def start_two(page: Page, site: str) -> tuple[User, Part, InspectionRound]:
    """Prüfmodus mit zwei Teilen auf der Liste; zurück kommt das zweite („Bandschlinge“).

    Das erste hat schon ein Ergebnis angekreuzt; ein drittes (EI TST-C) lässt sich noch scannen.
    """
    expert, _, round_ = start(page, site)
    other = create_product({"designation": "Bandschlinge", "ei": "TST-B"})
    services.collect(round_, other, actor=expert)
    create_product({"designation": "Karabiner", "ei": "TST-C"})
    page.reload()
    card(page, "Klettergurt").get_by_label("in Ordnung", exact=True).check()
    return expert, other, round_


def card(page: Page, name: str) -> Locator:
    """Ein Teil unter „Noch ohne Ergebnis“, sobald es bedienbar ist (siehe `box`)."""
    return page.locator("article.round-part:not(.htmx-added *)").filter(has_text=name)


def previews(part: Locator) -> Locator:
    return part.get_by_role("button", name="groß ansehen")


def hold(page: Page, url: str, *, answered: bool = False) -> Callable[[], None]:
    """Hält die Anfrage an `url` an; der Aufruf wartet auf sie und lässt sie durch.

    Mit `answered` hat der Server schon geantwortet, nur im Browser kommt es noch nicht an.
    """
    held: list[tuple[Route, APIResponse | None]] = []
    page.route(url, lambda route: held.append((route, route.fetch() if answered else None)))

    def release() -> None:
        for _ in range(100):
            if held:
                break
            page.wait_for_timeout(50)
        route, response = held.pop(0)
        if response:
            route.fulfill(response=response)
        else:
            route.continue_()

    return release


SAVED = "Erfasst (1)"
SCANNED = "Noch ohne Ergebnis (3)"


@pytest.mark.parametrize("trigger", ["Speichern", "Einscannen", "Kamera"])
def test_open_chooser_keeps_its_photo_when_the_round_is_exchanged(
    device_page: Page, site: str, photo_files: list[Path], trigger: str
) -> None:
    """Speichern oder Scannen tauscht die Runde aus, während bei einem anderen Teil die Auswahl
    offen ist: Das Foto kommt trotzdem an. Die Kamera scannt auch, wenn die Auswahl schon offen ist.
    """
    page = device_page
    if trigger == "Kamera":
        page.add_init_script(NO_DETECTOR + CAMERA)
    _, other, _ = start_two(page, site)
    part = card(page, "Bandschlinge")
    part.get_by_label("Kommentar").fill("Naht prüfen")
    release = hold(page, "**/ergebnis/" if trigger == "Speichern" else "**/scan/", answered=True)

    if trigger == "Speichern":
        card(page, "Klettergurt").get_by_role("button", name="Speichern").click()
    elif trigger == "Einscannen":
        page.get_by_label("EI (tippen").fill("TST-C")
        page.get_by_role("button", name="Hinzufügen").click()
    else:
        page.get_by_role("button", name="Kamera starten").click()
    with page.expect_file_chooser() as chooser:
        part.get_by_label("Foto auswählen").click()
    if trigger == "Kamera":
        show(page, "https://psagent.example.org/q/TST-C")
    release()
    heading = SAVED if trigger == "Speichern" else SCANNED
    expect(page.get_by_role("heading", name=heading)).to_be_visible()
    chooser.value.set_files(photo_files[0])

    expect(previews(part)).to_have_count(1)
    assert_loaded(previews(part).get_by_role("img"))
    expect(part.get_by_label("Kommentar")).to_have_value("Naht prüfen")
    assert RoundPhoto.objects.get().entry.part == other
    assert_fits_width(page)


@pytest.mark.parametrize("first", ["Runde", "Foto"])
def test_upload_during_an_exchange_of_the_round_shows_the_photo(
    page: Page, site: str, photo_files: list[Path], first: str
) -> None:
    """Datei gewählt, bevor die neue Runde da ist: Die Vorschau steht am Ende trotzdem da.

    Der Server hat die Runde schon ohne das Foto geschrieben; `first` kommt zuerst im Browser an.
    """
    start_two(page, site)
    part = card(page, "Bandschlinge")
    exchange = hold(page, "**/ergebnis/", answered=True)
    upload = hold(page, "**/teil/*/foto/")
    card(page, "Klettergurt").get_by_role("button", name="Speichern").click()
    part.get_by_label("Foto auswählen").set_input_files(photo_files[0])
    expect(part.get_by_text("Foto wird hochgeladen …")).to_be_visible()

    if first == "Foto":
        upload()
        expect(previews(part)).to_have_count(1)
    exchange()
    expect(page.get_by_role("heading", name=SAVED)).to_be_visible()
    if first == "Runde":
        expect(part.get_by_text("Foto wird hochgeladen …")).to_be_visible()
        upload()

    expect(previews(part)).to_have_count(1)
    expect(part.get_by_text("Foto wird hochgeladen …")).to_be_hidden()
    assert RoundPhoto.objects.count() == 1
    # Der Kasten geht danach normal weiter.
    part.get_by_label("Foto auswählen").set_input_files(photo_files[1])
    upload()
    expect(previews(part)).to_have_count(2)


def test_failed_upload_survives_an_exchange_of_the_round(
    page: Page, site: str, photo_files: list[Path]
) -> None:
    """Kam ein Foto nicht an, nimmt „Speichern“ es auch nach dem Austausch der Runde noch mit."""
    start_two(page, site)
    part = card(page, "Bandschlinge")
    page.route("**/teil/*/foto/", lambda route: route.abort())
    with page.expect_event("requestfailed"):
        part.get_by_label("Foto auswählen").set_input_files(photo_files[0])
    expect(part.get_by_text("Foto wird hochgeladen …")).to_be_hidden()

    card(page, "Klettergurt").get_by_role("button", name="Speichern").click()
    expect(page.get_by_role("heading", name=SAVED)).to_be_visible()
    part.get_by_label("in Ordnung", exact=True).check()
    part.get_by_role("button", name="Speichern").click()

    expect(page.get_by_role("heading", name="Erfasst (2)")).to_be_visible()
    expect(page.get_by_text("· 1 Foto", exact=True)).to_be_visible()
    assert RoundPhoto.objects.count() == 1


def test_upload_does_not_block_the_chooser_of_another_part(
    page: Page, site: str, photo_files: list[Path]
) -> None:
    _, other, _ = start_two(page, site)
    first, second = card(page, "Klettergurt"), card(page, "Bandschlinge")
    upload = hold(page, "**/teil/*/foto/")
    first.get_by_label("Foto auswählen").set_input_files(photo_files[0])
    expect(first.get_by_text("Foto wird hochgeladen …")).to_be_visible()

    with page.expect_file_chooser() as chooser:
        second.get_by_label("Foto auswählen").click()
    upload()
    expect(previews(first)).to_have_count(1)
    chooser.value.set_files(photo_files[1])
    upload()

    expect(previews(second)).to_have_count(1)
    assert RoundPhoto.objects.filter(entry__part=other).count() == 1


@pytest.mark.parametrize("reason", ["steht nicht mehr auf der Liste", "so viele Fotos wie möglich"])
def test_photo_without_a_field_is_not_lost_silently(
    page: Page, site: str, photo_files: list[Path], reason: str
) -> None:
    """Ein anderes Gerät nahm das Teil von der Liste oder hat genug Fotos gemacht: Es gibt kein Feld
    mehr für die offene Auswahl. Dann sagt ein Hinweis, dass das Foto fehlt."""
    expert, other, round_ = start_two(page, site)
    with page.expect_file_chooser() as chooser:
        card(page, "Bandschlinge").get_by_label("Foto auswählen").click()
    if reason == "steht nicht mehr auf der Liste":
        services.drop(round_, other, actor=expert)
    else:
        for color in ("green", "yellow", "black", "white", "gray")[:MAX_PHOTOS]:
            services.add_photo(round_, other, make_photo(color), "f.jpg", actor=expert)
    card(page, "Klettergurt").get_by_role("button", name="Speichern").click()
    expect(page.get_by_role("heading", name=SAVED)).to_be_visible()
    count = RoundPhoto.objects.count()
    chooser.value.set_files(photo_files[0])

    note = page.locator("#runde").get_by_role("alert")
    expect(note).to_contain_text("Das Foto wurde nicht gespeichert")
    expect(note).to_contain_text(reason)
    expect(note).to_be_in_viewport()
    assert RoundPhoto.objects.count() == count


def test_works_without_javascript(browser: Browser, site: str, photo_files: list[Path]) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    start(page, site)
    page.get_by_label("aussondern", exact=True).check()
    page.get_by_label("Kommentar (Pflicht").fill("Naht gerissen")
    box(page).get_by_label("Foto auswählen").set_input_files(photo_files)
    page.get_by_role("button", name="Speichern").click()

    expect(page.get_by_role("heading", name="Erfasst (1)")).to_be_visible()
    expect(page.get_by_text("· 2 Fotos", exact=True)).to_be_visible()
    page.get_by_text("Ändern", exact=True).click()
    box(page).get_by_role("button", name="Entfernen: Foto 1").click()
    expect(page.get_by_text("· 1 Foto", exact=True)).to_be_visible()
    context.close()


def test_erase_photo_and_see_the_reason_in_the_check(page: Page, site: str) -> None:
    expert, part, round_ = start(page, site)
    services.add_photo(round_, part, make_photo(), "f.jpg", actor=expert)
    services.record_result(round_, part, Outcome.DEFECT, actor=expert, comment="Naht offen")
    services.close_round(round_, actor=expert)
    sign_outside(round_, expert)
    photo = ResultPhoto.objects.get()

    page.goto(f"{site}/pruefung/befundfoto/{photo.pk}/")
    page.get_by_text("Bilddatei löschen").first.click()
    page.get_by_label("Grund").fill("Person im Hintergrund")
    page.get_by_role("button", name="Bilddatei löschen").click()

    expect(page.get_by_text("Grund: Person im Hintergrund")).to_be_visible()
    expect(page.locator("main img")).to_have_count(0)
    assert ResultPhotoErasure.objects.count() == 1
    assert not Path(photo.image.path).exists()

    page.goto(f"{site}/teile/{part.pk}/")
    expect(page.locator("#zeitleiste").get_by_text("Befundfoto am")).to_be_visible()
    page.goto(f"{site}/pruefung/berichte/{round_.pk}/")
    page.get_by_role("button", name="Unverändert?").click()
    expect(page.locator("#check-result")).to_contain_text("Grund: Person im Hintergrund")
