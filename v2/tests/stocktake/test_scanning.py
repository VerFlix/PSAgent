"""Inventur: beginnen, scannen, beenden (#227). Kein Scan geht verloren, keiner zählt doppelt."""

import threading
from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connections, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from core import chain
from core.append_only import AppendOnlyError
from inventory.labels import target_url
from stocktake import services
from stocktake.models import Stocktake, StocktakeEnd, StocktakeScan
from stocktake.services import Outcome, StocktakeError, StocktakeOverError
from tests.helpers import make_inspector
from tests.stocktake.conftest import MakePart

pytestmark = pytest.mark.django_db


def scan(stocktake: Stocktake, ei: str, actor: User) -> services.Scanned:
    return services.scan(stocktake, ei, uuid4(), actor=actor)


# --- Gleichzeitig ---


@pytest.mark.django_db(transaction=True)
def test_two_people_scan_at_the_same_time(
    make_part: MakePart, trainer: User, lender: User, other_lender: User
) -> None:
    """Beide scannen dieselben zehn Teile, jede Person dazu fünf eigene: 20 Teile, keins doppelt."""
    eis = [f"DAV-HL-G-{number}" for number in range(1, 21)]
    for ei in eis:
        make_part(ei)
    stocktake = services.start(actor=trainer)
    shelves = {lender: eis[:15], other_lender: eis[:10][::-1] + eis[15:]}
    errors: list[BaseException] = []
    outcomes: list[Outcome] = []
    barrier = threading.Barrier(2)

    def work(person: User, shelf: list[str]) -> None:
        try:
            barrier.wait(timeout=10)
            for ei in shelf:
                outcomes.append(scan(stocktake, ei, person).outcome)
        except BaseException as error:  # im Test gesammelt und geprüft
            errors.append(error)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=work, args=item) for item in shelves.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    assert sorted(s.ei for s in stocktake.scans.all()) == sorted(eis)
    assert outcomes.count(Outcome.COUNTED) == 20
    assert outcomes.count(Outcome.AGAIN) == 10
    assert chain.verify() == []


@pytest.mark.django_db(transaction=True)
def test_the_same_scan_twice_at_the_same_time_counts_once(
    make_part: MakePart, trainer: User, lender: User
) -> None:
    """Das Handy schickt nach einem Abbruch noch einmal, während der erste Versuch noch läuft."""
    make_part("DAV-HL-G-1")
    stocktake = services.start(actor=trainer)
    client_id = uuid4()
    outcomes: list[Outcome] = []
    barrier = threading.Barrier(2)

    def send() -> None:
        try:
            barrier.wait(timeout=10)
            outcomes.append(services.scan(stocktake, "DAV-HL-G-1", client_id, actor=lender).outcome)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=send) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert outcomes == [Outcome.COUNTED, Outcome.COUNTED]
    assert stocktake.scans.count() == 1


def test_database_refuses_a_second_scan_of_the_same_ei(trainer: User, lender: User) -> None:
    stocktake = services.start(actor=trainer)
    first = scan(stocktake, "TST-X", lender).scan

    with pytest.raises(DatabaseError), transaction.atomic():
        StocktakeScan.objects.create(
            stocktake=stocktake,
            client_id=uuid4(),
            ei="tst-x",
            ei_key=first.ei_key,
            scanned_at=timezone.now(),
            actor=lender,
        )


# --- Was ein Scan sein kann ---


def test_label_typing_and_spelling_mean_the_same_part(
    make_part: MakePart, trainer: User, lender: User
) -> None:
    make_part("DAV HL/G 7")
    stocktake = services.start(actor=trainer)

    first = scan(stocktake, target_url("DAV HL/G 7"), lender)
    second = scan(stocktake, " dav hl/g7 ", lender)

    assert (first.outcome, second.outcome) == (Outcome.COUNTED, Outcome.AGAIN)
    assert second.scan == first.scan


