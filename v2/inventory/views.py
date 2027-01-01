"""Stammdaten im Browser: Liste, Detail, anlegen, bearbeiten, GAL, Sperren (Parität 1–4, 21).

Rechte (Rechtetabelle): Liste und Detail sieht jede angemeldete Rolle (keine Personendaten),
anlegen ab Trainer/Materialwart, sperren ab Verleiher, entsperren und „keine PSA“ nur mit
gültiger Sachkunde. Die Regeln selbst prüfen die Dienste in `inventory.services`.
"""

import io
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, QuerySet
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, QueryDict
from django.http.response import HttpResponseBase
from django.shortcuts import get_object_or_404, redirect, render, resolve_url
from django.utils import timezone
from django.utils.cache import patch_cache_control, patch_vary_headers
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.confirm import requires_yubikey
from accounts.models import User
from accounts.rights import Right, has_right, requires
from core.photo_files import MAX_PHOTOS
from inspections.services import next_inspection_due
from inventory import (
    damage_photos,
    documents,
    export,
    labels,
    listing,
    lock_digest,
    photos,
    unsure_mail,
)
from inventory.damage_photo_views import take_uploads
from inventory.forms import (
    CommentForm,
    ComponentEditFormSet,
    ComponentForm,
    ComponentFormSet,
    GalForm,
    GalRequiredForm,
    PartEditForm,
    PartOptionsForm,
    ProductForm,
    SystemForm,
    lock_ppe_fields,
)
from inventory.models import (
    Component,
    Document,
    EquipmentModel,
    EventKind,
    LockDigestRun,
    Part,
    PartEvent,
    PartStatus,
    Photo,
    normalize_ei,
)
from inventory.services import (
    LOCK_STORAGE,
    InventoryError,
    attach_document,
    create_product,
    create_system,
    link_document,
    lock_models,
    record_event,
    rename_part,
    search_parts,
    store_document_file,
    switched_models,
    update_component,
)
from inventory.timeline import actor_name, timeline
from mailer.digests import MAX_RECIPIENTS, DigestError

COMPONENTS = "bauteile"
# So viele Einträge der Zeitleiste stehen neben der Teileliste, alle auf der Teileseite (#289).
RECENT_ENTRIES = 5


