"""Startseite je Rolle (#237): was heute zu tun ist, Prüfungen je Woche und Zeitstrahl."""

import itertools
import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import Role, User
from accounts.services import revoke_qualification
from inspections.models import InspectionRound, Outcome
from inspections.services import (
    close_round,
    collect,
    collected,
    open_round,
    record_result,
    start_round,
)
from inventory.models import EventKind, Part
from inventory.services import create_product, link_document, record_event
from lending.models import Booking
from lending.services import create_borrower, lend, reserve
from tests.helpers import adopt_inspection, make_inspector

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
TODAY = date(2026, 12, 23)  # Mittwoch, wie im Entwurf
FAR = TODAY + 300 * DAY
NAMES = ("Sascha Muster", "Uli Beispiel", "Chris Exempel", "Lou Beispiel", "Bea Testmann")

Out = Callable[..., Booking]
_numbers = itertools.count(1)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lending.services.today", lambda: TODAY)


def part(ei: str, *, due: date | None = FAR, name: str = "Klettergurt") -> Part:
    created = create_product({"designation": name, "ei": ei})
    created.documents.add(link_document(f"https://example.org/gal/{ei}.pdf", title="GAL"))
    if due is not None:
        adopt_inspection([created], next_due=due)
    return created


@pytest.fixture
def staff() -> User:
    return make_inspector(role=Role.LENDER, qualified=False)


@pytest.fixture
def out(staff: User) -> Out:
    """Gibt `count` Teile von Tag `first` bis `last` aus (gerechnet ab heute)."""

    def make(name: str, first: int, last: int, count: int = 1) -> Booking:
        person = create_borrower(name, address="Teststraße 1", email="kim@example.org")
        parts = [part(f"TST-{next(_numbers)}") for _ in range(count)]
        command: dict[str, Any] = {
            "actor": staff,
            "quick_check": True,
            "gal_provided": True,
            "signature": [[[1, 1], [2, 2]]],
            "signer_name": name,
        }
        return lend(person, parts, TODAY + first * DAY, TODAY + last * DAY, **command)

    return make


@pytest.fixture
def reserved(staff: User) -> Out:
    def make(name: str, first: int, last: int, count: int = 1) -> Booking:
        parts = [part(f"TST-{next(_numbers)}") for _ in range(count)]
        start, end = TODAY + first * DAY, TODAY + last * DAY
        return reserve(create_borrower(name), parts, start, end, actor=staff)

    return make


def signed_in(client: Client, role: Role, *, qualified: bool = False) -> User:
    user = make_inspector(role=role, qualified=qualified)
    client.force_login(user)
    return user


def tasks(client: Client) -> list[Any]:
    found: list[Any] = client.get("/").context["tasks"]
    return found


def titles(client: Client) -> list[str]:
    return [task.title for task in tasks(client)]


def closed_round(inspector: User, count: int = 2) -> InspectionRound:
    round_ = start_round(actor=inspector)
    for number in range(count):
        record_result(
            round_, part(f"TST-Q{round_.pk}-{number}"), Outcome.PASSED, actor=inspector,
            next_due=FAR,
        )  # fmt: skip
    close_round(round_, actor=inspector)
    return round_


# --- Je Rolle genau das, was sie sehen darf ---


@pytest.fixture
def busy(out: Out, reserved: Out) -> None:
    """Von jeder Aufgabe eine."""
    out("Sascha Muster", -20, -13, count=2)
    reserved("Lou Beispiel", 0, 4, count=3)
    out("Fritzi Muster", -5, 0, count=2)
    part("TST-A-1", due=TODAY - 2 * DAY)
    record_event(part("TST-A-2"), EventKind.LOCKED, actor=None, comment="Naht auffällig")
    part("TST-A-3", due=None)


LENDING = [
    "Sascha Muster: Rückgabe seit 13 Tagen überfällig",
    "Lou Beispiel holt heute 3 Teile ab",
    "Fritzi Muster bringt heute 2 Teile zurück",
]
STOCK = [
    "Klettergurt (TST-A-1): Prüfung überfällig",
    "Klettergurt (TST-A-2) ist gesperrt",
    "Klettergurt (TST-A-3) ist neu und noch nicht freigegeben",
]
SIGN = "wartet auf deine Signatur"


