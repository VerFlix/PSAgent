"""Sofort-Mail an die Sachkundigen bei „Unsicher“ (#234).

Festlegung (Felix, 01.01.2027): nur bei „Unsicher“, an die Empfänger der Sammelmail zu neuen
Sperren, eigener Schalter, anfangs aus; Teil und Kommentar, kein Foto, nichts über den Entleiher.
Die Sperre bleibt, auch wenn die Mail scheitert.
"""

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.test import Client, override_settings
from django.urls import reverse

from accounts.models import Role
from core.append_only import AppendOnlyError
from inventory import lock_digest, unsure_mail
from inventory.models import EventKind, LockDigestSetting, Part, PartEvent, UnsureMailSetting
from lending.models import Borrower, Loan, LoanStatus
from mailer.digests import DigestError, send_each
from tests.counter.conftest import MakePart
from tests.counter.test_returns import DAMAGE, REASON, lent_out, return_url, take_back
from tests.counter.test_unsure import COMMENT, SENTENCE, ready_to_sign, unsure_url
from tests.helpers import make_inspector
from tests.yubikey_client import login_with_yubikey

pytestmark = pytest.mark.django_db
FAILING = {"default": {"BACKEND": "tests.lending.test_receipts.FailingBackend"}}
TEAM = ["psa@example.org", "materialwart@example.org"]
PAGE = reverse("inventory:lock_digest_settings")
SWITCH = reverse("inventory:unsure_mail_settings")


@pytest.fixture
def switched_on(db: None) -> None:
    """Sofort-Mail an, die tägliche Sammelmail aus."""
    lock_digest.configure(False, TEAM, actor=None)
    unsure_mail.configure(True, actor=None)


def give_back(client: Client, loan: Loan, **extra: object) -> str:
    data = {"unsicher": loan.pk, f"unsicher-{loan.pk}-comment": SENTENCE, **extra}
    response = client.post(return_url(loan.booking), take_back(**data), follow=True)
    return response.content.decode()


def lock_comments(part: Part) -> list[str]:
    events = PartEvent.objects.filter(part=part, kind=EventKind.LOCKED)
    return list(events.values_list("comment", flat=True))


# --- Inhalt ---


