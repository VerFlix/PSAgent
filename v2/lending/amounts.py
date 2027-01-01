"""Neuer Vorgang: Material nach Art, Größe und Anzahl wählen (#290).

Die Art erkennt PSAgent am Kürzel in der EI. Frei und passend ist ein Teil nach derselben Regel wie
an der Theke (`counter.stock`), nur für den gewählten Zeitraum. Eine Anzahl ist ein Wunsch: Sie
nimmt Teile in die Auswahl der Seite auf und bucht nichts.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from django import forms

from counter import kinds, stock
from counter.stock import Offer, Wish

MAX_AMOUNT = 99
WRONG_AMOUNT = f"Bitte eine ganze Zahl von 0 bis {MAX_AMOUNT} eingeben."


@dataclass(frozen=True)
class Choice:
    """Was die Wünsche ergeben: gewählte Teile (IDs), beides auch zum Vorlesen."""

    parts: frozenset[int]
    picked: list[str]
    missing: list[str]
    lacking: int  # wie viele Teile fehlen


def _describe(wish: Wish, amount: int) -> str:
    size = f" ({stock.wanted_label(wish.wanted)})" if wish.wanted is not None else ""
    return f"{amount} × {wish.kind.label}{size}"


class AmountsForm(forms.Form):
    """Ein Feld je Art, bei Arten „nach Größe“ je Größe; leer heißt „keins“."""

    def __init__(self, data: Mapping[str, Any] | None = None) -> None:
        super().__init__(data)
        self.kinds = kinds.all_kinds()
        self._cells: dict[str, tuple[kinds.Kind, str | None]] = {}
        for kind in self.kinds:
            for wanted in stock.WANTED if kind.sized else [None]:
                self._add(kind, wanted)

    def _add(self, kind: kinds.Kind, wanted: str | None) -> None:
        name, label = f"menge-{kind.code}", kind.label
        if wanted is not None:
            name = f"{name}-{wanted or 'ohne'}"
            label = f"{label} {stock.wanted_label(wanted)}"
        attrs = {
            "placeholder": "0",
            "inputmode": "numeric",
            "aria-label": label,
            "aria-describedby": f"id_{name}-frei",
        }
        self._cells[name] = (kind, wanted)
        self.fields[name] = forms.IntegerField(
            label=label,
            required=False,
            min_value=0,
            max_value=MAX_AMOUNT,
            widget=forms.NumberInput(attrs=attrs),
            error_messages=dict.fromkeys(("invalid", "min_value", "max_value"), WRONG_AMOUNT),
        )

    def entered(self) -> bool:
        """Ist etwas gewünscht? Auch eine falsche Eingabe zählt, sonst fiele sie nicht auf."""
        return not self.is_valid() or any(self.cleaned_data.values())

    def choose(self, free: Mapping[str, list[Offer]], taken: Collection[int]) -> Choice:
        """Die nächsten freien Teile zu den Wünschen, ohne `taken` (z. B. schon gewählte)."""
        wishes = [
            Wish(kind, wanted, amount)
            for name, (kind, wanted) in self._cells.items()
            if (amount := self.cleaned_data.get(name))
        ]
        found = list(zip(wishes, stock.pick(wishes, free, taken), strict=True))
        lacking = [(wish, wish.amount - len(offers)) for wish, offers in found]
        return Choice(
            parts=frozenset(offer.part.pk for _, offers in found for offer in offers),
            picked=[_describe(wish, len(offers)) for wish, offers in found if offers],
            missing=[_describe(wish, count) for wish, count in lacking if count],
            lacking=sum(count for _, count in lacking),
        )

    def fields_by_part(self, free: Mapping[str, list[Offer]]) -> dict[int, list[str]]:
        """Zu welchen Feldern ein freies Teil passt (Schlüssel: Teil-ID)."""
        found: dict[int, list[str]] = {}
        for name, (kind, wanted) in self._cells.items():
            for offer in stock.candidates(free.get(kind.code, ()), wanted, ()):
                found.setdefault(offer.part.pk, []).append(name)
        return found

    def rows(
        self, free: Mapping[str, list[Offer]], chosen: Collection[int]
    ) -> list[dict[str, Any]]:
        """Je Art mit Teilen im Bestand ihre Felder und wie viele Teile noch frei sind.

        Wie an der Theke zählen die gewählten (`chosen`) nicht mit.
        """
        rows = []
        for kind in self.kinds:
            if kind.code not in free:
                continue
            cells = [
                {
                    "field": self[name],
                    # Über dem schmalen Feld kurz („K1“), vorgelesen ausgeschrieben.
                    "short": kind.label if wanted is None else wanted or "ohne",
                    "free": len(stock.candidates(free[kind.code], wanted, chosen)),
                }
                for name, (of, wanted) in self._cells.items()
                if of == kind
            ]
            rows.append({"kind": kind, "cells": cells})
        return rows
