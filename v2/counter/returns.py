"""Theke (#127, Teil 2): Rückgabe und Schaden melden.

Festlegung (Felix, 31.10. und 03.11.2026):
- Rückgabe: Liste aller offenen Ausleihen, überfällige zuerst, auch vorzeitige. Die Ausleihe
  wird am gescannten Teil erkannt; Teilrückgabe ist möglich. Pflichten wie am PC
  (Kurzprüfung, Name, Unterschrift; Parität 17). Ein Schaden sperrt das Teil; dafür reicht der
  angetippte Grund, bei „Sonstiges“ braucht es einen Kommentar.
- Schaden melden: Teil wählen, Grund und Pflichtkommentar, sperren (jede Rolle ab Verleiher).
- Unsicher (#234): sperrt nur dieses Teil mit dem festen Grund „unsicher, bitte ansehen“ und einem
  Pflichtsatz; die übrigen sind normal zurück. Bei der Ausgabe: `counter.unsure`.
- In allen Fällen auf Wunsch ein Foto vom Schaden (#220). Die Sperre hängt nie daran: Scheitert
  ein Foto, ist das Teil trotzdem gesperrt und es gibt nur eine Meldung.
- Keine neue Fachlogik: `lending.services.return_loans` und `inventory.services.record_event`.
  Nach jedem Vorgang meldet das Vereinsgerät ab.
"""

from dataclasses import dataclass
from typing import Any

from django.contrib import messages
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from accounts.rights import Right, has_right, requires
from core.photo_files import MAX_PHOTOS
from counter import kinds, stock
from counter.damage import DamageError, lock_comment
from counter.forms import DamageForm, ReturnDamageForm, UnsureForm
from counter.views import _actor, _int, finish
from inventory import damage_photos, unsure_mail
from inventory.damage_photo_views import take_uploads
from inventory.lock_reasons import FixedReason, lock_text, locked_ids
from inventory.models import EventKind, Part
from inventory.photos import photos_for
from inventory.services import LOCK_STORAGE, InventoryError, record_event
from lending import guided_check, services
from lending.forms import ReturnForm
from lending.models import Booking, Loan, LoanStatus
from lending.receipts import ReceiptKind
from lending.services import LendingError
from lending.views import extension_page, extension_text, send_extension_confirmation


def _entry_context() -> dict[str, Any]:
    return {"prefix": kinds.ei_prefix(), "all_kinds": kinds.all_kinds(), "digits": "1234567890"}


@dataclass(frozen=True)
class OpenBooking:
    booking: Booking
    name: str
    count: int
    due: Any
    late: int  # Tage überfällig; 0 = heute fällig oder später


def _open_bookings() -> list[OpenBooking]:
    today = services.today()
    lent = (
        Loan.objects.filter(status=LoanStatus.LENT)
        .select_related("booking__borrower")
        .order_by("booking_id", "pk")
    )
    grouped: dict[int, list[Loan]] = {}
    for loan in lent:
        grouped.setdefault(loan.booking_id, []).append(loan)
    rows = []
    for loans in grouped.values():
        due = min(loan.end for loan in loans)
        booking = loans[0].booking
        rows.append(
            OpenBooking(
                booking=booking,
                name=booking.borrower.display_name,
                count=len(loans),
                due=due,
                late=max((today - due).days, 0),
            )
        )
    return sorted(rows, key=lambda row: (row.due, row.name))


def _lent_loan(raw: str) -> tuple[Loan | None, str]:
    """Die laufende Ausleihe zu einer gescannten EI, sonst der Grund, warum nicht."""
    component = stock.find(raw)
    if component is None:
        return None, f"{raw.strip() or 'Diese EI'} gibt es nicht."
    loan = (
        Loan.objects.filter(part=component.part, status=LoanStatus.LENT)
        .select_related("booking")
        .first()
    )
    if loan is None:
        return None, f"{component.part.name} {component.ei} ist nicht ausgeliehen."
    return loan, ""


