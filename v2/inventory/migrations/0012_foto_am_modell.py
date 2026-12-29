"""Das Modellfoto hängt am Modell statt an Hersteller und Produktname als Text (#224)."""

from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor


def restore_keys(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Rückwärts: die Schlüssel am Foto aus dem Modell füllen."""
    Photo = apps.get_model("inventory", "Photo")
    for photo in Photo.objects.filter(part=None).select_related("equipment_model"):
        photo.manufacturer_key = photo.equipment_model.manufacturer_key
        photo.model_key = photo.equipment_model.model_key
        photo.save(update_fields=["manufacturer_key", "model_key"])


class Migration(migrations.Migration):

    dependencies = [("inventory", "0011_modelle_zuordnen")]

    operations = [
        migrations.RemoveConstraint(
            model_name="photo", name="inventory_photo_part_xor_model"
        ),
        migrations.RemoveConstraint(
            model_name="photo", name="inventory_photo_model_unique"
        ),
        migrations.RunPython(migrations.RunPython.noop, restore_keys),
        # Mit Vorgabe, damit sich die Felder rückwärts wieder anlegen lassen.
        migrations.AlterField(
            model_name="photo",
            name="manufacturer_key",
            field=models.CharField(
                default="",
                max_length=400,
                verbose_name="Hersteller (Vergleichsschlüssel)",
            ),
        ),
        migrations.AlterField(
            model_name="photo",
            name="model_key",
            field=models.CharField(
                default="",
                max_length=400,
                verbose_name="Produktname (Vergleichsschlüssel)",
            ),
        ),
        migrations.RemoveField(model_name="photo", name="manufacturer_key"),
        migrations.RemoveField(model_name="photo", name="model_key"),
        migrations.AddConstraint(
            model_name="photo",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("equipment_model__isnull", True), ("part__isnull", False)),
                    models.Q(("equipment_model__isnull", False), ("part__isnull", True)),
                    _connector="OR",
                ),
                name="inventory_photo_part_or_model",
            ),
        ),
    ]
