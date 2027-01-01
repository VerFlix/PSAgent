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
from counter.cart import Cart, change, load
from counter.damage import DamageError, lock_comment
from counter.forms import DamageForm
from counter.views import _actor, _int, _line_of, _reserved
from inventory import damage_photos
from inventory.damage_photo_views import take_uploads
from inventory.models import EventKind, Part
from inventory.photos import photos_for
from inventory.services import LOCK_STORAGE, InventoryError, record_event
from lending import guided_check
from lending.models import QuickCheckAnswer


def _in_cart(cart: Cart, pk: int) -> bool:
    if cart.reservation:
        return any(loan.part_id == pk for loan in _reserved(cart))
    return _line_of(cart, pk) is not None


def _go_on(request: HttpRequest, pk: int) -> HttpResponse:
    """Nimmt das Teil aus dem Vorgang. Eine Reservierung bleibt stehen, ausgeben geht nicht mehr."""
    with change(request) as cart:
        line = _line_of(cart, pk)
        if line is not None:
            cart.lines.remove(line)
        # „beschädigt“ galt dem gesperrten Teil; für die übrigen ist der Punkt wieder offen.
        cart.checks = {k: v for k, v in cart.checks.items() if v != QuickCheckAnswer.DAMAGED}
    if cart.reservation or cart.lines:
        return redirect("counter:checkout_sign")
    return redirect("counter:checkout_parts")


def _finding(request: HttpRequest, cart: Cart, part: Part) -> str:
    """Vorschlag für die Beschreibung: die Punkte, bei denen „beschädigt“ angetippt wurde."""
    check = guided_check.for_parts([part], guided_check.read(cart.checks.items()))
    version = _int(request.GET, "kontrolle")
    texts = [text for b in check.blocks if b.version.pk == version for text in b.damaged]
    return f"Kurzkontrolle: {'; '.join(texts)}" if texts else ""


@requires(Right.LOCK)
@require_http_methods(["GET", "POST"])
def checkout_damaged(request: HttpRequest, pk: int) -> HttpResponse:
    """Ein beschädigtes Teil der laufenden Ausgabe sperren und ohne es weitermachen."""
    cart = load(request)
    if not _in_cart(cart, pk):
        messages.error(request, "Dieses Teil gehört nicht mehr zur laufenden Ausgabe.")
        return redirect("counter:checkout_sign")
    part = get_object_or_404(Part.objects.prefetch_related("components"), pk=pk)
    actor = _actor(request)
    damage = DamageForm(request.POST or None, initial={"comment": _finding(request, cart, part)})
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
            return _go_on(request, pk)
        else:
            messages.success(request, f"Gesperrt: {part.name}. {LOCK_STORAGE}")
            for missing in filter(None, [*photo_errors, damage_photos.attach(part, actor=actor)]):
                messages.warning(request, f"Gesperrt, aber ohne dieses Foto: {missing}")
            return _go_on(request, pk)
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
