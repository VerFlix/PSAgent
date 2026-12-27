"""Fotos vom Schaden an der Theke (#220): „Schaden melden“ und Rückgabe mit Schaden.

Festlegung (Felix, 27.12.2026): bei der Rückgabe ein eigenes Foto je als „Schaden“ markiertem
Teil, der Grund gilt weiter für alle gemeinsam. Gesperrt wird immer, auch wenn ein Foto scheitert.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import Client, override_settings
from django.urls import reverse

from accounts.models import Role, User
from inventory import damage_photos, photos
from inventory.models import DamagePhoto, DamagePhotoDraft, EventKind
from inventory.services import record_event
from lending.models import Borrower, Loan, LoanStatus
from tests.counter.conftest import MakePart
from tests.counter.test_returns import (
    DAMAGE,
    lent_out,
    make_counter_device,
    return_url,
    take_back,
)
from tests.helpers import make_inspector, make_photo

pytestmark = pytest.mark.django_db

REPORT = {"sperren": "1", "reason": "Sichtbarer Schaden", "comment": "Naht offen"}
REASON = "schaden-reason"  # auf der Rückgabeseite; „reason“ gibt es nur bei „Schaden melden“ (#267)
QUESTION = "Ist es dieses Teil? Bitte die EI auf dem Etikett vergleichen."


@pytest.fixture(autouse=True)
def media(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Dateien landen im Testordner und verschwinden sofort statt nach dem Commit."""
    monkeypatch.setattr(transaction, "on_commit", lambda func, **kwargs: func())
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield tmp_path / "media"


def upload(color: str = "red") -> SimpleUploadedFile:
    return SimpleUploadedFile("schaden.jpg", make_photo(color), content_type="image/jpeg")


def broken() -> SimpleUploadedFile:
    return SimpleUploadedFile("kaputt.jpg", b"kein Bild", content_type="image/jpeg")


def file_count(media: Path) -> int:
    return sum(path.is_file() for path in media.rglob("*"))


# --- Schaden melden ---


def test_page_shows_the_part_first(client_lender: Client, make_part: MakePart) -> None:
    part = make_part("DAV-HL-G-1")
    text = client_lender.post(DAMAGE, {"ei": "DAV-HL-G-1"}).content.decode()
    assert QUESTION in text and "Foto vom Schaden" in text

    photo = photos.save_photo(part, make_photo(), "teil.jpg", actor=make_inspector())
    text = client_lender.post(DAMAGE, {"ei": "DAV-HL-G-1"}).content.decode()

    large = reverse("inventory:photo_large", args=[photo.pk])
    assert large in text
    assert text.index(large) < text.index(QUESTION) < text.index("Foto vom Schaden")


def test_report_with_photo(client_lender: Client, make_part: MakePart, lender: User) -> None:
    part = make_part("DAV-HL-G-1")
    add = reverse("inventory:damage_photo_add", args=[part.pk]) + "?theke=1"
    box = client_lender.post(
        add, {f"foto-{part.pk}": upload()}, headers={"HX-Request": "true"}
    ).content.decode()
    draft = DamagePhotoDraft.objects.get()
    assert f"{draft.remove_url}?theke=1" in box

    response = client_lender.post(
        DAMAGE, {**REPORT, "teil": part.pk, "teil_ei": "DAV-HL-G-1"}, follow=True
    )

    photo = DamagePhoto.objects.get()
    assert part.is_locked() and photo.event.comment == "Sichtbarer Schaden: Naht offen"
    assert photo.actor == lender
    assert "Gesperrt: " in response.content.decode()


def test_report_with_broken_picture_still_locks(client_lender: Client, make_part: MakePart) -> None:
    part = make_part("DAV-HL-G-1")

    response = client_lender.post(
        DAMAGE, {**REPORT, "teil": part.pk, f"foto-{part.pk}": broken()}, follow=True
    )

    text = response.content.decode()
    assert part.is_locked() and not DamagePhoto.objects.exists()
    assert "Gesperrt, aber ohne dieses Foto: kaputt.jpg ist kein Foto" in text


def test_photo_does_not_replace_the_comment(client_lender: Client, make_part: MakePart) -> None:
    part = make_part("DAV-HL-G-1")

    response = client_lender.post(
        DAMAGE, {**REPORT, "comment": "", "teil": part.pk, f"foto-{part.pk}": upload()}
    )

    assert response.status_code == 400 and not part.is_locked()
    draft = DamagePhotoDraft.objects.get()
    assert draft.small_url in response.content.decode()  # das Foto wartet auf den Kommentar


def test_counter_shows_photos_even_if_switched_off(
    client_lender: Client, make_part: MakePart, lender: User
) -> None:
    """Der Schalter (#221) gilt nicht an der Theke."""
    User.objects.filter(pk=lender.pk).update(show_photos=False)
    part = make_part("DAV-HL-G-1")
    draft = damage_photos.add_draft(part, make_photo(), "f.jpg", actor=lender)

    assert draft.small_url in client_lender.post(DAMAGE, {"ei": "DAV-HL-G-1"}).content.decode()


