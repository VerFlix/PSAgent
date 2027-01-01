"""„Beschädigt“ in der geführten Kurzkontrolle bei der Ausgabe (#230).

Führt in die vorhandene Sperre: dieselben Gründe wie bei „Schaden melden“ (`counter.damage`), auf
Wunsch mit Foto (#220). Gesperrt wird nur das gewählte Teil; der Vorgang geht ohne es weiter, die
Antworten zu den übrigen bleiben. Abgemeldet wird erst nach der Ausgabe.
"""

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from accounts.rights import Right, requires
from core.photo_files import MAX_PHOTOS
from counter.cart import load
from counter.damage import DamageError, lock_comment
from counter.forms import DamageForm
from counter.unsure import finding, go_on, in_cart
from counter.views import _actor
from inventory import damage_photos
from inventory.damage_photo_views import take_uploads
from inventory.models import EventKind, Part
from inventory.photos import photos_for
from inventory.services import LOCK_STORAGE, InventoryError, record_event
from lending.models import QuickCheckAnswer


@requires(Right.LOCK)
@require_http_methods(["GET", "POST"])
def checkout_damaged(request: HttpRequest, pk: int) -> HttpResponse:
    """Ein beschädigtes Teil der laufenden Ausgabe sperren und ohne es weitermachen."""
    cart = load(request)
    if not in_cart(cart, pk):
        messages.error(request, "Dieses Teil gehört nicht mehr zur laufenden Ausgabe.")
        return redirect("counter:checkout_sign")
    part = get_object_or_404(Part.objects.prefetch_related("components"), pk=pk)
    actor = _actor(request)
    damage = DamageForm(
        request.POST or None,
        initial={"comment": finding(request, cart, part, QuickCheckAnswer.DAMAGED)},
    )
    photo_errors = take_uploads(request, part) if request.method == "POST" else []
    problem = ""
    if request.method == "POST" and damage.is_valid():
        data = damage.cleaned_data
        try:
            text = lock_comment(data["reason"], data["comment"], comment_required=True)
            record_event(part, EventKind.LOCKED, actor=actor, comment=text)
        except DamageError as error:
            problem = str(error)
        except InventoryError as error:  # inzwischen schon gesperrt oder ausgesondert
            messages.error(request, str(error))
            return go_on(request, pk, QuickCheckAnswer.DAMAGED)
        else:
            messages.success(request, f"Gesperrt: {part.name}. {LOCK_STORAGE}")
            for missing in filter(None, [*photo_errors, damage_photos.attach(part, actor=actor)]):
                messages.warning(request, f"Gesperrt, aber ohne dieses Foto: {missing}")
            return go_on(request, pk, QuickCheckAnswer.DAMAGED)
    context = {
        "part": part,
        "photo": photos_for([part]).get(part.pk),
        "drafts": damage_photos.drafts(actor, [part]).get(part.pk, []),
        "photo_errors": photo_errors,
        "max_photos": MAX_PHOTOS,
        "damage": damage,
        "problem": problem,
    }
    status = 400 if request.method == "POST" else 200
    return render(request, "counter/damaged.html", context, status=status)