@pytest.mark.parametrize(
    ("role", "qualified", "expected"),
    [
        (Role.VIEWER, False, []),
        (Role.LENDER, False, LENDING),
        (Role.TRAINER, False, LENDING + STOCK),
        (Role.PPE_EXPERT, False, LENDING + STOCK),
        (Role.ADMIN, False, LENDING + STOCK),
        (Role.PPE_EXPERT, True, [*LENDING, *STOCK, SIGN]),
        (Role.ADMIN, True, [*LENDING, *STOCK, SIGN]),
    ],
)
def test_each_role_sees_exactly_its_tasks(
    role: Role, qualified: bool, expected: list[str], busy: None, client: Client
) -> None:
    user = signed_in(client, role, qualified=qualified)
    if qualified:
        closed_round(user)

    shown = [SIGN if SIGN in title else title for title in titles(client)]

    assert sorted(shown) == sorted(expected)


@pytest.mark.parametrize("role", list(Role))
def test_every_link_is_allowed_for_the_role(
    role: Role, busy: None, reserved: Out, client: Client
) -> None:
    """Kein Knopf führt auf eine Seite, die der Server dieser Rolle verweigert."""
    reserved("Ilo Exempel", 5, 6)
    part("TST-W-1", due=TODAY + 3 * DAY)
    for number in range(3):
        part(f"TST-V-{number}", due=TODAY + 4 * DAY)
    signed_in(client, role, qualified=True)

    page = client.get("/").content.decode()
    main = page.split("<main")[1].split("</main>")[0]
    links = {link.replace("&amp;", "&") for link in re.findall(r'<a [^>]*href="(/[^"#]*)', main)}

    assert links
    assert {link: client.get(link).status_code for link in links} == dict.fromkeys(links, 200)


def test_viewer_sees_no_names(busy: None, reserved: Out, client: Client) -> None:
    reserved("Ilo Exempel", 5, 6)
    signed_in(client, Role.VIEWER)

    page = client.get("/").content.decode()

    for name in ("Sascha", "Lou", "Fritzi", "Ilo"):
        assert name not in page
    assert "/verleih/vorgang" not in page
    assert "2 Teile" in page and "heute frei" in page


def test_lender_sees_names_but_no_contact_data(busy: None, client: Client) -> None:
    signed_in(client, Role.LENDER)

    page = client.get("/").content.decode()

    assert "Sascha Muster" in page
    assert "Teststraße" not in page and "kim@example.org" not in page


def test_admin_without_qualification_gets_no_button_to_inspect_or_sign(
    busy: None, client: Client
) -> None:
    signed_in(client, Role.ADMIN)

    page = client.get("/").content.decode()

    assert "Signieren" not in page and "Prüfmodus" not in page
    assert reverse("inspections:round_mode") not in page


# --- Reihenfolge und Bündeln ---


def test_most_urgent_first(busy: None, client: Client) -> None:
    user = signed_in(client, Role.PPE_EXPERT, qualified=True)
    round_ = closed_round(user, count=2)

    found = tasks(client)

    assert [task.title for task in found] == [
        LENDING[0],
        f"Prüfungsrunde #{round_.pk} wartet auf deine Signatur",
        STOCK[0],
        *LENDING[1:],
        *STOCK[1:],
    ]
    assert found[1].detail.startswith("2 Ergebnisse")


def test_two_bookings_have_their_own_row_and_button(out: Out, client: Client) -> None:
    late = [out(name, -20, -last) for name, last in (("Uli Beispiel", 3), ("Sascha Muster", 13))]
    signed_in(client, Role.LENDER)

    found = tasks(client)

    assert [task.title for task in found] == [
        "Sascha Muster: Rückgabe seit 13 Tagen überfällig",
        "Uli Beispiel: Rückgabe seit 3 Tagen überfällig",
    ]
    assert found[0].url == reverse("lending:booking_detail", args=[late[1].pk])


