"""Prüfpunkte je Materialart und Modell pflegen, mit Fassungen (#235). Nur künstliche Punkte."""

from collections.abc import Callable
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Qualification, Role, User
from core import chain
from inspections import checkpoints
from inspections.checkpoints import CheckPointError, Target
from inspections.models import CheckPointList
from inventory import catalog
from inventory.models import EquipmentModel
from inventory.services import InventoryError
from tests.helpers import make_inspector

pytestmark = pytest.mark.django_db
POINTS = ["Testpunkt Nähte", "Testpunkt Schnallen"]


def harness() -> Target:
    target = checkpoints.for_kind("G")
    assert target is not None
    return target


def model(name: str = "Testgurt") -> EquipmentModel:
    return catalog.create_model(
        {"manufacturer": "Beispiel Alpin", "model_name": name, "standard": ""}, actor=None
    )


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


REFUSED: dict[str, Callable[[], User]] = {
    "ohne Sachkunde": lambda: make_inspector(qualified=False),
    "Sachkunde abgelaufen": expired,
    "Admin ohne Sachkunde": lambda: make_inspector(qualified=False, role=Role.ADMIN),
    "Trainer mit Sachkunde": lambda: make_inspector(role=Role.TRAINER),
}


# --- Fassungen ---


def test_psagent_brings_no_points_of_its_own() -> None:
    assert not CheckPointList.objects.exists()
    assert all(row.current is None for row in checkpoints.kind_rows())
    assert checkpoints.points_of(harness()) == []


def test_every_change_is_a_new_version(inspector: User) -> None:
    first = checkpoints.save(harness(), POINTS, based_on=0, actor=inspector)
    second = checkpoints.save(harness(), POINTS[:1], based_on=1, actor=inspector)

    assert first is not None and second is not None
    assert (first.number, second.number) == (1, 2)
    first.refresh_from_db()
    assert first.points == POINTS
    assert checkpoints.points_of(harness()) == POINTS[:1]
    assert (second.label, second.actor) == ("Klettergurt", inspector)
    assert chain.verify() == []


def test_kinds_and_models_are_counted_separately(inspector: User) -> None:
    own = checkpoints.for_model(model())
    checkpoints.save(harness(), POINTS, based_on=0, actor=inspector)

    saved = checkpoints.save(own, ["Testpunkt Modell"], based_on=0, actor=inspector)

    assert saved is not None and saved.number == 1
    assert checkpoints.points_of(harness()) == POINTS
    assert [row.target for row in checkpoints.model_rows()] == [own]


def test_unchanged_list_is_no_new_version(inspector: User) -> None:
    checkpoints.save(harness(), POINTS, based_on=0, actor=inspector)
    spaced = [f"  {POINTS[0]} ", "", POINTS[1].replace(" ", "   ")]

    assert checkpoints.save(harness(), spaced, based_on=1, actor=inspector) is None
    assert CheckPointList.objects.count() == 1


def test_empty_list_ends_the_points_but_keeps_the_history(inspector: User) -> None:
    checkpoints.save(harness(), POINTS, based_on=0, actor=inspector)

    checkpoints.save(harness(), [], based_on=1, actor=inspector)

    assert checkpoints.points_of(harness()) == []
    assert [version.points for version in harness().versions()] == [[], POINTS]


def test_change_based_on_an_old_version_is_refused(inspector: User) -> None:
    """Zwei Personen bearbeiten dieselbe Liste: Die zweite überschreibt die erste nicht."""
    checkpoints.save(harness(), POINTS, based_on=0, actor=inspector)

    with pytest.raises(CheckPointError, match="Inzwischen gibt es Fassung 1"):
        checkpoints.save(harness(), ["Testpunkt anders"], based_on=0, actor=inspector)

    assert checkpoints.points_of(harness()) == POINTS


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        (["Testpunkt", "testpunkt "], "doppelt"),
        (["Test\x00punkt"], "unzulässige Zeichen"),
        (["x" * (checkpoints.MAX_LENGTH + 1)], "höchstens 200 Zeichen"),
        ([f"Testpunkt {n}" for n in range(checkpoints.MAX_POINTS + 1)], "Höchstens 20"),
    ],
)
def test_bad_lists_are_refused(lines: list[str], reason: str, inspector: User) -> None:
    with pytest.raises(CheckPointError, match=reason):
        checkpoints.save(harness(), lines, based_on=0, actor=inspector)

    assert not CheckPointList.objects.exists()


