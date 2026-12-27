"""Gemeinsame Formularfelder für alle Apps."""

from typing import Any

from django import forms


class IsoDateInput(forms.DateInput):
    """Datumsfeld des Browsers (`<input type="date">`) mit dem Wert als JJJJ-MM-TT.

    Django schreibt ein vorhandenes Datum sonst in deutscher Schreibweise. Der Browser verwirft
    sie und zeigt das Feld leer; beim Absenden ginge der gespeicherte Wert verloren. Angezeigt
    wird das Datum trotzdem so, wie es im Browser eingestellt ist.
    """

    input_type = "date"

    def __init__(self, attrs: dict[str, Any] | None = None) -> None:
        super().__init__(attrs=attrs, format="%Y-%m-%d")
