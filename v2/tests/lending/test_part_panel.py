"""Einzelheiten neben der Teileliste (#289): Inhalt und Rechte wie Teileseite (Parität 6)."""

import re
from html import unescape

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import Role, User
from inventory import listing
from inventory.models import EventKind, Part, Photo
from inventory.services import create_system, record_event
from lending.models import Borrower
from lending.services import lend
from tests.helpers import make_inspector
from tests.lending.conftest import DAY, TODAY, MakePart, checkout_kwargs

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}
NAMES = "Kim|Teststraße|example.org/|Testperson|Muster"


def url(part: Part) -> str:
    return reverse("inventory:part_detail", args=[part.pk])


def panel(client: Client, part: Part) -> str:
    response = client.get(url(part), headers=HTMX)
    assert response.status_code == 200
    return response.content.decode()


def words(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


@pytest.fixture
def lent(make_part: MakePart, borrower: Borrower, lender: User) -> Part:
    """Ein Gurt, seit gestern unterwegs."""
    part = make_part(
        ei="DAV-HL-G-1", size="M-XL", manufacturer="Beispiel Bergsport", serial_number="SN-7"
    )
    lend(borrower, [part], TODAY - DAY, TODAY + 3 * DAY, **checkout_kwargs(lender))
    return part


def test_htmx_gets_the_panel_and_browsers_the_page(client: Client, lent: Part) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    page = client.get(url(lent))
    part = client.get(url(lent), headers=HTMX)

    assert "<html" in page.content.decode()
    assert "<html" not in part.content.decode() and "<main" not in part.content.decode()
    # Sonst zeigt der Browser mit „Zurück“ den Ausschnitt als Seite.
    assert "HX-Request" in page["Vary"] and "HX-Request" in part["Vary"]


def test_panel_shows_what_is_known(client: Client, lent: Part) -> None:
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    html = panel(client, lent)
    text = words(html)

    assert f'<a href="{url(lent)}">Klettergurt</a>' in html  # der Name führt zur ganzen Seite
    assert "EI DAV-HL-G-1 unterwegs bis 18.10. Prüfung bis 15.10.2027" in text
    assert "Größe M–XL Hersteller Beispiel Bergsport Seriennummer SN-7" in text
    assert "GAL Testmodell" in text
    assert "Zeitleiste" in text and "Verleih: " in text
    # Leere Angaben fehlen, ebenso die Bezeichnung, wenn sie schon oben steht.
    assert "Kaufdatum" not in text and "Bezeichnung" not in text


def test_status_is_the_one_from_the_list(
    client: Client, make_part: MakePart, inspector: User
) -> None:
    client.force_login(inspector)
    locked = make_part(next_due=TODAY - DAY)
    record_event(locked, EventKind.LOCKED, actor=None, comment="Naht offen")
    parts = [locked, make_part(released=False), make_part(next_due=TODAY - DAY), make_part()]

    for row in listing.load():
        html = panel(client, row.part)
        shown = re.findall(r'<span class="status [\w-]+">([^<]+)</span>', html)
        assert shown == [tag.text for tag in row.tags]
        assert ("Naht offen" in words(html)) == (row.part == locked)
    assert len(listing.load()) == len(parts)
    assert re.search(r"Gesperrt seit \d\d\.\d\d\.\d{4}: Naht offen", words(panel(client, locked)))


# --- Rechte ---


@pytest.mark.parametrize(
    ("role", "qualified", "expected"),
    [
        (Role.VIEWER, False, set()),
        (Role.LENDER, False, {"Reservieren", "Sperren"}),
        (Role.TRAINER, False, {"Reservieren", "Sperren", "Bearbeiten", "Einsatzdokumentation"}),
        # Ohne Sachkunde kein PD, auch nicht als Admin.
        (Role.ADMIN, False, {"Reservieren", "Sperren", "Bearbeiten", "Einsatzdokumentation"}),
        (
            Role.PPE_EXPERT,
            True,
            {"Reservieren", "Sperren", "Bearbeiten", "Einsatzdokumentation", "Haftungsausschluss"},
        ),
    ],
)
def test_actions_and_names_by_role(
    role: Role, qualified: bool, expected: set[str], client: Client, lent: Part
) -> None:
    client.force_login(make_inspector(role=role, qualified=qualified))

    html = panel(client, lent)
    links = " ".join(re.findall(r"<a [^>]*>([^<]*)</a>", html))

    known = ("Reservieren", "Sperren", "Bearbeiten", "Einsatzdokumentation", "Haftungsausschluss")
    assert {word for word in known if word in links} == expected
    # Namen wie auf der Teileseite: erst, wer verleihen darf, sieht sie.
    assert bool(re.search(NAMES, words(html))) == (role != Role.VIEWER)
    assert ("Vorgang" in links) == (role != Role.VIEWER)


def test_only_experts_are_offered_to_unlock(client: Client, make_part: MakePart) -> None:
    part = make_part()
    record_event(part, EventKind.LOCKED, actor=None, comment="Naht offen")
    for role, qualified in ((Role.PPE_EXPERT, True), (Role.ADMIN, False), (Role.LENDER, False)):
        client.force_login(make_inspector(role=role, qualified=qualified))
        html = panel(client, part)
        assert (f'href="{url(part)}#entsperren"' in html) == qualified
        assert "#sperren" not in html
        # Der Link führt zu einem Formular, das es dort auch gibt.
        assert ('id="entsperren"' in client.get(url(part)).content.decode()) == qualified


def test_retired_part_offers_no_action(client: Client, make_part: MakePart) -> None:
    part = make_part()
    record_event(part, EventKind.LOCKED, actor=None, comment="Naht offen")
    record_event(part, EventKind.RETIRED, actor=None, comment="Altersgrenze")
    client.force_login(make_inspector())

    html = panel(client, part)

    assert 'class="button"' not in html
    assert "Gesperrt seit" not in html
    assert "ausgesondert" in words(html) and "Altersgrenze" in words(html)


def test_signed_out_goes_to_the_sign_in(client: Client, lent: Part) -> None:
    """Läuft die Sitzung ab, lädt htmx die Anmeldung als ganze Seite."""
    response = client.get(url(lent), headers=HTMX)

    assert response.status_code == 401
    assert response["HX-Redirect"].startswith(reverse("accounts:login"))
    assert "DAV-HL-G-1" not in response.content.decode()


# --- Inhalt ---


def test_system_lists_its_components(client: Client) -> None:
    part = create_system(
        "Rettungssatz",
        [{"ei": "TST-A1", "designation": "Seil", "size": "M"}, {"ei": "TST-A2"}],
    )
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))

    html = panel(client, part)

    assert [words(entry) for entry in re.findall(r"<summary>.*?</summary>", html)] == [
        "TST-A1 · Seil",
        "TST-A2",
    ]
    assert "Bauteile" in html and "Angaben" not in html


