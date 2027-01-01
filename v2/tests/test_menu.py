"""Hauptmenü und Seite „Verwaltung“ (#286): Punkte je Recht, Zähler, Seiten ohne Menü."""

import re
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.http import HttpResponse
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.devices import register_device
from accounts.models import Role, User
from accounts.rights import may_use
from inventory.models import EventKind
from inventory.services import create_product, link_document, record_event
from lending import services as lending
from lending.services import create_borrower, lend, reserve
from psagent import menu
from tests.helpers import adopt_inspection, make_inspector

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
# Tabelle aus #286, unabhängig vom Code abgeschrieben.
EVERYONE = ["Start", "Kalender", "Teile", "Archiv", "Nächste Prüfungen", "Prüfberichte"]
LENDING = ["Neuer Vorgang", "Ausleihen", "Notbetrieb"]
EXPECTED = {
    (Role.VIEWER, False): EVERYONE,
    (Role.LENDER, False): [*EVERYONE, *LENDING],
    (Role.TRAINER, False): [*EVERYONE, *LENDING, "Modelle", "Kurzkontrolle"],
    (Role.PPE_EXPERT, False): [*EVERYONE, *LENDING, "Modelle", "Kurzkontrolle", "Verwaltung"],
    (Role.PPE_EXPERT, True): [
        *EVERYONE,
        *LENDING,
        "Modelle",
        "Kurzkontrolle",
        "Verwaltung",
        "Prüfmodus",
    ],
    (Role.ADMIN, False): [*EVERYONE, *LENDING, "Modelle", "Kurzkontrolle", "Verwaltung"],
    (Role.ADMIN, True): [
        *EVERYONE,
        *LENDING,
        "Modelle",
        "Kurzkontrolle",
        "Verwaltung",
        "Prüfmodus",
    ],
}


def signed_in(client: Client, role: Role, *, qualified: bool = False) -> User:
    user = make_inspector(role=role, qualified=qualified)
    client.force_login(user)
    return user


def items(client: Client, url: str = "/") -> dict[str, menu.Item]:
    groups = client.get(url).context["menu"].groups
    return {item.label: item for group in groups for item in group.items}


@pytest.mark.parametrize(("role", "qualified"), EXPECTED)
def test_menu_shows_exactly_the_allowed_pages(role: Role, qualified: bool, client: Client) -> None:
    signed_in(client, role, qualified=qualified)

    shown = items(client)

    assert sorted(shown) == sorted(EXPECTED[role, qualified])
    for item in shown.values():
        assert client.get(item.url).status_code == 200, item.label


@pytest.mark.parametrize(("role", "qualified"), EXPECTED)
def test_hidden_pages_are_refused_by_the_server(
    role: Role, qualified: bool, client: Client
) -> None:
    """Ausblenden genügt nicht: Die Adresse eines fehlenden Punkts weist der Server ab."""
    signed_in(client, role, qualified=qualified)
    shown = {item.url for item in items(client).values()}

    hidden = {reverse(entry.view) for entry in menu.ENTRIES} - shown

    assert {client.get(url).status_code for url in hidden} <= {403}


def test_menu_is_part_of_the_page_twice_but_only_once_for_the_screen_reader(client: Client) -> None:
    """Einmal für den PC, einmal hinter „Menü“ am Handy; das Stylesheet zeigt immer nur eines."""
    signed_in(client, Role.VIEWER)

    page = client.get("/").content.decode()

    assert page.count('aria-label="Hauptmenü"') == 2
    assert re.search(r"<details[^>]*>\s*<summary", page)


