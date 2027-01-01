"""Antwort „Unsicher“ bei Ausgabe und Rückgabe (#234).

Sperrt nur das gewählte Teil, mit festem Grund und Pflichtsatz; der Rest läuft normal weiter.
Gesperrt wird immer, auch wenn das Foto scheitert.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from django.db import DatabaseError, transaction
from django.test import Client, override_settings
from django.urls import reverse

from accounts.models import Role
from inventory.lock_reasons import FixedReason, has_reason, lock_text
from inventory.models import DamagePhoto, EventKind, Part, PartEvent
from inventory.services import InventoryError, record_event
from lending.models import Borrower, Loan, LoanStatus
from lending.services import reserve
from tests.counter.conftest import DAY, TODAY, MakePart
from tests.counter.test_checkout import BORROWER, PARTS, SIGN, cart_of, sign_data, start
from tests.counter.test_damage_photos import broken, upload
from tests.counter.test_returns import lent_out, make_counter_device, return_url, take_back
from tests.helpers import make_inspector

pytestmark = pytest.mark.django_db

SENTENCE = "Naht sieht anders aus"
COMMENT = f"unsicher, bitte ansehen: {SENTENCE}"


@pytest.fixture(autouse=True)
def media(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(transaction, "on_commit", lambda func, **kwargs: func())
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


def unsure_url(part: Part) -> str:
    return reverse("counter:checkout_unsure", args=[part.pk])


def ready_to_sign(client: Client, borrower: Borrower, *parts: Part) -> None:
    start(client)
    for part in parts:
        client.post(PARTS, {"ei": part.components.get().ei})
    client.post(BORROWER, {"waehlen": borrower.pk})
    client.post(BORROWER, {"unveraendert": "1"})


def lock_of(part: Part) -> PartEvent:
    return PartEvent.objects.get(part=part, kind=EventKind.LOCKED)


# --- Fester Grund ---


def test_fixed_reason_needs_a_sentence(make_part: MakePart) -> None:
    assert lock_text(FixedReason.UNSURE, f" {SENTENCE} ") == COMMENT
    with pytest.raises(InventoryError, match="Satz"):
        lock_text(FixedReason.UNSURE, "  ")

    part = make_part("DAV-HL-G-1")
    assert not has_reason(part.current_lock(), FixedReason.UNSURE)
    record_event(part, EventKind.LOCKED, actor=None, comment=COMMENT)
    assert has_reason(part.current_lock(), FixedReason.UNSURE)


# --- Ausgabe ---


def test_checkout_goes_on_without_the_part(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    make_counter_device(client_lender)
    doubtful, fine = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    ready_to_sign(client_lender, borrower, doubtful, fine)
    assert unsure_url(doubtful) in client_lender.get(SIGN).content.decode()
    assert "Was ist unklar?" in client_lender.get(unsure_url(doubtful)).content.decode()

    response = client_lender.post(
        unsure_url(doubtful), {"comment": SENTENCE, f"foto-{doubtful.pk}": upload()}
    )

    assert response["Location"] == SIGN  # noch angemeldet, der Vorgang läuft weiter
    lock = lock_of(doubtful)
    assert lock.comment == COMMENT and DamagePhoto.objects.get().event == lock
    client_lender.post(SIGN, sign_data())
    assert Loan.objects.get().part == fine and not fine.is_locked()


def test_last_part_leads_back_to_the_parts(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    part = make_part("DAV-HL-G-1")
    ready_to_sign(client_lender, borrower, part)

    response = client_lender.post(unsure_url(part), {"comment": SENTENCE})

    assert response["Location"] == PARTS and cart_of(client_lender)["lines"] == []


def test_checkout_sentence_is_required(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    part = make_part("DAV-HL-G-1")
    ready_to_sign(client_lender, borrower, part)

    response = client_lender.post(unsure_url(part), {"comment": " "})

    assert response.status_code == 400 and not part.is_locked()
    assert "was unklar ist" in response.content.decode()


def test_reserved_part_stays_here(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    doubtful, fine = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    booking = reserve(borrower, [doubtful, fine], TODAY, TODAY + 3 * DAY, actor=None)
    client_lender.post(reverse("counter:checkout_reservations"), {"vorgang": booking.pk})
    client_lender.post(BORROWER, {"unveraendert": "1"})

    page = client_lender.post(unsure_url(doubtful), {"comment": SENTENCE}, follow=True)

    kept, lent = booking.loans.get(part=doubtful), booking.loans.get(part=fine)
    text = page.content.decode()
    assert "gesperrt, bleibt hier" in text and f'value="{kept.pk}"' not in text
    client_lender.post(SIGN, sign_data(ausleihe=lent.pk))
    statuses = [Loan.objects.get(pk=loan.pk).status for loan in (kept, lent)]
    assert doubtful.is_locked() and statuses == [LoanStatus.RESERVED, LoanStatus.LENT]


def test_only_parts_of_the_running_checkout(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    ready_to_sign(client_lender, borrower, make_part("DAV-HL-G-1"))
    other = make_part("DAV-HL-G-2")

    response = client_lender.post(unsure_url(other), {"comment": SENTENCE})

    assert response["Location"] == SIGN and not other.is_locked()


def test_part_locked_in_the_meantime_leaves_the_checkout(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    part = make_part("DAV-HL-G-1")
    ready_to_sign(client_lender, borrower, part)
    record_event(part, EventKind.LOCKED, actor=make_inspector(), comment="Rückruf")

    response = client_lender.post(unsure_url(part), {"comment": SENTENCE}, follow=True)

    assert "bereits gesperrt" in response.content.decode()
    assert lock_of(part).comment == "Rückruf" and cart_of(client_lender)["lines"] == []


def test_viewer_cannot_lock(client: Client, make_part: MakePart) -> None:
    part = make_part("DAV-HL-G-1")
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    assert client.post(unsure_url(part), {"comment": SENTENCE}).status_code == 403
    assert not part.is_locked()


@pytest.mark.parametrize("failure", ["Bild", "Datenbank"])
def test_checkout_locks_even_if_the_photo_fails(
    client_lender: Client,
    make_part: MakePart,
    borrower: Borrower,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    part = make_part("DAV-HL-G-1")
    ready_to_sign(client_lender, borrower, part)
    photo = broken()
    if failure == "Datenbank":
        photo = upload()

        def fail(*args: object) -> int:
            raise DatabaseError

        monkeypatch.setattr("inventory.damage_photos._attach", fail)

    response = client_lender.post(
        unsure_url(part), {"comment": SENTENCE, f"foto-{part.pk}": photo}, follow=True
    )

    assert lock_of(part).comment == COMMENT and not DamagePhoto.objects.exists()
    assert "Gesperrt, aber ohne dieses Foto" in response.content.decode()


# --- Rückgabe ---


def test_return_locks_only_the_chosen_part(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    doubtful, damaged, fine = (make_part(f"DAV-HL-G-{n}") for n in (1, 2, 3))
    booking = lent_out(borrower, [doubtful, damaged, fine], 3)
    loans = {loan.part_id: loan.pk for loan in booking.loans.all()}

    response = client_lender.post(
        return_url(booking),
        take_back(
            zurueck=loans[fine.pk],
            unsicher=loans[doubtful.pk],
            schaden=loans[damaged.pk],
            **{
                f"unsicher-{loans[doubtful.pk]}-comment": SENTENCE,
                "schaden-reason": "Sturz belastet",
                f"foto-{doubtful.pk}": upload(),
            },
        ),
        follow=True,
    )

    assert "Zurückgenommen: 3 Teile, davon 2 gesperrt." in response.content.decode()
    assert {loan.status for loan in booking.loans.all()} == {LoanStatus.RETURNED}
    assert lock_of(doubtful).comment == COMMENT
    assert lock_of(damaged).comment == "Sturz belastet" and not fine.is_locked()
    assert DamagePhoto.objects.get().event.part == doubtful


def test_return_locks_even_if_the_photo_fails(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    part = make_part("DAV-HL-G-1")
    booking = lent_out(borrower, [part], 3)
    pk = booking.loans.get().pk

    response = client_lender.post(
        return_url(booking),
        take_back(unsicher=pk, **{f"unsicher-{pk}-comment": SENTENCE, f"foto-{part.pk}": broken()}),
        follow=True,
    )

    assert lock_of(part).comment == COMMENT
    assert "Gesperrt, aber ohne dieses Foto" in response.content.decode()


@pytest.mark.parametrize(
    ("sentence", "damage", "message"),
    [
        ("", {}, "Bitte bei „Unsicher“ in einem Satz schreiben"),
        (SENTENCE, {"schaden-reason": "Sturz belastet"}, "nur „Schaden“ oder „Unsicher“"),
    ],
    ids=["ohne Satz", "beides"],
)
def test_unclear_return_is_asked_back(
    client_lender: Client,
    make_part: MakePart,
    borrower: Borrower,
    sentence: str,
    damage: dict[str, str],
    message: str,
) -> None:
    part = make_part("DAV-HL-G-1")
    booking = lent_out(borrower, [part], 3)
    pk = booking.loans.get().pk
    extra = {"schaden": pk, **damage} if damage else {}

    response = client_lender.post(
        return_url(booking),
        take_back(unsicher=pk, **{f"unsicher-{pk}-comment": sentence}, **extra),
    )

    text = response.content.decode()
    assert response.status_code == 400 and message in text and sentence in text
    assert not part.is_locked() and Loan.objects.get().status == LoanStatus.LENT


def test_locked_part_offers_no_doubt(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    """Es ist schon gesperrt; der Satz ginge sonst verloren."""
    part = make_part("DAV-HL-G-1")
    booking = lent_out(borrower, [part], 3)
    record_event(part, EventKind.LOCKED, actor=make_inspector(), comment="Rückruf")

    text = client_lender.get(return_url(booking)).content.decode()

    assert "· gesperrt" in text and 'name="unsicher"' not in text
