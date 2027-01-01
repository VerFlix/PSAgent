"""Neuer Vorgang: Schnellwahl, Liste der gewählten Teile und Meldungen (#290).

Alles hier geht ohne JavaScript; was das Skript und das Aussehen betrifft, prüft
`tests/e2e/test_new_booking_layout_e2e.py`. Gebucht wird erst mit „Reservieren“ oder „Ausgeben“.
"""

import re
from datetime import date
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import Role, User
from inventory.models import EventKind, Part
from inventory.services import record_event
from lending.forms import quick_period
from lending.models import Borrower, Loan
from lending.services import reserve
from tests.helpers import make_inspector
from tests.html_forms import duplicate_ids, form_data
from tests.lending.conftest import DAY, TODAY, MakePart

pytestmark = pytest.mark.django_db

URL = reverse("lending:new_booking")
PERSON: dict[str, Any] = {"name": "Noa Probe", "email": "noa@example.org"}


@pytest.fixture
def lender_client(client: Client, lender: User) -> Client:
    client.force_login(lender)
    return client


def data(
    *parts: Part, start: date = TODAY, end: date = TODAY + DAY, **extra: Any
) -> dict[str, Any]:
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "teil": [str(part.pk) for part in parts],
        **extra,
    }


def post(client: Client, status: int = 200, **fields: Any) -> str:
    response = client.post(URL, fields)
    assert response.status_code == status
    return str(response.content.decode())


def chosen(html: str) -> list[str]:
    """EIs (mit Größe) in der Liste „Gewählte Teile“ des Vorgangs."""
    found = re.search(r"<ul[^>]*data-chosen-list>(.*?)</ul>", html, flags=re.DOTALL)
    assert found is not None
    return re.findall(r'class="hint" data-info>([^<]*)<', found[1])


def period(html: str) -> tuple[str, str]:
    entered = form_data(html, "start")
    return entered["start"][0], entered["end"][0]


# --- Schnellwahl für den Zeitraum ---


@pytest.mark.parametrize(
    ("choice", "start", "expected"),
    [
        # Rückgabe am nächsten Tag und am gleichen Wochentag, wie „Morgen“ und „1 Woche“ der Theke.
        ("tag", date(2026, 12, 28), (date(2026, 12, 28), date(2026, 12, 29))),
        ("woche", date(2026, 12, 28), (date(2026, 12, 28), date(2027, 1, 4))),
        # Wochenende: Freitag bis Sonntag, am Wochenende selbst ab dem gewählten Tag.
        ("wochenende", date(2026, 12, 28), (date(2027, 1, 1), date(2027, 1, 3))),
        ("wochenende", date(2027, 1, 1), (date(2027, 1, 1), date(2027, 1, 3))),
        ("wochenende", date(2027, 1, 2), (date(2027, 1, 2), date(2027, 1, 3))),
        ("wochenende", date(2027, 1, 3), (date(2027, 1, 3), date(2027, 1, 3))),
    ],
)
def test_quick_period(choice: str, start: date, expected: tuple[date, date]) -> None:
    assert quick_period(choice, start) == expected


@pytest.mark.parametrize("choice", ["tag", "wochenende", "woche"])
def test_quick_period_ends_with_the_calendar(choice: str) -> None:
    last = date.max

    assert quick_period(choice, last) == (last, last)


def test_quick_choice_keeps_selection_and_entries(
    lender_client: Client, make_part: MakePart
) -> None:
    helmet, harness = make_part(designation="Helm"), make_part()
    start = TODAY + 5 * DAY

    html = post(
        lender_client, **data(helmet, harness, start=start, dauer="woche", q="helm", **PERSON)
    )

    assert period(html) == (start.isoformat(), (start + 7 * DAY).isoformat())
    kept = form_data(html, "teil")
    assert sorted(kept["teil"]) == sorted([str(helmet.pk), str(harness.pk)])
    assert (kept["q"], kept["name"], kept["email"]) == (["helm"], ["Noa Probe"], [PERSON["email"]])
    assert "Bitte einen Entleiher wählen" not in html
    assert not Loan.objects.exists() and not Borrower.objects.exists()


def test_quick_choice_checks_the_new_period(
    lender_client: Client, make_part: MakePart, borrower: Borrower, lender: User
) -> None:
    """Es gilt die eine Verleihregel für den ganzen Zeitraum, nicht nur für den ersten Tag."""
    taken, free = make_part(ei="TST-L1", designation="Helm"), make_part(ei="TST-L2")
    reserve(borrower, [taken], TODAY + 3 * DAY, TODAY + 4 * DAY, actor=lender)
    assert chosen(post(lender_client, **data(taken, free, action="show"))) == ["TST-L1", "TST-L2"]

    html = post(lender_client, **data(taken, free, dauer="woche"))

    assert chosen(html) == ["TST-L2"]
    note = html[html.index("Nicht gewählt, weil") :].split("</")[0]
    assert "Helm" in note and "vergeben" in note


