"""Modellkatalog (#224, Punkt 2): Hersteller, Produktname, Norm und GAL einmal je Modell.

Dass jede Ansicht ohne Anmeldung und mit zu niedriger Rolle abweist, prüft
`tests/test_url_rights.py` für jede URL; hier stehen die Regeln der Dienste.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from accounts.models import Role, User
from core import chain
from inventory import catalog, photos
from inventory.catalog import ModelExistsError, OutdatedPlanError
from inventory.models import Component, Document, EquipmentModel, EventKind, Part, Photo
from inventory.services import (
    InventoryError,
    attach_document,
    component_problems,
    link_document,
    part_problems,
    record_event,
    rename_part,
    update_component,
)
from tests.helpers import make_inspector, make_photo
from tests.inventory.conftest import MakeProduct, MakeSystem

pytestmark = pytest.mark.django_db
OnCommit = Callable[..., AbstractContextManager[list[Callable[[], Any]]]]
MAKER = "Beispiel Bergsport"


@pytest.fixture
def trainer() -> User:
    return make_inspector(role=Role.TRAINER, qualified=False)


def first(part: Part) -> Component:
    return part.components.order_by("position")[0]


def model_of(part: Part) -> EquipmentModel:
    model = first(part).equipment_model
    assert model is not None
    return model


def gal(number: int = 1) -> Document:
    return link_document(f"https://example.org/gal/{number}.pdf", title=f"GAL {number}")


def values(model: EquipmentModel, **changed: str) -> dict[str, str]:
    return catalog.values_of(model) | changed


def change(model: EquipmentModel, actor: User | None, **changed: str) -> EquipmentModel:
    return catalog.apply(catalog.plan(model, values(model, **changed)), actor=actor)


def merge(target: EquipmentModel, *sources: EquipmentModel, actor: User | None) -> EquipmentModel:
    return catalog.apply(catalog.merge_plan(target, sources), actor=actor)


def texts(part: Part) -> tuple[str, str, str]:
    component = first(part)
    return component.manufacturer, component.model_name, component.standard


def retire(part: Part, actor: User) -> None:
    record_event(part, EventKind.RETIRED, actor=actor, comment="Testgrund")


def assert_sound() -> None:
    """Prüfwerkzeug: Stammdaten passen zum festgehaltenen Stand, die Kette ist heil."""
    assert component_problems() == [] and part_problems() == []
    assert chain.verify() == []


# --- Zuordnung ---


def test_same_spelling_shares_one_model(make_product: MakeProduct) -> None:
    """Ohne Groß-/Kleinschreibung und überzählige Leerzeichen, wie beim Modellfoto (#216)."""
    part = make_product(model_name="Kestrel")
    same = make_product(manufacturer="BEISPIEL  Bergsport ", model_name=" kestrel")
    other = make_product(model_name="Kestrel 2")

    model = model_of(part)

    assert model == model_of(same) != model_of(other)
    assert (str(model), model.standard) == (f"{MAKER} Kestrel", "EN 12277")
    assert texts(same)[:2] == ("BEISPIEL  Bergsport ", " kestrel")  # Eingabe bleibt


@pytest.mark.parametrize("missing", ["manufacturer", "model_name"])
def test_no_model_without_manufacturer_and_name(make_product: MakeProduct, missing: str) -> None:
    part = make_product(**{missing: "  "})

    assert first(part).equipment_model is None and not EquipmentModel.objects.exists()
    assert_sound()


def test_each_component_of_a_system_has_its_model(make_system: MakeSystem, trainer: User) -> None:
    part = make_system("TST-K1", "TST-K2")

    update_component(first(part), actor=trainer, model_name="Kestrel")

    names = [str(c.equipment_model) for c in part.components.order_by("position")]
    assert names == [f"{MAKER} Kestrel", f"{MAKER} Testmodell A1"]


def test_corrected_part_moves_and_leaves_no_empty_model(
    make_product: MakeProduct, trainer: User
) -> None:
    part, typo = make_product(model_name="Kestrel"), make_product(model_name="Kestrl")

    update_component(first(typo), actor=trainer, model_name="Kestrel")

    assert model_of(typo) == model_of(part) == EquipmentModel.objects.get()


def test_model_with_gal_or_photo_stays_without_parts(
    make_product: MakeProduct, trainer: User
) -> None:
    with_gal, with_photo = make_product(model_name="A"), make_product(model_name="B")
    catalog.add_document(model_of(with_gal), gal(), actor=trainer)
    photos.save_photo(
        with_photo, make_photo(), "foto.jpg", component=first(with_photo), actor=trainer
    )

    for part in (with_gal, with_photo):
        update_component(first(part), actor=trainer, model_name="C")

    assert [m.model_name for m in EquipmentModel.objects.all()] == ["A", "B", "C"]


def test_cleared_name_leaves_the_model(make_product: MakeProduct, trainer: User) -> None:
    part = make_product()

    update_component(first(part), actor=trainer, model_name="")

    assert first(part).equipment_model is None
    assert_sound()


def test_assignment_adds_no_record(make_product: MakeProduct) -> None:
    part = make_product()

    assert first(part).records.count() == 1 and part.records.count() == 1


# --- GAL am Modell ---


def test_model_gal_reaches_present_and_new_parts(
    make_product: MakeProduct, trainer: User, actor: User
) -> None:
    part, has_it, gone = make_product(), make_product(), make_product()
    document, own = gal(), gal(2)
    attach_document([has_it], document, actor=trainer)
    attach_document([part], own, actor=trainer)
    retire(gone, actor)

    added = catalog.add_document(model_of(part), document, actor=trainer)
    new = make_product()

    assert added == 1
    assert set(part.documents.all()) == {document, own}
    assert list(has_it.documents.all()) == [document] == list(new.documents.all())
    assert not gone.documents.exists()
    assert_sound()


def test_gal_comes_with_a_corrected_name(make_product: MakeProduct, trainer: User) -> None:
    part, typo = make_product(model_name="Kestrel"), make_product(model_name="Kestrl")
    catalog.add_document(model_of(part), gal(), actor=trainer)

    update_component(first(typo), actor=trainer, model_name="Kestrel")

    assert typo.documents.count() == 1
    assert_sound()


def test_removed_model_gal_stays_at_the_parts(make_product: MakeProduct, trainer: User) -> None:
    part, document = make_product(), gal()
    catalog.add_document(model_of(part), document, actor=trainer)

    catalog.remove_document(model_of(part), document, actor=trainer)

    assert list(part.documents.all()) == [document]
    assert not make_product().documents.exists()


def test_gal_of_single_parts_is_offered(make_product: MakeProduct, trainer: User) -> None:
    part, sibling, stranger = make_product(), make_product(), make_product(model_name="Anderes")
    both, single = gal(1), gal(2)
    attach_document([part, sibling, stranger], both, actor=trainer)
    attach_document([part], single, actor=trainer)

    assert catalog.part_documents(model_of(part)) == [(both, 2), (single, 1)]

    catalog.add_document(model_of(part), both, actor=trainer)
    assert catalog.part_documents(model_of(part)) == [(single, 1)]


# --- Ändern ---


def test_change_reaches_all_parts_in_stock(
    make_product: MakeProduct, trainer: User, actor: User
) -> None:
    parts = [make_product(model_name="Kestrl") for _ in range(3)]
    gone, other = make_product(model_name="Kestrl"), make_product(model_name="Anderes")
    retire(gone, actor)
    model = model_of(parts[0])

    planned = catalog.plan(model, values(model, model_name="Kestrel", standard="EN 12277 C"))
    changed = catalog.apply(planned, actor=trainer)

    assert planned.parts == 3 and changed.pk == model.pk
    assert {texts(part) for part in parts} == {(MAKER, "Kestrel", "EN 12277 C")}
    assert texts(gone)[1] == "Kestrl" and model_of(gone) == changed
    assert texts(other)[1] == "Anderes"
    record = first(parts[0]).records.order_by("-id")[0]
    assert (sorted(record.changed), record.actor) == (["model_name", "standard"], trainer)
    assert first(gone).records.count() == 1 == first(other).records.count()
    assert_sound()


def test_parts_align_only_on_request(make_product: MakeProduct, trainer: User) -> None:
    part = make_product()
    loud = make_product(manufacturer=MAKER.upper(), standard="EN 1")
    model = model_of(part)

    [(maker, [component]), (standard, _)] = catalog.grouped(catalog.deviations(model))
    catalog.apply(catalog.plan(model, values(model), align=True), actor=trainer)

    assert (maker.label, maker.old, maker.new) == ("Hersteller", MAKER.upper(), MAKER)
    assert (standard.label, standard.old) == ("gem. EN", "EN 1") and component == first(loud)
    assert texts(loud) == texts(part) and catalog.deviations(model) == []
    assert first(part).records.count() == 1


def test_new_name_keeps_the_standard_of_each_part(make_product: MakeProduct, trainer: User) -> None:
    """Die Ausgabe der Norm gehört zum Gurt; sie ändert nur, wer sie ausdrücklich ändert."""
    norms = ("EN 12277:2007", "EN 12277:2015", "")
    parts = [make_product(model_name="Kestrl", standard=norm) for norm in norms]
    model = model_of(parts[0])

    planned = catalog.plan(model, values(model, model_name="Kestrel"))
    model = catalog.apply(planned, actor=trainer)

    assert [texts(part)[1:] for part in parts] == [("Kestrel", norm) for norm in norms]
    assert {change.field for change in planned.changes} == {"model_name", "name"}
    kept = [(change.old, components) for change, components in planned.kept_rows]
    assert kept == [("EN 12277:2015", [first(parts[1])]), ("", [first(parts[2])])]

    change(model, trainer, standard="EN 12277:2015+A1")
    assert {texts(part)[2] for part in parts} == {"EN 12277:2015+A1"}
    assert_sound()


def test_generated_part_name_follows_the_model(
    make_product: MakeProduct, make_system: MakeSystem, trainer: User
) -> None:
    """„Klettergurt Kestrl“ steht in jeder Liste; eine selbst gewählte Bezeichnung bleibt."""
    typo, named = make_product(model_name="Kestrl"), make_product(model_name="Kestrl")
    rename_part(named, "Mein Kestrl", actor=trainer)
    system = make_system("TST-K3", "TST-K4")
    update_component(first(system), actor=trainer, model_name="Kestrl")
    planned = catalog.plan(model_of(typo), values(model_of(typo), model_name="Kestrel"))

    catalog.apply(planned, actor=trainer)

    assert [(c.label, c.old, c.new) for c in planned.changes if c.field == "name"] == [
        ("Bezeichnung des Teils", "Klettergurt Kestrl", "Klettergurt Kestrel")
    ]
    system_name = system.name
    for part in (typo, named, system):
        part.refresh_from_db()
    assert typo.name == "Klettergurt Kestrel" and texts(named)[1] == "Kestrel"
    assert (named.name, system.name) == ("Mein Kestrl", system_name)
    assert typo.records.order_by("-id")[0].changed == ["name"]
    assert_sound()


def test_empty_standard_never_clears_the_parts(make_product: MakeProduct, trainer: User) -> None:
    part = make_product()

    model = change(model_of(part), trainer, standard="")

    assert model.standard == "" and texts(part)[2] == "EN 12277"
    assert catalog.deviations(model) == []


def test_extra_spaces_are_named(make_product: MakeProduct) -> None:
    make_product(model_name="Kestrel")
    part = make_product(model_name="Kestrel ")

    found = catalog.deviations(model_of(part))

    assert [change.field for change in found] == ["model_name", "name"]
    assert all(change.only_spaces for change in found)


def test_name_of_another_model_is_rejected(make_product: MakeProduct, trainer: User) -> None:
    model, other = model_of(make_product(model_name="A")), model_of(make_product(model_name="B"))

    with pytest.raises(ModelExistsError) as raised:
        change(model, trainer, model_name=" b ")

    assert raised.value.model == other


def test_name_is_required(make_product: MakeProduct, trainer: User) -> None:
    with pytest.raises(InventoryError, match="Hersteller und Produktname"):
        change(model_of(make_product()), trainer, model_name=" ")


def test_nothing_happens_that_was_not_shown(make_product: MakeProduct, trainer: User) -> None:
    """Kommt nach der Vorschau ein Teil dazu, wird nichts gespeichert, sondern neu gefragt."""
    part = make_product(model_name="Kestrl")
    model = model_of(part)
    planned = catalog.plan(model, values(model, model_name="Kestrel"))
    make_product(model_name="Kestrl")

    with pytest.raises(OutdatedPlanError):
        catalog.apply(planned, actor=trainer)

    assert texts(part)[1] == "Kestrl" and model_of(part).model_name == "Kestrl"


def test_change_is_all_or_nothing(make_product: MakeProduct, trainer: User) -> None:
    """Ist ein Bauteil an der App vorbei geändert, ändert sich an keinem etwas."""
    part, tampered = make_product(), make_product()
    model = model_of(part)
    Component.objects.filter(part=tampered).update(serial_number="falsch")

    with pytest.raises(InventoryError, match="festgehaltenen Stand"):
        change(model, trainer, standard="EN 2")

    model.refresh_from_db()
    assert model.standard == texts(part)[2] == "EN 12277"


# --- Zusammenführen ---


def test_merge(make_product: MakeProduct, trainer: User, actor: User) -> None:
    part = make_product(model_name="Kestrel", standard="")
    typo = make_product(model_name="Kestrl")
    third, gone = make_product(model_name="Kestral"), make_product(model_name="Kestral")
    retire(gone, actor)
    target, others = model_of(part), (model_of(typo), model_of(third))
    catalog.add_document(target, gal(1), actor=trainer)
    catalog.add_document(others[0], gal(2), actor=trainer)

    planned = catalog.merge_plan(target, others)
    merged = catalog.apply(planned, actor=trainer)

    assert planned.model_changes == [("gem. EN", "", "EN 12277")] and planned.parts == 3
    assert merged == EquipmentModel.objects.get() == target
    assert {texts(p)[:2] for p in (part, typo, third)} == {(MAKER, "Kestrel")}
    assert [texts(p)[2] for p in (part, typo, third)] == ["", "EN 12277", "EN 12277"]
    assert merged.standard == "EN 12277"
    assert [p.documents.count() for p in (part, typo, third, gone)] == [2, 2, 2, 0]
    assert texts(gone)[1] == "Kestral" and model_of(gone) == target
    assert first(gone).records.count() == 1
    assert_sound()


def test_merge_keeps_the_standards_even_if_the_target_has_one(
    make_product: MakeProduct, trainer: User
) -> None:
    old = make_product(model_name="Kestrel", standard="EN 12277:2007")
    new = make_product(model_name="Kestrl", standard="EN 12277:2015")

    merged = merge(model_of(old), model_of(new), actor=trainer)

    assert merged.standard == texts(old)[2] == "EN 12277:2007"
    assert texts(new)[1:] == ("Kestrel", "EN 12277:2015")
    assert [change.component for change in catalog.deviations(merged)] == [first(new)]


@pytest.mark.parametrize("own", ["target", "source"])
def test_merge_keeps_different_standards_of_the_parts(
    make_product: MakeProduct, trainer: User, own: str
) -> None:
    """Sind die Angaben verschieden, bekommt auch das Modell keine Norm."""
    old = make_product(model_name="Kestrel", standard="EN 12277:2007")
    new = make_product(model_name="Kestrel", standard="EN 12277:2015")
    model = change(model_of(old), trainer, standard="")
    typo = make_product(model_name="Kestrl", standard="EN 12277:2015")
    if own == "source":
        update_component(first(old), actor=trainer, model_name="Kestrl")

    planned = catalog.merge_plan(model, [model_of(typo)])
    merged = catalog.apply(planned, actor=trainer)

    assert merged.standard == "" and planned.model_changes == []
    assert "standard" not in {change.field for change in planned.changes}
    assert [texts(part)[1:] for part in (old, new, typo)] == [
        ("Kestrel", "EN 12277:2007"),
        ("Kestrel", "EN 12277:2015"),
        ("Kestrel", "EN 12277:2015"),
    ]
    assert_sound()


def test_merge_takes_no_standard_when_the_models_disagree(
    make_product: MakeProduct, trainer: User
) -> None:
    target = make_product(model_name="Kestrel", standard="")
    others = [make_product(model_name=n, standard=s) for n, s in (("A", "EN 1"), ("B", "EN 2"))]

    planned = catalog.merge_plan(model_of(target), [model_of(part) for part in others])

    assert planned.values["standard"] == ""


def test_merge_keeps_one_photo(
    make_product: MakeProduct,
    trainer: User,
    media_root: Path,
    django_capture_on_commit_callbacks: OnCommit,
) -> None:
    parts = [make_product(model_name=name) for name in ("A", "B", "C")]
    pictures = [
        photos.save_photo(part, make_photo(), "foto.jpg", component=first(part), actor=trainer)
        for part in parts[1:]
    ]
    target, *sources = [model_of(part) for part in parts]

    planned = catalog.merge_plan(target, sources)
    with django_capture_on_commit_callbacks(execute=True):
        catalog.apply(planned, actor=trainer)

    assert (planned.photo, planned.dropped_photos) == (pictures[0], pictures[1:])
    assert Photo.objects.get() == pictures[0] and Photo.objects.get().equipment_model == target
    assert photos.photos_for(parts) == {part.pk: pictures[0] for part in parts}
    assert len(list((media_root / "fotos").iterdir())) == 2


def test_merge_with_vanished_model(make_product: MakeProduct, trainer: User) -> None:
    target, source = (model_of(make_product(model_name=name)) for name in ("A", "B"))
    planned = catalog.merge_plan(target, [source])
    merge(target, source, actor=trainer)

    with pytest.raises(OutdatedPlanError, match="gibt es nicht mehr"):
        catalog.apply(planned, actor=trainer)


def test_similar_spellings_are_suggested(make_product: MakeProduct) -> None:
    for maker, name in (
        (MAKER, "Kestrel"),
        (MAKER, "Kestral"),
        (f"{MAKER} GmbH", "Kestrel"),
        (MAKER, "Modell A5"),
        (MAKER, "Modell B5"),
        ("Muster Alpin", "Kestrel"),
    ):
        make_product(manufacturer=maker, model_name=name)

    [group] = catalog.similar(EquipmentModel.objects.all())

    assert {str(model) for model in group} == {
        f"{MAKER} Kestrel",
        f"{MAKER} Kestral",
        f"{MAKER} GmbH Kestrel",
    }


# --- Anlegen und löschen ---


def test_created_model_waits_for_its_parts(make_product: MakeProduct, trainer: User) -> None:
    model = catalog.create_model(
        {"manufacturer": MAKER, "model_name": " Kestrel  2 ", "standard": ""}, actor=trainer
    )
    catalog.add_document(model, gal(), actor=trainer)

    part = make_product(model_name="kestrel 2")

    assert model.model_name == "Kestrel 2" and model.created_by == trainer
    assert model_of(part) == model and part.documents.count() == 1
    with pytest.raises(ModelExistsError):
        catalog.create_model(catalog.values_of(model), actor=trainer)


def test_only_models_without_parts_are_deleted(
    make_product: MakeProduct, trainer: User, actor: User
) -> None:
    part = make_product()
    model = model_of(part)
    photos.save_photo(part, make_photo(), "foto.jpg", component=first(part), actor=trainer)
    document = gal()
    catalog.add_document(model, document, actor=trainer)
    retire(part, actor)
    with pytest.raises(InventoryError, match="gibt es Teile"):
        catalog.delete_model(model, actor=trainer)

    empty = catalog.create_model(values(model, model_name="Leer"), actor=trainer)
    catalog.add_document(empty, document, actor=trainer)
    catalog.delete_model(empty, actor=trainer)

    assert EquipmentModel.objects.get() == model
    assert Photo.objects.count() == 1 and Document.objects.get() == document


# --- Rechte, Datenbank, Prüfwerkzeug ---


@pytest.mark.parametrize("role", [Role.LENDER, Role.VIEWER])
def test_services_reject_lower_roles(make_product: MakeProduct, role: Role) -> None:
    person = make_inspector(role=role, qualified=False)
    model, other = model_of(make_product(model_name="A")), model_of(make_product(model_name="B"))
    actions: list[Callable[[], object]] = [
        lambda: change(model, person, standard="EN 2"),
        lambda: merge(model, other, actor=person),
        lambda: catalog.create_model(values(model, model_name="C"), actor=person),
        lambda: catalog.delete_model(model, actor=person),
        lambda: catalog.add_document(model, gal(), actor=person),
        lambda: catalog.remove_document(model, gal(), actor=person),
    ]

    for action in actions:
        with pytest.raises(PermissionDenied):
            action()
    assert EquipmentModel.objects.count() == 2


def test_database_allows_each_model_once() -> None:
    EquipmentModel.objects.create(manufacturer=MAKER, model_name="Kestrel")

    for again in ({"model_name": "KESTREL "}, {"model_name": " "}):
        with pytest.raises(IntegrityError), transaction.atomic():
            EquipmentModel.objects.create(manufacturer=MAKER, **again)


def test_wrong_assignment_in_the_database_is_found(make_product: MakeProduct) -> None:
    part, other = make_product(model_name="A"), make_product(model_name="B")
    component = first(part)
    Component.objects.filter(pk=component.pk).update(equipment_model=model_of(other))

    assert component_problems() == [
        f"Bauteil #{component.pk} (Teil #{part.pk}): Modell passt nicht zu Hersteller und "
        "Produktname."
    ]


def test_overview_counts(make_product: MakeProduct, trainer: User, actor: User) -> None:
    part, _, gone = make_product(), make_product(standard="EN 1"), make_product()
    retire(gone, actor)
    catalog.add_document(model_of(part), gal(), actor=trainer)
    empty = catalog.create_model(values(model_of(part), model_name="Leer"), actor=trainer)

    rows = {row.model: row for row in catalog.overview(EquipmentModel.objects.all())}

    used, unused = rows[model_of(part)], rows[empty]
    assert (used.parts, used.documents, used.deviating) == (2, 1, 1)
    assert (unused.parts, unused.documents, unused.deviating) == (0, 0, 0)


def test_overview_queries_do_not_grow(make_product: MakeProduct) -> None:
    def queries() -> int:
        with CaptureQueriesContext(
            connection,
        ) as captured:
            catalog.overview(EquipmentModel.objects.all())
        return len(captured)

    make_product(model_name="A")
    few = queries()
    for number in range(10):
        make_product(model_name=f"Modell {number}")

    assert queries() == few
