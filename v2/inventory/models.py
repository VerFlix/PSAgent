"""Stammdaten: Teile, Bauteile, GAL-Dokumente und Vorgänge am Teil (Konzept, Abschnitt 4).

Ein Teil ist ein Produkt (genau ein Bauteil) oder ein System (beliebig viele Bauteile). Die EI
steht am Bauteil und ist über alle Bauteile eindeutig, ohne Groß-/Kleinschreibung und
Leerzeichen; das erzwingt ein Unique-Index auf einer berechneten Spalte.

Der Zustand eines Teils wird nicht überschrieben, sondern aus Vorgängen abgeleitet, die nur
angehängt werden: freigegeben, „keine PSA“ gesetzt/aufgehoben, gesperrt, entsperrt,
ausgesondert. Vorgänge aus einer PSA-Prüfung verweisen auf das Prüfergebnis. „Nächste
Prüfung“ ergibt sich aus der letzten signierten Prüfung (`inspections.services`).

Gleiche Bauteile verweisen auf ein gemeinsames Modell (`EquipmentModel`, #224).
"""

import re
from datetime import datetime
from typing import Any

from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from accounts.models import User
from core.append_only import AppendOnlyModel
from core.photo_files import PhotoErasure, PhotoFiles
from inventory.sizes import SIZE_CHOICES, SIZES


class RegexpReplace(models.Func):
    """PostgreSQL regexp_replace(text, pattern, replacement, flags)."""

    function = "REGEXP_REPLACE"
    output_field = models.CharField()


def normalize_ei(value: str) -> str:
    """Vergleichsschlüssel einer EI: ohne Leerzeichen, klein geschrieben.

    Entspricht der berechneten Spalte `Component.ei_key` in der Datenbank.
    """
    return re.sub(r"\s", "", value).lower()


ModelKey = tuple[str, str]


def clean_text(value: str) -> str:
    """Ohne Leerzeichen am Rand und ohne doppelte."""
    return " ".join(value.split())


def model_key(manufacturer: str, model_name: str) -> ModelKey | None:
    """Vergleichsschlüssel eines Modells, ohne Groß-/Kleinschreibung und überzählige Leerzeichen.

    None, wenn Hersteller oder Produktname fehlt: Dann gibt es kein Modell.
    """
    key = clean_text(manufacturer).casefold(), clean_text(model_name).casefold()
    return key if all(key) else None


class PartKind(models.TextChoices):
    PRODUCT = "product", "Produkt"
    SYSTEM = "system", "System"


class PartStatus(models.TextChoices):
    """Abgeleiteter Status, in der Reihenfolge seines Vorrangs."""

    RETIRED = "retired", "ausgesondert"
    LOCKED = "locked", "gesperrt"
    NEW = "new", "neu, nicht freigegeben"
    RELEASED = "released", "freigegeben"


class EventKind(models.TextChoices):
    RELEASED = "released", "freigegeben"
    NO_PPE_SET = "no_ppe_set", "„keine PSA“ gesetzt"
    NO_PPE_CLEARED = "no_ppe_cleared", "„keine PSA“ aufgehoben"
    LOCKED = "locked", "gesperrt"
    UNLOCKED = "unlocked", "entsperrt"
    RETIRED = "retired", "ausgesondert"


# Vorgänge, die einen Kommentar brauchen (Sperren, Entsperren, Aussondern).
EVENTS_WITH_COMMENT = (EventKind.LOCKED, EventKind.UNLOCKED, EventKind.RETIRED)


class Document(models.Model):
    """GAL des Herstellers: Datei (einmal gespeichert, per SHA-256 erkannt) oder Link."""

    title = models.CharField("Titel", max_length=200)
    file = models.FileField("Datei", upload_to="gal/", blank=True)
    sha256 = models.CharField("SHA-256 der Datei", max_length=64, blank=True)
    url = models.URLField("Link", max_length=500, blank=True)
    created_at = models.DateTimeField("angelegt am", default=timezone.now)
    created_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    class Meta:
        verbose_name = "Dokument (GAL)"
        verbose_name_plural = "Dokumente (GAL)"
        constraints = (
            models.CheckConstraint(
                condition=(~Q(file="") & Q(sha256__regex=r"^[0-9a-f]{64}$") & Q(url=""))
                | (Q(file="") & Q(sha256="") & ~Q(url="")),
                name="inventory_document_file_xor_url",
            ),
            models.UniqueConstraint(
                fields=["sha256"],
                condition=~Q(sha256=""),
                name="inventory_document_sha256_unique",
            ),
            models.CheckConstraint(
                condition=Q(url="") | Q(url__regex=r"^https?://"),
                name="inventory_document_url_http",
            ),
            models.CheckConstraint(
                condition=Q(file="") | Q(file__endswith=".pdf"),
                name="inventory_document_file_pdf",
            ),
        )

    def __str__(self) -> str:
        return self.title


