"""Prüfmodus im Browser (Parität 7): Seite, Scan, Ergebnisse, Abschluss, Rechte."""

import re
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Qualification, Role, User
from inspections import services
from inspections.models import InspectionRound, Outcome, RoundPart, RoundState
from inspections.round_views import scanned_ei
from inspections.services import next_inspection_due
from inventory.models import EventKind, Part
from inventory.services import record_event
from tests.helpers import make_inspector
from tests.html_forms import form_data
from tests.inspections.conftest import MakePart, in_days

pytestmark = pytest.mark.django_db
HTMX = {"HX-Request": "true"}


def ei(part: object) -> str:
    return str(part.components.get().ei)  # type: ignore[attr-defined]


def shown(text: str) -> str:
    """ID des Teils, das zu sehen ist; leer bei „Alle Teile“."""
    [part] = re.findall(r'<section id="runde"[^>]* data-part="(\d*)"', text)
    return str(part)


def view(client: Client, query: str = "", **headers: str) -> str:
    response = client.get(reverse("inspections:round_mode") + query, headers=headers)
    assert response.status_code == 200
    return response.content.decode()


@pytest.fixture
def expert_client(client: Client, inspector: User) -> Client:
    client.force_login(inspector)
    return client


@pytest.mark.parametrize(
    ("scanned", "expected"),
    [
        ("TST-P0001", "TST-P0001"),
        ("  tst-p0001 ", "tst-p0001"),
        ("https://psagent.example.org/q/TST-P0001", "TST-P0001"),
        ("https://psagent.example.org/q/AB%2012", "AB 12"),
    ],
)
def test_scanned_value_gives_the_ei(scanned: str, expected: str) -> None:
    assert scanned_ei(scanned) == expected


