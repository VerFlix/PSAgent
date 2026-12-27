"""Fotos vom Schaden beim Sperren (#220, Felix, 27.12.2026).

Freiwillig, zusätzlich zum Pflichtkommentar: an der Theke bei „Schaden melden“ und bei der
Rückgabe mit Schaden, sonst auf der Teileseite. Jede Rolle, die sperren darf.

Ablauf: Das Foto wird gleich nach der Aufnahme hochgeladen (`add_draft`) und hängt an der Person
und dem Teil. Erst nach der Sperre hält `attach` es fest, nur angehängt, mit SHA-256 und Teil der
Hash-Kette. Die Sperre hängt nie am Foto: Sie ist gespeichert, bevor `attach` läuft; scheitert
ein Foto, gibt es nur eine Meldung.

Abgebrochene Meldungen lassen Fotos zurück. Sie gelten `DRAFT_HOURS` lang; danach löscht sie der
nächste Aufruf derselben Seite oder der tägliche Lauf `loeschfristen`.
"""

import logging
from collections.abc import Iterable
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.db.models import QuerySet
from django.utils import timezone

from accounts.models import User
from accounts.rights import Right, require
from core import images, photo_files
from core.photo_files import MAX_PHOTOS, FileState
from inventory.models import (
    DamagePhoto,
    DamagePhotoDraft,
    DamagePhotoErasure,
    EventKind,
    Part,
    PartEvent,
)
from inventory.services import InventoryError

logger = logging.getLogger(__name__)

DRAFT_HOURS = 1
NOT_SAVED = "Das Foto vom Schaden ließ sich nicht speichern."


# --- Noch nicht abgeschickt ---


def _stale() -> QuerySet[DamagePhotoDraft]:
    limit = timezone.now() - timedelta(hours=DRAFT_HOURS)
    return DamagePhotoDraft.objects.filter(uploaded_at__lt=limit)


def drafts(user: User, parts: Iterable[Part]) -> dict[int, list[DamagePhotoDraft]]:
    """Die eigenen, noch nicht abgeschickten Fotos je Teil (Schlüssel: Teil-ID)."""
    wanted = [part.pk for part in parts]
    photo_files.discard(_stale().filter(user=user))
    found: dict[int, list[DamagePhotoDraft]] = {}
    for draft in DamagePhotoDraft.objects.filter(user=user, part__in=wanted):
        found.setdefault(draft.part_id, []).append(draft)
    return found


@transaction.atomic
def add_draft(part: Part, content: bytes, filename: str, *, actor: User) -> DamagePhotoDraft:
    """Nimmt ein Foto an. `filename` dient nur der Fehlermeldung."""
    require(actor, Right.LOCK)
    part = Part.objects.select_for_update().get(pk=part.pk)
    if part.is_retired():
        raise InventoryError(f"{part} ist ausgesondert; weitere Vorgänge sind nicht möglich.")
    try:
        prepared = images.prepare(content, filename)
    except images.ImageError as error:
        raise InventoryError(str(error)) from error
    own = DamagePhotoDraft.objects.filter(part=part, user=actor)
    if (known := own.filter(sha256=photo_files.sha256(prepared.large)).first()) is not None:
        return known
    if own.count() >= MAX_PHOTOS:
        raise InventoryError(f"{part}: höchstens {MAX_PHOTOS} Fotos je Teil.")
    return photo_files.save_new(DamagePhotoDraft(part=part, user=actor), prepared)


@transaction.atomic
def remove_draft(draft: DamagePhotoDraft, *, actor: User) -> None:
    require(actor, Right.LOCK)
    if draft.user_id != actor.pk:
        raise InventoryError("Das Foto gehört einer anderen Person.")
    photo_files.discard([draft])


def discard_drafts(parts: Iterable[Part], *, actor: User) -> None:
    """Verwirft die eigenen Fotos zu diesen Teilen, z. B. weil „Schaden“ wieder abgewählt ist.

    Läuft nach der Rückgabe und wirft nie; was liegen bleibt, holt `discard_stale`.
    """
    wanted = [part.pk for part in parts]
    try:
        with transaction.atomic():
            photo_files.discard(DamagePhotoDraft.objects.filter(user=actor, part__in=wanted))
    except DatabaseError:
        logger.exception("Schadensfotos nach der Rückgabe nicht verworfen")


