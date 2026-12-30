"""Ende-zu-Ende: Prüfmodus (Parität 7) auf Desktop, Handy und Tablet.

Gescannt wird hier über das EI-Feld. Handscanner, Tasten, Kamera und der Aufbau „ein Teil je
Bildschirm“ stehen in `test_round_screen_e2e.py` (#287). Dass der QR-Decoder unter der
Content-Security-Policy läuft und einen Code unserer Etiketten liest, prüft ein eigener Test.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
import segno
from django.utils import timezone
from playwright.sync_api import Locator, Page, expect

from accounts.models import Qualification, Role, User
from inspections import services
from inspections.models import InspectionResult, InspectionRound, Outcome, RoundState
from inventory.models import EventKind, Part
from inventory.services import create_product, record_event
from tests.e2e.conftest import assert_fits_width, sign_in
from tests.signing import signed_protocol, signing_environment

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


FIELD = "EI (tippen, Handscanner oder Kamera)"
COMMENT = "Kommentar (Pflicht"
QR = "https://psagent.example.org/q/"  # Anfang unserer QR-Codes


def title(page: Page) -> Locator:
    """Überschrift des Teils, das zu sehen ist."""
    return page.locator("#runde h2").first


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
    expect(page.get_by_text("Papierformulare aus dem Notbetrieb")).to_be_visible()  # #206
    for code, name in (("tst-r1", "Bandschlinge"), (f"{QR}TST-R2", "Karabiner")):
        page.get_by_label(FIELD).fill(code)
        page.get_by_role("button", name="Öffnen").click()
        expect(title(page)).to_contain_text(name)
        expect(page.get_by_label(FIELD)).to_have_value("")
    expect(page.get_by_text("Teil 2 von 2 · 0 von 2 erfasst")).to_be_visible()
    expect(page.get_by_text("Papierformulare aus dem Notbetrieb")).to_be_visible()
    assert_fits_width(page)

    page.get_by_role("button", name="Speichern und weiter").click()  # ohne Wahl: Browser hält an
    expect(title(page)).to_contain_text("Karabiner")
    page.get_by_role("radio", name="in Ordnung").check()
    page.get_by_role("button", name="+6 Monate").click()
    page.get_by_role("button", name="Speichern und weiter").click()

    expect(title(page)).to_contain_text("Bandschlinge")
    expect(page.get_by_text("Karabiner: in Ordnung.")).to_be_visible()
    expect(page.get_by_role("radio", name="in Ordnung")).not_to_be_checked()
    page.get_by_role("radio", name="Mangel, sperren").check()
    page.get_by_label(COMMENT).fill("Naht offen")
    page.get_by_role("button", name="Speichern und weiter").click()
    expect(page.get_by_role("heading", name="Alle Teile haben ein Ergebnis")).to_be_visible()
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
    page.get_by_label(FIELD).fill("TST-L165")
    page.get_by_role("button", name="Öffnen").click()
    expect(page.get_by_text("Einfachseil ist gesperrt seit")).to_be_visible()
    expect(page.locator(".round-lock")).to_contain_text("Sturz belastet: Seil hing über Kante")
    assert_fits_width(page)

    page.get_by_role("radio", name="in Ordnung").check()
    page.get_by_role("button", name="Speichern und weiter").click()  # ohne Kommentar: hält an
    expect(page.get_by_text("0 von 1 erfasst")).to_be_visible()
    page.get_by_label(COMMENT).fill("Seil gekürzt, Rest ohne Befund")
    page.get_by_role("button", name="Speichern und weiter").click()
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


def start_with(page: Page, site: str, *eis: str) -> User:
    """Prüfungsrunde mit diesen Teilen, alle noch ohne Ergebnis; zu sehen ist das erste."""
    expert = sign_in(page, site, Role.PPE_EXPERT)
    qualify(expert)
    round_ = services.start_round(actor=expert)
    for ei in eis:
        part = create_product({"designation": f"Teil {ei}", "ei": ei})
        services.collect(round_, part, actor=expert)
    page.goto(f"{site}/pruefung/runde/")
    return expert


def open_part(page: Page, ei: str) -> None:
    page.get_by_label(FIELD).fill(ei)
    page.get_by_role("button", name="Öffnen").click()
    expect(title(page)).to_contain_text(ei)


def save(page: Page) -> None:
    page.get_by_role("button", name="Speichern und weiter").click()


def test_unsaved_entries_survive_other_parts(device_page: Page, site: str) -> None:
    """#269: Ein anderes Teil speichern oder scannen setzt „+6 Monate“ nicht auf +1 Jahr zurück."""
    page = device_page
    start_with(page, site, "TST-U1", "TST-U2")
    create_product({"designation": "Teil TST-U3", "ei": "TST-U3"})
    due = page.get_by_label("Nächste Prüfung")
    passed = page.get_by_role("radio", name="in Ordnung")
    proposal = due.input_value()
    passed.check()
    page.get_by_label(COMMENT).fill("Etikett kaum lesbar")
    page.get_by_role("button", name="+6 Monate").click()
    chosen = due.input_value()
    assert chosen != proposal

    open_part(page, "TST-U2")
    expect(passed).not_to_be_checked()
    expect(due).to_have_value(proposal)
    expect(page.get_by_label(COMMENT)).to_have_value("")
    page.get_by_role("link", name="Alle Teile").click()
    first = page.get_by_role("listitem").filter(has_text="TST-U1")
    expect(first.get_by_text("Eingaben nicht gespeichert")).to_be_visible()
    assert_fits_width(page)
    first.get_by_role("link").click()
    expect(page.get_by_text("Eingaben von vorhin, noch nicht gespeichert.")).to_be_visible()
    expect(passed).to_be_checked()

    lock = record_event(
        Part.objects.get(components__ei="TST-U1"), EventKind.LOCKED, actor=None, comment="Naht"
    )
    open_part(page, "TST-U3")
    passed.check()
    save(page)

    # Das nächste Teil ohne Ergebnis: nach dem letzten geht es von vorn los.
    expect(title(page)).to_contain_text("TST-U1")
    expect(due).to_have_value(chosen)
    expect(page.get_by_label(COMMENT)).to_have_value("Etikett kaum lesbar")
    expect(
        page.get_by_text(f"ist gesperrt seit {timezone.localtime(lock.at):%d.%m.%Y}")
    ).to_be_visible()
    # „in Ordnung“ höbe die neue Sperre auf; das Ergebnis muss deshalb neu gewählt werden.
    expect(passed).not_to_be_checked()
    passed.check()
    save(page)

    expect(title(page)).to_contain_text("TST-U2")
    result = InspectionResult.objects.get(part__components__ei="TST-U1")
    assert (result.outcome, result.comment) == (Outcome.PASSED, "Etikett kaum lesbar")
    assert str(result.next_due) == chosen


