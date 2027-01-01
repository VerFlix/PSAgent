"""Bei der Inventur ergänzen (#227, Teil 2): Größe, Etikett zum Drucken vormerken, Liste ohne Größe.

Die Knöpfe unter einem Scan (`static/js/inventur.js`) bekommen JSON mit dem Text für die Zeile.
"""

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import User
from accounts.rights import Right, requires
from counter import kinds
from inventory.models import Component, Part
from inventory.sizes import SIZE_CHOICES
from stocktake import supplements
from stocktake.services import StocktakeError

FIELD = "groesse-"
PER_PAGE = 100


def _actor(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return request.user


@requires(Right.MANAGE_PARTS)
@require_POST
def size(request: HttpRequest, component_pk: int) -> HttpResponse:
    """Fehlende Größe direkt nach dem Scan."""
    component = get_object_or_404(Component, pk=component_pk)
    try:
        saved = supplements.add_size(
            component, request.POST.get("groesse", ""), actor=_actor(request)
        )
    except StocktakeError as error:
        return JsonResponse({"text": str(error)}, status=400)
    return JsonResponse({"text": f"Größe {saved.get_size_display()} gespeichert."})


@requires(Right.STOCKTAKE)
@require_POST
def label(request: HttpRequest, part_pk: int) -> HttpResponse:
    part = get_object_or_404(Part, pk=part_pk)
    try:
        supplements.note_label(part, actor=_actor(request))
    except StocktakeError as error:
        return JsonResponse({"text": str(error)}, status=400)
    return JsonResponse({"text": "Etikett vorgemerkt."})


@requires(Right.MANAGE_PARTS)
@require_POST
def labels_printed(request: HttpRequest) -> HttpResponse:
    ids = [int(value) for value in request.POST.getlist("etikett") if value.isdecimal()]
    count = supplements.labels_printed(ids, actor=_actor(request))
    messages.success(request, f"{count} Etikett{'' if count == 1 else 'en'} abgehakt.")
    return redirect("stocktake:index")


def _chosen(post: QueryDict) -> dict[int, str]:
    return {
        int(name.removeprefix(FIELD)): str(value)
        for name, value in post.items()
        if name.startswith(FIELD) and name.removeprefix(FIELD).isdecimal() and value
    }


@requires(Right.MANAGE_PARTS)
@require_http_methods(["GET", "POST"])
def sizes(request: HttpRequest) -> HttpResponse:
    """Alle Bauteile ohne Größe, eine Auswahl je Zeile; gespeichert wird, was gewählt ist."""
    if request.method == "POST":
        saved, problems = supplements.add_sizes(_chosen(request.POST), actor=_actor(request))
        if saved:
            messages.success(request, f"{saved} Größe{'' if saved == 1 else 'n'} gespeichert.")
        for problem in problems:
            messages.error(request, problem)
        if not saved and not problems:
            messages.info(request, "Keine Größe gewählt.")
        kind = kinds.by_code(request.POST.get("art", ""))
        return redirect(reverse("stocktake:sizes") + (f"?art={kind.code}" if kind else ""))
    kind = kinds.by_code(request.GET.get("art", ""))
    found = Paginator(supplements.without_size(kind), PER_PAGE)
    context = {
        "page": found.get_page(request.GET.get("seite")),
        "kind": kind,
        "kinds": kinds.all_kinds(),
        "sizes": SIZE_CHOICES,
    }
    return render(request, "stocktake/sizes.html", context)
