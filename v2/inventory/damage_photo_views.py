"""Fotos vom Schaden im Browser (#220): aufnehmen, ansehen, Bilddatei löschen.

- Vor der Sperre: Jede Person sieht und entfernt nur ihre eigenen, noch nicht abgeschickten Fotos.
- Danach sieht sie jede angemeldete Rolle, wie den Kommentar der Sperre in der Zeitleiste.

`?theke=1` sagt, dass der Kasten auf einer Seite der Theke steht: Dort gibt es keinen Schalter
„Fotos anzeigen“ (#221), die Bilder stehen immer da. `neutral=1` nennt ihn „Foto dazu“ (#234).
"""

from django.contrib import messages
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accounts.models import User
from accounts.rights import Right, has_right, requires
from core import photo_views
from core.photo_files import MAX_PHOTOS
from core.photo_views import jpeg
from inventory import damage_photos
from inventory.models import DamagePhoto, DamagePhotoDraft, Part
from inventory.services import InventoryError
from inventory.timeline import actor_name


def _actor(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return request.user


# --- Vor der Sperre ---


def take_uploads(request: HttpRequest, part: Part) -> list[str]:
    """Nimmt mitgeschickte Fotos zu diesem Teil an; gibt nur Meldungen zurück, wirft nie.

    Gebraucht ohne JavaScript und wenn beim Abschicken das Hochladen noch läuft.
    """
    actor = _actor(request)
    return photo_views.store(
        photo_views.uploads(request, f"foto-{part.pk}"),
        lambda content, name: damage_photos.add_draft(part, content, name, actor=actor),
        InventoryError,
    )


def _box(request: HttpRequest, part: Part, errors: list[str]) -> HttpResponse:
    """Nur der Kasten mit den Fotos; ohne JavaScript zurück zur Seite."""
    at_counter = "theke" in request.GET
    if request.headers.get("HX-Request") != "true":
        for error in errors:
            messages.error(request, error)
        if at_counter:
            return redirect("counter:home")
        return redirect("inventory:part_detail", pk=part.pk)
    context = {
        "part": part,
        "drafts": damage_photos.drafts(_actor(request), [part]).get(part.pk, []),
        "max_photos": MAX_PHOTOS,
        "photo_errors": errors,
        "at_counter": at_counter,
        "neutral": "neutral" in request.GET,
    }
    return render(request, "inventory/_damage_photos.html", context)


def _own(request: HttpRequest, pk: int) -> DamagePhotoDraft:
    return get_object_or_404(DamagePhotoDraft, pk=pk, user=_actor(request))


@requires(Right.LOCK)
@require_POST
def damage_photo_add(request: HttpRequest, pk: int) -> HttpResponse:
    part = get_object_or_404(Part, pk=pk)
    if photo_views.uploads(request, f"foto-{part.pk}"):
        errors = take_uploads(request, part)
    else:
        errors = ["Bitte ein Foto auswählen oder aufnehmen."]
    return _box(request, part, errors)


@requires(Right.LOCK)
@require_POST
def damage_draft_remove(request: HttpRequest, pk: int) -> HttpResponse:
    draft = _own(request, pk)
    damage_photos.remove_draft(draft, actor=_actor(request))
    return _box(request, draft.part, [])


@requires(Right.LOCK)
@require_GET
def damage_draft_small(request: HttpRequest, pk: int) -> FileResponse:
    return jpeg(_own(request, pk).thumbnail)


@requires(Right.LOCK)
@require_GET
def damage_draft_large(request: HttpRequest, pk: int) -> FileResponse:
    return jpeg(_own(request, pk).image)


# --- An der Sperre festgehalten ---


def _photo(pk: int) -> DamagePhoto:
    return get_object_or_404(
        DamagePhoto.objects.select_related("event__part", "actor", "erasure__actor"), pk=pk
    )


def _file(pk: int, field: str) -> FileResponse:
    photo = _photo(pk)
    if damage_photos.erasure_of(photo) is not None:
        raise Http404("Die Bilddatei ist gelöscht.")
    return jpeg(getattr(photo, field))


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def damage_photo_small(request: HttpRequest, pk: int) -> FileResponse:
    return _file(pk, "thumbnail")


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def damage_photo_large(request: HttpRequest, pk: int) -> FileResponse:
    return _file(pk, "image")


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def damage_photo(request: HttpRequest, pk: int) -> HttpResponse:
    """Großansicht mit Grund der Sperre; hier steht auch das Löschen mit Grund."""
    photo = _photo(pk)
    erasure = damage_photos.erasure_of(photo)
    # Namen sehen wie in der Zeitleiste nur Rollen ab Verleiher.
    named = has_right(request.user, Right.LEND)
    context = {
        "photo": photo,
        "event": photo.event,
        "part": photo.event.part,
        "taken_by": actor_name(photo.actor) if named else "",
        "erasure": erasure,
        "erased_by": actor_name(erasure.actor) if named and erasure is not None else "",
        "erase_url": reverse("inventory:damage_photo_erase", args=[photo.pk]),
        "may_erase": erasure is None and has_right(request.user, Right.ERASE_PHOTO_FILE),
    }
    return render(request, "inventory/damage_photo.html", context)


@requires(Right.ERASE_PHOTO_FILE)
@require_POST
def damage_photo_erase(request: HttpRequest, pk: int) -> HttpResponse:
    photo = _photo(pk)
    try:
        damage_photos.erase(photo, request.POST.get("reason", ""), actor=_actor(request))
    except InventoryError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Bilddatei gelöscht. Eintrag und Prüfsumme bleiben.")
    return redirect("inventory:damage_photo", pk=photo.pk)
