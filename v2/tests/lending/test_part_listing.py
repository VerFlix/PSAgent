"""Teileliste (#289): Filter mit Anzahl, Status, Belegung, keine Namen (Parität 4, 6, 20)."""

import re
from datetime import date
from html import unescape

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import Role, User
from inventory import listing
from inventory.models import EventKind, Part
from inventory.services import create_system, record_event
from lending.models import Borrower
from lending.services import lend, reserve, unavailability_by_part
from tests.helpers import make_inspector
from tests.lending.conftest import DAY, TODAY, MakePart, checkout_kwargs

pytestmark = pytest.mark.django_db

LIST = reverse("inventory:part_list")
Stock = dict[str, Part]


@pytest.fixture
def stock(
    make_part: MakePart, borrower: Borrower, lender: User, monkeypatch: pytest.MonkeyPatch
) -> Stock:
    """Je Lage ein Teil, dazu Mischfälle; Arten und Größen gemischt."""

    def out(part: Part, first: int, last: int) -> None:
        start, end = TODAY + first * DAY, TODAY + last * DAY
        lend(borrower, [part], start, end, **checkout_kwargs(lender))

    def event(part: Part, kind: EventKind) -> None:
        record_event(part, kind, actor=None, comment="Testgrund")

    parts = {
        "frei": make_part(ei="DAV-HL-G-10", size="M-XL"),
        "frei_9": make_part(ei="DAV-HL-G-9", size="S"),
        "unterwegs": make_part(ei="DAV-HL-H-1", designation="Helm"),
        "vorab": make_part(ei="DAV-HL-H-2", designation="Helm"),
        "reserviert": make_part(ei="DAV-HL-H-3", designation="Helm"),
        "gesperrt": make_part(ei="DAV-HL-G-3", size="L"),
        "gesperrt_faellig": make_part(ei="DAV-HL-G-4", size="M", next_due=TODAY - DAY),
        "faellig": make_part(ei="TST-Altbestand", next_due=TODAY - DAY),
        "heute_faellig": make_part(ei="DAV-HL-S-1", designation="Seil", next_due=TODAY),
        "neu": make_part(ei="DAV-HL-S-2", designation="Seil", released=False),
        "keine_psa": make_part(ei="TST-Beutel", designation="Beutel", released=False),
        "ausgesondert": make_part(ei="DAV-HL-H-4", designation="Helm"),
        "ueberfaellig": make_part(ei="DAV-HL-G-5", size="L"),
    }
    out(parts["unterwegs"], -1, 3)
    out(parts["vorab"], 1, 5)
    reserve(borrower, [parts["reserviert"]], TODAY, TODAY + 2 * DAY, actor=lender)
    event(parts["gesperrt"], EventKind.LOCKED)
    event(parts["gesperrt_faellig"], EventKind.LOCKED)
    event(parts["keine_psa"], EventKind.NO_PPE_SET)
    event(parts["ausgesondert"], EventKind.RETIRED)
    with monkeypatch.context() as earlier:
        earlier.setattr("lending.services.today", lambda: TODAY - 9 * DAY)
        out(parts["ueberfaellig"], -9, -2)
    return parts


def names(found: list[listing.Row], stock: Stock) -> set[str]:
    by_part = {part.pk: name for name, part in stock.items()}
    return {by_part[row.part.pk] for row in found}


def tags(row: listing.Row) -> list[str]:
    return [tag.text for tag in row.tags]


# --- Filter ---


def test_status_filters(stock: Stock) -> None:
    expected = {
        "free": {"frei", "frei_9", "vorab", "heute_faellig", "keine_psa"},
        "lent": {"unterwegs", "vorab", "ueberfaellig"},
        "locked": {"gesperrt", "gesperrt_faellig"},
        "due": {"faellig", "gesperrt_faellig"},
        "new": {"neu"},
        "retired": {"ausgesondert"},
    }

    shown = {status: names(listing.build({"status": status}).rows, stock) for status in expected}

    assert shown == expected


@pytest.mark.parametrize("params", [{}, {"status": "released"}, {"art": "XYZ", "groesse": "9"}])
def test_without_a_known_filter_everything_in_stock(params: dict[str, str], stock: Stock) -> None:
    found = listing.build(params)

    assert names(found.rows, stock) == set(stock) - {"ausgesondert"}
    assert not found.filtered


