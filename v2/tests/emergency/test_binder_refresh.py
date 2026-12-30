"""Notfallmappe automatisch erneuern (#246).

Festlegung Felix, 30.12.2026: Nicht nach jeder Änderung, sondern kurze Zeit nach der letzten.
Mehrere Ausgaben oder Prüfungsrunden hintereinander ergeben so eine Mappe. Der Timer ruft den
Befehl alle 10 Minuten auf; Signieren und Verleih hängen nie an der Mappe.
"""

from datetime import datetime, timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from emergency import binder as service
from emergency.binder import MAX_AGE, MAX_WAIT, QUIET, Changes
from emergency.models import Binder
from inspections.models import InspectionRound, Outcome
from inspections.services import close_round, record_result, start_round
from inspections.signature import SignatureError
from inventory.models import EventKind, Part
from inventory.services import create_product, record_event, update_component
from lending.models import Borrower
from lending.services import cancel, lend, reserve, return_loans
from tests.emergency.test_binder import pdf_of, text_of
from tests.helpers import make_inspector, signed_inspection
from tests.lending.conftest import DAY, TODAY, MakePart, checkout_kwargs, return_kwargs
from tests.signing import sign, signed_protocol, signing_environment

pytestmark = pytest.mark.django_db
MINUTE = timedelta(minutes=1)


@pytest.fixture
def inspector(db: None) -> User:
    return make_inspector()


def soon() -> datetime:
    """Der nächste Lauf, nachdem lange genug Ruhe war."""
    return timezone.now() + QUIET + MINUTE


def closed_round(inspector: User, part: Part) -> InspectionRound:
    round_ = start_round(actor=inspector)
    record_result(
        round_, part, Outcome.PASSED, actor=inspector, next_due=timezone.localdate() + 300 * DAY
    )
    close_round(round_, actor=inspector)
    return round_


# --- Prüfungsrunde ---


def test_round_reaches_the_binder(make_part: MakePart, inspector: User) -> None:
    """Der übliche Fall: Das Teil war schon freigegeben, nur die nächste Prüfung ist neu."""
    part = make_part()
    service.create_binder(actor=None)
    due = timezone.localdate() + 300 * DAY

    signed_inspection(inspector, [part], next_due=due)
    assert service.refresh() is None  # eben erst signiert: noch warten
    binder = service.refresh(now=soon())

    assert binder is not None and binder == service.latest_binder()
    assert binder.created_by is None
    assert f"{due:%d.%m.%Y}" in text_of(pdf_of(binder))


def test_rounds_in_a_row_make_one_binder(make_part: MakePart, inspector: User) -> None:
    first, second = make_part(), make_part()
    service.create_binder(actor=None)

    for part, days in ((first, 300), (second, 301)):
        signed_inspection(inspector, [part], next_due=timezone.localdate() + days * DAY)
        assert service.refresh() is None
    binder = service.refresh(now=soon())

    assert binder is not None and Binder.objects.count() == 2
    text = text_of(pdf_of(binder))
    for days in (300, 301):
        assert f"{timezone.localdate() + days * DAY:%d.%m.%Y}" in text
    assert service.refresh(now=soon()) is None  # seitdem keine Änderung


def test_rejected_signature_makes_no_binder(make_part: MakePart, inspector: User) -> None:
    """Auch Abschließen allein zählt nicht: Die Ergebnisse wirken erst mit der Signatur."""
    part = make_part(released=False)
    service.create_binder(actor=None)
    round_ = closed_round(inspector, part)

    with pytest.raises(SignatureError):
        sign(round_, actor=inspector, pdf=b"%PDF-1.7 ohne Signatur")

    assert service.refresh(now=soon()) is None


