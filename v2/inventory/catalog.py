"""Modellkatalog (#224): gleiche Teile einmal beschreiben (Felix, 27.12.2026).

- Eine Korrektur am Modell gilt für alle Teile dieses Modells im Bestand, und nur für sie:
  Ausgesonderte Teile behalten ihren Text. Je Bauteil entsteht ein `ComponentRecord`; signierte
  Protokolle ändern sich nicht. Die Bezeichnung eines Produkts folgt dem Produktnamen, solange ihr
  niemand eine eigene gegeben hat.
- Eine GAL am Modell gilt sofort für alle vorhandenen und neuen Teile; GAL am einzelnen Teil
  bleiben.
- Ähnliche Schreibweisen sind nur ein Vorschlag; jedes Zusammenführen bestätigt ein Mensch.
- Die Ausgabe der Norm (z. B. EN 12277:2007) gehört zum einzelnen Teil. Sie ändert sich dort nur,
  wenn jemand die Norm am Modell ändert oder die Teile ausdrücklich angleicht, nie durch einen
  neuen Namen oder beim Zusammenführen (Felix, 28.12.2026). Eine leere Norm am Modell ersetzt nie
  die am Teil.

Wer ein Teil anlegt oder ändert, ordnet es über `inventory.services` dem Modell zu. Alles hier ab
Trainer/Materialwart (Rechtetabelle, „Teile anlegen, Beschreibung, Fotos und GAL pflegen“).
"""

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import Count, QuerySet

from accounts.models import User
from accounts.rights import Right, require
from core import chain
from inventory import photos
from inventory.models import (
    Component,
    Document,
    EquipmentModel,
    EventKind,
    Part,
    PartKind,
    Photo,
    clean_text,
    model_key,
)
from inventory.services import (
    InventoryError,
    attach_document,
    product_name,
    rename_part,
    update_component,
)
from inventory.spelling import groups, manufacturer_relation, model_relation

MODEL_FIELDS = ("manufacturer", "model_name", "standard")
LABELS = {
    "manufacturer": "Hersteller",
    "model_name": "Produktname",
    "standard": "gem. EN",
    "name": "Bezeichnung des Teils",
}


class ModelExistsError(InventoryError):
    """Hersteller und Produktname gehören schon zu einem anderen Modell."""

    def __init__(self, model: EquipmentModel) -> None:
        super().__init__(f"Das Modell „{model}“ gibt es schon.")
        self.model = model


class OutdatedPlanError(InventoryError):
    """Seit der Vorschau hat sich etwas geändert; es wäre etwas anderes geschehen als angezeigt."""


# --- Was sich ändern würde ---


@dataclass(frozen=True)
class Change:
    """Ein Feld eines Bauteils, das den Wert vom Modell bekommt; „name“ steht am Teil."""

    component: Component
    field: str
    old: str
    new: str

    @property
    def label(self) -> str:
        return LABELS[self.field]

    @property
    def only_spaces(self) -> bool:
        """Auf der Seite sähen alt und neu gleich aus."""
        return clean_text(self.old) == self.new


def _differences(component: Component, values: Mapping[str, str]) -> list[Change]:
    changes = [
        Change(component, name, getattr(component, name), values[name])
        for name in MODEL_FIELDS
        if values[name] and getattr(component, name) != values[name]
    ]
    part, new = component.part, product_name(component.designation, values["model_name"])
    generated = part.name == product_name(component.designation, component.model_name)
    if part.kind == PartKind.PRODUCT and generated and part.name != new:
        changes.append(Change(component, "name", part.name, new))
    return changes


def grouped(changes: Iterable[Change]) -> list[tuple[Change, list[Component]]]:
    """Gleiche Änderungen einmal, mit allen Bauteilen, für die sie gelten."""
    rows: dict[tuple[str, str, str], tuple[Change, list[Component]]] = {}
    for change in changes:
        key = change.field, change.old, change.new
        rows.setdefault(key, (change, []))[1].append(change.component)
    return list(rows.values())


def components_in_stock(models: Iterable[EquipmentModel]) -> QuerySet[Component]:
    return (
        Component.objects.filter(equipment_model__in=[model.pk for model in models])
        .exclude(part__events__kind=EventKind.RETIRED)
        .select_related("part")
        .order_by("part__name", "part_id", "position")
    )


def _parts(components: Iterable[Component]) -> list[Part]:
    return list({component.part_id: component.part for component in components}.values())


