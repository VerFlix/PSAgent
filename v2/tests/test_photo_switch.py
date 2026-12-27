"""Schalter „Fotos anzeigen“ (#221): je Konto, für Prüfmodus, Teileliste und Teileseite.

Aus heißt aus: Der Server liefert dann keine Bilder in der Seite. Dass die Adresse zum Umschalten
eine Anmeldung verlangt, prüft `tests/test_url_rights.py`.
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import Role, User
from inspections import services
from inventory.models import EventKind, Part
from inventory.photos import photos_for, save_photo
from inventory.services import create_product, record_event
from tests.helpers import make_inspector, make_photo

pytestmark = pytest.mark.django_db

SWITCH = reverse("accounts:show_photos")
LIST = reverse("inventory:part_list")
ROUND = reverse("inspections:round_mode")
MODEL = {
    "designation": "Klettergurt",
    "manufacturer": "Beispiel Bergsport",
    "model_name": "Kestrel",
}


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


@pytest.fixture
def expert() -> User:
    return make_inspector()


@pytest.fixture
def expert_client(client: Client, expert: User) -> Client:
    client.force_login(expert)
    return client


@pytest.fixture
def parts() -> list[Part]:
    """Mit Modellfoto, mit eigenem Foto, ohne Foto; dazu ein gesperrtes Teil des Modells."""
    model, own, locked = (create_product({**MODEL, "ei": f"TST-F{i}"}) for i in (1, 2, 4))
    none = create_product({"designation": "Seil", "ei": "TST-F3"})
    save_photo(model, make_photo(), "m.jpg", component=model.components.get(), actor=None)
    save_photo(own, make_photo("red"), "e.jpg", actor=None)
    record_event(locked, EventKind.LOCKED, actor=None, comment="Naht offen")
    return [model, own, none, locked]


def page(client: Client, url: str, **params: str) -> str:
    response = client.get(url, params)
    assert response.status_code == 200
    return response.content.decode()


def switch(client: Client, value: str, **data: str) -> Any:
    return client.post(SWITCH, {"fotos": value, **data})


def in_round(expert: User, *parts: Part) -> None:
    round_ = services.start_round(actor=expert)
    for part in parts:
        services.collect(round_, part, actor=expert)


def images(text: str) -> list[str]:
    return re.findall(r"<img[^>]*>", text)


# --- Umschalten ---


def test_photos_are_on_at_first(expert: User) -> None:
    assert expert.show_photos


def test_switch_stays_after_signing_in_again(expert_client: Client, expert: User) -> None:
    switch(expert_client, "aus")
    expert_client.logout()
    expert_client.force_login(User.objects.get(pk=expert.pk))

    text = page(expert_client, LIST)

    assert 'aria-checked="false"' in text and 'name="fotos" value="an"' in text


def test_switch_affects_only_the_own_account(client: Client, expert: User, parts: Any) -> None:
    other = User.objects.create_user(username="andere", role=Role.VIEWER)
    client.force_login(other)

    switch(client, "aus")

    assert not User.objects.get(pk=other.pk).show_photos
    assert User.objects.get(pk=expert.pk).show_photos
    assert images(page(client, LIST)) == []
    client.force_login(expert)
    assert len(images(page(client, LIST))) == 3


@pytest.mark.parametrize("role", list(Role))
def test_every_role_switches_for_itself(client: Client, role: Role) -> None:
    user = make_inspector(role=role, qualified=False)
    client.force_login(user)

    switch(client, "aus")
    assert not User.objects.get(pk=user.pk).show_photos
    switch(client, "an")
    assert User.objects.get(pk=user.pk).show_photos


def test_sending_twice_does_not_switch_back(expert_client: Client, expert: User) -> None:
    for _ in range(2):
        switch(expert_client, "aus")

    assert not User.objects.get(pk=expert.pk).show_photos


@pytest.mark.parametrize("value", ["", "vielleicht"])
def test_unknown_value_changes_nothing(expert_client: Client, expert: User, value: str) -> None:
    assert switch(expert_client, value).status_code == 400
    assert User.objects.get(pk=expert.pk).show_photos


def test_switch_only_by_post(expert_client: Client, expert: User) -> None:
    assert expert_client.get(SWITCH, {"fotos": "aus"}).status_code == 405
    assert User.objects.get(pk=expert.pk).show_photos


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (f"{LIST}?q=gurt&status=locked", f"{LIST}?q=gurt&status=locked"),
        ("https://example.org/", reverse("home")),
        ("//example.org/", reverse("home")),
        ("", reverse("home")),
    ],
)
def test_switch_leads_back_to_the_page(expert_client: Client, target: str, expected: str) -> None:
    response = switch(expert_client, "aus", next=target)

    assert response.status_code == 302 and response["Location"] == expected


def test_page_names_itself_as_target(expert_client: Client, parts: list[Part]) -> None:
    """Suche und Filter bleiben beim Umschalten erhalten, die Teileseite springt zur Karte."""
    text = page(expert_client, LIST, q="TST-F1", status="new")
    assert f'name="next" value="{LIST}?q=TST-F1&amp;status=new"' in text

    detail = reverse("inventory:part_detail", args=[parts[0].pk])
    assert f'name="next" value="{detail}#foto"' in page(expert_client, detail)


# --- Teileliste ---


def without_photo_column(text: str) -> str:
    """Die Liste ohne Fotospalte und ohne den Schalter samt CSRF-Feldern."""
    text = re.sub(r'<td><span class="thumb.*?</td>', "", text, flags=re.S)
    text = text.replace('<th><span class="visually-hidden">Foto</span></th>', "")
    text = re.sub(r'<form method="post" action="/konto/fotos/".*?</form>', "", text, flags=re.S)
    text = re.sub(r'(csrf-token" content|X-CSRFToken": |csrfmiddlewaretoken" value)[^>]*', "", text)
    return re.sub(r"\s+", " ", text)


@pytest.mark.parametrize(
    "params",
    [{}, {"q": "gurt"}, {"q": "tst-f3"}, {"status": "locked"}, {"q": "gibt es nicht"}],
)
def test_list_without_photos_is_the_list_of_today(
    expert_client: Client, parts: list[Part], params: dict[str, str]
) -> None:
    """Gleiche Zeilen, Spalten und Knöpfe; nur die Fotospalte fehlt."""
    on = page(expert_client, LIST, **params)
    switch(expert_client, "aus")
    off = page(expert_client, LIST, **params)

    assert images(off) == [] and "thumb" not in off
    assert without_photo_column(off) == without_photo_column(on)


def test_list_shows_the_photo_that_applies(expert_client: Client, parts: list[Part]) -> None:
    text = page(expert_client, LIST)

    rows = {ei: row for row in text.split("<tr>") for ei in re.findall(r"TST-F\d", row)}
    model, own, _, _ = (reverse("inventory:photo_small", args=[pk]) for pk in photo_ids(parts))
    assert model in rows["TST-F1"] and model in rows["TST-F4"]
    assert own in rows["TST-F2"]
    assert images(rows["TST-F3"]) == [] and "<svg" in rows["TST-F3"]
    assert all('loading="lazy"' in image and 'alt="Foto von ' in image for image in images(text))


def photo_ids(parts: list[Part]) -> list[int]:
    found = photos_for(parts)
    return [found[part.pk].pk if part.pk in found else 0 for part in parts]


def test_export_does_not_depend_on_the_switch(expert_client: Client, parts: list[Part]) -> None:
    params = {"format": "csv", "teil": [str(part.pk) for part in parts]}
    url = reverse("inventory:part_export")
    on = expert_client.get(url, params)
    switch(expert_client, "aus")
    off = expert_client.get(url, params)

    assert on.status_code == 200 and "TST-F1" in on.content.decode("utf-8-sig")
    assert off.content == on.content


# --- Teileseite ---


def test_part_page_keeps_only_the_switch(expert_client: Client, parts: list[Part]) -> None:
    detail = reverse("inventory:part_detail", args=[parts[0].pk])
    on = page(expert_client, detail)
    assert len(images(on)) == 1 and "Foto aufnehmen oder ersetzen" in on

    switch(expert_client, "aus")
    with CaptureQueriesContext(connection) as captured:
        off = page(expert_client, detail)

    card = off[off.index('id="foto"') : off.index("<h2>Angaben</h2>")]
    assert images(off) == [] and "Fotos anzeigen" in card
    assert "Foto aufnehmen" not in card and "Foto löschen" not in card
    assert not any('FROM "inventory_photo"' in query["sql"] for query in captured)


# --- Prüfmodus ---


def test_round_shows_photos_next_to_the_part(
    expert_client: Client, expert: User, parts: list[Part]
) -> None:
    in_round(expert, *parts[:3])

    text = page(expert_client, ROUND)

    model, own, none = text.split('<article class="round-part')[1:]
    small = [reverse("inventory:photo_small", args=[pk]) for pk in photo_ids(parts)]
    assert small[0] in model and "Modellfoto: Die Farbe kann abweichen. Es zählt die EI." in model
    assert small[1] in own and "Eigenes Foto dieses Teils. Es zählt die EI." in own
    assert images(none) == [] and "with-photo" not in none


def test_round_without_photos(expert_client: Client, expert: User, parts: list[Part]) -> None:
    in_round(expert, *parts[:2])
    switch(expert_client, "aus")

    text = page(expert_client, ROUND)

    assert images(text) == [] and "<dialog" not in text and "with-photo" not in text
    assert text.count("Ergebnis für Klettergurt") == 2


@pytest.mark.parametrize(("value", "count"), [("an", 1), ("aus", 0)])
def test_scan_answer_follows_the_switch(
    expert_client: Client, expert: User, parts: list[Part], value: str, count: int
) -> None:
    """Auch der Abschnitt, den htmx nach einem Scan nachlädt, richtet sich nach dem Schalter."""
    round_ = services.start_round(actor=expert)
    switch(expert_client, value)

    response = expert_client.post(
        reverse("inspections:round_scan", args=[round_.pk]),
        {"ei": "TST-F1"},
        headers={"HX-Request": "true"},
    )

    assert response.content.decode().count("klein.jpg") == count


# --- Theke ---


def test_counter_has_no_switch_and_keeps_its_photos(client: Client) -> None:
    part = create_product({**MODEL, "ei": "DAV-HL-G-1"})
    save_photo(part, make_photo(), "e.jpg", actor=None)
    lender = User.objects.create_user(username="theke", role=Role.LENDER, show_photos=False)
    client.force_login(lender)

    text = client.get(
        reverse("counter:part_suggestions"), {"ei": "DAV-HL-G-1", "fuer": "schaden"}
    ).content.decode()

    assert images(text)
    assert "Fotos anzeigen" not in page(client, reverse("counter:home")) + text