@requires(Right.LEND)
@require_http_methods(["GET", "POST"])
def returns(request: HttpRequest) -> HttpResponse:
    """Rückgabe: offene Ausleihen, überfällige zuerst; ein gescanntes Teil öffnet seine."""
    if request.method == "POST":
        loan, problem = _lent_loan(request.POST.get("ei", ""))
        if loan is None:
            messages.error(request, problem)
            return redirect("counter:returns")
        url = reverse("counter:return_booking", args=[loan.booking_id])
        return redirect(f"{url}?teil={loan.pk}")
    context = {"rows": _open_bookings(), "today": services.today(), **_entry_context()}
    return render(request, "counter/returns.html", context)


def _ids(post: QueryDict, key: str, allowed: set[int]) -> set[int]:
    return {int(v) for v in post.getlist(key) if v.isdigit() and int(v) in allowed}


def _mark(post: QueryDict, lent: list[Loan], back: set[int]) -> str:
    """„Als zurück markieren“: ein gescanntes Teil dieser Ausleihe ankreuzen."""
    if "alle" in post:
        back.update(loan.pk for loan in lent)
        return ""
    raw = post.get("ei", "")
    if raw.strip() in {"", kinds.ei_prefix()}:
        return ""
    loan, problem = _lent_loan(raw)
    if loan is None:
        return problem
    if loan.pk not in {item.pk for item in lent}:
        owner = loan.booking.borrower.display_name
        return f"{loan.part.name} gehört zur Ausleihe von {owner}. Bitte dort zurücknehmen."
    back.add(loan.pk)
    return ""


@requires(Right.LEND)
@require_http_methods(["GET", "POST"])
def return_booking(request: HttpRequest, pk: int) -> HttpResponse:
    """Rückgabe eines Vorgangs: Teile ankreuzen oder scannen, Schaden mit Grund, Kurzprüfung,
    Name und Unterschrift (Parität 17)."""
    booking = get_object_or_404(Booking.objects.select_related("borrower"), pk=pk)
    lent = list(
        Loan.objects.filter(booking=booking, status=LoanStatus.LENT)
        .select_related("part")
        .prefetch_related("part__components")
        .order_by("part__name", "pk")
    )
    if not lent:
        messages.error(request, "In diesem Vorgang ist nichts mehr ausgeliehen.")
        return redirect("counter:returns")
    allowed = {loan.pk for loan in lent}
    post = request.POST
    problem = ""
    if request.method == "POST":
        damaged = _ids(post, "schaden", allowed)
        # Ein beschädigtes Teil liegt auf dem Tresen: „Schaden“ heißt auch „zurück“.
        unsure = _ids(post, "unsicher", allowed)
        back = _ids(post, "zurueck", allowed) | damaged | unsure
        chosen = [loan.part for loan in lent if loan.pk in back]
        tick = guided_check.for_parts(chosen).needs_tick
        form = ReturnForm(post, tick=tick) if "zuruecknehmen" in post else None
        damage = ReturnDamageForm(post)
    else:
        start = _int(request.GET, "teil")
        back = {start} if start in allowed else set()
        damaged = unsure = set()
        form = None
        damage = ReturnDamageForm()
    # Ohne JavaScript oder bei laufendem Hochladen kommen die Fotos mit dem Formular.
    photo_errors = {
        loan.part_id: take_uploads(request, loan.part)
        for loan in lent
        if loan.pk in damaged | unsure
    }
    if request.method == "POST" and form is None:
        problem = _mark(post, lent, back)
    signer = booking.borrower.display_name
    sentences = {loan.pk: _sentence(post, loan, form is not None, unsure) for loan in lent}
    unclear = all([sentences[pk].is_valid() for pk in unsure])
    if form is not None and not unclear:
        problem = "Bitte bei „Unsicher“ in einem Satz schreiben, was unklar ist."
    if form is not None and form.is_valid() and damage.is_valid() and unclear:
        try:
            locks = _locks(damaged, {pk: sentences[pk] for pk in unsure}, damage)
            return _take_back(request, booking, lent, back, locks, form, photo_errors)
        except (LendingError, DamageError) as error:
            problem = str(error)
    shown = form or ReturnForm(
        initial={
            "signer_name": post.get("signer_name", signer),
            "comment": post.get("comment", ""),
            "quick_check": bool(post.get("quick_check")),
            "receipt": bool(post.get("receipt")),
        }
    )
    photos = photos_for(loan.part for loan in lent)
    drafts = damage_photos.drafts(_actor(request), [loan.part for loan in lent])
    locked = locked_ids(loan.part for loan in lent)
    context = {
        "booking": booking,
        "borrower": signer,
        "rows": [
            {
                "loan": loan,
                "photo": photos.get(loan.part_id),
                "drafts": drafts.get(loan.part_id, []),
                "photo_errors": photo_errors.get(loan.part_id, []),
                "sentence": sentences[loan.pk],
                "locked": loan.part_id in locked,
            }
            for loan in lent
        ],
        "max_photos": MAX_PHOTOS,
        "back": back,
        "damaged": damaged,
        "unsure": unsure,
        "today": services.today(),
        "form": shown,
        "damage": damage,
        "problem": problem,
        **guided_check.context(
            guided_check.for_parts([loan.part for loan in lent], guided_check.read(post.items()))
        ),
        "may_extend": has_right(request.user, Right.EXTEND),
        **_entry_context(),
    }
    status = 400 if form is not None else 200
    return render(request, "counter/return_booking.html", context, status=status)