def test_refused_result_keeps_the_entries(page: Page, site: str) -> None:
    """#269: Weist der Server ab, bleiben Ergebnis, Kommentar und Datum stehen."""
    start_with(page, site, "TST-U1")
    page.get_by_role("radio", name="Mangel, sperren").check()
    page.get_by_label(COMMENT).fill(" ")  # der Browser lässt Leerzeichen durch
    page.get_by_role("button", name="+6 Monate").click()
    chosen = page.get_by_label("Nächste Prüfung").input_value()
    save(page)

    expect(page.get_by_text("braucht einen Kommentar")).to_be_visible()
    expect(page.get_by_role("radio", name="Mangel, sperren")).to_be_checked()
    expect(page.get_by_label("Nächste Prüfung")).to_have_value(chosen)
    expect(page.get_by_text("Eingaben von vorhin")).to_have_count(0)


def change(page: Page) -> None:
    page.get_by_role("link", name="Ändern").click()
    expect(page.get_by_text("Schon erfasst")).to_be_visible()


def test_change_of_a_result_keeps_or_shows_the_stored_values(page: Page, site: str) -> None:
    """#269, #276: „Ändern“ nach Abweisung mit Eingaben, nach dem Speichern mit neuem Stand."""
    start_with(page, site, "TST-U1")
    passed = page.get_by_role("radio", name="in Ordnung")
    due = page.get_by_label("Nächste Prüfung")
    page.get_by_role("radio", name="Mangel, sperren").check()
    due.fill("")
    page.get_by_label(COMMENT).fill("Naht offen")
    save(page)
    expect(page.get_by_role("heading", name="Erfasst (1)")).to_be_visible()

    change(page)
    expect(due).to_have_value("")
    passed.check()
    page.get_by_label(COMMENT).fill("Naht ist nur verschmutzt")
    page.get_by_role("button", name="Änderung speichern").click()

    expect(page.get_by_text("braucht das Datum der nächsten Prüfung")).to_be_visible()
    expect(passed).to_be_checked()
    expect(page.get_by_label(COMMENT)).to_have_value("Naht ist nur verschmutzt")
    page.get_by_role("button", name="+6 Monate").click()
    page.get_by_role("button", name="Änderung speichern").click()

    expect(page.get_by_text("(geändert)")).to_be_visible()
    change(page)
    expect(passed).to_be_checked()
    expect(page.get_by_label(COMMENT)).to_have_value("Naht ist nur verschmutzt")


def test_change_from_another_device_is_not_mixed(page: Page, site: str) -> None:
    """#269: Hat ein anderes Gerät das Ergebnis geändert, gelten nicht halb alte Eingaben."""
    expert = start_with(page, site, "TST-U1", "TST-U2")
    round_ = InspectionRound.objects.get()
    part = Part.objects.get(components__ei="TST-U1")
    services.set_result(
        round_, part, Outcome.PASSED, actor=expert, next_due=services.suggest_next_due(12)
    )
    page.goto(f"{site}/pruefung/runde/?ansicht=liste")
    change(page)
    page.get_by_role("button", name="+6 Monate").click()
    services.set_result(round_, part, Outcome.DEFECT, actor=expert, comment="Riss gefunden")
    open_part(page, "TST-U2")
    open_part(page, "TST-U1")

    expect(page.get_by_text("inzwischen an anderer Stelle geändert")).to_be_visible()
    expect(page.get_by_role("radio", name="Mangel, sperren")).to_be_checked()
    expect(page.get_by_label("Nächste Prüfung")).to_have_value("")
    expect(page.get_by_label(COMMENT)).to_have_value("Riss gefunden")
