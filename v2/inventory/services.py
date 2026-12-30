"""Anlegen von Teilen, Speichern von GAL-Dokumenten und Erfassen von Vorgängen.

Die Fachregeln, die die Datenbank nicht allein prüfen kann, stehen hier: Ein Produkt hat genau
ein Bauteil, ein System mindestens eines; nach dem Aussondern gibt es keine Vorgänge mehr;
eine Sperre setzt ein nicht gesperrtes Teil voraus.

Was die PSA betrifft, braucht eine gültige Sachkunde (CLAUDE.md, Fachregeln): Entsperren,
Aussondern, „keine PSA“ setzen oder aufheben und die PSA-relevanten Felder EI, Herstellungsjahr
und Datum 1. Einsatz ändern. Freigeben geht nur über eine PSA-Prüfung. Sperren darf jede Rolle ab
Verleiher; Teile anlegen und pflegen ab Trainer/Materialwart (Rechtetabelle, `accounts.rights`).
"""

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from accounts.models import User
from accounts.rights import Right, require
from inventory.models import (
    EVENTS_WITH_COMMENT,
    Component,
    ComponentRecord,
    Document,
    EquipmentModel,
    EventKind,
    ModelKey,
    Part,
    PartEvent,
    PartKind,
    PartRecord,
    RecordKind,
    model_key,
    normalize_ei,
)

if TYPE_CHECKING:
    from inspections.models import InspectionResult

PDF_MAGIC = b"%PDF-"

# Recht je Vorgang (Rechtetabelle). Nur Sperren braucht keine Sachkunde.
EVENT_RIGHTS = {
    EventKind.RELEASED: Right.PPE_FIELDS,
    EventKind.NO_PPE_SET: Right.PPE_FIELDS,
    EventKind.NO_PPE_CLEARED: Right.PPE_FIELDS,
    EventKind.LOCKED: Right.LOCK,
    EventKind.UNLOCKED: Right.INSPECT,
    EventKind.RETIRED: Right.INSPECT,
}

# Bauteilfelder, die geändert werden dürfen, und die davon PSA-relevanten.
COMPONENT_FIELDS = (
    "designation",
    "standard",
    "model_name",
    "manufacturer",
    "year_of_manufacture",
    "purchase_date",
    "first_use_date",
    "ei",
    "serial_number",
    "size",
)
PPE_COMPONENT_FIELDS = ("ei", "year_of_manufacture", "first_use_date")

# Festlegung #206 (Felix, 20.12.2026): Hinweis nach jeder Sperre und auf der Seite eines
# gesperrten Teils.
LOCK_STORAGE = (
    "Gesperrte Teile kommen ins Sperrlager, bis eine Person mit gültiger Sachkunde sie "
    "entsperrt oder aussondert."
)
_validate_url = URLValidator(schemes=["http", "https"])


class InventoryError(ValueError):
    """Ein Vorgang verstößt gegen eine Fachregel der Stammdaten."""


# Felder, die `ComponentRecord` festhält (#20): Zuordnung zum Teil und alle Bauteilfelder.
RECORDED_FIELDS = ("part", "position", *COMPONENT_FIELDS)


def component_values(component: Component) -> dict[str, str]:
    """Stand eines Bauteils als Text: Datum ISO 8601, leer statt fehlend."""
    values = {}
    for name in RECORDED_FIELDS:
        value = getattr(component, "part_id" if name == "part" else name)
        if value is None:
            values[name] = ""
        elif isinstance(value, date):
            values[name] = value.isoformat()
        else:
            values[name] = str(value)
    return values


# Felder, die `PartRecord` festhält (#223). „kind“ und die Herkunft ändern sich nie.
RECORDED_PART_FIELDS = ("kind", "name", "legacy_kind", "legacy_id", "documents")


def part_values(part: Part) -> dict[str, str]:
    """Stand eines Teils als Text, je Zeile eine GAL: Adresse oder Prüfsumme und Dateiname.

    Der Dateiname gehört dazu, weil die App die Datei nach ihm ausliefert, nicht nach der
    Prüfsumme.
    """
    documents = sorted(
        document.url or f"{document.sha256} {document.file.name}"
        for document in part.documents.all()
    )
    return {
        "kind": part.kind,
        "name": part.name,
        "legacy_kind": part.legacy_kind,
        "legacy_id": "" if part.legacy_id is None else str(part.legacy_id),
        "documents": "\n".join(documents),
    }


