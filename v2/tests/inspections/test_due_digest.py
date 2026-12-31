"""Wöchentliche Sammelmail zu fälligen PSA-Prüfungen an Vereinsadressen (#244).

Festlegung (Felix, 31.12.2026): montags; Vorlauf einstellbar, ohne Änderung 30 Tage; gesperrte
Teile stehen mit Zusatz drin, Teile ohne Prüftermin in einem eigenen Abschnitt; ausgesonderte und
„keine PSA“ fehlen. Höchstens 50 Zeilen, keine Personendaten, eigene Empfängerliste mit YubiKey.
"""

import re
from datetime import date, timedelta
from io import StringIO
from typing import Any

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.management import CommandError, call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from core.append_only import AppendOnlyError
from core.axis import monday
from inspections import due_digest
from inspections.models import DueDigestRun, DueDigestSetting
from inventory import lock_digest
from inventory.models import EventKind, Part
from inventory.services import create_product, create_system, link_document, record_event
from lending import digest
from lending.services import create_borrower, lend
from mailer.digests import DigestError, day_start
from tests.helpers import adopt_inspection, make_inspector
from tests.yubikey_client import login_with_yubikey

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
WEEK = 7 * DAY
# Der nächste Montag: Was der Test heute einstellt, gilt an diesem Tag schon.
MONDAY = monday(timezone.localdate()) + WEEK
TEAM = ["psa@example.org", "materialwart@example.org"]
FAILING = {"default": {"BACKEND": "tests.lending.test_receipts.FailingBackend"}}
SETTINGS = reverse("inspections:due_digest_settings")


def make(ei: str, due: date | None, *, name: str = "Klettergurt") -> Part:
    """Teil, dessen nächste Prüfung am Tag `due` liegt; ohne Tag noch nie geprüft."""
    part = create_product({"designation": name, "ei": ei})
    part.documents.add(link_document(f"https://example.org/gal/{ei}.pdf", title=f"GAL {ei}"))
    if due is not None:
        adopt_inspection([part], next_due=due)
    return part


@pytest.fixture
def switched_on(db: None) -> DueDigestSetting:
    return due_digest.configure(True, TEAM, actor=None)


def body(on: date = MONDAY) -> str:
    """Text der Mail, die am Tag `on` rausgeht."""
    assert due_digest.run(on).sent
    return str(mail.outbox[-1].body)


def section(text: str, title: str) -> str:
    """Zeilen unter der Überschrift, die mit `title` beginnt."""
    found = re.search(rf"^{re.escape(title)}.*\n((?:.+\n)*)", text, re.MULTILINE)
    return found.group(1) if found else ""


# --- Inhalt ---


@override_settings(PSAGENT_BASE_URL="https://psagent.example.ts.net")
def test_mail_goes_to_every_recipient_with_part_ei_and_date(switched_on: DueDigestSetting) -> None:
    make("TST-S-21", MONDAY + 10 * DAY, name="Einfachseil 50 m")

    result = due_digest.run(MONDAY)

    assert (result.sent, result.parts, result.recipients) == (True, 1, 2)
    assert [message.to for message in mail.outbox] == [[TEAM[0]], [TEAM[1]]]
    first = mail.outbox[0]
    assert first.subject == f"PSAgent: 1 PSA-Prüfung steht an ({MONDAY:%d.%m.%Y})"
    assert f"- Einfachseil 50 m (EI TST-S-21): {MONDAY + 10 * DAY:%d.%m.%Y}\n" in first.body
    until = f"{MONDAY + 30 * DAY:%Y-%m-%d}"
    assert f"https://psagent.example.ts.net/pruefung/naechste/?bis={until}" in first.body
    assert f"https://psagent.example.ts.net{SETTINGS}" in first.body
    run = DueDigestRun.objects.get()
    assert (run.week, run.parts, run.recipients) == (MONDAY, 1, 2)


def test_due_in_30_days_is_listed_in_31_days_not(switched_on: DueDigestSetting) -> None:
    make("TST-G-30", MONDAY + 30 * DAY)
    make("TST-G-31", MONDAY + 31 * DAY)

    text = body()

    assert "TST-G-30" in text and "TST-G-31" not in text


