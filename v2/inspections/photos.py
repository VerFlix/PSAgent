"""Bilddateien der Befundfotos: ablegen, festhalten, prüfen, löschen (#219).

Fachregeln und Rechte prüft `inspections.services`; hier geht es nur um Dateien und Zeilen.

- `store` legt ein aufbereitetes Foto an der Arbeitsliste der offenen Runde ab (`RoundPhoto`).
- `freeze` macht daraus beim Abschluss `ResultPhoto`, nur angehängt und Teil der Hash-Kette.
- `file_state` vergleicht die Dateien mit den Prüfsummen (Signieren, Prüfknopf, `kette_pruefen`).
- `erase` löscht die Dateien und hält das mit Grund fest; Eintrag und Prüfsummen bleiben.

Dateien verschwinden erst nach dem Commit, damit ein Abbruch nichts verliert. Prüfsummen:
SHA-256 aus `hashlib`, keine eigene Kryptografie (CLAUDE.md, Regel 6).
"""

import hashlib
import uuid
from collections.abc import Iterable

from django.core.exceptions import SuspiciousOperation
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models.fields.files import FieldFile

from accounts.models import User
from core import images
from inspections.models import (
    FileState,
    InspectionRound,
    PhotoFiles,
    ResultPhoto,
    ResultPhotoErasure,
    RoundPart,
    RoundPhoto,
)


def _files(photo: PhotoFiles) -> list[FieldFile]:
    return [photo.image, photo.thumbnail]


def _delete_files(files: Iterable[FieldFile]) -> None:
    for file in files:
        if file.name:
            file.storage.delete(file.name)


def _delete_after_commit(photo: PhotoFiles) -> None:
    files = _files(photo)
    transaction.on_commit(lambda: _delete_files(files))


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# --- Offene Runde ---


def known(entry: RoundPart, prepared: images.PreparedPhoto) -> RoundPhoto | None:
    """Dasselbe Foto am selben Teil, z. B. weil beim Hochladen schon gespeichert wurde."""
    return entry.photos.filter(sha256=_sha256(prepared.large)).first()


def store(entry: RoundPart, prepared: images.PreparedPhoto) -> RoundPhoto:
    """Legt das Foto unter einem zufälligen Namen ab."""
    photo = RoundPhoto(
        entry=entry,
        sha256=_sha256(prepared.large),
        thumbnail_sha256=_sha256(prepared.small),
    )
    name = uuid.uuid4().hex
    try:
        photo.image.save(f"{name}.jpg", ContentFile(prepared.large), save=False)
        photo.thumbnail.save(f"{name}-klein.jpg", ContentFile(prepared.small), save=False)
        photo.save()
    except BaseException:
        _delete_files(_files(photo))
        raise
    return photo


def discard(photos: Iterable[RoundPhoto]) -> None:
    """Entfernt Fotos einer offenen Runde samt Dateien."""
    for photo in photos:
        _delete_after_commit(photo)
        photo.delete()


# --- Abschluss ---


def freeze(round_: InspectionRound) -> None:
    """Hält die Fotos an den geltenden Ergebnissen fest; die Dateien bleiben, wo sie sind."""
    results = {result.part_id: result for result in round_.current_results()}
    for photo in RoundPhoto.objects.filter(entry__round=round_).select_related("entry"):
        ResultPhoto.objects.create(
            result=results[photo.entry.part_id],
            image=photo.image.name,
            thumbnail=photo.thumbnail.name,
            sha256=photo.sha256,
            thumbnail_sha256=photo.thumbnail_sha256,
            uploaded_at=photo.uploaded_at,
        )
        photo.delete()


def of_round(round_: InspectionRound) -> list[ResultPhoto]:
    """Die festgehaltenen Befundfotos der Runde, mit ihrer Löschung, falls es eine gibt."""
    return list(
        ResultPhoto.objects.filter(result__round=round_).select_related("erasure").order_by("pk")
    )


def erasure_of(photo: ResultPhoto) -> ResultPhotoErasure | None:
    return getattr(photo, "erasure", None)


# --- Prüfen ---


def _state_of(file: FieldFile, digest: str) -> FileState:
    try:
        with file.open("rb") as handle:
            content = handle.read()
    except OSError:
        return FileState.MISSING
    except (ValueError, SuspiciousOperation):  # Name geleert oder aus dem Ordner hinaus gelenkt
        return FileState.CHANGED
    return FileState.INTACT if _sha256(content) == digest else FileState.CHANGED


def file_state(photo: ResultPhoto) -> FileState:
    """Passen Foto und Vorschau noch zu ihren Prüfsummen?"""
    states = {
        _state_of(photo.image, photo.sha256),
        _state_of(photo.thumbnail, photo.thumbnail_sha256),
    }
    for state in (FileState.CHANGED, FileState.MISSING):
        if state in states:
            return state
    return FileState.INTACT


def files_left(photo: ResultPhoto) -> bool:
    """Liegt noch eine der Dateien da, z. B. aus einer eingespielten Sicherung?"""
    return any(file.name and file.storage.exists(file.name) for file in _files(photo))


# --- Löschen, wenn eine Person zu sehen ist ---


def erase(photo: ResultPhoto, reason: str, *, actor: User | None) -> ResultPhotoErasure:
    erasure = ResultPhotoErasure.objects.create(
        photo=photo, reason=reason, found=file_state(photo), actor=actor
    )
    _delete_after_commit(photo)
    return erasure


def remove_erased_files(*, dry_run: bool = False) -> int:
    """Löscht Dateien, die nach ihrer Löschung wieder da sind; nennt die Zahl der Fotos.

    Das passiert, wenn eine ältere Dateisicherung eingespielt wurde (täglicher Lauf
    `loeschfristen`).
    """
    left = [
        erasure.photo
        for erasure in ResultPhotoErasure.objects.select_related("photo")
        if files_left(erasure.photo)
    ]
    if not dry_run:
        for photo in left:
            _delete_files(_files(photo))
    return len(left)