def _recorded(record: ComponentRecord | PartRecord, fields: Sequence[str]) -> dict[str, str]:
    """Festgehaltener Stand; Felder, die es damals noch nicht gab (z. B. Größe, #124), sind leer."""
    return {name: str(record.values.get(name, "")) for name in fields}


def _record(
    component: Component, kind: RecordKind, *, actor: User | None, changed: list[str] | None = None
) -> None:
    component.refresh_from_db()  # so, wie es in der Datenbank steht
    ComponentRecord.objects.create(
        component=component,
        kind=kind,
        actor=actor,
        changed=sorted(changed or []),
        values=component_values(component),
    )


def _record_part(
    part: Part, kind: RecordKind, *, actor: User | None, changed: list[str] | None = None
) -> None:
    PartRecord.objects.create(
        part=part,
        kind=kind,
        actor=actor,
        changed=changed or [],
        values=part_values(Part.objects.get(pk=part.pk)),  # so, wie es in der Datenbank steht
    )


def _require_unchanged(
    what: object, record: ComponentRecord | PartRecord | None, current: dict[str, str]
) -> None:
    """Vor einer Änderung: Die Zeile steht noch so in der Datenbank, wie zuletzt festgehalten.

    Sonst würde die Änderung einen Wert, den jemand an der App vorbei geändert hat, als neuen
    Stand festhalten und die Manipulation damit verdecken.
    """
    if record is None or current != _recorded(record, tuple(current)):
        raise InventoryError(
            f"{what} passt nicht zum festgehaltenen Stand und wird nicht geändert. "
            "Bitte das Prüfwerkzeug ausführen (kette_pruefen) und den Admin informieren."
        )


def _lock_part(part: Part) -> Part:
    """Das Teil gesperrt und so, wie es zuletzt festgehalten wurde."""
    stored = Part.objects.select_for_update().get(pk=part.pk)
    _require_unchanged(stored, stored.records.order_by("-id").first(), part_values(stored))
    return stored


def lock_models(keys: Iterable[ModelKey | None]) -> None:
    """Sperrt vorhandene Modelle, bevor der erste Eintrag die Hash-Kette sperrt (#224).

    Überall gilt die Reihenfolge Teil, Bauteil, Modell, Kette. Wer die Kette hält und erst dann
    auf ein Modell wartet, blockiert sich mit Änderungen am Modell und mit der Serienanlage.
    """
    wanted = Q(pk__in=[])
    for key in {key for key in keys if key is not None}:
        wanted |= Q(manufacturer_key=key[0], model_key=key[1])
    list(EquipmentModel.objects.select_for_update().filter(wanted).order_by("pk"))


def _keys_of(components: Sequence[Mapping[str, Any]]) -> list[ModelKey | None]:
    return [
        model_key(fields.get("manufacturer", ""), fields.get("model_name", ""))
        for fields in components
    ]


def switched_models(component: Component, fields: Mapping[str, Any]) -> list[ModelKey | None]:
    """Altes und neues Modell, wenn das Bauteil durch diese Änderung das Modell wechselt."""
    before = component.equipment_model.key if component.equipment_model else None
    current = {"manufacturer": component.manufacturer, "model_name": component.model_name}
    [after] = _keys_of([{**current, **fields}])
    return [] if before == after else [before, after]


def _component_label(name: str) -> str:
    return str(getattr(Component._meta.get_field(name), "verbose_name", name))


def _part_label(name: str) -> str:
    return str(getattr(Part._meta.get_field(name), "verbose_name", name))


def _history_problems(
    where: str,
    records: Sequence[ComponentRecord | PartRecord],
    current: dict[str, str],
    label: Callable[[str], str],
) -> list[str]:
    """Eine Zeile gegen ihre festgehaltene Geschichte; die Meldungen nennen Felder, keine Werte.

    Geprüft wird: Der erste Stand ist die Anlage, zwischen zwei Ständen ändern sich nur die
    vermerkten Felder, und die Zeile steht so in der Datenbank wie im letzten Stand.
    """
    if not records:
        return [f"{where}: kein festgehaltener Stand (an der App vorbei angelegt)."]
    problems = []
    if records[0].kind != RecordKind.CREATED:
        problems.append(f"{where}: Der erste festgehaltene Stand ist keine Anlage.")
    states = [_recorded(record, tuple(current)) for record in records]
    for (before, after), record in zip(pairwise(states), records[1:], strict=True):
        problems.extend(
            f"{where}: {label(name)} hat sich bis Stand #{record.pk} ohne Vermerk geändert."
            for name in current
            if name not in record.changed and before[name] != after[name]
        )
    problems.extend(
        f"{where}: {label(name)} weicht vom festgehaltenen Stand ab (an der App vorbei geändert)."
        for name in current
        if current[name] != states[-1][name]
    )
    return problems


