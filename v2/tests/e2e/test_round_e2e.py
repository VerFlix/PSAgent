"""Ende-zu-Ende: Prüfmodus (Parität 7) auf Desktop, Handy und Tablet.

Gescannt wird hier über das EI-Feld (wie ein Handscanner); die Kamera lässt sich im Testbrowser
nicht bedienen. Dass der QR-Decoder unter der Content-Security-Policy läuft und einen Code
unserer Etiketten liest, prüft ein eigener Test.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
import segno
from django.utils import timezone
from playwright.sync_api import Page, expect

from accounts.models import Qualification, Role, User
from inspections import services
from inspections.models import InspectionRound, Outcome, RoundState
from inventory.models import EventKind
from inventory.services import create_product, record_event
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.signing import signed_protocol, signing_environment

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def qualify(user: User) -> None:
    today = timezone.localdate()
    Qualification.objects.create(
        user=user,
        valid_from=today - timedelta(days=1),
        valid_until=today + timedelta(days=365),
        evidence="Lehrgang PSA-Sachkunde (Testdaten)",
    )


def test_parity_7_round_on_devices(device_page: Page, site: str) -> None:
    page = device_page
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    create_product({"designation": "Bandschlinge", "ei": "TST-R1"})
    create_product({"designation": "Karabiner", "ei": "TST-R2"})

    page.goto(f"{site}/pruefung/runde/")
    page.get_by_role("button", name="Prüfungsrunde beginnen").click()
    for code in ("tst-r1", "https://psagent.example.org/q/TST-R2"):
        page.get_by_label("EI (tippen, Handscanner oder Kamera)").fill(code)
        page.get_by_role("button", name="Hinzufügen").click()
        expect(page.get_by_label("EI (tippen, Handscanner oder Kamera)")).to_have_value("")
    expect(page.get_by_role("heading", name="Noch ohne Ergebnis (2)")).to_be_visible()
    expect(page.get_by_text("Papierformulare aus dem Notbetrieb")).to_be_visible()  # #206
    assert_fits_width(page)

    first = page.locator("article.round-part").first
    first.get_by_label("Mangel, sperren").check()
    first.get_by_label("Kommentar (Pflicht bei Mangel und Aussondern)").fill("Naht offen")
    first.get_by_role("button", name="Speichern").click()
    expect(page.get_by_role("heading", name="Erfasst (1)")).to_be_visible()

    second = page.locator("article.round-part").first
    second.get_by_role("button", name="Speichern").click()  # ohne Wahl: Browser hält an
    expect(page.get_by_role("heading", name="Erfasst (1)")).to_be_visible()
    second.get_by_label("in Ordnung").check()
    second.get_by_role("button", name="+6 Monate").click()
    second.get_by_role("button", name="Speichern").click()
    expect(page.get_by_role("heading", name="Erfasst (2)")).to_be_visible()
    assert_fits_width(page)

    page.get_by_role("button", name="Runde abschließen").click()

    expect(page.get_by_text("sobald sie signiert ist")).to_be_visible()
    round_ = InspectionRound.objects.get(inspector=expert)
    assert round_.state() == RoundState.CLOSED
    due = {r.part.name: r.next_due for r in round_.current_results()}
    assert due["Karabiner"] is not None and due["Karabiner"] < timezone.localdate() + timedelta(
        days=200
    )


def test_qr_decoder_reads_our_labels(page: Page, site: str) -> None:
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    page.goto(f"{site}/pruefung/runde/")
    page.get_by_role("button", name="Prüfungsrunde beginnen").click()
    # Als Funktion, nicht als Ausdruck: Den Ausdruck wertet Playwright per eval aus, und das
    # verbietet die Content Security Policy der Seite (neuere Chromium-Versionen).
    page.wait_for_function("() => typeof window.jsQR === 'function'")
    content = "https://psagent.example.org/q/TST-QR1"

    decoded = page.evaluate(
        """async (src) => {
            const image = new Image();
            image.src = src;
            await image.decode();
            const canvas = document.createElement("canvas");
            canvas.width = image.width;
            canvas.height = image.height;
            const context = canvas.getContext("2d");
            context.drawImage(image, 0, 0);
            const data = context.getImageData(0, 0, canvas.width, canvas.height);
            const code = window.jsQR(data.data, data.width, data.height);
            return code && code.data;
        }""",
        segno.make(content, error="m").png_data_uri(scale=6, border=2),
    )

    assert decoded == content


def test_parity_8_protocol_download_after_closing(page: Page, site: str) -> None:
    """#38 Schritt 1: Nach dem Abschluss steht das Prüfprotokoll zum Signieren bereit."""
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    part = create_product({"designation": "Bandschlinge", "ei": "TST-P8"})
    round_ = services.start_round(actor=expert)
    services.record_result(
        round_,
        part,
        Outcome.PASSED,
        actor=expert,
        next_due=timezone.localdate() + timedelta(days=365),
    )
    services.close_round(round_, actor=expert)

    page.goto(f"{site}/pruefung/runde/")
    with page.expect_download() as download:
        page.get_by_role("link", name="Prüfprotokoll zum Signieren (PDF)").click()

    assert download.value.suggested_filename == f"Pruefprotokoll_Runde_{round_.pk}.pdf"


