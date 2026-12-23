"""Prüfberichte aus dem Altsystem, wörtlich übernommen (Paritätszeile 9, #10).

Die Altberichte (`psa_pruefungsberichte`, `psa_pruefungsbericht_items`) werden Feld für Feld
als Text übernommen und nur angehängt. Sie haben keine Wirkung auf die Teile: Den Stand am
Stichtag (nächste Prüfung, Sperren, Aussonderung) übernimmt der Import getrennt. Die
Unterschrift des Altberichts bleibt die gezeichnete Strichliste und ist „Altbestand,
ungesichert“.

Dazu das Import-Siegel (#223): der Stand des ganzen Altbestands direkt nach dem Import
(`legacy.seal`), signiert und mit Zeitstempel.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.append_only import AppendOnlyModel
from inventory.models import Part


class LegacyReport(AppendOnlyModel):
    """Kopf eines Prüfberichts aus dem Altsystem."""

    legacy_id = models.PositiveIntegerField("Prüfbericht im Altsystem", unique=True)
    created_at_raw = models.TextField("erstellt am (wie im Altsystem)", blank=True)
    created_at = models.DateTimeField("erstellt am", null=True, blank=True)
    inspector_name = models.TextField("Name der sachkundigen Person", blank=True)
    confirmed = models.BooleanField("„Ich bin PSA-Sachkundig“ bestätigt", default=False)
    signature_data = models.TextField("Unterschrift (Strichliste, ungesichert)", blank=True)
    imported_at = models.DateTimeField("übernommen am", default=timezone.now)

    class Meta:
        verbose_name = "Prüfbericht aus dem Altsystem"
        verbose_name_plural = "Prüfberichte aus dem Altsystem"
        ordering = ("legacy_id",)

    def __str__(self) -> str:
        return f"Altbericht #{self.legacy_id}"


class LegacyReportItem(AppendOnlyModel):
    """Eintrag eines Altberichts; verweist auf das übernommene Teil, wenn es eines gibt."""

    report = models.ForeignKey(
        LegacyReport, on_delete=models.PROTECT, related_name="items", verbose_name="Altbericht"
    )
    legacy_id = models.PositiveIntegerField("Eintrag im Altsystem", unique=True)
    item_type = models.TextField("Art im Altsystem", blank=True)
    item_id = models.IntegerField("ID im Altsystem", null=True, blank=True)
    item_label = models.TextField("Beschriftung", blank=True)
    inspection_done = models.BooleanField("PSA-Prüfung durchgeführt", default=False)
    comment = models.TextField("Kommentar", blank=True)
    next_due_raw = models.TextField("nächste Prüfung (wie im Altsystem)", blank=True)
    action = models.TextField("Aktion", blank=True)
    part = models.ForeignKey(
        Part,
        on_delete=models.PROTECT,
        related_name="legacy_report_items",
        null=True,
        blank=True,
        verbose_name="Teil",
    )

    class Meta:
        verbose_name = "Eintrag eines Altberichts"
        verbose_name_plural = "Einträge von Altberichten"
        ordering = ("report", "legacy_id")

    def __str__(self) -> str:
        return f"{self.report}: {self.item_label}"


class ImportSeal(AppendOnlyModel):
    """Import-Siegel (#223): Stand des Altbestands direkt nach dem Import, unsigniert.

    Entsteht in derselben Transaktion wie der Import (`legacy.seal.create_seal`) und steht damit
    in der Hash-Kette. `content` sind die signierten Angaben (Quellen, Anzahlen, Prüfsummen je
    Tabelle), `snapshot` der Stand der änderbaren Zeilen; seine Prüfsummen stehen in `content`.
    Beides enthält keine Personendaten: Von Kontaktdaten bleibt nur ein gesalzener Prüfwert.
    """

    created_at = models.DateTimeField("Import am", default=timezone.now)
    content = models.JSONField("Angaben")
    content_sha256 = models.CharField("SHA-256 der Angaben", max_length=64)
    snapshot = models.JSONField("Stand der änderbaren Zeilen")
    pdf = models.BinaryField("PDF zum Signieren")
    sha256 = models.CharField("SHA-256 des PDFs", max_length=64, unique=True)
    chain_seq = models.PositiveBigIntegerField("Nummer des Kettenkopfs")
    chain_hash = models.CharField("Kettenkopf", max_length=64)

    class Meta:
        verbose_name = "Import-Siegel"
        verbose_name_plural = "Import-Siegel"
        constraints = (
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$")
                & Q(content_sha256__regex=r"^[0-9a-f]{64}$")
                & Q(chain_hash__regex=r"^[0-9a-f]{64}$"),
                name="legacy_seal_sha256",
            ),
        )

    def __str__(self) -> str:
        return f"Import-Siegel vom {timezone.localtime(self.created_at):%d.%m.%Y}"

    @property
    def is_complete(self) -> bool:
        """Abgeschlossen erst mit gültiger Signatur und Zeitstempel (`legacy.seal.sign_seal`)."""
        return SignedImportSeal.objects.filter(seal=self).exists()


class SignedImportSeal(AppendOnlyModel):
    """Signiertes Import-Siegel mit Zeitstempel des Servers; entsteht nur nach bestandener Prüfung.

    Wie `inspections.SignedProtocol`: `pdf` beginnt Byte für Byte mit `ImportSeal.pdf`.
    """

    seal = models.OneToOneField(
        ImportSeal, on_delete=models.PROTECT, related_name="signed", verbose_name="Import-Siegel"
    )
    pdf = models.BinaryField("signiertes PDF mit Zeitstempel")
    sha256 = models.CharField("SHA-256 des PDFs", max_length=64, unique=True)
    uploaded_sha256 = models.CharField("SHA-256 der hochgeladenen Datei", max_length=64)
    certificate = models.ForeignKey(
        "accounts.SigningCertificate",
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="Signaturzertifikat",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="signiert von",
    )
    signed_at = models.DateTimeField("hochgeladen und geprüft am")
    stamped_at = models.DateTimeField("Zeitstempel")

    class Meta:
        verbose_name = "signiertes Import-Siegel"
        verbose_name_plural = "signierte Import-Siegel"
        constraints = (
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$")
                & Q(uploaded_sha256__regex=r"^[0-9a-f]{64}$"),
                name="legacy_signed_seal_sha256",
            ),
        )

    def __str__(self) -> str:
        return f"Signiertes {self.seal}"


class SealRejection(AppendOnlyModel):
    """Abgelehnter Versuch, ein signiertes Import-Siegel hochzuladen: Grund und Prüfsumme."""

    seal = models.ForeignKey(
        ImportSeal, on_delete=models.PROTECT, related_name="rejections", verbose_name="Siegel"
    )
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="hochgeladen von",
    )
    reason = models.TextField("Grund")
    uploaded_sha256 = models.CharField("SHA-256 der Datei", max_length=64)

    class Meta:
        verbose_name = "abgelehntes Import-Siegel"
        verbose_name_plural = "abgelehnte Import-Siegel"
        ordering = ("at", "id")

    def __str__(self) -> str:
        return f"Abgelehnt am {timezone.localtime(self.at):%d.%m.%Y %H:%M}: {self.reason}"


class SealSalt(models.Model):
    """Zufallswert zum Prüfwert der Kontaktdaten eines Entleihers im Import-Siegel (#223).

    Wird mit den Kontaktdaten gelöscht (`privacy.services.erase_borrower`). Danach lässt sich
    aus dem Prüfwert, der im Siegel bleibt, kein Name mehr durch Ausprobieren gewinnen (#63).
    """

    borrower = models.OneToOneField(
        "lending.Borrower",
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="+",
        verbose_name="Entleiher",
    )
    salt = models.CharField("Salt", max_length=32)

    class Meta:
        verbose_name = "Zufallswert zum Import-Siegel"
        verbose_name_plural = "Zufallswerte zum Import-Siegel"

    def __str__(self) -> str:
        return f"Zufallswert zu Entleiher #{self.pk}"
