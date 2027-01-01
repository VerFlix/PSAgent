"""Inventur abschließen (#227): vermisste Teile sperren, Protokoll festhalten, Rechte."""

import io
import threading
from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from accounts.models import Role, User
from core import chain
from core.append_only import AppendOnlyError
from inventory.lock_reasons import FixedReason, has_reason
from inventory.models import EventKind, Part, PartStatus
from inventory.services import record_event
from lending.services import LendingError, create_borrower, reserve
from stocktake import results, services, supplements
from stocktake.models import EndKind, Stocktake, StocktakeReport
from stocktake.results import Group
from stocktake.services import MissingChangedError, StocktakeError, StocktakeOverError
from tests.helpers import make_inspector
from tests.stocktake.conftest import LendOut, MakePart

pytestmark = pytest.mark.django_db


def scan(stocktake: Stocktake, ei: str, actor: User) -> services.Scanned:
    return services.scan(stocktake, ei, uuid4(), actor=actor)


def status(part: Part) -> PartStatus:
    return Part.objects.get(pk=part.pk).status()


def missing_ids(stocktake: Stocktake) -> set[int]:
    return {row.part.pk for row in results.build(stocktake).of(Group.MISSING)}


@pytest.fixture
def running(make_part: MakePart, trainer: User, lender: User) -> Stocktake:
    """DAV-HL-G-1 ist gescannt, DAV-HL-G-2 fehlt."""
    make_part("DAV-HL-G-1")
    make_part("DAV-HL-G-2")
    stocktake = services.start(actor=trainer)
    scan(stocktake, "DAV-HL-G-1", lender)
    return stocktake


def part(ei: str) -> Part:
    return Part.objects.get(components__ei=ei)


def test_missing_part_is_locked_and_cannot_be_lent(running: Stocktake, trainer: User) -> None:
    gone = part("DAV-HL-G-2")

    services.close(running, {gone.pk}, actor=trainer)

    assert (status(gone), status(part("DAV-HL-G-1"))) == (PartStatus.LOCKED, PartStatus.RELEASED)
    lock = part("DAV-HL-G-2").current_lock()
    assert lock is not None and lock.actor == trainer
    assert has_reason(lock, FixedReason.MISSING)
    assert lock.comment == f"vermisst: bei der {running} nicht gefunden"
    today = timezone.localdate()
    borrower = create_borrower("Kim Beispiel", address="Teststraße 1", email="k@example.org")
    with pytest.raises(LendingError):
        reserve(borrower, [gone], today, today + timedelta(days=2), actor=trainer)
    assert chain.verify() == []


def test_only_an_expert_unlocks_a_found_part(
    client: Client, running: Stocktake, trainer: User
) -> None:
    gone = part("DAV-HL-G-2")
    services.close(running, {gone.pk}, actor=trainer)
    client.force_login(trainer)

    with pytest.raises(PermissionDenied):
        record_event(gone, EventKind.UNLOCKED, actor=trainer, comment="wieder da")
    answer = client.post(reverse("inventory:part_unlock", args=[gone.pk]), {"comment": "da"})
    assert answer.status_code == 403
    assert status(gone) == PartStatus.LOCKED

    record_event(gone, EventKind.UNLOCKED, actor=make_inspector(), comment="wieder da")
    assert status(gone) == PartStatus.RELEASED


def test_scan_of_a_missing_part_says_who_can_unlock(
    client: Client, running: Stocktake, trainer: User, lender: User
) -> None:
    services.close(running, missing_ids(running), actor=trainer)
    client.force_login(lender)
    url = reverse("stocktake:scan", args=[services.start(actor=trainer).pk])

    answer = client.post(
        url,
        {"ei": "DAV-HL-G-2", "client_id": uuid4()},
        headers={"Accept": "application/json"},
    ).json()

    assert "War vermisst, ist wieder da!" in answer["text"]
    assert "Sperrlager" not in answer["text"]


