"""Prüfpunkte pflegen (#235): Übersicht und je Art oder Modell eine Liste mit Verlauf.

Nur mit gültiger Sachkunde (`Right.CHECK_POINTS`). Jede Änderung ist eine neue Fassung; alte
Fassungen bleiben im Verlauf (`inspections.checkpoints`).
"""

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import User
from accounts.rights import Right, requires
from inspections import checkpoints
from inspections.checkpoints import CheckPointError, Target
from inventory.models import EquipmentModel


def _actor(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return request.user


@requires(Right.CHECK_POINTS)
@require_GET
def checkpoint_lists(request: HttpRequest) -> HttpResponse:
    """Alle Arten und die Modelle mit eigenen Punkten; `?modell=<ID>` öffnet ein weiteres Modell."""
    wanted = request.GET.get("modell", "")
    if wanted.isdecimal():
        return redirect("inspections:checkpoint_model", pk=int(wanted))
    context = {
        "kinds": checkpoints.kind_rows(),
        "models": checkpoints.model_rows(),
        "all_models": EquipmentModel.objects.all(),
    }
    return render(request, "inspections/checkpoint_lists.html", context)


def _edit(request: HttpRequest, target: Target) -> HttpResponse:
    """Ein Punkt je Zeile; nach einem Fehler bleiben die Eingaben stehen."""
    versions = target.versions()
    number = versions[0].number if versions else 0
    text, error = "\n".join(versions[0].points) if versions else "", ""
    if request.method == "POST":
        text = request.POST.get("punkte", "")
        based_on = request.POST.get("fassung", "")
        try:
            saved = checkpoints.save(
                target,
                text.splitlines(),
                based_on=int(based_on) if based_on.isdecimal() else -1,
                actor=_actor(request),
            )
        except CheckPointError as problem:
            error = str(problem)
        else:
            if saved is None:
                messages.info(request, "Keine Änderungen.")
            else:
                messages.success(request, f"{saved} gespeichert.")
            return redirect("inspections:checkpoint_lists")
    context = {
        "target": target,
        "versions": versions,
        "number": number,
        "text": text,
        "error": error,
        "max_points": checkpoints.MAX_POINTS,
        "max_length": checkpoints.MAX_LENGTH,
    }
    return render(
        request, "inspections/checkpoint_edit.html", context, status=400 if error else 200
    )


@requires(Right.CHECK_POINTS)
@require_http_methods(["GET", "POST"])
def kind_points(request: HttpRequest, code: str) -> HttpResponse:
    target = checkpoints.for_kind(code)
    if target is None:
        raise Http404("Diese Art gibt es nicht.")
    return _edit(request, target)


@requires(Right.CHECK_POINTS)
@require_http_methods(["GET", "POST"])
def model_points(request: HttpRequest, pk: int) -> HttpResponse:
    return _edit(request, checkpoints.for_model(get_object_or_404(EquipmentModel, pk=pk)))
