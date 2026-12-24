"""Import-Siegel in der Oberfläche (#223): Hinweis, Seite, Hochladen, Rechte."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from accounts.models import Role, User
from legacy import seal
from legacy.models import ImportSeal, SealRejection, SignedImportSeal
from tests.helpers import make_inspector
from tests.signing import sign_pdf, signing_environment, yubikey_of

pytestmark = pytest.mark.django_db

PAGE = "legacy:seal"


@pytest.fixture
def entry() -> ImportSeal:
    """Siegel einer Datenbank ohne Altdaten; hier geht es nur um die Oberfläche."""
    make_inspector()
    created = seal.create_seal(sources=[("psa.db", "a" * 64)], counts={})
    assert created is not None
    return created


@pytest.fixture
def expert() -> User:
    return make_inspector()


def upload(client: Client, data: bytes) -> str:
    file = SimpleUploadedFile("siegel.pdf", data, content_type="application/pdf")
    with signing_environment():
        response = client.post(reverse("legacy:seal_sign"), {"signed_pdf": file}, follow=True)
    assert response.status_code == 200
    return response.content.decode()


def test_expert_signs_the_seal(client: Client, entry: ImportSeal, expert: User) -> None:
    client.force_login(expert)
    assert "Import-Siegel signieren" in client.get(reverse("home")).content.decode()
    page = client.get(reverse(PAGE)).content.decode()
    assert "noch nicht signiert" in page and seal.STATEMENT in page

    pdf = client.get(reverse("legacy:seal_template")).content
    assert pdf == bytes(entry.pdf)
    with signing_environment():
        key = yubikey_of(expert)
    page = upload(client, sign_pdf(pdf, key))

    assert "Import-Siegel signiert und mit Zeitstempel versehen." in page
    assert "Signiertes Import-Siegel (PDF)" in page and "Signatur prüfen" not in page
    signed = SignedImportSeal.objects.get()
    assert client.get(reverse("legacy:seal_pdf")).content == bytes(signed.pdf)
    assert "Import-Siegel signieren" not in client.get(reverse("home")).content.decode()


def test_wrong_file_shows_the_reason(client: Client, entry: ImportSeal, expert: User) -> None:
    client.force_login(expert)

    page = upload(client, b"%PDF-1.4 falsch")

    assert "nicht das signierte Import-Siegel" in page and "Abgelehnte Versuche" in page
    assert "noch nicht signiert" in page
    assert SealRejection.objects.get().actor == expert


def test_missing_file_is_reported(client: Client, entry: ImportSeal, expert: User) -> None:
    client.force_login(expert)

    response = client.post(reverse("legacy:seal_sign"), follow=True)

    assert "Bitte das signierte Import-Siegel (PDF) auswählen." in response.content.decode()


@pytest.mark.parametrize(
    ("role", "qualified"),
    [
        (Role.ADMIN, False),
        (Role.PPE_EXPERT, False),
        (Role.TRAINER, True),
        (Role.LENDER, True),
        (Role.VIEWER, True),
    ],
)
def test_without_right_only_the_page_is_visible(
    client: Client, entry: ImportSeal, role: Role, qualified: bool
) -> None:
    """Verboten: ohne gültige Sachkunde weder Vorlage noch Hochladen, auch kein Hinweis."""
    client.force_login(make_inspector(role=role, qualified=qualified))

    page = client.get(reverse(PAGE)).content.decode()
    assert "noch nicht signiert" in page and "Signatur prüfen" not in page
    assert "Import-Siegel signieren" not in client.get(reverse("home")).content.decode()
    assert client.get(reverse("legacy:seal_template")).status_code == 403
    file = SimpleUploadedFile("siegel.pdf", b"%PDF-1.4", content_type="application/pdf")
    assert client.post(reverse("legacy:seal_sign"), {"signed_pdf": file}).status_code == 403
    assert not SignedImportSeal.objects.exists() and not SealRejection.objects.exists()


def test_report_list_links_the_seal(client: Client, entry: ImportSeal, expert: User) -> None:
    client.force_login(expert)

    assert reverse(PAGE) in client.get(reverse("inspections:reports")).content.decode()


def test_unsigned_seal_has_no_signed_pdf(client: Client, entry: ImportSeal, expert: User) -> None:
    client.force_login(expert)

    assert client.get(reverse("legacy:seal_pdf")).status_code == 404


def test_without_import_there_is_no_page_and_no_hint(client: Client, expert: User) -> None:
    client.force_login(expert)

    assert client.get(reverse(PAGE)).status_code == 404
    assert "Import-Siegel" not in client.get(reverse("home")).content.decode()
    assert "Import-Siegel" not in client.get(reverse("inspections:reports")).content.decode()