def test_lead_time_is_adjustable() -> None:
    make("TST-G-60", MONDAY + 60 * DAY)
    make("TST-G-61", MONDAY + 61 * DAY)
    due_digest.configure(True, TEAM, 60, actor=None)

    text = body()

    assert "TST-G-60" in text and "TST-G-61" not in text
    assert f"Fällig bis {MONDAY + 60 * DAY:%d.%m.%Y} (1)" in text


def test_overdue_parts_come_first_and_name_the_days(switched_on: DueDigestSetting) -> None:
    make("TST-G-1", MONDAY)
    make("TST-G-2", MONDAY - DAY)
    make("TST-G-3", MONDAY - 9 * DAY)

    text = body()

    assert section(text, "Überfällig (2)") == (
        f"- Klettergurt (EI TST-G-3): {MONDAY - 9 * DAY:%d.%m.%Y}, seit 9 Tagen\n"
        f"- Klettergurt (EI TST-G-2): {MONDAY - DAY:%d.%m.%Y}, seit 1 Tag\n"
    )
    assert "TST-G-1)" in section(text, "Fällig bis")
    assert text.index("Überfällig (") < text.index("Fällig bis")


def test_parts_never_inspected_have_their_own_section(switched_on: DueDigestSetting) -> None:
    make("TST-G-4", None)
    broken = make("TST-G-5", None)
    record_event(broken, EventKind.LOCKED, actor=make_inspector(), comment="Testgrund")

    text = body()

    assert section(text, "Noch ohne Prüftermin (2)") == (
        "- Klettergurt (EI TST-G-4)\n- Klettergurt (EI TST-G-5): gesperrt\n"
    )
    assert "Überfällig (" not in text and "Fällig bis" not in text


def test_locked_parts_are_listed_and_marked(switched_on: DueDigestSetting) -> None:
    part = make("TST-G-6", MONDAY + DAY)
    record_event(part, EventKind.LOCKED, actor=make_inspector(), comment="Naht offen, Kim fragen")

    text = body()

    assert f"(EI TST-G-6): {MONDAY + DAY:%d.%m.%Y}; gesperrt\n" in text
    assert "Naht offen" not in text and "Testperson" not in text


def test_retired_and_no_ppe_parts_are_left_out(switched_on: DueDigestSetting) -> None:
    inspector = make_inspector()
    for ei, kind in (("TST-G-7", EventKind.RETIRED), ("TST-G-8", EventKind.NO_PPE_SET)):
        for number, due in enumerate((MONDAY - DAY, MONDAY + DAY, None)):
            part = make(f"{ei}-{number}", due)
            record_event(part, kind, actor=inspector, comment="Testgrund")

    result = due_digest.run(MONDAY)

    assert not result.sent and result.reason == "nichts fällig"
    assert mail.outbox == []


def test_lent_parts_are_marked_without_any_personal_data(switched_on: DueDigestSetting) -> None:
    """Abnahme #244: verliehen ist zu sehen, von wem nicht."""
    today = timezone.localdate()
    borrower = create_borrower(
        "Kim Beispiel",
        address="Teststraße 1, 00000 Beispielstadt",
        email="kim.beispiel@example.org",
        phone="0000 000000",
    )
    options: dict[str, Any] = {
        "actor": make_inspector(role=Role.LENDER),
        "quick_check": True,
        "gal_provided": True,
        "signature": [[[1, 1], [2, 2]]],
        "signer_name": "Kim Beispiel",
    }
    late = make("TST-G-10", MONDAY + 5 * DAY)
    away = make("TST-G-11", MONDAY + 6 * DAY)
    first = lend(borrower, [late], today, today, **options)
    lend(borrower, [away], today, MONDAY, **options)

    text = body()

    assert f"(EI TST-G-10): {MONDAY + 5 * DAY:%d.%m.%Y}; " in text
    assert f"noch verliehen, Rückgabe war am {today:%d.%m.%Y} geplant" in text
    assert f"(EI TST-G-11): {MONDAY + 6 * DAY:%d.%m.%Y}; verliehen bis {MONDAY:%d.%m.%Y}" in text
    for private in ("Kim", "kim.beispiel", "Teststraße", "0000 000000", "Testperson"):
        assert private not in text
    assert f"#{first.pk}" not in text


