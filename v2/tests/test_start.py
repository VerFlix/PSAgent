"""Startseite je Rolle (#237): Aufgaben, Prüfungen je Woche, zwei Wochen."""

import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from inspections import services as inspections
from inspections.models import Outcome
from inventory.models import EventKind, Part
from inventory.services import create_product, link_document, record_event
from lending import services as lending
from lending.models import Booking
from psagent import start
from psagent.start import Start, Task
from tests.helpers import adopt_inspection, make_inspector
from tests.html_forms import form_data

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
Move = Callable[..., Booking]


@pytest.fixture(autouse=True)
def today(monkeypatch: pytest.MonkeyPatch) -> date:
    """Ein Mittwoch: In „diese Woche“ liegen Tage davor und danach."""
    day = timezone.localdate()
    day += (2 - day.weekday()) % 7 * DAY
    monkeypatch.setattr("lending.services.today", lambda: day)
    return day


@pytest.fixture
def staff() -> User:
    return make_inspector(role=Role.LENDER, qualified=False)


def make_part(ei: str, due: date | None = None, name: str = "Klettergurt") -> Part:
    part = create_product({"designation": name, "ei": ei})
    part.documents.add(link_document("https://example.org/gal.pdf", title="GAL"))
    if due:
        adopt_inspection([part], next_due=due)
    return part


@pytest.fixture
def lend(staff: User, today: date, monkeypatch: pytest.MonkeyPatch) -> Move:
    """Gibt ein neues Teil je Eintrag in `names` aus, auch rückwirkend; Tage ab heute."""

    def make(person: str, first: int, last: int, *names: str) -> Booking:
        parts = _new_parts(names, today)
        with monkeypatch.context() as patch:
            patch.setattr("lending.services.today", lambda: today + min(first, 0) * DAY)
            return lending.lend(
                lending.create_borrower(person, address="Teststraße 1", email="kim@example.org"),
                parts,
                today + first * DAY,
                today + last * DAY,
                actor=staff,
                quick_check=True,
                gal_provided=True,
                signature=[[[1, 1], [5, 5]]],
                signer_name=person,
            )

    return make


@pytest.fixture
def reserve(staff: User, today: date, monkeypatch: pytest.MonkeyPatch) -> Move:
    def make(person: str, first: int, last: int, *names: str) -> Booking:
        parts = _new_parts(names, today)
        with monkeypatch.context() as patch:
            patch.setattr("lending.services.today", lambda: today + min(first, 0) * DAY)
            return lending.reserve(
                lending.create_borrower(person),
                parts,
                today + first * DAY,
                today + last * DAY,
                actor=staff,
            )

    return make


def _new_parts(names: tuple[str, ...], today: date) -> list[Part]:
    number = Part.objects.count()
    return [
        make_part(f"TST-A{number + index}", today + 300 * DAY, name)
        for index, name in enumerate(names or ("Helm",))
    ]


def close_round(inspector: User, part: Part, today: date) -> Any:
    round_ = inspections.start_round(actor=inspector)
    inspections.record_result(
        round_, part, Outcome.PASSED, actor=inspector, next_due=today + 365 * DAY
    )
    inspections.close_round(round_, actor=inspector)
    return round_


def shown(client: Client, user: User) -> tuple[Start, str]:
    client.force_login(user)
    response = client.get(reverse("home"))
    return response.context["start"], response.content.decode()


def only(tasks: list[Task] | None) -> Task:
    assert tasks is not None and len(tasks) == 1, tasks
    return tasks[0]


# --- Rollen ---

LOANS = ["clock", "out", "back"]
CASES = [
    (Role.VIEWER, False, None),
    (Role.LENDER, False, LOANS),
    (Role.TRAINER, False, [*LOANS, "box", "lock"]),
    (Role.PPE_EXPERT, False, [*LOANS, "box", "lock"]),
    (Role.PPE_EXPERT, True, ["clock", "key", "shield", "out", "back", "shield", "box", "lock"]),
    (Role.ADMIN, False, ["clock", "mail", "out", "back", "box", "lock"]),
    (
        Role.ADMIN,
        True,
        ["clock", "key", "shield", "mail", "out", "back", "shield", "box", "lock"],
    ),
]


