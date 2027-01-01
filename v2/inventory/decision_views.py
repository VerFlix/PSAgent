"""„Zu entscheiden“ im Browser (#234); Regeln und Rechte: `inventory.decisions`."""

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from accounts.models import User
from accounts.rights import Right, requires
from inspections.services import InspectionError
from inventory.decisions import Choice, decide, doubts
from inventory.forms import CommentForm
from inventory.models import Part
from inventory.services import InventoryError

DONE = {
    Choice.UNLOCK: "entsperrt",
    Choice.INSPECT: "für die Prüfung vorgemerkt; es bleibt bis dahin gesperrt",
    Choice.RETIRE: "ausgesondert",
}


@requires(Right.INSPECT)
@require_GET
def decision_list(request: HttpRequest) -> HttpResponse:
    return render(request, "inventory/decisions.html", {"doubts": doubts()})


def _problem(request: HttpRequest, choice: Choice | None, form: CommentForm) -> str:
    """Was im Formular fehlt; leer, wenn nichts."""
    if choice is None:
        return "Bitte eine Entscheidung wählen."
    if choice != Choice.INSPECT and not form.is_valid():
        return "Die Entscheidung braucht einen Kommentar."
    if choice == Choice.RETIRE and "endgueltig" not in request.POST:
        return "Aussondern ist endgültig. Bitte das Häkchen dazu setzen."
    return ""


@requires(Right.INSPECT)
@require_POST
def decision_save(request: HttpRequest, pk: int) -> HttpResponse:
    """Eine Entscheidung zu einem Teil; danach wieder die Liste."""
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    part = get_object_or_404(Part, pk=pk)
    value, lock = request.POST.get("entscheidung", ""), request.POST.get("sperre", "")
    choice = Choice(value) if value in set(Choice) else None
    form = CommentForm(request.POST)
    problem = _problem(request, choice, form)
    if choice is not None and not problem:
        comment = form.cleaned_data["comment"] if form.is_valid() else ""
        try:
            decide(part, int(lock) if lock.isdecimal() else 0, choice, comment, actor=request.user)
        except (InventoryError, InspectionError) as error:
            problem = str(error)
        else:
            messages.success(request, f"{part} {DONE[choice]}.")
    if problem:
        messages.error(request, problem)
    return redirect("inventory:decisions")