@pytest.mark.parametrize(
    ("first", "last", "title", "heading", "make"),
    [
        (-20, -2, "5 Rückgaben sind überfällig", "Überfällig (5)", "out"),
        (-5, 0, "5 Rückgaben heute", "Heute zurück (5)", "out"),
        (0, 3, "5 Abholungen stehen an", "Zum Abholen (5)", "reserved"),
    ],
)
def test_more_than_two_share_a_row_that_opens_exactly_that_list(
    first: int, last: int, title: str, heading: str, make: str,
    client: Client, request: pytest.FixtureRequest,
) -> None:  # fmt: skip
    book: Out = request.getfixturevalue(make)
    for name in NAMES:
        book(name, first, last)
    request.getfixturevalue("out")("Nicht Dabei", -1, 9)
    request.getfixturevalue("reserved")("Auch Nicht", 7, 9)
    signed_in(client, Role.LENDER)

    [task] = tasks(client)

    assert task.title == title
    assert len(task.names) == 3 and task.more == 2
    assert "und 2 weitere" in client.get("/").content.decode()
    page = client.get("/").content.decode()
    for name in task.names:  # Die genannten Vorgänge sind einen Klick entfernt.
        assert re.search(rf'<a href="{name.url}">{name.text}</a>', page)
        assert name.text in client.get(name.url).content.decode()
    page = client.get(task.url).content.decode()
    assert re.findall(r"<h2>([^<]+)</h2>", page) == [heading]
    assert page.count('<li class="trip">') == 5
    assert "Nicht Dabei" not in page and "Auch Nicht" not in page


def test_reservation_that_was_not_picked_up_stays_a_task(reserved: Out, client: Client) -> None:
    running = reserved("Lou Beispiel", -2, 3)
    over = reserved("Bea Testmann", -6, -4, count=2)
    signed_in(client, Role.LENDER)

    late, open_ = tasks(client)

    assert late.title == "Bea Testmann hat 2 Teile nicht abgeholt"
    assert "17.12.2026 bis 19.12.2026" in late.detail
    assert late.url == reverse("lending:booking_detail", args=[over.pk])  # Zeitraum ist vorbei
    assert open_.title == "Lou Beispiel hat 1 Teil noch nicht abgeholt"
    assert open_.url == reverse("lending:booking_checkout", args=[running.pk])


def test_nothing_to_do_is_said_in_words(client: Client) -> None:
    signed_in(client, Role.ADMIN)

    page = client.get("/").content.decode()

    assert "Gerade steht nichts an." in page


# --- Zahlen stimmen mit den Listen überein ---


def test_part_counts_match_the_linked_lists(client: Client) -> None:
    for number in range(3):
        part(f"TST-F-{number}", due=TODAY - DAY)
        record_event(part(f"TST-G-{number}"), EventKind.LOCKED, actor=None, comment="Testgrund")
        part(f"TST-N-{number}", due=None)
    part("TST-H-1", due=TODAY)  # heute letzter Tag, noch nicht überfällig
    both = part("TST-B-1", due=TODAY - DAY)
    record_event(both, EventKind.LOCKED, actor=None, comment="Testgrund")
    retired = part("TST-R-1", due=TODAY - DAY)
    record_event(retired, EventKind.RETIRED, actor=None, comment="Testgrund")
    no_ppe = part("TST-R-2", due=TODAY - DAY)
    record_event(no_ppe, EventKind.NO_PPE_SET, actor=None)
    signed_in(client, Role.TRAINER)

    response = client.get("/")
    due, locked, new = response.context["tasks"]

    assert due.title == "4 Teile ohne gültige Prüfung"
    assert locked.title == "4 Teile sind gesperrt"
    assert new.title == "3 neue Teile sind noch nicht freigegeben"
    for task in (due, locked, new):
        count = len(client.get(task.url).context["listing"].rows)
        assert task.title.startswith(str(count)), task.title
        assert [name.url for name in task.names] == [
            reverse("inventory:part_detail", args=[Part.objects.get(components__ei=name.text).pk])
            for name in task.names
        ]
        assert len(task.names) == 3 and task.more == count - 3
    free = client.get(reverse("inventory:part_list"), {"status": "free"}).context["listing"].rows
    assert response.context["free"] == len(free) == 2


