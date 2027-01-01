"""Im Übungsmodus verlässt keine Mail den Server; der Zeuge der Hash-Kette bleibt aus (#226)."""

import importlib
import re
import sys
from io import StringIO
from pathlib import Path

import pytest
from django.core import mail
from django.core.exceptions import ImproperlyConfigured
from django.core.mail import EmailMessage
from django.core.management import call_command
from django.test import override_settings

from accounts.models import Role
from core.models import WitnessHead
from inspections import due_digest
from inventory import lock_digest, unsure_mail
from inventory.lock_reasons import FixedReason, lock_text
from inventory.models import EventKind
from inventory.services import create_product, record_event
from lending import digest
from mailer.graph import GraphEmailBackend, GraphError
from tests.helpers import make_inspector
from training.mail import TrainingMailBackend
from training.models import TrainingMail

V2 = Path(__file__).resolve().parents[2]
BACKEND = "training.mail.TrainingMailBackend"


@pytest.fixture
def prod_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Pflichtwerte für `prod`; lädt die Module frisch und stellt die alten danach wieder her."""
    for name in ("DJANGO_SECRET_KEY", "POSTGRES_PASSWORD"):
        monkeypatch.setenv(name, "nur-test-" * 6)
    for name in ("DJANGO_ALLOWED_HOSTS", "PSAGENT_WEBAUTHN_RP_ID"):
        monkeypatch.setenv(name, "uebung.example.ts.net")
    for name in ("DJANGO_CSRF_TRUSTED_ORIGINS", "PSAGENT_WEBAUTHN_ORIGINS"):
        monkeypatch.setenv(name, "https://uebung.example.ts.net")
    for name in ("base", "prod"):
        monkeypatch.delitem(sys.modules, f"psagent.settings.{name}", raising=False)
    return monkeypatch


def backend(name: str) -> str:
    settings = importlib.import_module(f"psagent.settings.{name}")
    return str(settings.MAILERS["default"]["BACKEND"])


@pytest.mark.parametrize("name", ["base", "prod"])
@pytest.mark.parametrize("wanted", [None, "mailer.graph.GraphEmailBackend"])
def test_training_overrides_every_mail_setting(
    prod_env: pytest.MonkeyPatch, name: str, wanted: str | None
) -> None:
    prod_env.setenv("PSAGENT_TRAINING", "1")
    if wanted:
        prod_env.setenv("PSAGENT_MAIL_BACKEND", wanted)

    assert backend(name) == BACKEND


@pytest.mark.parametrize("value", ["", "0"])
def test_real_instance_still_sends(prod_env: pytest.MonkeyPatch, value: str) -> None:
    prod_env.setenv("PSAGENT_TRAINING", value)

    assert backend("prod") == "mailer.graph.GraphEmailBackend"


@pytest.mark.parametrize("value", ["true", "ja", "2", "on"])
def test_unclear_switch_stops_the_start(prod_env: pytest.MonkeyPatch, value: str) -> None:
    """Die Skripte in `deploy/` kennen nur „1“; ein anderer Wert darf nicht halb gelten."""
    prod_env.setenv("PSAGENT_TRAINING", value)

    with pytest.raises(ImproperlyConfigured, match="PSAGENT_TRAINING"):
        backend("prod")


def test_mail_lands_in_the_training_list(training: None, db: None) -> None:
    EmailMessage(
        "Quittung", "Guten Tag", "psagent@example.org", ["kim@example.org"], cc=["a@example.org"]
    ).send()

    [entry] = TrainingMail.objects.all()
    assert (entry.subject, entry.body) == ("Quittung", "Guten Tag")
    assert entry.recipients == ["kim@example.org", "a@example.org"]
    assert mail.outbox == []


def test_training_backend_refuses_on_the_real_instance(db: None) -> None:
    """Sonst bliebe dort eine Mail liegen, ohne dass es jemand merkt."""
    with pytest.raises(ImproperlyConfigured):
        TrainingMailBackend().send_messages(
            [EmailMessage("x", "x", "a@b.example", ["c@d.example"])]
        )

    assert not TrainingMail.objects.exists()


def test_microsoft_365_refuses_in_training(training: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Zweite Sicherung, falls jemand das Backend unmittelbar benutzt."""

    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("Es gab einen Aufruf nach außen.")

    monkeypatch.setattr("mailer.graph.urlopen", no_network)
    with pytest.raises(GraphError, match="Übungsinstanz"):
        GraphEmailBackend().send_messages([EmailMessage("x", "x", "a@b.example", ["c@d.example"])])


def test_no_mail_bypasses_the_setting() -> None:
    """Alle Mails gehen über das eingestellte Backend; niemand öffnet selbst eine Verbindung."""
    direct = re.compile(r"get_connection|smtplib|connection=|\.send\(using|GraphEmailBackend\(")
    found = [
        str(path.relative_to(V2))
        for path in V2.rglob("*.py")
        if path.relative_to(V2).parts[0] not in (".venv", "tests")
        and direct.search(path.read_text())
    ]

    assert found == ["mailer/graph.py"]


def test_collective_mails_stay_on_the_server(training: None, db: None) -> None:
    admin = make_inspector(role=Role.ADMIN)
    address = ["materialwart@example.org"]
    digest.configure(True, address, actor=admin)
    digest.send_test(actor=admin)
    lock_digest.configure(True, address, actor=admin)
    lock_digest.send_test(actor=admin)
    due_digest.configure(True, address, 30, actor=admin)
    due_digest.send_test(actor=admin)

    assert TrainingMail.objects.count() == 3
    assert mail.outbox == []


def test_unsure_mail_stays_on_the_server(training: None, db: None) -> None:
    """Sofort-Mail bei „Unsicher“ (#234)."""
    admin = make_inspector(role=Role.ADMIN)
    lock_digest.configure(False, ["sachkunde@example.org"], actor=admin)
    unsure_mail.configure(True, actor=admin)
    part = create_product({"designation": "Klettergurt", "ei": "UEB-G-900"})
    comment = lock_text(FixedReason.UNSURE, "Naht sieht komisch aus")
    lock = record_event(part, EventKind.LOCKED, comment=comment, actor=admin)

    assert unsure_mail.notify([lock]) == ""

    [entry] = TrainingMail.objects.all()
    assert entry.recipients == ["sachkunde@example.org"] and "UEB-G-900" in entry.body
    assert mail.outbox == []


def test_witness_gets_nothing_in_training(training: None, db: None, tmp_path: Path) -> None:
    make_inspector()  # Einträge in der Hash-Kette
    out = StringIO()
    folder = tmp_path / "zeuge"

    with override_settings(
        PSAGENT_WITNESS_TO=["zeuge@example.org"], PSAGENT_WITNESS_DIR=str(folder)
    ):
        call_command("kettenkopf", stdout=out)

    assert "keine Zeugen-Mail" in out.getvalue()
    assert not WitnessHead.objects.exists()
    assert not TrainingMail.objects.exists()
    assert not folder.exists()
