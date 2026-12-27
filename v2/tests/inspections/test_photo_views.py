"""Befundfotos im Browser (#219): Prüfmodus, Teileseite, Prüfbericht, Löschen, Rechte."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import Role, User
from core.photo_files import MAX_PHOTOS
from inspections import services
from inspections.models import (
    InspectionResult,
    InspectionRound,
    Outcome,
    ResultPhoto,
    ResultPhotoErasure,
    RoundPhoto,
)
from inventory.models import Part
from inventory.photos import MAX_BYTES
from tests.helpers import make_inspector, make_photo
from tests.inspections.conftest import MakePart
from tests.signing import sign, signing_environment

pytestmark = pytest.mark.django_db
HTMX = {"HX-Request": "true"}
ROUND = reverse("inspections:round_mode")


@pytest.fixture(autouse=True)
def media(tmp_path: Path) -> Iterator[Path]:
    """Dateien landen im Testordner, nie im Repo."""
    folder = tmp_path / "media"
    with override_settings(MEDIA_ROOT=folder):
        yield folder


@pytest.fixture
def expert_client(client: Client, inspector: User) -> Client:
    client.force_login(inspector)
    return client


def upload(color: str = "red", name: str = "schaden.jpg") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, make_photo(color), content_type="image/jpeg")


def round_with(inspector: User, *parts: Part) -> InspectionRound:
    round_ = services.start_round(actor=inspector)
    for part in parts:
        services.collect(round_, part, actor=inspector)
    return round_


def add_url(round_: InspectionRound, part: Part) -> str:
    return reverse("inspections:round_photo_add", args=[round_.pk, part.pk])


def result_url(round_: InspectionRound, part: Part) -> str:
    return reverse("inspections:round_result", args=[round_.pk, part.pk])


def signed_photo(inspector: User, part: Part, *, sign_it: bool = True) -> ResultPhoto:
    round_ = round_with(inspector, part)
    services.add_photo(round_, part, make_photo("red"), "f.jpg", actor=inspector)
    services.record_result(round_, part, Outcome.DEFECT, actor=inspector, comment="Naht offen")
    services.close_round(round_, actor=inspector)
    if sign_it:
        sign(round_, actor=inspector)
    return ResultPhoto.objects.get(result__round=round_)


def page(client: Client, url: str) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


# --- Prüfmodus ---


def test_upload_answers_only_with_the_photo_box(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    """Nur der Kasten: Ein schon getippter Kommentar bleibt in der Seite stehen."""
    part = make_part()
    round_ = round_with(inspector, part)

    response = expert_client.post(add_url(round_, part), {"foto": upload()}, headers=HTMX)

    text = response.content.decode()
    photo = RoundPhoto.objects.get()
    assert response.status_code == 200 and f'id="fotos-{part.pk}"' in text
    assert 'name="comment"' not in text and 'id="runde"' not in text
    assert f"foto-zahl-{part.pk}" not in text  # die Zahl steht nur bei erfassten Ergebnissen
    for name in ("round_photo_small", "round_photo_large"):
        url = reverse(f"inspections:{name}", args=[photo.pk])
        assert url in text
        image = expert_client.get(url)
        assert image["Content-Type"] == "image/jpeg" and "no-store" in image["Cache-Control"]


def test_count_in_the_recorded_list_follows(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    part = make_part()
    round_ = round_with(inspector, part)
    services.record_result(round_, part, Outcome.DEFECT, actor=inspector, comment="Naht offen")

    text = expert_client.post(
        add_url(round_, part), {"foto": upload()}, headers=HTMX
    ).content.decode()

    assert f'id="foto-zahl-{part.pk}" class="hint photo-count" hx-swap-oob="true">· 1 Foto<' in text
    assert "· 1 Foto<" in page(expert_client, ROUND)


def test_remove_answers_with_the_photo_box(
    expert_client: Client,
    inspector: User,
    make_part: MakePart,
    media: Path,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Die Dateien verschwinden erst nach dem Commit."""
    part = make_part()
    round_ = round_with(inspector, part)
    photo = services.add_photo(round_, part, make_photo(), "f.jpg", actor=inspector)
    url = reverse("inspections:round_photo_remove", args=[round_.pk, photo.pk])

    with django_capture_on_commit_callbacks() as callbacks:
        response = expert_client.post(url, headers=HTMX)

    assert f'id="fotos-{part.pk}"' in response.content.decode()
    assert "<img" not in response.content.decode()
    assert not RoundPhoto.objects.exists()
    assert Path(photo.image.path).exists()
    for callback in callbacks:
        callback()
    assert not Path(photo.image.path).exists() and not Path(photo.thumbnail.path).exists()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "Bitte ein Foto auswählen oder aufnehmen."),
        ({"foto": b"%PDF-1.7"}, "notiz.pdf ist kein Foto (JPEG, PNG)."),
        ({"foto": b"\xff\xd8\xff" + b"0" * MAX_BYTES}, "notiz.pdf ist größer als 25 MB."),
    ],
)
def test_refused_upload_says_why(
    expert_client: Client,
    inspector: User,
    make_part: MakePart,
    data: dict[str, bytes],
    message: str,
) -> None:
    part = make_part()
    round_ = round_with(inspector, part)
    sent = {name: SimpleUploadedFile("notiz.pdf", content) for name, content in data.items()}

    response = expert_client.post(add_url(round_, part), sent, headers=HTMX)

    assert f'role="alert">{message}' in response.content.decode()
    assert not RoundPhoto.objects.exists()