@pytest.mark.parametrize("role", [Role.VIEWER, Role.LENDER])
def test_inspections_per_week_start_at_trainer(role: Role, client: Client) -> None:
    """Entscheidung Felix, 30.12.2026: ab Trainer/Materialwart, auch ohne Sachkunde."""
    part("TST-F-1", due=TODAY - DAY)

    signed_in(client, role)
    assert client.get("/").context["inspections"] is None

    signed_in(client, Role.TRAINER)
    assert client.get("/").context["inspections"].total == 1


def test_inspections_per_week_add_up_to_the_list(client: Client) -> None:
    days: dict[str, list[int | None]] = {
        "erste Prüfung offen": [None],
        "überfällig": [-400, -1],
        "diese Woche": [0, 4],  # Mittwoch bis Sonntag
        "28.12.–03.01.": [5, 11],
        "04.–10.01.": [],
        "11.–17.01.": [19],
        "18.–22.01.": [26, 30],
    }
    for label, offsets in days.items():
        for offset in offsets:
            due = None if offset is None else TODAY + offset * DAY
            part(f"TST-{len(label)}{offset}", due=due)
    part("TST-SPAET", due=TODAY + 31 * DAY)
    no_ppe = part("TST-OHNE", due=TODAY)
    record_event(no_ppe, EventKind.NO_PPE_SET, actor=None)
    signed_in(client, Role.TRAINER)

    response = client.get("/")
    shown = response.context["inspections"]

    assert {bar.label: bar.count for bar in shown.bars} == {
        label: len(offsets) for label, offsets in days.items()
    }
    listed = client.get(shown.url).context["rows"]
    assert shown.total == len(listed) == 10
    for bar in shown.bars:  # Jede Woche öffnet genau ihre Teile.
        if bar.url:
            assert len(client.get(bar.url).context["rows"]) == bar.count, bar.label
    assert [bar.label for bar in shown.bars if not bar.url] == ["erste Prüfung offen", "04.–10.01."]
    assert "Prüfungen bis 22. Januar" in response.content.decode()
    widths = {bar.label: bar.width for bar in shown.bars}
    assert widths["überfällig"] == "100.0%" and widths["04.–10.01."] == "0.0%"


# --- Ein einzelnes Teil geht direkt in die Runde ---


@pytest.mark.parametrize("due", [TODAY - DAY, None], ids=["überfällig", "neu"])
def test_single_part_goes_into_the_round_with_one_click(due: date | None, client: Client) -> None:
    user = signed_in(client, Role.PPE_EXPERT, qualified=True)
    single = part("TST-E-1", due=due)

    [task] = tasks(client)
    assert (task.button, task.post) == ("In Runde legen", True)
    form = client.get("/").content.decode().split(f'action="{task.url}"')[1].split("</form>")[0]
    assert "csrfmiddlewaretoken" in form
    client.post(task.url)

    round_ = open_round(user)
    assert round_ is not None and [found for found, _ in collected(round_)] == [single]


@pytest.mark.parametrize("role", [Role.TRAINER, Role.PPE_EXPERT, Role.ADMIN])
def test_without_qualification_a_single_part_only_opens(role: Role, client: Client) -> None:
    """Verbotener Fall: kein Knopf, und der Server weist den Weg in die Runde ab."""
    single = part("TST-E-1", due=TODAY - DAY)
    user = signed_in(client, role)

    [task] = tasks(client)

    assert (task.button, task.post) == ("Teil öffnen", False)
    assert "In Runde legen" not in client.get("/").content.decode()
    url = reverse("inspections:part_to_round", args=[single.pk])
    assert client.post(url).status_code == 403
    assert open_round(user) is None