@pytest.mark.parametrize("statement", ["UPDATE {} SET number = 9", "DELETE FROM {}"])
def test_versions_are_append_only_in_the_database(statement: str, inspector: User) -> None:
    checkpoints.save(harness(), POINTS, based_on=0, actor=inspector)

    with (
        pytest.raises(IntegrityError, match="nur zum Anhängen"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(statement.format(CheckPointList._meta.db_table))


# --- Modellkatalog (#224) ---


def test_merging_refuses_to_drop_points_of_a_model(inspector: User) -> None:
    target, source = model(), model("Testgurt alt")
    checkpoints.save(checkpoints.for_model(source), POINTS, based_on=0, actor=inspector)

    with pytest.raises(InventoryError, match="eigene Prüfpunkte"):
        catalog.apply(catalog.merge_plan(target, [source]), actor=inspector)
    checkpoints.save(checkpoints.for_model(source), [], based_on=1, actor=inspector)
    catalog.apply(catalog.merge_plan(target, [source]), actor=inspector)

    assert not EquipmentModel.objects.filter(pk=source.pk).exists()
    assert CheckPointList.objects.filter(label="Beispiel Alpin Testgurt alt").count() == 2
    assert checkpoints.model_rows() == []


def test_deleted_model_keeps_its_versions(inspector: User) -> None:
    gone = model()
    checkpoints.save(checkpoints.for_model(gone), POINTS, based_on=0, actor=inspector)

    catalog.delete_model(gone, actor=inspector)

    assert CheckPointList.objects.get().points == POINTS
    assert checkpoints.model_rows() == []
    assert chain.verify() == []


# --- Rechte (CLAUDE.md, Regel 5) ---


@pytest.mark.parametrize("person", list(REFUSED))
def test_only_with_valid_qualification(person: str, client: Client) -> None:
    user = REFUSED[person]()
    client.force_login(user)
    url = reverse("inspections:checkpoint_kind", args=["G"])

    with pytest.raises(PermissionDenied, match="Sachkunde"):
        checkpoints.save(harness(), POINTS, based_on=0, actor=user)
    answers = [
        client.get(url),
        client.post(url, {"punkte": "Testpunkt", "fassung": "0"}),
        client.get(reverse("inspections:checkpoint_lists")),
        client.post(
            reverse("inspections:checkpoint_model", args=[model().pk]),
            {"punkte": "Testpunkt", "fassung": "0"},
        ),
    ]

    assert [answer.status_code for answer in answers] == [403] * 4
    assert not CheckPointList.objects.exists()


@pytest.mark.parametrize("role", [Role.PPE_EXPERT, Role.ADMIN])
def test_administration_links_to_the_points(role: Role, client: Client) -> None:
    client.force_login(make_inspector(role=role))

    page = client.get(reverse("administration")).content.decode()

    assert reverse("inspections:checkpoint_lists") in page


def test_administration_hides_the_link_without_qualification(client: Client) -> None:
    client.force_login(make_inspector(qualified=False))

    page = client.get(reverse("administration")).content.decode()

    assert reverse("inspections:checkpoint_lists") not in page


# --- Seiten ---


def test_saving_in_the_browser(client: Client, inspector: User) -> None:
    client.force_login(inspector)
    url = reverse("inspections:checkpoint_kind", args=["G"])

    response = client.post(url, {"punkte": "\r\n".join(POINTS), "fassung": "0"}, follow=True)

    assert checkpoints.points_of(harness()) == POINTS
    assert "Prüfpunkte Klettergurt, Fassung 1 gespeichert." in response.content.decode()
    assert "2 Punkte · Fassung 1" in response.content.decode()


@pytest.mark.parametrize("based_on", ["0", "", "x"])
def test_refused_input_stays_on_the_page(based_on: str, client: Client, inspector: User) -> None:
    checkpoints.save(harness(), POINTS, based_on=0, actor=inspector)
    client.force_login(inspector)
    url = reverse("inspections:checkpoint_kind", args=["G"])

    response = client.post(url, {"punkte": "Testpunkt anders", "fassung": based_on})

    assert response.status_code == 400
    assert "Testpunkt anders</textarea>" in response.content.decode()
    assert checkpoints.points_of(harness()) == POINTS


def test_unknown_kind_and_model_are_not_found(client: Client, inspector: User) -> None:
    client.force_login(inspector)

    for name, value in (("checkpoint_kind", "ZZZ"), ("checkpoint_model", 999999)):
        assert client.get(reverse(f"inspections:{name}", args=[value])).status_code == 404


def test_model_is_opened_from_the_overview(client: Client, inspector: User) -> None:
    chosen = model()
    client.force_login(inspector)

    response = client.get(reverse("inspections:checkpoint_lists"), {"modell": chosen.pk})

    assert response["Location"] == reverse("inspections:checkpoint_model", args=[chosen.pk])
