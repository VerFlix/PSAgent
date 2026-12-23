"""Anmeldeprotokoll der Theke außerhalb der Hash-Kette (#171).

1. Neue Tabelle `CounterLoginAttempt` für Anmeldungen, falsche PINs und Sperren an der Theke;
   ohne Trigger und ohne Hash-Kette, mit Löschfrist (`loeschfristen`).
2. Die Prüfregel von `CounterEvent` erlaubt neu nur noch PIN und QR-Code. Auf bestehenden
   Installationen stehen dort schon Anmeldezeilen; sie bleiben unverändert in der Hash-Kette
   (CLAUDE.md, Regel 3). Deshalb legt die Migration die Regel in PostgreSQL als `NOT VALID` an:
   Sie gilt für jede neue oder geänderte Zeile, alte Zeilen prüft PostgreSQL nicht. Django kennt
   `NOT VALID` nicht; der Zustand im Modell ist die gewöhnliche Prüfregel.
"""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0009_theke"),
    ]

    operations = [
        migrations.CreateModel(
            name="CounterLoginAttempt",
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
                        choices=[
                            ("login", "an der Theke angemeldet"),
                            ("failed", "falsche PIN"),
                            ("locked", "PIN gesperrt"),
                        ],
                        max_length=20,
                        verbose_name="Vorgang",
                    ),
                ),
                (
                    "at",
                    models.DateTimeField(
                        db_index=True,
                        default=django.utils.timezone.now,
                        verbose_name="Zeitpunkt",
                    ),
                ),
            ],
            options={
                "verbose_name": "Theke-Anmeldung",
                "verbose_name_plural": "Theke-Anmeldungen",
                "ordering": ("at", "id"),
            },
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="counterevent",
                    name="accounts_counter_event_kind",
                ),
                migrations.AddConstraint(
                    model_name="counterevent",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            ("kind__in", ("pin_set", "pin_cleared", "qr_issued", "qr_revoked"))
                        ),
                        name="accounts_counter_event_admin_kind",
                    ),
                ),
            ],
            database_operations=[
                migrations.RunSQL(
                    sql=[
                        "ALTER TABLE accounts_counterevent"
                        " DROP CONSTRAINT accounts_counter_event_kind",
                        "ALTER TABLE accounts_counterevent"
                        " ADD CONSTRAINT accounts_counter_event_admin_kind"
                        " CHECK (kind IN ('pin_set', 'pin_cleared', 'qr_issued', 'qr_revoked'))"
                        " NOT VALID",
                    ],
                    reverse_sql=[
                        "ALTER TABLE accounts_counterevent"
                        " DROP CONSTRAINT accounts_counter_event_admin_kind",
                        "ALTER TABLE accounts_counterevent"
                        " ADD CONSTRAINT accounts_counter_event_kind"
                        " CHECK (kind IN ('pin_set', 'pin_cleared', 'qr_issued', 'qr_revoked',"
                        " 'login', 'failed', 'locked'))",
                    ],
                ),
            ],
        ),
        migrations.AddField(
            model_name="counterloginattempt",
            name="device",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="accounts.clubdevice",
                verbose_name="Gerät",
            ),
        ),
        migrations.AddField(
            model_name="counterloginattempt",
            name="user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
                verbose_name="Konto",
            ),
        ),
        migrations.AddConstraint(
            model_name="counterloginattempt",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ["login", "failed", "locked"])),
                name="accounts_counter_login_kind",
            ),
        ),
    ]
