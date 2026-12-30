"""Projektweite Views, die zu keiner Fach-App gehören."""

import logging

from django.db import DatabaseError, connection
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_GET, require_http_methods

from accounts import expiry
from accounts.confirm import requires_yubikey
from accounts.models import Role, User
from accounts.rights import Right, has_right, public, requires
from counter.views import is_counter
from legacy import seal
from lending import reminders
from psagent import backup, menu


@requires(Right.ACCOUNT)
@require_GET
def home(request: HttpRequest) -> HttpResponse:
    """Startseite nach der Anmeldung; am Theke-Gerät die Theke (#127)."""
    if is_counter(request):
        return redirect("counter:home")
    user = request.user if isinstance(request.user, User) else None
    return render(
        request,
        "home.html",
        {
            "may_manage_users": has_right(request.user, Right.MANAGE_USERS),
            "may_lend": has_right(request.user, Right.LEND),
            "may_hold": has_right(request.user, Right.ERASURE_HOLD),
            "may_inspect": has_right(request.user, Right.INSPECT),
            # Nach dem Import: Hinweis, bis das Siegel signiert ist (#223).
            "seal_open": has_right(request.user, Right.IMPORT_SEAL) and seal.awaiting_signature(),
            "own_expiry": expiry.expiry(user) if user else None,
            "expiring": expiry.overview(user) if user and user.has_role(Role.ADMIN) else [],
        },
    )


@requires(Right.ADMINISTRATION)
@require_GET
def administration(request: HttpRequest) -> HttpResponse:
    """Einstellungen und Verwaltung an einer Stelle (#286); jede Person sieht nur ihre Punkte."""
    return render(
        request,
        "administration.html",
        {
            "areas": menu.administration_areas(request.user),
            "may_switch_reminders": has_right(request.user, Right.REMINDERS),
            "reminders_on": reminders.enabled(),
        },
    )


@public
@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    """Lebenszeichen für das Monitoring: App läuft und Datenbank antwortet.

    Gibt bewusst keine Details zu Version oder Fehlerursache preis.
    """
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        return JsonResponse({"status": "error", "database": "unreachable"}, status=503)
    return JsonResponse({"status": "ok", "database": "ok"})


audit = logging.getLogger("psagent.audit")


@requires(Right.MANAGE_USERS)
@requires_yubikey
@require_http_methods(["GET", "POST"])
def backup_view(request: HttpRequest) -> HttpResponse:
    """Parität 11: vollständige Sicherung als ZIP; nur Admin, jeder Abruf wird protokolliert.

    Jeder Abruf braucht eine Bestätigung mit YubiKey (Felix, 21.10.2026, #95).
    """
    if request.method == "GET":
        return render(request, "backup.html")
    content = backup.build()
    audit.warning("Vollständige Sicherung heruntergeladen von %s", request.user.get_username())
    stamp = timezone.localtime()
    response = HttpResponse(content, content_type="application/zip")
    response["Content-Disposition"] = (
        f'attachment; filename="psagent-sicherung-{stamp:%Y-%m-%d-%H%M}.zip"'
    )
    add_never_cache_headers(response)
    return response