def test_system_is_one_line_with_all_eis(switched_on: DueDigestSetting) -> None:
    system = create_system(
        "Klettersteigset",
        [
            {"designation": "Bandfalldämpfer", "ei": "TST-K-1"},
            {"designation": "Karabiner", "ei": "TST-K-2"},
        ],
    )
    adopt_inspection([system], next_due=MONDAY + DAY)

    text = body()

    assert f"- {system.name} (EI TST-K-1, TST-K-2): " in text and "(1)" in text


def test_at_most_50_lines_then_the_number_that_is_left(switched_on: DueDigestSetting) -> None:
    """Nach dem Import kann die erste Mail lang sein; Überfällige haben Vorrang."""
    for number in range(3):
        make(f"TST-U-{number}", MONDAY - 5 * DAY)
    for number in range(45):
        make(f"TST-F-{number}", MONDAY + DAY)
    for number in range(6):
        make(f"TST-N-{number}", None)

    result = due_digest.run(MONDAY)
    text = str(mail.outbox[-1].body)

    assert result.parts == 54 and DueDigestRun.objects.get().parts == 54
    assert "54 PSA-Prüfungen stehen an" in mail.outbox[-1].subject
    assert len(re.findall(r"^- ", text, re.MULTILINE)) == due_digest.MAX_LINES == 50
    assert text.count("TST-U-") == 3 and text.count("TST-F-") == 45 and text.count("TST-N-") == 2
    assert "Noch ohne Prüftermin (6)" in text and "… und 4 weitere\n" in text
    assert text.count("weitere") == 1


def test_section_without_room_still_names_its_number(switched_on: DueDigestSetting) -> None:
    for number in range(51):
        make(f"TST-U-{number}", MONDAY - DAY)
    make("TST-N-1", None)

    text = body()

    assert "… und 1 weitere\n" in section(text, "Überfällig (51)")
    assert section(text, "Noch ohne Prüftermin (1)") == "siehe Liste in PSAgent\n"
    assert "TST-N-1" not in text