def test_kind_and_size_filters(stock: Stock) -> None:
    def show(**params: str) -> set[str]:
        return names(listing.build(params).rows, stock)

    assert show(art="H") == {"unterwegs", "vorab", "reserviert"}
    assert show(art="sonstige") == {"faellig", "keine_psa"}
    assert show(groesse="M") == {"frei", "gesperrt_faellig"}  # M–XL passt für M
    assert show(groesse="L", status="locked") == {"gesperrt"}
    assert show(art="H", groesse="M") == set()


def test_system_counts_for_each_of_its_kinds(db: None) -> None:
    system = create_system("Set", [{"ei": "DAV-HL-G-1", "size": "M"}, {"ei": "DAV-HL-KS-1"}])

    for params in ({"art": "G"}, {"art": "KS"}, {"groesse": "M"}):
        assert [row.part for row in listing.build(params).rows] == [system]


@pytest.mark.parametrize(
    "start",
    [
        {},
        {"q": "Klettergurt"},
        {"status": "locked"},
        {"art": "G", "q": "dav-hl"},
        {"groesse": "L", "status": "free"},
        {"status": "retired", "art": "H"},
        {"von": "2026-10-19", "bis": "2026-10-20"},
        {"von": "2026-10-19", "bis": "2026-10-20", "status": "free", "art": "H", "q": "helm"},
    ],
)
def test_every_number_matches_the_list_behind_it(
    start: dict[str, str], client: Client, stock: Stock
) -> None:
    """Jede Zahl stimmt mit der Liste überein, die der Filter öffnet, auch zusammen mit anderen."""
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    page = client.get(LIST, start)
    found: listing.Listing = page.context["listing"]
    seen = 0

    for options in (found.status.options, found.kind.options, found.size.options):
        assert sum(option.selected for option in options) == 1
        for option in options:
            behind = client.get(LIST + option.url)
            assert len(behind.context["rows"]) == option.count, option
            assert behind.content.decode().count('name="teil"') == option.count
            assert f'href="{option.url}"' in unescape(page.content.decode())
            seen += option.count
        chosen = next(option for option in options if option.selected)
        assert chosen.count == len(found.rows)
    assert seen


def test_empty_kinds_and_sizes_are_left_out_unless_chosen(stock: Stock) -> None:
    def labels(found: listing.Filter) -> list[str]:
        return [option.label for option in found.options]

    everything, locked = listing.build({}), listing.build({"status": "locked", "art": "LVS"})

    assert labels(everything.kind) == ["alle", "Klettergurt", "Helm", "Seil", "Sonstige"]
    assert labels(everything.size) == ["alle", "S", "M", "L", "XL"]
    assert labels(locked.kind) == ["alle", "Klettergurt", "LVS-Gerät"]
    assert locked.kind.chosen == "LVS-Gerät"
    assert len(everything.status.options) == len(locked.status.options) == 7


# --- Zeilen ---


def test_status_says_why_a_part_is_not_free(stock: Stock) -> None:
    by_part = {part.pk: name for name, part in stock.items()}

    shown = {by_part[row.part.pk]: tags(row) for row in listing.load()}

    assert shown == {
        "frei": ["frei"],
        "frei_9": ["frei"],
        "unterwegs": ["unterwegs bis 18.10."],
        "vorab": ["frei", "unterwegs bis 20.10."],  # Ausleihe beginnt erst morgen
        "reserviert": ["reserviert bis 17.10."],
        "ueberfaellig": ["überfällig seit 13.10."],
        "gesperrt": ["gesperrt"],
        "gesperrt_faellig": ["gesperrt", "Prüfung fällig"],
        "faellig": ["Prüfung fällig"],
        "heute_faellig": ["frei"],  # Die Prüfung gilt noch heute.
        "neu": ["neu, nicht freigegeben"],
        "keine_psa": ["frei"],
        "ausgesondert": ["ausgesondert"],
    }


def test_later_reservation_does_not_count_today(
    borrower: Borrower, lender: User, make_part: MakePart
) -> None:
    reserve(borrower, [make_part()], TODAY + DAY, TODAY + 3 * DAY, actor=lender)

    [row] = listing.load()

    assert tags(row) == ["frei"]


