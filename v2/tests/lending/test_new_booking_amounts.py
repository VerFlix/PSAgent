"""Neuer Vorgang: Material nach Art, Größe und Anzahl wählen (#290).

Welche Teile PSAgent nimmt, prüft `tests/counter/test_stock.py`. Hier geht es um die Seite: was sie
wählt, was sie als fehlend nennt und dass erst „Reservieren“ bucht. Alles geht ohne JavaScript.
"""

import re
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from django.db import connection, connections, transaction
from django.test import Client
from django.test.utils import CaptureQueriesContext

from accounts.models import Role, User
from counter.config import DEFAULT_KINDS, Kind, configure
from inventory.models import EventKind, Part
from inventory.services import record_event
from lending.models import Borrower, Loan, LoanStatus
from lending.services import reserve
from tests.helpers import make_inspector
from tests.html_forms import duplicate_ids, form_data
from tests.lending.conftest import DAY, TODAY, MakePart
from tests.lending.test_new_booking_layout import PERSON, URL, chosen, data, post

pytestmark = pytest.mark.django_db

Material = Callable[..., Part]


@pytest.fixture
def lender_client(client: Client, lender: User) -> Client:
    client.force_login(lender)
    return client


@pytest.fixture
def material(make_part: MakePart) -> Material:
    """Freies Teil mit EI im Schema des Vereins: `material("G-1", "M")`."""
    return lambda ei, size="", **fields: make_part(ei=f"DAV-HL-{ei}", size=size, **fields)


def amounts(**wanted: int | str) -> dict[str, Any]:
    """`amounts(G_M=2, KS=1)`: Anzahl je Art und Größe, wie die Felder heißen."""
    return {f"menge-{name.replace('_', '-')}": str(amount) for name, amount in wanted.items()}


def eis(html: str) -> list[str]:
    """EIs der gewählten Teile ohne Präfix und Größe."""
    return [text.split(" · ")[0].removeprefix("DAV-HL-") for text in chosen(html)]


def free_count(html: str, name: str) -> int:
    """Die Zahl bei „n frei“ am Feld."""
    found = re.search(rf'id="id_menge-{name}-frei"[^>]*>(\d+) frei<', html)
    assert found is not None
    return int(found[1])


# --- Wählen ---


def test_amounts_choose_parts_free_for_the_whole_period(
    lender_client: Client, material: Material, borrower: Borrower
) -> None:
    start, end = TODAY + 7 * DAY, TODAY + 9 * DAY
    later = [material("G-1", "M"), material("KS-1")]
    reserve(borrower, later, end, end, actor=None)  # heute frei, am letzten Tag nicht
    now = [material("G-2", "M"), material("KS-2")]
    reserve(borrower, now, TODAY, TODAY + DAY, actor=None)  # nur heute nicht frei
    for number in (3, 4):
        material(f"G-{number}", "M")
        material(f"KS-{number}")
    material("G-5", "L")

    html = post(lender_client, **data(start=start, end=end, action="show", **amounts(G_M=2, KS=2)))

    assert sorted(eis(html)) == ["G-2", "G-3", "KS-2", "KS-3"]
    assert "Dazu gewählt: 2 × Klettergurt (Größe M), 2 × Klettersteigset." in html
    assert "Es fehl" not in html
    assert sorted(form_data(html, "start")["teil"]) == sorted(
        str(part.pk)
        for part in Part.objects.filter(
            components__ei__in=["DAV-HL-G-2", "DAV-HL-G-3", "DAV-HL-KS-2", "DAV-HL-KS-3"]
        )
    )
    assert Loan.objects.filter(period__startswith=start).count() == 0  # gebucht ist noch nichts


