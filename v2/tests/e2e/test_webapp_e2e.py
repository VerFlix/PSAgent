"""Ende-zu-Ende: Chrome nimmt die Theke als Web-App an (#157).

Playwright installiert nichts. Der Browser sagt aber selbst, ob er das Manifest laden und lesen
kann und ob etwas gegen die Installation spricht.
"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import BrowserType, ConsoleMessage, Page, expect

from accounts.models import Role
from tests.e2e.conftest import sign_in
from tests.e2e.test_theke_e2e import TABLET, use_theke_device

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def tablet_page(
    browser_type: BrowserType, browser_type_launch_args: dict[str, Any], tmp_path: Path
) -> Iterator[Page]:
    """Browser mit eigenem, leerem Profil im Tablet-Format.

    Die üblichen Testseiten laufen wie „Inkognito“; dort installiert Chrome nie etwas.
    """
    context = browser_type.launch_persistent_context(
        tmp_path / "profil", viewport=TABLET, has_touch=True, **browser_type_launch_args
    )
    yield context.new_page()
    context.close()


def watch_console(page: Page, site: str) -> list[str]:
    """Sammelt Fehler und Warnungen, auch Verstöße gegen die Content-Security-Policy.

    Ein Favicon hat PSAgent nicht; die Meldung dazu (404) gehört nicht hierher.
    """
    seen: list[str] = []
    favicon = f"{site}/favicon.ico"

    def note(message: ConsoleMessage) -> None:
        if message.type in ("error", "warning") and message.location["url"] != favicon:
            seen.append(message.text)

    page.on("console", note)
    return seen


def app_manifest(page: Page) -> tuple[dict[str, Any], list[str]]:
    """Das Manifest, wie Chrome es zur offenen Seite lädt, und was die Installation verhindert."""
    cdp = page.context.new_cdp_session(page)
    loaded = cdp.send("Page.getAppManifest")
    problems = [error["message"] for error in loaded["errors"]]
    hints = cdp.send("Page.getInstallabilityErrors")["installabilityErrors"]
    return loaded, problems + [hint["errorId"] for hint in hints]


def test_browser_accepts_the_manifest_at_the_counter(tablet_page: Page, site: str) -> None:
    page = tablet_page
    seen = watch_console(page, site)
    use_theke_device(page, site)
    page.goto(f"{site}/theke/")
    expect(page.get_by_role("heading", name="An der Theke: QR-Code und PIN")).to_be_visible()
    login, login_problems = app_manifest(page)

    sign_in(page, site, Role.LENDER)
    page.goto(f"{site}/theke/")
    expect(page.locator(".theke")).to_be_visible()
    counter, counter_problems = app_manifest(page)

    for loaded in (login, counter):
        assert loaded["url"] == f"{site}/manifest.webmanifest"
        assert json.loads(loaded["data"])["name"] == "PSAgent Theke"
    assert login_problems == counter_problems == []
    assert seen == []


def test_icons_load_under_the_security_policy(tablet_page: Page, site: str) -> None:
    page = tablet_page
    seen = watch_console(page, site)
    use_theke_device(page, site)
    sign_in(page, site, Role.LENDER)
    page.goto(f"{site}/theke/")
    loaded, _ = app_manifest(page)

    for icon in json.loads(loaded["data"])["icons"]:
        width = page.evaluate(
            """async (src) => {
              const image = new Image();
              image.src = src;
              await image.decode();
              return image.naturalWidth;
            }""",
            icon["src"],
        )
        assert f"{width}x{width}" == icon["sizes"]
    assert seen == []


@pytest.mark.browser_context_args(viewport={"width": 1366, "height": 768})
def test_pc_has_no_manifest(page: Page, site: str) -> None:
    """Am PC bleibt `/theke/` eine normale Seite, Chrome bietet keine Installation an."""
    sign_in(page, site, Role.LENDER)
    page.goto(f"{site}/theke/")
    expect(page.locator(".theke")).to_be_visible()

    loaded, problems = app_manifest(page)

    assert loaded["url"] == ""
    assert "no-manifest" in problems
