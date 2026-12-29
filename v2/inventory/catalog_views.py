"""Modellkatalog im Browser (#224): Liste, Seite, ändern, zusammenführen, GAL.

Alles ab Trainer/Materialwart. Ändern und Zusammenführen zeigen erst, an wie vielen Teilen sich
was ändert, und speichern nur genau das; hat sich inzwischen etwas geändert, wird neu gefragt.
"""

from typing import Any

from django.contrib import messages
from django.db import transaction
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import User
from accounts.rights import Right, requires
from inventory import catalog, photos
from inventory.forms import EquipmentModelForm, GalRequiredForm
from inventory.models import Document, EquipmentModel, clean_text
from inventory.services import InventoryError
from inventory.views import store_gal


def _actor(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return request.user


@requires(Right.MANAGE_PARTS)
@require_GET
def model_list(request: HttpRequest) -> HttpResponse:
    query = clean_text(request.GET.get("q", ""))
    rows = catalog.overview(EquipmentModel.objects.all())
    by_model = {row.model: row for row in rows}
    wanted = query.casefold()
    context = {
        "query": query,
        "total": len(rows),
        "rows": [
            row
            for row in rows
            if wanted in f"{row.model.manufacturer_key} {row.model.model_key}"
            or wanted in row.model.standard.casefold()
        ],
        "similar": [
            [by_model[model] for model in group]
            for group in (catalog.similar(by_model) if not query else [])
        ],
    }
    return render(request, "inventory/model_list.html", context)


def _detail(request: HttpRequest, model: EquipmentModel, gal: GalRequiredForm) -> HttpResponse:
    components = list(catalog.components_in_stock([model]))
    values = catalog.values_of(model)
    show_photos = _actor(request).show_photos
    context = {
        "model": model,
        "components": components,
        "parts": len({component.part_id for component in components}),
        "retired": model.components.count() - len(components),
        "deviations": catalog.grouped(catalog.deviations(model)),
        "align": EquipmentModelForm(initial=values),
        "documents": model.documents.order_by("title"),
        "part_documents": catalog.part_documents(model),
        "gal": gal,
        "photo": photos.model_photos([model.pk]).get(model.pk) if show_photos else None,
    }
    return render(request, "inventory/model_detail.html", context)


@requires(Right.MANAGE_PARTS)
@require_GET
def model_detail(request: HttpRequest, pk: int) -> HttpResponse:
    return _detail(request, get_object_or_404(EquipmentModel, pk=pk), GalRequiredForm())


@requires(Right.MANAGE_PARTS)
@require_http_methods(["GET", "POST"])
def model_create(request: HttpRequest) -> HttpResponse:
    """Modell ohne Teile, z. B. vor einer Lieferung; sonst entsteht es mit dem ersten Teil."""
    form = EquipmentModelForm(request.POST or None)
    context: dict[str, Any] = {"form": form}
    if request.method == "POST" and form.is_valid():
        try:
            model = catalog.create_model(form.cleaned_data, actor=_actor(request))
        except catalog.ModelExistsError as error:
            context["existing"] = error.model
        except InventoryError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Modell {model} angelegt.")
            return redirect("inventory:model_detail", pk=model.pk)
    return render(request, "inventory/model_form.html", context)


def _confirmed(request: HttpRequest, planned: catalog.Plan) -> EquipmentModel | None:
    """Speichert nur, wenn die Person genau diese Vorschau bestätigt hat."""
    if "confirm" not in request.POST:
        return None
    if request.POST.get("stand") == planned.state:
        try:
            return catalog.apply(planned, actor=_actor(request))
        except catalog.OutdatedPlanError:
            pass
        except InventoryError as error:
            messages.error(request, str(error))
            return None
    messages.warning(
        request,
        "Inzwischen hat sich etwas geändert. Es ist noch nichts gespeichert; bitte noch einmal "
        "prüfen.",
    )
    return None


def _on_current_state(posted: QueryDict, form: EquipmentModelForm) -> EquipmentModelForm:
    """Dieselben Eingaben, bezogen auf den gespeicherten Stand statt auf den beim Öffnen."""
    data = posted.copy()
    for name, value in form.on_current_state().items():
        data[name] = value
    return EquipmentModelForm(data, initial=form.initial)


@requires(Right.MANAGE_PARTS)
@require_http_methods(["GET", "POST"])
def model_edit(request: HttpRequest, pk: int) -> HttpResponse:
    """Ändern mit Bestätigung; gilt für alle Teile dieses Modells im Bestand.

    Mit „angleichen“ (Knopf auf der Seite des Modells) bekommen auch Teile, deren Angaben anders
    lauten, die des Modells; sonst behalten sie ihre eigene Norm.
    """
    model = get_object_or_404(EquipmentModel, pk=pk)
    values = catalog.values_of(model)
    form = EquipmentModelForm(request.POST or None, initial=values)
    context: dict[str, Any] = {"model": model, "form": form}
    if request.method != "POST" or not form.is_valid():
        return render(request, "inventory/model_form.html", context)
    own = {name: form.cleaned_data[name] for name in form.own_changes()}
    context["form"] = _on_current_state(request.POST, form)
    if "back" in request.POST:
        return render(request, "inventory/model_form.html", context)
    try:
        planned = catalog.plan(model, values | own, align="angleichen" in request.POST)
    except catalog.ModelExistsError as error:
        return render(request, "inventory/model_form.html", context | {"existing": error.model})
    if planned.empty:
        messages.info(request, "Keine Änderungen.")
        return redirect("inventory:model_detail", pk=model.pk)
    if _confirmed(request, planned) is not None:
        messages.success(request, f"Gespeichert. Geänderte Teile: {planned.parts}.")
        return redirect("inventory:model_detail", pk=model.pk)
    context |= {"plan": planned, "conflicts": form.conflicts()}
    return render(request, "inventory/model_confirm.html", context)


@requires(Right.MANAGE_PARTS)
@require_http_methods(["GET", "POST"])
def model_merge(request: HttpRequest) -> HttpResponse:
    """Mehrere Modelle zu einem: erst wählen, welches bleibt, dann bestätigen."""
    chosen = request.POST if request.method == "POST" else request.GET
    ids = {int(value) for value in chosen.getlist("modell") if value.isdecimal()}
    rows = catalog.overview(EquipmentModel.objects.filter(pk__in=ids))
    if len(rows) < 2:
        messages.error(request, "Bitte in der Liste mindestens zwei Modelle markieren.")
        return redirect("inventory:model_list")
    rows.sort(key=lambda row: -row.parts)
    context: dict[str, Any] = {"rows": rows, "target": chosen.get("ziel", "")}
    models = {str(row.model.pk): row.model for row in rows}
    target = models.pop(context["target"], None)
    if request.method != "POST" or target is None or "back" in request.POST:
        pictures = photos.model_photos(row.model.pk for row in rows)
        context |= {
            "with_photo": set(pictures),
            "error": "Bitte ein Modell auswählen." if request.method == "POST" else "",
        }
        return render(request, "inventory/model_merge.html", context)
    planned = catalog.merge_plan(target, list(models.values()))
    if _confirmed(request, planned) is not None:
        messages.success(request, f"Zusammengeführt. Geänderte Teile: {planned.parts}.")
        return redirect("inventory:model_detail", pk=target.pk)
    context |= {"model": target, "plan": planned}
    return render(request, "inventory/model_confirm.html", context)


@requires(Right.MANAGE_PARTS)
@require_POST
def model_gal_add(request: HttpRequest, pk: int) -> HttpResponse:
    """GAL für alle Teile des Modells: neu, oder eine, die schon an einzelnen Teilen hängt.

    Die vorhandene wird mit einem Klick gewählt; vorher fragt eine Seite nach, denn von den Teilen
    lässt sich eine GAL nicht wieder entfernen.
    """
    model = get_object_or_404(EquipmentModel, pk=pk)
    actor = _actor(request)
    wanted = request.POST.get("dokument", "")
    if wanted.isdecimal() and model.documents.filter(pk=int(wanted)).exists():
        messages.info(request, "Die GAL gilt schon für das Modell.")
        return redirect("inventory:model_detail", pk=model.pk)
    offered = {str(document.pk): (document, n) for document, n in catalog.part_documents(model)}
    document, held = offered.get(wanted, (None, 0))
    if document is not None and "confirm" not in request.POST:
        parts = {component.part_id for component in catalog.components_in_stock([model])}
        context = {"model": model, "document": document, "missing": len(parts) - held}
        return render(request, "inventory/model_gal_confirm.html", context)
    form = GalRequiredForm(request.POST, request.FILES)
    if document is None and not form.is_valid():
        return _detail(request, model, form)
    try:
        with transaction.atomic():
            document = document or store_gal(form, f"GAL {model}"[:200], actor)
            assert document is not None  # noqa: S101 – GalRequiredForm verlangt eine GAL
            added = catalog.add_document(model, document, actor=actor)
    except InventoryError as error:
        form.add_error(None, str(error))
        return _detail(request, model, form)
    messages.success(
        request, f"GAL „{document.title}“ gilt für das Modell. Teile, die sie neu haben: {added}."
    )
    return redirect("inventory:model_detail", pk=model.pk)


@requires(Right.MANAGE_PARTS)
@require_POST
def model_gal_remove(request: HttpRequest, pk: int) -> HttpResponse:
    """Neue Teile bekommen die GAL nicht mehr; vorhandene behalten sie."""
    model = get_object_or_404(EquipmentModel, pk=pk)
    wanted = request.POST.get("dokument", "")
    document = Document.objects.filter(pk=int(wanted)).first() if wanted.isdecimal() else None
    if document is not None:
        catalog.remove_document(model, document, actor=_actor(request))
        messages.success(request, f"GAL „{document.title}“ gilt nicht mehr für neue Teile.")
    return redirect("inventory:model_detail", pk=model.pk)


@requires(Right.MANAGE_PARTS)
@require_POST
def model_delete(request: HttpRequest, pk: int) -> HttpResponse:
    model = get_object_or_404(EquipmentModel, pk=pk)
    try:
        catalog.delete_model(model, actor=_actor(request))
    except InventoryError as error:
        messages.error(request, str(error))
        return redirect("inventory:model_detail", pk=model.pk)
    messages.success(request, f"Modell {model} gelöscht.")
    return redirect("inventory:model_list")