@pytest.mark.parametrize(
    ("url", "label", "current"),
    [
        ("/", "Start", "page"),
        ("/teile/", "Teile", "page"),
        ("/teile/neu/produkt/", "Teile", "true"),
        ("/teile/archiv/", "Archiv", "page"),
        ("/teile/modelle/", "Modelle", "page"),
        ("/teile/modelle/neu/", "Modelle", "true"),
        ("/verleih/", "Ausleihen", "page"),
        ("/verleih/kurzkontrolle/", "Kurzkontrolle", "page"),
        ("/verleih/kurzkontrolle/G/", "Kurzkontrolle", "true"),
        ("/verleih/neu/", "Neuer Vorgang", "page"),
        ("/verleih/kalender/", "Kalender", "page"),
        ("/verleih/entleiher/neu/", "Ausleihen", "true"),
        ("/pruefung/runde/", "Prüfmodus", "page"),
        ("/pruefung/berichte/", "Prüfberichte", "page"),
        ("/notbetrieb/", "Notbetrieb", "page"),
        ("/verwaltung/", "Verwaltung", "page"),
        ("/verwaltung/nutzer/", "Verwaltung", "true"),
        ("/verleih/sammelmail/", "Verwaltung", "true"),
        ("/teile/sperr-sammelmail/", "Verwaltung", "true"),
        ("/theke/einstellungen/", "Verwaltung", "true"),
        ("/datenschutz/", "Verwaltung", "true"),
    ],
)
def test_menu_marks_where_you_are(url: str, label: str, current: str, client: Client) -> None:
    signed_in(client, Role.ADMIN, qualified=True)

    marked = {item.label: item.current for item in items(client, url).values() if item.current}

    assert marked == {label: current}


def test_account_page_marks_no_entry(client: Client) -> None:
    signed_in(client, Role.LENDER)

    assert not any(item.current for item in items(client, reverse("accounts:account")).values())


def test_no_menu_before_login_and_in_the_counter_pages(client: Client) -> None:
    login = client.get(reverse("accounts:login"))
    assert not login.context["menu"]
    assert "Hauptmenü" not in login.content.decode()

    signed_in(client, Role.LENDER)
    counter = client.get(reverse("counter:home"))
    assert not counter.context["menu"]
    assert "Hauptmenü" not in counter.content.decode()


def test_no_menu_on_the_counter_device(client: Client) -> None:
    """Am Theke-Tablet bleibt es auch auf normalen Seiten bei „PSAgent“ → Theke."""
    admin = make_inspector(role=Role.ADMIN)
    response = HttpResponse()
    register_device("Theke", actor=admin, response=response, counter=True)
    client.cookies.update(response.cookies)
    signed_in(client, Role.LENDER)

    page = client.get(reverse("inventory:part_list")).content.decode()

    assert 'class="touch"' in page
    assert "Hauptmenü" not in page
    assert "Abmelden" in page


def test_forbidden_page_keeps_the_menu(client: Client) -> None:
    signed_in(client, Role.VIEWER)

    response = client.get(reverse("lending:overview"))

    assert response.status_code == 403
    assert "Hauptmenü" in response.content.decode()


# --- Zähler ---


def part(ei: str, *, due: Any = None) -> Any:
    created = create_product({"designation": "Klettergurt", "ei": ei})
    created.documents.add(link_document(f"https://example.org/gal/{ei}.pdf", title="GAL"))
    if due is not None:
        adopt_inspection([created], next_due=due)
    return created


