"""PSA-Prüfung: Prüfungsrunden, Prüfergebnisse je Teil und Vorgänge der Runde.

Alle drei Tabellen werden nur angehängt (CLAUDE.md, Regel 3), auch in der Datenbank erzwungen.

- **Prüfungsrunde:** sammelt Prüfergebnisse eines Sachkundigen, die gemeinsam abgeschlossen und
  signiert werden (Parität 7).
- **Prüfergebnis:** je Teil Ergebnis, Kommentar und nächste Prüfung. Eine Korrektur ist ein
  neues Ergebnis mit Verweis auf das alte; jedes Ergebnis wird höchstens einmal korrigiert.
- **Vorgang der Runde:** abgeschlossen (Inhalt eingefroren, mit SHA-256 des Inhalts), signiert,
  abgebrochen oder als Altbestand übernommen. Der Zustand einer Runde ergibt sich daraus.

Erst mit der Signatur (oder der Übernahme aus dem Altsystem) wirken die Ergebnisse auf die
Teile: Freigabe, Sperre, Entsperrung, Aussonderung und „nächste Prüfung“. Bis dahin ändert eine
Runde nichts am Bestand.
"""

from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.append_only import AppendOnlyModel
from core.photo_files import PhotoErasure, PhotoFiles
from inventory.models import Part


class Outcome(models.TextChoices):
    PASSED = "passed", "in Ordnung"
    DEFECT = "defect", "Mangel, sperren"
    RETIRE = "retire", "aussondern"


# Ergebnisse, die einen Kommentar brauchen.
OUTCOMES_WITH_COMMENT = (Outcome.DEFECT, Outcome.RETIRE)


class RoundEventKind(models.TextChoices):
    CLOSED = "closed", "abgeschlossen"
    SIGNED = "signed", "signiert"
    CANCELLED = "cancelled", "abgebrochen"
    LEGACY = "legacy", "Altbestand übernommen"


# Vorgänge, mit denen die Ergebnisse einer Runde auf die Teile wirken.
EFFECTIVE_KINDS = (RoundEventKind.SIGNED, RoundEventKind.LEGACY)


class RoundState(models.TextChoices):
    """Abgeleiteter Zustand einer Runde."""

    OPEN = "open", "offen"
    CLOSED = "closed", "abgeschlossen, nicht signiert"
    SIGNED = "signed", "signiert"
    LEGACY = "legacy", "Altbestand übernommen"
    CANCELLED = "cancelled", "abgebrochen"


class InspectionRound(AppendOnlyModel):
    """Prüfungsrunde eines Sachkundigen. Ohne Konto nur bei Übernahme aus dem Altsystem."""

    inspector = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="inspection_rounds",
        null=True,
        blank=True,
        verbose_name="Sachkundige Person",
    )
    inspector_name = models.CharField(
        "Name der sachkundigen Person",
        max_length=200,
        blank=True,
        help_text="Nur bei Übernahme aus dem Altsystem, wo es kein Konto gibt.",
    )
    started_at = models.DateTimeField("begonnen am", default=timezone.now)
    legacy_report_id = models.PositiveIntegerField(
        "Prüfbericht im Altsystem", null=True, blank=True, unique=True
    )
    performed_at = models.DateTimeField(
        "geprüft am (laut Papierformular)",
        null=True,
        blank=True,
        help_text="Nur bei Nacherfassung aus dem Notbetrieb (#80); dann wirkt die Runde ab hier.",
    )

    class Meta:
        verbose_name = "Prüfungsrunde"
        verbose_name_plural = "Prüfungsrunden"
        ordering = ("started_at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(inspector__isnull=False) | Q(inspector_name__regex=r"\S"),
                name="inspections_round_inspector_known",
            ),
        )

    def __str__(self) -> str:
        return f"Prüfungsrunde #{self.pk} vom {timezone.localtime(self.started_at):%d.%m.%Y}"

    @property
    def inspector_display(self) -> str:
        if self.inspector is not None:
            return self.inspector.get_full_name() or self.inspector.get_username()
        return self.inspector_name

    def state(self) -> RoundState:
        kinds = set(self.events.values_list("kind", flat=True))
        for kind in (
            RoundEventKind.CANCELLED,
            RoundEventKind.SIGNED,
            RoundEventKind.LEGACY,
            RoundEventKind.CLOSED,
        ):
            if kind in kinds:
                return RoundState(kind.value)
        return RoundState.OPEN

    def current_results(self) -> "models.QuerySet[InspectionResult]":
        """Ergebnisse der Runde ohne die, die in derselben Runde korrigiert wurden."""
        return (
            self.results.exclude(correction__round=self)
            .select_related("part", "corrects")
            .order_by("part_id", "id")
        )