class Part(models.Model):
    """Ein Teil: Produkt oder System. Wird nie gelöscht, sondern ausgesondert."""

    kind = models.CharField("Art", max_length=10, choices=PartKind.choices)
    name = models.CharField("Bezeichnung", max_length=200)
    documents = models.ManyToManyField(
        Document, blank=True, related_name="parts", verbose_name="GAL"
    )
    legacy_kind = models.CharField(
        "Art im Altsystem", max_length=10, blank=True, choices=PartKind.choices
    )
    legacy_id = models.PositiveIntegerField("ID im Altsystem", null=True, blank=True)
    created_at = models.DateTimeField("angelegt am", default=timezone.now)
    created_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    class Meta:
        verbose_name = "Teil"
        verbose_name_plural = "Teile"
        constraints = (
            models.CheckConstraint(
                condition=Q(kind__in=PartKind.values), name="inventory_part_kind_valid"
            ),
            models.CheckConstraint(
                condition=(Q(legacy_id__isnull=True) & Q(legacy_kind=""))
                | (Q(legacy_id__isnull=False) & Q(legacy_kind__in=PartKind.values)),
                name="inventory_part_legacy_complete",
            ),
            models.UniqueConstraint(
                fields=["legacy_kind", "legacy_id"],
                condition=Q(legacy_id__isnull=False),
                name="inventory_part_legacy_unique",
            ),
        )

    def __str__(self) -> str:
        return self.name

    def _events(self, at: datetime | None) -> list["PartEvent"]:
        events = self.events.all()
        if at is not None:
            events = events.filter(at__lte=at)
        return list(events)

    def is_retired(self, at: datetime | None = None) -> bool:
        return any(e.kind == EventKind.RETIRED for e in self._events(at))

    def is_locked(self, at: datetime | None = None) -> bool:
        """Gesperrt, wenn der letzte Sperr-/Entsperr-Vorgang eine Sperre war."""
        relevant = [e for e in self._events(at) if e.kind in (EventKind.LOCKED, EventKind.UNLOCKED)]
        return bool(relevant) and relevant[-1].kind == EventKind.LOCKED

    def current_lock(self) -> "PartEvent | None":
        """Die Sperre, die jetzt gilt, mit Zeitpunkt und Grund; None, wenn nicht gesperrt."""
        relevant = [
            e for e in self._events(None) if e.kind in (EventKind.LOCKED, EventKind.UNLOCKED)
        ]
        return relevant[-1] if relevant and relevant[-1].kind == EventKind.LOCKED else None

    def is_released(self, at: datetime | None = None) -> bool:
        """Freigegeben durch die erste bestandene Prüfung oder durch „keine PSA“."""
        return any(e.kind in (EventKind.RELEASED, EventKind.NO_PPE_SET) for e in self._events(at))

    def has_no_ppe(self, at: datetime | None = None) -> bool:
        relevant = [
            e
            for e in self._events(at)
            if e.kind in (EventKind.NO_PPE_SET, EventKind.NO_PPE_CLEARED)
        ]
        return bool(relevant) and relevant[-1].kind == EventKind.NO_PPE_SET

    def status(self, at: datetime | None = None) -> PartStatus:
        """Status zum Zeitpunkt `at` (Standard: jetzt): ausgesondert > gesperrt > neu > frei."""
        if self.is_retired(at):
            return PartStatus.RETIRED
        if self.is_locked(at):
            return PartStatus.LOCKED
        if not self.is_released(at):
            return PartStatus.NEW
        return PartStatus.RELEASED


