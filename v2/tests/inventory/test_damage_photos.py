"""Fotos vom Schaden beim Sperren (#220): Dienst, Teileseite, Prüfmodus, Sammelmail, Prüfwerkzeug.

Festlegung (Felix, 27.12.2026): freiwillig bei „Schaden melden“, bei der Rückgabe mit Schaden
(beides `tests/counter/test_damage_photos.py`) und beim Sperren auf der Teileseite. Die Sperre
hängt nie am Foto. Die Sammelmail nennt nur, dass es Fotos gibt.
"""

import hashlib
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from core.photo_files import MAX_PHOTOS
from inspections import services as inspections
from inventory import damage_photos, lock_digest
from inventory.models import (
    DamagePhoto,
    DamagePhotoDraft,
    DamagePhotoErasure,
    EventKind,
    Part,
    PartEvent,
)
from inventory.services import InventoryError, record_event
from inventory.timeline import timeline
from tests.helpers import make_inspector, make_photo, tamper
from tests.inspections.test_result_photos import kette_pruefen
from tests.inventory.conftest import MakeProduct

pytestmark = pytest.mark.django_db

HX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def commit_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dateien werden erst nach dem Commit gelöscht; im Test gibt es keinen, also sofort."""
    monkeypatch.setattr(transaction, "on_commit", lambda func, **kwargs: func())


@pytest.fixture
def lender(db: None) -> User:
    return User.objects.create_user(
        username="verleih", first_name="Testperson", last_name="Verleih", role=Role.LENDER
    )


@pytest.fixture
def client_lender(client: Client, lender: User) -> Client:
    client.force_login(lender)
    return client


def files(media: Path) -> set[str]:
    return {str(path.relative_to(media)) for path in media.rglob("*") if path.is_file()}


def draft(part: Part, actor: User, color: str = "red") -> DamagePhotoDraft:
    return damage_photos.add_draft(part, make_photo(color), "schaden.jpg", actor=actor)


def lock(part: Part, actor: User, comment: str = "Naht aufgescheuert") -> PartEvent:
    return record_event(part, EventKind.LOCKED, actor=actor, comment=comment)


def damaged(part: Part, actor: User, *colors: str) -> list[DamagePhoto]:
    """Teil mit Fotos vom Schaden gesperrt."""
    for color in colors or ("red",):
        draft(part, actor, color)
    event = lock(part, actor)
    assert damage_photos.attach(part, actor=actor) == ""
    return list(event.photos.all())


def upload(color: str = "red", name: str = "schaden.jpg") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, make_photo(color), content_type="image/jpeg")


def make_stale(photo: DamagePhotoDraft) -> None:
    old = timezone.now() - timedelta(hours=damage_photos.DRAFT_HOURS, minutes=1)
    DamagePhotoDraft.objects.filter(pk=photo.pk).update(uploaded_at=old)


def detail(part: Part) -> str:
    return reverse("inventory:part_detail", args=[part.pk])


# --- Dienst ---


def test_photo_belongs_to_the_lock(
    make_product: MakeProduct, lender: User, media_root: Path
) -> None:
    part = make_product()

    first, second = damaged(part, lender, "red", "blue")

    event = part.events.get(kind=EventKind.LOCKED)
    assert first.event == second.event == event and first.actor == lender
    for photo in (first, second):
        assert hashlib.sha256(Path(photo.image.path).read_bytes()).hexdigest() == photo.sha256
        small = Path(photo.thumbnail.path).read_bytes()
        assert hashlib.sha256(small).hexdigest() == photo.thumbnail_sha256
        assert str(photo.image.name).startswith("schadensfotos/")
    assert not DamagePhotoDraft.objects.exists()
    assert len(files(media_root)) == 4


def test_lock_without_photo_stays_as_it_was(make_product: MakeProduct, lender: User) -> None:
    part = make_product()
    lock(part, lender)

    assert damage_photos.attach(part, actor=lender) == ""

    assert not DamagePhoto.objects.exists()


def test_same_photo_is_stored_once(
    make_product: MakeProduct, lender: User, media_root: Path
) -> None:
    """Ein beim Abschicken noch laufendes Hochladen schickt dasselbe Foto zweimal."""
    part = make_product()
    assert draft(part, lender) == draft(part, lender)
    lock(part, lender)
    damage_photos.attach(part, actor=lender)
    draft(part, lender)

    assert damage_photos.attach(part, actor=lender) == ""

    assert DamagePhoto.objects.count() == 1 and not DamagePhotoDraft.objects.exists()
    assert len(files(media_root)) == 2


def test_no_more_than_five_photos(make_product: MakeProduct, lender: User) -> None:
    part = make_product()
    colors = ("red", "blue", "green", "yellow", "black", "white")
    for color in colors[:MAX_PHOTOS]:
        draft(part, lender, color)

    with pytest.raises(InventoryError, match="höchstens 5 Fotos"):
        draft(part, lender, colors[MAX_PHOTOS])


def test_invalid_picture_is_refused(
    make_product: MakeProduct, lender: User, media_root: Path
) -> None:
    with pytest.raises(InventoryError, match="kein Foto"):
        damage_photos.add_draft(make_product(), b"%PDF-1.7", "scan.pdf", actor=lender)

    assert files(media_root) == set()


def test_retired_part_takes_no_photo(make_product: MakeProduct, actor: User) -> None:
    part = make_product()
    record_event(part, EventKind.RETIRED, actor=actor, comment="Alt")

    with pytest.raises(InventoryError, match="ausgesondert"):
        draft(part, actor)


def test_photos_of_others_stay_out(make_product: MakeProduct, lender: User, actor: User) -> None:
    part = make_product()
    own, other = draft(part, lender, "red"), draft(part, actor, "blue")

    assert damage_photos.drafts(lender, [part]) == {part.pk: [own]}
    with pytest.raises(InventoryError, match="anderen Person"):
        damage_photos.remove_draft(other, actor=lender)
    lock(part, lender)
    damage_photos.attach(part, actor=lender)

    assert [photo.sha256 for photo in DamagePhoto.objects.all()] == [own.sha256]
    assert DamagePhotoDraft.objects.get() == other


def test_removed_photo_is_gone(make_product: MakeProduct, lender: User, media_root: Path) -> None:
    photo = draft(make_product(), lender)

    damage_photos.remove_draft(photo, actor=lender)

    assert not DamagePhotoDraft.objects.exists() and files(media_root) == set()


def test_photo_needs_the_right_to_lock(make_product: MakeProduct, lender: User) -> None:
    part = make_product()
    viewer = User.objects.create_user(username="viewer", role=Role.VIEWER)
    photo = draft(part, lender)

    with pytest.raises(PermissionDenied):
        draft(part, viewer)
    with pytest.raises(PermissionDenied):
        damage_photos.remove_draft(photo, actor=viewer)


def test_attach_never_raises(
    make_product: MakeProduct, lender: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Die Sperre steht schon; ein Fehler beim Foto darf sie nicht verdecken."""
    part = make_product()
    draft(part, lender)
    assert "ist nicht gesperrt" in damage_photos.attach(part, actor=lender)
    lock(part, lender)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise DatabaseError("Testfehler")

    monkeypatch.setattr(DamagePhoto.objects, "create", broken)

    assert damage_photos.attach(part, actor=lender) == damage_photos.NOT_SAVED
    assert part.is_locked() and DamagePhotoDraft.objects.count() == 1