def _actor(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return request.user


def _parts() -> QuerySet[Part]:
    return Part.objects.prefetch_related(
        Prefetch("components", queryset=Component.objects.order_by("position")), "events"
    ).order_by("name", "id")


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def part_list(request: HttpRequest) -> HttpResponse:
    """Tabelle mit Belegung und Filtern (#289); Rechenweg und Zählung in `inventory.listing`."""
    found = listing.build(request.GET.dict())
    show_photos = _actor(request).show_photos
    by_part = photos.photos_for(row.part for row in found.rows) if show_photos else {}
    context = {
        "listing": found,
        "rows": [
            {"row": row, "part": row.part, "photo": by_part.get(row.part.pk)} for row in found.rows
        ],
        "axis": found.axis,
        "may_create": has_right(request.user, Right.MANAGE_PARTS),
        "may_inspect": has_right(request.user, Right.INSPECT),
        "may_stocktake": has_right(request.user, Right.STOCKTAKE),
    }
    return render(request, "inventory/part_list.html", context)


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def part_archive(request: HttpRequest) -> HttpResponse:
    """Parität 10: ausgesonderte Teile, neueste zuerst, mit Datum und Grund.

    Wer ausgesondert hat, sehen Rollen ab Verleiher (Felix, 22.10.2026). Historie und
    Haftungsausschluss stehen auf der Teileseite.
    """
    query = request.GET.get("q", "").strip()
    with_names = has_right(request.user, Right.LEND)
    events = (
        PartEvent.objects.filter(kind=EventKind.RETIRED, part__in=search_parts(_parts(), query))
        .select_related("part", "actor")
        .prefetch_related(
            Prefetch("part__components", queryset=Component.objects.order_by("position"))
        )
        .order_by("-at", "-id")
    )
    rows = [
        {
            "part": event.part,
            "at": event.at,
            "reason": event.comment,
            "actor": actor_name(event.actor, "Altsystem") if with_names else "",
        }
        for event in events
    ]
    return render(
        request,
        "inventory/part_archive.html",
        {"rows": rows, "query": query, "with_names": with_names},
    )


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def part_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """Teileseite; auf eine htmx-Anfrage nur die Einzelheiten neben der Teileliste (#289)."""
    part = get_object_or_404(_parts(), pk=pk)
    if request.headers.get("HX-Request") == "true":
        response = render(request, "inventory/_part_panel.html", _panel_context(request, part))
    else:
        response = render(request, "inventory/part_detail.html", _page_context(request, part))
    # Mit „Zurück“ zeigt der Browser den Ausschnitt sonst als ganze Seite.
    patch_vary_headers(response, ["HX-Request"])
    return response


def _part_context(request: HttpRequest, part: Part) -> dict[str, Any]:
    """Was Teileseite und Einzelheiten gemeinsam zeigen und erlauben."""
    status = part.status()
    user = request.user
    return {
        "part": part,
        "photo": photos.photos_for([part]).get(part.pk) if _actor(request).show_photos else None,
        "timeline": timeline(part, with_names=has_right(user, Right.LEND)),
        "documents": part.documents.order_by("title"),
        "may_lock": status not in (PartStatus.LOCKED, PartStatus.RETIRED)
        and has_right(user, Right.LOCK),
        "may_unlock": status == PartStatus.LOCKED and has_right(user, Right.INSPECT),
        "may_edit": status != PartStatus.RETIRED and has_right(user, Right.MANAGE_PARTS),
        "may_usage_log": has_right(user, Right.MANAGE_PARTS),
        "may_ppe_documents": has_right(user, Right.PPE_DOCUMENTS),
        "may_lend": status != PartStatus.RETIRED and has_right(user, Right.LEND),
    }


def _panel_context(request: HttpRequest, part: Part) -> dict[str, Any]:
    context = _part_context(request, part)
    return {
        **context,
        "row": listing.rows_for([part])[0],
        "lock": part.current_lock() if not part.is_retired() else None,
        "recent": context["timeline"][:RECENT_ENTRIES],
    }


def _page_context(request: HttpRequest, part: Part) -> dict[str, Any]:
    status = part.status()
    may_manage = has_right(request.user, Right.MANAGE_PARTS)
    context = {
        **_part_context(request, part),
        "photo_targets": photos.model_targets(part) if _actor(request).show_photos else [],
        "may_add_photo": status != PartStatus.RETIRED and may_manage,
        "may_delete_photo": may_manage,
        "status": status,
        "next_due": next_inspection_due(part),
        "no_ppe": part.has_no_ppe(),
        "max_photos": MAX_PHOTOS,
        "may_inspect": status != PartStatus.RETIRED and has_right(request.user, Right.INSPECT),
        "comment_form": CommentForm(),
        "lock_storage": LOCK_STORAGE,
    }
    if may_manage:
        context["equipment_models"] = EquipmentModel.objects.filter(
            components__part=part
        ).distinct()
    if context["may_lock"]:
        context["drafts"] = damage_photos.drafts(_actor(request), [part]).get(part.pk, [])
    return context


# --- Fotos (#216) ---


def _photo_response(pk: int, field: str) -> FileResponse:
    photo = get_object_or_404(Photo, pk=pk)
    try:
        content = getattr(photo, field).open("rb")
    except FileNotFoundError as error:
        # Z. B. nach einer Wiederherstellung: Die Datei kam erst nach der letzten Sicherung dazu.
        raise Http404("Die Fotodatei fehlt.") from error
    response = FileResponse(content, content_type="image/jpeg")
    # Ein neues Foto hat eine neue Adresse; Fotos zeigen nur Ausrüstung.
    patch_cache_control(response, private=True, max_age=24 * 60 * 60)
    return response


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def photo_small(request: HttpRequest, pk: int) -> FileResponse:
    return _photo_response(pk, "thumbnail")


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def photo_large(request: HttpRequest, pk: int) -> FileResponse:
    return _photo_response(pk, "image")


def _photo_page(part: Part) -> HttpResponse:
    return redirect(f"{resolve_url('inventory:part_detail', pk=part.pk)}#foto")


def _photo_target(part: Part, value: str) -> Component | None:
    """Wofür das Foto gilt: None für das Teil selbst, sonst das Bauteil mit dem Modell."""
    if value == "teil":
        return None
    for target in photos.model_targets(part):
        if value == f"modell-{target.component.pk}":
            return target.component
    raise InventoryError("Bitte angeben, wofür das Foto gilt.")


@requires(Right.MANAGE_PARTS)
@require_POST
def part_photo_save(request: HttpRequest, pk: int) -> HttpResponse:
    """Foto hochladen; ersetzt ein vorhandenes für dasselbe Ziel (Teil oder Modell)."""
    part = get_object_or_404(_parts(), pk=pk)
    # Zwei Felder gleichen Namens: Datei wählen oder Kamera; das leere fällt weg.
    upload = next((file for file in request.FILES.getlist("foto") if file.size), None)
    try:
        component = _photo_target(part, request.POST.get("gilt", ""))
        if upload is None:
            raise InventoryError("Bitte ein Foto auswählen oder aufnehmen.")
        if (upload.size or 0) > photos.MAX_BYTES:
            raise InventoryError(f"Das Foto ist größer als {photos.MAX_BYTES // 2**20} MB.")
        photos.save_photo(
            part,
            upload.read(),
            upload.name or "Die Datei",
            component=component,
            actor=_actor(request),
        )
    except InventoryError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Foto gespeichert.")
    return _photo_page(part)


@requires(Right.MANAGE_PARTS)
@require_POST
def part_photo_delete(request: HttpRequest, pk: int) -> HttpResponse:
    """Eigenes Foto oder Modellfoto löschen; auch bei ausgesonderten Teilen."""
    part = get_object_or_404(_parts(), pk=pk)
    value = request.POST.get("foto", "")
    photo = Photo.objects.filter(pk=int(value)).first() if value.isdecimal() else None
    try:
        if photo is None:
            raise InventoryError("Dieses Foto gibt es nicht mehr.")
        photos.delete_photo(part, photo, actor=_actor(request))
    except InventoryError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Foto gelöscht.")
    return _photo_page(part)


# --- Anlegen ---


def store_gal(form: GalForm, default_title: str, actor: User) -> Document | None:
    """Speichert die GAL aus dem Formular (Datei nur einmal) oder legt den Link an."""
    data = form.cleaned_data
    title = data["gal_title"].strip() or default_title
    upload = data.get("gal_file")
    if upload is not None:
        return store_document_file(upload.read(), upload.name, title=title, actor=actor)
    if data.get("gal_url"):
        return link_document(data["gal_url"], title=title, actor=actor)
    return None


def _finish(part: Part, options: PartOptionsForm, actor: User) -> None:
    """GAL anhängen und ggf. „keine PSA“ setzen; Fehler brechen die ganze Anlage ab."""
    document = store_gal(options, f"GAL {part.name}", actor)
    if document is not None:
        attach_document([part], document, actor=actor)
    if options.cleaned_data["no_ppe"]:
        record_event(part, EventKind.NO_PPE_SET, actor=actor)


def _create(request: HttpRequest, options: PartOptionsForm, build: Any) -> Part | None:
    """Legt das Teil in einer Transaktion an; bei Fehlern landet die Meldung im Formular."""
    actor = _actor(request)
    if options.cleaned_data["no_ppe"] and not has_right(actor, Right.PPE_FIELDS):
        options.add_error("no_ppe", "„keine PSA“ setzen geht nur mit gültiger Sachkunde.")
        return None
    try:
        with transaction.atomic():
            part: Part = build(actor)
            _finish(part, options, actor)
    except (InventoryError, PermissionDenied) as error:
        options.add_error(None, str(error))
    except IntegrityError:
        # Gleichzeitig vergeben: der Datenbank-Index ist die letzte Sicherung.
        options.add_error(None, "Eine EI ist inzwischen vergeben. Bitte prüfen.")
    else:
        return part
    return None


@requires(Right.MANAGE_PARTS)
@require_http_methods(["GET", "POST"])
def product_create(request: HttpRequest) -> HttpResponse:
    """Parität 1: Produkt mit 9 Feldern, GAL und „keine PSA“; EI Pflicht und eindeutig."""
    form = ProductForm(request.POST or None)
    component = ComponentForm(request.POST or None, prefix="bauteil")
    options = PartOptionsForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid() and component.is_valid() and options.is_valid():
        part = _create(
            request,
            options,
            lambda actor: create_product(
                component.values(), name=form.cleaned_data["name"].strip() or None, actor=actor
            ),
        )
        if part is not None:
            messages.success(request, f"{part} angelegt; verleihbar nach der ersten PSA-Prüfung.")
            return redirect("inventory:part_detail", pk=part.pk)
    context = {"form": form, "component": component, "options": options}
    return render(request, "inventory/product_form.html", context)


@requires(Right.MANAGE_PARTS)
@require_http_methods(["GET", "POST"])
def system_create(request: HttpRequest) -> HttpResponse:
    """Parität 2: System mit beliebig vielen Bauteilen (Altsystem: fest 3)."""
    form = SystemForm(request.POST or None)
    components = ComponentFormSet(request.POST or None, prefix=COMPONENTS)
    options = PartOptionsForm(request.POST or None, request.FILES or None)
    if (
        request.method == "POST"
        and form.is_valid()
        and components.is_valid()
        and options.is_valid()
    ):
        part = _create(
            request,
            options,
            lambda actor: create_system(
                form.cleaned_data["name"].strip(),
                [row.values() for row in components.forms if row.has_changed()],
                actor=actor,
            ),
        )
        if part is not None:
            messages.success(request, f"{part} angelegt; verleihbar nach der ersten PSA-Prüfung.")
            return redirect("inventory:part_detail", pk=part.pk)
    context = {"form": form, "components": components, "options": options}
    return render(request, "inventory/system_form.html", context)


@requires(Right.MANAGE_PARTS)
@require_GET
def system_component_row(request: HttpRequest) -> HttpResponse:
    """htmx: eine weitere leere Bauteilzeile; der Zähler des Formsets steigt mit (out of band).

    Bei voller Zahl kommt nur ein Hinweis: Eine weitere Zeile hätte dieselben Feldnamen wie die
    letzte und würde sie beim Absenden ersetzen (#274).
    """
    limit = ComponentFormSet.max_num
    try:
        index = int(request.GET.get(f"{COMPONENTS}-TOTAL_FORMS", ""))
    except ValueError:
        index = ComponentFormSet.min_num + ComponentFormSet.extra
    if index >= limit:
        return render(request, "inventory/_component_limit.html", {"limit": limit})
    index = max(0, index)
    row = ComponentForm(prefix=f"{COMPONENTS}-{index}")
    context = {"row": row, "number": index + 1, "total": index + 1, "prefix": COMPONENTS}
    return render(request, "inventory/_component_row.html", context)


# --- Sperren und Entsperren ---


def _event(
    request: HttpRequest, pk: int, kind: EventKind, done: str
) -> tuple[HttpResponse, PartEvent | None]:
    """Vorgang erfassen; zurück zur Teileseite, dazu der Vorgang, wenn es geklappt hat."""
    part = get_object_or_404(Part, pk=pk)
    back = redirect("inventory:part_detail", pk=part.pk)
    form = CommentForm(request.POST)
    if not form.is_valid():
        messages.error(request, f"„{kind.label}“ braucht einen Kommentar.")
        return back, None
    comment = form.cleaned_data["comment"]
    try:
        event = record_event(part, kind, actor=_actor(request), comment=comment)
    except InventoryError as error:
        messages.error(request, str(error))
        return back, None
    messages.success(request, f"{part} {done}.")  # Sperrlager-Hinweis steht auf der Seite
    return back, event


@requires(Right.LOCK)
@require_POST
def part_lock(request: HttpRequest, pk: int) -> HttpResponse:
    """Sperren: jede Rolle ab Verleiher, jederzeit, mit Pflichtkommentar, auf Wunsch mit Foto.

    Die Sperre hängt nie am Foto (#220): Scheitert eins, gibt es dazu nur eine Meldung.
    """
    part = get_object_or_404(Part, pk=pk)
    problems = take_uploads(request, part)
    response, event = _event(request, pk, EventKind.LOCKED, "gesperrt")
    if event is not None:
        problems.append(damage_photos.attach(part, actor=_actor(request)))
    for problem in filter(None, problems):
        messages.warning(request, problem)
    return response


@requires(Right.INSPECT)
@require_POST
def part_unlock(request: HttpRequest, pk: int) -> HttpResponse:
    """Entsperren: nur mit gültiger Sachkunde, mit Pflichtkommentar."""
    response, _ = _event(request, pk, EventKind.UNLOCKED, "entsperrt")
    return response


# --- Bearbeiten (Parität 3) ---


def _edit_forms(part: Part, data: QueryDict | None, *, may_ppe: bool) -> tuple[PartEditForm, Any]:
    initial = {"name": part.name, "no_ppe": part.has_no_ppe()}
    form = PartEditForm(data, initial=initial)
    if not may_ppe:
        form.fields["no_ppe"].disabled = True
    components = ComponentEditFormSet(
        data, prefix=COMPONENTS, queryset=part.components.order_by("position")
    )
    if not may_ppe:
        lock_ppe_fields(components)
    return form, components


def _shown(value: Any) -> str:
    if value in (None, ""):
        return "–"
    if value is True:
        return "ja"
    if value is False:
        return "nein"
    if hasattr(value, "strftime"):
        return str(value.strftime("%d.%m.%Y"))
    return str(value)


def _changes(form: PartEditForm, components: Any) -> list[dict[str, str]]:
    """Was sich ändern würde, für die Bestätigung: Bereich, Feld, alt, neu."""
    rows = []
    for name in form.own_changes():
        rows.append(
            {
                "where": "Teil",
                "field": str(form.fields[name].label),
                "old": _shown(form.initial.get(name)),
                "new": _shown(form.cleaned_data[name]),
            }
        )
    for row in components:
        for name in row.own_changes():
            rows.append(
                {
                    "where": f"Bauteil {row.initial.get('ei') or row.instance.pk}",
                    "field": str(row.fields[name].label),
                    "old": _shown(row.initial.get(name)),
                    "new": _shown(row.cleaned_data[name]),
                }
            )
    return rows


def _conflicts(form: PartEditForm, components: Any) -> list[str]:
    """Selbst geänderte Felder, die inzwischen auch jemand anderes geändert hat (#271)."""
    return [
        str(edited.fields[name].label)
        for edited in (form, *components)
        for name in edited.conflicts()
    ]


def _on_current_state(posted: QueryDict, form: PartEditForm, components: Any) -> QueryDict:
    """Dieselben Eingaben, bezogen auf den gespeicherten Stand statt auf den beim Öffnen."""
    data = posted.copy()
    for edited in (form, *components):
        for name, value in edited.on_current_state().items():
            data[name] = value
    return data


def _apply(part: Part, form: PartEditForm, components: Any, actor: User) -> None:
    """Speichert die eigenen Änderungen in einer Transaktion; die Dienste prüfen die Rechte."""
    changed = [
        (
            Component.objects.get(pk=row.instance.pk, part=part),
            {name: row.cleaned_data[name] for name in own},
        )
        for row in components
        if (own := row.own_changes())
    ]
    with transaction.atomic():
        # Alle Modelle vor dem ersten Eintrag in die Hash-Kette, siehe `lock_models`.
        lock_models(key for original, own in changed for key in switched_models(original, own))
        if "name" in form.own_changes():
            rename_part(part, form.cleaned_data["name"], actor=actor)
        for original, own in changed:
            update_component(original, actor=actor, **own)
        if "no_ppe" in form.own_changes():
            kind = EventKind.NO_PPE_SET if form.cleaned_data["no_ppe"] else EventKind.NO_PPE_CLEARED
            record_event(part, kind, actor=actor)


@requires(Right.MANAGE_PARTS)
@require_http_methods(["GET", "POST"])
@transaction.atomic
def part_edit(request: HttpRequest, pk: int) -> HttpResponse:
    """Parität 3: bearbeiten mit Bestätigung; PSA-relevante Felder nur mit Sachkunde.

    „Nächste Prüfung“ ist hier nicht änderbar; sie setzt nur eine Prüfung.

    Gespeichert wird nur, was die Person selbst geändert hat (#271). Hat jemand anderes
    inzwischen dasselbe Feld geändert, fragt die Bestätigungsseite mit dem neuen Stand noch einmal.
    """
    if request.method == "POST":  # Zwischen Vergleich und Speichern ändert sich nichts mehr.
        list(Part.objects.select_for_update().filter(pk=pk))
        list(Component.objects.select_for_update().filter(part_id=pk).order_by("pk"))
    part = get_object_or_404(Part, pk=pk)
    if part.is_retired():
        messages.error(request, f"{part} ist ausgesondert; Änderungen sind nicht möglich.")
        return redirect("inventory:part_detail", pk=part.pk)
    may_ppe = has_right(request.user, Right.PPE_FIELDS)
    form, components = _edit_forms(part, request.POST or None, may_ppe=may_ppe)
    context: dict[str, Any] = {
        "part": part,
        "form": form,
        "components": components,
        "may_ppe": may_ppe,
    }
    if request.method == "POST" and form.is_valid() and components.is_valid():
        changes = _changes(form, components)
        if not changes:
            messages.info(request, "Keine Änderungen.")
            return redirect("inventory:part_detail", pk=part.pk)
        conflicts = _conflicts(form, components)
        if "confirm" not in request.POST or conflicts:
            current = _on_current_state(request.POST, form, components)
            shown = _edit_forms(part, current, may_ppe=may_ppe)
            context |= {"form": shown[0], "components": shown[1]}
            if "back" in request.POST:
                return render(request, "inventory/part_edit.html", context)
            context |= {"changes": changes, "conflicts": conflicts}
            return render(request, "inventory/part_edit_confirm.html", context)
        try:
            _apply(part, form, components, _actor(request))
        except (InventoryError, PermissionDenied) as error:
            messages.error(request, str(error))
        except IntegrityError:
            messages.error(request, "Eine EI ist inzwischen vergeben. Bitte prüfen.")
        else:
            messages.success(request, f"Änderungen an {part} gespeichert.")
            return redirect("inventory:part_detail", pk=part.pk)
    return render(request, "inventory/part_edit.html", context)


# --- GAL (Parität 4, 21) ---


@requires(Right.MANAGE_PARTS)
@require_http_methods(["GET", "POST"])
def gal_assign(request: HttpRequest) -> HttpResponse:
    """Parität 4: eine GAL an mehrere markierte Teile; die Datei wird nur einmal gespeichert."""
    ids = [int(value) for value in request.GET.getlist("teil") if value.isdigit()]
    ids += [int(value) for value in request.POST.getlist("teil") if value.isdigit()]
    parts = list(_parts().filter(pk__in=ids))
    if not parts:
        messages.error(request, "Bitte in der Liste mindestens ein Teil markieren.")
        return redirect("inventory:part_list")
    form = GalRequiredForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        actor = _actor(request)
        try:
            with transaction.atomic():
                document = store_gal(form, "GAL", actor)
                assert document is not None  # noqa: S101 – GalRequiredForm verlangt eine GAL
                added = attach_document(parts, document, actor=actor)
        except InventoryError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"GAL „{document.title}“ an {added} Teil(e) angehängt.")
            return redirect("inventory:part_list")
    return render(request, "inventory/gal_assign.html", {"form": form, "parts": parts})


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def document_open(request: HttpRequest, pk: int) -> HttpResponseBase:
    """Parität 21: GAL direkt im Browser, auf jedem Gerät; Links führen zum Hersteller."""
    document = get_object_or_404(Document, pk=pk)
    if document.url:
        return redirect(document.url)
    response = FileResponse(
        document.file.open("rb"),
        content_type="application/pdf",
        as_attachment=False,
        filename=f"{slugify(document.title) or 'gal'}.pdf",
    )
    # Das PDF läuft ohne Skripte und Formulare, auch wenn eine Datei welche enthielte.
    response["Content-Security-Policy"] = "sandbox; default-src 'none'; object-src 'self'"
    response["X-Content-Type-Options"] = "nosniff"
    return response


