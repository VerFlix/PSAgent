"""Prüfmodus im Browser (Parität 7): Runde beginnen, Teile scannen, Ergebnisse, abschließen.

Festlegungen (Felix, 19.10.2026): je Sachkundigem eine offene Runde, die der Prüfmodus fortsetzt;
gescannte Teile kommen zuerst auf die Liste; jedes Teil wird einzeln geprüft und einzeln mit
eigenem Ergebnis bestätigt, ohne Sammelbestätigung und ohne vorausgewähltes Ergebnis;
gescannt wird mit der Kamera (`static/js/pruefmodus.js`) oder über das Eingabefeld (auch für
Handscanner). Abgeschlossene Runden wirken erst mit der Signatur (#38).

Ein Teil je Bildschirm (#287): Die Seite zeigt ein Teil (`?teil=<ID>`, sonst das erste ohne
Ergebnis) oder „Alle Teile“ (`?ansicht=liste`). Ein Scan öffnet immer das gescannte Teil; nach dem
Speichern kommt das nächste ohne Ergebnis, nach dem letzten die Liste.

Alle Aktionen in der Runde antworten auf htmx-Anfragen mit dem Abschnitt der Runde, damit die
Kamera beim Scannen weiterläuft; ohne JavaScript leiten sie zur Seite zurück.

Prüfpunkte (#235): Gelten für das Teil welche, stehen sie über dem Ergebnis. „Alle in Ordnung“
beantwortet die offenen Punkte mit einem Tippen; das Gesamtergebnis wählt man immer selbst.

Fotos zum Kommentar (#219) lädt htmx gleich beim Aufnehmen hoch und tauscht nur ihren Kasten aus;
Ergebnis und Kommentar, die noch nicht gespeichert sind, bleiben stehen. „Speichern“ nimmt
Fotos auch selbst an (ohne JavaScript oder wenn das Hochladen noch läuft).
"""

from collections import Counter
from typing import Any
from urllib.parse import unquote

from django import forms
from django.contrib import messages
from django.db.models import Exists, OuterRef
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.utils.html import format_html
from django.views.decorators.http import require_GET, require_POST

from accounts.models import User
from accounts.rights import Right, has_right, requires
from core import photo_views
from core.photo_files import MAX_PHOTOS
from core.widgets import IsoDateInput
from inspections import checkpoints, protocol, services
from inspections.checkpoints import Answer
from inspections.models import (
    OUTCOMES_WITH_COMMENT,
    STATES_WITH_COMMENT,
    CheckState,
    InspectionResult,
    InspectionRound,
    Outcome,
    ResultCheck,
    RoundEvent,
    RoundPhoto,
    RoundProtocol,
    SkippedEffect,
)
from inspections.services import InspectionError
from inspections.signature import MAX_BYTES, SignatureError
from inventory import damage_photos
from inventory.models import Part
from inventory.photos import photos_for
from inventory.services import LOCK_STORAGE, InventoryError
from inventory.timeline import timeline


class ResultForm(forms.Form):
    outcome = forms.ChoiceField(label="Ergebnis", choices=Outcome.choices, widget=forms.RadioSelect)
    comment = forms.CharField(label="Kommentar", required=False, max_length=2000)
    next_due = forms.DateField(label="Nächste Prüfung", required=False, widget=IsoDateInput)


