"""Ausleihen: eine Zeile je Vorgang mit Balken und passenden Knöpfen (#288, Parität 18)."""

import re
from collections.abc import Callable
from datetime import date

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import Role, User
from core.axis import Axis
from inventory.models import EventKind
from inventory.services import record_event
from lending import board, extensions
from lending.models import Booking, Borrower, LoanStatus
from lending.services import (
    LendingError,
    check_out,
    create_borrower,
    lend,
    reserve,
    return_loans,
)
from tests.helpers import make_inspector
from tests.lending.conftest import DAY, TODAY, MakePart, checkout_kwargs, return_kwargs

pytestmark = pytest.mark.django_db

Lend = Callable[..., Booking]


@pytest.fixture
def out(borrower: Borrower, lender: User, make_part: MakePart) -> Lend:
    """Gibt `count` Teile von Tag `first` bis `last` aus (gerechnet ab heute)."""

    def make(first: int, last: int, count: int = 1) -> Booking:
        parts = [make_part() for _ in range(count)]
        return lend(
            borrower, parts, TODAY + first * DAY, TODAY + last * DAY, **checkout_kwargs(lender)
        )

    return make


def limits(count: int, days: int) -> None:
    extensions.set_limits(count, days, actor=make_inspector(role=Role.ADMIN, qualified=False))


def extend(booking: Booking, end: date, actor: User, count: int | None = None) -> None:
    loans = list(booking.loans.order_by("pk"))[:count]
    extensions.extend(loans, end, actor=actor, reason="phone")


def show(day: date | None = None) -> board.Board:
    return board.build(Axis.around(TODAY, 5, day), extend=True)


def page_of(client: Client, user: User, **params: str) -> str:
    client.force_login(user)
    return client.get(reverse("lending:overview"), params).content.decode()


def rows(page: str) -> list[str]:
    return page.split('<li class="trip">')[1:]


def buttons(row: str) -> list[str]:
    return re.findall(r'<a class="button[^>]*>([^<]+)<', row)


# --- Eine Zeile je Vorgang ---


def test_a_course_with_36_parts_is_one_row(client: Client, lender: User, out: Lend) -> None:
    out(-2, 5, count=36)

    [row] = rows(page_of(client, lender))

    assert "36 Teile: 36 × Klettergurt" in row
    assert row.count("Kim Beispiel</a>") == 1
    assert row.count("13.10. – 20.10.2026") == 1
    assert row.count('class="bar ') == 1


def test_parts_are_counted_by_name(
    lender: User, borrower: Borrower, make_part: MakePart, out: Lend
) -> None:
    parts = [make_part(), make_part(designation="Helm"), make_part()]
    lend(borrower, parts, TODAY, TODAY, **checkout_kwargs(lender))
    out(0, 1)

    several, single = show().out

    assert several.content == "3 Teile: Helm, 2 × Klettergurt"
    assert single.content == "Klettergurt"


def test_partly_extended_booking_shows_both_periods(
    client: Client, lender: User, out: Lend
) -> None:
    booking = out(-2, 3, count=3)
    extend(booking, TODAY + 9 * DAY, lender, count=2)

    [row] = rows(page_of(client, lender))

    assert "13.10. – 18.10.2026 · 1 Teil<" in row
    assert "13.10. – 24.10.2026 · 2 Teile<" in row
    assert row.count('class="bar bar-lent"') == 2


def test_returned_parts_are_gone(lender: User, out: Lend) -> None:
    booking = out(0, 1, count=2)
    return_loans([booking.loans.all()[0]], **return_kwargs(lender))

    [trip] = show().out
    assert trip.content == "Klettergurt"

    return_loans(list(booking.loans.filter(status=LoanStatus.LENT)), **return_kwargs(lender))
    assert show() == board.Board([], [], [])