def test_photo_joins_the_lock_that_applies(
    make_product: MakeProduct, lender: User, actor: User
) -> None:
    """Rückgabe eines schon gesperrten Teils: Das Foto gehört zur laufenden Sperre."""
    part = make_product()
    lock(part, actor, "alt")
    record_event(part, EventKind.UNLOCKED, actor=actor, comment="geprüft")
    current = lock(part, actor, "Schnalle klemmt")
    draft(part, lender)

    assert damage_photos.attach(part, actor=lender) == ""

    assert DamagePhoto.objects.get().event == current


def test_abandoned_photos_are_cleaned_up(
    make_product: MakeProduct, lender: User, actor: User, media_root: Path
) -> None:
    part = make_product()
    make_stale(draft(part, lender, "red"))
    make_stale(draft(part, actor, "blue"))
    fresh = draft(part, lender, "green")

    assert damage_photos.drafts(lender, [part]) == {part.pk: [fresh]}  # nur die eigenen
    assert DamagePhotoDraft.objects.count() == 2
    out = StringIO()
    call_command("loeschfristen", "--probelauf", stdout=out)
    assert "1 nicht abgeschicktes Schadensfoto" in out.getvalue()
    assert DamagePhotoDraft.objects.count() == 2
    call_command("loeschfristen", stdout=out)

    assert DamagePhotoDraft.objects.get() == fresh and len(files(media_root)) == 2


