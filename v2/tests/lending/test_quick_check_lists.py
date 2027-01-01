"""Kurzkontrolle pflegen (#230): Entwurf, Freigabe, Fassungen, Bilder, Rechte.

Nur künstliche Punkte und Farbflächen als Bilder; PSAgent bringt keine Inhalte mit.
"""

from collections.abc import Callable
from datetime import timedelta
from io import BytesIO
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Qualification, Role, User
from core import audit, chain
from lending import quick_checks
from lending.models import ImageOrigin, QuickCheckDraft, QuickCheckImage, QuickCheckList
from lending.quick_checks import QuickCheckError, Row, Upload
from psagent import backup
from tests.helpers import make_inspector, make_photo

pytestmark = pytest.mark.django_db

EDIT = reverse("lending:quick_check_edit", args=["G"])
RELEASE = reverse("lending:quick_check_release", args=["G"])
DISCARD = reverse("lending:quick_check_discard", args=["G"])


@pytest.fixture
def trainer(db: None) -> User:
    return make_inspector(role=Role.TRAINER, qualified=False)


def expired() -> User:
    user = make_inspector(qualified=False)
    today = timezone.localdate()
    Qualification.objects.create(
        user=user,
        valid_from=today - timedelta(days=800),
        valid_until=today - timedelta(days=1),
        evidence="abgelaufen (Testdaten)",
    )
    return user


NOT_RELEASING: dict[str, Callable[[], User]] = {
    "ohne Sachkunde": lambda: make_inspector(qualified=False),
    "Sachkunde abgelaufen": expired,
    "Admin ohne Sachkunde": lambda: make_inspector(qualified=False, role=Role.ADMIN),
    "Trainer mit Sachkunde": lambda: make_inspector(role=Role.TRAINER),
    "Verleiher": lambda: make_inspector(qualified=False, role=Role.LENDER),
}


def token(code: str = "G") -> str:
    found = quick_checks.state(code)
    assert found is not None
    return found.token


def photo(color: str = "green") -> Upload:
    return Upload(make_photo(color), f"{color}.jpg")


def draft(actor: User | None, *rows: Row | str, code: str = "G", **extra: Any) -> Any:
    lines = [row if isinstance(row, Row) else Row(row) for row in rows]
    return quick_checks.save_draft(
        code, lines, token=token(code), actor=actor, **{"origin": ImageOrigin.OWN, **extra}
    )


def release(actor: User | None, code: str = "G") -> QuickCheckList:
    return quick_checks.release(code, token=token(code), actor=actor)


def current_texts(code: str = "G") -> list[str]:
    found = quick_checks.state(code)
    assert found is not None
    return [point["text"] for point in found.released_points]


# --- Entwurf und Fassungen ---


def test_psagent_brings_no_points_of_its_own() -> None:
    assert not QuickCheckList.objects.exists() and not QuickCheckDraft.objects.exists()
    assert all(not found.points for found in quick_checks.states())


def test_draft_changes_nothing_until_it_is_released(trainer: User, inspector: User) -> None:
    draft(trainer, "Testpunkt Nähte")
    assert current_texts() == []

    version = release(inspector)

    assert current_texts() == ["Testpunkt Nähte"]
    assert (version.number, version.label) == (1, "Klettergurt")
    assert (version.actor, version.drafted_by) == (inspector, trainer)
    assert not QuickCheckDraft.objects.exists()
    assert chain.verify() == []


def test_every_release_is_a_new_version(inspector: User) -> None:
    draft(inspector, "Testpunkt Nähte", "Testpunkt Schnallen")
    first = release(inspector)
    draft(inspector, "Testpunkt Nähte geändert", "Testpunkt Schnallen")
    second = release(inspector)

    first.refresh_from_db()
    assert (first.number, second.number) == (1, 2)
    assert first.points[0]["text"] == "Testpunkt Nähte"
    assert current_texts() == ["Testpunkt Nähte geändert", "Testpunkt Schnallen"]


def test_released_version_cannot_be_changed_in_the_database(inspector: User) -> None:
    draft(inspector, "Testpunkt")
    version = release(inspector)

    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE lending_quickchecklist SET label = 'x' WHERE id = %s", [version.pk])


def test_empty_release_returns_to_the_tick(inspector: User) -> None:
    draft(inspector, "Testpunkt")
    release(inspector)
    draft(inspector, "")

    assert release(inspector).number == 2
    assert current_texts() == []