class InspectionResult(AppendOnlyModel):
    """Prüfergebnis für ein Teil in einer Runde. Korrekturen verweisen auf das alte Ergebnis."""

    round = models.ForeignKey(
        InspectionRound,
        on_delete=models.PROTECT,
        related_name="results",
        verbose_name="Prüfungsrunde",
    )
    part = models.ForeignKey(
        Part, on_delete=models.PROTECT, related_name="inspection_results", verbose_name="Teil"
    )
    outcome = models.CharField("Ergebnis", max_length=10, choices=Outcome.choices)
    comment = models.TextField("Kommentar", blank=True)
    next_due = models.DateField("nächste Prüfung", null=True, blank=True)
    corrects = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="correction",
        verbose_name="korrigiert",
    )
    recorded_at = models.DateTimeField("erfasst am", default=timezone.now)
    recorded_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="erfasst von",
    )

    class Meta:
        verbose_name = "Prüfergebnis"
        verbose_name_plural = "Prüfergebnisse"
        ordering = ("recorded_at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(outcome__in=Outcome.values),
                name="inspections_result_outcome_valid",
            ),
            models.CheckConstraint(
                condition=~Q(outcome__in=OUTCOMES_WITH_COMMENT) | Q(comment__regex=r"\S"),
                name="inspections_result_comment_required",
            ),
            models.CheckConstraint(
                condition=~Q(outcome=Outcome.PASSED) | Q(next_due__isnull=False),
                name="inspections_result_passed_needs_next_due",
            ),
            models.CheckConstraint(
                condition=~Q(outcome=Outcome.RETIRE) | Q(next_due__isnull=True),
                name="inspections_result_retire_without_next_due",
            ),
            models.CheckConstraint(
                condition=~Q(corrects=models.F("id")),
                name="inspections_result_not_self_correcting",
            ),
            models.UniqueConstraint(
                fields=["round", "part"],
                condition=Q(corrects__isnull=True),
                name="inspections_result_once_per_round",
            ),
        )

    def __str__(self) -> str:
        return f"{self.part}: {self.get_outcome_display()}"


class RoundEvent(AppendOnlyModel):
    """Vorgang einer Prüfungsrunde. Jede Art höchstens einmal je Runde."""

    round = models.ForeignKey(
        InspectionRound,
        on_delete=models.PROTECT,
        related_name="events",
        verbose_name="Prüfungsrunde",
    )
    kind = models.CharField("Vorgang", max_length=10, choices=RoundEventKind.choices)
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="durch",
    )
    content_sha256 = models.CharField(
        "SHA-256 des Inhalts",
        max_length=64,
        blank=True,
        help_text="Beim Abschluss: Prüfsumme des eingefrorenen Inhalts der Runde.",
    )
    comment = models.TextField("Kommentar", blank=True)

    class Meta:
        verbose_name = "Vorgang der Prüfungsrunde"
        verbose_name_plural = "Vorgänge der Prüfungsrunden"
        ordering = ("at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(kind__in=RoundEventKind.values),
                name="inspections_event_kind_valid",
            ),
            models.UniqueConstraint(
                fields=["round", "kind"], name="inspections_event_once_per_round"
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind=RoundEventKind.CLOSED) & Q(content_sha256__regex=r"^[0-9a-f]{64}$")
                )
                | (~Q(kind=RoundEventKind.CLOSED) & Q(content_sha256="")),
                name="inspections_event_hash_on_close",
            ),
            models.CheckConstraint(
                condition=~Q(kind=RoundEventKind.CANCELLED) | Q(comment__regex=r"\S"),
                name="inspections_event_cancel_comment_required",
            ),
        )

    def __str__(self) -> str:
        return f"{self.round}: {self.get_kind_display()}"


