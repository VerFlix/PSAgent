"""Ende-zu-Ende: Import-Siegel (#223) – Hinweis, Herunterladen, Hochladen, auf allen Geräten."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from accounts.models import Role
from inventory.services import create_product
from legacy import seal
from legacy.models import SignedImportSeal
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.e2e.test_round_e2e import qualify
from tests.signing import sign_pdf, signing_environment, yubikey_of

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_223_seal_is_signed_on_devices(device_page: Page, site: str, tmp_path: Path) -> None:
    page = device_page
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    create_product({"designation": "Bandschlinge", "ei": "TST-S1"})
    entry = seal.create_seal(sources=[("psa.db", "a" * 64)], counts={})
    assert entry is not None

    page.goto(f"{site}/")
    page.get_by_role("link", name="Import-Siegel signieren").click()
    expect(page.get_by_text("noch nicht signiert")).to_be_visible()
    expect(page.get_by_text(seal.STATEMENT)).to_be_visible()
    assert_fits_width(page)
    with page.expect_download() as download:
        page.get_by_role("link", name="Import-Siegel zum Signieren (PDF)").click()
    unsigned = download.value.path().read_bytes()
    assert unsigned == bytes(entry.pdf)

    with signing_environment():
        key = yubikey_of(expert)
        # pyHanko signiert mit asyncio; im Testthread läuft schon die Schleife von Playwright.
        with ThreadPoolExecutor(max_workers=1) as worker:
            (tmp_path / "signiert.pdf").write_bytes(worker.submit(sign_pdf, unsigned, key).result())
        for name, message in (
            ("unsigniert.pdf", "nicht das signierte Import-Siegel"),
            ("signiert.pdf", "Import-Siegel signiert und mit Zeitstempel versehen."),
        ):
            if name == "unsigniert.pdf":
                (tmp_path / name).write_bytes(unsigned)
            page.get_by_label("Signiertes Import-Siegel hochladen").set_input_files(tmp_path / name)
            page.get_by_role("button", name="Signatur prüfen und Siegel abschließen").click()
            expect(page.get_by_text(message).first).to_be_visible()
            assert_fits_width(page)

    assert SignedImportSeal.objects.get().actor == expert
    expect(page.get_by_role("link", name="Signiertes Import-Siegel (PDF)")).to_be_visible()
    page.goto(f"{site}/")
    expect(page.get_by_role("link", name="Import-Siegel signieren")).to_have_count(0)


def test_223_viewer_sees_the_seal_but_cannot_sign(page: Page, site: str) -> None:
    sign_in(page, site, Role.VIEWER)
    create_product({"designation": "Bandschlinge", "ei": "TST-S2"})
    seal.create_seal(sources=[("psa.db", "a" * 64)], counts={})

    page.goto(f"{site}/")
    expect(page.get_by_role("link", name="Import-Siegel signieren")).to_have_count(0)
    page.get_by_role("main").get_by_role("link", name="Prüfberichte").click()
    page.get_by_role("link", name="Import-Siegel des Altbestands").click()

    expect(page.get_by_text("Signieren darf nur, wer gültige Sachkunde hat.")).to_be_visible()
    expect(page.get_by_label("Signiertes Import-Siegel hochladen")).to_have_count(0)
