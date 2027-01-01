"""Übungsinstanz leeren (#226): alle Tabellen weg, neu migrieren, hochgeladene Dateien löschen.

Gelöscht wird das ganze Schema, nicht einzelne Zeilen: Prüfprotokolle, Hash-Kette und Vorgänge
bekommen auch hier nie ein DELETE (CLAUDE.md, Regel 3), und die Trigger bleiben unberührt. Das darf
nur der Besitzer der Datenbank, also der Dienst `migrate`, nie die laufende App.
"""

import shutil
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.db import connection, transaction

from training import state

# Hält noch jemand eine Tabelle fest (App nicht angehalten), bricht das Leeren ab, statt zu warten.
LOCK_TIMEOUT = "10s"


def wipe() -> None:
    """Prüft beide Merkmale in derselben Transaktion, in der es löscht."""
    with transaction.atomic(durable=True), connection.cursor() as cursor:
        state.require()
        cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
        cursor.execute("DROP SCHEMA public CASCADE")
        cursor.execute("CREATE SCHEMA public")
        cursor.execute("GRANT USAGE ON SCHEMA public TO PUBLIC")
    call_command("migrate", interactive=False, verbosity=0)
    _clear(Path(settings.MEDIA_ROOT))


def _clear(folder: Path) -> None:
    """Leert den Ordner; er selbst bleibt (im Betrieb ist er eingehängt)."""
    for entry in folder.iterdir() if folder.is_dir() else ():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
