"""Ende-zu-Ende: Notfallmappe erzeugen und herunterladen, auf allen Geräten (Parität 22)."""

import re
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.http import HttpResponse
from playwright.sync_api import Page, expect

from accounts.devices import register_device
from accounts.models import Role, User
from emergency.binder import create_binder, latest_binder, path_of
from emergency.models import Binder
from inventory.services import create_product
from lending.services import cancel, create_borrower, reserve, today
from privacy.services import erase_borrower
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.helpers import adopt_inspection, make_inspector

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_lender_downloads_binder(
    device_page: Page, site: str, tmp_path: Path, settings: Any
) -> None:
    settings.MEDIA_ROOT = tmp_path / "media"
    page = device_page
    sign_in(page, site, Role.LENDER)
    create_product({"designation": "Klettergurt", "ei": "TST-NB1"})

    page.goto(f"{site}/")
    page.get_by_role("link", name="Notbetrieb und Notfallmappe").click()
    expect(page.get_by_text("Noch keine Notfallmappe erzeugt.")).to_be_visible()
    assert_fits_width(page)

    with page.expect_download() as download:
        page.get_by_role("button", name="Erzeugen und herunterladen").click()
    assert download.value.suggested_filename.startswith("notfallmappe-")
    path = tmp_path / "mappe.pdf"
    download.value.save_as(path)
    assert path.read_bytes().startswith(b"%PDF-")

    page.reload()
    expect(page.get_by_text("A-00001 bis A-00010")).to_be_visible()
    latest = page.request.get(f"{site}/notbetrieb/mappe/neueste.pdf")
    assert latest.body() == path.read_bytes()


OFFLINE_COPY = """async () => {
  const cache = await caches.open("psagent-notfallmappe-v1");
  const copy = await cache.match("/notbetrieb/mappe/neueste.pdf");
  return copy ? copy.headers.get("ETag") : null;
}"""
CONTROLLED = "() => navigator.serviceWorker.controller !== null"
FETCH = """async () => {
  try {
    const response = await fetch("/notbetrieb/mappe/neueste.pdf");
    const size = (await response.arrayBuffer()).byteLength;
    return [response.status, response.headers.get("Content-Type"), size];
  } catch (error) {
    return [0, String(error), 0];
  }
}"""


def wait_for_copy(page: Page, binder: Binder | None) -> None:
    """Wartet, bis die Offline-Kopie genau diese Mappe ist (`None`: keine Kopie).

    Nicht mit `wait_for_function`: Das wartet bei `async`-Funktionen nicht auf das Ergebnis.
    """
    expected = f'"{binder.sha256}"' if binder else None
    deadline = time.monotonic() + 10
    while (copy := page.evaluate(OFFLINE_COPY)) != expected:
        assert time.monotonic() < deadline, f"Offline-Kopie ist {copy}, erwartet {expected}"
        page.wait_for_timeout(50)


def sign_in_on_club_device(page: Page, site: str, settings: Any) -> User:
    response = HttpResponse()
    register_device("Tablet Ausgabe", actor=make_inspector(role=Role.ADMIN), response=response)
    page.context.add_cookies(
        [
            {
                "name": settings.PSAGENT_CLUB_DEVICE_COOKIE,
                "value": response.cookies[settings.PSAGENT_CLUB_DEVICE_COOKIE].value,
                "url": site,
            }
        ]
    )
    return sign_in(page, site, Role.LENDER)