def test_missing_size_is_named_and_the_rest_is_chosen(
    lender_client: Client, material: Material
) -> None:
    material("G-1", "S")
    material("G-2", "M")
    material("KS-1")

    html = post(lender_client, **data(action="show", **amounts(G_S=2, G_M=1, KS=1)))

    assert sorted(eis(html)) == ["G-1", "G-2", "KS-1"]
    assert (
        "Vom 15.10.2026 bis 16.10.2026 ist nicht genug frei. Es fehlt: 1 × Klettergurt (Größe S)."
        in html
    )
    assert "Dazu gewählt: 1 × Klettergurt (Größe S), 1 × Klettergurt (Größe M)" in html


def test_everything_missing(lender_client: Client, material: Material) -> None:
    material("G-1", "M")
    material("KS-1", next_due=TODAY - DAY)

    html = post(lender_client, **data(action="show", **amounts(G_XL=2, KS=1)))

    assert eis(html) == []
    assert "Es fehlen: 2 × Klettergurt (Größe XL), 1 × Klettersteigset." in html
    assert "Dazu gewählt" not in html


def test_amounts_add_to_the_selection(lender_client: Client, material: Material) -> None:
    """Einzeln gewählte Teile bleiben und zählen nicht doppelt; danach sind die Felder leer."""
    first, _second = material("G-1", "M"), material("G-2", "M")
    other = material("X-1")

    html = post(lender_client, **data(first, other, action="show", **PERSON, **amounts(G_M=1)))

    assert sorted(eis(html)) == ["G-1", "G-2", "X-1"]
    kept = form_data(html, "start")
    assert kept["name"] == ["Noa Probe"]
    assert kept["menge-G-M"] == [""]  # noch einmal „Filtern“ nimmt nichts weiter dazu


@pytest.mark.parametrize("button", [{"dauer": "woche"}, {"action": "show", "q": "TST"}])
def test_every_button_takes_entered_amounts(
    lender_client: Client, material: Material, button: dict[str, str]
) -> None:
    """Eingetragen ist gewünscht: Die Schnellwahl und „Filtern“ verwerfen keine Anzahl."""
    material("KS-1")

    html = post(lender_client, **{**data(**amounts(KS=1)), **button})

    assert eis(html) == ["KS-1"]


def test_changed_period_keeps_chosen_amounts(
    lender_client: Client, material: Material, borrower: Borrower
) -> None:
    taken, free = material("KS-1"), material("KS-2")
    reserve(borrower, [taken], TODAY + 5 * DAY, TODAY + 6 * DAY, actor=None)

    html = post(lender_client, **data(taken, free, action="show", end=TODAY + 7 * DAY))

    assert eis(html) == ["KS-2"]
    assert "ist im Zeitraum bereits vergeben" in html


def test_removed_part_is_not_chosen_again(lender_client: Client, material: Material) -> None:
    """Ohne JavaScript: „×“ bei eingetragener Anzahl ersetzt das Teil, statt es wieder zu wählen."""
    first, second, _third = material("KS-1"), material("KS-2"), material("KS-3")

    html = post(lender_client, **data(first, second, weg=first.pk, **amounts(KS=1)))
    assert sorted(eis(html)) == ["KS-2", "KS-3"]

    # Gilt nur für diesen Klick: Wer danach noch eines will, bekommt auch dieses.
    html = post(lender_client, **{**form_data(html, "start"), **amounts(KS=1)})
    assert sorted(eis(html)) == ["KS-1", "KS-2", "KS-3"]


# --- Anzeige ---


def test_page_shows_what_is_free(
    lender_client: Client, material: Material, borrower: Borrower
) -> None:
    material("G-1", "M")
    material("G-2", "M-XL")
    reserve(borrower, [material("G-3", "L")], TODAY, TODAY + DAY, actor=None)
    reserve(borrower, [material("S-1")], TODAY, TODAY + DAY, actor=None)

    html = lender_client.get(URL).content.decode()

    for name, free in (("G-M", 2), ("G-L", 1), ("G-S", 0), ("G-ohne", 0), ("S", 0)):
        assert free_count(html, name) == free
    assert "Klettergurt Größe Kindergurt 1" in html
    assert "menge-KS" not in html  # davon gibt es kein Teil
    assert duplicate_ids(html) == []


