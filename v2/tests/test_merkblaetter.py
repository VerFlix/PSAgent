"""Merkblätter (#164): eine Seite, Beschriftungen wie in der App, PDF passend zur Quelle."""

import re
from io import BytesIO
from pathlib import Path

import pytest
import typst
from django.conf import settings
from pypdf import PdfReader

BASE = Path(settings.BASE_DIR)
FOLDER = BASE / "docs" / "merkblaetter"
SHEETS = ("theke", "sachkundige", "notbetrieb")
LABEL = re.compile(r"#(?:knopf|feld)\[([^\]]+)\]")
# Hier stehen die Wörter vom Bildschirm, aus dem Signier-Tool und von den Papierformularen.
APPS = ("accounts", "counter", "emergency", "inspections", "inventory", "lending", "psagent")


def _pages(pdf: bytes) -> list[str]:
    return [page.extract_text() for page in PdfReader(BytesIO(pdf)).pages]


@pytest.fixture(scope="module")
def app_text() -> str:
    files = [*(BASE / "templates").rglob("*.*"), *(BASE / "signiertool").rglob("*.py")]
    for app in APPS:
        files += (BASE / app).rglob("*.py")
    return "\n".join(path.read_text(encoding="utf-8") for path in files)


@pytest.mark.parametrize("name", SHEETS)
def test_sheet_is_one_page_and_the_pdf_is_current(name: str) -> None:
    compiled = typst.compile(FOLDER / f"{name}.typ", format="pdf")
    assert isinstance(compiled, bytes)

    pages = _pages(compiled)

    assert len(pages) == 1
    assert _pages((FOLDER / f"{name}.pdf").read_bytes()) == pages, (
        "PDF neu erzeugen: uv run python docs/merkblaetter/erzeugen.py"
    )


@pytest.mark.parametrize("name", SHEETS)
def test_labels_are_those_of_the_app(name: str, app_text: str) -> None:
    labels = LABEL.findall((FOLDER / f"{name}.typ").read_text(encoding="utf-8"))

    assert labels
    missing = [label for label in labels if label not in app_text]
    assert not missing, f"Nicht mehr in der App, Merkblatt „{name}“ anpassen: {missing}"
