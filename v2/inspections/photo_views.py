"""Befundfotos im Browser (#219): Bilder ausliefern, Großansicht, Bilddatei löschen.

Sehen darf sie jede Rolle, sobald die Prüfung wirkt (wie Kommentar und Prüfbericht). Vorher sieht
sie nur, wer die Runde prüft, und wer löschen darf. Die Bilder kommen nie in den
Zwischenspeicher: Ein gelöschtes Foto ist damit überall sofort weg.
"""

from django.contrib import messages
from django.core.exceptions import SuspiciousOperation
from django.db.models.fields.files import FieldFile
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_GET, require_POST

from accounts.models import User
from accounts.rights import Right, has_right, requires
from inspections import photos, services
from inspections.models import ResultPhoto, RoundPhoto, RoundState, SignedProtocol
from inspections.services import InspectionError
from inventory.timeline import actor_name


def _actor(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return request.user


def _jpeg(file: FieldFile) -> FileResponse:
    try:
        content = file.open("rb")
    except (OSError, ValueError, SuspiciousOperation) as error:
        raise Http404("Die Bilddatei fehlt.") from error
    response = FileResponse(content, content_type="image/jpeg")
    add_never_cache_headers(response)
    return response


# --- Offene Runde: nur für die prüfende Person ---


def _own(request: HttpRequest, pk: int) -> RoundPhoto:
    return get_object_or_404(RoundPhoto, pk=pk, entry__round__inspector=_actor(request))


@requires(Right.INSPECT)
@require_GET
def round_photo_small(request: HttpRequest, pk: int) -> FileResponse:
    return _jpeg(_own(request, pk).thumbnail)


@requires(Right.INSPECT)
@require_GET
def round_photo_large(request: HttpRequest, pk: int) -> FileResponse:
    return _jpeg(_own(request, pk).image)


# --- Festgehaltene Befundfotos ---


def _visible(request: HttpRequest, pk: int) -> ResultPhoto:
    """Das Befundfoto, wenn diese Person es sehen darf; sonst gibt es das für sie nicht (404)."""
    photo = get_object_or_404(
        ResultPhoto.objects.select_related(
            "result__part", "result__round__inspector", "erasure__actor"
        ),
        pk=pk,
    )
    actor, round_ = _actor(request), photo.result.round
    if (
        round_.state() in (RoundState.SIGNED, RoundState.LEGACY)
        or round_.inspector_id == actor.pk
        or has_right(actor, Right.ERASE_RESULT_PHOTO)
    ):
        return photo
    raise Http404


def _file(request: HttpRequest, pk: int, field: str) -> FileResponse:
    photo = _visible(request, pk)
    if photos.erasure_of(photo) is not None:
        raise Http404("Die Bilddatei ist gelöscht.")
    return _jpeg(getattr(photo, field))


@requires(Right.REPORTS)
@require_GET
def result_photo_small(request: HttpRequest, pk: int) -> FileResponse:
    return _file(request, pk, "thumbnail")


@requires(Right.REPORTS)
@require_GET
def result_photo_large(request: HttpRequest, pk: int) -> FileResponse:
    return _file(request, pk, "image")


@requires(Right.REPORTS)
@require_GET
def result_photo(request: HttpRequest, pk: int) -> HttpResponse:
    """Großansicht mit Ergebnis und Kommentar; hier steht auch das Löschen mit Grund."""
    photo = _visible(request, pk)
    erasure = photos.erasure_of(photo)
    # Wer gelöscht hat, sehen wie in der Zeitleiste nur Rollen ab Verleiher.
    named = erasure is not None and has_right(request.user, Right.LEND)
    return render(
        request,
        "inspections/result_photo.html",
        {
            "photo": photo,
            "result": photo.result,
            "erasure": erasure,
            "erased_by": actor_name(erasure.actor) if named and erasure is not None else "",
            "has_report": SignedProtocol.objects.filter(round=photo.result.round_id).exists(),
            "may_erase": erasure is None and has_right(request.user, Right.ERASE_RESULT_PHOTO),
        },
    )


@requires(Right.ERASE_RESULT_PHOTO)
@require_POST
def result_photo_erase(request: HttpRequest, pk: int) -> HttpResponse:
    photo = _visible(request, pk)
    try:
        services.erase_photo(photo, request.POST.get("reason", ""), actor=_actor(request))
    except InspectionError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Bilddatei gelöscht. Eintrag und Prüfsumme bleiben.")
    return redirect("inspections:result_photo", pk=photo.pk)
