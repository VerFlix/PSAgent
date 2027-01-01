"""Antwort „Unsicher“ bei der Ausgabe (#234); bei der Rückgabe steht sie in `counter.returns`.

Wer zweifelt, muss nicht raten: Das Teil wird mit dem festen Grund „unsicher, bitte ansehen“ und
einem Pflichtsatz gesperrt, auf Wunsch mit Foto (#220). Der Vorgang geht ohne dieses Teil weiter;
abgemeldet wird erst nach der Ausgabe. Die Sperre hängt nie am Foto und nie an der Sofort-Mail.
"""

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from accounts.rights import Right, requires
from core.photo_files import MAX_PHOTOS
from counter.cart import Cart, change, load
from counter.forms import UnsureForm
from counter.views import _actor, _int, _line_of, _reserved
from inventory import damage_photos, unsure_mail
from inventory.damage_photo_views import take_uploads
from inventory.lock_reasons import FixedReason, lock_text
from inventory.models import EventKind, Part
from inventory.photos import photos_for
from inventory.services import LOCK_STORAGE, InventoryError, record_event
from lending import guided_check
from lending.models import QuickCheckAnswer


def in_cart(cart: Cart, pk: int) -> bool:
    if cart.reservation:
        return any(loan.part_id == pk for loan in _reserved(cart))
    return _line_of(cart, pk) is not None


def go_on(request: HttpRequest, pk: int, settled: QuickCheckAnswer) -> HttpResponse:
    """Nimmt das Teil aus dem Vorgang. Eine Reservierung bleibt stehen, ausgeben geht nicht mehr."""
    with change(request) as cart:
        line = _line_of(cart, pk)
        if line is not None:
            cart.lines.remove(line)
        # Der Befund galt dem gesperrten Teil; für die übrigen ist der Punkt wieder offen (#230).
        cart.checks = {k: v for k, v in cart.checks.items() if v != settled}
    if cart.reservation or cart.lines:
        return redirect("counter:checkout_sign")
    return redirect("counter:checkout_parts")


def finding(request: HttpRequest, cart: Cart, part: Part, answer: QuickCheckAnswer) -> str:
    """Vorschlag für den Text: die Punkte der Kurzkontrolle mit dieser Antwort (#230)."""
    check = guided_check.for_parts([part], guided_check.read(cart.checks.items()))
    version = _int(request.GET, "kontrolle")
    for block in check.blocks:
        if block.version.pk == version and block.texts(answer):
            return guided_check.finding(block, answer)
    return ""


@requires(Right.LOCK)
@require_http_methods(["GET", "POST"])
def checkout_unsure(request: HttpRequest, pk: int) -> HttpResponse:
    """Ein Teil der laufenden Ausgabe sperren und ohne es weitermachen."""
    cart = load(request)
    if not in_cart(cart, pk):
        messages.error(request, "Dieses Teil gehört nicht mehr zur laufenden Ausgabe.")
        return redirect("counter:checkout_sign")
    part = get_object_or_404(Part.objects.prefetch_related("components"), pk=pk)
    actor = _actor(request)
    form = UnsureForm(
        request.POST or None,
        initial={"comment": finding(request, cart, part, QuickCheckAnswer.UNSURE)},
    )
    photo_errors = take_uploads(request, part) if request.method == "POST" else []
    if request.method == "POST" and form.is_valid():
        text = lock_text(FixedReason.UNSURE, form.cleaned_data["comment"])
        try:
            lock = record_event(part, EventKind.LOCKED, actor=actor, comment=text)
        except InventoryError as error:  # inzwischen schon gesperrt oder ausgesondert
            messages.error(request, str(error))
            return go_on(request, pk, QuickCheckAnswer.UNSURE)
        messages.success(request, f"Gesperrt: {part.name}. {LOCK_STORAGE}")
        for problem in filter(None, [*photo_errors, damage_photos.attach(part, actor=actor)]):
            messages.warning(request, f"Gesperrt, aber ohne dieses Foto: {problem}")
        if problem := unsure_mail.notify([lock]):
            messages.warning(request, problem)
        return go_on(request, pk, QuickCheckAnswer.UNSURE)
    context = {
        "part": part,
        "photo": photos_for([part]).get(part.pk),
        "drafts": damage_photos.drafts(actor, [part]).get(part.pk, []),
        "photo_errors": photo_errors,
        "max_photos": MAX_PHOTOS,
        "form": form,
    }
    status = 400 if request.method == "POST" else 200
    return render(request, "counter/unsure.html", context, status=status)
