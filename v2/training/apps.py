"""App-Konfiguration der Übungsinstanz (#226)."""

from django.apps import AppConfig


class TrainingConfig(AppConfig):
    """Übungsinstanz mit erfundenen Daten: Merkmale, Zurücksetzen, Mailansicht, Aufgaben."""

    name = "training"
    verbose_name = "Übungsinstanz"
