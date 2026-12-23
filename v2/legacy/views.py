"""Import-Siegel in der Oberfläche (#223): ansehen, laden, signiert hochladen.

Ansehen dürfen alle, die Prüfberichte sehen; signieren nur mit gültiger Sachkunde
(`Right.IMPORT_SEAL`). Das unsignierte PDF bekommt nur, wer signieren darf, wie beim Prüfprotokoll.
"""

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_GET, require_POST

from accounts.models import User
from accounts.rights import Right, has_right, requires
from inspections.signature import MAX_BYTES, SignatureError
from legacy import seal
from legacy.models import ImportSeal, SignedImportSeal


def _seal() -> ImportSeal:
    entry = seal.current()
    if entry is None:
        raise Http404("Es gibt kein Import-Siegel.")
    return entry


def _pdf(data: bytes, name: str) -> HttpResponse:
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    add_never_cache_headers(response)
    return response


def _filename(entry: ImportSeal, suffix: str = "") -> str:
    return f"Import-Siegel_{timezone.localtime(entry.created_at):%Y-%m-%d}{suffix}.pdf"


@requires(Right.REPORTS)
@require_GET
def seal_page(request: HttpRequest) -> HttpResponse:
    entry = _seal()
    signed = SignedImportSeal.objects.select_related("certificate", "actor").filter(seal=entry)
    return render(
        request,
        "legacy/seal.html",
        {
            "seal": entry,
            "signed": signed.first(),
            "rejections": entry.rejections.select_related("actor"),
            "statement": seal.STATEMENT,
            "may_sign": has_right(request.user, Right.IMPORT_SEAL),
        },
    )


@requires(Right.IMPORT_SEAL)
@require_GET
def seal_template(request: HttpRequest) -> HttpResponse:
    """Das Siegel zum Signieren; unverändert, wie es beim Import entstand."""
    entry = _seal()
    return _pdf(bytes(entry.pdf), _filename(entry))


@requires(Right.REPORTS)
@require_GET
def seal_pdf(request: HttpRequest) -> HttpResponse:
    entry = _seal()
    signed = get_object_or_404(SignedImportSeal, seal=entry)
    return _pdf(bytes(signed.pdf), _filename(entry, "_signiert"))


@requires(Right.IMPORT_SEAL)
@require_POST
def seal_sign(request: HttpRequest) -> HttpResponse:
    entry = _seal()
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    upload = request.FILES.get("signed_pdf")
    if upload is None:
        messages.error(request, "Bitte das signierte Import-Siegel (PDF) auswählen.")
    elif upload.size is None or upload.size > MAX_BYTES:
        messages.error(request, "Die Datei ist zu groß für ein Import-Siegel.")
    else:
        try:
            seal.sign_seal(entry, actor=request.user, signed_pdf=upload.read())
        except (SignatureError, seal.SealError) as error:
            messages.error(request, str(error))
        else:
            messages.success(request, "Import-Siegel signiert und mit Zeitstempel versehen.")
    return redirect("legacy:seal")