class EquipmentModel(models.Model):
    """Modell im Katalog (#224): Hersteller, Produktname, Norm und GAL, einmal beschrieben.

    Jedes Bauteil mit Hersteller und Produktname gehört zu genau einem Modell; die Zuordnung
    setzen die Dienste in `inventory.services`. Die Angaben stehen zusätzlich am Bauteil und die GAL
    am Teil: Was dort steht, ist festgehalten (`ComponentRecord`, `PartRecord`) und gilt für
    Protokolle und Prüfwerkzeug. Änderungen am Modell übernimmt `inventory.catalog` ins Teil.
    """

    manufacturer = models.CharField("Hersteller", max_length=200)
    model_name = models.CharField("Produktname", max_length=200)
    standard = models.CharField("gem. EN", max_length=100, blank=True)
    manufacturer_key = models.CharField(
        "Hersteller (Vergleichsschlüssel)", max_length=600, editable=False
    )
    model_key = models.CharField(
        "Produktname (Vergleichsschlüssel)", max_length=600, editable=False
    )
    documents = models.ManyToManyField(
        Document, blank=True, related_name="equipment_models", verbose_name="GAL"
    )
    created_at = models.DateTimeField("angelegt am", default=timezone.now)
    created_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    class Meta:
        verbose_name = "Modell"
        verbose_name_plural = "Modelle"
        ordering = ("manufacturer_key", "model_key")
        constraints = (
            models.UniqueConstraint(
                fields=["manufacturer_key", "model_key"], name="inventory_model_unique"
            ),
            models.CheckConstraint(
                condition=~Q(manufacturer_key="") & ~Q(model_key=""),
                name="inventory_model_named",
            ),
        )

    def __str__(self) -> str:
        return f"{self.manufacturer} {self.model_name}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Schreibweise ohne überzählige Leerzeichen; die Schlüssel folgen immer dem Text."""
        self.manufacturer = clean_text(self.manufacturer)
        self.model_name = clean_text(self.model_name)
        self.standard = clean_text(self.standard)
        key = model_key(self.manufacturer, self.model_name)
        self.manufacturer_key, self.model_key = key or ("", "")
        super().save(*args, **kwargs)

    @property
    def key(self) -> ModelKey:
        return self.manufacturer_key, self.model_key


class Component(models.Model):
    """Bauteil mit den 9 Feldern des Altsystems. Ein Produkt hat genau eines."""

    part = models.ForeignKey(
        Part, on_delete=models.PROTECT, related_name="components", verbose_name="Teil"
    )
    position = models.PositiveSmallIntegerField("Position")
    equipment_model = models.ForeignKey(
        EquipmentModel,
        on_delete=models.PROTECT,
        related_name="components",
        null=True,
        blank=True,
        editable=False,
        verbose_name="Modell",
    )
    designation = models.CharField("Produktbezeichnung", max_length=200, blank=True)
    standard = models.CharField("gem. EN", max_length=100, blank=True)
    model_name = models.CharField("Produktname", max_length=200, blank=True)
    manufacturer = models.CharField("Hersteller", max_length=200, blank=True)
    year_of_manufacture = models.PositiveSmallIntegerField(
        "Herstellungsjahr", null=True, blank=True
    )
    purchase_date = models.DateField("Kaufdatum", null=True, blank=True)
    first_use_date = models.DateField("Datum 1. Einsatz", null=True, blank=True)
    ei = models.CharField("Einzelidentifikation (EI)", max_length=100)
    serial_number = models.CharField("Seriennummer", max_length=100, blank=True)
    size = models.CharField(
        "Größe",
        max_length=10,
        blank=True,
        choices=SIZE_CHOICES,
        help_text="Z. B. bei Gurten; Bereiche für verstellbare Gurte. Leer: ohne Angabe.",
    )
    ei_key = models.GeneratedField(
        expression=Lower(
            RegexpReplace(F("ei"), models.Value(r"\s"), models.Value(""), models.Value("g"))
        ),
        output_field=models.CharField(max_length=100),
        db_persist=True,
        verbose_name="EI-Vergleichsschlüssel",
    )

    class Meta:
        verbose_name = "Bauteil"
        verbose_name_plural = "Bauteile"
        ordering = ("part", "position")
        constraints = (
            models.UniqueConstraint(fields=["ei_key"], name="inventory_component_ei_unique"),
            models.CheckConstraint(
                condition=Q(ei__regex=r"\S"), name="inventory_component_ei_required"
            ),
            models.UniqueConstraint(
                fields=["part", "position"], name="inventory_component_position_unique"
            ),
            models.CheckConstraint(
                condition=Q(position__gte=1), name="inventory_component_position_positive"
            ),
            models.CheckConstraint(
                condition=Q(year_of_manufacture__isnull=True)
                | Q(year_of_manufacture__gte=1900, year_of_manufacture__lte=2200),
                name="inventory_component_year_plausible",
            ),
            models.CheckConstraint(
                condition=Q(size__in=["", *SIZES]), name="inventory_component_size_valid"
            ),
        )

    def __str__(self) -> str:
        return f"{self.ei} ({self.designation or self.model_name or 'Bauteil'})"