def values_of(model: EquipmentModel) -> dict[str, str]:
    return {name: getattr(model, name) for name in MODEL_FIELDS}


def deviations(model: EquipmentModel) -> list[Change]:
    """Teile im Bestand, deren Angaben anders lauten als am Modell."""
    values = values_of(model)
    return [
        change
        for component in components_in_stock([model])
        for change in _differences(component, values)
    ]


@dataclass(frozen=True)
class Plan:
    """Was Ändern oder Zusammenführen bewirkt: erst zeigen, dann genau das tun."""

    target: EquipmentModel
    sources: tuple[EquipmentModel, ...]
    values: dict[str, str]
    align: bool
    changes: list[Change]
    kept: list[Change]  # Teile, die ihre eigene Norm behalten, obwohl am Modell eine andere steht
    documents: list[tuple[Document, list[Part]]]  # GAL, die Teile dabei neu bekommen
    photo: Photo | None
    dropped_photos: list[Photo]

    @property
    def model_changes(self) -> list[tuple[str, str, str]]:
        """Feld, alt, neu am Modell selbst."""
        return [
            (LABELS[name], old, self.values[name])
            for name, old in values_of(self.target).items()
            if old != self.values[name]
        ]

    @property
    def empty(self) -> bool:
        return not (self.sources or self.model_changes or self.changes or self.documents)

    @property
    def parts(self) -> int:
        """Teile im Bestand, an denen sich etwas ändert."""
        changed = {change.component.part_id for change in self.changes}
        return len(changed | {part.pk for _, parts in self.documents for part in parts})

    @property
    def rows(self) -> list[tuple[Change, list[Component]]]:
        return grouped(self.changes)

    @property
    def kept_rows(self) -> list[tuple[Change, list[Component]]]:
        return grouped(self.kept)

    @property
    def state(self) -> str:
        """Prüfsumme dessen, was gezeigt wurde; weicht sie beim Speichern ab, wird neu gefragt."""
        shown = [
            [self.target.pk, *(source.pk for source in self.sources)],
            self.model_changes,
            [[c.component.pk, c.field, c.old, c.new] for c in self.changes],
            [[c.component.pk, c.old, c.new] for c in self.kept],
            [[document.pk, [part.pk for part in parts]] for document, parts in self.documents],
            [photo.pk for photo in self.dropped_photos],
        ]
        return hashlib.sha256(json.dumps(shown).encode()).hexdigest()


def find(manufacturer: str, model_name: str) -> EquipmentModel | None:
    key = model_key(manufacturer, model_name)
    if key is None:
        raise InventoryError("Ein Modell braucht Hersteller und Produktname.")
    return EquipmentModel.objects.filter(manufacturer_key=key[0], model_key=key[1]).first()


def plan(
    target: EquipmentModel,
    values: Mapping[str, str],
    sources: Sequence[EquipmentModel] = (),
    *,
    align: bool = False,
) -> Plan:
    """Vorschau: `target` bekommt `values`, `sources` gehen in ihm auf.

    Die Norm an den Teilen ändert sich nur mit der Norm am Modell oder mit `align`.
    """
    values = {name: clean_text(values[name]) for name in MODEL_FIELDS}
    models = [target, *sources]
    same = find(values["manufacturer"], values["model_name"])
    if same is not None and same not in models:
        raise ModelExistsError(same)
    components = list(components_in_stock(models))
    parts = _parts(components)
    found = [change for c in components for change in _differences(c, values)]
    norm = align or (not sources and values["standard"] != target.standard)
    held: dict[int, set[int]] = {part.pk: set() for part in parts}
    links = Part.documents.through.objects.filter(part__in=held)
    for part_id, document_id in links.values_list("part_id", "document_id"):
        held[part_id].add(document_id)
    documents = Document.objects.filter(equipment_models__in=models).distinct().order_by("pk")
    pictures = photos.model_photos(model.pk for model in models)
    shown = [pictures[model.pk] for model in models if model.pk in pictures]
    return Plan(
        target=target,
        sources=tuple(sources),
        values=values,
        align=align,
        changes=[change for change in found if norm or change.field != "standard"],
        kept=[
            change
            for change in found
            if not norm and change.field == "standard" and not change.only_spaces
        ],
        documents=[
            (document, missing)
            for document in documents
            if (missing := [part for part in parts if document.pk not in held[part.pk]])
        ],
        photo=shown[0] if shown else None,
        dropped_photos=shown[1:],
    )


