"""Inventur im Browser (#227): beginnen, scannen, Ergebnis, abbrechen.

Gescannt wird mit dem Handy. `static/js/inventur.js` legt jeden Scan zuerst auf dem Gerät ab und
schickt ihn dann einzeln hierher, bis der Server geantwortet hat; `scan` antwortet ihm mit JSON.
Ohne JavaScript ist es ein gewöhnliches Formular.
"""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from django.contrib import messages
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_GET, require_POST

from accounts.models import User
from accounts.rights import Right, has_right, requires
from counter import kinds
from inventory import photos
from inventory.models import Component, PartStatus
from inventory.sizes import SIZE_CHOICES
from inventory.timeline import actor_name
from lending.models import Loan, LoanStatus
from stocktake import results, services, supplements
from stocktake.models import Stocktake
from stocktake.results import Group
from stocktake.services import Outcome, Scanned, StocktakeError, StocktakeOverError

# Gruppen in der Reihenfolge, in der jemand etwas tun muss: Überschrift und Erklärung.
GROUPS = (
    (Group.MISSING, "Nicht gefunden", "Im System, aber weder gescannt noch ausgeliehen."),
    (
        Group.LENT_BUT_HERE,
        "Im Regal, laut System ausgeliehen",
        "Vermutlich fehlt die Rückgabe. Bitte prüfen und das Teil zurücknehmen.",
    ),
    (
        Group.RETIRED_BUT_HERE,
        "Im Regal, aber ausgesondert",
        "Diese Teile dürfen nicht mehr in den Verleih. Bitte aus dem Regal nehmen.",
    ),
    (Group.LENT, "Laut System ausgeliehen", "Nicht gescannt, und das passt: Sie sind unterwegs."),
    (Group.NEW, "Seit Beginn angelegt", "Noch nicht gescannt; sie gelten nicht als fehlend."),
    (Group.FOUND, "Gefunden", ""),
)