class Photo(models.Model):
    """Foto der Ausrüstung: für ein Modell (#224) oder für ein Teil (#216).

    Hilft beim Erkennen, ist aber kein Nachweis: Fotos dürfen ersetzt und gelöscht werden. Ein
    neues Foto ist immer eine neue Zeile, damit seine Adresse wechselt und kein Gerät das alte
    aus dem Zwischenspeicher zeigt. Speichern, Löschen und welches Foto gilt: `inventory.photos`.
    """

    part = models.OneToOneField(
        Part,
        on_delete=models.PROTECT,
        related_name="own_photo",
        null=True,
        blank=True,
        verbose_name="Teil (eigenes Foto)",
    )
    equipment_model = models.OneToOneField(
        EquipmentModel,
        on_delete=models.PROTECT,
        related_name="photo",
        null=True,
        blank=True,
        verbose_name="Modell (Modellfoto)",
    )
    image = models.FileField("Foto", upload_to="fotos/")
    thumbnail = models.FileField("Vorschau", upload_to="fotos/")
    created_at = models.DateTimeField("angelegt am", default=timezone.now)
    created_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    class Meta:
        verbose_name = "Foto"
        verbose_name_plural = "Fotos"
        constraints = (
            models.CheckConstraint(
                condition=Q(part__isnull=False, equipment_model__isnull=True)
                | Q(part__isnull=True, equipment_model__isnull=False),
                name="inventory_photo_part_or_model",
            ),
            models.CheckConstraint(
                condition=Q(image__endswith=".jpg") & Q(thumbnail__endswith=".jpg"),
                name="inventory_photo_jpeg",
            ),
        )

    def __str__(self) -> str:
        return f"Foto #{self.pk}"


class RecordKind(models.TextChoices):
    CREATED = "created", "angelegt"
    CHANGED = "changed", "geändert"


class ComponentRecord(AppendOnlyModel):
    """Festgehaltener Stand eines Bauteils nach dem Anlegen und nach jeder Änderung (#20).

    Nur anhängen, Teil der Hash-Kette. `values` hält alle Felder als Text
    (`inventory.services.component_values`), `changed` nennt die geänderten Felder. Passt ein
    Bauteil nicht zu seinem letzten Stand, wurde es an der App vorbei geändert
    (`inventory.services.component_problems`, Prüfwerkzeug). Bauteile beschreiben nur
    Ausrüstung; Personendaten stehen hier nicht.
    """

    component = models.ForeignKey(
        Component, on_delete=models.PROTECT, related_name="records", verbose_name="Bauteil"
    )
    kind = models.CharField("Art", max_length=10, choices=RecordKind.choices)
    changed = models.JSONField("geänderte Felder", default=list, blank=True)
    values = models.JSONField("Stand")
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="durch",
    )

    class Meta:
        verbose_name = "festgehaltener Stand eines Bauteils"
        verbose_name_plural = "festgehaltene Stände der Bauteile"
        ordering = ("at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(kind__in=RecordKind.values), name="inventory_record_kind_valid"
            ),
        )

    def __str__(self) -> str:
        return f"{self.get_kind_display()}: Bauteil #{self.component_id} ({self.at:%d.%m.%Y %H:%M})"