@transaction.atomic
def discard_stale(*, dry_run: bool = False) -> int:
    """Löscht liegengebliebene Fotos aller Personen (täglicher Lauf `loeschfristen`)."""
    return _stale().count() if dry_run else photo_files.discard(_stale())


# --- Nach der Sperre ---


@transaction.atomic
def _attach(part: Part, actor: User) -> int:
    require(actor, Right.LOCK)
    Part.objects.select_for_update().get(pk=part.pk)
    own = list(DamagePhotoDraft.objects.select_for_update().filter(part=part, user=actor))
    if not own:
        return 0
    lock = Part.objects.get(pk=part.pk).current_lock()
    if lock is None:
        raise InventoryError(f"{part} ist nicht gesperrt.")
    known = set(lock.photos.values_list("sha256", flat=True))
    for draft in own:
        if draft.sha256 in known:
            photo_files.discard([draft])
            continue
        DamagePhoto.objects.create(event=lock, actor=actor, **photo_files.frozen_values(draft))
        draft.delete()
    return len(own)


def attach(part: Part, *, actor: User) -> str:
    """Hält die eigenen Fotos an der geltenden Sperre des Teils fest.

    Läuft nach der Sperre und wirft nie: Das Teil ist schon gesperrt, das soll keine
    Fehlerseite verdecken. Gibt eine Meldung zurück, leer bei Erfolg. War das Teil schon vorher
    gesperrt (Rückgabe), gehört das Foto zu dieser Sperre.
    """
    try:
        _attach(part, actor)
    except InventoryError as error:
        return f"{NOT_SAVED} {error}"
    except (DatabaseError, OSError):
        logger.exception("Schadensfoto zu Teil #%s nicht festgehalten", part.pk)
        return NOT_SAVED
    return ""


# --- Festgehalten ---


def for_events(events: Iterable[PartEvent | None]) -> dict[int, list[DamagePhoto]]:
    """Schadensfotos je Vorgang (Schlüssel: Vorgangs-ID); eine Abfrage für alle."""
    wanted = [event.pk for event in events if event is not None and event.kind == EventKind.LOCKED]
    found: dict[int, list[DamagePhoto]] = {}
    if wanted:
        for photo in DamagePhoto.objects.filter(event__in=wanted).select_related("erasure"):
            found.setdefault(photo.event_id, []).append(photo)
    return found


def erasure_of(photo: DamagePhoto) -> DamagePhotoErasure | None:
    return getattr(photo, "erasure", None)


@transaction.atomic
def erase(photo: DamagePhoto, reason: str, *, actor: User | None) -> DamagePhotoErasure:
    """Löscht die Bilddatei, etwa wenn eine Person zu sehen ist; wie bei Befundfotos (#219)."""
    require(actor, Right.ERASE_PHOTO_FILE)
    if not reason.strip():
        raise InventoryError("Das Löschen eines Schadensfotos braucht einen Grund.")
    photo = DamagePhoto.objects.select_for_update().get(pk=photo.pk)
    if erasure_of(photo) is not None:
        raise InventoryError("Das Schadensfoto ist schon gelöscht.")
    return photo_files.erase(
        photo, DamagePhotoErasure(photo=photo, reason=reason.strip(), actor=actor)
    )


def check_files() -> tuple[int, list[str], int]:
    """Für `kette_pruefen`: unveränderte Fotos, Befunde und mit Grund gelöschte Bilddateien."""
    intact, findings, erased = 0, [], 0
    for photo in DamagePhoto.objects.select_related("erasure").order_by("pk"):
        erasure = erasure_of(photo)
        if erasure is not None:
            erased += 1
            if erasure.found == FileState.CHANGED:
                findings.append(f"{photo}: Bilddatei war schon vor der Löschung verändert.")
            continue
        state = photo_files.file_state(photo)
        if state == FileState.INTACT:
            intact += 1
        else:
            findings.append(f"{photo}: Bilddatei {state.label}.")
    return intact, findings, erased