def test_unchanged_input_is_no_draft(inspector: User) -> None:
    draft(inspector, "Testpunkt")
    release(inspector)

    assert draft(inspector, "  Testpunkt ") is None
    assert not QuickCheckDraft.objects.exists()


def test_order_can_be_changed_and_images_move_along(inspector: User) -> None:
    draft(inspector, Row("Erster", good=photo("green")), Row("Zweiter", bad=photo("red")))
    before = quick_checks.state("G")
    assert before is not None

    draft(inspector, Row("Erster", place=2), Row("Zweiter", place=1))

    after = quick_checks.state("G")
    assert after is not None
    assert after.points == list(reversed(before.points))


@pytest.mark.parametrize(
    ("rows", "extra", "reason"),
    [
        ([Row("Testpunkt"), Row("testpunkt ")], {}, "doppelt"),
        ([Row("x" * 201)], {}, "höchstens 200 Zeichen"),
        ([Row(f"Punkt {n}") for n in range(6)], {}, "Höchstens 5"),
        ([Row("", good=Upload(b"x", "a.jpg"))], {}, "fehlt der Text"),
        ([Row("Punkt", good=Upload(b"kein Bild", "a.jpg"))], {}, "kein Foto"),
        ([Row("Punkt", good=photo())], {"origin": ""}, "woher die neuen Bilder"),
        ([Row("Punkt", good=photo())], {"origin": ImageOrigin.PERMITTED}, "wer die Bilder"),
    ],
)
def test_bad_input_is_refused_as_a_whole(
    rows: list[Row], extra: dict[str, Any], reason: str, trainer: User
) -> None:
    with pytest.raises(QuickCheckError, match=reason):
        draft(trainer, *rows, **extra)

    assert not QuickCheckDraft.objects.exists() and not QuickCheckImage.objects.exists()


def test_what_changed_meanwhile_is_neither_overwritten_nor_released(
    trainer: User, inspector: User
) -> None:
    draft(trainer, "Gesehen")
    seen = token()
    draft(trainer, "Inzwischen geändert")

    with pytest.raises(QuickCheckError, match="jemand anderes"):
        quick_checks.release("G", token=seen, actor=inspector)
    with pytest.raises(QuickCheckError, match="jemand anderes"):
        quick_checks.save_draft("G", [Row("Anders")], token=seen, actor=trainer)
    with pytest.raises(QuickCheckError, match="jemand anderes"):
        quick_checks.discard_draft("G", token=seen, actor=trainer)

    assert current_texts() == []


def test_recreated_draft_is_not_mistaken_for_the_old_one(trainer: User, inspector: User) -> None:
    draft(trainer, "Gesehen")
    seen = token()
    quick_checks.discard_draft("G", token=seen, actor=trainer)
    draft(trainer, "Ganz anders")

    with pytest.raises(QuickCheckError, match="jemand anderes"):
        quick_checks.release("G", token=seen, actor=inspector)


def test_release_without_change_or_draft_is_refused(inspector: User) -> None:
    with pytest.raises(QuickCheckError, match="keinen Entwurf"):
        release(inspector)
    draft(inspector, "A")
    release(inspector)
    draft(inspector, "B")
    draft(inspector, "A")
    with pytest.raises(QuickCheckError, match="gleich der geltenden"):
        release(inspector)


# --- Bilder ---


def test_images_stay_with_released_versions_only(inspector: User) -> None:
    draft(inspector, Row("Punkt", good=photo("green"), bad=photo("red")))
    version = release(inspector)
    draft(inspector, Row("Punkt", good=photo("blue"), drop_bad=True))
    only_draft = QuickCheckImage.objects.latest("pk")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(transaction, "on_commit", lambda run: run())
        quick_checks.discard_draft("G", token=token(), actor=inspector)

    assert set(QuickCheckImage.objects.values_list("pk", flat=True)) == quick_checks.image_ids(
        version.points
    )
    assert not only_draft.image.storage.exists(only_draft.image.name or "")
    assert quick_checks.check_files() == (2, [])


def test_origin_and_permission_are_kept(trainer: User) -> None:
    draft(
        trainer,
        Row("Punkt", good=photo()),
        origin=ImageOrigin.PERMITTED,
        permission="Beispiel Alpin, 01.10.2026",
    )

    image = QuickCheckImage.objects.get()
    assert (image.origin, image.permission) == ("permitted", "Beispiel Alpin, 01.10.2026")
    assert image.uploaded_by == trainer


