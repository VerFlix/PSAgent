"""Vorhandene Bauteile und Modellfotos ihrem Modell zuordnen (#224).

Gleich ist, was sich nur in Groß-/Kleinschreibung und Leerzeichen unterscheidet, wie bisher beim
Modellfoto (#216). Ähnliche Schreibweisen führt erst ein Mensch zusammen. Am Bauteil selbst ändert
sich nichts außer dem Verweis; der festgehaltene Stand bleibt gültig.
"""

from collections import Counter, defaultdict
from collections.abc import Iterator

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

Key = tuple[str, str]


def _clean(value: str) -> str:
    return " ".join(value.split())


def _key(manufacturer: str, model_name: str) -> Key:
    return _clean(manufacturer).casefold(), _clean(model_name).casefold()


def _former_names(apps: Apps) -> Iterator[tuple[str, str]]:
    """Schreibweisen aus der Geschichte der Bauteile, neueste zuerst."""
    records = apps.get_model("inventory", "ComponentRecord").objects.order_by("-id")
    for values in records.values_list("values", flat=True).iterator():
        yield str(values.get("manufacturer", "")), str(values.get("model_name", ""))


def assign(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    Component = apps.get_model("inventory", "Component")
    EquipmentModel = apps.get_model("inventory", "EquipmentModel")
    Photo = apps.get_model("inventory", "Photo")

    names: dict[Key, Counter[tuple[str, str]]] = defaultdict(Counter)
    standards: dict[Key, Counter[str]] = defaultdict(Counter)
    members: dict[Key, list[int]] = defaultdict(list)
    for component in Component.objects.order_by("pk"):
        key = _key(component.manufacturer, component.model_name)
        if not all(key):
            continue
        names[key][_clean(component.manufacturer), _clean(component.model_name)] += 1
        members[key].append(component.pk)
        if standard := _clean(component.standard):
            standards[key][standard] += 1

    # Ein Modellfoto, zu dem es kein Bauteil mehr gibt: Schreibweise aus der Geschichte.
    pictures = {(p.manufacturer_key, p.model_key): p for p in Photo.objects.filter(part=None)}
    if missing := set(pictures) - set(names):
        for manufacturer, model_name in _former_names(apps):
            if (key := _key(manufacturer, model_name)) in missing and key not in names:
                names[key][_clean(manufacturer), _clean(model_name)] += 1
        for key in missing - set(names):
            names[key][key] += 1

    for key in sorted(names):
        [((manufacturer, model_name), _)] = names[key].most_common(1)
        usual = standards[key].most_common(1)
        model = EquipmentModel.objects.create(
            manufacturer=manufacturer,
            model_name=model_name,
            standard=usual[0][0] if usual else "",
            manufacturer_key=key[0],
            model_key=key[1],
        )
        Component.objects.filter(pk__in=members[key]).update(equipment_model=model)
        if key in pictures:
            Photo.objects.filter(pk=pictures[key].pk).update(equipment_model=model)


class Migration(migrations.Migration):

    dependencies = [("inventory", "0010_modelle")]

    operations = [migrations.RunPython(assign, migrations.RunPython.noop)]