def test_timeline_is_short_and_leads_to_the_rest(client: Client, make_part: MakePart) -> None:
    part = make_part()
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    assert "Einträge" not in panel(client, part)

    for number in range(1, 4):
        record_event(part, EventKind.LOCKED, actor=None, comment=f"Grund {number}")
        record_event(part, EventKind.UNLOCKED, actor=None, comment=f"Freigabe {number}")
    html = panel(client, part)

    [entries] = re.findall(r'<ol class="timeline">.*?</ol>', html, re.DOTALL)
    assert entries.count("<li") == 5
    assert "Freigabe 3" in entries and "Grund 1" not in entries
    total = client.get(url(part)).content.decode().count('<li class="timeline-')
    assert total > 5
    assert f'href="{url(part)}#zeitleiste">Alle {total} Einträge</a>' in html


def test_photo_follows_the_switch(client: Client, make_part: MakePart) -> None:
    part = make_part()
    Photo.objects.create(part=part, image="fotos/x.jpg", thumbnail="fotos/x-klein.jpg")
    user = make_inspector(role=Role.VIEWER, qualified=False)
    client.force_login(user)
    assert "klein.jpg" in panel(client, part) and "data-photo-open" in panel(client, part)

    user.show_photos = False
    user.save()

    assert "<img" not in panel(client, part) and 'class="thumb"' not in panel(client, part)