def test_partly_overdue_booking_is_listed_once_among_the_overdue(lender: User, out: Lend) -> None:
    booking = out(-9, -2, count=2)
    extend(booking, TODAY + 3 * DAY, lender, count=1)

    found = show()

    [trip] = found.overdue
    assert found.out == [] and found.trips_out == 1 and found.parts_out == 2
    assert [phase.note for phase in trip.phases] == ["überfällig seit 2 Tagen", "unterwegs"]


def test_partly_picked_up_reservation_is_one_row_with_both_buttons(
    client: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    booking = reserve(borrower, [make_part(), make_part()], TODAY, TODAY + DAY, actor=lender)
    check_out(list(booking.loans.all()[:1]), **checkout_kwargs(lender))

    [row] = rows(page_of(client, lender))

    assert buttons(row) == ["Verlängern", "Zurücknehmen", "Ausgeben"]
    assert "unterwegs" in row and "heute abholen" in row
    found = show()
    assert (found.trips_out, found.parts_out, found.reserved) == (1, 1, [])


def test_most_urgent_first(
    lender: User, borrower: Borrower, make_part: MakePart, out: Lend
) -> None:
    late, very_late, later, soon = out(-5, -1), out(-8, -4), out(-9, 6), out(0, 1)
    next_week, tomorrow = (
        reserve(borrower, [make_part()], TODAY + n * DAY, TODAY + 9 * DAY, actor=lender)
        for n in (7, 1)
    )

    found = show()

    assert [trip.booking for trip in found.overdue] == [very_late, late]
    assert [trip.booking for trip in found.out] == [soon, later]
    assert [trip.booking for trip in found.reserved] == [tomorrow, next_week]


def test_erased_contact_keeps_a_placeholder(client: Client, lender: User, out: Lend) -> None:
    booking = out(0, 1)
    booking.borrower.contact.delete()

    [row] = rows(page_of(client, lender))

    assert f"Entleiher #{booking.borrower_id} (Kontaktdaten gelöscht)" in row


# --- Balken ---


def test_overdue_bar_is_hatched_until_today(out: Lend) -> None:
    out(-5, -2)
    axis = Axis.around(TODAY, 5)

    [phase] = show().overdue[0].phases

    late, agreed = phase.lane.strips
    assert (late, agreed) == axis.lane(
        ("late", TODAY - 5 * DAY, TODAY), ("lent", TODAY - 5 * DAY, TODAY - 2 * DAY)
    ).strips


def test_the_axis_follows_the_chosen_day(client: Client, lender: User, out: Lend) -> None:
    out(0, 3)

    page = page_of(client, lender, datum="2026-12-24")

    assert "KW 52" in page and "KW 42" not in page
    assert 'class="bar ' not in page
    # Der Text bleibt, und ein Link führt zurück zum Balken.
    assert "15.10. – 18.10.2026" in page
    assert re.search(r'href="\?datum=2026-10-15">. ab 15\.10\.2026</a>', page)
    assert 'href="?datum=2026-12-07" aria-label="Zwei Wochen zurück"' in page
    assert 'href="?datum=2027-01-04" aria-label="Zwei Wochen weiter"' in page


def test_month_calendar_jumps_to_a_day(client: Client, lender: User) -> None:
    closed = page_of(client, lender)
    opened = page_of(client, lender, datum="2026-10-05", monat="2027-01-01")

    assert '<details class="month">' in closed and "<strong>Oktober 2026</strong>" in closed
    assert 'aria-label="Donnerstag, 15.10.2026" aria-current="date"' in closed
    assert '<details class="month" open>' in opened and "<strong>Januar 2027</strong>" in opened
    assert 'href="?datum=2027-01-14"' in opened
    # Beim Blättern im Kalender bleibt die Zeitachse stehen.
    assert 'href="?datum=2026-10-05&amp;monat=2027-02-01"' in opened


@pytest.mark.parametrize("value", ["", "morgen", "0001-01-01", "9999-12-31", "2026-02-30"])
def test_senseless_dates_show_today(client: Client, lender: User, value: str) -> None:
    client.force_login(lender)

    response = client.get(reverse("lending:overview"), {"datum": value, "monat": value})

    assert response.status_code == 200
    assert response.context["axis"].contains(TODAY)


def test_page_needs_no_inline_styles(client: Client, lender: User, out: Lend) -> None:
    out(-5, -2)
    out(0, 90)

    page = page_of(client, lender)

    assert 'class="bar bar-late"' in page
    assert "style=" not in page and "<style" not in page
    assert not re.search(r'(?:x|width|x1|x2)="-?\d+,\d', page)  # Prozent mit Punkt, nicht Komma


# --- Knöpfe ---


def test_buttons_lead_to_the_existing_pages(client: Client, lender: User, out: Lend) -> None:
    booking = out(0, 3)

    [row] = rows(page_of(client, lender))

    assert buttons(row) == ["Verlängern", "Zurücknehmen"]
    for name in ("booking_extend", "booking_return", "booking_detail"):
        assert f'href="{reverse(f"lending:{name}", args=[booking.pk])}"' in row


@pytest.mark.parametrize(
    ("first", "last", "note", "button"),
    [
        (-1, 2, "noch nicht abgeholt", "Ausgeben"),
        (0, 2, "heute abholen", "Ausgeben"),
        (1, 2, "reserviert", "Öffnen"),
        (-3, -1, "nicht abgeholt", "Öffnen"),
    ],
)
def test_reservations_are_handed_out_from_their_first_day(
    client: Client,
    lender: User,
    borrower: Borrower,
    make_part: MakePart,
    first: int,
    last: int,
    note: str,
    button: str,
) -> None:
    reserve(borrower, [make_part()], TODAY + first * DAY, TODAY + last * DAY, actor=lender)

    [row] = rows(page_of(client, lender))

    assert buttons(row) == [button] and f">{note}<" in row


def refused(client: Client, booking: Booking, end: date) -> bool:
    """Der Server weist die Verlängerung ab, auch ohne Knopf."""
    loan = booking.loans.get()
    before = loan.end
    response = client.post(
        reverse("lending:booking_extend", args=[booking.pk]),
        {"ausleihe": loan.pk, "new_end": end.isoformat(), "reason": "phone"},
    )
    loan.refresh_from_db()
    return response.status_code == 400 and loan.end == before


def test_no_extension_beyond_the_maximum_count(client: Client, lender: User, out: Lend) -> None:
    limits(1, 14)
    booking = out(0, 3)
    extend(booking, TODAY + 5 * DAY, lender)

    [row] = rows(page_of(client, lender))

    assert buttons(row) == ["Zurücknehmen"]
    assert refused(client, booking, TODAY + 7 * DAY)

    limits(2, 14)
    assert buttons(rows(page_of(client, lender))[0]) == ["Verlängern", "Zurücknehmen"]


def test_no_extension_when_the_maximum_length_ends_in_the_past(
    client: Client, lender: User, out: Lend
) -> None:
    limits(3, 7)
    too_late, possible = out(-20, -8), out(-20, -7)

    first, second = rows(page_of(client, lender))

    assert buttons(first) == ["Zurücknehmen"]
    assert refused(client, too_late, TODAY) and refused(client, too_late, TODAY - DAY)
    assert buttons(second) == ["Verlängern", "Zurücknehmen"]
    extend(possible, TODAY, lender)


def test_no_extension_when_it_is_switched_off(client: Client, lender: User, out: Lend) -> None:
    limits(0, 14)
    booking = out(0, 3)

    assert buttons(rows(page_of(client, lender))[0]) == ["Zurücknehmen"]
    assert refused(client, booking, TODAY + 5 * DAY)


def test_other_reasons_are_explained_on_the_next_page(
    client: Client, lender: User, out: Lend
) -> None:
    """„Verlängern“ richtet sich nur nach den Grenzen; eine Sperre nennt erst die Seite dahinter."""
    booking = out(0, 3)
    part = booking.loans.get().part
    record_event(part, EventKind.LOCKED, actor=lender, comment="Testgrund")

    assert "Verlängern" in buttons(rows(page_of(client, lender))[0])
    with pytest.raises(LendingError, match="gesperrt"):
        extend(booking, TODAY + 5 * DAY, lender)


# --- Rechte und Tempo ---


def test_viewer_is_refused_and_sees_no_names_in_the_calendar(client: Client, out: Lend) -> None:
    out(0, 3)
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    assert client.get(reverse("lending:overview")).status_code == 403
    for params in ({"tag": "1", "datum": TODAY.isoformat()}, {"ansicht": "woche"}):
        page = client.get(reverse("lending:calendar"), params).content.decode()
        assert "Klettergurt" in page and "Kim Beispiel" not in page


@pytest.mark.parametrize(
    "view, params", [("overview", {}), ("calendar", {"ansicht": "woche"})], ids=["Liste", "Woche"]
)
def test_queries_do_not_grow_with_the_bookings(
    client: Client, lender: User, make_part: MakePart, view: str, params: dict[str, str]
) -> None:
    def add(count: int) -> None:
        for number in range(count):
            person = create_borrower(f"Person {number}", address="Teststraße 1", email="a@b.de")
            parts = [make_part(), make_part()]
            start = TODAY - (number % 3) * 2 * DAY
            booking = lend(person, parts, start, start + DAY, **checkout_kwargs(lender))
            extend(booking, TODAY + 3 * DAY, lender, count=1)
            reserve(person, [make_part()], TODAY + DAY, TODAY + 2 * DAY, actor=lender)

    def load() -> int:
        with CaptureQueriesContext(connection) as captured:
            response = client.get(reverse(f"lending:{view}"), params)
        assert "Person 1" in response.content.decode()
        return len(captured)

    client.force_login(lender)
    add(2)
    few = load()
    add(12)

    assert load() == few


# --- Auswahl für die Startseite (#237) ---


def test_filters_show_only_matching_bookings(
    client: Client, lender: User, borrower: Borrower, make_part: MakePart, out: Lend
) -> None:
    out(-5, -1), out(-5, 0), out(-1, 4)
    for first in (-1, 0, 1):
        reserve(borrower, [make_part()], TODAY + max(first, 0) * DAY, TODAY + 6 * DAY, actor=lender)

    def listed(only: str) -> list[str]:
        client.force_login(lender)
        shown = client.get(reverse("lending:overview"), {"nur": only}).context["shown"]
        return [trip.phases[0].note for trip in shown]

    assert listed("ueberfaellig") == ["überfällig seit 1 Tag"]
    assert listed("zurueck") == ["heute zurück"]
    assert listed("abholen") == ["heute abholen", "heute abholen"]
    assert len(listed("")) == len(listed("quatsch")) == 6


def test_filtered_page_says_so_and_keeps_the_filter_while_browsing(
    client: Client, lender: User, out: Lend
) -> None:
    out(-5, -1)
    out(-1, 4)

    page = page_of(client, lender, nur="ueberfaellig")

    assert "Nur überfällig: 1 von 2 Vorgängen." in page and "Alle zeigen" in page
    assert "Überfällig (1)" in page and "Unterwegs (" not in page and "Reserviert (" not in page
    links = re.findall(r'href="(\?datum=[^"]+)"', page)
    assert len(links) > 30 and all(link.endswith("&amp;nur=ueberfaellig") for link in links)
    unfiltered = page_of(client, lender)
    assert "nur=" not in unfiltered and "Alle zeigen" not in unfiltered


def test_booking_counts_for_every_filter_that_fits(
    client: Client, lender: User, borrower: Borrower, make_part: MakePart
) -> None:
    """Halb ausgegeben und überfällig, halb noch abzuholen: zwei verschiedene Aufgaben."""
    booking = reserve(borrower, [make_part(), make_part()], TODAY, TODAY, actor=lender)
    check_out(list(booking.loans.all()[:1]), **checkout_kwargs(lender))

    found = show()

    assert len(found.only("abholen").trips) == len(found.only("zurueck").trips) == 1
    assert found.only("ueberfaellig").trips == []