class RoundProtocol(AppendOnlyModel):
    """Prüfprotokoll einer abgeschlossenen Runde als PDF, so wie es signiert wird (#38).

    Entsteht beim Abschließen in derselben Transaktion und wird nur angehängt. Es enthält den
    Kettenkopf von diesem Moment (Nummer und Hash, #15); mit der Signatur bezeugt der
    Sachkundige so auch den Stand der Hash-Kette. Signiert werden muss genau diese Datei: Ein
    hochgeladenes signiertes PDF beginnt Byte für Byte mit ihr (Signatur als Nachtrag).
    """

    round = models.OneToOneField(
        InspectionRound,
        on_delete=models.PROTECT,
        related_name="protocol",
        verbose_name="Prüfungsrunde",
    )
    pdf = models.BinaryField("PDF")
    sha256 = models.CharField("SHA-256 des PDFs", max_length=64, unique=True)
    content_sha256 = models.CharField("SHA-256 des Inhalts der Runde", max_length=64)
    chain_seq = models.PositiveBigIntegerField("Kettenkopf: Nummer")
    chain_hash = models.CharField("Kettenkopf: Hash", max_length=64)
    created_at = models.DateTimeField("erzeugt am", default=timezone.now)

    class Meta:
        verbose_name = "Prüfprotokoll"
        verbose_name_plural = "Prüfprotokolle"
        constraints = (
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$")
                & Q(content_sha256__regex=r"^[0-9a-f]{64}$")
                & Q(chain_hash__regex=r"^[0-9a-f]{64}$"),
                name="inspections_protocol_sha256",
            ),
        )

    def __str__(self) -> str:
        return f"Prüfprotokoll {self.round}"


class SignedProtocol(AppendOnlyModel):
    """Vom Sachkundigen signiertes Prüfprotokoll mit Zeitstempel des Servers (#38 Schritt 2).

    `pdf` ist die hochgeladene Datei mit dem Dokument-Zeitstempel als Nachtrag. Sie beginnt
    Byte für Byte mit dem gespeicherten Protokoll (`RoundProtocol`). Geprüft wurde gegen den
    Stand beim Hochladen (`signed_at`): Zertifikat in der Liste und nicht widerrufen, Rolle und
    Sachkunde gültig (Felix, 21.10.2026).
    """

    round = models.OneToOneField(
        InspectionRound,
        on_delete=models.PROTECT,
        related_name="signed_protocol",
        verbose_name="Prüfungsrunde",
    )
    protocol = models.OneToOneField(
        RoundProtocol,
        on_delete=models.PROTECT,
        related_name="signed",
        verbose_name="Prüfprotokoll",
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
    signed_at = models.DateTimeField("hochgeladen und geprüft am")
    stamped_at = models.DateTimeField("Zeitstempel")

    class Meta:
        verbose_name = "signiertes Prüfprotokoll"
        verbose_name_plural = "signierte Prüfprotokolle"
        constraints = (
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$")
                & Q(uploaded_sha256__regex=r"^[0-9a-f]{64}$"),
                name="inspections_signed_sha256",
            ),
        )

    def __str__(self) -> str:
        return f"Signiertes Prüfprotokoll {self.round}"


class SignatureRejection(AppendOnlyModel):
    """Abgelehnter Versuch, ein signiertes Protokoll hochzuladen (Felix, 21.10.2026).

    Mit Grund und Prüfsumme der Datei, ohne die Datei selbst. So fällt auf, wenn jemand
    fremde oder veränderte PDFs versucht.
    """

    round = models.ForeignKey(
        InspectionRound,
        on_delete=models.PROTECT,
        related_name="signature_rejections",
        verbose_name="Prüfungsrunde",
    )
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="hochgeladen von",
    )
    reason = models.TextField("Grund")
    uploaded_sha256 = models.CharField("SHA-256 der Datei", max_length=64)

    class Meta:
        verbose_name = "abgelehnte Signatur"
        verbose_name_plural = "abgelehnte Signaturen"
        ordering = ("at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S") & Q(uploaded_sha256__regex=r"^[0-9a-f]{64}$"),
                name="inspections_rejection_reason_and_hash",
            ),
        )

    def __str__(self) -> str:
        return f"Abgelehnte Signatur {self.round} ({self.at:%d.%m.%Y %H:%M})"