# --- Löschen der Bilddatei ---


def test_erasing_keeps_entry_and_checksum(
    make_product: MakeProduct, lender: User, actor: User, media_root: Path
) -> None:
    (photo,) = damaged(make_product(), lender)

    damage_photos.erase(photo, " Person im Bild ", actor=actor)

    erasure = DamagePhotoErasure.objects.get()
    assert (erasure.photo, erasure.reason, erasure.actor) == (photo, "Person im Bild", actor)
    assert DamagePhoto.objects.get().sha256 == photo.sha256
    assert files(media_root) == set()
    with pytest.raises(InventoryError, match="schon gelöscht"):
        damage_photos.erase(photo, "nochmal", actor=actor)


def test_erasing_needs_reason_and_right(
    make_product: MakeProduct, lender: User, actor: User, media_root: Path
) -> None:
    (photo,) = damaged(make_product(), lender)

    with pytest.raises(InventoryError, match="Grund"):
        damage_photos.erase(photo, "  ", actor=actor)
    for role in (Role.VIEWER, Role.LENDER, Role.TRAINER):
        person = User.objects.create_user(username=f"rolle-{role}", role=role)
        with pytest.raises(PermissionDenied):
            damage_photos.erase(photo, "Person im Bild", actor=person)

    assert len(files(media_root)) == 2


def test_files_back_from_an_old_backup_are_erased_again(
    make_product: MakeProduct, lender: User, actor: User, media_root: Path
) -> None:
    (photo,) = damaged(make_product(), lender)
    content = {name: (media_root / name).read_bytes() for name in files(media_root)}
    damage_photos.erase(photo, "Person im Bild", actor=actor)
    for name, data in content.items():
        (media_root / name).write_bytes(data)

    out = StringIO()
    call_command("loeschfristen", stdout=out)

    assert "1 gelöschtes Schadensfoto war wieder da" in out.getvalue()
    assert files(media_root) == set()


# --- Prüfwerkzeug und Hash-Kette ---


def test_chain_check_covers_the_files(make_product: MakeProduct, lender: User, actor: User) -> None:
    (photo,) = damaged(make_product(), lender)
    code, text = kette_pruefen()
    assert code == 0 and "Schadensfotos: 1 wie beim Sperren gespeichert" in text

    damage_photos.erase(photo, "Person im Bild", actor=actor)

    code, text = kette_pruefen()
    assert code == 0 and "1 Schadensfoto: Bilddatei mit Grund gelöscht" in text
    assert "Person im Bild" not in text


def test_erasing_does_not_hide_a_replaced_file(
    make_product: MakeProduct, lender: User, actor: User
) -> None:
    (photo,) = damaged(make_product(), lender)
    Path(photo.image.path).write_bytes(make_photo("green"))
    damage_photos.erase(photo, "Person im Bild", actor=actor)

    code, text = kette_pruefen()

    assert code == 1 and f"{photo}: Bilddatei war schon vor der Löschung verändert." in text


def test_changed_checksum_breaks_the_chain(make_product: MakeProduct, lender: User) -> None:
    (photo,) = damaged(make_product(), lender)
    tamper(
        "inventory_damagephoto",
        "UPDATE inventory_damagephoto SET actor_id = %s WHERE id = %s",
        [make_inspector().pk, photo.pk],
    )

    code, _ = kette_pruefen()

    assert code == 1


# --- Teileseite ---