class PartRecord(AppendOnlyModel):
    """Festgehaltener Stand eines Teils nach dem Anlegen und nach jeder Änderung (#223).

    Wie `ComponentRecord`, aber für das Teil selbst: Bezeichnung und GAL. Nur anhängen, Teil der
    Hash-Kette. Eine GAL steht in `values` mit der Prüfsumme der Datei bzw. der Adresse des Links
    (`inventory.services.part_values`); so fällt auch auf, wenn jemand die GAL selbst austauscht.
    Passt ein Teil nicht zu seinem letzten Stand, wurde es an der App vorbei geändert
    (`inventory.services.part_problems`, Prüfwerkzeug).
    """

    part = models.ForeignKey(
        Part, on_delete=models.PROTECT, related_name="records", verbose_name="Teil"
    )
    kind = models.CharField("Art", max_length=10, choices=RecordKind.choices)
    changed = models.JSONField("geänderte Felder", default=list, blank=True)
    values = models.JSONField("Stand")
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="durch",
    )

    class Meta:
        verbose_name = "festgehaltener Stand eines Teils"
        verbose_name_plural = "festgehaltene Stände der Teile"
        ordering = ("at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(kind__in=RecordKind.values), name="inventory_part_record_kind_valid"
            ),
        )

    def __str__(self) -> str:
        return f"{self.get_kind_display()}: Teil #{self.part_id}"


class PartEvent(AppendOnlyModel):
    """Vorgang am Teil. Wird nur angehängt; daraus ergibt sich der Status."""

    part = models.ForeignKey(
        Part, on_delete=models.PROTECT, related_name="events", verbose_name="Teil"
    )
    kind = models.CharField("Vorgang", max_length=20, choices=EventKind.choices)
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="durch",
    )
    comment = models.TextField("Kommentar", blank=True)
    inspection_result = models.ForeignKey(
        "inspections.InspectionResult",
        on_delete=models.PROTECT,
        related_name="part_events",
        null=True,
        blank=True,
        verbose_name="aus Prüfergebnis",
    )

    class Meta:
        verbose_name = "Vorgang am Teil"
        verbose_name_plural = "Vorgänge an Teilen"
        ordering = ("at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(kind__in=EventKind.values), name="inventory_event_kind_valid"
            ),
            models.CheckConstraint(
                condition=~Q(kind__in=EVENTS_WITH_COMMENT) | Q(comment__regex=r"\S"),
                name="inventory_event_comment_required",
            ),
            models.UniqueConstraint(
                fields=["part"],
                condition=Q(kind=EventKind.RELEASED),
                name="inventory_event_released_once",
            ),
            models.UniqueConstraint(
                fields=["part"],
                condition=Q(kind=EventKind.RETIRED),
                name="inventory_event_retired_once",
            ),
        )

    def __str__(self) -> str:
        return f"{self.get_kind_display()}: {self.part} ({self.at:%d.%m.%Y %H:%M})"


class DamagePhotoFiles(PhotoFiles):
    """Foto vom Schaden (#220), ob schon an einer Sperre oder noch nicht abgeschickt."""

    image = models.FileField("Foto", upload_to="schadensfotos/")
    thumbnail = models.FileField("Vorschau", upload_to="schadensfotos/")

    class Meta:
        abstract = True


class DamagePhotoDraft(DamagePhotoFiles):
    """Schon hochgeladenes Foto, solange die Sperre noch nicht abgeschickt ist.

    Gehört der Person, die es aufgenommen hat, und dem Teil; lässt sich noch entfernen. Mit der
    Sperre wird daraus ein `DamagePhoto`. Liegengebliebene löscht `inventory.damage_photos`.
    """

    url_name = "inventory:damage_draft"

    part = models.ForeignKey(
        Part, on_delete=models.PROTECT, related_name="damage_drafts", verbose_name="Teil"
    )
    user = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", verbose_name="aufgenommen von"
    )

    class Meta:
        verbose_name = "noch nicht abgeschicktes Schadensfoto"
        verbose_name_plural = "noch nicht abgeschickte Schadensfotos"
        ordering = ("id",)
        constraints = (
            models.UniqueConstraint(
                fields=["part", "user", "sha256"], name="inventory_damagedraft_once"
            ),
        )

    def __str__(self) -> str:
        return f"Schadensfoto zu {self.part}, noch nicht abgeschickt"


