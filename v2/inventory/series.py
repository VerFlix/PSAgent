"""Serienanlage (#224, Punkt 3): gleiche Teile eines Modells in einem Schritt anlegen.

Jedes Teil der Serie entsteht wie ein einzeln angelegtes Produkt (`create_product`): „neu, nicht
freigegeben“, mit eigenem Stand in der Hash-Kette und der GAL des Modells. Es entstehen alle Teile
oder keines.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from django.db import IntegrityError, transaction

from accounts.models import User
from accounts.rights import Right, require
from inventory.models import EquipmentModel, Part, normalize_ei
from inventory.services import InventoryError, create_product

MAX_SERIES = 50


def create_series(
    model: EquipmentModel,
    shared: Mapping[str, Any],
    rows: Sequence[Mapping[str, str]],
    *,
    actor: User | None,
) -> list[Part]:
    """Legt je Zeile (EI, Seriennummer, Größe) ein Produkt mit den gemeinsamen Angaben an.

    Hersteller und Produktname kommen vom Modell; ohne eigene Größe gilt die gemeinsame.
    """
    require(actor, Right.MANAGE_PARTS)
    if not rows:
        raise InventoryError("Bitte mindestens eine EI eintragen.")
    if len(rows) > MAX_SERIES:
        raise InventoryError(f"Höchstens {MAX_SERIES} Teile in einer Serie.")
    try:
        with transaction.atomic():
            # Die Sperre hält ein gleichzeitiges Umbenennen oder Zusammenführen auf.
            locked = EquipmentModel.objects.select_for_update().filter(pk=model.pk).first()
            if locked is None:
                raise InventoryError("Das Modell gibt es nicht mehr. Bitte neu wählen.")
            same = {"manufacturer": locked.manufacturer, "model_name": locked.model_name}
            return [
                create_product(
                    {**shared, **row, **same, "size": row["size"] or shared["size"]}, actor=actor
                )
                for row in rows
            ]
    except IntegrityError as error:
        # Gleichzeitig vergeben: der Datenbank-Index ist die letzte Sicherung.
        raise InventoryError("Eine EI ist schon vergeben. Es wurde kein Teil angelegt.") from error


def repeated_serials(rows: Sequence[Mapping[str, str]]) -> list[tuple[str, list[str]]]:
    """Seriennummern, die in der Serie mehrfach vorkommen, mit den EIs, z. B. doppelt gescannt."""
    found: dict[str, tuple[str, list[str]]] = {}
    for row in rows:
        if key := normalize_ei(row["serial_number"]):
            found.setdefault(key, (row["serial_number"], []))[1].append(row["ei"])
    return [(serial, eis) for serial, eis in found.values() if len(eis) > 1]
