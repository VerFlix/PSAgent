"""Anmeldeprotokoll der Theke außerhalb der Hash-Kette, mit Löschfrist (#171).

Anmeldungen, falsche PINs und Sperren nach Fehlversuchen an der Theke stehen in einer eigenen
Tabelle ohne Hash-Kette und werden nach der Frist gelöscht, ebenso die Anmeldeprotokolle von
django-axes. In `CounterEvent` (Hash-Kette) bleiben nur PIN und QR-Code. Alte Zeilen mit
Anmeldungen in `CounterEvent` bleiben unverändert stehen; die Kette bleibt prüfbar.
"""

from datetime import date, datetime, timedelta
from io import StringIO
from typing import Any

import pytest
from axes.models import AccessAttempt, AccessLog
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.http import HttpResponse
from django.utils import timezone

from accounts import counter
from accounts.devices import register_device
from accounts.models import CounterEvent, CounterLoginAttempt, Role, User
from core import chain
from core.models import ChainLink
from privacy import services as privacy
from psagent import backup
from tests.accounts.conftest import MakeUser
from tests.signing import signing_environment

PIN = "482915"
DAY = date(2027, 6, 1)  # Stichtag der Läufe unten
CUTOFF = DAY - timedelta(days=privacy.LOGIN_RETENTION_DAYS)


def moment(day: date, hour: int = 12) -> datetime:
    return timezone.make_aware(datetime(day.year, day.month, day.day, hour))


def ready_at_counter(user: User, admin: User) -> tuple[str, Any]:
    counter.set_pin(user, PIN, actor=user)
    code = counter.issue_qr(user, actor=user)
    device = register_device("Tablet Ausgabe", actor=admin, response=HttpResponse(), counter=True)
    return code, device


def kette_pruefen() -> int:
    with signing_environment():
        try:
            call_command("kette_pruefen", stdout=StringIO(), stderr=StringIO())
        except CommandError as error:
            return error.returncode
    return 0


# --- Wohin die Vorgänge gehen ---


@pytest.mark.django_db
def test_logins_and_failures_are_not_chained(make_user: MakeUser) -> None:
    lender, admin = make_user(Role.LENDER), make_user(Role.ADMIN)
    code, device = ready_at_counter(lender, admin)

    with pytest.raises(counter.CounterError):
        counter.authenticate(device, code, "111999")
    counter.authenticate(device, code, PIN)

    kinds = sorted(CounterLoginAttempt.objects.values_list("kind", flat=True))
    assert kinds == ["failed", "login"]
    assert list(CounterEvent.objects.values_list("kind", flat=True)) == ["pin_set", "qr_issued"]
    assert not ChainLink.objects.filter(table="accounts.CounterLoginAttempt").exists()
    assert chain.verify() == []


@pytest.mark.django_db
def test_database_refuses_logins_in_the_chained_table(make_user: MakeUser) -> None:
    """CheckConstraint: neue Zeilen in `CounterEvent` nur noch für PIN und QR-Code."""
    lender = make_user(Role.LENDER)

    for kind in ("login", "failed", "locked"):
        with pytest.raises(IntegrityError), transaction.atomic():
            CounterEvent.objects.create(user=lender, kind=kind)
    CounterEvent.objects.create(user=lender, kind="pin_set")


@pytest.mark.django_db
def test_login_log_is_left_out_of_the_zip_backup(make_user: MakeUser) -> None:
    lender = make_user(Role.LENDER)
    CounterLoginAttempt.objects.create(user=lender, kind="login")

    assert "accounts.counterloginattempt" in backup.LEFT_OUT
    assert "accounts.counterloginattempt" not in {row["model"] for row in backup.data()}


# --- Löschfrist ---


def old_and_new_entries(user: User) -> None:
    """Je Protokoll ein Eintrag vor der Frist und einer am ersten Tag danach."""
    for day in (CUTOFF - timedelta(days=1), CUTOFF):
        CounterLoginAttempt.objects.create(user=user, kind="login", at=moment(day))
        entry = AccessLog.objects.create(
            username="kim.beispiel", ip_address="127.0.0.1", user_agent="Test", path_info="/"
        )
        AccessLog.objects.filter(pk=entry.pk).update(attempt_time=moment(day))
        attempt = AccessAttempt.objects.create(
            username=f"kim.beispiel{day:%d}",
            ip_address="127.0.0.1",
            user_agent="Test",
            path_info="/",
            get_data="",
            post_data="",
            failures_since_start=1,
        )
        AccessAttempt.objects.filter(pk=attempt.pk).update(attempt_time=moment(day))


