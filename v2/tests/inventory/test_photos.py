"""Fotos am Teil (#216): Modellfoto für alle Teile eines Modells, eigenes Foto geht vor.

Dass jede Ansicht ohne Anmeldung und mit zu niedriger Rolle abweist, prüft
`tests/test_url_rights.py` für jede URL; hier stehen die fachlichen Fälle.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse
from PIL import Image

from accounts.models import Role, User
from inventory import photos
from inventory.models import Component, EventKind, Part, Photo
from inventory.services import InventoryError, record_event, update_component
from tests.helpers import make_inspector, make_photo
from tests.inventory.conftest import MakeProduct, MakeSystem

pytestmark = pytest.mark.django_db
OnCommit = Callable[..., AbstractContextManager[list[Callable[[], Any]]]]


@pytest.fixture
def trainer() -> User:
    return make_inspector(role=Role.TRAINER, qualified=False)


def first(part: Part) -> Component:
    return part.components.order_by("position")[0]


def own(part: Part, actor: User | None = None, **options: Any) -> Photo:
    return photos.save_photo(part, make_photo(**options), "foto.jpg", actor=actor)


def for_model(part: Part, actor: User | None = None, position: int = 1, **options: Any) -> Photo:
    component = part.components.get(position=position)
    content = make_photo(**options)
    return photos.save_photo(part, content, "foto.jpg", component=component, actor=actor)


def shown(part: Part) -> Photo | None:
    return photos.photos_for([part]).get(part.pk)


# --- Welches Foto gilt ---


def test_part_without_photo(make_product: MakeProduct) -> None:
    assert shown(make_product()) is None


def test_model_photo_applies_to_all_parts_of_the_model(make_product: MakeProduct) -> None:
    """Gleicher Hersteller und Produktname, ohne Groß-/Kleinschreibung und Leerzeichen zu viel."""
    part = make_product(manufacturer="Beispiel Bergsport", model_name="Kestrel")
    same = make_product(manufacturer="BEISPIEL  Bergsport ", model_name=" kestrel")
    other_model = make_product(manufacturer="Beispiel Bergsport", model_name="Kestrel 2")
    other_maker = make_product(manufacturer="Muster Alpin", model_name="Kestrel")

    photo = for_model(part)

    assert shown(part) == shown(same) == photo
    assert shown(other_model) is None and shown(other_maker) is None


def test_own_photo_wins_until_it_is_deleted(make_product: MakeProduct, trainer: User) -> None:
    part, sibling = make_product(), make_product()
    model = for_model(part)
    special = own(part, color="red")

    assert shown(part) == special and shown(sibling) == model

    photos.delete_photo(part, special, actor=trainer)

    assert shown(part) == shown(sibling) == model


def test_system_uses_first_component_with_model_photo(make_system: MakeSystem) -> None:
    system = make_system("TST-F1", "TST-F2", "TST-F3")
    for component, name in zip(system.components.all(), ("Gurt", "Seil", "Haken"), strict=True):
        update_component(component, actor=None, model_name=name)
    third = for_model(system, position=3)
    assert shown(system) == third

    second = for_model(system, position=2)
    assert shown(system) == second

    assert own(system) == shown(system)


def test_photo_follows_corrected_model_name(make_product: MakeProduct) -> None:
    """Wer eine abweichende Schreibweise berichtigt, bekommt das Modellfoto von selbst."""
    part, typo = make_product(model_name="Kestrel"), make_product(model_name="Kestrl")
    photo = for_model(part)
    assert shown(typo) is None

    update_component(first(typo), actor=None, model_name="Kestrel")
    typo.refresh_from_db()

    assert shown(typo) == photo


@pytest.mark.parametrize("missing", ["manufacturer", "model_name"])
def test_model_photo_needs_manufacturer_and_model(make_product: MakeProduct, missing: str) -> None:
    """Sonst gälte das Foto für alle Teile ohne diese Angabe."""
    part = make_product(**{missing: "  "})

    with pytest.raises(InventoryError, match="Hersteller und Produktname"):
        for_model(part)

    assert own(part) == shown(part)


def test_lookup_needs_two_queries_for_any_number_of_parts(
    make_product: MakeProduct, django_assert_num_queries: Any
) -> None:
    created = [make_product() for _ in range(5)]
    for_model(created[0])
    own(created[1])
    parts = list(Part.objects.prefetch_related("components"))

    with django_assert_num_queries(2):
        found = photos.photos_for(parts)

    assert len(found) == 5


# --- Speichern, Ersetzen, Löschen ---


def test_files_are_stored_under_random_names(make_product: MakeProduct, media_root: Path) -> None:
    photo = photos.save_photo(make_product(), make_photo(), "../../geheim.html", actor=None)

    names = sorted(path.name for path in (media_root / "fotos").iterdir())
    assert len(names) == 2 and all(name.endswith(".jpg") for name in names)
    assert not any("geheim" in name for name in names)
    assert {photo.image.name, photo.thumbnail.name} == {f"fotos/{name}" for name in names}


def test_replacing_removes_the_old_files(
    make_product: MakeProduct, media_root: Path, django_capture_on_commit_callbacks: OnCommit
) -> None:
    part = make_product()
    with django_capture_on_commit_callbacks(execute=True):
        old = own(part)
    with django_capture_on_commit_callbacks(execute=True):
        new = own(part, color="red")

    assert Photo.objects.get() == new and new.pk != old.pk
    stored = {f"fotos/{path.name}" for path in (media_root / "fotos").iterdir()}
    assert stored == {new.image.name, new.thumbnail.name}


def test_deleting_removes_the_files(
    make_product: MakeProduct,
    media_root: Path,
    trainer: User,
    django_capture_on_commit_callbacks: OnCommit,
) -> None:
    part = make_product()
    photo = own(part)

    with django_capture_on_commit_callbacks(execute=True):
        photos.delete_photo(part, photo, actor=trainer)

    assert not Photo.objects.exists()
    assert not list((media_root / "fotos").iterdir())


def test_failed_save_keeps_the_old_photo_and_leaves_no_files(
    make_product: MakeProduct, media_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = make_product()
    old = own(part)

    def fail(*args: Any, **kwargs: Any) -> None:
        raise IntegrityError

    monkeypatch.setattr(Photo, "save", fail)
    with pytest.raises(InventoryError, match="gleichzeitig"):
        own(part, color="red")

    assert shown(part) == old
    stored = {f"fotos/{path.name}" for path in (media_root / "fotos").iterdir()}
    assert stored == {old.image.name, old.thumbnail.name}


def test_unreadable_file_is_rejected(make_product: MakeProduct) -> None:
    with pytest.raises(InventoryError, match="kein Foto"):
        photos.save_photo(make_product(), b"%PDF-1.4", "gal.pdf", actor=None)

    assert not Photo.objects.exists()


def test_component_of_another_part_is_rejected(make_product: MakeProduct) -> None:
    part, other = make_product(), make_product(model_name="Anderes Modell")

    with pytest.raises(InventoryError, match="gehört nicht"):
        photos.save_photo(part, make_photo(), "f.jpg", component=first(other), actor=None)


def test_photo_of_another_part_is_not_deleted(make_product: MakeProduct, trainer: User) -> None:
    part, other = make_product(), make_product(model_name="Anderes Modell")
    foreign = [own(other), for_model(other)]

    for photo in foreign:
        with pytest.raises(InventoryError, match="gehört nicht"):
            photos.delete_photo(part, photo, actor=trainer)

    assert Photo.objects.count() == 2


def test_retired_part(make_product: MakeProduct, actor: User) -> None:
    """Ausgesondert: kein neues Foto, aber löschen geht weiter (z. B. Person im Bild)."""
    part = make_product()
    photo = own(part)
    record_event(part, EventKind.RETIRED, actor=actor, comment="Test")

    with pytest.raises(InventoryError, match="ausgesondert"):
        own(part)
    photos.delete_photo(part, photo, actor=actor)

    assert not Photo.objects.exists()


@pytest.mark.parametrize("role", [Role.LENDER, Role.VIEWER])
def test_service_rejects_lower_roles(make_product: MakeProduct, role: Role) -> None:
    part = make_product()
    photo = own(part)
    user = make_inspector(role=role)

    with pytest.raises(PermissionDenied):
        own(part, actor=user)
    with pytest.raises(PermissionDenied):
        photos.delete_photo(part, photo, actor=user)

    assert shown(part) == photo


@pytest.mark.parametrize(
    "fields",
    [
        {},  # weder Teil noch Modell
        {"manufacturer_key": "beispiel"},
        {"model_key": "kestrel"},
        {"with_part": True, "manufacturer_key": "beispiel", "model_key": "kestrel"},
    ],
)
def test_database_allows_only_part_or_model(
    make_product: MakeProduct, fields: dict[str, Any]
) -> None:
    values = dict(fields)
    if values.pop("with_part", False):
        values["part"] = make_product()

    with pytest.raises(IntegrityError), transaction.atomic():
        Photo.objects.create(image="fotos/a.jpg", thumbnail="fotos/b.jpg", **values)


def test_database_allows_one_photo_per_model() -> None:
    values = {"manufacturer_key": "beispiel", "model_key": "kestrel"}
    Photo.objects.create(image="fotos/a.jpg", thumbnail="fotos/b.jpg", **values)

    with pytest.raises(IntegrityError), transaction.atomic():
        Photo.objects.create(image="fotos/c.jpg", thumbnail="fotos/d.jpg", **values)


# --- Ansichten ---


def upload(content: bytes | None = None, name: str = "foto.jpg") -> SimpleUploadedFile:
    data = make_photo() if content is None else content
    return SimpleUploadedFile(name, data, content_type="image/jpeg")


def page(client: Client, part: Part) -> str:
    return client.get(reverse("inventory:part_detail", args=[part.pk])).content.decode()


def post_photo(client: Client, part: Part, **data: Any) -> str:
    """Hochladen und die Seite danach zurückgeben."""
    response = client.post(reverse("inventory:part_photo_save", args=[part.pk]), data, follow=True)
    assert response.status_code == 200
    return response.content.decode()


def test_upload_as_model_photo(client: Client, trainer: User, make_product: MakeProduct) -> None:
    client.force_login(trainer)
    part, sibling = make_product(), make_product()

    html = post_photo(client, part, gilt=f"modell-{first(part).pk}", foto=upload())

    photo = Photo.objects.get()
    assert photo.part is None and photo.created_by == trainer
    assert "Foto gespeichert" in html and "2 Teile" in html
    small = reverse("inventory:photo_small", args=[photo.pk])
    assert small in html and small in page(client, sibling)


def test_upload_as_own_photo_with_camera_field(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    """Das Formular hat zwei Felder gleichen Namens: Datei und Kamera; eines bleibt leer."""
    client.force_login(trainer)
    part, sibling = make_product(), make_product()

    post_photo(client, part, gilt="teil", foto=[upload(b"", "leer.jpg"), upload()])

    photo = Photo.objects.get()
    assert photo.part == part
    assert reverse("inventory:photo_small", args=[photo.pk]) not in page(client, sibling)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"gilt": "teil"}, "Bitte ein Foto auswählen oder aufnehmen."),
        ({"gilt": "teil", "foto": "leer"}, "Bitte ein Foto auswählen oder aufnehmen."),
        ({"gilt": "", "foto": "gut"}, "Bitte angeben, wofür das Foto gilt."),
        ({"gilt": "modell-999999", "foto": "gut"}, "Bitte angeben, wofür das Foto gilt."),
        ({"gilt": "modell-x", "foto": "gut"}, "Bitte angeben, wofür das Foto gilt."),
        ({"gilt": "teil", "foto": "pdf"}, "gal.pdf ist kein Foto (JPEG, PNG)."),
    ],
)
def test_upload_errors_are_explained(
    client: Client,
    trainer: User,
    make_product: MakeProduct,
    data: dict[str, Any],
    message: str,
) -> None:
    client.force_login(trainer)
    files = {"gut": upload(), "leer": upload(b""), "pdf": upload(b"%PDF-1.4", "gal.pdf")}
    if "foto" in data:
        data = {**data, "foto": files[data["foto"]]}

    html = post_photo(client, make_product(), **data)

    assert message in html
    assert not Photo.objects.exists()


def test_too_large_file_is_rejected(
    client: Client, trainer: User, make_product: MakeProduct, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.force_login(trainer)
    monkeypatch.setattr(photos, "MAX_BYTES", 100)

    html = post_photo(client, make_product(), gilt="teil", foto=upload())

    assert "größer als" in html
    assert not Photo.objects.exists()


def test_stored_image_has_no_metadata(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    client.force_login(trainer)
    exif = Image.Exif()
    exif[0x010F] = "Testkamera"
    exif.get_ifd(0x8825).update({1: "N", 2: (49.0, 24.0, 0.0)})

    post_photo(client, make_product(), gilt="teil", foto=upload(make_photo(exif=exif)))

    photo = Photo.objects.get()
    for name in ("photo_small", "photo_large"):
        response = client.get(reverse(f"inventory:{name}", args=[photo.pk]))
        content = b"".join(response.streaming_content)  # type: ignore[attr-defined]
        assert not Image.open(BytesIO(content)).getexif()


def test_delete_view(client: Client, trainer: User, make_product: MakeProduct) -> None:
    client.force_login(trainer)
    part = make_product()
    photo = own(part)

    response = client.post(
        reverse("inventory:part_photo_delete", args=[part.pk]), {"foto": photo.pk}, follow=True
    )

    assert "Foto gelöscht" in response.content.decode()
    assert not Photo.objects.exists()


def test_delete_view_with_vanished_photo(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    """Zwei Personen löschen dasselbe Foto: Die zweite bekommt eine Meldung statt eines Fehlers."""
    client.force_login(trainer)
    url = reverse("inventory:part_photo_delete", args=[make_product().pk])

    for value in ("999999", "", "x"):
        html = client.post(url, {"foto": value}, follow=True).content.decode()
        assert "gibt es nicht mehr" in html


def test_viewer_sees_photo_but_no_controls(client: Client, make_product: MakeProduct) -> None:
    part = make_product()
    photo = for_model(part)
    client.force_login(make_inspector(role=Role.VIEWER))

    html = page(client, part)

    assert reverse("inventory:photo_small", args=[photo.pk]) in html
    assert reverse("inventory:part_photo_save", args=[part.pk]) not in html
    assert reverse("inventory:part_photo_delete", args=[part.pk]) not in html


def test_photo_is_served_as_image_only(client: Client, make_product: MakeProduct) -> None:
    photo = own(make_product())
    client.force_login(make_inspector(role=Role.VIEWER))

    for name in ("photo_small", "photo_large"):
        response = client.get(reverse(f"inventory:{name}", args=[photo.pk]))
        assert response.status_code == 200
        assert response["Content-Type"] == "image/jpeg"
        assert response["X-Content-Type-Options"] == "nosniff"
        assert "private" in response["Cache-Control"]


def test_photo_needs_login(client: Client, make_product: MakeProduct) -> None:
    photo = own(make_product())

    for name in ("photo_small", "photo_large"):
        assert client.get(reverse(f"inventory:{name}", args=[photo.pk])).status_code == 302


def test_missing_file_gives_404(client: Client, make_product: MakeProduct) -> None:
    """Nach einer Wiederherstellung kann eine Datei fehlen, die erst am selben Tag dazukam."""
    photo = own(make_product())
    Path(photo.image.path).unlink()
    client.force_login(make_inspector(role=Role.VIEWER))

    assert client.get(reverse("inventory:photo_large", args=[photo.pk])).status_code == 404


def test_page_without_photo_shows_placeholder(client: Client, make_product: MakeProduct) -> None:
    client.force_login(make_inspector(role=Role.VIEWER))

    assert "Noch kein Foto" in page(client, make_product())


def test_page_without_model_name_offers_only_own_photo(
    client: Client, trainer: User, make_product: MakeProduct
) -> None:
    client.force_login(trainer)

    html = page(client, make_product(model_name=""))

    assert 'value="teil"' in html and 'value="modell-' not in html
    assert "Hersteller und Produktname" in html


def test_system_offers_each_model_once(
    client: Client, trainer: User, make_system: MakeSystem
) -> None:
    client.force_login(trainer)
    system = make_system("TST-M1", "TST-M2", "TST-M3")
    update_component(system.components.get(position=3), actor=None, model_name="Seil 9,8")

    html = page(client, system)

    assert html.count('value="modell-') == 2


def test_count_leaves_out_retired_parts(
    client: Client, trainer: User, actor: User, make_product: MakeProduct
) -> None:
    client.force_login(trainer)
    part, sibling, retired = make_product(), make_product(), make_product()
    for_model(part)
    record_event(retired, EventKind.RETIRED, actor=actor, comment="Test")

    assert "2 Teile" in page(client, part)
    assert "2 Teile" in page(client, sibling)
