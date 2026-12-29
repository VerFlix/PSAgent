"""Gleichzeitige Anfragen derselben Sitzung überschreiben den laufenden Vorgang nicht.

Der Ausgabe-Vorgang steht in der Sitzung (`counter.cart`). Jede Anfrage am Vereinsgerät verlängert
die Sitzung, auch Fotos und die Offline-Kopie der Notfallmappe, die der Browser nebenher holt.
Liest so eine Nebenanfrage die Sitzung vor einem Klick und endet sie erst danach, darf sie nur
die Frist verlängern und nicht ihren alten Stand zurückschreiben.

Ändern zwei Anfragen den Vorgang, z. B. zwei schnell nacheinander angetippte Kacheln, gelten beide
Änderungen (`counter.cart.change`).

Die Überschneidung ist nachgestellt, nicht dem Zufall überlassen: `during` hält die erste Anfrage
an, nachdem sie die Sitzung gelesen hat, und schickt in der Zwischenzeit eine andere.
"""

import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts import counter
from accounts.models import User
from inventory.photos import save_photo
from lending.models import Borrower, BorrowerContact
from lending.services import reserve
from tests.counter.conftest import DAY, TODAY, MakePart
from tests.counter.test_checkout import (
    BORROWER,
    PARTS,
    cart_of,
    chosen_eis,
    make_counter_device,
    start,
)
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


def during(
    client: Client, url: str, action: Callable[[], object], data: dict[str, Any] | None = None
) -> Any:
    """Anfrage an `url` im selben Browser, mit `data` als POST; `action` läuft, während sie noch
    offen ist."""
    side = Client()
    side.cookies = client.cookies  # derselbe Browser: ein gemeinsamer Cookie-Speicher
    _meanwhile.append(action)
    with override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, f"{__name__}.pause"]):
        response = side.get(url) if data is None else side.post(url, data)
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


# --- Zwei Änderungen zugleich ---


HELMET = {"mehr": "H"}
BELT = {"groesse": "G:M"}
SLING = {"ei": "DAV-HL-B-7"}


@pytest.fixture
def parts(make_part: MakePart) -> None:
    make_part("DAV-HL-G-1", size="M")
    make_part("DAV-HL-H-1", designation="Kletterhelm")
    make_part("DAV-HL-H-2", designation="Kletterhelm")
    make_part("DAV-HL-B-7", designation="Bandschlinge")


@pytest.mark.parametrize(
    ("first", "second", "eis"),
    [
        (HELMET, BELT, {"DAV-HL-H-1", "DAV-HL-G-1"}),
        (BELT, HELMET, {"DAV-HL-H-1", "DAV-HL-G-1"}),
        (HELMET, HELMET, {"DAV-HL-H-1", "DAV-HL-H-2"}),
        (HELMET, SLING, {"DAV-HL-H-1", "DAV-HL-B-7"}),
    ],
    ids=["Helm-Gurt", "Gurt-Helm", "Helm-Helm", "Helm-EI"],
)
def test_two_parts_at_once_are_both_chosen(
    theke: Client, parts: None, first: dict[str, str], second: dict[str, str], eis: set[str]
) -> None:
    start(theke)

    during(theke, PARTS, lambda: theke.post(PARTS, second), first)

    assert set(chosen_eis(theke)) == eis


def test_removing_two_lines_at_once_removes_these_two(theke: Client, parts: None) -> None:
    """„Entfernen“ nennt das Teil, nicht die Zeile: Zeilen rücken nach."""
    start(theke)
    for choice in (HELMET, BELT, SLING):
        theke.post(PARTS, choice)
    helmet, belt, _ = [line["part"] for line in cart_of(theke)["lines"]]

    during(
        theke,
        PARTS,
        lambda: theke.post(PARTS, {"entfernen": helmet}),
        {"entfernen": belt},
    )

    assert chosen_eis(theke) == ["DAV-HL-B-7"]


def test_removing_a_line_twice_removes_only_this_one(theke: Client, parts: None) -> None:
    """„Entfernen“ doppelt angetippt: Das Teil ist schon weg, mehr war nicht gewollt."""
    start(theke)
    theke.post(PARTS, HELMET)
    theke.post(PARTS, BELT)
    removal = {"entfernen": cart_of(theke)["lines"][0]["part"]}
    theke.post(PARTS, removal)

    page = theke.post(PARTS, removal, follow=True).content.decode()

    assert "gibt es nicht mehr" not in page
    assert chosen_eis(theke) == ["DAV-HL-G-1"]


def test_period_keeps_a_part_chosen_meanwhile(theke: Client, parts: None) -> None:
    start(theke)

    during(theke, PERIOD, lambda: theke.post(PARTS, HELMET), {"tage": 14})

    assert chosen_eis(theke) == ["DAV-HL-H-1"]
    assert cart_of(theke)["end"] == (TODAY + 14 * DAY).isoformat()


def test_borrower_keeps_a_part_chosen_meanwhile(
    theke: Client, parts: None, borrower: Borrower
) -> None:
    start(theke)
    theke.post(PARTS, HELMET)

    during(theke, BORROWER, lambda: theke.post(PARTS, BELT), {"waehlen": borrower.pk})

    assert set(chosen_eis(theke)) == {"DAV-HL-H-1", "DAV-HL-G-1"}
    assert cart_of(theke)["borrower"] == borrower.pk