def test_failure_leaves_the_round_signed_and_is_made_up_for(
    make_part: MakePart, inspector: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = make_part(released=False)
    old = service.create_binder(actor=None)
    signed_inspection(inspector, [part])

    def broken(payload: dict[str, Any]) -> bytes:
        raise RuntimeError("Typst")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_render", broken)
        with pytest.raises(RuntimeError):  # der Timer meldet den Fehler an Uptime Kuma
            service.refresh(now=soon())

    part.refresh_from_db()
    assert part.events.filter(kind=EventKind.RELEASED).exists()
    assert service.latest_binder() == old
    assert service.refresh(now=soon()) is not None


# --- Andere Änderungen ---


def test_every_change_shown_in_the_binder_counts(
    make_part: MakePart, borrower: Borrower, lender: User, inspector: User
) -> None:
    part, other = make_part(), make_part()
    service.create_binder(actor=None)

    def changed(what: str) -> None:
        assert service.refresh(now=soon()) is not None, what
        assert service.refresh(now=soon()) is None, what

    record_event(part, EventKind.LOCKED, actor=lender, comment="Naht offen")
    changed("Sperre")
    record_event(part, EventKind.UNLOCKED, actor=inspector, comment="Naht genäht")
    changed("Entsperren")
    create_product({"designation": "Helm neu", "ei": "TST-NEU-1"})
    changed("neues Teil")
    update_component(part.components.get(), actor=inspector, designation="Gurt neu")
    changed("Bauteil geändert")
    booking = lend(borrower, [part], TODAY, TODAY + DAY, **checkout_kwargs(lender))
    changed("Ausgabe")
    return_loans(list(booking.loans.all()), **return_kwargs(lender))
    changed("Rückgabe")
    reserved = reserve(borrower, [other], TODAY + DAY, TODAY + 2 * DAY, actor=lender)
    changed("Reservierung")
    cancel(list(reserved.loans.all()), actor=lender)
    changed("Storno")


def test_creating_a_binder_is_no_change(make_part: MakePart) -> None:
    make_part()
    service.create_binder(actor=None)

    assert service.refresh(now=soon()) is None


# --- Zeitpunkt ---


@pytest.mark.parametrize(
    ("first", "last", "settled"),
    [
        (QUIET, QUIET, True),
        (QUIET - MINUTE, QUIET - MINUTE, False),
        (MAX_WAIT - MINUTE, MINUTE, False),  # noch Betrieb an der Theke
        (MAX_WAIT, MINUTE, True),  # Dauerbetrieb: trotzdem spätestens nach einer Stunde
    ],
)
def test_waits_for_a_quiet_moment_but_not_forever(
    first: timedelta, last: timedelta, settled: bool
) -> None:
    now = timezone.now()

    assert Changes(first=now - first, last=now - last).settled(now) is settled


def test_first_binder_comes_at_once_and_old_ones_are_renewed(make_part: MakePart) -> None:
    """Ohne Änderung rücken trotzdem Reservierungen in die nächsten vier Wochen nach."""
    make_part()

    assert service.refresh() is not None
    assert service.refresh(now=timezone.now() + MAX_AGE - MINUTE) is None
    assert service.refresh(now=timezone.now() + MAX_AGE + MINUTE) is not None


# --- Befehl ---


def test_command_waits_unless_told_otherwise(make_part: MakePart) -> None:
    def run(*args: str) -> str:
        out = StringIO()
        call_command("notfallmappe", *args, stdout=out)
        return out.getvalue()

    make_part()
    assert "gespeichert" in run()
    assert run() == "Keine neue Notfallmappe nötig.\n"
    make_part()
    assert run() == "Änderungen seit der letzten Notfallmappe; sie folgt, sobald Ruhe ist.\n"
    assert Binder.objects.count() == 1

    assert "gespeichert" in run("--sofort")
    assert Binder.objects.count() == 2


# --- Oberfläche ---


def test_page_says_that_a_new_binder_follows(
    make_part: MakePart, lender: User, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    def page() -> str:
        return " ".join(client.get(reverse("emergency:index")).content.decode().split())

    client.force_login(lender)
    make_part()
    service.create_binder(actor=None)
    assert "automatisch erzeugt" in page()
    assert "eine neue folgt" not in page() and "ist überfällig" not in page()

    make_part()
    assert "eine neue folgt" in page() and "ist überfällig" not in page()

    monkeypatch.setattr(service, "OVERDUE", timedelta(0))
    assert "ist überfällig" in page() and "eine neue folgt" not in page()


def test_signing_asks_to_replace_the_printed_binder(
    make_part: MakePart, inspector: User, client: Client
) -> None:
    round_ = closed_round(inspector, make_part(released=False))
    client.force_login(inspector)
    url = reverse("inspections:round_sign", args=[round_.pk])

    def upload(pdf: bytes) -> str:
        with signing_environment():
            response = client.post(
                url, {"signed_pdf": SimpleUploadedFile("signiert.pdf", pdf)}, follow=True
            )
        return response.content.decode()

    link = f'<a href="{reverse("emergency:index")}">Notbetrieb</a> ausdrucken'
    assert link not in upload(b"%PDF-1.7 ohne Signatur")
    pdf = signed_protocol(round_)
    page = upload(pdf)
    assert "im Verein austauschen" in page and link in page
