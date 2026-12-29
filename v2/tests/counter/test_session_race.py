"""Nebenanfragen am Vereinsgerät überschreiben den laufenden Vorgang nicht.

Der Ausgabe-Vorgang steht in der Sitzung (`counter.cart`). Jede Anfrage am Vereinsgerät verlängert
die Sitzung, auch Fotos und die Offline-Kopie der Notfallmappe, die der Browser nebenher holt.
Liest so eine Nebenanfrage die Sitzung vor einem Klick und endet sie erst danach, darf sie nur
die Frist verlängern und nicht ihren alten Stand zurückschreiben.

Die Überschneidung ist nachgestellt, nicht dem Zufall überlassen: `during` hält die Nebenanfrage
an, nachdem sie die Sitzung gelesen hat, und schickt in der Zwischenzeit eine andere Anfrage.
"""

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.sessions.models import Session
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts import counter
from accounts.models import User
from inventory.photos import save_photo
from lending.models import Borrower
from lending.services import reserve
from tests.counter.conftest import DAY, TODAY, MakePart
from tests.counter.test_checkout import cart_of, make_counter_device
from tests.helpers import make_photo

pytestmark = pytest.mark.django_db

COOKIE = settings.SESSION_COOKIE_NAME
IDLE = timedelta(seconds=settings.PSAGENT_CLUB_DEVICE_IDLE_SECONDS)
PERIOD = reverse("counter:checkout_period")
PIN = "482915"

_meanwhile: list[Callable[[], object]] = []


def pause(get_response: Callable[[HttpRequest], HttpResponse]) -> Callable[..., HttpResponse]:
    """Middleware ganz innen: führt vor der Ansicht einmal aus, was in `_meanwhile` steht."""

    def middleware(request: HttpRequest) -> HttpResponse:
        if _meanwhile:
            assert request.session.accessed  # Der alte Stand ist gelesen.
            _meanwhile.pop()()
        return get_response(request)

    return middleware


def during(client: Client, url: str, action: Callable[[], object]) -> Any:
    """Nebenanfrage an `url` im selben Browser; `action` läuft, während sie noch offen ist."""
    side = Client()
    side.cookies = client.cookies  # derselbe Browser: ein gemeinsamer Cookie-Speicher
    _meanwhile.append(action)
    with override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, f"{__name__}.pause"]):
        response = side.get(url)
    assert not _meanwhile
    return response


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path):
        yield


@pytest.fixture
def card(lender: User) -> str:
    """Inhalt der QR-Karte des Verleihers; die PIN ist gesetzt."""
    counter.set_pin(lender, PIN, actor=lender)
    return counter.issue_qr(lender, actor=lender)


def log_in(client: Client, card: str) -> None:
    client.post(reverse("accounts:counter_login"), {"code": card, "pin": PIN})
    assert "_auth_user_id" in client.session


@pytest.fixture
def theke(client: Client, card: str) -> Client:
    """Theke-Gerät, eben per QR-Karte und PIN angemeldet; noch keine weitere Seite geladen."""
    make_counter_device(client)
    log_in(client, card)
    return client


@pytest.fixture
def photo_url(make_part: MakePart) -> str:
    photo = save_photo(make_part("DAV-HL-H-1"), make_photo(), "a.jpg", actor=None)
    return reverse("inventory:photo_small", args=[photo.pk])


@pytest.fixture(params=["Foto", "Offline-Kopie", "Seite"])
def side_url(request: pytest.FixtureRequest, photo_url: str) -> str:
    """Was der Browser neben einem Klick noch offen haben kann."""
    urls = {
        "Foto": photo_url,
        "Offline-Kopie": reverse("emergency:latest"),
        "Seite": reverse("counter:home"),
    }
    return urls[request.param]


def stored(client: Client) -> Session:
    return Session.objects.get(session_key=client.cookies[COOKIE].value)


def assert_short_deadline(expires: datetime) -> None:
    left = expires - timezone.now()
    assert IDLE - timedelta(seconds=30) < left <= IDLE


# --- Der Vorgang bleibt ---


def test_side_request_keeps_the_checkout(theke: Client, side_url: str) -> None:
    during(theke, side_url, lambda: theke.post(PERIOD, {"tage": 7}))

    assert cart_of(theke).get("end") == (TODAY + 7 * DAY).isoformat()


def test_side_request_does_not_bring_back_a_discarded_checkout(
    theke: Client, side_url: str
) -> None:
    """Umgekehrt: „Neue Ausgabe“ verwirft den Vorgang, auch wenn noch ein Foto lädt."""
    theke.post(PERIOD, {"tage": 7})

    during(theke, side_url, lambda: theke.post(reverse("counter:checkout_new")))

    assert cart_of(theke) == {}


def test_reservation_goes_on_to_the_borrower(
    theke: Client, make_part: MakePart, borrower: Borrower
) -> None:
    """Ging der Vorgang verloren, stand die Theke wieder bei der Dauer (`/theke/ausgabe/`)."""
    booking = reserve(borrower, [make_part("DAV-HL-H-31")], TODAY, TODAY + 2 * DAY, actor=None)
    pick_up = reverse("counter:checkout_reservations")
    theke.get(pick_up)

    during(
        theke,
        reverse("emergency:latest"),  # holt `offline.js` auf jeder Seite am Vereinsgerät
        lambda: theke.post(pick_up, {"vorgang": booking.pk}),
    )

    assert theke.get(reverse("counter:checkout_borrower")).status_code == 200


# --- Die Frist bleibt kurz ---


def test_side_request_extends_only_the_deadline(theke: Client, photo_url: str) -> None:
    before = stored(theke)
    Session.objects.update(expire_date=timezone.now() + timedelta(seconds=20))

    response = theke.get(photo_url)

    after = stored(theke)
    assert after.session_data == before.session_data
    assert_short_deadline(after.expire_date)
    assert response.cookies[COOKIE]["max-age"] == IDLE.total_seconds()


def test_short_deadline_starts_with_the_login(theke: Client) -> None:
    """Auch wer sich anmeldet und dann nichts mehr antippt, ist nach der Pause abgemeldet."""
    assert_short_deadline(stored(theke).expire_date)
    assert theke.cookies[COOKIE]["max-age"] == IDLE.total_seconds()


# --- Abgemeldet bleibt abgemeldet ---


def test_late_side_request_does_not_revive_the_session(theke: Client, side_url: str) -> None:
    old = theke.cookies[COOKIE].value

    response = during(theke, side_url, lambda: theke.post(reverse("accounts:logout")))

    assert COOKIE not in response.cookies
    assert not Session.objects.filter(session_key=old).exists()
    theke.cookies[COOKIE] = old
    assert theke.get(reverse("counter:home")).status_code == 302


def test_late_side_request_leaves_the_next_login_alone(
    theke: Client, card: str, side_url: str
) -> None:
    """Die nächste Person hat sich schon angemeldet, wenn das alte Foto ankommt."""
    old = theke.cookies[COOKIE].value

    def next_person() -> None:
        theke.post(reverse("accounts:logout"))
        log_in(theke, card)

    during(theke, side_url, next_person)

    assert theke.cookies[COOKIE].value != old
    assert not Session.objects.filter(session_key=old).exists()
    assert theke.get(reverse("counter:home")).status_code == 200