def test_retired_part_on_loan_is_only_retired(
    borrower: Borrower, lender: User, make_part: MakePart
) -> None:
    """Zurückzugeben bleibt es unter „Ausleihen“; in der Liste zählt es nicht mehr zum Bestand."""
    part = make_part()
    lend(borrower, [part], TODAY, TODAY + DAY, **checkout_kwargs(lender))
    record_event(part, EventKind.RETIRED, actor=None, comment="Testgrund")

    [row] = listing.load()

    assert tags(row) == ["ausgesondert"]
    assert [option.label for option in listing.build({}).status.options if option.count] == [
        "Ausgesondert"
    ]


def test_free_follows_the_lending_rule(stock: Stock) -> None:
    """„frei“ steht genau dort, wo die Verleihregel für heute nichts einwendet."""
    reasons = unavailability_by_part(stock.values(), TODAY, TODAY)

    for row in listing.load():
        assert row.free == (not reasons[row.part.pk])
        assert ("frei" in tags(row)) == row.free
        assert row.tags


def test_the_loan_that_ends_first_counts(
    borrower: Borrower, lender: User, make_part: MakePart
) -> None:
    part = make_part()
    lend(borrower, [part], TODAY, TODAY + DAY, **checkout_kwargs(lender))
    lend(borrower, [part], TODAY + 5 * DAY, TODAY + 6 * DAY, **checkout_kwargs(lender))

    [row] = [row for row in listing.load() if row.part == part]

    assert row.lent_until == TODAY + DAY


def test_rows_are_sorted_by_name_then_number(stock: Stock) -> None:
    eis = [
        row.part.components.all()[0].ei
        for row in listing.build({"q": "Klettergurt"}).rows
        if row.part.name == "Klettergurt"
    ]

    assert eis[:5] == [f"DAV-HL-G-{number}" for number in (3, 4, 5, 9, 10)]


def row_of(page: str, part: Part) -> str:
    [found] = [row for row in page.split("<tr") if f'value="{part.pk}"' in row]
    text = unescape(re.sub(r"<[^>]+>", " ", found.split(">", 1)[1]))
    return " ".join(text.split())


def test_row_shows_size_and_next_inspection(client: Client, stock: Stock) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    page = client.get(LIST).content.decode()

    assert "M–XL" in row_of(page, stock["frei"])
    assert "14.10.2026" in row_of(page, stock["faellig"])
    assert "keine PSA" in row_of(page, stock["keine_psa"])


def test_system_names_its_components(client: Client) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    system = create_system("Set", [{"ei": f"TST-B{number}"} for number in range(1, 5)])

    text = row_of(client.get(LIST).content.decode(), system)

    assert "System, 4 Bauteile" in text
    assert "TST-B1 +3" in text


# --- Belegung der nächsten vier Wochen ---


def booked(rows: list[listing.Row], stock: Stock) -> dict[str, tuple[list[str], list[str]]]:
    """Je belegtem Teil die Texte und die Arten der Balken."""
    by_part = {part.pk: name for name, part in stock.items()}
    return {
        by_part[row.part.pk]: (
            [entry.text for entry in row.bookings],
            [strip.kind for strip in row.lane.strips],
        )
        for row in rows
        if row.bookings or row.lane.strips
    }


def test_bookings_of_the_next_four_weeks(stock: Stock) -> None:
    found = listing.build({})

    assert (found.axis.first, found.axis.last) == (date(2026, 10, 12), date(2026, 11, 8))
    assert booked(found.rows, stock) == {
        "unterwegs": (["unterwegs 14.10.–18.10."], ["lent"]),
        "vorab": (["unterwegs 16.10.–20.10."], ["lent"]),
        "reserviert": (["reserviert 15.10.–17.10."], ["reserved"]),
        # Schraffiert bis heute, darüber der vereinbarte Zeitraum.
        "ueberfaellig": (["überfällig seit 13.10."], ["late", "lent"]),
    }