def _sentence(post: QueryDict, loan: Loan, submitted: bool, unsure: set[int]) -> UnsureForm:
    """Der Satz zu diesem Teil; geprüft wird er nur beim Zurücknehmen und mit „Unsicher“."""
    prefix = f"unsicher-{loan.pk}"
    if submitted and loan.pk in unsure:
        return UnsureForm(post, prefix=prefix)
    return UnsureForm(prefix=prefix, initial={"comment": post.get(f"{prefix}-comment", "")})


def _locks(damaged: set[int], unsure: dict[int, UnsureForm], damage: DamageForm) -> dict[int, str]:
    """Welche Ausleihen gesperrt werden, je mit ihrem Sperrkommentar."""
    if damaged & unsure.keys():
        raise DamageError("Bitte je Teil nur „Schaden“ oder „Unsicher“ ankreuzen, nicht beides.")
    locks = {
        pk: lock_text(FixedReason.UNSURE, form.cleaned_data["comment"])
        for pk, form in unsure.items()
    }
    data = damage.cleaned_data
    if damaged:
        comment = lock_comment(data["reason"], data["comment"], comment_required=False)
        locks |= dict.fromkeys(damaged, comment)
    elif data["reason"] or data["comment"].strip():
        raise DamageError(
            "Grund oder Beschreibung eines Schadens angegeben, aber bei keinem Teil „Schaden“ "
            "angekreuzt. Bitte das beschädigte Teil ankreuzen oder „kein Schaden“ wählen und die "
            "Beschreibung leeren."
        )
    return locks


def _take_back(
    request: HttpRequest,
    booking: Booking,
    lent: list[Loan],
    back: set[int],
    locks: dict[int, str],
    form: ReturnForm,
    photo_errors: dict[int, list[str]],
) -> HttpResponse:
    chosen = [loan for loan in lent if loan.pk in back]
    if not chosen:
        raise LendingError("Bitte mindestens ein zurückgegebenes Teil ankreuzen oder scannen.")
    locked = services.return_loans(
        chosen,
        actor=_actor(request),
        quick_check=form.cleaned_data["quick_check"],
        answers=guided_check.read(request.POST.items()),
        signature=form.cleaned_data["signature"],
        signer_name=form.cleaned_data["signer_name"],
        comment=form.cleaned_data["comment"],
        locks=locks,
    )
    count = len(chosen)
    text = f"Zurückgenommen: {count} Teil{'e' if count != 1 else ''}"
    if locks:
        text += f", davon {len(locks)} gesperrt. {LOCK_STORAGE}"
    else:
        text += "."
    receipt = ReceiptKind.RETURN if form.cleaned_data["receipt"] else None
    actor = _actor(request)
    problems = [error for errors in photo_errors.values() for error in errors]
    problems += [
        damage_photos.attach(loan.part, actor=actor) for loan in chosen if loan.pk in locks
    ]
    damage_photos.discard_drafts(
        [loan.part for loan in chosen if loan.pk not in locks], actor=actor
    )
    notes = filter(None, [_photo_note(problems), unsure_mail.notify(locked)])
    note = (messages.WARNING, " ".join(notes))
    return finish(request, text, booking=booking, receipt=receipt, note=note if note[1] else None)