def test_late_part_does_not_bring_back_a_discarded_checkout(theke: Client, parts: None) -> None:
    start(theke)

    response = during(
        theke, PARTS, lambda: theke.post(reverse("counter:checkout_new")), {"mehr": "H"}
    )

    assert response["Location"] == PERIOD
    assert cart_of(theke).get("lines", []) == []


@pytest.mark.parametrize(
    ("url", "data"), [(PARTS, HELMET), (PERIOD, {"tage": 14})], ids=["Teile", "Dauer"]
)
def test_late_change_leaves_a_reservation_alone(
    theke: Client, parts: None, borrower: Borrower, make_part: MakePart, url: str, data: Any
) -> None:
    """Zweiter Tab holt inzwischen eine Reservierung ab: Deren Teile und Rückgabe stehen fest."""
    end = TODAY + 2 * DAY
    booking = reserve(borrower, [make_part("DAV-HL-H-31")], TODAY, end, actor=None)
    start(theke)
    pick_up = reverse("counter:checkout_reservations")

    during(theke, url, lambda: theke.post(pick_up, {"vorgang": booking.pk}), data)

    cart = cart_of(theke)
    assert (cart["reservation"], cart["lines"], cart["end"]) == (booking.pk, [], end.isoformat())


@pytest.mark.django_db(transaction=True)
def test_second_change_waits_for_the_first(theke: Client, parts: None) -> None:
    """Zwei Prozesse, zwei Datenbankverbindungen: Frisch lesen allein reicht nicht, der zweite
    muss warten, bis der erste gespeichert hat."""
    start(theke)
    other = Client()
    other.cookies = theke.cookies

    def second() -> None:
        try:
            other.post(PARTS, BELT)
        finally:
            connection.close()  # Verbindung dieses Threads

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            theke.post(PARTS, HELMET)  # geändert, aber noch nicht festgeschrieben
            running = pool.submit(second)
            wait_for_blocked_query()
        running.result(timeout=10)

    assert chosen_eis(theke) == ["DAV-HL-H-1", "DAV-HL-G-1"]


def wait_for_blocked_query() -> None:
    """Wartet, bis eine andere Verbindung an einer Sperre dieser Datenbank hängt."""
    blocked = (
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            # pg_stat_activity zeigt innerhalb einer Transaktion sonst immer denselben Stand.
            cursor.execute("SELECT pg_stat_clear_snapshot()")
            cursor.execute(blocked)
            if cursor.fetchone()[0]:
                return
        time.sleep(0.02)
    pytest.fail("Die zweite Anfrage hat nicht gewartet.")


@pytest.mark.django_db(transaction=True)
def test_new_contact_details_are_saved(theke: Client, parts: None, borrower: Borrower) -> None:
    """Ohne die Transaktion der Tests: „Neue Angaben“ sperrt die Kontaktdaten."""
    start(theke)
    theke.post(PARTS, HELMET)
    theke.post(BORROWER, {"waehlen": borrower.pk})

    theke.post(BORROWER, {"neue_angaben": "1", "phone": "0000 123"})

    assert BorrowerContact.objects.get(borrower=borrower).phone == "0000 123"
    assert cart_of(theke)["confirmed"] is True


# --- Die Frist bleibt kurz ---


def test_side_request_extends_only_the_deadline(theke: Client, photo_url: str) -> None:
    before = stored(theke)
    Session.objects.update(expire_date=timezone.now() + timedelta(seconds=20))

    response = theke.get(photo_url)

    after = stored(theke)
    assert after.session_data == before.session_data
    assert_short_deadline(after.expire_date)
    assert response.cookies[COOKIE]["max-age"] == IDLE.total_seconds()


def test_overlapping_changes_keep_the_short_deadline(theke: Client, parts: None) -> None:
    start(theke)

    response = during(theke, PARTS, lambda: theke.post(PARTS, BELT), HELMET)

    assert_short_deadline(stored(theke).expire_date)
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


def test_late_change_does_not_revive_the_session(theke: Client, parts: None) -> None:
    start(theke)
    old = theke.cookies[COOKIE].value

    response = during(theke, PARTS, lambda: theke.post(reverse("accounts:logout")), HELMET)

    assert response.status_code == 400 and COOKIE not in response.cookies
    assert not Session.objects.filter(session_key=old).exists()


def test_late_new_person_after_the_logout_is_not_created(theke: Client, parts: None) -> None:
    start(theke)
    theke.post(PARTS, HELMET)
    person = {"anlegen": "1", "name": "Mara Muster", "phone": "0000 000000"}

    during(theke, BORROWER, lambda: theke.post(reverse("accounts:logout")), person)

    assert not BorrowerContact.objects.exists()


def test_pin_session_stays_bound_to_its_device(theke: Client, parts: None) -> None:
    """Auch nach zwei gleichzeitigen Änderungen gilt die PIN-Sitzung nur am Theke-Gerät (#126)."""
    start(theke)
    during(theke, PARTS, lambda: theke.post(PARTS, BELT), HELMET)
    assert theke.get(PARTS).status_code == 200

    del theke.cookies[settings.PSAGENT_CLUB_DEVICE_COOKIE]

    assert theke.get(PARTS).status_code == 302
    assert "_auth_user_id" not in theke.session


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