def test_mail_matches_the_list_it_links_to(
    switched_on: DueDigestSetting, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Der Link „Nächste Prüfungen“ zeigt genau die Teile aus der Mail."""
    inspector = make_inspector()
    for number, offset in enumerate((-400, -1, 0, 1, 29, 30, 31, 300)):
        make(f"TST-L-{number}", MONDAY + offset * DAY)
    make("TST-L-N", None)
    for ei, kind in (("TST-L-X", EventKind.RETIRED), ("TST-L-Y", EventKind.NO_PPE_SET)):
        record_event(make(ei, MONDAY), kind, actor=inspector, comment="Testgrund")
    record_event(make("TST-L-Z", MONDAY), EventKind.LOCKED, actor=inspector, comment="Testgrund")
    text = body()
    monkeypatch.setattr("lending.services.today", lambda: MONDAY)
    client.force_login(inspector)

    link = re.search(r"/pruefung/naechste/\S*", text)
    assert link
    rows = client.get(link.group()).context["rows"]

    listed = {str(component.ei) for row in rows for component in row["part"].components.all()}
    assert set(re.findall(r"TST-L-\w", text)) == listed
    assert len(listed) == 8


def test_queries_do_not_grow_with_the_parts(switched_on: DueDigestSetting) -> None:
    make("TST-Q-0", MONDAY)
    with CaptureQueriesContext(connection) as few:
        due_digest.run(MONDAY, dry_run=True)
    for number in range(1, 8):
        make(f"TST-Q-{number}", MONDAY)

    with CaptureQueriesContext(connection) as many:
        due_digest.run(MONDAY, dry_run=True)

    assert len(few) == len(many)


# --- Rhythmus: montags, einmal je Woche ---


def test_second_run_in_the_same_week_sends_nothing(switched_on: DueDigestSetting) -> None:
    make("TST-W-1", MONDAY)
    due_digest.run(MONDAY)
    make("TST-W-2", MONDAY)

    for offset in range(7):
        assert due_digest.run(MONDAY + offset * DAY).reason == "diese Woche schon gesendet"
    assert len(mail.outbox) == 2

    assert due_digest.run(MONDAY + WEEK).parts == 2
    assert len(mail.outbox) == 4 and DueDigestRun.objects.count() == 2


@override_settings(MAILERS=FAILING)
def test_failed_send_is_not_recorded_and_raises(switched_on: DueDigestSetting) -> None:
    make("TST-W-3", MONDAY)

    with pytest.raises(DigestError):
        due_digest.run(MONDAY)

    assert not DueDigestRun.objects.exists()


def test_a_missed_monday_is_made_up_for_on_the_next_day(switched_on: DueDigestSetting) -> None:
    make("TST-W-4", MONDAY)

    result = due_digest.run(MONDAY + DAY)

    assert result.sent
    run = DueDigestRun.objects.get()
    assert run.week == MONDAY
    assert "seit 1 Tag" in mail.outbox[0].body
    assert due_digest.run(MONDAY + 2 * DAY).reason == "diese Woche schon gesendet"


def test_nothing_due_on_monday_settles_the_week(switched_on: DueDigestSetting) -> None:
    """Was erst dienstags dazukommt, steht in der Mail am nächsten Montag."""
    part = make("TST-W-5", MONDAY + 31 * DAY)

    assert due_digest.run(MONDAY).reason == "nichts fällig"
    assert due_digest.run(MONDAY + DAY).reason == "diese Woche schon geprüft, nichts fällig"
    assert mail.outbox == []
    run = DueDigestRun.objects.get()
    assert (run.week, run.parts, run.recipients) == (MONDAY, 0, 0)

    assert due_digest.run(MONDAY + WEEK).sent
    assert str(part.components.get().ei) in mail.outbox[0].body


def test_switched_on_during_the_week_waits_for_monday() -> None:
    make("TST-W-6", MONDAY)
    tuesday = MONDAY + DAY
    DueDigestSetting.objects.create(enabled=True, recipients=TEAM, at=day_start(tuesday))

    assert due_digest.run(MONDAY + 2 * DAY).reason == "wieder am Montag"
    assert not DueDigestRun.objects.exists()
    assert due_digest.run(MONDAY + WEEK).sent


def test_switched_on_on_monday_after_the_run_sends_on_tuesday() -> None:
    make("TST-W-11", MONDAY)
    evening = day_start(MONDAY + DAY) - timedelta(hours=5)
    DueDigestSetting.objects.create(enabled=True, recipients=TEAM, at=evening)

    assert due_digest.run(MONDAY + DAY).sent


def test_correcting_an_address_does_not_cancel_the_retry(switched_on: DueDigestSetting) -> None:
    """Am Montag gescheitert, Adresse am Dienstag berichtigt: Am Mittwoch geht die Mail raus."""
    make("TST-W-7", MONDAY)
    tuesday = MONDAY + DAY
    DueDigestSetting.objects.create(
        enabled=True, recipients=["neu@example.org"], at=day_start(tuesday)
    )

    assert due_digest.run(MONDAY + 2 * DAY).sent
    assert [message.to for message in mail.outbox] == [["neu@example.org"]]


def test_switched_off_or_never_set_sends_nothing() -> None:
    make("TST-W-8", MONDAY)
    assert due_digest.run(MONDAY).reason == "aus"

    due_digest.configure(True, TEAM, actor=None)
    due_digest.configure(False, TEAM, actor=None)
    assert due_digest.run(MONDAY).reason == "aus"
    assert mail.outbox == [] and not DueDigestRun.objects.exists()


def test_dry_run_neither_sends_nor_records(switched_on: DueDigestSetting) -> None:
    assert due_digest.run(MONDAY, dry_run=True).reason == "nichts fällig"
    make("TST-W-9", MONDAY)

    result = due_digest.run(MONDAY, dry_run=True)

    assert (result.sent, result.parts, result.recipients) == (False, 1, 2)
    assert mail.outbox == [] and not DueDigestRun.objects.exists()


def test_recipients_of_the_other_digests_get_nothing() -> None:
    digest.configure(True, ["vorstand@example.org"], actor=None)
    lock_digest.configure(True, ["sperren@example.org"], actor=None)
    make("TST-W-10", MONDAY)

    call_command("erinnerungen", f"--stichtag={MONDAY:%Y-%m-%d}", stdout=StringIO())

    assert mail.outbox == []


# --- Einstellungen ---


def test_settings_are_appended_and_the_latest_counts() -> None:
    due_digest.configure(True, ["a@example.org"], 90, actor=None)
    due_digest.configure(True, [" B@example.org ", "b@example.org"], actor=None)

    setting = due_digest.current()
    assert setting and setting.enabled and setting.recipients == ["B@example.org"]
    assert setting.lead_days == 30 and DueDigestSetting.objects.count() == 2
    with pytest.raises(AppendOnlyError):
        DueDigestSetting.objects.update(enabled=False)


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM inspections_duedigestsetting",
        "UPDATE inspections_duedigestsetting SET lead_days = 60",
        "DELETE FROM inspections_duedigestrun",
        "UPDATE inspections_duedigestrun SET parts = 9",
    ],
)
def test_database_refuses_changes(statement: str, switched_on: DueDigestSetting) -> None:
    due_digest.run(MONDAY)

    with (
        pytest.raises(DatabaseError, match="ist nur zum Anhängen"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(statement)


@pytest.mark.parametrize(
    ("on", "addresses", "lead", "text"),
    [
        (True, [], 30, "Mindestens eine Adresse"),
        (True, ["keine-adresse"], 30, "keine gültige E-Mail-Adresse"),
        (True, [f"m{i}@example.org" for i in range(11)], 30, "Höchstens 10 Adressen"),
        (True, TEAM, 6, "Vorlauf: 7 bis 365 Tage"),
        (False, TEAM, 366, "Vorlauf: 7 bis 365 Tage"),
    ],
)
def test_invalid_settings_are_rejected(
    on: bool, addresses: list[str], lead: int, text: str
) -> None:
    with pytest.raises(DigestError, match=text):
        due_digest.configure(on, addresses, lead, actor=None)

    assert not DueDigestSetting.objects.exists()


@pytest.mark.parametrize("lead", [6, 366])
def test_database_limits_the_lead_time(lead: int) -> None:
    with pytest.raises(IntegrityError, match="lead_days"), transaction.atomic():
        DueDigestSetting.objects.create(enabled=True, recipients=TEAM, lead_days=lead)


@pytest.mark.parametrize("role", [Role.PPE_EXPERT, Role.TRAINER, Role.LENDER, Role.VIEWER])
def test_only_admin_changes_settings(role: Role) -> None:
    due_digest.configure(True, TEAM, actor=make_inspector(role=Role.ADMIN))
    with pytest.raises(PermissionDenied):
        due_digest.configure(True, TEAM, actor=make_inspector(role=role))
    with pytest.raises(PermissionDenied):
        due_digest.send_test(actor=make_inspector(role=role))

    assert DueDigestSetting.objects.count() == 1 and mail.outbox == []


def test_test_mail_names_no_parts(switched_on: DueDigestSetting) -> None:
    make("TST-T-1", MONDAY)

    count = due_digest.send_test(actor=make_inspector(role=Role.ADMIN))

    assert count == 2 and "Testmail" in mail.outbox[0].subject
    assert all("TST-T-1" not in m.body and "Testperson" not in m.body for m in mail.outbox)
    assert not DueDigestRun.objects.exists()


def test_test_mail_needs_recipients() -> None:
    with pytest.raises(DigestError, match="keine Empfänger"):
        due_digest.send_test(actor=None)


# --- Oberfläche ---


def test_admin_changes_settings_with_yubikey(client: Client) -> None:
    admin = make_inspector(role=Role.ADMIN)
    login_with_yubikey(client, admin)

    page = client.get(SETTINGS)
    assert page.status_code == 200 and page.context["lead"] == "30"
    response = client.post(
        SETTINGS, {"an": "on", "empfaenger": "\n".join(TEAM), "vorlauf": "60"}, follow=True
    )

    setting = DueDigestSetting.objects.get()
    assert setting.enabled and setting.recipients == TEAM and setting.actor == admin
    assert setting.lead_days == 60 and response.context["lead"] == "60"
    assert "Sammelmail zu Prüfungen an, Einstellung gespeichert." in response.content.decode()


def test_change_without_yubikey_is_refused(client: Client) -> None:
    client.force_login(make_inspector(role=Role.ADMIN))

    response = client.post(SETTINGS, {"an": "on", "empfaenger": TEAM[0], "vorlauf": "30"})

    assert response.status_code == 403
    assert not DueDigestSetting.objects.exists()


@pytest.mark.parametrize("role", [Role.PPE_EXPERT, Role.TRAINER, Role.LENDER, Role.VIEWER])
def test_other_roles_do_not_reach_the_settings(role: Role, client: Client) -> None:
    due_digest.configure(True, TEAM, actor=None)
    client.force_login(make_inspector(role=role))

    assert client.get(SETTINGS).status_code == 403
    assert client.post(SETTINGS, {"an": "on"}).status_code == 403
    assert client.post(reverse("inspections:due_digest_test")).status_code == 403
    assert DueDigestSetting.objects.count() == 1 and mail.outbox == []


@pytest.mark.parametrize(
    ("addresses", "lead", "text"),
    [
        ("keine-adresse", "30", "keine gültige E-Mail-Adresse"),
        (TEAM[0], "", "Vorlauf: 7 bis 365 Tage"),
        (TEAM[0], "viel", "Vorlauf: 7 bis 365 Tage"),
        (TEAM[0], "-30", "Vorlauf: 7 bis 365 Tage"),
        (TEAM[0], "9" * 5000, "Vorlauf: 7 bis 365 Tage"),
    ],
)
def test_invalid_input_is_shown_not_stored(
    addresses: str, lead: str, text: str, client: Client
) -> None:
    login_with_yubikey(client, make_inspector(role=Role.ADMIN))

    response = client.post(SETTINGS, {"an": "on", "empfaenger": addresses, "vorlauf": lead})

    assert response.status_code == 200 and text in response.content.decode()
    assert response.context["text"] == addresses and response.context["lead"] == lead
    assert not DueDigestSetting.objects.exists()


def test_test_mail_button(client: Client, switched_on: DueDigestSetting) -> None:
    client.force_login(make_inspector(role=Role.ADMIN))

    response = client.post(reverse("inspections:due_digest_test"), follow=True)

    assert "Testmail an 2 Adresse(n) gesendet." in response.content.decode()
    assert len(mail.outbox) == 2


def test_page_shows_the_last_weeks(client: Client, switched_on: DueDigestSetting) -> None:
    due_digest.run(MONDAY)
    make("TST-O-1", MONDAY + WEEK)
    due_digest.run(MONDAY + WEEK)
    client.force_login(make_inspector(role=Role.ADMIN))

    page = client.get(SETTINGS).content.decode()

    assert f"Woche ab {MONDAY + WEEK:%d.%m.%Y}: 1 Teil an 2 Adressen" in page
    assert f"Woche ab {MONDAY:%d.%m.%Y}: nichts fällig, keine Mail" in page


# --- Täglicher Befehl ---


def command(on: date, *options: str) -> str:
    out = StringIO()
    call_command("erinnerungen", f"--stichtag={on:%Y-%m-%d}", *options, stdout=out)
    return out.getvalue()


def test_command_sends_without_naming_parts_or_addresses(switched_on: DueDigestSetting) -> None:
    make("TST-B-1", MONDAY)

    text = command(MONDAY)

    assert "Sammelmail zu Prüfungen: 1 Teil(e) an 2 Adresse(n) gesendet." in text
    assert "TST-B-1" not in text and "example.org" not in text
    assert "Sammelmail zu Prüfungen: nicht gesendet (diese Woche schon gesendet)." in command(
        MONDAY + DAY
    )


def test_command_dry_run(switched_on: DueDigestSetting) -> None:
    make("TST-B-2", MONDAY)

    text = command(MONDAY, "--probelauf")

    assert "Probelauf: Sammelmail zu Prüfungen mit 1 Teil(en) an 2 Adresse(n)." in text
    assert mail.outbox == [] and not DueDigestRun.objects.exists()


@override_settings(MAILERS=FAILING)
def test_command_fails_when_the_mail_fails(switched_on: DueDigestSetting) -> None:
    """Ein Fehler soll das Monitoring auslösen (Herzschlag des Timers, #24)."""
    make("TST-B-3", MONDAY)

    with pytest.raises(CommandError, match="Sammelmail zu Prüfungen: "):
        command(MONDAY)


def test_command_sends_even_when_the_other_digests_fail(
    switched_on: DueDigestSetting, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise DigestError("Sammelmail an 1 von 1 Adresse(n) gescheitert.")

    monkeypatch.setattr("lending.digest.run", broken)
    monkeypatch.setattr("inventory.lock_digest.run", broken)
    make("TST-B-4", MONDAY)

    with pytest.raises(CommandError, match=r"^Sammelmail: .* Sammelmail zu Sperren: "):
        command(MONDAY)

    assert len(mail.outbox) == 2 and DueDigestRun.objects.exists()
