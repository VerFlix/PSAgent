"""Band, Farben und eigene Seiten der Übungsinstanz (#226). Im Browser: tests/e2e."""

import io
import json
import re
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest
from django.test import Client, override_settings
from django.urls import reverse
from pypdf import PdfReader

from accounts.cards import counter_card
from accounts.models import Role
from core.typeset import compile_pdf
from emergency.binder import create_binder, path_of
from inspections import services
from inspections.models import Outcome, RoundProtocol
from inventory import export, labels
from inventory.services import create_product
from stocktake import services as stocktaking
from stocktake.report import render as render_stocktake
from tests.helpers import make_inspector
from tests.test_colors import PAIRS, contrast, source, split_root, variables
from training import state
from training.models import TrainingMail

pytestmark = pytest.mark.django_db
V2 = Path(__file__).resolve().parents[2]
PAGES = ("training:tasks", "training:mails")


# --- Seiten ---


def test_band_on_login_and_error_pages(training: None, client: Client) -> None:
    for url in (reverse("accounts:login"), "/gibt-es-nicht/"):
        page = client.get(url, follow=True).content.decode()
        assert state.BAND in page and "css/uebung.css" in page, url
        assert reverse("training:tasks") not in page, url  # erst nach der Anmeldung


def test_real_instance_shows_no_trace(client: Client) -> None:
    for url in (reverse("accounts:login"), "/"):
        page = client.get(url).content.decode()
        assert "Übung" not in page and "uebung" not in page
        client.force_login(make_inspector(role=Role.ADMIN))


@pytest.mark.parametrize("name", PAGES)
def test_pages_exist_only_in_training(client: Client, name: str) -> None:
    client.force_login(make_inspector(role=Role.ADMIN))

    assert client.get(reverse(name)).status_code == 404
    with override_settings(PSAGENT_TRAINING=True):
        assert client.get(reverse(name)).status_code == 200


@pytest.mark.parametrize("name", PAGES)
def test_pages_need_a_login(training: None, client: Client, name: str) -> None:
    assert client.get(reverse(name)).status_code == 302


def test_mail_page_treats_content_as_text(training: None, client: Client) -> None:
    TrainingMail.objects.create(
        sender="psagent@example.org",
        recipients=["kim@example.org"],
        subject="<b>A</b>",
        body="x\ny",
    )
    client.force_login(make_inspector(role=Role.VIEWER))

    page = client.get(reverse("training:mails")).content.decode()

    assert "&lt;b&gt;A" in page and "<b>A" not in page
    assert "kim@example.org" in page


# --- /healthz: Einstellung und Marke gehören zusammen ---


def test_healthz_refuses_a_real_database_in_training(client: Client) -> None:
    make_inspector()

    assert client.get("/healthz").status_code == 200
    with override_settings(PSAGENT_TRAINING=True):
        response = client.get("/healthz")
    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "ok"}


def test_healthz_refuses_a_training_database_on_the_real_instance(
    marked: None, client: Client
) -> None:
    assert client.get("/healthz").status_code == 503
    with override_settings(PSAGENT_TRAINING=True):
        assert client.get("/healthz").status_code == 200


def test_healthz_accepts_a_fresh_training_instance(training: None, client: Client) -> None:
    """Sonst ließe sie sich nie zum ersten Mal starten."""
    assert client.get("/healthz").status_code == 200


# --- Farben ---


def training_colors() -> dict[str, str]:
    root, _ = split_root(source("uebung.css"))
    return variables() | dict(re.findall(r"--([\w-]+):\s*([^;]+);", root))


@pytest.mark.parametrize(("text", "ground"), [*PAIRS, ("on-band", "band")])
def test_training_colors_are_readable(text: str, ground: str) -> None:
    colors = training_colors()

    assert contrast(colors[text], colors[ground]) >= 4.5, (text, ground)