class SkippedEffect(AppendOnlyModel):
    """Ergebnis, das beim Signieren nicht auf das Teil wirkte (#80, #165).

    Nacherfasste Runden (#80): Gab es am Teil nach dem Datum vom Papier schon Sperr- oder
    Prüfvorgänge, würde die Wirkung die Reihenfolge verfälschen.

    Reguläre Runden (#165, Felix, 20.12.2026): Eine Unterschrift stellt ein Teil nie lockerer als
    das, was seit der Erfassung geschah. Wurde das Teil danach gesperrt, wirkt „in Ordnung“
    nicht; wurde es ausgesondert, wirkt kein Ergebnis.

    Das Ergebnis bleibt im Protokoll, zählt aber nicht als letzte Prüfung. Prüfbericht und
    Zeitleiste kennzeichnen es; der Fall steht auf der Klärungsliste.
    """

    result = models.OneToOneField(
        InspectionResult,
        on_delete=models.PROTECT,
        related_name="skipped",
        verbose_name="Prüfergebnis",
    )
    reason = models.TextField("Grund")
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)

    class Meta:
        verbose_name = "nicht übernommenes Prüfergebnis"
        verbose_name_plural = "nicht übernommene Prüfergebnisse"
        ordering = ("at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="inspections_skipped_reason_required"
            ),
        )

    def __str__(self) -> str:
        return f"Nicht übernommen: {self.result}"


class RoundPart(models.Model):
    """Teil auf der Liste einer offenen Runde, noch ohne Ergebnis (Prüfmodus, Parität 7).

    Arbeitsliste, kein Protokoll: Sie darf sich ändern (ein falsch gescanntes Teil fliegt wieder
    raus). Was gilt, steht in den Ergebnissen; nur sie gehören zum Inhalt der Runde.
    """

    round = models.ForeignKey(
        InspectionRound,
        on_delete=models.CASCADE,
        related_name="collected",
        verbose_name="Prüfungsrunde",
    )
    part = models.ForeignKey(Part, on_delete=models.CASCADE, related_name="+", verbose_name="Teil")
    added_at = models.DateTimeField("hinzugefügt am", default=timezone.now)

    class Meta:
        verbose_name = "Teil in der Runde"
        verbose_name_plural = "Teile in der Runde"
        ordering = ("added_at", "id")
        constraints = (
            models.UniqueConstraint(fields=["round", "part"], name="inspections_collected_once"),
        )

    def __str__(self) -> str:
        return f"{self.part} in {self.round}"


# --- Befundfotos (#219) ---


class FindingPhotoFiles(PhotoFiles):
    """Befundfoto, ob schon festgehalten oder noch in der offenen Runde."""

    image = models.FileField("Foto", upload_to="befundfotos/")
    thumbnail = models.FileField("Vorschau", upload_to="befundfotos/")

    class Meta:
        abstract = True


class RoundPhoto(FindingPhotoFiles):
    """Foto zum Kommentar, solange die Runde offen ist; lässt sich noch entfernen.

    Hängt am Teil in der Runde, nicht am Ergebnis: Das Foto entsteht oft vor dem Speichern, und
    ein geändertes Ergebnis behält es. Beim Abschluss wird daraus ein `ResultPhoto`.
    """

    url_name = "inspections:round_photo"

    entry = models.ForeignKey(
        RoundPart, on_delete=models.PROTECT, related_name="photos", verbose_name="Teil in der Runde"
    )

    class Meta:
        verbose_name = "Foto der offenen Runde"
        verbose_name_plural = "Fotos der offenen Runden"
        ordering = ("id",)
        constraints = (
            models.UniqueConstraint(fields=["entry", "sha256"], name="inspections_roundphoto_once"),
        )

    def __str__(self) -> str:
        return f"Foto #{self.pk} zu {self.entry}"

    @property
    def remove_url(self) -> str:
        return reverse(f"{self.url_name}_remove", args=[self.entry.round_id, self.pk])


