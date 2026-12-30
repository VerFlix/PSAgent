"""Entleiher löschen (#170): Notfallmappen mit seinem Namen gehen mit, die Nummern bleiben.

Eine Mappe nennt die laufenden Ausleihen mit Namen. War die neueste betroffen, entsteht eine neue,
damit auch die Offline-Kopien auf den Vereinsgeräten ersetzt werden.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import StringIO
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from core import chain
from emergency import backfill
from emergency import binder as service
from emergency.models import Binder, FormSheet
from lending.models import Borrower, Loan
from lending.services import cancel, create_borrower, lend, reserve, return_loans
from privacy.models import Erasure
from privacy.services import PrivacyError, erase_borrower
from tests.counter.test_session_race import wait_for_blocked_query
from tests.emergency.test_backfill_loans import (
    SCAN,
    checkout,
    days,
    ei,
    make_part,
    printed,
    real_today,
    with_return,
)
from tests.emergency.test_binder import text_of
from tests.helpers import make_inspector
from tests.lending.conftest import MakePart, checkout_kwargs, return_kwargs

__all__ = ["make_part", "real_today"]
pytestmark = pytest.mark.django_db
NAME = "Quirin Mappenprobe"
DUE = date(timezone.localdate().year + 4, 1, 1)  # Löschfrist einer heutigen Rückgabe


@pytest.fixture
def commit(django_capture_on_commit_callbacks: Any) -> Any:
    return lambda: django_capture_on_commit_callbacks(execute=True)


def lent(make_part: MakePart, lender: User, name: str = NAME) -> list[Loan]:
    borrower = create_borrower(name, address="Teststraße 9", phone="0000 9")
    booking = lend(borrower, [make_part()], days(0), days(2), **checkout_kwargs(lender))
    return list(booking.loans.all())


def borrower_of(loans: list[Loan]) -> Borrower:
    return loans[0].booking.borrower


def broken(payload: dict[str, Any]) -> bytes:
    raise RuntimeError("Typst")


def files() -> set[int]:
    """Nummern der Mappen, deren Datei noch da ist."""
    return {binder.pk for binder in Binder.objects.all() if service.path_of(binder).exists()}


def names_in_files() -> str:
    return " ".join(
        text_of(service.path_of(binder).read_bytes())
        for binder in Binder.objects.filter(pk__in=files())
    )


# --- Neueste Mappe betroffen ---


def test_binder_with_erased_name_is_replaced(
    client: Client, make_part: MakePart, lender: User, commit: Any
) -> None:
    loans = lent(make_part, lender)
    other = lent(make_part, lender, "Kai Anders")
    old = [service.create_binder(actor=None) for _ in range(2)]
    assert NAME in names_in_files()
    return_loans(loans, **return_kwargs(lender))
    rows = [list(model.objects.order_by("pk").values()) for model in (Binder, FormSheet)]
    client.force_login(lender)
    etag = client.get(reverse("emergency:latest"))["ETag"]

    with commit():
        erase_borrower(borrower_of(loans), actor=None)

    new = service.latest_binder()
    assert new is not None and files() == {new.pk}
    assert new.pk not in {binder.pk for binder in old}
    text = names_in_files()
    assert NAME not in text
    assert borrower_of(other).display_name in text  # laufende Ausleihen anderer bleiben
    # Die Vereinsgeräte fragen mit dem alten ETag und bekommen die neue Mappe.
    response = client.get(reverse("emergency:latest"), headers={"If-None-Match": etag})
    assert response.status_code == 200 and response["ETag"] == f'"{new.sha256}"' != etag
    # Einträge und Formularnummern der alten Mappen bleiben unverändert in der Kette.
    kept = [
        list(Binder.objects.exclude(pk=new.pk).order_by("pk").values()),
        list(FormSheet.objects.exclude(binder=new).order_by("pk").values()),
    ]
    assert kept == rows
    assert chain.verify() == []


def test_binder_with_cancelled_reservation_is_replaced(
    make_part: MakePart, lender: User, commit: Any
) -> None:
    borrower = create_borrower(NAME, address="Teststraße 9", phone="0000 9")
    booking = reserve(borrower, [make_part()], days(3), days(5), actor=lender)
    old = service.create_binder(actor=None)
    assert NAME in names_in_files()
    cancel(list(booking.loans.all()), actor=lender)

    with commit():
        erase_borrower(borrower, actor=None)

    assert old.pk not in files() and len(files()) == 1
    assert NAME not in names_in_files()


def test_binder_from_before_the_backfill_is_replaced(
    make_part: MakePart, lender: User, commit: Any
) -> None:
    """Rückgabe auf Papier vor zwei Tagen, Mappe von heute, danach erst nachgetragen.

    Die Rückgabe trägt das Datum vom Papier; die Mappe nennt den Entleiher trotzdem noch.
    """
    printed()
    form = backfill.capture_loan_form(
        "A-00001",
        [(SCAN, "scan.pdf")],
        checkout(ei(make_part()), borrower_name=NAME),
        actor=lender,
    )
    borrower = form.loan_form.borrower
    assert borrower is not None
    old = service.create_binder(actor=None)
    assert NAME in names_in_files()
    part = Loan.objects.get(booking__borrower=borrower).part
    data = with_return({"eis": [ei(part)], "issued_on": None})
    backfill.capture_loan_form("A-00002", [(SCAN, "scan.pdf")], data, actor=lender)

    with commit():
        erase_borrower(borrower, actor=None)

    assert old.pk not in files()
    assert NAME not in names_in_files()


@pytest.mark.django_db(transaction=True)
def test_daily_run_creates_one_binder_for_several_borrowers(
    make_part: MakePart, lender: User
) -> None:
    several = [lent(make_part, lender, f"{NAME} {number}") for number in range(3)]
    old = service.create_binder(actor=None)
    for loans in several:
        return_loans(loans, **return_kwargs(lender))

    call_command("loeschfristen", f"--stichtag={DUE}", stdout=StringIO())

    assert Erasure.objects.filter(by_deadline=True).count() == 3
    assert Binder.objects.count() == 2 and old.pk not in files()
    assert NAME not in names_in_files()


# --- Neueste Mappe nicht betroffen ---


def test_only_older_binders_go_when_the_latest_is_newer(
    make_part: MakePart, lender: User, commit: Any
) -> None:
    loans = lent(make_part, lender)
    old = service.create_binder(actor=None)
    return_loans(loans, **return_kwargs(lender))
    latest = service.create_binder(actor=None)
    before = service.path_of(latest).read_bytes()

    with commit():
        erase_borrower(borrower_of(loans), actor=None)

    assert files() == {latest.pk} and old.pk != latest.pk
    assert service.path_of(latest).read_bytes() == before
    assert Binder.objects.count() == 2


def test_no_binder_is_created_without_one(make_part: MakePart, lender: User, commit: Any) -> None:
    loans = lent(make_part, lender)
    return_loans(loans, **return_kwargs(lender))

    with commit():
        erase_borrower(borrower_of(loans), actor=None)

    assert not Binder.objects.exists() and not FormSheet.objects.exists()


def test_borrower_without_loans_touches_no_binder(commit: Any) -> None:
    binder = service.create_binder(actor=None)

    with commit():
        erase_borrower(create_borrower(NAME), actor=None)

    assert files() == {binder.pk} and Binder.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_binder_waits_for_a_return_in_progress(make_part: MakePart, lender: User) -> None:
    """Rückgabe schon in der Kette, aber noch nicht gespeichert: Die Mappe nennt den Namen nicht.

    Sonst wäre sie jünger als der letzte Vorgang und bliebe beim Löschen liegen.
    """
    loans = lent(make_part, lender)

    def create() -> Binder:
        try:
            return service.create_binder(actor=None)
        finally:
            connection.close()  # Verbindung dieses Threads

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            return_loans(loans, **return_kwargs(lender))
            running = pool.submit(create)
            wait_for_blocked_query()
        binder = running.result(timeout=30)
    assert NAME not in names_in_files()

    erase_borrower(borrower_of(loans), actor=None)

    assert files() == {binder.pk}


# --- Nicht erlaubt, abgebrochen, gescheitert ---


def test_refused_erasure_keeps_the_binder(make_part: MakePart, lender: User, commit: Any) -> None:
    """Verbotene Fälle: falsche Rolle und offene Ausleihe; die Mappe bleibt."""
    loans = lent(make_part, lender)
    binder = service.create_binder(actor=None)

    with commit(), pytest.raises(PrivacyError, match="offene Ausleihen"):
        erase_borrower(borrower_of(loans), actor=None)
    return_loans(loans, **return_kwargs(lender))
    expert = make_inspector(role=Role.PPE_EXPERT)
    with commit(), pytest.raises(PermissionDenied):
        erase_borrower(borrower_of(loans), actor=expert)

    assert files() == {binder.pk}


def test_binder_goes_only_after_the_commit(
    make_part: MakePart, lender: User, django_capture_on_commit_callbacks: Any
) -> None:
    loans = lent(make_part, lender)
    binder = service.create_binder(actor=None)
    return_loans(loans, **return_kwargs(lender))

    with django_capture_on_commit_callbacks(execute=False):
        erase_borrower(borrower_of(loans), actor=None)

    assert files() == {binder.pk}


def test_failed_new_binder_is_retried_by_the_daily_run(
    make_part: MakePart, lender: User, commit: Any
) -> None:
    """Ohne neue Mappe bleibt die alte: für den Notfall und damit der nächste Lauf es nachholt."""
    loans = lent(make_part, lender)
    old = service.create_binder(actor=None)
    return_loans(loans, **return_kwargs(lender))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(service, "_render", broken)
        with pytest.raises(RuntimeError, match="Typst"), commit():
            erase_borrower(borrower_of(loans), actor=None)
    assert Erasure.objects.exists() and files() == {old.pk}

    call_command("loeschfristen", stdout=StringIO())

    assert old.pk not in files() and len(files()) == 1
    assert NAME not in names_in_files()


# --- Täglicher Lauf ---


@pytest.mark.django_db(transaction=True)
def test_daily_run_erases_everyone_before_the_new_binder_fails(
    make_part: MakePart, lender: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Das Löschen hängt nicht an Typst: Erst der letzte Schritt scheitert, sichtbar im Timer."""
    several = [lent(make_part, lender, f"{NAME} {number}") for number in range(3)]
    old = service.create_binder(actor=None)
    for loans in several:
        return_loans(loans, **return_kwargs(lender))
    monkeypatch.setattr(service, "_render", broken)
    out = StringIO()

    with pytest.raises(RuntimeError, match="Typst"):
        call_command("loeschfristen", f"--stichtag={DUE}", stdout=out)

    assert Erasure.objects.count() == 3
    assert all(f"Entleiher #{borrower_of(loans).pk}," in out.getvalue() for loans in several)
    assert "3 Entleiher gelöscht." in out.getvalue()
    assert "Anmeldeprotokolle vor dem" in out.getvalue()
    assert files() == {old.pk}