def test_club_device_opens_binder_offline(
    page: Page, site: str, tmp_path: Path, settings: Any
) -> None:
    """Parität 22: Auf dem Vereinsgerät öffnet sich die neueste Mappe auch ohne Verbindung."""
    settings.MEDIA_ROOT = tmp_path / "media"
    sign_in_on_club_device(page, site, settings)
    create_product({"designation": "Klettergurt", "ei": "TST-NB2"})
    binder = create_binder(actor=None)

    page.goto(f"{site}/")
    wait_for_copy(page, binder)
    page.goto(f"{site}/notbetrieb/")
    expect(page.get_by_text("Offline gespeichert:")).to_be_visible()
    # Headless Chrome steuert die erste Seite nach der Registrierung nicht immer schon über den
    # Service Worker; jede weitere Navigation im Bereich /notbetrieb/ schon (so auch das
    # Lesezeichen auf die Mappe ohne Verbindung).
    page.reload()
    page.wait_for_function(CONTROLLED)

    # Server nicht erreichbar: Jede Netzanfrage nach der Mappe scheitert, wie bei einem
    # ausgefallenen Server. Antworten kann dann nur noch der Service Worker aus dem Speicher.
    page.context.route("**/notbetrieb/mappe/neueste.pdf", lambda route: route.abort())
    status, content_type, size = page.evaluate(FETCH)

    assert (status, content_type) == (200, "application/pdf")
    assert size == len(path_of(binder).read_bytes())


def test_club_device_replaces_copy_with_erased_borrower(
    page: Page, site: str, tmp_path: Path, settings: Any
) -> None:
    """#170: Nach dem Löschen eines Entleihers bleibt sein Name nicht in der Offline-Kopie."""
    settings.MEDIA_ROOT = tmp_path / "media"
    lender = sign_in_on_club_device(page, site, settings)
    part = create_product({"designation": "Klettergurt", "ei": "TST-NB3"})
    adopt_inspection([part], next_due=today() + timedelta(days=300))
    borrower = create_borrower("Kim Beispiel", address="Teststraße 1", phone="0000 1")
    booking = reserve(borrower, [part], today(), today() + timedelta(days=2), actor=lender)
    old = create_binder(actor=None)
    page.goto(f"{site}/")
    wait_for_copy(page, old)

    cancel(list(booking.loans.all()), actor=lender)
    erase_borrower(borrower, actor=None)
    new = latest_binder()
    assert new is not None and new != old and not path_of(old).exists()

    page.goto(f"{site}/")
    wait_for_copy(page, new)


