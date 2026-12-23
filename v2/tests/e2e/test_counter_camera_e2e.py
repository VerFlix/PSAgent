"""Ende-zu-Ende: persönliche QR-Karte an der Theke mit der Kamera lesen (#172).

Die Kamera ist eine Attrappe: Sie zeigt das Bild, das der Test in `window.__qr` legt (Module
eines echten QR-Codes). Der Weg ohne `BarcodeDetector` prüft damit auch die Erkennung durch
jsQR unter der Content-Security-Policy. Für den eingebauten Detektor steht eine Attrappe, denn
Chromium unter Linux hat keinen.
"""

import pytest
import segno
from django.conf import settings
from django.http import HttpResponse
from playwright.sync_api import Page, expect

from accounts import counter
from accounts.devices import register_device
from accounts.models import Role, User
from tests.e2e.conftest import assert_fits_width

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]
PIN = "482915"
SCAN = "QR-Code per Kamera scannen"
STOP = "Kamera beenden"

# Kamera: zeichnet laufend die Module aus `window.__qr` (Liste von Zeilen aus 0 und 1). Der letzte
# Stream liegt in `window.__stream`, damit der Test sieht, ob die Kamera wirklich aus ist.
CAMERA = """
(() => {
  navigator.mediaDevices.getUserMedia = (constraints) => {
    window.__constraints = constraints;
    const canvas = document.createElement("canvas");
    canvas.width = 640;
    canvas.height = 480;
    const context = canvas.getContext("2d");
    window.setInterval(() => {
      context.fillStyle = "#fff";
      context.fillRect(0, 0, 640, 480);
      const rows = window.__qr || [];
      const size = Math.floor(440 / (rows.length || 1));
      context.fillStyle = "#000";
      rows.forEach((row, y) => row.forEach((dark, x) => {
        if (dark) context.fillRect(100 + x * size, 20 + y * size, size, size);
      }));
    }, 50);
    window.__stream = canvas.captureStream(20);
    return Promise.resolve(window.__stream);
  };
})();
"""
NO_DETECTOR = "delete window.BarcodeDetector;"
DETECTOR = """
window.BarcodeDetector = class {
  static getSupportedFormats() { return Promise.resolve(["qr_code"]); }
  detect() { return Promise.resolve(window.__code ? [{ rawValue: window.__code }] : []); }
};
"""
# Detektor vorhanden, aber ohne QR-Codes (z. B. Android ohne den nötigen Google-Dienst).
USELESS_DETECTOR = """
window.BarcodeDetector = class {
  constructor() { throw new TypeError("unsupported"); }
  static getSupportedFormats() { return Promise.resolve([]); }
};
"""
# Detektor meldet sich als fähig, scheitert aber bei jedem Bild.
BROKEN_DETECTOR = """
window.BarcodeDetector = class {
  static getSupportedFormats() { return Promise.resolve(["qr_code"]); }
  detect() { return Promise.reject(new Error("service unavailable")); }
};
"""


def show(page: Page, content: str) -> None:
    """Hält einen QR-Code mit `content` vor die Kamera."""
    matrix = [[int(module) for module in row] for row in segno.make(content, error="m").matrix]
    page.evaluate(
        "([rows, code]) => { window.__qr = rows; window.__code = code; }", [matrix, content]
    )


def counter_with_card(page: Page, site: str) -> str:
    """Theke-Gerät im Browser und eine Person mit PIN; gibt den Inhalt ihrer QR-Karte zurück."""
    admin = User.objects.create_user(username="e2e-admin", role=Role.ADMIN)
    lender = User.objects.create_user(
        username="e2e-verleih", first_name="Testperson", last_name="Verleih", role=Role.LENDER
    )
    counter.set_pin(lender, PIN, actor=lender)
    code = counter.issue_qr(lender, actor=lender)
    response = HttpResponse()
    register_device("Tablet Ausgabe", actor=admin, response=response, counter=True)
    cookie = response.cookies[settings.PSAGENT_CLUB_DEVICE_COOKIE].value
    page.context.add_cookies(
        [{"name": settings.PSAGENT_CLUB_DEVICE_COOKIE, "value": cookie, "url": site}]
    )
    return code


def camera_is_off(page: Page) -> bool:
    return bool(page.evaluate("window.__stream.getTracks().every((t) => t.readyState === 'ended')"))


