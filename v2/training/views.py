"""Seiten der Übungsinstanz (#226): Aufgaben je Rolle und die Mails, die nie verschickt wurden.

Auf der echten Instanz gibt es beide nicht (404).
"""

from collections.abc import Callable
from functools import wraps

from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from accounts.models import User
from accounts.rights import Right, requires
from training import state, tasks
from training.models import TrainingMail

SHOWN = 100


def training_only(view: Callable[[HttpRequest], HttpResponse]) -> Callable[..., HttpResponse]:
    @wraps(view)
    def checked(request: HttpRequest) -> HttpResponse:
        if not state.enabled():
            raise Http404
        return view(request)

    return checked


@requires(Right.ACCOUNT)
@require_GET
@training_only
def task_list(request: HttpRequest) -> HttpResponse:
    assert isinstance(request.user, User)  # noqa: S101 – von requires() geprüft
    return render(request, "training/tasks.html", {"groups": tasks.for_user(request.user)})


@requires(Right.ACCOUNT)
@require_GET
@training_only
def mails(request: HttpRequest) -> HttpResponse:
    """Für jede Rolle: Empfänger und Inhalte sind erfunden."""
    return render(
        request,
        "training/mails.html",
        {"mails": TrainingMail.objects.all()[:SHOWN], "limit": SHOWN},
    )
