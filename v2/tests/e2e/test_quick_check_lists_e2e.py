"""Ende-zu-Ende: Kurzkontrolle pflegen (#230). Nur künstliche Punkte und Bilder."""

import pytest
from playwright.sync_api import Page, expect

from accounts.models import Role
from lending.models import QuickCheckList
from tests.e2e.conftest import assert_fits_width, open_from_menu, sign_in
from tests.e2e.test_round_e2e import qualify
from tests.helpers import make_photo

pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]


def test_draft_preview_and_release_on_every_device(device_page: Page, site: str) -> None:
    page = device_page
    qualify(sign_in(page, site, Role.PPE_EXPERT))
    page.goto(site)
    open_from_menu(page, "Modelle")
    page.get_by_role("link", name="Kurzkontrolle je Materialart").click()
    page.get_by_role("link", name="Klettersteigset (KS)").click()

    page.get_by_label("Worauf ist zu achten?").first.fill("Testpunkt Bandfalldämpfer")
    for name, color in (("good-0", "green"), ("bad-0", "firebrick")):
        page.locator(f"[name={name}]").set_input_files(
            {"name": f"{name}.jpg", "mimeType": "image/jpeg", "buffer": make_photo(color)}
        )
    page.get_by_label("selbst aufgenommen").check()
    page.get_by_role("button", name="Entwurf speichern").click()

    draft = page.locator("#entwurf")
    expect(draft.get_by_text("Testpunkt Bandfalldämpfer")).to_be_visible()
    assert not QuickCheckList.objects.exists()
    assert_fits_width(page)
    draft.get_by_role("button", name="So nicht: Testpunkt Bandfalldämpfer").click()
    page.get_by_role("dialog").get_by_role("button", name="Schließen").click()
    draft.get_by_role("button", name="Freigeben").click()

    expect(page.get_by_text("Fassung 1 ist freigegeben und gilt ab sofort")).to_be_visible()
    assert QuickCheckList.objects.get().kind == "KS"