# --- Export (Parität 11) ---


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def part_export(request: HttpRequest) -> HttpResponse:
    """Parität 11: alle oder markierte Teile als CSV oder PDF, ohne Personendaten."""
    kind = request.GET.get("format", "csv")
    if kind not in ("csv", "pdf"):
        kind = "csv"
    ids = [int(value) for value in request.GET.getlist("teil") if value.isdigit()]
    marked = bool(ids)
    with_retired = marked or request.GET.get("ausgesondert") == "1"
    parts = export.parts_for_export(ids if marked else None, with_retired=with_retired)
    data = export.rows(parts)
    stand = timezone.localdate()
    if kind == "pdf":
        title = "Teileliste (markierte Teile)" if marked else "Teileliste"
        content = export.to_pdf(data, title=title, stand=f"{stand:%d.%m.%Y}")
        content_type = "application/pdf"
    else:
        content = export.to_csv(data)
        content_type = "text/csv; charset=utf-8"
    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="teileliste-{stand:%Y-%m-%d}.{kind}"'
    return response


# --- PDF-Dokumente je Teil (Parität 5) ---


def _document(request: HttpRequest, pk: int, kind: documents.DocumentKind) -> FileResponse:
    part = get_object_or_404(Part, pk=pk)
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    content = documents.render(kind, part, user=request.user)
    return FileResponse(
        io.BytesIO(content),
        as_attachment=True,
        filename=documents.filename(kind, part),
        content_type="application/pdf",
    )