def component_problems() -> list[str]:
    """Bauteile, die nicht zu ihrer festgehaltenen Geschichte passen (#20); leer = in Ordnung.

    Dazu gehört das Modell (#224): Im Bestand muss es Hersteller und Produktnamen des letzten
    Stands tragen. Ausgesonderte Teile behalten ihren Text, wenn sich das Modell ändert.
    """
    history: dict[int, list[ComponentRecord]] = {}
    for entry in ComponentRecord.objects.order_by("id").iterator():
        history.setdefault(entry.component_id, []).append(entry)
    retired = set(
        PartEvent.objects.filter(kind=EventKind.RETIRED).values_list("part_id", flat=True)
    )
    problems = []
    components = Component.objects.select_related("equipment_model").order_by("pk")
    for component in components.iterator():
        where = f"Bauteil #{component.pk} (Teil #{component.part_id})"
        records = history.get(component.pk, [])
        found = _history_problems(where, records, component_values(component), _component_label)
        if not found and component.part_id not in retired:
            recorded = _recorded(records[-1], ("manufacturer", "model_name"))
            model = component.equipment_model
            if (model.key if model else None) != model_key(**recorded):
                found.append(f"{where}: Modell passt nicht zu Hersteller und Produktname.")
        problems += found
    return problems


def part_problems() -> list[str]:
    """Teile, deren Bezeichnung oder GAL nicht zu ihrer Geschichte passen (#223); leer = gut."""
    history: dict[int, list[PartRecord]] = {}
    for entry in PartRecord.objects.order_by("id").iterator():
        history.setdefault(entry.part_id, []).append(entry)
    problems = []
    for part in Part.objects.prefetch_related("documents").order_by("pk"):
        problems += _history_problems(
            f"Teil #{part.pk}", history.get(part.pk, []), part_values(part), _part_label
        )
    return problems


def _add_components(part: Part, components: list[dict[str, Any]], *, actor: User | None) -> None:
    for position, fields in enumerate(components, start=1):
        created = Component.objects.create(part=part, position=position, **fields)
        _record(created, RecordKind.CREATED, actor=actor)
        _assign_model(created, actor=actor)


def _assign_model(component: Component, *, actor: User | None) -> None:
    """Ordnet das Bauteil dem Modell mit seinem Hersteller und Produktnamen zu (#224).

    Ein neues Modell entsteht dabei von selbst. Die GAL des Modells gelten sofort auch für das
    Teil. Der Text am Bauteil bleibt, wie er eingegeben wurde; eine andere Schreibweise zeigt der
    Katalog (`inventory.catalog`).
    """
    key = model_key(component.manufacturer, component.model_name)
    former = component.equipment_model
    if (former.key if former else None) == key:
        return
    model = None
    if key is not None:
        # Die Sperre hält ein gleichzeitiges Zusammenführen auf, das dieses Modell löschen würde.
        model, _ = EquipmentModel.objects.select_for_update().get_or_create(
            manufacturer_key=key[0],
            model_key=key[1],
            defaults={
                "manufacturer": component.manufacturer,
                "model_name": component.model_name,
                "standard": component.standard,
                "created_by": actor,
            },
        )
    component.equipment_model = model
    component.save(update_fields=["equipment_model"])
    if model is not None:
        for document in model.documents.order_by("pk"):
            attach_document([component.part], document, actor=actor)
    if former is not None:
        _remove_leftover(former)


def _remove_leftover(model: EquipmentModel) -> None:
    """Ein Modell ohne Bauteile, GAL und Foto entfällt, z. B. nach einem korrigierten Tippfehler."""
    locked = EquipmentModel.objects.select_for_update().filter(pk=model.pk).first()
    if locked is not None and not (
        locked.components.exists() or locked.documents.exists() or hasattr(locked, "photo")
    ):
        locked.delete()


def product_name(designation: str | None, model_name: str | None) -> str:
    """Bezeichnung eines Produkts, wenn niemand eine eigene vergibt, z. B. „Klettergurt Kestrel“."""
    return " ".join(filter(None, (designation, model_name)))[:200]