@pytest.mark.parametrize("start", ["", "kein Datum", (TODAY - 3 * DAY).isoformat()])
def test_quick_choice_without_a_usable_start_begins_today(
    start: str, lender_client: Client, make_part: MakePart
) -> None:
    html = post(lender_client, **{**data(make_part()), "start": start, "end": "", "dauer": "tag"})

    assert period(html) == (TODAY.isoformat(), (TODAY + DAY).isoformat())


def test_unknown_quick_choice_only_shows(lender_client: Client, make_part: MakePart) -> None:
    html = post(lender_client, **data(make_part(), dauer="jahr", **PERSON))

    assert period(html) == (TODAY.isoformat(), (TODAY + DAY).isoformat())
    assert not Loan.objects.exists()


def test_quick_choice_shows_which_one_applies(lender_client: Client, make_part: MakePart) -> None:
    make_part()

    html = post(lender_client, **data(dauer="woche"))

    pressed = dict(re.findall(r'name="dauer" value="(\w+)" [^>]*aria-pressed="(\w+)"', html))
    assert pressed == {"tag": "false", "wochenende": "false", "woche": "true"}


# --- Gewählte Teile ---


def test_chosen_parts_stand_in_the_booking(lender_client: Client, make_part: MakePart) -> None:
    first = make_part(ei="TST-L1", size="M-XL")
    make_part(ei="TST-L2")
    system = make_part(ei="TST-L3", designation="Seil")

    html = post(lender_client, **data(first, system, action="show"))

    assert chosen(html) == ["TST-L1 · Größe M–XL", "TST-L3"]
    assert html.count("2 Teile gewählt") == 2  # am Vorgang und in der Leiste am Handy
    assert duplicate_ids(html) == []


def test_nothing_chosen_yet(lender_client: Client, make_part: MakePart) -> None:
    make_part()

    html = lender_client.get(URL).content.decode()

    assert chosen(html) == []
    assert "0 Teile gewählt" in html and "Noch kein Teil gewählt" in html


def test_remove_one_part(lender_client: Client, make_part: MakePart) -> None:
    first, second = make_part(ei="TST-L1"), make_part(ei="TST-L2")

    html = post(lender_client, **data(first, second, weg=str(first.pk), **PERSON))

    assert chosen(html) == ["TST-L2"] and "1 Teil gewählt" in html
    kept = form_data(html, "teil")
    assert (kept["teil"], kept["name"]) == ([str(second.pk)], ["Noa Probe"])
    assert not Loan.objects.exists() and not Borrower.objects.exists()


def test_invalid_period_keeps_the_list(lender_client: Client, make_part: MakePart) -> None:
    first, second = make_part(ei="TST-L1"), make_part(ei="TST-L2")
    wrong = data(first, second, end=TODAY - DAY)

    html = post(lender_client, 400, **wrong, action="show")
    assert chosen(html) == ["TST-L1", "TST-L2"]
    assert sorted(form_data(html, "teil")["teil"]) == sorted([str(first.pk), str(second.pk)])

    html = post(lender_client, 400, **wrong, weg=str(first.pk))
    assert chosen(html) == ["TST-L2"]


def test_unavailable_parts_stand_below_the_others(
    lender_client: Client, make_part: MakePart
) -> None:
    locked = make_part(ei="TST-L1", designation="Abseilgerät")
    make_part(ei="TST-L2", designation="Helm")
    record_event(locked, EventKind.LOCKED, actor=None, comment="Naht offen")

    html = lender_client.get(URL).content.decode()

    assert html.index("<td>TST-L2</td>") < html.index("<td>TST-L1</td>")


# --- Meldungen und Formular ---


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"action": "reserve"}, "Bitte einen Entleiher wählen oder einen Namen eingeben."),
        ({"action": "reserve", "name": "Noa Probe", "email": "noa"}, "E-Mail"),
        ({"action": "reserve", "end": (TODAY - DAY).isoformat()}, "liegt vor"),
        ({"action": "show", "start": ""}, "von"),
    ],
)
def test_errors_stand_above_the_material(
    fields: dict[str, str], message: str, lender_client: Client, make_part: MakePart
) -> None:
    """Am Handy liegt der Vorgang weit unten; warum nichts gebucht ist, steht deshalb oben."""
    html = post(lender_client, 400, **{**data(make_part()), **fields})

    block = re.search(r'<ul class="message error[^>]*role="alert">(.*?)</ul>', html, re.DOTALL)
    assert block is not None and message in block[1]
    assert block.start() < html.index('id="teile"') < html.index('id="vorgang"')


def test_enter_never_books(lender_client: Client, make_part: MakePart) -> None:
    """Die Eingabetaste löst den ersten Knopf des Formulars aus: Er zeigt nur an."""
    html = post(lender_client, **data(make_part(), action="show"))

    form = html[html.index('class="booking"') :]
    first = re.search(r'<button type="submit"[^>]*>', form)
    assert first is not None
    assert 'name="action" value="show"' in first[0] and "formnovalidate" in first[0]


@pytest.mark.parametrize("button", ["dauer", "weg"])
def test_viewer_is_rejected(button: str, client: Client, make_part: MakePart) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    part = make_part()
    value = "woche" if button == "dauer" else str(part.pk)

    response = client.post(URL, {**data(part), button: value})

    assert response.status_code == 403
