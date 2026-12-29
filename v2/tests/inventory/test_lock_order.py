"""Sperrreihenfolge der Stammdaten: Teil, Bauteil, Modell, dann erst die Hash-Kette (#224).

Wer die Kette schon gesperrt hat und dann auf ein Teil oder Modell wartet, blockiert sich mit
allen, die es umgekehrt machen: PostgreSQL bricht einen der beiden ab (Deadlock), und eine Person
sieht einen Serverfehler.
"""

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from django.db import connection, connections, transaction
from django.db.models import QuerySet
from django.test import Client
from django.urls import reverse

from accounts.models import Role, User
from core.chain import LOCK_KEY
from inventory import catalog
from inventory.models import Component, EquipmentModel, EventKind, Part, PartEvent
from inventory.series import create_series
from inventory.services import (
    InventoryError,
    attach_document,
    create_product,
    create_system,
    link_document,
    rename_part,
    update_component,
)
from tests.helpers import make_inspector
from tests.html_forms import form_data
from tests.inventory.conftest import component

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def trainer() -> User:
    return make_inspector(role=Role.TRAINER, qualified=False)


@pytest.fixture
def harness(trainer: User) -> Part:
    return create_product(component("TST-1", model_name="Kestrel"), actor=trainer)


@pytest.fixture
def falco(trainer: User) -> EquipmentModel:
    """Ein zweites Modell mit GAL, die ein Teil beim Wechsel dorthin bekommt."""
    values = {"manufacturer": "Beispiel Bergsport", "model_name": "Falco", "standard": ""}
    model = catalog.create_model(values, actor=trainer)
    gal = link_document("https://example.org/falco.pdf", title="GAL", actor=trainer)
    catalog.add_document(model, gal, actor=trainer)
    return model


def _someone_waits() -> bool:
    with connection.cursor() as cursor:
        # Innerhalb einer Transaktion merkt sich PostgreSQL sonst den ersten Stand.
        cursor.execute("SELECT pg_stat_clear_snapshot()")
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        return bool(cursor.fetchone()[0])


def _chain_is_free() -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [LOCK_KEY])
        return bool(cursor.fetchone()[0])


def waits_without_the_chain(held: QuerySet[Any], action: Callable[[], object]) -> bool:
    """Hält `held` fest, bis `action` daneben darauf wartet: Ist die Kette dann noch frei?"""
    errors: list[BaseException] = []

    def run() -> None:
        try:
            action()
        except BaseException as error:  # im Test gesammelt und geprüft
            errors.append(error)
        finally:
            connections.close_all()

    thread = threading.Thread(target=run)
    with transaction.atomic():
        assert list(held.select_for_update())
        thread.start()
        deadline = time.monotonic() + 10
        while not _someone_waits():
            assert thread.is_alive() and time.monotonic() < deadline, f"wartet nicht: {errors}"
            time.sleep(0.02)
        free = _chain_is_free()
    thread.join(timeout=30)
    assert errors == []
    return free


def models(name: str) -> QuerySet[EquipmentModel]:
    return EquipmentModel.objects.filter(model_name=name)


def test_new_parts_wait_for_the_model_first(trainer: User, harness: Part) -> None:
    kestrel = component("TST-2", model_name="Kestrel")
    other = component("TST-3", model_name="")

    assert waits_without_the_chain(
        models("Kestrel"), lambda: create_product(kestrel, actor=trainer)
    )
    row = {"ei": "TST-4", "serial_number": "", "size": ""}
    shared = {"designation": "Klettergurt", "size": ""}
    assert waits_without_the_chain(
        models("Kestrel"),
        lambda: create_series(models("Kestrel").get(), shared, [row], actor=trainer),
    )
    rows = [other, component("TST-5", model_name="Kestrel")]
    assert waits_without_the_chain(
        models("Kestrel"), lambda: create_system("Set", rows, actor=trainer)
    )
    assert Part.objects.count() == 4


@pytest.mark.parametrize("held", ["Kestrel", "Falco"])
def test_changing_the_model_waits_for_both_models_first(
    held: str, trainer: User, harness: Part, falco: EquipmentModel
) -> None:
    assert waits_without_the_chain(
        models(held),
        lambda: update_component(harness.components.get(), actor=trainer, model_name="Falco"),
    )
    assert harness.components.get().equipment_model == falco