@pytest.mark.parametrize(("role", "qualified", "expected"), CASES)
def test_each_role_sees_exactly_its_tasks_in_order(
    role: Role,
    qualified: bool,
    expected: list[str] | None,
    client: Client,
    today: date,
    lend: Move,
    reserve: Move,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = make_inspector(role=role, qualified=qualified)
    lend("Sascha Muster", -9, -2)
    reserve("Lou Beispiel", 0, 3)
    lend("Fritzi Muster", -3, 0)
    make_part("TST-F1", today - DAY)
    make_part("TST-N1")
    locked = make_part("TST-L1", today + 90 * DAY)
    record_event(locked, EventKind.LOCKED, actor=None, comment="Naht offen")
    if qualified:
        close_round(user, make_part("TST-R1", today + 9 * DAY), today)
        inspections.collect_all([make_part("TST-R2", today + 9 * DAY)], actor=user)
    monkeypatch.setattr("lending.reminders.unsent", lambda on: 2)

    found, page = shown(client, user)

    assert (None if found.tasks is None else [task.icon for task in found.tasks]) == expected
    assert (found.due is not None) is qualified
    for name in ("Sascha Muster", "Lou Beispiel", "Fritzi Muster"):
        assert (name in page) is (expected is not None)


def test_viewer_sees_days_and_numbers_but_no_person_and_no_booking(
    client: Client, lend: Move, reserve: Move
) -> None:
    """Verbotener Fall: Auch Links zu Vorgängen und ihre Nummern bleiben draußen."""
    lend("Sascha Muster", -1, 2, "Helm", "Klettergurt")
    lend("Kim Beispiel", -1, 2)
    reserve("Lou Beispiel", 1, 2)

    found, page = shown(client, make_inspector(role=Role.VIEWER, qualified=False))

    pickup, back, _ = found.lines
    assert [entry.title for day in pickup.days for entry in day.entries] == ["1 Teil"]
    assert [entry.title for day in back.days for entry in day.entries] == ["4 Teile"]
    assert "Jetzt dran" not in page and "Neuer Vorgang" not in page
    assert not re.search(r"Muster|Beispiel", page.split('id="inhalt"')[1])
    assert not re.search(r'href="/verleih/(\d+/|")', page)


def test_admin_without_qualification_gets_no_button_to_inspect_or_sign(
    client: Client, today: date
) -> None:
    make_part("TST-F1", today - DAY)
    make_part("TST-N1")
    buttons = ("Prüfmodus", "Signieren", "In Runde legen", "Weiter prüfen", "/pruefung/runde/")

    _, page = shown(client, make_inspector(role=Role.ADMIN, qualified=False))
    assert not [text for text in buttons if text in page]
    assert "Teil öffnen" in page

    _, page = shown(client, make_inspector(role=Role.ADMIN))
    assert "Prüfmodus" in page and page.count("In Runde legen") == 2


def test_nothing_to_do(client: Client, staff: User) -> None:
    found, page = shown(client, staff)

    assert found.tasks == [] and found.empty
    assert "Gerade steht nichts an." in page
    assert "In diesen zwei Wochen ist nichts eingetragen." in page


# --- Aufgaben ---


def test_single_tasks_name_the_person_and_lead_straight_to_the_action(
    client: Client, staff: User, today: date, lend: Move, reserve: Move
) -> None:
    late = lend("Sascha Muster", -20, -13, "Expressset", "Kletterseil")
    pickup = reserve("Lou Beispiel", 0, 4, "Klettergurt", "Klettergurt", "Kletterseil")
    waiting = reserve("Bea Testmann", -2, 5)
    back = lend("Fritzi Muster", -3, 0)

    found, _ = shown(client, staff)

    assert [(task.title, task.button, task.url) for task in found.tasks or []] == [
        (
            "Sascha Muster: Rückgabe seit 13 Tagen überfällig",
            "Vorgang öffnen",
            reverse("lending:booking_detail", args=[late.pk]),
        ),
        (
            "Bea Testmann hat 1 Teil noch nicht abgeholt",
            "Ausgeben",
            reverse("lending:booking_checkout", args=[waiting.pk]),
        ),
        (
            "Lou Beispiel holt heute 3 Teile ab",
            "Ausgeben",
            reverse("lending:booking_checkout", args=[pickup.pk]),
        ),
        (
            "Fritzi Muster bringt heute 1 Teil zurück",
            "Zurücknehmen",
            reverse("lending:booking_return", args=[back.pk]),
        ),
    ]
    details = [task.detail for task in found.tasks or []]
    assert details[0] == f"Expressset, Kletterseil, fällig war der {today - 13 * DAY:%d.%m.%Y}"
    assert details[1].startswith(f"Helm, reserviert ab {today - 2 * DAY:%d.%m.}, zurück am")
    assert details[2] == f"2 × Klettergurt, Kletterseil, zurück am {today + 4 * DAY:%d.%m.%Y}"
    for task in found.tasks or []:
        assert client.get(task.url).status_code == 200


@pytest.mark.parametrize(
    ("title", "first", "last"),
    [
        ("{} Rückgaben überfällig", -9, -2),
        ("{} Rückgaben heute", -2, 0),
        ("{} Abholungen stehen an", 0, 3),
    ],
)
def test_two_tasks_stand_alone_and_more_share_one_row(
    title: str, first: int, last: int, client: Client, staff: User, lend: Move, reserve: Move
) -> None:
    move = reserve if first == 0 else lend
    reserve("Erst Später", 5, 9)  # gehört in keine der Listen
    for number in range(2):
        move(f"Person {number}", first, last)
    assert len(shown(client, staff)[0].tasks or []) == 2

    move("Person 2", first, last)
    assert only(shown(client, staff)[0].tasks).title == title.format(3)
    for number in range(3, 5):
        move(f"Person {number}", first, last)
    found, page = shown(client, staff)

    task = only(found.tasks)
    assert task.title == title.format(5) and task.button == "Liste öffnen"
    assert [one.text for one in task.named] == ["Person 0", "Person 1", "Person 2"]
    assert task.more == 2 and "und noch 2" in page
    # Die Zahl passt zur verlinkten Liste, und dort steht nichts anderes.
    listed = client.get(task.url)
    assert len(listed.context["shown"]) == 5


def test_part_numbers_match_their_lists(client: Client, today: date) -> None:
    for number in range(3):
        make_part(f"TST-F{number}", today - (number + 1) * DAY)
        make_part(f"TST-N{number}")
        locked = make_part(f"TST-L{number}", today - DAY)  # gesperrt und fällig: zählt zweimal
        record_event(locked, EventKind.LOCKED, actor=None, comment="Testgrund")
    make_part("TST-OK", today + 90 * DAY)
    retired = make_part("TST-R", today - DAY)
    record_event(retired, EventKind.RETIRED, actor=None, comment="Testgrund")
    no_ppe = make_part("TST-K", today - DAY)
    record_event(no_ppe, EventKind.NO_PPE_SET, actor=None)

    found, _ = shown(client, make_inspector())

    titles = [task.title for task in found.tasks or []]
    assert titles == [
        "6 Teile ohne gültige Prüfung",
        "3 neue Teile ohne Freigabe",
        "3 Teile gesperrt",
    ]
    for task in found.tasks or []:
        assert len(client.get(task.url).context["rows"]) == int(task.title.split()[0])
    free = client.get(reverse("inventory:part_list"), {"status": "free"}).context["rows"]
    assert found.free == len(free) == 2


def test_longest_overdue_part_and_newest_lock_come_first(client: Client, today: date) -> None:
    for ei, days in (("TST-1", 1), ("TST-2", 30), ("TST-3", 9)):
        part = make_part(ei, today - days * DAY)
        record_event(part, EventKind.LOCKED, actor=None, comment="Testgrund")

    due, locked = shown(client, make_inspector())[0].tasks or []

    assert [one.text for one in due.named] == ["TST-2", "TST-3", "TST-1"]
    assert [one.text for one in locked.named] == ["TST-3", "TST-2", "TST-1"]


def test_single_locked_part_tells_why(client: Client, today: date) -> None:
    part = make_part("TST-L1", today + 90 * DAY)
    record_event(part, EventKind.LOCKED, actor=None, comment="Sturz belastet")

    task = only(shown(client, make_inspector(role=Role.TRAINER, qualified=False))[0].tasks)

    assert task.title == "Klettergurt TST-L1 ist gesperrt"
    assert task.detail == f"seit {timezone.localdate():%d.%m.%Y}: Sturz belastet"
    assert task.url == reverse("inventory:part_detail", args=[part.pk])


def test_single_due_part_goes_into_the_round_with_one_click(client: Client, today: date) -> None:
    inspector = make_inspector()
    part = make_part("TST-F1", today - DAY)
    task = only(shown(client, inspector)[0].tasks)
    assert task.post and task.button == "In Runde legen"

    client.post(task.url)

    round_ = inspections.open_round(inspector)
    assert round_ is not None and inspections.pending_parts(round_) == [part]
    running = (shown(client, inspector)[0].tasks or [])[-1]
    assert (running.title, running.detail) == (f"{round_} läuft", "0 von 1 Teil mit Ergebnis")


# --- Runden ---


def test_unsigned_round_can_be_reached_while_the_next_one_is_running(
    client: Client, today: date
) -> None:
    inspector = make_inspector()
    closed = close_round(inspector, make_part("TST-R1", today + 90 * DAY), today)
    other = make_inspector()
    close_round(other, make_part("TST-R2", today + 90 * DAY), today)
    task = only(shown(client, inspector)[0].tasks)
    assert task.title == f"{closed} wartet auf deine Signatur"
    assert task.detail == "1 Ergebnis. Die Ergebnisse wirken erst mit der Signatur."

    inspections.collect_all([make_part("TST-R3", today + 90 * DAY)], actor=inspector)
    page = client.get(task.url).content.decode()

    assert "Abgeschlossen, noch nicht signiert" in page and str(closed) in page
    assert "Weiter prüfen" in page and "Prüfungsrunde beginnen" not in page
    assert (
        "Abgeschlossen, noch" not in client.get(reverse("inspections:round_mode")).content.decode()
    )


def test_empty_round_is_no_task(client: Client) -> None:
    inspector = make_inspector()
    inspections.start_round(actor=inspector)

    assert shown(client, inspector)[0].tasks == []


def test_finished_round_is_waiting_to_be_closed(client: Client, today: date) -> None:
    inspector = make_inspector()
    parts = [make_part(f"TST-R{number}", today + 90 * DAY) for number in range(2)]
    inspections.collect_all(parts, actor=inspector)
    round_ = inspections.open_round(inspector)
    assert round_ is not None
    for part in parts:
        inspections.set_result(
            round_, part, Outcome.PASSED, actor=inspector, next_due=today + 365 * DAY
        )

    task = only(shown(client, inspector)[0].tasks)

    assert task.detail == "2 von 2 Teilen mit Ergebnis, noch nicht abgeschlossen"


# --- Prüfungen je Woche ---


@pytest.mark.parametrize("weekday", range(7))
def test_weeks_cover_thirty_days_without_gap_or_overlap(
    weekday: int, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Jeder Tag bis heute in 30 Tagen zählt genau einmal, und jede Zahl passt zu ihrer Liste."""
    day = timezone.localdate()
    day += (weekday - day.weekday()) % 7 * DAY
    monkeypatch.setattr("lending.services.today", lambda: day)
    for number in range(-2, 33):
        make_part(f"TST-W{number}", day + number * DAY)
    make_part("TST-NEU")

    due = shown(client, make_inspector())[0].due

    assert due is not None and due.until == day + 30 * DAY
    late, missing, *weeks = due.weeks
    assert (late.label, late.count, late.late) == ("überfällig", 2, True)
    assert (missing.label, missing.count, missing.url) == ("ohne Termin", 1, "")
    assert weeks[0].label == "diese Woche" and weeks[0].count == 7 - weekday
    assert sum(week.count for week in weeks) == 31
    assert due.total == 34 == len(client.get(due.url).context["rows"])
    for week in (late, *weeks):
        assert len(client.get(week.url).context["rows"]) == week.count
    assert max(float(week.width.rstrip("%")) for week in due.weeks) == 100


def test_week_without_inspections_has_an_empty_bar_and_no_link(client: Client) -> None:
    due = shown(client, make_inspector())[0].due

    assert due is not None and due.total == 0
    assert {(week.count, week.width, week.url) for week in due.weeks} == {(0, "0.0%", "")}


# --- Zwei Wochen ---


def entries(found: Start, line: int, today: date) -> dict[int, list[tuple[str, str, bool]]]:
    """Einträge einer Zeile, je Tag ab heute gezählt."""
    return {
        (day.date - today).days: [
            (entry.title, entry.note, entry.late) for entry in (*day.entries, *day.more)
        ]
        for day in found.lines[line].days
        if day.entries
    }


def test_two_weeks_show_pickups_returns_and_inspections(
    client: Client, staff: User, today: date, lend: Move, reserve: Move
) -> None:
    lend("Chris Exempel", -5, -1)
    lend("Fritzi Muster", -3, 0)
    lend("Hanne Probe", -1, 4, "Helm", "Helm")
    reserve("Bea Testmann", -1, 3)
    reserve("Lou Beispiel", 0, 5)
    reserve("Ilo Exempel", 11, 20)
    reserve("Vor Beginn", -9, -1)  # nie abgeholt und schon vorbei: kommt nicht mehr zurück
    reserve("Zu Spät", 12, 13)
    make_part("TST-P1", today + 2 * DAY)
    make_part("TST-P2", today + 3 * DAY)
    make_part("TST-P3", today + 3 * DAY)
    make_part("TST-P4", today - 2 * DAY)

    found, page = shown(client, staff)

    assert [day.date for day in found.days] == [today + n * DAY for n in range(-2, 12)]
    assert entries(found, 0, today) == {
        -1: [("Bea Testmann", "1 Teil, offen", True)],
        0: [("Lou Beispiel", "1 Teil", False)],
        11: [("Ilo Exempel", "1 Teil", False)],
    }
    assert entries(found, 1, today) == {
        -1: [("Chris Exempel", "1 Teil, fehlt", True)],
        0: [("Fritzi Muster", "1 Teil", False)],
        3: [("Bea Testmann", "1 Teil", False)],
        4: [("Hanne Probe", "2 Teile", False)],
        5: [("Lou Beispiel", "1 Teil", False)],
    }
    assert entries(found, 2, today) == {
        -2: [("TST-P4", "überfällig", True)],
        2: [("TST-P1", "fällig", False)],
        3: [("2 Teile", "fällig", False)],
    }
    both = next(day for day in found.lines[2].days if day.date == today + 3 * DAY)
    assert len(client.get(both.entries[0].url).context["rows"]) == 2
    assert page.count('aria-current="date"') == 1


def test_many_entries_on_one_day_are_folded(client: Client, staff: User, reserve: Move) -> None:
    for number in range(5):
        reserve(f"Person {number}", 1, 2)

    found, page = shown(client, staff)

    day = next(day for day in found.lines[0].days if day.entries)
    assert (len(day.entries), len(day.more)) == (3, 2)
    assert "<summary>noch 2</summary>" in page and "Person 4" in page


# --- Tempo und Sicherheit ---


def test_queries_do_not_grow_with_the_bookings(
    client: Client, lend: Move, reserve: Move, today: date
) -> None:
    """Teile zählt `test_list_queries.py`; hier kommen Vorgänge dazu."""
    user = make_inspector(role=Role.ADMIN)

    def add(count: int) -> None:
        for number in range(count):
            lend(f"Person {number}", -9, -2)
            lend(f"Person {number}", -3, 0)
            reserve(f"Person {number}", 0, 3)

    def queries() -> int:
        client.force_login(user)
        client.get(reverse("home"))
        with CaptureQueriesContext(connection) as captured:
            assert client.get(reverse("home")).status_code == 200
        return len(captured)

    add(1)
    few = queries()
    add(9)

    assert queries() == few


def test_names_are_escaped(client: Client, staff: User, lend: Move) -> None:
    lend("<b>Kim</b>", -9, -2)

    assert "<b>Kim</b>" not in shown(client, staff)[1]


def test_round_button_sends_a_csrf_token(client: Client, today: date) -> None:
    make_part("TST-F1", today - DAY)

    _, page = shown(client, make_inspector())

    assert "csrfmiddlewaretoken" in form_data(page.split('class="tasks"')[1], "csrfmiddlewaretoken")


def test_own_expiry_is_not_repeated_for_the_admin(client: Client) -> None:
    admin = make_inspector(role=Role.ADMIN, qualified=False)
    day = timezone.localdate()
    admin.qualifications.create(
        valid_from=day - 9 * DAY, valid_until=day + 9 * DAY, evidence="Lehrgang (Testdaten)"
    )

    _, page = shown(client, admin)

    assert "Deine Sachkunde gilt noch bis" in page and "Sachkunde läuft ab" not in page


def test_build_keeps_the_limits() -> None:
    """Zahlen, die Texte und Doku nennen."""
    assert (start.SINGLE, start.NAMED, start.DUE_DAYS) == (2, 3, 30)