def test_unknown_ei_is_kept(trainer: User, lender: User) -> None:
    stocktake = services.start(actor=trainer)

    scanned = scan(stocktake, "DAV-HL-G-404", lender)

    assert scanned.outcome == Outcome.UNKNOWN
    assert stocktake.scans.get().ei == "DAV-HL-G-404"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "\x00",
        "PSAGENT-THEKE:geheim",
        "psagent-theke:geheim",
        "https://psagent.example/q/PSAGENT-THEKE:geheim",
        "123/00/456789*1000*2001*2001*01011990",
        "123/00/456789",
        "12300456789",
        "https://example.org/werbung",
        "x" * 101,
    ],
)
def test_what_is_no_label_is_refused_and_never_stored(
    raw: str, trainer: User, lender: User
) -> None:
    """Zugangsdaten und Geburtsdatum dürfen nicht in eine Tabelle, die nur angehängt wird."""
    stocktake = services.start(actor=trainer)

    with pytest.raises(StocktakeError) as error:
        scan(stocktake, raw, lender)

    assert "geheim" not in str(error.value)
    assert not StocktakeScan.objects.exists()


def test_an_ei_that_looks_like_a_member_number_still_counts(
    make_part: MakePart, trainer: User, lender: User
) -> None:
    make_part("12300456789")
    stocktake = services.start(actor=trainer)

    assert scan(stocktake, "12300456789", lender).outcome == Outcome.COUNTED


def test_time_of_the_device_counts_only_if_plausible(trainer: User, lender: User) -> None:
    stocktake = services.start(actor=trainer)
    Hour = timedelta(hours=1)  # noqa: N806
    wrong = {"A": stocktake.started_at - Hour, "B": timezone.now() + Hour}
    for ei, moment in wrong.items():
        kept = services.scan(stocktake, ei, uuid4(), actor=lender, scanned_at=moment).scan
        assert kept.scanned_at != moment
    right = timezone.now()

    kept = services.scan(stocktake, "C", uuid4(), actor=lender, scanned_at=right).scan

    assert kept.scanned_at == right


# --- Beginn und Ende ---


def test_only_one_runs_at_a_time(trainer: User) -> None:
    services.start(actor=trainer)

    with pytest.raises(StocktakeError, match="läuft noch"):
        services.start(actor=trainer, kind_code="H")


def test_unknown_kind_is_refused(trainer: User) -> None:
    with pytest.raises(StocktakeError, match="Diese Art gibt es nicht"):
        services.start(actor=trainer, kind_code="ZZZ")


def test_after_the_end_no_scan_counts_but_a_repeated_one_is_confirmed(
    trainer: User, lender: User
) -> None:
    """Ging nur die Antwort verloren, erfährt das Handy auch nach dem Ende, dass es gezählt hat."""
    stocktake = services.start(actor=trainer)
    client_id = uuid4()
    services.scan(stocktake, "TST-1", client_id, actor=lender)
    services.cancel(stocktake, "nur ein Versuch", actor=trainer)

    with pytest.raises(StocktakeOverError):
        scan(stocktake, "TST-2", lender)
    assert services.scan(stocktake, "TST-1", client_id, actor=lender).outcome == Outcome.UNKNOWN
    assert stocktake.scans.count() == 1
    assert services.current() is None


def test_cancel_needs_a_reason_and_works_once(trainer: User) -> None:
    stocktake = services.start(actor=trainer)
    with pytest.raises(StocktakeError, match="warum"):
        services.cancel(stocktake, "  ", actor=trainer)
    services.cancel(stocktake, "nur ein Versuch", actor=trainer)

    with pytest.raises(StocktakeOverError):
        services.cancel(stocktake, "noch einmal", actor=trainer)


def test_tables_are_append_only_and_chained(trainer: User, lender: User) -> None:
    stocktake = services.start(actor=trainer)
    scan(stocktake, "TST-1", lender)
    services.cancel(stocktake, "nur ein Versuch", actor=trainer)

    for model in (Stocktake, StocktakeScan, StocktakeEnd):
        with pytest.raises(AppendOnlyError):
            model.objects.all().delete()
        with pytest.raises(DatabaseError), transaction.atomic():
            model._base_manager.all().delete()
    assert chain.verify() == []