def test_changing_a_component_waits_for_the_part_first(
    trainer: User, harness: Part, falco: EquipmentModel
) -> None:
    """Das Teil bekommt die GAL des neuen Modells und wird deshalb auch geändert."""
    assert waits_without_the_chain(
        Part.objects.filter(pk=harness.pk),
        lambda: update_component(harness.components.get(), actor=trainer, model_name="Falco"),
    )
    assert harness.documents.count() == 1


def test_editing_name_and_model_waits_for_the_model_first(
    client: Client, trainer: User, harness: Part, falco: EquipmentModel
) -> None:
    """Beides in einem Formular: Die neue Bezeichnung kommt vor dem Modell in die Kette."""
    client.force_login(trainer)
    url = reverse("inventory:part_edit", args=[harness.pk])
    data: dict[str, Any] = dict(form_data(client.get(url).content.decode(), "name"))
    data |= {"name": "Gurt rot", "bauteile-0-model_name": "Falco", "confirm": "1"}

    assert waits_without_the_chain(models("Falco"), lambda: client.post(url, data))

    harness.refresh_from_db()
    assert harness.name == "Gurt rot"
    assert harness.components.get().equipment_model == falco


def test_a_gal_for_many_parts_waits_for_all_parts_first(trainer: User, harness: Part) -> None:
    second = create_product(component("TST-2"), actor=trainer)
    gal = link_document("https://example.org/gurt.pdf", title="GAL", actor=trainer)

    assert waits_without_the_chain(
        Part.objects.filter(pk=second.pk),
        lambda: attach_document([harness, second], gal, actor=trainer),
    )
    assert Component.objects.filter(part__documents=gal).count() == 2


def test_a_part_retired_while_waiting_gets_no_gal(trainer: User, harness: Part) -> None:
    """Die Liste der Teile ist beim Warten auf die Sperre schon geladen, samt Vorgängen (#224)."""
    gal = link_document("https://example.org/gurt.pdf", title="GAL", actor=trainer)
    [loaded] = Part.objects.prefetch_related("events")
    PartEvent.objects.create(part=harness, kind=EventKind.RETIRED, comment="Gurtband verschlissen")

    with pytest.raises(InventoryError, match="Ausgesondert"):
        attach_document([loaded], gal, actor=trainer)

    assert not harness.documents.exists()


def test_a_component_of_a_part_retired_while_waiting_stays(trainer: User, harness: Part) -> None:
    [loaded] = Component.objects.prefetch_related("part__events")
    PartEvent.objects.create(part=harness, kind=EventKind.RETIRED, comment="Gurtband verschlissen")

    with pytest.raises(InventoryError, match="ausgesondert"):
        update_component(loaded, actor=trainer, size="L")


def test_renaming_a_model_to_a_name_just_being_used(trainer: User, harness: Part) -> None:
    """Der neue Name ist noch frei, und jemand legt gerade ein Teil mit genau diesem Namen an."""
    other = create_product(component("TST-3", model_name=""), actor=trainer)
    model = models("Kestrel").get()
    planned = catalog.plan(model, catalog.values_of(model) | {"model_name": "Neu"})
    errors: list[BaseException] = []

    def rename() -> None:
        try:
            catalog.apply(planned, actor=trainer)
        except BaseException as error:  # im Test gesammelt und geprüft
            errors.append(error)
        finally:
            connections.close_all()

    thread = threading.Thread(target=rename)
    with transaction.atomic():
        rename_part(other, "Gurt rot", actor=trainer)  # hält ab hier die Kette
        thread.start()
        deadline = time.monotonic() + 10
        while not _someone_waits():
            assert thread.is_alive() and time.monotonic() < deadline, f"wartet nicht: {errors}"
            time.sleep(0.02)
        create_product(component("TST-2", model_name="Neu"), actor=trainer)
    thread.join(timeout=30)

    assert [type(error) for error in errors] == [catalog.OutdatedPlanError]
    assert models("Kestrel").exists()
    assert Component.objects.get(ei="TST-2").equipment_model == models("Neu").get()