class ResultPhoto(FindingPhotoFiles, AppendOnlyModel):
    """Befundfoto eines Prüfergebnisses, festgehalten beim Abschluss der Runde.

    Die Prüfsummen stehen in der Hash-Kette, in der Prüfsumme der Runde (Format 3) und im
    signierten Protokoll. Die Bilddatei selbst liegt daneben, damit sie sich löschen lässt, wenn
    versehentlich eine Person zu sehen ist (`ResultPhotoErasure`).
    """

    url_name = "inspections:result_photo"
    label = "Befundfoto"

    result = models.ForeignKey(
        InspectionResult,
        on_delete=models.PROTECT,
        related_name="photos",
        verbose_name="Prüfergebnis",
    )

    class Meta:
        verbose_name = "Befundfoto"
        verbose_name_plural = "Befundfotos"
        ordering = ("id",)
        constraints = (
            models.UniqueConstraint(
                fields=["result", "sha256"], name="inspections_resultphoto_once"
            ),
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$")
                & Q(thumbnail_sha256__regex=r"^[0-9a-f]{64}$"),
                name="inspections_resultphoto_checksums",
            ),
        )

    def __str__(self) -> str:
        return f"Befundfoto #{self.pk}"


class ResultPhotoErasure(PhotoErasure):
    """Die Bilddatei eines Befundfotos wurde gelöscht; Eintrag und Prüfsumme bleiben (#219)."""

    photo = models.OneToOneField(
        ResultPhoto, on_delete=models.PROTECT, related_name="erasure", verbose_name="Befundfoto"
    )

    class Meta:
        verbose_name = "Löschung eines Befundfotos"
        verbose_name_plural = "Löschungen von Befundfotos"
        ordering = ("at", "id")
        constraints = (
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="inspections_photo_erasure_reason"
            ),
        )

    def __str__(self) -> str:
        return f"{self.photo} gelöscht am {timezone.localtime(self.at):%d.%m.%Y}"


# --- Prüfpunkte (#235) ---


class CheckPointList(AppendOnlyModel):
    """Eine Fassung der Prüfpunkte für eine Materialart oder ein Modell (#235).

    Nur angehängt: Jede Änderung ist eine neue Fassung, es gilt die mit der höchsten Nummer. Eine
    leere Liste heißt „keine Prüfpunkte“. Regeln und Rechte prüft `inspections.checkpoints`.

    Die Art ist das Kürzel aus der EI (`counter.kinds`). Modelle lassen sich löschen und
    zusammenführen (#224), diese Einträge nicht; deshalb steht hier nur die Nummer des Modells ohne
    Fremdschlüssel, und `label` hält den Namen von damals fest.
    """

    kind = models.CharField("Art-Kürzel", max_length=3, blank=True)
    model_id = models.PositiveBigIntegerField("Nummer des Modells", null=True, blank=True)
    label = models.CharField("Name der Art oder des Modells", max_length=401)
    number = models.PositiveIntegerField("Fassung")
    points = models.JSONField("Prüfpunkte", default=list, blank=True)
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
        verbose_name = "Fassung der Prüfpunkte"
        verbose_name_plural = "Fassungen der Prüfpunkte"
        ordering = ("-number", "-id")
        constraints = (
            models.CheckConstraint(
                condition=(Q(model_id__isnull=True) & ~Q(kind=""))
                | (Q(model_id__isnull=False) & Q(kind="")),
                name="inspections_checkpoints_kind_or_model",
            ),
            models.CheckConstraint(
                condition=Q(number__gte=1), name="inspections_checkpoints_number"
            ),
            models.UniqueConstraint(
                fields=["kind", "number"],
                condition=Q(model_id__isnull=True),
                name="inspections_checkpoints_kind_once",
            ),
            models.UniqueConstraint(
                fields=["model_id", "number"], name="inspections_checkpoints_model_once"
            ),
        )

    def __str__(self) -> str:
        return f"Prüfpunkte {self.label}, Fassung {self.number}"


class CheckState(models.TextChoices):
    OK = "ok", "in Ordnung"
    CONSPICUOUS = "conspicuous", "auffällig"
    NOT_APPLICABLE = "na", "nicht anwendbar"
    SKIPPED = "skipped", "nicht geprüft"


# Antworten, die einen Kommentar brauchen (Felix, 01.01.2027: auch Auslassen mit Begründung).
STATES_WITH_COMMENT = (CheckState.CONSPICUOUS, CheckState.SKIPPED)


