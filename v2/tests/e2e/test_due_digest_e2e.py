"""Ende-zu-Ende: Sammelmail zu fälligen Prüfungen einstellen (#244).

Der Admin trägt Empfänger und Vorlauf ein und bestätigt mit einem virtuellen YubiKey; danach
Testmail. Die Seite passt auf jedes Gerät.
"""

import pytest
from django.core import mail
from playwright.sync_api import Page, expect

from accounts.models import Role
from inspections.models import DueDigestSetting
from tests.e2e.conftest import add_yubikey, assert_fits_width, sign_in

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_admin_sets_due_digest_with_yubikey(page: Page, site: str) -> None:
    add_yubikey(page, sign_in(page, site, Role.ADMIN))
    page.goto(f"{site}/verwaltung/")
    page.get_by_role("link", name="Sammelmail zu fälligen Prüfungen").click()

    expect(page.get_by_label("Vorlauf in Tagen")).to_have_value("30")
    page.get_by_label("Sammelmail zu Prüfungen senden").check()
    page.get_by_label("Empfänger, eine Adresse je Zeile").fill("psa@example.org")
    page.get_by_label("Vorlauf in Tagen").fill("60")
    page.get_by_role("button", name="Speichern (mit YubiKey)").click()

    expect(page.get_by_text("Sammelmail zu Prüfungen an, Einstellung gespeichert.")).to_be_visible()
    setting = DueDigestSetting.objects.get()
    assert setting.enabled and setting.recipients == ["psa@example.org"]
    assert setting.lead_days == 60

    page.get_by_role("button", name="Testmail senden").click()

    expect(page.get_by_text("Testmail an 1 Adresse(n) gesendet.")).to_be_visible()
    assert [message.to for message in mail.outbox] == [["psa@example.org"]]


def test_settings_fit_every_device(device_page: Page, site: str) -> None:
    sign_in(device_page, site, Role.ADMIN)

    device_page.goto(f"{site}/pruefung/sammelmail/")

    expect(device_page.get_by_role("heading", name="Sammelmail zu fälligen")).to_be_visible()
    assert_fits_width(device_page)