# --- Rechte ---


def test_rights_in_the_services(trainer: User, lender: User) -> None:
    viewer = make_inspector(role=Role.VIEWER, qualified=False)
    with pytest.raises(PermissionDenied):
        services.start(actor=lender)
    stocktake = services.start(actor=trainer)

    with pytest.raises(PermissionDenied):
        scan(stocktake, "TST-1", viewer)
    with pytest.raises(PermissionDenied):
        services.cancel(stocktake, "darf ich nicht", actor=lender)
    assert not StocktakeScan.objects.exists()
    assert services.current() == stocktake


@pytest.mark.parametrize("name", ["index", "scan_page", "scan", "result", "start", "cancel"])
def test_viewer_is_refused_everywhere(name: str, client: Client, trainer: User) -> None:
    stocktake = services.start(actor=trainer)
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    url = reverse(f"stocktake:{name}", args=[] if name in ("index", "start") else [stocktake.pk])

    for response in (client.get(url), client.post(url, {"ei": "TST-1", "client_id": uuid4()})):
        assert response.status_code == 403
    assert not StocktakeScan.objects.exists()


def test_lender_scans_but_does_not_start_or_cancel(
    client: Client, lender: User, trainer: User
) -> None:
    client.force_login(lender)
    assert client.post(reverse("stocktake:start")).status_code == 403
    assert services.current() is None
    stocktake = services.start(actor=trainer)

    cancelled = client.post(reverse("stocktake:cancel", args=[stocktake.pk]), {"comment": "x"})
    page = client.get(reverse("stocktake:result", args=[stocktake.pk])).content.decode()

    assert cancelled.status_code == 403
    assert services.current() == stocktake
    assert "Inventur abbrechen" not in page
    assert client.get(reverse("stocktake:scan_page", args=[stocktake.pk])).status_code == 200


# --- Antworten an das Handy ---


def test_json_answers(client: Client, make_part: MakePart, trainer: User, lender: User) -> None:
    make_part("DAV-HL-G-1", name="Gurt Kestrel")
    stocktake = services.start(actor=trainer)
    client.force_login(lender)
    url = reverse("stocktake:scan", args=[stocktake.pk])
    json = {"Accept": "application/json"}

    ok = client.post(url, {"ei": "DAV-HL-G-1", "client_id": uuid4()}, headers=json)
    bad = client.post(url, {"ei": "PSAGENT-THEKE:geheim", "client_id": uuid4()}, headers=json)
    no_id = client.post(url, {"ei": "DAV-HL-G-1", "client_id": "x"}, headers=json)
    services.cancel(stocktake, "nur ein Versuch", actor=trainer)
    late = client.post(url, {"ei": "DAV-HL-G-2", "client_id": uuid4()}, headers=json)

    assert (ok.status_code, ok.json()["count"], ok.json()["tone"]) == (200, 1, "success")
    assert "Gurt Kestrel" in ok.json()["title"]
    assert bad.status_code == no_id.status_code == 400
    assert "geheim" not in bad.content.decode()
    assert late.status_code == 409
    assert "zählt nicht mehr" in late.json()["text"]


def test_works_without_javascript(client: Client, trainer: User) -> None:
    client.force_login(trainer)
    started = client.post(reverse("stocktake:start"), {"art": "H"}, follow=True)
    stocktake = services.current()
    assert stocktake is not None
    assert "nur Helm" in started.content.decode()

    client_id = started.context["client_id"]
    url = reverse("stocktake:scan", args=[stocktake.pk])
    page = client.post(url, {"ei": "TST-1", "client_id": client_id}, follow=True)

    assert "Nicht im System" in page.content.decode()
    assert stocktake.scans.count() == 1