class DamagePhoto(DamagePhotoFiles, AppendOnlyModel):
    """Foto vom Schaden zu einer Sperre (#220). Wird nur angehängt; steht in der Hash-Kette.

    Die Bilddatei liegt daneben, damit sie sich löschen lässt, wenn versehentlich eine Person zu
    sehen ist (`DamagePhotoErasure`).
    """

    url_name = "inventory:damage_photo"
    label = "Schadensfoto"

    event = models.ForeignKey(
        PartEvent, on_delete=models.PROTECT, related_name="photos", verbose_name="Sperre"
    )
    actor = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", verbose_name="aufgenommen von"
    )

    class Meta:
        verbose_name = "Schadensfoto"
        verbose_name_plural = "Schadensfotos"
        ordering = ("id",)
        constraints = (
            models.UniqueConstraint(fields=["event", "sha256"], name="inventory_damagephoto_once"),
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$")
                & Q(thumbnail_sha256__regex=r"^[0-9a-f]{64}$"),
                name="inventory_damagephoto_checksums",
            ),
        )

    def __str__(self) -> str:
        return f"Schadensfoto #{self.pk}"


class DamagePhotoErasure(PhotoErasure):
    """Die Bilddatei eines Schadensfotos wurde gelöscht; Eintrag und Prüfsumme bleiben (#220)."""

    photo = models.OneToOneField(
        DamagePhoto, on_delete=models.PROTECT, related_name="erasure", verbose_name="Schadensfoto"
    )

    class Meta:
        verbose_name = "Löschung eines Schadensfotos"
        verbose_name_plural = "Löschungen von Schadensfotos"
        ordering = ("at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="inventory_damage_erasure_reason"
            ),
        )

    def __str__(self) -> str:
        return f"{self.photo} gelöscht am {timezone.localtime(self.at):%d.%m.%Y}"


class LockDigestSetting(AppendOnlyModel):
    """Sammelmail zu neuen Sperren an Vereinsadressen (#141): Schalter und Empfänger.

    Getrennt von der Sammelmail zu überfälligen Ausleihen (#128), denn sie geht an andere
    Postfächer (z. B. das der PSA-Sachkundigen). Es gilt der jüngste Eintrag; ohne Eintrag ist sie
    aus. Jede Änderung bestätigt der Admin mit dem YubiKey.
    """

    enabled = models.BooleanField("Sammelmail an")
    recipients = models.JSONField("Empfänger", default=list, blank=True)
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="durch",
    )

    class Meta:
        verbose_name = "Einstellung der Sammelmail zu Sperren"
        verbose_name_plural = "Einstellungen der Sammelmail zu Sperren"
        ordering = ("-at", "-id")

    def __str__(self) -> str:
        state = "an" if self.enabled else "aus"
        return f"Sammelmail zu Sperren {state} ({len(self.recipients)} Adressen)"


class UnsureMailSetting(AppendOnlyModel):
    """Sofort-Mail bei „Unsicher“ (#234): nur der Schalter; Empfänger wie `LockDigestSetting`.

    Eine eigene Tabelle, damit das Umschalten den Stand der Sammelmail nicht berührt. Es gilt der
    jüngste Eintrag; ohne Eintrag ist sie aus.
    """

    enabled = models.BooleanField("Sofort-Mail an")
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="durch",
    )

    class Meta:
        verbose_name = "Einstellung der Sofort-Mail bei „Unsicher“"
        verbose_name_plural = "Einstellungen der Sofort-Mail bei „Unsicher“"
        ordering = ("-at", "-id")

    def __str__(self) -> str:
        return f"Sofort-Mail bei „Unsicher“ {'an' if self.enabled else 'aus'}"


class LockDigestRun(AppendOnlyModel):
    """Eine gesendete Sammelmail zu neuen Sperren (#141): Tag, Anzahlen und letzte Sperre.

    `last_event` ist die jüngste Sperre in der Mail; die nächste nennt nur spätere Vorgänge. Kein
    Inhalt, keine Adresse.
    """

    day = models.DateField("Stichtag", unique=True)
    last_event = models.ForeignKey(
        PartEvent, on_delete=models.PROTECT, related_name="+", verbose_name="letzte Sperre"
    )
    locks = models.PositiveIntegerField("Sperren")
    recipients = models.PositiveSmallIntegerField("Empfänger")
    sent_at = models.DateTimeField("gesendet am", default=timezone.now)

    class Meta:
        verbose_name = "Gesendete Sammelmail zu Sperren"
        verbose_name_plural = "Gesendete Sammelmails zu Sperren"
        ordering = ("-day",)

    def __str__(self) -> str:
        return f"Sammelmail zu Sperren {self.day:%d.%m.%Y}: {self.locks} Sperren"