def _merged_standard(target: EquipmentModel, sources: Sequence[EquipmentModel]) -> str:
    """Die Norm des Ziels; fehlt sie, die der anderen, wenn sie eindeutig ist.

    Eine leere Norm am Modell kann Absicht sein und bleibt leer, sobald Teile oder Modelle
    verschiedene Angaben haben.
    """
    offered = {source.standard for source in sources if source.standard}
    if target.standard or not offered:
        return target.standard
    own = components_in_stock([target, *sources]).values_list("standard", flat=True)
    found = offered | {text for text in map(clean_text, own) if text}
    return found.pop() if len(found) == 1 else ""


def merge_plan(target: EquipmentModel, sources: Sequence[EquipmentModel]) -> Plan:
    """Zusammenführen: Es gelten Hersteller und Produktname des Ziels; die Norm bleibt am Teil."""
    values = values_of(target) | {"standard": _merged_standard(target, sources)}
    return plan(target, values, sources)


# --- Ändern ---


def _lock(models: Sequence[EquipmentModel]) -> list[EquipmentModel]:
    """Sperrt Teile, Bauteile und Modelle, in der Reihenfolge wie beim Bearbeiten eines Teils."""
    wanted = [model.pk for model in models]
    members = Component.objects.filter(equipment_model__in=wanted)
    parts = Part.objects.filter(pk__in=members.values("part"))
    list(parts.select_for_update().order_by("pk"))
    list(members.select_for_update().order_by("pk"))
    locked = EquipmentModel.objects.select_for_update().filter(pk__in=wanted).order_by("pk")
    found = {model.pk: model for model in locked}
    if set(wanted) - set(found):
        raise OutdatedPlanError("Ein Modell gibt es nicht mehr; inzwischen zusammengeführt.")
    return [found[pk] for pk in wanted]


@transaction.atomic
def apply(planned: Plan, *, actor: User | None) -> EquipmentModel:
    """Führt die Vorschau aus, ganz oder gar nicht; jede Änderung am Bauteil wird festgehalten."""
    require(actor, Right.MANAGE_PARTS)
    target, *sources = _lock([planned.target, *planned.sources])
    current = plan(target, planned.values, sources, align=planned.align)
    if current.state != planned.state:
        raise OutdatedPlanError("Inzwischen hat sich etwas geändert; bitte noch einmal prüfen.")
    # Erst die Kette, dann der neue Name: Wer gerade ein Teil mit genau diesem Namen anlegt, hält
    # die Kette und wartete sonst auf uns, wir auf ihn.
    chain.lock()
    if sources:
        _refuse_lost_checkpoints(sources)
        _absorb(target, sources, current)
    for name, value in current.values.items():
        setattr(target, name, value)
    try:
        with transaction.atomic():
            target.save()
    except IntegrityError as error:
        raise OutdatedPlanError("Das Modell hat gerade jemand anderes angelegt.") from error
    fields: dict[int, dict[str, str]] = {}
    for change in current.changes:
        fields.setdefault(change.component.pk, {})[change.field] = change.new
    changed = Component.objects.filter(pk__in=fields).select_related("part").order_by("pk")
    for component in changed:
        values = fields[component.pk]
        if name := values.pop("name", ""):
            rename_part(component.part, name, actor=actor)
        update_component(component, actor=actor, **values)
    for document, parts in current.documents:
        attach_document(parts, document, actor=actor)
    return target


def _refuse_lost_checkpoints(sources: Sequence[EquipmentModel]) -> None:
    """Prüfpunkte eines Modells (#235) gingen beim Zusammenführen still verloren."""
    from inspections import checkpoints

    for source in sources:
        if checkpoints.points_of(checkpoints.for_model(source)):
            raise InventoryError(
                f"„{source}“ hat eigene Prüfpunkte. Eine Person mit gültiger Sachkunde "
                "muss sie zuerst beim Zielmodell eintragen und hier leeren."
            )


def _absorb(target: EquipmentModel, sources: Sequence[EquipmentModel], planned: Plan) -> None:
    """Bauteile (auch ausgesonderte), GAL und Foto gehen auf das Ziel über."""
    Component.objects.filter(equipment_model__in=sources).update(equipment_model=target)
    target.documents.add(*Document.objects.filter(equipment_models__in=sources))
    for photo in planned.dropped_photos:
        photos.remove(photo)
    if planned.photo is not None:
        Photo.objects.filter(pk=planned.photo.pk).update(equipment_model=target)
    EquipmentModel.objects.filter(pk__in=[source.pk for source in sources]).delete()


