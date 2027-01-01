"""App-Konfiguration für die Inventur."""

from django.apps import AppConfig


class StocktakeConfig(AppConfig):
    """Bestand am Regal scannen und mit dem System abgleichen (#227)."""

    name = "stocktake"
    verbose_name = "Inventur"
