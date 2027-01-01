"""PSA im Browser: Einstellungen der Sammelmail zu fälligen Prüfungen (#244)."""

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from accounts.confirm import requires_yubikey
from accounts.models import User
from accounts.rights import Right, requires
from inspections import due_digest
from inspections.models import DEFAULT_LEAD_DAYS, MAX_LEAD_DAYS, MIN_LEAD_DAYS, DueDigestRun
from mailer.digests import MAX_RECIPIENTS, DigestError


def _actor(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return request.user


@requires(Right.DUE_DIGEST)
@requires_yubikey
@require_http_methods(["GET", "POST"])
def due_digest_settings(request: HttpRequest) -> HttpResponse:
    """Schalter, Empfänger und Vorlauf; Änderungen nur mit YubiKey."""
    setting = due_digest.current()
    error = ""
    on = setting.enabled if setting else False
    text = "\n".join(setting.recipients) if setting else ""
    lead = str(setting.lead_days if setting else DEFAULT_LEAD_DAYS)
    if request.method == "POST":
        on = request.POST.get("an") == "on"
        text = request.POST.get("empfaenger", "")
        lead = request.POST.get("vorlauf", "")
        try:
            due_digest.configure(
                on, text.splitlines(), due_digest.clean_lead(lead), actor=_actor(request)
            )
        except DigestError as problem:
            error = str(problem)
        else:
            state = "an" if on else "aus"
            messages.success(request, f"Sammelmail zu Prüfungen {state}, Einstellung gespeichert.")
            return redirect("inspections:due_digest_settings")
    context = {
        "setting": setting,
        "on": on,
        "text": text,
        "lead": lead,
        "error": error,
        "maximum": MAX_RECIPIENTS,
        "min_lead": MIN_LEAD_DAYS,
        "max_lead": MAX_LEAD_DAYS,
        "runs": DueDigestRun.objects.all()[:10],
    }
    return render(request, "inspections/due_digest_settings.html", context)


@requires(Right.DUE_DIGEST)
@require_POST
def due_digest_test(request: HttpRequest) -> HttpResponse:
    """Testmail ohne Inhalt an die eingetragenen Empfänger."""
    try:
        count = due_digest.send_test(actor=_actor(request))
    except DigestError as problem:
        messages.error(request, str(problem))
    else:
        messages.success(request, f"Testmail an {count} Adresse(n) gesendet.")
    return redirect("inspections:due_digest_settings")
