"""Befundfotos: von der offenen Runde zum festgehaltenen Foto (#219).

Fachregeln und Rechte prüft `inspections.services`, Dateien und Prüfsummen `core.photo_files`.

- `store` legt ein aufbereitetes Foto an der Arbeitsliste der offenen Runde ab (`RoundPhoto`).
- `freeze` macht daraus beim Abschluss `ResultPhoto`, nur angehängt und Teil der Hash-Kette.
"""

from accounts.models import User
from core import images, photo_files
from inspections.models import (
    InspectionRound,
    ResultPhoto,
    ResultPhotoErasure,
    RoundPart,
    RoundPhoto,
)


def known(entry: RoundPart, prepared: images.PreparedPhoto) -> RoundPhoto | None:
    """Dasselbe Foto am selben Teil, z. B. weil beim Hochladen schon gespeichert wurde."""
    return entry.photos.filter(sha256=photo_files.sha256(prepared.large)).first()


def store(entry: RoundPart, prepared: images.PreparedPhoto) -> RoundPhoto:
    return photo_files.save_new(RoundPhoto(entry=entry), prepared)


def freeze(round_: InspectionRound) -> None:
    """Hält die Fotos an den geltenden Ergebnissen fest; die Dateien bleiben, wo sie sind."""
    results = {result.part_id: result for result in round_.current_results()}
    for photo in RoundPhoto.objects.filter(entry__round=round_).select_related("entry"):
        ResultPhoto.objects.create(
            result=results[photo.entry.part_id], **photo_files.frozen_values(photo)
        )
        photo.delete()


def of_round(round_: InspectionRound) -> list[ResultPhoto]:
    """Die festgehaltenen Befundfotos der Runde, mit ihrer Löschung, falls es eine gibt."""
    return list(
        ResultPhoto.objects.filter(result__round=round_).select_related("erasure").order_by("pk")
    )


def erasure_of(photo: ResultPhoto) -> ResultPhotoErasure | None:
    return getattr(photo, "erasure", None)


def erase(photo: ResultPhoto, reason: str, *, actor: User | None) -> ResultPhotoErasure:
    return photo_files.erase(photo, ResultPhotoErasure(photo=photo, reason=reason, actor=actor))
