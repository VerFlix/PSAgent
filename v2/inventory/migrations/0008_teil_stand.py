"""Festgehaltener Stand eines Teils: Bezeichnung und GAL, nur zum Anhängen (#223)."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

import core.append_only


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0007_foto"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PartRecord",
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
                    "kind",
                    models.CharField(
                        choices=[("created", "angelegt"), ("changed", "geändert")],
                        max_length=10,
                        verbose_name="Art",
                    ),
                ),
                (
                    "changed",
                    models.JSONField(
                        blank=True, default=list, verbose_name="geänderte Felder"
                    ),
                ),
                ("values", models.JSONField(verbose_name="Stand")),
                (
                    "at",
                    models.DateTimeField(
                        default=django.utils.timezone.now, verbose_name="Zeitpunkt"
                    ),
                ),
                (
                    "actor",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="durch",
                    ),
                ),
                (
                    "part",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="records",
                        to="inventory.part",
                        verbose_name="Teil",
                    ),
                ),
            ],
            options={
                "verbose_name": "festgehaltener Stand eines Teils",
                "verbose_name_plural": "festgehaltene Stände der Teile",
                "ordering": ("at", "id"),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ["created", "changed"])),
                        name="inventory_part_record_kind_valid",
                    )
                ],
            },
        ),
        core.append_only.AppendOnly("partrecord"),
    ]
