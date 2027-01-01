"""Feste Gründe einer Sperre (#234): Sperren, auf die jemand mit Sachkunde noch reagieren soll.

Wie bei den Schadensgründen der Theke (Felix, 03.11.2026) steht der Grund als Text vorn im
Sperrkommentar, z. B. „unsicher, bitte ansehen: Naht sieht anders aus“; ein eigenes Feld gibt es
nicht. So steht er ohne Weiteres in Zeitleiste, Hash-Kette und Sammelmail. Ein weiterer fester
Grund ist eine Zeile in `FixedReason`; der Satz dazu bleibt Pflicht wie bei jeder Sperre.
"""

from collections.abc import Iterable
from enum import StrEnum

from inventory.models import Part, PartEvent
from inventory.services import InventoryError


class FixedReason(StrEnum):
    UNSURE = "unsicher, bitte ansehen"
    MISSING = "vermisst"  # bei der Inventur nicht gefunden (#227)


def lock_text(reason: FixedReason, sentence: str) -> str:
    """Sperrkommentar aus festem Grund und Satz."""
    sentence = sentence.strip()
    if not sentence:
        raise InventoryError("Bitte in einem Satz dazuschreiben, was ist.")
    return f"{reason}: {sentence}"


def locked_ids(parts: Iterable[Part]) -> set[int]:
    """Welche dieser Teile gerade gesperrt sind; gleich viele Abfragen für ein oder viele Teile."""
    fresh = Part.objects.filter(pk__in=[part.pk for part in parts]).prefetch_related("events")
    return {part.pk for part in fresh if part.is_locked()}


def has_reason(lock: PartEvent | None, reason: FixedReason) -> bool:
    return lock is not None and lock.comment.startswith(f"{reason}: ")