@pytest.mark.parametrize(
    ("due", "rows"),
    [(FAR, 1), (TODAY - DAY, 2), (None, 2)],  # die letzten beiden stehen in zwei Zeilen
    ids=["Prüfung gültig", "überfällig", "neu"],
)
def test_locked_part_opens_even_with_qualification(
    due: date | None, rows: int, client: Client
) -> None:
    """Erst nachsehen, warum es gesperrt ist."""
    record_event(part("TST-E-1", due=due), EventKind.LOCKED, actor=None, comment="Naht auffällig")
    signed_in(client, Role.PPE_EXPERT, qualified=True)

    assert [(task.button, task.post) for task in tasks(client)] == [("Teil öffnen", False)] * rows


# --- Runden ---


def test_only_own_rounds_and_only_until_they_are_signed(client: Client) -> None:
    other = make_inspector()
    closed_round(other)
    adopt_inspection([part("TST-ALT")], next_due=FAR)
    signed_in(client, Role.PPE_EXPERT, qualified=True)

    assert titles(client) == []


def test_own_rounds_wait_for_a_valid_qualification(client: Client) -> None:
    """Ohne gültige Sachkunde wiese der Server das Signieren ab; also gibt es keinen Knopf."""
    user = signed_in(client, Role.PPE_EXPERT, qualified=True)
    closed_round(user)
    start_round(actor=user)
    assert [task.button for task in tasks(client)] == ["Signieren", "Weiter prüfen"]

    revoke_qualification(user.qualifications.get(), actor=None, reason="Testgrund")

    assert tasks(client) == []
    assert client.get(reverse("inspections:round_mode")).status_code == 403


def test_signing_is_one_click_away_even_with_an_open_round(client: Client) -> None:
    """Der Prüfmodus zeigt sonst nur die offene Runde."""
    user = signed_in(client, Role.PPE_EXPERT, qualified=True)
    waiting = closed_round(user)
    open_ = start_round(actor=user)
    record_result(open_, part("TST-O-1"), Outcome.PASSED, actor=user, next_due=FAR)
    collect(open_, part("TST-O-2"), actor=user)

    sign, go_on = tasks(client)

    assert (sign.button, go_on.button) == ("Signieren", "Weiter prüfen")
    assert go_on.title == f"Prüfungsrunde #{open_.pk} ist noch offen"
    assert go_on.detail.startswith("1 von 2 Teilen")
    page = client.get(sign.url).content.decode()
    assert reverse("inspections:round_protocol", args=[waiting.pk]) in page
    assert reverse("inspections:round_mode") + '"' in page  # zurück zur offenen Runde
    assert client.get(go_on.url).context["round"] == open_


# --- Zeitstrahl ---


def timeline(client: Client, **params: str) -> dict[date, dict[str, list[tuple[str, str]]]]:
    found = client.get("/", params).context["timeline"]
    return {
        day.date: {
            cell.name: [(chip.label, chip.text) for chip in (*cell.chips, *cell.more)]
            for cell in day.cells
            if cell.chips
        }
        for day in found.days
    }


def test_timeline_shows_two_weeks_from_monday(out: Out, reserved: Out, client: Client) -> None:
    out("Chris Exempel", -9, -2)
    reserved("Lou Beispiel", 0, 4, count=3)
    out("Fritzi Muster", -5, 0, count=2)
    reserved("Ilo Exempel", 5, 20, count=4)
    part("DAV-HL-EX-7", due=TODAY + DAY)
    signed_in(client, Role.LENDER)

    shown = timeline(client)

    assert list(shown) == [date(2026, 12, 21) + number * DAY for number in range(14)]
    assert {day: cells for day, cells in shown.items() if cells} == {
        TODAY - 2 * DAY: {"Rückgabe": [("Chris Exempel", "fehlt")]},
        TODAY: {
            "Abholung": [("Lou Beispiel", "3 Teile")],
            "Rückgabe": [("Fritzi Muster", "2 Teile")],
        },
        TODAY + DAY: {"Prüfung": [("DAV-HL-EX-7", "fällig")]},
        TODAY + 4 * DAY: {"Rückgabe": [("Lou Beispiel", "3 Teile")]},
        TODAY + 5 * DAY: {"Abholung": [("Ilo Exempel", "4 Teile")]},
    }


