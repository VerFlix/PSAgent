"""Kontextprozessor: Band und Farben der Übungsinstanz auf jeder Seite (#226)."""

from django.http import HttpRequest

from training import state


def training(request: HttpRequest) -> dict[str, str]:
    return {"training_band": state.BAND if state.enabled() else ""}