def test_counter_device_logs_out_and_keeps_the_photo(
    client_lender: Client, make_part: MakePart
) -> None:
    make_counter_device(client_lender)
    part = make_part("DAV-HL-G-1")

    response = client_lender.post(DAMAGE, {**REPORT, "teil": part.pk, f"foto-{part.pk}": upload()})

    assert response["Location"] == reverse("accounts:login")
    assert DamagePhoto.objects.get().event.part == part


def test_viewer_cannot_upload(client: Client, make_part: MakePart) -> None:
    part = make_part("DAV-HL-G-1")
    client.force_login(User.objects.create_user(username="viewer", role=Role.VIEWER))

    response = client.post(DAMAGE, {**REPORT, "teil": part.pk, f"foto-{part.pk}": upload()})

    assert response.status_code == 403 and not part.is_locked()
    assert not DamagePhotoDraft.objects.exists()


# --- Rückgabe mit Schaden ---


def test_return_keeps_photos_per_part(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    parts = [make_part(f"DAV-HL-G-{n}") for n in (1, 2, 3)]
    booking = lent_out(borrower, parts, 3)
    loans = {loan.part_id: loan.pk for loan in booking.loans.all()}
    first, second, whole = parts

    client_lender.post(
        return_url(booking),
        take_back(
            zurueck=list(loans.values()),
            schaden=[loans[first.pk], loans[second.pk]],
            **{
                REASON: "Sturz belastet",
                f"foto-{first.pk}": upload("red"),
                f"foto-{second.pk}": upload("blue"),
            },
        ),
    )

    for part in (first, second):
        photo = DamagePhoto.objects.get(event__part=part)
        assert photo.event.comment == "Sturz belastet"
    assert not whole.is_locked() and DamagePhoto.objects.count() == 2


def test_photo_without_damage_is_discarded(
    client_lender: Client, make_part: MakePart, borrower: Borrower, lender: User, media: Path
) -> None:
    """„Schaden“ wieder abgewählt: Das Foto gehört zu nichts und verschwindet."""
    part = make_part("DAV-HL-G-1")
    booking = lent_out(borrower, [part], 3)
    damage_photos.add_draft(part, make_photo(), "f.jpg", actor=lender)

    client_lender.post(return_url(booking), take_back(zurueck=booking.loans.get().pk))

    assert booking.loans.get().status == LoanStatus.RETURNED and not part.is_locked()
    assert not DamagePhoto.objects.exists() and not DamagePhotoDraft.objects.exists()
    assert file_count(media) == 0


@pytest.mark.parametrize("marked", [True, False], ids=["ohne Grund", "ohne Häkchen"])
def test_refused_return_keeps_the_photo(
    client_lender: Client, make_part: MakePart, borrower: Borrower, lender: User, marked: bool
) -> None:
    """#268: Fehlt der Grund oder das Häkchen, wird nur nachgefragt; das Foto bleibt liegen."""
    part = make_part("DAV-HL-G-1")
    booking = lent_out(borrower, [part], 3)
    loan = booking.loans.get()
    draft = damage_photos.add_draft(part, make_photo(), "f.jpg", actor=lender)
    damage = {"schaden": loan.pk} if marked else {REASON: "Sturz belastet"}

    response = client_lender.post(return_url(booking), take_back(zurueck=loan.pk, **damage))

    assert response.status_code == 400 and not part.is_locked()
    assert Loan.objects.get().status == LoanStatus.LENT
    assert DamagePhotoDraft.objects.get() == draft and not DamagePhoto.objects.exists()


def test_return_with_broken_picture_still_locks(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    part = make_part("DAV-HL-G-1")
    booking = lent_out(borrower, [part], 3)

    response = client_lender.post(
        return_url(booking),
        take_back(
            schaden=booking.loans.get().pk,
            receipt="on",
            **{REASON: "Sturz belastet", f"foto-{part.pk}": broken()},
        ),
        follow=True,
    )

    assert part.is_locked() and Loan.objects.get().status == LoanStatus.RETURNED
    text = response.content.decode()
    assert "ohne dieses Foto: kaputt.jpg ist kein Foto" in text
    assert "Quittung" in text  # die Meldung zum Foto verdrängt die zur Quittung nicht


def test_return_of_a_locked_part_adds_to_its_lock(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    part = make_part("DAV-HL-G-1")
    booking = lent_out(borrower, [part], 3)
    lock = record_event(part, EventKind.LOCKED, actor=make_inspector(), comment="Rückruf")

    client_lender.post(
        return_url(booking),
        take_back(
            schaden=booking.loans.get().pk,
            **{REASON: "Sturz belastet", f"foto-{part.pk}": upload()},
        ),
    )

    assert DamagePhoto.objects.get().event == lock


def test_photos_survive_marking_more_parts(
    client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    """„Alle zurück“ lädt die Seite neu; Fotos und Häkchen bleiben."""
    part = make_part("DAV-HL-G-1")
    booking = lent_out(borrower, [part, make_part("DAV-HL-G-2")], 3)
    loan = booking.loans.get(part=part)

    text = client_lender.post(
        return_url(booking), {"alle": "1", "schaden": loan.pk, f"foto-{part.pk}": upload()}
    ).content.decode()

    draft = DamagePhotoDraft.objects.get()
    assert draft.part == part and draft.small_url in text
    assert not part.is_locked()