def test_lock_with_photo_on_the_part_page(
    client_lender: Client, make_product: MakeProduct, lender: User
) -> None:
    part = make_product()
    page = client_lender.get(detail(part)).content.decode()
    assert "Foto vom Schaden" in page and "Bitte keine Personen fotografieren." in page
    add = reverse("inventory:damage_photo_add", args=[part.pk])

    box = client_lender.post(add, {f"foto-{part.pk}": upload()}, headers=HX).content.decode()
    photo = DamagePhotoDraft.objects.get()
    assert photo.small_url in box and "<html" not in box
    assert client_lender.get(photo.small_url)["Content-Type"] == "image/jpeg"
    assert photo.small_url in client_lender.get(detail(part)).content.decode()
    response = client_lender.post(
        reverse("inventory:part_lock", args=[part.pk]), {"comment": "Naht offen"}, follow=True
    )

    saved = DamagePhoto.objects.get()
    assert part.is_locked() and saved.event.comment == "Naht offen"
    text = response.content.decode()
    assert saved.small_url in text and saved.page_url in text
    assert "Foto vom Schaden" not in text  # gesperrt: kein Formular mehr


def test_photo_can_come_with_the_form(client_lender: Client, make_product: MakeProduct) -> None:
    """Ohne JavaScript, oder wenn das Hochladen beim Abschicken noch läuft."""
    part = make_product()

    client_lender.post(
        reverse("inventory:part_lock", args=[part.pk]),
        {"comment": "Naht offen", f"foto-{part.pk}": [upload("red"), upload("blue")]},
    )

    assert DamagePhoto.objects.filter(event__part=part).count() == 2


def test_broken_picture_does_not_stop_the_lock(
    client_lender: Client, make_product: MakeProduct
) -> None:
    part = make_product()
    broken = SimpleUploadedFile("schaden.jpg", b"kein Bild", content_type="image/jpeg")

    response = client_lender.post(
        reverse("inventory:part_lock", args=[part.pk]),
        {"comment": "Naht offen", f"foto-{part.pk}": [broken, upload()]},
        follow=True,
    )

    assert part.is_locked() and DamagePhoto.objects.count() == 1
    assert "schaden.jpg ist kein Foto" in response.content.decode()