def test_result_form_takes_photos_too(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    """Ohne JavaScript, oder wenn beim Speichern das Hochladen noch läuft."""
    part = make_part()
    round_ = round_with(inspector, part)
    data = {"outcome": "defect", "comment": "Naht offen", "foto": [upload("red"), upload("blue")]}

    expert_client.post(result_url(round_, part), data)

    assert round_.current_results().get().comment == "Naht offen"
    assert RoundPhoto.objects.filter(entry__part=part).count() == 2


def test_defect_without_comment_is_refused_but_keeps_the_photo(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    part = make_part()
    round_ = round_with(inspector, part)

    response = expert_client.post(
        result_url(round_, part), {"outcome": "defect", "foto": upload()}, headers=HTMX
    )

    text = response.content.decode()
    assert "„Mangel, sperren“ braucht einen Kommentar." in text
    assert not InspectionResult.objects.exists()
    photo = RoundPhoto.objects.get()
    assert reverse("inspections:round_photo_small", args=[photo.pk]) in text


def test_box_offers_no_more_than_the_limit(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    part = make_part()
    round_ = round_with(inspector, part)
    colors = ["red", "blue", "green", "yellow", "white", "black"]

    text = expert_client.post(
        add_url(round_, part), {"foto": [upload(color) for color in colors]}, headers=HTMX
    ).content.decode()

    assert RoundPhoto.objects.count() == MAX_PHOTOS
    assert "höchstens 5 Fotos je Teil" in text and 'type="file"' not in text


def test_foreign_round_and_its_photos_do_not_exist(
    expert_client: Client, make_part: MakePart
) -> None:
    other, part = make_inspector(), make_part()
    round_ = round_with(other, part)
    photo = services.add_photo(round_, part, make_photo(), "f.jpg", actor=other)

    responses = [
        expert_client.post(add_url(round_, part), {"foto": upload()}),
        expert_client.post(
            reverse("inspections:round_photo_remove", args=[round_.pk, photo.pk]), headers=HTMX
        ),
        expert_client.get(reverse("inspections:round_photo_small", args=[photo.pk])),
        expert_client.get(reverse("inspections:round_photo_large", args=[photo.pk])),
    ]

    assert [response.status_code for response in responses] == [404] * 4
    assert RoundPhoto.objects.get() == photo


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("qualified", [True, False])
def test_upload_needs_role_and_qualification(
    client: Client, make_part: MakePart, role: Role, qualified: bool
) -> None:
    """Erlaubt nur mit gültiger Sachkunde ab PSA-Sachkundig (`INSPECT`), sonst 403."""
    inspector, part = make_inspector(), make_part()
    round_ = round_with(inspector, part)
    User.objects.filter(pk=inspector.pk).update(role=role)
    if not qualified:
        inspector = make_inspector(role=role, qualified=False)
    client.force_login(User.objects.get(pk=inspector.pk))

    response = client.post(add_url(round_, part), {"foto": upload()}, headers=HTMX)

    allowed = qualified and role in (Role.ADMIN, Role.PPE_EXPERT)
    assert response.status_code == (200 if allowed else 403)
    assert RoundPhoto.objects.count() == int(allowed)


# --- Schalter „Fotos anzeigen“ (#221) ---


def test_switched_off_there_is_a_link(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    done, part = make_part(), make_part()
    photo = signed_photo(inspector, done)
    round_ = round_with(inspector, part)
    pending = services.add_photo(round_, part, make_photo(), "f.jpg", actor=inspector)
    pages = {
        ROUND: reverse("inspections:round_photo_large", args=[pending.pk]),
        reverse("inventory:part_detail", args=[done.pk]): reverse(
            "inspections:result_photo", args=[photo.pk]
        ),
        reverse("inspections:report_detail", args=[photo.result.round_id]): reverse(
            "inspections:result_photo", args=[photo.pk]
        ),
    }
    for url in pages:
        assert "<img" in page(expert_client, url) and "Foto ansehen" not in page(expert_client, url)

    User.objects.filter(pk=inspector.pk).update(show_photos=False)

    for url, target in pages.items():
        text = page(expert_client, url)
        assert "<img" not in text
        assert re.search(rf'<a href="{target}"[^>]*>Foto ansehen</a>', text)


# --- Teileseite und Prüfbericht ---


def test_photo_appears_only_with_the_signature(
    client: Client, inspector: User, make_part: MakePart
) -> None:
    part = make_part()
    photo = signed_photo(inspector, part, sign_it=False)
    client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    detail = reverse("inventory:part_detail", args=[part.pk])
    urls = [
        reverse(f"inspections:{name}", args=[photo.pk])
        for name in ("result_photo", "result_photo_small", "result_photo_large")
    ]
    assert urls[0] not in page(client, detail)
    assert [client.get(url).status_code for url in urls] == [404, 404, 404]

    sign(photo.result.round, actor=inspector)

    assert urls[0] in page(client, detail) and urls[1] in page(client, detail)
    assert [client.get(url).status_code for url in urls] == [200, 200, 200]
    assert "no-store" in client.get(urls[2])["Cache-Control"]
    assert "Naht offen" in page(client, urls[0]) and photo.sha256 in page(client, urls[0])


def test_report_shows_photo_and_check_names_the_erasure(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    photo = signed_photo(inspector, make_part())
    number = photo.result.round_id
    report = reverse("inspections:report_detail", args=[number])
    assert reverse("inspections:result_photo_small", args=[photo.pk]) in page(expert_client, report)

    services.erase_photo(photo, "Person im Hintergrund", actor=inspector)

    assert "Befundfoto am" in page(expert_client, report) and "<img" not in page(
        expert_client, report
    )
    with signing_environment():
        text = page(expert_client, reverse("inspections:report_check", args=[number]))
    assert "Unverändert." in text and "Person im Hintergrund" in text


# --- Bilddatei löschen ---


@pytest.mark.parametrize("role", list(Role))
def test_only_admin_and_experts_erase(
    client: Client, inspector: User, make_part: MakePart, role: Role
) -> None:
    photo = signed_photo(inspector, make_part())
    client.force_login(make_inspector(role=role, qualified=False))
    detail = reverse("inspections:result_photo", args=[photo.pk])
    allowed = role in (Role.ADMIN, Role.PPE_EXPERT)
    assert ("Bilddatei löschen" in page(client, detail)) is allowed

    response = client.post(
        reverse("inspections:result_photo_erase", args=[photo.pk]), {"reason": "Person im Bild"}
    )

    assert response.status_code == (302 if allowed else 403)
    assert ResultPhotoErasure.objects.exists() is allowed


def test_erased_photo_is_gone_for_everyone(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    photo = signed_photo(inspector, make_part())
    detail = reverse("inspections:result_photo", args=[photo.pk])
    erase = reverse("inspections:result_photo_erase", args=[photo.pk])

    text = expert_client.post(erase, {"reason": " "}, follow=True).content.decode()
    assert "braucht einen Grund" in text and "<img" in text

    text = expert_client.post(erase, {"reason": "Person im Bild"}, follow=True).content.decode()
    assert "Bilddatei gelöscht" in text and "Person im Bild" in text and "<img" not in text
    assert inspector.get_full_name() in text and "Grund</label>" not in text
    # Auch wenn die Datei noch da wäre (Löschen erst nach dem Commit, alte Sicherung).
    assert Path(photo.image.path).exists()
    for name in ("result_photo_small", "result_photo_large"):
        url = reverse(f"inspections:{name}", args=[photo.pk])
        assert expert_client.get(url).status_code == 404

    expert_client.force_login(make_inspector(role=Role.VIEWER, qualified=False))
    text = page(expert_client, detail)
    assert "Person im Bild" in text and "durch" not in text


def test_missing_file_is_not_found(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    photo = signed_photo(inspector, make_part())
    Path(photo.image.path).unlink()

    url = reverse("inspections:result_photo_large", args=[photo.pk])
    assert expert_client.get(url).status_code == 404


# --- Abfragen ---


def test_photos_do_not_add_queries_per_part(
    expert_client: Client, inspector: User, make_part: MakePart
) -> None:
    """Prüfmodus und Prüfbericht: Mehr Fotos am selben Teil kosten keine weiteren Abfragen."""
    part = make_part()
    round_ = round_with(inspector, part)
    services.record_result(round_, part, Outcome.DEFECT, actor=inspector, comment="Naht offen")

    def queries(url: str) -> int:
        with CaptureQueriesContext(connection) as captured:
            page(expert_client, url)
        return len(captured)

    services.add_photo(round_, part, make_photo("red"), "f.jpg", actor=inspector)
    one = queries(ROUND)
    for color in ("blue", "green", "white"):
        services.add_photo(round_, part, make_photo(color), "f.jpg", actor=inspector)
    assert queries(ROUND) == one

    services.close_round(round_, actor=inspector)
    sign(round_, actor=inspector)
    few = signed_photo(inspector, make_part())
    for name, small, many in (
        ("inspections:report_detail", few.result.round_id, round_.pk),
        ("inventory:part_detail", few.result.part_id, part.pk),
    ):
        assert queries(reverse(name, args=[many])) == queries(reverse(name, args=[small]))
