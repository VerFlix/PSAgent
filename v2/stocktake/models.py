"""Inventur (#227): Beginn, Scans und Ende. Alles wird nur angehängt und steht in der Hash-Kette.

Ausnahme ist der Merkzettel für Etiketten (`LabelNote`), der nach dem Drucken verschwindet.

Was gefunden ist und was fehlt, steht in keiner Tabelle: `stocktake.results` rechnet es aus den
Scans und dem Stand der Teile aus. Ob eine Inventur noch läuft, sagt ihr Ende (`StocktakeEnd`);
beim Abschluss hält das Protokoll (`StocktakeReport`) das Ergebnis fest.
"""

from django.db import models
from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from core.append_only import AppendOnlyModel
from inventory.models import Component, Part


class Stocktake(AppendOnlyModel):
    """Eine Inventur über den ganzen Bestand oder über eine Art (Kürzel in der EI)."""

    # Kürzel und Name der Art zum Beginn: Die Liste der Arten lässt sich später ändern.
    kind_code = models.CharField("Art-Kürzel", max_length=10, blank=True)
    kind_label = models.CharField("Art", max_length=100, blank=True)
    started_at = models.DateTimeField("begonnen am", default=timezone.now)
    actor = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", verbose_name="begonnen von"
    )

    class Meta:
        verbose_name = "Inventur"
        verbose_name_plural = "Inventuren"
        ordering = ("-started_at", "-id")

    def __str__(self) -> str:
        return f"Inventur vom {timezone.localtime(self.started_at):%d.%m.%Y}"

    @property
    def scope(self) -> str:
        return f"nur {self.kind_label}" if self.kind_code else "ganzer Bestand"


class StocktakeScan(AppendOnlyModel):
    """Ein Etikett, das am Regal gescannt wurde; je Inventur zählt jede EI einmal.

    `client_id` vergibt das Handy. Schickt es einen Scan nach einem Verbindungsabbruch noch einmal,
    erkennt der Server ihn daran wieder.
    """

    stocktake = models.ForeignKey(
        Stocktake, on_delete=models.PROTECT, related_name="scans", verbose_name="Inventur"
    )
    client_id = models.UUIDField("Kennung des Scans", unique=True)
    ei = models.CharField("gescannte EI", max_length=100)
    ei_key = models.CharField("EI-Vergleichsschlüssel", max_length=100)
    component = models.ForeignKey(
        Component,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="Bauteil",
        help_text="Leer: Diese EI gab es beim Scannen nicht im System.",
    )
    scanned_at = models.DateTimeField("gescannt am (laut Gerät)")
    at = models.DateTimeField("eingegangen am", default=timezone.now)
    actor = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", verbose_name="gescannt von"
    )

    class Meta:
        verbose_name = "Scan einer Inventur"
        verbose_name_plural = "Scans einer Inventur"
        ordering = ("id",)
        constraints = (
            models.UniqueConstraint(fields=["stocktake", "ei_key"], name="stocktake_scan_ei_once"),
            models.CheckConstraint(
                condition=Q(ei_key__regex=r"\S"), name="stocktake_scan_ei_required"
            ),
        )

    def __str__(self) -> str:
        return f"Scan #{self.pk}: {self.ei}"


class LabelNote(models.Model):
    """Merkzettel: Dieses Teil braucht ein neues Etikett. Verschwindet nach dem Drucken."""

    part = models.OneToOneField(
        Part, on_delete=models.PROTECT, related_name="+", verbose_name="Teil"
    )
    at = models.DateTimeField("vorgemerkt am", default=timezone.now)
    actor = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", verbose_name="vorgemerkt von"
    )

    class Meta:
        verbose_name = "vorgemerktes Etikett"
        verbose_name_plural = "vorgemerkte Etiketten"
        ordering = ("id",)

    def __str__(self) -> str:
        return f"Etikett für {self.part}"


class EndKind(models.TextChoices):
    CLOSED = "closed", "abgeschlossen"
    CANCELLED = "cancelled", "abgebrochen"


class StocktakeEnd(AppendOnlyModel):
    """Das Ende einer Inventur; danach nimmt sie keinen Scan mehr an."""

    stocktake = models.OneToOneField(
        Stocktake, on_delete=models.PROTECT, related_name="end", verbose_name="Inventur"
    )
    kind = models.CharField("Ende", max_length=10, choices=EndKind.choices)
    comment = models.TextField("Kommentar", blank=True)
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)
    actor = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", verbose_name="durch"
    )

    class Meta:
        verbose_name = "Ende einer Inventur"
        verbose_name_plural = "Enden von Inventuren"
        ordering = ("at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(kind__in=EndKind.values), name="stocktake_end_kind_valid"
            ),
            models.CheckConstraint(
                condition=~Q(kind=EndKind.CANCELLED) | Q(comment__regex=r"\S"),
                name="stocktake_cancel_comment_required",
            ),
        )

    def __str__(self) -> str:
        return f"{self.stocktake} {self.get_kind_display()}"


class StocktakeReport(AppendOnlyModel):
    """Protokoll einer abgeschlossenen Inventur: das Ergebnis in dem Moment, nur angehängt.

    `content` schreibt `stocktake.report.snapshot`. Personen stehen darin nur mit ihrer Nummer, der
    Name kommt beim Anzeigen dazu; Entleiher und Kommentare stehen nicht darin.
    """

    stocktake = models.OneToOneField(
        Stocktake, on_delete=models.PROTECT, related_name="report", verbose_name="Inventur"
    )
    content = models.JSONField("Ergebnis")
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)

    class Meta:
        verbose_name = "Protokoll einer Inventur"
        verbose_name_plural = "Protokolle von Inventuren"
        ordering = ("at", "id")

    def __str__(self) -> str:
        return f"Protokoll: {self.stocktake}"
