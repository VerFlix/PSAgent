"""Migrationen `inventory.0010` bis `0012` (#224): Modelle aus dem Bestand, Fotos ziehen um."""

from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db(transaction=True)
MAKER = "Beispiel Bergsport"


def leaves() -> list[tuple[str, str]]:
    nodes: list[tuple[str, str]] = MigrationExecutor(connection).loader.graph.leaf_nodes()
    return nodes


def before() -> list[tuple[str, str]]:
    return [node for node in leaves() if node[0] != "inventory"] + [
        ("inventory", "0009_schadensfotos")
    ]


def migrate(targets: list[tuple[str, str]]) -> Any:
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def component(apps: Any, name: str, number: int, **fields: Any) -> Any:
    part = apps.get_model("inventory", "Part").objects.create(kind="product", name="Gurt")
    return apps.get_model("inventory", "Component").objects.create(
        part=part,
        position=1,
        ei=f"TST-M{number}",
        **{"manufacturer": MAKER, "model_name": name, "standard": "EN 12277", **fields},
    )


def test_existing_parts_and_photos_get_their_model() -> None:
    try:
        old = migrate(before())
        Photo = old.get_model("inventory", "Photo")
        for number, (name, fields) in enumerate(
            [
                ("KESTREL", {"standard": ""}),
                ("Kestrel", {}),
                ("Kestrel ", {"manufacturer": "beispiel  bergsport", "standard": "EN 1"}),
                ("Kestrel", {}),
                ("Anderes", {}),
                ("", {}),
            ]
        ):
            stored = component(old, name, number, **fields)
        old.get_model("inventory", "ComponentRecord").objects.create(
            component=stored,
            kind="created",
            values={"manufacturer": MAKER, "model_name": "Früher"},
        )
        for name in ("kestrel", "früher", "unbekannt"):
            Photo.objects.create(
                manufacturer_key="beispiel bergsport",
                model_key=name,
                image=f"fotos/{name}.jpg",
                thumbnail=f"fotos/{name}-klein.jpg",
            )
        own = Photo.objects.create(part=stored.part, image="fotos/x.jpg", thumbnail="fotos/y.jpg")

        new = migrate(leaves())

        models = {
            m.model_name: m for m in new.get_model("inventory", "EquipmentModel").objects.all()
        }
        assert set(models) == {"Kestrel", "Anderes", "Früher", "unbekannt"}
        assert (models["Kestrel"].manufacturer, models["Kestrel"].standard) == (MAKER, "EN 12277")
        assigned = new.get_model("inventory", "Component").objects.order_by("ei")
        names = [c.equipment_model and c.equipment_model.model_name for c in assigned]
        assert names == ["Kestrel"] * 4 + ["Anderes", None]
        assert [c.model_name for c in assigned][:3] == ["KESTREL", "Kestrel", "Kestrel "]
        photos = new.get_model("inventory", "Photo").objects.order_by("pk")
        assert [p.equipment_model and p.equipment_model.model_name for p in photos] == [
            "Kestrel",
            "Früher",
            "unbekannt",
            None,
        ]
        assert photos.get(pk=own.pk).part_id == stored.part_id

        back = migrate(before()).get_model("inventory", "Photo").objects.order_by("pk")
        assert [p.model_key for p in back] == ["kestrel", "früher", "unbekannt", ""]
    finally:
        migrate(leaves())
