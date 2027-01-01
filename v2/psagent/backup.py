"""Vollständige Sicherung als ZIP (Parität 11): alle Daten lesbar, ohne Werkzeug.

Inhalt:
- `daten.json`: die Tabellen von PSAgent im JSON-Format von Django (wie `dumpdata`), ohne die
  Hash-Kette (`APPS_LEFT_OUT`).
- `dateien/`: die GAL-PDFs; unter `dateien/fotos/` die Fotos der Ausrüstung (#216), unter
  `dateien/befundfotos/` die Fotos zu Prüfergebnissen (#219), auch aus offenen Runden,
  unter `dateien/kurzkontrolle/` die Bilder zur Kurzkontrolle (#230).
- `pruefsummen.sha256`: SHA-256 jeder Datei im ZIP, im Format von `sha256sum`.

Ersetzt nicht das verschlüsselte Datenbank-Backup (#23). Zugangsdaten bleiben draußen:
Passwort-Hashes, Passkeys, Einrichtungslinks, Vereinsgeräte sowie PIN und QR-Code der Theke
(#167); dazu Sitzungen, Fehlversuche und das Anmeldeprotokoll der Theke (#171). So verbreitet
eine heruntergeladene Sicherung keine Anmeldedaten.
"""

import hashlib
import io
import json
import logging
import zipfile
from collections.abc import Iterator
from typing import Any

from django.apps import apps
from django.core import serializers
from django.db import models

from core.photo_files import PhotoFiles
from inspections.models import ResultPhoto, RoundPhoto
from inventory.models import DamagePhoto, DamagePhotoDraft, Document, Photo
from lending.models import QuickCheckImage

logger = logging.getLogger(__name__)

APPS = (
    "accounts",
    "inventory",
    "inspections",
    "lending",
    "counter",
    "emergency",
    "stocktake",
    "legacy",
    "privacy",
)
# Mit Absicht nicht im ZIP: Hash-Kette und verschickte Kettenköpfe. Geprüft wird die Kette nur in
# der Datenbank oder einer Datenbanksicherung (`docs/runbooks/pruefwerkzeug.md`, Abschnitt 4).
APPS_LEFT_OUT = {"core"}
LEFT_OUT = {
    "accounts.passkey",
    "accounts.enrollmenttoken",
    "accounts.clubdevice",
    "accounts.countercredential",
    "accounts.counterloginattempt",
}
USER_FIELDS_LEFT_OUT = ("password", "session_epoch")


def _models() -> Iterator[type[models.Model]]:
    for label in APPS:
        for model in apps.get_app_config(label).get_models():
            if model._meta.label_lower not in LEFT_OUT:
                yield model


def data() -> list[dict[str, Any]]:
    """Alle Datensätze als Liste wie `dumpdata`, ohne Zugangsdaten."""
    records: list[dict[str, Any]] = []
    for model in _models():
        objects = model._default_manager.order_by("pk")
        records.extend(json.loads(serializers.serialize("json", objects)))
    for record in records:
        if record["model"] == "accounts.user":
            for field in USER_FIELDS_LEFT_OUT:
                record["fields"].pop(field, None)
    return records


def _photos() -> Iterator[tuple[str, bytes]]:
    """Fotos unter dem Namen aus `daten.json`. Ein fehlendes Foto hält die Sicherung nicht auf.

    Befund- und Schadensfotos, deren Bilddatei mit Grund gelöscht wurde, fehlen mit Absicht.
    """
    photos: list[Photo | PhotoFiles] = [
        *Photo.objects.order_by("pk"),
        *ResultPhoto.objects.filter(erasure__isnull=True).order_by("pk"),
        *RoundPhoto.objects.order_by("pk"),
        *DamagePhoto.objects.filter(erasure__isnull=True).order_by("pk"),
        *DamagePhotoDraft.objects.order_by("pk"),
        *QuickCheckImage.objects.order_by("pk"),
    ]
    for photo in photos:
        for file in (photo.image, photo.thumbnail):
            try:
                with file.open("rb") as handle:
                    yield f"dateien/{file.name}", handle.read()
            except FileNotFoundError:
                logger.warning("Vollständige Sicherung ohne Fotodatei %s: fehlt", file.name)


def build() -> bytes:
    """Das ZIP als Bytes; GAL-Dateien unter ihrem SHA-256."""
    files: dict[str, bytes] = {
        "daten.json": json.dumps(data(), ensure_ascii=False, indent=1).encode("utf-8")
    }
    for document in Document.objects.exclude(file="").order_by("pk"):
        with document.file.open("rb") as handle:
            files[f"dateien/{document.sha256}.pdf"] = handle.read()
    files.update(_photos())
    sums = "".join(
        f"{hashlib.sha256(content).hexdigest()}  {name}\n" for name, content in files.items()
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        archive.writestr("pruefsummen.sha256", sums)
    return buffer.getvalue()
