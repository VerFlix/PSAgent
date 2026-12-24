"""Import-Siegel des Altbestands (#223): Siegel, Signatur und Ablehnungen nur zum Anhängen."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

import core.append_only


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0010_theke_anmeldeprotokoll"),
        ("legacy", "0001_initial"),
        ("lending", "0009_verlaengerung"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SealSalt",
            fields=[
                (
                    "borrower",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        primary_key=True,
                        related_name="+",
                        serialize=False,
                        to="lending.borrower",
                        verbose_name="Entleiher",
                    ),
                ),
                ("salt", models.CharField(max_length=32, verbose_name="Salt")),
            ],
            options={
                "verbose_name": "Zufallswert zum Import-Siegel",
                "verbose_name_plural": "Zufallswerte zum Import-Siegel",
            },
        ),
        migrations.CreateModel(
            name="ImportSeal",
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
                    "created_at",
                    models.DateTimeField(
                        default=django.utils.timezone.now, verbose_name="Import am"
                    ),
                ),
                ("content", models.JSONField(verbose_name="Angaben")),
                (
                    "content_sha256",
                    models.CharField(max_length=64, verbose_name="SHA-256 der Angaben"),
                ),
                (
                    "snapshot",
                    models.JSONField(verbose_name="Stand der änderbaren Zeilen"),
                ),
                ("pdf", models.BinaryField(verbose_name="PDF zum Signieren")),
                (
                    "sha256",
                    models.CharField(
                        max_length=64, unique=True, verbose_name="SHA-256 des PDFs"
                    ),
                ),
                (
                    "chain_seq",
                    models.PositiveBigIntegerField(
                        verbose_name="Nummer des Kettenkopfs"
                    ),
                ),
                (
                    "chain_hash",
                    models.CharField(max_length=64, verbose_name="Kettenkopf"),
                ),
            ],
            options={
                "verbose_name": "Import-Siegel",
                "verbose_name_plural": "Import-Siegel",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            ("sha256__regex", "^[0-9a-f]{64}$"),
                            ("content_sha256__regex", "^[0-9a-f]{64}$"),
                            ("chain_hash__regex", "^[0-9a-f]{64}$"),
                        ),
                        name="legacy_seal_sha256",
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="SealRejection",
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
                    "at",
                    models.DateTimeField(
                        default=django.utils.timezone.now, verbose_name="Zeitpunkt"
                    ),
                ),
                ("reason", models.TextField(verbose_name="Grund")),
                (
                    "uploaded_sha256",
                    models.CharField(max_length=64, verbose_name="SHA-256 der Datei"),
                ),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="hochgeladen von",
                    ),
                ),
                (
                    "seal",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="rejections",
                        to="legacy.importseal",
                        verbose_name="Siegel",
                    ),
                ),
            ],
            options={
                "verbose_name": "abgelehntes Import-Siegel",
                "verbose_name_plural": "abgelehnte Import-Siegel",
                "ordering": ("at", "id"),
            },
        ),
        migrations.CreateModel(
            name="SignedImportSeal",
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
                    "pdf",
                    models.BinaryField(verbose_name="signiertes PDF mit Zeitstempel"),
                ),
                (
                    "sha256",
                    models.CharField(
                        max_length=64, unique=True, verbose_name="SHA-256 des PDFs"
                    ),
                ),
                (
                    "uploaded_sha256",
                    models.CharField(
                        max_length=64, verbose_name="SHA-256 der hochgeladenen Datei"
                    ),
                ),
                (
                    "signed_at",
                    models.DateTimeField(verbose_name="hochgeladen und geprüft am"),
                ),
                ("stamped_at", models.DateTimeField(verbose_name="Zeitstempel")),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="signiert von",
                    ),
                ),
                (
                    "certificate",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="accounts.signingcertificate",
                        verbose_name="Signaturzertifikat",
                    ),
                ),
                (
                    "seal",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="signed",
                        to="legacy.importseal",
                        verbose_name="Import-Siegel",
                    ),
                ),
            ],
            options={
                "verbose_name": "signiertes Import-Siegel",
                "verbose_name_plural": "signierte Import-Siegel",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            ("sha256__regex", "^[0-9a-f]{64}$"),
                            ("uploaded_sha256__regex", "^[0-9a-f]{64}$"),
                        ),
                        name="legacy_signed_seal_sha256",
                    )
                ],
            },
        ),
        core.append_only.AppendOnly("importseal"),
        core.append_only.AppendOnly("signedimportseal"),
        core.append_only.AppendOnly("sealrejection"),
    ]
