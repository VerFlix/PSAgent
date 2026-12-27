"""Fotos im Browser: Bilddateien ausliefern und hochgeladene Dateien annehmen (#219, #220)."""

import logging
from collections.abc import Callable, Iterable

from django.core.exceptions import SuspiciousOperation
from django.core.files.uploadedfile import UploadedFile
from django.db import DatabaseError
from django.db.models.fields.files import FieldFile
from django.http import FileResponse, Http404, HttpRequest
from django.utils.cache import add_never_cache_headers

from core.images import MAX_BYTES

logger = logging.getLogger(__name__)


def jpeg(file: FieldFile) -> FileResponse:
    """Die Bilddatei, nie aus dem Zwischenspeicher: Ein gelöschtes Foto ist überall sofort weg."""
    try:
        content = file.open("rb")
    except (OSError, ValueError, SuspiciousOperation) as error:
        raise Http404("Die Bilddatei fehlt.") from error
    response = FileResponse(content, content_type="image/jpeg")
    add_never_cache_headers(response)
    return response


def uploads(request: HttpRequest, field: str) -> "list[UploadedFile[bytes]]":
    """Zwei Felder gleichen Namens (Kamera, Datei wählen); leere fallen weg."""
    return [file for file in request.FILES.getlist(field) if file.size]


def store(
    files: "Iterable[UploadedFile[bytes]]",
    save: Callable[[bytes, str], object],
    refused: type[Exception],
) -> list[str]:
    """Speichert jede Datei mit `save`; gibt die Fehlermeldungen zurück, jede einmal.

    Eine abgelehnte Datei (`refused`) hält die übrigen nicht auf, ein voller Datenträger auch nicht.
    """
    errors = []
    for file in files:
        name = file.name or "Die Datei"
        if (file.size or 0) > MAX_BYTES:
            errors.append(f"{name} ist größer als {MAX_BYTES // 2**20} MB.")
            continue
        try:
            save(file.read(), name)
        except refused as error:
            errors.append(str(error))
        except (OSError, DatabaseError):
            logger.exception("Hochgeladenes Foto nicht gespeichert")
            errors.append(f"{name} ließ sich nicht speichern.")
    return list(dict.fromkeys(errors))