def _actor(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return request.user


def _own_round(request: HttpRequest, pk: int) -> InspectionRound:
    """Nur die eigene Runde; fremde gibt es für diese Person nicht (404)."""
    return get_object_or_404(InspectionRound, pk=pk, inspector=_actor(request))


def scanned_ei(value: str) -> str:
    """EI aus dem Scan: der QR-Code enthält `…/q/<EI>`, ein Handscanner liest dasselbe."""
    text = value.strip()
    marker = text.rfind("/q/")
    return unquote(text[marker + 3 :]) if marker >= 0 else text


def _comment_photos(round_: InspectionRound) -> dict[int, list[RoundPhoto]]:
    """Die Fotos zum Kommentar je Teil (Schlüssel: Teil-ID); eine Abfrage für die ganze Runde."""
    found: dict[int, list[RoundPhoto]] = {}
    for photo in RoundPhoto.objects.filter(entry__round=round_).select_related("entry"):
        found.setdefault(photo.entry.part_id, []).append(photo)
    return found


type Rows = list[tuple[Part, InspectionResult | None]]


def _next_pending(rows: Rows, after: Part | None = None) -> Part | None:
    """Das nächste Teil ohne Ergebnis: ab `after` in der Reihenfolge des Scans, dann von vorn."""
    pending = [(index, part) for index, (part, result) in enumerate(rows) if result is None]
    start = next((index for index, (part, _) in enumerate(rows) if part == after), -1)
    return next(
        (part for index, part in pending if index > start), pending[0][1] if pending else None
    )


def _chosen(rows: Rows, value: str | None) -> Part | None:
    """Das Teil zur ID aus der Adresse oder dem Formular, wenn es zur Runde gehört."""
    return next((part for part, _ in rows if str(part.pk) == value), None)


def _checks(part: Part, result: InspectionResult | None) -> list[dict[str, Any]]:
    """Die Prüfpunkte je Liste; beim Ändern mit den Antworten, soweit der Wortlaut noch gilt."""
    given = {}
    if result is not None:
        given = {
            (check.source.kind, check.source.model_id, check.text): check
            for check in result.checks.select_related("source")
        }
    groups: dict[int, dict[str, Any]] = {}
    for point in checkpoints.points_for(part):
        source = point.source
        group = groups.setdefault(source.pk, {"source": source, "rows": []})
        answer = given.get((source.kind, source.model_id, point.text))
        group["rows"].append({"point": point, "answer": answer})
    return list(groups.values())


def _answers(request: HttpRequest) -> dict[str, Answer]:
    """Antworten zu den Prüfpunkten aus dem Formular; geprüft werden sie im Dienst."""
    prefix = "punkt-"
    return {
        name.removeprefix(prefix): Answer(
            str(value), str(request.POST.get(f"kommentar-{name.removeprefix(prefix)}", ""))
        )
        for name, value in request.POST.items()
        if name.startswith(prefix)
    }


def _part_context(
    round_: InspectionRound, actor: User, part: Part, result: InspectionResult | None
) -> dict[str, Any]:
    """Alles zu dem einen Teil auf dem Bildschirm."""
    lock = part.current_lock()
    last = services.effective_result(part)
    return {
        "part": part,
        "result": result,
        # abschaltbar (#221)
        "photo": photos_for([part]).get(part.pk) if actor.show_photos else None,
        "lock": lock,
        # Fotos vom Schaden (#220)
        "damage_photos": damage_photos.for_events([lock]).get(lock.pk, []) if lock else [],
        "comment_photos": _comment_photos(round_).get(part.pk, []),
        "max_photos": MAX_PHOTOS,
        "last": last,
        "last_at": last and (last.round.performed_at or last.recorded_at),
        "today": timezone.localdate(),
        "timeline": timeline(part, with_names=has_right(actor, Right.LEND)),
        "outcomes": [
            (value, label, value in OUTCOMES_WITH_COMMENT) for value, label in Outcome.choices
        ],
        "checks": _checks(part, result),
        "check_states": [
            (value, label, value in STATES_WITH_COMMENT) for value, label in CheckState.choices
        ],
        "max_check_comment": checkpoints.MAX_COMMENT,
        "suggestion": services.suggest_next_due(12),
        "suggestion_short": services.suggest_next_due(6),
    }


def _list_context(round_: InspectionRound, rows: Rows) -> dict[str, Any]:
    photos = _comment_photos(round_)
    found = ResultCheck.objects.filter(result__round=round_, state=CheckState.CONSPICUOUS)
    conspicuous = Counter(found.values_list("result_id", flat=True))
    listed = [
        {
            "part": part,
            "result": result,
            "lock": part.current_lock(),
            "photos": photos.get(part.pk),
            "conspicuous": conspicuous.get(result.pk, 0) if result else 0,
        }
        for part, result in rows
    ]
    return {
        "pending": [row for row in listed if row["result"] is None],
        "results": [row for row in listed if row["result"] is not None],
    }


def _context(
    round_: InspectionRound, actor: User, rows: Rows, part: Part | None, saved: Part | None = None
) -> dict[str, Any]:
    """Der Abschnitt der Runde: ein Teil oder, ohne `part`, die Liste aller Teile."""
    result = next((result for row, result in rows if row == part), None)
    return {
        "round": round_,
        "url": _url(part),
        "saved": saved,
        "steps": [(row == part, result is not None) for row, result in rows],
        "position": next((i for i, (row, _) in enumerate(rows, 1) if row == part), None),
        "total": len(rows),
        "done": sum(result is not None for _, result in rows),
        "next_part": _next_pending(rows),
        **(_part_context(round_, actor, part, result) if part else _list_context(round_, rows)),
    }


def _url(part: Part | None) -> str:
    query = f"teil={part.pk}" if part else "ansicht=liste"
    return f"{reverse('inspections:round_mode')}?{query}"


def _answer(
    request: HttpRequest, round_: InspectionRound, part: Part | None, *, saved: Part | None = None
) -> HttpResponse:
    """Zeigt nach einer Aktion dieses Teil, ohne `part` die Liste."""
    if request.headers.get("HX-Request") != "true":
        return redirect(_url(part))
    rows = services.collected(round_)
    shown = _chosen(rows, str(part.pk)) if part else None
    context = _context(round_, _actor(request), rows, shown, saved)
    return render(request, "inspections/_round.html", context)


def _run(request: HttpRequest, action: Any, success: str | None = None) -> bool:
    """Führt die Aktion aus; Fehler der Fachregeln erscheinen als Meldung statt als Fehler 500."""
    try:
        result = action()
    except (InspectionError, SignatureError, InventoryError) as error:
        messages.error(request, str(error))
        return False
    if success:
        messages.success(request, success.format(result=result))
    return True


def _report_signed(request: HttpRequest, round_: InspectionRound) -> None:
    """Meldung nach dem Hochladen; nennt Teile, auf die ein Ergebnis nicht wirkte (#165).

    Ist ein Teil nach „Mangel“ gesperrt, weist sie aufs Sperrlager hin (#206).
    """
    skipped = list(
        SkippedEffect.objects.filter(result__round=round_)
        .select_related("result__part")
        .prefetch_related("result__part__components")
        .order_by("result__part__name", "pk")
    )
    defects = round_.current_results().filter(outcome=Outcome.DEFECT)
    storage = f" {LOCK_STORAGE}" if any(r.part.is_locked() for r in defects) else ""  # #206
    if not skipped:
        messages.success(
            request, f"{round_} signiert. Die Ergebnisse wirken jetzt auf die Teile.{storage}"
        )
        return
    messages.success(
        request, f"{round_} signiert. Die übrigen Ergebnisse wirken jetzt auf die Teile.{storage}"
    )
    for entry in skipped:
        part = entry.result.part
        eis = ", ".join(str(component.ei) for component in part.components.all())
        messages.warning(
            request,
            f"Nicht übernommen – {part} (EI {eis}): {entry.reason} "
            "Der Fall steht auf der Klärungsliste.",
        )


def _announce_binder(request: HttpRequest) -> None:
    """Die neue Notfallmappe erzeugt der Timer (#246); das Signieren hängt nie an ihr."""
    text = (
        "Die Notfallmappe wird in etwa einer halben Stunde neu erzeugt. Bitte danach unter "
        '<a href="{}">Notbetrieb</a> ausdrucken und im Verein austauschen.'
    )
    messages.info(request, format_html(text, reverse("emergency:index")))


@requires(Right.INSPECT)
@require_GET
def round_mode(request: HttpRequest) -> HttpResponse:
    """Prüfmodus: die offene Runde, sonst der Knopf zum Beginnen und die Runden ohne Signatur.

    `?ansicht=signatur` zeigt die Runden ohne Signatur auch neben einer offenen Runde (#237).
    """
    actor = _actor(request)
    round_ = services.open_round(actor)
    if round_ is not None and request.GET.get("ansicht") != "signatur":
        rows = services.collected(round_)
        part = None
        if request.GET.get("ansicht") != "liste":
            part = _chosen(rows, request.GET.get("teil")) or _next_pending(rows)
        # Für „Alle Teile“ und „Ändern“ kommt per htmx nur der Abschnitt; Kamera und Eingaben
        # bleiben erhalten. `Vary`: Mit „Zurück“ zeigt der Browser ihn nicht als ganze Seite.
        partial = request.headers.get("HX-Request") == "true"
        template = "inspections/_round.html" if partial else "inspections/round.html"
        response = render(request, template, _context(round_, actor, rows, part))
        patch_vary_headers(response, ["HX-Request"])
        return response
    if request.headers.get("HX-Request") == "true":
        # Die Runde ist inzwischen anderswo beendet: ganze Seite neu laden statt Seite in Seite.
        response = HttpResponse(headers={"HX-Redirect": reverse("inspections:round_mode")})
        patch_vary_headers(response, ["HX-Request"])
        return response
    protocols = RoundProtocol.objects.filter(round=OuterRef("pk"))
    unsigned = services.unsigned_rounds(actor).annotate(has_protocol=Exists(protocols))
    context = {"round": None, "open_round": round_, "unsigned": unsigned}
    return render(request, "inspections/round.html", context)


@requires(Right.INSPECT)
@require_POST
def round_start(request: HttpRequest) -> HttpResponse:
    _run(request, lambda: services.start_round(actor=_actor(request)), "{result} begonnen.")
    return redirect("inspections:round_mode")


@requires(Right.INSPECT)
@require_POST
def round_scan(request: HttpRequest, pk: int) -> HttpResponse:
    """Öffnet das gescannte Teil und setzt es auf die Liste; bei Fehlern bleibt das Teil stehen."""
    round_ = _own_round(request, pk)
    ei = scanned_ei(request.POST.get("ei", ""))
    if ei:
        try:
            part = services.collect_by_ei(round_, ei, actor=_actor(request))
        except InspectionError as error:
            messages.error(request, str(error))
        else:
            return _answer(request, round_, part)
    shown = _chosen(services.collected(round_), request.POST.get("teil"))
    return _answer(request, round_, shown)


@requires(Right.INSPECT)
@require_POST
def part_to_round(request: HttpRequest, part_pk: int) -> HttpResponse:
    """Von der Teileseite (etwa nach einem Scan mit der Kamera-App) in die offene Runde."""
    part = get_object_or_404(Part, pk=part_pk)

    def add() -> Part:
        services.collect_all([part], actor=_actor(request))
        return part

    added = _run(request, add, "{result} zur Prüfungsrunde hinzugefügt.")
    return redirect(_url(part) if added else "inspections:round_mode")


@requires(Right.INSPECT)
@require_POST
def parts_to_round(request: HttpRequest) -> HttpResponse:
    """In der Teileliste markierte Teile in die offene Runde (#289), noch ohne Ergebnis."""
    ids = [int(value) for value in request.POST.getlist("teil") if value.isdecimal()]
    found = Part.objects.prefetch_related("events").in_bulk(ids)
    if not found:
        messages.error(request, "Bitte in der Liste mindestens ein Teil markieren.")
        return redirect("inventory:part_list")
    parts = [found[pk] for pk in dict.fromkeys(ids) if pk in found]  # wie in der Liste sortiert

    def add() -> str:
        new = services.collect_all(parts, actor=_actor(request))
        text = "1 Teil" if new == 1 else f"{new or 'Keine neuen'} Teile"
        known = len(parts) - new
        return f"{text} in die Prüfungsrunde gelegt" + (
            f", {known} {'lag' if known == 1 else 'lagen'} schon darin." if known else "."
        )

    return redirect(_url(None) if _run(request, add, "{result}") else "inventory:part_list")


@requires(Right.INSPECT)
@require_POST
def round_drop(request: HttpRequest, pk: int, part_pk: int) -> HttpResponse:
    round_ = _own_round(request, pk)
    part = get_object_or_404(Part, pk=part_pk)
    follower = _next_pending(services.collected(round_), after=part)
    dropped = _run(request, lambda: services.drop(round_, part, actor=_actor(request)))
    if request.POST.get("ansicht") == "liste":
        return _answer(request, round_, None)
    if dropped:
        return _answer(request, round_, follower if follower != part else None)
    return _answer(request, round_, part)


# --- Fotos zum Kommentar (#219) ---


def _store_photos(request: HttpRequest, round_: InspectionRound, part: Part) -> list[str]:
    """Nimmt die hochgeladenen Fotos an; gibt die Fehlermeldungen zurück."""
    actor = _actor(request)
    return photo_views.store(
        photo_views.uploads(request, "foto"),
        lambda content, name: services.add_photo(round_, part, content, name, actor=actor),
        InspectionError,
    )


def _photos_answer(
    request: HttpRequest, round_: InspectionRound, part: Part, errors: list[str]
) -> HttpResponse:
    """Nur der Kasten mit den Fotos; ohne JavaScript zurück zur Seite."""
    if request.headers.get("HX-Request") != "true":
        for error in errors:
            messages.error(request, error)
        return redirect(_url(part))
    context = {
        "round": round_,
        "part": part,
        "comment_photos": _comment_photos(round_).get(part.pk, []),
        "max_photos": MAX_PHOTOS,
        "errors": errors,
    }
    return render(request, "inspections/_comment_photos.html", context)


@requires(Right.INSPECT)
@require_POST
def round_photo_add(request: HttpRequest, pk: int, part_pk: int) -> HttpResponse:
    round_ = _own_round(request, pk)
    part = get_object_or_404(Part, pk=part_pk)
    if photo_views.uploads(request, "foto"):
        errors = _store_photos(request, round_, part)
    else:
        errors = ["Bitte ein Foto auswählen oder aufnehmen."]
    return _photos_answer(request, round_, part, errors)


@requires(Right.INSPECT)
@require_POST
def round_photo_remove(request: HttpRequest, pk: int, photo_pk: int) -> HttpResponse:
    round_ = _own_round(request, pk)
    photo = get_object_or_404(RoundPhoto, pk=photo_pk, entry__round=round_)
    part, errors = photo.entry.part, []
    try:
        services.remove_photo(round_, photo, actor=_actor(request))
    except InspectionError as error:
        errors.append(str(error))
    return _photos_answer(request, round_, part, errors)


@requires(Right.INSPECT)
@require_POST
def round_result(request: HttpRequest, pk: int, part_pk: int) -> HttpResponse:
    """Speichert das Ergebnis; danach kommt das nächste Teil ohne Ergebnis, sonst die Liste."""
    round_ = _own_round(request, pk)
    part = get_object_or_404(Part, pk=part_pk)
    changes = round_.results.filter(part=part).exists()
    # Fotos zuerst: Fehlt noch der Kommentar, sind sie beim nächsten Versuch schon da.
    for error in _store_photos(request, round_, part):
        messages.error(request, error)
    form = ResultForm(request.POST)
    if not form.is_valid():
        messages.error(request, f"{part}: Bitte Ergebnis und gültiges Datum angeben.")
        return _answer(request, round_, part)
    data = form.cleaned_data
    outcome = data["outcome"]
    next_due = None if outcome == Outcome.RETIRE else data["next_due"]
    if not _run(
        request,
        lambda: services.set_result(
            round_,
            part,
            outcome,
            actor=_actor(request),
            comment=data["comment"],
            next_due=next_due,
            answers=_answers(request),
        ),
        f"{part}: {Outcome(outcome).label}.",
    ):
        return _answer(request, round_, part)
    # Nach einer Änderung zurück zur Liste, von der man meistens kommt.
    follower = None if changes else _next_pending(services.collected(round_), after=part)
    return _answer(request, round_, follower, saved=part)


@requires(Right.INSPECT)
@require_POST
def round_close(request: HttpRequest, pk: int) -> HttpResponse:
    round_ = _own_round(request, pk)

    def close() -> RoundEvent:
        return services.close_round(round_, actor=_actor(request))

    closed = _run(
        request,
        close,
        f"{round_} abgeschlossen. Sie wirkt auf die Teile, sobald sie signiert ist.",
    )
    return redirect("inspections:round_mode" if closed else _url(None))


@requires(Right.INSPECT)
@require_GET
def round_protocol(request: HttpRequest, pk: int) -> HttpResponse:
    """Prüfprotokoll zum Signieren; nur für den Prüfer der Runde (#38)."""
    round_ = _own_round(request, pk)
    entry = get_object_or_404(RoundProtocol, round=round_)
    response = HttpResponse(bytes(entry.pdf), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{protocol.filename(round_)}"'
    add_never_cache_headers(response)
    return response


@requires(Right.INSPECT)
@require_POST
def round_sign(request: HttpRequest, pk: int) -> HttpResponse:
    """Signiertes Prüfprotokoll hochladen; nur der Prüfer der Runde (#38)."""
    round_ = _own_round(request, pk)
    upload = request.FILES.get("signed_pdf")
    if upload is None:
        messages.error(request, "Bitte das signierte Prüfprotokoll (PDF) auswählen.")
    elif upload.size is None or upload.size > MAX_BYTES:
        messages.error(request, "Die Datei ist zu groß für ein Prüfprotokoll.")
    else:
        data = upload.read()
        if _run(
            request, lambda: services.sign_round(round_, actor=_actor(request), signed_pdf=data)
        ):
            _report_signed(request, round_)
            _announce_binder(request)
    return redirect("inspections:round_mode")


@requires(Right.INSPECT)
@require_POST
def round_cancel(request: HttpRequest, pk: int) -> HttpResponse:
    round_ = _own_round(request, pk)
    comment = request.POST.get("comment", "")
    cancelled = _run(
        request,
        lambda: services.cancel_round(round_, actor=_actor(request), comment=comment),
        f"{round_} abgebrochen.",
    )
    return redirect("inspections:round_mode" if cancelled else _url(None))