def test_daily_run_removes_binder_restored_from_backup(
    make_part: MakePart, lender: User, commit: Any
) -> None:
    """Dateien aus der Sicherung sind älter als die Datenbank: Die Mappe mit Namen ist zurück."""
    loans = lent(make_part, lender)
    old = service.create_binder(actor=None)
    pdf = service.path_of(old).read_bytes()
    return_loans(loans, **return_kwargs(lender))
    with commit():
        erase_borrower(borrower_of(loans), actor=None)
    [latest] = files()
    service.path_of(old).write_bytes(pdf)
    out = StringIO()

    call_command("loeschfristen", "--probelauf", stdout=out)
    assert files() == {old.pk, latest}
    assert "Probelauf: 1 Notfallmappe mit gelöschten Entleihern: würde gelöscht." in out.getvalue()

    call_command("loeschfristen", stdout=out)
    assert files() == {latest}
    assert "\n1 Notfallmappe mit gelöschten Entleihern: gelöscht." in out.getvalue()
    assert NAME not in out.getvalue()


def test_daily_run_is_silent_without_affected_binders(make_part: MakePart, lender: User) -> None:
    lent(make_part, lender)
    binder = service.create_binder(actor=None)
    out = StringIO()

    call_command("loeschfristen", stdout=out)

    assert files() == {binder.pk} and "Notfallmappe" not in out.getvalue()
