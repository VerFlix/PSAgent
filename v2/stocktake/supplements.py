"""Bei der Inventur ergänzen (#227, Teil 2): fehlende Größen und Etiketten zum Drucken.

Festlegung (Felix, 01.01.2027): Größe und Fotos pflegt weiter erst Trainer/Materialwart; Verleiher
scannen nur. Die Größe ändert `inventory.services.update_component`, sie steht damit in der
Geschichte des Bauteils und in der Hash-Kette.

Hier füllt eine Größe nur eine Lücke. So überschreibt niemand, was eine andere Person am selben
Regal gerade eingetragen hat; ändern geht wie immer über „Bearbeiten“.

Ein vorgemerktes Etikett ist nur ein Merkzettel zum Drucken: Scannende setzen ihn, gedruckt und
abgehakt wird ab Trainer/Materialwart.
"""

from collections.abc import Iterable, Mapping

from django.db import transaction
from django.db.models import Prefetch, QuerySet

from accounts.models import User
from accounts.rights import Right, require
from counter import kinds
from counter.kinds import Kind
from inventory.models import Component, EventKind, Part
from inventory.services import InventoryError, update_component
from inventory.sizes import SIZES, size_label
from stocktake.models import LabelNote
from stocktake.services import StocktakeError


def is_sized(component: Component) -> bool:
    """Gehört das Bauteil zu einer Art, die man an der Theke nach Größe wählt?"""
    kind = kinds.by_code(kinds.code_of(component.ei))
    return kind is not None and kind.sized


def without_size(kind: Kind | None) -> QuerySet[Component]:
    """Bauteile ohne Größe im Bestand; ohne `kind` alle Arten, die nach Größe gewählt werden."""
    wanted = [kind] if kind else [entry for entry in kinds.all_kinds() if entry.sized]
    return (
        Component.objects.filter(size="", part__in=kinds.parts_of(*wanted).values("pk"))
        .exclude(part__events__kind=EventKind.RETIRED)
        .select_related("part")
        .order_by("ei_key")
    )


def add_size(component: Component, size: str, *, actor: User) -> Component:
    """Trägt eine fehlende Größe nach."""
    require(actor, Right.MANAGE_PARTS)
    if size not in SIZES:
        raise StocktakeError("Bitte eine Größe wählen.")
    with transaction.atomic():
        # Erst das Teil, dann das Bauteil: dieselbe Reihenfolge wie in `inventory.services`.
        Part.objects.select_for_update().get(pk=component.part_id)
        fresh = Component.objects.get(pk=component.pk)
        if fresh.size == size:
            return fresh
        if fresh.size:
            raise StocktakeError(
                f"{fresh.ei} hat schon die Größe {size_label(fresh.size)}. "
                "Ändern geht auf der Teileseite unter „Bearbeiten“."
            )
        try:
            return update_component(fresh, actor=actor, size=size)
        except InventoryError as error:
            raise StocktakeError(str(error)) from error


def add_sizes(sizes: Mapping[int, str], *, actor: User) -> tuple[int, list[str]]:
    """Trägt mehrere Größen nach (Schlüssel: Bauteil-ID); gibt Anzahl und Meldungen zurück.

    Jedes Bauteil für sich: Scheitert eines, bleiben die übrigen Eingaben gespeichert.
    """
    require(actor, Right.MANAGE_PARTS)
    problems = []
    saved = 0
    for component in Component.objects.filter(pk__in=sizes).order_by("part_id", "pk"):
        try:
            add_size(component, sizes[component.pk], actor=actor)
        except StocktakeError as error:
            problems.append(str(error))
        else:
            saved += 1
    return saved, problems


def note_label(part: Part, *, actor: User) -> None:
    """Merkt das Etikett zum Drucken vor; zweimal vormerken ändert nichts."""
    require(actor, Right.STOCKTAKE)
    if part.is_retired():
        raise StocktakeError(f"{part} ist ausgesondert und bekommt kein Etikett.")
    LabelNote.objects.get_or_create(part=part, defaults={"actor": actor})


def noted_labels() -> list[LabelNote]:
    """Vorgemerkte Etiketten; inzwischen ausgesonderte Teile bekommen keines mehr."""
    notes = LabelNote.objects.select_related("part", "actor").prefetch_related(
        Prefetch("part__components", queryset=Component.objects.order_by("position")),
        "part__events",
    )
    return [note for note in notes.order_by("part__name", "pk") if not note.part.is_retired()]


def labels_printed(notes: Iterable[int], *, actor: User) -> int:
    """Hakt genau diese Merkzettel ab; was seit dem Drucken dazukam, bleibt vorgemerkt."""
    require(actor, Right.MANAGE_PARTS)
    count, _ = LabelNote.objects.filter(pk__in=list(notes)).delete()
    return count