def test_chosen_parts_are_no_longer_free(lender_client: Client, material: Material) -> None:
    """Wie an der Theke: „n frei“ heißt, so viele kann man noch dazunehmen."""
    chosen_part = material("G-1", "M")
    material("G-2", "M-XL")
    material("G-3", "L")

    html = post(lender_client, **data(chosen_part, action="show"))
    assert [free_count(html, name) for name in ("G-M", "G-L")] == [1, 2]

    html = post(lender_client, **{**form_data(html, "start"), **amounts(G_M=1)})
    assert [free_count(html, name) for name in ("G-M", "G-L")] == [0, 1]


def test_parts_without_a_kind_need_the_list(lender_client: Client, make_part: MakePart) -> None:
    part = make_part()

    html = lender_client.get(URL).content.decode()

    assert "Nach Menge" not in html
    assert f'value="{part.pk}"' in html


def test_kinds_follow_the_settings(lender_client: Client, material: Material) -> None:
    """Der Admin pflegt Kürzel und „nach Größe“ unter „Theke-Einstellungen“."""
    helmets = Kind("H", "Kletterhelm", quick=True, sized=True)
    configure(
        [*DEFAULT_KINDS[:2], helmets], 7, actor=make_inspector(role=Role.ADMIN, qualified=False)
    )
    material("H-1", "M")
    material("S-1")

    html = post(lender_client, **data(action="show", **amounts(H_M=1)))

    assert eis(html) == ["H-1"]
    assert "1 × Kletterhelm (Größe M)" in html
    assert 'name="menge-S"' not in html


# --- Falsche Eingaben ---


@pytest.mark.parametrize("value", ["-1", "1.5", "100", "zwei", "9" * 400, "\x00"])
@pytest.mark.parametrize("action", ["show", "reserve"])
def test_wrong_amount_is_named_and_chooses_nothing(
    lender_client: Client, material: Material, value: str, action: str
) -> None:
    part = material("KS-1")
    material("KS-2")

    html = post(lender_client, 400, **data(part, action=action, **PERSON, **amounts(KS=value)))

    assert "Bitte eine ganze Zahl von 0 bis 99 eingeben." in html
    assert '<a href="#id_menge-KS">Klettersteigset</a>' in html
    assert eis(html) == ["KS-1"]
    assert not Loan.objects.exists()


def test_amounts_wait_for_a_valid_period(lender_client: Client, material: Material) -> None:
    material("KS-1")

    html = post(lender_client, 400, **data(end=TODAY - DAY, action="show", **amounts(KS=1, G_M="")))

    assert eis(html) == []
    kept = form_data(html, "start")
    assert kept["menge-KS"] == ["1"]
    corrected: dict[str, Any] = {**kept, "end": (TODAY + DAY).isoformat(), "action": "show"}
    assert eis(post(lender_client, **corrected)) == ["KS-1"]


# --- Buchen ---


@pytest.mark.parametrize("action", ["reserve", "lend"])
def test_entered_amounts_are_shown_before_booking(
    lender_client: Client, material: Material, action: str
) -> None:
    """Wer „Reservieren“ drückt, ohne die Anzahl zu übernehmen, bucht nicht ungesehen."""
    material("KS-1")

    html = post(lender_client, **data(action=action, **PERSON, **amounts(KS=1)))

    assert eis(html) == ["KS-1"]
    assert "Noch nichts gebucht" in html
    assert not Loan.objects.exists()

    response = lender_client.post(URL, {**form_data(html, "start"), "action": "reserve"})

    assert response.status_code == 302
    assert Loan.objects.get().part.components.get().ei == "DAV-HL-KS-1"


def test_zero_does_not_hold_up_the_booking(lender_client: Client, material: Material) -> None:
    part = material("KS-1")

    response = lender_client.post(
        URL, data(part, action="reserve", **PERSON, **amounts(KS=0, G_M=""))
    )

    assert response.status_code == 302


