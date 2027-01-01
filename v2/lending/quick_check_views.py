"""Kurzkontrolle pflegen (#230): Übersicht, je Art Entwurf, Freigabe und Verlauf, Bilder.

Entwerfen ab Trainer/Materialwart, freigeben nur mit gültiger Sachkunde; die Regeln stehen in
`lending.quick_checks`.
"""

from django.contrib import messages
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import User
from accounts.rights import Right, has_right, requires
from core.images import MAX_BYTES
from core.photo_views import jpeg
from lending import quick_checks
from lending.models import ImageOrigin, QuickCheckImage
from lending.quick_checks import MAX_LENGTH, MAX_POINTS, QuickCheckError, Row, State, Upload


def _actor(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return request.user


def _state(code: str) -> State:
    found = quick_checks.state(code)
    if found is None:
        raise Http404("Diese Art gibt es nicht.")
    return found


@requires(Right.DRAFT_QUICK_CHECKS)
@require_GET
def quick_check_lists(request: HttpRequest) -> HttpResponse:
    """Alle Arten: was gilt und wo ein Entwurf auf die Freigabe wartet."""
    return render(request, "lending/quick_check_lists.html", {"states": quick_checks.states()})


def _upload(request: HttpRequest, name: str) -> Upload | None:
    file = request.FILES.get(name)
    if file is None or not file.size:
        return None
    title = file.name or "Die Datei"
    if file.size > MAX_BYTES:
        raise QuickCheckError(f"{title} ist größer als {MAX_BYTES // 2**20} MB.")
    return Upload(file.read(), title)


def _rows(request: HttpRequest) -> list[Row]:
    post = request.POST
    rows = []
    for index in range(MAX_POINTS):
        place = post.get(f"platz-{index}", "")
        rows.append(
            Row(
                text=post.get(f"text-{index}", ""),
                place=int(place) if place.isdecimal() else index + 1,
                good=_upload(request, f"good-{index}"),
                bad=_upload(request, f"bad-{index}"),
                drop_good=f"drop_good-{index}" in post,
                drop_bad=f"drop_bad-{index}" in post,
            )
        )
    return rows


@requires(Right.DRAFT_QUICK_CHECKS)
@require_http_methods(["GET", "POST"])
def quick_check_edit(request: HttpRequest, code: str) -> HttpResponse:
    """Entwurf bearbeiten, darunter Vorschau, Freigabe und Verlauf."""
    found = _state(code)
    post = request.POST
    error = ""
    if request.method == "POST":
        try:
            saved = quick_checks.save_draft(
                found.kind,
                _rows(request),
                token=post.get("stand", ""),
                origin=post.get("herkunft", ""),
                permission=post.get("erlaubnis", ""),
                actor=_actor(request),
            )
        except QuickCheckError as problem:
            error = str(problem)
        else:
            if saved is None:
                messages.info(request, "Keine Änderungen.")
            else:
                messages.success(request, "Entwurf gespeichert. Er gilt erst nach der Freigabe.")
            return redirect("lending:quick_check_edit", code=found.kind)
    points = found.points
    rows = [
        {
            "number": index + 1,
            "index": index,
            "text": post.get(f"text-{index}", points[index]["text"] if index < len(points) else ""),
            "point": points[index] if index < len(points) else None,
        }
        for index in range(MAX_POINTS)
    ]
    context = {
        "state": found,
        "rows": rows,
        "error": error,
        # Nach einem Fehler bleibt der Stand der offenen Seite, sonst überschriebe ein zweites
        # Absenden die fremde Änderung doch noch.
        "token": post.get("stand", found.token),
        "origins": ImageOrigin.choices,
        "origin": post.get("herkunft", ""),
        "permission": post.get("erlaubnis", ""),
        "max_points": MAX_POINTS,
        "max_length": MAX_LENGTH,
        "images": QuickCheckImage.objects.select_related("uploaded_by").filter(
            pk__in=quick_checks.image_ids(found.draft.points if found.draft else [])
        ),
        "may_release": has_right(request.user, Right.RELEASE_QUICK_CHECKS),
    }
    return render(request, "lending/quick_check_edit.html", context, status=400 if error else 200)


@requires(Right.RELEASE_QUICK_CHECKS)
@require_POST
def quick_check_release(request: HttpRequest, code: str) -> HttpResponse:
    """Entwurf freigeben; mit dem Stand, den die Person vor sich hatte."""
    found = _state(code)
    try:
        version = quick_checks.release(
            found.kind, token=request.POST.get("stand", ""), actor=_actor(request)
        )
    except QuickCheckError as problem:
        messages.error(request, str(problem))
    else:
        messages.success(request, f"{version} ist freigegeben und gilt ab sofort.")
    return redirect("lending:quick_check_edit", code=found.kind)


@requires(Right.DRAFT_QUICK_CHECKS)
@require_POST
def quick_check_discard(request: HttpRequest, code: str) -> HttpResponse:
    found = _state(code)
    try:
        quick_checks.discard_draft(
            found.kind, token=request.POST.get("stand", ""), actor=_actor(request)
        )
    except QuickCheckError as problem:
        messages.error(request, str(problem))
    else:
        messages.success(request, "Entwurf verworfen.")
    return redirect("lending:quick_check_edit", code=found.kind)


def _image(request: HttpRequest, pk: int, field: str) -> FileResponse:
    """Verleiher sehen nur Bilder freigegebener Fassungen, Entwürfe erst ab Trainer."""
    image = get_object_or_404(QuickCheckImage, pk=pk)
    if not has_right(request.user, Right.DRAFT_QUICK_CHECKS) and not quick_checks.is_released(
        image
    ):
        raise Http404("Dieses Bild ist nicht freigegeben.")
    response = jpeg(getattr(image, field))
    # Ein Bild ändert sich nie (ein neues hat eine neue Adresse) und zeigt nur Ausrüstung.
    del response["Cache-Control"], response["Expires"]
    patch_cache_control(response, private=True, max_age=24 * 60 * 60)
    return response


@requires(Right.LEND)
@require_GET
def quick_check_image_small(request: HttpRequest, pk: int) -> FileResponse:
    return _image(request, pk, "thumbnail")


@requires(Right.LEND)
@require_GET
def quick_check_image_large(request: HttpRequest, pk: int) -> FileResponse:
    return _image(request, pk, "image")