@pytest.mark.django_db
def test_dry_run_lists_counts_only(make_user: MakeUser) -> None:
    old_and_new_entries(make_user(Role.LENDER))
    out = StringIO()

    call_command("loeschfristen", "--probelauf", f"--stichtag={DAY:%Y-%m-%d}", stdout=out)

    text = out.getvalue()
    assert "würden gelöscht" in text and "Anmeldeprotokolle" in text
    assert "kim.beispiel" not in text
    assert CounterLoginAttempt.objects.count() == 2
    assert AccessLog.objects.count() == 2 and AccessAttempt.objects.count() == 2


@pytest.mark.django_db
def test_entries_older_than_the_period_are_deleted(make_user: MakeUser) -> None:
    old_and_new_entries(make_user(Role.LENDER))
    out = StringIO()

    call_command("loeschfristen", f"--stichtag={DAY:%Y-%m-%d}", stdout=out)

    keep = moment(CUTOFF)
    assert list(CounterLoginAttempt.objects.values_list("at", flat=True)) == [keep]
    assert list(AccessLog.objects.values_list("attempt_time", flat=True)) == [keep]
    assert list(AccessAttempt.objects.values_list("attempt_time", flat=True)) == [keep]
    assert "Anmeldeprotokolle" in out.getvalue() and "kim.beispiel" not in out.getvalue()


@pytest.mark.django_db
def test_active_lockout_is_kept(make_user: MakeUser) -> None:
    """Kein pauschales `axes_reset`: Eine laufende Sperre (15 Minuten) bleibt bestehen."""
    AccessAttempt.objects.create(
        username="kim.beispiel",
        ip_address="127.0.0.1",
        user_agent="Test",
        path_info="/",
        get_data="",
        post_data="",
        failures_since_start=5,
    )

    call_command("loeschfristen", stdout=StringIO())

    assert AccessAttempt.objects.filter(username="kim.beispiel").exists()


@pytest.mark.django_db
def test_erasure_on_request_leaves_the_login_log_alone(make_user: MakeUser) -> None:
    old_and_new_entries(make_user(Role.LENDER))

    with pytest.raises(CommandError):
        call_command("loeschfristen", "--entleiher=999999", stdout=StringIO())

    assert CounterLoginAttempt.objects.count() == 2


# --- Bestehende Installationen: alte Zeilen in der Hash-Kette ---

BEFORE = [("accounts", "0009_theke")]


def migrate(targets: list[tuple[str, str]]) -> None:
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)


@pytest.mark.django_db(transaction=True)
def test_old_login_rows_survive_the_migration_and_the_chain_stays_green() -> None:
    # Vor dem Zurückgehen: Das Modell kennt Spalten, die es im alten Stand noch nicht gibt (#221).
    user = User.objects.create_user(username="altbestand", role=Role.LENDER)
    migrate(BEFORE)
    try:
        for kind in ("pin_set", "login", "failed", "locked"):
            CounterEvent.objects.create(user=user, kind=kind)
        before = list(CounterEvent.objects.order_by("pk").values())
        # Nicht `chain.verify()`: Neuere Tabellen (Import-Siegel, #223) gibt es in diesem Stand
        # nicht. Ob die alten Zeilen noch zu ihren Gliedern passen, prüft es nach der Migration.
        assert ChainLink.objects.filter(table="accounts.CounterEvent").count() == len(before) == 4

        migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())

        assert list(CounterEvent.objects.order_by("pk").values()) == before
        assert chain.verify() == []
        assert kette_pruefen() == 0
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT convalidated FROM pg_constraint"
                " WHERE conname = 'accounts_counter_event_admin_kind'"
            )
            assert cursor.fetchone() == (False,)  # NOT VALID: alte Zeilen ungeprüft
        with pytest.raises(IntegrityError), transaction.atomic():
            CounterEvent.objects.create(user=user, kind="login")
    finally:
        migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