def test_lent_retired_and_locked_parts_are_left_alone(
    running: Stocktake, make_part: MakePart, lend_out: LendOut, trainer: User
) -> None:
    lent, retired, damaged, new = (make_part() for _ in range(4))
    old = running.started_at - timedelta(days=1)
    Part.objects.filter(pk__in=[lent.pk, retired.pk, damaged.pk]).update(created_at=old)
    lend_out(lent)
    record_event(retired, EventKind.RETIRED, actor=None, comment="Testgrund")
    record_event(damaged, EventKind.LOCKED, actor=None, comment="Naht offen")
    gone = part("DAV-HL-G-2")
    assert missing_ids(running) == {gone.pk, damaged.pk}

    services.close(running, {gone.pk, damaged.pk}, actor=trainer)

    assert [status(p) for p in (lent, retired, new)] == [
        PartStatus.RELEASED,
        PartStatus.RETIRED,
        PartStatus.RELEASED,
    ]
    lock = Part.objects.get(pk=damaged.pk).current_lock()
    assert lock is not None and lock.comment == "Naht offen"
    rows = {row["part"]: row for row in running.report.content["groups"]["missing"]}
    assert (rows[damaged.pk]["locked"], rows[damaged.pk]["newly_locked"]) == (True, False)
    assert rows[gone.pk]["newly_locked"] is True


def test_scan_after_the_list_was_shown_stops_the_close(
    client: Client, running: Stocktake, trainer: User, lender: User
) -> None:
    """Gesperrt wird nur, was die Person auf der Seite als fehlend gesehen hat."""
    client.force_login(trainer)
    url = reverse("stocktake:close", args=[running.pk])
    shown = str(part("DAV-HL-G-2").pk)
    assert f'name="fehlt" value="{shown}"' in client.get(url).content.decode()
    scan(running, "DAV-HL-G-2", lender)

    answer = client.post(url, {"fehlt": shown, "uebertragen": "ja"})

    assert answer.status_code == 409
    assert "Inzwischen hat sich geändert" in answer.content.decode()
    assert 'name="fehlt" value=""' in answer.content.decode()
    assert services.current() == running
    assert status(part("DAV-HL-G-2")) == PartStatus.RELEASED


@pytest.mark.parametrize("sent", ["", "x", "999999999", "²"])
def test_wrong_list_locks_nothing(
    sent: str, client: Client, running: Stocktake, trainer: User
) -> None:
    client.force_login(trainer)
    answer = client.post(
        reverse("stocktake:close", args=[running.pk]), {"fehlt": sent, "uebertragen": "ja"}
    )
    assert answer.status_code == 409
    assert services.current() == running


def test_close_needs_the_confirmation_and_a_scan(
    client: Client, running: Stocktake, trainer: User
) -> None:
    client.force_login(trainer)
    url = reverse("stocktake:close", args=[running.pk])
    fields = {"fehlt": part("DAV-HL-G-2").pk, "comment": "Keller folgt"}
    answer = client.post(url, fields)
    assert answer.status_code == 400 and "Keller folgt" in answer.content.decode()
    assert services.current() == running
    services.cancel(running, "Versuch", actor=trainer)

    empty = services.start(actor=trainer)
    with pytest.raises(StocktakeError, match="noch nichts gescannt"):
        services.close(empty, missing_ids(empty), actor=trainer)


def test_after_the_close_nothing_changes_the_report(
    client: Client, running: Stocktake, trainer: User, lender: User
) -> None:
    gone = part("DAV-HL-G-2")
    services.close(running, {gone.pk}, actor=trainer)
    report = StocktakeReport.objects.get()
    before = report.content

    for change in (report.save, report.delete, StocktakeReport.objects.all().delete):
        with pytest.raises(AppendOnlyError):
            change()
    for sql in (
        "UPDATE stocktake_stocktakereport SET content = '{}'",
        "DELETE FROM stocktake_stocktakereport",
        "UPDATE stocktake_stocktakeend SET kind = 'cancelled', comment = 'x'",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql)
    with pytest.raises(StocktakeOverError):
        scan(running, "DAV-HL-G-2", lender)
    with pytest.raises(StocktakeOverError):
        services.close(running, {gone.pk}, actor=trainer)
    with pytest.raises(StocktakeOverError):
        services.cancel(running, "doch nicht", actor=trainer)

    # Auch spätere Änderungen am Teil ändern die Seite nicht.
    record_event(gone, EventKind.UNLOCKED, actor=make_inspector(), comment="wieder da")
    client.force_login(lender)
    page = client.get(reverse("stocktake:result", args=[running.pk])).content.decode()
    assert "als vermisst gesperrt" in page and "1 von 2" in page
    report.refresh_from_db()
    assert report.content == before
    assert chain.verify() == []