def test_return_sends_part_and_comment_but_no_borrower(
    switched_on: None, client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    doubtful, fine = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    booking = lent_out(borrower, [doubtful, fine], 3)

    give_back(
        client_lender,
        booking.loans.get(part=doubtful),
        zurueck=booking.loans.get(part=fine).pk,
        comment="Gruppe Alpha, Tel. 0000",
    )

    assert [message.to for message in mail.outbox] == [[address] for address in TEAM]
    message = mail.outbox[0]
    assert message.subject == "PSAgent: 1 Teil zu entscheiden"
    for wanted in ("Klettergurt", "DAV-HL-G-1", COMMENT, reverse("inventory:decisions")):
        assert wanted in message.body
    assert not message.attachments and "DAV-HL-G-2" not in message.body
    text = f"{message.subject} {message.body}"
    for private in ("Kim", "Beispiel", "Teststraße", "kim@", "Gruppe Alpha", return_url(booking)):
        assert private not in text
    assert f"Nr. {booking.pk}" not in text


def test_checkout_sends_too(
    switched_on: None, client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    part = make_part("DAV-HL-G-1")
    ready_to_sign(client_lender, borrower, part)

    client_lender.post(unsure_url(part), {"comment": SENTENCE})

    assert len(mail.outbox) == 2 and COMMENT in mail.outbox[0].body
    assert "Kim" not in f"{mail.outbox[0].subject} {mail.outbox[0].body}"


def test_several_doubts_share_one_mail(
    switched_on: None, client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    booking = lent_out(borrower, [make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")], 3)
    loans = list(booking.loans.all())
    sentences = {f"unsicher-{loan.pk}-comment": SENTENCE for loan in loans}

    client_lender.post(
        return_url(booking), take_back(unsicher=[loan.pk for loan in loans], **sentences)
    )

    assert len(mail.outbox) == len(TEAM)
    assert mail.outbox[0].subject == "PSAgent: 2 Teile zu entscheiden"
    assert "DAV-HL-G-1" in mail.outbox[0].body and "DAV-HL-G-2" in mail.outbox[0].body


# --- Wann keine Mail ---


def test_damage_and_other_locks_send_nothing(
    switched_on: None, client_lender: Client, make_part: MakePart, borrower: Borrower
) -> None:
    damaged, reported = make_part("DAV-HL-G-1"), make_part("DAV-HL-G-2")
    loan = lent_out(borrower, [damaged], 3).loans.get()

    client_lender.post(
        return_url(loan.booking), take_back(schaden=loan.pk, **{REASON: "Sturz belastet"})
    )
    client_lender.post(
        DAMAGE,
        {"sperren": "1", "teil": reported.pk, "reason": "Sturz belastet", "comment": "Riss"},
    )

    assert damaged.is_locked() and reported.is_locked() and mail.outbox == []


@pytest.mark.parametrize("state", ["nie eingestellt", "aus", "ohne Empfänger"])
def test_off_sends_nothing(
    client_lender: Client, make_part: MakePart, borrower: Borrower, state: str
) -> None:
    lock_digest.configure(True, TEAM, actor=None)  # die Sammelmail allein schaltet sie nicht ein
    if state != "nie eingestellt":
        unsure_mail.configure(True, actor=None)
    if state == "aus":
        unsure_mail.configure(False, actor=None)
    if state == "ohne Empfänger":
        lock_digest.configure(False, [], actor=None)
    part = make_part("DAV-HL-G-1")

    text = give_back(client_lender, lent_out(borrower, [part], 3).loans.get())

    assert part.is_locked() and mail.outbox == [] and unsure_mail.FAILED not in text


# --- Die Sperre hängt nie an der Mail ---


@pytest.mark.parametrize("way", ["Ausgabe", "Rückgabe"])
@pytest.mark.parametrize("failure", ["Versand", "Vorlage"])
def test_part_is_locked_even_if_the_mail_fails(
    switched_on: None,
    client_lender: Client,
    make_part: MakePart,
    borrower: Borrower,
    monkeypatch: pytest.MonkeyPatch,
    way: str,
    failure: str,
) -> None:
    part = make_part("DAV-HL-G-1")
    if failure == "Vorlage":

        def fail(*args: object) -> str:
            raise ValueError

        monkeypatch.setattr("inventory.unsure_mail.render_to_string", fail)
    with override_settings(MAILERS=FAILING):
        if way == "Ausgabe":
            ready_to_sign(client_lender, borrower, part)
            page = client_lender.post(unsure_url(part), {"comment": SENTENCE}, follow=True)
            text = page.content.decode()
        else:
            loan = lent_out(borrower, [part], 3).loans.get()
            text = give_back(client_lender, loan)
            loan.refresh_from_db()
            assert loan.status == LoanStatus.RETURNED

    assert lock_comments(part) == [COMMENT] and mail.outbox == []
    assert unsure_mail.FAILED in text


def test_no_further_attempts_when_time_is_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """An der Theke wartet jemand: Hängt der Mailserver, folgen keine weiteren Versuche."""
    clock = iter([0.0, 0.0, 15.0])
    monkeypatch.setattr("mailer.digests.monotonic", lambda: next(clock))

    with pytest.raises(DigestError, match="1 von 2"):
        send_each("Betreff", "Text", TEAM, seconds=10)

    assert [message.to for message in mail.outbox] == [[TEAM[0]]]


# --- Schalter ---


def test_admin_switches_with_yubikey(client: Client) -> None:
    lock_digest.configure(False, TEAM, actor=None)
    admin = make_inspector(role=Role.ADMIN)
    login_with_yubikey(client, admin)

    page = client.post(SWITCH, {"sofort": "on"}, follow=True)

    setting = UnsureMailSetting.objects.get()
    assert setting.enabled and setting.actor == admin
    assert "Sofort-Mail bei „Unsicher“ an." in page.content.decode()
    assert LockDigestSetting.objects.count() == 1  # Stand der Sammelmail unberührt


def test_switch_needs_recipients(client: Client) -> None:
    login_with_yubikey(client, make_inspector(role=Role.ADMIN))

    page = client.post(SWITCH, {"sofort": "on"}, follow=True)

    assert "Bitte zuerst oben mindestens einen Empfänger" in page.content.decode()
    assert not UnsureMailSetting.objects.exists()


def test_page_warns_if_recipients_are_gone(client: Client, switched_on: None) -> None:
    client.force_login(make_inspector(role=Role.ADMIN))
    assert "deshalb geht keine Sofort-Mail raus" not in client.get(PAGE).content.decode()

    lock_digest.configure(False, [], actor=None)

    assert "deshalb geht keine Sofort-Mail raus" in client.get(PAGE).content.decode()


def test_switch_without_yubikey_is_refused(client: Client) -> None:
    lock_digest.configure(False, TEAM, actor=None)
    client.force_login(make_inspector(role=Role.ADMIN))

    assert client.post(SWITCH, {"sofort": "on"}).status_code == 403
    assert not UnsureMailSetting.objects.exists()


@pytest.mark.parametrize("role", [role for role in Role if role != Role.ADMIN])
def test_only_admin_switches(client: Client, role: Role) -> None:
    lock_digest.configure(False, TEAM, actor=None)
    user = make_inspector(role=role)
    login_with_yubikey(client, user)

    assert client.post(SWITCH, {"sofort": "on"}).status_code == 403
    with pytest.raises(PermissionDenied):
        unsure_mail.configure(True, actor=user)
    assert not UnsureMailSetting.objects.exists()


def test_setting_is_append_only(switched_on: None) -> None:
    setting = UnsureMailSetting.objects.get()
    with pytest.raises(AppendOnlyError):
        setting.save()
    with pytest.raises(AppendOnlyError):
        setting.delete()