def test_timeline_for_viewers_counts_parts(out: Out, reserved: Out, client: Client) -> None:
    out("Chris Exempel", -9, -2, count=2)
    reserved("Lou Beispiel", 1, 4, count=3)
    reserved("Bea Testmann", 1, 5)
    signed_in(client, Role.VIEWER)

    shown = timeline(client)

    assert shown[TODAY - 2 * DAY] == {"Rückgabe": [("2 Teile", "fehlen")]}
    assert shown[TODAY + DAY] == {"Abholung": [("4 Teile", "")]}
    assert shown[TODAY + 5 * DAY] == {"Rückgabe": [("1 Teil", "")]}


def test_reservation_whose_period_is_over_is_not_awaited_back(
    reserved: Out, client: Client
) -> None:
    reserved("Lou Beispiel", -2, -1)
    signed_in(client, Role.LENDER)

    shown = timeline(client)

    assert shown[TODAY - 2 * DAY] == {"Abholung": [("Lou Beispiel", "fehlt")]}
    assert shown[TODAY - DAY] == {}


def test_many_inspections_on_one_day_open_exactly_that_day(client: Client) -> None:
    for number in range(4):
        part(f"TST-F-{number}", due=TODAY + 2 * DAY)
    part("TST-VOR", due=TODAY + DAY)
    part("TST-NEU", due=None)
    signed_in(client, Role.VIEWER)

    page = client.get("/")
    [day] = [day for day in page.context["timeline"].days if day.date == TODAY + 2 * DAY]
    [chip] = day.cells[2].chips

    assert (chip.label, chip.text) == ("4 Teile", "fällig")
    rows = client.get(chip.url).context["rows"]
    assert {str(row["due"]) for row in rows} == {str(TODAY + 2 * DAY)} and len(rows) == 4


def test_crowded_day_folds_the_rest(reserved: Out, client: Client) -> None:
    for name in NAMES:
        reserved(name, 1, 3)
    signed_in(client, Role.LENDER)

    response = client.get("/")
    [day] = [day for day in response.context["timeline"].days if day.date == TODAY + DAY]

    assert (len(day.cells[0].chips), len(day.cells[0].more)) == (2, 3)
    assert "3 weitere" in response.content.decode()


def test_timeline_can_be_moved_by_a_week(reserved: Out, client: Client) -> None:
    reserved("Lou Beispiel", 16, 17)
    signed_in(client, Role.LENDER)

    assert "Lou Beispiel" not in str(timeline(client))
    page = client.get("/").content.decode()
    assert "?datum=2026-12-28#zeitstrahl" in page and "?datum=2026-12-14#zeitstrahl" in page
    later = timeline(client, datum="2026-12-28")
    assert next(iter(later)) == date(2026, 12, 28)
    assert "Lou Beispiel" in str(later)


@pytest.mark.parametrize("value", ["", "quatsch", "0001-01-01", "9999-12-31"])
def test_nonsense_date_shows_the_current_weeks(value: str, client: Client) -> None:
    signed_in(client, Role.VIEWER)

    assert next(iter(timeline(client, datum=value))) == date(2026, 12, 21)


# --- Hinweise und Tempo ---


def test_the_link_list_is_gone_the_menu_replaces_it(client: Client) -> None:
    signed_in(client, Role.ADMIN)

    main = client.get("/").content.decode().split("<main")[1]

    assert "Konto und Passkeys" not in main and "Nutzer verwalten" not in main


def test_queries_do_not_grow_with_the_bookings(out: Out, reserved: Out, client: Client) -> None:
    def book(names: tuple[str, ...]) -> None:
        for name in names:
            out(name, -9, -2, count=2)
            out(f"{name} B", -5, 0)
            reserved(name, 0, 4)

    signed_in(client, Role.ADMIN, qualified=True)
    book(NAMES[:3])
    client.get("/")
    with CaptureQueriesContext(connection) as few:
        client.get("/")
    book((*(f"Weitere {number}" for number in range(6)),))

    with CaptureQueriesContext(connection) as many:
        client.get("/")

    assert len(few) == len(many)