def test_changed_image_file_is_found_and_not_released(inspector: User) -> None:
    draft(inspector, Row("Punkt", good=photo()))
    release(inspector)
    image = QuickCheckImage.objects.get()
    with image.image.storage.open(image.image.name or "", "wb") as handle:
        handle.write(b"ausgetauscht")

    assert any("verändert" in finding for finding in audit.run().findings)
    draft(inspector, "Punkt", "Noch einer")
    with pytest.raises(QuickCheckError, match="verändert"):
        release(inspector)


def test_backup_contains_the_images(inspector: User) -> None:
    import zipfile

    draft(inspector, Row("Punkt", good=photo()))
    image = QuickCheckImage.objects.get()

    with zipfile.ZipFile(BytesIO(backup.build())) as archive:
        assert f"dateien/{image.image.name}" in archive.namelist()


def test_lender_sees_images_only_after_release(
    client: Client, lender: User, inspector: User
) -> None:
    draft(inspector, Row("Punkt", bad=photo()))
    url = reverse("lending:quick_check_image_small", args=[QuickCheckImage.objects.get().pk])
    client.force_login(lender)
    assert client.get(url).status_code == 404

    release(inspector)

    response = client.get(url)
    assert response.status_code == 200 and response["Content-Type"] == "image/jpeg"
    assert "max-age=86400" in response["Cache-Control"]
    assert "no-store" not in response["Cache-Control"]


# --- Rechte ---


@pytest.mark.parametrize("person", NOT_RELEASING)
def test_release_needs_a_valid_qualification(person: str, client: Client, trainer: User) -> None:
    """Im Dienst und über die Adresse, nicht nur in der Oberfläche (Regel 5)."""
    draft(trainer, "Testpunkt")
    user = NOT_RELEASING[person]()

    with pytest.raises(PermissionDenied):
        release(user)
    client.force_login(user)
    assert client.post(RELEASE, {"stand": token()}).status_code == 403

    assert not QuickCheckList.objects.exists()


def test_lender_may_not_draft(client: Client, lender: User, trainer: User) -> None:
    draft(trainer, "Testpunkt")
    for call in (
        lambda: draft(lender, "Anderer"),
        lambda: quick_checks.discard_draft("G", token=token(), actor=lender),
    ):
        with pytest.raises(PermissionDenied):
            call()
    client.force_login(lender)

    for url in (EDIT, DISCARD):
        assert client.post(url, {"stand": token(), "text-0": "x"}).status_code == 403
    assert QuickCheckDraft.objects.get().points[0]["text"] == "Testpunkt"


# --- Seiten ---


def test_trainer_drafts_and_expert_releases_in_the_browser(
    client: Client, trainer: User, inspector: User
) -> None:
    client.force_login(trainer)
    page = client.get(EDIT)
    data = {
        "stand": page.context["token"],
        "text-0": "Testpunkt Nähte",
        "good-0": SimpleUploadedFile("gut.jpg", make_photo("green"), "image/jpeg"),
        "herkunft": "own",
    }
    page = client.post(EDIT, data, follow=True)
    html = page.content.decode()
    assert "Gilt noch nicht" in html and "So ist es gut" in html
    assert RELEASE not in html

    client.force_login(inspector)
    lists = client.get(reverse("lending:quick_check_lists")).content.decode()
    assert lists.count("Entwurf wartet auf Freigabe") == 1
    page = client.get(EDIT)
    assert RELEASE in page.content.decode()
    page = client.post(RELEASE, {"stand": page.context["state"].token}, follow=True)

    assert "Kurzkontrolle Klettergurt, Fassung 1 ist freigegeben" in page.content.decode()


def test_input_stays_after_an_error(client: Client, trainer: User) -> None:
    client.force_login(trainer)

    response = client.post(EDIT, {"stand": token(), "text-0": "Gleich", "text-1": "gleich"})

    assert response.status_code == 400
    html = response.content.decode()
    assert "doppelt" in html and 'value="Gleich"' in html


def test_unknown_kind_is_not_found(client: Client, trainer: User) -> None:
    client.force_login(trainer)

    assert client.get(reverse("lending:quick_check_edit", args=["XYZ"])).status_code == 404
