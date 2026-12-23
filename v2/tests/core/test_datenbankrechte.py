"""Rechte des Datenbankbenutzers der App (#169), gegen die Testdatenbank.

Im Betrieb verbindet sich die App als `psagent_app`; Besitzer der Tabellen bleibt `psagent`
(Migrationen, WAL-G). Hier läuft `deploy/datenbankbenutzer.sql` als Besitzer, danach arbeitet der
Test als `psagent_app` (`SET LOCAL ROLE`). Rolle, Rechte und alles andere verschwinden mit der
Transaktion des Tests.

Echt mit `compose.yaml` und PostgreSQL 17 läuft es im CI-Job „Sicherung und Wiederherstellung
(Probe)“ (`deploy/probe/sicherungsprobe.sh`).
"""

from collections.abc import Iterator
from io import StringIO
from pathlib import Path
from typing import Any

import psycopg.errors
import pytest
from django.apps import apps
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection, transaction
from django.test import override_settings

from accounts.models import Role, User
from core.append_only import AppendOnlyModel
from inventory import services as inventory
from tests.core.conftest import Authority

V2 = Path(__file__).resolve().parents[2]
SQL = V2 / "deploy" / "datenbankbenutzer.sql"
APP = "psagent_app"


def query(sql: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        rows: list[tuple[Any, ...]] = cursor.fetchall()
        return rows


def grant_rights() -> None:
    """Wie `datenbankbenutzer.sh`: das SQL als Besitzer der Tabellen."""
    with connection.cursor() as cursor:
        cursor.execute(SQL.read_text())


def become(role: str | None) -> None:
    with connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL ROLE {role}" if role else "RESET ROLE")


@pytest.fixture
def as_app(db: None) -> Iterator[None]:
    grant_rights()
    become(APP)
    yield
    become(None)


def error_of(statement: str) -> type[BaseException] | None:
    """Führt `statement` in einem Sicherungspunkt aus; gibt die Fehlerklasse von psycopg zurück."""
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement)
    except DatabaseError as error:
        return type(error.__cause__) if error.__cause__ else type(error)
    return None


def append_only_tables() -> set[str]:
    return {
        model._meta.db_table for model in apps.get_models() if issubclass(model, AppendOnlyModel)
    }


def public_tables() -> list[str]:
    return [
        name
        for (name,) in query(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') ORDER BY 1"
        )
    ]


# --- Rolle ---