def test_only_bookings_in_sight(borrower: Borrower, lender: User, make_part: MakePart) -> None:
    """Mehrere je Teil, älteste zuerst; was nach den vier Wochen beginnt, fehlt."""
    part, later = make_part(), make_part()
    last = date(2026, 11, 8)
    reserve(borrower, [part], last, last + 5 * DAY, actor=lender)
    lend(borrower, [part], TODAY, TODAY + DAY, **checkout_kwargs(lender))
    reserve(borrower, [later], last + DAY, last + 5 * DAY, actor=lender)

    shown = {row.part: [entry.text for entry in row.bookings] for row in listing.build({}).rows}

    assert shown == {part: ["unterwegs 15.10.–16.10.", "reserviert 08.11.–13.11."], later: []}


def test_page_shows_bookings_as_bars_and_as_text(client: Client, stock: Stock) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    page = client.get(LIST, {"art": "H", "status": "lent"}).content.decode()

    [row] = [row for row in page.split("<tr") if f'value="{stock["unterwegs"].pk}"' in row]
    assert 'title="unterwegs 14.10.–18.10."' in row
    assert '<span class="visually-hidden">unterwegs 14.10.–18.10.</span>' in row
    assert 'class="bar bar-lent"' in row
    assert page.count('id="axis-grid"') == 1


# --- Frei im Zeitraum ---

PERIODS = [
    (TODAY, TODAY),
    (TODAY + DAY, TODAY + 3 * DAY),
    (TODAY + 4 * DAY, TODAY + 5 * DAY),
    (TODAY + 30 * DAY, TODAY + 400 * DAY),  # über die nächste Prüfung hinaus
]


def span(start: date, end: date) -> dict[str, str]:
    return {"von": start.isoformat(), "bis": end.isoformat()}


@pytest.mark.parametrize("period", PERIODS)
@pytest.mark.parametrize("query", ["", "helm"])
def test_free_in_a_period_is_what_the_calendar_finds(
    period: tuple[date, date], query: str, client: Client, stock: Stock
) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    params = {**span(*period), "q": query}

    calendar = client.get(reverse("lending:calendar"), params).context["availability"]["rows"]
    everything = client.get(LIST, params).context["rows"]
    free = client.get(LIST, {**params, "status": "free"}).context["rows"]

    expected = {row["part"]: list(row["reasons"]) for row in calendar}
    assert expected
    assert {entry["part"]: list(entry["row"].reasons) for entry in everything} == expected
    assert {entry["part"] for entry in free} == {
        part for part, reasons in expected.items() if not reasons
    }


def test_period_replaces_the_status_of_today_and_names_the_reason(
    client: Client, stock: Stock
) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    page = client.get(LIST, span(TODAY + 4 * DAY, TODAY + 5 * DAY)).content.decode()

    assert ">19.10.–20.10.2026</th>" in page and "Status heute" not in page
    assert re.search(r"Helm DAV-HL-H-1 frei ", row_of(page, stock["unterwegs"]))
    assert "nicht frei ist im Zeitraum bereits vergeben" in row_of(page, stock["vorab"])
    assert "nicht frei ist gesperrt" in row_of(page, stock["gesperrt"])
    assert "unterwegs bis" not in page


def test_axis_starts_with_the_period(stock: Stock) -> None:
    found = listing.build(span(date(2026, 12, 30), date(2027, 1, 2)))

    assert found.axis.first == date(2026, 12, 28)
    assert [strip.kind for strip in found.axis.wanted] == ["wanted"]
    assert str(found.period) == "30.12.2026–02.01.2027"
    assert booked(found.rows, stock) == {}
    assert listing.build({}).axis.wanted == ()


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"von": "2026-10-20", "bis": "2026-10-19"}, "„bis“ liegt vor „von“."),
        (span(TODAY - 5 * DAY, TODAY - 3 * DAY), "Der Zeitraum beginnt in der Vergangenheit."),
        (span(TODAY - DAY, TODAY + DAY), "Der Zeitraum beginnt in der Vergangenheit."),
        ({"von": "2026-10-20"}, "bitte „von“ und „bis“ angeben"),
        ({"bis": "2026-10-20"}, "bitte „von“ und „bis“ angeben"),
        ({"von": "20.10.2026", "bis": "2026-10-21"}, "bitte „von“ und „bis“ angeben"),
        ({"von": "0001-01-01", "bis": "9999-12-31"}, "bitte „von“ und „bis“ angeben"),
    ],
)
def test_senseless_period_shows_today_and_says_so(
    params: dict[str, str], message: str, client: Client, stock: Stock
) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    page = client.get(LIST, {**params, "status": "free"})

    text = page.content.decode()
    assert message in text and "Die Liste zeigt den Stand von heute." in text
    assert "Status heute" in text
    assert [entry["row"] for entry in page.context["rows"]] == listing.build(
        {"status": "free"}
    ).rows


