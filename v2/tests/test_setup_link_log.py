"""Einrichtungslinks stehen auch im Protokoll von Django nur ohne Token.

Django schreibt zu jeder abgelehnten Anfrage selbst eine Zeile mit dem Pfad, z. B. „Bad Request:
/einrichten/<Token>/passwort/“ bei einem zu schwachen Passwort. Der Link gilt dann weiter. Das
Protokoll von gunicorn prüft test_access_log.py.
"""

import io
import logging
from collections.abc import Iterator

import pytest
from django.test import Client
from django.urls import get_resolver, reverse

from accounts.enrollment import create_token, find_token
from accounts.models import Role
from psagent.log_privacy import mask_setup_link
from tests.helpers import make_inspector
from tests.test_url_rights import walk


@pytest.fixture
def console() -> Iterator[io.StringIO]:
    """Was mit den Einstellungen der App (LOGGING) auf der Konsole und damit im Log landet."""
    (handler,) = [
        handler for handler in logging.getLogger().handlers if handler.get_name() == "console"
    ]
    assert isinstance(handler, logging.StreamHandler)
    output = io.StringIO()
    before = handler.setStream(output)
    yield output
    handler.setStream(before)


@pytest.mark.django_db
def test_a_rejected_password_does_not_reveal_the_link(client: Client, console: io.StringIO) -> None:
    token = create_token(make_inspector(role=Role.LENDER, qualified=False))

    response = client.post(
        reverse("accounts:enroll_password", args=[token]),
        {"new_password1": "kurz", "new_password2": "kurz"},
    )

    assert response.status_code == 400
    assert find_token(token) is not None  # gilt weiter, darum zählt es hier
    assert "Bad Request: /einrichten/…/passwort/" in console.getvalue()
    assert token not in console.getvalue()


@pytest.mark.django_db
def test_forbidden_and_unknown_links_are_masked_too(client: Client, console: io.StringIO) -> None:
    token = create_token(make_inspector(role=Role.ADMIN, qualified=False))

    assert client.post(reverse("accounts:enroll_password", args=[token])).status_code == 403
    assert client.get(f"/einrichten/{token}/tippfehler/").status_code == 404
    assert client.get(f"/Einrichten/{token}/").status_code == 404

    lines = console.getvalue()
    assert "/einrichten/…/passwort/" in lines
    assert "Not Found: /einrichten/…/tippfehler/" in lines
    assert token not in lines


def test_tracebacks_are_masked_too(console: io.StringIO) -> None:
    try:
        raise ValueError("Fehler bei /einrichten/geheim-123/passkey/")
    except ValueError:
        logging.getLogger("django.request").exception("Internal Server Error")

    assert "ValueError: Fehler bei /einrichten/…/passkey/" in console.getvalue()


def test_a_broken_log_call_never_stops_a_request(console: io.StringIO) -> None:
    """`logging` meldet falsche Platzhalter nur; das Maskieren darf daraus keinen Fehler machen."""
    raising = logging.raiseExceptions
    logging.raiseExceptions = False
    try:
        logging.getLogger("fremde.bibliothek").warning("%d Teile", "drei")
    finally:
        logging.raiseExceptions = raising


def test_other_lines_stay_as_they_are(console: io.StringIO) -> None:
    logging.getLogger("django.request").warning("Not Found: %s (100 %%)", "/teile/12/")

    assert console.getvalue() == "Not Found: /teile/12/ (100 %)\n"


def test_every_url_with_a_token_is_masked() -> None:
    """Eine neue Adresse mit Token im Pfad fällt hier auf."""
    names = [
        name
        for name, entry in walk(get_resolver().url_patterns)
        if any("token" in key for key in getattr(entry.pattern, "converters", {}))
    ]

    assert "accounts:enroll" in names
    for name in names:
        assert "geheim-123" not in mask_setup_link(reverse(name, args=["geheim-123"])), name