def _photo_note(problems: list[str]) -> str:
    """Hinweis nach der Sperre, wenn ein Foto fehlt; jede Meldung einmal."""
    text = " ".join(dict.fromkeys(filter(None, problems)))
    return f"Gesperrt, aber ohne dieses Foto: {text}" if text else ""


def _damage_target(raw: str) -> tuple[Part | None, str, str]:
    component = stock.find(raw)
    if component is None:
        return None, "", f"{raw.strip() or 'Diese EI'} gibt es nicht."
    part = component.part
    if part.is_retired():
        return None, "", f"{part.name} {component.ei} ist ausgesondert."
    return part, component.ei, ""


@requires(Right.LOCK)
@require_http_methods(["GET", "POST"])
def damage_report(request: HttpRequest) -> HttpResponse:
    """Schaden melden: Teil wählen (EI oder QR-Etikett), Grund, Pflichtkommentar, sperren."""
    post = request.POST
    part: Part | None = None
    ei = problem = ""
    photo_errors: list[str] = []
    damage = DamageForm(post if "sperren" in post else None)
    if request.method == "POST":
        if "sperren" in post:
            part = Part.objects.filter(pk=_int(post, "teil") or 0).first()
            ei = post.get("teil_ei", "")
            if part is not None:
                photo_errors = take_uploads(request, part)
            if part is None:
                problem = "Bitte zuerst das Teil wählen."
            elif damage.is_valid():
                try:
                    data = damage.cleaned_data
                    text = lock_comment(data["reason"], data["comment"], comment_required=True)
                    record_event(part, EventKind.LOCKED, actor=_actor(request), comment=text)
                except (DamageError, InventoryError) as error:
                    problem = str(error)
                else:
                    problems = [*photo_errors, damage_photos.attach(part, actor=_actor(request))]
                    note = _photo_note(problems)
                    return finish(
                        request,
                        f"Gesperrt: {part.name} {ei}. {LOCK_STORAGE}",
                        note=(messages.WARNING, note) if note else None,
                    )
        else:
            part, ei, problem = _damage_target(post.get("ei", ""))
    context = {
        "part": part,
        "photo": photos_for([part]).get(part.pk) if part is not None else None,
        "drafts": damage_photos.drafts(_actor(request), [part]).get(part.pk, []) if part else [],
        "photo_errors": photo_errors,
        "max_photos": MAX_PHOTOS,
        "ei": ei,
        "locked": part is not None and part.is_locked(),
        "lent": part is not None
        and Loan.objects.filter(part=part, status=LoanStatus.LENT).exists(),
        "damage": damage,
        "problem": problem,
        **_entry_context(),
    }
    status = 400 if problem and "sperren" in post else 200
    return render(request, "counter/damage.html", context, status=status)


@requires(Right.EXTEND)
@require_http_methods(["GET", "POST"])
def extend_booking(request: HttpRequest, pk: int) -> HttpResponse:
    """Verlängern an der Theke (#129): bei der Rückgabe und unter „Heute“; Regeln wie am PC."""
    booking = get_object_or_404(Booking.objects.select_related("borrower"), pk=pk)
    page = extension_page(request, booking)
    if not page.context["rows"] and not page.created:
        messages.error(request, "In diesem Vorgang ist nichts mehr ausgeliehen.")
        return redirect("counter:returns")
    if not page.created:
        status = 400 if request.method == "POST" else 200
        return render(request, "counter/extend.html", page.context, status=status)
    note = send_extension_confirmation(page.created) if page.confirm else None
    return finish(request, extension_text(page.created), note=note)
