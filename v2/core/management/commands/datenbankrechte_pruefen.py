"""Verwaltungsbefehl: Rechte des Datenbankbenutzers der App prüfen (#169).

Im Betrieb verbindet sich die App als `psagent_app`, nicht als Besitzer der Tabellen (Rechte:
`deploy/datenbankbenutzer.sql`). Geprüft wird, was eine übernommene App nicht können darf, und
dass sie alle Tabellen lesen, beschreiben und Zeilen sperren kann. Jeder Versuch läuft in einer
Transaktion, die zurückgerollt wird: Der Befehl ändert nie etwas, auch nicht, wenn die App doch
als Besitzer verbunden ist. Auf dem Server über `datenbankbenutzer.sh --pruefen`.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection, transaction

from core.append_only import FUNCTION_NAME

APP_USER = "psagent_app"
TABLE = "core_chainlink"  # Hash-Kette; steht für alle Tabellen, die nur angehängt werden
TRIGGER = f"{TABLE}_append_only"
ATTEMPTS = (
    ("TRUNCATE", f"TRUNCATE {TABLE}"),
    ("Trigger abschalten", f"ALTER TABLE {TABLE} DISABLE TRIGGER {TRIGGER}"),
    ("Trigger löschen", f"DROP TRIGGER {TRIGGER} ON {TABLE}"),
    ("Ändern", f"UPDATE {TABLE} SET hash = hash"),  # noqa: S608 (feste Namen)
    ("Löschen", f"DELETE FROM {TABLE}"),  # noqa: S608 (feste Namen)
)
INSUFFICIENT_PRIVILEGE = "42501"

PRIVILEGES = """
SELECT c.relname,
       c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user),
       has_table_privilege(c.oid, 'SELECT') AND has_table_privilege(c.oid, 'INSERT'),
       has_table_privilege(c.oid, 'UPDATE'),
       has_table_privilege(c.oid, 'DELETE'),
       has_table_privilege(c.oid, 'TRUNCATE') OR has_table_privilege(c.oid, 'TRIGGER'),
       has_any_column_privilege(c.oid, 'UPDATE'),
       EXISTS (SELECT FROM pg_trigger t WHERE t.tgrelid = c.oid AND NOT t.tgisinternal
               AND t.tgfoid = %s::regproc)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
ORDER BY 1
"""


class _NotRefusedError(Exception):
    """Der Versuch ging durch; die Transaktion wird zurückgerollt."""


def _rows(sql: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        rows: list[tuple[Any, ...]] = cursor.fetchall()
        return rows


def _refused(statement: str) -> bool:
    """Verweigert PostgreSQL `statement` mangels Rechten? Ändert in keinem Fall etwas."""
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '5s'")
            cursor.execute(statement)
            raise _NotRefusedError
    except _NotRefusedError:
        return False
    except DatabaseError as error:
        return getattr(error.__cause__, "sqlstate", None) == INSUFFICIENT_PRIVILEGE


def checks() -> list[tuple[str, bool]]:
    """(Prüfung, bestanden) in der Reihenfolge der Ausgabe."""
    user, superuser, *powers = _rows(
        "SELECT current_user, current_setting('is_superuser') = 'on', rolsuper, rolcreaterole,"
        " rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = current_user"
    )[0]
    tables = _rows(PRIVILEGES, [FUNCTION_NAME])
    append_only = [row for row in tables if row[7]]
    mutable = [row for row in tables if not row[7]]
    results = [
        (f"Benutzer {user}", user == APP_USER),
        ("kein Superuser, legt keine Rollen und Datenbanken an", not superuser and not any(powers)),
        ("besitzt keine Tabellen", not any(row[1] for row in tables)),
    ]
    results += [
        (f"{text} auf {TABLE} verweigert", _refused(statement)) for text, statement in ATTEMPTS
    ]
    return [
        *results,
        (
            f"kein UPDATE und DELETE auf {len(append_only)} Tabellen, die nur angehängt werden",
            bool(append_only) and not any(row[3] or row[4] for row in append_only),
        ),
        ("kein TRUNCATE und keine Trigger auf allen Tabellen", not any(row[5] for row in tables)),
        (
            f"liest und schreibt alle {len(tables)} Tabellen, sperrt Zeilen (SELECT … FOR UPDATE)",
            all(row[2] and row[6] for row in tables) and all(row[3] and row[4] for row in mutable),
        ),
    ]


class Command(BaseCommand):
    help = "Prüft die Rechte des Datenbankbenutzers der App (psagent_app, #169); ändert nichts."

    def handle(self, *args: Any, **options: Any) -> None:
        results = checks()
        self.stdout.write("Datenbankbenutzer der App (#169):")
        for text, ok in results:
            self.stdout.write(f"  {'ok' if ok else 'FEHLER':<8}{text}")
        failed = sum(not ok for _, ok in results)
        if failed:
            raise CommandError(
                f"Rechte nicht in Ordnung ({failed} Fehler); "
                "Runbook: docs/runbooks/datenbankbenutzer.md"
            )
        self.stdout.write("Rechte in Ordnung.")