def test_full_disk_does_not_stop_the_lock(
    client_lender: Client, make_product: MakeProduct, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = make_product()

    def full(*args: Any, **kwargs: Any) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr("core.photo_files.save_new", full)

    response = client_lender.post(
        reverse("inventory:part_lock", args=[part.pk]),
        {"comment": "Naht offen", f"foto-{part.pk}": upload()},
        follow=True,
    )

    assert response.status_code == 200 and part.is_locked()
    assert "schaden.jpg ließ sich nicht speichern" in response.content.decode()


def test_comment_stays_mandatory_and_the_photo_waits(
    client_lender: Client, make_product: MakeProduct
) -> None:
    part = make_product()

    client_lender.post(
        reverse("inventory:part_lock", args=[part.pk]),
        {"comment": "", f"foto-{part.pk}": upload()},
    )

    assert not part.is_locked()
    photo = DamagePhotoDraft.objects.get()
    assert photo.remove_url in client_lender.get(detail(part)).content.decode()


def test_photo_can_be_removed_before_locking(
    client_lender: Client, make_product: MakeProduct, lender: User
) -> None:
    part = make_product()
    photo = draft(part, lender)

    box = client_lender.post(photo.remove_url, headers=HX).content.decode()

    assert not DamagePhotoDraft.objects.exists() and "Entfernen" not in box
    again = draft(part, lender)
    response = client_lender.post(again.remove_url)  # ohne JavaScript zurück zur Seite
    assert response["Location"] == detail(part)


def test_box_reports_a_missing_file(client_lender: Client, make_product: MakeProduct) -> None:
    add = reverse("inventory:damage_photo_add", args=[make_product().pk])

    box = client_lender.post(add, headers=HX).content.decode()

    assert "Bitte ein Foto auswählen oder aufnehmen." in box


def test_drafts_of_others_do_not_exist(
    client_lender: Client, make_product: MakeProduct, actor: User
) -> None:
    photo = draft(make_product(), actor)

    for url in (photo.small_url, photo.large_url):
        assert client_lender.get(url).status_code == 404
    assert client_lender.post(photo.remove_url).status_code == 404
    assert DamagePhotoDraft.objects.exists()


def test_viewer_sees_photos_but_cannot_add_or_erase(
    client: Client, make_product: MakeProduct, lender: User
) -> None:
    part = make_product()
    (photo,) = damaged(part, lender)
    viewer = User.objects.create_user(username="viewer", role=Role.VIEWER)
    client.force_login(viewer)

    text = client.get(detail(part)).content.decode()
    assert photo.small_url in text
    page = client.get(photo.page_url).content.decode()
    assert photo.sha256 in page and "Bilddatei löschen" not in page
    assert "Testperson" not in page  # Namen wie in der Zeitleiste erst ab Verleiher
    assert client.get(photo.large_url).status_code == 200
    add = reverse("inventory:damage_photo_add", args=[part.pk])
    erase = reverse("inventory:damage_photo_erase", args=[photo.pk])
    assert client.post(add, {f"foto-{part.pk}": upload()}).status_code == 403
    assert client.post(erase, {"reason": "x"}).status_code == 403


def test_erasing_in_the_browser(
    client: Client, make_product: MakeProduct, lender: User, actor: User
) -> None:
    part = make_product()
    (photo,) = damaged(part, lender)
    client.force_login(actor)
    assert "Bilddatei löschen" in client.get(photo.page_url).content.decode()

    erase = reverse("inventory:damage_photo_erase", args=[photo.pk])
    response = client.post(erase, {"reason": "Person im Bild"}, follow=True)

    page = response.content.decode()
    assert "Bilddatei gelöscht" in page and "Person im Bild" in page
    assert client.get(photo.small_url).status_code == 404
    assert "Schadensfoto am" in client.get(detail(part)).content.decode()


def test_photo_is_never_cached(
    client_lender: Client, make_product: MakeProduct, lender: User
) -> None:
    (photo,) = damaged(make_product(), lender)

    assert "no-store" in client_lender.get(photo.small_url)["Cache-Control"]


def test_switched_off_photos_leave_a_link(
    client_lender: Client, make_product: MakeProduct, lender: User
) -> None:
    """Der Schalter aus #221 gilt auf der Teileseite auch für Schadensfotos."""
    part = make_product()
    (photo,) = damaged(part, lender)
    User.objects.filter(pk=lender.pk).update(show_photos=False)

    text = client_lender.get(detail(part)).content.decode()

    assert photo.small_url not in text and photo.page_url in text


def test_timeline_loads_photos_at_once(make_product: MakeProduct, actor: User) -> None:
    def locked_part(times: int) -> Part:
        part = make_product()
        for _ in range(times):
            damaged(part, actor, "red")
            record_event(part, EventKind.UNLOCKED, actor=actor, comment="geprüft")
        return Part.objects.get(pk=part.pk)

    counts = []
    for part in (locked_part(1), locked_part(4)):
        with CaptureQueriesContext(
            connection,
        ) as queries:
            entries = timeline(part, with_names=True)
            assert sum(len(entry.photos) for entry in entries) in (1, 4)
        counts.append(len(queries))

    assert counts[0] == counts[1]


# --- Prüfmodus ---


def test_inspection_mode_shows_the_photos_of_the_lock(
    client: Client, make_product: MakeProduct, lender: User, actor: User
) -> None:
    parts = [make_product(), make_product()]
    shown = [damaged(part, lender)[0] for part in parts]
    round_ = inspections.start_round(actor=actor)
    client.force_login(actor)
    url = reverse("inspections:round_mode")
    inspections.collect(round_, parts[0], actor=actor)
    client.get(url)
    with CaptureQueriesContext(connection) as before:
        text = client.get(url).content.decode()
    assert shown[0].small_url in text and "ist gesperrt seit" in text

    inspections.collect(round_, parts[1], actor=actor)
    with CaptureQueriesContext(connection) as after:
        text = client.get(url).content.decode()

    assert shown[1].small_url in text
    table = DamagePhoto._meta.db_table
    for queries in (before, after):
        assert sum(f'FROM "{table}"' in query["sql"] for query in queries) == 1


# --- Sammelmail (#141) ---


def test_digest_mentions_the_photos(make_product: MakeProduct, lender: User, actor: User) -> None:
    lock_digest.configure(True, ["psa@example.org"], actor=make_inspector(role=Role.ADMIN))
    with_two, erased, without = make_product(), make_product(), make_product()
    damaged(with_two, lender, "red", "blue")
    damage_photos.erase(damaged(erased, lender)[0], "Person im Bild", actor=actor)
    lock(without, lender)

    lock_digest.run()

    (message,) = mail.outbox
    assert str(message.body).count("Foto vom Schaden:") == 1
    assert "Foto vom Schaden: 2 Fotos auf der Teileseite" in message.body
    assert not message.attachments