def test_card_and_pin_log_in_without_barcode_detector(device_page: Page, site: str) -> None:
    """jsQR liest die Karte aus dem Bild; danach fehlt nur noch die PIN."""
    page = device_page
    code = counter_with_card(page, site)
    page.add_init_script(NO_DETECTOR + CAMERA)
    seen: list[str] = []
    page.on("console", lambda message: seen.append(message.text))
    page.on("request", lambda request: seen.append(request.url))

    page.goto(f"{site}/anmelden/")
    show(page, code)
    page.get_by_role("button", name=SCAN).click()

    expect(page.get_by_text("QR-Code gelesen. Jetzt die PIN eingeben.")).to_be_visible()
    field = page.get_by_label("Persönlicher QR-Code")
    expect(field).to_have_value(code)
    expect(field).to_have_attribute("type", "password")
    expect(page.locator("#id_pin")).to_be_focused()
    expect(page).to_have_url(f"{site}/anmelden/")  # nicht von selbst abgeschickt
    expect(page.locator("video")).to_be_hidden()
    assert camera_is_off(page)
    assert_fits_width(page)

    page.keyboard.type(PIN)
    page.keyboard.press("Enter")
    expect(page).to_have_url(f"{site}/theke/")
    token = code.removeprefix(counter.QR_PREFIX)
    assert not [entry for entry in seen if token in entry]


@pytest.mark.parametrize(
    "detector",
    [DETECTOR, USELESS_DETECTOR, BROKEN_DETECTOR],
    ids=["eingebaut", "ohne QR-Codes", "defekt"],
)
def test_built_in_detector_or_fallback(page: Page, site: str, detector: str) -> None:
    """Der eingebaute Detektor liest die Karte; kann er es nicht, übernimmt jsQR."""
    code = counter_with_card(page, site)
    page.add_init_script(detector + CAMERA)

    page.goto(f"{site}/anmelden/theke/")
    show(page, code)
    page.get_by_role("button", name=SCAN).click()

    expect(page.locator("#id_code")).to_have_value(code)
    expect(page.locator("#id_pin")).to_be_focused()
    # Rückkamera bevorzugt, aber nicht erzwungen: Sonst ginge ein Gerät ohne sie leer aus.
    assert page.evaluate("window.__constraints.video.facingMode") == "environment"


def test_part_label_is_refused_and_the_camera_keeps_looking(page: Page, site: str) -> None:
    """Teile-Etikett statt Karte: Hinweis ohne den Inhalt; danach liest die Kamera die Karte."""
    code = counter_with_card(page, site)
    page.add_init_script(NO_DETECTOR + CAMERA)

    page.goto(f"{site}/anmelden/")
    show(page, "https://psagent.example/q/DAV-HL-G-143")
    page.get_by_role("button", name=SCAN).click()

    expect(page.get_by_text("Das ist keine QR-Karte für die Theke")).to_be_visible()
    expect(page.locator("#id_code")).to_have_value("")
    assert "DAV-HL-G-143" not in page.locator("body").inner_text()
    assert not camera_is_off(page)

    show(page, code)
    expect(page.locator("#id_code")).to_have_value(code)
    expect(page.locator("#id_pin")).to_be_focused()


def test_scan_again_after_a_wrong_pin(page: Page, site: str) -> None:
    """Nach einer falschen PIN steht der Scan auch auf der Fehlerseite bereit."""
    code = counter_with_card(page, site)
    page.add_init_script(NO_DETECTOR + CAMERA)

    for pin, target in (("111999", "/anmelden/theke/"), (PIN, "/theke/")):
        if pin != PIN:
            page.goto(f"{site}/anmelden/")
        show(page, code)
        page.get_by_role("button", name=SCAN).click()
        expect(page.locator("#id_pin")).to_be_focused()
        page.keyboard.type(pin)
        page.keyboard.press("Enter")
        expect(page).to_have_url(f"{site}{target}")


def test_camera_can_be_stopped(page: Page, site: str) -> None:
    counter_with_card(page, site)
    page.add_init_script(NO_DETECTOR + CAMERA)

    page.goto(f"{site}/anmelden/")
    page.get_by_role("button", name=SCAN).click()
    expect(page.get_by_text("Kamera läuft: QR-Karte ins Bild halten.")).to_be_visible()
    page.get_by_role("button", name=STOP).click()

    expect(page.locator("video")).to_be_hidden()
    expect(page.get_by_role("button", name=SCAN)).to_be_visible()
    assert camera_is_off(page)


@pytest.mark.parametrize(
    ("script", "message"),
    [
        (
            "navigator.mediaDevices.getUserMedia = () => Promise.reject(new Error('denied'));",
            "Kamera nicht freigegeben.",
        ),
        (
            "Object.defineProperty(navigator, 'mediaDevices', { value: undefined });",
            "Kamera nicht verfügbar (nur über HTTPS).",
        ),
    ],
    ids=["keine Freigabe", "kein HTTPS"],
)
def test_without_camera_the_field_still_works(
    page: Page, site: str, script: str, message: str
) -> None:
    """Ohne Kamera: Hinweis; Handscanner und Tastatur gehen weiter."""
    code = counter_with_card(page, site)
    page.add_init_script(script)

    page.goto(f"{site}/anmelden/")
    page.get_by_role("button", name=SCAN).click()
    expect(page.get_by_text(message)).to_be_visible()

    page.locator("#id_code").press_sequentially(code)
    page.locator("#id_pin").fill(PIN)
    page.locator("#id_pin").press("Enter")
    expect(page).to_have_url(f"{site}/theke/")