def test_part_taken_meanwhile_is_named_and_the_rest_stays(
    lender_client: Client, material: Material, borrower: Borrower
) -> None:
    first = material("KS-1")
    material("KS-2")
    html = post(lender_client, **data(action="show", **PERSON, **amounts(KS=2)))
    record_event(first, EventKind.LOCKED, actor=make_inspector(), comment="Karabiner klemmt")

    html = post(lender_client, 400, **{**form_data(html, "start"), "action": "reserve"})

    assert "ist gesperrt" in html
    assert eis(html) == ["KS-2"]
    assert form_data(html, "start")["name"] == ["Noa Probe"]
    assert not Loan.objects.exists()


def test_viewer_is_rejected(client: Client, material: Material) -> None:
    material("KS-1")
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    assert client.get(URL).status_code == 403
    assert client.post(URL, data(action="show", **amounts(KS=1))).status_code == 403


def test_same_queries_for_many_parts(lender_client: Client, material: Material) -> None:
    def queries() -> int:
        with CaptureQueriesContext(connection) as captured:
            post(lender_client, **data(action="show", **amounts(G_M=2, KS=2)))
        return len(captured)

    for number in range(1, 6):
        material(f"G-{number}", "M")
        material(f"KS-{number}")
    few = queries()
    for number in range(6, 31):
        material(f"G-{number}", "M")
        material(f"KS-{number}")

    assert queries() == few


# --- Gleichzeitig ---


def _waiting() -> int:
    with connection.cursor() as cursor:
        # Innerhalb einer Transaktion merkt sich PostgreSQL sonst den ersten Stand.
        cursor.execute("SELECT pg_stat_clear_snapshot()")
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        return int(cursor.fetchone()[0])


@pytest.fixture
def two_clients(transactional_db: None) -> Iterator[list[Client]]:
    clients = []
    for name in ("eins", "zwei"):
        client = Client()
        client.force_login(
            User.objects.create_user(username=name, first_name=name, role=Role.LENDER)
        )
        clients.append(client)
    yield clients


@pytest.mark.django_db(transaction=True)
def test_simultaneous_bookings_never_share_a_part(
    two_clients: list[Client], material: Material, borrower: Borrower
) -> None:
    """Zwei Personen bekommen dieselben freien Teile vorgeschlagen und reservieren zugleich."""
    parts = [material("KS-1"), material("KS-2")]
    spare = material("KS-3")
    forms: list[dict[str, Any]] = []
    for client in two_clients:
        html = post(client, **data(action="show", borrower=borrower.pk, **amounts(KS=2)))
        assert sorted(eis(html)) == ["KS-1", "KS-2"]
        forms.append({**form_data(html, "start"), "action": "reserve"})
    answers: list[tuple[int, str]] = []

    def book(client: Client, form: dict[str, Any]) -> None:
        try:
            response = client.post(URL, form)
            answers.append((response.status_code, response.content.decode()))
        finally:
            connections.close_all()

    threads = [
        threading.Thread(target=book, args=pair) for pair in zip(two_clients, forms, strict=True)
    ]
    with transaction.atomic():
        # Beide kommen bis zur Sperre der Teile, erst dann geht es weiter.
        list(Part.objects.select_for_update().filter(pk__in=[part.pk for part in parts]))
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 20
        while _waiting() < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert _waiting() == 2
    for thread in threads:
        thread.join(timeout=20)

    assert sorted(status for status, _ in answers) == [302, 400]
    loans = Loan.objects.filter(status=LoanStatus.RESERVED)
    assert sorted(loan.part_id for loan in loans) == sorted(part.pk for part in parts)
    refused = next(html for status, html in answers if status == 400)
    assert "ist im Zeitraum bereits vergeben" in refused
    # Ein neuer Versuch nimmt, was noch frei ist, und nennt den Rest.
    again = two_clients[0].post(URL, data(action="show", **amounts(KS=2))).content.decode()
    assert eis(again) == [spare.components.get().ei.removeprefix("DAV-HL-")]
    assert "Es fehlt: 1 × Klettersteigset." in again