def test_overdue_loans_are_counted_like_in_the_list(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    today = timezone.localdate()
    person = create_borrower("Kim Beispiel", address="Teststraße 1", email="kim@example.org")
    lender = make_inspector(role=Role.LENDER, qualified=False)
    command: dict[str, Any] = {
        "actor": lender,
        "quick_check": True,
        "gal_provided": True,
        "signature": [[[1, 1], [2, 2]]],
        "signer_name": "Kim Beispiel",
    }
    far = today + 300 * DAY
    late, last_day, open_ = (part(f"TST-Z-{n}", due=far) for n in range(3))
    reserve(person, [part("TST-Z-9", due=far)], today, today + DAY, actor=lender)
    start = today - 10 * DAY
    monkeypatch.setattr("lending.services.today", lambda: start)
    lend(person, [late, part("TST-Z-8", due=far)], start, today - DAY, **command)
    lend(person, [last_day], start, today, **command)
    lend(person, [open_], start, today + DAY, **command)
    monkeypatch.setattr("lending.services.today", lambda: today)
    signed_in(client, Role.LENDER)

    response = client.get(reverse("lending:overview"))

    [trip] = response.context["board"].overdue
    assert late in [loan.part for loan in trip.booking.loans.all()]
    # Gezählt werden Vorgänge, nicht Teile: wie die Zeilen der Liste (#288).
    assert items(client)["Ausleihen"].count == 1
    assert lending.overdue_bookings(today) == 1


def test_due_inspections_are_counted_like_in_the_list(client: Client) -> None:
    today = timezone.localdate()
    part("TST-F-1", due=today - DAY)
    part("TST-F-2", due=today)  # heute ist noch nicht überfällig
    part("TST-F-3", due=today + DAY)
    part("TST-F-4")  # erste Prüfung offen
    locked = part("TST-F-5", due=today - 5 * DAY)
    record_event(locked, EventKind.LOCKED, actor=None, comment="Testgrund")
    retired = part("TST-F-6", due=today - 5 * DAY)
    record_event(retired, EventKind.RETIRED, actor=None, comment="Testgrund")
    no_ppe = part("TST-F-7", due=today - 5 * DAY)
    record_event(no_ppe, EventKind.NO_PPE_SET, actor=None)
    renewed = part("TST-F-8", due=today - 5 * DAY)
    adopt_inspection([renewed], next_due=today + 90 * DAY)
    signed_in(client, Role.VIEWER)

    rows = client.get(reverse("inspections:next_due")).context["rows"]
    late = [row for row in rows if row["overdue_days"]]

    assert len(late) == 2
    assert items(client)["Nächste Prüfungen"].count == 2


def test_counts_are_spelled_out_for_screen_readers_and_hidden_when_zero(client: Client) -> None:
    signed_in(client, Role.VIEWER)
    assert "menu-count" not in client.get("/").content.decode()

    part("TST-F-1", due=timezone.localdate() - DAY)

    assert re.search(
        r'class="menu-count">1<span class="visually-hidden"> überfällig</span>',
        client.get("/").content.decode(),
    )


def test_partial_answers_do_not_build_the_menu(client: Client) -> None:
    """htmx-Schnipsel haben kein Menü; seine Abfragen laufen dort nicht mit."""
    signed_in(client, Role.TRAINER)

    with CaptureQueriesContext(connection) as captured:
        client.get(
            reverse("lending:borrower_search"), {"suche": "Kim"}, headers={"HX-Request": "true"}
        )

    assert not [query for query in captured if "lending_loan" in query["sql"]]


# --- Verwaltung ---

ADMIN_ONLY = {
    "accounts:users",
    "backup",
    "counter:settings",
    "lending:digest_settings",
    "lending:extension_limits",
    "inventory:lock_digest_settings",
    "inspections:due_digest_settings",
}


@pytest.mark.parametrize(
    ("role", "links"),
    [
        (Role.ADMIN, {"privacy:index", *ADMIN_ONLY}),
        (Role.PPE_EXPERT, {"privacy:index"}),
    ],
)
def test_administration_lists_only_what_is_allowed(
    role: Role, links: set[str], client: Client
) -> None:
    signed_in(client, role)

    response = client.get(reverse("administration"))

    page = response.content.decode().split("<main", 1)[1]
    assert {
        view for view in {"privacy:index", *ADMIN_ONLY} if f'"{reverse(view)}"' in page
    } == links
    assert all(client.get(reverse(view)).status_code == 200 for view in links)
    assert ("Erinnerungen ausschalten" in page) == (role == Role.ADMIN)


@pytest.mark.parametrize("role", [Role.TRAINER, Role.LENDER, Role.VIEWER])
def test_administration_is_refused_below_ppe_expert(role: Role, client: Client) -> None:
    signed_in(client, role)

    assert client.get(reverse("administration")).status_code == 403


def test_every_role_with_the_page_finds_something_there() -> None:
    """Die Seite darf niemand öffnen können, der dort nichts findet."""
    for role in Role:
        user = make_inspector(role=role, qualified=False)
        assert may_use(user, menu.right_of("administration")) == bool(
            menu.administration_areas(user)
        )
