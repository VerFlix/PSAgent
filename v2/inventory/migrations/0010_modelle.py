"""Modell als eigener Datensatz (#224); zugeordnet wird in 0011."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0009_schadensfotos"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="EquipmentModel",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "manufacturer",
                    models.CharField(max_length=200, verbose_name="Hersteller"),
                ),
                (
                    "model_name",
                    models.CharField(max_length=200, verbose_name="Produktname"),
                ),
                (
                    "standard",
                    models.CharField(blank=True, max_length=100, verbose_name="gem. EN"),
                ),
                (
                    "manufacturer_key",
                    models.CharField(
                        editable=False,
                        max_length=600,
                        verbose_name="Hersteller (Vergleichsschlüssel)",
                    ),
                ),
                (
                    "model_key",
                    models.CharField(
                        editable=False,
                        max_length=600,
                        verbose_name="Produktname (Vergleichsschlüssel)",
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(
                        default=django.utils.timezone.now, verbose_name="angelegt am"
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "documents",
                    models.ManyToManyField(
                        blank=True,
                        related_name="equipment_models",
                        to="inventory.document",
                        verbose_name="GAL",
                    ),
                ),
            ],
            options={
                "verbose_name": "Modell",
                "verbose_name_plural": "Modelle",
                "ordering": ("manufacturer_key", "model_key"),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("manufacturer_key", "model_key"),
                        name="inventory_model_unique",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("manufacturer_key", ""), _negated=True),
                            models.Q(("model_key", ""), _negated=True),
                        ),
                        name="inventory_model_named",
                    ),
                ],
            },
        ),
        migrations.AddField(
            model_name="component",
            name="equipment_model",
            field=models.ForeignKey(
                blank=True,
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="components",
                to="inventory.equipmentmodel",
                verbose_name="Modell",
            ),
        ),
        migrations.AddField(
            model_name="photo",
            name="equipment_model",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="photo",
                to="inventory.equipmentmodel",
                verbose_name="Modell (Modellfoto)",
            ),
        ),
    ]