def _actor(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return request.user


def _stocktake(pk: int) -> Stocktake:
    return get_object_or_404(Stocktake.objects.select_related("actor", "end__actor"), pk=pk)


@requires(Right.STOCKTAKE)
@require_GET
def index(request: HttpRequest) -> HttpResponse:
    context: dict[str, Any] = {
        "running": services.current(),
        "past": Stocktake.objects.filter(end__isnull=False).select_related("end__actor"),
        "kinds": kinds.all_kinds(),
        "may_manage": has_right(request.user, Right.MANAGE_STOCKTAKE),
    }
    if has_right(request.user, Right.MANAGE_PARTS):
        context |= {
            "missing_sizes": supplements.without_size(None).count(),
            "labels": supplements.noted_labels(),
        }
    return render(request, "stocktake/index.html", context)


@requires(Right.MANAGE_STOCKTAKE)
@require_POST
def start(request: HttpRequest) -> HttpResponse:
    try:
        created = services.start(actor=_actor(request), kind_code=request.POST.get("art", ""))
    except StocktakeError as error:
        messages.error(request, str(error))
        return redirect("stocktake:index")
    return redirect("stocktake:scan_page", pk=created.pk)


@requires(Right.STOCKTAKE)
@require_GET
def scan_page(request: HttpRequest, pk: int) -> HttpResponse:
    stocktake = _stocktake(pk)
    context: dict[str, Any] = {
        "stocktake": stocktake,
        "over": hasattr(stocktake, "end"),
        "client_id": uuid4(),
        "count": stocktake.scans.count(),
        "sizes": SIZE_CHOICES if has_right(request.user, Right.MANAGE_PARTS) else None,
    }
    return render(request, "stocktake/scan.html", context)


def _client_id(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as error:
        raise StocktakeError("Der Scan hat keine gültige Kennung. Bitte neu scannen.") from error


def _claimed(value: str) -> datetime | None:
    try:
        moment = parse_datetime(value)
    except ValueError:
        return None
    return moment if moment is not None and timezone.is_aware(moment) else None


def _supplement(component: Component, user: User) -> dict[str, str]:
    """Was die Person an diesem Teil ergänzen kann: Adressen für die Knöpfe unter dem Scan."""
    part = component.part
    if part.is_retired():
        return {}
    links = {"label_url": reverse("stocktake:label", args=[part.pk])}
    if has_right(user, Right.MANAGE_PARTS):
        if not component.size and supplements.is_sized(component):
            links["size_url"] = reverse("stocktake:size", args=[component.pk])
        if user.show_photos and not photos.photos_for([part]):
            links["photo_url"] = f"{reverse('inventory:part_detail', args=[part.pk])}#foto"
    return links


def _describe(scanned: Scanned) -> dict[str, str]:
    """Was die Person am Regal zu ihrem Scan liest; `tone` ist die Klasse der Meldung."""
    scan = scanned.scan
    if scan.component is None:
        again = " Schon notiert." if scanned.outcome == Outcome.AGAIN else ""
        return {
            "title": scan.ei,
            "text": f"Nicht im System; steht jetzt auf der Liste dazu.{again}",
            "tone": "warning",
        }
    part = scan.component.part
    title = f"{scan.component.ei} · {part.name}"
    if part.is_retired():
        return {
            "title": title,
            "text": "Ausgesondert! Bitte aus dem Regal nehmen.",
            "tone": "error",
        }
    hints = []
    if scanned.outcome == Outcome.AGAIN:
        at = timezone.localtime(scan.scanned_at)
        hints.append(f"Schon gescannt um {at:%H:%M} Uhr von {actor_name(scan.actor)}.")
    if Loan.objects.filter(part=part, status=LoanStatus.LENT).exists():
        hints.append("Laut System ausgeliehen: Bitte die Rückgabe prüfen.")
    if part.status() == PartStatus.LOCKED:
        hints.append("Gesperrt: gehört ins Sperrlager.")
    warn = len(hints) > (scanned.outcome == Outcome.AGAIN)
    return {
        "title": title,
        "text": " ".join(hints) or "Gefunden.",
        "tone": "warning" if warn else "success",
    }


@requires(Right.STOCKTAKE)
@require_POST
def scan(request: HttpRequest, pk: int) -> HttpResponse:
    """Nimmt einen Scan an. 200: gespeichert; 400: kein Etikett; 409: Inventur beendet."""
    stocktake = _stocktake(pk)
    try:
        scanned = services.scan(
            stocktake,
            request.POST.get("ei", ""),
            _client_id(request.POST.get("client_id", "")),
            actor=_actor(request),
            scanned_at=_claimed(request.POST.get("at", "")),
        )
    except StocktakeError as error:
        status = 409 if isinstance(error, StocktakeOverError) else 400
        answer = {"title": "Nicht gezählt", "text": str(error), "tone": "error"}
    else:
        status = 200
        answer = {**_describe(scanned), "outcome": scanned.outcome.value}
        if scanned.scan.component is not None:
            answer |= _supplement(scanned.scan.component, _actor(request))
    if request.headers.get("Accept") == "application/json":
        return JsonResponse({**answer, "count": stocktake.scans.count()}, status=status)
    level = {"error": messages.ERROR, "warning": messages.WARNING}.get(
        answer["tone"], messages.SUCCESS
    )
    messages.add_message(request, level, f"{answer['title']}: {answer['text']}")
    return redirect("stocktake:scan_page", pk=pk)


@requires(Right.STOCKTAKE)
@require_GET
def result(request: HttpRequest, pk: int) -> HttpResponse:
    stocktake = _stocktake(pk)
    over = hasattr(stocktake, "end")
    context = {"stocktake": stocktake, "over": over}
    if not over:
        found = results.build(stocktake)
        context |= {
            "result": found,
            "groups": [
                {"key": group.value, "title": title, "hint": hint, "rows": found.of(group)}
                for group, title, hint in GROUPS
            ],
            "found": len(found.of(Group.FOUND)),
            "may_manage": has_right(request.user, Right.MANAGE_STOCKTAKE),
        }
    return render(request, "stocktake/result.html", context)


@requires(Right.MANAGE_STOCKTAKE)
@require_POST
def cancel(request: HttpRequest, pk: int) -> HttpResponse:
    stocktake = _stocktake(pk)
    try:
        services.cancel(stocktake, request.POST.get("comment", ""), actor=_actor(request))
    except StocktakeError as error:
        messages.error(request, str(error))
        return redirect("stocktake:result", pk=pk)
    messages.success(request, f"{stocktake} abgebrochen. An den Teilen hat sich nichts geändert.")
    return redirect("stocktake:index")