@transaction.atomic
def create_product(
    component: dict[str, Any],
    *,
    name: str | None = None,
    actor: User | None = None,
    legacy_kind: str = "",
    legacy_id: int | None = None,
) -> Part:
    """Legt ein Produkt mit genau einem Bauteil an; Status „neu, nicht freigegeben“."""
    require(actor, Right.MANAGE_PARTS)
    lock_models(_keys_of([component]))
    default_name = product_name(component.get("designation"), component.get("model_name"))
    part = Part.objects.create(
        kind=PartKind.PRODUCT,
        name=name or default_name or str(component.get("ei", "")),
        created_by=actor,
        legacy_kind=legacy_kind,
        legacy_id=legacy_id,
    )
    _record_part(part, RecordKind.CREATED, actor=actor)
    _add_components(part, [component], actor=actor)
    return part


@transaction.atomic
def create_system(
    name: str,
    components: list[dict[str, Any]],
    *,
    actor: User | None = None,
    legacy_kind: str = "",
    legacy_id: int | None = None,
) -> Part:
    """Legt ein System mit mindestens einem Bauteil an; Status „neu, nicht freigegeben“."""
    require(actor, Right.MANAGE_PARTS)
    if not components:
        raise InventoryError("Ein System braucht mindestens ein Bauteil.")
    lock_models(_keys_of(components))
    part = Part.objects.create(
        kind=PartKind.SYSTEM,
        name=name,
        created_by=actor,
        legacy_kind=legacy_kind,
        legacy_id=legacy_id,
    )
    _record_part(part, RecordKind.CREATED, actor=actor)
    _add_components(part, components, actor=actor)
    return part


def store_document_file(
    content: bytes, filename: str, *, title: str, actor: User | None = None
) -> Document:
    """Speichert eine GAL-Datei. Gleicher Inhalt wird nur einmal gespeichert.

    Angenommen werden nur PDFs (erkannt am Dateianfang, nicht an der Endung); gespeichert wird
    immer als `.pdf`, damit keine hochgeladene Datei als HTML oder Skript ausgeliefert wird.
    `filename` dient nur der Fehlermeldung.
    """
    require(actor, Right.MANAGE_PARTS)
    if not content.startswith(PDF_MAGIC):
        raise InventoryError(f"{filename} ist kein PDF; GAL-Dateien müssen PDFs sein.")
    digest = hashlib.sha256(content).hexdigest()
    existing = Document.objects.filter(sha256=digest).first()
    if existing is not None:
        return existing
    document = Document(title=title, sha256=digest, created_by=actor)
    document.file.save(f"{digest}.pdf", ContentFile(content), save=False)
    document.save()
    return document


def link_document(url: str, *, title: str, actor: User | None = None) -> Document:
    """Legt einen GAL-Link an oder gibt den vorhandenen mit derselben Adresse zurück.

    Nur http- und https-Adressen; `javascript:` und Ähnliches wird abgewiesen.
    """
    require(actor, Right.MANAGE_PARTS)
    try:
        _validate_url(url)
    except ValidationError as error:
        raise InventoryError(f"Ungültiger Link: {url!r} (nur http und https).") from error
    existing = Document.objects.filter(url=url, file="").first()
    if existing is not None:
        return existing
    return Document.objects.create(title=title, url=url, created_by=actor)


@transaction.atomic
def rename_part(part: Part, name: str, *, actor: User | None) -> Part:
    """Ändert die Bezeichnung eines Teils (Parität 3); ab Trainer/Materialwart."""
    require(actor, Right.MANAGE_PARTS)
    name = name.strip()
    if not name:
        raise InventoryError("Bitte eine Bezeichnung angeben.")
    part = Part.objects.select_for_update().get(pk=part.pk)
    if part.is_retired():
        raise InventoryError(f"{part} ist ausgesondert; Änderungen sind nicht möglich.")
    if part.name != name:
        part = _lock_part(part)
        part.name = name
        part.save(update_fields=["name"])
        _record_part(part, RecordKind.CHANGED, actor=actor, changed=["name"])
    return part


@transaction.atomic
def attach_document(parts: list[Part], document: Document, *, actor: User | None) -> int:
    """Hängt eine GAL an mehrere Teile (Parität 4); die Datei liegt dabei nur einmal vor.

    Gibt die Zahl der Teile zurück, die die GAL neu bekommen haben. Ausgesonderte Teile
    weisen den ganzen Vorgang ab.
    """
    require(actor, Right.MANAGE_PARTS)
    if not parts:
        raise InventoryError("Keine Teile ausgewählt.")
    # Die Vorgänge erst nach der Sperre lesen: `parts` kann schon länger geladen sein.
    locked = Part.objects.select_for_update().filter(pk__in=[part.pk for part in parts])
    current = locked.prefetch_related("events").order_by("pk")
    retired = [str(part) for part in current if part.is_retired()]
    if retired:
        raise InventoryError(f"Ausgesondert, keine Änderungen möglich: {', '.join(retired)}.")
    added = 0
    for part in parts:
        if not part.documents.filter(pk=document.pk).exists():
            _lock_part(part).documents.add(document)
            _record_part(part, RecordKind.CHANGED, actor=actor, changed=["documents"])
            added += 1
    return added


