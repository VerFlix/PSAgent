"""Fotos am Teil: Modellfoto, am einzelnen Teil ersetzbar (#216, Felix, 23.12.2026).

Ein Modellfoto hängt an Hersteller und Produktname, verglichen ohne Groß-/Kleinschreibung und
überzählige Leerzeichen. Es gilt: eigenes Foto des Teils, sonst das Modellfoto des ersten
Bauteils, das eines hat. Maßgeblich bleibt immer die EI; das Foto hilft nur beim Erkennen.

Hochladen, ersetzen und löschen ab Trainer/Materialwart (Rechtetabelle, „Teile anlegen,
Beschreibung, Fotos und GAL pflegen“).
"""

import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import prefetch_related_objects
from django.db.models.fields.files import FieldFile

from accounts.models import User
from accounts.rights import Right, require
from core import images
from inventory.models import Component, EventKind, Part, Photo
from inventory.services import InventoryError

MAX_BYTES = 25 * 1024 * 1024

ModelKey = tuple[str, str]


def _normalized(value: str) -> str:
    return " ".join(value.split()).casefold()


def model_key(component: Component) -> ModelKey | None:
    """Vergleichsschlüssel des Modells; None, wenn Hersteller oder Produktname fehlt."""
    key = _normalized(component.manufacturer), _normalized(component.model_name)
    return key if all(key) else None


def _key_of(photo: Photo) -> ModelKey:
    return photo.manufacturer_key, photo.model_key


def _model_photos(keys: Iterable[ModelKey]) -> dict[ModelKey, Photo]:
    wanted = set(keys)
    found = Photo.objects.filter(part__isnull=True, model_key__in={model for _, model in wanted})
    return {_key_of(photo): photo for photo in found if _key_of(photo) in wanted}


def photos_for(parts: Iterable[Part]) -> dict[int, Photo]:
    """Das geltende Foto je Teil (Schlüssel: Teil-ID); Teile ohne Foto fehlen.

    Zwei Abfragen für beliebig viele Teile; eine mehr, wenn die Bauteile noch fehlen.
    """
    parts = list(parts)
    prefetch_related_objects(parts, "components")
    keys = {
        part.pk: [key for c in part.components.all() if (key := model_key(c)) is not None]
        for part in parts
    }
    models = _model_photos(key for part_keys in keys.values() for key in part_keys)
    found = {
        pk: next(models[key] for key in part_keys if key in models)
        for pk, part_keys in keys.items()
        if any(key in models for key in part_keys)
    }
    own = Photo.objects.filter(part__in=keys)
    return found | {photo.part_id: photo for photo in own if photo.part_id is not None}


@dataclass(frozen=True)
class ModelTarget:
    """Ein Modell am Teil, für das ein Foto gelten kann."""

    component: Component
    photo: Photo | None
    parts: int  # Teile mit diesem Modell, ohne ausgesonderte

    @property
    def label(self) -> str:
        return f"{self.component.manufacturer.strip()} {self.component.model_name.strip()}"


def model_targets(part: Part) -> list[ModelTarget]:
    """Die Modelle der Bauteile, jedes einmal, mit Foto und Zahl der betroffenen Teile."""
    components: dict[ModelKey, Component] = {}
    for component in part.components.all():
        key = model_key(component)
        if key is not None:
            components.setdefault(key, component)
    if not components:
        return []
    models = _model_photos(components)
    in_stock = Component.objects.exclude(part__events__kind=EventKind.RETIRED)
    pairs = {(c.part_id, model_key(c)) for c in in_stock.only("part", "manufacturer", "model_name")}
    counts = Counter(key for _, key in pairs)
    return [
        ModelTarget(component, models.get(key), counts[key])
        for key, component in components.items()
    ]


def _delete_files(files: Iterable[FieldFile]) -> None:
    for file in files:
        if file.name:
            file.storage.delete(file.name)


def _remove(photo: Photo) -> None:
    """Löscht die Zeile; die Dateien erst nach dem Commit, damit ein Abbruch nichts verliert."""
    files = [photo.image, photo.thumbnail]
    photo.delete()
    transaction.on_commit(lambda: _delete_files(files))


def save_photo(
    part: Part,
    content: bytes,
    filename: str,
    *,
    component: Component | None = None,
    actor: User | None,
) -> Photo:
    """Speichert ein Foto für das Teil oder, mit `component`, für dessen Modell.

    Ein vorhandenes Foto für dasselbe Ziel wird ersetzt. `filename` dient nur der Fehlermeldung;
    gespeichert wird unter einem zufälligen Namen.
    """
    require(actor, Right.MANAGE_PARTS)
    if part.is_retired():
        raise InventoryError(f"{part} ist ausgesondert; Änderungen sind nicht möglich.")
    photo = Photo(created_by=actor)
    if component is None:
        photo.part = part
        replaced = Photo.objects.filter(part=part)
    else:
        if component.part_id != part.pk:
            raise InventoryError(f"{component} gehört nicht zu {part}.")
        key = model_key(component)
        if key is None:
            raise InventoryError("Ein Modellfoto braucht Hersteller und Produktname am Bauteil.")
        photo.manufacturer_key, photo.model_key = key
        replaced = Photo.objects.filter(
            part__isnull=True, manufacturer_key=key[0], model_key=key[1]
        )
    try:
        prepared = images.prepare(content, filename)
    except images.ImageError as error:
        raise InventoryError(str(error)) from error
    name = uuid.uuid4().hex
    try:
        with transaction.atomic():
            photo.image.save(f"{name}.jpg", ContentFile(prepared.large), save=False)
            photo.thumbnail.save(f"{name}-klein.jpg", ContentFile(prepared.small), save=False)
            for old in replaced:
                _remove(old)
            photo.save()
    except BaseException as error:
        _delete_files([photo.image, photo.thumbnail])
        if isinstance(error, IntegrityError):
            raise InventoryError(
                "Jemand anderes hat gleichzeitig ein Foto gespeichert; bitte die Seite neu laden."
            ) from error
        raise
    return photo


@transaction.atomic
def delete_photo(part: Part, photo: Photo, *, actor: User | None) -> None:
    """Löscht das eigene Foto des Teils oder das Foto eines seiner Modelle.

    Geht auch bei ausgesonderten Teilen, etwa wenn doch eine Person im Bild ist.
    """
    require(actor, Right.MANAGE_PARTS)
    keys = {model_key(component) for component in part.components.all()}
    if photo.part_id != part.pk and (photo.part_id is not None or _key_of(photo) not in keys):
        raise InventoryError(f"Das Foto gehört nicht zu {part}.")
    _remove(photo)