@transaction.atomic
def create_model(values: Mapping[str, str], *, actor: User | None) -> EquipmentModel:
    """Legt ein Modell ohne Teile an, z. B. vor einer Lieferung."""
    require(actor, Right.MANAGE_PARTS)
    values = {name: clean_text(values[name]) for name in MODEL_FIELDS}
    if (same := find(values["manufacturer"], values["model_name"])) is not None:
        raise ModelExistsError(same)
    try:
        with transaction.atomic():
            return EquipmentModel.objects.create(**values, created_by=actor)
    except IntegrityError as error:
        raise InventoryError("Das Modell hat gerade jemand anderes angelegt.") from error


@transaction.atomic
def delete_model(model: EquipmentModel, *, actor: User | None) -> None:
    """Löscht ein Modell ohne Teile samt Modellfoto; die GAL selbst bleiben gespeichert."""
    require(actor, Right.MANAGE_PARTS)
    [model] = _lock([model])
    if model.components.exists():
        raise InventoryError(f"Zum Modell „{model}“ gibt es Teile; es lässt sich nicht löschen.")
    for photo in Photo.objects.filter(equipment_model=model):
        photos.remove(photo)
    model.delete()


@transaction.atomic
def add_document(model: EquipmentModel, document: Document, *, actor: User | None) -> int:
    """GAL für das Modell; gibt zurück, wie viele Teile im Bestand sie neu bekommen haben."""
    require(actor, Right.MANAGE_PARTS)
    [model] = _lock([model])
    model.documents.add(document)
    parts = _parts(components_in_stock([model]))
    return attach_document(parts, document, actor=actor) if parts else 0


@transaction.atomic
def remove_document(model: EquipmentModel, document: Document, *, actor: User | None) -> None:
    """Neue Teile bekommen die GAL nicht mehr; Teile, die sie schon haben, behalten sie."""
    require(actor, Right.MANAGE_PARTS)
    [model] = _lock([model])
    model.documents.remove(document)


# --- Übersicht ---


@dataclass(frozen=True)
class ModelRow:
    """Ein Modell in der Liste."""

    model: EquipmentModel
    parts: int  # im Bestand
    documents: int
    deviating: int  # Teile im Bestand mit anderen Angaben als am Modell


def overview(models: Iterable[EquipmentModel]) -> list[ModelRow]:
    """Zahlen zu allen Modellen, mit gleich vielen Abfragen für beliebig viele."""
    models = list(models)
    values = {model.pk: values_of(model) for model in models}
    parts: dict[int, set[int]] = {pk: set() for pk in values}
    deviating: dict[int, set[int]] = {pk: set() for pk in values}
    for component in components_in_stock(models):
        pk = component.equipment_model_id
        assert pk is not None  # noqa: S101 – danach ist gefiltert
        parts[pk].add(component.part_id)
        if _differences(component, values[pk]):
            deviating[pk].add(component.part_id)
    counted = EquipmentModel.objects.filter(pk__in=values).order_by().annotate(n=Count("documents"))
    documents = dict(counted.values_list("pk", "n"))
    return [
        ModelRow(model, len(parts[model.pk]), documents.get(model.pk, 0), len(deviating[model.pk]))
        for model in models
    ]


def part_documents(model: EquipmentModel) -> list[tuple[Document, int]]:
    """GAL an Teilen dieses Modells, die noch nicht für das ganze Modell gelten, mit Teilezahl."""
    parts = _parts(components_in_stock([model]))
    found = (
        Document.objects.filter(parts__in=parts)
        .exclude(equipment_models=model)
        .annotate(n=Count("parts", distinct=True))
        .order_by("title", "pk")
    )
    return [(document, document.n) for document in found]


def similar(models: Iterable[EquipmentModel]) -> list[list[EquipmentModel]]:
    """Modelle, die vielleicht dasselbe meinen; ob es stimmt, entscheidet ein Mensch."""
    models = list(models)
    makers = {model.manufacturer_key: model.manufacturer for model in models}
    same_product = model_relation(makers.values())

    def relation(a: EquipmentModel, b: EquipmentModel) -> str:
        if a.model_key == b.model_key:
            return "gleicher Produktname"
        return same_product(a.model_name, b.model_name)

    found = []
    for names in groups(makers.values(), manufacturer_relation):
        of_maker = [model for model in models if makers[model.manufacturer_key] in names]
        found += [group for group in groups(of_maker, relation) if len(group) > 1]
    return found
