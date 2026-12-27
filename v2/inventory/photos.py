"""Fotos am Teil: Modellfoto, am einzelnen Teil ersetzbar (#216, Felix, 23.12.2026).

Ein Modellfoto hängt am Modell des Bauteils (#224). Es gilt: eigenes Foto des Teils, sonst das
Modellfoto des ersten Bauteils, das eines hat. Maßgeblich bleibt immer die EI; das Foto hilft nur
beim Erkennen.

Hochladen, ersetzen und löschen ab Trainer/Materialwart (Rechtetabelle, „Teile anlegen,
Beschreibung, Fotos und GAL pflegen“).
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import Count, prefetch_related_objects
from django.db.models.fields.files import FieldFile

from accounts.models import User
from accounts.rights import Right, require
from core import images
from inventory.models import Component, EquipmentModel, EventKind, Part, Photo
from inventory.services import InventoryError

MAX_BYTES = images.MAX_BYTES


def model_photos(models: Iterable[int]) -> dict[int, Photo]:
    """Modellfotos (Schlüssel: Modell-ID); Modelle ohne Foto fehlen."""
    found = Photo.objects.filter(equipment_model__in=set(models))
    return {photo.equipment_model_id: photo for photo in found if photo.equipment_model_id}


def photos_for(parts: Iterable[Part]) -> dict[int, Photo]:
    """Das geltende Foto je Teil (Schlüssel: Teil-ID); Teile ohne Foto fehlen.

    Zwei Abfragen für beliebig viele Teile; eine mehr, wenn die Bauteile noch fehlen.
    """
    parts = list(parts)
    prefetch_related_objects(parts, "components")
    models = {
        part.pk: [c.equipment_model_id for c in part.components.all() if c.equipment_model_id]
        for part in parts
    }
    pictures = model_photos(pk for own_models in models.values() for pk in own_models)
    found = {
        part_id: next(pictures[pk] for pk in own_models if pk in pictures)
        for part_id, own_models in models.items()
        if any(pk in pictures for pk in own_models)
    }
    own = Photo.objects.filter(part__in=models)
    return found | {photo.part_id: photo for photo in own if photo.part_id is not None}


@dataclass(frozen=True)
class ModelTarget:
    """Ein Modell am Teil, für das ein Foto gelten kann."""

    component: Component
    model: EquipmentModel
    photo: Photo | None
    parts: int  # Teile mit diesem Modell, ohne ausgesonderte

    @property
    def label(self) -> str:
        return str(self.model)


def parts_in_stock(models: Iterable[int]) -> dict[int, int]:
    """Zahl der Teile je Modell (Schlüssel: Modell-ID), ohne ausgesonderte; ohne Teile fehlt es."""
    in_stock = Component.objects.exclude(part__events__kind=EventKind.RETIRED)
    counts = (
        in_stock.filter(equipment_model__in=set(models))
        .order_by()
        .values_list("equipment_model")
        .annotate(parts=Count("part", distinct=True))
    )
    return dict(counts)


def model_targets(part: Part) -> list[ModelTarget]:
    """Die Modelle der Bauteile, jedes einmal, mit Foto und Zahl der betroffenen Teile."""
    components: dict[int, Component] = {}
    for component in part.components.all():
        if component.equipment_model_id is not None:
            components.setdefault(component.equipment_model_id, component)
    if not components:
        return []
    models = EquipmentModel.objects.in_bulk(components)
    pictures, counts = model_photos(components), parts_in_stock(components)
    return [
        ModelTarget(component, models[pk], pictures.get(pk), counts.get(pk, 0))
        for pk, component in components.items()
    ]


def _delete_files(files: Iterable[FieldFile]) -> None:
    for file in files:
        if file.name:
            file.storage.delete(file.name)


def remove(photo: Photo) -> None:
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
        photo.equipment_model = component.equipment_model
        if photo.equipment_model is None:
            raise InventoryError("Ein Modellfoto braucht Hersteller und Produktname am Bauteil.")
        replaced = Photo.objects.filter(equipment_model=photo.equipment_model)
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
                remove(old)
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
    models = {component.equipment_model_id for component in part.components.all()}
    if photo.part_id != part.pk and (
        photo.part_id is not None or photo.equipment_model_id not in models
    ):
        raise InventoryError(f"Das Foto gehört nicht zu {part}.")
    remove(photo)
