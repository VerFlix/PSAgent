"""Serienanlage im Browser (#224): Modell und Anzahl wählen, Zeilen ausfüllen, Etiketten drucken.

Ab Trainer/Materialwart, wie beim Anlegen einzelner Teile. Schritt 1 ist ein GET-Formular und
ändert nichts; angelegt wird erst mit Schritt 2.
"""

from typing import Any

from django.contrib import messages
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import User
from accounts.rights import Right, requires
from counter import kinds
from inventory.models import Component, EquipmentModel, Part, normalize_ei
from inventory.series import create_series, repeated_serials
from inventory.series_forms import SeriesForm, SeriesRowFormSet, SeriesStartForm
from inventory.services import InventoryError

ROWS = "teile"


@requires(Right.MANAGE_PARTS)
@require_http_methods(["GET", "POST"])
def series_create(request: HttpRequest) -> HttpResponse:
    """Schritt 1 (Auswahl) und Schritt 2 (Zeilen mit vorgeschlagenen EIs, dann anlegen)."""
    if request.method == "POST":
        return _save(request)
    if "anzahl" not in request.GET:
        return _start(request, SeriesStartForm(initial=_start_values(request)))
    start = SeriesStartForm(request.GET)
    if not start.is_valid():
        return _start(request, start)
    choice = start.cleaned_data
    model: EquipmentModel = choice["modell"]
    kind = kinds.by_code(choice["art"])
    count: int = choice["anzahl"]
    eis = kinds.next_eis(kind, count, start=choice["ab"]) if kind else [""] * count
    latest = _latest(model)
    designation = latest.designation if latest else ""
    form = SeriesForm(
        initial={
            "modell": model,
            "designation": designation or (kind.label if kind else ""),
            "standard": model.standard,
        }
    )
    rows = SeriesRowFormSet(prefix=ROWS, initial=[{"ei": ei} for ei in eis])
    return _entries(request, form, rows, model)


def _latest(model: EquipmentModel) -> Component | None:
    return model.components.order_by("-pk").first()


def _start_values(request: HttpRequest) -> dict[str, Any]:
    """Vorauswahl auf der Seite eines Modells: das Modell und die Art seiner Teile."""
    wanted = request.GET.get("modell", "")
    model = EquipmentModel.objects.filter(pk=wanted).first() if wanted.isdecimal() else None
    latest = _latest(model) if model else None
    return {"modell": model, "art": kinds.code_of(latest.ei) if latest else ""}


def _start(request: HttpRequest, form: SeriesStartForm) -> HttpResponse:
    context = {"form": form, "has_models": EquipmentModel.objects.exists()}
    return render(request, "inventory/series_start.html", context)


def _entries(
    request: HttpRequest,
    form: SeriesForm,
    rows: Any,
    model: EquipmentModel | None,
    taken: str = "",
) -> HttpResponse:
    context = {
        "form": form,
        "rows": rows,
        "model": model,
        "taken": taken,
        "documents": model.documents.order_by("title") if model else [],
    }
    return render(request, "inventory/series_form.html", context)


def _save(request: HttpRequest) -> HttpResponse:
    form = SeriesForm(request.POST)
    rows: Any = SeriesRowFormSet(request.POST, prefix=ROWS)
    valid = [form.is_valid(), rows.is_valid()]  # beide prüfen, damit alle Fehler zu sehen sind
    model: EquipmentModel | None = form.cleaned_data.get("modell")
    if model is not None and all(valid):
        assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
        values = [row.values() for row in rows.filled()]
        try:
            parts = create_series(model, form.values(), values, actor=request.user)
        except InventoryError as error:
            form.add_error(None, str(error))
        else:
            for serial, eis in repeated_serials(values):
                messages.warning(
                    request,
                    f"Gleiche Seriennummer {serial} bei {', '.join(eis)}. Falls doppelt gescannt, "
                    "bitte am Teil ändern.",
                )
            query = QueryDict(mutable=True)
            query.setlist("teil", [str(part.pk) for part in parts])
            return redirect(f"{reverse('inventory:series_done')}?{query.urlencode()}")
    if model is None:
        form.show_model_choice()
    return _entries(request, form, rows, model, taken=_first_taken(rows))


def _first_taken(rows: Any) -> str:
    """Eine schon vergebene EI: Vielleicht hat ein früherer Versuch die Serie schon angelegt."""
    keys = [normalize_ei(str(row["ei"].value() or "")) for row in rows]
    taken = Component.objects.filter(ei_key__in=keys).order_by("pk").first()
    return taken.ei if taken else ""


@requires(Right.MANAGE_PARTS)
@require_GET
def series_done(request: HttpRequest) -> HttpResponse:
    """Nach dem Anlegen: alle Teile der Serie, die Etiketten in einem Druck."""
    ids = [int(value) for value in request.GET.getlist("teil") if value.isdecimal()]
    parts = list(
        Part.objects.filter(pk__in=ids)
        .prefetch_related("components__equipment_model")
        .order_by("pk")
    )
    if not parts:
        return redirect("inventory:series_create")
    first = parts[0].components.all()[0]
    context = {"parts": parts, "model": first.equipment_model}
    return render(request, "inventory/series_done.html", context)