def test_app_user_is_no_superuser_and_owns_nothing(as_app: None) -> None:
    assert query(
        "SELECT current_user, current_setting('is_superuser'), rolsuper, rolinherit,"
        " rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolcanlogin"
        " FROM pg_roles WHERE rolname = current_user"
    ) == [(APP, "off", False, False, False, False, False, False, True)]
    assert query(
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relowner = (SELECT oid FROM pg_roles"
        " WHERE rolname = current_user)"
    ) == [(0,)]


def test_existing_role_loses_extra_powers(db: None) -> None:
    """Hat jemand der Rolle mehr gegeben (Superuser, GRANT ALL), nimmt das Skript es zurück."""
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {APP} SUPERUSER CREATEDB CREATEROLE INHERIT LOGIN")
        cursor.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {APP}")

    grant_rights()

    assert query(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit FROM pg_roles WHERE rolname = %s",
        [APP],
    ) == [(False, False, False, False)]
    assert query(
        "SELECT has_table_privilege(%s, 'core_chainlink', 'TRUNCATE'),"
        " has_table_privilege(%s, 'core_chainlink', 'UPDATE'),"
        " has_table_privilege(%s, 'core_chainlink', 'DELETE')",
        [APP, APP, APP],
    ) == [(False, False, False)]


def test_rights_script_can_run_again(db: None) -> None:
    grant_rights()
    grant_rights()

    assert query("SELECT count(*) FROM pg_roles WHERE rolname = %s", [APP]) == [(1,)]


# --- Verboten ---


@pytest.mark.parametrize(
    "statement",
    [
        "TRUNCATE core_chainlink",
        "TRUNCATE accounts_user CASCADE",
        "ALTER TABLE core_chainlink DISABLE TRIGGER core_chainlink_append_only",
        "ALTER TABLE core_chainlink DISABLE TRIGGER ALL",
        "DROP TRIGGER core_chainlink_append_only ON core_chainlink",
        "ALTER TABLE lending_loan DISABLE TRIGGER USER",
        "UPDATE core_chainlink SET hash = hash",
        "DELETE FROM core_chainlink",
        "UPDATE inspections_inspectionresult SET next_due = next_due",
        "DELETE FROM accounts_accountevent",
        "CREATE OR REPLACE FUNCTION psagent_append_only() RETURNS trigger"
        " LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END'",
        "CREATE TABLE fremd (id int)",
        "ALTER TABLE core_chainlink OWNER TO psagent_app",
        f"ALTER ROLE {APP} SUPERUSER",
    ],
)
def test_app_user_cannot_get_around_append_only(as_app: None, statement: str) -> None:
    """#169: Weder TRUNCATE noch Trigger abschalten oder löschen, auch nicht über Umwege."""
    assert error_of(statement) is psycopg.errors.InsufficientPrivilege


# --- Erlaubt ---


def test_rights_on_every_table(as_app: None) -> None:
    """Lesen und schreiben überall; ändern und löschen nur, wo nicht nur angehängt wird."""
    tables = public_tables()
    append_only = append_only_tables()
    triggered = {
        name
        for (name,) in query(
            "SELECT DISTINCT tgrelid::regclass::text FROM pg_trigger"
            " WHERE tgfoid = 'psagent_append_only'::regproc AND NOT tgisinternal"
        )
    }
    assert triggered == append_only  # das Skript findet sie über den Trigger
    assert append_only <= set(tables)

    def has(table: str, privilege: str) -> bool:
        return bool(query("SELECT has_table_privilege(%s, %s)", [table, privilege])[0][0])

    for table in tables:
        assert has(table, "SELECT") and has(table, "INSERT"), table
        for privilege in ("TRUNCATE", "TRIGGER", "REFERENCES"):
            assert not has(table, privilege), (table, privilege)
        mutable = table not in append_only
        assert has(table, "UPDATE") is mutable, table
        assert has(table, "DELETE") is mutable, table
    assert (
        query(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'public' AND c.relkind = 'S'"
            " AND NOT CASE WHEN c.relkind = 'S' THEN has_sequence_privilege(c.oid, 'USAGE') END"
        )
        == []
    )


def test_app_user_can_lock_every_table(as_app: None) -> None:
    """`select_for_update()` braucht das Recht UPDATE, auch auf Tabellen, die nur angehängt
    werden (Prüfungsrunde, Sachkunde, Signaturzertifikat). Dafür gibt es UPDATE nur auf `id`."""
    for table in public_tables():
        locking = f"SELECT 1 FROM {connection.ops.quote_name(table)} LIMIT 1 FOR UPDATE"  # noqa: S608
        assert error_of(locking) is None, table


def test_tables_of_later_migrations_get_their_rights(db: None) -> None:
    """Neue Tabellen nach einer Migration: Standardrechte; nur angehängt: nach dem Skript ohne
    UPDATE und DELETE. Darum läuft das Skript nach jeder Migration (update.sh)."""
    grant_rights()
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE neu (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY)")
        cursor.execute("CREATE TABLE neu_alt (id bigserial PRIMARY KEY, wert text)")
        cursor.execute(
            "CREATE TRIGGER neu_alt_append_only BEFORE UPDATE OR DELETE ON neu_alt"
            " FOR EACH ROW EXECUTE FUNCTION psagent_append_only()"
        )
    become(APP)
    assert error_of("INSERT INTO neu DEFAULT VALUES") is None
    assert error_of("UPDATE neu SET id = id") is None
    assert error_of("INSERT INTO neu_alt (wert) VALUES ('a')") is None
    assert error_of("TRUNCATE neu") is psycopg.errors.InsufficientPrivilege
    become(None)

    grant_rights()

    become(APP)
    assert error_of("DELETE FROM neu_alt") is psycopg.errors.InsufficientPrivilege
    assert error_of("UPDATE neu_alt SET wert = wert") is psycopg.errors.InsufficientPrivilege
    assert error_of("SELECT 1 FROM neu_alt FOR UPDATE") is None
    # UPDATE auf id darf die App nur für FOR UPDATE; ein echtes UPDATE hält der Trigger auf.
    assert error_of("UPDATE neu_alt SET id = id") is psycopg.errors.RestrictViolation


# --- Betrieb als App-Benutzer ---


def test_commands_of_the_timers_and_runbooks_work_as_app_user(
    as_app: None, tsa: Authority, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Alles, was `manage.sh` im Betrieb aufruft (Timer und Runbooks), als `psagent_app`."""
    inventory.create_product({"ei": "APP-1", "designation": "Probe als App-Benutzer"})
    out = StringIO()
    witness = override_settings(
        PSAGENT_WITNESS_TO="zeuge@example.org", PSAGENT_WITNESS_DIR=str(tmp_path)
    )

    with witness:
        call_command("kettenkopf", stdout=out)
    call_command("kette_pruefen", stdout=out)
    call_command("loeschfristen", stdout=out)
    call_command("erinnerungen", stdout=out)
    call_command("notfallmappe", stdout=out)
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", "nur-fuer-tests-1234")
    call_command("createsuperuser", interactive=False, username="admin", email="a@example.org")
    call_command("passkey_einrichtung", "admin", stdout=out)
    call_command("yubikey_freigeben", "admin", stdout=out)
    call_command("axes_reset", stdout=out)
    call_command("datenbankrechte_pruefen", stdout=out)

    assert "Kette unverändert" in out.getvalue()
    assert "Rechte in Ordnung" in out.getvalue()
    assert len(mail.outbox) >= 1
    assert User.objects.get(username="admin").role == Role.ADMIN


# --- Prüfbefehl ---


def test_check_command_passes_for_the_app_user(as_app: None) -> None:
    out = StringIO()

    call_command("datenbankrechte_pruefen", stdout=out)

    text = out.getvalue()
    assert f"Benutzer {APP}" in text
    assert "TRUNCATE auf core_chainlink verweigert" in text
    assert "Trigger abschalten auf core_chainlink verweigert" in text
    assert "Trigger löschen auf core_chainlink verweigert" in text
    assert "FEHLER" not in text
    assert text.rstrip().endswith("Rechte in Ordnung.")


def test_check_command_fails_for_a_superuser(db: None) -> None:
    """Ohne Umstieg verbindet sich die App als Besitzer (Superuser): Der Befehl meldet das und
    ändert trotz erlaubtem TRUNCATE nichts (alles in zurückgerollten Transaktionen)."""
    inventory.create_product({"ei": "APP-2", "designation": "bleibt"})
    links = query("SELECT count(*) FROM core_chainlink")
    out = StringIO()

    with pytest.raises(CommandError, match="Rechte nicht in Ordnung"):
        call_command("datenbankrechte_pruefen", stdout=out)

    assert "FEHLER  kein Superuser" in out.getvalue()
    assert query("SELECT count(*) FROM core_chainlink") == links
    assert query(
        "SELECT count(*) FROM pg_trigger WHERE tgname = 'core_chainlink_append_only'"
        " AND tgenabled = 'O'"
    ) == [(1,)]
