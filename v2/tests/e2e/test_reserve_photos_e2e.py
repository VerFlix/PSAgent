"""Ende-zu-Ende: Reservieren am PC mit Foto und Größe je Teil (#222), auch auf Handy und Tablet."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from django.test import override_settings
from django.utils import timezone
from playwright.sync_api import Locator, Page, expect

from accounts.models import Role
from inventory.models import EventKind, Part
from inventory.photos import save_photo
from inventory.services import create_product, link_document, record_event
from lending.models import Loan, LoanStatus
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_photos_e2e import assert_loaded
from tests.helpers import adopt_inspection, make_photo

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def media_root(tmp_path: Path) -> Iterator[None]:
    """Dateien landen im Testordner, nie im Repo."""
    with override_settings(MEDIA_ROOT=tmp_path / "media"):
        yield


def ready(ei: str, name: str, **fields: str) -> Part:
    part = create_product({"designation": name, "ei": ei, **fields})
    part.documents.add(link_document(f"https://example.org/gal/{ei}.pdf", title=f"GAL {ei}"))
    adopt_inspection([part], next_due=timezone.localdate() + timedelta(days=365))
    return part


def opacity(photo: Locator) -> float:
    return float(photo.evaluate("element => getComputedStyle(element).opacity"))


def test_choose_by_photo_and_size(device_page: Page, site: str) -> None:
    page = device_page
    sign_in(page, site, Role.LENDER)
    model = {"manufacturer": "Beispiel Bergsport", "model_name": "Kestrel"}
    first = ready("DAV-HL-G-101", "Klettergurt", size="S", **model)
    wanted = ready("DAV-HL-G-102", "Klettergurt", size="M-XL", **model)
    locked = ready("DAV-HL-G-103", "Klettergurt", size="L", **model)
    ready("DAV-HL-KS-7", "Klettersteigset")
    save_photo(first, make_photo(), "m.jpg", component=first.components.get(), actor=None)
    save_photo(wanted, make_photo("red", (300, 400)), "e.jpg", actor=None)
    record_event(locked, EventKind.LOCKED, actor=None, comment="Naht offen")

    page.goto(f"{site}/verleih/neu/")
    row = {ei: page.get_by_role("row").filter(has_text=ei) for ei in ("101", "102", "103", "KS-7")}

    for ei, size in (("101", "Größe S"), ("102", "Größe M–XL"), ("103", "Größe L")):
        expect(row[ei].get_by_role("cell").nth(2)).to_have_text(f"Klettergurt Kestrel{size}")
        assert_loaded(row[ei].get_by_role("img", name=f"Foto von DAV-HL-G-{ei}"))
    expect(row["KS-7"].get_by_role("img")).to_have_count(0)
    expect(row["KS-7"].get_by_role("cell").nth(2)).to_have_text("Klettersteigset")
    boxes = [found.locator(".thumb").bounding_box() for found in row.values()]
    assert {(box["width"], box["height"]) for box in boxes if box} == {(48, 48)}
    assert_fits_width(page)

    expect(row["103"]).to_contain_text("ist gesperrt")
    expect(row["103"].get_by_role("checkbox")).to_have_count(0)
    assert opacity(row["103"].locator(".thumb")) < 0.6 < opacity(row["101"].locator(".thumb"))

    # Die Großansicht lässt Häkchen und Eingaben unberührt.
    row["102"].get_by_role("checkbox").check()
    page.get_by_label("Name", exact=True).fill("Noa Probe")
    row["102"].get_by_role("button", name="groß ansehen").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("heading", name="DAV-HL-G-102")).to_be_visible()
    expect(dialog.get_by_text("M–XL")).to_be_visible()
    assert_loaded(dialog.get_by_role("img", name="Foto von"))
    assert_fits_width(page)
    dialog.get_by_role("button", name="Schließen").click()
    expect(dialog).to_have_count(0)
    expect(row["102"].get_by_role("checkbox")).to_be_checked()

    page.get_by_role("button", name="Reservieren", exact=True).click()

    expect(page.get_by_text("Reserviert: 1 Teil(e)")).to_be_visible()
    loan = Loan.objects.get()
    assert loan.part == wanted and loan.status == LoanStatus.RESERVED