def test_training_looks_different() -> None:
    real, practice = variables(), training_colors()

    assert {"accent", "menu", "menu-current"} <= {k for k in real if real[k] != practice[k]}


def test_theke_app_has_its_own_name_and_color(training: None, client: Client) -> None:
    data = json.loads(client.get(reverse("manifest")).content)

    assert data["name"] == "PSAgent Theke (Übung)" and data["short_name"] == "Übung"
    assert data["theme_color"] == training_colors()["accent"]


# --- Papier ---


def protocol() -> bytes:
    inspector = make_inspector()
    round_ = services.start_round(actor=inspector)
    part = create_product({"designation": "Helm", "ei": "UEB-H-900"})
    services.record_result(round_, part, Outcome.DEFECT, actor=inspector, comment="Riss")
    services.close_round(round_, actor=inspector)
    return bytes(RoundProtocol.objects.get(round=round_).pdf)


def label() -> bytes:
    part = create_product({"designation": "Helm", "ei": "UEB-H-901"})
    return labels.render(labels.entries([part]))


def stocktake_report() -> bytes:
    trainer = make_inspector(role=Role.TRAINER, qualified=False)
    create_product({"designation": "Helm", "ei": "UEB-H-902"})
    running = stocktaking.start(actor=trainer)
    stocktaking.scan(running, "UEB-H-902", uuid4(), actor=trainer)
    stocktaking.close(running, set(), actor=trainer)
    return render_stocktake(running)


DOCUMENTS: dict[str, Callable[[], bytes]] = {
    "Notfallmappe": lambda: path_of(create_binder(actor=None)).read_bytes(),
    "Prüfprotokoll": protocol,
    "Inventurprotokoll": stocktake_report,
    "Etiketten": label,
    "Theke-Karte": lambda: counter_card(make_inspector(role=Role.LENDER), "nur-test"),
    "Teileliste": lambda: export.to_pdf([], title="Teile", stand="heute"),
}


def pages(pdf: bytes) -> list[str]:
    return [re.sub(r"\s+", " ", page.extract_text()) for page in PdfReader(io.BytesIO(pdf)).pages]


@pytest.mark.parametrize("name", DOCUMENTS)
def test_band_on_every_printed_page(training: None, name: str) -> None:
    texts = pages(DOCUMENTS[name]())

    assert texts and all(state.BAND in text for text in texts)
    if name in ("Etiketten", "Theke-Karte"):  # wird ausgeschnitten
        assert "ÜBUNG" in texts[0]


@pytest.mark.parametrize("name", DOCUMENTS)
def test_no_band_on_real_paper(name: str) -> None:
    assert not [text for text in pages(DOCUMENTS[name]()) if "übung" in text.lower()]


def test_every_template_is_typeset_in_one_place() -> None:
    """Sonst fehlte das Band. Ausnahme: eingescannte Notfallformulare bleiben, wie sie sind."""
    found = {
        str(path.relative_to(V2))
        for path in V2.rglob("*.py")
        if path.relative_to(V2).parts[0] not in (".venv", "tests")
        and "typst.compile" in path.read_text()
    }

    assert found == {"core/typeset.py", "emergency/backfill.py"}


def test_band_keeps_page_count_and_title(tmp_path: Path) -> None:
    template = tmp_path / "probe.typ"
    template.write_text('#set document(title: "Probe")\n#set page(paper: "a5")\nA #pagebreak() B')
    (tmp_path / "uebung.typ").write_text((V2 / "templates/typst/uebung.typ").read_text())

    plain = PdfReader(io.BytesIO(compile_pdf(template, "{}")))
    with override_settings(PSAGENT_TRAINING=True):
        banded = PdfReader(io.BytesIO(compile_pdf(template, "{}")))

    assert len(banded.pages) == len(plain.pages) == 2
    assert banded.metadata is not None and banded.metadata.title == "Probe"
    assert banded.pages[1].mediabox == plain.pages[1].mediabox