def test_period_keeps_the_other_filters(client: Client, stock: Stock) -> None:
    """Suche und Zeitraum nehmen die gewählten Filter mit; zurück auf heute geht einzeln."""
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    params = {"art": "H", "q": "helm", "status": "lent", **span(TODAY, TODAY + DAY)}

    page = client.get(LIST, params).content.decode()

    [search] = re.findall(r'<form method="get" class="list-search".*?</form>', page, re.DOTALL)
    [period] = re.findall(r'<form method="get" class="drop-box.*?</form>', page, re.DOTALL)
    for name in ("art", "status", "von", "bis"):
        assert f'<input type="hidden" name="{name}" value="{params[name]}">' in search
    for name, value in {"art": "H", "q": "helm", "status": "free"}.items():
        assert period.count(f'<input type="hidden" name="{name}" value="{value}">') == 1
    assert period.count('name="status"') == period.count('name="von"') == 1
    assert 'value="2026-10-15"' in period and 'value="2026-10-16"' in period
    assert "?q=helm&status=lent&art=H" in unescape(period)


# --- Seite ---


def test_list_names_nobody(client: Client, stock: Stock) -> None:
    """Jede Rolle sieht die Liste; wer ein Teil hat, steht auf keiner Seite davon."""
    for role in (Role.VIEWER, Role.ADMIN):
        client.force_login(make_inspector(role=role, qualified=False))
        for params in (
            {},
            {"status": "lent"},
            {"q": "Kim"},
            {"q": "Beispiel"},
            {"von": "2026-10-14", "bis": "2026-10-20"},
        ):
            page = client.get(LIST, params).content.decode()
            [table] = re.findall(r"<main.*</main>", page, re.DOTALL)
            if "q" not in params:  # auch nicht im Quelltext, etwa an den Balken
                assert not re.search("Kim|Teststraße|example.org|Testperson", table)
            text = unescape(re.sub(r"<[^>]+>", " ", table))
            assert "Teile filtern" in table
            assert not re.search("Kim|Teststraße|example.org|Testperson", text)
    assert listing.build({"q": "Kim"}).rows == []


def test_filters_stay_when_searching(client: Client, stock: Stock) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    page = client.get(LIST, {"status": "locked", "art": "G", "q": "gurt", "x": "1"})

    text = page.content.decode()
    assert '<input type="hidden" name="status" value="locked">' in text
    assert '<input type="hidden" name="art" value="G">' in text
    assert 'name="groesse"' not in text and 'name="x"' not in text
    assert 'name="q" value="gurt"' in text
    assert "Filter aufheben" in text
    assert "Filter aufheben" not in client.get(LIST).content.decode()


@pytest.mark.parametrize(
    ("role", "allowed"), [(Role.VIEWER, False), (Role.LENDER, False), (Role.TRAINER, True)]
)
def test_create_menu_from_trainer_up(role: Role, allowed: bool, client: Client) -> None:
    client.force_login(make_inspector(role=role, qualified=False))
    page = client.get(LIST).content.decode()

    for name in ("product_create", "system_create", "series_create"):
        assert (f'href="{reverse(f"inventory:{name}")}"' in page) == allowed


def test_empty_result_offers_a_way_back(client: Client, stock: Stock) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    page = client.get(LIST, {"q": "gibt-es-nicht", "status": "locked"}).content.decode()

    assert "Keine Teile gefunden" in page and "Filter aufheben" in page
    assert 'name="teil"' not in page


@pytest.mark.parametrize("view", ["inventory:part_list", "inventory:part_archive"])
def test_null_character_in_the_search_is_ignored(view: str, client: Client) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    assert client.get(reverse(view), {"q": "\x00"}).status_code == 200