def test_page_tells_that_a_new_binder_follows(
    device_page: Page, site: str, tmp_path: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nach einer Änderung kommt die neue Mappe von selbst (#246); bleibt sie aus, steht es da."""
    settings.MEDIA_ROOT = tmp_path / "media"
    page = device_page
    sign_in(page, site, Role.LENDER)
    create_binder(actor=None)
    page.goto(f"{site}/notbetrieb/")
    expect(page.get_by_text("automatisch erzeugt")).to_be_visible()
    expect(page.get_by_text("Seitdem hat sich etwas geändert")).to_have_count(0)

    create_product({"designation": "Helm neu", "ei": "TST-NEU-1"})
    page.reload()
    expect(page.get_by_text("eine neue folgt automatisch")).to_be_visible()

    monkeypatch.setattr("emergency.binder.OVERDUE", timedelta(0))
    page.reload()
    expect(page.get_by_text("ist überfällig")).to_be_visible()
    assert_fits_width(page)


# --- Offline-Kopie entfernen (#173) ---

LATEST = "/notbetrieb/mappe/neueste.pdf"
KEEP = "Auf diesem Gerät offline bereithalten"
REMOVE = "Offline-Kopie von diesem Gerät entfernen"


def keep_copy_by_hand(page: Page, site: str) -> Binder:
    """Privatgerät: Offline-Kopie auf der Seite „Notbetrieb“ einrichten."""
    binder = create_binder(actor=None)
    page.goto(f"{site}/notbetrieb/")
    expect(page.get_by_text("Noch keine Offline-Kopie auf diesem Gerät.")).to_be_visible()
    expect(page.get_by_role("button", name=REMOVE)).to_be_hidden()
    page.get_by_role("button", name=KEEP).click()
    expect(page.get_by_text("Offline gespeichert:")).to_be_visible()
    wait_for_copy(page, binder)
    return binder


def open_latest(page: Page, site: str, expected: int) -> None:
    """Öffnet die Mappe wie über ein Lesezeichen; der Service Worker sieht die Antwort."""
    page.wait_for_function(CONTROLLED)
    response = page.goto(f"{site}{LATEST}")
    assert response is not None and response.status == expected


def test_copy_is_removed_by_button(
    device_page: Page, site: str, tmp_path: Path, settings: Any
) -> None:
    settings.MEDIA_ROOT = tmp_path / "media"
    page = device_page
    sign_in(page, site, Role.LENDER)
    keep_copy_by_hand(page, site)
    page.reload()
    assert_fits_width(page)

    page.get_by_role("button", name=REMOVE).click()

    expect(page.get_by_text("Offline-Kopie von diesem Gerät entfernt.")).to_be_visible()
    expect(page.get_by_role("button", name=REMOVE)).to_be_hidden()
    wait_for_copy(page, None)
    page.reload()
    expect(page.get_by_text("Noch keine Offline-Kopie auf diesem Gerät.")).to_be_visible()


def test_copy_goes_when_the_right_is_gone(
    page: Page, site: str, tmp_path: Path, settings: Any
) -> None:
    """Privatgerät: Wer nicht mehr verleihen darf, verliert die Kopie beim Öffnen der Mappe."""
    settings.MEDIA_ROOT = tmp_path / "media"
    user = sign_in(page, site, Role.LENDER)
    keep_copy_by_hand(page, site)
    page.reload()
    User.objects.filter(pk=user.pk).update(role=Role.VIEWER)

    open_latest(page, site, 403)

    wait_for_copy(page, None)


def test_copy_goes_when_the_refresh_is_forbidden(
    page: Page, site: str, tmp_path: Path, settings: Any
) -> None:
    settings.MEDIA_ROOT = tmp_path / "media"
    user = sign_in(page, site, Role.LENDER)
    keep_copy_by_hand(page, site)
    User.objects.filter(pk=user.pk).update(role=Role.VIEWER)

    page.get_by_role("button", name=KEEP).click()

    expect(page.get_by_text("Kein Zugriff auf die Notfallmappe")).to_be_visible()
    expect(page.get_by_role("button", name=REMOVE)).to_be_hidden()
    wait_for_copy(page, None)


def test_viewer_does_not_remove_the_copy_of_a_club_device(
    page: Page, site: str, tmp_path: Path, settings: Any
) -> None:
    """Die Kopie gehört zum Vereinsgerät: Sie muss beim nächsten Ausfall da sein."""
    settings.MEDIA_ROOT = tmp_path / "media"
    user = sign_in_on_club_device(page, site, settings)
    binder = create_binder(actor=None)
    page.goto(f"{site}/notbetrieb/")
    wait_for_copy(page, binder)
    page.reload()
    User.objects.filter(pk=user.pk).update(role=Role.VIEWER)

    open_latest(page, site, 403)
    page.wait_for_timeout(300)  # Zeit für ein (falsches) Löschen

    wait_for_copy(page, binder)


@pytest.mark.parametrize("club_device", [True, False])
def test_copy_stays_when_the_session_has_ended(
    club_device: bool, page: Page, site: str, tmp_path: Path, settings: Any
) -> None:
    """Abgemeldet ist nicht verboten: Auf Vereinsgeräten endet die Sitzung nach 3 Minuten."""
    settings.MEDIA_ROOT = tmp_path / "media"
    if club_device:
        sign_in_on_club_device(page, site, settings)
        binder = create_binder(actor=None)
        page.goto(f"{site}/notbetrieb/")
        wait_for_copy(page, binder)
    else:
        sign_in(page, site, Role.LENDER)
        binder = keep_copy_by_hand(page, site)
    page.reload()
    expect(page.get_by_text("Offline gespeichert:")).to_be_visible()
    page.wait_for_function(CONTROLLED)
    page.context.clear_cookies(name=settings.SESSION_COOKIE_NAME)

    page.get_by_role("button", name=KEEP).click()  # Aktualisieren
    status = page.locator("[data-offline-status]")
    expect(status).to_have_attribute("data-state", "failed")
    expect(status).to_contain_text("Offline gespeichert:")
    page.goto(f"{site}{LATEST}")  # Öffnen
    expect(page).to_have_url(re.compile("/anmelden/"))
    page.wait_for_timeout(300)  # Zeit für ein (falsches) Löschen

    wait_for_copy(page, binder)