@requires(Right.MANAGE_PARTS)
@require_GET
def part_usage_log(request: HttpRequest, pk: int) -> FileResponse:
    """Leere Einsatzdokumentation mit dem Verein als Besitzer."""
    return _document(request, pk, documents.DocumentKind.USAGE_LOG)


@requires(Right.PPE_DOCUMENTS)
@require_GET
def part_data_sheet(request: HttpRequest, pk: int) -> FileResponse:
    """PSA-Produktdatenblatt mit Stempel der erzeugenden Person (nur mit Sachkunde)."""
    return _document(request, pk, documents.DocumentKind.DATA_SHEET)


@requires(Right.PPE_DOCUMENTS)
@require_GET
def part_disclaimer(request: HttpRequest, pk: int) -> FileResponse:
    """Haftungsausschluss mit Name und Stempel der erzeugenden Person (nur mit Sachkunde)."""
    return _document(request, pk, documents.DocumentKind.DISCLAIMER)


# --- QR-Etiketten (#14) ---


@requires(Right.MANAGE_PARTS)
@require_GET
def part_labels(request: HttpRequest) -> HttpResponse:
    """Etiketten für markierte Teile oder für alle (ohne ausgesonderte) als PDF."""
    ids = [int(value) for value in request.GET.getlist("teil") if value.isdigit()]
    parts = _parts()
    if ids:
        parts = parts.filter(pk__in=ids)
    raw = request.GET.get("start", "1")
    start = int(raw) if raw.isdigit() else 1
    content = labels.render(labels.entries(parts), start=start)
    response = HttpResponse(content, content_type="application/pdf")
    stamp = timezone.localdate()
    response["Content-Disposition"] = f'attachment; filename="qr-etiketten-{stamp:%Y-%m-%d}.pdf"'
    return response