def test_report_and_pdf_say_who_when_what(
    client: Client, running: Stocktake, make_part: MakePart, lend_out: LendOut, trainer: User
) -> None:
    lender = running.scans.get().actor
    lender.first_name, lender.last_name = "Alex", "Muster"
    lender.save()
    scan(running, "DAV-HL-G-404", lender)
    lend_out(make_part("DAV-HL-G-3"))
    supplements.add_size(part("DAV-HL-G-1").components.get(), "M", actor=trainer)
    services.close(running, missing_ids(running), actor=trainer, comment="#strong[Keller] fehlt")
    client.force_login(lender)

    answer = client.get(reverse("stocktake:protocol", args=[running.pk]))

    assert answer["Content-Type"] == "application/pdf"
    pages = PdfReader(io.BytesIO(answer.content)).pages
    text = " ".join(" ".join(page.extract_text() for page in pages).split())
    for expected in (
        "1 von 2",
        "Alex Muster (2)",
        "DAV-HL-G-2",
        "als vermisst gesperrt",
        "DAV-HL-G-404",
        "Größen nachgetragen (1)",
        "#strong[Keller] fehlt",
    ):
        assert expected in text, expected
    page = client.get(reverse("stocktake:result", args=[running.pk])).content.decode()
    for shown in (text, page, str(running.report.content)):
        assert "Kim Beispiel" not in shown
    assert "Alex" not in str(running.report.content)


def test_no_pdf_before_the_close_or_after_a_cancel(
    client: Client, running: Stocktake, trainer: User
) -> None:
    client.force_login(trainer)
    url = reverse("stocktake:protocol", args=[running.pk])
    assert client.get(url).status_code == 404
    services.cancel(running, "Versuch", actor=trainer)
    assert client.get(url).status_code == 404
    assert not StocktakeReport.objects.exists()
    assert status(part("DAV-HL-G-2")) == PartStatus.RELEASED


def test_lender_cannot_close(client: Client, running: Stocktake, lender: User) -> None:
    gone = part("DAV-HL-G-2")
    with pytest.raises(PermissionDenied):
        services.close(running, {gone.pk}, actor=lender)
    client.force_login(lender)
    url = reverse("stocktake:close", args=[running.pk])

    assert client.get(url).status_code == 403
    assert client.post(url, {"fehlt": gone.pk, "uebertragen": "ja"}).status_code == 403
    assert services.current() == running


def test_viewer_gets_no_report(client: Client, running: Stocktake, trainer: User) -> None:
    services.close(running, missing_ids(running), actor=trainer)
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    for name in ("result", "protocol", "close"):
        assert client.get(reverse(f"stocktake:{name}", args=[running.pk])).status_code == 403


@pytest.mark.django_db(transaction=True)
def test_scan_and_close_at_the_same_time(make_part: MakePart, trainer: User, lender: User) -> None:
    """Entweder zählt der Scan und nichts wird gesperrt, oder er wird als zu spät abgewiesen."""
    make_part("DAV-HL-G-1")
    for number in range(2, 8):
        gone = make_part(f"DAV-HL-G-{number}")
        stocktake = services.start(actor=trainer)
        for other in range(1, number):
            scan(stocktake, f"DAV-HL-G-{other}", lender)
        barrier = threading.Barrier(2)
        outcome: dict[str, str] = {}

        def run(
            name: str,
            step: object,
            barrier: threading.Barrier = barrier,
            into: dict[str, str] = outcome,
        ) -> None:
            try:
                barrier.wait()
                step()  # type: ignore[operator]
                into[name] = "ok"
            except StocktakeError as error:
                into[name] = type(error).__name__
            finally:
                connection.close()

        steps = {
            "scan": lambda s=stocktake, n=number: scan(s, f"DAV-HL-G-{n}", lender),
            "close": lambda s=stocktake, g=gone: services.close(s, {g.pk}, actor=trainer),
        }
        threads = [threading.Thread(target=run, args=item) for item in steps.items()]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        if outcome["close"] == "ok":
            assert outcome["scan"] == "StocktakeOverError"
            assert stocktake.end.kind == EndKind.CLOSED
            assert status(gone) == PartStatus.LOCKED
            record_event(gone, EventKind.UNLOCKED, actor=None, comment="nächster Durchgang")
        else:
            assert outcome == {"scan": "ok", "close": MissingChangedError.__name__}
            assert status(gone) == PartStatus.RELEASED
            services.cancel(stocktake, "nächster Durchgang", actor=trainer)
    assert chain.verify() == []
