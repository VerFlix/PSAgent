"""Freie Teile nach Art und Größe, für die Theke (#127) und den Vorgang am PC (#290).

Keine neue Fachlogik: Frei ist, was `lending.services.unavailability_by_part` für den ganzen
Zeitraum nicht beanstandet (gesperrt, PSA-Prüfung, Überschneidung). An der Theke beginnt er heute,
am PC am gewählten Tag.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from urllib.parse import unquote

from counter import kinds
from counter.kinds import Kind
from inventory.models import Component, EventKind, Part, normalize_ei
from inventory.sizes import ADULT, KIDS, size_label, sizes_covering
from lending import services

NO_SIZE = ""  # Gurte ohne Größenangabe
WANTED = [*ADULT, *KIDS, NO_SIZE]  # Größen, nach denen man bei Arten „nach Größe“ wählt


@dataclass(frozen=True)
class Offer:
    """Ein freies Teil einer Art, mit der EI und Größe seines Bauteils dieser Art."""

    part: Part
    ei: str
    size: str


@dataclass(frozen=True)
class Wish:
    """Gewünschte Anzahl einer Art; bei Arten „nach Größe“ in der Größe `wanted` (#290)."""

    kind: Kind
    wanted: str | None
    amount: int


def _component(part: Part, kind: Kind | None = None) -> Component | None:
    components = list(part.components.all())
    for component in components:
        if kind is None or kinds.code_of(component.ei) == kind.code:
            return component
    return components[0] if components else None


def reasons(part: Part, end: date) -> list[str]:
    """Gründe gegen eine Ausgabe von heute bis `end`; leer heißt frei."""
    return services.unavailability_reasons(part, services.today(), end)


def reasons_by_part(parts: Iterable[Part], end: date) -> dict[int, list[str]]:
    """Wie `reasons`, für viele Teile auf einmal (Schlüssel: Teil-ID, #228)."""
    return services.unavailability_by_part(parts, services.today(), end)


def offers(kind: Kind, end: date, *, start: date | None = None) -> list[Offer]:
    """Freie Teile der Art von `start` (ohne Angabe heute) bis `end`, nach EI-Nummer sortiert."""
    return offers_by_kind([kind], end, start=start).get(kind.code, [])


def offers_by_kind(
    wanted: Sequence[Kind], end: date, *, start: date | None = None
) -> dict[str, list[Offer]]:
    """Wie `offers`, für viele Arten auf einmal (Schlüssel: Kürzel), nur Arten mit Bestand."""
    in_stock = kinds.parts_of(*wanted).exclude(events__kind=EventKind.RETIRED)
    parts = list(in_stock.prefetch_related("components"))
    against = services.unavailability_by_part(parts, start or services.today(), end)
    found: dict[str, list[Offer]] = {}
    for kind in wanted:
        for part in parts:
            component = _component(part, kind) if kinds.is_of(part, kind) else None
            if component is None:
                continue
            free = found.setdefault(kind.code, [])
            if not against[part.pk]:
                free.append(Offer(part, component.ei, component.size))
    return {
        code: sorted(free, key=lambda offer: kinds.sort_key(offer.ei))
        for code, free in found.items()
    }


def fits(offer: Offer, wanted: str) -> bool:
    if wanted == NO_SIZE:
        return offer.size == ""
    return offer.size in sizes_covering(wanted)


def for_size(available: Iterable[Offer], wanted: str, taken: Collection[int]) -> list[Offer]:
    """Passende freie Gurte: genau passende zuerst, dann die engsten Bereiche (#124)."""
    order = [NO_SIZE] if wanted == NO_SIZE else sizes_covering(wanted)
    matching = [o for o in available if o.part.pk not in taken and fits(o, wanted)]
    return sorted(matching, key=lambda o: (order.index(o.size), kinds.sort_key(o.ei)))


def candidates(
    available: Iterable[Offer], wanted: str | None, taken: Collection[int]
) -> list[Offer]:
    """Freie Teile zur Wahl, das nächste zuerst; bei Arten „nach Größe“ nur passende."""
    if wanted is not None:
        return for_size(available, wanted, taken)
    return [offer for offer in available if offer.part.pk not in taken]


def pick(
    wishes: Sequence[Wish], available: Mapping[str, Iterable[Offer]], taken: Collection[int]
) -> list[list[Offer]]:
    """Je Wunsch die nächsten freien Teile, höchstens `amount`; `taken` bleibt außen vor.

    Ein verstellbarer Gurt passt zu mehreren Größen. Ist für einen Wunsch nichts mehr frei, weicht
    deshalb ein anderer auf ein ebenfalls passendes Teil aus: Es fehlt nur, was wirklich fehlt.
    """
    options = [candidates(available.get(wish.kind.code, ()), wish.wanted, taken) for wish in wishes]
    owner: dict[int, int] = {}  # Teil-ID → Wunsch

    def assign(wish: int, asked: set[int]) -> bool:
        asked.add(wish)
        for offer in options[wish]:
            if offer.part.pk not in owner:
                owner[offer.part.pk] = wish
                return True
        for offer in options[wish]:
            other = owner[offer.part.pk]
            if other not in asked and assign(other, asked):
                owner[offer.part.pk] = wish
                return True
        return False

    for index, wish in enumerate(wishes):
        for _ in range(wish.amount):
            if not assign(index, set()):
                break
    return [
        [offer for offer in found if owner.get(offer.part.pk) == index]
        for index, found in enumerate(options)
    ]


def wanted_label(wanted: str) -> str:
    return f"Größe {size_label(wanted)}" if wanted else "ohne Größenangabe"


def describe_size(size: str) -> str:
    if not size:
        return "ohne Größenangabe"
    return f"verstellbar {size_label(size)}" if "-" in size else f"Größe {size_label(size)}"


def find(raw: str) -> Component | None:
    """Bauteil zu einer eingegebenen oder gescannten EI (ohne Groß-/Kleinschreibung)."""
    value = raw.strip()
    if "/q/" in value:  # QR-Etikett: Link „…/q/<EI>“ mit kodierter EI (#14)
        value = unquote(value.rsplit("/q/", 1)[1])
    if not value:
        return None
    return Component.objects.select_related("part").filter(ei_key=normalize_ei(value)).first()


def suggest(raw: str, limit: int = 3) -> list[Component]:
    """EIs, die mit der Eingabe beginnen (ab dem ersten Zeichen nach dem Präfix)."""
    key = normalize_ei(raw)
    if len(key) <= len(normalize_ei(kinds.ei_prefix())):
        return []
    matches = (
        Component.objects.select_related("part").filter(ei_key__startswith=key).order_by("ei_key")
    )
    return sorted(matches[:50], key=lambda c: kinds.sort_key(c.ei))[:limit]