@requires(Right.VIEW_AVAILABILITY)
@require_GET
def scan_target(request: HttpRequest, ei: str) -> HttpResponse:
    """Ziel des QR-Codes: zur Teileseite; unbekannte und ausgesonderte EI werden abgewiesen."""
    component = Component.objects.select_related("part").filter(ei_key=normalize_ei(ei)).first()
    if component is None:
        return render(
            request, "inventory/scan_unknown.html", {"ei": ei, "retired": False}, status=404
        )
    if component.part.is_retired():
        return render(
            request,
            "inventory/scan_unknown.html",
            {"ei": ei, "retired": True, "part": component.part},
            status=410,
        )
    return redirect("inventory:part_detail", component.part.pk)


@requires(Right.LOCK_DIGEST)
@requires_yubikey
@require_http_methods(["GET", "POST"])
def lock_digest_settings(request: HttpRequest) -> HttpResponse:
    """Sammelmail zu neuen Sperren (#141): Schalter und Empfänger, nur mit YubiKey."""
    setting = lock_digest.current()
    error = ""
    on = setting.enabled if setting else False
    text = "\n".join(setting.recipients) if setting else ""
    if request.method == "POST":
        on = request.POST.get("an") == "on"
        text = request.POST.get("empfaenger", "")
        try:
            lock_digest.configure(on, text.splitlines(), actor=_actor(request))
        except DigestError as problem:
            error = str(problem)
        else:
            state = "an" if on else "aus"
            messages.success(request, f"Sammelmail zu Sperren {state}, Empfänger gespeichert.")
            return redirect("inventory:lock_digest_settings")
    context = {
        "setting": setting,
        "on": on,
        "text": text,
        "error": error,
        "maximum": MAX_RECIPIENTS,
        "runs": LockDigestRun.objects.all()[:10],
        "unsure": unsure_mail.current(),
        "has_recipients": bool(setting and setting.recipients),
    }
    return render(request, "inventory/lock_digest_settings.html", context)


@requires(Right.LOCK_DIGEST)
@requires_yubikey
@require_POST
def unsure_mail_settings(request: HttpRequest) -> HttpResponse:
    """Schalter der Sofort-Mail bei „Unsicher“ (#234), nur mit YubiKey."""
    on = request.POST.get("sofort") == "on"
    try:
        unsure_mail.configure(on, actor=_actor(request))
    except DigestError as problem:
        messages.error(request, str(problem))
    else:
        messages.success(request, f"Sofort-Mail bei „Unsicher“ {'an' if on else 'aus'}.")
    return redirect("inventory:lock_digest_settings")


@requires(Right.LOCK_DIGEST)
@require_POST
def lock_digest_test(request: HttpRequest) -> HttpResponse:
    """Testmail ohne Inhalt an die eingetragenen Empfänger."""
    try:
        count = lock_digest.send_test(actor=_actor(request))
    except DigestError as problem:
        messages.error(request, str(problem))
    else:
        messages.success(request, f"Testmail an {count} Adresse(n) gesendet.")
    return redirect("inventory:lock_digest_settings")