def test_parity_8_upload_signed_protocol(page: Page, site: str, tmp_path: Path) -> None:
    """#38 Schritt 2: Signiertes Protokoll hochladen; danach wirkt die Runde."""
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    part = create_product({"designation": "Bandschlinge", "ei": "TST-P8S"})
    round_ = services.start_round(actor=expert)
    services.record_result(
        round_,
        part,
        Outcome.PASSED,
        actor=expert,
        next_due=timezone.localdate() + timedelta(days=365),
    )
    services.close_round(round_, actor=expert)
    # pyHanko signiert mit asyncio; im Testthread läuft schon die Schleife von Playwright.
    with ThreadPoolExecutor(max_workers=1) as worker:
        (tmp_path / "signiert.pdf").write_bytes(worker.submit(signed_protocol, round_).result())

    with signing_environment():
        page.goto(f"{site}/pruefung/runde/")
        page.get_by_label("Signiertes Prüfprotokoll hochladen").set_input_files(
            tmp_path / "signiert.pdf"
        )
        page.get_by_role("button", name="Signatur prüfen und Runde wirksam machen").click()
        expect(
            page.get_by_text("signiert. Die Ergebnisse wirken jetzt auf die Teile.")
        ).to_be_visible()

    assert round_.state() == RoundState.SIGNED


def test_165_locked_part_on_devices(device_page: Page, site: str, tmp_path: Path) -> None:
    """#165: Sperre mit Grund, „in Ordnung“ nur mit Kommentar, Warnung beim Hochladen."""
    page = device_page
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    part = create_product({"designation": "Einfachseil", "ei": "TST-L165"})
    record_event(part, EventKind.LOCKED, actor=None, comment="Sturz belastet: Seil hing über Kante")

    page.goto(f"{site}/pruefung/runde/")
    page.get_by_role("button", name="Prüfungsrunde beginnen").click()
    page.get_by_label("EI (tippen, Handscanner oder Kamera)").fill("TST-L165")
    page.get_by_role("button", name="Hinzufügen").click()
    item = page.locator("article.round-part").first
    expect(item.get_by_text("Einfachseil ist gesperrt seit")).to_be_visible()
    expect(item.get_by_text("Sturz belastet: Seil hing über Kante")).to_be_visible()
    assert_fits_width(page)

    item.get_by_label("in Ordnung", exact=True).check()
    item.get_by_role("button", name="Speichern").click()  # ohne Kommentar: Browser hält an
    expect(page.get_by_role("heading", name="Erfasst (0)")).to_be_visible()
    item.get_by_label("Kommentar").fill("Seil gekürzt, Rest ohne Befund")
    item.get_by_role("button", name="Speichern").click()
    expect(page.get_by_role("heading", name="Erfasst (1)")).to_be_visible()
    page.get_by_role("button", name="Runde abschließen").click()
    expect(page.get_by_text("sobald sie signiert ist")).to_be_visible()

    # Nach der Erfassung neu gesperrt: Das Ergebnis darf nicht mehr entsperren.
    record_event(part, EventKind.UNLOCKED, actor=expert, comment="Sperre irrtümlich")
    record_event(part, EventKind.LOCKED, actor=None, comment="Neuer Schaden gemeldet")
    round_ = InspectionRound.objects.get(inspector=expert)
    with ThreadPoolExecutor(max_workers=1) as worker:
        (tmp_path / "signiert.pdf").write_bytes(worker.submit(signed_protocol, round_).result())
    with signing_environment():
        page.goto(f"{site}/pruefung/runde/")
        page.get_by_label("Signiertes Prüfprotokoll hochladen").set_input_files(
            tmp_path / "signiert.pdf"
        )
        page.get_by_role("button", name="Signatur prüfen und Runde wirksam machen").click()
        expect(
            page.get_by_text("Die übrigen Ergebnisse wirken jetzt auf die Teile.")
        ).to_be_visible()
        expect(page.get_by_text("Nicht übernommen – Einfachseil (EI TST-L165)")).to_be_visible()
    assert_fits_width(page)
    assert round_.state() == RoundState.SIGNED
    assert part.is_locked()