@transaction.atomic
def update_component(component: Component, *, actor: User | None, **fields: Any) -> Component:
    """Ändert Felder eines Bauteils (Parität 3).

    Beschreibende Felder ab Trainer/Materialwart; EI, Herstellungsjahr und Datum 1. Einsatz
    nur mit gültiger Sachkunde. „Nächste Prüfung“ ist kein Feld des Bauteils; sie ändert sich
    nur über eine Prüfung.
    """
    unknown = set(fields) - set(COMPONENT_FIELDS)
    if unknown:
        raise InventoryError(f"Nicht änderbare Felder: {', '.join(sorted(unknown))}")
    changed = [name for name, value in fields.items() if getattr(component, name) != value]
    if not changed:
        return component
    if set(changed) & set(PPE_COMPONENT_FIELDS):
        require(actor, Right.PPE_FIELDS)
    if set(changed) - set(PPE_COMPONENT_FIELDS):
        require(actor, Right.MANAGE_PARTS)
    if Part.objects.select_for_update().get(pk=component.part_id).is_retired():
        raise InventoryError(f"{component.part} ist ausgesondert; Änderungen sind nicht möglich.")
    _require_unchanged(
        component,
        component.records.order_by("-id").first(),
        component_values(Component.objects.select_for_update().get(pk=component.pk)),
    )
    lock_models(switched_models(component, fields))
    for name in changed:
        setattr(component, name, fields[name])
    component.save(update_fields=changed)
    _record(component, RecordKind.CHANGED, actor=actor, changed=changed)
    _assign_model(component, actor=actor)
    return component


@transaction.atomic
def record_event(
    part: Part,
    kind: EventKind,
    *,
    actor: User | None,
    comment: str = "",
    at: datetime | None = None,
    inspection_result: "InspectionResult | None" = None,
) -> PartEvent:
    """Erfasst einen Vorgang am Teil und prüft die Fachregeln dafür.

    Die Zeile des Teils wird gesperrt, damit gleichzeitige Vorgänge nacheinander geprüft werden.
    Vorgänge aus einer signierten Prüfung tragen den Verweis auf das Prüfergebnis.
    """
    Part.objects.select_for_update().get(pk=part.pk)
    moment = at or timezone.now()
    require(actor, EVENT_RIGHTS[kind])
    if part.is_retired():
        raise InventoryError(f"{part} ist ausgesondert; weitere Vorgänge sind nicht möglich.")
    if kind == EventKind.RELEASED and actor is not None and inspection_result is None:
        raise InventoryError("Freigeben geht nur über eine PSA-Prüfung.")
    if kind in EVENTS_WITH_COMMENT and not comment.strip():
        raise InventoryError(f"„{kind.label}“ braucht einen Kommentar.")
    if kind == EventKind.LOCKED and part.is_locked():
        raise InventoryError(f"{part} ist bereits gesperrt.")
    if kind == EventKind.UNLOCKED and not part.is_locked():
        raise InventoryError(f"{part} ist nicht gesperrt.")
    if kind == EventKind.RELEASED and part.events.filter(kind=EventKind.RELEASED).exists():
        raise InventoryError(f"{part} ist bereits freigegeben.")
    return PartEvent.objects.create(
        part=part,
        kind=kind,
        actor=actor,
        comment=comment,
        at=moment,
        inspection_result=inspection_result,
    )


def search_parts(parts: QuerySet[Part], query: str) -> QuerySet[Part]:
    """Suche über Bezeichnung, EI (ohne Leerzeichen/Großschreibung), Hersteller, Seriennummer."""
    query = query.replace("\x00", "")  # nimmt PostgreSQL in keinem Text an
    if not query:
        return parts
    match = (
        Q(name__icontains=query)
        | Q(components__designation__icontains=query)
        | Q(components__model_name__icontains=query)
        | Q(components__manufacturer__icontains=query)
        | Q(components__serial_number__icontains=query)
    )
    key = normalize_ei(query)
    if key:
        match |= Q(components__ei_key__contains=key)
    return parts.filter(match).distinct()