class ResultCheck(AppendOnlyModel):
    """Antwort zu einem Prüfpunkt, festgehalten mit dem Prüfergebnis (#235).

    `text` ist der Wortlaut, wie er bei der Prüfung galt, `source` die Fassung, aus der er stammt.
    Die Antworten gehören zur Prüfsumme der Runde (Format 4) und stehen im signierten Protokoll.
    """

    result = models.ForeignKey(
        InspectionResult,
        on_delete=models.PROTECT,
        related_name="checks",
        verbose_name="Prüfergebnis",
    )
    source = models.ForeignKey(
        CheckPointList, on_delete=models.PROTECT, related_name="+", verbose_name="Fassung"
    )
    position = models.PositiveSmallIntegerField("Position")
    text = models.CharField("Prüfpunkt", max_length=200)
    state = models.CharField("Antwort", max_length=12, choices=CheckState.choices)
    comment = models.CharField("Kommentar", max_length=500, blank=True)

    class Meta:
        verbose_name = "Antwort zu einem Prüfpunkt"
        verbose_name_plural = "Antworten zu Prüfpunkten"
        ordering = ("result_id", "position")
        constraints = (
            models.UniqueConstraint(
                fields=["result", "position"], name="inspections_resultcheck_once"
            ),
            models.CheckConstraint(
                condition=Q(state__in=CheckState.values), name="inspections_resultcheck_state"
            ),
            models.CheckConstraint(
                condition=~Q(state__in=STATES_WITH_COMMENT) | Q(comment__regex=r"\S"),
                name="inspections_resultcheck_comment_required",
            ),
        )

    def __str__(self) -> str:
        return f"{self.text}: {self.get_state_display()}"


# Vorlauf der Sammelmail in Tagen: mindestens eine Woche, sonst liefe eine Prüfung zwischen zwei
# Mails ab, ohne dass sie vorher in einer stand.
MIN_LEAD_DAYS, DEFAULT_LEAD_DAYS, MAX_LEAD_DAYS = 7, 30, 365


class DueDigestSetting(AppendOnlyModel):
    """Sammelmail zu fälligen PSA-Prüfungen an Vereinsadressen (#244): Schalter, Empfänger, Vorlauf.

    Getrennt von den Sammelmails zu Ausleihen (#128) und Sperren (#141). Es gilt der jüngste
    Eintrag; ohne Eintrag ist sie aus. Jede Änderung bestätigt der Admin mit dem YubiKey.
    """

    enabled = models.BooleanField("Sammelmail an")
    recipients = models.JSONField("Empfänger", default=list, blank=True)
    lead_days = models.PositiveSmallIntegerField("Vorlauf in Tagen", default=DEFAULT_LEAD_DAYS)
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
        verbose_name = "Einstellung der Sammelmail zu Prüfungen"
        verbose_name_plural = "Einstellungen der Sammelmail zu Prüfungen"
        ordering = ("-at", "-id")
        constraints = (
            models.CheckConstraint(
                condition=Q(lead_days__gte=MIN_LEAD_DAYS, lead_days__lte=MAX_LEAD_DAYS),
                name="inspections_duedigest_lead_days",
            ),
        )

    def __str__(self) -> str:
        state = "an" if self.enabled else "aus"
        return f"Sammelmail zu Prüfungen {state} ({len(self.recipients)} Adressen)"


class DueDigestRun(AppendOnlyModel):
    """Eine erledigte Woche der Sammelmail zu fälligen Prüfungen (#244): nur Anzahlen.

    Auch eine Woche, in der nichts anstand, bekommt einen Eintrag (0 Teile, 0 Empfänger). Fehlt er,
    ist der Lauf am Montag ausgefallen oder gescheitert, und der nächste holt ihn nach.
    """

    week = models.DateField("Woche ab", unique=True)
    parts = models.PositiveIntegerField("Teile")
    recipients = models.PositiveSmallIntegerField("Empfänger")
    at = models.DateTimeField("Zeitpunkt", default=timezone.now)

    class Meta:
        verbose_name = "Woche der Sammelmail zu Prüfungen"
        verbose_name_plural = "Wochen der Sammelmail zu Prüfungen"
        ordering = ("-week",)

    def __str__(self) -> str:
        return f"Sammelmail zu Prüfungen, Woche ab {self.week:%d.%m.%Y}: {self.parts} Teile"