def test_unsigned_rounds_are_reachable_beside_an_open_round(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    """Weg von der Startseite zum Signieren (#237); der Prüfmodus zeigt sonst die offene Runde."""
    waiting = services.start_round(actor=inspector)
    services.record_result(
        waiting, make_part(), Outcome.PASSED, actor=inspector, next_due=in_days(365)
    )
    services.close_round(waiting, actor=inspector)
    open_ = services.start_round(actor=inspector)
    url = reverse("inspections:round_mode")
    protocol = reverse("inspections:round_protocol", args=[waiting.pk])

    page = expert_client.get(url, {"ansicht": "signatur"}).content.decode()

    assert protocol in page and "Prüfungsrunde beginnen" not in page
    assert f"#{open_.pk}" in page and "Weiter prüfen" in page
    assert protocol not in expert_client.get(url).content.decode()


def test_parity_7_start_and_continue(expert_client: Client, inspector: User) -> None:
    page = expert_client.get(reverse("inspections:round_mode")).content.decode()
    assert "Prüfungsrunde beginnen" in page

    expert_client.post(reverse("inspections:round_start"))
    page = expert_client.get(reverse("inspections:round_mode")).content.decode()

    round_ = services.open_round(inspector)
    assert round_ is not None and str(round_) in page
    assert 'id="scan-form"' in page and "jsQR-1.4.0.js" in page


def test_parity_7_scan_adds_and_opens_the_part_without_page_change(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    services.collect(round_, make_part(), actor=inspector)
    part = make_part()

    response = expert_client.post(
        reverse("inspections:round_scan", args=[round_.pk]),
        {"ei": f"https://psagent.example.org/q/{ei(part)}"},
        headers=HTMX,
    )

    text = response.content.decode()
    assert response.status_code == 200 and text.lstrip().startswith('<section id="runde"')
    assert shown(text) == str(part.pk) and "Teil 2 von 2 · 0 von 2 erfasst" in text
    assert services.pending_parts(round_)[1] == part


def test_unknown_ei_is_reported(expert_client: Client, inspector: User) -> None:
    round_ = services.start_round(actor=inspector)

    response = expert_client.post(
        reverse("inspections:round_scan", args=[round_.pk]), {"ei": "TST-NIX"}, headers=HTMX
    )

    assert "EI „TST-NIX“ ist unbekannt." in response.content.decode()


def test_parity_7_results_and_close(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    defect, ok = make_part(), make_part()
    for part in (defect, ok):
        services.collect(round_, part, actor=inspector)

    expert_client.post(
        reverse("inspections:round_result", args=[round_.pk, defect.pk]),
        {"outcome": Outcome.DEFECT, "comment": "Naht offen", "next_due": ""},
        headers=HTMX,
    )
    response = expert_client.post(
        reverse("inspections:round_result", args=[round_.pk, ok.pk]),
        {"outcome": Outcome.PASSED, "next_due": in_days(365).isoformat()},
        headers=HTMX,
    )
    assert "Erfasst (2)" in response.content.decode()

    response = expert_client.post(reverse("inspections:round_close", args=[round_.pk]), follow=True)

    assert round_.state() == RoundState.CLOSED
    page = response.content.decode()
    assert "sobald sie signiert ist" in page and "Abgeschlossen, noch nicht signiert" in page


def test_parity_7_each_part_needs_its_own_choice(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    """Festlegung: kein Sammelknopf und kein vorausgewähltes Ergebnis; ohne Wahl kein Ergebnis."""
    round_ = services.start_round(actor=inspector)
    first, second = make_part(), make_part()
    for part in (first, second):
        services.collect(round_, part, actor=inspector)

    page = expert_client.get(reverse("inspections:round_mode")).content.decode()
    response = expert_client.post(
        reverse("inspections:round_result", args=[round_.pk, first.pk]),
        {"next_due": in_days(365).isoformat()},
        headers=HTMX,
    )

    assert "übrigen" not in page and " checked" not in page
    assert page.count('name="outcome"') == len(Outcome.choices)  # ein Teil je Bildschirm (#287)
    assert "Bitte Ergebnis und gültiges Datum angeben" in response.content.decode()
    assert not round_.results.exists()


def test_retire_ignores_next_due(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    part = make_part()

    expert_client.post(
        reverse("inspections:round_result", args=[round_.pk, part.pk]),
        {"outcome": Outcome.RETIRE, "comment": "Kantenschaden", "next_due": in_days(365)},
    )

    [result] = round_.current_results()
    assert result.outcome == Outcome.RETIRE and result.next_due is None


@pytest.mark.parametrize("outcome", [Outcome.DEFECT, Outcome.RETIRE])
def test_missing_comment_is_reported(
    outcome: Outcome, expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    part = make_part()

    response = expert_client.post(
        reverse("inspections:round_result", args=[round_.pk, part.pk]),
        {"outcome": outcome, "comment": " "},
        headers=HTMX,
    )

    assert "braucht einen Kommentar" in response.content.decode()
    assert not round_.results.exists()


def test_cancel_needs_a_reason(expert_client: Client, inspector: User) -> None:
    round_ = services.start_round(actor=inspector)

    expert_client.post(reverse("inspections:round_cancel", args=[round_.pk]), {"comment": ""})
    assert round_.state() == RoundState.OPEN

    expert_client.post(reverse("inspections:round_cancel", args=[round_.pk]), {"comment": "Test"})
    assert round_.state() == RoundState.CANCELLED


def test_part_page_adds_to_round(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    part = make_part()
    page = expert_client.get(reverse("inventory:part_detail", args=[part.pk])).content.decode()

    expert_client.post(reverse("inspections:part_to_round", args=[part.pk]))

    assert "Zur Prüfungsrunde hinzufügen" in page
    round_ = services.open_round(inspector)
    assert round_ is not None and services.pending_parts(round_) == [part]


def put(client: Client, *parts: Part) -> Any:
    """Knopf „In Prüfungsrunde legen“ der Teileliste."""
    data = {"teil": [part.pk for part in parts], "start": "1"}
    return client.post(reverse("inspections:parts_to_round"), data, follow=True)


def test_marked_parts_go_into_a_new_round(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    """In der Reihenfolge der Liste, noch ohne Ergebnis; danach ist die ganze Runde zu sehen."""
    first, second, third = make_part(), make_part(), make_part()
    before = {part: (part.status(), next_inspection_due(part)) for part in (first, second, third)}

    response = put(expert_client, third, first)

    round_ = services.open_round(inspector)
    assert round_ is not None and services.pending_parts(round_) == [third, first]
    assert not round_.results.exists()
    page = response.content.decode()
    assert page.count("2 Teile in die Prüfungsrunde gelegt.") == 1
    assert shown(page) == "" and str(third) in page
    assert {part: (part.status(), next_inspection_due(part)) for part in before} == before


def test_marked_parts_join_the_open_round_once(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    first, second, third = make_part(), make_part(), make_part()
    round_ = services.start_round(actor=inspector)
    services.collect(round_, second, actor=inspector)

    page = put(expert_client, first, second, first).content.decode()
    again = put(expert_client, first, second, third).content.decode()
    nothing = put(expert_client, first, second).content.decode()

    assert services.pending_parts(round_) == [second, first, third]
    assert InspectionRound.objects.count() == 1
    assert "1 Teil in die Prüfungsrunde gelegt, 1 lag schon darin." in page
    assert "1 Teil in die Prüfungsrunde gelegt, 2 lagen schon darin." in again
    assert "Keine neuen Teile in die Prüfungsrunde gelegt, 2 lagen schon darin." in nothing


def test_marked_parts_go_in_all_or_none(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    """Ausgesonderte Teile gehören in keine Runde; dann beginnt auch keine leere."""
    part, retired = make_part(), make_part()
    record_event(retired, EventKind.RETIRED, actor=None, comment="Testgrund")

    page = put(expert_client, part, retired).content.decode()

    assert f"{retired} ist ausgesondert." in page
    assert services.open_round(inspector) is None


@pytest.mark.parametrize("values", [[], ["x"], ["²"], ["999999"], ["9" * 30]])
def test_without_marked_parts_nothing_happens(
    values: list[str], expert_client: Client, inspector: User
) -> None:
    response = expert_client.post(
        reverse("inspections:parts_to_round"), {"teil": values}, follow=True
    )

    assert "mindestens ein Teil markieren" in response.content.decode()
    assert services.open_round(inspector) is None


def test_only_the_round_button_carries_the_csrf_key(inspector: User, make_part: MakePart) -> None:
    """Die übrigen Knöpfe der Leiste rufen Adressen auf; dort soll der Schlüssel nicht stehen."""
    client = Client(enforce_csrf_checks=True)
    client.force_login(inspector)
    part, address = make_part(), reverse("inspections:parts_to_round")

    page = client.get(reverse("inventory:part_list")).content.decode()
    [form] = re.findall(
        rf'<form method="get" action="{reverse("inventory:part_export")}">.*?</form>', page, re.S
    )
    [key] = re.findall(r'name="csrfmiddlewaretoken" value="(\w+)"', form)
    [button] = re.findall(r"<button[^>]*csrfmiddlewaretoken[^>]*>", form)

    assert 'formmethod="post"' in button and f'formaction="{address}"' in button
    assert client.post(address, {"teil": part.pk}).status_code == 403
    assert services.open_round(inspector) is None
    assert client.post(address, {"teil": part.pk, "csrfmiddlewaretoken": key}).status_code == 302
    assert services.open_round(inspector) is not None


@pytest.mark.parametrize(
    ("role", "qualified"),
    [
        (Role.ADMIN, False),
        (Role.PPE_EXPERT, False),
        (Role.TRAINER, True),
        (Role.LENDER, False),
        (Role.VIEWER, False),
    ],
)
def test_marked_parts_need_a_valid_qualification(
    role: Role, qualified: bool, client: Client, make_part: MakePart
) -> None:
    client.force_login(make_inspector(role=role, qualified=qualified))
    part = make_part()

    page = client.get(reverse("inventory:part_list")).content.decode()

    assert put(client, part).status_code == put(client).status_code == 403
    assert not InspectionRound.objects.exists() and not RoundPart.objects.exists()
    assert "In Prüfungsrunde legen" not in page and "Als CSV" in page


def test_expired_qualification_is_refused(client: Client, make_part: MakePart) -> None:
    admin = make_inspector(role=Role.ADMIN, qualified=False)
    today = timezone.localdate()
    Qualification.objects.create(
        user=admin, valid_from=today - timedelta(days=400), valid_until=today - timedelta(days=1)
    )
    client.force_login(admin)

    assert put(client, make_part()).status_code == 403
    assert not RoundPart.objects.exists()


def test_retired_parts_are_not_offered_for_the_round(
    expert_client: Client, make_part: MakePart
) -> None:
    record_event(make_part(), EventKind.RETIRED, actor=None, comment="Testgrund")

    page = expert_client.get(reverse("inventory:part_list"), {"status": "retired"})

    assert "Als CSV" in page.content.decode()
    assert "In Prüfungsrunde legen" not in page.content.decode()


def test_home_links_round_mode(expert_client: Client) -> None:
    assert "Prüfmodus" in expert_client.get(reverse("home")).content.decode()


# --- Ein Teil je Bildschirm (#287) ---


def test_shows_the_first_part_without_result_or_the_chosen_one(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    assert shown(view(expert_client)) == ""  # noch keine Teile: Liste mit Scanfeld
    first, second, third = parts = [make_part() for _ in range(3)]
    for part in parts:
        services.collect(round_, part, actor=inspector)
    services.record_result(round_, first, Outcome.DEFECT, actor=inspector, comment="Riss")

    assert shown(view(expert_client)) == str(second.pk)
    assert shown(view(expert_client, f"?teil={third.pk}")) == str(third.pk)
    assert "Schon erfasst" in view(expert_client, f"?teil={first.pk}")
    # Ein Teil, das nicht zur Runde gehört, kommt durch Aufrufen der Adresse nicht auf die Liste.
    for value in (make_part().pk, "", "abc", "0"):
        assert shown(view(expert_client, f"?teil={value}")) == str(second.pk)
    assert len(services.collected(round_)) == 3


def test_list_shows_all_parts_and_closing(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    recorded, pending = make_part(), make_part()
    for part in (recorded, pending):
        services.collect(round_, part, actor=inspector)
    services.record_result(round_, recorded, Outcome.DEFECT, actor=inspector, comment="Riss")

    text = view(expert_client, "?ansicht=liste")

    assert shown(text) == ""
    assert ei(recorded) in text and ei(pending) in text
    assert "Noch ohne Ergebnis (1)" in text and "Erfasst (1)" in text
    assert "Runde abschließen" in text and "Runde abschließen" not in view(expert_client)


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["ohne JavaScript", "htmx"])
def test_saving_leads_to_the_next_part_without_result(
    headers: dict[str, str], expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    """In der Reihenfolge des Scans ab dem gespeicherten Teil, dann von vorn; zuletzt die Liste."""
    round_ = services.start_round(actor=inspector)
    parts = [make_part() for _ in range(4)]
    for part in parts:
        services.collect(round_, part, actor=inspector)

    def save(index: int) -> str:
        response = expert_client.post(
            reverse("inspections:round_result", args=[round_.pk, parts[index].pk]),
            {"outcome": Outcome.PASSED, "next_due": in_days(365).isoformat()},
            headers=headers,
            follow=True,
        )
        return response.content.decode()

    assert shown(save(1)) == str(parts[2].pk)
    assert shown(save(2)) == str(parts[3].pk)
    assert shown(save(3)) == str(parts[0].pk)
    text = save(0)
    assert shown(text) == "" and "Alle Teile haben ein Ergebnis" in text


def test_changing_a_result_leads_back_to_the_list(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    recorded, pending = make_part(), make_part()
    for part in (recorded, pending):
        services.collect(round_, part, actor=inspector)
    services.record_result(round_, recorded, Outcome.DEFECT, actor=inspector, comment="Riss")

    response = expert_client.post(
        reverse("inspections:round_result", args=[round_.pk, recorded.pk]),
        {"outcome": Outcome.DEFECT, "comment": "Riss, 3 cm"},
        follow=True,
    )

    text = response.content.decode()
    assert shown(text) == "" and "(geändert)" in text and "Riss, 3 cm" in text


def test_refused_scan_and_result_stay_on_the_part(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    parts = [make_part(), make_part()]
    for part in parts:
        services.collect(round_, part, actor=inspector)
    here = str(parts[1].pk)

    scan = expert_client.post(
        reverse("inspections:round_scan", args=[round_.pk]),
        {"ei": "TST-NIX", "teil": here},
        headers=HTMX,
    )
    result = expert_client.post(
        reverse("inspections:round_result", args=[round_.pk, here]),
        {"outcome": Outcome.DEFECT, "comment": ""},
        headers=HTMX,
    )

    assert shown(scan.content.decode()) == shown(result.content.decode()) == here


def test_dropping_leads_to_the_next_part_or_stays_on_the_list(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    parts = [make_part() for _ in range(3)]
    for part in parts:
        services.collect(round_, part, actor=inspector)

    def drop(index: int, **data: str) -> str:
        url = reverse("inspections:round_drop", args=[round_.pk, parts[index].pk])
        return expert_client.post(url, data, headers=HTMX).content.decode()

    assert shown(drop(1)) == str(parts[2].pk)
    text = drop(0, ansicht="liste")
    assert shown(text) == "" and "Noch ohne Ergebnis (1)" in text
    text = drop(2)
    assert shown(text) == "" and "Noch keine Teile." in text


def test_closing_too_early_shows_the_list(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    first, second = make_part(), make_part()
    services.record_result(round_, first, Outcome.DEFECT, actor=inspector, comment="Riss")
    services.collect(round_, second, actor=inspector)

    response = expert_client.post(reverse("inspections:round_close", args=[round_.pk]), follow=True)

    text = response.content.decode()
    assert shown(text) == "" and "1 Teil(e) ohne Ergebnis" in text
    assert round_.state() == RoundState.OPEN


def test_htmx_gets_only_the_section(expert_client: Client, inspector: User) -> None:
    """`Vary`, damit der Browser den Abschnitt bei „Zurück“ nicht als ganze Seite zeigt."""
    services.start_round(actor=inspector)
    url = reverse("inspections:round_mode") + "?ansicht=liste"

    part, page = expert_client.get(url, headers=HTMX), expert_client.get(url)

    assert part.content.decode().lstrip().startswith("<section") and b"<html" in page.content
    assert "HX-Request" in part["Vary"] and "HX-Request" in page["Vary"]


def test_htmx_reloads_the_page_when_the_round_is_over(
    expert_client: Client, inspector: User
) -> None:
    """In einem anderen Tab beendet: Sonst stünde die ganze Seite im Abschnitt der Runde."""
    round_ = services.start_round(actor=inspector)
    services.cancel_round(round_, actor=inspector, comment="Doppelt begonnen")
    url = reverse("inspections:round_mode")

    response = expert_client.get(f"{url}?ansicht=liste", headers=HTMX)

    assert response["HX-Redirect"] == url and response.content == b""
    assert "HX-Request" in response["Vary"]
    assert "Keine offene Prüfungsrunde." in view(expert_client)


def test_paper_hint_stands_before_the_first_part_and_stays_reachable(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    """#206: offen, bis das erste Ergebnis steht, danach zum Aufklappen."""
    round_ = services.start_round(actor=inspector)
    first, second = make_part(), make_part()
    for part in (first, second):
        services.collect(round_, part, actor=inspector)
    summary = "<summary>Papierformulare aus dem Notbetrieb</summary>"

    text = view(expert_client)
    assert text.index("Vor dem Prüfen: Papierformulare") < text.index("<article")
    assert summary not in text

    services.record_result(round_, first, Outcome.DEFECT, actor=inspector, comment="Riss")
    for query in ("", "?ansicht=liste"):
        text = view(expert_client, query)
        assert summary in text and text.count("Vor dem Prüfen: Papierformulare") == 1


@pytest.mark.parametrize("query", ["", "?ansicht=liste"])
def test_same_number_of_queries_for_10_and_60_parts(
    query: str, expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)

    def fill(count: int) -> int:
        while len(services.collected(round_)) < count:
            part = make_part()
            services.collect(round_, part, actor=inspector)
            if part.pk % 2:
                services.record_result(
                    round_, part, Outcome.DEFECT, actor=inspector, comment="Riss"
                )
        with CaptureQueriesContext(connection) as queries:
            view(expert_client, query)
        return len(queries)

    view(expert_client, query)
    assert fill(10) == fill(60)


# --- Rechte ---


def test_expired_qualification_is_refused_everywhere(client: Client, make_part: MakePart) -> None:
    """Verbotener Fall: Läuft die Sachkunde während der Runde ab, geht nichts mehr."""
    expert = make_inspector(qualified=False)
    today = timezone.localdate()
    Qualification.objects.create(
        user=expert,
        valid_from=today - timedelta(days=30),
        valid_until=today - timedelta(days=1),
        evidence="Lehrgang PSA-Sachkunde (Testdaten)",
    )
    client.force_login(expert)
    part = make_part()
    # Die Runde gab es schon vor dem Ablauf, deshalb hier nicht über die Fachlogik.
    round_ = InspectionRound.objects.create(inspector=expert)
    RoundPart.objects.create(round=round_, part=part)

    for query in ("", f"?teil={part.pk}", "?ansicht=liste"):
        assert client.get(reverse("inspections:round_mode") + query).status_code == 403
    for name, args, data in (
        ("round_scan", [round_.pk], {"ei": ei(part)}),
        ("round_drop", [round_.pk, part.pk], {}),
        ("round_result", [round_.pk, part.pk], {"outcome": Outcome.DEFECT, "comment": "Riss"}),
        ("round_close", [round_.pk], {}),
    ):
        url = reverse(f"inspections:{name}", args=args)
        assert client.post(url, data, headers=HTMX).status_code == 403
    assert services.pending_parts(round_) == [part] and not round_.results.exists()


def test_foreign_round_is_not_found(client: Client, inspector: User, make_part: MakePart) -> None:
    """Verbotener Fall: Eine andere sachkundige Person erreicht die Runde nicht."""
    round_ = services.start_round(actor=inspector)
    client.force_login(make_inspector())

    response = client.post(
        reverse("inspections:round_scan", args=[round_.pk]), {"ei": ei(make_part())}
    )

    assert response.status_code == 404
    assert services.pending_parts(round_) == []


@pytest.mark.parametrize("role", [Role.TRAINER, Role.LENDER, Role.VIEWER])
def test_below_ppe_expert_sees_no_round_mode(
    role: Role, client: Client, make_part: MakePart
) -> None:
    client.force_login(make_inspector(role=role))
    part = make_part()

    page = client.get(reverse("inventory:part_detail", args=[part.pk])).content.decode()

    assert client.get(reverse("inspections:round_mode")).status_code == 403
    assert client.post(reverse("inspections:part_to_round", args=[part.pk])).status_code == 403
    assert "Zur Prüfungsrunde hinzufügen" not in page


def test_expert_without_qualification_is_refused(client: Client) -> None:
    client.force_login(make_inspector(qualified=False))

    assert client.get(reverse("inspections:round_mode")).status_code == 403


def test_change_shows_a_missing_date_as_missing(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    """#276: „Ändern“ ersetzt ein bewusst leeres Datum nicht durch den Vorschlag +1 Jahr."""
    round_ = services.start_round(actor=inspector)
    part = make_part()
    services.collect(round_, part, actor=inspector)
    url = reverse("inspections:round_result", args=[round_.pk, part.pk])
    page = expert_client.get(reverse("inspections:round_mode")).content.decode()
    assert form_data(page, "next_due")["next_due"] == [services.suggest_next_due(12).isoformat()]
    data = {"outcome": Outcome.DEFECT, "comment": "Naht offen", "next_due": ""}
    expert_client.post(url, data, headers=HTMX)
    page = view(expert_client, f"?teil={part.pk}")

    change = form_data(page, "next_due")
    expert_client.post(url, {**change, "comment": "Naht offen, 3 cm"}, headers=HTMX)

    assert change["next_due"] == [""]
    result = round_.current_results().get()
    assert (result.comment, result.next_due) == ("Naht offen, 3 cm", None)


def test_changing_to_passed_still_needs_a_date(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    round_ = services.start_round(actor=inspector)
    part = make_part()
    services.collect(round_, part, actor=inspector)
    services.set_result(round_, part, Outcome.DEFECT, actor=inspector, comment="Naht offen")

    page = expert_client.post(
        reverse("inspections:round_result", args=[round_.pk, part.pk]),
        {"outcome": Outcome.PASSED, "comment": "Naht ist in Ordnung", "next_due": ""},
        headers=HTMX,
    ).content.decode()

    assert "braucht das Datum der nächsten Prüfung" in page
    assert round_.current_results().get().outcome == Outcome.DEFECT
