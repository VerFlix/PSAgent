"""Fotos als Nachweis: Dateien ablegen, prüfen, löschen (#219 Befundfotos, #220 Schadensfotos).

- `PhotoFiles` und `PhotoErasure` sind die gemeinsamen Spalten; die Modelle dazu stehen in
  `inspections.models` und `inventory.models`.
- `file_state` vergleicht die Dateien mit ihren Prüfsummen (Prüfknopf, `kette_pruefen`).
- `erase` löscht die Dateien und hält das mit Grund fest; Eintrag und Prüfsummen bleiben.

Fachregeln und Rechte prüfen die Dienste der Apps; hier geht es nur um Dateien und Zeilen.
Dateien verschwinden erst nach dem Commit, damit ein Abbruch nichts verliert. Prüfsummen:
SHA-256 aus `hashlib`, keine eigene Kryptografie (CLAUDE.md, Regel 6).
"""

import hashlib
import uuid
from collections.abc import Iterable
from typing import Any, ClassVar

from django.conf import settings
from django.core.exceptions import SuspiciousOperation
from django.core.files.base import ContentFile
from django.db import models, transaction
from django.db.models.fields.files import FieldFile
from django.urls import reverse
from django.utils import timezone

from core.append_only import AppendOnlyModel
from core.images import PreparedPhoto

# So viele Fotos passen zu einem Prüfergebnis oder einer Sperre.
MAX_PHOTOS = 5


class PhotoFiles(models.Model):
    """Ein Foto in zwei Fassungen, aufbereitet von `core.images`, mit Prüfsummen der Dateien."""

    image = models.FileField("Foto")
    thumbnail = models.FileField("Vorschau")
    sha256 = models.CharField("SHA-256 des Fotos", max_length=64)
    thumbnail_sha256 = models.CharField("SHA-256 der Vorschau", max_length=64)
    uploaded_at = models.DateTimeField("hochgeladen am", default=timezone.now)

    # Name der Seite des Fotos; `…_small`, `…_large` und `…_remove` sind die Adressen dazu.
    url_name: ClassVar[str]

    class Meta:
        abstract = True

    @property
    def page_url(self) -> str:
        return reverse(self.url_name, args=[self.pk])

    @property
    def small_url(self) -> str:
        return reverse(f"{self.url_name}_small", args=[self.pk])

    @property
    def large_url(self) -> str:
        return reverse(f"{self.url_name}_large", args=[self.pk])

    @property
    def remove_url(self) -> str:
        return reverse(f"{self.url_name}_remove", args=[self.pk])


class FileState(models.TextChoices):
    """Zustand der Bilddateien, gemessen an den Prüfsummen."""

    INTACT = "intact", "unverändert"
    CHANGED = "changed", "verändert"
    MISSING = "missing", "fehlt"


class PhotoErasure(AppendOnlyModel):
    """Eine Bilddatei wurde gelöscht; `photo` (mit `related_name="erasure"`) ergänzt das Modell."""

    reason = models.TextField("Grund")
    # Traf die Löschung eine ausgetauschte Datei? Dann bleibt das ein Befund.
    found = models.CharField("Datei vor der Löschung", max_length=10, choices=FileState.choices)
    at = models.DateTimeField("gelöscht am", default=timezone.now)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="durch",
    )

    class Meta:
        abstract = True


# --- Dateien ---


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _files(photo: PhotoFiles) -> list[FieldFile]:
    return [photo.image, photo.thumbnail]


def _delete_files(files: Iterable[FieldFile]) -> None:
    for file in files:
        if file.name:
            file.storage.delete(file.name)


def save_new[P: PhotoFiles](photo: P, prepared: PreparedPhoto) -> P:
    """Speichert eine neue Zeile und ihre Dateien unter einem zufälligen Namen."""
    photo.sha256 = sha256(prepared.large)
    photo.thumbnail_sha256 = sha256(prepared.small)
    name = uuid.uuid4().hex
    try:
        photo.image.save(f"{name}.jpg", ContentFile(prepared.large), save=False)
        photo.thumbnail.save(f"{name}-klein.jpg", ContentFile(prepared.small), save=False)
        photo.save()
    except BaseException:
        _delete_files(_files(photo))
        raise
    return photo


def discard(photos: Iterable[PhotoFiles]) -> int:
    """Entfernt noch nicht festgehaltene Fotos samt Dateien; gibt ihre Zahl zurück."""
    count = 0
    for photo in photos:
        files = _files(photo)
        deleted, _ = photo.delete()
        if deleted:  # sonst hat ein anderer Vorgang das Foto inzwischen festgehalten
            _delete_after_commit(files)
            count += 1
    return count


def frozen_values(photo: PhotoFiles) -> dict[str, Any]:
    """Die Spalten für das festgehaltene Foto; die Dateien bleiben, wo sie sind."""
    return {
        "image": photo.image.name,
        "thumbnail": photo.thumbnail.name,
        "sha256": photo.sha256,
        "thumbnail_sha256": photo.thumbnail_sha256,
        "uploaded_at": photo.uploaded_at,
    }


def _delete_after_commit(files: list[FieldFile]) -> None:
    transaction.on_commit(lambda: _delete_files(files))


# --- Prüfen ---


def _state_of(file: FieldFile, digest: str) -> FileState:
    try:
        with file.open("rb") as handle:
            content = handle.read()
    except OSError:
        return FileState.MISSING
    except (ValueError, SuspiciousOperation):  # Name geleert oder aus dem Ordner hinaus gelenkt
        return FileState.CHANGED
    return FileState.INTACT if sha256(content) == digest else FileState.CHANGED


def file_state(photo: PhotoFiles) -> FileState:
    """Passen Foto und Vorschau noch zu ihren Prüfsummen?"""
    states = {
        _state_of(photo.image, photo.sha256),
        _state_of(photo.thumbnail, photo.thumbnail_sha256),
    }
    for state in (FileState.CHANGED, FileState.MISSING):
        if state in states:
            return state
    return FileState.INTACT


def files_left(photo: PhotoFiles) -> bool:
    """Liegt noch eine der Dateien da, z. B. aus einer eingespielten Sicherung?"""
    return any(file.name and file.storage.exists(file.name) for file in _files(photo))


# --- Löschen, wenn eine Person zu sehen ist ---


def erase[E: PhotoErasure](photo: PhotoFiles, erasure: E) -> E:
    """Hält die Löschung fest (`erasure`, noch nicht gespeichert) und löscht danach die Dateien."""
    erasure.found = file_state(photo)
    erasure.save()
    _delete_after_commit(_files(photo))
    return erasure


def remove_again(erased: Iterable[PhotoFiles], *, dry_run: bool = False) -> int:
    """Löscht Dateien gelöschter Fotos, die wieder da sind; nennt die Zahl der Fotos.

    Das passiert, wenn eine ältere Dateisicherung eingespielt wurde (täglicher Lauf
    `loeschfristen`).
    """
    left = [photo for photo in erased if files_left(photo)]
    if not dry_run:
        for photo in left:
            _delete_files(_files(photo))
    return len(left)
