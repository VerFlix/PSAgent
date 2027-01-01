"""Inventur beginnen, scannen, abschließen und abbrechen (#227).

Festlegung (Felix, 01.01.2027): Scannen ab Verleiher, beginnen und beenden ab Trainer/Materialwart.

Mehrere Personen scannen gleichzeitig, oft mit schlechtem Empfang. Deshalb darf jeder Scan beliebig
oft ankommen: Die Zeile der Inventur wird gesperrt, und je Inventur steht jede EI genau einmal da
(auch in der Datenbank). Die Sperre hält auch ein Ende auf, das gleichzeitig mit einem Scan kommt.
Reihenfolge der Sperren: Inventur, Teil, dann erst die Hash-Kette (wie `inventory.services`).
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from urllib.parse import unquote
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from accounts.counter import QR_PREFIX
from accounts.models import User
from accounts.rights import Right, require
from core import chain
from counter import kinds
from inventory.lock_reasons import FixedReason, lock_text
from inventory.models import Component, EventKind, Part, normalize_ei
from inventory.services import record_event
from stocktake import report, results
from stocktake.models import EndKind, Stocktake, StocktakeEnd, StocktakeReport, StocktakeScan
from stocktake.results import Group

MAX_EI = 100


class StocktakeError(ValueError):
    """Ein Schritt der Inventur ist nicht möglich; der Text sagt, warum."""


class StocktakeOverError(StocktakeError):
    """Die Inventur ist schon beendet; dieser Scan zählt nicht mehr."""


class MissingChangedError(StocktakeError):
    """Seit der Anzeige hat sich geändert, was fehlt; die Person muss die neue Liste sehen."""


class Outcome(StrEnum):
    COUNTED = "counted"
    AGAIN = "again"  # dieselbe EI war schon gescannt
    UNKNOWN = "unknown"  # nicht im System; der Scan ist trotzdem gespeichert


@dataclass(frozen=True)
class Scanned:
    outcome: Outcome
    scan: StocktakeScan


def current() -> Stocktake | None:
    """Die laufende Inventur; es gibt höchstens eine."""
    return Stocktake.objects.filter(end__isnull=True).select_related("actor").first()


@transaction.atomic
def start(*, actor: User, kind_code: str = "") -> Stocktake:
    """Beginnt eine Inventur, auf Wunsch nur für eine Art."""
    require(actor, Right.MANAGE_STOCKTAKE)
    kind = kinds.by_code(kind_code) if kind_code else None
    if kind_code and kind is None:
        raise StocktakeError("Diese Art gibt es nicht.")
    chain.lock()  # zwei gleichzeitige Starts nacheinander
    if (running := current()) is not None:
        raise StocktakeError(f"Die {running} läuft noch. Bitte zuerst beenden.")
    return Stocktake.objects.create(
        kind_code=kind.code if kind else "", kind_label=kind.label if kind else "", actor=actor
    )


def read_ei(raw: str) -> str:
    """EI aus einem Scan: das QR-Etikett enthält „…/q/<EI>“, Handscanner und Tastatur die EI.

    Auch eine unbekannte EI wird gespeichert und lässt sich nie mehr löschen. Was erkennbar kein
    Etikett ist, darf deshalb nicht so weit kommen: die QR-Karte der Theke (Zugangsdaten) und der
    Mitgliedsausweis (Geburtsdatum). Die Meldungen wiederholen den Inhalt nicht.
    """
    text = raw.strip().replace("\x00", "")
    marker = text.rfind("/q/")
    if marker >= 0:
        text = unquote(text[marker + 3 :]).strip().replace("\x00", "")
    elif "://" in text:
        raise StocktakeError("Das ist ein Link, aber kein Etikett von PSAgent.")
    if text.upper().startswith(QR_PREFIX):
        raise StocktakeError("Das ist eine QR-Karte für die Theke, kein Etikett.")
    if "*" in text or _member_number(text):
        raise StocktakeError("Das ist ein Mitgliedsausweis, kein Etikett.")
    if not normalize_ei(text):
        raise StocktakeError("Bitte eine EI scannen oder eingeben.")
    if len(text) > MAX_EI:
        raise StocktakeError("Das ist zu lang für eine EI.")
    return text


def _member_number(text: str) -> bool:
    """Mitgliedsnummer „SSS/OO/MMMMMM“ (`lending.members`), außer es ist wirklich eine EI."""
    from lending.members import CARD

    if CARD.fullmatch(text) is None:
        return False
    return not Component.objects.filter(ei_key=normalize_ei(text)).exists()


def _moment(stocktake: Stocktake, claimed: datetime | None) -> datetime:
    """Zeit des Scans laut Gerät; geht dessen Uhr erkennbar falsch, gilt der Eingang."""
    now = timezone.now()
    return claimed if claimed is not None and stocktake.started_at <= claimed <= now else now


@transaction.atomic
def scan(
    stocktake: Stocktake,
    raw: str,
    client_id: UUID,
    *,
    actor: User,
    scanned_at: datetime | None = None,
) -> Scanned:
    """Zählt ein Etikett. Kommt derselbe Scan noch einmal, ist die Antwort dieselbe."""
    require(actor, Right.STOCKTAKE)
    ei = read_ei(raw)
    Stocktake.objects.select_for_update().get(pk=stocktake.pk)
    key = normalize_ei(ei)
    earlier = stocktake.scans.filter(ei_key=key).select_related("component__part", "actor").first()
    if earlier is not None:
        return Scanned(
            Outcome.AGAIN if earlier.client_id != client_id else _outcome(earlier), earlier
        )
    end = StocktakeEnd.objects.filter(stocktake=stocktake).first()
    if end is not None:
        raise StocktakeOverError(
            f"Die {stocktake} ist seit {timezone.localtime(end.at):%d.%m.%Y %H:%M} Uhr "
            f"{end.get_kind_display()}. Dieser Scan zählt nicht mehr."
        )
    if StocktakeScan.objects.filter(client_id=client_id).exists():
        raise StocktakeError("Diese Kennung gehört zu einem anderen Scan.")
    component = Component.objects.filter(ei_key=key).first()
    if component is not None:
        # Vor der Kette, sonst blockieren sich Scan und Änderung am Teil gegenseitig.
        Part.objects.select_for_update().get(pk=component.part_id)
    created = StocktakeScan.objects.create(
        stocktake=stocktake,
        client_id=client_id,
        ei=component.ei if component else ei,
        ei_key=key,
        component=component,
        scanned_at=_moment(stocktake, scanned_at),
        actor=actor,
    )
    return Scanned(_outcome(created), created)


def _outcome(scan: StocktakeScan) -> Outcome:
    return Outcome.COUNTED if scan.component_id is not None else Outcome.UNKNOWN


@transaction.atomic
def cancel(stocktake: Stocktake, comment: str, *, actor: User) -> StocktakeEnd:
    """Bricht ab, z. B. nach einem Versuch: Kein Teil ändert sich, die Scans bleiben stehen."""
    require(actor, Right.MANAGE_STOCKTAKE)
    if not comment.strip():
        raise StocktakeError("Bitte angeben, warum die Inventur abgebrochen wird.")
    lock_running(stocktake)
    return StocktakeEnd.objects.create(
        stocktake=stocktake, kind=EndKind.CANCELLED, comment=comment.strip(), actor=actor
    )


@transaction.atomic
def close(
    stocktake: Stocktake, missing: Collection[int], *, actor: User, comment: str = ""
) -> StocktakeReport:
    """Schließt ab: sperrt die fehlenden Teile als vermisst und hält das Ergebnis im Protokoll fest.

    `missing` sind die Teile, die die Person als fehlend gesehen und bestätigt hat. Kam inzwischen
    ein Scan oder eine Rückgabe dazu, wird nichts gesperrt. Schon gesperrte Teile behalten ihre
    Sperre mit dem alten Grund; dass sie fehlen, steht im Protokoll.
    """
    require(actor, Right.MANAGE_STOCKTAKE)
    lock_running(stocktake)
    if not stocktake.scans.exists():
        raise StocktakeError("Es ist noch nichts gescannt. Ohne Scans gälte alles als vermisst.")
    # Erst sperren, dann rechnen: Danach kann niemand mehr eines dieser Teile ausgeben.
    list(Part.objects.select_for_update().filter(pk__in=missing).order_by("pk"))
    result = results.build(stocktake)
    rows = result.of(Group.MISSING)
    if {row.part.pk for row in rows} != set(missing):
        raise MissingChangedError(
            "Inzwischen hat sich geändert, was fehlt. Bitte die neue Liste ansehen und noch "
            "einmal abschließen."
        )
    text = lock_text(FixedReason.MISSING, f"bei der {stocktake} nicht gefunden")
    newly_locked = sorted(row.part.pk for row in rows if not row.locked)
    for part in Part.objects.filter(pk__in=newly_locked).order_by("pk"):
        record_event(part, EventKind.LOCKED, actor=actor, comment=text)
    content = report.snapshot(stocktake, result, newly_locked=newly_locked)
    end = StocktakeEnd.objects.create(
        stocktake=stocktake, kind=EndKind.CLOSED, comment=comment.strip(), actor=actor
    )
    return StocktakeReport.objects.create(stocktake=stocktake, content=content, at=end.at)


def lock_running(stocktake: Stocktake) -> None:
    """Sperrt die Inventur gegen Scans; weist ab, wenn sie schon beendet ist."""
    Stocktake.objects.select_for_update().get(pk=stocktake.pk)
    if StocktakeEnd.objects.filter(stocktake=stocktake).exists():
        raise StocktakeOverError(f"Die {stocktake} ist schon beendet.")
